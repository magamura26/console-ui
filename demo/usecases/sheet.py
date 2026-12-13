"""
sheet.py: a small spreadsheet.

A ``DataTable`` with ``select="cell"`` shows a grid of columns A to H and
rows 1 to 20, filled in with a household budget. The arrows move the
marked cell; Enter (or typing) edits it in place: a ``TextInput`` is laid
exactly over the cell inside ``app.modal``, its edges on the column
separators, wider than the cell when the text needs it. Enter or Tab keeps
the edit, Esc drops it, Delete clears the cell, Ctrl+Z / Ctrl+Y undo and
redo. The formula bar shows the raw content of the marked cell (live while
it is edited) and its value.

Formulas start with ``=`` and take numbers, cell references (``B4``),
ranges (``B2:E2``, inside a function), ``+ - * /``, parentheses and the
functions ``SUM``, ``AVG`` (or ``AVERAGE``), ``MIN``, ``MAX`` and
``COUNT``. They are read by the small tokenizer and recursive-descent
parser below, never by ``eval``. Every change recomputes the sheet in
dependency order; a cell that depends on itself, directly or through
others, shows ``#CYCLE``, a formula that does not parse ``#ERR``, a
division by zero ``#DIV/0``, text used as a number ``#VALUE`` and a
reference off the sheet ``#REF``.

Below the grid a ``BarChart`` follows the marked column (the block of rows
under the header) and a ``LineChart`` the marked row across the months; a
``KeyValue`` names what the cell uses and what uses it.

State kept over a remount (``self.state``): ``cells`` (the raw text of
every cell), ``sel`` (row, column), ``undo`` and ``redo``.
"""
import re

from console_ui import BOLD, i18n, markup
from console_ui.app import App
from console_ui.widgets import DataTable, TextInput, Widget
from console_ui.widgets_data import BarChart, KeyValue, LineChart
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, WheelGrid, focus
from ..registry import PageInfo

__all__ = ["SheetPage", "PAGE", "Sheet", "Err", "FormulaError", "tokenize", "parse",
           "refs_of", "col_name", "parse_ref", "ref_name", "cell_rect", "CellEditor",
           "SheetTable", "BUDGET", "COLS", "ROWS"]

#: Columns and rows of the grid.
COLS, ROWS = 8, 20
#: Column widths, the row-number column first.
WIDTHS = (3, 10, 9, 9, 9, 9, 10, 9, 9)
#: Functions a formula may call.
FUNCTIONS = ("SUM", "AVG", "AVERAGE", "MIN", "MAX", "COUNT")


def col_name(c):
    """Column index (0 = A) as letters."""
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def ref_name(ref):
    """``(col, row)`` (both from 0) as ``"B4"``."""
    return "%s%d" % (col_name(ref[0]), ref[1] + 1)


_REF = re.compile(r"([A-Za-z]{1,3})(\d{1,5})\Z")


def parse_ref(text):
    """``"B4"`` as ``(1, 3)``; None when it is not a reference."""
    m = _REF.match(text.strip())
    if not m:
        return None
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + ord(ch) - 64
    return col - 1, int(m.group(2)) - 1


# --------------------------------------------------------------------------- #
# formulas
# --------------------------------------------------------------------------- #
class FormulaError(ValueError):
    """A formula that does not parse."""


class Err:
    """An error value (``#ERR``, ``#CYCLE`` ...): what a cell shows when its
    formula cannot give a number. Arithmetic on one gives it back."""

    __slots__ = ("code",)

    def __init__(self, code):
        self.code = code

    def __eq__(self, other):
        return isinstance(other, Err) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return self.code


ERR, CYCLE, DIV0, VALUE, REF = (Err("#ERR"), Err("#CYCLE"), Err("#DIV/0"), Err("#VALUE"),
                                Err("#REF"))

_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d*)?|\.\d+)|([A-Za-z]+\d+)|([A-Za-z]+)|(.))")


def tokenize(text):
    """``text`` (a formula without its ``=``) as ``[(kind, value)]``: kinds
    ``num``, ``ref``, ``name`` and ``op`` (one of ``+ - * / ( ) : ,``)."""
    out, pos, text = [], 0, str(text)
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            break
        pos = m.end()
        num, ref, name, op = m.groups()
        if num is not None:
            out.append(("num", float(num)))
        elif ref is not None:
            r = parse_ref(ref)
            if r is None:
                raise FormulaError("bad reference %r" % ref)
            out.append(("ref", r))
        elif name is not None:
            out.append(("name", name.upper()))
        elif op is not None:
            if op.isspace():
                continue
            if op not in "+-*/():,":
                raise FormulaError("unexpected %r" % op)
            out.append(("op", op))
    return out


class _Parser:
    """Recursive descent over the tokens::

        expr    = term (("+" | "-") term)*
        term    = factor (("*" | "/") factor)*
        factor  = ("+" | "-") factor | primary
        primary = number | ref | name "(" [arg ("," arg)*] ")" | "(" expr ")"
        arg     = ref ":" ref | expr

    Nodes: ``("num", v)``, ``("ref", ref)``, ``("range", a, b)``, ``("neg", x)``,
    ``("bin", op, a, b)``, ``("call", name, [args])``."""

    def __init__(self, tokens):
        self.toks, self.i = tokens, 0

    def peek(self, kind=None, value=None):
        if self.i >= len(self.toks):
            return None
        tok = self.toks[self.i]
        if (kind is None or tok[0] == kind) and (value is None or tok[1] == value):
            return tok
        return None

    def take(self, kind=None, value=None):
        tok = self.peek(kind, value)
        if tok is None:
            want = value or kind or "more"
            raise FormulaError("expected %s" % want)
        self.i += 1
        return tok

    def parse(self):
        if not self.toks:
            raise FormulaError("empty formula")
        node = self.expr()
        if self.i != len(self.toks):
            raise FormulaError("unexpected %r" % (self.toks[self.i][1],))
        return node

    def expr(self):
        node = self.term()
        while self.peek("op", "+") or self.peek("op", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.factor()
        while self.peek("op", "*") or self.peek("op", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.factor())
        return node

    def factor(self):
        if self.peek("op", "-"):
            self.take()
            return ("neg", self.factor())
        if self.peek("op", "+"):
            self.take()
            return self.factor()
        return self.primary()

    def primary(self):
        tok = self.peek()
        if tok is None:
            raise FormulaError("unexpected end")
        kind, value = tok
        if kind == "num":
            self.take()
            return ("num", value)
        if kind == "ref":
            self.take()
            if self.peek("op", ":"):
                raise FormulaError("a range belongs inside a function")
            return ("ref", value)
        if kind == "name":
            self.take()
            if value not in FUNCTIONS:
                raise FormulaError("no function %s" % value)
            self.take("op", "(")
            args = []
            if not self.peek("op", ")"):
                args.append(self.arg())
                while self.peek("op", ","):
                    self.take()
                    args.append(self.arg())
            self.take("op", ")")
            return ("call", value, args)
        if kind == "op" and value == "(":
            self.take()
            node = self.expr()
            self.take("op", ")")
            return node
        raise FormulaError("unexpected %r" % (value,))

    def arg(self):
        nxt = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
        if self.peek("ref") and nxt == ("op", ":"):
            a = self.take("ref")[1]
            self.take("op", ":")
            b = self.take("ref")[1]
            return ("range", a, b)
        return self.expr()


def parse(text):
    """A formula (without its ``=``) as a tree; ``FormulaError`` if it does
    not parse."""
    return _Parser(tokenize(text)).parse()


def _cells(a, b):
    (c0, r0), (c1, r1) = a, b
    for r in range(min(r0, r1), max(r0, r1) + 1):
        for c in range(min(c0, c1), max(c0, c1) + 1):
            yield (c, r)


def refs_of(node):
    """Every cell a formula tree reads."""
    kind = node[0]
    if kind == "ref":
        return {node[1]}
    if kind == "range":
        return set(_cells(node[1], node[2]))
    if kind == "neg":
        return refs_of(node[1])
    if kind == "bin":
        return refs_of(node[2]) | refs_of(node[3])
    if kind == "call":
        out = set()
        for a in node[2]:
            out |= refs_of(a)
        return out
    return set()


def number(text):
    """``text`` as a float, or None."""
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return None


class Sheet:
    """The cells: raw text in, values out.

    ``set(ref, text)`` stores what was typed and recomputes every value in
    dependency order. ``value(ref)`` is a float, a str, None (empty) or an
    ``Err``; ``display(ref)`` the text a cell shows; ``deps`` and
    ``users(ref)`` the cells a formula reads and the formulas that read a
    cell."""

    def __init__(self, cols=COLS, rows=ROWS, cells=None):
        self.cols, self.rows = cols, rows
        self.raw = dict(cells or {})
        self.values, self.deps, self.trees = {}, {}, {}
        self.recalc()

    def inside(self, ref):
        return 0 <= ref[0] < self.cols and 0 <= ref[1] < self.rows

    def set(self, ref, text):
        """Store ``text`` in ``ref`` (blank clears it) and recompute."""
        text = "" if text is None else str(text).strip()
        if text:
            self.raw[ref] = text
        else:
            self.raw.pop(ref, None)
        self.recalc()

    def formula(self, ref):
        return self.raw.get(ref, "").startswith("=")

    def recalc(self):
        """Parse every formula and compute every cell."""
        self.values, self.deps, self.trees = {}, {}, {}
        for ref, text in self.raw.items():
            if text.startswith("="):
                try:
                    tree = parse(text[1:])
                except FormulaError:
                    tree = None
                self.trees[ref] = tree
                self.deps[ref] = refs_of(tree) if tree is not None else set()
        busy = set()
        for ref in sorted(self.raw, key=lambda r: (r[1], r[0])):
            self._cell(ref, busy)

    def users(self, ref):
        """The cells whose formulas read ``ref``, by position."""
        return sorted((r for r, d in self.deps.items() if ref in d), key=lambda r: (r[1], r[0]))

    def _cell(self, ref, busy):
        if ref in self.values:
            return self.values[ref]
        if not self.inside(ref):
            return REF
        text = self.raw.get(ref)
        if text is None:
            return None
        if ref in busy:
            return CYCLE                    # it reads itself, through the cells on the way
        if not text.startswith("="):
            n = number(text)
            self.values[ref] = text if n is None else n
            return self.values[ref]
        tree = self.trees.get(ref)
        if tree is None:
            self.values[ref] = ERR
            return ERR
        busy.add(ref)
        try:
            value = self._eval(tree, busy)
        finally:
            busy.discard(ref)
        if isinstance(value, Err) and value is not CYCLE and any(
                self.values.get(d) == CYCLE for d in self.deps.get(ref, ())):
            value = CYCLE
        self.values[ref] = value
        return value

    def _num(self, value):
        if value is None:
            return 0.0
        if isinstance(value, (Err, float)):
            return value
        return VALUE                        # text where a number belongs

    def _eval(self, node, busy):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "ref":
            return self._num(self._cell(node[1], busy))
        if kind == "neg":
            v = self._eval(node[1], busy)
            return v if isinstance(v, Err) else -v
        if kind == "bin":
            a, b = self._eval(node[2], busy), self._eval(node[3], busy)
            for v in (a, b):
                if isinstance(v, Err):
                    return v
            op = node[1]
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            return DIV0 if b == 0 else a / b
        if kind == "call":
            return self._call(node[1], node[2], busy)
        return ERR

    def _call(self, name, args, busy):
        nums = []
        for arg in args:
            if arg[0] == "range":
                for ref in _cells(arg[1], arg[2]):
                    if not self.inside(ref):
                        return REF
                    v = self._cell(ref, busy)
                    if isinstance(v, Err):
                        return v
                    if isinstance(v, float):
                        nums.append(v)
            else:
                v = self._eval(arg, busy)
                if isinstance(v, Err):
                    return v
                nums.append(v)
        if name == "SUM":
            return float(sum(nums))
        if name in ("AVG", "AVERAGE"):
            return DIV0 if not nums else sum(nums) / len(nums)
        if name == "MIN":
            return min(nums) if nums else 0.0
        if name == "MAX":
            return max(nums) if nums else 0.0
        if name == "COUNT":
            return float(len(nums))
        return ERR

    def value(self, ref):
        return self.values.get(ref)

    def display(self, ref):
        """What the cell shows."""
        v = self.values.get(ref)
        if v is None:
            return ""
        if isinstance(v, Err):
            return v.code
        if isinstance(v, float):
            return fmt_number(v)
        return str(v)


def fmt_number(v):
    """``1234.5`` as ``"1,234.50"``, ``1200.0`` as ``"1,200"``."""
    if v != v or v in (float("inf"), float("-inf")):
        return "#NUM"
    if abs(v - round(v)) < 1e-9 and abs(v) < 1e15:
        return "{:,}".format(int(round(v)))
    return "{:,.2f}".format(v)


def _budget():
    months = ("Jan", "Feb", "Mar", "Apr")
    items = (("Rent", 1200, 1200, 1200, 1250), ("Groceries", 420.5, 389.2, 455.75, 402.1),
             ("Utilities", 180, 165.4, 142.8, 120.25), ("Transport", 96, 110, 88.5, 102),
             ("Internet", 45, 45, 45, 45), ("Insurance", 62.3, 62.3, 62.3, 62.3),
             ("Leisure", 150, 220, 95, 180), ("Savings", 300, 300, 350, 300))
    cells = {(0, 0): "Item", (5, 0): "Total", (6, 0): "Average", (7, 0): "Notes"}
    for k, m in enumerate(months):
        cells[(1 + k, 0)] = m
    for r, (name, *vals) in enumerate(items, start=1):
        cells[(0, r)] = name
        for k, v in enumerate(vals):
            cells[(1 + k, r)] = ("%g" % v)
        cells[(5, r)] = "=SUM(B%d:E%d)" % (r + 1, r + 1)
        cells[(6, r)] = "=AVG(B%d:E%d)" % (r + 1, r + 1)
    last = len(items) + 1                       # row number of the last item
    spent, income, balance = last + 2, last + 3, last + 4
    cells[(0, spent - 1)] = "Spent"
    cells[(0, income - 1)] = "Income"
    cells[(0, balance - 1)] = "Balance"
    for k, inc in enumerate((2600, 2600, 2750, 2600)):
        col = col_name(1 + k)
        cells[(1 + k, spent - 1)] = "=SUM(%s2:%s%d)" % (col, col, last)
        cells[(1 + k, income - 1)] = str(inc)
        cells[(1 + k, balance - 1)] = "=%s%d-%s%d" % (col, income, col, spent)
    cells[(5, spent - 1)] = "=SUM(F2:F%d)" % last
    cells[(5, income - 1)] = "=SUM(B%d:E%d)" % (income, income)
    cells[(5, balance - 1)] = "=F%d-F%d" % (income, spent)
    cells[(6, spent - 1)] = "=AVG(B%d:E%d)" % (spent, spent)
    big, small, count = balance + 2, balance + 3, balance + 4
    cells[(0, big - 1)] = "Largest"
    cells[(0, small - 1)] = "Smallest"
    cells[(0, count - 1)] = "Items"
    for k in range(4):
        col = col_name(1 + k)
        cells[(1 + k, big - 1)] = "=MAX(%s2:%s%d)" % (col, col, last)
        cells[(1 + k, small - 1)] = "=MIN(%s2:%s%d)" % (col, col, last)
        cells[(1 + k, count - 1)] = "=COUNT(%s2:%s%d)" % (col, col, last)
    cells[(7, 1)] = "raised in Apr"
    cells[(7, 7)] = "summer trip"
    return cells


#: The sheet the page starts with: ``{(col, row): raw text}``.
BUDGET = _budget()


# --------------------------------------------------------------------------- #
# widgets
# --------------------------------------------------------------------------- #
class Shown:
    """What one table cell holds: the text it shows and its colour."""

    __slots__ = ("text", "role")

    def __init__(self, text, role="text"):
        self.text, self.role = text, role

    def __str__(self):
        return self.text


def cell_rect(table, idx, col):
    """``(x, y, w)`` on screen of the cell in row ``idx``, column ``col`` of
    a ``DataTable``, read from its geometry the way it draws (frame,
    header, column widths, ``col_off``, ``top``); None when the cell is
    scrolled out of view."""
    f = table.frame
    side = 1 if f == "box" else 0
    top = 0 if f == "none" else 1
    bot = 1 if (f == "box" or table.footer is not None) else 0
    hdr = 2 if table.header != "border" else (0 if top else 1)
    vis = table.h - top - bot - hdr
    if not table.top <= idx < table.top + vis:
        return None
    inner = table.w - side - 1
    xoff = 0
    for c in range(table.col_off, len(table.cols)):
        if xoff >= inner:
            break
        cw = min(table.cols[c]["w"], inner - xoff)
        if c == col:
            return table.x + side + xoff, table.y + top + hdr + idx - table.top, cw
        xoff += table.cols[c]["w"] + 1
    return None


class SheetTable(DataTable):
    """The grid: a ``DataTable`` in cell mode that never sorts (the rows are
    the sheet), keeps the marked cell off the row-number column, and hands
    editing keys to the page."""

    # The status row shows the focused widget's kind in capitals before its
    # hint: "SHEET Enter edit". Not in REGISTRY (no @register), so it can share
    # the word with the field guide's Sheet, which never takes focus.
    kind = "sheet"
    page = None

    def sort_by(self, c):
        return None

    def draw(self, scr, t, app, focused):
        # The last column (notes) takes whatever width is left over.
        if self.cols:
            side = 1 if self.frame == "box" else 0
            used = sum(c["w"] for c in self.cols[:-1]) + len(self.cols) - 1
            self.cols[-1]["w"] = max(WIDTHS[-1], self.w - side - 1 - used)
        super().draw(scr, t, app, focused)

    def on_key(self, key, app):
        page = self.page
        if page is not None and page.sheet_key(key, app):
            return True
        if key in ("s", "S", "v", "V"):
            return True
        return super().on_key(key, app)


class ColumnChart(BarChart):
    """The column's bars; the item names under them only where a bar is
    wide enough to carry three letters."""

    kind = "columnchart"

    def draw(self, scr, t, app, focused):
        labels = self.labels
        if labels and self.series and self.w // max(1, len(self.series)) < 3:
            self.labels = None
            try:
                super().draw(scr, t, app, focused)
            finally:
                self.labels = labels
            return
        super().draw(scr, t, app, focused)


class FormulaBar(Widget):
    """The row above the grid: the marked cell's name, ``fx`` and its raw
    content (what is being typed, while it is edited), its value on the
    right."""

    kind = "formulabar"
    stretch = "w"

    def __init__(self, page):
        super().__init__(0, 0, 40, 1, focusable=False, frame="none")
        self.page = page

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        if w < 1:
            return
        page = self.page
        ref = page.ref()
        raw = page.editing_text()
        if raw is None:
            raw = page.sheet.raw.get(ref, "")
        scr.fill(x, y, w, 1, " ", "text", "winBg2", 0)
        name = " %-4s" % ref_name(ref)
        scr.text(x, y, name + " ", "accentFg", "accent", BOLD)
        nx = x + len(name) + 1
        scr.text(nx, y, " fx ", "textDim", "winBg2", BOLD)
        value = page.sheet.display(ref)
        right = ""
        if page.sheet.formula(ref) and page.editing_text() is None:
            right = "= %s " % value
        room = w - (nx + 4 - x) - len(right) - 1
        role = "inputFg" if page.editing_text() is not None else "text"
        scr.text(nx + 4, y, raw, role, "winBg2", 0, clip=max(0, room), ellipsis=True)
        if right and room > 4:
            v = page.sheet.value(ref)
            scr.text(x + w - len(right), y, right,
                     "danger" if isinstance(v, Err) else "accent", "winBg2", BOLD)


class CellEditor:
    """The in-place editor: a ``TextInput`` over one cell, run by
    ``app.modal``. ``handle`` returns ``App._CONTINUE`` while typing and
    ``("keep", key)`` or ``("drop", None)`` at the end."""

    def __init__(self, app, x, y, w, text, bounds=None):
        self.app = app
        width = max(w, min(len(text) + 3, 48))
        if bounds is not None:
            bx, bw = bounds
            width = max(w, min(width, bx + bw - x))
        # The field's edge glyphs sit on the separators either side, so its
        # inner columns are the cell's own.
        self.input = TextInput(x - 1, y, w=width + 2, value=text)
        self.input.caret = len(text)

    @property
    def text(self):
        return self.input.value

    def draw(self, scr):
        self.input.draw(scr, self.app.palette, self.app, True)

    def handle(self, ev):
        inp, app = self.input, self.app
        if ev == "ESCAPE":
            return ("drop", None)
        if ev in ("ENTER", "TAB", "BACKTAB", "SHIFT_TAB", "UP", "DOWN"):
            return ("keep", ev)
        if isinstance(ev, tuple):
            if ev[0] == "PASTE":
                inp.on_paste(ev[1], app)
            elif ev[0] == "MOUSE_DOWN":
                x, y = ev[1], ev[2]
                if inp.y == y and inp.x <= x < inp.x + inp.w:
                    inp.on_click(app, x - inp.x, 0)
                else:
                    return ("keep", None)
            return App._CONTINUE
        inp.on_key(ev, app)
        return App._CONTINUE


# --------------------------------------------------------------------------- #
class SheetPage(DemoPage):
    """See the module text."""

    title = "@demo.sheet.title"
    help = "@demo.sheet.help"
    min_size = (60, 16)

    app = table = bar = chart = trend = cell_kv = chart_cap = trend_cap = None
    sheet = None
    editor = None

    # ---- state --------------------------------------------------------------
    def cells(self):
        return self.state.setdefault("cells", dict(BUDGET))

    def ref(self):
        """The marked cell as ``(col, row)``, from 0."""
        t = self.table
        if t is None:
            r, c = self.state.get("sel", (1, 6))
            return c - 1, r
        return max(0, t.sel_col - 1), t.sel

    def editing_text(self):
        return self.editor.text if self.editor is not None else None

    # ---- building -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.sheet = Sheet(cells=self.cells())
        cols = [{"title": "", "w": WIDTHS[0], "align": "right",
                 "fmt": str, "role": self._role}]
        for c in range(COLS):
            cols.append({"title": col_name(c), "w": WIDTHS[c + 1],
                         "align": "left" if c in (0, COLS - 1) else "right", "fmt": str,
                         "role": self._role})
        self.table = SheetTable(0, 0, cols, self.rows(), w=60, h=12, select="cell",
                                on_cell=self._moved)
        self.table.page = self
        self.table.status_hint = t("demo.sheet.hint.table")
        r, c = self.state.get("sel", (1, 6))
        self.table.sel, self.table.sel_col = r, c
        self.table.after_draw = self._caption
        self.bar = FormulaBar(self)
        self.chart_cap = Line(role="title")
        self.chart = ColumnChart(0, 0, 30, 6)
        self.trend_cap = Line(role="title")
        self.trend = LineChart(0, 0, 30, 6)
        self.cell_kv = KeyValue(0, 0, 24, [("", "")] * 4)
        charts = Flex(orientation="h", gap=3, children=[
            Flex(orientation="v", children=[self.chart_cap, self.chart], sizes=[1, "1fr"]),
            Flex(orientation="v", children=[self.trend_cap, self.trend], sizes=[1, "1fr"]),
            Flex(orientation="v", children=[Line("[accent]%s[-]" % markup.escape(
                t("demo.sheet.cell")), role="title"), self.cell_kv], sizes=[1, 4])],
            sizes=["3fr", "2fr", 26])
        footer = Line(t("demo.sheet.keys"), role="textMuted")
        root = WheelGrid(fill=True, pad=(0, 1), gap=(0, 0), columns=["1fr"],
                         rows=[1, "1fr", 5, 1],
                         children=[self.bar, self.table, charts, footer],
                         variants=[(0, 21, {"rows": [1, "1fr", 7, 1]}),
                                   (98, 27, {"rows": [1, "1fr", 8, 1]}),
                                   (130, 36, {"rows": [1, "1fr", 12, 1]})])
        root.wheel_fallback = self.table        # the wheel goes to the table
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        self.follow()
        return [Backdrop(), root]

    def enter(self, app):
        focus(app, self.table)
        nav.push_capture(app, self._capture)

    def leave(self, app):
        nav.pop_capture(app, self._capture)
        if self.table is not None:
            self.state["sel"] = (self.table.sel, self.table.sel_col)

    # ---- the grid -----------------------------------------------------------
    def _role(self, raw, row):
        return raw.role if isinstance(raw, Shown) else "text"

    def rows(self):
        """The table's rows from the sheet: row number, then each cell."""
        sheet, out = self.sheet, []
        heads = {c for c in range(COLS) if sheet.raw.get((c, 0))}
        for r in range(ROWS):
            row = [Shown(str(r + 1), "textMuted")]
            for c in range(COLS):
                ref = (c, r)
                v = sheet.value(ref)
                if isinstance(v, Err):
                    role = "danger"
                elif r == 0 and c in heads:
                    role = "title"
                elif sheet.formula(ref):
                    role = "accent"
                elif isinstance(v, float):
                    role = "text"
                else:
                    role = "textDim" if c else "label"
                row.append(Shown(sheet.display(ref), role))
            out.append(row)
        return out

    def _caption(self, w, scr, app, focused):
        if w.w >= 12:
            scr.text(w.x + 2, w.y, " %s " % i18n.t("demo.sheet.name"),
                     "accent" if focused else "title", "winBg2", BOLD,
                     clip=w.w - 4, ellipsis=True)

    def _moved(self, row, col, app):
        if col == 0:                    # the row numbers are not cells
            self.table.sel_col = 1
        self.state["sel"] = (self.table.sel, self.table.sel_col)
        self.follow()

    def refresh(self):
        self.table.rows = self.rows()
        self.table.invalidate()
        self.follow()

    def follow(self):
        """Chart, trend and cell info follow the marked cell."""
        t = i18n.t
        sheet = self.sheet
        col, row = self.ref()
        # the block of rows under the header that holds the item names
        labels, values = [], []
        for r in range(1, ROWS):
            name = sheet.value((0, r))
            if not isinstance(name, str) or not name:
                break
            v = sheet.value((col, r))
            labels.append(name[:3])
            values.append(v if isinstance(v, float) else 0.0)
        head = sheet.display((col, 0)) or col_name(col)
        if col == 0 or not any(values):
            self.chart.series, self.chart.labels = [], None
            self.chart_cap.set_text(markup.escape(t("demo.sheet.chart.none", col=col_name(col))))
        else:
            self.chart.series, self.chart.labels = values, labels
            self.chart_cap.set_text("[accent]%s[-]" % markup.escape(
                t("demo.sheet.chart", head=head, col=col_name(col))))
        months = [sheet.value((c, row)) for c in range(1, 5)]
        nums = [v if isinstance(v, float) else None for v in months]
        label = sheet.display((0, row)) or str(row + 1)
        if row == 0 or not any(v is not None for v in nums):
            self.trend.series, self.trend.labels = [], None
            self.trend_cap.set_text(markup.escape(t("demo.sheet.trend.none", row=row + 1)))
        else:
            self.trend.series = nums
            self.trend.labels = None
            self.trend_cap.set_text("[accent]%s[-]" % markup.escape(
                t("demo.sheet.trend", label=label)))
        ref = (col, row)
        uses = sorted(sheet.deps.get(ref, ()), key=lambda r: (r[1], r[0]))
        users = sheet.users(ref)
        kind = (t("demo.sheet.kind.formula") if sheet.formula(ref)
                else t("demo.sheet.kind.empty") if ref not in sheet.raw
                else t("demo.sheet.kind.number") if isinstance(sheet.value(ref), float)
                else t("demo.sheet.kind.text"))
        self.cell_kv.pairs = [(t("demo.sheet.info.cell"), "%s · %s" % (ref_name(ref), kind)),
                           (t("demo.sheet.info.value"), sheet.display(ref) or "—"),
                           (t("demo.sheet.info.uses"), _span(uses) or "—"),
                           (t("demo.sheet.info.users"), _span(users) or "—")]
        for w in (self.chart, self.trend, self.cell_kv):
            w.invalidate()
        if self.app is not None:
            self.app.invalidate()

    # ---- editing ------------------------------------------------------------
    def put(self, ref, text):
        """Store ``text`` in ``ref`` with undo, recompute, redraw."""
        cells = self.cells()
        old = cells.get(ref, "")
        new = "" if text is None else str(text).strip()
        if old == new:
            return False
        self.state.setdefault("undo", []).append((ref, old, new))
        del self.state.setdefault("redo", [])[:]
        self._store(ref, new)
        return True

    def _store(self, ref, text):
        cells = self.cells()
        if text:
            cells[ref] = text
        else:
            cells.pop(ref, None)
        self.sheet.set(ref, text)
        self.refresh()

    def undo(self):
        stack = self.state.setdefault("undo", [])
        if not stack:
            return False
        ref, old, new = stack.pop()
        self.state.setdefault("redo", []).append((ref, old, new))
        self._store(ref, old)
        self._go(ref)
        return True

    def redo(self):
        stack = self.state.setdefault("redo", [])
        if not stack:
            return False
        ref, old, new = stack.pop()
        self.state.setdefault("undo", []).append((ref, old, new))
        self._store(ref, new)
        self._go(ref)
        return True

    def _go(self, ref):
        self.table.sel, self.table.sel_col = ref[1], ref[0] + 1
        self._moved(self.table.sel, self.table.sel_col, self.app)

    def _show_col(self, col):
        """Scroll the columns so table column ``col`` shows whole."""
        t = self.table
        if col < t.col_off:
            t.col_off = col
        for _ in range(len(t.cols)):
            rect = cell_rect(t, t.sel, col)
            if rect is not None and rect[2] == t.cols[col]["w"]:
                break
            if t.col_off >= col:
                break
            t.col_off += 1

    def edit(self, app, text=None):
        """Edit the marked cell in place. ``text`` replaces the content
        (typing over a cell); None edits what is there. Returns what the
        editor finished with: ``("keep", key)`` or ``("drop", None)``."""
        table = self.table
        ref = self.ref()
        table.top = max(0, min(table.top, table.sel))
        self._show_col(table.sel_col)
        rect = cell_rect(table, table.sel, table.sel_col)
        if rect is None:
            # Scrolled away (cannot happen after the two lines above, but a
            # prompt is better than nothing).
            got = app.input_box(i18n.t("demo.sheet.edit.title", ref=ref_name(ref)),
                                i18n.t("demo.sheet.edit.prompt"),
                                self.sheet.raw.get(ref, "") if text is None else text)
            if got is not None:
                self.put(ref, got)
            return ("keep", None) if got is not None else ("drop", None)
        x, y, w = rect
        self.editor = CellEditor(app, x, y, w, self.sheet.raw.get(ref, "") if text is None
                                 else text, bounds=(table.x + 1, table.w - 2))
        try:
            result = app.modal(self.editor.handle, self.editor.draw)
            typed = self.editor.text
        finally:
            self.editor = None
        if not isinstance(result, tuple) or result[0] != "keep":
            app.invalidate()
            return ("drop", None)
        self.put(ref, typed)
        key = result[1]
        if key in ("ENTER", "DOWN"):
            self._step(0, 1)
        elif key == "UP":
            self._step(0, -1)
        elif key == "TAB":
            self._step(1, 0)
        elif key in ("BACKTAB", "SHIFT_TAB"):
            self._step(-1, 0)
        return result

    def _step(self, dc, dr):
        t = self.table
        t.sel = max(0, min(ROWS - 1, t.sel + dr))
        t.sel_col = max(1, min(COLS, t.sel_col + dc))
        self._show_col(t.sel_col)
        self._moved(t.sel, t.sel_col, self.app)

    def sheet_key(self, key, app):
        """Keys the grid gives the sheet first. True when handled."""
        if key in ("ENTER", "F4"):
            self.edit(app)
            return True
        if key in ("DELETE", "BACKSPACE"):
            self.put(self.ref(), "")
            return True
        if key == "CTRL_Z":
            return self.undo() or True
        if key == "CTRL_Y":
            return self.redo() or True
        if len(key) == 1 and key.isprintable() and key not in (" ", "?"):
            self.edit(app, key)
            return True
        return False

    def _capture(self, app, key):
        if app.focused() is self.table and key in ("TAB", "BACKTAB", "SHIFT_TAB"):
            self._step(1 if key == "TAB" else -1, 0)
            return None
        return key


def _span(refs):
    """Cells as short text: ``B2:B9`` for a run in one column or row, else
    names, at most four."""
    refs = list(refs)
    if not refs:
        return ""
    cols = {r[0] for r in refs}
    rows = {r[1] for r in refs}
    if len(refs) > 2 and (len(cols) == 1 or len(rows) == 1):
        a = min(refs, key=lambda r: (r[1], r[0]))
        b = max(refs, key=lambda r: (r[1], r[0]))
        if len(refs) == (b[0] - a[0] + 1) * (b[1] - a[1] + 1):
            return "%s:%s" % (ref_name(a), ref_name(b))
    names = [ref_name(r) for r in refs[:4]]
    return ", ".join(names) + (" …" if len(refs) > 4 else "")


PAGE = PageInfo("sheet", order=80, title="@demo.sheet.title", blurb="@demo.sheet.blurb",
                factory=SheetPage,
                tags=("spreadsheet", "formula", "datatable", "cell", "editor", "chart"))

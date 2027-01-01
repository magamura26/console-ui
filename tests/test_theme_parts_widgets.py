"""The widgets ask for their theme part (``themes.PARTS``).

1. Every bundled theme with its ``"parts"`` taken away (a plain dict of its
   roles) paints each widget cell for cell as before: the dumps equal the
   references recorded from the code before the widgets asked for parts
   (``snapshots/parts_widgets_before``). The parts the bundled themes carry
   are checked by ``test_theme_parts_bundled.py``.
2. A theme that sets every slot of the widget parts to a distinct hex colour:
   each colour shows only in the widgets of its part, the widgets keep no
   catalogue role of their part, and every slot is painted somewhere.
3. Per instance: a ListBox with ``part = "sidebar"`` (registered like
   ``list``) follows ``parts.sidebar`` while a plain ListBox does not; with
   only ``parts.list`` set, both follow it.
4. ``"part"`` in a page spec reaches the widget.

Record the references again (only from code that paints as before):
``CONUI_PARTS_RECORD=1 python -m pytest tests/test_theme_parts_widgets.py``.
"""
import datetime
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import spec, themes                       # noqa: E402
from console_ui.app import App                             # noqa: E402
from console_ui.bytesource import BytesSource              # noqa: E402
from console_ui.forms import LogPanel, StatusLog           # noqa: E402
from console_ui.screen import Screen                       # noqa: E402
from console_ui.testing import Frame                       # noqa: E402
from console_ui.widgets import (Button, CheckTable, DataTable, DatePicker,  # noqa: E402
                                Label, ListBox, Panel, ProgressBar, Select,
                                Table, TextInput, Widget, paint)
from console_ui.widgets_data import PropertyGrid, Tree     # noqa: E402
from console_ui.widgets_ext import HighlightListBox        # noqa: E402
from console_ui.widgets_layout import Flex, Tabs           # noqa: E402
from console_ui.widgets_tree import TreeTable              # noqa: E402
from console_ui.widgets_view import FileViewer             # noqa: E402
from console_ui.widgets_wizard import Wizard               # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REF = os.path.join(HERE, "snapshots", "parts_widgets_before")
RECORD = os.environ.get("CONUI_PARTS_RECORD") == "1"
THEME_DIR = os.path.join(REPO, "console_ui", "themes")

COLS, ROWS = 48, 14


# ---- the widgets ------------------------------------------------------------
def _tcols():
    return [{"title": "Name", "w": 10}, {"title": "Size", "w": 6, "align": "right"},
            {"title": "Kind", "w": 8}]


def _trows():
    return [["alpha", 12, "file"], ["beta", 3, "dir"], ["gamma", 40, "file"],
            ["delta", 7, "link"], ["epsilon", 1, "file"]]


def _table(header="row"):
    t = Table(1, 1, _tcols(), _trows(), w=34, h=11, header=header, footer="5 rows")
    t.sort_col, t.sel = 1, 2
    return t


def _datatable():
    cols = [{"title": "C%d" % i, "w": 6} for i in range(8)]
    rows = [[r * 10 + c for c in range(8)] for r in range(8)]
    t = DataTable(1, 1, cols, rows, w=30, h=10, footer=lambda: "8 rows",
                  select="cell")
    t.col_off, t.sel, t.sel_col, t.sort_col = 1, 1, 2, 2
    return t


def _checktable():
    t = CheckTable(1, 1, _tcols(), _trows(), w=34, h=9)
    t.sel = 1
    return t


class _N:
    def __init__(self, name, size, kids=()):
        self.name, self.size, self.children = name, size, list(kids)


def _roots():
    return [_N("src", 40, [_N("main.py", 12), _N("lib", 25, [_N("a.py", 20)])]),
            _N("docs", 7, [_N("readme", 7)]), _N("setup.py", 1)]


def _treetable():
    t = TreeTable(1, 1, 36, 8, [{"title": "Name", "w": 18},
                                {"title": "Size", "w": 8, "align": "right"}],
                  _roots(), cells=lambda n: (n.name, n.size))
    t.expand_all(t.roots[0])
    t.sort_col, t.sel = 1, 1
    return t


def _tree():
    t = Tree(1, 1, 30, 8, roots=_roots(), label=lambda n: n.name)
    t.frame = "box"
    t.expand_all(t.roots[0])
    t.sel = 2
    return t


def _grid(editing=False):
    g = PropertyGrid(1, 1, 36, 6, items=[
        ("name", "web01", "text"), ("enabled", True, "bool"), ("port", 8089, "int"),
        ("mode", "a", ["a", "b"]), ("x", 1, "int"), ("y", 2, "int"), ("z", 3, "int")])
    g.frame = "box"
    g.sel = 0
    if editing:
        g.editing, g._buf, g._caret = True, "web02", 2
    return g


def _items():
    return ["item %d" % i for i in range(12)]


def _listbox():
    lb = ListBox(1, 1, _items(), sel=2, w=24, h=7)
    return lb


def _hlistbox():
    return HighlightListBox(1, 1, _items(), sel=1, w=24, h=7, highlight=["em 1"])


def _tabs():
    return Tabs(1, 1, 36, 6, pages=[("Files", [Label(3, 3, "page one")]),
                                    ("Search", []), ("Log", [])])


def _panel(frame="box"):
    p = Panel(1, 1, 30, 6, "Panel")
    p.frame = frame
    return p


def _flex():
    f = Flex(1, 1, 30, 6, orientation="v", children=[Label(0, 0, "inside")],
             title="Flex", frame="box")
    return f


def _buttons():
    out = []
    y = 1
    for variant in ("default", "primary", "danger"):
        for style in ("arrows", "brackets", "flat"):
            out.append((Button(1, y, "&" + variant, variant=variant, style=style), False))
            out.append((Button(22, y, "&" + variant, variant=variant, style=style), True))
            y += 1
    out.append((Button(1, y, "&off", disabled=True), False))
    out.append((Button(22, y, "&off", disabled=True), True))
    return out


def _inputs():
    a = TextInput(1, 1, w=30, value="hello world", label="Name")
    a.caret, a.sel_anchor = 8, 2
    b = TextInput(1, 3, w=30, placeholder="type here")
    c = Select(1, 5, ["one", "two"], sel=1, w=20)
    d = Select(1, 7, ["one", "two"], sel=0, w=20)
    e = DatePicker(1, 9, w=16, date=datetime.date(2026, 1, 2))
    f = DatePicker(1, 11, w=16)
    return [(a, True), (b, False), (c, True), (d, False), (e, True), (f, False)]


def _bars():
    out = []
    for y, kw in enumerate(({}, {"label": "inside"}, {"style": "eighth", "value": 43},
                            {"role": "success"}, {"show_pct": False})):
        out.append((ProgressBar(1, 1 + y, w=30, **kw), False))
    return out


def _log(cls):
    lg = cls(1, 1, 36, 8, title="Activity")
    for role in ("info", "ok", "warn", "error", "plain"):
        lg.append(role, "a %s line" % role)
    return lg


_TEXT = ("".join("line %d of the file\n" % i for i in range(30))).encode("ascii")


def _viewer(hexmode=False):
    v = FileViewer(1, 1, 44, 10, source=BytesSource(_TEXT), title="file.txt",
                   hex=hexmode)
    v.line_numbers = not hexmode
    v.match = (25, 31)
    return v


def _wizard():
    steps = [("Name", TextInput(0, 0, w=20), None), ("Done", Label(0, 0, "ok"), None)]
    return Wizard(1, 1, 44, 12, steps, title="Setup")


#: scenario -> (builder returning [(widget, focused)], parts it may paint with).
SCENARIOS = {
    "table_row": (lambda: [(_table(), True)], {"table", "tableHead", "scrollbar"}),
    "table_border": (lambda: [(_table("border"), False)], {"table", "tableHead", "scrollbar"}),
    "datatable": (lambda: [(_datatable(), True)], {"table", "tableHead", "scrollbar"}),
    "checktable": (lambda: [(_checktable(), False)], {"table", "tableHead", "scrollbar"}),
    "treetable": (lambda: [(_treetable(), True)], {"table", "tableHead", "scrollbar"}),
    "listbox_focused": (lambda: [(_listbox(), True)], {"list", "scrollbar"}),
    "listbox": (lambda: [(_listbox(), False)], {"list", "scrollbar"}),
    "hlistbox": (lambda: [(_hlistbox(), True)], {"list", "scrollbar"}),
    "tree": (lambda: [(_tree(), True)], {"tree", "scrollbar"}),
    "tree_idle": (lambda: [(_tree(), False)], {"tree", "scrollbar"}),
    "propertygrid": (lambda: [(_grid(), False)], {"propertyGrid", "scrollbar"}),
    "propertygrid_edit": (lambda: [(_grid(True), True)],
                          {"propertyGrid", "input", "scrollbar"}),
    "tabs_focused": (lambda: [(_tabs(), True)], {"tabs"}),
    "tabs": (lambda: [(_tabs(), False)], {"tabs"}),
    "panel": (lambda: [(_panel(), False)], {"panel"}),
    "panel_rule": (lambda: [(_panel("rule"), False)], {"panel"}),
    "flex": (lambda: [(_flex(), False)], {"panel"}),
    "buttons": (_buttons, {"button"}),
    "inputs": (_inputs, {"input"}),
    "progress": (_bars, {"progress"}),
    "statuslog": (lambda: [(_log(StatusLog), False)], {"log"}),
    "logpanel": (lambda: [(_log(LogPanel), True)], {"log"}),
    "viewer": (lambda: [(_viewer(), True)], {"viewer", "scrollbar"}),
    "viewer_hex": (lambda: [(_viewer(True), False)], {"viewer", "scrollbar"}),
    "wizard": (lambda: [(_wizard(), True)], {"panel", "button", "input"}),
}

#: The parts test 2 sets every slot of.
TESTED = ("tableHead", "table", "list", "tree", "propertyGrid", "tabs", "panel",
          "input", "button", "scrollbar", "progress", "log", "viewer")

#: Roles a scenario still paints with when every slot of its parts is set:
#: meanings (the viewer's status warning, CheckTable's check column, a bar
#: given role="success"), the widgets that paint with a part test 2 does not
#: set (the Stepper of a Wizard) or with none (Label) and the cells no slot
#: covers (a TextInput label's background).
KEPT = {
    "checktable": {"accent", "textDim"},
    "tabs_focused": {"label", "winBg"},
    "tabs": {"label", "winBg"},
    "flex": {"label", "winBg"},
    "inputs": {"winBg"},
    "progress": {"success"},
    "viewer": {"warning"},
    "viewer_hex": {"warning"},
    "wizard": {"accent", "accentFg", "text", "textDim", "winBg"},
}

#: Cells no widget painted (test 2 lays them down first).
BLANK_FG, BLANK_BG = "#fefefe", "#fdfdfd"


def _bundled():
    return sorted(f[:-5] for f in os.listdir(THEME_DIR) if f.endswith(".json"))


def _screen(name, palette, blank=False):
    build, _parts = SCENARIOS[name]
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.palette = palette
    scr = Screen(COLS, ROWS)
    if blank:
        scr.fill(0, 0, COLS, ROWS, " ", BLANK_FG, BLANK_BG)
    for w, focused in build():
        paint(w, scr, palette, app, focused)
    return scr


def draw(name, palette):
    """``Frame.dump(colors=True)`` of scenario ``name`` drawn headless under
    ``palette``."""
    return Frame.from_screen(_screen(name, palette)).dump(colors=True)


def _ref_path(name):
    return os.path.join(REF, name + ".txt")


def _palette(parts, base="syard"):
    pal = themes.Palette(themes.THEMES[base])
    pal.parts = parts
    return pal


def _bare(dump):
    """``dump`` without the blanks at the end of its rows; the colours of
    those cells stand in the blocks below the text."""
    return "\n".join(row.rstrip(" ") for row in dump.split("\n"))


# ---- 1. no parts: as before ---------------------------------------------------
class TestAsBefore(unittest.TestCase):
    maxDiff = None

    def test_every_bundled_theme_paints_as_before(self):
        if RECORD:
            os.makedirs(REF, exist_ok=True)
            for name in SCENARIOS:
                got = draw(name, dict(themes.THEMES["syard"]))
                with open(_ref_path(name), "w", encoding="utf-8", newline="\n") as f:
                    f.write(_bare(got) + "\n")
        for key in _bundled():
            pal = dict(themes.THEMES[key])          # the roles, without "parts"
            for name in SCENARIOS:
                with self.subTest(theme=key, widget=name):
                    with open(_ref_path(name), encoding="utf-8") as f:
                        want = f.read()
                    self.assertEqual(_bare(draw(name, pal)) + "\n", _bare(want))

    def test_a_plain_dict_and_no_palette_paint_as_before(self):
        plain = dict(themes.THEMES["syard"])
        for name in SCENARIOS:
            with self.subTest(widget=name):
                with open(_ref_path(name), encoding="utf-8") as f:
                    want = f.read()
                self.assertEqual(_bare(draw(name, plain)) + "\n", _bare(want))


# ---- 2. every slot set: each colour in its own widgets ------------------------
class TestEverySlot(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.parts, cls.back = {}, {}
        for pi, name in enumerate(TESTED):
            cls.parts[name] = {}
            for si, slot in enumerate(themes.PARTS[name]):
                h = "#%02x%02x%02x" % (0x0b, pi + 1, si + 1)
                cls.parts[name][slot] = h
                cls.back[h] = (name, slot)
        cls.pal = _palette(cls.parts)
        cls.seen = {}
        for name in SCENARIOS:
            scr = _screen(name, cls.pal, blank=True)
            vals = (set(scr.fg) | set(scr.bg)) - {BLANK_FG, BLANK_BG, None}
            cls.seen[name] = vals

    def test_a_colour_shows_only_in_the_widgets_of_its_part(self):
        for name, (_build, allowed) in SCENARIOS.items():
            with self.subTest(widget=name):
                got = {self.back[v][0] for v in self.seen[name] if v in self.back}
                self.assertTrue(got, "no part colour at all")
                self.assertLessEqual(got, allowed)

    def test_no_widget_keeps_a_role_of_its_part(self):
        for name in SCENARIOS:
            with self.subTest(widget=name):
                rest = {v for v in self.seen[name] if v not in self.back}
                self.assertLessEqual(rest, KEPT.get(name, set()))

    def test_every_slot_is_painted_somewhere(self):
        seen = set()
        for vals in self.seen.values():
            seen |= {self.back[v] for v in vals if v in self.back}
        missing = [(n, s) for n in TESTED for s in themes.PARTS[n] if (n, s) not in seen]
        self.assertEqual(missing, [])

    def test_a_given_colour_wins_over_the_part(self):
        # An explicit role (a constructor or a draw_frame argument) is not the part's.
        bar = ProgressBar(0, 0, w=10, role="success", show_pct=False)
        bar.value = 100
        scr = Screen(12, 1)
        bar.draw(scr, self.pal, None, False)
        self.assertEqual(scr.fg[0], "success")
        p = Panel(0, 0, 10, 4, "P", accent="warning")
        scr = Screen(12, 4)
        p.draw(scr, self.pal, None, False)
        self.assertEqual(scr.fg[12], "warning")         # the rail
        lb = ListBox(0, 0, ["a"], w=8, h=4)
        scr = Screen(10, 4)
        lb.draw_frame(scr, None, "danger", "#123456", t=self.pal)
        self.assertEqual((scr.fg[0], scr.bg[0]), ("danger", "#123456"))


# ---- 3. one widget's own part ---------------------------------------------------
class TestInstancePart(unittest.TestCase):

    def setUp(self):
        before = dict(themes._REGISTERED)

        def restore():
            themes._REGISTERED.clear()
            themes._REGISTERED.update(before)
        self.addCleanup(restore)
        themes.register_part("sidebar", like="list")

    def _bgs(self, pal):
        side = ListBox(0, 0, _items(), w=20, h=6)
        side.part = "sidebar"
        plain = ListBox(22, 0, _items(), w=20, h=6)
        scr = Screen(44, 6)
        side.draw(scr, pal, None, False)
        plain.draw(scr, pal, None, False)
        row = 3 * 44                    # an unselected row of both lists
        return set(scr.bg[row:row + 20]), set(scr.bg[row + 22:row + 42])

    def test_only_the_widget_with_the_part_follows_it(self):
        side, plain = self._bgs(_palette({"sidebar": {"bg": "#202020"}}))
        self.assertIn("#202020", side)
        self.assertNotIn("#202020", plain)
        self.assertIn("winBg2", plain)

    def test_the_like_part_reaches_both(self):
        side, plain = self._bgs(_palette({"list": {"bg": "#303030"}}))
        self.assertIn("#303030", side)
        self.assertIn("#303030", plain)

    def test_its_own_value_wins_over_the_like_part(self):
        side, plain = self._bgs(_palette({"list": {"bg": "#303030"},
                                          "sidebar": {"bg": "#202020"}}))
        self.assertIn("#202020", side)
        self.assertNotIn("#303030", side)
        self.assertIn("#303030", plain)


# ---- 4. "part" in a page spec ---------------------------------------------------
class TestSpecPart(unittest.TestCase):

    def setUp(self):
        before = dict(themes._REGISTERED)

        def restore():
            themes._REGISTERED.clear()
            themes._REGISTERED.update(before)
        self.addCleanup(restore)
        themes.register_part("sidebar", like="list")

    def test_the_spec_part_reaches_the_widget(self):
        doc = {"widgets": [{"kind": "listbox", "name": "nav", "x": 0, "y": 0, "w": 20,
                            "h": 6, "items": ["a", "b", "c", "d"], "part": "sidebar"},
                           {"kind": "listbox", "name": "other", "x": 22, "y": 0,
                            "w": 20, "h": 6, "items": ["a", "b", "c", "d"]}]}
        page = spec.load_page(doc)
        widgets = page["widgets"] if isinstance(page, dict) else page
        by = {w.name: w for w in widgets}
        self.assertEqual(by["nav"].part, "sidebar")
        self.assertIsNone(by["other"].part)
        pal = _palette({"sidebar": {"bg": "#202020"}})
        scr = Screen(44, 6)
        by["nav"].draw(scr, pal, None, False)
        by["other"].draw(scr, pal, None, False)
        row = 3 * 44
        self.assertIn("#202020", scr.bg[row:row + 20])
        self.assertNotIn("#202020", scr.bg[row + 22:row + 42])

    def test_a_widget_spec_round_trips_the_part(self):
        w = ListBox(0, 0, ["a"], w=10, h=4)
        w.part = "sidebar"
        back = Widget.from_spec(w.to_spec())
        self.assertEqual(back.part, "sidebar")


if __name__ == "__main__":
    unittest.main()

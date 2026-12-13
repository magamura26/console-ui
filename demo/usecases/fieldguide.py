"""
fieldguide.py: a documentation reader for a made-up observatory, with
pictures inline in the text.

The library's ``MarkdownView`` shows a picture line as its alt text, and
``Image`` knows nothing of Markdown. The reader composes the two: each
chapter is cut at the lines that hold only a picture (``![alt](file)``,
outside fenced code), every run of text between them becomes a frameless
``MarkdownView`` (``Segment``), every picture an ``Image`` with a caption
line under it, and all of it is stacked in one ``ScrollView`` (``DocView``)
so the chapter scrolls as a single document. Heights come from
``markdown.render(text, width).rows`` for text and from the bitmap's aspect
for pictures, measured again whenever the width changes.

Around the document: the chapter list, an outline of the chapter's headings
(a ``Tree``; choosing a heading scrolls there, and the outline follows the
scroll while it does not have the focus), links between chapters with Back
and Forward, and a find box that highlights a word in every piece and jumps
between the hits.

The chapters and pictures live in ``demo/assets/fieldguide/``. The pictures
were drawn by ``draw_pictures()`` below and written once with
``python -m demo.usecases.fieldguide``; the page only reads them.

State kept over a remount (``self.state``): ``doc`` (the chapter shown),
``top`` (its scroll row), ``back`` / ``fwd`` (history: ``(chapter, top)``)
and ``query`` (the find text).
"""
import math
import os
import posixpath
import re

from console_ui import BOLD, ITALIC, i18n, markdown, markup
from console_ui.imagefmt import Bitmap, ImageError, encode_png, load
from console_ui.widgets import Button, Widget, draw_scrollbar, place
from console_ui.widgets_data import Tree
from console_ui.widgets_ext import MarkdownView, SearchInput
from console_ui.widgets_image import Image
from console_ui.widgets_layout import Flex, Rule, ScrollView

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, WheelGrid, focus
from ..registry import PageInfo

__all__ = ["FieldGuidePage", "PAGE", "ASSETS", "ORDER", "split", "Segment", "Caption",
           "DocView", "PickList", "draw_pictures", "write_pictures"]

#: Where the chapters and pictures are.
ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "assets", "fieldguide")
#: Chapters in reading order; any other ``.md`` in the folder follows, sorted.
ORDER = ("index.md", "instrument.md", "skychart.md", "fieldnotes.md", "reader.md")
#: Widest a text column gets, so long lines stay readable on a wide screen.
MEASURE = 92
#: Widest and tallest a picture is drawn, in cells.
FIG_W, FIG_ROWS = 72, 14

_PICTURE = re.compile(r"\s{0,3}!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)\s*$")
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_PICTURE_EXT = (".png", ".gif", ".jpg", ".jpeg", ".bmp")


# --------------------------------------------------------------------------- #
# splitting
# --------------------------------------------------------------------------- #
def split(text):
    """``text`` (Markdown) cut at its picture lines: a list of
    ``("md", text)`` and ``("img", alt, address)`` in reading order. A line
    is a picture line when it holds one picture and nothing else; lines in a
    fenced code block never are. Text pieces that are only blank are
    dropped."""
    parts, buf = [], []

    def flush():
        chunk = "\n".join(buf).strip("\n")
        if chunk.strip():
            parts.append(("md", chunk))
        buf[:] = []

    fence = None
    for line in str(text).splitlines():
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)[0]
            if fence is None:
                fence = mark
            elif fence == mark:
                fence = None
            buf.append(line)
            continue
        pic = None if fence else _PICTURE.match(line)
        if pic:
            flush()
            parts.append(("img", pic.group(1).strip(), pic.group(2)))
        else:
            buf.append(line)
    flush()
    return parts


def chapter_title(text, fallback):
    """The first level-one heading of ``text``, else ``fallback``."""
    for line in str(text).splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def load_library(folder):
    """``{name: (title, text)}`` and the names in reading order, for every
    ``.md`` file in ``folder``. Empty when the folder is missing."""
    try:
        found = sorted(n for n in os.listdir(folder) if n.lower().endswith(".md"))
    except OSError:
        return {}, []
    names = [n for n in ORDER if n in found] + [n for n in found if n not in ORDER]
    lib = {}
    for name in list(names):
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            names.remove(name)
            continue
        lib[name] = (chapter_title(text, name), text)
    return lib, names


# --------------------------------------------------------------------------- #
# widgets
# --------------------------------------------------------------------------- #
class PickList(Widget):
    """A short list of choices: ``▸`` marks the current one, the bar
    follows the keys while the list has the focus. ``on_pick(index, app)``
    on Enter or a click. A scrollbar shows only when the rows overflow."""

    kind = "picklist"
    stretch = "both"
    min_wh = (4, 1)

    def __init__(self, items=(), on_pick=None, bg="winBg"):
        super().__init__(0, 0, 20, max(1, len(items)), frame="none")
        self.items = list(items)
        self.on_pick = on_pick
        self.bg = bg
        self.sel = self.top = 0
        self.current = 0

    def set_current(self, idx):
        self.current = self.sel = max(0, min(int(idx), len(self.items) - 1))

    def _chase(self):
        n, vis = len(self.items), max(1, self.h)
        self.sel = max(0, min(self.sel, n - 1))
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + vis:
            self.top = self.sel - vis + 1
        self.top = max(0, min(self.top, max(0, n - vis)))

    def on_key(self, key, app):
        n = len(self.items)
        step = {"UP": -1, "DOWN": 1, "PGUP": -max(1, self.h), "PGDN": max(1, self.h),
                "HOME": -n, "END": n}.get(key)
        if step is not None and n:
            self.sel = max(0, min(n - 1, self.sel + step))
            self._chase()
            return True
        if key == "ENTER" and n:
            if self.on_pick:
                self.on_pick(self.sel, app)
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        idx = self.top + ly
        if btn == 0 and 0 <= idx < len(self.items):
            self.sel = idx
            if self.on_pick:
                self.on_pick(idx, app)

    def on_wheel(self, d, app):
        if self.items:
            self.sel = max(0, min(len(self.items) - 1, self.sel + d))
            self._chase()
        return True

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        if not focused:
            self.sel = self.current
        self._chase()
        scr.fill(x, y, w, h, " ", "text", self.bg, 0)
        n = len(self.items)
        over = n > h
        iw = w - 1 if over else w
        for r in range(min(h, n - self.top)):
            idx = self.top + r
            yy = y + r
            cur = idx == self.current
            bar = focused and idx == self.sel
            bg = "selBg" if bar else self.bg
            fg = "selFg" if bar else "accent" if cur else "text"
            if bar:
                scr.fill(x, yy, iw, 1, " ", fg, bg, 0)
            if cur:
                scr.put(x, yy, "▸", fg, bg, BOLD)
            scr.text(x + 2, yy, str(self.items[idx]), fg, bg, BOLD if cur else 0,
                     clip=max(0, iw - 2), ellipsis=True)
        if over:
            draw_scrollbar(scr, x + w - 1, y, h, n, h, self.top, focused)


class Sheet(Widget):
    """The paper under the pieces of a document: one colour behind the
    gaps between them."""

    kind = "sheet"

    def __init__(self, bg="winBg2"):
        super().__init__(0, 0, 1, 1, focusable=False, frame="none")
        self.bg = bg

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", "text", self.bg, 0)


class Segment(MarkdownView):
    """One run of text between two pictures: a ``MarkdownView`` with no
    frame, sized to its rows, so it never scrolls by itself. The column a
    ``TextView`` keeps for its scrollbar stays blank; the document's
    scrollbar is the ``ScrollView``'s."""

    kind = "segment"

    def __init__(self, text, on_region=None):
        super().__init__(0, 0, 20, 1, text=text)
        self.frame = "none"
        self.focusable = False
        if on_region is not None:
            self.on_region = on_region

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, False)
        scr.fill(self.x + self.w - 1, self.y, 1, self.h, " ", "text", "winBg2", 0)


class Caption(Widget):
    """The line under a picture: its alt text, centred, in italics."""

    kind = "caption"

    def __init__(self, text):
        super().__init__(0, 0, 20, 1, focusable=False, frame="none")
        self.text = text

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", "textDim", "winBg2", 0)
        scr.text_center(self.x, self.y, self.w, self.text, "textDim", "winBg2", ITALIC,
                        clip=self.w, ellipsis=True)


def figure_rows(bitmap, cols, rows=None):
    """Rows a picture takes at ``cols`` columns: a cell shows two pixels
    stacked, so ``h / w * width / 2``, kept between 4 and ``FIG_ROWS`` and
    under half of a ``rows``-row viewport."""
    if not isinstance(bitmap, Bitmap) or not bitmap.w:
        return 3
    width = max(1, min(cols - 2, FIG_W))
    most = FIG_ROWS if rows is None else max(4, min(FIG_ROWS, rows * 9 // 20))
    return max(4, min(most, int(round(width * bitmap.h / float(bitmap.w) / 2.0))))


class DocView(ScrollView):
    """One chapter as a stack of ``Segment``, ``Image`` and ``Caption``
    widgets in a ``ScrollView``, scrolled as one document.

    ``load(parts, title)`` takes what ``split`` made (pictures already
    resolved to ``(alt, source)`` by the page); ``heads`` is
    ``(level, text, row)`` for every heading, ``links`` ``(segment, region
    id, row)`` for every link, both in rows of the whole stack. The view is
    a focus stop of its own: the arrows and PgUp/PgDn scroll, ``]`` / ``[``
    mark the next / previous link, Enter follows it, ``n`` / ``N`` go to the
    next / previous find hit."""

    kind = "docview"
    focus_self = True

    def __init__(self, page):
        self._ready = False
        super().__init__(0, 0, 40, 10)
        self.page = page
        self.title = ""
        self.sheet = Sheet()
        self.pieces = []            # Segment / Image / Caption, in order
        self.heads, self.links, self.lines = [], [], []
        self.hits = []              # rows with a find hit
        self.hit = -1               # index into hits of the one shown last
        self.link = -1              # index into links of the marked one
        self.pattern = None
        self._laid = None
        self._version = 0
        self._ready = True
        self.body = [self.sheet]

    # ---- content ------------------------------------------------------------
    def load(self, parts, title=""):
        """Show a chapter: ``parts`` as ``("md", text)`` and ``("img", alt,
        source)`` (a ``Bitmap``, a path or None)."""
        self.title = title
        pieces = []
        for part in parts:
            if part[0] == "md":
                seg = Segment(part[1])
                seg.on_region = self._region(seg)
                pieces.append(seg)
            else:
                _kind, alt, source = part
                pic = Image(0, 0, 20, 4, source=source, bg="winBg2")
                pieces.append(pic)
                pieces.append(Caption(alt))
        self.pieces = pieces
        self.body = [self.sheet] + pieces
        self.top = 0
        self.hit = self.link = -1
        self._version += 1
        self._laid = None
        self.set_pattern(self.pattern)
        self.relayout()

    def segments(self):
        return [p for p in self.pieces if isinstance(p, Segment)]

    def images(self):
        return [p for p in self.pieces if isinstance(p, Image)]

    def _region(self, seg):
        def follow(rid, app):
            if rid.isdigit() and int(rid) < len(seg.links):
                self._mark(seg, rid)
                self.page.follow(seg.links[int(rid)], app)
        return follow

    # ---- layout -------------------------------------------------------------
    def _fit_fill(self):
        if getattr(self, "_ready", False):
            self.relayout()

    def relayout(self):
        """Measure and place every piece for the current width. Cheap when
        neither the width, the height nor the chapter changed."""
        cols, rows = self.viewport()
        key = (cols, rows, self._version)
        if key == self._laid:
            return
        self._laid = key
        measure = max(1, min(cols, MEASURE))
        left = (cols - measure) // 2
        heads, links, lines = [], [], []
        y = 1
        for piece in self.pieces:
            if isinstance(piece, Segment):
                doc = markdown.render(piece.text, max(1, measure - 2))
                n = max(1, len(doc.rows))
                place(piece, left + 1, y, max(1, measure - 1), n)
                heads += [(lvl, text, y + r) for lvl, text, r in doc.headings]
                lines += [(y + r, markup.plain(row)) for r, row in enumerate(doc.rows)]
                seen = set()
                for r, regs in enumerate(doc.regions):
                    for rid, _a, _b in regs:
                        if rid not in seen:
                            seen.add(rid)
                            links.append((piece, rid, y + r))
                y += n + 1
            elif isinstance(piece, Image):
                ih = figure_rows(piece.bitmap, cols, rows)
                place(piece, 0, y, cols, ih)
                y += ih
            else:
                place(piece, 0, y, cols, 1)
                y += 2
        self.heads, self.links, self.lines = heads, links, lines
        place(self.sheet, 0, 0, cols, max(rows, y))
        self.hits = [r for r, text in lines if self.pattern and self.pattern.search(text)]
        self._clamp_scroll()

    # ---- moving -------------------------------------------------------------
    def scroll_row(self, row, context=1):
        """Put content row ``row`` near the top (``context`` rows above it)."""
        self.relayout()
        self.top = max(0, min(self.max_scroll(), int(row) - context))
        self._aim = (int(row), self.top)

    def anchor_row(self, anchor):
        """The row of the heading whose anchor is ``anchor``, or None."""
        want = markdown.slug(str(anchor).lstrip("#"))
        self.relayout()
        for _lvl, text, row in self.heads:
            if markdown.slug(text) == want:
                return row
        return None

    def current_head(self):
        """Index into ``heads`` of the section the top row is in, or None."""
        aim = getattr(self, "_aim", None)
        # Near the end a heading cannot reach the top row: while the view
        # stays where a jump put it, the heading jumped to counts.
        at = aim[0] if aim is not None and aim[1] == self.top else self.top + 1
        found = None
        for i, (_lvl, _text, row) in enumerate(self.heads):
            if row <= at:
                found = i
        return found

    def fraction(self):
        m = self.max_scroll()
        return 1.0 if m <= 0 else self.top / float(m)

    # ---- find ---------------------------------------------------------------
    def set_pattern(self, pattern):
        """Highlight ``pattern`` (a compiled regex or None) in every piece."""
        self.pattern = pattern
        for seg in self.segments():
            seg.highlight = pattern
        self.hits = [r for r, text in self.lines if pattern and pattern.search(text)]
        self.hit = -1

    def next_hit(self, d=1, from_top=False):
        """Scroll to the next (``d`` 1) or previous (-1) hit. With
        ``from_top`` the first hit at or below the top row. False with no
        hits."""
        if not self.hits:
            self.hit = -1
            return False
        if from_top:
            later = [i for i, r in enumerate(self.hits) if r >= self.top]
            self.hit = later[0] if later else 0
        elif self.hit < 0:
            later = [i for i, r in enumerate(self.hits) if r > self.top]
            self.hit = (later[0] if later else 0) if d > 0 else len(self.hits) - 1
        else:
            self.hit = (self.hit + d) % len(self.hits)
        self.scroll_row(self.hits[self.hit], context=2)
        return True

    # ---- links --------------------------------------------------------------
    def _mark(self, seg, rid):
        for s in self.segments():
            s.mark()
        if seg is not None:
            seg.mark(rid)
            for i, (s, r, _row) in enumerate(self.links):
                if s is seg and r == rid:
                    self.link = i

    def step_link(self, d):
        """Mark the next (``d`` 1) or previous (-1) link and show it."""
        self.relayout()
        if not self.links:
            return False
        rows = self.viewport()[1]
        if self.link < 0:
            vis = [i for i, l in enumerate(self.links) if self.top <= l[2] < self.top + rows]
            if vis:
                self.link = vis[0] if d > 0 else vis[-1]
            else:
                self.link = 0 if d > 0 else len(self.links) - 1
        else:
            self.link = (self.link + d) % len(self.links)
        seg, rid, row = self.links[self.link]
        self._mark(seg, rid)
        if not self.top <= row < self.top + rows:
            self.scroll_row(row, context=max(1, rows // 3))
        return True

    def marked_link(self):
        if 0 <= self.link < len(self.links):
            seg, rid, _row = self.links[self.link]
            if rid in seg.marked and int(rid) < len(seg.links):
                return seg.links[int(rid)]
        return None

    # ---- input --------------------------------------------------------------
    def on_key(self, key, app):
        rows = self.viewport()[1]
        moves = {"UP": -1, "DOWN": 1, "PGUP": -rows, "PGDN": rows,
                 "HOME": -10 ** 9, "END": 10 ** 9}
        if key in moves:
            self.top = max(0, min(self.max_scroll(), self.top + moves[key]))
            return True
        if key in ("]", "["):
            return self.step_link(1 if key == "]" else -1)
        if key == "ENTER":
            url = self.marked_link()
            if url is not None:
                self.page.follow(url, app)
            return True
        if key in ("n", "N"):
            self.next_hit(1 if key == "n" else -1)
            return True
        if key in ("BACKSPACE", "b"):
            self.page.back(app)
            return True
        if key == "f":
            self.page.forward(app)
            return True
        return False

    # ---- drawing ------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 8 or h < 3:
            return
        border = "borderFocus" if focused else "border"
        if self.title:
            scr.text(x + 2, y, " %s " % self.title, "accent" if focused else "title",
                     "winBg", BOLD, clip=max(0, w - 4), ellipsis=True)
        if self.max_scroll() > 0 and w >= 16:
            pos = " %d%% " % int(round(self.fraction() * 100))
            scr.text(x + w - 2 - len(pos), y + h - 1, pos, border, "winBg", 0)


class OutlineTree(Tree):
    """The chapter's headings. While it does not have the focus the
    selection follows the section the document is scrolled to."""

    kind = "outline"
    doc = None

    def draw(self, scr, t, app, focused):
        doc = self.doc
        if not focused and doc is not None:
            cur = doc.current_head()
            node = None
            if cur is not None:
                for head in _walk(self.roots):
                    if head.index == cur:
                        node = head
                        break
            for i, (n, _d, _m) in enumerate(self.rows()):
                if n is node:
                    self.sel = i
                    break
        super().draw(scr, t, app, focused)
        if len(self.rows()) <= self.h and self.w > 1:
            # Everything shows: the scrollbar column would say nothing.
            scr.fill(self.x + self.w - 1, self.y, 1, self.h, " ", "text", "winBg2", 0)


class _Head:
    """A heading in the outline."""

    __slots__ = ("level", "text", "row", "index", "kids")

    def __init__(self, level, text, row, index):
        self.level, self.text, self.row, self.index = level, text, row, index
        self.kids = []


def _walk(nodes):
    for n in nodes:
        yield n
        for k in _walk(n.kids):
            yield k


def outline(heads, deepest=3):
    """``heads`` (``(level, text, row)``) as a forest of ``_Head`` nodes:
    each heading under the nearest one above it with a lower level."""
    roots, stack = [], []
    for i, (level, text, row) in enumerate(heads):
        if level > deepest:
            continue
        node = _Head(level, text, row, i)
        while stack and stack[-1].level >= level:
            stack.pop()
        (stack[-1].kids if stack else roots).append(node)
        stack.append(node)
    return roots


# --------------------------------------------------------------------------- #
# the page
# --------------------------------------------------------------------------- #
class FieldGuidePage(DemoPage):
    """See the module text."""

    title = "@demo.fieldguide.title"
    help = "@demo.fieldguide.help"
    min_size = (60, 16)

    #: The folder the chapters are read from (a test may point it elsewhere).
    folder = ASSETS

    app = doc = docs = tree = search = count = back_btn = fwd_btn = root = None
    library, names = {}, []

    # ---- state --------------------------------------------------------------
    @property
    def history(self):
        st = self.state
        return st.setdefault("back", []), st.setdefault("fwd", [])

    def bitmap(self, path):
        """The picture at ``path``, decoded once per page object; the path
        itself when it cannot be read (the ``Image`` then shows why)."""
        cache = self.state.setdefault("bitmaps", {})
        if path not in cache:
            try:
                cache[path] = load(path)
            except (ImageError, OSError):
                cache[path] = path
        return cache[path]

    # ---- building -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.library, self.names = load_library(self.folder)
        if not self.names:
            return [Backdrop(), Flex(fill=True, pad=(1, 2), children=[
                Line(t("demo.fieldguide.missing", folder=self.folder), role="warning")])]
        self.doc = DocView(self)
        self.doc.status_hint = t("demo.fieldguide.hint.doc")
        self.docs = PickList([self.library[n][0] for n in self.names], on_pick=self._picked,
                             bg="winBg2")
        self.docs.status_hint = t("demo.fieldguide.hint.chapters")
        self.tree = OutlineTree(0, 0, 24, 8, roots=[], children=lambda n: n.kids,
                                label=lambda n: n.text, on_select=self._headed,
                                on_activate=self._head_enter, lazy=False)
        self.tree.doc = self.doc
        self.tree.status_hint = t("demo.fieldguide.hint.outline")
        self.back_btn = Button(0, 0, t("demo.fieldguide.back"), style="flat",
                               on_activate=self.back)
        self.fwd_btn = Button(0, 0, t("demo.fieldguide.forward"), style="flat",
                              on_activate=self.forward)
        self.search = SearchInput(0, 0, w=30, value=self.state.get("query", ""),
                                  placeholder=t("demo.fieldguide.find.hint"),
                                  on_change=self._typed, on_submit=self._submitted)
        self.search.label = t("demo.fieldguide.find")
        self.count = Line(role="textMuted", align="right")
        toolbar = Flex(orientation="h", gap=1, children=[
            self.back_btn, self.fwd_btn, Line(""), self.search, self.count],
            sizes=["auto", "auto", 1, "1fr", 16])
        left = Flex(orientation="v", children=[
            Rule(0, 0, 20, t("demo.fieldguide.chapters")),
            self.docs,
            Line(""),
            Rule(0, 0, 20, t("demo.fieldguide.outline")),
            self.tree],
            sizes=[1, len(self.names), 1, 1, "1fr"])
        footer = Line(t("demo.fieldguide.keys"), role="textMuted")
        self.root = WheelGrid(
            fill=True, pad=(0, 1), gap=(0, 2),
            columns=[24, "1fr"], rows=[1, "1fr", 1],
            children=[toolbar, left, self.doc, footer],
            cells=[[0, 0, 1, 2], [1, 0], [1, 1], [2, 0, 1, 2]],
            variants=[(110, 30, {"columns": [30, "1fr"]}),
                      (130, 34, {"columns": [34, "1fr"]})])
        self.root.wheel_fallback = self.doc
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        name = self.state.get("doc")
        if name not in self.library:
            name = self.names[0]
        self.show(name, top=self.state.get("top", 0))
        if self.state.get("query"):
            self._typed(self.state["query"], app, jump=False)
        return [Backdrop(), self.root]

    def enter(self, app):
        focus(app, self.doc)
        nav.push_capture(app, self._capture)

    def leave(self, app):
        nav.pop_capture(app, self._capture)
        if self.doc is not None:
            self.state["top"] = self.doc.top

    # ---- what the widgets call ----------------------------------------------
    def show(self, name, anchor=None, top=0):
        """Show chapter ``name`` without touching the history."""
        app = self.app
        had = app.focused() if app is not None else None
        title, text = self.library[name]
        parts = []
        for part in split(text):
            if part[0] == "img":
                path = os.path.normpath(os.path.join(self.folder, part[2]))
                parts.append(("img", part[1], self.bitmap(path)))
            else:
                parts.append(part)
        self.state["doc"] = name
        doc = self.doc
        doc.load(parts, title)
        row = doc.anchor_row(anchor) if anchor else None
        doc.scroll_row(row, context=0) if row is not None else setattr(doc, "top", 0)
        if row is None and top:
            doc.scroll_row(top, context=0)
        self.state["top"] = doc.top
        self.docs.set_current(self.names.index(name))
        self.tree.roots = outline(doc.heads)
        self.tree.sel = self.tree.top = 0
        for root in self.tree.roots:
            self.tree.expand_all(root)
        self.tree.invalidate()
        self._sync()
        # Back and Forward enable and disable themselves, which moves the
        # rest of the focus ring: put the focus back where it was.
        if app is not None and had is not None and app.focused() is not had:
            if getattr(had, "disabled", False) or not focus(app, had):
                focus(app, self.doc)

    def open(self, name, anchor=None, app=None):
        """Go to chapter ``name`` (and heading ``anchor``), remembering where
        we were for Back."""
        back, fwd = self.history
        back.append((self.state.get("doc"), self.doc.top))
        del fwd[:]
        self.show(name, anchor)
        return True

    def follow(self, url, app):
        """A followed link: another chapter, a heading, a picture, or an
        address outside the guide (shown in a toast)."""
        t = i18n.t
        if _SCHEME.match(url):
            app.toast(t("demo.fieldguide.external", url=url), "info", 4)
            return False
        path, _, anchor = url.partition("#")
        if not path:
            row = self.doc.anchor_row(anchor)
            if row is None:
                app.toast(t("demo.fieldguide.noanchor", anchor=anchor), "warning")
                return False
            back, fwd = self.history
            back.append((self.state.get("doc"), self.doc.top))
            del fwd[:]
            self.doc.scroll_row(row, context=0)
            self._sync()
            return True
        here = posixpath.dirname(self.state.get("doc") or "")
        name = posixpath.normpath(posixpath.join(here, path.replace("\\", "/")))
        if name in self.library:
            return self.open(name, anchor or None, app)
        if name.lower().endswith(_PICTURE_EXT):
            app.toast(t("demo.fieldguide.picture", name=name), "info")
        else:
            app.toast(t("demo.fieldguide.nochapter", name=name), "warning")
        return False

    def back(self, app=None):
        back, fwd = self.history
        if not back:
            return False
        fwd.append((self.state.get("doc"), self.doc.top))
        name, top = back.pop()
        self.show(name, top=top)
        return True

    def forward(self, app=None):
        back, fwd = self.history
        if not fwd:
            return False
        back.append((self.state.get("doc"), self.doc.top))
        name, top = fwd.pop()
        self.show(name, top=top)
        return True

    def _sync(self):
        back, fwd = self.history
        self.back_btn.disabled = not back
        self.fwd_btn.disabled = not fwd
        self._count()
        if self.app is not None:
            self.app.invalidate()

    def _count(self):
        doc, t = self.doc, i18n.t
        if not self.state.get("query"):
            self.count.set_text("")
        elif not doc.hits:
            self.count.set_text("[warning]%s[-]" % markup.escape(t("demo.fieldguide.nomatch")))
        else:
            n = doc.hit + 1 if doc.hit >= 0 else 0
            self.count.set_text(markup.escape(t("demo.fieldguide.count", n=n,
                                                total=len(doc.hits))))

    def _picked(self, idx, app):
        name = self.names[idx]
        if name != self.state.get("doc"):
            self.open(name, app=app)
        focus(app, self.doc)

    def _headed(self, node, app):
        self.doc.scroll_row(node.row, context=0)

    def _head_enter(self, node, app):
        self.doc.scroll_row(node.row, context=0)
        focus(app, self.doc)

    def _typed(self, value, app, jump=True):
        self.state["query"] = value
        q = value.strip()
        self.doc.set_pattern(re.compile(re.escape(q), re.I) if q else None)
        if jump and q:
            self.doc.next_hit(1, from_top=True)
        self._count()

    def _submitted(self, value, app):
        self.doc.next_hit(1)
        self._count()

    def _capture(self, app, key):
        if key == "CTRL_F":
            focus(app, self.search)
            return None
        if key in ("F3", "SHIFT_F3"):
            self.doc.next_hit(-1 if key == "SHIFT_F3" else 1)
            self._count()
            return None
        if key == "ALT_b":
            self.back(app)
            return None
        if key == "ALT_n":
            self.forward(app)
            return None
        if key == "ESCAPE":
            return key
        focused = app.focused()
        if key in ("n", "N") and focused is self.doc:
            self.doc.next_hit(1 if key == "n" else -1)
            self._count()
            return None
        return key

    def tick(self, app, now):
        if self.doc is not None:
            self.state["top"] = self.doc.top
            if self.doc.hit >= 0 or self.state.get("query"):
                self._count()
        return False            # the count is a widget write


PAGE = PageInfo("fieldguide", order=50, title="@demo.fieldguide.title",
                blurb="@demo.fieldguide.blurb", factory=FieldGuidePage,
                tags=("markdown", "image", "reader", "docs", "scrollview", "outline", "links"))


# --------------------------------------------------------------------------- #
# the pictures (drawn once, written to demo/assets/fieldguide/)
# --------------------------------------------------------------------------- #
def _hash(*n):
    """A number in [0, 1) from integers, the same on every run."""
    x = 0x9E3779B9
    for v in n:
        x = (x ^ (v + 0x7F4A7C15 + (x << 6) + (x >> 2))) & 0xFFFFFFFF
        x = (x * 0x85EBCA6B) & 0xFFFFFFFF
        x ^= x >> 13
        x = (x * 0xC2B2AE35) & 0xFFFFFFFF
        x ^= x >> 16
    return x / 4294967296.0


def _hexrgb(s):
    s = s.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _lerp(a, b, f):
    return tuple(int(round(a[k] + (b[k] - a[k]) * f)) for k in range(3))


def _ramp(stops, f):
    """Colour at ``f`` (0..1) along ``[(position, "#rrggbb")]``."""
    f = max(0.0, min(1.0, f))
    pts = [(p, _hexrgb(c)) for p, c in stops]
    for (p0, c0), (p1, c1) in zip(pts, pts[1:]):
        if f <= p1:
            return _lerp(c0, c1, 0.0 if p1 == p0 else (f - p0) / (p1 - p0))
    return pts[-1][1]


class _Canvas:
    """RGBA pixels with alpha blending, enough to draw the guide's pictures."""

    def __init__(self, w, h, bg=(0, 0, 0, 0)):
        self.w, self.h = w, h
        self.px = bytearray(bytes(bg) * (w * h))

    def blend(self, x, y, rgb, a=1.0):
        if not (0 <= x < self.w and 0 <= y < self.h) or a <= 0:
            return
        p, i = self.px, (y * self.w + x) * 4
        if a >= 1.0:
            p[i], p[i + 1], p[i + 2], p[i + 3] = rgb[0], rgb[1], rgb[2], 255
            return
        sa = p[i + 3] / 255.0
        oa = a + sa * (1.0 - a)
        for k in range(3):
            p[i + k] = int(round((rgb[k] * a + p[i + k] * sa * (1.0 - a)) / oa))
        p[i + 3] = int(round(oa * 255))

    def rows(self, fn):
        """Fill every row with the colour ``fn(y)``."""
        for y in range(self.h):
            c = fn(y)
            for x in range(self.w):
                self.blend(x, y, c)

    def rect(self, x0, y0, x1, y1, rgb, a=1.0):
        for y in range(max(0, int(y0)), min(self.h, int(y1))):
            for x in range(max(0, int(x0)), min(self.w, int(x1))):
                self.blend(x, y, rgb, a)

    def disc(self, cx, cy, r, rgb, a=1.0):
        for y in range(int(cy - r - 2), int(cy + r + 3)):
            for x in range(int(cx - r - 2), int(cx + r + 3)):
                d = math.hypot(x - cx, y - cy)
                cover = max(0.0, min(1.0, r - d + 0.5))
                self.blend(x, y, rgb, a * cover)

    def line(self, x0, y0, x1, y1, rgb, a=1.0, width=1.0):
        steps = int(max(abs(x1 - x0), abs(y1 - y0)) * 2) + 1
        r = width / 2.0
        for s in range(steps + 1):
            f = s / float(steps)
            cx, cy = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
            if width <= 1.0:
                self.blend(int(round(cx)), int(round(cy)), rgb, a)
            else:
                for y in range(int(cy - r), int(cy + r) + 1):
                    for x in range(int(cx - r), int(cx + r) + 1):
                        if math.hypot(x - cx, y - cy) <= r:
                            self.blend(x, y, rgb, a)

    def bitmap(self):
        return Bitmap(self.w, self.h, bytes(self.px))


def _ridge():
    w, h = 160, 80
    c = _Canvas(w, h)
    sky = [(0.0, "#05071a"), (0.45, "#141a45"), (0.70, "#3b2a66"),
           (0.86, "#8a3f63"), (1.0, "#e0794a")]
    c.rows(lambda y: _ramp(sky, y / (h * 0.78)))
    for i in range(170):
        x, y = int(_hash(i, 1) * w), int(_hash(i, 2) * h * 0.62)
        b = _hash(i, 3) ** 2
        tint = _lerp((255, 255, 255), (255, 214, 170) if i % 3 else (190, 210, 255), 0.5)
        c.blend(x, y, tint, 0.25 + 0.75 * b)
        if b > 0.82:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                c.blend(x + dx, y + dy, tint, 0.35)
    c.disc(130, 15, 7.5, (246, 236, 205))
    c.disc(133.5, 13, 6.8, _ramp(sky, 13 / (h * 0.78)))

    def far(x):
        return 50 + 5 * math.sin(x * 0.045 + 0.6) + 2.5 * math.sin(x * 0.13 + 2.0)

    def near(x):
        return 61 + 7 * math.sin(x * 0.03 + 2.4) + 1.6 * math.sin(x * 0.21)

    for x in range(w):
        for y in range(int(far(x)), h):
            c.blend(x, y, (24, 20, 46))
        for y in range(int(near(x)), h):
            c.blend(x, y, (10, 9, 20))
    gx = 46
    gy = int(near(gx)) - 1
    c.rect(gx - 9, gy - 4, gx + 10, gy + 2, (58, 60, 82))
    c.rect(gx - 6, gy - 2, gx - 3, gy, (255, 184, 92))
    for y in range(int(gy - 13), int(gy - 3)):
        for x in range(gx - 10, gx + 11):
            d = math.hypot(x - gx, (y - (gy - 4)) * 1.0)
            if d <= 9.5 and y <= gy - 4:
                shade = 0.55 + 0.45 * max(0.0, (x - gx + 9) / 19.0)
                c.blend(x, y, _lerp((40, 44, 70), (196, 204, 226), shade))
    c.rect(gx + 1, gy - 13, gx + 3, gy - 4, (16, 14, 30))
    for k in range(5):
        px = 70 + k * 9
        c.blend(px, int(near(px)) + 3, (255, 60, 50), 0.9)
    return c.bitmap()


def _refractor():
    w, h = 160, 80
    c = _Canvas(w, h, (11, 37, 69, 255))
    for x in range(0, w, 8):
        for y in range(h):
            c.blend(x, y, (29, 78, 137) if x % 40 == 0 else (19, 49, 92))
    for y in range(0, h, 8):
        for x in range(w):
            c.blend(x, y, (29, 78, 137) if y % 40 == 0 else (19, 49, 92))
    base, fork, tube = (155, 123, 255), (79, 209, 197), (217, 226, 236)
    c.rect(62, 64, 98, 74, base)
    c.rect(56, 73, 104, 76, (120, 96, 210))
    c.rect(66, 36, 70, 65, fork)
    c.rect(90, 36, 94, 65, fork)
    px, py = 80, 40
    ang = math.radians(-28)
    ux, uy = math.cos(ang), math.sin(ang)
    x0, y0 = px - ux * 26, py - uy * 26
    x1, y1 = px + ux * 46, py + uy * 46
    c.line(x0, y0, x1, y1, tube, width=11)
    c.line(px + ux * 34, py + uy * 34, x1 + ux * 6, y1 + uy * 6, (150, 164, 182), width=12)
    nx, ny = -uy, ux
    c.line(x0 + nx * -9 + ux * 10, y0 + ny * -9 + uy * 10,
           x0 + nx * -9 + ux * 34, y0 + ny * -9 + uy * 34, (120, 220, 140), width=3)
    c.line(x0 - ux * 6, y0 - uy * 6, x0 + ux * 2, y0 + uy * 2, (240, 170, 60), width=6)
    c.disc(px, py, 3, (60, 70, 90))
    marks = [((x1 + ux * 3, y1 + uy * 3 - 12), (240, 80, 80)),
             ((x0 - ux * 4, y0 - uy * 4 + 9), (245, 175, 60)),
             ((x0 + nx * -9 + ux * 22, y0 + ny * -9 + uy * 22 - 6), (120, 220, 140)),
             ((60, 48), fork), ((80, 69), base)]
    for (mx, my), col in marks:
        c.disc(mx, my, 4.2, (255, 255, 255))
        c.disc(mx, my, 3.0, col)
    return c.bitmap()


def _chart():
    w, h = 140, 120
    c = _Canvas(w, h, (16, 20, 31, 255))
    cx, cy, r = 70, 60, 56
    c.disc(cx, cy, r + 1.5, (108, 142, 173))
    c.disc(cx, cy, r, (12, 26, 43))
    for k in range(4):
        a = k * math.pi / 2
        c.line(cx + math.cos(a) * (r - 4), cy + math.sin(a) * (r - 4),
               cx + math.cos(a) * (r + 3), cy + math.sin(a) * (r + 3), (160, 190, 215), width=2)
    for i in range(230):
        a, d = _hash(i, 7) * 2 * math.pi, math.sqrt(_hash(i, 8)) * (r - 2)
        b = _hash(i, 9) ** 3
        c.blend(int(cx + math.cos(a) * d), int(cy + math.sin(a) * d), (200, 215, 240),
                0.2 + 0.6 * b)
    lantern = [(62, 46), (76, 44), (78, 58), (63, 60)]
    heron = [(79, 63), (86, 70), (95, 74), (99, 83), (93, 91), (100, 98), (108, 101)]
    line_col = (59, 110, 165)
    for pts, closed in ((lantern, True), (heron, False)):
        seq = pts + ([pts[0]] if closed else [])
        for (ax, ay), (bx, by) in zip(seq, seq[1:]):
            c.line(ax, ay, bx, by, line_col, 0.9)
    for (sx, sy) in lantern:
        c.disc(sx, sy, 2.2, (255, 244, 214))
    for k, (sx, sy) in enumerate(heron):
        c.disc(sx, sy, 1.4 + (0.8 if k in (0, 3) else 0), (214, 228, 255))
    for i in range(40):
        a, d = _hash(i, 11) * 2 * math.pi, _hash(i, 12) * 5
        c.blend(int(96 + math.cos(a) * d), int(79 + math.sin(a) * d), (230, 236, 255), 0.55)
    c.disc(40, 84, 2.0, (255, 150, 90))
    return c.bitmap()


def _spectrum():
    w, h = 200, 40
    c = _Canvas(w, h)
    hues = [(0.0, "#3a0070"), (0.10, "#5a10c0"), (0.22, "#2040ff"), (0.36, "#00b8ff"),
            (0.48, "#20e060"), (0.62, "#ffe800"), (0.76, "#ff8c00"), (0.90, "#ee1010"),
            (1.0, "#500000")]
    lines = [(0.13, 0.7), (0.27, 0.9), (0.335, 0.4), (0.49, 0.8), (0.555, 0.5),
             (0.71, 0.95), (0.86, 0.6)]
    for x in range(w):
        f = x / (w - 1.0)
        col = _ramp(hues, f)
        dark = 0.0
        for at, depth in lines:
            dark = max(dark, depth * max(0.0, 1.0 - abs(f - at) * w / 1.6))
        col = _lerp(col, (0, 0, 0), dark)
        for y in range(h):
            edge = min(y, h - 1 - y) / 6.0
            c.blend(x, y, col, max(0.0, min(1.0, edge)))
    return c.bitmap()


def _moon():
    s = 96
    c = _Canvas(s, s)
    m, r = (s - 1) / 2.0, 40.0
    for y in range(s):
        for x in range(s):
            d = math.hypot(x - m, y - m)
            if d > r + 1:
                glow = max(0.0, 1.0 - (d - r) / 7.0)
                c.blend(x, y, (250, 240, 210), 0.22 * glow * glow)
                continue
            limb = 1.0 - 0.38 * (d / r) ** 2
            base = _lerp((120, 116, 108), (232, 228, 214), limb)
            c.blend(x, y, base, max(0.0, min(1.0, r - d + 0.5)))
    maria = [(34, 36, 13), (52, 30, 9), (58, 52, 11), (40, 58, 8), (66, 40, 6)]
    for mx, my, mr in maria:
        for y in range(int(my - mr - 1), int(my + mr + 2)):
            for x in range(int(mx - mr - 1), int(mx + mr + 2)):
                if math.hypot(x - m, y - m) <= r - 1:
                    f = max(0.0, min(1.0, (mr - math.hypot(x - mx, y - my)) / 3.0))
                    c.blend(x, y, (110, 108, 104), 0.45 * f)
    craters = [(62, 66, 4.5), (28, 50, 3.0), (48, 72, 3.5), (70, 26, 2.5), (38, 26, 2.2),
               (56, 58, 2.0), (24, 64, 2.4), (74, 54, 2.8)]
    for cx, cy, cr in craters:
        c.disc(cx + 0.8, cy + 0.8, cr + 0.6, (244, 240, 228), 0.7)
        c.disc(cx, cy, cr, (96, 92, 88), 0.75)
    return c.bitmap()


def _layout():
    w, h = 160, 90
    c = _Canvas(w, h, (24, 24, 37, 255))
    c.rect(20, 4, 140, 86, (60, 62, 86))
    c.rect(21, 5, 139, 85, (30, 31, 46))
    c.rect(134, 6, 138, 84, (44, 46, 66))
    c.rect(134, 10, 138, 30, (140, 146, 190))
    text_c, pic_c = (110, 160, 255), (255, 160, 80)
    y = 9

    def text_block(y, n):
        c.rect(24, y, 27, y + n * 4 - 1, text_c)
        for k in range(n):
            ln = 70 + int(_hash(y, k) * 30)
            c.rect(31, y + k * 4, 31 + ln, y + k * 4 + 2, (200, 204, 220))
        return y + n * 4 + 3

    def picture(y, hh, kind):
        c.rect(24, y, 27, y + hh, pic_c)
        for yy in range(y, y + hh):
            for xx in range(46, 116):
                f = (yy - y) / float(hh)
                if kind == 0:
                    col = _ramp([(0, "#1b2a6b"), (0.7, "#7a3c80"), (1, "#f08a4b")], f)
                    if yy > y + hh * 0.7 + 3 * math.sin(xx * 0.2):
                        col = (14, 12, 28)
                else:
                    col = _ramp([(0, "#2a6b4f"), (1, "#c8e86b")], (xx - 46) / 70.0)
                    if (xx // 6) % 2 and yy < y + hh - ((xx * 7) % hh):
                        col = (24, 40, 36)
                c.blend(xx, yy, col)
        c.rect(60, y + hh + 2, 102, y + hh + 4, (150, 150, 170))
        return y + hh + 8

    y = text_block(y, 3)
    y = picture(y, 16, 0)
    y = text_block(y, 2)
    y = picture(y, 12, 1)
    text_block(y, 2)
    return c.bitmap()


#: file name -> drawing function, for ``draw_pictures``.
PICTURES = (("ridge.png", _ridge), ("refractor.png", _refractor), ("chart.png", _chart),
            ("spectrum.png", _spectrum), ("moon.png", _moon), ("layout.png", _layout))


def draw_pictures():
    """``{file name: Bitmap}`` for every picture of the guide."""
    return {name: fn() for name, fn in PICTURES}


def write_pictures(folder=ASSETS):
    """Draw every picture and write it to ``folder`` as PNG; returns the
    paths written."""
    os.makedirs(folder, exist_ok=True)
    out = []
    for name, bm in draw_pictures().items():
        path = os.path.join(folder, name)
        with open(path, "wb") as fh:
            fh.write(encode_png(bm))
        out.append(path)
    return out


if __name__ == "__main__":
    for p in write_pictures():
        print(p)

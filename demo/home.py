"""
home.py: the Home page, the demo's main menu.

What is on it, top to bottom:

* a hero band: a plasma ``Shader`` in deep shades of the theme, the product
  name in ``BigText`` over it, one subtitle line with the version;
* beside the band (from 100x30 up) a live preview: the highlighted page
  running in a thumbnail ``AppView``;
* a search box that filters by title, blurb, tag and id as you type;
* three lists, Features / Use cases / Lab, made from ``app.registry``;
* one line with the main keys.

Using it: the arrows move the highlight (left and right change list),
Enter or a double click opens the page, typing anywhere goes to the search
box, Esc clears the search. A click on the preview opens the page too.

The layout is one ``Grid`` with ``variants``: the base is the small screen
(no preview), each variant adds the preview at a larger size. Below
``min_size`` the kit's size card shows.

State that outlives a remount (``self.state``): ``query`` (the search
text), ``section`` (the list the highlight is in) and ``picks`` (the page
id last highlighted in each section).

Recursion: the preview builds the *page* with ``demo.build(page=id)``, so it
never shows Home. A page that shows the demo inside itself still ends:
``AppView`` stops drawing at its ``max_depth``, and ``tick`` here only
advances a preview that a draw has already built, so no app is ever built
from a tick.
"""
import sys
import time

from console_ui import BOLD, __version__, i18n, markup
from console_ui.screen import Screen, display_width
from console_ui.themes import THEMES
from console_ui.widgets import Widget
from console_ui.widgets_ext import SearchInput
from console_ui.widgets_layout import Flex, Grid

from . import nav
from .kit.appview import AppView
from .kit.bigtext import ROWS as BIG_ROWS
from .kit.bigtext import BigText
from .kit.color import hex_of, mix, to_rgb
from .kit.page import DemoPage
from .kit.shader import Effect, Plasma, Shader
from .kit.widgets import Backdrop, Line, focus
from .registry import SECTIONS

__all__ = ["HomePage", "HomeGrid", "Hero", "HeroPlasma", "Preview", "PageList"]

_BLACK = (0, 0, 0)
_WHITE = (255, 255, 255)

#: Rows of the hero band where there is no preview beside it.
HERO_ROWS = 7
#: Seconds a new highlight must stand before the preview is rebuilt for it.
PREVIEW_DELAY = 0.15
#: Seconds between two turns of the page in the preview (its own loop pass:
#: its clock, its animation, its live data). 0: a turn on every tick.
PREVIEW_TICK = 0.2
#: Pages the preview keeps built after the highlight moved on (see
#: ``Preview.show``). 0: build a page again whenever it is highlighted.
KEEP_APPS = 6
#: Seconds between two frames of the hero's plasma (``anim_interval``).
HERO_FRAME = 0.1
#: Pages whose first build is slow. Their modules have a ``warm(app)`` that
#: fills the caches that build reads; a live app runs them in one worker
#: once Home has ticked, so those pages open at once later. Only pages of
#: the app's registry take part. An empty tuple turns this off.
WARM_UP = ("logs", "pictures")
#: ``(min inner cols, min inner rows, preview cols, preview rows)``: the
#: preview is a thumbnail, so it shows an app of twice that size.
PREVIEW_SIZES = ((98, 27, 40, 12), (128, 36, 50, 15), (168, 46, 60, 18))


class _Shaded(dict):
    """``(colour, shade)`` -> the hex of ``colour`` darkened by ``shade``,
    for ``#rrggbb`` colours (a role depends on the palette: not kept)."""

    def __missing__(self, key):
        if len(self) > 4096:
            self.clear()
        color, shade = key
        v = self[key] = hex_of(mix(to_rgb({}, color), _BLACK, shade))
        return v


_SHADED = _Shaded()
_NARROW = {}        # text -> every character is one cell wide


def _ink(scr, palette, x, y, text, fg, at=0, shade=0.35):
    """Write ``text`` over a picture: each cell keeps the colour that was
    under it, darkened by ``shade``, as its background."""
    cols = scr.cols
    if not 0 <= y < scr.rows:
        return
    under = scr.bg
    a, b = max(0, x), min(cols, x + len(text))
    if a >= b:
        return
    narrow = _NARROW.get(text)
    if narrow is None:
        if len(_NARROW) > 256:
            _NARROW.clear()
        narrow = _NARROW[text] = all(display_width(c) == 1 for c in text)
    if narrow:
        # one cell per character: the row in one go
        row = y * cols
        shaded = _SHADED
        bgs = [shaded[c, shade] if type(c) is str and c.startswith("#")
               else hex_of(mix(to_rgb(palette, c), _BLACK, shade))
               for c in under[row + a:row + b]]
        scr.cells(a, y, list(text[a - x:b - x]), fg, bgs, at)
        return
    for i, ch in enumerate(text):
        xx = x + i
        if 0 <= xx < cols:
            was = to_rgb(palette, under[y * cols + xx])
            scr.put(xx, y, ch, fg, hex_of(mix(was, _BLACK, shade)), at)


# --------------------------------------------------------------------------- #
class HeroPlasma(Effect):
    """The kit's plasma in deep shades of the theme's accent colours, so
    light text reads on it in a dark and in a light theme alike."""

    ROLES = ("accent", "info", "secondary")

    def __init__(self, speed=0.55, scale=0.75):
        self.speed, self.scale = speed, scale
        self._key = None
        self._plasma = Plasma(stops=("#06060c", "#2a2a66"), speed=speed, scale=scale)

    def prepare(self, palette):
        key = tuple(to_rgb(palette, role) for role in self.ROLES)
        if key != self._key:
            self._key = key
            a, b, c = key
            stops = [hex_of(mix(a, _BLACK, 0.86)), hex_of(mix(a, _BLACK, 0.50)),
                     hex_of(mix(b, _BLACK, 0.62)), hex_of(mix(c, _BLACK, 0.80))]
            self._plasma = Plasma(stops=stops, speed=self.speed, scale=self.scale, levels=48)
            self.version += 1
        self._plasma.prepare(palette)

    def frame(self, w, h, t):
        return self._plasma.frame(w, h, t)


class Hero(Widget):
    """The band at the top: plasma, the name in block letters, the subtitle.

    With room below the name the two text lines sit under it; in a low band
    they move to its right; in a band too small for block letters the name
    is plain bold text."""

    kind = "hero"
    stretch = "both"

    def __init__(self, title, subtitle="", detail=""):
        super().__init__(0, 0, 40, HERO_ROWS, focusable=False)
        self.title, self.subtitle, self.detail = title, subtitle, detail
        self.shader = Shader(0, 0, 40, HERO_ROWS, HeroPlasma())
        self.shader.step = HERO_FRAME       # the plasma's frame rate, keys or not
        self.big = BigText(0, 0, title, colors=("#ffffff",))
        self._tint = None

    @property
    def animating(self):
        return self.shader.animating

    def tint(self, palette):
        """The light shade of the accent the name fades into."""
        tint = hex_of(mix(to_rgb(palette, "accent"), _WHITE, 0.55))
        if tint != self._tint:
            self._tint = tint
            self.big.colors = ("#ffffff", tint)
        return tint

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        sh = self.shader
        sh.x, sh.y, sh.w, sh.h = x, y, w, h
        sh.draw(scr, t, app, False)
        tint = self.tint(t)
        lines = [(s, fg) for s, fg in ((self.subtitle, "#ffffff"), (self.detail, tint)) if s]
        big = self.big
        tw = big.text_width()
        pad = 3 if w >= tw + 8 else 1
        with scr.clip(x, y, w, h):
            if h < BIG_ROWS + 2 or w < tw + 2 * pad:
                top = y + max(0, (h - 1 - len(lines)) // 2)
                _ink(scr, t, x + pad, top, self.title, "#ffffff", BOLD)
                for n, (s, fg) in enumerate(lines):
                    _ink(scr, t, x + pad, top + 1 + n, s, fg)
                return
            under = h >= BIG_ROWS + 3 + len(lines)
            block = BIG_ROWS + (1 + len(lines) if under and lines else 0)
            top = y + (h - block) // 2
            big.x, big.y = x + pad, top
            big.draw(scr, t, app, False)
            if under:
                for n, (s, fg) in enumerate(lines):
                    _ink(scr, t, x + pad, top + BIG_ROWS + 1 + n, s, fg)
                return
            # A low band: the lines go right of the name, ending on its last row.
            room = w - tw - 2 * pad - 3
            fit = [(s, fg) for s, fg in lines if display_width(s) <= room]
            for n, (s, fg) in enumerate(fit):
                _ink(scr, t, x + w - pad - display_width(s),
                     top + BIG_ROWS - len(fit) + n, s, fg)


# --------------------------------------------------------------------------- #
class Preview(Widget):
    """The highlighted page, live, as a thumbnail.

    ``want(page_id)`` names the page; the inner app is built by the next
    draw, straight away for the first page and in a static app, else once
    the highlight has stood for ``PREVIEW_DELAY`` (holding an arrow key
    must not build a page per repeat). ``view`` is the ``AppView``."""

    kind = "preview"
    stretch = "both"

    def __init__(self, home, app, message=""):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.home, self.app = home, app
        self.message = message
        self.view = AppView(0, 0, 40, 12, mode="thumb", theme=app.theme_key)
        self.view.keep_frames = True        # composed again only when the page in it moved
        self.page_id = None         # the page the view shows
        self.wanted = None          # the page it should show
        self.since = 0.0
        self.turn = None            # clock time of the inner app's last turn

    @property
    def animating(self):
        return self.page_id is not None and self.view.animating

    def want(self, page_id):
        if page_id == self.wanted:
            return
        self.wanted = page_id
        if self.app.static or page_id is None or self.page_id is None:
            self.show(page_id)
        else:
            self.since = self.app.clock()

    def show(self, page_id):
        """Switch the view to ``page_id`` now (None empties it). Outside a
        static app the page shown before is kept (``KEEP_APPS`` of them, on
        the Home page's state), so coming back to it shows it at once, where
        it had got to, instead of building it again."""
        view = self.view
        kept = self.kept_apps()
        if kept is not None and self.page_id is not None and view.inner is not None:
            key = (self.page_id, i18n.lang)
            kept.pop(key, None)
            kept[key] = (view.inner, view.kept_frame())
            while len(kept) > KEEP_APPS:
                kept.pop(next(iter(kept)))
        self.wanted = self.page_id = page_id
        if page_id is None:
            view.make = None
            view.set_app(None)
            return
        outer = self.app

        def make(cols, rows):
            from . import build
            return build(cols, rows, static=outer.static, page=page_id,
                         registry=outer.registry, recording=outer.recording)

        view.reset(make)
        again = kept.pop((page_id, i18n.lang), None) if kept is not None else None
        if again is not None and (again[0].cols, again[0].rows) == view.inner_size():
            view.set_app(*again)

    def kept_apps(self):
        """``{(page id, language): App}`` of the pages shown before, oldest
        first; None in a static app (every page is built afresh there)."""
        state = getattr(self.home, "state", None)
        if self.app.static or not KEEP_APPS or state is None:
            return None
        return state.setdefault("preview_apps", {})

    def tick(self, now):
        """Switch to a highlight that has settled, then give the inner app
        its turn, at most every ``PREVIEW_TICK`` seconds of the app's clock
        (on every tick in a static app, whose clock stands still). Only an
        inner app a draw has built is advanced. True when something moved."""
        moved = False
        if self.wanted != self.page_id and now - self.since >= PREVIEW_DELAY:
            self.show(self.wanted)
            moved = True
        if self.page_id is not None and self.view.inner is not None:
            turn = self.turn
            if (self.app.static or turn is None or now < turn
                    or now - turn >= PREVIEW_TICK - 1e-9):
                self.turn = now
                before = self.view.changes
                self.view.tick()
                moved = moved or self.view.changes != before
        return moved

    def on_click(self, app, lx, ly, btn=0):
        if btn == 0 and self.page_id is not None:
            self.home.open(app)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        if self.page_id is None:
            scr.fill(x, y, w, h, " ", "textMuted", "winBg2", 0)
            scr.text_center(x, y + h // 2, w, self.message, "textMuted", "winBg2", 0,
                            clip=w, ellipsis=True)
            return
        view = self.view
        if view.theme != app.theme_key:
            view.set_theme(app.theme_key)
        view.x, view.y, view.w, view.h = x, y, w, h
        view.draw(scr, t, app, False)


# --------------------------------------------------------------------------- #
class PageList(Widget):
    """The pages of one section: a caption rule, then one row per page with
    its title and as much of its blurb as fits.

    Only the list the highlight is in shows it: a full bar while the list
    has the focus, a quiet one while the search box has it."""

    kind = "pages"
    stretch = "both"
    min_wh = (6, 2)

    def __init__(self, home, section, label):
        super().__init__(0, 0, 24, 6, focusable=False)
        self.home, self.section, self.label = home, section, label
        self.rows = []              # the PageInfo shown, after the filter
        self.total = 0              # pages in the section, before it
        self.sel = self.top = 0
        self.terms = ()             # search words, lower case, to mark
        self.empty, self.nomatch = "", ""
        self.status_hint = ""
        self._clicked = None        # (row index, time) of the last click

    def set_rows(self, rows, total, pick=None, terms=()):
        """Show ``rows``; keep the highlight on the page with id ``pick``
        when it is among them, else put it on the first."""
        self.rows, self.total, self.terms = list(rows), total, tuple(terms)
        ids = [p.id for p in self.rows]
        self.sel = ids.index(pick) if pick in ids else 0
        self.top = 0
        self.focusable = bool(self.rows)

    def visible(self):
        return max(0, self.h - 1)

    def _chase(self):
        n, vis = len(self.rows), self.visible()
        self.sel = max(0, min(self.sel, n - 1))
        top = min(self.top, self.sel)
        if vis > 0:
            top = max(top, self.sel - vis + 1)
        self.top = max(0, min(top, max(0, n - vis)))

    def select(self, idx):
        """Move the highlight to row ``idx`` of this list."""
        if not self.rows:
            return
        self.sel = max(0, min(int(idx), len(self.rows) - 1))
        self._chase()
        self.home.pick(self.section, self.rows[self.sel].id)

    # ---- input --------------------------------------------------------------
    def on_key(self, key, app):
        n, home = len(self.rows), self.home
        if key == "UP" and self.sel <= 0:
            home.focus_search(app)
            return True
        step = {"UP": -1, "DOWN": 1, "PGUP": -max(1, self.visible()),
                "PGDN": max(1, self.visible()), "HOME": -n, "END": n}.get(key)
        if step is not None:
            self.select(self.sel + step)
            return True
        if key == "ENTER":
            home.open(app)
            return True
        if key in ("LEFT", "RIGHT"):
            home.hop(self, -1 if key == "LEFT" else 1, app)
            return True
        if key == "BACKSPACE" or (len(key) == 1 and key.isprintable() and key != "?"):
            home.type(key, app)         # typing anywhere is a search
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        idx = self.top + ly - 1
        if btn or not 0 <= idx < len(self.rows):
            self._clicked = None
            return
        now = time.monotonic()
        last = self._clicked
        twice = last is not None and last[0] == idx and now - last[1] <= app.DOUBLE_CLICK_SECS
        self._clicked = None if twice else (idx, now)
        self.select(idx)
        if twice:
            self.home.open(app)

    def on_wheel(self, d, app):
        self.select(self.sel + d)
        return True

    # ---- drawing ------------------------------------------------------------
    _texts = (None, None)       # (key, texts()) of the last draw

    def texts(self, w):
        """``(title_w, blurb_w, [(title, blurb)])`` for every row at width
        ``w``: one title column for the section, the blurb in what is left,
        each fitted with an ellipsis. Kept until the rows, the width or the
        language change."""
        key = (len(self.rows), w, i18n.lang)
        kept = self._texts
        if kept[0] is not None and kept[0][0] is self.rows and kept[0][1] == key:
            return kept[1]
        inner = w - 3
        titles = [nav.page_title(p) for p in self.rows]
        title_w = max(display_width(s) for s in titles)
        blurb_w = inner - title_w - 2
        if blurb_w < 8:
            title_w, blurb_w = inner, 0
        fit = Screen.fit
        texts = [(fit(s, title_w, ellipsis=True),
                  fit(nav.page_blurb(p), blurb_w, ellipsis=True) if blurb_w else "")
                 for s, p in zip(titles, self.rows)]
        got = (title_w, blurb_w, texts)
        object.__setattr__(self, "_texts", ((self.rows, key), got))
        return got

    def _mark(self, scr, x, y, shown, bg):
        """Repaint what the search words match in ``shown``."""
        low = shown.lower()
        for term in self.terms:
            at = low.find(term)
            while at >= 0:
                scr.text(x + display_width(shown[:at]), y, shown[at:at + len(term)],
                         "hotkey", bg, BOLD)
                at = low.find(term, at + len(term))

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        home = self.home
        if focused and home.section != self.section:
            home.activate(self.section)         # Tab or a click brought the focus
        active = bool(self.rows) and home.section == self.section
        bg = "winBg"
        scr.fill(x, y, w, h, " ", "text", bg, 0)
        self._chase()
        vis = self.visible()
        # the caption rule: name left, count and scroll marks right
        scr.rule(x, y, w, self.label, "borderFocus" if focused else "border", bg, "single",
                 "accent" if active else "title")
        count = ("%d" % self.total if len(self.rows) == self.total
                 else "%d/%d" % (len(self.rows), self.total))
        if self.top > 0:
            count += " ▲"
        if self.top + vis < len(self.rows):
            count += " ▼"
        tail = " %s " % count
        if self.total and w >= display_width(self.label) + display_width(tail) + 6:
            scr.text(x + w - 1 - display_width(tail), y, tail, "textMuted", bg, 0)
        if not self.rows:
            if h > 1:
                scr.text(x + 2, y + 1, self.nomatch if self.total else self.empty,
                         "textMuted", bg, 0, clip=max(0, w - 3), ellipsis=True)
            return
        # one title column for the section, the blurb in what is left
        title_w, blurb_w, texts = self.texts(w)
        for r, info in enumerate(self.rows[self.top:self.top + vis]):
            yy = y + 1 + r
            on = active and self.top + r == self.sel
            bar = on and focused
            row_bg = "selBg" if bar else "winBg2" if on else bg
            title_fg = "selFg" if bar else "accent" if on else "text"
            blurb_fg = "selFg" if bar else "textDim" if on else "textMuted"
            if on:
                scr.fill(x, yy, w, 1, " ", title_fg, row_bg, 0)
                scr.put(x, yy, "▸", title_fg, row_bg, BOLD)
            title, blurb = texts[self.top + r]
            scr.text(x + 2, yy, title, title_fg, row_bg, BOLD if on else 0)
            if blurb:
                scr.text(x + 4 + title_w, yy, blurb, blurb_fg, row_bg, 0)
            if self.terms and not bar:
                self._mark(scr, x + 2, yy, title, row_bg)
                if blurb:
                    self._mark(scr, x + 4 + title_w, yy, blurb, row_bg)


class HomeGrid(Grid):
    """The page's grid. The library hands a wheel turn to a direct child
    only, and the lists sit one layout deeper: here it goes to the list the
    highlight is in, wherever the pointer is."""

    home = None

    def on_wheel(self, d, app):
        home = self.home
        for plist in (home.lists if home is not None else ()):
            if plist.section == home.section and plist.rows:
                return plist.on_wheel(d, app)
        return False


# --------------------------------------------------------------------------- #
_warmed = False


def warm_up(app):
    """Start the ``WARM_UP`` worker: once per process, in a live app only
    (neither static nor recording, so snapshots and recordings never depend
    on a thread). True when it started."""
    global _warmed
    if _warmed or not WARM_UP or not getattr(app, "live", False):
        return False
    reg = getattr(app, "registry", None)
    infos = [reg.find(page_id) for page_id in WARM_UP] if reg is not None else []
    mods = [sys.modules.get(getattr(info, "module", None) or "") for info in infos]
    fns = [m.warm for m in mods if callable(getattr(m, "warm", None))]
    if not fns:
        return False
    _warmed = True

    def work(worker):
        for fn in fns:
            if worker.cancelled:
                return
            fn(app)

    app.run_worker(work)
    return True


class HomePage(DemoPage):
    """The main menu; see the module text."""

    title = "@demo.home.title"
    help = "@demo.home.help"
    min_size = (60, 14)
    tick_interval = 0.1
    anim_interval = HERO_FRAME

    app = None
    hero = preview = search = status = caption = footer = root = None
    lists = ()

    # ---- state --------------------------------------------------------------
    @property
    def query(self):
        return self.state.get("query", "")

    @property
    def section(self):
        """The section the highlight is in."""
        found = self.state.get("section")
        return found if found in SECTIONS else SECTIONS[0]

    @property
    def picks(self):
        return self.state.setdefault("picks", {})

    def highlight(self):
        """The ``PageInfo`` under the highlight, or None when no list shows
        a page."""
        for plist in self.lists:
            if plist.section == self.section and plist.rows:
                return plist.rows[plist.sel]
        return None

    @staticmethod
    def words(info):
        """What the search looks through for a page, lower case."""
        return " ".join((nav.page_title(info), nav.page_blurb(info), info.id)
                        + tuple(info.tags)).lower()

    def matches(self, registry):
        """``{section: [PageInfo]}`` of the pages every search word is in."""
        terms = self.query.lower().split()
        by = registry.by_section() if registry else {}
        return {s: [p for p in by.get(s, ()) if all(term in self.words(p) for term in terms)]
                for s in SECTIONS}

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        reg = app.registry
        total = len(reg) if reg else 0
        detail = t("demo.home.detail", pages=total, themes=len(THEMES)) if total else ""
        self.hero = Hero(t("demo.home.hero"), t("demo.home.subtitle", version=__version__),
                         detail)
        self.preview = Preview(self, app, t("demo.home.preview.none"))
        self.search = SearchInput(0, 0, w=38, value=self.query,
                                  placeholder=t("demo.home.search.hint"),
                                  on_change=self._typed, on_submit=self._submitted)
        self.search.label = t("demo.home.search")
        self.search.status_hint = t("demo.home.hint")
        self.status = Line(role="textMuted")
        self.caption = Line()
        self.lists = [PageList(self, s, nav.section_title(s)) for s in SECTIONS]
        for plist in self.lists:
            plist.empty, plist.nomatch = t("demo.home.empty"), t("demo.home.nomatch")
            plist.status_hint = t("demo.home.hint")
        self.footer = Line(t("demo.home.keys"), role="textMuted")
        self.refresh()
        searchbar = Flex(orientation="h", gap=2, children=[self.search, self.status],
                         sizes=[38, "1fr"])
        columns = Flex(orientation="h", gap=2, children=list(self.lists))
        beside = [[0, 0], [0, 1], [1, 0], [1, 1], [3, 0, 1, 2], [4, 0, 1, 2]]
        self.root = HomeGrid(
            fill=True, pad=(0, 1), gap=(0, 2),
            columns=["1fr"], rows=[HERO_ROWS, 1, "1fr", 1],
            children=[self.hero, self.preview, searchbar, self.caption, columns, self.footer],
            cells=[[0, 0], False, [1, 0], False, [2, 0], [3, 0]],
            variants=[(mw, mh, {"columns": ["1fr", pw], "rows": [ph, 1, 1, "1fr", 1],
                                "cells": beside})
                      for mw, mh, pw, ph in PREVIEW_SIZES])
        self.root.home = self
        # Laid out now, not first on the first draw: enter() focuses a list,
        # and the focus ring only holds what a layout has placed.
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def enter(self, app):
        for plist in self.lists:
            if plist.section == self.section and plist.rows:
                focus(app, plist)
                break

    def tick(self, app, now):
        """The preview's turn; False when nothing moved (the hero animates
        by itself)."""
        warm_up(app)
        if self.preview is not None and self.preview.tick(now):
            return None
        return False

    def escape(self, app):
        """Esc clears the search first (``nav`` asks the page before going back)."""
        if not self.query:
            return False
        self.search.value, self.search.caret = "", 0
        self._typed("", app)
        return True

    # ---- what the widgets call ----------------------------------------------
    def refresh(self):
        """Filter the lists by the search text and bring the rest in line."""
        app = self.app
        reg = app.registry
        groups = self.matches(reg)
        terms = tuple(self.query.lower().split())
        by = reg.by_section() if reg else {}
        for plist in self.lists:
            plist.set_rows(groups[plist.section], len(by.get(plist.section, ())),
                           self.picks.get(plist.section), terms)
        if not groups[self.section]:
            for s in SECTIONS:
                if groups[s]:
                    self.state["section"] = s
                    break
        self.sync()

    def sync(self):
        """Status, caption and preview follow the search and the highlight."""
        app = self.app
        reg = app.registry
        total = len(reg) if reg else 0
        found = sum(len(plist.rows) for plist in self.lists)
        if not total:
            self.status.set_text("")
        elif self.query.strip():
            self.status.set_text(markup.escape(i18n.t("demo.home.count.some",
                                                      n=found, total=total)))
        else:
            self.status.set_text(markup.escape(i18n.t("demo.home.count.all", n=total)))
        info = self.highlight()
        if info is None:
            self.caption.spans = []
        else:
            self.caption.spans = [(nav.page_title(info), "accent", None, BOLD),
                                  ("  " + nav.page_blurb(info), "textDim", None, 0)]
        self.preview.want(info.id if info is not None else None)
        app.invalidate()

    def activate(self, section):
        """The highlight moves into ``section`` (where it last was there)."""
        if section != self.section:
            self.state["section"] = section
            self.sync()

    def pick(self, section, page_id):
        """The highlight moves onto ``page_id`` of ``section``."""
        self.picks[section] = page_id
        self.state["section"] = section
        self.sync()

    def open(self, app):
        """Open the highlighted page. False when there is none."""
        info = self.highlight()
        if info is None:
            return False
        return nav.go(app, info.id)

    def hop(self, plist, d, app):
        """Focus the next list with pages left (``d`` -1) or right (1) of
        ``plist``, on the same row where it has one."""
        lists = list(self.lists)
        at = lists.index(plist) + d
        while 0 <= at < len(lists):
            other = lists[at]
            if other.rows:
                other.select(min(plist.sel - plist.top + other.top, len(other.rows) - 1))
                focus(app, other)
                return True
            at += d
        return False

    def focus_search(self, app):
        return focus(app, self.search)

    def type(self, key, app):
        """A key typed on a list goes to the search box, focus and all."""
        if self.focus_search(app):
            self.search.on_key(key, app)

    def _typed(self, value, app):
        self.state["query"] = value
        self.refresh()

    def _submitted(self, value, app):
        self.open(app)

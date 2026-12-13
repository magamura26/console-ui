"""
inception.py: the demo inside itself, and one page in every theme at once.

consoleUI draws one app on one terminal. ``demo.kit.appview.AppView`` is a
widget that holds a second, complete app, composes it into a buffer of its
own and copies the cells out. This page builds two things from it, one per
tab.

**Inside.** The whole demo (``demo.build()``) in a 1:1 view. While the view
has the focus every key goes to the inner demo: the page puts
``AppView.capture_key`` into the key chain with ``nav.push_capture``, so
Tab, Esc and F10 work in there. Ctrl+G leaves the view, and F2 is passed
on, so it always takes the outer demo Home. The inner demo can open this
page again; a view stops building apps at its ``max_depth``.

**Theme wall.** One page of the demo in all the bundled themes. The wall
is a single widget, ``Wall``, with one camera: an ``AppView`` in thumbnail
mode on one inner app of ``SHOT`` cells. For a tile the camera's theme is
switched, the view is drawn onto a scratch ``Screen`` and that picture is
averaged down to the tile; the cells are kept. A frame of the page only
replays kept cells, so 21 views cost what 21 small pictures cost. Every
``WALL_TICK`` seconds the inner app gets one turn, then the highlighted
tile is shot again and ``PER_TICK`` of the others in turn: every tile
moves, the highlighted one at that rate. The demo inside gets its turn
every ``INNER_TICK`` seconds and is composed only when it changed.

Enter (or a second click) on a tile makes its theme the demo's theme. That
is the person's choice, like the Theme dialog, and stays after the page.

Kept across a remount (``self.state``): the tab, the highlighted tile, the
page the wall shows and the inner demo itself, so a resize does not send
the demo inside back to its Home.
"""
from console_ui import BOLD, i18n
from console_ui.screen import Screen, hex_to_rgb
from console_ui.themes import THEMES, is_light, ordered
from console_ui.widgets import Label, Select, Widget
from console_ui.widgets_layout import Flex, Tabs

from .. import nav
from ..kit.appview import AppView
from ..kit.color import to_hex
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, WheelFlex
from ..registry import PageInfo

__all__ = ["InceptionPage", "Wall", "DemoView", "FocusLine", "shrink", "SHOT", "GRID", "PER_TICK",
           "WALL_TICK", "INNER_TICK"]

#: ``(cols, rows)`` of the app the wall takes its pictures of.
SHOT = (100, 30)
#: ``(columns, rows)`` of tiles on the wall. The last row has room to spare;
#: a card about the highlighted theme goes there.
GRID = (6, 4)
#: Tiles shot again per turn of the wall, besides the highlighted one.
PER_TICK = 1
#: Seconds between two turns of the wall (``Wall.advance``).
WALL_TICK = 0.2
#: Seconds between two turns of the demo inside (its own loop pass: its
#: clock, its animations, its live data). Keys reach it at once.
INNER_TICK = 0.1
#: The page the wall shows first: the first of these the registry has.
PREFERRED = ("monitor", "charts", "datagrid", "desktop", "logs", "layout", "text")
#: Roles shown as swatches on the card.
SWATCHES = ("accent", "success", "warning", "danger", "info", "secondary")


# --------------------------------------------------------------------------- #
# a thumbnail of a thumbnail
# --------------------------------------------------------------------------- #
class _Rgb(dict):
    """``'#rrggbb'`` -> ``(r, g, b)``; black for what is not a hex colour."""

    def __missing__(self, color):
        if len(self) > 16384:
            self.clear()
        try:
            v = tuple(hex_to_rgb(color))
        except (ValueError, TypeError, AttributeError):
            v = (0, 0, 0)
        self[color] = v
        return v


_RGB = _Rgb()


def _pixels(film):
    """The picture on ``film`` (a ``Screen`` a thumbnail view was drawn on)
    as rows of ``(r, g, b)``: two rows per cell row, the upper half of a
    ``▀`` cell from its foreground, everything else from the background."""
    cols = film.cols
    ch, fg, bg = film.ch, film.fg, film.bg
    rgb = _RGB
    out = []
    for y in range(film.rows):
        a = y * cols
        low = [rgb[b] for b in bg[a:a + cols]]
        top = [rgb[f] if c == "▀" else q
               for c, f, q in zip(ch[a:a + cols], fg[a:a + cols], low)]
        out.append(top)
        out.append(low)
    return out


def shrink(film, w, h):
    """``film`` averaged down to ``w`` x ``h`` cells: ``h`` rows of
    ``(glyph, fg, bg)`` with ``#rrggbb`` colours, two pixels per cell as in
    the view it came from."""
    px = _pixels(film)
    sh, sw = len(px), (len(px[0]) if px else 0)
    if w < 1 or h < 1 or not sw:
        return []
    spans = []
    for k in range(w):
        x0 = k * sw // w
        spans.append((x0, max(x0 + 1, (k + 1) * sw // w)))
    lines = []
    for j in range(h * 2):
        y0 = j * sh // (h * 2)
        band = px[y0:max(y0 + 1, (j + 1) * sh // (h * 2))]
        line = []
        for x0, x1 in spans:
            r = g = b = n = 0
            for row in band:
                for p in row[x0:x1]:
                    r += p[0]
                    g += p[1]
                    b += p[2]
                    n += 1
            line.append((r // n, g // n, b // n) if n else (0, 0, 0))
        lines.append(line)
    cells = []
    for y in range(h):
        row = []
        for p, q in zip(lines[y * 2], lines[y * 2 + 1]):
            low = "#%02x%02x%02x" % q
            row.append((" ", low, low) if p == q else ("▀", "#%02x%02x%02x" % p, low))
        cells.append(row)
    return cells


# --------------------------------------------------------------------------- #
# the wall
# --------------------------------------------------------------------------- #
class Wall(Widget):
    """One app in every theme: a grid of small pictures, one focus stop.

    ``keys``     the theme keys, one tile each, in this order
    ``make``     ``make(cols, rows) -> App``: the app the camera looks at
    ``sel``      index of the highlighted tile
    ``on_pick``  ``on_pick(key, app)`` for Enter, Space or a second click
    ``subject``  one line for the card: what the wall shows

    The arrows move the highlight, Home and End jump. ``shots`` maps a
    theme key to ``(w, h, cells)`` of the picture kept for it; a tile with
    no picture of the right size shows the theme's plain colours until
    ``advance`` (live) or the next draw (a static app) has taken one."""

    kind = "wall"
    stretch = "both"

    def __init__(self, keys, make, sel=0, on_pick=None, subject=""):
        super().__init__(0, 0, 60, 16)
        self.keys = list(keys)
        self.sel = max(0, min(len(self.keys) - 1, int(sel)))
        self.on_pick = on_pick
        self.subject = subject
        self.status_hint = ""
        self.camera = AppView(0, 0, SHOT[0] // 2, SHOT[1] // 2, make=make, mode="thumb",
                              size=SHOT, ink=0.45)
        self.film = Screen(SHOT[0] // 2, SHOT[1] // 2)
        self.shots = {}
        self._tile_rows = {}        # key -> (shot, rows for Screen.cells)
        self.turn = 0               # whose turn it is among the tiles
        self.last_click = None      # (tile, time) of the click before

    # ---- geometry -----------------------------------------------------------
    def tile_size(self):
        """``(w, h)`` of one tile: a label row and the picture under it."""
        cols, rows = GRID
        return max(1, (self.w + 1) // cols - 1), max(1, self.h // rows)

    def picture_size(self):
        tw, th = self.tile_size()
        return tw, th - 1

    def origin(self):
        """Where the first tile starts: the grid is centred in the width."""
        tw, _ = self.tile_size()
        return self.x + max(0, (self.w - (GRID[0] * (tw + 1) - 1)) // 2), self.y

    def rect(self, i):
        """``(x, y, w, h)`` of tile ``i``."""
        tw, th = self.tile_size()
        ox, oy = self.origin()
        return ox + (i % GRID[0]) * (tw + 1), oy + (i // GRID[0]) * th, tw, th

    def card_rect(self):
        """What the tiles leave of the last row."""
        n = len(self.keys)
        tw, th = self.tile_size()
        x, y, _w, _h = self.rect(n)
        if n % GRID[0] == 0 or n >= GRID[0] * GRID[1]:
            return x, y, 0, 0
        ox, _ = self.origin()
        return x, y, ox + GRID[0] * (tw + 1) - 1 - x, th

    def tile_at(self, lx, ly):
        """Index of the tile under the widget-local cell, or None."""
        ax, ay = self.x + lx, self.y + ly
        for i in range(len(self.keys)):
            x, y, w, h = self.rect(i)
            if x <= ax < x + w and y <= ay < y + h:
                return i
        return None

    # ---- pictures -----------------------------------------------------------
    def fresh(self, key):
        """Is there a picture of the right size for ``key``?"""
        shot = self.shots.get(key)
        return shot is not None and shot[:2] == self.picture_size()

    def shoot(self, app, key):
        """Take the picture for theme ``key`` now. False when there is no
        inner app to look at (the view is nested too deep, or the tile has
        no rows for a picture)."""
        w, h = self.picture_size()
        if w < 1 or h < 1:
            return False
        cam = self.camera
        cam.set_theme(key)
        cam.draw(self.film, app.palette, app, False)
        if cam.inner is None:
            return False
        self.shots[key] = (w, h, shrink(self.film, w, h))
        return True

    def reset(self, make, subject=None):
        """Point the camera at another app; every picture is taken anew."""
        self.camera.reset(make)
        self.shots.clear()
        if subject is not None:
            self.subject = subject
        self.invalidate()

    def advance(self, app, count=PER_TICK):
        """One turn of the wall: the camera's app gets its tick, then the
        highlighted tile is shot again and ``count`` others, a tile without
        a picture before one that has one. Nothing happens before a draw
        has built the camera's app."""
        cam = self.camera
        if cam.inner is None or not self.keys:
            return 0
        cam.tick()
        chosen = [self.keys[self.sel]]
        rest = [k for k in self.keys if k not in chosen]
        stale = [k for k in rest if not self.fresh(k)]
        for key in stale[:count]:
            chosen.append(key)
        n = len(self.keys)
        while len(chosen) <= count and len(chosen) < n:
            key = self.keys[self.turn % n]
            self.turn += 1
            if key not in chosen:
                chosen.append(key)
        done = sum(1 for key in chosen if self.shoot(app, key))
        self.invalidate()
        return done

    # ---- input --------------------------------------------------------------
    def select(self, i):
        self.sel = max(0, min(len(self.keys) - 1, int(i)))
        self.invalidate()

    def pick(self, app):
        if self.keys and self.on_pick is not None:
            self.on_pick(self.keys[self.sel], app)

    def on_key(self, key, app):
        n, cols = len(self.keys), GRID[0]
        if not n:
            return False
        if key in ("ENTER", " "):
            self.pick(app)
        elif key == "LEFT":
            self.select(self.sel - 1)
        elif key == "RIGHT":
            self.select(self.sel + 1)
        elif key == "UP":
            if self.sel - cols >= 0:
                self.select(self.sel - cols)
        elif key == "DOWN":
            if self.sel + cols < n:
                self.select(self.sel + cols)
        elif key == "HOME":
            self.select(0)
        elif key == "END":
            self.select(n - 1)
        else:
            return False
        return True

    def on_click(self, app, lx, ly, btn=0):
        i = self.tile_at(lx, ly)
        if i is None or btn:
            self.last_click = None
            return
        now = app.clock()
        last = self.last_click
        self.select(i)
        # The app's own double click sends its Enter to the top-level
        # widget, which is the page's layout, not this one.
        if last is not None and last[0] == i and now - last[1] <= app.DOUBLE_CLICK_SECS:
            self.last_click = None
            self.pick(app)
        else:
            self.last_click = (i, now)

    def on_wheel(self, d, app):
        self.select(self.sel + (1 if d > 0 else -1))
        return True

    # ---- drawing ------------------------------------------------------------
    def _label(self, scr, app, i, key, x, y, w, focused):
        theme = THEMES[key]
        name = str(theme.get("name") or key)
        if i == self.sel:
            fg, bg = (("accentFg", "accent") if focused else ("selFg", "selBg"))
            fg, bg, at = to_hex(theme, fg), to_hex(theme, bg), BOLD
        else:
            fg, bg, at = to_hex(theme, "textDim"), to_hex(theme, "winBg2"), 0
        scr.fill(x, y, w, 1, " ", fg, bg, 0)
        used = app.theme_key == key
        room = w - (2 if used else 0)
        if room > 0:
            scr.text(x, y, name, fg, bg, at, clip=room, ellipsis=True)
        if used and w >= 2:
            scr.put(x + w - 1, y, "●", to_hex(theme, "success"), bg, 0)

    def _plain(self, scr, key, x, y, w, h):
        """A tile before its picture: the theme's own colours."""
        theme = THEMES[key]
        desk, win = to_hex(theme, "desktopBg"), to_hex(theme, "winBg")
        scr.fill(x, y, w, h, " ", desk, desk, 0)
        if w > 4 and h > 2:
            scr.fill(x + 2, y + 1, w - 4, h - 2, " ", win, win, 0)

    def _card(self, scr, x, y, w, h):
        if w < 8 or h < 1 or not self.keys:
            return
        key = self.keys[self.sel]
        theme = THEMES[key]
        x, w = x + 1, w - 1
        tone = i18n.t("demo.inception.light" if is_light(theme) else "demo.inception.dark")
        lines = [(str(theme.get("name") or key), "title", BOLD),
                 ("%s · %s" % (key, tone), "textDim", 0),
                 (i18n.t("demo.inception.use"), "text", 0),
                 (self.subject, "textMuted", 0)]
        row = y
        for text, role, at in lines[:h]:
            scr.text(x, row, text, role, "winBg", at, clip=w, ellipsis=True)
            row += 1
        if row < y + h:                         # a row to spare: the swatches
            cx = x
            for role in SWATCHES:
                if cx + 3 > x + w:
                    break
                tint = to_hex(theme, role)
                scr.fill(cx, row, 3, 1, " ", tint, tint, 0)
                cx += 4

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            if not self.keys:
                return
            if app.static:
                # A frozen app has no ticks to spread the work over.
                for key in self.keys:
                    if not self.fresh(key) and not self.shoot(app, key):
                        break
            elif not self.fresh(self.keys[self.sel]):
                self.shoot(app, self.keys[self.sel])
            pw, ph = self.picture_size()
            cells = scr.cells
            for i, key in enumerate(self.keys):
                tx, ty, tw, th = self.rect(i)
                self._label(scr, app, i, key, tx, ty, tw, focused)
                if ph < 1:
                    continue
                shot = self.shots.get(key)
                if shot is None or shot[:2] != (pw, ph):
                    self._plain(scr, key, tx, ty + 1, pw, ph)
                    continue
                for n, (glyphs, fgs, bgs) in enumerate(self._rows(key, shot)):
                    cells(tx, ty + 1 + n, glyphs, fgs, bgs)
            self._card(scr, *self.card_rect())

    def _rows(self, key, shot):
        """A tile's picture as rows of (glyphs, fgs, bgs) for
        ``Screen.cells``, kept while the picture is the same."""
        kept = self._tile_rows.get(key)
        if kept is None or kept[0] is not shot:
            rows = [([g for g, _f, _b in row], [f for _g, f, _b in row], [b for _g, _f, b in row])
                    for row in shot[2]]
            kept = self._tile_rows[key] = (shot, rows)
        return kept[1]


# --------------------------------------------------------------------------- #
class DemoView(AppView):
    """The view of the demo inside. It takes the outer app's theme whenever
    that changes; in between, the demo inside may pick its own. It keeps
    its frames (``AppView.keep_frames``): the demo inside is composed when
    it changed, not on every frame of the page."""

    keep_frames = True

    def draw(self, scr, t, app, focused):
        if app.theme_key != self.theme:
            self.set_theme(app.theme_key)
        super().draw(scr, t, app, focused)


class FocusLine(Line):
    """A ``Line`` with two texts: ``inside`` while ``view`` has the focus
    (shown on the accent colour, so it is plain who gets the keys),
    ``outside`` otherwise."""

    def __init__(self, view, inside, outside):
        super().__init__(outside)
        self.view = view
        self._out = self.spans
        self.set_text(inside)
        self._in = self.spans

    def draw(self, scr, t, app, focused):
        if app.focused() is self.view:
            self.spans, self.role, self.bg = self._in, "accentFg", "accent"
        else:
            self.spans, self.role, self.bg = self._out, "textDim", "winBg"
        super().draw(scr, t, app, focused)


# --------------------------------------------------------------------------- #
class InceptionPage(DemoPage):
    """The demo in a view of itself, and a wall of one page in every theme."""

    title = "@demo.inception.title"
    help = "@demo.inception.help"
    min_size = (72, 20)
    tick_interval = 0.1
    anim_interval = INNER_TICK

    tabs = view = wall = picker = root = None
    _pages = ()
    _capture = None
    _turn = None            # clock time of the last turn (the demo inside or the wall)

    # ---- the wall's page ----------------------------------------------------
    def choices(self, app):
        """``[(page id, title)]`` the wall can show: Home, then every page
        but this one."""
        out = [(nav.HOME, i18n.t("demo.inception.page.home"))]
        for info in app.registry.pages():
            if info.id != "inception":
                out.append((info.id, nav.page_title(info)))
        return out

    def page_id(self, app):
        """The page the wall shows: the one chosen, else the first of
        ``PREFERRED`` the registry has, else Home."""
        ids = [pid for pid, _ in self.choices(app)]
        want = self.state.get("page")
        if want in ids:
            return want
        for pid in PREFERRED:
            if pid in ids:
                return pid
        return nav.HOME

    @staticmethod
    def maker(app, page_id=None):
        """``make(cols, rows)`` for a view of this demo: the same registry,
        the same kind of clock, ``page_id`` open (None or Home: Home)."""
        def make(cols, rows):
            from .. import build
            page = None if page_id in (None, nav.HOME) else page_id
            return build(cols, rows, static=app.static, page=page, registry=app.registry,
                         recording=app.recording)
        return make

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        t = i18n.t
        st = self.state
        # Inside: the demo, 1:1. A size change reaches the inner app as a
        # resize (rebuild=False), so it stays on the page it was on.
        self.view = DemoView(0, 0, 40, 12, app=st.get("inner"), make=self.maker(app),
                             theme=app.theme_key, rebuild=False)
        self.view.status_hint = t("demo.inception.status.view")
        inside = Flex(orientation="v", fill=True, sizes=[1, "1fr"], children=[
            FocusLine(self.view, t("demo.inception.in"), t("demo.inception.out")),
            self.view])
        # Theme wall.
        self._pages = self.choices(app)
        shown = self.page_id(app)
        index = [pid for pid, _ in self._pages].index(shown)
        self.picker = Select(0, 0, [title for _, title in self._pages], sel=index, w=28)
        self.wall = Wall(ordered(), self.maker(app, shown), sel=st.get("sel", self._own(app)),
                         on_pick=self._picked,
                         subject=t("demo.inception.subject", page=self._pages[index][1]))
        self.wall.status_hint = t("demo.inception.status.wall")
        controls = Flex(orientation="h", gap=2, sizes=["auto", 28, "1fr"], children=[
            Label(0, 0, t("demo.inception.page")), self.picker,
            Line(t("demo.inception.keys"), role="textMuted", align="right")])
        wall = Flex(orientation="v", fill=True, sizes=[1, "1fr"], children=[controls, self.wall])
        self.tabs = Tabs(0, 0, 40, 12, pages=[(t("demo.inception.tab.inside"), [inside]),
                                              (t("demo.inception.tab.wall"), [wall])],
                         sel=int(st.get("tab", 0)), on_change=self._tabbed)
        self.root = WheelFlex(orientation="v", fill=True, sizes=[1, "1fr"], children=[
            Line(t("demo.inception.lacks")), self.tabs])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    @staticmethod
    def _own(app):
        """The tile of the theme the demo is in (the first one when the
        theme is not a bundled one)."""
        keys = ordered()
        return keys.index(app.theme_key) if app.theme_key in keys else 0

    def _tabbed(self, index, app):
        self.state["tab"] = index

    def _picked(self, key, app):
        app.set_theme(key)

    def _keys(self, app, key):
        """The page's place in the key chain: with the view focused every
        key but F2 goes to the demo inside."""
        if key == "F2" or self.view is None:
            return key
        return self.view.capture_key(app, key)

    def enter(self, app):
        self._capture = nav.push_capture(app, self._keys)

    def leave(self, app):
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        self._keep()
        return True

    def _keep(self):
        st = self.state
        if self.view is not None and self.view.inner is not None:
            st["inner"] = self.view.inner
        if self.wall is not None:
            st["sel"] = self.wall.sel
        if self.tabs is not None:
            st["tab"] = self.tabs.sel

    def tick(self, app, now):
        st = self.state
        self._keep()
        shown = self._pages[max(0, min(len(self._pages) - 1, self.picker.sel))]
        moved = False
        if shown[0] != self.page_id(app):
            st["page"] = shown[0]
            self.wall.reset(self.maker(app, shown[0]),
                            i18n.t("demo.inception.subject", page=shown[1]))
            moved = True
        if app.static:
            return None if moved else False
        # One turn every INNER_TICK (the demo inside) or WALL_TICK (the
        # wall) seconds of the app's clock.
        every = INNER_TICK if self.tabs.sel == 0 else WALL_TICK
        turn = self._turn
        if turn is None or now < turn or now - turn >= every - 1e-9:
            self._turn = now
            if self.tabs.sel == 0:
                # Only an app a draw has built is advanced: no app is ever
                # built from a tick.
                if self.view.inner is not None:
                    before = self.view.changes
                    self.view.tick()
                    moved = moved or self.view.changes != before
            else:
                self.wall.advance(app)
                moved = True
        if moved:
            app.invalidate()
        return None if moved else False


PAGE = PageInfo("inception", order=30, title="@demo.inception.title",
                blurb="@demo.inception.blurb", factory=InceptionPage,
                tags=("nested", "recursive", "app in app", "themes", "wall", "thumbnail",
                      "embed"))

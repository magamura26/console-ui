"""
morph.py: themes that cross-fade, which consoleUI switches at once.

A theme is a dict from role names to colours, and ``App.set_theme`` swaps
one dict for another between two frames. The cells on screen hold role
names, so nothing but the dict decides their colours. This page makes the
swap gradual: for about half a second it gives the app a palette that
lies between the two themes,

    app.palette = blend(start, target, t)       # every role mixed, t in 0..1
    app.screen.mark_all_dirty()                 # same roles, new colours
    app.invalidate()

a few times, each from ``tick`` with the time the app's clock gives, and
ends with ``app.set_theme(target)``. ``Screen.mark_all_dirty`` is what the
app itself calls after a resize; it does here what the private reset in
``App.set_theme`` does, so the page needs no private name.

What else is on it:

* every step repaints the whole terminal, so the number of steps is cut by
  ``intro.fade_steps_for`` to what ``RATE`` bytes a second allow (a large
  terminal fades in fewer steps, not more slowly);
* a fade always starts from the colours on screen, so picking another
  theme half way goes on from there;
* if anything else changes the palette during a fade (the Theme dialog),
  the fade is dropped: the page does not fight for the palette;
* a static app switches at once: its clock stands still;
* ``leave`` ends a running fade at its target. A theme the *auto* switch
  wandered to is taken back to the last one the person chose (or had on
  entering); a theme chosen from the list stays.

``intro.FadePalette`` was read for this and does not fit: it blends a
palette toward one flat colour, not toward a second palette.
"""
from console_ui import BOLD, i18n
from console_ui.intro import fade_steps_for
from console_ui.themes import ROLE_KEYS, THEMES, ordered
from console_ui.widgets import Label, ListBox, Toggle, Widget, paint, place
from console_ui.widgets_layout import Flex, Segmented

from ..kit.color import hex_of, mix, to_hex, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import Plasma, Shader
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["MorphPage", "Morph", "Specimen", "Swatches", "Track", "blend", "ROLES", "SECONDS", "STEP",
           "RATE", "HOLD"]

#: Seconds between two steps of a fade at most (also the page's tick).
STEP = 0.05
#: The fade times on offer, in seconds; ``DEFAULT`` is the index used first.
SECONDS = (0.25, 0.5, 1.0, 2.0)
DEFAULT = 1
#: Bytes a second a fade may send; the step count is cut to fit.
RATE = 1_500_000
#: Seconds the auto switch rests on a theme before it moves on.
HOLD = 1.2
#: Every colour role, in the order the swatches show them.
ROLES = ("desktopBg", "desktopFg", "winBg", "winBg2", "border", "borderStrong", "borderFocus",
         "title", "titleBarActiveFg", "text", "textDim", "textMuted", "label", "accent",
         "accentFg", "link", "selBg", "selFg", "inputBg", "inputFg", "btnBg", "btnFg",
         "btnFocusBg", "btnFocusFg", "success", "warning", "danger", "info", "secondary",
         "hotkey", "troughBg", "thumb", "thumbFocus", "disabled", "shadow")


def blend(start, target, t):
    """The palette ``t`` of the way from ``start`` to ``target`` (two
    palette dicts; ``t`` is clamped to 0..1). Every colour role is mixed;
    what is not a colour (the theme's name) comes from the nearer side. The
    result has the keys of ``target``."""
    t = 0.0 if t < 0 else 1.0 if t > 1 else float(t)
    out = {}
    for key, to in target.items():
        frm = start.get(key, to)
        if key in ROLE_KEYS:
            try:
                out[key] = mix(hex_of(frm), hex_of(to), t)
                continue
            except ValueError:
                pass
        out[key] = to if t >= 0.5 else frm
    return out


class Morph:
    """One fade: from the palette ``start`` to the theme ``key``, begun at
    ``began`` (clock seconds), ``seconds`` long, shown in ``steps`` steps.
    ``step`` is the step on screen (0: still the start)."""

    def __init__(self, start, key, began, seconds, steps):
        self.start = dict(start)
        self.key = key
        self.target = THEMES[key]
        self.began = float(began)
        self.seconds = max(1e-6, float(seconds))
        self.steps = max(1, int(steps))
        self.step = 0

    def progress(self, now):
        """0..1: how much of the time has passed."""
        return max(0.0, min(1.0, (now - self.began) / self.seconds))

    def due(self, now):
        """The step that should be on screen at ``now`` (``steps``: done)."""
        return min(self.steps, int(self.progress(now) * self.steps + 1e-9))

    def palette(self, step=None):
        """The palette of ``step`` (the one on screen when None)."""
        k = self.step if step is None else step
        return blend(self.start, self.target, k / float(self.steps))


def steps_for(app, seconds):
    """Steps a fade of ``seconds`` gets on this app's terminal: one per
    ``STEP``, cut to what ``RATE`` allows, never under three."""
    return fade_steps_for(app.cols, app.rows, max(1, int(round(seconds / STEP))),
                          budget=int(RATE * seconds))


def _ink(rgb):
    """Black or white, whichever reads on ``rgb``."""
    r, g, b = rgb
    return "#000000" if r * 299 + g * 587 + b * 114 > 140000 else "#ffffff"


# --------------------------------------------------------------------------- #
class Swatches(Widget):
    """Every colour role as a patch in its own colour, with its name and,
    where a patch has a second row, the ``#rrggbb`` it has right now. The
    patches are painted in the roles themselves, so they fade with the
    rest of the screen; the numbers are read from the palette per frame."""

    kind = "swatches"
    stretch = "both"
    CELL = 14                       # least width of a patch
    COLUMNS = 5                     # most patches in a row
    TALL = 3                        # most rows of a patch

    def __init__(self, roles=ROLES):
        super().__init__(0, 0, 40, 10, focusable=False)
        self.roles = tuple(roles)

    def grid(self, width=None, room=None):
        """``(columns, rows)`` of patches in ``width`` x ``room`` cells (the
        widget's own size by default): patches ``CELL`` wide where there
        are rows enough for that, narrower ones when the height is short."""
        n = len(self.roles)
        width = self.w if width is None else width
        room = self.h if room is None else room
        cols = max(1, min(n, self.COLUMNS, width // self.CELL))
        if room > 0 and -(-n // cols) > room:
            cols = max(cols, min(n, -(-n // room), max(1, width // 6)))
        return cols, -(-n // cols)

    def height_for(self, width, room):
        """Rows the patches use of ``room`` at ``width``: every patch the
        same height, one to ``TALL`` cells."""
        _cols, rows = self.grid(width, room)
        return min(room, rows * max(1, min(self.TALL, room // rows)))

    def rect(self, i):
        """``(x, y, w, h)`` of patch ``i``."""
        cols, rows = self.grid()
        cw = max(1, self.w // cols)
        ch = max(1, min(self.TALL, self.h // rows))
        return self.x + (i % cols) * cw, self.y + (i // cols) * ch, cw, ch

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            for i, role in enumerate(self.roles):
                px, py, pw, ph = self.rect(i)
                if py >= y + h:
                    break
                ink = _ink(to_rgb(t, role))
                scr.fill(px, py, max(1, pw - 1), ph, " ", ink, role, 0)
                if pw < 4:
                    continue
                scr.text(px + 1, py, role, ink, role, BOLD, clip=pw - 2, ellipsis=True)
                if ph > 1:
                    scr.text(px + 1, py + 1, to_hex(t, role), ink, role, 0, clip=pw - 2)


class Specimen(Widget):
    """The right side of the page, top to bottom: ``band`` (whatever rows
    are left, a quarter of the height at least), ``track`` (one row) and
    ``swatches`` (as many rows as its patches fill evenly). One container,
    because how tall the patches come out depends on the width, which a
    ``Flex`` track cannot say. Nothing in it takes the focus."""

    kind = "specimen"
    stretch = "both"

    def __init__(self, band, track, swatches):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.band, self.track, self.swatches = band, track, swatches
        self.layout()

    def children(self):
        return tuple(c for c in (self.band, self.track, self.swatches) if c.h > 0)

    def layout(self):
        x, y, w, h = self.x, self.y, max(0, self.w), max(0, self.h)
        track = 1 if h > 0 else 0
        room = max(0, h - track - max(3, h // 4))
        low = self.swatches.height_for(w, room) if room > 0 and w > 0 else 0
        top = max(0, h - track - low)
        place(self.band, x, y, w, top)
        place(self.track, x, y + top, w, track)
        place(self.swatches, x, y + top + track, w, low)

    def placed(self, dx, dy):
        self.layout()

    def draw(self, scr, t, app, focused):
        if self.w < 1 or self.h < 1:
            return
        self.layout()
        with scr.clip(self.x, self.y, self.w, self.h):
            for c in self.children():
                if c.w > 0:
                    paint(c, scr, t, app, False)


class Track(Widget):
    """One row: where the fade comes from, a bar, where it goes, per cent.
    Set ``left``, ``right`` and ``value`` (0..1)."""

    kind = "track"
    stretch = "w"

    def __init__(self):
        super().__init__(0, 0, 40, 1, focusable=False)
        self.left = self.right = ""
        self.value = 1.0

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        if w < 1 or self.h < 1:
            return
        scr.fill(x, y, w, 1, " ", "text", "winBg", 0)
        pct = "%3d %%" % int(round(self.value * 100))
        side = max(0, min(22, (w - len(pct) - 8) // 2))
        if side < 4:
            scr.text(x, y, pct, "accent", "winBg", BOLD, clip=w)
            return
        scr.text_right(x, y, side, self.left, "textDim", "winBg", 0, clip=side, ellipsis=True)
        bx, bw = x + side + 1, w - 2 * side - len(pct) - 3
        on = int(round(bw * self.value))
        scr.fill(bx, y, on, 1, "━", "accent", "winBg", 0)
        scr.fill(bx + on, y, bw - on, 1, "─", "border", "winBg", 0)
        scr.text(bx + bw + 1, y, self.right, "title", "winBg", BOLD, clip=side, ellipsis=True)
        scr.text(x + w - len(pct), y, pct, "accent", "winBg", BOLD)


# --------------------------------------------------------------------------- #
class MorphPage(DemoPage):
    """Pick a theme and the whole demo fades into it."""

    title = "@demo.morph.title"
    help = "@demo.morph.help"
    min_size = (64, 18)
    tick_interval = STEP

    listbox = band = track = swatches = auto = speed = root = None
    keys = ()
    morph = None            # the fade that is running
    shown = None            # the palette this page gave the app last
    at = None               # the theme the page last saw the app in
    origin = ""             # name the track shows on the left
    ended = 0.0             # when the last fade ended (clock seconds)

    # ---- the fade -----------------------------------------------------------
    def seconds(self):
        i = int(self.state.get("speed", DEFAULT))
        return SECONDS[max(0, min(len(SECONDS) - 1, i))]

    @staticmethod
    def name(key):
        theme = THEMES.get(key)
        return str(theme.get("name") or key) if theme else str(key)

    def begin(self, app, key, now, user=True):
        """Fade to theme ``key``, starting now from the colours on screen.
        ``user`` False marks a step of the auto switch, which ``leave``
        undoes. A static app switches at once."""
        if key not in THEMES:
            return
        st = self.state
        if user:
            st["keep"], st["drift"] = key, False
        else:
            st["drift"] = True
        self.origin = self.name(self.morph.key if self.morph is not None else app.theme_key)
        seconds = self.seconds()
        if app.static:
            self.morph = Morph(app.palette, key, now, seconds, 1)
            self.finish(app, now)
            return
        self.morph = Morph(app.palette, key, now, seconds, steps_for(app, seconds))
        self.shown = app.palette
        self._report(now)
        app.invalidate()

    def finish(self, app, now):
        """End the running fade on its target theme."""
        morph, self.morph = self.morph, None
        if morph is not None:
            app.set_theme(morph.key)
        self.shown = None
        self.at = app.theme_key
        self.ended = now
        self._report(now)
        app.invalidate()

    def _show(self, app, palette):
        app.palette = self.shown = palette
        # The cells keep their role names; only this makes the terminal
        # get them again in the new colours.
        app.screen.mark_all_dirty()
        app.invalidate()

    def _report(self, now):
        track = self.track
        if track is None:
            return
        morph = self.morph
        if morph is None:
            track.left, track.right, track.value = self.origin, self.name(self.at), 1.0
        else:
            track.left, track.right = self.origin, self.name(morph.key)
            track.value = morph.step / float(morph.steps)

    def _sync(self, app):
        """Someone else set the theme: follow, and count it as chosen."""
        self.morph, self.shown = None, None
        self.at = app.theme_key
        self.origin = self.name(self.at)
        st = self.state
        st["keep"], st["drift"] = self.at, False
        if self.at in self.keys and self.listbox is not None:
            self.listbox.sel = self.keys.index(self.at)

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        t = i18n.t
        st = self.state
        self.keys = ordered()
        sel = self.keys.index(app.theme_key) if app.theme_key in self.keys else 0
        self.listbox = ListBox(0, 0, [self.name(k) for k in self.keys], sel=sel, w=24, h=10,
                               on_select=self._selected)
        self.listbox.status_hint = t("demo.morph.status")
        self.band = Shader(0, 0, 40, 5, Plasma(
            stops=("winBg", "accent", "info", "secondary", "warning"), speed=0.6, scale=1.2))
        self.track = Track()
        self.swatches = Swatches()
        self.auto = Toggle(0, 0, on=bool(st.get("auto", False)))
        self.speed = Segmented(0, 0, [t("demo.morph.speed.%d" % n) for n in range(len(SECONDS))],
                               sel=int(st.get("speed", DEFAULT)), on_change=self._speeded)
        right = Specimen(self.band, self.track, self.swatches)
        body = Flex(orientation="h", gap=1, sizes=[24, "1fr"], children=[self.listbox, right])
        controls = Flex(orientation="h", gap=2, sizes=["auto", "auto", "auto", "auto", "1fr"],
                        children=[Label(0, 0, t("demo.morph.auto")), self.auto,
                                  Label(0, 0, t("demo.morph.speed")), self.speed,
                                  Line(t("demo.morph.keys"), role="textMuted", align="right")])
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1], children=[
            Line(t("demo.morph.lacks")), body, controls])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self.at = app.theme_key
        self.origin = self.origin or self.name(self.at)
        self._report(app.clock())
        return [Backdrop(), self.root]

    def _selected(self, index, app):
        self.begin(app, self.keys[index], app.clock())

    def _speeded(self, index, app):
        self.state["speed"] = index

    def enter(self, app):
        st = self.state
        st["keep"], st["drift"] = app.theme_key, False
        self.morph, self.shown = None, None
        self.at = app.theme_key
        self.ended = app.clock()

    def leave(self, app):
        st = self.state
        if self.morph is not None:
            if app.palette is self.shown:
                self.finish(app, app.clock())
            else:
                self.morph = None
        if st.get("drift") and st.get("keep") in THEMES and app.theme_key != st["keep"]:
            app.set_theme(st["keep"])
        st["drift"] = False
        self.shown = None
        return True

    def tick(self, app, now):
        st = self.state
        st["auto"] = bool(self.auto.on)
        morph = self.morph
        if morph is not None:
            if app.palette is not self.shown:       # not ours any more
                self._sync(app)
                self._report(now)
                return
            due = morph.due(now)
            if due >= morph.steps:
                self.finish(app, now)
            elif due != morph.step:
                morph.step = due
                self._show(app, morph.palette())
                self._report(now)
            return
        if app.theme_key != self.at:
            self._sync(app)
            self._report(now)
            app.invalidate()
        if self.auto.on and not app.static and self.keys and now - self.ended >= HOLD:
            nxt = (self.listbox.sel + 1) % len(self.keys)
            self.listbox.sel = nxt
            self.begin(app, self.keys[nxt], now, user=False)


PAGE = PageInfo("morph", order=40, title="@demo.morph.title", blurb="@demo.morph.blurb",
                factory=MorphPage,
                tags=("theme", "fade", "cross-fade", "palette", "blend", "transition",
                      "colour", "color"))

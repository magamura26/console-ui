"""
bigtype.py: large type, which consoleUI does not have.

A terminal has one font size. The kit's ``BigText`` draws a text five rows
high from three glyphs: ``█`` for a full cell, ``▀`` and ``▄`` for the half
cells that round the corners. Each cell takes its colour from a gradient
that runs across the text or down its rows. On this page:

* a banner over a ``Shader``: ``BigText`` paints its letters only, and a
  half-block cell keeps the shader's pixel in its other half;
* a clock, set from ``tick`` once the second changes (``clock_hms``: the
  local time, or a fixed time in a static app);
* a ``TextInput`` whose value is shown in block letters as it is typed
  (``Typed`` reads the field when it draws; a text too long for the room
  shows its end);
* a ``Marquee``: the same font moving through a gradient that stays where
  it is on the screen;
* with enough rows, a second banner over the starfield of the scenes page.

The page is one ``Grid`` whose ``variants`` add rows as the terminal gets
taller.
"""
from console_ui import i18n
from console_ui.widgets import TextInput, Widget, paint, place
from console_ui.widgets_layout import Flex, Grid, Segmented

from ..kit import sim
from ..kit.bigtext import ROWS, BigText, measure, render
from ..kit.color import gradient, hex_of, mix, standout, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import Plasma, Shader, Starfield
from ..kit.sim import clock_hms
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["BigTypePage", "Banner", "Glow", "Marquee", "Typed", "PALETTES", "AXES",
           "clock_text"]

#: The gradients on offer for the typed text, as theme roles.
PALETTES = (("accent", "info"),
            ("warning", "danger"),
            ("danger", "warning", "success", "info", "secondary"))
AXES = ("x", "y")
#: Width of ``00:00:00`` in the block font.
CLOCK_W = measure("00:00:00")


def clock_text(app):
    """``HH:MM:SS`` for the app: the local time, or the fixed time of a
    static app."""
    return "%02d:%02d:%02d" % clock_hms(app)


class Glow(Plasma):
    """A plasma to put letters on: every colour is ``amount`` of the way
    from ``ground`` to one of ``roles``, so the picture stays near the
    ground colour in every theme."""

    def __init__(self, roles=("desktopBg", "accent", "desktopBg", "secondary"),
                 ground="desktopBg", amount=0.5, speed=0.5, scale=0.8, levels=64):
        super().__init__(stops=roles, speed=speed, scale=scale, levels=levels)
        self.roles, self.ground, self.amount = tuple(roles), ground, float(amount)

    def prepare(self, palette):
        ground = to_rgb(palette, self.ground)
        self.stops = tuple(hex_of(mix(ground, to_rgb(palette, role), self.amount))
                           for role in self.roles)
        super().prepare(palette)


class Banner(Widget):
    """``text`` (a ``BigText`` without a background) centred over ``under``
    (a ``Shader``, or anything else that fills its rect). Nothing in it
    takes the focus.

    ``tints`` are the roles of the text's gradient. Each is checked against
    ``ground``, the colour ``under`` is mostly painted in, and made brighter
    or darker where a theme would give letters that do not show."""

    kind = "banner"
    stretch = "both"

    def __init__(self, under, text, tints=("title", "warning", "title"), ground="desktopBg"):
        super().__init__(0, 0, 40, ROWS, focusable=False)
        self.under, self.text = under, text
        self.tints, self.ground = tuple(tints), ground
        self.layout()

    @property
    def animating(self):
        return bool(getattr(self.under, "animating", False))

    def children(self):
        return (self.under, self.text)

    def layout(self):
        x, y, w, h = self.x, self.y, max(0, self.w), max(0, self.h)
        place(self.under, x, y, w, h)
        rows = min(ROWS, h)
        place(self.text, x, y + (h - rows) // 2, w, rows)

    def placed(self, dx, dy):
        self.layout()

    def draw(self, scr, t, app, focused):
        if self.w < 1 or self.h < 1:
            return
        self.layout()
        inks = tuple(standout(t, role, self.ground) for role in self.tints)
        if inks != self.text.colors:
            self.text.colors = inks
        with scr.clip(self.x, self.y, self.w, self.h):
            paint(self.under, scr, t, app, False)
            paint(self.text, scr, t, app, False)


class Typed(BigText):
    """The value of ``field`` (a ``TextInput``) in block letters, in a
    fixed width: centred while it fits, and showing its end once it does
    not.

    It reads the field on every draw. A plain ``TextInput`` reports a paste
    and nothing else, and reading catches every way a value changes: keys,
    undo, a paste. ``on_text(value)`` is called when the value is new."""

    kind = "typed"
    cache_draw = False

    def __init__(self, field, colors=PALETTES[0], axis="x", on_text=None):
        super().__init__(0, 0, field.value, colors=colors, axis=axis, w=30, align="center")
        self.field, self.on_text = field, on_text

    def draw(self, scr, t, app, focused):
        value = self.field.value
        if value != self.text:
            self.set_text(value)
            if self.on_text is not None:
                self.on_text(value)
        want = "center" if self.text_width() <= self.w else "right"
        if want != self.align:
            self.align = want
        super().draw(scr, t, app, focused)


class Marquee(Widget):
    """``text`` in the block font, moving to the left at ``speed`` cells a
    second and coming round again after ``gap`` blank cells.

    The gradient through ``colors`` is laid across the widget, not across
    the text: a letter changes colour on its way. ``bg`` is the role the
    strip is painted in. With more than ``ROWS`` rows the text is centred
    in the height. A static app shows the start of the text and does not
    move (``animating`` is False)."""

    kind = "marquee"
    stretch = "both"

    def __init__(self, text="", colors=("accent", "info"), speed=14.0, gap=12, bg="winBg2",
                 clock=None):
        super().__init__(0, 0, 40, ROWS, focusable=False)
        self.colors = tuple(colors)
        self.speed, self.gap = float(speed), max(0, int(gap))
        self.bg = bg
        self.clock = clock
        self.text = ""
        self.rows = [""] * ROWS
        self.t = None
        self._static = False
        self.set_text(text)

    def set_text(self, text):
        self.text = str(text)
        self.rows = render(self.text)

    @property
    def animating(self):
        return not self._static and bool(self.text)

    @property
    def cache_draw(self):
        return not self.animating

    def period(self):
        """Cells after which the picture repeats."""
        return len(self.rows[0]) + self.gap

    def shift(self, now):
        """How far the text has moved at clock time ``now``, in cells."""
        period = self.period()
        return int(now * self.speed) % period if period > 0 else 0

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        static = bool(getattr(app, "static", False))
        if static != self._static:
            object.__setattr__(self, "_static", static)
        clock = self.clock or getattr(app, "clock", None)
        now = clock() if clock is not None else 0.0
        object.__setattr__(self, "t", now)
        bg = self.bg
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", bg, 0)
            tw, period = len(self.rows[0]), self.period()
            if not tw or not self.colors:
                return
            shift = self.shift(now)
            inks = gradient(self.colors, w, t)
            top = y + max(0, (h - ROWS) // 2)
            for r in range(min(ROWS, h)):
                line, yy = self.rows[r], top + r
                # the whole row in one write: a letter cell in its ink, the
                # rest as the fill above left it
                chars, fgs = [" "] * w, ["text"] * w
                for c in range(w):
                    k = (c + shift) % period
                    if k < tw and line[k] != " ":
                        chars[c], fgs[c] = line[k], inks[c]
                scr.cells(x, yy, chars, fgs, bg)


# --------------------------------------------------------------------------- #
class BigTypePage(DemoPage):
    """Banners, a clock, typed text and a marquee in block letters."""

    title = "@demo.bigtype.title"
    help = "@demo.bigtype.help"
    min_size = (76, 21)
    tick_interval = 0.2

    banner = stars = clock = field = typed = marquee = axis = colors = grid = root = None

    def _axis(self):
        return max(0, min(len(AXES) - 1, int(self.state.get("axis", 0))))

    def _palette(self):
        return max(0, min(len(PALETTES) - 1, int(self.state.get("colors", 0))))

    def content(self, app):
        t = i18n.t
        st = self.state
        data = sim.for_app(app)
        text = st.get("text")
        if text is None:
            text = t("demo.bigtype.text.default")

        self.banner = Banner(
            Shader(0, 0, 40, 5, Glow()),
            BigText(0, 0, t("demo.bigtype.banner"), w=40, align="center"),
            tints=("title", "warning", "title"))
        self.stars = Banner(
            Shader(0, 0, 40, 5, Starfield(rng=data.rng("bigtype", "stars"))),
            BigText(0, 0, t("demo.bigtype.banner2"), axis="y", w=40, align="center"),
            tints=("title", "info", "secondary"))

        self.clock = BigText(0, 0, clock_text(app), colors=("warning", "danger"), axis="y",
                             w=CLOCK_W, align="left")
        clockbox = Flex(orientation="v", sizes=[1, ROWS], children=[
            Line(t("demo.bigtype.clock"), role="textMuted"), self.clock])

        self.field = TextInput(0, 0, w=30, value=text, placeholder=t("demo.bigtype.text.hint"),
                               label=t("demo.bigtype.text.label"))
        self.field.status_hint = t("demo.bigtype.status")
        self.typed = Typed(self.field, colors=PALETTES[self._palette()],
                           axis=AXES[self._axis()], on_text=self._typed)
        typedbox = Flex(orientation="v", sizes=[1, ROWS], children=[self.field, self.typed])

        self.marquee = Marquee(t("demo.bigtype.marquee"),
                               colors=("success", "info", "secondary", "danger", "warning"),
                               clock=app.clock)

        # The base is the small screen: banner, clock and text, marquee.
        # More rows give the parts air; still more, a second banner.
        self.grid = Grid(
            rows=["1fr", ROWS + 1, 1, ROWS], columns=[CLOCK_W, "1fr"], gap=(0, 2),
            children=[self.banner, clockbox, typedbox, self.marquee, self.stars],
            cells=[[0, 0, 1, 2], [1, 0], [1, 1], [3, 0, 1, 2], False],
            variants=[
                (0, 25, {"rows": ["1fr", 1, ROWS + 1, 1, ROWS + 2],
                         "cells": [[0, 0, 1, 2], [2, 0], [2, 1], [4, 0, 1, 2], False]}),
                (0, 34, {"rows": ["1fr", 1, ROWS + 1, 1, ROWS + 2, 1, "1fr"],
                         "cells": [[0, 0, 1, 2], [2, 0], [2, 1], [4, 0, 1, 2], [6, 0, 1, 2]]}),
            ])

        self.axis = Segmented(0, 0, [t("demo.bigtype.axis.x"), t("demo.bigtype.axis.y")],
                              sel=self._axis(), on_change=self._axis_changed)
        self.colors = Segmented(0, 0, [t("demo.bigtype.colors.%d" % n)
                                       for n in range(len(PALETTES))],
                                sel=self._palette(), on_change=self._colors_changed)
        controls = Flex(orientation="h", gap=2, sizes=["auto", "auto", "1fr"], children=[
            self.axis, self.colors, Line(t("demo.bigtype.keys"), role="textMuted", align="right")])

        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1], children=[
            Line(t("demo.bigtype.lacks")), self.grid, controls])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def _typed(self, value):
        self.state["text"] = value

    def _axis_changed(self, index, app):
        self.state["axis"] = index
        self.typed.axis = AXES[index]

    def _colors_changed(self, index, app):
        self.state["colors"] = index
        self.typed.colors = PALETTES[index]

    def tick(self, app, now):
        clock = self.clock
        if clock is None:
            return False
        text = clock_text(app)
        if text != clock.text:
            clock.set_text(text)
            app.invalidate()
        return False            # a new second is in the invalidate() above


PAGE = PageInfo("bigtype", order=60, title="@demo.bigtype.title", blurb="@demo.bigtype.blurb",
                factory=BigTypePage,
                tags=("banner", "big text", "block letters", "font", "clock", "gradient",
                      "marquee", "figlet", "half block"))

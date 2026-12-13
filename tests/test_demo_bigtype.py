"""
The lab page ``bigtype``: block-letter banners, a clock, typed text and a
marquee.

With a fixed clock the page shows the fixed time: a static app reads
10:08:42, and a live one whatever the local time is, a second later the
next. What is typed in the field stands in block letters in the same frame,
a long text shows its end, the two switches change the gradient, the
marquee moves with the app's clock under a gradient that stays put, and the
banners' letters show on their shaders in every theme.

The registry here holds this page and ``glass``. Headless: nothing reaches
a terminal.
"""
import os
import sys
import time
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n, themes  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402
from demo.kit import color  # noqa: E402
from demo.kit.bigtext import ROWS, measure, render  # noqa: E402
from demo.lab import bigtype, glass  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

DARK, LIGHT = themes.THEMES["syard"], themes.THEMES["github-light"]


def _registry():
    return Registry([
        PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                 blurb="@demo.glass.blurb", factory=glass.GlassPage),
        PageInfo("bigtype", section="lab", order=60, title="@demo.bigtype.title",
                 blurb="@demo.bigtype.blurb", factory=bigtype.BigTypePage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _luma(c):
    r, g, b = color.rgb(c)
    return (r * 299 + g * 587 + b * 114) // 1000


def _block(frame, wd):
    """The glyphs in the rect of widget ``wd``, one string per row."""
    return [frame.row(y)[wd.x:wd.x + wd.w] for y in range(wd.y, wd.y + wd.h)]


def _clock(frame, wd):
    """The same for the clock: its text starts at the left edge, and the
    column it stands in may be a cell wider than the text."""
    rows = _block(frame, wd)
    width = measure("00:00:00")
    assert all(not r[width:].strip() for r in rows), rows
    return [r[:width] for r in rows]


def _centred(rows, width):
    """``rows`` as ``BigText`` centres them in ``width`` cells."""
    left = (width - len(rows[0])) // 2
    return [(" " * left + r).ljust(width) for r in rows]


def _at(hour, minute, second):
    return time.struct_time((2026, 12, 6, hour, minute, second, 6, 340, 0))


class _Case(unittest.TestCase):
    SIZE = (100, 30)

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(self.SIZE[0], self.SIZE[1], static=True, page="bigtype",
                              registry=_registry())
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    def go_live(self, now=10.0):
        self.clock = [now]
        self.app.static = False
        self.app.clock = lambda: self.clock[0]
        self.app.pm.refresh()

    def hex(self, value):
        return color.to_hex(self.app.palette, value)


# --------------------------------------------------------------------------- #
class ClockTests(_Case):
    def test_the_page_says_what_it_stands_in_for(self):
        frame = _frame(self.app)
        self.assertIn("No large type in the framework", frame.row(1))
        self.assertFalse(self.page.guarded)

    def test_a_static_app_shows_the_fixed_time(self):
        app, page = self.app, self.page
        self.assertEqual(bigtype.clock_text(app), "10:08:42")
        self.assertEqual(page.clock.text, "10:08:42")
        self.assertGreaterEqual(page.clock.w, measure("10:08:42"))
        self.assertEqual(_clock(_frame(app), page.clock), render("10:08:42"))
        app.on_tick()                                   # a tick changes nothing
        self.assertEqual(_clock(_frame(app), page.clock), render("10:08:42"))

    def test_a_live_clock_shows_the_time_it_is_given(self):
        with mock.patch("demo.kit.sim.time.localtime", return_value=_at(21, 45, 7)) as now:
            self.go_live()
            app, page = self.app, self.page
            self.assertEqual(_clock(_frame(app), page.clock), render("21:45:07"))
            app.on_tick()                               # the same second: the same text
            self.assertEqual(page.clock.text, "21:45:07")
            now.return_value = _at(21, 45, 8)
            self.assertEqual(_clock(_frame(app), page.clock), render("21:45:07"))
            app.on_tick()
            self.assertEqual(page.clock.text, "21:45:08")
            self.assertEqual(_clock(_frame(app), page.clock), render("21:45:08"))
            now.return_value = _at(0, 0, 0)
            app.on_tick()
            self.assertEqual(_clock(_frame(app), page.clock), render("00:00:00"))

    def test_the_tick_is_fast_enough_for_seconds(self):
        app = self.app
        self.assertEqual(app.tick_interval, bigtype.BigTypePage.tick_interval)
        self.assertLessEqual(app.tick_interval, 0.25)
        _send(app, "F2")                                # Home: the page's interval is gone
        self.assertNotEqual(app.nav.current_id(), "bigtype")
        home = type(app.current_page()).tick_interval
        self.assertEqual(app.tick_interval, home if home is not None else app.base_tick_interval)

    def test_the_clock_gradient_runs_down_the_rows(self):
        app, page = self.app, self.page
        for key in ("syard", "github-light"):
            app.set_theme(key)
            frame = _frame(app)
            clock = page.clock
            rows = render(clock.text)
            inks = []
            for r in range(ROWS):
                got = {frame.cell(clock.x + k, clock.y + r)[1]
                       for k, ch in enumerate(rows[r]) if ch != " "}
                self.assertEqual(len(got), 1, (key, r))         # one colour per row
                inks.append(self.hex(got.pop()))
            self.assertEqual(inks, color.gradient(("warning", "danger"), ROWS, app.palette))
            self.assertEqual(len(set(inks)), ROWS)


# --------------------------------------------------------------------------- #
class TypedTests(_Case):
    def type(self, text, clear=True):
        keys = ["BACKSPACE"] * (len(self.page.field.value) if clear else 0) + list(text)
        return _send(self.app, *keys)

    def test_the_field_has_the_focus_and_its_value_is_shown_big(self):
        app, page = self.app, self.page
        self.assertIsInstance(page.field, TextInput)
        self.assertIs(app.focused(), page.field)
        self.assertEqual(page.field.value, "TYPE")
        self.assertEqual(_block(_frame(app), page.typed), _centred(render("TYPE"), page.typed.w))

    def test_typing_changes_the_big_text_in_the_same_frame(self):
        app, page = self.app, self.page
        frame = self.type("hi!")
        self.assertEqual(page.field.value, "hi!")
        self.assertEqual(page.typed.text, "hi!")
        self.assertEqual(page.state["text"], "hi!")
        self.assertEqual(_block(frame, page.typed), _centred(render("HI!"), page.typed.w))
        frame = _send(app, "BACKSPACE")
        self.assertEqual(_block(frame, page.typed), _centred(render("HI"), page.typed.w))
        frame = _send(app, "CTRL_Z")                            # undo is an edit too
        self.assertEqual(page.typed.text, page.field.value)
        self.assertEqual(_block(frame, page.typed),
                         _centred(render(page.field.value), page.typed.w))
        page.field.on_paste("ok", app)                          # and a paste
        frame = _frame(app)
        self.assertEqual(page.typed.text, page.field.value)
        self.assertIn("ok", page.field.value)
        self.assertEqual(page.state["text"], page.field.value)

    def test_an_empty_field_is_an_empty_strip(self):
        frame = self.type("")
        self.assertEqual(self.page.field.value, "")
        self.assertEqual(set("".join(_block(frame, self.page.typed))), {" "})
        self.assertEqual(self.page.state["text"], "")
        self.app.pm.refresh()                                   # and it stays empty
        self.assertEqual(self.page.field.value, "")

    def test_a_long_text_shows_its_end(self):
        page = self.page
        text = "a long line of text 0123456789"
        frame = self.type(text)
        typed = page.typed
        self.assertGreater(measure(text), typed.w)
        self.assertEqual(typed.align, "right")
        self.assertEqual(_block(frame, typed), [r[-typed.w:] for r in render(text)])
        frame = self.type("ok")
        self.assertEqual(typed.align, "center")
        self.assertEqual(_block(frame, typed), _centred(render("OK"), typed.w))

    def test_a_character_outside_the_font_is_a_blank(self):
        frame = self.type("a~b")
        self.assertEqual(_block(frame, self.page.typed),
                         _centred(render("A B"), self.page.typed.w))

    def inks(self, frame):
        """Per row of the typed text: the colours of its inked cells, left
        to right."""
        typed = self.page.typed
        out = []
        for y in range(typed.y, typed.y + typed.h):
            out.append([self.hex(frame.cell(x, y)[1]) for x in range(typed.x, typed.x + typed.w)
                        if frame.cell(x, y)[0] != " "])
        return out

    def test_the_first_switch_turns_the_gradient(self):
        app, page = self.app, self.page
        self.type("WWW")
        across = self.inks(_frame(app))
        self.assertEqual(across[0][0], self.hex("accent"))
        self.assertEqual(across[0][-1], self.hex("info"))
        self.assertEqual(across[0][0], across[4][0])            # a column is one colour
        frame = _send(app, "TAB", "RIGHT")
        self.assertIs(app.focused(), page.axis)
        self.assertEqual((page.axis.sel, page.typed.axis, page.state["axis"]), (1, "y", 1))
        down = self.inks(frame)
        self.assertEqual(len(set(down[0])), 1)                  # a row is one colour
        self.assertEqual([row[0] for row in down],
                         color.gradient(bigtype.PALETTES[0], ROWS, app.palette))
        _send(app, "LEFT")
        self.assertEqual(self.inks(_frame(app)), across)

    def test_the_second_switch_changes_the_colours(self):
        app, page = self.app, self.page
        self.type("WWW")
        frame = _send(app, "TAB", "TAB", "RIGHT")
        self.assertIs(app.focused(), page.colors)
        self.assertEqual((page.colors.sel, page.state["colors"]), (1, 1))
        inks = self.inks(frame)
        self.assertEqual((inks[0][0], inks[0][-1]), (self.hex("warning"), self.hex("danger")))
        frame = _send(app, "RIGHT")
        inks = self.inks(frame)
        self.assertEqual((inks[0][0], inks[0][-1]), (self.hex("danger"), self.hex("secondary")))
        self.assertGreater(len(set(inks[0])), 8)
        app.set_theme("github-light")                           # roles: the theme decides
        inks = self.inks(_frame(app))
        self.assertEqual(inks[0][0], color.to_hex(LIGHT, "danger"))

    def test_text_and_switches_outlive_a_remount(self):
        app = self.app
        self.type("abc")
        _send(app, "TAB", "RIGHT", "TAB", "RIGHT", "RIGHT")
        field = self.page.field
        app.pm.refresh()
        page = self.page
        self.assertIsNot(page.field, field)
        self.assertEqual(page.field.value, "abc")
        self.assertEqual((page.axis.sel, page.colors.sel), (1, 2))
        self.assertEqual((page.typed.axis, page.typed.colors), ("y", bigtype.PALETTES[2]))
        self.assertEqual(_block(_frame(app), page.typed), _centred(render("ABC"), page.typed.w))
        app.open("glass")
        app.open("bigtype")
        self.assertEqual(self.page.field.value, "abc")


# --------------------------------------------------------------------------- #
class MarqueeTests(_Case):
    def expect(self, marquee, shift):
        tw, period, w = len(marquee.rows[0]), marquee.period(), marquee.w
        rows = ["".join(line[(c + shift) % period] if (c + shift) % period < tw else " "
                        for c in range(w)) for line in marquee.rows]
        pad = (marquee.h - ROWS) // 2
        blank = " " * w
        return [blank] * pad + rows + [blank] * (marquee.h - ROWS - pad)

    def test_a_static_app_shows_the_start_and_stands_still(self):
        app, page = self.app, self.page
        m = page.marquee
        self.assertEqual(m.text, i18n.t("demo.bigtype.marquee"))
        self.assertEqual(m.rows, render(m.text))
        self.assertEqual(m.h, ROWS + 2)                         # with a row of air each side
        self.assertEqual(_block(_frame(app), m), self.expect(m, 0))
        self.assertFalse(m.animating)
        self.assertTrue(m.cache_draw)
        app._tick_animating()
        self.assertFalse(app._animating)

    def test_a_live_app_moves_it_with_the_clock(self):
        self.go_live(10.0)
        app, m = self.app, self.page.marquee
        frame = _frame(app)
        self.assertEqual(m.shift(10.0), 140 % m.period())
        self.assertEqual(_block(frame, m), self.expect(m, m.shift(10.0)))
        self.assertTrue(m.animating)
        self.assertFalse(m.cache_draw)
        app._tick_animating()
        self.assertTrue(app._animating)
        self.clock[0] = 10.0 + 3.5 / m.speed
        self.assertEqual(m.shift(self.clock[0]), (140 + 3) % m.period())
        self.assertEqual(_block(_frame(app), m), self.expect(m, m.shift(self.clock[0])))

    def test_it_comes_round_again(self):
        m = self.page.marquee
        period = m.period()
        self.assertEqual(period, measure(m.text) + m.gap)
        self.assertEqual(m.shift(0.0), 0)
        self.assertEqual(m.shift((period + 0.5) / m.speed), 0)
        self.assertEqual(m.shift((period - 0.5) / m.speed), period - 1)
        for now in (0.0, 3.3, 1000.0, 123456.7):
            self.assertTrue(0 <= m.shift(now) < period)

    def test_the_gradient_stays_where_it_is(self):
        self.go_live(10.0)
        app, m = self.app, self.page.marquee
        want = color.gradient(m.colors, m.w, app.palette)
        seen = set()
        for step in range(4):
            self.clock[0] = 10.0 + step * 0.9
            frame = _frame(app)
            for r in range(ROWS):
                y = m.y + (m.h - ROWS) // 2 + r
                for c in range(m.w):
                    ch, fg, bg, _at = frame.cell(m.x + c, y)
                    self.assertEqual(self.hex(bg), self.hex(m.bg))
                    if ch != " ":
                        self.assertEqual(self.hex(fg), want[c], (step, c))
                        seen.add(c)
        self.assertGreater(len(seen), m.w * 0.9)                # letters came by everywhere

    def test_a_marquee_without_room_or_text_draws_nothing_wrong(self):
        from console_ui.screen import Screen
        scr = Screen(40, 8)
        app = types.SimpleNamespace(static=True, clock=lambda: 0.0)
        for text, w, h in (("", 30, 5), ("AB", 0, 5), ("AB", 30, 0), ("AB", 3, 2), ("AB", 40, 8)):
            m = bigtype.Marquee(text)
            m.x, m.y, m.w, m.h = 0, 0, w, h
            m.draw(scr, DARK, app, False)
        self.assertFalse(bigtype.Marquee("").animating)


# --------------------------------------------------------------------------- #
class BannerTests(_Case):
    SIZE = (140, 40)

    def test_the_letters_lie_over_the_shader(self):
        app, page = self.app, self.page
        frame = _frame(app)
        for band, text in ((page.banner, "consoleUI"), (page.stars, "BIG TYPE")):
            self.assertEqual(band.text.text, text)
            self.assertEqual((band.under.x, band.under.y, band.under.w, band.under.h),
                             (band.x, band.y, band.w, band.h))
            self.assertGreaterEqual(band.h, ROWS + 2)
            rows = render(text)
            left = band.x + (band.w - len(rows[0])) // 2
            top = band.y + (band.h - ROWS) // 2
            self.assertEqual(band.text.y, top)
            pixels = band.under.pixels(band.w, band.h * 2, band.under.t, app.palette)
            kinds = set()
            for r in range(ROWS):
                for k, glyph in enumerate(rows[r]):
                    x, y = left + k, top + r
                    ch, fg, bg, _at = frame.cell(x, y)
                    px, py = x - band.x, (y - band.y) * 2
                    if glyph == " ":                    # the shader shows through
                        self.assertEqual((ch, fg, bg), ("▀", pixels[py][px], pixels[py + 1][px]))
                    else:
                        self.assertEqual(ch, glyph, (text, r, k))
                        kinds.add(glyph)
                        if glyph == "▀":                # the lower pixel is the shader's
                            self.assertEqual(bg, pixels[py + 1][px])
                        elif glyph == "▄":              # the upper one
                            self.assertEqual(bg, pixels[py][px])
            self.assertEqual(kinds, {"█", "▀", "▄"})
            # and beside the text the band is all shader
            self.assertEqual(set(frame.row(band.y)[band.x:band.x + band.w]), {"▀"})

    def test_the_letters_show_on_their_ground_in_every_theme(self):
        app, page = self.app, self.page
        for key in themes.ordered():
            app.set_theme(key)
            frame = _frame(app)
            ground = _luma(color.to_hex(app.palette, "desktopBg"))
            for band in (page.banner, page.stars):
                inks = {frame.cell(x, y)[1]
                        for y in range(band.text.y, band.text.y + ROWS)
                        for x in range(band.x, band.x + band.w) if frame.cell(x, y)[0] == "█"}
                self.assertTrue(inks, key)
                for ink in inks:
                    self.assertGreaterEqual(abs(_luma(self.hex(ink)) - ground), 80, (key, ink))

    def test_the_glow_stays_near_the_ground_in_every_theme(self):
        glow = bigtype.Glow()
        seen = set()
        for key in themes.ordered():
            pal = themes.THEMES[key]
            version = glow.version
            glow.prepare(pal)
            glow.prepare(pal)
            self.assertLessEqual(glow.version, version + 1)
            self.assertEqual(glow.stops[0], color.to_hex(pal, "desktopBg"))
            self.assertEqual(glow.stops[1], color.hex_of(color.mix(
                color.to_rgb(pal, "desktopBg"), color.to_rgb(pal, "accent"), 0.5)))
            rows = glow.frame(40, 20, 1.0)
            ground = _luma(color.to_hex(pal, "desktopBg"))
            self.assertLess(max(_luma(c) for row in rows for c in row), ground + 130, key)
            seen.add(tuple(rows[0]))
        self.assertGreater(len(seen), 15)

    def test_a_static_app_shows_still_banners_and_a_live_one_moves_them(self):
        app, page = self.app, self.page
        self.assertFalse(page.banner.animating)
        self.go_live()
        app, page = self.app, self.page
        one = _frame(app)
        self.assertTrue(page.banner.animating)
        self.assertTrue(page.stars.animating)
        self.clock[0] += 1.0
        two = _frame(app)
        for band in (page.banner, page.stars):
            a = [one.cell(x, band.y)[1:3] for x in range(band.x, band.x + band.w)]
            b = [two.cell(x, band.y)[1:3] for x in range(band.x, band.x + band.w)]
            self.assertNotEqual(a, b)


# --------------------------------------------------------------------------- #
class LayoutTests(_Case):
    def parts(self):
        page = self.page
        shown = page.grid.children() if callable(page.grid.children) else page.grid.children
        return page, [id(c) for c in shown]

    def test_more_rows_give_more(self):
        app = self.app
        # 80x24: the least; no air round the marquee, no second banner
        _send(app, ("RESIZE", 80, 24, None))
        page, shown = self.parts()
        self.assertFalse(page.guarded)
        self.assertEqual(page.marquee.h, ROWS)
        self.assertNotIn(id(page.stars), shown)
        self.assertGreaterEqual(page.banner.h, ROWS + 2)
        self.assertGreater(page.marquee.y, page.clock.y + ROWS)     # a blank row between
        self.assertEqual(check.bounds_problems(app), [])
        # 100x30: air
        _send(app, ("RESIZE", 100, 30, None))
        page, shown = self.parts()
        self.assertEqual(page.marquee.h, ROWS + 2)
        self.assertNotIn(id(page.stars), shown)
        self.assertEqual(check.bounds_problems(app), [])
        # 140x40: the second banner
        frame = _send(app, ("RESIZE", 140, 40, None))
        page, shown = self.parts()
        self.assertIn(id(page.stars), shown)
        self.assertGreaterEqual(page.stars.h, ROWS + 2)
        self.assertEqual(page.stars.y + page.stars.h, page.axis.y)  # down to the switches
        self.assertEqual(check.bounds_problems(app), [])
        self.assertIn("█", frame.row(page.stars.text.y))

    def test_the_clock_is_whole_at_the_least_size(self):
        app = self.app
        width, height = bigtype.BigTypePage.min_size
        frame = _send(app, ("RESIZE", width, height + 2, None))
        page = self.page
        self.assertFalse(page.guarded)
        self.assertEqual(_clock(frame, page.clock), render("10:08:42"))
        self.assertGreaterEqual(page.typed.w, measure("TYPE"))
        self.assertEqual(_block(frame, page.typed), _centred(render("TYPE"), page.typed.w))
        self.assertEqual(check.bounds_problems(app), [])
        _send(app, ("RESIZE", width - 1, height + 2, None))
        self.assertTrue(self.page.guarded)

    def test_no_capture_is_left_behind(self):
        app = self.app
        before = (app.key_capture, app.mouse_capture, app.theme_key)
        app.open("glass")
        app.open("bigtype")
        app.open("glass")
        self.assertEqual((app.key_capture, app.mouse_capture, app.theme_key), before)


if __name__ == "__main__":
    unittest.main()

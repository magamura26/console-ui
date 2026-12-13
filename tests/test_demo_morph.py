"""
The lab page ``morph``: themes cross-fade.

With a clock the test moves: half way through a fade every role's colour
lies between the two themes' colours, the whole screen is marked for
sending, and at the end the app is in the target theme proper. A static app
switches at once. What the auto switch changed is undone on leaving; what
the person chose stays.

The registry here holds this page and ``glass``. Headless: nothing reaches
a terminal.
"""
import os
import sys
import types
import unittest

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
from demo.kit import color  # noqa: E402
from demo.lab import glass, morph  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

THEMES = themes.THEMES


def _registry():
    return Registry([
        PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                 blurb="@demo.glass.blurb", factory=glass.GlassPage),
        PageInfo("morph", section="lab", order=40, title="@demo.morph.title",
                 blurb="@demo.morph.blurb", factory=morph.MorphPage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _between(a, b, c):
    """Is every channel of ``c`` between those of ``a`` and ``b``?"""
    return all(min(x, y) <= z <= max(x, y) for x, y, z in zip(a, b, c))


class BlendTests(unittest.TestCase):
    def test_the_ends_are_the_two_palettes(self):
        a, b = THEMES["syard"], THEMES["github-light"]
        for role in themes.ROLE_KEYS:
            self.assertEqual(morph.blend(a, b, 0)[role], color.hex_of(a[role]), role)
            self.assertEqual(morph.blend(a, b, 1)[role], color.hex_of(b[role]), role)
        self.assertEqual(set(morph.blend(a, b, 0.3)), set(b))

    def test_half_way_is_half_way_for_every_role(self):
        a, b = THEMES["dracula"], THEMES["solarized-light"]
        mid = morph.blend(a, b, 0.5)
        for role in themes.ROLE_KEYS:
            ca, cb, cm = color.rgb(a[role]), color.rgb(b[role]), color.rgb(mid[role])
            for x, y, z in zip(ca, cb, cm):
                self.assertLessEqual(abs(z - (x + y) / 2.0), 0.5, role)

    def test_what_is_not_a_colour_is_not_mixed(self):
        a, b = THEMES["dracula"], THEMES["monokai"]
        self.assertEqual(morph.blend(a, b, 0.2)["name"], a["name"])
        self.assertEqual(morph.blend(a, b, 0.8)["name"], b["name"])
        self.assertEqual(morph.blend(a, b, -3)["accent"], color.hex_of(a["accent"]))
        self.assertEqual(morph.blend(a, b, 7)["accent"], color.hex_of(b["accent"]))

    def test_the_swatches_show_every_role(self):
        self.assertEqual(len(morph.ROLES), len(set(morph.ROLES)))
        self.assertEqual(set(morph.ROLES), set(themes.ROLE_KEYS))

    def test_a_large_terminal_fades_in_fewer_steps(self):
        small = types.SimpleNamespace(cols=100, rows=30)
        large = types.SimpleNamespace(cols=200, rows=60)
        self.assertEqual(morph.steps_for(small, 0.5), 10)       # one per STEP
        self.assertEqual(morph.steps_for(large, 0.5), 3)
        self.assertLess(morph.steps_for(large, 2.0), morph.steps_for(small, 2.0))
        self.assertEqual(morph.steps_for(small, 0.25), 5)

    def test_a_fade_knows_its_step(self):
        m = morph.Morph(THEMES["dracula"], "monokai", 10.0, 0.5, 10)
        self.assertEqual([m.due(t) for t in (9.0, 10.0, 10.04, 10.05, 10.25, 10.49, 10.5, 99.0)],
                         [0, 0, 0, 1, 5, 9, 10, 10])
        self.assertEqual(m.palette(0)["accent"], color.hex_of(THEMES["dracula"]["accent"]))
        self.assertEqual(m.palette(10)["accent"], color.hex_of(THEMES["monokai"]["accent"]))
        self.assertEqual(m.progress(10.25), 0.5)


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="morph", registry=_registry())
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    def go_live(self):
        self.clock = [100.0]
        self.app.static = False
        self.app.clock = lambda: self.clock[0]
        self.app.pm.refresh()
        _frame(self.app)

    def at(self, seconds):
        """Move the clock to ``seconds`` after 100 and tick."""
        self.clock[0] = 100.0 + seconds
        self.app.on_tick()

    def pick(self, key):
        """Choose ``key`` in the list, as a click on its row would."""
        box = self.page.listbox
        box.sel = self.page.keys.index(key)
        box.on_select(box.sel, self.app)


class StaticTests(_Case):
    def test_a_static_app_switches_at_once(self):
        app, page = self.app, self.page
        self.assertEqual(app.theme_key, "syard")
        self.assertEqual(page.keys[page.listbox.sel], "syard")
        self.pick("dracula")
        self.assertEqual(app.theme_key, "dracula")
        self.assertIs(app.palette, THEMES["dracula"])
        self.assertIsNone(page.morph)
        app.on_tick()
        self.assertIs(app.palette, THEMES["dracula"])

    def test_a_key_on_the_list_starts_it(self):
        app, page = self.app, self.page
        self.assertIs(app.focused(), page.listbox)
        nxt = page.keys[page.listbox.sel + 1]
        _send(app, "DOWN")
        self.assertEqual(app.theme_key, nxt)

    def test_the_patches_carry_role_names_and_values(self):
        app, page = self.app, self.page
        frame = _frame(app)
        sw = page.swatches
        seen = 0
        for i, role in enumerate(sw.roles):
            x, y, w, h = sw.rect(i)
            self.assertGreaterEqual(h, 2)
            self.assertEqual(frame.cell(x + 1, y)[2], role)             # painted in the role
            self.assertTrue(frame.row(y)[x + 1:x + w].strip().startswith(role[:w - 3]), role)
            self.assertEqual(frame.row(y + 1)[x + 1:x + 8], color.to_hex(app.palette, role))
            seen += 1
        self.assertEqual(seen, 35)
        self.assertEqual(check.bounds_problems(app), [])

    def test_every_size_composes_inside(self):
        for size in ((140, 40), (80, 24), (66, 20)):
            _send(self.app, ("RESIZE", size[0], size[1], None))
            self.assertFalse(self.page.guarded, size)
            self.assertEqual(check.bounds_problems(self.app), [])
            spec = self.page.swatches
            last = spec.rect(len(spec.roles) - 1)
            self.assertLessEqual(last[1] + last[3], spec.y + spec.h, size)
            self.assertGreaterEqual(self.page.band.h, 3, size)


class FadeTests(_Case):
    def setUp(self):
        super().setUp()
        self.go_live()

    def test_half_way_every_role_lies_between_the_two_themes(self):
        app, page = self.app, self.page
        a, b = THEMES["syard"], THEMES["github-light"]
        self.pick("github-light")
        self.assertIsNotNone(page.morph)
        self.assertEqual(page.morph.steps, 10)
        self.assertIs(app.palette, a)                   # nothing shown yet
        self.at(0.25)
        mid = app.palette
        self.assertIsNot(mid, a)
        self.assertIsNot(mid, b)
        self.assertEqual(app.theme_key, "syard")   # not there yet
        self.assertEqual(page.morph.step, 5)
        differ = 0
        for role in themes.ROLE_KEYS:
            ca, cb, cm = color.rgb(a[role]), color.rgb(b[role]), color.rgb(mid[role])
            self.assertTrue(_between(ca, cb, cm), role)
            self.assertEqual(mid[role], color.mix(color.hex_of(a[role]), color.hex_of(b[role]), 0.5))
            if ca != cb:
                differ += 1
                self.assertNotEqual(cm, ca, role)
                self.assertNotEqual(cm, cb, role)
        self.assertGreater(differ, 25)
        # the screen shows it: a cell in a role resolves to the colour between
        frame = _frame(app)
        sw = page.swatches
        x, y, _w, _h = sw.rect(sw.roles.index("accent"))
        self.assertEqual(frame.cell(x + 1, y)[2], "accent")
        shown = color.to_rgb(app.palette, frame.cell(x + 1, y)[2])
        self.assertTrue(_between(color.rgb(a["accent"]), color.rgb(b["accent"]), shown))
        self.assertEqual(frame.row(y + 1)[x + 1:x + 8], mid["accent"])
        self.assertEqual(page.track.value, 0.5)
        self.assertIn(" 50 %", frame.row(page.track.y))

    def test_a_step_sends_the_whole_screen_again(self):
        app = self.app
        _frame(app)
        app.screen._dirty[:] = bytes(len(app.screen._dirty))    # all sent
        self.pick("dracula")
        self.at(0.02)                                   # before the first step
        self.assertFalse(any(app.screen._dirty))
        self.at(0.05)
        self.assertTrue(all(app.screen._dirty))
        self.assertTrue(app._needs_paint)

    def test_it_ends_in_the_target_theme(self):
        app, page = self.app, self.page
        self.pick("dracula")
        shown = []
        for n in range(1, 14):
            self.at(n * 0.05)
            if app.palette not in shown:
                shown.append(app.palette)
        self.assertEqual(app.theme_key, "dracula")
        self.assertIs(app.palette, THEMES["dracula"])
        self.assertIsNone(page.morph)
        self.assertEqual(len(shown), 10)                # nine between, then the theme
        reds = [color.rgb(p["winBg"])[0] for p in shown]
        self.assertEqual(reds, sorted(reds))            # one way, no jumping back
        self.assertEqual(page.track.value, 1.0)
        _frame(app)

    def test_a_new_pick_half_way_goes_on_from_there(self):
        app, page = self.app, self.page
        self.pick("github-light")
        self.at(0.25)
        mid = dict(app.palette)
        self.pick("dracula")
        self.assertEqual(page.morph.key, "dracula")
        self.assertEqual(page.morph.start, mid)
        self.assertEqual(page.morph.began, 100.25)
        self.at(0.25 + 0.05)
        want = morph.blend(mid, THEMES["dracula"], 0.1)
        self.assertEqual(app.palette["winBg"], want["winBg"])
        self.at(0.25 + 0.6)
        self.assertEqual(app.theme_key, "dracula")

    def test_the_fade_time_follows_the_switch(self):
        app, page = self.app, self.page
        page.speed.select(3, app)                       # 2 s
        self.assertEqual(page.seconds(), 2.0)
        self.pick("dracula")
        self.at(1.0)
        self.assertEqual(page.morph.step * 2, page.morph.steps)
        self.at(2.0)
        self.assertEqual(app.theme_key, "dracula")
        app.pm.refresh()
        self.assertEqual(self.page.speed.sel, 3)

    def test_another_change_of_the_palette_ends_the_fade(self):
        app, page = self.app, self.page
        self.pick("github-light")
        self.at(0.25)
        app.set_theme("monokai")                        # the Theme dialog, say
        self.at(0.30)
        self.assertIsNone(page.morph)
        self.assertEqual(app.theme_key, "monokai")
        self.assertIs(app.palette, THEMES["monokai"])
        self.assertEqual(page.keys[page.listbox.sel], "monokai")
        self.at(2.0)
        self.assertEqual(app.theme_key, "monokai")
        app.open("glass")                               # and it counts as chosen
        self.assertEqual(app.theme_key, "monokai")

    def test_leaving_half_way_ends_on_the_chosen_theme(self):
        app = self.app
        self.pick("github-light")
        self.at(0.25)
        app.open("glass")
        self.assertEqual(app.theme_key, "github-light")
        self.assertIs(app.palette, THEMES["github-light"])

    def test_auto_walks_the_themes_and_leaving_takes_it_back(self):
        app, page = self.app, self.page
        start = app.theme_key
        idx = page.listbox.sel
        page.auto.on = True
        self.at(morph.HOLD - 0.1)
        self.assertIsNone(page.morph)
        self.at(morph.HOLD)
        self.assertIsNotNone(page.morph)
        first = page.keys[(idx + 1) % len(page.keys)]
        self.assertEqual(page.morph.key, first)
        self.assertEqual(page.listbox.sel, (idx + 1) % len(page.keys))
        self.at(morph.HOLD + 0.5)
        self.assertEqual(app.theme_key, first)
        self.at(morph.HOLD + 0.5 + morph.HOLD)          # rests, then moves on
        self.assertEqual(page.morph.key, page.keys[(idx + 2) % len(page.keys)])
        self.at(morph.HOLD + 0.5 + morph.HOLD + 0.2)
        self.assertNotIn(app.palette, list(THEMES.values()))
        app.open("glass")                               # half way through the second
        self.assertEqual(app.theme_key, start)
        self.assertIs(app.palette, THEMES[start])
        app.open("morph")
        self.assertTrue(self.page.auto.on)              # the switch is kept

    def test_a_pick_during_auto_is_kept(self):
        app, page = self.app, self.page
        page.auto.on = True
        self.at(morph.HOLD)
        self.at(morph.HOLD + 0.5)
        self.pick("dracula")
        self.at(morph.HOLD + 1.1)
        self.assertEqual(app.theme_key, "dracula")
        app.open("glass")
        self.assertEqual(app.theme_key, "dracula")


if __name__ == "__main__":
    unittest.main()

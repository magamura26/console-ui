"""
The chrome page: each of the four views shows its own chrome while the app
keeps its own, the look controls change the app and the sample, the intro
replays and the transition plays through ``App.reveal``, and every flag the
page changed is back when the page is left.

Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import nav  # noqa: E402
from demo.features import chrome  # noqa: E402

SIZE = (100, 30)


def _rows(frame, w):
    """The text of ``w``'s rect, one string per row."""
    lines = frame.text().split("\n")
    return [lines[y][w.x:w.x + w.w] for y in range(w.y, w.y + w.h)]


class ChromePageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(*SIZE, static=True, page="home")
        self.saved = {k: getattr(self.app, k) for k in chrome.FLAGS}
        self.app.pm.goto(self.app.page("chrome"))
        self.page = self.app.pm.current

    def test_each_view_has_its_own_chrome_and_the_app_keeps_its_own(self):
        frame = Harness(self.app, size=SIZE).frame()
        self.assertEqual(self.app.chrome, "two-row")
        views = dict(zip(chrome.MODES, self.page.views))
        for mode, view in views.items():
            with self.subTest(mode=mode):
                self.assertEqual(view.inner.chrome, mode)
        two, one, hot, none = (_rows(frame, views[m]) for m in chrome.MODES)
        self.assertIn("File", two[0])
        self.assertIn("Ctrl+Q", two[-1])
        self.assertIn("F10", one[0])
        self.assertIn("F1", hot[-1])
        self.assertIn("File", hot[0])
        self.assertTrue(none[0].startswith("┌"))
        rows = [v.inner.page_rect()[3] for v in self.page.views]
        self.assertEqual(rows[0] + 2, rows[3])            # two-row spends two rows
        self.assertEqual(rows[1] + 1, rows[3])            # one-row spends one

    def test_the_look_controls_change_the_app_and_the_sample(self):
        Harness(self.app, size=SIZE).frame()
        p, app = self.page, self.app
        p.toggles["zebra"].on = False
        p.toggles["dotted"].on = False
        p.style.select(1, app)
        p.tick(app, 0)
        self.assertFalse(app.zebra)
        self.assertFalse(app.dotted)
        self.assertEqual(app.shadow_style, "solid")
        inner = p.sample.inner
        self.assertFalse(inner.zebra)
        self.assertEqual(inner.shadow_style, "solid")

    def test_the_transition_and_its_duration(self):
        p, app = self.page, self.app
        p.transition.sel = chrome.TRANSITIONS.index("dissolve")
        p.duration.value = 9
        p.tick(app, 0)
        self.assertEqual(app.page_transition, "dissolve")
        self.assertAlmostEqual(app.transition_duration, 0.9)
        with mock.patch.object(app, "reveal") as reveal:
            p.try_transition(app)
            p.intro_fx.select(chrome.INTROS.index("wipe"), app)
            p.replay(app)
        first, second = reveal.call_args_list
        self.assertEqual(first.args[0], "dissolve")
        self.assertIn("old_rects", first.kwargs)
        self.assertEqual(second.args[0], "wipe")
        self.assertAlmostEqual(second.kwargs["duration"], 0.9)

    def test_an_effect_starts_from_another_screen(self):
        # an effect over a terminal that shows the page already moves nothing
        p, app = self.page, self.app
        Harness(app, size=SIZE).frame()
        p.transition.select(chrome.TRANSITIONS.index("windows"), app)
        for run, want in ((p.replay, False), (p.try_transition, True)):
            with self.subTest(run=run.__name__):
                seen = []
                with mock.patch.object(app, "repaint",
                                       lambda: seen.append(list(app.widgets))),                         mock.patch.object(app, "reveal") as reveal:
                    run(app)
                self.assertEqual(len(seen), 1)
                self.assertNotIn(p.root, seen[0])         # the page was off the screen
                self.assertEqual(bool(seen[0]), want)     # empty desktop / another page
                self.assertIn(p.root, app.widgets)        # and is back
                self.assertEqual(reveal.call_args.kwargs["rects"], p.rects())
                self.assertEqual(len(p.rects()), 4 + len(chrome.MODES))

    def test_replay_runs_in_the_loop(self):
        for key in ("windows", "dissolve", "wipe"):
            with self.subTest(effect=key):
                self.page.intro_fx.select(chrome.INTROS.index(key), self.app)
                self.app.post(self.page.replay, self.app)
                self.app.post(self.page.try_transition, self.app)
                Harness(self.app, size=SIZE).run([[], []])

    def test_every_flag_is_put_back_on_leaving(self):
        p, app = self.page, self.app
        for tg in p.toggles.values():
            tg.on = not tg.on
        p.style.select(1, app)
        p.transition.sel = chrome.TRANSITIONS.index("expand")
        p.duration.value = 12
        p.tick(app, 0)
        self.assertNotEqual({k: getattr(app, k) for k in chrome.FLAGS}, self.saved)
        nav.home(app)
        self.assertEqual({k: getattr(app, k) for k in chrome.FLAGS}, self.saved)
        app.pm.goto(app.page("chrome"))                   # the choice is remembered
        self.assertEqual(app.page_transition, "expand")
        self.assertEqual(app.shadow_style, "solid")


if __name__ == "__main__":
    unittest.main()

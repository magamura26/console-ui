"""The frame-rate indicator (``App.show_fps``) and its system-menu toggle.

Headless: an ``App`` on a counting transport (``tests/bench/perf/kit.CountT``
pattern, inlined) composes and renders for real; the clock the indicator reads
is ``time.monotonic``, patched where a test needs the window to pass.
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

from console_ui import i18n  # noqa: E402
from console_ui import app as app_mod  # noqa: E402
from console_ui._accel import core_backend  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

COLS, ROWS = 100, 30


class _Sink:
    def write(self, s):
        pass

    def flush(self):
        pass


def _app(**kw):
    a = App(cols=COLS, rows=ROWS, system_menu=True,
            transport=PipeTransport(cols=COLS, rows=ROWS, stream=_Sink()), **kw)
    a.menubar = [("&File", [])]
    return a


def _row0(app):
    s = app.screen
    return "".join(s.ch[:s.cols])


class FpsIndicator(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_off_by_default_and_not_drawn(self):
        a = _app()
        self.assertFalse(a.show_fps)
        a.repaint()
        self.assertNotIn("fps", _row0(a))

    def test_menu_item_toggles_and_shows_state(self):
        a = _app()
        item = [it for it in a.system_menu_items() if it.get("label") == "&FPS counter  F12"][0]
        self.assertEqual(item["hint"], "off")
        item["action"](a)
        self.assertTrue(a.show_fps)
        item = [it for it in a.system_menu_items() if it.get("label") == "&FPS counter  F12"][0]
        self.assertEqual(item["hint"], "on")
        item["action"](a)
        self.assertFalse(a.show_fps)

    def test_drawn_just_left_of_the_size(self):
        a = _app()
        a.toggle_fps()
        a.repaint()
        row = _row0(a).rstrip()
        size = "%d×%d" % (COLS, ROWS)
        self.assertTrue(row.endswith(size), row)
        head = row[:-len(size)].rstrip()
        self.assertTrue(head.endswith(" ms " + core_backend()), row)
        self.assertRegex(head, r"\d+ fps \d+\.\d ms (py|rust)$")

    def test_one_row_chrome_draws_it_too(self):
        a = _app()
        a.chrome = "one-row"
        a.toggle_fps()
        a.repaint()
        self.assertIn(" fps ", _row0(a))

    def test_counts_sent_frames_in_the_window(self):
        a = _app()
        a.toggle_fps()
        t = [1000.0]
        with mock.patch.object(app_mod.time, "monotonic", lambda: t[0]):
            for i in range(5):
                a.screen.mark_all_dirty()   # every frame sends bytes
                a.repaint()
                t[0] += 0.1
            self.assertTrue(a.fps_text().startswith("5 fps "), a.fps_text())
            t[0] += 1.0
            self.assertTrue(a.fps_text().startswith("0 fps "), a.fps_text())

    def test_idle_settles_without_a_refresh_loop(self):
        a = _app()
        a.toggle_fps()
        t = [2000.0]
        with mock.patch.object(app_mod.time, "monotonic", lambda: t[0]):
            a.repaint()                     # one real frame; drawn before it counted
            a._needs_paint = False
            a._tick_fps()
            self.assertTrue(a._needs_paint)     # now "1 fps": refresh once
            a.repaint()
            a._needs_paint = False
            a._tick_fps()
            self.assertFalse(a._needs_paint)    # that refresh was not counted
            t[0] += 1.5                     # the real frame leaves the window
            a._tick_fps()
            self.assertTrue(a._needs_paint)     # "0 fps": refresh once more
            a.repaint()
            a._needs_paint = False
            t[0] += 1.5
            a._tick_fps()
            self.assertFalse(a._needs_paint)    # the refresh was not counted


class Uncapped(unittest.TestCase):
    """``App.uncapped``: the menu toggle, and the loop waits it removes."""

    def setUp(self):
        i18n.set("en")

    def _item(self, a):
        return [i for i in a.system_menu_items()
                if i.get("label") == i18n.t("menu.uncapped") + "  Shift+F12"][0]

    def test_menu_item_toggles_and_shows_state(self):
        a = _app()
        self.assertFalse(a.uncapped)
        self.assertEqual(self._item(a)["hint"], i18n.t("menu.fps.off"))
        self._item(a)["action"](a)
        self.assertTrue(a.uncapped)
        self.assertEqual(self._item(a)["hint"], i18n.t("menu.fps.on"))
        a.toggle_uncapped()
        self.assertFalse(a.uncapped)

    def test_no_read_wait_while_animating(self):
        a = _app()
        a._animating = True
        self.assertGreater(a._read_timeout(), 0.0)
        a.uncapped = True
        self.assertEqual(a._read_timeout(), 0.0)
        a._animating = False                    # idle: the normal tick wait
        self.assertGreater(a._read_timeout(), 0.0)

    def test_no_fps_cap_on_input_frames(self):
        a = _app()
        a._running = True
        a._last_input_paint = app_mod.time.monotonic()
        a._had_input = True
        a.invalidate()
        a._present_if_needed()
        self.assertIsNotNone(a._paint_due)      # capped: the frame waits
        a.uncapped = True
        a._had_input = True
        a._present_if_needed()
        self.assertIsNone(a._paint_due)         # uncapped: painted at once
        self.assertFalse(a._needs_paint)

    def test_counts_composed_frames_and_says_so(self):
        a = _app()
        a.show_fps = True
        a.uncapped = True
        a._fps_log = None
        a.repaint()
        a.repaint()
        self.assertEqual(len(a._fps_log), 2)    # both composed frames count
        self.assertTrue(a.fps_text().endswith(" uncapped"))

    def test_every_language_has_the_label(self):
        for lang in ("en", "de", "es", "fr", "hu"):
            i18n.set(lang)
            self.assertNotEqual(i18n.t("menu.uncapped"), "menu.uncapped")
        i18n.set("en")


class Shortcuts(unittest.TestCase):
    """``fps_key`` and friends: global keys for the system menu's items."""

    def setUp(self):
        i18n.set("en")

    def test_f12_toggles_the_counter_and_shift_f12_uncapped(self):
        a = _app()
        a._dispatch("F12")
        self.assertTrue(a.show_fps)
        a._dispatch("SHIFT_F12")
        self.assertTrue(a.uncapped)
        a._dispatch("F12")
        self.assertFalse(a.show_fps)

    def test_any_key_from_the_config_and_none_turns_it_off(self):
        a = _app()
        a.apply_config({"keys": {"fps": "CTRL_K", "uncapped": None}})
        a._dispatch("F12")
        self.assertFalse(a.show_fps)            # F12 is no longer the key
        a._dispatch("CTRL_K")
        self.assertTrue(a.show_fps)
        a._dispatch("SHIFT_F12")
        self.assertFalse(a.uncapped)
        labels = [i["label"] for i in a.system_menu_items() if "label" in i]
        self.assertIn("&FPS counter  Ctrl+K", labels)
        self.assertIn("&Uncapped frame rate", labels)

    def test_config_file_keeps_the_new_names(self):
        from console_ui import config
        self.assertEqual(config._clean({"keys": {"fps": "F5", "about": None, "x": "F6"}}),
                         {"keys": {"fps": "F5", "about": None}})

    def test_key_text(self):
        self.assertEqual(App.key_text("CTRL_SHIFT_K"), "Ctrl+Shift+K")
        self.assertEqual(App.key_text("SHIFT_F12"), "Shift+F12")
        self.assertEqual(App.key_text("ALT_PGDN"), "Alt+Pgdn")
        self.assertEqual(App.key_text(None), "")


class DemoArgs(unittest.TestCase):
    def test_no_cap_and_fps_flags(self):
        import demo
        seen = {}
        with mock.patch.object(App, "run", lambda self: seen.update(
                uncapped=self.uncapped, fps=self.show_fps)), \
                mock.patch.object(demo.tape, "install", lambda app: None):
            demo.main(["--no-cap", "--fps", "--no-saver"])
        self.assertEqual(seen, {"uncapped": True, "fps": True})


if __name__ == "__main__":
    unittest.main()

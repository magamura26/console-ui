"""
The dialogs page: every button opens its dialog through ``app.modal`` and
Esc closes it, answers are logged (a masked one by length only), ``choose``
previews themes and puts the old one back on cancel, the custom modal, the
toasts, the three tooltip forms found under the pointer, the right-click
menus, the form, the popup menu and the copy job with its progress box, and ``hover`` / ``mouse_capture`` put back when the page is left.

Headless: nothing reaches a terminal.
"""
import os
import sys
import tempfile
import time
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
from console_ui.pathfield import PathField  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import nav  # noqa: E402
from demo.features import dialogs  # noqa: E402

SIZE = (100, 30)


class DialogsPageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        # the file dialogs read pins: never the user's own places.json
        folder = tempfile.TemporaryDirectory(prefix="conui-demo-dialogs-")
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {"CONUI_CONFIG":
                                           os.path.join(folder.name, "config.json")})
        env.start()
        self.addCleanup(env.stop)
        self.app = demo.build(*SIZE, static=True, page="dialogs")
        self.page = self.app.pm.current
        self.opened = []
        real = self.app.modal

        def spy(handle, draw, **kw):
            self.opened.append(draw is not None)
            return real(handle, draw, **kw)
        self.app.modal = spy

    def open(self, key, *batches):
        """Press ``key``'s dialog open, feed ``batches``; the logged line."""
        before = len(self.page.log.lines)
        self.app.post(self.page.run, self.app, key)
        Harness(self.app, size=SIZE).run([[]] + [list(b) for b in batches])
        self.assertEqual(len(self.page.log.lines), before + 1, key)
        return self.page.log.lines[-1]

    def test_every_dialog_opens_and_escape_closes_it(self):
        for key, _box, _api, _fn in dialogs.DIALOGS:
            if key == "job":            # not modal: see the job tests
                continue
            with self.subTest(dialog=key):
                self.opened.clear()
                role, text = self.open(key, ["ESCAPE"])
                self.assertTrue(self.opened, key)
                self.assertTrue(text.startswith(key + " "), text)
                self.assertIsNone(self.app.overlay)
                if key not in ("info", "success", "warning", "danger"):
                    self.assertEqual(role, "warn", text)      # None / False

    def test_answers_are_logged_and_a_masked_one_is_not(self):
        role, text = self.open("input", ["ENTER"])
        self.assertEqual(role, "ok")
        self.assertIn("svc-007", text)
        role, text = self.open("masked", ["s", "e", "c", "r", "e", "t"], ["ENTER"])
        self.assertIn("6", text)
        self.assertNotIn("secret", text)

    def test_the_path_field_holds_the_repo_folder_and_marks_it(self):
        field = self.page.folder
        self.assertIsInstance(field, PathField)
        self.assertEqual((field.mode, field.value), ("dir", dialogs.HERE))
        harness = Harness(self.app, size=SIZE)
        harness.frame()                     # the first draw asks the disk
        for _ in range(100):
            if field.ok is not None:
                break
            time.sleep(0.05)
            harness.run([[]])
        self.assertIs(field.ok, True)
        frame = harness.frame()
        self.assertEqual(frame.cell(field.x + field.w - 4, field.y)[0], "✓")
        self.assertEqual(frame.cell(field.x + field.w - 1, field.y)[0], "…")

    def test_choose_previews_and_cancel_restores_the_theme(self):
        start = self.app.theme_key
        self.open("choose", ["DOWN"], ["ESCAPE"])
        self.assertEqual(self.app.theme_key, start)
        role, text = self.open("choose", ["DOWN"], ["ENTER"])
        self.assertEqual(role, "ok")
        self.assertNotEqual(self.app.theme_key, start)
        self.assertIn(self.app.theme_key, text)

    def test_the_custom_modal_picks_a_role(self):
        with mock.patch.object(self.app, "toast") as toast:
            role, text = self.open("modal", ["RIGHT", "RIGHT"], ["ENTER"])
        self.assertIn("success", text)
        toast.assert_called_once_with("success", "success")
        self.assertEqual(self.page.state["role"], 2)

    def test_each_toast_button_raises_its_role(self):
        with mock.patch.object(self.app, "toast") as toast:
            for role in dialogs.TOASTS:
                self.page.buttons["toast." + role].on_activate(self.app)
        self.assertEqual([c.args[1] for c in toast.call_args_list], list(dialogs.TOASTS))

    def test_tooltips_are_found_under_the_pointer(self):
        root, app = self.page.root, self.app
        b = self.page.buttons["confirm"]
        app.mouse_capture(app, ("MOUSE_MOVE", b.x + 1, b.y))
        self.assertEqual(root.tooltip(root, app), "app.confirm(title, text)")
        found = {}
        for w in root.children():
            for ch in getattr(w, "children", lambda: [])():
                for sub in getattr(ch, "children", lambda: [])() or [ch]:
                    if getattr(sub, "tooltip", None) is not None:
                        found[type(sub.tooltip).__name__] = sub
        self.assertIn("list", found)
        lst = found["list"]
        app.mouse_capture(app, ("MOUSE_MOVE", lst.x, lst.y))
        self.assertEqual(len(root.tooltip(root, app)), 3)
        call = [w for w in found.values() if callable(w.tooltip)][0]
        app.mouse_capture(app, ("MOUSE_MOVE", call.x, call.y))
        first = root.tooltip(root, app)
        self.assertIn("1", first)
        self.assertNotEqual(first, root.tooltip(root, app))     # called again

    def test_the_pad_and_the_results_have_a_context_menu(self):
        pad, app = self.page.pad, self.app
        items = self.page.root.context_menu(app, pad.x + 2 - self.page.root.x,
                                            pad.y + 1 - self.page.root.y)
        self.assertEqual(len(items), 3)
        with mock.patch.object(app, "copy") as copy:
            items[1][1](app)
        copy.assert_called_once_with("2,1")
        self.opened.clear()
        Harness(app, size=SIZE).run([[("MOUSE_DOWN", pad.x + 2, pad.y + 1, 2)], ["ESCAPE"]])
        self.assertTrue(self.opened)                 # the menu is a popup_list
        log = self.page.log
        menu = log.context_menu(app, 1, 1)
        menu[0][1](app)
        self.assertEqual(log.lines, [])

    def test_the_form_returns_its_values_without_the_password(self):
        role, text = self.open("form", ["TAB"], ["TAB"], ["x", "y", "z", "q"], ["ENTER"])
        self.assertEqual(role, "ok")
        self.assertIn("backup-01", text)
        self.assertIn("/srv/", text)
        self.assertIn("4", text)
        self.assertNotIn("xyzq", text)

    def test_the_popup_menu_checks_and_opens_its_submenu(self):
        role, text = self.open("menu", ["s"], ["z"])
        self.assertEqual((role, self.page.state["order"]), ("ok", "size"))
        self.assertIn("Size", text)
        self.open("menu", ["h"])
        self.assertTrue(self.page.state["hidden"])

    def press(self, *batches):
        Harness(self.app, size=SIZE).run([[]] + [list(b) for b in batches])

    def start_job(self):
        clock = [100.0]
        self.app.clock = lambda: clock[0]
        self.page.buttons["job"].on_activate(self.app)

        def later(seconds):
            clock[0] += seconds
            return self.page.tick(self.app, clock[0])
        return later

    def shown(self):
        return Harness(self.app, size=SIZE).frame().text()

    def logged(self):
        return self.page.log.lines[-1][1]

    def test_the_job_moves_with_the_clock_and_finishes(self):
        later = self.start_job()
        self.assertIn("photos.zip", self.shown())
        self.assertFalse(later(0))                  # nothing moved
        self.assertTrue(later(6))                   # 48 of 96 MB
        text = self.shown()
        self.assertIn("report.pdf", text)
        self.assertIn(" 50%", text)
        later(7)
        self.assertIsNone(self.page.box)
        self.assertNotIn("job", self.page.state)
        self.assertEqual(self.app.widgets.count(self.page.root), 1)
        self.assertIn("finished", self.logged())

    def test_the_job_pauses_goes_to_the_background_and_cancels(self):
        later = self.start_job()
        self.press(["ENTER"])                       # Pause
        self.assertFalse(later(5))
        self.assertEqual(self.page.state["job"]["moved"], 0)
        self.press(["ENTER"])                       # Resume
        self.assertTrue(later(1))
        self.press(["TAB"], ["ENTER"])              # Background
        self.assertFalse(self.page.box.shown)
        self.assertIn("background", self.logged())
        self.assertTrue(later(1))                   # it goes on
        self.page.buttons["job"].on_activate(self.app)
        self.assertTrue(self.page.box.shown)
        self.press(["ESCAPE"])                      # Cancel
        self.assertIsNone(self.page.box)
        self.assertIn("cancelled", self.logged())
        self.assertFalse(later(5))

    def test_leaving_the_page_takes_the_box_down_and_coming_back_shows_it(self):
        app = self.app
        before = self.page.state["prev_capture"]   # under the page's own link
        draw_hook = app.before_draw
        later = self.start_job()
        later(1)
        nav.home(app)
        self.assertEqual(list(app._blockers), [])
        self.assertIs(app.mouse_capture, before)
        self.assertIs(app.before_draw, draw_hook)
        app.pm.goto(app.page("dialogs"))
        self.page = app.pm.current
        self.assertTrue(self.page.box.shown)
        self.page.box.press("cancel")
        self.assertEqual(list(app._blockers), [])

    def test_hover_and_the_capture_are_put_back_on_leaving(self):
        app = demo.build(*SIZE, static=True, page="home")
        self.assertFalse(app.hover)
        before = app.mouse_capture                  # the screensaver's link
        self.assertIs(before, app.saver.watch)
        app.pm.goto(app.page("dialogs"))
        self.assertTrue(app.hover)
        self.assertIsNot(app.mouse_capture, before)
        page = app.pm.current
        page.hover.on = False
        page.tick(app, 0)
        self.assertFalse(app.hover)
        nav.home(app)
        self.assertFalse(app.hover)
        self.assertIs(app.mouse_capture, before)

    def test_a_running_program_tells_the_terminal_when_the_page_opens(self):
        """``hover`` is read when the terminal is entered: the page opens
        later, so it must use ``set_hover`` or no motion report ever comes."""
        app = demo.build(*SIZE, static=True, page="home")
        told = []
        app.transport.set_hover = told.append
        app._in_run = True
        try:
            app.pm.goto(app.page("dialogs"))
            self.assertEqual(told, [True])
            page = app.pm.current
            page.hover.on = False
            page.tick(app, 0)
            self.assertEqual(told, [True, False])
            page.hover.on = True
            page.tick(app, 0)
            nav.home(app)
            self.assertEqual(told, [True, False, True, False])
        finally:
            app._in_run = False


if __name__ == "__main__":
    unittest.main()

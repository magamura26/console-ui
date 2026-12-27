"""
The system page: the editor and shell commands come from the environment,
the editor gets the scratch file and the page shows what came back, the
shell runs suspended, a program that cannot start is reported and not
raised, F5 / F6 work through the real loop and survive resizes, the key
and mouse tester sees events by name and lets them go on, copy and the F7 /
F8 macro, the @key strings in both languages, and every capture and macro
key is put back (``None``) when the page is left.

No program is started: ``subprocess.call`` is replaced.
"""
import json
import logging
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
from demo.features import system  # noqa: E402

SIZE = (100, 30)


class TestCommands(unittest.TestCase):
    def test_the_editor_comes_from_the_environment(self):
        self.assertEqual(system.editor_argv("f.txt", {"VISUAL": "vim", "EDITOR": "nano"}, "posix"),
                         ["vim", "f.txt"])
        self.assertEqual(system.editor_argv("f.txt", {"EDITOR": "nano"}, "posix"),
                         ["nano", "f.txt"])
        self.assertEqual(system.editor_argv("f.txt", {"EDITOR": "code --wait"}, "posix"),
                         ["code", "--wait", "f.txt"])
        self.assertEqual(system.editor_argv("f.txt", {"EDITOR": "   "}, "posix"),
                         ["vi", "f.txt"])

    def test_the_editor_defaults(self):
        self.assertEqual(system.editor_argv("f.txt", {}, "posix"), ["vi", "f.txt"])
        self.assertEqual(system.editor_argv("f.txt", {}, "nt"), ["notepad", "f.txt"])

    def test_a_windows_path_with_backslashes_and_spaces_survives(self):
        env = {"EDITOR": '"C:\\Program Files\\Vim\\vim.exe" -n'}
        self.assertEqual(system.editor_argv("f.txt", env, "nt"),
                         ["C:\\Program Files\\Vim\\vim.exe", "-n", "f.txt"])

    def test_the_shell(self):
        self.assertEqual(system.shell_argv({"SHELL": "/bin/zsh"}, "posix"), ["/bin/zsh"])
        self.assertEqual(system.shell_argv({}, "posix"), ["/bin/sh"])
        self.assertEqual(system.shell_argv({"COMSPEC": "C:\\Windows\\cmd.exe"}, "nt"),
                         ["C:\\Windows\\cmd.exe"])
        self.assertEqual(system.shell_argv({}, "nt"), ["cmd.exe"])


class SystemPageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(*SIZE, static=True, page="system")
        self.page = self.app.pm.current
        self.addCleanup(self._leave)

    def _leave(self):
        path = self.page.state.get("path")
        nav.home(self.app)
        if path:
            self.assertFalse(os.path.exists(path))          # the scratch file went

    def text(self):
        return Harness(self.app, size=SIZE).frame().text()

    def last(self):
        return self.page.log.lines[-1]

    def test_the_scratch_text_is_shown(self):
        self.assertIn("This is a scratch file", self.text())

    def test_f4_opens_the_shell_window_only_in_a_live_demo(self):
        with mock.patch.object(self.app, "shell_window", return_value=7) as window:
            self.app._dispatch("F4")
            window.assert_not_called()
            self.app.static = False
            self.app._dispatch("F4")
            window.assert_called_once_with(system.shell_argv(), title=system._t("shell.title"))
            self.assertIn("exit code 7", self.last()[1])

    def test_the_editor_gets_the_file_and_the_new_text_is_shown(self):
        calls = []

        def editor(argv, **kw):
            calls.append(argv)
            with open(argv[-1], "w", encoding="utf-8") as f:
                f.write("edited\n")
            return 0

        with mock.patch("subprocess.call", editor):
            self.page.edit(self.app)
        path = self.page.state["path"]
        self.assertEqual(calls, [system.editor_argv(path)])
        self.assertEqual(self.page.view.lines, ["edited"])
        self.assertIn("edited", self.text())
        role, line = self.last()
        self.assertEqual(role, "ok")
        self.assertIn("exit code 0", line)
        self.assertIn("changed", line)

    def test_an_editor_that_changes_nothing_says_so(self):
        with mock.patch("subprocess.call", lambda argv, **kw: 0):
            self.page.edit(self.app)
        self.assertIn("unchanged", self.last()[1])

    def test_a_failing_exit_code_is_a_warning(self):
        with mock.patch("subprocess.call", lambda argv, **kw: 3):
            self.page.edit(self.app)
        role, line = self.last()
        self.assertEqual(role, "warn")
        self.assertIn("exit code 3", line)

    def test_the_shell_runs_suspended(self):
        calls = []
        with mock.patch("subprocess.call", lambda argv, **kw: calls.append(argv) or 0), \
                mock.patch("builtins.print") as printed:
            self.page.shell(self.app)
        self.assertEqual(calls, [system.shell_argv()])
        printed.assert_called_once()
        self.assertIn("exit code 0", self.last()[1])

    def test_a_program_that_cannot_be_started_is_reported(self):
        def missing(argv, **kw):
            raise FileNotFoundError(2, "No such file", argv[0])

        with mock.patch("subprocess.call", missing), mock.patch("builtins.print"):
            self.page.edit(self.app)
            self.page.shell(self.app)
        self.assertEqual([role for role, _ in self.page.log.lines[-2:]], ["error", "error"])
        self.text()                                          # still paints

    def test_a_file_that_is_not_text_is_shown_anyway(self):
        def editor(argv, **kw):
            with open(argv[-1], "wb") as f:
                f.write(b"\xff\xfe\x1b]0;x\x07 bytes\n")
            return 0

        with mock.patch("subprocess.call", editor):
            self.page.edit(self.app)
        self.assertIn("bytes", self.text())

    def test_f5_f6_and_resizes_in_the_real_loop(self):
        with mock.patch("subprocess.call", lambda argv, **kw: 0), mock.patch("builtins.print"):
            frames = Harness(self.app, size=SIZE).run([
                ["F5"], [("RESIZE", 50, 12)], ["F6"], [("RESIZE", 1, 1)],
                [("RESIZE", 120, 34)], ["F6"], ["F5"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (120, 34))
        lines = [text for _role, text in self.page.log.lines]
        # F5 at 100x30, nothing while the size card is up, F6 and F5 at 120x34.
        self.assertEqual(sum("exit code 0" in s for s in lines), 3)

    def test_the_tester_sees_keys_and_mouse_and_lets_them_go_on(self):
        page, app = self.page, self.app
        before = app.focused()
        Harness(app, size=SIZE).run([["x", "TAB"], [("MOUSE_DOWN", 3, 20, 0)],
                                     [("MOUSE_UP", 3, 20, 0)]])
        self.assertEqual(page.state["keys"][-2:], ["x", "TAB"])
        self.assertIsNot(app.focused(), before)              # TAB went on
        self.assertEqual(page.state["mouse"][0], "MOUSE_UP")
        self.assertEqual(page.state["counts"], [2, 2])
        text = self.text()
        self.assertIn("TAB", text)
        self.assertIn("MOUSE_UP at 3,20", text)

    def test_copy(self):
        with mock.patch.object(self.app, "copy") as copy:
            self.page.copy(self.app)
        copy.assert_called_once_with(i18n.t("demo.system.copy.default"))

    def test_a_macro_is_recorded_with_f7_and_played(self):
        page, app = self.page, self.app
        text = page.text
        Harness(app, size=SIZE).run([[]])
        while app.focused() is not text:
            app.move_focus(1)
        text.value, text.caret = "", 0
        Harness(app, size=SIZE).run([["F7"], ["a", "b"], ["F7"]])
        self.assertEqual(app.macro, ["a", "b"])
        self.assertEqual(text.value, "ab")
        self.assertEqual(page.play(app), 2)
        Harness(app, size=SIZE).run([[]])
        self.assertEqual(text.value, "abab")
        Harness(app, size=SIZE).run([["F8"], []])
        self.assertEqual(text.value, "ababab")
        self.assertIn("2", page.macro.spans[0][0])

    def test_the_macro_buttons_leave_their_own_clicks_out(self):
        raw = [("MOUSE_UP", 4, 15, 0), "a", "TAB", ("MOUSE_DOWN", 4, 15, 0), "F8"]
        self.assertEqual(system._clean(raw), ["a", "TAB"])
        self.assertEqual(system._clean(["a", "ENTER"]), ["a"])

    def test_the_strings_come_from_both_tables(self):
        tables = system.load_tables()
        self.assertEqual(set(tables), {"en", "hu", "de", "es", "fr"})
        for code in ("hu", "de", "es", "fr"):
            self.assertEqual(set(tables["en"]), set(tables[code]))
        for key in tables["en"]:
            self.assertTrue(key.startswith("demo.system."), key)
        row = self.page.strings.rows[0]
        self.assertEqual(row[1], tables["en"][system.SAMPLE_KEYS[0]])
        self.assertEqual(row[2], tables["hu"][system.SAMPLE_KEYS[0]])
        self.assertIn(i18n.resolve("@" + system.SAMPLE_KEYS[0]), self.page.now.spans[0][0])
        self.page.strings.sel = 3
        self.page.tick(self.app, 0)
        self.assertIn(tables["en"][system.SAMPLE_KEYS[3]], self.page.now.spans[0][0])

    def test_the_log_is_a_log_panel_that_shows_what_the_library_logs(self):
        from console_ui.forms import LogPanel, PanelHandler
        page, app = self.page, self.app
        self.assertIsInstance(page.log, LogPanel)
        lib = logging.getLogger(system.LIBRARY_LOGGER)
        self.assertIsInstance(page.handler, PanelHandler)
        self.assertIn(page.handler, lib.handlers)
        self.assertIs(page.handler.panel, page.log)
        key = "demo.system.no_such_key_%d" % id(self)              # never warned before
        i18n.t(key)                                                # the library logs a warning
        Harness(app, size=SIZE).run([[]])                          # app.post runs on the loop
        role, line = self.last()
        self.assertEqual(role, "warn")
        self.assertEqual(line, "WARNING console_ui.i18n: i18n: missing key %s" % key)
        self.assertIn("missing key", self.text())
        with mock.patch.object(app, "copy"):
            page.copy(app)                                         # page actions keep their role
        self.assertEqual(self.last()[0], "ok")

    def test_the_handler_comes_off_when_the_page_is_left(self):
        page, app = self.page, self.app
        lib = logging.getLogger(system.LIBRARY_LOGGER)
        handler = page.handler
        app.pm.refresh()                                           # a remount: a new panel
        self.assertNotIn(handler, lib.handlers)
        self.assertIs(page.handler.panel, page.log)
        self.assertEqual(sum(h is page.handler for h in lib.handlers), 1)
        handler = page.handler
        nav.home(app)
        self.assertNotIn(handler, lib.handlers)
        self.assertIsNone(page.handler)

    def test_ask(self):
        with mock.patch.object(self.app, "confirm", return_value=True), \
                mock.patch.object(self.app, "toast") as toast:
            self.assertTrue(self.page.ask(self.app))
        toast.assert_called_once_with(i18n.t("demo.system.ask.yes"))


class LeavingTests(unittest.TestCase):
    def test_captures_and_macro_keys_are_none_after_leaving(self):
        i18n.reset()
        app = demo.build(*SIZE, static=True, page="home")
        before = app.mouse_capture                  # the screensaver's link
        self.assertIs(before, app.saver.watch)
        app.pm.goto(app.page("system"))
        page = app.pm.current
        self.assertIsNot(app.mouse_capture, before)
        self.assertIn(page._key, nav.of(app).captures())
        self.assertEqual((app.macro_record_key, app.macro_play_key), ("F7", "F8"))
        app.start_macro()
        nav.home(app)
        self.assertIs(app.mouse_capture, before)
        self.assertNotIn(page._key, nav.of(app).captures())
        self.assertEqual((app.macro_record_key, app.macro_play_key), (None, None))
        self.assertFalse(app.recording_macro)


if __name__ == "__main__":
    unittest.main()

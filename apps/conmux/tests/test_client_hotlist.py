"""F7.6 in the client against a fake server (runs on Windows too): the
folder hotlist and bookmarks stored in the config directory, and the user
menu whose command lines are typed into the companion shell, quoted, and
never run; a menu file that others can write is refused."""
import json
import os
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, script_modal, settle, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump

from conmux import client_hotlist as H  # noqa: E402
from conmux import usermenu as U  # noqa: E402

POSIX = os.name == "posix"


class Hotlist(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active

    def stored(self):
        return U.load_hotlist()

    def panel(self, keys):
        with script_modal(self.app, keys):
            self.app.fm.cmd("hotlist")
        settle(self.app, self.fake)

    def test_ins_adds_the_current_folder_and_enter_goes(self):
        self.panel(["INSERT", "ESCAPE"])
        self.assertEqual(self.stored()["entries"], [{"name": "data", "path": "/data"}])
        self.panel(["INSERT", "ESCAPE"])                      # not twice
        self.assertEqual(len(self.stored()["entries"]), 1)
        U.save_hotlist({"entries": [{"name": "inner", "path": "/data/sub"}], "bookmarks": {}})
        self.panel(["ENTER"])
        self.assertEqual(self.ctl.state(self.lst).path, b"/data/sub")

    def test_bookmarks_by_b_and_a_digit_and_by_the_keys(self):
        U.save_hotlist({"entries": [{"name": "inner", "path": "/data/sub"}], "bookmarks": {}})
        self.panel(["b", "7", "ESCAPE"])
        self.assertEqual(self.stored()["bookmarks"], {"7": "/data/sub"})
        self.panel(["7"])                                     # a digit goes to the bookmark
        self.assertEqual(self.ctl.state(self.lst).path, b"/data/sub")
        U.save_hotlist({"entries": [], "bookmarks": {"6": "/data/other"}})
        self.app._dispatch("CTRL_6")
        settle(self.app, self.fake)
        self.assertEqual(self.ctl.state(self.lst).path, b"/data/other")
        self.app._dispatch("CTRL_8")
        self.assertTrue(any("bookmark 8 is not set" in t for t in toasts(self.app)))

    def test_set_a_bookmark_from_the_menu(self):
        with mock.patch.object(self.app, "choose", lambda *a, **k: 6):
            self.app.fm.cmd("bookmark_set")
        self.assertEqual(self.stored()["bookmarks"], {"6": "/data"})

    def test_delete_and_edit(self):
        U.save_hotlist({"entries": [{"name": "a", "path": "/data/a"},
                                    {"name": "b", "path": "/data/b"}], "bookmarks": {"1": "/x"}})
        answers = iter(["new name", "/data/new"])
        with mock.patch.object(self.app, "input_box", lambda *a, **k: next(answers)):
            self.panel(["DOWN", "F4", "ESCAPE"])           # the bookmark is first: down to "a"
        self.assertEqual(self.stored()["entries"][0], {"name": "new name", "path": "/data/new"})
        self.panel(["DELETE", "ESCAPE"])                      # the bookmark under the cursor
        self.assertEqual(self.stored()["bookmarks"], {})
        self.panel(["DELETE", "ESCAPE"])
        self.assertEqual([e["name"] for e in self.stored()["entries"]], ["b"])

    def test_the_panel_draws_names_safely(self):
        U.save_hotlist({"entries": [{"name": "odd\nname\x1b", "path": "/da\x07ta"}],
                        "bookmarks": {}})
        drawn = []
        with script_modal(self.app, ["ESCAPE"], drawn):
            self.app.fm.cmd("hotlist")
        text = "\n".join(drawn[-1])
        self.assertIn("\\x0a", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)

    @unittest.skipUnless(POSIX, "permissions")
    def test_a_hotlist_others_can_write_is_refused_with_a_message(self):
        U.save_hotlist({"entries": [], "bookmarks": {}})
        os.chmod(U.hotlist_path(), 0o666)
        self.app.fm.cmd("hotlist")
        self.assertTrue(any("writable by others" in t for t in toasts(self.app)))

    def test_registry(self):
        reg = self.app.fm.registry
        t = reg.global_table()
        self.assertEqual((t.get("CTRL_D"), t.get("F2")), ("fm-hotlist", "fm-usermenu"))
        for n in "67890":
            self.assertEqual(t.get("CTRL_" + n), "fm-bookmark-" + n)


class UserMenu(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active
        self.sent = []
        self.app.send_input = lambda pane, ev: self.sent.append((pane, ev))
        os.makedirs(os.path.dirname(U.usermenu_path()), mode=0o700, exist_ok=True)

    def write(self, items, mode=0o600):
        p = U.usermenu_path()
        with open(p, "w") as f:
            json.dump({"version": 1, "items": items}, f)
        if POSIX:
            os.chmod(p, mode)

    def menu(self, keys):
        with script_modal(self.app, keys):
            self.app._dispatch("F2")
        settle(self.app, self.fake)

    def typed(self):
        return [ev[1] for _p, ev in self.sent if isinstance(ev, tuple) and ev[0] == "PASTE"]

    def test_a_hotkey_types_the_command_line_without_running_it(self):
        self.write([{"title": "Edit", "hotkey": "e", "command": "vim !.!"},
                    {"title": "Both", "hotkey": "b", "command": "diff !/ !#/"}])
        self.lst.set_cursor_name("file0003.txt")
        settle(self.app, self.fake)
        self.menu(["b"])
        self.assertEqual(self.typed(), ["diff /data /data/sub"])
        self.menu(["e"])
        self.assertEqual(self.typed()[-1], "vim file0003.txt")
        self.assertNotIn("ENTER", [ev for _p, ev in self.sent])           # never run
        self.assertTrue(any("not run" in t for t in toasts(self.app)))

    def test_enter_takes_the_selected_entry(self):
        self.write([{"title": "One", "command": "echo 1"}, {"title": "Two", "command": "echo 2"}])
        self.menu(["DOWN", "ENTER"])
        self.assertEqual(self.typed(), ["echo 2"])

    def test_the_selection_and_odd_names_are_quoted(self):
        self.write([{"title": "Pack", "hotkey": "p", "command": "tar cf x.tar !&"}])
        self.lst.mark_names(["file0001.txt", "it's here", "new\nline"], True, self.app)
        self.menu(["p"])
        text = self.typed()[0]
        self.assertTrue(text.isascii() and text.isprintable(), text)
        self.assertTrue(text.startswith("tar cf x.tar file0001.txt "), text)
        self.assertNotIn("\n", text)
        self.assertIn("printf", text)

    def test_a_file_others_can_write_is_refused_with_a_message(self):
        if not POSIX:
            self.skipTest("permissions")
        self.write([{"title": "x", "command": "id"}], mode=0o666)
        self.menu(["x"])
        self.assertEqual(self.typed(), [])
        self.assertTrue(any("writable by others" in t for t in toasts(self.app)))

    def test_no_file_and_a_bad_file(self):
        self.menu(["ESCAPE"])
        self.assertTrue(any("no user menu" in t for t in toasts(self.app)))
        with open(U.usermenu_path(), "w") as f:
            f.write("{nope")
        if POSIX:
            os.chmod(U.usermenu_path(), 0o600)
        self.menu(["ESCAPE"])
        self.assertTrue(any("not valid JSON" in t for t in toasts(self.app)))

    def test_an_entry_that_needs_a_file_says_so_when_there_is_none(self):
        self.write([{"title": "Edit", "hotkey": "e", "command": "vim !.!"}])
        self.menu(["e"])                                    # the cursor is on ".."
        self.assertEqual(self.typed(), [])
        self.assertTrue(any("file under the cursor" in t for t in toasts(self.app)))

    def test_read_only_types_nothing(self):
        app, fake = jobs_client(self, readonly=True)
        os.makedirs(os.path.dirname(U.usermenu_path()), mode=0o700, exist_ok=True)
        self.write([{"title": "x", "command": "id"}])
        sent = []
        app.send_input = lambda pane, ev: sent.append(ev)
        with script_modal(app, ["ENTER"]):
            app._dispatch("F2")
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()

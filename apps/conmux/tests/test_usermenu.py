"""F7.6: the user menu file (refused unless it is the user's own and not
writable by others), the placeholders and their quoting, the hotlist file
(runs on Windows too where the permission checks do not apply)."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

from conmux import fm_model as M
from conmux import usermenu as U

POSIX = os.name == "posix"


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cmx-um-")
        self.addCleanup(self.rm)

    def rm(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, data, mode=0o600):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        if POSIX:
            os.chmod(p, mode)
        return p


class Parse(Tmp):
    def test_a_good_file(self):
        p = self.write("usermenu.json", json.dumps({"version": 1, "items": [
            {"title": "Edit", "hotkey": "e", "command": "vim !.!"},
            {"title": "Diff", "command": "diff !/ !#/"}]}))
        items = U.load_usermenu(p)
        self.assertEqual([i["title"] for i in items], ["Edit", "Diff"])
        self.assertEqual(items[0]["hotkey"], "e")
        self.assertIsNone(items[1]["hotkey"])

    def test_no_file_is_an_empty_menu(self):
        self.assertEqual(U.load_usermenu(os.path.join(self.dir, "nope.json")), [])

    @unittest.skipUnless(POSIX, "permissions")
    def test_a_file_others_can_write_is_refused(self):
        for mode in (0o666, 0o664, 0o622, 0o606 | 0o020):
            p = self.write("usermenu.json", '{"version":1,"items":[]}', mode)
            with self.assertRaises(U.UserMenuError) as cm:
                U.load_usermenu(p)
            self.assertIn("writable by others", str(cm.exception))
        p = self.write("usermenu.json", '{"version":1,"items":[]}', 0o644)
        self.assertEqual(U.load_usermenu(p), [])

    @unittest.skipUnless(POSIX and hasattr(os, "geteuid") and os.geteuid() == 0,
                         "only root can make a file of another owner")
    def test_a_file_of_another_owner_is_refused(self):
        p = self.write("usermenu.json", '{"version":1,"items":[]}')
        os.chown(p, 1, 1)
        with self.assertRaises(U.UserMenuError) as cm:
            U.load_usermenu(p)
        self.assertIn("not owned by you", str(cm.exception))

    @unittest.skipUnless(POSIX, "permissions")
    def test_a_directory_others_can_write_is_refused(self):
        os.chmod(self.dir, 0o777)
        p = self.write("usermenu.json", '{"version":1,"items":[]}')
        with self.assertRaises(U.UserMenuError):
            U.load_usermenu(p)
        os.chmod(self.dir, 0o700)

    @unittest.skipUnless(POSIX, "fifo")
    def test_not_a_regular_file_and_too_big(self):
        fifo = os.path.join(self.dir, "usermenu.json")
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(U.UserMenuError):
            U.load_usermenu(fifo)
        os.unlink(fifo)
        p = self.write("usermenu.json", b" " * (U.MAX_FILE + 10))
        with self.assertRaises(U.UserMenuError):
            U.load_usermenu(p)

    def test_bad_entries(self):
        def bad(items):
            p = self.write("usermenu.json", json.dumps({"version": 1, "items": items}))
            with self.assertRaises(U.UserMenuError):
                U.load_usermenu(p)
        bad([{"title": "x"}])
        bad([{"title": "x", "command": "a\nb"}])
        bad([{"title": "x\x1b", "command": "a"}])
        bad([{"title": "", "command": "a"}])
        bad([{"title": "x", "command": "a", "hotkey": "ab"}])
        bad([{"title": "x", "command": "a", "hotkey": "e"}, {"title": "y", "command": "b",
                                                              "hotkey": "E"}])
        bad(["not an object"])
        p = self.write("usermenu.json", "{not json")
        with self.assertRaises(U.UserMenuError):
            U.load_usermenu(p)
        p = self.write("usermenu.json", json.dumps({"version": 2, "items": []}))
        with self.assertRaises(U.UserMenuError):
            U.load_usermenu(p)


class Expand(unittest.TestCase):
    def test_placeholders(self):
        text, why = U.expand("vim !.! && ls !/ !#/ !!done", "a b.txt", "/srv/x", "/tmp", [])
        self.assertIsNone(why)
        self.assertEqual(text, "vim 'a b.txt' && ls /srv/x /tmp !done")

    def test_selection_or_the_current_file(self):
        t, _w = U.expand("rm !&", "cur", "/d", "/o", ["a", "b c"])
        self.assertEqual(t, "rm a 'b c'")
        t, _w = U.expand("rm !&", "cur", "/d", "/o", [])
        self.assertEqual(t, "rm cur")
        t, why = U.expand("rm !&", None, "/d", "/o", [])
        self.assertIsNone(t)
        self.assertIn("selection", why)
        t, why = U.expand("vim !.!", None, "/d", "/o", [])
        self.assertIsNone(t)

    def test_file_names_are_data_never_part_of_the_command(self):
        nasty = ["$(reboot)", "a;b", "x`y`", "q'uote", "new\nline", "tab\tx", "back\\slash",
                 "café", "bad\udcffbyte", "--flag", "\x1b[31m", "glob*?[x]", "!.!", "!&"]
        for name in nasty:
            text, why = U.expand("echo !.! !&", name, "/d", "/o", [name])
            self.assertIsNone(why, name)
            self.assertTrue(text.isascii() and text.isprintable(), (name, text))
            # the shell would give back the name exactly: check with a real shell where there is one
            if os.name == "posix" and os.path.exists("/bin/sh"):
                out = subprocess.check_output(["/bin/sh", "-c", text.replace("echo", "printf '%s|' ", 1)])
                got = out.split(b"|")[:2]
                want = M.s2b(name)
                self.assertEqual(got[0], want, (name, text))
                self.assertEqual(got[1], want, (name, text))

    def test_a_name_that_fish_cannot_take_is_refused_for_fish(self):
        t, why = U.expand("echo !.!", "it's\nme", "/d", "/o", [], kind="fish")
        self.assertIsNone(t)
        self.assertIn("shell", why)
        t, why = U.expand("echo !.!", "plain.txt", "/d", "/o", [], kind="fish")
        self.assertEqual(t, "echo plain.txt")

    def test_other_bangs_stay(self):
        t, _w = U.expand("echo hi! a!b !x", "f", "/d", "/o", [])
        self.assertEqual(t, "echo hi! a!b !x")


class Hotlist(Tmp):
    def test_round_trip_and_mode(self):
        p = os.path.join(self.dir, "sub", "hotlist.json")
        hot = {"entries": [{"name": "work", "path": "/srv/work"},
                           {"name": "odd \udcff", "path": "/a/b\udcfe"}],
               "bookmarks": {"6": "/srv/work", "0": "/"}}
        U.save_hotlist(hot, p)
        if POSIX:
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(p)).st_mode), 0o700)
        self.assertEqual(U.load_hotlist(p), hot)
        self.assertEqual([n for n in os.listdir(os.path.dirname(p))], ["hotlist.json"])

    def test_missing_and_bad_files(self):
        self.assertEqual(U.load_hotlist(os.path.join(self.dir, "none.json")),
                         {"entries": [], "bookmarks": {}})
        p = self.write("hotlist.json", json.dumps({"entries": [
            {"name": "ok", "path": "/ok"}, {"name": "rel", "path": "relative"},
            {"name": 5, "path": "/x"}, "junk"], "bookmarks": {"6": "/six", "x": "/no", "7": "bad"}}))
        self.assertEqual(U.load_hotlist(p), {"entries": [{"name": "ok", "path": "/ok"}],
                                             "bookmarks": {"6": "/six"}})
        p = self.write("hotlist.json", "[1]")
        with self.assertRaises(U.UserMenuError):
            U.load_hotlist(p)

    @unittest.skipUnless(POSIX, "permissions")
    def test_a_hotlist_others_can_write_is_refused(self):
        p = self.write("hotlist.json", "{}", 0o666)
        with self.assertRaises(U.UserMenuError):
            U.load_hotlist(p)


if __name__ == "__main__":
    unittest.main()

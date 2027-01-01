"""``core/state.py``: ConNAV's JSON state files. What is stored comes back;
a file that cannot be trusted reads as the default; a save never writes
through something another program put in the way and never leaves half a
file."""
import json
import os
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import connav_support as support
from connav_support import WINDOWS, Pipe, Tree, own_home, remove_tree

from apps.connav.core import state  # noqa: E402


class State(Tree):
    def setUp(self):
        Tree.setUp(self)
        old = os.environ.get("CONUI_CONFIG")
        os.environ["CONUI_CONFIG"] = self.path("conui", "config.json")
        self.addCleanup(self._restore, old)
        state._swept.clear()
        self.home = self.path("conui", "connav")

    def _restore(self, old):
        if old is None:
            os.environ.pop("CONUI_CONFIG", None)
        else:
            os.environ["CONUI_CONFIG"] = old

    def temps(self):
        return [n for n in os.listdir(self.home) if n.endswith(".tmp")]

    def test_what_is_saved_comes_back(self):
        data = {"version": 1, "folders": ["C:\\x", "/tmp/\u00e9", "bad\udcff", "\U0001f600"],
                "n": 3, "on": True, "none": None, "deep": {"a": [1.5, {"b": []}]}}
        self.assertIsNone(state.save("history", data))
        self.assertEqual(state.load("history"), data)
        self.assertEqual(state.path("history"), os.path.join(self.home, "history.json"))
        self.assertEqual(sorted(os.listdir(self.home)), ["history.json"])
        self.assertIsNone(state.save("history", [1, 2]))
        self.assertEqual(state.load("history"), [1, 2])
        self.assertEqual(self.temps(), [])
        self.assertEqual(state.load("hotlist", "nothing yet"), "nothing yet")
        self.assertIsNone(state.load("hotlist"))
        self.assertIsNone(state.remove("history"))
        self.assertIsNone(state.remove("history"))
        self.assertEqual(os.listdir(self.home), [])

    def test_settings_are_one_block_of_the_config_file(self):
        self.assertEqual(state.settings(), {})
        self.folder("conui")
        self.file(os.path.join("conui", "config.json"),
                  data=b'{"theme": "x", "connav": {"viewer": "builtin", "own": 1}}')
        self.assertIsNone(state.change_settings({"viewer": "external", "own": None, "n": [1]}))
        self.assertEqual(state.settings(), {"viewer": "external", "n": [1]})
        with open(self.path("conui", "config.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["theme"], "x")

    def test_a_config_file_that_cannot_be_read_is_not_written_over(self):
        self.folder("conui")
        for data in (b"{ half", b"[]", b"\xff\xfe"):
            self.file(os.path.join("conui", "config.json"), data=data)
            self.assertIn("config.json", state.change_settings({"viewer": "external"}))
            with open(self.path("conui", "config.json"), "rb") as f:
                self.assertEqual(f.read(), data)

    def test_a_claim_is_found_when_its_holder_is_gone(self):
        one, two = state.claim(), state.claim()
        self.assertNotEqual(one.folder, two.folder)
        self.assertFalse(os.path.lexists(one.folder))
        # both are held, by somebody who works
        self.assertEqual(state.unclaimed(), [])
        one.end(True)                                   # and is forgotten
        two.end(False)
        found = state.unclaimed()
        self.assertEqual([c.folder for c in found], [two.folder])
        self.assertEqual(state.unclaimed(), [])         # this one holds it now
        found[0].end(True)
        self.assertEqual(state.unclaimed(), [])
        self.assertEqual([n for n in os.listdir(self.home) if n.endswith(".lock")], [])

    def test_a_claim_has_a_note(self):
        one = state.claim()
        self.assertIsNone(one.noted())
        self.assertIsNone(one.note({"copies": {"1": 2}}))
        one.end(False)
        found = state.unclaimed()
        self.assertEqual([c.noted() for c in found], [{"copies": {"1": 2}}])
        found[0].end(True)
        self.assertEqual([n for n in os.listdir(self.home) if n.startswith("open-")], [])

    def test_a_lock_that_is_a_link_is_not_opened(self):
        """Nor is the folder beside it anybody's."""
        self.folder("away")
        self.file(os.path.join("away", "lock"), data=b"keep")
        one = state.claim()
        one.end(False)
        lock = one.folder + ".lock"
        os.unlink(lock)
        os.mkdir(one.folder)
        try:
            os.symlink(self.path("away", "lock"), lock)
        except OSError:
            self.skipTest("no links here")
        opened, real = [], os.open
        with mock.patch.object(os, "open", lambda p, *a, **kw: opened.append(p) or real(p, *a, **kw)):
            self.assertEqual(state.unclaimed(), [])
        self.assertNotIn(lock, opened)
        self.assertTrue(os.path.isdir(one.folder))
        # a link that takes the place of the file between the look and the open
        os.unlink(lock)
        self.file(os.path.join("away", "plain"), data=b"")
        os.rename(self.path("away", "plain"), lock)

        def swapped(p, flags, *a, **kw):
            if p == lock:
                os.unlink(lock)
                os.symlink(self.path("away", "lock"), lock)
                self.assertEqual(flags & getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_NOFOLLOW", 0))
            return real(p, flags, *a, **kw)
        with mock.patch.object(os, "open", swapped):
            self.assertEqual(state.unclaimed(), [])
        with open(self.path("away", "lock"), "rb") as f:
            self.assertEqual(f.read(), b"keep")

    def test_a_claim_of_a_program_that_died(self):
        code = ("import sys, os\n"
                "sys.path[:0] = %r\n"
                "from apps.connav.core import state\n"
                "print(state.claim().folder, flush=True)\n"
                "sys.stdin.read()\n"
                "os._exit(1)\n" % [p for p in sys.path if p])
        proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, universal_newlines=True)
        try:
            folder = proc.stdout.readline().strip()
            self.assertTrue(folder.startswith(self.home))
            self.assertEqual(state.unclaimed(), [])
        finally:
            proc.stdin.close()
            proc.wait(support.LIMIT)
            proc.stdout.close()
        found = state.unclaimed()
        self.assertEqual([c.folder for c in found], [folder])
        found[0].end(True)

    @unittest.skipIf(WINDOWS, "POSIX modes")
    def test_the_folder_and_the_files_are_private(self):
        self.assertIsNone(state.save("history", {}))
        self.assertEqual(stat.S_IMODE(os.stat(self.home).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(state.path("history")).st_mode), 0o600)

    def test_names(self):
        for bad in ("", "..", "a/b", "a\\b", "A", "a.json", ".a", "x" * 65, "a b", None, 5,
                    "con:", "a\n"):
            self.assertIsInstance(state.save(bad, {}), str, bad)
            self.assertEqual(state.load(bad, "dflt"), "dflt")
            self.assertRaises(state.StateError, state.path, bad)
        for good in ("a", "history", "temp-panel_2", "0", "x" * 64):
            self.assertIsNone(state.save(good, {}), good)
        self.assertEqual(len(os.listdir(self.home)), 5)

    def test_a_file_that_cannot_be_used_reads_as_the_default(self):
        p = state.path("history")
        for raw in (b"", b"{", b"\xff\xfe", b"[1, 2", b"nonsense"):
            with open(p, "wb") as f:
                f.write(raw)
            self.assertEqual(state.load("history", "dflt"), "dflt", raw)
        with open(p, "wb") as f:
            f.write(b"[" + b"1," * (state.MAX_BYTES // 2) + b"1]")
        self.assertGreater(os.path.getsize(p), state.MAX_BYTES)
        self.assertEqual(state.load("history", "dflt"), "dflt")
        os.remove(p)
        os.mkdir(p)
        self.assertEqual(state.load("history", "dflt"), "dflt")
        self.assertIsInstance(state.save("history", {}), str)       # a folder is in the way
        self.assertEqual(self.temps(), [])
        self.assertIsInstance(state.remove("history"), str)
        os.rmdir(p)
        self.assertIsNone(state.save("history", {"ok": 1}))

    def test_what_load_would_not_read_is_not_saved(self):
        self.assertIsNone(state.save("history", {"old": 1}))
        # a string of k characters makes k + 3 bytes: two quotes, a newline
        fits = "x" * (state.MAX_BYTES - 3)
        why = state.save("history", fits + "y")
        self.assertIsInstance(why, str)
        self.assertIn(str(state.MAX_BYTES), why)
        self.assertIn("history.json", why)
        self.assertEqual(state.load("history"), {"old": 1})
        self.assertEqual(self.temps(), [])
        self.assertIsNone(state.save("history", fits))
        self.assertEqual(os.path.getsize(state.path("history")), state.MAX_BYTES)
        self.assertEqual(state.load("history"), fits)

    def test_a_write_that_stops_leaves_the_old_file(self):
        """Full, or the power goes: the name moves only when all bytes are on
        the disk."""
        self.assertIsNone(state.save("history", {"n": 1}))
        write, done = os.write, []

        def full(fd, data):
            if done:
                raise OSError(28, "no space left")
            done.append(write(fd, bytes(data[:5])))
            return done[0]
        for name, stands_in in (("write", full), ("fsync", mock.Mock(side_effect=OSError(5, "i/o")))):
            with self.subTest(name), mock.patch.object(state.os, name, stands_in):
                self.assertIsNotNone(state.save("history", {"n": 2}))
            self.assertEqual((state.load("history"), self.temps()), ({"n": 1}, []))
        order = []
        with mock.patch.object(state.os, "fsync", lambda fd: order.append("fsync")), \
                mock.patch.object(state, "_replace",
                                  lambda tmp, p: (order.append("name"), os.replace(tmp, p))):
            self.assertIsNone(state.save("history", {"n": 2}))
        self.assertEqual(order, ["fsync", "name"])

    def test_what_cannot_be_json_is_not_saved(self):
        self.assertIsNone(state.save("history", {"old": 1}))
        self.assertIsInstance(state.save("history", {"x": object()}), str)
        self.assertIsInstance(state.save("history", {"x": {1, 2}}), str)
        self.assertEqual(state.load("history"), {"old": 1})
        self.assertEqual(self.temps(), [])

    def test_a_link_at_the_file_is_not_read_and_not_written_through(self):
        victim = self.file("victim.json", data=b'{"secret": 1}')
        os.makedirs(self.home)
        if not WINDOWS:
            os.chmod(self.home, 0o700)
        if not self.link(victim, os.path.join("conui", "connav", "history.json")):
            self.skipTest("no right to make a symbolic link")
        self.assertEqual(state.load("history", "dflt"), "dflt")
        self.assertIsNone(state.save("history", {"mine": 1}))       # the link is replaced
        with open(victim, "rb") as f:
            self.assertEqual(f.read(), b'{"secret": 1}')
        self.assertFalse(os.path.islink(state.path("history")))
        self.assertEqual(state.load("history"), {"mine": 1})

    def test_a_link_at_the_temporary_name_is_not_written_through(self):
        """The name is random. Should somebody guess it all the same."""
        victim = self.file("victim", data=b"keep me")
        self.assertIsNone(state.save("history", {"old": 1}))
        real = state.secrets.token_hex
        state.secrets.token_hex = lambda n: "0123456789abcdef"
        self.addCleanup(setattr, state.secrets, "token_hex", real)
        tmp = "history.json.0123456789abcdef.tmp"
        for target in (victim, self.path("nothing-here")):
            if not self.link(target, os.path.join("conui", "connav", tmp)):
                self.skipTest("no right to make a symbolic link")
            self.assertIsInstance(state.save("history", {"new": 2}), str)
            with open(victim, "rb") as f:
                self.assertEqual(f.read(), b"keep me")
            self.assertEqual(state.load("history"), {"old": 1})
            if WINDOWS and os.path.exists(self.path("nothing-here")):
                # Windows creates through a link to nothing; state.py sees it
                # and gives up. What it made holds nothing of ours.
                self.assertEqual(os.path.getsize(self.path("nothing-here")), 0)
                os.remove(self.path("nothing-here"))
            else:
                self.assertFalse(os.path.exists(self.path("nothing-here")))
            self.assertTrue(os.path.islink(os.path.join(self.home, tmp)), "the link is not ours")
            os.remove(os.path.join(self.home, tmp))
        # a plain file or a folder at that name: not ours either
        with open(os.path.join(self.home, tmp), "wb") as f:
            f.write(b"somebody's")
        self.assertIsInstance(state.save("history", {"new": 2}), str)
        with open(os.path.join(self.home, tmp), "rb") as f:
            self.assertEqual(f.read(), b"somebody's")
        self.assertEqual(state.load("history"), {"old": 1})

    def test_a_folder_that_is_a_link_is_refused(self):
        elsewhere = self.folder("elsewhere")
        os.makedirs(self.path("conui"))
        if not self.link(elsewhere, os.path.join("conui", "connav"), True):
            self.skipTest("no right to make a symbolic link")
        self.assertRaises(state.StateError, state.state_dir)
        self.assertIn("link", state.save("history", {}))
        self.assertEqual(state.load("history", "dflt"), "dflt")
        self.assertEqual(os.listdir(elsewhere), [])

    @unittest.skipIf(WINDOWS, "POSIX modes")
    def test_a_folder_others_can_write_to_is_refused(self):
        os.makedirs(self.home)
        os.chmod(self.home, 0o777)
        self.assertRaises(state.StateError, state.state_dir)
        self.assertIsInstance(state.save("history", {}), str)
        os.chmod(self.home, 0o755)
        self.assertIsNone(state.save("history", {}))

    def test_a_file_in_the_way_of_the_folder(self):
        os.makedirs(self.path("conui"))
        self.file(os.path.join("conui", "connav"), 1)
        self.assertIsInstance(state.save("history", {}), str)
        self.assertEqual(state.load("history", 7), 7)

    def test_what_died_runs_left_is_swept_once(self):
        self.assertIsNone(state.save("history", {}))
        old = os.path.join(self.home, "history.json.00000000000000aa.tmp")
        young = os.path.join(self.home, "history.json.00000000000000bb.tmp")
        other = os.path.join(self.home, "notes.tmp")
        folder = os.path.join(self.home, "hotlist.json.00000000000000cc.tmp")
        shell = os.path.join(self.home, "shell-%032x.sh" % 7)
        # what a write of the secret store left that died (the engine's part
        # file, in its two forms), and what only looks like it
        parts = [os.path.join(self.home, name) for name in (
            "secrets.json.connav-part", "secrets.json~00000000000000dd.connav-part")]
        fresh = os.path.join(self.home, "secrets.json~00000000000000ee.connav-part")
        others = [os.path.join(self.home, name) for name in (
            "history.json.connav-part", "secrets.json~dd.connav-part", "secrets.json")]
        for p in [old, young, other, shell, fresh] + parts + others:
            with open(p, "wb") as f:
                f.write(b"x")
        os.mkdir(folder)
        long_ago = time.time() - 2 * state._STALE
        os.utime(old, (long_ago, long_ago))
        os.utime(shell, (long_ago, long_ago))
        for p in parts + others:
            os.utime(p, (long_ago, long_ago))
        os.utime(other, (long_ago, long_ago))
        os.utime(folder, (long_ago, long_ago))
        state._swept.clear()
        self.assertIsNone(state.save("history", {"a": 1}))
        self.assertEqual(sorted(os.listdir(self.home)),
                         sorted(["history.json", os.path.basename(young), "notes.tmp",
                                 os.path.basename(folder), os.path.basename(fresh)]
                                + [os.path.basename(p) for p in others]))

    def test_the_start_file_of_a_shell(self):
        first, second = state.shell_file("one\n"), state.shell_file("two\n")
        self.assertNotEqual(first, second)
        self.assertEqual(os.path.dirname(first), self.home)
        with open(first, "rb") as f:
            self.assertEqual(f.read(), b"one\n")
        if os.name != "nt":
            self.assertEqual(os.stat(first).st_mode & 0o777, 0o600)
        state.drop(first)
        state.drop(first)
        self.assertEqual(os.listdir(self.home), [os.path.basename(second)])
        kept = os.path.join(self.home, "history.json")
        self.assertIsNone(state.save("history", {}))
        state.drop(kept)                        # no file of a shell
        self.assertTrue(os.path.exists(kept))

    def test_many_saves_at_once_leave_one_whole_file(self):
        errors, seen = [], []

        def writer(k):
            for i in range(40):
                err = state.save("history", {"writer": k, "i": i, "pad": "x" * 2000})
                if err is not None:
                    errors.append(err)

        def reader():
            for _ in range(200):
                got = state.load("history", "none")
                if got != "none":
                    seen.append(got)
                    if set(got) != {"writer", "i", "pad"} or len(got["pad"]) != 2000:
                        errors.append("half a file: %r" % (got,))
        threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
        threads.append(threading.Thread(target=reader))
        for t in threads:
            t.start()
        for t in threads:
            t.join(support.LIMIT)
        # on Windows a save may find the file open in the reader for longer
        # than it waits; it then says so and the old file stays whole
        self.assertTrue(all("history.json" in e for e in errors), errors[:3])
        if not WINDOWS:
            self.assertEqual(errors, [])
        self.assertTrue(seen)
        self.assertEqual(self.temps(), [])
        self.assertEqual(set(state.load("history")), {"writer", "i", "pad"})

    @unittest.skipUnless(WINDOWS, "an open file cannot be replaced on Windows only")
    def test_a_file_somebody_holds_open(self):
        # the clock of state.py is the test's: no real time is waited for,
        # and the file is let go at a nap the test picks
        clock = Clock()
        self.addCleanup(setattr, state, "time", state.time)
        state.time = clock
        self.assertIsNone(state.save("history", {"old": 1}))
        held = open(state.path("history"), "rb")
        try:
            clock.at_nap = {3: held.close}
            self.assertIsNone(state.save("history", {"new": 2}))    # waited for it
            self.assertEqual(clock.naps, 3)
            self.assertEqual(state.load("history"), {"new": 2})
            # never let go: it gives up when its patience is over, not before
            held = open(state.path("history"), "rb")
            clock.naps, clock.at_nap = 0, {}
            began = clock.now
            why = state.save("history", {"newer": 3})
            self.assertIsInstance(why, str)
            self.assertIn("history.json", why)
            self.assertGreaterEqual(clock.now - began, state._PATIENCE)
            self.assertLess(clock.now - began, state._PATIENCE + 0.1)
            self.assertGreater(clock.naps, 10)
        finally:
            held.close()
        self.assertEqual(state.load("history"), {"new": 2})
        self.assertEqual(self.temps(), [])


class Clock(object):
    """``time`` for ``state.py``: a nap takes no time and moves the clock."""

    def __init__(self):
        self.now = 1000.0
        self.naps = 0
        self.at_nap = {}

    def monotonic(self):
        return self.now

    def time(self):
        return time.time()

    def sleep(self, seconds):
        self.naps += 1
        self.now += seconds
        act = self.at_nap.get(self.naps)
        if act is not None:
            act()


class TheTreeOfATest(Tree):
    """What a test leaves is removed without going through a link."""

    def test_what_a_link_leads_to_stays_as_it_is(self):
        self.folder("far")
        self.folder("top")
        self.folder(os.path.join("top", "in"))
        kept = self.file(os.path.join("far", "kept"), 3)
        os.chmod(kept, 0o444)
        os.chmod(self.file(os.path.join("top", "in", "fixed"), 1), 0o444)
        if not self.link(self.path("far"), os.path.join("top", "in", "way"), True):
            self.skipTest("no symbolic links here")
        self.link(kept, os.path.join("top", "file"))
        self.link(self.path("none"), os.path.join("top", "broken"))
        pipe = None
        if WINDOWS:
            own_home(self, self.folder("home"))
            subprocess.run(["cmd", "/c", "mklink", "/J", self.path("top", "joint"), self.path("far")],
                           stdout=subprocess.DEVNULL, check=True, timeout=30)
            pipe = Pipe()
            self.addCleanup(pipe.close)
            self.link(pipe.name, os.path.join("top", "in", "pipe"), True)
            pipe.make()
        else:
            os.chmod(self.path("top", "in"), 0o500)
        was = os.stat(kept).st_mode, os.stat(self.path("far")).st_mode
        remove_tree(self.path("top"))
        self.assertFalse(os.path.lexists(self.path("top")))
        self.assertEqual((os.stat(kept).st_mode, os.stat(self.path("far")).st_mode), was)
        self.assertEqual(os.path.getsize(kept), 3)
        if pipe is not None:
            self.assertFalse(pipe.opened())

    def test_the_links_go_first(self):
        self.folder("top")
        self.file(os.path.join("top", "a"), 1)
        if not self.link(self.path("none"), os.path.join("top", "z")):
            self.skipTest("no symbolic links here")
        gone, real = [], os.unlink
        with mock.patch.object(os, "unlink", lambda path: gone.append(os.path.basename(path)) or real(path)):
            remove_tree(self.path("top"))
        self.assertEqual(gone, ["z", "a"])


if __name__ == "__main__":
    sys.exit(unittest.main())

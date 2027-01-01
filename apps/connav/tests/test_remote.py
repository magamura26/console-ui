"""Tests of the SFTP sessions through the binding and ``core/remote.py``.

No test starts ssh, and none names a server. What stands in for ssh is
``sftp_stand_in.py``, started with this interpreter: a program that speaks
SFTP on its input and output over a folder of the test. (The protocol, and
what a server may not do, is tested in the engine: ``rust/connav-core/tests/
sftp.rs``.)"""
import gc
import os
import shlex
import struct
import sys
import time
import unittest
from unittest import mock

import connav_support as support
from connav_support import Tree, core, idle, names, settle

import sftp_stand_in  # noqa: E402

from apps.connav import text  # noqa: E402
from apps.connav.core import engine, jobs, programs, remote  # noqa: E402

STAND_IN = os.path.abspath(sftp_stand_in.__file__)
SCP_STAND_IN = os.path.join(os.path.dirname(STAND_IN), "scp_stand_in.py")


def gone(hold):
    """Wait until no stand-in holds the file; False when one stays."""
    end = time.monotonic() + support.LIMIT
    while sftp_stand_in.held(hold):
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


class Sites(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.remote = remote.Remote(self.engine)
        self.jobs = jobs.Jobs(self.engine)
        self.folder("served")
        self.folder("side")
        self.hold = self.path("hold")
        self.addCleanup(self._close)

    def _close(self):
        for site in self.remote.sites():
            self.remote.close(site)
        self.assertTrue(gone(self.hold), "a stand-in stays")
        self.assertTrue(idle(), "an engine thread stays")

    def open(self, site="box", *switches, **kw):
        args = ["-I", STAND_IN, self.path("served"), self.hold] + list(switches)
        return self.remote.connect_with(site, sys.executable, args, **kw)

    def raises(self, code, call, *args, **kw):
        with self.assertRaises(core.EngineError) as e:
            call(*args, **kw)
        self.assertEqual(e.exception.code, code, e.exception)
        return e.exception

    def test_a_session_is_a_folder(self):
        self.file(os.path.join("served", "a.txt"), data=b"from the server")
        self.folder(os.path.join("served", "sub"))
        self.assertIsNone(self.remote.state("box"))
        self.assertIsNone(self.remote.location("box"))
        opened = self.open()
        self.assertEqual(opened, (3, [], "sftp:box/", "sftp:box/"))
        self.assertTrue(sftp_stand_in.held(self.hold))
        state = self.remote.state("box")
        self.assertEqual((state.state, state.connected, state.version, state.home, state.start, state.code),
                         ("connected", True, 3, "sftp:box/", "sftp:box/", None))
        self.assertGreater(state.pid, 0)
        self.assertEqual((self.remote.sites(), self.remote.location("box")), (["box"], "sftp:box/"))
        self.assertEqual(self.engine.away_reason("sftp:box/a.txt"), "server")
        # as any folder
        src = engine.ListingSource(opened.start, engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        settle(src)
        self.assertIsNone(src.error)
        self.assertEqual(sorted(n for n in names(src) if n != ".."), ["a.txt", "sub"])
        reader = self.engine.reader(core.loc_join(opened.start, "a.txt"))
        self.assertEqual(reader.read(0, 100), b"from the server")
        reader.close()
        # a copy to the server: over a part file, then the name
        self.file(os.path.join("side", "new.bin"), data=b"n" * 70000)
        job = self.jobs.wait(self.jobs.submit("copy", [self.loc("side", "new.bin")], "sftp:box/sub"), support.LIMIT)
        self.assertEqual((job.state, job.question, job.errors), ("done", None, 0), job)
        with open(self.path("served", "sub", "new.bin"), "rb") as f:
            self.assertEqual(f.read(), b"n" * 70000)
        self.assertEqual(os.listdir(self.path("served", "sub")), ["new.bin"])
        self.assertRegex(self.remote.state("box").messages, r"open new\.bin~[0-9a-f]{16}\.connav-part")
        # a second session of the site, and the end of the first
        self.raises("exists", self.open)
        self.assertTrue(self.remote.close("box"))
        self.assertFalse(self.remote.close("box"))
        self.assertTrue(gone(self.hold))
        self.assertEqual((self.remote.state("box"), self.remote.sites()), (None, []))
        e = self.raises("not-connected", self.engine.stat, "sftp:box/a.txt")
        self.assertTrue(text.has("error." + e.code))
        self.assertTrue(text.has("error.protocol"))

    def test_a_program_that_does_not_open_a_session(self):
        e = self.raises("not-connected", self.open, "box", "refuse")
        self.assertIn("Permission denied (publickey).", e.detail)
        # (what the program said is in the detail when it said it in time:
        # the engine's own tests look at that)
        self.raises("timed-out", self.open, "box", "silent", timeout=0.5)
        self.assertTrue(gone(self.hold))
        self.assertEqual(self.remote.sites(), [])
        for bad in (0, -1, float("inf"), float("nan")):
            self.raises("invalid-argument", self.open, timeout=bad)
        self.raises("invalid-name", self.open, "a/b")
        self.raises("invalid-argument", self.remote.connect_with, "box", "python", [])
        self.assertFalse(os.path.exists(self.hold) and sftp_stand_in.held(self.hold))

    @unittest.skipIf(support.WINDOWS, "the stand-in is a script here: Windows starts none as ssh")
    def test_connect_starts_the_ssh_of_the_path(self):
        """``connect`` starts what ``programs.find`` finds for ``ssh``, with
        the arguments of the entry. The ``PATH`` of the test is one folder of
        the test, so nothing else can be found: its ``ssh`` is a script that
        writes down its arguments and becomes the stand-in."""
        said = self.path("said")
        words = [sys.executable, "-I", STAND_IN, self.path("served"), self.hold]
        script = "#!/bin/sh\nprintf '%s\\n' \"$@\" > {}\nexec {}\n".format(
            shlex.quote(said), " ".join(map(shlex.quote, words)))
        self.folder("bin")
        self.file(os.path.join("bin", "ssh"), data=script.encode())
        os.chmod(self.path("bin", "ssh"), 0o755)
        entry = remote.Site("HOST", user="me", port=2222)
        with mock.patch.dict(os.environ, PATH=self.path("bin")):
            self.assertEqual(programs.find(self.engine, "ssh"), self.path("bin", "ssh"))
            opened = self.remote.connect("box", entry)
        self.assertEqual(opened, (3, [], "sftp:box/", "sftp:box/"))
        self.assertTrue(sftp_stand_in.held(self.hold))
        with open(said) as f:
            self.assertEqual(f.read().split("\n"), self.remote.args(entry) + [""])
        self.assertEqual(self.remote.args(entry),
                         ["-o", "BatchMode=yes", "-l", "me", "-p", "2222", "-s", "HOST", "sftp"])
        self.assertTrue(self.remote.state("box").connected)
        # and without one in the path nothing is started
        self.assertTrue(self.remote.close("box"))
        self.folder("empty")
        with mock.patch.dict(os.environ, PATH=self.path("empty")):
            self.assertRaises(programs.NoProgram, self.remote.connect, "box", entry)
        self.assertEqual(self.remote.sites(), [])

    def test_the_arguments_of_a_site_over_a_shell(self):
        """They differ from those of SFTP in the end alone, and that is fixed."""
        entry = remote.Site("HOST", user="me", port=2222, kind="scp")
        for ask in (False, True):
            other = self.remote.args(entry._replace(kind="sftp"), ask)
            self.assertEqual(other[-3:], ["-s", "HOST", "sftp"])
            self.assertEqual(self.remote.args(entry, ask), other[:-3] + ["HOST", "sh"])
        self.raises("invalid-argument", self.remote.args, entry._replace(host="-x"))
        self.raises("invalid-argument", self.remote.args, entry._replace(kind="gopher"))

    def test_a_site_of_ftp_has_no_arguments(self):
        entry = remote.Site("HOST", user="me", port=2121, kind="ftp")
        self.assertEqual(self.remote.args(entry), [])
        self.assertEqual(self.remote.items(entry), ("ftp-password:me@host:2121", None))
        for wrong in (dict(host="-x"), dict(user=None), dict(user="a\nb"), dict(tls="ssl3")):
            self.raises("invalid-argument", self.remote.args, entry._replace(**wrong))
        self.raises("unsupported", self.remote.args, entry._replace(tls="implicit"))

    @unittest.skipIf(support.WINDOWS, "there is no /bin/sh")
    def test_a_site_over_a_shell(self):
        self.file(os.path.join("served", "a.txt"), data=b"from the server")
        self.folder("bin")
        args = ["-I", SCP_STAND_IN, self.path("served"), self.hold, self.path("bin")]
        opened = self.remote.connect_with("box", sys.executable, args,
                                          entry=remote.Site("HOST", kind="scp"))
        self.assertEqual((opened.version, opened.start), (0, "scp:box" + self.path("served")))
        self.assertEqual(dict(opened.extensions)["parts"], "yes")
        self.assertEqual(self.engine.away_reason(opened.start), "server")
        at = core.loc_join(opened.start, "a.txt")
        reader = self.engine.reader(at)
        self.assertEqual(reader.read(5, 100), b"the server")
        reader.close()
        self.file(os.path.join("side", "new.bin"), data=b"n" * 70000)
        for sources, to in (([self.loc("side", "new.bin")], opened.start), ([at], self.loc("side"))):
            job = self.jobs.wait(self.jobs.submit("copy", sources, to), support.LIMIT)
            self.assertEqual((job.state, job.question, job.errors), ("done", None, 0), job)
        for name, data in ((("served", "new.bin"), b"n" * 70000), (("side", "a.txt"), b"from the server")):
            with open(self.path(*name), "rb") as f:
                self.assertEqual(f.read(), data)
        self.assertTrue(sftp_stand_in.held(self.hold))
        self.assertTrue(self.remote.close("box"))
        self.assertTrue(gone(self.hold))

    def test_the_sessions_end_with_their_engine(self):
        own = core.Engine()
        opened = core.sftp_open(own, "box", sys.executable, ["-I", STAND_IN, self.path("served"), self.hold])
        self.assertEqual(opened[0], 3)
        self.assertTrue(sftp_stand_in.held(self.hold))
        # the engine of the process does not have the site
        self.assertEqual(self.remote.sites(), [])
        del own
        gc.collect()
        self.assertTrue(gone(self.hold), "the program outlives its engine")


def program_file(library):
    """The bytes of a program file of Windows that needs ``library`` and holds
    nothing that could run: the headers, one section, and in it the table of the
    libraries."""
    head, start, at = 0x80, 0x3000, 0x400
    out = bytearray(at)
    out[:2] = b"MZ"
    struct.pack_into("<I", out, 0x3c, head)
    struct.pack_into("<4sHHIIIHHH", out, head, b"PE\0\0", 0, 1, 0, 0, 0, 240, 0, 0x20b)
    struct.pack_into("<I", out, head + 24 + 112 + 8, start)
    struct.pack_into("<IIII", out, head + 24 + 240 + 8, 0x1000, start, 0x1000, at)
    return bytes(out) + struct.pack("<IIIII", 0, 0, 0, start + 40, 0) + bytes(20) + library + b"\0"


class Builds(Tree):
    """Which ssh is started, when the one that was found is a build that reads
    its arguments by its own rules. Nothing is started here."""

    FOUND, OWN = "C:\\found\\ssh.exe", "C:\\system\\ssh.exe"

    def setUp(self):
        Tree.setUp(self)
        self.remote = remote.Remote(self.engine)
        self.builds = {self.FOUND: "msys", self.OWN: None}
        self.own, self.number, self.opened = self.OWN, (9, 5), []
        for patch in (mock.patch.object(programs, "find", lambda *_a: self.FOUND),
                      mock.patch.object(programs, "system_ssh", lambda _e: self.own),
                      mock.patch.object(core, "ssh_build", lambda _e, path: self.builds[path]),
                      mock.patch.object(self.remote, "helper", lambda: None),
                      mock.patch.object(self.remote, "version", lambda _p: ("said", self.number)),
                      mock.patch.object(self.remote, "connect_with",
                                        lambda site, program, args, **kw: self.opened.append(program))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_one_of_windows_takes_its_place(self):
        entry = remote.Site("HOST", identity=os.path.abspath("it's"))
        for build in ("msys", "cygwin", "other"):
            self.builds[self.FOUND] = build
            self.assertEqual(self.remote.terminal(entry, "/srv", "ls").argv[0], self.OWN)
            self.assertEqual(self.remote.terminal(entry, "/srv").argv[0], self.OWN)
            self.remote.connect("box", entry)
        self.builds[self.FOUND] = None
        self.assertEqual(self.remote.terminal(entry, "/srv", "ls").argv[0], self.FOUND)
        self.remote.connect("box", entry)
        self.assertEqual(self.opened, [self.OWN] * 3 + [self.FOUND])

    def test_the_login_for_the_names_of_owners(self):
        got = []
        with mock.patch.object(self.remote, "connect_with",
                               lambda *_a, **kw: got.append(kw["names"])):
            entry = remote.Site("HOST", user="me", port=22)
            self.remote.connect("box", entry)
            self.remote.connect("box", entry._replace(names=True))
            # a shell has them already
            self.remote.connect("box", entry._replace(names=True, kind="scp"))
            # no ssh a command is given to: the files of the server are what is left
            self.own = None
            self.remote.connect("box", entry._replace(names=True))
        self.assertEqual(got, [None, (self.OWN, [
            "-o", "BatchMode=yes", "-l", "me", "-p", "22", "HOST", "sh"], None), None, None])

    def test_without_it_no_command_runs_and_a_session_has_a_plain_key_file(self):
        plain = remote.Site("HOST", user="me", port=22)
        odd = plain._replace(identity=os.path.abspath("it's"))
        for own, number, build in ((None, (9, 5), None), (self.OWN, (8, 4), None),
                                   (self.OWN, None, None), (self.OWN, (9, 5), "msys")):
            self.own, self.number, self.builds[self.OWN] = own, number, build
            for line in ("ls", None):
                with self.assertRaises(programs.NoProgram) as e:
                    self.remote.terminal(plain, "/srv", line)
                self.assertEqual((e.exception.name, e.exception.why), (self.FOUND, "own_rules"))
            self.remote.connect("box", plain)
            with self.assertRaises(core.EngineError) as e:
                self.remote.connect("box", odd)
            self.assertEqual(e.exception.code, "invalid-argument")
        self.assertEqual(self.opened, [self.FOUND] * 4)

    def test_a_program_that_does_not_say_what_it_is(self):
        self.builds[self.FOUND] = "unknown"
        self.assertEqual(self.remote.terminal(remote.Site("HOST"), "/", "ls").argv[0], self.OWN)
        self.own = None
        self.assertRaises(programs.NoProgram, self.remote.terminal, remote.Site("HOST"), "/", "ls")
        self.remote.connect("box", remote.Site("HOST"))
        self.assertEqual(self.opened, [self.FOUND])


class Files(Tree):
    """The file of a program, and where the one of Windows is."""

    def test_the_file_says_which_build_it_is(self):
        for library, build in ((b"msys-2.0.dll", "msys"), (b"cygwin1.dll", "cygwin")):
            path = self.file("ssh.exe", data=program_file(library))
            self.assertEqual(core.ssh_build(self.engine, path), build if support.WINDOWS else None)
        # one that needs none of them is asked what it is; this one is no ssh
        self.assertEqual(core.ssh_build(self.engine, sys.executable),
                         "unknown" if support.WINDOWS else None)

    def test_the_folder_is_what_the_system_says(self):
        with mock.patch.dict(os.environ, SystemRoot=self.path(), PATH=self.path()):
            folder = core.system_folder()
        if not support.WINDOWS:
            self.assertIsNone(folder)
            self.assertIsNone(programs.system_ssh(self.engine))
            return
        self.assertEqual(os.path.basename(folder).lower(), "system32")
        self.assertFalse(folder.lower().startswith(self.path().lower()))
        with mock.patch.object(core, "system_folder", lambda: self.path()):
            self.assertIsNone(programs.system_ssh(self.engine))
            self.folder("OpenSSH")
            self.file(os.path.join("OpenSSH", "ssh.exe"), data=b"x")
            self.assertEqual(programs.system_ssh(self.engine), self.path("OpenSSH", "ssh.exe"))


class Entries(unittest.TestCase):
    """What a site entry may hold: checked before anything is started."""

    def setUp(self):
        self.remote = remote.Remote()
        self.key = "C:\\keys\\id_ed25519" if support.WINDOWS else "/keys/id_ed25519"

    def test_the_arguments_of_an_entry(self):
        self.assertEqual(self.remote.args(remote.Site("HOST")),
                         ["-o", "BatchMode=yes", "-s", "HOST", "sftp"])
        entry = remote.Site("HOST", user="me", port=2222, identity=self.key, start="/srv")
        self.assertEqual(self.remote.args(entry),
                         ["-o", "BatchMode=yes", "-l", "me", "-p", "2222", "-i", self.key, "-s", "HOST", "sftp"])
        self.assertEqual(core.SFTP_TIMEOUT, remote.TIMEOUT)

    def test_what_an_entry_may_not_hold(self):
        started = []
        found = programs.find
        programs.find = lambda *args: started.append(args) or sys.executable
        self.addCleanup(setattr, programs, "find", found)
        bad = [remote.Site(host) for host in ("", "-oProxyCommand=calc", "a b", "a\x07b", "a\nb", "a/b", "a;b")]
        bad += [remote.Site("HOST", user=user) for user in ("", "-l", "a b", "a\x1bb")]
        bad += [remote.Site("HOST", port=port) for port in (0, 65536, -1, "22", 2.5, True)]
        bad += [remote.Site("HOST", identity=file) for file in ("", "id", "-i", "~/id", self.key + "%h", self.key + "\x01")]
        for entry in bad:
            with self.subTest(entry=entry):
                with self.assertRaises(core.EngineError) as e:
                    self.remote.connect("box", entry)
                self.assertEqual(e.exception.code, "invalid-argument")
        # refused before a program was looked for, and no session came of it
        self.assertEqual((started, self.remote.sites()), ([], []))


if __name__ == "__main__":
    unittest.main()

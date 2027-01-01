"""Tests of what the dialog for attributes asks, through the binding. (The
rules are tested in the engine.)"""
import os
import sys
import time
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core

from apps.connav.core import attrs, jobs  # noqa: E402

LINUX = sys.platform.startswith("linux")


class Accounts(unittest.TestCase):
    def code(self, call):
        with self.assertRaises(core.EngineError) as e:
            call()
        return e.exception.code

    @unittest.skipIf(WINDOWS, "accounts are numbers")
    def test_the_lists(self):
        import grp
        import pwd
        for kind, by_id in (("user", lambda n: pwd.getpwuid(n).pw_name), ("group", lambda n: grp.getgrgid(n).gr_name)):
            rows, complete, elsewhere = attrs.accounts(kind)
            self.assertTrue(complete)
            self.assertIs(type(elsewhere), bool)
            self.assertEqual(attrs.accounts(kind, ask=True).elsewhere, elsewhere)
            self.assertLessEqual(set(rows), set(attrs.accounts(kind, ask=True).rows))
            self.assertIn((0, by_id(0)), rows)
            self.assertEqual(rows, sorted(rows, key=lambda r: (os.fsencode(r[1]), r[0])))
            self.assertEqual(attrs.account_name(kind, 0), by_id(0))
            self.assertEqual(attrs.account_id(kind, by_id(0)), 0)
            self.assertEqual(attrs.account_name(kind, 0, ask=True), by_id(0))
            self.assertEqual(attrs.account_id(kind, by_id(0), ask=True), 0)
            for ask in (False, True):
                self.assertEqual(attrs.accounts(kind, limit=1, ask=ask).complete, False)
                self.assertEqual(attrs.accounts(kind, limit=0, ask=ask)[:2], ([], False))
        for call in (lambda **o: attrs.account_name("user", 3999999999, **o), lambda **o: attrs.account_id("group", "no such group", **o)):
            self.assertIsNone(call(ask=True, timeout=30))
            self.assertEqual(self.code(call), "needs-network")
        own = attrs.own_accounts()
        self.assertEqual((own.uid, own.may_give), (os.geteuid(), os.geteuid() == 0))
        self.assertEqual(own.groups, sorted(set(os.getgroups()) | {os.getegid()}))
        for wrong in ("0", -1, 1 << 32, True, None):
            self.assertEqual(self.code(lambda: attrs.account_name("user", wrong)), "invalid-argument", wrong)

    @unittest.skipUnless(WINDOWS, "accounts are identifiers")
    def test_names_on_windows(self):
        self.assertTrue(attrs.account_name("user", "S-1-5-18"))
        self.assertTrue(attrs.account_name("user", "S-1-5-32-544"))
        for sid in ("S-1-5-21-1-2-3-500", "S-1-5-80-1-2-3-4-5"):
            self.assertEqual(self.code(lambda: attrs.account_name("user", sid)), "needs-network", sid)
        self.assertEqual(self.code(lambda: attrs.account_name("user", "somebody")), "invalid-argument")
        for call in (lambda: attrs.accounts("user"), lambda: attrs.account_id("user", "x"), attrs.own_accounts):
            self.assertEqual(self.code(call), "unsupported")

    def test_a_text_for_the_screen(self):
        shown = core.shown
        self.assertEqual(shown("a\u202eb\r\x1b[2J "), "a?b??[2J ")
        self.assertEqual(shown("\udcff\ud800x"), "??x")
        self.assertEqual([shown("abcd", n) for n in (4, 3, 1, 0)], ["abcd", "ab\u2026", "\u2026", ""])
        self.assertEqual(shown("\u4e2d\u4e2d", cells=3), "\u4e2d\u2026")
        self.assertEqual(len(shown("x" * 5000)), 200)
        for wrong in (None, b"x", 5):
            with self.assertRaises(TypeError):
                shown(wrong)
        for wrong in (-1, "3", 1.5, None):
            with self.assertRaises((core.EngineError, TypeError)):
                shown("x", wrong)

    def test_wrong_values(self):
        for call in (lambda: attrs.accounts("users"), lambda: attrs.accounts("user", limit=-1),
                     lambda: attrs.accounts("user", timeout=float("nan")), lambda: attrs.accounts("user", timeout=-1),
                     lambda: attrs.account_name("user", 0, timeout=-1), lambda: attrs.account_id("user", "x", timeout="1"),
                     lambda: attrs.account_id("", "x")):
            self.assertEqual(self.code(call), "invalid-argument")


def _ask_with_a_stand_in(top):
    """In a process with mounts of its own: the C library asks a service at
    ``/var/run/nscd/socket`` first; here that is a socket of this process,
    which counts who comes; it says "none" until both kinds were asked for once,
    and then it does not answer any more."""
    import grp
    import pwd
    import socket
    import struct
    import threading
    import test_mounts as mounts
    folder = os.path.realpath("/var/run")
    try:
        mounts._own_namespace()
        mounts._mount("none", folder, "tmpfs")
        for name, text in (("nsswitch.conf", "passwd: files somebody\ngroup: files\n"), ("passwd", "root:x:0:0::/:\nlocal:x:4711:0::/:\n")):
            with open(os.path.join(folder, name), "w") as f:
                f.write(text)
            mounts._mount(os.path.join(folder, name), "/etc/" + name, None, mounts.MS_BIND)
    except OSError as e:
        return {"skip": str(e)}
    os.mkdir(os.path.join(folder, "nscd"))
    service, came = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), []
    service.bind(os.path.join(folder, "nscd", "socket"))
    service.listen(64)
    silent, answered = threading.Event(), set()

    def serve():
        while True:
            one, _ = service.accept()
            came.append(one)
            if not silent.is_set():
                kind = struct.unpack("<3i", one.recv(12))[1]
                if kind < 4:                    # a user or a group: version 2, not found
                    one.sendall(struct.pack("<9i", 2, *[0] * 8)[:36 if kind < 2 else 24])
                    answered.add(kind // 2)
                one.close()

    threading.Thread(target=serve, daemon=True).start()
    # (a process that found no such service before tries again after some calls)
    for i in range(300):
        for ask in (pwd.getpwuid, grp.getgrgid):
            try:
                ask(3000000000 + i)
            except KeyError:
                pass
        time.sleep(0.001)
        if len(answered) == 2:
            break
    seen = len(came)
    silent.set()

    def error(call):
        try:
            return call()
        except core.EngineError as e:
            return e.code

    from apps.connav.core import engine as _engine
    engine = _engine.get()
    asked = attrs.Attributes(engine)
    os.chdir(top)
    with open("f", "w"):
        pass
    at = core.loc_local(os.path.join(top, "f"))
    for kind in ("user", "group"):
        error(lambda: attrs.accounts(kind))
        error(lambda: attrs.account_name(kind, 12345))
        error(lambda: attrs.account_id(kind, "nobody-here"))
    out = {"users": attrs.accounts("user"), "elsewhere": attrs.accounts("group").elsewhere,
           "name": attrs.account_name("user", 4711), "none": error(lambda: attrs.account_name("user", 12345))}
    attrs.own_accounts()
    asked.times(at), asked.info(at), asked.flags(at), asked.owner(at)
    runner = jobs.Jobs(engine)
    job = runner.wait(runner.submit("attrs", [at], uid=os.getuid(), gid=os.getgid(), mode=0o600), 30)
    out["job"] = job.state
    listing = engine.listing(core.loc_local(top))
    until = time.monotonic() + 30
    owner = None
    while time.monotonic() < until and not owner:
        listing.poll()
        owner = listing.cell(1, "owner") if listing.count() > 1 else None
        time.sleep(0.01)
    out["listing"] = owner
    out["came"] = len(came) - seen
    began = time.monotonic()
    out["asked"] = error(lambda: attrs.account_name("user", 12345, ask=True, timeout=0.3))
    out["id"] = error(lambda: attrs.account_id("user", "nobody-here", ask=True, timeout=0.3))
    out["took"] = time.monotonic() - began
    out["came with ask"] = len(came) - seen
    return out


class NobodyIsAsked(unittest.TestCase):
    """Without ``ask`` no call goes to the system's lookup of accounts, and
    with it none waits longer than its time."""

    @unittest.skipUnless(LINUX, "Linux: a stand-in for the service")
    def test_who_is_asked(self):
        import tempfile
        import test_mounts as mounts
        with tempfile.TemporaryDirectory(prefix="connav-accounts-") as top:
            found = mounts.in_a_process(lambda: _ask_with_a_stand_in(os.path.realpath(top)))
        if "skip" in found:
            self.skipTest("no mounts for this user: " + found["skip"])
        self.assertNotIn("error", found, found.get("error"))
        self.assertEqual(found["users"], [[[4711, "local"], [0, "root"]], True, True])
        self.assertEqual((found["elsewhere"], found["name"], found["none"], found["job"]), (False, "local", "needs-network", "done"))
        self.assertEqual(found["listing"], str(os.getuid()))
        self.assertEqual(found["came"], 0)
        if not found["came with ask"]:
            self.skipTest("a C library that asks no such service")
        self.assertEqual((found["asked"], found["id"]), ("timed-out", "timed-out"))
        self.assertLess(found["took"], 5)


class Entries(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.asked = attrs.Attributes(self.engine)
        self.file("f", data=b"#!/bin/sh\n")

    def run_job(self, *names, **options):
        id = self.jobs.submit("attrs", [self.loc(n) for n in names], **options)
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual(job.state, "done", job)
        return job

    def test_times(self):
        self.assertEqual(attrs.Times._fields, ("accessed", "modified", "changed", "made"))
        self.run_job("f", mtime_ns=1234567890123000000, atime_ns=-1500000)
        times = self.asked.times(self.loc("f"))
        self.assertEqual((times.modified, times.accessed), (1234567890123, -2))
        self.assertLess(abs(times.changed - time.time() * 1000), support.LIMIT * 1000)
        self.assertEqual(times.made is None, not WINDOWS)
        before = time.time() * 1000
        self.run_job("f", mtime_ns="now")
        times = self.asked.times(self.loc("f"))
        self.assertTrue(before - 1 <= times.modified <= time.time() * 1000 + 1)
        self.assertEqual(times.accessed, -2)
        if WINDOWS:
            self.run_job("f", ctime_ns=1300000000123000000)
            self.assertEqual(self.asked.times(self.loc("f")).made, 1300000000123)

    def test_what_a_file_is(self):
        self.assertEqual(self.asked.info(self.loc("f")), ("script", "/bin/sh"))
        self.assertEqual(self.asked.info(self.loc()), ("folder", ""))
        self.assertEqual(len(set(attrs.file_kinds())), len(attrs.file_kinds()))
        for kind in ("script", "folder", "link", "text", "data", "unreadable", "not-here"):
            self.assertIn(kind, attrs.file_kinds())
        with self.assertRaises(core.EngineError) as e:
            self.asked.info(self.loc("none"))
        self.assertEqual(e.exception.code, "not-found")

    def test_flags_and_owner(self):
        table = attrs.inode_table()
        self.assertEqual((table[4], table[5]), ((0x10, "i", "immutable"), (0x20, "a", "append-only")))
        self.assertEqual(len(table), 28)
        flags = self.asked.flags(self.loc("f"))
        owner = self.asked.owner(self.loc("f"))
        self.assertEqual(owner is None, not WINDOWS)
        if WINDOWS:
            self.assertRegex(owner, r"^S-1-5-[0-9-]+$")
        if not LINUX:
            self.assertIsNone(flags)
        if flags is None:
            self.skipTest("a file system without inode flags")
        self.run_job("f", inode_set=0x40)
        now = self.asked.flags(self.loc("f"))
        self.assertEqual(now, flags._replace(flags=flags.flags | 0x40))
        self.run_job("f", inode_clear=0x40)
        self.assertEqual(self.asked.flags(self.loc("f")).flags, flags.flags & ~0x40)
        if now.mine & 0x10:
            return                      # who has the right would leave a file nobody can delete
        id = self.jobs.submit("attrs", [self.loc("f")], inode_set=0x10, errors="skip")
        self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "done")
        line = self.jobs.log(id)[0]
        self.assertEqual((line.code, line.reason), ("permission", "no-right"))
        self.assertIn(line.reason, attrs.REASONS)

    def test_the_x_form(self):
        if WINDOWS:
            self.skipTest("modes")
        self.folder("d")
        self.file(os.path.join("d", "plain"))
        self.file(os.path.join("d", "runs"))
        os.chmod(self.path("d", "plain"), 0o600)
        os.chmod(self.path("d", "runs"), 0o700)
        self.run_job("d", mode_x=0o111, recursive=True)
        self.assertEqual([os.stat(self.path("d", n)).st_mode & 0o777 for n in ("plain", "runs")], [0o600, 0o711])


if __name__ == "__main__":
    unittest.main()

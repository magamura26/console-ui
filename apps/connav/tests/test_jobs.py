"""Tests of the engine's jobs through the binding: submit, poll to the end,
answer a question, cancel, and what stays behind."""
import gc
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import connav_support as support
from connav_support import REPO, WINDOWS, Tree, core, idle, run

from apps.connav import __main__ as main  # noqa: E402
from apps.connav import text  # noqa: E402
from apps.connav.core import engine, jobs  # noqa: E402


def is_link(full):
    """Is the entry a symbolic link or, on Windows, a junction?"""
    if os.path.islink(full):
        return True
    # (os.path.isjunction came with Python 3.12)
    return WINDOWS and getattr(os.lstat(full), "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def second_volume(folder):
    """A folder on another volume than ``folder`` in which a test may make
    its own folder, or None: the memory file system of Linux, or the
    checkout's build folder when the checkout is on another drive."""
    here = os.stat(folder).st_dev
    for other in ("/dev/shm", os.path.join(REPO, "rust", "target")):
        if os.path.isdir(other) and os.access(other, os.W_OK) and os.stat(other).st_dev != here:
            return other
    return None

PART = ".connav-part"
#: Bytes of a file that a test stops a copy in the middle of. The copy is
#: paused by a call made right after it is submitted and moves 4 KiB at a
#: time, so the file only has to outlast the moment between two statements.
BIG = 32 << 20


class MountLine(unittest.TestCase):
    def test_the_mounts_a_line_names(self):
        line = jobs.LogLine("mount-inside", "/d", 0, "2 mounts of another machine in the folder\n/d/a\n/d/b ?")
        self.assertEqual(line.mounts, (2, ["/d/a", "/d/b ?"]))
        self.assertEqual(line._replace(detail="unknown", reason="unknown").mounts, (0, []))
        self.assertEqual(line._replace(code="permission").mounts, (0, []))
        self.assertNotEqual(text.error("mount-inside"), text.error("other"))


class JobTree(Tree):
    """A tree with ``src`` (three files, one folder) and an empty ``dst``."""

    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.addCleanup(self._quiet)
        os.makedirs(self.path("src", "sub"))
        os.mkdir(self.path("dst"))
        self.data = {"a.txt": b"alpha" * 200, "b b.txt": b"beta", os.path.join("sub", "c\u00e9.bin"): bytes(range(256)) * 40}
        for name, data in self.data.items():
            with open(self.path("src", name), "wb") as f:
                f.write(data)

    def _quiet(self):
        """Stop what a test left running, so that its folder can go."""
        for job in self.jobs.all():
            if not job.ended:
                self.jobs.cancel(job.id)
        self.assertTrue(idle(), "an engine thread stays")

    def read(self, *parts):
        with open(self.path(*parts), "rb") as f:
            return f.read()

    def end(self, id):
        """Wait for the end of job ``id``; the job."""
        job = self.jobs.wait(id, support.LIMIT)
        self.assertIsNotNone(job)
        self.assertTrue(job.ended, job)
        return job

    def asked(self, id):
        """Wait until job ``id`` asks; the job."""
        job = self.jobs.wait(id, support.LIMIT)
        self.assertIsNotNone(job.question, job)
        self.assertEqual(job.state, "waiting")
        return job

    def parts(self, *where):
        """The part files below a folder of the tree."""
        found = []
        for folder, _dirs, files in os.walk(self.path(*where)):
            found += [os.path.join(folder, f) for f in files if f.endswith(PART)]
        return found

    def big(self, name, size=BIG):
        """A file of ``size`` zero bytes that has been opened and read once.
        A scanner that looks at every new file does so at its first open,
        for a time that grows with the size (seconds for some hundred MiB);
        after this call that time is spent, and the open of a job that
        copies the file is not held up by it."""
        with open(self.path(name), "wb") as f:
            f.truncate(size)
        with open(self.path(name), "rb") as f:
            f.read(1)
        return self.path(name)

    def state(self, id, state):
        """Wait until job ``id`` has ``state``; the job."""
        end = time.monotonic() + support.LIMIT
        while True:
            job = self.jobs.get(id)
            if job.state == state:
                return job
            self.assertFalse(job.ended, job)
            self.assertLess(time.monotonic(), end, job)
            time.sleep(0.001)

    def paused_inside(self, id, size):
        """Stop job ``id``, which copies one file of ``size`` bytes, in the
        middle of that file: the job, paused, with some of the bytes moved
        and not all. Call it right after ``submit``. No step waits for an
        amount of time: the job is paused, and while it has moved nothing
        it is let go and paused again."""
        j = self.jobs
        j.pause(id)
        while True:
            job = self.state(id, "paused")
            if job.bytes_done:
                break
            self.assertTrue(j.resume(id))
            self.state(id, "running")
            j.pause(id)
        self.assertLess(job.bytes_done, size, "the copy was over before it could be paused")
        return job

    def folder_link(self, target, name):
        """A link ``name`` to the folder ``target`` that needs no privilege:
        a junction on Windows, a symbolic link elsewhere."""
        if WINDOWS:
            import _winapi
            _winapi.CreateJunction(self.path(target), self.path(name))
        else:
            os.symlink(self.path(target), self.path(name))

    def tree(self, *where):
        """Every name below a folder of the tree, with ``/``, sorted; links
        are named and not entered."""
        top, found = self.path(*where), []
        for folder, dirs, files in os.walk(top):
            for name in list(dirs):
                full = os.path.join(folder, name)
                if is_link(full):
                    dirs.remove(name)
                    files.append(name)
            found += [os.path.relpath(os.path.join(folder, n), top).replace(os.sep, "/") for n in dirs + files]
        return sorted(found)


class MountOption(JobTree):
    def test_the_option_for_mounts(self):
        """A tree without a mount goes the same way with it and without."""
        for name, options in (("a.txt", {}), ("sub", {"mounts": True}), ("b b.txt", {"mounts": False})):
            job = self.jobs.wait(self.jobs.submit("delete", [self.loc("src", name)], trash=False, **options), 30)
            self.assertEqual((job.state, job.errors), ("done", 0))
            self.assertFalse(os.path.lexists(self.path("src", name)))
        with self.assertRaises(core.EngineError):
            self.jobs.submit("delete", [self.loc("src")], mounts="yes")


def _keep_in_a_namespace(source, folder):
    """The process of ``test_rights_that_cannot_be_kept``: the system's own
    user in a namespace in which no other user and group has a number."""
    import test_mounts as mounts
    uid, gid = os.getuid(), os.getgid()
    try:
        mounts._call("unshare", mounts.CLONE_NEWUSER)
        for name, line in (("setgroups", "deny"), ("uid_map", "0 %d 1" % uid), ("gid_map", "0 %d 1" % gid)):
            with open("/proc/self/" + name, "w") as f:
                f.write(line)
    except OSError as e:
        return {"skip": str(e)}
    eng = core.Engine()
    work = jobs.Jobs(eng)

    def save(name, how):
        row = eng.stat(core.loc_local(os.path.join(folder, name)))
        id = work.submit("copy", [core.loc_local(source)], core.loc_local(folder), name=name,
                         replaces=(row[12], row[13], row[1], row[5], None), rights=how, errors="skip")
        work.wait(id, support.LIMIT)
        return [[line.kind, line.code, line.detail] for line in work.log(id)]

    found = {}
    full = os.path.join(folder, "f")
    for how in ("keep", "owner-only"):
        lines = save("f", how)
        with open(full) as f:
            first = f.read(5)
        found[how] = lines[0] + [first, stat.S_IMODE(os.stat(full).st_mode), sorted(os.listdir(folder))]
    # a program with a capability (capabilities(7): version 2, net_raw)
    tool = os.path.join(folder, "tool")
    os.setxattr(tool, "security.capability", bytes([1, 0, 0, 2, 0, 0x20, 0, 0]) + bytes(12))
    before = os.getxattr(tool, "security.capability")
    found["tool lines"] = save("tool", "keep")
    found["tool"] = os.getxattr(tool, "security.capability") == before and os.path.getsize(tool) != 3
    return found


class OverWhatWasSeen(JobTree):
    """The option ``replaces``, and what a reader says it opened."""

    def seen(self, location):
        row = self.engine.stat(location)
        return (row[12], row[13], row[1], row[5], None)

    def save(self, seen, **options):
        id = self.jobs.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), name="f", replaces=seen,
                              errors="skip", **options)
        self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "done")
        return [line.code for line in self.jobs.log(id)]

    def test_only_the_file_that_was_seen_is_replaced(self):
        full, at = self.path("dst", "f"), self.loc("dst", "f")
        with open(full, "wb") as f:
            f.write(b"what the user saw")
        seen = self.seen(at)
        reader = self.engine.reader(at)
        self.assertEqual(reader.read(0, 100), b"what the user saw")
        self.assertEqual(reader.facts()[:4] + (None,), seen)
        with open(full, "ab") as f:
            f.write(b", and more")
        self.assertEqual(self.save(seen), ["changed"])
        self.assertNotEqual(text.error("changed"), text.error("other"))
        with open(full, "rb") as f:
            self.assertEqual(f.read(), b"what the user saw, and more")
        self.assertEqual(os.listdir(self.path("dst")), ["f"])
        # the reader still says what its last call opened
        self.assertEqual(reader.facts()[:4] + (None,), seen)
        reader.refresh()
        now = reader.facts()
        row = self.engine.stat(at)
        self.assertEqual(now, (row[12], row[13], row[1], row[5], row[6], row[14]))
        self.assertEqual(self.save(list(now[:4]) + [None], exists="skip"), [])
        with open(full, "rb") as f:
            self.assertEqual(f.read(), self.data["a.txt"])
        os.unlink(full)
        self.assertEqual(self.save(self.seen(self.loc("src", "a.txt"))), ["changed"])
        reader.close()
        self.assertIsNone(reader.facts())

    def test_a_file_written_with_its_old_time_is_another_one(self):
        """The sixth value, the time of the last change of the status."""
        full, at = self.path("dst", "f"), self.loc("dst", "f")
        with open(full, "wb") as f:
            f.write(b"one")
        row, times = self.engine.stat(at), os.stat(full)
        seen = (row[12], row[13], row[1], row[5], None, row[14])
        self.assertIsInstance(row[14], int)
        time.sleep(0.05)
        with open(full, "r+b") as f:
            f.write(b"two")
        os.utime(full, ns=(times.st_atime_ns, times.st_mtime_ns))
        self.assertEqual(self.engine.stat(at)[5], row[5])
        self.assertEqual(self.save(seen), ["changed"])
        with open(full, "rb") as f:
            self.assertEqual(f.read(), b"two")
        # not known is not compared; and the one of now is right
        self.assertEqual(self.save(seen[:5] + (None,)), [])
        now = self.engine.stat(at)
        self.assertEqual(self.save((now[12], now[13], now[1], now[5], None, now[14])), [])

    def test_the_two_ways_to_the_tuple(self):
        full, at = self.path("dst", "f"), self.loc("dst", "f")
        with open(full, "wb") as f:
            f.write(b"old")
        reader = self.engine.reader(at)
        self.addCleanup(reader.close)
        reader.read(0, 10)
        # as they are the facts are no such tuple: refused, not misread
        with self.assertRaises(core.EngineError) as caught:
            self.save(reader.facts())
        self.assertEqual(caught.exception.code, "invalid-argument")
        seen = jobs.replaces_facts(reader.facts())
        self.assertEqual(seen, jobs.replaces_row(self.engine.stat(at)))
        self.assertIsNotNone(seen[5])
        self.assertEqual(jobs.replaces_facts(reader.facts(), "text"), seen[:4] + ("text", seen[5]))
        self.assertEqual(self.save(seen), [])
        self.assertEqual(self.save(seen), ["changed"])
        with self.assertRaises(TypeError):
            jobs.replaces_facts(None)

    @unittest.skipIf(sys.platform == "darwin", "its access lists are not read")
    def test_a_name_that_is_free(self):
        """``replaces=()``: the editor's save of a file that is gone."""
        full = self.path("dst", "f")
        self.assertEqual(self.save((), rights="owner-only", exists="overwrite"), [])
        with open(full, "rb") as f:
            self.assertEqual(f.read(), self.data["a.txt"])
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(os.stat(full).st_mode) & 0o077, 0)
        with open(full, "wb") as f:
            f.write(b"of another program")
        for options in ({}, {"rights": "owner-only"}, {"exists": "overwrite"}, {"exists": "rename"}):
            self.assertEqual(self.save((), **options), ["exists"], options)
        with open(full, "rb") as f:
            self.assertEqual(f.read(), b"of another program")
        self.assertEqual(os.listdir(self.path("dst")), ["f"])
        with self.assertRaises(core.EngineError) as caught:
            self.save((), rights="keep")
        self.assertEqual(caught.exception.code, "invalid-argument")

    @unittest.skipIf(sys.platform == "darwin", "its access lists are not read")
    def test_the_rights_of_the_old_file(self):
        full, at = self.path("dst", "f"), self.loc("dst", "f")
        with open(full, "wb") as f:
            f.write(b"old")
        if not WINDOWS:
            os.chmod(full, 0o6604)
        self.assertEqual(self.save(self.seen(at), rights="keep", keep_mode=True), [])
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(os.stat(full).st_mode), 0o6604)
        self.assertEqual(self.save(self.seen(at), rights=None), [])
        for wrong in ("all", 1, True):
            with self.assertRaises(core.EngineError):
                self.save(self.seen(at), rights=wrong)
        with self.assertRaises(core.EngineError):
            self.jobs.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), rights="keep")
        for code in ("rights-not-kept", "owner-only", "nothing-summed"):
            self.assertNotEqual(text.error(code), text.error("other"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux: a namespace")
    def test_rights_that_cannot_be_kept(self):
        """The system itself refuses: in a user namespace the group of the old
        file has no number, so no file can be given to it."""
        import test_mounts as mounts
        other = [g for g in os.getgroups() if g != os.getgid()]
        if not other:
            self.skipTest("this user is in one group")
        full = self.path("dst", "f")
        with open(full, "wb") as f:
            f.write(b"old")
        os.chown(full, -1, other[0])
        os.chmod(full, 0o664)
        with open(self.path("dst", "tool"), "wb") as f:
            f.write(b"old")
        os.chmod(self.path("dst", "tool"), 0o755)
        found = mounts.in_a_process(lambda: _keep_in_a_namespace(self.path("src", "a.txt"), self.path("dst")))
        if "skip" in found:
            self.skipTest(found["skip"])
        self.assertNotIn("error", found, found.get("error"))
        self.assertEqual(found["keep"], ["error", "rights-not-kept", "group", "old", 0o664, ["f", "tool"]])
        self.assertEqual(found["owner-only"], ["note", "owner-only", "group", "alpha", 0o600, ["f", "tool"]])
        self.assertEqual((found["tool"], found["tool lines"]), (True, []))

    def test_a_value_that_is_none(self):
        seen = self.seen(self.loc("src", "a.txt"))
        for wrong in (None, seen[:4], seen + (None, None), seen + ("x",), "text", 1, True, (1.5,) + seen[1:], (-1,) + seen[1:],
                      (1 << 70,) + seen[1:], seen[:4] + (b"x",), seen[:4] + (5,)):
            with self.subTest(wrong=wrong), self.assertRaises(core.EngineError) as caught:
                self.jobs.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), name="f", replaces=wrong)
            self.assertEqual(caught.exception.code, "invalid-argument")
        for kind, sources in (("move", ["a.txt"]), ("copy", ["a.txt", "b b.txt"])):
            with self.assertRaises(core.EngineError) as caught:
                self.jobs.submit(kind, [self.loc("src", name) for name in sources], self.loc("dst"), replaces=seen)
            self.assertEqual(caught.exception.code, "invalid-argument")


class Submitting(JobTree):
    def test_a_copy_is_submitted_and_polled_to_its_end(self):
        app = support.FakeApp()
        pump = engine.pump(app, self.engine)
        self.addCleanup(pump.close)
        told = []
        pump.subscribe("job", lambda *event: told.append(event))
        began = time.monotonic()
        id = self.jobs.submit("copy", [self.loc("src")], self.loc("dst"))
        self.assertLess(time.monotonic() - began, 1.0)      # nothing was waited for
        self.assertIsInstance(id, int)
        pump.kick()
        self.assertTrue(app.spin(lambda: ("job", id, "state", "done") in told), told)
        mine = [e for e in told if e[1] == id]
        states = [e[3] for e in mine if e[2] == "state"]
        self.assertEqual(states, ["queued", "running", "done"])
        self.assertLessEqual(len(mine), 6)                  # progress is told once until it is read
        job = self.jobs.get(id)
        self.assertEqual((job.id, job.kind, job.state), (id, "copy", "done"))
        self.assertEqual((job.files_done, job.files_total), (3, 3))
        size = sum(len(d) for d in self.data.values())
        self.assertEqual((job.bytes_done, job.bytes_total), (size, size))
        self.assertEqual((job.errors, job.skipped, job.question, job.error), (0, 0, None, None))
        self.assertTrue(job.ended)
        self.assertEqual(job.fraction, 1.0)
        for name, data in self.data.items():
            self.assertEqual(self.read("dst", "src", name), data)
        self.assertEqual(self.parts("dst"), [])
        # times are kept
        self.assertEqual(os.stat(self.path("dst", "src", "a.txt")).st_mtime_ns // 1000,
                         os.stat(self.path("src", "a.txt")).st_mtime_ns // 1000)
        self.assertIn(id, [j.id for j in self.jobs.all()])
        self.assertTrue(self.jobs.forget(id))
        self.assertIsNone(self.jobs.get(id))
        self.assertFalse(self.jobs.forget(id))

    def test_every_kind_of_job(self):
        j = self.jobs
        # mkdir: nested, several
        made = [self.loc("new", "one", "two"), self.loc("other one")]
        self.assertEqual(self.end(j.submit("mkdir", made)).state, "done")
        self.assertTrue(os.path.isdir(self.path("new", "one", "two")))
        self.assertTrue(os.path.isdir(self.path("other one")))
        # move inside a volume
        job = self.end(j.submit("move", [self.loc("src", "b b.txt")], self.loc("new")))
        self.assertEqual(job.state, "done")
        self.assertFalse(os.path.exists(self.path("src", "b b.txt")))
        self.assertEqual(self.read("new", "b b.txt"), b"beta")
        # copy of one file under another name
        job = self.end(j.submit("copy", [self.loc("src", "a.txt")], self.loc("new"), name="z.txt"))
        self.assertEqual(self.read("new", "z.txt"), self.data["a.txt"])
        # checksum
        for algo, make in (("sha256", hashlib.sha256), ("md5", hashlib.md5)):
            id = j.submit("checksum", [self.loc("src", "a.txt")], algo=algo)
            self.assertEqual(self.end(id).state, "done")
            self.assertEqual(j.results(id), [(self.path("src", "a.txt"), make(self.data["a.txt"]).hexdigest(),
                                              len(self.data["a.txt"]))])
        # folder size
        id = j.submit("size", [self.loc("src")])
        self.assertEqual(self.end(id).state, "done")
        left = len(self.data["a.txt"]) + len(self.data[os.path.join("sub", "c\u00e9.bin")])
        self.assertEqual(j.results(id), [(self.path("src"), 2, 2, left)])
        # attributes: the time of a file
        when = 1_600_000_000_000_000_000
        id = j.submit("attrs", [self.loc("src", "a.txt")], mtime_ns=when)
        self.assertEqual(self.end(id).state, "done")
        self.assertEqual(os.stat(self.path("src", "a.txt")).st_mtime_ns, when)
        # a link
        id = j.submit("link", [self.loc("src", "a.txt")], self.loc("new"), link="hard")
        job = self.end(id)
        self.assertEqual((job.state, job.errors), ("done", 0), j.log(id))
        self.assertTrue(os.path.samefile(self.path("new", "a.txt"), self.path("src", "a.txt")))
        # delete, for good: a folder with what is in it
        id = j.submit("delete", [self.loc("new"), self.loc("other one")], trash=False)
        job = self.end(id)
        self.assertEqual((job.state, job.errors), ("done", 0), j.log(id))
        self.assertFalse(os.path.exists(self.path("new")))
        self.assertFalse(os.path.exists(self.path("other one")))
        self.assertTrue(os.path.exists(self.path("src", "a.txt")))      # the other name of the link

    def test_a_question_is_answered(self):
        j = self.jobs
        os.mkdir(self.path("dst", "src"))
        self.file(os.path.join("dst", "src", "a.txt"), data=b"old")
        self.file(os.path.join("dst", "src", "b b.txt"), data=b"old too")
        id = j.submit("copy", [self.loc("src")], self.loc("dst"))
        job = self.asked(id)
        q = job.question
        self.assertEqual((q.kind, q.code), ("exists", "exists"))
        # (a job takes the entries of a folder as the file system gives them)
        name = os.path.basename(q.path)
        other = {"a.txt": "b b.txt", "b b.txt": "a.txt"}[name]
        old = {"a.txt": b"old", "b b.txt": b"old too"}
        self.assertEqual((q.path, q.other), (self.path("dst", "src", name), self.path("src", name)))
        self.assertEqual((q.src_size, q.dst_size), (len(self.data[name]), len(old[name])))
        self.assertEqual(jobs.question_text(q), "Already exists: %s" % q.path)
        self.assertIn("overwrite", j.choices(q.kind))
        # the event says the same
        events = [e for e in self.engine.poll() if e[:3] == ("job", id, "question")]
        self.assertEqual(events, [("job", id, "question") + tuple(q)])
        # an answer the question does not take is the engine's error; the job waits on
        with self.assertRaises(core.EngineError) as e:
            j.answer(id, q.id, "retry")
        self.assertEqual(e.exception.code, "invalid-argument")
        self.assertFalse(j.answer(id, q.id + 5, "skip"))       # not the question it has
        self.assertEqual(j.get(id).state, "waiting")
        self.assertEqual(self.read("dst", "src", name), old[name])
        # overwrite this one; the next one is asked about again
        self.assertTrue(j.answer(id, q.id, "overwrite"))
        job = self.asked(id)
        self.assertNotEqual(job.question.id, q.id)
        self.assertEqual(job.question.path, self.path("dst", "src", other))
        self.assertEqual(self.read("dst", "src", name), self.data[name])
        self.assertFalse(j.answer(id, q.id, "skip"))            # the old question is over
        # rename, with a name
        self.assertTrue(j.answer(id, job.question.id, "rename", name="new name.txt"))
        job = self.end(id)
        self.assertEqual((job.state, job.errors, job.skipped), ("done", 0, 0))
        self.assertEqual(self.read("dst", "src", other), old[other])
        self.assertEqual(self.read("dst", "src", "new name.txt"), self.data[other])
        # "for all" answers the rest: nothing more is asked
        id = j.submit("copy", [self.loc("src")], self.loc("dst"))
        job = self.asked(id)
        self.assertTrue(j.answer(id, job.question.id, "skip", for_all=True))
        job = self.end(id)
        self.assertEqual((job.state, job.skipped), ("done", 3))
        # and an option answers in place of anybody
        id = j.submit("copy", [self.loc("src")], self.loc("dst"), exists="overwrite")
        self.assertEqual(self.end(id).state, "done")
        self.assertEqual(self.read("dst", "src", other), self.data[other])

    def test_an_error_is_asked_about_and_logged(self):
        j = self.jobs
        id = j.submit("copy", [self.loc("src", "a.txt"), self.loc("missing")], self.loc("dst"))
        job = self.asked(id)
        q = job.question
        self.assertEqual((q.kind, q.code, q.path), ("error", "not-found", self.path("missing")))
        self.assertEqual(jobs.question_text(q), "Not found: %s" % self.path("missing"))
        self.file("missing", data=b"here now")
        self.assertTrue(j.answer(id, q.id, "retry"))
        job = self.end(id)
        self.assertEqual((job.state, job.errors), ("done", 0))
        self.assertEqual(self.read("dst", "missing"), b"here now")
        # without anybody to ask the entry is left out, and the log says so
        id = j.submit("copy", [self.loc("none"), self.loc("src", "a.txt")], self.loc("dst"),
                      errors="skip", exists="skip")
        job = self.end(id)
        # (two lines: the error, and the file that was there and was left out)
        self.assertEqual((job.state, job.errors, job.skipped, job.log_lines), ("done", 1, 1, 2))
        line = j.log(id)[0]
        self.assertEqual((line.code, line.path), ("not-found", self.path("none")))
        self.assertEqual(jobs.log_text(line), "Not found: %s" % self.path("none"))
        self.assertEqual([(left.code, left.path) for left in j.log(id, 1)], [("skipped", self.path("src", "a.txt"))])
        self.assertEqual(j.log(id, 2), [])
        # a job that cannot begin fails, with a code
        id = j.submit("copy", [self.loc("src")], self.loc("no such folder"), errors="cancel")
        job = self.end(id)
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.error.code, "not-found")
        self.assertEqual(text.error(job.error.code, job.error.path), "Not found: %s" % self.path("no such folder"))

    def test_pause_resume_and_cancel_in_the_middle_of_a_file(self):
        j = self.jobs
        size = BIG
        self.big("big", size)
        id = j.submit("copy", [self.loc("big")], self.loc("dst"), chunk=4096)
        at = self.paused_inside(id, size).bytes_done
        # a paused job moves nothing
        part = self.parts("dst")
        self.assertEqual(len(part), 1)
        written = os.path.getsize(part[0])
        time.sleep(0.2)
        self.assertEqual(j.get(id).bytes_done, at)
        self.assertEqual(os.path.getsize(part[0]), written)
        self.assertFalse(self.engine.busy() and not self.engine.poll())    # no work is counted
        self.assertFalse(os.path.exists(self.path("dst", "big")))
        self.assertFalse(j.pause(id) and j.get(id).state != "paused")
        # it goes on, and is stopped again further on
        self.assertTrue(j.resume(id))
        self.state(id, "running")
        self.assertFalse(j.resume(id))
        self.assertTrue(j.pause(id))
        later = self.state(id, "paused").bytes_done
        self.assertGreaterEqual(later, at)
        self.assertLess(later, size, "the copy was over before it could be paused again")
        # and is cancelled in the middle of the file: no file, no part file
        self.assertTrue(j.cancel(id))
        job = self.end(id)
        self.assertEqual(job.state, "cancelled")
        self.assertLess(job.bytes_done, size)
        self.assertEqual(os.listdir(self.path("dst")), [])
        self.assertFalse(j.cancel(id))
        self.assertFalse(j.pause(id))
        self.assertEqual(os.path.getsize(self.path("big")), size)

    def test_a_job_that_waits_for_an_answer_is_cancelled(self):
        j = self.jobs
        self.file(os.path.join("dst", "a.txt"), data=b"old")
        id = j.submit("move", [self.loc("src", "a.txt")], self.loc("dst"))
        job = self.asked(id)
        self.assertTrue(j.cancel(id))
        job = self.end(id)
        self.assertEqual((job.state, job.question), ("cancelled", None))
        self.assertEqual(self.read("dst", "a.txt"), b"old")
        self.assertEqual(self.read("src", "a.txt"), self.data["a.txt"])
        # the answer "cancel" does the same
        id = j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"))
        job = self.asked(id)
        self.assertTrue(j.answer(id, job.question.id, "cancel"))
        self.assertEqual(self.end(id).state, "cancelled")

    def test_calls_that_are_not_right(self):
        j, eng = self.jobs, self.engine
        for call in (eng.submit, eng.pause, eng.resume, eng.cancel, eng.answer):
            self.assertRaises(TypeError, call)
        self.assertRaises(TypeError, eng.jobs, 1, 2)
        self.assertRaises(TypeError, eng.submit, "copy", self.loc("src"))       # one str is no list
        self.assertRaises(TypeError, eng.submit, "copy", [], nosuch=1)
        for bad in (lambda: j.submit("nosuch", []), lambda: j.submit("copy", [], None, nosuch=1),
                    lambda: j.submit("copy", [self.loc("src")], self.loc("dst"), exists="maybe"),
                    lambda: j.submit("copy", [self.loc("src")], self.loc("dst"), chunk=1),
                    lambda: eng.submit("copy", [], None, [("chunk", 1.5)]),
                    lambda: j.submit("copy", [], None, chunk=None),
                    lambda: j.submit("size", [self.loc("src")], away=True),
                    lambda: j.pause(1 << 70), lambda: j.get(-1), lambda: j.cancel("1"),
                    lambda: j.answer(1, 1 << 70, "skip"), lambda: core.job_log(eng, 1.5),
                    lambda: core.job_log(eng, 1, -1), lambda: core.job_results(eng, 1, 0, None),
                    lambda: core.job_forget(eng, None), lambda: core.job_limit(eng, -1)):
            with self.assertRaises(core.EngineError) as e:
                bad()
            self.assertEqual(e.exception.code, "invalid-argument")
        self.assertEqual(os.listdir(self.path("dst")), [])
        # no pairs, said in two ways
        for none in (None, False):
            self.end(j.submit("size", [self.loc("src")], away=none))
        # options as a list of pairs, and by name
        id = eng.submit("copy", [self.loc("src", "a.txt")], destination=self.loc("dst"),
                        options=[("exists", "skip"), ("count", False)])
        self.assertEqual(self.end(id).state, "done")
        # a job nobody knows
        self.assertEqual((j.pause(10**12), j.resume(10**12), j.cancel(10**12)), (False, False, False))
        self.assertFalse(j.answer(10**12, 1, "skip"))
        self.assertIsNone(j.get(10**12))
        self.assertEqual(eng.jobs(10**12), [])
        self.assertIsNone(j.results(10**12))
        self.assertIsNone(j.log(10**12))
        self.assertEqual(j.choices("nosuch"), ())

    def test_every_word_of_a_job_has_a_sentence(self):
        for kind in jobs.KINDS:
            self.assertNotEqual(jobs.kind_text(kind), "job.kind." + kind)
        for state in jobs.STATES:
            self.assertNotEqual(jobs.state_text(state), "job.state." + state)
        for kind in jobs.QUESTIONS:
            choices = self.jobs.choices(kind)
            self.assertTrue(choices, kind)
            for choice in choices:
                self.assertNotEqual(jobs.choice_text(choice), "job.choice." + choice)
        for code in ("same-file", "into-itself", "special-file", "changed", "no-trash", "attrs",
                     "twin", "folder-in-the-way"):
            self.assertTrue(text.has("error." + code), code)
        for code in jobs.EXISTS_CODES:
            self.assertTrue(text.has("job.ask." + code), code)
            q = jobs.Question(1, "exists", code, "/dst/a", "/src/a", None, None, None, None)
            self.assertIn("/dst/a", jobs.question_text(q))
        q = jobs.Question(1, "exists", "a-code-of-a-later-engine", "/dst/a", "/src/a", None, None, None, None)
        self.assertEqual(jobs.question_text(q), "Already exists: /dst/a")
        # the sentence of a log line is its code and its path; what the
        # engine said in its own words stays beside it
        line = jobs.LogLine("twin", "/dst/a", 0, "english of the engine")
        self.assertEqual(jobs.log_text(line), text.error("twin", "/dst/a"))
        self.assertNotIn("english", jobs.log_text(line))
        q = jobs.Question(1, "trash", "no-trash", "/a/b", None, None, None, None, None)
        self.assertEqual(jobs.question_text(q), "Cannot go to the trash: /a/b. Delete it for good?")
        q = jobs.Question(1, "name", "invalid-name", "/a/b:c", "/dst", None, None, None, None)
        self.assertEqual(jobs.question_text(q), "Not a valid name: /a/b:c (in /dst)")
        # every kind the table names is one the engine takes
        for kind in jobs.KINDS + ("nosuch",):
            with self.assertRaises(core.EngineError) as e:
                self.jobs.submit(kind, [])
            self.assertEqual(e.exception.code, "invalid-argument")
            self.assertEqual("no job kind" in e.exception.detail, kind == "nosuch", e.exception.detail)


class Names(JobTree):
    def test_a_name_that_cannot_be_one_is_asked_about(self):
        j = self.jobs
        bad = "a/b" if not WINDOWS else "a:b"
        id = j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), name=bad)
        job = self.asked(id)
        q = job.question
        self.assertEqual((q.kind, q.code, q.path, q.other),
                         ("name", "invalid-name", self.path("src", "a.txt"), self.path("dst")))
        self.assertEqual(os.listdir(self.path("dst")), [])
        # another name that is none: asked again; then a good one
        self.assertTrue(j.answer(id, q.id, "rename", name=".."))
        job = self.asked(id)
        self.assertEqual(job.question.kind, "name")
        self.assertTrue(j.answer(id, job.question.id, "rename", name="good.txt"))
        job = self.end(id)
        self.assertEqual((job.state, job.errors), ("done", 0))
        self.assertEqual(os.listdir(self.path("dst")), ["good.txt"])
        self.assertEqual(os.listdir(self.dir).count("b"), 0)

    @unittest.skipIf(WINDOWS, "the file system encoding of Windows is always UTF-8")
    def test_a_name_the_locale_cannot_hold_is_a_question_and_no_exception(self):
        script = (
            "import os, sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from apps.connav.core import engine, jobs\n"
            "core = engine.load()\n"
            "print(sys.getfilesystemencoding())\n"
            "d = sys.argv[2]\n"
            "open(os.path.join(d, 'a.txt'), 'wb').close()\n"
            "os.mkdir(os.path.join(d, 'dst'))\n"
            "j = jobs.Jobs()\n"
            "loc = core.loc_local\n"
            "odd = 'caf\\xe9.txt'\n"
            "id = j.submit('copy', [loc(os.path.join(d, 'a.txt'))], loc(os.path.join(d, 'dst')), name=odd)\n"
            "job = j.wait(id, 30)\n"
            "q = job.question\n"
            "assert (q.kind, q.code) == ('name', 'invalid-name'), job\n"
            "assert j.answer(id, q.id, 'rename', name=odd)\n"
            "job = j.wait(id, 30)\n"
            "assert job.question.kind == 'name' and job.question.id != q.id, job\n"
            "assert j.answer(id, job.question.id, 'rename', name='plain.txt')\n"
            "job = j.wait(id, 30)\n"
            "assert job.state == 'done' and job.errors == 0, job\n"
            "assert os.listdir(os.path.join(d, 'dst')) == ['plain.txt']\n"
            "id = j.submit('copy', [loc(os.path.join(d, 'a.txt'))], loc(os.path.join(d, 'dst')), name=odd, names='skip')\n"
            "job = j.wait(id, 30)\n"
            "assert (job.state, job.skipped) == ('done', 1), job\n"
            "assert j.log(id)[0].code == 'invalid-name'\n"
            "for bad in (lambda: j.submit('copy', [d + '/' + odd], loc(d)),\n"
            "            lambda: j.submit('copy', [loc(d)], d + '/' + odd),\n"
            "            lambda: j.submit('link', [loc(d)], loc(d), text=odd)):\n"
            "    try:\n"
            "        bad()\n"
            "    except core.EngineError as e:\n"
            "        assert e.code == 'invalid-name', e.code\n"
            "    else:\n"
            "        raise AssertionError('taken')\n"
            "src = engine.ListingSource(loc(d), check_every=None)\n"
            "try:\n"
            "    src.mask = odd\n"
            "except ValueError:\n"
            "    pass\n"
            "else:\n"
            "    raise AssertionError('a mask that cannot be one was taken')\n"
            "assert src.mask is None\n"
            "end = time.monotonic() + 30\n"
            "while src.loading or src.busy:\n"
            "    assert time.monotonic() < end\n"
            "    src.poll() or time.sleep(0.001)\n"
            "assert src.names_matching(odd) == []\n"
            "assert src.index_of(odd) is None\n"
            "src.close()\n"
            "print('same')\n")
        env = dict(os.environ, LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        env.pop("LANG", None)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        p = subprocess.run([sys.executable, "-c", script, REPO, folder], env=env, timeout=120,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = p.stdout.decode("ascii", "replace").split()
        self.assertEqual(p.returncode, 0, p.stderr.decode("ascii", "replace"))
        if out[:1] == ["utf-8"]:
            self.skipTest("this Python has a UTF-8 file system encoding in the C locale too")
        self.assertEqual(out[1:], ["same"], p.stderr)


class Leftovers(JobTree):
    def test_part_files_are_found_and_left(self):
        short = "report.txt" + PART
        long_form = "x" * 200 + "~0123456789abcdef" + PART
        self.file(os.path.join("dst", short), data=b"half")
        self.file(os.path.join("dst", long_form), data=b"half of a long name")
        self.file(os.path.join("dst", "not a part.txt"), data=b"x")
        self.file(os.path.join("dst", PART), data=b"x")         # the ending alone is no part file
        os.mkdir(self.path("dst", "folder" + PART))             # a folder is none either
        os.mkdir(self.path("dst", "below"))
        self.file(os.path.join("dst", "below", "deep" + PART), data=b"deeper")
        before = sorted(os.listdir(self.path("dst")))
        found, complete = self.jobs.leftovers([self.loc("dst")])
        self.assertTrue(complete)
        self.assertEqual(sorted(f[0] for f in found), sorted([self.path("dst", short), self.path("dst", long_form)]))
        self.assertEqual({f[0]: f[1] for f in found}[self.path("dst", short)], 4)
        # below the folders only when asked
        found, complete = self.jobs.leftovers([self.loc("dst")], recursive=True)
        self.assertTrue(complete)
        self.assertEqual(len(found), 3)
        self.assertIn(self.path("dst", "below", "deep" + PART), [f[0] for f in found])
        # a folder that is not there: what is found is named, and it is not complete
        found, complete = self.jobs.leftovers([self.loc("nowhere"), self.loc("dst")])
        self.assertEqual((len(found), complete), (2, False))
        self.assertEqual(self.jobs.leftovers([]), ([], True))
        # nothing was removed, and the search leaves no job behind
        self.assertEqual(sorted(os.listdir(self.path("dst"))), before)
        self.assertEqual([job for job in self.jobs.all() if job.kind == "parts"], [])
        # the start: a folder that is not there is no part file and no line
        self.assertEqual(main.leftovers([self.loc("nowhere")], self.engine), [])
        self.assertEqual(main.leftovers([self.loc("src")], self.engine), [])
        lines = main.leftovers([self.loc("nowhere"), self.loc("dst")], self.engine)
        self.assertEqual((len(lines), lines[-1]), (4, text.t("cli.leftover.more")))

    def test_a_search_that_is_not_through_in_time_is_given_up(self):
        # a tree the search cannot get through in no time at all
        for i in range(300):
            os.makedirs(self.path("wide", "d%03d" % i, "below"))
        began = time.monotonic()
        found, complete = self.jobs.leftovers([self.loc("wide")], recursive=True, seconds=0.0)
        took = time.monotonic() - began
        self.assertEqual((found, complete), ([], False))
        # the limit is the whole wait: a search that is given up is not waited for
        self.assertLess(took, 1.0)
        self.assertEqual(self.jobs.leftover_search([self.loc("wide")], recursive=True, seconds=0.0), ([], False, False))
        # the start says that it did not look everywhere, also when nothing
        # was found; a folder that could not be read is no such line
        for answer, lines in ((([], False, False), [text.t("cli.leftover.incomplete")]), (([], False, True), []),
                              (([], True, True), [])):
            with mock.patch.object(jobs.Jobs, "leftover_search", return_value=answer):
                self.assertEqual(main.leftovers([self.loc("wide")], self.engine), lines, answer)
        # the two searches end by themselves and are dropped then
        end = time.monotonic() + support.LIMIT
        while [job for job in self.jobs.all() if job.kind == "parts"]:
            self.assertLess(time.monotonic(), end, self.jobs.all())
            time.sleep(0.002)
        self.assertTrue(idle())
        # with the time it needs the same search gets through
        self.assertEqual(self.jobs.leftovers([self.loc("wide")], recursive=True, seconds=support.LIMIT),
                         ([], True))

    def test_a_job_that_is_forgotten_before_its_end_goes_at_its_end(self):
        j = self.jobs
        self.file(os.path.join("dst", "a.txt"), data=b"old")
        id = j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"))
        self.asked(id)
        # not dropped while it waits
        self.assertFalse(j.forget(id))
        self.assertEqual(j.get(id).state, "waiting")
        self.assertTrue(j.cancel(id))
        end = time.monotonic() + support.LIMIT
        while j.get(id) is not None:
            self.assertLess(time.monotonic(), end, j.get(id))
            time.sleep(0.002)
        self.assertNotIn(id, [job.id for job in j.all()])
        self.assertEqual(self.read("dst", "a.txt"), b"old")

    def test_the_start_names_what_a_copy_left(self):
        odd = "re\u202eport" + PART                         # a name that turns the reading direction
        self.file(os.path.join("dst", "report.txt" + PART), data=b"half")
        self.file(os.path.join("dst", odd), data=b"x")
        code, out, err = run(self.path("dst"), self.path("src"))
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(len(lines), 4, out)
        self.assertIn("nothing is removed", lines[1])
        self.assertEqual(sorted(lines[2:]), sorted([
            "  %s  (part of a copy, 4 bytes)" % self.path("dst", "report.txt" + PART),
            "  %s  (part of a copy, 1 bytes)" % self.path("dst", "re\\u202eport" + PART)]))
        self.assertNotIn("\u202e", out)
        self.assertEqual(sorted(os.listdir(self.path("dst"))), sorted(["report.txt" + PART, odd]))
        # a folder without part files: the one line as before
        code, out, err = run(self.path("src"))
        self.assertEqual((code, err, len(out.splitlines())), (0, "", 1))

    def test_what_a_replace_left_is_named_with_what_it_is(self):
        # a replace that was killed half way: what had the name stands
        # beside it under another one, or what should have taken it does
        old = "report.txt~0123456789abcdef.connav-old"
        new = "folder~00000000deadbeef.connav-new"
        self.file(os.path.join("dst", old), data=b"what was there")
        os.mkdir(self.path("dst", new))
        self.file(os.path.join("dst", "half" + PART), data=b"half")
        # names that only look like it
        for name in ("plain.connav-old", "x~0123456789ABCDEF.connav-old", "x~123.connav-new"):
            self.file(os.path.join("dst", name), data=b"x")
        before = sorted(os.listdir(self.path("dst")))
        found, complete = self.jobs.leftovers([self.loc("dst")])
        self.assertTrue(complete)
        self.assertEqual(sorted((os.path.basename(f[0]), f[1], f[3]) for f in found),
                         [(new, None, "new"), ("half" + PART, 4, "part"), (old, 14, "old")])
        self.assertEqual({f[3] for f in found}, set(jobs.LEFTOVER_FORMS))
        for f in found:
            self.assertIsInstance(f[2], int)
        # the start says which is which
        lines = main.leftovers([self.loc("dst")], self.engine)
        self.assertEqual(lines[0], text.t("cli.leftover"))
        def when(name):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.stat(self.path("dst", name)).st_mtime_ns // 10 ** 9))
        self.assertEqual(sorted(lines[1:]), sorted([
            text.t("cli.leftover.part", path=self.path("dst", "half" + PART), size=4),
            text.t("cli.leftover.old", path=self.path("dst", old), size=14, time=when(old)),
            text.t("cli.leftover.new.folder", path=self.path("dst", new), time=when(new))]))
        self.assertIn("what had the name", text.t("cli.leftover.old", path="p", size=0, time=""))
        self.assertEqual([main._when(ns) for ns in (None, 10 ** 40)], ["?", "?"])
        # a form a later engine may name is a line all the same
        with mock.patch.object(jobs.Jobs, "leftover_search", return_value=([("p", 1, 2, "other")], True, True)):
            self.assertEqual(len(main.leftovers([self.loc("dst")], self.engine)), 2)
        self.assertEqual(sorted(os.listdir(self.path("dst"))), before)


class Skipped(JobTree):
    def test_what_an_answer_leaves_out_has_a_line_in_the_log(self):
        j = self.jobs
        for name in ("a.txt", "b b.txt"):
            with open(self.path("dst", name), "wb") as f:
                f.write(b"there")
        sources = [self.loc("src", "a.txt"), self.loc("src", "b b.txt")]
        # the option in place of a caller
        job = self.end(j.submit("copy", sources, self.loc("dst"), exists="skip"))
        self.assertEqual((job.state, job.errors, job.skipped, job.log_lines), ("done", 0, 2, 2))
        self.assertEqual([(line.code, line.path) for line in j.log(job.id)],
                         [("skipped", self.path("src", "a.txt")), ("skipped", self.path("src", "b b.txt"))])
        self.assertEqual([(line.kind, line.number) for line in j.log(job.id)], [("left-out", 0), ("left-out", 1)])
        self.assertEqual((job.log_written, job.log_kept), ((0, 2, 0), (0, 2, 0)))
        # an answer, and an answer for all
        for for_all in (False, True):
            id = j.submit("copy", sources, self.loc("dst"))
            asked = 0
            while True:
                job = j.wait(id, support.LIMIT)
                if job.question is None:
                    break
                asked += 1
                self.assertEqual(job.question.kind, "exists")
                self.assertTrue(j.answer(id, job.question.id, "skip", for_all))
            self.assertEqual(asked, 1 if for_all else 2)
            self.assertEqual((job.state, job.errors, job.skipped), ("done", 0, 2))
            self.assertEqual([line.code for line in j.log(id)], ["skipped", "skipped"])
        self.assertEqual(self.read("dst", "a.txt"), b"there")
        # what was written has no line
        job = self.end(j.submit("copy", sources, self.loc("dst"), exists="overwrite"))
        self.assertEqual((job.skipped, job.log_lines, j.log(job.id)), (0, 0, []))

    def test_what_is_left_out_pushes_no_error_out_of_the_log(self):
        # a copy over 650 names that are there, with one source that
        # fails: the log keeps the last 500 lines of each kind, so the
        # error is still in it, with its kind and its number
        j = self.jobs
        many = 650
        os.mkdir(self.path("many"))
        os.makedirs(self.path("dst", "many"))
        for i in range(many):
            for at in (self.path("many", "f%04d" % i), self.path("dst", "many", "f%04d" % i)):
                open(at, "wb").close()
        job = self.end(j.submit("copy", [self.loc("none"), self.loc("many")], self.loc("dst"),
                                exists="skip", errors="skip"))
        self.assertEqual((job.state, job.errors, job.skipped, job.log_lines), ("done", 1, many, many + 1))
        self.assertEqual((job.log_written, job.log_kept), ((1, many, 0), (1, 500, 0)))
        kept = j.log(job.id, 0, 10 ** 6)
        self.assertEqual(len(kept), 501)
        first = kept[0]
        self.assertEqual((first.code, first.path, first.kind, first.number), ("not-found", self.path("none"), "error", 0))
        self.assertEqual({(line.code, line.kind) for line in kept[1:]}, {("skipped", "left-out")})
        self.assertEqual([line.number for line in kept[1:]], list(range(many + 1 - 500, many + 1)))
        # read on from a line that is still kept
        self.assertEqual(j.log(job.id, many - 2, 10), kept[-3:])
        # the row as the binding gives it
        row = j.core.job_log(j.engine, job.id, 0, 1)[0]
        self.assertEqual((len(row), row[4], row[5], row[6]), (8, "error", 0, None))

    @unittest.skipUnless(WINDOWS, "a part of a file is locked the way of Windows")
    def test_a_file_that_cannot_be_read_stays_in_a_log_full_of_skips(self):
        # a folder with one file another program holds, and 650 files the
        # destination has: the one error is not pushed out by the skips
        import msvcrt
        j = self.jobs
        many = 650
        os.makedirs(self.path("s9", "many"))
        os.makedirs(self.path("d9", "s9", "many"))
        for i in range(many):
            for at in (self.path("s9", "many", "f%04d" % i), self.path("d9", "s9", "many", "f%04d" % i)):
                open(at, "wb").close()
        with open(self.path("s9", "a-locked"), "wb") as f:
            f.write(b"x" * 100)
        held = open(self.path("s9", "a-locked"), "r+b")
        try:
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 100)
            job = self.end(j.submit("copy", [self.loc("s9")], self.loc("d9"), exists="skip", errors="skip"))
        finally:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 100)
            held.close()
        self.assertEqual((job.state, job.errors, job.skipped, job.log_lines), ("done", 1, many, many + 1))
        self.assertEqual((job.log_written, job.log_kept), ((1, many, 0), (1, 500, 0)))
        kept = j.log(job.id, 0, 100000)
        self.assertEqual(len(kept), 501)
        errors = [line for line in kept if line.kind == "error"]
        self.assertEqual([line.path for line in errors], [self.path("s9", "a-locked")])
        self.assertNotEqual(errors[0].code, "skipped")
        # the numbers say where each line was among all the job wrote
        numbers = [line.number for line in kept]
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertEqual(sorted(set(range(many + 1)) - set(numbers)),
                         [n for n in range(many + 1) if n != errors[0].number][:many - 500])


class JobHygiene(JobTree):
    def test_two_hundred_jobs_leave_no_thread_and_no_handle(self):
        j = self.jobs
        gc.collect()

        def run(n):
            # (two jobs that write one target at the same time: the second is told "busy")
            # (and the engine keeps 64 ended jobs: with more at once one can be gone unread)
            for part in range(0, n, 40):
                ids = [j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), exists="overwrite",
                                name="a%d.txt" % i) for i in range(min(40, n - part))]
                for id in ids:
                    self.assertEqual(self.end(id).state, "done")
        run(20)                                             # what the first jobs load stays loaded
        self.assertTrue(idle())
        before = support.handles()
        run(200)
        self.assertTrue(idle(), "an engine thread stays")
        self.assertEqual(core.Engine.threads(), 0)
        gc.collect()
        self.assertLessEqual(support.handles(), before + 4)
        # the list of ended jobs stays short, and so does what waits to be polled
        self.assertLessEqual(len(j.all()), 64)
        self.assertLessEqual(len(self.engine.poll()), 220 * 6)
        self.assertEqual(self.engine.poll(), [])
        self.assertFalse(self.engine.busy())
        self.assertEqual(self.read("dst", "a7.txt"), self.data["a.txt"])
        self.assertEqual(len(os.listdir(self.path("dst"))), 40)
        self.assertEqual(self.parts("dst"), [])

    def test_two_jobs_never_write_one_file_at_the_same_time(self):
        j = self.jobs
        self.big("big")
        # the first job is stopped while it holds the file it writes
        first = j.submit("copy", [self.loc("big")], self.loc("dst"), chunk=4096)
        self.paused_inside(first, BIG)
        second = j.submit("copy", [self.loc("big")], self.loc("dst"), exists="overwrite")
        job = self.asked(second)
        self.assertEqual((job.question.kind, job.question.code), ("error", "busy"))
        self.assertTrue(j.cancel(first))
        self.assertEqual(self.end(first).state, "cancelled")
        self.assertTrue(j.answer(second, job.question.id, "retry"))
        self.assertEqual(self.end(second).state, "done")
        self.assertEqual(os.listdir(self.path("dst")), ["big"])
        self.assertEqual(os.path.getsize(self.path("dst", "big")), BIG)

    def test_a_job_nobody_polls_fills_no_queue(self):
        j = self.jobs
        self.engine.poll()
        self.big("big")
        id = j.submit("copy", [self.loc("big")], self.loc("dst"), chunk=4096)
        end = time.monotonic() + support.LIMIT
        while core.Engine.threads():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)                                # nobody reads the numbers, nobody polls
        events = [e for e in self.engine.poll() if e[1] == id]
        self.assertEqual([e[3] for e in events if e[2] == "state"], ["queued", "running", "done"])
        self.assertEqual(len([e for e in events if e[2] == "progress"]), 1)
        self.assertEqual(j.get(id).bytes_done, BIG)

    def test_the_loop_is_not_held_up_by_a_job(self):
        j = self.jobs
        self.big("big", 128 << 20)
        id = j.submit("copy", [self.loc("big")], self.loc("dst"))
        longest, looks = 0.0, 0
        while True:
            began = time.perf_counter()
            self.engine.poll()
            job = j.get(id)
            longest = max(longest, time.perf_counter() - began)
            looks += 1
            if job.ended:
                break
            time.sleep(0.001)
        self.assertEqual(job.state, "done")
        self.assertLess(longest, 0.25, "a look took %.3f s" % longest)

    def test_the_process_ends_while_a_job_runs(self):
        script = (
            "import os, sys, time\n"
            "sys.path.insert(0, %r)\n"
            "from apps.connav.core import engine, jobs\n"
            "core = engine.load()\n"
            "j = jobs.Jobs()\n"
            "d = %r\n"
            "id = j.submit('copy', [core.loc_local(os.path.join(d, 'big'))], core.loc_local(os.path.join(d, 'dst')), chunk=4096)\n"
            "# stopped in the middle of the file, and let go right before the end\n"
            "j.pause(id)\n"
            "while True:\n"
            "    job = j.get(id)\n"
            "    if job.state == 'paused':\n"
            "        if job.bytes_done:\n"
            "            break\n"
            "        j.resume(id)\n"
            "        while j.get(id).state == 'paused':\n"
            "            time.sleep(0.001)\n"
            "        j.pause(id)\n"
            "    assert not job.ended, job\n"
            "    time.sleep(0.001)\n"
            "assert job.bytes_done < %d, job\n"
            "assert core.Engine.threads() > 0\n"
            "print('bye')\n"
            "sys.stdout.flush()\n"
            "j.resume(id)\n"
            "%s\n")
        size = 256 << 20
        self.big("big", size)
        for ending, code in (("", 0), ("sys.exit(3)", 3), ("del j", 0), ("os._exit(5)", 5)):
            began = time.monotonic()
            p = subprocess.run([sys.executable, "-c", script % (REPO, self.dir, size, ending)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            self.assertEqual(p.stdout.strip(), b"bye", p.stderr)
            self.assertEqual(p.stderr, b"", ending)
            self.assertEqual(p.returncode, code, ending)
            self.assertLess(time.monotonic() - began, 60.0)
            # the file was not complete, so it is not there; its part file may be
            left = os.listdir(self.path("dst"))
            self.assertNotIn("big", left, ending)
            self.assertLessEqual(len(left), 1, left)
            if ending.startswith("os._exit"):
                # a process that is killed leaves the part file, and the next start finds it
                self.assertEqual(left, ["big" + PART])
            found, complete = self.jobs.leftovers([self.loc("dst")])
            self.assertEqual(([os.path.basename(f[0]) for f in found], complete), (left, True))
            for name in left:
                os.remove(self.path("dst", name))
            self.assertEqual(os.path.getsize(self.path("big")), size)


class PartNames(JobTree):
    """What has the name of a part file is never the job's to remove."""

    def test_something_at_the_part_name_holds_no_copy_up(self):
        j = self.jobs
        # a folder has the name
        os.makedirs(self.path("dst", "a.txt" + PART, "keep"))
        job = self.end(j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst")))
        self.assertEqual((job.state, job.files_done, job.errors), ("done", 1, 0), j.log(job.id))
        self.assertEqual(self.read("dst", "a.txt"), self.data["a.txt"])
        self.assertTrue(os.path.isdir(self.path("dst", "a.txt" + PART, "keep")))
        # a file another program holds open has it
        self.file(os.path.join("dst", "b b.txt" + PART), data=b"theirs")
        with open(self.path("dst", "b b.txt" + PART), "r+b"):
            job = self.end(j.submit("copy", [self.loc("src", "b b.txt")], self.loc("dst")))
        self.assertEqual((job.state, job.files_done, job.errors), ("done", 1, 0), j.log(job.id))
        self.assertEqual(self.read("dst", "b b.txt"), b"beta")
        self.assertEqual(self.read("dst", "b b.txt" + PART), b"theirs")
        # a link has it: nothing is written through the link
        self.file("victim", data=b"precious")
        if self.link(self.path("victim"), os.path.join("dst", "z.txt" + PART)):
            job = self.end(j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), name="z.txt"))
            self.assertEqual((job.state, job.files_done, job.errors), ("done", 1, 0), j.log(job.id))
            self.assertEqual(self.read("dst", "z.txt"), self.data["a.txt"])
            self.assertEqual(self.read("victim"), b"precious")
            self.assertTrue(os.path.islink(self.path("dst", "z.txt" + PART)))
        # the source tree itself holds a folder of that name beside the file
        os.makedirs(self.path("tree", "a.txt" + PART, "inner"))
        self.file(os.path.join("tree", "a.txt"), data=b"a")
        self.file(os.path.join("tree", "a.txt" + PART, "inner", "f"), data=b"f")
        os.mkdir(self.path("dst2"))
        job = self.end(j.submit("copy", [self.loc("tree")], self.loc("dst2")))
        self.assertEqual((job.state, job.files_done, job.errors), ("done", 2, 0), j.log(job.id))
        self.assertEqual(self.tree("dst2", "tree"), self.tree("tree"))
        # no part file of a job stays
        self.assertEqual([p for p in self.parts("dst") + self.parts("dst2") if "~" in os.path.basename(p)], [])

    def pair(self, *where):
        """A folder with ``a.txt`` and a file of the user's that is called
        ``a.txt.connav-part``."""
        os.makedirs(self.path(*where))
        for name, data in (("a.txt" + PART, b"p" * 42), ("a.txt", b"alpha")):
            with open(self.path(*(where + (name,))), "wb") as f:
                f.write(data)

    def both(self, *where):
        self.assertEqual(sorted(os.listdir(self.path(*where))), ["a.txt", "a.txt" + PART])
        self.assertEqual(self.read(*(where + ("a.txt",))), b"alpha")
        self.assertEqual(self.read(*(where + ("a.txt" + PART,))), b"p" * 42)

    def test_a_file_that_is_called_like_a_part_file_is_copied_and_moved_like_any_file(self):
        j = self.jobs
        # a copy of the folder, and of the two files in both orders
        self.pair("pair")
        job = self.end(j.submit("copy", [self.loc("pair")], self.loc("dst")))
        self.assertEqual((job.state, job.files_done, job.errors, job.skipped), ("done", 2, 0, 0))
        self.both("dst", "pair")
        self.both("pair")
        for n, order in enumerate((("a.txt" + PART, "a.txt"), ("a.txt", "a.txt" + PART))):
            os.mkdir(self.path("copied%d" % n))
            job = self.end(j.submit("copy", [self.loc("pair", name) for name in order], self.loc("copied%d" % n)))
            self.assertEqual((job.state, job.files_done, job.errors), ("done", 2, 0))
            self.both("copied%d" % n)
        # a move
        os.mkdir(self.path("moved"))
        job = self.end(j.submit("move", [self.loc("pair", "a.txt" + PART), self.loc("pair", "a.txt")], self.loc("moved")))
        self.assertEqual((job.state, job.files_done, job.errors), ("done", 2, 0))
        self.both("moved")
        self.assertEqual(os.listdir(self.path("pair")), [])
        # a file of that name in the destination stays when its neighbour is written
        os.mkdir(self.path("there"))
        self.file(os.path.join("there", "a.txt" + PART), data=b"theirs")
        job = self.end(j.submit("copy", [self.loc("moved", "a.txt")], self.loc("there")))
        self.assertEqual((job.state, job.errors), ("done", 0))
        self.assertEqual(sorted(os.listdir(self.path("there"))), ["a.txt", "a.txt" + PART])
        self.assertEqual(self.read("there", "a.txt" + PART), b"theirs")
        # the search for what copies left names it (it cannot tell), and removes nothing
        found, complete = j.leftovers([self.loc("there")])
        self.assertEqual(([f[0] for f in found], complete), ([self.path("there", "a.txt" + PART)], True))
        self.assertEqual(self.read("there", "a.txt" + PART), b"theirs")

    def test_a_move_to_another_volume_keeps_a_file_that_is_called_like_a_part_file(self):
        other = second_volume(self.dir)
        if other is None:
            self.skipTest("no second volume to move to (the engine's own tests move between two providers)")
        far = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-", dir=other))
        self.addCleanup(shutil.rmtree, far, True)
        j = self.jobs
        for n, order in enumerate((("a.txt" + PART, "a.txt"), ("a.txt", "a.txt" + PART))):
            self.pair("src%d" % n)
            dst = os.path.join(far, "dst%d" % n)
            os.mkdir(dst)
            job = self.end(j.submit("move", [self.loc("src%d" % n, name) for name in order], core.loc_local(dst)))
            self.assertEqual((job.state, job.files_done, job.errors, job.skipped), ("done", 2, 0, 0), j.log(job.id))
            self.assertEqual(os.listdir(self.path("src%d" % n)), [])
            self.assertEqual(sorted(os.listdir(dst)), ["a.txt", "a.txt" + PART])
            with open(os.path.join(dst, "a.txt" + PART), "rb") as f:
                self.assertEqual(f.read(), b"p" * 42)
            with open(os.path.join(dst, "a.txt"), "rb") as f:
                self.assertEqual(f.read(), b"alpha")


class Links(JobTree):
    def outside(self):
        os.makedirs(self.path("outside", "deep"))
        self.file(os.path.join("outside", "o1"), data=b"one")
        self.file(os.path.join("outside", "deep", "o2"), data=b"two")

    def untouched(self):
        self.assertEqual(self.tree("outside"), ["deep", "deep/o2", "o1"])
        self.assertEqual((self.read("outside", "o1"), self.read("outside", "deep", "o2")), (b"one", b"two"))

    def is_link(self, *where):
        full = self.path(*where)
        return is_link(full)

    def test_a_move_never_follows_a_link(self):
        j = self.jobs
        self.outside()
        # the option is for a copy: no other job takes it
        for kind, dest in (("move", self.loc("dst")), ("delete", None), ("size", None), ("attrs", None)):
            with self.assertRaises(core.EngineError) as e:
                j.submit(kind, [self.loc("src")], dest, follow_links=True)
            self.assertEqual(e.exception.code, "invalid-argument", kind)
        # a link to a folder outside the source, and the same folders in the
        # destination already: the move merges, and moves the link as a link
        self.folder_link("outside", os.path.join("src", "sub", "l"))
        os.makedirs(self.path("dst", "src", "sub"))
        job = self.end(j.submit("move", [self.loc("src")], self.loc("dst"), exists="overwrite"))
        self.assertEqual((job.state, job.errors, job.skipped), ("done", 0, 0), j.log(job.id))
        self.untouched()
        self.assertTrue(self.is_link("dst", "src", "sub", "l"))
        self.assertFalse(os.path.exists(self.path("src")))
        # a folder of the link's name is there: nothing goes through the link
        os.makedirs(self.path("src2", "sub"))
        self.folder_link("outside", os.path.join("src2", "sub", "l"))
        os.makedirs(self.path("dst2", "src2", "sub", "l"))
        job = self.end(j.submit("move", [self.loc("src2")], self.loc("dst2"), exists="overwrite"))
        self.assertEqual((job.state, job.skipped), ("done", 1), j.log(job.id))
        self.assertEqual([line.code for line in j.log(job.id)], ["folder-in-the-way"])
        self.untouched()
        self.assertEqual(os.listdir(self.path("dst2", "src2", "sub", "l")), [])
        self.assertTrue(self.is_link("src2", "sub", "l"))
        # a delete of the tree takes the link and not what it leads to
        job = self.end(j.submit("delete", [self.loc("src2")], trash=False))
        self.assertEqual((job.state, job.errors), ("done", 0))
        self.untouched()

    def test_attributes_with_follow_enter_nothing_through_a_link(self):
        j = self.jobs
        self.outside()
        self.folder_link("outside", "l")
        self.folder_link("outside", os.path.join("src", "sub", "inner"))
        old, new = 1_400_000_000_000_000_000, 1_600_000_000_000_000_000
        inside = (self.path("outside", "o1"), self.path("outside", "deep"), self.path("outside", "deep", "o2"))
        for full in inside:
            os.utime(full, ns=(old, old))
        for sources in ([self.loc("l")], [self.loc("src")]):
            for follow in (False, True):
                job = self.end(j.submit("attrs", sources, mtime_ns=new, recursive=True, follow=follow))
                self.assertEqual((job.state, job.errors), ("done", 0), j.log(job.id))
                self.assertEqual([os.stat(full).st_mtime_ns for full in inside], [old] * 3, (sources, follow))
        self.assertEqual(os.stat(self.path("src", "a.txt")).st_mtime_ns, new)
        # with ``follow`` the folder a source link leads to was set, itself
        self.assertEqual(os.stat(self.path("outside")).st_mtime_ns, new)

    def test_a_link_takes_the_place_of_a_file_and_never_of_a_folder(self):
        j = self.jobs
        self.outside()
        os.mkdir(self.path("links"))
        self.folder_link("outside", os.path.join("links", "lx"))
        # a file has the name: the link takes its place
        self.file(os.path.join("dst", "lx"), data=b"old file")
        job = self.end(j.submit("copy", [self.loc("links", "lx")], self.loc("dst"), exists="overwrite"))
        self.assertEqual((job.state, job.errors, job.files_done), ("done", 0, 1), j.log(job.id))
        self.assertTrue(self.is_link("dst", "lx"))
        self.assertEqual(sorted(os.listdir(self.path("dst"))), ["lx"])
        self.untouched()
        # a folder has the name, empty or not: it stays, whatever the option says
        for n, inner in enumerate(((), ("keep",))):
            dst = "folders%d" % n
            os.makedirs(self.path(dst, "lx", *inner))
            for policy in ("overwrite", "newer", "append", "resume"):
                # a link, and a file under the same name
                for source in (self.loc("links", "lx"), self.loc("src", "a.txt")):
                    id = j.submit("copy", [source], self.loc(dst), exists=policy, name="lx")
                    job = self.end(id)
                    self.assertEqual((job.state, job.errors, job.skipped, job.files_done), ("done", 0, 1, 0),
                                     (policy, source))
                    self.assertEqual([line.code for line in j.log(id)], ["folder-in-the-way"])
                    self.assertEqual(os.listdir(self.path(dst, "lx")), list(inner))
                    self.assertFalse(self.is_link(dst, "lx"))
        # asked: the question has its own code, and "overwrite" changes nothing
        id = j.submit("move", [self.loc("src", "a.txt")], self.loc("folders1"), name="lx")
        q = self.asked(id).question
        self.assertEqual((q.kind, q.code, q.path), ("exists", "folder-in-the-way", self.path("folders1", "lx")))
        self.assertIn(self.path("folders1", "lx"), jobs.question_text(q))
        self.assertTrue(j.answer(id, q.id, "overwrite"))
        job = self.end(id)
        self.assertEqual((job.state, job.skipped), ("done", 1))
        self.assertEqual(os.listdir(self.path("folders1", "lx")), ["keep"])
        self.assertEqual(self.read("src", "a.txt"), self.data["a.txt"])
        self.assertEqual(jobs.log_text(j.log(id)[0]), text.error("folder-in-the-way", self.path("folders1", "lx")))
        self.untouched()


class Twins(JobTree):
    def sources(self):
        made = []
        for folder, data in (("one", b"first"), ("two", b"second"), ("three", b"third")):
            os.makedirs(self.path(folder), exist_ok=True)
            self.file(os.path.join(folder, "t.txt"), data=data)
            made.append(self.loc(folder, "t.txt"))
        return made

    def test_two_sources_of_one_name_never_write_over_each_other_unasked(self):
        j = self.jobs
        # an option in place of a caller: the second is left out, with a line
        for policy in ("overwrite", "newer", "append", "resume"):
            dst = "to-" + policy
            os.mkdir(self.path(dst))
            sources = self.sources()[:2]
            os.utime(self.path("two", "t.txt"), ns=(1_700_000_000_000_000_000,) * 2)
            id = j.submit("copy", sources, self.loc(dst), exists=policy)
            job = self.end(id)
            self.assertEqual((job.state, job.files_done, job.skipped), ("done", 1, 1), policy)
            self.assertEqual([line.code for line in j.log(id)], ["twin"])
            self.assertEqual(self.read(dst, "t.txt"), b"first")
        # a move keeps the source that was left out
        os.mkdir(self.path("moved"))
        job = self.end(j.submit("move", self.sources()[:2], self.loc("moved"), exists="overwrite"))
        self.assertEqual((job.state, job.files_done, job.skipped), ("done", 1, 1))
        self.assertEqual(self.read("moved", "t.txt"), b"first")
        self.assertFalse(os.path.exists(self.path("one", "t.txt")))
        self.assertEqual(self.read("two", "t.txt"), b"second")
        # asked: the question says so, and an answer "for all" is not kept for the next
        os.mkdir(self.path("asked"))
        id = j.submit("copy", self.sources(), self.loc("asked"))
        q = self.asked(id).question
        self.assertEqual((q.kind, q.code, q.path, q.other),
                         ("exists", "twin", self.path("asked", "t.txt"), self.path("two", "t.txt")))
        self.assertIn(self.path("two", "t.txt"), jobs.question_text(q))
        self.assertTrue(j.answer(id, q.id, "overwrite", for_all=True))
        q = self.asked(id).question
        self.assertEqual((q.code, q.other), ("twin", self.path("three", "t.txt")))
        self.assertTrue(j.answer(id, q.id, "skip"))
        job = self.end(id)
        self.assertEqual((job.state, job.files_done, job.skipped), ("done", 2, 1))
        self.assertEqual(self.read("asked", "t.txt"), b"second")
        # a file that was there before the job is no twin: the option decides
        job = self.end(j.submit("copy", self.sources()[:1], self.loc("asked"), exists="overwrite"))
        self.assertEqual((job.state, job.files_done, job.skipped), ("done", 1, 0))
        self.assertEqual(self.read("asked", "t.txt"), b"first")

    @unittest.skipUnless(WINDOWS, "a folder that tells A from a beside one that does not: Windows")
    def test_names_that_differ_by_case_only_lose_no_file(self):
        j = self.jobs

        def fresh(name):
            os.mkdir(self.path(name))
            subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", self.path(name), "enable"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            for file, data in (("A.txt", b"upper"), ("a.txt", b"lower")):
                with open(self.path(name, file), "wb") as f:
                    f.write(data)
            return sorted(os.listdir(self.path(name))) == ["A.txt", "a.txt"]

        def contents(*folders):
            found = []
            for folder in folders:
                for name in os.listdir(self.path(*folder)):
                    found.append(self.read(*(folder + (name,))))
            return sorted(found)

        if not fresh("cs"):
            self.skipTest("this machine makes no folder that tells A from a")
        # a copy into a folder that is blind to case: one file, and a log line
        id = j.submit("copy", [self.loc("cs")], self.loc("dst"), exists="overwrite")
        job = self.end(id)
        self.assertEqual((job.state, job.files_done, job.skipped), ("done", 1, 1), j.log(id))
        self.assertEqual([line.code for line in j.log(id)], ["twin"])
        self.assertEqual(len(os.listdir(self.path("dst", "cs"))), 1)
        # a move, merged into a folder that is there: the file that found
        # its name taken by its twin stays in the source
        self.assertTrue(fresh("cs2"))
        os.makedirs(self.path("moved", "cs2"))
        id = j.submit("move", [self.loc("cs2")], self.loc("moved"), exists="overwrite")
        job = self.end(id)
        self.assertEqual((job.state, job.skipped), ("done", 1), j.log(id))
        self.assertEqual([line.code for line in j.log(id)], ["twin"])
        self.assertEqual(contents(("cs2",), ("moved", "cs2")), [b"lower", b"upper"])
        self.assertEqual((len(os.listdir(self.path("cs2"))), len(os.listdir(self.path("moved", "cs2")))), (1, 1))


class Rules(JobTree):
    def test_values_no_system_can_hold_are_refused(self):
        j = self.jobs
        before = os.stat(self.path("src", "a.txt")).st_mtime_ns
        for options in ({"mtime_ns": 2 ** 100}, {"atime_ns": -(2 ** 100)}, {"mtime_ns": 10 ** 21},
                        {"ctime_ns": -(10 ** 20)}, {"uid": 0xFFFFFFFF}, {"gid": 0xFFFFFFFF}, {"uid": -1},
                        {"gid": 2 ** 32}):
            try:
                id = j.submit("attrs", [self.loc("src", "a.txt")], **options)
            except core.EngineError as e:
                self.assertEqual(e.code, "invalid-argument", options)
            else:
                self.fail("taken: %r, %r" % (options, self.end(id)))
        self.assertEqual(os.stat(self.path("src", "a.txt")).st_mtime_ns, before)

    def test_a_junction_to_a_file_is_refused(self):
        j = self.jobs
        id = j.submit("link", [self.loc("src", "a.txt")], self.loc("dst"), link="junction", errors="skip")
        job = self.end(id)
        self.assertEqual((job.state, job.errors, job.files_done), ("done", 1, 0))
        self.assertEqual([line.code for line in j.log(id)], ["not-a-directory"])
        self.assertEqual(os.listdir(self.path("dst")), [])

    def test_a_source_that_is_gone_is_no_question_about_deleting_for_good(self):
        j = self.jobs
        if not WINDOWS:
            self.skipTest("a delete to the trash of the user who runs the tests: only where it cannot get there")
        id = j.submit("delete", [self.loc("no such entry")])
        q = self.asked(id).question
        self.assertEqual((q.kind, q.code), ("error", "not-found"))
        self.assertNotIn("delete", j.choices(q.kind))
        self.assertTrue(j.answer(id, q.id, "skip"))
        job = self.end(id)
        self.assertEqual((job.state, job.errors), ("done", 1))

    @unittest.skipUnless(WINDOWS, "names that end in a dot or a space are odd on Windows only")
    def test_a_name_that_ends_in_a_dot_or_a_space_is_asked_about(self):
        j = self.jobs
        for bad in ("a.", "b ", "c.."):
            id = j.submit("copy", [self.loc("src", "a.txt")], self.loc("dst"), name=bad)
            q = self.asked(id).question
            self.assertEqual((q.kind, q.code), ("name", "invalid-name"), bad)
            self.assertTrue(j.answer(id, q.id, "skip"))
            self.assertEqual(self.end(id).state, "done")
        self.assertEqual(os.listdir(self.path("dst")), [])
        id = j.submit("mkdir", [self.loc("dst", "new.")], errors="skip")
        self.assertEqual(self.end(id).errors, 1)
        self.assertEqual(os.listdir(self.path("dst")), [])

    def test_a_link_the_engine_makes_reads_back_as_it_was_given(self):
        j = self.jobs
        support.own_home(self, self.dir)
        os.mkdir(self.path("target"))
        made = [("junction", "j")] if WINDOWS else []
        if self.link(self.path("target"), "probe", isdir=True):
            os.remove(self.path("probe")) if not WINDOWS else os.rmdir(self.path("probe"))
            made.append(("symbolic", "s"))
        if not made:
            self.skipTest("no link can be made here")
        for kind, name in made:
            id = j.submit("link", [self.loc("target")], self.loc("dst"), link=kind, name=name)
            job = self.end(id)
            self.assertEqual((job.state, job.errors), ("done", 0), j.log(id))
            # it reads back like a link to the same folder that the system's
            # own call made
            if kind == "junction":
                self.folder_link("target", "system-" + name)
            else:
                os.symlink(self.path("target"), self.path("system-" + name), target_is_directory=True)
            self.assertEqual(os.readlink(self.path("dst", name)), os.readlink(self.path("system-" + name)), kind)
            if WINDOWS:
                # the name a link shows (`dir` prints it) is the plain path
                shown = subprocess.run(["cmd", "/d", "/c", "dir", self.path("dst")], stdout=subprocess.PIPE,
                                       timeout=60).stdout.decode("mbcs", "replace")
                self.assertIn("%s [%s]" % (name, self.path("target")), shown, kind)
            else:
                self.assertEqual(os.readlink(self.path("dst", name)), self.path("target"))
            # and a copy of the link is the same link
            os.mkdir(self.path("copy-" + name))
            job = self.end(j.submit("copy", [self.loc("dst", name)], self.loc("copy-" + name)))
            self.assertEqual((job.state, job.errors), ("done", 0))
            self.assertEqual(os.readlink(self.path("copy-" + name, name)), os.readlink(self.path("dst", name)), kind)


class Hardening(JobTree):
    def test_a_move_to_another_volume_keeps_a_source_that_was_saved_meanwhile(self):
        other = second_volume(self.dir)
        if other is None:
            self.skipTest("no second volume to move to (the engine's own tests move between two providers)")
        far = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-", dir=other))
        self.addCleanup(shutil.rmtree, far, True)
        j = self.jobs
        source = self.big("big")
        id = j.submit("move", [self.loc("big")], core.loc_local(far), chunk=4096)
        self.paused_inside(id, BIG)
        # a program saves the file while the move is half way: the new
        # version is written beside it, the old one gets another name, the
        # new one the name
        self.file("big.new", data=b"the version that was saved")
        support.patient(os.rename, source, source + ".bak")
        support.patient(os.rename, source + ".new", source)
        self.assertTrue(j.resume(id))
        job = self.end(id)
        # the copy is what was read; the version that was saved is not removed
        self.assertEqual((job.state, job.errors, job.files_done), ("done", 1, 1), j.log(id))
        self.assertEqual([(line.code, line.path) for line in j.log(id)], [("changed", self.loc("big"))])
        self.assertEqual(self.read("big"), b"the version that was saved")
        self.assertEqual(os.path.getsize(os.path.join(far, "big")), BIG)
        self.assertEqual(os.listdir(far), ["big"])
        self.assertIn(text.t("error.changed"), jobs.log_text(j.log(id)[0]))
        # a file nobody touches goes as ever
        self.file("quiet", data=b"q")
        job = self.end(j.submit("move", [self.loc("quiet")], core.loc_local(far)))
        self.assertEqual((job.state, job.errors), ("done", 0), j.log(job.id))
        self.assertFalse(os.path.exists(self.path("quiet")))

    def test_a_rename_that_changes_the_case_only(self):
        # what F6 with a new spelling of the same name is
        self.file("Probe")
        blind = os.path.exists(self.path("pROBE"))
        os.remove(self.path("Probe"))
        if not blind:
            self.skipTest("this folder tells names apart by their case")
        j = self.jobs
        os.makedirs(self.path("d", "Folder", "inner"))
        self.file(os.path.join("d", "Case.txt"), data=b"file")
        self.folder_link(os.path.join("d", "Folder"), os.path.join("d", "Link"))
        # a file that has a second name in another folder
        self.file(os.path.join("d", "Twice.txt"), data=b"two names")
        os.link(self.path("d", "Twice.txt"), self.path("elsewhere"))
        for old, new in (("Case.txt", "case.TXT"), ("Folder", "FOLDER"), ("Link", "link"), ("Twice.txt", "TWICE.txt")):
            job = self.end(j.submit("move", [self.loc("d", old)], self.loc("d"), name=new))
            self.assertEqual((job.state, job.files_done, job.errors, job.skipped), ("done", 1, 0, 0), (old, j.log(job.id)))
        self.assertEqual(sorted(os.listdir(self.path("d"))), ["FOLDER", "TWICE.txt", "case.TXT", "link"])
        self.assertEqual((self.read("d", "case.TXT"), self.read("d", "TWICE.txt"), self.read("elsewhere")),
                         (b"file", b"two names", b"two names"))
        self.assertTrue(is_link(self.path("d", "link")))
        self.assertEqual(os.listdir(self.path("d", "FOLDER")), ["inner"])


class Told(unittest.TestCase):
    """The log and the counts that belong to it."""

    def test_the_counts_are_those_of_the_lines(self):
        """The job goes on while its log is read."""
        job = jobs.Job(3, "copy", "working", 2, 2, 5, 5, None, 0.0, 0, 0, None, None, 1, 0,
                       (0, 0, 0), (0, 0, 0))
        for ends in (0, 1, 3, 99):
            board, looks = jobs.Jobs.__new__(jobs.Jobs), []

            def get(_id):
                n = min(len(looks), ends)
                return job._replace(log_written=(n, 0, 0))

            def lines(_id):
                n = min(len(looks), ends)
                looks.append(1)             # and the job writes one more
                return ["line"] * n
            board.get, board.whole_log = get, lines
            got, said = board.told(3)
            self.assertLessEqual(len(looks), 5)
            if ends < 5:                    # else it writes faster than it is read
                self.assertEqual(got.log_written[0], len(said))
        board.get = lambda _id: None
        self.assertEqual(board.told(3), (None, []))


class WholeLog(unittest.TestCase):
    def test_a_log_longer_than_one_answer(self):
        """The next part starts behind the last line that came: a number, for
        the engine leaves out lines that it no longer keeps."""
        kinds = ("note", "error", "left-out")
        lines = [("io", "p%d" % n, 0, "", kinds[n % 3], n) for n in range(10) if n != 4]
        asked = []

        def log(_engine, _id, start, limit):
            asked.append(start)
            return [line for line in lines if line[5] >= start][:3]
        with mock.patch.object(core, "job_log", log):
            got = jobs.Jobs().whole_log(1)
        self.assertEqual([line.number for line in got], [1, 7, 2, 5, 8, 0, 3, 6, 9])
        self.assertEqual(asked, [0, 3, 7, 10])


if __name__ == "__main__":
    unittest.main()

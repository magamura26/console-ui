"""ConNAV and real mounts (Linux): what lies in one of another machine is not
searched, not removed and not entered through a link, whatever the table of
mounts said a moment ago.

The mounts are made in a user and mount namespace of a process of the test's
own (``os.fork``, unshare(2), mount(2)): nobody else sees them, they go with
that process, and no program is started. "Another machine" is a FUSE file
system the process serves itself (``Served``): it counts every request, so a
test can say that nothing was asked of it. Skipped where the system lets no
user make such a namespace, or has no ``/dev/fuse``.

    python -m unittest discover -s apps/connav/tests -p test_mounts.py
"""
import ctypes
import json
import os
import select
import signal
import stat
import struct
import sys
import tempfile
import threading
import time
import traceback
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from connav_support import core  # noqa: E402

from apps.connav.core import engine as _engine  # noqa: E402
from apps.connav.core import jobs as _jobs  # noqa: E402
from apps.connav.core import places as _places  # noqa: E402
from apps.connav.core import temp as _temp  # noqa: E402

LIMIT = 90.0                    # seconds for all cases together
MS_NOSUID, MS_NODEV, MS_BIND, MS_MOVE, MS_REC, MS_PRIVATE = 2, 4, 4096, 8192, 16384, 1 << 18
CLONE_NEWNS, CLONE_NEWUSER = 0x20000, 0x10000000
FAR, NEAR = "fuse.sshfs", "fuse"        # the second, from a device: a disk of this machine


def _call(name, *args):
    libc = ctypes.CDLL(None, use_errno=True)
    if getattr(libc, name)(*args) != 0:
        e = ctypes.get_errno()
        raise OSError(e, "%s: %s" % (name, os.strerror(e)))


def _mount(source, target, kind=None, flags=0, data=None):
    text = lambda t: None if t is None else os.fsencode(t)  # noqa: E731
    _call("mount", text(source), text(target), text(kind), ctypes.c_ulong(flags), text(data))


def _own_namespace():
    """This process alone sees what is mounted from here on."""
    uid, gid = os.getuid(), os.getgid()
    _call("unshare", CLONE_NEWUSER | CLONE_NEWNS)
    for name, text in (("setgroups", "deny"), ("uid_map", "%d %d 1" % (uid, uid)), ("gid_map", "%d %d 1" % (gid, gid))):
        with open("/proc/self/" + name, "w") as f:
            f.write(text)
    _mount(None, "/", None, MS_REC | MS_PRIVATE)


class Served(object):
    """A file system of this process, from ``/dev/fuse`` (the protocol:
    linux/fuse.h). ``files``: relative path -> bytes. ``asked``: the names of
    the requests so far, without those the system makes by itself. With
    ``gate`` a request to open a folder waits for that event; ``reached`` says
    that one is waiting."""
    NAMES = {1: "lookup", 3: "getattr", 4: "setattr", 10: "unlink", 11: "rmdir", 14: "open", 15: "read", 27: "opendir",
             28: "readdir", 52: "statx"}

    def __init__(self, files, kind=FAR, source="far:", gate=None):
        self.nodes = {1: (0, "", None)}         # number -> (parent, name, bytes or None)
        for path, data in files.items():
            at = 1
            *folders, name = path.split("/")
            for part, what in [(f, None) for f in folders] + [(name, data)]:
                at = self._find(at, part) or self._add(at, part, what)
        self.kind, self.source = kind, source
        self.gate, self.reached = gate, threading.Event()
        self.asked = []
        self.lock = threading.Lock()

    def _add(self, parent, name, data):
        self.nodes[len(self.nodes) + 1] = (parent, name, data)
        return len(self.nodes)

    def _find(self, parent, name):
        return next((n for n, (up, own, _) in self.nodes.items() if up == parent and own == name), None)

    def names(self):
        """What is in it."""
        def path(n):
            up, name, _ = self.nodes[n]
            return name if up == 1 else path(up) + "/" + name
        return sorted(path(n) for n, node in self.nodes.items() if node[0])

    def mount(self, target):
        fd = os.open("/dev/fuse", os.O_RDWR | os.O_CLOEXEC)
        _mount(self.source, target, self.kind, MS_NOSUID | MS_NODEV,
               "fd=%d,rootmode=40000,user_id=%d,group_id=%d" % (fd, os.getuid(), os.getgid()))
        for _ in range(3):
            threading.Thread(target=self._serve, args=(fd,), daemon=True).start()
        return self

    def _serve(self, fd):
        while True:
            try:
                data = os.read(fd, 1 << 18)
            except OSError as e:
                if e.errno == 2:                # the request was taken back
                    continue
                return                          # it was taken down
            _, op, unique, node = struct.unpack_from("<IIQQ", data)
            if op in (2, 42, 36):               # these have no answer
                continue
            try:
                error, out = self._answer(op, node, data[40:])
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                error, out = 5, b""
            try:
                os.write(fd, struct.pack("<IiQ", 16 + len(out), -error, unique) + out)
            except OSError:
                pass

    def _attr(self, n):
        data = self.nodes[n][2]
        size = len(data or b"")
        mode, links = (stat.S_IFDIR | 0o755, 2) if data is None else (stat.S_IFREG | 0o644, 1)
        return struct.pack("<6Q10I", n, size, 1, 10 ** 9, 10 ** 9, 10 ** 9, 0, 0, 0, mode, links, os.getuid(), os.getgid(), 0, 4096, 0)

    def _answer(self, op, node, body):
        if op == 26:                            # init
            return 0, struct.pack("<4I2H2I2HI", 7, 31, 65536, 0, 12, 9, 65536, 1, 16, 0, 0) + bytes(28)
        if op in self.NAMES:
            with self.lock:
                self.asked.append(self.NAMES[op])
        if op == 27 and self.gate is not None:
            self.reached.set()
            self.gate.wait(LIMIT)
        if op in (14, 27):
            return 0, struct.pack("<QII", 0, 0, 0)
        if op == 17:                            # statfs
            return 0, struct.pack("<5Q4I", 1, 1, 1, 1, 1, 4096, 255, 4096, 0) + bytes(24)
        if op in (18, 25, 29):                  # release, flush
            return 0, b""
        with self.lock:
            if node not in self.nodes:
                return 2, b""
            if op in (1, 10, 11):
                name = os.fsdecode(body.rstrip(b"\0"))
                found = self._find(node, name)
                if found is None:
                    return 2, b""
                if op == 1:
                    return 0, struct.pack("<4Q2I", found, 1, 0, 0, 0, 0) + self._attr(found)
                self.nodes[found] = (0, name, self.nodes[found][2])
                return 0, b""
            if op in (3, 4):
                return 0, struct.pack("<Q2I", 0, 0, 0) + self._attr(node)
            offset, size = struct.unpack_from("<8xQI", body) if op in (15, 28) else (0, 0)
            if op == 15:
                return 0, self.nodes[node][2][offset:offset + size]
            if op == 28:
                out = b""
                for i, (n, (up, name, data)) in enumerate([i for i in self.nodes.items() if i[1][0] == node]):
                    raw = os.fsencode(name)
                    one = struct.pack("<2Q2I", n, i + 1, len(raw), 4 if data is None else 8) + raw
                    if i >= offset:
                        out += one + bytes(-len(one) % 8)
                return 0, out[:size]
        return 38, b""                          # not known here


class Cases(object):
    """The cases, in the process that has the mounts. Each gives what the
    test compares."""

    def __init__(self, top):
        self.top = top
        self.engine = _engine.get()
        self.jobs = _jobs.Jobs(self.engine)

    def at(self, *rel):
        return os.path.join(self.top, *rel)

    def loc(self, *rel):
        return core.loc_local(self.at(*rel))

    def files(self, *rels):
        for rel in rels:
            os.makedirs(os.path.dirname(self.at(rel)), exist_ok=True)
            with open(self.at(rel), "w") as f:
                f.write("needle")

    def tmpfs(self, rel, *files):
        os.makedirs(self.at(rel), exist_ok=True)
        _mount("none", self.at(rel), "tmpfs")
        self.files(*[os.path.join(rel, f) for f in files])

    def far(self, rel, files=("f", "sub/g"), **options):
        os.makedirs(self.at(rel), exist_ok=True)
        return Served(dict.fromkeys(files, b"needle"), **options).mount(self.at(rel))

    def rel(self, location):
        return os.path.relpath(core.loc_path(location), self.top)

    def said(self, id):
        return sorted([self.rel(line.path), line.code, line.reason, line.mounts[0]]
                      for line in self.jobs.log(id, 0, 1000) if line.kind != "note")

    def search(self, rel, **options):
        id = self.jobs.submit("find", [self.loc(rel)], None, contains="needle", **options)
        self.jobs.wait(id, 30)
        return sorted(self.rel(row[0]) for row in self.jobs.results(id)), self.said(id)

    def error(self, call):
        try:
            call()
        except core.EngineError as e:
            return [e.code, e.reason]
        return None

    def away(self, rel):
        location = self.loc(rel)
        return [self.engine.away_reason(location), self.engine.away_reason(location, links=True),
                _places.on_server(self.engine, core, location)]

    # ---- one method for each case ---------------------------------------

    def case_moved_on_top(self):
        """An older mount of another machine moved on top of a newer tmpfs."""
        self.files("mv/f")
        far = self.far("mv-from")
        self.tmpfs("mv/b", "covered")
        _mount(self.at("mv-from"), self.at("mv/b"), None, MS_MOVE)
        os.symlink("mv/b", self.at("mv-link"))
        out = {"search": self.search("mv"),
               "away": self.away("mv/b"), "link": self.away("mv-link"),
               "stat": self.error(lambda: self.engine.stat(self.loc("mv-link/f"))),
               "follow": self.search("mv", follow_links=True),
               "asked": list(far.asked)}
        os.stat(self.at("mv/b/sub"))
        out["counts"] = len(far.asked) > 0
        return out

    def case_moved_below(self):
        """The other way round: the tmpfs is on top, and is searched."""
        self.tmpfs("up-from", "f")
        far = self.far("up/b")
        _mount(self.at("up-from"), self.at("up/b"), None, MS_MOVE)
        return {"search": self.search("up"), "away": self.away("up/b"), "asked": far.asked}

    def case_hidden(self):
        """A tmpfs at a folder that another machine's mount came over."""
        self.tmpfs("hid/sub/x", "f")
        self.files("hid/f")
        far = self.far("hid/sub", ("x/f",))
        panels = _temp.TempPanels(self.engine)
        panels.set(0, [self.loc("hid/sub/x/f")])
        row = panels.refresh(0)
        return {"away": self.away("hid/sub/x"), "search": self.search("hid"), "row": [row.left, row.held, row.rest], "asked": far.asked}

    def case_row_of_a_row(self):
        """A file of the other machine, by its own path, in a panel that was
        filled from a list; then picked there for a second panel."""
        far = self.far("row/far")
        panels = _temp.TempPanels(self.engine)
        panels.set(4, [self.loc("row/far/f")])
        row = core.loc_join(panels.location(4), "f")
        did = panels.add(5, [row], confirmed=True)
        held = panels.refresh(5)
        out = {"added": list(did), "rows": [r.confirmed for r in panels.rows(5)], "refresh": list(held),
               "stat": self.error(lambda: self.engine.stat(core.loc_join(panels.location(5), "f"))), "asked": list(far.asked)}
        panels.confirm(5, ["f"])
        out["then"] = list(panels.refresh(5))
        out["counts"] = "lookup" in far.asked or "getattr" in far.asked
        return out

    def case_beyond(self):
        """A tmpfs in a folder of the other machine: the way there is away."""
        self.far("nest/a", ("loc/covered",))
        self.tmpfs("nest/a/loc", "f")
        return {"away": self.away("nest/a/loc"), "named": self.search("nest/a/loc")}

    def _late(self, name, known, run):
        """A walk that waits in the folder it lists first while the others
        are mounted over: ``run(start)`` gets what starts it."""
        self.files(*["%s/m%02d/here" % (name, i) for i in range(40)])
        first, *others = [e.name for e in os.scandir(self.at(name))]
        if known:
            for other in others:
                _mount("none", self.at(name, other), "tmpfs")
        gate = threading.Event()
        slow = self.far("%s/%s" % (name, first), ("inside",), kind=NEAR, source="/dev/connav-none", gate=gate)
        id = run()
        if not slow.reached.wait(30):
            gate.set()
            return {"reached": False, "job": repr(self.jobs.get(id))}
        done = [o for o in others if not known and not os.path.exists(self.at(name, o, "here"))]
        far = [self.far("%s/%s" % (name, other), ("f",)) for other in others]
        gate.set()
        self.jobs.wait(id, 30)
        return {"reached": True, "before": len(done), "asked": sum((f.asked for f in far), []),
                "whole": all(f.names() == ["f"] for f in far),
                "codes": sorted({tuple(line[1:]) for line in self.said(id)}), "left": len(self.said(id)),
                "found": sorted(self.rel(row[0]).split("/")[-1] for row in self.jobs.results(id) or ()),
                "mounts": sorted(set(os.listdir(self.at(name))) - {first}) == sorted(others)}

    def _late_search(self, name, known):
        return self._late(name, known, lambda: self.jobs.submit("find", [self.loc(name)], None, contains="needle"))

    def _late_delete(self, name, known, **options):
        return self._late(name, known, lambda: self.jobs.submit(
            "delete", [self.loc(name)], None, count=False, errors="skip", **options))

    def case_search_mounts_after_the_start(self):
        return self._late_search("late1", False)

    def case_search_mounts_over_known_ones(self):
        return self._late_search("late2", True)

    def case_delete_mounts_after_the_look(self):
        return self._late_delete("late3", False, trash=False)

    def case_delete_mounts_over_known_ones(self):
        return self._late_delete("late4", True, trash=False)

    def case_delete_after_there_was_no_trash(self):
        with open(self.at(".Trash-%d" % os.getuid()), "w"):     # so that place has none
            pass
        return self._late_delete("late5", True, trash=True, no_trash="delete")

    def case_removing(self):
        """A mount that was there before: named, and taken with the option."""
        self.files("rm/s/f", "rm/other/f")
        far = self.far("rm/s/away")
        out = {}
        for kind, to, options in (("delete", None, {"trash": False}), ("move", self.loc("rm-to"), {})):
            os.makedirs(self.at("rm-to"), exist_ok=True)
            id = self.jobs.submit(kind, [self.loc("rm/s")], to, errors="skip", **options)
            self.jobs.wait(id, 30)
            out[kind] = [self.said(id), os.path.exists(self.at("rm/s/f"))]
        out["whole"] = far.names() == ["f", "sub", "sub/g"]
        id = self.jobs.submit("delete", [self.loc("rm/s")], None, trash=False, errors="skip", mounts=True)
        self.jobs.wait(id, 30)
        out["taken"] = far.names()
        return out

    def case_no_table(self):
        """The table is empty: what is on another device is not known."""
        self.files("blind/s/f", "blind/s/plain/f", "blind/to/f")
        far = self.far("blind/s/away")
        self.tmpfs("blind/s/disk", "f")
        os.symlink("to", self.at("blind/link"))
        os.symlink("s/disk", self.at("blind/link-disk"))
        os.symlink("s/away", self.at("blind/link-away"))
        far.asked.clear()
        self.files("empty")
        with open(self.at("empty"), "w"):
            pass
        table = "/proc/%d/mountinfo" % os.getpid()
        _mount(self.at("empty"), table, None, MS_BIND)
        try:
            with open("/proc/self/mountinfo") as f:
                out = {"empty": f.read() == ""}
            stat_of = lambda rel: self.error(lambda: self.engine.stat(self.loc(rel)))  # noqa: E731
            out.update(away=self.away("blind/s"), search=self.search("blind/s"),
                       links=[stat_of("blind/link/f"), stat_of("blind/link-disk/f"), stat_of("blind/link-away/f")])
            id = self.jobs.submit("delete", [self.loc("blind/s")], None, trash=False, errors="skip")
            self.jobs.wait(id, 30)
            out["delete"] = self.said(id)
            out["left"] = sorted(os.listdir(self.at("blind/s")))
        finally:
            _call("umount2", os.fsencode(table), 2)
        out["whole"] = far.names() == ["f", "sub", "sub/g"]
        return out

    def case_way_that_is_too_long(self):
        """The system goes it, the engine's walk does not: not "here"."""
        far = self.far("long/away")
        many = "./" * 1360
        for i, to in enumerate(("away", "l0", "l1", "l2")):
            os.symlink(many + to, self.at("long", "l%d" % i))
        out = {"away": self.away("long/l3"), "asked": list(far.asked)}
        out["system"] = os.path.isfile(self.at("long/l3/f"))
        return out


def in_a_process(run):
    """What ``run()`` gives, from a process of its own (as JSON), which ends
    with it."""
    inner, outer = os.pipe()
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(inner)
            try:
                found = run()
            except Exception:  # noqa: BLE001
                found = {"error": traceback.format_exc()}
            with os.fdopen(outer, "w") as f:
                json.dump(found, f)
        finally:
            os._exit(0)
    os.close(outer)
    text, until = b"", time.monotonic() + LIMIT
    with os.fdopen(inner, "rb", 0) as f:
        while select.select([f], [], [], max(0.0, until - time.monotonic()))[0]:
            more = f.read(65536)
            if not more:
                break
            text += more
        else:
            os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    if not text:
        raise AssertionError("the process with the mounts gave no answer")
    return json.loads(text)


def _run_cases(top):
    found = {}
    try:
        _own_namespace()
        _mount("none", top, "tmpfs")
        os.mkdir(os.path.join(top, "probe"))
        Served({"f": b""}).mount(os.path.join(top, "probe"))
        os.stat(os.path.join(top, "probe", "f"))
    except OSError as e:
        return {"skip": str(e)}
    cases = Cases(top)
    for name in sorted(n for n in dir(cases) if n.startswith("case_")):
        try:
            found[name[5:]] = getattr(cases, name)()
        except Exception:  # noqa: BLE001
            found[name[5:]] = {"error": traceback.format_exc()}
    return found


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux: other systems have no such mounts for a user")
class RealMounts(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="connav-mounts-")
        cls.addClassCleanup(folder.cleanup)
        cls.found = in_a_process(lambda: _run_cases(os.path.realpath(folder.name)))
        if "skip" in cls.found:
            raise unittest.SkipTest("no mounts for this user: " + cls.found["skip"])

    #: What a walk may ask of the place where another machine's file system
    #: begins: what a listing of the folder above asks, and to be opened.
    LOOKED = {"getattr", "statx"}
    OPENED = LOOKED | {"opendir"}

    def case(self, name):
        found = self.found[name]
        if "error" in found:
            self.fail(found["error"])
        return found

    def test_the_mount_on_top_counts(self):
        found = self.case("moved_on_top")
        left = [["mv/b", "network-link", "server", 0]]
        self.assertEqual(found["search"], [["mv/f"], left])
        self.assertEqual(found["follow"], [["mv/f"], left])
        self.assertEqual(found["away"], ["server", "server", True])
        self.assertEqual(found["link"], [None, "server", True])
        self.assertEqual(found["stat"], ["network-link", "server"])
        self.assertLessEqual(set(found["asked"]), self.LOOKED)
        self.assertTrue(found["counts"], "the server does not count")
        found = self.case("moved_below")
        self.assertEqual((found["search"], found["away"]), ([["up/b/f"], []], [None, None, False]))
        self.assertLessEqual(set(found["asked"]), self.LOOKED)

    def test_a_mount_that_is_covered_does_not_count(self):
        found = self.case("hidden")
        self.assertEqual(found["away"], ["server", "server", True])
        self.assertEqual(found["search"], [["hid/f"], [["hid/sub", "network-link", "server", 0]]])
        self.assertEqual(found["row"], [1, 1, 0])       # it waits for a yes
        self.assertLessEqual(set(found["asked"]), self.LOOKED)

    def test_a_row_that_waits_is_not_looked_up_in_a_second_panel(self):
        found = self.case("row_of_a_row")
        self.assertEqual((found["added"], found["rows"]), ([1, 0, 0, ["f"]], [False]))
        self.assertEqual(found["refresh"], [1, 0, 1, 0, 0])
        self.assertEqual((found["stat"], found["asked"]), (["network-link", "server"], []))
        self.assertEqual((found["then"], found["counts"]), ([1, 0, 0, 0, 0], True))

    def test_the_way_through_another_machine_counts(self):
        found = self.case("beyond")
        self.assertEqual(found["away"], ["server", "server", True])
        self.assertEqual(found["named"], [["nest/a/loc/f"], []])        # the user named it

    def test_mounts_that_come_during_a_search(self):
        for name in ("search_mounts_after_the_start", "search_mounts_over_known_ones"):
            with self.subTest(name):
                found = self.case(name)
                self.assertTrue(found["reached"], found)
                self.assertEqual((found["codes"], found["left"]), ([["network-link", "server", 0]], 39))
                self.assertLessEqual(set(found["asked"]), self.OPENED)
                self.assertEqual(found["found"], ["inside"])

    def test_mounts_that_come_during_a_delete_are_not_emptied(self):
        for name in ("delete_mounts_after_the_look", "delete_mounts_over_known_ones", "delete_after_there_was_no_trash"):
            with self.subTest(name):
                found = self.case(name)
                self.assertTrue(found["reached"], found)
                self.assertTrue(found["whole"] and found["mounts"], found)
                # (the folder the job waited in is empty now, and a mount)
                self.assertEqual((found["codes"], found["left"]), ([["busy", None, 0], ["mount-inside", None, 1]], 40))
                self.assertLessEqual(set(found["asked"]), self.OPENED)

    def test_a_mount_in_what_goes_away(self):
        found = self.case("removing")
        kept = [[["rm/s", "mount-inside", None, 1]], True]
        self.assertEqual((found["delete"], found["move"], found["whole"]), (kept, kept, True))
        self.assertEqual(found["taken"], [])

    def test_a_table_that_cannot_be_read(self):
        found = self.case("no_table")
        self.assertTrue(found["empty"])
        self.assertEqual(found["away"], ["unknown", "unknown", True])
        self.assertEqual(found["search"], [["blind/s/f", "blind/s/plain/f"], [
            ["blind/s/away", "network-link", "unknown", 0], ["blind/s/disk", "network-link", "unknown", 0]]])
        self.assertEqual(found["links"], [None, ["network-link", "unknown"], ["network-link", "unknown"]])
        self.assertEqual(found["delete"], [["blind/s/away", "mount-inside", "unknown", 0], ["blind/s/disk", "mount-inside", "unknown", 0]])
        self.assertEqual((found["left"], found["whole"]), (["away", "disk"], True))

    def test_a_way_the_walk_does_not_go_to_its_end(self):
        found = self.case("way_that_is_too_long")
        self.assertEqual((found["away"], found["asked"], found["system"]), ([None, "unknown", True], [], True))


if __name__ == "__main__":
    unittest.main()

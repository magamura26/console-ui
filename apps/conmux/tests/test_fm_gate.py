"""F8.1, the file manager gate, end to end on Linux: the real daemon, the
real PTY host and job host, headless real clients (``tests/mvp_client.py``:
``conmux.cli.main`` drawing to a pipe), jobs started from the panels with
F5 / F6 as a user would.

One scenario tells the whole story (``Story``); each part is also a test
of its own (``Parts``), so a failure names its part:

1. copy ext4 -> ext4 and ext4 -> 9p (``/mnt/c``, ``/mnt/d`` on WSL: a
   directory of the test's own under the checkout when it lies on 9p, or
   under ``$CONMUX_TEST_9P``; the leg is skipped where there is none) of a
   large file and 2 000 small files, started with F5; sources and targets
   equal by sha256. 200 MB in the default suite, 2 GiB with
   ``CONMUX_TEST_BIG=1`` (the plan's size);
2. a copy under a bandwidth limit runs while the client ends the way a
   dropped SSH link ends it (SIGHUP, its terminal closed); a new client
   process attaches: both panels (paths, cursor names, selection, sort,
   view), a viewer at its offset and an editor with unsaved text (text,
   cursor, undo depth) are as they were, the job went on meanwhile and
   ends with source and target equal by sha256;
3. ``kill -9`` of the job host at about half of a move across file systems
   (F6 from the panels): the job resumes by itself (it is persistent), the
   result is equal by sha256, nothing lost, nothing twice, no part file,
   every journal record REMOVED after the VERIFIED of its entry, and the
   new host did not copy again what the journal says was durable;
4. every conmux process (server, PTY host, job host, client) killed in the
   middle of a copy, then ``conmux restore``: the panels come back, the
   persistent job resumes and ends equal, the first client that attaches
   is told what the jobs did while nobody was attached;
5. ``conmux upgrade`` in the middle of a copy: a watching client misses no
   job event (the host numbers them), the host copies no byte twice, the
   client and its panels stay;
6. idle at the end: 0 CPU ticks in 5 s for server, PTY host and job host,
   no timer armed in the server or the job host, and neither the job host
   nor the PTY host has loaded a UI module or the emulator.

Large data lives under the test's /tmp directory (ext4) and its own 9p
directory; free space is checked first. Waits go through ``select`` with
deadlines; nothing sleeps. Cleanup stops only what this test started (by
its private runtime dir and by the pids it recorded) and removes only the
files it created."""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import pause
from tests.test_fm_edit_e2e import DOC, EditE2E
from tests.test_mvp import TIMEOUT

if LINUX:
    from conmux import journal, proto
    from tests.jobs_support import JobClient
    from tests.test_jobs_kill import journal_order_ok

NAME = "fmgate"
MB = 1 << 20
BIG = bool(os.environ.get("CONMUX_TEST_BIG"))
#: the large file of the story's copies, and the small files beside it
STORY_SIZE = (2048 if BIG else 200) * MB
STORY_SMALL = 2000
#: the same for the parts run alone (they are about one thing each)
PART_SIZE = (2048 if BIG else 64) * MB
PART_SMALL = 2000 if BIG else 500
#: seconds a limited copy of the large file should take (the limit is set
#: from it): long enough for what happens while it runs
RUN_SECS = 8.0
#: modules neither the job host nor the PTY host may load
UI_AND_EMULATOR = ("console_ui.app", "console_ui.widgets", "console_ui.menus",
                   "console_ui.forms", "console_ui.themes", "console_ui.i18n",
                   "console_ui.transport", "console_ui.keyboard", "console_ui.screen",
                   "console_ui.vt", "console_ui.cellcodec", "console_ui.keyenc",
                   "console_ui.editbuf", "console_ui.bytesource", "conmux.core",
                   "conmux.client", "conmux.client_app")
NINE_P = ("9p", "v9fs", "drvfs")


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * MB)
            if not b:
                return h.hexdigest()
            h.update(b)


def tree_sha(root):
    """{relative path: sha256} of the regular files below ``root``, plus
    the directories (value "dir"): a name too many or too few shows."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs:
            out[os.path.relpath(os.path.join(d, n), root)] = "dir"
        for n in files:
            p = os.path.join(d, n)
            out[os.path.relpath(p, root)] = sha_file(p)
    return out


def part_files(root):
    return [os.path.join(d, n) for d, dirs, files in os.walk(root) for n in dirs + files
            if n.endswith(".conmux-part")]


def make_file(path, size):
    """``size`` bytes that do not repeat at any 1 MiB boundary (fast:
    one hashed block shifted per MiB)."""
    block = hashlib.sha256(path.encode()).digest() * (MB // 32)
    with open(path, "wb") as f:
        for i in range(size // MB):
            f.write(i.to_bytes(8, "little") + block[8:])
        if size % MB:
            f.write(block[:size % MB])


def make_small(root, n):
    os.mkdir(root)
    data = hashlib.sha512(root.encode()).digest() * 160
    for i in range(n):
        d = os.path.join(root, "d%02d" % (i // 200))
        if i % 200 == 0:
            os.mkdir(d)
        k = 300 + (i * 7919) % 9000
        with open(os.path.join(d, "f%05d.txt" % i), "wb") as f:
            f.write(data[i % 1000:i % 1000 + k])


def fs_type(path):
    """The file-system type of the mount ``path`` lies on."""
    path = os.path.realpath(path)
    best, kind = "", None
    with open("/proc/self/mounts") as f:
        for line in f:
            parts = line.split()
            if len(parts) < 3:
                continue
            mnt = parts[1].replace("\\040", " ")
            if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best):
                best, kind = mnt, parts[2]
    return kind


def nine_p_base():
    """A writable directory on a 9p mount, or None: ``$CONMUX_TEST_9P``,
    else the checkout itself when it lies on one (``/mnt/d/...``)."""
    for cand in (os.environ.get("CONMUX_TEST_9P"), support.ROOT):
        if cand and os.path.isdir(cand) and fs_type(cand) in NINE_P and os.access(cand, os.W_OK):
            return cand
    return None


def free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def loadavg():
    with open("/proc/loadavg") as f:
        return " ".join(f.read().split()[:3])


def note(text):
    sys.stderr.write("\n[gate] %s (load %s)" % (text, loadavg()))
    sys.stderr.flush()


@unittest.skipUnless(LINUX, "conmux is Linux only")
class GateBase(EditE2E):
    """The data, the drivers and one method per part of the gate (no tests
    of its own)."""

    name = NAME
    size = PART_SIZE
    small = PART_SMALL
    maxDiff = None

    def setUp(self):
        EditE2E.setUp(self)
        self.recorded = set()                       # pids this test learnt
        self.addCleanup(self._kill_recorded)
        need = 3 * self.size + 64 * MB
        if free_bytes(self.env.root) < need:
            self.skipTest("less than %d MB free under %s" % (need // MB, self.env.root))
        self.src = os.path.join(self.tree, "src")
        self.dst = os.path.join(self.tree, "dst")
        os.mkdir(self.src)
        os.mkdir(self.dst)
        make_file(os.path.join(self.src, "big.bin"), self.size)
        make_small(os.path.join(self.src, "small"), self.small)
        self.log = self.write("log.txt", b"".join(b"log line %06d\n" % i for i in range(20000)))
        self.want = tree_sha(self.src)
        self.total = sum(os.path.getsize(os.path.join(d, n))
                         for d, _x, fs in os.walk(self.src) for n in fs)
        self.rate = max(MB, int(self.size / RUN_SECS))
        self.a = None
        self.panes = {}

    # ---- processes ---------------------------------------------------------------
    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)
        for needle in (b"conmux.jobhost", b"conmux.server"):
            for pid in support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime, needle):
                self._kill(pid)
        EditE2E._stop_everything(self)

    def _kill(self, pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def _kill_recorded(self):
        """The pids this test learnt (server, hosts, clients), when they
        still run with this test's runtime dir (not a reused pid)."""
        want = ("XDG_RUNTIME_DIR=%s" % self.env.runtime).encode()
        for pid in self.recorded:
            try:
                with open("/proc/%d/environ" % pid, "rb") as f:
                    if want not in f.read().split(b"\0"):
                        continue
            except OSError:
                continue
            self._kill(pid)

    def record(self, *pids):
        for p in pids:
            if p:
                self.recorded.add(int(p))
        return pids[0] if len(pids) == 1 else pids

    def driver(self, args, size=(120, 40)):
        d = EditE2E.driver(self, args, size)
        self.record(d.pid)
        return d

    def watcher(self):
        """A control connection that watches the jobs (JR_WATCH)."""
        w = JobClient(self.env.socket(NAME))
        self.addCleanup(w.close)
        w.hello(mode="control")
        ok, res = w.job(proto.JR_WATCH, {"on": True})
        self.assertTrue(ok, res)
        return w

    def conmux(self, *args):
        r = subprocess.run([sys.executable, "-m", "conmux"] + list(args) + ["-L", NAME],
                           env=self.cenv, capture_output=True, text=True, timeout=120,
                           cwd=self.env.root)
        self.assertEqual(r.returncode, 0, "conmux %s: %s %s" % (args, r.stdout, r.stderr))
        return r.stdout

    def pids(self, ctl):
        """(server, PTY host, job host) of the running server."""
        st = ctl.ok("stats")
        host = ctl.ok("job-status", {"start": True})["pid"]
        return self.record(st["pid"], st.get("pty_host") or 0, host)

    # ---- the panels ----------------------------------------------------------------
    def to(self, a, fm, side, name):
        """Quick search to ``name`` in the active panel (``side``)."""
        a.keys("ALT_" + name[0], *name[1:])
        a.wait_fm(fm, **{"sides__%d__cursor" % side: name})
        a.keys("ESCAPE")
        a.wait_fm(fm, **{"sides__%d__cursor" % side: name, "sides__%d__resolving" % side: False})

    def into(self, a, fm, side, name):
        self.to(a, fm, side, name)
        parent = a.pane(fm)["sides"][side]["shown"]
        a.keys("ENTER")
        a.wait_fm(fm, **{"sides__%d__shown" % side: os.path.join(parent, name),
                         "sides__%d__loading" % side: False})

    def pick(self, a, fm, side, names):
        """Select exactly ``names`` in the active panel (Ins)."""
        cur = a.pane(fm)["sides"][side]["sel"]
        for n in names:
            if n not in cur:
                self.to(a, fm, side, n)
                a.keys("INSERT")
        a.wait_fm(fm, **{"sides__%d__sel" % side: sorted(set(cur) | set(names))})

    def open_panels(self, a):
        """The first fm pane: left in src, right in dst, left active."""
        fm = self.open_fm(a)
        self.into(a, fm, 0, "src")
        a.keys("TAB")
        a.wait_fm(fm, active=1)
        self.into(a, fm, 1, "dst")
        a.keys("TAB")
        a.wait_fm(fm, active=0)
        self.panes["panels"] = fm
        return fm

    def start_job(self, a, w, fm, move=False, target=None, limit=0, side=0):
        """F5 (F6 with ``move``) on the selection of the active panel, the
        target typed when given, a limit in bytes per second: the job id."""
        known = set(w.job_states)
        a.keys("F6" if move else "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        if target is not None:
            a.keys("END", *(["BACKSPACE"] * 400))
            a.keys(*list(target))
        if limit:
            a.keys("TAB", "TAB", "TAB", "TAB", "BACKSPACE", *list("%dk" % (limit // 1024)))
        a.keys("ENTER")
        w.wait(lambda: set(w.job_states) - known, what="the job started from the panels")
        jid = sorted(set(w.job_states) - known)[0]
        s = w.job_states[jid]
        self.assertEqual(s["op"], "move" if move else "copy")
        self.assertIs(s["persistent"], True)
        return jid

    def progress(self, w, jid):
        return [b["bytes"] for k, b in w.job_events
                if k in (proto.JE_PROGRESS, proto.JE_STATE) and b.get("job") == jid
                and b.get("bytes") is not None]

    def wait_bytes(self, w, jid, n, timeout=120):
        w.wait(lambda: any(b >= n for b in self.progress(w, jid)), timeout=timeout,
               what="job %s past %d bytes (now %s)" % (jid, n, (self.progress(w, jid) or [0])[-1]))

    def done(self, w, jid, timeout=600):
        s = w.wait_job(jid, "done", "failed", "cancelled", timeout=timeout)
        self.assertEqual((s["state"], s["errors"]), ("done", 0), s)
        return s

    def fm_models(self, ctl):
        """Every fm pane's model (shell off), in pane order."""
        out = []
        for p in sorted(p["id"] for p in ctl.ok("list-panes")["panes"] if p.get("kind") == "fm"):
            m = ctl.ok("fm-state", {"pane": p})["model"]
            out.append(dict(m, shell=False))
        return out

    def snapshot_written(self, ctl):
        """Wait until the fm snapshot holds the last change (F6.1 writes it
        1 s after the first change)."""
        end = time.monotonic() + TIMEOUT
        while True:
            fp = ctl.ok("stats")["fm_persist"]
            if not fp["armed"] and not fp["writing"]:
                return
            if time.monotonic() > end:
                self.fail("the fm snapshot was never written: %r" % fp)
            pause(0.1)

    def journal_of(self, jid):
        jdir = os.path.join(self.env.statedir(), "jobs")
        for ext in (".done", ".journal"):
            p = os.path.join(jdir, jid + ext)
            if os.path.exists(p):
                return p
        self.fail("no journal of %s in %s" % (jid, os.listdir(jdir)))

    def journaled_bytes(self, path):
        """Bytes the journal says are durable: finished entries and the
        last progress of a partly copied one."""
        n = 0
        partial = {}
        for rtype, p, _end in journal.read_records(path):
            if rtype == journal.R_DONE:
                idx, _kind, size, _d, rel = journal.parse_done(p)
                n += size
                partial.pop((idx, rel), None)
            elif rtype == journal.R_VERIFIED:
                idx, size, rel = journal.parse_verified(p)
                n += size
                partial.pop((idx, rel), None)
            elif rtype == journal.R_PROGRESS:
                idx, off, _s, _m, _i, rel = journal.parse_progress(p)
                partial[(idx, rel)] = off
        return n + sum(partial.values())

    def check_equal(self, root):
        got = tree_sha(root)
        self.assertEqual(sorted(got), sorted(self.want), "names differ under %s" % root)
        self.assertEqual(got, self.want, "contents differ under %s" % root)
        self.assertEqual(part_files(root), [])

    def nine_p(self):
        base = nine_p_base()
        if base is None:
            return None
        if free_bytes(base) < 2 * self.size + 256 * MB:
            return None
        d = tempfile.mkdtemp(prefix=".conmux-gate-", dir=base)
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def other_fs(self):
        """A directory on another file system than the tree's: 9p when
        there is one, else /dev/shm (a move across file systems)."""
        d = self.nine_p()
        if d is not None:
            return d, fs_type(d)
        shm = "/dev/shm"
        if (os.path.isdir(shm) and os.stat(shm).st_dev != os.stat(self.tree).st_dev
                and free_bytes(shm) > 2 * self.size):
            d = tempfile.mkdtemp(prefix="conmux-gate-", dir=shm)
            self.addCleanup(shutil.rmtree, d, True)
            return d, "tmpfs"
        return None, None

    def begin(self):
        """A client of a new session with the panels pane: left src, right
        dst."""
        a = self.a = self.driver(["new", "-L", NAME, "-s", "work"])
        self.ctl = self.control()
        self.open_panels(a)
        return a

    # ---- 1. copies ext4 -> ext4 and ext4 -> 9p ----------------------------------------
    def part_copy(self):
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        w = self.watcher()
        legs = [("ext4", self.dst, None)]
        nine = self.nine_p()
        if nine is not None:
            legs.append((fs_type(nine), nine, nine))
        else:
            note("no writable 9p directory: the ext4 -> 9p leg is skipped")
        for kind, where, typed in legs:
            self.pick(a, fm, 0, ["big.bin", "small"])
            t0 = time.monotonic()
            jid = self.start_job(a, w, fm, target=typed)
            s = self.done(w, jid)
            secs = time.monotonic() - t0
            self.assertEqual((s["bytes"], s["bytes_total"]), (self.total, self.total))
            a.wait_fm(fm, sides__0__sel=[])             # its own copy: the selection goes
            self.check_equal_into(where)
            note("copy from the panels ext4 -> %s, %d MB + %d small files: %.2f s from F5 to "
                 "done, %.1f MB/s" % (kind, self.size // MB, self.small, secs,
                                      self.total / secs / 1e6))
            for n in ("big.bin", "small"):
                p = os.path.join(where, n)
                shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
        w.close()

    def check_equal_into(self, where):
        """``where`` holds big.bin and small equal to the sources."""
        got = {}
        for n in ("big.bin", "small"):
            p = os.path.join(where, n)
            if os.path.isdir(p):
                got.update(("small/" + k, v) for k, v in tree_sha(p).items())
                got["small"] = "dir"
            elif os.path.exists(p):
                got[n] = sha_file(p)
        self.assertEqual(sorted(got), sorted(self.want), "names differ in %s" % where)
        self.assertEqual(got, self.want, "contents differ in %s" % where)
        self.assertEqual(part_files(where), [])

    # ---- 2. a dropped link during a copy ------------------------------------------------
    def setup_editor_and_viewer(self):
        """Two more fm panes: an editor with unsaved edits, a viewer at an
        offset; the panels pane active again."""
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        a.keys("CTRL_B", "e")
        end = time.monotonic() + TIMEOUT
        while len(a.fm()["panes"]) < 2:
            if time.monotonic() > end:
                self.fail("no second file-manager pane")
            a.call("wait_frame", timeout=0.3)
        ed = max(int(p) for p in a.fm()["panes"])
        a.wait_fm(ed, sides__0__rows="d1", inflight=0)
        self.open_editor(a, ed, writable=True)
        self.edit_session(a, ed)
        e, _s = self.synced(a, ed, ctl)
        self.model = self.model_of(a, ed)
        self.assert_same(e, self.model, "the editor before")
        self.assertGreater(e["undo"], 0)
        self.panes["editor"] = ed
        a.ok("select", pane=fm)
        a.keys("CTRL_B", "e")
        while len(a.fm()["panes"]) < 3:
            if time.monotonic() > end:
                self.fail("no third file-manager pane")
            a.call("wait_frame", timeout=0.3)
        vw = max(int(p) for p in a.fm()["panes"])
        a.wait_fm(vw, sides__0__rows="d1", inflight=0)
        self.cursor_to(a, vw, "log.txt")
        a.keys("F3")
        a.ok("wait_fmv", pane=vw, expect={"viewer.path": self.log,
                                          "viewer.text": "log line 000001"})
        a.keys("PGDN", "PGDN", "PGDN", "PGDN", "PGDN")
        m = self.wait_model(ctl, vw, lambda m: m.get("viewer") and m["viewer"]["offset"] > 0,
                            "a viewer offset")
        self.offset = m["viewer"]["offset"]
        a.ok("wait_fmv", pane=vw, expect={"viewer.top": self.offset})
        self.panes["viewer"] = vw
        a.ok("select", pane=fm)

    def part_dropped_link(self):
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        if "editor" not in self.panes:
            self.setup_editor_and_viewer()
        ed, vw = self.panes["editor"], self.panes["viewer"]
        # the right panel sorted by size in the medium view: state to keep
        a.keys("TAB", "CTRL_F6", "CTRL_2", "TAB")
        a.wait_fm(fm, active=0, sides__1__sort="size", sides__1__view="medium")
        self.pick(a, fm, 0, ["big.bin", "small"])
        w = self.watcher()
        jid = self.start_job(a, w, fm, limit=self.rate)
        self.wait_bytes(w, jid, 1)
        w.close()                       # nobody watches while the client is away
        e, _s = self.synced(a, ed, ctl)
        self.assert_same(e, self.model, "the editor at the drop")
        before = self.fm_models(ctl)
        sides = [dict((k, sd[k]) for k in ("path", "cursor", "sel", "sel_all", "sort", "desc", "view"))
                 for sd in a.pane(fm)["sides"]]
        self.assertEqual(sides[0]["sel"], ["big.bin", "small"])
        at_drop = a.call("jobs")["jobs"][jid]["bytes"] or 0
        self.assertLess(at_drop, self.total, "the copy ended before the drop: raise the size")
        # the link drops: the client gets SIGHUP and its terminal goes (no
        # DETACH: the signal comes first, so it cannot end cleanly on EOF)
        os.kill(a.pid, signal.SIGHUP)
        a.proc.stdin.close()
        self.assertEqual(a.proc.wait(TIMEOUT), -signal.SIGHUP)
        end = time.monotonic() + TIMEOUT
        while self.session(ctl, self.doc)["holder"] is not None:
            if time.monotonic() > end:
                self.fail("the editor lock outlived the dropped client")
            pause(0.05)
        self.assertEqual([c for c in ctl.ok("list-clients")["clients"]
                          if c.get("mode") == "attach"], [])
        pause(1.0)
        # a new client process
        b = self.a = self.driver(["attach", "-L", NAME, "-t", "work"])
        b.wait_fm(fm, sides__0__shown=sides[0]["path"], sides__1__shown=sides[1]["path"],
                  sides__0__cursor=sides[0]["cursor"], sides__1__cursor=sides[1]["cursor"])
        after = [dict((k, sd[k]) for k in ("path", "cursor", "sel", "sel_all", "sort", "desc", "view"))
                 for sd in b.pane(fm)["sides"]]
        self.assertEqual(after, sides)
        b.ok("wait_fmv", pane=vw, expect={"viewer.top": self.offset, "viewer.path": self.log})
        self.wait_editor(b, ed, state="ready", writable=True)
        e2 = self.editor(b, ed)
        self.assert_same(e2, self.model, "the editor after the reattach")
        self.assertEqual(self.fm_models(ctl), before)
        b.ok("wait_jobs", expect={"state": "running"})
        at_back = b.call("jobs")["jobs"][jid]["bytes"]
        note("dropped link: %d bytes at the drop, %d when the new client came back, of %d"
             % (at_drop, at_back, self.total))
        self.assertGreater(at_back, at_drop)
        b.ok("wait_jobs", expect={"toast": "Copy done"}, timeout=300)
        self.check_equal_into(self.dst)
        self.assertEqual(self.fm_models(ctl)[1:], before[1:])      # editor and viewer panes

    # ---- 3. kill -9 of the job host at about half of a move ----------------------------
    def part_kill_job_host(self):
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        other, kind = self.other_fs()
        if other is None:
            self.skipTest("no second file system for a move across file systems")
        if not os.path.exists(os.path.join(self.dst, "big.bin")):
            for n in ("big.bin", "small"):
                p = os.path.join(self.src, n)
                (shutil.copytree if os.path.isdir(p) else shutil.copy2)(p, os.path.join(self.dst, n))
        # the right panel (dst) moves its contents to the other file system
        a.keys("TAB")
        a.wait_fm(fm, active=1)
        b0 = ctl.ok("job-status", {"start": True})
        self.record(b0["pid"])
        a.keys("CTRL_R")                                # reread: the copies are there
        self.pick(a, fm, 1, ["big.bin", "small"])
        w = self.watcher()
        jid = self.start_job(a, w, fm, move=True, target=other, limit=self.rate)
        self.wait_bytes(w, jid, self.total // 2)
        host = ctl.ok("job-status")["pid"]
        os.kill(host, signal.SIGKILL)
        self.assertTrue(support.wait_exit(host, 10))
        killed = time.monotonic()
        at_kill = max(self.progress(w, jid))
        # at the kill: no source gone whose target is not complete and equal
        for rel, sha in self.want.items():
            src = os.path.join(self.dst, rel)
            if not os.path.lexists(src):
                tgt = os.path.join(other, rel)
                self.assertEqual(sha_file(tgt) if sha != "dir" else "dir", sha,
                                 "source %s gone, target not equal" % rel)
        jpath = self.journal_of(jid)
        durable = self.journaled_bytes(jpath)
        # by itself: the server starts a host again, which resumes the persistent job
        def up():
            for i, (k, b) in enumerate(w.job_events):
                if k == proto.JE_HOST and b.get("state") == "up" and b.get("pid") != host:
                    return i
            return None
        w.wait(lambda: up() is not None, timeout=30,
               what="a new job host after kill -9 of the old one (nobody asked for one)")
        i_up = up()
        st = ctl.ok("job-status")
        self.record(st["pid"])
        self.assertNotEqual(st["pid"], host)
        w.wait(lambda: any(k == proto.JE_PROGRESS and b.get("job") == jid
                           for k, b in w.job_events[i_up:])
               or w.job_states.get(jid, {}).get("state") == "done",
               timeout=30, what="the job resumed by itself")
        moving = time.monotonic() - killed
        s = self.done(w, jid)
        self.assertEqual(s["bytes"], self.total)
        copied = sum(ctl.ok("job-status")["copy_methods"])
        note("kill -9 of the job host at %d of %d bytes (%s target); %d durable in the journal; "
             "the new host was moving again %.2f s after the kill and copied %d bytes"
             % (at_kill, self.total, kind, durable, moving, copied))
        self.assertLessEqual(copied, self.total - durable)    # not again what was durable
        self.check_equal_into(other)
        for n in ("big.bin", "small"):
            self.assertFalse(os.path.lexists(os.path.join(self.dst, n)), "source left: " + n)
        checked = journal_order_ok(self.journal_of(jid))
        self.assertGreater(checked, self.small // 2)
        a.keys("TAB")
        a.wait_fm(fm, active=0)

    # ---- 4. every process killed during a copy, then restore ----------------------------
    def part_kill_everything(self):
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        target = os.path.join(self.tree, "dst4")
        self.pick(a, fm, 0, ["big.bin", "small"])
        w = self.watcher()
        jid = self.start_job(a, w, fm, target=target, limit=self.rate)
        self.wait_bytes(w, jid, self.total // 4)
        self.snapshot_written(ctl)
        before = self.fm_models(ctl)
        editor = self.panes.get("editor")
        if editor is not None:
            e, _s = self.synced(a, editor, ctl)
            self.assert_same(e, self.model, "the editor before the kill")
        server, pty, host = self.pids(ctl)
        everyone = [p for p in (pty, server, host, a.pid) if p]
        for pid in everyone:                           # the "reboot"
            os.kill(pid, signal.SIGKILL)
        for pid in everyone:
            self.assertTrue(support.wait_exit(pid, 10), "pid %d stayed" % pid)
        a.proc.wait(TIMEOUT)
        w.close()
        ctl.close()
        at_kill = max(self.progress(w, jid))
        self.assertLess(at_kill, self.total, "the copy ended before the kill")
        self.assertEqual(support.server_pids(self.env.runtime, NAME), [])
        t0 = time.monotonic()
        out = self.conmux("restore")
        restored = time.monotonic() - t0
        ctl = self.ctl = self.control()
        w2 = self.watcher()
        st = ctl.ok("job-status")
        self.record(st.get("pid"), *support.server_pids(self.env.runtime, NAME))
        self.assertTrue(st["connected"])
        self.assertNotEqual(st["pid"], host)
        b = self.a = self.driver(["attach", "-L", NAME, "-t", "work"])
        end = time.monotonic() + TIMEOUT
        while len(b.fm()["panes"]) < len(before):
            if time.monotonic() > end:
                self.fail("the fm panes did not come back: %r" % b.fm())
            b.call("wait_frame", timeout=0.3)
        # the first client that attaches is told what the jobs did meanwhile
        b.ok("wait_jobs", expect={"toast": "resumed after a restart (copy "})
        toast = [t for t in b.call("jobs")["toasts"] if "nobody was attached" in t]
        note("kill of every process at %d of %d bytes; restore took %.2f s (%s); toast %r"
             % (at_kill, self.total, restored, out.strip().replace("\n", "; "), toast))
        self.done(w2, jid)
        self.check_equal_into(target)
        # a restored session numbers its panes in layout order: find them by
        # what they show
        roles = {}
        for p in sorted(int(p) for p in b.fm()["panes"]):
            m = ctl.ok("fm-state", {"pane": p})["model"]
            roles["editor" if m.get("editor") else "viewer" if m.get("viewer") else "panels"] = p
        self.assertEqual(sorted(roles), sorted(self.panes))
        self.panes.update(roles)
        fm = self.panes["panels"]
        if editor is not None:
            self.wait_editor(b, roles["editor"], state="ready", writable=True)
            self.assert_same(self.editor(b, roles["editor"]), self.model,
                             "the editor after the restore")
            b.ok("wait_fmv", pane=roles["viewer"], expect={"viewer.top": self.offset})
        after = self.fm_models(ctl)
        key = lambda m: json.dumps(m, sort_keys=True)      # noqa: E731
        self.assertEqual(sorted(after, key=key), sorted(before, key=key))
        b.wait_fm(fm, sides__0__shown=self.src, sides__1__shown=before[0]["sides"][1]["path"])
        shutil.rmtree(target)

    # ---- 5. conmux upgrade during a copy --------------------------------------------------
    def part_upgrade(self):
        a, fm, ctl = self.a, self.panes["panels"], self.ctl
        target = os.path.join(self.tree, "dst5")
        self.pick(a, fm, 0, ["big.bin", "small"])
        w = self.watcher()
        host = self.record(ctl.ok("job-status", {"start": True})["pid"])
        copied0 = sum(ctl.ok("job-status")["copy_methods"])
        n0 = len(w.job_events)
        jid = self.start_job(a, w, fm, target=target, limit=self.rate)
        self.wait_bytes(w, jid, self.total // 4)
        before = self.fm_models(ctl)
        at = max(self.progress(w, jid))
        out = self.conmux("upgrade")
        secs = float(out.rsplit(",", 1)[1].split()[0])
        n_at = len(w.job_events)
        s = self.done(w, jid)
        self.assertFalse(w.closed)
        st = ctl.ok("job-status")
        self.assertEqual((st["pid"], st["reconnects"]), (host, 0))
        self.assertEqual(s["bytes"], self.total)
        seen = self.progress(w, jid)
        self.assertEqual(seen, sorted(seen))              # it did not start over
        ns = [b["n"] for _k, b in w.job_events[n0:] if "n" in b]
        self.assertEqual(ns, list(range(ns[0], ns[0] + len(ns))), "a job event was lost")
        copied = sum(st["copy_methods"]) - copied0
        self.assertEqual(copied, self.total, "the host copied bytes twice (or not at all)")
        a.ok("wait_jobs", expect={"toast": "Copy done"}, timeout=120)
        self.assertEqual(a.proc.poll(), None)
        self.check_equal_into(target)
        after = self.fm_models(ctl)
        for m in before + after:
            m.get("sides", [{}, {}])[0].pop("sel", None)
        self.assertEqual(after, before)
        note("conmux upgrade at %d of %d bytes: %.3f s, %d job events before it and %d after, "
             "none lost; %d bytes copied for %d" % (at, self.total, secs, n_at - n0,
                                                    len(w.job_events) - n_at, copied, self.total))
        w.close()
        shutil.rmtree(target)

    # ---- 6. idle -------------------------------------------------------------------------------
    def part_idle(self):
        ctl = self.ctl
        server, pty, host = self.pids(ctl)
        self.assertTrue(pty, "no PTY host")
        end = time.monotonic() + TIMEOUT
        while True:
            st = ctl.ok("stats")
            js = ctl.ok("job-status")
            if st["timers"] == 0 and js["timers"] == 0 and js["running"] == 0:
                break
            if time.monotonic() > end:
                self.fail("timers stay armed: server %d, job host %d"
                          % (st["timers"], js["timers"]))
            pause(0.2)
        pids = (server, pty, host)
        pause(0.5)
        t0 = [support.proc_cpu_ticks(p) for p in pids]
        pause(5.0)
        t1 = [support.proc_cpu_ticks(p) for p in pids]
        ticks = [y - x for x, y in zip(t0, t1)]
        st = ctl.ok("stats")
        js = ctl.ok("job-status")
        ph = ctl.ok("pty-host")
        note("idle 5 s: CPU ticks server %d, PTY host %d, job host %d; timers server %d, job "
             "host %d; RSS server %d kB, PTY host %d kB, job host %d kB"
             % (ticks[0], ticks[1], ticks[2], st["timers"], js["timers"], st["rss_kb"],
                ph.get("rss_kb", 0), js["rss_kb"]))
        self.assertEqual(ticks, [0, 0, 0])
        self.assertEqual((st["timers"], js["timers"]), (0, 0))
        self.assertEqual(st["ui_modules"], [])
        self.assertEqual([m for m in UI_AND_EMULATOR if m in js["modules"]], [])
        self.assertEqual([m for m in UI_AND_EMULATOR if m in ph["modules"]], [])


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Story(GateBase):
    size = STORY_SIZE
    small = STORY_SMALL

    def test_the_whole_story(self):
        t0 = time.monotonic()
        self.begin()
        steps = (("1 copies", self.part_copy), ("2 dropped link", self.part_dropped_link),
                 ("3 kill -9 of the job host", self.part_kill_job_host),
                 ("4 every process killed", self.part_kill_everything),
                 ("5 upgrade", self.part_upgrade), ("6 idle", self.part_idle))
        for what, fn in steps:
            t = time.monotonic()
            try:
                fn()
            except unittest.SkipTest as e:
                note("part %s skipped: %s" % (what, e))
            note("part %s: %.1f s" % (what, time.monotonic() - t))
        note("the whole story: %.1f s" % (time.monotonic() - t0))


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Parts(GateBase):
    def setUp(self):
        GateBase.setUp(self)
        if not BIG:
            # a progress record every 16 MiB (64 by default), so a kill at
            # half of 64 MB finds part of the large file durable
            self.cenv["CONMUX_JOB_SYNC_BYTES"] = str(16 * MB)

    def test_1_copy_ext4_and_9p(self):
        self.begin()
        self.part_copy()

    def test_2_dropped_link_reattach(self):
        self.begin()
        self.part_dropped_link()

    def test_3_kill_9_of_the_job_host_during_a_move(self):
        self.begin()
        self.part_kill_job_host()

    def test_4_every_process_killed_then_restore(self):
        self.begin()
        self.part_kill_everything()

    def test_5_upgrade_during_a_copy(self):
        self.begin()
        self.part_upgrade()

    def test_6_idle_after_a_job(self):
        self.begin()
        w = self.watcher()
        self.pick(self.a, self.panes["panels"], 0, ["small"])
        jid = self.start_job(self.a, w, self.panes["panels"])
        self.done(w, jid)
        w.close()
        self.part_idle()


if __name__ == "__main__":
    unittest.main()

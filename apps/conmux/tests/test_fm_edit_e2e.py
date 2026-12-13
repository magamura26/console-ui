"""F4.2 end to end on Linux: the real daemon, headless client processes
(``tests/mvp_client.py``), raw protocol clients for what no well-behaved
client sends.

* ``kill -9`` of the client after typing, a replace-all, undo / redo and a
  column-block edit; a new client attaches: text, cursor, selection and
  the undo stack equal those of a model the test rebuilds from the killed
  client's own operation log (and stay equal undo after undo).
* The same across ``conmux upgrade`` and across ``kill -9`` of the server
  (the PTY host starts a new one): the file-manager pane survives (F6.1);
  an upgrade hands the editor session over, after a crash the client opens
  it again and the journal of the same server lineage is recovered without
  the question.
* One writer per file: a second client and a second pane get the file
  read-only, told who writes; when the writer closes they may write.
* Save (from the server's replica, nothing crosses the socket) with and
  without a concurrent change on disk: overwrite, reload.
* An orphaned journal (``kill-server`` with unsaved edits): recover,
  discard, one whose file changed since (never applied), a damaged one
  (cut at the last whole frame, reported).
* Malformed EDIT_OPS close that connection only and leave the replica as
  it was; a client that does not write may not send them.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started."""
import os
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import pause
from tests.test_fm_view_e2e import FmE2E
from tests.test_mvp import TIMEOUT

if LINUX:
    from console_ui.bytesource import LocalSource
    from console_ui.editbuf import EditBuffer
    from conmux import proto as P
    from tests.fs_support import FsClient

NAME = "fme"
DOC = "".join("line %03d of the document\n" % i for i in range(200)).encode()


def _text(buf):
    return buf.read(0, buf.size).decode("utf-8", "surrogateescape")


class EditE2E(FmE2E):
    name = NAME

    def setUp(self):
        FmE2E.setUp(self)
        self.doc = self.write("doc.txt", DOC)

    def editor(self, drv, fm):
        return drv.pane_fmv(fm).get("editor")

    def wait_editor(self, drv, fm, **expect):
        return drv.ok("wait_fmv", pane=fm, expect=dict(("editor." + k.replace("__", "."), v)
                                                      for k, v in expect.items()))

    def answer(self, drv, fm, *keys):
        """Keys for a dialog the client opens by itself (an answer of the
        server): wait until it is up first."""
        drv.ok("wait_fmv", pane=fm, expect={"overlay": True})
        drv.keys(*keys)

    def open_editor(self, drv, fm, name="doc.txt", **expect):
        self.cursor_to(drv, fm, name)
        drv.keys("F4")
        expect.setdefault("state", "ready")
        self.wait_editor(drv, fm, **expect)
        return self.editor(drv, fm)

    def status(self, ctl):
        return ctl.ok("edit-status")

    def session(self, ctl, path):
        for s in self.status(ctl)["sessions"]:
            if s["path"] == path:
                return s
        return None

    def synced(self, drv, fm, ctl, path=None):
        """Wait until the server's replica has what the client shows."""
        path = path or self.doc
        end = time.monotonic() + TIMEOUT
        while True:
            e = self.editor(drv, fm)
            s = self.session(ctl, path)
            if (e is not None and s is not None and e["state"] == "ready"
                    and (s["size"], s["cursor"], s["anchor"], s["mode"], s["undo"], s["redo"])
                    == (e["len"], e["cursor"], e["anchor"], e["mode"], e["undo"], e["redo"])):
                return e, s
            if time.monotonic() > end:
                self.fail("replica and client differ: %r / %r" % (e, s))
            drv.call("wait_frame", timeout=0.2)

    def model_of(self, drv, fm, path=None):
        """A buffer rebuilt by the test from the client's own log."""
        log = bytes.fromhex(drv.call("edit_log", pane=fm)["log"])
        src = LocalSource(path or self.doc)
        self.addCleanup(src.close)
        return EditBuffer.from_log(src, log)

    def assert_same(self, e, model, what):
        got = (e["text"], e["cursor"], e["anchor"], e["mode"], e["undo"], e["redo"])
        want = (_text(model), model.cursor, model.anchor, model.mode, model.undo_depth,
                model.redo_depth)
        self.assertEqual(got[1:], want[1:], what)
        self.assertEqual(got[0], want[0], what)

    def edit_session(self, a, fm):
        """Typing, a replace-all, undo / redo, a column block."""
        a.keys(*"Hello ")
        self.wait_editor(a, fm, text__0="H")
        a.keys("CTRL_F7", *"document")
        a.keys("ENTER", *"DOC", "ENTER", "ENTER")       # replace all
        self.wait_editor(a, fm, undo=2)
        e = self.editor(a, fm)
        self.assertIn("line 001 of the DOC", e["text"])
        a.keys("CTRL_Z")
        self.wait_editor(a, fm, undo=1, redo=1)
        a.keys("CTRL_Y")
        self.wait_editor(a, fm, undo=2, redo=0)
        a.keys("CTRL_HOME", "DOWN", "DOWN", "RIGHT", "RIGHT")
        a.keys("ALT_SHIFT_DOWN", "ALT_SHIFT_DOWN", "ALT_SHIFT_DOWN", "#", "#")
        a.keys("END", "SHIFT_LEFT", "SHIFT_LEFT")       # a selection to keep as well
        end = time.monotonic() + TIMEOUT
        while "li##ne 005" not in (self.editor(a, fm)["text"] or ""):
            if time.monotonic() > end:
                self.fail("column block edit: %r" % self.editor(a, fm)["text"][:400])
            a.call("wait_frame", timeout=0.2)
        return self.editor(a, fm)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class EditorEndToEnd(EditE2E):
    def test_kill_9_of_the_client_then_reattach_elsewhere(self):
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        e = self.open_editor(a, fm, writable=True)
        self.assertEqual(e["text"], DOC.decode())
        e = self.edit_session(a, fm)
        self.assertNotEqual(e["anchor"], e["cursor"])
        e, s = self.synced(a, fm, ctl)
        t_sync = time.monotonic()
        # the journal is fdatasync-ed within SYNC_DELAY (0.5 s) of the last write
        end = time.monotonic() + 5.0
        while True:
            st = self.status(ctl)
            if not st["sessions"][0]["unsynced"] and not st["sync_timer"]:
                break
            if time.monotonic() > end:
                self.fail("journal never synced: %r" % st)
            pause(0.01)
        lag = time.monotonic() - t_sync
        sys.stderr.write("[journal synced %.0f ms after the replica had the last change, %d "
                         "fdatasyncs so far] " % (lag * 1000, st["syncs"]))
        self.assertLess(lag, 1.0)
        # idle with an editor open: no CPU, no timer
        daemon = support.server_pids(self.env.runtime, NAME)[0]
        pause(0.3)
        c0 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        pause(2.0)
        c1 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        sys.stderr.write("[idle 2 s with the editor open: client %d ticks, daemon %d] "
                         % (c1[0] - c0[0], c1[1] - c0[1]))
        self.assertLessEqual(c1[0] - c0[0], 2)
        self.assertLessEqual(c1[1] - c0[1], 2)
        # the server holds a replica and imports no UI module for it
        self.assertEqual(ctl.ok("stats")["ui_modules"], [])
        model = self.model_of(a, fm)
        self.assert_same(e, model, "the killed client itself")
        self.assertTrue(s["journal"])
        sd = os.path.join(self.env.statedir(), "swap")
        self.assertEqual(os.stat(sd).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(sd, s["journal"])).st_mode & 0o777, 0o600)
        a.proc.kill()                                   # kill -9
        a.proc.wait(TIMEOUT)
        end = time.monotonic() + TIMEOUT
        while self.session(ctl, self.doc)["holder"] is not None:
            if time.monotonic() > end:
                self.fail("the lock outlived its client")
            pause(0.05)
        b = self.driver(["attach", "-L", NAME, "-t", "work"])
        self.wait_editor(b, fm, state="ready", writable=True)
        e2 = self.editor(b, fm)
        self.assert_same(e2, model, "after kill -9 and reattach")
        for i in range(e2["undo"]):
            b.keys("CTRL_Z")
            self.assertTrue(model.undo())
            self.wait_editor(b, fm, undo=model.undo_depth, redo=model.redo_depth)
            self.assert_same(self.editor(b, fm), model, "undo %d" % (i + 1))
        self.assertEqual(self.editor(b, fm)["text"], DOC.decode())
        b.keys("CTRL_Y")
        model.redo()
        self.wait_editor(b, fm, undo=1)
        self.assert_same(self.editor(b, fm), model, "redo")

    def test_one_writer_per_file(self):
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        self.open_editor(a, fm, writable=True)
        a.keys(*"abc")
        self.wait_editor(a, fm, text__0="a")
        b = self.driver(["attach", "-L", NAME, "-t", "work"], (100, 30))
        self.wait_editor(b, fm, state="ready", writable=False)
        eb = self.editor(b, fm)
        self.assertIn("client", eb["holder"])
        self.assertIn("edits this file", eb["message"])
        self.assertTrue(eb["text"].startswith("abc"))
        b.keys(*"zzz")                                  # read-only: nothing changes
        pause(0.3)
        b.call("wait_frame", timeout=0.3)
        self.assertTrue(self.editor(b, fm)["text"].startswith("abc"))
        # a second pane of the writing client: read-only too
        a.keys("CTRL_B", "e")
        end = time.monotonic() + TIMEOUT
        while len(a.fm()["panes"]) < 2:
            if time.monotonic() > end:
                self.fail("no second file-manager pane")
            a.call("wait_frame", timeout=0.3)
        fm2 = max(int(p) for p in a.fm()["panes"])
        a.wait_fm(fm2, sides__0__rows="d1", inflight=0)
        self.open_editor(a, fm2, writable=False)
        self.assertIn("pane %d" % fm, self.editor(a, fm2)["holder"])
        a.keys("CTRL_B", "x")                           # that pane goes again
        end = time.monotonic() + TIMEOUT
        while len(a.fm()["panes"]) > 1:
            if time.monotonic() > end:
                self.fail("the second pane stayed")
            a.call("wait_frame", timeout=0.3)
        # the writer is killed: the reader is told and may write, the same text
        a.proc.kill()
        a.proc.wait(TIMEOUT)
        self.wait_editor(b, fm, state="ready", writable=True)
        self.assertTrue(self.editor(b, fm)["text"].startswith("abc"))
        self.assertEqual(self.editor(b, fm)["cursor"], 3)   # where the writer left it
        b.keys(*"d")
        self.wait_editor(b, fm, text__3="d")
        b.keys("F2")
        self.wait_editor(b, fm, modified=False)
        with open(self.doc, "rb") as f:
            self.assertTrue(f.read().startswith(b"abcdline 000"))
        # the pane's editor closed by its writer closes for every client
        c = self.driver(["attach", "-L", NAME, "-t", "work"], (90, 30))
        self.wait_editor(c, fm, state="ready", writable=False)
        b.keys("F10")
        b.ok("wait_fmv", pane=fm, expect={"editor": None})
        c.ok("wait_fmv", pane=fm, expect={"editor": None})
        self.open_editor(c, fm, writable=True)          # the lock is free: c writes now

    def test_save_with_and_without_a_change_on_disk(self):
        big = "".join("big line %07d\n" % i for i in range(600000)).encode()   # 10.2 MB
        bigp = self.write("big.txt", big)
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        self.open_editor(a, fm, "big.txt", writable=True)
        a.keys(*"X")
        self.wait_editor(a, fm, modified=True)
        b0 = a.call("fmv")["edit_bytes"]
        t0 = time.monotonic()
        a.keys("F2")
        self.wait_editor(a, fm, modified=False, gen=2)
        took = time.monotonic() - t0
        with open(bigp, "rb") as f:
            self.assertEqual(f.read(), b"X" + big)
        moved = a.call("fmv")["edit_bytes"] - b0
        sys.stderr.write("[save of a %d-byte file from the server's replica: %.1f ms, %d bytes "
                         "on the socket (the answer and the visible blocks read again)] "
                         % (len(big) + 1, took * 1000, moved))
        self.assertLess(moved, 3 * 65536 + 4096)
        s = self.session(ctl, bigp)
        self.assertEqual(s["journal_frames"], 0)       # the journal starts again
        a.keys("F10")
        a.ok("wait_fmv", pane=fm, expect={"editor": None})
        self.open_editor(a, fm, writable=True)
        a.keys(*"X")
        self.wait_editor(a, fm, modified=True)
        a.keys("F2")
        self.wait_editor(a, fm, modified=False, gen=2)
        with open(self.doc, "rb") as f:
            self.assertEqual(f.read(), b"X" + DOC)
        # a change on disk under the editor: overwrite
        a.keys(*"Y")
        self.wait_editor(a, fm, modified=True)
        with open(self.doc, "ab") as f:
            f.write(b"written elsewhere\n")
        a.keys("F2")
        self.answer(a, fm, "ENTER")                     # "changed on disk": Overwrite it
        self.wait_editor(a, fm, modified=False, gen=3)
        with open(self.doc, "rb") as f:
            self.assertEqual(f.read(), b"XY" + DOC)
        # again, and reload this time
        a.keys(*"Z")
        self.wait_editor(a, fm, modified=True)
        with open(self.doc, "wb") as f:
            f.write(b"replaced elsewhere\n")
        a.keys("F2")
        self.answer(a, fm, "DOWN", "ENTER")             # Reload it (drop my changes)
        self.wait_editor(a, fm, modified=False, gen=4, text="replaced elsewhere\n")
        with open(self.doc, "rb") as f:
            self.assertEqual(f.read(), b"replaced elsewhere\n")

    def kill_server(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-server", "-L", NAME],
                           env=self.cenv, capture_output=True, text=True, timeout=60,
                           cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        end = time.monotonic() + TIMEOUT
        while support.server_pids(self.env.runtime, NAME):
            if time.monotonic() > end:
                self.fail("server still running")
            pause(0.05)

    def test_orphaned_journals_recover_discard_changed_damaged(self):
        two = self.write("two.txt", DOC)
        three = self.write("three.txt", DOC)
        four = self.write("four.txt", DOC)
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        logs = {}
        journals = {}
        for name, path in (("doc.txt", self.doc), ("two.txt", two), ("three.txt", three),
                           ("four.txt", four)):
            self.open_editor(a, fm, name, writable=True)
            if path == four:                            # its last frame is cut below
                a.keys(*("%s-edit " % name[:3]))
                self.wait_editor(a, fm, undo=1)
                a.keys("DOWN", *"more")
                self.wait_editor(a, fm, undo=2)
            else:
                a.keys(*("%s-edit " % name[:3]), "DOWN", *"more", "CTRL_Z", "CTRL_Z", "CTRL_Y")
                self.wait_editor(a, fm, undo=1, redo=1)
            e, s = self.synced(a, fm, ctl, path)
            logs[path] = bytes.fromhex(a.call("edit_log", pane=fm)["log"])
            journals[path] = os.path.join(self.env.statedir(), "swap", s["journal"])
            a.keys("CTRL_B", "x")                       # the pane goes, the edits stay
            a.call("wait_frame", timeout=0.5)
            fm = self.open_fm(a)
        self.kill_server()
        for path in journals.values():
            self.assertTrue(os.path.exists(path))       # unsaved: kept for the next server
        with open(three, "ab") as f:
            f.write(b"changed while no server ran\n")
        with open(journals[four], "r+b") as f:          # damage the last frame
            f.truncate(os.path.getsize(journals[four]) - 3)

        a2 = self.driver(["new", "-L", NAME, "-s", "again"])
        fm = self.open_fm(a2)
        # recover
        self.cursor_to(a2, fm, "doc.txt")
        a2.keys("F4")
        self.answer(a2, fm, "ENTER")                    # "Unsaved changes of ...": Recover
        self.wait_editor(a2, fm, state="ready", writable=True)
        model = EditBuffer.from_log(LocalSource(self.doc), logs[self.doc])
        self.assert_same(self.editor(a2, fm), model, "recovered")
        self.assertIn("recovered", self.editor(a2, fm)["message"])
        a2.keys("CTRL_Z")
        model.undo()
        self.wait_editor(a2, fm, undo=0)
        self.assert_same(self.editor(a2, fm), model, "undo after recovery")
        a2.keys("F10")                                  # nothing unsaved now: closes
        a2.ok("wait_fmv", pane=fm, expect={"editor": None})
        # discard
        self.cursor_to(a2, fm, "two.txt")
        a2.keys("F4")
        self.answer(a2, fm, "DOWN", "ENTER")            # Discard
        self.wait_editor(a2, fm, state="ready", text=DOC.decode())
        self.assertFalse(os.path.exists(journals[two]))
        a2.keys("F10")
        a2.ok("wait_fmv", pane=fm, expect={"editor": None})
        # the file changed since: never applied; kept, then discarded
        self.cursor_to(a2, fm, "three.txt")
        a2.keys("F4")
        self.answer(a2, fm, "DOWN", "ENTER")            # "Keep them, open later"
        a2.ok("wait_fmv", pane=fm, expect={"editor": None})
        self.assertTrue(os.path.exists(journals[three]))
        a2.keys("F4")
        self.answer(a2, fm, "ENTER")                    # "Discard them"
        self.wait_editor(a2, fm, state="ready")
        self.assertTrue(self.editor(a2, fm)["text"].endswith("changed while no server ran\n"))
        self.assertFalse(os.path.exists(journals[three]))
        a2.keys("F10")
        a2.ok("wait_fmv", pane=fm, expect={"editor": None})
        # damaged: cut at the last whole frame, reported, the rest applied
        self.cursor_to(a2, fm, "four.txt")
        a2.keys("F4")
        self.answer(a2, fm, "ENTER")
        self.wait_editor(a2, fm, state="ready")
        e = self.editor(a2, fm)
        self.assertIn("damaged", e["message"])
        self.assertTrue(e["text"].startswith("fou-edit"), e["text"][:80])

    def recover_after(self, how, same_session):
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        self.open_editor(a, fm, writable=True)
        e = self.edit_session(a, fm)
        e, s = self.synced(a, fm, ctl)
        model = self.model_of(a, fm)
        self.assert_same(e, model, "before")
        eid = e["eid"]
        how(a, ctl)
        # F6.1: the file-manager pane survives with its editor. An upgrade
        # hands the editor session over (same id, the client keeps it); after
        # a crash the client opens it again and the journal of this server
        # lineage is recovered without the question
        end = time.monotonic() + TIMEOUT
        while True:
            panes = a.fm()["panes"]
            b = self.editor(a, fm) if str(fm) in panes else None
            if (b is not None and b["state"] == "ready" and b["writable"]
                    and (b["eid"] == eid) == same_session):
                break
            if time.monotonic() > end:
                self.fail("the editor did not come back: %r" % (b,))
            a.call("wait_frame", timeout=0.3)
        self.assertEqual(list(a.fm()["panes"]), [str(fm)])
        self.assert_same(self.editor(a, fm), model, "after")
        if not same_session:
            self.assertIn("recovered", self.editor(a, fm)["message"])
        ctl2 = self.control()
        e2, s2 = self.synced(a, fm, ctl2)
        b = self.editor(a, fm)
        for i in range(b["undo"]):
            a.keys("CTRL_Z")
            model.undo()
            self.wait_editor(a, fm, undo=model.undo_depth)
            self.assert_same(self.editor(a, fm), model, "undo %d" % (i + 1))

    def test_editor_state_survives_an_upgrade(self):
        def upgrade(a, ctl):
            r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", NAME],
                               env=self.cenv, capture_output=True, text=True, timeout=60,
                               cwd=self.env.root)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.recover_after(upgrade, True)

    def test_editor_state_survives_kill_9_of_the_server(self):
        def crash(a, ctl):
            pids = support.server_pids(self.env.runtime, NAME)
            self.assertEqual(len(pids), 1)
            os.kill(pids[0], signal.SIGKILL)
            end = time.monotonic() + TIMEOUT
            while True:
                now = support.server_pids(self.env.runtime, NAME)
                if now and now != pids:
                    break
                if time.monotonic() > end:
                    self.fail("no new server after the crash")
                pause(0.05)
        self.recover_after(crash, False)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class MalformedOps(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "mo")
        self.addCleanup(self.srv.stop)
        self.path = os.path.join(self.env.root, "f.txt")
        with open(self.path, "wb") as f:
            f.write(b"0123456789\n")

    def client(self):
        c = FsClient(self.srv.socket)
        self.addCleanup(c.close)
        c.answers = {}
        c.events = []
        handle = c._handle

        def h(mtype, payload):
            if mtype == P.EDIT_RESULT:
                req, ok, res = P.decode_edit_result(payload)
                c.answers[req] = (ok, res)
            elif mtype in (P.EDIT_DATA, P.EDIT_EVENT):
                c.events.append((mtype, P.decode(mtype, payload)))
            else:
                handle(mtype, payload)
        c._handle = h
        c.hello(mode="control")
        return c

    def open(self, c, req=1):
        c.send(P.EDIT, P.encode_edit(req, P.ED_OPEN, 0, {"path": self.path, "pane": 1}))
        c.wait(lambda: req in c.answers, what="ED_OPEN")
        ok, res = c.answers[req]
        self.assertTrue(ok, res)
        return res

    def status(self, c):
        return c.ok("edit-status")["sessions"]

    def test_malformed_ops_close_only_that_connection_and_change_nothing(self):
        good = self.client()
        res = self.open(good)
        eid, gen = res["eid"], res["gen"]
        self.assertTrue(res["writable"])
        rec = bytes((9,)) + bytes((1, 1, 0, 0, 1)) + b"A" + bytes((1, 1, 0))   # "A" at 0
        good.send(P.EDIT_OPS, P.encode_edit_ops(eid, gen, rec))
        good.wait(lambda: self.status(good)[0]["size"] == 12, what="the edit applied")
        before = self.status(good)[0]
        reader = self.client()
        res2 = self.open(reader, 5)
        self.assertFalse(res2["writable"])               # one writer
        self.assertIn("client", res2["holder"])
        # a client that does not write may not send ops: closed
        bad = self.client()
        self.assertFalse(self.open(bad, 9)["writable"])
        bad.send(P.EDIT_OPS, P.encode_edit_ops(eid, gen, rec))
        bad.wait(lambda: bad.closed, what="close of a non-writer")
        self.assertEqual(bad.error[0], P.E_PROTOCOL)
        # a writer sending a malformed batch: closed; the replica as it was,
        # even when a good record came first in the same batch
        past = bytes((8, 1, 1, 0x40, 0, 0, 0, 0, 0))     # an edit at 64 of a 12-byte text
        cases = [rec + past,                             # applied, then refused: rolled back
                 b"\x05\x01\x01",                     # a length past the end
                 rec + b"\x01\x09",                    # an unknown op
                 bytes((4, 5, 0x7f, 0x7f, 0)),           # a cursor past the end
                 bytes((5, 1, 1, 0x40, 0, 0))]           # a cursor cut short
        w = good
        for i, data in enumerate(cases):
            with self.subTest(case=i):
                if w is None:
                    w = self.client()
                    self.assertTrue(self.open(w, 20 + i)["writable"])
                w.send(P.EDIT_OPS, P.encode_edit_ops(eid, gen, data))
                w.wait(lambda: w.closed, what="close of the writer")
                self.assertEqual(w.error[0], P.E_PROTOCOL)
                w = None
                probe = self.client()
                end = time.monotonic() + TIMEOUT
                while self.status(probe)[0]["holder"] is not None:
                    if time.monotonic() > end:
                        self.fail("the lock outlived its client")
                    pause(0.02)
                st = self.status(probe)[0]
                for k in ("size", "undo", "redo", "cursor", "anchor", "journal_frames"):
                    self.assertEqual(st[k], before[k], (i, k))
        # the reader that stayed is fine, was told the writer left, may write now
        reader.wait(lambda: any(ev[0] == P.EDIT_EVENT and ev[1][1] == P.EDE_FREE
                                for ev in reader.events), what="EDE_FREE")
        self.assertFalse(reader.closed)
        self.assertTrue(self.open(reader, 40)["writable"])


if __name__ == "__main__":
    unittest.main()

"""F6.1 end to end on Linux: the real daemon and headless client processes
(``tests/mvp_client.py``). A session with two file-manager panes: one edits
a file (typing, a replace-all, undo / redo, a column block, a selection:
unsaved), the other shows a log in the viewer at an offset and has a
selection. The server and its job host are stopped (``kill-server``), a new
client runs ``conmux new -A``: a new server restores the session, the
panels, selections and the viewer offset are equal field by field, and the
editor comes back by itself (no recover question: the journal belongs to
the lineage of the snapshot) with text, cursor, selection and undo stack
equal to a model the test rebuilds from the first client's own operation
log, undo after undo.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started."""
import os
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import pause
from tests.test_fm_edit_e2e import DOC, EditE2E
from tests.test_mvp import TIMEOUT

if LINUX:
    from tests.test_fm_persist_server import EdRaw

NAME = "fmpe"


@unittest.skipUnless(LINUX, "conmux is Linux only")
class RestoreEndToEnd(EditE2E):
    name = NAME

    def test_kill_server_and_job_host_then_new_A(self):
        log = self.write("log.txt", b"".join(b"log line %06d\n" % i for i in range(20000)))
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        self.open_editor(a, fm, writable=True)
        self.edit_session(a, fm)
        e, s = self.synced(a, fm, ctl)
        model = self.model_of(a, fm)
        self.assert_same(e, model, "before")
        # a second fm pane, set up by a raw client of the same session
        r = EdRaw(self.env.socket(NAME))
        self.addCleanup(r.close)
        r.hello(mode="attach", session="work", size=(120, 40))
        r.wait(lambda: r.layout is not None)
        vp = r.ok("fm-new", {"cwd": self.tree, "dir": "v", "pane": fm, "env": []})["pane"]
        r.set(vp, {"viewer": {"path": log, "offset": 16 * 4096, "wrap": False},
                   "sides": {"0": {"sort": "mtime", "view": "medium", "cursor": "d1",
                                   "sel": {"doc.txt": len(DOC)}}}})
        a.ok("wait_fmv", pane=vp, expect={"viewer.top": 16 * 4096})
        a.wait_fm(vp, inflight=0)
        before = dict((p, ctl.ok("fm-state", {"pane": p})["model"]) for p in (fm, vp))
        self.assertEqual(before[vp]["viewer"]["offset"], 16 * 4096)   # the client did not move it
        host = ctl.ok("job-status", {"start": True})["pid"]        # a job host runs too
        r.close()
        # stop everything
        k = subprocess.run([sys.executable, "-m", "conmux", "kill-server", "-L", NAME],
                           env=self.cenv, capture_output=True, text=True, timeout=60,
                           cwd=self.env.root)
        self.assertEqual(k.returncode, 0, k.stderr)
        end = time.monotonic() + TIMEOUT
        while support.server_pids(self.env.runtime, NAME):
            if time.monotonic() > end:
                self.fail("server still running")
            pause(0.05)
        self.assertTrue(support.wait_exit(host, TIMEOUT), "the job host stayed")
        a.proc.wait(TIMEOUT)
        # a new server: new -A restores the session
        t0 = time.monotonic()
        b = self.driver(["new", "-A", "-L", NAME, "-s", "work"])
        end = time.monotonic() + TIMEOUT
        while len(b.fmv()["panes"]) < 2:
            if time.monotonic() > end:
                self.fail("the fm panes did not come back: %r" % b.fmv())
            b.call("wait_frame", timeout=0.3)
        ctl2 = self.control()
        panes = sorted(int(p) for p in b.fmv()["panes"])
        after = dict((p, ctl2.ok("fm-state", {"pane": p})["model"]) for p in panes)
        ed_pane = [p for p in panes if after[p]["editor"]][0]
        v_pane = [p for p in panes if p != ed_pane][0]
        # the viewer at its offset, the editor by itself with the same state
        b.ok("wait_fmv", pane=v_pane, expect={"viewer.top": 16 * 4096})
        self.wait_editor(b, ed_pane, state="ready", writable=True)
        b.wait_fm(v_pane, inflight=0)
        b.wait_fm(ed_pane, inflight=0)
        after = dict((p, ctl2.ok("fm-state", {"pane": p})["model"]) for p in panes)
        self.assertEqual(after[ed_pane], dict(before[fm], shell=False))
        self.assertEqual(after[v_pane], dict(before[vp], shell=False))
        sys.stderr.write("[new -A after kill-server: editor back %.3f s after the client "
                         "started] " % (time.monotonic() - t0))
        e2 = self.editor(b, ed_pane)
        self.assertIn("recovered", e2["message"])
        self.assertEqual(b.fmv()["panes"][str(ed_pane)]["overlay"], False)   # no question
        self.assert_same(e2, model, "after kill-server and new -A")
        b.ok("select", pane=ed_pane)                # the viewer's pane had the focus
        for i in range(e2["undo"]):
            b.keys("CTRL_Z")
            self.assertTrue(model.undo())
            self.wait_editor(b, ed_pane, undo=model.undo_depth, redo=model.redo_depth)
            self.assert_same(self.editor(b, ed_pane), model, "undo %d" % (i + 1))
        self.assertEqual(self.editor(b, ed_pane)["text"], DOC.decode())
        # the panels as they were (the client's own view of them)
        # (the cursor name resolves when the panel is drawn: the viewer covers it)
        b.wait_fm(v_pane, sides__0__sort="mtime", sides__0__view="medium",
                  sides__0__sel=["doc.txt"])
        self.assertTrue(os.path.exists(os.path.join(self.env.statedir(), "fm", NAME)))


@unittest.skipUnless(LINUX, "conmux is Linux only")
class UpgradeAfterReattach(EditE2E):
    """F8.1 found it: the new server of ``conmux upgrade`` numbers listings
    and watches from 1 again; a client that had attached after the panels
    were opened held old listing 1 and 2, closed them once the new ones
    were in, and so closed the new listing 1 (and its watch): the cursor
    fell on ".." and went to the server like that, and the panel no longer
    followed its directory."""

    name = "fmpu"

    def test_cursor_listing_and_watch_stay(self):
        self.write("zz.txt", b"z")
        a = self.driver(["new", "-L", self.name, "-s", "work"])
        fm = self.open_fm(a)
        a.wait_fm(fm, sides__0__rows="zz.txt", sides__0__loading=False)
        self.cursor_to(a, fm, "zz.txt")
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        b = self.driver(["attach", "-L", self.name, "-t", "work"])
        b.wait_fm(fm, sides__0__cursor="zz.txt", sides__0__resolving=False, inflight=0)
        ctl = self.control()
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", self.name],
                           env=self.cenv, capture_output=True, text=True, timeout=60,
                           cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        # the panel is open again under the new process (its rows came back)
        b.wait_fm(fm, sides__0__loading=False, sides__0__pending=False,
                  sides__0__resolving=False, inflight=0)
        pause(0.5)
        b.call("wait_frame", timeout=0.3)
        self.assertEqual(b.pane(fm)["sides"][0]["cursor"], "zz.txt")
        self.assertEqual(ctl.ok("fm-state", {"pane": fm})["model"]["sides"][0]["cursor"],
                         "zz.txt")
        # the listing and its watch are alive: a new file shows up
        self.write("made-after.txt", b"m")
        b.wait_fm(fm, sides__0__rows="made-after.txt", sides__0__cursor="zz.txt")


if __name__ == "__main__":
    unittest.main()

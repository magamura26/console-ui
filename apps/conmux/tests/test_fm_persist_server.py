"""F6.1 through real servers and raw protocol clients: file-manager panes
survive.

* The snapshot: written 0600 in the 0700 ``<state>/fm/<server>`` after one
  debounce, not again while nothing changes, no timer and no CPU when idle.
* ``kill-server``, a fresh server, ``restore``: both fm panes come back with
  their models equal field by field (panels, cursor, selection, sort, view,
  quick view, viewer offset, the editor's file).
* Damaged, foreign and too-new snapshots: the panes get their directories,
  the first attached client a toast, the file is renamed ``.damaged``, the
  server runs on.
* ``conmux upgrade`` and ``kill -9`` of the server with two fm panes (a
  viewer at an offset; an editor with unsaved edits and a companion shell
  running a command) and a PTY pane: layout, pane ids, models, the shell's
  pid and the editor equal; the client stays (upgrade: it gets the models
  again with ``resync``, the editor session keeps its id and takes more
  edits) or reconnects (crash: the journal of this lineage is recovered
  without the question for the pane that had the file open; another pane,
  or a server of another lineage, still gets the question).
* A session of fm panes only (no process on the PTY host) survives a crash.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started."""
import json
import os
import signal
import stat
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import fm_model as M
    from conmux import proto
    from tests.fs_support import Tree
    from tests.test_fm_server import FmRaw, pause

NAME = "fmp"
#: an EDIT_OPS record: insert "A" at 0 (as in test_fm_edit_e2e.MalformedOps)
REC_A = bytes((9,)) + bytes((1, 1, 0, 0, 1)) + b"A" + bytes((1, 1, 0))


class EdRaw(FmRaw if LINUX else object):
    """FM and EDIT over one raw connection."""

    def __init__(self, path):
        FmRaw.__init__(self, path)
        self.edit_answers = {}
        self.edit_events = []

    def _handle(self, mtype, payload):
        if mtype == proto.EDIT_RESULT:
            req, ok, res = proto.decode_edit_result(payload)
            self.edit_answers[req] = (ok, res)
        elif mtype in (proto.EDIT_DATA, proto.EDIT_EVENT):
            self.edit_events.append((mtype, proto.decode(mtype, payload)))
        else:
            FmRaw._handle(self, mtype, payload)

    def ed_open(self, path, pane, answer=None):
        req = self.next_req()
        body = {"path": path, "pane": pane}
        if answer is not None:
            body["answer"] = answer
        self.send(proto.EDIT, proto.encode_edit(req, proto.ED_OPEN, 0, body))
        self.wait(lambda: req in self.edit_answers, what="ED_OPEN")
        return self.edit_answers.pop(req)

    def ops(self, eid, gen, n=1):
        self.send(proto.EDIT_OPS, proto.encode_edit_ops(eid, gen, REC_A * n))


def wait_for(pred, timeout=support.TIMEOUT, what="condition"):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out waiting for %s" % what)
        pause(0.02)


@unittest.skipUnless(LINUX, "Linux only")
class PersistTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.tree = Tree(prefix="conmux-f6-")
        self.addCleanup(self.tree.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        for d in ("a", "b", "c"):
            self.tree.mkdir(d)
        for n in ("one.txt", "two.txt", "three.bin"):
            self.tree.file(n, b"x" * 100)
        self.tree.file("log.txt", b"".join(b"log line %06d\n" % i for i in range(5000)))
        self.tree.file("doc.txt", b"".join(b"doc line %03d\n" % i for i in range(100)))
        self.log = self.tree.path("log.txt")
        self.doc = self.tree.path("doc.txt")
        self.servers = []
        self.addCleanup(self._stop)

    def _stop(self):
        for s in self.servers:
            s.stop()
        support.kill_conmux(self.env.runtime)

    def start(self):
        srv = support.ServerProc(self.env, NAME, extra_env={
            "SHELL": "/bin/sh", "ENV": "", "PS1": "$ ", "HOME": self.home, "LANG": "C.UTF-8"})
        self.servers.append(srv)
        return srv

    def client(self, size=(120, 40), session=None):
        c = EdRaw(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="attach", size=size, session=session)
        if c.welcome.get("session") is not None:
            c.wait(lambda: c.layout is not None, what="LAYOUT")
        return c

    def control(self):
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def fmdir(self):
        return os.path.join(self.env.statedir(), "fm", NAME)

    def build(self, c, viewer_offset=4096, editor=True):
        """A session "work": a shell pane, fm pane A (rich model, a viewer at
        an offset) and fm pane B (the editor's file in its model)."""
        c.ok("new", support.spawn(self.env, command=["sh"], name="work"))
        c.wait(lambda: c.layout is not None)
        a = c.ok("fm-new", {"cwd": self.tree.root, "right": self.tree.path("a"), "env": []})["pane"]
        b = c.ok("fm-new", {"cwd": self.tree.path("b"), "dir": "v", "env": []})["pane"]
        c.wait(lambda: sum(1 for p in c.layout["panes"] if p.get("kind") == "fm") == 2)
        c.set(a, {"active": 1, "quick": True,
                  "viewer": {"path": self.log, "offset": viewer_offset, "wrap": False},
                  "sides": {"0": {"sort": "size", "desc": True, "view": "brief",
                                  "cursor": "two.txt", "sel": {"one.txt": 100, "three.bin": 100}},
                            "1": {"hide_dot": True, "sel_all": True, "sel": {"x": None}}}})
        patch = {"sides": {"0": {"path": self.tree.root, "cursor": "doc.txt"}}}
        if editor:
            patch["editor"] = {"path": self.doc}
        c.set(b, patch)
        return a, b

    def models(self, ctl, panes):
        return dict((p, ctl.ok("fm-state", {"pane": p})) for p in panes)

    def wait_written(self, ctl, n=1):
        wait_for(lambda: ctl.ok("stats")["fm_persist"]["writes"] >= n
                 and not ctl.ok("stats")["fm_persist"]["armed"]
                 and not ctl.ok("stats")["fm_persist"]["writing"], what="snapshot written")


class Snapshots(PersistTest):
    def test_written_privately_once_and_idle(self):
        srv = self.start()
        c = self.client()
        a, b = self.build(c)
        ctl = self.control()
        self.wait_written(ctl)
        path = os.path.join(self.fmdir(), "work.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        for d in (os.path.dirname(self.fmdir()), self.fmdir()):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual([n for n in os.listdir(self.fmdir()) if n.endswith(".tmp")], [])
        with open(path) as f:
            data = json.load(f)
        self.assertEqual(data["version"], 1)
        self.assertEqual(sorted(e["id"] for e in data["panes"]), sorted([a, b]))
        st = self.models(ctl, [a, b])
        for e in data["panes"]:
            want = dict(st[e["id"]]["model"], shell=False)
            self.assertEqual(e["model"], want)
        # nothing changes: no write, no timer, no CPU
        n = ctl.ok("stats")["fm_persist"]["writes"]
        mtime = os.stat(path).st_mtime_ns
        t0 = support.proc_cpu_ticks(srv.pid)
        pause(2.0)
        self.assertLessEqual(support.proc_cpu_ticks(srv.pid) - t0, 2)
        s = ctl.ok("stats")["fm_persist"]
        self.assertEqual((s["writes"], s["armed"]), (n, False))
        self.assertEqual(os.stat(path).st_mtime_ns, mtime)
        # a change: one write after the delay; a rename moves the file
        c.set(a, {"sides": {"0": {"cursor": "one.txt"}}})
        self.wait_written(ctl, n + 1)
        ctl.ok("rename-session", {"target": "work", "name": "later"})
        wait_for(lambda: os.path.exists(os.path.join(self.fmdir(), "later.json"))
                 and not os.path.exists(path), what="the renamed snapshot")

    def kill_server(self, srv):
        ctl = self.control()
        ctl.command("kill-server", wait=False)
        self.assertEqual(srv.wait(), 0)

    def test_kill_server_then_restore_brings_every_field_back(self):
        srv = self.start()
        c = self.client()
        a, b = self.build(c, viewer_offset=65536 + 17)
        ctl = self.control()
        before = self.models(ctl, [a, b])
        c.set(a, {"sides": {"0": {"sel_add": {"two.txt": 100}}}})   # straight before the stop
        before[a] = ctl.ok("fm-state", {"pane": a})
        self.kill_server(srv)                                       # writes at once
        self.assertTrue(os.path.exists(os.path.join(self.fmdir(), "work.json")))
        srv2 = self.start()
        self.assertTrue(os.path.exists(os.path.join(self.fmdir(), "saved", "work.json")))
        ctl2 = self.control()
        res = ctl2.ok("restore", {"cwd": self.env.root, "env": []})
        self.assertEqual(res["restored"], ["work"])
        c2 = self.client(session="work")
        fms = [p["id"] for p in c2.layout["panes"] if p.get("kind") == "fm"]
        self.assertEqual(len(fms), 2)
        after = self.models(ctl2, fms)
        got = [after[p]["model"] for p in fms]
        want = [dict(before[p]["model"], shell=False) for p in (a, b)]
        self.assertEqual(got, want)                                  # field by field
        self.assertEqual(got[0]["viewer"]["offset"], 65536 + 17)
        self.assertEqual(sorted(got[0]["sides"][0]["sel"]), ["one.txt", "three.bin", "two.txt"])
        self.assertEqual(got[1]["editor"], {"path": self.doc})
        # the pending snapshot went, the restored session is written again
        self.assertFalse(os.path.exists(os.path.join(self.fmdir(), "saved", "work.json")))
        wait_for(lambda: os.path.exists(os.path.join(self.fmdir(), "work.json")),
                 what="the snapshot of the restored session")
        # on attach: the model goes to the client as it is
        self.assertEqual(c2.get(fms[0]), after[fms[0]]["model"])
        self.assertEqual(c2.toasts, [])
        srv2.stop()

    def damage_cases(self):
        def bad_json(path):
            with open(path, "wb") as f:
                f.write(b'{"version": 1, "panes": [')

        def too_new(path):
            with open(path) as f:
                d = json.load(f)
            d["version"] = 99
            with open(path, "w") as f:
                json.dump(d, f)

        def model_too_new(path):
            with open(path) as f:
                d = json.load(f)
            d["panes"][0]["model"]["v"] = 99
            with open(path, "w") as f:
                json.dump(d, f)

        def relative(path):
            with open(path) as f:
                d = json.load(f)
            d["panes"][-1]["model"]["sides"][0]["path"] = "not/absolute"
            with open(path, "w") as f:
                json.dump(d, f)

        def foreign(path):
            os.chmod(path, 0o666)

        def other_server(path):
            with open(path) as f:
                d = json.load(f)
            d["server"] = "elsewhere"
            with open(path, "w") as f:
                json.dump(d, f)
        return [("not JSON", bad_json), ("version 99", too_new), ("model v 99", model_too_new),
                ("relative path", relative), ("writable by others", foreign),
                ("another server", other_server)]

    def test_damaged_foreign_and_too_new_snapshots_give_defaults_and_a_toast(self):
        for what, damage in self.damage_cases():
            with self.subTest(case=what):
                for n in ("work.json", os.path.join("saved", "work.json"),
                          os.path.join("saved", "work.json.damaged")):
                    try:
                        os.unlink(os.path.join(self.fmdir(), n))
                    except OSError:
                        pass
                srv = self.start()
                c = self.client()
                a, b = self.build(c)
                ctl = self.control()
                dirs = dict((p, [s["path"] for s in ctl.ok("fm-state", {"pane": p})["model"]["sides"]])
                            for p in (a, b))
                c.close()
                self.kill_server(srv)
                damage(os.path.join(self.fmdir(), "work.json"))
                srv2 = self.start()
                ctl2 = self.control()
                self.assertEqual(ctl2.ok("restore", {"cwd": self.env.root, "env": []})["restored"],
                                 ["work"])
                c2 = self.client(session="work")
                try:
                    c2.wait(lambda: c2.toasts, what="the toast")
                    self.assertIn("was not used", " ".join(str(x) for x in c2.toasts[0]))
                    fms = [p["id"] for p in c2.layout["panes"] if p.get("kind") == "fm"]
                    for p, old in zip(fms, (a, b)):
                        m = ctl2.ok("fm-state", {"pane": p})["model"]
                        self.assertEqual([s["path"] for s in m["sides"]], dirs[old])  # resurrect's
                        self.assertEqual(m, M.new_model(*dirs[old]))                  # defaults
                    self.assertTrue(os.path.exists(os.path.join(self.fmdir(), "saved",
                                                                "work.json.damaged")))
                    self.assertTrue(srv2.alive())
                finally:
                    c2.close()
                    srv2.stop()


class HandOver(PersistTest):
    def setup_session(self):
        """Two fm panes and a PTY pane; B edits doc.txt (unsaved edits, a
        journal) and runs a command in its companion shell."""
        srv = self.start()
        c = self.client()
        a, b = self.build(c)
        res = c.ed_open(self.doc, b)
        self.assertTrue(res[0], res)
        eid, gen = res[1]["eid"], res[1]["gen"]
        c.ops(eid, gen, 3)
        ctl = self.control()
        size = os.path.getsize(self.doc) + 3
        wait_for(lambda: ctl.ok("edit-status")["sessions"][0]["size"] == size, what="edits")
        c.fm(b, proto.FM_SHELL)
        wait_for(lambda: ctl.ok("fm-state", {"pane": b})["shell"] is not None, what="the shell")
        c.wait(lambda: b in c.mirrors, what="the shell's screen")
        c.type(b, "echo shell-$((6*7)); sleep 300\r")
        c.wait_text(b, "shell-42")
        self.wait_written(ctl)
        return srv, c, ctl, a, b, eid, gen

    def state(self, ctl, c, panes):
        lay = c.layout
        return {"tree": [w["tree"] for w in lay["windows"]],
                "panes": sorted((p["id"], p.get("kind", "pty")) for p in lay["panes"]),
                "models": dict((p, ctl.ok("fm-state", {"pane": p})["model"]) for p in panes),
                "shell": ctl.ok("fm-state", {"pane": panes[1]})["shell"]["pid"],
                "pty": [x["pid"] for x in ctl.ok("list-panes", {"all": True})["panes"]
                        if x["id"] not in panes]}

    def editor(self, ctl):
        s = ctl.ok("edit-status")["sessions"]
        self.assertEqual(len(s), 1, s)
        s = s[0]
        return dict((k, s[k]) for k in ("eid", "gen", "path", "size", "cursor", "anchor", "undo",
                                        "redo", "modified", "unsaved_bytes"))

    def test_upgrade_keeps_fm_panes_shell_editor_and_client(self):
        srv, c, ctl, a, b, eid, gen = self.setup_session()
        before = self.state(ctl, c, [a, b])
        ed = self.editor(ctl)
        n_states = len(c.states)
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", NAME],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + srv.log())
        secs = float(r.stdout.rsplit(",", 1)[1].split()[0])
        sys.stderr.write("\n[upgrade with 2 fm panes, an editor and 2 shells: %.3f s] " % secs)
        ctl2 = self.control()
        self.assertEqual(ctl2.ok("stats")["pid"], srv.pid)
        # the client stayed and got both models again, with resync
        c.wait(lambda: set(s[1] for s in c.states[n_states:]
                           if s[3] == proto.FMS_FULL and s[5].get("resync")) == {a, b},
               what="the resync")
        self.assertFalse(c.closed)
        self.assertEqual(self.state(ctl2, c, [a, b]), before)
        self.assertEqual(self.editor(ctl2), ed)
        # the same editor session takes more edits from the same client
        c.ops(eid, gen, 1)
        wait_for(lambda: self.editor(ctl2)["size"] == ed["size"] + 1, what="an edit after")
        self.assertTrue(srv.alive())

    def crash(self, srv):
        old = srv.pid
        os.kill(old, signal.SIGKILL)
        self.assertTrue(support.wait_exit(old, 10))
        wait_for(lambda: [p for p in support.server_pids(self.env.runtime, NAME) if p != old],
                 what="the new server")
        wait_for(lambda: os.path.exists(self.env.socket(NAME)), what="the socket")

    def test_kill_9_keeps_fm_panes_shell_and_recovers_the_editor(self):
        srv, c, ctl, a, b, eid, gen = self.setup_session()
        before = self.state(ctl, c, [a, b])
        ed = self.editor(ctl)
        self.crash(srv)
        c2 = self.client(session="work")
        ctl2 = self.control()
        self.assertEqual(self.state(ctl2, c2, [a, b]), before)
        self.assertEqual(c2.get(a), before["models"][a])            # on attach
        self.assertEqual(ctl2.ok("edit-status")["sessions"], [])     # the journal is an orphan
        # another pane (its model does not show the file): the question
        ok, res = c2.ed_open(self.doc, a)
        self.assertTrue(ok, res)
        self.assertIn("offer", res)
        # the pane that had it open: recovered without asking
        ok, res = c2.ed_open(self.doc, b)
        self.assertTrue(ok, res)
        self.assertTrue(res.get("auto"), res)
        self.assertEqual(res["recovered"], 3)
        got = self.editor(ctl2)
        for k in ("size", "cursor", "anchor", "undo", "redo", "modified", "unsaved_bytes"):
            self.assertEqual(got[k], ed[k], k)

    def test_a_journal_of_another_lineage_is_still_offered(self):
        srv, c, ctl, a, b, eid, gen = self.setup_session()
        c.close()
        ctl.command("kill-server", wait=False)
        srv.wait()
        self.start()                                # fresh: a new lineage, nothing restored
        c2 = self.client()
        c2.ok("new", support.spawn(self.env, command=["sh"], name="other"))
        c2.wait(lambda: c2.layout is not None)
        p = c2.ok("fm-new", {"cwd": self.tree.root, "env": []})["pane"]
        c2.set(p, {"editor": {"path": self.doc}})   # even when its model shows the file
        ok, res = c2.ed_open(self.doc, p)
        self.assertTrue(ok, res)
        self.assertIn("offer", res)

    def test_a_session_of_fm_panes_only_survives_a_crash(self):
        srv = self.start()
        c = self.client()
        c.ok("new", support.spawn(self.env, command=["sh"], name="files"))
        c.wait(lambda: c.layout is not None)
        shell = c.layout["panes"][0]["id"]
        fm = c.ok("fm-new", {"cwd": self.tree.root, "env": []})["pane"]
        c.ok("kill-pane", {"pane": shell})
        c.wait(lambda: [p["id"] for p in c.layout["panes"]] == [fm], what="fm pane alone")
        c.set(fm, {"sides": {"0": {"cursor": "doc.txt"}}})
        ctl = self.control()
        self.assertEqual(ctl.ok("pty-host")["panes"], 0)
        before = ctl.ok("fm-state", {"pane": fm})["model"]
        pause(0.1)                                  # the model reaches the PTY host
        self.crash(srv)
        c2 = self.client(session="files")
        self.assertEqual([(p["id"], p.get("kind")) for p in c2.layout["panes"]], [(fm, "fm")])
        got = self.control().ok("fm-state", {"pane": fm})["model"]
        self.assertEqual([s["path"] for s in got["sides"]], [s["path"] for s in before["sides"]])


if __name__ == "__main__":
    unittest.main()

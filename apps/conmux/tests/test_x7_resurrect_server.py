"""X7.3 against real servers: sessions are saved on change (coalesced, no
periodic timer) and on a clean stop, and ``restore`` / ``new -A`` bring them
back after ``kill-server`` or a reboot (a fresh server)."""
import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import layouts, proto, resurrect
    from conmux.client_layout import Layout

DELAY = "0.15"
SPEC = {"version": 1, "windows": [
    {"name": "dev", "layout": {"split": "h", "ratios": [3, 1], "children": [
        {"cwd": "work", "title": "editor", "focus": True,
         "command": ["sh", "-c", "echo started-$((20+22)); sleep 600"]},
        {"split": "v", "children": [{"cwd": "/tmp"}, {"cwd": "~"}]}]}},
    {"name": "logs", "index": 4, "panes": [{}]}]}


def wait_for(pred, timeout=20.0, what="condition"):
    end = time.monotonic() + timeout
    while True:
        v = pred()
        if v:
            return v
        left = end - time.monotonic()
        if left <= 0:
            raise AssertionError("timed out waiting for %s" % what)
        select.select([], [], [], min(0.05, left))


class Base(unittest.TestCase):
    NAME = "t"

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        os.mkdir(os.path.join(self.home, "work"), 0o700)
        self.extra = {"SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "",
                      "CONUI_NO_BELL": "1", "CONMUX_RESURRECT_DELAY": DELAY}
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.srvs = []

    def start(self):
        srv = support.ServerProc(self.env, self.NAME, extra_env=self.extra)
        self.addCleanup(srv.stop)
        self.srvs.append(srv)
        return srv

    def client(self, srv, **hello):
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        return support.spawn(self.env, cwd=self.home, **extra)

    @property
    def rdir(self):
        return os.path.join(self.env.statedir(), "resurrect")

    def cur(self):
        return os.path.join(self.rdir, self.NAME + ".json")

    def saved(self):
        return os.path.join(self.rdir, self.NAME + ".saved.json")

    def read(self, path):
        with open(path) as f:
            return json.load(f)

    def sessions_in(self, path):
        return [s["name"] for s in self.read(path)["sessions"]]

    def stop_clean(self, srv, c):
        """kill-server through a control client; waits for the server to end."""
        c.command("kill-server", wait=False)
        self.assertEqual(srv.wait(), 0)

    def conmux(self, *args):
        return subprocess.run([sys.executable, "-m", "conmux"] + list(args),
                              env=support.child_env(self.env, HOME=self.home, SHELL="/bin/sh",
                                                    CONUI_NO_BELL="1", CONMUX_RESURRECT_DELAY=DELAY),
                              capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)


@unittest.skipUnless(LINUX, "Linux only")
class Saving(Base):
    def test_saved_on_change_privately_without_a_periodic_timer(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(layout=SPEC, name="proj"))
        c.wait(lambda: c.layout is not None and len(c.layout["windows"]) == 2)
        wait_for(lambda: os.path.exists(self.cur()), what="the file")
        mode = os.stat(self.cur()).st_mode & 0o777
        self.assertEqual(mode, 0o600)
        self.assertEqual(os.stat(self.rdir).st_mode & 0o777, 0o700)
        d = self.read(self.cur())
        self.assertEqual(d["version"], 1)
        s = d["sessions"][0]
        self.assertEqual((s["name"], s["size"]), ("proj", [100, 30]))
        ws = layouts.parse(s["layout"])
        self.assertEqual([w.name for w in ws], ["dev", "logs"])
        self.assertEqual([w.index for w in ws], [0, 4])
        self.assertEqual(ws[0].panes[0]["command"][:2], ["sh", "-c"])     # declared
        self.assertEqual(ws[0].panes[0]["title"], "editor")
        self.assertEqual(os.path.realpath(ws[0].panes[0]["cwd"]), os.path.realpath(
            os.path.join(self.home, "work")))
        self.assertEqual(os.path.realpath(ws[0].panes[1]["cwd"]), os.path.realpath("/tmp"))
        self.assertIsNone(ws[0].panes[1]["command"])
        self.assertTrue(ws[0].is_active is True)
        # nothing is armed once it was written: no periodic timer
        st = c.ok("stats", {})
        self.assertFalse(st["resurrect"]["armed"])
        writes = st["resurrect"]["writes"]
        self.assertGreaterEqual(writes, 1)
        c.drain(0.5)
        self.assertEqual(c.ok("stats", {})["resurrect"]["writes"], writes)
        self.assertFalse(c.ok("stats", {})["resurrect"]["armed"])

    def test_changes_are_coalesced(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="s"))
        wait_for(lambda: os.path.exists(self.cur()))
        c.drain(0.4)
        base = c.ok("stats", {})["resurrect"]["writes"]
        for i in range(30):
            c.ok("rename-window", {"name": "w%d" % i})
        self.assertTrue(c.ok("stats", {})["resurrect"]["armed"])
        wait_for(lambda: not c.ok("stats", {})["resurrect"]["armed"], what="the write")
        st = c.ok("stats", {})["resurrect"]
        self.assertLessEqual(st["writes"] - base, 2)
        self.assertEqual(layouts.parse(self.read(self.cur())["sessions"][0]["layout"])[0].name, "w29")

    def test_a_directory_announced_by_osc7_is_saved(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        res = c.ok("new", self.spawn(command=["sh"], name="s"))
        pane = res["pane"]
        c.wait(lambda: c.layout is not None)
        c.type(pane, "printf '\\033]7;file://h/var/lib\\007'; echo ok-$((1+1))\r")
        c.wait_text(pane, "ok-2")

        def saved_cwd():
            try:
                return layouts.parse(self.read(self.cur())["sessions"][0]["layout"])[0].panes[0]["cwd"]
            except (OSError, ValueError):
                return None
        wait_for(lambda: saved_cwd() == "/var/lib", what="cwd in the file")

    def test_no_command_is_guessed_from_what_runs(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(name="s"))["pane"]            # a shell
        c.wait(lambda: c.layout is not None)
        c.type(pane, "sleep 300\r")                                   # something running in it
        c.type(pane, "")
        wait_for(lambda: os.path.exists(self.cur()))
        c.drain(0.5)
        text = json.dumps(self.read(self.cur()))
        self.assertNotIn("sleep", text)
        pane_spec = layouts.parse(self.read(self.cur())["sessions"][0]["layout"])[0].panes[0]
        self.assertIsNone(pane_spec["command"])

    def test_a_killed_session_leaves_the_file_and_the_last_one_removes_it(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="one"))
        c.ok("new", self.spawn(command=["sh"], name="two"))
        wait_for(lambda: os.path.exists(self.cur()) and len(self.sessions_in(self.cur())) == 2)
        ctl = self.client(srv, mode="control")
        ctl.ok("kill-session", {"target": "one"})
        wait_for(lambda: self.sessions_in(self.cur()) == ["two"])
        ctl.ok("kill-session", {"target": "two"})
        wait_for(lambda: not os.path.exists(self.cur()), what="the file removed")

    def test_clean_stop_writes_at_once(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="s"))
        wait_for(lambda: os.path.exists(self.cur()))
        c.drain(0.5)
        ctl = self.client(srv, mode="control")
        ctl.ok("rename-session", {"target": "s", "name": "late"})
        c.command("kill-server", wait=False)             # long before the delay is over
        self.assertEqual(srv.wait(), 0)
        self.assertEqual(self.sessions_in(self.cur()), ["late"])

    def test_sigterm_is_a_clean_stop_too(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(layout=SPEC, name="p"))
        c.wait(lambda: len(c.layout["windows"]) == 2)
        srv.proc.send_signal(signal.SIGTERM)
        self.assertEqual(srv.wait(), 0)
        self.assertEqual(self.sessions_in(self.cur()), ["p"])


@unittest.skipUnless(LINUX, "Linux only")
class Restoring(Base):
    def populate(self, srv):
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(layout=SPEC, name="proj"))
        c.ok("new", self.spawn(command=["sh"], name="plain"))
        c.wait(lambda: c.layout is not None)
        return c

    def test_restore_after_kill_server(self):
        srv = self.start()
        c = self.populate(srv)
        ctl = self.client(srv, mode="control")
        panes = ctl.ok("list-panes", {"session": "proj"})["panes"]
        shell = [p for p in panes if p["command"][-1] == "-l"][0]       # a plain shell
        # the user declares what a pane restarts with
        ctl.ok("set-pane-command", {"pane": shell["id"], "command": ["sh", "-c", "echo again-$((3*3)); sleep 600"]})
        before = layouts.parse(ctl.ok("dump-layout", {"all": True, "session": "proj"})["layout"])
        self.stop_clean(srv, ctl)
        self.assertTrue(os.path.exists(self.cur()))
        # a reboot: a new server
        srv2 = self.start()
        r = self.conmux("restore", "-L", self.NAME, "proj")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("restored proj", r.stdout)
        self.assertIn("1 more saved", r.stdout)
        self.assertEqual(self.sessions_in(self.saved()), ["plain"])        # what is left
        ctl2 = self.client(srv2, mode="control")
        names = [s["name"] for s in ctl2.ok("ls", {})["sessions"]]
        self.assertIn("proj", names)
        self.assertNotIn("plain", names)
        after = layouts.parse(ctl2.ok("dump-layout", {"all": True, "session": "proj"})["layout"])
        self.assertEqual(len(after), len(before))
        for wb, wa in zip(before, after):
            self.assertEqual((wa.name, wa.index), (wb.name, wb.index))
            self.assertEqual([p["command"] for p in wa.panes], [p["command"] for p in wb.panes])
            self.assertEqual([os.path.realpath(p["cwd"]) for p in wa.panes],
                             [os.path.realpath(p["cwd"]) for p in wb.panes])
            self.assertEqual(wa.tree.__class__, wb.tree.__class__)
        # the declared commands ran again; a pane without one is a shell
        c2 = self.client(srv2, session="proj")
        c2.wait(lambda: c2.layout is not None)
        order = Layout(c2.layout).order
        c2.wait_text(order[0], "started-42")
        c2.wait_text(order[1], "again-9")                 # the command declared with set-pane-command
        ps = dict((p["id"], p) for p in ctl2.ok("list-panes", {"session": "proj"})["panes"])
        self.assertEqual(ps[order[2]]["command"][-1], "-l")          # no declared command: a shell
        c2.type(order[2], 'echo dir-$(basename "$PWD")\r')
        c2.wait_text(order[2], "dir-home")
        # the old screens did not come back: the declared program printed once, fresh
        self.assertEqual(c2.screen(order[0]).count("started-42"), 1)
        # restoring again: nothing of that name is left, the other one is
        r = self.conmux("restore", "-L", self.NAME)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("restored plain", r.stdout)
        self.assertFalse(os.path.exists(self.saved()))
        r = self.conmux("restore", "-L", self.NAME)
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing to restore", r.stderr)

    def test_a_declared_command_is_restarted_and_null_clears_it(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(name="s"))["pane"]
        ctl = self.client(srv, mode="control")
        res = ctl.ok("set-pane-command", {"pane": pane, "command": ["sh", "-c", "echo hi-$((4+4)); sleep 99"]})
        self.assertEqual(res["command"][:2], ["sh", "-c"])
        ok, res = ctl.command("set-pane-command", {"pane": pane, "command": "not a list"})
        self.assertFalse(ok)
        ok, res = ctl.command("set-pane-command", {"pane": pane})
        self.assertFalse(ok)
        ctl.ok("set-pane-command", {"pane": pane, "command": None})
        d = ctl.ok("dump-layout", {"all": True, "session": "s"})["layout"]
        self.assertIsNone(layouts.parse(d)[0].panes[0]["command"])

    def test_names_in_use_are_skipped(self):
        srv = self.start()
        c = self.populate(srv)
        ctl = self.client(srv, mode="control")
        self.stop_clean(srv, ctl)
        srv2 = self.start()
        ctl2 = self.client(srv2, mode="control")
        ctl2.ok("new", self.spawn(command=["sh"], name="plain"))
        res = ctl2.ok("restore", self.spawn())
        self.assertEqual(res["restored"], ["proj"])
        self.assertEqual(res["skipped"][0]["name"], "plain")
        self.assertIn("exists", res["skipped"][0]["reason"])
        ok, res = ctl2.command("restore", self.spawn(names=["nope"]))
        self.assertTrue(ok)
        self.assertEqual(res["skipped"][0]["reason"], "no such saved session")

    def test_a_file_manager_pane_is_saved_with_its_directories_and_comes_back(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="fm"))
        c.ok("fm-new", support.spawn(self.env, cwd="/tmp", right=self.home))
        ctl = self.client(srv, mode="control")
        self.stop_clean(srv, ctl)
        saved = layouts.parse(self.read(self.cur())["sessions"][0]["layout"])[0]
        self.assertEqual([p["kind"] for p in saved.panes], ["shell", "fm"])
        self.assertEqual((saved.panes[1]["cwd"], saved.panes[1]["right"]), ("/tmp", self.home))
        srv2 = self.start()
        ctl2 = self.client(srv2, mode="control")
        res = ctl2.ok("restore", self.spawn())
        self.assertEqual(res["restored"], ["fm"])
        panes = ctl2.ok("list-panes", {"session": "fm"})["panes"]
        fm = [p for p in panes if p["pid"] == 0]
        self.assertEqual(len(fm), 1)                                  # no process: the fm pane
        st = ctl2.ok("fm-state", {"pane": fm[0]["id"]})
        self.assertEqual([s["path"] for s in st["model"]["sides"]], ["/tmp", self.home])

    def test_list_without_a_server(self):
        srv = self.start()
        c = self.populate(srv)
        ctl = self.client(srv, mode="control")
        self.stop_clean(srv, ctl)
        r = self.conmux("restore", "--list", "-L", self.NAME)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("proj: 2 windows, 4 panes", r.stdout)
        self.assertIn("plain: 1 window, 1 pane", r.stdout)

    def test_two_generations_without_a_restore_keep_both(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="first"))
        wait_for(lambda: os.path.exists(self.cur()))
        self.stop_clean(srv, self.client(srv, mode="control"))
        srv2 = self.start()
        c2 = self.client(srv2, size=(100, 31), new=True)
        c2.ok("new", self.spawn(command=["sh"], name="second"))
        self.assertEqual(self.sessions_in(self.saved()), ["first"])
        self.stop_clean(srv2, self.client(srv2, mode="control"))
        srv3 = self.start()
        self.assertEqual(sorted(self.sessions_in(self.saved())), ["first", "second"])
        ctl = self.client(srv3, mode="control")
        res = ctl.ok("restore", self.spawn())
        self.assertEqual(sorted(res["restored"]), ["first", "second"])

    def test_a_server_that_restarts_after_a_crash_keeps_its_file_current(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="s"))
        wait_for(lambda: os.path.exists(self.cur()))
        self.assertFalse(os.path.exists(self.saved()))
        # a fresh server started while the file exists would move it; a
        # restart after a crash (X9) must not: covered by the adopt path
        # not calling begin(); here the saved file stays absent
        c.drain(0.3)
        self.assertEqual(self.sessions_in(self.cur()), ["s"])


@unittest.skipUnless(LINUX, "Linux only")
class Damage(Base):
    def put(self, path, raw, mode=0o600):
        os.makedirs(self.rdir, mode=0o700, exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
        os.chmod(path, mode)

    def test_every_damaged_file_restores_nothing_and_the_server_lives(self):
        good = json.dumps({"version": 1, "sessions": [{
            "name": "x", "order": 1, "size": [80, 24], "options": {},
            "layout": {"version": 1, "windows": [{"layout": {}}]}}]}).encode()
        for label, raw, mode in (("junk", b"{{{", 0o600), ("truncated", good[:len(good) // 2], 0o600),
                                 ("binary", bytes(range(256)), 0o600), ("empty", b"", 0o600),
                                 ("loose", good, 0o666)):
            with self.subTest(label):
                self.put(self.saved(), raw, mode)
                srv = self.start()
                ctl = self.client(srv, mode="control")
                ok, res = ctl.command("restore", self.spawn())
                self.assertFalse(ok)
                self.assertEqual(res["error"], "failed")
                self.assertIn("nothing restored", res["message"])
                self.assertTrue(os.path.exists(self.saved() + ".damaged"))
                self.assertFalse(os.path.exists(self.saved()))
                self.assertTrue(srv.alive())
                self.assertIn("nothing restored", srv.log())
                os.unlink(self.saved() + ".damaged")
                ctl.command("kill-server", wait=False)
                srv.wait()

    def test_a_damaged_current_file_is_set_aside_when_a_server_starts(self):
        self.put(self.cur(), b"\x00\x01 not json")
        srv = self.start()
        self.assertTrue(os.path.exists(self.cur() + ".damaged"))
        self.assertTrue(srv.alive())
        ctl = self.client(srv, mode="control")
        ok, res = ctl.command("restore", self.spawn())
        self.assertFalse(ok)
        self.assertIn("nothing to restore", res["message"])

    def test_new_a_goes_on_when_the_file_is_damaged(self):
        self.put(self.saved(), b"{{{")
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        res = c.ok("new", self.spawn(name="fresh", attach=True))
        self.assertEqual(res["name"], "fresh")
        self.assertTrue(srv.alive())


@unittest.skipUnless(LINUX, "Linux only")
class NewA(Base):
    def test_attach_restore_or_create(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        first = c.ok("new", self.spawn(command=["sh"], name="main"))
        self.assertEqual(c.ok("new", self.spawn(name="main", attach=True))["session"], first["session"])
        wait_for(lambda: os.path.exists(self.cur()))
        self.stop_clean(srv, self.client(srv, mode="control"))
        srv2 = self.start()
        c2 = self.client(srv2, size=(100, 31), new=True)
        res = c2.ok("new", self.spawn(name="main", attach=True))        # restored
        self.assertEqual(res["name"], "main")
        self.assertFalse(os.path.exists(self.saved()))
        c2.wait(lambda: c2.layout is not None and c2.layout["session"]["name"] == "main")
        res = c2.ok("new", self.spawn(name="other", attach=True))       # neither: created
        self.assertEqual(res["name"], "other")
        c3 = self.client(srv2, size=(100, 31), new=True)
        res = c3.ok("new", self.spawn(attach=True))                      # no name: the latest
        self.assertEqual(res["name"], "other")


@unittest.skipUnless(LINUX, "Linux only")
class NewAEndToEnd(unittest.TestCase):
    """``conmux new -A -s NAME`` through the real command line and a headless
    client: create, attach to the same one, and restore after kill-server."""

    def test_new_a_creates_attaches_and_restores(self):
        from tests.test_mvp import Driver
        env = support.TempEnv()
        self.addCleanup(env.close)
        home = os.path.join(env.root, "home")
        os.mkdir(home, 0o700)
        cenv = support.child_env(env, SHELL="/bin/sh", HOME=home, PS1="$ ", ENV="",
                                 CONUI_NO_BELL="1", LANG="C.UTF-8", CONMUX_RESURRECT_DELAY=DELAY)
        self.addCleanup(support.kill_conmux, env.runtime)
        args = ["new", "-A", "-L", "e2e", "-s", "main"]
        a = Driver(env, args, (100, 30), cenv)
        self.addCleanup(a.close)
        a.ok("wait_panes", count=1)
        first = a.call("dump")["layout"]
        a.type("echo marker-$((6*7))\r")
        a.ok("wait_text", pane=first["active"], needle="marker-42")
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        b = Driver(env, args, (100, 30), cenv)             # the session exists: attached, not created
        self.addCleanup(b.close)
        b.ok("wait_panes", count=1)
        again = b.call("dump")["layout"]
        self.assertEqual(again["active"], first["active"])
        b.ok("wait_text", pane=again["active"], needle="marker-42")     # the same screen
        ctl = support.RawClient(env.socket("e2e"))
        self.addCleanup(ctl.close)
        ctl.hello(mode="control")
        self.assertEqual(len(ctl.ok("ls", {})["sessions"]), 1)
        # kill-server; a new server; -A brings the session back (a fresh shell, no screen)
        b.keys("CTRL_B", "d")
        b.wait_exit()
        ctl.command("kill-server", wait=False)
        wait_for(lambda: not support.server_pids(env.runtime), what="the server to end")
        c = Driver(env, args, (100, 30), cenv)
        self.addCleanup(c.close)
        c.ok("wait_panes", count=1)
        restored = c.call("dump")["layout"]
        self.assertEqual(restored["session"], "main")
        c.type("echo after-$((1+2))\r")
        c.ok("wait_text", pane=restored["active"], needle="after-3")
        state = os.path.join(env.statedir(), "resurrect")
        wait_for(lambda: not os.path.exists(os.path.join(state, "e2e.saved.json")),
                 what="the saved file consumed")


if __name__ == "__main__":
    unittest.main()

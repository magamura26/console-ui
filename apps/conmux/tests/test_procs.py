"""X7.8: the process panel. ``pane-procs`` (tree from the pane's shell pid
under the PTY host, CPU and RSS from /proc, control characters made visible,
nothing read between requests), ``conmux list-panes --procs --json``, and
the overlay in the client (registry entry with key, menu item and palette
entry)."""
import os
import sys
import threading
import time
import unittest

from tests import support
from tests.scripting_support import LINUX, ServerBase, real_client, spawn  # noqa: F401
from tests.fake_server import make_client, row_text
from tests.test_stats import serve_replies

from conmux import client_commands as C

if LINUX:
    from conmux import procs


# a process whose name (PR_SET_NAME) and arguments hold escape sequences, C1 controls and bad bytes
INNER = "import ctypes, time\nctypes.CDLL(None).prctl(15, b'ev\\x1b[31mil\\x07', 0, 0, 0)\ntime.sleep(60)\n"
EVIL = ("import os, sys\n"
        "os.execv(sys.executable, [sys.executable, '-c', %r, 'arg\\x1b]0;x\\x07\\x9b2J'])\n" % INNER)


@unittest.skipUnless(LINUX, "Linux only")
class TestPure(unittest.TestCase):
    def test_tree_order_and_reparented(self):
        # pid -> (name, state, ppid, session, ticks, threads, start, rss)
        def p(ppid, sid):
            return ("x", "S", ppid, sid, 0, 1, 0, 0)
        procs_ = {10: p(1, 10), 11: p(10, 10), 12: p(10, 10), 13: p(11, 10), 40: p(1, 10),
                  41: p(40, 10), 50: p(1, 50)}
        got = procs.tree_of(10, procs_)
        self.assertEqual(got, [(10, 0), (11, 1), (13, 2), (12, 1), (40, 1), (41, 2)])
        self.assertEqual(procs.tree_of(999, procs_), [])
        self.assertEqual(procs.tree_of(50, procs_), [(50, 0)])

    def test_stat_of_a_name_with_parentheses_and_spaces(self):
        me = os.getpid()
        self.assertEqual(procs._stat(me)[2], os.getppid())
        self.assertIsNone(procs._stat(2 ** 22 + 12345))

    def test_a_tree_is_bounded(self):
        many = dict((i, ("x", "S", 1 if i == 10 else 10, 10, 0, 1, 0, 0)) for i in range(10, 5000))
        self.assertEqual(len(procs.tree_of(10, many)), procs.TREE_MAX)


@unittest.skipUnless(LINUX, "Linux only")
class TestServer(ServerBase):
    command = ["sh", "-c", "sleep 31 & sleep 32; echo no"]

    def wait_tree(self, pane=None, n=3):
        """The tree once it has ``n`` processes (the shell starts them)."""
        pane = self.pane if pane is None else pane
        deadline = time.monotonic() + 15
        while True:
            res = self.a.ok("pane-procs", {"pane": pane})
            procs_ = res["panes"][0]["procs"]
            if len(procs_) >= n:
                return res
            self.assertLess(time.monotonic(), deadline, procs_)
            self.a.pump(0.1)

    def test_tree_of_the_shell(self):
        res = self.wait_tree()
        pa = res["panes"][0]
        self.assertEqual((pa["pane"], pa["alive"]), (self.pane, True))
        shell = pa["procs"][0]
        self.assertEqual((shell["depth"], shell["name"]), (0, "sh"))
        self.assertEqual(shell["pid"], pa["pid"])
        kids = pa["procs"][1:]
        self.assertEqual(sorted(k["name"] for k in kids), ["sleep", "sleep"])
        self.assertTrue(all(k["depth"] == 1 and k["ppid"] == shell["pid"] for k in kids))
        self.assertEqual(sorted(k["cmdline"] for k in kids), ["sleep 31", "sleep 32"])
        for q in pa["procs"]:
            for key in ("pid", "ppid", "depth", "name", "cmdline", "state", "threads", "cpu_ticks",
                        "cpu_s", "cpu_pct_avg", "rss_kb", "age_s"):
                self.assertIn(key, q)
            self.assertGreater(q["rss_kb"], 100)
        self.assertGreater(res["clk_tck"], 0)
        self.assertGreater(res["t"], 0)
        # the same pids the pane's list says, as the shell's pid of list-panes
        lp = [x for x in self.a.ok("list-panes")["panes"] if x["id"] == self.pane][0]
        self.assertEqual(lp["pid"], shell["pid"])

    def test_cpu_between_two_samples(self):
        pane = self.new_pane(["python3", "-c", "while True: pass"])
        a = self.wait_tree(pane, 1)
        deadline = time.monotonic() + 20
        t0 = a["t"]
        while True:
            b = self.a.ok("pane-procs", {"pane": pane})
            if b["t"] - t0 >= 0.5:
                break
            self.assertLess(time.monotonic(), deadline)
            self.a.pump(0.1)
        qa, qb = a["panes"][0]["procs"][0], b["panes"][0]["procs"][0]
        pct = (qb["cpu_ticks"] - qa["cpu_ticks"]) / float(b["clk_tck"]) / (b["t"] - a["t"]) * 100
        self.assertGreater(qb["cpu_ticks"], qa["cpu_ticks"])
        self.assertGreater(pct, 1.0)           # the box is shared: a busy loop may get a fraction
        self.assertLess(pct, 150.0)
        self.assertGreater(qb["cpu_pct_avg"], 0.5)

    def test_processes_are_data(self):
        pane = self.new_pane(["python3", "-c", EVIL])
        deadline = time.monotonic() + 15
        while True:
            res = self.a.ok("pane-procs", {"pane": pane})
            q = res["panes"][0]["procs"]
            if q and q[0]["name"].startswith("ev"):
                break
            self.assertLess(time.monotonic(), deadline, q)
            self.a.pump(0.1)
        q = q[0]
        for field in ("name", "cmdline"):
            for bad in ("\x1b", "\x07", "\x9b"):
                self.assertNotIn(bad, q[field], field)
        self.assertTrue(q["name"].startswith("ev"))
        self.assertIn("arg␛]0;x␇", q["cmdline"])   # ESC and BEL as control pictures
        self.assertIn("\ufffd2J", q["cmdline"])            # the lone 0x9b byte
        res = self.a.ok("pane-procs", {"pane": pane})
        import json
        json.dumps(res).encode("ascii")

    def test_scopes_and_dead_panes(self):
        pane2 = self.new_pane(["sh", "-c", "exit 0"], wait=False)
        self.a.wait(lambda: pane2 in self.a.exits, what="exit")
        res = self.a.ok("pane-procs", {"all": True})
        self.assertEqual([p["pane"] for p in res["panes"]], [self.pane])
        res = self.a.ok("pane-procs", {})              # the active pane
        self.assertEqual(res["panes"][0]["pane"], self.pane)
        ok, err = self.a.command("pane-procs", {"pane": 999})
        self.assertEqual((ok, err["error"]), (False, "no-such-pane"))
        res = self.a.ok("pane-procs", {"pane": "0:0.0"})     # a target string
        self.assertEqual(res["panes"][0]["pane"], self.pane)

    def test_remain_on_exit_pane_has_no_processes(self):
        self.a.ok("set-option", {"name": "remain-on-exit", "value": True})
        pane2 = self.new_pane(["sh", "-c", "exit 0"], wait=False)
        self.a.wait(lambda: pane2 in self.a.exits, what="exit")
        res = self.a.ok("pane-procs", {"pane": pane2})
        self.assertEqual(res["panes"], [{"pane": pane2, "pid": 0, "alive": False, "procs": []}])

    def test_read_only_clients_see_their_session_only(self):
        ro = self.client(mode="attach", readonly=True, size=(80, 25))
        ok, res = ro.command("pane-procs", {"all": True})
        self.assertTrue(ok, res)
        other = self.a.ok("new", spawn(self.env, command=["sh"], name="other"))
        ok, res = ro.command("pane-procs", {"pane": other["pane"]})
        self.assertEqual((ok, res["error"]), (False, "no-such-pane"))
        ok, res = ro.command("pane-procs", {"all": True})
        self.assertEqual([p["pane"] for p in res["panes"]], [self.pane])

    def test_no_timer_and_no_work_between_requests(self):
        self.wait_tree()
        deadline = time.monotonic() + 15
        while self.a.ok("stats")["timers"]:
            self.assertLess(time.monotonic(), deadline)
            self.a.pump(0.2)
        p1 = self.a.ok("stats")["passes"]
        self.a.pump(1.0)
        st = self.a.ok("stats")
        self.assertEqual((st["timers"], st["passes"] - p1), (0, 1))

    def test_signals_are_not_sent_and_there_is_no_such_command(self):
        for name in ("kill-process", "signal", "pane-signal"):
            ok, err = self.a.command(name, {"pid": 1})
            self.assertEqual((ok, err["error"]), (False, "unknown-command"))


@unittest.skipUnless(LINUX, "Linux only")
class TestListPanesProcs(ServerBase):
    command = ["sh", "-c", "sleep 33 & sleep 34; echo no"]

    def test_json_with_procs(self):
        deadline = time.monotonic() + 15
        while True:
            panes = self.cli.json("list-panes", "--procs", "--json")
            if len(panes[0]["procs"]) >= 3:
                break
            self.assertLess(time.monotonic(), deadline)
            self.a.pump(0.1)
        p = panes[0]
        self.assertEqual(p["id"], self.pane)
        self.assertEqual(p["procs"][0]["pid"], p["pid"])
        self.assertEqual(sorted(q["name"] for q in p["procs"]), ["sh", "sleep", "sleep"])
        # text form: the tree, indented
        r = self.cli.run("list-panes", "--procs")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = r.stdout.decode()
        self.assertIn("\n    %d sh -c " % p["pid"], text)
        self.assertRegex(text, r"\n      \d+ sleep 3[34]\n")
        self.assertNotIn("\x1b", text)
        # the list without --procs has no procs key
        self.assertNotIn("procs", self.cli.json("list-panes", "--json")[0])


PROCS = {"t": 50.0, "clk_tck": 100, "page_kb": 4, "panes": [
    {"pane": 1, "pid": 300, "alive": True, "procs": [
        {"pid": 300, "ppid": 1, "depth": 0, "name": "bash", "cmdline": "bash -l", "state": "S",
         "threads": 1, "cpu_ticks": 100, "cpu_s": 1.0, "cpu_pct_avg": 0.5, "rss_kb": 3000,
         "age_s": 200.0},
        {"pid": 301, "ppid": 300, "depth": 1, "name": "python3", "cmdline": "python3 busy.py",
         "state": "R", "threads": 2, "cpu_ticks": 500, "cpu_s": 5.0, "cpu_pct_avg": 2.5,
         "rss_kb": 20480, "age_s": 200.0}]},
    {"pane": 2, "pid": 0, "alive": False, "procs": []}]}


class TestOverlay(unittest.TestCase):
    def open(self):
        from conmux import client_overlays as O
        app, fs = make_client(self, cols=100, rows=30)
        self.addCleanup(setattr, O.Panel, "INTERVAL", O.Panel.INTERVAL)
        O.Panel.INTERVAL = 0.05
        count = [0]

        def result(args):
            count[0] += 1
            res = dict(PROCS, t=50.0 + count[0])
            res["panes"] = [dict(PROCS["panes"][0], procs=[dict(q) for q in PROCS["panes"][0]["procs"]]),
                            PROCS["panes"][1]]
            res["panes"][0]["procs"][1]["cpu_ticks"] = 500 + 50 * count[0]       # 50 ticks a second
            return res
        seen = serve_replies(app, fs, {"pane-procs": result})
        shots = []

        def shot_then_close():
            if count[0] < 3:
                return
            app.repaint()
            shots.append([row_text(app.screen, y) for y in range(app.rows)])
            app.transport.feed("ESCAPE")
            handle.cancel()
        handle = app.call_every(0.03, shot_then_close)
        app.registry.get("processes").handler(app)
        return app, seen, shots

    def test_registry_entry(self):
        reg = C.Registry(C.default_commands())
        cmd = reg.get("processes")
        self.assertEqual((cmd.menu, cmd.key), ("View", "P"))
        self.assertEqual(reg.prefix_table()["P"], "processes")
        app, fs = make_client(self)
        self.assertTrue(cmd.enabled(app))
        items = [i for _n, items in app.registry.menubar(app, lambda cid: None) for i in items
                 if i["command"] == "processes"]
        self.assertEqual([(i["hint"], i["disabled"]) for i in items], [("Ctrl+B P", False)])
        self.assertIn("View: Processes", [e[0] for e in app.registry.palette(app, lambda c: None)])

    def test_overlay_shows_the_tree_with_cpu_and_rss(self):
        app, seen, shots = self.open()
        text = "\n".join(shots[0])
        self.assertIn("pane 1", text)
        self.assertIn("python3 busy.py", text)
        self.assertRegex(text, r"301\s+50\.0\s+20\.0M")          # 50 ticks/s of 100 = 50 %, 20480 kB
        self.assertRegex(text, r"300\s+0\.0\s")                  # no ticks since the last sample
        self.assertIn("  python3 busy.py", text)                 # indented under its parent
        self.assertTrue(all(cmd == "pane-procs" for cmd, _a in seen))
        self.assertEqual(seen[0][1], {"pane": 1})

    def test_closing_stops_the_requests(self):
        app, seen, shots = self.open()
        n = len(seen)
        threading.Event().wait(0.25)
        app._run_timers()
        self.assertEqual(len(seen), n)


@unittest.skipUnless(LINUX, "Linux only")
class TestOverlayAgainstARealServer(unittest.TestCase):
    def test_the_overlay_shows_the_panes_processes(self):
        from conmux import client_overlays as O
        app, srv, env = real_client(self)
        self.addCleanup(setattr, O.Panel, "INTERVAL", O.Panel.INTERVAL)
        O.Panel.INTERVAL = 0.05
        for k in "sleep 47 &":
            app._dispatch(k)
        app._dispatch("ENTER")
        app.conn.flush()
        shots = []

        def look():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "sleep 47" in text and "processes" in text:
                shots.append(text)
                app.transport.feed("ESCAPE")
                h.cancel()
        h = app.call_every(0.05, look)
        app._dispatch("CTRL_B")
        app._dispatch("P")
        self.assertTrue(shots, "the overlay never showed the sleep")
        text = shots[0]
        self.assertRegex(text, r"\n.*\d+\s+[0-9.]+\s+[0-9.]+[KM]\s+S\s+1\s+sh")
        self.assertRegex(text, r"\d+\s+[0-9.]+\s+[0-9.]+[KM]\s+S\s+1\s+  sleep 47")
        self.assertIn("a: all panes of the session", text)
        # the toggle asks for the session's panes
        shots2 = []

        def look2():
            app.repaint()
            text2 = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "this pane only" in text2 and "pane 1" in text2:
                shots2.append(text2)
                app.transport.feed("ESCAPE")
                h2.cancel()
        h2 = app.call_every(0.05, look2)
        app.transport.feed("a")
        app._dispatch("CTRL_B")
        app._dispatch("P")
        self.assertTrue(shots2)


if __name__ == "__main__":
    unittest.main()

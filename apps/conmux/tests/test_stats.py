"""X7.12: statistics. The ``stats`` command (per pane counters, per client
key-to-frame samples, RSS of the server and the PTY host), ``conmux stats``
(text, --json, --interval), the overlay in the client (registry entry with
key, menu item and palette entry), and that none of it costs anything while
nobody asks: the server arms no timer and does no work between requests."""
import json
import re
import sys
import threading
import time
import unittest

from tests import support
from tests.scripting_support import LINUX, Cli, ServerBase, real_client, spawn  # noqa: F401
from tests.fake_server import (FakeServer, compose, make_client, row_text,  # noqa: F401
                               three_panes)

from conmux import client_commands as C
from conmux import stats as stats_mod


class TestPure(unittest.TestCase):
    def test_ring_quantiles(self):
        r = stats_mod.Ring(8)
        self.assertEqual(r.quantiles(), {"n": 0, "p50": 0, "p99": 0, "max": 0})
        for v in (0.001, 0.002, 0.003, 0.004):
            r.add(v)
        q = r.quantiles()
        self.assertEqual((q["n"], q["p50"], q["max"]), (4, 3000.0, 4000.0))
        for i in range(100):                     # wraps: the last 8 only
            r.add(0.010)
        q = r.quantiles()
        self.assertEqual((q["n"], q["p50"], q["p99"], q["max"]), (8, 10000.0, 10000.0, 10000.0))

    def test_human(self):
        self.assertEqual(stats_mod.human(0), "0")
        self.assertEqual(stats_mod.human(999), "999")
        self.assertEqual(stats_mod.human(2048), "2.0K")
        self.assertEqual(stats_mod.human(5 * 1024 * 1024), "5.0M")

    def sample(self, t, bytes_, feed_s, frame_bytes):
        return {"t": t, "pid": 1, "rss_kb": 2000, "uptime": 65, "clients": 1, "sessions": 1,
                "frames": 5, "full_frames": 1, "frame_bytes": 100, "passes": 9, "timers": 0,
                "errors": 0, "host": {"pid": 7, "rss_kb": 3000},
                "panes": [{"id": 4, "size": [80, 24], "dead": False, "title": "t\x1b[31m",
                           "bytes": bytes_, "feeds": 3, "feed_s": feed_s, "frames": 2,
                           "frame_bytes": frame_bytes, "age": 10.0,
                           "history": {"warm_rows": 5, "cold_rows": 6},
                           "spill": {"lines": 7}}],
                "recorder": {"rings": {"4": {"fill": 0.25}}},
                "client_stats": [{"id": 3, "mode": "attach", "session": "s", "readonly": False,
                                  "key_us": {"n": 4, "p50": 900.0, "p99": 2500.0, "max": 3000.0}}]}

    def test_rates_from_two_samples_and_averages(self):
        a, b = self.sample(100.0, 1000, 0.010, 500), self.sample(102.0, 5000, 0.050, 2500)
        r = stats_mod.rates(b, a)[4]
        self.assertEqual((r["in"], r["out"], r["basis"]), (2000.0, 1000.0, "interval"))
        self.assertAlmostEqual(r["feed"], 20.0)
        r = stats_mod.rates(b, None)[4]
        self.assertEqual(r["basis"], "average")
        self.assertAlmostEqual(r["in"], 500.0)

    def test_lines_are_plain_text(self):
        a, b = self.sample(100.0, 1000, 0.010, 500), self.sample(102.0, 5000, 0.050, 2500)
        lines = stats_mod.format_lines(b, a, local=[0.001, 0.002, 0.003])
        text = "\n".join(lines)
        self.assertNotIn("\x1b", text)
        self.assertIn("PTY host pid 7", text)
        self.assertIn("2.0K", text)                       # in B/s
        self.assertIn("25%", text)                        # ring fill
        self.assertIn("900 us", text)                     # server p50 of the client
        self.assertIn("2.5 ms", text)                     # and its p99
        self.assertIn("This client", text)
        self.assertIn("1m05s", text)
        self.assertTrue(all(len(x) < 140 for x in lines))


@unittest.skipUnless(LINUX, "Linux only")
class TestServerStats(ServerBase):
    def test_pane_counters(self):
        self.sh("seq 1 3000; echo done$((1+1))", "done2")
        self.a.type(self.pane, "echo typed\r")             # INPUT, so a key-to-frame sample
        self.a.wait(lambda: self.a.acks.get(self.pane, 0) >= self.a._seq, what="the echo")
        st = self.a.ok("stats")
        p = [x for x in st["panes"] if x["id"] == self.pane][0]
        self.assertGreater(p["bytes"], 10000)
        self.assertGreater(p["feed_s"], 0.0)
        self.assertGreater(p["frames"], 0)
        self.assertGreater(p["frame_bytes"], 100)
        self.assertGreater(p["age"], 0.0)
        self.assertGreater(p["history"]["warm_rows"] + p["history"]["cold_rows"], 1000)
        self.assertIn(str(self.pane), st["recorder"]["rings"])           # ring fill
        fill = st["recorder"]["rings"][str(self.pane)]["fill"]
        self.assertTrue(0.0 <= fill <= 1.0)
        # per client: this client typed, so its ring has samples
        me = [c for c in st["client_stats"] if c["id"] == self.a.welcome["client_id"]][0]
        self.assertGreater(me["key_us"]["n"], 0)
        self.assertGreater(me["key_us"]["p99"], 0)
        self.assertLessEqual(me["key_us"]["p50"], me["key_us"]["p99"])
        self.assertEqual(me["mode"], "attach")
        self.assertGreater(st["rss_kb"], 1000)
        if st["pty_host"]:
            self.assertEqual(st["host"]["pid"], st["pty_host"])
            self.assertGreater(st["host"]["rss_kb"], 1000)
        # the monotonic time of the sample rises
        st2 = self.a.ok("stats")
        self.assertGreater(st2["t"], st["t"])

    def test_each_client_has_its_own_samples(self):
        b = self.client(mode="attach", size=(60, 20))
        b.type(self.pane, "x")
        b.wait_text(self.pane, "x")
        st = self.a.ok("stats")
        by = dict((c["id"], c) for c in st["client_stats"])
        self.assertEqual(by[b.welcome["client_id"]]["key_us"]["n"], 1)
        self.assertEqual(by[self.a.welcome["client_id"]]["key_us"]["n"], 0)

    def test_read_only_clients_may_ask(self):
        ro = self.client(mode="attach", readonly=True, size=(80, 25))
        ok, res = ro.command("stats")
        self.assertTrue(ok, res)
        self.assertTrue([c for c in res["client_stats"] if c["readonly"]])

    def test_nothing_runs_between_requests(self):
        # quiet: let any housekeeping finish, then two samples a while apart
        deadline = time.monotonic() + 15
        while self.a.ok("stats")["timers"]:
            self.assertLess(time.monotonic(), deadline)
            self.a.pump(0.2)
        p1 = self.a.ok("stats")["passes"]
        self.a.pump(1.0)
        st = self.a.ok("stats")
        self.assertEqual((st["timers"], st["passes"] - p1), (0, 1))     # only our request woke it
        self.assertEqual(st["ui_modules"], [])


@unittest.skipUnless(LINUX, "Linux only")
class TestCli(ServerBase):
    command = ["sh", "-c", "while :; do echo busy; done"]

    def test_text_and_json(self):
        self.a.wait_text(self.pane, "busy")
        r = self.cli.run("stats")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = r.stdout.decode()
        self.assertIn("server pid", text)
        self.assertIn("averages since each pane started", text)
        self.assertIn("Key to frame", text)
        doc = self.cli.json("stats", "--json")
        self.assertEqual(doc["panes"][0]["id"], self.pane)
        self.assertIn(str(self.pane), doc["rates"])
        self.assertEqual(doc["rates"][str(self.pane)]["basis"], "average")
        self.assertGreater(doc["rates"][str(self.pane)]["in"], 0)

    def test_interval_gives_rates_over_the_interval(self):
        self.a.wait_text(self.pane, "busy")
        r = self.cli.run("stats", "--interval", "0.5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("per second over the last 0.", r.stdout.decode())
        doc = self.cli.json("stats", "--json", "--interval", "0.5")
        rate = doc["rates"][str(self.pane)]
        self.assertEqual(rate["basis"], "interval")
        self.assertGreater(rate["in"], 1000)           # a flood of "busy" lines
        self.assertGreater(rate["feed"], 0)

    def test_loads_no_ui_module(self):
        import subprocess
        code = ("import sys\nfrom conmux import cli\nst = cli.main(['stats', '-L', %r])\n"
                "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
                "sys.stderr.write('MODULES ' + ','.join(bad) + '\\n')\nsys.exit(st)\n" % self.name)
        r = subprocess.run([sys.executable, "-c", code], env=support.child_env(self.env),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                           cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.decode().strip(), "MODULES")


class TestRegistry(unittest.TestCase):
    def test_stats_is_in_the_registry_with_key_menu_and_palette(self):
        reg = C.Registry(C.default_commands())
        cmd = reg.get("stats")
        self.assertEqual((cmd.menu, cmd.key), ("View", "I"))
        self.assertTrue(callable(cmd.handler))
        self.assertEqual(reg.prefix_table()["I"], "stats")
        app, fs = make_client(self)
        self.assertTrue(cmd.enabled(app))
        items = [i for name, items in app.registry.menubar(app, lambda cid: None) for i in items
                 if i["command"] == "stats"]
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0]["disabled"])
        self.assertEqual(items[0]["hint"], "Ctrl+B I")
        labels = [e[0] for e in app.registry.palette(app, lambda cid: None)]
        self.assertIn("View: Statistics", labels)


def serve_replies(app, fs, results, secs=0.02):
    """Answer the COMMANDs the client sends while a modal overlay runs (the
    overlay blocks the test's thread; a timer on the app's own loop plays the
    server). ``results``: command name -> result dict or fn(args)."""
    seen = []

    def serve():
        for name, d in fs.take():
            if name == "COMMAND":
                req, cmd, args = d
                seen.append((cmd, args))
                res = results[cmd]
                fs.reply(req, True, res(args) if callable(res) else res)
        app.on_readable()
    app.call_every(secs, serve)
    return seen


class TestOverlay(unittest.TestCase):
    def sample(self, n):
        return {"t": 100.0 + n, "pid": 42, "rss_kb": 9000, "uptime": 5, "clients": 1,
                "sessions": 1, "frames": 5 * n, "full_frames": 1, "frame_bytes": 100 * n,
                "passes": 9, "timers": 0, "errors": 0, "host": {"pid": 0, "rss_kb": 0},
                "panes": [{"id": 1, "size": [26, 24], "dead": False, "title": "x",
                           "bytes": 1000 * n, "feeds": n, "feed_s": 0.001 * n, "frames": n,
                           "frame_bytes": 100 * n, "age": 5.0,
                           "history": {"warm_rows": 11, "cold_rows": 22}, "spill": None}],
                "recorder": {"rings": {}}, "client_stats": [
                    {"id": 1, "mode": "attach", "session": "main", "readonly": False,
                     "key_us": {"n": 3, "p50": 700.0, "p99": 1800.0, "max": 2000.0}}]}

    def run_overlay(self, readonly=False):
        from conmux import client_overlays as O
        app, fs = make_client(self, cols=100, rows=30, readonly=readonly)
        self.addCleanup(setattr, O.Panel, "INTERVAL", O.Panel.INTERVAL)
        O.Panel.INTERVAL = 0.05
        count = [0]

        def result(args):
            count[0] += 1
            return self.sample(count[0])
        seen = serve_replies(app, fs, {"stats": result})
        shots = []

        def shot_then_close():
            if count[0] < 3:
                return
            app.repaint()
            shots.append([row_text(app.screen, y) for y in range(app.rows)])
            app.transport.feed("ESCAPE")
            handle.cancel()
        handle = app.call_every(0.03, shot_then_close)
        app.registry.get("stats").handler(app)
        return app, fs, seen, shots, count

    def test_overlay_shows_the_table_and_polls_while_open(self):
        app, fs, seen, shots, count = self.run_overlay()
        self.assertTrue(shots)
        text = "\n".join(shots[0])
        self.assertIn("conmux statistics", text)
        self.assertIn("server pid 42", text)
        self.assertIn("per second over the last 1.0 s", text)     # rates from two samples
        self.assertIn("1.0K", text)                              # 1000 B in a second
        self.assertIn("700 us", text)
        self.assertIn("main", text)
        self.assertTrue(all(cmd == "stats" for cmd, _a in seen))
        self.assertGreaterEqual(len(seen), 3)

    def test_closing_stops_the_requests_and_the_timer(self):
        app, fs, seen, shots, count = self.run_overlay()
        n = len(seen)
        threading.Event().wait(0.25)                        # time for a refresh that must not come
        app._run_timers()
        self.assertEqual(fs.take(), [])
        self.assertEqual(len(seen), n)
        self.assertEqual([t for _w, _s, t in app._timers if not t.cancelled and t.fn.__name__ in
                          ("tick", "refresh")], [])

    def test_a_read_only_client_may_open_it(self):
        app, fs, seen, shots, count = self.run_overlay(readonly=True)
        self.assertIn("conmux statistics", "\n".join(shots[0]))


@unittest.skipUnless(LINUX, "Linux only")
class TestOverlayAgainstARealServer(unittest.TestCase):
    """The real client app (headless) with its socket on the loop, the real
    server: the overlay shows what the server measured, and costs nothing
    once closed."""

    def test_overlay(self):
        from conmux import client_overlays as O
        app, srv, env = real_client(self)
        conn = app.conn
        self.addCleanup(setattr, O.Panel, "INTERVAL", O.Panel.INTERVAL)
        O.Panel.INTERVAL = 0.05
        for k in "echo hi":
            app._dispatch(k)
        app._dispatch("ENTER")
        conn.flush()
        shots = []

        def look():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if ("This client, key sent to frame received: p50" in text
                    and re.search(r"1 attach\s+work\s+[0-9.]+ (us|ms)", text)):
                shots.append(text)
                app.transport.feed("ESCAPE")
                h.cancel()
        h = app.call_every(0.05, look)
        app._dispatch("CTRL_B")
        app._dispatch("I")
        self.assertTrue(shots, "the overlay never showed the server's numbers")
        text = shots[0]
        self.assertIn("server pid %d" % srv.pid, text)
        self.assertRegex(text, r"\n.*?\s1\s+[0-9.]+K?\s")           # the pane's row
        self.assertIn("attach", text)
        self.assertIn("This client, key sent to frame received: p50", text)
        # closed: no timer of the overlay is left, no request goes out
        for _ in range(3):
            app._run_timers()
        self.assertEqual([t for _w, _s, t in app._timers if not t.cancelled
                          and getattr(t.fn, "__name__", "") in ("tick", "refresh")], [])
        conn.flush()
        self.assertEqual(conn.pending, 0)


if __name__ == "__main__":
    unittest.main()

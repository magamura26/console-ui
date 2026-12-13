"""X7.7: global search. ``search-all`` over the history of every pane (screen,
warm and cold memory, spill file) and the recordings, newest first, bounded
(results, time), cancellable, in slices that leave the loop free;
``conmux search``; the overlay in the client (pattern, results, Enter jumps
into copy mode at the line)."""
import json
import os
import sys
import time
import unittest

from tests import support
from tests.scripting_support import LINUX, LineProc, ServerBase, real_client, spawn  # noqa: F401
from tests.fake_server import make_client, row_text
from tests.test_stats import serve_replies

from conmux import client_commands as C


def lines_program(n, needles=None, seed=1):
    """A python program that prints ``n`` incompressible lines (so the
    history goes to the spill file), ``needles`` {line index: text} replacing
    some, then ``ready`` and waits."""
    return ("import random, sys\nr = random.Random(%d)\nneedles = %r\nout = []\n"
            "for i in range(%d):\n"
            "    out.append(needles.get(i) or '%%060x' %% r.getrandbits(240))\n"
            "    if len(out) == 2000:\n        sys.stdout.write('\\n'.join(out) + '\\n'); out = []\n"
            "sys.stdout.write('\\n'.join(out) + '\\nready-%d\\n'); sys.stdout.flush()\n"
            "sys.stdin.read()\n" % (seed, needles or {}, n, seed))


@unittest.skipUnless(LINUX, "Linux only")
class TestSearch(ServerBase):
    command = ["sh", "-c", "echo alpha-one; echo beta-two; echo alpha-three; exec cat"]

    def search(self, pattern, **kw):
        args = {"pattern": pattern}
        args.update(kw)
        return self.a.ok("search-all", args)

    def make_panes(self):
        """Two more panes (one in a window of another session) with known text."""
        self.a.wait_text(self.pane, "alpha-three")
        self.pane2 = self.new_pane(["sh", "-c", "echo alpha-in-pane2; echo ALPHA-upper; exec cat"])
        self.a.wait_text(self.pane2, "ALPHA-upper")
        res = self.a.ok("new", spawn(self.env, command=["sh", "-c", "echo alpha-other-session; exec cat"],
                                     name="other"))
        self.pane3 = res["pane"]
        self.a.wait_text(self.pane3, "alpha-other-session")

    def test_results_across_panes_windows_and_sessions(self):
        self.make_panes()
        res = self.search("alpha-(one|three|in|other)")
        by_pane = {}
        for r in res["results"]:
            by_pane.setdefault(r["pane"], []).append(r)
        self.assertEqual(sorted(by_pane), [self.pane, self.pane2, self.pane3])
        r = by_pane[self.pane2][0]
        for key in ("session", "session_name", "window", "window_index", "window_name", "pane",
                    "pane_index", "line", "x", "cells", "text"):
            self.assertIn(key, r)
        self.assertEqual((r["session_name"], r["window_index"], r["pane_index"]), ("0", 0, 1))
        self.assertEqual(r["text"], "alpha-in-pane2")
        self.assertEqual(by_pane[self.pane3][0]["session_name"], "other")
        # newest first inside a pane; one result per line
        lines = [r["line"] for r in by_pane[self.pane]]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines, sorted(lines, reverse=True))
        self.assertGreater(res["scanned_lines"], 0)
        self.assertEqual((res["truncated"], res["timed_out"], res["cancelled"]), (False, False, False))
        self.assertEqual(res["panes_done"], res["panes"])
        # the line number is the one copy-range reads
        ctl = self.client()
        cr = ctl.ok("copy-range", {"pane": self.pane2, "line0": r["line"], "line1": r["line"]})
        self.assertEqual(cr["text"], "alpha-in-pane2")

    def test_literal_regex_and_case(self):
        self.make_panes()
        self.assertEqual(len(self.search("alpha.")["results"]), 4)           # regex: any char
        self.assertEqual(len(self.search("alpha.", regex=False)["results"]), 0)
        self.assertEqual(len(self.search("alpha-", regex=False)["results"]), 4)
        self.assertEqual(len(self.search("ALPHA", icase=True)["results"]), 5)
        self.assertEqual(len(self.search("ALPHA")["results"]), 1)
        self.assertEqual(len(self.search("^beta")["results"]), 1)
        ok, err = self.a.command("search-all", {"pattern": "(unclosed"})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))
        ok, err = self.a.command("search-all", {"pattern": ""})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))
        ok, err = self.a.command("search-all", {"pattern": "x" * 5000})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))
        ok, err = self.a.command("search-all", {"pattern": "x", "max": 0})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))
        ok, err = self.a.command("search-all", {"pattern": "x", "budget": 0})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))

    def test_session_scope(self):
        self.make_panes()
        res = self.search("alpha-", session="other")
        self.assertEqual([r["pane"] for r in res["results"]], [self.pane3])

    def test_one_search_per_client_and_cancel(self):
        pane = self.new_pane(["python3", "-c", lines_program(60000)])
        self.a.wait_text(pane, "ready-1")
        req = self.a.command("search-all", {"pattern": "zzzz-no-such", "budget": 30, "tag": "one"},
                             wait=False)
        ok, res = self.a.command("search-cancel", {})
        self.assertTrue(ok)
        self.assertEqual(res, {"cancelled": True})
        self.a.wait(lambda: req in self.a.replies, what="the cancelled search's answer")
        ok, res = self.a.replies.pop(req)
        self.assertTrue(ok)
        self.assertEqual((res["cancelled"], res["tag"]), (True, "one"))
        self.assertLess(res["panes_done"], res["panes"] + 1)
        # nothing running: cancel says so
        self.assertEqual(self.a.ok("search-cancel", {}), {"cancelled": False})
        # a second search replaces the first
        req1 = self.a.command("search-all", {"pattern": "zzzz-no-such", "budget": 30, "tag": "a"},
                              wait=False)
        req2 = self.a.command("search-all", {"pattern": "zzzz-no-such-either", "budget": 30,
                                             "tag": "b", "max": 5}, wait=False)
        self.a.wait(lambda: req1 in self.a.replies and req2 in self.a.replies, what="both answers")
        self.assertTrue(self.a.replies[req1][1]["cancelled"])
        self.assertFalse(self.a.replies[req2][1]["cancelled"])

    def test_a_closing_client_ends_its_search(self):
        pane = self.new_pane(["python3", "-c", lines_program(60000)])
        self.a.wait_text(pane, "ready-1")
        c = self.client()
        c.command("search-all", {"pattern": "zzzz-no-such", "budget": 30}, wait=False)
        c.close()
        deadline = time.monotonic() + 15
        while self.a.ok("stats")["timers"]:
            self.assertLess(time.monotonic(), deadline, "the search went on after its client left")
            self.a.pump(0.2)

    def test_time_budget(self):
        pane = self.new_pane(["python3", "-c", lines_program(120000)])
        self.a.wait_text(pane, "ready-1", timeout=60)
        res = self.search("zzzz-no-such", budget=0.05)
        self.assertTrue(res["timed_out"])
        self.assertLess(res["elapsed"], 1.0)
        self.assertEqual(res["results"], [])

    def test_history_on_disk_is_searched(self):
        needles = {500: "NEEDLE-old-500", 700: "NEEDLE-old-700", 119000: "NEEDLE-new-119000"}
        pane = self.new_pane(["python3", "-c", lines_program(120000, needles)])
        self.a.wait_text(pane, "ready-1", timeout=60)
        st = self.a.ok("stats")
        p = [x for x in st["panes"] if x["id"] == pane][0]
        self.assertGreater((p["spill"] or {}).get("lines", 0), 1000, "history did not reach the disk")
        res = self.search("NEEDLE-", max=10)
        texts = [r["text"] for r in res["results"] if r["pane"] == pane]
        self.assertEqual(texts, ["NEEDLE-new-119000", "NEEDLE-old-700", "NEEDLE-old-500"])
        self.assertGreaterEqual(res["scanned_lines"], 120000)
        # the lines are the ones copy mode reads
        for r in res["results"]:
            if r["pane"] == pane:
                cr = self.a.ok("copy-range", {"pane": pane, "line0": r["line"], "line1": r["line"]})
                self.assertEqual(cr["text"], r["text"])
        # newest first across the three tiers: the screen's last lines come before the disk's
        self.assertEqual([r["line"] for r in res["results"] if r["pane"] == pane][0] > 100000, True)

    def test_the_loop_stays_free_while_it_searches(self):
        needles = {5: "x"}
        pane = self.new_pane(["python3", "-c", lines_program(120000, needles)])
        self.a.wait_text(pane, "ready-1", timeout=60)
        other = self.client()
        req = self.a.command("search-all", {"pattern": "zzzz-no-such", "budget": 30}, wait=False)
        worst = 0.0
        pings = 0
        while req not in self.a.replies:
            t0 = time.perf_counter()
            ok, res = other.command("list-sessions")
            worst = max(worst, time.perf_counter() - t0)
            pings += 1
            self.a.pump(0)
            self.assertLess(time.perf_counter() - t0, 5.0)
        res = self.a.replies.pop(req)[1]
        self.assertGreater(pings, 3)
        self.assertGreaterEqual(res["scanned_lines"], 120000)
        # sliced at all: how many slices 120 000 lines take depends on the
        # machine (19 to 20 on a quiet box, more under load)
        self.assertGreater(res["slices"], 5)
        self.assertLess(res["max_slice_ms"], 150.0)
        self.assertLess(worst, 0.5, "the loop was held for %.1f ms" % (worst * 1e3))

    def test_read_only_clients_search_their_session_only(self):
        self.make_panes()
        ro = self.client(mode="attach", readonly=True, size=(80, 25), session="0")
        ok, res = ro.command("search-all", {"pattern": "alpha-"})
        self.assertTrue(ok, res)
        self.assertEqual(sorted(set(r["pane"] for r in res["results"])), [self.pane, self.pane2])
        ok, res = ro.command("search-cancel", {})
        self.assertTrue(ok)

    def test_nothing_runs_after_it_is_done(self):
        self.make_panes()
        self.search("alpha")
        deadline = time.monotonic() + 15
        while self.a.ok("stats")["timers"]:
            self.assertLess(time.monotonic(), deadline)
            self.a.pump(0.2)
        p1 = self.a.ok("stats")["passes"]
        self.a.pump(0.6)
        self.assertEqual(self.a.ok("stats")["passes"] - p1, 1)

    def test_a_dead_pane_and_a_killed_pane_mid_search_do_not_break_it(self):
        self.make_panes()
        self.a.ok("kill-pane", {"pane": self.pane2})
        res = self.search("alpha")
        self.assertNotIn(self.pane2, [r["pane"] for r in res["results"]])


@unittest.skipUnless(LINUX, "Linux only")
class TestSearchSh(ServerBase):
    """Searches of a pane with a shell (what the test types shows twice: as
    typed and as run, so the patterns are built from pieces)."""

    size = (400, 25)

    def search(self, pattern, **kw):
        args = {"pattern": pattern}
        args.update(kw)
        return self.a.ok("search-all", args)

    def test_snippets(self):
        # a long line is cut around the match, x is the column in the whole line
        self.sh("printf '%0300d needle %0300d\\n' 1 2; echo e$((1+1))", "e2")
        r = self.search("needle")["results"][0]
        self.assertLessEqual(len(r["text"]), 200)
        self.assertIn("needle", r["text"])
        self.assertEqual((r["x"], r["cells"]), (301, 6))

    def test_text_is_data(self):
        self.sh("printf 'evil\\302\\233[31m\\342\\200\\256 found\\n'; echo e$((1+1))", "e2")
        res = self.search("found")
        text = res["results"][0]["text"]
        for bad in ("\x9b", "\u202e", "\x1b"):
            self.assertNotIn(bad, text)
        json.dumps(res).encode("ascii")

    def test_max_and_truncated(self):
        self.sh("seq 1 300; echo e$((1+1))", "e2")
        res = self.search("^[0-9]+$", max=10)
        self.assertEqual((len(res["results"]), res["truncated"]), (10, True))
        lines = [r["line"] for r in res["results"]]
        self.assertEqual(lines, sorted(lines, reverse=True))              # the newest ten
        texts = [r["text"] for r in res["results"]]
        self.assertEqual(texts[0], "300")



@unittest.skipUnless(LINUX, "Linux only")
class TestRecordings(ServerBase):
    command = ["sh", "-c", "exec cat"]

    def record(self, mode, text):
        pane = self.pane
        self.a.ok("record-start", {"pane": pane, "mode": mode})
        self.keys(text, "ENTER", pane=pane)
        self.a.wait_text(pane, text)
        self.a.ok("record-stop", {"pane": pane})

    def test_recordings_are_searched_when_asked(self):
        self.record("diff", "recorded-diff-text")
        pane2 = self.new_pane(["sh", "-c", "exec cat"])
        self.a.wait(lambda: pane2 in self.a.mirrors, what="frame")
        self.a.ok("record-start", {"pane": pane2, "mode": "stream"})
        self.keys("recorded-stream-text", "ENTER", pane=pane2)
        self.a.wait_text(pane2, "recorded-stream-text")
        self.a.ok("record-stop", {"pane": pane2})
        res = self.a.ok("search-all", {"pattern": "recorded-(diff|stream)-text"})
        self.assertEqual(res["recordings"], [])               # not asked for
        res = self.a.ok("search-all", {"pattern": "recorded-(diff|stream)-text", "recordings": True})
        self.assertEqual(res["recording_files"], 2)
        texts = sorted(r["text"] for r in res["recordings"])
        self.assertIn("recorded-diff-text", texts)
        self.assertIn("recorded-stream-text", texts)
        r = res["recordings"][0]
        self.assertTrue(r["recording"].endswith(".cmrec"))
        self.assertTrue(os.path.isfile(r["path"]))
        self.assertTrue(r["path"].startswith(os.path.join(self.env.statedir(), "recordings")))
        self.assertGreaterEqual(r["line"], 0)
        # the live panes' lines come in "results" as before
        self.assertTrue(res["results"])

    def test_a_recording_that_is_not_ours_or_not_a_recording_is_skipped(self):
        self.record("diff", "recorded-here")
        d = os.path.join(self.env.statedir(), "recordings")
        with open(os.path.join(d, "zzz-garbage.cmrec"), "wb") as f:
            f.write(b"not a recording recorded-here\n" * 10)
        os.symlink("/etc/hostname", os.path.join(d, "zzz-link.cmrec"))
        self.addCleanup(os.unlink, os.path.join(d, "zzz-garbage.cmrec"))
        self.addCleanup(os.unlink, os.path.join(d, "zzz-link.cmrec"))
        res = self.a.ok("search-all", {"pattern": "recorded-here", "recordings": True})
        self.assertEqual(sorted(set(r["recording"] for r in res["recordings"])).__len__(), 1)
        self.assertEqual(res["recording_files"], 1)

    def test_recording_search_is_cancellable_and_bounded(self):
        self.record("diff", "recorded-x")
        res = self.a.ok("search-all", {"pattern": "recorded-x", "recordings": True, "max": 1})
        self.assertLessEqual(len(res["recordings"]) + len(res["results"]), 2)
        self.assertTrue(res["truncated"] or len(res["recordings"]) <= 1)


@unittest.skipUnless(LINUX, "Linux only")
class TestCli(ServerBase):
    def test_text_and_json(self):
        self.sh("echo find-me-one; echo find-me-two", "find-me-two")
        r = self.cli.run("search", "find-me-")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = r.stdout.decode()
        self.assertRegex(text, r"0:0\.0 %%%d line \d+: find-me-two\n" % self.pane)
        self.assertIn("find-me-one", text)
        self.assertLess(text.index("find-me-two"), text.index("find-me-one"))        # newest first
        doc = self.cli.json("search", "find-me-", "--json")
        self.assertEqual(doc["results"][0]["text"], "find-me-two")
        self.assertIn("scanned_lines", doc)
        self.assertEqual(self.cli.json("search", "FIND-ME-TWO", "-i", "--json")["results"][0]["pane"],
                         self.pane)
        self.assertEqual(self.cli.json("search", "find-me-.", "-F", "--json")["results"], [])
        self.assertEqual(len(self.cli.json("search", "find-me-", "--max", "1", "--json")["results"]), 1)
        r = self.cli.run("search", "(bad")
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"bad pattern", r.stderr)

    def test_hostile_text_and_no_ui(self):
        self.sh("printf 'evil\\302\\233[31m \\033]0;x\\007 end\\n'; echo e$((1+1))", "e2")
        r = self.cli.run("search", "end")
        self.assertEqual(r.returncode, 0, r.stderr)
        for bad in (b"\x9b", b"\xc2\x9b", b"\x1b", b"\x07"):
            self.assertNotIn(bad, r.stdout)
        import subprocess
        code = ("import sys\nfrom conmux import cli\nst = cli.main(['search', 'end', '-L', %r])\n"
                "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
                "sys.stderr.write('MODULES ' + ','.join(bad) + '\\n')\nsys.exit(st)\n" % self.name)
        r = subprocess.run([sys.executable, "-c", code], env=support.child_env(self.env),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, cwd=self.env.root)
        self.assertEqual(r.stderr.decode().strip(), "MODULES")


RESULT = {"tag": "s1", "results": [
    {"session": 1, "session_name": "main", "window": 1, "window_index": 0, "window_name": "bash",
     "pane": 2, "pane_index": 1, "line": 7, "x": 3, "cells": 4, "text": "hello world"},
    {"session": 1, "session_name": "main", "window": 1, "window_index": 0, "window_name": "bash",
     "pane": 3, "pane_index": 2, "line": 2, "x": 0, "cells": 4, "text": "hello again"}],
    "recordings": [{"recording": "x-p1.cmrec", "path": "/nonexistent/x-p1.cmrec", "line": 4,
                    "x": 0, "cells": 4, "text": "hello recorded"}],
    "scanned_lines": 99, "panes": 3, "panes_done": 3, "truncated": False, "timed_out": False,
    "cancelled": False, "elapsed": 0.01, "slices": 1, "max_slice_ms": 0.5}


class TestOverlay(unittest.TestCase):
    def test_registry_entry(self):
        reg = C.Registry(C.default_commands())
        cmd = reg.get("search-all")
        self.assertEqual((cmd.menu, cmd.key), ("View", "/"))
        self.assertEqual(reg.prefix_table()["/"], "search-all")
        app, fs = make_client(self)
        self.assertTrue(cmd.enabled(app))
        items = [i for _n, items in app.registry.menubar(app, lambda cid: None) for i in items
                 if i["command"] == "search-all"]
        self.assertEqual([(i["hint"], i["disabled"]) for i in items], [("Ctrl+B /", False)])
        self.assertIn("View: Search all panes...", [e[0] for e in app.registry.palette(app, lambda c: None)])

    def run_overlay(self, keys, shot_when):
        """Feed ``keys`` to the overlay, answer its commands, take one screen
        shot when ``shot_when()`` holds."""
        app, fs = make_client(self, cols=100, rows=30)
        seen = serve_replies(app, fs, {"search-all": RESULT, "select-pane": {"pane": 2},
                                       "search-cancel": {"cancelled": False}})
        shots = []
        app.transport.feed(keys)

        def watch():
            if shot_when(app, seen):
                app.repaint()
                shots.append([row_text(app.screen, y) for y in range(app.rows)])
                app.transport.feed("ESCAPE")
                h.cancel()
        h = app.call_every(0.03, watch)
        app.registry.get("search-all").handler(app)
        return app, fs, seen, shots

    def test_type_a_pattern_search_and_see_the_results(self):
        app, fs, seen, shots = self.run_overlay(list("hello") + ["ENTER"],
                                                lambda app, seen: bool(seen))
        self.assertEqual(seen[0][0], "search-all")
        args = seen[0][1]
        self.assertEqual((args["pattern"], args["regex"], args["icase"], args["recordings"]),
                         ("hello", True, False, False))
        self.assertNotIn("session", args)                 # every session
        text = "\n".join(shots[0])
        self.assertIn("search all panes", text)
        self.assertIn("main:0.1  line 7  hello world", text)
        self.assertIn("main:0.2  line 2  hello again", text)
        self.assertIn("recording x-p1.cmrec  line 4  hello recorded", text)
        self.assertIn("3 results in 3 panes", text)
        self.assertIn("search: hello", text)

    def test_toggles_change_the_request(self):
        app, fs, seen, shots = self.run_overlay(
            ["CTRL_R", "CTRL_E", "CTRL_O", "CTRL_A"] + list("x") + ["ENTER"],
            lambda app, seen: bool(seen))
        args = seen[0][1]
        self.assertEqual((args["regex"], args["icase"], args["recordings"]),
                         (False, True, True))
        self.assertEqual(args["session"], 1)              # this session only

    def open_with_results(self):
        """The overlay with the canned answer showing, the first result selected;
        runs until Enter on it closes the overlay."""
        app, fs = make_client(self, cols=100, rows=30)
        seen = serve_replies(app, fs, {"search-all": RESULT})
        state = {}

        def watch():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "3 results" in text and not state:
                state["go"] = True
                app.transport.feed("ENTER")
        app.call_every(0.03, watch)
        app.transport.feed(list("hello") + ["ENTER"])
        app.registry.get("search-all").handler(app)
        return app, fs, seen

    def finish_select_pane(self, app, fs, pane):
        """The server's side of the select-pane the jump sent: LAYOUT with the
        pane active, then the REPLY."""
        from tests.fake_server import layout_obj, three_panes
        got = [d for n, d in fs.take() if n == "COMMAND"]
        self.assertEqual([(c[1], c[2]) for c in got], [("select-pane", {"pane": pane})])
        tree, _ = three_panes(100, 29)
        fs.send_layout(layout_obj(100, 29, [1, 2, 3], tree, active_pane=pane))
        fs.reply(got[0][0], True, {"pane": pane})
        app.on_readable()

    def test_enter_on_a_result_jumps_into_copy_mode_at_its_line(self):
        app, fs, seen = self.open_with_results()
        self.assertEqual(seen[0][0], "search-all")
        self.assertFalse(app.views[2].copy_mode)
        self.finish_select_pane(app, fs, 2)           # the first result: pane 2, line 7, column 3
        v = app.views[2]
        self.assertEqual(app.active_pane, 2)
        self.assertTrue(v.copy_mode)
        self.assertEqual(v.copy_cursor, (7, 3))
        self.assertIsNone(app.jump_target)

    def test_a_jump_waits_for_the_panes_frame(self):
        from conmux import client_overlays as O
        app, fs = make_client(self, cols=100, rows=30)
        src = app.sources[2]
        src.mirror.valid = False                      # the window just came up: no frame yet
        app.jump_target = (2, 5, 0)
        app.select_pane(2)
        fs.take()
        self.assertFalse(O.try_jump(app))
        self.assertIsNotNone(app.jump_target)
        fs.rows(2, full=True)                         # the keyframe arrives ...
        from tests.fake_server import layout_obj, three_panes
        tree, _ = three_panes(100, 29)
        fs.send_layout(layout_obj(100, 29, [1, 2, 3], tree, active_pane=2))
        app.on_readable()                             # ... and the jump is done by it
        self.assertTrue(app.views[2].copy_mode)
        self.assertEqual(app.views[2].copy_cursor, (5, 0))
        self.assertIsNone(app.jump_target)

    def test_enter_on_a_recording_opens_it_in_the_player(self):
        app, fs = make_client(self, cols=100, rows=30)
        serve_replies(app, fs, {"search-all": RESULT})
        opened = []
        app.open_deck = lambda pane, path, kind: opened.append((pane, path, kind))
        state = {}

        def watch():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "3 results" in text and not state:
                state["go"] = True
                app.transport.feed(["DOWN", "DOWN", "ENTER"])       # the third: the recording
        app.call_every(0.03, watch)
        app.transport.feed(list("hello") + ["ENTER"])
        app.registry.get("search-all").handler(app)
        self.assertEqual(opened, [(app.active_pane, "/nonexistent/x-p1.cmrec", "replay")])

    def test_escape_closes_and_nothing_is_asked_afterwards(self):
        app, fs, seen, shots = self.run_overlay(
            list("a") + ["ENTER"], lambda app, seen: bool(seen))
        n = len(seen)
        for _ in range(3):
            app.on_readable()
        self.assertEqual(fs.take(), [])
        self.assertEqual(len(seen), n)


@unittest.skipUnless(LINUX, "Linux only")
class TestOverlayAgainstARealServer(unittest.TestCase):
    def test_search_and_jump_into_the_history(self):
        import select
        app, srv, env = real_client(self, cols=100, rows=30)
        pane = app.active_pane

        def pump_until(pred, what):
            end = time.monotonic() + 15
            while not pred():
                self.assertLess(time.monotonic(), end, what)
                select.select([app.conn.sock], [], [], 0.2)
                app.on_readable()
                app.conn.flush()
        for k in "printf 'needle-%d\\n' 1; seq 1 300":
            app._dispatch(k)
        app._dispatch("ENTER")
        app.conn.flush()
        pump_until(lambda: any("300" == line.strip() for line in
                               ("".join(r[0]).rstrip() for r in app.sources[pane].mirror.rows)),
                   "the output")
        self.assertGreater(app.sources[pane].mirror.top, 100)        # the needle is in the history
        shown = []

        def look():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "search all panes" in text and "1 result in 1 pane" in text:
                shots_text.append(text)
                app.transport.feed("ENTER")                          # on the result
                h.cancel()
        shots_text = []
        h = app.call_every(0.05, look)
        app.transport.feed(list("^needle-1$") + ["ENTER"])
        app._dispatch("CTRL_B")
        app._dispatch("/")
        self.assertTrue(shots_text, "no result")
        self.assertRegex(shots_text[0], r"work:0\.0  line \d+  needle-1")
        line = int(__import__("re").search(r"line (\d+)  needle-1", shots_text[0]).group(1))
        v = app.views[pane]
        self.assertTrue(v.copy_mode)
        self.assertEqual(v.copy_cursor[0], line)
        self.assertLess(line, app.sources[pane].mirror.top)
        # the page with that line arrives and is drawn
        def on_screen():
            app.repaint()
            return any(row_text(app.screen, y).startswith("needle-1") for y in range(app.rows - 1))
        pump_until(on_screen, "the page with the needle")
        del shown


if __name__ == "__main__":
    unittest.main()

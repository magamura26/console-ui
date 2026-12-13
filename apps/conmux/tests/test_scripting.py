"""X7.9: scripting. send-keys, capture-pane (ranges, joined lines, --ansi,
--last-output), list-panes / list-windows / list-sessions --json, tmux-style
targets, the JSON control mode and its event subscriptions, read-only
rules, and that none of the command line imports a UI module."""
import json
import os
import re
import subprocess
import sys
import unittest

from tests import support
from tests.scripting_support import LINUX, UI, Cli, LineProc, ServerBase, spawn

if LINUX:
    from conmux import proto

SGR = re.compile(r"\x1b\[[0-9;:]*m")


@unittest.skipUnless(LINUX, "Linux only")
class TestSendKeys(ServerBase):
    def test_text_and_keys(self):
        self.sh("echo $((6*7))", "42")
        self.assertIn("42", self.capture()["lines"])

    def test_key_names_follow_the_panes_modes(self):
        # DECCKM on: UP is ESC O A; off: ESC [ A. cat -v shows the bytes.
        pane = self.new_pane(["sh", "-c", "printf '\\033[?1h'; echo ready; exec cat -v"])
        self.a.wait_text(pane, "ready")
        self.keys("UP", "ENTER", pane=pane)
        self.a.wait_text(pane, "^[OA")
        pane2 = self.new_pane(["sh", "-c", "echo ready; exec cat -v"])
        self.a.wait_text(pane2, "ready")
        self.keys("UP", "ENTER", pane=pane2)
        self.a.wait_text(pane2, "^[[A")

    def test_literal_and_unknown_names(self):
        pane = self.new_pane(["sh", "-c", "echo ready; exec cat"])
        self.a.wait_text(pane, "ready")
        self.keys("ENTER", "x", literal=True, pane=pane)     # text, not the key
        self.keys("ENTER", pane=pane)
        self.a.wait_text(pane, "ENTERx")
        # a word that is no key name is text; the old "keys" list refuses it
        ok, res = self.a.command("send-keys", {"pane": pane, "keys": ["NOT_A_KEY"]})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))
        ok, res = self.a.command("send-keys", {"pane": pane, "args": "x"})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))
        # the old form still works
        res = self.a.ok("send-keys", {"pane": pane, "keys": ["CTRL_D"]})
        self.assertEqual(res["bytes"], 1)

    def test_dead_pane_refuses(self):
        pane = self.new_pane(["sh", "-c", "exit 0"], wait=False)
        self.a.wait(lambda: pane in self.a.exits, what="exit")
        ok, res = self.a.command("send-keys", {"pane": pane, "args": ["x"]})
        self.assertFalse(ok)

    def test_cli_send_keys_and_default_target(self):
        r = self.cli.run("send-keys", "-t", "%d" % self.pane, "-l", "echo $((9*9))")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli.run("send-keys", "-t", "%%%d" % self.pane, "ENTER")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.a.wait_text(self.pane, "81")
        # inside a pane the default target is that pane
        r = self.cli.run("send-keys", "-l", "echo $((8*8))",
                         extra_env={"CONMUX": self.srv.socket, "CONMUX_PANE": str(self.pane)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.cli.run("send-keys", "ENTER",
                     extra_env={"CONMUX": self.srv.socket, "CONMUX_PANE": str(self.pane)})
        self.a.wait_text(self.pane, "64")
        # no -t outside a pane: the active pane of the most recent session
        r = self.cli.run("send-keys", "-l", "echo $((7*7))")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.cli.run("send-keys", "ENTER")
        self.a.wait_text(self.pane, "49")


@unittest.skipUnless(LINUX, "Linux only")
class TestCapture(ServerBase):
    def test_visible_rows_legacy_shape(self):
        self.sh("echo $((3*5))", "15")
        res = self.capture()
        self.assertEqual(len(res["lines"]), 24)
        self.assertEqual(set(res), {"pane", "lines", "cursor", "top", "size", "alt_screen"})

    def test_ranges_and_history(self):
        self.sh("seq 1 100; echo done$((1+1))", "done2")
        res = self.capture(start="-", end="-")
        lines = res["lines"]
        nums = [x for x in lines if x.isdigit()]
        self.assertEqual(nums, [str(i) for i in range(1, 101)])
        # tmux numbers: 0 is the top visible row, -1 the row above it
        top = self.capture()["top"]
        self.assertGreater(top, 50)
        res = self.capture(start=-3, end=-1)
        self.assertEqual(res["first"], top - 3)
        self.assertEqual(len(res["lines"]), 3)
        self.assertEqual(res["last"], top - 1)
        both = self.capture(start=-3, end=2)
        self.assertEqual(both["lines"][:3], res["lines"])
        self.assertEqual(len(both["lines"]), 6)
        # a range outside the history is empty, not an error
        res = self.capture(start=10 ** 6, end=10 ** 6 + 5)
        self.assertEqual((res["text"], res["lines"]), ("", []))
        ok, err = self.a.command("capture-pane", {"pane": self.pane, "start": "x"})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))

    def test_wrapped_lines_are_joined(self):
        self.sh("printf '%0200d\\n' 7; echo end$((1+1))", "end2")
        res = self.capture(start="-", end="-")
        longs = [x for x in res["lines"] if x.startswith("0000")]
        self.assertEqual(longs, ["0" * 199 + "7"])

    def test_ansi_holds_sgr_and_nothing_else(self):
        self.sh("printf '\\033[1;31mred\\033[0m plain \\033[38;2;1;2;3mrgb\\033[0m\\n'; "
                "echo end$((1+1))", "end2")
        plain = self.capture(start=-10, end=10)["text"]
        res = self.capture(start=-10, end=10, ansi=True)
        text = res["text"]
        self.assertTrue(res["ansi"])
        self.assertIn("\x1b[0;1;31mred", text)
        self.assertIn("38;2;1;2;3", text)
        self.assertEqual(SGR.sub("", text), plain)
        self.assertNotIn("\x1b", SGR.sub("", text))

    def test_hostile_text_is_made_visible(self):
        # C1 CSI (U+009B), line separator, bidi override, a lone surrogate's
        # bytes (invalid UTF-8), a BEL and a DEL inside text
        self.sh("printf 'a\\302\\233[31mX\\342\\200\\250Y\\342\\200\\256Z\\377\\376\\177Q\\n'; "
                "echo end$((1+1))", "end2")
        res = self.capture(start=-10, end=10)
        text = res["text"]
        for bad in ("\x9b", "\u2028", "\u202e", "\x7f", "\x1b", "\x07"):
            self.assertNotIn(bad, text)
        json.dumps(res).encode("ascii")                  # ASCII JSON, whatever the bytes
        r = self.cli.run("capture-pane", "-S", "-10", "-E", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        for bad in (b"\x9b", b"\xc2\x9b", b"\xe2\x80\xa8", b"\x1b", b"\x7f"):
            self.assertNotIn(bad, r.stdout)
        r = self.cli.run("capture-pane", "-S", "-10", "-E", "10", "--ansi")
        self.assertNotIn(b"\xc2\x9b", r.stdout)
        self.assertEqual(SGR.sub("", r.stdout.decode("utf-8")).count("\x1b"), 0)

    def test_a_long_history_comes_whole_under_the_cap(self):
        self.sh("seq 1 30000; echo done$((1+1))", "done2")
        res = self.capture(start="-", end="-")
        nums = [x for x in res["lines"] if x.isdigit()]
        self.assertEqual(len(nums), 30000)
        self.assertLess(len(res["text"]), 3 << 20)

    def test_a_closed_pipe_is_not_an_error(self):
        self.sh("seq 1 200; echo e$((1+1))", "e2")
        p = subprocess.Popen([sys.executable, "-m", "conmux", "capture-pane", "-L", self.name,
                              "-S", "-", "-p", "-J"], env=support.child_env(self.env),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.env.root)
        p.stdout.close()                      # the reader went away before the first byte
        err = p.stderr.read()
        p.stderr.close()
        self.assertEqual(p.wait(30), 0)
        self.assertEqual(err, b"")

    def test_in_a_dead_pane_and_other_pane_ids(self):
        ok, err = self.a.command("capture-pane", {"pane": 999})
        self.assertEqual((ok, err["error"]), (False, "no-such-pane"))

    def test_cli_capture_output(self):
        self.sh("echo $((12*12))", "144")
        r = self.cli.run("capture-pane", "-t", "%%%d" % self.pane)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.decode().split("\n")
        self.assertIn("144", lines)
        self.assertEqual(len(lines), 25)       # 24 rows, each ended by a newline, + the empty rest


def mark(kind, arg=None):
    """A printf of an OSC 133 mark, for a shell line."""
    return "printf '\\033]133;%s\\007'" % (kind + (";" + str(arg) if arg is not None else ""))


@unittest.skipUnless(LINUX, "Linux only")
class TestLastOutput(ServerBase):
    def test_no_marks_is_a_clear_error(self):
        self.sh("echo $((1+1))", "2")
        ok, err = self.a.command("capture-pane", {"pane": self.pane, "last_output": True})
        self.assertEqual((ok, err["error"]), (False, "no-marks"))
        self.assertIn("OSC 133", err["message"])
        r = self.cli.run("capture-pane", "--last-output")
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"OSC 133", r.stderr)
        self.assertEqual(r.stdout, b"")

    def test_the_output_of_the_last_finished_command(self):
        # a shell with integration: C before the output, D;status and A where the
        # prompt is drawn, which is the row the output ended on
        self.sh("%s; echo first1; %s; %s" % (mark("C"), mark("D", 0), mark("A")), "first1")
        self.sh("%s; echo out1; echo out2; %s; %s" % (mark("C"), mark("D", 3), mark("A")), "out2")
        res = self.capture(last_output=True)
        self.assertEqual(res["lines"], ["out1", "out2"])
        self.assertEqual((res["exit_status"], res["truncated"]), (3, False))
        r = self.cli.run("capture-pane", "--last-output")
        self.assertEqual((r.returncode, r.stdout), (0, b"out1\nout2\n"))
        # a command that is still running does not change it
        self.sh("%s; echo running1" % mark("C"), "running1")
        self.assertEqual(self.capture(last_output=True)["lines"], ["out1", "out2"])

    def test_output_without_a_trailing_newline_and_with_style(self):
        # the shell fixes the cursor with a newline before the prompt mark
        self.sh("%s; printf '\\033[32mgreen\\033[0m'; %s; echo; %s" % (
            mark("C"), mark("D", 0), mark("A")), "green")
        res = self.capture(last_output=True, ansi=True)
        self.assertEqual(SGR.sub("", res["text"]), "green")
        self.assertIn("\x1b[0;32m", res["text"])

    def test_without_a_prompt_mark_the_last_row_counts_when_it_has_text(self):
        self.sh("%s; echo o1; %s" % (mark("C"), mark("D", 0)), "o1")
        # the prompt was drawn on the D row and no A mark followed: it is taken
        # for output (the marks carry no column)
        lines = self.capture(last_output=True)["lines"]
        self.assertEqual(lines[0], "o1")
        self.assertEqual(len(lines), 2)

    def test_marks_without_c_and_without_d(self):
        self.sh("%s; %s; echo ab$((1+1))" % (mark("A"), mark("B")), "ab2")
        ok, err = self.a.command("capture-pane", {"pane": self.pane, "last_output": True})
        self.assertEqual((ok, err["error"]), (False, "no-output"))
        self.sh("%s; echo d$((1+1))" % mark("D", 0), "d2")
        ok, err = self.a.command("capture-pane", {"pane": self.pane, "last_output": True})
        self.assertEqual((ok, err["error"]), (False, "no-output"))

    def test_output_that_scrolled_out_of_history_is_cut(self):
        self.sh("%s; seq 1 3000; %s; %s; echo e$((1+1))" % (mark("C"), mark("D", 0), mark("A")), "e2")
        res = self.capture(last_output=True)
        self.assertEqual(res["lines"][0], "1")
        self.assertEqual(res["lines"][-1], "3000")


@unittest.skipUnless(LINUX, "Linux only")
class TestListing(ServerBase):
    def test_list_panes_json_shape(self):
        pane2 = self.new_pane(["sh", "-c", "printf '\\033]0;ti\\001tle\\007'; echo p2; exec cat"])
        self.a.wait_text(pane2, "p2")
        panes = self.cli.json("list-panes", "--json")
        self.assertEqual([p["id"] for p in panes], [self.pane, pane2])
        p1, p2 = panes
        for key in ("id", "window", "window_index", "window_name", "pane_index", "session",
                    "session_name", "pid", "size", "dead", "status", "title", "active", "zoomed",
                    "command", "cwd", "cursor", "alt_screen", "bells"):
            self.assertIn(key, p1)
        self.assertEqual((p1["pane_index"], p2["pane_index"]), (0, 1))
        self.assertTrue(p2["active"])
        self.assertFalse(p1["active"])
        self.assertEqual(p2["command"], ["sh", "-c", "printf '\\033]0;ti\\001tle\\007'; echo p2; exec cat"])
        self.assertNotIn("\x01", p2["title"])                # a control character is visible
        self.assertEqual(p1["session_name"], "0")
        text = self.cli.run("list-panes").stdout.decode()
        self.assertIn("0:0.0 %%%d [" % self.pane, text)
        self.assertNotIn("\x01", text)

    def test_windows_and_sessions(self):
        w2 = self.a.ok("new-window", spawn(self.env, command=["sh"]))
        self.a.wait(lambda: w2["pane"] in self.a.mirrors or True)
        wins = self.cli.json("list-windows", "--json")
        self.assertEqual([w["index"] for w in wins], [0, 1])
        self.assertEqual(wins[1]["panes"], [w2["pane"]])
        self.assertEqual([w["active"] for w in wins], [False, True])
        sess = self.cli.json("list-sessions", "--json")
        self.assertEqual((sess[0]["name"], sess[0]["windows"]), ("0", 2))
        self.assertEqual(self.cli.json("ls", "--json"), sess)
        self.assertEqual(self.cli.run("list-windows").stdout.decode().count("\n"), 2)
        self.assertEqual(self.cli.run("ls").returncode, 0)

    def test_no_server_is_an_error_not_a_trace(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        r = Cli(env, "nothere").run("list-panes", "--json")
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"no server running", r.stderr)
        self.assertNotIn(b"Traceback", r.stderr)


@unittest.skipUnless(LINUX, "Linux only")
class TestTargets(ServerBase):
    def setUp(self):
        ServerBase.setUp(self)
        self.a.ok("rename-session", {"name": "main"})
        self.pane2 = self.new_pane()
        w2 = self.a.ok("new-window", spawn(self.env, command=["sh"], name="logs"))
        self.w2 = w2
        self.a.wait(lambda: w2["pane"] in self.a.mirrors, what="window 2 frame")

    def resolve(self, text, level="pane"):
        return self.a.ok("resolve-target", {"target": text, "level": level})

    def test_forms(self):
        r = self.resolve("main:0.0")
        self.assertEqual((r["pane"], r["session_name"]), (self.pane, "main"))
        self.assertEqual(self.resolve("main:0.1")["pane"], self.pane2)
        self.assertEqual(self.resolve("main:0")["pane"], self.a_active(0))
        self.assertEqual(self.resolve("main:logs")["pane"], self.w2["pane"])
        self.assertEqual(self.resolve("main:lo")["pane"], self.w2["pane"])       # a prefix
        self.assertEqual(self.resolve("main")["pane"], self.w2["pane"])          # active window
        self.assertEqual(self.resolve("%%%d" % self.pane)["pane"], self.pane)
        self.assertEqual(self.resolve("@%d" % self.w2["window"])["pane"], self.w2["pane"])
        self.assertEqual(self.resolve(":0.0")["pane"], self.pane)
        self.assertEqual(self.resolve(".0")["pane"], self.w2["pane"])
        self.assertEqual(self.resolve("main:0.%%%d" % self.pane2)["pane"], self.pane2)
        self.assertEqual(self.resolve("main:0", "window")["window"], self.w2["window"] - 1)

    def a_active(self, index):
        for p in self.a.ok("list-panes")["panes"]:
            if p["window_index"] == index and p["active"]:
                return p["id"]

    def test_errors(self):
        for text, code in (("nope:0", "no-such-session"), ("main:9", "no-such-window"),
                           ("main:0.5", "no-such-pane"), ("%999", "no-such-pane"),
                           ("@999", "no-such-window"), ("main:0.x", "bad-args"),
                           ("%x", "bad-args")):
            ok, err = self.a.command("resolve-target", {"target": text})
            self.assertEqual((ok, err["error"]), (False, code), text)
        ok, err = self.a.command("resolve-target", {"target": "main:0.1", "level": "window"})
        self.assertEqual((ok, err["error"]), (False, "bad-args"))

    def test_any_command_takes_a_target_string(self):
        self.a.ok("select-window", {"index": 0})
        self.a.wait(lambda: self.a.layout["active_window"] != self.w2["window"], what="layout")
        self.keys("echo $((21*2))", "ENTER", pane="main:0.1")
        self.a.wait_text(self.pane2, "42")
        self.assertIn("42", self.a.ok("capture-pane", {"pane": "main:0.1"})["lines"])
        self.a.ok("rename-window", {"window": "main:logs", "name": "renamed"})
        self.assertEqual(self.resolve("main:renamed")["pane"], self.w2["pane"])
        # the CLI passes the string through
        r = self.cli.run("capture-pane", "-t", "main:0.1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b"\n42\n", r.stdout)


@unittest.skipUnless(LINUX, "Linux only")
class TestReadOnly(ServerBase):
    def test_read_only_clients_read_but_do_not_touch(self):
        ro = self.client(mode="attach", readonly=True, size=(80, 25))
        ok, res = ro.command("capture-pane", {"pane": self.pane})
        self.assertTrue(ok, res)
        ok, res = ro.command("list-panes")
        self.assertTrue(ok, res)
        for name, args in (("send-keys", {"pane": self.pane, "args": ["x"]}),
                           ("kill-pane", {"pane": self.pane}),
                           ("rename-session", {"name": "zz"})):
            ok, res = ro.command(name, args)
            self.assertEqual((ok, res["error"]), (False, "read-only"), name)
        # a read-only attach client sees its own session's panes only
        other = self.a.ok("new", spawn(self.env, command=["sh"], name="other"))
        ok, res = ro.command("capture-pane", {"pane": other["pane"]})
        self.assertEqual((ok, res["error"]), (False, "no-such-pane"))

    def test_read_only_control_mode(self):
        p = self.control(["--read-only"])
        p.send({"id": 1, "cmd": "send-keys", "args": {"pane": self.pane, "args": ["x"]}})
        r = p.line()
        self.assertEqual((r["id"], r["ok"], r["error"]), (1, False, "read-only"))
        p.send({"id": 2, "cmd": "capture-pane", "args": {"pane": self.pane}})
        self.assertTrue(p.line()["ok"])
        p.send({"id": 3, "cmd": "subscribe", "args": {"events": ["bell"]}})
        self.assertTrue(p.line()["ok"])

    def control(self, extra=()):
        p = LineProc([sys.executable, "-m", "conmux", "control", "-L", self.name] + list(extra),
                     support.child_env(self.env), self.env.root)
        self.addCleanup(p.close)
        return p

    def test_only_a_control_connection_subscribes(self):
        ok, res = self.a.command("subscribe", {"events": ["bell"]})
        self.assertEqual((ok, res["error"]), (False, "failed"))
        c = self.client()                       # control, but no CAP_EXT offered
        ok, res = c.command("subscribe", {"events": ["bell"]})
        self.assertEqual((ok, res["error"]), (False, "failed"))


@unittest.skipUnless(LINUX, "Linux only")
class TestControlMode(ServerBase):
    def control(self, extra=()):
        p = LineProc([sys.executable, "-m", "conmux", "control", "-L", self.name] + list(extra),
                     support.child_env(self.env), self.env.root)
        self.addCleanup(p.close)
        return p

    def test_requests_and_replies(self):
        p = self.control()
        p.send({"id": "a", "cmd": "list-sessions"})
        r = p.line()
        self.assertEqual((r["id"], r["ok"]), ("a", True))
        self.assertEqual(r["result"]["sessions"][0]["windows"], 1)
        p.send({"id": [1, 2], "cmd": "no-such-command"})
        r = p.line()
        self.assertEqual((r["id"], r["ok"], r["error"]), ([1, 2], False, "unknown-command"))
        p.send({"cmd": "send-keys", "args": {"pane": "0:0.0", "args": ["echo $((5*5))", "ENTER"]}})
        r = p.line()
        self.assertEqual((r["ok"], "id" in r), (True, False))
        self.a.wait_text(self.pane, "25")
        p.send({"id": 9, "cmd": "capture-pane", "args": {"pane": "%%%d" % self.pane, "start": "-"}})
        r = p.line()
        self.assertIn("25", r["result"]["lines"])

    def test_bad_requests_do_not_end_the_mode(self):
        p = self.control()
        for line in (b"not json\n", b"[1, 2]\n", b'{"cmd": 5}\n', b'{"cmd": "x", "args": 3}\n',
                     b'{"cmd": "Bad Name"}\n', b"\xff\xfe\n"):
            p.send(line)
            r = p.line()
            self.assertEqual((r["ok"], r["error"]), (False, "bad-request"), line)
        p.send({"id": 1, "cmd": "list-sessions"})
        self.assertTrue(p.line()["ok"])

    def test_end_of_input_answers_what_is_pending_then_ends(self):
        p = self.control()
        p.send({"id": 1, "cmd": "list-panes"})
        p.send(b'{"id": 2, "cmd": "list-sessions"}')          # no newline at the end
        p.proc.stdin.close()
        self.assertEqual(sorted(p.line()["id"] for _ in range(2)), [1, 2])
        self.assertIsNone(p.line())
        self.assertEqual(p.proc.wait(10), 0)

    def test_subscriptions(self):
        p = self.control()
        p.send({"id": 1, "cmd": "subscribe", "args": {"events": ["output", "exit", "layout", "bell"]}})
        self.assertEqual(p.line()["result"]["events"], ["bell", "exit", "layout", "output"])
        # output: finished lines only, with their absolute numbers
        self.sh("echo $((31*3)); echo second$((1+1))", "second2")
        seen = []

        def lines(obj):
            if obj.get("event") == "output" and obj["pane"] == self.pane:
                seen.extend(t for _n, t in obj["lines"])
            return "second2" in seen and "93" in seen
        p.until(lines)
        # a bell and a layout change
        self.sh("printf '\\007'", None)
        bell = p.until(lambda o: o.get("event") == "bell")
        self.assertEqual(bell["pane"], self.pane)
        w2 = self.a.ok("new-window", spawn(self.env, command=["sh"]))
        lay = p.until(lambda o: o.get("event") == "layout" and len(o["windows"]) == 2)
        self.assertEqual(lay["name"], "0")
        self.assertEqual(lay["windows"][1]["panes"], [w2["pane"]])
        # exit: with the status
        self.keys("exit 5", "ENTER", pane=w2["pane"])
        ex = p.until(lambda o: o.get("event") == "exit")
        self.assertEqual((ex["pane"], ex["status"]), (w2["pane"], 5))
        # unsubscribe: nothing more
        p.send({"id": 2, "cmd": "unsubscribe"})
        r = p.until(lambda o: o.get("id") == 2)
        self.assertEqual(r["result"]["events"], [])
        self.sh("echo after$((1+1))", "after2")
        p.send({"id": 3, "cmd": "list-sessions"})
        r = p.until(lambda o: o.get("id") == 3)
        self.assertFalse([o for o in p.skipped if "event" in o and o["event"] != "output"])
        self.assertFalse([o for o in p.skipped if o.get("event") == "output"
                          and any("after2" in t for _n, t in o["lines"])])

    def test_output_filter_by_pane_and_new_panes(self):
        pane2 = self.new_pane()
        p = self.control()
        p.send({"id": 1, "cmd": "subscribe", "args": {"events": ["output"], "pane": pane2}})
        self.assertTrue(p.line()["ok"])
        self.sh("echo only-in-one$((1+1))", "only-in-one2")
        self.sh("echo only-in-two$((1+1))", "only-in-two2", pane=pane2)
        got = p.until(lambda o: o.get("event") == "output" and
                      any("only-in-two2" in t for _n, t in o["lines"]))
        self.assertEqual(got["pane"], pane2)
        self.assertFalse([o for o in p.skipped if o.get("pane") == self.pane])
        ok = p.send({"id": 2, "cmd": "subscribe", "args": {"events": ["nonsense"]}})
        self.assertEqual(p.until(lambda o: o.get("id") == 2)["error"], "bad-args")

    def test_flood_is_bounded(self):
        p = self.control()
        p.send({"id": 1, "cmd": "subscribe", "args": {"events": ["output"]}})
        self.assertTrue(p.line()["ok"])
        self.sh("seq 1 5000; echo end$((1+1))", "end2")
        total = [0]
        skipped = [0]

        def done(o):
            if o.get("event") == "output":
                self.assertLessEqual(len(o["lines"]), 500)
                total[0] += len(o["lines"])
                skipped[0] += o["skipped"]
                return any(t == "end2" for _n, t in o["lines"])
            return False
        p.until(done)
        self.assertGreaterEqual(total[0], 500)

    def test_server_gone_ends_with_a_closed_event(self):
        p = self.control()
        p.send({"id": 1, "cmd": "list-sessions"})
        p.line()
        self.srv.stop()
        last = p.until(lambda o: o.get("event") == "closed")
        self.assertIn("message", last)
        self.assertIsNone(p.line())


@unittest.skipUnless(LINUX, "Linux only")
class TestNoUiImported(ServerBase):
    """The command line of scripting loads no UI module, and not the
    emulator either (it talks to the server)."""

    def probe(self, argv, stdin=None):
        code = ("import sys\nfrom conmux import cli\nstatus = cli.main(%r)\n"
                "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
                "sys.stderr.write('MODULES ' + ','.join(sorted(bad)) + '\\n')\n"
                "sys.exit(status)\n" % (argv + ["-L", self.name],))
        r = subprocess.run([sys.executable, "-c", code], input=stdin, env=support.child_env(self.env),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                           cwd=self.env.root)
        err = r.stderr.decode("utf-8", "replace")
        mods = err.split("MODULES ", 1)[1].strip().split(",") if "MODULES " in err else None
        self.assertIsNotNone(mods, err)
        return r, [m for m in mods if m]

    def test_cli_commands(self):
        for argv, stdin in ((["send-keys", "-l", "x"], None), (["capture-pane"], None),
                            (["capture-pane", "--ansi", "-S", "-"], None),
                            (["list-panes", "--json"], None), (["list-windows"], None),
                            (["list-sessions", "--json"], None), (["ls"], None),
                            (["control"], b'{"cmd": "list-sessions"}\n')):
            r, mods = self.probe(list(argv), stdin)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            ui = [m for m in mods if m.split(".")[1] in UI]
            self.assertEqual(ui, [], argv)
            self.assertEqual(mods, [], "%s loaded %s" % (argv, mods))
        self.assertEqual(self.a.ok("stats")["ui_modules"], [])


@unittest.skipUnless(LINUX, "Linux only")
class TestSameUid(unittest.TestCase):
    """Control mode is an ordinary connection: the peer check refuses
    another uid before it reads anything (test_server_daemon covers the
    check itself; here the control-mode HELLO goes through it)."""

    def test_control_hello_of_another_uid_is_refused(self):
        import socket
        env = support.TempEnv()
        self.addCleanup(env.close)
        env.apply()
        import io
        from unittest import mock
        p = mock.patch("sys.stderr", io.StringIO())
        p.start()
        self.addCleanup(p.stop)
        from conmux import core, paths
        srv = core.Server("uid", paths.socket_path("uid"))
        srv.listen()
        self.addCleanup(srv._close_all)
        srv.uid = os.getuid() + 1
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.connect(srv.sock_path)
        s.sendall(proto.pack(proto.HELLO, proto.encode_hello(
            {"mode": "control", "ext": ["event"]}, caps=proto.CAP_EXT)))
        import time
        end = time.monotonic() + 5
        while srv.clients and time.monotonic() < end:
            srv.loop.run_once(0.05)
        self.assertEqual(srv.clients, {})


if __name__ == "__main__":
    unittest.main()

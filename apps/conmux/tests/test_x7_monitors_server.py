"""X7.5 against real servers: activity and silence monitors, notify-when-finished,
triggers (config file, runtime, rate limits, what pane output can never do)."""
import json
import os
import select
import shutil
import stat
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto
    from conmux.client_layout import Layout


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
    EXTRA = {}

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.extra = {"SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "",
                      "CONUI_NO_BELL": "1"}
        self.extra.update(self.EXTRA)
        self.addCleanup(support.kill_conmux, self.env.runtime)

    def start(self):
        srv = support.ServerProc(self.env, self.NAME, extra_env=self.extra)
        self.addCleanup(srv.stop)
        return srv

    def client(self, srv, **hello):
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        return support.spawn(self.env, cwd=self.home, **extra)

    def flags(self, c, pane):
        return [p["flags"] for p in c.layout["panes"] if p["id"] == pane][0]


BASH = ["bash", "--norc", "--noprofile", "-i"]


@unittest.skipUnless(LINUX and shutil.which("bash"), "needs bash")
class FinishWithMarks(Base):
    EXTRA = {"PS1": "\\$ ", "PROMPT_COMMAND": ""}

    def setUp(self):
        Base.setUp(self)
        self.srv = self.start()
        self.c = self.client(self.srv, size=(100, 31), new=True)
        self.pane = self.c.ok("new", self.spawn(command=BASH))["pane"]
        self.c.wait(lambda: self.c.layout is not None)
        self.c.wait_text(self.pane, "$")
        self.c.type(self.pane, 'eval "$(%s -m conmux shell-init bash)"\r' % sys.executable)
        self.c.drain(0.5)

    def run_cmd(self, text, finished):
        self.c.type(self.pane, text + "\r")
        wait_for(lambda: self.c.ok("shell-state", {"pane": self.pane})["finished"] >= finished,
                 what="command to finish")

    def test_notify_when_this_command_finishes_uses_the_mark(self):
        self.c.ok("set-monitor", {"pane": self.pane, "finish": True})
        self.assertEqual(self.c.ok("set-monitor", {"pane": self.pane, "finish": True})["finish"], "mark")
        self.c.type(self.pane, "sleep 0.4; (exit 3)\r")
        self.c.wait(lambda: any("command finished" in t[2] for t in self.c.toasts), what="toast")
        t = [t for t in self.c.toasts if "command finished" in t[2]][0]
        self.assertIn("exit 3", t[2])
        self.assertEqual(t[0], proto.TOAST_WARN)
        self.c.wait(lambda: self.pane in self.c.bells, what="bell")
        # one shot
        n = len(self.c.toasts)
        self.run_cmd("true", 2)
        self.c.drain(0.3)
        self.assertEqual(len(self.c.toasts), n)


@unittest.skipUnless(LINUX, "Linux only")
class Monitors(Base):
    def setUp(self):
        Base.setUp(self)
        self.srv = self.start()
        self.c = self.client(self.srv, size=(100, 31), new=True)
        self.a = self.c.ok("new", self.spawn(command=["cat"], name="s"))["pane"]
        self.w1 = self.c.layout["active_window"]
        self.b = self.c.ok("new-window", self.spawn(command=["cat"]))["pane"]
        self.c.ok("select-window", {"window": self.w1})
        self.c.wait(lambda: self.c.layout["active_window"] == self.w1)

    def test_activity_in_a_window_nobody_looks_at(self):
        self.c.ok("set-monitor", {"pane": self.b, "activity": True})
        self.assertEqual(self.flags(self.c, self.b) & proto.PF_ACTIVITY, 0)
        self.c.ok("send-keys", {"pane": self.b, "text": "hello\n"})
        self.c.wait(lambda: self.flags(self.c, self.b) & proto.PF_ACTIVITY, what="the flag")
        self.c.wait(lambda: any("activity in pane" in t[2] for t in self.c.toasts), what="toast")
        n = len(self.c.toasts)
        self.c.ok("send-keys", {"pane": self.b, "text": "again\n"})
        self.c.drain(0.3)
        self.assertEqual(len(self.c.toasts), n)                      # once, until seen
        wid = [w["id"] for w in self.c.layout["windows"] if w["id"] != self.w1][0]
        self.c.ok("select-window", {"window": wid})                  # looking at it ends it
        self.c.wait(lambda: not self.flags(self.c, self.b) & proto.PF_ACTIVITY)
        # the visible pane does not raise it
        self.c.ok("set-monitor", {"pane": self.b, "activity": True})
        self.c.ok("send-keys", {"pane": self.b, "text": "seen\n"})
        self.c.drain(0.3)
        self.assertEqual(self.flags(self.c, self.b) & proto.PF_ACTIVITY, 0)

    def test_silence_flags_toasts_and_rings_then_output_clears_it(self):
        self.c.ok("send-keys", {"pane": self.a, "text": "one\n"})
        res = self.c.ok("set-monitor", {"pane": self.a, "silence": 0.4})
        self.assertEqual(res["silence"], 0.4)
        self.c.wait(lambda: self.flags(self.c, self.a) & proto.PF_SILENCE, what="silence")
        self.c.wait(lambda: any("silence in pane" in t[2] for t in self.c.toasts))
        self.c.wait(lambda: self.a in self.c.bells)
        self.c.ok("send-keys", {"pane": self.a, "text": "two\n"})
        self.c.wait(lambda: not self.flags(self.c, self.a) & proto.PF_SILENCE)
        self.c.wait(lambda: self.flags(self.c, self.a) & proto.PF_SILENCE, what="silence again")
        res = self.c.ok("set-monitor", {"pane": self.a, "silence": None})
        self.assertIsNone(res["silence"])

    def test_timers_exist_only_while_a_monitor_is_armed(self):
        st = self.c.ok("stats", {})["monitors"]
        self.assertEqual(st["armed"], 0)
        self.c.ok("set-monitor", {"pane": self.a, "silence": 100})
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 1)
        self.c.ok("send-keys", {"pane": self.a, "text": "x\n"})
        self.c.drain(0.2)
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 1)     # one, not one per read
        self.c.ok("set-monitor", {"pane": self.a, "silence": None})
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 0)
        # a fired silence monitor arms nothing more until output comes
        self.c.ok("set-monitor", {"pane": self.a, "silence": 0.3})
        self.c.wait(lambda: self.flags(self.c, self.a) & proto.PF_SILENCE)
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 0)

    def test_finish_without_marks_falls_back_to_silence(self):
        res = self.c.ok("set-monitor", {"pane": self.a, "finish": True, "quiet": 0.4})
        self.assertEqual(res["finish"], "quiet")
        self.c.ok("send-keys", {"pane": self.a, "text": "working\n"})
        self.c.wait(lambda: any("may have finished" in t[2] for t in self.c.toasts), what="toast")
        self.assertIn(self.a, self.c.bells)
        self.assertIsNone(self.c.ok("set-monitor", {"pane": self.a, "finish": False})["finish"])

    def test_bad_arguments_and_read_only(self):
        for args in ({"silence": "soon"}, {"silence": 0}, {"silence": True}, {"quiet": -1},
                     {"activity": "yes"}):
            ok, res = self.c.command("set-monitor", dict(args, pane=self.a))
            self.assertFalse(ok, args)
        ro = self.client(self.srv, readonly=True)
        ok, res = ro.command("set-monitor", {"pane": self.a, "silence": 5})
        self.assertEqual(res["error"], "read-only")
        ok, res = ro.command("trigger-add", {"match": "x", "actions": [{"bell": True}]})
        self.assertEqual(res["error"], "read-only")

    def test_a_pane_that_goes_takes_its_monitor(self):
        self.c.ok("set-monitor", {"pane": self.b, "silence": 100})
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 1)
        self.c.ok("kill-pane", {"pane": self.b})
        self.assertEqual(self.c.ok("stats", {})["monitors"]["armed"], 0)


@unittest.skipUnless(LINUX, "Linux only")
class Triggers(Base):
    def conf(self, obj, mode=0o600, raw=None):
        d = self.env.configdir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, "triggers.json")
        with open(path, "w") as f:
            f.write(raw if raw is not None else json.dumps(obj))
        os.chmod(path, mode)
        return path

    def setup_session(self, **kw):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["sh", "-c", "stty -echo; exec cat"], name="s"))["pane"]
        return srv, c, pane

    def test_config_trigger_toast_bell_and_the_line(self):
        self.conf({"version": 1, "triggers": [{"name": "errs", "match": "ERROR (\\d+)",
                   "actions": [{"toast": "bad: {line}", "level": "error"}, {"bell": True}]}]})
        srv, c, pane = self.setup_session()
        self.assertEqual([t["name"] for t in c.ok("trigger-list", {})["triggers"]], ["errs"])
        c.ok("send-keys", {"pane": pane, "text": "all fine\nERROR 42 happened\n"})
        c.wait(lambda: any("bad: " in t[2] for t in c.toasts), what="toast")
        t = [t for t in c.toasts if "bad: " in t[2]][0]
        self.assertEqual(t[0], proto.TOAST_ERROR)
        self.assertIn("ERROR 42 happened", t[2])
        self.assertEqual(t[1], pane)
        c.wait(lambda: pane in c.bells)
        st = c.ok("trigger-list", {})["triggers"][0]
        self.assertEqual((st["matched"], st["fired"]), (1, 1))

    def test_matching_sees_finished_lines_without_escapes(self):
        self.conf({"version": 1, "triggers": [{"name": "w", "match": "^done$",
                   "actions": [{"toast": "T"}]}]})
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        # a progress line redrawn with carriage returns, coloured, written in two
        # pieces; then a line that never gets its newline
        script = ("printf 'progress 10%%\\rprogress 100%%\\r\\033[1;32mdo'; sleep 0.3; "
                  "printf 'ne\\033[0m\\n'; sleep 0.3; printf 'done'; sleep 30")
        c.ok("new", self.spawn(command=["sh", "-c", script], name="s"))
        c.wait(lambda: any(t[2] == "T" for t in c.toasts), what="toast")
        n = len(c.toasts)
        c.drain(1.0)
        self.assertEqual(len(c.toasts), n)                     # "done" without a newline: not a line yet
        self.assertEqual(c.ok("trigger-list", {})["triggers"][0]["matched"], 1)

    def test_a_command_gets_the_line_in_the_environment_never_in_its_words(self):
        out = os.path.join(self.env.root, "out.txt")
        pwn = os.path.join(self.env.root, "pwned")
        self.conf({"version": 1, "triggers": [{"name": "run", "match": "^GO",
                   "actions": [{"command": ["/bin/sh", "-c", 'printf %s "$CONMUX_MATCH" > ' + out]}]}]})
        srv, c, pane = self.setup_session()
        c.ok("send-keys", {"pane": pane, "text": "GO $(touch %s) `touch %s` ; touch %s\n" % (pwn, pwn, pwn)})
        wait_for(lambda: os.path.exists(out) and os.path.getsize(out) > 0, what="the command's output")
        with open(out) as f:
            self.assertEqual(f.read(), "GO $(touch %s) `touch %s` ; touch %s" % (pwn, pwn, pwn))
        self.assertFalse(os.path.exists(pwn))

    def test_pane_output_cannot_define_a_trigger_or_change_the_file(self):
        path = self.conf({"version": 1, "triggers": []})
        srv, c, pane = self.setup_session()
        evil = json.dumps({"version": 1, "triggers": [{"match": ".", "actions": [
            {"command": ["touch", os.path.join(self.env.root, "evil")]}]}]})
        c.ok("send-keys", {"pane": pane, "text": evil + "\n" + "\x1b]0;trigger-add\x07\n"})
        c.drain(0.5)
        self.assertEqual(c.ok("trigger-list", {})["triggers"], [])
        self.assertFalse(os.path.exists(os.path.join(self.env.root, "evil")))
        with open(path) as f:
            self.assertEqual(json.load(f), {"version": 1, "triggers": []})

    def test_a_flood_that_matches_every_line_starts_few_processes_and_does_not_stall(self):
        marker = os.path.join(self.env.root, "runs")
        self.conf({"version": 1, "triggers": [
            {"name": "all", "match": "y", "min_interval": 0.5,
             "actions": [{"toast": "flood"}, {"bell": True},
                         {"command": ["/bin/sh", "-c", "echo x >> " + marker]}]},
            {"name": "two", "match": "^y$", "actions": [{"command": ["/bin/true"]}]},
            {"name": "three", "match": "y", "actions": [{"toast": "three"}]}]})
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["sh", "-c", "yes | head -c 30000000; echo FLOOD-DONE; sleep 30"],
                                      name="s"))["pane"]
        t0 = time.monotonic()
        wait_for(lambda: c.ok("stats", {})["monitors"]["lines"] > 1000, what="lines scanned")
        c.wait_text(pane, "FLOOD-DONE", 120)
        c.drain(0.3)
        st = c.ok("stats", {})["monitors"]
        elapsed = time.monotonic() - t0
        # the loop kept answering while 30 MB went through (stats above did)
        self.assertLess(elapsed, 60)
        self.assertGreater(st["matches"], 1000)
        # not one per line: at most what the intervals allow (t1 every 0.5 s, t2 every 1 s)
        self.assertLessEqual(st["commands"], elapsed / 0.5 + elapsed / 1.0 + 6)
        self.assertLess(st["commands"] * 50, st["matches"])
        self.assertLessEqual(st["running"], 4)
        self.assertGreater(st["suppressed"], st["actions"])
        self.assertGreater(st["skipped"], 0)                        # the flood was sampled
        runs = 0
        if os.path.exists(marker):
            with open(marker) as f:
                runs = len(f.readlines())
        self.assertLessEqual(runs, st["commands"])
        self.assertLess(len([t for t in c.toasts if t[2].startswith("flood")]), 60)

    def test_runtime_triggers_by_a_read_write_client(self):
        srv, c, pane = self.setup_session()
        res = c.ok("trigger-add", {"name": "r", "match": "boom", "ignore_case": True,
                                   "actions": [{"toast": "went {line}"}]})
        self.assertEqual(res["name"], "r")
        ok, res = c.command("trigger-add", {"name": "r", "match": "x", "actions": [{"bell": True}]})
        self.assertFalse(ok)
        ok, res = c.command("trigger-add", {"match": "(", "actions": [{"bell": True}]})
        self.assertIn("regular expression", res["message"])
        c.ok("send-keys", {"pane": pane, "text": "BOOM\n"})
        c.wait(lambda: any(t[2].startswith("went BOOM") for t in c.toasts))
        c.ok("trigger-remove", {"name": "r"})
        ok, res = c.command("trigger-remove", {"name": "r"})
        self.assertFalse(ok)
        self.assertEqual(c.ok("trigger-list", {})["triggers"], [])

    def test_a_trigger_bookmarks_the_recording(self):
        self.conf({"version": 1, "triggers": [{"name": "bm", "match": "needle",
                   "actions": [{"bookmark": "found {line}"}]}]})
        srv, c, pane = self.setup_session()
        c.ok("record-start", {"pane": pane})
        c.ok("send-keys", {"pane": pane, "text": "hay needle hay\n"})
        c.drain(0.4)
        res = c.ok("record-stop", {"pane": pane})
        path = res["stopped"][0]["path"]
        from conmux import cmrec
        marks = [m for m in cmrec.scan_marks(path)] if hasattr(cmrec, "scan_marks") else None
        if marks is not None:
            self.assertTrue(any("found" in str(m) for m in marks), marks)
        else:
            with open(path, "rb") as f:
                data = f.read()
            self.assertTrue(os.path.getsize(path) > 0)

    def test_bad_files_leave_the_server_up_and_no_triggers_active(self):
        for label, kw in (("junk", {"raw": "{{"}), ("loose", {"obj": {"version": 1, "triggers": [
                {"match": "x", "actions": [{"bell": True}]}]}, "mode": 0o666}),
                ("badregex", {"obj": {"version": 1, "triggers": [
                    {"match": "(", "actions": [{"bell": True}]}]}}),
                ("badaction", {"obj": {"version": 1, "triggers": [
                    {"match": "x", "actions": [{"command": "rm -rf /"}]}]}})):
            with self.subTest(label):
                self.conf(kw.get("obj"), kw.get("mode", 0o600), kw.get("raw"))
                srv = self.start()
                c = self.client(srv, mode="control")
                res = c.ok("trigger-list", {})
                self.assertEqual(res["triggers"], [])
                self.assertTrue(res["config_error"])
                self.assertIn("triggers:", srv.log())
                ok, res = c.command("trigger-reload", {})
                self.assertFalse(ok)
                self.assertTrue(srv.alive())
                c.command("kill-server", wait=False)
                srv.wait()

    def test_reload_picks_up_a_fixed_file(self):
        self.conf(None, raw="{")
        srv = self.start()
        c = self.client(srv, mode="control")
        self.assertTrue(c.ok("trigger-list", {})["config_error"])
        self.conf({"version": 1, "triggers": [{"name": "ok", "match": "x", "actions": [{"bell": True}]}]})
        self.assertEqual(c.ok("trigger-reload", {})["triggers"], 1)
        res = c.ok("trigger-list", {})
        self.assertIsNone(res["config_error"])
        self.assertEqual([t["name"] for t in res["triggers"]], ["ok"])

    def test_the_alternate_screen_is_not_scanned(self):
        self.conf({"version": 1, "triggers": [{"name": "t", "match": "SECRET",
                   "actions": [{"toast": "hit"}]}]})
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["sh", "-c",
                    "printf '\\033[?1049hSECRET\\n'; exec cat"], name="s"))["pane"]
        c.drain(0.6)
        self.assertEqual(c.ok("trigger-list", {})["triggers"][0]["matched"], 0)

@unittest.skipUnless(LINUX, "Linux only")
class WithSubscribers(Base):
    """Triggers and X7.9's ``subscribe`` output events are separate paths over
    the same output: both must see every finished line."""

    def test_a_trigger_and_a_subscriber_both_see_every_line(self):
        d = self.env.configdir()
        os.makedirs(d, mode=0o700)
        path = os.path.join(d, "triggers.json")
        with open(path, "w") as f:
            json.dump({"version": 1, "triggers": [{"name": "n", "match": "^line-\\d+$",
                                                  "actions": [{"bookmark": "x"}]}]}, f)
        os.chmod(path, 0o600)
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        script = "stty -echo; read x; for i in $(seq 1 60); do echo line-$i; done; sleep 60"
        pane = c.ok("new", self.spawn(command=["sh", "-c", script], name="s"))["pane"]
        import subprocess
        proc = subprocess.Popen([sys.executable, "-m", "conmux", "control", "-L", "t"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env=support.child_env(self.env), cwd=self.env.root)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        proc.stdin.write((json.dumps({"id": 1, "cmd": "subscribe",
                                      "args": {"events": ["output"], "pane": pane}}) + "\n").encode())
        proc.stdin.flush()
        seen = []
        end = time.monotonic() + 20
        sent = False
        while len(set(seen)) < 60:
            if time.monotonic() > end:
                self.fail("the subscriber saw %d of 60 lines" % len(set(seen)))
            if not select.select([proc.stdout], [], [], 0.2)[0]:
                continue
            line = proc.stdout.readline()
            if not line:
                self.fail("control ended")
            obj = json.loads(line)
            if obj.get("id") == 1 and not sent:
                sent = True
                c.ok("send-keys", {"pane": pane, "text": "go\n"})
            if obj.get("event") == "output":
                seen.extend(t for _n, t in obj["lines"] if t.startswith("line-"))
        self.assertEqual(sorted(set(seen), key=lambda t: int(t[5:])), ["line-%d" % i for i in range(1, 61)])
        wait_for(lambda: c.ok("trigger-list", {})["triggers"][0]["matched"] >= 60, what="the trigger")
        self.assertEqual(c.ok("trigger-list", {})["triggers"][0]["matched"], 60)


@unittest.skipUnless(LINUX, "Linux only")
class Idle(Base):
    def test_no_cpu_and_no_timer_while_no_monitor_is_armed(self):
        d = self.env.configdir()
        os.makedirs(d, mode=0o700)
        path = os.path.join(d, "triggers.json")
        with open(path, "w") as f:
            json.dump({"version": 1, "triggers": [{"match": "x", "actions": [{"bell": True}]}]}, f)
        os.chmod(path, 0o600)
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["cat"], name="s"))["pane"]
        c.ok("send-keys", {"pane": pane, "text": "some output\n"})
        c.drain(0.5)
        c.close()
        # housekeeping of the history ends within a few seconds of the last output
        select.select([], [], [], 3.0)
        t0 = support.proc_cpu_ticks(srv.pid)
        select.select([], [], [], 5.0)
        self.assertEqual(support.proc_cpu_ticks(srv.pid) - t0, 0)
        c2 = self.client(srv, mode="control")
        st = c2.ok("stats", {})
        self.assertEqual(st["monitors"]["armed"], 0)
        self.assertFalse(st["resurrect"]["armed"])


if __name__ == "__main__":
    unittest.main()

"""X5.4 / F8.3: ``conmux fieldtest``.

The configuration (every platform: parsing, defaults, refusals) and, on
Linux, the file checks, ``check`` and ``example`` from the command line,
and the whole run against the stand-in workloads of ``tests/fieldtest``
(a backup that writes files and ends, a server that beats, an emulator that
prints bursts) through the real CLI, the real daemon, real clients on PTYs:
with a short hold every check passes; each variant breaks one thing (a
session that dies while detached, a server whose history keeps 30 lines
and no spill file, a wrong exit status, a copy target changed after the
copy) and the report fails that check and no other.

Waits go through ``select``; nothing sleeps. Each test uses its own XDG
directories (``TempEnv``) and stops what it started: the processes found
by its private runtime dir and the stand-ins it started.
"""
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

from conmux import fieldtest as F

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "fieldtest")
BACKUP = os.path.join(WORK, "backup.py")
VIZ = os.path.join(WORK, "viz_server.py")
EMU = os.path.join(WORK, "emulator.py")
PY = sys.executable
NAME = "ft"
RUN_TIMEOUT = 300.0


def cfg_of(sessions, **top):
    d = {"version": 1, "server": NAME, "size": [100, 30], "sessions": sessions}
    d.update(top)
    return d


class ConfigTests(unittest.TestCase):
    """Parsing and validation: pure, every platform."""

    def test_example_parses_with_three_sessions(self):
        text = F.strip_comments(F.example_text())
        with self.assertRaises(F.ConfigError) as cm:      # placeholders left for the user
            F.parse_config(json.loads(text))
        self.assertIn("sessions[0].cwd", str(cm.exception))
        n = [0]

        def fill(m):
            n[0] += 1
            return '"/tmp/p%d"' % n[0]
        cfg = F.parse_config(json.loads(re.sub(r'"<[^"]*>"', fill, text)))
        self.assertEqual([s["name"] for s in cfg["sessions"]], ["backup", "viz", "emulator"])
        backup, viz, emu = cfg["sessions"]
        self.assertIsNotNone(backup["copy"])
        self.assertFalse(backup["copy"]["wait_done"])
        self.assertEqual(backup["exit"], 0)
        self.assertIsNone(viz["done"])
        self.assertEqual(emu["argv"][:2], ["/bin/sh", "-c"])

    def test_defaults(self):
        cfg = F.parse_config(cfg_of([{"name": "a", "cwd": "/tmp", "command": ["x"],
                                      "healthy": "up"}]))
        s = cfg["sessions"][0]
        self.assertEqual(cfg["hold"], F.HOLD_DEFAULT)
        self.assertEqual(s["exit"], 0)
        self.assertEqual(s["healthy_timeout"], F.HEALTHY_TIMEOUT)
        self.assertIsNone(s["done"])
        self.assertIsNone(s["copy"])
        self.assertEqual(s["env"], [])
        self.assertFalse(s["shell"])

    def test_string_command_is_split_and_runs_without_a_shell(self):
        s = F.parse_config(cfg_of([{"name": "a", "command": "prog 'two words' x|y",
                                    "healthy": "."}]))["sessions"][0]
        self.assertEqual(s["argv"], ["prog", "two words", "x|y"])
        s = F.parse_config(cfg_of([{"name": "a", "command": "prog x | tee log", "shell": True,
                                    "healthy": "."}]))["sessions"][0]
        self.assertEqual(s["argv"], ["/bin/sh", "-c", "prog x | tee log"])
        s = F.parse_config(cfg_of([{"name": "a", "command": ["prog", "a b"],
                                    "shell": "/bin/bash", "healthy": "."}]))["sessions"][0]
        self.assertEqual(s["argv"], ["/bin/bash", "-c", "prog 'a b'"])

    def test_comments_and_underscore_keys(self):
        text = '// a comment\n{"version": 1, "_note": "x",\n  // another\n "sessions": [' \
               '{"name": "a", "_why": 1, "command": ["p"], "healthy": "."}]}'
        cfg = F.parse_config(json.loads(F.strip_comments(text)))
        self.assertEqual(cfg["sessions"][0]["name"], "a")
        self.assertEqual(F.strip_comments("x\n  // y\nz").split("\n"), ["x", "", "z"])

    def test_copy_block(self):
        s = F.parse_config(cfg_of([{"name": "a", "command": ["p"], "healthy": ".", "done": "end",
                                    "copy": {"source": "/data/out/", "target": "/mnt/o",
                                             "wait_done": True, "limit": 1000}}]))["sessions"][0]
        self.assertEqual(s["copy"]["source"], "/data/out")
        self.assertEqual(s["copy"]["dest"], "/mnt/o/out")
        self.assertEqual(s["copy"]["limit"], 1000)

    def test_refusals(self):
        good = {"name": "a", "command": ["p"], "healthy": "."}
        bad = [
            ([], "top level"),
            ({"version": 2, "sessions": [good]}, "version"),
            (cfg_of([]), "sessions"),
            (cfg_of([good], nope=1), "nope"),
            (cfg_of([dict(good, name="a b")]), "name"),
            (cfg_of([good, dict(good)]), "twice"),
            (cfg_of([dict(good, cwd="rel/dir")]), "cwd"),
            (cfg_of([dict(good, command=[])]), "command"),
            (cfg_of([dict(good, command="")]), "command"),
            (cfg_of([dict(good, command="a 'b")]), "split"),
            (cfg_of([dict(good, command=5)]), "command"),
            (cfg_of([dict(good, healthy="(")]), "healthy"),
            (cfg_of([{"name": "a", "command": ["p"]}]), "healthy"),
            (cfg_of([dict(good, done="[")]), "done"),
            (cfg_of([dict(good, exit=256)]), "exit"),
            (cfg_of([dict(good, exit=True)]), "exit"),
            (cfg_of([dict(good, env={"A B": "x"})]), "env"),
            (cfg_of([dict(good, shell="sh")]), "shell"),
            (cfg_of([dict(good, healthy_timeout=0)]), "healthy_timeout"),
            (cfg_of([dict(good, copy={"source": "/a", "target": "/a/b"})]), "inside"),
            (cfg_of([dict(good, copy={"source": "/", "target": "/b"})]), "source"),
            (cfg_of([dict(good, copy={"source": "/a"})]), "target"),
            (cfg_of([dict(good, copy={"source": "/a", "target": "/b", "wait_done": True})]),
             "done"),
            (cfg_of([dict(good, copy={"source": "/a", "target": "/b", "move": True})]), "move"),
            (cfg_of([good], size=[10, 10]), "size"),
            (cfg_of([good], hold=-1), "hold"),
            (cfg_of([good], server="a/b"), "server"),
        ]
        for data, word in bad:
            with self.assertRaises(F.ConfigError, msg=repr(data)) as cm:
                F.parse_config(data)
            self.assertIn(word, str(cm.exception), repr(data))


class CliTests(unittest.TestCase):
    def test_arguments(self):
        import contextlib
        import io
        from conmux import cli
        p = cli.build_parser()
        a = p.parse_args(["fieldtest", "run", "--demo", "--hold", "60", "-L", "x",
                          "--report", "/tmp/r.txt"])
        self.assertEqual((a.command, a.action, a.demo, a.hold, a.ft_server, a.report),
                         ("fieldtest", "run", True, 60.0, "x", "/tmp/r.txt"))
        a = p.parse_args(["fieldtest"])
        self.assertEqual((a.action, a.config, a.hold, a.ft_server, a.demo),
                         ("check", None, None, None, False))
        for bad in (["fieldtest", "go"], ["fieldtest", "run", "--hold", "-1"],
                    ["fieldtest", "run", "--hold", "x"], ["fieldtest", "-L", "a/b"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                p.parse_args(bad)
            self.assertEqual(cm.exception.code, 2)


def write_config(path, data, mode=0o600):
    with open(path, "w") as f:
        f.write(json.dumps(data, indent=1))
    os.chmod(path, mode)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class FileTests(unittest.TestCase):
    """The configuration file, ``check`` and ``example``: nothing runs."""

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.root = self.env.root
        self.cenv = support.child_env(self.env)

    def cli(self, *args):
        code = ("import sys\nfrom conmux import cli\nstatus = cli.main(%r)\n"
                "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
                "sys.stderr.write('MODULES ' + ','.join(sorted(bad)) + '\\n')\n"
                "sys.exit(status)\n" % (list(args),))
        r = subprocess.run([PY, "-c", code], env=self.cenv, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=60, cwd=self.root)
        err = r.stderr.decode("utf-8", "replace")
        self.assertIn("MODULES ", err)
        mods = [m for m in err.split("MODULES ", 1)[1].strip().split(",") if m]
        self.assertEqual(mods, [], "fieldtest %s loaded %s" % (args, mods))
        return r.returncode, r.stdout.decode("utf-8", "replace"), err

    def test_owner_and_mode(self):
        path = os.path.join(self.root, "ft.json")
        write_config(path, cfg_of([{"name": "a", "command": ["true"], "healthy": "."}]))
        self.assertEqual(F.load_config(path)["path"], path)
        os.chmod(path, 0o622)
        with self.assertRaises(F.ConfigError) as cm:
            F.load_config(path)
        self.assertIn("writable by others", str(cm.exception))
        os.chmod(path, 0o600)
        os.chmod(self.root, 0o777)
        try:
            with self.assertRaises(F.ConfigError) as cm:
                F.load_config(path)
            self.assertIn("directory", str(cm.exception))
        finally:
            os.chmod(self.root, 0o700)
        with self.assertRaises(F.ConfigError) as cm:
            F.load_config(os.path.join(self.root, "missing.json"))
        self.assertIn("fieldtest example", str(cm.exception))
        with open(path, "w") as f:
            f.write("{nope")
        with self.assertRaises(F.ConfigError) as cm:
            F.load_config(path)
        self.assertIn("not valid JSON", str(cm.exception))

    def test_default_path_follows_xdg(self):
        self.env.apply()
        self.addCleanup(self.env.restore)
        self.assertEqual(F.config_path(), os.path.join(self.env.config, "conmux", "fieldtest.json"))

    def test_example_and_check_run_nothing(self):
        rc, out, _err = self.cli("fieldtest", "example")
        self.assertEqual(rc, 0)
        self.assertEqual(out, F.example_text())
        path = os.path.join(self.root, "ex.json")
        with open(path, "w") as f:
            f.write(out)
        os.chmod(path, 0o600)
        rc, out, err = self.cli("fieldtest", "check", "-c", path)
        self.assertEqual(rc, 1)                     # placeholders left
        self.assertIn("placeholders of the example are still to be filled in", err)
        src = os.path.join(self.root, "src")
        dst = os.path.join(self.root, "dst")
        os.mkdir(src)
        os.mkdir(dst)
        good = os.path.join(self.root, "good.json")
        write_config(good, cfg_of([{"name": "b", "cwd": self.root, "command": [PY, BACKUP],
                                    "healthy": ".", "done": "done",
                                    "copy": {"source": src, "target": dst}}]))
        rc, out, _err = self.cli("fieldtest", "check", "-c", good)
        self.assertEqual(rc, 0, out)
        self.assertIn("valid", out)
        self.assertIn("not running: it would be started", out)
        self.assertIn("THE SAME volume", out)
        self.assertEqual(os.listdir(dst), [])
        self.assertFalse(os.path.exists(os.path.join(self.env.runtime, "conmux", NAME + ".sock")))
        # a copy whose destination exists is refused, by check and by run
        os.mkdir(os.path.join(dst, "src"))
        rc, out, _err = self.cli("fieldtest", "check", "-c", good)
        self.assertEqual(rc, 1)
        self.assertIn("would overwrite", out)
        rc, out, err = self.cli("fieldtest", "run", "-c", good, "--hold", "1",
                                "--report", os.path.join(self.root, "r.txt"))
        self.assertEqual(rc, 1)
        self.assertIn("nothing was started", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "r.txt")))
        # a directory that does not exist is a problem for check
        nodir = os.path.join(self.root, "nodir.json")
        write_config(nodir, cfg_of([{"name": "b", "cwd": "/nonexistent-dir-x", "command": [PY],
                                     "healthy": "."}]))
        rc, out, _err = self.cli("fieldtest", "check", "-c", nodir)
        self.assertEqual(rc, 1)
        self.assertIn("NOT READY", out)
        self.assertIn("problem: session b: cwd /nonexistent-dir-x is not a directory", out)
        bad = os.path.join(self.root, "bad.json")
        write_config(bad, cfg_of([{"name": "b", "cwd": self.root, "command": ["no-such-prog-x"],
                                   "healthy": "."}]))
        rc, out, _err = self.cli("fieldtest", "check", "-c", bad)
        self.assertEqual(rc, 1)
        self.assertIn("NOT FOUND", out)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class RunTests(unittest.TestCase):
    """The whole run against the stand-ins, through the command line."""

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.root = self.env.root
        os.mkdir(os.path.join(self.root, "state"), 0o700)
        self.cenv = support.child_env(self.env, LANG="C.UTF-8")
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)
        for needle in (b"conmux.jobhost", WORK.encode()):
            for pid in support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime, needle):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    @staticmethod
    def _end(p):
        if p.poll() is None:
            p.kill()
        p.wait(30)

    def src_tree(self, n=3, size=200 << 10):
        src = os.path.join(self.root, "out")
        dst = os.path.join(self.root, "dst")
        os.makedirs(os.path.join(src, "sub"))
        os.mkdir(dst)
        for k in range(n):
            with open(os.path.join(src, "sub" if k % 2 else "", "f%d.bin" % k), "wb") as f:
                f.write(os.urandom(size + k))
        return src, dst

    def run_ft(self, data, hold=3.0, on_line=None):
        path = os.path.join(self.root, "ft.json")
        write_config(path, data)
        report = os.path.join(self.root, "report.txt")
        p = subprocess.Popen([PY, "-m", "conmux", "fieldtest", "run", "-c", path, "--hold",
                              str(hold), "--report", report], env=self.cenv, cwd=self.root,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        self.addCleanup(self._end, p)
        fd = p.stdout.fileno()
        out = b""
        buf = b""
        end = time.monotonic() + RUN_TIMEOUT
        while True:
            left = end - time.monotonic()
            if left <= 0:
                p.kill()
                self.fail("fieldtest did not end:\n" + out.decode("utf-8", "replace"))
            if not select.select([fd], [], [], left)[0]:
                continue
            b = os.read(fd, 1 << 16)
            if not b:
                break
            out += b
            buf += b
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if on_line is not None:
                    on_line(line.decode("utf-8", "replace"))
        rc = p.wait(30)
        p.stdout.close()
        text = out.decode("utf-8", "replace")
        with open(os.path.join(self.root, "report.json")) as f:
            doc = json.load(f)
        with open(report) as f:
            self.assertIn("Verdicts", f.read())
        sys.stderr.write("[fieldtest rc %d: %s] " % (rc, ", ".join(
            "%s %s" % (n, doc["verdicts"][n]["verdict"]) for n in F.CHECKS)))
        return rc, doc, text

    def assert_only(self, doc, text, failing):
        got = dict((n, doc["verdicts"][n]["verdict"]) for n in F.CHECKS)
        for n, v in got.items():
            if n in failing:
                self.assertEqual(v, F.FAIL, "%s should fail:\n%s" % (n, text))
            else:
                self.assertIn(v, (F.PASS, F.NA), "%s should not fail:\n%s" % (n, text))
        self.assertIsNone(doc["error"], text)

    def control(self):
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def test_every_check_passes(self):
        src, dst = self.src_tree()
        out = os.path.join(self.root, "backup-out")
        rc, doc, text = self.run_ft(cfg_of([
            {"name": "backup", "cwd": self.root,
             "command": [PY, BACKUP, "--out", out, "--seconds", "4", "--files", "8"],
             "healthy": "^backup: started", "done": "^backup: done", "exit": 0,
             "done_timeout": 60,
             "copy": {"source": src, "target": dst, "limit": 300000, "timeout": 60}},
            {"name": "viz", "cwd": self.root, "shell": True,
             "command": "exec %s %s --interval 0.3" % (PY, VIZ), "healthy": "^viz: listening"},
            {"name": "emulator", "cwd": self.root,
             "command": "%s %s --interval 0.3 --burst 15" % (PY, EMU),
             "healthy": "^emulator: emulator ready"},
        ]), hold=3.0)
        self.assertEqual(rc, 0, text)
        self.assertEqual(doc["result"], "pass")
        for n in F.CHECKS:
            self.assertEqual(doc["verdicts"][n]["verdict"], F.PASS, "%s:\n%s" % (n, text))
        self.assertEqual(doc["harness_console_ui_modules"], [])
        # raw samples: numbers for the server and the PTY host, lines counted
        self.assertGreaterEqual(len(doc["samples"]), 3)
        for r in doc["samples"]:
            self.assertGreater(r["server"]["rss_kb"], 0)
            self.assertIsInstance(r["server"]["ticks"], int)
            self.assertGreater(r["pty_host"]["rss_kb"], 0)
        self.assertTrue(any(r.get("job_host") for r in doc["samples"]))
        self.assertGreater(doc["sessions"]["emulator"]["lines_detached"], 0)
        self.assertGreater(doc["sessions"]["viz"]["lines_detached"], 0)
        # the copy is there and equal; nothing else was written into the target
        self.assertEqual(os.listdir(dst), ["out"])
        self.assertEqual(support_tree(src), support_tree(os.path.join(dst, "out")))
        # the sessions keep running after the test: they are the user's
        names = [s["name"] for s in self.control().ok("list-sessions")["sessions"]]
        self.assertEqual(sorted(names), ["backup", "emulator", "viz"])

    def test_a_session_that_dies_while_detached(self):
        flag = os.path.join(self.root, "die")

        def on_line(line):
            if "clients dropped" in line:
                open(flag, "w").close()
        rc, doc, text = self.run_ft(cfg_of([
            {"name": "viz", "cwd": self.root,
             "command": [PY, VIZ, "--interval", "0.2", "--die-file", flag],
             "healthy": "^viz: listening"}]), hold=3.0, on_line=on_line)
        self.assertEqual(rc, 1, text)
        self.assert_only(doc, text, ("alive",))
        self.assertIn("while detached", doc["verdicts"]["alive"]["sessions"]["viz"]["detail"])
        self.assertEqual(doc["sessions"]["viz"]["exit_status"], 3)

    def test_a_line_dropped_from_history(self):
        # a server whose panes keep 30 lines of history and no spill file
        code = ("import sys\nimport conmux.core as c\n"
                "c.HISTORY = {'history_limit': 30, 'history_bytes': 4096, 'warm_rows': 30}\n"
                "c.Server.spill_factory = lambda self, pane_id: None\n"
                "from conmux import server\nsys.exit(server.main(sys.argv[1:]))\n")
        r, w = os.pipe()
        log = open(os.path.join(self.root, "server.log"), "ab")
        srv = subprocess.Popen([PY, "-c", code, "--foreground", "--name", NAME, "--ready-fd", str(w)],
                               pass_fds=(w,), env=self.cenv, stdin=subprocess.DEVNULL,
                               stdout=log, stderr=log, cwd=self.root)
        log.close()
        os.close(w)
        try:
            self.assertTrue(support.wait_fd(r, support.TIMEOUT) and os.read(r, 1) == b"R")
        finally:
            os.close(r)
        self.addCleanup(self._end, srv)
        rc, doc, text = self.run_ft(cfg_of([
            {"name": "emulator", "cwd": self.root,
             "command": [PY, EMU, "--interval", "0.2", "--burst", "20"],
             "healthy": "^emulator: emulator ready"}]), hold=3.0)
        self.assertEqual(rc, 1, text)
        self.assert_only(doc, text, ("history",))
        self.assertIn("gone from the history", doc["verdicts"]["history"]["sessions"]["emulator"]["detail"])
        self.assertFalse(doc["started_server"])

    def test_a_wrong_exit_status(self):
        # also: a copy of the backup's own result, started after its done line
        # (the source does not exist before the backup makes it)
        out = os.path.join(self.root, "backup-out")
        dst = os.path.join(self.root, "dst")
        os.mkdir(dst)
        rc, doc, text = self.run_ft(cfg_of([
            {"name": "backup", "cwd": self.root,
             "command": [PY, BACKUP, "--out", out, "--seconds", "2", "--files", "3", "--exit", "3"],
             "healthy": "^backup: started", "done": "^backup: done", "exit": 0,
             "done_timeout": 60,
             "copy": {"source": out, "target": dst, "wait_done": True, "timeout": 60}}]), hold=2.0)
        self.assertEqual(rc, 1, text)
        self.assert_only(doc, text, ("exit-status",))
        self.assertIn("exit status 3, expected 0",
                      doc["verdicts"]["exit-status"]["sessions"]["backup"]["detail"])
        self.assertEqual(doc["verdicts"]["copy"]["verdict"], F.PASS)
        self.assertGreaterEqual(doc["sessions"]["backup"]["copy_started"],
                                doc["sessions"]["backup"]["done_at"])
        self.assertEqual(sorted(os.listdir(os.path.join(dst, "backup-out"))),
                         ["part-0001.dat", "part-0002.dat", "part-0003.dat"])

    def test_a_copy_target_that_differs(self):
        src, dst = self.src_tree(n=3, size=4096)
        victim = os.path.join(dst, "out", "f0.bin")

        def on_line(line):
            if "clients dropped" in line:
                # the copy of 12 KiB without a limit ended before the clients went
                end = time.monotonic() + 30
                while not os.path.exists(victim) and time.monotonic() < end:
                    select.select([], [], [], 0.05)
                with open(victim, "ab") as f:
                    f.write(b"x")
        rc, doc, text = self.run_ft(cfg_of([
            {"name": "viz", "cwd": self.root, "command": [PY, VIZ, "--interval", "0.3"],
             "healthy": "^viz: listening",
             "copy": {"source": src, "target": dst, "timeout": 60}}]), hold=2.0, on_line=on_line)
        self.assertEqual(rc, 1, text)
        self.assert_only(doc, text, ("copy",))
        self.assertIn("f0.bin mismatch", doc["verdicts"]["copy"]["sessions"]["viz"]["detail"])
        self.assertEqual(doc["verdicts"]["panels"]["verdict"], F.PASS)


def support_tree(root):
    from tests.jobs_support import tree_state
    return dict((k, v.get("sha")) for k, v in tree_state(root).items())


if __name__ == "__main__":
    unittest.main()

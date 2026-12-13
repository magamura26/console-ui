"""X7.13: ``conmux attach --ssh`` end to end.

The client is the headless one of test_mvp (``mvp_client.py``: the real
command line entry, ``sshlink``, ``ClientApp`` on a PipeTransport). ``ssh``
is a stand-in (``ssh_support``): a script that ignores the host and runs the
remote command locally with this test's environment, so the real
``conmux proxy`` and a real server are at the other end of the pipes. Only
the sshd and the network are missing; the last class runs the same attach
through the real ``ssh localhost`` and skips itself where there is no key
login to localhost.

Every wait goes through ``select`` with a deadline; nothing sleeps.
"""
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests import ssh_support
from tests.test_mvp import Driver, SIZE, alive
from tests.support import LINUX

NAME = "rs"
HOST = "remote.example"
TIMEOUT = 20.0


def _wait_gone(pid, timeout=TIMEOUT):
    return support.wait_exit(pid, timeout)


class Base(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        os.mkdir(os.path.join(self.env.root, "config"), 0o700)
        self.standin = ssh_support.write_standin(self.env.root)
        self.log = os.path.join(self.env.root, "standin.log")
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=os.path.join(self.env.root, "config"),
                                      PS1="$ ", ENV="", CONUI_NO_BELL="1", LANG="C.UTF-8",
                                      CONMUX_SSH=self.standin, STANDIN_LOG=self.log)
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV", "CONMUX_REMOTE"):
            self.cenv.pop(k, None)
        self.addCleanup(support.kill_conmux, self.env.runtime)

    def start_server(self, session="work"):
        srv = support.ServerProc(self.env, NAME, extra_env={"SHELL": "/bin/sh", "HOME": self.home,
                                                            "PS1": "$ ", "ENV": ""})
        self.addCleanup(srv.stop)
        ctl = support.RawClient(self.env.socket(NAME))
        self.addCleanup(ctl.close)
        ctl.hello(mode="control")
        ctl.ok("new", support.spawn(self.env, cwd=self.home, name=session))
        self.ctl = ctl
        self.srv = srv
        return srv

    def assertAttached(self, n, timeout=TIMEOUT):
        """The session ``work`` has ``n`` clients (the server drops a closed
        connection a moment after the peer closed it)."""
        end = time.monotonic() + timeout
        while True:
            got = self.ctl.ok("list-sessions")["sessions"][0]["attached"]
            if got == n or time.monotonic() > end:
                self.assertEqual(got, n)
                return
            self.ctl.pump(0.1)

    def driver(self, args, env=None, size=SIZE):
        d = Driver(self.env, args, size, env or self.cenv)
        self.addCleanup(d.close)
        return d

    def standin_runs(self):
        try:
            with open(self.log) as f:
                return [json.loads(line) for line in f.read().splitlines()]
        except OSError:
            return []

    def run_cli(self, args, env=None, timeout=30):
        return subprocess.run([sys.executable, "-m", "conmux"] + args, env=env or self.cenv,
                              capture_output=True, text=True, timeout=timeout, cwd=self.env.root,
                              stdin=subprocess.DEVNULL)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestAttach(Base):
    def test_attach_type_echo_detach(self):
        self.start_server()
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work"])
        d.ok("wait_panes", count=1)
        pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        d.type("echo $((6*7))-through-ssh\r")
        d.ok("wait_text", pane=pane, needle="42-through-ssh")
        runs = self.standin_runs()
        self.assertEqual(len(runs), 1)
        argv = runs[0]["argv"]
        self.assertEqual(argv[0], "-T")
        self.assertEqual(argv[-3:], ["--", HOST, "conmux proxy -L %s" % NAME])
        self.assertIn("ServerAliveInterval=15", argv)
        d.keys("CTRL_B", "d")
        ex = d.wait_exit()
        self.assertEqual(ex["exit"], 0)
        self.assertEqual(ex["message"], "[detached (from session work)]")
        self.assertTrue(_wait_gone(runs[0]["pid"]), "the stand-in ssh (and its proxy) stayed")
        self.assertTrue(self.srv.alive())
        sess = self.ctl.ok("list-sessions")["sessions"]
        self.assertEqual([(s["name"], s["attached"]) for s in sess], [("work", 0)])
        self.assertEqual(d.stderr().strip(), "[detached (from session work)]")

    def test_attach_without_a_session_name_takes_the_last_one(self):
        self.start_server("only")
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME])
        d.ok("wait_panes", count=1)
        self.assertEqual(d.call("dump")["layout"]["session"], "only")
        d.keys("CTRL_B", "d")
        self.assertEqual(d.wait_exit()["exit"], 0)

    def test_read_only_attach_sends_nothing(self):
        self.start_server()
        ro = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work", "-r"])
        ro.ok("wait_panes", count=1)
        pane = ro.call("dump")["layout"]["active"]
        ro.ok("wait_text", pane=pane, needle="$")
        ro.type("echo $((6*7))-read-only\r")                  # dropped by the server
        rw = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work"])
        rw.ok("wait_panes", count=1)
        rw.type("echo $((6*7))-writer\r")
        rw.ok("wait_text", pane=pane, needle="42-writer")
        ro.ok("wait_text", pane=pane, needle="42-writer")      # the reader sees what the writer does
        text = "\n".join("".join(g).rstrip() for g, _s in ro.call("dump")["panes"][str(pane)]["rows"])
        self.assertNotIn("42-read-only", text)
        self.assertNotIn("echo $((6*7))-read-only", text)
        self.assertNotIn("-r", self.standin_runs()[0]["argv"])      # -r is HELLO's, not ssh's

    def test_new_windows_do_not_carry_this_machines_cwd_or_display(self):
        self.start_server()
        env = dict(self.cenv)
        env["DISPLAY"] = ":99"
        env["SSH_AUTH_SOCK"] = "/nonexistent/agent"
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work"], env=env)
        d.ok("wait_panes", count=1)
        first = d.call("dump")["layout"]["active"]
        d.keys("CTRL_B", "c")
        end = time.monotonic() + TIMEOUT
        pane = first
        while pane == first:
            self.assertLess(time.monotonic(), end, "no new window")
            d.call("wait_frame", timeout=0.5)
            pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        d.type('pwd; echo "d=${DISPLAY}:a=${SSH_AUTH_SOCK}:end"\r')
        d.ok("wait_text", pane=pane, needle="d=:a=:end")
        lines = ["".join(g).rstrip() for g, _s in d.call("dump")["panes"][str(pane)]["rows"]]
        self.assertIn(self.home, lines)                         # the remote home, not this client's cwd
        self.assertNotIn(self.env.root, lines)
        d.keys("CTRL_B", "d")
        d.wait_exit()


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestRefusals(Base):
    def test_names_that_need_quoting_never_reach_ssh(self):
        for args in (["attach", "--ssh", HOST, "-t", "a b"],
                     ["attach", "--ssh", HOST, "-t", "a;touch pwned"],
                     ["attach", "--ssh", HOST, "-L", "x$(touch pwned)"],
                     ["attach", "--ssh", HOST, "-L", "a'b"],
                     ["attach", "--ssh", HOST, "-L", "../x"]):
            r = self.run_cli(args)
            self.assertEqual(r.returncode, 2, (args, r.stderr))
            self.assertIn("invalid name", r.stderr)
        self.assertEqual(self.standin_runs(), [])
        self.assertFalse(os.path.exists(os.path.join(self.env.root, "pwned")))

    def test_a_host_that_starts_with_a_dash_is_not_an_option(self):
        for host in ("-oProxyCommand=touch pwned", "-oProxyCommand=x", "-x", "-l@host", "a b", "a;b",
                     "$(x)", "a@b@c", "", "h`x`"):
            r = self.run_cli(["attach", "--ssh=" + host])
            self.assertEqual(r.returncode, 2, (host, r.stderr))
            self.assertIn("invalid host", r.stderr)
        r = self.run_cli(["attach", "--ssh", "-oProxyCommand=x"])         # argparse: not a value
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.standin_runs(), [])
        self.assertFalse(os.path.exists(os.path.join(self.env.root, "pwned")))

    def test_extra_ssh_options_after_double_dash(self):
        self.start_server()
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work", "--",
                         "-p", "2222", "-o", "StrictHostKeyChecking=no", "-vv", "-p2223"])
        d.ok("wait_panes", count=1)
        argv = self.standin_runs()[0]["argv"]
        self.assertEqual(argv[:8], ["-T", "-p", "2222", "-o", "StrictHostKeyChecking=no", "-vv", "-p2223",
                                    "-o"])
        self.assertEqual(argv[-3:], ["--", HOST, "conmux proxy -L %s" % NAME])
        d.keys("CTRL_B", "d")
        d.wait_exit()

    def test_options_that_would_break_the_stream_or_name_a_second_host(self):
        for opts in (["-t"], ["-tt"], ["-vt"], ["-N"], ["-f"], ["-W", "x:1"], ["otherhost"],
                     ["-p"], ["-p", "22", "evil"], ["--"], ["-"]):
            r = self.run_cli(["attach", "--ssh", HOST, "--"] + opts)
            self.assertEqual(r.returncode, 1, (opts, r.stderr))
            self.assertIn("conmux:", r.stderr)
        self.assertEqual(self.standin_runs(), [])

    def test_ssh_options_without_ssh_are_refused(self):
        r = self.run_cli(["attach", "-t", "work", "-p", "22"])
        self.assertEqual(r.returncode, 2)
        r = self.run_cli(["attach", "stray"])
        self.assertEqual(r.returncode, 2)

    def test_the_command_line_pieces(self):
        from conmux import sshlink
        self.assertEqual(sshlink.remote_command("x", {}), "conmux proxy -L x")
        self.assertEqual(sshlink.remote_command("a.b_c-1", {"CONMUX_REMOTE": "env A=b:c /opt/c/bin/conmux"}),
                         "env A=b:c /opt/c/bin/conmux proxy -L a.b_c-1")
        for bad in ("a b", "a;b", "$(x)", "a'b", "", "x" * 65, "../x", "a\nb"):
            with self.assertRaises(sshlink.SshError, msg=bad):
                sshlink.remote_command(bad, {})
        for bad in ("conmux; rm -rf ~", "conmux && x", "`x`", "$(x)", "a|b", "a'b", "a\"b", ""):
            if not bad:
                continue
            with self.assertRaises(sshlink.SshError, msg=bad):
                sshlink.remote_command("x", {"CONMUX_REMOTE": bad})
        argv = sshlink.ssh_argv("me@host", "s", ["-p", "22"], {"CONMUX_SSH": "/x/ssh"})
        self.assertEqual(argv[0], "/x/ssh")
        self.assertEqual(argv[-3:], ["--", "me@host", "conmux proxy -L s"])
        self.assertEqual(sshlink.ssh_argv("h", "s", (), {})[0], "ssh")
        for host in ("host", "user@host", "user@10.0.0.1", "h-1.example.com", "fe80::1", "::1", "u_1@h", "u@::1"):
            self.assertEqual(sshlink.valid_host(host), host)

    def test_ssh_that_cannot_start(self):
        env = dict(self.cenv)
        env["CONMUX_SSH"] = os.path.join(self.env.root, "no-such-ssh")
        r = self.run_cli(["attach", "--ssh", HOST, "-L", NAME], env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("cannot run", r.stderr)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestHandshake(Base):
    def attach_fails(self, extra_env, args=None):
        env = dict(self.cenv)
        env.update(extra_env)
        d = self.driver(args or ["attach", "--ssh", HOST, "-L", NAME, "-t", "work"], env=env)
        ex = d.wait_exit()
        err = d.stderr()
        return ex, err

    def test_version_mismatch_names_both_versions_server_newer(self):
        from conmux import __version__
        ex, err = self.attach_fails({"STANDIN_FAKE": ssh_support.FAKE_MISMATCH,
                                     "FAKE_DETAILS": json.dumps({"client": [1, 1], "server": [2, 3],
                                                                 "server_version": "conmux 9.9.9"})})
        self.assertEqual(ex["exit"], 1)
        self.assertIn("conmux %s" % __version__, err)
        self.assertIn("conmux 9.9.9 on %s" % HOST, err)
        self.assertIn("protocol 1", err)
        self.assertIn("protocol 2-3", err)
        self.assertIn("the local conmux is older: update it", err)

    def test_version_mismatch_server_older(self):
        ex, err = self.attach_fails({"STANDIN_FAKE": ssh_support.FAKE_MISMATCH,
                                     "FAKE_DETAILS": json.dumps({"client": [1, 1], "server": [0, 0],
                                                                 "server_version": "conmux 0.0.1"})})
        self.assertEqual(ex["exit"], 1)
        self.assertIn("conmux 0.0.1 on %s" % HOST, err)
        self.assertIn("conmux on %s is older: update it there" % HOST, err)

    def test_a_server_that_chooses_a_version_the_client_lacks(self):
        from conmux import __version__
        ex, err = self.attach_fails({"STANDIN_FAKE": ssh_support.FAKE_WELCOME})
        self.assertEqual(ex["exit"], 1)
        self.assertIn("protocol version mismatch", err)
        self.assertIn("conmux %s speaks protocol 1" % __version__, err)
        self.assertIn("server chose protocol version 9", err)
        self.assertIn("on %s" % HOST, err)

    def test_a_real_server_names_itself_in_a_version_refusal(self):
        from conmux import __version__, proto
        self.start_server()
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.send(proto.HELLO, proto.encode_hello({"mode": "control"}, vmin=7, vmax=9))
        c.wait(lambda: c.error is not None, what="ERROR")
        code, message, details = c.error[:3] if isinstance(c.error, tuple) else (None, None, None)
        self.assertEqual(code, proto.E_VERSION)
        self.assertEqual(details["server_version"], "conmux %s" % __version__)
        self.assertEqual(details["server"], [proto.PROTOCOL_MIN, proto.PROTOCOL_VERSION])

    def test_noise_before_the_protocol_is_reported_not_parsed(self):
        self.start_server()
        for banner in ("Welcome to the remote host\n", "hi\n", "\x1b[31mLast login: today\x1b[0m\r\n"):
            ex, err = self.attach_fails({"STANDIN_BANNER": banner})
            self.assertEqual(ex["exit"], 1, banner)
            self.assertIn("wrote text before the conmux protocol", err)
            self.assertNotIn("\x1b", err)                          # shown with the controls made visible
            self.assertIn(banner.strip().split("\n")[0][:5].replace("\x1b", "␛"), err)
        self.assertAttached(0)             # no client was left attached to the session

    def test_ssh_messages_before_welcome_reach_the_terminal(self):
        self.start_server()
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work"],
                        env=dict(self.cenv, STANDIN_STDERR="Warning: Permanently added 'remote.example' to the list"))
        d.ok("wait_panes", count=1)
        d.keys("CTRL_B", "d")
        d.wait_exit()
        err = d.stderr()
        self.assertIn("Warning: Permanently added 'remote.example'", err)

    def test_remote_without_conmux(self):
        ex, err = self.attach_fails({"CONMUX_REMOTE": "nosuchconmux"})
        self.assertEqual(ex["exit"], 1)
        self.assertIn("ssh exit status 127", err)
        self.assertIn("conmux was not found on %s" % HOST, err)
        self.assertIn("CONMUX_REMOTE", err)

    def test_no_server_on_the_remote(self):
        ex, err = self.attach_fails({})
        self.assertEqual(ex["exit"], 1)
        self.assertIn("ssh to %s ended before the server answered" % HOST, err)
        self.assertIn("no server running", err)                    # the proxy's own line, relayed

    def test_no_such_session(self):
        self.start_server()
        ex, err = self.attach_fails({}, ["attach", "--ssh", HOST, "-L", NAME, "-t", "nope"])
        self.assertEqual(ex["exit"], 1)
        self.assertIn("no session 'nope'", err)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestHelloAndGo(Base):
    """A client that sends HELLO and closes at once (a client that found
    noise before the protocol does) leaves no ghost in the session: the
    server used to attach a client that its WELCOME write had dropped."""

    def test_no_ghost_client_after_hello_and_close(self):
        import socket
        from conmux import proto
        self.start_server()
        hello = proto.pack(proto.HELLO, proto.encode_hello({"mode": "attach", "session": "work",
                                                            "size": [80, 24]}))
        for _ in range(60):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(self.env.socket(NAME))
            s.sendall(hello)
            s.close()
        self.assertAttached(0)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestBrokenLink(Base):
    def attach(self, extra_env):
        self.start_server()
        env = dict(self.cenv)
        env.update(extra_env)
        d = self.driver(["attach", "--ssh", HOST, "-L", NAME, "-t", "work"], env=env)
        d.ok("wait_panes", count=1)
        pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        return d, self.standin_runs()[0]["pid"]

    def test_ssh_lost_its_connection(self):
        d, pid = self.attach({"STANDIN_WRAP": "client_loop: send disconnect: Broken pipe"})
        t0 = time.monotonic()
        os.kill(pid, signal.SIGTERM)
        ex = d.wait_exit()
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(ex["exit"], 1)
        msg = ex["message"]
        self.assertTrue(msg.startswith("conmux: the link to %s ended" % HOST), msg)
        self.assertIn("(ssh exit status 255)", msg)
        self.assertIn("client_loop: send disconnect: Broken pipe", msg)
        self.assertNotIn("\n", msg)
        self.assertIn(msg, d.stderr())                       # said once, on stderr
        self.assertTrue(self.srv.alive())                    # the server is not affected
        self.assertAttached(0)

    def test_ssh_killed(self):
        d, pid = self.attach({})
        os.kill(pid, signal.SIGKILL)
        ex = d.wait_exit()
        self.assertEqual(ex["exit"], 1)
        self.assertIn("the link to %s ended" % HOST, ex["message"])
        self.assertIn("killed by signal 9", ex["message"])

    def test_server_killed_while_attached(self):
        d, pid = self.attach({})
        self.ctl.close()
        r = self.run_cli(["kill-server", "-L", NAME])
        self.assertEqual(r.returncode, 0, r.stderr)
        ex = d.wait_exit()
        self.assertEqual(ex["exit"], 1)
        self.assertTrue(_wait_gone(pid), "ssh stayed after the server went")


def real_ssh_works():
    ssh = shutil.which("ssh")
    if ssh is None:
        return False
    try:
        r = subprocess.run([ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "localhost", "true"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestRealSsh(Base):
    """The same attach through the real ``ssh localhost``: attach, type,
    detach. Skipped where ``ssh -o BatchMode=yes localhost true`` does not
    work (no sshd, no key login)."""

    @classmethod
    def setUpClass(cls):
        if not real_ssh_works():
            raise unittest.SkipTest("no key login to localhost (ssh -o BatchMode=yes localhost true fails)")

    def test_attach_type_detach_through_localhost(self):
        self.start_server()
        env = dict(self.cenv)
        env.pop("CONMUX_SSH", None)                       # the real ssh from PATH
        # the remote side starts in a login shell without this test's variables
        env["CONMUX_REMOTE"] = ("env XDG_RUNTIME_DIR=%s XDG_STATE_HOME=%s PYTHONPATH=%s:%s %s -m conmux"
                                % (self.env.runtime, self.env.state, support.ROOT, support.PKG,
                                   sys.executable))
        d = self.driver(["attach", "--ssh", "localhost", "-L", NAME, "-t", "work", "--",
                         "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"], env=env)
        d.ok("wait_panes", count=1)
        pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        d.type("echo $((6*7))-real-ssh\r")
        d.ok("wait_text", pane=pane, needle="42-real-ssh")
        d.keys("CTRL_B", "d")
        ex = d.wait_exit()
        self.assertEqual(ex["exit"], 0)
        self.assertEqual(ex["message"], "[detached (from session work)]")


if __name__ == "__main__":
    unittest.main()

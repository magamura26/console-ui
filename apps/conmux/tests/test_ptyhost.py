"""X9.1: the PTY host, a process of its own that owns the panes.

Panes are children of the host, not of the server; the host loaded no
emulator, codec or UI module and runs no thread; idle, neither process
uses CPU; a pane inherits no fd but its terminal; every fd of the server
and of the host is close-on-exec; a pane started while another one floods
(reader thread in the server) is still forked by the threadless host; the
flood-mode tests of X5.3 pass with the masters read through the duplicates
the host passed; the host's PSS and RSS are reported."""
import os
import signal
import sys
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import ptyhost, ptylink
    from tests import test_server_flood as _flood
    from tests.test_server_panes import Harness

#: modules the host must not have loaded
FORBIDDEN = ("console_ui.vt", "console_ui.cellcodec", "console_ui.keyenc", "console_ui.screen",
             "console_ui.app", "console_ui.widgets", "console_ui.menus", "console_ui.themes",
             "console_ui.i18n", "console_ui.transport", "console_ui.keyboard",
             "conmux.core", "conmux.proto", "conmux.recorder", "threading")


def stat_of(pid):
    with open("/proc/%d/stat" % pid) as f:
        st = f.read()
    return st[st.rindex(")") + 2:].split()


def ppid(pid):
    return int(stat_of(pid)[1])


def fd_flags(pid):
    """{fd: (flags, link)} of process ``pid``."""
    out = {}
    d = "/proc/%d/fd" % pid
    for name in os.listdir(d):
        try:
            link = os.readlink(os.path.join(d, name))
            with open("/proc/%d/fdinfo/%s" % (pid, name)) as f:
                flags = int([l for l in f if l.startswith("flags:")][0].split()[1], 8)
        except (OSError, IndexError):
            continue
        out[int(name)] = (flags, link)
    return out


def leaky(pid):
    """fds of ``pid`` above 2 that an exec would keep (no O_CLOEXEC)."""
    return dict((fd, link) for fd, (flags, link) in fd_flags(pid).items()
                if fd > 2 and not flags & os.O_CLOEXEC)


#: prints the pane's own fds as "fd -> target" lines, then "fds-done"
LIST_FDS = ("import os\n"
            "for n in sorted(os.listdir('/proc/self/fd'), key=int):\n"
            "    try: print('fd', n, os.readlink('/proc/self/fd/' + n))\n"
            "    except OSError: pass\n"
            "print('fds-done')\n"
            "import time; time.sleep(300)\n")


def pane_fds(c, pane):
    """The fds a pane running LIST_FDS reported, as {fd: target}."""
    c.wait_text(pane, "fds-done")
    out = {}
    for line in c.text(pane):
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0] == "fd":
            out[int(parts[1])] = parts[2]
    return out


@unittest.skipUnless(LINUX, "Linux only")
class HostProcess(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "h")
        self.addCleanup(self.srv.stop)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=(120, 40))

    def new(self, command):
        return self.c.ok("new", spawn(self.env, command=command))["pane"]

    def pids(self):
        return dict((p["id"], p["pid"]) for p in self.c.ok("list-panes", {"all": True})["panes"])

    def test_panes_are_children_of_the_host(self):
        info = self.c.ok("pty-host")
        self.assertTrue(info["enabled"])
        host = info["pid"]
        self.assertEqual(self.c.ok("stats")["pty_host"], host)
        self.assertEqual(ppid(host), self.srv.pid)             # forked by the server
        with open("/proc/%d/cmdline" % host, "rb") as f:
            self.assertTrue(f.read().startswith(b"conmux-ptyhost\0-L\0h\0"))
        a = self.new(["sh"])
        b = self.c.ok("split", spawn(self.env, command=["cat"]))["pane"]
        pids = self.pids()
        for p in (a, b):
            self.assertEqual(ppid(pids[p]), host)
        self.c.type(b, "through the host\r")
        self.c.wait_text(b, "through the host\nthrough the host")
        self.assertEqual(self.c.ok("pty-host")["panes"], 2)
        # kill-pane ends the process in the host; exit statuses come back
        self.c.ok("kill-pane", {"pane": b})
        self.assertTrue(support.wait_exit(pids[b], 10))
        x = self.c.ok("split", spawn(self.env, command=["sh", "-c", "read x; exit 9"]))["pane"]
        self.c.ok("send-keys", {"pane": x, "keys": ["ENTER"]})
        self.c.wait(lambda: x in self.c.exits, what="PANE_EXIT")
        self.assertEqual(self.c.exits[x], 9)
        self.c.wait(lambda: self.c.ok("pty-host")["panes"] == 1, what="the host forgets")
        ok, res = self.c.command("split", spawn(self.env, command=["/no/such/program"]))
        self.assertFalse(ok)
        self.assertIn("cannot start", res["message"])

    def test_host_loads_no_emulator_and_runs_no_thread(self):
        self.new(["sh"])
        info = self.c.ok("pty-host")
        bad = [m for m in FORBIDDEN if m in info["modules"]]
        self.assertEqual(bad, [])
        self.assertIn("console_ui.ptyproc", info["modules"])
        self.assertEqual(info["tasks"], 1)
        sys.stderr.write("\n[PTY host, 1 pane: PSS %d kB (anon %d, file %d), RSS %d kB, "
                         "private dirty %d kB, shared dirty %d kB; server RSS %d kB] "
                         % (info["pss_kb"], info["pss_anon_kb"], info["pss_file_kb"],
                            info["rss_kb"], info["private_dirty_kb"], info["shared_dirty_kb"],
                            support.rss_kb(self.srv.pid)))
        self.assertLess(info["pss_kb"], 8 << 10)               # target 3 MB: reported above

    def test_idle_host_and_server_use_no_cpu(self):
        self.new(["sh"])
        host = self.c.ok("pty-host")["pid"]
        end = time.monotonic() + 20
        while self.c.ok("stats")["timers"]:     # housekeeping, recorder flush
            self.assertLess(time.monotonic(), end, "timers never stopped")
            self.c.drain(quiet=0.3, limit=2)
        t_host = support.proc_cpu_ticks(host)
        t_srv = support.proc_cpu_ticks(self.srv.pid)
        p1 = self.c.ok("stats")["passes"]
        self.assertFalse(self.c.sel.select(2.0))
        st = self.c.ok("stats")
        self.assertLessEqual(st["passes"] - p1, 2)
        self.assertEqual(st["timers"], 0)
        self.assertEqual(support.proc_cpu_ticks(host) - t_host, 0)
        self.assertLessEqual(support.proc_cpu_ticks(self.srv.pid) - t_srv, 1)

    def test_no_fd_leaks_into_panes_and_all_fds_close_on_exec(self):
        a = self.new([sys.executable, "-c", LIST_FDS])
        fds = pane_fds(self.c, a)
        self.assertEqual(sorted(fds), [0, 1, 2, 3][:len(fds)])  # 3: the listing's own dir fd
        for fd, target in fds.items():
            self.assertNotIn("memfd:", target, fds)
            self.assertNotIn("socket:", target, fds)
            if fd <= 2:
                self.assertTrue(target.startswith("/dev/pts/"), fds)
        host = self.c.ok("pty-host")["pid"]
        self.assertEqual(leaky(host), {})
        self.assertEqual(leaky(self.srv.pid), {})
        kinds = [link for _fl, link in fd_flags(host).values()]
        self.assertTrue(any(k.startswith("/memfd:conmux-ring-p%d" % a) for k in kinds), kinds)

    def test_pane_started_during_a_flood_is_forked_by_the_host(self):
        flood = self.new(["yes"])
        self.c.wait(lambda: self.c.ok("stats")["flood_switches"] >= 1, what="flood mode")
        self.assertGreaterEqual(len(os.listdir("/proc/%d/task" % self.srv.pid)), 2)  # a reader
        new = self.c.ok("split", spawn(self.env, command=["sh"]))["pane"]
        host = self.c.ok("pty-host")
        self.assertEqual(host["tasks"], 1)
        self.assertEqual(ppid(self.pids()[new]), host["pid"])
        self.c.ok("kill-pane", {"pane": flood})

    def test_server_stop_ends_host_and_panes(self):
        a = self.new(["sh"])
        pid = self.pids()[a]
        host = self.c.ok("pty-host")["pid"]
        self.assertEqual(self.srv.stop(), 0)
        self.assertTrue(support.wait_exit(host, 10))
        self.assertTrue(support.wait_exit(pid, 10))
        self.assertIn("stopped", self.srv.log())


@unittest.skipUnless(LINUX, "Linux only")
class HostOff(unittest.TestCase):
    """``CONMUX_PTY_HOST=off``: the server spawns the panes itself."""

    def test_option_off(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        srv = support.ServerProc(env, "o", extra_env={"CONMUX_PTY_HOST": "off"})
        self.addCleanup(srv.stop)
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(size=(80, 25))
        p = c.ok("new", spawn(env, command=["cat"]))["pane"]
        self.assertEqual(c.ok("pty-host"), {"enabled": False})
        self.assertEqual(c.ok("stats")["pty_host"], 0)
        pid = [x["pid"] for x in c.ok("list-panes")["panes"] if x["id"] == p][0]
        self.assertEqual(ppid(pid), srv.pid)
        self.assertEqual(support.host_pids(env.runtime), [])


if LINUX:
    class _HostHarness(Harness):
        """The X5.3 harness with the panes in a real PTY host process."""

        def __init__(self, test, **kw):
            fd, path = tempfile.mkstemp(prefix="conmux-lock-", dir="/tmp")
            os.unlink(path)
            pid, sock = ptyhost.fork_host(fd, "flood", False)
            __import__("gc").unfreeze()         # this test process goes on
            os.close(fd)
            self.host_pid = pid

            def make(loop, on_output, on_exit):
                return ptylink.RemotePtyHost(loop, on_output, on_exit, sock, pid)
            Harness.__init__(self, test, host_factory=make, **kw)

        def close(self):
            Harness.close(self)
            support.wait_exit(self.host_pid, 10)
            try:
                os.waitpid(self.host_pid, 0)
            except ChildProcessError:
                pass

    class FloodThroughTheHost(_flood.TestFlood):
        """Every X5.3 flood test, the masters read through the host's
        duplicates."""

        def setUp(self):
            self.h = _HostHarness(self, history=_flood.BIG)
            self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
            self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

        def test_spawn_is_done_by_the_host(self):
            p = self.spawn(["sleep", "30"])
            self.assertEqual(ppid(p.pid), self.h.host_pid)
            self.assertIsInstance(self.host, ptylink.RemotePtyHost)
            self.h.ps.kill(p)
            self.assertTrue(support.wait_exit(p.pid, 10))


if __name__ == "__main__":
    unittest.main()

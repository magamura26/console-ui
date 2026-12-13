"""X9.3: the server crashes, the panes live on.

``kill -9`` of the server while three panes are busy (a ticker that logs
every line it prints, a shell loop, ``top``) and ``vim`` sits idle: the PTY
host starts a new server and hands it the panes; the pane processes keep
their pids; the real client reconnects on its own and is back within the
time printed (target 1 s); every pane's screen as restored equals the
screen of its flight-recorder ring's last record (read independently from
the host's memfd right after the kill); vim repaints after the one-row
nudge and shows what it showed before; every line the ticker printed
while no server was running is in its pane. A crash of an empty server
ends the host; a server that keeps dying is not restarted for ever, nor one
whose runtime directory was removed."""
import os
import shutil
import signal
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase

TICKER = ("import sys, time\n"
          "log = open(sys.argv[1], 'a')\n"
          "i = 0\n"
          "while True:\n"
          "    i += 1\n"
          "    log.write('%d %.6f\\n' % (i, time.time())); log.flush()\n"
          "    sys.stdout.write('tick %d\\n' % i); sys.stdout.flush()\n"
          "    time.sleep(0.02)\n")


def ring_fds(host):
    """{pane: '/proc/<host>/fd/<n>'} of the host's flight-recorder memfds."""
    out = {}
    d = "/proc/%d/fd" % host
    for name in os.listdir(d):
        try:
            link = os.readlink(os.path.join(d, name))
        except OSError:
            continue
        if link.startswith("/memfd:conmux-ring-p"):
            out[int(link.split("-p", 1)[1].split()[0])] = os.path.join(d, name)
    return out


def ring_screen(path):
    """The text rows of the ring's last record, as the server restores them."""
    from conmux import handover
    fd = os.open(path, os.O_RDONLY)
    try:
        _meta, m, _title, n = handover.screen_from_ring(fd)
    finally:
        os.close(fd)
    if m is None:
        return None, 0
    return ["".join(r[0][:m.cols]).rstrip(" ") for r in m.rows], n


@unittest.skipUnless(LINUX, "Linux only")
class CrashRestart(MultiTest):
    name = "k"

    def pids(self, c):
        return dict((p["id"], p["pid"]) for p in c.ok("list-panes", {"all": True})["panes"])

    def test_kill_9_with_busy_panes(self):
        root = self.env.root
        log = os.path.join(root, "ticks.log")
        with open(os.path.join(root, "notes.txt"), "w") as f:
            f.write("".join("note line %d\n" % i for i in range(1, 40)))
        a = self.raw((160, 50))
        ticker = self.new(a, [sys.executable, "-c", TICKER, log])
        loop = a.ok("split", spawn(self.env, dir="h", command=[
            "sh", "-c", 'while :; do echo "loop $(date +%s%N)"; sleep 0.05; done']))["pane"]
        top = a.ok("split", spawn(self.env, dir="v", command=["top", "-d", "0.3"]))["pane"]
        vim = a.ok("split", spawn(self.env, dir="v", pane=ticker, command=[
            "vim", "-u", "NONE", "-N", "-n", os.path.join(root, "notes.txt")]))["pane"]
        panes = [ticker, loop, top, vim]
        a.wait_text(vim, "note line 1")
        a.wait_text(top, "PID")
        a.wait_text(ticker, "tick 20")
        app = self.app((160, 50))
        self.wait_app(app, lambda: all(self.app_lines(app, p) is not None for p in panes),
                      "the app's keyframes")
        ctl = self.raw(None, mode="control")
        # vim idle long enough for its ring to hold its last screen
        self.settle(a, vim)
        vim_before = ctl.ok("capture-pane", {"pane": vim})
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            a.pump(0.1)
        pids = self.pids(ctl)
        host = ctl.ok("pty-host")["pid"]
        old = self.srv.pid
        rings = ring_fds(host)
        self.assertEqual(sorted(rings), sorted(panes))
        app_id = app.conn.welcome["client_id"]

        from conmux import handover  # noqa: F401 - loaded before the clock starts
        t_wall = time.time()
        t0 = time.monotonic()
        os.kill(old, signal.SIGKILL)
        # the rings as the dead server left them (the new one writes its
        # first block a second after it starts at the earliest)
        want = dict((p, ring_screen(rings[p])) for p in panes)
        t_read = time.monotonic() - t0
        self.assertTrue(support.wait_exit(old, 10))
        self.wait_app(app, lambda: app.reconnects == 1 and app.conn.welcome.get("client_id") != app_id
                      and app.layout is not None, "the reconnect")
        back = time.monotonic() - t0
        servers = [p for p in support.server_pids(self.env.runtime, "k") if p != old]
        self.assertEqual(len(servers), 1, servers)
        new_pid = servers[0]
        self.assertEqual(app.conn.welcome["pid"], new_pid)
        sys.stderr.write("\n[kill -9 of the server: client back after %.3f s (rings read in "
                         "%.3f s)] " % (back, t_read))
        # target 1 s; the new interpreter's imports dominate, and read
        # through WSL's 9p (/mnt/<drive>) they take about a second alone
        self.assertLess(back, 5.0 if support.PKG.startswith("/mnt/") else 1.0)
        self.assertIsNone(app.exit_message)

        c = self.raw((160, 50))
        info = c.ok("pty-host")
        self.assertEqual(info["pid"], host)
        self.assertEqual(self.pids(c), pids)
        for p in panes:
            r = info["restored"][str(p)]
            self.assertEqual(r["source"], "ring", (p, r))
            self.assertEqual(r["records"], want[p][1], p)
            self.assertEqual(r["lines"], want[p][0], "pane %d: restored screen != ring" % p)
        # vim repaints after the one-row nudge and shows what it showed
        # (a repaint clears vim's message line: the file name it showed)
        self.assertIn("notes.txt", vim_before["lines"][-1])

        def repainted():
            now = c.ok("capture-pane", {"pane": vim})["lines"]
            return now[:-1] == vim_before["lines"][:-1] and "notes.txt" not in now[-1]
        try:
            c.wait(repainted, what="vim repainted", timeout=10)
        except AssertionError:
            self.fail("vim:\n%s\n--- before:\n%s\n--- restored:\n%s\n%s" % (
                "\n".join(c.ok("capture-pane", {"pane": vim})["lines"]),
                "\n".join(vim_before["lines"]), "\n".join(info["restored"][str(vim)]["lines"]),
                self.srv.log()))
        # every line the ticker printed while no server ran is there
        c.wait_text(ticker, "tick")
        after = []
        with open(log) as f:
            for line in f:
                n, t = line.split()
                if float(t) > t_wall + 0.005:
                    after.append(int(n))
        self.assertTrue(after)
        last = after[0]
        c.wait(lambda: self.ticks(c, ticker) and max(self.ticks(c, ticker)) > last + 10,
               what="the ticker going on")
        have = set(self.ticks(c, ticker))
        down = [n for n in after if n <= last + 10]
        self.assertEqual([n for n in down if n not in have], [])
        # typing works, the app sees the panes, and kill-server ends it all
        c.type(vim, "Gonew server here")
        c.key(vim, "ESCAPE")
        c.wait_text(vim, "new server here")
        self.wait_app(app, lambda: "new server here" in "\n".join(self.app_lines(app, vim) or []),
                      "the app's view of vim")
        ctl2 = self.raw(None, mode="control")
        ctl2.command("kill-server")
        self.assertTrue(support.wait_exit(new_pid, 10))
        self.assertTrue(support.wait_exit(host, 10))
        for pid in pids.values():
            self.assertTrue(support.wait_exit(pid, 10), pid)

    def ticks(self, c, pane):
        cap = c.ok("capture-pane", {"pane": pane})
        text = c.ok("copy-range", {"pane": pane, "line0": 0, "line1": cap["top"] + 60,
                                   "lines": True})["text"]
        return [int(x.split()[1]) for x in text.split("\n") if x.startswith("tick ")]

    def test_empty_server_crash_ends_the_host(self):
        c = self.raw(None, mode="control")
        host = c.ok("pty-host")["pid"]
        os.kill(self.srv.pid, signal.SIGKILL)
        self.assertTrue(support.wait_exit(host, 10))
        self.assertEqual(support.server_pids(self.env.runtime, "k"), [])

    def test_a_server_that_keeps_dying_is_given_up(self):
        a = self.raw((80, 25))
        p = self.new(a, ["sleep", "300"])
        pid = self.pids(a)[p]
        host = a.ok("pty-host")["pid"]
        victim = self.srv.pid
        for _ in range(10):
            os.kill(victim, signal.SIGKILL)
            support.wait_exit(victim, 10)
            # the next one, as soon as it listens
            end = time.monotonic() + 20
            nxt = None
            while nxt is None and time.monotonic() < end:
                if support.wait_exit(host, 0.1):
                    break
                got = [x for x in support.server_pids(self.env.runtime, "k") if x != victim]
                nxt = got[0] if got else None
            if nxt is None:
                break
            victim = nxt
        self.assertTrue(support.wait_exit(host, 10), "the host restarts for ever")
        self.assertTrue(support.wait_exit(pid, 10), "the pane outlived its host")

    def test_no_restart_when_the_runtime_directory_was_removed(self):
        a = self.raw((80, 25))
        p = self.new(a, ["sleep", "300"])
        pid = self.pids(a)[p]
        host = a.ok("pty-host")["pid"]
        shutil.rmtree(self.env.runtime)
        os.kill(self.srv.pid, signal.SIGKILL)
        self.assertTrue(support.wait_exit(host, 10), "the host started an unreachable server")
        self.assertTrue(support.wait_exit(pid, 10), "the pane outlived its host")
        self.assertEqual(support.server_pids(self.env.runtime, "k"), [])
        self.assertFalse(os.path.exists(self.env.runtime))


if __name__ == "__main__":
    unittest.main()

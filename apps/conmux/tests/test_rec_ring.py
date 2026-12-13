"""X6.4: the flight recorder ring: invariants, restore_state, the cap under
a flood, save-replay, rewind-open, no inheritance by panes."""
import os
import random
import shutil
import sys
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX, spawn
from tests.test_rec_server import RecBase

from console_ui import cellcodec
from console_ui.vt import Vt

from conmux import cast, cmrec, recorder

if LINUX:
    from conmux import ring as ringmod
    from conmux.player import ReplaySource

HAS_MEMFD = hasattr(os, "memfd_create")

FLOOD = r"""
import binascii, os
while True:
    os.write(1, b"".join(binascii.hexlify(os.urandom(39)) + b"\r\n" for _ in range(200)))
"""


def vt_rows(vt):
    return [("".join(r[0][:vt.cols]), [vt.styles[s] for s in r[1][:vt.cols]])
            for _y, r in vt.rows_since(-1)]


def mirror_rows(m):
    return [("".join(r[0][:m.cols]), [m.styles[s] for s in r[1][:m.cols]]) for r in m.rows]


@unittest.skipUnless(HAS_MEMFD, "memfd_create: Linux")
class RingTests(unittest.TestCase):
    def make(self, cap):
        vt = Vt(80, 24)
        r = ringmod.Ring(cap, name="t-ring", meta={"pane": 1})
        self.addCleanup(r.close)
        sink = recorder.RingSink(r, 0.0, cast._immediate)
        tap = recorder.Tap(vt)
        tap.attach(sink, 0.0)
        return vt, r, sink, tap

    def drive(self, vt, sink, tap, n, seed=5, t=0.0):
        rnd = random.Random(seed)
        for i in range(n):
            t += rnd.choice((0.01, 0.1, 0.4))
            k = i % 7
            if k == 3:
                vt.feed("\x1b[?1049h\x1b[H\x1b[2J\x1b[7m full screen %d \x1b[0m\x1b[10;10H%d" % (i, rnd.randint(0, 1 << 30)))
            elif k == 5:
                vt.feed("\x1b[?1049l")
            else:
                vt.feed("\x1b[3%dmline %d %s\x1b[0m\r\n" % (i % 8, i, "x" * rnd.randint(0, 60)))
            tap.changed(t)
            if t >= tap.next_ok:
                tap.emit(t)
            if sink.items and t * 1e6 - sink.items[0][1] > 1e6:
                sink.cut()
        return t

    def check(self, vt, r, sink, tap, t):
        tap.emit(t + 1)
        sink.cut()
        key, diffs = ringmod.restore_state(r.fd)
        m = cellcodec.Mirror()
        m.apply(key)
        for d in diffs:
            m.apply(d)
        self.assertEqual(mirror_rows(m), vt_rows(vt))
        self.assertEqual(tuple(m.cursor), tuple(vt.cursor()))
        self.assertLessEqual(r.used, r.cap)
        self.assertTrue(r.entries[0].flags & cmrec.F_KEY)

    def test_restore_state_equals_the_live_grid(self):
        vt, r, sink, tap = self.make(ringmod.DEFAULT_CAP)
        t = self.drive(vt, sink, tap, 400)
        self.check(vt, r, sink, tap, t)
        self.assertEqual(r.evicted, 0)

    def test_a_small_ring_wraps_and_still_restores(self):
        vt, r, sink, tap = self.make(ringmod.MIN_CAP)
        t = 0.0
        for rnd in range(6):
            t = self.drive(vt, sink, tap, 500, seed=rnd, t=t)
            self.check(vt, r, sink, tap, t)
        self.assertGreater(r.evicted, 10)
        self.assertLessEqual(r.touched, ringmod.HEADER_SIZE + r.cap)
        # the retained span is still a playable recording
        p = os.path.join(tempfile.mkdtemp(prefix="conmux-ring-"), "r.cmrec")
        self.addCleanup(shutil.rmtree, os.path.dirname(p), True)
        ringmod.write_cmrec(p, r.blocks(), {"mode": "diff", "cols": 80, "rows": 24})
        src = ReplaySource(p)
        self.addCleanup(src.close)
        src.seek(src.duration)
        self.assertEqual(src.text(), [s.rstrip(" ") for s in vt.text()])

    def test_minutes_start_at_a_key_block(self):
        vt, r, sink, tap = self.make(ringmod.DEFAULT_CAP)
        t = 0.0
        for i in range(400):
            t += 1.0
            vt.feed("tick %d\r\n" % i)
            tap.changed(t)
            tap.emit(t)
            sink.cut()
        all_ = r.blocks()
        last2 = r.blocks(minutes=2)
        self.assertLess(len(last2), len(all_))
        first = cmrec.BLOCK.unpack_from(last2[0], 0)
        self.assertTrue(first[6] & cmrec.F_KEY)
        self.assertLessEqual(first[3], (t - 120) * 1e6)

    def test_an_idle_ring_is_not_created(self):
        r = ringmod.Ring(ringmod.DEFAULT_CAP)
        self.addCleanup(r.close)
        self.assertEqual((r.fd, r.touched), (-1, 0))

    def test_the_fd_is_cloexec(self):
        vt, r, sink, tap = self.make(ringmod.MIN_CAP)
        sink.cut()
        import fcntl
        self.assertTrue(fcntl.fcntl(r.fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC)
        self.assertFalse(os.get_inheritable(r.fd))


@unittest.skipUnless(LINUX and HAS_MEMFD, "Linux only")
class RingServerTests(RecBase):
    server_env = {"CONMUX_FLIGHT_RECORDER": "64"}

    def test_cap_respected_under_a_flood_and_save_replay_plays(self):
        c = self.c
        c.resize(200, 61)               # big screens of random text: the ring fills fast
        pane = self.new([sys.executable, "-c", FLOOD])
        cap = 64 << 10
        deadline = time.monotonic() + 30
        while True:
            st = self.stats()["recorder"]["rings"][str(pane)]
            self.assertLessEqual(st["used"], cap)
            self.assertLessEqual(st["touched"], cap + 4096)
            if st["used"] > cap // 2 and st["blocks"] > 4:
                break
            self.assertLess(time.monotonic(), deadline, st)
            c.drain(0.2, limit=0.5)
        res = c.ok("save-replay", {"pane": pane})
        self.assertTrue(res["path"].startswith(self.env.statedir()))
        src = ReplaySource(res["path"])
        self.addCleanup(src.close)
        self.assertEqual(src.header["source"], "ring")
        src.seek(src.duration)
        self.assertTrue(any(len(line) == 78 for line in src.text()))
        self.assertGreater(src.reader.count, 1)

    def test_rewind_shows_a_screen_scrollback_does_not_hold(self):
        c = self.c
        pane = self.new(["sh"])
        c.type(pane, "printf '\\033[?1049h\\033[HFULL%sSCREEN' -; read x; printf '\\033[?1049l'\r")
        c.wait_text(pane, "FULL-SCREEN")
        c.drain(0.3)                    # on screen longer than a record interval
        c.type(pane, "\r")
        c.wait(lambda: "FULL-SCREEN" not in c.screen(pane), what="left the alt screen")
        c.type(pane, "echo back$((1+1))\r")
        c.wait_text(pane, "back2")
        c.ok("record-mark", {"pane": pane, "text": "here"})
        res = c.ok("rewind-open", {"pane": pane})
        path = res["path"]
        self.assertEqual(os.path.dirname(path), os.path.join(self.env.statedir(), "rewind"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        src = ReplaySource(path)
        self.addCleanup(src.close)
        src.seek(src.duration)
        self.assertTrue(any("back2" in line for line in src.text()))
        hit = src.search("full-screen", after=0)
        self.assertIsNotNone(hit)
        self.assertTrue(any("FULL-SCREEN" in line for line in src.text()))
        self.assertEqual([m[3] for m in src.marks() if m[1] == "U"], ["here"])
        src.close()
        c.ok("rewind-close", {"path": path})
        self.assertFalse(os.path.exists(path))
        ok, res = c.command("rewind-close", {"path": "/etc/passwd"})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))

    def test_panes_never_inherit_a_ring(self):
        c = self.c
        p1 = self.new(["sh", "-c", "echo one; exec cat"])
        c.wait_text(p1, "one")
        self.quiet()
        self.assertGreater(self.stats()["recorder"]["rings"][str(p1)]["touched"], 0)
        p2 = c.ok("split", spawn(self.env, command=["sh", "-c", "echo two; exec cat"]))["pane"]
        c.wait_text(p2, "two")
        pids = dict((p["id"], p["pid"]) for p in c.ok("list-panes")["panes"])
        for pid in pids.values():
            fds = os.listdir("/proc/%d/fd" % pid)
            links = []
            for fd in fds:
                try:
                    links.append(os.readlink("/proc/%d/fd/%s" % (pid, fd)))
                except OSError:
                    pass
            self.assertFalse([x for x in links if "memfd" in x or ".cmrec" in x], links)

    def test_flight_recorder_switches(self):
        c = self.c
        pane = self.new(["sh"])
        self.assertIn(str(pane), self.stats()["recorder"]["rings"])
        c.ok("flight-recorder", {"pane": pane, "on": False})
        self.assertNotIn(str(pane), self.stats()["recorder"]["rings"])
        ok, res = c.command("save-replay", {"pane": pane})
        self.assertEqual((ok, res["error"]), (False, "failed"))
        c.ok("flight-recorder", {"pane": pane, "on": True, "size": 1 << 20})
        self.assertEqual(self.stats()["recorder"]["rings"][str(pane)]["cap"], 1 << 20)
        c.ok("set-option", {"name": "flight-recorder", "value": False})
        self.assertEqual(self.stats()["recorder"]["rings"], {})
        c.ok("set-option", {"name": "flight-recorder", "value": True})
        self.assertIn(str(pane), self.stats()["recorder"]["rings"])


@unittest.skipUnless(LINUX, "Linux only")
class ImportTests(unittest.TestCase):
    def test_player_and_format_modules_load_no_ui(self):
        import subprocess
        code = ("import sys\n"
                "from conmux import core, player, cast, cmrec, ring, recorder\n"
                "bad = [m for m in ('app', 'widgets', 'menus', 'forms', 'themes', 'i18n', "
                "'transport', 'keyboard', 'widgets_term') if 'console_ui.' + m in sys.modules]\n"
                "print(bad)\n")
        out = subprocess.run([sys.executable, "-c", code], env=support.child_env(),
                             capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)


if __name__ == "__main__":
    unittest.main()

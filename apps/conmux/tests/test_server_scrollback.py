"""X2.5: spill to the state dir, pages and searches over the whole history."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from console_ui import cellcodec
    from conmux import model, proto, scrollback, spill


def page_text(frame):
    m = cellcodec.Mirror()
    m.apply(frame)
    return m, ["".join(r[0]).rstrip() for r in m.rows]


@unittest.skipUnless(LINUX, "Linux only")
class TestSpillAndPages(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def pane(self, cols=80, rows=24, history_bytes=64 << 10):
        store = spill.SpillStore(self.dir, "t", 1)
        self.addCleanup(store.close)
        p = model.Pane(1, cols, rows, ["x"], on_spill=store.add,
                       history={"history_limit": 1 << 40, "history_bytes": history_bytes,
                                "warm_rows": 500})
        p.spill = store
        return p

    def feed_lines(self, p, n, start=0):
        out = []
        for i in range(start, start + n):
            if i % 7 == 0:
                out.append("\x1b[31mred %d\x1b[0m\r\n" % i)
            else:
                out.append("line %d\r\n" % i)
        data = "".join(out).encode()
        for k in range(0, len(data), 65536):
            p.vt.feed(data[k:k + 65536])

    @staticmethod
    def expect(i):
        return "red %d" % i if i % 7 == 0 else "line %d" % i

    def test_spill_files_and_index(self):
        p = self.pane()
        self.feed_lines(p, 60000)
        st = p.spill.stats()
        self.assertGreater(st["lines"], 10000)
        self.assertEqual(p.spill.oldest(), 0)
        self.assertEqual(p.spill.end(), p.vt.history_first)   # no gap, no overlap
        names = os.listdir(self.dir)
        self.assertTrue(names and all(n.startswith("t-%d-p1-" % os.getpid()) for n in names))
        for n in names:
            self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(self.dir, n)).st_mode), 0o600)
        first, rows, styles, links = next(p.spill.decoded(0, 1))
        self.assertEqual(first, 0)
        self.assertEqual(rows[1][0], "line 1")
        p.spill.close()
        self.assertEqual(os.listdir(self.dir), [])

    def test_segments_are_bounded(self):
        old = (spill.SEG_LINES, spill.MAX_SEGMENTS)
        spill.SEG_LINES, spill.MAX_SEGMENTS = 5000, 3
        self.addCleanup(lambda: setattr(spill, "SEG_LINES", old[0]) or setattr(spill, "MAX_SEGMENTS", old[1]))
        p = self.pane()
        self.feed_lines(p, 80000)
        st = p.spill.stats()
        self.assertLessEqual(st["segments"], 3)
        self.assertEqual(len(os.listdir(self.dir)), st["segments"])
        self.assertGreater(st["dropped_lines"], 0)
        self.assertEqual(scrollback.oldest(p), p.spill.oldest())

    def test_pages_across_disk_memory_and_screen(self):
        p = self.pane()
        self.feed_lines(p, 30000)
        vt = p.vt
        hf = vt.history_first
        self.assertGreater(hf, 1000)
        for first, count in ((0, 20), (hf - 10, 20), (vt.top - 5, 10), (vt.top + 10, 100), (12345, 4096)):
            old, frame = scrollback.page(p, first, count)
            self.assertEqual(old, 0)
            m, text = page_text(frame)
            self.assertEqual(m.top, first)
            last = min(first + count, vt.top + vt.rows)
            want = [self.expect(i) if i < 30000 else "" for i in range(first, last)]
            self.assertEqual(text, want, (first, count))
            for y, line in enumerate(range(first, last)):
                if line < 30000 and line % 7 == 0:
                    sid = m.rows[y][1][0]
                    self.assertEqual(m.styles[sid][0], cellcodec.color_index(1))
        with self.assertRaises(scrollback.OutOfRange):
            scrollback.page(p, vt.top + vt.rows, 10)

    def test_search(self):
        p = self.pane()
        self.feed_lines(p, 20000)
        rx = scrollback.compile_pattern("red 7", 0)
        r = scrollback.search([p], rx, 0, 0, 5)
        self.assertEqual([h[1] for h in r["hits"]], [7, 70, 77, 700, 707])
        self.assertEqual(r["hits"][0], [1, 7, 0, 5])
        self.assertEqual(r["next"], 708)
        r = scrollback.search([p], scrollback.compile_pattern(r"^RED (\d+)7$", proto.SB_REGEX | proto.SB_ICASE),
                              19999, proto.SB_BACKWARD, 3)
        self.assertEqual([h[1] for h in r["hits"]], [19957, 19887, 19817])
        self.assertEqual(r["next"], 19816)
        r = scrollback.search([p], scrollback.compile_pattern("no such text", 0), 0, 0, 10)
        self.assertEqual(r, {"hits": [], "next": None})
        with self.assertRaises(scrollback.BadPattern):
            scrollback.compile_pattern("(", proto.SB_REGEX)
        # wide glyphs: cells, not characters
        q = self.pane()
        q.vt.feed("漢字 wide\r\n".encode())
        r = scrollback.search([q], scrollback.compile_pattern("wide", 0), 0, 0, 10)
        self.assertEqual(r["hits"], [[1, 0, 5, 4]])

    def test_search_speed(self):
        p = self.pane(history_bytes=256 << 10)
        self.feed_lines(p, 100000)
        rx = scrollback.compile_pattern(r"line 9999\d$", proto.SB_REGEX)
        t0 = time.perf_counter()
        r = scrollback.search([p], rx, 0, 0, 1000)
        dt = time.perf_counter() - t0
        sys.stderr.write("\n[search of 100 000 lines (%d on disk): %.1f ms, %d hits] "
                         % (p.spill.stats()["lines"], dt * 1e3, len(r["hits"])))
        self.assertEqual(len(r["hits"]), 9)                 # 99990-99999 but 99995 (a red line)
        self.assertLess(dt, 2.0)


@unittest.skipUnless(LINUX, "Linux only")
class TestService(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "s")
        self.addCleanup(self.srv.stop)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=(80, 25))

    def test_history_spills_and_is_served(self):
        c = self.c
        n = 1500000
        p = c.ok("new", spawn(self.env, command=["sh", "-c", "seq 1 %d; exec cat" % n]))["pane"]
        c.wait(lambda: str(n) in c.ok("capture-pane", {"pane": p})["lines"], timeout=60, what="seq")
        st = c.ok("stats")["panes"][0]
        self.assertGreater(st["spill"]["lines"], 100000)
        sd = self.env.statedir()
        files = [f for f in os.listdir(sd) if f.endswith(".spill")]
        self.assertTrue(files)
        self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(sd, files[0])).st_mode), 0o600)
        fs = subprocess.run(["stat", "-f", "-c", "%T", sd], capture_output=True, text=True).stdout.strip()
        sys.stderr.write("\n[spill: %d lines in %d bytes on %s; history in memory %s] "
                         % (st["spill"]["lines"], st["spill"]["bytes"], fs, st["history"]["cold_bytes"]))
        self.assertNotEqual(fs, "tmpfs")
        (old, m), err = c.page(p, 0, 10)
        self.assertIsNone(err)
        self.assertEqual(old, 0)
        self.assertEqual(["".join(r[0]).rstrip() for r in m.rows], [str(i) for i in range(1, 11)])
        (old, m), err = c.page(p, n - 3, 3)
        self.assertEqual(["".join(r[0]).rstrip() for r in m.rows], [str(n - 2), str(n - 1), str(n)])
        none, err = c.page(p, 10 ** 9, 5)
        self.assertEqual(err[1]["error"], "out-of-range")
        ok, res = c.search(p, "^17$", flags=proto.SB_REGEX)
        self.assertTrue(ok)
        self.assertEqual(res["hits"][0], [p, 16, 0, 2])
        ok, res = c.search(p, "1234567", start=n, flags=proto.SB_BACKWARD, max_hits=1)
        self.assertEqual(res["hits"], [[p, 1234566, 0, 7]])
        ok, res = c.search(p, "(", flags=proto.SB_REGEX)
        self.assertEqual((ok, res["error"]), (False, "bad-args"))
        # the files go with the pane
        c.ok("new-window", spawn(self.env, command=["cat"]))
        c.ok("kill-pane", {"pane": p})
        self.assertEqual([f for f in os.listdir(sd) if f.endswith(".spill")], [])

    def test_marks(self):
        c = self.c
        p = c.ok("new", spawn(self.env, command=["sh", "-c", r"printf '\033]133;A\007$ \033]133;D;3\007x\n'; exec cat"]))["pane"]
        c.wait(lambda: "$ x" in c.ok("capture-pane", {"pane": p})["lines"])
        c._req += 1
        req = c._req
        c.send(proto.SCROLLBACK_REQ, proto.encode_marks_req(req, p, 0, 100))
        c.wait(lambda: req in c.replies)
        ok, res = c.replies.pop(req)
        self.assertTrue(ok)
        self.assertEqual(res["marks"], [[0, "A", None], [0, "D", 3]])


if __name__ == "__main__":
    unittest.main()

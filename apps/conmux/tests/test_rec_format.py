"""X6.1-X6.3 offline: the .cmrec format, the record encoder, seeking,
asciicast export / import, plain text. No server; portable."""
import json
import os
import random
import shutil
import sys
import tempfile
import time
import unittest

from tests import support  # noqa: F401  (sys.path)

from console_ui import cellcodec
from console_ui.vt import Vt

from conmux import cast, cmrec, recorder
from conmux.player import ReplaySource


def _now(sink_list):
    return sink_list


class Rec(object):
    """Drive a Vt + Tap + FileSink with fabricated times, the way the server
    does (an emit when the tap is due, before the next feed)."""

    def __init__(self, path, mode="diff", cols=80, rows=24, input=False):
        self.vt = Vt(cols, rows)
        self.nbytes = 0
        self.tap = recorder.Tap(self.vt, bytes_in=lambda: self.nbytes)
        self.sink = recorder.FileSink(path, {"mode": mode, "cols": cols, "rows": rows, "start": 1000.0},
                                      mode, 0.0, cast._immediate, input=input)
        self.tap.attach(self.sink, 0.0)
        self.states = [(0, self.vt.text())]     # (t_us, screen) after each record
        self.t = 0.0

    def _due(self, t):
        tap = self.tap
        if tap.dirty and tap.next_ok <= t:
            when = max(tap.next_ok, self.t)
            n = self.sink.records
            tap.emit(when)
            if self.sink.records != n and self.sink.mode == "diff":
                self.states.append((int(when * 1e6), self.vt.text()))

    def feed(self, t, data):
        self._due(t)
        items = self.sink.items
        if items and t * 1e6 - items[0][1] >= recorder.FLUSH_SECS * 1e6:
            self.sink.cut()             # the server's flush timer
        self.t = t
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.vt.feed(data)
        self.nbytes += len(data)
        self.tap.out(data, t)
        self.tap.changed(t)
        if self.sink.mode == "stream":
            self.states.append((int(t * 1e6), self.vt.text()))
        self._due(t)

    def resize(self, t, cols, rows):
        self._due(t)
        self.t = t
        self.vt.resize(cols, rows)
        self.tap.changed(t)
        self._due(t)

    def close(self, t=None):
        t = self.t if t is None else t
        if self.tap.dirty:
            self.tap.emit(max(t, self.tap.next_ok))
            if self.sink.mode == "diff":
                self.states.append((int(max(t, self.tap.next_ok) * 1e6), self.vt.text()))
        self.sink.cut()
        self.sink.finish()


def shell_script(n=200, seed=1):
    """A chatty shell-like session: prompts, coloured output, wide glyphs,
    a full-screen program that redraws and leaves."""
    rnd = random.Random(seed)
    out = []
    t = 0.0
    for i in range(n):
        t += rnd.choice((0.01, 0.05, 0.2, 0.7, 3.0))
        k = i % 10
        if k == 0:
            out.append((t, "\x1b]133;A\x07$ \x1b]133;B\x07"))
        elif k == 1:
            out.append((t, "ls --color\r\n\x1b]133;C\x07"))
        elif k == 2:
            out.append((t, "".join("\x1b[%dm file%02d\x1b[0m  " % (31 + j % 7, j) for j in range(8)) + "\r\n"))
        elif k == 3:
            out.append((t, "日本語 été café \x1b[38;2;10;200;30mtrue\x1b[0m\r\n"))
        elif k == 4:
            out.append((t, "\x1b]133;D;0\x07\x1b]2;title %d\x07" % i))
        elif k == 5:
            out.append((t, "\x1b[?1049h\x1b[H\x1b[2J"))
            for j in range(5):
                t += 0.016
                out.append((t, "\x1b[H\x1b[1;7m frame %d \x1b[0m\x1b[5;10Hcounter %d" % (j, i * 10 + j)))
        elif k == 6:
            out.append((t, "\x1b[?1049l"))
        else:
            out.append((t, "line %d of output with some words like error and warning\r\n" % i))
    return out


def mirror_rows(m):
    return [("".join(r[0][:m.cols]), [m.styles[s] for s in r[1][:m.cols]]) for r in m.rows]


def vt_rows(vt):
    return [("".join(r[0][:vt.cols]), [vt.styles[s] for s in r[1][:vt.cols]]) for _y, r in vt.rows_since(-1)]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="conmux-rec-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)


class FormatTests(Tmp):
    def test_records_round_trip_through_a_block(self):
        items = [(cmrec.KEYFRAME, 5, b"k" * 10), (cmrec.OUT, 7, b"hello"),
                 (cmrec.MARK, 7, cmrec.mark_payload("A", 3, "")), (cmrec.OUT, 1000000, b"")]
        raw, t0, t1, flags = cmrec.pack_records(items)
        self.assertEqual((t0, t1), (5, 1000000))
        self.assertEqual(flags, cmrec.F_KEY | cmrec.F_MARK)
        blk = cmrec.make_block(raw, t0, t1, len(items), flags)
        raw2, t02, _h = cmrec.unpack_block(blk, 0)
        got = [(a, b, bytes(c)) for a, b, c in cmrec.iter_records(raw2, t02)]
        self.assertEqual(got, items)

    def test_a_damaged_record_stops_the_block(self):
        raw = cmrec.pack_records([(cmrec.OUT, 0, b"abc"), (cmrec.OUT, 1, b"def")])[0]
        bad = bytearray(raw)
        bad[-6] ^= 0xFF                 # inside the second record
        recs = []
        with self.assertRaises(cmrec.FormatError):
            for r in cmrec.iter_records(bytes(bad), 0):
                recs.append(r)
        self.assertEqual(len(recs), 1)

    def test_files_are_0600_and_never_overwritten(self):
        p = self.path("a.cmrec")
        w = cmrec.FileWriter(p, {"mode": "diff"})
        w.finish()
        if sys.platform.startswith("linux"):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            cmrec.FileWriter(p, {"mode": "diff"})

    @unittest.skipUnless(sys.platform.startswith("linux"), "symlinks: Linux")
    def test_a_symlink_is_not_followed(self):
        target = self.path("target")
        link = self.path("link.cmrec")
        os.symlink(target, link)
        with self.assertRaises(OSError):
            cmrec.FileWriter(link, {"mode": "diff"})
        self.assertFalse(os.path.exists(target))

    def test_bloom(self):
        g = cmrec.trigrams("Hello World of errors")
        d = cmrec.bloom(g)
        self.assertTrue(cmrec.bloom_has(d, cmrec.trigrams("world")))
        self.assertTrue(cmrec.bloom_has(d, cmrec.trigrams("ERROR")))
        misses = sum(1 for w in ("zebra", "quux", "xylophone", "kumquat", "jjjj")
                     if cmrec.bloom_has(d, cmrec.trigrams(w)))
        self.assertLessEqual(misses, 1)
        self.assertTrue(cmrec.bloom_has(b"", {"abc"}))

    def test_index_rebuilt_by_scan_when_the_footer_is_missing(self):
        p = self.path("x.cmrec")
        r = Rec(p)
        for t, d in shell_script(80):
            r.feed(t, d)
        r.close()
        with cmrec.Reader(p) as full:
            self.assertTrue(full.indexed)
            n, marks, keys = full.count, full.marks, list(full.keys)
            cut = full.index_offset
        with open(p, "r+b") as f:
            f.truncate(cut)
        with cmrec.Reader(p) as scanned:
            self.assertFalse(scanned.indexed)
            self.assertFalse(scanned.damaged)
            self.assertEqual((scanned.count, scanned.marks, list(scanned.keys)), (n, marks, keys))
        # a block cut in the middle (a crash during a write): the scan
        # keeps everything before it
        with open(p, "r+b") as f:
            f.truncate(cut - 3)
        with cmrec.Reader(p) as cutr:
            self.assertEqual(cutr.count, n - 1)
            self.assertTrue(cutr.damaged)


class EncoderTests(Tmp):
    def test_no_change_writes_nothing(self):
        r = Rec(self.path("a.cmrec"))
        r.feed(0.0, "hello")
        r.tap.emit(1.0)
        n = r.sink.records
        r.tap.changed(2.0)          # a change that changed nothing
        self.assertFalse(r.tap.emit(2.0))
        r.vt.feed("x\b \b")         # a burst that leaves the grid as it was
        r.vt.feed("\x1b[1D\x1b[1C\x1b[1D")
        r.vt.feed("o")              # rewrites the same glyph; cursor back
        r.tap.changed(3.0)
        self.assertFalse(r.tap.emit(3.0))
        self.assertEqual(r.sink.records, n)
        self.assertEqual(r.sink.items[-1][0], cmrec.DIFF)

    def test_rate_is_capped(self):
        r = Rec(self.path("a.cmrec"))
        t = 0.0
        for i in range(600):        # 10 s of a 60 fps redraw
            t += 1 / 60.0
            r.feed(t, "\x1b[H frame %d " % i)
        r.close()
        with cmrec.Reader(r.sink.path) as rd:
            times = [rec[1] for i in range(rd.count) for rec in rd.records(i)
                     if rec[0] in (cmrec.DIFF, cmrec.KEYFRAME)]
        per_sec = {}
        for tt in times:
            per_sec[tt // 1000000] = per_sec.get(tt // 1000000, 0) + 1
        self.assertLessEqual(max(per_sec.values()), 31)
        self.assertGreaterEqual(max(per_sec.values()), 25)

    def test_flood_rate(self):
        r = Rec(self.path("a.cmrec"))
        t = 0.0
        line = ("y" * 79 + "\r\n") * 2000      # 160 KB every 10 ms: 16 MB/s
        for i in range(300):
            t += 0.01
            r.feed(t, line)
        r.close()
        with cmrec.Reader(r.sink.path) as rd:
            n = sum(1 for i in range(rd.count) for rec in rd.records(i) if rec[0] == cmrec.DIFF)
        self.assertLessEqual(n, 4 * 3 + 4)

    def test_keyframe_every_30_seconds_of_activity(self):
        r = Rec(self.path("a.cmrec"))
        for i in range(200):
            r.feed(i * 1.0, "tick %d\r\n" % i)
        r.close()
        with cmrec.Reader(r.sink.path) as rd:
            kt = [rd.t0s[i] / 1e6 for i in rd.keys]
        self.assertEqual(len(kt), 7)
        self.assertTrue(all(29.0 <= b - a <= 31.5 for a, b in zip(kt, kt[1:])), kt)


class ReplayTests(Tmp):
    def _check_final(self, r, src):
        src.seek(src.duration)
        self.assertEqual(src.text(), [s.rstrip(" ") for s in r.vt.text()])
        m = src.sync()
        self.assertEqual(mirror_rows(m), vt_rows(r.vt))
        self.assertEqual(tuple(m.cursor), tuple(r.vt.cursor()))

    def _check_seeks(self, r, src, n=60, seed=3):
        rnd = random.Random(seed)
        states = r.states
        times = [t for t, _s in states]
        import bisect
        for _ in range(n):
            t = rnd.uniform(0, src.duration)
            src.seek(t)
            us = src.start_us + int(round(t * 1e6))
            i = bisect.bisect_right(times, us) - 1
            want = [s.rstrip(" ") for s in states[i][1]]
            self.assertEqual(src.text(), want, "at %.6f s" % t)

    def test_diff_recording_replays_and_seeks(self):
        r = Rec(self.path("d.cmrec"), "diff")
        for t, d in shell_script(300):
            r.feed(t, d)
        r.close()
        src = ReplaySource(r.sink.path)
        self.addCleanup(src.close)
        self.assertEqual(src.mode, "diff")
        self._check_final(r, src)
        self._check_seeks(r, src)
        kinds = [m[1] for m in src.marks()]
        self.assertIn("A", kinds)
        self.assertIn("D", kinds)

    def test_stream_recording_replays_and_seeks(self):
        r = Rec(self.path("s.cmrec"), "stream")
        for t, d in shell_script(300):
            r.feed(t, d)
        r.close()
        src = ReplaySource(r.sink.path)
        self.addCleanup(src.close)
        self.assertEqual(src.mode, "stream")
        self._check_final(r, src)
        self._check_seeks(r, src)

    def test_resize_in_both_modes(self):
        for mode in ("diff", "stream"):
            with self.subTest(mode=mode):
                r = Rec(self.path("r-%s.cmrec" % mode), mode)
                r.feed(0.1, "before resize\r\n")
                r.resize(0.5, 100, 30)
                r.feed(0.9, "after \x1b[31mresize\x1b[0m\r\n")
                r.close(2.0)
                src = ReplaySource(r.sink.path)
                self.addCleanup(src.close)
                self._check_final(r, src)
                self.assertEqual((src.sync().cols, src.sync().height), (100, 30))

    def test_search_and_marks(self):
        r = Rec(self.path("q.cmrec"), "diff")
        t = 0.0
        for i in range(400):
            t += 0.5
            r.feed(t, "plain line %d\r\n" % i)
            if i == 250:
                r.feed(t + 0.1, "here is the NEEDLE in the haystack\r\n")
                r.tap.mark("U", r.vt.top + r.vt.cy, "bookmark", t + 0.1)
        r.close()
        src = ReplaySource(r.sink.path)
        self.addCleanup(src.close)
        src.seek(0)
        hit = src.search("needle in")
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(hit, 125.6 - src.start_us / 1e6, delta=0.2)
        self.assertTrue(any("NEEDLE" in line for line in src.text()))
        self.assertIsNone(src.search("needle in"))       # it does not appear again
        self.assertIsNone(src.search("not there at all", after=0))
        src.seek(0)
        t = src.jump_mark(1)
        self.assertAlmostEqual(t, 125.6 - src.start_us / 1e6, delta=0.05)
        with cmrec.Reader(r.sink.path) as rd:
            cands = rd.candidates(cmrec.trigrams("needle in"))
            self.assertLess(len(cands), rd.count / 3)

    def test_seek_in_a_one_hour_recording(self):
        """X6.2 done-when: seek to any point of a 1 h recording < 100 ms."""
        p = self.path("hour.cmrec")
        t0 = time.perf_counter()
        r = Rec(p, "diff", cols=120, rows=40)
        rnd = random.Random(7)
        t = 0.0
        i = 0
        dense = []                      # ends of the animations: worst seeks
        while t < 3600.0:
            t += rnd.choice((0.05, 0.2, 0.5, 1.0, 2.0))
            i += 1
            if i in (500, 2000, 4000):  # 20 s of a 30 fps full-screen animation
                for j in range(600):
                    t += 1 / 30.0
                    r.feed(t, "\x1b[H" + "".join("\x1b[%d;1H%s" % (y + 1, ("%d:%d " % (j, y)) * 15)
                                                  for y in range(0, 40, 2)))
                dense.append(t)
                continue
            if i % 97 == 0:             # a full-screen program, redrawing
                d = "\x1b[?1049h\x1b[H" + "".join(
                    "\x1b[%d;1H\x1b[3%dm%s" % (y + 1, y % 8, ("row %d " % (y + i)) * 12)
                    for y in range(40)) + "\x1b[0m"
            elif i % 97 == 1:
                d = "\x1b[?1049l"
            else:
                d = "%06d %s\r\n" % (i, "words " * rnd.randint(1, 18))
            r.feed(t, d)
        r.close()
        gen = time.perf_counter() - t0
        src = ReplaySource(p)
        self.addCleanup(src.close)
        self.assertGreater(src.duration, 3590)
        worst = 0.0
        total = 0.0
        times = [rnd.uniform(0, src.duration) for _ in range(40)]
        times += [d - src.start_us / 1e6 for d in dense]
        for target in times:
            a = time.perf_counter()
            src.seek(target)
            d = time.perf_counter() - a
            worst = max(worst, d)
            total += d
        sys.stderr.write("\n[1 h recording: %d bytes, %d blocks, %d keys, made in %.1f s; "
                         "seek mean %.1f ms, worst %.1f ms] " % (
                             os.path.getsize(p), src.reader.count, len(src.reader.keys), gen,
                             total / len(times) * 1e3, worst * 1e3))
        self.assertLess(worst, 0.1)
        self._check_final(r, src)


class CastTests(Tmp):
    def _final(self, path):
        src = ReplaySource(path)
        try:
            src.seek(src.duration)
            return src.text(), mirror_rows(src.sync())
        finally:
            src.close()

    def test_stream_to_cast_and_back(self):
        r = Rec(self.path("s.cmrec"), "stream", input=True)
        for t, d in shell_script(150):
            r.feed(t, d)
        r.sink.add(cmrec.INPUT, r.t, b"ls\r")
        r.close()
        want = self._final(r.sink.path)
        self.assertEqual(want[0], [s.rstrip(" ") for s in r.vt.text()])
        for v3 in (False, True):
            with self.subTest(v3=v3):
                out = self.path("s%d.cast" % v3)
                cast.export_cast(r.sink.path, out, v3=v3)
                with open(out, encoding="utf-8") as f:
                    head = json.loads(f.readline())
                    evs = [json.loads(line) for line in f]
                if v3:
                    self.assertEqual(head["version"], 3)
                    self.assertEqual(head["term"]["cols"], 80)
                    self.assertEqual(head["term"]["rows"], 24)
                    self.assertTrue(all(e[0] >= 0 for e in evs))       # intervals
                else:
                    self.assertEqual(head["version"], 2)
                    self.assertEqual((head["width"], head["height"]), (80, 24))
                    self.assertIn("timestamp", head)
                    ts = [e[0] for e in evs]
                    self.assertEqual(ts, sorted(ts))                  # absolute
                codes = set(e[1] for e in evs)
                self.assertTrue(codes <= set("oimrx"), codes)
                self.assertIn("o", codes)
                self.assertIn("i", codes)
                self.assertIn("m", codes)
                got = self._final(out)                 # the player imports .cast
                self.assertEqual(got, want)

    def test_diff_to_cast_renders_the_same_screen(self):
        r = Rec(self.path("d.cmrec"), "diff")
        for t, d in shell_script(150):
            r.feed(t, d)
        r.close()
        out = self.path("d.cast")
        cast.export_cast(r.sink.path, out)
        self.assertEqual(self._final(out), self._final(r.sink.path))

    def test_cast_import_seeks(self):
        out = self.path("in.cast")
        with open(out, "w", encoding="utf-8") as f:
            f.write(json.dumps({"version": 2, "width": 40, "height": 10, "timestamp": 1}) + "\n")
            for i in range(300):
                f.write(json.dumps([i * 0.5, "o", "line %d\r\n" % i]) + "\n")
            f.write(json.dumps([150.0, "r", "50x12"]) + "\n")
            f.write(json.dumps([150.5, "o", "resized"]) + "\n")
        src = ReplaySource(out)
        self.addCleanup(src.close)
        src.seek(100.0)
        self.assertIn("line 200", src.text()[-2])
        src.seek(src.duration)
        self.assertEqual((src.sync().cols, src.sync().height), (50, 12))
        self.assertIn("resized", src.text())
        self.assertGreaterEqual(len(src.reader.keys), 5)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the CLI runs on Linux")
    def test_cli_exports(self):
        from conmux import cli
        r = Rec(self.path("c.cmrec"), "stream")
        r.feed(0.5, "hello cli\r\n")
        r.close()
        out, txt = self.path("c.cast"), self.path("c.txt")
        self.assertEqual(cli.main(["replay", r.sink.path, "--export-cast", out, "--v3",
                                   "--export-text", txt]), 0)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(json.loads(f.readline())["version"], 3)
        with open(txt, encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello cli\n")
        out2 = self.path("c2.cast")         # a .cast in, a .cast out
        self.assertEqual(cli.main(["replay", out, "--export-cast", out2]), 0)
        self.assertEqual(self._final(out2), self._final(r.sink.path))

    def test_plain_text(self):
        for mode in ("diff", "stream"):
            with self.subTest(mode=mode):
                r = Rec(self.path("t-%s.cmrec" % mode), mode)
                t = 0.0
                for i in range(100):
                    t += 0.3
                    r.feed(t, "text line %d\r\n" % i)
                r.close()
                out = self.path("t-%s.txt" % mode)
                cast.export_text(r.sink.path, out)
                with open(out, encoding="utf-8") as f:
                    lines = f.read().splitlines()
                self.assertEqual(lines, ["text line %d" % i for i in range(100)])


if __name__ == "__main__":
    unittest.main()

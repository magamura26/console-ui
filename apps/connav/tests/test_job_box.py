"""Tests of the progress box of a job: its three blocks, and the figures in it.

Where a test looks at the rows, a real job is held before its first chunk and
the box is given a report of the engine as it would be some time later
(``BoxCase.report``); the clock is the test's."""
import contextlib
import os
import unittest
from unittest import mock

from connav_support import core
from test_fileops import FileCase
from test_sftp_screens import BOX, SiteCase

from apps.connav import text
from apps.connav.core.jobs import Job
from apps.connav.ui import sizes
from apps.connav.ui.fit import cut_path
from apps.connav.ui.job_box import Meter, clock_text
from console_ui.screen import display_width

MIB = 1 << 20


def job(kind="copy", state="running", files=(0, None), size=(0, None), current="", **more):
    return Job(1, kind, state, files[0], files[1], size[0], size[1], current, 0.0,
               0, 0, None, None, 0, 0)._replace(**more)


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class BoxCase:
    """For a screen test: a job that is held, and what its box shows."""

    @contextlib.contextmanager
    def held(self, s, *keys):
        """The job that ``keys`` start, with its box, on a clock that stands."""
        self.clock = s.app.board.clock = Clock()
        self.slow(s)
        s.busy = True
        s.play(*keys)
        s.until(lambda: s.app.board.box is not None)
        board = s.app.board
        entry = board.front
        self.said_last = entry.job._replace(file_done=None, file_total=None, target="",
                                            counting=False)
        with mock.patch.object(board.jobs, "get", lambda _id: self.said_last):
            yield entry
        board.jobs.cancel(entry.id)
        s.until(lambda: not board.running())

    def report(self, s, entry, after=0.0, **figures):
        """The engine says this ``after`` seconds; the rows of the box."""
        self.clock.now += after
        self.said_last = self.said_last._replace(**dict({"state": "running"}, **figures))
        s.app.board._read(entry)
        s.play()
        return self.rows(s)

    def rows(self, s):
        """The rows of the box on the last frame, without its frame's sides."""
        x, y, w, h = s.app.board.box._rect(s.app.screen)
        return [s.frames[-1].row(at)[x + 1:x + w - 1].strip() for at in range(y, y + h)]


class Shown(BoxCase, FileCase):
    def three(self, s):
        """The held copy of three files, 30, 20 and 10 bytes in the engine's
        order of the panel."""
        return self.held(s, *[step for name in ("one.txt", "two.txt", "three.py")
                              for step in (s.to(name), "INSERT")] + ["F5", "ENTER"])

    def test_a_copy_of_several_files(self):
        s = self.screen()
        with mock.patch.object(sizes, "mode", "exact_bytes"), self.three(s) as entry:
            names = [core.loc_name(at) for at in entry.sources]
            self.assertEqual(sorted(names), ["one.txt", "three.py", "two.txt"])
            size = {"one.txt": 30, "two.txt": 10, "three.py": 20}
            first, second = names[0], names[1]
            total = dict(files_total=3, bytes_total=60)
            self.report(s, entry, files_done=0, bytes_done=0, current=self.loc("a", first), **total)
            self.report(s, entry, 1, files_done=1, bytes_done=size[first],
                        current=self.loc("a", second), **total)
            done = size[first] + size[second] // 2
            rows = self.report(s, entry, 1, bytes_done=done, file_done=size[second] // 2,
                               file_total=size[second], target=self.loc("b", second))
            self.assertIn(entry.title, rows[0])
            self.assertEqual(rows[1:5], [text.t("job.now.copy"), self.loc("a", second),
                                         text.t("job.box.to"), self.loc("b", second)])
            self.assertRegex(rows[5], "^\u2588+\u2591+ +50%$")
            self.assertRegex(rows[6], "^\u2500+ Total \u2500+$")
            self.assertRegex(rows[7], "^Files: +1 / 3$")
            self.assertRegex(rows[8], "^Bytes: +%d / 60$" % done)
            self.assertRegex(rows[9], "^\u2588+\u2591+ +%d%%$" % (done * 100 // 60))
            self.assertRegex(rows[10], "^\u2500+$")
            self.assertRegex(rows[11], "^Time: 00:00:02 +Remaining: 00:00:0\\d +%d B/s$" % (done // 2))
            self.assertIn("Cancel", rows[13])
            self.assertEqual(len(rows), 15)
            # the same figures in the list of the jobs
            self.assertIn("%d%%  %d B/s  00:00:0" % (done * 100 // 60, done // 2),
                          s.app.board.rows()[0][0])
            self.assertNotIn("B/s", s.app.board.rows(40)[0][0])

    def test_a_job_that_still_counts(self):
        s = self.screen()
        with self.three(s) as entry:
            shape = len(self.rows(s))
            rows = self.report(s, entry, 3, files_total=1234, bytes_total=5 * MIB, current="",
                               counting=True)
            self.assertEqual(rows[2:5], [self.loc("a"), text.t("job.box.to"), self.loc("b")])
            self.assertRegex(rows[5], "^\u2591+$")
            self.assertRegex(rows[7], "^Files: +0 / 1,234\u2026$")
            self.assertRegex(rows[8], "^Bytes: +0 B / 5.00 MiB\u2026$")
            self.assertRegex(rows[9], "^\u2591+ %s$" % text.t("job.box.counting"))
            self.assertIn("Remaining: --:--:--", rows[11])
            self.assertEqual(len(rows), shape)

    def test_one_file(self):
        s = self.screen()
        with self.held(s, s.to("one.txt"), "F5", "ENTER") as entry:
            rows = self.report(s, entry, 2, files_done=0, files_total=1, bytes_done=6,
                               bytes_total=30, current=self.loc("a", "one.txt"),
                               file_done=6, file_total=30, target=self.loc("b", "one.txt"))
            self.assertEqual(len(rows), 15)
            self.assertRegex(rows[5], " 20%$")
            self.assertRegex(rows[7], "^Files: +0 / 1$")
            self.assertEqual(rows[9], rows[5])

    def test_a_delete(self):
        s = self.screen()
        with self.held(s, s.to("one.txt"), "INSERT", s.to("two.txt"), "INSERT", "SHIFT_DELETE",
                       "LEFT", "ENTER") as entry:
            self.report(s, entry, files_done=0, files_total=2, bytes_done=0, bytes_total=40)
            rows = self.report(s, entry, 2, files_done=1, bytes_done=30,
                               current=self.loc("a", "two.txt"))
            self.assertEqual(rows[1:3], [text.t("job.now.delete"), self.loc("a", "two.txt")])
            self.assertRegex(rows[3], "^\u2500+ Total \u2500+$")
            self.assertRegex(rows[4], "^Files: +1 / 2$")
            self.assertRegex(rows[5], "^\u2588+\u2591+ +50%$")
            self.assertRegex(rows[7], "^Time: 00:00:02 +Remaining: 00:00:02$")
            self.assertEqual(len(rows), 11)

    def test_a_real_job_fills_both_bars(self):
        """No report is made up: the job is paused inside its first file."""
        s = self.screen()
        for name in ("one.txt", "two.txt"):
            self.big("a", name)
        s.left.refresh()
        s.play()
        ids = self.slow(s)
        s.play(s.to("one.txt"), "INSERT", s.to("two.txt"), "INSERT", "F5", "ENTER")
        s.until(lambda: s.app.board.box is not None)
        self.paused(s, ids[0])
        meter = s.app.board.front.meter
        s.until(lambda: meter.job.bytes_done)       # the app has heard of it
        self.assertGreater(meter.file, 0)
        self.assertEqual(meter.totals()[1::2], (2, 64 * MIB))
        self.assertAlmostEqual(meter.fraction, meter.file / 2)
        self.assertEqual(self.rows(s)[1], text.t("job.state.paused"))
        self.assertIn("0 B/s", self.rows(s)[11])

    def test_a_file_in_a_real_copy_of_a_folder(self):
        """The job is paused inside the first of two files of a folder."""
        s = self.screen()
        for name in ("big one", "big two"):
            self.big("a", "sub", name)
        ids = self.slow(s)
        s.play(s.to("sub"), "F5", "ENTER")
        s.until(lambda: s.app.board.box is not None)
        self.paused(s, ids[0])
        meter = s.app.board.front.meter
        s.until(lambda: meter.job.bytes_done)
        rows = self.rows(s)
        name = core.loc_name(meter.job.current)
        self.assertIn(name, ("big one", "big two"))
        self.assertEqual(rows[2:5], [self.loc("a", "sub", name), text.t("job.box.to"),
                                     self.loc("b", "sub", name)])
        self.assertEqual((meter.job.file_done, meter.job.file_total),
                         (meter.job.bytes_done, 32 * MIB))
        self.assertGreater(meter.file, 0)
        self.assertRegex(rows[5], "\\d+%$")
        self.assertGreater(meter.file, meter.fraction)


class Shown160(Shown):
    SIZE = (160, 50)


class FromASite(BoxCase, SiteCase):
    """A download and an upload, over the stand-in of SFTP."""

    slow = FileCase.slow

    def setUp(self):
        super().setUp()
        self.sites(BOX)

    def test_a_download(self):
        s = self.connected(self.screen())
        with self.held(s, s.to("a.txt"), "F5", "ENTER") as entry:
            size = os.path.getsize(self.path("served", "a.txt"))
            rows = self.report(s, entry, 2, files_done=0, files_total=1, bytes_done=size // 2,
                               bytes_total=size, current="sftp:box/a.txt", file_done=size // 2,
                               file_total=size, target=self.loc("b", "a.txt"))
            self.assertEqual(rows[1:5], [text.t("job.now.copy"), "sftp:box/a.txt",
                                         text.t("job.box.to"), self.loc("b", "a.txt")])
            self.assertRegex(rows[5], "\u2588 *\u2591+ +%d%%$" % (size // 2 * 100 // size))
            self.assertEqual(len(rows), 15)


class Figures(unittest.TestCase):
    """``Meter`` alone. The locations are texts; nothing is looked up."""

    def meter(self, kind="copy", names=("x",), **more):
        self.clock = Clock()
        self.sources = [core.loc_join(core.loc_local(os.path.abspath("/a")), n) for n in names]
        self.to = core.loc_local(os.path.abspath("/b"))
        return Meter(core, self.clock, kind, self.sources,
                     None if kind == "delete" else self.to, **more)

    def test_the_time_that_is_left_falls_and_does_not_jump(self):
        meter = self.meter()
        at, done, seen = self.sources[0], 0, []
        for n in range(240):            # 60 s, at 10 MiB/s, then twice as fast
            self.clock.now += 0.25
            done += (5 if n < 120 else 10) * MIB // 2
            meter.feed(job(files=(0, 1), size=(done, 2000 * MIB), current=at))
            seen.append(meter.left)
        self.assertEqual(seen[:4], [None] * 4)          # nothing is told in the first second
        self.assertEqual(seen[4], 199)
        self.assertEqual(seen[119], 170)
        falls = [a - b for a, b in zip(seen[4:], seen[5:])]
        self.assertGreaterEqual(min(falls), 0)
        self.assertLess(max(falls), 6)                  # 85 s less are not said at once
        self.assertAlmostEqual(seen[-1], (2000 * MIB - done) / (20 * MIB), delta=2)
        self.assertEqual(meter.speed, 20 * MIB)

    def test_a_job_that_stands_still(self):
        meter = self.meter()
        for n in range(20):
            self.clock.now += 0.25
            meter.feed(job(files=(0, 1), size=(n * MIB, 100 * MIB), current=self.sources[0]))
        self.assertGreater(meter.speed, 0)
        self.clock.now += 6             # and says nothing meanwhile
        self.assertEqual((meter.speed, meter.left), (0, None))
        self.assertEqual(meter.speed_text(), "0 B/s")
        meter.feed(job(state="paused", files=(0, 1), size=(20 * MIB, 100 * MIB),
                       current=self.sources[0]))
        self.assertEqual((meter.speed, meter.left), (0, None))
        self.assertEqual((clock_text(None), clock_text(21), clock_text(100 * 3600 + 61),
                          clock_text(10 ** 12)), ("--:--:--", "00:00:21", "100:01:01", ">99999 h"))

    def test_the_file_in_hand(self):
        meter = self.meter(names=("x", "d"))
        x, to = self.sources[0], core.loc_join(self.to, "x (2)")
        meter.feed(job(files=(0, 9), size=(40, 1000), current=x))
        # its new name is not settled yet: the folder everything goes to
        self.assertEqual((meter.file, meter.target()), (None, self.to))
        meter.feed(job(files=(0, 9), size=(40, 1000), current=x, file_done=40, file_total=100,
                       target=to))
        self.assertEqual((meter.file, meter.target()), (0.4, to))
        # no size; more than there was; an empty file
        for done, total, want in ((40, None, None), (120, 100, 1.0), (0, 0, 1.0), (0, 9, 0.0)):
            meter.feed(job(files=(0, 9), size=(40, 1000), current=x, file_done=done,
                           file_total=total))
            self.assertEqual(meter.file, want, (done, total))

    def test_the_archive_of_a_pack(self):
        meter = self.meter("pack")
        named = core.loc_join(self.to, "other.zip")
        meter.feed(job("pack"))
        self.assertEqual(meter.target(), self.to)
        meter.feed(job("pack", target=named))           # an answer gave it that name
        self.assertEqual(meter.target(), named)
        meter.feed(job("pack", files=(0, 1), size=(0, 9), current=self.sources[0]))
        self.assertEqual(meter.target(), "")

    def test_a_total_that_can_still_grow(self):
        meter = self.meter("move", ("x", "y", "z"))
        meter.feed(job("move", files=(1, 3), size=(10, 100), current=self.sources[1]))
        self.assertEqual((meter.counting, meter.totals(), meter.fraction),
                         (False, (1, 3, 10, 100), 0.1))
        # what is on a server is counted when the job comes to it
        meter.feed(job("move", files=(1, 3), size=(10, 30), current=self.sources[1],
                       counting=True))
        self.assertEqual((meter.counting, meter.totals()[:2], meter.fraction, meter.left),
                         (True, (1, 3), None, None))
        meter.feed(job("move", current=self.sources[0]))
        self.assertTrue(meter.counting)

    def test_the_sides_of_a_sync(self):
        self.meter()
        left, right = self.sources[0], self.to
        sync = Meter(core, self.clock, "sync", [right])
        sync.feed(job("sync", files=(0, 2), size=(0, 5), current=core.loc_join(left, "n"),
                      target=core.loc_join(right, "n")))
        self.assertEqual((sync.target(), sync.doing()),
                         (core.loc_join(right, "n"), text.t("job.now.copy")))
        sync.feed(job("sync", files=(1, 2), size=(5, 5), current=core.loc_join(right, "old")))
        self.assertEqual((sync.target(), sync.doing()), ("", text.t("job.now.delete")))

    def test_a_long_path_keeps_its_name(self):
        for sep in "/\\":
            said = sep.join(["C:", "folder" * 5, "deeper" * 5, "last", "the name.iso"])
            for width in range(1, len(said) + 2):
                cut = cut_path(said, width)
                self.assertLessEqual(display_width(cut), width)
                if width > len("the name.iso") + 1:
                    self.assertTrue(cut.endswith("the name.iso"), cut)
            self.assertEqual(cut_path(said, 40)[:3], "C:" + sep)
            self.assertEqual(cut_path(said, len(said)), said)
        self.assertEqual(cut_path("n" * 50, 10), "nnnnn\u2026nnnn")


if __name__ == "__main__":
    unittest.main()

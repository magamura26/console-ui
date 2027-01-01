"""Texts out of a file have any length and there can be any number of them: a
frame works on what it draws, and the loop thread does not wait for a list."""
import os
import threading
import time
from unittest import mock

from connav_support import core
from screen_support import unittest
from test_temp_screens import TempCase

from apps.connav import text
from apps.connav.core import places, state
from apps.connav.features import temp
from apps.connav.ui import fit, pick
from apps.connav.ui.pane import Tab

HUGE = 8 * 1000 * 1000


class Fitting(unittest.TestCase):
    def setUp(self):
        self.worked = []                # how many characters each measure got
        for module in (fit, pick):
            for name in ("display_width", "segments"):
                real = getattr(module, name, None)
                if real is not None:
                    patch = mock.patch.object(module, name, lambda said, real=real: (
                        self.worked.append(len(said)) or real(said)))
                    patch.start()
                    self.addCleanup(patch.stop)

    def test_no_text_is_measured_whole(self):
        for said in ("x" * HUGE, "\u65e5" * HUGE, "e" + "\u0301" * HUGE, "a\u0301" * (HUGE // 2)):
            for cut in (fit.cut_left, fit.cut_middle, fit.columns):
                with self.subTest(said=said[:2], cut=cut.__name__):
                    del self.worked[:]
                    got = cut(said, 40)
                    self.assertLessEqual(sum(self.worked), 2 * fit.DEEP * 41)
                    if cut is fit.columns:
                        self.assertEqual(got, 40)
                    else:
                        self.assertIn("\u2026", got)
                        self.assertLessEqual(fit.display_width(got), 40)
        said = "path/" * 6000
        del self.worked[:]
        self.assertEqual("".join(fit.wrapped(said, 60)), said)
        self.assertLessEqual(sum(self.worked), len(said) * 4)

    def test_what_is_long_is_cut_as_what_is_not(self):
        """The two ways to cut meet: the same ends of the text stay."""
        for sign in ("x", "\u65e5", "e\u0301"):
            for width in range(1, 30):
                first, last = "abcde" + sign * 20, sign * 20 + "vwxyz"
                short, long = first + last, first + sign * 1000 + last
                self.assertEqual(fit.cut_middle(long, width), fit.cut_middle(short, width))
                self.assertEqual(fit.cut_left(long, width), fit.cut_left(short, width))

    def test_what_is_kept_to_be_drawn(self):
        self.assertEqual(fit.bounded("x" * 4096), "x" * 4096)
        got = fit.bounded("a" + "x" * HUGE + "z")
        self.assertEqual((got[0], got[-1], len(got)), ("a", "z", 4097))


class Marks(TempCase):
    def test_a_name_with_many_marks(self):
        """In the panel, the row for the name and a dialog: two at the most stand
        on one character, whatever the name has."""
        name = "z" + "\u0301" * 40 + ".txt"
        self.file(os.path.join("a", name), 1)
        s = self.screen()
        s.play(s.to(name), s.shot, "F8", s.shot, "ESCAPE", "F6", s.shot, "ESCAPE", "CTRL_S", s.shot,
               "ESCAPE")
        for shot in s.shots:
            shown = shot.text()
            self.assertIn("z", shown)
            self.assertNotIn("\u0301" * 3, shown)
        self.assertIn("\\u0301", s.shots[0].text())
        # what comes behind a joiner is still on the same character
        self.assertEqual(text.shown("a\u0301\u200d\u0301\u0301"), "a\u0301\u200d\u0301\\u0301")
        self.assertEqual(s.cursor(), name)              # it is the same file all the same


class Lists(TempCase):
    def test_a_line_that_no_path_can_be(self):
        """It is counted and not kept, in the list and in the state files."""
        data = "\n".join(["one.txt", "x" * 1000000, "sub", "y" * (places.LONG_NAME + 1),
                          os.path.join(*["d" * 200] * 200)]).encode()
        self.file(os.path.join("a", "l.temp"), data=data)
        s = self.screen()
        s.play(lambda s: s.left.refresh(), s.to("l.temp"), "ENTER", "3")
        self.assertEqual(self.listed(s, 3), [self.loc("a", "one.txt"), self.loc("a", "sub")])
        self.assertIn(text.t("temp.refused", count=3), " ".join(self.said(s)))

    def test_state_files_that_have_one(self):
        long = self.loc("a") + os.sep + "x" * 100000
        state.save("temp", {"version": 1, "panels": {"1": [long, self.loc("a", "one.txt")]}})
        s = self.screen()
        self.assertEqual(self.listed(s), [self.loc("a", "one.txt")])
        tab = Tab(self.loc("a"), cursor="x" * 100000).state()
        self.assertIsNone(Tab.from_state(core, tab).cursor)
        self.assertIsNone(Tab.from_state(core, dict(tab, location=long)))
        self.assertEqual(Tab.from_state(core, dict(tab, cursor="one.txt")).cursor, "one.txt")

    def filled(self, s, data):
        """The threads that resolved a line of ``data``, one for each. The
        entries are not there, and the panel keeps them all the same."""
        threads, resolve = [], core.loc_resolve

        def counted(folder, said):
            threads.append(threading.current_thread())
            return resolve(folder, said)
        with mock.patch.object(core, "loc_resolve", counted):
            s.play(lambda s: s.app.temp._fill(s.left, data, self.loc("a"), 4))
            s.until(lambda: not s.app.working)
        return threads

    def test_many_lines(self):
        """On a worker, each line once, and no more than a panel holds."""
        s = self.screen()
        threads = self.filled(s, b"ab\n" * (temp.MOST // 3))
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.main_thread(), threads)
        self.assertEqual(self.listed(s, 4), [self.loc("a", "ab")])
        with mock.patch.object(temp, "ROWS", 500), mock.patch.object(temp, "PIECE", 90):
            threads = self.filled(s, b"".join(b"n%d\n" % n for n in range(1200)))
        self.assertEqual(len(threads), 500)
        self.assertEqual(len(self.listed(s, 4)), 501)
        self.assertIn(text.t("temp.refused", count=700), " ".join(self.said(s)))

    def test_the_rows_are_added_on_the_worker(self):
        s = self.screen()
        threads, real = [], s.app.temp.panels.add

        def add(*args, **kw):
            threads.append(threading.current_thread())
            return real(*args, **kw)
        s.app.temp.panels.add = add
        with mock.patch.object(temp, "PIECE", 2):
            self.filled(s, b"1\n2\n3\n4\n5\n")
        self.assertEqual(len(threads), 3)
        self.assertNotIn(threading.main_thread(), threads)
        self.assertEqual(len(self.listed(s, 4)), 5)
        self.assertIn(text.t("temp.added", count=5, number=4), " ".join(self.said(s)))

    def test_it_stops(self):
        """With the panel it was for, and at the end of ConNAV."""
        lines, asked = "\n".join(map(str, range(50))), []
        with mock.patch.object(temp, "PIECE", 10):
            self.assertIsNone(temp.lines_of(lines, lambda: asked.append(1) or len(asked) > 2))
        self.assertEqual(len(asked), 3)
        s = self.screen()
        for where, name, most in ((core, "loc_resolve", 10), (s.app.temp.panels, "add", 1)):
            with self.subTest(name):
                calls, real = [], getattr(where, name)

                def closing(*args, real=real, calls=calls):
                    s.app.board.closing = True
                    calls.append(args)
                    return real(*args)
                with mock.patch.object(where, name, closing), \
                        mock.patch.object(temp, "PIECE", 10):
                    s.play(lambda s: s.app.temp._fill(s.left, lines.encode(), self.loc("a"), 4))
                    s.until(lambda: not s.app.working)
                s.app.board.closing = False
                self.assertEqual(len(calls), most)
                self.assertEqual(s.left.location, self.loc("a"))

    def test_the_lines(self):
        long = "x" * (places.LONGEST + 2)
        self.assertEqual(temp.lines_of("a\r\n%s\n \n\nb\na\nc" % long), (["a", "b", "c"], 1))


class Names(TempCase):
    def test_long_names_in_a_list(self):
        """A key in a list of names out of a checksum file."""
        s = self.screen()
        rows = [("missing  ", "%02d" % n + "\u00e9" * 200000) for n in range(40)]
        seen, shown = [], text.shown

        def counted(value, *args, **kw):
            seen.append(len(str(value)))
            return shown(value, *args, **kw)
        with mock.patch.object(text, "shown", counted):
            s.play(lambda s: pick.pick(s.app, "x", rows), s.shot, "DOWN", "DOWN", s.shot, "ESCAPE")
        self.assertLess(max(seen), 5000)
        self.assertTrue(s.shots[0].find("missing"))

    def test_a_long_name_costs_no_time(self):
        """The whole way of a key, with the drawing of the library: what a
        whole measure would take is far from this bound."""
        s = self.screen()
        rows = [("missing  ", "\u00e9" * 1000000) for _n in range(20)]
        since = time.monotonic()
        s.play(lambda s: pick.pick(s.app, "x", rows), *["DOWN"] * 20 + ["ESCAPE"])
        self.assertLess(time.monotonic() - since, 15)


if __name__ == "__main__":
    unittest.main()

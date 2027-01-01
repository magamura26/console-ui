"""The viewer and the editor when a file, or the way to it, becomes another
one while a window shows it: what is read again, where a save goes, and that
nothing is opened by its path.

A link that leads away is one to a folder of the test that the engine of the
test says that about (``Counting``), so both systems run the same; and on
Windows links to pipes of this process, which count who opens them."""
import ast
import os
import shutil
import stat
import subprocess
import sys
import unittest
from unittest import mock

import connav_support as support
from connav_support import WINDOWS, Pipe, patient
from console_ui import editbuf
from console_ui.app import App
from screen_support import core
from test_fileops import typed
from test_view_edit import YES, ViewCase

from apps.connav import text
from apps.connav.core import engine, state
from apps.connav.core.jobs import Job, JobError, LogLine
from apps.connav.features import _save
from apps.connav.ui.desk import LeftOut

try:
    import pwd
except ImportError:
    pwd = None                          # Windows

#: What was opened while ``Opened`` listened; an audit hook stays for good.
_LISTENS = []
_HOOKED = []


def words(shot):
    """What a dialog says, without the frame around it and the ends of its lines."""
    return " ".join(shot.text().replace("\u2502", " ").replace("\u2593", " ").split())


def _heard(event, args):
    if _LISTENS and event == "open" and isinstance(args[0], (str, bytes)):
        _LISTENS[-1].append(os.path.normcase(os.path.abspath(os.fsdecode(args[0]))))


class Opened(list):
    """``with Opened() as o``: every path that Python code opened."""

    def __enter__(self):
        if not _HOOKED:
            _HOOKED.append(sys.addaudithook(_heard))
        _LISTENS.append(self)
        return self

    def __exit__(self, *exc):
        _LISTENS.remove(self)


class Case(ViewCase):
    def setUp(self):
        super().setUp()
        for name in (("a", "in"), ("far",)):
            os.makedirs(self.path(*name))
        self.data(b"near\n", "a", "in", "f.txt")
        self.data(b"far away\n", "far", "f.txt")

    def away(self, eng, *parts, target=("far",)):
        """Put a link in the place of the folder or file ``parts``; for the
        engine it leads to a server. Its text."""
        at, held = self.path(*parts), self.path(*target)
        folder = os.path.isdir(held)
        patient(os.rename, at, self.path("was-%d" % len(eng.away)))
        if not self.link(held, os.path.join(*parts), folder):
            self.skipTest("no symbolic links here")
        eng.away.add(self.loc(*parts))
        eng.texts[self.loc(*parts)] = held
        return held

    def screen_in(self, *keys):
        """A screen with the panel in a/in, and ``keys`` on its file."""
        s = self.screen()
        s.play(s.to("in"), "ENTER", s.to("f.txt"), *keys)
        return s

    def page(self, s):
        return self.window(s).document.view.source.read(0, 100)

    def asks(self, s, *keys):
        """Type ``keys``; a question about a link comes, and gets a No."""
        s.play(*keys, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("pane.ask.link", path="", where="")[:8]) or
                        s.shots[-1].find(text.t("view.ask.title")) or
                        s.shots[-1].find(text.t("save.ask.title")), s.shots[-1].text())


class Reading(Case):
    """A window reads its file again by itself."""

    def test_the_folder_becomes_a_link_while_a_job_works(self):
        eng = self.counting()
        for edit in (False, True):
            with self.subTest(edit=edit):
                self.back(eng)
                self.data(b"near\n", "a", "in", "f.txt")
                s = self.screen_in("F4" if edit else "F3")
                s.app.board.ended_hooks.insert(0, lambda _entry: self.away(eng, "a", "in"))
                self.data(b"other\n", "b", "f.txt")

                def job(s):
                    s.app.board.submit("copy", [self.loc("b", "f.txt")], self.loc("a", "in"),
                                       away=(), exists="overwrite")
                s.play(job, s.shot, *([] if edit else ["ESCAPE"]))
                self.assertNotIn("far away", s.shots[-1].text())
                win = self.window(s)
                self.assertNotIn("far away", s.play().text())
                if edit:                # it has a copy of its own, which no job touches
                    self.assertEqual(win.document.buffer.read(0, 9), b"near\n")
                    continue
                self.assertTrue(s.shots[-1].find(text.t("view.ask.title")))
                self.assertIn(text.t("view.way", name="f.txt"), self.said(s))
                self.assertTrue(win.released)
                self.assertEqual(self.page(s), b"near\n")
                # F5 asks again, and after the yes the new page is there
                s.play("F5", *YES)
                self.assertEqual(self.page(s), b"far away\n")

    def back(self, eng):
        """The folder as it was at the start."""
        for at in list(eng.away):
            path = core.loc_path(at)
            if os.path.islink(path):
                os.rmdir(path) if WINDOWS else os.remove(path)
                patient(os.rename, self.path("was-%d" % (len(eng.away) - 1)), path)
            eng.away.discard(at)

    def test_the_program_that_had_the_file_ends(self):
        eng = self.counting()
        for wrote in (False, True):
            with self.subTest(wrote=wrote):
                self.back(eng)
                s = self.screen_in("F3")
                at = self.loc("a", "in", "f.txt")
                s.app.documents.release(at)
                self.away(eng, "a", "in")
                yes = YES if wrote else ()      # Another program wrote it. Read it again?
                s.play(lambda s: s.app.post(s.app.documents.changed, at, wrote), *yes,
                       s.shot, "ESCAPE")
                self.assertTrue(s.shots[-1].find(text.t("view.ask.title")))
                self.assertEqual(self.page(s), b"near\n")
                self.assertIn(text.t("view.way", name="f.txt"), self.said(s))

    def test_a_window_that_is_not_in_front(self):
        """It says that the way has changed and waits for F5: no question
        comes over what the user does now."""
        eng = self.counting()
        s = self.screen(desk=True)
        s.play(s.to("in"), "ENTER", s.to("f.txt"), "F3")
        win = self.window(s)
        at = self.loc("a", "in", "f.txt")
        s.app.documents.release(at)
        behind = s.app.desk_mode.window_of(win)
        for other in list(s.app.desk.wins):
            if other is not behind and other.open:
                s.app.desk.lift(other)
                break
        s.play()
        self.assertIsNot(s.app.front, win)
        self.away(eng, "a", "in")
        s.play(lambda s: s.app.post(s.app.documents.changed, at, False), s.shot)
        self.assertIsNone(s.app.overlay)
        self.assertFalse(s.shots[-1].find(text.t("view.ask.title")))
        self.assertIn(text.t("view.way", name="f.txt"), self.said(s))
        self.assertEqual(win.document.view.source.read(0, 100), b"near\n")
        self.assertTrue(win.released)
        s.app.desk.lift(behind)
        s.play()
        self.assertIs(s.app.front, win)
        s.play("F5", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("view.ask.title")))

    def test_a_window_that_is_not_in_front_reads_a_plain_file_again(self):
        self.counting()
        s = self.screen_in("F3")
        win, at = self.window(s), self.loc("a", "in", "f.txt")
        s.app.documents.release(at)
        self.data(b"newer\n", "a", "in", "f.txt")
        with mock.patch.object(type(s.app), "front", None):
            s.app.documents.changed(at, False)
        s.play()
        self.assertEqual(win.document.view.source.read(0, 100), b"newer\n")
        self.assertFalse(win.released)

    def test_a_program_that_wrote_nothing_leaves_the_changes_alone(self):
        s = self.screen_in("F4", "x")
        win, at = self.window(s), self.loc("a", "in", "f.txt")
        s.app.documents.release(at)
        s.play(lambda s: s.app.post(s.app.documents.changed, at, False), s.shot)
        self.assertFalse(s.shots[-1].find("Discard unsaved"), s.shots[-1].text())
        self.assertEqual(win.document.buffer.read(0, 99), b"xnear\n")
        self.assertTrue(win.dirty)

    def test_the_file_becomes_a_link_between_the_look_and_the_open(self):
        eng = self.counting()
        real = eng.reader

        def reader(at, **kw):
            if not eng.away:
                self.away(eng, "a", "in")
            return real(at, **kw)
        eng.reader = reader
        s = self.screen_in("F3")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.error("network-link")[:30], self.said(s)[-1])

    def test_a_file_that_is_replaced_is_no_page_of_two(self):
        """The window says it once, the page stays, and F5 reads the new
        one."""
        size = 3 * 256 * 1024
        self.data(b"old line\n" * (size // 9), "a", "in", "f.txt")
        s = self.screen_in("F3")
        win = self.window(s)
        self.data(b"new line\n" * (size // 9), "a", "in", "new.txt")
        patient(os.replace, self.path("a", "in", "new.txt"), self.path("a", "in", "f.txt"))
        win.document.view.goto_offset(size - 100)
        s.until(lambda: win.source.error_code == "changed")
        s.play()
        win.document.view.goto_offset(size // 2)
        s.play()
        said = text.t("view.replaced", name="f.txt")
        self.assertEqual(self.said(s).count(said), 1)
        self.assertFalse(s.frames[-1].find("new line"))
        self.assertEqual(win.document.view.source.read(0, 8), b"old line")
        s.play("F5")
        self.assertTrue(s.frames[-1].find("new line"))
        self.assertFalse(s.frames[-1].find("old line"))

    def test_a_file_that_grew_is_said_once(self):
        """It may be a log, or a file written anew where it is: the page goes
        on, the status line says it, and F5 reads the file from its start."""
        size = 3 * 256 * 1024
        self.data(b"old line\n" * (size // 9), "a", "in", "f.txt")
        s = self.screen_in("F3")
        win, said = self.window(s), text.t("view.grown", name="f.txt")
        for _again in range(2):
            with open(self.path("a", "in", "f.txt"), "r+b") as f:
                f.write(b"new line\n" * (size // 9))
                f.seek(0, os.SEEK_END)
                f.write(b"one more\n")
            before = win.source.size
            win.source.refresh()
            s.until(lambda: win.source.size > before)
            s.play()
            self.assertIsNone(win.source.error)
            self.assertEqual(self.said(s).count(said), 1)
        s.play("F5")
        self.assertTrue(s.frames[-1].find("new line"))
        self.assertFalse(s.frames[-1].find("old line"))
        with open(self.path("a", "in", "f.txt"), "ab") as f:
            f.write(b"and more\n")
        win.source.refresh()                            # it is another page, and said again
        s.until(lambda: win.source.grown)
        s.play()
        self.assertEqual(self.said(s).count(said), 2)

    @unittest.skipUnless(WINDOWS, "the pipes of Windows")
    def test_a_link_to_a_pipe_in_the_place_of_the_file(self):
        """A move job puts it there; and in the editor F2 asks before
        anything is opened, and Overwrite takes the place of the link."""
        for key in ("F3", "F4"):
            with self.subTest(key):
                os.remove(self.path("a", "in", "f.txt"))
                self.data(b"near\n", "a", "in", "f.txt")
                pipe = Pipe()
                self.addCleanup(pipe.close)
                os.makedirs(self.path("b", key))
                if not self.link(pipe.name, os.path.join("b", key, "f.txt")):
                    self.skipTest("no symbolic links here")
                s = self.screen_in(key)
                pipe.make()

                def job(s):
                    s.app.board.submit("move", [self.loc("b", key, "f.txt")],
                                       self.loc("a", "in"), away=(), exists="overwrite")
                s.play(job, s.shot, *(["ESCAPE"] if key == "F3" else []))
                self.assertTrue(os.path.islink(self.path("a", "in", "f.txt")))
                self.assertFalse(pipe.opened())
                if key == "F3":
                    self.assertTrue(s.shots[-1].find(text.t("view.ask.title")))
                    self.assertEqual(self.page(s), b"near\n")
                    continue
                s.play("x", "F2", s.shot, "ESCAPE")
                self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
                self.assertIn(pipe.name[-16:], s.shots[-1].text())
                self.assertTrue(self.window(s).dirty)
                self.assertFalse(pipe.opened())
                s.play("F2", "LEFT", "ENTER", s.shot, "LEFT", "ENTER")  # Overwrite
                # the link had no rights that a file could have
                self.assertTrue(text.t("save.right.link") in words(s.shots[-1]))
                self.assertFalse(pipe.opened())
                self.assertFalse(os.path.islink(self.path("a", "in", "f.txt")))
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertFalse(self.window(s).dirty)


class Writing(Case):
    """Where a save goes."""

    def test_a_new_file_whose_folder_was_swapped(self):
        eng = self.counting()
        s = self.screen()
        s.play(s.to("in"), "ENTER", "SHIFT_F4", *list("made.txt"), "ENTER", *list("mine"))
        held = self.away(eng, "a", "in")
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.ask.title")))
        self.assertIn(os.path.basename(held), s.shots[-1].text())
        self.assertFalse(self.there("far", "made.txt"))
        self.assertTrue(self.window(s).dirty)
        s.play("F2", *YES)              # the user means it
        self.assertEqual(self.read("far", "made.txt"), b"mine")
        self.assertFalse(self.window(s).dirty)

    def test_a_file_whose_folder_was_swapped(self):
        eng = self.counting()
        s = self.screen_in("F4", "x")
        self.away(eng, "a", "in")
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.ask.title")))
        self.assertEqual(self.read("far", "f.txt"), b"far away\n")
        # after the yes it is another file, which is said too
        s.play("F2", *YES, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(self.read("far", "f.txt"), b"far away\n")

    def test_a_link_to_another_file_in_the_place_of_the_file(self):
        self.counting()
        s = self.screen_in("F4", "x")
        os.remove(self.path("a", "in", "f.txt"))
        if not self.link(self.path("far", "f.txt"), os.path.join("a", "in", "f.txt")):
            self.skipTest("no symbolic links here")
        s.play("F2", s.shot, "LEFT", "ENTER", s.shot, "LEFT", "ENTER")
        self.assertIn("far", s.shots[0].text())
        self.assertTrue(s.shots[0].find("Overwrite"))
        self.assertTrue(text.t("save.right.link") in words(s.shots[1]))
        self.assertEqual(self.read("far", "f.txt"), b"far away\n")
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertFalse(os.path.islink(self.path("a", "in", "f.txt")))

    def linked(self):
        if not self.link(os.path.join("..", "..", "far", "f.txt"),
                         os.path.join("a", "in", "l.txt")):
            self.skipTest("no symbolic links here")

    def test_a_link_stays_a_link(self):
        """The file it leads to is written. When it goes to another file by
        then, that is said."""
        self.linked()
        s = self.screen()
        s.play(s.to("in"), "ENTER", s.to("l.txt"), "F4", "x", "F2")
        self.assertEqual(self.said(s), [])
        self.assertTrue(os.path.islink(self.path("a", "in", "l.txt")))
        self.assertEqual(self.read("far", "f.txt"), b"xfar away\n")
        s.play("y", "F2")               # the look after the save was at the same file
        self.assertEqual(self.read("far", "f.txt"), b"xyfar away\n")
        os.remove(self.path("a", "in", "l.txt"))
        self.link("f.txt", os.path.join("a", "in", "l.txt"))
        s.play("z", "F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        self.assertTrue(self.window(s).dirty)

    def test_a_link_with_another_text_is_another_one(self):
        """Also when both lead to the same file."""
        self.linked()
        s = self.screen()
        s.play(s.to("in"), "ENTER", s.to("l.txt"), "F4", "x")
        os.remove(self.path("a", "in", "l.txt"))
        self.link(self.path("far", "f.txt"), os.path.join("a", "in", "l.txt"))
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(self.read("far", "f.txt"), b"far away\n")

    def test_a_link_whose_text_does_not_say_where_it_goes(self):
        """``..`` behind another link: what the text names is not where the
        system goes, so nothing is written there."""
        os.makedirs(self.path("deep", "er"))
        self.data(b"right\n", "deep", "t.txt")
        self.data(b"wrong\n", "a", "t.txt")
        if not self.link(os.path.join("..", "t.txt"), os.path.join("deep", "er", "l.txt")) \
                or not self.link(self.path("deep", "er"), os.path.join("a", "over"), True):
            self.skipTest("no symbolic links here")
        eng = engine.get()
        at = self.loc("a", "over", "l.txt")
        try:
            real = eng.stat(at, follow=True)[12:14]
        except core.EngineError:
            self.skipTest("the system goes by the text too")
        if real == eng.stat(self.loc("a", "t.txt"))[12:14]:
            self.skipTest("the system goes by the text too")
        with self.assertRaises(_save.Changed):
            _save.look_at(eng, core, at, ())
        s = self.screen()
        s.play(lambda s: s.app.post(s.app.documents.use, "editor", s.left, at))
        self.assertEqual((self.read("a", "t.txt"), self.read("deep", "t.txt")),
                         (b"wrong\n", b"right\n"))

    def test_another_file_of_the_same_size_and_time(self):
        s = self.screen_in("F4", "x")
        at = self.path("a", "in", "f.txt")
        was = os.stat(at)
        self.data(b"NEAR\n", "a", "in", "new")
        os.utime(self.path("a", "in", "new"), ns=(was.st_atime_ns, was.st_mtime_ns))
        patient(os.replace, self.path("a", "in", "new"), at)
        self.assertEqual((os.stat(at).st_size, os.stat(at).st_mtime_ns),
                         (was.st_size, was.st_mtime_ns))
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(self.read("a", "in", "f.txt"), b"NEAR\n")

    def test_the_answers_to_a_file_that_changed(self):
        def outside(s):
            self.data(b"from outside\n", "a", "in", "f.txt")

        s = self.screen_in("F4", "x", outside, "F2", "ENTER")
        self.assertEqual(self.read("a", "in", "f.txt"), b"from outside\n")      # Cancel
        self.assertTrue(self.window(s).dirty)
        self.assertIn("*", self.window(s).title_text())
        s.play("F2", "RIGHT", "ENTER")                                          # Reload
        self.assertFalse(self.window(s).dirty)
        self.assertEqual(self.window(s).document.buffer.read(0, 99), b"from outside\n")
        s.play("y", outside, "F2", "LEFT", "ENTER")                             # Overwrite
        self.assertEqual(self.read("a", "in", "f.txt"), b"yfrom outside\n")
        self.assertFalse(self.window(s).dirty)
        os.remove(self.path("a", "in", "f.txt"))
        s.play("z", "F2", s.shot, "LEFT", "ENTER")
        self.assertTrue(s.shots[-1].find("not there any more"))
        self.assertEqual(self.read("a", "in", "f.txt"), b"yzfrom outside\n")

    def test_a_save_that_fails_keeps_the_changes(self):
        """The mark stays, the private copy has the text, and the window does
        not close over it; F2 tries again."""
        s = self.screen_in("F4", "x")
        real = s.app.board.submit
        s.app.board.submit = lambda kind, sources, into, **kw: real(
            kind, [self.loc("not", "there")], into, **dict(kw, errors="skip"))
        s.play("F2")
        win = self.window(s)
        self.assertTrue(win.dirty and win.copy.unsent)
        self.assertFalse(win.document.dirty)
        path = core.loc_path(win.copy.at)
        self.assertIn(path[-20:], " ".join(self.said(s)))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"xnear\n")
        s.play("F3", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.leave", name="f.txt")))
        self.assertIs(self.window(s), win)
        s.app.board.submit = real
        s.play("F3", "UP", "UP", "ENTER")                   # Save
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertEqual(self.private(), [])

    def test_a_window_waits_for_its_save(self):
        s = self.screen_in("F4", "x")
        s.patient = False
        s.play("F2", "F3")
        s.patient = True
        s.play()
        s.until(lambda: s.app.front is s.app.panels)
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertEqual(self.private(), [])

    def test_a_file_that_is_read_only_by_now(self):
        s = self.screen_in("F4", "x")
        at = self.path("a", "in", "f.txt")
        os.chmod(at, stat.S_IREAD)
        self.addCleanup(os.chmod, at, 0o600)
        s.play("F2")
        self.assertIn(text.t("save.read_only", name="f.txt"), self.said(s))
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        self.assertTrue(self.window(s).dirty)

    def test_the_bytes_are_the_editor_s(self):
        """Line ends, the byte order mark and an end without a line end."""
        for said in (b"a\r\nb\r\nc", b"\xef\xbb\xbfa\nb\n", b"a\nb\r\nc\n", "ä\n".encode()):
            with self.subTest(said):
                self.data(said, "a", "in", "f.txt")
                s = self.screen_in("F4", "CTRL_END", "x", "F2", "ESCAPE")
                self.assertIs(s.app.front, s.app.panels)
                self.assertEqual(self.read("a", "in", "f.txt"), said + b"x")

    @unittest.skipUnless(WINDOWS, "the attributes of Windows")
    def test_the_bits_of_windows(self):
        import ctypes
        at = self.path("a", "in", "f.txt")
        put = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
        for bits in (2, 4, 6):          # hidden, system, both
            with self.subTest(bits):
                self.assertTrue(put(at, 0x80))
                self.data(b"near\n", "a", "in", "f.txt")
                self.assertTrue(put(at, bits))
                s = self.screen()
                s.play(lambda s: s.app.post(s.app.documents.use, "editor", s.left,
                                            self.loc("a", "in", "f.txt")), "x", "F2")
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertEqual(os.stat(at).st_file_attributes & 0x27, bits | 0x20)

    @unittest.skipIf(WINDOWS, "the permission bits")
    def test_the_permission_bits(self):
        for bits in (0o600, 0o640, 0o755):
            with self.subTest(oct(bits)):
                self.data(b"near\n", "a", "in", "f.txt")
                os.chmod(self.path("a", "in", "f.txt"), bits)
                self.screen_in("F4", "x", "F2")
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertEqual(stat.S_IMODE(os.stat(self.path("a", "in", "f.txt")).st_mode), bits)
        old = os.umask(0o027)
        self.addCleanup(os.umask, old)
        s = self.screen()
        with mock.patch.object(editbuf, "_UMASK", 0o027):
            s.play("SHIFT_F4", *list("made.txt"), "ENTER", "x", "F2")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("a", "made.txt")).st_mode), 0o640)

    def gone(self, s):
        """The file is taken away by another program, and what the question
        says then, without the frame around it."""
        os.remove(self.path("a", "in", "f.txt"))
        s.play("F2", s.shot, "ENTER")
        return words(s.shots[-1])

    def test_a_file_that_is_gone_comes_back_for_the_user_alone(self):
        """Not with the bits it had: they are not all that it had. The question
        says so before, and Cancel is what Enter means."""
        at = self.path("a", "in", "f.txt")
        for bits in (0o600, 0o666, 0o755):
            with self.subTest(oct(bits)):
                self.data(b"near\n", "a", "in", "f.txt")
                os.chmod(at, bits)
                s = self.screen_in("F4", "x")
                said = self.gone(s)
                self.assertIn(text.t("save.gone.alone"), said)
                self.assertIn(text.t("save.save_as"), said)
                self.assertFalse(os.path.exists(at))
                self.assertTrue(self.window(s).dirty)
                s.app._toasts.clear()
                s.play("F2", "LEFT", "ENTER")
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertEqual(self.said(s), [])
                if not WINDOWS:
                    mode = stat.S_IMODE(os.stat(at).st_mode)
                    self.assertEqual((mode & 0o077, mode & 0o600), (0, 0o600), oct(mode))
                    s.play("y", "F2")           # and stays so
                    self.assertEqual(stat.S_IMODE(os.stat(at).st_mode), mode)

    @unittest.skipUnless(WINDOWS, "access lists of Windows")
    def test_the_list_of_one_that_comes_back(self):
        """One entry, that of its owner, and nothing from the folder."""
        s = self.screen_in("F4", "x")
        self.gone(s)
        s.play("F2", "LEFT", "ENTER")
        tool = os.path.join(os.environ["SystemRoot"], "System32", "icacls.exe")
        said = subprocess.run([tool, self.path("a", "in", "f.txt")], capture_output=True, check=True).stdout
        self.assertEqual((said.count(b":("), said.count(b"(I)")), (1, 0), said)

    def test_the_engine_makes_it_for_him_alone(self):
        """In one step, for a name that is free; nothing is set on the copy or
        on the file, and nothing of the old one is given back."""
        s = self.screen_in("F4", "x")
        board, steps = s.app.board, []
        submit = board.submit

        def job(kind, sources, into, **what):
            steps.append((kind, {k: v for k, v in what.items() if k in (
                "keep_mode", "keep_owner", "rights", "exists", "replaces")}))
            return submit(kind, sources, into, **what)
        self.gone(s)
        with mock.patch.object(s.app.outside, "quiet", side_effect=AssertionError), \
                mock.patch.object(board, "submit", job):
            s.play("F2", "LEFT", "ENTER")
        self.assertEqual(steps, [("copy", {"replaces": (), "rights": "owner-only"})])
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")

    def test_a_disk_that_cannot_make_it_for_him_alone(self):
        """Then the user is asked about the rights of a new file; Cancel is the
        default, and nothing was written before the yes."""
        s = self.screen_in("F4", "x")
        jobs = self.refusing(s, {"owner-only": "rights-not-kept"})
        self.gone(s)
        for no in ("ESCAPE", "ENTER"):
            s.play("F2", "LEFT", "ENTER", s.shot, no)
            said = words(s.shots[-1])
            self.assertIn(text.t("save.gone.wider", name="f.txt"), said)
            self.assertIn(text.t("save.save_as"), said)
            self.assertFalse(self.there("a", "in", "f.txt"))
            self.assertTrue(self.window(s).dirty)
        self.assertEqual(jobs, ["owner-only"] * 2)
        s.app._toasts.clear()
        s.play("F2", "LEFT", "ENTER", "LEFT", "LEFT", "ENTER")
        self.assertEqual(jobs[2:], ["owner-only", None])
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertIn(text.t("save.new_rights", name="f.txt"), self.said(s))

    @unittest.skipUnless(WINDOWS, "the attributes of Windows")
    def test_the_bits_of_windows_do_not_come_back(self):
        import ctypes
        put = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
        at = self.path("a", "in", "f.txt")
        self.assertTrue(put(at, 2))
        s = self.screen()
        s.play(lambda s: s.app.post(s.app.documents.use, "editor", s.left, self.loc("a", "in", "f.txt")), "x")
        self.gone(s)
        with mock.patch.object(s.app.outside, "quiet", side_effect=AssertionError):
            s.play("F2", "LEFT", "ENTER")               # the copy gets nothing for it either
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertEqual(os.stat(at).st_file_attributes & 0x7, 0)

    def fails(self, s, *keys):
        """F2 fails, the file is as it was, and the message has the copy."""
        win = self.window(s)
        at = self.path("a", "in", "f.txt")
        before = os.stat(at) if os.path.exists(at) else None
        s.app._toasts.clear()
        frame = s.play("F2", *keys)
        self.assertIn(text.t("save.unsent", name="f.txt", path=core.loc_path(win.copy.at)), self.said(s))
        self.assertTrue(win.dirty)
        self.assertEqual(self.read_copy(win), b"xnear\n")
        self.assertEqual(os.listdir(self.path("a", "in")) if before else [], ["f.txt"] if before else [])
        if before:
            self.assertEqual((os.stat(at).st_ino, os.stat(at).st_mode), (before.st_ino, before.st_mode))
        return frame

    def read_copy(self, win):
        with open(core.loc_path(win.copy.at), "rb") as f:
            return f.read()

    def test_every_failure_names_the_private_copy(self):
        s = self.screen_in("F4", "x")
        at = self.path("a", "in")
        os.chmod(self.path("a", "in", "f.txt"), stat.S_IREAD)
        with self.subTest("read-only"):
            self.fails(s)
            self.assertIn(text.t("save.read_only", name="f.txt"), self.said(s))
        os.chmod(self.path("a", "in", "f.txt"), 0o600)
        with self.subTest("the bits cannot be set"), mock.patch.object(
                s.app.documents.saver, "_dress",
                side_effect=core.EngineError("permission", 1, self.loc("a", "in", "f.txt"), "", "permission")):
            self.fails(s, "LEFT", "ENTER")      # the bits are other ones: that is asked first
        with self.subTest("the folder is gone"):
            os.rename(at, self.path("moved"))
            self.fails(s)
            self.assertIn("Not found", " ".join(self.said(s)))
        os.rename(self.path("moved"), at)
        s.play("F2", "LEFT", "ENTER")
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")

    def between(self, s, change):
        """``change()`` right after the look, before the job: the first time."""
        saver, todo = s.app.documents.saver, [change]
        real = saver._dress

        def dress(*args):
            found = real(*args)
            if todo:
                todo.pop()()
            return found
        return mock.patch.object(saver, "_dress", dress)

    def test_a_file_that_is_written_between_the_look_and_the_job(self):
        """Another one, the same one with other bytes, one where none was: the
        job writes nothing, and the question about the new one comes."""
        at = self.path("a", "in", "f.txt")

        def another():
            self.data(b"another one", "a", "in", "new")
            patient(os.replace, self.path("a", "in", "new"), at)

        def again():
            with open(at, "r+b") as f:
                f.write(b"NEAR\n")
            os.utime(at, ns=(1, 10 ** 18))
        for change, held in ((another, b"another one"), (again, b"NEAR\n")):
            with self.subTest(change.__name__):
                self.data(b"near\n", "a", "in", "f.txt")
                s = self.screen_in("F4", "x")
                with self.between(s, change):
                    s.play("F2", s.shot, "ESCAPE")
                self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")), s.shots[-1].text())
                self.assertEqual(self.read("a", "in", "f.txt"), held)
                self.assertTrue(self.window(s).dirty)
                # the end of the job itself is not told: the question is, and its answer
                self.assertEqual(self.said(s), [text.t(
                    "save.unsent", name="f.txt", path=core.loc_path(self.window(s).copy.at))])
                s.play("F2", "LEFT", "ENTER")
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        s = self.screen_in("F4", "y")
        os.remove(at)
        with self.between(s, lambda: self.data(b"came since", "a", "in", "f.txt")):
            s.play("F2", "LEFT", "ENTER", s.shot, "ESCAPE")         # it is gone: write it
        self.assertEqual(self.read("a", "in", "f.txt"), b"came since")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")), s.shots[-1].text())

    def test_every_end_without_a_file_says_so(self):
        """Also a Cancel, a job that did not begin, and what ConVU did not write."""
        at, saved = self.path("a", "in", "f.txt"), text.t("save.unsent", name="f.txt", path="")[:20]

        def says(s, want, *keys):
            s.app._toasts.clear()
            s.play(*keys)
            self.assertTrue([one for one in self.said(s) if want in one], self.said(s))
            self.assertEqual(self.read("a", "in", "f.txt"), b"other\n")
            self.assertTrue(self.window(s).dirty)
        s = self.screen_in("F4", "x")
        self.data(b"other\n", "a", "in", "f.txt")
        for keys in (("ENTER",), ("ESCAPE",), ("RIGHT", "RIGHT", "ENTER", "ESCAPE")):      # Cancel, and Save as
            with self.subTest(keys):
                says(s, saved, "F2", *keys)
        with self.subTest("no job"), mock.patch.object(s.app.board, "submit", return_value=None):
            says(s, saved, "F2", "LEFT", "ENTER")
        for busy, want in ((False, "save.unwritten"), (True, "save.busy")):
            win, ends = self.window(s), []
            s.app._toasts.clear()
            with self.subTest(want), mock.patch.object(win.document, "saving", busy), \
                    mock.patch.object(win.workspace, "write", lambda then: then(False)):
                win.save(then=ends.append)
            self.assertEqual((self.said(s), ends), ([text.t(want, name="f.txt")], [False]))
        self.assertTrue(os.path.exists(at))

    def test_a_file_that_never_holds_still(self):
        """No round without an end: after the second time it is said."""
        s = self.screen_in("F4", "x")
        jobs = self.refusing(s, {"keep": "changed"}, None)
        self.fails(s)
        self.assertEqual(jobs, ["keep", "keep"])
        self.assertIn("Changed", " ".join(self.said(s)))
        del jobs[:]
        said = "the file was written to, or its rights or its names were changed"
        self.refusing(s, {"keep": "changed"}, said)
        self.fails(s, s.shot, "ENTER")
        shown = words(s.shots[-1])
        self.assertIn(said, shown)                      # all of it
        self.assertIn(text.t("save.says", name="f.txt"), shown)

    def back(self, data):
        """Write the file where it is, and put its time back."""
        at = self.path("a", "in", "f.txt")
        was = os.stat(at)
        with open(at, "r+b") as f:
            f.write(data)
        os.utime(at, ns=(was.st_atime_ns, was.st_mtime_ns))
        now = os.stat(at)
        self.assertEqual((now.st_size, now.st_mtime_ns, now.st_ino),
                         (was.st_size, was.st_mtime_ns, was.st_ino))

    def test_a_file_whose_time_was_put_back(self):
        """As long as before, and its time is the old one: the change time
        tells, before the job and in it."""
        s = self.screen_in("F4", "x")
        self.back(b"NEAR\n")
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")), s.shots[-1].text())
        self.assertEqual(self.read("a", "in", "f.txt"), b"NEAR\n")
        with self.between(s, lambda: self.back(b"near\n")):
            s.play("F2", *YES, s.shot, "ESCAPE")        # yes to the one, and then it is another
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")), s.shots[-1].text())
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        self.assertTrue(self.window(s).dirty)

    def test_a_job_that_moved_the_change_time_itself(self):
        """It failed at its last step: the next try names the file as it is
        then, and no question says that another program wrote it."""
        s = self.screen_in("F4", "x")
        board, at, named = s.app.board, self.path("a", "in", "f.txt"), []
        self.refusing(s, {"keep": "rights-not-kept"})
        refusing = board.submit

        def submit(kind, sources, into, **options):
            named.append(options["replaces"])
            if options["rights"] == "keep":
                os.chmod(at, stat.S_IREAD)              # what such a job may leave
                os.chmod(at, stat.S_IREAD | stat.S_IWRITE)
            return refusing(kind, sources, into, **options)
        board.submit = submit
        before = os.stat(at).st_mode
        for _twice in range(2):
            s.play("F2", s.shot, "ENTER")               # Cancel
            self.assertTrue(s.shots[-1].find(text.t("save.rights.title")), s.shots[-1].text())
        self.assertEqual(len({one[5] for one in named}), 2)
        s.play("F2", "LEFT", "ENTER")
        self.assertEqual(len(named), 4)
        self.assertNotEqual(named[2][5], named[3][5])
        self.assertEqual({one[:5] for one in named}, {named[0][:5]})
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertTrue(before)

    def test_what_a_failed_job_left_is_the_same_file_or_none(self):
        """Only the change time may be another one: else the look before the job
        stays, and the next job finds out."""
        self.counting()
        s = self.screen()
        saver, at = s.app.documents.saver, self.loc("a", "in", "f.txt")
        there = _save.look_at(self.engine, core, at, ())
        self.assertIsNot(saver._moved(there, ()), there)
        self.assertTrue(saver._moved(there, ()).same(there))
        self.back(b"NEAR\n")
        now = saver._moved(there, ())
        self.assertFalse(now.same(there))
        self.assertTrue(now.same_but_changed(there))
        self.data(b"longer than it was", "a", "in", "f.txt")
        self.assertIs(saver._moved(there, ()), there)
        gone = _save.Seen(at)
        self.assertIs(saver._moved(gone, ()), gone)

    def test_a_job_that_is_started_again_has_the_same_questions(self):
        s, made = self.screen(), []

        def start(s):
            made.append(s.app.board.submit("copy", [self.loc("far", "f.txt")], self.loc("b"), away=(),
                                           exists="skip", own=("changed",)))
            made.append(made[0].again([self.loc("a", "in", "f.txt")], what="f.txt"))
        s.play(start)
        self.assertEqual([entry.own for entry in made], [("changed",)] * 2)

    def refusing(self, s, codes, detail="access list"):
        """``codes``: ``{rights: code}`` of the jobs that a disk refuses. The
        others run. The list of what was asked of it."""
        board, asked = s.app.board, []
        real = board.submit

        def submit(kind, sources, into, *, done=None, own=(), **options):
            if kind != "copy" or "replaces" not in options:
                return real(kind, sources, into, done=done, own=own, **options)
            self.assertNotIn("exists", options)
            rights = options.get("rights")
            asked.append(rights)
            code = codes.get(rights)
            if code is None:
                return real(kind, sources, into, done=done, own=own, **options)
            self.assertIn(code, own)
            s.app.post(done, Job(*[None] * len(Job._fields))._replace(
                id=10 ** 9, state="failed", errors=0, skipped=0,
                error=JobError(code, 0, sources[0], detail)))
            return True
        board.submit = submit
        return asked

    def test_the_old_file_that_lost_its_name(self):
        """Another program took the name in the middle of the job (Windows): the
        words of the engine are shown whole, the question comes after them, and
        "Left-over files" finds the file, in a folder no panel shows."""
        aside = "f.txt~0123456789abcdef.connav-old"
        said = "the file that was to be replaced is kept as " + aside
        s = self.screen_in("F4", "x")
        self.refusing(s, {"keep": "changed"}, said)
        self.data(b"near\n", "a", "in", aside)
        board = s.app.board
        real = board.submit

        def submit(*args, **options):
            self.data(b"of another", "a", "in", "new")
            patient(os.replace, self.path("a", "in", "new"), self.path("a", "in", "f.txt"))
            board.submit = real
            return real(*args, **options)
        board.submit = submit
        s.play("F2", s.shot, "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-2].find(text.t("save.kept.title")), s.shots[-2].text())
        shown = "".join(s.shots[-2].text().replace("\u2502", " ").replace("\u2593", " ").split())
        self.assertIn("".join(said.split()), shown)
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")), s.shots[-1].text())
        self.assertEqual(self.read("a", "in", "f.txt"), b"of another")
        s.until(lambda: self.loc("a", "in") in (state.load("jobs").get("folders") or ()))

    BOTH = {"keep": "rights-not-kept", "owner-only": "rights-not-kept"}

    def test_rights_that_cannot_be_kept(self):
        """The user is asked, with what is lost; No is the default."""
        s = self.screen_in("F4", "x")
        jobs = self.refusing(s, {"keep": "rights-not-kept"}, "group, user.odd")
        for no in ("ESCAPE", "ENTER"):
            self.fails(s, s.shot, no)
            self.assertTrue(s.shots[-1].find(text.t("save.rights.title")))
            said = words(s.shots[-1])
            self.assertIn("%s; user.odd; there can be more" % text.t("save.right.group"), said)
            self.assertFalse(s.shots[-1].find(text.t("save.as_new")))
        self.assertEqual(jobs, ["keep"] * 2)
        s.app._toasts.clear()
        s.play("F2", "LEFT", "ENTER")
        self.assertEqual(jobs[2:], ["keep", "owner-only"])
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertFalse(self.window(s).dirty)
        self.assertNotIn(text.t("save.new_rights", name="f.txt"), self.said(s))

    def test_a_file_that_was_written_with_other_rights(self):
        """The job is done and says that the file has not the rights of the old
        one: it is saved, that is said with what was not kept, and there is no
        question and no message of something that failed."""
        s = self.screen_in("F4", "x")
        board, sent = s.app.board, []
        real, logs, get = board.submit, board.jobs.whole_log, board.jobs.get
        told = "the new file has the name; it has other rights than the old one (access list, user.odd)"
        line = LogLine("rights-not-kept", self.path("a", "in", "f.txt"), 0, told)

        def submit(kind, *args, **options):
            if "replaces" in options:
                sent.append(options.get("rights"))
            return real(kind, *args, **options)

        def job(id):  # noqa: A002
            found = get(id)
            return found._replace(errors=1) if found is not None and found.state == "done" else found
        with mock.patch.object(board, "submit", submit), mock.patch.object(board.jobs, "get", job), \
                mock.patch.object(board.jobs, "whole_log", lambda id: logs(id) + [line]):  # noqa: A006
            s.play("F2", s.shot, "ENTER")
        self.assertEqual(sent, ["keep"])
        said = words(s.shots[-1])
        self.assertIn(text.t("save.other_rights", name="f.txt",
                             what=text.t("save.right.access_list") + "; user.odd"), said)
        self.assertTrue(s.shots[-1].find("\u26a0"))
        self.assertEqual(self.said(s), [])
        self.assertIn(told, said)
        self.assertNotIn("nothing was replaced", text.error("rights-not-kept"))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertFalse(self.window(s).dirty)
        self.assertFalse(self.window(s).copy.unsent)

    #: "Save for me alone", which this disk refuses too.
    ALONE = ("LEFT", "ENTER")

    def test_the_rights_of_a_new_file(self):
        """Only when both others were refused; the yes is for this window, and
        every save says it."""
        s = self.screen_in("F4", "x")
        jobs = self.refusing(s, self.BOTH)
        for no in ("ESCAPE", "ENTER"):
            self.fails(s, s.shot, *self.ALONE, s.shot, no)
            self.assertFalse(s.shots[-2].find(text.t("save.as_new")))
            self.assertTrue(s.shots[-1].find(text.t("save.as_new")), s.shots[-1].text())
            said = words(s.shots[-1])
            self.assertIn(text.t("save.hidden", name="f.txt"), said)
        self.assertEqual(jobs, ["keep", "owner-only"] * 2)
        del jobs[:]
        s.play("F2", *self.ALONE, "LEFT", "LEFT", "ENTER")
        self.assertEqual(jobs, ["keep", "owner-only", None])
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertIn(text.t("save.new_rights", name="f.txt"), self.said(s))
        # what it says is so: not those of the private copy, which is for its owner alone
        self.data(b"new", "a", "in", "new.txt")
        self.assertEqual(*(os.stat(self.path("a", "in", n)).st_mode for n in ("f.txt", "new.txt")))
        # the next one asks no more, tries the others first, and says it again
        s.app._toasts.clear()
        s.play("y", "F2")
        self.assertIsNone(s.app.overlay)
        self.assertEqual(jobs[3:], ["keep", "owner-only", None])
        self.assertEqual(self.read("a", "in", "f.txt"), b"xynear\n")
        self.assertEqual(self.said(s), [text.t("save.new_rights", name="f.txt")])
        # a disk that keeps them after all: no word of new rights
        s.app._toasts.clear()
        del s.app.board.submit
        jobs = self.refusing(s, {})
        s.play("z", "F2")
        self.assertEqual(jobs, ["keep"])
        self.assertEqual(self.said(s), [])

    def test_that_yes_is_for_one_window_and_one_place(self):
        s = self.screen_in("F4", "x")
        yes = self.ALONE + ("LEFT", "LEFT", "ENTER")
        copy = self.window(s).copy
        jobs = self.refusing(s, self.BOTH)
        s.play("F2", *yes)
        self.assertTrue(copy.new_rights)
        s.play("F5")                    # read again: another copy
        self.assertIsNot(self.window(s).copy, copy)
        self.assertFalse(self.window(s).copy.new_rights)
        s.play("y", "F2", *yes)
        first = self.window(s)
        self.assertTrue(first.copy.new_rights)
        # a second window on the same file, while the first has its yes
        s.play(lambda s: s.app.documents.of_row("editor", s.app.panes[0]))
        second = self.window(s)
        self.assertIsNot(second, first)
        self.assertEqual((second.location, len(s.app.documents.windows)), (first.location, 2))
        del jobs[:]
        s.play("z", "F2", *self.ALONE, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.as_new")))
        self.assertEqual(jobs, ["keep", "owner-only"])
        self.assertEqual((first.copy.new_rights, second.copy.new_rights), (True, False))
        # another file in the place of the one the yes was for
        s.play("F2", *yes)
        self.assertTrue(second.copy.new_rights)
        self.data(b"another one", "a", "in", "f.txt")
        s.play("F2", "LEFT", "ENTER", *self.ALONE, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.as_new")))
        self.assertFalse(second.copy.new_rights)
        # another place
        s.play("F2", "LEFT", "ENTER", *yes)
        self.assertTrue(second.copy.new_rights)
        s.play("CTRL_SHIFT_S", typed(self.path("a", "in", "other.txt")), "ENTER")
        self.assertEqual(self.window(s).location, self.loc("a", "in", "other.txt"))
        self.assertFalse(self.window(s).copy.new_rights)

    def test_that_yes_after_a_conflict_and_a_save_as(self):
        """Reload out of the question about a changed file: another copy, with no
        yes. Save as in one of two windows takes nothing from the other."""
        s = self.screen_in("F4", "x")
        yes = self.ALONE + ("LEFT", "LEFT", "ENTER")
        jobs = self.refusing(s, self.BOTH)
        s.play("F2", *yes)
        first, copy = self.window(s), self.window(s).copy
        self.assertTrue(copy.new_rights)
        self.data(b"from outside\n", "a", "in", "f.txt")
        s.play("y", "F2", s.shot, "RIGHT", "ENTER")                     # Reload
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(first.document.buffer.read(0, 99), b"from outside\n")
        self.assertIsNot(first.copy, copy)
        self.assertFalse(first.copy.new_rights)
        del jobs[:]
        s.play("z", "F2", *self.ALONE, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.as_new")))
        self.assertEqual((jobs, first.copy.new_rights), (["keep", "owner-only"], False))
        self.assertEqual(self.read("a", "in", "f.txt"), b"from outside\n")
        s.play("F2", *yes)
        # both windows have it; one goes to another place
        s.play(lambda s: s.app.documents.of_row("editor", s.app.panes[0]))
        second = self.window(s)
        s.play("1", "F2", *yes)
        self.assertEqual((first.copy.new_rights, second.copy.new_rights), (True, True))
        s.play("CTRL_SHIFT_S", typed(self.path("a", "in", "other.txt")), "ENTER")
        self.assertEqual((second.location, first.location),
                         (self.loc("a", "in", "other.txt"), self.loc("a", "in", "f.txt")))
        self.assertEqual((first.copy.new_rights, second.copy.new_rights), (True, False))
        s.play("2", "F2", *self.ALONE, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.as_new")))
        self.assertEqual(self.read("a", "in", "f.txt"), b"1zfrom outside\n")
        self.assertNotIn(b"2", self.read("a", "in", "other.txt"))

    def test_rights_that_got_narrower_after_that_yes(self):
        """The disk makes the file for its owner alone this time: it is said,
        since the yes was for other rights."""
        s = self.screen_in("F4", "x")
        jobs = self.refusing(s, {"keep": "rights-not-kept"})
        self.window(s).copy.new_rights = True
        logs, real = [], s.app.board.jobs.whole_log
        with mock.patch.object(s.app.board.jobs, "whole_log", lambda id: real(id) + (  # noqa: A006
                [mock.Mock(kind="note", code="owner-only")] if logs.append(id) is None else [])):
            s.play("F2")
        self.assertEqual(jobs, ["keep", "owner-only"])
        self.assertEqual(self.said(s), [text.t("save.narrowed", name="f.txt")])

    def test_a_member_of_an_archive_has_no_rights(self):
        """The job writes over the member that was looked at, and there is no
        question about rights."""
        self.zip(t__txt="plain\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4", "1")
        jobs, real = [], s.app.board.submit

        def submit(*args, **options):
            jobs.append(options)
            return real(*args, **options)
        with mock.patch.object(s.app.board, "submit", submit):
            s.play("F2")
        self.assertEqual(self.member("t.txt"), b"1plain\n")
        self.assertEqual(self.said(s), [])
        (options,) = jobs
        self.assertEqual(options["replaces"][2], 6)
        self.assertFalse({"rights", "keep_mode", "exists"} & set(options))

    def test_save_as_out_of_that_question(self):
        s = self.screen_in("F4", "x")
        self.refusing(s, self.BOTH)
        s.play("F2", *self.ALONE, "LEFT", "ENTER", typed(self.path("a", "in", "other.txt")), "ENTER")
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        self.assertEqual(self.read("a", "in", "other.txt"), b"xnear\n")
        self.assertFalse(self.window(s).copy.new_rights)

    @unittest.skipUnless(WINDOWS, "access lists of Windows")
    def test_an_access_list_of_its_own(self):
        """One that takes nothing from the folder is the same after a save."""
        at = self.path("a", "in", "f.txt")
        tool = os.path.join(os.environ["SystemRoot"], "System32", "icacls.exe")

        def lists():
            return subprocess.run([tool, at], capture_output=True, check=True).stdout
        usual = lists()
        subprocess.run([tool, at, "/inheritance:r", "/grant:r", "*S-1-3-4:F"], check=True,
                       capture_output=True)
        was = lists()
        self.assertNotEqual(was, usual)
        s = self.screen_in("F4", "x", "F2")
        self.assertEqual(self.said(s), [])
        self.assertEqual((self.read("a", "in", "f.txt"), lists()), (b"xnear\n", was), s.frames[-1].text())

    @unittest.skipIf(WINDOWS or os.name != "posix" or not hasattr(os, "geteuid") or not os.geteuid(),
                     "a user who is not root")
    def test_a_group_the_user_cannot_give(self):
        """Its rights are not for the user's own group: the file is for him
        alone after a yes, and stays as it is without one."""
        at = self.path("a", "in", "f.txt")
        for bits in (0o660, 0o664, 0o604, 0o600):
            with self.subTest(oct(bits)):
                self.data(b"near\n", "a", "in", "f.txt")
                os.chmod(at, bits)
                mapped(self, "chgrp", "7", at)
                was = os.stat(at)
                self.assertNotIn(was.st_gid, os.getgroups() + [os.getgid()])
                s = self.screen_in("F4", "x")
                self.fails(s, s.shot, "ESCAPE")
                self.assertTrue(s.shots[-1].find(text.t("save.right.group")), s.shots[-1].text())
                s.app._toasts.clear()
                s.play("F2", "LEFT", "ENTER")
                now = os.stat(at)
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertNotEqual(now.st_gid, was.st_gid)
                self.assertEqual(stat.S_IMODE(now.st_mode), 0o600)
                # that is what he said yes to
                self.assertNotIn(text.t("save.narrowed", name="f.txt"), self.said(s))
                # the next save has nothing to say
                s.app._toasts.clear()
                s.play("y", "F2")
                self.assertEqual(self.said(s), [])

    @unittest.skipIf(WINDOWS, "root")
    def test_as_root(self):
        """The class below, in a user namespace."""
        # by the file itself: its folder is where the other modules of the tests are,
        # wherever this run was started
        said = mapped(self, sys.executable, os.path.abspath(__file__), "Rooted")
        self.assertIn("Ran 1 test", said)
        self.assertNotIn("skipped", said)


def mapped(case, *argv):
    """Run ``argv`` as root of a user namespace that has the other numbers of
    the user (``/etc/subuid``) too; what it wrote."""
    base = []
    for name in ("/etc/subuid", "/etc/subgid"):
        try:
            with open(name) as f:
                base += [line.split(":")[1] for line in f
                         if line.split(":")[0] in (pwd.getpwuid(os.getuid()).pw_name, str(os.getuid()))][:1]
        except OSError:
            pass
    if len(base) != 2 or not all(map(shutil.which, ("unshare", "newuidmap", "newgidmap"))):
        case.skipTest("no other user numbers here")
    p = subprocess.Popen(["unshare", "-U", "sh", "-c", 'echo in; read x; exec "$@"', "sh"] + list(argv),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if p.stdout.readline() != b"in\n":
            case.skipTest("no user namespace here")
        for tool, own, first in (("newuidmap", os.getuid(), base[0]), ("newgidmap", os.getgid(), base[1])):
            subprocess.run([tool, str(p.pid), "0", str(own), "1", "1", first, "60000"], check=True)
        said = p.communicate(b"\n", timeout=support.LIMIT * 4)[0].decode("utf-8", "replace")
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
        p.stdin.close()
    case.assertEqual(p.returncode, 0, said)
    return said


@unittest.skipIf(WINDOWS or not hasattr(os, "geteuid") or os.geteuid() != 0, "root")
class Rooted(Case):
    def test_root_keeps_all_of_it(self):
        at = self.path("a", "in", "f.txt")
        for bits in (0o640, 0o4750, 0o2755, 0o606):
            with self.subTest(oct(bits)):
                self.data(b"near\n", "a", "in", "f.txt")
                os.chown(at, 1234, 1235)
                os.chmod(at, bits)
                s = self.screen_in("F4", "x", "F2")
                now = os.stat(at)
                self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
                self.assertEqual((now.st_uid, now.st_gid, stat.S_IMODE(now.st_mode)), (1234, 1235, bits))
                self.assertEqual(self.said(s), [])
                os.remove(at)


class Look(unittest.TestCase):
    def test_what_makes_two_looks_the_same(self):
        """Another text is another link, and another place another file, also
        when all numbers and times are those of the one before."""
        row = tuple(range(20))
        self.assertTrue(_save.Seen("a", "x", row).same(_save.Seen("a", "x", row)))
        for other in (_save.Seen("a", "y", row), _save.Seen("b", "x", row), _save.Seen("a", None, row),
                      _save.Seen("a", "x"), _save.Seen("a", "x", row[:5] + (9,) + row[6:])):
            self.assertFalse(_save.Seen("a", "x", row).same(other))
            self.assertFalse(_save.Seen("a", "x", row).same_but_changed(other))

    def test_the_change_time(self):
        """It counts where both looks have one."""
        row = tuple(range(20))
        seen, moved, none = (_save.Seen("a", None, row[:14] + (at,) + row[15:]) for at in (14, 15, None))
        self.assertFalse(seen.same(moved))
        self.assertTrue(seen.same_but_changed(moved))
        self.assertTrue(seen.same(none) and none.same(moved) and none.same(none))
        self.assertEqual(seen.replaced(), (12, 13, 1, 5, None, 14))
        self.assertEqual(none.replaced(), (12, 13, 1, 5, None, None))
        self.assertEqual(_save.Seen("a", "x", row).replaced(True), (12, 13, 1, 5, "x", 14))


class SaveAs(Case):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(App, "file_dialog", side_effect=AssertionError)
        patch.start()
        self.addCleanup(patch.stop)

    def prompt(self, s, said, *more):
        s.play("CTRL_SHIFT_S", s.shot, typed(said), "ENTER", *more)
        self.assertTrue(s.shots[-1].find(text.t("save.as.title")))

    def test_another_name(self):
        """The window is about the new file from then on. No drive is asked
        for its state, and every folder is listed by the engine."""
        eng = self.counting()
        s = self.screen_in("F4", "x")
        asked, also = eng.asked, list(eng.also)
        with mock.patch.object(os, "scandir", side_effect=AssertionError("scandir")), \
                mock.patch.object(os, "listdir", side_effect=AssertionError("listdir")):
            self.prompt(s, "g.py")
        self.assertEqual((eng.asked, eng.also), (asked, also))
        self.assertEqual(self.read("a", "in", "g.py"), b"xnear\n")
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        win = self.window(s)
        self.assertEqual(win.location, self.loc("a", "in", "g.py"))
        self.assertEqual(win.title_text(), "g.py")
        self.assertEqual(win.document.name, "g.py")     # ConVU picks the syntax by it
        self.assertEqual(len(self.private()), 1)
        s.play("y", "F2", "CTRL_Z")     # and what can be undone goes on
        self.assertEqual(self.read("a", "in", "g.py"), b"xynear\n")
        self.assertTrue(win.dirty)
        s.play("F2", "ESCAPE")
        self.assertEqual(self.private(), [])

    def test_its_own_name(self):
        """That is a save, and the private copy stays the one it is."""
        s = self.screen_in("F4", "x")
        folder = self.window(s).copy.folder
        self.prompt(s, "f.txt")
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        self.assertFalse(self.window(s).dirty)
        self.assertEqual(self.window(s).copy.folder, folder)

    def test_a_file_that_is_there(self):
        self.data(b"mine\n", "a", "in", "g.txt")
        s = self.screen_in("F4")
        win = self.window(s)
        self.prompt(s, "g.txt", s.shot, "ENTER")                # Cancel
        self.assertTrue(s.shots[-1].find(text.t("save.conflict.title")))
        self.assertEqual(self.read("a", "in", "g.txt"), b"mine\n")
        self.assertEqual((win.location, win.dirty), (self.loc("a", "in", "f.txt"), False))
        s.play("x", "F2")               # it is about the old file still
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        s.play("y")
        self.prompt(s, "g.txt", "ENTER")
        self.assertTrue(win.dirty)      # the changes are in no file
        self.prompt(s, "g.txt", "LEFT", "ENTER")                # Overwrite
        self.assertEqual(self.read("a", "in", "g.txt"), b"xynear\n")
        self.assertEqual((win.location, win.dirty), (self.loc("a", "in", "g.txt"), False))

    def test_what_is_left_after_one_that_failed(self):
        """After a crash the copy is said to be from the file it is from."""
        self.data(b"mine\n", "a", "in", "g.txt")
        for keys in (("y",), ()):
            with self.subTest(keys):
                s = self.screen_in("F4", *keys)
                self.prompt(s, "g.txt", "ENTER")                # Cancel
                out, copy = s.app.outside, self.window(s).copy
                self.assertEqual(copy.location, self.loc("a", "in", "f.txt"))
                self.assertEqual(out._notes[core.loc_name(copy.folder)][0], copy.location)
                out._claim.end(False)
                out._claim, out.copies = None, []
                kept = [row for row in self.screen().app.outside.kept if row[0].startswith(copy.folder)]
                self.assertEqual([row[3] for row in kept], [copy.location] if keys else [])

    def test_a_folder_behind_a_link(self):
        """The one that was typed is meant; one behind it is asked about."""
        eng = self.counting()
        os.makedirs(self.path("a", "out"))
        self.away(eng, "a", "out")
        s = self.screen_in("F4", "x")
        self.prompt(s, os.path.join(self.path("a"), "out", "g.txt"))
        self.assertEqual(self.read("far", "g.txt"), b"xnear\n")

    def test_into_an_archive(self):
        self.zip(t__txt="plain\n")
        s = self.screen_in("F4", "x")
        self.prompt(s, core.loc_join(core.loc_archive(self.loc("a", "z.zip"), "zip"), "n.txt"))
        self.assertEqual(self.member("n.txt"), b"xnear\n")

    def test_the_question_of_convu_leads_here_too(self):
        """Its own dialog about a private copy that somebody changed offers
        Save As as well."""
        s = self.screen_in("F4", "x")
        copy = self.window(s).copy
        with open(core.loc_path(copy.at), "ab") as f:
            f.write(b"somebody")
        s.play("F2", "UP", "UP", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("save.as.title")), s.shots[-1].text())


class Copies(Case):
    """The private copy."""

    def test_nothing_is_opened_by_its_path(self):
        """Python code opens the private copy and state files, no file of the
        user: view, edit, save, read again, save as, new, a layout's look."""
        mine = os.path.normcase(self.path("conui"))
        root = os.path.normcase(self.path())
        with Opened() as opened:
            s = self.screen_in("F3", "F5", "F4", "x", "F2", "F5", "CTRL_SHIFT_S",
                               typed("g.txt"), "ENTER", "y", "F2", "ESCAPE")
            s.play("SHIFT_F4", *list("new.txt"), "ENTER", "z", "F2", "ESCAPE")
            found = s.app.documents.look_stored(s.app, {
                "location": self.loc("a", "in", "f.txt"), "edit": True})
            s.app.outside.closed(found[2])
            s.play()
        self.assertEqual(self.read("a", "in", "g.txt"), b"yxnear\n")
        self.assertEqual(self.read("a", "in", "new.txt"), b"z")
        self.assertTrue([p for p in opened if p.startswith(mine)], "nothing was heard")
        self.assertEqual([p for p in opened if p.startswith(root) and not p.startswith(mine)], [])

    def test_the_windows_of_a_layout(self):
        """An editor comes back with a copy of its own and saves as before; a
        file whose way leads away by now is left out, and nothing is read."""
        eng = self.counting()
        self.data(b"seen\n", "a", "in", "v.txt")
        docs, at = None, self.loc("a", "in", "f.txt")
        s = self.screen_in()
        docs = s.app.documents
        look = lambda name, edit: docs.look_stored(s.app, {     # noqa: E731
            "location": self.loc("a", "in", name), "edit": edit})
        viewer = docs.restored(s.app, None, look("v.txt", False))
        self.assertEqual((viewer.copy, viewer.editing), (None, False))
        self.assertEqual(viewer.document.view.source.read(0, 9), b"seen\n")
        viewer.dispose()
        editor = docs.restored(s.app, None, look("f.txt", True))
        self.assertEqual(editor.location, at)
        s.app.desk_mode.add(editor, "layout")
        s.until(lambda: editor.editing)
        s.play("x", "F2")
        self.assertEqual(self.read("a", "in", "f.txt"), b"xnear\n")
        s.play("ESCAPE")
        self.assertEqual(self.private(), [])
        self.away(eng, "a", "in")
        for edit in (False, True):
            with self.assertRaises(LeftOut):
                look("f.txt", edit)
        self.assertEqual(self.private(), [])

    def test_it_is_the_user_s_alone_and_goes(self):
        s = self.screen_in("F4")
        found = self.private()
        self.assertEqual(len(found), 1)
        if not WINDOWS:
            folder = os.path.dirname(os.path.dirname(found[0]))
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        s.play("ESCAPE")
        self.assertEqual(self.private(), [])

    def replaced(self, s, plain=False):
        """A link of this machine in the place of the private folder; where
        it leads there is the same tree. ``plain``: a copy of the folder in
        its place."""
        root = core.loc_path(s.app.outside._root)
        shutil.copytree(root, self.path("other"))
        patient(os.rename, root, self.path("was"))
        if plain:
            shutil.copytree(self.path("other"), root)       # with the rights of the first
            return self.tree("other")
        if not self.link(self.path("other"), root, True):
            self.skipTest("no symbolic links here")
        self.addCleanup(lambda: os.path.islink(root) and (os.rmdir if WINDOWS else os.remove)(root))
        return self.tree("other")

    def test_a_private_folder_that_was_replaced(self):
        """It is looked at before each use: no copy goes behind the link, and
        nothing is removed there."""
        s = self.screen_in()
        s.app.outside.room()
        there = self.replaced(s)
        path = core.loc_path(s.app.outside._root)
        s.play("F4")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.t("outside.not_ours", path=path), " ".join(self.said(s)))
        s.play(lambda s: s.app.outside.drop(core.loc_join(s.app.outside._root, "1")))
        s.app.outside.close()
        self.assertEqual(there, self.tree("other"))
        self.assertTrue(os.path.islink(path))

    def test_a_private_folder_that_is_another_one(self):
        """A folder with the same name and rights is not the one either."""
        s = self.screen_in()
        s.app.outside.room()
        self.replaced(s, plain=True)
        path = core.loc_path(s.app.outside._root)
        s.play("F4")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.t("outside.not_ours", path=path), " ".join(self.said(s)))
        s.app.outside.close()
        self.assertTrue(os.path.isdir(os.path.join(path, "1")))
        shutil.rmtree(path)

    def tree(self, name):
        return sorted(os.path.join(at, one) for at, dirs, names in os.walk(self.path(name))
                      for one in dirs + names)

    @unittest.skipIf(WINDOWS, "a folder with an open file in it cannot be moved there")
    def test_a_copy_whose_folder_was_replaced_is_not_sent(self):
        s = self.screen_in("F4", "x")
        first = self.window(s)
        there = self.replaced(s)
        path = core.loc_path(s.app.outside._root)
        first.workspace.write = lambda then: then(True)         # what ConVU wrote is another file by now
        s.play("F2")
        said = " ".join(self.said(s))
        self.assertIn(text.t("outside.not_ours", path=path), said)
        self.assertIn(text.t("save.unsent", name="f.txt", path=core.loc_path(first.copy.at)), said)
        self.assertEqual(self.read("a", "in", "f.txt"), b"near\n")
        s.app.outside.close()
        self.assertEqual(there, self.tree("other"))

    def test_a_private_folder_that_is_replaced_while_the_copy_is_made(self):
        s = self.screen_in()
        real = s.app.board.submit

        def submit(kind, *args, **kw):
            self.replaced(s)
            return real(kind, *args, **kw)
        s.app.board.submit = submit
        s.play("F4")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.t("outside.not_ours", path=core.loc_path(s.app.outside._root)),
                      " ".join(self.said(s)))

    def test_after_a_crash_only_what_is_in_no_file_is_kept(self):
        for saved in (True, False):
            with self.subTest(saved=saved):
                s = self.screen_in("F4", "x", "F2")
                if not saved:
                    win = self.window(s)
                    s.app.board.submit = lambda *a, **kw: None
                    s.play("y", "F2")
                    self.assertTrue(win.copy.unsent)
                out = s.app.outside
                out._claim.end(False)           # the lock goes with the process
                out._claim, out.copies = None, []
                later = self.screen()
                kept = [at for at, _size, _time, _from in later.app.outside.kept]
                self.assertEqual(len(kept), 0 if saved else 1)
                if kept:
                    self.assertEqual(later.app.outside.kept[0][3], self.loc("a", "in", "f.txt"))
                    self.assertIn("y", self.text_of(kept[0]))

    @staticmethod
    def text_of(at):
        with open(core.loc_path(at), encoding="utf-8") as f:
            return f.read()

    def test_a_signal_leaves_what_is_in_no_file(self):
        s = self.screen_in("F4", "x")
        s.app.board.submit = lambda *a, **kw: None
        s.play("F2")
        s.app.ended_by = 15
        s.app.outside.close()
        self.assertEqual(len(self.private()), 1)

    def test_no_room_for_it(self):
        s = self.screen_in()
        real = s.app.board.submit

        def full(*args, done, **kw):
            def over(job):
                done(job._replace(state="failed", bytes_total=5 << 20,
                                  error=core.EngineError("no-space")))
            return real(*args, done=over, **kw)
        s.app.board.submit = full
        s.play("F4")
        self.assertIs(s.app.front, s.app.panels)
        said = " ".join(self.said(s))
        self.assertIn("5", said)
        self.assertIn(os.path.basename(state.state_dir()), said)
        self.assertEqual(self.private(), [])

    def test_what_is_no_text_is_not_copied(self):
        self.data(bytes(range(256)) * 9, "a", "in", "f.txt")
        s = self.screen_in("F4")
        self.assertIsNone(self.window(s).copy)
        self.assertIn(text.t("view.no_text", name="f.txt"), self.said(s))
        self.assertEqual(self.private(), [])
        s.play("F4")
        self.assertIsNone(self.window(s).copy)

    def test_the_place_stays_when_the_editor_opens(self):
        self.data(b"".join(b"line %d\n" % i for i in range(900)), "a", "in", "f.txt")
        s = self.screen_in("F3", "PGDN", "PGDN", "PGDN")
        top = self.window(s).line()
        self.assertGreater(top, 20)
        frame = s.play("F4")
        self.assertTrue(self.window(s).editing)
        self.assertEqual(len(s.app.desk.wins), 2)
        self.assertTrue(frame.find("line %d" % (top + 2)), frame.text())

    def test_the_live_preview_gets_a_copy(self):
        self.data(b"# Head\n\ntext\n", "a", "in", "m.md")
        s = self.screen()
        s.play(s.to("in"), "ENTER", s.to("m.md"), "F3")
        win = self.window(s)
        self.assertTrue(s.app.find_action("doc.live"))
        self.assertTrue(s.app.commands["doc.live"].enabled(s.app, win))
        s.play(lambda s: s.app.commands["doc.live"].run(s.app, win))
        self.assertIsNotNone(win.copy)
        self.assertTrue(win.workspace.active_pane.live)


class Paths(unittest.TestCase):
    """No code of ConNAV hands a path of the user to what would open it
    (``test_no_files.py``: nor does it open one itself)."""

    #: Functions of the places that may work with paths, and what for.
    ALLOWED = {
        # the one that gives a program from outside the path of the file, after
        # ``reach`` with the pairs
        ("features/_outside.py", "Outside._prepare"): {"loc_path"},
        ("features/_outside.py", "Outside._detached"): {"loc_path"},
        # ConVU's private copy
        ("features/view_edit.py", "Documents._load"): {"loc_path"},
        ("features/view_edit.py", "Documents.restored"): {"loc_path"},
        ("features/_save.py", "Saver._new_place"): {"loc_path"},
        # the program that was picked, for the text of a command: ConVU gets nothing of it
        ("features/view_edit.py", "Choice._command_field"): {"loc_path"},
    }

    def calls(self, tree):
        """``(function, dotted name)`` of every call."""
        def walk(node, where):
            for child in ast.iter_child_nodes(node):
                name = where
                if isinstance(child, (ast.FunctionDef, ast.ClassDef)):
                    # a function in a function belongs to the outer one
                    name = where if where and where[-1][1] else where + (
                        (child.name, isinstance(child, ast.FunctionDef)),)
                if isinstance(child, ast.Call):
                    parts, at = [], child.func
                    while isinstance(at, ast.Attribute):
                        parts.append(at.attr)
                        at = at.value
                    parts.append(at.id if isinstance(at, ast.Name) else "?")
                    yield ".".join(n for n, _f in where), ".".join(reversed(parts)), child
                yield from walk(child, name)
        yield from walk(tree, ())

    def files(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for folder, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
            for name in names:
                at = os.path.relpath(os.path.join(folder, name), base).replace(os.sep, "/")
                if name.endswith(".py") and at not in ("core/state.py", "__main__.py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        yield at, ast.parse(f.read())

    def test_convu_gets_a_source_or_a_private_copy(self):
        """Every call that hands ConVU something to open: ``describe`` and
        ``from_source`` get a source, and a path that goes to ConVU is made in
        the functions of ``ALLOWED``."""
        calls = []
        for at, tree in self.files():
            for where, name, node in self.calls(tree):
                last = name.rpartition(".")[2]
                if name.startswith("embed."):
                    calls.append((at, last))
                    if last in ("describe", "from_source"):
                        said = ast.unparse(node.args[0]) if hasattr(ast, "unparse") else \
                            getattr(node.args[0], "id", "BytesSource")
                        self.assertTrue(said == "source" or said.startswith("BytesSource"), said)
                elif last == "loc_path" and at in {file for file, _f in self.ALLOWED}:
                    parent = where.split(".<")[0]
                    if (at, parent) not in self.ALLOWED:
                        self.shown(at, where, tree, node)
        self.assertEqual({last for _at, last in calls}, {
            "describe", "from_source", "DocumentWorkspace", "DocumentPane", "DocumentHost",
            "compare", "PropertiesBox", "document_rows", "picture_mode", "picture_modes",
            "set_picture_mode"}
            & {last for _at, last in calls})
        self.assertIn(("features/view_edit.py", "describe"), calls)

    def shown(self, at, where, tree, node):
        """A path that is only drawn: it is an argument of ``text.t`` or ``text.error``."""
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) \
                    and call.func.attr in ("t", "error") and any(n is node for n in ast.walk(call)):
                return
        self.fail("%s, %s makes a path" % (at, where))

if __name__ == "__main__":
    unittest.main()

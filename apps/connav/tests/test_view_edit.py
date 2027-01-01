"""Tests of the viewer and the editor (F3, F4 and their others), other programs
and the private copies they get, quick view, the folder tree, the search for a
folder and the history of files. Every test of the screen runs at 80x24 and
again at 160x50. A small Python script stands in for the other program."""
import contextlib
import json
import os
import random
import shutil
import stat
import struct
import sys
import tarfile
import threading
import time
import zipfile
import zlib
from unittest import mock

from connav_support import LIMIT, WINDOWS, Pipe, idle, patient
from console_ui import config, termgfx
from console_ui.dialogs import progress_dialog
from console_ui.editbuf import FileSink
from console_ui import imagefmt
from console_ui.imagefmt import Bitmap, encode_png
from console_ui.widgets import Label
from console_ui.widgets_files import SPECIAL
from console_ui.widgets_window import Window
from screen_support import Screen, core, unittest
from test_fileops import FileCase, typed

from apps.connav import text
from apps.connav.core import engine, jobs, places, programs, state
from apps.connav.features import _outside, usermenu, view_edit
from apps.connav.ui.desk import PaneWindow
from apps.connav.ui.quickview import QuickView, QuickWindow
from apps.connav.ui.tree import FolderSearch, TreePanel
from apps.connav.ui.viewer import DocumentWindow

#: Writes its arguments to a file; then does what its first one says.
PROGRAM = '''
import json, os, sys, time
log, how, args = sys.argv[1], sys.argv[2], sys.argv[3:]
with open(log, "a", encoding="ascii") as f:
    f.write(json.dumps(args) + "\\n")
if how in ("hold", "hold-write"):
    end = time.time() + 30
    while not os.path.exists(log + ".go") and time.time() < end:
        time.sleep(0.01)
if how in ("write", "hold-write"):
    with open(args[-1], "ab") as f:
        f.write(b"+more")
if how == "write-hold":
    with open(args[-1], "ab") as f:
        f.write(b"+more")
    end = time.time() + 30
    while not os.path.exists(log + ".go") and time.time() < end:
        time.sleep(0.01)
sys.exit(3 if how == "fail" else 0)
'''


def png(width=4, height=3):
    """A small picture."""
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + \
            struct.pack(">I", zlib.crc32(name + data) & 0xffffffff)
    rows = b"".join(b"\0" + b"\xff\x20\x20" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2,
                                                              0, 0, 0)) \
        + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def drawn(width, height, colour):
    """A picture with ``colour(x, y)``."""
    return encode_png(Bitmap(width, height, b"".join(
        bytes(colour(x, y)) + b"\xff" for y in range(height) for x in range(width))))


#: One grey block of 8 by 8.
JPEG = bytes.fromhex(
    "ffd8ffdb004300" + "01" * 64 + "ffc0000b080008000801011100ffc4001400" + "01" + "00" * 16
    + "ffc4001410" + "01" + "00" * 16 + "ffda0008010100003f003fffd9")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><path/></svg>\n'
#: The characters that show the quarters of a cell.
QUARTERS = frozenset("\u2596\u2597\u2598\u2599\u259a\u259b\u259c\u259d\u259e\u259f")


class ViewCase(FileCase):
    def setUp(self):
        super().setUp()
        if WINDOWS:                     # no console window for every program of a test
            patch = mock.patch.object(programs.subprocess, "CREATE_NEW_CONSOLE",
                                      programs.subprocess.CREATE_NO_WINDOW)
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("PAGER", "VISUAL", "EDITOR"):
            patch = mock.patch.dict(os.environ)
            patch.start()
            self.addCleanup(patch.stop)
            os.environ.pop(name, None)
        self.file("program.py", data=PROGRAM.encode("ascii"))

    # ---- other programs --------------------------------------------------------------
    def command(self, how="look", more="", log="log"):
        """A command template for the stand-in."""
        return '"%s" "%s" "%s" %s %s' % (sys.executable, self.path("program.py"),
                                         self.path(log), how, more)

    def ran(self, log="log"):
        """The arguments of every run."""
        try:
            with open(self.path(log), encoding="ascii") as f:
                return [json.loads(line) for line in f if line.endswith("\n")]
        except FileNotFoundError:
            return []

    def settings(self, **values):
        self.assertIsNone(state.change_settings(values))

    def external(self, which, how="look", window=False, **kw):
        self.settings(**{which: "external", which + "_command": self.command(how, **kw),
                         which + "_window": window})

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)
        s.app.outside.BEAT = 0.02
        room = s.app.outside.room

        def told():
            try:
                return room()
            except _outside.NoRoom as e:        # no program gets anything to work on
                s.broken = "no private folder: %s" % e
                raise
        s.app.outside.room = told
        return s

    def zip(self, name="z.zip", **members):
        with zipfile.ZipFile(self.path("a", name), "w") as z:
            for member, data in members.items():
                z.writestr(member.replace("__", "."), data)
        return self.path("a", name)

    def member(self, name, archive="z.zip"):
        with zipfile.ZipFile(self.path("a", archive)) as z:
            return z.read(name)

    def private(self):
        """What is in the folder for private copies: every file."""
        base = os.path.join(self.path("conui"), "connav")
        return [os.path.join(at, name) for at, _dirs, names in os.walk(base)
                for name in names if os.path.basename(base) != os.path.basename(at)]

    def folders(self):
        base = os.path.join(self.path("conui"), "connav")
        return [n for n in os.listdir(base) if n.startswith("open-")] \
            if os.path.isdir(base) else []

    # ---- windows ------------------------------------------------------------------------
    def window(self, s):
        self.assertIsInstance(s.app.front, DocumentWindow)
        return s.app.front


def sixels(s):
    """Was a picture sent for the terminal to draw since the last ``play``
    began? It begins with a screen that is drawn whole."""
    return any("\x1bP0;1;0q" in frame.ansi for frame in [s.initial, *s.frames])


class Viewing(ViewCase):
    def test_a_text_file(self):
        self.data(b"first line\nsecond line\n", "a", "one.txt")
        s = self.screen()
        frame = s.play(s.to("one.txt"), "F3")
        self.assertTrue(frame.find("first line"))
        self.assertTrue(frame.find("second line"))
        win = self.window(s)
        self.assertEqual(win.document.state.mode, "source")
        self.assertIsNone(s.pane)
        # the menu bar and the key bar are those of the viewer
        self.assertTrue(frame.find(text.t("menu.doc_search")))
        self.assertIn("4" + text.t("bar.doc.edit"), s.app.hotkeys.text(s.app.cols))
        for key in ("ESCAPE", "F3"):
            s.play(key)
            self.assertIs(s.app.front, s.app.panels, key)
            self.assertEqual(s.cursor(), "one.txt")
            self.assertEqual(len(s.app.desk.wins), 1)
            s.play("F3")
            self.window(s)

    def test_the_keys_of_the_panels_are_off(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F3", "F8", "DELETE", "INSERT", "TAB", "CTRL_U", "SHIFT_F8")
        self.window(s)
        self.assertEqual(sent, [])
        self.assertTrue(self.there("a", "one.txt"))
        s.play("ESCAPE")
        self.assertEqual(s.marked(), [])
        self.assertIs(s.pane, s.left)

    def test_markdown_binary_and_a_picture(self):
        self.data(b"# Heading\n\nsome *text*\n", "a", "m.md")
        self.data(bytes(range(256)) * 8, "a", "m.bin")
        self.data(png(), "a", "m.png")
        s = self.screen()
        frame = s.play(s.to("m.md"), "F3")
        self.assertEqual(self.window(s).document.state.mode, "markdown")
        self.assertTrue(frame.find("Heading"))
        self.assertFalse(frame.find("# Heading"))
        frame = s.play("ESCAPE", s.to("m.bin"), "F3")
        self.assertTrue(self.window(s).document.view.hex)
        self.assertTrue(frame.find("00 01 02 03"))
        s.play("ESCAPE", s.to("m.png"), "F3")
        self.assertTrue(self.window(s).document.image)
        s.play("ESCAPE")

    def test_an_svg_is_a_picture_and_a_text(self):
        """F3 shows the picture, h its text and then its bytes; F4 edits it."""
        try:
            imagefmt.decode(SVG)
        except imagefmt.ImageError as e:
            self.skipTest(str(e))
        self.data(SVG, "a", "m.svg")
        s = self.screen()
        s.play(s.to("m.svg"), "F3")
        s.until(lambda: s.play().find("SVG  80 x 40"))
        for key, mode in (("h", "source"), ("h", "hex"), ("SHIFT_F4", "image")):
            s.play(key)
            self.assertEqual(self.window(s).document.state.mode, mode)
        s.play("ESCAPE")

    def test_an_svg_without_the_module(self):
        self.data(SVG, "a", "m.svg")
        with mock.patch.dict(sys.modules, console_ui_svg=None):
            s = self.screen()
            frame = s.play(s.to("m.svg"), "F3")
            self.assertEqual(self.window(s).document.state.mode, "source")
            self.assertTrue(frame.find("<svg xmlns"))
            self.assertTrue(frame.find("SVG needs the module console-ui-svg"))
            s.play("ESCAPE", "F4")
            s.until(lambda: self.window(s).editing)
            s.play("ESCAPE")

    def test_the_picture_mode(self):
        """The key and the entry of ConVU, and a window in front of the picture."""
        self.addCleanup(termgfx.tell, None)
        termgfx.tell(termgfx.Found(("sixel", "cells"), 256, None))
        config.save({"picture_mode": "half"}, app="convu")
        self.data(png(), "a", "m.png")
        s = self.screen()
        frame = s.play(s.to("m.png"), "F3")
        win = self.window(s)
        self.assertTrue(frame.find("half blocks"))
        s.play("p", "p")
        self.assertEqual(win.document.picture.choice, "braille")
        frame = s.play("p")
        self.assertTrue(frame.find("sixel"))
        s.play()
        self.assertTrue(sixels(s))
        self.assertEqual(config.load(app="convu"), {"picture_mode": "sixel"})
        labels = [item.get("label", "") for item in s.app.items_of("doc_view")]
        self.assertEqual([label.strip() for label in labels if "Picture mode" in label],
                         ["Picture mode: sixel"])
        s.app.desk.add(Window("front", "", Label(0, 0, "in front")))
        self.assertTrue(s.play().find("in front"))
        self.assertIsNot(s.app.front, win)
        self.assertFalse(sixels(s))

    def test_zoom_and_pan_of_a_picture(self):
        """The keys of ConVU are commands of the window."""
        self.data(png(60, 40), "a", "m.png")
        s = self.screen()
        s.play(s.to("m.png"), "F3")
        picture = self.window(s).document.picture
        frame = s.play("+", "=")
        self.assertEqual(picture.zoom, 150)
        self.assertTrue(frame.find("150 %"))
        look = picture.look
        s.play("RIGHT", "DOWN")
        self.assertTrue(picture.look[0] > look[0] and picture.look[1] > look[1])
        s.play("HOME", "PGUP", "0")
        self.assertEqual(picture.zoom, 100)
        s.play("-")
        self.assertEqual(picture.zoom, 75)
        labels = [item.get("label", "").strip() for item in s.app.items_of("doc_view")]
        self.assertTrue({"Zoom in", "Zoom out", "Zoom 100 %"} <= set(labels), labels)
        self.assertFalse([label for label in labels if label.startswith("Picture: ")])

    def test_a_terminal_without_pixels(self):
        """The key steps through the blocks only, and a saved mode that is not
        there does not leave the picture empty."""
        config.save({"picture_mode": "kitty"}, app="convu")
        self.data(png(), "a", "m.png")
        s = self.screen()
        s.play(s.to("m.png"), "F3")
        picture = self.window(s).document.picture
        self.assertEqual((picture.choice, picture.protocol), ("quad", "cells"))
        self.assertEqual(config.load(app="convu"), {"picture_mode": "kitty"})
        seen = []
        for _ in range(3):
            s.play("p")
            seen.append(picture.choice)
        self.assertEqual(seen, ["braille", "half", "quad"])

    def test_the_same_from_an_archive(self):
        self.zip(m__md="# Heading\n\ntext\n", t__txt="plain words\n",
                 b__bin=bytes(range(256)) * 8, p__png=png())
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER")
        for name, mode, seen in (("m.md", "markdown", "Heading"),
                                 ("t.txt", "source", "plain words"),
                                 ("b.bin", "hex", "00 01 02 03"), ("p.png", "image", None)):
            with self.subTest(name):
                frame = s.play(s.to(name), "F3")
                win = self.window(s)
                self.assertTrue(win.document.virtual)
                self.assertEqual(win.document.state.mode, mode)
                if seen:
                    self.assertTrue(frame.find(seen))
                s.play("ESCAPE")
                self.assertEqual(s.cursor(), name)
        self.assertEqual(self.private(), [])

    def test_what_is_no_file(self):
        s = self.screen()
        s.play(s.to("sub"), "F3")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIsNotNone(s.left.size_text("sub"))           # a folder is counted
        s.play(s.to(".."), "F3")
        self.assertIn(text.t("files.nothing"), self.said(s)[-1])
        os.remove(self.path("a", "one.txt"))
        s.play(s.to("one.txt"), "F3")
        self.assertIs(s.app.front, s.app.panels)

    def test_a_file_that_goes_away_gives_a_message(self):
        s = self.screen()
        s.play(s.to("one.txt"))
        s.patient = False
        s.play("F3", lambda s: os.remove(self.path("a", "one.txt")))
        s.patient = True
        s.play()
        self.assertLessEqual(len(s.app.desk.wins), 2)

    def test_the_user_who_went_on_gets_no_window(self):
        s = self.screen()
        s.play(s.to("one.txt"))
        s.run([["F3", "TAB"]], max_ticks=2)         # both are there before the file is
        s.play()
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.t("view.late", name="one.txt"), self.said(s)[-1])

    def test_a_link_that_leads_away_is_asked_about(self):
        eng = self.counting()
        eng.away.add(self.loc("a", "one.txt"))
        s = self.screen()
        s.play(s.to("one.txt"), "F3", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("view.ask.title")))
        self.assertIs(s.app.front, s.app.panels)
        self.assertNotIn((self.loc("a", "one.txt"), True), [
            x for x in eng.looked if x[1] and x[0] not in eng.away])

    def test_after_the_yes_the_file_is_read_through_the_link(self):
        """What is a folder there is no file; and a link whose text cannot be
        read is an error, as nobody could say what the yes is to."""
        self.data(b"far away", "a", "sub", "far.txt")
        eng = self.counting()
        eng.away.add(self.loc("a", "sub"))
        s = self.screen()
        show = lambda *names: lambda s: s.app.post(         # noqa: E731
            s.app.documents.use, "viewer", s.left, self.loc("a", "sub", *names))
        eng.texts[self.loc("a", "sub")] = None
        s.play(show("far.txt"))
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.error("unreadable-link")[:30], self.said(s)[-1])
        del eng.texts[self.loc("a", "sub")]
        s.play(show("deep"), *YES)
        self.assertIs(s.app.front, s.app.panels)
        self.assertIn(text.error("is-a-directory", self.loc("a", "sub", "deep")), self.said(s)[-1])
        s.app._toasts.clear()           # a long path makes it lie over the file
        s.play(show("far.txt"))
        self.assertIsNotNone(s.play().find("far away"), s.frames[-1].text())


class Editing(ViewCase):
    def test_edit_save_and_close(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4")
        win = self.window(s)
        self.assertTrue(win.editing)
        # the characters and the keys of the viewer's commands are text here
        s.play(*"fnw")
        self.assertTrue(win.document.dirty)
        s.play("F2")
        self.assertEqual(self.read("a", "one.txt"), b"fnwtext\n")
        self.assertFalse(win.document.dirty)
        s.play("ESCAPE")
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(s.left.list.current()[1], 8)       # the panel was read again

    def properties(self, s):
        """The rows of the dialog with the properties of the file."""
        box = []

        def look(s):
            box.append({name: value for name, _label, value in s.app.properties.box.rows})

        s.play(lambda s: s.app.run_action("doc.info"),
               s.when(lambda: s.app.properties.box is not None), look, "ESCAPE")
        return box[0]

    def test_the_properties_name_the_file_and_not_its_copy(self):
        self.data(b"text\n", "a", "one.txt")
        self.zip(t__txt="plain\n")
        s = self.screen(size=(200, 50))
        for keys, at in (((s.to("one.txt"),), self.path("a", "one.txt")),
                         ((s.to("z.zip"), "ENTER", s.to("t.txt")),
                          self.path("a", "z.zip") + "!/t.txt")):
            for key in ("F3", "F4"):
                s.play(*keys, key)
                keys = ()
                win = self.window(s)
                self.assertEqual(win.copy is not None, key == "F4")
                rows = self.properties(s)
                self.assertEqual(rows["path"], at)
                self.assertTrue(rows["size"] and rows["modified"] and rows["doc.encoding"])
                self.assertNotIn("open-", " ".join(rows.values()))
                s.play("ESCAPE")
        # after a save under another name it is the new place
        s = self.screen(size=(200, 50))
        s.play(s.to("one.txt"), "F4", "x")
        win = self.window(s)
        win.location = self.loc("b", "two.txt")
        rows = self.properties(s)
        self.assertEqual(rows["path"], self.path("b", "two.txt"))
        # that is not there yet: what is said is about the text
        self.assertNotIn("size", rows)
        self.assertEqual(rows["doc.memory"], "6 B")

    def test_an_error_about_the_copy_does_not_name_its_path(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4", "x")

        def close(sink):
            raise OSError(28, "No space left on device", sink.path)
        with mock.patch.object(FileSink, "close", close):
            s.play("F2")
        self.assertIn("No space left on device", self.said(s))
        self.assertNotIn("open-", " ".join(self.said(s)) + s.frames[-1].text())
        self.assertEqual(self.read("a", "one.txt"), b"text\n")
        self.assertTrue(self.window(s).dirty)

    def test_changes_are_asked_about(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4", "x", "F3", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find("Unsaved changes in one.txt"))
        self.assertTrue(self.window(s).dirty)
        s.play("F3", "UP", "ENTER")                     # Discard
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(self.read("a", "one.txt"), b"text\n")
        s.play("F4", "y", "F3", "UP", "UP", "ENTER")    # Save
        self.assertEqual(self.said(s), [])
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(self.read("a", "one.txt"), b"ytext\n")

    def test_f4_in_the_viewer_and_back(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "F4")
        win = self.window(s)
        self.assertTrue(win.editing)
        s.play("F6")
        self.assertFalse(win.editing)

    def test_the_clipboard_and_tab_in_the_editor(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4", "CTRL_A", "CTRL_C", "END", "CTRL_V", "F2")
        self.assertEqual(self.read("a", "one.txt").count(b"text"), 2)
        s.play("CTRL_Z", "CTRL_Z", "TAB", "F2")
        self.assertNotEqual(self.read("a", "one.txt"), b"text\n")
        self.window(s)

    def test_shift_f4_makes_a_file(self):
        s = self.screen()
        s.play("SHIFT_F4", *list("made.txt") + ["ENTER"])
        win = self.window(s)
        self.assertTrue(win.editing)
        self.assertFalse(self.there("a", "made.txt"))
        s.play(*list("hello") + ["F2"])
        self.assertEqual(self.read("a", "made.txt"), b"hello")
        s.play("ESCAPE")
        self.assertIn("made.txt", s.names(s.left))
        # a file that is there is opened, not emptied
        s.play("SHIFT_F4", *list("made.txt") + ["ENTER"])
        self.assertTrue(self.window(s).editing)
        self.assertEqual(self.read("a", "made.txt"), b"hello")
        s.play("ESCAPE")

    def test_a_member_is_sent_back_at_every_save(self):
        self.zip(t__txt="plain\n", other__txt="other\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        win = self.window(s)
        self.assertTrue(win.editing)
        self.assertEqual(len(self.private()), 1)
        s.play("1", "F2")
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.member("t.txt"), b"1plain\n")
        s.play("2", "F2")
        self.assertEqual(self.member("t.txt"), b"12plain\n")
        self.assertEqual(self.member("other.txt"), b"other\n")
        s.play("ESCAPE")
        self.assertEqual(self.private(), [])
        self.assertEqual(s.cursor(), "t.txt")

    def test_the_reason_a_quiet_job_gives(self):
        """That of its first error, whatever it left out or remarked before."""
        s = self.screen()
        jobs_, lines = s.app.board.jobs, [
            jobs.LogLine("skipped", "p", 0, "", "left-out", 0),
            jobs.LogLine("attrs", "p", 0, "", "note", 1),
            jobs.LogLine("busy", "p", 0, "", "error", 2),
            jobs.LogLine("io", "p", 0, "", "error", 3)]
        ended = mock.Mock(ended=True, error=None, errors=2, skipped=1)
        with mock.patch.object(jobs_, "submit", return_value=9), \
                mock.patch.object(jobs_, "wait", return_value=ended), \
                mock.patch.object(jobs_, "results", return_value=None), \
                mock.patch.object(jobs_, "forget"), \
                mock.patch.object(jobs_, "log", lambda id, start=0: lines[start:]):
            self.assertEqual(s.app.outside.quiet(1, "delete", ["p"], ()), ("busy", []))
            ended.errors, lines[2:] = 0, []
            self.assertEqual(s.app.outside.quiet(1, "delete", ["p"], ()), (None, []))
            # a link on the way that is another one by now
            lines.append(jobs.LogLine("network-link", "p", 0, "", "left-out", 2, ("l", "t")))
            self.assertEqual(s.app.outside.quiet(1, "delete", ["p"], ()), ("network-link", []))

    def _held(self):
        """Another program (a virus scanner) opens the file just before the
        editor puts the new one in its place, and has it for a moment."""
        real = FileSink.close

        def close(sink):
            f = open(sink.path, "rb")
            self.addCleanup(f.close)
            threading.Timer(0.2, f.close).start()
            patch.stop()
            return real(sink)
        patch = mock.patch.object(FileSink, "close", close)
        patch.start()

    def test_a_save_of_a_file_another_program_has_for_a_moment(self):
        self.zip(t__txt="plain\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        self._held()
        s.play("1", "F2")
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.member("t.txt"), b"1plain\n")
        s.play("ESCAPE")
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4", "y")
        self._held()
        s.play("F3", "UP", "UP", "ENTER")                   # Save
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(self.read("a", "one.txt"), b"ytext\n")

    def test_f4_in_the_viewer_of_a_member(self):
        self.zip(t__txt="plain\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F3", "F4")
        win = self.window(s)
        self.assertTrue(win.editing)
        self.assertEqual(len(s.app.desk.wins), 2)
        s.play("x", "F2", "ESCAPE")
        self.assertEqual(self.member("t.txt"), b"xplain\n")

    def test_the_file_changed_on_disk(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F4", "x")
        self.data(b"from outside, longer\n", "a", "one.txt")
        s.play("F2", s.shot, "ESCAPE")
        self.assertTrue(s.app.overlay is None)
        self.assertEqual(self.read("a", "one.txt"), b"from outside, longer\n")
        self.assertTrue(self.window(s).dirty)

    def test_quitting_with_changes_asks(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        gone = []
        s.app.quit_hooks.append(lambda app: gone.append(1) or False)

        s.play(s.to("one.txt"), "F4", "x", "F10", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find("Unsaved changes in one.txt"))
        self.window(s)
        self.assertEqual(gone, [])
        s.play("F10", "UP", "UP", "ENTER")
        self.assertEqual(self.read("a", "one.txt"), b"xtext\n")
        self.assertEqual(gone, [1])


YES = ("LEFT", "ENTER")                 # No is the default


def asked(s):
    """A step: a dialog is open."""
    return s.when(lambda: s.app.overlay is not None)


class Outside(ViewCase):
    """Other programs."""

    NAME = "a b & %PATH% 'x' $HOME ^;(1).txt" if WINDOWS else \
        "a b & %PATH% 'x' \"y\" $HOME `id` \\ *;(1).txt"

    def test_the_four_combinations(self):
        for view, edit in ((0, 0), (0, 1), (1, 0), (1, 1)):
            with self.subTest(view=view, edit=edit):
                for log in ("view", "edit"):
                    if self.there(log):
                        os.remove(self.path(log))
                self.settings(viewer="external" if view else "builtin",
                              editor="external" if edit else "builtin",
                              viewer_command=self.command(log="view"),
                              editor_command=self.command(log="edit"),
                              viewer_window=False, editor_window=False)
                s = self.screen()
                want = [[self.path("a", "one.txt")]]
                for key, log, outside in (("F3", "view", view), ("ALT_F3", "view", not view),
                                          ("F4", "edit", edit), ("ALT_F4", "edit", not edit)):
                    s.play(s.to("one.txt"), key)
                    if outside:
                        self.assertIs(s.app.front, s.app.panels, key)
                        self.assertEqual(self.ran(log), want, key)
                    else:
                        self.assertEqual(self.window(s).editing, log == "edit", key)
                        s.play("ESCAPE")
                        self.assertIs(s.app.front, s.app.panels, key)

    @contextlib.contextmanager
    def looked_up(self, s, name="find", of=programs):
        """``name`` of ``of`` waits for the event that comes from here."""
        gate, real = threading.Event(), getattr(of, name)

        def look(*args):
            gate.wait(30)
            return real(*args)
        with mock.patch.object(of, name, look):
            s.patient = False
            try:
                yield gate
            finally:
                gate.set()
                s.until(lambda: not s.app.working)
                s.patient = True

    def test_what_is_typed_before_a_program_has_the_terminal(self):
        """No key acts on a row while the program is looked up, and no click.
        The program begins: they are dropped."""
        self.external("editor", window=False)
        for name in ("find", "check"):          # the first look, and the last one
            with self.subTest(name):
                s = self.screen()
                s.app.run_external = lambda argv: ran.append(argv) or 0
                ran = []
                s.play(s.to("one.txt"))
                was = s.names(s.left), s.cursor(s.left)
                with self.looked_up(s, name) as gate:
                    s.play("F4")
                    s.play("DOWN", "INSERT", "F8", "x", ("PASTE", "y"),
                           ("MOUSE_DOWN", 5, 5, 0), ("MOUSE_WHEEL_DOWN", 5, 5, 0))
                    self.assertIsNone(s.app.overlay)
                    self.assertEqual(s.cursor(s.left), was[1])
                    self.assertEqual(ran, [])
                    gate.set()
                    s.until(lambda: ran)
                s.play()
                self.assertEqual((s.names(s.left), s.cursor(s.left)), was)
                self.assertEqual(s.marked(s.left), [])
                self.assertTrue(s.app.command_empty())
                s.play("DOWN")                  # and then they are for the panels again
                self.assertNotEqual(s.cursor(s.left), was[1])

    def test_what_was_read_and_waits_when_a_program_begins(self):
        """Keys the loop has not come to yet are dropped too; a new size of the
        terminal is not."""
        s = self.screen()
        out, start = s.app.outside, _outside._Start("editor")
        out._starts.append(start)
        self.assertTrue(out.hold("a"))
        s.app._pending.extend(["b", ("RESIZE", 90, 30), ("PASTE", "c")])
        self.assertFalse(out.begins(start, True))
        self.assertEqual((list(s.app._pending), out._typed, out._starts), ([("RESIZE", 90, 30)], [], []))
        s.play()

    def test_what_was_typed_when_no_program_begins(self):
        """It goes to the panels after all, in its order."""
        self.settings(editor="external", editor_command="nothing-of-this-name {file}",
                      editor_window=False)
        s = self.screen()
        s.play(s.to("one.txt"))
        with self.looked_up(s) as gate:
            s.play("F4")
            s.play("a", "b", ("PASTE", "cd"), ("RESIZE", 90, 30))
            self.assertTrue(s.app.command_empty())
            self.assertEqual((s.app.screen.cols, s.app.screen.rows), (90, 30))
            # (in one run of the loop: the end of a run forgets what waits)
            s.play(lambda _s: gate.set(), s.when(lambda: not s.app.command_empty()))
        s.play()
        self.assertIn(text.t("outside.missing", name="nothing-of-this-name"), self.said(s))
        self.assertTrue(s.frames[-1].find("abcd"))

    def test_escape_gives_the_start_up(self):
        self.external("editor", window=False)
        for name in ("find", "check"):
            with self.subTest(name):
                s = self.screen()
                s.app.run_external = mock.Mock(side_effect=AssertionError)
                s.play(s.to("one.txt"))
                with self.looked_up(s, name) as gate:
                    s.play("F4")
                    s.play("x", "ESCAPE")
                    s.play("DOWN")              # this one is for the panel
                    self.assertNotEqual(s.cursor(s.left), "one.txt")
                    gate.set()
                s.play()
                s.app.run_external.assert_not_called()
                self.assertTrue(s.app.command_empty())
                self.assertTrue([one for one in self.said(s)
                                 if one.endswith(text.t("outside.given_up", name=""))])

    #: What takes time when a file comes out of an archive: its first bytes, and
    #: the copy.
    TAKEN_OUT = ((view_edit, "first_bytes"), (_outside.Outside, "_made_it"))

    def in_zip(self):
        self.zip(t__txt="plain\n", u__txt="other\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"))
        return s

    def test_what_is_typed_while_a_file_is_taken_out_of_an_archive(self):
        """It goes to no panel, and it is dropped when the file is open, or when
        the program begins."""
        for key, ways in (("F3", self.TAKEN_OUT[:1]), ("F4", self.TAKEN_OUT)):
            for of, name in ways:
                with self.subTest(key=key, name=name):
                    s = self.in_zip()
                    with self.looked_up(s, name, of) as gate:
                        s.play(key)
                        s.play("DOWN", "INSERT", "F8", "x", ("MOUSE_WHEEL_DOWN", 5, 5, 0))
                        self.assertIsNone(s.app.overlay)
                        self.assertEqual((s.cursor(s.left), s.marked(s.left)), ("t.txt", []))
                        gate.set()
                        s.until(lambda: s.app.front is not s.app.panels)
                    s.play()
                    self.assertEqual((s.app.outside._starts, s.app.outside._typed), ([], []))
                    self.assertFalse(self.window(s).dirty)
                    self.assertEqual((s.cursor(s.left), s.marked(s.left)), ("t.txt", []))
                    self.assertTrue(s.app.command_empty())
        self.external("editor", window=False)
        s = self.in_zip()
        s.app.run_external = lambda argv: ran.append(argv) or 0
        ran = []
        with self.looked_up(s, "_made_it", _outside.Outside) as gate:
            s.play("F4")
            s.play("DOWN", "x")
            gate.set()
            s.until(lambda: ran)
        s.play()
        self.assertEqual(s.cursor(s.left), "t.txt")
        self.assertTrue(s.app.command_empty())

    def test_what_was_typed_when_a_file_does_not_come_out(self):
        """It goes to the panel after all."""
        s = self.in_zip()
        no = mock.Mock(side_effect=_outside.NoRoom("full"))
        with mock.patch.object(_outside.Outside, "_made_it", lambda *_args: no()), \
                self.looked_up(s, "_made_it", _outside.Outside) as gate:
            s.play("F4")
            s.play("INSERT")
            self.assertEqual((s.cursor(s.left), s.marked(s.left)), ("t.txt", []))
            # (in one run of the loop: the end of a run forgets what waits)
            s.play(lambda _s: gate.set(), s.when(lambda: s.marked(s.left)))
        self.assertEqual((s.cursor(s.left), s.marked(s.left)), ("u.txt", ["t.txt"]))
        self.assertIn(text.t("outside.no_room", why="full"), self.said(s))
        self.assertIs(s.app.front, s.app.panels)

    def test_escape_leaves_the_file_in_the_archive(self):
        for of, name in self.TAKEN_OUT:
            with self.subTest(name):
                s = self.in_zip()
                with self.looked_up(s, name, of) as gate:
                    s.play("F4")
                    s.play("x", "ESCAPE")
                    s.play("DOWN")              # this one is for the panel
                    self.assertEqual(s.cursor(s.left), "u.txt")
                    gate.set()
                s.play()
                self.assertIs(s.app.front, s.app.panels)
                self.assertTrue(s.app.command_empty())
                self.assertIn(text.t("view.given_up", name="t.txt"), self.said(s))
                s.until(lambda: not s.app.outside.copies)

    def test_the_job_that_takes_a_file_out(self):
        """Escape ends it. In the background it holds no key any more."""
        s = self.screen()
        out, board = s.app.outside, s.app.board
        with mock.patch.object(board, "cancel") as cancel:
            start = out.holds("given up")
            board.front = start.entry = mock.Mock(over=False, hushed=False)
            self.assertTrue(out.hold("a"))
            self.assertTrue(out.hold("ESCAPE"))
            cancel.assert_called_once_with(start.entry)
            self.assertTrue(start.over and start.entry.hushed)
            start = out.holds("given up")
            board.front = start.entry = mock.Mock(over=False)
            self.assertTrue(out.hold("a"))
            board.front = None
            self.assertTrue(out.hold("b"))
            self.assertEqual((list(s.app._pending), out._starts), (["a", "b"], []))
            s.app._pending.clear()
            self.assertFalse(out.hold("c"))
            self.assertFalse(out.begins(start, True))

    def test_a_dialog_gets_its_keys_all_the_same(self):
        self.external("editor", window=False)
        s = self.screen()
        s.app.run_external = lambda argv: ran.append(argv) or 0
        ran, said = [], []
        s.play(s.to("one.txt"))
        with self.looked_up(s) as gate:
            s.play("F4")
            s.play(lambda s: s.app.post(lambda: said.append(s.app.ask_yes("title", "said"))),
                   s.when(lambda: s.app.overlay is not None),
                   lambda _s: time.sleep(s.app.SETTLE + 0.05), "LEFT", "ENTER")
            self.assertEqual((said, ran), ([True], []))
            # one that does not wait for its answer, too
            s.play(lambda s: progress_dialog(s.app, "works", on_cancel=lambda *_a: said.append("over")),
                   "ESCAPE")
            self.assertEqual((said, ran), ([True, "over"], []))
            self.assertEqual(len(s.app.outside._starts), 1)
            gate.set()
            s.until(lambda: ran)

    def test_a_name_is_one_unchanged_argument(self):
        self.data(b"x", "a", self.NAME)
        self.data(b"x", "a", "-rf.txt")
        self.data(b"x", "a", "{line}{file}.txt")
        for window in (False, True):
            with self.subTest(window=window):
                log = "log%d" % window
                self.external("editor", window=window, log=log)
                s = self.screen()
                for n, name in enumerate((self.NAME, "-rf.txt", "{line}{file}.txt"), 1):
                    s.play(s.to(name), "F4")
                    s.until(lambda: len(self.ran(log)) == n)
                    self.assertEqual(self.ran(log)[-1], [self.path("a", name)])

    def test_the_place_and_the_line(self):
        self.data(b"line\n" * 500, "a", "one.txt")
        self.external("editor", more="+{line} --file={file} end")
        s = self.screen()
        s.play(s.to("one.txt"), "F3")
        first = self.window(s).line()
        s.play("PGDN", "PGDN")
        line = self.window(s).line()
        self.assertEqual(first, 1)
        self.assertGreater(line, 20)
        s.play("F4")
        # the built-in viewer stays, and its F4 is the other program
        self.assertFalse(self.window(s).editing)
        self.assertEqual(self.ran(), [["+%d" % line, "--file=" + self.path("a", "one.txt"),
                                       "end"]])
        s.play("ALT_F4")
        self.assertTrue(self.window(s).editing)

    def test_the_viewer_reads_what_the_editor_wrote(self):
        self.data(b"text\n", "a", "one.txt")
        self.external("editor", "write")
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "F4", asked(s), s.shot, *YES)
        self.assertTrue(s.shots[0].find(text.t("view.changed.title")))
        self.assertEqual(self.read("a", "one.txt"), b"text\n+more")
        self.assertTrue(s.play().find("+more"))
        self.assertFalse(self.window(s).released)
        s.play("ESCAPE")
        self.assertEqual(s.left.list.current()[1], 10)

    def test_a_program_with_a_window_runs_beside(self):
        self.data(b"text\n", "a", "one.txt")
        self.external("editor", "hold-write", window=True)
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "F4")
        s.until(lambda: self.ran())
        win = self.window(s)
        self.assertTrue(win.released)
        s.play("DOWN")                          # ConNAV goes on
        s.app.outside.HANDED = 0
        self.data(b"", "log.go")
        s.play(asked(s), "ENTER")               # No
        self.assertFalse(s.play().find("+more"))
        s.until(lambda: not s.app.outside.runs)
        s.until(lambda: s.app.outside._timer is None)
        s.play("ESCAPE")
        s.until(lambda: s.left.list.current()[1] == 10)     # the panel was read again

    def test_no_is_no_when_the_program_ends_later(self):
        """The file is seen to change while the program runs; its end, after
        the answer or while the question is open, reads nothing again."""
        for end in ("after", "before"):
            with self.subTest(end=end):
                self.data(b"text\n", "a", "one.txt")
                self.external("editor", "write-hold", window=True, log=end)
                s = self.screen()
                s.app.outside.HANDED = 0
                go = lambda s, end=end: self.data(b"", end + ".go")  # noqa: E731
                over = s.when(lambda s=s: s.app.outside.runs[0].proc.poll() is not None)
                late = [go, over] + [s.when(self.beats(s, 5))]
                s.play(s.to("one.txt"), "F3", "F4", asked(s),
                       *(late + ["ENTER"] if end == "before" else ["ENTER"]))
                go(s)
                s.until(lambda: not s.app.outside.runs)
                self.assertFalse(s.play().find("+more"))
                self.assertTrue(self.window(s).kept)
                s.play("ESCAPE", "F3")
                self.assertTrue(s.play().find("+more"))
        # and after a yes the window is as any other
        self.data(b"text\n", "a", "one.txt")
        self.external("editor", "write")
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "F4", asked(s), *YES)
        self.assertTrue(s.play().find("+more"))
        self.assertFalse(self.window(s).kept or self.window(s).released)

    def beats(self, s, count):
        """True once ``s`` has looked at its programs ``count`` times more."""
        left, real = [count], s.app.outside._beat

        def beat():
            left[0] -= 1
            return real()

        def true():
            if left[0] == count:
                left[0] -= 1
                s.app.outside._timer.cancel()
                s.app.outside._timer = s.app.call_every(s.app.outside.BEAT, beat)
            return left[0] <= 0 or not s.app.outside.runs
        return true

    @staticmethod
    def at_the_end(s):
        """ConNAV looks at a file only when its program has ended: else the
        question may come between its last byte and its end, and says less."""
        out, beat = s.app.outside, s.app.outside._beat
        out._beat = lambda: None if any(
            r.proc is not None and r.proc.poll() is None for r in out.runs) else beat()

    def test_a_member_is_sent_back_after_the_question(self):
        for window in (False, True):
            for answer in (YES, ("ENTER",)):
                with self.subTest(window=window, answer=answer):
                    self.zip(t__txt="plain\n", o__txt="other\n")
                    self.external("editor", "write", window=window)
                    s = self.screen()
                    s.app.outside.HANDED = 0
                    self.at_the_end(s)
                    s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4", asked(s), s.shot, *answer)
                    s.until(lambda: not s.app.outside.runs)
                    self.assertTrue(s.shots[0].find(text.t("outside.back.title")))
                    self.assertTrue(s.shots[0].find(text.t("outside.back.final")))
                    self.assertEqual(self.member("t.txt"),
                                     b"plain\n+more" if answer is YES else b"plain\n")
                    self.assertEqual(self.member("o.txt"), b"other\n")
                    s.until(lambda: not s.app.outside.copies)
                    self.assertEqual(self.private(), [])
                    s.app.close()
                    self.assertEqual(self.folders(), [])

    @unittest.skipUnless(WINDOWS, "elsewhere such a link needs a server")
    def test_a_member_behind_a_link_that_leads_away(self):
        """On the disk: the copy is made, compared and sent back by the link
        the user said yes to, and not by another one."""
        for name in ("one", "two"):
            self.zip(t__txt="plain\n")
            self.folder(name)
            os.replace(self.path("a", "z.zip"), self.path(name, "z.zip"))
        leads = "\\\\.\\GLOBALROOT\\??\\"

        def member(name):
            with zipfile.ZipFile(self.path(name, "z.zip")) as z:
                return z.read("t.txt")
        if not self.link(leads + self.path("one"), os.path.join("a", "far"), True):
            self.skipTest("no symbolic links here")
        self.external("editor", "write")
        s = self.screen()
        s.app.outside.HANDED = 0
        self.at_the_end(s)
        s.play(s.to("far"), "ENTER", asked(s), *YES)
        sums, real = [], s.app.outside.quiet

        def quiet(seconds, kind, *args, **kw):
            got = real(seconds, kind, *args, **kw)
            sums.extend([len(got[1])] * (kind == "checksum"))
            return got
        s.app.outside.quiet = quiet
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4", asked(s), *YES)
        s.until(lambda: not s.app.outside.runs)
        self.assertEqual((member("one"), member("two")), (b"plain\n+more", b"plain\n"))
        self.assertEqual(sums[0], 2)            # that of the copy and that of the member

        def anew(_s):
            os.rmdir(self.path("a", "far"))
            self.link(leads + self.path("two"), os.path.join("a", "far"), True)
        s.play(s.to("t.txt"), "F4", asked(s), anew, *YES)
        s.until(lambda: not s.app.outside.runs)
        self.assertEqual((member("one"), member("two")), (b"plain\n+more", b"plain\n"))
        self.assertTrue([c for c in s.app.outside.copies if c.unsent])

    def test_a_member_that_is_unchanged_is_not_sent_back(self):
        for window in (False, True):
            for how in ("look", "fail"):
                with self.subTest(window=window, how=how):
                    self.zip(t__txt="plain\n")
                    self.external("editor", how, window=window)
                    s = self.screen()
                    s.app.outside.HANDED = 0
                    sent = self.submitted(s)
                    s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
                    s.until(lambda: not s.app.outside.copies and self.ran())
                    # one copy, out of the archive
                    self.assertEqual([[core.loc_scheme(at) for at in x[1]] for x in sent
                                      if x[0] == "copy"], [["zip"]])
                    self.assertEqual(self.private(), [])

    def test_only_the_bytes_count(self):
        """A program that wrote the same bytes again changed nothing."""
        self.zip(t__txt="plain\n")
        self.external("editor", "hold", window=True)
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran())
        copy = self.ran()[0][-1]
        self.assertEqual(os.path.basename(copy), "t.txt")
        run = s.app.outside.runs[0]
        with mock.patch.object(s.app, "ask_yes", return_value=False) as ask:
            with open(copy, "wb") as f:
                f.write(b"plain\n")
            os.utime(copy, ns=(10 ** 18, 10 ** 18))
            s.until(lambda: run.facts[1] == 10 ** 18 and not run.busy)
        ask.assert_not_called()
        self.data(b"", "log.go")
        s.app.outside.HANDED = 0
        s.until(lambda: not s.app.outside.copies)
        self.assertEqual(self.member("t.txt"), b"plain\n")

    def test_a_no_is_for_these_bytes(self):
        """What the user did not want in the archive is not asked about again
        until it is something else."""
        self.zip(t__txt="plain\n")
        self.external("editor", window=True)
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran() and s.app.outside.runs and s.app.outside.runs[0].handed)
        path, run = self.ran()[0][-1], s.app.outside.runs[0]
        with open(path, "ab") as f:
            f.write(b"one")
        s.play(asked(s), "ENTER")                       # No
        s.until(lambda: not run.busy)
        with mock.patch.object(s.app, "ask_yes", return_value=False) as ask:
            os.utime(path, ns=(10 ** 18, 10 ** 18))
            s.until(lambda: run.facts[1] == 10 ** 18 and not run.busy)
            ask.assert_not_called()
            with open(path, "ab") as f:
                f.write(b"two")
            s.until(lambda: ask.called)
        self.assertEqual(self.member("t.txt"), b"plain\n")

    def test_a_program_that_hands_the_file_over(self):
        """It ends at once, and the file is written much later."""
        self.zip(t__txt="plain\n")
        self.external("editor", window=True)
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran() and s.app.outside.runs and s.app.outside.runs[0].handed)
        copy = self.ran()[0][-1]
        with open(copy, "ab") as f:
            f.write(b"late")
        s.play(asked(s), s.shot, *YES)
        self.assertFalse(s.shots[0].find(text.t("outside.back.final")))
        self.assertEqual(self.member("t.txt"), b"plain\nlate")
        self.assertTrue(os.path.exists(copy))           # there may be more
        # quitting says what is open; the copy goes with ConNAV
        gone = []
        s.app.quit_hooks.append(lambda app: gone.append(1) or False)
        s.play(lambda s: s.app.post(s.app.leave), asked(s), s.shot, "ESCAPE")
        self.assertTrue(s.shots[1].find("t.txt"))
        self.assertEqual(gone, [])
        s.app.close()
        self.assertEqual(self.folders(), [])

    def test_the_member_changed_meanwhile(self):
        self.zip(t__txt="plain\n")
        self.external("editor", "hold-write", window=True)
        s = self.screen()
        s.app.outside.HANDED = 0
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran())
        self.zip(t__txt="of somebody else\n")
        self.data(b"", "log.go")
        s.play(asked(s), s.shot, "ENTER")
        self.assertTrue(s.shots[0].find("also in its archive"))
        self.assertEqual(self.member("t.txt"), b"of somebody else\n")

    def test_what_cannot_be_sent_back_stays(self):
        self.zip(t__txt="plain\n")
        self.external("editor", "hold-write", window=True)
        s = self.screen()
        s.app.outside.HANDED = 0
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran())
        copy = self.ran()[0][-1]
        self.data(b"", "log.go")

        def spoil(_screen):
            self.data(b"this is no archive any more", "a", "z.zip")
        s.play(asked(s), spoil, *YES)
        s.until(lambda: any(c.unsent for c in s.app.outside.copies))
        self.assertIn(text.t("outside.unsent", name="t.txt", path=copy), self.said(s))
        with open(copy, "rb") as f:
            self.assertEqual(f.read(), b"plain\n+more")
        s.play(lambda s: s.app.post(s.app.leave), asked(s), s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find("t.txt"))
        self.assertTrue(os.path.exists(copy))

    def test_an_archive_that_cannot_be_read_any_more(self):
        self.zip(t__txt="plain\n")
        self.external("editor", "hold-write", window=True)
        s = self.screen()
        s.app.outside.HANDED = 0
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran())
        copy = self.ran()[0][-1]
        self.data(b"this is no archive any more", "a", "z.zip")
        self.data(b"", "log.go")
        s.until(lambda: any(c.unsent for c in s.app.outside.copies))
        self.assertIn(text.t("outside.unsent", name="t.txt", path=copy), self.said(s))
        self.assertTrue(os.path.exists(copy))

    def test_a_new_member(self):
        self.zip(t__txt="plain\n")
        self.external("editor", "write")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", "SHIFT_F4", *list("new.txt") + ["ENTER", asked(s)] +
               list(YES))
        self.assertEqual(self.member("new.txt"), b"+more")
        self.assertEqual(self.member("t.txt"), b"plain\n")

    def test_a_program_that_is_not_there(self):
        for window in (False, True):
            for command in ("connav-no-such-program", '"unclosed', self.path("nothing.exe")):
                with self.subTest(window=window, command=command):
                    self.zip(t__txt="plain\n")
                    self.settings(editor="external", editor_command=command,
                                  editor_window=window)
                    s = self.screen()
                    s.play(s.to("one.txt"), "F4")
                    self.assertTrue(self.said(s))
                    self.assertIs(s.app.front, s.app.panels)
                    before = len(self.said(s))
                    s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
                    self.assertGreaterEqual(len(self.said(s)), before)
                    s.until(lambda: not s.app.outside.copies)
                    self.assertEqual(self.private(), [])

    def test_a_file_a_job_works_on(self):
        self.big("a", "big.bin")
        self.external("editor")
        s = self.screen()
        self.slow(s)
        s.busy = True
        s.play(s.to("big.bin"), "F6", "ENTER", s.when(lambda: s.app.board.running()))
        s.play(lambda s: s.app.documents.use("editor", s.left, self.loc("b", "big.bin")))
        s.play(lambda s: s.app.outside.run(self.loc("a", "big.bin"), self.command(), False))
        self.assertIn(text.t("outside.job", name="big.bin"), self.said(s))
        self.assertEqual(self.ran(), [])

    def test_a_job_that_begins_while_the_program_is_looked_for(self):
        self.external("editor")
        s = self.screen()
        answers = [False, True]
        with mock.patch.object(s.app.board, "touching", lambda at: answers.pop(0)):
            s.play(s.to("one.txt"), "F4")
        self.assertEqual((answers, self.ran()), ([], []))
        self.assertIn(text.t("outside.job", name="one.txt"), self.said(s))

    def test_a_member_of_an_archive_that_takes_nothing(self):
        with tarfile.open(self.path("a", "t.tar"), "w") as t:
            t.add(self.path("a", "one.txt"), "one.txt")
        for which in ("builtin", "external"):
            with self.subTest(which):
                self.settings(editor=which, editor_command=self.command())
                s = self.screen()
                s.play(s.to("t.tar"), "ENTER", s.to("one.txt"), "F4")
                self.assertIn(text.t("error.archive-fixed"), self.said(s)[-1])
                self.assertIs(s.app.front, s.app.panels)
                s.play("F3")                            # it can be read
                self.assertIsInstance(s.app.front, DocumentWindow)
        self.assertEqual(self.ran(), [])

    #: The links of ``linked`` and their texts.
    HELD = {"near.txt": "one.txt", "far.txt": "../b/other.txt"}

    def linked(self):
        """``t.tar`` and ``z.zip`` in ``a``, each with a file and two links:
        to that file, and to one outside of the archive."""
        links = tuple(self.HELD.items())
        with tarfile.open(self.path("a", "t.tar"), "w") as t:
            t.add(self.path("a", "one.txt"), "one.txt")
            for name, target in links:
                member = tarfile.TarInfo(name)
                member.type, member.linkname = tarfile.SYMTYPE, target
                t.addfile(member)
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("one.txt", "plain words\n")
            for name, target in links:
                member = zipfile.ZipInfo(name)
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(member, target)

    def test_what_a_link_in_an_archive_says_is_safe_to_draw(self):
        s = self.screen()
        for held, want in (("x\x1b[31m\u202ey", text.shown("x\x1b[31m\u202ey")), (None, "?"), ("", "")):
            with self.subTest(held=held):
                s.app._toasts.clear()
                s.app.say_link("n\x1b", held)
                self.assertEqual(self.said(s), [
                    text.t("view.link", name=text.shown("n\x1b"), target=want)])

    def test_a_link_in_an_archive_is_not_opened(self):
        self.linked()
        eng = self.counting()
        said = text.t("view.link", name="{}", target="{}")
        for how in ("builtin", "external"):
            for archive in ("t.tar", "z.zip"):
                self.settings(viewer=how, editor=how, viewer_command=self.command(),
                              editor_command=self.command(),
                              associations=[{"mask": "far.*", "enter": self.command()}])
                s = self.screen(core.loc_archive(self.loc("a", archive), archive[2:]),
                                self.loc("b"))
                self.assertIn("near.txt", s.names())
                s.app.openers.append(lambda *a: self.fail("opened"))
                sent = self.submitted(s)
                with mock.patch.object(programs, "open_system") as opened, \
                        mock.patch.object(engine, "EngineSource") as made:
                    for name in ("near.txt", "far.txt"):
                        for key in ("F3", "F4", "ALT_F3", "ALT_F4", "SHIFT_ENTER", "ENTER"):
                            with self.subTest(how=how, archive=archive, name=name, key=key):
                                s.app._toasts.clear()
                                s.play(s.to(name), key)
                                want = said.format(name, "")
                                if key == "ENTER" and name == "far.txt":
                                    # looked for in the archive and nowhere else
                                    want = text.error("not-found", core.loc_join(
                                        s.pane.location, name))
                                self.assertEqual(len(self.said(s)), 1)
                                self.assertIn(want.split(":")[0], self.said(s)[0])
                                if "not opened" in want:
                                    self.assertIn(self.HELD[name], self.said(s)[0])
                                self.assertIs(s.app.front, s.app.panels)
                    s.play("CTRL_Q")
                    view = s.app.panels.covering
                    s.until(lambda: view.location is not None and len(view._lines) == 2)
                    self.assertEqual(view._lines, [
                        text.t("quick.link.member"),
                        text.t("quick.link.text", target=self.HELD["far.txt"])])
                    opened.assert_not_called()
                    made.assert_not_called()
                self.assertEqual((sent, self.ran(), self.private()), ([], [], []))
        self.assertFalse([at for at, _follow in eng.looked if "other.txt" in at])

    def test_a_copy_that_is_a_link_is_not_used(self):
        """Should a copy job make a link in the private folder, nobody gets
        it."""
        self.linked()
        s = self.screen()
        got = []
        for archive in ("t.tar", "z.zip"):
            for name in ("near.txt", "far.txt"):
                with self.subTest(archive=archive, name=name):
                    s.app._toasts.clear()
                    at = core.loc_join(core.loc_archive(
                        self.loc("a", archive), archive[2:]), name)
                    s.app.outside.fetch(at, got.append, False, lost=lambda: got.append(None))
                    s.until(lambda: got)
                    self.assertEqual((got.pop(), got), (None, []))
                    self.assertTrue(self.said(s))
                    s.until(lambda: not s.app.outside.copies)
        # and what a job left there that is no file
        real, made = engine.read_rows, []
        for flags in (places.LINK, places.DIR, places.LINK | places.DIR, SPECIAL):
            def rows(eng, folder, seconds, flags=flags, **kw):
                found, error = real(eng, folder, seconds, **kw)
                made.append(len(found))
                return [tuple(r[:4]) + (flags,) for r in found], error

            with self.subTest(flags=flags), mock.patch.object(engine, "read_rows", rows):
                s.app._toasts.clear()
                at = core.loc_join(core.loc_archive(self.loc("a", "z.zip"), "zip"), "one.txt")
                s.app.outside.fetch(at, got.append, False, lost=lambda: got.append(None))
                s.until(lambda: got)
                self.assertEqual((got.pop(), made.pop()), (None, 1))
                self.assertIn(text.t("outside.no_file", name="one.txt"), self.said(s)[-1])

    @unittest.skipUnless(WINDOWS, "Windows adds endings")
    def test_a_name_without_an_ending_runs_nothing_beside_it(self):
        def beside(name, said):
            """``name`` and batch files Windows could take for it."""
            folder = self.folder(os.path.join("a", "%d" % len(os.listdir(self.path("a")))))
            # the usual way does not find some of these names again
            self.addCleanup(shutil.rmtree, "\\\\?\\" + folder, ignore_errors=True)
            mark = self.path("ran")
            for stem in {name, name.rstrip(". ")}:
                for end in (".bat", ".cmd", ".exe"):
                    with open("\\\\?\\" + os.path.join(folder, stem + end), "w") as f:
                        f.write('@echo x> "%s"\n' % mark)
            with open("\\\\?\\" + os.path.join(folder, name), "w") as f:
                f.write("x")
            s = self.screen(core.loc_local(folder), self.loc("b"))
            with mock.patch.object(os, "startfile") as started:
                s.play(s.to(name), "SHIFT_ENTER")
            started.assert_not_called()
            self.assertIn(text.t("outside." + said, name=name), self.said(s))
            self.assertFalse(os.path.exists(mark))
        for name, said in (("README", "no_ending"), ("a.x y", "no_ending"), ("b.", "odd_name"),
                           ("c ", "odd_name"), ("d.txt.", "odd_name"), ("nul", "odd_name"),
                           ("CON.txt", "odd_name"), ("com1 .x", "odd_name")):
            with self.subTest(name=name):
                beside(name, said)
        # one rule with the command line: cmd takes such a folder for a device
        for path in ("C:\\x.\\a.txt", "C:\\x \\a.txt", "C:\\con\\console.txt"):
            self.assertRaises(programs.NoProgram, programs.openable, path)
        for path in ("C:\\x\\a.txt", "C:\\x.y\\.rc", "C:\\cons\\console.txt"):
            programs.openable(path)

    @unittest.skipUnless(WINDOWS, "a name is one name elsewhere")
    def test_a_name_that_is_another_file_for_a_program(self):
        """"n.txt." is "n.txt" for every program and for ConNAV's own editor:
        it is shown through the engine and not opened by its path."""
        self.data(b"plain", "a", "n.txt")
        odd = "\\\\?\\" + self.path("a", "n.txt.")
        with open(odd, "w") as f:
            f.write("dotted")
        self.addCleanup(os.remove, odd)
        with open(odd[:-1] + " ", "w") as f:
            f.write("blank")
        self.addCleanup(os.remove, odd[:-1] + " ")
        s = self.screen()
        s.play(s.to("n.txt "), "F3")
        s.until(lambda: "blank" in s.frames[-1].text())
        s.play("ESCAPE", s.to("n.txt "), "F4", "X", "F2", "ESCAPE")
        self.assertEqual(s.app.documents.windows, [])
        with open(self.path("a", "n.txt"), "rb") as f:
            self.assertEqual(f.read(), b"plain")
        s.app.close()
        s = self.screen()
        s.play(s.to("n.txt."), "F3")
        win = self.window(s)
        s.until(lambda: "dotted" in s.frames[-1].text())
        self.assertNotIn("plain", s.frames[-1].text())
        s.play("ESCAPE")
        self.assertNotIn(win, s.app.documents.windows)
        s.app._toasts.clear()
        s.play(s.to("n.txt."), "F4")
        self.assertEqual(s.app.documents.windows, [])
        self.assertIn(text.t("outside.odd_name", name="n.txt."), self.said(s))
        s.app.close()
        self.external("viewer")
        self.external("editor", log="edited")
        s = self.screen()
        for key in ("F3", "F4"):
            s.app._toasts.clear()
            s.play(s.to("n.txt."), key)
            self.assertIn(text.t("outside.odd_name", name="n.txt."), self.said(s))
        self.assertEqual(self.ran() + self.ran("edited"), [])

    @unittest.skipUnless(WINDOWS, "a name is one name elsewhere")
    def test_a_name_beside_a_link_that_leads_away(self):
        """"P." is a plain file for the engine, and the link "P" for a plain
        open. The test's own pipe tells whether anybody opened it."""
        pipe = Pipe()
        self.addCleanup(pipe.close)
        if not self.link(pipe.name, os.path.join("a", "P")):
            self.skipTest("no symbolic links here")
        pipe.make()
        for name in ("P.", "P "):
            at = "\\\\?\\" + self.path("a", name)
            with open(at, "w") as f:
                f.write("mine")
            self.addCleanup(os.remove, at)
        s = self.screen()
        for name in ("P.", "P "):
            for key in ("F3", "F4", "SHIFT_ENTER"):
                with self.subTest(name=name, key=key):
                    s.play(s.to(name), key)
                    s.play()
                    if s.app.documents.windows:
                        s.play("ESCAPE")
                    self.assertFalse(pipe.opened())
        try:
            open(self.path("a", "P."), "rb").close()
        except OSError:
            pass
        self.assertTrue(pipe.opened())          # it does tell

    def test_names_of_jobs_are_not_opened(self):
        s = self.screen()
        with mock.patch.object(programs, "open_system") as opened:
            for name in ("x.connav-part", "x.connav-new", "X.CONNAV-OLD"):
                self.data(b"x", "a", name)
                s.play("CTRL_R", s.to(name), "SHIFT_ENTER")
                self.assertIn(text.t("outside.leftover", name=name), self.said(s))
        opened.assert_not_called()

    def test_the_system_opens_a_copy_with_its_mark(self):
        self.zip(t__txt="plain\n")
        mark = b"[ZoneTransfer]\r\nZoneId=3\r\n"
        if WINDOWS:
            with open(self.path("a", "z.zip") + ":Zone.Identifier", "wb") as f:
                f.write(mark)
        s = self.screen()
        with mock.patch.object(programs, "open_system", return_value=None) as opened:
            s.play(s.to("one.txt"), "SHIFT_ENTER")
            opened.assert_called_once_with(self.path("a", "one.txt"))
            s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "SHIFT_ENTER")
        copy = opened.call_args[0][0]
        self.assertNotEqual(os.path.dirname(copy), self.path("a"))
        with open(copy, "rb") as f:
            self.assertEqual(f.read(), b"plain\n")
        if WINDOWS:
            with open(copy + ":Zone.Identifier", "rb") as f:
                self.assertIn(b"ZoneId=3", f.read())
        else:
            top = os.path.dirname(os.path.dirname(copy))
            self.assertEqual(stat.S_IMODE(os.stat(top).st_mode), 0o700)

    def test_the_private_folder_of_a_connav_that_died(self):
        base = self.path("conui", "connav")
        os.makedirs(os.path.join(base, "open-" + "a" * 32, "1"))
        with open(os.path.join(base, "open-" + "a" * 32, "1", "secret.txt"), "w") as f:
            f.write("x")
        with open(os.path.join(base, "open-" + "a" * 32 + ".lock"), "w"):
            pass
        st = os.stat(os.path.join(base, "open-" + "a" * 32, "1", "secret.txt"))
        state.save("open-" + "a" * 32, {"version": 1, "copies": {
            "1": [self.loc("a", "z.zip"), st.st_size, st.st_mtime_ns]}})
        self.zip(t__txt="plain\n")
        self.external("editor", "hold", window=True)
        s = self.screen()
        self.assertEqual(self.folders(), [])
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: self.ran())
        mine = self.folders()
        self.assertEqual(len(mine), 3)          # the folder, its lock and its note
        # a second ConNAV leaves the folder of the first one alone
        self.screen()
        self.assertEqual(self.folders(), mine)
        self.data(b"", "log.go")

    def died(self, s):
        """The app of ``s`` is gone without its end: its lock is free."""
        os.close(s.app.outside._claim._fd)
        s.app.outside._claim._fd = None
        s.app.outside._claim = s.app.outside._root = s.app.outside._root_id = None
        s.app.close()

    def test_a_changed_copy_of_a_connav_that_died_stays(self):
        self.zip(t__txt="plain\n", u__txt="other\n")
        self.external("editor", "hold", window=True)
        s = self.screen()
        s.app.outside.BEAT = 1000
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        s.until(lambda: len(self.ran()) == 1)
        s.play(s.to("u.txt"), "F4")
        s.until(lambda: len(self.ran()) == 2)
        copy, same = self.ran()[0][-1], self.ran()[1][-1]
        with open(copy, "ab") as f:
            f.write(b"+work")
        self.died(s)
        self.data(b"", "log.go")
        self.assertTrue(os.path.exists(same))
        for _start in (1, 2):                   # every start says so while it is there
            s = self.screen()
            said = " ".join(self.said(s))
            self.assertIn(copy, said)
            self.assertIn("t.txt", said)
            self.assertIn("z.zip", said)
            self.assertNotIn("u.txt", said)
            self.assertFalse(os.path.exists(same))
            with open(copy, "rb") as f:
                self.assertEqual(f.read(), b"plain\n+work")
            if _start == 1:
                s.app.close()
        # the list has it, and "all" does not
        show = lambda s: s.app.post(s.app.commands["jobs.leftovers"].run, s.app, s.pane)  # noqa: E731
        s.play(show, asked(s), s.shot, "F8", s.shot, "DELETE", s.shot, "ESCAPE", "ENTER")
        self.assertTrue(s.shots[0].find("edited copy"))
        self.assertFalse(s.shots[1].find(text.t("leftover.ask.all", count=1)))
        self.assertTrue(s.shots[2].find("an edited copy of"))
        self.assertEqual((s.left.location, s.cursor()),
                         (core.loc_local(os.path.dirname(copy)), "t.txt"))
        # a job that noted a folder above it does not make it a sure one
        left = next(h.__self__ for h in s.app.entered_hooks
                    if type(getattr(h, "__self__", None)).__name__ == "Leftovers")
        row = s.app.outside.still_kept()[0][:3]
        noted = {core.loc_local(os.path.dirname(copy)): (0, None)}
        self.assertTrue(left.fits(row + ("part",), noted))
        self.assertFalse(left.fits(row + ("edited",), noted))
        # once the user has taken it away, nothing is left of it
        os.remove(copy)
        self.assertEqual(s.app.outside.still_kept(), [])
        s.app._toasts.clear()
        s.play(show, s.when(lambda: self.said(s)))
        self.assertIn(text.t("leftover.none"), self.said(s))
        s.app.close()
        self.assertEqual(self.said(self.screen()), [])
        self.assertEqual(self.folders(), [])

    def test_a_copy_nothing_is_known_of_stays(self):
        base = os.path.join(self.path("conui", "connav"), "open-" + "a" * 32)
        for note in (None, [], {"copies": 1}, {"copies": {"1": 5}}, {"copies": {"1": [1, 1, 1]}},
                     {"copies": {"1": [self.loc("a"), 1, 5]}}):
            with self.subTest(note=note):
                shutil.rmtree(base, ignore_errors=True)
                os.makedirs(os.path.join(base, "1"))
                self.data(b"x", base, "1", "work.txt")
                self.data(b"x", base, "1", "x.connav-part")
                self.data(b"", base + ".lock")
                if note is not None:
                    state.save(os.path.basename(base), note)
                s = self.screen()
                self.assertIn(os.path.join(base, "1", "work.txt"), " ".join(self.said(s)))
                self.assertTrue(os.path.exists(os.path.join(base, "1", "work.txt")))
                s.app.close()
                shutil.rmtree(base)
                self.screen()
                self.assertEqual(self.folders(), [])

    @unittest.skipIf(WINDOWS, "the rights are those of the folder above there")
    def test_a_private_folder_others_can_read_is_not_used(self):
        s = self.screen()
        real = state.claim

        def claim():
            made = real()
            os.mkdir(made.folder)
            os.chmod(made.folder, 0o755)
            return made
        with mock.patch.object(state, "claim", claim), \
                mock.patch.object(_outside.Outside, "_made", lambda *a, **kw: None):
            with self.assertRaises(_outside.NoRoom):
                s.app.outside.room()


class Associations(ViewCase):
    def rules(self, *rules):
        self.settings(associations=[dict({"enter": "", "view": "", "edit": "", "window": False},
                                         **rule) for rule in rules])

    def test_enter_f3_and_f4(self):
        self.rules({"mask": "*.txt", "enter": self.command(log="enter"),
                    "view": self.command(log="view")},
                   {"mask": "*.*", "view": self.command(log="late"), "enter": "<builtin>",
                    "edit": self.command(log="edit")})
        s = self.screen()
        one = [[self.path("a", "one.txt")]]
        s.play(s.to("one.txt"), "ENTER", "F3", "F4")
        self.assertEqual([self.ran(x) for x in ("enter", "view", "edit")], [one] * 3)
        s.play(s.to("three.py"), "ENTER")
        self.assertFalse(self.window(s).editing)
        s.play("ESCAPE", "ALT_F3")                      # the other viewer: the default one
        self.assertEqual(self.ran("late"), [])

    def test_the_system_program(self):
        self.rules({"mask": "*.txt", "enter": "<system>"})
        s = self.screen()
        with mock.patch.object(programs, "open_system", return_value=None) as opened:
            s.play(s.to("one.txt"), "ENTER")
        opened.assert_called_once_with(self.path("a", "one.txt"))

    def test_without_one_enter_says_so(self):
        s = self.screen()
        s.play(s.to("one.txt"), "ENTER")
        self.assertIn(text.t("file.no_opener", name="one.txt"), self.said(s))

    def test_what_the_file_holds_is_not_trusted(self):
        self.settings(associations=[1, {"mask": 3}, {"mask": "[z-a]", "enter": "x"},
                                    {"mask": "*", "enter": ["x"]}], viewer=7, viewer_command=[1])
        s = self.screen()
        s.play(s.to("one.txt"), "ENTER", "F3")
        self.window(s)

    def test_the_dialog(self):
        s = self.screen()

        def show(s):
            s.app.post(s.app.commands["options.associations"].run, s.app, s.pane)
        s.play(show, asked(s), "INSERT", *list("*.txt") + ["TAB", "END", "SHIFT_HOME",
                                                           ("PASTE", "prog {file}"), "ENTER",
                                                           s.shot, "ESCAPE"])
        self.assertTrue(s.shots[0].find("*.txt"))
        kept = state.settings()["associations"]
        self.assertEqual([(r["mask"], r["enter"], r["view"]) for r in kept],
                         [("*.txt", "prog {file}", "")])
        s.play(show, asked(s), "DELETE", "ESCAPE")
        self.assertNotIn("associations", state.settings())


class Settings(ViewCase):
    def test_the_dialog(self):
        s = self.screen()

        def show(s):
            s.app.post(s.app.commands["options.programs"].run, s.app, s.pane)
        s.play(show, asked(s), s.shot, "ENTER")
        self.assertEqual(state.settings(), {"viewer": "builtin", "editor": "builtin"})
        self.assertTrue(s.shots[0].find("{line}"))
        # the editor: another program, its command, no window of its own
        s.play(show, asked(s), "TAB", "TAB", "TAB", " ", "TAB", ("PASTE", '"unclosed'), "ENTER",
               s.shot, "END", "SHIFT_HOME", ("PASTE", "vim +{line}"), "TAB", " ", "ENTER")
        self.assertTrue(s.shots[1].find(text.t("programs.wrong")[:30]))
        kept = state.settings()
        self.assertEqual((kept["viewer"], kept["editor"], kept["editor_command"]),
                         ("builtin", "external", "vim +{line}"))
        self.assertIn(kept.get("editor_window", False), (True, False))
        self.assertTrue(s.app.programs.external("editor"))
        s.play()

    def test_the_defaults(self):
        self.assertEqual(programs.default("editor"),
                         ("notepad", True) if WINDOWS else ("vi", False))
        self.assertEqual(programs.default("viewer"),
                         ("more", False) if WINDOWS else ("less", False))
        with mock.patch.dict(os.environ, EDITOR="ed", PAGER="pg -x", VISUAL="  "):
            self.assertEqual(programs.default("editor"), ("ed", False))
            self.assertEqual(programs.default("viewer"), ("pg -x", False))
            with mock.patch.dict(os.environ, VISUAL="vis"):
                self.assertEqual(programs.default("editor"), ("vis", False))
            with mock.patch.dict(os.environ, VISUAL='"broken'):
                self.assertEqual(programs.default("editor"), ("ed", False))


class Programs(ViewCase):
    """``core.programs`` alone."""

    def test_a_template(self):
        self.assertEqual(programs.argv_of('ed "+{line}" {file}', "a b", 7), ["ed", "+7", "a b"])
        self.assertEqual(programs.argv_of("ed", "{line}"), ["ed", "{line}"])
        self.assertEqual(programs.argv_of("ed x={file}={file}", "{line}{file}", 3),
                         ["ed", "x={line}{file}={line}{file}"])
        self.assertEqual(programs.argv_of("ed {line}", "f"), ["ed", "1", "f"])
        # the name of the program is no place for the file
        self.assertEqual(programs.argv_of("{file} x", "f"), ["{file}", "x", "f"])
        self.assertEqual(programs.split("a %X% $X | b # c"),
                         ["a", "%X%", "$X", "|", "b", "#", "c"])
        for bad in ("", "  ", '"x', '""', "a\0b"):
            with self.assertRaises(programs.BadCommand):
                programs.split(bad)
        if WINDOWS:
            self.assertEqual(programs.split('"C:\\a b\\c.exe" it\'s C:\\x'),
                             ["C:\\a b\\c.exe", "it's", "C:\\x"])

    @unittest.skipIf(WINDOWS, "a PATH of POSIX")
    def test_the_current_folder_is_no_part_of_the_path(self):
        eng = engine.get()
        for folder in ("planted", "real"):
            self.folder(folder)
            self.file(os.path.join(folder, "tool"))
            os.chmod(self.path(folder, "tool"), 0o755)
        self.file(os.path.join("real", "plain"))
        os.symlink("tool", self.path("real", "link"))
        self.folder(os.path.join("real", "dir"))
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.path("planted"))
        real = self.path("real")
        for path in ("", ".", ":", ".:x", ":x", "./", "..", "../planted"):
            with self.subTest(path=path), mock.patch.dict(os.environ, PATH=path):
                self.assertRaises(programs.NoProgram, programs.find, eng, "tool")
            with self.subTest(path=path, real=True), \
                    mock.patch.dict(os.environ, PATH=path + ":" + real):
                self.assertEqual(programs.find(eng, "tool"), real + "/tool")
        with mock.patch.dict(os.environ, PATH=real):
            self.assertEqual(programs.find(eng, "link"), real + "/link")
            for to in ("plain", "dir", "nothing"):          # the link itself says nothing
                os.symlink(to, self.path("real", "to-" + to))
                self.assertRaises(programs.NoProgram, programs.find, eng, "to-" + to)
            for name in ("./tool", "../planted/tool", "plain", "dir", "none"):
                with self.subTest(name=name):
                    self.assertRaises(programs.NoProgram, programs.find, eng, name)
            self.assertRaises(programs.NoProgram, programs.open_system, self.path("a", "one.txt"))
        self.assertEqual(programs.find(eng, self.path("planted", "tool")),
                         self.path("planted", "tool"))
        # and the whole way: the planted one is not started
        with open(self.path("planted", "tool"), "w") as f:
            f.write("#!/bin/sh\ntouch %s\n" % self.path("ran"))
        for window in (False, True):
            self.settings(editor="external", editor_command="tool", editor_window=window)
            s = self.screen()
            with mock.patch.dict(os.environ, PATH=".:"):
                s.play(s.to("one.txt"), "F4")
            self.assertIn(text.t("outside.missing", name="tool"), self.said(s))
        self.assertFalse(os.path.exists(self.path("ran")))

    @unittest.skipUnless(WINDOWS, "batch files")
    def test_what_a_batch_file_stands_for(self):
        """The ``.exe`` of its name, beside it or right above; no other."""
        eng = engine.get()
        for name in ("up/mid/bin/far.cmd", "up/far.exe", "up/mid/bin/side.cmd", "up/mid/lib/side.exe",
                     "up/mid/bin/name.bat", "up/mid/bin/name2.exe", "up/mid/name.com",
                     "up/mid/bin/near.cmd", "up/mid/bin/near.exe.txt", "up/mid/near.exe",
                     "up/mid/bin/own.bat", "up/mid/bin/own.exe", "up/mid/bin/below.cmd",
                     "up/mid/bin/x/below.exe"):
            os.makedirs(os.path.dirname(self.path(*name.split("/"))), exist_ok=True)
            self.file(os.path.join(*name.split("/")))
        path = self.path("up", "mid", "bin")
        with mock.patch.dict(os.environ, PATH=path):
            self.assertEqual(programs.find(eng, "near"), self.path("up", "mid", "near.exe"))
            self.assertEqual(programs.find(eng, "own"), os.path.join(path, "own.exe"))
            self.assertEqual(programs.find(eng, "own.bat"), os.path.join(path, "own.exe"))
            for name in ("far", "side", "name", "below", os.path.join(path, "near.cmd"),
                         os.path.join(path, "near")):
                with self.subTest(name=name), self.assertRaises(programs.NoProgram) as got:
                    programs.find(eng, name)
                self.assertEqual(got.exception.why, "batch")

    def test_the_end_of_a_program_is_waited_for(self):
        proc = programs.start([sys.executable, "-c", "pass"])
        end = time.monotonic() + LIMIT
        while proc.returncode is None and time.monotonic() < end:   # nobody asks for it
            time.sleep(0.01)
        self.assertEqual(proc.returncode, 0)

    @unittest.skipUnless(WINDOWS, "a PATH of Windows")
    def test_where_a_program_is(self):
        eng = engine.get()
        self.folder("p")
        self.folder(os.path.join("p", "bin"))
        for name in ("p/tool.exe", "p/bin/tool.cmd", "p/bin/only.bat", "p/bin/dir.exe/x"):
            if name.endswith("/x"):
                self.folder(name[:-2])
            else:
                self.file(name)
        old = os.getcwd()               # what is relative would be found from here
        self.addCleanup(os.chdir, old)
        os.chdir(self.path())
        with mock.patch.dict(os.environ, PATH="p;.;;%s;\\\\.\\connav-none\\x" %
                             self.path("p", "bin")):
            self.assertEqual(programs.find(eng, "tool"), self.path("p", "tool.exe"))
            with self.assertRaises(programs.NoProgram) as got:
                programs.find(eng, "only")
            self.assertEqual(got.exception.why, "batch")
            for name in ("dir", "none", "bin\\tool", "p\\tool.exe"):
                with self.assertRaises(programs.NoProgram) as got:
                    programs.find(eng, name)
                self.assertEqual(got.exception.why, "missing", name)
        self.assertEqual(programs.find(eng, self.path("p", "tool.exe")),
                         self.path("p", "tool.exe"))

    @unittest.skipUnless(WINDOWS, "a PATH of Windows")
    def test_a_link_in_the_path_that_leads_away_is_not_searched(self):
        """The folder is one of this machine by its text, and a link in it
        leads to a device."""
        self.folder("p")
        self.device_link("p", "bin")
        self.file(os.path.join("b", "tool.exe"))
        eng, seen = engine.get(), []

        class Noted:
            def __getattr__(self, name):
                return getattr(eng, name)

            def stat(self, at, *args, **kw):
                seen.append((at, args, kw))
                return eng.stat(at, *args, **kw)
        with mock.patch.dict(os.environ, PATH=self.path("p", "bin") + ";" + self.path("b")):
            self.assertEqual(programs.find(Noted(), "tool"), self.path("b", "tool.exe"))
        # the folder is left out before anything is looked for in it
        self.assertEqual([at for at, _, _ in seen if at.startswith(self.loc("p", "bin"))], [])
        self.assertTrue(seen)
        with self.assertRaises(core.EngineError) as got:
            eng.stat(self.loc("p", "bin", "tool.exe"), follow=True)
        self.assertEqual(got.exception.code, "network-link")

    @unittest.skipUnless(WINDOWS, "a PATH of Windows")
    def test_a_program_in_the_path_that_is_a_link(self):
        """One that leads away is not started; a local one is, and so is one
        of the store, which is a link of a kind of its own."""
        self.folder("p")
        if not self.link("\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex(),
                         os.path.join("p", "tool.exe")):
            self.skipTest("no symbolic links here")
        self.file(os.path.join("b", "tool.exe"))
        self.link(self.path("b", "tool.exe"), os.path.join("p", "near.exe"))
        eng = engine.get()
        with mock.patch.dict(os.environ, PATH=self.path("p") + ";" + self.path("b")):
            self.assertEqual(programs.find(eng, "tool"), self.path("b", "tool.exe"))
            self.assertEqual(programs.find(eng, "near"), self.path("p", "near.exe"))
            with self.assertRaises(programs.NoProgram):
                programs.find(eng, self.path("p", "tool.exe"))

            class Store:
                def stat(self, at, follow=False, **kw):
                    if follow:
                        raise core.EngineError("unsupported", 0, at, "", "unsupported")
                    return eng.stat(at, follow, **kw)

                def __getattr__(self, name):
                    return getattr(eng, name)
            self.assertEqual(programs.find(Store(), "near"), self.path("p", "near.exe"))

    @unittest.skipUnless(WINDOWS, "a PATH of Windows")
    def test_a_server_in_the_path_is_not_asked(self):
        eng = self.counting(self.loc("b"))
        with mock.patch.dict(os.environ, PATH=self.path("b") + ";" + self.path("a")):
            with self.assertRaises(programs.NoProgram):
                programs.find(eng, "tool")
        self.assertTrue(eng.looked)
        self.assertFalse([at for at, _f in eng.looked if at.startswith(self.loc("b"))])


class Facts(ViewCase):
    def test_a_file_the_user_opened_some_time_ago(self):
        """The way to it is looked at again: a yes to a link is for the text
        it had."""
        os.makedirs(self.path("b", "far", "in"))
        self.data(b"far", "b", "far", "in", "x.txt")
        eng, sub = self.counting(), self.loc("b", "far")
        inner, at = self.loc("b", "far", "in"), self.loc("b", "far", "in", "x.txt")
        s = self.screen()
        now, none = s.app.outside._now, self.loc("b", "far", "none")
        self.assertEqual(now(at)[0], 3)
        eng.away.add(sub)

        def refused(code):
            del eng.reached[:]
            with self.assertRaises(core.EngineError) as c:
                now(at)
            self.assertEqual(c.exception.code, code)
            self.assertNotIn(at, eng.reached)
        refused("network-link")
        eng.texts[sub] = "one"
        places.allow(s.app.allowed, [(sub, "network-link", "one")])
        self.assertEqual((now(at)[0], now(none)), (3, None))
        eng.texts[sub] = "two"
        refused("network-link")
        eng.texts[sub] = None
        s.app.allowed.add((sub, "network-link", None))
        refused("unreadable-link")
        # a yes to the first link is none to the one behind it
        eng.texts[sub] = "one"
        eng.away.add(inner)
        refused("network-link")
        eng.away.clear()
        real, seen = eng.stat, []
        with mock.patch.object(eng, "stat", lambda *a, **kw: (seen.append(kw), real(*a, **kw))[1]):
            now(at)
        self.assertFalse([kw for kw in seen if kw.get("away")])
        eng.denied.add(at)
        refused("permission")
        # the way ends in an error behind a link that was passed
        eng.denied.clear()
        with mock.patch.object(places, "way", return_value=places.Way(error="io", away=((sub, "one"),))):
            refused("io")

    def far_member(self, s, eng, *keys):
        """``keys`` on a member of an archive behind a link the user goes
        through now."""
        sub = self.loc("a", "sub")
        eng.away.add(sub)
        eng.texts[sub] = "one"
        s.play(s.to("sub"), "ENTER", *YES)
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), *keys)
        return sub

    def test_a_link_that_changed_since_the_yes(self):
        """A file behind it is asked about again, and is not read before the
        yes."""
        self.zip(os.path.join("sub", "z.zip"), t__txt="far text\n")
        eng = self.counting()
        read, real = [], eng.reader
        eng.reader = lambda at, **kw: (read.append((at, kw)), real(at, **kw))[1]
        for unread in (False, True):
            with self.subTest(unread=unread):
                del read[:]
                s = self.screen()
                sub = self.far_member(s, eng, "F3")
                s.until(lambda: s.play().find("far text"))
                self.assertEqual([kw for _at, kw in read], [{"away": ((sub, "one"),)}] * len(read))
                s.play("ESCAPE")
                eng.texts[sub] = None if unread else "two"
                del read[:], eng.reached[:]
                if unread:                      # no yes could open the way
                    s.play("F3")
                    self.assertIn(text.error("unreadable-link")[:30], self.said(s)[-1])
                    self.assertEqual((read, [x for x in eng.reached if x.startswith(sub)]), ([], []))
                    continue
                s.play("F3", s.shot, "ESCAPE")
                self.assertTrue(s.shots[-1].find(text.t("view.ask.title")))
                self.assertEqual((read, [x for x in eng.reached if x.startswith(sub)]), ([], []))
                s.play("F3", *YES)
                s.until(lambda: s.play().find("far text"))
                self.assertEqual({kw.get("away") for _at, kw in read}, {((sub, "two"),)})
                s.play("ESCAPE")

    def test_a_program_gets_a_file_behind_a_link(self):
        """After a yes. When it ends, the way is looked at again before the
        file is."""
        self.external("editor", window=False)
        self.data(b"far", "a", "sub", "x.txt")
        self.zip(os.path.join("sub", "z.zip"), t__txt="far text\n")
        eng = self.counting()
        sub = self.loc("a", "sub")
        file, member = self.loc("a", "sub", "x.txt"), core.loc_join(
            core.loc_archive(self.loc("a", "sub", "z.zip"), "zip"), "t.txt")
        for at, said in ((file, "one"), (member, "one")):
            with self.subTest(at=at, said=said):
                s = self.screen()
                eng.away.add(sub)
                eng.texts[sub] = said
                ran, sent, real = [], [], s.app.board.submit

                def program(argv):
                    ran.append(argv)
                    with open(argv[-1], "ab") as f:
                        f.write(b"+more")
                    eng.texts[sub] = "two"
                    del eng.reached[:]
                    s.app.board.submit = lambda *a, **kw: (sent.append(a), real(*a, **kw))[1]
                    return 0
                s.app.run_external = program
                s.play(lambda s: s.app.post(s.app.documents.use, "editor", s.left, at), *YES)
                s.until(lambda: ran and not s.app.outside.runs)
                self.assertEqual([x for x in eng.reached if x.startswith(sub)], [])
                self.assertEqual(sent, [])
                if at == member:
                    self.assertIn("t.txt", " ".join(self.said(s)))
                    self.assertTrue([c for c in s.app.outside.copies if c.unsent])

    def test_nothing_goes_through_a_link_that_nobody_asked_about(self):
        """Where the look found no link, the engine is told that there is
        none: it refuses one that is put there afterwards."""
        self.external("editor", window=False)
        self.zip(t__txt="text\n")
        eng = self.counting()
        seen = []
        for name in ("stat", "reader"):
            real = getattr(eng, name)
            setattr(eng, name, lambda at, *a, _real=real, **kw: (
                seen.append((at, kw.get("away", False))), _real(at, *a, **kw))[1])
        s = self.screen()
        s.app.run_external = lambda argv: 0
        s.play(s.to("one.txt"), "F4", s.to("z.zip"), "ENTER", s.to("t.txt"), "F4", "F3")
        s.until(lambda: s.play().find("text"))
        below = [x for x in seen if x[0].startswith((self.loc("a"), "zip:"))]
        self.assertTrue([x for x in below if x[0].endswith("one.txt")])
        self.assertTrue([x for x in below if x[0].endswith("t.txt")])
        self.assertEqual([x for x in below if x[1]], [])

    def test_a_copy_does_not_go_back_through_another_link(self):
        """A job goes where the link leads now."""
        self.zip(os.path.join("sub", "z.zip"), t__txt="far text\n")
        eng = self.counting()
        s = self.screen()
        sub = self.far_member(s, eng, "F4")
        sent = []
        real = s.app.board.submit
        s.app.board.submit = lambda *a, **kw: (sent.append(a[0]), real(*a, **kw))[1]
        s.play("x", "F2")
        self.assertEqual(sent, ["copy"])
        self.assertEqual(self.member("t.txt", os.path.join("sub", "z.zip")), b"xfar text\n")
        copy = self.window(s).copy
        self.assertFalse(copy.unsent)
        self.assertIsNotNone(copy.member)
        eng.texts[sub] = "two"
        s.play("y", "F2", s.shot, "ESCAPE")             # the link is asked about, and No
        self.assertTrue(s.shots[-1].find(text.t("save.ask.title")))
        self.assertEqual(sent, ["copy"])
        self.assertTrue(copy.unsent)
        self.assertTrue(self.window(s).dirty)
        self.assertEqual(self.read(*os.path.split(os.path.relpath(core.loc_path(copy.at), self.path()))),
                         b"xyfar text\n")
        self.assertIn(core.loc_path(copy.at)[-20:], " ".join(self.said(s)))
        # and after a yes to the new one it does
        places.allow(s.app.allowed, [(sub, "network-link", "two")])
        s.play("z", "F2")
        self.assertEqual((sent, copy.unsent), (["copy"] * 2, False))
        self.assertEqual(self.member("t.txt", os.path.join("sub", "z.zip")), b"xyzfar text\n")

    def test_a_link_in_an_archive_behind_a_link(self):
        """F3 and Enter say what it holds."""
        with zipfile.ZipFile(self.path("a", "sub", "z.zip"), "w") as z:
            member = zipfile.ZipInfo("t.txt")
            member.create_system, member.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
            z.writestr(member, "its.txt")
            z.writestr("its.txt", "text")
        eng = self.counting()
        s = self.screen()
        self.far_member(s, eng, "F3")
        self.assertIn("t.txt: its.txt", self.said(s)[-1])
        s.app._toasts.clear()
        s.play("ENTER")
        self.assertIn("t.txt: its.txt", self.said(s)[-1])
        s.app._toasts.clear()
        s.play(lambda s: s.app.post(s.app.documents.use, "viewer", s.left, core.loc_join(
            s.left.location, "t.txt")))
        self.assertIn("t.txt: its.txt", self.said(s)[-1])

    def planted(self, *parts):
        """A link to a local folder with a file, where a ConNAV that died
        had a private folder; its path."""
        base = self.path("conui", "connav")
        os.makedirs(base, exist_ok=True)
        self.folder("far")
        os.mkdir(self.path("far", "1"))
        self.data(b"x", "far", "1", "work.txt")
        root = os.path.join(base, "open-" + "b" * 32)
        if not self.link(self.path("far"), root, True):
            self.skipTest("no symbolic links here")
        self.data(b"", root + ".lock")
        return root

    def test_a_link_in_the_place_of_a_private_folder(self):
        """It is not followed, listed or removed, and one line says so."""
        root = self.planted()
        for away in (False, True):
            with self.subTest(away=away):
                eng = self.counting()
                if away:
                    eng.away.add(core.loc_local(root))
                s = self.screen()
                self.assertEqual([m for m in self.said(s) if "A link stands" in m], self.said(s))
                self.assertEqual(len(self.said(s)), 1)
                self.assertIn(os.path.basename(root), self.said(s)[0])
                self.assertEqual([x for x in eng.listed if "open-" in x], [])
                self.assertEqual(s.app.outside.kept, [])
                self.assertTrue(os.path.islink(root) and self.there("far", "1", "work.txt"))
                self.assertTrue(os.path.exists(root + ".lock"))
                s.app.close()

    def test_changed_copies_in_a_folder_behind_a_link(self):
        """After the yes they are found as on this machine."""
        home, name = state.state_dir(), "open-" + "a" * 32
        for n, file in (("1", "same.txt"), ("2", "work.txt")):
            os.makedirs(os.path.join(home, name, n))
            self.data(b"x", home, name, n, file)
        self.data(b"", home, name + ".lock")
        st = os.stat(os.path.join(home, name, "1", "same.txt"))
        state.save(name, {"version": 1, "copies": {
            "1": [self.loc("a", "z.zip"), st.st_size, st.st_mtime_ns]}})
        self.counting().away.add(core.loc_local(home))
        s = Screen(self.SIZE, self.loc("a"), self.loc("b"))
        self.addCleanup(s.app.close)
        s.play(asked(s), *YES)
        s.until(lambda: self.said(s))
        self.assertEqual(os.listdir(os.path.join(home, name)), ["2"])
        work = core.loc_local(os.path.join(home, name, "2", "work.txt"))
        self.assertEqual([row[0] for row in s.app.outside.kept], [work])
        self.assertEqual([row[0] for row in s.app.outside.still_kept()], [work])

    def test_connavs_own_folder_on_a_server(self):
        """The profile of a user can be there: nothing is asked."""
        self.zip(t__txt="plain\n")
        self.external("editor", window=False)
        home = state.state_dir()
        old = os.path.join(home, "open-" + "a" * 32)
        os.makedirs(os.path.join(old, "1"))
        self.data(b"", old + ".lock")
        self.counting(core.loc_local(home))
        s = self.screen()
        self.assertFalse(os.path.exists(old))
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
        self.assertEqual(len(self.ran()), 1)
        self.settings(editor="builtin")
        s = self.again(self.loc("a"), self.loc("b"))
        s.play(lambda s: s.app.post(usermenu.edit, s.app, s.pane), s.shot)
        self.assertIsNone(s.app.overlay)
        self.assertTrue(self.window(s).editing)

    def test_connavs_own_folder_behind_a_link(self):
        """It is asked about once, at the start."""
        self.zip(t__txt="plain\n")
        self.external("editor", window=False)
        home = core.loc_local(state.state_dir())
        old = os.path.join(state.state_dir(), "open-" + "a" * 32)
        eng = self.counting()

        def left():
            os.makedirs(os.path.join(old, "1"))
            self.data(b"", old + ".lock")
        left()
        eng.away.add(home)
        for answer in (("ESCAPE",), YES):
            eng.reached[:] = eng.listed[:] = []
            s = Screen(self.SIZE, self.loc("a"), self.loc("b"))
            self.addCleanup(s.app.close)
            s.play(asked(s), s.shot, *answer)
            self.assertTrue(s.shots[0].find(text.t("outside.ask.title")), s.shots[0].text())
            s.play()
            self.assertIsNone(s.app.overlay)
            below = [x for x in eng.reached + eng.listed if x.startswith(home)]
            self.assertEqual((bool(below), os.path.exists(old)), (answer is YES, answer is not YES))
            # a private copy needs the yes, and so does the file of the user menu
            s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4")
            self.assertEqual(len(self.ran()), int(answer is YES))
            menu = core.loc_local(state.path("usermenu"))
            s.app._toasts.clear()
            s.play(lambda s: s.app.post(usermenu.edit, s.app, s.pane), s.shot)
            self.assertEqual(menu in eng.reached, answer is YES)
            s.play("ESCAPE", "ESCAPE")
            s.app.close()
        # a link with no text that can be read is not entered and not asked about
        left()
        eng.texts[home] = None
        s = self.screen()
        s.play()
        self.assertIsNone(s.app.overlay)
        self.assertIn(text.error("unreadable-link"), self.said(s)[0])
        self.assertTrue(os.path.exists(old))

    def test_connav_does_not_end_while_the_way_back_is_looked_at(self):
        self.zip(t__txt="text\n")
        eng = self.counting()
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "F4", "x")
        copy = self.window(s).copy
        s.app.outside.send(copy, lambda ok: None)
        self.assertTrue(copy.unsent)
        s.until(lambda: not copy.unsent)
        self.assertTrue(eng.looked)

    def test_a_file_of_connav_and_one_behind_a_look(self):
        """The profile may be on a server. A file the user named is looked at
        behind a link that leads away only when the look at the way said so."""
        s = self.screen()
        out, asked = s.app.outside, []

        class Noted:
            def stat(self, at, follow=False, away=()):
                asked.append((at, away))
                return ("x", 5, 0, 0, 0, 7)
        s.app.engine, real = Noted(), s.app.engine
        self.addCleanup(setattr, s.app, "engine", real)
        here, there = self.loc("a", "x"), self.loc("b", "x")
        yes = ("link", "text"),
        self.assertEqual(out._facts(here, yes), (5, 7))
        out._facts(there, ())
        s.app.engine = real
        self.assertEqual(asked, [(here, yes), (there, ())])


class Quick(ViewCase):
    """Ctrl+Q."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(QuickView, "DELAY", 0.0)
        patch.start()
        self.addCleanup(patch.stop)

    def view(self, s):
        self.assertIsInstance(s.app.panels.covering, QuickView)
        return s.app.panels.covering

    def shows(self, s, name):
        """Run until the quick view has the bytes of ``name``."""
        at = self.loc("a", name)
        return s.until(lambda: self.view(s).location == at and self.view(s).source is not None
                       and self.view(s).source.opened and self.view(s)._timer is None)

    def test_it_follows_the_cursor_over_fifty_files(self):
        for n in range(50):
            self.data(b"content of %02d\n" % n, "a", "f%02d.txt" % n)
        made = []
        real = engine.EngineSource

        def source(*args, **kw):
            made.append(real(*args, **kw))
            return made[-1]
        with mock.patch.object(engine, "EngineSource", source):
            s = self.screen()
            s.play(s.to("f00.txt"), "CTRL_Q")
            self.shows(s, "f00.txt")
            pane = self.view(s).pane
            for n in range(50):
                name = "f%02d.txt" % n
                s.play(s.to(name))
                self.shows(s, name)
                self.assertTrue(s.until(lambda: s.play().find("content of %02d" % n)))
                self.assertIs(self.view(s).pane, pane)
                self.assertEqual([m for m in made if not m._closed], [made[-1]])
            self.assertEqual(len(made), 50)
            s.play("CTRL_Q")
        self.assertIsNone(s.app.panels.covering)
        self.assertEqual([m for m in made if not m._closed], [])
        self.assertTrue(s.app.panels.shows(s.right))
        s.app.close()
        self.assertTrue(idle())

    def files(self):
        """A picture of each kind, a file that is no text, and a text."""
        self.data(drawn(40, 40, lambda x, y: (250, 20, 30) if x > y else (20, 30, 250)),
                  "a", "m.png")
        self.data(JPEG, "a", "m.jpg")
        self.data(bytes(range(256)) * 8, "a", "m.bin")
        self.data(b"plain words\n", "a", "m.txt")

    def pages(self, s, shows):
        """The four files of ``files``, each with the page it has in the quick
        view; ``shows()`` gives the ``QuickView``."""
        def on(name, mode):
            s.play(s.to(name))
            return s.until(lambda: shows().location == self.loc("a", name) and
                           shows().source is not None and shows()._timer is None and
                           not shows().pane.session.unsniffed and
                           shows().pane.session.state.mode == mode)
        for name, said in (("m.png", "PNG  40 x 40  quadrants"),
                           ("m.jpg", "JPEG  8 x 8  quadrants")):
            on(name, "image")
            frame = s.until(lambda: s.play().find(said))
            picture = shows().pane.session.picture
            self.assertEqual((picture.mode, picture.protocol), ("quad", "cells"))
            if name == "m.png":
                self.assertTrue(QUARTERS & set(frame.text()))
            self.assertFalse(sixels(s))
        on("m.bin", "hex")
        s.until(lambda: s.play().find("00 01 02 03"))
        on("m.txt", "source")
        s.until(lambda: s.play().find("plain words"))
        # it asked for no mode of the viewer, and saved none
        self.assertEqual(config.load(app="convu"), {"picture_mode": "sixel"})

    def test_pictures_and_binary_files(self):
        config.save({"picture_mode": "sixel"}, app="convu")
        self.files()
        s = self.screen()
        s.play(s.to("m.txt"), "CTRL_Q")
        self.pages(s, lambda: self.view(s))

    def test_a_picture_that_fails_says_why(self):
        self.data(png()[:45], "a", "m.png")
        s = self.screen()
        s.play(s.to("m.png"), "CTRL_Q")
        s.until(lambda: s.play().find("Picture not shown."))

    def test_an_svg(self):
        """The picture where the module is, else the text and the reason."""
        self.data(SVG, "a", "m.svg")
        s = self.screen()
        s.play(s.to("m.svg"), "CTRL_Q")
        try:
            imagefmt.decode(SVG)
        except imagefmt.ImageError:
            pass
        else:
            s.until(lambda: s.play().find("SVG  80 x 40  quadrants"))
            s.play("CTRL_Q")
        with mock.patch.dict(sys.modules, console_ui_svg=None):
            if s.app.panels.covering is None:
                s.play("CTRL_Q")
            s.until(lambda: s.play().find("<svg xmlns"))
            s.until(lambda: s.play().find("Picture not shown. SVG"))

    def test_the_cursor_goes_over_ten_pictures(self):
        """One decode at a time, and in the end the last picture."""
        for n in range(10):
            noise = random.Random(n).randbytes(200 * 150 * 3)
            self.data(drawn(200, 150, lambda x, y, n=n: (n, 0, 0) if x == y == 0 else noise[
                3 * (200 * y + x):][:3]), "a", "p%02d.png" % n)
        most = []

        def workers(_screen=None):
            most.append(len([t for t in threading.enumerate() if t.name == "convu-picture"]))
        s = self.screen()
        s.play(s.to("p00.png"), "CTRL_Q", workers, *["DOWN", workers] * 9)
        session = s.until(lambda: self.view(s).location == self.loc("a", "p09.png")) and \
            (lambda: self.view(s).pane.session)
        s.until(lambda: workers() or session().picture is not None
                and session().picture.bitmap is not None)
        self.assertEqual(session().picture.bitmap.pixel(0, 0), (9, 0, 0, 255))
        self.assertLessEqual(max(most), 1)
        s.until(lambda: workers() or not most[-1])

    # ---- in desk mode ------------------------------------------------------------------
    def quick(self, s):
        """The quick view windows of the desk."""
        return [w for w in s.app.desk.wins if isinstance(w.child, QuickWindow)]

    def test_desk_a_window_that_follows_the_active_one(self):
        config.save({"picture_mode": "sixel"}, app="convu")
        self.files()
        s = self.screen()
        s.play("ALT_F9", s.to("m.txt"), "CTRL_Q")
        (win,), front = self.quick(s), s.app.desk.active()
        self.assertIsInstance(front.child, PaneWindow)  # it has the keys
        self.assertIs(s.pane, s.left)
        # in the place of the target, and over nothing of the active one
        x, y, w, h = s.app.desk.rect(win)
        fx, fy, fw, fh = s.app.desk.rect(front)
        self.assertTrue(x >= fx + fw or x + w <= fx, ((x, y, w, h), (fx, fy, fw, fh)))
        self.pages(s, lambda: win.child)
        # another pane gets the keys, and it follows that one
        s.play("TAB", s.to("other.txt"))
        s.until(lambda: win.child.location == self.loc("b", "other.txt"))
        # the list of the windows has it
        s.play("F12", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("desk.kind.quick")))
        s.play("CTRL_Q")
        self.assertEqual(self.quick(s), [])
        self.assertTrue(win.child._closed)

    def test_desk_the_window_in_front(self):
        """It scrolls with the keys, and the same key and Escape close it."""
        self.data(b"".join(b"line %03d\n" % n for n in range(300)), "a", "long.txt")
        s = self.screen()
        s.play("ALT_F9", s.to("long.txt"))
        for key in ("CTRL_Q", "ESCAPE"):
            s.play("CTRL_Q")
            win = self.quick(s)[0]
            s.until(lambda: s.play().find("line 001"))
            s.play(lambda s: s.app.desk.lift(win))
            self.assertIsNone(s.pane)
            s.play("PGDN")
            s.until(lambda: not s.play().find("line 001"))
            self.assertEqual(win.child.location, self.loc("a", "long.txt"))
            s.play(key)
            self.assertEqual(self.quick(s), [], key)
            self.assertIs(s.pane, s.left)

    def test_desk_a_window_that_fills_it_gives_half_and_gets_it_back(self):
        s = self.screen()
        s.play("ALT_F9", lambda s: s.app.run_action("desk.maximise"))
        front = s.app.desk.active()
        was = front.x, front.y, front.w, front.h
        self.assertTrue(front.maxed)
        s.play("CTRL_Q")
        self.assertFalse(front.maxed)
        self.assertIs(s.app.desk.active(), front)
        self.assertGreaterEqual(s.app.desk.rect(self.quick(s)[0])[0], front.w)
        s.play("CTRL_Q")
        self.assertEqual((front.maxed, front.x, front.y, front.w, front.h), (True,) + was)

    def test_desk_the_end_of_the_mode_and_a_layout(self):
        s = self.screen()
        s.play("ALT_F9", s.to("one.txt"), "CTRL_Q")
        view = self.quick(s)[0].child
        layout = s.app.desk_mode.layout()
        self.assertEqual([w["kind"] for w in layout["windows"].values()], ["pane", "pane"])
        s.play("ALT_F9")
        self.assertTrue(view._closed)
        self.assertEqual(self.quick(s), [])
        self.assertIsNone(s.app.panels.covering)
        # and the one of the panels goes with the panels
        s.play("CTRL_Q", "ALT_F9")
        self.assertEqual(self.quick(s), [])

    def test_a_file_behind_a_link_that_leads_away(self):
        """The panel is there after a yes, and the file is read by that way."""
        self.data(b"far away", "a", "sub", "far.txt")
        eng = self.counting()
        eng.away.add(self.loc("a", "sub"))
        s = self.screen()
        s.play(s.to("sub"), "ENTER", asked(s), *YES)
        self.assertTrue(s.left.away)
        s.play(s.to("far.txt"), "CTRL_Q")
        self.shows(s, os.path.join("sub", "far.txt"))
        self.assertTrue(s.until(lambda: s.play().find("far away")))

    def test_a_file_that_is_replaced_is_shown_anew(self):
        size = 3 * 256 * 1024
        self.data(b"old line\n" * (size // 9), "a", "big.txt")
        s = self.screen()
        s.play(s.to("big.txt"), "CTRL_Q")
        self.shows(s, "big.txt")
        self.data(b"new line\n" * (size // 9), "a", "new.tmp")
        was = os.stat(self.path("a", "big.txt"))        # the row of the panel stays the same
        os.utime(self.path("a", "new.tmp"), ns=(was.st_atime_ns, was.st_mtime_ns))
        patient(os.replace, self.path("a", "new.tmp"), self.path("a", "big.txt"))
        self.view(s).pane.session.view.goto_offset(size - 100)
        self.assertTrue(s.until(lambda: s.play().find("new line")))
        self.assertFalse(s.frames[-1].find("old line"))

    def test_a_file_that_grew_is_read_anew(self):
        """Also when the panel has not heard of it yet: the blocks that were
        read before are not of the file as it is."""
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        view = self.view(s)
        source = view.source
        view._look_at(source)
        self.assertIs(view.source, source)              # nothing happened to it
        source.grown = True
        view._look_at(source)
        s.until(lambda: self.view(s).source is not source)
        self.shows(s, "one.txt")
        self.assertTrue(source._closed)

    def test_what_a_link_holds_comes_too_late(self):
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        view = self.view(s)
        other = view._key[0], ("two.txt",) + tuple(view._key[1][1:])
        source = view.source
        view._told(other, ["x"], "there")           # the cursor went on
        view._told(view._key, ["x"], "there")       # and is on a file by now
        self.assertIs(view.source, source)
        self.assertEqual(view._lines, [])

    def test_a_cursor_that_does_not_rest_opens_nothing(self):
        for n in range(20):
            self.data(b"x", "a", "f%02d.txt" % n)
        with mock.patch.object(QuickView, "DELAY", 30.0), \
                mock.patch.object(engine, "EngineSource") as made:
            s = self.screen()
            s.play(s.to("f00.txt"), "CTRL_Q", *["DOWN"] * 19)
            made.assert_not_called()
            s.play("CTRL_Q")

    def test_a_file_that_is_deleted(self):
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        s.play("SHIFT_DELETE", *YES)
        self.assertFalse(self.there("a", "one.txt"))
        s.until(lambda: self.view(s).location == self.loc("a", s.cursor()))
        self.assertIs(s.pane, s.left)

    def test_a_file_that_is_replaced(self):
        """The rest of the page would be of another file: the new one is
        shown from its start."""
        size = 3 * 256 * 1024
        self.data(b"old line\n" * (size // 9), "a", "f.txt")
        s = self.screen()
        s.play(s.to("f.txt"), "CTRL_Q")
        self.shows(s, "f.txt")
        was = self.view(s).source
        self.data(b"new line\n" * (size // 9), "b", "new.txt")
        patient(os.replace, self.path("b", "new.txt"), self.path("a", "f.txt"))
        was.read(size - 300, 10)
        s.until(lambda: self.view(s).source not in (None, was))
        self.shows(s, "f.txt")
        s.until(lambda: s.play().find("new line"))
        self.assertIsNone(s.frames[-1].find("old line"))

    def test_a_file_that_grew(self):
        """Nobody can tell whether it was written anew: it is read again."""
        size = 3 * 256 * 1024
        self.data(b"old line\n" * (size // 9), "a", "f.txt")
        s = self.screen()
        s.play(s.to("f.txt"), "CTRL_Q")
        self.shows(s, "f.txt")
        view = self.view(s)
        view._follow = lambda: None                     # nobody looks at the row of the panel
        was = view.source
        with open(self.path("a", "f.txt"), "r+b") as f:
            f.write(b"new line\n" * (size // 9 + 1))
        was.read(size - 300, 10)
        s.until(lambda: was.grown)
        del view._follow
        s.until(lambda: self.view(s).source not in (None, was))
        s.until(lambda: s.play().find("new line"))
        self.assertIsNone(s.frames[-1].find("old line"))

    def test_a_job_and_a_program_get_the_file(self):
        self.external("editor", "write")
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        order, view = [], self.view(s)
        real = view.release
        view.release = lambda at=None: (order.append("release"), real(at))
        run = s.app.run_external
        s.app.run_external = lambda argv: (order.append("run"), run(argv))[1]
        s.play("F4")
        self.assertEqual(order, ["release", "run"])
        s.until(lambda: s.play().find("+more"))
        order[:] = []
        submit = s.app.board.jobs.submit
        s.app.board.jobs.submit = lambda *a, **kw: (order.append("job"), submit(*a, **kw))[1]
        s.play("F6", typed("new.txt"), "ENTER")
        self.assertEqual(order[:2], ["release", "job"])
        self.assertEqual(self.read("a", "new.txt"), b"text\n+more")

    def test_a_file_a_job_works_on_is_shown_when_it_has_ended(self):
        self.data(b"text\n", "a", "one.txt")
        s = self.screen()
        s.play(s.to("three.py"), "CTRL_Q")
        self.shows(s, "three.py")
        ids = self.slow(s)
        s.busy = True
        s.app.board.submit("move", [self.loc("a", "one.txt")], self.loc("b"), folders=(), away=())
        s.app.board.background()
        s.play(s.to("one.txt"))
        view = self.view(s)
        s.until(lambda: view.location == self.loc("a", "one.txt") and view._timer is None)
        self.assertIsNone(view.source)
        self.assertEqual(view._lines, [text.t("quick.job")])
        s.app.board.jobs.cancel(ids[0])
        self.shows(s, "one.txt")

    def test_a_folder_is_counted(self):
        self.data(b"x" * 1000, "a", "sub", "deep", "f")
        s = self.screen()
        s.play(s.to("sub"), "CTRL_Q")
        view = self.view(s)
        s.until(lambda: view.location == self.loc("a", "sub") and view._count is None
                and len(view._lines) == 3)
        frame = s.play()
        self.assertTrue(frame.find(text.t("info.folders") + "  "))
        self.assertIn("1", view._lines[0])
        self.assertIsNone(view.source)
        s.play(s.to(".."))
        s.until(lambda: view.location is None)
        self.assertEqual(view._lines, [])

    def test_a_link_is_not_read_through(self):
        eng = self.counting()
        if not self.link(self.path("a", "one.txt"), os.path.join("a", "to-file")) or \
                not self.link(self.path("a", "sub"), os.path.join("a", "to-folder"), True):
            self.skipTest("no links here")
        eng.away.update((self.loc("a", "to-file"), self.loc("a", "to-folder")))
        s = self.screen()
        with mock.patch.object(engine, "EngineSource") as made:
            s.play(s.to("to-file"), "CTRL_Q")
            view = self.view(s)
            sent = self.submitted(s)
            del eng.looked[:], eng.listed[:]
            s.until(lambda: view.location == self.loc("a", "to-file"))
            s.until(lambda: len(view._lines) == 2)
            held = text.t("quick.link.text", target=text.shown(eng.HELD))
            self.assertEqual(view._lines, [text.t("quick.link"), held])
            s.play(s.to("to-folder"))
            s.until(lambda: view.location == self.loc("a", "to-folder"))
            s.until(lambda: len(view._lines) == 2)
            self.assertEqual(view._lines, [text.t("quick.link.folder"), held])
            made.assert_not_called()
        self.assertEqual(sent, [])
        self.assertFalse([x for x in eng.looked if x[1]])
        self.assertFalse([x for x in eng.listed if "to-" in x])

    def test_a_source_that_cannot_be_opened_says_why(self):
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        view = self.view(s)
        os.remove(self.path("a", "two.txt"))
        view._open(self.loc("a", "two.txt"), "two.txt", ())
        s.until(lambda: view.source.error is not None)
        self.assertTrue(s.play().find(text.error("not-found")))

    def test_a_member(self):
        self.zip(t__txt="plain words\n")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("t.txt"), "CTRL_Q")
        s.until(lambda: s.play().find("plain words"))

    def test_the_info_panel_takes_its_place(self):
        s = self.screen()
        s.play(s.to("one.txt"), "CTRL_Q")
        self.shows(s, "one.txt")
        view = self.view(s)
        s.play("CTRL_L")
        self.assertTrue(view._closed)
        self.assertIsNot(s.app.panels.covering, view)
        s.play("CTRL_Q", "TAB")
        self.assertIsInstance(s.app.panels.covering, QuickView)
        self.assertIs(s.pane, s.right)


class Counted(ViewCase):
    def test_a_count_ends_when_the_cursor_goes_on(self):
        """Quick view: the job that counts a folder is taken back."""
        s = self.screen()
        jobs = s.app.board.jobs
        for leave in ("DOWN", "CTRL_Q"):
            with self.subTest(leave=leave), \
                    mock.patch.object(jobs, "submit", return_value=4711) as submit, \
                    mock.patch.object(jobs, "cancel") as cancel, \
                    mock.patch.object(jobs, "forget") as forget:
                s.play(s.to("sub"), "CTRL_Q")
                view = s.app.panels.covering
                s.until(lambda: view._count == 4711)
                self.assertEqual(submit.call_args[0][0], "size")
                cancel.assert_not_called()
                s.play(leave)
                s.until(lambda: view._count is None)
                cancel.assert_called_once_with(4711)
                forget.assert_called_once_with(4711)
                if s.app.panels.covering is not None:
                    s.play("CTRL_Q")


class TreeOfFolders(ViewCase):
    """Ctrl+T and Alt+F10."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(TreePanel, "DELAY", 0.0)
        patch.start()
        self.addCleanup(patch.stop)

    def tree(self, s):
        self.assertIsInstance(s.app.panels.covering, TreePanel)
        return s.app.panels.covering

    def node(self, s):
        return self.tree(s).tree.selected()

    def on(self, s, at):
        """Run until the cursor of the tree and the panel are at ``at``."""
        return s.until(lambda: self.node(s) is not None and places.folded(
            self.node(s).location) == places.folded(at) and s.left.location == at)

    def test_it_drives_the_other_panel(self):
        s = self.screen()
        s.play("CTRL_T")
        self.on(s, self.loc("a"))
        self.assertIsNone(s.pane)               # the keys are the tree's
        s.until(lambda: self.node(s).state in ("open", "new"))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        s.play("RIGHT")
        self.on(s, self.loc("a", "sub"))
        self.assertIn("deep", s.names(s.left))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        s.play("DOWN")
        self.on(s, self.loc("a", "sub", "deep"))
        s.play("ESCAPE")
        self.assertIsNone(s.app.panels.covering)
        self.assertIs(s.pane, s.left)
        # one step takes the panel back to where it was before the tree
        s.play("ALT_LEFT")
        self.assertEqual(s.left.location, self.loc("a"))
        s.play("CTRL_T", "CTRL_T")
        self.assertIsNone(s.app.panels.covering)

    def test_a_held_folder_is_not_expanded(self):
        eng = self.counting()
        away = self.loc("a", "sub")
        eng.away.add(away)
        s = self.screen()
        s.play("CTRL_T")
        self.on(s, self.loc("a"))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        del eng.listed[:]
        s.play("DOWN")
        s.until(lambda: places.folded(self.node(s).location) == places.folded(away))
        s.play("RIGHT")
        node = self.node(s)
        s.until(lambda: node.state == "held")
        s.until(lambda: s.left.held)
        self.assertTrue(s.play().find("sub  ("))
        self.assertFalse(self.tree(s).tree.is_expanded(node))
        self.assertNotIn(away, eng.listed)
        # Enter asks; without a yes it stays held
        s.play("ENTER", asked(s), "ENTER")
        self.assertTrue(s.left.held)
        self.assertNotIn(away, eng.listed)
        s.play("ENTER", asked(s), *YES)
        s.until(lambda: not s.left.held)
        s.play("RIGHT")
        s.until(lambda: node.state == "open")
        self.assertEqual([n.name for n in node.kids], ["deep"])
        # what is below it was looked at without the yes before it was with it
        s.play("DOWN")
        self.on(s, self.loc("a", "sub", "deep"))
        s.play("RIGHT")
        s.until(lambda: node.kids[0].state not in ("new", "reading"))
        self.assertEqual(node.kids[0].state, "open")

    def test_a_folder_that_cannot_be_looked_at_is_not_read(self):
        eng = self.counting()
        eng.denied.add(self.loc("a", "sub"))
        s = self.screen()
        s.play("CTRL_T")
        self.on(s, self.loc("a"))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        node = self.node(s).kids[0]
        del eng.listed[:]
        self.tree(s).read(node)
        s.until(lambda: node.state != "reading")
        self.assertEqual((node.state, node.why), ("failed", text.error("permission")))
        self.assertEqual(eng.listed, [])

    def test_the_tree_in_an_archive_and_read_again(self):
        self.zip(**{"d1/x": "1", "d1/d2/y": "2"})
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", "CTRL_T")
        s.until(lambda: self.node(s) is not None and s.left.location.startswith("zip:"))
        s.play("ESCAPE", "CTRL_BACKSLASH", "ESCAPE")
        s = self.screen()
        s.play("CTRL_T")
        self.on(s, self.loc("a"))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        os.mkdir(self.path("a", "later"))
        s.play("CTRL_R")
        s.until(lambda: [n.name for n in self.node(s).kids] == ["later", "sub"])

    def test_find_folder(self):
        os.mkdir(self.path("a", "sub", "deep", "Subway"))
        linked = self.link(self.path("a", "sub"), os.path.join("a", "sublink"), True)
        eng = self.counting()
        look = FolderSearch(eng, core, self.loc("a"), "sub*")
        look.run()
        self.assertEqual(look.rows(), [self.loc("a", "sub")] +
                         [self.loc("a", "sublink")] * bool(linked is not False) +
                         [self.loc("a", "sub", "deep", "Subway")])
        self.assertEqual(look.looked, 4)        # a, sub, deep, Subway
        self.assertFalse([at for at in eng.listed if "sublink" in str(at)])
        s = self.screen()
        done = s.when(lambda: s.app.overlay is not None and not s.app.working)
        s.play("ALT_F10", s.shot, *list("sub") + ["ENTER", done, s.shot, "ESCAPE"])
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertTrue(s.shots[0].find(text.t("find.title")))
        self.assertTrue(s.shots[1].find("Subway"))
        s.play("ALT_F10", *list("deep") + ["ENTER", s.when(
            lambda: s.app.overlay is not None and not s.app.working), "ENTER"])
        self.assertEqual(s.left.location, self.loc("a", "sub", "deep"))
        self.assertEqual(s.app.working, 0)


    def test_find_folder_behind_a_link_that_leads_away(self):
        """From a panel that is there after a yes."""
        eng = self.counting()
        eng.away.add(self.loc("a", "sub"))
        pair = self.loc("a", "sub"), eng.HELD
        for away, found in (((), []), ((pair,), [self.loc("a", "sub", "deep")])):
            look = FolderSearch(eng, core, self.loc("a", "sub"), "deep", away=away)
            look.run()
            self.assertEqual(look.rows(), found)
        s = self.screen()
        s.play(s.to("sub"), "ENTER", asked(s), *YES)
        s.play("ALT_F10", *list("deep") + ["ENTER", s.when(
            lambda: s.app.overlay is not None and not s.app.working), "ENTER"])
        self.assertEqual(s.left.location, self.loc("a", "sub", "deep"))
        # the root of the drive is not behind that link
        s.play("CTRL_PGUP")
        stub = mock.Mock(over=True, found=[], **{"rows.return_value": []})
        for keys, top, away in (((), self.loc("a", "sub"), (pair,)),
                                (("TAB", "RIGHT"), core.loc_root(self.loc("a")), ())):
            with mock.patch("apps.connav.features.tree.FolderSearch", return_value=stub) as look:
                s.play("ALT_F10", "x", *keys + ("ENTER", "ESCAPE"))
            self.assertEqual((look.call_args[0][2], look.call_args[0][5]), (top, away))

    def test_many_folders_in_the_tree(self):
        """The rows are put together when the tree changes, not for a key."""
        for i in range(400):
            os.mkdir(self.path("a", "sub", "d%03d" % i))
            os.mkdir(self.path("a", "sub", "d%03d" % i, "in"))
        s = self.screen()
        s.play("CTRL_T")
        self.on(s, self.loc("a"))
        s.play("RIGHT")
        s.until(lambda: self.node(s).kids)
        panel = self.tree(s)
        panel._select(self.node(s).kids[0])
        s.play("RIGHT")
        s.until(lambda: len(self.node(s).kids) == 401)
        rows, asked, started = panel.tree.rows(), [], []
        real, work = panel.tree.children, s.app.work
        panel.tree.children = lambda node: asked.append(node) or real(node)
        s.play(*["DOWN"] * 20 + ["UP"] * 19)
        self.assertIs(panel.tree.rows(), rows)
        self.assertEqual(asked, [])
        # all of them at once: a few workers, and all is there at the end
        s.play("LEFT")
        panel.BATCH = 0.001             # one hands over some, and goes on
        s.app.work = lambda *a, **kw: started.append(s.app.working) or work(*a, **kw)
        try:
            s.play("*")
            s.until(lambda: not panel._wanted and not panel._readers)
        finally:
            s.app.work = work
        self.assertLess(len(started), 100)
        self.assertLessEqual(max(started), panel.READERS)
        self.assertEqual({kid.state for kid in self.node(s).kids}, {"open"})
        self.assertEqual(sum(len(kid.kids) for kid in self.node(s).kids), 400)


class ReadMany(ViewCase):
    """``engine.read_many``, with folders that are ready after some looks."""

    class Listing:
        def __init__(self, at, polls, log):
            self.at, self.polls, self.log, self.error = at, polls, log, None

        @property
        def loading(self):
            return self.polls > 0

        def poll(self):
            self.polls = max(0, self.polls - 1)
            return not self.polls               # there is news: it is read

        def count(self):
            return 1

        def rows(self, _lo, _hi):
            return [("in %s" % self.at, 0, 0, 0, 0)]

        def close(self):
            self.log.append("-" + self.at)

    def eng(self, **polls):
        log = []

        def listing(at, **_kw):
            log.append("+" + at)
            return self.Listing(at, polls.get(at, 1), log)
        return mock.Mock(listing=listing), log

    def open(self, log):
        now, most = 0, 0
        for word in log:
            now += 1 if word[0] == "+" else -1
            most = max(most, now)
        return now, most

    def test_the_next_ones_are_read_while_one_is_waited_for(self):
        eng, log = self.eng(a3=5)
        names = ["a%d" % i for i in range(30)]
        got = list(engine.read_many(eng, names, 5))
        self.assertEqual([at for at, _r, _e in got], names)
        self.assertEqual([rows[0][0] for _a, rows, _e in got], ["in " + n for n in names])
        self.assertEqual(self.open(log), (0, engine.AT_ONCE))

    def test_a_short_wait_does_not_sleep(self):
        eng, _log = self.eng(a=3)
        with mock.patch.object(engine, "_SPIN", 60.0), \
                mock.patch.object(engine.time, "sleep") as sleep:
            engine.read_rows(eng, "a", 5)
        self.assertEqual({c[0][0] for c in sleep.call_args_list}, {0})
        with mock.patch.object(engine, "_SPIN", -1.0), \
                mock.patch.object(engine.time, "sleep") as sleep:
            engine.read_rows(eng, "a", 5)
        self.assertGreater(min(c[0][0] for c in sleep.call_args_list), 0)

    def test_one_that_takes_too_long(self):
        """It says so; those that were ready behind it are not lost with it."""
        eng, log = self.eng(a=10 ** 9)
        got = list(engine.read_many(eng, ["a", "b"], 0.05))
        self.assertEqual((got[0][1], got[0][2][0]), ([], "timed-out"))
        self.assertEqual((got[1][1][0][0], got[1][2]), ("in b", None))
        self.assertEqual(self.open(log)[0], 0)

    def test_nothing_stays_open(self):
        eng, log = self.eng(a=10 ** 9)
        many = engine.read_many(eng, ["x", "b", "c"], 5)
        next(many)
        many.close()
        self.assertEqual(self.open(log)[0], 0)
        stop = []
        list(engine.read_many(eng, ["a"], 5, stop=lambda: stop.append(1) or len(stop) > 3))
        self.assertEqual(self.open(log)[0], 0)


class History(ViewCase):
    """Alt+F11."""

    def test_what_was_viewed_and_edited(self):
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "ESCAPE", s.to("two.txt"), "F4", "ESCAPE", "ALT_F11", s.shot,
               "ESCAPE")
        self.assertTrue(s.shots[0].find("one.txt"))
        self.assertEqual(s.app.documents.history.files,
                         [("edit", self.loc("a", "two.txt")), ("view", self.loc("a", "one.txt"))])
        s = self.again(self.loc("b"), self.loc("b"))
        s.play("ALT_F11", "ENTER")
        self.assertTrue(self.window(s).editing)
        self.assertEqual(self.window(s).location, self.loc("a", "two.txt"))
        s.play("ESCAPE", "ALT_F11", "DELETE", "ESCAPE")
        self.assertEqual(state.load("views")["files"], [["view", self.loc("a", "one.txt")]])

    def test_an_entry_that_leads_away_is_asked_about(self):
        eng = self.counting()
        away = self.loc("a", "sub")
        eng.away.add(away)
        state.save("views", {"version": 1, "files": [
            ["view", self.loc("a", "sub", "f.txt")], ["bad"], 3, ["other", "x"]]})
        s = self.screen()
        self.assertEqual(len(s.app.documents.history.files), 1)
        del eng.looked[:]
        s.play("ALT_F11", "ESCAPE")
        self.assertEqual(eng.looked, [])
        s.play("ALT_F11", "ENTER", asked(s), s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(text.t("view.ask.title")))
        self.assertNotIn(self.loc("a", "sub", "f.txt"), eng.reached)


def _large(case):
    """``case`` again on a large screen."""
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__doc__": case.__doc__})


for _case in (Viewing, Editing, Outside, Associations, Settings, Quick, Counted,
              TreeOfFolders, History):
    globals()[_case.__name__ + "Large"] = _large(_case)
del _case


if __name__ == "__main__":
    unittest.main()

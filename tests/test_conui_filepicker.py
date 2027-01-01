"""The dialogs of ``App.file_dialog`` (``filepicker._OpenPicker``, ``_SavePicker``
and ``_FolderPicker``).

Most tests hold the dialog object and hand it events one by one, with a frame
drawn after each, as the app does; a few run the whole modal loop. The folders
are real ones in a temporary folder. A slow or broken disk is a scanner or a
probe that waits on an event or raises. The home folders and drives are made
up, and CONUI_CONFIG points into the temporary folder.
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import filepicker, i18n, keyboard, pathfield, places  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.dialogs import match_filter  # noqa: E402
from console_ui.filepicker import _FolderPicker, _OpenPicker, _SavePicker  # noqa: E402
from console_ui.filesource import LocalDirSource  # noqa: E402
from console_ui.pathfield import PathInfo  # noqa: E402
from console_ui.places import Place  # noqa: E402
from console_ui.screen import Screen  # noqa: E402

from files_fakes import Links  # noqa: E402

NT = os.name == "nt"
SCANDIR = os.scandir
PROBE = pathfield.probe
ROOT = os.path.abspath(os.sep)


class Base(unittest.TestCase):
    """<dir>/box/ holds docs/inner.txt, src/deep/, README.md, app.py,
    notes.txt, server.log and .env."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="conui_fp_"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.patch(mock.patch.dict(os.environ, {
            "CONUI_CONFIG": os.path.join(self.dir, "conf", "config.json")}))
        lang = i18n.lang
        i18n.load("en")
        self.addCleanup(i18n.load, lang)
        self.box = os.path.join(self.dir, "box")
        self.home = os.path.join(self.dir, "home")
        for folder in ("box/docs", "box/src/deep", "home"):
            os.makedirs(os.path.join(self.dir, *folder.split("/")))
        for name in ("README.md", "app.py", "notes.txt", "server.log", ".env", "docs/inner.txt"):
            self.touch(name)
        self.patch(mock.patch.object(places, "known_folders",
                                     lambda **kw: [Place("home", self.home, "home")]))
        self.patch(mock.patch.object(places, "drives", lambda: [
            Place("drive", self.dir, "Q:", 212 * 2 ** 30)]))
        self.patch(mock.patch.object(places, "_memory", []))
        # a loaded machine must not turn a fast folder into a slow one
        self.grace(5)

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def grace(self, seconds):
        """How long the dialog and its field wait for the disk."""
        for module in (filepicker, pathfield):
            self.patch(mock.patch.object(module, "GRACE", seconds))

    def touch(self, name):
        path = self.at(name)
        with open(path, "w") as f:
            f.write("x")
        return path

    def at(self, *names):
        return os.path.join(self.box, *"/".join(names).split("/"))

    def root(self):
        """The root of the drive has the rows of ``box``."""
        self.patch(mock.patch.object(LocalDirSource, "_scandir", staticmethod(
            lambda path: SCANDIR(self.box if path == ROOT else path))))

    def scanner(self, fn):
        """``fn(path)`` before every scan: it may wait or raise."""
        def scan(path):
            fn(path)
            return SCANDIR(path)
        self.patch(mock.patch.object(LocalDirSource, "_scandir", staticmethod(scan)))

    def gate(self, *paths):
        """These folders do not answer until the event is set."""
        event = threading.Event()
        self.addCleanup(event.set)
        slow = {os.path.normcase(p) for p in paths}
        self.scanner(lambda path: os.path.normcase(path) in slow and event.wait(10))
        self.grace(0.02)
        return event

    def open(self, start=None, size=(120, 36), **kw):
        return Dialog(self, start or self.box, size, **kw)


class Dialog:
    """A dialog, its app, and the last frame."""

    def __init__(self, test, start, size=(120, 36), filters=None, name="", cls=_OpenPicker,
                 ask=False, links=True):
        self.app = App(cols=size[0], rows=size[1])
        self.d = cls(self.app, "Open file", start, filters, name, ask, links)
        self.app.overlay = self.d.draw
        test.addCleanup(self.close)
        self.stay = self.app._CONTINUE
        self.d.begin()
        self.draw()

    def close(self):
        self.d.over = True
        self.d.end()

    def draw(self):
        self.scr = Screen(self.app.cols, self.app.rows)
        self.scr.clear()
        self.d.draw(self.scr)
        return self.scr

    def key(self, *keys):
        """The answer to the last key."""
        for key in keys:
            got = self.d.handle(key)
            self.draw()
        return got

    def press(self, x, y, btn=0):
        got = self.d.handle(("MOUSE_DOWN", x, y, btn))
        self.d.handle(("MOUSE_UP", x, y, btn))
        self.draw()
        return got

    def pump(self):
        self.app._ingest([], time.monotonic())
        self.draw()

    def until(self, true):
        end = time.monotonic() + 10
        while not true():
            if time.monotonic() > end:
                raise AssertionError("timed out:\n" + self.text())
            time.sleep(0.002)
            self.pump()

    # -- what is on the screen
    def row(self, y):
        return "".join(self.scr.ch[self.scr._i(x, y)] for x in range(self.scr.cols))

    def text(self):
        return "\n".join(self.row(y) for y in range(self.scr.rows))

    def find(self, text):
        for y in range(self.scr.rows):
            x = self.row(y).find(text)
            if x >= 0:
                return x, y
        raise AssertionError("%r is not in\n%s" % (text, self.text()))

    @property
    def path_row(self):
        return self.row(self.d.lay.y + 1)

    @property
    def message(self):
        a = self.d.lay
        return self.row(a.message)[a.x + 1:a.x + a.w - 1].strip()

    @property
    def names(self):
        src = self.d.src
        return [src.row(i)[0] for i in range(src.count())]

    @property
    def cursor(self):
        return self.d.lst.current_name()

    def to(self, name):
        """The cursor to a row."""
        self.d.lst.set_cursor_name(name)
        self.draw()
        assert self.cursor == name, self.cursor


class Geometry(Base):
    def test_size_follows_the_screen(self):
        for size, want in (((200, 60), (110, 34)), ((120, 36), (96, 28))):
            d = self.open(size=size)
            self.assertEqual(d.d.geom(d.scr)[2:], want)
        d = self.open(size=(80, 24))
        x, y, w, h = d.d.geom(d.scr)
        self.assertTrue(0 <= x and x + w <= 80 and 0 <= y and y + h <= 24)
        self.assertEqual((w, h), (80, 20))
        d = self.open(size=(30, 9))
        self.assertEqual(d.d.geom(d.scr), (0, 0, 30, 9))
        self.assertIn("Cancel", d.text())

    def test_every_small_size_draws(self):
        filters = [("Text files", "*.txt"), ("All files", "*")]
        for size in ((6, 3), (12, 5), (20, 7), (30, 9), (40, 12), (60, 14), (72, 20)):
            with self.subTest(size=size):
                d = self.open(size=size, filters=filters)
                d.key("DOWN", "TAB", "x", "TAB", "TAB", "BACKTAB")
                self.assertIsNone(d.key("CTRL_Q"))

    def test_places_column_from_72_cells(self):
        d = self.open(size=(72, 24))
        self.assertIn("Places", d.text())
        self.assertIn("212.0 GB", d.text())
        d.key("BACKTAB")
        self.assertEqual(d.d.focus, "places")
        d = self.open(size=(71, 24))
        self.assertNotIn("Places", d.text())
        d.key("BACKTAB")
        self.assertEqual(d.d.focus, "ok")

    def test_the_places_go_when_the_screen_gets_narrow(self):
        d = self.open()
        d.key("BACKTAB")
        d.app.screen.resize(60, 20)
        d.app.cols, d.app.rows = 60, 20
        d.key("DOWN")
        self.assertEqual(d.d.focus, "body")

    def test_tab_order(self):
        d = self.open(filters=[("All files", "*")])
        seen = []
        for _ in range(7):
            seen.append(d.d.focus)
            d.key("TAB")
        self.assertEqual(seen, ["body", "field", "type", "hidden", "cancel", "ok", "places"])
        self.assertEqual(d.d.focus, "body")

    def test_the_title_moves_the_box_and_the_corner_resizes_it(self):
        d = self.open()
        x, y, w, h = d.d.geom(d.scr)
        for ev in (("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", x + 6, y + 1, 0),
                   ("MOUSE_UP", x + 6, y + 1, 0),
                   ("MOUSE_DOWN", x + w + 1, y + h, 0), ("MOUSE_DRAG", 0, 0, 0),
                   ("MOUSE_UP", 0, 0, 0)):
            d.d.handle(ev)
        self.assertEqual(d.d.geom(d.scr), (x + 2, y + 1, 30, 9))
        d.draw()


class PathRow(Base):
    def test_path_row_keeps_the_end(self):
        deep = self.box
        for i in range(8):
            deep = os.path.join(deep, "folder-number-%d" % i)
        os.makedirs(deep)
        d = self.open(deep, size=(80, 24))
        self.assertIn("… › ", d.path_row)
        self.assertIn(" › folder-number-7 ", d.path_row)
        self.assertNotIn("folder-number-0", d.path_row)
        x, y = d.find("folder-number-6")
        d.press(x + 2, y)
        self.assertEqual(d.d.cwd, os.path.dirname(deep))
        self.assertEqual(d.cursor, "folder-number-7")

    def test_the_path_starts_in_the_same_column_without_a_way_to_go(self):
        self.root()
        d = self.open(ROOT)
        self.assertRegex(d.path_row[d.d.lay.x + 2:], "^◂ ▸ ▴  [^ ]")
        d = self.open()
        self.assertRegex(d.path_row[d.d.lay.x + 2:], "^◂ ▸ ▴  [^ ]")

    def test_a_folder_longer_than_the_row_keeps_its_end(self):
        name = "a" * 60 + "-end"
        os.mkdir(self.at(name))
        d = self.open(self.at(name), size=(40, 20))
        self.assertIn("a-end", d.path_row)

    def test_the_arrows(self):
        d = self.open(self.at("docs"))
        x, y = d.find("◂ ▸ ▴")
        d.press(x, y)                   # there is no way back yet
        self.assertEqual(d.d.cwd, self.at("docs"))
        d.press(x + 4, y)
        self.assertEqual(d.d.cwd, self.box)
        d.press(x, y)
        self.assertEqual(d.d.cwd, self.at("docs"))
        d.press(x + 2, y)
        self.assertEqual(d.d.cwd, self.box)

    def test_a_right_click_there_does_nothing(self):
        d = self.open(self.at("docs"))
        x, y = d.find("▴")
        d.press(x, y, 2)
        self.assertEqual(d.d.cwd, self.at("docs"))


class Keys(Base):
    """One test for each row of the key table."""

    def test_enter(self):
        d = self.open()
        d.to("docs")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((d.d.cwd, d.cursor), (self.at("docs"), ".."))
        d.key("ENTER")                  # ".."
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "docs"))
        d.to("app.py")
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_double_click(self):
        d = self.open()
        for name in ("docs", "inner.txt"):
            x, y = d.find(name)
            self.assertIs(d.press(x, y), d.stay)
            got = d.press(x, y)
        self.assertEqual(got, self.at("docs/inner.txt"))

    def test_right_and_space(self):
        for key in ("RIGHT", " "):
            d = self.open()
            d.to("app.py")
            self.assertIs(d.key(key), d.stay)       # a file stays where it is
            self.assertEqual(d.d.cwd, self.box)
            d.to("docs")
            d.key(key)
            self.assertEqual(d.d.cwd, self.at("docs"))

    def test_left_and_backspace(self):
        for key in ("LEFT", "BACKSPACE"):
            d = self.open(self.at("src/deep"))
            d.key(key)
            self.assertEqual((d.d.cwd, d.cursor), (self.at("src"), "deep"))

    def test_alt_left_right_up(self):
        d = self.open()
        d.to("docs")
        d.key("ENTER", "ALT_UP")
        d.to("src")
        d.key("ENTER")
        d.key("ALT_LEFT", "ALT_LEFT")
        self.assertEqual(d.d.cwd, self.at("docs"))
        d.key("ALT_LEFT")
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "src"))
        d.key("ALT_LEFT")               # nothing before it
        self.assertEqual(d.d.cwd, self.box)
        d.key("ALT_RIGHT", "ALT_RIGHT", "ALT_RIGHT")
        self.assertEqual(d.d.cwd, self.at("src"))
        d.key("ALT_LEFT")
        d.to("docs")
        d.key("ENTER", "ALT_RIGHT")     # another way: the old one is gone
        self.assertEqual(d.d.cwd, self.at("docs"))

    def test_a_folder_that_is_gone_leaves_the_way_back(self):
        d = self.open()
        d.to("docs")
        d.key("ENTER", "ALT_UP")
        d.to("src")
        d.key("ENTER")                  # box, docs, box, src
        shutil.rmtree(self.at("docs"))
        d.key("ALT_LEFT", "ALT_LEFT")
        self.assertIn("No folder", d.message)
        self.assertEqual(d.d.cwd, self.box)
        # docs is dropped, and box is not there twice
        self.assertEqual((d.d.trail, d.d.at), ([self.box, self.at("src")], 0))
        d.key("ALT_RIGHT")
        self.assertEqual(d.d.cwd, self.at("src"))

    def test_back_goes_to_the_folder_before_the_one_that_is_gone(self):
        d = self.open()
        for path in (self.at("docs"), self.at("src")):
            d.d.go(path)
        shutil.rmtree(self.at("docs"))
        d.key("ALT_LEFT")
        self.assertEqual(d.d.cwd, self.at("src"))
        self.assertIn("No folder", d.message)
        d.key("ALT_LEFT")
        self.assertEqual((d.d.cwd, d.message), (self.box, ""))

    def test_forward_drops_a_folder_that_is_gone(self):
        d = self.open()
        for path in (self.at("src"), self.at("src/deep"), self.at("docs")):
            d.d.go(path)
        d.key("ALT_LEFT", "ALT_LEFT")
        shutil.rmtree(self.at("src/deep"))
        d.key("ALT_RIGHT")
        self.assertEqual(d.d.cwd, self.at("src"))
        d.key("ALT_RIGHT")
        self.assertEqual(d.d.cwd, self.at("docs"))

    def test_typing_finds_a_file(self):
        d = self.open()
        d.key("r")
        self.assertEqual(d.cursor, "README.md")
        self.assertIn("find: r ", d.path_row + " ")
        self.assertIs(d.key("ESCAPE"), d.stay)
        self.assertNotIn("find:", d.path_row)
        self.assertEqual(d.cursor, "README.md")
        self.assertIsNone(d.key("ESCAPE"))

    def test_backspace_shortens_the_search(self):
        self.touch("sea.txt")
        d = self.open()
        d.key("s", "e", "r")
        self.assertEqual(d.cursor, "server.log")
        d.key("BACKSPACE")
        self.assertIn("find: se", d.path_row)
        d.key("BACKSPACE", "BACKSPACE")
        self.assertNotIn("find:", d.path_row)
        self.assertEqual(d.d.cwd, self.box)
        d.key("BACKSPACE")
        self.assertEqual(d.d.cwd, self.dir)

    def test_a_letter_after_a_pause_starts_another_search(self):
        d = self.open()
        d.key("s")
        d.d.searched -= 5
        d.draw()
        self.assertIn("find: s", d.path_row)        # Backspace and Esc still mean it
        d.key("n")
        self.assertIn("find: n", d.path_row)
        self.assertEqual(d.cursor, "notes.txt")

    def test_space_after_a_pause_enters_the_folder(self):
        d = self.open()
        d.key("s", "r")
        self.assertEqual(d.cursor, "src")
        d.d.searched -= 5
        d.key(" ")
        self.assertEqual(d.d.cwd, self.at("src"))
        self.assertNotIn("find:", d.path_row)

    def test_backspace_keeps_the_search_going(self):
        self.touch("sea.txt")
        d = self.open()
        d.key("s", "e", "x")
        d.d.searched -= 5
        d.key("BACKSPACE", "a")
        self.assertIn("find: sea", d.path_row)
        self.assertEqual(d.cursor, "sea.txt")

    def test_down_ends_the_search_and_moves(self):
        d = self.open()
        d.key("n", "DOWN")
        self.assertNotIn("find:", d.path_row)
        self.assertEqual(d.cursor, "README.md")

    def test_a_space_belongs_to_a_running_search(self):
        self.touch("a b.txt")
        d = self.open()
        d.key("a", " ", "b")
        self.assertEqual(d.cursor, "a b.txt")

    def test_ctrl_r(self):
        d = self.open()
        self.touch("new.txt")
        self.assertNotIn("new.txt", d.text())
        d.key("CTRL_R")
        self.assertIn("new.txt", d.text())

    def test_hidden_switch(self):
        d = self.open()
        self.assertNotIn(".env", d.names)
        d.key("ALT_.")
        self.assertIn(".env", d.names)
        self.assertIn("[✗] Hidden", d.text())
        d.key("ENTER")                  # it stays on in the next folder
        d.to("box")
        d.key("ENTER")
        self.assertIn(".env", d.names)
        x, y = d.find("Hidden")
        d.press(x, y)
        self.assertNotIn(".env", d.names)
        self.assertEqual(d.d.focus, "hidden")
        d.key(" ")
        self.assertIn(".env", d.names)

    def test_ctrl_d_and_f7(self):
        d = self.open()
        d.key("CTRL_D")
        self.assertEqual(places.pins(), [self.box])
        d.key("F7")                     # only the Save dialog makes folders
        self.assertIs(d.key("DOWN"), d.stay)
        d.key("CTRL_D")
        self.assertEqual(places.pins(), [])

    def test_esc_closes(self):
        for key in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            self.assertIsNone(self.open().key(key))

    def test_marking_keys_do_nothing(self):
        d = self.open()
        d.to("app.py")
        d.key("INSERT", "+", "-", "*", "SHIFT_DOWN", "SHIFT_UP", "SHIFT_END", "KP_PLUS", "KP_STAR")
        self.assertEqual(d.d.lst.selected_count(), 0)
        self.assertEqual(d.cursor, "app.py")
        x, y = d.find("notes.txt")
        d.d.handle(("MOUSE_DOWN", x, y, 2))
        self.assertEqual(d.d.lst.selected_count(), 0)
        d.d.handle(("MOUSE_DRAG", x, y + 1, 2))
        d.d.handle(("MOUSE_UP", x, y + 1, 2))
        self.assertEqual(d.d.lst.selected_count(), 0)

    def test_a_column_title_sorts_and_the_order_stays(self):
        with open(self.at("docs/big.txt"), "w") as f:
            f.write("x" * 5000)
        d = self.open()
        x, y = d.find("Size")
        d.press(x, y)
        d.to("docs")
        d.key("ENTER")
        self.assertEqual(d.names, ["..", "inner.txt", "big.txt"])
        self.assertIn("Size▲", d.text())
        d.press(*d.find("Size"))
        self.assertEqual(d.names, ["..", "big.txt", "inner.txt"])


class Mouse(Base):
    def test_click_history(self):
        for i in range(60):
            self.touch("docs/%02d.txt" % i)
        d = self.open(self.at("docs"))
        lst = d.d.lst

        def click(row, btn=0):
            return d.press(lst.x + 2, lst.y + 1 + row, btn)

        for row in (1, 2, 1):
            self.assertIs(click(row), d.stay)
        click(1, 2)
        self.assertIs(click(1), d.stay)
        d.key("CTRL_R")
        self.assertIs(click(1), d.stay)
        d.d.handle(("MOUSE_DRAG", lst.x + 2, lst.y + 2, 0))
        self.assertIs(click(1), d.stay)
        d.press(lst.x + lst.w, lst.y + 2)           # the scrollbar
        d.draw()
        self.assertIs(click(1), d.stay)
        d.d.handle(("MOUSE_WHEEL_DOWN", lst.x + 2, lst.y + 2))
        d.draw()
        self.assertIs(click(1), d.stay)
        name = d.cursor
        self.assertEqual(click(1), self.at("docs", name))

    def test_two_clicks_far_apart_are_no_double_click(self):
        d = self.open()
        x, y = d.find("app.py")
        d.press(x, y)
        d.d.last = d.d.last[:2] + (d.d.last[2] - 5,)
        self.assertIs(d.press(x, y), d.stay)

    def test_the_scrollbar(self):
        for i in range(200):
            self.touch("docs/%03d.txt" % i)
        d = self.open(self.at("docs"))
        (x, y, h), total, per = d.d._bar()
        self.assertEqual("".join(d.row(y)[x]), "▲")
        self.assertEqual("".join(d.row(y + h - 1)[x]), "▼")
        d.press(x, y + h - 1)
        self.assertEqual(d.d.lst.top, 1)
        d.press(x, y + h - 2)
        self.assertEqual(d.d.lst.top, 1 + per)
        self.assertEqual(d.d.field.path, self.at("docs", d.cursor))
        thumb = next(r for r in range(y, y + h) if d.row(r)[x] == "█")
        for ev in (("MOUSE_DOWN", x, thumb, 0), ("MOUSE_DRAG", x, y + h, 0),
                   ("MOUSE_UP", x, y + h, 0)):
            d.d.handle(ev)
        d.draw()
        self.assertEqual(d.d.lst.top, total - per)

    def test_the_buttons(self):
        d = self.open()
        d.to("app.py")
        x, y = d.find("Cancel")
        self.assertLess(x, d.row(y).index("Open"))
        self.assertEqual(d.press(d.row(y).index("Open"), y), self.at("app.py"))
        self.assertIsNone(self.open().press(x, y))

    def test_the_open_button_on_the_row_of_the_parent(self):
        d = self.open()
        self.assertEqual(d.cursor, "..")
        x, y = d.find("Cancel")
        press = d.row(y).index("Open"), y
        d.press(*press)                 # the list has the focus
        self.assertEqual((d.d.cwd, d.message), (self.box, "This is a folder"))
        for part in ("ok", "field"):
            d.d.focus_on(part)
            d.key("ENTER")
            self.assertEqual((d.d.cwd, d.message), (self.box, "This is a folder"))
            d.press(*press)
            self.assertEqual((d.d.cwd, d.message), (self.box, "This is a folder"))
        for key in ("ENTER", "RIGHT", " "):
            d = self.open()
            d.key(key)
            self.assertEqual(d.d.cwd, self.dir)
        d = self.open()
        d.press(*d.find(".. "))
        d.press(*d.find(".. "))
        self.assertEqual(d.d.cwd, self.dir)

    def test_the_buttons_from_the_keyboard(self):
        d = self.open()
        d.to("docs")
        d.key("TAB", "TAB", "TAB", "TAB")
        self.assertEqual(d.d.focus, "ok")
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("docs"))
        d.key("BACKTAB")
        self.assertIsNone(d.key("ENTER"))


class TypedPath(Base):
    def typed(self, d, text):
        d.d.focus_on("field")
        d.key("END", "SHIFT_HOME", *text)
        return d

    def test_the_field_follows_the_cursor_without_a_mark(self):
        d = self.open()
        d.to("app.py")
        self.assertEqual(d.d.field.value, self.at("app.py"))
        d.key("DOWN")
        self.assertEqual(d.d.field.value, self.at("notes.txt"))
        d.to("docs")
        self.assertEqual(d.d.field.value, self.at("docs") + os.sep)
        self.assertIsNone(d.d.field.ok)
        self.assertNotIn("✓", d.text())

    def test_missing_path_says_so(self):
        d = self.typed(self.open(), "nope.txt")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Not found: nope.txt")
        self.assertIn("✗", d.text())
        d.key("BACKSPACE")
        self.assertNotIn("Not found", d.message)
        d = self.typed(self.open(), "nosuch/new.txt")
        d.key("ENTER")
        self.assertIn("No folder", d.message)

    def test_an_empty_field_says_so(self):
        for text in ("", "  "):
            d = self.typed(self.open(), "x")
            d.key("BACKSPACE", *text)
            self.assertIs(d.key("ENTER"), d.stay)
            self.assertEqual(d.message, "Enter a name")

    def test_a_relative_and_an_absolute_file(self):
        self.assertEqual(self.typed(self.open(), "docs/inner.txt").key("ENTER"),
                         self.at("docs/inner.txt"))
        self.assertEqual(self.typed(self.open(), self.at("app.py")).key("ENTER"),
                         self.at("app.py"))

    def test_a_folder_is_entered_and_typing_goes_on_there(self):
        d = self.typed(self.open(), "docs")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((d.d.cwd, d.d.focus), (self.at("docs"), "field"))
        self.assertEqual(d.key(*"inner.txt", "ENTER"), self.at("docs/inner.txt"))

    def test_tab_takes_the_dim_text_then_moves_on(self):
        d = self.typed(self.open(), "app")
        d.until(lambda: d.d.field.ghost)
        d.key("TAB")
        self.assertEqual((d.d.field.value, d.d.focus), ("app.py", "field"))
        d.key("TAB")
        self.assertEqual(d.d.focus, "hidden")

    def test_typed_text_stays_until_the_cursor_moves(self):
        d = self.typed(self.open(), "nope")
        d.key("CTRL_R", "TAB", " ")
        self.assertEqual(d.d.field.value, "nope")
        d.d.focus_on("body")
        d.key("DOWN")
        self.assertEqual(d.d.field.value, self.at("docs") + os.sep)

    def test_the_wheel_and_the_scrollbar_keep_typed_text(self):
        for i in range(60):
            self.touch("%02d.txt" % i)
        d = self.typed(self.open(), "nope")
        lst = d.d.lst
        before = d.cursor
        d.key(("MOUSE_WHEEL_DOWN", lst.x + 2, lst.y + 3))
        self.assertNotEqual(d.cursor, before)
        self.assertEqual((d.d.field.value, d.d.typed, d.d.focus), ("nope", True, "field"))
        (x, y, h), _total, _per = d.d._bar()
        d.press(x, y + h - 2)
        self.assertGreater(lst.top, 0)
        self.assertEqual((d.d.field.value, d.d.typed), ("nope", True))

    def test_a_drag_that_began_on_the_scrollbar_keeps_typed_text(self):
        for i in range(60):
            self.touch("%02d.txt" % i)
        d = self.typed(self.open(), "nope")
        lst = d.d.lst
        (x, y, h), _total, _per = d.d._bar()
        for row in (y + h - 1, y + h - 2):          # an arrow, the trough
            d.d.handle(("MOUSE_DOWN", x, row, 0))
            top = lst.top
            d.key(("MOUSE_DRAG", x - 5, y + 3, 0), ("MOUSE_UP", x - 5, y + 3, 0))
            self.assertEqual((d.d.field.value, d.d.typed, lst.top), ("nope", True, top))
        thumb = next(r for r in range(y, y + h) if d.row(r)[x] == "█")
        d.d.handle(("MOUSE_DOWN", x, thumb, 0))
        d.key(("MOUSE_DRAG", x, thumb + 3, 0), ("MOUSE_UP", x, thumb + 3, 0))
        self.assertEqual((d.d.field.value, d.d.typed), ("nope", True))
        d.d.handle(("MOUSE_DOWN", lst.x + 2, lst.y + 3, 0))     # a row
        d.key(("MOUSE_DRAG", lst.x + 2, lst.y + 4, 0), ("MOUSE_UP", lst.x + 2, lst.y + 4, 0))
        self.assertEqual((d.d.field.path, d.d.typed), (self.at(d.cursor), False))

    def test_the_present_folder_typed(self):
        d = self.typed(self.open(), ".")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((d.d.cwd, d.message), (self.box, "This is a folder"))

    def test_enter_on_the_text_of_the_cursor(self):
        d = self.open()
        d.key("TAB", "ENTER")           # the folder itself: nothing to do
        self.assertEqual(d.d.cwd, self.box)
        d.key("BACKTAB")
        d.to("app.py")
        d.key("TAB")
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_paste_goes_to_the_field_only(self):
        d = self.open()
        d.key(("PASTE", "x"))
        self.assertFalse(d.d.typed)
        d.key("TAB", ("PASTE", "app.py"))
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_a_file_that_went_away_is_not_returned(self):
        d = self.open()
        d.to("app.py")
        os.remove(self.at("app.py"))
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Not found: app.py")


class Folders(Base):
    def denied(self, *paths):
        bad = {os.path.normcase(p) for p in paths}

        def scan(path):
            if os.path.normcase(path) in bad:
                raise PermissionError(13, "Access is denied")
        self.scanner(scan)

    def test_unreadable_folder_says_so(self):
        self.denied(self.box)
        d = self.open()
        self.assertEqual(d.message, "Cannot read box: Access is denied")
        d.key("BACKSPACE")
        self.assertEqual(d.d.cwd, self.dir)
        self.assertEqual(d.message, "")

    def test_a_folder_that_cannot_be_opened_changes_nothing(self):
        self.denied(self.at("src"))
        d = self.open()
        d.to("src")
        src = d.d.src
        d.key("ENTER")
        self.assertEqual(d.message, "Cannot read src: Access is denied")
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "src"))
        self.assertIs(d.d.src, src)
        d.key("DOWN")
        self.assertEqual((d.message, d.cursor), ("", "app.py"))
        d.key("ALT_LEFT")               # it is not in the way back either
        self.assertEqual(d.d.cwd, self.box)

    def test_start_that_is_gone_opens_the_nearest_folder(self):
        d = self.open(self.at("docs/gone/further"))
        self.assertEqual(d.d.cwd, self.at("docs"))
        self.assertIn("inner.txt", d.text())

    def test_start_may_be_a_file(self):
        d = self.open(self.at("notes.txt"))
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "notes.txt"))
        self.assertEqual(d.key("ENTER"), self.at("notes.txt"))

    def test_name_selects_the_row(self):
        d = self.open(name="server.log")
        self.assertEqual(d.cursor, "server.log")
        self.assertEqual(self.open(name="nosuch").cursor, "..")

    def test_a_named_file_without_a_row_is_in_the_field(self):
        text = [("Text", "*.txt"), ("All", "*")]
        for name, filters in (("server.log", text), (".env", None)):
            with self.subTest(name=name):
                d = self.open(name=name, filters=filters)
                self.assertNotIn(name, d.names)
                self.assertEqual((d.d.focus, d.d.field.value), ("field", self.at(name)))
                self.assertEqual(d.key("ENTER"), self.at(name))
        d = self.open(name="server.log", filters=text)
        d.d.focus_on("body")
        d.key("DOWN")                   # the cursor counts again
        self.assertEqual((d.cursor, d.d.field.path), ("docs", self.at("docs")))
        d = self.open(name="nosuch.log", filters=text)      # there is no such file
        self.assertEqual((d.d.focus, d.cursor), ("body", ".."))

    @unittest.skipUnless(NT, "names that differ in case only are the same")
    def test_a_name_in_another_case_selects_the_row(self):
        d = self.open(name="SERVER.log")
        self.assertEqual((d.d.focus, d.cursor), ("body", "server.log"))
        self.assertEqual(d.key("ENTER"), self.at("server.log"))

    def test_a_name_belongs_to_its_own_folder(self):
        self.touch("docs/notes.txt")
        d = self.open(self.at("docs/gone"), name="notes.txt")
        self.assertEqual((d.d.cwd, d.cursor), (self.at("docs"), ".."))

    def test_a_named_file_without_a_row_on_a_slow_disk(self):
        for keys, value in (((), ".env"), (("DOWN",), "app.py"), (("TAB", "z"), "z")):
            with self.subTest(keys=keys):
                gate = threading.Event()
                self.addCleanup(gate.set)
                self.grace(0.02)
                real = os.path.isfile
                with mock.patch.object(os.path, "isfile",
                                       lambda path: gate.wait(10) and real(path)):
                    d = self.open(name=".env")
                    d.until(lambda: not d.d.src.loading)
                    d.d.focus_on("body")
                    if keys == ("DOWN",):
                        d.to("notes.txt")
                        d.key("UP")
                    elif keys:
                        d.key("TAB", "END", "SHIFT_HOME", "z")
                    gate.set()
                    if not keys:
                        d.until(lambda: d.d.focus == "field")
                    else:
                        for _ in range(20):
                            time.sleep(0.005)
                            d.pump()
                    self.assertEqual(os.path.basename(d.d.field.value), value)

    def test_the_open_folder_is_deleted(self):
        d = self.open(self.at("docs"))
        shutil.rmtree(self.at("docs"))
        d.key("CTRL_R")
        self.assertIn("No folder", d.message)
        self.assertIn("inner.txt", d.text())        # what is known stays, with the message
        d.key("DOWN")
        self.assertIn("No folder", d.message)
        d.key("BACKSPACE")
        self.assertEqual(d.d.cwd, self.box)
        self.assertNotIn("docs", d.names)

    def test_a_source_is_closed_when_it_is_left(self):
        d = self.open()
        first = d.d.src
        d.to("docs")
        d.key("ENTER")
        self.assertTrue(first._closed)
        d.close()
        self.assertTrue(d.d.src._closed)

    def test_filters_mean_what_they_did(self):
        for name in ("a.PYW", "Makefile", "noext", "x.py.txt"):
            self.touch(name)
        files = [n for n in os.listdir(self.box)
                 if os.path.isfile(self.at(n)) and not n.startswith(".")]
        for pattern in ("*.py;*.pyw", "Makefile", "*.*", "*"):
            d = self.open(filters=[("Some", pattern)])
            self.assertEqual({n for n in d.names if n not in ("..", "docs", "src")},
                             {n for n in files if match_filter(n, pattern)}, pattern)

    def test_the_type_filter(self):
        d = self.open(filters=[("Python files", "*.py"), ("All (*)", "*")])
        self.assertIn("Python files (*.py)", d.text())
        self.assertNotIn("notes.txt", d.text())
        d.key("TAB", "TAB", "RIGHT")
        self.assertIn("All (*) ", d.text())
        self.assertIn("notes.txt", d.text())
        d.key("LEFT")
        self.assertNotIn("notes.txt", d.text())

    def test_the_type_list_keeps_the_dialog_in_sight(self):
        d = self.open(filters=[("Python files", "*.py"), ("All files", "*")])
        seen = []

        def modal(handle, draw, **_kw):
            scr = Screen(d.app.cols, d.app.rows)
            scr.clear()
            draw(scr)
            seen.append("".join(scr.ch))
            return {"at": 1}

        x, y = d.find("Python files")
        with mock.patch.object(d.app, "modal", modal):
            d.press(x, y)
        self.assertIn("app.py", seen[0])
        self.assertIn("All files (*)", seen[0])
        self.assertIn("notes.txt", d.names)

    def test_wide_and_undecodable_names(self):
        names = ["日本語ファイル.txt", "z" * 90 + ".txt"]
        if not NT:
            names += [os.fsdecode(b"bad\xff.txt"), "tail ", "new\nline"]
        os.mkdir(self.at("names"))
        for name in names:
            self.touch("names/" + name)
        for name in names:
            with self.subTest(name=ascii(name)):
                d = self.open(self.at("names"))
                rules = [x for x, _k in ((d.d.lst.x + s, s) for s in d.d.lst._geo().seps)]
                y = d.d.lst.y + 1
                for row in range(y + 1, y + 1 + len(names)):    # below the cursor row
                    self.assertEqual([d.scr.ch[d.scr._i(x, row)] for x in rules], ["│"] * 3)
                d.to(name)
                self.assertEqual(d.key("ENTER"), os.path.join(self.at("names"), name))


class LinksInFolders(Base):
    """``links=False``: only what the user types goes to the system."""
    SAID = " is a link that is not followed here"

    def setUp(self):
        super().setUp()
        self.links = Links({self.at("far"): "dir", self.at("far.txt"): "file"}).start(self)

    def test_the_default_follows_them(self):
        d = self.open()
        d.to("far")
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("far"))

    def test_open(self):
        d = self.open(links=False)
        for name in ("far", "far.txt"):
            d.to(name)
            d.key("ENTER")
            self.assertEqual(d.message, name + self.SAID)
            d.d.press("ok")
            d.draw()
            self.assertEqual(d.message, name + self.SAID)
            d.key("RIGHT")
        d.key("CTRL_R")
        self.assertEqual((d.d.over, d.d.cwd, self.links.asked), (False, self.box, []))

    def test_a_function_says_yes(self):
        d = self.open(links=lambda path: path == self.at("far.txt"))
        d.to("far")
        d.key("ENTER")
        self.assertEqual(d.message, "far" + self.SAID)
        d.to("far.txt")
        d.key("ENTER")
        self.assertEqual((d.d.over, d.d.result), (True, self.at("far.txt")))
        self.assertEqual(set(self.links.asked), {self.at("far.txt")})

    def changing(self, **kw):
        """A dialog whose function follows what is not in ``self.no``."""
        self.no = set()
        return self.open(links=lambda path: path not in self.no, **kw)

    def refused(self, d, name, act):
        """``act()`` on a link that is not followed any more asks nothing."""
        del self.links.asked[:]
        act()
        d.draw()
        self.assertEqual(d.message, name + self.SAID)
        self.assertEqual((d.d.over, self.links.asked), (False, []))

    def test_a_folder_that_was_listed_as_followed(self):
        """The answer changes between the listing and the key."""
        for cls in (_OpenPicker, _SavePicker):
            d = self.changing(cls=cls)
            d.d.focus_on("body")
            d.to("far")
            self.assertTrue(d.d.lst.current()[filepicker.FLAGS] & filepicker.DIR)
            self.no.add(self.at("far"))
            for act in (lambda: d.key("ENTER"), lambda: d.key("RIGHT"),
                        lambda: [d.press(*d.find("far/")) for _ in range(2)]):
                self.refused(d, "far", act)
                self.assertEqual(d.d.cwd, self.box)
            if cls is _OpenPicker:
                self.refused(d, "far", lambda: d.d.press("ok"))
            self.no.clear()
            d.key("ENTER")
            self.assertEqual(d.d.cwd, self.at("far"))

    def test_behind_a_link_that_changed(self):
        """Every link on the way counts, for what is below it and the way back."""
        self.links.links[os.path.normcase(self.at("far", "in"))] = self.at("far", "in"), "dir"
        d = self.changing()
        d.to("far")
        d.key("ENTER")
        d.to("in")
        self.no.add(self.at("far"))
        self.refused(d, "in", lambda: d.key("ENTER"))
        self.refused(d, "far", lambda: d.key("CTRL_R"))
        self.refused(d, "far", lambda: d.d.make_folder(d.d.cwd) if self.name("new") else None)
        d.key("ALT_UP")
        self.assertEqual(d.d.cwd, self.box)
        self.refused(d, "far", lambda: d.key("ALT_LEFT"))

    def name(self, text):
        """What the box for the name of a new folder answers."""
        self.patch(mock.patch.object(App, "input_box", lambda *a, **kw: text))
        return True

    def turn(self, name):
        """The folder ``name`` that was listed is a link now, not followed."""
        at = self.at(name)
        self.links.links[os.path.normcase(at)] = at, "dir"
        self.no.add(at)
        del self.links.asked[:]

    def looked(self, d, *keys):
        """Keys in the field, until the look after the pause has answered."""
        d.key(*keys)
        d.until(lambda: d.d.field._answer is not None)

    def test_no_completion_through_a_link_the_dialog_put_there(self):
        for cls in (_OpenPicker, _FolderPicker):
            d = self.changing(cls=cls)
            if cls is _OpenPicker:
                d.to("docs")
            else:
                d.d.select(next(n for n, _d, _m in d.d.rows if n.path == self.at("docs")))
            self.turn("docs")
            d.d.focus_on("field")
            text = d.d.field.value
            self.assertEqual(text, os.path.join(self.at("docs"), ""))
            d.key("END", "DOWN")
            d.pump()
            self.assertEqual((d.d.field.value, self.links.asked), (text, []))
            self.looked(d, "a")             # the rest is still not the user's
            d.key("DOWN")
            d.pump()
            self.assertEqual((d.d.field.value, self.links.asked), (text + "a", []))
            d.key("ENTER")
            d.pump()
            self.assertIn(self.SAID, d.message)
            self.assertEqual((d.d.over, self.links.asked), (False, []))
            del self.links.links[os.path.normcase(self.at("docs"))]

    def test_a_relative_name_grants_no_folder_above_it(self):
        for cls in (_OpenPicker, _SavePicker, _FolderPicker):
            self.links.links[os.path.normcase(self.at("far", "in"))] = self.at("far", "in"), "dir"
            d = self.changing(cls=cls)
            if cls is _FolderPicker:
                d.d._reveal(self.at("far"))
            else:
                d.d.focus_on("body")
                d.to("far")
                d.key("ENTER")
            self.assertEqual(d.d.cwd, self.at("far"))
            self.no.add(self.at("far"))
            self.no.add(self.at("far", "in"))
            del self.links.asked[:]
            d.d.focus_on("field")
            d.key("END", "SHIFT_HOME", *"in")
            d.pump()
            d.key("ENTER")
            d.pump()
            self.assertIn(self.SAID, d.message)
            self.assertEqual((d.d.over, d.d.cwd, self.links.asked), (False, self.at("far"), []))
            self.no.remove(self.at("far"))  # the name itself was typed
            d.key("ENTER")
            d.pump()
            self.assertEqual(self.at("far", "in"), d.d.result if cls is _FolderPicker else d.d.cwd)

    def test_a_completed_name_is_not_a_typed_one(self):
        d = self.changing()
        d.d.focus_on("field")
        self.looked(d, "END", "SHIFT_HOME", *"doc")
        self.assertEqual(d.d.field.ghost, "s" + os.sep)
        d.key("END")
        self.assertEqual(d.d.field.value, "docs" + os.sep)
        self.turn("docs")
        d.key("ENTER")
        d.pump()
        self.assertEqual(d.message, "docs" + self.SAID)
        self.assertEqual((d.d.cwd, self.links.asked), (self.box, []))
        d.key("BACKSPACE", "BACKSPACE", "s", "ENTER")       # and now it is
        d.pump()
        self.assertEqual(d.d.cwd, self.at("docs"))

    def test_a_start_behind_a_link(self):
        start = self.at("far", "in")
        self.links.links[os.path.normcase(start)] = start, "dir"
        for cls in (_OpenPicker, _FolderPicker):
            del self.links.asked[:]
            d = self.open(cls=cls, start=start, links=lambda path: False)
            self.assertEqual((d.d.cwd, self.links.asked), (self.box, []))
            d = self.open(cls=cls, start=start, links=False)
            self.assertEqual(d.d.cwd, start)

    def test_a_place_nobody_picked_yet(self):
        seen = {}
        self.patch(mock.patch.object(places, "known_folders",
                                     lambda **kw: seen.update(kw) or []))
        self.open(links=False)
        device = "\\\\?\\" if NT else "/"         # begins like the path of a share
        self.assertEqual([seen["ask"](p) for p in (self.at("far"), device + self.box,
                                                   self.at("docs"))],
                         [False, False, True])
        self.assertEqual(self.links.asked, [])
        seen.clear()
        self.open()
        self.assertEqual(seen, {})

    def test_a_typed_folder_stays_open(self):
        d = self.changing()
        self.no.add(self.at("far"))
        d.d.focus_on("field")
        d.key("END", "SHIFT_HOME", *self.at("far"))
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("far"))
        d.key("CTRL_R")
        self.assertIsNone(d.d.src.error)

    def test_a_folder_of_the_tree_that_is_a_link_now(self):
        d = self.changing(cls=_FolderPicker)
        docs = self.at("docs")
        node = next(n for n, _depth, _more in d.d.rows if n.path == docs)
        self.links.links[os.path.normcase(docs)] = docs, "dir"
        self.no.add(docs)
        d.d.select(node)
        self.refused(d, "docs", lambda: d.key("RIGHT"))         # its row says so, too
        self.assertIn("no access", next(row for row in d.text().split("\n") if "docs/" in row))
        self.refused(d, "docs", lambda: d.key("ENTER"))
        self.assertIsNone(d.d.result)

    def test_a_typed_path_is_looked_up(self):
        d = self.open(links=False)
        d.d.focus_on("field")
        d.key("END", "SHIFT_HOME", *self.at("far.txt"))
        d.key("ENTER")
        self.assertEqual((d.d.over, d.d.result), (True, self.at("far.txt")))

    def test_an_undo_brings_back_no_typed_path(self):
        d = self.open(links=False)
        d.to("far.txt")
        d.d.focus_on("field")
        d.key("END", "x")
        d.key("CTRL_Z")
        self.assertEqual(d.d.field.path, self.at("far.txt"))
        self.assertTrue(d.d.typed)
        d.until(lambda: d.d.field._answer is not None)      # the look after the pause
        self.assertEqual(self.links.asked, [])
        d.key("ENTER")
        self.assertEqual(d.message, "far.txt" + self.SAID)
        self.assertEqual((d.d.over, self.links.asked), (False, []))

    def test_the_file_to_start_with(self):
        d = self.open(links=False, name="far.txt", filters=[("Python", "*.py")])
        self.assertNotIn("far.txt", d.names)
        self.assertEqual((d.d.typed, self.links.asked), (False, []))

    def test_save(self):
        d = self.open(cls=_SavePicker, links=False, name="far.txt")
        d.pump()
        d.key("ENTER")                          # the name of the caller
        self.assertEqual(d.message, "far.txt" + self.SAID)
        d.key("DOWN")
        for name in ("far.txt", "far"):         # the cursor puts it into the field
            d.to(name)
            d.d.sync()
            d.pump()
            d.key("ENTER")
            self.assertEqual(d.message, name + self.SAID)
        self.assertEqual((d.d.over, self.links.asked), (False, []))
        d.d.focus_on("field")
        d.key("END", "SHIFT_HOME", *"far.txt")
        d.key("ENTER")                          # now it is typed: the file is there
        d.key("ENTER")
        self.assertEqual((d.d.over, d.d.result), (True, self.at("far.txt")))

    def test_the_folder_picker(self):
        d = self.open(cls=_FolderPicker, links=False)
        self.assertNotIn("far", d.text())
        d.key("CTRL_R")
        self.assertEqual(self.links.asked, [])
        d.key("ENTER")
        self.assertEqual((d.d.over, d.d.result), (True, self.box))

    def test_the_dialog_passes_it_on(self):
        app = App(cols=100, rows=30)
        seen = []
        for mode, cls in (("open", _OpenPicker), ("save", _SavePicker), ("dir", _FolderPicker)):
            self.patch(mock.patch.object(cls, "run", lambda d: seen.append(d.links)))
            app.file_dialog("x", start=self.box, mode=mode)
            app.file_dialog("x", start=self.box, mode=mode, links=False)
        self.assertEqual(seen, [True, False] * 3)


class SlowDisk(Base):
    def test_a_blocked_folder_draws_and_closes(self):
        self.gate(self.box)
        d = self.open()
        self.assertEqual(d.message, "Loading… 0")
        self.assertIn("box", d.path_row)
        self.assertIsNone(d.key("ESCAPE"))

    def test_a_start_folder_nobody_can_find_yet(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        self.patch(mock.patch.object(filepicker, "_nearest",
                                     lambda path, name: gate.wait(10) and (path, name)))
        d = self.open()
        self.assertEqual(d.message, "Loading… 0")
        d.key("DOWN", "ENTER", "r", "BACKSPACE", "TAB", "ENTER", "CTRL_R", "ALT_.", "TAB")
        gate.set()
        d.until(lambda: "README.md" in d.text())
        self.assertIn(".env", d.names)
        d = self.open()
        self.assertIsNone(d.key("ESCAPE"))

    def test_the_user_does_not_wait_for_the_start_folder(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        self.patch(mock.patch.object(filepicker, "_nearest",
                                     lambda path, name: gate.wait(10) and (path, name)))
        d = self.open()
        d.key("ALT_UP")
        self.assertEqual(d.d.cwd, self.dir)
        gate.set()
        d.until(lambda: "box/" in d.text())
        d.pump()
        self.assertEqual(d.d.cwd, self.dir)

    def slow_start(self, result=None):
        """The start folder is not known until the event is set."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        self.patch(mock.patch.object(filepicker, "_nearest", lambda path, name: gate.wait(10)
                                     and (result or (path, name))))
        return gate

    def test_text_typed_before_the_start_folder_is_known(self):
        gate = self.slow_start()
        d = self.open()
        d.key("TAB", "END", "SHIFT_HOME", *"docs/inner.txt")
        gate.set()
        d.until(lambda: "README.md" in d.text())
        self.assertEqual((d.d.field.value, d.d.typed), ("docs/inner.txt", True))
        d.key("ENTER")
        d.until(lambda: d.d.over)
        self.assertEqual(d.d.result, self.at("docs/inner.txt"))

    def test_enter_on_a_start_file_before_its_folder_is_known(self):
        self.slow_start()
        d = self.open(self.at("notes.txt"))
        d.key("TAB", "ENTER")
        d.until(lambda: d.d.over)
        self.assertEqual(d.d.result, self.at("notes.txt"))

    def slow_root(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        self.patch(mock.patch.object(LocalDirSource, "_scandir", staticmethod(
            lambda path: gate.wait(10) and SCANDIR(self.box if path == ROOT else path))))
        return gate

    def test_a_slow_root_and_the_field(self):
        gate = self.slow_root()
        d = self.open(ROOT)
        self.assertEqual(d.d.field.value, ROOT)
        gate.set()
        d.until(lambda: not d.d.src.loading)
        self.assertEqual(d.cursor, "docs")
        self.assertEqual(d.d.field.value, os.path.join(ROOT, "docs", ""))

    def test_a_letter_before_the_rows_are_there(self):
        for slow, start in ((self.slow_root, ROOT), (self.slow_start, None),
                            (lambda: self.gate(self.box), None)):
            with self.subTest(start=start):
                gate = slow()
                d = self.open(start)
                d.key("s", "e")
                self.assertIn("find: se", d.path_row)
                gate.set()
                d.until(lambda: d.cursor == "server.log")
                self.assertIn("find: se", d.path_row)
                self.assertEqual(os.path.basename(d.d.field.path), "server.log")
                self.assertIs(d.key("ESCAPE"), d.stay)
                self.assertEqual(d.cursor, "server.log")

    def test_a_search_that_ended_before_the_rows_are_there(self):
        for keys in (("s", "ESCAPE"), ("s", "BACKSPACE"), ("s", "TAB", "BACKTAB")):
            gate = self.slow_root()
            d = self.open(ROOT)
            d.key(*keys)
            gate.set()
            d.until(lambda: "README.md" in d.text())
            self.assertEqual((d.cursor, d.d.lst.search_text), ("docs", None), keys)

    def test_a_slow_root_and_a_start_file(self):
        gate = self.slow_root()
        self.patch(mock.patch.object(filepicker, "_nearest", lambda *a: (ROOT, "app.py")))
        self.patch(mock.patch.object(pathfield, "probe", lambda path: PathInfo("file")))
        d = self.open(ROOT)
        gate.set()
        d.until(lambda: not d.d.src.loading)
        self.assertEqual((d.cursor, d.d.field.value), ("app.py", os.path.join(ROOT, "app.py")))
        d.key("TAB", "ENTER")
        d.until(lambda: d.d.over)
        self.assertEqual(d.d.result, os.path.join(ROOT, "app.py"))

    def test_a_slow_root_leaves_typed_text(self):
        gate = self.slow_root()
        d = self.open(ROOT)
        d.key("TAB", "END", "SHIFT_HOME", *"nope")
        gate.set()
        d.until(lambda: not d.d.src.loading)
        self.assertEqual((d.d.field.value, d.d.typed), ("nope", True))

    def test_a_slow_folder_of_the_history_that_is_gone(self):
        gate, bad = threading.Event(), set()
        self.addCleanup(gate.set)

        def scan(path):
            if path in bad:
                gate.wait(10)
                raise FileNotFoundError(2, "gone")
        self.scanner(scan)
        d = self.open()
        for path in (self.at("docs"), self.at("src")):
            d.d.go(path)
        bad.add(self.at("docs"))
        self.grace(0.02)
        d.key("ALT_LEFT")
        self.assertEqual(d.d.cwd, self.at("docs"))
        gate.set()
        d.until(lambda: d.d.cwd == self.at("src"))
        self.assertIn("No folder", d.message)
        self.assertEqual((d.d.trail, d.d.at), ([self.box, self.at("src")], 1))
        d.key("ALT_LEFT")
        self.assertEqual(d.d.cwd, self.box)

    def test_a_press_on_the_frame_takes_an_enter_back(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.patch(mock.patch.object(pathfield, "probe", lambda path: gate.wait(10)
                                     and PathInfo("file")))
        dialogs = [self.open(), self.open()]
        self.grace(0.02)
        for i, d in enumerate(dialogs):
            x, y, w, h = d.d.geom(d.scr)
            d.to("app.py")
            d.key("ENTER")
            self.assertEqual(d.message, "Checking…")
            d.press(*((x + 4, y), (x + w - 1, y + h - 1))[i])
            self.assertNotEqual(d.message, "Checking…")
            self.assertIsNone(d.d.waiting)

    def test_a_slow_folder_fills_in(self):
        gate = self.gate(self.at("docs"))
        d = self.open()
        d.until(lambda: not d.d.src.loading)
        d.to("docs")
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("docs"))
        self.assertEqual(d.message, "Loading… 0")
        d.key("DOWN", "RIGHT")          # there is only the way back yet
        d.until(lambda: not d.d.src.loading)
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "docs"))
        d.key("ENTER")
        gate.set()
        d.until(lambda: "inner.txt" in d.text())
        self.assertEqual(d.message, "")
        self.assertEqual(d.d.parked, {})

    def test_a_slow_folder_that_fails_goes_back(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def scan(path):
            if os.path.basename(path) == "src":
                gate.wait(10)
                raise PermissionError(13, "The network name is gone")
        self.scanner(scan)
        self.grace(0.02)
        d = self.open()
        d.until(lambda: not d.d.src.loading)
        d.to("src")
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("src"))
        gate.set()
        d.until(lambda: d.d.cwd == self.box)
        self.assertEqual(d.message, "Cannot read src: The network name is gone")
        self.assertEqual(d.cursor, "src")
        self.assertEqual((d.d.trail, d.d.at), ([self.box], 0))
        self.assertIn("README.md", d.text())
        d.key("DOWN")
        self.assertEqual(d.cursor, "app.py")

    def test_a_folder_that_never_answers_costs_one_thread(self):
        def scans():
            return sum(t.name == "dir-source" for t in threading.enumerate())

        gate = self.gate(self.at("docs"))
        d = self.open()
        d.until(lambda: not d.d.src.loading)
        before = scans()
        for _ in range(5):
            d.to("docs")
            d.key("ENTER", "ALT_.", "ALT_.", "CTRL_R")
            self.assertEqual(d.d.cwd, self.at("docs"))
            d.key("BACKSPACE")
            d.until(lambda: not d.d.src.loading)
            self.assertEqual(d.d.cwd, self.box)
        self.assertEqual(scans(), before + 1)
        d.close()
        gate.set()

    def test_the_switch_works_after_a_slow_scan(self):
        gate = self.gate(self.box)
        d = self.open()
        d.key("ALT_.")
        gate.set()
        d.until(lambda: ".env" in d.names)

    def test_enter_while_the_probe_is_open(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def probe(path):
            gate.wait(10)
            return PROBE(path)
        self.patch(mock.patch.object(pathfield, "probe", probe))
        first, second = self.open(), self.open()
        self.grace(0.02)
        for d in (first, second):
            d.to("app.py")
            self.assertIs(d.key("ENTER"), d.stay)
            self.assertEqual(d.message, "Checking…")
        self.assertIs(second.key("DOWN"), second.stay)
        self.assertNotIn("Checking", second.text())
        # the Up and the move of the pointer after a double click are no keys
        first.d.handle(("MOUSE_UP", 1, 1, 0))
        first.d.handle(("MOUSE_MOVE", 1, 1, 0))
        gate.set()
        first.until(lambda: first.d.over)
        self.assertEqual(first.d.result, self.at("app.py"))
        second.until(lambda: not second.d.field._open or all(
            j.done.is_set() for j in second.d.field._open))
        second.pump()
        self.assertFalse(second.d.over)
        self.assertEqual(second.d.field.value, self.at("notes.txt"))

    def test_esc_takes_an_enter_back_first(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.patch(mock.patch.object(pathfield, "probe", lambda path: gate.wait(10)
                                     and PathInfo("file")))
        d = self.open()
        self.grace(0.02)
        d.key("r")
        d.key("ENTER")
        self.assertEqual(d.message, "Checking…")
        self.assertIs(d.key("ESCAPE"), d.stay)
        self.assertIsNone(d.key("ESCAPE"))

    def test_a_late_answer_ends_the_modal_loop(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = pathfield.probe
        self.patch(mock.patch.object(pathfield, "probe",
                                     lambda path: gate.wait(10) and real(path)))
        app = App(cols=100, rows=30)
        app.repaint = lambda: app.overlay(Screen(100, 30))
        keys = ["r", "ENTER"]
        end = time.monotonic() + 20

        def pump(*_a, **_k):
            if keys:
                if keys[0] == "ENTER":
                    self.grace(0.02)
                return [keys.pop(0)]
            gate.set()
            time.sleep(0.005)
            return ["CTRL_Q"] if time.monotonic() > end else []

        with mock.patch.object(keyboard, "pump_input", pump):
            got = app.file_dialog("Open", start=self.box)
        self.assertEqual(got, self.at("README.md"))
        self.assertIsNone(app.overlay)


class Places(Base):
    def test_the_rows(self):
        places.set_pin(self.at("src"))
        places.add_recent(self.at("docs"))
        d = self.open()
        column = [d.row(y)[d.d.col.x:d.d.col.x + d.d.col.w].split()
                  for y in range(d.d.col.y, d.d.col.y + 8)]
        self.assertEqual(column, [["Places"], ["Home"], ["Pinned"], ["src"], ["Recent"], ["docs"],
                                  ["Drives"], ["Q:", "212.0", "GB"]])

    def test_enter_and_click_open_a_place(self):
        d = self.open()
        d.key("BACKTAB", "ENTER")
        self.assertEqual((d.d.cwd, d.d.focus), (self.home, "body"))
        d.press(*d.find("Q: "))
        self.assertEqual((d.d.cwd, d.d.focus), (self.dir, "body"))
        d.key("BACKTAB", "HOME", "DOWN", "DOWN", "UP")
        self.assertEqual(d.message, self.home)
        d.key(" ")
        self.assertEqual(d.d.cwd, self.home)

    def test_a_drive_that_is_not_ready(self):
        def scan(path):
            if path == self.dir:
                raise PermissionError(13, "The device is not ready")
        self.scanner(scan)
        d = self.open()
        d.press(*d.find("Q: "))
        self.assertIn("The device is not ready", d.message)
        self.assertEqual(d.d.cwd, self.box)
        self.assertIn("README.md", d.text())
        d.key("TAB", "DOWN", "ENTER")
        self.assertEqual(d.d.cwd, self.at("docs"))

    def test_a_pin_that_is_gone(self):
        gone = self.at("gone")
        places.set_pin(gone)
        d = self.open()
        with mock.patch.object(os, "stat", side_effect=AssertionError("asked the disk")):
            d.draw()
        d.press(*d.find("gone"))
        self.assertEqual(d.message, "No folder " + gone)
        self.assertEqual(d.d.cwd, self.box)

    def test_pin_from_the_keyboard_and_the_menu(self):
        d = self.open()
        d.key("CTRL_D")
        self.assertEqual(places.pins(), [self.box])
        self.assertIn("Pinned: box", d.message)

        def menu(app, x, y, items):
            self.assertEqual(len(items), 1)
            labels.append(items[0]["label"])
            items[0]["action"](app)

        labels = []
        with mock.patch.object(filepicker, "popup_menu", menu):
            d.press(*d.find("src/"), btn=2)
            self.assertEqual(places.pins(), [self.box, self.at("src")])
            d.press(*d.find("src/"), btn=2)
            d.press(*d.find("app.py"), btn=2)       # not for a file
            self.assertEqual(places.pins(), [self.box])
            col = d.d.col
            y = next(r for r in range(col.y, col.y + col.h)
                     if d.row(r)[col.x:col.x + col.w].strip() == "box")
            d.press(col.x + 3, y, btn=2)
        self.assertEqual(labels, ["Pin folder", "Unpin folder", "Unpin folder"])
        self.assertEqual(places.pins(), [])

    def test_delete_unpins(self):
        places.set_pin(self.at("src"))
        d = self.open()
        d.key("BACKTAB", "DELETE")      # Home: nothing to unpin
        self.assertEqual(places.pins(), [self.at("src")])
        d.key("DOWN", "DELETE")
        self.assertEqual(places.pins(), [])
        self.assertNotIn("Pinned", d.text().replace("Unpinned", ""))
        self.assertEqual(d.d.focus, "places")

    def test_a_pin_that_cannot_be_saved_says_so(self):
        want = "The pinned folders could not be saved"
        store = places.store_path()
        for pinned in ([], [self.box]):
            with self.subTest(pinned=pinned):
                if pinned:
                    os.rmdir(store)
                    places.set_pin(self.box)
                d = self.open()
                if pinned:
                    os.remove(store)
                os.makedirs(store)      # a folder in the place of the file
                with self.assertLogs("console_ui.places", "WARNING"):
                    d.key("CTRL_D")
                self.assertEqual((d.message, d.d.col.pins), (want, pinned))
                with self.assertLogs("console_ui.places", "WARNING"), mock.patch.object(
                        filepicker, "popup_menu",
                        lambda app, x, y, items: items[0]["action"](app)):
                    d.press(*d.find("src/"), btn=2)
                self.assertEqual((d.message, d.d.col.pins), (want, pinned))

    def test_recent_after_a_choice(self):
        d = self.open()
        d.to("app.py")
        d.key("ENTER")
        self.assertEqual(places.recent(), [self.box])
        with mock.patch.object(App, "recent_folders", "one"):
            d = self.open(self.at("docs"))
            d.to("inner.txt")
            d.key("ENTER")
        self.assertEqual(places.recent("one"), [self.at("docs")])
        self.assertEqual(places.recent(), [self.box])
        self.open().key("ESCAPE")
        self.assertEqual(places.recent(), [self.box])

    def test_slow_drives_come_later_and_the_cursor_stays(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.05)
        self.patch(mock.patch.object(places, "known_folders", lambda: gate.wait(10) and [
            Place("home", self.home), Place("desktop", self.home)]))
        d = self.open()
        d.until(lambda: "Q:" in d.text())
        self.assertNotIn("Home", d.text())
        d.key("BACKTAB")
        gate.set()
        d.until(lambda: "Desktop" in d.text())
        self.assertEqual(d.d.col.current().name, "Q:")

    def test_more_places_than_rows(self):
        for i in range(30):
            places.set_pin(self.at("p%02d" % i))
        d = self.open()
        col = d.d.col
        self.assertIn("▼", [d.row(col.y + col.h - 1)[col.x + col.w - 1]])
        d.key("BACKTAB", "END")
        self.assertIn("Q:", d.text())
        self.assertIn("▲", [d.row(col.y)[col.x + col.w - 1]])
        d.key("HOME")
        self.assertIn("Places", d.text())
        d.d.focus_on("body")
        for _ in range(3):
            d.d.handle(("MOUSE_WHEEL_DOWN", col.x + 1, col.y + 1))
        d.draw()
        self.assertNotIn("Places", d.text())
        self.assertEqual(d.cursor, "..")


class Save(Base):
    def open(self, start=None, size=(120, 36), **kw):
        return Dialog(self, start or self.box, size, cls=_SavePicker, **kw)

    def typed(self, d, text):
        """``text`` in place of what the field shows."""
        d.d.focus_on("field")
        if d.d.field.value:
            d.key("END", "SHIFT_HOME")
        d.key(*text)
        return d

    def button(self, d):
        """The text of the main button."""
        a = d.d.lay
        return d.row(a.buttons)[a.x + a.w - 14:a.x + a.w - 1].strip(" ►◄")

    def warned(self, d, name):
        """Is the warning for ``name`` on the screen, and the button with it?"""
        shown = d.message.startswith(name + " exists here (")
        self.assertEqual(self.button(d), "Replace" if shown else "Save", d.text())
        return shown

    def slow_probe(self):
        """The disk does not say what is at a path until the event is set."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.patch(mock.patch.object(pathfield, "probe",
                                     lambda path: gate.wait(10) and PROBE(path)))
        self.grace(0.02)
        return gate

    def ready(self, **kw):
        """A dialog whose folder is loaded, also when the disk is slow."""
        d = self.open(**kw)
        d.until(lambda: d.d.src is not None and not d.d.src.loading)
        return d

    # -- the name field ------------------------------------------------------
    def test_opens_in_the_name_field_with_the_stem_selected(self):
        d = self.open(name="report.md")
        self.assertEqual((d.d.focus, d.d.field.value), ("field", "report.md"))
        self.assertEqual(d.d.field.copy_text(), "report")
        self.assertIn("Name ", d.row(d.d.lay.field))
        d.key("x")
        self.assertEqual(d.d.field.value, "x.md")
        self.assertEqual(d.key("ENTER"), self.at("x.md"))
        for name, stem in ((".env", ".env"), ("a.tar.gz", "a.tar"), ("plain", "plain"), ("", "")):
            self.assertEqual(self.open(name=name).d.field.copy_text(), stem)

    def test_start_may_be_a_file(self):
        d = self.open(self.at("notes.txt"))
        self.assertEqual((d.d.cwd, d.cursor), (self.box, "notes.txt"))
        self.assertEqual((d.d.field.value, d.d.field.copy_text()), ("notes.txt", "notes"))
        d = self.open(self.at("notes.txt"), name="other.txt")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "other.txt"))

    def test_down_moves_to_the_list(self):
        d = self.open(name="report.md")
        self.assertEqual(d.cursor, "..")
        d.key("DOWN")
        self.assertEqual((d.d.focus, d.cursor), ("body", "docs"))
        d.key("TAB")
        f = d.d.field
        self.assertEqual((d.d.focus, f.value, f.caret, f.selection()),
                         ("field", "report.md", 9, None))
        d.key("UP")
        self.assertEqual((d.d.focus, d.cursor), ("body", ".."))

    def test_the_cursor_on_a_file_copies_its_name(self):
        d = self.open(name="report.md")
        d.key("DOWN", "DOWN", "DOWN")
        self.assertEqual((d.cursor, d.d.field.value), ("app.py", "app.py"))
        d.key("DOWN")
        self.assertEqual(d.d.field.value, "notes.txt")
        d.key("UP", "UP")               # a folder: the user's own name again
        self.assertEqual((d.cursor, d.d.field.value), ("src", "report.md"))
        d.press(*d.find("server.log"))
        self.assertEqual(d.d.field.value, "server.log")

    def test_a_name_that_would_mean_something_else(self):
        names = ["~"] + ([] if NT else ["~root", " x ", "bad\udcff.txt"])
        for name in names:
            self.touch(name)
        for name in names:
            with self.subTest(name=ascii(name)):
                d = self.open()
                d.press(*d.find("README.md"))
                d.to(name)
                d.d._moved()
                d.draw()
                self.assertEqual(d.d.field.path, self.at(name))
                self.assertEqual(d.key("ENTER"), self.at(name))

    def test_a_typed_name_comes_back_in_the_next_folder(self):
        d = self.typed(self.open(name="report.md"), "draft.md")
        d.key("DOWN")
        self.assertEqual((d.cursor, d.d.field.value), ("docs", "draft.md"))
        d.key("ENTER")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.at("docs"), "draft.md"))
        d.key("DOWN")
        self.assertEqual(d.d.field.value, "inner.txt")
        d.key("BACKSPACE")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "draft.md"))
        d.press(*d.find("README.md"))
        d.key("ALT_LEFT")               # the cursor is on inner.txt again
        self.assertEqual((d.cursor, d.d.field.value), ("inner.txt", "draft.md"))
        d.d.focus_on("ok")
        self.assertEqual(d.key("ENTER"), self.at("docs/draft.md"))

    def test_a_click_on_the_path_keeps_the_typed_name(self):
        d = self.typed(self.open(self.at("docs")), "sub/draft.md")
        x, y = d.find("› box ›")
        d.press(x + 3, y)
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "draft.md"))

    def test_the_name_of_a_folder_enters_it(self):
        d = self.typed(self.open(name="report.md"), "draft.md")
        d.key("TAB")
        self.typed(d, "docs")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((d.d.cwd, d.d.focus, d.d.field.value),
                         (self.at("docs"), "field", "draft.md"))
        self.typed(d, "last.md")        # replaced in one go: it was a name too
        self.typed(d, "..")
        d.key("ENTER")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "last.md"))
        self.typed(d, "src")
        d.key("DOWN")                   # not Enter: the name of a folder is no file name
        self.assertEqual(d.d.field.value, "last.md")

    def test_a_name_that_was_replaced_or_deleted_comes_back(self):
        gone = ["BACKSPACE"] * len("draft.md")
        for keys in (["END", "SHIFT_HOME", ("PASTE", "docs")],
                     ["END", *gone, *"docs"],
                     ["END", *gone, ("PASTE", "docs")],
                     ["END", "BACKSPACE", "LEFT", "RIGHT", *gone, *"docs"],
                     ["END", "BACKSPACE", "END", "SHIFT_HOME", *"docs"],
                     ["END", "SHIFT_HOME", "DELETE", *"docs"]):
            with self.subTest(keys=keys):
                d = self.typed(self.open(name="report.md"), "draft.md")
                d.key(*keys, "ENTER")
                self.assertEqual((d.d.cwd, d.d.field.value), (self.at("docs"), "draft.md"))

    def test_the_name_that_tab_completed_comes_back(self):
        d = self.typed(self.open(name="report.md"), "nox")
        d.key("BACKSPACE")
        d.until(lambda: d.d.field.ghost)
        d.key("TAB")
        self.assertEqual((d.d.field.value, d.d.focus), ("notes.txt", "field"))
        d.key("END", "SHIFT_HOME", *"docs", "ENTER")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.at("docs"), "notes.txt"))

    def test_text_the_user_did_not_type_does_not_come_back(self):
        d = self.open(name="report.md")
        d.press(*d.find("app.py"))
        d.d.focus_on("field")
        d.key("END", *["BACKSPACE"] * len("app.py"), *"docs", "ENTER")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.at("docs"), "report.md"))
        # what the user left standing is a name, not the longer one before it
        d = self.typed(self.open(name="report.md"), "draft.md")
        d.key("BACKSPACE", "BACKSPACE", "BACKSPACE", "TAB", "BACKTAB")
        d.key("END", *["BACKSPACE"] * len("draft"), *"docs", "ENTER")
        self.assertEqual((d.d.cwd, d.d.field.value), (self.at("docs"), "draft"))

    @unittest.skipUnless(NT, "names that differ in case only are the same")
    def test_the_name_of_a_folder_in_another_case(self):
        d = self.typed(self.open(name="report.md"), "DOCS")
        d.key("DOWN")                   # the disk was not asked yet
        self.assertEqual((d.d.fact, d.d.field.value), (None, "report.md"))

    def test_a_folder_that_cannot_be_entered_keeps_the_text(self):
        def scan(path):
            if os.path.basename(path) == "docs":
                raise PermissionError(13, "Access is denied")
        self.scanner(scan)
        d = self.typed(self.open(), "docs")
        d.key("ENTER")
        self.assertEqual(d.message, "Cannot read docs: Access is denied")
        self.assertEqual((d.d.cwd, d.d.field.value, d.d.typed), (self.box, "docs", True))

    def test_the_wheel_keeps_the_name(self):
        d = self.typed(self.open(), "draft.md")
        d.key(("MOUSE_WHEEL_DOWN", d.d.lst.x + 2, d.d.lst.y + 3))
        self.assertEqual((d.d.field.value, d.d.focus), ("draft.md", "field"))
        d = self.open(name="report.md")
        d.key(("MOUSE_WHEEL_DOWN", d.d.lst.x + 2, d.d.lst.y + 3))
        self.assertNotEqual(d.cursor, "..")
        self.assertEqual(d.d.field.value, "report.md")

    def test_the_field_takes_a_path(self):
        self.assertEqual(self.typed(self.open(), "src/new.txt").key("ENTER"),
                         self.at("src/new.txt"))
        self.assertEqual(places.recent(), [self.at("src")])
        path = os.path.join(self.home, "new.txt")
        self.assertEqual(self.typed(self.open(), path).key("ENTER"), path)
        d = self.typed(self.open(), "nosuch/new.txt")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "No folder " + self.at("nosuch"))
        self.assertEqual(d.d.field.value, "nosuch/new.txt")
        d = self.typed(self.open(), "nosuch/")
        d.key("ENTER")
        self.assertEqual(d.message, "No folder " + self.at("nosuch"))
        d = self.typed(self.open(), "nosuch/new.txt")
        d.until(lambda: d.message == "No folder " + self.at("nosuch"))     # without Enter

    def test_nothing_to_save(self):
        d = self.open()
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Enter a name")
        self.typed(d, ".")
        d.key("ENTER")
        self.assertEqual((d.d.cwd, d.message), (self.box, "This is a folder"))

    # -- an existing file ----------------------------------------------------
    def test_a_name_from_browse_gets_the_warning(self):
        f = pathfield.PathField(0, 0, 40, self.at("app.py"), "save")
        app = mock.Mock(spec=["file_dialog"])
        app.file_dialog.return_value = None
        f.browse_now(app)
        d = self.open(**{k: v for k, v in app.file_dialog.call_args[1].items()
                         if k in ("start", "name")})
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "app.py"))
        d.d.warned = None               # as if no frame had shown it
        self.assertIs(d.d.handle("ENTER"), d.stay)
        d.until(lambda: self.warned(d, "app.py"))
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_an_existing_file_warns_and_the_button_says_replace(self):
        os.utime(self.at("app.py"), (86400 * 365, 86400 * 365))
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(86400 * 365))
        for ask in (False, True):
            d = self.typed(self.open(ask=ask), "app.py")
            d.until(lambda: self.warned(d, "app.py"))
            self.assertEqual(d.message, "app.py exists here (1 B, %s). Saving replaces it." % when)
            d.key("2")
            self.assertFalse(self.warned(d, "app.py"))
            d.key("BACKSPACE")
            d.until(lambda: self.warned(d, "app.py"))

    def test_the_cursor_on_a_file_warns_at_once(self):
        gate = self.slow_probe()
        d = self.ready(name="new.txt")
        d.press(*d.find("app.py"))
        self.assertTrue(self.warned(d, "app.py"))
        d.to("src")
        d.d._moved()
        d.draw()
        self.assertEqual((d.message, self.button(d)), ("", "Save"))
        gate.set()

    def test_a_start_name_that_exists_warns(self):
        d = self.open(name="app.py")
        d.until(lambda: self.warned(d, "app.py"))
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_the_same_name_in_another_folder(self):
        d = self.open(name="inner.txt")
        d.until(lambda: d.d._info() is not None)
        self.assertFalse(self.warned(d, "inner.txt"))
        d.key("DOWN", "ENTER")
        self.assertEqual(d.d.cwd, self.at("docs"))
        d.until(lambda: self.warned(d, "inner.txt"))
        d.key("BACKSPACE")
        self.assertFalse(self.warned(d, "inner.txt"))

    def test_ctrl_r_looks_again(self):
        d = self.typed(self.open(), "late.txt")
        d.until(lambda: d.d._info() is not None)
        self.assertFalse(self.warned(d, "late.txt"))
        self.touch("late.txt")
        d.key("CTRL_R")
        d.until(lambda: self.warned(d, "late.txt"))
        os.remove(self.at("late.txt"))
        d.key("CTRL_R")
        d.until(lambda: not self.warned(d, "late.txt"))

    def test_enter_before_the_warning_does_not_return(self):
        gate = self.slow_probe()
        d = self.typed(self.ready(), "app.py")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((d.message, self.button(d)), ("Checking…", "Save"))
        gate.set()
        d.until(lambda: self.warned(d, "app.py"))
        self.assertFalse(d.d.over)
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_an_enter_taken_back_still_brings_the_warning(self):
        gate = self.slow_probe()
        d = self.typed(self.ready(), "app.py")
        d.key("ENTER")
        self.assertIs(d.key("ESCAPE"), d.stay)
        gate.set()
        d.until(lambda: self.warned(d, "app.py"))
        self.assertFalse(d.d.over)

    def every_way(self, d):
        """The ways to finish with app.py, each as events."""
        x, y = d.find("app.py")
        bx, by = d.find("Cancel")
        ok = d.d.lay.x + d.d.lay.w - 7, by
        click = [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]
        name = [*"app.py"]              # the field is empty
        return {
            "field": name + ["ENTER"],
            "row": ["DOWN", "DOWN", "DOWN", "ENTER"],
            "double click": click + click,
            "button": name + ["TAB", "TAB", "TAB", "ENTER"],
            "mouse": name + [("MOUSE_DOWN", *ok, 0)],
            "path": [*"docs/inner.txt", "ENTER"],
        }

    def test_no_way_returns_a_file_before_a_frame_with_the_warning(self):
        for way in self.every_way(self.open()):
            with self.subTest(way=way):
                d = self.open()
                want = self.at("docs/inner.txt" if way == "path" else "app.py")
                for ev in self.every_way(d)[way]:   # a batch: no frame in between
                    self.assertIs(d.d.handle(ev), d.stay)
                last = self.every_way(d)[way][-1]
                self.assertIs(d.d.handle(last), d.stay)     # nor a second time
                d.draw()
                self.assertTrue(self.warned(d, os.path.relpath(want, self.box).replace(
                    os.sep, "/")), d.text())
                self.assertEqual(d.d.handle("ENTER" if way != "mouse" else last), want)

    def test_a_double_click_with_frames_returns(self):
        d = self.open()
        x, y = d.find("app.py")
        self.assertIs(d.press(x, y), d.stay)
        self.assertTrue(self.warned(d, "app.py"))
        self.assertEqual(d.press(x, y), self.at("app.py"))

    def test_the_warning_of_another_file_does_not_count(self):
        d = self.open()
        d.press(*d.find("app.py"))
        self.assertTrue(self.warned(d, "app.py"))
        for ev in ("DOWN", "ENTER"):
            self.assertIs(d.d.handle(ev), d.stay)
        d.draw()
        self.assertTrue(self.warned(d, "notes.txt"))

    def test_a_file_that_appeared_after_the_look(self):
        d = self.typed(self.open(), "late.txt")
        d.until(lambda: d.d._info() is not None)
        self.touch("late.txt")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertTrue(self.warned(d, "late.txt"))
        self.assertEqual(d.key("ENTER"), self.at("late.txt"))

    def test_a_file_that_went_away_is_a_new_one(self):
        d = self.open()
        d.press(*d.find("app.py"))
        os.remove(self.at("app.py"))
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_a_warning_that_no_longer_holds(self):
        d = self.typed(self.open(), "app.py")
        d.until(lambda: self.warned(d, "app.py"))
        os.remove(self.at("app.py"))
        d.key("CTRL_R")
        d.until(lambda: not self.warned(d, "app.py"))
        self.touch("app.py")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertTrue(self.warned(d, "app.py"))
        self.assertEqual(d.key("ENTER"), self.at("app.py"))

    def test_the_same_path_in_another_form(self):
        d = self.typed(self.open(), "app.py")
        d.until(lambda: self.warned(d, "app.py"))
        d.key(" ")                      # the same path, but nothing is known about this text
        self.assertFalse(self.warned(d, "app.py"))
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertTrue(self.warned(d, "app.py"))

    def test_a_box_too_small_for_the_warning(self):
        for size, room in (((6, 3), False), ((12, 5), False), ((30, 9), True)):
            with self.subTest(size=size):
                d = self.open(size=size, name="app.py")
                d.until(lambda: d.d._info() is not None)
                got = d.key("ENTER", "ENTER")
                self.assertEqual(got, self.at("app.py") if room else d.stay)

    def test_a_message_over_the_warning(self):
        d = self.open()
        d.press(*d.find("app.py"))
        d.key("CTRL_D")
        self.assertIn("Pinned: box", d.message)
        self.assertEqual(self.button(d), "Save")
        d.key("CTRL_D")
        self.assertEqual(places.pins(), [])
        self.assertEqual(d.key("ENTER"), self.at("app.py"))     # it was on screen before

    def test_ask_overwrite(self):
        for ask, answer in ((True, True), (True, False), (False, None)):
            with self.subTest(ask=ask, answer=answer):
                d = self.typed(self.open(ask=ask), "app.py")
                with mock.patch.object(d.app, "confirm", return_value=answer) as confirm:
                    self.assertIs(d.key("ENTER"), d.stay)       # the warning first
                    self.assertEqual(confirm.call_count, 0)
                    got = d.key("ENTER")
                    self.assertEqual(confirm.call_count, int(ask))
                if answer is False:
                    self.assertIs(got, d.stay)
                    self.assertEqual((d.d.field.value, d.d.typed), ("app.py", True))
                    self.assertTrue(self.warned(d, "app.py"))
                else:
                    self.assertEqual(got, self.at("app.py"))
                with mock.patch.object(d.app, "confirm") as confirm:
                    self.assertEqual(self.typed(self.open(ask=ask), "new.py").key("ENTER"),
                                     self.at("new.py"))
                    self.assertEqual(confirm.call_count, 0)

    def test_the_question_after_a_late_answer(self):
        """The whole modal loop: the answer opens the question."""
        gate = self.slow_probe()
        app = App(cols=100, rows=30)
        frames = []

        def repaint():
            scr = Screen(100, 30)
            scr.clear()
            app.overlay(scr)
            frames.append("".join(scr.ch))

        app.repaint = repaint
        keys = ["DOWN", "r", "ENTER"]
        end = time.monotonic() + 20

        def pump(*_a, **_k):
            if keys:
                return [keys.pop(0)]
            gate.set()
            time.sleep(0.005)
            if "Yes" in frames[-1]:
                return ["y"]
            return ["CTRL_Q"] if time.monotonic() > end else []

        # the folder is loaded before the first key
        self.grace(5)
        with mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(pathfield, "GRACE", 0.02):
            got = app.file_dialog("Save", start=self.box, mode="save", ask_overwrite=True)
        self.assertEqual(got, self.at("README.md"))
        self.assertTrue(any("Checking…" in f for f in frames))
        self.assertIsNone(app.overlay)

    def test_a_long_name_leaves_room_for_the_warning(self):
        name = "n" * 100 + "-end.txt"
        self.touch(name)
        d = self.typed(self.open(size=(80, 24)), name)
        d.key("ENTER")
        self.assertRegex(d.message, r"^….*-end\.txt exists here \(.*\)\. Saving replaces it\.$")

    # -- names the system refuses --------------------------------------------
    def test_a_name_the_system_refuses(self):
        names = ["a\0b.txt"]
        if NT:
            names += ["a<b.txt", "a:b.txt", "ab:c.txt", "docs/a?b", "a\tb", self.at("a|b"),
                      self.at("notes.txt:x")]
        for name in names:
            with self.subTest(name=ascii(name)):
                d = self.open()
                d.d.focus_on("field")
                d.d.field.value = name
                d.d.typed = True
                self.assertIs(d.key("ENTER"), d.stay)
                self.assertRegex(d.message, r"^Not allowed in a name: ([<:?|]|\\x0[09])$")
                self.assertEqual(os.listdir(self.at("docs")), ["inner.txt"])
        path = os.path.join(self.home, "fine.txt")      # the colon of the drive is none
        self.assertEqual(self.typed(self.open(), path).key("ENTER"), path)

    @unittest.skipUnless(NT, "the characters Windows refuses")
    def test_probe_refuses_them_too(self):
        for name in ("ab:c", "notes.txt:stream", "a<b", "a\tb", "a*"):
            info = PROBE(self.at(name))
            self.assertEqual(info.kind, "bad", name)
            self.assertTrue(info.reason)
        self.assertEqual(PROBE(ROOT).kind, "dir")
        self.assertEqual(PROBE(self.at("notes.txt")).kind, "file")

    # -- a new folder --------------------------------------------------------
    def make(self, d, name, how="F7"):
        with mock.patch.object(d.app, "input_box", return_value=name) as box:
            d.key(how) if isinstance(how, str) else d.press(*how)
        self.assertEqual(box.call_args[0], ("New folder", "Name:"))
        return d

    def test_new_folder(self):
        d = self.make(self.typed(self.open(), "draft.md"), "made")
        self.assertTrue(os.path.isdir(self.at("made")))
        self.assertEqual((d.d.cwd, d.d.field.value, d.d.focus),
                         (self.at("made"), "draft.md", "field"))
        x, y = d.find("+ New folder  F7")
        self.assertEqual(y, d.d.lay.y + 1)
        self.make(d, "deeper", (x + 3, y))
        self.assertEqual(d.d.cwd, self.at("made/deeper"))
        d.key("DOWN")
        self.make(d, None)              # Esc in the box
        self.assertEqual((d.d.cwd, d.message), (self.at("made/deeper"), ""))

    def test_new_folder_by_keys_alone(self):
        app = App(cols=100, rows=30)
        app.repaint = lambda: app.overlay(Screen(100, 30))
        keys = ["F7", *"made", "ENTER", *"new.txt", "ENTER"]
        with mock.patch.object(keyboard, "pump_input",
                               lambda *_a, **_k: [keys.pop(0) if keys else "CTRL_Q"]):
            got = app.file_dialog("Save", start=self.box, mode="save")
        self.assertEqual(got, self.at("made/new.txt"))
        self.assertEqual(os.listdir(self.at("made")), [])

    def test_new_folder_that_cannot_be(self):
        d = self.typed(self.open(), "draft.md")
        for name, want in (("", "Enter a name"), ("  ", "Enter a name"),
                           ("..", "Not allowed in a name: .."), (".", "Not allowed in a name: ."),
                           ("a/b", "Not allowed in a name: /"),
                           ("docs", "docs exists here already"),
                           ("app.py", "app.py exists here already")) + (
                               (("a\\b", "Not allowed in a name: \\"),
                                ("a:b", "Not allowed in a name: :"),
                                ("C:", "Not allowed in a name: :")) if NT else ()):
            with self.subTest(name=name):
                self.make(d, name)
                self.assertEqual((d.message, d.d.cwd), (want, self.box))
        self.make(d, "a\0b")
        self.assertIn("Not allowed", d.message)
        with mock.patch.object(os, "mkdir", side_effect=PermissionError(13, "Access is denied")):
            self.make(d, "made")
        self.assertEqual(d.message, "Cannot create made: Access is denied")
        self.assertEqual((d.d.cwd, d.d.field.value, d.d.typed), (self.box, "draft.md", True))

    # -- the disk ------------------------------------------------------------
    def test_nothing_is_written(self):
        def guarded(real):
            def fn(path, *args, **kw):
                self.assertNotIn(str(path), (self.at("new.txt"), self.at("app.py")))
                return real(path, *args, **kw)
            return fn

        before = os.stat(self.at("app.py"))
        with mock.patch("builtins.open", guarded(open)), \
                mock.patch.object(os, "open", guarded(os.open)), \
                mock.patch.object(os, "access", side_effect=AssertionError("access")):
            self.assertEqual(self.typed(self.open(), "new.txt").key("ENTER"), self.at("new.txt"))
            self.assertEqual(self.typed(self.open(), "app.py").key("ENTER", "ENTER"),
                             self.at("app.py"))
        self.assertFalse(os.path.exists(self.at("new.txt")))
        after = os.stat(self.at("app.py"))
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

    def test_recent_after_a_choice(self):
        with mock.patch.object(App, "recent_folders", "save"):
            self.typed(self.open(), "docs/new.txt").key("ENTER")
        self.assertEqual(places.recent("save"), [self.at("docs")])
        self.assertEqual(places.recent(), [])

    def test_a_slow_start_folder(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        nearest = filepicker._nearest
        self.patch(mock.patch.object(filepicker, "_nearest",
                                     lambda *a: gate.wait(10) and nearest(*a)))
        first, second = self.open(name="report.md"), self.open(self.at("notes.txt"))
        third = self.typed(self.open(self.at("notes.txt")), "new.txt")
        self.assertEqual((first.d.field.value, first.message), ("report.md", "Loading… 0"))
        self.assertEqual(second.d.field.value, "")
        first.key("F7")                 # there is no folder yet
        gate.set()
        first.until(lambda: first.d.src is not None)
        self.assertEqual((first.d.field.value, first.d.field.copy_text()), ("report.md", "report"))
        second.until(lambda: second.d.src is not None)
        self.assertEqual((second.d.field.value, second.d.field.copy_text()), ("notes.txt", "notes"))
        third.until(lambda: third.d.src is not None)
        self.assertEqual((third.d.field.value, third.d.typed), ("new.txt", True))
        self.grace(5)
        self.assertEqual(third.key("ENTER"), self.at("new.txt"))

    def test_a_letter_before_the_start_folder_is_known(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.grace(0.02)
        nearest = filepicker._nearest
        self.patch(mock.patch.object(filepicker, "_nearest",
                                     lambda *a: gate.wait(10) and nearest(*a)))
        d = self.open(name="report.md")
        d.d.focus_on("body")
        d.key("s", "e")
        gate.set()
        d.until(lambda: d.cursor == "server.log")
        self.assertEqual(d.d.field.value, "server.log")
        self.assertTrue(self.warned(d, "server.log"))

    def test_a_folder_that_fails_while_an_enter_waits(self):
        gate, probed = threading.Event(), self.slow_probe()
        self.addCleanup(gate.set)

        def scan(path):
            if os.path.basename(path) == "src":
                gate.wait(10)
                raise PermissionError(13, "gone")
        self.scanner(scan)
        d = self.ready(name="new.txt")
        d.to("src")
        d.d.focus_on("body")
        d.key("ENTER")
        self.assertEqual(d.d.cwd, self.at("src"))
        d.d.focus_on("field")
        d.key("ENTER")
        self.assertEqual(d.message, "Checking…")
        gate.set()
        d.until(lambda: d.d.cwd == self.box)
        probed.set()
        d.until(lambda: d.d.waiting is None)
        self.assertFalse(d.d.over)      # neither box/new.txt nor src/new.txt
        self.assertEqual(d.message, "Cannot read src: gone")

    # -- the places ----------------------------------------------------------
    def place_row(self, d, name):
        """``(x, y)`` of the row ``name`` of the places column."""
        col = d.d.col
        for y in range(col.y, col.y + col.h):
            if d.row(y)[col.x:col.x + col.w].strip() == name:
                return col.x + 3, y
        raise AssertionError("%r is not in the places of\n%s" % (name, d.text()))

    def test_places_column_from_72_cells(self):
        d = self.open(size=(72, 24), name="report.md")
        self.assertIn("Places", d.text())
        self.assertIn("212.0 GB", d.text())
        d.key("BACKTAB", "BACKTAB")
        self.assertEqual(d.d.focus, "places")
        d = self.open(size=(71, 24), name="report.md")
        self.assertNotIn("Places", d.text())
        d.key("BACKTAB", "BACKTAB")
        self.assertEqual(d.d.focus, "ok")

    def test_a_click_on_a_place_keeps_the_typed_name(self):
        d = self.typed(self.open(name="report.md"), "draft.md")
        d.press(*d.find("Q: "))
        self.assertEqual((d.d.cwd, d.d.field.value), (self.dir, "draft.md"))
        d.press(*d.find("Home"))
        self.assertEqual((d.d.cwd, d.d.field.value), (self.home, "draft.md"))
        d.d.focus_on("ok")
        self.assertEqual(d.key("ENTER"), os.path.join(self.home, "draft.md"))

    def test_enter_on_a_place_keeps_the_given_name(self):
        d = self.open(name="report.md")
        d.key("BACKTAB", "BACKTAB", "ENTER")
        self.assertEqual((d.d.cwd, d.d.focus, d.d.field.value),
                         (self.home, "body", "report.md"))
        d.key("TAB")
        self.assertEqual(d.key("ENTER"), os.path.join(self.home, "report.md"))

    def test_a_place_after_a_file_under_the_cursor(self):
        d = self.open(name="report.md")
        d.press(*d.find("app.py"))
        self.assertEqual(d.d.field.value, "app.py")
        d.press(*d.find("Home"))
        self.assertEqual((d.d.cwd, d.d.field.value), (self.home, "report.md"))

    def test_the_place_of_the_folder_shown_keeps_the_typed_name(self):
        places.add_recent(self.box)
        d = self.open(name="report.md")
        d.press(*d.find("app.py"))
        self.typed(d, "draft.md")
        d.press(*self.place_row(d, "box"))
        self.assertEqual((d.d.cwd, d.d.field.value), (self.box, "draft.md"))

    def test_a_file_in_a_place_gets_the_warning(self):
        path = os.path.join(self.home, "report.md")
        with open(path, "w") as f:
            f.write("x")
        d = self.open(name="report.md")
        d.press(*d.find("Home"))
        d.until(lambda: self.warned(d, "report.md"))
        d.d.focus_on("ok")
        self.assertEqual(d.key("ENTER"), path)

    def test_pin_and_unpin(self):
        d = self.open()
        d.key("CTRL_D")
        self.assertEqual(places.pins(), [self.box])
        with mock.patch.object(filepicker, "popup_menu",
                               lambda app, x, y, items: items[0]["action"](app)):
            d.press(*self.place_row(d, "box"), btn=2)
            self.assertEqual(places.pins(), [])
            d.press(*d.find("src/"), btn=2)
        self.assertEqual(places.pins(), [self.at("src")])
        d.d.focus_on("places")
        d.key("HOME", "DOWN", "DELETE")
        self.assertEqual(places.pins(), [])

    def test_esc_in_the_places_closes(self):
        d = self.open(name="report.md")
        d.key("BACKTAB", "BACKTAB")
        self.assertEqual(d.d.focus, "places")
        self.assertIsNone(d.key("ESCAPE"))
        self.assertTrue(d.d.over)

    # -- the rest of the dialog ----------------------------------------------
    def test_every_small_size_draws(self):
        filters = [("Text files", "*.txt"), ("All files", "*")]
        for size in ((6, 3), (12, 5), (20, 7), (30, 9), (40, 12), (60, 14), (72, 20), (200, 60)):
            with self.subTest(size=size):
                d = self.open(size=size, filters=filters, name="app.py")
                d.key("DOWN", "DOWN", "DOWN", "TAB", "x", "TAB", "TAB", "BACKTAB")
                self.assertIsNone(d.key("CTRL_Q"))
        self.assertIn("Cancel", self.open(size=(30, 9)).text())

    def test_tab_order(self):
        d = self.open(filters=[("All files", "*")], name="report.md")
        seen = []
        for _ in range(7):
            seen.append(d.d.focus)
            d.key("TAB")
        self.assertEqual(seen, ["field", "type", "hidden", "cancel", "ok", "places", "body"])
        self.assertEqual(d.d.focus, "field")
        d.key("BACKTAB", "BACKTAB")
        self.assertEqual(d.d.focus, "places")
        d.key("BACKTAB")
        self.assertEqual(d.d.focus, "ok")

    def test_a_search_takes_the_place_of_the_new_folder(self):
        d = self.open()
        d.key("DOWN", "r")
        self.assertIn("find: r", d.path_row)
        self.assertNotIn("F7", d.path_row)
        self.assertEqual(d.d.field.value, "README.md")
        d.key("ESCAPE")
        self.assertIn("F7", d.path_row)

    def test_names_go_to_the_screen_safely(self):
        name = "a\u202ecod.exe"
        self.touch(name)
        d = self.open()
        d.press(*d.find("a\ufffdcod.exe"))
        self.assertTrue(self.warned(d, "a\ufffdcod.exe"))
        self.assertNotIn("\u202e", d.text())
        self.assertEqual(d.key("ENTER"), self.at(name))


class FolderDialog(Dialog):
    """A folder picker."""

    def __init__(self, test, start, size=(120, 36)):
        super().__init__(test, start, size, cls=_FolderPicker)

    @property
    def cursor(self):
        """The folder under the cursor; with "more" on its row "Load more"."""
        node, more = self.d.at
        return (node.path, "more") if more else node.path

    @property
    def names(self):
        """The rows, each name behind a dash for every level."""
        return ["-" * depth + ("(more)" if more else os.path.basename(node.path))
                for node, depth, more in self.d.rows]

    def to(self, path):
        for i, (node, _depth, more) in enumerate(self.d.rows):
            if node.path == path and not more:
                self.d.move(i)
                self.draw()
                return
        raise AssertionError("%r is not in %r" % (path, self.names))

    def line(self, name):
        """The row of the screen with the folder ``name`` in the tree."""
        a = self.d.lay
        for y in range(a.top, a.top + a.rows):
            text = self.row(y)[a.x + 1:a.x + a.w - 2]
            if text.strip(" ▸▾").startswith(name):
                return y
        raise AssertionError("%r is not in\n%s" % (name, self.text()))

    def click(self, name, dx=1):
        """A press on the name in the tree; ``dx=-2`` is its marker."""
        y = self.line(name)
        return self.press(self.row(y).index(name, self.d.lay.x + 1) + dx, y)


class FolderPicker(Base):
    """``mode="dir"``. Two made-up drives: the temporary folder and, sorted in
    front of it, another one, which holds films/ and music/."""

    def setUp(self):
        super().setUp()
        self.other = os.path.realpath(tempfile.mkdtemp(prefix="conui_fa_"))
        self.addCleanup(shutil.rmtree, self.other, True)
        for name in ("films", "music"):
            os.mkdir(os.path.join(self.other, name))
        self.anchor = filepicker._anchor
        self.patch(mock.patch.object(filepicker, "_anchor", self.made_up))
        self.patch(mock.patch.object(places, "drives", lambda: [
            Place("drive", self.other, "R:"), Place("drive", self.dir, "Q:")]))
        self.top, self.second = (os.path.basename(p) for p in (self.dir, self.other))

    def made_up(self, path):
        for top in (self.dir, self.other):
            if os.path.normcase(path + os.sep).startswith(os.path.normcase(top + os.sep)):
                return top
        return self.anchor(path)

    def open(self, start=None, size=(120, 36)):
        return FolderDialog(self, start or self.box, size)

    def disk(self, fn):
        """``fn(path)`` before every folder that is read: it may wait or raise."""
        def scan(path="."):
            fn(path)
            return SCANDIR(path)
        self.patch(mock.patch.object(os, "scandir", scan))

    def slow(self, *paths):
        """These folders are not read until the event is set."""
        event = threading.Event()
        self.addCleanup(event.set)
        self.disk(lambda path: path in paths and event.wait(10))
        self.grace(0.02)
        return event

    def deny(self, *paths):
        """These folders cannot be read; take one out to change that."""
        paths = set(paths)

        def scan(path):
            if path in paths:
                raise PermissionError(13, "Access is denied")
        self.disk(scan)
        return paths

    def pages(self, size):
        tree = filepicker.FolderTree
        self.patch(mock.patch.object(filepicker, "FolderTree",
                                     lambda *a, **kw: tree(*a, page_size=size, **kw)))

    def rest(self, d):
        """Everything that loads by itself is loaded."""
        d.until(lambda: not d.d.tree.waiting and d.d.tree.active is None)
        return d

    # -- the tree ------------------------------------------------------------
    def test_drives_are_the_roots_and_the_start_is_open(self):
        d = self.open(self.at("src"))
        self.assertEqual(d.names, [self.second, self.top, "-box", "--docs", "--src", "---deep",
                                   "-home"])
        self.assertEqual(d.cursor, self.at("src"))
        self.assertIn("▾ src/", d.row(d.line("src/")))
        self.assertIn("▸ " + self.second, d.row(d.line(self.second)))
        self.assertEqual(d.d.field.value, os.path.join(self.at("src"), ""))
        self.assertTrue(d.path_row.rstrip(" │").endswith(" › box › src"), d.path_row)
        self.assertNotIn("README", d.text())
        for gone in ("◂", "▴", "Hidden", "Places", "Stop"):
            self.assertNotIn(gone, d.text())

    def test_the_root_comes_from_the_path(self):
        root = self.anchor(self.box)
        self.assertEqual(os.path.dirname(root), root)
        self.assertTrue(self.box.startswith(root))
        self.assertEqual(self.anchor(root), root)
        if NT:
            self.assertEqual(self.anchor("\\\\server\\share\\a\\b"), "\\\\server\\share\\")

    def test_a_volume_below_a_root_is_no_root(self):
        self.patch(mock.patch.object(places, "drives", lambda: [
            Place("drive", self.dir, "/"), Place("drive", self.at("src"), "stick")]))
        self.assertEqual([r.path for r in self.open().d.tree.roots], [self.dir])

    @unittest.skipUnless(NT, "drives and shares")
    def test_shares_come_after_the_drives(self):
        real = os.stat

        def stat(path, *args, **kw):
            if str(path)[:2] == "\\\\" or str(path)[:1] in "QZ":
                raise OSError("not there")
            return real(path, *args, **kw)

        def scan(path):
            if path == "\\\\server\\share\\docs":
                raise PermissionError(13, "Access is denied")
            raise FileNotFoundError(2, "not there")
        self.patch(mock.patch.object(os, "stat", stat))
        self.patch(mock.patch.object(os, "scandir", scan))
        self.patch(mock.patch.object(filepicker, "_nearest", lambda path, name="": (path, name)))
        self.patch(mock.patch.object(places, "drives", lambda: [
            Place("drive", "Z:\\", "Z:"), Place("drive", "Q:\\", "Q:")]))
        d = self.open("\\\\server\\share\\docs")
        self.assertEqual([r.path for r in d.d.tree.roots],
                         ["Q:\\", "Z:\\", "\\\\server\\share\\"])
        self.assertIn("▸ Q: ", d.text())
        self.assertIn("▾ \\\\server\\share ", d.text())
        self.assertEqual(d.cursor, "\\\\server\\share\\docs")

    def test_roots_appear_when_the_drives_are_known(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        drives = places.drives
        self.patch(mock.patch.object(places, "drives", lambda: gate.wait(10) and drives()))
        self.grace(0.02)
        d = self.open()
        self.assertEqual((d.names[:2], d.cursor), ([self.top, "-box"], self.box))
        self.rest(d)
        self.assertEqual([r.path for r in d.d.tree.roots], [self.dir])
        d.key("DOWN")
        line = d.line("docs/")
        gate.set()
        d.until(lambda: len(d.d.tree.roots) == 2)
        self.assertEqual([r.path for r in d.d.tree.roots], [self.other, self.dir])
        self.assertEqual((d.cursor, d.d.field.path), (self.at("docs"),) * 2)
        self.assertEqual(d.line("docs/"), line + 1)     # all rows fit: nothing to scroll

    def test_rows_that_come_in_above_keep_the_cursor_on_its_line(self):
        for i in range(30):
            os.mkdir(self.at("a%02d" % i))
            os.mkdir(self.at("z%02d" % i))
        gate = self.slow(self.box)
        d = self.open(self.at("src"), size=(80, 24))
        d.until(lambda: d.d.tree.quiet and len(d.d.tree.roots) == 2)
        line = d.line("src/")
        gate.set()
        self.rest(d)
        self.assertEqual((d.cursor, len(d.names) > 60), (self.at("src"), True))
        self.assertEqual(d.line("src/"), line)

    # -- the key table -------------------------------------------------------
    def test_enter_returns_the_folder(self):
        d = self.open()
        self.assertEqual(d.key("ENTER"), self.box)
        d = self.open()
        self.assertEqual(d.key("DOWN", "ENTER"), self.at("docs"))

    def test_double_click_opens_and_closes(self):
        d = self.open()
        for want in (True, False, True):
            for _ in range(2):
                self.assertIs(d.click("src/"), d.stay)
            self.assertEqual("---deep" in d.names, want)
            self.assertEqual(d.cursor, self.at("src"))
            d.key("TAB", "BACKTAB")
        self.assertFalse(d.d.over)

    def test_right_and_space_open(self):
        for key in ("RIGHT", " "):
            d = self.open()
            d.to(self.at("src"))
            self.assertIs(d.key(key), d.stay)
            self.assertEqual((d.cursor, "---deep" in d.names), (self.at("src"), True))
            d.key(key)                  # it does not close it
            self.assertIn("---deep", d.names)

    def test_left(self):
        d = self.open(self.at("src"))
        d.key("LEFT")
        self.assertEqual((d.cursor, "---deep" in d.names), (self.at("src"), False))
        d.key("LEFT")
        self.assertEqual((d.cursor, "--src" in d.names), (self.box, True))
        d.key("LEFT", "LEFT")
        self.assertEqual((d.cursor, "--src" in d.names), (self.dir, False))
        d.key("LEFT", "LEFT")           # the root closes, then nothing is left to do
        self.assertEqual(d.cursor, self.dir)
        d = self.open(self.at("docs"))  # nothing is in it: nothing to close
        d.key("LEFT")
        self.assertEqual(d.cursor, self.box)

    def test_backspace(self):
        d = self.open(self.at("src"))
        d.key("BACKSPACE")
        self.assertEqual((d.cursor, "---deep" in d.names), (self.box, True))
        d.key("BACKSPACE", "BACKSPACE")
        self.assertEqual(d.cursor, self.dir)

    def test_keys_of_the_other_dialogs_do_nothing(self):
        d = self.open(self.at("src"))
        names = d.names
        self.assertIs(d.key("ALT_LEFT", "ALT_RIGHT", "ALT_UP", "CTRL_D", "INSERT", "F2"), d.stay)
        self.assertEqual((d.cursor, d.names, d.message), (self.at("src"), names, ""))
        self.assertEqual(places.pins(), [])

    def test_letters_find_a_row(self):
        os.mkdir(self.at("Desk"))
        d = self.open()
        d.key("d")
        self.assertEqual(d.cursor, self.at("Desk"))
        self.assertIn("find: d", d.path_row)
        d.key("o")
        self.assertEqual((d.cursor, d.d.field.path), (self.at("docs"),) * 2)
        d.key("BACKSPACE")
        self.assertIn("find: d", d.path_row)
        self.assertEqual(d.cursor, self.at("docs"))
        d.d.searched -= 5               # after a pause it is another search
        d.key("h")
        self.assertEqual(d.cursor, os.path.join(self.dir, "home"))
        d.key("BACKSPACE")
        self.assertNotIn("find:", d.path_row)
        d.key("d", "e", "e", "p")       # not among the rows shown
        self.assertNotIn("deep", os.path.basename(d.cursor))
        self.assertIs(d.key("ESCAPE"), d.stay)
        self.assertNotIn("find:", d.path_row)
        self.assertIsNone(d.key("ESCAPE"))

    def test_a_space_belongs_to_a_running_search(self):
        for name in ("my a", "my b"):
            os.mkdir(self.at(name))
        d = self.open()
        d.key("m", "y", " ", "b")
        self.assertEqual(d.cursor, self.at("my b"))
        d = self.open()
        d.key("s")
        d.d.searched -= 5
        d.key(" ")
        self.assertIn("---deep", d.names)

    def test_ctrl_r(self):
        d = self.open()
        os.mkdir(self.at("new"))
        os.rmdir(self.at("src/deep"))
        os.rmdir(self.at("src"))
        d.to(self.at("docs"))
        d.key("CTRL_R")                 # the folder under the cursor, no other
        self.assertIn("--src", d.names)
        d.key("LEFT", "CTRL_R")
        self.assertEqual((d.cursor, "--src" in d.names, "--new" in d.names),
                         (self.box, False, True))

    def test_ctrl_r_keeps_the_open_folders(self):
        d = self.open(self.at("src"))
        shutil.rmtree(self.at("docs"))
        d.key("BACKSPACE", "CTRL_R")
        self.assertEqual((d.cursor, "---deep" in d.names, "--docs" in d.names),
                         (self.box, True, False))
        self.deny(self.box)
        d.d.tree.scanner = os.scandir
        d.key("CTRL_R")
        self.assertIn("▾ box/  no access", d.row(d.line("box/")))
        self.assertIn("---deep", d.names)

    def test_a_folder_that_hangs_costs_one_thread(self):
        def scans():
            return sum(t.name == "folder-picker" for t in threading.enumerate())

        gate = self.slow(self.at("src"))
        d = self.open()
        self.rest(d)
        d.to(self.at("src"))
        before = scans()
        for _ in range(5):
            d.key("RIGHT")
            self.assertIn("Scanning…", d.row(d.line("src/")))
            self.assertIs(d.key("ESCAPE"), d.stay)
            self.assertNotIn("Scanning…", d.text())
        self.assertEqual(scans(), before + 1)
        d.key("RIGHT")
        d.to(self.other)
        d.key("RIGHT")                  # another drive does not wait
        d.until(lambda: "-films" in d.names)
        d.to(self.at("src"))
        d.key("RIGHT")
        gate.set()
        d.until(lambda: "---deep" in d.names)

    def test_ctrl_r_leaves_a_scan_alone(self):
        self.slow(self.box)
        d = self.open()
        worker = d.d.tree.worker
        d.key("CTRL_R", "CTRL_R")
        self.assertIs(d.d.tree.worker, worker)

    def test_hidden_switch(self):
        os.makedirs(self.at(".git/hooks"))
        d = self.open(self.at("src"))
        self.assertNotIn("--.git", d.names)
        d.key("ALT_.")
        self.assertEqual(d.names[d.names.index("-box"):][:5],
                         ["-box", "--.git", "--docs", "--src", "---deep"])
        self.assertEqual(d.cursor, self.at("src"))
        d.to(self.at(".git"))
        d.key("RIGHT", "DOWN")
        self.assertEqual(d.cursor, self.at(".git/hooks"))
        d.key("ALT_.")
        self.assertEqual((d.cursor, "---deep" in d.names), (self.box, True))
        self.assertNotIn("--.git", d.names)
        d = self.open(self.at(".git"))  # where the dialog starts is always shown
        self.assertEqual(d.cursor, self.at(".git"))
        d.key("LEFT", "LEFT")
        self.assertEqual(d.cursor, self.box)

    @unittest.skipUnless(NT, "the hidden attribute")
    def test_the_hidden_attribute(self):
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(self.at("docs"), 2)
        d = self.open()
        self.assertNotIn("--docs", d.names)
        d.key("ALT_.")
        self.assertIn("--docs", d.names)

    def test_esc_does_not_wait_for_parents(self):
        gate = self.slow(self.dir)
        d = self.open()
        d.until(lambda: d.d.tree.quiet)
        self.assertEqual(d.message, "")
        self.assertIsNone(d.key("ESCAPE"))
        gate.set()
        gate = self.slow(self.at("src"))
        d = self.open()
        d.until(lambda: "--src" in d.names)
        d.to(self.at("src"))
        d.key("RIGHT")
        self.assertIn("Scanning…", d.row(d.line("src/")))
        self.assertEqual(d.message, "Loading… 0")
        self.assertIs(d.key("ESCAPE"), d.stay)
        self.assertNotIn("Scanning…", d.text())
        self.assertIsNone(d.key("ESCAPE"))

    def test_esc_stops_the_scan_of_the_start_folder(self):
        gate = self.slow(self.box)
        d = self.open()
        self.assertEqual(d.message, "Loading… 0")
        self.assertIs(d.key("ESCAPE"), d.stay)
        self.assertEqual(d.message, "")
        gate.set()
        self.rest(d)                    # the parents go on
        self.assertIn("-home", d.names)
        self.assertIsNone(d.key("ESCAPE"))

    # -- folders that take their time or cannot be read ----------------------
    def test_a_folder_that_was_left_while_it_loaded(self):
        gate = self.slow(self.at("src"))
        d = self.open()
        d.until(lambda: "--src" in d.names)
        d.to(self.at("src"))
        d.key("RIGHT", "LEFT")
        self.assertEqual(d.cursor, self.at("src"))
        gate.set()
        d.key("RIGHT")
        d.until(lambda: "---deep" in d.names)
        self.assertNotIn("----(more)", d.names)

    def test_a_denied_folder_says_no_access_on_its_row(self):
        denied = self.deny(self.at("src"))
        d = self.open()
        self.assertNotIn("no access", d.text())         # nobody looked yet
        d.to(self.at("src"))
        d.key("RIGHT")
        self.assertIn("▸ src/  no access", d.row(d.line("src/")))
        self.assertEqual(d.message, "Cannot read src: Access is denied")
        d.key("UP")
        self.assertIn("no access", d.text())
        self.assertEqual(d.message, "")
        d.key("DOWN", "RIGHT")
        self.assertIn("no access", d.text())
        denied.clear()
        d.key("RIGHT")
        self.assertNotIn("no access", d.text())
        self.assertIn("---deep", d.names)

    def test_a_denied_parent_keeps_the_way_to_the_start(self):
        self.deny(self.box)
        d = self.open(self.at("src"))
        self.assertIn("▾ box/  no access", d.row(d.line("box/")))
        self.assertEqual((d.cursor, "---deep" in d.names, d.message), (self.at("src"), True, ""))

    def test_another_reason_is_shown_as_it_is(self):
        def scan(path):
            if path == self.at("src"):
                raise OSError(5, "The network name is gone")
        self.disk(scan)
        d = self.open(self.at("src"))
        self.assertIn("src/  The network name is gone", d.row(d.line("src/")))

    def test_a_drive_that_is_not_ready_is_not_denied(self):
        for number, want in ((21, "The device is not ready"), (32, "It is in use"),
                             (5, "no access")):
            error = PermissionError(13, want)
            error.winerror = number

            def scan(path, error=error):
                if path == self.at("src"):
                    raise error
            self.disk(scan)
            d = self.open(self.at("src"))
            self.assertIn("src/  " + want, d.row(d.line("src/")))

    def test_load_more(self):
        for i in range(5):
            os.mkdir(self.at("docs/%d" % i))
        self.pages(2)
        d = self.open(self.at("docs"))
        self.rest(d)

        def digits():
            return sum(name[-1].isdigit() and name[:3] == "---" for name in d.names)

        self.assertEqual((digits(), "---(more)" in d.names), (2, True))
        d.key("DOWN", "DOWN", "DOWN")
        self.assertEqual(d.cursor, (self.at("docs"), "more"))
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual((digits(), d.cursor), (4, (self.at("docs"), "more")))
        self.assertIs(d.press(*d.find("Load more")), d.stay)
        self.assertEqual((digits(), "---(more)" in d.names), (5, False))
        self.assertEqual(os.path.dirname(d.cursor), self.at("docs"))
        d = self.open(self.at("docs"))
        d.d.move(d.names.index("---(more)"))
        d.key("LEFT")
        self.assertEqual(d.cursor, self.at("docs"))

    def test_enter_twice_on_load_more_returns_nothing(self):
        for i in range(3):
            os.mkdir(self.at("docs/%d" % i))
        self.pages(2)
        d = self.open(self.at("docs"))
        self.rest(d)
        gate = self.slow(self.at("docs"))
        d.d.tree.scanner = os.scandir
        d.d.move(d.names.index("---(more)"))
        self.assertIs(d.key("ENTER", "ENTER"), d.stay)
        self.assertEqual(d.cursor, (self.at("docs"), "more"))
        self.assertEqual(d.row(d.d.lay.top + d.d.lst.sel - d.d.lst.top).count("Scanning…"), 1)
        gate.set()
        d.until(lambda: "---(more)" not in d.names)
        self.assertEqual(os.path.dirname(d.cursor), self.at("docs"))

    # -- the start folder ----------------------------------------------------
    def test_start_that_is_a_file_or_gone(self):
        self.assertEqual(self.open(self.at("notes.txt")).cursor, self.box)
        d = self.open(self.at("nope/deeper"))
        self.assertEqual((d.cursor, d.message), (self.box, ""))
        self.assertNotIn("nope", d.text())

    def slow_start(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        nearest = filepicker._nearest
        self.patch(mock.patch.object(filepicker, "_nearest",
                                     lambda *a: gate.wait(10) and nearest(*a)))
        self.grace(0.02)
        return gate

    def test_a_start_folder_nobody_can_find_yet(self):
        gate = self.slow_start()
        d = self.open(self.at("nope"))
        self.assertEqual(d.cursor, self.at("nope"))
        gate.set()
        d.until(lambda: d.cursor == self.box)
        self.rest(d)
        self.assertNotIn("nope", d.text())
        self.assertEqual(len(d.d.tree.roots), 2)

    def test_a_relative_path_typed_before_the_start_folder_is_known(self):
        gate = self.slow_start()
        d = self.typed(self.open(self.at("notes.txt")), "src")
        gate.set()
        d.until(lambda: d.cursor == self.box)
        self.assertEqual((d.d.field.value, d.d.field.path), ("src", self.at("src")))
        d.key("ENTER")
        d.until(lambda: d.d.over)
        self.assertEqual(d.d.result, self.at("src"))

    def test_the_user_does_not_wait_for_the_start_folder(self):
        gate = self.slow_start()
        found, answers = _FolderPicker._found, []
        self.patch(mock.patch.object(_FolderPicker, "_found",
                                     lambda d, got: answers.append(got) or found(d, got)))
        d = self.open(self.at("nope"))
        self.rest(d)
        d.to(self.other)
        d.key("RIGHT")
        d.until(lambda: "-films" in d.names)
        self.assertEqual(answers, [])
        gate.set()
        d.until(lambda: answers)
        self.assertEqual(answers, [(self.box, "")])
        self.assertEqual((d.cursor, "-films" in d.names), (self.other, True))

    # -- the field and the end -----------------------------------------------
    def typed(self, d, text):
        d.d.focus_on("field")
        d.key("END", "SHIFT_HOME", *text)
        return d

    def test_a_typed_path_is_checked(self):
        d = self.typed(self.open(), self.at("nope"))
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Not found: nope")
        self.assertIn("✗", d.row(d.d.lay.field))
        self.typed(d, self.at("app.py"))
        d.key("ENTER")
        self.assertEqual(d.message, "This is a file")
        self.typed(d, self.at("src/deep"))
        self.assertEqual(d.key("ENTER"), self.at("src/deep"))
        self.assertNotIn("---deep", d.names)            # it was not looked up in the tree
        d = self.typed(self.open(), "src")              # below the folder under the cursor
        self.assertEqual(d.key("ENTER"), self.at("src"))
        d = self.typed(self.open(), "")
        d.key("BACKSPACE")
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Enter a name")

    def test_the_field_follows_the_cursor_without_a_mark(self):
        d = self.open()
        d.key("DOWN")
        self.assertEqual(d.d.field.value, os.path.join(self.at("docs"), ""))
        self.assertNotRegex(d.row(d.d.lay.field), "[✓✗]")
        self.typed(d, "zz")
        d.d.focus_on("body")
        d.key("DOWN")
        self.assertEqual((d.d.field.path, d.d.typed), (self.at("src"), False))

    def test_the_wheel_keeps_typed_text_and_its_meaning(self):
        d = self.typed(self.open(), "src")
        a = d.d.lay
        for _ in range(3):
            d.d.handle(("MOUSE_WHEEL_UP", a.x + 5, a.top + 1))
        d.draw()
        self.assertEqual((d.d.field.value, d.d.field.path), ("src", self.at("src")))
        self.assertEqual(d.key("ENTER"), self.at("src"))

    def test_enter_in_the_tree_takes_the_row_not_the_text(self):
        d = self.typed(self.open(), "nope")
        d.d.focus_on("body")
        self.assertEqual(d.key("ENTER"), self.box)

    def test_a_folder_that_went_away_is_not_returned(self):
        d = self.open()
        d.to(self.at("docs"))
        shutil.rmtree(self.at("docs"))
        self.assertIs(d.key("ENTER"), d.stay)
        self.assertEqual(d.message, "Not found: docs")

    def test_no_folder_is_returned_unchecked(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        dialogs = [self.open() for _ in range(4)]
        self.patch(mock.patch.object(pathfield, "probe",
                                     lambda path: gate.wait(10) and PROBE(path)))
        self.grace(0.02)
        for d in dialogs:
            d.key("DOWN")
        dialogs[1].d.focus_on("ok")
        self.typed(dialogs[2], self.at("src"))
        for d in dialogs:
            self.assertIs(d.key("ENTER"), d.stay)
            self.assertEqual(d.message, "Checking…")
        dialogs[3].key("DOWN")
        self.assertNotIn("Checking", dialogs[3].text())
        gate.set()
        for d, want in zip(dialogs, ("docs", "docs", "src")):
            d.until(lambda: d.d.over)
            self.assertEqual(d.d.result, self.at(want))
        dialogs[3].until(lambda: all(j.done.is_set() for j in dialogs[3].d.field._open))
        dialogs[3].pump()
        self.assertFalse(dialogs[3].d.over)

    def test_a_segment_moves_the_cursor(self):
        d = self.open(self.at("src/deep"))
        x, y = d.find("› box ›")
        self.assertEqual(y, d.d.lay.y + 1)
        self.typed(d, "zz")
        self.assertIs(d.press(x + 3, y), d.stay)
        self.assertEqual((d.cursor, d.d.field.path), (self.box, self.box))
        self.assertIn("---deep", d.names)

    # -- a new folder --------------------------------------------------------
    def make(self, d, name, how="F7"):
        with mock.patch.object(d.app, "input_box", return_value=name) as box:
            d.key(how) if isinstance(how, str) else d.press(*how)
        self.assertEqual(box.call_count, 1)
        return d

    def test_new_folder_is_selected(self):
        d = self.open()
        d.to(self.at("src"))            # closed, and never read
        self.make(d, "made")
        self.assertTrue(os.path.isdir(self.at("src/made")))
        self.assertEqual((d.cursor, d.d.field.path), (self.at("src/made"),) * 2)
        self.rest(d)
        self.assertIn("---deep", d.names)
        self.make(d, "deeper", d.find("+ New folder"))
        self.assertEqual((d.cursor, d.d.focus), (self.at("src/made/deeper"), "body"))
        self.make(d, ".dot")            # hidden, but the user made it
        self.assertEqual(d.cursor, self.at("src/made/deeper/.dot"))
        self.assertEqual(d.key("ENTER"), self.at("src/made/deeper/.dot"))

    def test_new_folder_by_keys_alone(self):
        app = App(cols=100, rows=30)
        app.repaint = lambda: app.overlay(Screen(100, 30))
        keys = ["DOWN", "F7", *"made", "ENTER", "ENTER"]
        with mock.patch.object(keyboard, "pump_input",
                               lambda *_a, **_k: [keys.pop(0) if keys else "CTRL_Q"]):
            got = app.file_dialog("Folder", start=self.box, mode="dir")
        self.assertEqual(got, self.at("docs/made"))
        self.assertTrue(os.path.isdir(got))

    def test_new_folder_that_cannot_be(self):
        d = self.typed(self.open(), "zz")
        self.make(d, "docs")
        self.assertEqual((d.message, d.cursor, d.d.field.value),
                         ("docs exists here already", self.box, "zz"))
        self.make(d, None)
        self.assertEqual((d.message, d.cursor), ("", self.box))

    # -- the mouse -----------------------------------------------------------
    def test_a_click_on_the_marker(self):
        d = self.open()
        self.assertIs(d.click("src/", -2), d.stay)
        self.assertEqual((d.cursor, "---deep" in d.names), (self.at("src"), True))
        d.click("src/", -2)
        self.assertNotIn("---deep", d.names)

    def test_clicks_that_choose_nothing(self):
        d = self.open()
        d.click("docs/")
        d.click("src/")                 # another row: no double click
        d.click("docs/")
        self.assertEqual((d.cursor, d.d.over), (self.at("docs"), False))
        a = d.d.lay
        d.press(a.x + 5, a.top + a.rows - 1)            # below the last row
        x, y = d.row(d.line("src/")).index("src/"), d.line("src/")
        d.press(x, y, 2)
        self.assertEqual(d.cursor, self.at("docs"))

    def test_the_scrollbar_and_a_drag(self):
        for i in range(60):
            os.mkdir(self.at("a%02d" % i))
        d = self.open(size=(80, 24))
        a = d.d.lay
        d.press(a.x + a.w - 2, a.top + a.rows - 2)      # the trough
        self.assertGreater(d.d.lst.top, 0)
        self.assertNotEqual(d.cursor, self.box)
        y = a.top + 2
        d.d.handle(("MOUSE_DOWN", a.x + 10, y, 0))
        first = d.cursor
        d.d.handle(("MOUSE_DRAG", a.x + 10, y + 2, 0))
        d.d.handle(("MOUSE_UP", a.x + 10, y + 2, 0))
        d.draw()
        self.assertNotEqual(d.cursor, first)
        self.assertEqual(d.d.field.path, d.cursor)

    # -- the rest of the dialog ----------------------------------------------
    def test_tab_order_and_buttons(self):
        d = self.open()
        seen = []
        for _ in range(5):
            seen.append(d.d.focus)
            d.key("TAB")
        self.assertEqual((seen, d.d.focus), (["body", "field", "new", "cancel", "ok"], "body"))
        self.assertRegex(d.row(d.d.lay.buttons), r"\+ New folder +Cancel +Choose")
        self.assertEqual(d.press(*d.find("Choose")), self.box)
        self.assertIsNone(self.open().press(*d.find("Cancel")))

    def test_every_small_size_draws(self):
        for size in ((6, 3), (12, 5), (20, 7), (30, 9), (40, 12), (60, 14), (200, 60)):
            with self.subTest(size=size):
                d = self.open(self.at("src/deep"), size=size)
                d.key("LEFT", "DOWN", "TAB", "x", "TAB", "TAB", "BACKTAB")
                self.assertIsNone(d.key("CTRL_Q"))
        d = self.open(size=(30, 9))
        self.assertIn("Cancel", d.text())
        self.assertIn("Choose", d.text())
        self.make(d, "made", d.find("+ F7"))
        self.assertEqual(d.cursor, self.at("made"))

    def test_deep_folders_keep_their_names_in_sight(self):
        deep = self.box
        for i in range(20):
            deep = os.path.join(deep, "n%d" % i)
        os.makedirs(deep)
        d = self.open(deep, size=(40, 20))
        self.assertIn("n19/", d.text())
        d = self.open(self.at("src"), size=(30, 9))     # but not at once
        self.assertLess(d.row(d.line("src/")).index("src/"), d.row(d.line("deep/")).index("deep/"))

    def test_wide_and_undecodable_names(self):
        names = ["日本語", "a\u202eb"] + ([] if NT else ["bad\udcff"])
        for name in names:
            os.mkdir(self.at(name))
        for name in names:
            with self.subTest(name=ascii(name)):
                d = self.open()
                d.key(*filter(str.isprintable, name[:2]))
                self.assertEqual(d.cursor, self.at(name))
                self.assertNotIn("\u202e", d.text())
                self.assertEqual(d.key("ENTER"), self.at(name))

    def test_recent_is_the_folder_itself(self):
        self.open().key("DOWN", "ENTER")
        self.assertEqual(places.recent(), [self.at("docs")])
        self.open().key("ESCAPE")
        self.assertEqual(places.recent(), [self.at("docs")])

    def test_every_way_out_stops_the_scan(self):
        made = []
        tree = filepicker.FolderTree

        def build(*args, **kw):
            made.append(tree(*args, **kw))
            return made[-1]
        self.patch(mock.patch.object(filepicker, "FolderTree", build))
        self.slow(self.dir)             # the root, a parent that loads by itself
        self.patch(mock.patch.object(pathfield, "GRACE", 5))
        for key, want in (("ESCAPE", None), ("CTRL_Q", None), ("ENTER", self.box),
                          ("DOWN", RuntimeError)):
            with self.subTest(key=key):
                app = App(cols=100, rows=30)
                app.repaint = lambda app=app: app.overlay(Screen(100, 30))
                sent, end = [], time.monotonic() + 10

                def pump(*_a, sent=sent, end=end, **_k):
                    if made[-1].quiet and made[-1].active is made[-1].root and not sent:
                        sent.append(made[-1].active)
                        return [key]
                    self.assertLess(time.monotonic(), end)
                    self.assertEqual(sent, [])          # one key is enough
                    time.sleep(0.002)
                    return []
                self.patch(mock.patch.object(keyboard, "pump_input", pump))
                if want is RuntimeError:
                    with mock.patch.object(_FolderPicker, "body_key", side_effect=want("odd")):
                        with self.assertRaises(want):
                            app.file_dialog("Folder", start=self.box, mode="dir")
                else:
                    self.assertEqual(app.file_dialog("Folder", start=self.box, mode="dir"), want)
                self.assertIsNone(app.overlay)
                self.assertEqual(len(sent), 1)
                self.assertIsNone(made[-1].active)
                self.assertTrue(made[-1].cancel.is_set())


class Call(Base):
    def through_the_app(self, keys):
        """``App.file_dialog`` with these keys; the sources it made."""
        made = []

        def source(*args, **kw):
            made.append(LocalDirSource(*args, **kw))
            return made[-1]

        self.patch(mock.patch.object(filepicker, "LocalDirSource", source))
        app = App(cols=100, rows=30)
        app.repaint = lambda: app.overlay(Screen(100, 30))
        self.patch(mock.patch.object(keyboard, "pump_input",
                                     lambda *_a, **_k: [keys.pop(0) if keys else "CTRL_Q"]))
        return app, made

    def test_esc_closes_the_source(self):
        app, made = self.through_the_app(["ESCAPE"])
        self.assertIsNone(app.file_dialog("Open", start=self.box))
        self.assertEqual([src._closed for src in made], [True])

    def test_an_error_in_the_dialog_closes_the_source(self):
        app, made = self.through_the_app(["DOWN"])
        with mock.patch.object(_OpenPicker, "body_key", side_effect=RuntimeError("odd")):
            with self.assertRaises(RuntimeError):
                app.file_dialog("Open", start=self.box)
        self.assertEqual([src._closed for src in made], [True])

    def test_a_name_is_only_a_name(self):
        """A look at a share makes Windows log in there, and a suggested name
        often comes from outside."""
        names = [("//evil/share/x.txt", "x.txt"), ("../../x.txt", "x.txt"), (".", ""),
                 ("..", ""), ("a/..", ""), ("//evil/share/", ""), (None, "")]
        if NT:
            names += [("\\\\evil\\share\\x.txt", "x.txt"), ("..\\..\\x.txt", "x.txt"),
                      ("\\\\?\\UNC\\evil\\share\\x.txt", "x.txt"), ("Q:x.txt", "x.txt"),
                      ("Q:R:x.txt", "x.txt"), ("Q:", ""), (".. ", ""), ("\\\\evil\\share", "")]
        else:
            names += [("Q:x.txt", "Q:x.txt"), ("a\\b.txt", "a\\b.txt")]
        asked, elsewhere = [], []

        def note(fn, other):
            """``fn``, but the file is not really looked for in another place."""
            def ask(path):
                text = str(path)
                if not text.startswith(self.dir) and ("evil" in text or text.endswith("x.txt")):
                    elsewhere.append(text)
                    return other
                asked.append(text)
                return fn(path)
            return ask

        self.patch(mock.patch.object(pathfield, "probe", note(PROBE, PathInfo("missing"))))
        for fn in ("isfile", "isdir", "exists"):
            self.patch(mock.patch.object(os.path, fn, note(getattr(os.path, fn), False)))
        for cls in (_OpenPicker, _SavePicker):
            for name, want in names:
                with self.subTest(cls=cls.__name__, name=name):
                    d = Dialog(self, self.box, cls=cls, name=name)
                    if cls is _SavePicker:
                        self.assertEqual(d.d.field.value, want)
                        if want:
                            d.until(lambda: d.d.fact is not None)
                            self.assertEqual(d.d.fact[0], (want, self.at(want)))
        for mode in ("save", "open"):
            for name in ("//evil/share/x.txt", "\\\\evil\\share\\x.txt"):
                app, _made = self.through_the_app(["FOCUS_IN"] * 5 + ["ENTER", "ESCAPE", "ESCAPE"])
                got = app.file_dialog("T", start=self.box, mode=mode, name=name)
                self.assertEqual(os.path.dirname(got or self.at("x")), self.box)
        self.assertIn(self.at("x.txt"), asked)
        self.assertEqual(elsewhere, [])

    def test_the_arguments_of_file_dialog(self):
        with mock.patch.object(filepicker, "_OpenPicker") as cls:
            App().file_dialog("T", start="x", filters=[("a", "*")], name="n", ask_overwrite=True,
                              links=False)
        self.assertEqual(cls.call_args[0][1:], ("T", "x", [("a", "*")], "n", True, False))
        self.assertIsNone(App.recent_folders)
        with mock.patch.object(filepicker, "_SavePicker") as cls:
            App().file_dialog("T", start="x", mode="save", name="n", ask_overwrite=True)
        self.assertEqual(cls.call_args[0][1:], ("T", "x", None, "n", True, True))
        with mock.patch.object(filepicker, "_FolderPicker") as cls:
            App().file_dialog("T", start="x", mode="dir")
        self.assertEqual(cls.call_args[0][1:3], ("T", "x"))


if __name__ == "__main__":
    unittest.main()

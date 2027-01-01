"""
The features page ``dragdrop``: two file lists in windows, in an app with a
key bar, shown by an ``AppView``.

A file is dragged with the mouse of the demo app from one list to the other
and onto a folder row; the line above the desk, the status of the key bar,
the badge of the window and the count of the folder say what happened. The
entries of the key bar remember and restore the layout and start the
move/size mode, by key and by a press on the entry.

The registry here holds this page alone. Headless: nothing reaches a
terminal, and nothing reads or writes a file.
"""
import builtins
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_files import FileList  # noqa: E402
from demo.features import dragdrop  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

LANGS = ("en", "de", "hu", "es", "fr")


def _registry():
    return Registry([PageInfo("dragdrop", section="features", order=105,
                              title="@demo.dragdrop.title", blurb="@demo.dragdrop.blurb",
                              factory=dragdrop.DragDropPage)])


class _Base(unittest.TestCase):
    SIZE = (100, 30)
    LANG = None

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        if self.LANG:
            os.environ["CONUI_LANG"] = self.LANG
        self.build()

    def build(self, size=None):
        cols, rows = size or self.SIZE
        self.app = demo.build(cols, rows, static=True, page="dragdrop", registry=_registry())
        self.page = self.app.current_page()
        self.frame = self.shot()
        view = self.page.view                   # None behind the size card
        self.inner = view.inner if view is not None else None
        self.desk = self.page.desk

    def tearDown(self):
        i18n.reset()
        os.environ.pop("CONUI_LANG", None)
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def shot(self):
        self.frame = Harness(self.app, size=(self.app.cols, self.app.rows)).frame()
        return self.frame

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        return self.shot()

    def at(self, text):
        """The screen cell where ``text`` starts."""
        for y in range(self.app.rows):
            x = self.frame.row(y).find(text)
            if x >= 0:
                return x, y
        raise AssertionError("%r is not on the screen" % (text,))

    def click(self, text):
        x, y = self.at(text)
        self.send(("MOUSE_DOWN", x + 1, y, 0), ("MOUSE_UP", x + 1, y, 0))
        self.app._last_click = None             # no double click with the next press
        self.inner._last_click = None
        self.page.view._last_down = None
        return x, y

    def drag(self, name, to, release=True):
        """Press on the row of ``name``, move two cells, go to the cell of
        the text ``to``, and release there."""
        x, y = self.at(name)
        tx, ty = self.at(to)
        self.send(("MOUSE_DOWN", x + 1, y, 0), ("MOUSE_DRAG", x + 3, y, 0),
                  ("MOUSE_DRAG", tx + 1, ty, 0))
        if release:
            self.send(("MOUSE_UP", tx + 1, ty, 0))
        return tx + 1, ty

    def bar(self):
        return self.frame.row(self.app.rows - 2)        # the key bar of the app in the view

    def files(self, side):
        return list(self.page.shelves()[side].files)

    def folders(self, side):
        return {name: n for name, n in self.page.shelves()[side].folders}


class OnEntry(_Base):
    def test_two_lists_in_two_windows_and_the_key_bar(self):
        page, desk = self.page, self.desk
        self.assertFalse(page.guarded)
        self.assertEqual([w.key for w in desk.wins], ["right", "left"])    # the left one on top
        self.assertEqual(len(page.lists), 2)
        for lst in page.lists:
            self.assertIsInstance(lst, FileList)
            self.assertIsNotNone(lst.drag_payload)
            self.assertIsNotNone(lst.on_dropped)
        self.assertEqual(self.inner.chrome, "hotkeys")
        for word in ("notes.txt", "draft.txt", "Inbox", "Trash", "Left shelf", "Right shelf"):
            self.at(word)
        self.assertEqual(self.bar().rstrip(),
                         " F3 Remember layout  F4 Restore layout  F7 Move with keys")
        self.assertIsNone(self.inner.hotkeys_status)
        self.at(i18n.t("demo.dragdrop.start"))
        self.assertEqual(check.bounds_problems(self.app), [])

    def test_the_cursor_of_each_list_is_on_a_file(self):
        """A drag starts on the row under the cursor: the first one works
        without a click before it."""
        self.assertEqual([lst.current()[0] for lst in self.page.lists],
                         ["notes.txt", "draft.txt"])

    def test_the_first_drag_works_at_once(self):
        self.drag("notes.txt", "draft.txt", release=False)
        d = self.inner.drag
        self.assertIsNotNone(d)
        self.assertEqual(d.payload, {"names": ["notes.txt"], "from": 0})
        self.assertIs(d.target, self.page.lists[1])
        self.assertEqual(d.effect, ("panel", None))
        shown = sum(self.frame.row(y).count("notes.txt") for y in range(self.app.rows))
        self.assertEqual(shown, 2)                      # its row, and the label at the pointer


class Drops(_Base):
    def test_onto_the_other_list(self):
        self.drag("notes.txt", "draft.txt")
        self.assertIsNone(self.inner.drag)
        self.assertEqual(self.files(0), ["todo.md", "report.pdf", "budget.xlsx", "photo.png",
                                         "song.flac"])
        self.assertEqual(self.files(1)[-1], "notes.txt")
        self.at("Dropped notes.txt on Right shelf.")
        self.assertTrue(self.bar().rstrip().endswith("  1 → Right shelf"))
        self.assertEqual(self.inner.hotkeys_status, "1 → Right shelf")
        self.assertEqual((self.desk.find("left").badge, self.desk.find("right").badge),
                         ("", "+1"))
        self.at("+1 Right shelf")                       # the badge, in the title

    def test_onto_a_folder_row_which_counts(self):
        tx, ty = self.drag("notes.txt", "Trash", release=False)
        self.assertEqual(self.inner.drag.effect, ("row", "trash"))
        self.send(("MOUSE_UP", tx, ty, 0))
        self.assertNotIn("notes.txt", self.files(0) + self.files(1))
        self.assertEqual(self.folders(1), {"shared": 0, "trash": 1})
        self.at("Dropped notes.txt on Right shelf / Trash.")
        self.assertEqual(self.inner.hotkeys_status, "1 → Trash")
        x, y = self.at("\u2551Trash")                   # the row of the folder in its list
        self.assertEqual(self.frame.row(y)[x:x + 44].split()[-1], "1\u2551")

    def test_onto_a_folder_of_the_same_list(self):
        self.drag("notes.txt", "Archive")
        self.assertEqual(self.folders(0), {"inbox": 0, "archive": 1})
        self.assertNotIn("notes.txt", self.files(0))
        self.assertEqual(self.desk.find("left").badge, "+1")

    def test_back_onto_its_own_list_moves_nothing(self):
        before = self.files(0)
        self.drag("notes.txt", "song.flac")
        self.assertEqual(self.files(0), before)
        self.at(i18n.t("demo.dragdrop.same"))
        self.assertEqual(self.inner.hotkeys_status, "nothing moved")

    def test_the_marked_files_go_together(self):
        self.click("notes.txt")
        self.send("INSERT", "INSERT")                   # notes.txt and todo.md
        self.drag("notes.txt", "draft.txt")
        self.assertEqual(self.files(0), ["report.pdf", "budget.xlsx", "photo.png", "song.flac"])
        self.assertEqual(self.files(1)[-2:], ["notes.txt", "todo.md"])
        self.at("Dropped 2 files on Right shelf.")
        self.assertEqual(self.desk.find("right").badge, "+2")

    def test_another_file_after_a_click_on_it(self):
        self.click("photo.png")
        self.drag("photo.png", "Shared")
        self.assertEqual(self.folders(1)["shared"], 1)
        self.assertNotIn("photo.png", self.files(0))

    def test_a_folder_row_is_not_dragged(self):
        self.click("Inbox")
        self.drag("Inbox", "draft.txt", release=False)
        self.assertIsNone(self.inner.drag)
        self.send(("MOUSE_UP", 1, 1, 0))
        self.assertEqual(sorted(self.folders(0)), ["archive", "inbox"])

    def test_a_release_outside_the_lists_moves_nothing(self):
        before = self.files(0), self.files(1)
        x, y = self.at("notes.txt")
        self.send(("MOUSE_DOWN", x + 1, y, 0), ("MOUSE_DRAG", x + 3, y, 0),
                  ("MOUSE_DRAG", 50, 5, 0), ("MOUSE_UP", 50, 5, 0))
        self.assertIsNone(self.inner.drag)
        self.assertEqual((self.files(0), self.files(1)), before)
        self.assertIsNone(self.inner.hotkeys_status)

    def test_escape_cancels_the_drag_and_stays_on_the_page(self):
        tx, ty = self.drag("notes.txt", "draft.txt", release=False)
        self.send("ESCAPE")
        self.assertIsNone(self.inner.drag)
        self.assertIs(self.app.current_page(), self.page)
        self.send(("MOUSE_UP", tx, ty, 0))
        self.assertIn("notes.txt", self.files(0))
        self.send("ESCAPE")                             # nothing going on: back to Home
        self.assertIsNot(self.app.current_page(), self.page)

    def test_a_resting_drag_gets_the_passes_of_the_inner_loop(self):
        calls = []
        with mock.patch.object(self.page.view, "tick", lambda *a, **kw: calls.append(1)):
            self.assertIs(self.app.on_tick(), False)    # nothing dragged: the page is still
            self.assertEqual(calls, [])
            self.drag("notes.txt", "draft.txt", release=False)
            self.app.on_tick()
            self.assertEqual(calls, [1])

    def test_the_passes_of_the_inner_loop_leave_the_drag_alone(self):
        tx, ty = self.drag("notes.txt", "Trash", release=False)
        d = self.inner.drag
        for _ in range(5):
            self.assertIsNot(self.app.on_tick(), False)     # the page moves: a frame is due
            self.assertIs(self.inner.drag, d)
        self.send(("MOUSE_UP", tx, ty, 0))
        self.assertEqual(self.folders(1)["trash"], 1)
        self.assertIs(self.app.on_tick(), False)

    def test_no_file_is_touched(self):
        with mock.patch.object(builtins, "open", side_effect=AssertionError("open")), \
                mock.patch.object(os, "open", side_effect=AssertionError("os.open")):
            self.drag("notes.txt", "Trash")
            self.send("F3", "F4")
        self.assertEqual(self.folders(1)["trash"], 1)


class KeyBar(_Base):
    def test_remember_and_restore_the_layout(self):
        desk = self.desk
        self.send("F4")                                 # nothing kept yet
        self.at(i18n.t("demo.dragdrop.nothing"))
        self.send("F3")
        kept = desk.snapshot()
        self.assertEqual(self.page.state["layout"], kept)
        self.assertEqual(self.inner.hotkeys_status, "layout remembered")
        x, y, _w, _h = desk.rect(desk.find("left"))
        self.send(("MOUSE_DOWN", self.page.view.x + x + 4, self.page.view.y + y, 0),
                  ("MOUSE_DRAG", self.page.view.x + x + 14, self.page.view.y + y + 2, 0),
                  ("MOUSE_UP", self.page.view.x + x + 14, self.page.view.y + y + 2, 0))
        self.assertNotEqual(desk.snapshot(), kept)
        self.send("F4")
        self.assertEqual(desk.snapshot(), kept)
        self.assertEqual(self.inner.hotkeys_status, "layout restored")

    def test_a_press_on_an_entry_is_its_key(self):
        x, y = self.at("F3 Remember layout")
        self.assertEqual(y, self.app.rows - 2)
        self.send(("MOUSE_DOWN", x + 5, y, 0), ("MOUSE_UP", x + 5, y, 0))
        self.assertIn("layout", self.page.state)
        x, y = self.at("F7 Move with keys")
        self.send(("MOUSE_DOWN", x + 5, y, 0), ("MOUSE_UP", x + 5, y, 0))
        self.assertIsNotNone(self.desk.move_size)

    def test_move_the_top_window_with_the_keys(self):
        desk = self.desk
        before = desk.rect(desk.find("left"))
        self.send("F7")
        self.assertIs(desk.move_size, desk.find("left"))
        # the hint of the mode is where the status was, cut to the room it has
        hint = i18n.t("desk.move_size.hint")
        self.assertIn(hint[:20], self.bar())
        self.send("RIGHT", "DOWN")
        sx, sy = desk.STEP
        self.assertEqual(desk.rect(desk.find("left")),
                         (before[0] + sx, before[1] + sy, before[2], before[3]))
        self.send("SHIFT_LEFT")
        self.assertEqual(desk.rect(desk.find("left"))[2], before[2] - sx)
        self.send("ENTER")
        self.assertIsNone(desk.move_size)
        self.assertNotIn(hint[:20], self.bar())
        self.assertNotEqual(desk.rect(desk.find("left")), before)       # Enter keeps the place

    def test_escape_in_the_move_mode_puts_the_window_back(self):
        desk = self.desk
        before = desk.rect(desk.find("left"))
        self.send("F7", "RIGHT", "RIGHT", "ESCAPE")
        self.assertIsNone(desk.move_size)
        self.assertEqual(desk.rect(desk.find("left")), before)
        self.assertIs(self.app.current_page(), self.page)       # the page is still up


class Remount(_Base):
    def test_what_was_dropped_and_remembered_survives_a_remount(self):
        self.drag("notes.txt", "Trash")
        self.send("F3")
        kept = self.page.state["layout"]
        self.app.pm.refresh()
        self.shot()
        page = self.app.current_page()
        self.assertIs(page, self.page)
        self.assertIsNot(page.view.inner, self.inner)           # a new app in the view
        self.assertEqual(page.shelves()[1].folders[1], ["trash", 1])
        self.assertNotIn("notes.txt", self.files(0))
        self.assertEqual(page.state["layout"], kept)
        self.assertEqual(page.desk.find("right").badge, "+1")
        self.at(i18n.t("demo.dragdrop.remembered"))

    def test_a_smaller_terminal_shows_the_size_card(self):
        self.build((60, 16))
        self.assertTrue(self.page.guarded)
        self.assertEqual(check.bounds_problems(self.app), [])


class Languages(unittest.TestCase):
    """In every language the three entries of the key bar are there at 80
    columns, with the longest status beside them."""

    def tearDown(self):
        i18n.reset()
        os.environ.pop("CONUI_LANG", None)
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def setUp(self):
        self._env = os.environ.pop("CONUI_LANG", None)

    def test_the_key_bar_keeps_its_entries_beside_the_status(self):
        for lang in LANGS:
            with self.subTest(lang=lang):
                i18n.reset()
                os.environ["CONUI_LANG"] = lang
                app = demo.build(80, 24, static=True, page="dragdrop", registry=_registry())
                page = app.current_page()
                Harness(app, size=(80, 24)).frame()
                inner = page.view.inner
                self.assertEqual(i18n.t("demo.dragdrop.title") == "Drag and drop", lang == "en")
                lasts = [("same",), ("remembered",), ("restored",), ("nothing",)]
                lasts += [("dropped", ["a"] * 12, side, folder)
                          for side in (0, 1) for folder in (None,) + dragdrop.FOLDERS[side]]
                for last in lasts:
                    page.say(*last)
                    bar = inner._hotkey_bar()
                    self.assertEqual(len(bar.spans(inner.cols)), 3, (last, inner.hotkeys_status))
                    self.assertEqual(bar.status_span(inner.cols)[1], len(inner.hotkeys_status))

    def test_every_language_has_every_key(self):
        import json
        base = os.path.join(REPO, "demo", "i18n", "dragdrop")
        tables = {}
        for lang in LANGS:
            with open(os.path.join(base, lang + ".json"), encoding="utf-8") as f:
                tables[lang] = json.load(f)
        keys = sorted(tables["en"])
        for lang in LANGS:
            self.assertEqual(sorted(tables[lang]), keys, lang)
            for key in ("demo.dragdrop.dropped", "demo.dragdrop.status.dropped",
                        "demo.dragdrop.files"):
                for field in ("{what}", "{where}", "{n}"):
                    self.assertEqual(field in tables[lang][key], field in tables["en"][key],
                                     (lang, key, field))


class Source(unittest.TestCase):
    def test_the_shelf_follows_the_contract_of_a_source_that_changes(self):
        shelf = dragdrop.Shelf(("in", "out"), ("a.txt", "b.txt", "c.txt"))
        self.assertEqual(shelf.count(), 5)
        self.assertEqual([shelf.row(i)[0] for i in range(5)], ["in", "out", "a.txt", "b.txt",
                                                               "c.txt"])
        self.assertEqual([shelf.index_of(n) for n in ("out", "c.txt", "zz")], [1, 4, None])
        stamp = shelf.epoch, shelf.gen
        self.assertEqual(shelf.take(["b.txt", "zz", "in"]), ["b.txt"])     # files only
        self.assertNotEqual((shelf.epoch, shelf.gen), stamp)
        stamp = shelf.epoch, shelf.gen
        self.assertEqual(shelf.take(["zz"]), [])
        self.assertEqual((shelf.epoch, shelf.gen), stamp)                  # nothing changed
        shelf.add(["b.txt", "a.txt"])
        self.assertEqual(shelf.files, ["a.txt", "c.txt", "b.txt"])         # no name twice
        self.assertTrue(shelf.fill("out", 2))
        self.assertFalse(shelf.fill("zz", 2))
        self.assertEqual([shelf.cell(i, dragdrop.COLUMN) for i in range(3)], [0, 2, ""])
        self.assertEqual(shelf.cell(0, "other"), "")


if __name__ == "__main__":
    unittest.main()

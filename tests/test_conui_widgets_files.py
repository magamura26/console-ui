"""
U8.1 (conmux plan): ``FileList`` (``console_ui/widgets_files.py``).

Row sources stand in for the conmux client's listings (``tests/files_fakes.py``):
a million virtual rows that count every ``row(i)`` call, a sorted list, a
bare ``count`` + ``row`` source, and rows that arrive by window. Checked: only
the visible rows are read (draw cost does not depend on the row count), the
five view modes, selection by name across a re-sort and a refresh, Far's
quick search, rows that are not loaded yet, colour groups, the keys and the
mouse, text through i18n, and that nothing is drawn outside the rectangle.
"""
import os
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import BOLD, UNDERLINE  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402
from console_ui.widgets_files import (ARCHIVE, BROKEN, DIR, EXEC, GROUPS, HIDDEN,  # noqa: E402
                                      LINK, PARENT, PENDING, ROLES, SPECIAL, FileList,
                                      FILELIST_KEYS, VIEWS, compile_mask, file_group)

from files_fakes import (MT, AsyncSource, BigSource, ListSource, PlainSource,  # noqa: E402
                         cell, draw, files, find_row, key, row_text, sorted_source)

COLS, ROWS = 62, 22
W, H = 62, 20           # list: header 1, rows 15 (y 2..16), rule 17, status 18, border 19


def make(src, w=W, h=H, x=0, y=0, focus=True, **kw):
    app = App(cols=max(COLS, x + w), rows=max(ROWS, y + h + 2))
    app.intro = None
    lst = FileList(x, y, w, h, source=src, **kw)
    app.add(lst)
    other = app.add(TextInput(0, app.screen.rows - 2, w=10))
    app._focus_widget(lst if focus else other)
    return app, lst


class Names(unittest.TestCase):
    def test_the_widget_is_a_file_list_with_a_hint(self):
        lst = FileList(0, 0, 40, 10)
        self.assertEqual(lst.kind, "filelist")
        self.assertEqual(lst.hint, "hint.filelist")
        self.assertTrue(i18n.has("hint.filelist", "en"))


class VisibleRowsOnly(unittest.TestCase):
    """The list reads the rows it shows, one ``row(i)`` call each."""

    def test_a_million_rows_cost_one_read_per_visible_row(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        per = lst._per_page()
        self.assertEqual(per, 15)
        self.assertEqual(sorted(src.reads), list(range(15)))
        self.assertEqual(src.wants[-1], (0, 15))

    def test_after_jumps_and_scrolls_only_the_window_is_read(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        for k in ("END", "PGUP", "PGUP", "HOME", "PGDN", "PGDN", "PGDN"):
            del src.reads[:]
            key(app, k)
            draw(app)
            top, per = lst.top, lst._per_page()
            self.assertEqual(sorted(src.reads), list(range(top, top + per)), k)
        key(app, "END")
        draw(app)
        self.assertEqual(lst.sel, 999999)
        self.assertEqual(lst.top, 1000000 - 15)

    def test_keys_that_move_do_not_read_the_whole_source(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        del src.reads[:]
        key(app, "DOWN", "DOWN", "INSERT", "SHIFT_DOWN", "END", "HOME")
        self.assertLess(len(src.reads), 40)

    def test_the_cursor_row_is_not_read_twice(self):
        src = BigSource()
        app, lst = make(src, view="brief")
        draw(app)
        self.assertEqual(len(src.reads), len(set(src.reads)))
        self.assertEqual(len(src.reads), 45)

    def test_a_source_with_only_count_and_row_works(self):
        src = PlainSource(files(30))
        app, lst = make(src)
        scr = draw(app)
        self.assertIn("dir00", row_text(scr, 3))
        key(app, "END", "UP")
        self.assertEqual(lst.sel, 32)
        lst.sort("size")            # no ``sort`` on the source: nothing happens, no error
        lst.refresh()
        draw(app)
        self.assertEqual(lst.selected_count(), 0)

    def test_the_count_may_be_len_or_an_int(self):
        class Len(PlainSource):
            count = None

            def __len__(self):
                return len(self.rows)

        class Int(PlainSource):
            @property
            def count(self):
                return len(self.rows)

        for cls in (Len, Int):
            app, lst = make(cls(files(5)))
            scr = draw(app)
            self.assertEqual(lst._n(), 9)
            self.assertIn("f04.txt", row_text(scr, 2 + 8))


class Geometry(unittest.TestCase):
    def test_tiny_and_odd_sizes_draw_inside_their_rectangle(self):
        base = App(cols=COLS, rows=ROWS)
        base.intro = None
        ref = draw(base)
        blank = (list(ref.ch), list(ref.fg), list(ref.bg), list(ref.at))
        for view in sorted(VIEWS):
            for w in (0, 1, 2, 3, 4, 5, 8, 13, 21, 40):
                for h in (0, 1, 2, 3, 4, 5, 6, 7, 9, 14):
                    app, lst = make(PlainSource(files(7)), w=w, h=h, x=3, y=2, view=view)
                    scr = draw(app)
                    for yy in range(scr.rows):
                        for xx in range(scr.cols):
                            if 3 <= xx < 3 + w and 2 <= yy < 2 + h:
                                continue
                            if yy >= scr.rows - 2:
                                continue            # status bar and the other widget
                            i = yy * scr.cols + xx
                            self.assertEqual(
                                (scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]),
                                (blank[0][i], blank[1][i], blank[2][i], blank[3][i]),
                                (view, w, h, xx, yy))

    def test_the_frame_title_header_and_summary(self):
        app, lst = make(sorted_source(), title="/usr/local/share")
        scr = draw(app)
        self.assertEqual(cell(scr, 0, 0)[0], "╔")
        self.assertEqual(cell(scr, W - 1, 0)[0], "╗")
        self.assertEqual(cell(scr, 0, H - 1)[0], "╚")
        self.assertIn(" /usr/local/share ", row_text(scr, 0))
        head = row_text(scr, 1)
        for word in ("Name", "Size", "Date", "Time"):
            self.assertIn(word, head)
        self.assertEqual(row_text(scr, 17)[0], "╟")
        self.assertIn("44 items", row_text(scr, H - 1))

    def test_a_long_title_is_cut_at_its_start(self):
        app, lst = make(sorted_source(), title="/a/very/long/path/" * 6 + "leaf")
        scr = draw(app)
        top = row_text(scr, 0)
        self.assertIn("…", top)
        self.assertIn("leaf", top)


class ViewModes(unittest.TestCase):
    def date(self, m):
        return time.strftime("%Y-%m-%d", time.localtime(m))

    def test_full(self):
        app, lst = make(sorted_source(), view="full")
        scr = draw(app)
        y = find_row(scr, "f01.txt")
        line = row_text(scr, y)
        self.assertIn("37", line)
        self.assertIn(self.date(MT + 3600), line)
        self.assertIn(time.strftime("%H:%M", time.localtime(MT + 3600)), line)
        self.assertEqual(line.count("│"), 3)
        folder = row_text(scr, find_row(scr, "dir01"))
        self.assertIn("Folder", folder)
        self.assertIn("Up", row_text(scr, 2))       # the ".." row

    def test_wide_has_no_time_and_detailed_has_the_attributes(self):
        app, lst = make(sorted_source(), view="wide")
        scr = draw(app)
        line = row_text(scr, find_row(scr, "f01.txt"))
        self.assertIn(self.date(MT + 3600), line)
        self.assertEqual(line.count("│"), 2)
        self.assertNotIn("Time", row_text(scr, 1))
        lst.set_view("detailed")
        scr = draw(app)
        line = row_text(scr, find_row(scr, "f01.txt"))
        self.assertIn("-rw-r--r--", line)
        self.assertIn("drwxr-xr-x", row_text(scr, find_row(scr, "dir01")))
        self.assertIn("Attr", row_text(scr, 1))

    def test_brief_flows_down_the_columns_in_three(self):
        app, lst = make(sorted_source(), view="brief")
        scr = draw(app)
        names = [src for src in lst.source.rows]
        for c in range(3):
            for r in (0, 4, 13):
                i = c * 15 + r
                self.assertIn(names[i][0], row_text(scr, 2 + r), (c, r))
        self.assertEqual(row_text(scr, 1).count("│"), 2)
        self.assertEqual(lst._geo().ncols, 3)

    def test_medium_is_two_columns_and_wide_text_is_cut(self):
        app, lst = make(sorted_source(), view="medium")
        scr = draw(app)
        self.assertEqual(lst._geo().ncols, 2)
        self.assertEqual(row_text(scr, 5).count("│"), 1)
        long = ListSource([("x" * 80 + ".txt", 1, MT, 0o644, 0)])
        app, lst = make(long, view="brief")
        scr = draw(app)
        self.assertIn("…", row_text(scr, 2))

    def test_columns_that_do_not_fit_are_dropped_and_the_name_keeps_room(self):
        app, lst = make(sorted_source(), w=34, view="full")
        g = lst._geo()
        kinds = [k for k, _x, _w in g.spans[0]]
        self.assertEqual(kinds[0], "name")
        self.assertLess(len(kinds), 4)
        self.assertGreaterEqual(g.spans[0][0][2], 10)
        scr = draw(app)
        self.assertIn("Name", row_text(scr, 1))

    def test_a_narrow_list_uses_fewer_columns_in_brief(self):
        app, lst = make(sorted_source(), w=20, view="brief")
        self.assertLess(lst._geo().ncols, 3)
        draw(app)

    def test_views_are_data_the_app_can_extend(self):
        app, lst = make(sorted_source(), view="names-and-size")
        lst.views["names-and-size"] = {"cols": 1, "fields": ("name", "size")}
        scr = draw(app)
        line = row_text(scr, find_row(scr, "f01.txt"))
        self.assertIn("37", line)
        self.assertEqual(line.count("│"), 1)
        self.assertFalse(lst.set_view("nope"))
        self.assertEqual(lst.view, "names-and-size")

    def test_next_view_cycles_through_all(self):
        app, lst = make(sorted_source(), view="brief")
        seen = [lst.view]
        for _ in range(len(lst.views)):
            lst.next_view()
            seen.append(lst.view)
        self.assertEqual(seen[0], seen[-1])
        self.assertEqual(set(seen), set(VIEWS))

    def test_unknown_stats_show_a_placeholder(self):
        src = ListSource([("a.txt", None, None, None, 0), ("b.txt", 5, MT, 0o644, 0)])
        app, lst = make(src, view="detailed")
        scr = draw(app)
        self.assertEqual(row_text(scr, 2).count("…"), 4)
        self.assertEqual(row_text(scr, 3).count("…"), 0)


class NotLoaded(unittest.TestCase):
    def test_not_loaded_rows_are_a_placeholder_and_the_window_is_asked_for(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        scr = draw(app)
        self.assertEqual(src.wants, [(0, 15)])
        for y in range(2, 17):
            self.assertEqual(row_text(scr, y, 1, 1), "…")
            self.assertEqual(cell(scr, 1, y)[1], ROLES["muted"] if y != 2 else ROLES["cursor"][0])
        # the same frame again asks nothing new
        draw(app)
        draw(app)
        self.assertEqual(len(src.wants), 1)

    def test_names_arrive_before_sizes_and_times(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        draw(app)
        src.deliver(0, 15, stats=False)
        scr = draw(app)
        line = row_text(scr, 5)
        self.assertIn("n000003", line)
        self.assertEqual(line.count("…"), 3)           # size, date, time
        src.deliver(0, 15, stats=True)
        scr = draw(app)
        line = row_text(scr, 5)
        self.assertIn("103", line)
        self.assertEqual(line.count("…"), 0)
        self.assertEqual(len(src.wants), 2)        # asked again while rows were missing...
        draw(app)
        self.assertEqual(len(src.wants), 2)        # ...but not once all of them are there

    def test_scrolling_asks_for_the_new_window(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        draw(app)
        src.deliver(0, 15)
        draw(app)
        del src.wants[:]
        key(app, "PGDN", "PGDN")
        draw(app)
        self.assertEqual(src.wants[-1], (lst.top, 15))
        self.assertEqual(lst.top, 16)
        key(app, "END")
        draw(app)
        self.assertEqual(src.wants[-1], (985, 15))

    def test_prefetch_widens_the_window(self):
        src = AsyncSource(1000)
        app, lst = make(src, prefetch=10)
        draw(app)
        self.assertEqual(src.wants[-1], (0, 25))
        key(app, "PGDN", "PGDN")
        draw(app)
        self.assertEqual(src.wants[-1], (lst.top - 10, 35))

    def test_the_status_row_and_keys_cope_with_a_missing_row(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        draw(app)
        key(app, "INSERT", "ENTER", "SHIFT_DOWN", "CTRL_F5")
        self.assertEqual(lst.selected_count(), 0)
        key(app, "END")
        scr = draw(app)
        self.assertEqual(row_text(scr, 16, 1, 1), "…")
        self.assertIsNone(lst.current())

    def test_a_cursor_waiting_for_its_row_is_found_when_the_source_knows(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        src.deliver(0, 15)
        draw(app)
        key(app, "DOWN", "DOWN")
        draw(app)
        self.assertEqual(lst.cursor_name, "n000002")
        lst.sort("name")                                # the source re-sorts: PENDING
        src.epoch += 1
        src.gen += 1
        key_before = (lst.sel, lst.top)
        draw(app)
        self.assertEqual((lst.sel, lst.top), key_before)
        self.assertTrue(lst._resolve)
        src.index_answers["n000002"] = 700
        draw(app)                                       # gen has not moved: still waiting
        self.assertTrue(lst._resolve)
        src.gen += 1
        draw(app)
        self.assertFalse(lst._resolve)
        self.assertEqual(lst.sel, 700)
        self.assertTrue(lst.top <= 700 < lst.top + 15)
        self.assertIs(PENDING, PENDING)


class Selection(unittest.TestCase):
    def names(self, lst, n):
        return [lst.source.rows[i][0] for i in range(n)]

    def test_marks_survive_a_resort_and_the_cursor_keeps_its_name(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, *["DOWN"] * 8)
        key(app, "INSERT", "INSERT", "DOWN")          # marks two, cursor moves on
        marked = [src.rows[i][0] for i in (8, 9)]
        self.assertEqual(sorted(lst.selected_names()), sorted(marked))
        key(app, "UP", "UP")
        cursor = lst.current_name()
        before = {n: src.index_of(n) for n in marked}
        lst.perform("sort", "size")
        scr = draw(app)
        after = {n: src.index_of(n) for n in marked}
        self.assertNotEqual(before, after)
        self.assertEqual(lst.current_name(), cursor)
        self.assertEqual(sorted(lst.selected_names()), sorted(marked))
        for n in marked:
            y = find_row(scr, n)
            if y is not None and n != cursor:
                self.assertEqual(cell(scr, 1, y)[1], ROLES["marked"])
            elif y is not None:                           # marked and under the cursor
                self.assertEqual(cell(scr, 1, y)[1:3], ROLES["cursor"])
                self.assertTrue(cell(scr, 1, y)[3] & UNDERLINE)
        lst.perform("sort", "size")                   # again: reversed
        self.assertEqual(src.desc, True)
        draw(app)
        self.assertEqual(lst.current_name(), cursor)
        self.assertEqual(lst.selected_count(), 2)
        self.assertTrue(all(lst.is_selected(n) for n in marked))

    def test_the_cursor_row_is_found_far_away_after_a_resort_with_a_million_rows(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        lst.move(500001)
        draw(app)
        name = lst.current_name()
        self.assertEqual(name, "item0500001.txt")
        lst.toggle_select(advance=False)
        self.assertTrue(lst.is_selected(name))
        lst.sort("name")                              # same key: descending
        self.assertEqual(src.sorts[-1], ("name", True, True))
        del src.reads[:]
        scr = draw(app)
        self.assertEqual(lst.sel, 1000000 - 1 - 500001)
        self.assertEqual(lst.current_name(), name)
        self.assertLessEqual(lst.top, lst.sel)
        self.assertLess(lst.sel, lst.top + 15)
        self.assertLessEqual(len(src.reads), 16)
        self.assertEqual(sorted(set(src.reads)), list(range(lst.top, lst.top + 15)))
        y = find_row(scr, name)
        self.assertIsNotNone(y)
        self.assertEqual(cell(scr, 1, y)[1], ROLES["cursor"][0])
        self.assertTrue(lst.is_selected(name))
        self.assertEqual(lst.selected_count(), 1)
        self.assertEqual(lst.selected_bytes(), 5000010)

    def test_refresh_keeps_the_cursor_name_and_drops_names_that_went_away(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "DOWN", "DOWN", "DOWN", "DOWN", "INSERT", "INSERT", "INSERT")
        marked = lst.selected_names()
        self.assertEqual(len(marked), 3)
        key(app, "UP")
        cursor = lst.current_name()
        gone = marked[0]
        src.replace([r for r in files(40) if r[0] != gone] + [("aaa.new", 1, MT, 0o644, 0)])
        lst.perform("refresh")
        draw(app)
        self.assertEqual(src.refreshes, 1)
        self.assertEqual(lst.current_name(), cursor)
        self.assertEqual(sorted(lst.selected_names()), sorted(marked[1:]))
        lst.prune_on_refresh = False
        src.replace([r for r in files(40) if r[0] != marked[1]])
        lst.refresh()
        self.assertEqual(len(lst.selected_names()), 2)         # kept: the app said so
        lst.prune_selection()
        self.assertEqual(len(lst.selected_names()), 1)

    def test_select_all_invert_and_clear_do_not_enumerate(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        lst.select_all()
        self.assertEqual(lst.selected_count(), 1000000)
        self.assertEqual(lst.selected_bytes(), 10000000)
        key(app, "DOWN", "DOWN")
        lst.toggle_select(advance=False)                # an exception
        self.assertEqual(lst.selected_count(), 999999)
        self.assertEqual(lst.selected_bytes(), 10000000 - 20)
        self.assertFalse(lst.is_selected("item0000002.txt"))
        self.assertTrue(lst.is_selected("item0000003.txt"))
        del src.reads[:]
        key(app, "*")                                   # invert: only that one
        self.assertEqual(lst.selected_count(), 1)
        self.assertTrue(lst.is_selected("item0000002.txt"))
        self.assertFalse(lst.is_selected("item0000003.txt"))
        self.assertEqual(src.reads, [])
        lst.clear_selection()
        self.assertEqual(lst.selected_count(), 0)
        self.assertEqual(lst.selected_bytes(), 0)

    def test_the_parent_row_is_never_selected(self):
        src = sorted_source(5)
        app, lst = make(src)
        draw(app)
        key(app, "INSERT")
        self.assertEqual(lst.selected_count(), 0)
        self.assertEqual(lst.sel, 1)
        lst.select_all()
        self.assertEqual(lst.selected_count(), 8)
        self.assertFalse(lst.is_selected(".."))
        names = lst.selected_names()
        self.assertNotIn("..", names)
        self.assertEqual(len(names), 8)
        scr = draw(app)
        self.assertNotEqual(cell(scr, 1, 2)[1], ROLES["marked"])
        lst.perform("invert_selection")
        self.assertEqual(lst.selected_count(), 0)

    def test_shift_arrows_mark_and_move(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "SHIFT_DOWN", "SHIFT_DOWN", "SHIFT_DOWN")
        self.assertEqual(lst.sel, 3)
        self.assertEqual(lst.selected_count(), 2)        # ".." is not selectable
        key(app, "SHIFT_UP", "SHIFT_UP")
        self.assertEqual(lst.sel, 1)
        key(app, "SHIFT_PGDN")
        self.assertEqual(lst.sel, 16)
        self.assertGreaterEqual(lst.selected_count(), 15)
        key(app, "SHIFT_END")
        self.assertEqual(lst.sel, 43)
        self.assertEqual(lst.selected_count(), 43)
        key(app, "SHIFT_HOME")
        self.assertEqual(lst.sel, 0)

    def test_select_by_mask(self):
        src = sorted_source(30)

        class NoNames(PlainSource):
            pass
        plain = NoNames(src.rows)
        for source in (src, plain):
            app, lst = make(source)
            draw(app)
            lst.select_mask("f0*")
            self.assertEqual(lst.selected_count(), 10)
            lst.select_mask("f05*", select=False)
            self.assertEqual(lst.selected_count(), 9)
            lst.deselect_mask("f0?.txt")
            self.assertEqual(lst.selected_count(), 0)
        app, lst = make(plain)
        lst.select_mask("*.txt|f1*,f2*")
        self.assertEqual(lst.selected_count(), 10)
        self.assertTrue(lst.is_selected("f00.txt"))
        self.assertFalse(lst.is_selected("f10.txt"))

    def test_plus_and_minus_ask_for_the_mask(self):
        app, lst = make(PlainSource(files(30)))
        asked = []
        app.input_box = lambda title, prompt, value="": asked.append((title, value)) or "f1*"
        draw(app)
        key(app, "+")
        self.assertEqual(lst.selected_count(), 10)
        key(app, "-")
        self.assertEqual(lst.selected_count(), 0)
        self.assertEqual([a[0] for a in asked], ["Select", "Deselect"])
        self.assertEqual(asked[1][1], "f1*")             # the last mask is offered again
        app.input_box = lambda *a, **k: None            # cancelled
        key(app, "+")
        self.assertEqual(lst.selected_count(), 0)

    def test_compile_mask(self):
        m = compile_mask("*.txt, *.log; a?c|*~,old*")
        self.assertTrue(m("x.TXT"))
        self.assertTrue(m("abc"))
        self.assertTrue(m("y.log"))
        self.assertFalse(m("old.txt"))
        self.assertFalse(m("x.txt~"))
        self.assertFalse(m("readme"))
        self.assertTrue(compile_mask("*.*")("noext"))
        self.assertTrue(compile_mask("[ab]x")("bx"))
        self.assertFalse(compile_mask("[!ab]x")("bx"))
        self.assertFalse(compile_mask("a.b")("axb"))
        self.assertFalse(compile_mask("*.TXT", case=True)("x.txt"))
        self.assertTrue(compile_mask("|*.o")("main.c"))

    def test_the_selection_is_shown_in_the_bottom_border(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "DOWN", "DOWN", "DOWN", "DOWN", "INSERT", "INSERT")
        scr = draw(app)
        self.assertIn("2 selected", row_text(scr, H - 1))
        x = row_text(scr, H - 1).index("2 selected")
        self.assertEqual(cell(scr, x, H - 1)[1], ROLES["marked"])
        self.assertIn("B in 2 selected", row_text(scr, H - 1))
        # sizes unknown (mask on a source that does not say): the count only
        lst.clear_selection()
        lst.select_mask("f0*")
        scr = draw(app)
        self.assertIn("10 selected", row_text(scr, H - 1))

    def test_callbacks(self):
        src = sorted_source()
        app, lst = make(src)
        seen = []
        lst.on_select = lambda i, a: seen.append(("sel", i))
        lst.on_marks = lambda a: seen.append("marks")
        lst.on_activate = lambda name, row, a: seen.append(("open", name, row[4]))
        draw(app)
        key(app, "DOWN", "INSERT", "ENTER")
        self.assertEqual(seen, [("sel", 1), "marks", ("sel", 2), ("open", src.rows[2][0], src.rows[2][4])])

    def test_copy_text_gives_the_selected_names_or_the_current_one(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "DOWN", "DOWN")
        self.assertEqual(lst.copy_text(), src.rows[2][0])
        key(app, "INSERT", "INSERT")
        self.assertEqual(lst.copy_text(), "\n".join([src.rows[2][0], src.rows[3][0]]))


class Moving(unittest.TestCase):
    def test_arrows_pages_home_end(self):
        app, lst = make(sorted_source())
        draw(app)
        key(app, "DOWN", "DOWN")
        self.assertEqual((lst.sel, lst.top), (2, 0))
        key(app, "UP", "UP", "UP")
        self.assertEqual(lst.sel, 0)
        key(app, "PGDN")
        self.assertEqual((lst.sel, lst.top), (15, 1))
        key(app, "PGDN", "PGDN", "PGDN")
        self.assertEqual(lst.sel, 43)
        self.assertEqual(lst.top, 44 - 15)
        key(app, "PGUP")
        self.assertEqual(lst.sel, 28)
        key(app, "HOME")
        self.assertEqual((lst.sel, lst.top), (0, 0))
        key(app, "END")
        self.assertEqual((lst.sel, lst.top), (43, 29))

    def test_left_and_right_move_a_column_in_brief_and_medium_only(self):
        app, lst = make(sorted_source(), view="brief")
        draw(app)
        key(app, "RIGHT")
        self.assertEqual(lst.sel, 15)
        key(app, "RIGHT", "RIGHT")
        self.assertEqual(lst.sel, 43)
        key(app, "LEFT")
        self.assertEqual(lst.sel, 28)
        lst.set_view("full")
        self.assertFalse(lst.on_key("LEFT", app))
        self.assertFalse(lst.on_key("RIGHT", app))
        self.assertEqual(lst.sel, 28)

    def test_an_empty_list_and_no_source(self):
        for src in (ListSource([]), None):
            app, lst = make(src)
            scr = draw(app)
            key(app, "DOWN", "END", "PGDN", "INSERT", "ENTER", "CTRL_F5")
            self.assertEqual((lst.sel, lst.top), (0, 0))
            self.assertIsNone(lst.current())
            self.assertEqual(lst.copy_text(), "")
            self.assertIn("0 items", row_text(draw(app), H - 1))

    def test_the_cursor_follows_a_source_that_shrinks(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "END")
        draw(app)
        src.orig = src.orig[:5]
        src.refresh()
        draw(app)
        self.assertEqual(lst.sel, 4)
        self.assertEqual(lst.top, 0)

    def test_set_source_starts_over(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "DOWN", "DOWN", "INSERT")
        lst.set_source(ListSource(files(3)))
        draw(app)
        self.assertEqual((lst.sel, lst.top, lst.selected_count()), (0, 0, 0))

    def test_activate_parent_and_root(self):
        src = sorted_source()
        app, lst = make(src)
        got = []
        lst.on_activate = lambda name, row, a: got.append(name)
        draw(app)
        key(app, "CTRL_PGUP")
        self.assertEqual(got, [".."])
        lst.on_parent = lambda a: got.append("parent")
        key(app, "CTRL_PGUP")
        self.assertEqual(got[-1], "parent")
        self.assertFalse(lst.on_key("CTRL_\\", app))
        lst.on_root = lambda a: got.append("root")
        key(app, "CTRL_\\", "\x1c")
        self.assertEqual(got[-2:], ["root", "root"])


class Sorting(unittest.TestCase):
    def test_sort_keys_reach_the_source_and_the_same_key_reverses(self):
        src = BigSource(100)
        app, lst = make(src)
        draw(app)
        key(app, "CTRL_F4")
        self.assertEqual(src.sorts[-1], ("ext", False, True))
        key(app, "CTRL_F4")
        self.assertEqual(src.sorts[-1], ("ext", True, True))
        key(app, "CTRL_F5")
        self.assertEqual(src.sorts[-1], ("mtime", False, True))
        key(app, "CTRL_F6")
        self.assertEqual(src.sorts[-1], ("size", False, True))
        key(app, "CTRL_F7")
        self.assertEqual(src.sorts[-1], ("unsorted", False, True))
        key(app, "CTRL_F3")
        self.assertEqual(src.sorts[-1], ("name", False, True))
        lst.set_sort("size", True, dirs_first=False)
        self.assertEqual(src.sorts[-1], ("size", True, False))

    def test_the_header_shows_the_sort_mark(self):
        src = sorted_source()
        app, lst = make(src)
        scr = draw(app)
        self.assertIn("Name▲", row_text(scr, 1))
        key(app, "CTRL_F6")
        scr = draw(app)
        self.assertIn("Size▲", row_text(scr, 1))
        self.assertNotIn("Name▲", row_text(scr, 1))
        key(app, "CTRL_F6")
        self.assertIn("Size▼", row_text(draw(app), 1))

    def test_view_keys(self):
        app, lst = make(sorted_source())
        draw(app)
        for k, view in (("CTRL_1", "brief"), ("CTRL_2", "medium"), ("CTRL_3", "full"),
                        ("CTRL_4", "wide"), ("CTRL_5", "detailed")):
            key(app, k)
            self.assertEqual(lst.view, view)
            draw(app)

    def test_the_cursor_stays_visible_when_the_view_gets_more_columns(self):
        app, lst = make(sorted_source())
        draw(app)
        key(app, "END")
        lst.set_view("brief")
        draw(app)
        self.assertEqual(lst.sel, 43)
        self.assertTrue(lst.top <= lst.sel < lst.top + 45)


class QuickSearch(unittest.TestCase):
    def test_alt_letters_search_a_million_rows(self):
        src = BigSource()
        app, lst = make(src)
        draw(app)
        del src.reads[:]
        key(app, "ALT_i", "t", "e", "m", "0", "0", "1", "2", "3", "4")
        self.assertEqual(lst.search_text, "item001234")
        self.assertEqual(lst.sel, 12340)
        scr = draw(app)
        self.assertIn("Search: item001234", row_text(scr, H - 1))
        self.assertEqual(cell(scr, 4, H - 1)[1], ROLES["search"])
        self.assertLess(len(set(src.reads)), 20 + 15)
        key(app, "BACKSPACE", "BACKSPACE")
        self.assertEqual(lst.search_text, "item0012")
        self.assertEqual(lst.sel, 12340)                # still on a match: no jump
        key(app, "DOWN")
        self.assertEqual(lst.sel, 12341)
        key(app, "UP", "UP")
        self.assertEqual(lst.sel, 12339)
        key(app, "ESCAPE")
        self.assertIsNone(lst.search_text)
        self.assertEqual(lst.sel, 12339)
        self.assertNotIn("Search", row_text(draw(app), H - 1))

    def test_the_search_wraps_and_a_miss_stays_put(self):
        src = sorted_source(30)
        app, lst = make(src)
        draw(app)
        key(app, "END")
        key(app, "ALT_d")
        self.assertEqual(src.rows[lst.sel][0], "dir00")           # wrapped to the top
        key(app, "i", "r", "0", "2")
        self.assertEqual(src.rows[lst.sel][0], "dir02")
        key(app, "z")
        self.assertEqual(lst.search_text, "dir02z")
        self.assertEqual(src.rows[lst.sel][0], "dir02")           # no match: cursor stays

    def test_a_source_without_find_prefix_is_scanned(self):
        src = PlainSource(sorted_source(30).rows)
        app, lst = make(src)
        draw(app)
        key(app, "ALT_F", "1", "5")
        self.assertEqual(src.rows[lst.sel][0], "f15.txt")
        key(app, "UP", "UP")        # no earlier f15: wraps back round to itself
        self.assertEqual(src.rows[lst.sel][0], "f15.txt")

    def test_other_keys_end_the_search_and_work_as_usual(self):
        src = sorted_source(30)
        app, lst = make(src)
        opened = []
        lst.on_activate = lambda name, row, a: opened.append(name)
        draw(app)
        key(app, "ALT_f", "0", "3")
        self.assertEqual(src.rows[lst.sel][0], "f03.txt")
        key(app, "ENTER")
        self.assertIsNone(lst.search_text)
        self.assertEqual(opened, ["f03.txt"])
        key(app, "ALT_f", "HOME")
        self.assertIsNone(lst.search_text)
        self.assertEqual(lst.sel, 0)

    def test_plain_letters_only_search_with_typeahead(self):
        src = sorted_source(30)
        app, lst = make(src)
        draw(app)
        key(app, "f", "0")
        self.assertIsNone(lst.search_text)
        self.assertEqual(lst.sel, 0)
        app, lst = make(src, typeahead=True)
        now = [100.0]
        lst.clock = lambda: now[0]
        draw(app)
        key(app, "f", "0", "5")
        self.assertEqual(src.rows[lst.sel][0], "f05.txt")
        now[0] += 0.5
        key(app, "1")
        self.assertEqual(lst.search_text, "f051")      # still the same prefix
        now[0] += 2.0                                   # a pause: the prefix starts over
        key(app, "d")
        self.assertEqual(lst.search_text, "d")
        self.assertEqual(src.rows[lst.sel][0], "dir00")
        # a bound key still does its own thing
        lst.cancel_search()
        app.input_box = lambda *a, **k: None
        key(app, "-")
        self.assertIsNone(lst.search_text)

    def test_a_source_that_answers_later(self):
        class Slow(BigSource):
            def __init__(self):
                BigSource.__init__(self, 1000)
                self.answers = []

            def find_prefix(self, prefix, start, forward):
                self.answers.append(prefix)
                return PENDING if len(self.answers) < 2 else BigSource.find_prefix(
                    self, prefix, start, forward)
        src = Slow()
        app, lst = make(src)
        draw(app)
        key(app, "ALT_i", "t", "e", "m", "0", "0", "0", "0", "0", "5")
        self.assertEqual(len(src.answers), 10)      # each key asked; the first said later
        self.assertEqual(lst.sel, 50)
        src.gen += 1
        draw(app)

    def test_alt_chords_that_are_keys_of_the_table_win(self):
        app, lst = make(sorted_source(30))
        lst.keymap["ALT_x"] = lambda w, a: seen.append("x")
        seen = []
        draw(app)
        key(app, "ALT_x")
        self.assertEqual(seen, ["x"])
        self.assertIsNone(lst.search_text)
        key(app, "ALT_F1")                              # not a letter
        self.assertIsNone(lst.search_text)


class MouseTests(unittest.TestCase):
    def test_click_moves_the_cursor_and_a_double_click_opens(self):
        src = sorted_source()
        app, lst = make(src)
        opened = []
        lst.on_activate = lambda name, row, a: opened.append(name)
        draw(app)
        key(app, ("MOUSE_DOWN", 6, 6, 0), ("MOUSE_UP", 6, 6, 0))
        self.assertEqual(lst.sel, 4)
        self.assertEqual(opened, [])
        key(app, ("MOUSE_DOWN", 6, 7, 0), ("MOUSE_UP", 6, 7, 0),
            ("MOUSE_DOWN", 6, 7, 0), ("MOUSE_UP", 6, 7, 0))
        self.assertEqual(lst.sel, 5)
        self.assertEqual(opened, [src.rows[5][0]])
        key(app, ("MOUSE_DOWN", 6, 18, 0))                  # the status row
        key(app, ("MOUSE_DOWN", 6, 17, 0))                  # the rule
        self.assertEqual(lst.sel, 5)

    def test_a_drag_with_the_left_button_moves_the_cursor(self):
        app, lst = make(sorted_source())
        draw(app)
        key(app, ("MOUSE_DOWN", 6, 3, 0), ("MOUSE_DRAG", 6, 5, 0), ("MOUSE_DRAG", 6, 8, 0),
            ("MOUSE_UP", 6, 8, 0))
        self.assertEqual(lst.sel, 6)
        self.assertEqual(lst.selected_count(), 0)

    def test_the_right_button_selects_and_dragging_extends_it(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, ("MOUSE_DOWN", 6, 4, 2), ("MOUSE_UP", 6, 4, 2))
        self.assertEqual(lst.selected_names(), [src.rows[2][0]])
        self.assertEqual(lst.sel, 2)
        key(app, ("MOUSE_DOWN", 6, 4, 2), ("MOUSE_UP", 6, 4, 2))     # again: off
        self.assertEqual(lst.selected_count(), 0)
        key(app, ("MOUSE_DOWN", 6, 5, 2), ("MOUSE_DRAG", 6, 6, 2), ("MOUSE_DRAG", 6, 7, 2),
            ("MOUSE_DRAG", 6, 8, 2), ("MOUSE_UP", 6, 8, 2))
        self.assertEqual(lst.selected_names(), [src.rows[i][0] for i in (3, 4, 5, 6)])
        # a drag that starts on a selected row deselects
        key(app, ("MOUSE_DOWN", 6, 6, 2), ("MOUSE_DRAG", 6, 7, 2), ("MOUSE_UP", 6, 7, 2))
        self.assertEqual(lst.selected_names(), [src.rows[i][0] for i in (3, 6)])
        key(app, ("MOUSE_DRAG", 6, 8, 2))               # after release: nothing
        self.assertEqual(lst.selected_count(), 2)

    def test_right_click_menu_mode(self):
        app, lst = make(sorted_source())
        lst.right_click = "menu"
        lst.context_items = [("Open", lambda a: None)]
        self.assertEqual(lst.context_menu(app, 6, 5), lst.context_items)
        self.assertEqual(lst.sel, 3)
        lst.right_click = "select"
        self.assertIsNone(lst.context_menu(app, 6, 5))

    def test_the_wheel_moves_the_cursor(self):
        app, lst = make(sorted_source())
        draw(app)
        key(app, ("MOUSE_WHEEL_DOWN", 6, 6, None))
        self.assertEqual(lst.sel, 3)
        key(app, ("MOUSE_WHEEL_UP", 6, 6, None), ("MOUSE_WHEEL_UP", 6, 6, None))
        self.assertEqual(lst.sel, 0)

    def test_a_header_click_sorts(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, ("MOUSE_DOWN", 38, 1, 0), ("MOUSE_UP", 38, 1, 0))
        self.assertEqual((src.key, src.desc), ("size", False))
        key(app, ("MOUSE_DOWN", 38, 1, 0), ("MOUSE_UP", 38, 1, 0))
        self.assertEqual((src.key, src.desc), ("size", True))
        key(app, ("MOUSE_DOWN", 5, 1, 0), ("MOUSE_UP", 5, 1, 0))
        self.assertEqual((src.key, src.desc), ("name", False))
        key(app, ("MOUSE_DOWN", 52, 1, 0), ("MOUSE_UP", 52, 1, 0))
        self.assertEqual(src.key, "mtime")

    def test_a_click_in_the_second_column_of_brief(self):
        app, lst = make(sorted_source(), view="brief")
        draw(app)
        key(app, ("MOUSE_DOWN", 30, 4, 0), ("MOUSE_UP", 30, 4, 0))
        self.assertEqual(lst.sel, 15 + 2)
        key(app, ("MOUSE_DOWN", 51, 3, 0), ("MOUSE_UP", 51, 3, 0))
        self.assertEqual(lst.sel, 30 + 1)
        key(app, ("MOUSE_DOWN", 21, 3, 0), ("MOUSE_UP", 21, 3, 0))   # on a rule
        self.assertEqual(lst.sel, 31)


class Colours(unittest.TestCase):
    def rows(self):
        return [("..", None, None, None, PARENT),
                ("adir", None, MT, 0o755, DIR),
                ("run.sh", 10, MT, 0o755, 0),
                ("pack.tar.gz", 10, MT, 0o644, 0),
                ("disk.img", 10, MT, 0o644, ARCHIVE),
                (".hid", 1, MT, 0o644, 0),
                ("ln", 1, MT, 0o777, LINK),
                ("dead", 1, MT, 0o777, LINK | BROKEN),
                ("tty0", 0, MT, 0o660, SPECIAL),
                ("plain.txt", 5, MT, 0o644, 0),
                ("flagexec", 5, MT, None, EXEC),
                (".hiddir", None, MT, 0o755, DIR | HIDDEN)]

    def test_file_group(self):
        want = ["dir", "dir", "exec", "archive", "archive", "hidden", "link", "broken",
                "special", "normal", "exec", "hidden"]
        got = [file_group(n, m, f) for n, _s, _t, m, f in self.rows()]
        self.assertEqual(got, want)

    def test_every_group_has_a_theme_role(self):
        from console_ui.themes import ROLE_KEYS
        for group, (role, _at) in GROUPS.items():
            self.assertIn(role, ROLE_KEYS, group)
        for name, role in ROLES.items():
            for r in (role if isinstance(role, tuple) else (role,)):
                self.assertIn(r, ROLE_KEYS, name)

    def test_names_are_drawn_in_the_role_of_their_group(self):
        src = ListSource(self.rows())
        app, lst = make(src)
        scr = draw(app)
        for i, (name, _s, _t, m, f) in enumerate(self.rows()):
            if i == 0:
                continue                                  # the cursor row
            y = 2 + i
            role, at = GROUPS[file_group(name, m, f)]
            _ch, fg, bg, got = cell(scr, 1, y)
            self.assertEqual(fg, role, name)
            self.assertEqual(bg, ROLES["bg"], name)
            if f & (DIR | PARENT):
                self.assertTrue(got & BOLD, name)
            else:
                self.assertEqual(got & BOLD, at & BOLD, name)

    def test_the_cursor_row_is_highlighted_across_its_columns(self):
        src = ListSource(self.rows())
        app, lst = make(src)
        scr = draw(app)
        fg, bg = ROLES["cursor"]
        for x in (1, 20, 40, 58):
            self.assertEqual(cell(scr, x, 2)[1:3], (fg, bg), x)
        self.assertEqual(cell(scr, 1, 3)[2], ROLES["bg"])
        key(app, "DOWN")
        scr = draw(app)
        self.assertEqual(cell(scr, 1, 3)[1:3], (fg, bg))
        self.assertEqual(cell(scr, 1, 2)[2], ROLES["bg"])

    def test_an_unfocused_list_shows_a_quieter_cursor_and_frame(self):
        src = ListSource(self.rows())
        app, lst = make(src, focus=False)
        scr = draw(app)
        self.assertEqual(cell(scr, 1, 2)[1:3], ROLES["cursor_idle"])
        self.assertEqual(cell(scr, 0, 5)[1], ROLES["frame"])
        app._focus_widget(lst)
        scr = draw(app)
        self.assertEqual(cell(scr, 0, 5)[1], ROLES["frame_focus"])
        self.assertEqual(cell(scr, 1, 2)[1:3], ROLES["cursor"])

    def test_groups_and_roles_belong_to_the_instance(self):
        a = FileList(0, 0, 20, 8)
        b = FileList(0, 0, 20, 8)
        a.groups["dir"] = ("danger", 0)
        a.roles["bg"] = "winBg2"
        self.assertEqual(b.groups["dir"], GROUPS["dir"])
        self.assertEqual(b.roles["bg"], "winBg")

    def test_a_replaced_classifier(self):
        src = ListSource(self.rows())
        app, lst = make(src)
        lst.classify = lambda name, mode, flags: "special" if name == "plain.txt" else "normal"
        scr = draw(app)
        self.assertEqual(cell(scr, 1, 2 + 9)[1], GROUPS["special"][0])
        self.assertEqual(cell(scr, 1, 2 + 2)[1], GROUPS["normal"][0])


class Text(unittest.TestCase):
    def test_the_status_row_describes_the_cursor_item(self):
        src = sorted_source()
        app, lst = make(src)
        scr = draw(app)
        self.assertIn("Up", row_text(scr, 18))
        key(app, "DOWN", "DOWN", "DOWN", "DOWN")
        scr = draw(app)
        line = row_text(scr, 18)
        self.assertIn(src.rows[4][0], line)
        self.assertIn("0", line)
        self.assertIn(time.strftime("%Y-%m-%d", time.localtime(src.rows[4][2])), line)
        key(app, "DOWN")
        self.assertIn(src.rows[5][0], row_text(draw(app), 18))

    def test_the_foot_line_uses_the_totals_of_the_source(self):
        src = sorted_source()
        src.totals = lambda: (40, 3, 123456)
        app, lst = make(src)
        scr = draw(app)
        self.assertIn("120.6 KB in 40 files, 3 folders", row_text(scr, H - 1))
        src.totals = lambda: (1, 0, 5)
        self.assertIn("5 B in 1 file", row_text(draw(app), H - 1))
        src.loading = True
        self.assertIn("Loading… 44", row_text(draw(app), H - 1))

    def test_text_follows_the_language(self):
        try:
            i18n.set("de")
            src = sorted_source()
            src.totals = lambda: (2, 1, 2048)
            app, lst = make(src, title="x")
            scr = draw(app)
            self.assertIn("Größe", row_text(scr, 1))
            self.assertIn("Ordner", row_text(scr, find_row(scr, "dir01")))
            self.assertIn("2,0 KB in 2 Dateien, 1 Ordner", row_text(scr, H - 1))
            key(app, "ALT_f")
            self.assertIn("Suche: f", row_text(draw(app), H - 1))
        finally:
            i18n.set("en")

    def test_every_key_of_the_text_exists_in_every_table(self):
        import json
        base = os.path.join(REPO, "console_ui", "i18n")
        with open(os.path.join(base, "en.json"), encoding="utf-8") as f:
            en = json.load(f)
        keys = [k for k in en if k.startswith("files.") or k in ("hint.filelist",)]
        self.assertGreater(len(keys), 15)
        for code in ("de", "es", "fr", "hu"):
            with open(os.path.join(base, code + ".json"), encoding="utf-8") as f:
                tb = json.load(f)
            self.assertEqual([k for k in keys if k not in tb], [], code)
        for k in ("files.col.name", "files.col.size", "files.col.date", "files.col.time",
                  "files.col.mode"):
            self.assertIn(k, en)

    def test_the_status_bar_hint_is_the_list_hint(self):
        app, lst = make(sorted_source())
        text, _role = App._status_hint(lst)
        self.assertEqual(text, i18n.t("hint.filelist"))


class Keys(unittest.TestCase):
    def test_every_action_of_the_table_is_a_method_and_named(self):
        for k, act in FILELIST_KEYS.items():
            name = act[0] if isinstance(act, tuple) else act
            self.assertIn(name, FileList.ACTIONS, k)
            self.assertTrue(callable(getattr(FileList, name)), name)

    def test_perform_runs_an_action_by_name(self):
        app, lst = make(sorted_source())
        draw(app)
        lst.perform("down")
        lst.perform("down")
        self.assertEqual(lst.sel, 2)
        lst.perform("set_view", "brief")
        self.assertEqual(lst.view, "brief")
        lst.perform("quick_search", "f")
        self.assertEqual(lst.search_text, "f")
        lst.perform("cancel_search")
        with self.assertRaises(KeyError):
            lst.perform("no_such_action")
        with self.assertRaises(KeyError):
            lst.perform("_goto")

    def test_the_table_is_data_the_app_replaces(self):
        app, lst = make(sorted_source(), keymap={"j": "down", "k": "up", "x": ("sort", "size"),
                                                 "DOWN": "end"})
        draw(app)
        key(app, "j", "j", "k")
        self.assertEqual(lst.sel, 1)
        key(app, "DOWN")
        self.assertEqual(lst.sel, 43)
        self.assertFalse(lst.on_key("UP", app))           # no longer bound
        key(app, "x")
        self.assertEqual(lst.sort_key, "size")
        lst.keymap["q"] = lambda w, a: w.perform("home")
        key(app, "q")
        self.assertEqual(lst.sel, 0)
        self.assertEqual(FILELIST_KEYS["DOWN"], "down")   # the module table stays as it was
        other = FileList(0, 0, 20, 8)
        self.assertEqual(other.keymap, FILELIST_KEYS)
        self.assertIsNot(other.keymap, FILELIST_KEYS)

    def test_unbound_keys_are_not_taken(self):
        app, lst = make(sorted_source())
        draw(app)
        for k in ("F1", "CTRL_X", "ESCAPE", "TAB", "x", " "):
            self.assertFalse(lst.on_key(k, app), k)

    def test_every_key_of_the_table_reaches_its_action(self):
        app, lst = make(BigSource(5000), on_activate=lambda *a: None)
        draw(app)
        calls = []
        lst.perform = lambda name, *args, **kw: calls.append((name,) + args)
        for k, act in sorted(FILELIST_KEYS.items()):
            del calls[:]
            self.assertTrue(lst.on_key(k, app), k)
            want = act if isinstance(act, tuple) else (act,)
            self.assertEqual(calls, [want], k)
        self.assertGreaterEqual(len(FILELIST_KEYS), 30)

    def test_far_keys_by_their_effect(self):
        src = sorted_source()
        app, lst = make(src)
        draw(app)
        key(app, "SHIFT_PGDN", "SHIFT_PGUP")
        self.assertEqual(lst.sel, 0)
        self.assertEqual(lst.selected_count(), 15)       # rows 1..15, ".." is not one
        lst.clear_selection()
        refreshed = []
        src.refresh = lambda: refreshed.append(1)
        key(app, "CTRL_R")
        self.assertEqual(refreshed, [1])
        # Ins on a file selects it and moves down, on ".." only moves
        lst.set_source(src)
        key(app, "INSERT", "INSERT")
        self.assertEqual((lst.sel, lst.selected_count()), (2, 1))

    def test_actions_through_the_harness_loop(self):
        app, lst = make(sorted_source(), title="/")
        frames = Harness(app, size=(COLS, ROWS)).run([["DOWN", "DOWN", "INSERT"], ["CTRL_F6"]])
        self.assertIn("Size▲", frames[-1].row(1))
        self.assertEqual(lst.selected_count(), 1)


class Cost(unittest.TestCase):
    """The draw of a 200x60 panel does not depend on the number of rows."""

    @staticmethod
    def measure(n, reps=40, rounds=7):
        src = BigSource(n)
        app = App(cols=200, rows=62)
        app.intro = None
        lst = FileList(0, 0, 200, 60, source=src)
        app.add(lst)
        app._focus_widget(lst)
        scr = app.screen
        lst.move(n // 2)                                # somewhere in the middle
        lst.draw(scr, 0.0, app, True)
        best = None
        for _ in range(rounds):
            t0 = time.perf_counter()
            for _ in range(reps):
                lst.draw(scr, 0.0, app, True)
            dt = (time.perf_counter() - t0) / reps
            best = dt if best is None else min(best, dt)
        return best, src, lst

    def test_draw_cost_does_not_depend_on_the_row_count(self):
        small, _s, _l = self.measure(1000)
        big, src, lst = self.measure(1000000)
        pct = (big - small) / small * 100.0
        print("\nFileList draw 200x60: 1 000 rows %.0f us, 1 000 000 rows %.0f us (%+.1f %%)"
              % (small * 1e6, big * 1e6, pct))
        self.assertLess(big, small * 1.5 + 0.0005)
        # and the rows it read are the 55 it shows, no more
        del src.reads[:]
        lst.draw(lst._app.screen, 0.0, lst._app, True)
        self.assertEqual(len(src.reads), 55)


class Headless(unittest.TestCase):
    def test_the_module_stays_out_of_the_package_import(self):
        import subprocess
        code = ("import sys, console_ui, console_ui.vt\n"
                "print([m for m in sys.modules if m.startswith('console_ui.widgets')])")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True,
                             text=True, timeout=60,
                             env=dict(os.environ, PYTHONPATH=REPO))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()

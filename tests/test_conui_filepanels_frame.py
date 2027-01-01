"""
What a key or a click on a ``FileList`` acts on: the file the last frame
showed under the cursor or the pointer, or nothing.

``App`` handles a whole batch of input before it draws, and a source may
change between two frames. One class per way the two can come apart, then a
random test: sources that sort, refresh, load and answer late, followed by one
event or a batch, checked against the rows of the last frame. The last class
runs the sources of ``files_fakes`` through ``check_source`` and shows that it
finds a source that breaks the contract.
"""
import os
import random
import sys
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

from console_ui.app import App  # noqa: E402
from console_ui.widgets_files import (DIR, PARENT, PENDING, VIEWS, FileList,  # noqa: E402
                                      compile_mask)

from files_fakes import (MT, AsyncSource, BatchSource, BigSource, LateSource,  # noqa: E402
                         ListSource, PlainSource, StaticSource, check_source, draw, files,
                         key, nearest, row_text, sorted_source)

W, H = 62, 20                   # one list: header y 1, rows y 2..16


def make(src, w=W, h=H, **kw):
    app = App(cols=w, rows=h + 2)
    app.intro = None
    lst = FileList(0, 0, w, h, source=src, **kw)
    app.add(lst)
    app._focus_widget(lst)
    lst.opened = []
    lst.on_activate = lambda name, row, a: lst.opened.append(name)
    return app, lst


def down(x, y, btn=0):
    return ("MOUSE_DOWN", x, y, btn)


def up(x, y, btn=0):
    return ("MOUSE_UP", x, y, btn)


def double(x, y):
    return down(x, y), up(x, y), down(x, y), up(x, y)


class PendingName(unittest.TestCase):
    """The answer for ``set_cursor_name`` comes after the frame."""

    def make(self):
        src = AsyncSource(1000)
        app, lst = make(src)
        src.deliver(0, 15)
        lst.set_cursor_name("n000009")
        draw(app)
        self.assertEqual((lst.sel, lst.current_name()), (0, "n000000"))
        return app, lst, src

    def answer(self, src):
        src.index_answers["n000009"] = 9
        src.gen += 1

    def test_no_key_reaches_the_file_before_a_frame_shows_it(self):
        for k in ("ENTER", "INSERT", "SHIFT_DOWN", "SHIFT_PGDN", "SHIFT_END"):
            with self.subTest(key=k):
                app, lst, src = self.make()
                self.answer(src)
                key(app, k)
                self.assertEqual((lst.opened, lst.selected_names()), ([], []))
                self.assertIsNone(lst.current())
                draw(app)
                self.assertEqual((lst.sel, lst.current_name()), (9, "n000009"))
                key(app, "ENTER")
                self.assertEqual(lst.opened, ["n000009"])

    def test_while_it_is_pending_the_drawn_file_counts(self):
        app, lst, src = self.make()
        src.gen += 1
        key(app, "ENTER")
        self.assertEqual(lst.opened, ["n000000"])

    def test_a_double_click_and_the_context_menu(self):
        app, lst, src = self.make()
        self.answer(src)
        key(app, *double(5, 4))
        self.assertEqual(lst.opened, ["n000002"])
        app, lst, src = self.make()
        got = []
        lst.right_click = "menu"
        lst.context_items = lambda w, a: got.append(w.current_name())
        self.answer(src)
        lst.context_menu(app, 5, 5)
        lst.context_menu(app, 5, 18)            # no row there
        self.assertEqual(got, ["n000003", "n000003"])

    def test_a_name_that_is_known_at_once_waits_for_the_frame_too(self):
        app, lst = make(sorted_source())
        draw(app)
        lst.set_cursor_name("f07.txt")
        key(app, "ENTER")
        self.assertEqual(lst.opened, [])
        draw(app)
        key(app, "ENTER")
        self.assertEqual(lst.opened, ["f07.txt"])


class QuickSearchAnswer(unittest.TestCase):
    def make(self):
        src = LateSource(files(30))
        app, lst = make(src)
        draw(app)
        src.poll()
        draw(app)
        key(app, "ALT_f", "ALT_0", "ALT_5")
        draw(app)
        self.assertEqual(lst.current_name(), "..")
        src.poll()                              # the answer is there now
        return app, lst

    def test_an_answer_between_the_frame_and_the_key(self):
        for k in ("ENTER", "INSERT", "SHIFT_DOWN"):
            app, lst = self.make()
            key(app, k)
            self.assertEqual((lst.opened, lst.selected_names()), ([], []))

    def test_the_draw_goes_there(self):
        app, lst = self.make()
        self.assertIsNone(lst.current())
        draw(app)
        self.assertEqual(lst.current_name(), "f05.txt")

    def test_an_answer_ends_the_wait_for_an_older_one(self):
        src = LateSource(files(30))
        app, lst = make(src)
        draw(app)
        src.poll()
        draw(app)
        real = src.find_prefix
        key(app, "ALT_d")                       # has to wait
        src.find_prefix = lambda q, start, forward: 7
        key(app, "ALT_i")                       # answered at once
        src.find_prefix = real
        self.assertEqual(lst.sel, 7)
        src.poll()
        draw(app)
        self.assertEqual(lst.sel, 7)

    def test_the_numeric_pad_types_its_character(self):
        rows = [(n, 1, MT, 0o644, 0) for n in ("a", "a+b-c*d", "z")]
        app, lst = make(ListSource(rows))
        draw(app)
        key(app, "ALT_a", "KP_PLUS", "ALT_b", "KP_MINUS", "ALT_c", "KP_STAR")
        self.assertEqual((lst.search_text, lst.sel), ("a+b-c*", 1))
        self.assertEqual(lst.selected_count(), 0)

    def test_the_parent_row_is_never_found(self):
        app, lst = make(PlainSource(files(3)))
        draw(app)
        self.assertIsNone(lst._find_prefix("..", 0, True))
        self.assertIsNone(lst._find_prefix(".", 2, False))


class NotLoadedWhenDrawn(unittest.TestCase):
    def test_a_row_that_arrives_after_the_frame(self):
        src = AsyncSource(100)
        app, lst = make(src)
        draw(app)
        self.assertIn("…", row_text(app.screen, 2))
        src.deliver(0, 15)
        key(app, "ENTER", "INSERT")
        self.assertEqual((lst.opened, lst.selected_names()), ([], []))
        key(app, "UP", "SHIFT_DOWN")            # "…" was drawn there as well
        self.assertEqual(lst.selected_names(), [])
        key(app, down(5, 5, 2), up(5, 5, 2), *double(5, 6))
        self.assertEqual((lst.opened, lst.selected_names()), ([], []))
        draw(app)
        key(app, "ENTER")
        self.assertEqual(lst.opened, [lst.current_name()])


class SilentSource(unittest.TestCase):
    """A sort without ``epoch`` and ``gen`` to tell of it."""

    def test_a_sort_the_list_asked_for(self):
        rows = [("a", 9, MT, 0, 0), ("b", 5, MT, 0, 0), ("c", 1, MT, 0, 0), ("d", 0, MT, 0, 0)]
        for k in ("ENTER", "INSERT"):
            app, lst = make(StaticSource(rows))
            draw(app)
            key(app, "DOWN")
            draw(app)
            key(app, "CTRL_F6", k)              # by size: another row at index 1
            self.assertEqual(lst.opened + lst.selected_names(), ["b"])

    def test_a_click_after_it(self):
        rows = [("a", 9, MT, 0, 0), ("b", 5, MT, 0, 0), ("c", 1, MT, 0, 0), ("d", 0, MT, 0, 0)]
        app, lst = make(StaticSource(rows))
        draw(app)
        key(app, "CTRL_F6", down(5, 2, 2))
        self.assertEqual(lst.selected_names(), ["a"])

    def test_a_change_nobody_told_of(self):
        src = PlainSource(files(5, parent=False))
        app, lst = make(src)
        draw(app)
        src.data.reverse()
        key(app, "ENTER", "INSERT")
        self.assertEqual((lst.opened, lst.selected_names()), ([], []))


class Pointer(unittest.TestCase):
    """The pointer means the cell of the last frame."""

    def test_after_a_scroll_in_the_same_batch(self):
        app, lst = make(sorted_source())
        scr = draw(app)
        name = row_text(scr, 7, 1, 12).split()[0]
        key(app, "PGDN", "PGDN", down(5, 7, 2), up(5, 7, 2))
        self.assertEqual(lst.selected_names(), [name])
        self.assertEqual(lst.current_name(), name)

    def test_after_another_view_in_the_same_batch(self):
        app, lst = make(sorted_source())
        scr = draw(app)
        name = row_text(scr, 9, 1, 12).split()[0]
        lst.set_view("brief")
        key(app, *double(30, 9))
        self.assertEqual(lst.opened, [name])

    def test_a_double_click_that_lands_on_no_row(self):
        app, lst = make(sorted_source(3))
        draw(app)
        lst.move(2)
        for x, y in ((5, 1), (5, 15), (5, 18), (0, 5), (5, 19)):
            with self.subTest(x=x, y=y):
                draw(app)
                key(app, *double(x, y))
                self.assertEqual(lst.opened, [])
                key(app, "ENTER")               # a key of its own counts at once
                self.assertEqual(len(lst.opened), 1)
                del lst.opened[:]

    def test_a_column_that_went_away(self):
        src = BatchSource(files(5))
        app, lst = make(src)
        lst.extra_columns = ["owner"]
        x = row_text(draw(app), 1).index("Owner")
        src.columns = lambda: ()
        lst.refresh()
        key(app, down(x, 1), up(x, 1))
        self.assertIsNotNone(draw(app))


class AnotherSource(unittest.TestCase):
    def test_nothing_acts_before_it_is_drawn(self):
        app, lst = make(sorted_source())
        draw(app)
        lst.set_source(sorted_source(5))
        self.assertEqual((lst.current(), lst.copy_text()), (None, ""))
        self.assertEqual(lst.current_name(), "..")      # where the panel stands
        key(app, "ENTER", "INSERT", "DOWN", "ENTER", *double(5, 5))
        self.assertEqual((lst.opened, lst.selected_names()), ([], []))
        draw(app)
        key(app, "ENTER")
        self.assertEqual(len(lst.opened), 1)

    def test_a_list_that_was_never_drawn_can_be_driven(self):
        _app, lst = make(sorted_source())
        lst.set_source(sorted_source(5))
        lst.move(2)
        self.assertEqual(lst.current_name(), "dir01")
        lst.toggle_select()
        self.assertEqual(lst.selected_names(), ["dir01"])

    def test_the_old_one_is_not_closed(self):
        old = sorted_source()
        old.close = lambda: self.fail("closed")
        _app, lst = make(old)
        lst.set_source(None)
        self.assertEqual((lst.selected_count(), lst.current()), (0, None))

    def test_a_list_too_small_to_show_a_row(self):
        app, lst = make(sorted_source())
        draw(app)
        lst.w = 3
        draw(app)
        key(app, "ENTER", "INSERT")
        self.assertEqual((lst.opened, lst.selected_names()), ([], []))


class AllBut(unittest.TestCase):
    """The selection "everything except these names"."""

    def make(self):
        src = sorted_source(6)
        app, lst = make(src)
        draw(app)
        lst.select_all()
        lst.mark_names(["f02.txt", "f03.txt"], on=False)
        return app, lst, src

    def test_an_exception_survives_its_file(self):
        app, lst, src = self.make()
        rows = list(src.orig)
        self.assertEqual(lst.selected_count(), 7)
        src.replace([r for r in rows if r[0] != "f02.txt"])
        lst.refresh()
        draw(app)
        self.assertEqual(lst.selected_count(), 7)       # 8 files are there, one is left out
        src.replace(rows)
        lst.refresh()
        self.assertEqual(lst.selected_count(), 7)
        self.assertFalse({"f02.txt", "f03.txt"} & set(lst.selected_names()))
        draw(app)
        self.assertFalse(lst.is_selected("f02.txt"))

    def test_the_bytes_leave_out_what_is_there_only(self):
        app, lst, src = self.make()
        src.total_size = 100
        lst.set_selection({"f02.txt": 10, "gone": 50}, all_=True)
        self.assertEqual(lst.selected_bytes(), 90)

    def test_inverted_it_is_a_selection_like_any(self):
        app, lst, src = self.make()
        src.replace([r for r in src.orig if r[0] != "f02.txt"])
        lst.refresh()
        draw(app)
        lst.invert_selection()
        self.assertEqual(lst.selected_names(), ["f03.txt"])

    def test_a_file_that_comes_later_is_selected(self):
        app, lst, src = self.make()
        before = lst.selection_snapshot()
        src.replace(src.orig + [("new", 1, MT, 0o644, 0)])
        src.refresh()
        self.assertIn("new", lst.selected_names())
        self.assertNotIn("new", before)
        self.assertIsInstance(before, list)

    def test_a_snapshot_waits_for_the_names(self):
        src = LateSource(files(6))
        app, lst = make(src)
        draw(app)
        lst.select_all()
        lst.mark_names(["f02.txt"], on=False)
        self.assertIs(lst.selection_snapshot(), PENDING)
        gen = src.gen
        src.poll()
        self.assertNotEqual(src.gen, gen)
        got = lst.selection_snapshot()
        self.assertEqual(sorted(got), sorted(r[0] for r in files(6)[1:] if r[0] != "f02.txt"))
        lst.clear_selection()
        self.assertEqual(lst.selection_snapshot(), [])
        src = AsyncSource(20)                   # no names_matching: row by row
        app, lst = make(src)
        lst.select_all()
        src.deliver(0, 19)
        self.assertIs(lst.selection_snapshot(), PENDING)
        self.assertEqual(len(lst.selected_names()), 19)
        src.deliver(19, 1)
        self.assertEqual(len(lst.selection_snapshot()), 20)


class FailedRead(unittest.TestCase):
    def test_the_selection_stays_and_the_border_says_why(self):
        src = sorted_source(6)
        app, lst = make(src)
        draw(app)
        lst.select_mask("f0[1-3]*")
        src.error = PermissionError(13, "Permission denied")
        src.replace([])
        lst.refresh()
        self.assertEqual(lst.selected_count(), 3)
        self.assertIn("Permission denied", row_text(draw(app), H - 1))
        self.assertEqual(lst.selected_count(), 3)
        src.error = None
        src.replace([r for r in files(6) if r[0] != "f02.txt"])
        src.refresh()
        self.assertNotIn("denied", row_text(draw(app), H - 1))
        self.assertEqual(sorted(lst.selected_names()), ["f01.txt", "f03.txt"])

    def test_a_text_and_what_is_neither(self):
        src = sorted_source(6)
        app, lst = make(src)
        src.error = "gone\x1b[2J"
        self.assertIn("gone\ufffd[2J", row_text(draw(app), H - 1))
        src.error = {"code": 5}
        self.assertIn("10 items", row_text(draw(app), H - 1))


class OnSelect(unittest.TestCase):
    """Called when another file is under the cursor, whatever the reason."""

    def make(self):
        src = sorted_source(6)
        app, lst = make(src)
        got = []
        lst.on_select = lambda i, a: got.append((i, lst.current_name()))
        draw(app)
        self.assertEqual(got, [])               # the first frame is no change
        key(app, "DOWN", "DOWN")
        draw(app)
        self.assertEqual([i for i, _n in got], [1, 2])
        del got[:]
        return app, lst, src, got

    def test_the_file_under_the_cursor_goes(self):
        app, lst, src, got = self.make()
        gone = lst.current_name()
        src.replace([r for r in src.orig if r[0] != gone])
        src.refresh()
        draw(app)
        draw(app)
        self.assertEqual(got, [(2, src.data[2][0])])

    def test_the_file_only_moves(self):
        app, lst, src, got = self.make()
        src.sort("name", True, True)
        draw(app)
        self.assertEqual(got, [])

    def test_a_name_set_by_the_app(self):
        app, lst, src, got = self.make()
        lst.set_cursor_name("f04.txt")
        draw(app)
        draw(app)
        self.assertEqual([n for _i, n in got], ["f04.txt"])


class SmallThings(unittest.TestCase):
    def test_a_view_of_unknown_columns_only(self):
        app, lst = make(sorted_source())
        lst.views = {"odd": {"cols": 1, "fields": ("colour", "taste")}}
        lst.view = "odd"
        scr = draw(app)
        self.assertIn("dir00", row_text(scr, 3))

    def test_masks_and_newlines(self):
        for mask in ("*", "*.*", "a*", "a?b.txt", "*.txt", "a[\n]b*"):
            self.assertTrue(compile_mask(mask)("a\nb.txt"), mask)
        self.assertFalse(compile_mask("*|a*")("a\nb"))


# ---- the random test ------------------------------------------------------
class Holes(ListSource):
    """Rows that come and go without a word, answers that may be PENDING."""

    def __init__(self, rows, rnd):
        ListSource.__init__(self, rows)
        self.rnd = rnd
        self.pend = 0.0
        self.holes = ()

    def index_of(self, name):
        if self.pend and self.rnd.random() < self.pend:
            return PENDING
        return ListSource.index_of(self, name)

    def row(self, i):
        return None if i in self.holes else self.data[i]

    def rows(self, lo, hi):
        return [self.row(i) for i in range(lo, min(hi, len(self.data)))]


class Random(unittest.TestCase):
    """``RUNS`` runs for each seed: some history, a frame, changes, then one
    event. What was opened or marked is the file of that frame."""

    SEEDS = (1, 2, 3, 4)
    RUNS = 500
    EVENTS = ("ENTER", "INSERT", "SHIFT_DOWN", "current", "click", "right", "double",
              "menu", "batch")

    def rows(self, names):
        rnd = self.rnd
        return [("..", None, None, None, PARENT)] + [
            (n, rnd.randint(0, 5), MT + rnd.randint(0, 5), 0o644,
             DIR if n[1:] < "10" else 0) for n in names]

    def change(self, src):
        rnd = self.rnd
        c = rnd.randint(0, 5)
        if c == 0:
            src.sort(rnd.choice(("name", "size", "mtime", "ext")), rnd.random() < .5,
                     rnd.random() < .7)
        elif c == 1:
            have = {r[0] for r in src.orig}
            new = {"n%02d" % rnd.randint(0, 99) for _ in range(rnd.randint(0, 3))} - have
            src.replace([r for r in src.orig if r[4] & PARENT or rnd.random() < .7]
                        + self.rows(sorted(new))[1:])
            src.refresh()
        elif isinstance(src, LateSource):
            src.poll(rnd.randint(0, 3))
        elif isinstance(src, Holes):
            n = len(src.data)
            src.holes = set(rnd.sample(range(n), min(3, n))) if c < 4 else ()
            src.gen += 1

    def one(self, where):
        rnd = self.rnd
        pool = ["%s%02d" % (rnd.choice("aAbB"), k) for k in range(rnd.choice((3, 8, 60)))]
        kind = rnd.choice((Holes, Holes, LateSource, StaticSource))
        src = Holes(self.rows(pool), rnd) if kind is Holes else kind(self.rows(pool))
        if kind is Holes and rnd.random() < .3:
            src.pend = .5
        app, lst = make(src, 60, 16, view=rnd.choice(sorted(VIEWS)))
        draw(app)

        def change():
            if kind is StaticSource:
                lst.sort(rnd.choice(("name", "size", "mtime")), rnd.random() < .5)
            else:
                self.change(src)
        for _ in range(rnd.randint(1, 5)):
            for _ in range(rnd.randint(0, 3)):
                change()
            r = rnd.random()
            if r < .3:
                lst.set_cursor_name(rnd.choice(pool))
            elif r < .4:
                lst.quick_search(rnd.choice("aAbBn"))
            else:
                key(app, rnd.choice(("DOWN", "UP", "PGDN", "END", "HOME", "CTRL_F6")))
            if rnd.random() < .85:
                draw(app)
        lst.cancel_search()
        draw(app)
        _stamp, first, rows = lst._st.drawn     # what the frame shows
        cur = rows[lst.sel - first] if first <= lst.sel < first + len(rows) else None
        cur = cur and cur[0]
        for _ in range(rnd.randint(1, 3)):
            change()
        lst.clear_selection()
        del lst.opened[:]
        want, got = cur, lst.opened
        ev = rnd.choice(self.EVENTS)
        if ev in ("ENTER", "INSERT", "SHIFT_DOWN"):
            key(app, ev)
        elif ev == "current":
            got.append(lst.current_name())
        elif ev == "batch":
            lst.current()
            if lst._st.moved:                   # another order: moving brings no unseen file
                key(app, rnd.choice(("DOWN", "PGDN", "HOME")), "ENTER", "INSERT")
                want = None
        else:
            x, y = rnd.randint(1, 58), rnd.randint(1, 13)
            hit = lst._hit(x, y, first, first + len(rows))
            item = hit is not None and hit[0] == "item"
            row = rows[hit[1] - first] if item else None
            want = row and row[0]
            if ev == "right":
                key(app, down(x, y, 2))
            elif ev == "double":
                key(app, *double(x, y))
            elif ev == "menu":
                lst.right_click = "menu"
                lst.context_items = lambda w, a: got.append(w.current_name())
                lst.context_menu(app, x, y)
                want = want if item else cur
            else:
                key(app, down(x, y))
                if item:
                    got.append(lst.current_name())
        acted = {n for n in got + lst.selected_names() if n not in (None, "..")}
        self.assertLessEqual(acted, {want}, "%s, event %s, %s" % (where, ev, kind.__name__))
        return bool(acted)

    def test_it_acts_on_the_drawn_file_or_on_none(self):
        acted = 0
        for seed in self.SEEDS:
            self.rnd = random.Random(seed)
            for run in range(self.RUNS):
                acted += self.one("seed %d, run %d" % (seed, run))
        # and not on none because it never acts at all
        self.assertGreater(acted, self.RUNS * len(self.SEEDS) // 4)


class Contract(unittest.TestCase):
    ROWS = files(12) + [("b.TXT", 5, MT, 0, 0), ("B.txt", 5, MT, 0, 0), ("b.txt", 5, None, 0, 0),
                        (".rc", None, MT, None, 0), ("x.", 7, MT + 1, 0, 0),
                        ("Z.d", None, MT, 0, DIR), ("a\nb.txt", 1, 2, 3, 0), ("İx", 1, 1.5, 3, 0), ("straße", 1, 1, 3, 0)]

    def test_the_fakes_keep_it(self):
        batch = BatchSource(self.ROWS)
        batch.cells.update({(r[0], "ctime"): i // 2 for i, r in enumerate(self.ROWS) if i % 5})
        batch.sort_keys = lambda: ["name", "ctime", "unsorted"]
        for src in (ListSource(self.ROWS), LateSource(self.ROWS), batch, ListSource([]),
                    LateSource([]), PlainSource(self.ROWS), ListSource(files(4, parent=False)),
                    LateSource(files(4))):
            with self.subTest(source=type(src).__name__, rows=src.count()):
                check_source(self, src)

    def test_the_big_one_answers_by_prefix_like_the_others(self):
        for rev in (False, True):
            src = BigSource(150)
            src.sort("name", rev, True)
            names = [src.row(i)[0] for i in range(150)]
            for q in ("item", "item00000", "item0000101", "x"):
                for start in (-4, 0, 9, 70, 149, 150, 400):
                    for fwd in (True, False):
                        self.assertEqual(src.find_prefix(q, start, fwd),
                                         nearest(names, q, start, fwd), (rev, q, start, fwd))

    def test_it_finds_what_is_wrong(self):
        class NoEpoch(ListSource):
            epoch = property(lambda self: 0, lambda self, v: None)

        class Restless(ListSource):
            def sort(self, *a):
                ListSource.sort(self, *a)
                self.epoch += 1

        class Folds(ListSource):
            def _key(self, r):
                return (r[0].casefold(), r[0])

        class FindsParent(ListSource):
            def find_prefix(self, q, start, forward=True):
                for i, r in enumerate(self.data):
                    if r[0].lower().startswith(q.lower()):
                        return i

        class ForgetsDirs(ListSource):
            def names_matching(self, mask):
                return [r[0] for r in self.data if not r[4] & (DIR | PARENT)]

        class NoGen(LateSource):
            gen = property(lambda self: 0, lambda self, v: None)

        class Twins(ListSource):
            def __init__(self, rows):
                ListSource.__init__(self, rows + rows[-1:])

        for cls in (NoEpoch, Restless, Folds, FindsParent, ForgetsDirs, NoGen, Twins):
            with self.subTest(source=cls.__name__):
                with self.assertRaises(AssertionError):
                    check_source(self, cls(self.ROWS), limit=0.3)


if __name__ == "__main__":
    unittest.main()

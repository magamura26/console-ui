"""
Table row cache and the other phase D2 caches of the render-performance
plan: the cells a data row drew are written back when its runs come out
the same (``Table.row_cache``), ``Table._row_runs`` built from a per-draw
column plan, ``Screen.fit`` kept for non-ASCII strings
(``Screen.fit_cache``), and an Image handed to the terminal (kitty) crops
and scales only when it uploads.

The reference for every check is the path the switch restores: a table
drawn with ``row_cache = False`` (every run through ``text``) must leave
the same cells and the same dirty mask, frame after frame, whatever
changes in between: data changed in place, a role callback that reads
outside state, selection, scrolling, column widths, views, the clip.
"""
import os
import random
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import BOLD, Screen, display_width  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets import CheckTable, DataTable, Table  # noqa: E402

PAL = THEMES["syard"]


def ref_row_runs(self, row, lay, fmts, inner, on):
    """``Table._row_runs`` as it was before phase D2 (closures, per-row
    column lookups), kept verbatim as the reference."""
    rfg, rat = ("selFg", 0) if on else ("text", 0)
    tat = BOLD if on else 0
    runs = []
    pos = 0

    def emit(x, text, fg, at):
        if runs:
            lx, lt, lfg, lat = runs[-1]
            if lfg == fg and lat == at and lx + len(lt) == x:
                runs[-1] = (lx, lt + text, fg, at)
                return
        runs.append((x, text, fg, at))

    def blank(upto):
        nonlocal pos
        end = min(upto, inner)
        if end > pos:
            emit(pos, " " * (end - pos), rfg, rat)
        pos = max(pos, upto)

    seps = self.separators and not on
    for k, (c, col, off, cw) in enumerate(lay):
        if off > pos:
            blank(off)
        raw = self._cell(row, c)
        val = str(fmts[k](raw))
        role = "selFg" if on else col.get("role", "text")
        if callable(role):
            role = col["role"](raw, row)
        if col.get("align") == "right":
            pad = max(0, cw - display_width(val))
            if pad:
                blank(off + pad)
        shown = Screen.fit(val, cw, ellipsis=True)
        if shown:
            emit(pos, shown, role, tat)
            pos += len(shown)
        if off + cw > pos:
            blank(off + cw)
        sx = off + col["w"]
        if seps and self._sep_visible(c, sx, inner):
            if sx > pos:
                blank(sx)
            emit(sx, "│", "border", 0)
            pos = sx + 1
    if pos < inner:
        blank(inner)
    return runs


WORDS = ["", "idx-01", "a much longer cell value", "漢字テキスト", "café", "x", "—", 42, None, 3.5]


def rand_cols(rng, n):
    cols = []
    for _ in range(n):
        col = {"title": "T%d" % len(cols), "w": rng.randint(1, 14)}
        if rng.random() < 0.4:
            col["align"] = "right"
        r = rng.random()
        if r < 0.3:
            col["role"] = rng.choice(["accent", "textDim"])
        elif r < 0.5:
            col["role"] = lambda v, row: "success" if str(v) < "m" else "danger"
        if rng.random() < 0.3:
            col["fmt"] = lambda v: "<%s>" % (v,)
        cols.append(col)
    return cols


def rand_rows(rng, ncols, n):
    return [[rng.choice(WORDS) for _ in range(ncols)] for _ in range(n)]


class TestRowRuns(unittest.TestCase):
    def test_same_runs_as_before(self):
        for seed in range(300):
            rng = random.Random(seed)
            ncols = rng.randint(1, 6)
            cls = rng.choice([Table, DataTable])
            t = cls(0, 0, rand_cols(rng, ncols), rand_rows(rng, ncols, 5),
                    w=rng.randint(4, 70), h=8, separators=rng.random() < 0.7)
            if cls is DataTable:
                t.col_off = rng.randint(0, ncols - 1)
            lay, inner = t._layout(), t._inner()
            fmts = [t._col_fmt(c) for c, _col, _off, _cw in lay]
            for row in t.rows:
                for on in (False, True):
                    self.assertEqual(t._row_runs(row, lay, fmts, inner, on),
                                     ref_row_runs(t, row, lay, fmts, inner, on), seed)


def state(scr):
    return (scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:], bytes(scr._dirty))


class World:
    """Outside state a role callback reads (like a "price moved" flash)."""
    flash = set()


def flash_role(v, row):
    return "success" if row[0] in World.flash else "text"


def make_pair(kind, rng):
    cols = [{"title": "Name", "w": 10, "role": flash_role},
            {"title": "Value", "w": 8, "align": "right", "fmt": lambda v: "%s" % (v,)},
            {"title": "Text", "w": 14},
            {"title": "Spark", "w": 6, "fmt": lambda h: "".join("▁▃▅▇"[x % 4] for x in h)}]
    rows = [["r%02d" % i, i * 7, rng.choice(WORDS), [i, i + 1, i + 2]] for i in range(40)]
    tables = []
    for cached in (True, False):
        if kind == "check":
            t = CheckTable(1, 1, cols, rows, w=40, h=12)
        elif kind == "plain":
            t = Table(1, 1, cols, rows, w=40, h=12)
        else:
            t = DataTable(1, 1, cols, rows, w=40, h=12)
        t.row_cache = cached
        tables.append(t)
    return tables, rows


class FakeApp:
    zebra = True


class TestRowCacheIsDrawEveryRow(unittest.TestCase):
    def run_kind(self, kind, seed):
        rng = random.Random(seed)
        (tc, tp), rows = make_pair(kind, rng)
        sc, sp = Screen(50, 16), Screen(50, 16)
        app = FakeApp()
        for frame in range(40):
            op = rng.random()
            if op < 0.25:
                d = rng.choice((-1, 1, 1, 5))
                for t in (tc, tp):
                    t.sel = max(0, min(len(rows) - 1, t.sel + d))
            elif op < 0.35:
                r = rng.randrange(len(rows))
                rows[r][1] = rng.randint(0, 999)            # data changed in place
            elif op < 0.42:
                rows[rng.randrange(len(rows))][3].append(rng.randint(0, 9))  # a list in a cell
            elif op < 0.5:
                World.flash = {"r%02d" % rng.randrange(40)}  # outside state
            elif op < 0.55:
                w = rng.randint(3, 16)
                for t in (tc, tp):
                    t.cols[2]["w"] = w                       # the same dict: shared
            elif op < 0.6 and kind != "plain":
                off = rng.randint(0, 2)
                for t in (tc, tp):
                    t.col_off = off
            elif op < 0.65:
                app.zebra = not app.zebra
            elif op < 0.7 and kind != "plain":
                mode = rng.choice(("row", "cell", "column"))
                for t in (tc, tp):
                    t.select = mode
            elif op < 0.75:
                rows.sort(key=lambda r: str(r[2]))
            blind = rng.random() < 0.5
            clip = (rng.randint(0, 20), rng.randint(0, 8), rng.randint(5, 50),
                    rng.randint(3, 16)) if rng.random() < 0.3 else None
            for t, scr in ((tc, sc), (tp, sp)):
                if blind:
                    scr.begin_frame()
                if clip:
                    scr.push_clip(*clip)
                t.draw(scr, PAL, app, frame % 3 == 0)
                if clip:
                    scr.pop_clip()
                if blind:
                    scr.end_frame()
            self.assertEqual(state(sc), state(sp), (kind, seed, frame))
            if rng.random() < 0.5:
                sc.render(PAL)
                sp.render(PAL)

    def test_datatable(self):
        for seed in range(25):
            self.run_kind("data", seed)

    def test_checktable(self):
        for seed in range(15):
            self.run_kind("check", seed)

    def test_plain_table(self):
        for seed in range(15):
            self.run_kind("plain", seed)


class TestOldRowRunsSignature(unittest.TestCase):
    """``Table._row_runs`` gained the ``plan`` argument. A subclass that
    overrides it with the five arguments of before is called with five."""

    COLS = [{"title": "Name", "w": 10}, {"title": "N", "w": 6, "align": "right"}]
    ROWS = [["r%02d" % i, i] for i in range(20)]

    def draw(self, table):
        scr = Screen(40, 12)
        table.draw(scr, PAL, FakeApp(), True)
        return state(scr)

    def test_an_override_with_the_old_signature_draws(self):
        seen = []

        class Upper(DataTable):
            def _row_runs(self, row, lay, fmts, inner, on):
                seen.append(row[0])
                runs = DataTable._row_runs(self, row, lay, fmts, inner, on)
                return [(x, text.upper(), fg, at) for x, text, fg, at in runs]

        for cached in (True, False):
            t = Upper(1, 1, self.COLS, self.ROWS, w=30, h=8)
            t.row_cache = cached
            cells = self.draw(t)
            self.assertIn("R00", "".join(cells[0]), "row_cache=%s" % cached)
        self.assertTrue(seen)

    def test_overrides_that_take_it_get_the_plan(self):
        got = []

        class WithPlan(DataTable):
            def _row_runs(self, row, lay, fmts, inner, on, plan=None):
                got.append(plan is not None)
                return DataTable._row_runs(self, row, lay, fmts, inner, on, plan)

        class Star(DataTable):
            def _row_runs(self, *args, **kw):
                got.append(len(args) == 6)
                return DataTable._row_runs(self, *args, **kw)

        plain = self.draw(DataTable(1, 1, self.COLS, self.ROWS, w=30, h=8))
        for cls in (WithPlan, Star):
            del got[:]
            self.assertEqual(self.draw(cls(1, 1, self.COLS, self.ROWS, w=30, h=8)), plain)
            self.assertTrue(got and all(got), cls.__name__)


class TestScrollReusesRows(unittest.TestCase):
    def test_one_row_drawn_after_a_scroll(self):
        rows = [["row %d" % i, i] for i in range(100)]
        t = DataTable(0, 0, [{"title": "A", "w": 12}, {"title": "B", "w": 6}], rows,
                      w=30, h=14)
        scr = Screen(30, 14)
        app = FakeApp()
        app.zebra = False
        t.sel = 20
        t.draw(scr, PAL, app, True)
        t.sel = 21                  # the view scrolls by one row, sel moves
        t.draw(scr, PAL, app, True)
        drawn = []
        real = scr.text
        y0, n = t._data_y(), t._vis()

        def text(x, y, *a, **k):
            if y0 <= y < y0 + n:
                drawn.append(y)
            return real(x, y, *a, **k)
        scr.text = text
        t.sel = 22
        t.draw(scr, PAL, app, True)
        # the old selected row loses the highlight, the new last row is new
        self.assertEqual(len(set(drawn)), 2, drawn)
        t.row_cache = False
        del drawn[:]
        t.draw(scr, PAL, app, True)
        self.assertEqual(len(set(drawn)), n)


class TestFitCache(unittest.TestCase):
    def test_same_results_with_and_without(self):
        rng = random.Random(3)
        alphabet = "abc漢字é́😀 "
        cases = [("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12))),
                  rng.randint(-1, 14), rng.random() < 0.5) for _ in range(2000)]
        got = [Screen.fit(s, w, e) for s, w, e in cases]
        got2 = [Screen.fit(s, w, e) for s, w, e in cases]   # from the cache
        old = Screen.fit_cache
        Screen.fit_cache = 0
        try:
            ref = [Screen.fit(s, w, e) for s, w, e in cases]
        finally:
            Screen.fit_cache = old
        self.assertEqual(got, ref)
        self.assertEqual(got2, ref)


class TestKittyUploadOnly(unittest.TestCase):
    def test_crop_and_scale_only_on_upload(self):
        from console_ui.imagefmt import Bitmap
        from console_ui.widgets_image import Image
        calls = []

        class Counting(Bitmap):
            def crop(self, *a):
                calls.append("crop")
                return Bitmap.crop(self, *a)

            def scaled(self, *a):
                calls.append("scaled")
                return Bitmap.scaled(self, *a)

        w, h = 1200, 300
        bmp = Counting(w, h, bytes(w * h * 4))
        img = Image(0, 0, 20, 6, source=bmp, fit="cover", protocol="kitty")
        img.max_upload = 256
        img.bitmap = bmp
        img.frames = [(bmp, 0)]
        scr = Screen(30, 8)
        img.draw(scr, PAL, None, False)
        self.assertEqual(calls, [])                      # nothing sent yet
        out = scr.render(PAL)
        self.assertIn("\x1b_G", out)                     # uploaded
        self.assertEqual(calls, ["crop"])                # the crop came out small enough
        for _ in range(3):
            img.draw(scr, PAL, None, False)
            self.assertNotIn("\x1b_Ga=t", scr.render(PAL))
        self.assertEqual(calls, ["crop"])


if __name__ == "__main__":
    unittest.main()

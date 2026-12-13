"""
U6.1 (conmux plan): ``GridSource`` and ``TerminalView``
(``console_ui/widgets_term.py``).

A list-backed fake source stands in for the emulator. Checked: the view
draws the source into its rectangle; a frame with k changed rows calls
``Screen.cells`` k times and leaves the same cells a full redraw leaves
(also after a scroll of ``top``); scrolling into history; mouse and
keyboard selection with ``copy_text``; the hardware cursor; events go to
the sink while focused; a ``cellcodec.Mirror`` through ``MirrorSource``;
a source whose emulator failed is drawn blank and the frame goes on.
"""
import os
import sys
import types
import unittest
from array import array

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import cellcodec  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import REVERSE, Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402
from console_ui.widgets_term import GridSource, MirrorSource, TerminalView  # noqa: E402

COLS, ROWS = 60, 20
VX, VY, VW, VH = 4, 3, 30, 8


def _row(text, w, fg="#c0c0c0", bg="#000000", at=0):
    ch = list(text[:w]) + [" "] * max(0, w - len(text))
    return ch, [fg] * w, [bg] * w, [at] * w


class FakeSource(GridSource):
    """Rows in lists; ``write`` stamps a generation, ``scroll`` moves lines
    into a history list that keeps everything (line n is ``hist[n]``)."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.grid = [_row("", cols) for _ in range(rows)]
        self.gens = [0] * rows
        self.hist = []
        self.gen = self.top = self.epoch = 0
        self.cur = (0, 0, True, None)

    @property
    def history(self):
        return len(self.hist)

    def write(self, y, text, **kw):
        self.gen += 1
        self.grid[y] = _row(text, self.cols, **kw)
        self.gens[y] = self.gen

    def scroll(self, n):
        self.gen += 1
        for _ in range(n):
            self.hist.append(self.grid.pop(0))
            self.gens.pop(0)
            self.grid.append(_row("", self.cols))
            self.gens.append(self.gen)
        self.top += n

    def row(self, y):
        return self.grid[y]

    def history_row(self, line):
        return self.hist[line] if 0 <= line < len(self.hist) else None

    def cursor(self):
        return self.cur

    def rows_since(self, gen):
        return [y for y, g in enumerate(self.gens) if g > gen]


def _app(src, sink=None, focus=True):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    view = app.add(TerminalView(VX, VY, VW, VH, source=src, sink=sink))
    other = app.add(TextInput(2, ROWS - 4, w=20))
    if focus:
        app._focus_widget(view)
    else:
        app._focus_widget(other)
    return app, view


def _compose(app, count=None):
    """One frame through App._compose; returns the number of Screen.cells
    calls made by the view (``count`` = the list the counter appends to)."""
    scr = app.screen
    calls = []
    real = Screen.cells

    def counting(*a, **kw):
        calls.append(a[1] if a else None)
        return real(scr, *a, **kw)

    scr.cells = counting
    try:
        app._compose(scr)
    finally:
        del scr.cells
    view_rows = [y for y in calls if VY <= y < VY + VH]
    return len(view_rows)


def _view_text(scr, y):
    i = (VY + y) * scr.cols + VX
    return "".join(scr.ch[i:i + VW])


def _cells(scr):
    return (list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at))


class DrawTests(unittest.TestCase):
    def test_the_source_fills_the_rectangle(self):
        src = FakeSource(40, 6)
        src.write(0, "hello")
        src.write(5, "last row", fg="#ff0000")
        app, _view = _app(src)
        _compose(app)
        scr = app.screen
        self.assertEqual(_view_text(scr, 0).rstrip(), "hello")
        self.assertEqual(_view_text(scr, 5).rstrip(), "last row")
        self.assertEqual(scr.fg[(VY + 5) * COLS + VX], "#ff0000")
        # wider source cut at the view's width, rows past the grid padded
        self.assertEqual(len(_view_text(scr, 0)), VW)
        self.assertEqual(_view_text(scr, 7), " " * VW)
        self.assertEqual(scr.bg[(VY + 7) * COLS + VX], "winBg")
        # outside the view: untouched desktop
        self.assertNotEqual(scr.ch[(VY) * COLS + VX - 1], "h")

    def test_a_frame_with_k_changed_rows_calls_cells_k_times(self):
        src = FakeSource(VW, VH)
        for y in range(VH):
            src.write(y, "row %d" % y)
        app, _view = _app(src)
        self.assertEqual(_compose(app), VH)             # first frame: every row
        self.assertEqual(_compose(app), 0)              # nothing changed
        for k in (1, 3):
            for y in range(k):
                src.write(2 + y, "changed %d %d" % (k, y))
            self.assertEqual(_compose(app), k)
            self.assertEqual(_view_text(app.screen, 2).rstrip(), "changed %d 0" % k)

    def test_cached_rows_equal_a_full_redraw(self):
        src = FakeSource(VW, VH)
        app, view = _app(src)
        for step in range(12):
            src.write(step % VH, "step %d" % step, fg="#%02x0000" % (step * 20))
            if step % 4 == 3:
                src.scroll(1 + step % 3)
            _compose(app)
            got = _cells(app.screen)
            view._st.key = None                         # force a full redraw
            self.assertEqual(_compose(app), VH)
            self.assertEqual(_cells(app.screen), got, step)

    def test_a_scroll_of_top_redraws_only_the_new_rows(self):
        src = FakeSource(VW, VH)
        for y in range(VH):
            src.write(y, "line %d" % y)
        app, _view = _app(src)
        _compose(app)
        src.scroll(2)
        src.write(VH - 2, "new a")
        src.write(VH - 1, "new b")
        self.assertEqual(_compose(app), 2)
        self.assertEqual(_view_text(app.screen, 0).rstrip(), "line 2")
        self.assertEqual(_view_text(app.screen, VH - 1).rstrip(), "new b")

    def test_an_epoch_change_redraws_every_row(self):
        src = FakeSource(VW, VH)
        app, _view = _app(src)
        _compose(app)
        src.epoch += 1
        self.assertEqual(_compose(app), VH)

    def test_without_frame_mode_every_row_is_written(self):
        src = FakeSource(VW, VH)
        src.write(1, "direct")
        view = TerminalView(1, 1, VW, VH, source=src)
        scr = Screen(VW + 2, VH + 2)
        view.draw(scr, {}, None, False)
        self.assertEqual("".join(scr.ch[2 * scr.cols + 1:2 * scr.cols + 1 + 6]), "direct")
        self.assertIsNone(view._st.rows)

    def test_a_clip_that_cuts_the_view_is_respected(self):
        src = FakeSource(VW, VH)
        src.write(0, "x" * VW)
        view = TerminalView(0, 0, VW, VH, source=src)
        scr = Screen(VW, VH)
        scr.begin_frame()
        with scr.clip(0, 0, 5, VH):
            view.draw(scr, {}, None, False)
        scr.end_frame()
        self.assertEqual("".join(scr.ch[:VW]), "x" * 5 + " " * (VW - 5))
        self.assertIsNone(view._st.rows)

    def test_drawing_does_not_count_as_a_widget_write(self):
        from console_ui import widgets
        src = FakeSource(VW, VH)
        app, _view = _app(src)
        _compose(app)
        src.write(0, "more")
        before = widgets.write_count()
        _compose(app)
        self.assertEqual(widgets.write_count(), before)


class HistoryTests(unittest.TestCase):
    def _src(self):
        src = FakeSource(VW, VH)
        for n in range(VH + 10):
            src.write(VH - 1, "line %d" % n)
            if n < VH + 9:
                src.scroll(1)
        return src              # absolute line L says "line L-(VH-1)" (from L = VH-1)

    def test_scroll_shows_history_and_stays_put_while_output_continues(self):
        src = self._src()
        top = src.top
        app, view = _app(src)
        view.enter_copy_mode()
        view.scroll_by(3)
        _compose(app)
        self.assertEqual(_view_text(app.screen, 0).rstrip(),
                         "line %d" % (top - 3 - (VH - 1)))
        first = _view_text(app.screen, 0)
        src.scroll(2)                       # output arrives while scrolled back
        _compose(app)
        self.assertEqual(view.scroll, 5)
        self.assertEqual(_view_text(app.screen, 0), first)
        view.exit_copy_mode()
        _compose(app)
        self.assertEqual(view.scroll, 0)

    def test_wheel_scrolls_into_history_and_back(self):
        src = self._src()
        app, view = _app(src)
        h = Harness(app, size=(COLS, ROWS))
        h.run([[("MOUSE_WHEEL_UP", VX + 1, VY + 1, None)]])
        self.assertEqual(view.scroll, view.wheel_lines)
        self.assertTrue(view.copy_mode)
        h.run([[("MOUSE_WHEEL_DOWN", VX + 1, VY + 1, None)]])
        self.assertEqual(view.scroll, 0)
        self.assertFalse(view.copy_mode)

    def test_a_history_line_not_at_hand_is_blank(self):
        src = self._src()
        src.history_row = lambda line: None
        app, view = _app(src)
        view.enter_copy_mode()
        view.scroll_by(2)
        _compose(app)
        self.assertEqual(_view_text(app.screen, 0), " " * VW)


class SelectionTests(unittest.TestCase):
    def _app(self, sink=None):
        src = FakeSource(VW, VH)
        src.write(0, "alpha beta gamma")
        src.write(1, "second line   ")
        src.write(2, "third")
        app, view = _app(src, sink=sink)
        return app, view, src

    def test_mouse_drag_selects_and_copy_key_copies(self):
        app, view, _src = self._app()
        copied = []
        app.copy = copied.append
        h = Harness(app, size=(COLS, ROWS))
        frames = h.run([[("MOUSE_DOWN", VX + 6, VY, 0)],
                        [("MOUSE_DRAG", VX + 5, VY + 1, 0)],
                        [("MOUSE_UP", VX + 5, VY + 1, 0)],
                        ["CTRL_INSERT"]])
        self.assertEqual(view.copy_text(), "beta gamma\nsecond")
        self.assertEqual(copied, ["beta gamma\nsecond"])
        f = frames[-1]
        self.assertTrue(f.at[VY * COLS + VX + 6] & REVERSE)
        self.assertFalse(f.at[VY * COLS + VX + 5] & REVERSE)
        self.assertTrue(f.at[(VY + 1) * COLS + VX] & REVERSE)
        self.assertFalse(f.at[(VY + 1) * COLS + VX + 6] & REVERSE)

    def test_a_plain_click_selects_nothing(self):
        app, view, _src = self._app()
        Harness(app, size=(COLS, ROWS)).run([[("MOUSE_DOWN", VX + 2, VY, 0),
                                              ("MOUSE_UP", VX + 2, VY, 0)]])
        self.assertIsNone(view.selection)
        self.assertEqual(view.copy_text(), "")

    def test_double_click_selects_a_word_and_types_nothing(self):
        sent = []
        app, view, _src = self._app(sink=lambda ev: sent.append(ev) and False)
        Harness(app, size=(COLS, ROWS)).run([[
            ("MOUSE_DOWN", VX + 7, VY, 0), ("MOUSE_UP", VX + 7, VY, 0),
            ("MOUSE_DOWN", VX + 7, VY, 0), ("MOUSE_UP", VX + 7, VY, 0)]])
        self.assertEqual(view.copy_text(), "beta")
        self.assertNotIn("ENTER", sent)

    def test_keyboard_selection_in_copy_mode(self):
        app, view, src = self._app()
        src.cur = (0, 1, True, None)        # cursor at the start of row 1
        copied = []
        app.copy = copied.append
        Harness(app, size=(COLS, ROWS)).run([
            ["SHIFT_PGUP"],                 # copy mode (history is empty: stays)
            ["UP", " ", "RIGHT", "RIGHT", "SHIFT_RIGHT", "ENTER"]])
        self.assertEqual(copied, ["alph"])
        self.assertFalse(view.copy_mode)
        self.assertIsNone(view.selection)

    def test_escape_leaves_copy_mode(self):
        app, view, _src = self._app()
        view.enter_copy_mode()
        Harness(app, size=(COLS, ROWS)).run([["ESCAPE"]])
        self.assertFalse(view.copy_mode)

    def test_a_forwarded_key_drops_the_selection(self):
        app, view, _src = self._app(sink=lambda ev: True)
        view.select((0, 0), (0, 4))
        Harness(app, size=(COLS, ROWS)).run([["x"]])
        self.assertIsNone(view.selection)


class CursorTests(unittest.TestCase):
    def test_parked_on_the_source_cursor_when_focused(self):
        src = FakeSource(VW, VH)
        src.cur = (5, 2, True, 6)
        app, _view = _app(src)
        _compose(app)
        self.assertEqual(app.screen.cursor, (VX + 5, VY + 2))
        if hasattr(Screen, "cursor_shape"):
            self.assertEqual(app.screen.cursor_shape, 6)

    def test_not_parked_when_unfocused_hidden_or_scrolled(self):
        src = FakeSource(VW, VH)
        src.cur = (5, 2, True, None)
        app, view = _app(src, focus=False)
        _compose(app)
        self.assertNotEqual(app.screen.cursor, (VX + 5, VY + 2))
        app._focus_widget(view)
        src.cur = (5, 2, False, None)
        _compose(app)
        self.assertIsNone(app.screen.cursor)
        src.cur = (VW + 3, 2, True, None)               # outside the view
        _compose(app)
        self.assertIsNone(app.screen.cursor)

    def test_copy_mode_parks_it_on_the_copy_cursor(self):
        src = FakeSource(VW, VH)
        src.cur = (3, 4, True, None)
        app, view = _app(src)
        view.enter_copy_mode()
        view.on_key("LEFT", app)
        _compose(app)
        self.assertEqual(app.screen.cursor, (VX + 2, VY + 4))


class SinkTests(unittest.TestCase):
    def test_keys_paste_and_mouse_go_to_the_sink(self):
        sent = []

        def sink(ev):
            sent.append(ev)
            return True
        src = FakeSource(VW, VH)
        app, view = _app(src, sink=sink)
        Harness(app, size=(COLS, ROWS)).run([
            ["l", "s", "ENTER", "DOWN"],
            [("PASTE", "echo hi")],
            [("MOUSE_DOWN", VX + 2, VY + 1, 0)],
            [("MOUSE_DRAG", VX + 4, VY + 1, 0)],
            [("MOUSE_UP", VX + 4, VY + 1, 0)],
            [("MOUSE_WHEEL_UP", VX + 1, VY + 2, None)]])
        self.assertEqual(sent, ["l", "s", "ENTER", "DOWN", ("PASTE", "echo hi"),
                                ("MOUSE_DOWN", 2, 1, 0), ("MOUSE_DRAG", 4, 1, 0),
                                ("MOUSE_UP", 4, 1, 0), ("MOUSE_WHEEL_UP", 1, 2, None)])
        self.assertIsNone(view.selection)
        self.assertIs(app.focused(), view)

    def test_a_key_the_sink_refuses_goes_on_to_the_app(self):
        src = FakeSource(VW, VH)
        app, view = _app(src, sink=lambda ev: False)
        Harness(app, size=(COLS, ROWS)).run([["DOWN"]])
        self.assertIsNot(app.focused(), view)           # focus moved

    def test_unfocused_view_sends_nothing(self):
        sent = []
        src = FakeSource(VW, VH)
        app, _view = _app(src, sink=lambda ev: sent.append(ev) or True, focus=False)
        Harness(app, size=(COLS, ROWS)).run([["a"]])
        self.assertEqual(sent, [])

    def test_capture_gives_the_view_tab_and_ctrl_c(self):
        sent = []
        src = FakeSource(VW, VH)
        app, view = _app(src, sink=lambda ev: sent.append(ev) or True)
        app.key_capture = view.capture
        Harness(app, size=(COLS, ROWS)).run([["TAB", "CTRL_C"]])
        self.assertEqual(sent, ["TAB", "CTRL_C"])
        self.assertIs(app.focused(), view)

    def test_view_keys_never_reach_the_sink(self):
        sent = []
        src = FakeSource(VW, VH)
        app, view = _app(src, sink=lambda ev: sent.append(ev) or True)
        view.on_key("SHIFT_PGUP", app)
        self.assertEqual(sent, [])
        self.assertTrue(view.copy_mode)


class MirrorSourceTests(unittest.TestCase):
    def test_a_mirror_drawn_through_screen_table_and_expand_row(self):
        cols, height = VW, VH
        styles = [cellcodec.DEFAULT_STYLE,
                  (cellcodec.color_index(1), 0, cellcodec.BOLD, 0, 0),
                  (cellcodec.color_rgb(1, 2, 3), cellcodec.color_index(4), 0, 0, 0)]
        rows = []
        for y in range(height):
            glyphs = list(("mirror %d" % y).ljust(cols))
            ids = array("I", [1 if x < 6 else (2 if y == 1 else 0) for x in range(cols)])
            rows.append((y, [glyphs, ids, 1]))
        m = cellcodec.Mirror()
        m.apply(cellcodec.encode_frame(rows, epoch=1, gen=1, full=True,
                                       size=(cols, height), cursor=(3, 2, True, 2),
                                       styles=styles[1:]))
        src = MirrorSource(m)
        app, view = _app(src)
        self.assertEqual(_compose(app), height)
        scr = app.screen
        table = cellcodec.screen_table(m.styles, None, "text", "winBg")
        for y in range(height):
            ch, fg, bg, at = cellcodec.expand_row(m.rows[y][0], m.rows[y][1], table)
            i = (VY + y) * COLS + VX
            self.assertEqual(scr.ch[i:i + cols], ch)
            self.assertEqual(scr.fg[i:i + cols], fg)
            self.assertEqual(scr.bg[i:i + cols], bg)
            self.assertEqual(scr.at[i:i + cols], at)
        self.assertEqual(scr.fg[(VY + 1) * COLS + VX], "#cd0000")
        self.assertEqual(scr.at[(VY + 1) * COLS + VX], cellcodec.BOLD)
        self.assertEqual(scr.cursor, (VX + 3, VY + 2))
        # a diff with one row: one Screen.cells call
        glyphs = list("diff".ljust(cols))
        m.apply(cellcodec.encode_frame([(4, [glyphs, array("I", [0] * cols), 2])],
                                       epoch=1, gen=2, size=(cols, height)))
        self.assertEqual(_compose(app), 1)
        self.assertEqual(_view_text(scr, 4).rstrip(), "diff")
        # a scroll of two lines: the two new rows only
        m.apply(cellcodec.encode_frame([], epoch=1, gen=3, top=2, size=(cols, height)))
        self.assertEqual(_compose(app), 2)
        self.assertEqual(_view_text(scr, 2).rstrip(), "diff")
        # a new epoch: everything
        m.apply(cellcodec.encode_frame(rows, epoch=2, gen=4, top=2, full=True,
                                       size=(cols, height), styles=styles[1:]))
        self.assertEqual(_compose(app), height)


class BreakingSource(FakeSource):
    """A source whose ``row`` raises RuntimeError once ``breaks`` is set,
    as a failed native emulator does; ``mark`` says whether ``failed`` is
    True afterwards (a panic) or stays False (some other error)."""

    failed = False
    breaks = False
    mark = True
    reads = 0

    def row(self, y):
        self.reads += 1
        if self.breaks:
            if self.mark:
                self.failed = True
            raise RuntimeError("the native terminal emulator failed in row: test")
        return FakeSource.row(self, y)


class Quiet(unittest.TestCase):
    """Rust prints every panic on file descriptor 2: for the length of a
    test that goes nowhere."""

    def setUp(self):
        sys.stderr.flush()
        kept = os.dup(2)
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)

        def back():
            os.dup2(kept, 2)
            os.close(kept)
        self.addCleanup(back)


class FailedSourceTests(Quiet):
    """A source whose emulator failed (a panic in the native core, see
    ``vt_core``) is drawn as blank rows: the frame goes on, nothing is read
    from the source again."""

    def test_a_source_that_fails_while_drawn_leaves_blank_rows(self):
        src = BreakingSource(VW, VH)
        src.write(0, "hello")
        app, _view = _app(src)
        _compose(app)
        self.assertEqual(_view_text(app.screen, 0).rstrip(), "hello")
        src.write(0, "changed")
        src.breaks = True
        _compose(app)                       # no RuntimeError
        self.assertTrue(src.failed)
        self.assertEqual([_view_text(app.screen, y) for y in range(VH)], [" " * VW] * VH)
        self.assertEqual(app.screen.bg[VY * COLS + VX], "winBg")
        reads = src.reads
        _compose(app)
        self.assertEqual(src.reads, reads)  # a failed source is not read
        self.assertEqual(_view_text(app.screen, 0), " " * VW)

    def test_another_runtime_error_is_not_swallowed(self):
        src = BreakingSource(VW, VH)
        src.breaks, src.mark = True, False
        view = TerminalView(0, 0, VW, VH, source=src)
        with self.assertRaises(RuntimeError):
            view.draw(Screen(VW, VH), {}, None, False)
        self.assertFalse(src.failed)

    def _native(self):
        from console_ui import vt
        if vt.Vt is vt.PyVt:
            self.skipTest("the accelerator is not active")
        from console_ui import _accel
        return vt, _accel.core

    def test_a_native_pane_failed_by_a_panic_draws_blank(self):
        vt, core = self._native()
        from console_ui.widgets_localterm import VtSource
        v = vt.Vt(VW, VH)
        v.feed("hello")
        src = VtSource(v)
        app, _view = _app(src)
        _compose(app)
        self.assertEqual(_view_text(app.screen, 0).rstrip(), "hello")
        with self.assertRaises(core.PanicException):
            core.VtCore._panic(v, "index")
        self.assertIs(v.failed, True)
        self.assertIs(src.failed, True)
        app.invalidate()
        _compose(app)                       # no RuntimeError
        self.assertEqual(_view_text(app.screen, 0), " " * VW)

    def test_a_native_pane_that_panics_while_drawn(self):
        # the panic comes from the draw itself: ``blit`` and ``row`` of
        # the core panic, under the borrow of a real call
        vt, core = self._native()
        from console_ui import vt_core
        from console_ui.widgets_localterm import VtSource

        def trip(self, *args, **kw):
            return core.VtCore._panic(self, "detached")
        Trip = type("Trip", (core.VtCore,), {"blit": trip, "row": trip})
        V = vt_core.build(vt, types.SimpleNamespace(VtCore=Trip,
                                                    PanicException=core.PanicException))
        v = V(VW, VH)
        v.feed("hello")
        app, _view = _app(VtSource(v))
        _compose(app)                       # no RuntimeError
        self.assertIs(v.failed, True)
        self.assertEqual(_view_text(app.screen, 0), " " * VW)


if __name__ == "__main__":
    unittest.main()

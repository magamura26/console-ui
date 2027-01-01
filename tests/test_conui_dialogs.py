"""
Headless tests for the E4 app-level dialogs and overlays.

Everything here drives a REAL ``App`` — these are modal loops, so they need
``_modal_loop`` / ``overlay`` / ``_pump``, which ``FakeApp`` does not have.
The loop is made finite exactly the way ``test_conui_widgets._run_popup_list``
and ``test_conui_tooltip`` do it: ``keyboard.pump_input`` is swapped for a
canned-key feeder (one event per batch, "ESCAPE" once the script runs out, so
a mis-written test fails instead of hanging) and ``App.repaint`` for a
recorder. Nothing touches stdout, termios, RawMode or a real console; the few
tests that want real pixels call ``App.repaint`` with stdout redirected.

Covered: App.modal's contract, toast (stack / expiry / non-blocking / flash
untouched), input_box, confirm, choose, file_dialog (open/save/dir + filters,
against a real tempfile directory), command_palette, help_popup, and the
chrome="hotkeys" bar.
"""
import contextlib
import io
import os
import shutil as _shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard
from console_ui import termsize
from console_ui import app as app_mod
from console_ui import dialogs
from console_ui import filepicker
from console_ui import pathfield
from console_ui.app import App
from console_ui.dialogs import HotkeyBar
from console_ui.screen import Screen
from console_ui.themes import ROLE_KEYS

COLS, ROWS = 100, 34


# --------------------------------------------------------------------------- #
# Harness                                                                      #
# --------------------------------------------------------------------------- #
class _Clock:
    """Controllable time.monotonic stand-in (same shape as the tooltip tests)."""

    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt
        return self.t


def _app(**kw):
    return App(cols=COLS, rows=ROWS, **kw)      # never .run()


def _drive(app, keys, fn):
    """Run a modal ``fn()`` headlessly.

    Returns ``(result, frames)`` where ``frames`` is the value of
    ``app.overlay`` captured at every repaint the loop performed. Each is
    painted once onto a scratch screen: a file list acts on what was drawn."""
    frames = []

    def repaint():
        frames.append(app.overlay)
        if app.overlay is not None:
            _paint_overlay(app, app.overlay)

    pending = list(keys)
    orig_repaint, orig_pump = app.repaint, keyboard.pump_input
    app.repaint = repaint
    keyboard.pump_input = lambda *a, **k: [pending.pop(0) if pending else "ESCAPE"]
    try:
        res = fn()
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    return res, frames


def _paint_overlay(app, draw):
    """Draw one captured overlay callable onto a scratch Screen."""
    scr = Screen(app.cols, app.rows)
    scr.clear()
    draw(scr)
    return scr


def _paint(app):
    """Run the real repaint with stdout swallowed; returns app.screen."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        App.repaint(app)
    return app.screen


def _row(scr, y, x0=0, x1=None):
    x1 = scr.cols if x1 is None else x1
    return "".join(scr.ch[scr._i(x, y)] for x in range(x0, x1))


def _screen_text(scr):
    return "\n".join(_row(scr, y) for y in range(scr.rows))


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


# --------------------------------------------------------------------------- #
# 1. App.modal — the public _modal_loop alias                                  #
# --------------------------------------------------------------------------- #
class TestModal(unittest.TestCase):
    def test_continue_keeps_looping_and_any_other_value_finishes(self):
        app = _app()
        seen = []

        def handle(ev):
            seen.append(ev)
            return App._CONTINUE if ev != "c" else "done"

        res, _ = _drive(app, ["a", "b", "c"], lambda: app.modal(handle, lambda s: None))
        self.assertEqual(res, "done")
        self.assertEqual(seen, ["a", "b", "c"])

    def test_none_is_a_finishing_value_not_a_continue(self):
        app = _app()
        res, _ = _drive(app, ["a"], lambda: app.modal(lambda ev: None, lambda s: None))
        self.assertIsNone(res)

    def test_overlay_is_set_during_the_loop_and_restored_after(self):
        app = _app()
        sentinel = lambda scr: None                       # a pre-existing overlay
        app.overlay = sentinel

        def draw(scr):
            pass

        _, frames = _drive(app, ["x"], lambda: app.modal(lambda ev: None, draw))
        self.assertTrue(frames)
        self.assertIs(frames[0], draw)                    # drawn while modal
        self.assertIs(app.overlay, sentinel)              # previous one restored

    def test_draw_none_never_claims_the_overlay(self):
        app = _app()
        _, frames = _drive(app, ["x"], lambda: app.modal(lambda ev: None, None))
        self.assertEqual(frames, [None])
        self.assertIsNone(app.overlay)

    def test_overlay_is_restored_even_when_handle_raises(self):
        app = _app()

        def boom(ev):
            raise RuntimeError("nope")

        with self.assertRaises(RuntimeError):
            _drive(app, ["x"], lambda: app.modal(boom, lambda s: None))
        self.assertIsNone(app.overlay)


# --------------------------------------------------------------------------- #
# 2. toast — non-modal, stacked, expiring                                      #
# --------------------------------------------------------------------------- #
class TestToast(unittest.TestCase):
    def test_toast_does_not_block(self):
        """No pump, no loop: it must return without reading a single event."""
        app = _app()
        orig = keyboard.pump_input

        def explode(*a, **k):
            raise AssertionError("toast must not pump input")

        keyboard.pump_input = explode
        try:
            app.toast("hello")
        finally:
            keyboard.pump_input = orig
        self.assertEqual(len(app._toasts), 1)

    def test_toast_records_text_role_and_deadline(self):
        clock = _Clock(100.0)
        with mock.patch.object(app_mod.time, "monotonic", clock):
            app = _app()
            app.toast("saved", role="success", secs=3)
        text, role, exp = app._toasts[0]
        self.assertEqual((text, role), ("saved", "success"))
        self.assertAlmostEqual(exp, 103.0)

    def test_toast_invalidates_the_frame(self):
        app = _app()
        app._needs_paint = False
        app.toast("hi")
        self.assertTrue(app._needs_paint)

    def test_roles_are_real_theme_roles(self):
        for role in ("info", "warning", "danger", "success"):
            self.assertIn(role, ROLE_KEYS)
        for role in dialogs.ICONS:
            self.assertIn(role, ROLE_KEYS)

    def test_toast_appears_in_the_top_right(self):
        app = _app()
        app.toast("Job started")
        scr = _paint(app)
        # 3-row box, one column in from the right edge, below the menubar row.
        self.assertIn("Job started", _row(scr, 2))
        self.assertEqual(scr.ch[scr._i(scr.cols - 2, 1)], "┐")
        self.assertEqual(scr.ch[scr._i(scr.cols - 2, 3)], "┘")
        self.assertNotIn("Job started", _row(scr, 6))

    def test_toasts_stack_downwards(self):
        app = _app()
        app.toast("first")
        app.toast("second")
        scr = _paint(app)
        self.assertIn("first", _row(scr, 2))
        self.assertIn("second", _row(scr, 5))

    def test_stack_is_capped_at_toast_max(self):
        app = _app()
        for i in range(App.TOAST_MAX + 3):
            app.toast("t%d" % i)
        self.assertEqual(len(app._toasts), App.TOAST_MAX)
        self.assertEqual(app._toasts[0][0], "t3")

    def test_expiry_on_the_idle_tick(self):
        clock = _Clock(50.0)
        with mock.patch.object(app_mod.time, "monotonic", clock):
            app = _app()
            app.toast("bye", secs=3)
            app._needs_paint = False
            clock.advance(2.0)
            app._tick_toasts()
            self.assertEqual(len(app._toasts), 1)
            self.assertFalse(app._needs_paint)
            clock.advance(1.5)
            app._tick_toasts()
            self.assertEqual(app._toasts, [])
            self.assertTrue(app._needs_paint)

    def test_expired_toast_is_no_longer_drawn(self):
        clock = _Clock(50.0)
        with mock.patch.object(app_mod.time, "monotonic", clock):
            app = _app()
            app.toast("gone soon", secs=1)
            self.assertIn("gone soon", _screen_text(_paint(app)))
            clock.advance(2.0)
            app._tick_toasts()
            self.assertNotIn("gone soon", _screen_text(_paint(app)))

    def test_pump_expires_toasts_beside_tooltips(self):
        """_tick_toasts is wired into the same idle-tick path as _tick_tooltip."""
        clock = _Clock(10.0)
        app = _app()
        orig = keyboard.pump_input
        keyboard.pump_input = lambda *a, **k: []
        try:
            with mock.patch.object(app_mod.time, "monotonic", clock), \
                    mock.patch.object(termsize, "get_terminal_size",
                                      lambda d=None: os.terminal_size((COLS, ROWS))):
                app.toast("x", secs=1)
                clock.advance(2.0)
                app._pump()
        finally:
            keyboard.pump_input = orig
        self.assertEqual(app._toasts, [])

    # ---- flash is a completely separate mechanism -------------------------
    def test_flash_is_unaffected_by_toast(self):
        app = _app()
        app.flash("status message")
        app.toast("a toast", role="warning")
        self.assertEqual(app._flash, "status message")
        scr = _paint(app)
        self.assertIn("status message", _row(scr, scr.rows - 1))   # status bar
        self.assertIn("a toast", _row(scr, 2))                     # toast box

    def test_toast_does_not_touch_the_status_bar_when_no_flash_is_set(self):
        app = _app()
        app.toast("only a toast")
        self.assertEqual(app._flash, "")
        scr = _paint(app)
        self.assertNotIn("only a toast", _row(scr, scr.rows - 1))

    def test_flash_does_not_create_toasts(self):
        app = _app()
        app.flash("hello")
        self.assertEqual(app._toasts, [])


# --------------------------------------------------------------------------- #
# 3. input_box                                                                 #
# --------------------------------------------------------------------------- #
class TestInputBox(unittest.TestCase):
    def _run(self, keys, **kw):
        app = _app()
        res, frames = _drive(app, keys,
                             lambda: app.input_box("Rename", "New name:", **kw))
        return app, res, frames

    def test_typing_then_enter_commits(self):
        _, res, _ = self._run(["a", "b", "c", "ENTER"])
        self.assertEqual(res, "abc")

    def test_escape_cancels(self):
        _, res, _ = self._run(["a", "ESCAPE"])
        self.assertIsNone(res)

    def test_initial_value_is_editable_and_caret_starts_at_the_end(self):
        _, res, _ = self._run(["!", "ENTER"], value="host")
        self.assertEqual(res, "host!")

    def test_empty_commit_returns_empty_string_not_none(self):
        _, res, _ = self._run(["ENTER"])
        self.assertEqual(res, "")
        self.assertIsNotNone(res)

    def test_editing_keys_reach_the_textinput(self):
        _, res, _ = self._run(["HOME", "X", "ENTER"], value="ab")
        self.assertEqual(res, "Xab")
        _, res, _ = self._run(["BACKSPACE", "ENTER"], value="ab")
        self.assertEqual(res, "a")

    def test_masked_hides_the_value_on_screen(self):
        app, res, frames = self._run(["s", "e", "c", "ENTER"], masked=True)
        self.assertEqual(res, "sec")
        scr = _paint_overlay(app, frames[-1])
        body = _screen_text(scr)
        self.assertIn("•••", body)
        self.assertNotIn("sec", body)

    def test_title_and_prompt_are_drawn(self):
        app, _res, frames = self._run(["ENTER"])
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("Rename", body)
        self.assertIn("New name:", body)

    def test_click_in_the_field_moves_the_caret(self):
        app = _app()
        # Geometry: centred 34-wide, 6-high box; field starts at x+2 on y+2.
        x, y = (COLS - 34) // 2, (ROWS - 6) // 2
        res, _ = _drive(app, [("MOUSE_DOWN", x + 3, y + 2, 0), "Z", "ENTER"],
                        lambda: app.input_box("T", "P", value="abc"))
        self.assertEqual(res, "Zabc")


# --------------------------------------------------------------------------- #
# 4. confirm                                                                   #
# --------------------------------------------------------------------------- #
class TestConfirm(unittest.TestCase):
    def _run(self, keys, **kw):
        app = _app()
        res, frames = _drive(app, keys,
                             lambda: app.confirm("Delete", "Remove 3 files?", **kw))
        return app, res, frames

    def test_default_highlight_is_no_so_a_stray_enter_does_not_confirm(self):
        _, res, _ = self._run(["ENTER"])
        self.assertIs(res, False)

    def test_left_then_enter_confirms(self):
        _, res, _ = self._run(["LEFT", "ENTER"])
        self.assertIs(res, True)

    def test_tab_toggles_the_highlight(self):
        _, res, _ = self._run(["TAB", "ENTER"])
        self.assertIs(res, True)
        _, res, _ = self._run(["TAB", "TAB", "ENTER"])
        self.assertIs(res, False)

    def test_escape_is_no(self):
        _, res, _ = self._run(["ESCAPE"])
        self.assertIs(res, False)

    def test_y_and_n_hotkeys(self):
        self.assertIs(self._run(["y"])[1], True)
        self.assertIs(self._run(["Y"])[1], True)
        self.assertIs(self._run(["n"])[1], False)
        self.assertIs(self._run(["N"])[1], False)

    def test_custom_labels_get_first_letter_hotkeys(self):
        _, res, _ = self._run(["d"], yes="Delete", no="Keep")
        self.assertIs(res, True)
        _, res, _ = self._run(["k"], yes="Delete", no="Keep")
        self.assertIs(res, False)

    def test_title_text_and_buttons_are_drawn(self):
        app, _res, frames = self._run(["ENTER"])
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("Delete", body)
        self.assertIn("Remove 3 files?", body)
        self.assertIn("Yes", body)
        self.assertIn("No", body)

    def test_click_on_a_button_activates_it(self):
        app = _app()

        def run():
            return app.confirm("T", "line")

        # Draw once to learn where the buttons landed, then click the first.
        _, frames = _drive(app, ["ESCAPE"], run)
        scr = _paint_overlay(app, frames[0])
        row = None
        for y in range(scr.rows):
            if "Yes" in _row(scr, y):
                row = y
                break
        self.assertIsNotNone(row)
        col = _row(scr, row).index("Yes")
        res, _ = _drive(app, [("MOUSE_DOWN", col, row, 0)], run)
        self.assertIs(res, True)


# --------------------------------------------------------------------------- #
# 5. choose                                                                    #
# --------------------------------------------------------------------------- #
ITEMS = ["alpha", "bravo", "charlie", "delta"]


class TestChoose(unittest.TestCase):
    def _run(self, keys, items=ITEMS):
        app = _app()
        res, frames = _drive(app, keys, lambda: app.choose("Pick one", items))
        return app, res, frames

    def test_enter_selects_the_highlighted_index(self):
        self.assertEqual(self._run(["ENTER"])[1], 0)

    def test_arrows_navigate(self):
        self.assertEqual(self._run(["DOWN", "DOWN", "ENTER"])[1], 2)
        self.assertEqual(self._run(["DOWN", "UP", "ENTER"])[1], 0)
        self.assertEqual(self._run(["END", "ENTER"])[1], 3)
        self.assertEqual(self._run(["END", "HOME", "ENTER"])[1], 0)

    def test_navigation_is_clamped_at_both_ends(self):
        self.assertEqual(self._run(["UP", "UP", "ENTER"])[1], 0)
        self.assertEqual(self._run(["DOWN"] * 9 + ["ENTER"])[1], 3)

    def test_escape_cancels(self):
        self.assertIsNone(self._run(["ESCAPE"])[1])

    def test_empty_list_returns_none_without_opening(self):
        app = _app()
        orig = keyboard.pump_input
        keyboard.pump_input = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("must not open a modal for an empty list"))
        try:
            self.assertIsNone(app.choose("Nothing", []))
        finally:
            keyboard.pump_input = orig

    def test_title_and_items_are_drawn(self):
        app, _res, frames = self._run(["ENTER"])
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("Pick one", body)
        for it in ITEMS:
            self.assertIn(it, body)

    def test_wheel_moves_the_selection(self):
        self.assertEqual(
            self._run([("MOUSE_WHEEL_DOWN", 50, 17, None), "ENTER"])[1], 1)

    def test_click_on_a_row_returns_that_index(self):
        app = _app()
        _, frames = _drive(app, ["ESCAPE"], lambda: app.choose("Pick one", ITEMS))
        scr = _paint_overlay(app, frames[0])
        row = next(y for y in range(scr.rows) if "charlie" in _row(scr, y))
        col = _row(scr, row).index("charlie")
        res, _ = _drive(app, [("MOUSE_DOWN", col, row, 0)],
                        lambda: app.choose("Pick one", ITEMS))
        self.assertEqual(res, 2)

    def test_long_list_scrolls_rather_than_growing(self):
        many = ["item %02d" % i for i in range(40)]
        app, res, frames = self._run(["END", "ENTER"], items=many)
        self.assertEqual(res, 39)
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertIn("item 39", body)
        self.assertNotIn("item 00", body)


# --------------------------------------------------------------------------- #
# 6. file_dialog                                                               #
# --------------------------------------------------------------------------- #
class TestFileDialog(unittest.TestCase):
    """Against a real scratch directory:

        <tmp>/
            sub/
                inner.txt
            alpha.txt
            beta.py
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conui_fd_")
        os.mkdir(os.path.join(self.tmp, "sub"))
        for rel in ("alpha.txt", "beta.py"):
            with open(os.path.join(self.tmp, rel), "w", encoding="utf-8") as f:
                f.write("x")
        with open(os.path.join(self.tmp, "sub", "inner.txt"), "w",
                  encoding="utf-8") as f:
            f.write("y")
        # not the user's pins, and time for a folder on a loaded machine
        for patcher in (mock.patch.dict(os.environ, {"CONUI_CONFIG": os.path.join(
                            self.tmp, "sub", ".conf", "config.json")}),
                        mock.patch.object(filepicker, "GRACE", 5),
                        mock.patch.object(pathfield, "GRACE", 5)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, keys, **kw):
        app = _app()
        kw.setdefault("start", self.tmp)
        res, frames = _drive(app, keys, lambda: app.file_dialog("Open file", **kw))
        return app, res, frames

    # ---- listing ----------------------------------------------------------
    def test_scan_dir_orders_parent_then_dirs_then_files(self):
        rows = dialogs.scan_dir(self.tmp)
        self.assertEqual([r[0] for r in rows], ["..", "sub/", "alpha.txt", "beta.py"])

    def test_scan_dir_hides_files_in_dirs_only_mode(self):
        rows = dialogs.scan_dir(self.tmp, dirs_only=True)
        self.assertEqual([r[0] for r in rows], ["..", "sub/"])

    def test_scan_dir_survives_an_unreadable_path(self):
        self.assertEqual(dialogs.scan_dir(os.path.join(self.tmp, "nope")), [])

    def test_listing_is_drawn(self):
        app, _res, frames = self._run(["ESCAPE"])
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("sub/", body)
        self.assertIn("alpha.txt", body)
        self.assertIn("Open file", body)

    # ---- open -------------------------------------------------------------
    def test_open_returns_the_selected_file(self):
        # rows: 0 ".."  1 "sub/"  2 "alpha.txt"  3 "beta.py"
        _, res, _ = self._run(["DOWN", "DOWN", "ENTER"])
        self.assertTrue(_same(res, os.path.join(self.tmp, "alpha.txt")))

    def test_enter_on_a_directory_navigates_into_it(self):
        _, res, _ = self._run(["DOWN", "ENTER", "DOWN", "ENTER"])
        self.assertTrue(_same(res, os.path.join(self.tmp, "sub", "inner.txt")))

    def test_right_arrow_also_enters_a_directory(self):
        _, res, _ = self._run(["DOWN", "RIGHT", "DOWN", "ENTER"])
        self.assertTrue(_same(res, os.path.join(self.tmp, "sub", "inner.txt")))

    def test_parent_entry_goes_up(self):
        app = _app()
        start = os.path.join(self.tmp, "sub")
        res, frames = _drive(app, ["ENTER", "ESCAPE"],
                             lambda: app.file_dialog("Open", start=start))
        self.assertIsNone(res)
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertIn("alpha.txt", body)          # we are in <tmp> now

    def test_open_refuses_a_path_that_does_not_exist(self):
        # Tab to the path field, append junk, ENTER -> stays open, then ESC.
        _, res, _ = self._run(["DOWN", "DOWN", "TAB", "Q", "ENTER", "ESCAPE"])
        self.assertIsNone(res)

    def test_escape_cancels(self):
        self.assertIsNone(self._run(["ESCAPE"])[1])

    # ---- save -------------------------------------------------------------
    def test_save_accepts_a_name_that_does_not_exist_yet(self):
        _, res, _ = self._run(["DOWN", "DOWN", "TAB", "2", "ENTER"], mode="save")
        self.assertTrue(_same(res, os.path.join(self.tmp, "alpha.txt2")))
        self.assertFalse(os.path.exists(res))     # the dialog creates nothing

    def test_save_still_returns_an_existing_file_picked_from_the_list(self):
        _, res, _ = self._run(["DOWN", "DOWN", "DOWN", "ENTER"], mode="save")
        self.assertTrue(_same(res, os.path.join(self.tmp, "beta.py")))

    # ---- dir --------------------------------------------------------------
    def test_dir_mode_lists_no_files(self):
        app, _res, frames = self._run(["ESCAPE"], mode="dir")
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("sub/", body)
        self.assertNotIn("alpha.txt", body)

    def test_dir_mode_returns_the_selected_directory(self):
        _, res, _ = self._run(["DOWN", "ENTER"], mode="dir")
        self.assertTrue(_same(res, os.path.join(self.tmp, "sub")))

    def test_dir_mode_commits_the_current_directory_from_the_path_field(self):
        app = _app()
        res, _ = _drive(app, ["TAB", "ENTER"],
                        lambda: app.file_dialog("Pick dir", start=self.tmp,
                                                mode="dir"))
        self.assertTrue(_same(res, self.tmp))

    # ---- filters ----------------------------------------------------------
    FILTERS = [("Python files", "*.py"), ("All files", "*.*")]

    def test_filter_hides_non_matching_files(self):
        app, _res, frames = self._run(["ESCAPE"], filters=self.FILTERS)
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("beta.py", body)
        self.assertNotIn("alpha.txt", body)
        self.assertIn("Python files", body)

    def test_switching_the_filter_rescans(self):
        # Tab twice (list -> path -> filter), RIGHT cycles to "All files".
        app, _res, frames = self._run(["TAB", "TAB", "RIGHT", "ESCAPE"],
                                      filters=self.FILTERS)
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertIn("alpha.txt", body)
        self.assertIn("All files", body)

    def test_filter_dropdown_restores_the_dialog_overlay(self):
        """ENTER on the filter opens a nested popup_list; when it closes the
        dialog must still own the overlay."""
        app, res, frames = self._run(
            ["TAB", "TAB", "ENTER", "DOWN", "ENTER", "ESCAPE"],
            filters=self.FILTERS)
        self.assertIsNone(res)
        self.assertIsNotNone(frames[-1])
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertIn("alpha.txt", body)          # the "All files" filter won
        self.assertIsNone(app.overlay)            # and it was cleaned up after

    def test_match_filter_patterns(self):
        self.assertTrue(dialogs.match_filter("a.py", "*.py"))
        self.assertTrue(dialogs.match_filter("A.PY", "*.py"))
        self.assertFalse(dialogs.match_filter("a.txt", "*.py"))
        self.assertTrue(dialogs.match_filter("a.txt", "*.*"))
        self.assertTrue(dialogs.match_filter("anything", "*"))
        self.assertTrue(dialogs.match_filter("a.pyw", "*.py;*.pyw"))
        self.assertTrue(dialogs.match_filter("Makefile", "Makefile"))
        self.assertTrue(dialogs.match_filter("x", None))

    # ---- mouse ------------------------------------------------------------
    def test_click_selects_a_row(self):
        app = _app()
        _, frames = _drive(app, ["ESCAPE"],
                           lambda: app.file_dialog("Open", start=self.tmp))
        scr = _paint_overlay(app, frames[0])
        row = next(y for y in range(scr.rows) if "beta.py" in _row(scr, y))
        col = _row(scr, row).index("beta.py")
        res, _ = _drive(app, [("MOUSE_DOWN", col, row, 0), "ENTER"],
                        lambda: app.file_dialog("Open", start=self.tmp))
        self.assertTrue(_same(res, os.path.join(self.tmp, "beta.py")))


# --------------------------------------------------------------------------- #
# 7. command_palette                                                           #
# --------------------------------------------------------------------------- #
class TestCommandPalette(unittest.TestCase):
    def setUp(self):
        self.ran = []
        self.commands = [
            ("Open File", lambda a: self.ran.append(("open", a)), "Ctrl+O"),
            ("Save As", lambda a: self.ran.append(("save", a)), "Ctrl+S"),
            ("Close Window", lambda a: self.ran.append(("close", a)), ""),
        ]

    def _run(self, keys):
        app = _app()
        res, frames = _drive(app, keys, lambda: app.command_palette(self.commands))
        return app, res, frames

    def test_enter_runs_the_highlighted_command_with_the_app(self):
        app, res, _ = self._run(["ENTER"])
        self.assertIsNone(res)
        self.assertEqual([r[0] for r in self.ran], ["open"])
        self.assertIs(self.ran[0][1], app)

    def test_typing_filters_and_enter_runs_the_match(self):
        self._run(["s", "a", "ENTER"])            # "sa" -> Save As
        self.assertEqual([r[0] for r in self.ran], ["save"])

    def test_fuzzy_subsequence_matching(self):
        self._run(["c", "w", "ENTER"])            # "cw" -> Close Window
        self.assertEqual([r[0] for r in self.ran], ["close"])

    def test_arrows_move_the_highlight(self):
        self._run(["DOWN", "ENTER"])
        self.assertEqual([r[0] for r in self.ran], ["save"])

    def test_escape_runs_nothing(self):
        _, res, _ = self._run(["ESCAPE"])
        self.assertIsNone(res)
        self.assertEqual(self.ran, [])

    def test_enter_with_no_match_does_nothing(self):
        _, res, _ = self._run(["z", "q", "ENTER", "ESCAPE"])
        self.assertIsNone(res)
        self.assertEqual(self.ran, [])

    def test_labels_and_key_hints_are_drawn(self):
        app, _res, frames = self._run(["ESCAPE"])
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("Open File", body)
        self.assertIn("Ctrl+O", body)
        self.assertIn("Commands", body)

    def test_filtering_removes_non_matching_rows_from_the_screen(self):
        app, _res, frames = self._run(["s", "a", "ESCAPE"])
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertIn("Save As", body)
        self.assertNotIn("Close Window", body)

    def test_no_global_binding_is_installed(self):
        """The plan calls Ctrl+P / Ctrl+K optional: _dispatch must not grab
        them, so a consumer stays free to bind whatever it likes."""
        app = _app()
        opened = []
        app.command_palette = lambda *a, **k: opened.append(1)
        for key in ("CTRL_P", "CTRL_K"):
            app._dispatch(key)
        self.assertEqual(opened, [])

    def test_two_tuple_commands_are_accepted(self):
        app = _app()
        ran = []
        _drive(app, ["ENTER"],
               lambda: app.command_palette([("Go", lambda a: ran.append(1))]))
        self.assertEqual(ran, [1])

    def test_fuzzy_score_orders_better_matches_first(self):
        self.assertIsNone(dialogs.fuzzy_score("zz", "Open File"))
        self.assertEqual(dialogs.fuzzy_score("", "anything"), 0)
        # both match "op"; the tighter, earlier match sorts first
        labels = ["Close Popup", "Open"]
        self.assertEqual(dialogs.fuzzy_filter("op", labels), [1, 0])
        self.assertEqual(dialogs.fuzzy_filter("of", ["Close Window", "Open File"]),
                         [1])


# --------------------------------------------------------------------------- #
# 8. help_popup                                                                #
# --------------------------------------------------------------------------- #
HELP = ["Tab      move focus", "Enter    activate", "Ctrl+Q   quit"]


class TestHelpPopup(unittest.TestCase):
    def _run(self, keys, lines=HELP, **kw):
        app = _app()
        res, frames = _drive(app, keys, lambda: app.help_popup(lines, **kw))
        return app, res, frames

    def test_any_key_dismisses(self):
        for key in ("x", "ENTER", "ESCAPE", "F5", ("MOUSE_DOWN", 3, 3, 0)):
            app, res, frames = self._run([key])
            self.assertIsNone(res)
            self.assertEqual(len(frames), 1)
            self.assertIsNone(app.overlay)

    def test_the_release_of_the_click_that_opened_it_does_not_dismiss(self):
        rest = [("MOUSE_DRAG", 4, 3, 0), ("MOUSE_UP", 4, 3, 0)]
        app, _res, frames = self._run(rest + ["x"])
        self.assertEqual(len(frames), 3)          # open after both, closed by the key
        app, _res, frames = self._run(rest + [("MOUSE_DOWN", 0, 0, 0), "x"])
        self.assertEqual(len(frames), 3)          # the next click dismisses

    def test_lines_and_title_are_drawn(self):
        app, _res, frames = self._run(["x"], title="Keys")
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("Keys", body)
        for ln in HELP:
            self.assertIn(ln, body)

    def test_a_string_is_split_into_lines(self):
        app, _res, frames = self._run(["x"], lines="one\ntwo")
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("one", body)
        self.assertIn("two", body)

    def test_long_text_scrolls_and_then_dismisses(self):
        many = ["line %02d" % i for i in range(60)]
        app, res, frames = self._run(["DOWN", "DOWN", "x"], lines=many)
        self.assertIsNone(res)
        self.assertEqual(len(frames), 3)          # two scrolls, then the close
        body = _screen_text(_paint_overlay(app, frames[-1]))
        self.assertNotIn("line 00", body)
        self.assertIn("line 02", body)

    def test_scroll_keys_dismiss_when_everything_fits(self):
        _app_, _res, frames = self._run(["DOWN"])
        self.assertEqual(len(frames), 1)

    def test_show_tooltip_is_untouched(self):
        """help_popup is a sibling, not a replacement: Group D's tooltip
        fallback still works and still claims no overlay."""
        app = _app()
        from console_ui.widgets import Label
        w = Label(2, 2, "hi")
        w.focusable = True
        w.tooltip = "a tip"
        app.add(w)
        _, frames = _drive(app, ["x"], lambda: app.show_tooltip(w))
        self.assertEqual(frames, [None])          # no overlay claimed
        self.assertIsNone(app._tip)


# --------------------------------------------------------------------------- #
# 9. HotkeyBar / chrome="hotkeys"                                              #
# --------------------------------------------------------------------------- #
KEYS = [("F1", "Help"), ("F2", "Menu"), ("F10", "Quit")]


class TestHotkeyBar(unittest.TestCase):
    def test_layout_is_key_space_label_two_spaces_apart(self):
        bar = HotkeyBar(0, KEYS)
        self.assertEqual(bar.text(80), " F1 Help  F2 Menu  F10 Quit")

    def test_spans_and_key_at(self):
        bar = HotkeyBar(0, KEYS)
        spans = bar.spans(80)
        self.assertEqual([s[2] for s in spans], ["F1", "F2", "F10"])
        self.assertEqual(bar.key_at(1, 80), "F1")
        self.assertEqual(bar.key_at(spans[1][0], 80), "F2")
        self.assertIsNone(bar.key_at(70, 80))

    def test_entries_that_do_not_fit_are_dropped_whole(self):
        bar = HotkeyBar(0, KEYS)
        self.assertEqual([s[2] for s in bar.spans(12)], ["F1"])
        self.assertNotIn("Menu", bar.text(12))

    def test_draw_paints_the_row(self):
        bar = HotkeyBar(5, KEYS)
        scr = Screen(40, 10)
        scr.clear()
        bar.draw(scr)
        self.assertEqual(_row(scr, 5).rstrip(), " F1 Help  F2 Menu  F10 Quit")

    def test_chrome_hotkeys_replaces_the_status_bar(self):
        app = _app()
        app.chrome = "hotkeys"
        app.hotkeys = KEYS
        scr = _paint(app)
        self.assertEqual(_row(scr, scr.rows - 1).rstrip(),
                         " F1 Help  F2 Menu  F10 Quit")
        self.assertNotIn("Tab:move", _row(scr, scr.rows - 1))

    def test_chrome_hotkeys_keeps_the_menu_bar_on_row_zero(self):
        app = _app()
        app.chrome = "hotkeys"
        app.hotkeys = KEYS
        app.menubar = [("&File", [{"label": "&Open"}])]
        scr = _paint(app)
        self.assertIn("File", _row(scr, 0))

    def test_default_keys_when_none_are_configured(self):
        app = _app()
        app.chrome = "hotkeys"
        scr = _paint(app)
        self.assertEqual(_row(scr, scr.rows - 1).rstrip(),
                         HotkeyBar(0, None).text(app.cols).rstrip())

    def test_a_hotkeybar_instance_is_used_as_is(self):
        app = _app()
        app.chrome = "hotkeys"
        app.hotkeys = HotkeyBar(0, [("F9", "Pull")])
        scr = _paint(app)
        self.assertEqual(_row(scr, scr.rows - 1).rstrip(), " F9 Pull")
        self.assertEqual(app.hotkeys.y, app.rows - 1)   # kept in step

    def test_other_chrome_modes_are_unchanged(self):
        app = _app()
        scr = _paint(app)
        self.assertIn("Tab:move", _row(scr, scr.rows - 1))
        app.chrome = "none"
        scr = _paint(app)
        self.assertNotIn("Tab:move", _row(scr, scr.rows - 1))
        self.assertNotIn("F1 Help", _row(scr, scr.rows - 1))


if __name__ == "__main__":
    unittest.main()


class TestConfirmHotkeyCollision(unittest.TestCase):
    def _run(self, keys, **kw):
        app = _app()
        res, _ = _drive(app, keys, lambda: app.confirm("T", "line", **kw))
        return res

    def test_shared_first_letter_goes_to_yes_only(self):
        # Both labels start with 's': the second gets no hotkey, so 's'
        # confirms every time instead of depending on evaluation order, and
        # the always-on y/n fallbacks still answer.
        self.assertIs(self._run(["s"], yes="Save", no="Skip"), True)
        self.assertIs(self._run(["S"], yes="Save", no="Skip"), True)
        self.assertIs(self._run(["n"], yes="Save", no="Skip"), False)
        self.assertIs(self._run(["y"], yes="Save", no="Skip"), True)

    def test_label_starting_with_n_or_y_does_not_invert_the_fallback(self):
        self.assertIs(self._run(["n"], yes="Never mind", no="Cancel"), True)
        self.assertIs(self._run(["c"], yes="Never mind", no="Cancel"), False)
        self.assertIs(self._run(["y"], yes="Go", no="Yield"), False)

    def test_empty_label_has_no_hotkey(self):
        self.assertIs(self._run(["ENTER"], yes="", no="No"), False)
        self.assertIs(self._run(["n"], yes="", no="No"), False)

"""
Tests for the A5 engine plumbing: the ESC disambiguation timeout constant and
the opt-in MOUSE_MOVE (hover) event on both input backends.

Headless, same strategy as the other conui tests (termios/tty stubbed before
any console_ui import; App.run() is only entered with a stand-in RawMode and a
scripted pump). Two extra tricks let the POSIX-only code be exercised on any
platform:

  * keyboard._PosixRawMode is a module-level class (like _read_sgr_mouse), so
    its enter/exit byte strings are asserted directly, and __enter__/__exit__
    are driven with fake termios/tty modules swapped into sys.modules;
  * _load_posix_keyboard() execs a private copy of keyboard.py with
    sys.platform faked to "linux" and select replaced by a recorder, so the
    POSIX read_key's ESC wait can be observed without a real tty.

The hard regression check lives in TestPosixRawModeSequences: the default
(hover=False) enter sequence must be byte-identical to what RawMode wrote
before this phase, and ?1003h must appear only when hover=True.
"""
import contextlib
import importlib.util
import io
import os
import sys
import time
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
from test_conui_keyboard_2026_10 import _fake_termios  # noqa: E402  shared fixture
from console_ui import keyboard_win as kw
from console_ui import app as app_mod
from console_ui.app import App
from console_ui.widgets import Widget

# What RawMode.__enter__ wrote before A5 (plan table: keyboard.py RawMode
# "enter writes ..."). The default must still write exactly this.
PRE_A5_ENTER = "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[?1002h\x1b[?1006h"


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #
def _feed_mouse(payload):
    """Same helper as test_conui_input: bytes AFTER '\\x1b[<' through a pipe."""
    r, w = os.pipe()
    try:
        os.write(w, payload.encode("ascii"))
        return keyboard._read_sgr_mouse(r)
    finally:
        os.close(r)
        os.close(w)


def _load_posix_keyboard(select_fn, env=None):
    """Exec a private copy of console_ui/keyboard.py as if on Linux.

    ``select_fn(r, w, x, timeout)`` stands in for select.select. ``env``
    (dict) replaces CONUI_ESC_TIMEOUT for the duration of the import. The
    POSIX branch has no relative imports, so nothing else is touched."""
    path = os.path.join(REPO, "console_ui", "keyboard.py")
    spec = importlib.util.spec_from_file_location("console_ui._kbd_posix_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    fake_select = types.ModuleType("select")
    fake_select.select = select_fn
    t, tt, _ = _fake_termios()
    environ = dict(os.environ)
    environ.pop("CONUI_ESC_TIMEOUT", None)
    environ.update(env or {})
    with mock.patch.object(sys, "platform", "linux"), \
            mock.patch.dict(os.environ, environ, clear=True), \
            mock.patch.dict(sys.modules, {"termios": t, "tty": tt, "select": fake_select}):
        spec.loader.exec_module(mod)
    return mod


class Recorder(Widget):
    kind = "recorder"

    def __init__(self, x, y, w=10, h=3):
        super().__init__(x, y, w, h)
        self.events = []

    def on_click(self, app, lx, ly):
        self.events.append(("click", lx, ly))

    def on_drag(self, app, lx, ly):
        self.events.append(("drag", lx, ly))

    def on_release(self, app, lx, ly):
        self.events.append(("release", lx, ly))

    def on_wheel(self, d, app):
        self.events.append(("wheel", d))

    def on_key(self, key, app):
        self.events.append(("key", key))
        return True


def _make_app():
    a = App(cols=100, rows=34)
    a.repaint = lambda: None
    return a


# --------------------------------------------------------------------------- #
# 1. ESC_TIMEOUT                                                               #
# --------------------------------------------------------------------------- #
class TestEscTimeoutConstant(unittest.TestCase):
    def test_default_is_30ms(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CONUI_ESC_TIMEOUT", None)
            self.assertEqual(keyboard._esc_timeout_from_env(), 0.03)

    def test_env_override_parses_as_float(self):
        with mock.patch.dict(os.environ, {"CONUI_ESC_TIMEOUT": "0.25"}):
            self.assertEqual(keyboard._esc_timeout_from_env(), 0.25)
        with mock.patch.dict(os.environ, {"CONUI_ESC_TIMEOUT": "0"}):
            self.assertEqual(keyboard._esc_timeout_from_env(), 0.0)

    def test_invalid_env_falls_back(self):
        for bad in ("abc", "", "-1", "nan", "inf"):
            with self.subTest(value=bad), \
                    mock.patch.dict(os.environ, {"CONUI_ESC_TIMEOUT": bad}):
                self.assertEqual(keyboard._esc_timeout_from_env(), 0.03)

    def test_module_constant_matches_environment_at_import(self):
        self.assertIsInstance(keyboard.ESC_TIMEOUT, float)
        self.assertEqual(keyboard.ESC_TIMEOUT, keyboard._esc_timeout_from_env())


class TestEscTimeoutWiring(unittest.TestCase):
    """The POSIX read_key must wait exactly ESC_TIMEOUT after a bare ESC.
    Runs on every platform via the faked-platform module copy."""

    def _esc_wait(self, mod):
        waits = []
        mod.select.select = lambda r, w, x, t: waits.append(t) or ([], [], [])
        r, wfd = os.pipe()
        try:
            os.write(wfd, b"\x1b")
            # timeout=None skips the initial wait; the only select call is
            # the ESC disambiguation one, and "nothing more" => ESCAPE.
            self.assertEqual(mod.read_key(r, timeout=None), "ESCAPE")
        finally:
            os.close(r)
            os.close(wfd)
        return waits

    def test_read_key_uses_module_constant(self):
        mod = _load_posix_keyboard(lambda *a: ([], [], []))
        self.assertIs(mod.RawMode, mod._PosixRawMode)
        self.assertEqual(self._esc_wait(mod), [0.03])
        mod.ESC_TIMEOUT = 0.123                      # looked up at call time
        self.assertEqual(self._esc_wait(mod), [0.123])

    def test_env_override_reaches_read_key(self):
        mod = _load_posix_keyboard(lambda *a: ([], [], []),
                                   env={"CONUI_ESC_TIMEOUT": "0.2"})
        self.assertEqual(mod.ESC_TIMEOUT, 0.2)
        self.assertEqual(self._esc_wait(mod), [0.2])

    def test_full_sgr_move_sequence_through_read_key(self):
        mod = _load_posix_keyboard(lambda r, w, x, t: (list(r), [], []))
        r, wfd = os.pipe()
        try:
            os.write(wfd, b"\x1b[<35;10;5M")
            self.assertEqual(mod.read_key(r, timeout=None), ("MOUSE_MOVE", 9, 4, None))
        finally:
            os.close(r)
            os.close(wfd)

    @unittest.skipIf(sys.platform == "win32", "real POSIX select() path")
    def test_real_posix_read_key_waits_esc_timeout(self):
        waits = []
        real_wait = keyboard._wait

        def spy(fd, timeout):
            waits.append(timeout)
            return real_wait(fd, timeout)

        r, wfd = os.pipe()
        try:
            os.write(wfd, b"\x1b")
            with mock.patch.object(keyboard, "_wait", spy), \
                    mock.patch.object(keyboard, "ESC_TIMEOUT", 0.011):
                self.assertEqual(keyboard.read_key(r, timeout=None), "ESCAPE")
        finally:
            os.close(r)
            os.close(wfd)
        self.assertEqual(waits, [0.011])


# --------------------------------------------------------------------------- #
# 2. SGR MOUSE_MOVE decoding (POSIX wire format)                               #
# --------------------------------------------------------------------------- #
class TestSgrMouseMove(unittest.TestCase):
    """Wire coordinates are 1-based; tuples are 0-based (col-1, row-1) —
    the convention pinned by test_conui_input ("0;5;3M" -> (.., 4, 2, ..))."""

    def test_motion_no_button_is_mouse_move(self):
        # 32 (motion) | 3 (no button) at col 10, row 5 -> x=9, y=4, btn None
        self.assertEqual(_feed_mouse("35;10;5M"), ("MOUSE_MOVE", 9, 4, None))

    def test_move_with_modifier_bits_still_move(self):
        # shift(4) / meta(8) / ctrl(16) set on top of 35 leave the low bits 3
        for b in (39, 43, 51, 63):
            with self.subTest(b=b):
                self.assertEqual(_feed_mouse("%d;10;5M" % b), ("MOUSE_MOVE", 9, 4, None))

    def test_drag_with_real_button_unchanged(self):
        self.assertEqual(_feed_mouse("32;10;5M"), ("MOUSE_DRAG", 9, 4, 0))
        self.assertEqual(_feed_mouse("33;10;5M"), ("MOUSE_DRAG", 9, 4, 1))
        self.assertEqual(_feed_mouse("34;10;5M"), ("MOUSE_DRAG", 9, 4, 2))

    def test_press_release_wheel_unchanged(self):
        self.assertEqual(_feed_mouse("0;5;3M"), ("MOUSE_DOWN", 4, 2, 0))
        self.assertEqual(_feed_mouse("0;5;3m"), ("MOUSE_UP", 4, 2, 0))
        self.assertEqual(_feed_mouse("64;5;3M"), ("MOUSE_WHEEL_UP", 4, 2, None))
        self.assertEqual(_feed_mouse("65;5;3M"), ("MOUSE_WHEEL_DOWN", 4, 2, None))

    def test_move_is_coalesced_by_pump_rule(self):
        out = []
        for ev in (("MOUSE_MOVE", 1, 1, None), ("MOUSE_MOVE", 2, 2, None)):
            keyboard._coalesce_append(out, ev)
        self.assertEqual(out, [("MOUSE_MOVE", 2, 2, None)])


# --------------------------------------------------------------------------- #
# 3. POSIX RawMode: ?1003h strictly opt-in; default byte-identical            #
# --------------------------------------------------------------------------- #
class TestPosixRawModeSequences(unittest.TestCase):
    RM = keyboard._PosixRawMode

    def test_default_enter_is_byte_identical_to_pre_a5(self):
        self.assertEqual(self.RM(fd=0).enter_sequence(), PRE_A5_ENTER)
        self.assertEqual(self.RM(fd=0, hover=False).enter_sequence(), PRE_A5_ENTER)
        self.assertNotIn("?1003h", self.RM(fd=0).enter_sequence())

    def test_hover_enter_requests_any_event_tracking(self):
        seq = self.RM(fd=0, hover=True).enter_sequence()
        self.assertIn("\x1b[?1003h", seq)
        self.assertIn("\x1b[?1006h", seq)          # SGR coordinates still on
        self.assertNotIn("?1002h", seq)            # replaced, not stacked
        # Everything but the tracking mode is the same as the default.
        self.assertEqual(seq.replace("?1003h", "?1002h"), PRE_A5_ENTER)

    def test_exit_releases_both_tracking_modes_regardless(self):
        for hover in (False, True):
            with self.subTest(hover=hover):
                seq = self.RM(fd=0, hover=hover).exit_sequence()
                self.assertIn("\x1b[?1002l", seq)
                self.assertIn("\x1b[?1003l", seq)
                self.assertIn("\x1b[?1006l", seq)
                self.assertTrue(seq.endswith("\x1b[?25h\x1b[?1049l"))

    def _enter_exit(self, **kw):
        t, tt, calls = _fake_termios()
        out = io.StringIO()
        with mock.patch.dict(sys.modules, {"termios": t, "tty": tt}), \
                mock.patch.object(time, "sleep"), \
                contextlib.redirect_stdout(out):
            with self.RM(fd=7, **kw):
                entered = out.getvalue()
        return entered, out.getvalue()[len(entered):], calls

    def test_enter_writes_exactly_the_default_sequence(self):
        entered, exited, calls = self._enter_exit()
        self.assertEqual(entered, PRE_A5_ENTER)
        self.assertEqual(exited, self.RM.EXIT)
        self.assertEqual(calls, [("tcgetattr", 7), ("setraw", 7),
                                 ("tcsetattr", 7, 2, ["saved"])])

    def test_enter_writes_hover_sequence_when_opted_in(self):
        entered, exited, _ = self._enter_exit(hover=True)
        self.assertEqual(entered, self.RM.ENTER_HOVER)
        self.assertIn("?1003h", entered)
        self.assertEqual(exited, self.RM.EXIT)

    @unittest.skipIf(sys.platform == "win32", "keyboard.RawMode is the Windows one here")
    def test_rawmode_is_the_posix_class_on_posix(self):
        self.assertIs(keyboard.RawMode, keyboard._PosixRawMode)


# --------------------------------------------------------------------------- #
# 4. Windows decode_mouse hover switch                                         #
# --------------------------------------------------------------------------- #
class TestWindowsHoverSwitch(unittest.TestCase):
    def setUp(self):
        self._saved = kw.get_hover()
        kw.set_hover(False)
        kw._prev_buttons[0] = 0

    def tearDown(self):
        kw.set_hover(self._saved)
        kw._prev_buttons[0] = 0

    @staticmethod
    def _rec(x=3, y=4, state=0, flags=0):
        return types.SimpleNamespace(
            dwMousePosition=types.SimpleNamespace(X=x, Y=y),
            dwButtonState=state, dwEventFlags=flags)

    def test_switch_roundtrip_and_coercion(self):
        self.assertFalse(kw.get_hover())
        kw.set_hover(1)
        self.assertIs(kw.get_hover(), True)
        kw.set_hover(None)
        self.assertIs(kw.get_hover(), False)

    def test_motion_without_button_dropped_when_off(self):
        self.assertIsNone(kw.decode_mouse(self._rec(x=9, y=9, state=0, flags=kw._MOUSE_MOVED)))

    def test_motion_without_button_is_move_when_on(self):
        kw.set_hover(True)
        self.assertEqual(kw.decode_mouse(self._rec(x=9, y=9, state=0, flags=kw._MOUSE_MOVED)),
                         ("MOUSE_MOVE", 9, 9, None))

    def test_drag_unaffected_by_switch(self):
        for hover in (False, True):
            with self.subTest(hover=hover):
                kw.set_hover(hover)
                kw._prev_buttons[0] = 0
                self.assertEqual(kw.decode_mouse(self._rec(state=0x1)), ("MOUSE_DOWN", 3, 4, 0))
                self.assertEqual(kw.decode_mouse(self._rec(x=5, state=0x1, flags=kw._MOUSE_MOVED)),
                                 ("MOUSE_DRAG", 5, 4, 0))
                self.assertEqual(kw.decode_mouse(self._rec(x=5, state=0x0)), ("MOUSE_UP", 5, 4, 0))

    def test_rawmode_hover_kwarg_sets_the_switch(self):
        class _Inner:
            def __init__(self, fd=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(kw, "ConsoleRawMode", _Inner), \
                mock.patch.object(kw, "MsvcrtRawMode", _Inner):
            with kw.RawMode(hover=True):
                self.assertTrue(kw.get_hover())
            with kw.RawMode():
                self.assertFalse(kw.get_hover())


# --------------------------------------------------------------------------- #
# 5. App.hover plumbing and MOUSE_MOVE dispatch                                #
# --------------------------------------------------------------------------- #
class TestAppHoverDispatch(unittest.TestCase):
    def test_defaults(self):
        self.assertIs(App.hover, False)
        app = _make_app()
        self.assertIs(app.hover, False)
        self.assertIsNone(app._mouse)

    def test_move_stores_position_and_nothing_else(self):
        app = _make_app()
        w = Recorder(4, 4, 10, 3)
        app.add(w)
        t0 = time.monotonic()
        app._dispatch(("MOUSE_MOVE", 6, 5, None))
        t1 = time.monotonic()
        self.assertIsNotNone(app._mouse)
        x, y, t = app._mouse
        self.assertEqual((x, y), (6, 5))
        self.assertTrue(t0 <= t <= t1)
        self.assertEqual(w.events, [])              # no click/drag/release/wheel/key
        self.assertIsNone(app._drag)                # no drag capture taken
        self.assertIsNone(app._last_click)          # no double-click seed

    def test_move_does_not_disturb_an_active_drag(self):
        app = _make_app()
        w = Recorder(4, 4, 10, 3)
        app.add(w)
        app._dispatch(("MOUSE_DOWN", 5, 5, 0))
        self.assertIs(app._drag, w)
        app._dispatch(("MOUSE_MOVE", 50, 20, None))
        self.assertIs(app._drag, w)                 # capture kept
        self.assertEqual(w.events, [("click", 1, 1)])
        app._dispatch(("MOUSE_UP", 5, 5, 0))
        self.assertEqual(w.events, [("click", 1, 1), ("release", 1, 1)])

    def test_move_over_menubar_does_not_open_menu(self):
        opened = []
        app = _make_app()
        app.menubar = [("&File", [{"label": "&Open", "action": lambda a: None}])]
        app._draw_menubar(app.screen)
        app._run_menubar = lambda i: opened.append(i)
        x0, _ = app._menu_x[0]
        app._dispatch(("MOUSE_MOVE", x0, 0, None))
        self.assertEqual(opened, [])
        self.assertEqual(app._mouse[:2], (x0, 0))

    def test_move_does_not_change_focus(self):
        app = _make_app()
        a, b = Recorder(4, 4), Recorder(30, 4)
        app.add(a)
        app.add(b)
        app.focus_idx = 0
        app._dispatch(("MOUSE_MOVE", 31, 5, None))
        self.assertEqual(app.focus_idx, 0)

    def test_latest_move_wins(self):
        app = _make_app()
        app._dispatch(("MOUSE_MOVE", 1, 1, None))
        app._dispatch(("MOUSE_MOVE", 7, 8, None))
        self.assertEqual(app._mouse[:2], (7, 8))


class TestAppRunPassesHover(unittest.TestCase):
    """run() must hand App.hover to RawMode and to the Windows switch —
    and with the default it must make the historical no-argument call."""

    class _QuitApp(App):
        def __init__(self, **kw):
            super().__init__(cols=80, rows=24, **kw)
            self.repaint = lambda: None

        def on_tick(self):
            self._running = False

    def _run(self, hover):
        raw_calls, hover_calls = [], []

        class _SpyRawMode:
            def __init__(self, *a, **kw):
                raw_calls.append((a, kw))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        app = self._QuitApp()
        app.hover = hover
        fixed = lambda fallback=(80, 24): os.terminal_size((80, 24))   # noqa: E731
        with mock.patch.object(keyboard, "RawMode", _SpyRawMode), \
                mock.patch.object(keyboard, "pump_input", lambda *a, **kw: []), \
                mock.patch.object(app_mod.keyboard_win, "set_hover",
                                  lambda f: hover_calls.append(f)), \
                mock.patch.object(termsize, "get_terminal_size", fixed):
            app.run()
        return raw_calls, hover_calls

    def test_default_makes_the_historical_no_arg_call(self):
        raw_calls, hover_calls = self._run(False)
        self.assertEqual(raw_calls, [((), {})])
        self.assertEqual(hover_calls, [False])

    def test_hover_true_is_passed_through(self):
        raw_calls, hover_calls = self._run(True)
        self.assertEqual(raw_calls, [((), {"hover": True})])
        self.assertEqual(hover_calls, [True])

    def test_old_style_stand_in_without_init_still_works(self):
        # The stubs in test_app_tick / test_conui_loop accept no hover kwarg;
        # the default path must keep working with them.
        class _NoInit:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        app = self._QuitApp()
        fixed = lambda fallback=(80, 24): os.terminal_size((80, 24))   # noqa: E731
        with mock.patch.object(keyboard, "RawMode", _NoInit), \
                mock.patch.object(keyboard, "pump_input", lambda *a, **kw: []), \
                mock.patch.object(termsize, "get_terminal_size", fixed):
            app.run()                       # must not raise


if __name__ == "__main__":
    unittest.main()

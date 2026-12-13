"""
Tests for keyboard.pump_input — the batched input read behind App's loop.

POSIX: feed a byte burst through an os.pipe (same trick as _feed_mouse in
test_conui_input.py) and check the whole burst comes back as one batch with
consecutive drags coalesced. Windows console backend: swap the lazily-built
kernel32 binding in keyboard_win._console for a fake whose ReadConsoleInputW
serves scripted INPUT_RECORDs — real ctypes structures, so the decoder runs
unchanged — and check the same batching/coalescing, plus that a
WINDOW_BUFFER_SIZE_EVENT now surfaces as a RESIZE tuple instead of being
dropped. The fake-kernel32 tests run on every platform (ctypes.wintypes
imports anywhere); only the pipe test needs a real select().
"""
import ctypes
import os
import sys
import types
import unittest
from collections import deque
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
from console_ui import keyboard_win as kw

UP5 = "\x1b[A" * 5
DRAG_A = "\x1b[<32;5;3M"      # left button held, moving -> ("MOUSE_DRAG", 4, 2, 0)
DRAG_B = "\x1b[<32;6;3M"      # ... one cell right          -> ("MOUSE_DRAG", 5, 2, 0)
WHEEL_UP = "\x1b[<64;5;3M"


# --------------------------------------------------------------------------- #
# Coalescing rule (pure, both platforms)                                       #
# --------------------------------------------------------------------------- #
class TestCoalesceAppend(unittest.TestCase):
    def _run(self, seq):
        out = []
        for ev in seq:
            keyboard._coalesce_append(out, ev)
        return out

    def test_consecutive_drags_keep_only_the_last(self):
        d1, d2, d3 = ("MOUSE_DRAG", 1, 1, 0), ("MOUSE_DRAG", 2, 1, 0), ("MOUSE_DRAG", 3, 1, 0)
        self.assertEqual(self._run([d1, d2, d3]), [d3])

    def test_mouse_move_is_coalesced_by_name_even_before_it_exists(self):
        # A5 adds hover; the rule is keyed on the event name so it is already
        # correct the day MOUSE_MOVE tuples start appearing.
        m1, m2 = ("MOUSE_MOVE", 1, 1, None), ("MOUSE_MOVE", 9, 9, None)
        self.assertEqual(self._run([m1, m2]), [m2])

    def test_different_kinds_are_not_merged_across(self):
        d1 = ("MOUSE_DRAG", 1, 1, 0)
        up = ("MOUSE_UP", 1, 1, 0)
        d2 = ("MOUSE_DRAG", 2, 2, 0)
        self.assertEqual(self._run([d1, up, d2]), [d1, up, d2])

    def test_wheel_events_are_all_kept(self):
        w = ("MOUSE_WHEEL_UP", 1, 1, None)
        self.assertEqual(self._run([w, w, w]), [w, w, w])

    def test_keys_are_never_coalesced(self):
        self.assertEqual(self._run(["UP", "UP", "UP"]), ["UP", "UP", "UP"])

    def test_cap_constant(self):
        self.assertEqual(keyboard.PUMP_MAX, 64)


# --------------------------------------------------------------------------- #
# POSIX pipe feed                                                              #
# --------------------------------------------------------------------------- #
@unittest.skipIf(sys.platform == "win32", "POSIX select()-based pump only")
class TestPosixPump(unittest.TestCase):
    def _pump(self, payload, first_timeout=1.0):
        r, w = os.pipe()
        try:
            os.write(w, payload.encode("ascii"))
            return keyboard.pump_input(fd=r, first_timeout=first_timeout)
        finally:
            os.close(r)
            os.close(w)

    def test_burst_is_one_batch_with_drags_coalesced(self):
        got = self._pump(UP5 + DRAG_A + DRAG_B)
        self.assertEqual(got, ["UP"] * 5 + [("MOUSE_DRAG", 5, 2, 0)])

    def test_wheel_notches_are_all_delivered(self):
        got = self._pump(WHEEL_UP * 3)
        self.assertEqual(got, [("MOUSE_WHEEL_UP", 4, 2, None)] * 3)

    def test_csi_final_byte_first_does_not_over_read(self):
        # Regression: "\x1b[A" used to read one byte past its final 'A', so
        # in a burst the next sequence lost its ESC and decoded as garbage.
        got = self._pump("\x1b[A\x1b[B\x1b[H\x1b[F\x1b[Zx\x1b[5~")
        self.assertEqual(got, ["UP", "DOWN", "HOME", "END", "BACKTAB", "x", "PGUP"])

    def test_lone_escape_at_end_of_burst(self):
        self.assertEqual(self._pump("x\x1b"), ["x", "ESCAPE"])

    def test_timeout_with_nothing_pending_is_empty_list(self):
        r, w = os.pipe()
        try:
            self.assertEqual(keyboard.pump_input(fd=r, first_timeout=0.01), [])
        finally:
            os.close(r)
            os.close(w)

    def test_cap_bounds_one_call(self):
        got = self._pump("a" * 100)
        self.assertEqual(len(got), keyboard.PUMP_MAX)
        self.assertTrue(all(k == "a" for k in got))


# --------------------------------------------------------------------------- #
# Windows console backend with a fake kernel32                                 #
# --------------------------------------------------------------------------- #
class _FakeK32:
    """Just enough of kernel32 for console_read_key / console_pump_input.

    ``records`` is a deque of INPUT_RECORD instances. WaitForSingleObject is
    signalled while any remain; ReadConsoleInputW copies the next one into
    the caller's buffer (reached via byref()'s ``_obj``, the same seam
    test_keyboard_win.py uses for GetConsoleMode)."""

    WAIT_TIMEOUT = 0x102

    def __init__(self, records):
        self.records = deque(records)
        self.waits = []

    def GetStdHandle(self, which):
        return 111

    def WaitForSingleObject(self, h, ms):
        self.waits.append(ms)
        return kw._WAIT_OBJECT_0 if self.records else self.WAIT_TIMEOUT

    def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
        if not self.records:
            n_ptr._obj.value = 0
            return 1
        src = self.records.popleft()
        dst = rec_ptr._obj
        ctypes.memmove(ctypes.addressof(dst), ctypes.addressof(src), ctypes.sizeof(src))
        n_ptr._obj.value = 1
        return 1


class TestWindowsConsolePump(unittest.TestCase):
    def setUp(self):
        from ctypes import wintypes
        self.types = kw._define_types(ctypes, wintypes)
        self.REC = self.types["INPUT_RECORD"]
        self._saved_console = dict(kw._console)
        self._saved_msvcrt = kw._use_msvcrt[0]
        kw._use_msvcrt[0] = False
        kw._prev_buttons[0] = 0
        self.wintypes = wintypes

    def tearDown(self):
        kw._console.clear()
        kw._console.update(self._saved_console)
        kw._use_msvcrt[0] = self._saved_msvcrt
        kw._prev_buttons[0] = 0

    def _install(self, records):
        fake = _FakeK32(records)
        kw._console.clear()
        kw._console.update(k32=fake, ctypes=ctypes, wintypes=self.wintypes, **self.types)
        return fake

    # -- record builders ---------------------------------------------------
    def _key(self, vk=0, ch="\0", down=True):
        r = self.REC()
        r.EventType = kw._KEY_EVENT
        r.Event.KeyEvent.bKeyDown = 1 if down else 0
        r.Event.KeyEvent.wVirtualKeyCode = vk
        r.Event.KeyEvent.UnicodeChar = ch
        return r

    def _mouse(self, x, y, state, flags):
        r = self.REC()
        r.EventType = kw._MOUSE_EVENT
        r.Event.MouseEvent.dwMousePosition.X = x
        r.Event.MouseEvent.dwMousePosition.Y = y
        r.Event.MouseEvent.dwButtonState = state
        r.Event.MouseEvent.dwEventFlags = flags
        return r

    def _resize(self, cols, rows):
        r = self.REC()
        r.EventType = kw._WINDOW_BUFFER_SIZE_EVENT
        r.Event.WindowBufferSizeEvent.dwSize.X = cols
        r.Event.WindowBufferSizeEvent.dwSize.Y = rows
        return r

    # -- tests ---------------------------------------------------------------
    def test_burst_is_one_batch_with_drags_coalesced(self):
        recs = [self._key(vk=0x26) for _ in range(5)]          # UP x5
        recs.append(self._mouse(4, 2, 0x1, 0))                 # press -> MOUSE_DOWN
        recs.append(self._mouse(5, 2, 0x1, kw._MOUSE_MOVED))   # drag
        recs.append(self._mouse(6, 2, 0x1, kw._MOUSE_MOVED))   # drag (kept)
        self._install(recs)
        got = kw.pump_input(first_timeout=1.0)
        self.assertEqual(got, ["UP"] * 5 + [("MOUSE_DOWN", 4, 2, 0), ("MOUSE_DRAG", 6, 2, 0)])

    def test_key_up_records_are_skipped_inside_the_drain(self):
        recs = [self._key(vk=0x26), self._key(vk=0x26, down=False), self._key(vk=0x28)]
        self._install(recs)
        self.assertEqual(kw.pump_input(first_timeout=1.0), ["UP", "DOWN"])

    def test_drain_waits_are_zero(self):
        # The first read may block (up to first_timeout); every later poll
        # must be a zero-wait so the drain never stalls the frame.
        fake = self._install([self._key(vk=0x26) for _ in range(3)])
        kw.pump_input(first_timeout=0.5)
        # The deadline is computed before the wait, so a millisecond or so
        # may already have elapsed: ~500 ms, not exactly 500.
        self.assertTrue(400 <= fake.waits[0] <= 500, fake.waits)
        self.assertTrue(all(ms == 0 for ms in fake.waits[1:]), fake.waits)

    def test_nothing_queued_returns_empty_list(self):
        self._install([])
        self.assertEqual(kw.pump_input(first_timeout=0.01), [])

    def test_wheel_notches_are_all_delivered(self):
        wheel_up = (120 << 16)
        self._install([self._mouse(4, 2, wheel_up, kw._MOUSE_WHEELED) for _ in range(3)])
        self.assertEqual(kw.pump_input(first_timeout=1.0),
                         [("MOUSE_WHEEL_UP", 4, 2, None)] * 3)

    def test_cap_bounds_one_call(self):
        self._install([self._key(ch="a") for _ in range(100)])
        got = kw.pump_input(first_timeout=1.0)
        self.assertEqual(len(got), kw.PUMP_MAX)

    def test_resize_record_becomes_resize_tuple(self):
        self._install([self._resize(120, 40)])
        # Force the window-size query to fall back to the record's numbers so
        # the assertion does not depend on the terminal running the tests.
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fallback=(80, 24): os.terminal_size(fallback)):
            got = kw.pump_input(first_timeout=1.0)
        self.assertEqual(got, [("RESIZE", 120, 40, None)])

    def test_resize_uses_visible_window_not_scrollback_buffer(self):
        # Legacy conhost reports the buffer (e.g. 9001 rows) in dwSize; the
        # tuple must carry the window rectangle instead.
        self._install([self._resize(120, 9001)])
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fallback=(80, 24): os.terminal_size((120, 30))):
            got = kw.pump_input(first_timeout=1.0)
        self.assertEqual(got, [("RESIZE", 120, 30, None)])

    def test_decode_resize_record_is_pure(self):
        r = self._resize(77, 33)
        self.assertEqual(kw.decode_resize_record(r.Event.WindowBufferSizeEvent),
                         ("RESIZE", 77, 33, None))

    def test_console_read_key_timeout_zero_polls(self):
        # timeout=0 must still consume a queued record (old code returned None
        # as soon as the deadline had passed, which made a drain impossible).
        self._install([self._key(vk=0x26)])
        self.assertEqual(kw.console_read_key(timeout=0), "UP")
        self.assertIsNone(kw.console_read_key(timeout=0))


if __name__ == "__main__":
    unittest.main()

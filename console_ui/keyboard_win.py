"""
keyboard_win.py — Windows console raw mode + key decoding.

Mirrors the public surface of keyboard.py (RawMode context manager,
read_key() and pump_input()) using kernel32 via ctypes instead of
termios/tty/select.

Two backends live here:

* **console** (default) — ReadConsoleInputW. Blocks properly on
  WaitForSingleObject, decodes modifiers from dwControlKeyState, and
  delivers real MOUSE_EVENT records, so Windows gets the same mouse
  tuples as the Unix SGR path: press, release, drag and wheel. This is
  the backend ported from the pre-merge console_ui repo.
* **msvcrt** (fallback) — msvcrt.kbhit()/getwch() with a scan-code table.
  Keyboard only; no mouse. Selected automatically if the console backend
  cannot arm the console, or explicitly with CONUI_WIN_BACKEND=msvcrt.

The console backend reports a dead console handle (ReadConsoleInputW
failing) once as the plain key "EOF", the same event the POSIX decoder
emits for a closed stdin; the msvcrt backend has no way to detect it.

The opt-in switches of keyboard.py (``set_extended_keys``,
``set_keypad_names``, ``set_mod_events``) hold here too; the msvcrt backend
only knows the name of Ctrl+\\, since getwch() carries no modifiers.

All ctypes/msvcrt usage is confined to functions that need it, so this
module (and in particular the pure `decode()` function) can be imported
and unit-tested on any platform.
"""
import _thread
import os
import sys
import time
from collections import deque

# Shared, platform-neutral batching helpers. keyboard.py defines them ABOVE
# its ``if sys.platform == "win32": from .keyboard_win import ...`` line, so
# this import resolves even when keyboard.py is the module being imported
# and is still half-initialised.
from .keyboard import PUMP_MAX, _coalesce_append
from .keyboard import inline_layout, inline_reanchor, inline_restore, inline_rows
from .keyboard import MOD_ALT, MOD_CTRL, MOD_SHIFT, _with_mods
from .keyboard import _extended, _keypad, _mod_events, _mods_held   # the opt-in switches
from .keyboard import ANSWER_HOLD, ANSWER_WAIT, _ANSWER, _BROKEN, _attributes, _esc_grace, _is_part
from .keyboard import _note_answer, _noted, _open
from .keyboard import _outstanding, _sink, _start_sink, _sunk, _too_long
from .keynames import BACKSLASH_BYTE, CTRL_BACKSLASH, control_key, modified
from . import termsize
from . import _lazy

# scan-code table for the \x00 / \xe0 prefixed extended keys returned by
# msvcrt.getwch(); values taken from docs/research/winbackend.py (verified
# against MS docs / smoke-tested locally).
_SCAN = {
    72: "UP", 80: "DOWN", 75: "LEFT", 77: "RIGHT", 71: "HOME", 79: "END",
    73: "PGUP", 81: "PGDN", 82: "INSERT", 83: "DELETE",
    59: "F1", 60: "F2", 61: "F3", 62: "F4", 63: "F5", 64: "F6", 65: "F7",
    66: "F8", 67: "F9", 68: "F10", 133: "F11", 134: "F12",
    # Ctrl+arrow/home/end/pgup/pgdn (0xE0 prefix)
    141: "CTRL_UP", 145: "CTRL_DOWN", 115: "CTRL_LEFT", 116: "CTRL_RIGHT",
    119: "CTRL_HOME", 117: "CTRL_END", 132: "CTRL_PGUP", 118: "CTRL_PGDN",
    15: "BACKTAB",          # Shift+Tab arrives as \x00 + 15
}

STD_IN, STD_OUT = -10, -11
ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_LINE_INPUT = 0x0002
ENABLE_ECHO_INPUT = 0x0004
ENABLE_VT_PROCESSING = 0x0004
DISABLE_NEWLINE_AUTO_RETURN = 0x0008
ERROR_INVALID_HANDLE = 6

# Alternate screen + hidden cursor + clear on enter; undo on exit. Shared by
# both backends (the console delivers mouse records natively, so unlike the
# POSIX ENTER string there is no mouse-tracking request here).
ENTER_SEQ = "\x1b[?1049h\x1b[?25l\x1b[2J"
EXIT_SEQ = "\x1b[0m\x1b[?25h\x1b[?1049l"
# Inline mode (RawMode(inline=N), see keyboard.inline_layout): ENTER_SEQ
# without the alternate screen and the clear; the exit resets the SGR state,
# ends the region (keyboard.inline_restore) and shows the cursor.
ENTER_SEQ_INLINE = "\x1b[?25l"
EXIT_SEQ_INLINE = "\x1b[0m"
INLINE_NO_VT = ("console_ui: inline mode needs a console with virtual terminal "
                "processing; running full screen")


_CSBI = []


def _csbi_type(ctypes, wintypes):
    """CONSOLE_SCREEN_BUFFER_INFO, defined once."""
    if not _CSBI:
        class _COORD(ctypes.Structure):
            _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

        class _RECT(ctypes.Structure):
            _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                        ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

        class _INFO(ctypes.Structure):
            _fields_ = [("dwSize", _COORD), ("dwCursorPosition", _COORD),
                        ("wAttributes", wintypes.WORD), ("srWindow", _RECT),
                        ("dwMaximumWindowSize", _COORD)]
        _CSBI.append(_INFO)
    return _CSBI[0]


def console_cursor():
    """``(row, col, height, buffer_row)`` of the console cursor: row and
    column 1-based inside the visible window (the coordinates VT sequences
    use), the window's height, and the cursor's 0-based row in the screen
    buffer (the coordinates of mouse records). None off Windows or when the
    query fails. The console's own answer to what a CPR query asks."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        info = _csbi_type(ctypes, wintypes)()
        if not k32.GetConsoleScreenBufferInfo(k32.GetStdHandle(STD_OUT), ctypes.byref(info)):
            return None
    except Exception:                                   # noqa: BLE001
        return None
    win = info.srWindow
    cur = info.dwCursorPosition
    return (cur.Y - win.Top + 1, cur.X - win.Left + 1, win.Bottom - win.Top + 1, cur.Y)


def paint_edges(screen):
    """Optional classic console grid attributes, applied after VT output.

    Read back the host's character attributes so we preserve its existing
    flags and palette indexes. This API has only 16 colours, so callers
    explicitly select it. Redirected and unsupported hosts keep ANSI.
    """
    import ctypes
    from ctypes import wintypes
    from .screen import EDGE_TOP, EDGE_LEFT, EDGE_RIGHT, EDGE_BOTTOM

    cells = screen.edge_cells()
    if not cells:
        return
    k32 = ctypes.windll.kernel32
    handle = k32.GetStdHandle(STD_OUT)
    info = _csbi_type(ctypes, wintypes)()
    mode = wintypes.DWORD()
    if not (k32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info))
            and k32.GetConsoleMode(handle, ctypes.byref(mode))):
        return
    rect = info.srWindow
    if (rect.Right - rect.Left + 1, rect.Bottom - rect.Top + 1) != (screen.cols, screen.rows):
        return  # the host resized since this frame
    if not mode.value & 0x10 and not k32.SetConsoleMode(handle, mode.value | 0x10):
        return  # ENABLE_LVB_GRID_WORLDWIDE, restored by RawMode on exit
    flags = ((EDGE_TOP, 0x400), (EDGE_LEFT, 0x800),
             (EDGE_RIGHT, 0x1000), (EDGE_BOTTOM, 0x8000))
    count = wintypes.DWORD()
    coord = info.dwCursorPosition
    # Batch consecutive cells of one row. Never rewrite intervening text.
    pos = 0
    while pos < len(cells):
        start = cells[pos][0]
        y, x = divmod(start, screen.cols)
        end = pos + 1
        while (end < len(cells) and x + end - pos < screen.cols
               and cells[end][0] == start + end - pos):
            end += 1
        n = end - pos
        coord.X, coord.Y = rect.Left + x, rect.Top + y
        attrs = (wintypes.WORD * n)()
        if not k32.ReadConsoleOutputAttribute(handle, attrs, n, coord, ctypes.byref(count)) or count.value != n:
            return
        for j in range(n):
            for bit, native in flags:
                if cells[pos + j][1] & bit:
                    attrs[j] |= native
        if not k32.WriteConsoleOutputAttribute(handle, attrs, n, coord, ctypes.byref(count)):
            return
        pos = end


def _write(seq):
    if seq:
        sys.stdout.write(seq)
        sys.stdout.flush()


class _ScreenModes:
    """What both console RawMode classes write on entry and exit: the
    alternate screen (default), an inline region (``inline=N``) or nothing
    (``plain``). ``vt`` is whether the console took virtual terminal
    processing; inline mode needs it and falls back to full screen with a
    warning without it."""

    inline = 0
    inline_keep = True
    plain = False
    region = None
    height = None
    mouse_offset = 0
    _fallback = False

    def _enter_output(self, vt):
        self.region, self._fallback = None, False
        if self.plain:
            return
        if not self.inline:
            _write(ENTER_SEQ)
            return
        cur = console_cursor() if vt else None
        if not vt or cur is None or not inline_rows(self.inline, cur[2]):
            import warnings
            warnings.warn(INLINE_NO_VT if not vt else
                          "console_ui: no room for an inline region; running full screen",
                          RuntimeWarning, stacklevel=3)
            self._fallback = True
            _write(ENTER_SEQ)
            return
        _write(ENTER_SEQ_INLINE)
        row, col, h, _buf = cur
        seq, top, n = inline_layout(row, col, h, self.inline)
        _write(seq)
        self._set_region(top, n, h)

    def _set_region(self, top, n, height):
        self.region, self.height = (top, n), height
        # After DECSTBM + DECOM the cursor sits on the region's first row:
        # its buffer row is what mouse records count from.
        cur = console_cursor()
        self.mouse_offset = cur[3] if cur is not None else top - 1

    def _exit_output(self):
        if self.plain:
            return
        if self.inline and not self._fallback:
            seq = EXIT_SEQ_INLINE
            if self.region is not None:
                seq += inline_restore(self.region[0], self.region[1], self.inline_keep)
            _write(seq + "\x1b[?25h")
        else:
            _write(EXIT_SEQ)
        self.region = None

    def inline_resize(self, height):
        """The console is now ``height`` rows high: lay the region out
        again (see ``keyboard.inline_reanchor``); the cursor row is asked
        from the console. True when anything was written."""
        if self.region is None or height == self.height:
            return False
        top, n = self.region
        seq, row, n2 = inline_reanchor(top, n, self.height, height, self.inline)
        _write(seq)
        if not n2:
            self.region, self.height, self.mouse_offset = None, height, 0
            return True
        cur = console_cursor()
        seq, top, n = inline_layout(cur[0] if cur is not None else row, 1, height, n2)
        _write(seq)
        self._set_region(top, n, height)
        return True


def decode(first_char, second_char=None):
    """Pure decoding of one (or two) chars from msvcrt.getwch() into the
    normalized key-name / char space used by read_key(). No I/O.

    ``first_char`` is the char just read. ``second_char``, when given, is
    the char that follows it — either the scan-code byte after a \\x00/\\xe0
    prefix, or the low surrogate of a UTF-16 surrogate pair.
    """
    if first_char in ("\x00", "\xe0"):
        if second_char is None:
            return "UNKNOWN"
        return _SCAN.get(ord(second_char), "UNKNOWN")

    o = ord(first_char)

    if 0xD800 <= o <= 0xDBFF:  # high surrogate: join with following low surrogate
        if second_char is not None:
            lo = ord(second_char)
            if 0xDC00 <= lo <= 0xDFFF:
                cp = 0x10000 + (o - 0xD800) * 0x400 + (lo - 0xDC00)
                return chr(cp)
        return "UNKNOWN"

    if o == BACKSLASH_BYTE and _extended[0]:
        return CTRL_BACKSLASH
    return control_key(o) or first_char  # named control byte, else printable


def _get_console_mode(k32, wintypes, ctypes, handle):
    mode = wintypes.DWORD()
    if not k32.GetConsoleMode(handle, ctypes.byref(mode)):
        err = ctypes.get_last_error() or k32.GetLastError()
        raise OSError("stdin/stdout is not a console")
    return mode.value


class MsvcrtRawMode(_ScreenModes):
    """Context manager: raw console input, alternate screen, hidden cursor.

    Keyboard-only fallback backend — see the module docstring."""

    def __init__(self, fd=None, inline=0, inline_keep=True, plain=False):
        # fd is accepted for signature parity with the Unix RawMode; the
        # Windows backend always talks to the console handles directly.
        self.fd = fd
        self.inline = max(0, int(inline or 0))
        self.inline_keep = bool(inline_keep)
        self.plain = bool(plain)
        self._hin = None
        self._hout = None
        self._saved_in = None
        self._saved_out = None

    def __enter__(self):
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        self._k32, self._ctypes, self._wintypes = k32, ctypes, wintypes

        self._hin = k32.GetStdHandle(STD_IN)
        self._hout = k32.GetStdHandle(STD_OUT)

        self._saved_in = _get_console_mode(k32, wintypes, ctypes, self._hin)
        self._saved_out = _get_console_mode(k32, wintypes, ctypes, self._hout)

        new_in = self._saved_in & ~(ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT | ENABLE_PROCESSED_INPUT)
        k32.SetConsoleMode(self._hin, new_in)

        out = self._saved_out | ENABLE_VT_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN
        vt = bool(k32.SetConsoleMode(self._hout, out))
        if not vt:
            # older conhost rejects DISABLE_NEWLINE_AUTO_RETURN; step down to VT-only
            vt = bool(k32.SetConsoleMode(self._hout, self._saved_out | ENABLE_VT_PROCESSING))

        try:
            self._enter_output(vt)
        except BaseException:
            self._restore()          # stdout gone: never leave raw mode armed
            raise
        return self

    def __exit__(self, *exc):
        try:
            self._exit_output()
        finally:
            self._restore()          # SetConsoleMode runs even if the write fails

    def _restore(self):
        if self._saved_in is not None:
            self._k32.SetConsoleMode(self._hin, self._saved_in)
            self._saved_in = None
        if self._saved_out is not None:
            self._k32.SetConsoleMode(self._hout, self._saved_out)
            self._saved_out = None


def msvcrt_read_key(fd=None, timeout=None):
    """Return a normalized key name / char, or None on timeout.

    ``fd`` is accepted for signature parity with the Unix read_key() but is
    unused — Windows reads keys from the console via msvcrt, not a file
    descriptor.
    """
    import msvcrt

    deadline = None if timeout is None else time.monotonic() + timeout
    while not msvcrt.kbhit():
        if deadline is not None and time.monotonic() >= deadline:
            return None
        # The poll step waits on an event ``wake()`` sets, so App.post()
        # cuts the wait short (like a sleep(0.01) otherwise).
        ev = _wake_event()
        if ev.wait(0.01):
            ev.clear()
            return None

    ch = msvcrt.getwch()

    if ch in ("\x00", "\xe0"):
        second = msvcrt.getwch()
        return decode(ch, second)

    if 0xD800 <= ord(ch) <= 0xDBFF:
        second = msvcrt.getwch()
        return decode(ch, second)

    return decode(ch)


# ===========================================================================
# Console backend — ReadConsoleInputW (keyboard + real mouse).
#
# Ported from an earlier keyboard.py Windows branch that had a working
# Windows mouse. Mouse events are re-shaped here into the package's tuple
# format — ("MOUSE_DOWN"|"MOUSE_UP"|"MOUSE_DRAG"|"MOUSE_WHEEL_UP"|
# "MOUSE_WHEEL_DOWN", x, y, btn) — so App._dispatch_mouse needs no platform
# branch. btn follows the SGR convention: 0=left, 1=middle, 2=right.
# WINDOW_BUFFER_SIZE_EVENT records become ("RESIZE", cols, rows, None); the
# App treats that tuple exactly like a POSIX SIGWINCH. Motion with no button
# becomes ("MOUSE_MOVE", x, y, None) only while the hover switch is on.
# ===========================================================================

# Console input mode flags (the console backend needs more than the msvcrt one).
_ENABLE_MOUSE_INPUT = 0x0010
_ENABLE_QUICK_EDIT_MODE = 0x0040     # intercepts clicks for text selection
_ENABLE_EXTENDED_FLAGS = 0x0080      # required to apply the quick-edit change
_ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

# Event types / flags.
_KEY_EVENT = 0x0001
_MOUSE_EVENT = 0x0002
_WINDOW_BUFFER_SIZE_EVENT = 0x0004
_FOCUS_EVENT = 0x0010
_MOUSE_MOVED = 0x0001
_DOUBLE_CLICK = 0x0002
_MOUSE_WHEELED = 0x0004
_MOUSE_HWHEELED = 0x0008
_FROM_LEFT_1ST = 0x0001
_RIGHTMOST = 0x0002
_FROM_LEFT_2ND = 0x0004
_LEFT_CTRL = 0x0008
_RIGHT_CTRL = 0x0004
_LEFT_ALT = 0x0002
_RIGHT_ALT = 0x0001
_SHIFT = 0x0010
_ENHANCED_KEY = 0x0100               # the numeric pad's Enter, not the main one
_WAIT_OBJECT_0 = 0x0000

# Virtual-key codes for keys that carry no character.
_VK = {
    0x26: "UP", 0x28: "DOWN", 0x25: "LEFT", 0x27: "RIGHT",
    0x24: "HOME", 0x23: "END", 0x21: "PGUP", 0x22: "PGDN",
    0x2D: "INSERT", 0x2E: "DELETE",
    0x70: "F1", 0x71: "F2", 0x72: "F3", 0x73: "F4", 0x74: "F5",
    0x75: "F6", 0x76: "F7", 0x77: "F8", 0x78: "F9", 0x79: "F10",
    0x7A: "F11", 0x7B: "F12",
}
_VK_MODIFIERS = {0x10, 0x11, 0x12, 0x14, 0x90, 0x91}  # shift/ctrl/alt/caps/num/scroll
# Numeric-pad keys with a name of their own (``set_keypad_names``); Enter is
# told from the main one by ``_ENHANCED_KEY``.
_VK_KEYPAD = {0x6A: "KP_STAR", 0x6B: "KP_PLUS", 0x6D: "KP_MINUS"}

_console = {}          # lazily built ctypes bindings
# ReadConsoleInputW failed (the console handle is gone): reported once as
# the "EOF" key, like a closed stdin on POSIX — see keyboard.py.
_eof = [False]
_prev_buttons = [0]    # level-triggered button state -> press/release edges
# Hover switch: when on, decode_mouse reports pointer motion with no button
# held as ("MOUSE_MOVE", x, y, None); when off (default) such records are
# dropped exactly as before. Module state because the console backend hands
# us every motion record regardless — unlike POSIX, there is no terminal
# mode to request, so the choice has to live where the records are decoded.
_hover = [False]


def set_hover(flag):
    """Turn MOUSE_MOVE reporting on/off (see ``_hover``). App.run() calls
    this with ``App.hover`` on every start, so the current app's setting
    wins even if an earlier App in the same process chose differently."""
    _hover[0] = bool(flag)


def get_hover():
    """Current state of the hover switch."""
    return _hover[0]


def _define_types(ctypes, wintypes):
    """Build the INPUT_RECORD family of ctypes structures. Pure (no kernel32),
    so tests can construct real records on any platform and feed them through
    a stubbed ReadConsoleInputW."""

    class _COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class _KEY_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("bKeyDown", wintypes.BOOL),
                    ("wRepeatCount", wintypes.WORD),
                    ("wVirtualKeyCode", wintypes.WORD),
                    ("wVirtualScanCode", wintypes.WORD),
                    ("UnicodeChar", ctypes.c_wchar),
                    ("dwControlKeyState", wintypes.DWORD)]

    class _MOUSE_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("dwMousePosition", _COORD),
                    ("dwButtonState", wintypes.DWORD),
                    ("dwControlKeyState", wintypes.DWORD),
                    ("dwEventFlags", wintypes.DWORD)]

    class _WINDOW_BUFFER_SIZE_RECORD(ctypes.Structure):
        _fields_ = [("dwSize", _COORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("KeyEvent", _KEY_EVENT_RECORD),
                    ("MouseEvent", _MOUSE_EVENT_RECORD),
                    ("WindowBufferSizeEvent", _WINDOW_BUFFER_SIZE_RECORD),
                    ("_pad", ctypes.c_byte * 16)]

    class _INPUT_RECORD(ctypes.Structure):
        _fields_ = [("EventType", wintypes.WORD),
                    ("Event", _INPUT_UNION)]

    return {"INPUT_RECORD": _INPUT_RECORD}


def _bind():
    """Build (once) the ctypes structures and prototypes. Returns the binding
    dict, or None on any platform where kernel32 is not reachable."""
    if _console:
        return _console
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:                                    # noqa: BLE001
        return None
    try:
        k32 = ctypes.windll.kernel32
    except Exception:                                    # noqa: BLE001
        return None

    # Explicit signatures: without these, HANDLE return/args are truncated to
    # 32-bit on 64-bit Python and the calls silently misbehave.
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.GetStdHandle.argtypes = [wintypes.DWORD]
    k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    types_ = _define_types(ctypes, wintypes)
    k32.ReadConsoleInputW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(types_["INPUT_RECORD"]),
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]

    _console.update(k32=k32, ctypes=ctypes, wintypes=wintypes, **types_)
    return _console


def _sgr_button(state):
    """Map a Windows dwButtonState to the SGR button number, or None."""
    if state & _FROM_LEFT_1ST:
        return 0
    if state & _FROM_LEFT_2ND:
        return 1
    if state & _RIGHTMOST:
        return 2
    return None


def _mod_bits(cks):
    """``dwControlKeyState`` as ``MOD_SHIFT`` / ``MOD_ALT`` / ``MOD_CTRL``
    bits, the ones the SGR mouse decoder reports."""
    return ((MOD_SHIFT if cks & _SHIFT else 0)
            | (MOD_ALT if cks & (_LEFT_ALT | _RIGHT_ALT) else 0)
            | (MOD_CTRL if cks & (_LEFT_CTRL | _RIGHT_CTRL) else 0))


def decode_mouse(m):
    """Pure-ish decode of one MOUSE_EVENT_RECORD to a conui mouse tuple, or
    None for events that carry no state change worth reporting. With Shift,
    Alt or Ctrl held it is a ``keyboard.MouseEvent``: the same tuple plus
    ``mods``.

    Kept module-level and free of I/O so it can be exercised with a stub
    record in tests on any platform."""
    ev = _mouse_tuple(m)
    if ev is None:
        return None
    return _with_mods(ev, _mod_bits(getattr(m, "dwControlKeyState", 0)))


def _mouse_tuple(m):
    """``decode_mouse`` without the modifiers."""
    x, y = m.dwMousePosition.X, m.dwMousePosition.Y
    flags = m.dwEventFlags
    state = m.dwButtonState

    if flags & _MOUSE_WHEELED:
        import ctypes
        delta = ctypes.c_short((state >> 16) & 0xFFFF).value
        kind = "MOUSE_WHEEL_UP" if delta > 0 else "MOUSE_WHEEL_DOWN"
        return (kind, x, y, None)
    if flags & _MOUSE_HWHEELED:
        return None

    now_btn = _sgr_button(state)
    was_btn = _sgr_button(_prev_buttons[0])
    _prev_buttons[0] = state

    if flags & _MOUSE_MOVED:
        # Motion while a button is held is a drag. Motion with no button is
        # hover: reported only when the switch is on, dropped otherwise.
        if now_btn is not None:
            return ("MOUSE_DRAG", x, y, now_btn)
        return ("MOUSE_MOVE", x, y, None) if _hover[0] else None
    # No move flag => a button state change (or a double-click record).
    if now_btn is not None and was_btn is None:
        return ("MOUSE_DOWN", x, y, now_btn)
    if was_btn is not None and now_btn is None:
        return ("MOUSE_UP", x, y, was_btn)
    if (flags & _DOUBLE_CLICK) and now_btn is not None:
        # conui does its own double-click timing in App; report a plain press
        # and let the app-side logic pair it with the preceding one.
        return ("MOUSE_DOWN", x, y, now_btn)
    return None


def _held_name(vk, ch, ctrl, shift):
    """The name of a character key pressed with Ctrl (``ctrl`` True) or with
    Alt: ``CTRL_BACKSLASH``, ``CTRL_1``, ``ALT_1``, ``ALT_;``. None for any
    other key. Ctrl+Shift+1 is ``CTRL_SHIFT_1`` with the extended keys, else
    ``CTRL_1``. Alt+letter and Ctrl+letter are named by the caller."""
    digit = chr(vk) if 0x30 <= vk <= 0x39 else None
    if ctrl:
        if ch == chr(BACKSLASH_BYTE) or ch == "\\":
            return CTRL_BACKSLASH
        return modified(digit, True, False, shift and _extended[0]) if digit else None
    if 0x60 <= vk <= 0x6F:
        return None                       # Alt+065 on the numeric pad types a character
    if ch and ord(ch) and ch.isprintable() and not ch.isspace():
        return "ALT_" + ch.lower()        # Alt+Shift+1 is ALT_!, as ESC ! reads
    return "ALT_" + digit if digit else None


def decode_key_record(ke):
    """Decode one KEY_EVENT_RECORD to a conui key name / char, or None.

    Ctrl+\\ and Ctrl+digit have a name of their own when the console sends no
    character for them. Where it does send one, and for Alt+digit and
    Alt+punctuation, the character is what applications have always got: the
    name replaces it only with ``keyboard.set_extended_keys(True)``."""
    vk = ke.wVirtualKeyCode
    cks = ke.dwControlKeyState
    ctrl = bool(cks & (_LEFT_CTRL | _RIGHT_CTRL))
    alt = bool(cks & (_LEFT_ALT | _RIGHT_ALT))
    shift = bool(cks & _SHIFT)
    ch = ke.UnicodeChar

    if vk in _VK_MODIFIERS:
        return None
    if vk == 0x1B:
        return "ESCAPE"
    if vk == 0x0D:
        pad = _keypad[0] and cks & _ENHANCED_KEY
        return modified("KP_ENTER" if pad else "ENTER", ctrl, alt, shift)   # as CSI u
    if _keypad[0] and vk in _VK_KEYPAD:
        return modified(_VK_KEYPAD[vk], ctrl, alt, shift)
    if vk == 0x09:
        return "BACKTAB" if shift else "TAB"
    if vk == 0x08:
        return "BACKSPACE"
    if vk in _VK:
        # Same spelling as the POSIX CSI modifier decoder: CTRL_RIGHT,
        # SHIFT_UP, CTRL_SHIFT_RIGHT, SHIFT_F11.
        return modified(_VK[vk], ctrl, alt, shift)

    name = _char_key(ch, ctrl, alt)
    # Ctrl and Alt together are AltGr: a typed character.
    if ctrl != alt and (name is None or _extended[0]):
        return _held_name(vk, ch, ctrl, shift) or name
    return name


def _char_key(ch, ctrl, alt):
    """The key name or character of a record that is no named key, from the
    character the console sent; None when there is none to report."""
    o = ord(ch) if ch else 0
    if o == 0:
        return None
    if o == 3:
        return "CTRL_C"
    if 1 <= o <= 26 and ctrl:
        return "CTRL_" + chr(o + 64)      # Ctrl held: Ctrl+I, not TAB
    if alt and not ctrl and ch.isalpha():
        return "ALT_" + ch.lower()
    name = control_key(o)
    if name is not None:
        return name
    if ch.isprintable():
        return ch
    return None


class ConsoleRawMode(_ScreenModes):
    """Context manager: VT output, mouse delivery, alt screen, hidden cursor.

    ENABLE_VIRTUAL_TERMINAL_INPUT is deliberately NOT set: we want native
    MOUSE_EVENT/KEY_EVENT records from ReadConsoleInputW, not VT-encoded
    input. ENABLE_QUICK_EDIT_MODE must be cleared or conhost's text-selection
    swallows every click, and clearing it requires ENABLE_EXTENDED_FLAGS in
    the same SetConsoleMode call. Clearing PROCESSED_INPUT lets Ctrl+C arrive
    as an ordinary key event.
    """

    def __init__(self, fd=None, inline=0, inline_keep=True, plain=False):
        self.fd = fd            # accepted for parity with the Unix RawMode
        self.inline = max(0, int(inline or 0))
        self.inline_keep = bool(inline_keep)
        # plain (console_ui.prompt): no screen sequences, no mouse records,
        # and quick-edit (select with the mouse) stays as the user had it.
        self.plain = bool(plain)
        self._saved_in = None
        self._saved_out = None

    def __enter__(self):
        b = _bind()
        if b is None:
            raise OSError("kernel32 is not available")
        k32, ctypes, wintypes = b["k32"], b["ctypes"], b["wintypes"]
        self._k32 = k32
        self._hin = k32.GetStdHandle(STD_IN)
        self._hout = k32.GetStdHandle(STD_OUT)

        # Raises OSError("stdin/stdout is not a console") when the process has
        # no console attached — callers catch this and
        # exit with a clear message instead of hanging.
        self._saved_in = _get_console_mode(k32, wintypes, ctypes, self._hin)
        self._saved_out = _get_console_mode(k32, wintypes, ctypes, self._hout)

        new_in = self._saved_in
        if self.plain:
            new_in &= ~(ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT
                        | ENABLE_PROCESSED_INPUT | _ENABLE_MOUSE_INPUT
                        | _ENABLE_VIRTUAL_TERMINAL_INPUT)
        else:
            new_in |= (_ENABLE_MOUSE_INPUT | _ENABLE_EXTENDED_FLAGS)
            new_in &= ~(ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT
                        | ENABLE_PROCESSED_INPUT | _ENABLE_QUICK_EDIT_MODE
                        | _ENABLE_VIRTUAL_TERMINAL_INPUT)
        k32.SetConsoleMode(self._hin, new_in)

        out = self._saved_out | ENABLE_VT_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN
        vt = bool(k32.SetConsoleMode(self._hout, out))
        if not vt:
            # older conhost rejects DISABLE_NEWLINE_AUTO_RETURN; step down
            vt = bool(k32.SetConsoleMode(self._hout, self._saved_out | ENABLE_VT_PROCESSING))

        _prev_buttons[0] = 0
        _mods_held[0] = 0
        _eof[0] = False
        if not self.plain:
            _pending.clear()
            _held.clear()
            _sink[0] = ""
        try:
            self._enter_output(vt)
        except BaseException:
            self._restore()          # stdout gone: never leave raw mode armed
            raise
        return self

    #: An answer of the terminal still outstanding at exit is waited for this
    #: long after the question, so that it does not end up at the prompt.
    LATE_ANSWER_WAIT = 0.3

    def __exit__(self, *exc):
        try:
            while (_attributes[0] is not None and _outstanding()
                   and time.monotonic() < _attributes[0] + self.LATE_ANSWER_WAIT):
                console_read_key(timeout=0.02)
            self._exit_output()
        finally:
            self._restore()          # SetConsoleMode runs even if the write fails

    def _restore(self):
        if self._saved_in is not None:
            self._k32.SetConsoleMode(self._hin, self._saved_in)
            self._saved_in = None
        if self._saved_out is not None:
            self._k32.SetConsoleMode(self._hout, self._saved_out)
            self._saved_out = None


def decode_resize_record(wb):
    """Pure decode of one WINDOW_BUFFER_SIZE_RECORD to ("RESIZE", cols, rows,
    None). ``dwSize`` is the screen *buffer* size — see ``_resize_event`` for
    why the reader does not hand these numbers to the App as-is."""
    return ("RESIZE", wb.dwSize.X, wb.dwSize.Y, None)


def _resize_event(ev):
    """Replace a RESIZE tuple's buffer dimensions with the visible window's.

    Windows Terminal keeps buffer == window, but legacy conhost gives the
    buffer thousands of scrollback rows; resizing the Screen to that would be
    catastrophic. ``termsize.get_terminal_size`` reads the window rectangle
    (``srWindow``), falling back to the record's numbers if the query fails."""
    ts = termsize.get_terminal_size((ev[1], ev[2]))
    return ("RESIZE", ts.columns, ts.lines, None)


def _decode_record(rec):
    """Decode one INPUT_RECORD to an event, or None for records that carry
    nothing to report (key-up, modifier-only, focus, menu, silent motion)."""
    et = rec.EventType
    if et == _MOUSE_EVENT:
        return decode_mouse(rec.Event.MouseEvent)
    if et == _KEY_EVENT:
        ke = rec.Event.KeyEvent
        return decode_key_record(ke) if ke.bKeyDown else None
    if et == _WINDOW_BUFFER_SIZE_EVENT:
        return _resize_event(decode_resize_record(rec.Event.WindowBufferSizeEvent))
    return None


def _mods_event(rec):
    """``("MODS", bits)`` when ``rec`` shows other modifier keys held than
    the last one did, else None. Every key and mouse record carries the
    state, so a release that went to another window (Alt+Tab) is seen at the
    next record; losing the focus counts as letting go."""
    et = rec.EventType
    if et == _KEY_EVENT:
        bits = _mod_bits(rec.Event.KeyEvent.dwControlKeyState)
    elif et == _MOUSE_EVENT:
        bits = _mod_bits(rec.Event.MouseEvent.dwControlKeyState)
    elif et == _FOCUS_EVENT:
        bits = 0
    else:
        return None
    if bits == _mods_held[0]:
        return None
    _mods_held[0] = bits
    return ("MODS", bits)


# ---------------------------------------------------------------------------
# The answers of the terminal (see keyboard.py). The console puts one into the
# input buffer as key records, one character each. While an answer is
# outstanding (and only then) the characters that may be the beginning of one
# are held back in ``_held``; a whole answer is kept by ``_note_answer`` and
# reported to nobody, and when another character shows that it was none, the
# events held back are handed on in their order. What is broken or broke off
# is dropped. An ESC, ESC [ or ESC _ that nothing follows is released after
# ``_esc_grace()`` seconds, an ESC as the Escape key; the entries left in its
# place keep the rest of an answer from being read as typed text.
#
# A console between the program and the terminal (ConPTY) takes a kitty answer
# apart itself: its text is lost, and the ESC \ at its end arrives as the key
# Alt+\, or as the keys the layout needs for that character with the left Alt.
# For KITTY_END_WAIT seconds after the question that key is not typed text.
# ---------------------------------------------------------------------------
KITTY_END_WAIT = 10.0
_held = []                      # [(character, event or None), ...]
_held_at = [0.0, 0.0]           # when the last one came, and the first


def _kitty_end(ch, state):
    """Whether the character ``ch`` of a key press with the control key state
    ``state`` is all that is left of a kitty answer. Then it has come."""
    if (ch != "\\" or not state & _LEFT_ALT or "kitty" not in _open
            or time.monotonic() - _attributes[0] > KITTY_END_WAIT):
        return False
    _open.discard("kitty")
    return True


def _sift(ch, ev):
    """The events to report for the character ``ch`` of a key press that
    decodes to ``ev``, while an answer is outstanding."""
    if _sink[0] and _sunk(ch):
        return []
    text = "".join(c for c, _e in _held) + ch
    if text[0] != "\x1b":
        return [ev] if ev is not None else []
    m = _ANSWER.match(text)
    if m:
        _held.clear()
        _note_answer(m)
        return []
    now = time.monotonic()
    reported = bool(_held) and _held[0][1] is None
    paused = len(_held) > 2 and (now - _held_at[0] > ANSWER_WAIT
                                 or now - _held_at[1] > ANSWER_HOLD)
    out = []
    if not paused and _BROKEN.match(text):
        _held.clear()
        _start_sink(text)
        return out
    if not _is_part(text, reported or paused):
        if len(_held) > 2 and not reported and (paused or text[1] == "_"):
            # An answer that broke off: never typed text. An ESC at its end
            # begins something new.
            last = _held[-1]
            _held.clear()
            if last[0] == "\x1b":
                _held.append(last)
                _held_at[:] = [now, now]
            return _sift(ch, ev)
        out = _release()
        if ch != "\x1b":
            return out + ([ev] if ev is not None else [])
    elif _too_long(text):
        _held.clear()
        _start_sink(text)
        return out
    if not _held:
        _held_at[1] = now
    _held.append((ch, ev))
    _held_at[0] = now
    return out


def _release():
    """The events held back, which are no answer."""
    out = [e for _c, e in _held if e is not None]
    _held.clear()
    return out


def _held_left():
    """Seconds until what is held back has to be released, or None when
    nothing is (an ESC already reported is no event any more), or when it is
    certain to be of an answer: nobody types ESC [ ? at that speed."""
    fresh = sum(e is not None for _c, e in _held)
    if not fresh or len(_held) > 2 and fresh > 1:
        return None
    return max(0.0, _held_at[0] + _esc_grace() - time.monotonic())


def _expire():
    """Release what is held back: nothing followed it in time."""
    said = "".join(c for c, _e in _held)
    first = all(e is not None for _c, e in _held)
    _pending.extend(_release())
    if first and _outstanding():
        _held.extend((c, None) for c in said)


# Records per ReadConsoleInputW call. One array of this many INPUT_RECORDs
# is allocated once per binding (``_recbuf``) instead of a fresh record per
# read; events decoded beyond the one being returned wait in ``_pending``.
READ_BATCH = 64
_recbuf = {}
_pending = deque()


def _records(b):
    """The preallocated INPUT_RECORD array for binding ``b`` as
    ``(array, first_element_byref, count_dword)``. ``first_element_byref``
    is ``byref(arr[0])``: a POINTER(INPUT_RECORD) to the array's start that
    ReadConsoleInputW fills forward through the whole array."""
    if _recbuf.get("owner") is not b["INPUT_RECORD"]:
        ctypes, wintypes = b["ctypes"], b["wintypes"]
        arr = (b["INPUT_RECORD"] * READ_BATCH)()
        first = arr[0]                      # a view onto arr's memory
        _recbuf.clear()
        _recbuf.update(owner=b["INPUT_RECORD"], arr=arr, first=first,
                       ptr=ctypes.byref(first), n=wintypes.DWORD())
        _pending.clear()
    return _recbuf["arr"], _recbuf["ptr"], _recbuf["n"]


# ---------------------------------------------------------------------------
# Wake-up: App.post() from another thread makes a blocked read return.
#
# One auto-reset event per process, created on the first ``arm_wake()`` and
# kept: ``TtyTransport.enter`` arms it, ``exit`` disarms it. It is never
# closed, because a read in another thread (``run_async`` reads in an
# executor) may still be waiting on it when the transport exits, and closing
# a handle a wait is pending on is undefined behaviour. A disarmed event is
# not waited on and ``wake()`` does nothing.
#
# Arming is counted (``_wake_state["users"]``): every ``arm_wake()`` needs
# its ``disarm_wake()``, and the event stays armed until the last one. A
# transport entered while another is (an app run from inside a handler of a
# running app, each with a ``TtyTransport``) therefore does not switch the
# outer one's wake-up off when it exits.
#
# The console read waits on the console input handle and the event together
# (``WaitForMultipleObjects``); the msvcrt fallback polls ``kbhit`` and
# waits on ``_wake_py`` between polls. A read that only polls (timeout 0:
# ``input_pending``, the drain after the first event of a batch) does not
# look at the event at all, so a pending wake stays for the read that
# blocks.
# ---------------------------------------------------------------------------
_WAIT_TIMEOUT = 0x0102
_INFINITE = 0xFFFFFFFF
#: ``wait_input`` results.
WAIT_INPUT, WAIT_TIMEOUT, WAIT_WOKEN = "input", "timeout", "woken"

_wake_api = []                 # [(kernel32, ctypes, wintypes)], private prototypes
_wake_state = {"handle": None, "armed": False, "users": 0}
# Set by wake() until the waiter has seen the event: further wake() calls
# skip the SetEvent (many post() calls in a row cost one system call).
_wake_signalled = [False]
_wake_lock = _thread.allocate_lock()    # what threading.Lock() returns


def _wake_event():
    """The ``threading.Event`` the msvcrt fallback's poll waits on and
    ``wake()`` sets. Created on first use (``import threading`` is a few
    milliseconds); ``setdefault`` keeps one event when two threads ask at
    once."""
    ev = globals().get("_wake_py")
    if ev is None:
        import threading
        ev = globals().setdefault("_wake_py", threading.Event())
    return ev


def _wake_k32():
    """kernel32 with the prototypes the wake-up needs, on a private
    ``WinDLL`` (the shared ``ctypes.windll.kernel32`` keeps whatever other
    code set). None where kernel32 is not reachable."""
    if _wake_api:
        return _wake_api[0]
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:                                    # noqa: BLE001
        return None
    H, D, B = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    k.CreateEventW.restype = H
    k.CreateEventW.argtypes = [ctypes.c_void_p, B, B, wintypes.LPCWSTR]
    k.SetEvent.restype = B
    k.SetEvent.argtypes = [H]
    k.ResetEvent.restype = B
    k.ResetEvent.argtypes = [H]
    k.CloseHandle.restype = B
    k.CloseHandle.argtypes = [H]
    k.WaitForSingleObject.restype = D
    k.WaitForSingleObject.argtypes = [H, D]
    k.WaitForMultipleObjects.restype = D
    k.WaitForMultipleObjects.argtypes = [D, ctypes.POINTER(H), B, D]
    _wake_api.append((k, ctypes, wintypes))
    return _wake_api[0]


def new_event():
    """A new unsignalled auto-reset event handle, or None. Used for the
    wake event; tests use a second one as a console handle that never
    signals."""
    api = _wake_k32()
    if api is None:
        return None
    return api[0].CreateEventW(None, False, False, None) or None


def close_event(handle):
    """Close a handle made by ``new_event`` (not the wake event: see above)."""
    api = _wake_k32()
    if api is not None and handle:
        api[0].CloseHandle(handle)


def arm_wake():
    """Make ``wake()`` work and the console read wait on the wake event.
    Creates the event on first use. Counted: the event stays armed until
    ``disarm_wake()`` was called as often. The first arm clears a signal
    left from before; a further one leaves a pending wake alone (it belongs
    to whoever armed first). Returns True when the wake-up is available
    (and only then counts)."""
    with _wake_lock:
        if _wake_state["handle"] is None:
            _wake_state["handle"] = new_event()
        h = _wake_state["handle"]
        if h is None:
            return False
        if _wake_state["users"] <= 0:
            _wake_state["users"] = 0
            _wake_signalled[0] = False
            _wake_api[0][0].ResetEvent(h)
            _wake_event().clear()
        _wake_state["users"] += 1
        _wake_state["armed"] = True
        return True


def disarm_wake():
    """Undo one ``arm_wake``. After the last one ``wake()`` does nothing
    until the next arm. The event handle is kept (see above).

    While another user is left the event is signalled once: the one that
    just left may have taken a wake meant for the other (they share the
    event), so the other's read returns and it runs what was posted to it.
    A call without a matching arm does nothing."""
    with _wake_lock:
        n = _wake_state["users"] - 1
        if n > 0:
            _wake_state["users"] = n
            h = _wake_state["handle"]
            _wake_event().set()
            _wake_signalled[0] = True
            if h is not None:
                _wake_api[0][0].SetEvent(h)
            return
        _wake_state["users"] = 0
        _wake_state["armed"] = False
        _wake_signalled[0] = False


def wake_armed():
    return _wake_state["armed"]


def wake():
    """Make a read blocked in another thread (console wait or msvcrt poll)
    return now. Thread-safe and cheap: while a signal is pending and the
    reader has not seen it, a further call does nothing."""
    if not _wake_state["armed"]:
        return
    _wake_event().set()
    if _wake_signalled[0]:
        return
    _wake_signalled[0] = True
    h = _wake_state["handle"]
    if h is not None:
        _wake_api[0][0].SetEvent(h)


def wait_input(handle, ms):
    """Wait up to ``ms`` milliseconds (None: no limit) for ``handle`` (the
    console input handle) to be signalled, or for ``wake()``. Returns
    ``WAIT_INPUT``, ``WAIT_WOKEN`` or ``WAIT_TIMEOUT`` (a failed wait counts
    as a timeout). Without an armed wake event it is one
    ``WaitForSingleObject``."""
    api = _wake_k32()
    if api is None:
        return WAIT_TIMEOUT
    k, ctypes, wintypes = api
    t = _INFINITE if ms is None else max(0, min(int(ms), _INFINITE - 1))
    ev = _wake_state["handle"] if _wake_state["armed"] else None
    if ev is None:
        return WAIT_INPUT if k.WaitForSingleObject(handle, t) == _WAIT_OBJECT_0 else WAIT_TIMEOUT
    pair = (wintypes.HANDLE * 2)(handle, ev)
    r = k.WaitForMultipleObjects(2, pair, False, t)
    if r == _WAIT_OBJECT_0:
        return WAIT_INPUT
    if r == _WAIT_OBJECT_0 + 1:
        # The auto-reset event is clear again; a wake() from now on signals
        # anew. What was posted before this point is run by the pass this
        # read returns to.
        _wake_signalled[0] = False
        return WAIT_WOKEN
    return WAIT_TIMEOUT


def console_read_key(fd=None, timeout=None):
    """Blocking-with-timeout read of one console event.

    Returns a key name / char, a mouse tuple, a ("RESIZE", cols, rows, None)
    tuple, "EOF" once when the console handle is gone, or None on timeout.
    ``timeout=0`` polls: it consumes whatever is already queued until one
    reportable event turns up or the queue is empty, and leaves a pending
    ``wake()`` for the next read that waits. Each ReadConsoleInputW
    call fetches up to ``READ_BATCH`` records into one preallocated array;
    events past the first are kept in ``_pending`` for the next call. ``fd``
    is accepted for signature parity with the Unix read_key() and unused."""
    if _pending:
        return _pending.popleft()
    b = _bind()
    if b is None:
        return None
    k32 = b["k32"]

    h = k32.GetStdHandle(STD_IN)
    deadline = None if timeout is None else (time.monotonic() + timeout)
    arr, ptr, n = _records(b)
    while True:
        # Characters held back (see _sift) shorten the wait to their release.
        held = _held_left() if _held else None
        if held == 0.0:
            _expire()
            if _pending:
                return _pending.popleft()
            continue
        if held is not None and timeout != 0:
            end = time.monotonic() + held
            if deadline is None or end < deadline:
                got = wait_input(h, int(held * 1000) + 1)
                if got == WAIT_WOKEN:
                    return None
                if got == WAIT_TIMEOUT:
                    continue
        if _wake_state["armed"] and timeout != 0:
            # Wait on the console and the wake event together: wake() (from
            # App.post in another thread) returns the read empty at once.
            # Not for a poll (timeout 0): taking the event there would lose
            # the wake for the read that blocks next (the event resets when
            # a wait returns for it), and what was posted would run a whole
            # read timeout late.
            remaining = (None if deadline is None
                         else max(0, int((deadline - time.monotonic()) * 1000)))
            if wait_input(h, remaining) != WAIT_INPUT:
                return None                      # timed out, or woken
        elif deadline is not None:
            # A negative remainder polls (wait 0) rather than giving up: a
            # record may be queued even though our budget is spent, and the
            # first record read may turn out to be a key-up we must skip.
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            if k32.WaitForSingleObject(h, remaining) != _WAIT_OBJECT_0:
                return None                      # timed out / nothing queued
        if not k32.ReadConsoleInputW(h, ptr, READ_BATCH, b["ctypes"].byref(n)):
            if _eof[0]:
                return None
            _eof[0] = True
            return "EOF"
        count = n.value
        if count == 0:
            return None
        due, noted = _attributes[0] is not None and _outstanding(), _noted[0]
        for i in range(min(count, READ_BATCH)):
            if _mod_events[0]:
                ev = _mods_event(arr[i])         # before the key it belongs to
                if ev is not None:
                    _pending.append(ev)
            ev = _decode_record(arr[i])
            if due and arr[i].EventType == _KEY_EVENT:
                key = arr[i].Event.KeyEvent
                if key.bKeyDown and key.UnicodeChar not in ("", "\0"):
                    if _kitty_end(key.UnicodeChar, key.dwControlKeyState):
                        continue
                    _pending.extend(_sift(key.UnicodeChar, ev))
                    due = _outstanding() or bool(_held)
                    continue
            if ev is not None:
                _pending.append(ev)
        if _pending:
            return _pending.popleft()
        if _noted[0] != noted:
            return None                 # an answer came: the app looks at it
        # else: nothing reportable in that batch — read the next one


def console_pump_input(fd=None, first_timeout=None):
    """Batched console read: block up to ``first_timeout`` for the first
    event, then drain queued records without blocking (``WaitForSingleObject``
    with a zero wait), up to ``PUMP_MAX`` reads. Consecutive drag events are
    coalesced to the last one; see keyboard.pump_input."""
    first = console_read_key(fd, first_timeout)
    if first is None:
        return []
    events = [first]
    b = _bind()
    k32 = b["k32"]
    h = k32.GetStdHandle(STD_IN)
    reads = 1
    while reads < PUMP_MAX and (_pending or k32.WaitForSingleObject(h, 0) == _WAIT_OBJECT_0):
        ev = console_read_key(fd, 0)
        if ev is None:
            break
        reads += 1
        _coalesce_append(events, ev)
    return events


def msvcrt_pump_input(fd=None, first_timeout=None):
    """Batched keyboard-only read for the msvcrt fallback backend."""
    import msvcrt

    first = msvcrt_read_key(fd, first_timeout)
    if first is None:
        return []
    events = [first]
    while len(events) < PUMP_MAX and msvcrt.kbhit():
        ev = msvcrt_read_key(fd, 0)
        if ev is None:
            break
        _coalesce_append(events, ev)
    return events


# ---------------------------------------------------------------------------
# Backend selection. The console backend is the default because it is the only
# one that delivers mouse events; CONUI_WIN_BACKEND=msvcrt forces the
# keyboard-only fallback, and ConsoleRawMode falling over at __enter__ (no
# console, ancient conhost) degrades to it automatically.
# ---------------------------------------------------------------------------
_FORCE = (os.environ.get("CONUI_WIN_BACKEND") or "").strip().lower()
_use_msvcrt = [_FORCE == "msvcrt"]


class RawMode:
    """Windows RawMode: console backend, falling back to msvcrt.

    ``hover`` mirrors the POSIX ``RawMode(fd, hover)`` signature: entering
    sets the module hover switch (``set_hover``) to it, so code that only
    talks to ``keyboard.RawMode`` gets MOUSE_MOVE events on both platforms
    with the same call. There is no terminal mode to request here — the
    console delivers motion records regardless — so nothing else changes."""

    def __init__(self, fd=None, hover=False, paste=False, kitty=False,
                 inline=0, inline_keep=True, plain=False):
        self.fd = fd
        self.hover = bool(hover)
        # inline=N: draw in N rows under the cursor (keyboard.inline_layout);
        # plain: raw input only, nothing written (console_ui.prompt).
        self.inline = max(0, int(inline or 0))
        self.inline_keep = bool(inline_keep)
        self.plain = bool(plain)
        # Accepted for parity with the POSIX RawMode(paste=, kitty=). The
        # console backend reads native KEY_EVENT records (no VT input), so
        # there is no bracketed-paste or kitty-protocol request to make;
        # pastes arrive as keys and modifiers come from dwControlKeyState.
        self.paste = bool(paste)
        self.kitty = bool(kitty)
        self._inner = None

    def __enter__(self):
        set_hover(self.hover)
        kw = {}
        if self.inline:
            kw["inline"], kw["inline_keep"] = self.inline, self.inline_keep
        if self.plain:
            kw["plain"] = True
        if not _use_msvcrt[0]:
            try:
                self._inner = ConsoleRawMode(self.fd, **kw)
                self._inner.__enter__()
                _raw_on[0] = True
                return self
            except OSError:
                raise                        # genuinely no console — let it out
            except Exception:                # noqa: BLE001  — arm failed, degrade
                _use_msvcrt[0] = True
                self._inner = None
        self._inner = MsvcrtRawMode(self.fd, **kw)
        self._inner.__enter__()
        _raw_on[0] = True
        return self

    # The inline region of the inner backend (see _ScreenModes).
    @property
    def region(self):
        return getattr(self._inner, "region", None)

    @property
    def mouse_offset(self):
        return getattr(self._inner, "mouse_offset", 0)

    def inline_resize(self, height):
        fn = getattr(self._inner, "inline_resize", None)
        return bool(fn(height)) if fn is not None else False

    def __exit__(self, *exc):
        _raw_on[0] = False
        if self._inner is not None:
            return self._inner.__exit__(*exc)
        return None


# True while a RawMode is entered: ``input_pending`` only looks at the
# console then (a test that stands in its own reader never has it set).
_raw_on = [False]


def input_pending(fd=None):
    """True when the next read would return input at once; never blocks.

    Console backend: a decoded event is waiting, or a non-blocking read
    finds one (records that report nothing, a key-up or silent motion, are
    consumed as a read would; a reportable event is kept for the next read).
    msvcrt backend: ``kbhit()``. False while no RawMode is entered."""
    if not _raw_on[0]:
        return False
    if _use_msvcrt[0]:
        try:
            import msvcrt
            return bool(msvcrt.kbhit())
        except Exception:                                # noqa: BLE001
            return False
    if _pending:
        return True
    b = _bind()
    if b is None:
        return False
    k32 = b["k32"]
    if k32.WaitForSingleObject(k32.GetStdHandle(STD_IN), 0) != _WAIT_OBJECT_0:
        return False
    ev = console_read_key(fd, 0)
    if ev is None:
        return False
    _pending.appendleft(ev)
    return True


def read_key(fd=None, timeout=None):
    """Windows read_key: console backend (keys + mouse), or msvcrt (keys)."""
    if _use_msvcrt[0]:
        return msvcrt_read_key(fd, timeout)
    return console_read_key(fd, timeout)


def pump_input(fd=None, first_timeout=None):
    """Windows pump_input: console backend, or the msvcrt fallback."""
    if _use_msvcrt[0]:
        return msvcrt_pump_input(fd, first_timeout)
    return console_pump_input(fd, first_timeout)


def set_console_title(title):
    """Set the console window title with ``SetConsoleTitleW``. Returns True
    on success, False anywhere kernel32 is not reachable (the caller then
    falls back to OSC 2)."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32           # AttributeError off Windows
        return bool(k32.SetConsoleTitleW(str(title)))
    except Exception:  # noqa: BLE001
        return False


# ``shutil`` was imported at the top of this file (see ``_lazy``).
_lazy.install(globals(), {"shutil": ("shutil", None),
                          "threading": ("threading", None),
                          "_wake_py": lambda: _wake_event()})

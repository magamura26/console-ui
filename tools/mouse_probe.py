"""
mouse_probe.py — diagnostic: print the raw key/mouse events read_key() produces.

Run this in your REAL terminal (Windows Terminal recommended):

    python tools/mouse_probe.py

Then:
  * move the mouse, click, drag, and scroll over the window
  * press a few keys (arrows, Enter, letters)
  * press 'q' or Ctrl+C to quit

Each line shows exactly what console_ui's read_key() returned. It shows
whether mouse clicks are parsed at all, and with what coordinates/action.

Expected event shapes:
  ("MOUSE_DOWN"|"MOUSE_UP"|"MOUSE_DRAG", x, y, btn)   btn 0=L 1=M 2=R
  ("MOUSE_WHEEL_UP"|"MOUSE_WHEEL_DOWN", x, y, None)
Coordinates are 0-based cells. If you see MOUSE_DOWN/UP but never MOUSE_DRAG
while holding the button and moving, the terminal is not honouring ?1002h.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import keyboard  # noqa: E402


def _report_console_mode():
    """On Windows, print the stdin console mode before/after RawMode sets it, so
    you can confirm mouse input is enabled and quick-edit is off."""
    if sys.platform != "win32":
        print("(POSIX backend: SGR mouse, ?1002h + ?1006h)\r")
        return
    import ctypes
    k = ctypes.windll.kernel32
    m = ctypes.c_uint32()
    if k.GetConsoleMode(k.GetStdHandle(-10), ctypes.byref(m)):
        v = m.value
        # Want: mouse=True, quickedit=False. vt_input is intentionally False —
        # the Windows backend reads native records, not VT-encoded input.
        print("stdin mode = 0x%04X  mouse=%s quickedit=%s vt_input=%s\r" % (
            v, bool(v & 0x0010), bool(v & 0x0040), bool(v & 0x0200)))
    else:
        print("GetConsoleMode failed (stdin not a real console?)\r")


def main():
    print("mouse_probe: click / drag / scroll / type. 'q' to quit.\r")
    with keyboard.RawMode():
        _report_console_mode()
        # RawMode hides the cursor & switches to the alt screen; we still write
        # plain lines. Use \r\n because we're in raw mode (no auto CR on POSIX).
        row = 0
        while True:
            ev = keyboard.read_key(timeout=1.0)
            if ev is None:
                continue
            sys.stdout.write("event: %r\r\n" % (ev,))
            sys.stdout.flush()
            row += 1
            if ev == "q" or ev == "CTRL_C" or ev == "CTRL_Q":
                break


if __name__ == "__main__":
    main()

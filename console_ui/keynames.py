"""
keynames.py — the one control-byte -> key-name table shared by the POSIX
decoder (keyboard.py) and both Windows backends (keyboard_win.py).

Kept in its own tiny module so each side can import it without a cycle:
keyboard.py imports keyboard_win only on win32, and keyboard_win imports
keyboard, so neither is a safe home for a table the other needs during
import.
"""

# C0 bytes with a name of their own. Everything else in 1..26 is the
# Ctrl+letter it encodes.
_NAMED = {
    3: "CTRL_C",
    8: "BACKSPACE", 127: "BACKSPACE",
    9: "TAB",
    10: "ENTER", 13: "ENTER",
    27: "ESCAPE",
}

CONTROL_KEYS = dict(_NAMED)
for _o in range(1, 27):
    CONTROL_KEYS.setdefault(_o, "CTRL_" + chr(_o + 64))
del _o

# Modifier prefixes in the order they are spelled: "CTRL_ALT_SHIFT_RIGHT".
MOD_ORDER = ("CTRL", "ALT", "SHIFT")


def control_key(o):
    """Key name for the control byte / code point ``o`` (an int), or None
    when ``o`` is not a C0 control with a name (printable, >= 0x80, 0)."""
    return CONTROL_KEYS.get(o)


def modified(name, ctrl=False, alt=False, shift=False):
    """``name`` with the held modifiers prefixed in ``MOD_ORDER``:
    ``modified("RIGHT", ctrl=True, shift=True) == "CTRL_SHIFT_RIGHT"``.
    Shift+Tab is always spelled ``BACKTAB``, never ``SHIFT_TAB``."""
    if name == "TAB" and shift:
        name, shift = "BACKTAB", False
    elif name == "BACKTAB":
        shift = False
    parts = []
    if ctrl:
        parts.append("CTRL")
    if alt:
        parts.append("ALT")
    if shift:
        parts.append("SHIFT")
    parts.append(name)
    return "_".join(parts)

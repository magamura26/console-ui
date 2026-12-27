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

# Ctrl+\, the control byte 0x1c. Not in CONTROL_KEYS: the POSIX decoder has
# always delivered the raw character, and applications bind that; the name is
# used where the key had none, or with ``keyboard.set_extended_keys(True)``.
BACKSLASH_BYTE = 0x1c
CTRL_BACKSLASH = "CTRL_BACKSLASH"

# The numeric-pad keys with a name of their own, and the key each one is
# without it (``keyboard.set_keypad_names`` chooses which is reported).
KEYPAD_KEYS = {"KP_PLUS": "+", "KP_MINUS": "-", "KP_STAR": "*", "KP_ENTER": "ENTER"}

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


def keypad_fallback(name):
    """The key a numeric-pad name stands for when nothing binds it:
    ``"KP_PLUS"`` -> ``"+"``, ``"CTRL_KP_ENTER"`` -> ``"CTRL_ENTER"``. Shift
    is dropped in front of a character (``"SHIFT_KP_PLUS"`` -> ``"+"``).
    None when ``name`` is not a numeric-pad name."""
    if not isinstance(name, str) or "KP_" not in name:
        return None
    held, rest = set(), name
    for mod in MOD_ORDER:
        if rest.startswith(mod + "_"):
            held.add(mod)
            rest = rest[len(mod) + 1:]
    plain = KEYPAD_KEYS.get(rest)
    if plain is None:
        return None
    return modified(plain, "CTRL" in held, "ALT" in held,
                    "SHIFT" in held and len(plain) > 1)

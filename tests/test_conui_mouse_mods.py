"""Mouse events that carry the modifier keys held (SGR mouse reports): the
same 4-tuple as before, plus ``mods`` on a ``keyboard.MouseEvent``."""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard  # noqa: E402


def decode(data):
    buf = bytearray(data)
    ev, n = keyboard._decode(buf)
    return ev


class MouseMods(unittest.TestCase):
    def test_plain_events_are_plain_tuples(self):
        ev = decode(b"\x1b[<0;5;3M")
        self.assertIs(type(ev), tuple)
        self.assertEqual(ev, ("MOUSE_DOWN", 4, 2, 0))

    def test_modifiers_ride_on_the_same_tuple(self):
        for b, mods in ((16, keyboard.MOD_CTRL), (4, keyboard.MOD_SHIFT), (8, keyboard.MOD_ALT),
                        (20, keyboard.MOD_CTRL | keyboard.MOD_SHIFT)):
            ev = decode(b"\x1b[<%d;5;3M" % b)
            self.assertEqual(ev, ("MOUSE_DOWN", 4, 2, 0))
            self.assertEqual(ev.mods, mods)
            kind, x, y, btn = ev                        # unpacks like a plain one
            self.assertEqual((kind, x, y, btn), ("MOUSE_DOWN", 4, 2, 0))
        self.assertEqual(decode(b"\x1b[<16;5;3m"), ("MOUSE_UP", 4, 2, 0))
        self.assertEqual(decode(b"\x1b[<16;5;3m").mods, keyboard.MOD_CTRL)
        self.assertEqual(decode(b"\x1b[<48;5;3M"), ("MOUSE_DRAG", 4, 2, 0))
        self.assertEqual(decode(b"\x1b[<48;5;3M").mods, keyboard.MOD_CTRL)
        wheel = decode(b"\x1b[<80;5;3M")
        self.assertEqual(wheel, ("MOUSE_WHEEL_UP", 4, 2, None))
        self.assertEqual(wheel.mods, keyboard.MOD_CTRL)

    def test_a_plain_event_has_no_mods_attribute_use_getattr(self):
        self.assertEqual(getattr(decode(b"\x1b[<0;5;3M"), "mods", 0), 0)


if __name__ == "__main__":
    unittest.main()

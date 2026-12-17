"""The parts of the bundled themes keep the measured rules.

Every bundled theme sets the parts that the page has to be told apart from:
the menu bar, the status bar, the key row and the table head. The rules,
measured with ``themes.contrast`` on the colours a slot resolves to (the
theme's own value, else the catalogue default):

1. A bar (``menubar``, ``statusbar``, ``hotkeybar``) differs from the page:
   its ``bg`` against ``winBg`` at least ``BAR``.
2. The table head differs from the rows: its ``bg`` against the row colour
   (``table.rowBg``, ``winBg``) at least ``HEAD``, and against the zebra rows
   (``table.altBg``, ``winBg2``) too.
3. Text on a part: ``TEXT`` against the part's ``bg``; a muted, hint or
   dimmed slot ``MUTED``. The open menu label: ``selFg`` on ``selBg`` at least
   ``TEXT``, and its ``selBg`` stands apart from the bar by ``BAR``. The sort
   slot of the table head writes on the table's ``bg`` as well (the titles on
   the frame, ``header="border"``) and reads there too.
4. Every part and slot a theme names is in ``themes.PARTS``, and the roles of
   the four canonical themes are still the pinned ones
   (``test_conui_themes.GOLDEN``).

The rules hold for every slot a theme sets and for every default it leaves.
"""
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

from console_ui import themes                       # noqa: E402
from console_ui.themes import PARTS, THEMES, contrast, part  # noqa: E402
from test_conui_themes import GOLDEN                # noqa: E402

THEME_DIR = os.path.join(REPO, "console_ui", "themes")

BAR, HEAD, TEXT, MUTED = 1.5, 1.25, 4.5, 3.0

BARS = ("menubar", "statusbar", "hotkeybar")

#: part -> {slot: least contrast against the part's bg}: the slots that write
#: text on the part. ``statusbar.fg`` is left out: it colours the blank row
#: and no glyph. ``tableHead.title`` is left out here: it writes on the
#: table's bg, not on the head's (see ``test_sort_and_title_read_on_the_table``).
TEXT_SLOTS = {
    "menubar": {"fg": TEXT, "muted": MUTED, "hint": MUTED},
    "statusbar": {"accent": TEXT, "hint": MUTED, "muted": MUTED},
    "hotkeybar": {"fg": TEXT, "key": TEXT},
    "tableHead": {"fg": TEXT, "sort": TEXT},
}


def _bundled():
    return sorted(f[:-5] for f in os.listdir(THEME_DIR) if f.endswith(".json"))


def _hex(pal, value):
    return pal.get(value, value)


def _slot(pal, name, slot):
    return _hex(pal, part(pal, name, slot))


class TestBundledThemesHaveParts(unittest.TestCase):

    def test_every_theme_sets_the_four_parts_and_no_other(self):
        for key in _bundled():
            with self.subTest(theme=key):
                parts = getattr(THEMES[key], "parts", None)
                self.assertTrue(parts, "no parts")
                self.assertEqual(set(parts), set(TEXT_SLOTS))

    def test_every_part_and_slot_is_in_the_catalogue(self):
        for key in _bundled():
            with open(os.path.join(THEME_DIR, key + ".json"), encoding="utf-8") as f:
                raw = json.load(f)["parts"]
            for name, slots in raw.items():
                with self.subTest(theme=key, part=name):
                    self.assertIn(name, PARTS)
                    self.assertLessEqual(set(slots), set(PARTS[name]))
                    for value in slots.values():
                        self.assertTrue(value in themes.ROLE_KEYS or value.startswith("#"),
                                        value)

    def test_the_roles_stay_as_pinned(self):
        for key, golden in GOLDEN.items():
            with self.subTest(theme=key):
                self.assertEqual(THEMES[key], golden)
        for key in _bundled():
            with self.subTest(theme=key):
                pal = THEMES[key]
                self.assertEqual(set(pal) - {"name"}, themes.ROLE_KEYS)


class TestBarsAndHead(unittest.TestCase):

    def test_bars_differ_from_the_page(self):
        for key in _bundled():
            pal = THEMES[key]
            for name in BARS:
                with self.subTest(theme=key, part=name):
                    self.assertGreaterEqual(
                        contrast(_slot(pal, name, "bg"), pal["winBg"]), BAR)

    def test_the_head_differs_from_the_rows(self):
        for key in _bundled():
            pal = THEMES[key]
            head = _slot(pal, "tableHead", "bg")
            for row in ("rowBg", "altBg"):
                with self.subTest(theme=key, row=row):
                    self.assertGreaterEqual(contrast(head, _slot(pal, "table", row)), HEAD)
            with self.subTest(theme=key, row="winBg"):
                self.assertGreaterEqual(contrast(head, pal["winBg"]), HEAD)


class TestTextReads(unittest.TestCase):

    def test_text_on_each_part(self):
        for key in _bundled():
            pal = THEMES[key]
            for name, slots in TEXT_SLOTS.items():
                bg = _slot(pal, name, "bg")
                for slot, least in slots.items():
                    with self.subTest(theme=key, slot="%s.%s" % (name, slot)):
                        self.assertGreaterEqual(contrast(_slot(pal, name, slot), bg), least)

    def test_the_open_menu_label(self):
        for key in _bundled():
            pal = THEMES[key]
            sel_bg = _slot(pal, "menubar", "selBg")
            with self.subTest(theme=key):
                self.assertGreaterEqual(contrast(_slot(pal, "menubar", "selFg"), sel_bg), TEXT)
                self.assertGreaterEqual(contrast(sel_bg, _slot(pal, "menubar", "bg")), BAR)

    def test_sort_and_title_read_on_the_table(self):
        for key in _bundled():
            pal = THEMES[key]
            ground = _slot(pal, "table", "bg")
            for slot in ("sort", "title"):
                with self.subTest(theme=key, slot=slot):
                    self.assertGreaterEqual(
                        contrast(_slot(pal, "tableHead", slot), ground), TEXT)


if __name__ == "__main__":
    unittest.main()

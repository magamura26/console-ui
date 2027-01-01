"""
The Theme parts page (demo/features/themeparts.py): on entry the four kinds
of box, toast and log line and the choice widgets, with the colours of their
parts and without; in the other view both columns hold the
same widgets, the left one is painted without parts and the right one with
them, and the list whose part is registered follows the theme's parts.
Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n, themes  # noqa: E402
from demo.features import themeparts  # noqa: E402


class ThemePartsTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()

    def open(self, theme="syard", view=1):
        app = demo.build(100, 30, static=True, page="themeparts")
        app.set_theme(theme)
        check.frame(app)
        app.pm.current.tabs.select(view, app)
        return app

    def frame(self, theme):
        return check.frame(self.open(theme))

    def test_the_four_kinds_side_by_side_on_entry(self):
        app = demo.build(100, 30, static=True, page="themeparts")
        frame = check.frame(app)
        for name in ("dialog", "toast", "log"):
            for kind in themes.KINDS:
                with self.subTest(part=name, kind=kind):
                    part = themes.kind_part(name, kind)
                    at = frame.find(part)
                    self.assertIsNotNone(at)
                    slots = themeparts.DEMO_PARTS.get(part, {})
                    if "bg" in slots:
                        self.assertEqual(frame.cell(*at)[2], slots["bg"])
        self.assertEqual({frame.find("dialog." + kind)[1] for kind in themes.KINDS},
                         {frame.find("dialog.info")[1]})
        for name in ("Checkbox", "RadioGroup", "Toggle", "Segmented", "Slider", "SpinBox",
                     "Stepper", "CheckList"):
            self.assertIsNotNone(frame.find(name), name)
        self.assertIsNone(app.overlay)                      # nothing is open

    def test_the_checkbox_takes_the_colours_away(self):
        app = demo.build(100, 30, static=True, page="themeparts")
        app.set_theme("syard")
        frame = check.frame(app)
        at = frame.find("dialog.danger")
        self.assertEqual(frame.cell(*at)[2], themeparts.RED)
        app.pm.current.coloured.checked = False
        frame = check.frame(app)
        self.assertEqual(frame.cell(*at)[2], "winBg")
        self.assertIn("Copy failed", frame.row(at[1] + 1))

    def test_both_columns_are_shown(self):
        frame = self.frame("syard")
        self.assertIsNotNone(frame.find("Without parts"))
        self.assertIsNotNone(frame.find("With parts"))

    def test_the_demo_parts_are_valid_for_the_catalogue(self):
        for name, slots in themeparts.DEMO_PARTS.items():
            for slot, value in slots.items():
                with self.subTest(part=name, slot=slot):
                    self.assertIn(slot, themes.slots_of(name))
                    self.assertTrue(value in themes.ROLE_KEYS or value.startswith("#"), value)

    def test_only_the_right_column_follows_the_parts(self):
        for theme in ("syard", "dracula", "solarized-light"):
            with self.subTest(theme=theme):
                frame = self.frame(theme)
                # The title row of the table: the same text, two columns apart.
                row = next(y for y in range(frame.rows) if frame.row(y).count("Name") == 2)
                first = frame.row(row).index("Name")
                second = frame.row(row).index("Name", first + 1)
                left, right = frame.cell(first, row), frame.cell(second, row)
                self.assertEqual(right[2], "accent")
                self.assertNotEqual(left[2], "accent")

    def focus(self, app, widget):
        for _ in range(40):
            if app.focused() is widget:
                return check.frame(app)
            app._dispatch("TAB")
            check.frame(app)
        self.fail("no focus on %r" % (widget,))

    def test_the_origin_line_follows_the_focus_and_the_column(self):
        app = self.open()
        check.frame(app)
        page = app.pm.current
        (left, _bare), (right, _parts) = page.columns
        frame = self.focus(app, right[2])                 # the "demoSide" list
        line = frame.find("Part demoSide (like list):")
        self.assertIsNotNone(line)
        text = frame.row(line[1])
        self.assertIn("own bg fg selBg selFg", text)
        self.assertIn("from list borderFocus", text)
        self.assertIn("catalogue border match", text)
        frame = self.focus(app, left[1])                  # a list of the left column
        text = frame.row(frame.find("Part list:")[1])
        self.assertIn("catalogue bg fg border borderFocus selBg selFg match", text)
        self.assertNotIn("own", text)

    def test_origin_text_names_every_slot_once(self):
        demo.build(100, 30, static=True, page="themeparts")     # loads the demo's tables
        t = themeparts.with_parts(themes.THEMES["syard"])
        side = themeparts.ListBox(0, 0, ["a"], w=10, h=3)
        side.part = "demoSide"
        text = themeparts.origin_text(side, t)
        for slot in themes.slots_of("demoSide"):
            self.assertEqual(text.split().count(slot), 1, slot)
        for origin in ("theme", "like", "default"):
            slots = [s for s in themes.slots_of("demoSide")
                     if themes.part_origin(t, "demoSide", s)[1] == origin]
            self.assertTrue(slots, origin)
        self.assertEqual(themeparts.origin_text(None, t),
                         i18n.t("demo.themeparts.origin.none"))

    def test_the_origin_keys_are_in_every_language(self):
        demo.build(100, 30, static=True, page="themeparts")
        keys = tuple("kind." + kind for kind in themes.KINDS) + tuple(
            "say." + kind for kind in themes.KINDS) + tuple(
            "state." + head for head in themeparts.ChoiceStates.HEADS) + (
                "view.kinds", "view.columns", "coloured", "note", "log", "choice",
                "origin.line", "origin.none", "origin.registered", "origin.own", "origin.like",
                "origin.catalogue", "save", "save.name", "save.done", "save.nofolder",
                "save.bundled", "save.failed", "builder")
        for code in ("en", "hu", "de", "es", "fr"):
            i18n.set(code)
            for key in keys:
                with self.subTest(lang=code, key=key):
                    full = "demo.themeparts." + key
                    self.assertNotEqual(i18n.t(full), full)

    def test_the_stripped_palette_has_no_parts(self):
        t = themes.THEMES["syard"]
        self.assertIsNone(themeparts.bare(t).parts)
        merged = themeparts.with_parts(t).parts
        self.assertEqual(merged["button"]["bg"], "accent")
        self.assertIn("menubar", merged)


if __name__ == "__main__":
    unittest.main()

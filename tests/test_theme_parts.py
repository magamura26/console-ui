"""Theme parts (console_ui.themes): the optional ``"parts"`` object of a theme
file, the catalogue ``PARTS``, ``part()`` with its three resolution steps,
``register_part``, the fade palette and the ``part`` attribute of a widget."""
import json
import os
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import intro, themes, widgets           # noqa: E402

NAME_OK = __import__("re").compile(r"^[a-z][A-Za-z0-9]*$")
PART_OK = __import__("re").compile(r"^[a-z][A-Za-z0-9]*(\.[a-z][A-Za-z0-9]*)?$")


def _write_theme(directory, name, base="syard", **extra):
    data = dict(themes.THEMES[base])
    data["name"] = name
    data.update(extra)
    path = os.path.join(directory, name + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


def _every_slot():
    for name, slots in themes.PARTS.items():
        for slot in slots:
            yield name, slot


class _Registered(unittest.TestCase):
    """Forgets the parts a test registered."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        before = dict(themes._REGISTERED)

        def restore():
            themes._REGISTERED.clear()
            themes._REGISTERED.update(before)
        self.addCleanup(restore)


class TestCatalogue(unittest.TestCase):
    def test_every_default_is_a_role_name_but_one(self):
        literal = {}
        for name, slot in _every_slot():
            if themes.PARTS[name][slot] not in themes.ROLE_KEYS:
                literal[name, slot] = themes.PARTS[name][slot]
        self.assertEqual(literal, {("button", "dangerFg"): "#ffffff"})

    def test_names_follow_the_name_rule(self):
        for name, slot in _every_slot():
            with self.subTest(part=name, slot=slot):
                self.assertRegex(name, PART_OK)
                self.assertRegex(slot, NAME_OK)

    def test_no_part_for_the_desktop(self):
        for name, slot in _every_slot():
            with self.subTest(part=name, slot=slot):
                self.assertNotIn(themes.PARTS[name][slot], ("desktopBg", "desktopFg"))
        self.assertNotIn("desktop", themes.PARTS)

    def test_the_parts_the_plan_names_are_there(self):
        for name in ("menubar", "menu", "statusbar", "hotkeybar", "dialog",
                     "tooltip", "toast", "window", "taskbar", "tableHead",
                     "table", "list", "tree", "tabs", "panel", "input",
                     "button", "scrollbar", "log", "viewer"):
            with self.subTest(part=name):
                self.assertIn(name, themes.PARTS)
                self.assertIn(name, themes.part_names())

    def test_slots_of_a_catalogue_part(self):
        for name, slots in themes.PARTS.items():
            with self.subTest(part=name):
                self.assertEqual(themes.slots_of(name), list(slots))

    def test_slots_of_an_unknown_part_is_a_key_error(self):
        with self.assertRaises(KeyError):
            themes.slots_of("noSuchPart")

    def test_role_keys_still_has_35_roles(self):
        self.assertEqual(len(themes.ROLE_KEYS), 35)


class TestWithoutParts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_a_file_without_parts_is_a_plain_dict(self):
        p = themes.load_theme(_write_theme(self.dir.name, "plain"))
        self.assertIs(type(p), dict)
        self.assertEqual(len(p), 36)

    def test_every_slot_is_its_default(self):
        p = themes.load_theme(_write_theme(self.dir.name, "plain"))
        for name, slot in _every_slot():
            with self.subTest(part=name, slot=slot):
                self.assertEqual(themes.part(p, name, slot), themes.PARTS[name][slot])

    def test_every_slot_a_bundled_theme_leaves_gives_the_default(self):
        for key in themes.THEMES:
            pal = themes.THEMES[key]
            own = getattr(pal, "parts", None) or {}
            for name, slot in _every_slot():
                if slot in own.get(name, {}):
                    continue
                with self.subTest(theme=key, part=name, slot=slot):
                    self.assertEqual(themes.part(pal, name, slot),
                                     themes.PARTS[name][slot])

    def test_no_palette_at_all_gives_the_defaults(self):
        for name, slot in _every_slot():
            self.assertEqual(themes.part(None, name, slot), themes.PARTS[name][slot])

    def test_a_file_with_syntax_only_has_no_parts(self):
        p = themes.load_theme(_write_theme(self.dir.name, "syn", syntax={"keyword": "#00ff00"}))
        self.assertIsInstance(p, themes.Palette)
        self.assertIsNone(p.parts)
        self.assertEqual(p.syntax, {"keyword": "#00ff00"})

    def test_validate_all_still_passes(self):
        keys = themes.validate_all()
        self.assertEqual(keys, list(themes.THEMES))

    def test_a_new_palette_has_both_attributes(self):
        p = themes.Palette(themes.THEMES["syard"])
        self.assertIsNone(p.parts)
        self.assertIsNone(p.syntax)
        self.assertEqual(p, themes.THEMES["syard"])


class TestWithParts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def load(self, parts, **extra):
        return themes.load_theme(_write_theme(self.dir.name, "mine", parts=parts, **extra))

    def test_parts_are_kept_out_of_the_palette(self):
        p = self.load({"menubar": {"bg": "accent", "fg": "accentFg"},
                       "hotkeybar": {"bg": "#101014"}})
        self.assertIsInstance(p, themes.Palette)
        self.assertEqual(len(p), 36)
        self.assertEqual(set(p) - {"name"}, themes.ROLE_KEYS)
        self.assertNotIn("parts", p)
        self.assertIsNone(p.syntax)
        self.assertEqual(p.parts, {"menubar": {"bg": "accent", "fg": "accentFg"},
                                   "hotkeybar": {"bg": "#101014"}})
        plain = dict(p)
        self.assertEqual(p, plain)
        self.assertEqual(plain, p)
        self.assertEqual(json.loads(json.dumps(p)), plain)

    def test_parts_and_syntax_together(self):
        p = self.load({"menu": {"bg": "btnBg"}}, syntax={"string": "danger"})
        self.assertEqual(p.parts, {"menu": {"bg": "btnBg"}})
        self.assertEqual(p.syntax, {"string": "danger"})

    def test_a_role_value_and_a_hex_value(self):
        p = self.load({"menubar": {"bg": "accent", "fg": "#ABC"},
                       "tableHead": {"bg": "#A0B1C2"}})
        self.assertEqual(themes.part(p, "menubar", "bg"), "accent")
        self.assertEqual(themes.part(p, "menubar", "fg"), "#aabbcc")
        self.assertEqual(themes.part(p, "tableHead", "bg"), "#a0b1c2")
        # a slot the theme does not set keeps its default
        self.assertEqual(themes.part(p, "menubar", "selBg"), "selBg")
        self.assertEqual(themes.part(p, "tableHead", "fg"), "label")
        self.assertEqual(themes.part(p, "table", "bg"), "winBg2")

    def test_an_empty_part_gives_the_defaults(self):
        p = self.load({"menubar": {}})
        self.assertEqual(p.parts, {"menubar": {}})
        self.assertEqual(themes.part(p, "menubar", "bg"), "winBg2")

    def test_bad_values_name_the_file_the_part_and_the_slot(self):
        for bad in ("red", "#12345", "#ggg", "text2", "name", "", 5, None, ["#fff"], {"r": 1}):
            with self.subTest(value=bad):
                path = _write_theme(self.dir.name, "bad", parts={"menubar": {"bg": bad}})
                with self.assertRaises(ValueError) as cm:
                    themes.load_theme(path)
                msg = str(cm.exception)
                self.assertIn("bad.json", msg)
                self.assertIn("menubar", msg)
                self.assertIn("bg", msg)

    def test_a_slot_a_known_part_does_not_have(self):
        path = _write_theme(self.dir.name, "bad", parts={"menubar": {"bgg": "accent"}})
        with self.assertRaises(ValueError) as cm:
            themes.load_theme(path)
        msg = str(cm.exception)
        self.assertIn("bad.json", msg)
        self.assertIn("menubar", msg)
        self.assertIn("bgg", msg)

    def test_bad_part_names(self):
        for bad in ("Menubar", "menu-bar", "menu_bar", "1menu", ""):
            with self.subTest(name=bad):
                path = _write_theme(self.dir.name, "bad", parts={bad: {"bg": "accent"}})
                with self.assertRaises(ValueError) as cm:
                    themes.load_theme(path)
                self.assertIn("bad.json", str(cm.exception))
                self.assertIn(repr(bad), str(cm.exception))

    def test_bad_slot_names(self):
        for bad in ("Bg", "b g", "bg-2", ""):
            with self.subTest(slot=bad):
                path = _write_theme(self.dir.name, "bad", parts={"ownPart": {bad: "accent"}})
                with self.assertRaises(ValueError) as cm:
                    themes.load_theme(path)
                self.assertIn("bad.json", str(cm.exception))
                self.assertIn(repr(bad), str(cm.exception))

    def test_parts_must_be_objects(self):
        for bad in (["menubar"], "menubar", 3, {"menubar": ["bg"]}, {"menubar": "accent"}):
            with self.subTest(parts=bad):
                path = _write_theme(self.dir.name, "bad", parts=bad)
                with self.assertRaises(ValueError) as cm:
                    themes.load_theme(path)
                self.assertIn("bad.json", str(cm.exception))

    def test_an_unknown_part_is_kept(self):
        # A name no application registers: "sidebar" is one that some do.
        p = self.load({"zzUnknown": {"bg": "#123", "anything": "accent"}})
        self.assertEqual(p.parts, {"zzUnknown": {"bg": "#112233", "anything": "accent"}})
        with self.assertRaises(KeyError):          # not registered: no slots known
            themes.part(p, "zzUnknown", "bg")

    def test_extra_palette_keys_are_still_rejected(self):
        path = _write_theme(self.dir.name, "bad", parts={}, menubarBg="#ffffff")
        with self.assertRaises(ValueError):
            themes.load_theme(path)

    def test_check_parts_directly(self):
        self.assertEqual(themes.check_parts("x.json", {"menu": {"bg": "#FFF"}}),
                         {"menu": {"bg": "#ffffff"}})
        with self.assertRaises(ValueError):
            themes.check_parts("x.json", {"menu": {"bg": "nope"}})

    def test_user_theme_dir_loads_it(self):
        _write_theme(self.dir.name, "mine", parts={"statusbar": {"bg": "border"}})
        tm = themes.ThemeMap(user=self.dir.name)
        self.assertEqual(themes.part(tm["mine"], "statusbar", "bg"), "border")
        self.assertEqual(themes.part(tm["syard"], "statusbar", "bg"),
                         themes.part(themes.THEMES["syard"], "statusbar", "bg"))


class TestUnknownLookups(unittest.TestCase):
    def test_an_unknown_part_is_a_key_error(self):
        with self.assertRaises(KeyError):
            themes.part(themes.THEMES["syard"], "noSuchPart", "bg")

    def test_an_unknown_slot_is_a_key_error(self):
        with self.assertRaises(KeyError):
            themes.part(themes.THEMES["syard"], "menubar", "noSuchSlot")

    def test_no_part_name_is_a_key_error(self):
        with self.assertRaises(KeyError):
            themes.part(themes.THEMES["syard"], None, "bg")


class TestRegisterPart(_Registered):
    def palette(self, parts):
        p = themes.Palette(themes.THEMES["syard"])
        p.parts = themes.check_parts("test", parts)
        return p

    def test_three_steps(self):
        themes.register_part("zzSidebar", like="list")
        plain = themes.THEMES["syard"]
        # 3. the catalogue default of the like part
        self.assertEqual(themes.part(plain, "zzSidebar", "bg"), "winBg2")
        self.assertEqual(themes._resolve(plain, "zzSidebar", "bg"), ("winBg2", "default"))
        # 2. the theme's value of the like part
        p = self.palette({"list": {"bg": "#202020"}})
        self.assertEqual(themes.part(p, "zzSidebar", "bg"), "#202020")
        self.assertEqual(themes._resolve(p, "zzSidebar", "bg"), ("#202020", "like"))
        self.assertEqual(themes.part(p, "list", "bg"), "#202020")
        # 1. the theme's own value of the part
        p = self.palette({"list": {"bg": "#202020"}, "zzSidebar": {"bg": "accent"}})
        self.assertEqual(themes.part(p, "zzSidebar", "bg"), "accent")
        self.assertEqual(themes._resolve(p, "zzSidebar", "bg"), ("accent", "theme"))
        self.assertEqual(themes.part(p, "list", "bg"), "#202020")
        # a slot the theme sets for neither: the default
        self.assertEqual(themes.part(p, "zzSidebar", "selBg"), "selBg")

    def test_own_slots_and_like(self):
        themes.register_part("zzNav", {"bg": "winBg", "glow": "#ABC"}, like="list")
        self.assertEqual(themes.slots_of("zzNav"), list(themes.PARTS["list"]) + ["glow"])
        plain = themes.THEMES["syard"]
        self.assertEqual(themes.part(plain, "zzNav", "bg"), "winBg")      # own default
        self.assertEqual(themes.part(plain, "zzNav", "fg"), "text")       # like's default
        self.assertEqual(themes.part(plain, "zzNav", "glow"), "#aabbcc")
        p = self.palette({"list": {"bg": "#303030"}})
        self.assertEqual(themes.part(p, "zzNav", "bg"), "#303030")        # the like step first
        with self.assertRaises(KeyError):
            themes.part(plain, "zzNav", "nope")

    def test_without_like(self):
        themes.register_part("zzHead", {"bg": "winBg", "fg": "text"})
        self.assertEqual(themes.slots_of("zzHead"), ["bg", "fg"])
        self.assertEqual(themes.part(themes.THEMES["syard"], "zzHead", "fg"), "text")
        p = self.palette({"zzHead": {"fg": "#fff"}})
        self.assertEqual(themes.part(p, "zzHead", "fg"), "#ffffff")
        self.assertEqual(themes.part(p, "zzHead", "bg"), "winBg")
        with self.assertRaises(KeyError):
            themes.part(p, "zzHead", "selBg")

    def test_registered_names_follow_the_catalogue(self):
        themes.register_part("zzOne", like="list")
        themes.register_part("zzTwo", {"bg": "winBg"})
        names = themes.part_names()
        self.assertEqual(names[:len(themes.PARTS)], list(themes.PARTS))
        self.assertEqual(names[len(themes.PARTS):][-2:], ["zzOne", "zzTwo"])
        self.assertNotIn("zzOne", themes.PARTS)

    def test_same_content_twice_is_fine(self):
        themes.register_part("zzSide", {"bg": "winBg"}, like="list")
        themes.register_part("zzSide", {"bg": "winBg"}, like="list")
        themes.register_part("zzSide", {"bg": "winBg"}, like="list")
        self.assertEqual(themes.part_names().count("zzSide"), 1)

    def test_other_content_is_refused(self):
        themes.register_part("zzSide", like="list")
        with self.assertRaises(ValueError):
            themes.register_part("zzSide", like="tree")
        with self.assertRaises(ValueError):
            themes.register_part("zzSide", {"bg": "winBg"}, like="list")

    def test_bad_registrations(self):
        cases = [
            (("menubar",), {"like": "list"}),           # a catalogue name
            (("zzBad",), {"like": "nothing"}),          # like is not in the catalogue
            (("zzBad",), {}),                           # no slots, no like
            (("zzBad", {"bg": "nope"}), {}),            # a bad default
            (("zzBad", {"b g": "winBg"}), {}),          # a bad slot name
            (("zz-bad", {"bg": "winBg"}), {}),          # a bad part name
            ((None, {"bg": "winBg"}), {}),
        ]
        for args, kw in cases:
            with self.subTest(args=args, kw=kw):
                with self.assertRaises(ValueError):
                    themes.register_part(*args, **kw)
        self.assertNotIn("zzBad", themes.part_names())

    def test_a_theme_file_for_a_registered_part(self):
        themes.register_part("zzSidebar", like="list")
        path = _write_theme(self.dir.name, "mine",
                            parts={"zzSidebar": {"bg": "#111111"}, "list": {"fg": "accent"}})
        p = themes.load_theme(path)
        self.assertEqual(themes.part(p, "zzSidebar", "bg"), "#111111")
        self.assertEqual(themes.part(p, "zzSidebar", "fg"), "accent")
        self.assertEqual(themes.part(p, "list", "bg"), "winBg2")


class TestFadePalette(unittest.TestCase):
    def test_same_answers_during_a_fade(self):
        p = themes.Palette(themes.THEMES["syard"])
        p.parts = themes.check_parts("test", {
            "menubar": {"bg": "accent", "fg": "#123456"}, "tableHead": {"bg": "border"}})
        p.syntax = {"keyword": "#00ff00"}
        for t in (0.0, 0.5, 1.0):
            fade = intro.FadePalette(p, "#000000", t)
            with self.subTest(t=t):
                self.assertIs(fade.parts, p.parts)
                self.assertIs(fade.syntax, p.syntax)
                for name, slot in _every_slot():
                    self.assertEqual(themes.part(fade, name, slot), themes.part(p, name, slot))

    def test_the_fade_blends_what_the_part_names(self):
        p = themes.Palette(themes.THEMES["syard"])
        p.parts = {"menubar": {"bg": "#ffffff"}}
        fade = intro.FadePalette(p, "#000000", 0.5)
        role = themes.part(fade, "menubar", "bg")
        self.assertEqual(fade.get(role), "#808080")
        self.assertEqual(intro.FadePalette(p, "#000000", 1.0).get(role), "#ffffff")

    def test_a_plain_palette_has_neither(self):
        fade = intro.FadePalette(dict(themes.THEMES["syard"]), "#000000", 0.3)
        self.assertIsNone(fade.parts)
        self.assertIsNone(fade.syntax)
        self.assertEqual(themes.part(fade, "menubar", "bg"), "winBg2")


class _Listy(widgets.Widget):
    PART = "list"


class TestWidgetPart(_Registered):
    def test_the_base_class_has_none(self):
        w = widgets.Widget(0, 0)
        self.assertIsNone(widgets.Widget.PART)
        self.assertIsNone(w.part)
        with self.assertRaises(KeyError):
            w._part(themes.THEMES["syard"], "bg")

    def test_every_registered_kind_starts_without_a_part(self):
        for kind, cls in widgets.REGISTRY.items():
            with self.subTest(kind=kind):
                self.assertIsNone(cls.part)
        w = widgets.ListBox(0, 0, ["a"])
        self.assertIsNone(w.part)
        # The class default, not an instance attribute: the recorded key
        # traces (tests/golden) hold every widget's own attributes.
        self.assertNotIn("part", vars(w))
        w.part = "list"
        self.assertEqual(vars(w)["part"], "list")

    def test_the_class_part_and_the_instance_part(self):
        themes.register_part("zzSidebar", like="list")
        p = themes.Palette(themes.THEMES["syard"])
        p.parts = {"zzSidebar": {"bg": "#010203"}, "list": {"fg": "#0a0b0c"}}
        plain, side = _Listy(0, 0), _Listy(0, 0)
        side.part = "zzSidebar"
        self.assertEqual(plain._part(p, "bg"), "winBg2")
        self.assertEqual(side._part(p, "bg"), "#010203")
        self.assertEqual(plain._part(p, "fg"), "#0a0b0c")
        self.assertEqual(side._part(p, "fg"), "#0a0b0c")
        side.part = None
        self.assertEqual(side._part(p, "bg"), "winBg2")

    def test_a_spec_carries_the_part(self):
        themes.register_part("zzSidebar", like="list")
        w = widgets.Widget.from_spec({"kind": "listbox", "x": 0, "y": 0,
                                      "items": ["a", "b"], "part": "zzSidebar"})
        self.assertIsInstance(w, widgets.ListBox)
        self.assertEqual(w.part, "zzSidebar")
        d = w.to_spec()
        self.assertEqual(d["part"], "zzSidebar")
        self.assertEqual(widgets.Widget.from_spec(d).to_spec(), d)

    def test_a_widget_without_a_part_writes_none(self):
        self.assertNotIn("part", widgets.ListBox(0, 0, ["a"]).to_spec())
        self.assertNotIn("part", widgets.Button(0, 0, "&Go").to_spec())

    def test_the_part_type_is_documented(self):
        self.assertIn('``"part"``', widgets.Widget.__doc__)


class TestGuideTable(unittest.TestCase):
    """The table of parts in the guide is the catalogue, generated."""

    def test_the_guide_table_is_the_catalogue(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "theme_parts_table", os.path.join(REPO, "tools", "theme_parts_table.py"))
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        with open(tool.PAGE, encoding="utf-8") as f:
            text = f.read().replace("\r\n", "\n")
        held = tool.page_table(text)
        self.assertIsNotNone(held, "markers missing in the guide page")
        self.assertEqual(
            held, tool.parts_table(),
            "run: python tools/theme_parts_table.py --write")
        for name in themes.PARTS:
            self.assertIn("| `%s` |" % name, held)


if __name__ == "__main__":
    unittest.main()

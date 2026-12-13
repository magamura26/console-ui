"""
Headless tests for the console_ui JSON theme loader (Phase 5 migration:
themes.py:7-77 dicts -> conui/console_ui/themes/*.json + a validating loader).

IMPORTANT: import ONLY console_ui.themes / console_ui.menus, never
console_ui.app or console_ui.keyboard directly (those pull in the Unix-only
termios/tty at module scope). Stub termios/tty first, same pattern as
test_conui_forms.py / test_conui_widgets.py, so this imports on native
Windows too.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import themes
from console_ui.menus import theme_menu

THEMES_DIR = Path(themes.__file__).parent / "themes"

# Golden copies of the pre-migration dicts (conui/console_ui/themes.py:7-77
# before the Phase 5 rewrite), pinned here for a round-trip equality check.
# Delete this block (and the tests that use it) if the migration is ever
# fully retired and the golden copy is no longer useful.
GOLDEN = {
    "syard": {
        "name": "Syard Dark",
        "desktopBg": "#000000", "desktopFg": "#1c1c22",
        "winBg": "#16161a", "winBg2": "#1e1e22",
        "border": "#2a2a30", "borderStrong": "#3a3a42", "borderFocus": "#87ce00",
        "title": "#f0f0f0", "titleBarActiveFg": "#0a0a0c",
        "text": "#f0f0f0", "textDim": "#c0c0c0", "textMuted": "#6a6a6a",
        "label": "#909090",
        "accent": "#87ce00", "accentFg": "#0a0a0c", "link": "#5cbcb8",
        "selBg": "#87ce00", "selFg": "#0a0a0c", "disabled": "#484848",
        "shadow": "#040404",
        "inputBg": "#0a0a0c", "inputFg": "#f0f0f0",
        "btnBg": "#26262c", "btnFg": "#f0f0f0", "btnFocusBg": "#87ce00", "btnFocusFg": "#0a0a0c",
        "success": "#5aab6a", "warning": "#c8a040", "danger": "#b85050", "info": "#5b8cb8",
        "secondary": "#9878b8",
        "troughBg": "#0a0a0c", "thumb": "#3a3a42", "thumbFocus": "#87ce00", "hotkey": "#c8a040",
    },
    "turbovision": {
        "name": "TurboVision",
        "desktopBg": "#0000a8", "desktopFg": "#5454fc",
        "winBg": "#a8a8a8", "winBg2": "#a8a8a8",
        "border": "#000000", "borderStrong": "#000000", "borderFocus": "#fcfc54",
        "title": "#000000", "titleBarActiveFg": "#000000",
        "text": "#000000", "textDim": "#0000a8", "textMuted": "#545454",
        "label": "#000000",
        "accent": "#0000a8", "accentFg": "#fcfcfc", "link": "#0000a8",
        "selBg": "#00a8a8", "selFg": "#000000", "disabled": "#545454",
        "shadow": "#000000",
        "inputBg": "#fcfcfc", "inputFg": "#000000",
        "btnBg": "#00a800", "btnFg": "#000000", "btnFocusBg": "#54fc54", "btnFocusFg": "#000000",
        "success": "#00a800", "warning": "#a85400", "danger": "#a80000", "info": "#0000a8",
        "secondary": "#a800a8",
        "troughBg": "#545454", "thumb": "#fcfcfc", "thumbFocus": "#fcfc54", "hotkey": "#a80000",
    },
    "amber": {
        "name": "Amber Phosphor",
        "desktopBg": "#0a0600", "desktopFg": "#2a1c00",
        "winBg": "#120c00", "winBg2": "#1a1200",
        "border": "#5a3c00", "borderStrong": "#7a5400", "borderFocus": "#ffb000",
        "title": "#ffb000", "titleBarActiveFg": "#0a0600",
        "text": "#ffb000", "textDim": "#c08400", "textMuted": "#6a4800",
        "label": "#a06c00",
        "accent": "#ffb000", "accentFg": "#0a0600", "link": "#ffd070",
        "selBg": "#ffb000", "selFg": "#0a0600", "disabled": "#5a3c00",
        "shadow": "#000000",
        "inputBg": "#000000", "inputFg": "#ffb000",
        "btnBg": "#3a2800", "btnFg": "#ffb000", "btnFocusBg": "#ffb000", "btnFocusFg": "#0a0600",
        "success": "#ffd000", "warning": "#ff8c00", "danger": "#ff5a00", "info": "#ffc060",
        "secondary": "#ffa040",
        "troughBg": "#000000", "thumb": "#5a3c00", "thumbFocus": "#ffb000", "hotkey": "#ffd070",
    },
    "green": {
        "name": "Green Phosphor",
        "desktopBg": "#000800", "desktopFg": "#002800",
        "winBg": "#001200", "winBg2": "#001a00",
        "border": "#005000", "borderStrong": "#007000", "borderFocus": "#33ff66",
        "title": "#33ff66", "titleBarActiveFg": "#000800",
        "text": "#2af04f", "textDim": "#11a838", "textMuted": "#0a6020",
        "label": "#0e8a2e",
        "accent": "#33ff66", "accentFg": "#000800", "link": "#7affaa",
        "selBg": "#33ff66", "selFg": "#000800", "disabled": "#0a5018",
        "shadow": "#000000",
        "inputBg": "#000000", "inputFg": "#33ff66",
        "btnBg": "#003a14", "btnFg": "#33ff66", "btnFocusBg": "#33ff66", "btnFocusFg": "#000800",
        "success": "#33ff66", "warning": "#caff33", "danger": "#ff6644", "info": "#7affaa",
        "secondary": "#7affaa",
        "troughBg": "#000000", "thumb": "#005000", "thumbFocus": "#33ff66", "hotkey": "#7affaa",
    },
}


class TestBundledThemesLoad(unittest.TestCase):
    def test_all_four_bundled_themes_present(self):
        # The four canonical themes must always ship; the themes/ dir is an
        # extensibility point, so extra valid theme files are allowed too —
        # assert the canonical set is a SUBSET, not the exact set.
        self.assertTrue(
            {"syard", "turbovision", "amber", "green"}
            <= set(themes.THEMES.keys()))

    def test_each_theme_has_exactly_36_keys(self):
        for key, palette in themes.THEMES.items():
            with self.subTest(theme=key):
                self.assertEqual(len(palette), 36)
                self.assertEqual(set(palette.keys()) - {"name"}, themes.ROLE_KEYS)

    def test_role_keys_has_35_roles(self):
        self.assertEqual(len(themes.ROLE_KEYS), 35)

    def test_json_files_exist_on_disk(self):
        for key in ("syard", "turbovision", "amber", "green"):
            self.assertTrue((THEMES_DIR / f"{key}.json").is_file())


class TestGoldenRoundTrip(unittest.TestCase):
    """Pin the pre-migration dict values (themes.py:7-77 before the Phase 5
    rewrite) and assert the JSON-loaded THEMES match exactly."""

    def test_round_trip_matches_golden_values(self):
        for key, golden in GOLDEN.items():
            with self.subTest(theme=key):
                self.assertEqual(themes.THEMES[key], golden)


def _luminance(hex_color):
    channels = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
               for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class TestCommunityThemes(unittest.TestCase):
    # key -> (display name, window background, text). Dark themes keep the
    # published base colors; light windows are toned down from theirs so the
    # screen is not glaring.
    EXPECTED = {
        "tokyo-night": ("Tokyo Night", "#1a1b26", "#c0caf5"),
        "solarized-dark": ("Solarized Dark", "#002b36", "#839496"),
        "moonfly": ("Moonfly", "#080808", "#bdbdbd"),
        "github-dark": ("GitHub Dark", "#0d1117", "#e6edf3"),
        "ayu-dark": ("Ayu Dark", "#0b0e14", "#bfbdb6"),
        "monokai": ("Monokai", "#2d2a2e", "#fcfcfa"),
        "solarized-light": ("Solarized Light", "#eee8d5", "#073642"),
        "github-light": ("GitHub Light", "#d0d7de", "#1f2328"),
        "tokyo-night-day": ("Tokyo Night Day", "#cbd0e3", "#1f2440"),
        "ayu-light": ("Ayu Light", "#e4e4e2", "#2a2f33"),
        "catppuccin-latte": ("Catppuccin Latte", "#dfd8ee", "#35374f"),
        "gruvbox-light": ("Gruvbox Light", "#ebdbb2", "#282828"),
    }

    def test_themes_ship_with_published_base_colors(self):
        for key, (name, bg, fg) in self.EXPECTED.items():
            with self.subTest(theme=key):
                theme = themes.THEMES[key]
                self.assertEqual(
                    (theme["name"], theme["winBg"], theme["text"]),
                    (name, bg, fg))

    def test_text_pairs_stay_readable(self):
        pairs = (("text", "winBg"), ("text", "winBg2"), ("title", "winBg"),
                 ("inputFg", "inputBg"), ("btnFg", "btnBg"),
                 ("selFg", "selBg"), ("accentFg", "accent"),
                 ("btnFocusFg", "btnFocusBg"), ("titleBarActiveFg", "accent"))
        for key in self.EXPECTED:
            for fg, bg in pairs:
                with self.subTest(theme=key, pair=(fg, bg)):
                    theme = themes.THEMES[key]
                    self.assertGreaterEqual(
                        _contrast(theme[fg], theme[bg]), 4.0)


    def test_colored_text_shows_on_light_windows(self):
        for key in self.EXPECTED:
            theme = themes.THEMES[key]
            if _luminance(theme["winBg"]) < 0.5:
                continue
            for role in ("accent", "label", "link", "success", "warning",
                         "danger", "info", "secondary", "hotkey"):
                with self.subTest(theme=key, role=role):
                    self.assertGreaterEqual(
                        _contrast(theme[role], theme["winBg"]), 3.0)


LIGHT = [k for k in themes.ordered() if themes.is_light(themes.THEMES[k])]


def _distance(a, b):
    return sum((int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) ** 2
               for i in (1, 3, 5)) ** 0.5


class TestLightThemeContrast(unittest.TestCase):
    """TurboVision is the model: a deep colored desktop behind a light window."""

    def _each(self, fg, bg, minimum):
        for key in LIGHT:
            theme = themes.THEMES[key]
            with self.subTest(theme=key):
                self.assertGreaterEqual(_contrast(theme[fg], theme[bg]), minimum)

    def test_windows_stand_out_from_the_desktop(self):
        self._each("winBg", "desktopBg", 3.0)

    def test_desktop_dots_are_visible(self):
        self._each("desktopFg", "desktopBg", 1.5)

    def test_window_borders_are_visible(self):
        self._each("border", "winBg", 2.0)

    def test_light_themes_look_different_from_each_other(self):
        for i, a in enumerate(LIGHT):
            for b in LIGHT[i + 1:]:
                for role in ("desktopBg", "selBg", "btnBg"):
                    with self.subTest(pair=(a, b), role=role):
                        self.assertGreaterEqual(_distance(
                            themes.THEMES[a][role], themes.THEMES[b][role]), 40)


class TestLoadThemeValidation(unittest.TestCase):
    def _write(self, data):
        f = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_valid_theme_loads(self):
        path = self._write(GOLDEN["syard"])
        loaded = themes.load_theme(path)
        self.assertEqual(loaded, GOLDEN["syard"])

    def test_missing_role_raises_value_error_naming_key(self):
        bad = dict(GOLDEN["syard"])
        del bad["accent"]
        path = self._write(bad)
        with self.assertRaises(ValueError) as ctx:
            themes.load_theme(path)
        self.assertIn("accent", str(ctx.exception))

    def test_missing_name_raises_value_error(self):
        bad = dict(GOLDEN["syard"])
        del bad["name"]
        path = self._write(bad)
        with self.assertRaises(ValueError) as ctx:
            themes.load_theme(path)
        self.assertIn("name", str(ctx.exception))

    def test_invalid_hex_raises_value_error_naming_key(self):
        bad = dict(GOLDEN["syard"])
        bad["border"] = "not-a-color"
        path = self._write(bad)
        with self.assertRaises(ValueError) as ctx:
            themes.load_theme(path)
        self.assertIn("border", str(ctx.exception))

    def test_extra_unknown_role_raises_value_error(self):
        bad = dict(GOLDEN["syard"])
        bad["bogusRole"] = "#ffffff"
        path = self._write(bad)
        with self.assertRaises(ValueError) as ctx:
            themes.load_theme(path)
        self.assertIn("bogusRole", str(ctx.exception))

    def test_shorthand_hex_accepted(self):
        ok = dict(GOLDEN["syard"])
        ok["accent"] = "#0f0"
        path = self._write(ok)
        loaded = themes.load_theme(path)
        self.assertEqual(loaded["accent"], "#0f0")


class TestThemeMenu(unittest.TestCase):
    def test_has_one_entry_per_theme(self):
        # One menu item per registered theme (>= the canonical four; extra
        # theme files in themes/ add more entries).
        items = [it for it in theme_menu() if not it.get("sep")]
        self.assertEqual(len(items), len(themes.THEMES))
        self.assertGreaterEqual(len(items), 4)

    def test_entries_wired_to_set_theme(self):
        class FakeApp:
            def __init__(self):
                self.calls = []

            def set_theme(self, key):
                self.calls.append(key)

        app = FakeApp()
        items = [it for it in theme_menu() if not it.get("sep")]
        for it in items:
            it["action"](app)
        # Every registered theme is wired to set_theme; the canonical four are
        # always among them.
        self.assertEqual(set(app.calls), set(themes.THEMES.keys()))
        self.assertTrue(
            {"syard", "turbovision", "amber", "green"} <= set(app.calls))
        self.assertEqual(len(app.calls), len(themes.THEMES))

    def test_labels_have_unique_accelerators(self):
        from console_ui.widgets import parse_hotkey
        items = [it for it in theme_menu() if not it.get("sep")]
        keys = [parse_hotkey(it["label"])[2] for it in items]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(k is not None for k in keys))


if __name__ == "__main__":
    unittest.main()

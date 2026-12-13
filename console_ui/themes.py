"""
themes.py — color palette loader (ANSI truecolor). Each theme maps semantic
role names to hex color strings. The cell buffer stores role names, so
switching theme is just a palette swap + repaint. Mirrors the HTML design
system themes.

Themes live as JSON files under ``themes/<key>.json`` (one file per theme,
key = filename stem). Each file must contain ``name`` plus exactly the 35
color roles in ROLE_KEYS, with values in ``#rgb`` or ``#rrggbb`` hex form.
An optional user themes directory (env var CONUI_THEMES_DIR) is scanned
after the bundled set — matching stems override the bundled theme.
"""
import os
import re
from collections.abc import MutableMapping

from . import _lazy

# 35 semantic color roles every theme must define, plus "name".
ROLE_KEYS = frozenset([
    "desktopBg", "desktopFg", "winBg", "winBg2",
    "border", "borderStrong", "borderFocus", "title", "titleBarActiveFg",
    "text", "textDim", "textMuted", "label",
    "accent", "accentFg", "link",
    "selBg", "selFg", "disabled", "shadow",
    "inputBg", "inputFg",
    "btnBg", "btnFg", "btnFocusBg", "btnFocusFg",
    "success", "warning", "danger", "info", "secondary",
    "troughBg", "thumb", "thumbFocus", "hotkey",
])

_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class Palette(dict):
    """A palette that carries a user theme's ``"syntax"`` overrides in
    ``.syntax`` (``{token: role name or "#rrggbb"}``). Equal to the plain dict
    of its 36 keys; ``load_theme`` returns one only for a file that has the
    ``"syntax"`` key."""
    __slots__ = ("syntax",)

_THEME_DIR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "themes")

# CONUI_THEMES_DIR is read once, at import, as it always was.
_USER_DIR = os.environ.get("CONUI_THEMES_DIR")


def load_theme(path):
    """Load and validate one theme JSON file. Returns the parsed dict.

    Fails loud (ValueError naming the offending key) rather than letting a
    malformed theme reach Screen.render, where a missing/invalid role would
    otherwise surface as a cryptic hex_to_rgb crash deep in rendering."""
    import json
    path = os.fspath(path)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if "name" not in data:
        raise ValueError(f"{path}: theme is missing required key 'name'")

    syntax = None
    if "syntax" in data:        # not a palette key: see console_ui.syntax.theme
        from .syntax.theme import check_syntax
        syntax = check_syntax(path, data.pop("syntax"))

    present = set(data.keys()) - {"name"}
    missing = ROLE_KEYS - present
    extra = present - ROLE_KEYS
    if missing:
        raise ValueError(
            f"{path}: theme is missing role key(s): {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(
            f"{path}: theme has unknown role key(s): {', '.join(sorted(extra))}")

    for role in ROLE_KEYS:
        val = data[role]
        if not isinstance(val, str) or not _HEX_RE.match(val):
            raise ValueError(
                f"{path}: role '{role}' has an invalid color value: {val!r} "
                "(expected '#rgb' or '#rrggbb')")

    if syntax is not None:
        data = Palette(data)
        data.syntax = syntax
    return data


def _list_dir(directory):
    """``[(key, path), ...]`` for every ``*.json`` in *directory*, sorted by
    file name; the key is the file name without ``.json``. No file is opened."""
    directory = os.fspath(directory)
    try:
        entries = [e for e in os.scandir(directory)
                   if os.path.normcase(e.name).endswith(".json") and not e.is_dir()]
    except OSError:
        return []
    entries.sort(key=lambda e: os.path.normcase(e.name))
    return [(e.name[:-5], e.path) for e in entries]


def _scan_dir(directory):
    """key (filename stem) -> loaded theme dict, for every *.json in dir."""
    return {key: load_theme(path) for key, path in _list_dir(directory)}


class _Unread:
    """A theme the directory lists but nobody has asked for yet."""
    __slots__ = ("path",)

    def __init__(self, path):
        self.path = path


class ThemeMap(MutableMapping):
    """The ``THEMES`` mapping: theme key -> palette dict.

    Behaves as the plain dict ``THEMES`` used to be (iteration in picking
    order of the files, ``in``, ``len``, ``keys/values/items``, ``get``, item
    assignment, ``dict(THEMES)``) with one difference: the key list comes from
    the directory listing and a theme file is opened, parsed and validated the
    first time that key is read. ``len``, ``in`` and iteration open nothing.
    A palette is read once, so ``THEMES[key] is THEMES[key]``.

    A broken file therefore raises its ``ValueError`` (the one ``load_theme``
    gives) when that theme is first read, not when ``console_ui`` is imported;
    ``load_all()`` / ``themes.validate_all()`` read every theme at once. A
    failed read is not remembered: the next access reads the file again.

    The bundled themes come first, then those of ``CONUI_THEMES_DIR``; a file
    with a bundled theme's name replaces it in place."""

    def __init__(self, bundled=None, user=None):
        self._bundled = _THEME_DIR_PATH if bundled is None else bundled
        self._user = _USER_DIR if user is None else user
        self._d = None              # key -> palette dict or _Unread; None = not listed yet

    def _slots(self):
        d = self._d
        if d is None:
            d = {}
            for key, path in _list_dir(self._bundled):
                d[key] = _Unread(path)
            if self._user:
                for key, path in _list_dir(self._user):
                    d[key] = _Unread(path)      # name collision = override
            self._d = d
        return d

    def __getitem__(self, key):
        d = self._slots()
        value = d[key]
        if value.__class__ is _Unread:
            value = d[key] = load_theme(value.path)
        return value

    def __setitem__(self, key, value):
        self._slots()[key] = value

    def __delitem__(self, key):
        del self._slots()[key]

    def __iter__(self):
        return iter(self._slots())

    def __len__(self):
        return len(self._slots())

    def __contains__(self, key):
        return key in self._slots()

    def __reversed__(self):
        return reversed(list(self._slots()))

    def __repr__(self):
        return repr(dict(self.items()))

    def copy(self):
        """A plain dict of every palette (reads all of them)."""
        return dict(self.items())

    def load_all(self):
        """Read and validate every theme. Raises the first ``ValueError``.
        Returns ``self``."""
        for key in list(self._slots()):
            self[key]
        return self


def _build_themes():
    return ThemeMap()


THEMES = _build_themes()


def validate_all():
    """Read and validate every theme of ``THEMES`` (what importing this module
    used to do). Returns the list of keys; raises ``ValueError`` for the
    first broken file."""
    return list(THEMES.load_all())


def _rgb(hex_color):
    h = hex_color[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _luminance(hex_color):
    """WCAG relative luminance, 0 (black) to 1 (white)."""
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
               for c in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """WCAG contrast ratio of two hex colors, 1 (same) to 21."""
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def is_light(theme):
    """True when black reads better than white on the window background."""
    return _luminance(theme["winBg"]) > 0.179


# An accent whose strongest and weakest channel are closer than this has no
# hue worth placing on the color wheel.
_GREY_CHROMA = 0.15


def _order_key(item):
    key, theme = item
    accent = _rgb(theme["accent"])
    grey = max(accent) - min(accent) < _GREY_CHROMA
    if grey:
        hue = 0.0
    else:
        import colorsys
        hue = colorsys.rgb_to_hls(*accent)[0]
    return (is_light(theme), grey, round(hue, 4),
            _luminance(theme["winBg"]), key)


def ordered(themes=None):
    """Theme keys in picking order: dark before light, each group running
    around the color wheel by accent hue (red, orange, yellow, green, cyan,
    blue, purple) with grey accents last. Equal hues go darker background
    first. ``themes`` defaults to ``THEMES``."""
    themes = THEMES if themes is None else themes
    return [key for key, _ in sorted(themes.items(), key=_order_key)]


# Modules and values the file used to bind at import time; they resolve on
# first access. ``_THEMES_DIR`` was a ``pathlib.Path``.
_lazy.install(globals(), {
    "json": ("json", None),
    "colorsys": ("colorsys", None),
    'Path': ('pathlib', 'Path'),
    "_THEMES_DIR": lambda: __import__("pathlib").Path(_THEME_DIR_PATH),
})

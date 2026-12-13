"""
The demo in every theme, and on a small terminal.

* Every page of the registry and Home compose in each of the library's
  themes at 100x30, and no text that matters is written in a colour that
  cannot be told from its ground.
* At 80x24 the keys at the right of the status row never touch the focused
  widget's hint, whatever has the focus.

The loops run over ``demo.registry.discover()``, so a page added later is
covered from the moment its module exists. Headless: nothing reaches a
terminal.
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

import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.screen import SHADE_MARK, display_width  # noqa: E402
from console_ui.themes import THEMES, contrast  # noqa: E402
from demo import nav, registry  # noqa: E402
from demo.kit.color import to_hex  # noqa: E402

#: Text under this WCAG contrast with its ground cannot be read.
LEAST = 1.6

#: Roles that are dim on purpose: a control that cannot be used.
DIM_ROLES = ("disabled",)

#: Pages that write text nobody is meant to read: the log behind frosted
#: glass. Their own colours are not checked; theme roles still are.
FROSTED = ("glass",)

#: ``(theme, text role, ground role)`` pairs the library's own themes get
#: wrong. The demo writes success text on a window and a Toggle's OFF on its
#: trough like any app would; the fix is in the theme file. Listed here so a
#: new one is seen; one that gets fixed there needs no change here.
THEME_FAULTS = {
    ("turbovision", "success", "winBg"),
    ("turbovision", "success", "winBg2"),
    ("turbovision", "textMuted", "troughBg"),
}

SMALL = (80, 24)


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.reg = registry.discover()
        self.ids = [nav.HOME] + list(self.reg.ids())

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, page_id, size):
        return check.build(self.reg, None if page_id == nav.HOME else page_id, *size)


def _is_role(color):
    return isinstance(color, str) and not color.startswith("#")


def low_contrast(frame, palette, least=LEAST):
    """``{(text colour, ground colour): contrast}`` of the letters and
    digits in ``frame`` that are under ``least``. Blanks, box drawing,
    blocks and braille are pictures, not text; a cell in a window's shadow
    (the shade mark) is dimmed on purpose."""
    seen = {}
    for ch, fg, bg in zip(frame.ch, frame.fg, frame.bg):
        if (fg, bg) in seen or not ch.isalnum():
            continue
        if SHADE_MARK in (str(fg)[:1], str(bg)[:1]):
            seen[(fg, bg)] = None
            continue
        seen[(fg, bg)] = contrast(to_hex(palette, fg), to_hex(palette, bg))
    return {pair: c for pair, c in seen.items() if c is not None and c < least}


# --------------------------------------------------------------------------- #
class EveryThemeTests(_Base):
    def test_there_are_the_themes_the_demo_was_checked_in(self):
        self.assertGreaterEqual(len(THEMES), 21)

    def test_every_page_composes_and_reads_in_every_theme(self):
        theme_faults = set()
        for page_id in self.ids:
            app = self.build(page_id, check.DESIGN)
            for key in sorted(THEMES):
                with self.subTest(page=page_id, theme=key):
                    app.set_theme(key)
                    app.on_tick()               # a page that mixes colours follows the theme
                    frame = check.frame(app)
                    self.assertEqual((frame.cols, frame.rows), check.DESIGN)
                    own = {}
                    for (fg, bg), c in low_contrast(frame, app.palette).items():
                        if fg in DIM_ROLES:
                            continue
                        if _is_role(fg) and _is_role(bg):
                            theme_faults.add((key, fg, bg))
                        elif page_id not in FROSTED:
                            own[(fg, bg)] = round(c, 2)
                    self.assertEqual(own, {})
        self.assertEqual(theme_faults - THEME_FAULTS, set())

    def test_the_check_sees_what_it_should(self):
        app = self.build(nav.HOME, check.DESIGN)
        frame = check.frame(app)
        pal = app.palette
        self.assertEqual(low_contrast(frame, pal), {})
        cols = frame.cols
        ground = to_hex(pal, "winBg")
        for n, ch in enumerate("Low 9"):
            frame.ch[cols + n], frame.fg[cols + n], frame.bg[cols + n] = ch, ground, "winBg"
        self.assertEqual(low_contrast(frame, pal), {(ground, "winBg"): 1.0})
        for n, ch in enumerate("▀─⣿ "):               # pictures and rules are not text
            frame.ch[2 * cols + n], frame.fg[2 * cols + n] = ch, "winBg2"
            frame.bg[2 * cols + n] = "winBg2"
        frame.ch[3 * cols], frame.fg[3 * cols], frame.bg[3 * cols] = "s", "~winBg", "~winBg"
        self.assertEqual(list(low_contrast(frame, pal)), [(ground, "winBg")])
        self.assertEqual(low_contrast(frame, pal, least=0.5), {})


# --------------------------------------------------------------------------- #
def _tabs(app):
    tabs = getattr(app.current_page(), "tabs", None)
    return tabs if tabs is not None and hasattr(tabs, "pages") and len(tabs.pages) > 1 else None


def _stops(app):
    """Every focus stop of the page as it is, once round the ring: yields
    each widget while it has the focus."""
    first = None
    for _ in range(400):
        w = app.focused()
        if w is None or w is first:
            break
        if first is None:
            first = w
        yield w
        app.move_focus(1)


class StatusRowTests(_Base):
    """The library writes the focused widget's hint from the left and the
    keys from the right and cuts neither; ``Nav.status_keys`` picks keys
    that fit."""

    def test_the_keys_never_touch_the_hint_at_80_columns(self):
        cols, rows = SMALL
        checked = set()
        stops = 0
        for page_id in self.ids:
            app = self.build(page_id, SMALL)
            check.frame(app)
            tabs = _tabs(app)
            for tab in range(len(tabs.pages) if tabs is not None else 1):
                if tabs is not None:
                    tabs.select(tab, app)
                    check.frame(app)
                for w in _stops(app):
                    stops += 1
                    if hasattr(w, "status_hint"):
                        check.frame(app)        # a hint of its own may be set while drawing
                    left = app.nav.status_left()
                    keys = app.STATUS_KEYS
                    with self.subTest(page=page_id, tab=tab, kind=w.kind):
                        self.assertLessEqual(left + nav.STATUS_GAP + display_width(keys),
                                             cols - 2)
                        self.assertIn(keys, list(nav.Nav.status_texts()) + [""])
                    what = (w.kind, left, keys)
                    if what in checked:
                        continue
                    checked.add(what)
                    # and the row the library draws agrees with that arithmetic
                    row = check.frame(app).row(rows - 1)
                    start = cols - display_width(keys) - 2
                    with self.subTest(page=page_id, tab=tab, kind=w.kind, row=row):
                        self.assertEqual(row[start:start + len(keys)], keys)
                        self.assertEqual(row[1:1 + len(w.kind)], w.kind.upper())
                        self.assertEqual(row[left:start].strip(), "")
                        if left > 2 + len(w.kind):
                            self.assertNotEqual(row[left - 1], " ")       # the hint ends there
        self.assertGreater(stops, 100)
        self.assertGreater(len(checked), 20)

    def test_a_wide_terminal_names_every_key(self):
        for page_id in self.ids[:6]:
            app = self.build(page_id, (160, 40))
            check.frame(app)
            with self.subTest(page=page_id):
                self.assertEqual(app.STATUS_KEYS, i18n.t("demo.nav.status"))

    def test_the_texts_get_shorter_and_end_in_nothing(self):
        for base in ("demo.nav.status", "demo.nav.status.tour"):
            texts = nav.Nav.status_texts(base)
            self.assertGreaterEqual(len(texts), 3, base)
            self.assertEqual(texts[0], i18n.t(base))
            widths = [display_width(text) for text in texts]
            self.assertEqual(widths, sorted(widths, reverse=True))
            self.assertEqual(len(set(widths)), len(widths))
        app = self.build(nav.HOME, SMALL)
        check.frame(app)
        full = i18n.t("demo.nav.status")
        self.assertEqual(app.nav.status_keys(), full)
        self.assertEqual(app.nav.status_room(),
                         SMALL[0] - 2 - app.nav.status_left() - nav.STATUS_GAP)
        seen = []
        for cols in range(SMALL[0], 10, -1):                  # the terminal narrows
            app.cols = cols
            keys = app.nav.status_keys()
            self.assertLessEqual(display_width(keys), max(0, app.nav.status_room()))
            if not seen or seen[-1] != keys:
                seen.append(keys)
        self.assertEqual(seen, nav.Nav.status_texts() + [""])


if __name__ == "__main__":
    unittest.main()

"""
The framework's chrome asks for its theme part.

The menu bar, the dropdowns, the status bar, the key row, the tooltip, the
toasts, the dialogs, the loading overlay and the windows and task bar of a
``Desk`` paint with ``themes.part(palette, "<part>", "<slot>")`` where they
used to write a role name. A theme without ``"parts"`` must paint every cell
as before: ``REFERENCE`` holds a digest of ``Frame.dump(colors=True)`` of each
screen below, taken from the code before any paint site asked for a part.

When a piece is redrawn on purpose, the failing test prints the new digest of
each screen that changed; put it in ``REFERENCE`` with the commit that changes
the drawing.
"""
import contextlib
import hashlib
import io
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs
from console_ui import filepicker
from console_ui import themes
from console_ui.app import App
from console_ui.dialogs import HotkeyBar
from console_ui.places import Place
from console_ui.testing import Frame
from console_ui.themes import THEMES, PARTS, Palette
from console_ui.widgets import Widget
from console_ui.widgets_files import DIR, PARENT
from console_ui.widgets_overlay import LoadingOverlay
from console_ui.widgets_window import Desk, Window

COLS, ROWS = 80, 24

#: The parts this test colours in ``_parts_theme``.
CHROME_PARTS = ("menubar", "menu", "statusbar", "hotkeybar", "dialog", "tooltip",
                "toast", "loading", "window", "taskbar")

#: Which parts may paint in which screen of ``screens``.
PIECES = {
    "two_row": ("menubar", "statusbar"),
    "two_row_flash": ("menubar", "statusbar"),
    "two_row_fps": ("menubar", "statusbar"),
    "one_row": ("menubar",),
    "one_row_flash": ("menubar",),
    "hotkeys": ("menubar", "hotkeybar"),
    "none": (),
    "menu_open": ("menubar", "statusbar", "menu"),
    "menu_scroll": ("menubar", "statusbar", "menu"),
    "menu_on_demand": ("menubar", "menu"),
    "popup_list": ("menu",),
    "tooltip": ("tooltip",),
    "toasts": ("toast",),
    "message_box": ("dialog", "button"),
    "confirm": ("dialog", "button"),
    "input_box": ("dialog",),
    "choose": ("dialog",),
    "file_dialog": ("dialog", "button"),
    "command_palette": ("dialog",),
    "help_popup": ("dialog",),
    "desk_focused": ("window", "taskbar"),
    "desk_unfocused": ("window", "taskbar"),
    "desk_boxed": ("window", "taskbar"),
    "loading": ("loading",),
    "loading_tiny": ("loading",),
}

#: Screens whose content depends on what the process imported (the key
#: bindings dialog lists every registered action): coloured in test 2, not
#: compared with a digest.
EXTRA_PIECES = {
    "keys_dialog": ("dialog",),
}

#: sha256[:16] of ``Frame.dump(colors=True)`` per screen, from the code
#: before the parts. Every bundled theme gives the same dumps: a cell holds a
#: role name, not a colour.
REFERENCE = {
    "choose": "1767d1cd5f37c7f7",
    "command_palette": "a816d1f9518768ba",
    "confirm": "69bf769d6212d2ac",
    "desk_boxed": "63ba37d7e9b8a34f",
    "desk_focused": "31ce9320b459c0e0",
    "desk_unfocused": "9eff946c11f60115",
    "file_dialog": "3e770a9693d79ccf",
    "help_popup": "fc36af85334976d7",
    "hotkeys": "af27e954aa0e675f",
    "input_box": "d687c840fcd5da0f",
    "loading": "077495707e726c55",
    "loading_tiny": "bbdc396d05ba65f7",
    "menu_on_demand": "e0d2b8c1a3f7efe7",
    "menu_open": "ddf72d58dc8fb750",
    "menu_scroll": "8a3a8388d733a1f7",
    "message_box": "eb64be4f51678d6d",
    "none": "c9b8d87f7092a2fd",
    "one_row": "24d7385bf69855ba",
    "one_row_flash": "b79c064c0dfd401c",
    "popup_list": "0ee97bd02e2fc6ee",
    "toasts": "eda96de21cf4bc39",
    "tooltip": "7c1360532ed8669d",
    "two_row": "0c184196a6df67b8",
    "two_row_flash": "56b27928135063fd",
    "two_row_fps": "bcef6828c8960395",
}


class _Probe(Widget):
    """A focusable widget that paints nothing: the status bar names its kind
    and shows its tooltip's first line in the default hint colour."""
    kind = "probe"

    def draw(self, scr, t, app, focused):
        pass


class _Rows:
    """The folder the Open dialog shows, without a disk behind it."""
    hidden, mask, loading, error = False, None, False, None

    def __init__(self, *rows):
        self.row, self.count = rows.__getitem__, len(rows)


class _Blank(Widget):
    kind = "blank"

    def draw(self, scr, t, app, focused):
        pass


def _menus():
    file_items = [
        {"label": "&Open", "hint": "Ctrl+O", "action": None},
        {"label": "&Save", "hint": "Ctrl+S", "action": None},
        {"sep": True},
        {"label": "&Print", "hint": "Ctrl+P", "disabled": True, "action": None},
        {"label": "E&xit", "action": None},
    ]
    edit_items = [{"label": "&Copy", "action": None}, {"label": "&Paste", "action": None}]
    return [("&File", file_items), ("&Edit", edit_items)]


def _app(theme, chrome="two-row", cols=COLS, rows=ROWS, menus=True):
    app = App(cols=cols, rows=rows, theme=theme, system_menu=False)
    app.chrome = chrome
    if menus:
        app.menubar = _menus()
    return app


def _compose(app):
    with contextlib.redirect_stdout(io.StringIO()):
        app._compose(app.screen)
    return Frame.from_screen(app.screen)


def _modal(app, fn):
    """Run ``fn()``, which opens one modal; return the frame of its first
    paint. ``app.modal`` is replaced for the call, so nothing loops."""
    got = []

    def modal(handle, draw, **_kw):
        prev = app.overlay
        app.overlay = draw
        try:
            got.append(_compose(app))
        finally:
            app.overlay = prev
        return None

    app.modal = modal
    try:
        fn()
    finally:
        del app.modal
    return got[0]


def _page(app):
    probe = _Probe(2, 3, 10, 1)
    probe.tooltip = "Probe tip"
    app.add(probe)
    return probe


def screens(theme):
    """``{name: Frame}`` of every screen of the chrome under ``theme``."""
    out = {}

    app = _app(theme)
    app.show_size = True
    _page(app)
    out["two_row"] = _compose(app)
    app.flash("Saved")
    out["two_row_flash"] = _compose(app)

    app = _app(theme)
    app.show_fps = True
    app.fps_text = lambda: "60 fps"
    _page(app)
    out["two_row_fps"] = _compose(app)

    app = _app(theme, "one-row")
    app.show_size = True
    _page(app)
    out["one_row"] = _compose(app)
    app.flash("Saved")
    out["one_row_flash"] = _compose(app)

    app = _app(theme, "hotkeys")
    out["hotkeys"] = _compose(app)

    app = _app(theme, "none")
    _page(app)
    out["none"] = _compose(app)

    app = _app(theme)
    _compose(app)                       # lays the labels out
    out["menu_open"] = _modal(app, lambda: app.open_menubar(0))

    app = _app(theme, rows=8)
    app.menubar = [("&Long", [{"label": "Item %d" % i, "action": None} for i in range(12)])]
    _compose(app)
    out["menu_scroll"] = _modal(app, lambda: app._menu_loop(1, 1, app.menubar[0][1], 6))

    app = _app(theme, "none")
    out["menu_on_demand"] = _modal(app, lambda: app.open_menubar(1))

    app = _app(theme, "none", menus=False)
    out["popup_list"] = _modal(app, lambda: app.popup_list(5, 3, None,
                                                           ["alpha", "beta", "gamma"], 1))

    app = _app(theme, "none", menus=False)
    app._tip = (["First line of the tip", "second"], 10, 4)
    out["tooltip"] = _compose(app)

    app = _app(theme, "none", menus=False)
    for role in ("info", "success", "warning", "danger"):
        app.toast("A toast of " + role, role)
    out["toasts"] = _compose(app)

    app = _app(theme, "none", menus=False)
    out["message_box"] = _modal(app, lambda: app.message_box(
        "warning", "Message", ["The first line", "The second line"], ("OK", "Cancel")))

    app = _app(theme, "none", menus=False)
    out["confirm"] = _modal(app, lambda: dialogs.confirm(app, "Confirm", "Delete it?"))

    app = _app(theme, "none", menus=False)
    out["input_box"] = _modal(app, lambda: dialogs.input_box(app, "Input", "Name:", "abc"))

    app = _app(theme, "none", menus=False)
    out["choose"] = _modal(app, lambda: dialogs.choose(
        app, "Choose", ["one", "two", "three", "four"], 1))

    app = _app(theme, "none", menus=False)
    dlg = filepicker._OpenPicker(app, "Open", REPO, [("Text", "*.txt"), ("All", "*")])
    dlg.cwd, dlg.trail, dlg.at = "/data/files", ["/data", "/data/files"], 1
    dlg.src = _Rows(("..", None, None, None, PARENT | DIR), ("docs", None, None, None, DIR),
                    ("a.txt", 7580, None, None, 0))
    dlg.lst.set_source(dlg.src)
    dlg.lst.sel = 2
    dlg.lst.quick_search("a")
    dlg.col.known = [Place("home", "/home/me", "me")]
    dlg.col.pins = ["/data"]
    dlg.col.drives = [Place("drive", "C:", "C:", 212 * 2 ** 30),
                      Place("drive", "Z:", "Z:", None, True)]
    dlg.col.fill()
    dlg.focus = "places"
    dlg.show_path("/data/files/a.txt")
    dlg.typed = True                    # else the first frame joins it with os.sep
    out["file_dialog"] = _modal(app, lambda: app.modal(dlg.handle, dlg.draw))

    app = _app(theme, "none", menus=False)
    out["command_palette"] = _modal(app, lambda: dialogs.command_palette(
        app, [("Save", None, "Ctrl+S"), ("Open", None, "Ctrl+O"), ("Quit", None)]))

    app = _app(theme, "none", menus=False)
    out["help_popup"] = _modal(app, lambda: dialogs.help_popup(
        app, ["Line %d of the help" % i for i in range(40)]))

    for name, focus, first in (("desk_focused", True, 0), ("desk_unfocused", False, 0),
                               ("desk_boxed", True, 1)):
        app = _app(theme, "none", menus=False)
        wins = [
            Window("a", "Classic", _Blank(0, 0), spot=(0.0, 0.0, 30, 8), frame="classic"),
            Window("b", "Boxed", _Blank(0, 0), spot=(1.0, 0.0, 30, 8), frame="box"),
            Window("c", "Ruled", _Blank(0, 0), spot=(0.0, 1.0, 30, 6), frame="rule"),
            Window("d", "Bare", _Blank(0, 0), spot=(1.0, 1.0, 20, 5), frame="none"),
            Window("e", "Hidden", _Blank(0, 0), frame="classic"),
            Window("f", "Other classic", _Blank(0, 0), spot=(0.5, 0.5, 24, 6),
                   frame="classic"),
        ]
        wins[4].open = False
        desk = Desk(wins)
        desk.x, desk.y, desk.w, desk.h = 0, 0, COLS, ROWS
        desk.hint_text = "F6 next"
        app.add(desk)
        if not focus:
            app.add(_Probe(0, 0, 1, 1))
            app.focus_idx = 1
        desk.task(wins[first])
        out[name] = _compose(app)

    app = _app(theme, "none", menus=False)
    ov = LoadingOverlay(0, 0, COLS, ROWS, text="Loading rows", progress=0.5,
                        on_cancel=lambda a: None)
    app.add(ov)
    out["loading"] = _compose(app)

    app = _app(theme, "none", menus=False)
    app.add(LoadingOverlay(4, 4, 3, 2, text="x"))
    out["loading_tiny"] = _compose(app)
    return out


def extra_screens(theme):
    out = {}
    app = _app(theme, "none", menus=False)
    out["keys_dialog"] = _modal(app, lambda: dialogs.keys_dialog(app, save=False))
    return out


def digest(frame):
    return hashlib.sha256(frame.dump(colors=True).encode("utf-8")).hexdigest()[:16]


@contextlib.contextmanager
def _theme(key, palette):
    had = key in THEMES
    THEMES[key] = palette
    try:
        yield key
    finally:
        if not had:
            del THEMES[key]


def _plain(key):
    """The bundled theme ``key`` without its parts: a plain dict."""
    return dict(THEMES[key])


def _parts_theme():
    """A palette with every slot of every part of ``CHROME_PARTS`` set to a
    colour of its own, and ``{colour: (part, slot)}``."""
    base = dict(THEMES["syard"])
    parts, owner = {}, {}
    n = 0
    for name in CHROME_PARTS:
        parts[name] = {}
        for slot in PARTS[name]:
            n += 1
            colour = "#%02x%02x%02x" % (0x10 + n, 0x80 ^ n, 0xa0 + (n * 7) % 0x5f)
            assert colour not in owner
            parts[name][slot] = colour
            owner[colour] = (name, slot)
    pal = Palette(base)
    pal.parts = themes.check_parts("test", parts)
    return pal, owner


def _hex_in(frame):
    """Every ``#rrggbb`` written in a cell's fg or bg."""
    out = set()
    for v in list(frame.fg) + list(frame.bg):
        s = str(v)
        i = s.find("#")
        if i >= 0:
            out.add(s[i:i + 7].lower())
    return out


class TestNoPartsPaintsAsBefore(unittest.TestCase):
    """1: every bundled theme, its parts taken away, paints every cell of
    every screen as the code before the parts did."""

    def test_every_bundled_theme(self):
        self.assertTrue(REFERENCE, "REFERENCE is empty")
        for key in list(THEMES):
            if key.startswith("_"):
                continue
            with _theme("_parts_chrome_plain", _plain(key)) as tkey:
                got = {name: digest(f) for name, f in screens(tkey).items()}
            bad = {n: d for n, d in got.items() if REFERENCE.get(n) != d}
            self.assertEqual(sorted(got), sorted(REFERENCE), key)
            self.assertFalse(bad, "%s: screens that paint differently: %r" % (key, bad))


class TestPartsReachTheirPiece(unittest.TestCase):
    """2: a theme that sets every slot of the chrome parts to a colour of its
    own: each colour appears only in a screen of its piece, and every slot
    is painted somewhere."""

    def test_colours_stay_in_their_piece(self):
        pal, owner = _parts_theme()
        seen = set()
        with _theme("_parts_chrome_all", pal) as tkey:
            frames = screens(tkey)
            frames.update(extra_screens(tkey))
        pieces = dict(PIECES)
        pieces.update(EXTRA_PIECES)
        for name, frame in frames.items():
            allowed = set(pieces[name])
            colours = _hex_in(frame)
            stray = {c: owner.get(c) for c in colours
                     if owner.get(c) is None or owner[c][0] not in allowed}
            self.assertFalse(stray, "%s paints colours of other parts: %r" % (name, stray))
            for part in allowed & set(CHROME_PARTS):
                self.assertIn(pal.parts[part]["bg"], colours,
                              "%s: the bg of part %r is not painted" % (name, part))
            seen |= colours
        missing = sorted(owner[c] for c in owner if c not in seen)
        self.assertFalse(missing, "slots no screen paints: %r" % (missing,))


class TestDialogButtons(unittest.TestCase):
    """The button row of the dialogs is the part "button"."""

    def test_button_row(self):
        pal = Palette(dict(THEMES["syard"]))
        slots = {"bg": "#101112", "fg": "#202122", "focusBg": "#303132",
                 "focusFg": "#404142"}
        pal.parts = themes.check_parts("test", {"button": slots})
        with _theme("_parts_chrome_btn", pal) as tkey:
            frame = screens(tkey)["message_box"]
        self.assertEqual(_hex_in(frame), set(slots.values()))


class TestStatusHintDefault(unittest.TestCase):
    """The hint of a widget that names no role takes the bar's ``hint``
    slot; a role the widget names wins."""

    def test_hint_follows_the_slot_and_a_named_role_wins(self):
        pal, _owner = _parts_theme()
        with _theme("_parts_chrome_all", pal) as tkey:
            for chrome, part, y in (("two-row", "statusbar", ROWS - 1), ("one-row", "menubar", 0)):
                app = _app(tkey, chrome)
                probe = _page(app)
                f = _compose(app)
                x = f.find("Probe tip")[0]
                self.assertEqual(f.cell(x, y)[1], pal.parts[part]["hint"])
                probe.status_hint, probe.status_role = "Bad value", "danger"
                f = _compose(app)
                self.assertEqual(f.cell(f.find("Bad value")[0], y)[1], "danger")
        self.assertEqual(App._status_hint(None), ("", "textDim"))


class _Cached(Widget):
    """A draw-cached widget that paints its part's ``bg``."""
    kind = "cachedprobe"
    PART = "panel"
    cache_draw = True

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", "text", self._part(t, "bg"))


class TestDrawCacheSeesTheParts(unittest.TestCase):
    """Two themes with the same roles and other parts: the draw cache of a
    widget does not replay the cells of the first after a switch."""

    def test_switch_between_equal_roles(self):
        base = dict(THEMES["syard"])
        one, two = Palette(base), Palette(base)
        one.parts = {"panel": {"bg": "#123456"}}
        two.parts = {"panel": {"bg": "#654321"}}
        self.assertEqual(one, two)          # equal as dicts: only the parts differ
        with _theme("_parts_chrome_one", one), _theme("_parts_chrome_two", two):
            app = _app("_parts_chrome_one", "none", menus=False)
            app.add(_Cached(2, 2, 6, 2))
            self.assertEqual(_compose(app).cell(3, 3)[2], "#123456")
            self.assertEqual(_compose(app).cell(3, 3)[2], "#123456")
            app.set_theme("_parts_chrome_two")
            self.assertEqual(_compose(app).cell(3, 3)[2], "#654321")


class TestSwitchLeavesNothing(unittest.TestCase):
    """3: from a theme with parts to one without, no cell keeps a colour of
    the first."""

    def test_switch(self):
        pal, owner = _parts_theme()
        with _theme("_parts_chrome_all", pal) as tkey:
            app = _app(tkey)
            app.show_size = True
            _page(app)
            app.toast("Hello", "info")
            app._tip = (["tip"], 10, 4)
            first = _compose(app)
            self.assertTrue(_hex_in(first) & set(owner))
            app.set_theme("syard")
            after = _compose(app)
            self.assertFalse(_hex_in(after) & set(owner))
            # the menu bar and the status bar are back on syard's own colours
            syard = THEMES["syard"]
            self.assertEqual(after.cell(0, 0)[2], themes.part(syard, "menubar", "bg"))
            self.assertEqual(after.cell(0, ROWS - 1)[2],
                             themes.part(syard, "statusbar", "bg"))


class TestHotkeyBarArgumentWins(unittest.TestCase):
    """4: a colour given to ``HotkeyBar`` wins over the part."""

    def test_given_bg_wins(self):
        pal, owner = _parts_theme()
        with _theme("_parts_chrome_all", pal) as tkey:
            app = _app(tkey, "none", menus=False)
            bar = HotkeyBar(0, [("F1", "Help")], bg="accent")
            bar.draw(app.screen, 5, palette=app.palette)
            f = Frame.from_screen(app.screen)
            row = [f.cell(x, 5) for x in range(COLS)]
            self.assertTrue(all(c[2] == "accent" for c in row))
            self.assertEqual(row[1][1], pal.parts["hotkeybar"]["key"])

    def test_part_paints_without_arguments(self):
        pal, owner = _parts_theme()
        with _theme("_parts_chrome_all", pal) as tkey:
            app = _app(tkey, "none", menus=False)
            bar = HotkeyBar(0, [("F1", "Help")])
            bar.draw(app.screen, 5, palette=app.palette)
            f = Frame.from_screen(app.screen)
            self.assertEqual(f.cell(1, 5)[2], pal.parts["hotkeybar"]["bg"])
            self.assertEqual(f.cell(1, 5)[1], pal.parts["hotkeybar"]["key"])
            self.assertEqual(f.cell(4, 5)[1], pal.parts["hotkeybar"]["fg"])

    def test_without_palette_paints_the_defaults(self):
        app = _app("syard", "none", menus=False)
        HotkeyBar(0, [("F1", "Help")]).draw(app.screen, 5)
        f = Frame.from_screen(app.screen)
        self.assertEqual(f.cell(1, 5)[1:3], ("hotkey", "winBg2"))
        self.assertEqual(f.cell(4, 5)[1:3], ("text", "winBg2"))


if __name__ == "__main__":
    unittest.main()

"""The parts of the kinds of message (``dialog.danger``, ``toast.danger``,
``log.danger`` and their siblings) and of the choice widgets.

1. A catalogue part with a template: the order a colour is found in, the name
   rule, the checker, ``register_part``, a theme file there and back.
2. Message boxes, toasts and log lines take the part of their kind; the box
   and the toast that are drawn in place are cell for cell the real ones.
3. Each choice widget paints with the slots of its part in its states.

That nothing changes without ``"parts"`` is shown by the recorded frames
(``test_theme_parts_widgets.py``, ``test_theme_parts_chrome.py``).
"""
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

from console_ui import dialogs, themes                      # noqa: E402
from console_ui.app import App                              # noqa: E402
from console_ui.forms import LogPanel, StatusLog            # noqa: E402
from console_ui.screen import Screen                        # noqa: E402
from console_ui.widgets import Button, Checkbox, RadioGroup, Slider, Toggle  # noqa: E402
from console_ui.widgets_input import CheckList, SpinBox     # noqa: E402
from console_ui.widgets_layout import Segmented             # noqa: E402
from console_ui.widgets_wizard import Stepper               # noqa: E402

COLS, ROWS = 60, 16
KINDS = ("info", "success", "warning", "danger")


def palette(**parts):
    """syard with ``parts``; ``dialog_danger=`` is the part ``dialog.danger``."""
    p = themes.Palette(themes.THEMES["syard"])
    p.parts = themes.check_parts(
        "test", {name.replace("_", "."): slots for name, slots in parts.items()})
    return p


def cells(scr):
    return list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)


def colours(scr):
    return set(scr.fg) | set(scr.bg)


def app_with(pal):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.palette = pal
    return app


def modal_frame(app, call):
    """The screen of the first frame of the dialog that ``call()`` opens."""
    got = []

    def modal(_handle, draw, *_a, **_kw):
        scr = Screen(COLS, ROWS)
        draw(scr)
        got.append(scr)

    app.modal = modal
    call()
    return got[0]


# ---- 1. the catalogue -----------------------------------------------------------
class TestTemplates(unittest.TestCase):
    def test_a_slot_is_the_parts_then_the_templates_then_the_default(self):
        ask = lambda pal, slot: themes.part_origin(pal, "dialog.danger", slot)  # noqa: E731
        plain = palette()
        self.assertEqual(ask(plain, "icon"), ("danger", "default"))     # its own
        self.assertEqual(ask(plain, "bg"), ("winBg", "default"))        # the template's
        both = palette(dialog={"bg": "#101010", "icon": "#202020"},
                       dialog_danger={"bg": "#303030"})
        self.assertEqual(ask(both, "bg"), ("#303030", "theme"))
        self.assertEqual(ask(both, "icon"), ("#202020", "like"))
        self.assertEqual(ask(both, "border"), ("accent", "default"))
        self.assertEqual(themes.part_origin(both, "dialog.info", "bg"), ("#101010", "like"))

    def test_the_template_of_a_part(self):
        self.assertEqual(themes.like_of("toast.info"), "toast")
        self.assertEqual(themes.like_of("checkList"), "list")
        self.assertIsNone(themes.like_of("dialog"))
        with self.assertRaises(KeyError):
            themes.like_of("dialog.nope")
        for name in themes.PARTS:
            like = themes.like_of(name)
            if like is not None:
                with self.subTest(part=name):
                    self.assertIsNone(themes.like_of(like), "one level only")
                    self.assertLessEqual(set(themes.PARTS[like]), set(themes.PARTS[name]))

    def test_the_part_of_a_kind(self):
        self.assertEqual([themes.kind_part("log", k) for k in KINDS],
                         ["log.info", "log.success", "log.warning", "log.danger"])
        self.assertEqual(themes.kind_part("dialog", "accent"), "dialog")
        self.assertEqual(themes.kind_part("dialog", None), "dialog")

    def test_the_checker_takes_one_dot_and_names_a_wrong_part(self):
        ok = {"dialog.danger": {"bg": "danger", "listBg": "#fff"}, "sidebar.info": {"bg": "text"}}
        self.assertEqual(themes.check_parts("x.json", ok)["dialog.danger"]["listBg"], "#ffffff")
        for bad in ("dialog.dangr", "button.danger", "dialog.danger.bg", "dialog.", ".danger",
                    "dialog.Danger", "dialog..danger"):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError) as cm:
                    themes.check_parts("x.json", {bad: {"bg": "text"}})
                self.assertIn("x.json", str(cm.exception))
                self.assertIn(repr(bad), str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            themes.check_parts("x.json", {"toast.danger": {"text": "danger"}})
        self.assertIn("'toast.danger'", str(cm.exception))
        self.assertIn("'text'", str(cm.exception))

    def test_register_part_keeps_to_one_level_and_out_of_the_catalogue(self):
        for args, kw in ((("dialog.mine",), {"like": "dialog"}),
                         (("zzBox",), {"like": "dialog.danger"}),
                         (("zzBox",), {"like": "checkbox"})):
            with self.subTest(args=args, kw=kw):
                with self.assertRaises(ValueError):
                    themes.register_part(*args, **kw)
        self.assertNotIn("zzBox", themes.part_names())

    def test_a_theme_file_there_and_back(self):
        parts = {"dialog.danger": {"bg": "#aa0000", "dim": "text"}, "log.info": {"bg": "winBg"}}
        pal = themes.Palette(themes.THEMES["syard"])
        pal.parts = parts
        with tempfile.TemporaryDirectory() as folder:
            path = themes.save_theme(os.path.join(folder, "mine.json"), pal, name="Mine")
            back = themes.load_theme(path)
            self.assertEqual(back.parts, parts)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["parts"], parts)
            again = themes.save_theme(os.path.join(folder, "again.json"), back)
            with open(path, "rb") as a, open(again, "rb") as b:
                self.assertEqual(a.read(), b.read())


# ---- 2. messages -------------------------------------------------------------------
class TestMessageBoxes(unittest.TestCase):
    def box(self, pal, kind):
        app = app_with(pal)
        return modal_frame(app, lambda: app.message_box(kind, "Title", ["a line"]))

    def test_a_kind_colours_its_own_box_only(self):
        pal = palette(dialog_danger={"bg": "#aa0001", "border": "#aa0002", "dim": "#aa0003",
                                     "icon": "#aa0004", "titleBg": "#aa0005",
                                     "titleFg": "#aa0006"})
        mine = set(pal.parts["dialog.danger"].values())
        self.assertLessEqual(mine, colours(self.box(pal, "danger")))
        self.assertIn("btnFocusBg", colours(self.box(pal, "danger")))   # the button keeps its part
        for kind in ("info", "success", "warning", "no such kind"):
            with self.subTest(kind=kind):
                self.assertEqual(cells(self.box(pal, kind)), cells(self.box(palette(), kind)))

    def test_the_template_colours_all_four(self):
        pal = palette(dialog={"bg": "#bb0001"}, dialog_info={"bg": "#bb0002"})
        for kind in KINDS:
            with self.subTest(kind=kind):
                got = colours(self.box(pal, kind))
                self.assertIn("#bb0002" if kind == "info" else "#bb0001", got)
                self.assertIn("accent", got)            # the frame: the catalogue's role
                self.assertIn(kind, got)                # the icon too

    def test_confirm_is_a_warning(self):
        app = app_with(palette(dialog_warning={"bg": "#cc0001"}))
        self.assertIn("#cc0001", colours(modal_frame(app, lambda: app.confirm("T", "Sure?"))))

    def test_the_about_box_has_no_kind(self):
        def about(pal):
            app = app_with(pal)
            return cells(modal_frame(app, app.about))
        self.assertEqual(about(palette(dialog_info={"bg": "#dd0001", "icon": "#dd0002"})),
                         about(palette()))
        app = app_with(palette())
        scr = modal_frame(app, lambda: dialogs.buttons_box(app, "T", "l", ("OK",), icon="ℹ"))
        self.assertEqual(scr.fg[scr.ch.index("ℹ")], "info")

    def test_another_role_keeps_the_plain_part_and_the_role(self):
        pal = palette(dialog={"bg": "#ee0001", "icon": "#ee0002"})
        app = app_with(pal)
        scr = modal_frame(app, lambda: dialogs.buttons_box(app, "T", "l", ("OK",), icon="*",
                                                           role="secondary"))
        at = scr.ch.index("*")
        self.assertEqual((scr.fg[at], scr.bg[at]), ("secondary", "#ee0001"))

    def test_the_box_drawn_in_place_is_the_real_one(self):
        pal = palette(dialog={"fg": "#123456"}, dialog_warning={"bg": "#654321"})
        lines, buttons = ["first line", "second"], ("Yes", "No", "Cancel")
        for role in KINDS + (None, "secondary"):
            for fill in (True, False):
                with self.subTest(role=role, fill=fill):
                    icon = dialogs.ICONS.get(role, "•")
                    app = app_with(pal)
                    real = modal_frame(app, lambda: dialogs.buttons_box(
                        app, "Title", lines, buttons, 1, icon, role, pad=6, min_w=24, fill=fill))
                    w, h = dialogs.message_box_size("Title", lines, buttons, icon,
                                                    pad=6, min_w=24)
                    mine = Screen(COLS, ROWS)
                    dialogs.draw_message_box(mine, (COLS - w) // 2, (ROWS - h) // 2, w, h, "Title",
                                             lines, buttons, 1, icon=icon, role=role, fill=fill,
                                             t=pal)
                    self.assertEqual(cells(mine), cells(real))


class TestToasts(unittest.TestCase):
    def toast(self, pal, role):
        app = app_with(pal)
        app.bell = lambda: None
        app.toast("saved", role)
        scr = Screen(COLS, ROWS)
        app._draw_toasts(scr)
        return scr

    def test_a_kind_its_template_and_the_role(self):
        pal = palette(toast={"fg": "#0a0001"},
                      toast_danger={"bg": "#0a0002", "border": "#0a0003", "icon": "#0a0004"})
        got = colours(self.toast(pal, "danger"))
        self.assertLessEqual({"#0a0001", "#0a0002", "#0a0003", "#0a0004"}, got)
        self.assertNotIn("danger", got)
        self.assertEqual(cells(self.toast(pal, "error")), cells(self.toast(pal, "danger")))
        got = colours(self.toast(pal, "success"))
        self.assertLessEqual({"#0a0001", "winBg2", "success"}, got)     # frame and icon: the role
        self.assertNotIn("#0a0002", got)

    def test_a_role_outside_the_kinds_keeps_it(self):
        pal = palette(toast={"bg": "#0b0001", "fg": "#0b0002", "border": "#0b0002",
                             "icon": "#0b0002"})
        got = colours(self.toast(pal, "secondary"))
        self.assertLessEqual({"#0b0001", "secondary"}, got)
        self.assertNotIn("#0b0002", got)

    def test_the_toast_drawn_in_place_is_the_real_one(self):
        pal = palette(toast_warning={"bg": "#0c0001", "fg": "#0c0002"})
        for role in KINDS + ("error", "secondary"):
            with self.subTest(role=role):
                mine = Screen(COLS, ROWS)
                w = dialogs.toast_width("saved", role)
                dialogs.draw_toast(mine, COLS - w - 1, 1, w, "saved", role, t=pal)
                self.assertEqual(cells(mine), cells(self.toast(pal, role)))


class TestLogLines(unittest.TestCase):
    ROLES = ("info", "ok", "warn", "error", "plain")

    def log(self, pal, cls=StatusLog, part=None):
        lg = cls(0, 0, 20, 7)
        if part:
            lg.part = part
        for role in self.ROLES:
            lg.append(role, "ab")
        scr = Screen(COLS, ROWS)
        lg.draw(scr, pal, None, False)
        return scr

    def row(self, scr, role):
        """``(fg of the text, the backgrounds of the row inside the frame)``."""
        i = (1 + self.ROLES.index(role)) * COLS + 1
        return scr.fg[i], set(scr.bg[i:i + 18])

    def test_a_level_fills_its_whole_row(self):
        for cls in (StatusLog, LogPanel):
            with self.subTest(cls=cls.__name__):
                scr = self.log(palette(log_danger={"bg": "#0d0001", "fg": "#0d0002"}), cls)
                self.assertEqual(self.row(scr, "error"), ("#0d0002", {"#0d0001"}))
                self.assertEqual(self.row(scr, "warn"), ("warning", {"winBg2"}))
                self.assertEqual(self.row(scr, "plain"), ("text", {"winBg2"}))
                self.assertEqual(scr.bg[4 * COLS], "winBg2")        # the frame
                self.assertEqual(scr.bg[4 * COLS + 19], "winBg2")

    def test_the_template_then_the_role(self):
        scr = self.log(palette(log={"bg": "#0e0001"}, log_info={"fg": "#0e0002"}))
        self.assertEqual(self.row(scr, "info"), ("#0e0002", {"#0e0001"}))
        self.assertEqual(self.row(scr, "ok"), ("success", {"#0e0001"}))
        scr = self.log(palette(log={"fg": "#0e0003"}))
        self.assertEqual([self.row(scr, r)[0] for r in self.ROLES], ["#0e0003"] * 5)

    def test_a_log_with_a_part_of_its_own(self):
        before = dict(themes._REGISTERED)
        self.addCleanup(lambda: (themes._REGISTERED.clear(), themes._REGISTERED.update(before)))
        themes.register_part("zzLog", {"bg": "winBg"}, like="log")
        scr = self.log(palette(), part="zzLog")
        self.assertEqual(self.row(scr, "ok"), ("success", {"winBg"}))   # as the log around it
        scr = self.log(palette(zzLog={"bg": "#0f0001"}, log_danger={"bg": "#0f0002"}),
                       part="zzLog")
        self.assertEqual(self.row(scr, "ok"), ("success", {"#0f0001"}))
        self.assertEqual(self.row(scr, "error"), ("danger", {"#0f0002"}))


# ---- 3. the choice widgets -------------------------------------------------------------
class TestChoices(unittest.TestCase):
    """Every slot of a part gets a colour of its own; a widget in one state
    shows exactly the slots named (and no role)."""

    def shown(self, name, widget, focused=False):
        slots = {slot: "#7700%02x" % i for i, slot in enumerate(themes.slots_of(name))}
        pal = palette(**{name: slots})
        scr = Screen(COLS, ROWS)
        scr.fill(0, 0, COLS, ROWS, " ", "#000001", "#000001")
        widget.draw(scr, pal, None, focused)
        back = {v: k for k, v in slots.items()}
        blank = {"textDim"}                     # a mark that is not set: a blank cell
        return {back.get(v, v) for v in colours(scr) - {"#000001", None}} - blank

    def test_checkbox(self):
        for on, off_too in ((True, {"mark"}), (False, set())):
            with self.subTest(on=on):
                box = Checkbox(1, 1, "&Copy", on)
                self.assertEqual(self.shown("checkbox", box), {"bg", "border", "fg"} | off_too)
                self.assertEqual(self.shown("checkbox", box, True),
                                 {"bg", "borderFocus", "focusFg"} | off_too)
                box.disabled = True
                self.assertEqual(self.shown("checkbox", box), {"bg", "border", "disabled"})

    def test_radio(self):
        radio = RadioGroup(1, 1, ["a", "b"])
        self.assertEqual(self.shown("radio", radio), {"bg", "border", "fg", "mark"})
        self.assertEqual(self.shown("radio", radio, True),
                         {"bg", "border", "fg", "mark", "borderFocus", "focusFg"})

    def test_toggle(self):
        self.assertEqual(self.shown("toggle", Toggle(1, 1, on=True)),
                         {"bg", "border", "onBg", "onFg"})
        self.assertEqual(self.shown("toggle", Toggle(1, 1), True),
                         {"bg", "borderFocus", "offBg", "offFg"})

    def test_the_template_sets_the_three_together(self):
        pal = palette(choice={"borderFocus": "#880001"}, radio={"borderFocus": "#880002"})
        for widget, want in ((Checkbox(1, 1, "a"), "#880001"), (Toggle(1, 1), "#880001"),
                             (RadioGroup(1, 1, ["a"]), "#880002")):
            scr = Screen(COLS, ROWS)
            widget.draw(scr, pal, None, True)
            self.assertEqual(scr.fg[COLS + 1], want)

    def test_check_list(self):
        checks = CheckList(1, 1, ["a", "b", "c"], checked=(0, 1), h=5)
        # (the part "scrollbar" is not set here: its roles show too)
        bar = {"troughBg", "thumb", "thumbFocus"}
        self.assertEqual(self.shown("checkList", checks) - bar,
                         {"bg", "fg", "border", "selBg", "selFg", "mark"})
        self.assertEqual(self.shown("checkList", checks, True) - bar,
                         {"bg", "fg", "border", "borderFocus", "selBg", "selFg", "mark"})
        scr = Screen(COLS, ROWS)
        checks.draw(scr, palette(list={"bg": "#990001"}), None, False)
        self.assertIn("#990001", scr.bg)

    def test_spin_box(self):
        spin = SpinBox(1, 1, value=4)
        self.assertEqual(self.shown("spinBox", spin), {"bg", "fg", "border", "arrow"})
        self.assertEqual(self.shown("spinBox", spin, True), {"bg", "fg", "focus"})
        scr = Screen(COLS, ROWS)
        spin.draw(scr, palette(input={"bg": "#990002"}), None, False)
        self.assertIn("#990002", scr.bg)

    def test_segmented(self):
        seg = Segmented(1, 1, ["a", "b"])
        self.assertEqual(self.shown("segmented", seg), {"bg", "border", "dim", "selBg", "selFg"})
        self.assertEqual(self.shown("segmented", seg, True),
                         {"bg", "borderFocus", "dim", "focusBg", "focusFg"})
        seg.disabled = True
        self.assertEqual(self.shown("segmented", seg), {"bg", "disabled"})

    def test_slider_and_stepper(self):
        slider = Slider(1, 1, value=50)
        self.assertEqual(self.shown("slider", slider), {"bg", "fill", "knob", "trough", "dim"})
        self.assertEqual(self.shown("slider", slider, True),
                         {"bg", "fill", "knob", "trough", "focusFg"})
        steps = Stepper(1, 1, 40, steps=["a", "b", "c"], current=1)
        self.assertEqual(self.shown("stepper", steps) - {"text"},       # "text": blank cells
                         {"bg", "dim", "done", "activeBg", "activeFg"})

    def test_the_text_of_a_danger_button(self):
        button = Button(1, 1, "&Delete", variant="danger")
        self.assertEqual(self.shown("button", button), {"dangerBg", "dangerFg"})
        self.assertEqual(themes.part(None, "button", "dangerFg"), "#ffffff")


if __name__ == "__main__":
    unittest.main()

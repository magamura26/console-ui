"""
themeparts.py: theme parts, in two views.

"Messages and choices", the view on entry, shows the four kinds of message
box, toast and log line side by side, and the choice widgets in their
states. The boxes and toasts are painted in place by
``dialogs.draw_message_box`` and ``dialogs.draw_toast``: no dialog is open.
The checkbox above them takes the colours of the parts away and gives them
back.

"Without and with parts" shows the same widgets twice. Both columns hold the
same table, list, input, button and progress bar. The
left column is drawn with the palette of the current theme stripped of its
``"parts"``: every slot falls back to the role in the catalogue. The right
column is drawn with the same palette plus a small ``"parts"`` object (the
theme's own parts, then the ones set here), and its second list is a widget
whose ``part`` is ``"demoSide"``, a part registered with
``themes.register_part("demoSide", like="list")``. Switch the theme in the
menu: both columns follow it, and only the right one has parts.

Under both views:

* the origin line: the part of the focused widget and, for each of its
  slots, where the value comes from (``themes.part_origin``): the palette's
  own parts, the part it is like (``themes.like_of``), or the catalogue.
  Each column answers with its own palette.
* "Save as my theme": the right column's palette, written with
  ``themes.save_theme`` into the user's theme folder (``themes.user_dir()``)
  as ``demo-parts.json``; ``themes.refresh()`` then lists it in the theme
  menu. With no folder (``user_dir()`` is ``""``) nothing is written. The
  page never writes into the bundled theme folder.
* the theme builder's command, ``contheme``. The page does not start it.
"""
import os

from console_ui import i18n, themes
from console_ui.dialogs import (ICONS, draw_message_box, draw_toast, message_box_size,
                                toast_width)
from console_ui.forms import StatusLog
from console_ui.widgets import (Button, Checkbox, ListBox, ProgressBar, RadioGroup, Slider,
                                Table, TextInput, Toggle, Widget)
from console_ui.widgets_input import CheckList, SpinBox
from console_ui.widgets_layout import Flex, Segmented, Tabs
from console_ui.widgets_wizard import Stepper

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["ThemePartsPage", "PAGE", "DEMO_PARTS", "DEMO_THEME_KEY", "BUILDER_COMMAND",
           "KindSamples", "ChoiceStates", "PartsFlex", "origin_text", "save_mine"]

RED, AMBER, GREEN, BLUE = "#e04848", "#d9a400", "#1f6b35", "#1d4f91"
WHITE, BLACK = "#ffffff", "#000000"

#: The slots the parts of this page set. A value is a role of the current
#: theme or a colour; a kind of message has colours that no theme changes.
DEMO_PARTS = {
    "tableHead": {"bg": "accent", "fg": "accentFg", "sort": "accentFg"},
    "table": {"selBg": "accent", "selFg": "accentFg"},
    # borderFocus is set for "list" only: "demoSide" takes it from there ("like").
    "list": {"selBg": "accent", "selFg": "accentFg", "borderFocus": "success"},
    "input": {"bg": "winBg2", "focus": "success"},
    "button": {"bg": "accent", "fg": "accentFg"},
    "progress": {"fill": "success", "trough": "winBg2"},
    # Only the widgets whose ``part`` is "demoSide"; the other lists keep "list".
    "demoSide": {"bg": "selBg", "fg": "selFg", "selBg": "accent", "selFg": "accentFg"},
    # A message box, a toast and a log line of each kind. A slot that is not
    # named here comes from "dialog", "toast" or "log".
    "dialog.info": {"bg": BLUE, "border": WHITE, "dim": WHITE, "icon": WHITE,
                    "titleBg": WHITE, "titleFg": BLUE},
    "dialog.success": {"bg": GREEN, "border": WHITE, "dim": WHITE, "icon": WHITE,
                       "titleBg": WHITE, "titleFg": GREEN},
    "dialog.warning": {"bg": AMBER, "border": BLACK, "dim": BLACK, "icon": BLACK,
                       "titleBg": BLACK, "titleFg": AMBER},
    "dialog.danger": {"bg": RED, "border": WHITE, "dim": BLACK, "icon": BLACK,
                      "titleBg": WHITE, "titleFg": BLACK},
    "toast": {"fg": "text"},                    # the text of every kind ...
    "toast.danger": {"bg": RED, "border": WHITE, "icon": BLACK, "fg": BLACK},   # ... but this
    "log.warning": {"bg": AMBER, "fg": BLACK},
    "log.danger": {"bg": RED, "fg": BLACK},
    # "choice" is the template of checkbox, radio and toggle.
    "choice": {"mark": "success", "focusFg": "success", "borderFocus": "success"},
    "toggle": {"onBg": GREEN, "onFg": WHITE},
    "checkList": {"mark": "success"},
    "segmented": {"selBg": "accent", "selFg": "accentFg"},
    "slider": {"fill": "success", "knob": "success", "focusFg": "success"},
    "stepper": {"activeBg": GREEN, "activeFg": WHITE},
}

#: The parts this page registers, and the part each one is like.
LIKES = {"demoSide": "list"}

#: The file name (without ``.json``) that "Save as my theme" writes.
DEMO_THEME_KEY = "demo-parts"
#: The command of the theme builder, named on the page and never started.
BUILDER_COMMAND = "contheme"

for _name, _like in LIKES.items():
    themes.register_part(_name, like=_like)
# The same check a theme file's "parts" gets: a typing mistake fails here.
themes.check_parts(__name__, DEMO_PARTS)

#: origin of ``themes.part_origin`` -> its i18n key, in the order shown.
ORIGINS = (("theme", "own"), ("like", "like"), ("default", "catalogue"))


def bare(t):
    """``t`` without parts: what a theme file without ``"parts"`` gives."""
    return themes.Palette(t)


def with_parts(t):
    """``t`` with its own parts and ``DEMO_PARTS`` on top."""
    p = themes.Palette(t)
    merged = {name: dict(slots) for name, slots in (getattr(t, "parts", None) or {}).items()}
    for name, slots in DEMO_PARTS.items():
        merged.setdefault(name, {}).update(slots)
    p.parts = merged
    return p


def same(t):
    """``t`` as it is: the palette of everything outside the two views."""
    return t


class PartsFlex(Flex):
    """A ``Flex`` that draws its children with another palette."""

    def __init__(self, *args, palette=bare, **kw):
        super().__init__(*args, **kw)
        self.palette = palette

    def draw(self, scr, t, app, focused):
        super().draw(scr, self.palette(t), app, focused)


def origin_text(widget, palette):
    """One line: the part ``widget`` paints with and where each of its slots
    comes from under ``palette``."""
    t = i18n.t
    # A widget's own ``part`` wins over its class's ``PART``.
    name = (widget.part or widget.PART) if isinstance(widget, Widget) else None
    if not name or name not in themes.part_names():
        return t("demo.themeparts.origin.none")
    groups = {origin: [] for origin, _key in ORIGINS}
    for slot in themes.slots_of(name):
        _value, origin = themes.part_origin(palette, name, slot)
        groups[origin].append(slot)
    like = themes.like_of(name)
    label = t("demo.themeparts.origin.registered", name=name, like=like) if like else name
    shown = [t("demo.themeparts.origin." + key, slots=" ".join(groups[origin]),
               like=like or "")
             for origin, key in ORIGINS if groups[origin]]
    return t("demo.themeparts.origin.line", part=label, groups=" · ".join(shown))


class OriginLine(Line):
    """The origin line: follows the focus on every draw."""

    def __init__(self, page):
        super().__init__(role="text")
        self.page = page

    def draw(self, scr, t, app, focused):
        widget = app.focused() if app is not None else None
        self.set_text(origin_text(widget, self.page.palette_of(widget)(app.palette)))
        super().draw(scr, t, app, focused)


def _bundled_dir():
    return os.path.join(os.path.dirname(os.path.abspath(themes.__file__)), "themes")


def save_mine(app):
    """Write the right column's palette into the user's theme folder and list
    it again. Returns the path, or None when nothing was written."""
    t = i18n.t
    folder = themes.user_dir()
    if not folder:
        app.toast(t("demo.themeparts.save.nofolder"), "warning")
        return None
    if os.path.normcase(os.path.abspath(folder)) == os.path.normcase(_bundled_dir()):
        app.toast(t("demo.themeparts.save.bundled"), "warning")
        return None
    base = app.palette
    palette = with_parts(base)
    palette.syntax = getattr(base, "syntax", None)
    name = t("demo.themeparts.save.name", name=base.get("name", app.theme_key))
    path = os.path.join(folder, DEMO_THEME_KEY + ".json")
    try:
        path = themes.save_theme(path, palette, name=name)
    except (OSError, ValueError) as exc:
        app.toast(t("demo.themeparts.save.failed", error=getattr(exc, "strerror", None) or exc),
                  "danger")
        return None
    themes.refresh()
    parts = len(themes.dump_theme(palette).get("parts", {}))
    app.toast(t("demo.themeparts.save.done", path=path, n=parts), "success")
    return path


class KindSamples(Widget):
    """The four kinds of message box and, below them, of toast, side by side,
    painted in place."""

    stretch = "both"
    min_wh = (40, 12)               # a box, a toast and the shadow of each

    def __init__(self):
        super().__init__(0, 0, 80, 12, focusable=False)

    def draw(self, scr, t, app, focused):
        tr = i18n.t
        scr.fill(self.x, self.y, self.w, self.h, " ", "text", "winBg")
        step = self.w // len(themes.KINDS)
        ok = (tr("dialog.ok"),)
        with scr.clip(self.x, self.y, self.w, self.h):
            for i, kind in enumerate(themes.KINDS):
                x = self.x + i * step
                title = tr("demo.themeparts.kind." + kind)
                lines = [themes.kind_part("dialog", kind), tr("demo.themeparts.say." + kind)]
                h = message_box_size(title, lines, ok, ICONS[kind])[1]
                draw_message_box(scr, x, self.y, step - 2, h, title, lines, ok,
                                 icon=ICONS[kind], role=kind, t=t)
                text = themes.kind_part("toast", kind)
                draw_toast(scr, x, self.y + h + 1, min(step - 2, toast_width(text, kind)), text,
                           kind, t=t)


class ChoiceStates(Widget):
    """A table of the choice widgets, a column for each state, all painted at
    once. The widgets here take no input."""

    stretch = "both"
    min_wh = (30, 9)
    HEADS = ("off", "on", "focused", "disabled")
    LABEL = 11

    def __init__(self):
        super().__init__(0, 0, 60, 9, focusable=False)
        label = i18n.t("demo.themeparts.choice")
        seg = ["A", "B"]
        off = Checkbox(0, 0, label, True, disabled=True)
        # (name, a widget for each head or None; the third is painted focused)
        self.rows = (
            ("Checkbox", (Checkbox(0, 0, label), Checkbox(0, 0, label, True),
                          Checkbox(0, 0, label, True), off)),
            ("RadioGroup", (RadioGroup(0, 0, [label], sel=-1), RadioGroup(0, 0, [label]),
                            RadioGroup(0, 0, [label]), None)),
            ("Toggle", (Toggle(0, 0), Toggle(0, 0, on=True), Toggle(0, 0, on=True), None)),
            ("Segmented", (Segmented(0, 0, seg), Segmented(0, 0, seg, sel=1),
                           Segmented(0, 0, seg, sel=1), Segmented(0, 0, seg, disabled=True))),
            ("Slider", (Slider(0, 0, value=0, w=12), Slider(0, 0, value=70, w=12),
                        Slider(0, 0, value=70, w=12), None)),
            ("SpinBox", (SpinBox(0, 0, w=9), SpinBox(0, 0, w=9, value=42),
                         SpinBox(0, 0, w=9, value=42), None)),
        )
        self.steps = Stepper(0, 0, 40, steps=["A", "B", "C"], current=1)

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", "text", "winBg")
        step = max(1, (self.w - self.LABEL) // len(self.HEADS))
        left = self.x + self.LABEL
        with scr.clip(self.x, self.y, self.w, self.h):
            for i, head in enumerate(self.HEADS):
                scr.text(left + i * step, self.y, i18n.t("demo.themeparts.state." + head),
                         "label", "winBg", clip=step - 1, ellipsis=True)
            for r, (name, cells) in enumerate(self.rows):
                y = self.y + 1 + r
                scr.text(self.x, y, name, "textDim", "winBg")
                for i, w in enumerate(cells):
                    if w is not None:
                        w.x, w.y = left + i * step, y
                        with scr.clip(w.x, y, step - 1, 1):
                            w.draw(scr, t, app, self.HEADS[i] == "focused")
            y = self.y + 1 + len(self.rows)
            scr.text(self.x, y, "Stepper", "textDim", "winBg")
            self.steps.x, self.steps.y = left, y
            self.steps.w = max(1, self.w - self.LABEL)
            self.steps.draw(scr, t, app, False)


def _column(palette, title, side):
    t = i18n.t
    cols = [{"title": t("demo.themeparts.col.name"), "w": 14},
            {"title": t("demo.themeparts.col.state"), "w": 10}]
    rows = [["alpha", "ready"], ["beta", "running"], ["gamma", "stopped"], ["delta", "ready"]]
    table = Table(0, 0, cols, rows, w=30, h=7)
    lst = ListBox(0, 0, ["one", "two", "three"], w=30, h=4)
    side_list = ListBox(0, 0, ["one", "two", "three"], w=30, h=4)
    if side:
        side_list.part = "demoSide"
    field = TextInput(0, 0, w=30, value=t("demo.themeparts.field"))
    button = Button(0, 0, t("demo.themeparts.button"))
    bar = ProgressBar(0, 0, value=65, w=30)
    head = Line(title, role="title")
    row = Flex(orientation="h", gap=2, children=[button, bar], sizes=["auto", "1fr"])
    kids = [head, table, lst, side_list, field, row]
    flex = PartsFlex(orientation="v", fill=True, gap=1, children=kids,
                     sizes=[1, 7, 4, 4, 1, 1], palette=palette)
    return flex, (table, lst, side_list, field, button)


class ThemePartsPage(DemoPage):
    """The kinds of message and the choices, and two columns of the same
    widgets; see the module text."""

    title = "@demo.themeparts.title"
    help = "@demo.themeparts.help"
    min_size = (70, 27)

    columns = kinds = ()
    save_button = tabs = coloured = None

    def _kinds_palette(self, t):
        return (with_parts if self.coloured.checked else bare)(t)

    def _kinds_view(self):
        """The view on entry."""
        t = i18n.t
        # The page object outlives its widgets (a language switch builds them again).
        self.coloured = Checkbox(0, 0, t("demo.themeparts.coloured"),
                                 self.coloured is None or self.coloured.checked)
        note = Line(t("demo.themeparts.note", n=len(themes.PARTS)), role="textMuted")
        top = Flex(orientation="h", gap=2, children=[self.coloured, note], sizes=["auto", "1fr"])
        log = StatusLog(0, 0, 30, 6, title=t("demo.themeparts.log"))
        for kind in themes.KINDS:
            log.append(kind, "%-12s %s" % (themes.kind_part("log", kind),
                                           t("demo.themeparts.say." + kind)))
        checks = CheckList(0, 0, ["CheckList", "one", "two", "three"], checked=(0, 1, 2), h=5)
        self.kinds = (checks,)
        left = Flex(orientation="v", children=[log, checks], sizes=[6, "1fr"])
        lower = Flex(orientation="h", gap=2, children=[left, ChoiceStates()], sizes=["2fr", "3fr"])
        samples = PartsFlex(orientation="v", children=[KindSamples(), lower],
                            sizes=[12, "1fr"], palette=self._kinds_palette)
        return Flex(orientation="v", fill=True, children=[top, samples], sizes=[1, "1fr"])

    def content(self, app):
        t = i18n.t
        kinds = self._kinds_view()
        left, left_kids = _column(bare, t("demo.themeparts.without"), side=False)
        right, right_kids = _column(with_parts, t("demo.themeparts.with"), side=True)
        self.columns = ((left_kids, bare), (right_kids, with_parts))
        save = self.save_button = Button(0, 0, t("demo.themeparts.save"), on_activate=save_mine)
        save.tooltip = "themes.save_theme(os.path.join(themes.user_dir(), name), palette)"
        builder = Line(t("demo.themeparts.builder", command=BUILDER_COMMAND), role="textMuted")
        bottom = Flex(orientation="h", gap=2, children=[save, builder], sizes=["auto", "1fr"])
        body = Flex(orientation="h", gap=2, fill=True, children=[left, right],
                    sizes=[None, None])
        self.tabs = Tabs(0, 0, 60, 20, pages=[(t("demo.themeparts.view.kinds"), [kinds]),
                                              (t("demo.themeparts.view.columns"), [body])],
                         sel=self.tabs.sel if self.tabs else 0)
        return [Backdrop(),
                Flex(orientation="v", fill=True, sizes=["1fr", 1, 1],
                     children=[self.tabs, OriginLine(self), bottom])]

    def palette_of(self, widget):
        """The palette function ``widget`` is painted with (``same`` outside
        both views)."""
        if any(widget is kid for kid in self.kinds):
            return self._kinds_palette
        for kids, palette in self.columns:
            if any(widget is kid for kid in kids):
                return palette
        return same


PAGE = PageInfo("themeparts", order=67, title="@demo.themeparts.title",
                blurb="@demo.themeparts.blurb", factory=ThemePartsPage,
                tags=("theme", "parts", "slots", "palette", "register_part", "part_origin",
                      "message box", "toast", "log", "kind", "draw_message_box", "draw_toast",
                      "save_theme", "user_dir", "contheme"))

"""The examples of ConTheme: real widgets that paint with the draft.

Every function returns the widgets of one tab. An example widget keeps the
part the framework gives it (``Widget.PART``); the one list that stands for
an application's own part is the sidebar, a part registered here like the
list (``themes.register_part("sidebar", like="list")``) and shown beside a
plain list. The message boxes and the toasts are painted in place with the
framework's own draw functions: nothing is open while their colours change.

:func:`target_at` and :func:`target_of` answer what a click or Enter on an
example selects in the editor's list: ``("slot", part, slot)`` or
``("role", name)``, or None.
"""
import datetime

from console_ui import themes
from console_ui.dialogs import (ICONS, draw_message_box, draw_toast, message_box_size,
                                toast_width)
from console_ui.forms import StatusLog
from console_ui.widgets import (Button, Checkbox, DatePicker, Label, ListBox,
                                ProgressBar, RadioGroup, Select, Slider, Table, TextInput,
                                Toggle, Widget)
from console_ui.widgets_data import PropertyGrid, Tree
from console_ui.widgets_input import CheckList, ComboBox, PasswordInput, SpinBox
from console_ui.widgets_layout import Flex, Grid, Segmented, Tabs
from console_ui.widgets_window import Desk, Window
from console_ui.widgets_wizard import Stepper

from .text import t

#: The application's own part: a list that a theme can colour apart from
#: every other list. Registering it again with the same content is allowed.
SIDEBAR = "sidebar"
themes.register_part(SIDEBAR, like="list")

#: The tabs of the examples, in order.
TAB_PAGE, TAB_FORM, TAB_WINDOWS, TAB_TEXT, TAB_DIALOG, TAB_CHOICES = range(6)

# The level of each line of the log example -> its kind.
_LEVELS = {"info": "info", "ok": "success", "warn": "warning", "error": "danger"}


def tabs_of(part):
    """The tabs that hold a sample of ``part``, the one to open first; () for
    a part whose sample does not decide what is shown."""
    base = part.partition(".")[0]
    if base in ("dialog", "toast"):
        return (TAB_DIALOG,)
    if base == "log":
        return (TAB_PAGE,)
    if part in ("choice", "checkbox", "radio"):
        return (TAB_CHOICES, TAB_FORM)
    if part in ("toggle", "checkList", "spinBox", "segmented", "slider", "stepper"):
        return (TAB_CHOICES,)
    return ()

#: The roles the "Text" tab shows, each on winBg and on winBg2.
TEXT_ROLES = ("text", "textDim", "textMuted", "label", "link", "hotkey",
              "success", "warning", "danger", "info", "secondary")


class RoleLabel(Label):
    """A caption in one role on one background role, ``w`` cells wide (the
    whole width painted, so a column of them is one surface). Its target is
    its role: a click selects the role in the list."""

    def __init__(self, text, role, bg="winBg", w=20):
        super().__init__(0, 0, text, role)
        self.bg = bg
        self.w = w

    def cache_rect(self):
        return self.x, self.y, self.x + self.w, self.y + 1

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, 1, " ", self.role, self.bg)
        scr.text(self.x + 1, self.y, self.text_, self.role, self.bg, 0,
                 clip=max(0, self.w - 1))


class FocusedButton(Button):
    """A button that is always drawn as the focused one: the focused state
    beside the others, without taking the focus."""

    def __init__(self, label):
        super().__init__(0, 0, label)
        self.focusable = False

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, True)


def _focused(cls):
    """``cls`` as ``FocusedButton`` is to Button: always drawn focused, never
    a focus stop."""
    class Focused(cls):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            self.focusable = False

        def draw(self, scr, t, app, focused):
            super().draw(scr, t, app, True)

    Focused.__name__ = "Focused" + cls.__name__
    return Focused


FocusedCheckbox = _focused(Checkbox)
FocusedRadioGroup = _focused(RadioGroup)
FocusedToggle = _focused(Toggle)
FocusedSegmented = _focused(Segmented)
FocusedSlider = _focused(Slider)
FocusedSpinBox = _focused(SpinBox)
FocusedCheckList = _focused(CheckList)


class BoxSample(Widget):
    """A message box of one kind (None: without a kind), painted in place by
    the function that paints the real one. It takes no input; the last column
    of its rect is for the shadow."""

    stretch = "w"
    HIGH = 7                        # the box and its shadow

    def __init__(self, kind):
        super().__init__(0, 0, 24, self.HIGH, focusable=False, frame="none")
        self.message_kind = kind
        self.part = themes.kind_part("dialog", kind)

    def draw(self, scr, pal, app, focused):
        title, lines = self.part, [t("ex.box.text")]
        buttons = (t("dlg.ok"), t("dlg.cancel"))
        icon = ICONS[self.message_kind or "info"]
        w, h = message_box_size(title, lines, buttons, icon, pad=6, min_w=24)
        draw_message_box(scr, self.x, self.y, min(w, self.w - 1), h, title, lines, buttons, 0,
                         icon=icon, role=self.message_kind, t=pal)


class ToastSample(Widget):
    """A toast of one kind that stays, painted in place."""

    stretch = "w"
    HIGH = 4                        # the toast and its shadow

    def __init__(self, kind):
        super().__init__(0, 0, 16, self.HIGH, focusable=False, frame="none")
        self.message_kind = kind
        self.part = themes.kind_part("toast", kind)

    def draw(self, scr, pal, app, focused):
        text = t("ex.kind." + self.message_kind)
        draw_toast(scr, self.x, self.y, min(toast_width(text, self.message_kind), self.w - 1),
                   text, self.message_kind, t=pal)


class _Node:
    def __init__(self, label, kids=()):
        self.label = label
        self.children = [_Node(k) for k in kids]


def page_example():
    """A sidebar list and a plain list, a table with its head and a selected
    row, a tree, a log and a progress bar. The lists hold more items than
    they show, so their scroll bars are drawn."""
    items = list(t("ex.items"))
    side = ListBox(0, 0, items, sel=1, w=22, h=6)
    side.part = SIDEBAR
    plain = ListBox(0, 0, items, sel=1, w=22, h=6)
    cols = [{"title": c, "w": w} for c, w in zip(t("ex.cols"), (8, 14, 5, 9))]
    cols[2]["align"] = "right"
    table = Table(0, 0, cols, [list(r) for r in t("ex.rows")], w=42, h=8)
    table.sel, table.sort_col = 2, 1
    roots = [_Node(name, kids) for name, kids in t("ex.tree")]
    tree = Tree(0, 0, w=30, h=6, roots=roots, label=lambda n: n.label)
    tree.frame = "box"
    tree.expand(roots[0])
    log = StatusLog(0, 0, 40, 7, title=t("ex.log.title"))
    for role, line in t("ex.log"):
        log.append(role, line)
    bar = ProgressBar(0, 0, value=62, w=30)
    lists = Flex(orientation="v", children=[Label(0, 0, t("ex.sidebar"), "textDim"), side,
                                            Label(0, 0, t("ex.list"), "textDim"), plain],
                 sizes=[1, "1fr", 1, "1fr"])
    right = Flex(orientation="v", children=[table, tree], sizes=["3fr", "2fr"])
    top = Flex(orientation="h", gap=1, children=[lists, right], sizes=[24, "1fr"])
    return [Flex(orientation="v", fill=True, pad=(0, 1), gap=0, children=[top, log, bar],
                 sizes=["1fr", 7, 1])]


def form_example():
    """Labels and fields of every kind, check boxes, radio buttons, buttons
    in every state (normal, focused, primary, danger, disabled) and a
    property grid."""
    opts = Flex(orientation="h", gap=2, children=[Checkbox(0, 0, t("ex.opt1"), checked=True),
                                                  Checkbox(0, 0, t("ex.opt2"))])
    buttons = Flex(orientation="h", gap=1, children=[
        Button(0, 0, t("ex.btn.default")), FocusedButton(t("ex.btn.focused")),
        Button(0, 0, t("ex.btn.primary"), "primary"), Button(0, 0, t("ex.btn.danger"), "danger"),
        Button(0, 0, t("ex.btn.disabled"), disabled=True)], wrap=True)
    props = PropertyGrid(0, 0, w=40, h=6, items=list(t("ex.props.items")))
    rows = [
        (t("ex.name"), TextInput(0, 0, w=24, value=t("ex.name.value"))),
        (t("ex.password"), PasswordInput(0, 0, w=24, value="secret")),
        (t("ex.server"), ComboBox(0, 0, w=24, options=t("ex.servers"), value=t("ex.servers")[0])),
        (t("ex.mode"), Select(0, 0, list(t("ex.modes")), sel=1, w=24)),
        (t("ex.date"), DatePicker(0, 0, w=14, date=datetime.date(2026, 12, 16))),
        (t("ex.options"), opts),
        (t("ex.level"), RadioGroup(0, 0, list(t("ex.levels")), sel=1)),
        (t("ex.buttons"), buttons),
        (t("ex.props"), props),
    ]
    kids = []
    for caption, widget in rows:
        kids.append(Label(0, 0, caption, "label"))
        kids.append(widget)
    return [Grid(columns=["auto", "1fr"], rows=[1, 1, 1, 1, 1, 1, 3, 2, "1fr"], fill=True,
                 pad=(0, 1), gap=(0, 2), children=kids)]


def windows_example():
    """A desk with two windows, the second one active, and its task bar."""
    files = ListBox(0, 0, list(t("ex.win.items")), sel=0, w=20, h=5)
    files.frame = "none"
    note = Label(0, 0, t("ex.win.note"), "text")
    desk = Desk([Window("files", t("ex.win.files"), files, spot=(0.05, 0.1, 0.55, 0.7)),
                 Window("notes", t("ex.win.notes"), note, spot=(0.9, 0.85, 0.5, 0.45),
                        frame="classic")])
    return [Flex(orientation="v", fill=True, children=[desk], sizes=["1fr"])]


def text_example():
    """The text roles side by side, each on winBg and on winBg2."""
    kids = [RoleLabel(t("ex.text.on_win"), "title", "winBg"),
            RoleLabel(t("ex.text.on_win2"), "title", "winBg2")]
    for role in TEXT_ROLES:
        kids.append(RoleLabel(role, role, "winBg"))
        kids.append(RoleLabel(role, role, "winBg2"))
    return [Grid(columns=["auto", "auto"], fill=True, pad=(1, 2), gap=(0, 0), children=kids)]


def dialog_example(actions):
    """In place: a message box of each kind and one without a kind, and a
    toast of each kind. Under them, as extras, buttons that open a real
    message box of each kind, a confirm, an input box, a toast, a tooltip and
    a dropdown menu. ``actions`` maps the names "info", "success", "warning",
    "danger", "confirm", "input", "toast", "tooltip", "menu" to
    ``callable(app, button)``. A click on one of these buttons selects the
    part it opens, not the part "button"."""
    spec = (("info", "ex.dlg.info", "dialog.info"),
            ("success", "ex.dlg.success", "dialog.success"),
            ("warning", "ex.dlg.warning", "dialog.warning"),
            ("danger", "ex.dlg.danger", "dialog.danger"),
            ("confirm", "ex.dlg.confirm", "dialog.warning"),
            ("input", "ex.dlg.input", "dialog"), ("toast", "ex.dlg.toast", "toast.info"),
            ("tooltip", "ex.dlg.tooltip", "tooltip"), ("menu", "ex.dlg.menu", "menu"))
    buttons = []
    for name, key, part in spec:
        btn = Button(0, 0, t(key), style="brackets")
        btn.example_part = part
        if name == "tooltip":
            btn.tooltip = t("ex.dlg.tip")
        btn.on_activate = (lambda fn, b: (lambda app: fn(app, b)))(actions[name], btn)
        buttons.append(btn)
    first = [BoxSample(kind) for kind in themes.KINDS[:3]]
    second = [BoxSample(kind) for kind in themes.KINDS[3:]] + [BoxSample(None),
                                                               Label(0, 0, "")]
    kids = [Label(0, 0, t("ex.dlg.boxes"), "textDim"),
            Flex(orientation="h", children=first, sizes=["1fr"] * 3),
            Flex(orientation="h", children=second, sizes=["1fr"] * 3),
            Label(0, 0, t("ex.dlg.toasts"), "textDim"),
            Flex(orientation="h", children=[ToastSample(kind) for kind in themes.KINDS],
                 sizes=["1fr"] * len(themes.KINDS)),
            Label(0, 0, t("ex.dlg.hint"), "textDim")]
    # The buttons in rows of their own that fit the smallest screen.
    kids += [Flex(orientation="h", gap=1, children=row, sizes=["auto"] * len(row))
             for row in (buttons[:3], buttons[3:7], buttons[7:])]
    return [Flex(orientation="v", fill=True, pad=(0, 1), gap=0, children=kids,
                 sizes=[1, BoxSample.HIGH, BoxSample.HIGH, 1, ToastSample.HIGH, 1, 1, 1, 1])]


def choice_example():
    """The choice widgets in their states, side by side: off, on, focused and,
    where a widget has it, disabled. Under them a stepper and two check lists,
    the second one focused."""
    label, two = t("ex.choice.label"), ["A", "B"]

    def none():
        return Label(0, 0, "-", "textDim")

    rows = (
        ("checkbox", (Checkbox(0, 0, label), Checkbox(0, 0, label, checked=True),
                      FocusedCheckbox(0, 0, label, checked=True),
                      Checkbox(0, 0, label, checked=True, disabled=True))),
        ("radio", (RadioGroup(0, 0, [label], sel=-1), RadioGroup(0, 0, [label]),
                   FocusedRadioGroup(0, 0, [label]), none())),
        ("toggle", (Toggle(0, 0), Toggle(0, 0, on=True), FocusedToggle(0, 0, on=True), none())),
        ("segmented", (Segmented(0, 0, two), Segmented(0, 0, two, sel=1),
                       FocusedSegmented(0, 0, two, sel=1),
                       Segmented(0, 0, two, disabled=True))),
        ("slider", (Slider(0, 0, value=0, w=12, unit=""), Slider(0, 0, value=70, w=12, unit=""),
                    FocusedSlider(0, 0, value=70, w=12, unit=""), none())),
        ("spinBox", (SpinBox(0, 0, w=9), SpinBox(0, 0, w=9, value=42),
                     FocusedSpinBox(0, 0, w=9, value=42), none())),
    )
    cells = [Label(0, 0, "", "label")]
    cells += [Label(0, 0, t("ex.state." + s), "label")
              for s in ("off", "on", "focused", "disabled")]
    for name, widgets in rows:
        cells.append(Label(0, 0, name, "textDim"))
        cells.extend(widgets)
    table = Grid(columns=["auto"] + ["1fr"] * 4, rows=[1] * (len(rows) + 1), gap=(0, 1),
                 children=cells)
    steps = list(t("ex.steps"))
    stepper = Flex(orientation="h", gap=1, children=[
        Label(0, 0, "stepper", "textDim"), Stepper(0, 0, 40, steps=steps, current=1)],
        sizes=["auto", "1fr"])
    items = list(t("ex.checks"))
    lists = Flex(orientation="h", gap=2, children=[
        Label(0, 0, "checkList", "textDim"),
        CheckList(0, 0, items, checked=(1,), w=16, h=5),
        FocusedCheckList(0, 0, items, checked=(1,), w=16, h=5)],
        sizes=["auto", 16, 16])
    return [Flex(orientation="v", fill=True, pad=(0, 1), gap=1,
                 children=[table, stepper, lists], sizes=[len(rows) + 1, 1, 5])]


def examples(actions, on_change=None):
    """The ``Tabs`` of all examples: Page, Form, Windows, Text, Dialog,
    Choices."""
    pages = [(t("tab.page"), page_example()), (t("tab.form"), form_example()),
             (t("tab.windows"), windows_example()), (t("tab.text"), text_example()),
             (t("tab.dialog"), dialog_example(actions)),
             (t("tab.choices"), choice_example())]
    return Tabs(0, 0, 60, 20, pages=pages, on_change=on_change)


# ---- what an example selects ---------------------------------------------
def _kids(w):
    """The visible children of ``w`` (the class's ``children``: a Tree keeps
    a callable of its own under that name)."""
    hook = getattr(type(w), "children", None)
    if not callable(hook):
        return ()
    try:
        return tuple(hook(w) or ())
    except TypeError:
        return ()


def _inside(w, x, y):
    return w.x <= x < w.x + w.w and w.y <= y < w.y + w.h


def widget_at(roots, x, y):
    """The deepest visible widget under ``(x, y)`` among ``roots`` and their
    children, or None. ``App._hit_test`` answers only for the widgets added
    to the App (the outer layout), so the lookup goes down here."""
    for w in reversed(list(roots)):
        if getattr(w, "hidden", False) or not _inside(w, x, y):
            continue
        deeper = widget_at(_kids(w), x, y)
        return deeper if deeper is not None else w
    return None


def walk(roots):
    """Every widget of ``roots`` and their children, depth first. A Tabs
    gives the widgets of all its pages, not only the shown one."""
    for w in roots:
        yield w
        if isinstance(w, Tabs):
            for _title, ws in w.pages:
                for c in walk(ws):
                    yield c
        else:
            for c in walk(_kids(w)):
                yield c


def _slot(part, prefer="bg"):
    slots = themes.slots_of(part)
    return ("slot", part, prefer if prefer in slots else slots[0])


def target_of(w, x=None, y=None):
    """What a click at ``(x, y)`` on ``w``, or Enter on a focused ``w``
    (no position), selects: ``("slot", part, slot)``, ``("role", name)`` or
    None for a widget that paints with roles only."""
    if w is None:
        return None
    special = getattr(w, "example_part", None)
    if special:
        return _slot(special)
    if isinstance(w, Desk):
        if y is not None:
            if w.bar_rows() and y == w.y + w.h - 1:
                return _slot("taskbar")
            win = w.window_at(x, y)
            if win is not None and y == w.rect(win)[1]:
                return _slot("window", "barBg")
        return _slot("window")
    if isinstance(w, Tabs) and y is not None and y == w.strip_y():
        return _slot("tabs", "title")
    if isinstance(w, Table) and y is not None and y - w.y <= 1:
        return _slot("tableHead")
    if isinstance(w, StatusLog) and y is not None:
        # A line of a level selects the part of its level.
        i = w.top + y - w.y - 1
        if 0 <= i < len(w.lines) and w.lines[i][0] in _LEVELS:
            return _slot(themes.kind_part("log", _LEVELS[w.lines[i][0]]))
    part = getattr(w, "part", None) or getattr(type(w), "PART", None)
    if part:
        if x is not None and x == w.x + w.w - 1 and _scrolls(w):
            return _slot("scrollbar", "thumb")
        return _slot(part)
    role = getattr(w, "role", None)
    if isinstance(w, Label) and role in themes.ROLE_KEYS:
        return ("role", role)
    return None


def _scrolls(w):
    """True when ``w`` is a list that holds more items than it shows: its
    right edge is then the scroll bar."""
    items = getattr(w, "items", None)
    vis = getattr(w, "_vis", None)
    if items is None or not callable(vis):
        return False
    try:
        return len(items) > vis()
    except (TypeError, ValueError):
        return False


def target_at(roots, x, y):
    """What a click at ``(x, y)`` selects among ``roots`` (see
    :func:`target_of`); None when nothing is there or it has no part."""
    return target_of(widget_at(roots, x, y), x, y)


__all__ = ["SIDEBAR", "TEXT_ROLES", "RoleLabel", "FocusedButton", "BoxSample", "ToastSample",
           "page_example", "form_example", "windows_example", "text_example",
           "dialog_example", "choice_example", "examples", "tabs_of", "widget_at", "walk",
           "target_of", "target_at"]

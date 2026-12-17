"""The examples of ConTheme: real widgets that paint with the draft.

Every function returns the widgets of one tab. An example widget keeps the
part the framework gives it (``Widget.PART``); the one list that stands for
an application's own part is the sidebar, a part registered here like the
list (``themes.register_part("sidebar", like="list")``) and shown beside a
plain list.

:func:`target_at` and :func:`target_of` answer what a click or Enter on an
example selects in the editor's list: ``("slot", part, slot)`` or
``("role", name)``, or None.
"""
import datetime

from console_ui import themes
from console_ui.forms import StatusLog
from console_ui.widgets import (Button, Checkbox, DatePicker, Label, ListBox,
                                ProgressBar, RadioGroup, Select, Table, TextInput)
from console_ui.widgets_data import PropertyGrid, Tree
from console_ui.widgets_input import ComboBox, PasswordInput
from console_ui.widgets_layout import Flex, Grid, Tabs
from console_ui.widgets_window import Desk, Window

from .text import t

#: The application's own part: a list that a theme can colour apart from
#: every other list. Registering it again with the same content is allowed.
SIDEBAR = "sidebar"
themes.register_part(SIDEBAR, like="list")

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
    log = StatusLog(0, 0, 40, 5, title=t("ex.log.title"))
    for role, line in t("ex.log"):
        log.append(role, line)
    bar = ProgressBar(0, 0, value=62, w=30)
    lists = Flex(orientation="v", children=[Label(0, 0, t("ex.sidebar"), "textDim"), side,
                                            Label(0, 0, t("ex.list"), "textDim"), plain],
                 sizes=[1, "1fr", 1, "1fr"])
    right = Flex(orientation="v", children=[table, tree], sizes=["3fr", "2fr"])
    top = Flex(orientation="h", gap=1, children=[lists, right], sizes=[24, "1fr"])
    return [Flex(orientation="v", fill=True, pad=(0, 1), gap=0, children=[top, log, bar],
                 sizes=["1fr", 5, 1])]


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
    """Buttons that open a real message box of each kind, a confirm, an
    input box, a toast, a tooltip and a dropdown menu. ``actions`` maps the
    names "info", "success", "warning", "danger", "confirm", "input",
    "toast", "tooltip", "menu" to ``callable(app, button)``. A click on one
    of these buttons selects the part it opens, not the part "button"."""
    spec = (("info", "ex.dlg.info", "dialog"), ("success", "ex.dlg.success", "dialog"),
            ("warning", "ex.dlg.warning", "dialog"), ("danger", "ex.dlg.danger", "dialog"),
            ("confirm", "ex.dlg.confirm", "dialog"), ("input", "ex.dlg.input", "dialog"),
            ("toast", "ex.dlg.toast", "toast"), ("tooltip", "ex.dlg.tooltip", "tooltip"),
            ("menu", "ex.dlg.menu", "menu"))
    kids = [Label(0, 0, t("ex.dlg.hint"), "textDim")]
    for name, key, part in spec:
        btn = Button(0, 0, t(key), style="brackets")
        btn.example_part = part
        if name == "tooltip":
            btn.tooltip = t("ex.dlg.tip")
        btn.on_activate = (lambda fn, b: (lambda app: fn(app, b)))(actions[name], btn)
        kids.append(btn)
    return [Flex(orientation="v", fill=True, pad=(1, 2), gap=0, children=kids,
                 align="start", sizes=[1] + [1] * len(spec))]


def examples(actions, on_change=None):
    """The ``Tabs`` of all examples: Page, Form, Windows, Text, Dialog."""
    pages = [(t("tab.page"), page_example()), (t("tab.form"), form_example()),
             (t("tab.windows"), windows_example()), (t("tab.text"), text_example()),
             (t("tab.dialog"), dialog_example(actions))]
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


__all__ = ["SIDEBAR", "TEXT_ROLES", "RoleLabel", "FocusedButton", "page_example",
           "form_example", "windows_example", "text_example", "dialog_example",
           "examples", "widget_at", "walk", "target_of", "target_at"]

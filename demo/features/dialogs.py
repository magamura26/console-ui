"""
dialogs.py: every dialog on ``App``, one button each.

Messages (``message_box`` in its four kinds, ``confirm``, ``choose`` with a
live theme preview through ``on_highlight``), input and files
(``input_box`` plain and masked, ``file_dialog`` in its three modes and a
``PathField`` that holds the repository's folder),
pickers (``command_palette``, ``help_popup``, ``popup_list`` and
``popup_calendar`` anchored under their button, and a dialog built from
scratch on ``app.modal`` that also closes by itself after ``MODAL_SECONDS``
through ``finished=``) and a toast in each role. What a dialog returns is
written to a ``StatusLog``.

``dialogs.form_dialog`` and ``menus.popup_menu`` (checked, disabled and
submenu rows) have a button each, and so has ``dialogs.progress_dialog``:
it starts a made-up copy job that ``tick`` moves by ``app.clock()``, with
Pause, Background (the button then brings the box back) and Cancel.

The hover box shows the three tooltip forms (a string, a list of lines, a
function called each time) and a pad with a right-click menu; the results
log has one too. ``enter`` turns ``app.hover`` on and ``leave`` puts it
back; a ``Toggle`` switches it while the page is up.

Hover tooltips are found by the app among its top-level widgets only, and
the whole page is one ``Grid``. So the grid's own tooltip is a function
that walks ``child_at`` down to the deepest child under the pointer that
has a tooltip; the pointer position comes from ``app.mouse_capture``,
which the page chains in ``enter`` and restores in ``leave``.
"""
import datetime
import os
import time

from console_ui import App, i18n
from console_ui.dialogs import ProgressDialog, form_dialog, progress_dialog
from console_ui.forms import StatusLog
from console_ui.menus import popup_menu
from console_ui.pathfield import PathField
from console_ui.screen import display_width
from console_ui.themes import THEMES, ordered
from console_ui.widgets import Button, Checkbox, Label, Toggle, Widget
from console_ui.widgets_layout import Flex, Grid

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["DialogsPage", "RightClickPad", "ResultLog", "DIALOGS", "TOASTS", "ROLES", "PAGE"]

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Toast roles, in button order.
TOASTS = ("info", "success", "warning", "danger")
#: Roles offered by the custom modal.
ROLES = ("accent", "info", "success", "warning", "danger")
#: Seconds after which the custom modal closes by itself (``finished``).
MODAL_SECONDS = 20
#: The made-up copy job: (file name, bytes), and the bytes it moves a second.
JOB_FILES = (("photos.zip", 40 * 2 ** 20), ("report.pdf", 12 * 2 ** 20),
             ("music.flac", 44 * 2 ** 20))
JOB_RATE = 8 * 2 ** 20
#: What the form's path field completes from (no file system is read).
FORM_PATHS = ("/srv/backup/", "/srv/media/", "/var/log/")


def _t(key, **kw):
    return i18n.t("demo.dialogs." + key, **kw)


def _lines(key):
    return _t(key).split("\n")


# --------------------------------------------------------------------------- #
# The dialogs. Each is fn(page, app, button) -> result; button is the widget
# that was pressed (popups open under it).
# --------------------------------------------------------------------------- #
def _message(kind, buttons):
    def run(page, app, button):
        return app.message_box(kind, _t("msg.%s.title" % kind), _lines("msg.%s.text" % kind),
                               buttons=tuple(_t("b." + b) for b in buttons))
    return run


def _confirm(page, app, button):
    return app.confirm(_t("confirm.title"), _t("confirm.text"))


def _choose(page, app, button):
    keys = ordered()
    start = app.theme_key
    sel = keys.index(start) if start in keys else 0

    def preview(i):
        app.set_theme(keys[i])
        page.status.set_text(_t("highlight", name=THEMES[keys[i]]["name"]))

    idx = app.choose(_t("choose.title"), [THEMES[k]["name"] for k in keys], sel=sel,
                     on_highlight=preview)
    if idx is None:
        app.set_theme(start)
    page.status.set_text(_t("ready"))
    return None if idx is None else keys[idx]


def _input(page, app, button):
    return app.input_box(_t("input.title"), _t("input.prompt"), value="svc-007")


def _masked(page, app, button):
    got = app.input_box(_t("masked.title"), _t("masked.prompt"), masked=True)
    return None if got is None else _t("masked.result", n=len(got))


def _filters():
    return [(_t("filter.python"), "*.py"), (_t("filter.text"), "*.md;*.txt;*.json"),
            (_t("filter.any"), "*.*")]


def _open(page, app, button):
    return app.file_dialog(_t("open.title"), start=HERE, mode="open", filters=_filters())


def _save(page, app, button):
    # a name that exists: the dialog warns, and asks before it returns it.
    # Nothing is written.
    return app.file_dialog(_t("save.title"), start=HERE, mode="save", filters=_filters(),
                           name="README.md", ask_overwrite=True)


def _folder(page, app, button):
    return app.file_dialog(_t("folder.title"), start=HERE, mode="dir")


def _palette(page, app, button):
    def ran(name, fn):
        def go(a):
            page.log.append("info", _t("cmd.ran", name=name))
            fn(a)
        return go

    def next_theme(a):
        keys = ordered()
        k = keys.index(a.theme_key) if a.theme_key in keys else -1
        a.set_theme(keys[(k + 1) % len(keys)])

    cmds = [(_t("cmd.toast"), ran(_t("cmd.toast"), lambda a: a.toast(_t("toast.text.info"))), ""),
            (_t("cmd.theme"), ran(_t("cmd.theme"), next_theme), ""),
            (_t("cmd.calendar"), ran(_t("cmd.calendar"),
                                     lambda a: page.run(a, "calendar", button)), ""),
            (_t("cmd.clear"), ran(_t("cmd.clear"), lambda a: page.log.clear()), "")]
    return app.command_palette(cmds, title=_t("palette.title"))


def _keys(page, app, button):
    # every action with its keys; a change applies at once, nothing is saved
    return app.keys_dialog(save=False)


def _helppop(page, app, button):
    return app.help_popup(_lines("helppop.text"), title=_t("helppop.title"))


def _list(page, app, button):
    items = _lines("list.items")
    idx = app.popup_list(button.x, button.y + 1, None, items)
    return None if idx is None else items[idx]


def _calendar(page, app, button):
    start = page.state.get("date") or datetime.date(2026, 12, 6)
    got = app.popup_calendar(button.x, button.y + 1, start)
    if got is not None:
        page.state["date"] = got
        return got.isoformat()
    return None


def role_picker(app, sel=0, seconds=None):
    """A dialog drawn from scratch on ``app.modal``: five swatches, the
    arrow keys move, Enter or a click takes one, Esc cancels. With
    ``seconds`` it also closes by itself after that long: ``finished`` is
    asked between events and ends the modal without a key. Returns the role
    name, or None."""
    state = {"sel": max(0, min(int(sel), len(ROLES) - 1))}
    finished = None
    if seconds:
        clock = getattr(app, "clock", None) or time.monotonic
        deadline = clock() + seconds

        def finished():
            return clock() >= deadline
    hint = _t("modal.hint.timed", n=seconds) if seconds else _t("modal.hint")
    sw, gap = 8, 2

    def geom(scr):
        w = min(scr.cols, max(len(ROLES) * sw + (len(ROLES) - 1) * gap + 6,
                              display_width(_t("modal.title")) + 6))
        h = min(scr.rows, 10)
        return (scr.cols - w) // 2, (scr.rows - h) // 2, w, h

    def swatch_x(x, w, i):
        row = len(ROLES) * sw + (len(ROLES) - 1) * gap
        return x + (w - row) // 2 + i * (sw + gap)

    def draw(scr):
        x, y, w, h = geom(scr)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, "accent", "winBg2", "single")
        scr.text_center(x, y, w, " " + _t("modal.title") + " ", "accent", "winBg2",
                        clip=w - 2, ellipsis=True)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", "text", "winBg2")
        for i, role in enumerate(ROLES):
            sx = swatch_x(x, w, i)
            on = i == state["sel"]
            scr.fill(sx, y + 2, sw, 3, "█", role, "winBg2")
            if on:
                scr.text(sx, y + 5, "▀" * sw, "text", "winBg2")
            scr.text_center(sx, y + 6, sw, role, "text" if on else "textMuted", "winBg2",
                            clip=sw)
        scr.text_center(x, y + h - 2, w, hint, "textMuted", "winBg2",
                        clip=w - 2, ellipsis=True)

    def handle(ev):
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN":
                x, y, w, h = geom(app.screen)
                for i in range(len(ROLES)):
                    sx = swatch_x(x, w, i)
                    if sx <= ev[1] < sx + sw and y + 2 <= ev[2] <= y + 6:
                        return ROLES[i]
            return App._CONTINUE
        if ev in ("LEFT", "UP", "SHIFT_TAB"):
            state["sel"] = (state["sel"] - 1) % len(ROLES)
        elif ev in ("RIGHT", "DOWN", "TAB"):
            state["sel"] = (state["sel"] + 1) % len(ROLES)
        elif ev in ("ENTER", " "):
            return ROLES[state["sel"]]
        elif ev in ("ESCAPE", "CTRL_Q", "CTRL_C", "EOF"):
            return None
        return App._CONTINUE

    return app.modal(handle, draw, finished=finished)


def _modal(page, app, button):
    return role_picker(app, page.state.get("role", 0), seconds=MODAL_SECONDS)


def _form(page, app, button):
    def complete(text):
        return [path for path in FORM_PATHS if path.startswith(text)]

    fields = [
        {"kind": "label", "label": _t("form.intro")},
        {"id": "name", "kind": "text", "label": _t("form.name"), "value": "backup-01"},
        {"id": "to", "kind": "path", "label": _t("form.to"), "value": "/srv/",
         "complete": complete},
        {"id": "secret", "kind": "password", "label": _t("form.secret")},
        {"id": "verify", "kind": "check", "label": _t("form.verify"), "value": True},
        {"id": "mode", "kind": "radio", "label": _t("form.mode"), "value": "ask",
         "choices": [(v, _t("form.mode." + v)) for v in ("ask", "overwrite", "skip")]},
        {"id": "mask", "kind": "combo", "label": _t("form.mask"), "value": "*",
         "history": ["*.log", "*.py;*.md", "*"]},
    ]
    got = form_dialog(app, _t("form.title"), fields,
                      validate=lambda v: None if v["name"].strip() else _t("form.noname"))
    if got is None:
        return None
    return _t("form.result", name=got["name"], to=got["to"], mode=got["mode"],
              mask=got["mask"], n=len(got["secret"]))


def _menu(page, app, button):
    state = page.state
    order = state.setdefault("order", "name")

    def sorter(key):
        return {"label": _t("popup." + key), "checked": order == key,
                "action": lambda a: state.__setitem__("order", key)}

    def hidden(a):
        state["hidden"] = not state.get("hidden", False)

    items = [
        {"label": _t("popup.copy"), "hint": "F5"},
        {"label": _t("popup.paste"), "disabled": True},
        "-",
        {"label": _t("popup.hidden"), "checked": state.get("hidden", False),
         "action": hidden},
        {"label": _t("popup.sort"), "submenu": [sorter("name"), sorter("size")]},
    ]
    pick = popup_menu(app, button.x, button.y + 1, items)
    return None if pick is None else pick["label"].replace("&", "")


def _job(page, app, button):
    """Start the made-up copy job, or bring back one that runs out of sight."""
    job = page.state.get("job")
    if job is None:
        job = page.state["job"] = {"moved": 0.0, "at": app.clock(), "paused": False,
                                   "hidden": False}
        page.open_box(app)
    else:
        job["hidden"] = False
        page.box.show()
    return _t("job.started")


#: (key, box, api call shown as the button's tooltip, fn).
DIALOGS = (
    ("info", "messages", "app.message_box('info', title, lines)", _message("info", ("ok",))),
    ("success", "messages", "app.message_box('success', title, lines, buttons)",
     _message("success", ("ok", "undo"))),
    ("warning", "messages", "app.message_box('warning', title, lines, buttons)",
     _message("warning", ("save", "discard", "cancel"))),
    ("danger", "messages", "app.message_box('danger', title, lines, buttons)",
     _message("danger", ("delete", "cancel"))),
    ("confirm", "messages", "app.confirm(title, text)", _confirm),
    ("choose", "messages", "app.choose(title, items, sel, on_highlight)", _choose),
    ("input", "input", "app.input_box(title, prompt, value)", _input),
    ("masked", "input", "app.input_box(title, prompt, masked=True)", _masked),
    ("open", "input", "app.file_dialog(title, start, mode='open', filters)", _open),
    ("save", "input",
     "app.file_dialog(title, start, mode='save', filters, name=, ask_overwrite=True)", _save),
    ("folder", "input", "app.file_dialog(title, start, mode='dir')", _folder),
    ("form", "input", "dialogs.form_dialog(app, title, fields, validate=fn)", _form),
    ("job", "input", "dialogs.progress_dialog(app, title, on_cancel=fn)", _job),
    ("palette", "pickers", "app.command_palette([(label, fn, keys)], title)", _palette),
    ("keys", "pickers", "app.keys_dialog()", _keys),
    ("helppop", "pickers", "app.help_popup(lines, title)", _helppop),
    ("list", "pickers", "app.popup_list(x, y, None, items)", _list),
    ("calendar", "pickers", "app.popup_calendar(x, y, date)", _calendar),
    ("modal", "pickers", "app.modal(handle, draw, finished=fn)", _modal),
    ("menu", "pickers", "menus.popup_menu(app, x, y, items)", _menu),
)


# --------------------------------------------------------------------------- #
class RightClickPad(Widget):
    """A dashed pad with a right-click menu; a left click says where."""

    stretch = "both"
    min_wh = (8, 1)

    def __init__(self, page):
        super().__init__(0, 0, 20, 3, focusable=False)
        self.page = page

    def draw(self, scr, t, app, focused):
        if self.w < 2 or self.h < 1:
            return
        scr.fill(self.x, self.y, self.w, self.h, " ", "textMuted", "winBg")
        if self.h >= 3:
            scr.text(self.x, self.y, "┌" + "╌" * (self.w - 2) + "┐", "border", "winBg")
            for r in range(1, self.h - 1):
                scr.text(self.x, self.y + r, "╎", "border", "winBg")
                scr.text(self.x + self.w - 1, self.y + r, "╎", "border", "winBg")
            scr.text(self.x, self.y + self.h - 1, "└" + "╌" * (self.w - 2) + "┘", "border",
                     "winBg")
        scr.text_center(self.x, self.y + self.h // 2, self.w, _t("pad"), "textDim", "winBg",
                        clip=max(0, self.w - 2), ellipsis=True)

    def on_click(self, app, lx, ly, btn=0):
        if btn != 2:
            self.page.log.append("info", _t("pad.left", x=lx, y=ly))

    def context_menu(self, app, lx, ly):
        page = self.page
        where = "%d,%d" % (lx, ly)

        def toast(a):
            a.toast(_t("menu.toast", x=lx, y=ly), "info")
            page.log.append("info", _t("menu.toast", x=lx, y=ly))

        def copy(a):
            a.copy(where)
            page.log.append("ok", _t("copied", text=where))

        def pick(a):
            page.run(a, "modal", self)

        return [(_t("menu.toast", x=lx, y=ly), toast), (_t("menu.copy"), copy),
                (_t("menu.modal"), pick)]


class ResultLog(StatusLog):
    """The results: a ``StatusLog`` with a right-click menu."""

    def context_menu(self, app, lx, ly):
        def clear(a):
            self.clear()

        def copy(a):
            a.copy("\n".join(text for _role, text in self.lines))

        return [(_t("menu.clear"), clear), (_t("menu.copyall"), copy)]


def _box(title, children, sizes=None, orientation="v", gap=0):
    return Flex(orientation=orientation, frame="box", pad=(0, 1), title=title, gap=gap,
                children=children, sizes=sizes)


class DialogsPage(DemoPage):
    """One button per dialog, toasts, tooltips and a context menu."""

    title = "@demo.dialogs.title"
    help = "@demo.dialogs.help"
    min_size = (76, 20)
    tick_interval = 0.25

    root = log = status = hover = pad = box = folder = None
    buttons = {}

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.buttons = {}
        boxes = {}
        for key, box, api, _fn in DIALOGS:
            b = Button(0, 0, _t("btn." + key), "primary" if key == "info" else "default",
                       self._runner(key))
            b.tooltip = api
            self.buttons[key] = b
            boxes.setdefault(box, []).append(b)
        # a folder that is there: the field shows its mark without a key
        self.folder = PathField(0, 0, value=self.state.get("folder", HERE), mode="dir",
                                label=_t("path"), title=_t("folder.title"),
                                on_change=self._folder_typed)
        self.folder.tooltip = "PathField(x, y, w, value, mode='dir')"
        boxes["input"].append(self.folder)
        cols = [_box(_t("box." + name), boxes[name]) for name in ("messages", "input", "pickers")]

        toasts = []
        for role in TOASTS:
            b = Button(0, 0, _t("toast." + role), style="brackets",
                       on_activate=self._toaster(role))
            b.tooltip = "app.toast(text, %r)" % role
            self.buttons["toast." + role] = b
            toasts.append(b)
        toast_box = Grid(columns=["auto", "auto"], rows=[1, 1], gap=(1, 1), pad=(1, 0, 0, 1),
                         frame="box", title=_t("box.toasts"), children=toasts)

        tip_str = Button(0, 0, _t("hover.str"), style="flat")
        tip_str.tooltip = _t("tip.str")
        tip_list = Checkbox(0, 0, _t("hover.list"), True)
        tip_list.tooltip = [_t("tip.list.1"), _t("tip.list.2"), _t("tip.list.3")]
        tip_call = Label(0, 0, "◷ " + _t("hover.call"), role="accent")
        tip_call.tooltip = self._called
        self.hover = Toggle(0, 0, on=self.state.get("hover", True))
        self.hover.tooltip = _t("tip.hover")
        self.pad = RightClickPad(self)
        left = Flex(orientation="v", children=[
            tip_str, tip_list, tip_call,
            Flex(orientation="h", gap=1, children=[Label(0, 0, _t("hover"), role="label"),
                                                   self.hover], sizes=["auto", 6])],
            sizes=[1, 1, 1, 1])
        hover_box = _box(_t("box.hover"), [left, self.pad], sizes=["auto", "1fr"],
                         orientation="h", gap=2)

        self.log = ResultLog(0, 0, 40, 6, title=_t("results"))
        self.log.lines = self.state.setdefault("log", [])
        self.status = Line(_t("ready"), role="textMuted")

        self.root = Grid(
            fill=True, columns=["1fr", "1fr", "1fr"], rows=[10, 6, "1fr", 1], gap=(0, 1),
            children=cols + [toast_box, hover_box, self.log, self.status],
            cells=[[0, 0], [0, 1], [0, 2], [1, 0], [1, 1, 1, 2], [2, 0, 1, 3], [3, 0, 1, 3]])
        self.root.tooltip = self._tip_at
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    # ---- dialogs ------------------------------------------------------------
    def run(self, app, key, button=None):
        """Open dialog ``key`` (a ``DIALOGS`` key) and log what it returned."""
        for k, _box_, _api, fn in DIALOGS:
            if k == key:
                break
        else:
            raise KeyError(key)
        button = button or self.buttons.get(key)
        result = fn(self, app, button)
        if key == "modal" and result is not None:
            self.state["role"] = ROLES.index(result)
            app.toast(result, result)
        value = repr(result) if not isinstance(result, str) else result
        self.log.append("ok" if result not in (None, False) else "warn",
                        _t("result", name=key, value=value))
        return result

    def _runner(self, key):
        return lambda app: self.run(app, key)

    def _folder_typed(self, value, app):
        self.state["folder"] = value        # kept over a remount

    def _toaster(self, role):
        def go(app):
            app.toast(_t("toast.text." + role), role)
            self.log.append({"info": "info", "success": "ok", "warning": "warn",
                             "danger": "error"}[role], "toast(%r)" % role)
        return go

    # ---- the copy job ---------------------------------------------------------
    def open_box(self, app):
        """The progress box of the running job, showing where it is."""
        job = self.state["job"]

        def cancel(a):
            self._end_job()
            self.log.append("warn", _t("job.cancelled"))

        def pause(a, paused):
            self._advance(a)
            job["paused"] = paused

        def background(a):
            job["hidden"] = True
            self.log.append("info", _t("job.background"))

        self.box = progress_dialog(app, _t("job.title"), on_cancel=cancel, on_pause=pause,
                                   on_background=background)
        self.box.paused = job["paused"]
        self._report()

    def _advance(self, app):
        """Move the job by the time that passed; True when it moved."""
        job = self.state["job"]
        now = app.clock()
        passed, job["at"] = now - job["at"], now
        if job["paused"] or passed <= 0:
            return False
        job["moved"] += passed * JOB_RATE
        return True

    def _report(self):
        moved = self.state["job"]["moved"]
        total = sum(size for _name, size in JOB_FILES)
        left = moved
        for name, size in JOB_FILES:
            if left < size:
                break
            left -= size
        self.box.update(_t("job.file", name=name), min(moved, total), total,
                        speed=JOB_RATE, eta=max(0, total - moved) / JOB_RATE,
                        file_done=min(left, size), file_total=size)

    def _end_job(self):
        self.state.pop("job", None)
        if self.box is not None:
            self.box.close()
            self.box = None

    # ---- tooltips -------------------------------------------------------------
    def _called(self, widget, app):
        n = self.state["asked"] = self.state.get("asked", 0) + 1
        secs = max(0.0, app.clock() - self.state.get("since", app.clock()))
        return _t("tip.call", n=n, secs="%.0f" % secs)

    def _tip_at(self, widget, app):
        """The tooltip of the deepest child under the pointer that has one."""
        pos = self.state.get("pointer")
        if pos is None or self.root is None:
            return None
        x, y = pos
        node, found = self.root, None
        while hasattr(node, "child_at"):
            ch = node.child_at(x - node.x, y - node.y)
            if ch is None:
                break
            if getattr(ch, "tooltip", None):
                found = ch
            node = ch
        if found is None:
            return None
        tip = found.tooltip
        return tip(found, app) if callable(tip) else tip

    def _mouse(self, app, ev):
        if ev[0] in ("MOUSE_MOVE", "MOUSE_DOWN"):
            self.state["pointer"] = (ev[1], ev[2])
        prev = self.state.get("prev_capture")
        return prev(app, ev) if prev is not None else ev

    # ---- life cycle -----------------------------------------------------------
    def enter(self, app):
        self.state["since"] = app.clock()
        self.state["saved_hover"] = app.hover
        self.state["prev_capture"] = app.mouse_capture
        self._capture = self._mouse
        app.mouse_capture = self._capture
        app.set_hover(self.hover.on)    # the terminal learns it now, not at the next run
        if not self.log.lines:
            self.log.append("info", _t("log.hint"))
        job = self.state.get("job")
        if job is not None:             # a remount, or back to the page
            self.open_box(app)
            if job["hidden"]:
                self.box.hide()

    def leave(self, app):
        if isinstance(self.box, ProgressDialog):
            self.box.close()            # first: it chains the capture below
            self.box = None
        app.set_hover(self.state.pop("saved_hover", False))
        prev = self.state.pop("prev_capture", None)
        if app.mouse_capture is getattr(self, "_capture", None):
            app.mouse_capture = prev
        self.state.pop("pointer", None)
        return True

    def tick(self, app, now):
        on = self.hover.on
        if on != self.state.get("hover", True) or app.hover != on:
            self.state["hover"] = on
            app.set_hover(on)
        if self.state.get("job") is None or not self._advance(app):
            return False
        self._report()
        if self.state["job"]["moved"] >= sum(size for _name, size in JOB_FILES):
            self._end_job()
            self.log.append("ok", _t("job.done"))
        return True


PAGE = PageInfo("dialogs", order=100, title="@demo.dialogs.title", blurb="@demo.dialogs.blurb",
                factory=DialogsPage, tags=("modal", "toast", "tooltip", "context menu",
                                           "file dialog", "palette", "form", "progress",
                                           "popup menu"))

"""ConTheme on screen: pick a piece of a theme, change its colour, see every
example follow, save.

Left: everything a theme holds (``Draft.rows()``), with a type-ahead filter,
and under it the colour editor of the selected row. Right: real widgets on
tabs, painted with the draft. The draft is the theme ``"_draft"`` of
``themes.THEMES``; after every change it is registered again and the program
switches to it, so its own menu bar, status bar, key row and dialogs are
examples too. F9 shows the theme the draft started from and back.

The bundled folder (a normal save target) comes from :func:`bundled_dir`, so
a test can point it at a temporary folder.
"""
import os
import re
import textwrap
from collections import namedtuple

from console_ui import config, themes
from console_ui.app import App
from console_ui.dialogs import HotkeyBar
from console_ui.screen import BOLD, display_width
from console_ui.widgets import Button, Label, Slider, Widget, place
from console_ui.widgets_ext import HighlightListBox, SearchInput
from console_ui.widgets_layout import Flex

from . import model, samples
from .text import t

#: The key the draft is registered under in ``themes.THEMES``.
DRAFT_KEY = "_draft"
#: The smallest screen the program draws on; below it one line says so.
MIN_W, MIN_H = 100, 30
#: Beside a slot that can be set and that nothing paints.
NO_EFFECT_MARK = "×"

_HEX = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def bundled_dir():
    """The folder of the themes that ship with the framework (a normal save
    target). One function, so a test can point it somewhere else."""
    return themes._THEME_DIR_PATH


def same_dir(a, b):
    """True when the folders ``a`` and ``b`` are the same one."""
    if not a or not b:
        return False
    a, b = os.path.abspath(a), os.path.abspath(b)
    if os.path.normcase(a) == os.path.normcase(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def parse_colour(text):
    """A typed colour: "#rgb", "#rrggbb" (the "#" may be left out) as
    lower-case "#rrggbb", or a role name (a leading "=" is allowed); None for
    anything else."""
    s = str(text).strip()
    if s.startswith("="):
        s = s[1:].strip()
    m = _HEX.match(s)
    if m:
        h = m.group(1).lower()
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return "#" + h
    if s in themes.ROLE_KEYS:
        return s
    return None


def rgb_of(colour):
    h = colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def hex_of(r, g, b):
    return "#%02x%02x%02x" % (r, g, b)


def fit_middle(text, width):
    """``text`` in at most ``width`` columns (at least one): cut in the middle,
    the longer half at the end, where the name of a folder or file is."""
    if display_width(text) <= width:
        return text

    def take(chars, room):
        out = []
        for ch in chars:
            room -= display_width(ch)
            if room < 0:
                break
            out.append(ch)
        return out

    head = max(0, width - 1) // 3
    tail = max(0, width - 1 - head)
    return "".join(take(text, head)) + "…" + "".join(reversed(take(reversed(text), tail)))


#: One line of the editor's list. ``kind``: "head" (Main theme, Parts),
#: "group" (a role group), "part" (a part heading), "role" or "slot".
#: ``key``: what a selection is remembered by: ("role", name),
#: ("slot", part, slot), ("part", part), ("group", name), ("head", name).
#: ``row``: the ``model.Row`` of a role or slot, else None.
Item = namedtuple("Item", "kind key label row part")


def build_items(draft):
    """The list of the editor for ``draft``: the main theme with its role
    groups, then every part with its slots."""
    items = [Item("head", ("head", "main"), t("list.main"), None, None)]
    group = part = None
    for row in draft.rows():
        if row.kind == "role":
            if row.group != group:
                group = row.group
                items.append(Item("group", ("group", group), group, None, None))
            items.append(Item("role", ("role", row.slot), row.slot, row, None))
            continue
        if part is None:
            items.append(Item("head", ("head", "parts"), t("list.parts"), None, None))
        if row.part != part:
            part = row.part
            items.append(Item("part", ("part", part), part, None, part))
        items.append(Item("slot", ("slot", row.part, row.slot), row.slot, row, row.part))
    return items


def filter_items(items, text):
    """``items`` whose role, part, slot or value contains ``text`` (any
    case), with the headings they sit under. All of them for an empty text."""
    text = text.strip().lower()
    if not text:
        return list(items)

    def hit(it):
        if it.kind == "role":
            return text in it.label.lower() or text in it.row.value.lower()
        if it.kind == "slot":
            return (text in it.label.lower() or text in it.part.lower()
                    or text in ("%s.%s" % (it.part, it.label)).lower()
                    or text in str(it.row.value).lower())
        return False

    out, heads = [], []
    for it in items:
        if it.kind in ("head", "group", "part"):
            if it.kind == "head":
                heads = [it]
            elif it.kind == "group":
                heads = heads[:1] + [it]
            else:
                heads = heads[:1] + [it]
            continue
        if hit(it):
            for h in heads:
                if h not in out:
                    out.append(h)
            out.append(it)
    return out


def pick_role(app, roles, current=None, on_highlight=None):
    """A modal list of the 35 roles, each with its swatch (``roles``: role ->
    "#rrggbb"). Returns the role picked, or None. ``on_highlight(role)`` is
    called whenever the highlight moves."""
    names = [r for _g, rs in model.ROLE_GROUPS for r in rs]
    state = {"sel": names.index(current) if current in names else 0, "top": 0}

    def geom(scr):
        w = min(44, scr.cols)
        h = min(len(names), max(3, scr.rows - 8)) + 2
        return max(0, (scr.cols - w) // 2), max(1, (scr.rows - h) // 2), w, h

    def draw(scr):
        x, y, w, h = geom(scr)
        pal = app.palette
        bg, fg = themes.part(pal, "dialog", "bg"), themes.part(pal, "dialog", "fg")
        sbg, sfg = themes.part(pal, "dialog", "selBg"), themes.part(pal, "dialog", "selFg")
        muted = themes.part(pal, "dialog", "muted")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, themes.part(pal, "dialog", "border"), bg, "single")
        scr.text(x + 2, y, " %s " % t("dlg.role.title"), themes.part(pal, "dialog", "titleFg"),
                 themes.part(pal, "dialog", "titleBg"), BOLD)
        vis = h - 2
        if state["sel"] < state["top"]:
            state["top"] = state["sel"]
        if state["sel"] >= state["top"] + vis:
            state["top"] = state["sel"] - vis + 1
        for r in range(vis):
            idx = state["top"] + r
            if idx >= len(names):
                break
            on = idx == state["sel"]
            rbg, rfg = (sbg, sfg) if on else (bg, fg)
            role = names[idx]
            scr.fill(x + 1, y + 1 + r, w - 2, 1, " ", rfg, rbg)
            scr.text(x + 2, y + 1 + r, "██", roles[role], rbg)
            scr.text(x + 5, y + 1 + r, role, rfg, rbg, BOLD if on else 0, clip=max(0, w - 16))
            scr.text(x + w - 10, y + 1 + r, roles[role], rfg if on else muted, rbg)

    def move(n):
        new = max(0, min(len(names) - 1, n))
        if new != state["sel"]:
            state["sel"] = new
            if on_highlight:
                on_highlight(names[new])

    def handle(ev):
        x, y, w, h = geom(app.screen)
        if isinstance(ev, tuple):
            if len(ev) < 3:
                return app._CONTINUE
            kind, mx, my = ev[0], ev[1], ev[2]
            if kind == "MOUSE_DOWN":
                if not (x <= mx < x + w and y <= my < y + h):
                    return None
                idx = state["top"] + my - y - 1
                if 0 <= my - y - 1 < h - 2 and 0 <= idx < len(names):
                    return names[idx]
            elif kind == "MOUSE_WHEEL_UP":
                move(state["sel"] - 1)
            elif kind == "MOUSE_WHEEL_DOWN":
                move(state["sel"] + 1)
            return app._CONTINUE
        page = max(1, h - 3)
        steps = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page}
        if ev in steps:
            move(state["sel"] + steps[ev])
        elif ev == "HOME":
            move(0)
        elif ev == "END":
            move(len(names) - 1)
        elif ev in ("ENTER", " "):
            return names[state["sel"]]
        elif ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        return app._CONTINUE

    return app.modal(handle, draw)


class ChannelSlider(Slider):
    """One channel of a colour, 0 to 255: the arrows move it by 1, Page Up /
    Page Down by 16. ``on_value(slider, app, final)`` follows every change:
    ``final`` False while the mouse drags (the examples follow), True when
    the value is set (a key, the release of the mouse button)."""

    PAGE = 16

    def __init__(self, channel, on_value):
        super().__init__(0, 0, value=0, lo=0, hi=255, w=30, unit="")
        self.channel = channel
        self.on_value = on_value
        self._moved = False

    def on_key(self, key, app):
        before = self.value
        if key == "PGUP":
            self.value = min(self.hi, self.value + self.PAGE)
            used = True
        elif key == "PGDN":
            self.value = max(self.lo, self.value - self.PAGE)
            used = True
        else:
            used = super().on_key(key, app)
        if self.value != before:
            self.on_value(self, app, True)
        return used

    def on_click(self, app, lx, ly, btn=0):
        before = self.value
        super().on_click(app, lx, ly, btn)
        if self.value != before:
            self._moved = True
            self.on_value(self, app, False)

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        if self._moved:
            self._moved = False
            self.on_value(self, app, True)


class Swatch(Widget):
    """Cells painted in one colour (``colour``, None: a dotted blank)."""

    stretch = "none"

    def __init__(self, w=8):
        super().__init__(0, 0, w, 1, focusable=False, frame="none")
        self.colour = None

    def draw(self, scr, t, app, focused):
        if self.colour:
            scr.fill(self.x, self.y, self.w, 1, " ", self.colour, self.colour)
        else:
            scr.fill(self.x, self.y, self.w, 1, "·", "textMuted", "winBg")


class Caption(Widget):
    """One row of text in a role, as wide as the layout makes it."""

    stretch = "w"

    def __init__(self, role="title"):
        super().__init__(0, 0, 10, 1, focusable=False, frame="none")
        self.text = ""
        self.role = role

    def draw(self, scr, t, app, focused):
        bg = themes.part(t, "panel", "bg")
        scr.fill(self.x, self.y, self.w, 1, " ", self.role, bg)
        scr.text(self.x, self.y, self.text, self.role, bg, BOLD, clip=self.w, ellipsis=True)


class KeyRow(Widget):
    """The key row: ``dialogs.HotkeyBar`` painted with the theme (the part
    "hotkeybar") on this widget's row. A click on an entry runs it; a click
    beside the entries selects the part "hotkeybar"."""

    stretch = "w"

    def __init__(self, entries, on_blank=None):
        super().__init__(0, 0, 10, 1, focusable=False, frame="none")
        self.entries = list(entries)        # [(key text, label, callable)]
        self.on_blank = on_blank

    def bar(self):
        return HotkeyBar(self.y, [(k, label) for k, label, _fn in self.entries])

    def text(self, cols):
        return self.bar().text(cols)

    def draw(self, scr, t, app, focused):
        self.bar().draw(scr, self.y, palette=t)

    def on_click(self, app, lx, ly, btn=0):
        key = self.bar().key_at(self.x + lx, app.cols)
        for k, _label, fn in self.entries:
            if k == key:
                fn()
                return
        if self.on_blank:
            self.on_blank()


class ThemeBuilder(App):
    """The theme builder. ``draft`` is the ``model.Draft`` to edit; ``out``
    the folder Save writes to (default: the folder the draft came from)."""

    LOGO = "CONTHEME"
    LOGO_PICTURE = True

    _flash_msg = ""
    #: The line the status bar shows for the selected row, under any flash.
    status_line = ""
    # What the right end of the status bar says: (key, place, folder, dirty).
    # ``folder`` is a folder to be named by its path, else None.
    _where = ("", "", None, "")

    # The status bar shows ``_flash`` and every key clears it: here a
    # cleared flash gives the line of the selected row back.
    @property
    def _flash(self):
        return self._flash_msg or self.status_line

    @_flash.setter
    def _flash(self, value):
        self._flash_msg = value or ""

    # The status bar draws its right end over the message. So the path there
    # gives way: it is cut in the middle and the message stays whole.
    @property
    def STATUS_KEYS(self):
        folder = self._where[2]
        if folder is None:
            return self._status_right(None)
        # Two blank cells between the message and the right end, which stops
        # two cells before the edge.
        room = (self.cols - self._message_column() - display_width(self._flash) - 4
                - display_width(self._status_right("")))
        return self._status_right(fit_middle(folder, max(1, room)))

    def _status_right(self, folder):
        """The right end of the status bar, ``folder`` in place of the path."""
        key, place, _folder, dirty = self._where
        if folder is not None:
            place = t("where.other", folder=folder)
        return t("status.right", key=key, where=place, dirty=dirty)

    def _message_column(self):
        """Where the message of the status bar starts: after the kind of the
        focused widget."""
        w = self.focused()
        return 2 + display_width(w.kind.upper() if w else "")

    def _flash_path(self, msg_id, path, **kw):
        """Flash the message ``msg_id`` with ``path`` in it, the path cut in
        the middle where the row is too short for it."""
        right = self._status_right("…" if self._where[2] is not None else None)
        room = (self.cols - self._message_column() - 4 - display_width(right)
                - display_width(t(msg_id, path="", **kw)))
        self.flash(t(msg_id, path=fit_middle(path, max(20, room)), **kw))

    def __init__(self, draft, *, out=None, cols=None, rows=None, transport=None):
        themes.THEMES[DRAFT_KEY] = draft.palette()
        super().__init__(cols=cols, rows=rows, theme=DRAFT_KEY, title=t("app.title"),
                         transport=transport)
        self.help = t("app.help")
        self.dotted = False
        self.clip = None                # the colour Copy keeps
        self.showing_start = False
        self.too_small = False
        self._key = None                # key of the selected list item
        self._hex_fresh = False         # the hex field holds what the editor put there
        self.actions.add("app.quit", lambda *_: self.request_quit(), priority=20)
        self._build()
        self.key_capture = self._capture_key
        self.mouse_capture = self._capture_mouse
        self.on_resize = lambda app: self._fit_size()
        self.open_draft(draft, out=out)
        self._fit_size()
        self._focus(self.list)

    def about_lines(self):
        from . import __version__
        return self.about_rows("Theme Builder", "ConTHEME", __version__) + [
            "(c) 2026 by dprezzz of DEF IT"]

    def pick_theme(self):
        """Theme of the system menu. The theme on the screen is the draft, so
        another one is opened to be edited (Open); the picker of the library
        would offer the draft itself and write it into the config file."""
        self.cmd_open()

    # ---- building -----------------------------------------------------------
    def _build(self):
        self.filter = SearchInput(0, 0, w=20, placeholder=t("list.filter"),
                                  on_change=lambda v, a: self._apply_filter())
        self.list = HighlightListBox(0, 0, [], w=30, h=10, on_select=self._on_list_select,
                                     on_activate=lambda i, a: self.cmd_edit_colour(),
                                     render=self._render_item)
        self.list.key_capture = self._list_keys
        self.heading = Caption()
        self.hex = SearchInput(0, 0, w=14, on_submit=lambda v, a: self.apply_text(v))
        self.hex.label = t("editor.hex")
        self.hex.key_capture = self._hex_keys
        self.swatch = Swatch(8)
        self.sliders = [ChannelSlider(c, self._slider_moved) for c in "RGB"]
        self.role_btn = Button(0, 0, t("editor.same_role"), style="brackets",
                               on_activate=lambda a: self.cmd_same_role())
        self.inherit_btn = Button(0, 0, t("editor.inherit"), style="brackets",
                                  on_activate=lambda a: self.cmd_inherit())
        rows = [self.heading,
                Flex(orientation="h", gap=1, children=[self.hex, self.swatch],
                     sizes=["1fr", 8])]
        for s in self.sliders:
            rows.append(Flex(orientation="h", gap=1, children=[Label(0, 0, s.channel), s],
                             sizes=[1, "1fr"]))
        rows.append(Flex(orientation="h", gap=1, children=[self.role_btn, self.inherit_btn]))
        editor = Flex(orientation="v", frame="box", title=t("editor.title"), pad=(0, 1),
                      children=rows, sizes=[1] * len(rows))
        left = Flex(orientation="v", children=[self.filter, self.list, editor],
                    sizes=[1, "1fr", len(rows) + 2])
        self.tabs = samples.examples(self._dialog_actions())
        main = Flex(orientation="h", gap=1, children=[left, self.tabs], sizes=["1fr", "2fr"])
        self.keyrow = KeyRow(self._key_entries(),
                             on_blank=lambda: self.select_target(("slot", "hotkeybar", "bg")))
        self.root = Flex(orientation="v", fill=True, children=[main, self.keyrow],
                         sizes=["1fr", 1])
        self.add(self.root)
        self.small = Label(0, 0, "", "text")
        self.small.hidden = True
        self.add(self.small)
        self._keys = self._key_table()

    def _key_entries(self):
        return [("^S", t("key.save"), self.cmd_save), ("F2", t("key.save_as"), self.cmd_save_as),
                ("F3", t("key.colour"), self.cmd_edit_colour),
                ("F4", t("key.role"), self.cmd_same_role),
                ("F5", t("key.copy"), self.cmd_copy), ("F6", t("key.paste"), self.cmd_paste),
                ("F7", t("key.check"), self.cmd_check), ("F8", t("key.inherit"), self.cmd_inherit),
                ("F9", t("key.start"), self.cmd_toggle_start),
                ("F10", t("key.menu"), lambda: self.open_menubar(0)),
                ("^Z", t("key.undo"), self.cmd_undo), ("^Y", t("key.redo"), self.cmd_redo)]

    def _key_table(self):
        table = {"CTRL_Z": self.cmd_undo, "CTRL_Y": self.cmd_redo, "CTRL_S": self.cmd_save,
                 "CTRL_N": self.cmd_new, "CTRL_O": self.cmd_open, "CTRL_F": self.cmd_filter,
                 "F2": self.cmd_save_as, "F3": self.cmd_edit_colour, "F4": self.cmd_same_role,
                 "F5": self.cmd_copy, "F6": self.cmd_paste, "F7": self.cmd_check,
                 "F8": self.cmd_inherit, "F9": self.cmd_toggle_start}
        for i in range(6):
            table["ALT_%d" % (i + 1)] = (lambda n: (lambda: self.cmd_tab(n)))(i)
        return table

    def _dialog_actions(self):
        def box(kind):
            return lambda app, b: app.message_box(kind, t("ex.dlg." + kind).rstrip("…"),
                                                  t("ex.dlg.lines", part="dialog." + kind))
        return {
            "info": box("info"), "success": box("success"), "warning": box("warning"),
            "danger": box("danger"),
            "confirm": lambda app, b: app.confirm(t("ex.dlg.confirm").rstrip("…"),
                                                  t("ex.dlg.confirm_text")),
            "input": lambda app, b: app.input_box(t("ex.dlg.input").rstrip("…"),
                                                  t("ex.dlg.input_prompt"),
                                                  value=t("ex.dlg.input_value")),
            "toast": lambda app, b: app.toast(t("ex.dlg.toast_text"), "info"),
            "tooltip": lambda app, b: app.show_tooltip(b),
            "menu": lambda app, b: app.popup_list(b.x, b.y + 1, None,
                                                  list(t("ex.dlg.menu_items"))),
        }

    def _update_menus(self):
        d = self.draft

        def item(label, fn, hint=None, disabled=False):
            out = {"label": label, "action": lambda a: fn()}
            if hint:
                out["hint"] = hint
            if disabled:
                out["disabled"] = True
            return out

        it = self.current_item()
        kind = it.kind if it else None
        sep = {"sep": True}
        self.menubar = [
            (t("menu.theme"), [
                item(t("menu.new"), self.cmd_new, "Ctrl+N"),
                item(t("menu.open"), self.cmd_open, "Ctrl+O"), sep,
                item(t("menu.save"), self.cmd_save, "Ctrl+S"),
                item(t("menu.save_as"), self.cmd_save_as, "F2"),
                item(t("menu.default"), self.cmd_default), sep,
                item(t("menu.check"), self.cmd_check, "F7"),
                item(t("menu.clear_parts"), self.cmd_clear_parts, disabled=not d.parts), sep,
                item(t("menu.quit"), self.request_quit, "Ctrl+Q")]),
            (t("menu.edit"), [
                item(t("menu.undo"), self.cmd_undo, "Ctrl+Z", disabled=not d.can_undo),
                item(t("menu.redo"), self.cmd_redo, "Ctrl+Y", disabled=not d.can_redo), sep,
                item(t("menu.edit_colour"), self.cmd_edit_colour, "F3",
                     disabled=kind not in ("role", "slot")),
                item(t("menu.same_role"), self.cmd_same_role, "F4", disabled=kind != "slot"),
                item(t("menu.inherit"), self.cmd_inherit, "F8", disabled=not self._can_inherit()),
                sep,
                item(t("menu.copy"), self.cmd_copy, "F5", disabled=kind not in ("role", "slot")),
                item(t("menu.paste"), self.cmd_paste, "F6",
                     disabled=self.clip is None or kind not in ("role", "slot"))]),
            (t("menu.view"), [
                item(t("menu.start"), self.cmd_toggle_start, "F9"),
                item(t("menu.filter"), self.cmd_filter, "Ctrl+F"), sep,
                item(t("menu.tab.page"), lambda: self.cmd_tab(0), "Alt+1"),
                item(t("menu.tab.form"), lambda: self.cmd_tab(1), "Alt+2"),
                item(t("menu.tab.windows"), lambda: self.cmd_tab(2), "Alt+3"),
                item(t("menu.tab.text"), lambda: self.cmd_tab(3), "Alt+4"),
                item(t("menu.tab.dialog"), lambda: self.cmd_tab(4), "Alt+5"),
                item(t("menu.tab.choices"), lambda: self.cmd_tab(5), "Alt+6")]),
        ]

    # ---- the draft ------------------------------------------------------------
    def open_draft(self, draft, out=None):
        """Edit ``draft`` from now on. Save writes to ``out``, else to the
        folder the draft was read from; a draft without one goes to Save as."""
        self.draft = draft
        self.start = draft.palette()
        if out:
            self.folder = os.path.abspath(out)
        elif draft.source:
            self.folder = os.path.dirname(os.path.abspath(draft.source))
        else:
            self.folder = None
        self.showing_start = False
        self.refresh(keep=self._key or ("role", "winBg"))

    def refresh(self, keep=None):
        """Rebuild the list from the draft, keep the selection, show the
        draft (or the start theme while F9 holds it) and update the editor,
        the menus and the status bar."""
        self.items_all = build_items(self.draft)
        self._show()
        self._apply_filter(keep=keep or self._key)
        self._update_menus()

    def _show(self, palette=None):
        """Register ``palette`` (default: the draft, or the start theme while
        it is shown) as "_draft" and switch to it."""
        if palette is None:
            palette = self.start if self.showing_start else self.draft.palette()
        themes.THEMES[DRAFT_KEY] = palette
        self.set_theme(DRAFT_KEY)

    def _edited(self, changed):
        """After an edit through the model: show the draft again."""
        if changed:
            self.showing_start = False
        self.refresh()
        return changed

    def close(self):
        """Take "_draft" out of ``themes.THEMES``."""
        if DRAFT_KEY in themes.THEMES:
            del themes.THEMES[DRAFT_KEY]

    # ---- the list ---------------------------------------------------------------
    def current_item(self):
        items = self.list.items
        if not items:
            return None
        return items[max(0, min(self.list.sel, len(items) - 1))]

    def _apply_filter(self, keep=None):
        keep = keep or self._key
        items = filter_items(self.items_all, self.filter.value)
        self.list.items = items
        text = self.filter.value.strip()
        self.list.highlight = [text] if text else None
        keys = [it.key for it in items]
        if keep in keys:
            self.list.sel = keys.index(keep)
        else:
            first = [i for i, it in enumerate(items) if it.kind in ("role", "slot")]
            self.list.sel = first[0] if first else 0
        self.list.invalidate()
        self._selected()

    def _on_list_select(self, index, app):
        self._selected()

    def _selected(self):
        it = self.current_item()
        key = it.key if it else None
        chosen = key != self._key
        self._key = key
        self._sync_editor()
        self._update_status()
        self._update_menus()
        if chosen:
            self._show_sample()

    def _show_sample(self):
        """Open the tab with the sample of the selected part, unless the open
        tab holds one already. Other parts leave the tabs as they are."""
        it = self.current_item()
        tabs = samples.tabs_of(it.part) if it is not None and it.part else ()
        if tabs and self.tabs.sel not in tabs:
            self.tabs.select(tabs[0], self)

    def select_key(self, key):
        """Select the list item ``key`` (the filter is cleared when it hides
        it). Returns True when the item exists."""
        if key not in [it.key for it in self.list.items]:
            if key not in [it.key for it in self.items_all]:
                return False
            self.filter.value = ""
            self.filter.caret = 0
            self._apply_filter(keep=key)
        self.list.sel = [it.key for it in self.list.items].index(key)
        self.list.invalidate()
        self._selected()
        return True

    def select_target(self, target):
        """Select what an example stands for: ``("slot", part, slot)`` or
        ``("role", name)``. None: say that the example has no part."""
        if target is None:
            self.flash(t("msg.no_example_part"))
            return False
        return self.select_key(tuple(target))

    def _render_item(self, item):
        pal = self.palette
        on = item is self.current_item()
        fg = themes.part(pal, "list", "selFg" if on else "fg")
        dim = "textDim"
        accent = fg if on else "accent"
        if item.kind == "head":
            return [(item.label, accent)]
        if item.kind == "group":
            return [("  " + item.label, fg if on else "textMuted")]
        if item.kind == "part":
            n = len(self.draft.parts.get(item.part, {}))
            segs = [("  " + item.part, accent)]
            like = _like_of(item.part)
            if like != item.part:
                segs.append(("  " + t("list.like", like=like), fg if on else "textMuted"))
            if n:
                segs.append(("  " + t("list.own", n=n), fg if on else "textMuted"))
            return segs
        row = item.row
        if item.kind == "role":
            return [("  ", fg), ("██", row.colour), (" %-17s" % row.slot, fg),
                    (row.value, fg if on else dim)]
        mark = " " if model.has_effect(item.part, row.slot) else NO_EFFECT_MARK
        muted = fg if on else "textMuted"
        if row.own:
            value = ("= " + row.value) if row.via else row.value
            return [("   ", fg), ("██", row.colour), (" %-11s" % row.slot, fg),
                    (mark + " ", muted), (value, fg)]
        if row.origin == "like":
            src = t("list.from", like=_like_of(item.part))
        else:
            src = "%s %s" % (t("list.inherited"), row.via or row.value)
        return [("   ", fg), ("██", row.colour), (" %-11s" % row.slot, fg if on else dim),
                (mark + " ", muted), (src, fg if on else dim)]

    def _list_keys(self, widget, key, app):
        """Type-ahead: a printable key on the list goes to the filter."""
        if isinstance(key, str) and len(key) == 1 and key.isprintable() and key != " ":
            self.filter.value += key
            self.filter.caret = len(self.filter.value)
            self._apply_filter()
            return None
        if key == "BACKSPACE" and self.filter.value:
            self.filter.value = self.filter.value[:-1]
            self.filter.caret = len(self.filter.value)
            self._apply_filter()
            return None
        if key == "ESCAPE" and self.filter.value:
            self.filter.value = ""
            self.filter.caret = 0
            self._apply_filter()
            return None
        return key

    # ---- the editor -----------------------------------------------------------------
    def _can_inherit(self):
        it = self.current_item()
        if it is None:
            return False
        if it.kind == "slot":
            return it.row.own
        if it.kind == "part":
            return bool(self.draft.parts.get(it.part))
        return False

    def _sync_editor(self):
        it = self.current_item()
        kind = it.kind if it else None
        focused = self.focused()
        editable = kind in ("role", "slot")
        self.hex.disabled = not editable
        for s in self.sliders:
            s.disabled = not editable
        self.role_btn.disabled = kind != "slot"
        self.inherit_btn.disabled = not self._can_inherit()
        if kind == "role":
            self.heading.text = "%s  (%s)" % (it.label, t("list.main").lower())
        elif kind == "slot":
            self.heading.text = "%s.%s" % (it.part, it.label)
        elif it is not None:
            self.heading.text = it.label
        else:
            self.heading.text = t("editor.none")
        if editable:
            colour = it.row.colour
            self.hex.value = it.row.value if kind == "slot" else colour
            self.swatch.colour = colour
            for s, v in zip(self.sliders, rgb_of(colour)):
                s.value = v
        else:
            self.hex.value = ""
            self.swatch.colour = None
        self.hex.caret = len(self.hex.value)
        self.hex.sel_anchor = None
        self._hex_fresh = True
        if focused is not None and not focused.disabled:
            self._focus(focused)
        elif focused is not None:
            self._focus(self.list)

    def _focus(self, w):
        """Give ``w`` the focus (the App has no public setter for it)."""
        return self._focus_widget(w)

    def _hex_keys(self, widget, key, app):
        """The first printable key on the hex field replaces what the
        editor put there, so a new value is typed without clearing first."""
        if self._hex_fresh and isinstance(key, str):
            if len(key) == 1 and key.isprintable():
                widget.value = ""
                widget.caret = 0
            if key != "ENTER":
                self._hex_fresh = False
        return key

    def apply_text(self, text):
        """The hex field's Enter: a hex colour or a role name for the
        selected row."""
        value = parse_colour(text)
        if value is None:
            self.flash(t("msg.bad_hex", text=text))
            self.bell()
            return False
        return self.apply_value(value)

    def apply_value(self, value):
        """Set the selected role or slot to ``value`` (a role name or
        "#rrggbb") through the model: one undo step. A role takes the colour
        of a role name it is given."""
        it = self.current_item()
        if it is None or it.kind not in ("role", "slot"):
            self.flash(t("msg.not_colour"))
            return False
        try:
            if it.kind == "role":
                if value in self.draft.roles:
                    value = self.draft.roles[value]
                changed = self.draft.set_role(it.label, value)
            else:
                changed = self.draft.set_part(it.part, it.label, value)
        except ValueError as e:
            self.flash(str(e))
            return False
        return self._edited(changed)

    def _slider_moved(self, slider, app, final):
        colour = hex_of(*[s.value for s in self.sliders])
        if final:
            self.apply_value(colour)
            return
        self.preview(colour)

    def preview(self, value):
        """Paint the draft with the selected row set to ``value``, without
        a step: the examples follow while a slider is dragged."""
        it = self.current_item()
        if it is None or it.kind not in ("role", "slot"):
            return
        pal = self.draft.palette()
        if it.kind == "role":
            pal[it.label] = self.draft.roles.get(value, value)
        else:
            parts = pal.parts or {}
            parts.setdefault(it.part, {})[it.label] = value
            pal.parts = parts
        colour = pal.get(value, value) if value in themes.ROLE_KEYS else value
        self.swatch.colour = colour
        self.hex.value = value
        self.hex.caret = len(value)
        self._show(pal)

    # ---- commands ------------------------------------------------------------------
    def cmd_undo(self):
        if not self.draft.undo():
            self.flash(t("msg.undo_none"))
            return False
        return self._edited(True)

    def cmd_redo(self):
        if not self.draft.redo():
            self.flash(t("msg.redo_none"))
            return False
        return self._edited(True)

    def cmd_edit_colour(self):
        it = self.current_item()
        if it is None or it.kind not in ("role", "slot"):
            self.flash(t("msg.not_colour"))
            return False
        self._hex_fresh = True
        self._show_sample()             # Enter or F3 on the row that is selected
        return self._focus(self.hex)

    def cmd_same_role(self):
        it = self.current_item()
        if it is None or it.kind != "slot":
            self.flash(t("msg.not_slot"))
            return False
        current = it.row.via
        picked = pick_role(self, self.draft.roles, current=current, on_highlight=self.preview)
        if picked is None:
            self._show()
            self._sync_editor()
            return False
        return self.apply_value(picked)

    def cmd_inherit(self):
        it = self.current_item()
        if it is None or not self._can_inherit():
            what = ("%s.%s" % (it.part, it.label)) if it is not None and it.kind == "slot" else (
                it.label if it is not None else "")
            self.flash(t("msg.not_own", what=what) if it is not None and it.kind in ("slot", "part")
                       else t("msg.not_colour"))
            return False
        if it.kind == "slot":
            changed = self.draft.clear_part(it.part, it.label)
        else:
            changed = self.draft.clear_part(it.part)
        return self._edited(changed)

    def cmd_copy(self):
        it = self.current_item()
        if it is None or it.kind not in ("role", "slot"):
            self.flash(t("msg.not_colour"))
            return False
        self.clip = it.row.value if it.kind == "slot" else it.row.colour
        self.flash(t("msg.copied", value=self.clip))
        self._update_menus()
        return True

    def cmd_paste(self):
        if self.clip is None:
            self.flash(t("msg.clip_empty"))
            return False
        return self.apply_value(self.clip)

    def cmd_toggle_start(self):
        self.showing_start = not self.showing_start
        self._show()
        self._update_status()
        self.flash(t("msg.start_on") if self.showing_start else t("msg.start_off"))
        return self.showing_start

    def cmd_filter(self):
        return self._focus(self.filter)

    def cmd_tab(self, index):
        self.tabs.select(index, self)
        return self._focus(self.tabs)

    def cmd_check(self):
        found = self.draft.findings()
        if not found:
            self.message_box("success", t("dlg.check.title"), [t("dlg.check.none")])
        else:
            kind = "danger" if any(f.startswith("ERROR: ") for f in found) else "warning"
            self.message_box(kind, t("dlg.check.title"), self._wrap(found))
        return found

    def cmd_clear_parts(self):
        n = sum(len(s) for s in self.draft.parts.values())
        if not n:
            return False
        if not self.confirm(t("dlg.clear.title"), t("dlg.clear.text", n=n)):
            return False
        changed = self._edited(self.draft.clear_parts())
        if changed:
            self.flash(t("msg.parts_cleared"))
        return changed

    def _wrap(self, lines):
        width = max(30, self.cols - 16)
        out = []
        for line in lines:
            out.extend(textwrap.wrap(line, width, subsequent_indent="  ") or [""])
        return out

    # ---- saving ----------------------------------------------------------------------
    def cmd_save(self):
        """Save to the folder the draft came from (or ``--out``); a draft
        without one goes to Save as."""
        if not self.folder:
            return self.cmd_save_as()
        return self.save_to(self.folder)

    def save_to(self, folder):
        """Write the draft to ``folder/<key>.json``: an ERROR blocks, WARN
        findings ask, an existing file is overwritten only after a question.
        Then the theme is listed again (``themes.refresh``)."""
        found = self.draft.findings()
        errors = [f for f in found if f.startswith("ERROR: ")]
        if errors:
            self.message_box("danger", t("dlg.errors.title"),
                             [t("dlg.errors.text")] + self._wrap(errors))
            return False
        warns = [f for f in found if not f.startswith("ERROR: ")]
        if warns:
            pick = self.message_box("warning", t("dlg.warnings.title"),
                                    [t("dlg.warnings.text")] + self._wrap(warns),
                                    buttons=(t("dlg.save"), t("dlg.cancel")))
            if pick != t("dlg.save"):
                return False
        path = os.path.join(folder, self.draft.key + ".json")
        if os.path.exists(path):
            if not self.confirm(t("dlg.overwrite.title"), t("dlg.overwrite.text", path=path)):
                return False
        try:
            path = model.save(self.draft, folder)
        except (ValueError, OSError) as e:
            self.message_box("danger", t("dlg.save_failed.title"), self._wrap([str(e)]))
            return False
        self.folder = os.path.abspath(folder)
        self._register_saved(path)
        if same_dir(folder, bundled_dir()):
            self.message_box("info", t("dlg.bundled.title"), t("dlg.bundled.text", path=path))
        self.refresh()
        self._flash_path("msg.saved", path)
        return True

    def _register_saved(self, path):
        """List the folders again; a theme THEMES does not read from
        ``path`` (another folder, or a bundled folder a test replaced) is
        registered as it was saved, so THEMES gives what was written."""
        themes.refresh()
        key = self.draft.key
        read = model._theme_path(key)
        if key not in themes.THEMES or not read or not same_file(read, path):
            themes.THEMES[key] = self.draft.palette()

    def cmd_save_as(self):
        key = self._ask_key(self.draft.key)
        if key is None:
            return False
        name = self.input_box(t("dlg.name.title"), t("dlg.name.prompt"), value=self.draft.name)
        if name is None:
            return False
        folder = self._ask_folder()
        if not folder:
            return False
        changed = self.draft.rename(key=key, name=name)
        if not self.save_to(folder):
            if changed:
                self.draft.undo()
            self.refresh()
            return False
        return True

    def _ask_key(self, value):
        while True:
            key = self.input_box(t("dlg.key.title"), t("dlg.key.prompt"), value=value)
            if key is None:
                return None
            key = key.strip()
            if model.valid_key(key):
                return key
            self.message_box("warning", t("dlg.key.title"), [t("dlg.key.bad", key=key)])
            value = key

    def folder_choices(self):
        """``[(label, folder or None)]`` of Save as: this folder (when it is
        neither of the others), the bundled themes (when they can be
        written), my themes, another folder (None)."""
        out = []
        cur, b, u = self.folder, bundled_dir(), themes.user_dir()
        if cur and not same_dir(cur, b) and not same_dir(cur, u):
            out.append((t("dlg.folder.current", path=cur), cur))
        if os.path.isdir(b) and os.access(b, os.W_OK):
            out.append((t("dlg.folder.bundled", path=b), b))
        if u:
            out.append((t("dlg.folder.user", path=u), u))
        out.append((t("dlg.folder.other"), None))
        return out

    def _ask_folder(self):
        choices = self.folder_choices()
        sel = 0
        for i, (_label, path) in enumerate(choices):
            if path and same_dir(path, self.folder):
                sel = i
        i = self.choose(t("dlg.folder.title"), [label for label, _p in choices], sel=sel)
        if i is None:
            return None
        folder = choices[i][1]
        if folder is None:
            start = self.folder or themes.user_dir() or "."
            folder = self.file_dialog(t("dlg.folder.pick"), start=start, mode="dir")
        return folder or None

    def cmd_default(self):
        """Make the saved draft the default theme: the key "theme" of the
        config file. Only for a theme the next start finds."""
        d = self.draft
        where = os.path.dirname(os.path.abspath(d.source)) if d.source else None
        if d.dirty or not where or not (same_dir(where, themes.user_dir())
                                        or same_dir(where, bundled_dir())):
            self.message_box("info", t("dlg.default.title"), t("dlg.default.unsaved"))
            return False
        p = config.path()
        if not os.path.isfile(p):
            if not self.confirm(t("dlg.default.title"), t("dlg.default.create", path=p)):
                return False
        # An existing file gets only this key changed (save_pref keeps every
        # other line of it); a new or unreadable one is written whole.
        if not config.save_pref("theme", d.key):
            cfg = config.load()
            cfg["theme"] = d.key
            config.save(cfg)
        self._flash_path("msg.default_set", p, key=d.key)
        return True

    # ---- other themes -----------------------------------------------------------------
    def theme_keys(self):
        return [k for k in themes.THEMES if k != DRAFT_KEY]

    def _theme_label(self, key):
        try:
            name = themes.THEMES[key]["name"]
        except (ValueError, KeyError, OSError):
            name = "?"
        return "%s  (%s)" % (name, key)

    def may_leave(self):
        """True when the draft may be put away: it is saved, or the author
        saved or discarded it now."""
        if not self.draft.dirty:
            return True
        pick = self.message_box("warning", t("dlg.unsaved.title"),
                                [t("dlg.unsaved.text", key=self.draft.key)],
                                buttons=(t("dlg.save"), t("dlg.discard"), t("dlg.cancel")))
        if pick == t("dlg.save"):
            return bool(self.cmd_save())
        return pick == t("dlg.discard")

    def cmd_new(self):
        if not self.may_leave():
            return False
        keys = self.theme_keys()
        i = self.choose(t("dlg.new.title"), [self._theme_label(k) for k in keys],
                        sel=keys.index(self.draft.key) if self.draft.key in keys else 0)
        if i is None:
            return False
        base = keys[i]
        key = self._ask_key(base + "-new")
        if key is None:
            return False
        try:
            base_name = themes.THEMES[base]["name"]
        except (ValueError, OSError) as e:
            self.message_box("danger", t("dlg.open.failed"), self._wrap([str(e)]))
            return False
        name = self.input_box(t("dlg.name.title"), t("dlg.name.prompt"), value=base_name)
        if name is None:
            return False
        self.open_draft(model.Draft.new(key, name, base))
        return True

    def cmd_open(self):
        if not self.may_leave():
            return False
        keys = self.theme_keys()
        labels = [self._theme_label(k) for k in keys] + [t("dlg.open.file")]
        i = self.choose(t("dlg.open.title"), labels,
                        sel=keys.index(self.draft.key) if self.draft.key in keys else 0)
        if i is None:
            return False
        try:
            if i == len(keys):
                path = self.file_dialog(t("dlg.open.pick"), start=themes.user_dir() or ".",
                                        mode="open", filters=[(t("dlg.filter.json"), "*.json")])
                if not path:
                    return False
                draft = model.Draft.from_file(path)
            else:
                draft = model.Draft.from_theme(keys[i])
        except (ValueError, OSError) as e:
            self.message_box("danger", t("dlg.open.failed"), self._wrap([str(e)]))
            return False
        self.open_draft(draft)
        return True

    def request_quit(self):
        """Quit; with unsaved changes ask Save, Discard or Cancel first."""
        if self.may_leave():
            self.quit()
            return True
        return False

    # ---- status bar --------------------------------------------------------------------
    def _update_status(self):
        it = self.current_item()
        line = ""
        if it is not None:
            row = it.row
            if it.kind == "role":
                line = t("status.role", role=it.label, value=row.colour)
            elif it.kind == "slot":
                kw = {"part": it.part, "slot": it.label, "value": row.value}
                state = t("status.state.own" if row.own else "status.state.inherited")
                if not model.has_effect(it.part, it.label):
                    line = t("status.no_effect", state=state, mark=NO_EFFECT_MARK, **kw)
                elif it.part in model.KIND_BOXES and it.label == "fg":
                    line = t("status.blank_only", state=state, **kw)
                elif row.own:
                    line = t("status.own", **kw)
                elif row.origin == "like":
                    line = t("status.from_like", like=_like_of(it.part), **kw)
                else:
                    line = t("status.from_main", **kw)
            elif it.kind == "part":
                line = t("status.part", part=it.part,
                         own=len(self.draft.parts.get(it.part, {})),
                         n=len(themes.slots_of(it.part)))
            elif it.kind == "group":
                n = len([r for g, rs in model.ROLE_GROUPS if g == it.label for r in rs])
                line = t("status.group", group=it.label, n=n)
            elif it.key == ("head", "main"):
                line = t("status.main")
            else:
                line = t("status.parts", own=sum(len(s) for s in self.draft.parts.values()),
                         parts=len(self.draft.parts))
        if self.showing_start:
            line = t("status.start") + line
        self.status_line = line
        d = self.draft
        where = os.path.dirname(os.path.abspath(d.source)) if d.source else self.folder
        place, folder = "", None
        if not where:
            place = t("where.none")
        elif same_dir(where, bundled_dir()):
            place = t("where.bundled")
        elif same_dir(where, themes.user_dir()):
            place = t("where.user")
        else:
            folder = where
        self._where = (d.key, place, folder, t("status.dirty") if d.dirty else "")

    # ---- size -------------------------------------------------------------------------
    def _fit_size(self):
        small = self.cols < MIN_W or self.rows < MIN_H
        self.too_small = small
        self.root.hidden = small
        self.small.hidden = not small
        self.chrome = "none" if small else "two-row"
        if not small:
            # Lay the page out now, not at the first draw: until then the
            # layouts leave their children out of the focus ring.
            place(self.root, *self.page_rect())
            self.root.layout()
        if small:
            self.small.text_ = t("app.small", need_w=MIN_W, need_h=MIN_H, w=self.cols, h=self.rows)
            self.small.w = display_width(self.small.text_)
            self.small.x, self.small.y = 0, 0

    # ---- input ------------------------------------------------------------------------
    def _capture_key(self, app, key):
        if key in ("CTRL_Q", "CTRL_C"):
            self.request_quit()
            return None
        if self.too_small:
            return None
        fn = self._keys.get(key)
        if fn is not None:
            fn()
            return None
        if key == "ENTER":
            w = self.focused()
            if w is not None and self.is_example(w):
                self.select_target(samples.target_of(w))
        return key

    def is_example(self, w):
        """True when ``w`` is the tabs of the examples or one of their
        widgets (a layout lists only the children it has placed, so this is
        asked when it is needed, not kept)."""
        return any(c is w for c in samples.walk([self.tabs]))

    def _capture_mouse(self, app, ev):
        if self.too_small:
            return None
        if ev[0] != "MOUSE_DOWN" or len(ev) < 3:
            return ev
        x, y = ev[1], ev[2]
        btn = ev[3] if len(ev) > 3 else 0
        if btn not in (0, None):
            return ev
        if y == self.rows - 1 and self.chrome == "two-row":
            self.select_target(("slot", "statusbar", "bg"))
            return None
        if y == 0 and self._menubar_hit(x, y) is None:
            self.select_target(("slot", "menubar", "bg"))
            return None
        tabs = self.tabs
        if tabs.x <= x < tabs.x + tabs.w and tabs.y <= y < tabs.y + tabs.h:
            self.select_target(samples.target_at([tabs], x, y))
        return ev


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _like_of(part):
    """The part ``part`` follows: its template (``dialog`` for
    ``dialog.danger``) or the part it was registered like; else itself."""
    return themes.like_of(part) or part

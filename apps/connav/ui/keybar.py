"""The key bar: twelve cells for F1 to F12, in four layers.

A cell shows what the key does now: the action bound to it in the widget
that has the keys (or a parent of it), else the app's own. So an action a
feature adds later, and a key the user rebinds, show without a table here.
The label is the text ``bar.<action id>``, short enough for a cell, else the
title of the action, cut.

In front of a terminal the function keys are those of the program in it. The
bar then names the one key that leads back to the panels (``KEYS_GO`` and
``BACK`` of the widget, see ``ui.shellview``).

The layer (plain, Shift, Alt, Ctrl) follows the modifier keys while the
terminal reports them. Where it does not, the first cell of the row, which
names the layer, changes it at a press.
"""
from console_ui.dialogs import HotkeyBar
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text

__all__ = ["LAYERS", "KeyBar"]

#: (name, what a key name begins with) of each layer.
LAYERS = (("plain", ""), ("shift", "SHIFT_"), ("alt", "ALT_"), ("ctrl", "CTRL_"))
_SHIFT, _ALT, _CTRL = 4, 8, 16          # the bits of ``App.mods``
_KEYS = 12


class KeyBar(HotkeyBar):
    """The bar of ``app`` (a ``ConnavApp``), as ``App.hotkeys``."""

    #: The action of the first cell.
    LAYER_ACTION = "connav.key_layer"
    #: The action of a click on the status at the right end.
    STATUS_ACTION = "jobs.show"
    #: Columns a cell has at the least; keys that do not fit are left out.
    MIN_CELL = 6

    def __init__(self, app):
        super().__init__(0, [("", "")])
        self.app = app
        self.sticky = 0                 # the layer while no modifier is held

    @property
    def layer(self):
        """The layer shown: an index into ``LAYERS``."""
        mods = self.app.mods
        if mods & _CTRL:
            return 3
        if mods & _ALT:
            return 2
        if mods & _SHIFT:
            return 1
        return self.sticky

    def next_layer(self):
        self.sticky = (self.sticky + 1) % len(LAYERS)

    def action_of(self, key):
        """The action ``key`` runs now, or None: one that is off (its
        ``enabled`` test) is none."""
        app = self.app
        if getattr(app.front, "KEYS_GO", None):
            return None                 # the program in the window gets it
        keymap = app.keymap
        for widget in app.keys_path():
            for action in keymap.table(type(widget)).get(key, ()):
                if action.id is not None and action.is_enabled(widget, app):
                    return action
        for scope in ("global", "fallback"):
            for action in keymap.table(scope).get(key, ()):
                if action.id is not None and action.is_enabled(app, app):
                    return action
        return None

    def label_of(self, action):
        key = "bar." + action.id
        return text.t(key) if text.has(key) else action.title()

    def spans(self, cols):
        """``[(x0, x1, key, label), ...]``; the first one is the layer cell,
        the last one, when there is a status, the place of that (with no text
        of its own). ``action_ids`` is filled for the same entries."""
        name, before = LAYERS[self.layer]
        mark = text.t("bar.layer." + name)
        width = display_width(mark)
        out, ids = [(0, width, mark, "")], [self.LAYER_ACTION]
        end = cols
        sx, sw = self.status_span(cols)
        if sw:
            end = sx - 1
        room = max(0, end - width - 1)
        n = max(1, min(_KEYS, room // self.MIN_CELL))
        front = self.app.front
        if getattr(front, "KEYS_GO", None):
            n = 0
            out.append((width + 1, width + 1 + room, self.app.key_hint(front.BACK),
                        " " + text.t(front.KEYS_GO)))
            ids.append(front.BACK)
        for i in range(n):
            x0 = width + 1 + i * room // n
            x1 = width + 1 + (i + 1) * room // n
            if x1 - x0 < 2:
                break
            action = self.action_of("%sF%d" % (before, i + 1))
            out.append((x0, x1, str(i + 1), self.label_of(action) if action else ""))
            ids.append(action.id if action else None)
        if sw:
            out.append((sx, sx + sw, "", ""))
            ids.append(self.STATUS_ACTION)
        self.action_ids = ids
        return out

    def text(self, cols):
        """The row as a plain string, for tests."""
        row = [" "] * cols
        for x0, x1, key, label in self.spans(cols):
            if not key:
                continue
            said = (key + label)[:max(0, x1 - x0)]
            row[x0:x0 + len(said)] = said
        return "".join(row)

    def draw(self, scr, y=None, palette=None):
        yy = self.y if y is None else y
        pal = self.palette if palette is None else palette
        bg, fg = part(pal, "hotkeybar", "bg"), part(pal, "hotkeybar", "fg")
        key_fg = part(pal, "hotkeybar", "key")
        scr.fill(0, yy, scr.cols, 1, " ", fg, bg)
        for x0, x1, key, label in self.spans(scr.cols):
            wide = display_width(key)
            scr.text(x0, yy, key, key_fg, bg, BOLD)
            if label:
                scr.text(x0 + wide, yy, label, fg, bg, clip=max(0, x1 - x0 - wide - 1))
        sx, sw = self.status_span(scr.cols)
        if sw:
            scr.text(sx, yy, str(self.status), fg, bg, 0, clip=sw, ellipsis=True)

"""The command line: one row between the panels and the key bar.

``CommandLine`` is a text field that never has the focus. The panels do, and
``CommanderPanels.on_key`` offers it the keys they do not need: ``takes`` says
which. A character goes to it at any time (``+ - *`` only when there is a text
already); the keys that edit a text only while it has one, because Left, Home
or Delete mean something to a panel too.

Its label is the folder commands work in. Where there is none (an archive, a
panel that is not open) the row says why, takes no text, and keeps what it has.
"""
from console_ui.widgets import TextInput, draw_field
from console_ui.widgets_files import safe_name

from .. import text
from .fit import cut_left

__all__ = ["CommandLine"]

#: Keys that go to a line that has a text, before any command of the panels.
EDITS = frozenset((
    "LEFT", "RIGHT", "HOME", "END", "CTRL_LEFT", "CTRL_RIGHT", "SHIFT_LEFT", "SHIFT_RIGHT",
    "SHIFT_HOME", "SHIFT_END", "CTRL_SHIFT_LEFT", "CTRL_SHIFT_RIGHT", "SHIFT_CTRL_LEFT",
    "SHIFT_CTRL_RIGHT", "BACKSPACE", "DELETE", "CTRL_Z", "CTRL_Y"))
#: Characters that are commands of the panels while the line is empty.
MARKS = "+-*"


class CommandLine(TextInput):
    """``on_enter(text)``: Enter was pressed on a text. ``why()``: the text id
    of the reason why no command can be given now, or None. ``folder()``: the
    folder it works in, as a text."""

    kind = "connav_cmdline"
    #: What takes files that are dropped on the line (``features.dnd``).
    drops = None
    #: Characters the line holds.
    MOST = 8000

    def __init__(self, on_enter, why, folder):
        super().__init__(0, 0, 40)
        self.focusable = False
        self.on_enter, self.why, self.folder = on_enter, why, folder

    # ---- the text --------------------------------------------------------------
    def set(self, value):
        """Another text, with the caret at its end; Ctrl+Z brings the old one
        back."""
        self._snapshot()
        self.value, self.caret, self.sel_anchor = value, len(value), None

    def insert(self, value):
        """Put ``value`` where the caret is, in the place of the selection.
        False when it does not fit."""
        if len(self.value) + len(value) > self.MOST:
            return False
        self._snapshot()
        self._delete_selection()
        self._insert(value)
        return True

    def _shown(self):
        return safe_name(self.value)    # as long as the text: the caret counts in it

    # ---- keys --------------------------------------------------------------------
    def takes(self, key, app):
        """A key the panels got: True when it was for this line."""
        if key == "ENTER":
            if not self.value:
                return False
            self.on_enter(self.value)
        elif key == "ESCAPE":
            if not self.value or app.pane.move is not None:
                return False            # a folder that is being opened goes first
            self.set("")
        elif key in EDITS:
            if not self.value:
                return False
            self.on_key(key, app)
        elif len(key) == 1 and key.isprintable():
            if self.why() is not None or (key in MARKS and not self.value):
                return False
            if len(self.value) < self.MOST:
                self.on_key(key, app)
        else:
            return False
        app.invalidate()
        return True

    def on_paste(self, said, app):
        if self.why() is not None:
            return False
        return super().on_paste(said[:max(0, self.MOST - len(self.value))], app)

    def drop_accepts(self, payload, lx, ly, mods):
        load = None if self.drops is None else self.drops.of(payload)
        # (names of a site are taken to say why they are no paths: ``on_line``)
        return True if load is not None and (load.local or load.site) \
            and self.why() is None else None

    def on_drop(self, payload, lx, ly, mods, app):
        self.drops.on_line(payload)

    # ---- the row --------------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        why = self.why()
        if why is not None and not self.value:
            draw_field(scr, self.x, self.y, self.w, False, t=t, part=self.PART)
            scr.text(self.x + 1, self.y, text.t(why), self._part(t, "muted"),
                     self._part(t, "bg"), clip=self.w - 2, ellipsis=True)
            return
        self.label = cut_left(text.shown(self.folder()), max(8, self.w // 2 - 2)) + ">"
        super().draw(scr, t, app, why is None and app.pane is not None and app.overlay is None)

"""The viewer and editor of ConNAV: a document of ConVU in a window of the desk.

``DocumentWindow`` is the child of a raw window that fills the desk: every key
comes to it first. It holds a ``DocumentWorkspace`` with one document. ConVU
has a command for everything a document can do; here each becomes a command of
ConNAV whose scope is this class (``COMMANDS``, ``register``), so the key bar,
the menu bar, the palette and F1 show them as they show those of the panels,
and only while such a window is in front.

The keys are those of Far where it has one: F4 and F6 edit, F3 and Escape close,
F2 saves in the editor and wraps in the viewer. ``on_key`` gives the
editor what it needs before any command: the characters, Tab, and the keys of
the clipboard.

ConVU gets the bytes of a file from a source of the engine, and a path only
for a private copy: that is what it edits and writes. Whatever is about the
file itself (reading it again, sending a saved copy back, Save As) is done by
the owner of the window, through ``on_reload``, ``on_saved`` and
``on_save_as``.
"""
from console_ui.widgets import Widget, paint, place

from .. import text
from .._convu import embed
from ..core import places
from .fit import cut_middle

__all__ = ["COMMANDS", "DocumentWindow", "MENUS", "register"]

MENUS = ("doc_file", "doc_edit", "doc_view", "doc_search")
#: Keys the editor gets before any command, besides the plain characters.
EDITOR_KEYS = frozenset(("TAB", "BACKTAB", "SHIFT_TAB", "CTRL_X", "CTRL_V", "CTRL_Z", "CTRL_Y",
                         "CTRL_A"))
#: The commands that are ConVU's as they are: (its id, keys, menu).
COMMANDS = (
    ("save_as", ("CTRL_SHIFT_S",), "doc_file/11"),
    ("info", (), "doc_file/20"),
    ("undo", (), "doc_edit/20"),
    ("redo", (), "doc_edit/21"),
    ("cut", (), "doc_edit/30"),
    ("copy", (), "doc_edit/31"),
    ("paste", (), "doc_edit/32"),
    ("select_all", (), "doc_edit/33"),
    ("replace", ("CTRL_H",), "doc_edit/40"),
    ("replace_all", (), "doc_edit/41"),
    ("source", (), "doc_view/10"),
    ("preview", (), "doc_view/11"),
    ("image", (), "doc_view/12"),
    ("picture_mode", ("p",), "doc_view/15"),
    ("zoom_in", ("+", "="), "doc_view/16"),
    ("zoom_out", ("-",), "doc_view/17"),
    ("zoom_fit", ("0",), "doc_view/18"),
    ("pan_up", ("UP",), None),
    ("pan_down", ("DOWN",), None),
    ("pan_left", ("LEFT",), None),
    ("pan_right", ("RIGHT",), None),
    ("pan_page_up", ("PGUP",), None),
    ("pan_page_down", ("PGDN",), None),
    ("pan_page_left", ("HOME",), None),
    ("pan_page_right", ("END",), None),
    ("hex", ("SHIFT_F4", "h"), "doc_view/13"),
    ("wrap", ("F2", "w"), "doc_view/20"),
    ("language", (), "doc_view/22"),
    ("follow", ("f",), "doc_view/30"),
    ("numbers", (), "doc_view/31"),
    ("spaces", (), "doc_view/32"),
    ("range", (), "doc_view/33"),
    ("find", ("F7", "/", "CTRL_F"), "doc_search/10"),
    ("next", ("SHIFT_F7", "n"), "doc_search/11"),
    ("previous", ("ALT_F7", "N"), "doc_search/12"),
    ("case", (), "doc_search/13"),
    ("goto", ("ALT_F8", "g"), "doc_search/20"),
    ("mark", ("CTRL_B",), "doc_search/21"),
    ("marks", (), "doc_search/22"),
    ("outline", (), "doc_search/23"),
)


def register(app, edit, edit_other):
    """Add the commands. ``edit(app, window, mode="editor")`` and
    ``edit_other(app, window)`` are what F4 and Alt+F4 do where the window has
    no copy to edit yet, or ConVU's own editor is not the answer."""
    def add(name, fn, keys, menu, when=None, checked=None):
        app.add_command("doc." + name, fn, keys=keys, menu=menu, when=when, checked=checked,
                        scope=DocumentWindow)

    add("save", lambda app, win: win.invoke("save"), ("F2", "CTRL_S"), "doc_file/10",
        lambda app, win: win.can("save") and (win.editing or win.dirty))
    add("reload", lambda app, win: win.reload(), ("F5",), "doc_file/12",
        lambda app, win: win.document is not None and not win.document.saving)
    add("escape", lambda app, win: win.escape(), ("ESCAPE",), None)
    add("close", lambda app, win: win.close(), ("F3",), "doc_file/90")
    add("edit", lambda app, win: win.invoke("editor") if win.can("editor") and
        win.document.can_edit else edit(app, win), ("F4", "F6"), "doc_edit/10",
        lambda app, win: win.document is not None and not win.document.saving,
        lambda app, win: win.editing)
    add("edit_other", edit_other, ("ALT_F4",), "doc_edit/11")
    add("encoding", lambda app, win: win.encoding(), ("F8",), "doc_view/21",
        lambda app, win: win.editing or win.can("encoding"))
    add("live", lambda app, win: win.invoke("live") if win.can("live") else edit(app, win, "live"),
        (), "doc_view/14", lambda app, win: win.can("live") or win.could_live(),
        lambda app, win: win.checked("live"))
    for name, keys, menu in COMMANDS:
        add(name, lambda app, win, name=name: win.invoke(name), keys, menu,
            lambda app, win, name=name: win.can(name),
            lambda app, win, name=name: win.checked(name))


    # its label is ConVU's, which names the mode there is now
    app.actions.get("doc.picture_mode").label = _ModeLabel(app)


class _ModeLabel:
    """The label of the picture mode, in the words of ConVU."""

    def __init__(self, app):
        self.app = app

    def __str__(self):
        win = self.app.front
        cmd = win._commands.get("picture_mode") if isinstance(win, DocumentWindow) else None
        return text.t("act.doc.picture_mode") if cmd is None else cmd.text().replace("&", "")


class _Host(embed.DocumentHost):
    """What ConVU asks of the program around it. The widget with the keys is
    the one of this window: a window of the desk is not in the focus ring."""

    def __init__(self, app, window):
        super().__init__(app, notify=window.told)
        self.window = window

    def focused(self):
        return self.window.leaf()

    def place(self, doc):
        """The file as the panels name it, not the private copy of it."""
        return "".join(part for part, _at in places.segments(self.app.core, self.window.location))

    def properties(self, doc):
        """Those of the file, as the engine knows it."""
        self.app.properties.of_document(self.window, doc)

    def reason(self, error):
        """Without the path, which is that of the private copy."""
        return getattr(error, "strerror", None) or super().reason(error)


class _Workspace(embed.DocumentWorkspace):
    """ConVU's workspace. Every save, whoever asks for it, is that of the
    window: ConVU itself writes the private copy and nothing else."""

    def __init__(self, window, host, features):
        self.window = window
        super().__init__(host, features)

    def save(self, doc=None, *, save_as=False, callback=None, path=None):
        if path is not None:
            return super().save(doc, callback=callback, path=path)
        return self.window.save(save_as, callback)

    def write(self, callback):
        """Write the private copy; ``callback(ok)``."""
        return super().save(callback=callback)


class DocumentWindow(Widget):
    """One file in ConVU.

    ``location``  what the user sees as its place
    ``copy``      the private copy it is edited in (``features._outside``),
                  or None: the page shows its bytes from the engine
    ``source``    that source of the engine, or None
    ``editor``    may ConVU's own editor open? Not when the user chose
                  another one."""

    kind = "connav_document"
    stretch = "both"
    MENUS = MENUS
    MIN = (24, 6)
    framed = False

    def __init__(self, app, location, editor=True, copy=None):
        super().__init__(0, 0, 80, 22, focusable=False, frame="none")
        self.app, self.location, self.copy = app, location, copy
        self.source = None
        #: ``on_saved(window, then)``: ConVU wrote the copy, which has to go
        #: back; ``then(ok)`` after that. ``fn(window)``: Save As was asked
        #: for; the file has to be read again; the window was closed.
        self.on_saved = self.on_save_as = self.on_reload = self.on_closed = None
        self.released = self.closed = False
        #: The file is another one by now, and the user has not said that it
        #: is to be read again.
        self.kept = False
        #: The ``source`` the user was told has got longer.
        self.grown = None
        #: What is being read for this window; another one takes its place.
        self.asked = None
        #: The mode of ConVU that comes with the copy that is being made.
        self.next_mode = "editor"
        features = ("viewer", "editor") if editor else ("viewer",)
        self.workspace = _Workspace(self, _Host(app, self), features)
        self._commands = {cmd.id: cmd for cmd in self.workspace.commands()}

    def allow_editor(self):
        """The user asked for ConVU's own editor, whatever he chose earlier."""
        if "editor" not in self.workspace.features:
            self.workspace.features |= {"editor"}
            for pane in self.workspace.panes.values():
                pane.features |= {"editor"}
            self._commands = {cmd.id: cmd for cmd in self.workspace.commands()}

    def title_text(self):
        """The name of the file, with a mark while it has changes."""
        name = self.app.core.loc_name(self.location) or self.location
        return cut_middle(text.shown(name), 22) + (" *" if self.dirty else "")

    # ---- a file dropped on it ----------------------------------------------------------
    def drop_accepts(self, payload, lx, ly, mods):
        return True if self.app.dnd.is_file(payload) else None

    def on_drop(self, payload, lx, ly, mods, app):
        app.dnd.on_file(payload, self)

    # ---- the document ------------------------------------------------------------------
    @property
    def document(self):
        """The session of ConVU, or None."""
        return self.workspace.ws.active

    @property
    def editing(self):
        doc = self.document
        return doc is not None and doc.state.mode == "editor"

    @property
    def dirty(self):
        """Is there text that is not in the file?"""
        doc = self.document
        return doc is not None and (doc.dirty or bool(doc.saving)
                                    or self.copy is not None and self.copy.unsent)

    def open(self, path, source=None, new=False):
        """Show the bytes of ``source`` under the name ``path``, or without
        one the private copy ``path``; ``new``: an empty text that is saved
        there. False with a message when it cannot be opened; the source is
        closed then."""
        self.source = source
        if new:
            return self.workspace.new(path) is not None
        if self.workspace.open_path(path, source) is not None:
            return True
        if source is not None:
            source.close()
        self.app.say(self.workspace.errors[-1] if self.workspace.errors else path, "danger", 8)
        return False

    def swap(self, path, source=None, copy=None):
        """Show what was read anew in the place of the page, which keeps its
        view. False when it cannot be opened, or the user keeps his changes;
        the page is the old one then."""
        doc = self.document
        if doc is None or self.closed or not self.workspace.reload(doc, path, source):
            return False
        self.source, self.copy = source, copy
        self.released = self.kept = False
        return True

    def leaf(self):
        """The widget that has the keys: the editor, or the page."""
        pane = self.workspace.active_pane
        if pane is None:
            return None
        return pane.editor if self.editing and pane.editor is not None else pane.session.widget

    def line(self):
        """The number of the first line on the page, or None."""
        doc = self.document
        return None if doc is None or doc.view.hex or doc.widget is not doc.view \
            else doc.view.top_line

    def go_to(self, line=None, offset=None):
        """Show a line, or the one with the byte ``offset``: of the text, also
        where the page is not that (Markdown)."""
        doc = self.document
        if doc is None or line is None and offset is None:
            return
        if not self.editing and doc.widget is not doc.view and self.can("source"):
            self.invoke("source")
        view = self.leaf() if self.editing else doc.view if doc.widget is doc.view else None
        if view is None:
            return
        if line is not None and not getattr(view, "hex", False):
            view.goto_line(line)
        elif offset is not None:
            view.goto_offset(offset)

    # ---- the commands of ConVU -------------------------------------------------------------
    def can(self, name):
        cmd = self._commands.get(name)
        return cmd is not None and bool(cmd.enabled())

    def checked(self, name):
        cmd = self._commands.get(name)
        return cmd is not None and cmd.checked is not None and bool(cmd.checked())

    def invoke(self, name):
        cmd = self._commands.get(name)
        return cmd is not None and cmd.run()

    def encoding(self):
        """F8: the next encoding; the other half of a narrow live preview."""
        if self.can("narrow"):
            return self.invoke("narrow")
        if not self.editing:
            return self.invoke("encoding")
        pane = self.workspace.active_pane
        if pane.live:
            return None
        pane.editor.cycle_encoding()
        pane.session.view.set_encoding(pane.editor.encoding)

    def could_live(self):
        """Is the page Markdown that needs a copy before it can be edited?"""
        doc = self.document
        return doc is not None and self.copy is None and doc.state.mode == "markdown" \
            and "editor" in self.workspace.features

    def save(self, save_as=False, then=None):
        """F2: ConVU writes the copy and the owner sends it back; ``then(ok)``
        after both."""
        then = then or (lambda ok: None)
        if self.copy is None or self.document is None:
            if self.document is not None:
                self.say_unwritten()
            then(False)
        elif save_as:
            then(False)                 # whoever waits for a save got none: this is a dialog
            self.on_save_as(self)
        else:
            busy = bool(self.document.saving)

            def written(ok):
                if ok:
                    self.on_saved(self, then)
                else:
                    self.say_unwritten(busy)
                    then(False)
            self.workspace.write(written)

    def say_unwritten(self, busy=False):
        """ConVU did not write the text, and does not always say so: not when it
        still writes that of the last F2 (``busy``), not after a Cancel, and not
        before its editor has the file."""
        self.app.say(text.t("save.busy" if busy else "save.unwritten", name=text.shown(
            self.app.core.loc_name(self.location) or self.location)), "warning", 8)

    def reload(self):
        """F5: read the file again."""
        doc = self.document
        if doc is None or doc.saving:
            return
        if self.dirty and not doc.dirty and not self.app.confirm(
                text.t("save.conflict.title"), text.t("save.drop", name=text.shown(doc.name))):
            return                      # of changes that are not saved ConVU asks
        self.on_reload(self)

    def release(self):
        """Another program or a job gets the file. The page stays on the
        screen. The engine holds no file of the disk open; the reader of an
        archive is closed. The copy an editor has is another file."""
        doc = self.document
        if doc is None or self.copy is not None:
            return
        self.released = True
        if self.app.core.loc_archive_parts(self.location) is not None:
            doc.source.close()

    def told(self, event):
        """What ConVU has to say."""
        if event.kind == "error":
            self.app.say(event.value, "warning")
        elif event.kind == "progress":
            done, total = event.value
            if done < total:
                self.app.say(text.t("view.preparing", part=done * 100 // total))

    # ---- the end ---------------------------------------------------------------------------------
    def escape(self):
        """Escape: stop what is under way, else close."""
        doc, pane = self.document, self.workspace.active_pane
        if doc is None:
            self.close()
        elif doc.saving:
            doc.saving.cancel()
        elif pane.steps:
            pane.cancel_promotion()
        elif self.editing and pane.editor.on_key("ESCAPE", self.app):
            pass
        elif not self.editing and doc.view.busy:
            doc.view.cancel()
        else:
            self.close()

    def close(self, then=None):
        """Close the file, after ConVU's question when it has changes, and
        take the window away; ``then()`` after that. While a save is on its
        way the window waits for it, and stays when that comes to nothing."""
        copy, doc = self.copy, self.document
        if copy is not None and copy.busy:
            copy.waiting.append(lambda ok: self.close(then) if ok and not self.closed else None)
            return
        if copy is not None and copy.unsent and not doc.dirty:
            got = self.app.choose(text.t("save.leave", name=text.shown(doc.name)), [
                text.t("save.again"), text.t("save.discard"), text.t("save.cancel")], 2)
            if got == 0:
                self.save(then=lambda ok: self.close(then) if ok else None)
            if got != 1:
                return
            copy.unsent = False

        def over(closed):
            if not closed or self.closed:
                return
            self.closed = True
            if self.copy is not None:
                self.copy.unsent = False    # the user said so, or there is nothing
            self.app.desk_mode.remove(self)
            if self.on_closed is not None:
                self.on_closed(self)
            if then is not None:
                then()

        self.workspace.request_close(over)

    def dispose(self):
        """Close the file without a question (the end of ConNAV)."""
        self.workspace.dispose(discard=True)

    # ---- the widget ---------------------------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        work = self.workspace
        if (work.x, work.y, work.w, work.h) != (self.x, self.y, self.w, self.h):
            place(work, self.x, self.y, self.w, self.h)
            work.refresh()
        # what the terminal draws would cover a window in front of this one
        pixels = scr.graphics_enabled
        scr.graphics_enabled = pixels and app.front is self
        try:
            app.drawing(self.leaf() if focused else None, paint, work, scr, t, app, focused)
        finally:
            scr.graphics_enabled = pixels

    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        work, pane = self.workspace, self.workspace.active_pane
        if work.closing:                # a save that a close waits for
            if key == "ESCAPE":
                work.back()
            return True
        if pane is None:
            return self.run_key_action(key, app)
        if pane.session.saving and key != "ESCAPE":
            return True
        leaf = self.leaf()
        if self.editing:
            if key == "CTRL_C":
                pane.editor.copy(app)
                return True
            if len(key) == 1 or key in EDITOR_KEYS:
                pane.editor.on_key("BACKTAB" if key == "SHIFT_TAB" else key, app)
                return True
        elif key == "CTRL_C":
            said = leaf.copy_text() if hasattr(leaf, "copy_text") else ""
            if said:
                app.copy(said)
            return True
        return self.run_key_action(key, app) or bool(leaf.on_key(key, app))

    def on_paste(self, said, app):
        pane = self.workspace.active_pane
        return bool(self.editing and not pane.session.saving
                    and pane.editor.on_paste(said, app))

    def on_click(self, app, lx, ly, btn=0):
        self.workspace.on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        self.workspace.on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        self.workspace.on_release(app, lx, ly)

    def on_wheel(self, d, app):
        leaf = self.leaf()
        return bool(leaf is not None and leaf.on_wheel(d, app))

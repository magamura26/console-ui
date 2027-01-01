"""A terminal as the child of a raw window, and what stands there before it
has begun (``WaitingView``).

``TerminalBox`` gives every key, paste and mouse event to the
``TerminalView`` in it, except the keys of its own commands (those whose scope
is its class). ``KEYS_GO`` is the text the key bar shows in the place of the
cells while it is in front: F1 to F12 are keys of the program then.

``TerminalWindow`` is the one shell behind the panels (``app.console``),
``SessionWindow`` a shell or a program in a window of its own. ``RemoteWindow``
and ``RemoteSession`` are the same two for a program on the server of a site
(``features.remoteshell``).
"""
from console_ui.widgets import Widget, paint, place

from .. import text
from ..core import places
from .fit import cut_middle

__all__ = ["RemoteSession", "RemoteWindow", "SessionWindow", "TerminalBox", "TerminalWindow",
           "WaitingView"]


class WaitingView(Widget):
    """In the place of a ``TerminalView`` until there is a terminal. Keys and
    pastes go to ``sink(event)`` in the form a terminal gets them, so what was
    typed can be given to it later; the mouse has nothing to do here."""

    copy_mode = False

    def __init__(self, sink):
        super().__init__(0, 0, 80, 22, focusable=False, frame="none")
        self.sink = sink

    def draw(self, scr, t, app, focused):
        if self.h > 0:
            scr.text(self.x, self.y, text.t("shell.comes"), "dim", None, clip=self.w)

    def on_key(self, key, app):
        self.sink(key)
        return True

    def on_paste(self, said, app):
        self.sink(("PASTE", said))
        return True

    def on_click(self, app, lx, ly, btn=0):
        pass

    on_drag = on_release = on_click

    def on_wheel(self, d, app):
        return True


class TerminalBox(Widget):
    """``view``: the ``TerminalView``. ``back``: the command that leads away
    from here; the key bar names its key."""

    stretch = "both"

    def __init__(self, view, back, keys_go):
        super().__init__(0, 0, 80, 22, focusable=False, frame="none")
        self.view, self.BACK, self._keys_go = view, back, keys_go

    @property
    def KEYS_GO(self):
        # no key reaches the program while the view scrolls
        return "shell.copying" if self.view.copy_mode else self._keys_go

    def draw(self, scr, t, app, focused):
        view = self.view
        if (view.x, view.y, view.w, view.h) != (self.x, self.y, self.w, self.h):
            place(view, self.x, self.y, self.w, self.h)
        app.drawing(view if focused else None, paint, view, scr, t, app, focused)

    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        return self.run_key_action(key, app) or bool(self.view.on_key(key, app))

    def on_paste(self, said, app):
        return bool(self.view.on_paste(said, app))

    def on_click(self, app, lx, ly, btn=0):
        self.view.on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        self.view.on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        self.view.on_release(app, lx, ly)

    def on_wheel(self, d, app):
        return bool(self.view.on_wheel(d, app))


class TerminalWindow(TerminalBox):
    """The shell behind the panels. In the rows below lowered panels it shows
    the lines down to the cursor; the terminal keeps the size it has in front.
    A press there brings it to the front and does nothing else."""

    kind = "connav_terminal"
    MENUS = ("terminal",)
    _low = _lost = False                # drawn below the panels; the press is spent

    def __init__(self, view):
        super().__init__(view, "shell.panels", "shell.keys")

    def draw(self, scr, t, app, focused):
        self._low = app.desk.under(self)
        if not self._low:
            super().draw(scr, t, app, focused)
            return
        view, first = self.view, 0
        source = getattr(view, "source", None)
        if source is not None and not getattr(source, "failed", False):
            first = max(0, source.cursor()[1] - self.h + 1)
        at = self.x, self.y - first, self.w, max(1, app.rows - 2)
        if (view.x, view.y, view.w, view.h) != at:
            place(view, *at)
        app.drawing(None, paint, view, scr, t, app, False)

    def on_click(self, app, lx, ly, btn=0):
        self._lost, self._low = self._low, False
        if not self._lost:
            super().on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        if not self._lost:
            super().on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        lost, self._lost = self._lost, False
        if not lost:
            super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        return self._low or super().on_wheel(d, app)


class RemoteWindow(TerminalBox):
    """What runs on a server, behind the panels. ``shells``: the
    ``RemoteShells``. When the program has ended, Enter and Escape lead back
    to the panels."""

    kind = "connav_remote"
    MENUS = ("remote",)

    def __init__(self, shells, view):
        super().__init__(view, "remote.panels", "shell.keys")
        self.shells = shells

    def on_key(self, key, app):
        runner = self.shells.runner
        if key in ("ENTER", "ESCAPE") and runner is not None and runner.over \
                and not app.keymap.pending and not self.view.copy_mode:
            self.shells.leave()
            return True
        return super().on_key(key, app)


class SessionWindow(TerminalBox):
    """``runner``: what runs here (``features._console.Runner``).
    ``folder``: the location it was started in. ``name``: the title of a
    program; None: a shell, which is called like the folder it is in.
    ``on_close(self)``: the user closes the window. While nothing runs yet it
    ``waits``: what is typed is kept in ``held`` until ``began``.

    One key of the user never gets to the program: the one of the list of
    windows, the way out of here. When the program has ended the window stays
    until Enter or Escape, for what it said."""

    kind = "connav_session"
    MENUS = ()
    MIN = (20, 5)
    #: The commands whose keys are not given to the program.
    KEPT = ("desk.list",)

    def __init__(self, app, runner, folder, name=None, on_close=None):
        self.held = []
        super().__init__(WaitingView(self.held.append) if runner.term is None else
                         runner.term.view, "desk.list", "session.keys")
        self.app, self.runner, self.folder, self.name = app, runner, folder, name
        self.on_close, self.framed = on_close, False
        self.waits = runner.term is None

    def began(self, folder, typed=True):
        """The runner has begun, in ``folder``. ``typed``: it gets what was typed;
        not when that was for another folder."""
        self.view, self.folder, self.waits = self.runner.term.view, folder, False
        for event in self.held if typed else ():
            self.view.sink(event)
        del self.held[:]

    def title_text(self):
        said = self.name
        if said is None:
            at = self.at()
            said = text.t("session.title", folder=places.own_name(self.app.core, at) or at)
        if not self.runner.running and not self.waits:
            said += " " + text.t("session.over")
        return cut_middle(text.shown(said), 24)

    def at(self):
        """The location the prompt of the shell said last (``Runner.cwd``),
        else the one it began in."""
        core, path = self.app.core, self.runner.cwd
        if path:
            try:
                return core.loc_local(path)
            except (core.EngineError, UnicodeError, ValueError):
                pass
        return self.folder

    def drop_accepts(self, payload, lx, ly, mods):
        load = self.app.dnd.of(payload)
        # (names of a site are taken to say why they are no paths: ``on_session``)
        return True if load is not None and (load.local or load.site) and self.runner.running \
            and not self.view.copy_mode else None

    def on_drop(self, payload, lx, ly, mods, app):
        app.dnd.on_session(payload, self)

    def close(self):
        if self.on_close is not None:
            self.on_close(self)

    def on_key(self, key, app):
        if app.keymap.pending or any(key in app.action_keys(name) for name in self.KEPT):
            return False
        if not self.runner.running and not self.waits and key in ("ENTER", "ESCAPE"):
            self.close()
            return True
        return super().on_key(key, app)


class RemoteSession(SessionWindow):
    """A shell on the server of a site, in a window of the desk. Names of this
    machine are no names there: nothing can be dropped on it."""

    kind = "connav_remote_session"

    def drop_accepts(self, payload, lx, ly, mods):
        return None

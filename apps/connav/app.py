"""``ConnavApp``: the commander screen.

Row 0 is the menu bar, the last row the key bar, and between them a ``Desk``
with one maximised window without a frame that holds the two panels. That
window is ``raw``: every key goes to its widget first, and what the widget
has no use for goes on to the app (F9, F10).

Commands. Everything the panels do is a command (``add_command``): a console_ui
action of the scope "widget" that belongs to ``ui.screen.PaneHost``. Its key,
its place in a menu, its line in the palette and its cell in the key bar all
come from the one call. A command runs only while a ``PaneHost`` is in the
top window of the desk, so a viewer or a terminal in front has its keys to
itself. Such a program can have commands of its own: their scope is the class
of its widget. The features add the commands (package ``features``).

A widget in the top window may have ``MENUS``: names of menus, shown in the
place of those of the panels, in the menu bar and in the help of F1.

In desk mode (``desk_mode``, ``ui.desk``) every pane has a window of its own.
Code that is about the folders in front uses ``pane``, ``other_pane`` and
``panes`` and need not know the mode; ``panels`` is only for what the two
panels alone can do.

Hooks, all lists that features append to:

``entered_hooks``       ``fn(app, pane)``: a pane shows another folder
``save_hooks``          ``fn(app)``: the screen ends; save your state file
``close_hooks``         ``fn(app)``: ConNAV ends for good (``close``); let go
                        of files. There is no loop any more
``location_providers``  ``fn(app) -> [(label, location), ...]``: entries of
                        the location menu. None for the location: a remark;
                        a function: ``fn(app, pane)`` is called when the
                        entry is picked
``openers``             ``fn(app, pane, location, row) -> bool``: Enter on a
                        file; the first that answers True has opened it
``status_sources``      ``fn(app) -> str``: a text for the right end of the
                        key bar, "" for none
``quit_hooks``          ``fn(app) -> bool``: the user wants to leave (F10,
                        the menu); one that answers False keeps ConNAV open
``makers``              ``fn(app, pane, location) -> bool``: Shift+F4, a new
                        file of that name; the first that answers True has
                        opened it (the editor)

Jobs (copy, delete, pack, ...) are started through ``board``
(``ui.jobs_view.JobBoard``).
"""
import os
import signal
import sys
import threading
import time

from console_ui import config, i18n
from console_ui.app import App
from console_ui.help_window import help_window
from console_ui.widgets_window import Desk, Window

from . import __version__, features, text
from .core import engine as _engine
from .core import places, state
from .ui import help as help_pages
from .ui.fit import cut_middle, wrapped
from .ui.ask_rows import ask_rows
from .ui.desk import DeskMode
from .ui.jobs_view import JobBoard
from .ui.keybar import KeyBar
from .ui.pane import Pane, Tab
from .ui.screen import CommanderPanels, PaneHost

__all__ = ["Command", "ConnavApp"]


class _Label:
    """The label of an action: the text ``key`` in the language there is now."""

    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __str__(self):
        return text.t(self.key)


class Command:
    """One command of ConNAV; see ``ConnavApp.add_command``."""

    __slots__ = ("id", "fn", "scope", "menu", "when", "checked", "shown")

    def __init__(self, id, fn, scope, menu, when, checked, shown=None):  # noqa: A002
        self.id, self.fn, self.scope = id, fn, scope
        self.menu, self.when, self.checked, self.shown = menu, when, checked, shown

    def listed(self, app):
        """Is it named in the menus and in the help?"""
        return self.shown is None or bool(self.shown(app))

    def enabled(self, app, pane):
        if isinstance(self.scope, type):
            return isinstance(pane, self.scope) and app.front is pane and (
                self.when is None or bool(self.when(app, pane)))
        if self.scope != "app" and app.host is None:
            return False
        if self.scope == "pane" and pane is None:
            return False
        return self.when is None or bool(self.when(app, pane))

    def run(self, app, pane):
        """True unless the command said that it had nothing to do."""
        try:
            return app.doing(self.id, self.fn, app, pane) is not False
        except app.core.EngineError as e:
            app.say_error(e.code, getattr(e, "path", None), getattr(e, "reason", None))
            return True


class _Desk(Desk):
    """The desk of ``app``. Which window is on top says whether there is a
    command line, and every change of that ends in ``layout``.

    With lowered panels the window of the shell is open right under theirs and
    has the rows they leave free, until it comes to the front whole."""

    def __init__(self, app, windows):
        self._app_of, self._clear = app, ()
        super().__init__(windows, taskbar=False, on_close=app.desk_mode.closing,
                         on_menu=lambda win, _app: app.window_menu(win))

    def layout(self):
        self._stack()
        self._app_of.arrange(self)
        super().layout()

    def _stack(self):
        """Put the window of the shell where it belongs under the panels."""
        app, panels, shell = self._app_of, self.find("panels"), self.find("shell")
        if panels is None or shell is None or app.desk_mode.on:
            return
        if shell.open and self.wins.index(shell) > self.wins.index(panels):
            return                      # it was brought to the front
        low = app.panels.lowered > 0
        if low:
            self.wins.remove(shell)
            self.wins.insert(self.wins.index(panels), shell)
        shell.open = low

    def under(self, child):
        """Is ``child`` that of the shell, open under the panels?"""
        panels, shell = self.find("panels"), self.find("shell")
        return (panels is not None and shell is not None and shell.child is child and shell.open
                and self.wins.index(shell) < self.wins.index(panels))

    def rect(self, win):
        x, y, w, h = super().rect(win)
        if win.key in ("panels", "shell"):
            shell = self.find("shell")
            free = self._app_of.panels.cut(h) if shell is not None and self.under(shell.child) \
                else 0
            if free:
                return (x, y, w, h - free) if win.key == "panels" else (x, y + h - free, w, free)
        return x, y, w, h

    def _settle(self, win):
        """A window that is cut because the terminal is small gets the place it
        is shown at when the mouse or a key takes it. That is not yet a move."""
        given = getattr(win, "given", None)
        own = given is not None and given == win.spot_now
        super()._settle(win)
        if own:
            win.give()

    def draw(self, scr, t, app, focused):
        app.desk_mode.name_windows()
        above, clear = [], []
        for win in reversed(self.wins):
            if win.open:
                x, y, w, h = self.rect(win)
                if not any(x < ax + aw and ax < x + w and y < ay + ah and ay < y + h
                           for ax, ay, aw, ah in above):
                    clear.append(win.child)
                above.append((x, y, w, h))
        super().draw(scr, t, app, focused)
        self._clear = tuple(clear)

    def was_drawn(self, child):
        """Did the last frame show all of ``child``, with no window over it?"""
        return any(c is child for c in self._clear)


class ConnavApp(App):
    """See the module text.

    ``left`` / ``right``
        locations to show, as the user typed them (resolved); None: what the
        state file has, else ``here``.
    ``here``
        the location used when there is nothing else (default: the current
        folder).
    ``look``
        ``fn([location, ...]) -> [line, ...]``: what unfinished jobs left in
        a folder; asked once for each folder of the start, on a worker. The
        lines are kept in ``leftover_lines`` for the caller to print.
    ``desk``
        begin in desk mode, also when the last run ended with the panels.
    ``layout``
        the name of the stored layout to begin with.
    """

    chrome = "hotkeys"
    show_size = False
    LOGO = "CONNAV"
    LOGO_PICTURE = True
    tick_interval = None
    idle_repaint = "auto"
    paste = True
    key_reports = True
    config_name = "connav"
    SHORTCUTS = dict(App.SHORTCUTS, fps=None, uncapped=None)
    SYSTEM_MENU = ("app.help", None, "app.theme", "app.language", "app.fps", "app.uncapped",
                   None, "app.about", "connav.quit")
    #: The menus of the bar, from left to right. "left" and "right" show the
    #: commands with the menu "side", each for the panel on that side.
    MENUS = ("left", "files", "commands", "shell", "options", "right", "window")
    #: The state file of the panels.
    STATE = "panels"
    #: Seconds a dialog that opened by itself takes no key and no click after
    #: it was drawn: what arrives then was meant for something else.
    SETTLE = 0.3
    #: Called, on another thread, when the end of the run has worked on the
    #: state files for ``SLOW_SAVE`` seconds: the screen is gone by then, and
    #: a disk that is busy with a large copy can take long.
    saving = None
    SLOW_SAVE = 0.5

    #: Where the help pages are (``ui.help``): the package with ``help/``.
    HELP_SOURCE = __package__

    #: The command that runs now, or whose answer came back from a worker: a
    #: dialog it opens has the help of that command.
    _command = None
    _helping = False                    # the help window is open

    #: What colours the names in the panels have (``features.filters``); None
    #: while the first panels are made.
    colours = None

    #: The desk; None while it is made.
    desk = None

    def __init__(self, left=None, right=None, here=None, look=None, desk=False, layout=None,
                 **kw):
        super().__init__(title=text.t("app.name"), **kw)
        i18n.on_change(self._speak)     # held weakly
        self._speak(i18n.lang)
        self.engine = _engine.get()
        self.core = _engine.load()
        self.pump = _engine.pump(self, self.engine)
        self.pump.on_error = self._pump_failed
        self.commands = {}
        self.entered_hooks, self.save_hooks = [], []
        self.location_providers, self.openers, self.status_sources = [], [], []
        self.quit_hooks, self.makers, self.close_hooks = [], [], []
        #: What stands before a ":" in the command line and is for ConNAV:
        #: ``prefixes["zip"] = fn(app, pane, rest)`` (``features.shell``). A
        #: function with the attribute ``anywhere`` True is also called where
        #: no command can be given (a panel that is not on the disk).
        self.prefixes = {}
        #: What the user said yes to on the way to a folder: the blocks of
        #: ``places.way``, for both panels and as long as ConNAV runs. A link
        #: is known by its name and its text: one that is replaced by a link
        #: with another text is asked about again.
        self.allowed = set()
        #: The top of an archive that was opened -> can it be changed?
        self.archives = {}
        #: The signal that ended the run, or None.
        self.ended_by = None
        self._drives = (0.0, None)
        self._late = False              # the next dialog is one of ``unasked``
        self._until = None              # and closes by itself when this answers True
        #: Calls of ``work`` that have not come back.
        self.working = 0
        self.leftover_lines = []
        self.save_errors = []
        self._look = look
        self._menu_extra = []
        self._dead_keys = (None, frozenset())
        self._started = False
        self._fills = True              # lowered panels start the shell, once
        #: The command line widget: one row above the key bar while the
        #: panels are in front. None: no row.
        self.command_line = None

        #: name -> ``ui.desk.WindowKind``: the windows a layout can have.
        self.window_kinds = {}
        self.desk_mode = DeskMode(self)
        #: Every pane there is, those of the two panels and of all windows.
        self.panes = []
        self._named, self._wants = (left, right), (bool(desk), layout)

        self.board = JobBoard(self)
        self.panels = self._panels(left, right, here)
        self._unsearched = list(self.panels.panes)
        window = Window("panels", text.t("app.name"), self.panels, closable=False,
                        resizable=False, raw=True, frame="none")
        window.maxed = True
        self.desk = self.add(_Desk(self, [window]))
        self.key_capture = self.desk.capture
        self.hotkeys = KeyBar(self)
        self.hotkeys_status = self._status
        self.on_resize = lambda _app: self.arrange()
        self.help = self._help_text
        self.pump.subscribe("roots", self._drives_changed)
        self.entered_hooks += [ConnavApp._entered, lambda app, pane: app.fill_below(pane)]

        self._own_actions()
        features.load(self)
        self.apply_config(config.load())
        self.load_keys()
        self.arrange()

    # ---- the language ---------------------------------------------------------------
    def _speak(self, code):
        """The library is in the language ``code`` from now on, and ConNAV with
        it. Without a table of its own for that ConNAV is in English, and sets
        the library to English too, so that no screen has two languages. That
        is for this run: the config file keeps what the user chose, for the
        other programs that read it."""
        if not text.known(code):
            i18n.set(i18n.DEFAULT)      # comes back here with that
        elif code != text.language:
            text.load(code)

    def languages(self):
        """Those that ConNAV has a table for, of the library's."""
        return [(code, name) for code, name in super().languages() if text.known(code)]

    def pick_lang(self):
        """The language list; with one language a message that says so, and
        nothing is chosen or saved."""
        found = self.languages()
        if len(found) > 1:
            super().pick_lang()
        else:
            self.message_box("info", i18n.t("menu.language.title"),
                             wrapped(text.t("lang.only", name=found[0][1]), 60))

    def _own_actions(self):
        """The actions of the app: Ctrl+C and Ctrl+Q do not quit, F9 is the
        menu and F10 the way out, as in Far."""
        for gone in ("app.quit", "app.menu", "devtools.inspector"):
            self.actions.remove(gone)
        palette = self.actions.get("app.palette")
        self.actions.remove("app.palette")
        self.actions.add(palette.copy(keys=("F11", "CTRL_SHIFT_P")))
        self.add_command("connav.menu", lambda app, pane: app.open_menu(), keys=("F9",),
                         scope="app")
        self.add_command("connav.quit", lambda app, pane: app.leave(), keys=("F10",),
                         menu="files/90", scope="app")
        self.add_command("connav.key_layer", lambda app, pane: app.hotkeys.next_layer(),
                         menu="options/20", scope="app")
        self.add_menu_action("commands/90", "app.palette")
        self.add_menu_action("options/10", "app.keys")

    # ---- commands -------------------------------------------------------------------
    def add_command(self, id, fn, keys=(), menu=None, when=None, checked=None,  # noqa: A002
                    scope="pane", shown=None):
        """Add the command ``id`` ("pane.up").

        ``fn(app, pane)``   what it does, with the pane it is for. False: it
                            had nothing to do, and the key goes on.
        ``keys``            the default keys; the first one that this
                            terminal can send is shown in the menu.
        ``menu``            "<menu>/<number>": ``files``, ``commands``,
                            ``shell``, ``options``, ``window``, or ``side`` for
                            the Left and Right menus. The number orders the entries; a
                            line divides one ten from the next.
        ``when(app, pane)`` more conditions; ``checked(app, pane)`` a state
                            that the menu shows as a mark.
        ``scope``           "pane": there is an active pane; "panels": the
                            panels are in front, also when both are hidden;
                            "app": always (a global action, for the few that
                            are not about the panels); or a class of
                            widget: that widget is in the top window, and
                            ``pane`` is the widget.
        ``shown(app)``      False: the menus and the help leave it out now.

        The label is the text ``act.<id>``, the cell in the key bar
        ``bar.<id>``."""
        cmd = self.commands[id] = Command(id, fn, scope, menu, when, checked, shown)
        more = {"label": _Label("act." + id), "keys": keys}
        if isinstance(scope, type):
            self.actions.add(id, lambda widget, app: cmd.run(app, widget), scope="widget",
                             kind=scope, enabled=lambda widget, app: cmd.enabled(app, widget),
                             **more)
        elif scope == "app":
            self.actions.add(id, lambda _app, app: cmd.run(app, app.pane),
                             enabled=None if when is None else
                             (lambda _app, app: cmd.enabled(app, app.pane)), **more)
        elif scope in ("pane", "panels"):
            self.actions.add(id, lambda host, app: cmd.run(app, host.pane), scope="widget",
                             kind=PaneHost,
                             enabled=lambda host, app: app.host is host
                             and cmd.enabled(app, host.pane), **more)
        else:
            raise ValueError("unknown scope %r" % (scope,))
        return cmd

    def add_menu_action(self, menu, action_id):
        """Put an action that is no command (one of console_ui's) in a menu."""
        self._menu_extra.append((menu, action_id))

    #: What has the focus while the widget of a raw window is drawn: the
    #: child of it that shows the caret, or None (``drawing``).
    _inner = None

    def focused(self):
        return super().focused() if self._inner is None else self._inner

    def drawing(self, inner, fn, *args):
        """``fn(*args)``, a draw call, with ``inner`` as the focused widget.
        A window of the desk is out of the focus ring, so a container in it
        would draw every child as if it had no keys."""
        was, self._inner = self._inner, inner
        try:
            return fn(*args)
        finally:
            self._inner = was

    def focus_path(self):
        """The widget in the top raw window has the keys, not the desk: its
        actions are the first the menus, the palette, the key bar and chords
        look at."""
        path = super().focus_path()
        window = self.desk.active() if path and path[0] is self.desk else None
        return (window.child,) + path if window is not None and window.raw else path

    def keys_path(self):
        """``focus_path`` without a desk that gets no keys: those of a raw
        window go to its widget and then to the app, past the window keys of
        the desk (F6, F8, F9)."""
        path = self.focus_path()
        return tuple(w for w in path if w is not self.desk) if path[:1] != (self.desk,) else path

    def palette_commands(self):
        hidden = ["%s: " % self.group_title("window")] if self.keys_path() != self.focus_path() \
            else []
        return [row for row in super().palette_commands() if not row[0].startswith(tuple(hidden))]

    # ---- the panes --------------------------------------------------------------------
    @property
    def front(self):
        """The widget in the top window of the desk, or None."""
        window = self.desk.active()
        return None if window is None else window.child

    @property
    def host(self):
        """The ``PaneHost`` in the top window of the desk, or None."""
        child = self.front
        return child if isinstance(child, PaneHost) else None

    @property
    def pane(self):
        """The pane that has the keys, or None."""
        host = self.host
        return None if host is None else host.pane

    @property
    def other_pane(self):
        host = self.host
        return None if host is None else host.other

    def seen(self, pane):
        """Is ``pane`` on the screen? A window that fills the desk covers
        every one under it; what a host shows of its panes it says itself
        (``PaneHost.shows``). Only a pane that is seen is checked for changes
        on disk."""
        for window in reversed(self.desk.wins):
            if window.open:
                child = window.child
                if isinstance(child, PaneHost) and child.shows(pane):
                    return True
                if window.maxed:
                    return False
        return False

    def drives(self):
        """``engine.roots(False)`` for drawing: asked again after a second,
        or when the engine says that something changed."""
        now = time.monotonic()
        at, found = self._drives
        if found is None or now - at > 1.0:
            found = self.engine.roots(False)
            self._drives = (now, found)
        return found

    def _drives_changed(self, *_event):
        self._drives = (0.0, None)

    def command_empty(self):
        """Is the command line empty? Plain characters go to it otherwise."""
        line = self.command_line
        return line is None or not line.value

    def _panels(self, left, right, here):
        """The panels of the last time, with what the user named now."""
        core = self.core
        if here is None:
            here = core.loc_local(os.getcwd())
        kept = self._kept = state.load(self.STATE)
        kept = kept if isinstance(kept, dict) and kept.get("version") == 1 else {}
        stored = kept.get("panes")
        stored = stored if isinstance(stored, list) else []
        panes = []
        for side, given in enumerate((left, right)):
            data = stored[side] if side < len(stored) and isinstance(stored[side], dict) else {}
            tabs, at = self.tabs_of(data)
            if not tabs:
                tabs = [Tab(here)]
            if given is not None:
                tabs[at].location, tabs[at].cursor, tabs[at].stored = given, None, False
            panes.append(self.new_pane(*tabs, at=at))
        ratio = kept.get("ratio")
        ok = isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and 0 <= ratio <= 1
        panels = CommanderPanels(self, panes[0], panes[1], ratio=ratio if ok else 0.5)
        if kept.get("left_on") is False and kept.get("right_on") is not False:
            panels.left_on = False
        elif kept.get("right_on") is False:
            panels.right_on = False
        if kept.get("active") == 1:
            panels.active_index = 1
        low = kept.get("lowered")
        if type(low) is int and 0 < low <= self.MOST_LOWERED:
            panels.lowered = low
        panels._settle()
        return panels

    def fill_below(self, pane):
        """The panels of the last run were lowered: once, when the active one
        shows its folder, the shell starts for the rows below them."""
        if self._fills and self.panels.lowered and pane is self.pane and \
                not self.desk_mode.on:
            self._fills = False
            self.console.start(pane)

    def lower(self, pane, by):
        """Ctrl+Up (``by`` 1) and Ctrl+Down (-1): the panels are a row lower, or
        higher, than they are on the screen. The first time the shell starts;
        when it had ended, the height from before comes back with it."""
        panels, room = self.panels, self.desk.work()[3]
        if self.desk.find("shell") is None:
            if by > 0 and room > panels.LEAST:
                self._fills = False
                panels.lowered = panels.lowered or 1
                self.console.start(pane)
        else:
            now, was = panels.cut(room), panels.lowered
            if by > 0:
                panels.lowered = now + 1
                if panels.cut(room) == now:
                    panels.lowered = was        # they are as low as they can be
            elif now:
                panels.lowered = now - 1
        self.desk.layout()
        self.invalidate()

    #: Rows a state file can take from the panels.
    MOST_LOWERED = 1000
    #: Tabs of one pane out of a state file.
    MOST_TABS = 100

    def tabs_of(self, data):
        """``(tabs, index of the active one)`` out of what ``Pane.state()``
        stored; no tabs when there is nothing to be used in it."""
        found = data.get("tabs")
        tabs = [Tab.from_state(self.core, d)
                for d in (found if isinstance(found, list) else [])[:self.MOST_TABS]]
        tabs = [t for t in tabs if t is not None]
        at = data.get("tab")
        return tabs, at if type(at) is int and 0 <= at < len(tabs) else 0

    def new_pane(self, *tabs, at=0):
        """A pane with ``tabs``, which nothing shows yet and which has opened
        no folder yet."""
        pane = Pane(self, list(tabs), at)
        if self.colours is not None:
            self.colours.dress(pane)
        self.panes.append(pane)
        self.pump.watch(pane)
        return pane

    def drop_pane(self, pane):
        """The end of a pane."""
        if pane in self.panes:
            self.panes.remove(pane)
            self.pump.unwatch(pane)
            pane.close()

    def open_first(self, pane):
        """Open the folder a new pane begins with."""
        tab = pane.tab
        if tab.stored:
            pane.open_stored()
        elif any(pane is p and given is not None
                 for p, given in zip(self.panels.panes, self._named)):
            pane.go(tab.location, tab.cursor, step=None, climb=True, trust=places.NAMED)
        else:                           # the folder ConNAV was started in
            pane.go(tab.location, tab.cursor, step=None, climb=True, trust=places.PICKED,
                    ask=False)

    def _start(self):
        desk, layout = self._wants
        if self.layouts.begin(layout, self._named):
            self._unsearched = list(self.panes)
            return
        for pane in self.panels.panes:
            self.open_first(pane)
        if desk:
            self.desk_mode.to_desk()

    def _entered(self, pane):
        """The first folder of a pane: what did jobs leave there?"""
        if pane not in self._unsearched:
            return
        self._unsearched.remove(pane)
        at = pane.location
        if self._look is None or self.core.loc_scheme(at) != "file":
            return

        def look():
            return [] if places.on_server(self.engine, self.core, at) else self._look([at])

        def found(lines):
            new = [line for line in lines if line not in self.leftover_lines]
            if new:
                self.leftover_lines.extend(new)
                self.say(text.t("start.leftover"), "warning", 6)

        self.work(look, done=found, failed=lambda e: None)

    # ---- layout ------------------------------------------------------------------------
    def arrange(self, desk=None):
        """Give the desk its rows: all but the menu bar, the key bar and,
        with the panels in front, the command line. In desk mode the row of
        the command line stays: else the windows would move when another kind
        of window comes to the front."""
        desk = self.desk if desk is None else desk
        line, window = self.command_line, desk.active()
        shown = line is not None and window is not None and isinstance(window.child, PaneHost)
        kept = shown or line is not None and self.desk_mode.on
        desk.x, desk.y = 0, 1
        desk.w, desk.h = self.cols, max(0, self.rows - (3 if kept else 2))
        if line is not None:
            line.hidden = not shown
            line.x, line.y, line.w = 0, self.rows - 2, self.cols
        if self.desk is not None:
            self.desk_mode.follow()

    # ---- menus --------------------------------------------------------------------------
    def menus(self):
        """The menu bar. The items of a menu are made when it is opened
        (``menu_items``): this is asked for at every frame."""
        return [(self.SYSTEM_MENU_LABEL, self.system_menu_items)] + [
            (text.t("menu." + name), (lambda name=name: self.items_of(name)))
            for name in self.menu_names()]

    def menu_names(self):
        """The menus of what is in front. In desk mode the Window menu is
        always there."""
        names = tuple(getattr(self.front, "MENUS", self.MENUS))
        return names + ("window",) if self.desk_mode.on and "window" not in names else names

    def window_menu(self, win):
        """The menu of a right click on a title, on the taskbar and beside
        the windows."""
        if not self.desk_mode.on:
            return None
        if win is not None and win.open:
            self.desk.lift(win)
        return self.items_of("window")

    def menu_items(self, items):
        return super().menu_items(items() if callable(items) else items)

    def open_menu(self):
        """F9: the menu bar, on the menu of the active panel; in a window
        without panels on its first own menu."""
        self.open_menubar(1 + (self.menu_names().index("right") if self.host is self.panels
                               and self.panels.active_index else 0))

    def items_of(self, name):
        """The items of the menu ``name``."""
        side = {"left": 0, "right": 1}.get(name)
        pane = self.pane if side is None else self.panels.pane_at(side)
        want = "side" if side is not None or name == "pane" else name
        rows = [(cmd.menu, n, cmd) for n, cmd in enumerate(self.commands.values())
                if cmd.menu and cmd.menu.partition("/")[0] == want and cmd.listed(self)]
        rows += [(menu, len(self.commands) + n, aid)
                 for n, (menu, aid) in enumerate(self._menu_extra)
                 if menu.partition("/")[0] == want]
        rows = sorted((int(menu.partition("/")[2]), n, what) for menu, n, what in rows)
        marks = any(isinstance(what, Command) and what.checked for _o, _n, what in rows)
        out, section = [], None
        for order, _n, what in rows:
            if section is not None and order // 10 != section:
                out.append({"sep": True})
            section = order // 10
            out.append(self._item(what, pane, marks))
        return out or [{"label": text.t("menu.empty"), "disabled": True, "action": None}]

    def _item(self, what, pane, marks):
        aid = what.id if isinstance(what, Command) else what
        if isinstance(what, Command) and isinstance(what.scope, type):
            pane = self.front
        action, target = self.find_action(aid)
        item = {"label": action.menu_label(), "action_id": aid, "hint": self.key_hint(aid)}
        if isinstance(what, Command):
            item["action"] = lambda app: what.run(app, pane)
            on = what.enabled(self, pane)
            if marks:
                set_ = on and what.checked is not None and what.checked(self, pane)
                item["label"] = ("\u221a " if set_ else "  ") + item["label"]
        else:
            item["action"] = lambda app: app.run_action(aid)
            on = target is not None and action.is_enabled(target, self)
        if not on:
            item["disabled"] = True
        return item

    def key_hint(self, action_id):
        """The key a menu shows for an action: the first one bound that a
        terminal of this system can send, "" when there is none."""
        keymap = self._keys_fresh()
        kept, dead = self._dead_keys
        if kept != keymap.version:
            dead = frozenset(k for k, _ids in self.unreachable_keys())
            self._dead_keys = (keymap.version, dead)
        for key in self.action_keys(action_id):
            if key not in dead:
                return self.key_text(key)
        return ""

    def unreachable_keys(self, platform=None, kitty=False):
        """``Keymap.unreachable`` for the keys of ConNAV."""
        return self._keys_fresh().unreachable(platform or sys.platform, [CommanderPanels],
                                              kitty=kitty, extended=True)

    # ---- help, status, messages -------------------------------------------------------------
    #: The pages of F1, in this order: the text ``help.page.<name>`` is the
    #: heading, ``help.page.<name>.text`` what stands under it.
    HELP_PAGES = ("around", "copy", "delete", "archive", "find", "rename", "attributes",
                  "compare", "temp", "shell", "viewers", "layouts", "sftp", "farkeys",
                  "safety", "gaps")

    def _help_text(self, _widget, _app):
        """The help of F1: the lines of ``help_rows``."""
        return [line for _aid, line in self.help_rows()]

    def show_help(self, w=None):
        """F1: the help window at the page of what is in front (``ui.help``).
        Without help pages the lines of ``help_rows``."""
        if not self._open_help(()):
            super().show_help(w)

    def _open_help(self, names):
        """The help at the first of ``names`` that has a page, else at that of
        the window in front. False when there is no page at all."""
        book = help_pages.book(self)
        if not book:
            return False
        self._helping = True
        try:
            help_window(self, book, tuple(names) + help_pages.here(self))
        finally:
            self._helping = False
        return True

    def doing(self, command, fn, *args):
        """``fn(*args)`` as a part of the command with the id ``command``."""
        was, self._command = self._command, command
        try:
            return fn(*args)
        finally:
            self._command = was

    def key_blocks(self):
        """The commands of the help, in four parts: ``{menu: ids}`` of what is
        in front ("": no menu); the ids there that have no key; ``[(heading,
        ids)]`` of the other windows; and that of console_ui's own actions. A
        command that the menus leave out now (``listed``) is in none."""
        front = self.front
        listed = [cmd for cmd in self.commands.values() if cmd.listed(self)]
        here = [cmd for cmd in listed
                if not isinstance(cmd.scope, type) or isinstance(front, cmd.scope)]
        menus = self._help_menus()
        blocks = {}
        for cmd in here:
            if self.action_keys(cmd.id):
                blocks.setdefault((cmd.menu or "/").partition("/")[0], []).append(cmd.id)
        bare = [cmd.id for cmd in here if not self.action_keys(cmd.id)
                and (cmd.menu or "").partition("/")[0] in menus]
        done = {aid for name in menus for aid in blocks.get(name, ())} | set(bare)
        others, kinds = {}, {}
        for cmd in listed:
            if cmd.id not in done:
                name = cmd.scope.__name__ if isinstance(cmd.scope, type) else "panes"
                others.setdefault(name, []).append(cmd.id)
        for action in self.actions.all():
            if action.id not in self.commands:
                kinds.setdefault(action.id.partition(".")[0], []).append(action.id)
        return ({name: blocks[name] for name in menus if name in blocks}, bare,
                [(text.t("help.win." + name), ids) for name, ids in others.items()],
                [(text.t("help.kind." + name) if text.has("help.kind." + name) else name, ids)
                 for name, ids in kinds.items()])

    def _help_menus(self):
        """The menus whose commands come first in the help, in this order."""
        front = self.front
        return ("commands", "side", "files", "shell", "window", "options", "") \
            if self.host is not None else (self.menu_names() if hasattr(front, "MENUS")
                                           else ()) + ("",)

    def key_entry(self, aid):
        """``(keys, title)`` of an action: where it is found instead, when it
        has no key."""
        keys = ", ".join(self.key_text(k) for k in self.action_keys(aid))
        return (keys or self._help_column(self.commands.get(aid), aid),
                self.actions.get(aid).title())

    def unsent_lines(self):
        """A sentence for every key that this terminal may not send."""
        dead = self.unreachable_keys()
        lost = {key for key, _ids in dead}
        out = []
        for key, ids in dead:
            for aid in ids:
                other = ", ".join(self.key_text(k) for k in self.action_keys(aid) if k not in lost)
                out.append(text.t("help.unsent.line", key=self.key_text(key),
                                  what=self.actions.get(aid).title(),
                                  instead=other or self._help_column(self.commands.get(aid), aid)))
        return out

    def help_rows(self):
        """``(action id or None, line)`` for every line of the help: the keys
        of what is in front, the pages, the keys of the other windows, those
        of console_ui's fields and dialogs, and the keys this terminal may
        not send. A command that the menus leave out now (``listed``) has no
        line."""
        out = []

        def say(said, aid=None):
            out.append((aid, said))

        def head(said):
            if out:
                say("")
            say(said)

        def para(key):
            say("")
            for line in wrapped(text.t(key), 68):
                say(line)

        def entry(aid):
            say("%-22s %s" % self.key_entry(aid), aid)

        blocks, keyless, others, kinds = self.key_blocks()
        for name in self._help_menus():
            if name in blocks:
                head(text.t("help." + (name or "keys")))
                for aid in blocks[name]:
                    entry(aid)
            if name == "files":
                para("help.about.links")
                if sys.platform == "linux":
                    para("help.about.drives")
                para("help.about.edit")
            if name == "commands":
                para("help.about.find")
                para("help.about.temp")
                para("help.about.attributes")
            if name == "window" and self.desk_mode.on:
                para("help.about.desk")
            if name == "shell":
                for about in ("help.about.shell", "help.about.asks", "help.about.names",
                              "help.about.again", "help.about.others", "help.about.batch"):
                    para(about)

        if keyless:
            head(text.t("help.no_key"))
            for aid in keyless:
                entry(aid)

        para("help.more")
        for name in self.HELP_PAGES:
            head(text.t("help.page." + name))
            for line in wrapped(text.t("help.page.%s.text" % name), 68):
                say(line)

        if others:
            head(text.t("help.others"))
            for heading, ids in others:
                head(heading)
                for aid in ids:
                    entry(aid)

        head(text.t("help.library"))
        for heading, ids in kinds:
            head(heading)
            for aid in ids:
                entry(aid)

        unsent = self.unsent_lines()
        if unsent:
            head(text.t("help.unsent"))
            for said in unsent:
                for line in wrapped(said, 68):
                    say(line)
        return out

    def _help_column(self, cmd, aid):
        """What stands in the place of the keys for an action without one."""
        if cmd is None:
            if aid.startswith("window."):
                return text.t("help.col.unused")     # every window of ConNAV keeps its keys
            if aid in self.SYSTEM_MENU:
                return text.t("help.col.system")
            return text.t("help.col.palette")
        name = (cmd.menu or "").partition("/")[0]
        if name == "side":
            return text.t("help.col.sides")
        if not name:
            return text.t("help.col.palette")
        if text.has("menu." + name):
            return text.t("help.col.menu_of", menu=text.t("menu." + name))
        return text.t("help.col.menu")

    def about_lines(self):
        return self.about_rows("Navigator", "ConNAV", __version__, (
            ("File engine", "v%s" % self.core.__version__),
            ("Interface", "v%s" % self.core.ENGINE_ABI))) + ["(c) 2026 by dprezzz of DEF IT"]

    def _status(self, _app):
        """The right end of the key bar: a chord that waits for its next key,
        then what the features say."""
        said = [self._flash] if self._flash else []
        said += [s for s in (source(self) for source in self.status_sources) if s]
        return "  ".join(said)

    def say(self, said, role="info", seconds=4):
        """A message in the corner. Safe for any name in it."""
        self.toast(text.shown(said), role, seconds)

    def say_error(self, code, path=None, reason=None):
        """The sentence for an engine error code, as a message."""
        self.say(text.error(code, path, reason), "danger", 6)

    # ---- dialogs that open by themselves --------------------------------------------------------
    # A worker or a job may have a question at any moment, also while the user
    # types into something else. None of those keys may answer it.
    def keys_go_to(self, pane):
        """Would a key typed now go to ``pane``: no dialog, no menu and no
        progress box is open, the command line is empty, and the pane is the
        active one?"""
        return (self.overlay is None and not self._blockers and self.command_empty()
                and self.pane is pane)

    def when_free(self, fn, *args):
        """Call ``fn(*args)``, which opens a dialog, when no dialog and no
        menu is open, as ``unasked`` does."""
        if self.overlay is None:
            self.unasked(fn, *args)
        else:
            self.call_later(0.2, self.when_free, fn, *args)

    def unasked(self, fn, *args, until=None, **kw):
        """``fn(*args, **kw)``. The first dialog it opens takes no input that
        was typed before it was on the screen, nor in the ``SETTLE`` seconds
        after that. ``until()``: True closes it, as Escape does."""
        self._late, self._until = True, until
        try:
            return fn(*args, **kw)
        finally:
            self._late, self._until = False, None

    def ask_yes(self, title, said, rows=(), until=None, whole=False):
        """A question that opens by itself: True for yes. No is the default,
        and there is no letter that answers it. ``rows``: a list under the
        question, which scrolls when it is long; with ``whole`` nothing of
        it is cut, and there is no yes before all of it was on the screen. Of
        the question itself nothing is ever cut."""
        return self.unasked(ask_rows, self, title, said, rows,
                            [i18n.t("dialog.yes"), i18n.t("dialog.no")], whole=whole,
                            until=until) == 0

    def drop_typed(self):
        """Forget what was read and waits for the loop; a size counts all the
        same."""
        self.outside.forget()
        kept = [ev for ev in self._pending if ev == "EOF" or ev[0] in ("RESIZE", "MODS")]
        self._pending.clear()
        self._pending.extend(kept)

    def _dispatch(self, key):
        if key == "ALT_\r":             # what a terminal without the kitty protocol sends
            key = "ALT_ENTER"
        if not self.outside.hold(key):
            super()._dispatch(key)

    def _with_help(self, handle, command):
        """``handle`` of a dialog that ``command`` opened: F1 in it is the
        help of that command, where there are help pages."""
        def handled(ev):
            if ev == "F1" and self._open_help(help_pages.of_dialog(command)):
                return self._CONTINUE
            return handle(ev)
        return handled

    def modal(self, handle, draw, **kw):
        if draw is not None and not self._helping and self._command is not None \
                and self._command not in help_pages.OWN_KEYS:
            handle = self._with_help(handle, self._command)
        late, self._late = self._late, False
        until, self._until = self._until, None
        if until is not None:
            kw["finished"] = until
        if not late or draw is None:
            return super().modal(handle, draw, **kw)
        self.drop_typed()
        drawn = []

        def draw_late(scr):
            draw(scr)
            if not drawn:
                drawn.append(time.monotonic())

        def handle_late(ev):
            if ev != "EOF" and (not drawn or time.monotonic() - drawn[0] < self.SETTLE):
                return self._CONTINUE
            return handle(ev)

        return super().modal(handle_late, draw_late, **kw)

    def _pump_failed(self, exc, _event):
        self.say(text.t("app.failed", what="%s: %s" % (type(exc).__name__, exc)), "danger", 8)

    # ---- work off the loop thread --------------------------------------------------------------
    def work(self, fn, *args, done=None, failed=None, **kw):
        """Run ``fn(*args, **kw)``, a call that waits, on a worker thread;
        ``done(result)`` or ``failed(exception)`` run on the loop thread
        after it. Without ``failed`` the error is shown."""
        self.working += 1
        command = self._command

        def ok(result, _app):
            self.working -= 1
            if done is not None:
                self.doing(command, done, result)

        def bad(e, _app):
            self.working -= 1
            if failed is not None:
                self.doing(command, failed, e)
            elif isinstance(e, self.core.EngineError):
                self.say_error(e.code, getattr(e, "path", None), getattr(e, "reason", None))
            else:
                self._pump_failed(e, None)

        try:
            return self.run_worker(lambda _worker: fn(*args, **kw), on_done=ok, on_error=bad)
        except BaseException:
            self.working -= 1                   # no thread could be started
            raise

    def say_link(self, name, said):
        """A link in an archive is not opened: name it and what it holds
        (None when that cannot be read)."""
        self.say(text.t("view.link", name=cut_middle(text.shown(name), 24),
                        target="?" if said is None else text.shown(said)), "warning", 8)

    def open_file(self, pane, location, row):
        """Enter on a file: the first of ``openers`` that takes it. A link in
        an archive is not opened: what it names is whatever its maker wrote."""
        if (row[4] or 0) & places.LINK and self.core.loc_archive_parts(location) is not None:
            self.work(places.held, self.engine, self.core, location, pane.away,
                      done=lambda said: self.say_link(row[0], said))
            return
        for opener in self.openers:
            if opener(self, pane, location, row):
                return
        self.say(text.t("file.no_opener", name=row[0]))

    # ---- the run -------------------------------------------------------------------------------
    def leave(self):
        """End ConNAV unless one of ``quit_hooks`` answers False."""
        for hook in list(self.quit_hooks):
            if hook(self) is False:
                return
        self.quit()

    def run(self):
        if not self._started:
            self._started = True
            self._start()
        old = self._signals()
        try:
            return super().run()
        finally:
            tell = None
            if self.saving is not None:
                tell = threading.Timer(self.SLOW_SAVE, self.saving)
                tell.daemon = True
                tell.start()
            try:
                self.save_state()
            finally:
                if tell is not None:
                    tell.cancel()
            for sig, handler in old:
                signal.signal(sig, signal.SIG_DFL if handler is None else handler)

    def _signals(self):
        """SIGHUP (the terminal is gone) and SIGTERM end the loop like F10,
        without a question, so the state is saved. Returns what to put back.
        Windows has neither; off the main thread they stay as they are."""
        old = []
        if sys.platform == "win32":
            return old

        def ended(signum, _frame):
            self.ended_by = signum
            self.quit()

        for sig in (signal.SIGHUP, signal.SIGTERM):
            try:
                old.append((sig, signal.signal(sig, ended)))
            except ValueError:
                break
        return old

    def save_state(self):
        """Write the state files: the panels', and those of the features.
        What could not be saved is in ``save_errors``."""
        self.save_errors = []
        panels, on = self.panels, self.desk_mode.on
        panes, active = self.desk_mode.pair() if on else (panels.panes, panels.active_index)
        data = {
            "version": 1, "ratio": panels.ratio, "lowered": panels.lowered, "active": active,
            "left_on": on or panels.left_on, "right_on": on or panels.right_on,
            "panes": [pane.state() for pane in panes]}
        if self.save(self.STATE, data, self._kept):
            self._kept = data
        for hook in list(self.save_hooks):
            hook(self)

    def save(self, name, data, was=None):
        """Save one state file at the end of the run, on this thread; True
        when the file has ``data``. ``was``: what the file holds; the same
        data is not written again. While ConNAV runs a save belongs on a
        worker (``work``): on Windows it can wait for half a second."""
        if was is not None and data == was:
            return True
        why = state.save(name, data)
        if why is not None:
            self.save_errors.append(why)
        return why is None

    def close(self):
        """Call ``close_hooks``, cancel the jobs that still work, close the
        listings and stop the pump. The app does not run again."""
        try:
            for hook in list(self.close_hooks):
                hook(self)
            self.panels.drop_cover()
        finally:
            self.board.close()
            for pane in list(self.panes):
                pane.close()
            self.pump.close()

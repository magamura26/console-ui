"""The command registry: one table of client commands from which the four
surfaces are built (plan, "Menus and keys: one command registry, four
surfaces"):

    prefix table    key after the prefix (default Ctrl+B) -> command
    global table    keys that act without the prefix (F1: command palette)
    menu bar        App.menubar: Session, Window, Pane, Record, View, Help;
                    items carry ``hint`` = the binding
    palette         App.command_palette entries ``(label, callback, keys)``
    context menu    the pane's right-click menu

A ``Command`` is ``(id, label, menu, key, handler, enabled, global_key,
context, repeat)``; ``handler(app)`` and ``enabled(app)`` take the
``ClientApp``. Bindings are read from and saved to
``config.load/save(app="conmux")``::

    {"prefix": "CTRL_B",
     "keys": {"split-horizontal": "|", "kill-pane": null},   # prefix table
     "global_keys": {"command-palette": "F1"},
     "palette": ["#000000", ...]}                           # 16 ANSI colours

Only bindings that differ from the defaults are written. Every surface is
built from the registry when it is shown, so a rebinding shows everywhere.
Later groups add commands with ``Registry.add`` (overview and stats are
here already as disabled placeholders).

Imports nothing from console_ui; key names are console_ui's (``"CTRL_B"``,
``"F1"``, ``"%"``).
"""

MENUS = ("&Session", "&Window", "&Pane", "&Record", "&View", "&Help")
DEFAULT_PREFIX = "CTRL_B"


def _overlays():
    """``conmux.client_overlays`` (statistics, processes, search), loaded
    when one of them is used."""
    from conmux import client_overlays
    return client_overlays


def _always(app):
    return True


def _never(app):
    return False


def _has_layout(app):
    return app.layout is not None


def _has_pane(app):
    return bool(app.active_view)


def _has_panes(app):
    return app.layout is not None and len(app.layout.rects) + len(app.layout.floating) > 1


def _has_windows(app):
    return app.layout is not None and len(app.layout.windows) > 1


def _writable(app):
    return app.layout is not None and not app.readonly


def _writable_pane(app):
    return _writable(app) and bool(app.active_view)


def _has_selection(app):
    v = app.active_view
    return v is not None and bool(v.copy_mode) and v.selection is not None


def _recording(app):
    return _writable(app) and app.recording()


def _can_rewind(app):
    return _writable_pane(app) and app.active_pane not in app.decks


class Command(object):
    __slots__ = ("id", "label", "menu", "key", "handler", "enabled", "global_key",
                 "context", "repeat", "help")

    def __init__(self, id, label, menu, key, handler, enabled=_always, global_key=None,
                 context=False, repeat=False, help=None):
        self.id = id
        self.label = label          # "&"-marked accelerator allowed
        self.menu = menu            # one of MENUS (without "&"), or None
        self.key = key              # default prefix-table key, or None
        self.handler = handler
        self.enabled = enabled
        self.global_key = global_key
        self.context = context      # in the pane's right-click menu
        self.repeat = repeat        # another press within REPEAT_SECS needs no prefix
        self.help = help

    @property
    def plain_label(self):
        return self.label.replace("&", "")

    def __repr__(self):
        return "<Command %s>" % self.id


def key_text(key):
    """``"CTRL_B"`` -> ``"Ctrl+B"`` (as ``App.key_text``); one character
    stays as it is."""
    if not key:
        return ""
    if key == " ":
        return "Space"
    if len(key) == 1:
        o = ord(key)
        if o < 0x20:
            return "Ctrl+" + chr(o + 64)        # "\x1c" (Ctrl+\) as a terminal sends it
        return key
    mods = {"CTRL": "Ctrl", "SHIFT": "Shift", "ALT": "Alt", "META": "Meta"}
    parts = key.split("_")
    out = []
    while len(parts) > 1 and parts[0] in mods:
        out.append(mods[parts.pop(0)])
    rest = "_".join(parts)
    special = {"PGUP": "PgUp", "PGDN": "PgDn", "BACKTAB": "Shift+Tab"}
    if rest in special:
        rest = special[rest]
    elif len(rest) > 1 and not (rest[0] == "F" and rest[1:].isdigit()):
        rest = rest.title()
    out.append(rest)
    return "+".join(out)


class Registry(object):
    """The commands and their bindings (see the module text)."""

    REPEAT_SECS = 0.5

    def __init__(self, commands=(), cfg=None):
        self._cmds = []
        self._by_id = {}
        self.prefix = DEFAULT_PREFIX
        self.keys = {}              # id -> prefix-table key (None: unbound)
        self.global_keys = {}       # id -> global key
        self._tables = None
        for c in commands:
            self.add(c)
        if cfg:
            self.load(cfg)

    # ---- the table ----------------------------------------------------------------
    def add(self, cmd):
        if cmd.id in self._by_id:
            raise ValueError("command %r registered twice" % cmd.id)
        self._cmds.append(cmd)
        self._by_id[cmd.id] = cmd
        self.keys[cmd.id] = cmd.key
        self.global_keys[cmd.id] = cmd.global_key
        self._tables = None
        return cmd

    def __iter__(self):
        return iter(self._cmds)

    def __len__(self):
        return len(self._cmds)

    def get(self, cid):
        return self._by_id.get(cid)

    # ---- bindings -----------------------------------------------------------------
    def _build(self):
        pre, glob = {}, {}
        for c in self._cmds:
            k = self.keys.get(c.id)
            if k and k not in pre and k != self.prefix:
                pre[k] = c.id
            g = self.global_keys.get(c.id)
            if g and g not in glob and g != self.prefix:
                glob[g] = c.id
        self._tables = (pre, glob)
        return self._tables

    def prefix_table(self):
        """``{key: command id}`` of the keys after the prefix."""
        return (self._tables or self._build())[0]

    def global_table(self):
        """``{key: command id}`` of the keys that act without the prefix."""
        return (self._tables or self._build())[1]

    def bind(self, cid, key, table="prefix"):
        """Bind ``key`` (None: unbind) to command ``cid`` in ``table``
        (``"prefix"`` or ``"global"``); the key leaves any other command of
        that table."""
        if cid not in self._by_id:
            raise KeyError(cid)
        target = self.keys if table == "prefix" else self.global_keys
        if key:
            for other, k in target.items():
                if k == key and other != cid:
                    target[other] = None
        target[cid] = key or None
        self._tables = None

    def set_prefix(self, key):
        if not key:
            raise ValueError("the prefix key cannot be empty")
        self.prefix = key
        self._tables = None

    def binding(self, cid):
        """``(prefix key, global key)`` of ``cid``; ``send-prefix`` is the
        prefix pressed twice."""
        if cid == "send-prefix":
            return self.prefix, None
        return self.keys.get(cid), self.global_keys.get(cid)

    def hint(self, cid):
        """The binding as menus show it: ``"Ctrl+B %"``, ``"F1"``, both
        joined by ``", "``, or ``""``."""
        k, g = self.binding(cid)
        out = []
        if k:
            out.append("%s %s" % (key_text(self.prefix), key_text(k)))
        if g:
            out.append(key_text(g))
        return ", ".join(out)

    def load(self, cfg):
        """Apply a ``config.load(app="conmux")`` dict; bad entries are
        ignored."""
        p = cfg.get("prefix")
        if isinstance(p, str) and p:
            self.prefix = p
        for name, target in (("keys", "prefix"), ("global_keys", "global")):
            block = cfg.get(name)
            if not isinstance(block, dict):
                continue
            for cid, k in block.items():
                if cid in self._by_id and (k is None or (isinstance(k, str) and k)):
                    self.bind(cid, k, target)
        self._tables = None

    def to_config(self, cfg=None):
        """``cfg`` (a copy) with ``prefix``, ``keys`` and ``global_keys``
        holding what differs from the defaults."""
        out = dict(cfg or {})
        out["prefix"] = self.prefix
        out["keys"] = {c.id: self.keys.get(c.id) for c in self._cmds
                       if self.keys.get(c.id) != c.key}
        out["global_keys"] = {c.id: self.global_keys.get(c.id) for c in self._cmds
                              if self.global_keys.get(c.id) != c.global_key}
        if not out["keys"]:
            del out["keys"]
        if not out["global_keys"]:
            del out["global_keys"]
        return out

    # ---- surfaces -----------------------------------------------------------------
    def menubar(self, app, run, menus=None):
        """``App.menubar``: ``[(label, [item, ...]), ...]`` in ``MENUS``
        order (or ``menus``); ``run(cid)`` runs a command."""
        out = []
        for m in (menus or MENUS):
            name = m.replace("&", "")
            items = []
            for c in self._cmds:
                if c.menu != name:
                    continue
                items.append({"label": c.label, "hint": self.hint(c.id),
                              "disabled": not c.enabled(app), "command": c.id,
                              "action": (lambda a, _id=c.id: run(_id))})
            if items:
                out.append((m, items))
        return out

    def palette(self, app, run):
        """``App.command_palette`` entries for every command."""
        out = []
        for c in self._cmds:
            label = "%s: %s" % (c.menu or "conmux", c.plain_label)
            if not c.enabled(app):
                label += " (not available)"
            out.append((label, (lambda a, _id=c.id: run(_id)), self.hint(c.id)))
        return out

    def context_items(self, app, run):
        """The pane's right-click menu: enabled context commands."""
        return [{"label": c.label, "command": c.id, "action": (lambda a, _id=c.id: run(_id))}
                for c in self._cmds if c.context and c.enabled(app)]

    def help_lines(self, menus=None):
        """Every binding, by menu, for the help popup."""
        lines = ["Prefix: %s (press it twice to send it to the pane)" % key_text(self.prefix), ""]
        width = 4 + max([len(self.hint(c.id)) for c in self._cmds] + [8])
        for m in (menus or MENUS):
            name = m.replace("&", "")
            cmds = [c for c in self._cmds if c.menu == name]
            if not cmds:
                continue
            lines.append(name)
            for c in cmds:
                lines.append("  %-*s%s" % (width, self.hint(c.id) or "-", c.plain_label))
            lines.append("")
        return lines[:-1]


def default_commands():
    """The client's commands with their default keys (tmux's where tmux has
    one). Handlers are ``ClientApp`` methods."""
    C = Command
    cmds = [
        # Session
        C("rename-session", "&Rename session...", "Session", "$",
          lambda a: a.cmd_rename_session(), _writable),
        C("detach", "&Detach", "Session", "d", lambda a: a.cmd_detach()),
        C("choose-session", "&Choose session...", "Session", "s",
          lambda a: a.cmd_choose_session(), _has_layout),
        C("kill-session", "&Kill session...", "Session", "K",
          lambda a: a.cmd_kill_session(), _writable),
        C("kill-server", "Kill ser&ver...", "Session", "X",
          lambda a: a.cmd_kill_server(), _writable),
        # Window
        C("new-window", "&New window", "Window", "c", lambda a: a.cmd_new_window(),
          _writable, context=True),
        C("rename-window", "&Rename window...", "Window", ",",
          lambda a: a.cmd_rename_window(), _writable, context=True),
        C("next-window", "Ne&xt window", "Window", "n", lambda a: a.cmd_window_step(1),
          _has_windows),
        C("previous-window", "&Previous window", "Window", "p",
          lambda a: a.cmd_window_step(-1), _has_windows),
        C("last-window", "&Last window", "Window", "l", lambda a: a.cmd_last_window(),
          _has_windows),
        C("choose-window", "&Choose window...", "Window", "w",
          lambda a: a.cmd_choose_window(), _has_layout),
        C("filemanager", "&File manager", "Window", "f", lambda a: a.cmd_filemanager(True),
          _writable, context=True,
          help="a new window with a file-manager pane; palette: fm"),
    ]
    for n in range(10):
        cmds.append(C("select-window-%d" % n, "Window &%d" % n, "Window", str(n),
                      (lambda a, _n=n: a.cmd_select_window_index(_n)),
                      (lambda a, _n=n: a.window_by_index(_n) is not None)))
    cmds += [
        C("kill-window", "&Kill window", "Window", "&", lambda a: a.cmd_kill_window(),
          _writable),
        # Pane
        C("split-horizontal", "Split left/&right", "Pane", "%",
          lambda a: a.cmd_split("h"), _writable, context=True),
        C("split-vertical", "Split top/&bottom", "Pane", '"',
          lambda a: a.cmd_split("v"), _writable, context=True),
        C("filemanager-split", "Split with a &file manager", "Pane", "e",
          lambda a: a.cmd_filemanager(False), _writable_pane, context=True),
    ]
    for d, k, label in (("left", "LEFT", "&Left"), ("right", "RIGHT", "Ri&ght"),
                        ("up", "UP", "&Up"), ("down", "DOWN", "&Down")):
        cmds.append(C("select-pane-%s" % d, "Select pane %s" % label, "Pane", k,
                      (lambda a, _d=d: a.cmd_select_direction(_d)), _has_panes, repeat=True))
    cmds.append(C("next-pane", "&Next pane", "Pane", "o", lambda a: a.cmd_next_pane(),
                  _has_panes))
    cmds.append(C("zoom-pane", "&Zoom pane", "Pane", "z", lambda a: a.cmd_zoom(),
                  _has_pane, context=True))
    for d, k in (("left", "CTRL_LEFT"), ("right", "CTRL_RIGHT"), ("up", "CTRL_UP"),
                 ("down", "CTRL_DOWN")):
        cmds.append(C("resize-pane-%s" % d, "Move border %s" % d, "Pane", k,
                      (lambda a, _d=d: a.cmd_resize(_d)), _has_panes, repeat=True))
    cmds += [
        C("send-prefix", "Send &prefix key", "Pane", None, lambda a: a.cmd_send_prefix(),
          _has_pane),
        C("kill-pane", "&Kill pane", "Pane", "x", lambda a: a.cmd_kill_pane(), _writable,
          context=True),
        # Record (X6.5)
        C("record-start", "&Start recording...", "Record", "R",
          lambda a: a.cmd_record_start(), _writable_pane, context=True),
        C("record-stop", "S&top recording", "Record", "E", lambda a: a.cmd_record_stop(),
          _recording),
        C("record-mark", "Set a book&mark...", "Record", "M", lambda a: a.cmd_record_mark(),
          _writable_pane),
        C("flight-recorder", "&Flight recorder on/off", "Record", "F",
          lambda a: a.cmd_flight_recorder(), _writable_pane),
        C("rewind", "&Rewind", "Record", "U", lambda a: a.cmd_rewind(), _can_rewind,
          context=True),
        C("save-replay", "Save re&play...", "Record", "Y", lambda a: a.cmd_save_replay(),
          _writable_pane),
        C("open-recording", "&Open recording...", "Record", "O",
          lambda a: a.cmd_open_recording(), _has_pane),
        # View
        C("copy-mode", "&Copy mode", "View", "[", lambda a: a.cmd_copy_mode(), _has_pane,
          context=True),
        C("copy-selection", "Cop&y selection", "View", "+",
          lambda a: a.active_view.copy_selection(), _has_selection, context=True,
          help="copy mode: the selection (a drag selects) to the clipboard, as Enter does"),
        C("page-up", "&Page up in history", "View", "PGUP", lambda a: a.cmd_page_up(),
          _has_pane),
        C("overview", "&Overview", "View", "W", lambda a: a.cmd_overview(), _has_layout,
          help="every window of the session as a live thumbnail; arrows and Enter jump"),
        C("processes", "&Processes", "View", "P", lambda a: _overlays().procs_overlay(a),
          _has_pane),
        C("search-all", "S&earch all panes...", "View", "/", lambda a: _overlays().search_overlay(a),
          _has_layout),
        C("stats", "&Statistics", "View", "I", lambda a: _overlays().stats_overlay(a),
          _has_layout),
        C("theme", "&Theme...", "View", "T", lambda a: a.cmd_theme(), help="a console_ui theme, "
          "with the 16 ANSI colours that fit it for the panes; saved"),
        C("open-link", "Open the &link under the cursor", "View", "h", lambda a: a.cmd_open_link(),
          _has_pane, help="copy mode: move onto a link, press O; Ctrl+click opens one too"),
        C("refresh", "&Redraw", "View", "r", lambda a: a.cmd_refresh()),
        C("menu", "&Menu bar", "View", "m", lambda a: a.cmd_menu()),
        C("command-palette", "Command p&alette", "View", ":", lambda a: a.cmd_palette(),
          global_key="F1"),
        # Help
        C("help", "&Key bindings", "Help", "?", lambda a: a.cmd_help()),
        C("bind-key", "&Bind a key...", "Help", "b", lambda a: a.cmd_bind_key()),
    ]
    from conmux import client_x7                   # X7.2 ... X7.6: layouts, sync, marks
    cmds += client_x7.commands()
    from conmux import client_jobs                 # F3.3: the jobs panel (View > Jobs)
    cmds += client_jobs.commands()
    from conmux import client_x7c                   # X7.1, X7.11, X7.10: floats, overview, polish
    cmds += client_x7c.commands()
    return cmds

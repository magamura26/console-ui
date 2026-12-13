"""Server commands of X7.2: layout presets and layout files.

``select-layout`` arranges a window's panes by a preset, ``apply-layout``
creates the windows of a layout (the data of a layout file, validated here
again: the server never trusts what a client sends), ``dump-layout`` gives a
window as layout data (``save-layout``). ``new {layout}`` creates a session
from a layout (``Server.cmd_new`` calls ``new_extended``).

A mixin of ``conmux.core.Server``.
"""
import os

from conmux import layout
from conmux import layouts
from conmux import model
from conmux.commands import CmdError, _bool

__all__ = ["LayoutCommands"]

#: panes one command may create
MAX_NEW_PANES = 128


class LayoutCommands(object):
    # ---- presets --------------------------------------------------------------------
    def cmd_select_layout(self, c, args):
        """``select-layout {name | cycle: true, window?}`` -> ``{window, name,
        panes}``: the window's panes (in tree order) arranged by a preset
        (``even-horizontal``, ``even-vertical``, ``main-horizontal``,
        ``main-vertical``, ``tiled``), or by the one after the last preset
        applied (``cycle``). Zoom ends; sizes follow."""
        w = self._window(c, args)
        if _bool(args, "cycle"):
            name = layouts.next_preset(w.preset)
        else:
            name = args.get("name")
            if name not in layouts.PRESETS:
                raise CmdError("bad-args", "name must be one of %s" % ", ".join(layouts.PRESETS))
        ids = layout.leaves(w.tree)
        w.zoomed = 0
        w.preset = name
        if len(ids) > 1:
            w.tree = layouts.preset_tree(name, ids)
            self.size_panes(w)
        self.touch(w.session)
        self.send_layout(w.session)
        return {"window": w.id, "name": name, "panes": len(ids)}

    # ---- layout files -----------------------------------------------------------------
    def specs_of(self, args, key="layout"):
        """The validated ``WindowSpec`` list of ``args[key]`` (layout file
        data); ``bad-args`` with the validator's message otherwise."""
        data = args.get(key)
        if not isinstance(data, dict):
            raise CmdError("bad-args", "%s must be layout data (an object)" % key)
        try:
            specs = layouts.parse(data, key)
        except layouts.LayoutError as e:
            raise CmdError("bad-args", str(e))
        if sum(len(ws.panes) for ws in specs) > MAX_NEW_PANES:
            raise CmdError("bad-args", "%s: more than %d panes in all" % (key, MAX_NEW_PANES))
        return specs

    def build_windows(self, s, specs, env, base_cwd):
        """Create the windows of ``specs`` in session ``s`` (panes spawned at
        the size the layout gives them); the shown window is the one marked
        active, else the first. Nothing is left behind when a spawn fails.
        Returns the new windows."""
        built = []
        try:
            for ws in specs:
                built.append(self._build_window(s, ws, env, base_cwd))
        except BaseException:
            for w in built:
                for p in list(w.panes.values()):
                    p.window = None
                    self.ps.kill(p)
                w.panes.clear()
                if w in s.windows:
                    s.windows.remove(w)
            raise
        shown = next((w for w, ws in zip(built, specs) if ws.is_active), built[0])
        s.select(shown)
        return built

    def _build_window(self, s, ws, env, base_cwd):
        cols, rows = s.size
        base = self.ps.peek_id()
        n = len(ws.panes)
        ids = [base + i for i in range(n)]
        tree = layouts.relabel(ws.tree, dict(enumerate(ids)))
        rects = layout.place(tree, (0, 0, cols, rows))
        spawned = []
        try:
            for i, ps in enumerate(ws.panes):
                r = rects[ids[i]]
                if ps["kind"] == "fm":          # F3: no process, two directories
                    pane = self._build_fm(ps, max(1, r[2]), max(1, r[3]), env, base_cwd)
                    spawned.append(pane)
                    assert pane.id == ids[i]
                    continue
                pane = self._spawn(ps["command"], max(1, r[2]), max(1, r[3]), env,
                                   layouts.resolve_cwd(ps["cwd"], base_cwd))
                spawned.append(pane)
                assert pane.id == ids[i]
        except BaseException:
            for p in spawned:
                self.ps.kill(p)
            raise
        first = spawned[0]
        name = ws.name or (os.path.basename(first.argv[0]) if first.argv else "files") or "shell"
        index = ws.index if ws.index is not None and s.window_by_index(ws.index) is None \
            else s.free_index()
        w = model.Window(self.new_id("window"), s, index, name)
        w.tree = tree
        for pane, ps in zip(spawned, ws.panes):
            w.panes[pane.id] = pane
            pane.window = w
            if ps["command"]:
                pane.restart = list(ps["command"])
            if ps["title"]:
                pane.feed_text("\x1b]2;%s\x07" % layouts.valid_title(ps["title"]))
            self.rec.pane_added(pane)
        w.active = ids[ws.active] if ws.active < n else ids[0]
        s.windows.append(w)
        s.windows.sort(key=lambda x: x.index)
        return w

    def _build_fm(self, ps, cols, rows, env, base_cwd):
        """A file-manager pane of a layout: ``cwd`` is its left panel (default
        ``$HOME``), ``right`` the right one (default: the same)."""
        home = self.ps.base_env.get("HOME") or "/"
        left = layouts.resolve_cwd(ps["cwd"], base_cwd) or home
        right = layouts.resolve_cwd(ps["right"], base_cwd) if ps["right"] else None
        try:
            return self.fm.make_pane(cols, rows, left, right, env)
        except Exception as e:  # noqa: BLE001 - a bad path in the data
            raise CmdError("bad-args", "file-manager pane: %s" % e)

    def cmd_apply_layout(self, c, args):
        """``apply-layout {layout, cwd, env, session?}`` -> ``{windows: [id],
        panes: [id]}``: new windows from layout data (the content of a
        layout file, ``apps/conmux/docs/layouts.md``); relative directories
        count from ``cwd``. The first of them (or the one marked active) is
        shown. Invalid data creates nothing."""
        s = self._session(c, args, "session")
        specs = self.specs_of(args)
        built = self.build_windows(s, specs, args.get("env", []), args.get("cwd"))
        self.touch(s)
        self.send_layout(s)
        self._focus(c, s)
        return {"windows": [w.id for w in built],
                "panes": [p for w in built for p in layout.leaves(w.tree)]}

    def cmd_dump_layout(self, c, args):
        """``dump-layout {window?, session?, all?: bool}`` -> ``{layout}``: the
        window (or, with ``all``, every window of ``session``) as layout-file
        data: split structure and ratios, each pane's directory (OSC 7, else
        ``/proc/<pid>/cwd``), the command declared for it and its title."""
        if _bool(args, "all"):
            s = self._session(c, args, "session")
            res = {"layout": layouts.session_to_spec(s)}
            n = sum(len(w.floats) for w in s.windows)
        else:
            w = self._window(c, args)
            res = {"layout": {"version": layouts.VERSION, "windows": [layouts.window_to_spec(w)]}}
            n = len(w.floats)
        if n:                                       # X7.1: a layout file holds tiled panes only
            res["notes"] = ["%d floating pane%s not saved: a layout file holds the tiled panes"
                            % (n, "" if n == 1 else "s")]
        return res

    # ---- new {layout} -------------------------------------------------------------------
    def new_extended(self, c, args, name, size):
        """``new`` with ``layout`` (X7.2) or ``attach`` (X7.3)."""
        env, cwd = args.get("env", []), args.get("cwd")
        if args.get("attach"):
            s = self.attach_or_restore(c, args, name)
            if s is not None:
                w = s.active
                self._focus(c, s)
                return {"session": s.id, "name": s.name, "window": w.id, "pane": w.active,
                        "existing": True}
        specs = self.specs_of(args) if args.get("layout") is not None else None
        s = self.create_session(name, size, None, env, cwd, specs=specs)
        w = s.active
        self._focus(c, s)
        return {"session": s.id, "name": s.name, "window": w.id, "pane": w.active}

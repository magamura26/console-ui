"""``conmux layouts`` and ``conmux save-layout`` (X7.2): no UI, no server
start. Imports nothing from console_ui.
"""
import os
import sys

from conmux import layout
from conmux import layouts

__all__ = ["list_layouts", "save_layout"]


def _describe(specs):
    lines = []
    for i, ws in enumerate(specs):
        n = len(ws.panes)
        cmds = [" ".join(p["command"]) for p in ws.panes if p["command"]]
        lines.append("  window %d%s: %d pane%s, %s%s" % (
            i, " (%s)" % ws.name if ws.name else "", n, "" if n == 1 else "s",
            "split " + "/".join(_dirs(ws.tree)) if n > 1 else "single pane",
            "; runs: " + ", ".join(cmds) if cmds else ""))
    return lines


def _dirs(tree):
    if isinstance(tree, layout.Leaf):
        return []
    out = [tree.dir]
    for c in tree.children:
        out.extend(d for d in _dirs(c) if d not in out)
    return out


def list_layouts(show=None):
    """Print the layout files of ``~/.config/conmux/layouts``, each marked
    ok or with its error; with ``show`` the windows of that one. Exit
    status 1 when a file is invalid (or ``show`` names none)."""
    out = sys.stdout
    if show:
        try:
            _data, specs = layouts.load_file(show)
        except layouts.LayoutError as e:
            sys.stderr.write("conmux: %s\n" % e)
            return 1
        out.write("%s\n" % show)
        out.write("\n".join(_describe(specs)) + "\n")
        return 0
    files = layouts.list_files()
    if not files:
        out.write("no layout files in %s\n" % layouts.layouts_dir())
        return 0
    bad = 0
    for name, err in files:
        if err is None:
            out.write("%s\n" % name)
        else:
            bad = 1
            out.write("%s: INVALID: %s\n" % (name, err))
    return bad


def save_layout(server, name, target, whole, force):
    """Save the active window of session ``target`` (default: the most
    recent one), or with ``whole`` all its windows, as layout file ``name``."""
    from conmux import control
    exists = os.path.exists(os.path.join(layouts.layouts_dir(), name + ".json"))
    if exists and not force:
        sys.stderr.write("conmux: layout %s exists (use --force to replace it)\n" % name)
        return 1

    def go(c):
        args = {"all": True} if whole else {}
        if target:
            args["session"] = target
        data = c.command("dump-layout", args)["layout"]
        try:
            path = layouts.save_file(name, data)
        except layouts.LayoutError as e:
            sys.stderr.write("conmux: %s\n" % e)
            return 1
        sys.stdout.write("saved %s\n" % path)
        return 0
    return control._run(server, go)

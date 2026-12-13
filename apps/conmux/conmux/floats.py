"""Floating panes and popups (X7.1): the server's half.

A window may hold floating panes above its tiled layout. They are ordinary
panes (``Window.panes``, the same emulator, frames, size policy, input,
synchronized input, recording) that are not leaves of the layout tree; the
window keeps, bottom to top, their ids (``Window.floats``) and the
rectangle of each (``Window.frect``: ``[x, y, cols, rows]``, the *outer*
rectangle in the window's cells; the program inside gets the interior, two
cells less each way, because the client draws a frame with a title bar
around it). The server owns that geometry, so a detach and a reattach, and
a second client, show the same. The rectangle is kept as the user left it
and clamped to the session's pane area every time it is used (a smaller
terminal moves and shrinks what it must, a larger one gives the size
back), like ``demo/lab/desktop.py``'s ``Desk``.

Commands (all refused for read-only clients; ``conmux.core`` lists the
reads that are allowed):

    float       {cwd, env, command?, inherit?, w?, h?, x?, y?}   a new floating pane
    popup       {cwd, env, command?, inherit?, w?, h?, x?, y?, keep?}
                                                                  one that ends with its command
    float-pane  {pane?}              a tiled pane becomes a floating one
    sink-pane   {pane?}              a floating pane becomes a tiled one (splits the last
                                     active tiled pane)
    float-toggle {window?, on?}      hide or show the whole floating layer
    float-move  {pane?, x?, y?, dx?, dy?}
    float-resize {pane?, w?, h?, dw?, dh?, x?, y?}   (w, h: outer size; resize-pane works too)

``w`` and ``h`` of ``float`` / ``popup`` are the size of the program's
screen (an integer) or a share of the window as an outer size (``"60%"``);
``inherit`` starts the pane in the directory of the window's active pane
(OSC 7, else ``/proc/<pid>/cwd``), else in ``cwd``.

A window always keeps one tiled pane: ``float-pane`` of the last tiled
pane is refused, and when the last tiled pane ends while floating panes
remain, the lowest floating one becomes the tiled pane.

Floating panes are *not* saved in layout files and not in the saved
sessions of X7.3 (``dump-layout`` says so): a popup is a quick task, and a
layout file stays readable by older versions. ``upgrade`` and a crash
restart carry them (``model_dump`` / ``model_load``).

Standard library and ``conmux.layout`` only.
"""
import os
import re

from conmux import layout
from conmux import layouts
from conmux.commands import CmdError, _argv, _bool, _int

__all__ = ["FloatCommands", "MIN_W", "MIN_H", "MAX_FLOATS", "clamp", "effective", "layout_floats",
           "interior", "forget", "promote", "remain_on_exit", "model_dump", "model_load"]

#: smallest outer rectangle (frame included); a smaller window gets what it has
MIN_W = 10
MIN_H = 4
#: floating panes per window
MAX_FLOATS = 16
#: default outer size as a share of the window: a float, a popup
FLOAT_SHARE = (60, 60)
POPUP_SHARE = (80, 70)
#: cascade step of new floating panes
STEP = (2, 1)
_PCT = re.compile(r"\A([0-9]{1,3})%\Z")


def clamp(rect, area):
    """``rect`` ``(x, y, w, h)`` made to fit ``area`` ``(cols, rows)``: at
    least ``MIN_W`` x ``MIN_H`` (when the area allows), at most the area,
    wholly inside it."""
    cols, rows = area
    x, y, w, h = rect
    w = max(1, min(max(w, MIN_W), cols))
    h = max(1, min(max(h, MIN_H), rows))
    x = max(0, min(x, cols - w))
    y = max(0, min(y, rows - h))
    return [x, y, w, h]


def effective(w):
    """``{pane id: [x, y, cols, rows]}`` of the floating panes of window
    ``w`` as drawn: the stored rectangles clamped to the pane area."""
    area = tuple(w.session.size)
    return dict((pid, clamp(w.frect[pid], area)) for pid in w.floats)


def interior(rect):
    """The program's ``(cols, rows)`` inside the outer ``rect``."""
    return max(1, rect[2] - 2), max(1, rect[3] - 2)


def layout_floats(w):
    """The ``floating`` list of LAYOUT: ``{"pane", "rect", "z"}`` bottom to top."""
    eff = effective(w)
    return [{"pane": pid, "rect": eff[pid], "z": z} for z, pid in enumerate(w.floats)]


def forget(w, pid):
    """Drop floating pane ``pid`` from the window's bookkeeping."""
    if pid in w.floats:
        w.floats.remove(pid)
    w.frect.pop(pid, None)
    if not w.floats:
        w.fhidden = False


def promote(w):
    """The window's tiled layout is gone and floating panes remain: the
    lowest one becomes the single tiled pane. Returns its id."""
    pid = w.floats[0]
    forget(w, pid)
    p = w.panes[pid]
    p.popup = None                              # it stays now
    w.tree = layout.Leaf(pid)
    return pid


def remain_on_exit(pane, status, default):
    """Whether a pane whose process ended stays (dead, its last output
    readable): a popup stays only with ``keep`` and a non-zero status, any
    other pane as the session option says."""
    if pane.popup is not None:
        return bool(pane.popup.get("keep")) and status != 0
    return default


def _dim(v, total, what):
    """Outer size from a command argument: an integer is the program's
    screen size (plus the frame), ``"NN%"`` a share of ``total``."""
    if isinstance(v, bool):
        raise CmdError("bad-args", "%s must be a number of cells or a percentage" % what)
    if isinstance(v, int):
        if not 1 <= v <= 4096:
            raise CmdError("bad-args", "%s must be from 1 to 4096 cells" % what)
        return v + 2
    if isinstance(v, str):
        m = _PCT.match(v)
        if m and 1 <= int(m.group(1)) <= 100:
            return max(1, total * int(m.group(1)) // 100)
    raise CmdError("bad-args", "%s must be a number of cells or a percentage like \"60%%\"" % what)


def model_dump(w):
    """The floating state of window ``w`` as plain data (``marshal``)."""
    return {"floats": list(w.floats), "frect": dict((i, list(r)) for i, r in w.frect.items()),
            "fhidden": bool(w.fhidden)}


def model_load(w, d):
    """Restore what ``model_dump`` wrote; ids that are gone or in the tree
    are left out."""
    tiled = set(layout.leaves(w.tree)) if w.tree is not None else set()
    w.floats = [i for i in d.get("floats", ()) if i in w.panes and i not in tiled]
    w.frect = {}
    for i in w.floats:
        r = d.get("frect", {}).get(i)
        w.frect[i] = list(r) if isinstance(r, (list, tuple)) and len(r) == 4 else [0, 0, MIN_W, MIN_H]
    w.fhidden = bool(d.get("fhidden")) and bool(w.floats)


class FloatCommands(object):
    """The commands of this module (mixed into the server)."""

    # ---- helpers -----------------------------------------------------------------
    def _float_target(self, c, args):
        """``(window, pane)`` of a floating pane named by ``pane`` (default:
        the window's active pane)."""
        p = self._pane(c, args)
        w = p.window
        if p.id not in w.frect:
            raise CmdError("failed", "pane %d is not floating" % p.id)
        return w, p

    def _start_dir(self, w, args):
        cwd = args.get("cwd")
        if args.get("inherit"):
            p = w.panes.get(w.active)
            if p is not None and getattr(p, "kind", "pty") == "pty":
                d = layouts.pane_cwd(p)
                if d and os.path.isdir(d):
                    return d
        return cwd

    def _new_rect(self, w, args, share):
        area = tuple(w.session.size)
        if args.get("x") is not None and (type(args["x"]) is not int or args["x"] < 0):
            raise CmdError("bad-args", "x must be a number of cells from 0")
        if args.get("y") is not None and (type(args["y"]) is not int or args["y"] < 0):
            raise CmdError("bad-args", "y must be a number of cells from 0")
        cols = _dim(args["w"], area[0], "w") if args.get("w") is not None else area[0] * share[0] // 100
        rows = _dim(args["h"], area[1], "h") if args.get("h") is not None else area[1] * share[1] // 100
        cols = max(MIN_W, min(cols, area[0]))
        rows = max(MIN_H, min(rows, area[1]))
        n = len(w.floats)
        x = args.get("x")
        y = args.get("y")
        if x is None:
            x = (area[0] - cols) // 2 + (n * STEP[0]) % max(1, min(12, area[0] - cols + 1))
        if y is None:
            y = (area[1] - rows) // 2 + (n * STEP[1]) % max(1, min(6, area[1] - rows + 1))
        return clamp((x, y, cols, rows), area)

    def add_float(self, w, argv, env, cwd, rect, popup=None):
        """Start a pane in a new floating rectangle of window ``w`` and make
        it the active one."""
        if len(w.floats) >= MAX_FLOATS:
            raise CmdError("failed", "a window holds at most %d floating panes" % MAX_FLOATS)
        cols, rows = interior(rect)
        pane = self._spawn(argv, cols, rows, env, cwd)
        if argv:
            pane.restart = list(argv)
        pane.popup = popup
        w.panes[pane.id] = pane
        pane.window = w
        w.floats.append(pane.id)
        w.frect[pane.id] = list(rect)
        self.rec.pane_added(pane)
        w.select(pane.id)
        w.session.select(w)
        self.size_panes(w)
        self.send_layout(w.session)
        return pane

    def _set_rect(self, w, pid, x=None, y=None, cols=None, rows=None):
        """Move and/or resize floating pane ``pid`` (outer rectangle; the
        result is clamped) and tell the clients."""
        cur = effective(w)[pid]
        nx = cur[0] if x is None else x
        ny = cur[1] if y is None else y
        nw = cur[2] if cols is None else cols
        nh = cur[3] if rows is None else rows
        new = clamp((nx, ny, nw, nh), tuple(w.session.size))
        if new != w.frect[pid]:
            w.frect[pid] = new
            self.size_panes(w)
            self.send_layout(w.session)
        return new

    # ---- creating ------------------------------------------------------------------
    def cmd_float(self, c, args):
        """``float {cwd, env, pane?, command?, inherit?, w?, h?, x?, y?}`` ->
        ``{pane, window, rect}``: a new floating pane in the window of
        ``pane`` (default: the client's active window)."""
        w = self._pane(c, args).window if "pane" in args else self._window(c, args)
        argv, env, _cwd = self._spawn_args(args)
        rect = self._new_rect(w, args, FLOAT_SHARE)
        pane = self.add_float(w, argv, env, self._start_dir(w, args), rect)
        self.touch(w.session)
        self._focus(c, w.session)
        return {"pane": pane.id, "window": w.id, "rect": effective(w)[pane.id]}

    def cmd_popup(self, c, args):
        """``popup {cwd, env, pane?, command?, inherit?, w?, h?, x?, y?, keep?}``
        -> ``{pane, window, rect}``: a floating pane that is closed when its
        command ends; with ``keep`` it stays after a non-zero exit (dead,
        its output readable) until it is closed."""
        w = self._pane(c, args).window if "pane" in args else self._window(c, args)
        argv, env, _cwd = self._spawn_args(args)
        keep = bool(_bool(args, "keep", False))
        rect = self._new_rect(w, args, POPUP_SHARE)
        pane = self.add_float(w, argv, env, self._start_dir(w, args), rect, {"keep": keep})
        self.touch(w.session)
        self._focus(c, w.session)
        return {"pane": pane.id, "window": w.id, "rect": effective(w)[pane.id]}

    # ---- tiled <-> floating ----------------------------------------------------------
    def cmd_float_pane(self, c, args):
        """``float-pane {pane?}`` -> ``{pane, rect}``: the pane leaves the
        tiled layout (its neighbours take its space) and floats."""
        p = self._pane(c, args)
        w = p.window
        if p.id in w.frect:
            raise CmdError("failed", "pane %d is floating already" % p.id)
        if len(w.floats) >= MAX_FLOATS:
            raise CmdError("failed", "a window holds at most %d floating panes" % MAX_FLOATS)
        leaves = layout.leaves(w.tree)
        if len(leaves) < 2:
            raise CmdError("failed", "a window keeps one tiled pane: split it first")
        if w.zoomed:
            w.zoomed = 0
        area = tuple(w.session.size)
        w.tree = layout.remove(w.tree, p.id)
        cols = max(MIN_W, area[0] * FLOAT_SHARE[0] // 100)
        rows = max(MIN_H, area[1] * FLOAT_SHARE[1] // 100)
        n = len(w.floats)
        rect = clamp(((area[0] - cols) // 2 + n * STEP[0], (area[1] - rows) // 2 + n * STEP[1],
                      cols, rows), area)
        w.floats.append(p.id)
        w.frect[p.id] = rect
        w.select(p.id)
        self.size_panes(w)
        self.send_layout(w.session)
        return {"pane": p.id, "rect": effective(w)[p.id]}

    def cmd_sink_pane(self, c, args):
        """``sink-pane {pane?}`` -> ``{pane}``: a floating pane becomes a
        tiled one, in a split of the tiled pane that was active last."""
        w, p = self._float_target(c, args)
        leaves = layout.leaves(w.tree)
        target = w.tiled_active if w.tiled_active in leaves else leaves[0]
        area = tuple(w.session.size)
        tr = layout.place(w.tree, (0, 0) + area)[target]
        d = "h" if tr[2] >= 2 * tr[3] else "v"
        if not layout.can_split(w.tree, (0, 0) + area, target, d):
            d = "v" if d == "h" else "h"
            if not layout.can_split(w.tree, (0, 0) + area, target, d):
                raise CmdError("failed", "no room to tile pane %d" % p.id)
        if w.zoomed:
            w.zoomed = 0
        w.tree = layout.split(w.tree, target, p.id, d, 0.5)
        forget(w, p.id)
        p.popup = None                          # a pane that is tiled now stays
        w.select(p.id)
        self.size_panes(w)
        self.send_layout(w.session)
        return {"pane": p.id}

    def cmd_float_toggle(self, c, args):
        """``float-toggle {window?, on?}`` -> ``{hidden, floats}``: hide or
        show the whole floating layer (toggle without ``on``). The panes
        keep running while hidden."""
        w = self._window(c, args)
        if not w.floats:
            raise CmdError("failed", "the window has no floating panes")
        on = _bool(args, "on")
        hide = (not w.fhidden) if on is None else not on
        if hide != w.fhidden:
            w.fhidden = hide
            if hide and w.active in w.frect:
                leaves = layout.leaves(w.tree)
                w.last, w.active = 0, (w.tiled_active if w.tiled_active in leaves else leaves[0])
            self.send_layout(w.session)
        return {"hidden": w.fhidden, "floats": len(w.floats)}

    # ---- moving and sizing ------------------------------------------------------------
    def cmd_float_move(self, c, args):
        """``float-move {pane?, x?, y?, dx?, dy?}`` -> ``{pane, rect}``: to
        ``x``, ``y`` (cells from the window's top left) or by ``dx``, ``dy``;
        the result is kept inside the window."""
        w, p = self._float_target(c, args)
        cur = effective(w)[p.id]
        x = _int(args, "x", lo=0)
        y = _int(args, "y", lo=0)
        if x is None and "dx" in args:
            x = cur[0] + (_int(args, "dx", 0, -4096, 4096) or 0)
        if y is None and "dy" in args:
            y = cur[1] + (_int(args, "dy", 0, -4096, 4096) or 0)
        new = self._set_rect(w, p.id, x=x, y=y)
        return {"pane": p.id, "rect": new}

    def cmd_float_resize(self, c, args):
        """``float-resize {pane?, w?, h?, dw?, dh?, x?, y?}`` -> ``{pane,
        rect}``: the outer size absolute or relative, optionally with the
        new origin (a drag of a top corner)."""
        w, p = self._float_target(c, args)
        return self.float_resize(w, p, args)

    def float_resize(self, w, p, args):
        cur = effective(w)[p.id]
        cols = _int(args, "w", lo=1, hi=4096)
        rows = _int(args, "h", lo=1, hi=4096)
        if cols is None and "cols" in args:                 # resize-pane's names: the interior
            cols = _int(args, "cols", lo=1, hi=4096) + 2
        if rows is None and "rows" in args:
            rows = _int(args, "rows", lo=1, hi=4096) + 2
        if cols is None:
            cols = cur[2] + (_int(args, "dw", 0, -4096, 4096) or 0)
        if rows is None:
            rows = cur[3] + (_int(args, "dh", 0, -4096, 4096) or 0)
        new = self._set_rect(w, p.id, x=_int(args, "x", lo=0), y=_int(args, "y", lo=0),
                             cols=cols, rows=rows)
        return {"pane": p.id, "size": list(interior(new)), "rect": new}

    def float_resize_pane(self, w, p, args):
        """``resize-pane`` on a floating pane: ``dx``, ``dy`` (grow by cells),
        ``cols``, ``rows`` (the program's screen) or ``move`` (a direction
        and ``amount``: right and down grow it, left and up shrink it, from
        the edges that hold the origin)."""
        a = {}
        move = args.get("move")
        if move is not None:
            if move not in ("left", "right", "up", "down"):
                raise CmdError("bad-args", "move must be one of left, right, up, down")
            n = _int(args, "amount", 1, 0, 4096)
            if move in ("left", "right"):
                a["dw"] = n if move == "right" else -n
            else:
                a["dh"] = n if move == "down" else -n
        else:
            a["dw"] = _int(args, "dx", 0, -4096, 4096)
            a["dh"] = _int(args, "dy", 0, -4096, 4096)
            for k in ("cols", "rows"):
                if k in args:
                    a[k] = args[k]
        return self.float_resize(w, p, a)

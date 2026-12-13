"""Handing a running session to a new server process (X9).

Two ways a server takes over the panes of another one; in both the PTY
host keeps the panes' processes, PTY masters and flight-recorder rings and
passes them to the new server (``RemotePtyHost.adopt``):

- ``conmux upgrade`` (X9.2): the old server writes everything it knows into
  a memfd (``save_upgrade``): the session model, ``Vt.snapshot()`` of every
  pane (screens and history in memory), the spill file index, the input
  still queued, and per client its socket fd, its state and the bytes not
  yet parsed or sent. It makes the listening socket, the client sockets,
  the host socket, the lock and the memfd inheritable and ``execv``s
  ``python3 -m conmux.server --adopt ... --state-fd N``. The clients stay
  connected and get one full frame per visible pane.
- a crash (X9.3): the host sees EOF on its socketpair, starts a new server
  (``--adopt`` without a state fd) and hands it the panes and the last
  session model the old server pushed to it (``model_state``, sent after
  every layout change). Screens come back from the rings
  (``vt_from_ring``: the last keyframe and the diffs after it); the
  clients reconnect on their own.

File-manager panes (F6.1) go through both: the model names their kind,
directories and the file their editor shows; the upgrade state adds the
whole fm models, the editor sessions and the job host's link
(``conmux.fm_persist``, ``edit_server.EditService.export``,
``jobs.JobService.export``); after a crash the rest of an fm model comes
from its snapshot.

Standard library, ``console_ui.vt``, ``cellcodec`` and conmux modules.
"""
import json
import marshal
import os
import struct
import zlib
from array import array

from console_ui import cellcodec
from console_ui import vt as _vt
from console_ui import vt_history as _hist

from conmux import cmrec
from conmux import floats
from conmux import layout
from conmux import ring as _ring

__all__ = ["model_state", "tree_dump", "tree_load", "screen_from_ring", "vt_from_ring",
           "save_upgrade", "load_upgrade", "MODEL_VERSION", "UPGRADE_VERSION"]

MODEL_VERSION = 1
UPGRADE_VERSION = 1


# ---- the session model ----------------------------------------------------------------
def tree_dump(node):
    """A layout tree as plain data: a pane id, or ``(dir, ratios, kids)``."""
    if node is None:
        return None
    if isinstance(node, layout.Leaf):
        return node.pane
    return (node.dir, list(node.ratios), [tree_dump(c) for c in node.children])


def tree_load(d):
    if d is None:
        return None
    if isinstance(d, int):
        return layout.Leaf(d)
    dir_, ratios, kids = d
    return layout.Split(dir_, [tree_load(k) for k in kids], list(ratios))


def model_state(srv):
    """Sessions, windows, layout trees and panes (no screens) of server
    ``srv`` as plain data (``marshal``-able)."""
    sessions = []
    for s in srv.sessions:
        wins = []
        for w in s.windows:
            panes = []
            for p in w.panes.values():
                pd = {"id": p.id, "argv": list(p.argv), "cols": p.cols, "rows": p.rows,
                      "want": list(p.want), "created": p.created, "dead": p.dead,
                      "status": p.status, "title": p.title, "bells": p.bells,
                      "restart": p.restart, "popup": p.popup}
                if getattr(p, "kind", "pty") == "fm":
                    # F6.1: the pane kind, its directories and the file its
                    # editor shows (sent at once, unlike the snapshot, which
                    # waits a second; the rest of the model: the upgrade
                    # state or the snapshot)
                    pd["kind"] = "fm"
                    pd["dirs"] = [p.fm["sides"][0]["path"], p.fm["sides"][1]["path"]]
                    ed = p.fm.get("editor")
                    pd["editor"] = ed["path"] if ed else None
                panes.append(pd)
            wd = {"id": w.id, "index": w.index, "name": w.name,
                  "tree": tree_dump(w.tree), "active": w.active, "last": w.last,
                  "zoomed": w.zoomed, "panes": panes,
                  "preset": w.preset, "sync": sorted(w.sync)}
            wd.update(floats.model_dump(w))             # X7.1
            wins.append(wd)
        sessions.append({"id": s.id, "name": s.name, "created": s.created,
                         "size": list(s.size), "used": s.used, "options": dict(s.options),
                         "active": s.active.id if s.active is not None else 0,
                         "last_window": s.last_window.id if s.last_window is not None else 0,
                         "windows": wins})
    out = {"v": MODEL_VERSION, "ids": dict(srv._ids), "used": srv._used,
           "next_pane": srv.ps.peek_id(), "sessions": sessions}
    fmp = getattr(srv, "fmp", None)
    if fmp is not None:
        out["lineage"] = fmp.lineage            # F6.1: editor journals of this lineage
    return out


def prune_tree(tree, keep):
    """``tree`` without the leaves not in ``keep`` (None when none is left)."""
    for pid in layout.leaves(tree) if tree is not None else []:
        if pid not in keep:
            tree = layout.remove(tree, pid)
            if tree is None:
                return None
    return tree


# ---- screens from the flight recorder ---------------------------------------------------
def screen_from_ring(fd):
    """``(keyframe meta, Mirror, title, records)``: the screen of the ring's
    last record (its last KEYFRAME and the DIFFs after it), or ``(None,
    None, None, 0)`` for an empty ring. Raises ``cmrec.FormatError``,
    ``cellcodec.CodecError`` or ``OSError`` for a damaged one."""
    _meta, recs = _ring.restore_records(fd)
    meta = mirror = title = None
    n = 0
    for rtype, _t, body in recs:
        if rtype == cmrec.KEYFRAME:
            meta, frame = cmrec.parse_keyframe(body)
            mirror = cellcodec.Mirror()
            mirror.apply(frame)
            title = meta.get("title")
            n = 1
        elif rtype == cmrec.DIFF and mirror is not None:
            t, frame = cmrec.parse_diff(body)
            mirror.apply(frame)
            if t is not None:
                title = t
            n += 1
    return meta, mirror, title, n


def _snapshot_from_mirror(m, meta, title, history):
    """A ``Vt.snapshot()`` blob (format ``CVS1``) of the screen in mirror
    ``m``: no history, the keyframe's modes, title, directory and region.
    Built over the snapshot of a blank pane of that size, so every field
    the format needs has its default."""
    h = history or {}
    blank = _vt.Vt(m.cols, m.height, **h).snapshot()
    body = zlib.decompress(blank[4:])
    n = struct.unpack_from("<I", body)[0]
    head = json.loads(body[4:4 + n].decode("utf-8", "surrogatepass"))
    cols, rows = m.cols, m.height
    styles = list(m.styles)
    flat = array(_vt.TC)
    for st in styles:
        flat.extend(array(_vt.TC, st))
    grid = [_vt.compact_row(r) for r in m.rows]
    gens = [r[2] for r in m.rows]
    alt = bool((meta.get("modes") or {}).get("alt_screen"))
    empty = [("", b"")] * rows
    if alt:
        grids = [(empty, [0] * rows), (grid, gens)]
    else:
        grids = [(grid, gens), None]
    blobs = [_hist._le(flat)]
    head_gens = []
    for g in grids:
        if g is None:
            head_gens.append(None)
            continue
        text, runs = _vt._rows_blob(g[0])
        blobs += [text, runs]
        head_gens.append(g[1])
    text, runs = _vt._rows_blob([])
    blobs += [text, runs]
    cx, cy = m.cursor[0], m.cursor[1]
    region = meta.get("region") or [0, rows - 1]
    modes = dict(head["modes"])
    modes.update(meta.get("modes") or {})
    modes["cursor_visible"] = bool(m.cursor[2])
    modes["cursor_shape"] = int(m.cursor[3])
    head.update({
        "cols": cols, "rows": rows, "gen": m.gen, "top": m.top, "epoch": m.epoch,
        "cursor": [min(cx, cols - 1), cy, False], "region": list(region), "modes": modes,
        "title": title or "", "cwd": meta.get("cwd") or "", "links": list(m.links),
        "hfirst": m.top, "warm": 0, "cold": [], "nraw": 0, "gens": head_gens,
        "wrap": [], "awrap": [] if alt else None, "saved": [None, None], "sid": 0,
        "last": None, "marks": [], "blobs": [len(b) for b in blobs]})
    hj = json.dumps(head, separators=(",", ":")).encode("utf-8", "surrogatepass")
    return b"CVS1" + zlib.compress(b"".join([struct.pack("<I", len(hj)), hj] + blobs), 1)


def vt_from_ring(fd, history=None):
    """``(snapshot blob or None, info)``: pane state rebuilt from the ring
    memfd ``fd``. ``info``: ``{"records", "cols", "rows", "error"?}``."""
    try:
        meta, m, title, n = screen_from_ring(fd)
        if m is None or not m.valid:
            return None, {"records": 0}
        return (_snapshot_from_mirror(m, meta, title, history),
                {"records": n, "cols": m.cols, "rows": m.height})
    except (cmrec.FormatError, cellcodec.CodecError, OSError, ValueError, KeyError,
            IndexError, TypeError, zlib.error, struct.error) as e:
        return None, {"records": 0, "error": "%s: %s" % (type(e).__name__, e)}


# ---- the upgrade state -------------------------------------------------------------------
def save_upgrade(state):
    """Write ``state`` (a dict of plain data) to a new memfd; returns the fd
    (close-on-exec: the caller makes it inheritable for the one exec)."""
    data = marshal.dumps(state, 4)
    fd = os.memfd_create("conmux-upgrade", os.MFD_CLOEXEC)
    try:
        mv = memoryview(data)
        while mv:
            mv = mv[os.write(fd, mv):]
        os.lseek(fd, 0, os.SEEK_SET)
    except BaseException:
        os.close(fd)
        raise
    return fd


def load_upgrade(fd):
    """Read and close the state memfd; returns the dict."""
    try:
        size = os.fstat(fd).st_size
        parts = []
        while size > 0:
            b = os.read(fd, min(size, 1 << 20))
            if not b:
                break
            parts.append(b)
            size -= len(b)
    finally:
        os.close(fd)
    state = marshal.loads(b"".join(parts))
    if not isinstance(state, dict) or state.get("v") != UPGRADE_VERSION:
        raise ValueError("not an upgrade state of this version")
    return state


def writer_pending(writer):
    """The bytes a ``proto.Writer`` still holds (a server upgrade hands them
    to the new process)."""
    return b"".join(bytes(m) for m in writer._q)

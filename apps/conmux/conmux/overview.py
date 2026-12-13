"""The overview (X7.11): every window of a session as a live thumbnail.

A client opens it with ``overview-open {w, h}`` (the size of one thumbnail
in terminal cells: ``w`` x ``h`` glyphs, each glyph a braille character of
2 x 4 dots) and closes it with ``overview-close``; both are allowed for
read-only clients (they only read what every client of the session could
see anyway). While at least one client has it open the server draws the
windows of that client's session at 2 Hz and sends them in one small EXT
message named ``overview`` (the client offered ``CAP_OVERVIEW``); while
none has, there is no timer and the server does nothing for it. A message
is sent only when it differs from the last one that client got, and never
while that client still has output queued (no backlog: the next tick
carries the then current screens).

One window is drawn into ``w`` x ``h`` glyphs (``2w`` x ``4h`` dots):
every pane of it at its place in the session's pane area, each cell of
its screen that holds a glyph other than a blank adding to the dot it
falls on (a dot lights when about a third of the cells behind it do), a
one-dot outline round each pane (when the window has more than one), the
floating panes (X7.1) last, over what they cover, with their outline. A
file-manager pane has no meaningful dots: its place stays empty and the
message carries a label (``files``) for the client to write there. Pane
text never reaches the client as text (only dots), window names go
through ``safe.visible``.

Message body (EXT ``overview``)::

    version:u8 (1)  json_len:u32 LE  json  masks

    json   {"session": id, "active": window id, "w": W, "h": H,
            "windows": [{"id", "index", "name", "active_pane",
                         "panes": [{"id", "r": [gx0, gy0, gx1, gy1], "fm": bool, "float": bool}],
                         "labels": [[gx, gy, "files"]]}],
            "truncated": windows left out}
    masks  per window, in order, W * H bytes row by row: the braille glyph
           U+2800 + byte (bit 0 dot 1 ... bit 7 dot 8, as Unicode numbers them)

``r`` is the pane's rectangle in glyph cells (``gx1``, ``gy1`` excluded).
At most ``MAX_WINDOWS`` windows and ``MAX_GLYPHS`` glyphs in all go into a
message (about 32 KiB of masks; windows past that are counted in
``truncated``); ``w`` is 8 to 80 and ``h`` 3 to 24. A 4-window session at
40 x 12 glyphs is under 3 KiB.

Standard library only (the client decodes with ``decode``); the server
imports no UI module.
"""
import json
import struct

from conmux import floats
from conmux import layout
from conmux import proto
from conmux.commands import CmdError, _int
from conmux.safe import visible

__all__ = ["OverviewCommands", "INTERVAL", "MAX_WINDOWS", "MAX_GLYPHS", "W_MIN", "W_MAX",
           "H_MIN", "H_MAX", "VERSION", "render_window", "encode", "decode", "braille",
           "client_state", "client_restore"]

VERSION = 1
#: seconds between two drawings while an overview is open
INTERVAL = 0.5
MAX_WINDOWS = 64
#: glyphs of all thumbnails of one message
MAX_GLYPHS = 32768
W_MIN, W_MAX = 8, 80
H_MIN, H_MAX = 3, 24
#: what a file-manager pane shows instead of dots
FM_LABEL = "files"
_HEAD = struct.Struct("<BI")
#: the weight of dot (column 0 or 1, row 0 to 3) in a braille glyph
_W0 = (1, 2, 4, 64)
_W1 = (8, 16, 32, 128)


def braille(mask):
    """The glyph for dot mask ``mask`` (0 to 255)."""
    return chr(0x2800 + mask)


# ---- drawing ------------------------------------------------------------------------
def _ink(pane):
    """``[(y, [x, ...])]``: the cells of the visible rows that hold a glyph
    other than a blank, per row without blank rows; cached on the pane
    until its screen changes (so an idle pane costs nothing)."""
    vt = pane.vt
    key = (vt.epoch, vt.gen, vt.cols, vt.rows)
    c = getattr(pane, "_ov_ink", None)
    if c is not None and c[0] == key:
        return c[1]
    out = []
    cols = vt.cols
    for y, r in vt.rows_since(-1):
        g = r[0][:cols]
        if not "".join(g).strip():
            continue
        out.append((y, [x for x, ch in enumerate(g) if ch != " " and ch != ""]))
    pane._ov_ink = (key, out)
    return out


def _dot_rect(rect, area, DW, DH):
    x, y, w, h = rect
    cols, rows = area
    x0 = x * DW // cols
    y0 = y * DH // rows
    x1 = max(x0 + 1, min(DW, (x + w) * DW // cols))
    y1 = max(y0 + 1, min(DH, (y + h) * DH // rows))
    return x0, y0, x1, y1


def _fill(dots, DW, x0, y0, x1, y1, v):
    row = bytes((v,)) * (x1 - x0)
    for y in range(y0, y1):
        dots[y * DW + x0:y * DW + x1] = row


def _outline(dots, DW, x0, y0, x1, y1):
    row = b"\x01" * (x1 - x0)
    dots[y0 * DW + x0:y0 * DW + x1] = row
    dots[(y1 - 1) * DW + x0:(y1 - 1) * DW + x1] = row
    for y in range(y0, y1):
        dots[y * DW + x0] = 1
        dots[y * DW + x1 - 1] = 1


def _content(dots, DW, pane, rect):
    """Light the dots of ``rect`` (dot units) that ``pane``'s screen covers."""
    x0, y0, x1, y1 = rect
    pw, ph = x1 - x0, y1 - y0
    vt = pane.vt
    cols, rows = max(1, vt.cols), max(1, vt.rows)
    count = {}
    for y, xs in _ink(pane):
        dy = y0 + min(ph - 1, y * ph // rows)
        base = dy * DW + x0
        for x in xs:
            d = base + min(pw - 1, x * pw // cols)
            count[d] = count.get(d, 0) + 1
    per = (cols * rows) / float(pw * ph)         # cells behind one dot
    need = max(1, int(0.3 * per + 0.99))
    for d, n in count.items():
        if n >= need:
            dots[d] = 1


def render_window(w, area, W, H):
    """``(masks, panes, labels)`` of window ``w`` drawn into ``W`` x ``H``
    glyphs; ``area`` is the session's pane area ``(cols, rows)``."""
    DW, DH = 2 * W, 4 * H
    dots = bytearray(DW * DH)
    cols, rows = area
    rect0 = (0, 0, cols, rows)
    if w.zoomed and w.zoomed in w.panes:
        placed = [(w.zoomed, rect0, False)]
    elif w.tree is not None:
        placed = [(pid, r, False) for pid, r in layout.place(w.tree, rect0).items()]
    else:
        placed = []
    if w.floats and not w.fhidden:
        placed += [(pid, r, True) for pid, r in floats.effective(w).items()]
    outline = len(placed) > 1
    panes = []
    labels = []
    for pid, r, fl in placed:
        p = w.panes.get(pid)
        if p is None:
            continue
        dr = _dot_rect(r, area, DW, DH)
        if fl:
            _fill(dots, DW, dr[0], dr[1], dr[2], dr[3], 0)      # a float covers what is under it
        fm = getattr(p, "kind", "pty") == "fm"
        if not fm:
            _content(dots, DW, p, dr)
        if outline or fl:
            _outline(dots, DW, *dr)
        g = [dr[0] // 2, dr[1] // 4, min(W, (dr[2] + 1) // 2), min(H, (dr[3] + 3) // 4)]
        panes.append({"id": pid, "r": g, "fm": fm, "float": fl})
        if fm:
            gw, gh = g[2] - g[0], g[3] - g[1]
            if gw >= 3 and gh >= 1:
                text = FM_LABEL[:max(1, gw - 2)] if gw < len(FM_LABEL) + 2 else FM_LABEL
                labels.append([g[0] + (gw - len(text)) // 2, g[1] + gh // 2, text])
    masks = bytearray(W * H)
    for gy in range(H):
        r0, r1, r2, r3 = (dots[(gy * 4 + k) * DW:(gy * 4 + k + 1) * DW] for k in range(4))
        for gx in range(W):
            a = 2 * gx
            b = a + 1
            masks[gy * W + gx] = (r0[a] + r1[a] * 2 + r2[a] * 4 + r3[a] * 64
                                  + r0[b] * 8 + r1[b] * 16 + r2[b] * 32 + r3[b] * 128)
    for lx, ly, text in labels:                  # the label's cells hold text, no dots
        for i in range(len(text)):
            masks[ly * W + lx + i] = 0
    return masks, panes, labels


def encode(session, W, H, parts, truncated=0):
    """The EXT body: ``parts`` is ``[(window, masks, panes, labels)]``."""
    wins = []
    for w, masks, panes, labels in parts:
        wins.append({"id": w.id, "index": w.index, "name": visible(w.name), "active_pane": w.active,
                     "panes": panes, "labels": labels})
    head = {"session": session.id, "active": session.active.id if session.active is not None else 0,
            "w": W, "h": H, "windows": wins, "truncated": truncated}
    js = json.dumps(head, separators=(",", ":")).encode("ascii")
    return b"".join([_HEAD.pack(VERSION, len(js)), js] + [bytes(m) for _w, m, _p, _l in parts])


def decode(body):
    """The dict of an EXT ``overview`` body with, per window, ``masks`` (a
    ``bytes`` of ``w * h``); ``ValueError`` when it is not one."""
    body = bytes(body)
    if len(body) < _HEAD.size:
        raise ValueError("truncated overview")
    ver, n = _HEAD.unpack_from(body)
    if ver != VERSION:
        raise ValueError("overview version %d" % ver)
    if _HEAD.size + n > len(body):
        raise ValueError("truncated overview header")
    try:
        head = json.loads(body[_HEAD.size:_HEAD.size + n].decode("ascii"))
        W, H = head["w"], head["h"]
        wins = head["windows"]
        if (type(W) is not int or type(H) is not int or not W_MIN <= W <= W_MAX
                or not H_MIN <= H <= H_MAX or not isinstance(wins, list)
                or len(wins) > MAX_WINDOWS or len(wins) * W * H > MAX_GLYPHS):
            raise ValueError("overview size")
        p = _HEAD.size + n
        if len(body) - p != len(wins) * W * H:
            raise ValueError("overview masks")
        for w in wins:
            w["masks"] = body[p:p + W * H]
            p += W * H
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as e:
        raise ValueError("bad overview: %s" % e)
    return head


# ---- the service -------------------------------------------------------------------------
def client_state(c):
    """What an ``upgrade`` carries of a client's open overview."""
    ov = getattr(c, "ov", None)
    return [ov["w"], ov["h"]] if ov else None


def client_restore(c, st):
    """Reopen the overview a client had before an ``upgrade`` (the caller
    arms the timer once the clients are in)."""
    if isinstance(st, (list, tuple)) and len(st) == 2 and all(type(v) is int for v in st):
        c.ov = {"w": st[0], "h": st[1], "last": None}


class OverviewCommands(object):
    """The commands and the timer of this module (mixed into the server)."""

    _ov_timer = None
    #: drawings made, and bytes sent (statistics, tests)
    ov_ticks = 0
    ov_bytes = 0
    ov_sent = 0
    #: windows drawn from scratch (not taken from the cache of an unchanged one)
    ov_drawn = 0

    def cmd_overview_open(self, c, args):
        """``overview-open {w, h}`` -> ``{interval, max_windows}``: from now
        on this client gets EXT ``overview`` (see the module text) every
        ``INTERVAL`` seconds while something changed, the first one at once."""
        if c.session is None or c.mode != "attach":
            raise CmdError("failed", "the overview needs an attached client")
        w = _int(args, "w", lo=W_MIN, hi=W_MAX)
        h = _int(args, "h", lo=H_MIN, hi=H_MAX)
        if w is None or h is None:
            raise CmdError("bad-args", "overview-open needs w (%d to %d) and h (%d to %d)"
                           % (W_MIN, W_MAX, H_MIN, H_MAX))
        c.ov = {"w": w, "h": h, "last": None}
        self.reply_then(c, lambda: self._ov_send(c))
        self.ov_arm()
        return {"interval": INTERVAL, "max_windows": MAX_WINDOWS}

    def ov_stats(self):
        """Counters of the overview (the ``stats`` command): clients that have
        it open, timer ticks, windows drawn from scratch, messages and bytes sent."""
        return {"open": len(self._ov_open()), "ticks": self.ov_ticks, "drawn": self.ov_drawn,
                "sent": self.ov_sent, "bytes": self.ov_bytes}

    def cmd_overview_close(self, c, args):
        """``overview-close {}``: no more overview messages for this client."""
        c.ov = None
        return {}

    def ov_arm(self):
        if (self._ov_timer is None and self.loop.running
                and any(getattr(c, "ov", None) for c in self.clients.values())):
            self._ov_timer = self.loop.call_later(INTERVAL, self._ov_tick)

    def _ov_open(self):
        return [c for c in self.clients.values()
                if getattr(c, "ov", None) and not c.closing and c.session is not None]

    def _ov_tick(self):
        self._ov_timer = None
        clients = self._ov_open()
        if not clients:
            return                              # nothing open: no timer, nothing to do
        self.ov_ticks += 1
        for c in clients:
            self._ov_send(c)
        self.ov_arm()

    def _ov_send(self, c):
        ov = getattr(c, "ov", None)
        s = c.session
        if not ov or s is None or c.closing or c.fd not in self.clients:
            return
        if c.writer.pending:
            return                              # no backlog: the next tick has the newer screens
        body = self._ov_body(s, ov["w"], ov["h"])
        if body == ov["last"]:
            return
        ov["last"] = body
        self.ov_sent += 1
        self.ov_bytes += len(body)
        self.send(c, proto.EXT, proto.encode_ext("overview", body))

    def _ov_body(self, s, W, H):
        """The message for session ``s`` at this thumbnail size: windows
        whose panes and geometry did not change since the last drawing are
        taken from the cache."""
        cache = getattr(s, "_ov_cache", None)
        if cache is None:
            cache = s._ov_cache = {}
        parts = []
        keep = {}
        left = max(0, MAX_GLYPHS // (W * H))
        for w in s.windows[:MAX_WINDOWS]:
            if len(parts) >= left:
                break
            area = tuple(s.size)
            key = (area, W, H, w.zoomed, w.fhidden, tuple(
                (pid, p.vt.epoch, p.vt.gen, p.vt.cols, p.vt.rows, getattr(p, "kind", "pty"))
                for pid, p in sorted(w.panes.items())),
                layout.leaves(w.tree) if w.tree is not None else (),
                tuple(sorted((i, tuple(r)) for i, r in w.frect.items())),
                tuple(w.floats))
            hit = cache.get(w.id)
            if hit is not None and hit[0] == key:
                masks, panes, labels = hit[1]
            else:
                self.ov_drawn += 1
                masks, panes, labels = render_window(w, area, W, H)
                hit = (key, (masks, panes, labels))
            keep[w.id] = hit
            parts.append((w, masks, panes, labels))
        s._ov_cache = keep
        return encode(s, W, H, parts, max(0, len(s.windows) - len(parts)))


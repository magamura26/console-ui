"""The server's LAYOUT as the client draws it: pane rectangles of the active
window, shared borders with joins, the boundaries a drag can move and the
neighbour of a pane in a direction.

Pure data (standard library only). LAYOUT fields read (protocol.md):
``session.id``, ``session.name``, ``size``, ``active_window``, ``windows[]``
(``id``, ``index``, ``name``, ``active_pane``, ``zoomed``, ``tree``) and
``panes[]`` (``id``, ``window``, ``flags``, ``title``); X7.1 adds the window's
``floating`` (``{"pane", "rect", "z"}``, outer rectangles) and ``floats_hidden``.
A tree node is
``{"pane", "rect"}`` or ``{"split": "h"|"v", "rect", "children"}``; rects are
``[x, y, cols, rows]`` inside ``size``; cells inside the root rect that no
pane covers are border cells.
"""

# connections of a border cell -> glyph: bits up 1, down 2, left 4, right 8
_GLYPH = {
    0: "─", 1: "│", 2: "│", 3: "│", 4: "─", 8: "─", 12: "─",
    10: "┌", 6: "┐", 9: "└", 5: "┘",
    11: "├", 7: "┤", 14: "┬", 13: "┴", 15: "┼",
}
UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
PF_SYNC = 0x008                 # proto.PF_SYNC: the pane is in a synchronized-input group
DIRECTIONS = (LEFT, RIGHT, UP, DOWN)


def badge_text(status, secs):
    """``✓ 3.2s``, ``✗ 2 41s`` (exit status, then the time the command ran);
    ``· 3.2s`` when the shell gave no status."""
    t = ""
    if isinstance(secs, (int, float)):
        if secs < 10:
            t = "%.1fs" % secs
        elif secs < 60:
            t = "%ds" % round(secs)
        elif secs < 3600:
            t = "%dm%02ds" % (secs // 60, secs % 60)
        else:
            t = "%dh%02dm" % (secs // 3600, secs % 3600 // 60)
    if status is None:
        return ("· " + t).strip()
    if status == 0:
        return ("✓ " + t).strip()
    return ("✗ %d %s" % (status, t)).strip()


def _leaves(node, out):
    if node is None:
        return out
    if "pane" in node:
        out.append((node["pane"], tuple(node["rect"])))
        return out
    for c in node.get("children", ()):
        _leaves(c, out)
    return out


def _boundaries(node, out, depth=0):
    """Every movable boundary between two siblings of a split."""
    if node is None or "pane" in node:
        return out
    split = node.get("split")
    ch = node.get("children", ())
    nx, ny, nw, nh = node["rect"]
    for i in range(len(ch) - 1):
        a, b = tuple(ch[i]["rect"]), tuple(ch[i + 1]["rect"])
        if split == "h":
            pos, start, length = a[0] + a[2], ny, nh
            touch = [p for p, r in _leaves(ch[i], []) if r[0] + r[2] == pos]
        else:
            pos, start, length = a[1] + a[3], nx, nw
            touch = [p for p, r in _leaves(ch[i], []) if r[1] + r[3] == pos]
        if touch:
            out.append({"split": split, "pos": pos, "start": start, "length": length,
                        "a": a, "b": b, "pane": touch[0], "depth": depth})
    for c in ch:
        _boundaries(c, out, depth + 1)
    return out


class Layout(object):
    """One LAYOUT message, ready to draw (see the module text)."""

    def __init__(self, obj):
        self.obj = obj
        s = obj.get("session") or {}
        self.session_id = s.get("id", 0)
        self.session_name = s.get("name", "")
        size = obj.get("size") or [0, 0]
        self.cols, self.rows = int(size[0]), int(size[1])
        self.windows = sorted(obj.get("windows") or [], key=lambda w: (w.get("index", 0), w["id"]))
        self.panes = {p["id"]: p for p in obj.get("panes") or []}
        aw = obj.get("active_window", 0)
        self.window = next((w for w in self.windows if w["id"] == aw),
                           self.windows[0] if self.windows else None)
        self.rects = {}             # pane id -> (x, y, w, h), active window only
        self.order = []             # pane ids in tree order
        self.boundaries = []
        self.zoomed = 0
        self.float_rects = {}       # floating pane id -> outer (x, y, w, h), shown ones
        self.floating = []          # their ids, bottom to top
        self.nfloats = 0            # floating panes of the window, hidden ones included
        self.floats_hidden = False
        root = None
        if self.window is not None:
            fl = sorted(self.window.get("floating") or [], key=lambda f: f.get("z", 0))
            self.nfloats = len(fl)
            self.floats_hidden = bool(self.window.get("floats_hidden"))
            if fl and not self.floats_hidden:
                self.floating = [f["pane"] for f in fl]
                self.float_rects = dict((f["pane"], tuple(f["rect"])) for f in fl)
            tree = self.window.get("tree")
            leaves = _leaves(tree, [])
            self.order = [p for p, _r in leaves]
            root = tuple(tree["rect"]) if tree else (0, 0, self.cols, self.rows)
            z = self.window.get("zoomed", 0) or 0
            if z and z in self.order:
                self.zoomed = z
                self.rects = {z: root}
            else:
                self.rects = dict(leaves)
                self.boundaries = _boundaries(tree, [])
        self.root = root or (0, 0, self.cols, self.rows)
        self._border = None         # (active, cells dict) cache

    # ---- queries ----------------------------------------------------------------
    @property
    def window_id(self):
        return self.window["id"] if self.window else 0

    @property
    def active_pane(self):
        if self.window is None:
            return 0
        p = self.window.get("active_pane", 0)
        if p in self.float_rects:
            return p
        if self.zoomed:
            return self.zoomed
        if p not in self.rects:
            p = self.order[0] if self.order else 0
        return p

    def flags(self, pane):
        p = self.panes.get(pane)
        return p.get("flags", 0) if p else 0

    def title(self, pane):
        p = self.panes.get(pane)
        return (p.get("title") or "") if p else ""

    def float_at(self, x, y):
        """The topmost floating pane whose outer rectangle holds cell
        ``(x, y)``, or 0."""
        for p in reversed(self.floating):
            fx, fy, fw, fh = self.float_rects[p]
            if fx <= x < fx + fw and fy <= y < fy + fh:
                return p
        return 0

    def view_rect(self, pane):
        """Where ``pane``'s view is drawn: its tiled rectangle, or the
        interior of its floating frame; None when it is not shown."""
        r = self.rects.get(pane)
        if r is not None:
            return r
        f = self.float_rects.get(pane)
        if f is None:
            return None
        return (f[0] + 1, f[1] + 1, max(0, f[2] - 2), max(0, f[3] - 2))

    def raise_float(self, pane):
        """Put floating ``pane`` on top (what the server does when it is
        selected)."""
        if pane in self.floating and self.floating[-1] != pane:
            self.floating.remove(pane)
            self.floating.append(pane)

    def cycle(self):
        """Pane ids ``next-pane`` steps through: the tiled ones, then the
        floating ones from the bottom."""
        return [p for p in self.order if p in self.rects] + list(self.floating)

    def pane_at(self, x, y):
        f = self.float_at(x, y)
        if f:
            return f
        for p, (px, py, pw, ph) in self.rects.items():
            if px <= x < px + pw and py <= y < py + ph:
                return p
        return 0

    def boundary_at(self, x, y):
        """The deepest boundary through cell ``(x, y)``, or None."""
        best = None
        for b in self.boundaries:
            if b["split"] == "h":
                hit = x == b["pos"] and b["start"] <= y < b["start"] + b["length"]
            else:
                hit = y == b["pos"] and b["start"] <= x < b["start"] + b["length"]
            if hit and (best is None or b["depth"] > best["depth"]):
                best = b
        return best

    def neighbour(self, pane, direction, at=None):
        """The pane next to ``pane`` in ``direction`` (wrapping around like
        tmux), or 0. ``at``: the absolute row (left/right) or column
        (up/down) of the cursor: a pane on that line is preferred."""
        r = self.rects.get(pane)
        if r is None or len(self.rects) < 2:
            return 0
        x, y, w, h = r

        def overlap(a0, a1, b0, b1):
            return min(a1, b1) - max(a0, b0)

        cands = []
        for p, (px, py, pw, ph) in self.rects.items():
            if p == pane:
                continue
            if direction in (LEFT, RIGHT):
                ov = overlap(y, y + h, py, py + ph)
                if ov <= 0:
                    continue
                dist = (x - (px + pw)) if direction == LEFT else (px - (x + w))
            else:
                ov = overlap(x, x + w, px, px + pw)
                if ov <= 0:
                    continue
                dist = (y - (py + ph)) if direction == UP else (py - (y + h))
            if at is None:
                on = 0
            elif direction in (LEFT, RIGHT):
                on = 0 if py <= at < py + ph else 1
            else:
                on = 0 if px <= at < px + pw else 1
            cands.append((dist, on, -ov, p))
        if not cands:
            return 0
        ahead = [c for c in cands if c[0] >= 0]
        if ahead:
            return min(ahead)[3]
        return min((-d, on, ov, p) for d, on, ov, p in cands)[3]   # wrap: the farthest

    # ---- borders ----------------------------------------------------------------
    def border_cells(self, active):
        """``{(x, y): [glyph, highlighted]}`` of the border cells of the
        active window (none while a pane is zoomed)."""
        if self._border is not None and self._border[0] == active:
            return self._border[1]
        cells = {}
        if not self.zoomed and len(self.rects) > 1:
            rx, ry, rw, rh = self.root
            covered = set()
            for (px, py, pw, ph) in self.rects.values():
                for yy in range(py, py + ph):
                    for xx in range(px, px + pw):
                        covered.add((xx, yy))
            for yy in range(ry, ry + rh):
                for xx in range(rx, rx + rw):
                    if (xx, yy) not in covered:
                        cells[(xx, yy)] = None
            ar = self.rects.get(active)
            syn = [r for p, r in self.rects.items() if self.flags(p) & PF_SYNC]
            for (xx, yy) in cells:
                m = ((1 if (xx, yy - 1) in cells else 0) | (2 if (xx, yy + 1) in cells else 0)
                     | (4 if (xx - 1, yy) in cells else 0) | (8 if (xx + 1, yy) in cells else 0))
                hi = bool(ar and ar[0] - 1 <= xx <= ar[0] + ar[2]
                          and ar[1] - 1 <= yy <= ar[1] + ar[3])
                if syn and any(r[0] - 1 <= xx <= r[0] + r[2] and r[1] - 1 <= yy <= r[1] + r[3]
                               for r in syn):
                    hi = 2                  # next to a pane of the synchronized group
                cells[(xx, yy)] = [_GLYPH.get(m, "─"), hi]
        self._border = (active, cells)
        return cells

    def border_runs(self, active):
        """``[(x, y, text, highlighted), ...]``: the border cells as runs of
        one row and one colour."""
        cells = self.border_cells(active)
        runs = []
        for (xx, yy) in sorted(cells, key=lambda k: (k[1], k[0])):
            g, hi = cells[(xx, yy)]
            if runs and runs[-1][1] == yy and runs[-1][0] + len(runs[-1][2]) == xx \
                    and runs[-1][3] == hi:
                x0, y0, txt, h0 = runs[-1]
                runs[-1] = (x0, y0, txt + g, h0)
            else:
                runs.append((xx, yy, g, hi))
        return runs

    def synced(self):
        """Pane ids of the synchronized-input group of the shown window."""
        return [p for p in self.cycle() if self.flags(p) & PF_SYNC]

    def badge(self, pane):
        """The last command of ``pane`` as ``(text, status)`` for its border
        (``cmd`` of the LAYOUT entry), or None."""
        p = self.panes.get(pane)
        cmd = p.get("cmd") if p else None
        if not isinstance(cmd, dict):
            return None
        return badge_text(cmd.get("status"), cmd.get("secs")), cmd.get("status")

    def badge_spots(self, active):
        """``[(pane, x, y, width)]``: where the badge of each pane that has
        one goes: right-aligned in the border row above the pane (next to
        its title). A pane with no border row above it (the top row of the
        screen) takes the row below it, unless the pane under it already
        uses that row for its own badge: then it shows none (the status
        line has the active pane's)."""
        cells = self.border_cells(active)
        out = []
        taken = []                  # (row, x0, x1) of the badges placed
        want = []
        for p in self.order:
            r = self.rects.get(p)
            b = self.badge(p) if r is not None else None
            if b is None:
                continue
            px, py, pw, ph = r
            n = len(b[0]) + 2
            if pw < n + 4:
                continue
            row = py - 1
            if all((xx, row) in cells for xx in range(px, px + pw)):
                out.append((p, px + pw - 1 - n, row, n))
                taken.append((row, px, px + pw))
            else:
                want.append((p, px, pw, py + ph, n))
        for p, px, pw, row, n in want:
            if (all((xx, row) in cells for xx in range(px, px + pw))
                    and not any(t[0] == row and t[1] < px + pw and px < t[2] for t in taken)):
                out.append((p, px + pw - 1 - n, row, n))
                taken.append((row, px, px + pw))
        return out

    def title_spots(self, active):
        """``[(pane, x, y, room), ...]``: where each pane's title goes, in
        the border row right above the pane (panes without one get none)."""
        cells = self.border_cells(active)
        out = []
        for p in self.order:
            r = self.rects.get(p)
            if r is None:
                continue
            px, py, pw, ph = r
            row = py - 1
            if pw < 6 or not all((xx, row) in cells for xx in range(px, px + pw)):
                continue
            out.append((p, px + 1, row, pw - 2))
        return out

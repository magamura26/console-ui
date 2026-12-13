"""Layout trees: pure arithmetic, no I/O.

A window's panes are the leaves of a tree. A ``Split`` lays its children
left to right (``"h"``) or top to bottom (``"v"``) with one cell of border
between neighbours, and gives each child a share of the space by its
ratio (ratios of a split add up to 1). Children never get less than their
minimum size while the space allows it.

    root = Leaf(1)
    root = split(root, 1, 2, "h")              # 1 | 2
    rects = place(root, (0, 0, 200, 59))       # {1: (0, 0, 100, 59), 2: (101, 0, 99, 59)}
    root = resize(root, (0, 0, 200, 59), 1, dx=10)
    root = remove(root, 2)                     # Leaf(1)
    to_json(root, (0, 0, 200, 59))             # what LAYOUT sends

A rect is ``(x, y, cols, rows)``. Trees are treated as values: the
functions return a new root (they may reuse untouched subtrees).
"""

__all__ = ["Leaf", "Split", "MIN_COLS", "MIN_ROWS", "distribute", "min_size",
           "place", "to_json", "split", "remove", "resize", "move_border", "leaves",
           "neighbour", "find", "can_split", "TooSmall"]

#: smallest pane
MIN_COLS = 2
MIN_ROWS = 1


class TooSmall(ValueError):
    """The pane has no room for the operation."""


class Leaf(object):
    __slots__ = ("pane",)

    def __init__(self, pane):
        self.pane = pane

    def __repr__(self):
        return "Leaf(%d)" % self.pane

    def __eq__(self, other):
        return isinstance(other, Leaf) and other.pane == self.pane

    def __ne__(self, other):
        return not self == other

    __hash__ = None


class Split(object):
    __slots__ = ("dir", "children", "ratios")

    def __init__(self, dir, children, ratios=None):
        if dir not in ("h", "v"):
            raise ValueError("split direction must be 'h' or 'v'")
        if len(children) < 2:
            raise ValueError("a split has two or more children")
        self.dir = dir
        self.children = list(children)
        n = len(self.children)
        self.ratios = _norm(ratios if ratios is not None else [1.0] * n)
        if len(self.ratios) != n:
            raise ValueError("one ratio per child")

    def __repr__(self):
        return "Split(%r, %r, %r)" % (self.dir, self.children,
                                       [round(r, 4) for r in self.ratios])

    def __eq__(self, other):
        return (isinstance(other, Split) and other.dir == self.dir
                and other.children == self.children
                and all(abs(a - b) < 1e-9 for a, b in zip(other.ratios, self.ratios)))

    def __ne__(self, other):
        return not self == other

    __hash__ = None


def _norm(ratios):
    ratios = [max(float(r), 1e-6) for r in ratios]
    t = sum(ratios)
    return [r / t for r in ratios]


def min_size(node):
    """``(cols, rows)`` the subtree needs at least."""
    if isinstance(node, Leaf):
        return MIN_COLS, MIN_ROWS
    sizes = [min_size(c) for c in node.children]
    b = len(sizes) - 1
    if node.dir == "h":
        return sum(s[0] for s in sizes) + b, max(s[1] for s in sizes)
    return max(s[0] for s in sizes), sum(s[1] for s in sizes) + b


def distribute(total, ratios, mins):
    """Split ``total`` cells by ``ratios`` (largest remainders first), then
    raise children below their minimum by taking from the others (the
    largest surplus first). The result adds up to ``total`` when
    ``total >= 0``; when ``total < sum(mins)`` the minimums are met in order
    and the last children get what is left (possibly 0)."""
    n = len(ratios)
    if total <= 0:
        return [0] * n
    if n == 1:
        return [total]
    if total < sum(mins):
        out = []
        left = total
        for m in mins:
            g = m if m < left else left
            out.append(g)
            left -= g
        out[-1] += left
        return out
    exact = [r * total for r in ratios]
    out = [int(e) for e in exact]
    rest = total - sum(out)
    order = sorted(range(n), key=lambda i: (out[i] - exact[i], i))
    for i in order[:rest]:
        out[i] += 1
    for i in range(n):
        need = mins[i] - out[i]
        while need > 0:
            j = max((k for k in range(n) if k != i), key=lambda k: out[k] - mins[k])
            give = min(need, out[j] - mins[j])
            if give <= 0:
                break
            out[j] -= give
            out[i] += give
            need -= give
    return out


def _sizes(node, w, h):
    """Sizes of ``node``'s children along its axis."""
    along = w if node.dir == "h" else h
    avail = along - (len(node.children) - 1)
    mins = [min_size(c)[0 if node.dir == "h" else 1] for c in node.children]
    return distribute(avail, node.ratios, mins)


def _children(node, rect):
    """``(child, rect)`` pairs of a split placed in ``rect``; when the space
    is short, rects are clamped to it (size 0 at its edge)."""
    x, y, w, h = rect
    if node.dir == "h":
        pos, end = x, x + w
    else:
        pos, end = y, y + h
    out = []
    for child, size in zip(node.children, _sizes(node, w, h)):
        p = pos if pos < end else end
        size = size if p + size <= end else end - p
        out.append((child, (p, y, size, h) if node.dir == "h" else (x, p, w, size)))
        pos += size + 1
    return out


def _walk(node, rect, out_leaf, out_node=None):
    if isinstance(node, Leaf):
        out_leaf[node.pane] = rect
        return
    if out_node is not None:
        out_node(node, rect)
    for child, r in _children(node, rect):
        _walk(child, r, out_leaf, out_node)


def place(node, rect):
    """``{pane: (x, y, cols, rows)}`` for every leaf."""
    out = {}
    _walk(node, rect, out)
    return out


def to_json(node, rect):
    """The tree as LAYOUT sends it: ``{"pane", "rect"}`` leaves and
    ``{"split", "rect", "ratios", "children"}`` nodes."""
    x, y, w, h = rect
    if isinstance(node, Leaf):
        return {"pane": node.pane, "rect": [x, y, max(w, 0), max(h, 0)]}
    kids = [to_json(child, r) for child, r in _children(node, rect)]
    return {"split": node.dir, "rect": [x, y, max(w, 0), max(h, 0)],
            "ratios": [round(r, 6) for r in node.ratios], "children": kids}


def leaves(node):
    """Pane ids in order (left to right, top to bottom)."""
    if isinstance(node, Leaf):
        return [node.pane]
    out = []
    for c in node.children:
        out.extend(leaves(c))
    return out


def find(node, pane, path=()):
    """The path to ``pane``'s leaf as a tuple of child indexes, or None."""
    if isinstance(node, Leaf):
        return path if node.pane == pane else None
    for i, c in enumerate(node.children):
        p = find(c, pane, path + (i,))
        if p is not None:
            return p
    return None


def _at(node, path):
    for i in path:
        node = node.children[i]
    return node


def _copy(node):
    if isinstance(node, Leaf):
        return Leaf(node.pane)
    return Split(node.dir, [_copy(c) for c in node.children], list(node.ratios))


def can_split(node, rect, pane, dir):
    """True when ``pane`` (in the tree placed in ``rect``) has room for a
    split in direction ``dir``."""
    r = place(node, rect).get(pane)
    if r is None:
        return False
    if dir == "h":
        return r[2] >= 2 * MIN_COLS + 1
    return r[3] >= 2 * MIN_ROWS + 1


def split(node, pane, new, dir, ratio=0.5, before=False):
    """Split ``pane``'s cell: ``new`` goes right of it (``"h"``) or below it
    (``"v"``), or left / above with ``before``; ``ratio`` is the share of
    the old cell the new pane gets. A pane whose parent splits the same way
    gets a new sibling instead of a nested split."""
    if dir not in ("h", "v"):
        raise ValueError("split direction must be 'h' or 'v'")
    ratio = min(max(float(ratio), 0.05), 0.95)
    path = find(node, pane)
    if path is None:
        raise KeyError(pane)
    root = _copy(node)
    if path:
        parent = _at(root, path[:-1])
        i = path[-1]
        if parent.dir == dir:
            share = parent.ratios[i]
            pos = i if before else i + 1
            parent.children.insert(pos, Leaf(new))
            parent.ratios[i] = share * (1 - ratio)
            parent.ratios.insert(pos, share * ratio)
            parent.ratios = _norm(parent.ratios)
            return root
    kids = [Leaf(new), Leaf(pane)] if before else [Leaf(pane), Leaf(new)]
    rats = [ratio, 1 - ratio] if before else [1 - ratio, ratio]
    sub = Split(dir, kids, rats)
    if not path:
        return sub
    parent = _at(root, path[:-1])
    parent.children[path[-1]] = sub
    return root


def remove(node, pane):
    """The tree without ``pane``; its share goes to its neighbours and a
    split left with one child is replaced by that child. None when the
    tree held only that pane."""
    path = find(node, pane)
    if path is None:
        raise KeyError(pane)
    if not path:
        return None
    root = _copy(node)
    parent = _at(root, path[:-1])
    i = path[-1]
    del parent.children[i]
    del parent.ratios[i]
    if len(parent.children) == 1:
        only = parent.children[0]
        if len(path) == 1:
            return only
        grand = _at(root, path[:-2])
        gi = path[-2]
        if isinstance(only, Split) and only.dir == grand.dir:
            share = grand.ratios[gi]
            grand.children[gi:gi + 1] = only.children
            grand.ratios[gi:gi + 1] = [share * r for r in only.ratios]
            grand.ratios = _norm(grand.ratios)
        else:
            grand.children[gi] = only
        return root
    parent.ratios = _norm(parent.ratios)
    return root


def resize(node, rect, pane, dx=0, dy=0):
    """Grow ``pane`` by ``dx`` columns and ``dy`` rows (negative shrinks),
    taking the cells from the neighbour after it in the nearest split of
    that direction (before it when it is the last child), never below the
    minimums. Returns the new tree."""
    root = _copy(node)
    for d, axis in ((dx, "h"), (dy, "v")):
        if d:
            root = _resize_axis(root, rect, pane, d, axis)
    return root


def _nearest(root, path, axis):
    """Depth of the nearest ancestor on ``path`` that splits along
    ``axis``, or -1."""
    k = len(path) - 1
    while k >= 0 and _at(root, path[:k]).dir != axis:
        k -= 1
    return k


def _shift(root, rect, parent, i, j, delta, axis):
    """Child ``i`` of ``parent`` grows by ``delta`` cells (negative
    shrinks), child ``j`` gives or takes them, both kept at their
    minimums. Changes ``parent.ratios`` in place."""
    rects = {}

    def note(n, r):
        rects[id(n)] = r
    _walk(root, rect, {}, note)
    x, y, w, h = rects[id(parent)]
    sizes = _sizes(parent, w, h)
    ax = 0 if axis == "h" else 1
    mins = [min_size(c)[ax] for c in parent.children]
    if delta > 0:
        delta = min(delta, sizes[j] - mins[j])
    else:
        delta = -min(-delta, sizes[i] - mins[i])
    if not delta:
        return
    sizes[i] += delta
    sizes[j] -= delta
    total = float(sum(sizes)) or 1.0
    parent.ratios = _norm([s / total if s > 0 else 1e-6 for s in sizes])


def _resize_axis(root, rect, pane, delta, axis):
    path = find(root, pane)
    if path is None:
        raise KeyError(pane)
    k = _nearest(root, path, axis)
    if k < 0:
        return root
    parent = _at(root, path[:k])
    i = path[k]
    j = i + 1 if i + 1 < len(parent.children) else i - 1
    _shift(root, rect, parent, i, j, delta, axis)
    return root


def move_border(node, rect, pane, direction, amount=1, level=None):
    """Move a border of ``pane`` by ``amount`` cells towards ``direction``
    (``"left"``, ``"right"``, ``"up"``, ``"down"``), as tmux's
    ``resize-pane -L/-R/-U/-D`` does: the border is the one after the
    pane's cell in the nearest split of that axis, or the one before it
    when the cell is the last child. So "right" grows a pane that has a
    neighbour on its right and shrinks the rightmost pane (its left border
    moves right). ``level`` names the split instead: the border after the
    child at depth ``level`` of the path to ``pane`` (a border drag knows
    which boundary it holds, also inside nested splits of the same
    direction); ``ValueError`` when that is not a border along the axis.
    Returns the new tree."""
    if direction not in ("left", "right", "up", "down"):
        raise ValueError("direction %r" % (direction,))
    axis = "h" if direction in ("left", "right") else "v"
    delta = amount if direction in ("right", "down") else -amount
    root = _copy(node)
    path = find(root, pane)
    if path is None:
        raise KeyError(pane)
    if level is None:
        k = _nearest(root, path, axis)
        if k < 0:
            return root
        parent = _at(root, path[:k])
        i = path[k]
        if i == len(parent.children) - 1:
            i -= 1
    else:
        if not 0 <= level < len(path):
            raise ValueError("level %r is not on the path to pane %r" % (level, pane))
        parent = _at(root, path[:level])
        i = path[level]
        if parent.dir != axis or i >= len(parent.children) - 1:
            raise ValueError("no %s border after level %d of pane %r" % (axis, level, pane))
    if delta:
        _shift(root, rect, parent, i, i + 1, delta, axis)
    return root


def neighbour(node, rect, pane, direction):
    """The pane next to ``pane`` towards ``direction`` (``"left"``,
    ``"right"``, ``"up"``, ``"down"``): the one whose edge touches it with
    the largest overlap, or None."""
    rects = place(node, rect)
    r = rects.get(pane)
    if r is None:
        return None
    x, y, w, h = r
    best = None
    for p, (px, py, pw, ph) in rects.items():
        if p == pane:
            continue
        if direction == "left":
            ok, ov = px + pw + 1 == x, min(y + h, py + ph) - max(y, py)
        elif direction == "right":
            ok, ov = x + w + 1 == px, min(y + h, py + ph) - max(y, py)
        elif direction == "up":
            ok, ov = py + ph + 1 == y, min(x + w, px + pw) - max(x, px)
        elif direction == "down":
            ok, ov = y + h + 1 == py, min(x + w, px + pw) - max(x, px)
        else:
            raise ValueError("direction %r" % (direction,))
        if ok and ov > 0 and (best is None or ov > best[0]):
            best = (ov, p)
    return best[1] if best else None

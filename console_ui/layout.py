"""
layout.py — track sizing for the layout containers (``widgets_layout.Flex``
and ``Grid``). Arithmetic only: no widgets, no screen, nothing imported from
the rest of the package, so it can be reasoned about and tested on its own.

A *track* is one slot along an axis: a Flex child's share of the main axis,
a Grid row or a Grid column. Each track is described by a size token:

==============  ==========================================================
``12``          fixed: exactly that many cells (``0`` collapses the track)
``"auto"``      natural: the size the caller measured for it (``None`` too)
``"1fr"``       a share of what is left, weighted (``"fr"`` = ``"1fr"``)
==============  ==========================================================
"""

__all__ = ["parse_token", "distribute", "offsets", "pad4"]


def parse_token(tok):
    """``("fixed", n)``, ``("auto", None)`` or ``("fr", weight)`` for one
    size token; ``ValueError`` for anything else."""
    if tok is None:
        return "auto", None
    if isinstance(tok, bool):
        raise ValueError("bad size token %r" % (tok,))
    if isinstance(tok, int):
        if tok < 0:
            raise ValueError("a fixed size cannot be negative: %r" % (tok,))
        return "fixed", tok
    if isinstance(tok, str):
        s = tok.strip().lower()
        if s == "auto":
            return "auto", None
        if s.endswith("fr"):
            head = s[:-2]
            if head == "":
                return "fr", 1
            if head.isdigit() and int(head) > 0:
                return "fr", int(head)
    raise ValueError("bad size token %r (an int, 'auto' or 'Nfr')" % (tok,))


def _share(total, weights):
    """Split ``total`` cells by ``weights`` so the parts sum exactly: every
    part gets the floor of its quota and the cells left over go, one each,
    to the largest remainders (a tie to the lower index). Integer
    arithmetic throughout."""
    whole = sum(weights)
    parts = [total * w // whole for w in weights]
    spare = total - sum(parts)
    if spare:
        order = sorted(range(len(weights)),
                       key=lambda i: (-(total * weights[i] % whole), i))
        for i in order[:spare]:
            parts[i] += 1
    return parts


def distribute(total, tokens, naturals=None, gap=0, mins=None):
    """Sizes, in cells, of the tracks described by ``tokens`` laid along
    ``total`` cells with ``gap`` cells between neighbours.

    ``naturals`` is parallel to ``tokens`` and gives the size of each
    ``"auto"`` track (missing entries are 0). ``mins`` is the least an
    ``fr`` track may get: one int for all of them or a parallel list.

    Fixed and auto tracks take their size. The ``fr`` tracks share what is
    left by weight; one that would fall under its minimum is pinned there
    and the others share the rest again. The sizes then sum to exactly the
    space available whenever there is an ``fr`` track and room to spare.

    When the tracks do not fit, the ``fr`` tracks get only their minimum
    and cells are then cut from the last track backwards until the sizes
    fit, so the first tracks survive the longest. No size is ever negative.
    """
    n = len(tokens)
    if n == 0:
        return []
    avail = max(0, total - gap * (n - 1))
    if isinstance(mins, (list, tuple)):
        floor = [max(0, int(mins[i])) if i < len(mins) and mins[i] else 0
                 for i in range(n)]
    else:
        floor = [max(0, int(mins or 0))] * n
    sizes, weight = [0] * n, {}
    for i, tok in enumerate(tokens):
        kind, value = parse_token(tok)
        if kind == "fixed":
            sizes[i] = value
        elif kind == "auto":
            got = naturals[i] if naturals is not None and i < len(naturals) else 0
            sizes[i] = max(0, int(got or 0))
        else:
            weight[i] = value
    rest = avail - sum(sizes)
    active = sorted(weight)
    for i in active:
        sizes[i] = floor[i]
    while active and rest > 0:
        parts = _share(rest, [weight[i] for i in active])
        short = [i for i, p in zip(active, parts) if p < floor[i]]
        if not short:
            for i, p in zip(active, parts):
                sizes[i] = p
            break
        for i in short:                  # pinned at its minimum
            rest -= floor[i]
            active.remove(i)
    over = sum(sizes) - avail
    for i in range(n - 1, -1, -1):
        if over <= 0:
            break
        cut = min(sizes[i], over)
        sizes[i] -= cut
        over -= cut
    return sizes


def offsets(sizes, gap=0, start=0):
    """Start position of each track: ``start``, then every size and gap
    before it added up."""
    out, pos = [], start
    for s in sizes:
        out.append(pos)
        pos += s + gap
    return out


def pad4(pad):
    """``(top, right, bottom, left)`` from a padding value: one int for
    every side, ``(vertical, horizontal)``, or all four. ``None`` is 0."""
    if pad is None:
        return 0, 0, 0, 0
    if isinstance(pad, int) and not isinstance(pad, bool):
        vals = (pad,) * 4
    elif isinstance(pad, (list, tuple)) and len(pad) == 2:
        vals = (pad[0], pad[1], pad[0], pad[1])
    elif isinstance(pad, (list, tuple)) and len(pad) == 4:
        vals = tuple(pad)
    else:
        raise ValueError("bad padding %r (an int, a pair or four ints)" % (pad,))
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in vals):
        raise ValueError("bad padding %r (sides must be ints >= 0)" % (pad,))
    return vals

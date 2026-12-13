"""
easing.py - easing functions for ``App.animate``.

Each one maps the time fraction ``t`` in ``[0, 1]`` to the progress of an
animation: 0 at the start, 1 at the end. Pure functions of ``t``; the "back"
and "elastic" ones overshoot (go past 1 or below 0) on the way.

    from console_ui import easing
    easing.out_cubic(0.5)          # 0.875
    easing.get("in_out_quad")      # the function, by name
    easing.steps(4)(0.3)           # 0.25: a function made by steps(n)

``NAMES`` lists the named ones. ``interpolate(start, end, p)`` gives the
value at progress ``p`` between two numbers, two ``"#rrggbb"`` colours or two
tuples of numbers. Standard library only; importing this module loads no
other console_ui module.
"""
import math

__all__ = ["linear", "in_quad", "out_quad", "in_out_quad", "in_cubic",
           "out_cubic", "in_out_cubic", "out_back", "out_elastic",
           "out_bounce", "steps", "get", "interpolate", "NAMES"]


def _clamp(t):
    return 0.0 if t <= 0.0 else 1.0 if t >= 1.0 else float(t)


def linear(t):
    return _clamp(t)


def in_quad(t):
    t = _clamp(t)
    return t * t


def out_quad(t):
    t = _clamp(t)
    return t * (2.0 - t)


def in_out_quad(t):
    t = _clamp(t)
    if t < 0.5:
        return 2.0 * t * t
    return 1.0 - (-2.0 * t + 2.0) ** 2 / 2.0


def in_cubic(t):
    t = _clamp(t)
    return t * t * t


def out_cubic(t):
    t = _clamp(t)
    return 1.0 - (1.0 - t) ** 3


def in_out_cubic(t):
    t = _clamp(t)
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0


_BACK = 1.70158


def out_back(t):
    """Ends a little past 1 and settles back (about 10 % overshoot)."""
    t = _clamp(t)
    if t == 0.0 or t == 1.0:
        return t
    c3 = _BACK + 1.0
    return 1.0 + c3 * (t - 1.0) ** 3 + _BACK * (t - 1.0) ** 2


def out_elastic(t):
    """Springs past 1 and back a few times, damped."""
    t = _clamp(t)
    if t == 0.0 or t == 1.0:
        return t
    return 2.0 ** (-10.0 * t) * math.sin((t * 10.0 - 0.75) * (2.0 * math.pi / 3.0)) + 1.0


def out_bounce(t):
    """Falls to 1 and bounces three times, lower each time."""
    t = _clamp(t)
    n1, d1 = 7.5625, 2.75
    if t < 1.0 / d1:
        return n1 * t * t
    if t < 2.0 / d1:
        t -= 1.5 / d1
        return n1 * t * t + 0.75
    if t < 2.5 / d1:
        t -= 2.25 / d1
        return n1 * t * t + 0.9375
    t -= 2.625 / d1
    return n1 * t * t + 0.984375


def steps(n):
    """A function that moves in ``n`` equal jumps (``n`` >= 1), each at the
    end of its slice: ``steps(4)`` gives 0, 0.25, 0.5, 0.75, then 1 at
    ``t = 1``."""
    n = int(n)
    if n < 1:
        raise ValueError("steps needs n >= 1, not %r" % (n,))

    def stepped(t):
        t = _clamp(t)
        return math.floor(t * n) / n

    stepped.__name__ = "steps_%d" % n
    return stepped


NAMES = ("linear", "in_quad", "out_quad", "in_out_quad", "in_cubic",
         "out_cubic", "in_out_cubic", "out_back", "out_elastic", "out_bounce")


def get(easing):
    """The easing function for ``easing``: a name from ``NAMES``,
    ``"steps(n)"``, or a callable (returned as it is). ``ValueError`` for
    anything else."""
    if callable(easing):
        return easing
    if isinstance(easing, str):
        name = easing.strip()
        if name in NAMES:
            return globals()[name]
        if name.startswith("steps(") and name.endswith(")"):
            try:
                return steps(int(name[6:-1]))
            except ValueError:
                pass
    raise ValueError("unknown easing %r (one of %s, steps(n), or a callable)"
                     % (easing, ", ".join(NAMES)))


def _round(x):
    return int(math.floor(x + 0.5))


def _rgb(c):
    """``(r, g, b)`` of ``"#rrggbb"`` / ``"#rgb"``, or None."""
    if len(c) == 4 and c[0] == "#":
        c = "#" + "".join(ch * 2 for ch in c[1:])
    if len(c) != 7 or c[0] != "#":
        return None
    try:
        return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    except ValueError:
        return None


def interpolate(start, end, p):
    """The value ``p`` of the way from ``start`` to ``end`` (``p`` may lie
    outside [0, 1] for an overshooting easing):

    * two numbers: ``start + (end - start) * p``, rounded to an int when
      both are ints (bools are not numbers here);
    * two colours ``"#rrggbb"`` (or ``"#rgb"``): each RGB channel, rounded
      and kept in 0..255, as ``"#rrggbb"`` in lower case;
    * two tuples or lists of the same length: element by element, by the
      rules above, as the type of ``end``.

    ``TypeError`` for anything else."""
    if (isinstance(start, (int, float)) and isinstance(end, (int, float))
            and not isinstance(start, bool) and not isinstance(end, bool)):
        v = start + (end - start) * p
        if isinstance(start, int) and isinstance(end, int):
            return _round(v)
        return v
    if isinstance(start, str) and isinstance(end, str):
        a, b = _rgb(start), _rgb(end)
        if a is not None and b is not None:
            return "#%02x%02x%02x" % tuple(
                max(0, min(255, _round(x + (y - x) * p))) for x, y in zip(a, b))
    if (isinstance(start, (tuple, list)) and isinstance(end, (tuple, list))
            and len(start) == len(end)):
        return type(end)(interpolate(x, y, p) for x, y in zip(start, end))
    raise TypeError("cannot animate %r -> %r (numbers, '#rrggbb' colours or "
                    "tuples of them)" % (start, end))

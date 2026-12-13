"""
color.py: colour arithmetic for the demo's effects.

The library draws in theme roles (``"accent"``) or ``#rrggbb`` literals and
has no way to blend two of them. These helpers do the blending and hand back
``#rrggbb`` strings, which every ``Screen`` primitive takes as a colour.

    from demo.kit import color

    color.mix("#000000", "#646464", 0.5)             # '#323232'
    color.gradient(["#ff0000", "#0000ff"], 5)        # 5 hex strings
    color.to_hex(app.palette, "accent")              # the theme's accent
    color.gradient(["accent", "info"], 40, app.palette)
    color.standout(app.palette, "title", "desktopBg")  # a colour that shows there
    color.readable(app.palette, "#b2a248", ("winBg", "winBg2"))  # ink that reads there

A colour argument is a ``#rrggbb`` / ``#rgb`` string or an ``(r, g, b)``
tuple of 0..255 ints. ``mix`` and ``gradient`` return the kind they were
given (decided by the first colour). A theme role needs a palette:
``to_rgb`` / ``to_hex`` resolve it through ``console_ui.screen.resolve_color``,
so a role with the shadow mark (``"~winBg"``) comes out darkened and anything
that is not a colour (None, a typo) is black, exactly as on screen.
"""
from console_ui.screen import hex_to_rgb, resolve_color
from console_ui.themes import contrast

__all__ = ["rgb", "hex_of", "mix", "gradient", "to_rgb", "to_hex", "luma", "standout",
           "readable"]


def rgb(color):
    """``(r, g, b)`` of a hex string or an RGB sequence. ValueError for
    anything else (a role name needs ``to_rgb`` and a palette)."""
    if isinstance(color, str):
        try:
            r, g, b = hex_to_rgb(color)
        except (ValueError, TypeError) as e:
            raise ValueError("not a hex colour: %r" % (color,)) from e
        return r, g, b
    try:
        r, g, b = color
        return _byte(r), _byte(g), _byte(b)
    except (TypeError, ValueError) as e:
        raise ValueError("not a colour: %r" % (color,)) from e


def _byte(v):
    v = int(round(v))
    return 0 if v < 0 else 255 if v > 255 else v


def hex_of(color):
    """``#rrggbb`` (lower case) of a hex string or an RGB sequence."""
    return "#%02x%02x%02x" % rgb(color)


def _mix3(a, b, t):
    return (_byte(a[0] + (b[0] - a[0]) * t),
            _byte(a[1] + (b[1] - a[1]) * t),
            _byte(a[2] + (b[2] - a[2]) * t))


def mix(a, b, t):
    """The colour ``t`` of the way from ``a`` to ``b`` (``t`` is clamped to
    0..1). A hex string when ``a`` is one, else an ``(r, g, b)`` tuple."""
    t = 0.0 if t < 0 else 1.0 if t > 1 else float(t)
    out = _mix3(rgb(a), rgb(b), t)
    return "#%02x%02x%02x" % out if isinstance(a, str) else out


def gradient(stops, n, palette=None):
    """``n`` colours running evenly through ``stops`` (first stop first, last
    stop last; one stop gives ``n`` copies, ``n < 1`` an empty list).

    With ``palette`` the stops may be theme roles as well and the result is
    hex strings. Without it they are hex strings or RGB tuples and the
    result is of the first stop's kind."""
    n = int(n)
    stops = list(stops)
    if n < 1 or not stops:
        return []
    if palette is not None:
        as_hex = True
        pts = [to_rgb(palette, s) for s in stops]
    else:
        as_hex = isinstance(stops[0], str)
        pts = [rgb(s) for s in stops]
    last = len(pts) - 1
    out = []
    for i in range(n):
        if last == 0 or n == 1:
            c = pts[0]
        else:
            pos = i * last / (n - 1)
            k = min(int(pos), last - 1)
            c = _mix3(pts[k], pts[k + 1], pos - k)
        out.append("#%02x%02x%02x" % c if as_hex else c)
    return out


def to_rgb(palette, color):
    """``(r, g, b)`` of a theme role or hex literal under ``palette``, as
    ``Screen.render`` would paint it. An RGB tuple passes through."""
    if isinstance(color, (tuple, list)) and len(color) == 3:
        return rgb(color)
    return resolve_color(palette, color)


def to_hex(palette, color):
    """``#rrggbb`` of a theme role or hex literal under ``palette``."""
    return "#%02x%02x%02x" % to_rgb(palette, color)


def luma(color):
    """Brightness of an ``(r, g, b)`` colour as the eye weighs it, 0..255."""
    r, g, b = color
    return (r * 299 + g * 587 + b * 114) // 1000


def standout(palette, color, ground="desktopBg", least=96):
    """``color`` (a role or hex) as a hex string that can be seen on
    ``ground``. A scene paints on the desktop colour, which is dark in most
    light themes too, where the text roles are dark as well: a colour less
    than ``least`` (of 255) brighter or darker than the ground is moved
    three quarters of the way to white, or to black on a bright ground."""
    c, g = to_rgb(palette, color), to_rgb(palette, ground)
    if abs(luma(c) - luma(g)) < least:
        c = mix(c, (255, 255, 255) if luma(g) < 140 else (0, 0, 0), 0.75)
    return hex_of(c)


def readable(palette, color, grounds=("winBg",), least=3.0, toward="text"):
    """``color`` (a role or hex) as a hex string that reads as text on every
    one of ``grounds``: when its WCAG contrast with one of them is under
    ``least`` it is moved, a tenth at a time, to ``toward`` (the theme's
    text colour) until it is not. A colour that reads already comes back as
    it is. Blends of theme roles (a heat scale, a gradient) pass through
    colours no theme was checked for; this keeps their hue where it can."""
    if isinstance(grounds, str):
        grounds = (grounds,)
    c = to_rgb(palette, color)
    back = [to_hex(palette, g) for g in grounds]
    end = to_rgb(palette, toward)
    for step in range(11):
        got = hex_of(mix(c, end, step / 10.0))
        if all(contrast(got, g) >= least for g in back):
            return got
    return hex_of(end)

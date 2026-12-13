"""Theme roles of console_ui.syntax (``docs/guide/en/programmer/syntax.md``).

``style_for(palette, role)`` turns a token role (``"syn.keyword"``, or the
bare token name) into ``(fg, attrs)``: ``fg`` is a palette role name (so a
cell that holds it repaints correctly after a theme switch) or ``"#rrggbb"``
when a colour had to be blended for contrast, or None for the widget's own
text colour. ``styled(text, spans, palette, fg, bg)`` turns one line of
``(start, end, role)`` spans into the ``(text, fg, bg, at)`` runs that
``Screen.text_spans`` draws.

Three layers decide a token, strongest first:

1. the palette's own ``syntax`` attribute (a user theme's ``"syntax"``
   object, see ``themes.load_theme``);
2. ``tuning.json`` for a bundled theme that the derived set serves poorly;
3. the derived default, built from the palette's existing roles by the
   table ``_DERIVED`` below.

At each layer a dotted token that has no entry of its own takes its parent's
(``string.escape`` -> ``string``). Nothing here adds a palette key: the 36
keys of every palette stay as they are.
"""
import json
import os

from .. import themes
from ..screen import BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, resolve_color
from .tokens import ROLE_PREFIX, TOKEN_SET, TOKENS, parent

#: Minimum contrast of a coloured token against ``winBg2`` and ``inputBg``.
MIN_CONTRAST = 3.0
#: Comments are meant to recede, so they may be fainter.
MIN_CONTRAST_COMMENT = 2.2

# How far a colour may be pulled toward the text colour before the next
# candidate role is preferred over it.
_MAX_BLEND = 0.4
_BLEND_STEP = 0.05

ATTR_NAMES = {
    "bold": BOLD, "italic": ITALIC, "underline": UNDERLINE,
    "dim": DIM, "reverse": REVERSE, "strike": STRIKE,
}

# Kinds of derived entry.
_COLOUR = 0     # coloured token; must not equal the text colour
_QUIET = 1      # may be faint (comments)
_FREE = 2       # may equal the text colour (the attribute or role stands out)

# token -> (candidate roles in order of preference, attrs, kind).
# No candidates = the widget's text colour (fg None). A token missing from the
# table (comment.doc) takes its parent's entry.
_DERIVED = {
    "comment": (("textMuted",), ITALIC, _QUIET),
    "keyword": (("accent", "link", "info"), 0, _COLOUR),
    "keyword.control": (("accent", "link", "info"), BOLD, _COLOUR),
    "builtin": (("secondary", "info"), 0, _COLOUR),
    "type": (("secondary", "info"), 0, _COLOUR),
    "function": (("info", "link"), 0, _COLOUR),
    "class": (("info", "link"), BOLD, _COLOUR),
    "constant": (("warning", "hotkey"), 0, _COLOUR),
    "number": (("warning", "hotkey"), 0, _COLOUR),
    "string": (("success", "info"), 0, _COLOUR),
    "string.escape": (("warning", "hotkey"), 0, _COLOUR),
    "regex": (("warning", "hotkey"), 0, _COLOUR),
    "operator": ((), 0, _FREE),
    "punctuation": ((), 0, _FREE),
    "variable": ((), 0, _FREE),
    "property": (("label", "info"), 0, _COLOUR),
    "tag": (("accent", "link"), 0, _COLOUR),
    "attribute": (("label", "info"), 0, _COLOUR),
    "heading": (("title", "accent"), BOLD, _FREE),
    "emphasis": ((), ITALIC, _FREE),
    "strong": ((), BOLD, _FREE),
    "link": (("link", "info"), UNDERLINE, _COLOUR),
    "code": (("inputFg",), 0, _FREE),
    "inserted": (("success", "info"), 0, _COLOUR),
    "deleted": (("danger",), 0, _COLOUR),
    "changed": (("warning", "hotkey"), 0, _COLOUR),
    "meta": (("hotkey", "warning"), 0, _COLOUR),
    "label": (("label", "info"), 0, _COLOUR),
    "error": (("danger", "warning"), UNDERLINE, _COLOUR),
}

#: Palette roles whose values the derived set depends on; their current values
#: are the cache's staleness check.
_WATCHED = (
    "name", "text", "inputFg", "winBg2", "inputBg", "textMuted", "accent",
    "link", "info", "secondary", "success", "warning", "danger", "label",
    "title", "hotkey",
)

_CACHE_MAX = 32
_cache = {}         # id(palette) -> (palette, fingerprint, table)


# ---- colour helpers --------------------------------------------------------

def _hex(rgb):
    return "#%02x%02x%02x" % rgb


def _rgb_of(palette, fg):
    """RGB tuple of a role name, a ``~`` shaded name or a hex literal; the
    same answer ``Screen`` gives (resolve_color), black for nonsense."""
    return resolve_color(palette, fg)


def _blend(a, b, t):
    """RGB ``t`` of the way from ``a`` to ``b``."""
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def _ratio(rgb, bgs):
    h = _hex(rgb)
    return min(themes.contrast(h, bg) for bg in bgs)


def _blend_needed(rgb, toward, bgs, threshold):
    """Smallest blend toward ``toward`` (0 for none) that reaches
    ``threshold`` against every background, or None when none does."""
    t = 0.0
    while t <= 1.0 + 1e-9:
        if _ratio(_blend(rgb, toward, t), bgs) >= threshold:
            return t
        t += _BLEND_STEP
    return None


def _derive(palette, token):
    """Derived ``(fg, attrs)`` of one token from this palette."""
    candidates, attrs, kind = _DERIVED[token]
    if not candidates:
        return None, attrs
    bgs = (_hex(_rgb_of(palette, "winBg2")), _hex(_rgb_of(palette, "inputBg")))
    toward = _rgb_of(palette, "inputFg")
    texts = {toward, _rgb_of(palette, "text")}
    threshold = MIN_CONTRAST_COMMENT if kind == _QUIET else MIN_CONTRAST
    fallback = None
    for cand in candidates:
        rgb = _rgb_of(palette, cand)
        if kind != _FREE and rgb in texts:
            continue
        need = _blend_needed(rgb, toward, bgs, threshold)
        if need is None:
            continue
        if need == 0.0:
            return cand, attrs
        if need <= _MAX_BLEND:
            return _hex(_blend(rgb, toward, need)), attrs
        if fallback is None:
            fallback = _hex(_blend(rgb, toward, need))
    if fallback is not None:
        return fallback, attrs
    return candidates[0], attrs


# ---- tuning.json and user overrides ---------------------------------------

def _hex6(s):
    """``#rgb``/``#rrggbb`` -> lower-case ``#rrggbb``."""
    s = s.lower()
    if len(s) == 4:
        s = "#" + "".join(c * 2 for c in s[1:])
    return s


def _check_colour(where, token, val):
    """A palette role name or a hex colour -> the value to keep."""
    if isinstance(val, str):
        if themes._HEX_RE.match(val):
            return _hex6(val)
        if val in themes.ROLE_KEYS:
            return val
    raise ValueError(
        f"{where}: token {token!r} has an invalid colour {val!r} "
        "(expected a palette role name or '#rrggbb')")


def _check_token(where, token):
    if token not in TOKEN_SET:
        raise ValueError(f"{where}: unknown token {token!r}")


def check_syntax(path, obj):
    """Validate the ``"syntax"`` object of a user theme: ``{token: role name
    or "#rrggbb"}``. Returns ``{token: value}`` with hex values lower-cased
    ``#rrggbb``; raises ``ValueError`` naming the file and the bad key."""
    where = f"{path}: syntax"
    if not isinstance(obj, dict):
        raise ValueError(f"{where}: must be an object of token -> colour")
    out = {}
    for token, val in obj.items():
        _check_token(where, token)
        out[token] = _check_colour(where, token, val)
    return out


def _check_tuning(data):
    """Validate the parsed ``tuning.json`` and normalise every entry to
    ``{theme: {token: (has_fg, fg, attrs or None)}}``."""
    out = {}
    for key, entry in data.items():
        if key.startswith("_"):
            continue
        where = f"tuning.json: {key}"
        if not isinstance(entry, dict):
            raise ValueError(f"{where}: must be an object of token -> style")
        rows = {}
        for token, val in entry.items():
            if token.startswith("_"):
                continue
            _check_token(where, token)
            if isinstance(val, str):
                val = {"fg": val}
            if not isinstance(val, dict) or set(val) - {"fg", "attrs"}:
                raise ValueError(
                    f"{where}: token {token!r}: expected a colour or "
                    "{\"fg\": ..., \"attrs\": [...]}")
            has_fg = "fg" in val
            fg = val.get("fg")
            if has_fg and fg is not None:
                fg = _check_colour(where, token, fg)
            attrs = None
            if "attrs" in val:
                names = val["attrs"]
                if not isinstance(names, list):
                    raise ValueError(f"{where}: token {token!r}: attrs must be a list")
                attrs = 0
                for n in names:
                    if n not in ATTR_NAMES:
                        raise ValueError(
                            f"{where}: token {token!r}: unknown attribute {n!r}")
                    attrs |= ATTR_NAMES[n]
            rows[token] = (has_fg, fg, attrs)
        out[key] = rows
    return out


_tuning = None      # theme key -> {token: (has_fg, fg, attrs)}
_fingerprints = None    # (name, winBg2, inputBg, text, accent) -> theme key


def _tuning_data():
    global _tuning
    if _tuning is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tuning.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                _tuning = _check_tuning(json.load(f))
        except FileNotFoundError:
            _tuning = {}
    return _tuning


def _fingerprint(palette):
    return tuple(str(palette.get(k, "")).lower()
                 for k in ("name", "winBg2", "inputBg", "text", "accent"))


def _bundled_key(palette):
    """The key of the bundled theme this palette is (tuning.json is keyed by
    it), or None for a user theme. A user file that replaces a bundled theme's
    key but changes its colours does not get the bundled tuning."""
    global _fingerprints
    if _fingerprints is None:
        fps = {}
        for key in _tuning_data():
            path = os.path.join(themes._THEME_DIR_PATH, key + ".json")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    fps[_fingerprint(json.load(f))] = key
            except (OSError, ValueError):
                continue
        _fingerprints = fps
    return _fingerprints.get(_fingerprint(palette))


# ---- the table of one palette ---------------------------------------------

def _build(palette):
    """``{token and "syn."+token: (fg, attrs)}`` for the whole vocabulary."""
    user = getattr(palette, "syntax", None) or {}
    key = _bundled_key(palette)
    tuned = _tuning_data().get(key, {}) if key else {}
    derived = {}
    for token in _DERIVED:
        derived[token] = _derive(palette, token)

    def own(token):
        """The style a token has of its own at its level, or None."""
        base = derived.get(token)
        t = tuned.get(token)
        u = user.get(token)
        if base is None and t is None and u is None:
            return None
        fg, attrs = base if base is not None else (None, 0)
        if t is not None:
            if t[0]:
                fg = t[1]
            if t[2] is not None:
                attrs = t[2]
        if u is not None:
            fg = u
        return fg, attrs

    table = {}
    for token in TOKENS:
        t = token
        style = None
        while t is not None and style is None:
            style = own(t)
            t = parent(t)
        if style is None:
            style = (None, 0)
        table[token] = style
        table[ROLE_PREFIX + token] = style
    return table


_static = None


def _static_table():
    """The palette-independent table: every token's first derived role name,
    unblended, with the derived attrs; no tuning, no user overrides. It reads
    correctly on any theme that follows the usual role meanings, which is
    all a widget without a palette (``highlighter.style(role)``) can ask for."""
    global _static
    if _static is None:
        table = {}
        for token in TOKENS:
            t = token
            while t is not None and t not in _DERIVED:
                t = parent(t)
            if t is None:
                style = (None, 0)
            else:
                candidates, attrs, _ = _DERIVED[t]
                style = (candidates[0] if candidates else None, attrs)
            table[token] = table[ROLE_PREFIX + token] = style
        _static = table
    return _static


def _table(palette):
    """The cached table of ``palette``; rebuilt when the palette is another
    object or one of the colours it was derived from changed. ``None`` gives
    the palette-independent table."""
    if palette is None:
        return _static_table()
    fp = tuple(map(palette.get, _WATCHED))
    syn = getattr(palette, "syntax", None)
    if syn:
        fp += (id(syn), len(syn))
    hit = _cache.get(id(palette))
    if hit is not None and hit[0] is palette and hit[1] == fp:
        return hit[2]
    table = _build(palette)
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[id(palette)] = (palette, fp, table)
    return table


def clear_cache():
    """Forget every cached table (tests, hot-reloaded tuning)."""
    global _tuning, _fingerprints
    _cache.clear()
    _tuning = _fingerprints = None


# ---- public ---------------------------------------------------------------

_PLAIN = (None, 0)


def style_for(palette, role):
    """``(fg, attrs)`` of a ``"syn.<token>"`` role or a bare token name under
    ``palette``. ``fg`` is a palette role name, ``"#rrggbb"`` or None (the
    widget's text colour); ``attrs`` is an OR of the ``screen`` attribute
    bits. An unknown token is plain: ``(None, 0)``.

    ``palette=None`` gives the palette-independent answer: the derived role
    name (never a hex, no contrast fix-up, no tuning) so the cell renders on
    whatever theme is active."""
    return _table(palette).get(role, _PLAIN)


def styled(text, spans, palette, fg=None, bg=None):
    """One line as ``[(text, fg, bg, at), ...]`` for ``Screen.text_spans``.

    ``spans`` is ``[(start, end, role), ...]`` (str indices, end exclusive,
    in order). The runs cover ``text`` exactly: gaps and tokens without a
    colour of their own get ``fg``/``bg`` and no attributes; neighbouring
    runs with the same style are merged. Spans that overlap an earlier one
    or lie outside the text are clipped."""
    n = len(text)
    if not n:
        return []
    table = _table(palette)
    runs = []
    pos = 0
    cur = None          # (fg, at) of the run being built
    begin = 0

    def put(a, style):
        nonlocal cur, begin
        if cur == style:
            return
        if cur is not None:
            runs.append((text[begin:a], cur[0], bg, cur[1]))
        cur, begin = style, a

    for start, end, role in spans:
        if start < pos:
            start = pos
        if end > n:
            end = n
        if end <= start:
            continue
        if start > pos:
            put(pos, (fg, 0))
        sfg, sat = table.get(role, _PLAIN)
        put(start, (fg if sfg is None else sfg, sat))
        pos = end
    if pos < n:
        put(pos, (fg, 0))
    if cur is not None:
        runs.append((text[begin:], cur[0], bg, cur[1]))
    return runs

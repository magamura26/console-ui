"""
widgets.py — Widget base class + the control set.

Every widget draws itself onto a Screen and optionally handles keys. Subclass
Widget to build your own; the App handles focus, the event loop and overlays.
"""
import re
import time
import unicodedata

from . import actions as _actions
from .actions import widget_action
from . import events as _events
from . import reactive as _reactive
from . import i18n
from . import markup
from . import textfx
from .screen import BOLD, REVERSE, UNDERLINE, Screen, display_width
from .themes import contrast, part as _theme_part


#: Default seconds per row for each reveal effect (TextView, Label).
REVEAL_DEFAULTS = {"wipe": 0.4, "scramble": 0.6, "converge": 0.8, "sand": 1.0}


def reveal_default(effect):
    """Seconds an effect runs when no ``reveal_duration`` was set."""
    return REVEAL_DEFAULTS.get(effect, 0.4)


def reveal_seconds(value):
    """A ``reveal_duration`` clamped to 0.1..3.0 and rounded to 0.1."""
    v = min(3.0, max(0.1, float(value)))
    return round(round(v * 10) / 10, 1)


def parse_hotkey(label):
    """'&Save' -> ('Save', 0, 's'); 'Save' -> ('Save', -1, None)."""
    i = label.find("&")
    if i < 0:
        return label, -1, None
    text = label[:i] + label[i + 1:]
    if i >= len(text):            # trailing '&': nothing to underline
        return text, -1, None
    return text, i, text[i].lower()


def draw_hot(scr, x, y, text, hi, fg, bg, at=0):
    scr.text(x, y, text, fg, bg, at)
    if 0 <= hi < len(text):
        scr.put(x + hi, y, text[hi], fg, bg, at | UNDERLINE)


def scrollbar_thumb(h, total, visible, top):
    """Thumb geometry of a scrollbar ``h`` rows tall: ``(track, th, ty)`` —
    the track length (``h - 2``, the rows between the arrows), the thumb
    height and the thumb's offset inside the track. ``top`` is clamped to the
    model, so a stale scroll position never puts the thumb outside the span.
    Shared by :func:`draw_scrollbar` and :func:`scrollbar_hit`."""
    track = h - 2
    if track <= 0:
        return track, 0, 0
    if total <= visible:
        return track, track, 0
    th = min(track, max(1, round(track * visible / total)))
    top = max(0, min(top, total - visible))
    ty = max(0, min(track - th, round((track - th) * (top / (total - visible)))))
    return track, th, ty


def draw_scrollbar(scr, x, y, h, total, visible, top, focused=False, *, t=None,
                   part="scrollbar"):
    """Vertical scrollbar in column ``x``, rows ``y .. y + h - 1``. The thumb
    is clamped to the track whatever ``top`` says, so a stale scroll position
    (model shrank, view not yet re-clamped) never paints outside the span.

    ``t`` is the palette whose theme part ``part`` (``themes.PARTS``)
    colours the bar; without it the bar takes the part's default roles."""
    bg = _theme_part(t, part, "bg")
    arrow = _theme_part(t, part, "arrow")
    scr.put(x, y, "▲", arrow, bg)
    scr.put(x, y + h - 1, "▼", arrow, bg)
    track, th, ty = scrollbar_thumb(h, total, visible, top)
    if track <= 0:
        return
    scr.vline(x, y + 1, track, "░", _theme_part(t, part, "track"), bg)
    glyph = "▓" if total <= visible else "█"
    scr.vline(x, y + 1 + ty, th, glyph,
              _theme_part(t, part, "thumbFocus" if focused else "thumb"), bg)


def scrollbar_hit(lx, ly, sx, sy, sh, total, visible, top):
    """What a click at ``(lx, ly)`` lands on, for the scrollbar drawn by
    ``draw_scrollbar(scr, sx, sy, sh, total, visible, top)`` — all five
    coordinates in the same frame (widget-local or absolute, consistently).

    Returns ``None`` when the cell is not on the bar, else one of ``"up"`` /
    ``"down"`` (the arrows), ``"pgup"`` / ``"pgdn"`` (the trough above /
    below the thumb) or ``"thumb"``."""
    if lx != sx or not (sy <= ly < sy + sh):
        return None
    if ly == sy:
        return "up"
    if ly == sy + sh - 1:
        return "down"
    track, th, ty = scrollbar_thumb(sh, total, visible, top)
    r = ly - sy - 1
    if r < ty:
        return "pgup"
    if r >= ty + th:
        return "pgdn"
    return "thumb"


def _nav(key, sel, n, page):
    """The list-navigation clamp shared by every list-like widget: the new
    index for ``key`` over ``n`` items with ``page`` visible rows, or ``None``
    when ``key`` is not DOWN/UP/HOME/END/PGDN/PGUP. Never below 0 and never
    above ``n - 1`` (0 when the model is empty)."""
    last = max(0, n - 1)
    if key == "DOWN":
        return min(last, sel + 1)
    if key == "UP":
        return max(0, sel - 1)
    if key == "HOME":
        return 0
    if key == "END":
        return last
    if key == "PGDN":
        return min(last, sel + page)
    if key == "PGUP":
        return max(0, sel - page)
    return None


def _clamp_view(sel, top, n, visible):
    """``(sel, top)`` clamped to a model of ``n`` rows with ``visible`` rows
    on screen: ``sel`` inside the model (0 when empty), ``top`` pulled back
    when the model shrank, then chased so ``sel`` is on screen."""
    sel = max(0, min(sel, n - 1))
    top = max(0, min(top, n - visible))
    if sel < top:
        top = sel
    if sel >= top + visible:
        top = sel - visible + 1
    return sel, top


#: Seconds of silence after which a typeahead prefix starts over.
TYPEAHEAD_RESET = 1.0


def typeahead(state, ch, labels, sel, now):
    """Type-to-select over ``labels``: ``state`` is the widget's ``(prefix,
    stamp)`` pair, ``ch`` the typed character, ``sel`` the current index and
    ``now`` a monotonic time. Returns ``(new_state, index)`` — ``index`` is
    the next label (after ``sel``, wrapping) that starts with the prefix
    typed within :data:`TYPEAHEAD_RESET` seconds, or None when nothing
    matches. A one-letter prefix always moves on from ``sel``; a longer one
    stays on a row that still matches it."""
    prefix, stamp = state
    prefix = (prefix + ch) if (now - stamp) <= TYPEAHEAD_RESET else ch
    state = (prefix, now)
    n = len(labels)
    if not n:
        return state, None
    q = prefix.lower()
    start = sel if len(prefix) > 1 else sel + 1
    for k in range(n):
        i = (start + k) % n
        if str(labels[i]).lower().startswith(q):
            return state, i
    return state, None


def is_typeahead_key(key):
    """A printable character that is not a space (space activates)."""
    return len(key) == 1 and key.isprintable() and key != " "


# ---- one-row field chrome and text-column helpers --------------------------
def draw_field(scr, x, y, w, focused, right=True, *, t=None, part="input"):
    """The chrome every one-row input field shares: the row filled in the
    input colours, ``▏`` on the left edge and, unless ``right`` is False
    (the fields whose last column stays blank), ``▕`` on the right. Returns
    the edge role — ``"accent"`` while focused — for the caller's own glyphs.
    ``t`` is the palette whose theme part ``part`` colours the field;
    without it the field takes the part's default roles."""
    br = _theme_part(t, part, "focus" if focused else "border")
    bg = _theme_part(t, part, "bg")
    scr.fill(x, y, w, 1, " ", _theme_part(t, part, "fg"), bg)
    scr.put(x, y, "▏", br, bg)
    if right:
        scr.put(x + w - 1, y, "▕", br, bg)
    return br


def draw_caret(scr, x, y, ch=" ", fg=None, *, t=None, part="input", shape="block",
               bg=None):
    """The caret cell of a focused text field: ``ch`` in the input background
    colour over an accent block. Also parks the hardware cursor there when
    the Screen has one (``Screen.cursor``), for IMEs and screen readers.
    While a blinking caret is in its off half (``Screen.caret_on`` False,
    see ``App.caret_blink``) the block is left out and the cell keeps the
    text the field drew there. ``fg`` None is the ``bg`` slot of the theme
    part ``part`` under the palette ``t``; the block is its ``caret``.

    ``shape="underline"`` is the small caret (an editor's insert mode): the
    cell keeps ``ch`` on ``bg`` (None: the part's ``bg``), underlined and
    in the ``caret`` colour, so the character under it stays readable."""
    if getattr(scr, "caret_on", True):
        caret = _theme_part(t, part, "caret")
        if shape == "underline":
            if bg is None:
                bg = _theme_part(t, part, "bg")
            scr.put(x, y, ch, caret, bg, UNDERLINE | BOLD)
        else:
            if fg is None:
                fg = _theme_part(t, part, "bg")
            scr.put(x, y, ch, fg, caret)
    if hasattr(scr, "cursor"):
        scr.cursor = (x, y)


def col_of(s, i):
    """Display column of code-point index ``i`` in ``s``."""
    return display_width(s[:i])


def index_at_col(s, c):
    """Code-point index whose cell covers display column ``c`` of ``s`` (a
    wide glyph covers two), or ``len(s)`` past the end. The inverse of
    :func:`col_of` for click-to-caret."""
    acc = 0
    for i, ch in enumerate(s):
        w = display_width(ch)
        if acc + w > c:
            return i
        acc += w
    return len(s)


def slice_cols(s, start, width=None):
    """The part of ``s`` that lies in display columns ``start ..`` (and, with
    ``width``, ``.. start + width``). A wide glyph cut by the left edge is
    replaced by one space so the columns after it stay aligned; the right
    edge is left to the caller's ``clip=``."""
    out, acc = [], 0
    for ch in s:
        w = display_width(ch)
        if width is not None and acc >= start + width:
            break
        if acc >= start:
            out.append(ch)
        elif w and acc + w > start:
            out.append(" ")
        elif w == 0 and out:
            out.append(ch)
        acc += w
    return "".join(out)


def _step_left(s, i):
    i = max(0, i - 1)
    while i > 0 and unicodedata.combining(s[i]):
        i -= 1
    return i


def _step_right(s, i):
    n = len(s)
    i = min(n, i + 1)
    while i < n and unicodedata.combining(s[i]):
        i += 1
    return i


def word_left(s, i):
    """Index of the start of the word before ``i`` (CTRL_LEFT)."""
    while i > 0 and s[i - 1].isspace():
        i -= 1
    while i > 0 and not s[i - 1].isspace():
        i -= 1
    return i


def word_right(s, i):
    """Index just past the word at ``i`` and the blanks after it (CTRL_RIGHT)."""
    n = len(s)
    while i < n and not s[i].isspace():
        i += 1
    while i < n and s[i].isspace():
        i += 1
    return i


def split_shift(key):
    """``("RIGHT", True)`` for ``"SHIFT_RIGHT"`` or ``"CTRL_SHIFT_RIGHT"``
    (→ ``("CTRL_RIGHT", True)``); ``(key, False)`` for everything else."""
    if key.startswith("SHIFT_"):
        return key[6:], True
    if "_SHIFT_" in key:
        return key.replace("_SHIFT_", "_", 1), True
    return key, False


def clean_paste(text, newline=" "):
    """Pasted text made safe for a field: CR/LF become ``newline``, tabs a
    space, other control characters are dropped."""
    out = []
    for c in str(text).replace("\r\n", "\n").replace("\r", "\n"):
        if c == "\n":
            out.append(newline)
        elif c == "\t":
            out.append(" ")
        elif c.isprintable():
            out.append(c)
    return "".join(out)


# ---------------------------------------------------------------------------
# Registry and action table (the designer protocol, Group F)
# ---------------------------------------------------------------------------
#: ``kind`` -> widget class, for every class decorated with ``@register``.
#: A tool that has to offer "which widgets exist?" reads this; nothing in the
#: runtime does. Each widget module populates it at import time, so importing
#: e.g. ``console_ui.widgets_data`` is what makes ``REGISTRY["tree"]`` appear.
REGISTRY = {}

#: ``name`` -> callable, filled in by the consuming application. ``to_spec``
#: serialises a callback that appears here as the string ``"action:<name>"``
#: and omits one that does not; ``from_spec`` resolves such strings back
#: through the ``actions`` mapping it is handed. This is the whole binding
#: mechanism — deliberately a plain dict.
ACTIONS = {}


def register(cls):
    """Class decorator: publish ``cls`` in :data:`REGISTRY` under its ``kind``."""
    REGISTRY[cls.kind] = cls
    return cls


def register_action(name, fn):
    """Bind ``fn`` to ``name`` in :data:`ACTIONS` and return ``fn``, so a
    consuming app can write ``on_activate=register_action("save", save)``."""
    ACTIONS[name] = fn
    return fn


def action_name(fn):
    """The registered name of ``fn``, or None when it was never registered."""
    for n, f in ACTIONS.items():
        if f is fn:
            return n
    return None


def _encode_widgets(v):
    """Encode a ``"widgets"``-typed property value: a widget, a (nested) list
    of widgets, or None, into plain spec dicts."""
    if isinstance(v, Widget):
        return v.to_spec()
    if isinstance(v, (list, tuple)):
        return [_encode_widgets(i) for i in v]
    return v


def _decode_widgets(v, actions):
    """Inverse of :func:`_encode_widgets`. Anything that is not a spec dict or
    a list of them (e.g. an already-built widget) is passed through."""
    if isinstance(v, dict):
        return Widget.from_spec(v, actions)
    if isinstance(v, (list, tuple)):
        return [_decode_widgets(i, actions) for i in v]
    return v


_UNSET = object()

# How many attribute writes have changed a value on any ``Widget`` since the
# module was imported (``Widget.__setattr__`` counts them; a rewrite of the
# same value does not count, nor does anything stored with
# ``object.__setattr__``). The app compares two readings to learn that no
# widget attribute changed in between: the focus ring kept during one
# compose (``App._ring``) is dropped when the count moved. A change the
# count cannot see is a list or dict mutated in place.
_writes = 0

# Message names somebody listens for (``console_ui.events``; the same dict,
# updated in place): ``Widget.emit`` of a name nobody listens for returns
# after one lookup.
_msg_live = _events._live

# True while something in the process listens for ``events.Changed`` or a
# ``reactive.watch`` handle exists (``console_ui.events`` flips it). While
# it is False the watch hook in ``Widget.__setattr__`` costs this one read.
_watch_on = False


def _set_watch_on(flag):
    global _watch_on
    _watch_on = bool(flag)


_events._flag_sinks.append(_set_watch_on)
_set_watch_on(_events._flag())


def write_count():
    """The number of value-changing attribute writes on widgets so far."""
    return _writes


# The layout epoch: a count that moves whenever something a layout container
# (``widgets_layout.Flex`` / ``Grid``) sizes or places its children by may
# have changed. A container keeps the result of its last ``layout()`` and
# skips the next one while the epoch, its own rect, its child list and the
# language are what they were. ``Widget.__setattr__`` moves it for
#
# * a changed ``x``, ``y``, ``w``, ``h``, ``hidden``, ``frame``, ``stretch``
#   or ``min_wh`` of any widget: that is all a layout reads of a widget
#   whose class has no layout hook (its natural size is the size it came in
#   with);
# * any changed attribute of a widget whose class has a layout hook
#   (``natural``, ``height_for``, ``placed``, or a ``stretch`` / ``min_wh``
#   that is computed): what those read is not known here. Such a class may
#   name the attributes its hooks never read in ``_layout_ignore``.
#
# ``Widget.layout_changed()`` moves it by hand, for data changed in place.
_layouts = 0
_LAYOUT_ATTRS = frozenset(("x", "y", "w", "h", "hidden", "frame", "stretch", "min_wh"))
_LAYOUT_HOOKED = {}             # class -> False, True or the names it ignores


def _layout_hooked(cls):
    """Does ``cls`` take part in a layout through code of its own? False,
    True, or the non-empty ``_layout_ignore`` set of a class that does.
    Worked out once per class."""
    got = False
    for name in ("natural", "height_for", "placed"):
        if getattr(cls, name, None) is not None:
            got = True
    for name in ("stretch", "min_wh"):
        if hasattr(type(getattr(cls, name, None)), "__get__"):
            got = True                  # a property: computed on every read
    if got:
        got = getattr(cls, "_layout_ignore", None) or True
    _LAYOUT_HOOKED[cls] = got
    return got


def layout_epoch():
    """The current layout epoch (see ``Widget.layout_changed``)."""
    return _layouts


def layouts_changed():
    """Make every layout container lay out again on its next draw. The app
    calls it on a resize and a theme change."""
    global _layouts
    _layouts += 1


class Widget:
    """Base class for every control.

    ``PROPS`` — declaration protocol
    --------------------------------
    A widget class may declare its constructor/behaviour properties as a tuple
    of 4-tuples::

        PROPS = (
            ("name", "type", default, "one-line doc"),
            ...
        )

    ``name`` is the attribute/kwarg name, ``default`` the value used when the
    caller says nothing, and ``type`` is one of the fixed vocabulary below.
    Tooling (a form generator, a property inspector, a layout file loader)
    reads these; nothing in the runtime does, so a class that declares none
    behaves exactly as before.

    ==============  ==========================================================
    ``"int"``       whole number (``x``, ``w``, ``h``)
    ``"str"``       text
    ``"bool"``      flag
    ``"enum:a|b"``  one of the ``|``-separated literals (``"enum:box|rule|none"``)
    ``"list[str]"`` a sequence (list items, radio options, table rows)
    ``"dict"``      a mapping (``forms.FieldRow.spec``)
    ``"role"``      a theme role name from ``themes.ROLE_KEYS`` (or literal hex)
    ``"part"``      a theme part name from ``themes.part_names()``
    ``"callable"``  a callback (``on_activate``, ``on_select``, …)
    ``"widgets"``   child widgets
    ==============  ==========================================================

    The base declares the universal geometry/identity/state props; each widget
    appends its own as ``PROPS = Widget.PROPS + (…)``. A class's ``PROPS``
    covers every parameter of its ``__init__`` (a parameter inherited from the
    base — ``x``/``y``/``w``/``h``/``disabled``/``focusable`` — is covered by
    the base tuple and is not redeclared, so the declared default of a
    geometry prop is the base default, not that subclass's constructor
    default).

    ``PROP_ATTRS`` — attribute aliases
    ---------------------------------
    A prop is normally read straight off the instance under its own name.
    ``PROP_ATTRS`` maps a prop name to the attribute that actually holds it
    for the handful of widgets whose constructor stores a parameter under a
    different name (``Label.text`` lives in ``self.text_``).

    Specs
    -----
    :meth:`to_spec` renders an instance as a plain dict and
    :meth:`from_spec` builds one back from it; :data:`REGISTRY` maps a
    ``kind`` string to its class and :data:`ACTIONS` names the callbacks a
    spec may refer to. Nothing in the runtime calls any of it.

    Theme parts
    -----------
    ``PART`` names the part of ``themes.PARTS`` a class paints with (None:
    none). An instance's ``part`` (None by default; ``"part"`` in a spec)
    names another one, for example a part an application registered with
    ``themes.register_part("sidebar", like="list")``. :meth:`_part` gives
    the colour of one slot of whichever applies.
    """

    kind = "widget"
    # The theme part of this class (``themes.PARTS``); None = none. The
    # attribute ``part`` overrides it per widget: None (this class default)
    # until it is set on the instance or given as "part" in a spec.
    PART = None
    part = None
    # i18n key of the status-bar hint for this class ("" = none). Looked up
    # through the MRO, so a subclass inherits its parent's hint unless it sets
    # its own; ``app.HINTS[kind]`` is the fallback for kinds registered
    # outside a class body.
    hint = ""

    # Draw cache (see App._compose). When True the app may skip ``draw()``
    # for this widget on a frame where nothing it paints can have changed and
    # restore the cells it painted last time instead; the frame is
    # byte-identical either way. Sound only for a widget whose ``draw`` is a
    # pure function of its own attributes, ``focused`` and the palette and
    # which paints inside its own rect: any attribute assignment that changes
    # a value marks it dirty, but an **in-place** change of a list / dict it
    # holds does not -- call ``invalidate()`` after that. Off by default; the
    # simple value widgets below switch it on, and an application may set it
    # on any instance (e.g. a large ``Table`` it only replaces or invalidates).
    cache_draw = False
    _inv = True                 # needs a real draw() next frame
    _wc = None                  # (environment, rect, cells, links) from the last draw

    # Hooks (both None by default; set them on an instance).
    #
    # ``key_capture(widget, key, app)`` sees a key the app is about to hand
    # to this widget while it is focused. Return the key (or another one) to
    # let it through, None to swallow it: ``on_key`` is then not called and
    # the app does nothing further with the key. Only keys that were really
    # pressed: not the ENTER a double-click or an ALT accelerator sends, not
    # a paste, and not keys a container or ``FieldRow`` forwards itself.
    #
    # ``after_draw(widget, scr, app, focused)`` runs right after ``draw()``
    # wherever the widget is painted through :func:`paint`. A widget with
    # this hook is never replayed from the draw cache.
    key_capture = None
    after_draw = None

    # Which axes a layout container (``widgets_layout.place`` callers) may
    # resize: "both", "w", "h" or "none". Declare an axis only when
    # ``draw()`` paints to that edge of the rect; the app hit-tests on
    # ``w``/``h``, so a widget sized by its content (a Button, a Label) that
    # was stretched anyway would be clickable where it paints nothing. A
    # layout moves a widget it may not resize. "none" is the safe default
    # for a widget that never said.
    stretch = "none"

    # The smallest ``(w, h)`` a layout container may give this widget.
    # Below it ``draw()`` would paint outside the rect (a box needs 3x3, a
    # text field its two edge cells), so a layout leaves the widget out
    # until there is room again, and keeps an ``fr`` track from shrinking
    # under it for as long as it can.
    min_wh = (1, 1)

    # For a class with a layout hook (``natural``, ``height_for``,
    # ``placed``, a computed ``stretch`` / ``min_wh``): the names of the
    # attributes none of those hooks reads. Assigning one of them does not
    # make the layout containers lay out again (see ``layout_changed``). A
    # subclass whose hooks do read one of them overrides the set.
    _layout_ignore = frozenset()

    PROPS = (
        ("x", "int", 0, "Column of the widget's top-left cell."),
        ("y", "int", 0, "Row of the widget's top-left cell."),
        ("w", "int", 1, "Width in cells."),
        ("h", "int", 1, "Height in cells."),
        ("name", "str", None, "Stable lookup key for App.find() / App.by_name."),
        ("hidden", "bool", False, "Not drawn, not clickable, not focusable."),
        ("frame", "enum:box|rule|none", "box", "Chrome drawn around the widget."),
        ("focusable", "bool", True, "Takes part in the Tab/arrow focus ring."),
        ("disabled", "bool", False, "Drawn greyed out; refuses activation."),
        ("tooltip", "str", None, "Hover text: str, list[str] or callable(widget, app)."),
        ("help", "str", None, "F1 help: str (@key allowed), list[str] or callable(widget, app)."),
    )

    #: prop name -> instance attribute name, for the few widgets whose
    #: constructor stores a parameter under a different attribute.
    PROP_ATTRS = {}

    #: Universal state that lives on every widget but that most constructors
    #: do not take (only ``Widget`` itself accepts all of it). ``from_spec``
    #: assigns these after construction so identity and chrome survive a
    #: round trip. Plain attributes only: nothing derived from them is
    #: computed in a constructor.
    SPEC_STATE = ("name", "tooltip", "help", "frame", "hidden", "focusable", "disabled",
                  "part")

    #: prop -> ``"@key"`` source, set by ``from_spec`` only (per instance, by
    #: rebinding; this class-level default is never mutated). ``to_spec``
    #: writes these keys back instead of the resolved text.
    _i18n_keys = {}

    #: Watched attributes (``console_ui.reactive``): a change emits
    #: ``events.Changed`` and calls the ``reactive.watch`` watchers. Built
    #: per class from ``watched = ("value",)`` and ``reactive(...)``
    #: declarations, the bases' included. ``_QUIET``: watched for the
    #: watchers only (no message).
    _WATCHED = frozenset()
    _QUIET = frozenset()

    def __setattr__(self, name, value):
        # Dirty tracking for the draw cache: a changed value (not a rewrite
        # of the same one -- draw() itself may re-assign clamped state)
        # forces the next frame to run draw(). The same change is counted in
        # ``_writes`` (see there).
        if name != "_inv" and name != "_wc":
            old = self.__dict__.get(name, _UNSET)
            if old is not value:
                try:
                    same = old == value
                except Exception:  # noqa: BLE001
                    same = False
                if same is not True:
                    global _writes, _layouts
                    _writes += 1
                    if name in _LAYOUT_ATTRS:
                        _layouts += 1
                    else:
                        hooked = _LAYOUT_HOOKED.get(type(self))
                        if hooked is None:
                            hooked = _layout_hooked(type(self))
                        if hooked and (hooked is True or name not in hooked):
                            _layouts += 1
                    object.__setattr__(self, "_inv", True)
                    if _watch_on and name in type(self)._WATCHED:
                        if old is _UNSET:       # class default / property
                            old = _reactive.old_value(self, name)
                        object.__setattr__(self, name, value)
                        _reactive.fire(self, name, old, value)
                        return
        object.__setattr__(self, name, value)

    def cache_rect(self):
        """``(x0, y0, x1, y1)``, end exclusive: every cell ``draw()`` may
        paint, which is what the draw cache saves and restores. The widget's
        own rect, unless its paint is sized by its content (override it then:
        the cache cannot see a cell painted outside this box)."""
        return self.x, self.y, self.x + self.w, self.y + self.h

    def invalidate(self, app=None):
        """Ask for a real ``draw()`` on the next frame (the draw cache, see
        ``cache_draw``). Needed only after an in-place mutation of a list or
        dict the widget holds; assignments are noticed on their own. Pass
        ``app`` to schedule a paint as well."""
        global _writes
        _writes += 1                # an in-place change counts as a write
        object.__setattr__(self, "_inv", True)
        if app is not None:
            app.invalidate()

    def layout_changed(self, app=None):
        """Say that something a layout container sizes or places this
        widget by changed **in place**, so that the containers lay out
        again on their next draw.

        ``Flex`` and ``Grid`` keep the result of a layout and compute it
        again only when something they read may have changed. They notice
        every attribute *assignment* that can matter (a widget's rect,
        ``hidden``, ``frame``, ``stretch``, ``min_wh``, and any attribute of
        a widget that has a ``natural()``, ``height_for()`` or ``placed()``
        method), a changed child list, a resize, a language and a theme
        change. They cannot notice a list or a dict changed in place: a
        ``natural()`` that measures ``self.rows`` after ``rows.append(...)``,
        a track list edited with ``sizes[0] = 12``. Call this after such a
        change. It also does what ``invalidate()`` does. Pass ``app`` to
        schedule a paint as well.

        ``Flex.add`` / ``remove`` / ``clear`` and the ``Grid`` ones call it
        themselves. ``layout_cache = False`` on ``Flex`` / ``Grid`` (class
        or instance) lays out on every draw, and then this is never
        needed."""
        global _layouts
        _layouts += 1
        self.invalidate(app)

    def __init__(self, x, y, w=1, h=1, focusable=True, disabled=False,
                 name=None, tooltip=None, frame="box", hidden=False):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.focusable = focusable
        self.disabled = disabled
        # Stable identity: App.add() registers it in App.by_name, App.find()
        # looks it up. None (the default) means "not addressable by name".
        self.name = name
        # str | list[str] | callable(widget, app) -> str. Stored raw and never
        # called here; the display/timer logic lives with the hover work.
        self.tooltip = tooltip
        # Context help shown by F1 / "?" (App.show_help); same shapes as tooltip.
        # Not a constructor argument: set it as an attribute or in a spec.
        self.help = None
        # "box" | "rule" | "none" — how much chrome a framed widget draws.
        # Stored on every widget so tooling can read it uniformly; the widgets
        # that actually honour it are retrofitted separately.
        self.frame = frame
        # True = invisible and inert: App.repaint() skips drawing it, the
        # mouse hit-test ignores it, App.add() keeps it out of focus_list, and
        # _widget_hotkey_match refuses its ALT accelerator.
        self.hidden = hidden
        # ``self.part`` (the theme part this widget paints with instead of its
        # class's ``PART``) is not assigned here: the class default None is
        # every widget's until it is set as an attribute or as "part" in a
        # spec, so the attributes of a widget that has none stay as they were.
        # (row, top) at the MOUSE_DOWN that grabbed the scrollbar thumb, while
        # a thumb drag is in progress; None otherwise. See scroll_click().
        self._sb_drag = None

    # ---- theme part ---------------------------------------------------------
    def _part(self, t, slot):
        """The colour of ``slot`` of this widget's theme part under the
        palette ``t`` (a role name or ``"#rrggbb"``):
        ``themes.part(t, self.part or self.PART, slot)``."""
        return _theme_part(t, self.part or self.PART, slot)

    # ---- frame chrome -------------------------------------------------------
    # The three modes: "box", "rule" (one titled rule line above) and "none"
    # (content only). ``w``/``h`` are the widget's total footprint in every
    # mode: switching to "rule" or "none"
    # hands the freed rows/columns to the content, it does not shrink the rect.
    def frame_inset(self):
        """``(dx, dy, cw, ch)`` — the content rect inside the widget for the
        current ``frame``, as an offset from ``(x, y)`` plus a size."""
        f = self.frame
        if f == "none":
            return 0, 0, self.w, self.h
        if f == "rule":
            return 0, 1, self.w, self.h - 1
        return 1, 1, self.w - 2, self.h - 2

    def _frame_part(self, t, slot):
        """The colour of ``slot`` of the frame's theme part: this widget's
        own part when its class paints with ``"panel"`` (an instance
        ``part`` first, when it has the slot), else ``"panel"``."""
        if self.PART == "panel" and self.part is not None:
            try:
                return _theme_part(t, self.part, slot)
            except KeyError:
                pass
        return _theme_part(t, "panel", slot)

    def draw_frame(self, scr, title=None, fg=None, bg=None,
                   style="single", title_fg=None, title_at=BOLD, *, t=None):
        """Draw this widget's chrome. ``"box"`` is the historical full border
        with the caption on the top line, ``"rule"`` a single titled rule row
        above the content, ``"none"`` no chrome at all.

        All three lay down the widget's background across its whole rect
        first — ``box()`` always did, and a widget owns its footprint in every
        mode, so a rule/none widget must not let the desktop show through
        between its content rows either.

        ``fg``, ``bg`` and ``title_fg`` None are the slots ``border``,
        ``bg`` and ``title`` of the theme part ``"panel"`` under the palette
        ``t`` (see :meth:`_frame_part`); a given colour wins."""
        if fg is None:
            fg = self._frame_part(t, "border")
        if bg is None:
            bg = self._frame_part(t, "bg")
        if title_fg is None:
            title_fg = self._frame_part(t, "title")
        f = self.frame
        if f != "box":
            scr.fill(self.x, self.y, self.w, self.h, " ", fg, bg, 0)
        if f == "none":
            return
        if f == "rule":
            scr.rule(self.x, self.y, self.w, title, fg, bg, style, title_fg)
            return
        scr.box(self.x, self.y, self.w, self.h, fg, bg, style)
        if title:
            scr.text(self.x + 2, self.y, " " + str(title) + " ", title_fg, bg,
                     title_at, clip=max(0, self.w - 4), ellipsis=True)

    def draw_frame_around(self, scr, x0, y0, cw, nrows, title=None, fg=None,
                          bg=None, style="single", title_fg=None,
                          title_at=BOLD, frame=None, *, t=None):
        """``draw_frame`` for a widget about to repaint every cell of the
        ``nrows``-row, ``cw``-wide block at ``(x0, y0)``: the background goes
        only on the cells outside that block, then the chrome. The cells end
        up identical to ``draw_frame`` plus the block repaint, without
        painting a full list's interior twice. ``frame`` overrides
        ``self.frame`` for widgets that always draw a box. A colour left
        None is taken as in :meth:`draw_frame`."""
        if fg is None:
            fg = self._frame_part(t, "border")
        if bg is None:
            bg = self._frame_part(t, "bg")
        if title_fg is None:
            title_fg = self._frame_part(t, "title")
        x, y, w, h = self.x, self.y, self.w, self.h
        f = self.frame if frame is None else frame
        if f == "box" and (w < 2 or h < 2):
            return  # Screen.box draws nothing for a degenerate rect
        # In box mode the border columns are written by the lines below.
        lx, rx = (x + 1, x + w - 1) if f == "box" else (x, x + w)
        nrows = max(0, nrows)
        y1 = y0 + nrows
        for yy in range(y, y + h):
            if y0 <= yy < y1:
                continue
            scr.fill(x, yy, w, 1, " ", fg, bg, 0)
        if nrows:
            if x0 > lx:
                scr.fill(lx, y0, x0 - lx, nrows, " ", fg, bg, 0)
            if x0 + cw < rx:
                scr.fill(x0 + cw, y0, rx - x0 - cw, nrows, " ", fg, bg, 0)
        if f == "none":
            return
        if f == "rule":
            scr.rule(x, y, w, title, fg, bg, style, title_fg)
            return
        b = Screen.BOX[style]
        # top and bottom line each one row write (corner, line, corner)
        mid = b["h"] * (w - 2)
        scr.text(x, y, b["tl"] + mid + b["tr"], fg, bg, 0)
        scr.text(x, y + h - 1, b["bl"] + mid + b["br"], fg, bg, 0)
        scr.vline(x, y + 1, h - 2, b["v"], fg, bg)
        scr.vline(x + w - 1, y + 1, h - 2, b["v"], fg, bg)
        if title:
            scr.text(x + 2, y, " " + str(title) + " ", title_fg, bg, title_at,
                     clip=max(0, w - 4), ellipsis=True)

    def scrollbar_span(self):
        """``(x, y, h)`` for ``draw_scrollbar``: always this widget's own last
        column, never a column of its own, and never outside its rect. The
        rule row is chrome, so ``frame="rule"`` starts the track below it."""
        off = 1 if self.frame == "rule" else 0
        return self.x + self.w - 1, self.y + off, self.h - off

    # ---- scrollbar mouse handling -------------------------------------------
    def scroll_click(self, lx, ly, total, visible, span=None):
        """Handle a MOUSE_DOWN at widget-local ``(lx, ly)`` if it lands on this
        widget's scrollbar (``span`` overrides :meth:`scrollbar_span`): the
        arrows move ``self.top`` by one row, the trough above / below the thumb
        by a page, the thumb itself starts a drag (see :meth:`scroll_drag`).
        Returns True when the click was on the bar — the caller then skips its
        own row selection. Never fires a selection callback."""
        self._sb_drag = None
        sx, sy, sh = span if span else self.scrollbar_span()
        hit = scrollbar_hit(self.x + lx, self.y + ly, sx, sy, sh, total, visible, self.top)
        if hit is None:
            return False
        last = max(0, total - visible)
        if hit == "up":
            self.top = max(0, self.top - 1)
        elif hit == "down":
            self.top = min(last, self.top + 1)
        elif hit == "pgup":
            self.top = max(0, self.top - visible)
        elif hit == "pgdn":
            self.top = min(last, self.top + visible)
        else:
            self._sb_drag = (self.y + ly, self.top)
        return True

    def scroll_drag(self, lx, ly, total, visible, span=None):
        """Continue a thumb drag started by :meth:`scroll_click`: ``self.top``
        follows the pointer proportionally along the track. Returns True while
        a drag is in progress (the caller skips its own drag handling)."""
        if self._sb_drag is None:
            return False
        y0, top0 = self._sb_drag
        _sx, _sy, sh = span if span else self.scrollbar_span()
        track, th, _ty = scrollbar_thumb(sh, total, visible, top0)
        room = track - th
        if room <= 0 or total <= visible:
            return True
        want = top0 + (self.y + ly - y0) * (total - visible) / room
        self.top = max(0, min(total - visible, int(round(want))))
        return True

    def _sel_into_view(self, visible):
        """Pull ``self.sel`` into the ``visible`` rows from ``self.top`` after
        a scrollbar scroll, so the draw-time "chase the selection" clamp does
        not undo the scroll. Silent: no selection callback."""
        self.sel = max(self.top, min(self.sel, self.top + max(1, visible) - 1))

    def children(self):
        """Child widgets this one owns and currently shows — ``()`` for a leaf.

        A *container* (``widgets_layout.Tabs`` / ``Collapsible`` / ``SplitPane``)
        draws and routes mouse events to widgets that are **not** registered
        with ``App.add``: the app knows only the container. This hook is how the
        app still reaches them for focus: ``App._focus_ring()`` walks
        ``focus_list`` and splices each container's children (recursively) into
        the Tab/arrow cycle in the container's place.

        Return only what is *visible right now* — a closed ``Collapsible`` and
        an inactive ``Tabs`` page return nothing, which is exactly what keeps
        their controls out of the focus ring. Coordinates are absolute, like
        every other widget's.

        The base returns ``()``, so every widget that existed before this hook
        behaves exactly as it did. ``App._focus_ring()`` resolves it through the
        *class*, never the instance, because ``widgets_data.Tree`` stores a
        caller-supplied ``callable(node)`` in ``self.children``.
        """
        return ()

    # ---- spec protocol ------------------------------------------------------
    def to_spec(self):
        """This widget as a plain dict: ``{"kind": …, "name": …, **props}``.

        Every entry of ``PROPS`` is read off the instance (through
        ``PROP_ATTRS`` when the attribute is named differently), falling back
        to the declared default only when the attribute is missing entirely.
        Two prop types are special:

        * ``"widgets"`` — nested widgets are encoded recursively, so a
          container's spec carries its children's specs.
        * any value that is *callable* — serialised as ``"action:<name>"``
          when it is registered in :data:`ACTIONS`, and otherwise left out of
          the dict altogether (an anonymous callback cannot be named, and a
          spec must stay data).

        Localized strings: a prop loaded from ``"@key"`` (see
        ``_i18n_keys``) is written back as that key, and any other string
        that starts with ``@`` is escaped as ``"@@..."`` so it reloads as the
        same literal.

        The widget's theme ``part`` is written as ``"part"`` when it is set.
        """
        d = {"kind": self.kind, "name": self.name}
        keys = self._i18n_keys
        for pname, ptype, default, _doc in self.PROPS:
            if pname in keys:
                d[pname] = keys[pname]
                continue
            value = getattr(self, self.PROP_ATTRS.get(pname, pname), default)
            keep, encoded = self._spec_value(pname, ptype, value)
            if keep:
                if isinstance(encoded, str) and encoded.startswith("@"):
                    encoded = "@" + encoded
                d[pname] = encoded
        if self.part is not None and "part" not in d:
            d["part"] = self.part
        return d

    def _spec_value(self, pname, ptype, value):
        """``(include?, encoded)`` for one property. Override to encode a prop
        whose shape the generic rules do not cover (see ``Tabs.pages``)."""
        if ptype == "widgets":
            return True, _encode_widgets(value)
        # Reveal props (TextView, MarkdownView, Label): left out while off,
        # and the duration only when it was set explicitly.
        if pname == "reveal" and value is None:
            return False, None
        if pname == "link" and value is None:       # Label: left out while unset
            return False, None
        if pname == "reveal_duration" and (
                getattr(self, "reveal", None) is None
                or getattr(self, "_reveal_dur", None) is None):
            return False, None
        if callable(value):
            n = action_name(value)
            return (True, "action:" + n) if n else (False, None)
        return True, value

    @classmethod
    def from_spec(cls, d, actions=None):
        """Build a widget from a dict produced by :meth:`to_spec`.

        Dispatches on ``d["kind"]`` through :data:`REGISTRY`, so
        ``Widget.from_spec(d)`` builds whatever the spec says it is. Only keys
        the target constructor actually accepts are passed (a spec carries
        every declared prop, including inherited ones like ``frame`` that most
        constructors do not take); a constructor parameter with no default
        that the spec does not mention falls back to its declared ``PROPS``
        default. The universal state in ``SPEC_STATE`` is assigned afterwards
        for the constructors that do not take it. ``"action:<name>"`` strings
        resolve through ``actions``, and an unknown name resolves to None
        rather than raising. ``"@key"`` strings resolve through
        ``console_ui.i18n`` (``"@@x"`` is the literal ``"@x"``); the keys are
        remembered in ``_i18n_keys`` so :meth:`to_spec` writes them back.
        """
        target = REGISTRY.get(d.get("kind"), cls)
        if target is not cls:
            return target.from_spec(d, actions)
        actions = actions or {}
        decl = {p[0]: p for p in cls.PROPS}
        kw, taken = {}, set()
        import inspect
        for pname, param in inspect.signature(cls.__init__).parameters.items():
            if pname == "self" or param.kind in (param.VAR_POSITIONAL,
                                                 param.VAR_KEYWORD):
                continue
            taken.add(pname)
            p = decl.get(pname)
            if pname in d:
                kw[pname] = cls._from_spec_value(
                    pname, p[1] if p else "str", d[pname], actions)
            elif param.default is param.empty:
                kw[pname] = p[2] if p else None
        w = cls(**kw)
        for pname in cls.SPEC_STATE:
            if pname in d and pname not in taken:
                p = decl.get(pname)
                setattr(w, pname, cls._from_spec_value(
                    pname, p[1] if p else "str", d[pname], actions))
        keys = {p: d[p] for p in d
                if isinstance(d[p], str) and d[p].startswith("@") and not d[p].startswith("@@")}
        if keys:
            w._i18n_keys = keys
        return w

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        """Decode one spec entry back into a constructor argument."""
        if ptype == "widgets":
            return _decode_widgets(value, actions)
        if isinstance(value, str) and value.startswith("action:"):
            return actions.get(value[len("action:"):])
        return i18n.resolve(value)

    def draw(self, scr, t, app, focused):
        pass

    def on_key(self, key, app):
        return False

    # ---- actions (console_ui.actions) --------------------------------------
    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        _actions.collect(cls)       # note classes that declare actions
        _events.collect(cls)        # on_<message> methods listen
        _reactive.collect(cls)      # _WATCHED from watched / reactive()

    # ---- messages (console_ui.events) --------------------------------------
    def emit(self, msg, app=None, **data):
        """Send a message (a ``console_ui.events.Message`` or a message
        name plus keyword data, ``emit("selected", app, value=3)``) from
        this widget: to its own handlers, then each parent's, then the
        app's (``app``, or the current app when None). Returns the message
        (None when only a name was given and nobody listens for it)."""
        if msg.__class__ is str and msg not in _msg_live and "*" not in _msg_live:
            return None             # nobody listens: the common case, kept cheap
        return _events.emit(self, msg, app, **data)

    def on(self, name, fn):
        """Register ``fn(msg, app)`` for messages called ``name`` that reach
        this widget: its own, and on a container those of every widget
        inside it (``"*"``: every message). Returns ``fn``."""
        return _events.on(self, name, fn)

    def off(self, name, fn=None):
        """Remove a handler (all handlers of ``name`` when ``fn`` is None).
        True when something was removed."""
        return _events.off(self, name, fn)

    def notify_changed(self, attr, app=None, old=None):
        """Say that watched attribute ``attr`` changed **in place** (a set
        or a list mutated, lines edited): the watchers are called and
        ``events.Changed(self, attr, old, new)`` is emitted (``old`` None
        unless given). An assignment needs no call."""
        if _watch_on:
            _reactive.fire(self, attr, old, getattr(self, attr), app, force=True)

    def run_key_action(self, key, app=None):
        """Run the action of this widget's class that ``key`` is bound to
        (``console_ui.actions.widget_action`` methods, through the MRO).
        True when one consumed the key. A migrated ``on_key`` begins with
        ``if self.run_key_action(key, app): return True``.

        The bindings come from ``app.keymap`` (defaults, legacy settings and
        the user's overrides); with ``app`` None, or an object without a
        keymap, the defaults the class declares are used. The first key of
        a chord makes the app wait for the rest (and consumes the key)."""
        try:
            table = app.keymap._tables[self.__class__]
        except (AttributeError, KeyError, TypeError):
            table = _actions.widget_table(self.__class__, app)
        acts = table.get(key)
        if acts is None:
            return False
        for a in acts:
            en = a.enabled
            if en is not None and not en(self, app):
                continue
            if a.handler(self, app) is not False:
                return True
        return False

    @classmethod
    def key_actions(cls, app=None):
        """The actions of this widget class (a list of
        ``console_ui.actions.Action``), from ``app.actions`` when there is
        an app (which may have added some), else the declared ones."""
        reg = getattr(app, "actions", None)
        if isinstance(reg, _actions.ActionRegistry):
            return reg.for_class(cls)
        return list(_actions.class_actions(cls).values())

    def on_click(self, app, lx, ly, btn=0):
        """Mouse button pressed at widget-local ``(lx, ly)``. ``btn`` is the
        terminal's button number (0 left, 1 middle, 2 right) when the host
        forwards it; older hosts call with three arguments."""
        pass

    def context_menu(self, app, lx, ly):
        """Items for a right-click menu at widget-local ``(lx, ly)``, in the
        ``App.popup_menu`` item shape, or None for no menu (the default)."""
        return None

    def on_paste(self, text, app):
        """Bracketed-paste text delivered while this widget has focus.
        Return True when consumed; False (the default) makes the host feed
        the characters through ``on_key`` one by one."""
        return False

    def copy_text(self):
        """Text a copy command should put on the clipboard — the selection
        of a text widget — or ``""`` when there is nothing to copy."""
        return ""

    def on_release(self, app, lx, ly):
        """Left button released over (or while captured by) this widget.
        lx/ly are widget-local. Default: end a scrollbar thumb drag."""
        self._sb_drag = None

    def on_drag(self, app, lx, ly):
        """Mouse moved with the left button held, while this widget holds the
        drag capture. lx/ly are widget-local and MAY fall outside the widget's
        own bounds (the pointer can leave it mid-drag). Default: ignore — a
        drag must not re-fire on_click per motion report (that toggled every
        Checkbox/Toggle and pressed every Button swept over). Widgets with
        drag semantics (Slider, ListBox, Table, TextInput) override it."""
        pass

    def on_wheel(self, d, app):
        """Wheel scrolled over the widget. ``d`` is -1 (up) or +1 (down).
        Return True if handled. Default: ignore."""
        return False


def paint(w, scr, t, app, focused):
    """Draw ``w``, then run its ``after_draw`` hook when it has one.

    The app, the containers and ``FieldRow`` paint their widgets through
    this, so the hook fires wherever the widget is shown. ``getattr``: the
    app tolerates widgets that do not subclass ``Widget``."""
    w.draw(scr, t, app, focused)
    hook = getattr(w, "after_draw", None)
    if hook is not None:
        hook(w, scr, app, focused)


def place(wd, x, y, w, h):
    """Give ``wd`` the rect ``(x, y, w, h)`` and let it follow the move.

    Coordinates are absolute everywhere, so a widget that owns others (a
    ``Tabs`` page's widgets, a ``Collapsible`` body, a ``FieldRow`` control)
    has to take them along when it is moved. Such a class defines
    ``placed(dx, dy)`` — called here with how far the origin moved — and
    carries or re-lays out what it owns. A leaf widget defines nothing and
    is simply assigned.

    Every container that positions a child goes through this. It does not
    look at ``stretch``: deciding the size is the caller's job."""
    dx, dy = x - wd.x, y - wd.y
    wd.x, wd.y, wd.w, wd.h = x, y, w, h
    hook = getattr(type(wd), "placed", None)
    if hook is not None:
        hook(wd, dx, dy)


# ---------------------------------------------------------------------------
@register
class Label(Widget):
    kind = "label"

    PROPS = Widget.PROPS + (
        ("text", "str", "", "Caption drawn at (x, y); sets the widget's width."),
        ("role", "role", "label", "Theme role the caption is drawn in."),
        ("at", "int", 0, "Attribute bits (BOLD / UNDERLINE / REVERSE)."),
        ("markup", "bool", False, "Read inline colour tags in the text (console_ui.markup)."),
        ("reveal", "enum:none|wipe|scramble|converge|sand", None,
         "Effect the caption is revealed with after start_reveal(), or None."),
        ("reveal_duration", "int", 0.0,
         "Seconds, 0.1 to 3.0 in steps of 0.1; 0 means the effect's default."),
        ("link", "str", None,
         "Address the caption links to: the terminal makes it clickable (OSC 8)."),
    )
    PROP_ATTRS = {"text": "text_"}

    def __init__(self, x, y, text, role="label", at=0, markup=False,
                 reveal=None, reveal_duration=0.0, link=None):
        self.markup = bool(markup)
        self.text_ = text
        self._parsed = None                 # (text, spans, links) of the last parse
        #: Address the whole caption links to (``Screen.link``), or None.
        #: With ``markup``, ``[link=address]...[/link]`` links parts of it.
        self.link = link
        super().__init__(x, y, self._text_width(), 1, focusable=False)
        self.role, self.at = role, at
        # Reveal effect: same tracker and clock hook as TextView.
        self.reveal = None if reveal in (None, "none") else reveal
        self._reveal_dur = None
        if reveal_duration:
            self.reveal_duration = reveal_duration
        self._reveal_clock = time.monotonic
        self._reveal = textfx.Reveal(lambda: self._reveal_clock())
        self._reveal_live = False

    # -- reveal ------------------------------------------------------------
    @property
    def reveal_duration(self):
        """Seconds the effect runs: the set value, else the effect's default."""
        if self._reveal_dur is not None:
            return self._reveal_dur
        return reveal_default(self.reveal)

    @reveal_duration.setter
    def reveal_duration(self, value):
        self._reveal_dur = reveal_seconds(value)

    def start_reveal(self):
        """Run the reveal effect on the caption now. A no-op while ``reveal``
        is None."""
        if self.reveal is None:
            return
        self._reveal.start("label", self.reveal, self.reveal_duration)
        self._reveal_live = True
        self.invalidate()

    @property
    def animating(self):
        """True while the effect is still running."""
        if not self._reveal_live:
            return False
        if self._reveal.progress("label") is None:
            # the effect just ended: the cached cells must be redrawn plain
            self._reveal_live = False
            self.invalidate()
            return False
        return True

    @property
    def cache_draw(self):
        """The draw cache is bypassed while an effect runs: each frame is a
        new picture."""
        return not self.animating

    def _spans(self):
        """The caption as styled spans (``markup`` only), parsed once per
        text."""
        if self._parsed is None or self._parsed[0] != self.text_:
            object.__setattr__(self, "_parsed",
                               (self.text_,) + markup.parse_links(self.text_))
        return self._parsed[1]

    def _text_width(self):
        """Columns the caption occupies: the tags of a marked-up one do not
        count."""
        if self.markup:
            return markup.width(self._spans())
        return display_width(self.text_)

    def cache_rect(self):
        return self.x, self.y, self.x + self._text_width(), self.y + 1

    def draw(self, scr, t, app, focused):
        if self.markup:
            scr.text_spans(self.x, self.y, self._spans(), self.role, "winBg",
                           self.at)
        else:
            scr.text(self.x, self.y, self.text_, self.role, "winBg", self.at)
        if self._reveal_live:
            self._reveal_draw(scr)
        # hyperlinks last: a link holds only over the cells drawn before it
        if self.link:
            scr.link(self.x, self.y, self._text_width(), self.link)
        if self.markup and self._parsed[2]:
            shown = markup.plain(self._parsed[1])
            for url, a, b in self._parsed[2]:
                x = self.x + display_width(shown[:a])
                scr.link(x, self.y, display_width(shown[a:b]), url)

    def _reveal_draw(self, scr):
        """Paint the running effect over the caption ``draw`` just drew. Only
        width-1 cells are replaced, each keeping its colours and attributes,
        so wide glyphs and markup colours stay as drawn."""
        p = self._reveal.progress("label")
        if p is None:
            self._reveal_live = False
            return
        shown = markup.plain(self._spans()) if self.markup else self.text_
        if not shown.isprintable():
            return
        n = display_width(shown)
        import random
        rng = random.Random(self._reveal.seed("label"))
        effect = self.reveal
        particles = []
        if effect == "wipe":
            out = textfx.wipe(shown, p)
        elif effect == "scramble":
            out = textfx.scramble(shown, p, rng)
        else:
            fx = textfx.converge if effect == "converge" else textfx.sand
            flying = fx(shown, p, rng, n, 1, 0)
            cols, col = [], 0
            for c in shown:
                cols.append(col)
                col += display_width(c)
            particles = [(cols[x] if x < len(cols) else x, y, ch)
                         for x, y, ch in flying]
            if effect == "converge":
                out = shown if p >= 0.85 else " " * len(shown)
            else:
                hidden = {x for x, _y, _c in flying}
                out = "".join(" " if k in hidden else c
                              for k, c in enumerate(shown))
        col = 0
        for k, c in enumerate(shown):
            wd = display_width(c)
            if wd == 1 and out[k] != c:
                i = scr._i(self.x + col, self.y)
                scr.put(self.x + col, self.y, out[k], scr.fg[i], scr.bg[i], scr.at[i])
            col += wd
        for x, y, ch in particles:
            if 0 <= x < n and y == 0:
                scr.put(self.x + x, self.y, ch, self.role, "winBg", self.at)


def _not_disabled(w, app):
    """``enabled=`` predicate of the actions a disabled control ignores."""
    return not w.disabled


class _ListNav(Widget):
    """The shared ``list.*`` navigation actions of the list-like controls
    (``ListBox``, ``Table`` and so their subclasses): one action per
    ``_nav`` key, so one override (``list.down``) rebinds them all and
    ``"ListBox:list.down"`` rebinds one. A subclass implements
    ``_list_move(key, app)``: apply the ``_nav`` key ``key`` ("DOWN", "UP",
    "HOME", "END", "PGDN", "PGUP") to its selection and consume it."""

    def _list_move(self, key, app):
        raise NotImplementedError

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
    def act_list_down(self, app):
        self._list_move("DOWN", app)

    @widget_action("list.up", keys=("UP",), label="@act.list.up")
    def act_list_up(self, app):
        self._list_move("UP", app)

    @widget_action("list.home", keys=("HOME",), label="@act.list.home")
    def act_list_home(self, app):
        self._list_move("HOME", app)

    @widget_action("list.end", keys=("END",), label="@act.list.end")
    def act_list_end(self, app):
        self._list_move("END", app)

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down")
    def act_list_pgdn(self, app):
        self._list_move("PGDN", app)

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up")
    def act_list_pgup(self, app):
        self._list_move("PGUP", app)


@register
class Button(Widget):
    """Push button.

    ``style`` picks the decoration; all three activate identically:

    ==============  =========================================================
    ``"arrows"``    ``► label ◄`` while focused, two spaces each side when not
                    (the historical look; 4 columns of decoration)
    ``"brackets"``  ``[ label ]`` always; focus shows in the button colors
                    (also 4 columns)
    ``"flat"``      the label only, no decoration at all; focus is the
                    ``REVERSE`` attribute, so the button is ``len(label)``
                    wide instead of ``len(label) + 4``
    ==============  =========================================================
    """
    kind = "button"
    PART = "button"
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("label", "str", "", "Caption; '&' marks the ALT accelerator letter."),
        ("variant", "enum:default|primary|danger", "default", "Colour treatment."),
        ("on_activate", "callable", None, "on_activate(app) on Enter/Space/click."),
        ("style", "enum:arrows|brackets|flat", "arrows", "Decoration around the label."),
    )

    def __init__(self, x, y, label, variant="default", on_activate=None,
                 disabled=False, style="arrows"):
        text, hi, key = parse_hotkey(label)
        pad = 0 if style == "flat" else 4
        super().__init__(x, y, display_width(text) + pad, 1, disabled=disabled)
        # Raw label, '&' included: text_ is the stripped caption drawing uses,
        # so only this keeps the accelerator through a to_spec/from_spec trip.
        self.label = label
        self.text_, self.hi, self.hotkey = text, hi, key
        self.variant, self.on_activate = variant, on_activate
        self.style = style

    def cache_rect(self):
        return (self.x, self.y, self.x + display_width(self.text_)
                + (0 if self.style == "flat" else 4), self.y + 1)

    def draw(self, scr, t, app, focused):
        p = self._part
        at = 0
        if self.disabled:
            bg, fg = p(t, "disabledBg"), p(t, "disabledFg")
        elif focused:
            bg, fg, at = p(t, "focusBg"), p(t, "focusFg"), BOLD
        elif self.variant == "primary":
            bg, fg = p(t, "primaryBg"), p(t, "primaryFg")
        elif self.variant == "danger":
            bg, fg = p(t, "dangerBg"), p(t, "dangerFg")
        else:
            bg, fg = p(t, "bg"), p(t, "fg")
        if self.style == "flat":
            # No decoration glyphs at all: focus is carried by REVERSE, which
            # costs zero cells (density rule 5).
            if focused and not self.disabled:
                at |= REVERSE
            draw_hot(scr, self.x, self.y, self.text_, self.hi, fg, bg, at)
            return
        if self.style == "brackets":
            l, r = "[", "]"
        else:
            l, r = ("►", "◄") if focused and not self.disabled else (" ", " ")
        scr.text(self.x, self.y, l + " ", fg, bg, at)
        draw_hot(scr, self.x + 2, self.y, self.text_, self.hi, fg, bg, at)
        scr.text(self.x + 2 + display_width(self.text_), self.y, " " + r, fg, bg, at)

    def activate(self, app):
        if self.disabled:
            return
        if self.on_activate:
            self.on_activate(app)
        self.emit("activated", app)

    @widget_action("choice.press", keys=("ENTER", " "), label="@act.choice.press")
    def act_press(self, app):
        self.activate(app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        self.activate(app)


@register
class Checkbox(Widget):
    kind = "checkbox"
    PART = "checkbox"
    watched = ("checked",)
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("label", "str", "", "Caption; '&' marks the ALT accelerator letter."),
        ("checked", "bool", False, "Start ticked."),
    )

    def __init__(self, x, y, label, checked=False, disabled=False):
        text, hi, key = parse_hotkey(label)
        super().__init__(x, y, display_width(text) + 4, 1, disabled=disabled)
        # Raw label, '&' included — see Button.
        self.label = label
        self.text_, self.hi, self.checked = text, hi, checked

    def cache_rect(self):
        return self.x, self.y, self.x + 4 + display_width(self.text_), self.y + 1

    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        mk = "✗" if self.checked else " "
        if self.disabled:
            bf = lf = p(t, "disabled")
        else:
            bf = p(t, "mark") if self.checked else "textDim"    # a blank cell
            lf = p(t, "focusFg" if focused else "fg")
        br = p(t, "borderFocus" if focused else "border")
        scr.text(self.x, self.y, "[", br, bg)
        scr.put(self.x + 1, self.y, mk, bf, bg, BOLD if self.checked else 0)
        scr.text(self.x + 2, self.y, "] ", br, bg)
        draw_hot(scr, self.x + 4, self.y, self.text_, self.hi, lf, bg, BOLD if focused else 0)

    @widget_action("choice.toggle", keys=(" ", "ENTER"), label="@act.choice.toggle",
                   enabled=_not_disabled)
    def act_toggle(self, app):
        self.checked = not self.checked

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        if not self.disabled:
            self.checked = not self.checked


@register
class RadioGroup(Widget):
    kind = "radio"
    PART = "radio"
    watched = ("sel",)

    PROPS = Widget.PROPS + (
        ("options", "list[str]", (), "Option labels, one per row."),
        ("sel", "int", 0, "Index of the selected option."),
    )

    def __init__(self, x, y, options, sel=0):
        w = max((display_width(o) for o in options), default=0) + 4
        super().__init__(x, y, w, len(options))
        self.options, self.sel = options, sel

    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        for i, opt in enumerate(self.options):
            on = i == self.sel
            cur = focused and on
            mf = p(t, "mark") if on else "textDim"      # a blank cell
            lf = p(t, "focusFg" if cur else "fg")
            br = p(t, "borderFocus" if cur else "border")
            scr.text(self.x, self.y + i, "(", br, bg)
            scr.put(self.x + 1, self.y + i, "●" if on else " ", mf, bg)
            scr.text(self.x + 2, self.y + i, ") ", br, bg)
            scr.text(self.x + 4, self.y + i, opt, lf, bg, BOLD if cur else 0)

    @widget_action("choice.next", keys=("DOWN", "RIGHT"), label="@act.choice.next")
    def act_next(self, app):
        n = len(self.options)
        self.sel = (self.sel + 1) % n if n else 0

    @widget_action("choice.prev", keys=("UP", "LEFT"), label="@act.choice.prev")
    def act_prev(self, app):
        n = len(self.options)
        self.sel = (self.sel - 1) % n if n else 0

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        if 0 <= ly < len(self.options):
            self.sel = ly


@register
class Toggle(Widget):
    kind = "toggle"
    PART = "toggle"
    watched = ("on",)
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("on", "bool", False, "Start in the ON position."),
    )

    def __init__(self, x, y, on=False):
        super().__init__(x, y, 6, 1)
        self.on = on

    def cache_rect(self):
        return self.x, self.y, self.x + 6, self.y + 1

    def draw(self, scr, t, app, focused):
        p = self._part
        bg, fg = p(t, "onBg" if self.on else "offBg"), p(t, "onFg" if self.on else "offFg")
        br, around = p(t, "borderFocus" if focused else "border"), p(t, "bg")
        scr.text(self.x, self.y, "◖", br, around)
        if self.on:
            scr.text(self.x + 1, self.y, " ON", fg, bg, BOLD)
            scr.put(self.x + 4, self.y, "●", fg, bg)
        else:
            scr.put(self.x + 1, self.y, "●", fg, bg)
            scr.text(self.x + 2, self.y, "OFF", fg, bg)
        scr.text(self.x + 5, self.y, "◗", br, around)

    @widget_action("choice.toggle", keys=(" ", "ENTER"), label="@act.choice.toggle")
    def act_toggle(self, app):
        self.on = not self.on

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        self.on = not self.on


@register
class Badge(Widget):
    kind = "badge"
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("text", "str", "", "Badge caption."),
        ("role", "role", "info", "Theme role for the text (or the fill, when solid)."),
        ("solid", "bool", False, "Filled pill instead of bracketed text."),
    )
    PROP_ATTRS = {"text": "text_"}

    def __init__(self, x, y, text, role="info", solid=False):
        super().__init__(x, y, display_width(text) + 2, 1, focusable=False)
        self.text_, self.role, self.solid = text, role, solid

    def cache_rect(self):
        return self.x, self.y, self.x + display_width(self.text_) + 2, self.y + 1

    def draw(self, scr, t, app, focused):
        if self.solid:
            fill = t.get(self.role) or self.role
            if self.role == "accent":
                fg = "accentFg"
            elif fill.startswith("#") and contrast("#0a0a0c", fill) < 3.0:
                fg = "#ffffff"          # a dark fill, as light themes use
            else:
                fg = "#0a0a0c"
            scr.text(self.x, self.y, " " + self.text_ + " ", fg, self.role, BOLD)
        else:
            scr.put(self.x, self.y, "▕", self.role, "winBg")
            scr.text(self.x + 1, self.y, self.text_, self.role, "winBg")
            scr.put(self.x + 1 + display_width(self.text_), self.y, "▏", self.role, "winBg")


@register
class TextInput(Widget):
    """One-line editable field.

    ``label`` draws an inline caption at the start of the widget's own row
    (``Host ▏value…▕``) instead of costing a row above it; the editable field
    then starts ``display_width(label) + 1`` columns in and is that much
    narrower. ``label=None`` (the default) is the historical layout.

    Editing: ←/→ Home/End move the caret, ``CTRL_LEFT``/``CTRL_RIGHT`` by
    words, the ``SHIFT_`` variants extend a selection from ``sel_anchor``,
    typing replaces the selection, ``CTRL_Z``/``CTRL_Y`` undo and redo
    (consecutive single-character inserts form one step), a paste goes in
    as one step with newlines turned into spaces, and :meth:`copy_text`
    returns the selection. Scrolling, the shown slice and the caret cell are
    computed in display columns, so wide (CJK) and combining glyphs keep the
    caret and the right edge where they belong.
    """
    kind = "input"
    PART = "input"
    watched = ("value",)
    stretch = "w"
    min_wh = (2, 1)

    PROPS = Widget.PROPS + (
        ("value", "str", "", "Initial content."),
        ("placeholder", "str", "", "Muted text shown while empty and unfocused."),
        ("masked", "bool", False, "Render every character as a bullet."),
        ("label", "str", None, "Inline caption on the field's own row; None = none."),
    )

    #: Undo steps kept.
    UNDO_DEPTH = 200

    def __init__(self, x, y, w=22, value="", placeholder="", masked=False,
                 label=None):
        super().__init__(x, y, w, 1)
        self.value, self.caret = value, len(value)
        self.placeholder, self.masked = placeholder, masked
        self.label = label
        # Selection: the other end, or None. The caret is always one end.
        self.sel_anchor = None
        # on_change(value, app); the subclasses that take it set it.
        self.on_change = None
        self._undo, self._redo = [], []
        self._coalesce = False

    def _label_w(self):
        """Columns the inline label prefix occupies, including its trailing
        space. 0 when there is no label."""
        return (display_width(self.label) + 1) if self.label else 0

    def _field_x(self):
        return self.x + self._label_w()

    def _field_w(self):
        return max(2, self.w - self._label_w())

    def _inner(self):
        """Columns between the two edge glyphs."""
        return self._field_w() - 2

    def _shown(self):
        """What is drawn: bullets while masked, else the value."""
        return ("•" * len(self.value)) if self.masked else self.value

    def _start(self, shown, inner):
        """First shown column: the caret stays inside the ``inner`` window."""
        return max(0, col_of(shown, self.caret) - inner + 1)

    # -- selection / undo ----------------------------------------------------
    def selection(self):
        """``(lo, hi)`` index range of the selection, or None."""
        if self.sel_anchor is None or self.sel_anchor == self.caret:
            return None
        return min(self.sel_anchor, self.caret), max(self.sel_anchor, self.caret)

    def copy_text(self):
        r = self.selection()
        return self.value[r[0]:r[1]] if r else ""

    def _snapshot(self, coalesce=False):
        """Record the state before an edit. ``coalesce`` joins consecutive
        single-character inserts into one undo step."""
        if coalesce and self._coalesce and self._undo:
            return
        self._undo.append(self._state())
        del self._undo[:-self.UNDO_DEPTH]
        self._redo = []
        self._coalesce = coalesce

    def _state(self):
        """What one undo step brings back, for ``_restore``."""
        return self.value, self.caret

    def _restore(self, state):
        self.value, self.caret = state
        self.sel_anchor = None
        self._coalesce = False

    def undo(self):
        if not self._undo:
            return False
        self._redo.append(self._state())
        self._restore(self._undo.pop())
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append(self._state())
        self._restore(self._redo.pop())
        return True

    def _delete_selection(self):
        r = self.selection()
        if not r:
            self.sel_anchor = None
            return False
        self.value = self.value[:r[0]] + self.value[r[1]:]
        self.caret = r[0]
        self.sel_anchor = None
        return True

    def _insert(self, text):
        self.value = self.value[:self.caret] + text + self.value[self.caret:]
        self.caret += len(text)

    def _notify(self, app, before):
        if self.value != before and self.on_change:
            self.on_change(self.value, app)

    # -- draw ---------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        fx, fw = self._field_x(), self._field_w()
        p = self._part
        if self.label:
            lfg = p(t, "label")
            scr.fill(self.x, self.y, self._label_w(), 1, " ", lfg, "winBg")
            scr.text(self.x, self.y, self.label, p(t, "focus") if focused else lfg,
                     "winBg", BOLD if focused else 0,
                     clip=self._label_w() - 1, ellipsis=True)
        draw_field(scr, fx, self.y, fw, focused, t=t, part=self.part or self.PART)
        self._draw_body(scr, fx + 1, fw - 2, focused, t=t)

    def _draw_body(self, scr, x0, inner, focused, at=0, ellipsis=False, *, t=None):
        """Text, selection and caret in the ``inner`` columns from ``x0``.
        With ``ellipsis`` the tail past the window is marked ``…``. ``t`` is
        the palette for the theme part (None: the part's default roles)."""
        p = self._part
        shown = self._shown()
        start = self._start(shown, inner)
        bg = p(t, "bg")
        if not self.value and self.placeholder and not focused:
            scr.text(x0, self.y, self.placeholder, p(t, "muted"), bg,
                     clip=inner, ellipsis=True)
            return
        vis = slice_cols(shown, start, None if ellipsis else inner)
        scr.text(x0, self.y, vis, p(t, "fg"), bg, at, clip=inner,
                 ellipsis=ellipsis)
        r = self.selection()
        if r:
            c0 = max(start, col_of(shown, r[0]))
            c1 = min(start + inner, col_of(shown, r[1]))
            if c1 > c0:
                scr.text(x0 + c0 - start, self.y, slice_cols(shown, c0, c1 - c0),
                         p(t, "selFg"), p(t, "selBg"), at, clip=c1 - c0)
        if focused:
            cp = x0 + (col_of(shown, self.caret) - start)
            cch = shown[self.caret] if self.caret < len(shown) else " "
            draw_caret(scr, cp, self.y, cch, t=t, part=self.part or self.PART)

    # -- keys ---------------------------------------------------------------
    def _move(self, base):
        """New caret index for a navigation key, or None."""
        v, i = self.value, self.caret
        if base == "LEFT":
            return _step_left(v, i)
        if base == "RIGHT":
            return _step_right(v, i)
        if base == "HOME":
            return 0
        if base == "END":
            return len(v)
        if base == "CTRL_LEFT":
            return word_left(v, i)
        if base == "CTRL_RIGHT":
            return word_right(v, i)
        return None

    def _caret_to(self, base, shift):
        """Move the caret as the navigation key ``base`` says (``shift``
        extends the selection)."""
        new = self._move(base)
        if shift:
            if self.sel_anchor is None:
                self.sel_anchor = self.caret
            if self.sel_anchor == new:
                self.sel_anchor = None      # nothing is selected: no end to keep
        else:
            self.sel_anchor = None
        self.caret = new
        self._coalesce = False

    @widget_action("text.left", keys=("LEFT",), label="@act.text.left")
    def act_left(self, app):
        self._caret_to("LEFT", False)

    @widget_action("text.right", keys=("RIGHT",), label="@act.text.right")
    def act_right(self, app):
        self._caret_to("RIGHT", False)

    @widget_action("text.home", keys=("HOME",), label="@act.text.home")
    def act_home(self, app):
        self._caret_to("HOME", False)

    @widget_action("text.end", keys=("END",), label="@act.text.end")
    def act_end(self, app):
        self._caret_to("END", False)

    @widget_action("text.word_left", keys=("CTRL_LEFT",), label="@act.text.word_left")
    def act_word_left(self, app):
        self._caret_to("CTRL_LEFT", False)

    @widget_action("text.word_right", keys=("CTRL_RIGHT",), label="@act.text.word_right")
    def act_word_right(self, app):
        self._caret_to("CTRL_RIGHT", False)

    @widget_action("text.select_left", keys=("SHIFT_LEFT",),
                   label="@act.text.select_left")
    def act_select_left(self, app):
        self._caret_to("LEFT", True)

    @widget_action("text.select_right", keys=("SHIFT_RIGHT",),
                   label="@act.text.select_right")
    def act_select_right(self, app):
        self._caret_to("RIGHT", True)

    @widget_action("text.select_home", keys=("SHIFT_HOME",),
                   label="@act.text.select_home")
    def act_select_home(self, app):
        self._caret_to("HOME", True)

    @widget_action("text.select_end", keys=("SHIFT_END",),
                   label="@act.text.select_end")
    def act_select_end(self, app):
        self._caret_to("END", True)

    @widget_action("text.select_word_left",
                   keys=("CTRL_SHIFT_LEFT", "SHIFT_CTRL_LEFT"),
                   label="@act.text.select_word_left")
    def act_select_word_left(self, app):
        self._caret_to("CTRL_LEFT", True)

    @widget_action("text.select_word_right",
                   keys=("CTRL_SHIFT_RIGHT", "SHIFT_CTRL_RIGHT"),
                   label="@act.text.select_word_right")
    def act_select_word_right(self, app):
        self._caret_to("CTRL_RIGHT", True)

    @widget_action("text.undo", keys=("CTRL_Z",), label="@act.text.undo")
    def act_undo(self, app):
        self.undo()

    @widget_action("text.redo", keys=("CTRL_Y",), label="@act.text.redo")
    def act_redo(self, app):
        self.redo()

    @widget_action("text.backspace", keys=("BACKSPACE",), label="@act.text.backspace")
    def act_backspace(self, app):
        if self.selection():
            self._snapshot()
            self._delete_selection()
        elif self.caret > 0:
            self._snapshot()
            i = _step_left(self.value, self.caret)
            self.value = self.value[:i] + self.value[self.caret:]
            self.caret = i

    @widget_action("text.delete", keys=("DELETE",), label="@act.text.delete")
    def act_delete(self, app):
        if self.selection():
            self._snapshot()
            self._delete_selection()
        elif self.caret < len(self.value):
            self._snapshot()
            j = _step_right(self.value, self.caret)
            self.value = self.value[:self.caret] + self.value[j:]

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if len(key) == 1 and key.isprintable():
            if self.selection():
                self._snapshot()
                self._delete_selection()
            else:
                self._snapshot(coalesce=True)
            self._insert(key)
            return True
        return False

    def on_paste(self, text, app):
        """Insert the pasted text at the caret (replacing the selection) as
        one undo step; newlines become spaces."""
        text = clean_paste(text)
        before = self.value
        self._snapshot()
        self._delete_selection()
        self._insert(text)
        self._notify(app, before)
        return True

    def on_click(self, app, lx, ly, btn=0):
        shown = self._shown()
        start = self._start(shown, self._inner())
        self.sel_anchor = None
        self.caret = index_at_col(shown, max(0, lx - 1 - self._label_w()) + start)
        self._coalesce = False

    def on_drag(self, app, lx, ly):
        """Dragging extends a selection from the pressed cell to the caret."""
        anchor = self.caret if self.sel_anchor is None else self.sel_anchor
        self.on_click(app, lx, ly)
        self.sel_anchor = anchor if anchor != self.caret else None


@register
class Select(Widget):
    kind = "select"
    PART = "input"
    watched = ("sel",)
    stretch = "w"
    min_wh = (2, 1)

    PROPS = Widget.PROPS + (
        ("options", "list[str]", (), "Choices offered by the popup list."),
        ("sel", "int", 0, "Index of the current choice."),
    )

    def __init__(self, x, y, options, sel=0, w=22):
        super().__init__(x, y, w, 1)
        self.options, self.sel = options, sel
        self._ta = ("", 0.0)

    def _current(self):
        """The shown option: "" when ``options`` is empty; a ``sel`` left
        stale by a list replaced at runtime is clamped into range."""
        n = len(self.options)
        if not n:
            return ""
        self.sel = max(0, min(self.sel, n - 1))
        return self.options[self.sel]

    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        draw_field(scr, self.x, self.y, self.w, focused, right=False, t=t,
                   part=self.part or self.PART)
        scr.text(self.x + 1, self.y, self._current(), p(t, "fg"), bg,
                 BOLD if focused else 0, clip=self.w - 4, ellipsis=True)
        scr.text(self.x + self.w - 2, self.y, "▾", p(t, "focus" if focused else "arrow"), bg)

    def open(self, app):
        """Offer the options in a popup; nothing to offer is a no-op."""
        if not self.options:
            return
        start = self.sel if 0 <= self.sel < len(self.options) else 0
        choice = app.popup_list(self.x, self.y + 1, self.w, self.options, start)
        if choice is not None:
            self.sel = choice

    @widget_action("choice.open", keys=("ENTER", " ", "DOWN"), label="@act.choice.open")
    def act_open(self, app):
        self.open(app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if is_typeahead_key(key):
            self._ta, i = typeahead(self._ta, key, self.options, self.sel, time.monotonic())
            if i is not None:
                self.sel = i
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        self.open(app)


@register
class DatePicker(Widget):
    """A date that is typed, or picked from a calendar: a one-line text field
    with a ``▾`` that opens ``app.popup_calendar`` below it.

    ``DatePicker(x, y, w=14, date=None, out_fmt="%Y-%m-%d", on_change=None,
    fmt=None, time=None, parse=None)``

    The text is edited as in a ``TextInput``. It is read when the field is left
    or Enter is pressed, and a date is then written out in the field's form. A
    text that is no date stays as it was typed, in red, with the reason in
    ``error`` (also in the status bar and as a toast); ``date`` is None then.
    An empty field is a valid value. F4, Alt+Down and a click on ``▾`` open the
    calendar; the day picked goes into the field, and a clock that stands there
    stays.

    - ``date`` is a ``datetime.date`` or ``None``, with ``time`` a
      ``datetime.datetime`` once a clock was typed. A string is text as if it
      were typed. Read it at any time: a text that is still being edited is
      read as it stands. While the field is empty it shows how a date is typed.
    - ``out_fmt`` is one of ``"%Y-%m-%d"`` | ``"%m/%d/%Y"`` | ``"epoch"``.
    - ``.value`` returns the formatted string for the two strftime formats
      (with ``time`` and a clock, `` 14:05`` or `` 14:05:09`` behind it), or
      the int local epoch when ``out_fmt == "epoch"``: midnight, or the clock
      that was typed. When ``date`` is None it returns ``""`` for every
      ``out_fmt`` (including "epoch"), or the text that ``parse`` accepted.
    - ``.epoch(end_of_day=False)`` returns that epoch, or the local end of the
      day (midnight + 86399) when ``end_of_day`` is True. Returns None when no
      date is set.
    - ``fmt`` is the strftime pattern the date is shown and typed in. None: the
      one of the language (``fmt.date``), or ``out_fmt`` when that is
      ``"%m/%d/%Y"``. ``calendar_model.read_date`` says what is read.
    - ``time`` (``"minutes"`` or ``"seconds"``) allows a clock behind the day.
      It may be left out: the value is a plain ``date`` then.
    - ``parse(text)`` is asked about a text that is no date, at every look at
      the value, so it is quick and changes nothing. True keeps the text as it
      was typed (``"7d"``), a ``datetime.date`` is taken as if it were typed,
      anything else and a ``ValueError`` refuse.
    - ``.text`` is what stands in the field, ``.commit(app)`` reads it now.
    """
    kind = "datepicker"
    PART = "input"
    watched = ("date",)
    stretch = "w"
    min_wh = (2, 1)

    PROPS = Widget.PROPS + (
        ("date", "str", None, "datetime.date, a text as if typed, or None for an empty field."),
        ("out_fmt", "enum:%Y-%m-%d|%m/%d/%Y|epoch", "%Y-%m-%d", "How .value renders."),
        ("on_change", "callable", None, "on_change(app) after another date was typed or picked."),
        ("fmt", "str", None, "strftime pattern the date is typed in; None = the language's."),
        ("time", "enum:minutes|seconds", None, "Allow a clock behind the day; None = a day only."),
        ("parse", "callable", None, "parse(text) -> True to accept a text that is no date."),
    )

    status_role = "danger"

    def __init__(self, x, y, w=14, date=None, out_fmt="%Y-%m-%d", on_change=None,
                 fmt=None, time=None, parse=None):
        super().__init__(x, y, w, 1)
        self._input = TextInput(x, y, w=w)
        self._typed = False             # edited since it was read last
        self._holds = False             # commit() is at work: the text stays
        self._had_focus = False
        self._written = None            # the form the date was written in
        self.out_fmt, self.fmt, self.time, self.parse = out_fmt, fmt, time, parse
        self.on_change = on_change
        if isinstance(date, str):
            self.date = None
            self.text = date
        else:
            self.date = date

    # -- the date and the text ------------------------------------------------
    # The date that was read last is kept in the instance dict, where
    # ``Widget.__setattr__`` compares and announces it; the property is there
    # for a text nobody has read yet, and to write the text of a new date.
    @property
    def date(self):
        return self._read()[0] if self._typed else self.__dict__["date"]

    @date.setter
    def date(self, d):
        self.__dict__["date"] = d
        if self._holds:
            return
        self._typed, self._kept, self._error = False, "", ""
        self._write()

    def _form(self):
        if self.fmt or self.out_fmt == "%m/%d/%Y":
            return self.fmt or self.out_fmt
        return i18n.t("fmt.date")

    def _write(self):
        """Put the text of the date into the field. No undo leads behind it."""
        from .calendar_model import write_date
        d, ti = self.__dict__["date"], self._input
        self._written = self._form()
        ti.value = "" if d is None else write_date(d, self._written, self.time)
        ti.caret, ti.sel_anchor = len(ti.value), None
        ti._undo, ti._redo, ti._coalesce = [], [], False

    def _sync(self):
        """The form changed (another language): write the date again."""
        if not self._typed and self.__dict__["date"] is not None \
                and self._written != self._form():
            self._write()

    def _read(self):
        """``(date or None, the text parse accepted or "", is it valid?)``."""
        import datetime
        from .calendar_model import read_date
        text = self._input.value.strip()
        if not text:
            return None, "", True
        d = read_date(text, self._form(), self.time)
        if d is None and self.parse:
            try:
                d = self.parse(text)
            except ValueError:
                d = None
            if d and not isinstance(d, datetime.date):
                return None, text, True
        return d or None, "", bool(d)

    @property
    def text(self):
        """What stands in the field. Setting it is typing it and Enter,
        without ``on_change``."""
        self._sync()
        return self._input.value

    @text.setter
    def text(self, text):
        ti = self._input
        ti.value, ti.sel_anchor = str(text), None
        ti.caret = len(ti.value)
        ti._undo, ti._redo, ti._coalesce = [], [], False
        self._typed = True
        self.commit()

    @property
    def error(self):
        """Why the text that was read last is no date, else ``""``."""
        return self._error

    status_hint = error

    def commit(self, app=None):
        """Read the text, as leaving the field and Enter do. False when it is
        no date: it stays, and ``error`` says so."""
        if not self._typed:
            return not self._error
        before = self.__dict__["date"], self._kept
        d, kept, fine = self._read()
        if d is not None or fine and not kept:
            self._take(d)
        else:
            self._holds = True
            try:
                self.date = None
            finally:
                self._holds = False
            self._typed, self._kept = False, kept
            self._error = "" if fine else i18n.t(
                "date.wrong", form=i18n.date_letters(self._form(), self.time),
                text=self._input.value.strip())
        if self.on_change and app is not None and (d, kept) != before:
            self.on_change(app)
        return fine

    def _take(self, d):
        """Another date, by the user: Ctrl+Z leads back to the text before."""
        ti = self._input
        ti._snapshot()
        undo = ti._undo
        self.date = d
        ti._undo = undo

    # -- spec ---------------------------------------------------------------
    # ``date`` is a datetime.date, which JSON cannot carry: encode it as an
    # ISO "YYYY-MM-DD" string (None stays None), with a clock as
    # "YYYY-MM-DDThh:mm:ss"; a text that parse() accepted goes as it is.
    def _spec_value(self, pname, ptype, value):
        if pname == "date":
            return True, value.isoformat() if value is not None else self._accepted() or None
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "date":
            if isinstance(value, str) and value:
                import datetime
                try:
                    return (datetime.datetime if "T" in value else datetime.date
                            ).fromisoformat(value)
                except ValueError:
                    return value
            return value or None
        return super()._from_spec_value(pname, ptype, value, actions)

    # -- values ---------------------------------------------------------------
    def _accepted(self):
        return self._read()[1] if self._typed else self._kept

    def _clock(self, d):
        """The ``datetime`` ``d`` when its clock counts, else None."""
        import datetime
        return d if self.time and isinstance(d, datetime.datetime) else None

    def epoch(self, end_of_day=False):
        """Int local-time epoch for the selected date, DST-safe.

        Builds a ``time.struct_time`` for the date at local midnight (or the
        clock that was typed) with ``isdst = -1`` so ``time.mktime`` resolves
        the correct UTC offset for that day (mirrors the parse_day approach
        from the time-window helper, reimplemented locally — conui stays
        standalone). End-of-day adds 86399 seconds to local midnight."""
        d = self.date
        if d is None:
            return None
        at = None if end_of_day else self._clock(d)
        clock = (at.hour, at.minute, at.second) if at else (0, 0, 0)
        st = time.struct_time((d.year, d.month, d.day) + clock + (0, 0, -1))
        base = int(time.mktime(st))
        return base + 86399 if end_of_day else base

    @property
    def value(self):
        d = self.date
        if d is None:
            return self._accepted()
        if self.out_fmt == "epoch":
            return self.epoch(False)
        from .calendar_model import write_date
        return write_date(d, self.out_fmt, self.time)

    def copy_text(self):
        return self._input.copy_text()

    # -- draw -----------------------------------------------------------------
    def _place(self):
        """Put the text field where the text is: all but the ``▾`` and the
        column behind it. Returns the columns for the text."""
        ti = self._input
        ti.x, ti.y, ti.w, ti.part = self.x, self.y, max(2, self.w - 1), self.part
        return max(0, self.w - 3)

    # A form that hosts the widget asks these as it does of a TextInput.
    def _inner(self):
        return self._place()

    def _shown(self):
        return self.text

    def draw(self, scr, t, app, focused):
        if bool(focused) != self._had_focus:
            self._had_focus = bool(focused)
            if self._typed and not focused:
                # left. on_change may mount another page: not while this one
                # is drawn
                post = getattr(app, "post", None)
                if post is not None:
                    post(self._leave, app)
                else:
                    self._leave(app)
        self._sync()
        p, ti, inner = self._part, self._input, self._place()
        bg, part = p(t, "bg"), self.part or self.PART
        wrong = bool(self._error)
        draw_field(scr, self.x, self.y, self.w, focused, right=False, t=t, part=part)
        x = self.x + 1
        if not ti.value:
            hint = i18n.date_letters(self._form(), self.time)
            scr.text(x, self.y, hint, p(t, "muted"), bg, clip=inner, ellipsis=True)
            if focused and inner:
                draw_caret(scr, x, self.y, hint[:1] or " ", t=t, part=part)
        elif focused and inner:
            ti._draw_body(scr, x, inner, True, BOLD, t=t)
            if wrong and not ti.selection():
                start = ti._start(ti.value, inner)
                scr.text(x, self.y, slice_cols(ti.value, start, inner), "danger", bg, BOLD,
                         clip=inner)
                draw_caret(scr, x + col_of(ti.value, ti.caret) - start, self.y,
                           ti.value[ti.caret:ti.caret + 1] or " ", t=t, part=part)
        else:
            text = ti.value
            if self.__dict__["date"] is not None and display_width(text) > inner:
                text = text.replace(". ", ".")      # "2026. 12. 30." in 11 columns
            scr.text(x, self.y, text, "danger" if wrong else p(t, "fg"), bg, clip=inner,
                     ellipsis=True)
        scr.text(self.x + self.w - 2, self.y, "▾", p(t, "focus" if focused else "arrow"), bg)
        if wrong and self.w > 3:
            scr.put(self.x + self.w - 1, self.y, "✗", "danger", bg)

    def _leave(self, app):
        if not self.commit(app) and hasattr(app, "toast"):
            app.toast(self._error, role="danger")

    # -- keys and mouse ---------------------------------------------------------
    def open(self, app):
        """Offer the calendar. It opens on the date, or on today."""
        # Guard so headless FakeApp tests can stub popup_calendar (or omit it).
        if not hasattr(app, "popup_calendar"):
            return
        import datetime
        was = self.date
        d = app.popup_calendar(self.x, self.y + 1, was or datetime.date.today())
        if d is not None:
            at = self._clock(was)
            self._take(datetime.datetime.combine(d, at.time()) if at else d)
            if self.on_change:
                self.on_change(app)

    @widget_action("choice.open", keys=("F4", "ALT_DOWN"), label="@act.choice.calendar")
    def act_open(self, app):
        self.open(app)

    @widget_action("choice.commit", keys=("ENTER",), label="@act.choice.commit")
    def act_commit(self, app):
        self._leave(app)

    def _edit(self, change):
        """``change(text field)``; what it answers."""
        self._sync()
        self._place()
        ti = self._input
        before = ti.value
        got = change(ti)
        if ti.value != before:
            self._typed, self._error = True, ""
        return got

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return self._edit(lambda ti: ti.on_key(key, app))

    def on_paste(self, text, app):
        return self._edit(lambda ti: ti.on_paste(text, app))

    def on_click(self, app, lx, ly, btn=0):
        if lx < self.w - 2:
            self._edit(lambda ti: ti.on_click(app, lx, 0))
        elif btn in (0, None):
            self.open(app)

    def on_drag(self, app, lx, ly):
        # never the button: a drag that passes over it selects
        self._edit(lambda ti: ti.on_drag(app, min(lx, self.w - 3), 0))


@register
class ListBox(_ListNav):
    kind = "listbox"
    PART = "list"
    watched = ("sel",)
    stretch = "both"
    min_wh = (3, 3)

    PROPS = Widget.PROPS + (
        ("items", "list[str]", (), "Row labels."),
        ("sel", "int", 0, "Index of the selected row."),
        ("on_select", "callable", None, "on_select(index, app) when the selection moves."),
    )

    def __init__(self, x, y, items, sel=0, w=26, h=6, on_select=None):
        super().__init__(x, y, w, h)
        self.items, self.sel, self.top = items, sel, 0
        self.on_select = on_select
        self._ta = ("", 0.0)

    def _vis(self):
        return self.frame_inset()[3]

    def _content(self):
        """``(cx, cy, cw)`` of the item area: the frame's content rect minus
        the last column, which always belongs to the scrollbar."""
        dx, dy, cw, _ = self.frame_inset()
        return self.x + dx, self.y + dy, cw - 1

    def _ensure(self):
        """Clamp ``sel`` to the model (0 when empty) and chase ``top`` so the
        selection is visible; also pulls ``top`` back when the model shrank."""
        self.sel, self.top = _clamp_view(self.sel, self.top, len(self.items), self._vis())

    def draw(self, scr, t, app, focused):
        p = self._part
        br = p(t, "borderFocus" if focused else "border")
        lbg, lfg = p(t, "bg"), p(t, "fg")
        sbg, sfg = p(t, "selBg"), p(t, "selFg")
        self._ensure()
        cx, cy, iw = self._content()
        v = self._vis()
        n = min(v, len(self.items) - self.top)
        self.draw_frame_around(scr, cx, cy, iw, n, None, br, lbg, "single")
        for r in range(max(0, n)):
            idx = self.top + r
            if idx >= len(self.items):
                break
            on = idx == self.sel
            bg, fg = (sbg, sfg) if on else (lbg, lfg)
            scr.fill(cx, cy + r, iw, 1, " ", fg, bg)
            # clip to the inner width so long items don't bleed past the box
            scr.text(cx, cy + r, " " + str(self.items[idx]), fg, bg,
                     BOLD if on else 0, clip=iw, ellipsis=True)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(self.items), v, self.top, focused, t=t)

    def _list_move(self, key, app):
        before = self.sel
        new = _nav(key, before, len(self.items), self._vis())
        if new == before:
            return
        self.sel = new
        if self.on_select:
            self.on_select(new, app)
        if _msg_live:                   # inline fast path: nobody listens
            self.emit("selected", app, value=self.sel)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if not is_typeahead_key(key):
            return False
        self._ta, new = typeahead(self._ta, key, self.items, self.sel, time.monotonic())
        if new is not None:
            before = self.sel
            self.sel = new
            if new != before and self.on_select:
                self.on_select(new, app)
            if new != before:
                self.emit("selected", app, value=new)
        return True

    def on_click(self, app, lx, ly, btn=0):
        if self.scroll_click(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())
            return
        idx = self.top + (ly - self.frame_inset()[1])
        if 0 <= idx < len(self.items):
            before = self.sel
            self.sel = idx
            if self.sel != before and self.on_select:
                self.on_select(self.sel, app)
            if self.sel != before:
                self.emit("selected", app, value=self.sel)

    def on_drag(self, app, lx, ly):
        """Drag-select: the row under the pointer becomes the selection (or,
        after a press on the scrollbar thumb, the view follows the pointer)."""
        if self.scroll_drag(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())
            return
        self.on_click(app, lx, ly)

    def on_wheel(self, d, app):
        """Wheel moves the selection (and therefore the view, via _ensure),
        matching the pre-merge console_ui behaviour."""
        if not self.items:
            return True
        before = self.sel
        self.sel = max(0, min(len(self.items) - 1, self.sel + d))
        if self.sel != before and self.on_select:
            self.on_select(self.sel, app)
        if self.sel != before:
            self.emit("selected", app, value=self.sel)
        return True


@register
class Slider(Widget):
    kind = "slider"
    PART = "slider"
    watched = ("value",)
    stretch = "w"
    min_wh = (5, 1)
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("value", "int", 50, "Current value."),
        ("lo", "int", 0, "Lower end of the track."),
        ("hi", "int", 100, "Upper end of the track."),
        ("unit", "str", "%", "Suffix printed after the number."),
    )

    def __init__(self, x, y, value=50, lo=0, hi=100, w=28, unit="%"):
        super().__init__(x, y, w, 1)
        self.value, self.lo, self.hi, self.unit = value, lo, hi, unit

    def cache_rect(self):
        tw = self.w - 6
        end = max(self.x + self.w,
                  self.x + tw + 1 + display_width(("%3d" % self.value) + self.unit))
        return self.x, self.y, end, self.y + 1

    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        tw = self.w - 6
        span = self.hi - self.lo
        frac = 0.0 if span <= 0 else max(0.0, min(1.0, (self.value - self.lo) / span))
        knob = round(frac * (tw - 1))
        if tw > 0:
            # track left of the knob, the knob, the track right of it
            scr.text(self.x, self.y, "━" * knob, p(t, "fill"), bg, 0)
            scr.text(self.x + knob, self.y, "●", p(t, "knob"), bg, BOLD if focused else 0)
            scr.text(self.x + knob + 1, self.y, "─" * (tw - knob - 1), p(t, "trough"), bg, 0)
        scr.text(self.x + tw + 1, self.y, ("%3d" % self.value) + self.unit,
                 p(t, "focusFg" if focused else "dim"), bg, BOLD if focused else 0)

    @widget_action("choice.increase", keys=("RIGHT",), label="@act.choice.increase")
    def act_increase(self, app):
        self.value = min(self.hi, self.value + 1)

    @widget_action("choice.decrease", keys=("LEFT",), label="@act.choice.decrease")
    def act_decrease(self, app):
        self.value = max(self.lo, self.value - 1)

    @widget_action("choice.minimum", keys=("HOME",), label="@act.choice.minimum")
    def act_minimum(self, app):
        self.value = self.lo

    @widget_action("choice.maximum", keys=("END",), label="@act.choice.maximum")
    def act_maximum(self, app):
        self.value = self.hi

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        tw = self.w - 6
        if tw > 1:
            f = max(0.0, min(1.0, lx / (tw - 1)))
            self.value = round(self.lo + f * (self.hi - self.lo))

    def on_drag(self, app, lx, ly):
        """The knob follows the pointer while the button is held."""
        self.on_click(app, lx, ly)


@register
class ProgressBar(Widget):
    """Horizontal progress bar.

    ``label``
        ``"after"`` (default, the historical layout) prints the percentage in
        the six columns after the bar — the bar itself is ``w - 6`` wide.
        ``"inside"`` draws the text over the middle of the bar with the
        ``REVERSE`` attribute, which gives those six columns back to the bar.
        ``show_pct=False`` still means "no text at all" in either mode.
    ``style``
        ``"block"`` (default, the historical glyphs) fills whole cells with
        ``█`` over a ``░`` trough. ``"eighth"`` adds the partial blocks
        ``▏▎▍▌▋▊▉`` so the same width resolves eight times finer.
    ``text``
        Custom label instead of the percentage.
    """
    kind = "progress"
    PART = "progress"
    stretch = "w"
    min_wh = (5, 1)
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("value", "int", 40, "Percentage filled, 0..100."),
        ("role", "role", "accent", "Theme role of the filled part."),
        ("show_pct", "bool", True, "Draw the label at all."),
        ("label", "enum:after|inside", "after", "Label beside the bar or over it."),
        ("style", "enum:block|eighth", "block", "Whole cells, or eighth-block partials."),
        ("text", "str", None, "Custom label instead of the percentage."),
    )

    _EIGHTHS = "▏▎▍▌▋▊▉"

    def __init__(self, x, y, value=40, w=26, role="accent", show_pct=True,
                 label="after", style="block", text=None):
        super().__init__(x, y, w, 1, focusable=False)
        self.value, self.role, self.show_pct = value, role, show_pct
        self.label, self.style, self.text = label, style, text

    def _bar_w(self):
        """Columns the bar itself gets: the full width unless a label is
        printed after it."""
        if self.show_pct and self.label == "after":
            return self.w - 6
        return self.w

    def _label_text(self):
        return self.text if self.text is not None else ("%3d%%" % round(self.value))

    def cache_rect(self):
        end = self.x + self.w
        if self.show_pct and self.label == "after":
            end = max(end, self.x + self._bar_w() + 1 + display_width(self._label_text()))
        return self.x, self.y, end, self.y + 1

    def draw(self, scr, t, app, focused):
        p = self._part
        bg, trough = p(t, "bg"), p(t, "trough")
        # The constructor's default role "accent" is the part's fill; any
        # other role was given by the caller and wins.
        fill = p(t, "fill") if self.role == "accent" else self.role
        barw = self._bar_w()
        frac = max(0.0, min(1.0, self.value / 100.0))
        if self.style == "eighth":
            eighths = round(frac * barw * 8)
            full, rem = divmod(eighths, 8)
        else:
            full, rem = round(frac * barw), 0
        if barw > 0:
            # filled cells, the partial one, the trough: one row write each
            full = min(full, barw)
            part = 1 if (rem and full < barw) else 0
            scr.text(self.x, self.y, "█" * full, fill, bg, 0)
            if part:
                scr.text(self.x + full, self.y, self._EIGHTHS[rem - 1], fill, bg, 0)
            scr.text(self.x + full + part, self.y, "░" * (barw - full - part),
                     trough, bg, 0)
        if not self.show_pct:
            return
        txt = self._label_text()
        if self.label == "inside":
            # Drawn over the bar's own cells; REVERSE flips each cell's colors
            # so the text reads on both the filled and the empty part.
            tw = display_width(txt)
            tx = self.x + max(0, (barw - tw) // 2)
            for k, c in enumerate(txt):
                i = tx + k - self.x
                if not 0 <= i < barw:
                    continue
                fg = fill if i < full or (i == full and rem) else trough
                scr.put(tx + k, self.y, c, fg, bg, REVERSE)
            return
        scr.text(self.x + barw + 1, self.y, txt, p(t, "dim"), bg)


_NUMBER_RE = re.compile(r"\s*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*")
_DIGITS_RE = re.compile(r"([0-9]+)")
_PLACEHOLDERS = ("", "-", "—")


def _as_number(value):
    """``value`` as an exact number, or None when it is not a plain one."""
    import decimal
    if isinstance(value, str):
        if _NUMBER_RE.fullmatch(value):
            return decimal.Decimal(value.strip())
    elif isinstance(value, (int, float, decimal.Decimal)):
        number = decimal.Decimal(value)
        if number.is_finite():
            return number
    return None


def _natural_chunks(text):
    """``text`` split so that each run of digits compares by its value. Even
    positions are text and odd ones numbers, so two keys always compare."""
    parts = _DIGITS_RE.split(text)
    for i in range(1, len(parts), 2):
        digits = parts[i].lstrip("0")
        parts[i] = (len(digits), digits)    # by value, at any length
    return parts


def _natural_keys(values):
    """One sort key per column value. A column of numbers (blank, "-" and
    "—" cells aside, which follow them) sorts by value, signs and decimals
    included; any other column sorts as text with its digit runs by value."""
    numbers = [_as_number(v) for v in values]
    if all(n is not None or (isinstance(v, str) and v.strip() in _PLACEHOLDERS)
           for v, n in zip(values, numbers)):
        return [(0, n, "") if n is not None else (1, 0, v)
                for v, n in zip(values, numbers)]
    return [(_natural_chunks(str(v)), str(v)) for v in values]


def _default_cell_text(value):
    """Default cell renderer used when a column defines neither "fmt" nor
    "views": render None as "—" (matching the em-dash convention used by
    the header-matched view formatters) and everything else via str()."""
    return "—" if value is None else str(value)


class _SourceRows:
    """A row source (``len()`` and ``row(i)``) seen as a sequence."""

    __slots__ = ("source",)

    def __init__(self, source):
        self.source = source

    def __len__(self):
        return len(self.source)

    def __getitem__(self, i):
        return self.source.row(i)

    def __iter__(self):
        source = self.source
        return (source.row(i) for i in range(len(source)))


# class -> whether its ``_row_runs`` takes the ``plan`` argument (asked once
# per class; see ``Table.draw``)
_ROW_RUNS_PLAN = {}


def _takes_plan(fn):
    """Does ``fn`` (a ``_row_runs``) accept a sixth argument after ``self``?
    ``Table._row_runs(self, row, lay, fmts, inner, on)`` gained ``plan``; an
    override written for the five is called with the five. Anything that is
    not a plain function is taken to accept it."""
    code = getattr(fn, "__code__", None)
    if code is None:
        return True
    return code.co_argcount >= 7 or bool(code.co_flags & 0x04)     # *args


class _TableColors(object):
    """The colours of one table draw: the slots of the theme parts
    ``tableHead`` (``head*``) and ``table`` (the body part, a table's
    ``part`` when it is set), resolved once per draw so no row or cell looks
    a part up."""

    __slots__ = ("headBg", "headFg", "headSort", "headSep", "headTitle",
                 "bg", "fg", "rowBg", "altBg", "border", "borderFocus", "sep",
                 "selBg", "selFg", "dim")

    def __init__(self, t=None, part="table"):
        for slot in ("bg", "fg", "sort", "sep", "title"):
            setattr(self, "head" + slot[0].upper() + slot[1:],
                    _theme_part(t, "tableHead", slot))
        for slot in ("bg", "fg", "rowBg", "altBg", "border", "borderFocus", "sep",
                     "selBg", "selFg", "dim"):
            setattr(self, slot, _theme_part(t, part, slot))


#: The colours of a table drawn without a palette (the parts' defaults).
_TABLE_DEFAULT = _TableColors()


class _RowPlan(list):
    """``Table._row_plan``'s list, carrying the draw's ``_TableColors`` to
    ``_row_runs`` (``pc``)."""

    __slots__ = ("pc",)


@register
class Table(_ListNav):
    """Text-mode table widget.

    Each entry in ``cols`` is a dict describing one column:
        {"title": str, "w": int, ["align"]: "right", ["role"]: str|callable,
         ["fmt"]: callable(value) -> str,
         ["views"]: [(label, callable(value) -> str), ...],
         ["search"]: bool}
    sort_by() orders text naturally ("2" before "10", "idx-2" before
    "idx-10"); ``"natural": False`` on a column keeps plain character order.
    ``"search": False`` keeps a column out of the string filter (see
    ``set_filter``); every column takes part by default.
    ``rows`` may hold raw values (ints, None, ...) per cell; when a column
    defines "fmt", that callable formats the raw value for display at draw
    time, and sort_by() sorts on the raw value rather than its rendering.
    Columns without "fmt" render via _default_cell_text(value), which is
    plain str(value) except None renders as "—" instead of the literal
    text "None".

    A column may instead (or additionally) define "views": a list of
    ``(label, callable)`` pairs offering several display representations of
    the same raw value (e.g. bytes as commas / human-readable / raw). The
    active view per column index is tracked on the widget in ``view_idx``
    (default position 0) and can be cycled with the ``v`` key — see
    ``cycle_view``. When a column has "views", they take precedence over a
    plain "fmt" entry.

    Density options
    ---------------
    ``header``
        ``"row"`` (default, historical) spends a title row and a divider row
        under the top border. ``"border"`` draws the column titles **on** the
        top frame line with ``┬`` junctions between them
        (``┌ NODE ─┬ ROLE ─┬ CPU ┐``) and starts the data on the very next
        row, saving two rows. The ``▲``/``▼`` sort marker is drawn inline in
        the border title.
    ``footer``
        ``None`` (default) or a string / ``callable(table) -> str`` rendered
        on the bottom frame line — a row count, the active filter, whatever
        the page wants. With ``frame="rule"``/``"none"`` the footer claims the
        widget's last row for itself.
    ``separators``
        ``True`` (default) draws ``│`` between columns. ``False`` leaves the
        boundary cell blank; zebra striping and per-column alignment still
        separate the columns, and the layout does not move.
    ``frame``
        ``"box"`` (default) / ``"rule"`` / ``"none"``, as for every widget.

    Row sources
    -----------
    ``rows`` is a list of rows, or anything that can say how many rows there
    are and hand one over: an object with ``__len__()`` and ``row(i)``, or a
    sequence with ``__len__()`` and ``[i]``. The table reads only the rows
    it draws, so a source can stand for a query, a file or a million
    records. Two more methods are used when the source has them:

    ``sort(col, descending)``
        Called by ``sort_by`` (the ``S`` key, a click on a title). A source
        without it keeps its order and shows no sort mark.
    ``filter(query)``
        Called by ``set_filter`` with the string or callable, or None for
        "everything"; ``len()`` and ``row(i)`` then answer for the filtered
        rows. A source without it is filtered here, which reads every row.

    A source is not data: ``to_spec()`` writes ``rows`` as ``[]`` for one.
    """
    kind = "table"
    PART = "table"
    stretch = "both"

    PROPS = Widget.PROPS + (
        ("cols", "list[str]", (), "Column dicts: title/w/align/role/fmt/views."),
        ("rows", "list[str]", (), "Row sequences, one raw value per column."),
        ("header", "enum:row|border", "row", "Titles on their own row or on the top frame line."),
        ("footer", "str", None, "Bottom-line caption: str or callable(table) -> str."),
        ("separators", "bool", True, "Draw │ between the columns."),
    )

    # DataTable clips its columns to the widget interior and scrolls them
    # horizontally; a plain Table draws every column it is given.
    _clip_cols = False

    def __init__(self, x, y, cols, rows, w=44, h=8, header="row", footer=None,
                 separators=True):
        super().__init__(x, y, w, h)
        self.cols, self.rows = cols, rows
        self.sel, self.top, self.sort_col, self.sort_dir = 0, 0, -1, 1
        self.view_idx = {}
        self.header = header
        self.footer = footer
        self.separators = separators
        # Row callbacks: a plain Table has none; DataTable's constructor takes
        # them. Kept on the base so the key/mouse handlers are shared.
        self.on_select = None
        self.on_activate = None
        # Incremental filter: None, a str (case-insensitive substring over
        # the formatted cells) or callable(row) -> bool. See set_filter().
        self._filter = None
        # (column index, press x, width at press) during a header-edge drag.
        self._resize_col = None
        # What the selection marks: "row", "cell" or "column" (DataTable's
        # constructor takes it), the marked column, and on_cell(row, col, app).
        self.select = "row"
        self.sel_col = 0
        self.on_cell = None

    def _spec_value(self, pname, ptype, value):
        if pname == "rows" and not isinstance(value, (list, tuple)):
            return True, []                 # a row source is not data
        return super()._spec_value(pname, ptype, value)

    # ---- filtering -----------------------------------------------------------
    def set_filter(self, q):
        """Show only the rows that pass ``q``: a string (case-insensitive
        substring of any formatted cell), a ``callable(row) -> bool``, or
        None / ``""`` for every row. ``sel`` and ``top`` index the filtered
        view and restart at the top; ``rows`` itself is untouched."""
        if isinstance(q, str) and not q:
            q = None
        self._filter = q
        self.sel = self.top = 0
        if not isinstance(self.rows, (list, tuple)):
            ask = getattr(self.rows, "filter", None)
            if callable(ask):
                ask(q)

    @property
    def filter(self):
        return self._filter

    def _visible_rows(self):
        """The rows the widget shows, in order: ``rows`` itself when no
        filter is set (so an unfiltered table costs nothing extra). A row
        source comes back as a sequence that reads a row when indexed."""
        rows, f = self.rows, self._filter
        if not isinstance(rows, (list, tuple)):
            if callable(getattr(rows, "filter", None)):
                f = None                    # the source did the filtering
            if callable(getattr(rows, "row", None)):
                rows = _SourceRows(rows)
        if f is None:
            return rows
        if callable(f):
            return [r for r in rows if f(r)]
        q = str(f).lower()
        fmts = [(c, self._col_fmt(c)) for c, col in enumerate(self.cols)
                if col.get("search", True)]
        out = []
        for r in rows:
            for c, fmt in fmts:
                if q in str(fmt(self._cell(r, c))).lower():
                    out.append(r)
                    break
        return out

    def selected_row(self):
        """The row object under the selection, or None when the view is
        empty."""
        rows = self._visible_rows()
        return rows[self.sel] if 0 <= self.sel < len(rows) else None

    def selected_cell(self):
        """``(row index, column index)`` of the marked cell, or None when
        the view is empty. The column only moves in ``select="cell"`` and
        ``"column"``."""
        if not self.cols or not 0 <= self.sel < len(self._visible_rows()):
            return None
        return self.sel, max(0, min(self.sel_col, len(self.cols) - 1))

    def selected_value(self):
        """The raw value of the marked cell, or None when the view is empty."""
        at = self.selected_cell()
        if at is None:
            return None
        return self._cell(self._visible_rows()[at[0]], at[1])

    def copy_text(self):
        """In ``select="cell"``, the marked cell as it is shown."""
        at = self.selected_cell() if self.select == "cell" else None
        if at is None:
            return ""
        raw = self._cell(self._visible_rows()[at[0]], at[1])
        return str(self._col_fmt(at[1])(raw))

    def _cell(self, row, c):
        """The raw value of column ``c`` in ``row``: ``row[c]``. The one
        place a row is indexed (display, string filter, sort), so a subclass
        can serve a column that is not stored in the row (CheckTable's
        marks) without reshaping the caller's rows."""
        return row[c]

    def _col_fmt(self, c):
        """Resolve the effective display formatter for column index c:
        the active "views" entry if the column has one, else "fmt", else
        plain str()."""
        col = self.cols[c]
        views = col.get("views")
        if views:
            return views[self.view_idx.get(c, 0)][1]
        fmt = col.get("fmt")
        if fmt:
            return fmt
        return _default_cell_text

    def cycle_view(self, c):
        """Advance to the next display view for column c, wrapping around.
        No-op when the column has no "views"."""
        views = self.cols[c].get("views")
        if not views:
            return
        self.view_idx[c] = (self.view_idx.get(c, 0) + 1) % len(views)
        self.invalidate()               # ``view_idx`` changed in place

    def _header_title(self, c):
        """Column header text: base title, plus "·label" when a non-default
        view is active."""
        col = self.cols[c]
        title = col["title"]
        views = col.get("views")
        if views:
            vi = self.view_idx.get(c, 0)
            if vi > 0:
                title = title + "·" + views[vi][0]
        return title

    # ---- geometry -----------------------------------------------------------
    def _chrome(self):
        """``(side, top, bottom, header_rows)`` — the columns/rows this table's
        frame and header spend, for the current ``frame``/``header``/``footer``
        combination. The historical box + row-header table is ``(1, 1, 1, 2)``.

        ``header="border"`` needs a top frame line to write the titles on; with
        ``frame="none"`` there is none, so it degrades to a plain title row
        (still one row cheaper than "row", which also spends a divider)."""
        f = self.frame
        side = 1 if f == "box" else 0
        top = 0 if f == "none" else 1
        bot = 1 if (f == "box" or self.footer is not None) else 0
        hdr = 2 if self.header != "border" else (0 if top else 1)
        return side, top, bot, hdr

    def _inner(self):
        """Content width: everything except the left frame column and the
        widget's last column, which always belongs to the scrollbar."""
        return self.w - self._chrome()[0] - 1

    #: A plain ``Table`` draws every column at its declared width and can
    #: run past its right edge; a layout clips it, so the box is enough.
    min_wh = (3, 3)

    def _header_y(self):
        """Row the column titles are drawn on — the top frame line in
        ``header="border"``, else the dedicated title row."""
        _, top, _, hdr = self._chrome()
        return self.y + (top if hdr == 2 else 0)

    def _data_y(self):
        _, top, _, hdr = self._chrome()
        return self.y + top + hdr

    def _vis(self):
        """Visible data rows: the height minus the frame and header rows, so
        an overflowing table never paints over its own bottom line."""
        _, top, bot, hdr = self._chrome()
        return self.h - top - bot - hdr

    def _scroll_span(self):
        _, top, _, hdr = self._chrome()
        off = max(0, top + hdr - 1)
        return self.x + self.w - 1, self.y + off, self.h - off

    def _layout(self):
        """Columns to draw as ``(abs index, col, x offset, clipped width)``.
        A plain Table draws them all at their declared width."""
        out, xoff = [], 0
        for c, col in enumerate(self.cols):
            out.append((c, col, xoff, col["w"]))
            xoff += col["w"] + 1
        return out

    def _sep_visible(self, c, sx, inner):
        """Is the boundary cell after column ``c`` inside the widget?"""
        if c >= len(self.cols) - 1:
            return False
        return not (self._clip_cols and sx >= inner)

    def _sort_mark(self, c):
        if self.sort_col != c:
            return ""
        return " ▲" if self.sort_dir > 0 else " ▼"

    def _footer_text(self):
        f = self.footer
        if f is None:
            return ""
        if callable(f):
            try:
                f = f(self)
            except TypeError:
                f = f()
        return "" if f is None else str(f)

    def _ensure(self):
        """Clamp ``sel`` to the model (0 when empty) and chase ``top`` so the
        selection is visible; also pulls ``top`` back when the model shrank."""
        self.sel, self.top = _clamp_view(self.sel, self.top,
                                         len(self._visible_rows()), self._vis())
        self.sel_col = max(0, min(self.sel_col, len(self.cols) - 1))

    # ---- drawing ------------------------------------------------------------
    def _draw_clip_marks(self, scr, lay, inner, *, pc=None):
        """DataTable's ‹ › horizontal-scroll indicators; nothing for Table."""

    def _draw_border_header(self, scr, lay, inner, cx0, *, pc=None):
        """Column titles written onto the top frame line, ``┬`` between them.
        ``pc`` the draw's ``_TableColors`` (None: the parts' defaults)."""
        pc = pc or _TABLE_DEFAULT
        side = self._chrome()[0]
        for c, col, off, cw in lay:
            # The pad before a title separates it from the frame glyph on its
            # left (``┌ NODE`` / ``┬ ROLE``). With no left border column the
            # first title has nothing to clear, and skipping the pad lines it
            # up with its own data column.
            lead = "" if (side == 0 and off == 0) else " "
            label = "%s%s%s " % (lead, self._header_title(c), self._sort_mark(c))
            # Hard cut, no '…': a column title is a fixed label whose trailing
            # sort marker must not be traded for an ellipsis (and the existing
            # row-header rendering is byte-identical to this).
            scr.text(cx0 + off, self.y, label,
                     pc.headSort if self.sort_col == c else pc.headTitle, pc.bg,
                     BOLD, clip=cw)
            sx = off + col["w"]
            if self.separators and self._sep_visible(c, sx, inner):
                scr.put(cx0 + sx, self.y, "┬", pc.headSep, pc.bg)

    def _draw_header_row(self, scr, lay, inner, cx0, br, hdr, *, pc=None):
        pc = pc or _TABLE_DEFAULT
        hy = self._header_y()
        hbg, hfg, hsort = pc.headBg, pc.headFg, pc.headSort
        scr.fill(cx0, hy, inner, 1, " ", hfg, hbg, BOLD)
        for c, col, off, cw in lay:
            title = self._header_title(c) + self._sort_mark(c)
            scr.text(cx0 + off, hy, title,
                     hsort if self.sort_col == c else hfg, hbg, BOLD,
                     clip=cw)
            sx = off + col["w"]
            if self.separators and self._sep_visible(c, sx, inner):
                scr.put(cx0 + sx, hy, "│", pc.headSep, hbg)
        if hdr < 2:
            return
        dy = hy + 1
        if self.frame == "box":
            scr.box_divider(self.x, dy, self.w, br, pc.bg, "single")
        else:
            scr.hline(self.x, dy, self.w, "─", br, pc.bg)
        for c, col, off, cw in lay:
            sx = off + col["w"]
            if self.separators and self._sep_visible(c, sx, inner):
                scr.put(cx0 + sx, dy, "┼", pc.headSep, pc.bg)

    def _draw_footer(self, scr, br, *, pc=None):
        pc = pc or _TABLE_DEFAULT
        fy = self.y + self.h - 1
        if self.frame == "rule":
            scr.rule(self.x, fy, self.w, None, br, pc.bg, "single")
        elif self.frame == "none":
            scr.fill(self.x, fy, self.w, 1, " ", pc.dim, pc.bg)
        txt = self._footer_text()
        if txt:
            scr.text(self.x + 2, fy, " %s " % txt, pc.dim, pc.bg, 0,
                     clip=max(0, self.w - 4), ellipsis=True)

    def draw(self, scr, t, app, focused):
        # Every colour of this draw, looked up once (not per row or cell).
        pc = _TableColors(t, self.part or self.PART)
        br = pc.borderFocus if focused else pc.border
        side, top, bot, hdr = self._chrome()
        inner, cx0, lay = self._inner(), self.x + side, self._layout()
        rows = self._visible_rows()
        self._ensure()
        dy0 = self._data_y()
        nrows = min(self._vis(), len(rows) - self.top)
        # Background only where the data rows below will not paint anyway.
        self.draw_frame_around(scr, cx0, dy0, inner, nrows, None, br, pc.bg,
                               "single")
        if hdr == 0:
            self._draw_border_header(scr, lay, inner, cx0, pc=pc)
        else:
            self._draw_header_row(scr, lay, inner, cx0, br, hdr, pc=pc)
        self._draw_clip_marks(scr, lay, inner, pc=pc)
        zebra = getattr(app, "zebra", True)
        fmts = [self._col_fmt(c) for c, _col, _off, _cw in lay]
        mode = self.select
        if type(self)._row_plan is Table._row_plan:
            plan = self._row_plan(lay, inner, pc=pc)
        else:                           # an override with the old signature
            plan = self._row_plan(lay, inner)
        selbg, rowbg, altbg = pc.selBg, pc.rowBg, pc.altBg
        # A subclass that overrides _row_runs with the signature of before
        # (no ``plan``) is called as before.
        takes_plan = _ROW_RUNS_PLAN.get(type(self))
        if takes_plan is None:
            takes_plan = _ROW_RUNS_PLAN[type(self)] = _takes_plan(type(self)._row_runs)
        cached = self.row_cache and hasattr(scr, "_run_seq")
        if cached:
            old, new = self._rows_drawn, {}
            clip = scr.clip_rect
        for r in range(max(0, nrows)):
            idx = self.top + r
            if idx >= len(rows):
                break
            row = rows[idx]                 # read once: it may be fetched
            yy, on = dy0 + r, idx == self.sel and mode == "row"
            rbg = selbg if on else (altbg if (zebra and idx % 2) else rowbg)
            runs = (self._row_runs(row, lay, fmts, inner, on, plan) if takes_plan
                    else self._row_runs(row, lay, fmts, inner, on))
            if cached:
                self._draw_runs_cached(scr, cx0, yy, runs, rbg, clip, old, new)
            else:
                for x, run, fg, at in runs:
                    scr.text(cx0 + x, yy, run, fg, rbg, at)
            if mode == "column" or (mode == "cell" and idx == self.sel):
                self._draw_marked_cell(scr, cx0, yy, row, lay, fmts, pc=pc)
        if cached:
            object.__setattr__(self, "_rows_drawn", new)
        if self.footer is not None:
            self._draw_footer(scr, br, pc=pc)
        sx, sy, sh = self._scroll_span()
        draw_scrollbar(scr, sx, sy, sh, len(rows), self._vis(), self.top, focused, t=t)

    #: Keep the cells each data row drew and write them back, as slices,
    #: when the row's runs come out the same again (at any screen row, so
    #: a scroll by one row reuses all rows but one). The runs are what a
    #: row's cells are made of (formatted text, roles, attributes, the
    #: column layout), computed every frame as before, so a change of data,
    #: format, role callback, selection, scroll or width is always seen.
    #: False: every row is drawn run by run with ``text``, as before.
    row_cache = True
    _rows_drawn = {}

    def _draw_runs_cached(self, scr, cx0, yy, runs, rbg, clip, old, new):
        """Draw one data row's ``runs`` at row ``yy`` from the cells kept
        for the same runs, or with ``text`` (keeping the cells when the
        runs cover one unbroken stretch of the row, each cell once)."""
        if not clip[1] <= yy < clip[3]:
            return                          # text() would write nothing
        try:
            key = (tuple(runs), rbg, cx0, clip[0], clip[2])
            hit = old.get(key)
        except TypeError:                   # a role that cannot be hashed
            for x, run, fg, at in runs:
                scr.text(cx0 + x, yy, run, fg, rbg, at)
            return
        if hit is None:
            for x, run, fg, at in runs:
                scr.text(cx0 + x, yy, run, fg, rbg, at)
            hit = False
            a = e = None
            for x, run, _fg, _at in runs:
                s = cx0 + x
                if e is not None and s != e:
                    break                   # a gap or an overlap: not kept
                if a is None:
                    a = s
                e = s + display_width(run)
            else:
                if a is not None:
                    a, e = max(a, clip[0]), min(e, clip[2])
                    if a < e:
                        b = yy * scr.cols
                        hit = (a, e, scr.ch[b + a:b + e], scr.fg[b + a:b + e],
                               scr.bg[b + a:b + e], scr.at[b + a:b + e])
        elif hit is not False:
            a, e, chs, fgs, bgs, ats = hit
            b = yy * scr.cols
            scr._run_seq(slice(b + a, b + e), chs, fgs, bgs, ats)
        else:
            for x, run, fg, at in runs:
                scr.text(cx0 + x, yy, run, fg, rbg, at)
        new[key] = hit

    def _draw_marked_cell(self, scr, cx0, yy, row, lay, fmts, *, pc=None):
        """Draw the cell of ``row`` in the marked column selected, over what
        the row drew there; nothing when that column is scrolled away."""
        pc = pc or _TABLE_DEFAULT
        for k, (c, col, off, cw) in enumerate(lay):
            if c != self.sel_col:
                continue
            val = str(fmts[k](self._cell(row, c)))
            pad = max(0, cw - display_width(val)) if col.get("align") == "right" else 0
            scr.fill(cx0 + off, yy, cw, 1, " ", pc.selFg, pc.selBg)
            scr.text(cx0 + off + pad, yy, Screen.fit(val, cw, ellipsis=True),
                     pc.selFg, pc.selBg, BOLD)
            return

    def _row_plan(self, lay, inner, *, pc=None):
        """What ``_row_runs`` needs per visible column that does not depend
        on the row: ``(k, c, off, cw, sx, right, role, sep)``, built once
        per draw instead of once per row. ``pc`` (the draw's
        ``_TableColors``, None: the parts' defaults) rides along as the
        list's ``pc``; a column without a ``role`` takes its ``fg``."""
        pc = pc or _TABLE_DEFAULT
        fg = pc.fg
        plan = _RowPlan()
        plan.pc = pc
        for k, (c, col, off, cw) in enumerate(lay):
            sx = off + col["w"]
            plan.append((k, c, off, cw, sx, col.get("align") == "right",
                         col.get("role", fg), self._sep_visible(c, sx, inner)))
        return plan

    def _row_runs(self, row, lay, fmts, inner, on, plan=None):
        """``row`` as ``[(x, text, fg, at)]`` runs that together cover
        every cell of the row once (blank cells included), adjacent runs with
        the same fg/at merged. Replaces fill-then-text per cell: the cells are
        the same, the writes are a handful of slices per row.

        Blank filler stops at ``inner``; cell text and separators go where
        the column layout puts them, so a plain Table whose declared columns
        exceed its width still bleeds exactly as before. ``plan`` is
        ``_row_plan(lay, inner)`` when the caller has it already."""
        if plan is None:
            plan = self._row_plan(lay, inner)
        pc = getattr(plan, "pc", None) or _TABLE_DEFAULT
        rfg = pc.selFg if on else pc.fg
        sfg, sepfg = pc.selFg, pc.sep
        tat = BOLD if on else 0
        seps = self.separators and not on
        fit = Screen.fit
        # Table._cell is row[c]; a subclass may serve a column another way
        cell = None if type(self)._cell is Table._cell else self._cell
        runs = []
        pos = 0
        # The run being built (merged into while fg/at stay the same and the
        # next text starts where it ends): x, text, fg, at.
        px = pt = pf = pa = None
        for k, c, off, cw, sx, right, role, sep in plan:
            if off > pos:                   # blank up to the column
                end = off if off < inner else inner
                if end > pos:
                    if pt is not None and pf == rfg and pa == 0 and px + len(pt) == pos:
                        pt += " " * (end - pos)
                    else:
                        if pt is not None:
                            runs.append((px, pt, pf, pa))
                        px, pt, pf, pa = pos, " " * (end - pos), rfg, 0
                pos = off
            raw = row[c] if cell is None else cell(row, c)
            val = str(fmts[k](raw))
            asc = val.isascii()
            if on:
                role = sfg
            elif callable(role):
                role = role(raw, row)
            if right:
                pad = cw - (len(val) if asc else display_width(val))
                if pad > 0:                 # blank up to the right-aligned text
                    upto = off + pad
                    end = upto if upto < inner else inner
                    if end > pos:
                        if pt is not None and pf == rfg and pa == 0 and px + len(pt) == pos:
                            pt += " " * (end - pos)
                        else:
                            if pt is not None:
                                runs.append((px, pt, pf, pa))
                            px, pt, pf, pa = pos, " " * (end - pos), rfg, 0
                    if upto > pos:
                        pos = upto
            shown = val if (asc and len(val) <= cw) else fit(val, cw, True)
            if shown:
                if pt is not None and pf == role and pa == tat and px + len(pt) == pos:
                    pt += shown
                else:
                    if pt is not None:
                        runs.append((px, pt, pf, pa))
                    px, pt, pf, pa = pos, shown, role, tat
                pos += len(shown)
            upto = off + cw
            if upto > pos:                  # blank to the end of the column
                end = upto if upto < inner else inner
                if end > pos:
                    if pt is not None and pf == rfg and pa == 0 and px + len(pt) == pos:
                        pt += " " * (end - pos)
                    else:
                        if pt is not None:
                            runs.append((px, pt, pf, pa))
                        px, pt, pf, pa = pos, " " * (end - pos), rfg, 0
                pos = upto
            if seps and sep:
                if sx > pos:                # blank up to the separator
                    end = sx if sx < inner else inner
                    if end > pos:
                        if pt is not None and pf == rfg and pa == 0 and px + len(pt) == pos:
                            pt += " " * (end - pos)
                        else:
                            if pt is not None:
                                runs.append((px, pt, pf, pa))
                            px, pt, pf, pa = pos, " " * (end - pos), rfg, 0
                if pt is not None and pf == sepfg and pa == 0 and px + len(pt) == sx:
                    pt += "│"
                else:
                    if pt is not None:
                        runs.append((px, pt, pf, pa))
                    px, pt, pf, pa = sx, "│", sepfg, 0
                pos = sx + 1
        if pos < inner:
            if pt is not None and pf == rfg and pa == 0 and px + len(pt) == pos:
                pt += " " * (inner - pos)
            else:
                if pt is not None:
                    runs.append((px, pt, pf, pa))
                px, pt, pf, pa = pos, " " * (inner - pos), rfg, 0
        if pt is not None:
            runs.append((px, pt, pf, pa))
        return runs

    def sort_by(self, c):
        rows = self.rows
        ask = None
        if not isinstance(rows, list):
            ask = getattr(rows, "sort", None)
            if not callable(ask):
                return                      # a source that keeps its order
        if self.sort_col == c:
            self.sort_dir *= -1
        else:
            self.sort_col, self.sort_dir = c, 1
        rev = self.sort_dir < 0
        if ask is not None:
            ask(c, rev)
            return

        values = [self._cell(row, c) for row in self.rows]
        present = [v for v in values if v is not None]
        natural = self.cols[c].get("natural", True) if c < len(self.cols) else True
        keys = None
        if not any(isinstance(v, str) for v in present):
            try:
                sorted(present)             # dates, tuples, numbers: own order
                keys = present
            except TypeError:
                pass
        if keys is None:
            keys = (_natural_keys(present) if natural
                    else [str(v) for v in present])
        by_value = iter(keys)
        decorated = [((True, None) if v is None else (False, next(by_value)), row)
                     for v, row in zip(values, self.rows)]
        decorated.sort(key=lambda pair: pair[0], reverse=rev)
        self.rows[:] = [row for _, row in decorated]
        self.invalidate()               # ``rows`` changed in place

    def _list_move(self, key, app):
        self._select_row(app, _nav(key, self.sel, len(self._visible_rows()),
                                   self._vis()))

    @widget_action("table.activate", keys=("ENTER", " "), label="@act.table.activate")
    def act_activate(self, app):
        if not self.on_activate:
            return False
        if self._visible_rows():
            self.on_activate(self.sel, app)
            self.emit("activated", app, value=self.sel)

    @widget_action("table.view", keys=("v", "V"), label="@act.table.view")
    def act_view(self, app):
        return self._handle_view_key(app)

    @widget_action("table.sort", keys=("s", "S"), label="@act.table.sort")
    def act_sort(self, app):
        self.sort_by(self.sel_col if self.select != "row" else 0)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return False

    def _select_row(self, app, idx):
        """Move the selection to ``idx`` (None: nothing), firing ``on_select``
        when it actually changed."""
        if idx is not None:
            self._select_cell(app, idx, None)

    def _select_cell(self, app, idx, col):
        """Move the selection to row ``idx`` and column ``col`` (None: stay).
        ``on_select`` fires when the row changed; outside ``select="row"``,
        ``on_cell`` fires when either changed."""
        before = (self.sel, self.sel_col)
        if idx is not None:
            self.sel = idx
        if col is not None and self.cols:
            self.sel_col = max(0, min(len(self.cols) - 1, col))
        if self.sel != before[0] and self.on_select:
            self.on_select(self.sel, app)
        if self.sel != before[0] and _msg_live:
            self.emit("selected", app, value=self.sel)
        if (self.select != "row" and self.on_cell
                and (self.sel, self.sel_col) != before):
            self.on_cell(self.sel, self.sel_col, app)

    def _handle_view_key(self, app):
        """Shared 'v' handling for Table/DataTable: cycle the sorted
        column's view if it has one, else offer a popup of view-capable
        columns, else leave the key unconsumed."""
        if self.sort_col >= 0 and self.cols[self.sort_col].get("views"):
            self.cycle_view(self.sort_col)
            return True
        viewable = [i for i, col in enumerate(self.cols) if col.get("views")]
        if not viewable:
            return False
        if hasattr(app, "popup_list"):
            items = [
                f"{self.cols[i]['title']}: {self.cols[i]['views'][self.view_idx.get(i, 0)][0]}"
                for i in viewable
            ]
            choice = app.popup_list(self.x + 2, self.y + 2, 30, items, 0)
            if choice is not None:
                self.cycle_view(viewable[choice])
        return True

    def _row_at(self, ly):
        """Data-row index under widget-local row ``ly``, or None when that row
        is chrome (frame line, title row, divider, footer)."""
        _, top, _, hdr = self._chrome()
        r = ly - (top + hdr)
        if r < 0 or r >= self._vis():
            return None
        idx = self.top + r
        return idx if 0 <= idx < len(self._visible_rows()) else None

    def _col_at(self, lx):
        """Column index whose span contains ``lx`` (the title spans are the
        cell spans), or None."""
        side = self._chrome()[0]
        for c, col, off, cw in self._layout():
            if side + off <= lx < side + off + cw:
                return c
        return None

    def _header_edge_at(self, lx):
        """Column whose right edge (the separator cell, or the cell before
        it) is under ``lx`` on the header row, or None."""
        side = self._chrome()[0]
        for c, col, off, _cw in self._layout():
            sx = side + off + col["w"]
            if lx in (sx - 1, sx):
                return c
        return None

    def on_click(self, app, lx, ly, btn=0):
        self._resize_col = None
        rows = self._visible_rows()
        if self.scroll_click(lx, ly, len(rows), self._vis(), self._scroll_span()):
            self._sel_into_view(self._vis())
            return
        if ly == self._header_y() - self.y:
            c = self._header_edge_at(lx)
            if c is not None:
                self._resize_col = (c, lx, self.cols[c]["w"])
                return
            c = self._col_at(lx)
            if c is not None:
                self.sort_by(c)
            return
        row = self._row_at(ly)
        if row is not None:
            self._select_cell(app, row,
                              self._col_at(lx) if self.select != "row" else None)

    def on_wheel(self, d, app):
        rows = self._visible_rows()
        if not rows:
            return True
        self._select_row(app, max(0, min(len(rows) - 1, self.sel + d)))
        return True

    def on_drag(self, app, lx, ly):
        """Drag-select rows; after a press on the thumb, scroll; after a
        press on a header edge, resize that column (never below 1). Not the
        base behaviour: a header-row drag must not re-sort per motion event."""
        if self._resize_col is not None:
            c, x0, w0 = self._resize_col
            self.cols[c]["w"] = max(1, w0 + lx - x0)
            self.invalidate()           # a column dict changed in place
            return
        if self.scroll_drag(lx, ly, len(self._visible_rows()), self._vis(), self._scroll_span()):
            self._sel_into_view(self._vis())
            return
        self._select_row(app, self._row_at(ly))

    def on_release(self, app, lx, ly):
        self._resize_col = None
        self._sb_drag = None


@register
class DataTable(Table):
    """Table with vertical paging, horizontal column scrolling and optional
    selection / activation callbacks. LEFT/RIGHT shift the visible column
    window when the columns don't fit the widget width; ‹ / › markers in the
    header row show when columns are clipped on either side.

    ``select`` says what the selection marks. ``"row"`` (the default) is
    the whole row. ``"cell"`` marks one cell: LEFT/RIGHT move it along the
    row (scrolling the columns to keep it whole), a click picks the cell
    under the pointer, ``S`` sorts by its column and a copy takes its text.
    ``"column"`` marks the column on every row; UP/DOWN still scroll.
    ``selected_cell()`` is ``(row, column)``, ``selected_value()`` the raw
    value there, and ``on_cell(row, col, app)`` is called when the marked
    cell moves.

    ``rows`` may be a row source instead of a list: see ``Table``."""
    # Distinct from Table's "table" so the two can be told apart in REGISTRY
    # and in a spec file; it needs its own hint entry as well.
    kind = "datatable"
    hint = "hint.datatable"
    _clip_cols = True

    PROPS = Table.PROPS + (
        ("on_select", "callable", None, "on_select(index, app) when the row changes."),
        ("on_activate", "callable", None, "on_activate(index, app) on Enter/Space."),
        ("select", "enum:row|cell|column", "row",
         "What the selection marks: the row, one cell, or a column."),
        ("on_cell", "callable", None, "on_cell(row, col, app) when the marked cell moves."),
    )

    def __init__(self, x, y, cols, rows, w=44, h=8, on_select=None,
                 on_activate=None, header="row", footer=None, separators=True,
                 select="row", on_cell=None):
        super().__init__(x, y, cols, rows, w=w, h=h, header=header,
                         footer=footer, separators=separators)
        self.col_off = 0
        self.on_select, self.on_activate = on_select, on_activate
        self.select = select if select in ("row", "cell", "column") else "row"
        self.on_cell = on_cell

    def _col_into_view(self):
        """Scroll the columns as little as needed to show the marked one
        whole."""
        c = self.sel_col
        if c < self.col_off:
            self.col_off = c
            return
        while self.col_off < c:
            shown = {i: cw for i, _col, _off, cw in self._layout()}
            if shown.get(c) == self.cols[c]["w"]:
                break
            self.col_off += 1

    def set_data(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.sel = self.top = self.col_off = self.sel_col = 0
        self.sort_col, self.sort_dir = -1, 1
        self.view_idx = {}
        self._filter = None

    def _layout(self):
        """Visible columns from col_off as (abs index, col, x offset, clipped w)."""
        inner, xoff, out = self._inner(), 0, []
        for c in range(self.col_off, len(self.cols)):
            if xoff >= inner:
                break
            out.append((c, self.cols[c], xoff, min(self.cols[c]["w"], inner - xoff)))
            xoff += self.cols[c]["w"] + 1
        return out

    def _max_off(self):
        """Largest useful col_off; 0 when every column already fits."""
        inner = self._inner()
        for m in range(len(self.cols)):
            need = sum(col["w"] for col in self.cols[m:]) + max(0, len(self.cols) - m - 1)
            if need <= inner:
                return m
        return max(0, len(self.cols) - 1)

    def _draw_clip_marks(self, scr, lay, inner, *, pc=None):
        pc = pc or _TABLE_DEFAULT
        hy = self._header_y()
        if self.col_off > 0:
            scr.put(self.x, hy, "‹", pc.dim, pc.bg)
        if lay and (lay[-1][0] < len(self.cols) - 1 or lay[-1][3] < lay[-1][1]["w"]):
            scr.put(self.x + self.w - 1, hy, "›", pc.dim, pc.bg)

    def _col_step(self, d, app):
        """LEFT / RIGHT: move the marked cell (``select`` "cell" / "column"),
        else shift the column window; False when there is nothing to shift."""
        if self.select != "row":
            self._select_cell(app, None, self.sel_col + d)
            self._col_into_view()
            return True
        m = self._max_off()
        if m == 0:
            return False
        self.col_off = max(0, min(m, self.col_off + d))
        return True

    @widget_action("table.col_left", keys=("LEFT",), label="@act.table.col_left")
    def act_col_left(self, app):
        return self._col_step(-1, app)

    @widget_action("table.col_right", keys=("RIGHT",), label="@act.table.col_right")
    def act_col_right(self, app):
        return self._col_step(1, app)


# CheckTable check-cell values (a virtual column 0, never stored in the
# caller's rows). Ints rather than bools so that sorting the check column
# groups the rows: [-], then [ ], then [✗] (the reverse on the second S),
# with the checked rows always at one end.
_UNCHECKABLE, _UNCHECKED, _CHECKED = -1, 0, 1
_CHECK_TEXT = {_CHECKED: "[✗]", _UNCHECKED: "[ ]", _UNCHECKABLE: "[-]"}


def _check_text(v):
    return _CHECK_TEXT[v]


def _check_role(v, _row):
    return "accent" if v == _CHECKED else "textDim"


def _row_key(row):
    """CheckTable's default row identity: the row's cells. A row holding an
    unhashable cell (a list of tags, a dict) is identified by its repr."""
    key = tuple(row)
    try:
        hash(key)
    except TypeError:
        return repr(row)
    return key


@register
class CheckTable(DataTable):
    """DataTable with a check mark per row (multi-select), the table-shaped
    counterpart of ``CheckList``: the same glyphs (``[✗]`` / ``[ ]``, plain
    ``[x]`` under ``CONUI_PLAIN``), keys and method names.

    A check column is prepended automatically; callers pass their own
    ``cols`` / ``rows`` exactly as for ``DataTable`` and get those same row
    objects back from ``values()``, ``user_row()``, ``selected_row()``,
    ``to_spec()``, filter callables and ``role`` / ``key`` / ``checkable``
    callbacks: the check is a virtual column 0 that is never stored in a
    row, so only the column indices seen by ``sort_by`` / ``view_idx`` are
    shifted by one. Sorting column 0 (the S key) groups the rows by check.

    Checks follow the row objects through sorting; ``set_data()`` carries
    them over to the rows whose ``key(row)`` (default: the row's cells)
    matches a checked row, and ``keep_checks=False`` clears them. ``rows``
    is shared with the widget when it is a list and copied into one
    otherwise. ``checkable(row) -> bool`` (default: every row) is consulted
    live, at draw and check time, so a row the application locks later shows
    "[-]", refuses a check and leaves ``values()`` until it is checkable
    again (its check is suspended, not lost; ``n`` clears it like any other).

    Keys: SPACE toggle + move down, a check every checkable row the filter
    shows, n clear every check, ENTER on_activate. Clicking the check cell
    toggles. ``on_change(checked, app)`` fires after every change with the
    checked rows (``values()``), as ``CheckList`` fires with its set.
    """
    kind = "checktable"
    watched = ("checked_rows",)
    hint = "hint.checktable"

    PROPS = DataTable.PROPS + (
        ("key", "callable", None, "key(row) -> hashable row identity (default: the row's cells)."),
        ("checkable", "callable", None, "checkable(row) -> bool; uncheckable rows show [-]."),
        ("on_change", "callable", None, "on_change(checked_rows, app) after any toggle."),
    )
    PROP_ATTRS = dict(DataTable.PROP_ATTRS, cols="user_cols", key="key_fn",
                      checkable="checkable_fn")

    def __init__(self, x, y, cols, rows, w=44, h=8, on_select=None,
                 on_activate=None, header="row", footer=None, separators=True,
                 key=None, checkable=None, on_change=None):
        self.key_fn = key or _row_key
        self.checkable_fn = checkable or (lambda row: True)
        self.on_change = on_change
        # id(row) -> row for the checked rows. Holding the row pins its id,
        # so ``self._checked.get(id(row)) is row`` is an exact identity test.
        self._checked = {}
        super().__init__(x, y, [], [], w=w, h=h, on_select=on_select,
                         on_activate=on_activate, header=header,
                         footer=footer, separators=separators)
        self.set_data(cols, rows)

    # ---- data -----------------------------------------------------------
    def set_data(self, cols, rows, keep_checks=True):
        if not isinstance(rows, list):     # Table sorts in place: a list, shared
            rows = list(rows)
        # Suspended checks (rows locked meanwhile) carry over as well.
        kept = {self.key_fn(r) for r in self._checked.values()} if keep_checks else set()
        self._checked = {id(r): r for r in rows if kept and self.key_fn(r) in kept}
        check_col = {"title": "", "w": 3, "fmt": _check_text, "role": _check_role,
                     "search": False}
        super().set_data([check_col, *cols], rows)

    @property
    def user_cols(self):
        """The caller's column dicts (``cols`` without the check column)."""
        return self.cols[1:]

    def user_row(self, idx):
        """The caller's row at display index ``idx`` (``sel`` and the
        ``on_select`` / ``on_activate`` index: the filtered view)."""
        return self._visible_rows()[idx]

    def values(self):
        """The checked rows themselves, in current order."""
        return [r for r in self.rows if self._state(r) == _CHECKED]

    def _is_checked(self, row):
        return self._checked.get(id(row)) is row

    def _state(self, row):
        if not self.checkable_fn(row):
            return _UNCHECKABLE
        return _CHECKED if self._is_checked(row) else _UNCHECKED

    def _cell(self, row, c):
        return self._state(row) if c == 0 else row[c - 1]

    # ---- checking -------------------------------------------------------
    @property
    def checked_rows(self):
        """The checked rows, in current order, as a tuple (the watched
        value: ``events.Changed`` with ``attr="checked_rows"``)."""
        return tuple(self.values())

    def _fire(self, app):
        self.invalidate()               # checks live outside the attributes
        if self.on_change:
            self.on_change(self.values(), app)
        self.notify_changed("checked_rows", app)

    def _set_check(self, row, on):
        """Check or uncheck ``row``; False when nothing changed."""
        if on and not self.checkable_fn(row):
            return False
        if on == self._is_checked(row):
            return False
        if on:
            self._checked[id(row)] = row
        else:
            del self._checked[id(row)]
        self.invalidate()               # the checks changed in place
        return True

    def _check_rows(self, rows, on, app):
        changed = False
        for row in rows:
            changed |= self._set_check(row, on)
        if changed:
            self._fire(app)

    def _toggle_row(self, row, app):
        state = self._state(row)            # what the user sees: [-] is inert
        if state != _UNCHECKABLE and self._set_check(row, state != _CHECKED):
            self._fire(app)

    def toggle(self, idx, app=None):
        """Flip the check of the row at display index ``idx``."""
        rows = self._visible_rows()
        if 0 <= idx < len(rows):
            self._toggle_row(rows[idx], app)

    def check_all(self, app=None):
        """Check every checkable row the current filter shows."""
        self._check_rows(self._visible_rows(), True, app)

    def check_none(self, app=None):
        """Clear every check: shown, filtered out, suspended, or left on a
        row the application took out of ``rows``."""
        if self._checked:
            self._checked.clear()
            self.invalidate()           # the checks changed in place
            self._fire(app)

    # ---- input ----------------------------------------------------------
    @widget_action("table.toggle", keys=(" ",), label="@act.table.toggle")
    def act_toggle(self, app):
        self.toggle(self.sel, app)
        self._list_move("DOWN", app)

    @widget_action("table.activate", keys=("ENTER",), label="@act.table.activate")
    def act_activate(self, app):
        # Space belongs to table.toggle here; Enter still activates the row.
        return DataTable.act_activate(self, app)

    @widget_action("table.check_all", keys=("a", "A"), label="@act.table.check_all")
    def act_check_all(self, app):
        self.check_all(app)

    @widget_action("table.check_none", keys=("n", "N"), label="@act.table.check_none")
    def act_check_none(self, app):
        self.check_none(app)

    def on_click(self, app, lx, ly, btn=0):
        # Resolve the row before the base selects it: an on_select handler
        # may re-filter or re-sort, and the toggle belongs to the row hit.
        idx = self._row_at(ly)
        row = self._visible_rows()[idx] if idx is not None else None
        super().on_click(app, lx, ly, btn)
        # Column 0 (the checks) is in the layout only while not scrolled; the
        # row must still be in the table (on_select may have replaced it).
        if (row is not None and self._col_at(lx) == 0
                and any(r is row for r in self.rows)):
            self._toggle_row(row, app)


@register
class Panel(Widget):
    """Decorative frame with a titled top border and house left-accent."""
    kind = "panel"
    PART = "panel"
    stretch = "both"
    min_wh = (3, 3)
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("title", "str", "", "Caption on the top border."),
        ("accent", "role", "accent", "Theme role of the left accent rail."),
    )

    def __init__(self, x, y, w, h, title, accent="accent"):
        super().__init__(x, y, w, h, focusable=False)
        self.title, self.accent = title, accent
        self.panel = True

    def draw(self, scr, t, app, focused):
        p = self._part
        bg, border, title = p(t, "bg"), p(t, "border"), p(t, "title")
        # The constructor's default role "accent" is the part's rail; any
        # other role was given by the caller and wins.
        accent = p(t, "accent") if self.accent == "accent" else self.accent
        if self.frame != "box":
            # "rule": one titled rule row over the panel's own background;
            # "none": the background alone. Either way the rest of the rect
            # belongs to whatever the page lays out inside it.
            self.draw_frame(scr, self.title, accent, bg, "single", title)
            return
        scr.box(self.x, self.y, self.w, self.h, border, bg, "single")
        scr.vline(self.x, self.y + 1, self.h - 2, "│", accent, bg)
        scr.put(self.x, self.y, "┌", accent, bg)
        scr.put(self.x, self.y + self.h - 1, "└", accent, bg)
        # ┌─┤ title ├┐ : the caption sits between two brackets, one line
        # cell in from the left corner. A panel too narrow for all of it
        # clips the caption; one too narrow for any of it draws the plain box.
        tt = " " + self.title + " "
        room = self.w - 5
        if room >= 1:
            tw = min(display_width(tt), room)
            scr.put(self.x + 2, self.y, "┤", border, bg)
            scr.text(self.x + 3, self.y, tt, title, bg, BOLD,
                     clip=tw, ellipsis=True)
            scr.put(self.x + 3 + tw, self.y, "├", border, bg)


# Stdlib modules this file used to import at the top. They load on first use
# (``import console_ui`` is ~30 ms faster without them); the old attributes
# stay reachable and listed in ``dir(widgets)``.
from . import _lazy  # noqa: E402
_lazy.install(globals(), {"datetime": ("datetime", None),
                          "decimal": ("decimal", None),
                          "inspect": ("inspect", None),
                          "random": ("random", None)})

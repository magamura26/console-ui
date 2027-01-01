"""The draft of a theme, without a screen.

A :class:`Draft` holds exactly what a theme file holds: the 35 roles (always
all set), the parts the author set (sparse: a slot that is not held inherits
through ``console_ui.themes.part``), and the ``"syntax"`` object as it was
loaded (never edited). Every edit is one undo step. :meth:`Draft.rows` is what
an editor lists, :meth:`Draft.findings` judges the draft with numbers, and
:func:`save` writes it through ``themes.save_theme``.

Imports ``console_ui.themes`` and the standard library only.
"""
import copy
import os
import re
from collections import namedtuple

from console_ui import themes

#: The 35 roles in the groups an editor shows, in order. Every name of
#: ``themes.ROLE_KEYS`` is in exactly one group.
ROLE_GROUPS = (
    ("surfaces", ("desktopBg", "desktopFg", "winBg", "winBg2", "shadow")),
    ("borders and titles", ("border", "borderStrong", "borderFocus", "title",
                            "titleBarActiveFg")),
    ("text", ("text", "textDim", "textMuted", "label", "link", "disabled")),
    ("accent and selection", ("accent", "accentFg", "selBg", "selFg", "hotkey")),
    ("inputs and buttons", ("inputBg", "inputFg", "btnBg", "btnFg",
                            "btnFocusBg", "btnFocusFg")),
    ("states", ("success", "warning", "danger", "info", "secondary")),
    ("scrollbar", ("troughBg", "thumb", "thumbFocus")),
)

#: Text on a surface under this contrast is a warning.
TEXT_CONTRAST = 3.0
#: Two surfaces that should differ and are under this contrast are a warning.
SURFACE_CONTRAST = 1.15

# Role pairs that carry text: (foreground role, background role).
_TEXT_ROLE_PAIRS = (
    ("text", "winBg"), ("text", "winBg2"), ("inputFg", "inputBg"),
    ("btnFg", "btnBg"), ("btnFocusFg", "btnFocusBg"), ("selFg", "selBg"),
    ("accentFg", "accent"),
)

# Part slot pairs that carry text besides every part's fg on bg:
# (part, foreground slot, background slot).
_TEXT_SLOT_PAIRS = (
    ("dialog", "titleFg", "titleBg"),   # the dialog title on the top border
    ("window", "barFg", "barBg"),       # the active title bar of a window
)

# Surfaces that should differ: ((part, slot) or role, (part, slot) or role).
_SURFACE_PAIRS = (
    (("menubar", "bg"), "winBg"),
    (("tableHead", "bg"), ("table", "rowBg")),
    (("tableHead", "bg"), ("table", "altBg")),
)

#: The parts of a message box of one kind.
KIND_BOXES = tuple(themes.kind_part("dialog", kind) for kind in themes.KINDS)

# part -> the slots it has (from its template) and never paints, read off the
# paint code: they can be set, and no cell changes.
_NO_EFFECT = {
    "radio": ("disabled",),
    "toggle": ("fg", "focusFg", "mark", "disabled"),
    "checkList": ("match",),
    "spinBox": ("caret", "muted", "selBg", "selFg", "label"),
}
# A box of a kind is painted by dialogs.draw_message_box alone.
_NO_EFFECT.update((part, ("muted", "label", "accent", "hotkey", "divider", "listBg",
                          "selBg", "selFg")) for part in KIND_BOXES)
# A log line of one level takes fg and bg, nothing else.
_NO_EFFECT.update((themes.kind_part("log", kind), ("border", "borderFocus", "title"))
                  for kind in themes.KINDS)


def has_effect(part, slot):
    """False for a slot that ``part`` has and no paint code reads."""
    return slot not in _NO_EFFECT.get(part, ())


_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_KEY_MAX = 40
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

#: One line of the editor. ``kind`` is "role" or "part". For a role row
#: ``part`` is None and ``slot`` is the role name; ``group`` is the role group.
#: For a part row ``group`` is the part name. ``value`` is what paints (a role
#: name or "#rrggbb"), ``own`` is True when the draft holds it, ``origin`` is
#: "theme", "like" or "default" (``themes.part_origin``; "theme" for a role),
#: ``via`` the role name when ``value`` is one (else None), ``colour`` the
#: resolved "#rrggbb".
Row = namedtuple("Row", "kind group part slot value own origin via colour")


def valid_key(text):
    """True for a theme key: ``[a-z0-9][a-z0-9_-]*``, at most 40 characters."""
    return (isinstance(text, str) and len(text) <= _KEY_MAX
            and _KEY_RE.fullmatch(text) is not None)


def _hex6(value):
    value = value.lower()
    if len(value) == 4:
        value = "#" + "".join(c * 2 for c in value[1:])
    return value


def _role_value(role, value):
    """A role's colour as lower-case "#rrggbb"; ValueError with the words of
    ``themes.load_theme`` for anything else."""
    if role not in themes.ROLE_KEYS:
        raise ValueError(f"draft: theme has unknown role key(s): {role}")
    if not isinstance(value, str) or not _HEX_RE.match(value):
        raise ValueError(
            f"draft: role '{role}' has an invalid color value: {value!r} "
            "(expected '#rgb' or '#rrggbb')")
    return _hex6(value)


def _part_value(part, slot, value):
    """A part slot's value checked by ``themes.check_parts`` (a role name or
    a hex colour, hex as lower-case "#rrggbb")."""
    return themes.check_parts("draft", {part: {slot: value}})[part][slot]


def _theme_path(key):
    """The file THEMES reads for ``key``: the user's folder, else the bundled
    one; None when neither holds it."""
    user = themes.user_dir()
    for folder in ([user] if user else []) + [themes._THEME_DIR_PATH]:
        path = os.path.join(folder, key + ".json")
        if os.path.isfile(path):
            return path
    return None


class Draft:
    """A theme being edited. Attributes: ``key`` (the file name without
    ".json"), ``name`` (the display name), ``roles`` (role -> "#rrggbb", all
    35), ``parts`` (part -> slot -> value, only what the author set),
    ``syntax`` (as loaded, or None), ``source`` (the path it was read from or
    saved to, or None) and ``dirty`` (it differs from ``source``)."""

    def __init__(self, key, name, roles, parts=None, syntax=None, source=None):
        self.key = key
        self.name = name
        self.roles = {r: _hex6(roles[r]) for r in themes._ROLE_ORDER}
        self.parts = {p: dict(s) for p, s in (parts or {}).items() if s}
        self.syntax = copy.deepcopy(syntax) if syntax else None
        self.source = source
        self._undo = []
        self._redo = []
        self._clean = self._state() if source is not None else None

    # ---- making one ------------------------------------------------------
    @classmethod
    def _of_palette(cls, key, pal, source):
        return cls(key, pal.get("name", key), pal,
                   parts=getattr(pal, "parts", None),
                   syntax=getattr(pal, "syntax", None), source=source)

    @classmethod
    def from_theme(cls, key):
        """A copy of ``THEMES[key]``, with its parts and syntax."""
        return cls._of_palette(key, themes.THEMES[key], _theme_path(key))

    @classmethod
    def from_file(cls, path):
        """A draft of the theme file at ``path`` (``themes.load_theme``)."""
        path = os.path.abspath(os.fspath(path))
        key = os.path.basename(path)
        if key.lower().endswith(".json"):
            key = key[:-5]
        return cls._of_palette(key, themes.load_theme(path), path)

    @classmethod
    def new(cls, key, name, base):
        """A new theme: the roles of the theme ``base`` of THEMES, no parts,
        no syntax, no source."""
        if base not in themes.THEMES:
            raise ValueError(f"draft: no theme {base!r} to start from")
        return cls(key, name, themes.THEMES[base])

    def palette(self):
        """A new ``themes.Palette`` of the draft: "name", the roles, ``parts``
        (None when empty) and ``syntax``; ready for ``THEMES[...] =`` and
        ``themes.save_theme``."""
        pal = themes.Palette(name=self.name)
        pal.update(self.roles)
        pal.parts = copy.deepcopy(self.parts) or None
        pal.syntax = copy.deepcopy(self.syntax)
        return pal

    # ---- history ---------------------------------------------------------
    def _state(self):
        return (self.key, self.name, dict(self.roles), copy.deepcopy(self.parts))

    def _apply(self, state):
        self.key, self.name, roles, parts = state
        self.roles = dict(roles)
        self.parts = copy.deepcopy(parts)

    def _commit(self, state):
        """Make ``state`` current as one undo step; nothing when it is the
        current state. Returns True when something changed."""
        current = self._state()
        if state == current:
            return False
        self._undo.append(current)
        self._redo.clear()
        self._apply(state)
        return True

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        """Go one step back. Returns False when there is none."""
        if not self._undo:
            return False
        self._redo.append(self._state())
        self._apply(self._undo.pop())
        return True

    def redo(self):
        """Do the step undone last again. Returns False when there is none."""
        if not self._redo:
            return False
        self._undo.append(self._state())
        self._apply(self._redo.pop())
        return True

    @property
    def dirty(self):
        """True when the draft differs from the file it was read from or saved
        to; always True for a draft that has no file yet."""
        return self._clean is None or self._clean != self._state()

    def mark_saved(self, path):
        """The draft is now the file ``path``."""
        self.source = path
        self._clean = self._state()

    # ---- editing: every call one undo step --------------------------------
    def set_role(self, role, colour):
        """Set a role to a hex colour ("#rgb" is expanded, the result is
        lower-case "#rrggbb"). ValueError for a bad role or colour."""
        value = _role_value(role, colour)
        key, name, roles, parts = self._state()
        roles[role] = value
        return self._commit((key, name, roles, parts))

    def set_part(self, part, slot, value):
        """Set one slot of a part to a role name or a hex colour. ValueError
        (the words of ``themes.check_parts``) for a bad value or slot."""
        value = _part_value(part, slot, value)
        key, name, roles, parts = self._state()
        parts.setdefault(part, {})[slot] = value
        return self._commit((key, name, roles, parts))

    def clear_part(self, part, slot=None):
        """Remove one slot of a part, or the whole part (``slot`` None): it
        inherits again."""
        key, name, roles, parts = self._state()
        if part in parts:
            if slot is None:
                del parts[part]
            else:
                parts[part].pop(slot, None)
                if not parts[part]:
                    del parts[part]
        return self._commit((key, name, roles, parts))

    def clear_parts(self):
        """Remove every part: the theme is its roles alone again."""
        key, name, roles, _ = self._state()
        return self._commit((key, name, roles, {}))

    def rename(self, key=None, name=None):
        """Change the key, the display name or both (one step)."""
        k, n, roles, parts = self._state()
        if key is not None:
            k = key
        if name is not None:
            n = name
        return self._commit((k, n, roles, parts))

    # ---- reading ---------------------------------------------------------
    def _colour(self, value):
        return self.roles[value] if value in self.roles else value

    def _resolve(self, pal, ref):
        """The "#rrggbb" of a role name or of a (part, slot)."""
        if isinstance(ref, tuple):
            return self._colour(themes.part(pal, ref[0], ref[1]))
        return self.roles[ref]

    def rows(self):
        """What the editor lists: the 35 roles in :data:`ROLE_GROUPS`, then
        every slot of every part of ``themes.part_names()``. A list of
        :class:`Row`."""
        out = []
        for group, roles in ROLE_GROUPS:
            for role in roles:
                v = self.roles[role]
                out.append(Row("role", group, None, role, v, True, "theme", None, v))
        pal = self.palette()
        for part in themes.part_names():
            mine = self.parts.get(part, {})
            for slot in themes.slots_of(part):
                value, origin = themes.part_origin(pal, part, slot)
                via = value if value in themes.ROLE_KEYS else None
                out.append(Row("part", part, part, slot, value, slot in mine,
                               origin, via, self._colour(value)))
        return out

    def findings(self):
        """``list[str]`` with "ERROR: " and "WARN: " prefixes, in a stable
        order: the key and the name, text pairs under :data:`TEXT_CONTRAST`,
        surfaces under :data:`SURFACE_CONTRAST`, parts the catalogue does not
        know."""
        out = []
        if not valid_key(self.key):
            out.append(f"ERROR: the key {self.key!r} is not valid "
                       f"(expected [a-z0-9][a-z0-9_-]*, at most {_KEY_MAX} characters)")
        if not isinstance(self.name, str) or not self.name.strip():
            out.append("ERROR: the name is empty")
        out.extend(self._contrast_findings())
        out.extend(self._surface_findings())
        known = set(themes.part_names())
        for part in sorted(p for p in self.parts if p not in known):
            out.append(f"WARN: the part {part!r} is not in the catalogue; it is kept")
        return out

    def _text_pairs(self, pal):
        """``[(fg "#rrggbb", bg "#rrggbb", label), ...]`` of every pair that
        carries text."""
        pairs = []
        for fg, bg in _TEXT_ROLE_PAIRS:
            pairs.append((self.roles[fg], self.roles[bg], f"{fg} on {bg}"))
        for part, fg, bg in _TEXT_SLOT_PAIRS:
            pairs.append((self._resolve(pal, (part, fg)), self._resolve(pal, (part, bg)),
                          f"{part}.{fg} on {part}.{bg}"))
        for part in themes.part_names():
            slots = themes.slots_of(part)
            if "fg" not in slots or "bg" not in slots or not has_effect(part, "fg"):
                continue
            # The text of a box of a kind is "dim" (its "fg" paints blank
            # cells only), and its title has colours of its own.
            text = (("dim", "bg"), ("titleFg", "titleBg")) if part in KIND_BOXES else (
                ("fg", "bg"),)
            for fg, bg in text:
                pairs.append((self._resolve(pal, (part, fg)),
                              self._resolve(pal, (part, bg)),
                              f"{part}.{fg} on {part}.{bg}"))
        return pairs

    def _contrast_findings(self):
        """One warning per pair of colours under the limit, naming every place
        that paints that pair, in the order the places were first met."""
        groups = {}
        for fg, bg, label in self._text_pairs(self.palette()):
            groups.setdefault((fg, bg), []).append(label)
        out = []
        for (fg, bg), labels in groups.items():
            ratio = themes.contrast(fg, bg)
            if ratio < TEXT_CONTRAST:
                out.append(f"WARN: text {fg} on {bg} has a contrast of {ratio:.1f} "
                           f"(under {TEXT_CONTRAST:.1f}): {', '.join(labels)}")
        return out

    def _surface_findings(self):
        pal = self.palette()
        out = []
        for a, b in _SURFACE_PAIRS:
            ca, cb = self._resolve(pal, a), self._resolve(pal, b)
            ratio = themes.contrast(ca, cb)
            if ratio < SURFACE_CONTRAST:
                out.append(f"WARN: {_label(a)} {ca} and {_label(b)} {cb} do not differ: "
                           f"contrast {ratio:.2f} (under {SURFACE_CONTRAST:.2f})")
        return out


def _label(ref):
    return f"{ref[0]}.{ref[1]}" if isinstance(ref, tuple) else ref


def save(draft, folder):
    """Write ``draft`` to ``folder/<key>.json`` through ``themes.save_theme``
    and return the path. Refuses (ValueError listing the errors) while
    ``draft.findings()`` has an ERROR. Sets ``source`` and clears ``dirty``.
    Asks nothing and registers nothing."""
    errors = [f for f in draft.findings() if f.startswith("ERROR: ")]
    if errors:
        raise ValueError("draft not saved: " + "; ".join(errors))
    path = os.path.join(os.fspath(folder), draft.key + ".json")
    themes.save_theme(path, draft.palette())
    draft.mark_saved(path)
    return path

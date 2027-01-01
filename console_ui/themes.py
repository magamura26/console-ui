"""
themes.py — color palette loader (ANSI truecolor). Each theme maps semantic
role names to hex color strings. The cell buffer stores role names, so
switching theme is just a palette swap + repaint. Mirrors the HTML design
system themes.

Themes live as JSON files under ``themes/<key>.json`` (one file per theme,
key = filename stem). Each file must contain ``name`` plus exactly the 35
color roles in ROLE_KEYS, with values in ``#rgb`` or ``#rrggbb`` hex form.
The user's themes directory (:func:`user_dir`: env var CONUI_THEMES_DIR, else
the folder ``themes`` beside the config file) is scanned after the bundled
set when it exists — matching stems override the bundled theme.
:func:`save_theme` writes a theme file; :func:`refresh` lists both folders
again.

Two optional objects may follow the roles, neither of them a palette key:
``"syntax"`` (see ``console_ui.syntax.theme``) and ``"parts"``, the colours
of one kind of screen piece (the menu bar, a dialog, a table head) that
differ from the roles. :data:`PARTS` is the catalogue of the pieces, their
slots and the role each slot paints with when a theme says nothing;
:func:`part` answers which colour paints a slot.
"""
import os
import re
from collections.abc import MutableMapping

from . import _lazy

# 35 semantic color roles every theme must define, plus "name".
ROLE_KEYS = frozenset([
    "desktopBg", "desktopFg", "winBg", "winBg2",
    "border", "borderStrong", "borderFocus", "title", "titleBarActiveFg",
    "text", "textDim", "textMuted", "label",
    "accent", "accentFg", "link",
    "selBg", "selFg", "disabled", "shadow",
    "inputBg", "inputFg",
    "btnBg", "btnFg", "btnFocusBg", "btnFocusFg",
    "success", "warning", "danger", "info", "secondary",
    "troughBg", "thumb", "thumbFocus", "hotkey",
])

# The roles in the order every bundled theme file writes them (after "name");
# dump_theme writes them in this order.
_ROLE_ORDER = (
    "desktopBg", "desktopFg", "winBg", "winBg2",
    "border", "borderStrong", "borderFocus", "title", "titleBarActiveFg",
    "text", "textDim", "textMuted", "label",
    "accent", "accentFg", "link",
    "selBg", "selFg", "disabled", "shadow",
    "inputBg", "inputFg",
    "btnBg", "btnFg", "btnFocusBg", "btnFocusFg",
    "success", "warning", "danger", "info", "secondary",
    "troughBg", "thumb", "thumbFocus", "hotkey",
)

_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# The name of a slot, and of a part: one name, or two with a dot between them
# ("dialog.danger").
_NAME_RE = re.compile(r"^[a-z][A-Za-z0-9]*$")
_PART_NAME_RE = re.compile(r"^[a-z][A-Za-z0-9]*(\.[a-z][A-Za-z0-9]*)?$")

# ---- parts -----------------------------------------------------------------
#: The catalogue of theme parts: part name -> {slot: default role}. A slot's
#: default is exactly the role its paint site used before parts existed, so a
#: theme without ``"parts"`` paints every cell as it did. A theme file's
#: ``"parts"`` object sets some slots of some parts (a role name or a hex
#: colour); :func:`part` resolves the rest. A default is a name of
#: ``ROLE_KEYS``, or a hex colour where the paint site had one
#: (``button.dangerFg``). The desktop has no part: ``desktopBg`` /
#: ``desktopFg`` are its own. A colour that an application passes (a toast's
#: role outside :data:`KINDS`, a table column's ``role``) has no slot either:
#: it keeps its role in every part.
#:
#: A part named in ``_TEMPLATES`` is written with its difference only: it has
#: every slot of its template too, filled in below the table.
PARTS = {
    # -- the framework's chrome --------------------------------------------
    # The menu bar on row 0 (App._draw_menubar, _draw_bar_overlay,
    # _draw_menu_labels, _draw_fps) and the one-row chrome (App._draw_one_row).
    "menubar": {
        "bg": "winBg2",         # the row and every text on it
        "fg": "text",           # the menu labels
        "selBg": "selBg",       # the label of the open menu
        "selFg": "selFg",
        "muted": "textMuted",   # size, frame rate and key legend
        "hint": "textDim",      # the flash message in the one-row chrome
    },
    # An open dropdown of the menu bar (App._menu_loop) and App.popup_list.
    "menu": {
        "bg": "winBg2",
        "fg": "text",
        "border": "accent",     # the box and its scroll arrows
        "divider": "accent",    # a separator item, in the frame's color
        "selBg": "selBg",
        "selFg": "selFg",
        "disabled": "disabled",
        "muted": "textMuted",   # an item's key hint
    },
    # The two-row chrome's status bar on the last row (App._draw_status).
    "statusbar": {
        "bg": "winBg2",
        "fg": "label",          # the blank row
        "accent": "accent",     # the focused widget's kind
        "hint": "textDim",      # the flash message
        "muted": "textMuted",   # the key legend
    },
    # The chrome="hotkeys" key row (dialogs.HotkeyBar).
    "hotkeybar": {
        "bg": "winBg2",
        "fg": "text",           # the labels
        "key": "hotkey",        # the key names
    },
    # The modal dialogs of console_ui.dialogs: the frame (_frame, _hint),
    # the interiors of input_box, buttons_box, choose, the file dialog, the
    # command palette, help_popup and the key bindings dialog. Their buttons
    # are the part "button"; the lists and fields inside them keep their own.
    "dialog": {
        "bg": "winBg",
        "fg": "text",
        "border": "accent",     # the frame and the line of the title
        "titleBg": "accent",    # the title on the top border
        "titleFg": "titleBarActiveFg",
        "dim": "textDim",       # a prompt, the lines of a message
        "muted": "textMuted",   # the hint row, a path, a footer
        "label": "label",       # a field label
        "accent": "accent",     # a group heading, the key capture prompt
        "hotkey": "hotkey",     # the keys of the key bindings dialog
        "divider": "accent",    # a divider row, in the frame's color
        "listBg": "winBg2",     # the list that fills choose
        "selBg": "selBg",
        "selFg": "selFg",
        "icon": "info",         # the icon of a buttons_box without a kind
    },
    # A message box of one kind (dialogs.buttons_box with a role of KINDS,
    # App.message_box; confirm is a warning). It paints bg, border, titleBg,
    # titleFg, dim (the lines), icon and fg (blank cells); the other slots of
    # its template have no effect there.
    "dialog.info": {},
    "dialog.success": {"icon": "success"},
    "dialog.warning": {"icon": "warning"},
    "dialog.danger": {"icon": "danger"},
    # The hover tooltip (App._draw_tooltip).
    "tooltip": {
        "bg": "winBg2",
        "fg": "text",
        "border": "border",
    },
    # A toast (dialogs.draw_toast). One with a role outside KINDS takes the
    # bg here and keeps its role for frame, icon and text.
    "toast": {
        "bg": "winBg2",
        "border": "info",       # the frame
        "icon": "info",
        "fg": "info",           # the text
    },
    "toast.info": {},
    "toast.success": {"border": "success", "icon": "success", "fg": "success"},
    "toast.warning": {"border": "warning", "icon": "warning", "fg": "warning"},
    "toast.danger": {"border": "danger", "icon": "danger", "fg": "danger"},
    # widgets_overlay.LoadingOverlay: its box over the dimmed page.
    "loading": {
        "bg": "winBg2",
        "fg": "text",           # the message
        "border": "border",
        "accent": "accent",     # the spinner and the bar
        "dim": "textDim",       # the percentage and the cancel hint
    },
    # A window of widgets_window.Desk (_draw_window, _draw_title).
    "window": {
        "bg": "winBg",
        "fg": "text",           # a window without a box
        "border": "border",
        "borderFocus": "borderFocus",   # the active window
        "title": "title",       # the title of the active window
        "titleDim": "textDim",  # the title of every other window
        "barBg": "accent",      # frame="classic": the active title bar
        "barFg": "accentFg",
        "barDimBg": "winBg2",   # frame="classic": the other title bars
    },
    # The task bar of widgets_window.Desk (_taskbar).
    "taskbar": {
        "bg": "winBg2",
        "fg": "textDim",        # the blank row
        "accent": "accent",     # the window menu mark
        "item": "text",         # a window that is open
        "muted": "textMuted",   # a hidden window, the hint
        "active": "accent",     # the active window, desk not focused
        "activeBg": "winBg",
        "selBg": "selBg",       # the active window, desk focused
        "selFg": "selFg",
    },
    # -- widgets --------------------------------------------------------------
    # Widget.draw_frame's defaults (a framed Flex or Grid, a Wizard) and Panel.
    "panel": {
        "bg": "winBg",
        "border": "border",
        "title": "title",
        "accent": "accent",     # Panel's left rail
    },
    # The column titles of Table, DataTable, CheckTable and TreeTable.
    "tableHead": {
        "bg": "winBg",          # the title row
        "fg": "label",
        "sort": "accent",       # the sorted column
        "sep": "border",        # separators of the title row and the divider
        "title": "title",       # titles written on the frame (header="border")
    },
    # The body of Table, DataTable, CheckTable and TreeTable.
    "table": {
        "bg": "winBg2",         # frame, empty rows, footer, TreeTable rows
        "fg": "text",
        "rowBg": "winBg",       # a row; every row while zebra is off
        "altBg": "winBg2",      # every second row while zebra is on
        "border": "border",
        "borderFocus": "accent",
        "sep": "border",        # column separators of a row
        "selBg": "selBg",
        "selFg": "selFg",
        "dim": "textDim",       # footer text, DataTable's scroll marks
    },
    # ListBox and HListBox.
    "list": {
        "bg": "winBg2",
        "fg": "text",
        "border": "border",
        "borderFocus": "accent",
        "selBg": "selBg",
        "selFg": "selFg",
        "match": "hotkey",      # HListBox's highlighted text
    },
    # widgets_input.CheckList; border is also the "[ ]" of a row.
    "checkList": {
        "mark": "accent",       # the mark of a checked row, not the selected one
    },
    # widgets_data.Tree.
    "tree": {
        "bg": "winBg2",
        "fg": "text",
        "border": "border",
        "borderFocus": "accent",
        "selBg": "selBg",
        "selFg": "selFg",
    },
    # widgets_data.PropertyGrid; a value being edited is the part "input".
    "propertyGrid": {
        "bg": "winBg2",
        "fg": "text",           # the values
        "key": "label",         # the keys
        "border": "border",
        "borderFocus": "accent",
        "selBg": "selBg",
        "selFg": "selFg",
    },
    # widgets_layout.Tabs.
    "tabs": {
        "bg": "winBg",
        "border": "border",
        "borderFocus": "borderFocus",
        "title": "title",       # the open tab
        "dim": "textDim",       # the other tabs
        "focusBg": "btnFocusBg",    # the open tab while Tabs has the focus
        "focusFg": "btnFocusFg",
    },
    # One-row fields: draw_field, draw_caret, TextInput, Select.
    "input": {
        "bg": "inputBg",
        "fg": "inputFg",
        "border": "border",     # the edges
        "focus": "accent",      # edges, label and arrow of a focused field
        "caret": "accent",
        "muted": "textMuted",   # the placeholder
        "selBg": "selBg",       # selected text
        "selFg": "selFg",
        "label": "label",       # TextInput's label
        "arrow": "textDim",     # Select's arrow
    },
    # widgets_input.SpinBox: bg, fg, border, focus and arrow.
    "spinBox": {},
    # Button, and the button row of the dialogs (dialogs._draw_buttons).
    "button": {
        "bg": "btnBg",
        "fg": "btnFg",
        "focusBg": "btnFocusBg",
        "focusFg": "btnFocusFg",
        "primaryBg": "accent",  # variant="primary"
        "primaryFg": "accentFg",
        "dangerBg": "danger",   # variant="danger"
        "dangerFg": "#ffffff",
        "disabledBg": "winBg2",
        "disabledFg": "disabled",
    },
    # The template of checkbox, radio and toggle; no widget paints with it.
    "choice": {
        "bg": "winBg",          # behind brackets, mark and label
        "fg": "text",           # the label
        "focusFg": "accent",    # the label while focused
        "border": "border",     # the brackets
        "borderFocus": "accent",
        "mark": "accent",       # the mark of a chosen entry
        "disabled": "disabled",     # mark and label while disabled
    },
    # Checkbox and RadioGroup (which has no disabled state).
    "checkbox": {},
    "radio": {},
    # Toggle: bg, border and borderFocus paint its round ends; fg, focusFg,
    # mark and disabled have no effect.
    "toggle": {
        "onBg": "accent",       # the inside while on
        "onFg": "accentFg",
        "offBg": "troughBg",    # the inside while off
        "offFg": "textMuted",
    },
    # widgets_layout.Segmented.
    "segmented": {
        "bg": "winBg",
        "border": "border",     # brackets and separators
        "borderFocus": "borderFocus",
        "dim": "textDim",       # the segments that are not selected
        "selBg": "selBg",       # the selected segment
        "selFg": "selFg",
        "focusBg": "btnFocusBg",    # the selected segment while focused
        "focusFg": "btnFocusFg",
        "disabled": "disabled",
    },
    # Slider.
    "slider": {
        "bg": "winBg",
        "fill": "accent",       # the track left of the knob
        "knob": "accent",
        "trough": "border",     # the track right of the knob
        "dim": "textDim",       # the number
        "focusFg": "accent",    # the number while focused
    },
    # widgets_wizard.Stepper.
    "stepper": {
        "bg": "winBg",
        "dim": "textDim",       # the steps to come, the separators
        "done": "success",
        "activeBg": "accent",   # the current step
        "activeFg": "accentFg",
    },
    # draw_scrollbar.
    "scrollbar": {
        "bg": "troughBg",
        "arrow": "textDim",
        "track": "thumb",       # the trough's dots
        "thumb": "thumb",
        "thumbFocus": "thumbFocus",
    },
    # ProgressBar.
    "progress": {
        "bg": "winBg",
        "fill": "accent",       # the filled part when no role is given
        "trough": "border",     # the empty part
        "dim": "textDim",       # the percentage
    },
    # forms.StatusLog and LogPanel.
    "log": {
        "bg": "winBg2",
        "fg": "text",           # a line without a known level
        "border": "border",
        "borderFocus": "accent",
        "title": "title",
    },
    # A line of one level: fg its text, bg the whole row. The other slots of
    # the template have no effect here.
    "log.info": {"fg": "textDim"},
    "log.success": {"fg": "success"},
    "log.warning": {"fg": "warning"},
    "log.danger": {"fg": "danger"},
    # widgets_view.FileViewer.
    "viewer": {
        "bg": "winBg2",
        "fg": "text",
        "border": "border",
        "borderFocus": "accent",
        "title": "title",
        "gutter": "textMuted",  # line numbers
        "dim": "textDim",       # offsets in hex mode
        "selBg": "selBg",       # a match, a selection
        "selFg": "selFg",
        "statusBg": "winBg",    # the status line
        "statusFg": "textMuted",
    },
}

#: The kinds of message that have a part of their own below ``"dialog"``,
#: ``"toast"`` and ``"log"`` (:func:`kind_part`).
KINDS = ("info", "success", "warning", "danger")

# Part of the catalogue -> its template, a part without a template (one
# level). A slot the theme does not set for the part follows the template.
_TEMPLATES = {name + "." + kind: name for name in ("dialog", "toast", "log") for kind in KINDS}
_TEMPLATES.update(checkList="list", spinBox="input",
                  checkbox="choice", radio="choice", toggle="choice")
for _name, _like in _TEMPLATES.items():
    PARTS[_name] = {**PARTS[_like], **PARTS[_name]}
del _name, _like

#: Parts an application registered with :func:`register_part`:
#: name -> ``(like, {slot: default})``.
_REGISTERED = {}


class Palette(dict):
    """A palette that carries the optional objects of a theme file outside
    its 36 keys: ``.syntax``, a user theme's ``"syntax"`` overrides
    (``{token: role name or "#rrggbb"}``), and ``.parts``, its ``"parts"``
    object (``{part: {slot: role name or "#rrggbb"}}``, see :data:`PARTS`).
    Each is None when the theme has none. Equal to the plain dict of its 36
    keys; ``load_theme`` returns one only for a file that has one of the two
    keys."""
    __slots__ = ("syntax", "parts")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.syntax = None
        self.parts = None

_THEME_DIR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "themes")

# CONUI_THEMES_DIR as it was at import; kept for code that reads it. The
# themes read user_dir(), which looks at the variable when it is called.
_USER_DIR = os.environ.get("CONUI_THEMES_DIR")


def user_dir():
    """The folder of the user's themes: ``$CONUI_THEMES_DIR`` when the
    variable is set (also when that folder does not exist; set and empty
    means no folder, ``""``), else the folder ``themes`` beside the default
    config file (``config.default_path()``). Creates nothing."""
    env = os.environ.get("CONUI_THEMES_DIR")
    if env is not None:
        return env
    from . import config
    return os.path.join(os.path.dirname(config.default_path()), "themes")


def load_theme(path):
    """Load and validate one theme JSON file. Returns the parsed dict.

    Fails loud (ValueError naming the offending key) rather than letting a
    malformed theme reach Screen.render, where a missing/invalid role would
    otherwise surface as a cryptic hex_to_rgb crash deep in rendering."""
    import json
    path = os.fspath(path)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if "name" not in data:
        raise ValueError(f"{path}: theme is missing required key 'name'")

    syntax = parts = None
    if "syntax" in data:        # not a palette key: see console_ui.syntax.theme
        from .syntax.theme import check_syntax
        syntax = check_syntax(path, data.pop("syntax"))
    if "parts" in data:         # not a palette key: see PARTS
        parts = check_parts(path, data.pop("parts"))

    present = set(data.keys()) - {"name"}
    missing = ROLE_KEYS - present
    extra = present - ROLE_KEYS
    if missing:
        raise ValueError(
            f"{path}: theme is missing role key(s): {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(
            f"{path}: theme has unknown role key(s): {', '.join(sorted(extra))}")

    for role in ROLE_KEYS:
        val = data[role]
        if not isinstance(val, str) or not _HEX_RE.match(val):
            raise ValueError(
                f"{path}: role '{role}' has an invalid color value: {val!r} "
                "(expected '#rgb' or '#rrggbb')")

    if syntax is not None or parts is not None:
        data = Palette(data)
        data.syntax = syntax
        data.parts = parts
    return data


def dump_theme(palette, *, name=None):
    """The JSON object of a theme file for ``palette``: ``"name"`` (``name``
    when given, else the palette's), the roles in the order of the bundled
    files, then ``"parts"`` when the palette has a part with at least one
    slot (empty parts are left out), then ``"syntax"`` when it has one. A
    plain dict without the ``parts`` / ``syntax`` attributes works. A role the
    palette lacks is left out, so :func:`load_theme` names it. Checks
    nothing; :func:`save_theme` does."""
    out = {}
    title = palette.get("name") if name is None else name
    if title is not None:
        out["name"] = title
    for role in _ROLE_ORDER:
        if role in palette:
            out[role] = palette[role]
    parts = getattr(palette, "parts", None)
    if parts:
        kept = {p: dict(slots) for p, slots in parts.items() if slots}
        if kept:
            out["parts"] = kept
    syntax = getattr(palette, "syntax", None)
    if syntax:
        out["syntax"] = dict(syntax)
    return out


def save_theme(path, palette, *, name=None):
    """Write ``palette`` as a theme file at ``path`` and return the path.

    The file is :func:`dump_theme` as UTF-8 JSON (``indent=2``, a final
    newline). It is written to a temporary file in the same folder and read
    back with :func:`load_theme`; only a file that loads replaces ``path``. A
    ``ValueError`` from that read (naming ``path``) is raised and the
    temporary file removed, so a bad palette leaves the old file as it was.
    Creates the folder. Does not register the theme in ``THEMES``."""
    import json
    import tempfile
    path = os.fspath(path)
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    text = json.dumps(dump_theme(palette, name=name), indent=2, ensure_ascii=False) + "\n"
    # Not ".json": a scan of the folder meanwhile does not list it.
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".",
                               suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        try:
            load_theme(tmp)
        except ValueError as e:
            raise ValueError(str(e).replace(tmp, path)) from None
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def _hex6(s):
    """``#rgb``/``#rrggbb`` -> lower-case ``#rrggbb``."""
    s = s.lower()
    if len(s) == 4:
        s = "#" + "".join(c * 2 for c in s[1:])
    return s


def _check_part_value(where, name, slot, val):
    """A palette role name or a hex colour -> the value to keep (hex as
    lower-case ``#rrggbb``); anything else raises ``ValueError`` naming
    ``where``, the part and the slot."""
    if isinstance(val, str):
        if _HEX_RE.match(val):
            return _hex6(val)
        if val in ROLE_KEYS:
            return val
    raise ValueError(
        f"{where}: {name}.{slot} has an invalid colour {val!r} "
        "(expected a palette role name or '#rrggbb')")


def _check_name(where, what, name):
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            f"{where}: invalid {what} name {name!r} (expected [a-z][A-Za-z0-9]*)")


def _check_part_name(where, name):
    """A part's name: ``[a-z][A-Za-z0-9]*``, or two of them with one dot
    between. The names below a part of the catalogue (``dialog.x``) are the
    catalogue's: one it does not hold is a mistake."""
    if not isinstance(name, str) or not _PART_NAME_RE.match(name):
        raise ValueError(
            f"{where}: invalid part name {name!r} (expected [a-z][A-Za-z0-9]*, "
            "or two such names with a dot between them)")
    if "." in name and name not in PARTS:
        base = name.partition(".")[0]
        if base in PARTS:
            below = [p for p in PARTS if p.startswith(base + ".")]
            raise ValueError(
                f"{where}: unknown part {name!r} "
                f"(below {base!r}: {', '.join(below) or 'no parts'})")


def check_parts(path, obj):
    """Validate the ``"parts"`` object of a theme file: ``{part: {slot:
    role name or "#rgb"/"#rrggbb"}}``. Returns it with hex values as
    lower-case ``#rrggbb``; raises ``ValueError`` naming the file, the part
    and the slot.

    A slot that :data:`PARTS` does not hold for a part that it holds is an
    error (a typing mistake), and so is a name below a part of it that it does
    not hold (``dialog.dangr``). Any other part that :data:`PARTS` does not
    hold is kept with its slots unchecked: an application registers its own
    parts (``register_part``) after the theme files are listed."""
    where = f"{path}: parts"
    if not isinstance(obj, dict):
        raise ValueError(f"{where}: must be an object of part -> {{slot: colour}}")
    out = {}
    for name, slots in obj.items():
        _check_part_name(where, name)
        if not isinstance(slots, dict):
            raise ValueError(f"{where}: part {name!r} must be an object of slot -> colour")
        known = PARTS.get(name)
        kept = {}
        for slot, val in slots.items():
            _check_name(f"{where}: {name}", "slot", slot)
            if known is not None and slot not in known:
                raise ValueError(
                    f"{where}: part {name!r} has no slot {slot!r} "
                    f"(its slots: {', '.join(known)})")
            kept[slot] = _check_part_value(where, name, slot, val)
        out[name] = kept
    return out


def register_part(name, slots=None, *, like=None):
    """Register an application's own part, for a widget whose ``part``
    attribute names it.

    ``slots`` is ``{slot: default}`` (a role name or a hex colour); ``like``
    names a part of :data:`PARTS` whose slots and defaults it shares, so
    ``register_part("sidebar", like="list")`` is a list that a theme can
    colour apart from every other list. A slot of ``slots`` that the ``like``
    part has too takes the default given here. Registering the same name
    with the same content again is not an error; with other content, or a
    name of the catalogue, it is a ``ValueError``. So is a ``like`` part that
    follows a template itself (:func:`like_of`): there is one level."""
    where = "register_part"
    _check_part_name(where, name)
    if name in PARTS:
        raise ValueError(f"{where}: {name!r} is a part of the catalogue")
    if like is not None and like not in PARTS:
        raise ValueError(f"{where}: {name!r}: like={like!r} is not a part of the catalogue")
    if like in _TEMPLATES:
        raise ValueError(f"{where}: {name!r}: like={like!r} follows {_TEMPLATES[like]!r} "
                         f"itself; use like={_TEMPLATES[like]!r}")
    own = {}
    for slot, val in dict(slots or {}).items():
        _check_name(f"{where}: {name}", "slot", slot)
        own[slot] = _check_part_value(where, name, slot, val)
    if like is None and not own:
        raise ValueError(f"{where}: {name!r} has no slots and no like=")
    entry = (like, own)
    old = _REGISTERED.get(name)
    if old is not None and old != entry:
        raise ValueError(f"{where}: {name!r} is registered already, with other slots")
    _REGISTERED[name] = entry


def _resolve(palette, name, slot):
    """``(value, origin)`` of ``slot`` of part ``name`` under ``palette``:
    the palette's own ``parts[name][slot]`` ("theme"); for a part with a
    template or registered with ``like=``, the palette's ``parts[like][slot]``
    ("like"); else the default of the catalogue or of the registration
    ("default"). An unknown part or slot raises ``KeyError``."""
    defaults = PARTS.get(name)
    if defaults is not None:
        like = _TEMPLATES.get(name)
        default = defaults.get(slot)
    else:
        reg = _REGISTERED.get(name)
        if reg is None:
            raise KeyError(f"unknown theme part {name!r}")
        like, own = reg
        default = own.get(slot)
        if default is None and like is not None:
            default = PARTS[like].get(slot)
    if default is None:
        raise KeyError(f"theme part {name!r} has no slot {slot!r}")
    parts = getattr(palette, "parts", None)
    if parts:
        mine = parts.get(name)
        if mine:
            value = mine.get(slot)
            if value is not None:
                return value, "theme"
        if like is not None:
            theirs = parts.get(like)
            if theirs:
                value = theirs.get(slot)
                if value is not None:
                    return value, "like"
    return default, "default"


def part(palette, name, slot):
    """The colour that paints ``slot`` of part ``name``: a role name or a
    ``"#rrggbb"``, for ``Screen`` to resolve against ``palette``.

    In this order: the palette's own ``parts[name][slot]``; for a part with a
    template (``dialog.danger``) or registered with ``like=``, the palette's
    ``parts[like][slot]``; the default of the part's own slot, else of the
    ``like`` part's. A palette
    without parts (a plain dict, None) gives the default, which is the role
    the paint site used before parts existed. An unknown part or slot raises
    ``KeyError``: it is a mistake in the code that asks."""
    return _resolve(palette, name, slot)[0]


def part_origin(palette, name, slot):
    """``(value, origin)``: the value :func:`part` returns for ``slot`` of
    part ``name`` and where it comes from: ``"theme"`` (the palette's own
    parts), ``"like"`` (the parts of its template, :func:`like_of`) or
    ``"default"`` (the catalogue, or the registration's own default). Same
    walk as :func:`part`; the same ``KeyError`` for an unknown part or slot."""
    return _resolve(palette, name, slot)


def like_of(name):
    """The part whose slots and theme colours part ``name`` follows:
    ``"dialog"`` for ``"dialog.danger"``, the ``like=`` of a registered part;
    None for a part that follows none. ``KeyError`` for an unknown part."""
    if name in PARTS:
        return _TEMPLATES.get(name)
    reg = _REGISTERED.get(name)
    if reg is None:
        raise KeyError(f"unknown theme part {name!r}")
    return reg[0]


def kind_part(name, kind):
    """The part of one kind of message below ``name`` (``"dialog"``,
    ``"toast"``, ``"log"``): ``kind_part("dialog", "danger")`` is
    ``"dialog.danger"``. ``name`` itself for a ``kind`` outside :data:`KINDS`
    (None too)."""
    return name + "." + kind if kind in KINDS else name


def part_names():
    """Every part name: the catalogue's in its order, then the registered
    ones in the order they were registered."""
    return list(PARTS) + list(_REGISTERED)


def slots_of(name):
    """The slot names of part ``name`` (a registered part: those of its
    ``like`` part, then its own new ones). ``KeyError`` for an unknown part."""
    defaults = PARTS.get(name)
    if defaults is not None:
        return list(defaults)
    reg = _REGISTERED.get(name)
    if reg is None:
        raise KeyError(f"unknown theme part {name!r}")
    like, own = reg
    out = list(PARTS[like]) if like is not None else []
    out.extend(s for s in own if s not in out)
    return out


def _list_dir(directory):
    """``[(key, path), ...]`` for every ``*.json`` in *directory*, sorted by
    file name; the key is the file name without ``.json``. No file is opened."""
    directory = os.fspath(directory)
    try:
        entries = [e for e in os.scandir(directory)
                   if os.path.normcase(e.name).endswith(".json") and not e.is_dir()]
    except OSError:
        return []
    entries.sort(key=lambda e: os.path.normcase(e.name))
    return [(e.name[:-5], e.path) for e in entries]


def _scan_dir(directory):
    """key (filename stem) -> loaded theme dict, for every *.json in dir."""
    return {key: load_theme(path) for key, path in _list_dir(directory)}


def _mtime(path):
    """The modification time of ``path`` in ns, None when it cannot be read."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


class _Unread:
    """A theme the directory lists but nobody has asked for yet."""
    __slots__ = ("path",)

    def __init__(self, path):
        self.path = path


class ThemeMap(MutableMapping):
    """The ``THEMES`` mapping: theme key -> palette dict.

    Behaves as the plain dict ``THEMES`` used to be (iteration in picking
    order of the files, ``in``, ``len``, ``keys/values/items``, ``get``, item
    assignment, ``dict(THEMES)``) with one difference: the key list comes from
    the directory listing and a theme file is opened, parsed and validated the
    first time that key is read. ``len``, ``in`` and iteration open nothing.
    A palette is read once, so ``THEMES[key] is THEMES[key]``.

    A broken file therefore raises its ``ValueError`` (the one ``load_theme``
    gives) when that theme is first read, not when ``console_ui`` is imported;
    ``load_all()`` / ``themes.validate_all()`` read every theme at once. A
    failed read is not remembered: the next access reads the file again.

    The bundled themes come first, then those of the user's folder (``user``,
    default :func:`user_dir`, looked up when the map is listed; ``""`` = no
    folder); a file with a bundled theme's name replaces it in place. A
    folder that does not exist lists nothing. :meth:`rescan` lists both
    folders again."""

    def __init__(self, bundled=None, user=None):
        self._bundled = _THEME_DIR_PATH if bundled is None else bundled
        self._user = user           # None = user_dir() at each listing
        self._d = None              # key -> palette dict or _Unread; None = not listed yet
        self._read = {}             # key -> (path, mtime_ns) of a palette read from a file

    def _listing(self):
        """``[(key, path), ...]``: the bundled folder, then the user's."""
        out = _list_dir(self._bundled)
        user = user_dir() if self._user is None else self._user
        if user:
            out.extend(_list_dir(user))
        return out

    def _slots(self):
        d = self._d
        if d is None:
            d = {}
            for key, path in self._listing():
                d[key] = _Unread(path)          # name collision = override
            self._d = d
        return d

    def __getitem__(self, key):
        d = self._slots()
        value = d[key]
        if value.__class__ is _Unread:
            path = value.path
            stamp = _mtime(path)
            value = d[key] = load_theme(path)
            if stamp is not None:
                self._read[key] = (path, stamp)
        return value

    def __setitem__(self, key, value):
        self._slots()[key] = value
        self._read.pop(key, None)

    def __delitem__(self, key):
        del self._slots()[key]
        self._read.pop(key, None)

    def rescan(self):
        """List both folders again. A palette already read from a file whose
        path and modification time did not change stays the same object; a
        palette that was assigned (``THEMES[key] = palette``) stays too, in
        place of a file of its name, and after the listed themes when no file
        has its name. Every other listed theme is read again at first use; a
        theme whose file is gone is dropped. Opens no theme file. Returns
        ``self``."""
        old = self._d or {}
        read = self._read
        new = {}
        for key, path in self._listing():
            prev = old.get(key)
            if prev is None or prev.__class__ is _Unread:
                new[key] = _Unread(path)
            elif key not in read:                   # assigned: no file to compare
                new[key] = prev
            elif read[key] == (path, _mtime(path)):
                new[key] = prev
            else:
                new[key] = _Unread(path)
        for key, value in old.items():
            if key not in new and value.__class__ is not _Unread and key not in read:
                new[key] = value
        self._read = {k: v for k, v in read.items()
                      if k in new and new[k] is old.get(k)}
        self._d = new
        return self

    def __iter__(self):
        return iter(self._slots())

    def __len__(self):
        return len(self._slots())

    def __contains__(self, key):
        return key in self._slots()

    def __reversed__(self):
        return reversed(list(self._slots()))

    def __repr__(self):
        return repr(dict(self.items()))

    def copy(self):
        """A plain dict of every palette (reads all of them)."""
        return dict(self.items())

    def load_all(self):
        """Read and validate every theme. Raises the first ``ValueError``.
        Returns ``self``."""
        for key in list(self._slots()):
            self[key]
        return self


def _build_themes():
    return ThemeMap()


THEMES = _build_themes()


def refresh():
    """List the bundled folder and the user's folder again
    (``THEMES.rescan()``): a theme saved since the start is offered, a
    palette already in use stays the same object. Returns ``THEMES``."""
    return THEMES.rescan()


def validate_all():
    """Read and validate every theme of ``THEMES`` (what importing this module
    used to do). Returns the list of keys; raises ``ValueError`` for the
    first broken file."""
    return list(THEMES.load_all())


def _rgb(hex_color):
    h = hex_color[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _luminance(hex_color):
    """WCAG relative luminance, 0 (black) to 1 (white)."""
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
               for c in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """WCAG contrast ratio of two hex colors, 1 (same) to 21."""
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def is_light(theme):
    """True when black reads better than white on the window background."""
    return _luminance(theme["winBg"]) > 0.179


# An accent whose strongest and weakest channel are closer than this has no
# hue worth placing on the color wheel.
_GREY_CHROMA = 0.15


def _order_key(item):
    key, theme = item
    accent = _rgb(theme["accent"])
    grey = max(accent) - min(accent) < _GREY_CHROMA
    if grey:
        hue = 0.0
    else:
        import colorsys
        hue = colorsys.rgb_to_hls(*accent)[0]
    return (is_light(theme), grey, round(hue, 4),
            _luminance(theme["winBg"]), key)


def ordered(themes=None):
    """Theme keys in picking order: dark before light, each group running
    around the color wheel by accent hue (red, orange, yellow, green, cyan,
    blue, purple) with grey accents last. Equal hues go darker background
    first. ``themes`` defaults to ``THEMES``."""
    themes = THEMES if themes is None else themes
    return [key for key, _ in sorted(themes.items(), key=_order_key)]


# Modules and values the file used to bind at import time; they resolve on
# first access. ``_THEMES_DIR`` was a ``pathlib.Path``.
_lazy.install(globals(), {
    "json": ("json", None),
    "colorsys": ("colorsys", None),
    'Path': ('pathlib', 'Path'),
    "_THEMES_DIR": lambda: __import__("pathlib").Path(_THEME_DIR_PATH),
})

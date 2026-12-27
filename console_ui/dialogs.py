"""
dialogs.py — app-level dialogs, the hotkey bar and the small pure helpers
they are built from (E4).

Everything here is **modal**, except ``HotkeyBar`` (a drawing helper), the
pure functions at the top and ``progress_dialog`` (an overlay widget that
lets its caller's code run on). Every modal dialog follows the one overlay template the
runtime has always used::

    app.modal(handle, draw)      # public alias for the A3 _modal_loop

``draw(scr)`` paints the overlay on every frame and ``handle(ev)`` gets one
event at a time, returning ``app._CONTINUE`` to keep looping or any other
value to finish (that value is what ``modal`` returns). ``App.modal`` sets
``app.overlay``, runs the loop and restores the previous overlay in a
``finally`` — exactly what ``popup_list`` / ``message_box`` / ``popup_calendar``
do by hand.

Why the implementations live here and the methods live on ``App``
-----------------------------------------------------------------
The plan puts this family in ``console_ui/dialogs.py`` and keeps ``app.py``'s
share to *new methods only*. So each ``App`` method (``input_box``,
``confirm``, ``choose``, ``file_dialog``, ``command_palette``, ``help_popup``,
``keys_dialog``) is a two-line wrapper that imports this module lazily and calls the matching
function here with the app as its first argument. The lazy import is what
keeps the import graph acyclic: this module imports ``widgets`` /
``widgets_ext``, and ``widgets_ext`` imports ``app`` at its own bottom for
``HINTS``.

Conventions kept from the widget families: no palette hex values (theme role
names only, resolved by ``Screen.render``), every string measured with
``display_width`` and clipped through ``Screen.text(clip=…)`` / ``Screen.fit``,
geometry recomputed from the screen handed to ``draw`` on every frame (the
terminal can be resized while a modal is up, and ``on_resize`` is deliberately
suppressed then), and stdlib only.

No ``HINTS`` registration and no ``PROPS``: nothing here is a registered widget
— ``HotkeyBar`` is chrome, ``ProgressDialog`` is a ``Widget`` made only by
``progress_dialog``, the rest are functions.
"""
import math
import os
import time
from .folder_tree import FolderTree

from . import i18n
from .actions import DEFAULT_KEYMAP, widget_action
from .screen import BOLD, BOX, Screen, display_width
from .themes import part as _tpart
from .widgets import ListBox, Select, TextInput, Widget, _nav
from .widgets_ext import HighlightListBox, SearchInput

__all__ = [
    "HotkeyBar", "fuzzy_score", "fuzzy_filter", "match_filter", "scan_dir",
    "input_box", "buttons_box", "confirm", "choose", "file_dialog", "command_palette",
    "help_popup", "keys_dialog", "form_dialog", "progress_dialog", "ProgressDialog",
]

# Icon per message role, mirroring message_box's mapping.
ICONS = {"info": "ℹ", "success": "✓", "warning": "⚠", "danger": "✕"}


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def fuzzy_score(query, text):
    """Score ``query`` against ``text``; ``None`` when it does not match.

    A match is a case-insensitive ordered *subsequence*: "opf" matches
    "Open File". **Lower is better** — gaps between matched characters cost 2,
    a character landing mid-word (rather than at the start of one) costs 1,
    and a long candidate is nudged down so short exact-ish labels win ties.
    Spaces in the query are ignored, so "op f" behaves like "opf". An empty
    query matches everything with score 0.

    Deliberately simple: no bonus tables, no per-word passes. It is used to
    order a command palette's 20-odd entries, not to rank a corpus.
    """
    q = "".join(str(query).lower().split())
    t = str(text).lower()
    if not q:
        return 0
    score = 0
    pos = 0
    last = -1
    for ch in q:
        i = t.find(ch, pos)
        if i < 0:
            return None
        if last >= 0:
            score += 2 * (i - last - 1)
        if i > 0 and (t[i - 1].isalnum() or t[i - 1] == "_"):
            score += 1
        last = i
        pos = i + 1
    return score + len(t) // 10


def fuzzy_filter(query, labels):
    """Indices of ``labels`` matching ``query``, best match first.

    Stable: equal scores keep the original order, so an empty query returns
    ``range(len(labels))`` unchanged."""
    scored = []
    for i, lab in enumerate(labels):
        s = fuzzy_score(query, lab)
        if s is not None:
            scored.append((s, i))
    scored.sort(key=lambda si: (si[0], si[1]))
    return [i for _, i in scored]


def match_filter(name, pattern):
    """Does the file ``name`` pass a file-dialog filter ``pattern``?

    Patterns are the familiar shell-ish forms, kept to what a file dialog
    actually needs so no new import is pulled in: ``"*"`` / ``"*.*"`` match
    everything, ``"*.ext"`` matches by (case-insensitive) extension, anything
    else must equal the name. Several patterns may be joined with ``";"``
    (``"*.py;*.pyw"``). An empty pattern matches everything.
    """
    if not pattern:
        return True
    for pat in str(pattern).split(";"):
        pat = pat.strip()
        if not pat or pat in ("*", "*.*"):
            return True
        if pat.startswith("*.") and name.lower().endswith(pat[1:].lower()):
            return True
        if pat.lower() == name.lower():
            return True
    return False


def scan_dir(path, pattern=None, dirs_only=False, show_hidden=False):
    """One directory as ``[(label, name, is_dir), …]`` for the file dialog.

    ``".."`` first (unless ``path`` is a filesystem root), then sub-directories
    (labelled with a trailing ``/``), then files that pass ``pattern`` — each
    group sorted case-insensitively. Directories are never filtered: a filter
    selects files, it must not hide the way to them.

    Uses ``os.scandir``; an unreadable directory (or an entry that raises on
    ``is_dir``) degrades to what could be read rather than raising into the
    modal loop.
    """
    dirs, files = [], []
    try:
        with os.scandir(path) as it:
            for e in it:
                if not show_hidden and e.name.startswith("."):
                    continue
                try:
                    isd = e.is_dir()
                except OSError:
                    isd = False
                if isd:
                    dirs.append(e.name)
                elif not dirs_only and match_filter(e.name, pattern):
                    files.append(e.name)
    except OSError:
        pass
    dirs.sort(key=str.lower)
    files.sort(key=str.lower)
    out = []
    ap = os.path.abspath(path)
    if os.path.dirname(ap) != ap and os.path.isdir(ap):
        out.append(("..", "..", True))
    out.extend((n + "/", n, True) for n in dirs)
    out.extend((n, n, False) for n in files)
    return out


# ---------------------------------------------------------------------------
# HotkeyBar — the chrome="hotkeys" status row
# ---------------------------------------------------------------------------
class HotkeyBar:
    """One-row Norton/Midnight-Commander style F-key bar.

    ``HotkeyBar(y, keys=[("F1", "Manual"), …])`` owns the *content* of the row:
    where each entry sits, what the row reads as, and how to paint it.
    ``App`` owns *when* it is drawn — setting ``App.chrome = "hotkeys"`` makes
    ``App._draw_status`` hand the last row to this class instead of the
    two-row status bar (menu bar on row 0 is unaffected, which is exactly the
    MC layout). ``App.hotkeys`` supplies the entries: a list of
    ``(key, label)`` pairs, a ready-made ``HotkeyBar``, or ``None`` for
    ``DEFAULT_KEYS``, whose labels are i18n keys resolved when the bar is
    built (``App`` builds one per frame, so a language switch shows at once).

    Entries are laid out left to right, ``GAP`` blanks apart, starting one
    column in; an entry that would not fit is dropped rather than clipped, so
    the row never ends in half a label. Nothing is reserved on the right.

    This is a drawing helper, not a ``Widget``: it has no ``kind``, is not in
    ``app.widgets`` and never takes focus. ``key_at()`` is provided so a
    consumer that wants clickable F-keys can route a MOUSE_DOWN on the last
    row itself; the runtime does not wire that up.
    """

    DEFAULT_KEYS = (("F1", "hotkey.help"), ("F2", "hotkey.menu"),
                    ("F10", "hotkey.quit"))
    GAP = 2

    #: The palette whose part "hotkeybar" colours ``bg``, ``key_fg`` and
    #: ``label_fg`` when they are None; ``App`` sets it before each draw.
    #: None paints the part's defaults (``winBg2``, ``hotkey``, ``text``).
    palette = None

    def __init__(self, y, keys=None, bg=None, key_fg=None, label_fg=None):
        self.y = y
        if keys:
            self.keys = [tuple(k) for k in keys]
        else:
            self.keys = [(k, i18n.t(lab)) for k, lab in self.DEFAULT_KEYS]
        self.bg = bg
        self.key_fg = key_fg
        self.label_fg = label_fg
        #: Action id per entry (None for a plain ``(key, label)`` one);
        #: filled by ``from_actions``.
        self.action_ids = [None] * len(self.keys)

    @classmethod
    def from_actions(cls, app, ids, y=0, **kw):
        """A bar for a list of action ids: each entry shows the key that
        runs the action now (the first one, as ``App.key_text`` spells it)
        and the action's label. An action without a key, or one the app
        does not know, is left out; a ``(key, label)`` pair in the list is
        taken as it is. ``App.hotkeys`` may be such a list: the bar is then
        built for every frame, so a rebound key shows at once."""
        keys, aids = [], []
        for entry in ids:
            if not isinstance(entry, str):
                keys.append(tuple(entry))
                aids.append(None)
                continue
            a, target = app.find_action(entry)
            if a is None:
                continue
            bound = app.action_keys(entry, target)
            if not bound:
                continue
            keys.append((app.key_text(bound[0]), a.title()))
            aids.append(entry)
        bar = cls(y, keys or None, **kw)
        bar.keys = keys
        bar.action_ids = aids
        return bar

    def action_at(self, x, cols):
        """The action id of the entry whose span contains column ``x``
        (None for a plain entry or a miss)."""
        for i, (x0, x1, _key, _label) in enumerate(self.spans(cols)):
            if x0 <= x < x1:
                return self.action_ids[i] if i < len(self.action_ids) else None
        return None

    def spans(self, cols):
        """``[(x0, x1, key, label), …]`` — the laid-out row, clipped to
        ``cols``. ``x1`` is exclusive and covers ``"F1 Help"`` as one span."""
        out = []
        x = 1
        for key, label in self.keys:
            wd = display_width("%s %s" % (key, label))
            if x + wd > max(0, cols - 1):
                break
            out.append((x, x + wd, str(key), str(label)))
            x += wd + self.GAP
        return out

    def text(self, cols):
        """The row as a plain string (no colors), for tests and consumers.
        Index in the string equals the screen column it is drawn at."""
        parts = []
        prev_end = 0
        for x0, x1, key, label in self.spans(cols):
            parts.append(" " * (x0 - prev_end))
            parts.append("%s %s" % (key, label))
            prev_end = x1
        return "".join(parts)

    def key_at(self, x, cols):
        """The key name whose span contains column ``x``, or None."""
        for x0, x1, key, _ in self.spans(cols):
            if x0 <= x < x1:
                return key
        return None

    def draw(self, scr, y=None, palette=None):
        """Paint the bar across row ``y`` (default: ``self.y``). A colour
        given to the constructor wins; one left None is the slot of the part
        "hotkeybar" under ``palette`` (default: ``self.palette``)."""
        yy = self.y if y is None else y
        pal = self.palette if palette is None else palette
        bg = _tpart(pal, "hotkeybar", "bg") if self.bg is None else self.bg
        key_fg = _tpart(pal, "hotkeybar", "key") if self.key_fg is None else self.key_fg
        label_fg = _tpart(pal, "hotkeybar", "fg") if self.label_fg is None else self.label_fg
        scr.fill(0, yy, scr.cols, 1, " ", label_fg, bg)
        for x0, _x1, key, label in self.spans(scr.cols):
            scr.text(x0, yy, key, key_fg, bg, BOLD)
            scr.text(x0 + display_width(key) + 1, yy, label, label_fg, bg)


# ---------------------------------------------------------------------------
# Shared dialog chrome
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# list keys of the modal lists (choose, palette, help, popup_list, menus)
# ---------------------------------------------------------------------------
class _ModalListKeys(Widget):
    """Declares the shared ``list.*`` actions for the lists a modal draws
    itself (never instantiated): ``list_id(app, key)`` asks the keymap which
    one a key means, so rebinding ``list.down`` moves these lists too."""

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
    def act_down(self, app):
        return False

    @widget_action("list.up", keys=("UP",), label="@act.list.up")
    def act_up(self, app):
        return False

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down")
    def act_page_down(self, app):
        return False

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up")
    def act_page_up(self, app):
        return False

    @widget_action("list.home", keys=("HOME",), label="@act.list.home")
    def act_home(self, app):
        return False

    @widget_action("list.end", keys=("END",), label="@act.list.end")
    def act_end(self, app):
        return False

    @widget_action("list.activate", keys=("ENTER", " "), label="@act.list.activate")
    def act_activate(self, app):
        return False


#: list action id -> the key the list widgets answer by default
LIST_KEY = {"list.down": "DOWN", "list.up": "UP", "list.page_down": "PGDN",
            "list.page_up": "PGUP", "list.home": "HOME", "list.end": "END",
            "list.activate": "ENTER"}


def list_id(app, key):
    """The ``list.*`` action id ``key`` is bound to (user bindings from
    ``app.keymap`` included), or None."""
    if not isinstance(key, str):
        return None
    km = getattr(app, "keymap", None) or DEFAULT_KEYMAP
    for aid in km.ids_for(_ModalListKeys, key):
        if aid in LIST_KEY:
            return aid
    return None


def _list_nav(app, ev, sel, n, page):
    """New selection for a ``list.*`` key in a modal list, or None."""
    aid = list_id(app, ev)
    if aid is None or aid == "list.activate":
        return None
    return _nav(LIST_KEY[aid], sel, n, page)


def _center(scr, w, h):
    """Centre a ``w`` × ``h`` box on ``scr``, shrunk to fit it."""
    w = max(6, min(int(w), scr.cols))
    h = max(3, min(int(h), scr.rows))
    return max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h


class _Win:
    """Placement of one dialog: centred until the user drags it.

    Dragging the title bar moves the box; with ``min_size=(w, h)`` the
    bottom-right corner cell resizes it. Until the first drag ``rect`` is
    exactly ``_center``, so an untouched dialog paints as it always did.
    Position and size are remembered for the life of the dialog only, and
    ``rect`` clamps them to the screen every frame, so a terminal resize
    cannot strand the box off-screen."""

    def __init__(self, min_size=None):
        self.min_size = min_size
        self.pos = None             # (x, y) once moved, else centred
        self.size = None            # (w, h) once resized, else the dialog's own
        self._drag = None

    def rect(self, scr, w, h):
        if self.size:
            w, h = self.size
        x, y, w, h = _center(scr, w, h)
        if self.pos:
            x = max(0, min(self.pos[0], scr.cols - w))
            y = max(0, min(self.pos[1], scr.rows - h))
        return x, y, w, h

    def handle(self, ev, box):
        """Feed a mouse tuple; True when the move/resize gesture consumed it.
        ``box`` is the dialog's current ``(x, y, w, h)``."""
        kind = ev[0]
        if kind == "MOUSE_DOWN":
            x, y, w, h = box
            mx, my = ev[1], ev[2]
            if my == y and x < mx < x + w - 1:
                self._drag = ("move", mx - x, my - y)
            elif self.min_size and mx == x + w - 1 and my == y + h - 1:
                self._drag = ("size", x, y)
            else:
                return False
            return True
        if self._drag is None:
            return False
        if kind == "MOUSE_DRAG":
            mode, a, b = self._drag
            if mode == "move":
                self.pos = (ev[1] - a, ev[2] - b)
            else:
                self.pos = (a, b)
                self.size = (max(self.min_size[0], ev[1] - a + 1),
                             max(self.min_size[1], ev[2] - b + 1))
            return True
        if kind == "MOUSE_UP":
            self._drag = None
            return True
        return False


def _frame(scr, x, y, w, h, title, bg=None, pal=None):
    """Shadowed box with ``title`` on the top border — message_box's chrome.
    Colours are the part "dialog" under the palette ``pal``; ``bg`` None is
    its ``bg`` slot."""
    if bg is None:
        bg = _tpart(pal, "dialog", "bg")
    border = _tpart(pal, "dialog", "border")
    scr.shadow(x, y, w, h)
    scr.box(x, y, w, h, border, bg, "single")
    if title:
        scr.fill(x + 1, y, w - 2, 1, BOX["single"]["h"], border, bg)
        scr.text_center(x, y, w, " " + Screen.fit(str(title), max(0, w - 4)) + " ",
                        _tpart(pal, "dialog", "titleFg"), _tpart(pal, "dialog", "titleBg"),
                        BOLD)


def _hint(scr, x, y, w, text, bg=None, pal=None):
    if bg is None:
        bg = _tpart(pal, "dialog", "bg")
    scr.text_center(x, y, w, text, _tpart(pal, "dialog", "muted"), bg, 0,
                    clip=w - 2, ellipsis=True)


def _button_rects(x, by, w, buttons):
    """``[(x0, x1, y, index), …]`` for a centred ``message_box`` button row.

    Pure geometry, so a handler can hit-test without depending on a draw
    having happened first (the same reason ``popup_list`` recomputes its box
    in ``handle``). Every label is decorated ``"► Yes ◄"``/``"  Yes  "``, which
    is the same width either way."""
    bx = x + (w - sum(display_width(b) + 4 for b in buttons)
              - 2 * (len(buttons) - 1)) // 2
    rects = []
    for bi, b in enumerate(buttons):
        wd = display_width(str(b)) + 4
        rects.append((bx, bx + wd, by, bi))
        bx += wd + 2
    return rects


def _draw_buttons(scr, x, by, w, buttons, sel, pal=None):
    """message_box's button row, drawn centred on row ``by``, in the colours
    of the part "button" under the palette ``pal``.

    Returns the same rects ``_button_rects`` computes. Copied from
    ``message_box`` rather than shared with it: that method is load-bearing
    for consumers and stays untouched.
    """
    rects = _button_rects(x, by, w, buttons)
    fg, bg = _tpart(pal, "button", "fg"), _tpart(pal, "button", "bg")
    on_fg, on_bg = _tpart(pal, "button", "focusFg"), _tpart(pal, "button", "focusBg")
    for x0, _x1, _y, bi in rects:
        on = bi == sel
        b = buttons[bi]
        lab = ("►" if on else " ") + " " + str(b) + " " + ("◄" if on else " ")
        scr.text(x0, by, lab, on_fg if on else fg,
                 on_bg if on else bg, BOLD if on else 0)
    return rects


def _nested(app, draw, fn):
    """Run ``fn`` — which opens an overlay of its own (``app.popup_list``) —
    from inside a dialog, and put this dialog's ``draw`` back as the overlay
    afterwards. Without this the nested popup's ``finally`` would leave
    ``app.overlay = None`` and the dialog would stop painting."""
    try:
        return fn()
    finally:
        app.overlay = draw


def _lines_of(text):
    if isinstance(text, (list, tuple)):
        return [str(t) for t in text]
    return str(text).splitlines() or [""]


# ---------------------------------------------------------------------------
# input_box
# ---------------------------------------------------------------------------
def input_box(app, title, prompt, value="", masked=False):
    """Modal one-line text prompt. Returns the string, or None if cancelled.

    Layout (``h = 6``): title on the top border, ``prompt`` on the first row,
    a real ``widgets.TextInput`` on the next, then the key hint above the
    bottom border. ``masked=True`` is the ``TextInput``'s own masking, so a
    password prompt is ``input_box(..., masked=True)``.

    ENTER returns the current value (``""`` is a valid answer, distinct from
    the ``None`` that ESC returns); every other key that is not ESC goes to
    the field. A click inside the field moves the caret; clicks elsewhere are
    swallowed — it is modal.
    """
    ti = TextInput(0, 0, w=10, value=str(value), masked=masked)
    ti.caret = len(ti.value)
    hint = i18n.t("dialog.input.hint")
    win = _Win()

    def geom(scr):
        return win.rect(scr, max(display_width(str(title)) + 8,
                               display_width(str(prompt)) + 6,
                               display_width(hint) + 6, 34), 6)

    def field(scr):
        x, y, w, _h = geom(scr)
        return x + 2, y + 2, max(4, w - 4)

    def draw(scr):
        x, y, w, h = geom(scr)
        pal = app.palette
        bg = _tpart(pal, "dialog", "bg")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", _tpart(pal, "dialog", "fg"), bg)
        scr.text(x + 2, y + 1, str(prompt), _tpart(pal, "dialog", "dim"), bg, 0,
                 clip=w - 4, ellipsis=True)
        ti.x, ti.y, ti.w = field(scr)
        ti.draw(scr, app.palette, app, True)
        _hint(scr, x, y + h - 2, w, hint, pal=pal)

    def handle(ev):
        if isinstance(ev, tuple):
            if win.handle(ev, geom(app.screen)):
                return app._CONTINUE
            if ev[0] == "MOUSE_DOWN":
                fx, fy, fw = field(app.screen)
                if ev[2] == fy and fx <= ev[1] < fx + fw:
                    ti.x, ti.y, ti.w = fx, fy, fw
                    ti.on_click(app, ev[1] - fx, 0)
            return app._CONTINUE
        if ev == "ENTER":
            return ti.value
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        ti.on_key(ev, app)
        return app._CONTINUE

    return app.modal(handle, draw)


# ---------------------------------------------------------------------------
# buttons_box — the message-box template, and confirm on top of it
# ---------------------------------------------------------------------------
def buttons_box(app, title, lines, buttons, default=None, icon=None, role=None,
                hotkeys=None, escape=None, pad=8, min_w=28, fill=True, *, logo=None):
    """Modal message box with a button row. Returns the chosen button's
    **index**, or ``escape`` (default ``None``) when dismissed with ESC.

    The one template every message-box-style dialog shares: shadowed frame,
    ``title`` on the top border, an optional ``icon`` (coloured with ``role``)
    in the left margin, ``lines`` (a string or a list) beside it and a centred
    button row on the last interior row. ←/→/↑/↓/Tab/Shift-Tab move the
    highlight (starting on ``default``, the last button when ``None``), ENTER
    or Space activates it, a click on a button activates it.

    ``hotkeys`` is ``{char: index}``: a single printable key that appears in
    it answers at once (``confirm`` builds first-letter and y/n hotkeys from
    it). ``pad`` and ``min_w`` set the width rule — ``max(title + 8, longest
    line + pad, min_w)`` — so a caller can keep an existing geometry.
    ``fill=False`` skips the interior clear, leaving the frame's own blank
    cells (what ``App.message_box`` always painted).

    ``logo`` names a product logo (``console_ui.logo.names()``) to paint
    left of the lines in place of the icon, the lines centred beside it.
    Its size follows the screen: 32 pixels on a screen of
    100 x 30 cells or more, else 16, and none (the box as without a logo)
    when the box with even the small one would not fit. None, the default,
    draws no logo.
    """
    lines = _lines_of(lines)
    buttons = tuple(str(b) for b in buttons)
    n = len(buttons)
    state = {"btn": n - 1 if default is None else int(default) % n}
    hotkeys = dict(hotkeys or {})
    win = _Win()

    def geom(scr):
        size = _logo_size(logo, scr.cols, scr.rows, title, lines, min_w) if logo else None
        if size:
            w, h = _logo_box(size, title, lines, min_w)
            return win.rect(scr, w, h)
        extra = 1 if icon else 0
        w = max(display_width(str(title)) + 8,
                *([display_width(l) + pad + extra for l in lines] + [min_w]))
        return win.rect(scr, w, len(lines) + 5)

    def draw(scr):
        x, y, w, h = geom(scr)
        pal = app.palette
        bg = _tpart(pal, "dialog", "bg")
        _frame(scr, x, y, w, h, title, pal=pal)
        if fill:
            scr.fill(x + 1, y + 1, w - 2, h - 2, " ", _tpart(pal, "dialog", "fg"), bg)
        size = _logo_size(logo, scr.cols, scr.rows, title, lines, min_w) if logo else None
        ty = y + 2
        if size:
            from . import logo as _logo
            _logo._paint(scr, x + 3, y + 2, _logo.cells(logo, size))
            tx = x + 3 + size + 3
            ty = y + 2 + max(0, (size // 2 - len(lines)) // 2)
        else:
            # An icon may draw 2 columns wide: keep two cells between it and the text.
            tx = x + (5 if icon else 4)
            if icon:
                scr.put(x + 2, y + 2, icon, role or "info", bg, BOLD)
        dim = _tpart(pal, "dialog", "dim")
        for i, l in enumerate(lines):
            if ty + i >= y + h - 2:
                break
            scr.text(tx, ty + i, l, dim, bg, 0,
                     clip=w - (tx - x) - 2, ellipsis=True)
        _draw_buttons(scr, x, y + h - 2, w, buttons, state["btn"], pal)

    def handle(ev):
        if isinstance(ev, tuple):
            if win.handle(ev, geom(app.screen)):
                return app._CONTINUE
            if ev[0] == "MOUSE_DOWN":
                bx, by0, bw, bh = geom(app.screen)
                for x0, x1, by, bi in _button_rects(bx, by0 + bh - 2, bw, buttons):
                    if ev[2] == by and x0 <= ev[1] < x1:
                        return bi
            return app._CONTINUE
        if ev in ("LEFT", "UP", "BACKTAB"):
            state["btn"] = (state["btn"] - 1) % n
        elif ev in ("RIGHT", "DOWN", "TAB"):
            state["btn"] = (state["btn"] + 1) % n
        elif ev in ("ENTER", " "):
            return state["btn"]
        elif ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return escape
        elif isinstance(ev, str) and len(ev) == 1 and ev.lower() in hotkeys:
            return hotkeys[ev.lower()]
        return app._CONTINUE

    return app.modal(handle, draw)


#: Screen size from which an About box shows the 32-pixel logo.
_LOGO_BIG_SCREEN = (100, 30)


def _logo_box(size, title, lines, min_w):
    """``(w, h)`` of a ``buttons_box`` with a logo of ``size`` pixels: two
    blank cells and the logo, three blank cells, the longest line and two
    blank cells across; the taller of logo and lines plus the frame, a
    blank row above and below and the button row down."""
    text_w = max([display_width(l) for l in lines] + [0])
    w = max(display_width(str(title)) + 8, 3 + size + 3 + text_w + 3, min_w)
    return w, max(size // 2, len(lines)) + 5


def _logo_size(name, cols, rows, title, lines, min_w):
    """The pixel size of logo ``name`` for a ``buttons_box`` on a screen of
    ``cols`` x ``rows`` cells: 32 from ``_LOGO_BIG_SCREEN`` (columns, rows)
    up, else 16; the smaller one when the larger does not fit, None when no
    size fits (the box and its shadow must stay on the screen)."""
    from . import logo as _logo
    cap = 32 if (cols >= _LOGO_BIG_SCREEN[0] and rows >= _LOGO_BIG_SCREEN[1]) else 16
    for size in sorted(_logo.sizes(name), reverse=True):
        if size > cap:
            continue
        w, h = _logo_box(size, title, lines, min_w)
        if w + 2 <= cols and h + 1 <= rows:
            return size
    return None


def confirm(app, title, text, yes=None, no=None):
    """Modal Yes/No dialog. Returns True for yes, False for no or cancel.

    ``buttons_box`` with two buttons and a warning icon: ←/→/↑/↓/Tab/Shift-Tab
    move the highlight, ENTER (or Space) activates it, a click on a button
    activates it, and ESC — the safe answer for a confirmation — returns False.

    ``no`` is highlighted first, so a stray ENTER never confirms. The first
    letter of each button label is a hotkey (``yes="&Delete"``-free: just the
    plain first character); when both labels share it, only ``yes`` gets it.
    ``y``/``n`` also work whatever the labels say.
    """
    yes = i18n.t("dialog.yes") if yes is None else yes
    no = i18n.t("dialog.no") if no is None else no
    buttons = (str(yes), str(no))
    hot = {}
    for i, b in enumerate(buttons):
        ch = b[:1].lower()
        if ch:
            hot.setdefault(ch, i)      # collision: the first button keeps it
    hot.setdefault("y", 0)
    hot.setdefault("n", 1)
    return buttons_box(app, title, text, buttons, 1, ICONS["warning"], "warning",
                       hotkeys=hot, escape=1) == 0


# ---------------------------------------------------------------------------
# choose
# ---------------------------------------------------------------------------
def choose(app, title, items, sel=0, on_highlight=None):
    """Modal single-select list. Returns the chosen index, or None.

    ``popup_list``'s row rendering and scrolling (selected row filled with
    ``selBg``/``selFg``, ``top`` chased against the visible window, every item
    clipped to the interior) inside a proper dialog frame: centred, titled and
    shadowed instead of anchored under a field.

    ↑/↓/PgUp/PgDn/Home/End navigate, the wheel moves the selection, ENTER (or
    a click on a row) returns its index and ESC returns None. No type-ahead —
    ``popup_list`` has none either, and this phase does not add scope. An
    empty ``items`` returns None without opening anything.

    ``sel`` is the row highlighted on open. ``on_highlight(index)`` is called
    each time the highlight moves to another row.
    """
    items = list(items)
    if not items:
        return None
    state = {"sel": max(0, min(int(sel), len(items) - 1)), "top": 0}
    hint = i18n.t("dialog.choose.hint")
    win = _Win(min_size=(16, 5))

    def geom(scr):
        w = max(display_width(str(title)) + 8,
                max(display_width(str(i)) for i in items) + 6,
                display_width(hint) + 4, 24)
        vis = min(len(items), max(1, scr.rows - 8), 10)
        return win.rect(scr, w, vis + 4)

    def vis_rows(scr):
        return max(1, geom(scr)[3] - 4)

    def move(index):
        if index != state["sel"]:
            state["sel"] = index
            if on_highlight is not None:
                on_highlight(index)

    def draw(scr):
        x, y, w, h = geom(scr)
        pal = app.palette
        fg, list_bg = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "listBg")
        sel_fg, sel_bg = _tpart(pal, "dialog", "selFg"), _tpart(pal, "dialog", "selBg")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, list_bg)
        vis = h - 4
        if state["sel"] < state["top"]:
            state["top"] = state["sel"]
        if state["sel"] >= state["top"] + vis:
            state["top"] = state["sel"] - vis + 1
        for r in range(vis):
            idx = state["top"] + r
            if idx >= len(items):
                break
            on = idx == state["sel"]
            rfg, rbg = (sel_fg, sel_bg) if on else (fg, list_bg)
            scr.fill(x + 1, y + 1 + r, w - 2, 1, " ", rfg, rbg)
            scr.text(x + 1, y + 1 + r, " " + str(items[idx]), rfg, rbg,
                     BOLD if on else 0, clip=w - 2, ellipsis=True)
        _hint(scr, x, y + h - 2, w, hint, list_bg, pal)

    def handle(ev):
        vis = vis_rows(app.screen)
        if isinstance(ev, tuple):
            if len(ev) < 3:
                return app._CONTINUE        # ("PASTE", text): not a mouse event
            kind, mx, my = ev[0], ev[1], ev[2]
            x, y, w, h = geom(app.screen)
            if win.handle(ev, (x, y, w, h)):
                return app._CONTINUE
            if kind == "MOUSE_DOWN":
                row = my - y - 1
                idx = state["top"] + row
                if (x <= mx < x + w and 0 <= row < h - 4 and 0 <= idx < len(items)):
                    return idx
            elif kind == "MOUSE_WHEEL_UP":
                move(max(0, state["sel"] - 1))
            elif kind == "MOUSE_WHEEL_DOWN":
                move(min(len(items) - 1, state["sel"] + 1))
            return app._CONTINUE
        new = _list_nav(app, ev, state["sel"], len(items), vis)
        if new is not None:
            move(new)
        elif list_id(app, ev) == "list.activate":
            return state["sel"]
        elif ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        return app._CONTINUE

    return app.modal(handle, draw)


# ---------------------------------------------------------------------------
# file_dialog
# ---------------------------------------------------------------------------
def file_dialog(app, title, start=".", mode="open", filters=None):
    """Modal file picker. Returns the chosen path, or None if cancelled.

    Double-click to enter a folder or accept a file. In directory mode
    Enter accepts the candidate. Double-click browses the lazy tree.
    Escape stops a running scan before dismissing the dialog.
    Filters are (label, glob pattern) pairs. No files are created.
    """
    return _FileDialog(app, title, start, mode, filters).run()


class _FileModel:
    """The directory being browsed: current path, scanned rows, the active
    filter, and the navigation / commit rules of the three modes. Pure
    filesystem logic — nothing here draws or reads events."""

    def __init__(self, start, mode, filters):
        self.mode = mode if mode in ("open", "save", "dir") else "open"
        self.pats = [p for _, p in (filters or [])]
        self.labels = [str(l) for l, _ in (filters or [])]
        self.filter = 0
        self.cwd = os.path.abspath(os.path.expanduser(str(start) or "."))
        if not os.path.isdir(self.cwd):
            self.cwd = os.path.abspath(os.path.dirname(self.cwd) or ".")
            if not os.path.isdir(self.cwd):
                self.cwd = os.getcwd()
        self.rows = []

    def scan(self):
        self.rows = scan_dir(self.cwd,
                             self.pats[self.filter] if self.pats else None,
                             dirs_only=(self.mode == "dir"))
        return self.rows

    def index_of(self, name):
        for i, (_l, n, _d) in enumerate(self.rows):
            if n == name:
                return i
        return None

    def entry_path(self, i):
        if not (0 <= i < len(self.rows)):
            return self.cwd
        name = self.rows[i][1]
        if name == "..":
            return os.path.dirname(self.cwd)
        return os.path.join(self.cwd, name)

    def enter_dir(self, path):
        """Change into ``path``; returns the name to land on afterwards
        (the directory just left when going up), else None."""
        was = self.cwd
        self.cwd = os.path.abspath(path)
        if os.path.abspath(path) == os.path.dirname(was):
            return os.path.basename(was.rstrip(os.sep))
        return None

    def commit(self, p):
        """``("done", path)`` to finish with ``path``, ``("enter", path)`` to
        change into a directory, or ``None`` to stay put."""
        p = str(p).strip()
        if not p:
            return None
        p = os.path.abspath(os.path.join(self.cwd, os.path.expanduser(p)))
        if os.path.isdir(p):
            return ("done", p) if self.mode == "dir" else ("enter", p)
        if self.mode == "dir":
            return None
        if self.mode == "open":
            return ("done", p) if os.path.isfile(p) else None
        return ("done", p) if os.path.isdir(os.path.dirname(p)) else None

    def activate(self, i):
        """ENTER on row ``i``: same result shape as :meth:`commit`."""
        if not 0 <= i < len(self.rows):
            return None
        _label, name, isd = self.rows[i]
        target = self.entry_path(i)
        if name == "..":
            return ("enter", target)
        if isd:
            if not os.path.isdir(target):
                return None
            return ("done", target) if self.mode == "dir" else ("enter", target)
        return self.commit(target)


class _FileDialog:
    """The modal: three real widgets over a :class:`_FileModel`, with the
    geometry, drawing and event handling split into methods."""

    def __init__(self, app, title, start, mode, filters):
        self.app = app
        self.title = title
        self.m = _FileModel(start, mode, filters)
        self.filters = filters
        self.focus = 0  # 0 list, 1 path, 2 filter
        self.nfields = 3 if filters else 2
        self.lb = ListBox(0, 0, [], w=10, h=3)
        self.lb.frame = "none"
        self.pi = TextInput(0, 0, w=10, value="", label=i18n.t("file.path"))
        self.fs = Select(0, 0, self.m.labels or [i18n.t("file.all")], 0, w=10)
        self.win = _Win(min_size=(30, 9))
        if self.m.mode == "dir":
            self.filters = None
            self.nfields = 2
        self.tree = FolderTree(self.m.cwd) if self.m.mode == "dir" else None
        self.last = self.size = None
        self.leaf = ""
        self.generation = 0
        self.nodes = []
        self.poll_timer = None
        self.running = False
        self.buttons = ["up", "stop", "select", "cancel"] if self.tree else [self.m.mode, "cancel"]
        self.first_button = self.nfields
        self.nfields += len(self.buttons)
        if self.tree:
            self.tree.expand(self.tree.root)
            self.project()
        else:
            self.rescan()

    def run(self):
        self.running = True
        self.schedule_poll()
        try:
            return self.app.modal(self.handle, self.draw)
        finally:
            self.running = False
            if self.poll_timer:
                self.poll_timer.cancel()
            if self.tree:
                self.tree.stop()

    def schedule_poll(self):
        if (
            self.running
            and self.tree
            and self.tree.active
            and self.tree.active.state == "loading"
            and self.poll_timer is None
        ):
            self.poll_timer = self.app.call_later(0.05, self.poll)

    def poll(self):
        self.poll_timer = None
        if self.tree.poll():
            self.project()
            return True
        self.schedule_poll()
        return False

    def project(self, target=None):
        self.schedule_poll()
        self.last = None
        self.generation += 1
        lb = self.lb
        old = lb.sel - lb.top
        if target is None:
            target = self.nodes[lb.sel][0] if self.nodes else self.tree.current
        self.nodes = list(self.tree.rows())
        lb.items = []
        self.m.cwd = self.tree.current.path
        for i, (node, depth, action) in enumerate(self.nodes):
            if action:
                label = i18n.t("file.retry" if node.error else "file.more") + " " + node.error
            else:
                if node is target:
                    lb.sel = i
                name = os.path.basename(node.path) or node.path
                label = ("▾ " if node.expanded else "▸ ") + name.rstrip("/") + "/"
                if node.state == "loading":
                    label += " " + i18n.t("file.loading")
            lb.items.append("  " * min(depth, 10) + label)
        lb.top = max(0, lb.sel - old)
        if self.focus != 1:
            self.sync_path()

    def sync_path(self):
        m = self.m
        if self.tree:
            path = self.nodes[self.lb.sel][0].path
        elif m.mode == "save" and (not m.rows or m.rows[self.lb.sel][2]):
            path = os.path.join(m.cwd, self.leaf)
        else:
            path = m.entry_path(self.lb.sel) if m.rows else m.cwd
            if m.mode == "save":
                self.leaf = os.path.basename(path)
        self.pi.value = path
        self.pi.caret = len(path)

    def rescan(self, keep=None):
        self.last = None
        self.generation += 1
        rows = self.m.scan()
        self.lb.items = [r[0] for r in rows]
        self.lb.sel, self.lb.top = 0, 0
        if keep:
            self.lb.sel = self.m.index_of(keep) or 0
        self.sync_path()

    def enter_dir(self, path):
        if os.path.isdir(path):
            self.rescan(keep=self.m.enter_dir(path))

    def finish(self, res):
        if res is not None:
            what, path = res
            if what == "done":
                return path
            self.enter_dir(path)
        return self.app._CONTINUE

    def browse(self, toggle=False):
        node, depth, action = self.nodes[self.lb.sel]
        if action:
            self.tree.expand(node)
        elif toggle:
            if node.expanded:
                self.tree.collapse(node)
            else:
                self.tree.expand(node)
        else:
            self.tree.enter(node)
        self.project(node)
        return self.app._CONTINUE

    def press(self, key, mouse=False):
        self.last = None
        if key == "cancel":
            return None
        if key == "up":
            now = time.monotonic()
            if mouse and now - getattr(self, "up_at", -1.0) <= self.app.DOUBLE_CLICK_SECS:
                self.up_at = -1.0
                return self.app._CONTINUE
            self.up_at = now if mouse else -1.0
            self.focus = 0
            self.project(self.tree.up())
        elif key == "stop":
            self.tree.stop()
            self.project()
        elif key == "select" or self.focus != 0:
            return self.finish(self.m.commit(self.pi.value))
        else:
            return self.finish(self.m.activate(self.lb.sel))
        return self.app._CONTINUE

    def button_row(self, scr):
        x, y, w, h = self.geom(scr)
        labels = [i18n.t("file." + key) for key in self.buttons]
        if sum(display_width(t) + 6 for t in labels) > w:
            labels = [t[: max(1, w // len(labels) - 6)] for t in labels]
        return x, y + h - 2, w, labels

    # ---- geometry -----------------------------------------------------------
    def geom(self, scr):
        return self.win.rect(
            scr,
            min(
                max(68 if self.tree else 52, display_width(str(self.title)) + 8),
                max(24, scr.cols - 4),
            ),
            min(18, max(9, scr.rows - 4)),
        )

    def layout(self, scr):
        """``(x, y, w, h, list_y, list_h, path_y, filter_y)``."""
        x, y, w, h = self.geom(scr)
        extra = 1 if self.filters else 0
        filter_y = y + h - 3 if self.filters else None
        path_y = y + h - 3 - extra
        list_y = y + 2
        return x, y, w, h, list_y, max(1, path_y - list_y), path_y, filter_y

    def place(self, scr):
        x, _y, w, _h, list_y, list_h, path_y, filter_y = self.layout(scr)
        lb, pi, fs = self.lb, self.pi, self.fs
        lb.x, lb.y, lb.w, lb.h = x + 1, list_y, w - 2, list_h
        pi.x, pi.y, pi.w = x + 2, path_y, w - 4
        if filter_y is not None:
            fs.x, fs.y, fs.w = x + 2, filter_y, max(10, w - 4)

    # ---- draw -----------------------------------------------------------------
    def draw(self, scr):
        app, fs = self.app, self.fs
        x, y, w, h, _ly, _lh, _py, filter_y = self.layout(scr)
        pal = app.palette
        bg = _tpart(pal, "dialog", "bg")
        _frame(scr, x, y, w, h, self.title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", _tpart(pal, "dialog", "fg"), bg)
        scr.text(x + 2, y + 1, self.m.cwd, _tpart(pal, "dialog", "muted"), bg, 0,
                 clip=w - 4, ellipsis=True)
        self.place(scr)
        self.lb.draw(scr, app.palette, app, self.focus == 0)
        self.pi.draw(scr, app.palette, app, self.focus == 1)
        if filter_y is not None:
            scr.text(x + 2, filter_y, "Filter", _tpart(pal, "dialog", "label"), bg)
            fs.x = x + 2 + display_width("Filter") + 1
            fs.w = max(8, w - 4 - display_width("Filter") - 1)
            fs.sel = self.m.filter
            fs.draw(scr, app.palette, app, self.focus == 2)
        _draw_buttons(scr, *self.button_row(scr), self.focus - self.first_button, pal)

    # ---- events -----------------------------------------------------------------
    def open_filter(self):
        fs, m = self.fs, self.m
        idx = _nested(
            self.app,
            self.draw,
            lambda: self.app.popup_list(fs.x, fs.y + 1, fs.w, m.labels, m.filter),
        )
        if idx is not None and idx != m.filter:
            m.filter = idx
            self.rescan()

    def set_filter(self, step):
        self.m.filter = (self.m.filter + step) % max(1, len(self.m.pats))
        self.rescan()

    def handle_mouse(self, ev):
        stay = self.app._CONTINUE
        if ev[0] == "PASTE" and self.focus == 1:
            self.pi.on_paste(ev[1], self.app)
            self.remember()
            return stay
        if len(ev) < 3:
            return stay
        kind, mx, my = ev[:3]
        lb, pi, fs = self.lb, self.pi, self.fs
        if self.win.handle(ev, self.geom(self.app.screen)):
            self.last = None
            return stay
        if kind == "MOUSE_UP":
            lb.on_release(self.app, mx - lb.x, my - lb.y)
            return stay
        if kind != "MOUSE_DOWN":
            if kind != "MOUSE_MOVE":
                self.last = None
            if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and lb.y <= my < lb.y + lb.h:
                lb.on_wheel(-1 if kind == "MOUSE_WHEEL_UP" else 1, self.app)
                self.sync_path()
            elif kind == "MOUSE_DRAG" and self.focus == 0:
                lb.on_drag(self.app, mx - lb.x, my - lb.y)
                self.sync_path()
            return stay
        last, self.last = self.last, None
        if len(ev) > 3 and ev[3] != 0:
            return stay
        for left, right, row, i in _button_rects(*self.button_row(self.app.screen)):
            if row == my and left <= mx < right:
                return self.press(self.buttons[i], mouse=True)
        if lb.y <= my < lb.y + lb.h and lb.x <= mx < lb.x + lb.w:
            index = lb.top + my - lb.y
            if mx == lb.scrollbar_span()[0]:
                lb.on_click(self.app, mx - lb.x, my - lb.y)
                self.sync_path()
                return stay
            if not 0 <= index < len(lb.items):
                return stay
            self.focus = 0
            lb.sel = index
            self.sync_path()
            if self.tree:
                node, depth, action = self.nodes[index]
                if action or mx == lb.x + 1 + min(depth, 10) * 2:
                    return self.browse(toggle=True)
                path = node.path
            else:
                path = self.m.entry_path(index)
            identity = (self.generation, index, path, lb.top)
            now = time.monotonic()
            if last and last[0] == identity and now - last[1] <= self.app.DOUBLE_CLICK_SECS:
                return self.browse() if self.tree else self.finish(self.m.activate(index))
            self.last = identity, now
        elif my == pi.y and pi.x <= mx < pi.x + pi.w:
            self.focus = 1
            pi.on_click(self.app, mx - pi.x, 0)
        elif self.filters and my == fs.y:
            self.focus = 2
        return stay

    def remember(self):
        if self.m.mode == "save":
            self.leaf = os.path.basename(self.pi.value)

    def handle(self, ev):
        app, m, lb = self.app, self.m, self.lb
        self.place(app.screen)
        size = app.screen.cols, app.screen.rows
        if size != self.size or not isinstance(ev, tuple):
            self.size, self.last = size, None
        if isinstance(ev, tuple):
            return self.handle_mouse(ev)
        if (
            ev == "ESCAPE"
            and self.tree
            and self.tree.active
            and self.tree.active.state == "loading"
        ):
            return self.press("stop")
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        if ev in ("TAB", "BACKTAB"):
            self.focus = (self.focus + (1 if ev == "TAB" else -1)) % self.nfields
            return app._CONTINUE
        if self.focus >= self.first_button:
            if ev in ("ENTER", " "):
                return self.press(self.buttons[self.focus - self.first_button])
            return app._CONTINUE
        if self.focus == 0:
            if self.tree:
                node, depth, action = self.nodes[lb.sel]
                if ev in ("RIGHT", " ") or (action and ev == "ENTER"):
                    return self.browse()
                if ev == "LEFT":
                    if node.expanded:
                        self.tree.collapse(node)
                        self.project(node)
                    elif node.parent:
                        self.project(node.parent)
                    return app._CONTINUE
                if ev == "BACKSPACE":
                    return self.press("up")
                if ev == "ENTER":
                    return self.finish(m.commit(node.path))
            if ev == "ENTER":
                return self.finish(m.activate(lb.sel))
            if ev in ("RIGHT", " "):
                if m.rows and m.rows[lb.sel][2]:
                    self.enter_dir(m.entry_path(lb.sel))
                return app._CONTINUE
            if ev == "LEFT":
                self.enter_dir(os.path.dirname(m.cwd))
                return app._CONTINUE
            if lb.on_key(ev, app):
                self.sync_path()
            return app._CONTINUE
        if self.focus == 1:
            if ev == "ENTER":
                return self.finish(m.commit(self.pi.value))
            self.pi.on_key(ev, app)
            self.remember()
            return app._CONTINUE
        # filter field
        if ev in ("ENTER", " ", "DOWN"):
            self.open_filter()
        elif ev == "RIGHT":
            self.set_filter(1)
        elif ev == "LEFT":
            self.set_filter(-1)
        return app._CONTINUE


# ---------------------------------------------------------------------------
# command_palette
# ---------------------------------------------------------------------------
def command_palette(app, commands, title=None):
    """Modal fuzzy command list. Runs the chosen callback; returns None.

    ``commands`` is ``[(label, callback, keys), …]``; the third element (a
    key-hint string such as ``"Ctrl+S"``) is optional. A ``widgets_ext``
    ``SearchInput`` takes the query and a ``HighlightListBox`` shows the
    matches with the typed characters highlighted — that is exactly the pair
    those two classes were written for. Matching is ``fuzzy_score``: an
    ordered case-insensitive subsequence, best score first.

    ↑/↓/PgUp/PgDn/Home/End move the highlight, everything else types into the
    query, ENTER runs ``callback(app)`` and ESC dismisses. The callback runs
    **after** the modal loop has returned and the overlay is restored, so a
    command may itself open a dialog.

    No global binding is installed: the plan lists ``Ctrl+P`` / ``Ctrl+K`` as
    optional, and the runtime does not own the consumer's key map. Bind it
    where you build the app, e.g. from ``on_key`` or a menu item::

        app.command_palette([("Save", lambda a: save(a), "Ctrl+S")])
    """
    title = i18n.t("cmd.title") if title is None else title
    cmds = []
    for c in commands or []:
        c = tuple(c)
        cmds.append((str(c[0]), c[1] if len(c) > 1 else None,
                     str(c[2]) if len(c) > 2 and c[2] else ""))
    si = SearchInput(0, 0, w=10, placeholder=i18n.t("cmd.filter"))
    lb = HighlightListBox(0, 0, [], w=10, h=3)
    lb.frame = "none"
    lb.render = lambda item: ([(item[0], "text")] +
                              ([("  " + item[2], "textMuted")] if item[2] else []))
    state = {"idx": list(range(len(cmds)))}

    def refilter():
        state["idx"] = fuzzy_filter(si.value, [c[0] for c in cmds])
        lb.items = [cmds[i] for i in state["idx"]]
        lb.highlight = [ch for ch in si.value if not ch.isspace()]
        lb.sel, lb.top = 0, 0

    refilter()
    win = _Win(min_size=(24, 7))

    def geom(scr):
        return win.rect(scr, min(max(48, display_width(str(title)) + 8),
                                 max(24, scr.cols - 4)),
                        min(16, max(8, scr.rows - 4)))

    def place(scr):
        x, y, w, h = geom(scr)
        si.x, si.y, si.w = x + 2, y + 1, w - 4
        lb.x, lb.y, lb.w, lb.h = x + 1, y + 3, w - 2, max(1, h - 5)
        return x, y, w, h

    def draw(scr):
        x, y, w, h = place(scr)
        pal = app.palette
        bg = _tpart(pal, "dialog", "bg")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", _tpart(pal, "dialog", "fg"), bg)
        si.draw(scr, app.palette, app, True)
        scr.box_divider(x, y + 2, w, _tpart(pal, "dialog", "divider"), bg, "single")
        lb.draw(scr, app.palette, app, False)
        _hint(scr, x, y + h - 2, w, i18n.t("cmd.hint", n=len(lb.items), total=len(cmds)),
              pal=pal)

    def handle(ev):
        place(app.screen)
        if isinstance(ev, tuple):
            if len(ev) < 3:
                return app._CONTINUE        # ("PASTE", text): not a mouse event
            kind, mx, my = ev[0], ev[1], ev[2]
            if win.handle(ev, geom(app.screen)):
                return app._CONTINUE
            if kind == "MOUSE_DOWN" and lb.y <= my < lb.y + lb.h and lb.x <= mx < lb.x + lb.w:
                lb.on_click(app, mx - lb.x, my - lb.y)
            elif kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                lb.on_wheel(-1 if kind == "MOUSE_WHEEL_UP" else 1, app)
            return app._CONTINUE
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        if ev == "ENTER":
            if not lb.items:
                return app._CONTINUE
            return state["idx"][lb.sel]
        aid = list_id(app, ev)
        if aid is not None and aid != "list.activate":
            # move the selection directly: the inner list's own keys follow
            # the same keymap, so its canonical key may be rebound away
            new = _nav(LIST_KEY[aid], lb.sel, len(lb.items), max(1, lb.h - 1))
            if new is not None:
                lb.sel = new
            return app._CONTINUE
        before = si.value
        si.on_key(ev, app)
        if si.value != before:
            refilter()
        return app._CONTINUE

    chosen = app.modal(handle, draw)
    if chosen is not None and 0 <= chosen < len(cmds):
        cb = cmds[chosen][1]
        if cb:
            cb(app)
    return None


# ---------------------------------------------------------------------------
# help_popup
# ---------------------------------------------------------------------------
def help_popup(app, lines, title=None):
    """Boxed popup of arbitrary text lines, dismissed by any key. Returns None.

    The keyboard-fallback sibling of Group D's ``App.show_tooltip``: the same
    "put something on screen, run ``modal`` with a handler that finishes on
    the first event" shape, for text that is bigger than a tooltip. It claims
    ``app.overlay`` (a tooltip does not) because it is a real popup, and it
    leaves ``show_tooltip`` / ``tooltip_key`` untouched.

    When the text does not fit, ↑/↓/PgUp/PgDn/Home/End scroll and only other
    keys dismiss; a footer on the bottom border says so. Text that fits is
    dismissed by literally any key or click.
    """
    title = i18n.t("help.title") if title is None else title
    lines = _lines_of(lines)
    state = {"top": 0}
    win = _Win()

    def geom(scr):
        w = max(max((display_width(l) for l in lines), default=0) + 4,
                display_width(str(title)) + 8, 24)
        return win.rect(scr, w, len(lines) + 2)

    def vis_rows(scr):
        return max(1, geom(scr)[3] - 2)

    def draw(scr):
        x, y, w, h = geom(scr)
        vis = h - 2
        pal = app.palette
        fg, bg = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "bg")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, vis, " ", fg, bg)
        state["top"] = max(0, min(state["top"], max(0, len(lines) - vis)))
        for r in range(vis):
            i = state["top"] + r
            if i >= len(lines):
                break
            scr.text(x + 2, y + 1 + r, lines[i], fg, bg, 0,
                     clip=w - 4, ellipsis=True)
        if len(lines) > vis:
            scr.text_center(x, y + h - 1, w, " " + i18n.t("help.footer") + " ",
                            _tpart(pal, "dialog", "muted"), bg)

    def handle(ev):
        if isinstance(ev, tuple) and win.handle(ev, geom(app.screen)):
            return app._CONTINUE
        vis = vis_rows(app.screen)
        if len(lines) > vis and isinstance(ev, str):
            aid = list_id(app, ev)
            if aid == "list.down":
                state["top"] += 1
                return app._CONTINUE
            if aid == "list.up":
                state["top"] -= 1
                return app._CONTINUE
            if aid == "list.page_down":
                state["top"] += vis
                return app._CONTINUE
            if aid == "list.page_up":
                state["top"] -= vis
                return app._CONTINUE
            if aid == "list.home":
                state["top"] = 0
                return app._CONTINUE
            if aid == "list.end":
                state["top"] = len(lines)
                return app._CONTINUE
        return None

    app.modal(handle, draw)
    return None


# ---------------------------------------------------------------------------
# keys_dialog
# ---------------------------------------------------------------------------
def keys_dialog(app, title=None, save=True, app_name=None, path=None):
    """Modal list of the actions and their keys, with rebinding. Returns
    True when a binding changed.

    Rows are the app's own actions and those of every widget class known
    to have some, one block per group, each with the keys that run it now.
    A ``*`` marks an action the user has overridden, a ``!`` (and the
    danger colour) one whose key also runs another action that can be live
    at the same time (``Keymap.conflicts``); the line above the hint names
    the other action for the selected row.

    ============== ==========================================================
    ↑ ↓ PgUp PgDn  move
    Enter          press the new key: it replaces the action's keys
    ``+``          press a key that is added to the action's keys
    Delete         leave the action without a key
    ``r``          back to the default (drops the override)
    Esc            close
    ============== ==========================================================

    While a key is awaited, the first key pressed is taken as it is (Esc
    cancels). More keys within ``Keymap.CHORD_TIMEOUT`` seconds make a
    chord (at most ``actions.MAX_CHORD``); Enter, the timeout or the last
    possible key ends it.

    On close, when something changed and ``save`` is true, the overrides
    are written to the application's config block
    (``App.save_keys(app_name, path)``); that needs an application name
    (``app_name`` or ``App.config_name``), without one the changes last
    for the session. The changes apply at once either way.
    """
    from . import actions as _actions
    title = i18n.t("keys.title") if title is None else title
    km = app._keys_fresh()
    reg = app.actions
    before = km.overrides()
    rows = []                           # (action | None, group title | None)
    for group, acts in reg.groups(reg.all()):
        rows.append((None, app.group_title(group)))
        for a in acts:
            rows.append((a, None))
    picks = [i for i, r in enumerate(rows) if r[0] is not None]
    state = {"pick": 0, "top": 0, "capture": None, "add": False, "timer": None,
             "msg": "", "clash": None}
    hint = i18n.t("keys.hint")
    win = _Win(min_size=(40, 8))

    def cls_of(a):
        return a.kind if (a.scope == "widget" and isinstance(a.kind, type)) else None

    def keys_of(a):
        return km._keys(a, cls_of(a))

    def clashes():
        """``{action id: [(key, other ids)]}``, computed after each change."""
        if state["clash"] is None:
            table = {}
            for key, _scope, _cls, ids in km.conflicts():
                for i in ids:
                    table.setdefault(i, []).append((key, [o for o in ids if o != i]))
            state["clash"] = table
        return state["clash"]

    def current():
        return rows[picks[state["pick"]]][0] if picks else None

    def clash_text(a):
        got = clashes().get(a.id)
        if not got:
            return ""
        key, others = got[0]
        names = []
        for o in others:
            other = reg.get(o)
            names.append(other.title() if other is not None else o)
        return i18n.t("keys.conflict", key=app.key_text(key), other=", ".join(names))

    def changed():
        state["clash"] = None
        a = current()
        state["msg"] = clash_text(a) if a is not None else ""
        app.invalidate()

    def stop_timer():
        timer, state["timer"] = state["timer"], None
        if timer is not None:
            timer.cancel()

    def commit():
        """End the capture: bind what was typed."""
        stop_timer()
        seq, state["capture"] = state["capture"], None
        a = current()
        if not seq or a is None:
            app.invalidate()
            return
        key = " ".join(seq)
        if not _actions.valid_key(key):
            state["msg"] = i18n.t("keys.invalid", key=key)
            app.invalidate()
            return
        key = _actions.check_key(key)
        new = (keys_of(a) + (key,)) if state["add"] else (key,)
        km.bind(a.id, list(dict.fromkeys(new)))
        changed()

    def geom(scr):
        w = min(max(56, display_width(hint) + 4, display_width(str(title)) + 8),
                max(24, scr.cols - 4))
        h = min(len(rows) + 5, max(8, scr.rows - 4))
        return win.rect(scr, w, h)

    def vis_rows(scr):
        return max(1, geom(scr)[3] - 5)

    def draw(scr):
        x, y, w, h = geom(scr)
        vis = h - 5
        pal = app.palette
        d_fg, d_bg = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "bg")
        accent, hot = _tpart(pal, "dialog", "accent"), _tpart(pal, "dialog", "hotkey")
        sel_fg, sel_bg = _tpart(pal, "dialog", "selFg"), _tpart(pal, "dialog", "selBg")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", d_fg, d_bg)
        sel = picks[state["pick"]] if picks else -1
        top = state["top"]
        if sel >= 0:
            if sel - 1 < top:
                top = max(0, sel - 1)       # keep the group title in view
            if sel >= top + vis:
                top = sel - vis + 1
        state["top"] = top = max(0, min(top, max(0, len(rows) - vis)))
        clash = clashes()
        for r in range(vis):
            i = top + r
            if i >= len(rows):
                break
            a, head = rows[i]
            yy = y + 1 + r
            if a is None:
                scr.text(x + 2, yy, head, accent, d_bg, BOLD, clip=w - 4, ellipsis=True)
                continue
            on = i == sel
            bad = a.id in clash
            fg = sel_fg if on else ("danger" if bad else d_fg)
            bg = sel_bg if on else d_bg
            scr.fill(x + 1, yy, w - 2, 1, " ", fg, bg)
            if on and state["capture"] is not None:
                keys = " ".join(app.key_text(k) for k in state["capture"]) + " …"
            else:
                keys = ", ".join(app.key_text(k) for k in keys_of(a))
            mark = ("!" if bad else " ") + ("*" if km.is_overridden(a.id) else " ")
            kw = min(display_width(keys), max(0, w - 12))
            scr.text(x + 2, yy, mark + " " + a.title(), fg, bg, BOLD if on else 0,
                     clip=max(1, w - 6 - kw), ellipsis=True)
            if keys:
                scr.text(x + w - 2 - kw, yy, keys, fg if on else ("danger" if bad else hot),
                         bg, 0, clip=kw, ellipsis=True)
        scr.box_divider(x, y + h - 4, w, _tpart(pal, "dialog", "divider"), d_bg, "single")
        if state["capture"] is not None:
            line, role = i18n.t("keys.press"), accent
        else:
            line, role = state["msg"], "danger"
        if line:
            scr.text(x + 2, y + h - 3, line, role, d_bg, 0, clip=w - 4, ellipsis=True)
        _hint(scr, x, y + h - 2, w, hint, pal=pal)

    def move(pick):
        pick = max(0, min(len(picks) - 1, pick))
        if pick != state["pick"]:
            state["pick"] = pick
            a = current()
            state["msg"] = clash_text(a) if a is not None else ""

    def handle(ev):
        if isinstance(ev, tuple):
            if len(ev) < 3:
                return app._CONTINUE        # ("PASTE", text): not a mouse event
            kind, mx, my = ev[0], ev[1], ev[2]
            x, y, w, h = geom(app.screen)
            if win.handle(ev, (x, y, w, h)):
                return app._CONTINUE
            if state["capture"] is not None:
                return app._CONTINUE
            if kind == "MOUSE_DOWN":
                i = state["top"] + my - y - 1
                if x < mx < x + w - 1 and 0 <= my - y - 1 < h - 5 and i in picks:
                    move(picks.index(i))
            elif kind == "MOUSE_WHEEL_UP":
                move(state["pick"] - 1)
            elif kind == "MOUSE_WHEEL_DOWN":
                move(state["pick"] + 1)
            return app._CONTINUE
        if not isinstance(ev, str) or ev in ("FOCUS_IN", "FOCUS_OUT"):
            return app._CONTINUE
        seq = state["capture"]
        if seq is not None:                 # a key is awaited
            if ev == "ESCAPE" or ev == "EOF":
                stop_timer()
                state["capture"] = None
                return app._CONTINUE
            if seq and ev == "ENTER":
                commit()
                return app._CONTINUE
            if ev == "SHIFT_TAB":
                ev = "BACKTAB"
            seq.append(ev)
            stop_timer()
            if len(seq) >= _actions.MAX_CHORD or ev == " ":
                commit()
            else:
                state["timer"] = app.call_later(km.CHORD_TIMEOUT, commit)
            return app._CONTINUE
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C", "EOF"):
            return None
        a = current()
        new = _nav(ev, state["pick"], len(picks), vis_rows(app.screen))
        if new is not None:
            move(new)
        elif a is None:
            pass
        elif ev == "ENTER" or ev == "+":
            state["capture"] = []
            state["add"] = ev == "+"
            state["msg"] = ""
        elif ev in ("DELETE", "BACKSPACE"):
            km.unbind(a.id)
            changed()
        elif ev in ("r", "R"):
            km.reset(a.id)
            changed()
        return app._CONTINUE

    a0 = current()
    if a0 is not None:
        state["msg"] = clash_text(a0)
    try:
        app.modal(handle, draw)
    finally:
        stop_timer()
    did = km.overrides() != before
    if did and save and (app_name or app.config_name):
        try:
            app.save_keys(app_name, path)
        except OSError as e:
            app.toast(i18n.t("keys.save_failed", error=str(e)), role="danger")
    return did


# ---------------------------------------------------------------------------
# form_dialog
# ---------------------------------------------------------------------------
_FIELD_KINDS = ("text", "password", "check", "radio", "combo", "path", "label")
_TEXT_KINDS = ("text", "password", "combo", "path")


def form_dialog(app, title, fields, *, buttons=None, validate=None):
    """Modal form. Returns a dict of the values, or None when cancelled.

    ``fields`` is a list of dicts, one per field, top to bottom. Every field
    but a ``label`` has a unique ``id`` (not ``"button"``), a ``kind``, a
    ``label`` and an optional ``value``; ``disabled`` True shows it muted and
    skips it (its value is still returned).

    ============ ============================================================
    kind         value and extra keys
    ============ ============================================================
    ``text``     str; ``masked`` True draws bullets
    ``password`` str, masked
    ``check``    bool
    ``radio``    ``choices``: list of ``(value, text)`` or plain strings
    ``combo``    str, free text; ``history``: list of strings, newest first
    ``path``     str; ``complete(text) -> [full replacement, ...]``; None or an
                 exception from it means no completions
    ``label``    a text line of the form, no ``id``: ``label`` is the text
    ============ ============================================================

    ``buttons`` is a list of ``(key, text)`` pairs or plain strings, by
    default ``ok`` and ``cancel``. The result is ``{id: value, ...,
    "button": key}``; the key ``"cancel"`` and Esc return None. Enter in a
    field presses the first button that is not ``"cancel"``.

    ``validate(result)`` runs before the dialog closes; an error text keeps
    it open and is shown above the buttons.

    Tab / Shift-Tab move through fields and buttons, Up / Down too (in a
    ``combo`` or ``path`` field Down opens the list: the history, or the
    completions of ``complete``), Left / Right / Space change a radio group,
    Space toggles a check box. With the mouse: click a field, a choice, a
    button or the ``▾`` of a list field; drag the title to move the box."""
    return _FormDialog(app, title, fields, buttons, validate).run()


class _FormDialog:
    """The modal behind ``form_dialog``."""

    def __init__(self, app, title, fields, buttons, validate):
        self.app, self.title, self.validate = app, str(title), validate
        if buttons is None:
            buttons = (("ok", i18n.t("dialog.ok")), ("cancel", i18n.t("dialog.cancel")))
        pairs = [(b, b) if isinstance(b, str) else (b[0], b[1]) for b in buttons]
        if not pairs:
            raise ValueError("form_dialog needs at least one button")
        self.keys = [k for k, _ in pairs]
        self.buttons = [str(t) for _, t in pairs]
        self.fields = [self._field(f) for f in fields]
        ids = [f["id"] for f in self.fields if f["kind"] != "label"]
        if len(set(ids)) != len(ids) or "button" in ids:
            raise ValueError("form_dialog: field ids must be unique and not 'button'")
        #: what Tab walks: ("field", index) then ("button", index)
        self.stops = [("field", i) for i, f in enumerate(self.fields)
                      if f["kind"] != "label" and not f.get("disabled")]
        self.stops += [("button", i) for i in range(len(self.buttons))]
        self.at = 0
        self.error = None
        self.top = 0                    # first body row shown
        self.follow = True              # scroll to the focused field
        self.win = _Win()

    @staticmethod
    def _field(spec):
        f = dict(spec)
        kind = f.get("kind")
        if kind not in _FIELD_KINDS:
            raise ValueError("form_dialog: unknown field kind %r" % (kind,))
        f["label"] = str(f.get("label", ""))
        if kind == "label":
            f["id"] = None
            return f
        if f.get("id") is None:
            raise ValueError("form_dialog: a %r field needs an id" % (kind,))
        if kind in _TEXT_KINDS:
            value = f.get("value")
            f["input"] = TextInput(0, 0, w=10, value="" if value is None else str(value),
                                   masked=kind == "password" or bool(f.get("masked")))
        elif kind == "check":
            f["value"] = bool(f.get("value"))
        else:
            f["choices"] = [(c, c) if isinstance(c, str) else (c[0], c[1])
                            for c in f.get("choices") or ()]
            if not f["choices"]:
                raise ValueError("form_dialog: radio %r has no choices" % (f["id"],))
            values = [v for v, _ in f["choices"]]
            f["index"] = values.index(f["value"]) if f.get("value") in values else 0
        return f

    def values(self):
        out = {}
        for f in self.fields:
            kind = f["kind"]
            if kind in _TEXT_KINDS:
                out[f["id"]] = f["input"].value
            elif kind == "check":
                out[f["id"]] = f["value"]
            elif kind == "radio":
                out[f["id"]] = f["choices"][f["index"]][0]
        return out

    def press(self, i):
        key = self.keys[i]
        if key == "cancel":
            return None
        result = self.values()
        result["button"] = key
        if self.validate is not None:
            self.error = self.validate(dict(result))
            if self.error:
                return self.app._CONTINUE
        return result

    # ---- layout -------------------------------------------------------------
    def _label_w(self, inner):
        lw = max([display_width(f["label"]) for f in self.fields
                  if f["kind"] != "label"] + [0])
        return min(lw, max(0, inner // 2))

    def layout(self, scr):
        """``(x, y, w, h, rows, spots)``. ``rows`` is one ``(field, choice)``
        per body row; ``spots`` maps a row to its value columns."""
        hint = i18n.t("dialog.input.hint")
        want = max(56, display_width(self.title) + 8, display_width(hint) + 4,
                   sum(display_width(b) + 6 for b in self.buttons))
        for f in self.fields:
            if f["kind"] == "label":
                want = max([want] + [min(100, display_width(t) + 4)
                                     for t in _lines_of(f["label"])])
        w = min(want, max(20, scr.cols - 2))
        inner = w - 4
        lw = self._label_w(inner)
        room = max(4, inner - lw - 1)
        rows = []
        for f in self.fields:
            if f["kind"] == "label":
                rows.extend((f, t) for t in _lines_of(f["label"]))
            elif (f["kind"] == "radio"
                  and sum(display_width(str(t)) + 6 for _, t in f["choices"]) - 2 > room):
                f["tall"] = True
                rows.extend((f, j) for j in range(len(f["choices"])))
            else:
                f["tall"] = False
                rows.append((f, None))
        x, y, w, h = self.win.rect(scr, w, len(rows) + 5)
        return x, y, w, h, rows, (x + 3 + lw, max(4, w - 5 - lw), lw)

    def _visible(self, rows, h):
        """Clamp ``top``; keep the focused field's rows in view."""
        vis = max(1, h - 5)
        kind, i = self.stops[self.at]
        if kind == "field" and self.follow:
            f = self.fields[i]
            mine = [r for r, (g, j) in enumerate(rows)
                    if g is f and (not f["tall"] or j == f["index"])]
            if mine:
                self.top = max(min(self.top, mine[0]), mine[0] - vis + 1)
        self.top = max(0, min(self.top, len(rows) - vis))
        return vis

    @staticmethod
    def _choice_spans(f, cx):
        """``[(x0, x1, index, text), ...]`` of a one-row radio group."""
        out = []
        for j, (_v, t) in enumerate(f["choices"]):
            s = "(%s) %s" % ("•" if j == f["index"] else " ", t)
            out.append((cx, cx + display_width(s), j, s))
            cx += display_width(s) + 2
        return out

    # ---- draw -----------------------------------------------------------------
    def draw(self, scr):
        app = self.app
        pal = app.palette
        x, y, w, h, rows, (cx, cw, lw) = self.layout(scr)
        vis = self._visible(rows, h)
        bg = _tpart(pal, "dialog", "bg")
        fg, dim = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "dim")
        muted, accent = _tpart(pal, "dialog", "muted"), _tpart(pal, "dialog", "accent")
        label = _tpart(pal, "dialog", "label")
        _frame(scr, x, y, w, h, self.title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        kind, at = self.stops[self.at]
        focused = self.fields[at] if kind == "field" else None
        for r in range(vis):
            if self.top + r >= len(rows):
                break
            f, j = rows[self.top + r]
            yy = y + 1 + r
            if f["kind"] == "label":
                scr.text(x + 2, yy, j, dim, bg, 0, clip=w - 4, ellipsis=True)
                continue
            on = f is focused
            off = f.get("disabled")
            if not j:
                scr.text(x + 2, yy, f["label"], muted if off else (accent if on else label),
                         bg, BOLD if on else 0, clip=lw, ellipsis=True)
            role = muted if off else (accent if on else fg)
            k = f["kind"]
            if k in _TEXT_KINDS:
                ti = f["input"]
                listed = k in ("combo", "path")
                ti.x, ti.y, ti.w = cx, yy, max(2, cw - (2 if listed else 0))
                ti.draw(scr, pal, app, on)
                if listed:
                    scr.put(cx + cw - 1, yy, "▾", role, bg)
            elif k == "check":
                scr.text(cx, yy, "[%s]" % ("x" if f["value"] else " "), role, bg,
                         BOLD if on else 0)
            elif f["tall"]:
                sel = j == f["index"]
                scr.text(cx, yy, "(%s) %s" % ("•" if sel else " ", f["choices"][j][1]),
                         role if sel else (muted if off else dim), bg,
                         BOLD if on and sel else 0, clip=cw, ellipsis=True)
            else:
                for x0, _x1, i, s in self._choice_spans(f, cx):
                    sel = i == f["index"]
                    scr.text(x0, yy, s, role if sel else (muted if off else dim), bg,
                             BOLD if on and sel else 0, clip=max(0, cx + cw - x0))
        if self.top > 0:
            scr.put(x + w - 2, y + 1, "▲", muted, bg)
        if self.top + vis < len(rows):
            scr.put(x + w - 2, y + vis, "▼", muted, bg)
        if self.error:
            scr.text(x + 2, y + h - 4, str(self.error), "danger", bg, 0, clip=w - 4,
                     ellipsis=True)
        _draw_buttons(scr, x, y + h - 3, w, self.buttons, at if kind == "button" else -1,
                      pal)
        _hint(scr, x, y + h - 2, w, i18n.t("dialog.input.hint"), pal=pal)

    # ---- events -----------------------------------------------------------------
    def run(self):
        return self.app.modal(self.handle, self.draw)

    def move(self, d):
        self.at = (self.at + d) % len(self.stops)
        self.follow = True

    def focus_field(self, f):
        for i, (kind, j) in enumerate(self.stops):
            if kind == "field" and self.fields[j] is f:
                self.at = i

    def set_text(self, ti, text):
        ti._snapshot()
        ti.value, ti.caret, ti.sel_anchor = text, len(text), None
        self.error = None

    def open_list(self, f):
        """The history of a combo, or the completions of a path field."""
        from .menus import _PopupMenu
        ti = f["input"]
        if f["kind"] == "combo":
            found = [str(s) for s in f.get("history") or ()]
        else:
            complete = f.get("complete")
            try:
                found = [str(s) for s in (complete(ti.value) or ())] if complete else []
            except Exception:           # noqa: BLE001 - the caller's callback
                found = []
            if len(found) == 1:
                self.set_text(ti, found[0])
                return
            common = os.path.commonprefix(found) if found else ""
            if len(common) > len(ti.value) and common.startswith(ti.value):
                self.set_text(ti, common)
                return
        if not found:
            return
        self.draw(self.app.screen)      # the field's place, on this screen
        pick = _PopupMenu(self.app, ti.x, ti.y + 1, [{"label": s} for s in found],
                          hot=False, min_w=ti.w + 2, max_rows=8, above=ti.y).run()
        if pick is not None:
            self.set_text(ti, pick["label"])

    def handle(self, ev):
        app = self.app
        cont = app._CONTINUE
        kind, at = self.stops[self.at]
        f = self.fields[at] if kind == "field" else None
        if not isinstance(ev, tuple) or ev[0] == "PASTE":
            self.follow = True          # typing shows the field it goes into
        if isinstance(ev, tuple):
            if ev[0] == "PASTE":
                if f is not None and f["kind"] in _TEXT_KINDS:
                    f["input"].on_paste(str(ev[1]), app)
                    self.error = None
                return cont
            return self.mouse(ev)
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        if ev == "TAB":
            self.move(1)
            return cont
        if ev in ("BACKTAB", "SHIFT_TAB"):
            self.move(-1)
            return cont
        if f is None:
            if ev in ("ENTER", " "):
                return self.press(at)
            if ev in ("LEFT", "UP"):
                self.move(-1)
            elif ev in ("RIGHT", "DOWN"):
                self.move(1)
            return cont
        k = f["kind"]
        if ev == "ENTER":
            default = next((i for i, key in enumerate(self.keys) if key != "cancel"), 0)
            return self.press(default)
        if ev == "DOWN" and k in ("combo", "path"):
            self.open_list(f)
        elif ev == "DOWN":
            self.move(1)
        elif ev == "UP":
            self.move(-1)
        elif k == "radio":
            if ev in ("LEFT", "RIGHT", " "):
                f["index"] = (f["index"] + (-1 if ev == "LEFT" else 1)) % len(f["choices"])
                self.follow, self.error = True, None
        elif k == "check":
            if ev == " ":
                f["value"] = not f["value"]
                self.error = None
        else:
            before = f["input"].value
            f["input"].on_key(ev, app)
            if f["input"].value != before:
                self.error = None
        return cont

    def mouse(self, ev):
        app = self.app
        cont = app._CONTINUE
        if len(ev) < 3:
            return cont
        kind, mx, my = ev[0], ev[1], ev[2]
        x, y, w, h, rows, (cx, cw, _lw) = self.layout(app.screen)
        if self.win.handle(ev, (x, y, w, h)):
            return cont
        if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            self.follow = False
            self.top += -1 if kind == "MOUSE_WHEEL_UP" else 1
            self._visible(rows, h)
            return cont
        stop, at = self.stops[self.at]
        if kind == "MOUSE_DRAG":
            f = self.fields[at] if stop == "field" else None
            if f is not None and f["kind"] in _TEXT_KINDS:
                ti = f["input"]
                ti.on_drag(app, mx - ti.x, 0)
            return cont
        if kind != "MOUSE_DOWN" or (len(ev) > 3 and ev[3] not in (0, None)):
            return cont
        for x0, x1, by, i in _button_rects(x, y + h - 3, w, self.buttons):
            if my == by and x0 <= mx < x1:
                return self.press(i)
        r = my - y - 1
        if not (x < mx < x + w - 1 and 0 <= r < h - 5 and self.top + r < len(rows)):
            return cont
        f, j = rows[self.top + r]
        if f["kind"] == "label" or f.get("disabled"):
            return cont
        self.focus_field(f)
        self.follow = False
        k = f["kind"]
        if k in ("combo", "path") and mx == cx + cw - 1:
            self.open_list(f)
        elif k in _TEXT_KINDS:
            ti = f["input"]
            ti.x, ti.y = cx, y + 1 + r
            ti.w = max(2, cw - (2 if k in ("combo", "path") else 0))
            if ti.x <= mx < ti.x + ti.w:
                ti.on_click(app, mx - ti.x, 0)
        elif k == "check":
            f["value"] = not f["value"]
            self.error = None
        elif f["tall"]:
            f["index"], self.error = j, None
        else:
            for x0, x1, i, _s in self._choice_spans(f, cx):
                if x0 <= mx < x1:
                    f["index"], self.error = i, None
        return cont


# ---------------------------------------------------------------------------
# progress_dialog
# ---------------------------------------------------------------------------
def progress_dialog(app, title, *, on_cancel, on_pause=None, on_background=None):
    """Show a progress box and return at once: a ``ProgressDialog``.

    The caller's code goes on, and so do timers, ``post()``ed work and worker
    threads; while the box is shown it takes the keys and the mouse. A button
    exists for each callback given, and Cancel always:

    ``on_cancel(app)``          Cancel or Esc; the box stays until ``close()``
    ``on_pause(app, paused)``   Pause / Resume, ``paused`` the new state
    ``on_background(app)``      Background; the box is hidden first and
                                ``show()`` brings it back

    ::

        box = dialogs.progress_dialog(app, "Copying", on_cancel=job.stop)
        box.update("a.bin", done, total, speed=rate, eta=left,
                   file_done=n, file_total=size)
        box.close()
    """
    dlg = ProgressDialog(app, title, on_cancel, on_pause, on_background)
    dlg.show()
    return dlg


def _number(v):
    """Is ``v`` a finite number that is not negative (one to be shown)?"""
    try:
        return v is not None and math.isfinite(v) and v >= 0
    except (TypeError, ValueError, OverflowError):
        return False


def _hook(app, name, make):
    """Chain ``make(previous)`` onto the app's hook ``name``; ``_unhook``
    takes it out again."""
    prev = getattr(app, name)
    fn = make(prev)
    fn._progress_prev, fn._progress_dead = prev, False
    setattr(app, name, fn)
    return fn


def _unhook(app, name, fn):
    """Put back what was there before ``fn``. A hook someone chained above it
    keeps calling it: it then only passes on."""
    fn._progress_dead = True
    while getattr(getattr(app, name), "_progress_dead", False):
        setattr(app, name, getattr(app, name)._progress_prev)


def _fmt_bytes(n):
    units = i18n.t("units.bytes").split("|")
    n = float(n)
    i = 0
    while abs(n) >= 1024.0 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    return ("%d %s" if i == 0 else "%.1f %s") % (n, units[i])


def _fmt_secs(sec):
    sec = int(sec)
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


class ProgressDialog(Widget):
    """The box of ``progress_dialog``: an overlay widget over the whole screen
    that paints only itself. It is added last to ``app.widgets`` (the mouse
    meets it first) and to the app's blockers (keys meet it first), the way
    ``App.loading``'s overlay is, so no modal loop runs and nothing waits. A
    modal dialog opened meanwhile is drawn above it and gets the input.

    ``update``, ``close``, ``show`` and ``hide`` are safe from any thread."""

    kind = "progressdialog"

    def __init__(self, app, title, on_cancel, on_pause=None, on_background=None):
        super().__init__(0, 0, 1, 1, focusable=False)
        self.app, self.title = app, str(title)
        self.on_cancel, self.on_pause = on_cancel, on_pause
        self.on_background = on_background
        self.text = ""
        self.done = self.total = self.file_done = self.file_total = None
        self.speed = self.eta = None
        self.paused = False
        self.shown = False
        self.closed = False
        self.actions_ = [a for a, fn in (("pause", on_pause), ("background", on_background))
                         if fn is not None] + ["cancel"]
        self.sel = 0
        self.win = _Win()
        self._hooks = ()

    # ---- the caller's side ----------------------------------------------------
    def _run(self, fn):
        if self.app._off_loop():
            self.app.post(fn)
        else:
            fn()

    def update(self, text, done, total, speed=None, eta=None, *, file_done=None,
               file_total=None):
        """New numbers: ``text`` names the current item, ``done`` of ``total``
        fills the total bar, ``file_done`` of ``file_total`` the bar of the
        current file. ``speed`` is bytes per second, ``eta`` seconds; None
        leaves it out. A ``total`` of None or 0 leaves its bar empty."""
        def go():
            self.text = str(text)
            self.done, self.total = done, total
            self.speed, self.eta = speed, eta
            self.file_done, self.file_total = file_done, file_total
            self._keep_on_top()
            self.app.invalidate()
        self._run(go)

    def close(self):
        """Take the box down for good. Idempotent."""
        def go():
            self.closed = True
            self._detach()
        self._run(go)

    def hide(self):
        """Take the box down; ``update`` goes on working and ``show`` brings
        it back (what the Background button does)."""
        self._run(self._detach)

    def show(self):
        def go():
            if self.shown or self.closed:
                return
            app = self.app
            self.shown = True
            self.w, self.h = app.screen.cols, app.screen.rows
            app.add(self)
            app._blockers = list(app._blockers) + [self]
            self._hooks = (("mouse_capture", _hook(app, "mouse_capture", self._mouse_hook)),
                           ("before_draw", _hook(app, "before_draw", self._draw_hook)))
            app.invalidate()
        self._run(go)

    def _detach(self):
        if not self.shown:
            return
        app = self.app
        self.shown = False
        for name, fn in self._hooks:
            _unhook(app, name, fn)
        self._hooks = ()
        if self in app.widgets:
            app.widgets.remove(self)
        app._blockers = [b for b in app._blockers if b is not self]
        app.invalidate()

    def _mouse_hook(self, prev):
        def capture(app, ev):
            if prev is not None:
                ev = prev(app, ev)
            if ev is None or capture._progress_dead:
                return ev
            return self._filter(app, ev)
        return capture

    def _draw_hook(self, prev):
        def before_draw(app, scr):
            if prev is not None:
                prev(app, scr)
            if not before_draw._progress_dead:
                self._keep_on_top()
        return before_draw

    def _filter(self, app, ev):
        """``ev``, or None for a mouse event that is outside the box: the menu
        bar answers clicks before any widget, so they are stopped here. A
        dialog or menu opened over the box gets everything."""
        boxes = [b for b in app._blockers if isinstance(b, ProgressDialog)]
        if app.overlay is not None or not boxes or boxes[-1] is not self:
            return ev
        kind, mx, my = ev[0], ev[1], ev[2]
        # a drag and its release belong to the widget that saw the press
        if kind == "MOUSE_DRAG" or (kind == "MOUSE_UP" and app._drag is not None):
            return ev
        x, y, w, h = self._rect(app.screen)
        if (x <= mx < x + w and y <= my < y + h
                and not (kind == "MOUSE_DOWN" and app._menubar_hit(mx, my) is not None)):
            return ev
        return None

    def _keep_on_top(self):
        """Keep the box in ``app.widgets`` (a page switch replaces the list)
        and above every widget that is not itself an overlay blocking keys."""
        if not self.shown:
            return
        app = self.app
        widgets = app.widgets
        if self not in widgets:
            app.add(self)
            app.invalidate()
        elif any(w not in app._blockers for w in widgets[widgets.index(self) + 1:]):
            widgets.remove(self)
            widgets.append(self)
            app.invalidate()

    # ---- buttons --------------------------------------------------------------
    def _labels(self):
        names = {"pause": i18n.t("dialog.resume" if self.paused else "dialog.pause"),
                 "background": i18n.t("dialog.background"),
                 "cancel": i18n.t("dialog.cancel")}
        return [names[a] for a in self.actions_]

    def press(self, action):
        """Do what the button ``"pause"``, ``"background"`` or ``"cancel"``
        does."""
        app = self.app
        if action == "cancel":
            self.on_cancel(app)
        elif action == "pause" and self.on_pause is not None:
            self.paused = not self.paused
            self.on_pause(app, self.paused)
        elif action == "background" and self.on_background is not None:
            self.hide()
            self.on_background(app)
        app.invalidate()

    # ---- input (the app calls these) -------------------------------------------
    def blocks(self, app):
        return True

    def on_key(self, key, app):
        self._keep_on_top()
        n = len(self.actions_)
        if key in ("ENTER", " "):
            self.press(self.actions_[self.sel])
        elif key == "ESCAPE":
            self.press("cancel")
        elif key in ("TAB", "RIGHT", "DOWN"):
            self.sel = (self.sel + 1) % n
        elif key in ("BACKTAB", "SHIFT_TAB", "LEFT", "UP"):
            self.sel = (self.sel - 1) % n
        app.invalidate()
        return True

    def on_wheel(self, d, app):
        return True

    def on_click(self, app, lx, ly, btn=0):
        # no second click makes an ENTER here: that would press a button
        app._last_click = None
        if btn not in (0, None):
            return
        x, y, w, h = self._rect(app.screen)
        if self.win.handle(("MOUSE_DOWN", lx, ly), (x, y, w, h)):
            return
        for x0, x1, i, _text in self._button_row(x, w):
            if ly == y + h - 2 and x0 <= lx < x1:
                self.sel = i
                self.press(self.actions_[i])
                return

    def on_drag(self, app, lx, ly):
        self.win.handle(("MOUSE_DRAG", lx, ly), self._rect(app.screen))
        app.invalidate()

    def on_release(self, app, lx, ly):
        self.win.handle(("MOUSE_UP", lx, ly), self._rect(app.screen))

    # ---- drawing ----------------------------------------------------------------
    def _rect(self, scr):
        """The box: eight rows, kept inside the page (never under the menu or
        the status row) and, on a small screen, shrunk to it."""
        _px, py, _pw, ph = self.app.page_rect()
        if ph < 3:
            py, ph = 0, scr.rows
        labels = self._labels()
        w = max(60, display_width(self.title) + 8,
                sum(display_width(t) + 6 for t in labels))
        w = min(w, max(20, scr.cols - 4), scr.cols)
        x, y, w, h = self.win.rect(scr, w, min(8, ph))
        return x, max(py, min(y, py + ph - h)), w, h

    def _button_row(self, x, w):
        """``[(x0, x1, index, text), ...]`` of the buttons, inside the border:
        the gaps go first, then the labels are shortened."""
        labels = self._labels()
        n, inner = len(labels), max(0, w - 2)
        widths = [display_width(t) + 4 for t in labels]
        gap = 2
        if sum(widths) + gap * (n - 1) > inner:
            gap = 0
        slot = inner // n if sum(widths) > inner else None
        texts = []
        for i, label in enumerate(labels):
            left, right = ("► ", " ◄") if i == self.sel else ("  ", "  ")
            if slot is None:
                texts.append(left + label + right)
            elif slot >= 5:
                texts.append(left + Screen.fit(label, slot - 4) + right)
            else:
                texts.append(Screen.fit(label, slot) if slot > 0 else "")
        total = sum(display_width(t) for t in texts) + gap * (n - 1)
        bx = x + max(1, (w - total) // 2)
        out = []
        for i, text in enumerate(texts):
            wd = display_width(text)
            out.append((bx, bx + wd, i, text))
            bx += wd + gap
        return out

    def draw(self, scr, t, app, focused):
        if (self.w, self.h) != (scr.cols, scr.rows):
            self.w, self.h = scr.cols, scr.rows
        x, y, w, h = self._rect(scr)
        pal = app.palette
        bg = _tpart(pal, "dialog", "bg")
        fg, dim = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "dim")
        accent = _tpart(pal, "dialog", "accent")
        _frame(scr, x, y, w, h, self.title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        # what a low box keeps, most needed first; drawn top to bottom
        keep = ("buttons", "total", "text", "file", "info", "blank")[:max(0, h - 2)]
        row = y + 1
        for part in ("text", "file", "total", "info", "blank"):
            if part not in keep:
                continue
            if part == "text":
                scr.text(x + 2, row, self.text, fg, bg, 0, clip=max(0, w - 4),
                         ellipsis=True)
            elif part == "info":
                info = []
                if _number(self.speed):
                    info.append(i18n.t("dialog.rate", size=_fmt_bytes(self.speed)))
                if _number(self.eta):
                    info.append("%s %s" % (i18n.t("dialog.eta"), _fmt_secs(self.eta)))
                scr.text(x + 2, row, "   ".join(info), dim, bg, 0, clip=max(0, w - 4),
                         ellipsis=True)
            elif part in ("file", "total"):
                done, total = ((self.file_done, self.file_total) if part == "file"
                               else (self.done, self.total))
                known = _number(total) and total > 0
                frac = min(1.0, done / total) if known and _number(done) else 0.0
                n = max(1, w - 9)
                full = int(frac * n)
                scr.text(x + 2, row, "█" * full + "░" * (n - full), accent, bg,
                         clip=max(0, w - 4))
                if known:
                    scr.text(x + 2 + n, row, " %3d%%" % int(frac * 100), dim, bg,
                             clip=max(0, w - 3 - n))
            row += 1
        by = y + h - 2
        on_fg, on_bg = _tpart(pal, "button", "focusFg"), _tpart(pal, "button", "focusBg")
        off_fg, off_bg = _tpart(pal, "button", "fg"), _tpart(pal, "button", "bg")
        for x0, _x1, i, text in self._button_row(x, w):
            on = i == self.sel
            scr.text(x0, by, text, on_fg if on else off_fg, on_bg if on else off_bg,
                     BOLD if on else 0, clip=max(0, x + w - 1 - x0))

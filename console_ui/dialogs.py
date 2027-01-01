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

from . import i18n
from .actions import DEFAULT_KEYMAP, widget_action
from .screen import BOLD, BOX, UNDERLINE, Screen, display_width
from .themes import KINDS, kind_part, part as _tpart
from .widgets import TextInput, Widget, _nav, draw_field, parse_hotkey
from .widgets_ext import HighlightListBox, SearchInput

__all__ = [
    "HotkeyBar", "fuzzy_score", "fuzzy_filter", "match_filter", "scan_dir",
    "input_box", "buttons_box", "confirm", "choose", "file_dialog", "command_palette",
    "help_popup", "keys_dialog", "form_dialog", "progress_dialog", "ProgressDialog",
    "ICONS", "message_box_size", "draw_message_box", "toast_width", "draw_toast",
]

#: The icon of each kind of message (``themes.KINDS``), in a box and a toast.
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
    the row never ends in half a label. ``status`` is a text at the right
    end (``App.hotkeys_status`` sets it for the app's bar, and puts back
    what a bar the app was handed had before); the entries end
    ``GAP`` blanks before it, and without one nothing is reserved on the
    right.

    This is a drawing helper, not a ``Widget``: it has no ``kind``, is not in
    ``app.widgets`` and never takes focus. With ``App.chrome = "hotkeys"`` a
    left press on an entry runs it: the action of an entry that has an id in
    ``action_ids``, else the key the entry names. Its key text is read back
    into the name the keyboard reports, and only such a name is sent:
    ``F5``, what ``actions.key_text`` shows for a key (``Ctrl+K``,
    ``Num+``), ``Esc``, ``Del``, ``Ins`` and the caret form ``^O``; a chord,
    a single character, ``Space`` and a word that names no key are not
    pressed. ``key_at()`` and ``action_at()`` are there for a consumer that
    draws a bar elsewhere.
    """

    DEFAULT_KEYS = (("F1", "hotkey.help"), ("F2", "hotkey.menu"),
                    ("F10", "hotkey.quit"))
    GAP = 2

    #: The palette whose part "hotkeybar" colours ``bg``, ``key_fg`` and
    #: ``label_fg`` when they are None; ``App`` sets it before each draw.
    #: None paints the part's defaults (``winBg2``, ``hotkey``, ``text``).
    palette = None

    #: Text drawn at the right end of the row, one column in, in the colour
    #: of the labels; "" draws none. It is cut with an ellipsis when it is
    #: wider than half the row.
    status = ""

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
        end = max(0, cols - 1)
        sx, sw = self.status_span(cols)
        if sw:
            end = max(0, sx - self.GAP)
        for key, label in self.keys:
            wd = display_width("%s %s" % (key, label))
            if x + wd > end:
                break
            out.append((x, x + wd, str(key), str(label)))
            x += wd + self.GAP
        return out

    def status_span(self, cols):
        """``(x, width)`` of ``status`` on a row of ``cols`` columns: at the
        right end, one column in, at most half the row. ``(cols, 0)`` when
        there is no status or no room."""
        text = str(self.status or "")
        wd = min(display_width(text), max(0, cols // 2 - 1)) if text else 0
        if wd < 1:
            return cols, 0
        return cols - 1 - wd, wd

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
        sx, sw = self.status_span(scr.cols)
        if sw:
            scr.text(sx, yy, str(self.status), label_fg, bg, 0, clip=sw, ellipsis=True)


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


def _frame(scr, x, y, w, h, title, bg=None, pal=None, part="dialog"):
    """Shadowed box with ``title`` on the top border — message_box's chrome.
    Colours are the part ``part`` under the palette ``pal``; ``bg`` None is
    its ``bg`` slot."""
    if bg is None:
        bg = _tpart(pal, part, "bg")
    border = _tpart(pal, part, "border")
    scr.shadow(x, y, w, h)
    scr.box(x, y, w, h, border, bg, "single")
    if title:
        scr.fill(x + 1, y, w - 2, 1, BOX["single"]["h"], border, bg)
        scr.text_center(x, y, w, " " + Screen.fit(str(title), max(0, w - 4)) + " ",
                        _tpart(pal, part, "titleFg"), _tpart(pal, part, "titleBg"),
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
def message_box_size(title, lines, buttons=(), icon=None, *, pad=8, min_w=28):
    """``(w, h)`` that ``buttons_box`` gives a box without a logo before it
    is fitted to the screen; arguments as there. ``App.message_box`` uses
    ``pad=6, min_w=24``."""
    lines = _lines_of(lines)
    extra = 1 if icon else 0
    w = max([display_width(str(title)) + 8, min_w,
             sum(display_width(str(b)) + 6 for b in buttons)]   # the row and the frame
            + [display_width(l) + pad + extra for l in lines])
    return w, len(lines) + 5


def draw_message_box(scr, x, y, w, h, title, lines, buttons=(), sel=None, *,
                     icon=None, role=None, fill=True, t=None, art=None):
    """Paint one message box at ``(x, y)``, ``w`` x ``h`` cells and its
    shadow: frame, ``title``, ``icon``, ``lines`` (a string or a list) and
    the button row. ``buttons_box`` paints every frame with this; a page may
    call it from a ``draw`` to show a box in place, without a loop. Takes no
    input.

    ``role`` of ``themes.KINDS`` picks the theme part ``dialog.<role>`` for
    everything but the buttons, which are the part ``button``. None, no kind,
    is the plain part ``dialog``; any other role is ``dialog`` too, with the
    icon in that role. ``icon`` None draws none; ``ICONS[role]`` is the one of
    a kind. ``sel`` is the index of the highlighted button (None the last
    one, -1 none). ``t`` is the palette. ``fill=False`` leaves the frame's
    own blank cells inside.

    ``art=(columns, rows, paint)`` takes the place of the icon, the lines
    centred beside it: ``paint(scr, x, y, bg)`` draws it."""
    lines = _lines_of(lines)
    buttons = tuple(str(b) for b in buttons)
    part = kind_part("dialog", role)
    bg = _tpart(t, part, "bg")
    _frame(scr, x, y, w, h, title, pal=t, part=part)
    if fill:
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", _tpart(t, part, "fg"), bg)
    ty = y + 2
    if art:
        cols, rows, paint_art = art
        paint_art(scr, x + 3, y + 2, bg)
        tx = x + 3 + cols + 3
        ty += max(0, (rows - len(lines)) // 2)
    else:
        # An icon may draw 2 columns wide: keep two cells between it and the text.
        tx = x + (5 if icon else 4)
        if icon:
            own = role and role not in KINDS
            scr.put(x + 2, y + 2, icon, role if own else _tpart(t, part, "icon"), bg, BOLD)
    dim = _tpart(t, part, "dim")
    for i, l in enumerate(lines):
        if ty + i >= y + h - 2:
            break
        scr.text(tx, ty + i, l, dim, bg, 0,
                 clip=w - (tx - x) - 2, ellipsis=True)
    _draw_buttons(scr, x, y + h - 2, w, buttons,
                  len(buttons) - 1 if sel is None else sel, t)


def _toast_icon(role):
    return ICONS.get("danger" if role == "error" else role, "•")


def toast_width(text, role="info"):
    """The columns a toast with ``text`` takes; it is three rows high."""
    return display_width(str(text)) + display_width(_toast_icon(role)) + 6


def draw_toast(scr, x, y, w, text, role="info", *, t=None):
    """Paint one toast at ``(x, y)``, ``w`` columns by three rows and its
    shadow: frame, icon and ``text``, cut to ``w``. ``App.toast`` shows its
    toasts with this; a page may call it from a ``draw`` for one that stays.

    ``role`` of ``themes.KINDS`` (``"error"`` is ``"danger"``) picks the theme
    part ``toast.<role>`` under the palette ``t``. Any other role takes the
    ``bg`` of ``toast`` and is itself the colour of frame, icon and text."""
    if role == "error":
        role = "danger"
    part = kind_part("toast", role)
    bg = _tpart(t, part, "bg")
    border = mark = fg = role
    if role in KINDS:
        border, mark, fg = (_tpart(t, part, slot) for slot in ("border", "icon", "fg"))
    icon = _toast_icon(role)
    scr.shadow(x, y, w, 3)
    scr.box(x, y, w, 3, border, bg, "single")
    scr.put(x + 2, y + 1, icon, mark, bg, BOLD)
    tx = x + 2 + display_width(icon) + 2    # icon may draw 2 columns wide
    scr.text(tx, y + 1, str(text), fg, bg, BOLD, clip=max(0, x + w - 1 - tx), ellipsis=True)


def buttons_box(app, title, lines, buttons, default=None, icon=None, role=None,
                hotkeys=None, escape=None, pad=8, min_w=28, fill=True, *, logo=None,
                picture=None):
    """Modal message box with a button row. Returns the chosen button's
    **index**, or ``escape`` (default ``None``) when dismissed with ESC.

    The one template every message-box-style dialog shares: shadowed frame,
    ``title`` on the top border, an optional ``icon`` in the left margin,
    ``lines`` (a string or a list) beside it and a centred button row on the
    last interior row, painted by ``draw_message_box``, which says what
    ``role`` colours: a kind of message, or None for a box without a kind
    (the About box). ←/→/↑/↓/Tab/Shift-Tab move the
    highlight (starting on ``default``, the last button when ``None``), ENTER
    or Space activates it, a click on a button activates it.

    ``hotkeys`` is ``{char: index}``: a single printable key that appears in
    it answers at once (``confirm`` builds first-letter and y/n hotkeys from
    it). ``pad`` and ``min_w`` set the width rule — ``max(title + 8, longest
    line + pad, min_w, button row + 2)`` — so a caller can keep an existing
    geometry.
    ``fill=False`` skips the interior clear, leaving the frame's own blank
    cells (what ``App.message_box`` always painted).

    ``logo`` names a product logo (``console_ui.logo.names()``) to paint
    left of the lines in place of the icon, the lines centred beside it.
    Its size follows the screen: 32 pixels on a screen of
    100 x 30 cells or more, else 16, and none (the box as without a logo)
    when the box with even the small one would not fit. None, the default,
    draws no logo.

    ``picture`` names a logo to show as a picture instead
    (``console_ui.logo.PICTURES``), in the same place. Who draws it says
    ``App.graphics_protocol``: the terminal (kitty, sixel), else quarter
    blocks. Its room is the largest of ``PICTURE_BOXES`` that the screen has
    space for; without space for the smallest, or when the file cannot be
    decoded in ``PICTURE_SECONDS``, the box is the one without a logo.
    """
    lines = _lines_of(lines)
    buttons = tuple(str(b) for b in buttons)
    n = len(buttons)
    state = {"btn": n - 1 if default is None else int(default) % n}
    hotkeys = dict(hotkeys or {})
    min_w = max(min_w, sum(display_width(b) + 6 for b in buttons))      # the row and the frame
    win = _Win()
    shown = _Picture(app, picture) if picture else None

    def geom(scr):
        room = shown.room(scr.cols, scr.rows, title, lines, min_w) if shown else None
        if room:
            return win.rect(scr, *_picture_box(room, title, lines, min_w))
        size = _logo_size(logo, scr.cols, scr.rows, title, lines, min_w) if logo else None
        if size:
            w, h = _logo_box(size, title, lines, min_w)
            return win.rect(scr, w, h)
        return win.rect(scr, *message_box_size(title, lines, buttons, icon,
                                               pad=pad, min_w=min_w))

    def art(scr):
        room = shown.room(scr.cols, scr.rows, title, lines, min_w) if shown else None
        if room:
            return room + (lambda s, ax, ay, bg: shown.draw(s, ax, ay, room, bg),)
        size = _logo_size(logo, scr.cols, scr.rows, title, lines, min_w) if logo else None
        if size:
            from . import logo as _logo
            return size, size // 2, lambda s, ax, ay, bg: _logo._paint(
                s, ax, ay, _logo.cells(logo, size))
        return None

    def draw(scr):
        x, y, w, h = geom(scr)
        draw_message_box(scr, x, y, w, h, title, lines, buttons, state["btn"],
                         icon=icon, role=role, fill=fill, t=app.palette, art=art(scr))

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


#: Room for a logo shown as a picture, columns by rows: the largest one the
#: screen has space for is taken. A picture that is square keeps its shape in it.
PICTURE_BOXES = ((50, 23), (40, 18), (32, 15), (24, 11), (18, 8))
#: Seconds a picture may take to be made ready; without one the box has no logo.
PICTURE_SECONDS = 0.5
#: Pixels of a character cell where the terminal does not tell: what
#: Windows Terminal counts for sixel, and ``Image.cell_px``.
_CELL_PIXELS = (10, 20)


class _Picture:
    """The logo ``name`` in a dialog of ``app``: an ``Image`` for each room,
    protocol and cell size it is shown in."""

    def __init__(self, app, name):
        self.app, self.name = app, name
        self._made = {}

    def room(self, cols, rows, title, lines, min_w):
        """The ``(columns, rows)`` out of ``PICTURE_BOXES`` for a screen of
        ``cols`` x ``rows`` cells, or None."""
        for room in PICTURE_BOXES:
            w, h = _picture_box(room, title, lines, min_w)
            if w + 2 <= cols and h + 1 <= rows:
                return room if self._image(room) is not None else None
        return None

    def _image(self, room):
        from . import termgfx
        from .termsize import cell_pixels
        proto = self.app.graphics_protocol()
        known, px = termgfx.found(), None
        if proto == "sixel":
            px = known is not None and known.cell_pixels or cell_pixels()
        px = px or _CELL_PIXELS
        key = (room, proto, px)
        if key not in self._made:
            from .imagefmt import ImageError
            try:
                self._made[key] = self._make(room, proto, px)
            except (ImageError, KeyError):
                self._made[key] = None
        return self._made[key]

    def _make(self, room, proto, px):
        from . import logo as _logo
        from .imagefmt import ImageError
        from .widgets_image import Image
        deadline = time.monotonic() + PICTURE_SECONDS
        if proto == "cells":
            # two pixels of the file, at least, for each quarter of a cell
            side = 2 * min(2 * room[0], 4 * room[1])
        else:
            side = min(room[0] * px[0], room[1] * px[1])
        source = _logo.picture(self.name, side, deadline=deadline)
        if proto == "sixel" and source.w < side:
            # The terminal does not scale a sixel picture, and enlarging by
            # repeating pixels leaves steps: twice the size, then averaged.
            # Without the time for that the steps stay.
            try:
                source = source.scaled(source.w * 2, source.h * 2, deadline=deadline).scaled(
                    side, side, deadline=deadline)
            except ImageError:
                pass
        img = Image(0, 0, room[0], room[1], source=source, mode="quad", protocol=proto)
        img.cell_px = px
        img.cell_aspect = px[1] / px[0]
        return img

    def draw(self, scr, x, y, room, bg):
        img = self._image(room)
        img.x, img.y, img.bg = x, y, bg
        # A picture of the terminal lies over the cells: App switches it off
        # under a dialog. This one is the dialog's own, and the dialog is the
        # layer on top (the inspector is above it).
        on = scr.graphics_enabled
        scr.graphics_enabled = not self.app._dev_open
        try:
            img.draw(scr, self.app.palette, self.app, False)
        finally:
            scr.graphics_enabled = on


def _picture_box(room, title, lines, min_w):
    """``(w, h)`` of a ``buttons_box`` with a picture in ``room`` (columns,
    rows), laid out as ``_logo_box`` does it."""
    text_w = max([display_width(l) for l in lines] + [0])
    return (max(display_width(str(title)) + 8, 3 + room[0] + 3 + text_w + 3, min_w),
            max(room[1], len(lines)) + 5)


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
def file_dialog(app, title, start=".", mode="open", filters=None, *,
                name="", ask_overwrite=False, links=True):
    """Modal file picker. Returns the chosen path, or None if cancelled.

    ``start`` is the folder it opens, or a file in it, which is then under
    the cursor. When it does not exist, the nearest folder above it opens.
    ``name`` puts the cursor on the entry of that name in ``start``; a file
    that has no row, because it is hidden or of another type, is in the field
    instead. In save mode ``name`` is what the field starts with. It is only a
    name: of a path the last part counts, so that a name from outside leads to
    no other folder and no other server.
    An existing file is returned in save mode only after a warning was on the
    screen; ``ask_overwrite`` asks on top.

    Double-click to enter a folder or accept a file. In directory mode the
    dialog is a tree of folders: Enter returns the one under the cursor, a
    double click opens or closes it, and Escape stops a running scan before
    it closes the dialog. ``filters``, ``name`` and ``ask_overwrite`` mean
    nothing there.

    ``links`` says whether the system may be asked where a link in a folder
    leads. On Windows that logs in to a server when the link holds a path
    there. True: every link. False: none; a link has a row, but it cannot be
    entered or chosen. Or a function ``links(path of the link) -> bool`` that is
    asked for each, on the threads that read the disk, so it must not touch the
    UI and has to stand two calls at once; an exception counts as False. It is
    asked for the row, and again right before the system goes by the link: to
    read a folder behind it or to look at what the user picked. A link that the
    user types is always followed, and so is one on the way to a place he picks.
    That is meant for the names he typed: not for the folder a relative path
    counts from, nor for what the cursor or a completion put into the field. A
    ``start`` behind a link: False follows it, a function is asked, and after a
    no the dialog starts in the nearest folder above.

    Filters are (label, glob pattern) pairs. The dialog never writes the
    chosen file; F7 in save and directory mode creates a folder.
    """
    from .filepicker import pick
    return pick(app, title, start, mode, filters, name=name, ask_overwrite=ask_overwrite,
                links=links)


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
        if isinstance(ev, tuple):
            if win.handle(ev, geom(app.screen)):
                return app._CONTINUE
            if ev[0] in ("MOUSE_UP", "MOUSE_DRAG"):
                return app._CONTINUE        # the rest of the click that opened it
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
_FIELD_KINDS = ("text", "password", "check", "radio", "select", "combo", "path", "date",
                "label", "group")
_TEXT_KINDS = ("text", "password", "combo", "path", "date")
_STILL_KINDS = ("label", "group")       # no value and no focus


def form_dialog(app, title, fields=(), *, pages=None, buttons=None, validate=None,
                on_change=None):
    """Modal form. Returns a dict of the values, or None when cancelled.

    ``fields`` is a list of dicts, one per field, top to bottom. Every field
    but a ``label`` and a ``group`` has a unique ``id`` (not ``"button"``), a
    ``kind``, a ``label`` and an optional ``value``. ``enabled`` False shows it
    muted and skips it; its value is still returned. (``disabled`` True does
    the same and leaves the text in a field in its colour.)

    ============ ============================================================
    kind         value and extra keys
    ============ ============================================================
    ``text``     str; ``masked`` True draws bullets
    ``password`` str, masked
    ``check``    bool
    ``radio``    ``choices``: list of ``(value, text)`` or plain strings
    ``select``   the same ``choices``, shown as a list that opens
    ``combo``    str, free text; ``history``: list of strings, newest first
    ``path``     str, the text as typed (see below)
    ``date``     ``datetime.date`` or None for an empty field (see below)
    ``label``    a text line of the form, no ``id``: ``label`` is the text
    ``group``    a rule across the form, no ``id``: ``label`` is its title
    ``row``      ``fields``: two or more fields that stand in one line, each
                 behind its own label. ``width`` of a text field or a
                 ``select`` in it is the number of columns its text gets; text
                 fields without one share the rest of the line. Where a line
                 is too narrow the fields stand below each other
    ============ ============================================================

    ``pages`` takes the place of ``fields``: a list of dicts with a ``title``,
    its own ``fields``, ``enabled`` False for a page that cannot be opened now,
    and an ``id`` if ``on_change`` switches it. The titles are a strip of tabs
    above the fields; Ctrl+PgUp, Ctrl+PgDn and a click change the page. All
    pages have one size. Ids are unique over all pages, and the result is one
    dict with the values of all of them. In a form with pages ``&`` in the
    label of a field marks the letter that goes to it with Alt, on the page
    that is shown; on a check box it also toggles it.

    ``buttons`` is a list of ``(key, text)`` pairs or plain strings, by
    default ``ok`` and ``cancel``. The result is ``{id: value, ...,
    "button": key}``; the key ``"cancel"`` and Esc return None. Enter in a
    field presses the first button that is not ``"cancel"``.

    A ``path`` field is a ``pathfield.PathField`` and takes its keys
    ``mode`` (``"open"``, the default, ``"dir"`` or ``"save"``), ``filters``,
    ``base``, ``check`` and ``browse``, and ``title`` for the file dialog
    (default: the label). It completes local paths: the rest of the first
    match shows as dim text, which Tab, Right or End take. ``…`` and F4 open
    the file dialog. ``complete(text) -> [full replacement, ...]`` replaces
    the local completion; None or an exception from it means no completions,
    and ``check`` and ``browse`` are then off unless the field says
    otherwise: ``browse`` True keeps ``…`` and F4, and ``browse(app, text) ->
    new text or None`` is called for them in place of the file dialog.
    ``complete`` is called on a worker thread. The mark that says whether
    the path fits shows only when the field names a ``mode`` (or has
    ``check`` True). It never blocks a button: ``validate`` decides. The
    reason for a red mark on the focused field shows above the buttons.

    A ``date`` field is a ``widgets.DatePicker`` and takes its keys ``fmt``,
    ``time`` and ``parse``. ``▾``, F4 and Alt+Down open the calendar. ``value``
    may also be a string, a text as if typed. The value is what the widget's
    ``date`` is, a ``datetime.datetime`` for a day with a clock, or the string
    that ``parse`` accepted. A text that is no date is said above the buttons
    when the field is left, and no button but ``"cancel"`` closes the form
    before it is put right; ``on_change`` sees it as the string it is.

    ``validate(result)`` runs before the dialog closes; an error text keeps
    it open and is shown above the buttons. ``(error text, id)`` also goes to
    that field, on whichever page it is.

    ``on_change(values, id)`` runs after the user changed the field ``id``,
    with the values of all fields. It may return ``{id: value}`` of fields to
    set, for fields that depend on each other; that calls it no second time. A
    ``label`` or a ``group`` with an ``id`` can be set too: its value is the
    text, and it is in no result. The key ``("enabled", id)`` with True or
    False switches a field or a page. When the page that is shown is switched
    off, the next one is shown; one page has to be left.

    Tab / Shift-Tab move through fields and buttons, Up / Down too (in a
    ``combo`` field Down opens the history, in a ``path`` field it
    completes), Left / Right / Space change a radio group, Space toggles a
    check box, Enter, Space, F4 and Alt+Down open the list of a ``select``.
    With the mouse: click a tab, a field, a choice, a button, a ``select``,
    the ``▾`` of a list field or the ``…`` of a path field; drag the title to
    move the box."""
    return _FormDialog(app, title, fields, buttons, validate, on_change, pages).run()


def _is_off(spec):
    """Does a field or a page say that it is disabled?"""
    enabled = spec.get("enabled")
    return bool(spec.get("disabled")) or (enabled is not None and not enabled)


class _FormDialog:
    """The modal behind ``form_dialog``."""

    def __init__(self, app, title, fields, buttons, validate, on_change=None, pages=None):
        self.app, self.title, self.validate = app, str(title), validate
        self.on_change = None           # not before the fields are there
        if buttons is None:
            buttons = (("ok", i18n.t("dialog.ok")), ("cancel", i18n.t("dialog.cancel")))
        pairs = [(b, b) if isinstance(b, str) else (b[0], b[1]) for b in buttons]
        if not pairs:
            raise ValueError("form_dialog needs at least one button")
        self.keys = [k for k, _ in pairs]
        self.buttons = [str(t) for _, t in pairs]
        self.strip = pages is not None  # the row of tabs
        if pages is None:
            pages = [{"fields": fields}]
        elif fields:
            raise ValueError("form_dialog takes fields or pages, not both")
        #: the fields of all pages; a page holds them as lines of one or more
        self.fields, self.pages = [], []
        for p in pages:
            self.pages.append(self._page(p))
        ids = [f["id"] for f in self.fields + self.pages if f["id"] is not None]
        if len(set(ids)) != len(ids) or "button" in ids:
            raise ValueError("form_dialog: field and page ids must be unique and not 'button'")
        #: the page that is shown
        self.page = next((i for i, p in enumerate(self.pages) if not p["disabled"]), None)
        if self.page is None:
            raise ValueError("form_dialog needs a page that is enabled")
        #: what Tab walks: ("field", index) then ("button", index)
        self.stops = self._stops()
        self.at = 0
        self.error = None
        self.top = 0                    # first body row shown
        self.follow = True              # scroll to the focused field
        self.win = _Win()
        for f in self.fields:
            if f["kind"] == "path":
                # also for a text that arrives later: a completion, the picker
                f["input"].on_change = self._path_changed
        self.on_change, self.was = on_change, self.values()

    def _path_changed(self, value, app):
        self.error = None
        self._told()

    def _told(self):
        """Tell ``on_change`` which field is another one than last time, and
        set the fields it answers with."""
        fn, now = self.on_change, self.values()
        changed = next((k for k in now if now[k] != self.was[k]), None)
        if fn is None or changed is None:
            return
        self.was, self.on_change = now, None    # what is set here is no change of the user
        switched = False
        try:
            for name, value in (fn(dict(now), changed) or {}).items():
                f = next((f for f in self.fields if name is not None and f["id"] == name), None)
                if f is not None:
                    self._set(f, value)
                elif isinstance(name, tuple) and len(name) == 2 and name[0] == "enabled":
                    self._enable(name[1], value)
                    switched = True
                else:
                    raise ValueError("form_dialog: on_change answered with the unknown field %r "
                                     "(value %r)" % (name, value))
            if switched:
                self._restop()
        finally:
            self.was, self.on_change = self.values(), fn

    def _set(self, f, value):
        kind = f["kind"]
        if kind in _STILL_KINDS:
            f["label"] = str(value)
        elif kind == "path":
            f["input"]._fill(str(value), self.app)
        elif kind == "date":
            self._put_date(f["input"], value)
        elif kind in _TEXT_KINDS:
            self.set_text(f["input"], str(value))
        elif kind == "check":
            f["value"] = bool(value)
        else:
            known = [v for v, _ in f["choices"]]
            if value not in known:
                raise ValueError("form_dialog: on_change answered with the unknown choice %r "
                                 "for the field %r" % (value, f["id"]))
            f["index"] = known.index(value)

    @staticmethod
    def _put_date(picker, value):
        if isinstance(value, str):
            picker.text = value
        else:
            picker.date = value

    @staticmethod
    def _date_value(picker):
        """The date, the text that was accepted for one, or the text that is
        none (``press`` lets that one through only for a field that is off)."""
        d = picker.date
        return d if d is not None else picker.text.strip() or None

    def _enable(self, name, on):
        """Switch the field or the page ``name``."""
        it = next((t for t in self.fields + self.pages
                   if name is not None and t["id"] == name), None)
        if it is None:
            raise ValueError("form_dialog: on_change switched the unknown field or page %r"
                             % (name,))
        it["disabled"], it["plain"] = not on, False
        if "input" in it:
            it["input"].disabled = not on

    def _page(self, spec):
        """The page ``spec`` describes. Its fields go to ``self.fields``."""
        lines = []
        for f in spec.get("fields") or ():
            row = f.get("kind") == "row"
            line = [self._field(g) for g in ((f.get("fields") or ()) if row else (f,))]
            if row and (len(line) < 2 or any(g["kind"] in _STILL_KINDS for g in line)):
                raise ValueError("form_dialog: a row needs two or more fields with a value")
            for g in line:
                g["page"], g["mark"], g["hot"] = len(self.pages), -1, None
                if self.strip:
                    g["plain"] = False
                    if g["kind"] not in _STILL_KINDS:
                        g["label"], g["mark"], g["hot"] = parse_hotkey(g["label"])
            self.fields += line
            lines.append(line)
        return {"id": spec.get("id"), "title": str(spec.get("title", "")),
                "disabled": _is_off(spec), "lines": lines}

    @staticmethod
    def _field(spec):
        f = dict(spec)
        kind = f.get("kind")
        if kind not in _FIELD_KINDS:
            raise ValueError("form_dialog: unknown field kind %r" % (kind,))
        f["label"] = str(f.get("label", ""))
        # "plain": a disabled text keeps its colour
        f["disabled"], f["plain"] = _is_off(f), bool(f.get("disabled"))
        if kind in _STILL_KINDS:
            f["id"] = f.get("id")
            return f
        if f.get("id") is None:
            raise ValueError("form_dialog: a %r field needs an id" % (kind,))
        if kind == "date":
            from .widgets import DatePicker
            f["input"] = DatePicker(0, 0, w=10, date=f.get("value"), fmt=f.get("fmt"),
                                    time=f.get("time"), parse=f.get("parse"))
            f["input"].disabled = f["disabled"]
        elif kind in _TEXT_KINDS:
            value = f.get("value")
            value = "" if value is None else str(value)
            if kind == "path":
                # imported here: pathfield imports this module, and a form
                # without a path field does not need it
                from .pathfield import PathField
                mode, check = f.get("mode"), f.get("check")
                f["input"] = PathField(
                    0, 0, w=10, value=value, mode=mode or "open",
                    filters=f.get("filters"), base=f.get("base"),
                    title=f.get("title") or f["label"] or None,
                    complete=f.get("complete"),
                    check=mode is not None if check is None else check,
                    browse=f.get("browse"))
                f["input"].disabled = f["disabled"]
            else:
                f["input"] = TextInput(0, 0, w=10, value=value,
                                       masked=kind == "password" or bool(f.get("masked")))
        elif kind == "check":
            f["value"] = bool(f.get("value"))
        else:
            f["choices"] = [(c, c) if isinstance(c, str) else (c[0], c[1])
                            for c in f.get("choices") or ()]
            if not f["choices"]:
                raise ValueError("form_dialog: %s %r has no choices" % (kind, f["id"]))
            values = [v for v, _ in f["choices"]]
            f["index"] = values.index(f["value"]) if f.get("value") in values else 0
        return f

    def values(self):
        out = {}
        for f in self.fields:
            kind = f["kind"]
            if kind == "date":
                out[f["id"]] = self._date_value(f["input"])
            elif kind in _TEXT_KINDS:
                out[f["id"]] = f["input"].value
            elif kind == "check":
                out[f["id"]] = f["value"]
            elif kind not in _STILL_KINDS:
                out[f["id"]] = f["choices"][f["index"]][0]
        return out

    def press(self, i):
        key = self.keys[i]
        if key == "cancel":
            return None
        for f in self.fields:
            if f["kind"] == "date" and not f["disabled"] \
                    and not self.pages[f["page"]]["disabled"] and not f["input"].commit(self.app):
                self._go_to(f["id"])
                self.error = f["input"].error
                return self.app._CONTINUE
        result = self.values()
        result["button"] = key
        if self.validate is not None:
            said, name = self.validate(dict(result)), None
            if isinstance(said, tuple):
                said, name = said
            self.error = said
            if said:
                if name is not None:
                    self._go_to(name)
                return self.app._CONTINUE
        return result

    # ---- pages and stops --------------------------------------------------------
    def _stops(self):
        return ([("field", i) for i, f in enumerate(self.fields)
                 if f["page"] == self.page and f["kind"] not in _STILL_KINDS
                 and not f["disabled"]]
                + [("button", i) for i in range(len(self.buttons))])

    def _restop(self):
        """Something was switched on or off. The focus stays where it is, or
        goes to the next stop there is."""
        if self.pages[self.page]["disabled"]:
            self.turn(1)
            return
        was, self.stops = self.stops[self.at], self._stops()
        if was in self.stops:
            self.at = self.stops.index(was)
        else:                           # a field: the buttons are always there
            self.at = next(i for i, s in enumerate(self.stops)
                           if s[0] == "button" or s[1] > was[1])

    def show_page(self, i):
        if i != self.page:
            self.page, self.at, self.top, self.follow = i, 0, 0, True
            self.stops = self._stops()

    def turn(self, d):
        """The next page, or with ``d`` -1 the one before it, that is enabled."""
        i = self.page
        for _ in self.pages:
            i = (i + d) % len(self.pages)
            if not self.pages[i]["disabled"]:
                self.show_page(i)
                return
        raise ValueError("form_dialog: on_change switched every page off")

    def _go_to(self, name):
        """Show the field ``name`` and give it the focus, if it can have it."""
        f = next((f for f in self.fields if f["id"] == name), None)
        if f is None:
            raise ValueError("form_dialog: validate named the unknown field %r" % (name,))
        if not self.pages[f["page"]]["disabled"]:
            self.show_page(f["page"])
            self.focus_field(f)
            self.follow = True

    # ---- layout -------------------------------------------------------------
    def _hint(self):
        return i18n.t("dialog.pages.hint" if self.strip else "dialog.input.hint")

    def _need(self, f, free=9):
        """The columns the value of ``f`` takes in a row of fields, with
        ``free`` for the text of a field that names no ``width``."""
        kind, width = f["kind"], f.get("width")
        if kind == "check":
            return 3
        texts = [display_width(str(t)) for _, t in f.get("choices", ())]
        if kind == "radio":
            return sum(texts) + 6 * len(texts) - 2
        if kind == "select":
            return (width or max(texts)) + 3
        ti = f["input"]                 # two edges and the caret
        if kind == "date" and not width:
            width = display_width(i18n.date_letters(ti.fmt, ti.time))
        return ((width or free) + 3 + (2 if self._arrow(f) or kind in ("path", "date") else 0)
                + (2 if kind == "path" and ti.check else 0))

    def _line_need(self, line, free=9):
        """The columns a row of fields takes behind its first label."""
        return (sum(self._need(f, free) for f in line)
                + sum(3 + display_width(f["label"]) if f["label"] else 2 for f in line[1:]))

    def _widths(self, apart, free=9):
        """What the longest label and the widest value of all pages need.
        ``apart``: the ids of the rows whose fields stand below each other."""
        label = value = 0
        for page in self.pages:
            for line in page["lines"]:
                if len(line) > 1 and id(line) not in apart:
                    label = max(label, display_width(line[0]["label"]))
                    value = max(value, self._line_need(line, free))
                    continue
                for f in line:
                    kind = f["kind"]
                    if kind in _STILL_KINDS:
                        continue
                    label = max(label, display_width(f["label"]))
                    if kind in ("radio", "select"):
                        n = max([display_width(str(t)) for _, t in f["choices"]]) + 4
                    else:
                        n = 3 if kind == "check" else 24
                    value = max(value, n)
        return label, value

    def _tabs(self, scr, w):
        """The rows of the tab strip, ``[(x0, x1, page), ...]`` each, counted
        from the frame. On a low screen only the row of the shown page."""
        if not self.strip:
            return []
        out, x = [[]], 2
        for i, p in enumerate(self.pages):
            n = min(display_width(p["title"]) + 2, w - 4)
            if out[-1] and x + n > w - 2:
                out.append([])
                x = 2
            out[-1].append((x, x + n, i))
            x += n + 1
        if len(out) > 1 and scr.rows < len(out) + 9:
            out = [row for row in out if any(i == self.page for _x0, _x1, i in row)]
        return out

    def _rows(self, page, lw, room, cw, apart):
        """The body rows of ``page``: lists of ``(field, choice, label column,
        label width, value column, value width)``, counted from the frame."""
        rows = []
        for line in page["lines"]:
            for f in line:
                f["tall"] = False
            if len(line) > 1 and id(line) not in apart:
                rows.append(self._row(line, lw, cw))
                continue
            for f in line:
                if f["kind"] in _STILL_KINDS:
                    texts = _lines_of(f["label"]) if f["kind"] == "label" else [f["label"]]
                    rows.extend([(f, t, 2, 0, 2, 0)] for t in texts)
                    continue
                choices = (None,)
                if (f["kind"] == "radio"
                        and sum(display_width(str(t)) + 6 for _, t in f["choices"]) - 2 > room):
                    f["tall"], choices = True, range(len(f["choices"]))
                rows.extend([(f, j, 2, lw, 3 + lw, cw)] for j in choices)
        return rows

    def _row(self, line, lw, cw):
        """A row of fields. Text fields without a ``width`` share what is left."""
        grow = [f["kind"] in _TEXT_KINDS and f["kind"] != "date" and not f.get("width")
                for f in line]
        each, rest = divmod(max(0, cw - self._line_need(line)), max(1, sum(grow)))
        out, lx, n, cx = [], 2, lw, 3 + lw
        for f, grows in zip(line, grow):
            if out:
                lx, n = cx + 2, display_width(f["label"])
                cx = lx + n + (1 if n else 0)
            wide = self._need(f)
            if grows:
                wide, rest = wide + each + rest, 0
            out.append((f, None, lx, n, cx, wide))
            cx += wide
        return out

    def layout(self, scr):
        """``(x, y, w, h, tabs, rows)``: the box, the rows of ``_tabs`` and
        those of ``_rows`` for the shown page, in columns of the screen. Every
        page gets the width and the height of the largest one."""
        want = max(56, display_width(self.title) + 8, display_width(self._hint()) + 4,
                   sum(display_width(b) + 6 for b in self.buttons))
        if self.strip:
            want = max(want, sum(display_width(p["title"]) + 3 for p in self.pages) + 3)
        for f in self.fields:
            if f["kind"] == "label":
                want = max([want] + [min(100, display_width(t) + 4)
                                     for t in _lines_of(f["label"])])
            elif f["kind"] == "group":
                want = max(want, min(100, display_width(f["label"]) + 8))
        apart = set()
        while True:
            label, value = self._widths(apart)
            # a text field in a row gets as much as one alone, if there is room
            w = min(max(want, label + self._widths(apart, 21)[1] + 5), max(20, scr.cols - 2))
            inner = w - 4
            lw = min(label, max(0, inner // 2, inner - 1 - value))
            room = max(4, inner - lw - 1)
            more = [id(line) for page in self.pages for line in page["lines"]
                    if len(line) > 1 and id(line) not in apart and self._line_need(line) > room]
            if not more:
                break
            apart.update(more)
        w = max(6, min(w, scr.cols))
        tabs = self._tabs(scr, w)
        pages = [self._rows(p, lw, room, max(4, w - 5 - lw), apart) for p in self.pages]
        x, y, w, h = self.win.rect(scr, w, max(map(len, pages)) + 5 + self._head(tabs))
        return (x, y, w, h, [[(x + x0, x + x1, i) for x0, x1, i in row] for row in tabs],
                [[(f, j, x + lx, n, x + cx, cw) for f, j, lx, n, cx, cw in row]
                 for row in pages[self.page]])

    @staticmethod
    def _head(tabs):
        """The rows above the fields: the tabs and the rule below them."""
        return len(tabs) + 1 if tabs else 0

    def _visible(self, rows, h, head):
        """Clamp ``top``; keep the focused field's rows in view."""
        vis = max(1, h - 5 - head)
        kind, i = self.stops[self.at]
        if kind == "field" and self.follow:
            f = self.fields[i]
            mine = [r for r, row in enumerate(rows) for part in row
                    if part[0] is f and (not f["tall"] or part[1] == f["index"])]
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

    @staticmethod
    def _arrow(f):
        """Has the field the ``▾`` of a list? A path field with a ``…`` has
        its own button in that place."""
        return f["kind"] == "combo" or (f["kind"] == "path" and not f["input"].browse)

    def _place(self, f, cx, yy, cw):
        """The widget of a text field, put where the field is."""
        ti = f["input"]
        ti.x, ti.y, ti.w = cx, yy, max(2, cw - (2 if self._arrow(f) else 0))
        return ti

    # ---- draw -----------------------------------------------------------------
    def draw(self, scr):
        app = self.app
        pal = app.palette
        x, y, w, h, tabs, rows = self.layout(scr)
        head = self._head(tabs)
        vis = self._visible(rows, h, head)
        bg = _tpart(pal, "dialog", "bg")
        fg, dim = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "dim")
        muted, accent = _tpart(pal, "dialog", "muted"), _tpart(pal, "dialog", "accent")
        divider = _tpart(pal, "dialog", "divider")
        _frame(scr, x, y, w, h, self.title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        for r, row in enumerate(tabs):
            for x0, x1, i in row:
                p = self.pages[i]
                look = (muted, bg, 0) if p["disabled"] else (fg, bg, 0)
                if i == self.page:
                    look = _tpart(pal, "tabs", "focusFg"), _tpart(pal, "tabs", "focusBg"), BOLD
                scr.text(x0, y + 1 + r, " %s " % p["title"], *look, clip=x1 - x0, ellipsis=True)
        if tabs:
            scr.box_divider(x, y + head, w, divider, bg, "single")
        kind, at = self.stops[self.at]
        focused = self.fields[at] if kind == "field" else None
        for r in range(vis):
            if self.top + r >= len(rows):
                break
            yy = y + 1 + head + r
            for f, j, lx, n, cx, cw in rows[self.top + r]:
                if f["kind"] == "label":
                    scr.text(lx, yy, j, dim, bg, 0, clip=w - 4, ellipsis=True)
                elif f["kind"] == "group":
                    scr.box_divider(x, yy, w, divider, bg, "single")
                    if j:
                        scr.text(lx, yy, " %s " % j, accent, bg, BOLD, clip=w - 4, ellipsis=True)
                else:
                    self._draw_field(scr, f, j, lx, n, cx, cw, yy, f is focused)
        if self.top > 0:
            scr.put(x + w - 2, y + 1 + head, "▲", muted, bg)
        if self.top + vis < len(rows):
            scr.put(x + w - 2, y + head + vis, "▼", muted, bg)
        error = self.error
        if not error and focused is not None and focused["kind"] == "path":
            error = focused["input"].error
        if error:
            scr.text(x + 2, y + h - 4, str(error), "danger", bg, 0, clip=w - 4,
                     ellipsis=True)
        _draw_buttons(scr, x, y + h - 3, w, self.buttons, at if kind == "button" else -1,
                      pal)
        _hint(scr, x, y + h - 2, w, self._hint(), pal=pal)

    def _draw_field(self, scr, f, j, lx, lw, cx, cw, yy, on):
        """The label and the value of ``f``, or its choice ``j``, in row ``yy``."""
        pal = self.app.palette
        bg, fg = _tpart(pal, "dialog", "bg"), _tpart(pal, "dialog", "fg")
        dim, muted = _tpart(pal, "dialog", "dim"), _tpart(pal, "dialog", "muted")
        accent = _tpart(pal, "dialog", "accent")
        off, k = f["disabled"], f["kind"]
        if not j:
            role = muted if off else accent if on else _tpart(pal, "dialog", "label")
            text, at = f["label"], BOLD if on else 0
            scr.text(lx, yy, text, role, bg, at, clip=lw, ellipsis=True)
            col = display_width(text[:f["mark"]]) if f["mark"] >= 0 else lw
            if col < lw - (display_width(text) > lw):
                scr.put(lx + col, yy, text[f["mark"]], role, bg, at | UNDERLINE)
        role = muted if off else (accent if on else fg)
        if k in _TEXT_KINDS:
            ti = self._place(f, cx, yy, cw)
            ti.draw(scr, pal, self.app, on)
            if off and not f["plain"]:
                ink = _tpart(pal, "input", "muted"), _tpart(pal, "input", "bg")
                scr.fill(cx + 1, yy, ti._inner(), 1, " ", *ink)
                scr.text(cx + 1, yy, ti._shown(), *ink, clip=max(0, ti._inner()),
                         ellipsis=True)
            if self._arrow(f):
                scr.put(cx + cw - 1, yy, "▾", role, bg)
        elif k == "select":
            f["spot"] = cx, yy, cw
            draw_field(scr, cx, yy, cw, on, right=False, t=pal)
            ink = _tpart(pal, "input", "muted" if off else "fg")
            scr.text(cx + 1, yy, str(f["choices"][f["index"]][1]), ink,
                     _tpart(pal, "input", "bg"), BOLD if on else 0, clip=max(0, cw - 3),
                     ellipsis=True)
            scr.put(cx + cw - 1, yy, "▾", ink if off else _tpart(
                pal, "input", "focus" if on else "arrow"), _tpart(pal, "input", "bg"))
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

    # ---- events -----------------------------------------------------------------
    def run(self):
        try:
            return self.app.modal(self._event, self.draw)
        finally:
            self._close()

    def _event(self, ev):
        kind, at = self.stops[self.at]
        f = self.fields[at] if kind == "field" else None
        result = self.handle(ev)
        if result is self.app._CONTINUE:
            if (f is not None and f["kind"] == "date" and self.stops[self.at] != (kind, at)
                    and not f["input"].commit(self.app)):
                self.error = self.error or f["input"].error     # the field was left
            self._told()
        return result

    def _close(self):
        """No timer and no answer of a path field acts on a closed form."""
        for f in self.fields:
            if f["kind"] == "path":
                f["input"].release()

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
        """The history of a combo, the choices of a select, or the
        completions of a path field."""
        if f["kind"] == "path":
            self.draw(self.app.screen)  # the field's place, on this screen
            f["input"].open_matches(self.app)
            return
        from .menus import _PopupMenu
        select = f["kind"] == "select"
        found = [str(t) for _, t in f["choices"]] if select else [
            str(s) for s in f.get("history") or ()]
        if not found:
            return
        self.draw(self.app.screen)      # the field's place, on this screen
        if select:
            x, y, w = f["spot"]
        else:
            ti = f["input"]
            x, y, w = ti.x, ti.y, ti.w + 2
        menu = _PopupMenu(self.app, x, y + 1,
                          [{"label": s, "index": i} for i, s in enumerate(found)],
                          hot=False, min_w=w, max_rows=8, above=y)
        if select:
            menu.main.sel = f["index"]
        pick = menu.run()
        if pick is None:
            return
        if select:
            f["index"], self.error = pick["index"], None
        else:
            self.set_text(ti, pick["label"])

    def handle(self, ev):
        app = self.app
        cont = app._CONTINUE
        kind, at = self.stops[self.at]
        f = self.fields[at] if kind == "field" else None
        if f is not None and f["kind"] == "path":
            # any key or click takes back a Down that still waits, also the
            # ones the form handles itself
            if not isinstance(ev, tuple) or ev[0] in (
                    "PASTE", "MOUSE_DOWN", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                f["input"].cancel_matches(app)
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
        if self.strip:
            if ev in ("CTRL_PGUP", "CTRL_PGDN"):
                self.turn(1 if ev == "CTRL_PGDN" else -1)
                return cont
            if len(ev) == 5 and ev.startswith("ALT_") and self.hot(ev[4].lower()):
                return cont
        if ev == "TAB":
            # in a path field Tab takes the dim text first
            if f is None or f["kind"] != "path" or not f["input"].take_ghost():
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
        if k == "select" and ev in ("ENTER", " ", "F4", "ALT_DOWN"):
            self.open_list(f)
        elif ev == "ENTER":
            default = next((i for i, key in enumerate(self.keys) if key != "cancel"), 0)
            return self.press(default)
        elif ev == "DOWN" and k in ("combo", "path"):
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
                self.toggle(f)
        elif k in _TEXT_KINDS:
            before = f["input"]._shown()
            f["input"].on_key(ev, app)
            if f["input"]._shown() != before:
                self.error = None
        return cont

    def toggle(self, f):
        f["value"], self.error = not f["value"], None

    def hot(self, letter):
        """Go to the field of the shown page that ``letter`` marks."""
        for kind, i in self.stops:
            f = self.fields[i] if kind == "field" else None
            if f is not None and f["hot"] == letter:
                self.focus_field(f)
                if f["kind"] == "check":
                    self.toggle(f)
                return True
        return False

    def mouse(self, ev):
        app = self.app
        cont = app._CONTINUE
        if len(ev) < 3:
            return cont
        kind, mx, my = ev[0], ev[1], ev[2]
        x, y, w, h, tabs, rows = self.layout(app.screen)
        head = self._head(tabs)
        if self.win.handle(ev, (x, y, w, h)):
            return cont
        if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            self.follow = False
            self.top += -1 if kind == "MOUSE_WHEEL_UP" else 1
            self._visible(rows, h, head)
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
        if 0 <= r < len(tabs):
            for x0, x1, i in tabs[r]:
                if x0 <= mx < x1 and not self.pages[i]["disabled"]:
                    self.show_page(i)
            return cont
        r -= head
        if not (x < mx < x + w - 1 and 0 <= r < h - 5 - head and self.top + r < len(rows)):
            return cont
        # in a row of fields the last one that starts before the pointer
        row = rows[self.top + r]
        f, j, _lx, _lw, cx, cw = next((p for p in reversed(row) if p[2] <= mx), row[0])
        if f["kind"] in _STILL_KINDS or f["disabled"]:
            return cont
        self.focus_field(f)
        self.follow = False
        k = f["kind"]
        if k in _TEXT_KINDS and self._arrow(f) and mx == cx + cw - 1:
            self.open_list(f)
        elif k in _TEXT_KINDS:
            ti = self._place(f, cx, y + 1 + head + r, cw)
            if ti.x <= mx < ti.x + ti.w:
                before = ti._shown()
                ti.on_click(app, mx - ti.x, 0)
                if k == "date" and ti._shown() != before:
                    self.error = None   # a day was picked
        elif k == "select":
            if cx <= mx < cx + cw:
                self.open_list(f)
        elif k == "check":
            self.toggle(f)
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

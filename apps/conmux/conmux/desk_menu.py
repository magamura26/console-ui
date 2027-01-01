"""The menus and dialogs of ``conmux desk``: everything the desk does can be
done with the mouse alone.

The menu bar (row 0; a click on a label, ``F12``, or the ``≡`` at the left
of the taskbar opens it). The first menu is the system menu of the library
(``DeskApp.system_menu_items``); then::

    Session   New session              a session with the next free name
              New session named...     asks for the name first
              Open session...          a session that has no window here
              Open all                 every session that has no window
              ─────
              Rename session...        the active window's session
              Theme...           (c)   the session's theme, picked in its window
              Close window             detach: the session runs on
              Kill session...          asks first; ends every program in it
              ─────
              All commands...    (c)   the client's command palette
    Edit      Select text (copy mode) (c)  a drag in a window selects too
              Copy selection     (c)   to the desk's copies and the clipboard
              Paste                    the last copy, into the active window
              Paste an earlier copy... one of the last ``CLIPS`` copies
              ─────
              Find in all panes... (c)
    Pane      Split left/right, Split top/bottom, Next pane, Zoom pane (c)
              Shell in a window  (c)   a floating shell in the active session
              ─────
              Kill pane...       (c)   asks first
    Tab       New tab, Rename tab..., Next tab, Previous tab, Choose tab...,
              Overview           (c)   a tab is a conmux window in the session
              ─────
              Kill tab...        (c)   asks first
    Window    Tile / Cascade
              Maximize (Restore)       the active window
              Minimize                 its taskbar entry brings it back
              Next window / Previous window
              ─────
              1 name ... 9 name        raise that window
    Desk      Keys and mouse...        what the keys and the mouse do
              Key bindings...          the conmux keys, as the config binds them
              ─────
              Quit desk                every window detaches

Items marked (c) run a command of the client in the active window
(``desk_link``: by its id, so a rebound key or another prefix changes
nothing; the hint shows the binding the config gives it). Each acts on the
active window's session only, and is off while no window is open.

A right click on a title bar or a taskbar entry gives that window's menu
(``window_menu``: also Select text and Paste); on the bare desktop it gives
``desktop_menu``. A right click inside a window goes to the program in it:
the client's pane menu, with Copy selection on top while text is selected.

``menubar(dk)`` is built afresh each time the app asks (``DeskApp.menus``),
so disabled items and the Maximize / Restore label follow the desk.

Dialogs: ``ask_name`` (a text field with OK and Cancel buttons; the name
is checked as conmux checks session names), ``pick`` (``App.choose`` with a
Cancel row, so it can be left with the mouse), ``App.confirm`` and
``App.message_box`` (their buttons take clicks).
"""
from console_ui.screen import BOLD
from console_ui.widgets import TextInput, parse_hotkey

from conmux import paths

__all__ = ["menubar", "window_menu", "desktop_menu", "ask_name", "pick", "keys_lines",
           "clip_label", "SEP", "item"]

SEP = {"sep": True}


def item(label, action, disabled=False, hint=""):
    """A menu-bar item: ``action(app)`` runs when it is picked."""
    it = {"label": label, "action": action}
    if disabled:
        it["disabled"] = True
    if hint:
        it["hint"] = hint
    return it


def _do(fn, *args):
    """A menu action: ``fn(*args)``, run after the menu has closed (so a
    dialog it opens draws over the desk, not over the dropdown)."""
    return lambda app: fn(*args)


def _client(dk, slot, reg, label, cid, confirm=None):
    """An item that runs client command ``cid`` in ``slot``'s client
    (``SessionDesk.run_in``), its hint the command's binding."""
    return item(label, _do(dk.run_in, slot, cid, confirm), disabled=slot is None,
                hint=reg.hint(cid) if reg is not None else "")


def clip_label(text, width=40):
    """One line for a copy in a list: control characters as spaces, cut."""
    one = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    n = text.count("\n")
    tail = " (%d lines)" % (n + 1) if n else ""
    if len(one) > width:
        one = one[:width - 1] + "…"
    return (one or "(blank)") + tail


def menubar(dk):
    """``[(label, [item, ...])]`` for ``App.menus`` (see the module text)."""
    slot = dk.active_slot()
    has = slot is not None
    gen = dk.watch.gen
    shelf = dk.not_open()
    shown = [w for w in dk.desk.wins if w.open]
    reg = dk.bindings()
    session = [
        item("&New session", _do(dk.new_session)),
        item("New session na&med...", _do(dk.new_named)),
        item("&Open session...", _do(dk.open_dialog), disabled=not shelf,
             hint=str(len(shelf)) if shelf else ""),
        item("Open a&ll", _do(dk.open_rest), disabled=not shelf),
        SEP,
        item("&Rename session...", _do(dk.rename_dialog, slot, None, gen),
             disabled=not has),
        _client(dk, slot, reg, "&Theme...", "theme"),
        item("&Close window", _do(dk.close_window, slot), disabled=not has,
             hint="detach"),
        item("&Kill session...", _do(dk.kill_dialog, slot, None, gen),
             disabled=not has),
        SEP,
        _client(dk, slot, reg, "All comman&ds...", "command-palette"),
    ]
    clips = dk.clips
    edit = [
        _client(dk, slot, reg, "&Select text (copy mode)", "copy-mode"),
        _client(dk, slot, reg, "&Copy selection", "copy-selection"),
        item("&Paste", _do(dk.paste, slot), disabled=not (has and clips),
             hint=clip_label(clips[0], 16) if clips else ""),
        item("Paste an &earlier copy...", _do(dk.paste_dialog, slot),
             disabled=not (has and clips), hint=str(len(clips)) if clips else ""),
        SEP,
        _client(dk, slot, reg, "&Find in all panes...", "search-all"),
    ]
    pane = [
        _client(dk, slot, reg, "Split left/&right", "split-horizontal"),
        _client(dk, slot, reg, "Split top/&bottom", "split-vertical"),
        _client(dk, slot, reg, "&Shell in a window", "float-new"),
        _client(dk, slot, reg, "&Next pane", "next-pane"),
        _client(dk, slot, reg, "&Zoom pane", "zoom-pane"),
        SEP,
        _client(dk, slot, reg, "&Kill pane...", "kill-pane",
                ("Kill pane", "Kill the active pane of session %s?",
                 "The program in it ends; this cannot be undone.")),
    ]
    tab = [
        _client(dk, slot, reg, "&New tab", "new-window"),
        _client(dk, slot, reg, "&Rename tab...", "rename-window"),
        _client(dk, slot, reg, "Ne&xt tab", "next-window"),
        _client(dk, slot, reg, "&Previous tab", "previous-window"),
        _client(dk, slot, reg, "&Choose tab...", "choose-window"),
        _client(dk, slot, reg, "&Overview", "overview"),
        SEP,
        _client(dk, slot, reg, "&Kill tab...", "kill-window",
                ("Kill tab", "Kill the active tab of session %s?",
                 "Every program in its panes ends; this cannot be undone.")),
    ]
    maxed = has and slot.win.maxed
    window = [
        item("&Tile", _do(dk.tile), disabled=not shown),
        item("&Cascade", _do(dk.cascade), disabled=not shown),
        item("&Restore" if maxed else "&Maximize", _do(dk.toggle_max, slot),
             disabled=not has),
        item("Mi&nimize", _do(dk.minimize, slot), disabled=not has),
        item("Ne&xt window", _do(dk.cycle, 1), disabled=len(shown) < 2),
        item("&Previous window", _do(dk.cycle, -1), disabled=len(shown) < 2),
    ]
    listed = [w for w in dk.desk.order if w.key in dk.slots][:9]
    if listed:
        window.append(SEP)
        for n, w in enumerate(listed):
            s = dk.slots[w.key]
            window.append(item("&%d %s" % (n + 1, s.name), _do(dk.raise_slot, s),
                               hint="" if w.open else "minimized"))
    desk = [
        item("&Keys and mouse...", _do(dk.show_keys)),
        item("Key &bindings...", _do(dk.show_bindings)),
        SEP,
        item("&Quit desk", _do(dk.quit), hint="detach all"),
    ]
    return [("&Session", session), ("&Edit", edit), ("&Pane", pane), ("&Tab", tab),
            ("&Window", window), ("&Desk", desk)]


def _pairs(items):
    """Menu-bar items as the ``(label, callable)`` pairs a right-click menu
    takes: no separators, no disabled items, no ``&``."""
    return [(parse_hotkey(it["label"])[0], it["action"]) for it in items
            if not it.get("sep") and not it.get("disabled")]


def window_menu(dk, slot):
    """The right-click menu of ``slot``'s title bar or taskbar entry."""
    win = slot.win
    gen = dk.watch.gen
    items = []
    if not win.open or win is not dk.desk.active():
        items.append(item("Show", _do(dk.raise_slot, slot)))
    items += [
        item("Restore" if win.maxed else "Maximize", _do(dk.toggle_max, slot)),
        item("Minimize", _do(dk.minimize, slot), disabled=not win.open),
        item("Paste", _do(dk.paste, slot), disabled=not dk.clips),
        item("Select text (copy mode)", _do(dk.run_in, slot, "copy-mode", None)),
        item("Theme...", _do(dk.run_in, slot, "theme", None)),
        item("Rename session...", _do(dk.rename_dialog, slot, None, gen)),
        item("Close window (detach)", _do(dk.close_window, slot)),
        item("Kill session...", _do(dk.kill_dialog, slot, None, gen)),
    ]
    return _pairs(items)


def shelf_menu(dk, info):
    """The right-click menu of the taskbar entry of a session with no window."""
    gen = dk.watch.gen
    return _pairs([
        item("Open", _do(dk.open_session, info)),
        item("Rename session...", _do(dk.rename_dialog, None, info, gen)),
        item("Kill session...", _do(dk.kill_dialog, None, info, gen)),
    ])


def desktop_menu(dk):
    """The right-click menu of the bare desktop and of the empty taskbar."""
    shelf = dk.not_open()
    shown = any(w.open for w in dk.desk.wins)
    return _pairs([
        item("New session", _do(dk.new_session)),
        item("Open session...", _do(dk.open_dialog), disabled=not shelf),
        item("Tile", _do(dk.tile), disabled=not shown),
        item("Cascade", _do(dk.cascade), disabled=not shown),
        item("Keys and mouse...", _do(dk.show_keys)),
    ])


def keys_lines(desk_key):
    return [
        "%s, a click on the menu bar or on the ≡ of the taskbar" % desk_key,
        "opens the menu. Every other key goes to the active window,",
        "where the conmux keys work (Desk > Key bindings lists them).",
        "",
        "Drag a title bar to move a window, its ◢ corner to resize it.",
        "Double-click a title bar (or □) to maximize; × closes the",
        "window and detaches: the session keeps running.",
        "Taskbar: a click raises a window, or minimizes the active one.",
        "A dim entry (·) is a session with no window: a click opens it.",
        "",
        "Copy: drag over text in a window (double click: a word, triple:",
        "a line), right-click it, Copy selection. Edit > Paste puts it",
        "into the active window; your terminal's own paste key brings",
        "in the system clipboard. Program output cannot be cut.",
        "",
        "Right-click a title bar, a taskbar entry or the desktop for",
        "a menu; inside a window the right click goes to the program.",
    ]


def pick(app, title, labels):
    """``App.choose`` over ``labels`` with a last row "Cancel"; the index
    picked, or None."""
    labels = list(labels)
    if not labels:
        return None
    got = app.choose(title, labels + ["Cancel"])
    if got is None or got >= len(labels):
        return None
    return got


def _check_name(text):
    try:
        paths.valid_name(text)
    except paths.PathError:
        return "A-Z a-z 0-9 _ . - only, 1 to 64 characters"
    return None


def ask_name(app, title, prompt, value="", allow_empty=False):
    """A modal one-line field with OK and Cancel buttons. Returns the name
    typed (checked with ``paths.valid_name``; "" when ``allow_empty`` and
    the field is empty), or None. Enter is OK, Esc is Cancel; a click on a
    button does the same, a click in the field moves the caret."""
    ti = TextInput(0, 0, w=10, value=str(value))
    ti.caret = len(ti.value)
    state = {"error": None}
    buttons = ("OK", "Cancel")

    def geom(scr):
        w = min(scr.cols, max(44, len(title) + 8, len(prompt) + 6))
        h = 8
        return max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h

    def button_spans(x, y, w, h):
        labels = ["[ %s ]" % b for b in buttons]
        total = sum(len(s) for s in labels) + 2 * (len(labels) - 1)
        bx = x + (w - total) // 2
        out = []
        for i, s in enumerate(labels):
            out.append((bx, bx + len(s), y + h - 2, i, s))
            bx += len(s) + 2
        return out

    def draw(scr):
        x, y, w, h = geom(scr)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, "accent", "winBg2", "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", "text", "winBg2")
        scr.text(x + 2, y, " %s " % title, "accent", "winBg2", BOLD, clip=w - 4)
        scr.text(x + 2, y + 1, prompt, "textDim", "winBg2", 0, clip=w - 4, ellipsis=True)
        ti.x, ti.y, ti.w = x + 2, y + 2, max(4, w - 4)
        ti.draw(scr, app.palette, app, True)
        if state["error"]:
            scr.text(x + 2, y + 3, state["error"], "danger", "winBg2", 0, clip=w - 4,
                     ellipsis=True)
        for x0, _x1, by, i, s in button_spans(x, y, w, h):
            scr.text(x0, by, s, "btnFocusFg" if i == 0 else "btnFg",
                     "btnFocusBg" if i == 0 else "btnBg", BOLD if i == 0 else 0)

    def accept():
        text = ti.value.strip()
        if not text and allow_empty:
            return ""
        err = _check_name(text)
        if err:
            state["error"] = err
            return app._CONTINUE
        return text

    def handle(ev):
        if isinstance(ev, tuple):
            if ev[0] == "PASTE":
                ti.on_paste("".join(c for c in str(ev[1]) if c.isprintable()), app)
            elif ev[0] == "MOUSE_DOWN":
                x, y, w, h = geom(app.screen)
                mx, my = ev[1], ev[2]
                for x0, x1, by, i, _s in button_spans(x, y, w, h):
                    if my == by and x0 <= mx < x1:
                        return accept() if i == 0 else None
                if my == y + 2 and x + 2 <= mx < x + w - 2:
                    ti.x, ti.y, ti.w = x + 2, y + 2, max(4, w - 4)
                    ti.on_click(app, mx - ti.x, 0)
            return app._CONTINUE
        if ev == "ENTER":
            return accept()
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q"):
            return None
        ti.on_key(ev, app)
        state["error"] = None
        return app._CONTINUE

    return app.modal(handle, draw)

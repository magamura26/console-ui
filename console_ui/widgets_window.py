"""
widgets_window.py: overlapping windows (``Window`` and ``Desk``).

The layout widgets put things side by side; nothing in them overlaps, moves
or has a z-order. ``Desk`` is one container widget that adds all of it with
what the library does have:

* a list of ``Window`` records (rectangle, title, child widget); the order
  of the list is the z-order, last on top;
* ``draw`` goes through the list from the bottom: ``Screen.shadow`` (the
  alpha shadow darkens whatever lies under it), ``Screen.box``, a title bar,
  then the child, painted inside ``Screen.clip`` of the window's interior,
  so a child can never write outside its window and a window drawn later
  covers the ones below;
* the mouse hooks hit-test from the top: the title bar moves (a double
  click on it maximises or restores), the corner resizes, the maximise glyph
  maximises, the close glyph hides (or asks ``on_close``), anything else goes
  to the child with the coordinates translated;
* ``children()`` lists the children of the open windows, so the app's
  animation walk reaches them. The children are not focus stops: the desk is
  the one stop, and it hands its keys to the child of the top window.

Windows always lie wholly inside the desk: a rectangle is kept as the person
left it and clamped to the work area on every layout, so a smaller terminal
moves and shrinks what it must and a larger one gives it back.

Keys (``window.*`` actions of the desk, all rebindable): ``F6`` /
``Shift+F6`` bring the next window up / send the top one down, ``F8`` hides
the top window, ``F9`` maximises or restores it, ``Ctrl+arrows`` move it,
``Shift+arrows`` resize it. The digits ``1``..``9`` press the taskbar entry
of that number (not an action: the key is the argument). Any other key goes
to the child of the top window; an arrow the child has no use for moves the
window.

A ``raw`` window is for a terminal: while it is the top one, every key goes
to its child (none of the keys above), a paste reaches the child whole, and
the wheel over it goes to the child's ``sink`` though the child never has
the focus. ``Desk.capture`` as ``App.key_capture`` hands it the keys the app
would take first (Tab, Ctrl+C, F10): the child's own ``capture`` is asked
first when it has one, then its ``on_key``. ``add`` / ``remove`` change the
windows at run time, ``tile`` / ``cascade`` arrange them.

The action ``window.move_size`` (no key of its own) starts a mode in which
the arrows move the top window and Shift+arrows size it, until Enter (keep)
or Escape (put it back). It works for a raw window too, so a terminal can be
placed without the mouse. ``snapshot()`` gives the layout of the windows as
plain data and ``apply()`` takes one back; the desk reads and writes no file.

A drag between widgets (``App.start_drag``) goes through the desk to the
child of the window under the pointer (``child_at``); held over a taskbar
entry for ``TASK_HOLD`` seconds it raises that window.

``Desk.wallpaper`` paints the plain desktop; a subclass overrides it to
decorate.
"""
import time

from . import i18n
from .actions import widget_action
from .screen import BOLD
from .themes import part as _tpart
from .widgets import Widget, paint, place, register

__all__ = ["Window", "Desk"]


def _share(value, room):
    return int(value) if value > 1 else int(round(room * value))


class Window:
    """One floating window: a title, a child widget and where it is.

    ``x, y, w, h`` are cells relative to the desk's work area, as the person
    left them (``Desk.rect`` clamps them to what there is room for). Until
    the first layout they are None and ``spot`` decides: ``(ax, ay, fw, fh)``,
    the size as a share of the work area (a whole number is that many cells)
    and the position as a share of the room left over. ``closable`` False
    takes the close glyph and ``F8`` away; ``resizable`` False takes the
    corner, the maximise glyph and the resize keys away.

    ``frame`` selects a solid title bar ("classic"), a title in the border
    ("box"), just the titled top row ("rule"), or a full size child with
    cell edges ("edge") or no decoration ("none"). The latter two pass
    every mouse position through to the child. Use the desk keys or taskbar.

    ``raw`` True is for a child that wants the keyboard to itself, such as
    a ``TerminalView``: while the window is the active one every key goes
    to the child (no taskbar digits, no ``window.*`` keys, no arrow moves),
    and the wheel over it goes to the child's ``sink`` (see ``Desk``).

    ``badge`` is a marker drawn in front of the title in the title bar: a
    short text, or a ``callable(window)`` that returns one for every frame
    ("" or None: no marker). The taskbar entry shows the title alone, and a
    window without a title row ("edge", "none") shows no marker."""

    FRAMES = ("classic", "box", "rule", "edge", "none")

    def __init__(self, key, title, child, spot=(0.5, 0.5, 0.4, 0.5), min_size=(14, 5),
                 closable=True, resizable=True, raw=False, frame="classic", badge=""):
        self.key, self.title, self.child = key, title, child
        self.badge = badge
        self.spot = tuple(spot)
        self.min_w, self.min_h = min_size
        self.closable, self.resizable = bool(closable), bool(resizable)
        self.raw = bool(raw)
        self.frame = frame
        self.x = self.y = self.w = self.h = None
        self.open = True
        self.maxed = False

    @property
    def frame(self):
        return self._frame

    @frame.setter
    def frame(self, value):
        if value not in self.FRAMES:
            raise ValueError("unknown window frame %r" % (value,))
        self._frame = value

    def badge_text(self):
        """``badge`` as the text the title bar shows ("" for none)."""
        badge = self.badge
        if callable(badge):
            badge = badge(self)
        return "" if badge is None else str(badge)

    def content_rect(self, x, y, w, h):
        """Child geometry for an already clamped outer rectangle."""
        if self.frame in ("edge", "none"):
            return x, y, w, h
        if self.frame == "rule":
            return x, y + 1, w, max(0, h - 1)
        return x + 1, y + 1, max(0, w - 2), max(0, h - 2)

    def __repr__(self):
        return "<Window %s>" % self.key


def _active(desk, app):
    return desk.active() is not None


def _placeable(desk, app):
    win = desk.active()
    return win is not None and not win.maxed


def _mouse(app, w, name, *args):
    """Pass a press, a drag or a release on to the child ``w``: through the
    app when it is one that gives a hook its ``mods`` (``App._mouse_call``),
    else called as it always was."""
    call = getattr(app, "_mouse_call", None)
    if call is not None:
        return call(w, name, *args)
    return getattr(w, name)(app, *args)


def _int_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return int(value)
    except (ValueError, OverflowError):     # nan, inf
        return None


@register
class Desk(Widget):
    """The container that draws and drives the windows; see the module text.

    ``wins``     the windows, bottom first (the last one is the active one)
    ``memory``   a dict the geometry is kept in (the page's state), so the
                 windows are where they were after a remount
    ``taskbar``  a bottom row listing the windows (a press raises, reopens
                 or hides one); needs a desk at least 4 rows high
    ``on_close`` ``on_close(window, app)`` when the person closes a window
                 (the close glyph, ``window.close``, ``request_close``);
                 the window is then removed, unless it returns False.
                 None (the default): closing only hides the window
    ``on_menu``  ``on_menu(window, app)`` gives the right-click menu of a
                 title bar, a frame or a taskbar entry (``window`` None for
                 the bare desktop): items as ``Widget.context_menu`` returns
                 them, or None. A right click over a child goes to the child

    A window can be added with ``add`` and taken away with ``remove``;
    ``tile`` and ``cascade`` arrange the open ones. A double click on a
    title bar maximises or restores the window (no Enter reaches a child).
    ``capture`` is an ``App.key_capture`` for a desk with ``raw`` windows.
    ``snapshot`` / ``apply`` give and take the layout as plain data;
    ``begin_move_size`` (the action ``window.move_size``) starts the mode
    that places the top window with the keys.
    """

    kind = "desk"
    stretch = "both"
    min_wh = (1, 1)
    #: Cells a Ctrl+arrow moves and a Shift+arrow resizes.
    STEP = (2, 1)
    #: Cells each window of a cascade lies right of and below the one under it.
    CASCADE_STEP = (4, 1)
    #: Columns per row of a well-shaped tile: ``tile`` picks the grid whose
    #: smallest cell is largest in these terms (a terminal is wider than high).
    TILE_ASPECT = 3.0
    #: Keys ``capture`` leaves to the app even while a raw window is active.
    pass_keys = ()
    #: Seconds a drag between widgets rests on a taskbar entry before the
    #: entry's window is raised.
    TASK_HOLD = 0.5
    #: The clock ``TASK_HOLD`` is measured with: ``callable() -> seconds``.
    clock = staticmethod(time.monotonic)
    #: What ``snapshot`` writes into "version".
    SNAPSHOT_VERSION = 1

    PROPS = Widget.PROPS + (
        ("wins", "widgets", (), "The windows, bottom first: key, title, child widget, spot, "
                                "min_size, closable, resizable, raw, frame."),
        ("memory", "dict", None, "Where the window geometry is kept (a page's state)."),
        ("taskbar", "bool", True, "Show the taskbar row."),
        ("on_close", "callable", None, "on_close(window, app) when the person closes a "
                                       "window; it is removed unless this returns False."),
        ("on_menu", "callable", None, "on_menu(window, app): the right-click menu of a "
                                      "title bar, taskbar entry or (None) the desktop."),
    )

    def __init__(self, wins=(), memory=None, taskbar=True, on_close=None, on_menu=None):
        super().__init__(0, 0, 40, 12)
        self.wins = list(wins)
        self.order = list(self.wins)        # the taskbar keeps this order
        self.memory = memory if memory is not None else {}
        self.taskbar = bool(taskbar)
        self.on_close = on_close
        self.on_menu = on_menu
        self.hint_text = ""                 # shown at the right of the taskbar
        self.status_text = ""               # shown in the app's status row
        self._grab = None                   # (what, window, dx, dy) while a button is held
        self._tasks = []                    # [(x0, x1, window)] of the taskbar
        self._pressed = None                # (part, window, previous) until release / key
        self._last_press = None             # (part, window) of the last press
        self._hold = None                   # (window, since) of a drag over its taskbar entry
        self._placing = None                # (window, x, y, w, h) while the keys place it
        self._app = None                    # the app of the last press
        for win in self.wins:
            win.child.focusable = False     # the desk is the one focus stop
        self._recall()

    # ---- spec ---------------------------------------------------------------
    def _spec_value(self, pname, ptype, value):
        if pname == "wins":
            return True, [{"key": w.key, "title": w.title, "child": w.child.to_spec(),
                           "spot": list(w.spot), "min_size": [w.min_w, w.min_h],
                           "closable": w.closable, "resizable": w.resizable, "raw": w.raw,
                           "frame": w.frame}
                          for w in value]
        if pname == "memory":
            return False, None
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "wins":
            return [Window(d["key"], d.get("title", ""), Widget.from_spec(d["child"], actions),
                           tuple(d.get("spot", (0.5, 0.5, 0.4, 0.5))),
                           tuple(d.get("min_size", (14, 5))), d.get("closable", True),
                           d.get("resizable", True), d.get("raw", False),
                           d.get("frame", "classic"))
                    for d in (value or ()) if d.get("child")]
        return super()._from_spec_value(pname, ptype, value, actions)

    # ---- memory -------------------------------------------------------------
    def _recall(self):
        mem = self.memory
        for win in self.wins:
            got = mem.get(win.key)
            if got:
                win.x, win.y, win.w, win.h, win.open, win.maxed = got
        rank = {key: n for n, key in enumerate(mem.get("z", ()))}
        self.wins.sort(key=lambda w: rank.get(w.key, len(rank)))

    def remember(self):
        mem = self.memory
        for win in self.wins:
            mem[win.key] = (win.x, win.y, win.w, win.h, win.open, win.maxed)
        mem["z"] = [win.key for win in self.wins]

    # ---- geometry -----------------------------------------------------------
    def bar_rows(self):
        return 1 if self.taskbar and self.h >= 4 else 0

    def work(self):
        """``(x, y, w, h)`` the windows live in: the desk less the taskbar."""
        return self.x, self.y, self.w, max(0, self.h - self.bar_rows())

    def rect(self, win):
        """Where ``win`` is drawn, absolute: its own rectangle, moved and
        shrunk as far as the work area demands."""
        wx, wy, ww, wh = self.work()
        if win.maxed or win.x is None:
            return wx, wy, ww, wh
        w = min(max(win.w, win.min_w), ww)
        h = min(max(win.h, win.min_h), wh)
        x = min(max(win.x, 0), ww - w)
        y = min(max(win.y, 0), wh - h)
        return wx + x, wy + y, w, h

    def _settle(self, win):
        """Make the rectangle the window is shown at the one it keeps."""
        if win.maxed or win.x is None:
            return
        wx, wy, _ww, _wh = self.work()
        x, y, w, h = self.rect(win)
        win.x, win.y, win.w, win.h = x - wx, y - wy, w, h

    def layout(self):
        """First positions for windows that have none, then every open
        window's child into its interior."""
        _wx, _wy, ww, wh = self.work()
        if ww < 1 or wh < 1:
            for win in self.wins:
                place(win.child, self.x, self.y, 0, 0)
            return
        for win in self.wins:
            if win.x is None:
                ax, ay, fw, fh = win.spot
                w = min(ww, max(win.min_w, _share(fw, ww)))
                h = min(wh, max(win.min_h, _share(fh, wh)))
                win.x, win.y = int(round((ww - w) * ax)), int(round((wh - h) * ay))
                win.w, win.h = w, h
            place(win.child, *win.content_rect(*self.rect(win)))

    def placed(self, dx, dy):
        self.layout()

    def children(self):
        return tuple(win.child for win in self.wins if win.open)

    @property
    def status_hint(self):
        return self.mode_hint or self.status_text

    @property
    def mode_hint(self):
        """The hint of the move/size mode while it is on, else "". A
        widget that has a ``mode_hint`` is in a keyboard mode of its own:
        ``App`` gives it every key first (``mode_key``), and the key bar
        shows the text where the status row is missing."""
        if self.move_size is not None:
            return i18n.t("desk.move_size.hint")
        return ""

    def mode_key(self, key, app):
        """A key while the move/size mode is on, ahead of the app's own
        keys (Escape, Tab) and of any ``key_capture``: True when the mode
        took it."""
        return self._placing is not None and self._place_key(key)

    # ---- the window list ----------------------------------------------------
    def active(self):
        """The top open window, or None."""
        for win in reversed(self.wins):
            if win.open:
                return win
        return None

    def find(self, key):
        for win in self.wins:
            if win.key == key:
                return win
        return None

    def window_at(self, ax, ay):
        """The top open window covering the absolute cell, or None."""
        for win in reversed(self.wins):
            if not win.open:
                continue
            x, y, w, h = self.rect(win)
            if x <= ax < x + w and y <= ay < y + h:
                return win
        return None

    def lift(self, win):
        """Open ``win`` and put it on top."""
        win.open = True
        if self.wins[-1] is not win:
            self.wins.remove(win)
            self.wins.append(win)
        self.layout()
        self.remember()

    def close(self, win):
        """Hide ``win`` (its taskbar entry stays and reopens it)."""
        win.open = False
        self._let_go(win)               # a press on another window goes on
        if self._placing is not None and self._placing[0] is win:
            self._placing = None
        self.layout()
        self.remember()

    def add(self, win):
        """Put ``win`` on the desk: on top, open, last in the taskbar, its
        child out of the focus ring. Geometry kept in ``memory`` under its
        key is recalled (where it was, whether it was maximised); otherwise
        ``spot`` places it at the next layout. A key already on the desk
        raises ``ValueError``. Returns ``win``."""
        if self.find(win.key) is not None:
            raise ValueError("a window with the key %r is already on the desk" % (win.key,))
        win.child.focusable = False
        got = self.memory.get(win.key)
        if got:
            win.x, win.y, win.w, win.h, _shown, win.maxed = got
        win.open = True
        self.wins.append(win)
        self.order.append(win)
        self.layout()
        self.remember()
        return win

    def remove(self, win):
        """Take ``win`` off the desk (z-order, taskbar, children). A drag
        or press that involves it ends. Its geometry stays in ``memory``, so
        adding a window with the same key puts it back where it was. A
        window that is not on the desk is ignored."""
        if win not in self.wins:
            return
        self.wins.remove(win)
        if win in self.order:
            self.order.remove(win)
        self._let_go(win)
        self._pressed = None
        if self._last_press is not None and self._last_press[1] is win:
            self._last_press = None
        if self._hold is not None and self._hold[0] is win:
            self._hold = None
        if self._placing is not None and self._placing[0] is win:
            self._placing = None
        object.__setattr__(self, "_tasks", [t for t in self._tasks if t[2] is not win])
        self.layout()
        self.remember()

    def _let_go(self, win):
        """``win`` goes away: a press that it has ends here (its child gets
        no release), and a drag between widgets that began with that press
        is cancelled, so its source is told (``drag_ended``)."""
        grab = self._grab
        if grab is None or grab[1] is not win:
            return
        self._grab = None
        app = self._app
        if (grab[0] == "child" and app is not None
                and getattr(app, "drag", None) is not None
                and getattr(app, "_drag", self) is self):
            app.cancel_drag()

    def request_close(self, win, app=None):
        """What the close glyph and ``window.close`` do: with no
        ``on_close``, hide ``win``; with one, call ``on_close(win, app)``
        and remove the window unless it returned False. Returns True when
        the window was hidden or removed."""
        if self.on_close is None:
            self.close(win)
            return True
        if self.on_close(win, app) is False:
            return False
        self.remove(win)
        return True

    def toggle_max(self, win):
        if not win.resizable:
            return
        win.maxed = not win.maxed
        self.layout()
        self.remember()

    def cycle(self, d=1):
        """The next window comes to the top (``d`` 1), or the top one goes
        to the bottom (-1). False with fewer than two open."""
        shown = [w for w in self.wins if w.open]
        if len(shown) < 2:
            return False
        if d > 0:
            self.lift(shown[0])
        else:
            top = shown[-1]
            self.wins.remove(top)
            self.wins.insert(0, top)
            self.layout()
            self.remember()
        return True

    def task(self, win):
        """A press on the taskbar entry of ``win``: reopen it, raise it, or
        (the active one) hide it."""
        if not win.open or win is not self.active():
            self.lift(win)
        elif win.closable:
            self.close(win)

    def move(self, win, dx, dy):
        if win.maxed:
            return
        self._settle(win)
        _wx, _wy, ww, wh = self.work()
        win.x = min(max(win.x + dx, 0), max(0, ww - win.w))
        win.y = min(max(win.y + dy, 0), max(0, wh - win.h))
        self.layout()
        self.remember()

    def resize(self, win, dw, dh):
        if win.maxed or not win.resizable:
            return
        self._settle(win)
        _wx, _wy, ww, wh = self.work()
        win.w = min(max(win.w + dw, min(win.min_w, ww)), max(1, ww - win.x))
        win.h = min(max(win.h + dh, min(win.min_h, wh)), max(1, wh - win.y))
        self.layout()
        self.remember()

    # ---- the layout as plain data -------------------------------------------
    def snapshot(self):
        """The layout of the windows as plain data (dicts, lists, numbers,
        truth values and the window keys), for the application to store::

            {"version": 1,
             "windows": [{"key": key, "x": 2, "y": 1, "w": 40, "h": 12,
                          "open": True, "maxed": False}, ...]}

        ``windows`` is in z-order, the bottom window first. ``x``, ``y``,
        ``w``, ``h`` are what ``Window`` keeps: cells inside the work area,
        the rectangle a maximised window goes back to, None for a window
        that was never laid out. Nothing is read or written here."""
        return {"version": self.SNAPSHOT_VERSION,
                "windows": [{"key": win.key, "x": win.x, "y": win.y, "w": win.w,
                             "h": win.h, "open": bool(win.open), "maxed": bool(win.maxed)}
                            for win in self.wins]}

    def apply(self, snapshot):
        """Take a ``snapshot()`` back: every window it names gets the
        rectangle, the maximised state and the open state it had, and the
        named windows are stacked in the snapshot's order. Windows it does
        not name keep what they have and lie above the named ones, in the
        order they were in. A window that is not ``closable`` stays open
        whatever the snapshot says. A window being moved or sized with the
        mouse is let go, and the move/size mode ends; a press on a window's
        child goes on while that window is open, and ends as in ``close``
        when the snapshot closes it.

        Returns the keys the snapshot names that are not on the desk, in
        its order (the application may open those windows and apply again).
        An entry that is not a dict with a "key" is skipped, a missing or
        wrong value leaves that part of the window as it is (a truth value
        is no number), and a snapshot that is not a dict with a list under
        "windows" changes nothing: a stored layout that was edited by hand
        cannot break the desk. "version" is not looked at: a later version
        may add fields, which are not read here, and never gives a field of
        this one another meaning, so a snapshot of any version is applied
        as far as it is known."""
        missing = []
        entries = snapshot.get("windows") if isinstance(snapshot, dict) else None
        if not isinstance(entries, (list, tuple)):
            return missing
        by_key = {}
        for win in self.wins:
            try:
                by_key.setdefault(win.key, win)
            except TypeError:               # a key that cannot be hashed
                pass
        named = []
        for entry in entries:
            if not isinstance(entry, dict) or "key" not in entry:
                continue
            key = entry["key"]
            try:
                win = by_key.get(key)
            except TypeError:
                win = None
            if win is None:
                missing.append(key)
                continue
            if win in named:
                continue
            named.append(win)
            box = [_int_or_none(entry.get(n)) for n in ("x", "y", "w", "h")]
            if None not in box and box[2] > 0 and box[3] > 0:
                win.x, win.y, win.w, win.h = box
            if isinstance(entry.get("open"), bool):
                win.open = entry["open"] or not win.closable
            if isinstance(entry.get("maxed"), bool):
                win.maxed = entry["maxed"] and win.resizable
        if named:
            rest = [win for win in self.wins if win not in named]
            self.wins[:] = named + rest
        grab = self._grab
        if grab is not None:
            if grab[0] != "child":
                self._grab = None
            elif not grab[1].open:
                self._let_go(grab[1])   # its window was closed: see close()
        self._pressed = None
        self._last_press = None
        self._placing = None
        self.layout()
        self.remember()
        self.invalidate()
        return missing

    # ---- placing a window with the keys ---------------------------------------
    @property
    def move_size(self):
        """The window the keys move and size now (``begin_move_size``), or
        None."""
        placing = self._placing
        if placing is None:
            return None
        win = placing[0]
        if win not in self.wins or not win.open or win is not self.active() or win.maxed:
            return None
        return win

    def begin_move_size(self, win=None):
        """Start the move/size mode for ``win`` (default: the top window),
        raising it. Until it ends the arrows move the window by ``STEP``,
        Shift+arrows size it (a window that is not ``resizable`` is only
        moved), Enter ends the mode and Escape ends it and puts the window
        back where it was. Any other key and a mouse press end it too, and
        are then handled as always. The keys go to the mode before the
        app's own keys and before a raw window's child, so it places a
        terminal, and Escape is the mode's whatever ``App.on_escape`` does.
        The mode also ends, the window staying where it is, when the desk
        loses the focus and when a dialog or a menu opens. False (and no
        mode) for a maximised window, when there is no window and for a
        desk that has no room to lay its windows out."""
        if win is None:
            win = self.active()
        if win is None or win not in self.wins or win.maxed:
            return False
        if not win.open or win is not self.active():
            self.lift(win)
        else:
            self.layout()
        self._settle(win)
        if None in (win.x, win.y, win.w, win.h):
            return False                # never laid out: nothing to move yet
        self._placing = (win, win.x, win.y, win.w, win.h)
        self.invalidate()
        return True

    def end_move_size(self, keep=True):
        """End the move/size mode; ``keep`` False puts the window back
        where it was when the mode began. True when the mode was on."""
        placing, self._placing = self._placing, None
        if placing is None:
            return False
        win = placing[0]
        if not keep and win in self.wins:
            win.x, win.y, win.w, win.h = placing[1:]
            self.layout()
        self.remember()
        self.invalidate()
        return True

    _SIZES = {"SHIFT_LEFT": (-1, 0), "SHIFT_RIGHT": (1, 0), "SHIFT_UP": (0, -1),
              "SHIFT_DOWN": (0, 1)}

    def _place_key(self, key):
        """A key while the move/size mode may be on: True when the mode
        took it."""
        if self._placing is None:
            return False
        win = self.move_size
        if win is None:                     # the window went away, or another is on top
            self._placing = None
            return False
        step = self._MOVES.get(key)
        if step is not None:
            self.move(win, step[0] * self.STEP[0], step[1] * self.STEP[1])
        elif key in self._SIZES:
            step = self._SIZES[key]
            self.resize(win, step[0] * self.STEP[0], step[1] * self.STEP[1])
        elif key in ("ENTER", "KP_ENTER"):
            self.end_move_size()
        elif key == "ESCAPE":
            self.end_move_size(keep=False)
        else:
            self.end_move_size()
            return False
        self.invalidate()
        return True

    # ---- arranging ----------------------------------------------------------
    def tile(self):
        """Lay the open windows side by side over the whole work area, in
        taskbar order, rows top to bottom (a row with one window fewer
        gives each a little more width). The grid is the one whose smallest
        cell is largest (``TILE_ASPECT``) among those where every window
        gets at least its ``min_size``. Maximised windows are restored; the
        z-order and hidden windows are left alone.

        Returns True when tiled (also with no window open). When the
        windows cannot all fit at their minimum sizes, it calls ``cascade``
        instead and returns False."""
        shown = [w for w in self.order if w.open]
        n = len(shown)
        if not n:
            return True
        _wx, _wy, ww, wh = self.work()
        need_w = max(w.min_w for w in shown)
        need_h = max(w.min_h for w in shown)
        best = None
        for rows in range(1, n + 1):
            per = -(-n // rows)                 # windows in the fullest row
            cw, ch = ww // per, wh // rows      # its smallest cell
            if cw < need_w or ch < need_h:
                continue
            score = min(cw / self.TILE_ASPECT, ch)
            if best is None or score > best[0]:
                best = (score, rows)
        if best is None:
            self.cascade()
            return False
        rows = best[1]
        k = 0
        for r in range(rows):
            count = n // rows + (1 if r < n % rows else 0)
            y0, y1 = r * wh // rows, (r + 1) * wh // rows
            for c in range(count):
                x0, x1 = c * ww // count, (c + 1) * ww // count
                win = shown[k]
                k += 1
                win.maxed = False
                win.x, win.y, win.w, win.h = x0, y0, x1 - x0, y1 - y0
        self.layout()
        self.remember()
        return True

    def cascade(self):
        """Stack the open windows from the top-left corner, each
        ``CASCADE_STEP`` right of and below the one under it, in z-order (the
        active one ends furthest in), all the same size: the work area less
        the steps, at most three quarters of it, never below ``min_size``.
        Maximised windows are restored.

        Returns True when every title bar shows. When the steps run past
        the work area the positions wrap to the top-left again, so some
        title bars are covered, and it returns False."""
        shown = [w for w in self.wins if w.open]
        n = len(shown)
        if not n:
            return True
        _wx, _wy, ww, wh = self.work()
        dx, dy = self.CASCADE_STEP
        fw = min(ww - dx * (n - 1), ww * 3 // 4)
        fh = min(wh - dy * (n - 1), wh * 3 // 4)
        clear = True
        for k, win in enumerate(shown):
            w = max(1, min(ww, max(win.min_w, fw)))
            h = max(1, min(wh, max(win.min_h, fh)))
            x, y = k * dx, k * dy
            if x + w > ww or y + h > wh:
                clear = False
                x, y = x % max(1, ww - w + 1), y % max(1, wh - h + 1)
            win.maxed = False
            win.x, win.y, win.w, win.h = x, y, w, h
        self.layout()
        self.remember()
        return clear

    # ---- mouse --------------------------------------------------------------
    @staticmethod
    def _buttons(x, w, win=None):
        """``(close x, maximise x)`` of a title bar; None for a button the
        window or the bar's width has no room for."""
        shut = x + w - 3 if w >= 8 and (win is None or win.closable) else None
        slot = x + w - (6 if shut is not None else 3)
        grow = slot if w >= (14 if shut is not None else 8) and (
            win is None or win.resizable) else None
        return shut, grow

    def _task_at(self, ax):
        for x0, x1, win in self._tasks:
            if x0 <= ax < x1 and win in self.wins:
                return win
        return None

    def _in_child(self, win, ax, ay):
        child = win.child
        return child.x <= ax < child.x + child.w and child.y <= ay < child.y + child.h

    def child_at(self, lx, ly):
        """The child of the top window under the desk's cell ``(lx, ly)``
        when the cell is inside that child; None on a title bar, a frame,
        the bare desk and the taskbar. A drag between widgets finds the
        widget to drop on through this."""
        ax, ay = self.x + lx, self.y + ly
        win = self.window_at(ax, ay)        # never on the taskbar row: no window is
        if win is None or not self._in_child(win, ax, ay):
            return None
        return win.child

    def drop_accepts(self, payload, lx, ly, mods):
        """A drag between widgets is over the desk and over no child that
        takes drops. The desk takes none itself (None), but a drag that
        rests on a taskbar entry for ``TASK_HOLD`` seconds raises that
        entry's window (and opens a hidden one), so the drag can go on into
        it. A subclass that takes drops on its windows overrides this and
        ``on_drop`` (``window_at`` gives the window) and calls this for the
        taskbar."""
        ax, ay = self.x + lx, self.y + ly
        win = None
        if self.bar_rows() and ay == self.y + self.h - 1:
            win = self._task_at(ax)
        hold = self._hold
        if win is None:
            if hold is not None:
                self._hold = None
            return None
        now = self.clock()
        if hold is None or hold[0] is not win:
            self._hold = (win, now)
        elif hold[1] is not None and now - hold[1] >= self.TASK_HOLD:
            self._hold = (win, None)        # raised: once per stay
            if not win.open or win is not self.active():
                self.lift(win)
                self.invalidate()
        return None

    def drop_leave(self, app=None):
        """The drag left the desk, or ended."""
        if self._hold is not None:
            self._hold = None

    def on_click(self, app, lx, ly, btn=0):
        ax, ay = self.x + lx, self.y + ly
        self._grab = None
        if self._app is not app:
            self._app = app             # for a window closed during a press
        if self._placing is not None:
            self.end_move_size()
        part, win = self._click(app, ax, ay, btn)
        # what the press hit, for the Enter the app adds to a double click
        prev, self._last_press = self._last_press, (part, win)
        self._pressed = (part, win, prev)

    def _click(self, app, ax, ay, btn):
        """Act on a press; returns ``(part, window)``, the part one of
        "bar", "desk", "title", "button", "corner", "frame", "child"."""
        if self.bar_rows() and ay == self.y + self.h - 1:
            win = self._task_at(ax)
            if win is not None:
                self.task(win)
            return "bar", win
        win = self.window_at(ax, ay)
        if win is None:
            return "desk", None
        self.lift(win)
        x, y, w, h = self.rect(win)
        if ay == y and win.frame not in ("edge", "none"):
            shut, grow = self._buttons(x, w, win)
            if shut is not None and abs(ax - shut) <= 1:
                self.request_close(win, app)
                return "button", win
            if grow is not None and abs(ax - grow) <= 1:
                self.toggle_max(win)
                return "button", win
            if not win.maxed:
                self._settle(win)
                self._grab = ("move", win, ax - x, ay - y)
            return "title", win
        if (win.frame in ("classic", "box") and ay == y + h - 1
                and ax >= x + w - 2 and not win.maxed and win.resizable):
            self._settle(win)
            self._grab = ("size", win, x, y)            # the corner
            return "corner", win
        child = win.child
        if self._in_child(win, ax, ay) and not child.disabled:
            self._grab = ("child", win, 0, 0)
            if btn:
                _mouse(app, child, "on_click", ax - child.x, ay - child.y, btn)
            else:
                _mouse(app, child, "on_click", ax - child.x, ay - child.y)
            return "child", win
        return "frame", win

    def _double_click(self, pressed):
        """The Enter the app adds to a second press: True when it is spent
        here (anything but a child), a title bar pressed twice maximises
        or restores its window."""
        part, win, prev = pressed
        if part == "child":
            return False                    # the child's own double click
        if (part == "title" and prev is not None and prev[0] == "title"
                and prev[1] is win and win in self.wins and win.resizable):
            self._grab = None
            self._last_press = None
            self.toggle_max(win)
        return True

    def context_menu(self, app, lx, ly):
        """None over a window's child (a right click goes on to it);
        elsewhere ``on_menu(window, app)`` (``window`` None for the bare
        desktop or an empty part of the taskbar), when there is one."""
        ax, ay = self.x + lx, self.y + ly
        if self.bar_rows() and ay == self.y + self.h - 1:
            win = self._task_at(ax)
        else:
            win = self.window_at(ax, ay)
            if win is not None and self._in_child(win, ax, ay):
                return None
        if self.on_menu is None:
            return None
        return self.on_menu(win, app)

    def on_drag(self, app, lx, ly):
        self._pressed = None
        self._last_press = None             # a press after a drag is no double click
        grab = self._grab
        if grab is None:
            return
        what, win, gx, gy = grab
        ax, ay = self.x + lx, self.y + ly
        wx, wy, ww, wh = self.work()
        if what == "move":
            win.x = min(max(ax - gx - wx, 0), max(0, ww - win.w))
            win.y = min(max(ay - gy - wy, 0), max(0, wh - win.h))
            self.layout()
        elif what == "size":
            win.w = min(max(ax - gx + 1, min(win.min_w, ww)), max(1, ww - win.x))
            win.h = min(max(ay - gy + 1, min(win.min_h, wh)), max(1, wh - win.y))
            self.layout()
        else:
            child = win.child
            _mouse(app, child, "on_drag", ax - child.x, ay - child.y)

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        self._pressed = None
        grab, self._grab = self._grab, None
        if grab is None:
            return
        if grab[0] == "child":
            child = grab[1].child
            _mouse(app, child, "on_release", self.x + lx - child.x, self.y + ly - child.y)
        else:
            self.remember()

    def on_wheel(self, d, app):
        """Over a raw window the wheel goes to that window (raised or not);
        anywhere else to the child of the active window."""
        at = getattr(app, "mouse_at", None)
        if at is not None:
            win = self.window_at(at[0], at[1])
            if win is not None and win.raw:
                return self._raw_wheel(win, d, app, at)
        win = self.active()
        return bool(win is not None and win.child.on_wheel(d, app))

    @staticmethod
    def _raw_wheel(win, d, app, at):
        """The wheel event straight to the child's ``sink`` (a
        ``TerminalView`` sends it there only while it has the focus, and
        the desk keeps the focus); when the sink does not take it (no mouse
        mode) or the view is in copy mode, the child's own ``on_wheel``
        scrolls its history."""
        child = win.child
        sink = getattr(child, "sink", None)
        if sink is not None and not getattr(child, "copy_mode", False):
            lx = min(max(at[0] - child.x, 0), max(0, child.w - 1))
            ly = min(max(at[1] - child.y, 0), max(0, child.h - 1))
            if sink(("MOUSE_WHEEL_UP" if d < 0 else "MOUSE_WHEEL_DOWN", lx, ly, None)):
                return True
        return bool(child.on_wheel(d, app))

    def on_paste(self, text, app):
        """A paste goes whole to the child of the active window; a child
        without ``on_paste`` gets the characters through ``on_key``."""
        win = self.active()
        if win is None:
            return False
        handler = getattr(win.child, "on_paste", None)
        return bool(callable(handler) and handler(text, app))

    # ---- keys: the window.* actions ----------------------------------------
    @widget_action("window.cycle", keys=("F6",), label="@act.window.cycle")
    def act_cycle(self, app):
        self.cycle(1)

    @widget_action("window.cycle_back", keys=("SHIFT_F6",), label="@act.window.cycle_back")
    def act_cycle_back(self, app):
        self.cycle(-1)

    @widget_action("window.close", keys=("F8",), label="@act.window.close", enabled=_active)
    def act_close(self, app):
        win = self.active()
        if not win.closable:
            return False
        self.request_close(win, app)

    @widget_action("window.maximise", keys=("F9",), label="@act.window.maximise",
                   enabled=_active)
    def act_maximise(self, app):
        win = self.active()
        if not win.resizable:
            return False
        self.toggle_max(win)

    def _move_by(self, sx, sy):
        win = self.active()
        self.move(win, sx * self.STEP[0], sy * self.STEP[1])

    def _resize_by(self, sx, sy):
        win = self.active()
        if not win.resizable:
            return False
        self.resize(win, sx * self.STEP[0], sy * self.STEP[1])

    @widget_action("window.move_left", keys=("CTRL_LEFT",), label="@act.window.move_left",
                   enabled=_active)
    def act_move_left(self, app):
        self._move_by(-1, 0)

    @widget_action("window.move_right", keys=("CTRL_RIGHT",), label="@act.window.move_right",
                   enabled=_active)
    def act_move_right(self, app):
        self._move_by(1, 0)

    @widget_action("window.move_up", keys=("CTRL_UP",), label="@act.window.move_up",
                   enabled=_active)
    def act_move_up(self, app):
        self._move_by(0, -1)

    @widget_action("window.move_down", keys=("CTRL_DOWN",), label="@act.window.move_down",
                   enabled=_active)
    def act_move_down(self, app):
        self._move_by(0, 1)

    @widget_action("window.resize_left", keys=("SHIFT_LEFT",),
                   label="@act.window.resize_left", enabled=_active)
    def act_resize_left(self, app):
        return self._resize_by(-1, 0)

    @widget_action("window.resize_right", keys=("SHIFT_RIGHT",),
                   label="@act.window.resize_right", enabled=_active)
    def act_resize_right(self, app):
        return self._resize_by(1, 0)

    @widget_action("window.resize_up", keys=("SHIFT_UP",), label="@act.window.resize_up",
                   enabled=_active)
    def act_resize_up(self, app):
        return self._resize_by(0, -1)

    @widget_action("window.resize_down", keys=("SHIFT_DOWN",),
                   label="@act.window.resize_down", enabled=_active)
    def act_resize_down(self, app):
        return self._resize_by(0, 1)

    @widget_action("window.move_size", label="@act.window.move_size", enabled=_placeable)
    def act_move_size(self, app):
        return self.begin_move_size()

    _MOVES = {"LEFT": (-1, 0), "RIGHT": (1, 0), "UP": (0, -1), "DOWN": (0, 1)}

    def on_key(self, key, app):
        if self._placing is not None and self._place_key(key):
            return True
        pressed, self._pressed = self._pressed, None
        if key == "ENTER" and pressed is not None and self._double_click(pressed):
            return True
        win = self.active()
        if win is not None and win.raw:
            return bool(win.child.on_key(key, app))
        if self.run_key_action(key, app):
            return True
        if (self.taskbar and len(key) == 1 and key.isdigit()
                and 1 <= int(key) <= len(self.order)):
            self.task(self.order[int(key) - 1])
            return True
        win = self.active()
        if win is None:
            return False
        if win.child.on_key(key, app):
            return True
        step = self._MOVES.get(key)
        if step is not None:                # an arrow the child has no use for
            self.move(win, step[0] * self.STEP[0], step[1] * self.STEP[1])
            return True
        return False

    def capture(self, app, key):
        """An ``App.key_capture`` (``app.key_capture = desk.capture``): while
        the desk has the focus and its active window is raw, every key goes
        to that window before the app's own keys (Tab, F10, Ctrl+C, Alt
        letters and the rest). The child's own ``capture(app, key)`` is
        asked first when it has one (``FilePanels``, an editor: what it
        returns is the key that goes on, None when it took it), then the
        child's ``on_key``. Keys in ``pass_keys``, keys the child does not
        take and every key while the active window is not raw go on to the
        app, and so does every key while a modal dialog or menu is up
        (``App.capture_modals`` offers those keys here too). The keys of
        the move/size mode come before all of that, for any window."""
        if (self.hidden or app.focused() is not self
                or getattr(app, "overlay", None) is not None):
            return key
        if self._placing is not None and self._place_key(key):
            return None
        win = self.active()
        if win is None or not win.raw or key in self.pass_keys:
            return key
        own = getattr(win.child, "capture", None)
        if own is not None:
            key = own(app, key)
            if key is None:
                return None
        return None if self.on_key(key, app) else key

    # ---- drawing ------------------------------------------------------------
    def wallpaper(self, scr, t):
        """Paint the desk behind the windows (the whole desk rectangle).
        Override to decorate."""
        scr.fill(self.x, self.y, self.w, self.h, " ", "desktopFg", "desktopBg", 0)

    def _draw_window(self, scr, t, app, win, on, focused):
        x, y, w, h = self.rect(win)
        if w < 1 or h < 1:
            return
        if not win.maxed:
            scr.shadow(x, y, w, h)
        border = _tpart(t, "window", "borderFocus" if on else "border")
        bg = _tpart(t, "window", "bg")
        boxed = win.frame in ("classic", "box")
        if boxed and w >= 2 and h >= 2:
            scr.box(x, y, w, h, border, bg)
            if not win.maxed and win.resizable:
                scr.put(x + w - 1, y + h - 1, "◢", border, bg)
        else:
            scr.fill(x, y, w, h, " ", _tpart(t, "window", "fg"), bg, 0)
        if win.frame == "rule" or (boxed and w >= 2 and h >= 2):
            self._draw_title(scr, win, x, y, w, on, border, t)
        child = win.child
        if child.w > 0 and child.h > 0:
            with scr.clip(*win.content_rect(x, y, w, h)):
                paint(child, scr, t, app, on and focused)
        if win.frame == "edge":
            scr.edges(x, y, w, h)

    def _draw_title(self, scr, win, x, y, w, on, border, t=None):
        if win.frame == "classic":
            if on:
                fg, bg = _tpart(t, "window", "barFg"), _tpart(t, "window", "barBg")
            else:
                fg, bg = _tpart(t, "window", "titleDim"), _tpart(t, "window", "barDimBg")
            scr.fill(x, y, w, 1, " ", fg, bg, 0)
        else:
            fg = _tpart(t, "window", "title" if on else "titleDim")
            bg = _tpart(t, "window", "bg")
            if win.frame == "rule":
                scr.rule(x, y, w, fg=border, bg=bg)
        shut, grow = self._buttons(x, w, win)
        room = w - 4 - (3 if shut is not None else 0) - (3 if grow is not None else 0)
        # the marker of the move/size mode, then the window's own, then the title
        marks = [m for m in ("↔" if self.move_size is win else "", win.badge_text()) if m]
        text = " ".join(marks + [win.title])
        if room > 2 and win.frame != "classic":
            title = scr.fit(text, room - 2)
            scr.text(x + 2, y, " " + title + " ", fg, bg, BOLD if on else 0)
        elif room > 2:
            scr.put(x + 1, y, "■" if on else "□", fg, bg)
            scr.text(x + 3, y, text, fg, bg, BOLD if on else 0, clip=room - 1,
                     ellipsis=True)
        if grow is not None:
            scr.put(grow, y, "▣" if win.maxed else "□", fg, bg)
        if shut is not None:
            scr.put(shut, y, "×", fg, bg, BOLD)

    def _taskbar(self, scr, t, active, focused):
        if not self.bar_rows():
            return
        x, y, w = self.x, self.y + self.h - 1, self.w
        bar_bg = _tpart(t, "taskbar", "bg")
        item, muted = _tpart(t, "taskbar", "item"), _tpart(t, "taskbar", "muted")
        if focused:
            act = (_tpart(t, "taskbar", "selFg"), _tpart(t, "taskbar", "selBg"), BOLD)
        else:
            act = (_tpart(t, "taskbar", "active"), _tpart(t, "taskbar", "activeBg"), BOLD)
        scr.fill(x, y, w, 1, " ", _tpart(t, "taskbar", "fg"), bar_bg, 0)
        scr.text(x + 1, y, "≡", _tpart(t, "taskbar", "accent"), bar_bg, BOLD)
        tasks = []
        cx = x + 3
        for n, win in enumerate(self.order):
            # a hidden window's entry shows the mark in place of its whole
            # number (entry 10 and on too: no "·0")
            label = " %s %s " % (n + 1 if win.open else "·", win.title)
            if cx + len(label) > x + w:
                break
            if win is active:
                fg, bg, at = act
            elif win.open:
                fg, bg, at = item, bar_bg, 0
            else:
                fg, bg, at = muted, bar_bg, 0
            scr.text(cx, y, label, fg, bg, at)
            tasks.append((cx, cx + len(label), win))
            cx += len(label) + 1
        object.__setattr__(self, "_tasks", tasks)
        hint = self.hint_text
        if hint and x + w - len(hint) - 1 > cx + 1:
            scr.text(x + w - len(hint) - 1, y, hint, muted, bar_bg, 0)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        self.layout()
        if self._placing is not None and (
                not focused or getattr(app, "overlay", None) is not None):
            # The keys go elsewhere now: the mode is over, the window stays.
            self.end_move_size()
        active = self.active()
        with scr.clip(x, y, w, h):
            self.wallpaper(scr, t)
            wx, wy, ww, wh = self.work()
            with scr.clip(wx, wy, ww, wh):
                for win in self.wins:
                    if win.open:
                        self._draw_window(scr, t, app, win, win is active, focused)
            self._taskbar(scr, t, active, focused)

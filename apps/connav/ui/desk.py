"""Desk mode: every pane in a window of its own, beside shells, files and jobs.

ConNAV has one ``Desk`` in both modes. In commander mode the two panels fill
it in one window without a frame, and every other window fills it too when it
is in front. In desk mode (``DeskMode.on``) the windows have frames, places and
a taskbar. Changing the mode moves the ``Pane`` objects from one widget to the
other: no folder is listed again and a pane that only names its folder goes on
doing that.

The pane that had the keys last is the *active* one. The *target* is the one F5
and its like begin with: the pane that was active before, or the one the user
chose. It has a mark before its title. A pane whose window is hidden is no
target.

Kinds of windows. ``app.window_kinds[name]`` is a ``WindowKind``: how a window
becomes a part of a layout and how it is made again. A feature with a window
of its own adds one::

    app.window_kinds["find"] = WindowKind(FindWindow, state, make, look, name)
    app.desk_mode.add(FindWindow(...), "find-1")

The widget of a window has

``title_text()``   the text of its title, safe to draw
``close()``        the user closes it: ask when there is a reason, then
                   ``app.desk_mode.remove(widget)``
``framed``         set by ``DeskMode``: is there a frame around it?
``DESK_ONLY``      True: it is closed when desk mode ends
"""
from console_ui.help_window import help_rect
from console_ui.screen import display_width
from console_ui.widgets import Widget, place
from console_ui.widgets_files import ROLES
from console_ui.widgets_window import Desk, Window

from .. import text
from ..core import places
from .fit import cut_left, cut_middle
from .screen import CommanderPanels, PaneHost
from .viewer import DocumentWindow

__all__ = ["DeskMode", "DeskWindow", "JobsWindow", "LeftOut", "PaneWindow", "TARGET",
           "WindowKind"]

#: The mark before the title of the target.
TARGET = "\u00bb"
#: Columns of a title: the taskbar leaves out what does not fit.
TITLE = 24
#: How far right of and below the window with a file that was opened last the
#: next one opens.
BESIDE = (4, 1)


class LeftOut(Exception):
    """A window of a layout cannot be made again; ``str()`` is its name."""


class WindowKind:
    """``cls``     the class of the widget
    ``state(app, widget)``  JSON values, or None: not a part of a layout
    ``make(app, state, found)``  a new widget; raises ``LeftOut``
    ``look(app, state)``    what waits for the disk before that, on a worker:
                   its result is ``found``; raises ``LeftOut``. None: nothing
                   does, and the window is there with the first frame
    ``key``        the one key of a window there is one of, else None
    ``most``       windows of this kind that a layout can open

    ``state`` in ``make`` and ``look`` comes out of a file: any dict."""

    def __init__(self, cls, state, make, look=None, key=None, most=None):
        self.cls, self.state, self.make, self.look = cls, state, make, look
        self.key, self.most = key, most


class DeskWindow(Window):
    """A window that ``DeskMode`` looks after. ``placed``: it has a place on
    the desk; ``was_max``: it filled the desk when desk mode ended. ``given``:
    the place the program gave it; it has another one when the user moved it or
    changed its size. ``lent``: the window that made room for this one, and how
    to give it back (``DeskMode.add_beside``)."""

    placed = was_max = False
    given = lent = None

    @property
    def spot_now(self):
        return self.x, self.y, self.w, self.h

    def give(self):
        """The place it has now is the program's."""
        self.given = self.spot_now


class PaneWindow(PaneHost, Widget):
    """One pane. In a frame the list is one column wider on both sides than
    the window has room for, so its own border falls on the frame and is not
    drawn twice."""

    kind = "connav_pane"
    stretch = "both"
    MENUS = ("pane", "files", "commands", "shell", "options", "window")
    MIN = (24, 8)

    def __init__(self, app, pane):
        super().__init__(0, 0, 40, 12, focusable=False, frame="none")
        self.app, self.pane, self.framed = app, pane, False

    @property
    def panes(self):
        return (self.pane,)

    @property
    def other(self):
        return self.app.desk_mode.beside(self.pane)

    def shows(self, pane):
        return pane is self.pane

    def switch_panel(self, app=None):
        """Tab: the target gets the keys, and this pane is the target."""
        other = self.other
        if other is None:
            return False
        self.app.desk_mode.show(other)

    def title_text(self):
        at = self.pane.location
        return cut_middle(text.shown(places.own_name(self.app.core, at) or at), TITLE)

    def close(self):
        if len(self.app.panes) < 2:
            self.app.say(text.t("desk.last_pane"))
            return
        self.app.desk_mode.remove(self)
        self.app.drop_pane(self.pane)

    # ---- the widget ----------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        lst, out = self.pane.list, 1 if self.framed else 0
        at = (self.x - out, self.y, self.w + 2 * out, self.h)
        if (lst.x, lst.y, lst.w, lst.h) != at:
            place(lst, *at)
        lst.draw(scr, t, app, focused)

    def on_key(self, key, app):
        lst = self.pane.list
        if not app.desk.was_drawn(self):
            lst._unseen()               # nobody saw its rows yet
        return self.route(key, app, lambda key: bool(lst.on_key(key, app)))

    def child_at(self, lx, ly):
        """For a drag: the list takes the drop."""
        return self.pane.list

    def _on_list(self, lx, ly):
        return self.x + lx - self.pane.list.x, self.y + ly - self.pane.list.y

    def on_click(self, app, lx, ly, btn=0):
        self._pressed = True
        self.pane.list.on_click(app, *self._on_list(lx, ly), btn)

    def on_drag(self, app, lx, ly):
        self.pane.list.on_drag(app, *self._on_list(lx, ly))

    def on_release(self, app, lx, ly):
        self._pressed = False
        self.pane.list.on_release(app, *self._on_list(lx, ly))

    def on_wheel(self, d, app):
        return self.pane.list.on_wheel(d, app)


class JobsWindow(Widget):
    """The jobs of this run in a window that stays: what Shift+F12 shows."""

    kind = "connav_jobs"
    stretch = "both"
    MENUS = ("jobs",)
    MIN = (30, 5)

    def __init__(self, app):
        super().__init__(0, 0, 60, 10, focusable=False, frame="none")
        self.app, self.framed = app, False
        self.sel = self.top = 0

    @property
    def entry(self):
        """The job under the cursor, or None."""
        entries = self.app.board.entries
        return entries[min(self.sel, len(entries) - 1)] if entries else None

    def act(self, key):
        entry = self.entry
        if entry is None:
            return False
        self.app.board.act(entry, key)

    def title_text(self):
        return text.t("jobs.title")

    def close(self):
        self.app.desk_mode.remove(self)

    # ---- the widget ----------------------------------------------------------------
    def _move(self, to):
        self.sel = max(0, min(to, len(self.app.board.entries) - 1))

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        bg = ROLES["bg"]
        scr.fill(x, y, w, h, " ", "text", bg)
        rows, room = app.board.rows(w), max(1, h - 1)
        self._move(self.sel)
        self.top = max(self.sel - room + 1, min(self.top, self.sel, max(0, len(rows) - room)), 0)
        if not rows:
            scr.text(x + 1, y, text.t("pick.empty"), ROLES["muted"], bg, clip=w - 2)
        for n, (head, said) in enumerate(rows[self.top:self.top + room]):
            on = self.top + n == self.sel
            fg, back = ROLES["cursor" if focused else "cursor_idle"] if on else ("text", bg)
            scr.fill(x, y + n, w, 1, " ", fg, back)
            head = text.shown(head)
            scr.text(x + 1, y + n, head + cut_left(text.shown(said), w - 2 - display_width(head)),
                     fg, back, clip=w - 2, ellipsis=True)
        if h > 1:
            scr.text(x + 1, y + h - 1, text.t("jobs.window.hint"), ROLES["status"], bg,
                     clip=w - 2, ellipsis=True)

    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        page = max(1, self.h - 2)
        to = {"UP": self.sel - 1, "DOWN": self.sel + 1, "PGUP": self.sel - page,
              "PGDN": self.sel + page, "HOME": 0, "END": len(app.board.entries)}.get(key)
        if to is None:
            return self.run_key_action(key, app)
        self._move(to)
        app.invalidate()
        return True

    def on_click(self, app, lx, ly, btn=0):
        if self.top + ly < len(app.board.entries) and ly < max(1, self.h - 1):
            self.sel = self.top + ly
            app.invalidate()

    def on_wheel(self, d, app):
        self._move(self.sel + d)
        app.invalidate()
        return True


class DeskMode:
    """``app.desk_mode``: see the module text. All of it belongs to the loop
    thread."""

    def __init__(self, app):
        self.app = app
        self.on = False
        self.active = None              # the pane that had the keys last
        self._target = None             # the one before it, or the one the user chose
        self._panels = None             # the window of the two panels
        self._kept = {}                 # pane -> its window, while it is one of the panels
        self._made = 0
        self._moving = False            # the windows change; ``follow`` has to wait
        #: Where the user left a window with a file the last time, or None:
        #: ``(x, y, w, h)``. ``features.deskmode.Layouts`` keeps it in the file.
        self.wish = None

    # ---- windows --------------------------------------------------------------------
    @property
    def windows(self):
        """The windows that belong to the desk, the bottom one first: not the
        panels, and not the shell behind them."""
        return [w for w in self.app.desk.wins if isinstance(w, DeskWindow)]

    def window_of(self, child):
        return next((w for w in self.windows if w.child is child), None)

    def add(self, child, key, like=None):
        """Show ``child`` in a new window on top. ``like``: a window whose
        place it takes. Returns the window."""
        desk = self.app.desk
        win = DeskWindow(key, child.title_text(), child, raw=True,
                         min_size=getattr(child, "MIN", (20, 6)), badge=self._badge)
        if like is not None and like.placed:
            win.x, win.y, win.w, win.h = like.x, like.y, like.w, like.h
            win.placed, win.was_max = True, like.maxed if self.on else like.was_max
            win.give()
        elif self.on:
            self._place(win)
        self._dress(win)
        desk.memory.pop(key, None)
        desk.add(win)
        return win

    def key(self, kind):
        """A key no window has had."""
        self._made += 1
        return "%s-%d" % (kind, self._made)

    def add_pane(self, pane):
        return self.add(PaneWindow(self.app, pane), self.key("pane"))

    def remove(self, child):
        """Take the window of ``child`` away, without a question."""
        win = self.window_of(child)
        if win is not None:
            self.left(win)
            self.app.desk.remove(win)
            self.app.desk.memory.pop(win.key, None)
            if win.lent is not None:
                front, was, now = win.lent
                if (front.maxed, front.x, front.y, front.w, front.h) == now:
                    front.maxed, front.x, front.y, front.w, front.h = was
                    front.give()
                    self.app.desk.layout()

    def closing(self, win, _app=None):
        """``Desk.on_close``: the widget knows what to ask."""
        if win is not None and win.closable:
            win.child.close()
        return False

    def _badge(self, win):
        return TARGET if self.on and isinstance(win.child, PaneWindow) \
            and win.child.pane is self.target else ""

    def _dress(self, win):
        """Give a window the look of the mode."""
        if self.on:
            win.maxed = win.was_max
        else:
            win.maxed = True
        win.frame = "classic" if self.on else "none"
        win.closable = win.resizable = self.on
        win.child.framed = self.on

    def _place(self, win):
        """Where a window goes that has no place yet: three fifths of the
        desk, a step from the window in front; alone, four fifths of it. One
        with a file has a place of its own."""
        desk = self.app.desk
        _x, _y, ww, wh = desk.work()
        if ww < 1 or wh < 1:
            return
        if isinstance(win.child, DocumentWindow):
            win.x, win.y, win.w, win.h = self._for_document(win, ww, wh)
            win.placed = True
            win.give()
            return
        top = desk.active()
        part_of = 4 if top is None else 3
        w = min(ww, max(win.min_w, ww * part_of // 5))
        h = min(wh, max(win.min_h, wh * part_of // 5))
        x, y = (ww - w) // 2, (wh - h) // 2
        if top is not None and not top.maxed and top.x is not None:
            x, y = top.x + Desk.CASCADE_STEP[0], top.y + Desk.CASCADE_STEP[1]
            if x + w > ww or y + h > wh:
                x = y = 0
        win.x, win.y, win.w, win.h, win.placed = x, y, w, h, True

    def add_beside(self, child, key):
        """Show ``child`` in a new window that covers nothing of the one in
        front, which stays in front and keeps the keys. It takes the place of
        the target when that is free of the front window, else the largest free
        strip beside that; when there is none, the front window gives it half
        of the desk, and gets it back when the new one closes and nobody has
        moved it since."""
        desk = self.app.desk
        front = desk.active()
        win = self.add(child, key)
        if front is not None:
            spot = self._free_spot(front, win)
            if spot is None:
                was = front.maxed, front.x, front.y, front.w, front.h
                _x, _y, ww, wh = desk.work()
                half = min(ww, max(front.min_w, ww // 2))
                self.left(front)        # where the user had put it
                front.maxed, front.x, front.y, front.w, front.h = now = False, 0, 0, half, wh
                front.give()
                win.lent = front, was, now
                spot = half, 0, max(1, ww - half), wh
            win.x, win.y, win.w, win.h = spot
            win.placed, win.maxed = True, False
            desk.lift(front)
        return win

    def _free_spot(self, front, win):
        """``(x, y, w, h)`` on the desk beside the window ``front`` with room
        for ``win``, or None."""
        desk = self.app.desk
        left, top, ww, wh = desk.work()
        x, y, w, h = desk.rect(front)
        x, y = x - left, y - top
        for other in self._pane_windows():
            if other.open and other is not front and other.child.pane is self.target:
                ox, oy, ow, oh = desk.rect(other)
                ox, oy = ox - left, oy - top
                if ox >= x + w or ox + ow <= x or oy >= y + h or oy + oh <= y:
                    return ox, oy, ow, oh
        strips = [(x + w, 0, ww - x - w, wh), (0, 0, x, wh),
                  (0, y + h, ww, wh - y - h), (0, 0, ww, y)]
        strips = [s for s in strips if s[2] >= win.min_w and s[3] >= win.min_h]
        return max(strips, key=lambda s: s[2] * s[3]) if strips else None

    # ---- windows with a file --------------------------------------------------------
    def _for_document(self, win, ww, wh):
        """The place of a new window with a file on a desk of ``ww`` by ``wh``
        cells: a step from the one that was opened last, as large as that. When
        it would leave the desk, or there is none: where the user left one the
        last time; before that in the middle, like the help. A place that does
        not fit stays what it is: ``Desk.rect`` moves and cuts the window as
        long as the desk is too small."""
        desk = self.app.desk
        last = next((one for one in reversed(desk.order) if one is not win and one.open
                     and isinstance(one.child, DocumentWindow) and one.placed), None)
        if last is not None:
            x, y, w, h = last.spot_now if last.maxed else desk.rect(last)
            if not last.maxed:
                x, y = x - desk.x, y - desk.y
            x, y = x + BESIDE[0], y + BESIDE[1]
            if x + w <= ww and y + h <= wh:
                return x, y, w, h
        if self.wish is not None:
            return self.wish
        x, y, w, h = help_rect(self.app.cols, self.app.rows)
        return max(0, x - desk.x), max(0, y - desk.y), w, h

    def left(self, win):
        """``win`` goes, or ConNAV ends: when the user put it where it is, the
        next window with a file opens there."""
        if isinstance(win.child, DocumentWindow) and win.placed and win.given != win.spot_now:
            self.wish = win.spot_now

    def documents(self):
        """The windows with a file that can be seen, the bottom one first."""
        return [win for win in self.windows if win.open and isinstance(win.child, DocumentWindow)]

    def tile_documents(self, cascade=False):
        """Arrange those alone, over the whole desk. They come above the other
        windows, which stay where they are."""
        desk, shown = self.app.desk, self.documents()
        for win in shown:
            desk.lift(win)
        # the library arranges all windows of a desk: this one has no others
        only = Desk(shown, taskbar=desk.taskbar)
        only.order = [win for win in desk.order if win in shown]
        place(only, desk.x, desk.y, desk.w, desk.h)
        (only.cascade if cascade else only.tile)()
        for win in shown:
            win.give()
        desk.layout()
        desk.remember()
        self.app.invalidate()

    def name_windows(self):
        """The titles as they are now; before every frame."""
        for win in self.windows:
            title = win.child.title_text()
            if title != win.title:
                win.title = title

    # ---- panes ------------------------------------------------------------------------
    def copy_of(self, pane):
        """A new pane that will show the active tab of ``pane``. It counts as
        stored: nobody named the folder for this one, so what ``pane`` does
        not list the new one does not list either."""
        pane._keep()
        tab = pane.tab.copy()
        tab.stored = True
        return self.app.new_pane(tab)

    def _pane_windows(self):
        return [w for w in self.windows if isinstance(w.child, PaneWindow)]

    def follow(self):
        """The window in front may be another one: which pane is active?"""
        if self._moving:
            return
        host = self.app.host
        pane = None if host is None else host.pane
        if pane is not None and pane is not self.active:
            if self.active is not None:
                self._target = self.active
            self.active = pane
            self.app.invalidate()

    def beside(self, pane):
        """The target, for a command of ``pane``: a pane whose window is
        open, or None."""
        seen = []
        for win in reversed(self.app.desk.wins):
            if win.open and isinstance(win.child, PaneHost):
                child = win.child
                seen += [child.pane, child.other] if isinstance(child, CommanderPanels) \
                    else [child.pane]
        seen = [p for p in seen if p is not None and p is not pane]
        return self._target if self._target in seen else seen[0] if seen else None

    @property
    def target(self):
        return self.beside(self.active)

    def aimed(self):
        """The name of the target for the key bar, while another window covers
        the title that has the mark; else ""."""
        target, desk = self.target if self.on else None, self.app.desk
        at = next((i for i, w in enumerate(desk.wins) if isinstance(w.child, PaneWindow)
                   and w.child.pane is target), None)
        if target is None or at is None:
            return ""
        x, y, w, _h = desk.rect(desk.wins[at])
        for win in desk.wins[at + 1:]:
            left, top, wide, high = desk.rect(win)
            if win.open and top <= y < top + high and left < x + w and x < left + wide:
                return "%s %s" % (TARGET, desk.wins[at].child.title_text())
        return ""

    def pair(self):
        """``((left, right), index of the active one)``: the two panes that
        would be the panels now. They need not be two: one window alone is
        both."""
        rest = [w.child.pane for w in reversed(self._pane_windows())]
        active = self.active if self.active in rest else rest[0] if rest else self.app.panels.panes[0]
        other = self.beside(active) or next((p for p in rest if p is not active), active)
        wins = {w.child.pane: w for w in self._pane_windows()}

        def spot(pane):
            win = wins.get(pane)
            return (0, 0) if win is None or win.x is None else (win.x, win.y)

        if spot(active) <= spot(other):
            return (active, other), 0
        return (other, active), 1

    def aim(self, pane):
        """Make ``pane`` the target. False when it cannot be."""
        if pane is None or pane is self.active:
            return False
        self._target = pane
        self.app.invalidate()

    def aim_next(self):
        """The next pane window in the order of the taskbar is the target."""
        panes = [w.child.pane for w in self.app.desk.order
                 if w.open and isinstance(w.child, PaneWindow)]
        rest = [p for p in panes if p is not self.active]
        if not rest:
            return False
        now = self.target
        return self.aim(rest[(rest.index(now) + 1) % len(rest)] if now in rest else rest[0])

    def show(self, pane):
        """Bring the window of ``pane`` to the front."""
        for win in self._pane_windows():
            if win.child.pane is pane:
                self.app.desk.lift(win)

    # ---- the modes ----------------------------------------------------------------------
    def toggle(self):
        if self.on:
            self.to_commander()
        else:
            self.to_desk()

    def _change(self, on):
        """The look of every window for the other mode."""
        desk = self.app.desk
        self.on = on
        desk.taskbar = on
        desk.end_move_size()
        self.app.arrange()              # the height of the desk is another one
        # in the order they were opened in: a window with a file goes beside the last one
        for win in [one for one in desk.order if isinstance(one, DeskWindow)]:
            if not on:
                win.was_max = win.maxed
            elif not win.placed:
                self._place(win)
            self._dress(win)

    def _bare(self, window):
        """The panels go: what shows below them (the shell) is hidden."""
        wins = self.app.desk.wins
        for win in wins[:wins.index(window)]:
            if not isinstance(win, DeskWindow):
                win.open = False

    def begin(self):
        """Desk mode without a window: a layout brings them. The panels go."""
        desk = self.app.desk
        self._moving = self.on = True
        self._kept.clear()
        self._panels = desk.find("panels")
        if self._panels is not None:
            self._bare(self._panels)
            desk.remove(self._panels)
        self._change(True)
        self._moving = False

    def to_desk(self):
        """The two panels become two windows, where they are now."""
        app, desk = self.app, self.app.desk
        panels = app.panels
        panels.drop_cover()
        left, right = panels.panes
        active, other = (right, left) if panels.active_index else (left, right)
        self._panels = window = desk.find("panels")
        above = [w for w in desk.wins[desk.wins.index(window) + 1:] if w.open]
        part_of = panels.ratio if 0.1 < panels.ratio < 0.9 else 0.5
        self._moving = True
        try:
            self.on = True              # new windows get their look with it
            self._bare(window)
            desk.remove(window)
            self._change(True)
            for pane in (left, right):
                win = self._kept.pop(pane, None)
                if win is None:
                    win = self.add_pane(pane)
                    _x, _y, ww, wh = desk.work()
                    cut = max(1, min(ww - 1, int(round(ww * part_of))))
                    win.x, win.w = (0, cut) if pane is left else (cut, max(1, ww - cut))
                    win.y, win.h, win.placed = 0, wh, True
                else:
                    self._dress(win)
                    desk.add(win)
            self._kept.clear()
            self.show(active)
            for win in above:
                desk.lift(win)
            self.active, self._target = active, other
        finally:
            self._moving = False
        desk.layout()
        app.invalidate()

    def to_commander(self):
        """The active pane and the target become the two panels; the other
        windows stay behind them."""
        app, desk = self.app, self.app.desk
        for win in self.windows:
            if getattr(win.child, "DESK_ONLY", False):
                win.child.close()
        (left, right), index = self.pair()
        active = right if index else left
        if left is right:               # there is one window with a pane
            right = self.copy_of(left)
            app.post(right.open_stored)
        other = left if active is right else right
        wins = {w.child.pane: w for w in self._pane_windows()}
        self._moving = True
        try:
            for pane in (left, right):
                win = wins.get(pane)
                if win is not None:
                    win.was_max = win.maxed
                    self._kept[pane] = win
                    desk.remove(win)
            self._change(False)
            panels = app.panels
            panels.set_panel(0, left.list)
            panels.set_panel(1, right.list)
            panels.active_index = int(right is active)
            panels.reveal(active)
            desk.add(self._panels)
            self._panels.maxed = True
            self.active, self._target = active, other
        finally:
            self._moving = False
        desk.layout()
        app.fill_below(active)
        app.invalidate()

    # ---- arranging -------------------------------------------------------------------------
    def tile(self, cascade=False):
        self._free()
        (self.app.desk.cascade if cascade else self.app.desk.tile)()
        for win in self.windows:
            if win.open:
                win.give()

    def _free(self):
        """The shell behind the panels fills the desk and is no window of
        it."""
        for win in self.app.desk.wins:
            if win.open and not isinstance(win, DeskWindow):
                self.app.desk.close(win)

    # ---- layouts ----------------------------------------------------------------------------
    def kind_of(self, child):
        """``(name, WindowKind)`` of a widget, or None."""
        return next(((name, kind) for name, kind in self.app.window_kinds.items()
                     if isinstance(child, kind.cls)), None)

    def layout(self):
        """The windows as JSON values; see ``core.layouts``."""
        app, windows, target = self.app, {}, None
        for win in self.windows:
            name, kind = self.kind_of(win.child) or (None, None)
            state = None if kind is None else kind.state(app, win.child)
            if state is not None:
                windows[win.key] = {"kind": name, "state": state}
                if isinstance(win.child, PaneWindow) and win.child.pane is self.target:
                    target = win.key
        desk = app.desk.snapshot()
        desk["windows"] = [w for w in desk["windows"] if w["key"] in windows]
        return {"version": 1, "windows": windows, "desk": desk, "target": target}

    def restack(self, snapshot, keys):
        """Give the windows the places of a ``snapshot``; ``keys``: the key
        there -> the window here."""
        entries = [dict(e, key=keys[e["key"]].key) for e in snapshot["windows"]
                   if e["key"] in keys]
        for win in keys.values():
            win.placed = True
        self.app.desk.apply({"version": 1, "windows": entries})
        for win in keys.values():
            win.give()

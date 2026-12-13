"""
appview.py: AppView, a live console_ui App shown inside a widget.

The inner app is a complete ``App`` with its own screen, theme, focus and
pages. The view composes it into its own buffer on every draw and copies the
cells out, each colour resolved through the *inner* palette to ``#rrggbb``,
so an inner app in another theme keeps its colours whatever the outer theme
is.

    from demo.kit.appview import AppView

    def make(cols, rows):                       # called for the view's size
        app = App(cols=cols, rows=rows, theme="dracula")
        app.add(Button(2, 1, "&OK"))
        return app

    view = AppView(40, 2, 50, 20, make=make)                    # 1:1, takes focus
    wall = AppView(2, 2, 25, 8, make=make, mode="thumb", theme="tokyo-night")
    still = AppView(2, 12, 25, 8, make=make, mode="thumb", live=False)

Modes
-----
``"cells"``  one inner cell per cell; the inner app is ``w`` x ``h``.
``"thumb"``  two inner columns and two inner rows per cell, drawn as ``▀``
             with the upper pair as foreground and the lower pair as
             background; the inner app is ``2w`` x ``2h``. A cell counts with
             its background colour, a block glyph (``█ ▓ ▀ ▄`` ...) with the
             share of foreground it covers, so shaders and pictures survive,
             and any other glyph tints the background by ``ink`` (0 = pure
             backgrounds), which leaves text as a faint texture.

Input (``"cells"`` mode, while the view has the focus)
------------------------------------------------------
Keys the outer app hands to the focused widget go to the inner app, mouse
events over the view go to it with translated coordinates, a paste too.

The outer app keeps Tab and Shift+Tab (they move the outer focus, so Tab
always leaves the view), Ctrl+Q, its own menu keys and, when it has an
``on_escape`` that takes it, Esc. ``leave_key`` (Ctrl+G) also leaves. Inside
the view the arrow keys move the inner focus, as in any console_ui app.

A page that wants every key inside (Tab, Esc, F10 for the inner menu)
routes them from ``app.key_capture``:

    app.key_capture = lambda app, key: view.capture_key(app, key)

``leave_key`` is then the way out; Ctrl+Q still reaches the outer app.

Dialogs of the inner app work: while one is open the view reads the outer
app's input through ``app.modal`` and repaints the outer app, so the inner
dialog shows in place and gets the keys and the mouse until it closes. Like
any widget that opens a dialog from a key, this needs the outer app's loop
(``run()`` or the test Harness); the outer ``key_capture`` is not consulted
while the dialog is open.

``send(event)`` hands the inner app any event in its own coordinates and
``to_inner(x, y)`` translates a position, for what the library does not
deliver to widgets (pointer motion for inner tooltips, say). The outer copy
key copies the inner focused widget's selection.

Time
----
``tick()`` runs one pass of the inner app's loop without input: its
``on_tick``, work queued with ``post()`` (worker results), toast and
tooltip timers. Call it from the page's ``tick(app, now)``. Like a draw it
stops at ``max_depth``, so an app that shows itself can tick its views. ``animating`` is
True while an inner widget animates, which makes the outer app repaint at
animation speed. ``live=False`` composes the inner app once and replays
those cells until ``refresh()``: what a wall of thumbnails wants.

The terminal
------------
The inner app never writes to it. Its transport is replaced by one that
drops frames, the bell, the window title and clipboard sequences (a default
``App`` would send the bell, the title and its dialogs' frames to stdout).

Private API
-----------
``App._compose`` and ``App._dispatch`` have no public equivalent; they are
used here and nowhere else in the demo, and ``tests/test_demo_kit.py`` pins
both names.
"""
import threading
import time

from console_ui import REVERSE
from console_ui.screen import resolve_color
from console_ui.themes import THEMES
from console_ui.transport import Transport
from console_ui.widgets import Widget

__all__ = ["AppView", "ViewTransport"]


class _Pass(str):
    """The event ``tick()`` feeds the inner loop. It reads as a focus
    report: a modal loop hands that to its handler untouched and the macro
    recorder skips it."""


_PASS = _Pass("FOCUS_IN")


def _no_overlay(scr):
    """Overlay of the outer app while an inner dialog is open: nothing to
    draw (the inner dialog is in the view), but the outer app must know a
    modal is up so it holds back ``on_resize``."""


class ViewTransport(Transport):
    """What the inner app has in place of a terminal. Output goes nowhere;
    input is whatever the view decides (see ``AppView._read``)."""

    def __init__(self, view):
        self.view = view

    def write(self, s):
        # The inner app sends a frame only when its screen changed since the
        # last one it sent: the view's sign that its kept cells are stale.
        if s:
            self.view._changed()

    def read_events(self, first_timeout):
        return self.view._read(first_timeout)

    def set_title(self, s):
        pass

    def bell(self):
        pass


# How much of a cell a block glyph fills with the foreground colour.
_COVER = {"█": 1.0, "▓": 0.75, "▒": 0.5, "░": 0.25,
          "▀": 0.5, "▄": 0.5, "▌": 0.5, "▐": 0.5, "▚": 0.5, "▞": 0.5,
          "▇": 0.875, "▉": 0.875, "▆": 0.75, "▊": 0.75, "▅": 0.625, "▋": 0.625,
          "▃": 0.375, "▍": 0.375, "▂": 0.25, "▎": 0.25, "▁": 0.125, "▏": 0.125,
          "▛": 0.75, "▜": 0.75, "▙": 0.75, "▟": 0.75,
          "▘": 0.25, "▝": 0.25, "▖": 0.25, "▗": 0.25}


class _Colors:
    """The colour tables of one inner palette: ``hex[role]`` is the
    ``#rrggbb`` a role resolves to, ``ink[(glyph, fg, bg, at)]`` the packed
    0xRRGGBB a whole cell shows as in a thumbnail."""

    def __init__(self, palette, ink):
        self.palette = palette
        self.snap = dict(palette) if isinstance(palette, dict) else None
        self.amount = ink
        self.hex = _HexTable(palette)
        self.ink = _InkTable(palette, ink)

    def fits(self, palette, ink):
        return (palette is self.palette and ink == self.amount
                and (self.snap is None or palette == self.snap))


class _HexTable(dict):
    def __init__(self, palette):
        super().__init__()
        self.palette = palette

    def __missing__(self, role):
        if len(self) > 16384:               # a picture's literal colours
            self.clear()
        v = self[role] = "#%02x%02x%02x" % resolve_color(self.palette, role)
        return v


class _InkTable(dict):
    def __init__(self, palette, ink):
        super().__init__()
        self.palette = palette
        self.amount = ink

    def __missing__(self, key):
        if len(self) > 65536:
            self.clear()
        ch, fg, bg, at = key
        f = resolve_color(self.palette, fg)
        b = resolve_color(self.palette, bg)
        if at & REVERSE:
            f, b = b, f
        k = _COVER.get(ch)
        if k is None:
            if not ch or ch.isspace():
                k = 0.0
            elif 0x2800 <= ord(ch[0]) <= 0x28FF:        # braille dots
                k = bin(ord(ch[0]) - 0x2800).count("1") / 8.0
            else:
                k = self.amount
        if k <= 0.0:
            r, g, bl = b
        elif k >= 1.0:
            r, g, bl = f
        else:
            r = int(b[0] + (f[0] - b[0]) * k + 0.5)
            g = int(b[1] + (f[1] - b[1]) * k + 0.5)
            bl = int(b[2] + (f[2] - b[2]) * k + 0.5)
        v = self[key] = (r << 16) | (g << 8) | bl
        return v


class _PackedHex(dict):
    """0xRRGGBB -> '#rrggbb'."""

    def __missing__(self, v):
        if len(self) > 65536:
            self.clear()
        s = self[v] = "#%06x" % v
        return s


_PACKED = _PackedHex()


def _animating(widgets, mark):
    """Does a visible widget (or one inside a container) animate? With
    ``mark`` each one found, and every container around it, is invalidated
    so its draw cache does not replay a stale frame: what the app's own
    loop does on its tick."""
    found = False
    for w in widgets:
        if getattr(w, "hidden", False):
            continue
        hit = bool(getattr(w, "animating", False))
        hook = getattr(type(w), "children", None)   # through the class, as the app does
        kids = tuple(hook(w) or ()) if callable(hook) else ()
        if kids and _animating(kids, mark):
            hit = True
        if hit:
            found = True
            if mark:
                invalidate = getattr(w, "invalidate", None)
                if invalidate is not None:
                    invalidate()
    return found


class AppView(Widget):
    """A live ``App`` inside a widget; see the module text.

    ``app``        the inner app, or
    ``make``       ``make(cols, rows) -> App``, called when the view first
                   has a size (give one of the two; ``make`` wins on a rebuild)
    ``mode``       ``"cells"`` (1:1) or ``"thumb"`` (2x2 cells per cell)
    ``theme``      theme key applied to the inner app whenever it is adopted
    ``rebuild``    with ``make``: a size change calls ``make`` again (True,
                   the default: the layout is always right, inner state is
                   lost) or sends the inner app a RESIZE as a terminal would
                   (False: state is kept, the inner app must re-lay out)
    ``live``       False composes once and replays the cells until ``refresh()``
    ``ink``        thumbnails: how much a text glyph tints its cell, 0..1
    ``leave_key``  key that moves the outer focus on from the view
    ``size``       ``(cols, rows)`` to fix the inner size; None follows the view
    ``max_depth``  views nested deeper than this (an app showing itself)
                   stay blank instead of building another app

    ``inner`` is the inner app (None until built). The view is focusable in
    ``"cells"`` mode only."""

    kind = "appview"
    stretch = "both"

    #: How many views are composing or ticking their inner app right now on
    #: this thread, outermost first: ``_nesting.depth``, read through
    #: ``nesting_depth()``. Per thread, so apps run side by side on several
    #: threads (examples/web_share_inproc.py) do not count each other's views.
    _nesting = threading.local()

    @classmethod
    def nesting_depth(cls):
        """How many views are composing or ticking an inner app right now
        on the calling thread (0 outside any view)."""
        return getattr(cls._nesting, "depth", 0)

    @classmethod
    def _nest(cls, step):
        cls._nesting.depth = getattr(cls._nesting, "depth", 0) + step

    def __init__(self, x, y, w, h, app=None, make=None, mode="cells", theme=None,
                 rebuild=True, live=True, ink=0.3, leave_key="CTRL_G", size=None,
                 max_depth=3, name=None):
        if mode not in ("cells", "thumb"):
            raise ValueError("AppView mode must be 'cells' or 'thumb', not %r" % (mode,))
        super().__init__(x, y, w, h, focusable=(mode == "cells"), name=name)
        self.mode = mode
        self.make = make
        self.theme = theme
        self.rebuild = bool(rebuild)
        self.live = bool(live)
        self.ink = max(0.0, min(1.0, float(ink)))
        self.leave_key = leave_key
        self.size = None if size is None else (int(size[0]), int(size[1]))
        self.max_depth = int(max_depth)
        self._inner = None
        self._host = None           # the outer app, learned from draw and events
        self._colors = None
        self._still = None          # (key, cells) of a live=False view
        self._pointer = None        # last inner pointer position, for the wheel
        self._last_down = None      # (time, btn) of the last click sent in
        self._skip_enter = False    # the outer app's double-click ENTER is due
        self._pass = False          # tick(): the next read is the pass event
        self._ticking = False       # inside tick()'s loop pass
        self._nested = 0            # inner dialogs reading the outer input
        self._gone = False          # the outer input ended
        self._declined = None       # the size make() returned None for
        self._kept = None           # (key, epoch, rows) of a view that keeps its frames
        self._epoch = 0             # moves whenever the inner app may have changed
        self._screen_at = -1        # the epoch the inner screen was last sent at
        if app is not None:
            self._adopt(app)

    # ---- the inner app ------------------------------------------------------
    @property
    def inner(self):
        return self._inner

    def inner_size(self):
        """``(cols, rows)`` the inner app should have now."""
        if self.size is not None:
            return self.size
        if self.mode == "thumb":
            return self.w * 2, self.h * 2
        return self.w, self.h

    def _adopt(self, app):
        app.transport = ViewTransport(self)
        app.fps = 0                 # the outer app paces the frames
        if self.theme and not (getattr(app, "theme_key", None) == self.theme
                               and self.theme in THEMES
                               and getattr(app, "palette", None) is THEMES[self.theme]):
            # (an app already in the theme is left as it is: a theme switch
            # makes every app of the process lay out again)
            app.set_theme(self.theme)
        self._inner = app
        self._still = None
        self._kept = None
        self._pointer = None
        self._gone = False
        return app

    def set_app(self, app, frame=None):
        """Show another app (None empties the view when there is no ``make``).
        ``frame`` is what ``kept_frame()`` gave for this app when it was
        shown here before and has not moved since: a view that keeps its
        frames starts from those cells instead of composing it again."""
        self._declined = None
        if app is None:
            self._inner = None
            self._still = None
            self._kept = None
        else:
            self._adopt(app)
            if frame is not None and frame[0] is app:
                object.__setattr__(self, "_kept", (frame[1], self._epoch, frame[2]))

    def kept_frame(self):
        """The cells kept of the inner app's last frame, for ``set_app``
        (None when there are none, or they are out of date)."""
        kept, inner = self._kept, self._inner
        if kept is None or inner is None or kept[1] != self._epoch:
            return None
        return (inner, kept[0], kept[2])

    def reset(self, make=None):
        """Drop the inner app; it is built again on the next draw. With
        ``make`` from another factory (a preview switching to another page)."""
        if make is not None:
            self.make = make
        self.set_app(None)
        self.invalidate()

    def set_theme(self, key):
        """Theme of the inner app, kept across rebuilds."""
        self.theme = key
        if self._inner is not None and key:
            self._inner.set_theme(key)
        self.refresh()

    def refresh(self):
        """Compose again on the next draw (a ``live=False`` view, or one
        that keeps its frames)."""
        self._still = None
        self._kept = None
        self.invalidate()

    @property
    def changes(self):
        """A count that moves whenever the inner app may have changed (it
        sent a frame, took an event, was built, reset or re-themed)."""
        return self._epoch

    def _changed(self, screen=True):
        """Something in the inner app changed: kept cells are stale.
        ``screen``: the inner screen already holds the new frame (the
        inner app has just sent it)."""
        object.__setattr__(self, "_epoch", self._epoch + 1)
        if screen:
            object.__setattr__(self, "_screen_at", self._epoch)
        # The one write idle_repaint="auto" sees: the bookkeeping of a pass
        # (_pass, _ticking, the epoch) bypasses the write count, so a view
        # whose inner app did not change composes no outer frame.
        self.invalidate()

    def ensure(self):
        """The inner app, built or resized for the view's size. None while
        the view has no area or nothing to show."""
        cols, rows = self.inner_size()
        if cols < 1 or rows < 1:
            return None
        inner = self._inner
        if inner is None:
            if self.make is None:
                return None
            inner = self._build(cols, rows)
            if inner is None:
                return None
        if (inner.cols, inner.rows) != (cols, rows):
            if (self.make is not None and self.rebuild
                    and not self._nested and not self._ticking):
                inner = self._build(cols, rows) or inner
            if (inner.cols, inner.rows) != (cols, rows):
                inner._dispatch(("RESIZE", cols, rows, None))
        return inner

    def _build(self, cols, rows):
        """``make(cols, rows)``, adopted. A factory may return None for a
        size it has nothing to show at; it is asked again when the size
        changes."""
        if self._declined == (cols, rows):
            return None
        app = self.make(cols, rows)
        if app is None:
            self._declined = (cols, rows)
            return None
        self._declined = None
        return self._adopt(app)

    # ---- time ---------------------------------------------------------------
    @property
    def animating(self):
        inner = self._inner
        return bool(self.live and inner is not None and _animating(inner.widgets, False))

    def tick(self, full=True):
        """Advance the inner app by one loop pass without input: queued
        ``post()`` work, ``on_tick``, the toast, tooltip and animation
        timers. ``full=False`` calls ``on_tick`` only. Returns False when
        there is no inner app, and for a view nested ``max_depth`` deep.

        The pass paints the inner app and ticks its page, which may hold
        views of its own. It counts as one level of nesting, as a draw
        does: without that an app showing itself would build one more
        app per level on every tick, without end."""
        if AppView.nesting_depth() >= self.max_depth:
            return False
        inner = self.ensure()
        if inner is None:
            return False
        AppView._nest(1)
        try:
            if not full or self._nested or self._ticking:
                inner.on_tick()
                self._changed(False)
                return True
            extra = []

            def handle(ev):
                if ev is _PASS:
                    return None
                extra.append(ev)            # injected input: dispatch it after
                return inner._CONTINUE

            flag = object.__setattr__      # bookkeeping, not a change: see _changed
            flag(self, "_pass", True)
            flag(self, "_ticking", True)
            try:
                inner.modal(handle, None)
            finally:
                flag(self, "_pass", False)
                flag(self, "_ticking", False)
            for ev in extra:
                inner._dispatch(ev)
            if extra:
                self._changed(False)
            return True
        finally:
            AppView._nest(-1)

    def _read(self, timeout):
        """Input for the inner app's loop. Only a modal loop ever asks (the
        inner ``run()`` is never called): the single pass of ``tick()``, or
        a dialog the inner app opened."""
        if self._pass:
            object.__setattr__(self, "_pass", False)
            return [_PASS]
        host = self._host
        if host is None or self._gone:
            return []       # nobody to ask: the inner loop's lost-input guard ends the dialog
        got = []

        def handle(ev):
            got.append(ev)
            return None

        # One event of the outer app's input per call. Its modal loop does
        # the rest: paints the outer app (the inner dialog with it), runs
        # its tick, applies its resizes.
        self._nested += 1
        try:
            host.modal(handle, _no_overlay)
        finally:
            self._nested -= 1
        if not got or got[0] == "EOF":
            # The outer input ended (EOF means quit to an app, and no dialog
            # would act on it). Empty reads from here on end the inner
            # dialog through the loop's own lost-input guard.
            self._gone = True
            if got:
                host.quit()
            return []
        return [self._to_inner_event(got[0])]

    # ---- input --------------------------------------------------------------
    def to_inner(self, x, y):
        """Outer screen position -> inner screen position."""
        if self.mode == "thumb":
            return (x - self.x) * 2, (y - self.y) * 2
        return x - self.x, y - self.y

    def _to_inner_event(self, ev):
        if (isinstance(ev, tuple) and len(ev) >= 3 and isinstance(ev[0], str)
                and ev[0].startswith("MOUSE_")):
            x, y = self.to_inner(ev[1], ev[2])
            return (ev[0], x, y) + tuple(ev[3:])
        return ev

    def send(self, ev, app=None):
        """Hand the inner app one event in its own coordinates: a key name,
        a mouse tuple, ``("PASTE", text)``. ``app`` is the outer app when
        the caller has it. False when there is no inner app."""
        if app is not None:
            self._host = app
        inner = self.ensure()
        if inner is None:
            return False
        inner._dispatch(ev)
        self._changed(False)
        host = self._host
        if host is not None:
            host.invalidate()
        return True

    def _leave(self, app):
        app.move_focus(1)

    def on_key(self, key, app):
        if self.mode != "cells":
            return False
        if key == "ENTER" and self._skip_enter:
            # The outer app adds an ENTER to a double-click. The inner app
            # saw both clicks and has added its own.
            self._skip_enter = False
            return True
        self._skip_enter = False
        if self.leave_key and key == self.leave_key:
            self._leave(app)
            return True
        # Every key belongs to the inner app; with no inner app the outer
        # one keeps its own handling (arrows move the focus, F1 helps).
        return self.send(key, app)

    def capture_key(self, app, key):
        """For ``app.key_capture``: while the view has the focus every key
        goes to the inner app (Tab, Esc and F10 included) and None is
        returned; ``leave_key`` moves the outer focus on. Ctrl+Q, Ctrl+C
        and any key while the view is not focused are returned unchanged."""
        if (self.mode != "cells" or self.hidden or self.disabled
                or key in ("CTRL_Q", "CTRL_C") or app.focused() is not self):
            return key
        self._skip_enter = False
        if self.leave_key and key == self.leave_key:
            self._leave(app)
            return None
        return None if self.send(key, app) else key

    def on_paste(self, text, app):
        if self.mode != "cells":
            return False
        return self.send(("PASTE", text), app)

    def copy_text(self):
        inner = self._inner
        w = inner.focused() if inner is not None and self.mode == "cells" else None
        getter = getattr(w, "copy_text", None)
        return getter() if callable(getter) else ""

    def on_click(self, app, lx, ly, btn=0):
        if self.mode != "cells":
            return
        self._pointer = (lx, ly)
        self.send(("MOUSE_DOWN", lx, ly, btn), app)
        # The same rule the outer app applies right after this returns.
        now = time.monotonic()
        last = self._last_down
        double = (last is not None and btn == 0 and last[1] == 0
                  and now - last[0] <= app.DOUBLE_CLICK_SECS)
        self._last_down = None if double else (now, btn)
        self._skip_enter = double

    def on_drag(self, app, lx, ly):
        if self.mode != "cells":
            return
        self._skip_enter = False
        self._pointer = (lx, ly)
        self.send(("MOUSE_DRAG", lx, ly, 0), app)

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        if self.mode != "cells":
            return
        self._skip_enter = False
        self._pointer = (lx, ly)
        self.send(("MOUSE_UP", lx, ly, 0), app)

    def on_wheel(self, d, app):
        """The wheel carries no position here: it goes to where the pointer
        was last seen in the view, else to the inner focused widget."""
        if self.mode != "cells":
            return False
        self._skip_enter = False
        inner = self.ensure()
        if inner is None:
            return False
        pos = self._pointer
        if pos is None:
            w = inner.focused()
            pos = (w.x + w.w // 2, w.y + w.h // 2) if w is not None else (0, 0)
        kind = "MOUSE_WHEEL_UP" if d < 0 else "MOUSE_WHEEL_DOWN"
        return self.send((kind, pos[0], pos[1], None), app)

    # ---- drawing ------------------------------------------------------------
    def _tables(self, palette):
        c = self._colors
        if c is None or not c.fits(palette, self.ink):
            c = self._colors = _Colors(palette, self.ink)
        return c

    def _render(self, inner):
        AppView._nest(1)
        try:
            _animating(inner.widgets, True)
            inner._compose(inner.screen)
        finally:
            AppView._nest(-1)

    def _rows_cells(self, inner, xa, xb, ya, yb):
        """Inner cells ``[xa, xb) x [ya, yb)`` as rows for ``Screen.cells``:
        ``[(dx, dy, glyphs, fgs, bgs, attrs)]``, view-relative. A wide
        glyph's placeholder carries the glyph's colours (one ``put`` of a
        wide glyph writes both cells); a placeholder whose glyph is cut off
        at ``xa`` becomes a blank (``Screen.cells`` does that)."""
        scr = inner.screen
        cols = scr.cols
        xb, yb = min(xb, cols), min(yb, scr.rows)
        out = []
        if xa >= xb:
            return out
        hexof = self._tables(inner.palette).hex
        get = hexof.__getitem__
        ch, fg, bg, at = scr.ch, scr.fg, scr.bg, scr.at
        for y in range(ya, yb):
            a, e = y * cols + xa, y * cols + xb
            glyphs = ch[a:e]
            fgs = list(map(get, fg[a:e]))
            bgs = list(map(get, bg[a:e]))
            ats = at[a:e]
            if "" in glyphs:
                for k in range(1, len(glyphs)):
                    if glyphs[k] == "" and glyphs[k - 1]:
                        fgs[k], bgs[k], ats[k] = fgs[k - 1], bgs[k - 1], ats[k - 1]
            out.append((xa, y, glyphs, fgs, bgs, ats))
        return out

    def _rows_thumb(self, inner, xa, xb, ya, yb):
        """View cells ``[xa, xb) x [ya, yb)``, each from 2x2 inner cells, as
        rows for ``Screen.cells`` (see ``_rows_cells``)."""
        scr = inner.screen
        cols, rows = scr.cols, scr.rows
        ink = self._tables(inner.palette).ink
        hx = _PACKED.__getitem__
        ch, fg, bg, at = scr.ch, scr.fg, scr.bg, scr.at
        c0, c1 = xa * 2, min(xb * 2, cols)
        out = []
        if c0 >= c1:
            return out

        def line(r):
            a, e = r * cols + c0, r * cols + c1
            px = [ink[k] for k in zip(ch[a:e], fg[a:e], bg[a:e], at[a:e])]
            left, right = px[0::2], px[1::2]
            if len(right) < len(left):
                right.append(left[-1])
            return [(p & q) + (((p ^ q) & 0xFEFEFE) >> 1) for p, q in zip(left, right)]

        for y in range(ya, yb):
            r = y * 2
            if r >= rows:
                break
            top = line(r)
            low = line(r + 1) if r + 1 < rows else top
            # " " in the one colour where both halves agree, else "▀"
            glyphs = [" " if p == q else "▀" for p, q in zip(top, low)]
            out.append((xa, y, glyphs, list(map(hx, top)), list(map(hx, low)), 0))
        return out

    @staticmethod
    def _write(scr, ox, oy, rows):
        cells = scr.cells
        for dx, dy, glyphs, fgs, bgs, ats in rows:
            cells(ox + dx, oy + dy, glyphs, fgs, bgs, ats)

    #: Keep the cells of the last frame drawn and write them again until
    #: the inner app changes: it sent a frame from its own loop (``tick``),
    #: took an event (``send``), was built, resized, reset or re-themed. In
    #: between, the view costs a copy of cells, and an inner animation moves
    #: at the rate the page calls ``tick``. A change made to the inner app
    #: from outside, past those, needs ``refresh()``. False (the default):
    #: the inner app is composed on every draw.
    keep_frames = False

    def draw(self, scr, t, app, focused):
        self._host = app
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        cx0, cy0, cx1, cy1 = scr.clip_rect
        xa, xb = max(x, cx0), min(x + w, cx1)
        ya, yb = max(y, cy0), min(y + h, cy1)
        if xa >= xb or ya >= yb:
            return
        inner = self.ensure() if AppView.nesting_depth() < self.max_depth else None
        if inner is None:
            scr.fill(x, y, w, h, " ", "textMuted", "desktopBg", 0)
            return
        thumb = self.mode == "thumb"
        rows_of = self._rows_thumb if thumb else self._rows_cells
        iw, ih = inner.cols, inner.rows
        if thumb:
            iw, ih = (iw + 1) // 2, (ih + 1) // 2
        if iw < w or ih < h:                # a fixed inner size smaller than the view
            scr.fill(x, y, w, h, " ", "textMuted", "desktopBg", 0)
        with scr.clip(x, y, w, h):
            if not self.live:
                key = (id(inner), self.mode, w, h, self.ink)
                still = self._still
                if still is None or still[0] != key:
                    self._render(inner)
                    still = self._still = (key, rows_of(inner, 0, w, 0, h))
                self._write(scr, x, y, still[1])
                return
            # A focused inner text field parks the hardware cursor on its own
            # screen; pass it on, as a ScrollView does for its scratch screen.
            caret = focused and not thumb and hasattr(scr, "cursor")
            if self.keep_frames and not caret and not self._nested and not self._ticking:
                key = (id(inner), inner.cols, inner.rows, self.mode, w, h, self.ink,
                       inner.theme_key, id(inner.palette))
                kept = self._kept
                if kept is None or kept[0] != key or kept[1] != self._epoch:
                    if kept is None or kept[0] != key or self._screen_at != self._epoch:
                        self._render(inner)     # else the inner app has just composed it
                    kept = (key, self._epoch, rows_of(inner, 0, w, 0, h))
                    object.__setattr__(self, "_kept", kept)
                self._write(scr, x, y, kept[2])
                return
            if caret:
                inner.screen.cursor = None
            self._render(inner)
            self._write(scr, x, y, rows_of(inner, xa - x, xb - x, ya - y, yb - y))
            if caret:
                cur = inner.screen.cursor
                if cur and 0 <= cur[0] < w and 0 <= cur[1] < h:
                    scr.cursor = (x + cur[0], y + cur[1])

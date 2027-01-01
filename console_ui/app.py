"""
app.py — the runtime: focus ring, event loop, menu bar, status bar, and
overlay helpers (dropdown popups + modal message boxes).

    from console_ui import App, themes
    from console_ui.widgets import Button, Panel

    app = App(theme="syard")
    app.add(Panel(2, 2, 40, 5, "Demo"))
    app.add(Button(4, 4, "&Quit", on_activate=lambda a: a.quit()))
    app.run()
"""
import os
import sys
import heapq
import time
from types import FunctionType as _FunctionType
from _thread import get_ident as _get_ident
from collections import deque

from .screen import Screen, BOLD, UNDERLINE, display_width
from .themes import THEMES, ordered as ordered_themes, part as _part
from . import keyboard
from . import keyboard_win   # hover switch; imports cleanly on every platform
from .keynames import keypad_fallback as _keypad_fallback, modified as _key_modified
from .widgets import parse_hotkey, draw_hot, paint, Widget
from . import widgets as _widgets   # the widget write count (_widgets._writes)
from .forms import _wrap           # tooltip word-wrap; forms imports no app
from . import i18n
from . import actions as _actions
from . import easing as _easing_mod
from . import events as _events
from . import _lazy
from . import _accel
from .transport import TtyTransport, RecordingTransport

# kind -> i18n key of the status-bar hint for the widgets in widgets.py and for
# third-party kinds. Widget classes elsewhere carry a ``hint`` class attribute
# instead, which wins. Resolved by ``_status_hint`` at draw time, so a language
# switch needs no re-registration.
HINTS = {
    "button": "hint.button", "checkbox": "hint.checkbox", "radio": "hint.radio",
    "input": "hint.input", "toggle": "hint.toggle", "slider": "hint.slider",
    "select": "hint.select", "listbox": "hint.listbox", "table": "hint.table",
    "segmented": "hint.segmented", "datepicker": "hint.datepicker",
}


class _Preview:
    """What ``App._theme_preview`` returns (a ``contextlib.contextmanager``
    without importing ``contextlib``): entering gives ``show``, leaving always
    calls ``show(None)`` and never swallows an exception."""

    def __init__(self, show):
        self.show = show

    def __enter__(self):
        return self.show

    def __exit__(self, *exc):
        self.show(None)
        return False


class _Suspend:
    """``with app.suspend():`` — see ``App.suspend``."""

    def __init__(self, app):
        self.app, self.active = app, False

    def __enter__(self):
        if self.app._running:
            self.active = True
            self.app._drop_graphics()
            self.app._leave_terminal()
        return self.app

    def __exit__(self, *exc):
        if self.active:
            self.app._resume()
        return False


def _kitty_plain():
    """Key name -> the key a terminal sends for it without the kitty
    keyboard protocol: Ctrl and Shift in front of Enter and Tab are not
    told there (Shift+Tab is ``BACKTAB`` either way, Alt stays)."""
    out = {}
    for base in ("ENTER", "TAB"):
        for ctrl in (False, True):
            for alt in (False, True):
                for shift in (False, True):
                    name = _key_modified(base, ctrl, alt, shift)
                    plain = _key_modified(base, False, alt, shift and base == "TAB")
                    if name != plain:
                        out[name] = plain
    return out


_KITTY_PLAIN = _kitty_plain()


class Worker:
    """What ``App.run_worker`` returns and hands to the job.

    ``cancelled`` is set by ``cancel()``; the job checks it and stops when
    it likes (nothing interrupts it). ``progress(value)`` reports to the
    app's ``on_progress`` on the loop thread. After the job ended ``done``
    is True and ``result`` or ``error`` holds what it returned or raised."""

    def __init__(self, app, on_progress):
        self.app = app
        self._on_progress = on_progress
        self.cancelled = False
        self.done = False
        self.result = self.error = self.thread = None

    def cancel(self):
        """Ask the job to stop. No callback fires for a cancelled worker."""
        self.cancelled = True

    def progress(self, value):
        """Report progress (any value) from the job's thread."""
        if self._on_progress is not None and not self.cancelled:
            self.app.post(self._on_progress, value, self.app)


class _DragState:
    """A drag between widgets (``App.start_drag``), as ``App.drag`` gives it.

    ``payload``, ``label`` and ``source`` are what ``start_drag`` was given.
    ``target`` is the widget under the pointer that was asked last, or None;
    ``effect`` is what its ``drop_accepts`` answered (None: no drop there).
    ``x``, ``y`` is the pointer's screen cell and ``mods`` the modifier bits
    of the last report."""

    __slots__ = ("payload", "label", "source", "target", "effect", "x", "y", "mods",
                 "on_page")

    def __init__(self, payload, label, source, x, y):
        self.payload, self.label, self.source = payload, label, source
        self.target = self.effect = None
        self.x, self.y, self.mods = x, y, 0
        # The source was found among the widgets of the page when the drag
        # began (App._on_page): then its leaving the page ends the drag.
        self.on_page = False


# bytes.translate table: 0 stays 0, every other value becomes 1 (a cell
# that was owed stays owed, see App._settle_dirty).
_NORM01 = bytes([0]) + bytes([1]) * 255
# App._settle_dirty: the lists (1 fg, 2 bg, 3 attributes) still to search
# after the first one that differs in a row, by the index of that one.
_SETTLE_REST = ((1, 2, 3), (2, 3), (3,), ())


def pace_interval(history, base=0.03, slowest=0.25, min_write=0.004, share=0.5,
                  far=2.0, recover=1.2):
    """Seconds between two animation frames for the link ``history``
    describes (``App.pace``). Pure: no clock, no state.

    ``history`` is ``(size, seconds)`` of the most recent frame writes,
    oldest first: what was written (any unit, characters in ``App``) and
    how long the write and its flush took (``Transport.last_write_s``).

    * A write that took ``min_write`` seconds or more measured the link:
      ``size / seconds`` is a rate sample; the samples are averaged with
      the newer one weighing more.
    * A write that returned faster says the link kept up: each one after
      the last measured sample raises the estimate by ``recover``, so the
      interval shrinks back step by step. No measured sample in the
      history (an in-process transport, a fast terminal, a recording):
      ``base``, exactly the unpaced interval.
    * The frames may use ``share`` of the estimated rate: the interval is
      ``mean size / (share * rate)``, at least ``base``. It is bounded by
      ``slowest`` (never fewer than ``1 / slowest`` frames a second) as long
      as that keeps the link at most full (an interval under ``far`` times
      ``slowest``); beyond that a frame is far over budget and the interval
      is the full one: fewer frames, so a key's frame does not queue."""
    rate = None
    fast = 0
    total = 0
    count = 0
    for size, secs in history:
        total += size
        count += 1
        if secs >= min_write and size > 0:
            r = size / secs
            rate = r if rate is None else 0.5 * (rate + r)
            fast = 0
        elif rate is not None:
            fast += 1
    if rate is None or not count:
        return base
    rate *= recover ** fast
    want = (total / count) / (share * rate)
    if want <= base:
        return base
    if want <= slowest:
        return want
    if want < far * slowest:
        return slowest
    return want


def _is_resize(ev):
    return isinstance(ev, tuple) and len(ev) > 0 and ev[0] == "RESIZE"


def _last_resize_only(events):
    """``events`` without every RESIZE event but the last one (see
    ``App.coalesce_resize``). The same list when it holds fewer than two."""
    last = -1
    count = 0
    for i, ev in enumerate(events):
        if _is_resize(ev):
            last = i
            count += 1
    if count < 2:
        return events
    return [ev for i, ev in enumerate(events) if i == last or not _is_resize(ev)]


def _fileno(fd):
    """An int descriptor from an int or an object with ``fileno()``."""
    if isinstance(fd, int):
        return fd
    try:
        return int(fd.fileno())
    except (AttributeError, TypeError, ValueError):
        raise ValueError("not a file descriptor: %r" % (fd,)) from None


def _check_selectable(fd):
    """Windows: ``select`` waits on sockets only; say so at once rather
    than in a reader thread later."""
    import select
    try:
        select.select([fd], [], [], 0)
    except (OSError, ValueError):
        raise ValueError("add_reader on Windows takes a socket, not "
                         "descriptor %r" % (fd,)) from None


class _ReaderThread:
    """``App.add_reader`` where the transport cannot wait on descriptors: a
    daemon thread waits until ``fd`` is readable, queues ``(fd, self)`` on
    ``app._thread_ready``, wakes the loop through the transport and waits
    until the loop ran the callback (``resume``) before it waits on the
    descriptor again. ``stop`` ends it through a socket pair it also waits
    on, so a quiet descriptor needs no timeout to notice."""

    def __init__(self, app, fd):
        import socket
        import threading
        self.app, self.fd = app, fd
        self.stopped = False
        self._go = threading.Event()
        self._stop_r, self._stop_w = socket.socketpair()
        self.thread = threading.Thread(target=self._run, name="conui-reader-%d" % fd,
                                       daemon=True)
        self.thread.start()

    def _run(self):
        import select
        fd, stop_r = self.fd, self._stop_r
        try:
            while not self.stopped:
                try:
                    r = select.select([fd, stop_r], [], [])[0]
                    broken = False
                except (OSError, ValueError):
                    # closed under us: report it once, the callback's read
                    # sees the error
                    r, broken = [fd], True
                if self.stopped:
                    break
                if fd in r:
                    self._go.clear()
                    self.app._thread_ready.append((fd, self))
                    self.app.transport.wake()
                    self._go.wait()
                if broken:
                    break
        finally:
            for s in (self._stop_r, self._stop_w):
                try:
                    s.close()
                except OSError:
                    pass

    def resume(self):
        self._go.set()

    def stop(self):
        self.stopped = True
        self._go.set()
        try:
            self._stop_w.send(b"x")
        except OSError:
            pass


class TimerHandle:
    """What ``App.call_later`` / ``call_every`` return. ``cancel()`` stops
    the timer (harmless when it already ran or was cancelled);
    ``cancelled`` is True once it will not run again; ``when`` is the
    ``time.monotonic()`` of its next run."""

    __slots__ = ("when", "interval", "fn", "args", "cancelled")

    def __init__(self, when, interval, fn, args):
        self.when = when
        self.interval = interval
        self.fn = fn
        self.args = args
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def __repr__(self):
        return "<TimerHandle %s %s>" % (
            getattr(self.fn, "__name__", self.fn),
            "cancelled" if self.cancelled else "due %.3f" % self.when)


# ---- built-in actions (console_ui.actions) --------------------------------
# Handlers take (target, app); for these the target is the app itself.
def _act_macro_record(app, _target):
    if app._macro_rec is None:
        app.start_macro()
    else:
        app.stop_macro()


def _act_macro_play(app, _target):
    app.play_macro()


def _act_quit(app, _target):
    app.quit()


def _act_copy(app, _target):
    # Widget.copy_text() returns "" when there is nothing selected; only a
    # real selection consumes the key, otherwise it falls through to the
    # widget like any other key.
    w = app.focused()
    getter = getattr(w, "copy_text", None)
    text = getter() if callable(getter) else ""
    if not text:
        return False
    app.copy(text)


def _act_menu(app, _target):
    if not app.menus():
        return False
    app._run_menubar(0)


def _act_palette(app, _target):
    app.command_palette()


def _act_keys(app, _target):
    app.keys_dialog()


def _act_inspector(app, _target):
    from . import devtools
    devtools.toggle(app)


def _act_focus_next(app, _target):
    app.move_focus(1)


def _act_focus_prev(app, _target):
    app.move_focus(-1)


def _act_help(app, _target):
    app.show_help(app.focused())


def _shortcut_handler(name):
    """Handler of the system-menu shortcut ``name``: the method
    ``SHORTCUT_ACTIONS`` names, looked up at each call."""
    def run(app, _target):
        getattr(app, app.SHORTCUT_ACTIONS[name])()
    run.__name__ = "_act_" + name
    return run


#: (id, handler, default keys, scope, priority, more Action arguments). The
#: priorities reproduce the order ``_dispatch`` always had: macro keys,
#: quit, copy, menu, the system-menu shortcuts (added from
#: ``SHORTCUT_ACTIONS``, priority 50), Tab / Shift+Tab; then, after
#: the focused widget and its parents: help, palette, arrows.
_BUILTIN_ACTIONS = (
    ("app.macro_record", _act_macro_record, (), "global", 10, {}),
    ("app.macro_play", _act_macro_play, (), "global", 10, {}),
    ("app.quit", _act_quit, ("CTRL_Q", "CTRL_C"), "global", 20, {}),
    ("app.copy", _act_copy, ("CTRL_INSERT",), "global", 30, {}),
    ("app.menu", _act_menu, ("F10",), "global", 40, {}),
    ("app.keys", _act_keys, (), "global", 55, {}),
    ("devtools.inspector", _act_inspector, ("CTRL_F12",), "global", 56, {}),
    ("focus.next", _act_focus_next, ("TAB",), "global", 60, {}),
    ("focus.prev", _act_focus_prev, ("BACKTAB",), "global", 60, {}),
    ("app.help", _act_help, ("F1", "?"), "fallback", 10, {}),
    # fallback, so a menu or button accelerator on Alt+X and a widget that
    # uses the key keep it; Ctrl+Shift+P is unreachable on many terminals
    ("app.palette", _act_palette, ("CTRL_SHIFT_P", "ALT_x"), "fallback", 15, {}),
    ("focus.forward", _act_focus_next, ("DOWN", "RIGHT"), "fallback", 20, {}),
    ("focus.back", _act_focus_prev, ("UP", "LEFT"), "fallback", 20, {}),
)
#: ``checked`` predicates of the system-menu toggles.
_SHORTCUT_CHECKED = {"fps": lambda _t, app: app.show_fps,
                     "uncapped": lambda _t, app: app.uncapped}
# The built-ins as Action objects, validated once; each App gets copies.
_BUILTIN_TEMPLATES = tuple(
    _actions.Action(aid, fn, keys=keys, scope=scope, priority=prio, **more)
    for aid, fn, keys, scope, prio, more in _BUILTIN_ACTIONS)
_SHORTCUT_TEMPLATES = {}        # SHORTCUTS name -> Action, built on first use
_NO_KEYS = {}       # the dispatch tables of an App before its first sync


class Debounced:
    """What ``App.debounce(secs, fn)`` returns: a callable that runs
    ``fn`` once, ``secs`` seconds after the last call, with that call's
    arguments. A burst of calls (a key per character in a search box) runs
    ``fn`` once, when the burst is over.

    One timer at most: a call while it is armed only moves the due time,
    and the timer, when it fires early, re-arms itself for the rest. ``fn``
    runs on the loop thread; a call from another thread goes through
    ``App.post``. ``cancel()`` drops a pending call, ``flush()`` runs it
    now, ``pending`` says whether one is waiting."""

    def __init__(self, app, secs, fn):
        secs = float(secs)
        if secs < 0:
            raise ValueError("debounce needs secs >= 0, not %r" % (secs,))
        self.app, self.secs, self.fn = app, secs, fn
        self._handle = None
        self._due = 0.0
        self._call = None            # (args, kwargs) of the last call

    def __call__(self, *args, **kwargs):
        app = self.app
        if app._off_loop():
            app.post(lambda: self(*args, **kwargs))
            return
        self._call = (args, kwargs)
        self._due = time.monotonic() + self.secs
        if self._handle is None:
            self._handle = app.call_later(self.secs, self._fire)

    def _fire(self):
        self._handle = None
        left = self._due - time.monotonic()
        if left > 0:                 # called again meanwhile: wait the rest
            self._handle = self.app.call_later(left, self._fire)
            return
        call, self._call = self._call, None
        if call is not None:
            self.fn(*call[0], **call[1])

    @property
    def pending(self):
        """True while a call waits to run."""
        return self._call is not None

    def cancel(self):
        """Drop the pending call (no-op when there is none)."""
        if self.app._off_loop():
            self.app.post(self.cancel)
            return
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._call = None

    def flush(self):
        """Run the pending call now (loop thread), if there is one."""
        call = self._call
        self.cancel()
        if call is not None:
            self.fn(*call[0], **call[1])


class Throttled:
    """What ``App.throttle(secs, fn, leading=True, trailing=True)``
    returns: a callable that runs ``fn`` at most once per ``secs``.

    * ``leading``: a call while no window is open runs ``fn`` at once and
      opens a ``secs`` window;
    * ``trailing``: calls inside the window are remembered, and the last
      one runs when the window ends (which opens the next window). With
      ``leading=False`` the first call of a burst runs at the end of its
      window too.

    ``fn`` runs on the loop thread; a call from another thread goes through
    ``App.post``. ``cancel()`` drops a pending trailing call and closes the
    window, ``pending`` says whether a trailing call waits."""

    def __init__(self, app, secs, fn, leading=True, trailing=True):
        secs = float(secs)
        if secs < 0:
            raise ValueError("throttle needs secs >= 0, not %r" % (secs,))
        if not (leading or trailing):
            raise ValueError("throttle needs leading or trailing")
        self.app, self.secs, self.fn = app, secs, fn
        self.leading, self.trailing = bool(leading), bool(trailing)
        self._until = None           # end of the open window (monotonic)
        self._handle = None          # timer at the window's end
        self._call = None            # (args, kwargs) of the trailing call

    def __call__(self, *args, **kwargs):
        app = self.app
        if app._off_loop():
            app.post(lambda: self(*args, **kwargs))
            return
        now = time.monotonic()
        if self._until is None or now >= self._until:
            self._until = now + self.secs
            if self.leading:
                # no timer: the next call sees the window is over
                self.fn(*args, **kwargs)
                return
        if self.trailing:
            self._call = (args, kwargs)
            self._arm(now)

    def _arm(self, now):
        if self._handle is None:
            self._handle = self.app.call_later(max(0.0, self._until - now),
                                               self._window_end)

    def _window_end(self):
        self._handle = None
        call, self._call = self._call, None
        if call is None:
            return
        self._until = time.monotonic() + self.secs   # the trailing call's window
        self.fn(*call[0], **call[1])

    @property
    def pending(self):
        """True while a trailing call waits for the window to end."""
        return self._call is not None

    def cancel(self):
        """Drop a pending trailing call and close the window."""
        if self.app._off_loop():
            self.app.post(self.cancel)
            return
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._call = None
        self._until = None


class Animation:
    """What ``App.animate`` returns: one running animation.

    ``done`` is True once it ended (reached its end value, was cancelled,
    finished or replaced). ``cancel()`` stops it where it is (the attribute
    keeps the value of the last frame, ``on_done`` does not run);
    ``finish()`` jumps to the end value now and runs ``on_done``. Both are
    harmless on an animation that is done, and safe from any thread (they
    go through ``App.post`` there)."""

    __slots__ = ("app", "target", "attr", "start", "to", "duration", "easing",
                 "on_step", "on_done", "fmt", "t0", "done", "value")

    def __init__(self, app, target, attr, start, to, duration, ease, on_step,
                 on_done, fmt):
        self.app, self.target, self.attr = app, target, attr
        self.start, self.to = start, to
        self.duration = duration
        self.easing = ease
        self.on_step, self.on_done, self.fmt = on_step, on_done, fmt
        self.t0 = None               # set when it joins the loop
        self.done = False
        self.value = start           # the value of the last frame

    def _apply(self, value):
        self.value = value
        out = self.fmt(value) if self.fmt is not None else value
        if self.attr is not None:
            setattr(self.target, self.attr, out)
        if self.on_step is not None:
            self.on_step(out)

    def _step(self, now):
        """One frame at ``now``; True when this was the last one."""
        if self.duration > 0:
            frac = (now - self.t0) / self.duration
        else:
            frac = 1.0
        if frac >= 1.0:
            self._apply(self.to)
            return True
        self._apply(_easing_mod.interpolate(self.start, self.to,
                                       self.easing(max(0.0, frac))))
        return False

    def cancel(self):
        """Stop where it is; ``on_done`` does not run."""
        app = self.app
        if app._off_loop():
            app.post(self.cancel)
            return
        if not self.done:
            self.done = True
            app._drop_anim(self)

    def finish(self):
        """Jump to the end value now and run ``on_done``."""
        app = self.app
        if app._off_loop():
            app.post(self.finish)
            return
        if self.done:
            return
        self.done = True
        app._drop_anim(self)
        self._apply(self.to)
        app.invalidate()
        if self.on_done is not None:
            self.on_done()

    def __repr__(self):
        return "<Animation %s.%s %r -> %r%s>" % (
            type(self.target).__name__, self.attr, self.start, self.to,
            " done" if self.done else "")


class App:
    # Seconds the input read waits when nothing else is due: the idle tick
    # (``on_tick``, ``idle_repaint``, the tooltip / toast / indicator checks
    # all run on it). None (opt in): no tick. The read then blocks until
    # input, a ``post()``, an ``add_reader`` descriptor, a resize or the
    # next thing that is due (a timer, an animation frame, the caret flip,
    # the tooltip delay, a toast's expiry, an FPS indicator refresh), so an
    # idle app with nothing scheduled makes no wake-ups at all. While it is
    # None, ``idle_repaint = True`` acts as ``"auto"`` (a pass paints only
    # when something changed), ``on_tick`` runs only on the passes that
    # happen, and a worker thread that changes widgets must ``post()`` (an
    # ``invalidate()`` from a thread is seen at the next pass, not by a tick).
    tick_interval = 0.2
    # Soft frame-rate cap applied by _present_if_needed, and only to frames
    # that follow input: an idle tick is never delayed (consumers' worker
    # threads rely on it repainting on schedule).
    fps = 30
    # Opt in to pointer-motion (MOUSE_MOVE) events. Off by default: on POSIX
    # it means ?1003h any-event tracking, which floods a slow SSH link with
    # motion reports. run() passes it to RawMode and to the Windows hover
    # switch. With it off no MOUSE_MOVE ever arrives, so the hover tooltip
    # below can never trigger; the F1 fallback still works.
    # "auto": on locally, off over SSH (SSH_CONNECTION or SSH_CLIENT set),
    # where motion reports cost the link most. True and False mean what
    # they always meant.
    hover = False

    def set_hover(self, on):
        """Change ``hover`` while the program runs. Assigning ``hover`` alone
        takes effect only at the next ``run``: the terminal is told which
        mouse reports to send when it is entered. ``on`` is True, False or
        ``"auto"``. Before ``run`` this only stores the value."""
        self.hover = on
        if not self._in_run:
            return
        flag = self._hover_on()
        keyboard_win.set_hover(flag)
        fn = getattr(self.transport, "set_hover", None)
        if fn is not None:
            fn(flag)
        if not flag:
            self._hide_tooltip()

    def _hover_on(self):
        """``hover`` as a bool, with ``"auto"`` resolved (see ``hover``)."""
        h = self.hover
        if isinstance(h, str) and h == "auto":
            env = os.environ
            return not (env.get("SSH_CONNECTION") or env.get("SSH_CLIENT"))
        return bool(h)
    # Ask the terminal for bracketed paste (?2004h) so a paste arrives as one
    # ("PASTE", text) event; the event is routed either way (see _dispatch).
    paste = False
    # Ask the terminal for focus reports (?1004h): "FOCUS_IN"/"FOCUS_OUT"
    # keep ``has_focus`` current and call ``on_focus(bool)``.
    focus_events = False
    # The opt-in key reports of ``console_ui.keyboard`` this app wants while
    # it runs (or ``App(key_reports=...)``): names out of ``KEY_REPORTS``, or
    # True for all four.
    #   "extended"  ``keyboard.set_extended_keys``: CTRL_BACKSLASH, CTRL_1,
    #               ALT_1 and the like as names of their own
    #   "keypad"    ``keyboard.set_keypad_names``: KP_PLUS, KP_MINUS, KP_STAR
    #               and KP_ENTER. A key of these that nothing takes is
    #               dispatched again as the key it stands for
    #               (``keynames.keypad_fallback``); a modal dialog gets that
    #               key at once
    #   "mods"      ``keyboard.set_mod_events``: ``mods`` follows the held
    #               Shift, Alt and Ctrl keys. On POSIX the terminal is also
    #               asked for focus reports, which let go of a key that was
    #               released over another window
    #   "kitty"     ``keyboard.set_kitty_keys``: a POSIX terminal is asked for
    #               the kitty keyboard protocol, which the other three need
    #               there. Enter and Tab with Shift or Ctrl then have names
    #               of their own (SHIFT_ENTER, CTRL_TAB); one that nothing
    #               takes is dispatched again as the key it is without the
    #               protocol (ENTER, TAB), and a modal dialog gets that key
    #               at once
    # A name that is none of the four raises ValueError when the app is made.
    # The switches hold for the whole process, so the app sets all four every
    # time it takes the real terminal (the start of ``run()``, the end of
    # ``suspend()``, after ``run_external()``): on for the names given here,
    # off for the rest. It puts back what they were before every time it
    # gives the terminal up (``run()`` returning or raising, inside
    # ``suspend()``, while an external program runs). An app on another
    # transport (``PipeTransport``) leaves them alone.
    key_reports = ()
    KEY_REPORTS = ("extended", "keypad", "mods", "kitty")
    #: Bits of the Shift, Alt and Ctrl keys held now (``keyboard.MOD_SHIFT``
    #: 4, ``MOD_ALT`` 8, ``MOD_CTRL`` 16), from the last ``("MODS", bits)``
    #: event; 0 while ``key_reports`` has no "mods" or the backend sends
    #: none. A change schedules a frame.
    mods = 0
    # Inline mode: ``inline = N`` (or ``App(inline=N)``) before run() draws
    # the app in N rows under the cursor instead of on the alternate screen
    # (the shell's output above stays; see ``console_ui.keyboard``'s inline
    # section). ``rows`` is then N (at least 2, at most the terminal
    # height), ``cols`` the terminal width. At exit the last frame stays on
    # screen with the cursor below it (``inline_keep = True``) or is erased
    # (False). 0 / None: full screen. A Windows console without virtual
    # terminal processing runs full screen instead, with a warning.
    inline = 0
    inline_keep = True
    # What a pass that read no input (the idle tick) paints:
    #   True    always a frame (the default, the historical behaviour that
    #           worker threads mutating widget state rely on).
    #   False   nothing by itself: post() / invalidate() (and input) drive
    #           paints. A modal's loop still paints on every pass.
    #   "auto"  a frame only when something changed since the last one was
    #           composed; see ``_stale`` for exactly what counts. It applies
    #           to a modal's loop as well. What it cannot see is a list or
    #           dict changed in place and never announced, from a worker
    #           thread or a clock: that needs ``Widget.invalidate()`` or
    #           ``App.invalidate()``.
    idle_repaint = True
    # Set by the pass: ``on_tick`` is overridden and its call this pass did
    # not return False (``idle_repaint = "auto"`` reads it).
    _ticked = False
    # The widget write count and the layout epoch when the last frame began
    # to be composed (``idle_repaint = "auto"`` compares them).
    _seen_writes = None
    _seen_layouts = None
    _seen_flash = None
    # Seconds the drawn caret of a text field stays on, then off (0: steady,
    # the default). It restarts in its "on" half at every key or click, so
    # the caret never vanishes while typing. The loop wakes at each flip
    # (see ``_read_timeout``), so the timing does not depend on the tick.
    caret_blink = 0.0
    _caret_t0 = None
    # Shortest read timeout the caret timer asks for (guards a busy loop
    # when the read returns a hair before the flip is due).
    CARET_MIN_WAIT = 0.005
    # Key that copies the focused widget's ``copy_text()`` to the clipboard
    # (OSC 52, see App.copy). None disables the binding.
    copy_key = "CTRL_INSERT"
    # Extra quit / menu-bar keys (CTRL_Q, CTRL_C and F10 always work); set
    # from a config file's ``keys`` block by apply_config.
    quit_key = None
    menu_key = None
    # Shortcuts for the system menu's items, from anywhere (the focused
    # widget does not see the key): item name -> key. Any key name read_key
    # returns works ("F12", "CTRL_K", "ALT_F", "SHIFT_F12"); None = no
    # shortcut. Change them in code (``app.shortcuts = dict(App.SHORTCUTS,
    # fps="CTRL_K")``) or in the config file's ``keys`` block; the menu
    # shows the key next to the item.
    SHORTCUTS = {"fps": "F12", "uncapped": "SHIFT_F12", "theme": None,
                 "language": None, "about": None}
    #: The method each shortcut calls.
    SHORTCUT_ACTIONS = {"fps": "toggle_fps", "uncapped": "toggle_uncapped",
                        "theme": "pick_theme", "language": "pick_lang",
                        "about": "about"}
    shortcuts = None            # None = SHORTCUTS; a dict replaces it
    # Tooltips (Group D).
    #   tooltip_delay  seconds the pointer must rest before the tip appears.
    #                  Checked on the idle tick, so the effective granularity
    #                  is tick_interval — the tick itself is never delayed.
    #   tooltip_max_w  wrap width (display columns) for a str tooltip; also
    #                  the cap applied to a pre-split list of lines.
    #   tooltip_key    key that shows the focused widget's tooltip without a
    #                  mouse. Set to None to disable the fallback entirely.
    tooltip_delay = 0.5
    tooltip_max_w = 40
    tooltip_key = "F1"
    # First-frame reveal effect (see console_ui.intro). None (default) paints
    # the first frame in one go, exactly as before. "windows" dissolves the
    # desktop and chrome in, then curtains each panel down from its top
    # border; "wipe" is a plain top-down curtain; "dissolve" a random-order
    # reveal of the whole screen. The frame is composed once, then written in
    # passes through Screen.render(mask=...), spread over intro_duration
    # seconds. Keys pressed meanwhile stay queued; a resize aborts the effect
    # and the loop paints the new size normally.
    intro = None
    intro_duration = 0.4
    # Colour fade (needs a truecolor terminal, which the renderer assumes
    # anyway). Off by default. When on, run() asks the terminal for its
    # background (OSC 11; intro_fade_from overrides, '#000000' when nothing
    # answers) and blends the first frame in from that colour over
    # intro_fade_steps full repaints spread across intro_fade_duration
    # seconds. With intro="windows" only the desktop and chrome fade; the
    # panels then curtain down as usual. With any other intro the whole
    # frame fades and the reveal is skipped (it would be invisible after
    # the fade). intro_fade_out blends back to the same colour on quit.
    # Each fade step is a full frame on the wire (not a dirty subset):
    # roughly 60 KB at 80x24, so keep steps low on a slow link.
    intro_fade = False
    intro_fade_from = None
    # intro_fade_steps=None (default) lets intro.fade_steps_for pick the
    # count that keeps a whole fade under intro_fade_budget bytes (10 at
    # small sizes, 8 at 80x24, 3 from ~75x75 up); an int forces it.
    intro_fade_steps = None
    intro_fade_budget = 400_000     # = intro.FADE_BUDGET (module shadowed by the attr above)
    intro_fade_duration = 0.3
    intro_fade_out = True
    # Page transitions: when a PageManager mounts a new page while the app
    # is running and this names an effect (intro.TRANSITION_EFFECTS), the
    # new frame is revealed through intro.transition_masks instead of a
    # plain repaint. None (default) keeps the old behaviour.
    page_transition = None
    transition_duration = 0.25
    # How much of the screen the runtime keeps for itself.
    #
    #   "two-row"  (default, unchanged) menu bar on row 0, status bar on the
    #              last row — exactly what every existing app draws today.
    #   "one-row"  a single combined row 0: menu labels on the left, the flash
    #              message / focused-widget hint in the middle, key hints (and
    #              the size indicator, when ``show_size``) on the right. The
    #              last row is left entirely to the widgets.
    #   "hotkeys"  (E4) menu bar on row 0 as in "two-row", but the last row is
    #              a Norton/Midnight-Commander F-key bar drawn by
    #              ``dialogs.HotkeyBar`` from ``App.hotkeys`` instead of the
    #              status bar. No flash/hint text in this mode — the row
    #              belongs to the key legend.
    #   "none"     no chrome rows at all; the whole screen is the page.
    chrome = "two-row"
    # Entries for the chrome="hotkeys" bar: a list of (key, label) pairs, a
    # ready-made ``dialogs.HotkeyBar``, or None for HotkeyBar.DEFAULT_KEYS.
    hotkeys = None
    # Most toasts kept on screen at once (oldest dropped past this).
    TOAST_MAX = 5
    # Draw the "{cols}×{rows}" indicator in the chrome row. True in both
    # chrome modes that have one; set it to False to reclaim those ~8 columns.
    show_size = True
    # Frame-rate indicator left of the size indicator: frames sent in the last
    # second, mean compose + render time of those frames, and the backend of
    # the hot paths (``py`` or ``rust``, see ``console_ui._accel``). Toggled
    # at runtime from the system menu. Off by default; when on, the
    # indicator repaints itself only when its text changes, and the frames
    # that only refresh it are not counted.
    show_fps = False
    #: No frame-rate limit (``toggle_uncapped``, the ``≡`` menu): while a
    #: widget animates the loop paints as soon as the previous frame is out
    #: (no ``ANIM_INTERVAL`` wait, no ``fps`` cap on input frames, no
    #: pacing hold), so the frame rate shows what compose and render cost.
    #: Uses a CPU core while anything animates; meant for measuring.
    uncapped = False
    FPS_WINDOW = 1.0
    # Right-hand key legend. The two-row status bar keeps its historical
    # (longer) string, read from the table (``app.status.keys``) at draw time
    # while STATUS_KEYS is None; a consumer string set here wins. One-row
    # chrome shares its row with the menu labels and the hint, so it uses the
    # short form (key names only, not translated).
    STATUS_KEYS = None
    ONE_ROW_KEYS = "Tab  Enter  F10  ^Q"
    # Offer events read by a modal dialog to key_capture / mouse_capture as
    # well. Off by default: a capture written for the page would otherwise
    # start eating a dialog's keys. Turn it on for app-wide hotkeys.
    capture_modals = False
    # Sentinel a _modal_loop handler returns to keep the loop going.
    _CONTINUE = object()
    # Lost-stdin guard (see _pump): this many consecutive empty batches, each
    # returning in under tick_interval/4, mean the input never blocks — an
    # EOF stdin (pipe closed, terminal gone) — and run() quits instead of
    # spinning at 100% CPU. A real idle tick always takes tick_interval.
    EOF_EMPTY_BATCHES = 50
    # The same for a read without a timeout (``tick_interval = None`` and
    # nothing due): it returns empty only when it was woken (``post()``, a
    # reader, a resize) or stdin is gone, so this many unexplained empty
    # batches in a row, each back within ``EOF_BLOCKING_INSTANT`` seconds,
    # are EOF. More than one: a wake-up left over from work that already
    # ran returns one empty batch.
    EOF_BLOCKING_BATCHES = 3
    EOF_BLOCKING_INSTANT = 0.25
    # A read whose timeout is shorter than this says nothing about stdin: the
    # Windows console waits in whole milliseconds, so a shorter wait is a
    # poll and returns at once with a live keyboard too. Such a batch is
    # neither counted nor does it clear the count.
    EOF_MIN_TIMEOUT = 0.002

    def __init__(self, cols=None, rows=None, theme="syard", title=None, lang=None,
                 system_menu=None, transport=None, inline=None, inline_keep=None,
                 key_reports=None):
        if key_reports is not None:
            self.key_reports = key_reports
        self._key_report_names()        # a name that is none raises here, not in run()
        if inline is not None:
            self.inline = inline
        if inline_keep is not None:
            self.inline_keep = bool(inline_keep)
        # Everything the runtime says to or hears from the terminal goes
        # through this object (console_ui.transport). The default is the
        # real tty; PipeTransport drives an App from inside a process.
        self.transport = transport or TtyTransport()
        _events.note_app(self)      # messages go here unless told otherwise
        tc, tr = self.transport.size((100, 38))
        self.cols = cols or tc
        self.rows = rows or tr
        self.theme_key = theme
        self.palette = THEMES[theme]
        self.screen = Screen(self.cols, self.rows)
        # Explicit lang (including "auto") wins; otherwise keep whatever is
        # already active (an earlier i18n.set / App) and only lazy-load.
        if lang is not None:
            i18n.load(lang)
        else:
            i18n.ensure_loaded()
        i18n.on_change(self._on_lang_change)   # held weakly by i18n
        self._title_from_table = title is None
        self.title = i18n.t("app.title") if title is None else title
        self.widgets = []
        self.focus_list = []
        self.focus_idx = 0
        # name -> widget, filled by add() for widgets constructed with name=.
        self.by_name = {}
        self.menubar = []          # [(label, [item, ...])]
        self._menu_x = []          # per-label (x0, x1) spans, refreshed each draw
        # Built-in "≡" menu, the first of the bar (Help / Theme / Language / About / Quit).
        # None = auto: shown whenever ``menubar`` has entries, so an app without
        # a menu bar keeps its row 0 exactly as before. True = always (a bar
        # with only the system menu), False = never.
        self.system_menu = system_menu
        # Help text sources for the F1 chain (see ``show_help``): the mounted
        # page's (set by pages.PageManager) and the application's own.
        self.help = None
        self.page_help = None
        self.zebra = True
        self.shadows = True
        self.dotted = True
        self.overlay = None        # callable(screen) drawn on top during repaint
        self.on_resize = None      # optional callback(app) when the terminal resizes
        self.on_escape = None      # optional callback(app) -> bool; True = ESC consumed (go back)
        self.on_focus = None       # optional callback(app, has_focus) on FOCUS_IN / FOCUS_OUT
        # Input capture, main loop only (a modal dialog reads its own events
        # and does not consult these). Each returns the event to let it
        # through, a different one to replace it, or None to swallow it.
        #   key_capture(app, key)   every key, before the app's own bindings
        #                           (so it can take CTRL_Q / CTRL_C too); never
        #                           EOF or the FOCUS_IN / FOCUS_OUT reports.
        #   mouse_capture(app, ev)  every mouse tuple; not RESIZE, not PASTE.
        self.key_capture = None
        self.mouse_capture = None
        # Draw hooks, both callback(app, screen).
        #   before_draw  after the desktop and the menu bar, under the widgets.
        #                While it is set the widget draw cache is bypassed:
        #                what lies under a cached widget is no longer fixed.
        #   after_draw   last, over the overlay (a modal included).
        self.before_draw = None
        self.after_draw = None
        self.has_focus = True      # last terminal focus report (True until one arrives)
        self._running = False
        self._flash = ""
        # Double-click tracking (app-side timing; keyboard.py stays stateless).
        # (monotonic_time, x, y, btn, widget) of the last MOUSE_DOWN, or None.
        self._last_click = None
        # Widget holding the drag capture between MOUSE_DOWN and MOUSE_UP.
        # Motion is routed here rather than hit-tested per event, so a drag
        # that wanders off the widget (slider, table row-select) keeps going.
        self._drag = None
        # The drag a widget started with start_drag (a _DragState), or None;
        # the timer that asks the widget under a resting pointer again; and
        # True from a cancelled drag until its button is released, while the
        # motion reports go nowhere.
        self._dnd = None
        self._dnd_timer = None
        self._dnd_dead = False
        # Last hover position: (x, y, time.monotonic()) from the most recent
        # MOUSE_MOVE, or None. Only ever set when hover is on; _tick_tooltip
        # reads it to decide when the pointer has rested long enough.
        self._mouse = None
        # Currently shown tooltip as (lines, anchor_x, anchor_y), or None.
        # The anchor is the *pointer* cell (or, for the keyboard fallback, the
        # widget's top-left); the box is placed relative to it in _draw_tooltip.
        self._tip = None
        # Live toasts (Group E4) as [(text, role, expire_at_monotonic), ...],
        # newest last. Appended by toast(), expired by _tick_toasts() on the
        # idle tick, painted top-right by _draw_toasts(). Entirely separate
        # from ``flash``, which owns the status bar.
        self._toasts = []
        # Event-loop state (see run / _present_if_needed / _modal_loop).
        self._needs_paint = True     # invalidate() sets; painting clears
        self._had_input = False      # this iteration's batch was non-empty
        # This iteration's batch was pointer motion only: run() then paints
        # only if something invalidated (tooltip shown/hidden, consumer
        # invalidate()). An idle tick (empty batch) still always paints.
        self._move_only = False
        # The batch filled keyboard.PUMP_MAX: more input is queued behind it,
        # so _present_if_needed skips the 1/fps wait (a paste would otherwise
        # trickle in at PUMP_MAX events per frame).
        self._backlog = False
        self._last_paint = 0.0       # time.monotonic() of the last paint
        # ... and of the last paint that followed input. The fps cap is
        # measured from this one, so a lone key right after an idle tick's
        # paint is not held back by it.
        self._last_input_paint = 0.0
        # The last repaint() wrote bytes (Screen.render found something to
        # send). An input frame that wrote nothing (a key the app only
        # forwards, as a multiplexer client does) does not start the
        # 1/fps interval: the frame that shows its effect, when that comes
        # through a reader a moment later, is painted at once.
        self._frame_sent = True
        self._resize_pending = False # set by the SIGWINCH handler only
        # A resize arrived while a modal was up, so on_resize was held back;
        # _present_if_needed replays it once the overlay is gone.
        self._resize_deferred = False
        self._eof_hits = 0           # consecutive instant empty batches
        self._stdin_gone = False     # set once EOF_EMPTY_BATCHES is reached
        # Events pumped but not yet dispatched. Shared between run() and
        # _modal_loop so type-ahead that arrived in the same batch as the
        # key that opened a popup reaches the popup, and whatever the popup
        # leaves unconsumed flows back to the main loop — exactly the
        # ordering the old one-key-at-a-time read_key loop had.
        self._pending = deque()
        # Callables queued by post() from any thread; run on the loop thread
        # by _run_posted before the batch is dispatched.
        self._posted = deque()
        # add_reader: {fd: (callback, args)}; bumped on every change so
        # _sync_readers hands the set to the transport only when it moved.
        self._readers = {}
        self._readers_gen = 0
        # Fallback (a transport that cannot watch descriptors: Windows,
        # PipeTransport): one _ReaderThread per fd, and the (fd, thread)
        # pairs they found readable, consumed by _run_readers.
        self._reader_threads = {}
        self._thread_ready = deque()
        # call_later / call_every: heap of (due, seq, TimerHandle)
        self._timers = []
        self._timer_seq = 0
        self._macro_rec = None       # list while recording a macro
        self.macro = []              # the last recorded macro
        # Desktop cache (see _draw_desktop): the bare desktop as four flat
        # lists, rebuilt only when (cols, rows, dotted) changes.
        self._desktop_key = None
        self._desktop_tpl = None
        # draw cache bookkeeping (see _draw_widgets)
        self._wc_base = None
        self._wc_rects = {}
        # Terminal background as answered to OSC 11 (see _fade_start_color).
        self._fade_color = None
        # Frame-start snapshot buffers for _compose/_settle_dirty (ch, fg, bg,
        # at, dirty), reused every frame.
        self._snap = ([], [], [], [], bytearray())
        # _focus_ring cache: ids of focus_list when _ring_leaf was computed,
        # and whether none of those widgets is a container.
        self._ring_ids = None
        self._ring_leaf = True
        self._init_actions()

    # ---- actions and keymap (console_ui.actions) -----------------------------
    #: ``console_ui.actions.ActionRegistry``: the app's own actions (ids
    #: ``app.*``, ``focus.*`` and whatever the application adds with
    #: ``app.actions.add(...)``); widget classes bring theirs.
    actions = None
    #: ``console_ui.actions.Keymap``: defaults, then the legacy attributes
    #: (``quit_key``, ``copy_key``, ``menu_key``, ``tooltip_key``,
    #: ``macro_*_key``, ``SHORTCUTS`` / ``shortcuts`` and the config file's
    #: ``keys`` block), then the user's overrides (``load_keys``).
    keymap = None
    #: The application's name in the config file (``config.load(app=...)``):
    #: where ``load_keys`` / ``save_keys`` and the keys dialog keep the
    #: user's key overrides. None: nothing is read or written unasked.
    config_name = None
    #: Items of the generated system menu: action ids, None for a divider.
    SYSTEM_MENU = ("app.help", None, "app.theme", "app.language", "app.fps",
                   "app.uncapped", None, "app.about", "app.quit")
    _keys_sig = None            # the legacy attributes at the last sync
    # Live inspector (console_ui.devtools). ``_devon``: the event ring is
    # recording (panel open or ``devtools`` True): the one attribute test
    # ``_dispatch`` pays while it is not.
    _devon = False
    _dev = None                 # the devtools.Inspector, built on first use
    _dev_user = False           # App.devtools
    _dev_open = False           # the panel is shown
    _dev_busy = False           # inside _devtools_dispatch

    @property
    def devtools(self):
        """True: record keys, mouse events and messages in the inspector's
        event ring even while its panel is closed (the panel is the
        ``devtools.inspector`` action, ``Ctrl+F12``)."""
        return self._dev_user

    @devtools.setter
    def devtools(self, on):
        from . import devtools as _dt
        self._dev_user = bool(on)
        _dt.sync(self)

    def _devtools_dispatch(self, key):
        """``_dispatch`` while the inspector is open or recording: the panel
        first, then the ring entry, then the normal dispatch."""
        dev = self._dev
        if dev.open and dev.handle(key):
            return
        if isinstance(key, tuple):
            if key[0] in ("MOUSE_MOVE", "MOUSE_DRAG"):
                entry = None
            else:
                entry = dev.note("mouse", " ".join(str(p) for p in key))
        else:
            entry = dev.note("key", str(key))
        foc = self.focused()
        self._dev_busy = True
        try:
            self._dispatch(key)
        finally:
            self._dev_busy = False
        if entry is not None:
            entry[3] = self._dev_took(key, foc)

    def _dev_took(self, key, foc):
        """Who takes ``key``, judged from the tables as they were before it
        ran: the first enabled action bound to it before the focused widget
        (global), else the focused widget, else a fallback action. (An
        action that answers False and lets the key through is still named;
        measuring that would cost every key one store.)"""
        if isinstance(key, tuple):
            w = self._hit_test(key[1], key[2]) if len(key) > 2 else None
            return "" if w is None else (getattr(w, "kind", None) or type(w).__name__)
        if key == "SHIFT_TAB":
            key = "BACKTAB"
        for table in (self._g_pre, self._g_main, self._g_post):
            for a in (table.get(key) or ()):
                if a.enabled is None or a.enabled(self, self):
                    return a.id
        if foc is not None:
            return getattr(foc, "kind", None) or type(foc).__name__
        for a in (self._fb.get(key) or ()):
            return a.id
        return ""

    _g_pre = _NO_KEYS           # global actions that run before key_capture
    _g_main = _NO_KEYS          # ... before the menu accelerators
    _g_post = _NO_KEYS          # ... after them (Tab / Shift+Tab)
    _fb = _NO_KEYS              # fallback actions (help, arrows)
    _chord = False              # a chord prefix is pending
    _chord_timer = None
    # (widget, write count, len(widgets), path, ((parent, key table), ...)):
    # the focus path and, for key bubbling, the parents that have actions
    _path_kept = None
    _sysmenu_kept = None        # (key, items, toggles, fixed): system_menu_items

    def _init_actions(self):
        reg = self.actions = _actions.ActionRegistry()
        own = reg._own                  # nothing listens yet: fill directly
        for tpl in _BUILTIN_TEMPLATES:
            own[tpl.id] = tpl.copy()
        for name in self.SHORTCUT_ACTIONS:
            a = self._shortcut_action(name)
            own[a.id] = a
        km = self.keymap = _actions.Keymap(reg)
        km.on_change.append(self.keys_changed)
        self._keys_sig = None

    def keys_changed(self):
        """Fold the legacy key attributes into the keymap again before the
        next key. Assigning ``quit_key``, ``copy_key``, ``menu_key``,
        ``tooltip_key``, ``macro_record_key``, ``macro_play_key`` or
        ``shortcuts`` is noticed by itself; call this after changing the
        ``shortcuts`` / ``SHORTCUTS`` dict *in place*."""
        self._keys_sig = None
        self._path_kept = None      # it holds key tables of the old keymap

    @staticmethod
    def _shortcut_id(name):
        """Action id of the ``SHORTCUTS`` entry ``name`` (``"fps"`` ->
        ``"app.fps"``)."""
        return "app." + "".join(c if (c.isascii() and (c.isalnum() or c == "_")) else "_"
                                for c in str(name).lower())

    def _shortcut_action(self, name):
        """A fresh Action for the ``SHORTCUT_ACTIONS`` entry ``name``."""
        tpl = _SHORTCUT_TEMPLATES.get(name)
        if tpl is None:
            tpl = _SHORTCUT_TEMPLATES[name] = _actions.Action(
                self._shortcut_id(name), _shortcut_handler(name), priority=50,
                checked=_SHORTCUT_CHECKED.get(name))
        return tpl.copy()

    def _keys_sync(self):
        """Bring the keymap and the dispatch tables up to date with the
        legacy attributes, the registry and the overrides. Runs at the first
        key and after any of them changed (``_dispatch`` compares
        ``_keys_sig``)."""
        if self.keymap is None:
            self._init_actions()
        reg, km = self.actions, self.keymap
        sc = self.shortcuts
        table = self.SHORTCUTS if sc is None else sc
        legacy = {}

        def keys(fixed, extra):
            return fixed + ((extra,) if isinstance(extra, str) and extra else ())

        legacy["app.macro_record"] = keys((), self.macro_record_key)
        legacy["app.macro_play"] = keys((), self.macro_play_key)
        legacy["app.quit"] = keys(("CTRL_Q", "CTRL_C"), self.quit_key)
        legacy["app.copy"] = keys((), self.copy_key)
        legacy["app.menu"] = keys(("F10",), self.menu_key)
        legacy["app.help"] = keys((), self.tooltip_key) + ("?",)
        for name in self.SHORTCUT_ACTIONS:
            aid = self._shortcut_id(name)
            if reg._own.get(aid) is None:   # a name added after __init__
                reg.add(self._shortcut_action(name))
            legacy[aid] = keys((), table.get(name))
        km.set_legacy(legacy)
        pre, main, post = {}, {}, {}
        for key, entries in km.table("global").items():
            for a in entries:
                prio = a.priority
                phase = pre if prio < 20 else (main if prio < 60 else post)
                phase.setdefault(key, []).append(a)
        self._g_pre = {k: tuple(v) for k, v in pre.items()}
        self._g_main = {k: tuple(v) for k, v in main.items()}
        self._g_post = {k: tuple(v) for k, v in post.items()}
        self._fb = km.table("fallback")
        self._keys_sig = (self.quit_key, self.copy_key, self.menu_key, self.tooltip_key,
                          self.macro_record_key, self.macro_play_key, sc, self.SHORTCUTS)

    def _keys_fresh(self):
        """Sync when a legacy attribute changed since the last sync."""
        if (self.quit_key, self.copy_key, self.menu_key, self.tooltip_key,
                self.macro_record_key, self.macro_play_key, self.shortcuts,
                self.SHORTCUTS) != self._keys_sig:
            self._keys_sync()
        return self.keymap

    def load_keys(self, app_name=None, path=None):
        """Read the user's key overrides of this application from the config
        file: the ``keys`` entry of ``config.load(app=app_name)``, a table
        ``{"action.id" or "Kind:action.id": "KEY" | ["KEY", ...] | null}``
        (null unbinds; a chord is keys joined by a space). ``app_name``
        defaults to ``config_name`` and is remembered there. Entries that
        are not valid, and keys now bound to two actions, are logged
        (logger ``console_ui.actions``). Returns the ignored entries."""
        from . import config
        if app_name is not None:
            self.config_name = app_name
        name = self.config_name
        if not name:
            raise ValueError("load_keys: no application name (config_name)")
        block = config.load(path, app=name)
        self._keys_fresh()
        bad = self.keymap.load_overrides(block.get("keys") or {})
        clashes = self.keymap.conflicts(self._action_classes())
        if bad or clashes:
            import logging
            log = logging.getLogger("console_ui.actions")
            for entry, value, why in bad:
                log.warning("keys: ignoring %r: %r (%s)", entry, value, why)
            for key, scope, cls, ids in clashes:
                log.warning("keys: %s runs %s (%s%s)", key, ", ".join(ids), scope,
                            " " + cls.__name__ if cls is not None else "")
        return bad

    def save_keys(self, app_name=None, path=None):
        """Write the user's key overrides into the application's config
        block (its other entries are kept; an empty table removes the
        ``keys`` entry). Returns the path written."""
        from . import config
        if app_name is not None:
            self.config_name = app_name
        name = self.config_name
        if not name:
            raise ValueError("save_keys: no application name (config_name)")
        block = dict(config.load(path, app=name))
        over = self.keymap.overrides()
        if over:
            block["keys"] = over
        else:
            block.pop("keys", None)
        return config.save(block, path, app=name)

    def path_of(self, w):
        """``w`` and its parents as a tuple, ``w`` first, the outermost
        container (the one registered with ``add``) last. ``(w,)`` for a
        widget added directly (or one the app does not know)."""
        if w is None:
            return ()
        tops = self.widgets
        for top in tops:
            if top is w:
                return (w,)
        kids_of = self._children_of
        seen = set()

        def find(node):
            if id(node) in seen:
                return None
            seen.add(id(node))
            for c in kids_of(node):
                if c is w:
                    return (w, node)
                got = find(c)
                if got is not None:
                    return got + (node,)
            return None

        for top in tops:
            got = find(top)
            if got is not None:
                return got
        return (w,)

    def _path_keep(self, w):
        """Find the path of ``w`` and keep it, with the key tables of the
        parents that have actions (what key bubbling walks)."""
        path = self.path_of(w)
        km = self.keymap
        bubble = []
        for parent in path[1:]:
            table = km.table(type(parent))
            if table:
                bubble.append((parent, table))
        kept = self._path_kept = (w, _widgets._writes, len(self.widgets), path,
                                  tuple(bubble))
        return kept

    def _path_for(self, w):
        kept = self._path_kept
        if (kept is not None and kept[0] is w and kept[1] == _widgets._writes
                and kept[2] == len(self.widgets)):
            return kept[3]
        return self._path_keep(w)[3]

    def focus_path(self):
        """The focused widget and its parents: ``(focused, parent, ...,
        outermost)``, ``()`` with no focus. A key the focused widget did not
        take goes to the actions of each parent in this order. Found by one
        walk of the widget tree and kept until a widget attribute changes
        (a child list changed in place needs ``invalidate()``)."""
        w = self.focused()
        return self._path_for(w) if w is not None else ()

    def _action_classes(self):
        """Widget classes of the widgets on the page that have actions
        (for conflict reports and the keys dialog)."""
        out, seen = [], set()

        def walk(ws):
            for w in ws:
                if id(w) in seen:
                    continue
                seen.add(id(w))
                cls = type(w)
                if cls not in out and self.actions.for_class(cls):
                    out.append(cls)
                walk(self._children_of(w))

        walk(self.widgets)
        return out

    def find_action(self, action_id):
        """``(action, target)`` for an action id: one of the app's own (the
        target is the app), or an action of the focused widget or one of
        its parents (the target is that widget). ``(action, None)`` for a
        widget action nothing in the focus path has; ``(None, None)`` when
        unknown."""
        self._keys_fresh()
        reg = self.actions
        a = reg._own.get(action_id)
        if a is not None:
            return a, self
        for w in self.focus_path():
            a = reg.get(action_id, type(w))
            if a is not None:
                return a, w
        return reg.get(action_id), None

    def run_action(self, action_id, target=None):
        """Run an action by id, as its key would (``enabled`` respected).
        ``target``: the widget to run a widget action on (default: the
        first in the focus path that has it). True when it ran and did not
        return False."""
        if target is None:
            a, target = self.find_action(action_id)
        elif target is self:
            a = self.actions.get(action_id)
        else:
            a = self.actions.get(action_id, type(target))
            if a is not None and a.scope != "widget":
                target = self            # an app action: the app is the target
        if a is None or target is None:
            return False
        return a.run(target, self)

    def action_keys(self, action_id, target=None):
        """The keys that run the action now (a tuple of key strings)."""
        self._keys_fresh()
        if target is None:
            _a, target = self.find_action(action_id)
        cls = type(target) if (target is not None and target is not self) else None
        return self.keymap.keys_for(action_id, cls)

    # ---- chords --------------------------------------------------------------
    def _chord_begin(self, seq):
        """The first key(s) of a chord were typed: wait for the next one
        (``Keymap.CHORD_TIMEOUT`` seconds), showing the prefix in the status
        row."""
        km = self.keymap
        km.begin(seq)
        self._chord = True
        if self._chord_timer is not None:
            self._chord_timer.cancel()
        self._chord_timer = self.call_later(km.CHORD_TIMEOUT, self._chord_timeout)
        self._flash = self.key_text(" ".join(seq)) + " …"
        self.invalidate()
        return True

    def _chord_end(self):
        self.keymap.cancel()
        self._chord = False
        timer, self._chord_timer = self._chord_timer, None
        if timer is not None:
            timer.cancel()
        self._flash = ""
        self.invalidate()

    def _chord_timeout(self):
        self._chord_timer = None
        if self._chord:
            self._chord_end()

    def _dispatch_chord(self, key):
        """A key typed while a chord prefix is pending: it completes a
        chord (global actions, then the focused widget and its parents, then
        the fallbacks), extends the prefix, or cancels it (the key is then
        dropped). A prefix older than the timeout is forgotten and the key
        dispatched normally."""
        km = self.keymap
        if not km.pending or km.expired():
            self._chord_end()
            return self._dispatch(key)
        seq = km.pending + (key,)
        joined = " ".join(seq)
        self._chord_end()
        targets = [(self, km.table("global"))]
        for w in self.focus_path():
            targets.append((w, km.table(type(w))))
        targets.append((self, km.table("fallback")))
        more = False
        for target, table in targets:
            for a in table.get(joined, ()):
                if a.id is None:            # the prefix of a longer chord
                    more = True
                    continue
                en = a.enabled
                if en is not None and not en(target, self):
                    continue
                if a.handler(target, self) is not False:
                    return None
        if more:
            self._chord_begin(seq)
        return None

    # ---- registration -------------------------------------------------------
    def add(self, w):
        """Register a widget: drawn by repaint(), hit-tested by the mouse, and
        (unless disabled or hidden) part of the Tab/arrow focus ring. A widget
        built with ``name=`` is also indexed for ``find()``."""
        self.widgets.append(w)
        if w.focusable and not w.disabled and not getattr(w, "hidden", False):
            self.focus_list.append(w)
        name = getattr(w, "name", None)
        if name:
            self.by_name[name] = w
        return w

    def add_all(self, *ws):
        for w in ws:
            self.add(w)

    def find(self, name):
        """Return the widget registered under ``name``, or None."""
        return self.by_name.get(name)

    @property
    def shadow_style(self):
        """How shadows are drawn: ``"alpha"`` (default) darkens what lies
        under them, ``"solid"`` covers it with the theme's ``shadow`` color."""
        return self.screen.shadow_style

    @shadow_style.setter
    def shadow_style(self, style):
        if style not in ("alpha", "solid"):
            raise ValueError("shadow_style must be 'alpha' or 'solid', not %r" % (style,))
        self.screen.shadow_style = style

    @property
    def hardware_cursor(self):
        """True (default): a focused text field parks the terminal cursor on
        its caret, for IMEs and screen readers. False: the terminal cursor
        stays hidden and only the drawn caret shows."""
        return self.screen.hardware_cursor

    @hardware_cursor.setter
    def hardware_cursor(self, on):
        self.screen.hardware_cursor = bool(on)

    def set_theme(self, key):
        if key in THEMES:
            self.theme_key = key
            self.palette = THEMES[key]
            # render() diffs against the previous frame by role name, which is
            # unchanged when only the palette swaps — force a full repaint so
            # the new colors actually reach every cell.
            self.screen._prev = None
            _widgets.layouts_changed()      # layout containers lay out again

    def _theme_preview(self):
        """Context manager that yields ``show(key)``, which paints the app in
        theme ``key`` until the block ends; the starting theme and palette are
        then put back. An unknown or None key shows the starting one."""
        start = (self.theme_key, self.palette)

        def show(key):
            if key in THEMES and key != start[0]:
                want = (key, THEMES[key])
            else:
                want = start
            if want[1] is not self.palette:
                self.theme_key, self.palette = want
                self.screen._prev = None
                _widgets.layouts_changed()

        return _Preview(show)

    @property
    def lang(self):
        return i18n.lang

    def set_lang(self, code):
        """Switch the string table. Unknown code -> ValueError (from i18n)."""
        i18n.set(code)

    def _on_lang_change(self, code):
        if self._title_from_table:
            self.title = i18n.t("app.title")
        self._sysmenu_kept = None       # labels follow the language
        # Cells cache role names and text; a language change alters text, so
        # force the full repaint the same way set_theme does.
        self.screen._prev = None
        _widgets.layouts_changed()

    # ---- focus ring ---------------------------------------------------------
    @staticmethod
    def _children_of(w):
        """``w``'s currently visible child widgets, or ``()``.

        Resolved through the **class**, never the instance: ``widgets_data.Tree``
        stores a caller-supplied ``callable(node)`` in ``self.children``, which
        would shadow the ``Widget.children()`` hook on those objects."""
        hook = getattr(type(w), "children", None)
        if not callable(hook):
            return ()
        return tuple(hook(w) or ())

    def _focus_ring(self):
        """``focus_list`` with every container's visible children spliced in.

        Container widgets (``widgets_layout.Tabs`` / ``Collapsible`` /
        ``SplitPane``) own child widgets that were never passed to ``add()``,
        so ``focus_list`` holds only the container. This walk splices each
        container's ``children()`` — recursively — in behind it, so Tab /
        Shift-Tab and the arrow keys reach them and a control on an inactive
        ``Tabs`` page or inside a closed ``Collapsible`` is simply not in the
        list.

        A container that is a focus stop in its own right (the ``Tabs`` strip
        switches pages with ←/→, the ``Collapsible`` header folds with Enter)
        keeps its place *in front of* its children; one that sets the class
        attribute ``focus_self = False`` (``SplitPane``) drops out and leaves
        only its children behind.

        With no container widgets anywhere this returns ``focus_list`` minus
        anything hidden or disabled since ``add()`` — the same objects in the
        same order — which is why ``focus_idx`` can go on indexing it and
        nothing that existed before behaves differently.
        That leaf case is the fast path: whether ``focus_list`` holds any
        container (a class overriding ``Widget.children``) is cached against
        the tuple of its widget ids, and the walk below runs only when one
        is present.
        """
        fl = self.focus_list
        ids = tuple(map(id, fl))
        if ids != self._ring_ids:
            self._ring_ids = ids
            base = Widget.children
            self._ring_leaf = not any(
                getattr(type(w), "children", base) is not base for w in fl)
        # Widgets hidden or disabled after add() stay in focus_list but must
        # not be focus stops; filtering here (not only in add) covers them.
        live = [w for w in fl
                if not getattr(w, "disabled", False)
                and not getattr(w, "hidden", False)]
        if self._ring_leaf:
            return live
        ring = []
        seen = set()

        def walk(ws):
            for w in ws:
                if id(w) in seen:           # cycle guard: a child may not
                    continue                # re-enter its own container
                seen.add(id(w))
                kids = self._children_of(w)
                if kids and getattr(w, "focus_self", True) is False:
                    pass                    # container itself is not a stop
                else:
                    ring.append(w)
                if kids:
                    walk([c for c in kids
                          if getattr(c, "focusable", True)
                          and not getattr(c, "disabled", False)
                          and not getattr(c, "hidden", False)])

        walk(live)
        return ring

    # Build the focus ring once per composed frame instead of at every
    # ``focused()`` call (each child of a layout container asks while it is
    # drawn). False: build it at every call, as before.
    ring_memo = True
    _ring_live = False          # True while _compose draws
    _ring_kept = None           # (widget write count, focus_list copy, ring)

    def _ring(self):
        """The focus ring: ``_focus_ring()``, built once per composed frame.

        Outside ``_compose`` nothing is kept and every call builds the ring,
        so a handler that changes what is focusable (a list of children
        mutated in place included) sees it at once. While ``_compose`` draws
        a frame the ring built first is kept and handed out again for as
        long as

        * no attribute write changed a value on any widget (``hidden``,
          ``disabled``, ``focusable``, a ``Tabs`` page, an open
          ``Collapsible``, the children a layout found room for: all of
          them are attribute writes), and no widget was ``invalidate()``d,
        * and ``focus_list`` holds the same widgets in the same order.

        The focused widget itself is not kept: ``focused()`` indexes the
        ring with ``focus_idx`` at every call, so a focus move made inside a
        ``draw`` shows in the next call. What the kept ring cannot see is a
        child list mutated in place *during* a draw, and an attribute of an
        object that does not subclass ``Widget``; both show from the next
        frame on (``ring_memo = False`` builds the ring at every call)."""
        if not self._ring_live:
            return self._focus_ring()
        kept = self._ring_kept
        writes = _widgets._writes
        if kept is not None and kept[0] == writes and kept[1] == self.focus_list:
            return kept[2]
        ring = self._focus_ring()
        self._ring_kept = (writes, list(self.focus_list), ring)
        return ring

    def _focus_widget(self, w):
        """Put focus on ``w`` if the flattened ring contains it (identity, not
        equality). Returns True when the focus actually moved there."""
        if w is None:
            return False
        for i, cand in enumerate(self._ring()):
            if cand is w:
                self.focus_idx = i
                return True
        return False

    def focused(self):
        ring = self._ring()
        return ring[self.focus_idx % len(ring)] if ring else None

    def quit(self):
        self._running = False
        if self.tick_interval is None:
            # no tick to notice it: a read blocked in the loop (quit() from
            # another thread) returns now
            self.transport.wake()

    # ---- system menu ---------------------------------------------------------
    SYSTEM_MENU_LABEL = "≡"

    def menus(self):
        """The menu bar as drawn: the system menu, when ``system_menu``
        allows it (see ``__init__``), then ``menubar``. Every draw / hit /
        key path reads this, never ``menubar`` directly."""
        user = list(self.menubar)
        show = self.system_menu
        if show is None:
            show = bool(user)
        if show:
            user.insert(0, (self.SYSTEM_MENU_LABEL, self.system_menu_items()))
        return user

    def system_menu_items(self):
        """Items of the built-in menu, generated from the actions
        ``SYSTEM_MENU`` names (``menus.action_items``): labels from the
        string table so they follow ``set_lang``, each with the key that
        runs it now. Override to add or drop entries."""
        # menus() asks for these at every frame: the generated items are
        # kept until the keymap, the language or SYSTEM_MENU changes, and
        # each call hands out copies with the on / off state filled in.
        # Items whose state can change without the keymap noticing (an
        # ``enabled`` predicate, a widget action) are never kept.
        km = self._keys_fresh()
        key = (km.version, i18n.lang, self.SYSTEM_MENU)
        kept = self._sysmenu_kept
        if kept is None or kept[0] != key:
            from . import menus as _menus
            items = _menus.action_items(self, self.SYSTEM_MENU)
            own = self.actions._own
            toggles, fixed = [], True
            for i, it in enumerate(items):
                a = own.get(it.get("action_id"))
                if it.get("sep"):
                    continue
                if a is None or a.enabled is not None:
                    fixed = False
                elif a.checked is not None:
                    toggles.append((i, a))
            kept = self._sysmenu_kept = (key, items, toggles, fixed)
            if fixed:
                return [dict(it) for it in items]
            return items
        if not kept[3]:
            from . import menus as _menus
            return _menus.action_items(self, self.SYSTEM_MENU)
        out = [dict(it) for it in kept[1]]
        for i, a in kept[2]:
            on = bool(a.checked(self, self))
            out[i]["checked"] = on
            out[i]["hint"] = i18n.t("menu.fps.on" if on else "menu.fps.off")
        return out

    def menu_items(self, items):
        """``items`` with every entry that names an action (``{"action":
        "app.theme"}``) filled in: label, key, ``disabled`` from the
        action's ``enabled``, an on / off hint from ``checked``, and a
        callable ``action``. A list without such entries is returned as it
        is."""
        for it in items:
            if isinstance(it, dict) and isinstance(it.get("action"), str):
                break
        else:
            return items
        from . import menus as _menus
        return [_menus.action_item(self, it["action"], it)
                if isinstance(it, dict) and isinstance(it.get("action"), str) else it
                for it in items]

    #: A key name as a menu shows it: ``"CTRL_SHIFT_K"`` -> ``"Ctrl+Shift+K"``,
    #: ``"F12"`` stays; the keys of a chord are joined by a space.
    key_text = staticmethod(_actions.key_text)

    def shortcut(self, name):
        """The key of the shortcut ``name`` (see ``SHORTCUTS``), or None:
        the first key of its action (``app.<name>``) in the keymap, so a
        user override shows too."""
        km = self._keys_fresh()
        aid = self._shortcut_id(name)
        if self.actions._own.get(aid) is not None:
            keys = km.keys_for(aid)
            return keys[0] if keys else None
        table = self.SHORTCUTS if self.shortcuts is None else self.shortcuts
        return table.get(name)

    def _with_key(self, label, name):
        """``label`` with the key of shortcut ``name`` after two spaces (as
        ``"&Help  F1"``); unchanged when it has none."""
        key = self.shortcut(name)
        return "%s  %s" % (label, self.key_text(key)) if key else label

    def toggle_fps(self):
        """Show or hide the frame-rate indicator (``show_fps``)."""
        self.show_fps = not self.show_fps
        self._fps_log = deque()
        self._fps_text = None
        self._fps_self = False
        self.invalidate()

    def toggle_uncapped(self):
        """Turn the frame-rate limit off or back on (``uncapped``)."""
        self.uncapped = not self.uncapped
        self._fps_log = deque()
        self.invalidate()

    # ---- frame-rate indicator ---------------------------------------------
    _fps_log = None         # deque of (monotonic time, compose+render ms)
    _fps_text = None        # the indicator text last drawn
    _fps_self = False       # the pending frame only refreshes the indicator

    def fps_text(self, now=None):
        """The indicator text: ``"<n> fps <ms> ms <backend>"``, and
        ``" uncapped"`` while ``uncapped`` is on (then every composed frame
        counts, see ``repaint``)."""
        from ._accel import core_backend
        log = self._fps_log
        if log is None:
            log = self._fps_log = deque()
        now = time.monotonic() if now is None else now
        while log and log[0][0] <= now - self.FPS_WINDOW:
            log.popleft()
        n = len(log)
        ms = sum(d for _, d in log) / n if n else 0.0
        return "%d fps %.1f ms %s%s" % (round(n / self.FPS_WINDOW), ms, core_backend(),
                                        " uncapped" if self.uncapped else "")

    def _draw_fps(self, scr, y, right_x):
        """Draw the indicator so that it ends two columns left of
        ``right_x``; returns its start column."""
        txt = self._fps_text = self.fps_text()
        x = right_x - display_width(txt) - 2
        pal = self.palette
        scr.text(x, y, txt, _part(pal, "menubar", "muted"), _part(pal, "menubar", "bg"))
        return x

    def _tick_fps(self):
        """Idle-tick check: repaint when the indicator's text would change
        (frames leave the window, or new ones arrived). A frame scheduled
        only for this is not counted (see ``repaint``)."""
        if not self.show_fps:
            return
        txt = self.fps_text()
        if txt != self._fps_text and not self._needs_paint:
            self._fps_self = True
            self._fps_asked = txt
            self.invalidate()

    #: ``tick_interval = None``: seconds after the last frame at which the
    #: indicator is refreshed when its text changed (a tick's worth, as with
    #: the default tick). Frames leaving the window refresh it when they do.
    FPS_REFRESH = 0.2
    _fps_asked = None       # the text _tick_fps last asked a frame for

    def _fps_due(self):
        """``tick_interval = None``: when the indicator's text changes next
        (``time.monotonic()``), or None. The oldest frame leaving the
        window changes it; a text that already differs from the one drawn
        is refreshed ``FPS_REFRESH`` after the last frame, once (a chrome
        that does not draw the indicator never asks twice)."""
        log = self._fps_log
        txt = self.fps_text()             # also drops what left the window
        due = None
        if log:
            due = log[0][0] + self.FPS_WINDOW
        if txt != self._fps_text and txt != self._fps_asked:
            d = self._last_paint + self.FPS_REFRESH
            due = d if due is None else min(due, d)
        return due

    def pick_theme(self):
        """``choose()`` over the themes (display names, in
        ``themes.ordered()`` order), previewing the highlighted one; applies
        the pick, keeps the old theme on cancel."""
        keys = ordered_themes()
        with self._theme_preview() as show:
            idx = self.choose(
                i18n.t("menu.theme.title"), [THEMES[k]["name"] for k in keys],
                sel=keys.index(self.theme_key) if self.theme_key in keys else 0,
                on_highlight=lambda i: show(keys[i]))
        if idx is not None:
            self.set_theme(keys[idx])
            self._save_pref("theme", keys[idx])

    def languages(self):
        """``[(code, native name), ...]``: what ``pick_lang`` lists. Override
        in an app whose own texts exist in fewer languages."""
        return i18n.available()

    def pick_lang(self):
        """``choose()`` over ``languages()``; applies the pick."""
        langs = self.languages()
        idx = self.choose(i18n.t("menu.language.title"), [name for _, name in langs])
        if idx is not None:
            self.set_lang(langs[idx][0])
            self._save_pref("lang", langs[idx][0])

    @staticmethod
    def _save_pref(key, value):
        """Persist a system-menu pick into the user's config file, if (and
        only if) one exists — ``config.save_pref`` never creates it."""
        from . import config
        try:
            config.save_pref(key, value)
        except Exception:  # noqa: BLE001 — a preference is never worth a crash
            pass

    #: The product logo of the About box (``console_ui.logo.names()``);
    #: None: the About box shows the info icon and no logo.
    LOGO = "ConsoleUI"
    #: True: the About box shows the logo as a picture (``LOGO`` is then one
    #: of ``console_ui.logo.PICTURES``), drawn by the terminal where it can
    #: (``graphics_protocol``), else with quarter blocks.
    LOGO_PICTURE = False

    def about_lines(self):
        """The text lines of the About box: the library version. Override
        to show a program's own name and version (``about_rows``)."""
        from . import __version__
        return ["console_ui v%s" % __version__]

    #: Columns that a value of ``about_rows`` may take; a longer one goes on
    #: in the next line, so that the logo has room on 80 columns.
    ABOUT_WRAP = 36

    def about_rows(self, kind, name, version, extra=()):
        """Lines for ``about_lines`` of a program of the ConsoleUI family:
        what it is (``kind``: "Viewer"), ``name`` and its ``version``, the
        ``(label, value)`` pairs of ``extra``, the version of the library, and
        ``core_text()``. The values stand in one column."""
        from . import __version__
        import textwrap
        rows = [(name, "v%s" % version)] + list(extra) + [
            ("Console UI", "v%s" % __version__), ("Core", self.core_text())]
        room = max(display_width(label) for label, _value in rows) + 3
        out = ["The Console UI %s" % kind]
        for label, value in rows:
            head = label + ":"
            for part in textwrap.wrap(str(value), self.ABOUT_WRAP) or [""]:
                out.append(head + " " * (room - display_width(head)) + part)
                head = ""
        return out

    @staticmethod
    def core_text():
        """What runs below the library, for an About box: the version of the
        compiled core and the parts that use it (``"Rust v1.1.2: screen,
        text"``), or ``"pure Python v<version of the library>"``."""
        core = _accel.core
        if core is None:
            from . import __version__
            return "pure Python v%s" % __version__
        from .syntax import _rust
        parts = [part for part, kernel in (
            ("screen", "settle_rows"), ("text", "segments"), ("terminal", "VtCore"),
            ("pictures", "image_cells"), ("diff", "line_opcodes")) if hasattr(core, kernel)]
        if _rust.enabled():
            parts.append("syntax")
        return "Rust v%s: %s" % (core.__version__, ", ".join(parts))

    def about(self):
        """The About box: ``about_lines()`` beside the logo ``LOGO``, at 32
        pixels on a screen of 100 x 30 cells or more, else 16, and without
        it when the screen is too small (``dialogs.buttons_box``). With
        ``LOGO_PICTURE`` the logo is a picture, up to 50 columns by 23 rows.
        It is a box without a kind: the theme part ``dialog``, not
        ``dialog.info``. Enter, Space or Esc closes it."""
        from . import dialogs
        logo = {"picture" if self.LOGO_PICTURE else "logo": self.LOGO}
        dialogs.buttons_box(self, i18n.t("menu.about.title"), self.about_lines(),
                            (i18n.t("dialog.ok"),), 0, dialogs.ICONS["info"],
                            escape=0, pad=6, min_w=24, fill=False, **logo)

    # ---- pictures --------------------------------------------------------
    _graphics_asked = False     # the terminal's answer has not been seen yet

    def graphics_protocol(self):
        """Who can draw a picture on this terminal: ``"kitty"``, ``"sixel"``
        or ``"cells"`` (nobody: character cells do), the first of
        ``graphics_found.engines``. ``CONUI_GRAPHICS`` says it by hand, else
        the terminal does, which ``run()`` asks before the first frame.
        Until then this is ``"cells"``.

        Where no terminal can be asked (a transport that is none), a terminal
        known for the kitty protocol is found by the environment
        (``termgfx.auto_protocol``), and a transport that knows the device
        attributes of its terminal (``Transport.attributes``) tells of sixel
        by attribute 4. Nothing waits for these: until they are there this is
        ``"cells"``, and then a frame is painted."""
        if self.screen.plain:
            return "cells"
        from . import termgfx
        said, found = termgfx.chosen(), termgfx.found()
        if said is not None or found is not None:
            return said or found.engines[0]
        if self._can_ask_graphics():
            return "cells"
        said = termgfx.auto_protocol()
        if said != "cells":
            return said
        ask = getattr(self.transport, "attributes", None)
        known = ask() if ask is not None else None
        self._graphics_asked = ask is not None and known is None
        return "sixel" if known and 4 in known else "cells"

    @property
    def graphics_found(self):
        """What can draw pictures here, a ``termgfx.Found``: ``engines`` (the
        best first, ``"cells"`` always last), ``sixel_colours`` and
        ``cell_pixels``. It is known from the first frame on and stays the
        same while the app runs. With ``CONUI_GRAPHICS`` set, that engine and
        ``"cells"``. Read-only."""
        from . import termgfx
        said, found = termgfx.chosen(), termgfx.found()
        if self.screen.plain or said is None and found is None:
            said = self.graphics_protocol()
        return found if said is None else termgfx.only(said, found)

    def _can_ask_graphics(self):
        can = getattr(self.transport, "can_ask_graphics", None)
        return can is not None and bool(can())

    def _ask_graphics(self):
        """Find out what ``graphics_found`` tells, once in a process: at the
        start of ``run()``, in raw mode and before the first frame. Not asked
        is a terminal without colours and cursor movement (``plain``), and
        one for which ``CONUI_GRAPHICS`` or ``termgfx.tell`` said it all.
        ``CONUI_GRAPHICS=sixel`` leaves the colours and the cell size open,
        so these are asked for."""
        if self.screen.plain:
            return
        from . import termgfx
        said = termgfx.chosen()
        if termgfx.found() is None and said in (None, "sixel"):
            ask = getattr(self.transport, "ask_graphics", None)
            answers = ask(kitty=said is None) if ask is not None else None
            if answers is not None:
                termgfx.tell(termgfx.read_answers(*answers, sixel=said == "sixel"))
        found = termgfx.found()
        if (found is not None and said is None and "kitty" not in found.engines
                and self.screen.edge_protocol == "kitty"
                and os.environ.get("CONUI_EDGES", "").lower() != "kitty"):
            # The environment named a terminal with the kitty protocol, and
            # it has none: window edges are characters (Screen.edge_protocol).
            self.screen.edge_protocol = "ansi"

    # ---- context help --------------------------------------------------------
    def _help_lines(self, src, w):
        """Normalise one help source: None | str | list[str] | callable(widget, app)."""
        if src is None:
            return None
        if callable(src):
            src = src(w, self)
            if src is None:
                return None
        if isinstance(src, str):
            src = i18n.resolve(src)
            return str(src).splitlines() or None
        return [str(x) for x in src] or None

    def help_keys(self):
        """The generated key legend used when nothing else has help text."""
        lines = [i18n.t("app.status.keys") if self.STATUS_KEYS is None else self.STATUS_KEYS]
        w = self.focused()
        hint = self._status_hint(w)[0] if w is not None else ""
        if hint:
            lines += ["", hint]
        accel = []
        for label, _ in self.menus():
            text, _, hk = parse_hotkey(label)
            if hk:
                accel.append("Alt+%s  %s" % (hk.upper(), text))
        if accel:
            lines += [""] + accel
        lines += self._action_help(w)
        return lines

    def _action_help(self, w):
        """Key legend lines of the actions: the focused widget's and its
        parents' first, then the app's, one block per group."""
        km = self._keys_fresh()
        reg = self.actions
        blocks, seen = [], set()

        def block(acts, target):
            cls = type(target) if target is not self else None
            for group, members in reg.groups(acts):
                rows = []
                for a in members:
                    if a.id in seen:
                        continue
                    keys = km._keys(a, cls)
                    if not keys:
                        continue
                    seen.add(a.id)
                    rows.append("%s  %s" % (", ".join(self.key_text(k) for k in keys),
                                           a.title()))
                if rows:
                    blocks.append((self.group_title(group), rows))

        for p in (self._path_for(w) if w is not None else ()):
            block(reg.for_class(type(p)), p)
        block(list(reg), self)
        lines = []
        for title, rows in blocks:
            lines += ["", title + ":"] + rows
        return lines

    @staticmethod
    def group_title(group):
        """Display name of an action group: the ``act.group.<name>`` table
        entry when there is one, else the name capitalised."""
        key = "act.group.%s" % group
        if i18n.has(key) or i18n.has(key, i18n.DEFAULT):
            return i18n.t(key)
        return str(group).replace("_", " ").capitalize()

    def show_help(self, w=None):
        """Context-sensitive help, the F1 / ``?`` action.

        Chain: ``w.help`` > ``w.tooltip`` (the pre-2.2 F1 behaviour, unchanged)
        > ``page_help`` (set by ``PageManager``) > ``App.help`` > the generated
        key legend (``help_keys``). Text sources are str (``@key`` allowed),
        list[str] or callable(widget, app). Shown with ``help_popup``, except
        the tooltip step which uses ``show_tooltip``."""
        if w is None:
            w = self.focused()
        lines = self._help_lines(getattr(w, "help", None), w)
        if lines:
            return self.help_popup(lines)
        if w is not None and self.show_tooltip(w):
            return None
        for src in (self.page_help, self.help):
            lines = self._help_lines(src, w)
            if lines:
                return self.help_popup(lines)
        return self.help_popup(self.help_keys(), title=i18n.t("help.keys.title"))

    def flash(self, msg):
        self._flash = msg

    # ---- terminal extras ------------------------------------------------------
    def copy(self, text):
        """Put ``text`` on the user's clipboard through OSC 52 (terminal
        permitting; works over SSH) and toast how much was copied. Bound to
        ``copy_key`` for widgets with a ``copy_text()`` method."""
        from . import clipboard
        text = str(text)
        clipboard.copy(text, write=self.transport.write)
        self.transport.flush()
        self.toast(i18n.t("clipboard.copied", n=len(text)), role="success")

    def page_rect(self):
        """``(x, y, w, h)`` of the screen the chrome leaves to the page:
        everything but the menu row and, in the modes that have one, the
        status / hotkey row. A layout container with ``fill`` sizes itself
        to this."""
        top = 0 if self.chrome == "none" else 1
        bottom = 1 if self.chrome in ("two-row", "hotkeys") else 0
        return 0, top, self.cols, max(0, self.rows - top - bottom)

    def set_title(self, title):
        """Set the terminal window title (OSC 2; SetConsoleTitleW on Windows)."""
        self.transport.set_title(str(title))

    def bell(self):
        """Ring the terminal bell (BEL), unless ``CONUI_NO_BELL`` is set."""
        if os.environ.get("CONUI_NO_BELL"):
            return
        self.transport.bell()

    def apply_config(self, cfg):
        """Apply a ``console_ui.config.load()`` dict: ``theme``, ``lang``,
        ``esc_timeout``, ``intro``, ``intro_fade`` and ``keys`` (``quit``,
        ``menu``, ``help``, ``copy``, and the shortcuts ``fps``,
        ``uncapped``, ``theme``, ``language``, ``about``). Unknown or invalid values are
        ignored, so a hand-edited file cannot break start-up."""
        if not cfg:
            return self
        theme = cfg.get("theme")
        if theme in THEMES:
            self.set_theme(theme)
        lang = cfg.get("lang")
        if lang:
            try:
                self.set_lang(lang)
            except ValueError:
                pass
        esc = cfg.get("esc_timeout")
        if isinstance(esc, (int, float)) and not isinstance(esc, bool) and esc >= 0:
            keyboard.ESC_TIMEOUT = float(esc)
        if "intro" in cfg:
            from . import intro
            if cfg["intro"] is None or cfg["intro"] in intro.EFFECTS:
                self.intro = cfg["intro"]
        if isinstance(cfg.get("intro_fade"), bool):
            self.intro_fade = cfg["intro_fade"]
        keys = cfg.get("keys")
        if isinstance(keys, dict):
            for name, attr in (("quit", "quit_key"), ("menu", "menu_key"),
                               ("help", "tooltip_key"), ("copy", "copy_key")):
                if name in keys and (keys[name] is None or isinstance(keys[name], str)):
                    setattr(self, attr, keys[name])
            table = None
            for name in self.SHORTCUT_ACTIONS:
                if name in keys and (keys[name] is None or isinstance(keys[name], str)):
                    if table is None:
                        table = dict(self.SHORTCUTS if self.shortcuts is None
                                     else self.shortcuts)
                    table[name] = keys[name]
            if table is not None:
                self.shortcuts = table
        return self

    # ---- drawing ------------------------------------------------------------
    def _desktop_template(self, scr):
        """Return ``(ch, fg, bg, at)`` lists holding the bare desktop for the
        current size and ``dotted`` setting, regenerated only when one of
        those changes. The theme is deliberately not part of the key: cells
        store role names, so a theme switch changes no buffer content —
        ``set_theme`` forces the full repaint by resetting ``screen._prev``."""
        key = (scr.cols, scr.rows, self.dotted)
        if key != self._desktop_key:
            cols, rows = scr.cols, scr.rows
            n = cols * rows
            ch = [" "] * n
            fg = ["text"] * n
            if self.dotted:
                for y in range(rows):
                    # (x + y) % 2 == 0  <=>  x runs y%2, y%2+2, ...
                    xs = range(y * cols + (y % 2), (y + 1) * cols, 2)
                    ch[xs.start:xs.stop:2] = ["·"] * len(xs)
                    fg[xs.start:xs.stop:2] = ["desktopFg"] * len(xs)
            self._desktop_tpl = (ch, fg, ["desktopBg"] * n, [0] * n)
            self._desktop_key = key
        return self._desktop_tpl

    def _draw_desktop(self, scr):
        """Lay down the desktop under everything else.

        Semantically ``clear()`` + dots, as before: every cell reverts to
        desktop so a widget that no longer paints somewhere (Spinner gone
        idle, Label shortened, page swapped, popup closed) leaves nothing
        behind. Mechanically it is four C-speed slice assignments from the
        cached template instead of ~cols*rows/2 put() calls. All cells are
        flagged dirty here (conservative but correct on its own); repaint's
        ``_settle_dirty`` then trims that back to what actually differs
        from the frame the terminal is showing."""
        tch, tfg, tbg, tat = self._desktop_template(scr)
        scr.ch[:] = tch
        scr.fg[:] = tfg
        scr.bg[:] = tbg
        scr.at[:] = tat
        scr.mark_all_dirty()

    # A changed row is narrowed to the span of cells that differ before its
    # cells are compared one by one (see ``_settle_dirty``); False compares
    # every cell of a changed row, as before.
    settle_narrow = True

    @staticmethod
    def _settle_dirty(scr, ch0, fg0, bg0, at0, dirty0, narrow=True):
        """Recompute ``scr._dirty`` against the frame-start snapshot; see
        ``_settle_dirty_py``, the reference implementation, for the rules.

        With the compiled accelerator (``console_ui._accel``) the rows of a
        frame that changed are settled by ``console_ui_core.settle_rows``,
        which gives the same mask and the same return value; the cheap
        whole-buffer cases stay here. ``narrow`` only matters to the Python
        implementation (both settings give the same result)."""
        core = _accel.core
        if core is not None:
            chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
            if len(ch0) != len(chl):
                return None                 # resized mid-frame: leave as is
            dirty = scr._dirty
            dirty[:] = dirty0
            if chl == ch0 and fgl == fg0 and bgl == bg0 and atl == at0:
                return []
            got = core.settle_rows(chl, fgl, bgl, atl, ch0, fg0, bg0, at0,
                                   dirty, dirty0, scr.cols, scr.rows)
            if got is not None:
                return got
        return App._settle_dirty_py(scr, ch0, fg0, bg0, at0, dirty0, narrow)

    @staticmethod
    def _settle_dirty_py(scr, ch0, fg0, bg0, at0, dirty0, narrow=True):
        """Recompute ``scr._dirty`` against the frame-start snapshot.

        A cell needs painting iff it was already dirty when the frame began
        (``dirty0``: resize / mark_all_dirty / out-of-frame put) or its stored
        value now differs from what the terminal is showing (the snapshot).
        Cells the desktop reset and a widget then repainted identically are
        thereby *not* dirty, which is what keeps an unchanged frame off the
        wire. Whole-frame and whole-row comparisons run at C speed. A row
        that changed is narrowed with slice comparisons to the span from
        its first to its last differing cell, and only the cells of that
        span are compared one by one (``narrow=False``: all its cells).

        Returns the buffer index of the first cell of every row that
        changed ([] when none did), or None when the screen was resized
        mid-frame and nothing was settled."""
        chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
        if len(ch0) != len(chl):
            return None                     # resized mid-frame: leave as is
        dirty = scr._dirty
        dirty[:] = dirty0                   # what was owed stays owed
        if chl == ch0 and fgl == fg0 and bgl == bg0 and atl == at0:
            return []
        cols = scr.cols
        # In a row that changed a cell that was owed is marked 1, whatever
        # value it held; with nothing owed there is nothing to rewrite.
        plain = dirty0.count(0) == len(dirty0)
        rest = _SETTLE_REST
        changed = []
        for b in range(0, scr.rows * cols, cols):
            e = b + cols
            # the first of the four lists that differs in this row
            k = 0
            new = chl
            old = ch0
            if chl[b:e] == ch0[b:e]:
                k = 1
                new = fgl
                old = fg0
                if fgl[b:e] == fg0[b:e]:
                    k = 2
                    new = bgl
                    old = bg0
                    if bgl[b:e] == bg0[b:e]:
                        if atl[b:e] == at0[b:e]:
                            continue
                        k = 3
                        new = atl
                        old = at0
            changed.append(b)
            if not narrow:
                for i in range(b, e):
                    dirty[i] = 1 if (dirty0[i] or chl[i] != ch0[i] or fgl[i] != fg0[i]
                                     or bgl[i] != bg0[i] or atl[i] != at0[i]) else 0
                continue
            # lo..hi (buffer indexes): from the first to the last cell that
            # differs in any of the four lists. In ``new`` the row differs:
            # halve down to its first differing cell, then to its last.
            i = b
            j = e
            while j - i > 1:
                m = (i + j) >> 1
                if new[i:m] == old[i:m]:
                    i = m
                else:
                    j = m
            lo = hi = i
            i += 1
            if new[i:e] != old[i:e]:
                j = e
                while j - i > 1:
                    m = (i + j) >> 1
                    if new[m:j] == old[m:j]:
                        j = m
                    else:
                        i = m
                hi = i
            # The lists after it are searched only outside the span so far
            # (the lists before it do not differ in this row).
            for which in rest[k]:
                if which == 1:
                    new = fgl
                    old = fg0
                elif which == 2:
                    new = bgl
                    old = bg0
                else:
                    new = atl
                    old = at0
                if new[b:lo] != old[b:lo]:
                    i = b
                    j = lo
                    while j - i > 1:
                        m = (i + j) >> 1
                        if new[i:m] == old[i:m]:
                            i = m
                        else:
                            j = m
                    lo = i
                i = hi + 1
                if new[i:e] != old[i:e]:
                    j = e
                    while j - i > 1:
                        m = (i + j) >> 1
                        if new[m:j] == old[m:j]:
                            j = m
                        else:
                            i = m
                    hi = i
            # Outside the span nothing differs: a cell keeps what it owed
            # (as 1). Inside, the cells are compared as before.
            if not plain:
                dirty[b:e] = dirty0[b:e].translate(_NORM01)
            if lo == hi:
                dirty[lo] = 1
            else:
                for i in range(lo, hi + 1):
                    if (chl[i] != ch0[i] or fgl[i] != fg0[i]
                            or bgl[i] != bg0[i] or atl[i] != at0[i]):
                        dirty[i] = 1
        return changed

    @staticmethod
    def _status_hint(w, default="textDim"):
        """``(text, role)`` for the focused widget's status-bar line.

        ``default`` is the role of a line whose widget names none: the bar
        that shows it passes its part's ``hint`` slot (``textDim`` unless
        the theme says otherwise).

        A widget may publish its own ``status_hint`` (and optionally
        ``status_role``) — that is how ``forms.FieldRow`` surfaces a validation
        error now that it no longer reserves a row for one. Anything that does
        not falls back to the per-``kind`` entry in ``HINTS``, exactly as
        before.

        Last resort (Group D): a widget with neither of those but with a
        ``tooltip`` publishes its tooltip's first line, so an instance-level
        hint is visible without a mouse. A *callable* tooltip is deliberately
        skipped here — the status bar is redrawn every frame and a callback
        must not be run per frame; F1 / hover resolve callables instead."""
        if w is None:
            return "", default
        hint = getattr(w, "status_hint", None)
        if hint:
            return str(hint), getattr(w, "status_role", default)
        key = getattr(w, "hint", "") or HINTS.get(w.kind, "")
        if key:
            return i18n.t(key), default
        tip = getattr(w, "tooltip", None)
        if tip and not callable(tip):
            if isinstance(tip, (list, tuple)):
                tip = tip[0] if tip else ""
            first = str(tip).splitlines()
            if first and first[0].strip():
                return first[0], default
        return "", default

    # ---- tooltips -----------------------------------------------------------
    def _tooltip_lines(self, w):
        """Resolve ``w.tooltip`` to a list of display lines, or [] for none.

        Accepted forms (as stored raw by ``Widget.__init__`` in C1):

          * ``callable`` — invoked as ``tooltip(widget, app)``; the result is
            then resolved by the rules below (so a callable may return a str
            or a list, but not another callable);
          * ``list``/``tuple`` — pre-split lines, each clipped to
            ``tooltip_max_w`` so a long entry cannot blow the box open;
          * ``str`` — split on newlines, each paragraph word-wrapped to
            ``tooltip_max_w`` with ``forms._wrap``.

        An all-blank result counts as no tooltip."""
        tip = getattr(w, "tooltip", None) if w is not None else None
        if callable(tip):
            tip = tip(w, self)
        if tip is None:
            return []
        if isinstance(tip, (list, tuple)):
            lines = [Screen.fit(str(ln), self.tooltip_max_w) for ln in tip]
        else:
            lines = []
            for para in (str(tip).splitlines() or [""]):
                lines.extend(_wrap(para, self.tooltip_max_w))
        if not any(ln.strip() for ln in lines):
            return []
        return lines

    def _hide_tooltip(self):
        """Drop any shown tooltip and schedule the frame that erases it.
        Idempotent and cheap: called from every input path. The hover
        position is forgotten too, so a tip dismissed by a key does not
        come back on the next idle tick; pointer motion re-seeds it."""
        if self._tip is not None:
            self._tip = None
            self._mouse = None
            self.invalidate()

    def _tick_tooltip(self):
        """Idle-tick check: has the pointer rested long enough over a widget
        with a tooltip? Runs inside the existing ``_pump`` tick — a handful of
        comparisons in the common case, never a wait.

        Skipped while an overlay (menu / popup / message box) is up, and while
        a drag capture is held: ``_mouse`` is not updated by MOUSE_DRAG, so it
        would otherwise be a stale position."""
        if (not self._hover_on() or self._tip is not None or self._mouse is None
                or self.overlay is not None or self._drag is not None):
            return
        x, y, t = self._mouse
        if time.monotonic() - t < self.tooltip_delay:
            return
        lines = self._tooltip_lines(self._hit_test(x, y))
        if not lines:
            # nothing to show at this rest: tick_interval=None does not
            # wake for this position again (see _tickless_due)
            self._tip_checked = self._mouse
            return
        self._tip = (lines, x, y)
        self.invalidate()

    _tip_checked = None     # the _mouse sample _tick_tooltip found no tip for

    def show_tooltip(self, w=None):
        """Show ``w``'s tooltip (default: the focused widget) and hold it until
        the next event, which is consumed as the dismissal. Returns True if
        there was a tooltip to show.

        This is the ``tooltip_key`` (F1) fallback: it works with ``hover``
        off and over links where motion tracking is not wanted. Implemented on
        ``_modal_loop`` (A3) with a handler that never returns ``_CONTINUE``,
        so the first key or mouse event ends it; the tip itself is painted by
        the normal ``repaint`` tooltip layer, so no ``overlay`` is claimed and
        an overlay already up is left untouched."""
        if w is None:
            w = self.focused()
        lines = self._tooltip_lines(w)
        if not lines:
            return False
        if self._dnd is not None:
            self.cancel_drag()          # the next event is the tip's, not the drag's
        self._tip = (lines, w.x, w.y)
        self.invalidate()
        try:
            self._modal_loop(lambda ev: None)
        finally:
            self._tip = None
            self.invalidate()
        return True

    def _draw_tooltip(self, scr):
        """Paint ``self._tip`` as a bordered box anchored at its cell.

        Geometry: one row per line, interior padded a column either side, so
        ``w = max(display_width(line)) + 4`` and ``h = len(lines) + 2``. The
        preferred position is below-and-right of the anchor — top-left corner
        at ``(ax + 1, ay + 1)``, i.e. the first text cell lands on
        ``(ax + 3, ay + 2)``.

        Then, in order: the box is shrunk to the screen if it is wider/taller
        than it; slid back inside the right and bottom edges; floored at
        column/row 0; and finally, if those clamps dragged it over the anchor
        cell itself, moved wholly above it (``ay - h``), or failing that wholly
        to its left (``ax - w``). On a screen too small for even that the box
        stays put — being visible beats hiding the cursor cell."""
        lines, ax, ay = self._tip
        bw = min(max(display_width(ln) for ln in lines) + 4, scr.cols)
        bh = min(len(lines) + 2, scr.rows)
        bx = max(0, min(ax + 1, scr.cols - bw))
        by = max(0, min(ay + 1, scr.rows - bh))
        if self._in_box(ax, ay, bx, by, bw, bh):
            if ay - bh >= 0:
                by = ay - bh
            elif ax - bw >= 0:
                bx = ax - bw
        pal = self.palette
        bg, fg = _part(pal, "tooltip", "bg"), _part(pal, "tooltip", "fg")
        scr.box(bx, by, bw, bh, _part(pal, "tooltip", "border"), bg, "single")
        for i, ln in enumerate(lines[:bh - 2]):
            scr.text(bx + 2, by + 1 + i, ln, fg, bg, 0,
                     clip=bw - 4, ellipsis=True)

    # ---- toasts (E4) --------------------------------------------------------
    def toast(self, text, role="info", secs=3):
        """Show a non-modal notification in the top-right corner.

        Unlike every other dialog in this family ``toast`` does not block: it
        appends to ``self._toasts`` and returns immediately, so a worker
        thread or a callback can raise one mid-flow (from a thread with
        ``tick_interval = None``, through ``post``). The toast is painted by
        ``repaint`` for ``secs`` seconds and dropped by ``_tick_toasts`` on
        the idle tick (granularity ``tick_interval``, and the tick itself is
        never delayed; with ``tick_interval = None`` the loop wakes when it
        expires). Several toasts stack downwards, newest at the bottom;
        past ``TOAST_MAX`` the oldest is dropped.

        ``role`` is a theme role name — ``"info"`` | ``"success"`` |
        ``"warning"`` | ``"danger"`` (any role in ``themes.ROLE_KEYS`` works);
        it colours the border, the icon and the text, not the background.
        For the four kinds a theme can set all of them apart with the part
        ``toast.<role>``; see ``dialogs.draw_toast``.

        This is deliberately *not* ``flash``: ``flash`` owns the one-line
        status-bar message and is untouched by this method.
        """
        if role == "error":
            role = "danger"             # the theme role; "error" also rings
            self.bell()
        self._toasts.append((str(text), role,
                             time.monotonic() + max(0.0, float(secs))))
        if len(self._toasts) > self.TOAST_MAX:
            del self._toasts[:-self.TOAST_MAX]
        self.invalidate()

    def _tick_toasts(self):
        """Idle-tick check: drop expired toasts and schedule the frame that
        erases them. Called from ``_pump`` beside ``_tick_tooltip``; a no-op
        (one attribute test) while nothing is showing."""
        if not self._toasts:
            return
        now = time.monotonic()
        live = [t for t in self._toasts if t[2] > now]
        if len(live) != len(self._toasts):
            self._toasts = live
            self.invalidate()

    # The widgets that can animate are kept between ticks (see
    # ``_tick_animating``); False walks the whole widget tree on every tick.
    anim_registry = True
    _anim_kept = None

    def _tick_animating(self):
        """Idle-tick check: repaint while a visible widget reports
        ``animating`` (a ``TextView`` reveal effect). A container with an
        animating descendant is invalidated and its draw cache dropped, so
        the child is really redrawn. Sets ``_animating`` for
        ``_read_timeout``.

        The tree is not walked on every tick. A walk keeps two lists: the
        visible widgets that can animate at all (their class has an
        ``animating`` attribute, a property computed on the fly included,
        or a ``__getattr__``, or the widget carries ``animating`` itself),
        and the visible containers with the children each returned. A tick
        asks ``animating`` of the first list only, every tick, so a computed
        one is read as often as before. The lists hold while all of this is
        true, and the tree is walked again when any of it is not:

        * no widget attribute was written since the walk (a widget added,
          hidden, shown, or given an ``animating``);
        * ``widgets`` holds the same objects;
        * every kept container's ``children()`` returns the same objects (a
          child list changed in place is seen here);
        * the walk met only ``Widget`` objects whose ``hidden`` is a plain
          attribute: anything else is walked on every tick."""
        if not self.anim_registry:
            self._anim_kept = None
            self._tick_animating_walk()
            return
        kept = self._anim_kept
        fresh = (kept is not None and kept[0] == _widgets._writes
                 and kept[1] == self.widgets)
        if fresh:
            for hook, c, kids in kept[3]:
                if tuple(hook(c) or ()) != kids:
                    fresh = False
                    break
        if not fresh:
            keep = ([], [], [True])
            before = _widgets._writes
            wrote = self._tick_animating_walk(keep)
            # the walk's own invalidate() calls moved the count; anything
            # else that did (an ``animating`` with side effects) makes the
            # next tick walk again
            if keep[2][0] and _widgets._writes == before + wrote:
                self._anim_kept = (_widgets._writes, list(self.widgets),
                                   keep[0], keep[1])
            else:
                self._anim_kept = None
            return
        anim = False
        before = _widgets._writes
        wrote = 0
        for w, chain in kept[2]:
            if getattr(w, "animating", False):
                anim = True
                for a in chain:
                    a.invalidate()
                    object.__setattr__(a, "_wc", None)
                    wrote += 1
        if _widgets._writes != before:
            if _widgets._writes == before + wrote:
                self._anim_kept = (_widgets._writes,) + kept[1:]
            else:
                self._anim_kept = None
        self._animating = anim
        if anim:
            self.invalidate()

    def _tick_animating_walk(self, keep=None):
        """``_tick_animating`` by one pass over the widgets, descending into
        containers through ``children()``; widgets without the attribute are
        skipped. With ``keep``, ``(cands, conts, [ok])``, it also collects
        ``(widget, (ancestors..., widget))`` for every visible widget that
        can animate and ``(hook, container, children)`` for every visible
        widget whose class has its own ``children()``, and clears ``ok``
        when it meets something the kept lists cannot stand for. Returns
        the number of ``invalidate()`` calls it made."""
        wrote = [0]
        chain = []
        base_children = Widget.children

        def walk(w):
            if getattr(w, "hidden", False):
                return False
            cls = type(w)
            hit = bool(getattr(w, "animating", False))
            # through the class, as the focus ring does: Tree keeps a
            # callable(node) in its instance attribute ``children``
            hook = getattr(cls, "children", None)
            kids = tuple(hook(w) or ()) if callable(hook) else ()
            if keep is not None:
                chain.append(w)
                if (hasattr(cls, "animating") or hasattr(cls, "__getattr__")
                        or "animating" in getattr(w, "__dict__", ())):
                    keep[0].append((w, tuple(chain)))
                if callable(hook) and hook is not base_children:
                    keep[1].append((hook, w, kids))
                if not isinstance(w, Widget) or hasattr(cls, "hidden"):
                    keep[2][0] = False
            for c in kids:
                hit = walk(c) or hit
            if keep is not None:
                chain.pop()
            if hit:
                w.invalidate()
                object.__setattr__(w, "_wc", None)
                wrote[0] += 1
            return hit

        anim = False
        for w in self.widgets:
            anim = walk(w) or anim
        self._animating = anim
        if anim:
            self.invalidate()
        return wrote[0]

    def _tick_caret(self, had_input=False):
        """Idle-tick check for ``caret_blink``: work out the caret phase from
        the time since the last input and, when it flips, redraw. A no-op
        (one attribute test) while blinking is off and the caret is on."""
        scr = self.screen
        period = self.caret_blink
        if not period or period <= 0:
            self._caret_t0 = None
            if scr.caret_on:
                return
            on = True
        else:
            now = time.monotonic()
            if had_input or self._caret_t0 is None:
                self._caret_t0 = now
            on = int((now - self._caret_t0) / period) % 2 == 0
        if on != scr.caret_on:
            scr.caret_on = on
            # The field may sit inside a cached container: drop the cache
            # of the top-level widget it is in, so the caret cell is really
            # redrawn.
            for w in self._caret_owners():
                w.invalidate()
                object.__setattr__(w, "_wc", None)
            self.invalidate()

    # A caret flip redraws only the top-level widget that holds the focused
    # one; False redraws every top-level widget, as before. A widget that
    # draws a caret from ``Screen.caret_on`` while it is not focused (and
    # without ``draw_caret``, which parks the cursor and so keeps its
    # widget out of the draw cache) needs False, or ``cache_draw = False``.
    caret_narrow = True

    def _caret_owners(self):
        """The top-level widgets a caret flip must redraw: the one whose
        tree holds the focused widget, or all of them when that cannot be
        told (nothing focused, or the focused widget is in no tree)."""
        if not self.caret_narrow:
            return self.widgets
        foc = self.focused()
        if foc is None:
            return self.widgets
        kids = self._children_of

        def holds(w):
            if w is foc:
                return True
            for c in kids(w):
                if holds(c):
                    return True
            return False

        return [w for w in self.widgets if holds(w)] or self.widgets

    #: Input read timeout while a widget animates (a reveal effect).
    ANIM_INTERVAL = 0.03
    _animating = False

    # ---- pacing (input never waits for output) ------------------------------
    #: Input first. True:
    #:
    #: * animation follows the link: the frame writes' sizes and times
    #:   (``Transport.last_write_s``) give a rate estimate, and animation
    #:   frames use at most half of it (``pace_interval``). A frame caused by
    #:   input or by ``post()``ed work is never held back by this;
    #: * an animation or idle-tick frame is held back once when input is
    #:   already waiting (``Transport.input_pending``): the input is read
    #:   first and both go out in one frame;
    #: * the ``fps`` cap waits in the input read instead of sleeping, so
    #:   input that arrives meanwhile joins the same frame.
    #:
    #: False restores the earlier timing exactly. With a transport that
    #: reports no write time (in-process, a recording) pacing never acts.
    pace = True
    #: Pacing never spaces animation frames further than this many seconds
    #: (at least 4 frames a second) unless a single frame is far over the
    #: link's budget (see ``pace_interval``); ``tick_interval`` still bounds
    #: the read timeout.
    PACE_SLOWEST = 0.25
    #: A frame write that took less than this many seconds says "the link
    #: keeps up" rather than measuring it.
    PACE_MIN_WRITE = 0.004
    #: Frame writes the rate estimate looks at.
    PACE_HISTORY = 8
    _pace_log = None             # deque of (characters, seconds) per write
    _pace_t = 0.0                # time.monotonic() when the last write began
    _paint_due = None            # fps cap: when the owed input frame may go
    _tick_due = None             # pacing: when the held tick frame may go
    _input_skip = False          # a tick frame was held for waiting input
    _ran_posted = False          # this pass ran post()ed work
    _ran_readers = False         # this pass ran add_reader callbacks
    # A reader callback ran since the last paint: the frame it owes is
    # spaced by the fps cap like a frame that follows input.
    _reader_frame = False
    # invalidate(now=True) since the last paint: the owed frame answers the
    # user's own input and is not held by the fps cap.
    _paint_now = False
    _readers = None              # set in __init__ (see add_reader)
    _readers_gen = 0
    _readers_synced = None       # (transport, _readers_gen) last synced
    _reader_threads = None       # set in __init__
    _thread_ready = ()           # set in __init__
    _timers = ()                 # set in __init__ (see call_later)
    _timer_seq = 0
    _loop_ident = None           # thread id of the loop (_read_timeout)
    _anims = ()                  # running App.animate animations (a list once one ran)
    _anim_next = 0.0             # time.monotonic() of their next frame

    def _anim_interval(self):
        """Seconds between two animation frames: ``ANIM_INTERVAL``, or the
        paced interval while the link is measured slow."""
        log = self._pace_log
        if not self.pace or not log:
            return self.ANIM_INTERVAL
        return pace_interval(log, self.ANIM_INTERVAL, self.PACE_SLOWEST,
                             self.PACE_MIN_WRITE)

    # ---- animation ----------------------------------------------------------
    def animate(self, target, attr=None, to=None, duration=0.3, easing="out_cubic",
                start=None, on_step=None, on_done=None, fmt=None):
        """Move ``target.attr`` from its current value (or ``start``) to
        ``to`` over ``duration`` seconds; returns an ``Animation``::

            app.animate(panel, "x", 40, duration=0.25, easing="out_back")
            app.animate(label, "fg", "#ff8800")          # a colour
            app.animate(None, to=100, start=0, on_step=bar.set_value)

        * Values: numbers (an int start and end give int frames, rounded),
          colours ``"#rrggbb"`` (interpolated in RGB) and tuples or lists of
          numbers of the same length. ``fmt(value)`` turns a frame's value
          into what is assigned (and passed to ``on_step``).
        * ``easing``: a name from ``console_ui.easing.NAMES``,
          ``"steps(n)"``, or a function of ``t`` in [0, 1].
        * Without ``attr``: a value animation, ``on_step(value)`` per frame
          from ``start`` (default 0 for a number) to ``to``.
        * ``on_done()`` runs after the last frame (also after ``finish()``,
          not after ``cancel()`` or a replacement). A newer ``animate`` of
          the same ``(target, attr)`` replaces the running one, which stops
          where it is.

        Frames come only while an animation runs: every ``ANIM_INTERVAL``
        seconds (longer while ``pace`` finds the link slow, at once with
        ``uncapped``), each assigning the value for the time elapsed, which
        marks a widget dirty; a frame is painted for it. After the last one
        the loop goes back to its idle rate (no pass at all with
        ``tick_interval = None``). Modal loops run animations too. Safe from
        any thread: from another one than the loop's the animation starts
        through ``post`` (its start value is read then)."""
        if attr is None and on_step is None:
            raise ValueError("animate needs attr or on_step")
        if to is None:
            raise ValueError("animate needs a value to animate to")
        ease = _easing_mod.get(easing)
        duration = max(0.0, float(duration))
        anim = Animation(self, target, attr, start, to, duration, ease,
                         on_step, on_done, fmt)
        if attr is None and start is None:
            if isinstance(to, (int, float)):
                anim.start = anim.value = 0
            else:
                raise ValueError("a value animation of %r needs start" % (to,))
        if start is not None:
            _easing_mod.interpolate(start, to, 0.0)     # TypeError now, not later
        if self._off_loop():
            self.post(self._add_anim, anim)
        else:
            self._add_anim(anim)
        return anim

    def _add_anim(self, anim):
        """Start ``anim`` (loop thread): read the start value, replace a
        running animation of the same ``(target, attr)``, join the frames."""
        if anim.done:
            return
        if anim.start is None:
            anim.start = anim.value = getattr(anim.target, anim.attr)
            _easing_mod.interpolate(anim.start, anim.to, 0.0)
        anims = self._anims
        if not anims:
            anims = self._anims = []
            self._anim_next = time.monotonic() + self._anim_interval()
        elif anim.attr is not None:
            for a in list(anims):
                if a.target is anim.target and a.attr == anim.attr:
                    a.cancel()
        anim.t0 = time.monotonic()
        anims.append(anim)

    def _drop_anim(self, anim):
        try:
            self._anims.remove(anim)
        except ValueError:
            pass

    #: An animation frame this many seconds before it is due counts as due
    #: (a read that returns a hair early does not cost an extra frame).
    ANIM_EARLY = 0.002

    def _tick_anims(self):
        """Advance every running ``App.animate`` animation to now (each
        pass while any runs) and ask for the frame; on the frame grid
        (``_anim_next``, ``ANIM_INTERVAL`` or the paced interval apart) set
        the next frame's time. Ended animations leave the list before their
        ``on_done`` runs."""
        now = time.monotonic()
        ended = []
        for a in list(self._anims):
            if a.done:
                continue
            if a._step(now):
                a.done = True
                self._drop_anim(a)
                ended.append(a)
        if now >= self._anim_next - self.ANIM_EARLY:
            step = self._anim_interval()
            nxt = self._anim_next + step
            if nxt <= now:
                nxt = now + step             # fell behind: skip, no burst
            self._anim_next = nxt
        self.invalidate()
        for a in ended:
            if a.on_done is not None:
                a.on_done()

    @property
    def animations(self):
        """The running ``App.animate`` animations (a copy)."""
        return list(self._anims)

    def _hold_tick_frame(self):
        """Should the frame this pass is about to paint wait? Only for an
        animation / idle-tick frame (no input this pass, no posted work, no
        resize) and only with ``pace`` on: input is already waiting (read it
        first, then paint once; at most once in a row), or the paced
        interval since the last frame write has not passed. The paint stays
        owed and ``_read_timeout`` wakes the loop when it is due, so the
        final state of an animation is always painted."""
        if (not self.pace or self._had_input or self._ran_posted
                or self._reader_frame or not self._running or self._resize_pending or self.uncapped):
            return False
        if not self._input_skip:
            # a transport of the application's own (not a Transport
            # subclass) written before input_pending() existed has none:
            # then no frame is held for input
            pending = getattr(self.transport, "input_pending", None)
            if pending is not None and pending():
                self._input_skip = True
                return True
        if self._pace_log:
            gap = self._anim_interval()
            if gap > self.ANIM_INTERVAL:
                due = self._pace_t + gap
                if time.monotonic() < due:
                    self._tick_due = due
                    return True
        return False

    def _read_timeout(self):
        """``tick_interval``, or ``ANIM_INTERVAL`` while anything animates
        (longer while ``pace`` finds the link slow, at most
        ``PACE_SLOWEST``); never longer than the time left to the next
        ``caret_blink`` flip, so the caret changes on time, nor than the
        time left until an owed frame is due (``fps`` cap, pacing).

        ``tick_interval = None``: the time left to the first of those and
        of the tooltip delay, the earliest toast expiry, the next FPS
        indicator change and the resize poll (only where no resize is
        reported), or None (block) when nothing is due. ``App.animate``
        frames are due on a grid of the animation interval."""
        t = self.tick_interval
        # the loop's thread: run() and run_async() ask here before each read
        # (timers, debounce and animate called elsewhere go through post)
        self._loop_ident = _get_ident()
        if self._thread_ready:
            return 0.0                       # a reader thread found an fd ready
        if t is None and not self._animating:
            # nothing ticks: a reveal a handler started this pass is seen here
            self._tick_animating()
        anims = self._anims
        if (self._animating or anims) and self.uncapped:
            return 0.0
        if self._animating:
            if self.pace and self._pace_log:
                a = min(self._anim_interval(),
                        max(self.PACE_SLOWEST, self.ANIM_INTERVAL))
            else:
                a = self.ANIM_INTERVAL
            t = a if t is None else min(t, a)
        if anims:
            a = max(0.0, self._anim_next - time.monotonic())
            t = a if t is None else min(t, a)
        if self._needs_paint:
            for due in (self._paint_due, self._tick_due):
                if due is not None:
                    a = max(0.0, due - time.monotonic())
                    t = a if t is None else min(t, a)
        period = self.caret_blink
        if period and period > 0:
            now = time.monotonic()
            if self._caret_t0 is None:       # first read: the phase starts now
                self._caret_t0 = now
            left = period - (now - self._caret_t0) % period
            a = max(left, self.CARET_MIN_WAIT)
            t = a if t is None else min(t, a)
        heap = self._timers
        if heap:
            while heap and heap[0][2].cancelled:
                heapq.heappop(heap)
            if heap:
                a = max(0.0, heap[0][0] - time.monotonic())
                t = a if t is None else min(t, a)
        if self.tick_interval is None:
            due = self._tickless_due()
            if due is not None:
                a = max(due - time.monotonic(), self.CARET_MIN_WAIT)
                t = a if t is None else min(t, a)
        return t

    def _resize_poll_needed(self):
        """True where nothing reports a terminal resize: no ``SIGWINCH``
        armed and a transport whose reads do not deliver RESIZE events
        (``reports_resize``; the Windows console and ``PipeTransport`` do)."""
        return not self._winch_armed and not getattr(self.transport, "reports_resize", False)

    def _tickless_due(self):
        """``tick_interval = None``: the ``time.monotonic()`` at which the
        first of the checks the tick ran is due, or None. Each one is due
        only while it can change something, so a due time in the past is
        cleared by the pass it wakes (no busy loop):

        * the tooltip delay, while the pointer rests where no tip was
          looked for yet (``_tick_tooltip``);
        * the earliest toast expiry (``_tick_toasts``);
        * the FPS indicator's next change while it is shown (``_fps_due``);
        * the size poll, only where no resize is reported
          (``_resize_poll_needed``), every ``RESIZE_POLL`` seconds."""
        due = None
        m = self._mouse
        if (m is not None and self._tip is None and m is not self._tip_checked
                and self.overlay is None and self._drag is None and self._hover_on()):
            due = m[2] + self.tooltip_delay
        if self._toasts:
            d = min(tt[2] for tt in self._toasts)
            due = d if due is None else min(due, d)
        if self.show_fps:
            d = self._fps_due()
            if d is not None:
                due = d if due is None else min(due, d)
        if self._running and self._resize_poll_needed():
            d = self._size_polled + (self.RESIZE_POLL if self.RESIZE_POLL > 0 else 1.0)
            due = d if due is None else min(due, d)
        return due

    def _draw_toasts(self, scr):
        """Paint the live toasts stacked down the top-right corner.

        Each is a 3-row box sized to its text (clipped to the screen), one
        column in from the right edge, starting below the menu-bar row (row 0
        when ``chrome="none"``). A toast that would not fit vertically is
        simply not drawn this frame."""
        from .dialogs import draw_toast, toast_width
        y = 0 if self.chrome == "none" else 1
        for text, role, _exp in self._toasts:
            bw = min(toast_width(text, role), max(8, scr.cols - 2))
            if y + 3 > scr.rows:
                break
            draw_toast(scr, max(0, scr.cols - bw - 1), y, bw, text, role, t=self.palette)
            y += 3

    def _menu_spans(self, menus=None):
        """``[(x0, x1), ...]`` of the menu-bar labels as ``_draw_menu_labels``
        lays them out (x1 exclusive)."""
        cx, out = 2, []
        for label, _ in (self.menus() if menus is None else menus):
            n = display_width(parse_hotkey(label)[0])
            out.append((cx, cx + n))
            cx += n + 3
        return out

    def _draw_menu_labels(self, scr, y, open_index=None):
        """Paint the menu-bar labels on row ``y`` and record their hit spans.
        Returns the column just past the last label. ``open_index``: the
        label of the open menu, drawn selected (the on-demand bar)."""
        cx = 2
        self._menu_x = []
        pal = self.palette
        fg, bg = _part(pal, "menubar", "fg"), _part(pal, "menubar", "bg")
        sel_fg, sel_bg = _part(pal, "menubar", "selFg"), _part(pal, "menubar", "selBg")
        for i, (label, _) in enumerate(self.menus()):
            text, hi, _ = parse_hotkey(label)
            self._menu_x.append((cx, cx + display_width(text)))
            if i == open_index:
                scr.fill(cx - 1, y, display_width(text) + 2, 1, " ", sel_fg, sel_bg)
                draw_hot(scr, cx, y, text, hi, sel_fg, sel_bg)
            else:
                draw_hot(scr, cx, y, text, hi, fg, bg)
            cx += display_width(text) + 3
        return cx

    def _draw_bar_overlay(self, scr):
        """The menu bar drawn on demand (``open_menubar`` with no menu row
        in the chrome): row 0 over the page, under the open dropdown."""
        pal = self.palette
        scr.fill(0, 0, scr.cols, 1, " ", _part(pal, "menubar", "fg"),
                 _part(pal, "menubar", "bg"))
        self._draw_menu_labels(scr, 0, self._bar_open)

    def _draw_menubar(self, scr):
        if self.chrome == "none":
            self._menu_x = []
            return
        if self.chrome == "one-row":
            self._draw_one_row(scr)
            return
        if not self.menus():
            self._menu_x = []          # no labels: no click targets on row 0
            return
        pal = self.palette
        bg = _part(pal, "menubar", "bg")
        scr.fill(0, 0, scr.cols, 1, " ", _part(pal, "menubar", "fg"), bg)
        self._draw_menu_labels(scr, 0)
        rx = scr.cols - 2
        if self.show_size:
            right = f"{self.cols}×{self.rows}"
            rx -= display_width(right)
            scr.text(rx, 0, right, _part(pal, "menubar", "muted"), bg)
        if self.show_fps:
            self._draw_fps(scr, 0, rx)

    def _draw_one_row(self, scr):
        """The whole runtime in row 0: menu labels, then the hint/flash, then
        the key legend (and the size indicator when ``show_size``) flush right.

        Its own draw path rather than a variant of the two-row one: the parts
        share a single row here, so the middle section has to be clipped
        against whatever the two ends actually consumed.

        Drawn from ``_draw_menubar``'s slot, i.e. before the widgets — the same
        ordering row 0 has always had — so a widget placed on row 0 still wins.
        The last row is never touched, which is the row this mode buys back."""
        y = 0
        pal = self.palette
        bg, muted = _part(pal, "menubar", "bg"), _part(pal, "menubar", "muted")
        scr.fill(0, y, scr.cols, 1, " ", _part(pal, "menubar", "fg"), bg)
        cx = self._draw_menu_labels(scr, y) if self.menus() else 1
        keys = self.ONE_ROW_KEYS
        rx = scr.cols - display_width(keys) - 1
        scr.text(rx, y, keys, muted, bg)
        if self.show_size:
            size = f"{self.cols}×{self.rows}"
            rx -= display_width(size) + 2
            scr.text(rx, y, size, muted, bg)
        if self.show_fps:
            rx = self._draw_fps(scr, y, rx)
        w = self.focused()
        hint_fg = _part(pal, "menubar", "hint")
        hint, role = self._status_hint(w, hint_fg)
        mid = self._flash or hint
        if self._flash:
            role = hint_fg
        avail = rx - cx - 2
        if mid and avail > 0:
            scr.text(cx + 1, y, mid, role, bg, 0, clip=avail, ellipsis=True)

    def _draw_hotkeys(self, scr):
        """Paint the ``chrome="hotkeys"`` F-key bar on the last row.

        The row's content belongs to ``dialogs.HotkeyBar`` (that is where the
        plan puts this family); ``App`` only decides *when* it is drawn.
        ``self.hotkeys`` may be a ``HotkeyBar`` — used as-is, its ``y`` kept in
        step with the screen — or the ``[(key, label), …]`` list to build one
        from (an entry may also be an action id: its current key and label,
        see ``HotkeyBar.from_actions``), or None for ``HotkeyBar.DEFAULT_KEYS``. Imported lazily: nothing
        in the runtime needs ``dialogs`` unless a consumer asks for it.
        ``hotkeys_status`` is the text at the right end. A left press on an
        entry runs it (``_hotkey_press``)."""
        bar = self._hotkey_bar()
        bar.y = scr.rows - 1
        bar.palette = self.palette      # its colours left None follow the part
        bar.draw(scr)

    def _draw_status(self, scr):
        if self.chrome == "hotkeys":
            self._draw_hotkeys(scr)
            return
        if self.chrome != "two-row":
            return          # one-row draws everything in _draw_one_row; none draws nothing
        y = scr.rows - 1
        pal = self.palette
        bg = _part(pal, "statusbar", "bg")
        scr.fill(0, y, scr.cols, 1, " ", _part(pal, "statusbar", "fg"), bg)
        w = self.focused()
        hint_fg = _part(pal, "statusbar", "hint")
        hint, role = self._status_hint(w, hint_fg)
        left = self._flash or hint
        if self._flash:
            role = hint_fg
        kind = (w.kind.upper() if w else "")
        scr.text(1, y, kind, _part(pal, "statusbar", "accent"), bg, BOLD)
        scr.text(2 + display_width(kind), y, left, role, bg)
        keys = i18n.t("app.status.keys") if self.STATUS_KEYS is None else self.STATUS_KEYS
        scr.text(scr.cols - display_width(keys) - 2, y, keys,
                 _part(pal, "statusbar", "muted"), bg)

    def _compose(self, scr, trace=None):
        """Draw every layer into ``scr`` and settle its dirty state.

        Every layer is redrawn from the desktop up each frame (that is the
        contract widgets rely on to erase what they stop painting), but the
        frame is diffed against a snapshot taken here, so only cells whose
        value actually changed since the last present end up dirty — an
        unchanged frame costs a cursor-home and nothing else. Returns the
        tracer's start time (None when ``trace`` is unset)."""
        # Opt-in frame tracer: when the env var names a
        # file, one CSV line per frame is appended there — t_ms (epoch ms),
        # draw_ms (desktop..overlay), render_ms (scr.render), bytes (UTF-8 on
        # the wire). Unset → no timing calls, no extra work.
        t0 = time.perf_counter() if trace else None
        if "focus_changed" in _events._live:
            self._note_focus()
        # What idle_repaint = "auto" compares against (see _stale): taken
        # before anything is drawn, so a write made by a draw is seen.
        self._seen_writes = _widgets._writes
        self._seen_layouts = _widgets._layouts
        self._seen_flash = self._flash
        # What the terminal is showing right now (plus anything already owed
        # to it); _settle_dirty diffs the finished frame against this.
        # Double-buffered: the lists are reused across frames and
        # slice-assigned into instead of allocating new copies.
        ch0, fg0, bg0, at0, dirty0 = self._snap
        # The copy is skipped when the snapshot already holds what the
        # screen holds: the last frame's rows were written back to it (see
        # the end of this method), ``repaint`` rendered that frame and saw
        # the screen's stamp (``_snap_at``), nothing has rendered or
        # entered frame mode since (the stamp is the same) and no cell is
        # owed (a write outside a frame marks its cell dirty).
        if not (self._snap_at is not None and self._snap_at == scr._stamp
                and len(ch0) == len(scr.ch)
                and scr._dirty.count(0) == len(scr._dirty)):
            ch0[:] = scr.ch
            fg0[:] = scr.fg
            bg0[:] = scr.bg
            at0[:] = scr.at
        self._snap_at = None
        self._snap_synced = False
        dirty0[:] = scr._dirty
        # Frame mode: the primitives' per-cell compares and dirty writes are
        # dead work here because _settle_dirty recomputes the mask from the
        # snapshot. end_frame is in a finally so a widget that raises
        # mid-draw leaves the screen in normal mode.
        scr.begin_frame()
        # A picture the terminal draws itself sits on top of everything in
        # its cells, a dialog included: while one of these layers is up the
        # widgets fall back to drawing with cells.
        scr.graphics_enabled = (self.overlay is None and self._tip is None
                                and not self._toasts and not self._dev_open
                                and self._dnd is None)
        # The focus ring is built once for this frame (see _ring).
        self._ring_kept = None
        self._ring_live = self.ring_memo
        # The terminal cursor is where a widget parks it in this frame (the
        # caret of the focused text field, see widgets.draw_caret). One that
        # a widget parked in the last frame is taken back first, so it goes
        # away when nothing parks it again.
        held = scr.cursor
        if held is not None and held is self._cursor_parked and self.cursor_unpark:
            scr.cursor = held = None
        # The cursor shape (Screen.cursor_shape) the same way: a shape a
        # widget set in the last frame goes back to None unless set again.
        if (self._shape_parked is not None and self.cursor_unpark
                and scr.cursor_shape == self._shape_parked):
            scr.cursor_shape = None
        held_shape = scr.cursor_shape
        try:
            self._draw_desktop(scr)
            self._draw_menubar(scr)
            if self.before_draw is not None:
                self.before_draw(self, scr)
            foc = self.focused()
            if self.shadows:
                for w in self.widgets:
                    # Only a full box casts one: there is nothing under a
                    # frame="rule" / frame="none" panel for a shadow to fall from.
                    if (getattr(w, "panel", False) and not getattr(w, "hidden", False)
                            and getattr(w, "frame", "box") == "box"):
                        scr.shadow(w.x, w.y, w.w, w.h)
            self._draw_widgets(scr, foc)
            self._draw_status(scr)
            # Toasts sit above the page and the chrome, below the tooltip and
            # the overlay — a modal must cover them, not the other way round.
            if self._toasts:
                self._draw_toasts(scr)
            # Above the page and the chrome, below any overlay: a menu dropped
            # over a tooltip must cover it, not the other way round.
            if self._tip is not None:
                self._draw_tooltip(scr)
            if self._bar_open is not None:
                self._draw_bar_overlay(scr)
            # The label of a drag between widgets follows the pointer.
            if self._dnd is not None:
                self._draw_drag(scr)
            if self.overlay:
                self.overlay(scr)
            if self.after_draw is not None:
                self.after_draw(self, scr)
            if self._dev_open:
                self._dev.draw(scr)
        finally:
            scr.end_frame()
            self._ring_live = False
            self._ring_kept = None
            parked = scr.cursor
            if parked is held:
                parked = None               # no widget parked it in this frame
            elif (parked is not None and self.cursor_unpark
                  and not (0 <= parked[0] < scr.cols and 0 <= parked[1] < scr.rows)):
                scr.cursor = parked = None  # the caret is outside the screen
            self._cursor_parked = parked
            shape = scr.cursor_shape
            self._shape_parked = shape if shape != held_shape else None
        rows = self._settle_dirty(scr, ch0, fg0, bg0, at0, dirty0, self.settle_narrow)
        if rows is not None and self.snap_keep:
            # Write the rows that changed back to the snapshot: it then
            # holds this frame, and the next one need not copy the screen.
            if len(rows) * 3 > scr.rows:
                ch0[:] = scr.ch
                fg0[:] = scr.fg
                bg0[:] = scr.bg
                at0[:] = scr.at
            elif rows:
                cols = scr.cols
                chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
                for b in rows:
                    e = b + cols
                    ch0[b:e] = chl[b:e]
                    fg0[b:e] = fgl[b:e]
                    bg0[b:e] = bgl[b:e]
                    at0[b:e] = atl[b:e]
            self._snap_synced = True
        return t0

    # The terminal cursor a widget parked (``Screen.cursor``) is taken back
    # when no widget parks it in the next frame, or when it is outside the
    # screen; False leaves it where it was last parked, as before. A cursor
    # the application sets itself, outside a frame, is never taken back.
    cursor_unpark = True
    _cursor_parked = None       # the Screen.cursor a widget set in the last frame
    _shape_parked = None        # the Screen.cursor_shape a widget set in it

    # The frame-start snapshot is kept in step with the screen, so a frame
    # that follows a ``repaint`` does not copy the four cell lists (see
    # ``_compose``); False copies them at the start of every frame, as
    # before.
    snap_keep = True
    _snap_at = None             # Screen._stamp after the render of a synced frame
    _snap_synced = False

    # Draw cache. ``Widget.cache_draw`` widgets whose state did not change are
    # not drawn: the cells they painted last time are written back instead.
    # That is only valid while everything the cached cells were painted over
    # is unchanged, so a widget replays only when no widget drawn earlier this
    # frame (cached or not) overlaps its rect, neither at its new nor at its
    # previous position, and the base layers and the widget list are as they
    # were. Everything else just draws, as before. The hyperlinks a widget
    # recorded while it drew (``Screen.link``) are replayed with its cells.
    widget_cache = True

    def _draw_widgets(self, scr, foc):
        pal = self.palette
        widgets = [w for w in self.widgets if not getattr(w, "hidden", False)]
        if self.before_draw is not None:
            # The hook paints under the widgets, so cells cached over the
            # plain desktop do not hold over it: draw everything, and drop
            # the cache so the first frame after the hook goes starts clean.
            self._wc_base = None
        if not self.widget_cache or self.before_draw is not None:
            for w in widgets:
                paint(w, scr, pal, self, w is foc)
            return
        cols, rows = scr.cols, scr.rows
        base = (cols, rows, self._desktop_tpl, self.dotted, self.zebra,
                scr.shadow_style,
                tuple(id(w) for w in widgets),
                tuple((w.x, w.y, w.w, w.h) for w in widgets
                      if self.shadows and getattr(w, "panel", False)
                      and getattr(w, "frame", "box") == "box"))
        if base != self._wc_base:
            self._wc_base = base
            self._wc_rects = {}
            for w in widgets:
                w._wc = None
        prev = self._wc_rects
        rects = {}
        taken = []                       # rects of everything drawn this frame
        ch, fg, bg, at = scr.ch, scr.fg, scr.bg, scr.at
        for w in widgets:
            focused = w is foc
            # An after_draw hook may paint anything anywhere, so its widget
            # is drawn for real every frame and counts as covering the whole
            # screen for the widgets drawn after it.
            hook = getattr(w, "after_draw", None)
            cached = w.cache_draw and hook is None
            if cached:
                x0, y0, x1, y1 = w.cache_rect()
            else:
                x0, y0 = w.x, w.y
                x1, y1 = x0 + w.w, y0 + w.h
            rects[id(w)] = (x0, y0, x1, y1)
            if not cached or y0 <= 0 < y1:
                old = prev.get(id(w))
                if old is not None:
                    taken.append(old)
                paint(w, scr, pal, self, focused)
                taken.append((x0, y0, x1, y1) if hook is None
                             else (0, 0, cols, rows))
                continue
            # a palette equals another with the same roles: its parts, which
            # the cells may hold, are compared too
            env = (focused, pal, getattr(pal, "parts", None))
            c = w._wc
            if (c is not None and not w._inv and c[0] == env
                    and c[1] == (x0, y0, x1, y1)
                    and not any(x0 < b[2] and b[0] < x1 and y0 < b[3] and b[1] < y1
                                for b in taken)):
                for a, e, cch, cfg, cbg, cat in c[2]:
                    ch[a:e] = cch
                    fg[a:e] = cfg
                    bg[a:e] = cbg
                    at[a:e] = cat
                if c[3]:
                    for y, sp in c[3]:      # its hyperlinks (Screen.link)
                        scr._link_put(y, sp)
                continue
            # a real draw: its old footprint is dirty for everything above it
            old = prev.get(id(w))
            if old is not None:
                taken.append(old)
            object.__setattr__(w, "_inv", False)
            cur = scr.cursor
            log = scr._link_log
            nl = len(log)
            paint(w, scr, pal, self, focused)
            taken.append((x0, y0, x1, y1))
            if scr.cursor is cur and not w._inv:
                a0, a1 = max(0, x0), min(cols, x1)
                cells = []
                if a0 < a1:
                    for yy in range(max(0, y0), min(rows, y1)):
                        a, e = yy * cols + a0, yy * cols + a1
                        cells.append((a, e, ch[a:e], fg[a:e], bg[a:e], at[a:e]))
                # the hyperlinks it recorded go back with its cells
                now = scr._link_log
                lk = tuple(now[nl:] if now is log else now) if now else ()
                object.__setattr__(w, "_wc", (env, (x0, y0, x1, y1), cells, lk))
            else:                        # moved the cursor / changed itself
                object.__setattr__(w, "_wc", None)
        self._wc_rects = rects

    def repaint(self):
        """Draw every layer and present the frame now, unconditionally.

        This is the immediate path: consumers call it when they need the
        screen updated before control returns to the loop. The loop itself
        goes through ``_present_if_needed``, which adds the needs-paint gate
        and the frame-rate cap on top of this. Terminal-size polling used to
        live here; it is now a signal (SIGWINCH / RESIZE) plus an idle-tick
        fallback, so this method costs no ioctl. Composition is ``_compose``;
        ``_intro_paint`` reuses it to write the first frame in passes."""
        scr = self.screen
        trace = os.environ.get("CONUI_TRACE")
        fps = self.show_fps
        if fps:
            tf = time.perf_counter()
        t0 = self._compose(scr, trace)
        if trace:
            t1 = time.perf_counter()
        out = scr.render(self.palette)
        if fps:
            # uncapped: every composed frame counts, also one whose picture
            # did not change any cell (on a cell grid motion often moves
            # nothing for a few frames): the rate is then what compose and
            # render cost, not how often the content changes
            if (out or self.uncapped) and not self._fps_self:
                if self._fps_log is None:
                    self._fps_log = deque()
                self._fps_log.append((time.monotonic(), (time.perf_counter() - tf) * 1000.0))
            self._fps_self = False
        if self._snap_synced:
            # the snapshot holds this frame and the terminal is being sent
            # it: the next compose may skip its copy (see _compose)
            self._snap_at = scr._stamp
        if trace:
            t2 = time.perf_counter()
            with open(trace, "a") as f:
                f.write("%d,%.3f,%.3f,%d\n" % (
                    int(time.time() * 1000), (t1 - t0) * 1000.0,
                    (t2 - t1) * 1000.0, len(out.encode("utf-8"))))
        self._emit(out)
        if out and scr.edge_protocol == "win32":
            self._paint_console_edges(scr)
        self._last_paint = time.monotonic()
        self._needs_paint = False
        self._frame_sent = bool(out)

    def _paint_console_edges(self, scr):
        paint_edges = getattr(self.transport, "paint_edges", None)
        if paint_edges is not None:
            paint_edges(scr)

    def _emit(self, s):
        """The one place frame bytes leave the runtime: ``transport.write``
        + ``flush``. Recording (``CONUI_RECORD``) and embedding both hang
        off the transport, so nothing here knows about stdout. An empty
        frame (``Screen.render`` found nothing to send) is not written."""
        if not s:
            return
        t = self.transport
        if self.pace:
            self._pace_t = time.monotonic()
        t.write(s)
        t.flush()
        if self.pace:
            log = self._pace_log
            if log is None:
                log = self._pace_log = deque(maxlen=self.PACE_HISTORY)
            log.append((len(s), getattr(t, "last_write_s", 0.0) or 0.0))

    def _intro_paint(self):
        """First frame of ``run``: the reveal effect, or a plain repaint.

        Composes the frame exactly as ``repaint`` would, then writes it in
        passes, one mask per pass, sleeping so the whole effect takes about
        ``intro_duration``. A resize signal mid-effect aborts: nothing is
        settled, so the loop's next present (``_prev`` still None after a
        fresh resize, or every cell dirty) paints the new size in full."""
        effect = self.intro
        if not effect and not self.intro_fade:
            self.repaint()
            return
        from . import intro
        scr = self.screen
        self._compose(scr)
        if self.intro_fade:
            rects = intro.window_rects(self) if effect == "windows" else []
            region = intro.outside_mask(scr.cols, scr.rows, rects)
            if not self._fade(scr, region, reverse=False):
                scr.mark_all_dirty()
                return
            if effect != "windows":
                self._settle_intro(scr)
                return
            masks = intro.windows_masks(scr.cols, scr.rows, rects, bg_steps=0)
        else:
            masks = intro.masks_for(self, effect) if effect else []
        self._paint_passes(scr, masks, self.intro_duration)

    def _paint_passes(self, scr, masks, duration):
        """Write the composed frame in ``masks`` passes spread over
        ``duration`` seconds, then settle the screen state. An empty
        sequence is a plain repaint; a resize signal mid-way aborts and
        leaves every cell dirty for the loop's full paint."""
        if not masks:
            self.repaint()
            return
        n = len(masks)
        delay = max(0.0, float(duration)) / n
        for k, mask in enumerate(masks):
            if self._resize_pending:
                scr.mark_all_dirty()
                return
            self._emit(scr.render(self.palette, mask=mask))
            if delay and k + 1 < n:
                time.sleep(delay)
        self._settle_intro(scr)

    def reveal(self, effect=None, old_rects=None, duration=None, rects=None):
        """Repaint the current frame through a reveal effect.

        ``effect`` defaults to ``page_transition``; ``old_rects`` are the
        panel rects of the page being left (``intro.window_rects`` taken
        before the widgets were replaced): with them the vacated cells
        dissolve first, then the new panels appear by ``effect``; without
        them this is the first-frame effect on the current widgets.
        ``rects`` are the ``(x, y, w, h)`` that appear as windows, for a page
        whose boxes are not panels (default ``intro.window_rects(self)``).
        The effect writes the frame that is composed now: over a terminal
        that already shows that frame nothing is seen to move. Before
        ``run()`` or right after a resize it is a plain repaint."""
        effect = effect or self.page_transition
        if not effect or not self._running or self.screen._prev is None:
            self.repaint()
            return
        from . import intro
        scr = self.screen
        self._compose(scr)
        if old_rects is None:
            masks = intro.masks_for(self, effect, rects=rects)
        else:
            masks = intro.transition_masks(scr.cols, scr.rows, old_rects,
                                           intro.window_rects(self) if rects is None
                                           else rects, effect)
        self._paint_passes(scr, masks,
                           self.transition_duration if duration is None else duration)

    def _settle_intro(self, scr):
        scr._dirty = bytearray(len(scr.ch))
        scr._prev = True
        # Masked passes paint only text. Settle the overlay once, including
        # when this is a static window and no subsequent repaint is due.
        if scr.edge_protocol == "win32":
            self._paint_console_edges(scr)
        elif scr.edge_protocol == "kitty" and (scr._edge_ids or scr.edge_cells()):
            self._emit(scr.render(self.palette))
        self._last_paint = time.monotonic()
        self._needs_paint = False

    def _fade_start_color(self):
        """The colour a fade starts from / ends at: ``intro_fade_from`` if
        set, else the terminal's reply to OSC 11, else black. Queried once
        per run and cached."""
        if self.intro_fade_from:
            return self.intro_fade_from
        if self._fade_color is None:
            self._fade_color = self.transport.bg_color() or "#000000"
        return self._fade_color

    def _fade(self, scr, region, reverse):
        """Blend the composed frame between the fade colour and the palette:
        ``intro_fade_steps`` full repaints of ``region`` (a mask, or None for
        the whole screen) spread over ``intro_fade_duration``. Returns False
        when a resize signal cut it short."""
        from . import intro
        steps = self.intro_fade_steps
        if steps is None:
            steps = intro.fade_steps_for(scr.cols, scr.rows, intro.FADE_STEPS,
                                         self.intro_fade_budget)
        pals = intro.fade_palettes(self.palette, self._fade_start_color(),
                                   steps, reverse=reverse)
        delay = max(0.0, float(self.intro_fade_duration)) / len(pals)
        every = bytearray(b"\x01") * len(scr.ch)
        mask = every if region is None else region
        for k, pal in enumerate(pals):
            if self._resize_pending:
                return False
            self._emit(scr.render(pal, mask=mask))
            if delay and k + 1 < len(pals):
                time.sleep(delay)
        return True

    def _fade_out(self):
        """Quit counterpart of the intro fade: blend the frame the terminal
        is showing back to the fade colour before the alt screen closes."""
        scr = self.screen
        if self._resize_pending or scr._prev is None:
            return
        self._fade(scr, None, reverse=True)

    def invalidate(self, now=False):
        """Mark the frame stale so the next ``_present_if_needed`` paints it.
        Cheap and thread-safe enough for worker threads to call.

        ``now=True``: that frame is not held by the ``fps`` cap. It is meant
        for a frame that answers the user's own input and arrives through a
        reader, such as the echo of a key that a server acknowledges (a
        multiplexer client); call it at most once per input event, so the
        frame rate stays bounded by ``fps`` plus the input rate."""
        self._needs_paint = True
        if now:
            self._paint_now = True

    def _stale(self):
        """``idle_repaint = "auto"``: has anything changed since the last
        frame began to be composed? This is the change epoch. It moves, and
        the pass composes a frame, when any of these happened:

        * a widget attribute was assigned a value different from the one it
          held, or ``Widget.invalidate()`` or ``Widget.layout_changed()`` was
          called (``widgets.write_count()``, counted for every widget of the
          process, from any thread);
        * the layout epoch moved (``widgets.layouts_changed()``: a resize,
          a theme or language change);
        * ``on_tick`` is overridden and its call this pass did not return
          False. A tick that ran a handler composes: return False from it
          to say "nothing changed this time";
        * the status-bar message changed (``flash()``);
        * the whole screen is owed to the terminal (a theme change, the
          return from ``suspend()``).

        The caller adds what does not go through here: input in the pass,
        and ``invalidate()``. Everything of the runtime's own that changes
        the picture calls ``invalidate()``: ``post()``ed work that ran
        (``inject()`` and worker callbacks with it), a toast shown or
        expired, a tooltip shown or hidden, a caret flip, a visible widget
        that reports ``animating`` (every tick while it does), a resize, a
        focus report.

        Writes made while a frame is composed count as well (the counts are
        taken when the compose starts), so a draw that settles state over a
        few frames gets them, and a draw that writes a new value every time
        is composed on every tick, as with ``idle_repaint = True``.

        Not seen, so they need ``invalidate()`` when they happen outside an
        input handler, ``post()``ed work or ``on_tick``: a list or dict
        changed in place; an attribute of the ``App`` itself (``widgets``,
        ``focus_i``, ``title``, ``overlay``, ...); a ``before_draw`` /
        ``after_draw`` hook or a widget that draws from the clock without
        reporting ``animating``."""
        return (self._ticked
                or self._seen_writes != _widgets._writes
                or self._seen_layouts != _widgets._layouts
                or self._seen_flash is not self._flash
                or self.screen._prev is None)

    def _present_if_needed(self, force=False):
        """Paint if ``force`` or ``invalidate()`` asked for it.

        Consumes a pending SIGWINCH first (so the frame is drawn at the new
        size). When this loop iteration processed input, the paint is spaced
        at least ``1/fps`` from the previous *input-driven* paint by sleeping
        the remainder — a held key or a fast drag then accumulates into the
        next batch instead of producing a frame per event, while a lone key
        after an idle tick's paint goes out at once. An idle tick (no input)
        is never delayed, nor is a frame that follows a full ``PUMP_MAX``
        batch (input backlog). An input-driven paint that wrote nothing
        (``Screen.render`` had nothing to send: the key was only forwarded
        somewhere) is not "the previous input-driven paint": the frame
        that shows the key's effect, when a reader brings it a moment
        later, is not held for ``1/fps`` behind it.

        With ``pace`` on (the default) the remainder is not slept: the
        frame stays owed, the loop's next input read waits at most until it
        is due, input that arrives meanwhile is dispatched, and the frame
        goes out once, when it is due. The cap means the same (no more than
        ``fps`` input frames a second) and nothing blocks, so ``run_async``
        keeps its event loop. A frame after ``quit()`` is painted at once."""
        if self._resize_pending:
            self._poll_resize()
        if self._resize_deferred and self.overlay is None:
            self._replay_resize()
        if not (force or self._needs_paint):
            return
        had_input = self._had_input or self._reader_frame
        if (had_input and self.fps and not self._backlog and not self.uncapped
                and not self._paint_now):
            due = self._last_input_paint + 1.0 / self.fps
            wait = due - time.monotonic()
            if wait > 0:
                if self.pace and self._running:
                    self._paint_due = due
                    self._needs_paint = True
                    return
                time.sleep(wait)
        self._had_input = self._reader_frame = self._paint_now = False
        self._paint_due = self._tick_due = None
        self._input_skip = False
        self._frame_sent = True          # a repaint() of one's own may not say
        self.repaint()
        if had_input and self._frame_sent:
            # only a frame that wrote something starts the interval
            self._last_input_paint = self._last_paint

    # ---- resize -------------------------------------------------------------
    def _apply_resize(self, cols, rows):
        """Adopt a new terminal size: resize the buffer, let the view re-lay
        out (unless a modal is up — its page must not be rebuilt mid-dialog;
        the call is then deferred to the first present after it closes), and
        force every cell to be repainted."""
        if self._inline_on:
            rows = self._inline_size(cols, rows)
        if cols == self.cols and rows == self.rows:
            return
        self.cols, self.rows = cols, rows
        self.screen.resize(cols, rows)
        _widgets.layouts_changed()          # every layout container lays out again
        if self.on_resize:
            if self.overlay is None:
                self.on_resize(self)
            else:
                self._resize_deferred = True
        self.screen.mark_all_dirty()
        self._needs_paint = True

    def _replay_resize(self):
        """Run the ``on_resize`` a modal suppressed, now that none is up."""
        self._resize_deferred = False
        if self.on_resize:
            self.on_resize(self)
        self.screen.mark_all_dirty()
        self._needs_paint = True

    def _poll_resize(self):
        """Ask the terminal for its size and apply any change. Used to consume
        the SIGWINCH flag and as the idle-tick fallback for platforms/backends
        with no resize signal (msvcrt fallback, exotic terminals)."""
        self._resize_pending = False
        cols, rows = self.transport.size((self.cols, self.rows))
        self._apply_resize(cols, rows)

    def _install_resize_signal(self):
        """POSIX: arm SIGWINCH to raise ``_resize_pending``. The handler only
        flips a flag — the actual resize happens on the loop thread in
        ``_present_if_needed``. Returns what ``_restore_resize_signal`` needs,
        or None when signals are unavailable (Windows, non-main thread)."""
        self._winch_armed = False
        signal = sys.modules[__name__].signal     # loads on first use
        sig = getattr(signal, "SIGWINCH", None)
        if sig is None or not getattr(self.transport, "wants_sigwinch", True):
            return None

        def on_winch(signum, frame):
            self._resize_pending = True
            # the empty batch this wake-up returns is not a dead stdin
            self._winched = True
            if self.tick_interval is None or self.tick_interval > self.RESIZE_POLL:
                # the read is resumed after the signal, and no tick comes
                # soon: wake it so the resize is painted now
                self.transport.wake()

        try:
            token = (sig, signal.signal(sig, on_winch))
        except (ValueError, OSError):        # not the main thread / unsupported
            return None
        self._winch_armed = True             # the idle tick polls less often
        return token

    @staticmethod
    def _restore_resize_signal(token):
        if token is None:
            return
        sig, prev = token
        signal = sys.modules[__name__].signal
        signal.signal(sig, prev if prev is not None else signal.SIG_DFL)

    # ---- focus + input ------------------------------------------------------
    def move_focus(self, d):
        # The ring, not focus_list: identical to it when nothing on the page is
        # a container, and with one it also steps through that container's
        # visible children (see _focus_ring).
        ring = self._ring()
        if ring:
            self.focus_idx = (self.focus_idx + d) % len(ring)

    def _hit_test(self, x, y):
        """Topmost visible widget whose rect contains (x, y), or None. Hidden
        widgets are not drawn, so they must not answer clicks either."""
        for w in reversed(self.widgets):
            if getattr(w, "hidden", False):
                continue
            if w.x <= x < w.x + w.w and w.y <= y < w.y + w.h:
                return w
        return None

    # Max delay between two clicks (seconds) for them to count as a double-click.
    DOUBLE_CLICK_SECS = 0.4

    @staticmethod
    def _is_double_click(last, now, x, y, btn, w, threshold):
        """Pure decision: is this MOUSE_DOWN the second half of a double-click?

        ``last`` is the previous click record ``(t, x, y, btn, widget)`` or None.
        A double-click requires: a prior click exists, left button (btn == 0)
        both times, the same widget was hit (or, if no widget, the same cell),
        and the two presses fall within ``threshold`` seconds. Pure/stateless so
        it can be unit-tested headlessly.
        """
        if last is None:
            return False
        lt, lx, ly, lbtn, lw = last
        if btn != 0 or lbtn != 0:
            return False
        if now - lt > threshold:
            return False
        # Same target: prefer widget identity; fall back to exact cell.
        if w is not None or lw is not None:
            return w is lw and w is not None
        return (x, y) == (lx, ly)

    def _menubar_hit(self, x, y):
        """Return the menubar index whose label span contains column ``x`` on
        row 0, or None. Pure hit-math over the spans stored in ``self._menu_x``
        (``[(x0, x1), ...]``, x1 exclusive) — shared by dropdown click routing."""
        if y != 0 or not getattr(self, "_menu_x", None):
            return None
        for i, (x0, x1) in enumerate(self._menu_x):
            if x0 <= x < x1:
                return i
        return None

    @staticmethod
    def _menu_accel_match(items, ch):
        """Return the index of the first enabled, non-separator item whose
        accelerator (the ``&``-marked letter of its label) equals ``ch``
        (case-insensitive single char), or None. Pure — unit-testable."""
        if not ch or len(ch) != 1:
            return None
        want = ch.lower()
        for i, it in enumerate(items):
            if it.get("sep") or it.get("disabled"):
                continue
            hk = parse_hotkey(it.get("label", ""))[2]
            if hk == want:
                return i
        return None

    @staticmethod
    def _menu_item_at(items, x, y, box):
        """Return the index of the dropdown item under (x, y), or None.

        ``box`` is the dropdown rectangle ``(bx, by, bw, bh)`` (mirrors
        ``_menu_loop`` draw geometry: item ``i`` on row ``by + 1 + i``, spanning
        columns ``bx+1 .. bx+bw-2``). Separator / disabled rows return None. Pure
        so it can be unit-tested without the blocking loop."""
        bx, by, bw, bh = box
        if not (bx + 1 <= x <= bx + bw - 2):
            return None
        row = y - (by + 1)
        if not (0 <= row < len(items)):
            return None
        it = items[row]
        if it.get("sep") or it.get("disabled"):
            return None
        return row

    def _dispatch_mouse(self, key):
        kind, x, y = key[0], key[1], key[2]
        btn = key[3] if len(key) > 3 else None
        self.mouse_at = (x, y)
        mods = self.mouse_mods = getattr(key, "mods", 0) | self.mods
        # Any pointer activity at all dismisses a shown tooltip and restarts
        # the rest timer (the timestamp below). Idempotent, so the duplicate
        # call from _dispatch costs nothing.
        self._hide_tooltip()
        # Pointer motion with no button: remember where it is and stop. It
        # must never reach the click / drag / wheel paths below — no widget
        # callback, no focus change, no drag capture, no double-click seed.
        if kind == "MOUSE_MOVE":
            self._mouse = (x, y, time.monotonic())
            # Motion with no button while a drag is on, or after one was
            # cancelled with the button down: the release was never
            # reported (the Windows console reports none outside its
            # window). The drag ends and the press with it.
            if self._dnd is not None or self._dnd_dead:
                self.cancel_drag()
                self._lost_release(x, y)
            return
        # A drag between widgets (start_drag) owns the pointer until the
        # button is released: motion asks the widget under it, the release
        # drops. A report that names another button cancels: a second press
        # (POSIX), or motion and a release under another button (all the
        # Windows console tells of a second button).
        if self._dnd is not None:
            own = btn == self._drag_btn
            if kind == "MOUSE_DRAG":
                if own:
                    self._drag_over(x, y, mods)
                else:
                    self.cancel_drag()
                return
            if kind == "MOUSE_UP" and own:
                self._drag_drop(x, y, mods)
                return
            if kind == "MOUSE_UP" or kind == "MOUSE_DOWN":
                self.cancel_drag()
                if kind == "MOUSE_DOWN":
                    if not own:
                        return
                    # The drag's own button goes down again: its release
                    # was lost. This is a new press.
                    self._lost_release(x, y)
        elif self._dnd_dead:
            # A cancelled drag: the button is still down. Until it is up
            # nothing moves: its motion goes nowhere, the wheel scrolls
            # nothing and another button does nothing. The release below
            # ends the press as always.
            if kind == "MOUSE_DRAG" or kind.startswith("MOUSE_WHEEL"):
                return
            if kind == "MOUSE_DOWN":
                if btn != self._drag_btn:
                    return
                self._lost_release(x, y)    # the release was never reported
        # Menu-bar clicks (row 0) open the corresponding dropdown. Checked before
        # widget hit-test; the top-right size/theme indicator is inert (no span
        # matches there, so the click is simply ignored — no crash).
        if kind == "MOUSE_DOWN" and self._menu_x:
            mi = self._menubar_hit(x, y)
            if mi is not None:
                self._last_click = None   # menu open is not a double-click seed
                self._run_menubar(mi)
                return
        # A left press on an entry of the key bar (chrome "hotkeys") runs it.
        if (kind == "MOUSE_DOWN" and not btn and self.chrome == "hotkeys"
                and y == self.rows - 1 and self._hotkey_press(x)):
            self._last_click = None
            return
        # Motion-while-held goes to whoever holds the capture, never to a
        # fresh hit-test: the pointer is allowed to leave the widget mid-drag.
        if kind == "MOUSE_DRAG":
            w = self._drag
            if w is not None and not w.disabled:
                self._mouse_call(w, "on_drag", x - w.x, y - w.y)
                if self._dnd is not None:
                    self._drag_over(x, y, mods)     # on_drag started a drag
            return
        w = self._hit_test(x, y)
        if kind == "MOUSE_DOWN":
            if w and w.focusable and not w.disabled:
                self._focus_widget(w)
            if w:
                self._flash = ""
                self._drag = w if not w.disabled else None
                self._drag_btn = btn
                if btn == 2 and not w.disabled and self._context_menu(w, x, y):
                    self._last_click = None
                    self._drag = None
                    return
                if self._click_takes_btn(w):
                    self._mouse_call(w, "on_click", x - w.x, y - w.y, btn)
                else:
                    self._mouse_call(w, "on_click", x - w.x, y - w.y)
                if self._dnd is not None:
                    self._drag_over(x, y, mods)     # on_click started a drag
            # Double-click = activation. The single click above already fired
            # immediately (never delayed); a qualifying second click layers an
            # ENTER on top so Button/ListBox/Select/Table activate with no
            # per-widget changes.
            now = time.monotonic()
            if self._is_double_click(self._last_click, now, x, y, btn, w,
                                     self.DOUBLE_CLICK_SECS):
                if w and not getattr(w, "disabled", False):
                    w.on_key("ENTER", self)
                self._last_click = None   # no triple-click chains
            else:
                self._last_click = (now, x, y, btn, w)
        elif kind == "MOUSE_UP":
            # Release goes to the capture holder if there is one, so a widget
            # that saw the press always sees the matching release.
            target = self._drag or w
            self._drag = None
            self._dnd_dead = False
            if target is not None and not target.disabled:
                if getattr(target, "on_release", None):
                    self._mouse_call(target, "on_release", x - target.x, y - target.y)
        elif kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and w:
            d = -1 if kind == "MOUSE_WHEEL_UP" else 1
            if not w.disabled:
                if getattr(w, "on_wheel", None):
                    self._mouse_call(w, "on_wheel", d)

    #: Screen cell ``(x, y)`` of the last mouse event dispatched (any kind),
    #: or None: where the pointer was for a handler that is not given it
    #: (``on_wheel``).
    mouse_at = None

    #: Modifier bits of the mouse event being dispatched, with ``mods`` (the
    #: held keys, when they are reported) added: what a mouse hook that
    #: takes ``mods`` is given. For a hook that is not given it, such as one
    #: of a widget inside a container that passes the old arguments on.
    mouse_mods = 0

    #: Button of the press that ``_drag`` holds (0 left, 1 middle, 2 right).
    _drag_btn = 0

    # type(widget) -> (its on_click, whether that accepts a 4th (btn)
    # argument). The hook is kept with the answer: a class whose on_click
    # was replaced since is inspected again.
    _CLICK_SIG = {}
    # (type(widget), hook name) -> (the hook, whether it accepts a ``mods``
    # keyword), kept the same way.
    _MODS_SIG = {}

    @classmethod
    def _click_takes_btn(cls, w):
        """True when ``type(w).on_click`` can take ``(app, lx, ly, btn)``:
        a fifth positional parameter counting ``self`` (one that is not
        named ``mods``), or ``*args``. Inspected once per class and hook;
        the historical 3-argument signature is called exactly as before."""
        t = type(w)
        fn = getattr(t, "on_click", None)
        got = cls._CLICK_SIG.get(t)
        if got is not None and got[0] is fn:
            return got[1]
        if isinstance(fn, _FunctionType) and not hasattr(fn, "__wrapped__"):
            # a plain function: what inspect.signature reads, without
            # importing inspect on the first click
            code = fn.__code__
            names = code.co_varnames[:code.co_argcount]
            var_positional = bool(code.co_flags & 0x04)     # CO_VARARGS
        else:
            import inspect
            try:
                params = list(inspect.signature(t.on_click).parameters.values())
            except (TypeError, ValueError, AttributeError):
                params = []
            names = [p.name for p in params
                     if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            var_positional = any(p.kind == p.VAR_POSITIONAL for p in params)
        # self, app, lx, ly, btn
        got = bool(var_positional or (len(names) >= 5 and names[4] != "mods"))
        cls._CLICK_SIG[t] = (fn, got)
        return got

    @classmethod
    def _hook_takes_mods(cls, w, name):
        """True when the mouse hook ``type(w).<name>`` has a parameter named
        ``mods`` or takes ``**kwargs``. Inspected once per class and hook,
        and again when the class got another hook under that name."""
        t = type(w)
        sig = (t, name)
        fn = getattr(t, name, None)
        got = cls._MODS_SIG.get(sig)
        if got is not None and got[0] is fn:
            return got[1]
        got = False
        if isinstance(fn, _FunctionType) and not hasattr(fn, "__wrapped__"):
            code = fn.__code__
            n = code.co_argcount + code.co_kwonlyargcount
            got = ("mods" in code.co_varnames[:n]
                   or bool(code.co_flags & 0x08))           # CO_VARKEYWORDS
        elif fn is not None:
            import inspect
            try:
                params = list(inspect.signature(fn).parameters.values())
            except (TypeError, ValueError, AttributeError):
                params = []
            got = any(p.kind == p.VAR_KEYWORD
                      or (p.name == "mods" and p.kind != p.POSITIONAL_ONLY)
                      for p in params)
        cls._MODS_SIG[sig] = (fn, got)
        return got

    def _mouse_call(self, w, name, *args):
        """Call the mouse hook ``name`` of ``w`` with the app and ``args``.
        A hook that takes ``mods`` (see ``_hook_takes_mods``) is also given
        ``mods=mouse_mods``; every other hook is called as it always was.
        A container passes a press, a drag, a release or a wheel step on to
        its child through this, so the child's hook can take ``mods`` too."""
        if name == "on_wheel":
            head = (args[0], self) + args[1:]       # on_wheel(d, app)
        else:
            head = (self,) + args
        fn = getattr(w, name)
        # A hook set on the instance is not the one that was inspected.
        if self._hook_takes_mods(w, name) and name not in getattr(w, "__dict__", ()):
            return fn(*head, mods=self.mouse_mods)
        return fn(*head)

    # ---- drag and drop between widgets ---------------------------------------
    #: Seconds between two questions to the widget under a drag whose
    #: pointer rests: a terminal sends nothing then, and a target may act on
    #: time (``Desk`` raises a window whose taskbar entry is hovered).
    DRAG_PULSE = 0.1

    @property
    def drag(self):
        """The drag between widgets that is under way, or None. It has
        ``payload``, ``label`` and ``source`` as ``start_drag`` got them,
        ``target`` (the widget under the pointer that was asked last, or
        None), ``effect`` (what its ``drop_accepts`` answered; None is no
        drop there), ``x``, ``y`` (the pointer's screen cell) and ``mods``."""
        return self._dnd

    def start_drag(self, payload, *, label="", source=None):
        """Turn the press a widget is handling into a drag of ``payload``.

        For a widget's ``on_drag`` (or ``on_click``): it works only while a
        mouse button is down on a widget. It returns False otherwise, while
        another drag is under way, and while a modal dialog, a menu or a
        blocking overlay is up. ``payload`` is any object, handed on as it
        is. ``label`` is drawn next to the pointer. ``source`` is what
        ``app.drag.source`` reads; it defaults to the widget that has the
        press.

        From then until the drag ends:

        * the widget that has the press gets no ``on_drag``.
        * every motion report, and every ``DRAG_PULSE`` seconds while the
          pointer rests, the innermost widget under the pointer that has
          ``drop_accepts`` or ``on_drop`` is asked:
          ``drop_accepts(payload, lx, ly, mods)``. It returns None for "no
          drop here" or any other value, the effect, and may show where the
          drop would go. A widget with ``on_drop`` and no ``drop_accepts``
          takes everything (the effect is True). Containers are entered
          through their ``child_at(lx, ly)``.
        * when the pointer leaves that widget, and when the drag ends, its
          optional ``drop_leave(app)`` is called: the place to take the
          highlight back.
        * the release asks the widget under the pointer once more. When
          that answer is not None, its ``on_drop(payload, lx, ly, mods,
          app)`` is called, with the cell of that answer: a drop goes to
          the widget that was asked last and to nothing else.
        * Escape, another mouse button, a modal dialog, a blocking overlay,
          the loss of the terminal's focus, pointer motion with no button
          (a release that was not reported) and a source or a pressed
          widget that left the page cancel the drag (``cancel_drag``).
        * at the end, whatever it is, the source's optional
          ``drag_ended(app, dropped)`` is called, once per drag: ``dropped``
          is True when a widget took the drop (its ``on_drop`` is called
          next), False for every other end.

        The widget that has the press gets its ``on_release`` when the
        release is reported to the app. A dialog that opened meanwhile takes
        the release, and a container may have let go of its child before:
        clean up in ``drag_ended``, not in ``on_release``.

        ``lx``, ``ly`` are cells inside the asked widget. ``mods`` are the
        modifier bits of the mouse report, with ``mods`` of the app added.
        A terminal may keep Shift+drag for its own selection, so a drag
        should not need a modifier to work. An exception out of a drop hook
        ends the drag first and is then raised as any other."""
        if (self._drag is None or self._dnd is not None or self._dnd_dead
                or self._drag_barred()):
            return False
        at = self.mouse_at or (0, 0)
        d = self._dnd = _DragState(payload, str(label or ""),
                                   self._drag if source is None else source,
                                   at[0], at[1])
        d.mods = self.mouse_mods
        src = d.source
        d.on_page = (src is not self._drag and isinstance(src, _widgets.Widget)
                     and self._on_page(src))
        self._dnd_timer = self.call_every(self.DRAG_PULSE, self._drag_pulse)
        self.invalidate()
        return True

    def cancel_drag(self):
        """End the drag between widgets without a drop. True when there was
        one. The target's ``drop_leave`` and the source's ``drag_ended(app,
        False)`` are called. The widget that has the press gets no more
        ``on_drag`` for this press, and nothing else moves until the button
        is up."""
        d = self._dnd
        if d is None:
            return False
        self._dnd_dead = self._drag is not None
        self._drag_end(d, False)
        return True

    def _drag_end(self, d, dropped):
        """Take the drag ``d`` down: no state, no timer, the target told
        (``drop_leave``), then the source (``drag_ended``)."""
        self._dnd = None
        timer, self._dnd_timer = self._dnd_timer, None
        if timer is not None:
            timer.cancel()
        target, d.target, d.effect = d.target, None, None
        self.invalidate()
        try:
            self._drop_leave(target)
        finally:
            self._drag_told(d, dropped)

    def _drop_leave(self, w):
        hook = getattr(w, "drop_leave", None) if w is not None else None
        if hook is not None:
            hook(self)

    def _drag_told(self, d, dropped):
        """The source of the drag ``d`` learns that it is over."""
        hook = getattr(d.source, "drag_ended", None)
        if hook is not None:
            hook(self, dropped)

    def _lost_release(self, x, y):
        """The press is over though no release was reported for it: the
        widget that has it gets its ``on_release`` at ``(x, y)``."""
        holder, self._drag = self._drag, None
        self._dnd_dead = False
        if (holder is not None and not holder.disabled
                and getattr(holder, "on_release", None)):
            self._mouse_call(holder, "on_release", x - holder.x, y - holder.y)

    def _drag_pulse(self):
        d = self._dnd
        if d is not None:
            self._drag_over(d.x, d.y, d.mods)

    def _drag_barred(self):
        """True while no drag between widgets may run: a modal dialog or a
        menu is up, or a blocking overlay (a progress dialog)."""
        if self.overlay is not None:
            return True
        blk = self._blockers
        return bool(blk and blk[-1].blocks(self))

    def _on_page(self, w):
        """True while the widget ``w`` is one the app shows: added to the
        app, or a child (``children()``) of one that is, and not hidden."""
        if getattr(w, "hidden", False):
            return False
        kids_of = self._children_of
        seen = set()
        stack = list(self.widgets)
        while stack:
            node = stack.pop()
            if node is w:
                return True
            if id(node) in seen or getattr(node, "hidden", False):
                continue
            seen.add(id(node))
            stack.extend(kids_of(node))
        return False

    def _drag_stale(self):
        """True when the drag cannot go on: a dialog or a blocking overlay
        is up, or the widget that has the press is no longer on the page
        (removed, hidden), or the source is not: one that was found among
        the children of the page's widgets when the drag began and is not
        any more (hidden, taken out of its container, in a window that was
        closed). A source a container does not list as a child is the
        container's to watch (``Desk`` cancels the drag of a window it
        closes)."""
        if self._drag_barred():
            return True
        w = self._drag
        if w is None or getattr(w, "hidden", False):
            return True
        for top in self.widgets:
            if top is w:
                break
        else:
            return True
        d = self._dnd
        if d is not None and d.on_page:
            return not self._on_page(d.source)
        return False

    def _drop_target(self, x, y):
        """``(widget, lx, ly)``: the innermost widget under the screen cell
        that has ``drop_accepts`` or ``on_drop``, and the cell inside it;
        ``(None, 0, 0)`` when there is none. Containers are entered through
        ``child_at``, but not on a frame of their own that clips the
        children (``_on_frame(lx, ly)``, a ``ScrollView``); a disabled or
        hidden widget ends the search."""
        w = self._hit_test(x, y)
        found = (None, 0, 0)
        if w is None:
            return found
        lx, ly = x - w.x, y - w.y
        for _depth in range(32):
            if getattr(w, "disabled", False) or getattr(w, "hidden", False):
                break
            if (getattr(w, "drop_accepts", None) is not None
                    or getattr(w, "on_drop", None) is not None):
                found = (w, lx, ly)
            child_at = getattr(w, "child_at", None)
            if child_at is None:
                break
            on_frame = getattr(w, "_on_frame", None)
            if on_frame is not None and on_frame(lx, ly):
                break
            ch = child_at(lx, ly)
            if ch is None:
                break
            to_child = getattr(w, "_to_child", None)
            if to_child is not None:
                lx, ly = to_child(ch, lx, ly)
            else:
                lx, ly = w.x + lx - ch.x, w.y + ly - ch.y
            w = ch
        return found

    def _drag_over(self, x, y, mods):
        """The pointer of a drag is at ``(x, y)``: ask the widget there.
        Returns ``(widget, lx, ly)`` of it (the widget is None when the drag
        was cancelled or nothing there takes drops). An exception out of a
        hook cancels the drag and goes on up."""
        d = self._dnd
        if d is None:
            return None, 0, 0
        if self._drag_stale():
            self.cancel_drag()
            return None, 0, 0
        moved = (x, y) != (d.x, d.y)
        d.x, d.y, d.mods = x, y, mods
        w, lx, ly = self._drop_target(x, y)
        old = d.target
        try:
            if old is not None and old is not w:
                d.target = d.effect = None
                self._drop_leave(old)
                if self._dnd is not d:
                    return None, 0, 0
            effect = None
            if w is not None:
                d.target = w            # told to leave, whatever comes of the question
                ask = getattr(w, "drop_accepts", None)
                effect = True if ask is None else ask(d.payload, lx, ly, mods)
                if self._dnd is not d:          # the hook ended the drag
                    return None, 0, 0
        except BaseException:
            if self._dnd is d:
                self.cancel_drag()
            raise
        if moved or w is not old or effect != d.effect:
            self.invalidate()
        d.target, d.effect = w, effect
        return w, lx, ly

    def _drag_drop(self, x, y, mods):
        """The button of a drag went up at ``(x, y)``. The widget there is
        asked once more; what it answers now is what is dropped on."""
        try:
            w, lx, ly = self._drag_over(x, y, mods)
        except BaseException:
            self._lost_release(x, y)            # the button is up all the same
            raise
        d = self._dnd
        if d is None:                           # the question ended the drag
            self._lost_release(x, y)
            return
        drop = None
        if w is not None and d.effect is not None:
            drop = getattr(w, "on_drop", None)
        # The drag is over before anybody is told: on_drop may open a
        # dialog. The highlight (drop_leave) stays until it returns.
        self._dnd = None
        timer, self._dnd_timer = self._dnd_timer, None
        if timer is not None:
            timer.cancel()
        d.target = d.effect = None
        self.invalidate()
        try:
            try:
                self._drag_told(d, drop is not None)
            finally:
                self._lost_release(x, y)        # the holder's on_release
            if drop is not None:
                drop(d.payload, lx, ly, mods, self)
        finally:
            self._drop_leave(w)

    def _draw_drag(self, scr):
        """The label of the drag, one row next to the pointer: below and to
        the right, or above when the pointer is on the last row. It is
        drawn in the colours of a tooltip, in the tooltip's border colour
        while the widget under the pointer takes no drop."""
        d = self._dnd
        if d is None or not d.label:
            return
        text = " %s " % d.label
        w = min(display_width(text), scr.cols)
        if w < 1:
            return
        bx = max(0, min(d.x + 1, scr.cols - w))
        by = d.y + 1 if d.y + 1 < scr.rows else d.y - 1
        if not 0 <= by < scr.rows:
            return
        pal = self.palette
        fg = _part(pal, "tooltip", "fg" if d.effect is not None else "border")
        scr.text(bx, by, text, fg, _part(pal, "tooltip", "bg"), 0, clip=w, ellipsis=True)

    # ---- the key bar (chrome "hotkeys") --------------------------------------
    #: Text at the right end of the key bar (``chrome = "hotkeys"``), or a
    #: ``callable(app)`` that returns it for every frame; None draws none.
    #: The entries of the bar end before it.
    hotkeys_status = None

    def _hotkey_bar(self):
        """The ``HotkeyBar`` of this frame, from ``hotkeys`` (a bar is used
        as it is, with ``hotkeys_status`` when that is set)."""
        from .dialogs import HotkeyBar
        bar = self.hotkeys
        if not isinstance(bar, HotkeyBar):
            if bar and any(isinstance(e, str) for e in bar):
                bar = HotkeyBar.from_actions(self, bar)     # action ids
            else:
                bar = HotkeyBar(0, bar)
        # The status: the hint of a keyboard mode the focused widget is in
        # (mode_hint), else hotkeys_status. A bar the app was handed gets
        # back the status it had once neither is there.
        status = self._mode_hint()
        if not status:
            status = self.hotkeys_status
            if callable(status):
                status = status(self)
        kept = self._bar_status
        if kept is not None and (kept[0] is not bar or bar.status != kept[1]):
            kept = self._bar_status = None      # another bar, or one set by hand since
        if status is None or status == "":
            if kept is not None:
                bar.status = kept[2]
                self._bar_status = None
        else:
            status = str(status)
            self._bar_status = (bar, status, bar.status if kept is None else kept[2])
            bar.status = status
        return bar

    # (bar, the status this app gave it, the status it had before): see
    # _hotkey_bar.
    _bar_status = None

    def _mode_hint(self):
        """The ``mode_hint`` of the focused widget or of the nearest parent
        that has one: the text a widget shows while a keyboard mode of its
        own is on (``Desk`` while a window is placed with the keys), "" or
        None otherwise. The key bar draws it in the status place, where a
        ``status_hint`` has no row."""
        w = self.focused()
        if w is None:
            return None
        for node in self._path_for(w):
            hint = getattr(node, "mode_hint", None)
            if hint:
                return hint
        return None

    def _mode_key(self, key):
        """Offer ``key`` to the widget on the focus path that is in a
        keyboard mode of its own (a truthy ``mode_hint``): its
        ``mode_key(key, app)``, True when it took the key."""
        if key in ("EOF", "FOCUS_IN", "FOCUS_OUT"):
            return False
        w = self.focused()
        if w is None:
            return False
        for node in self._path_for(w):
            if getattr(node, "mode_hint", None):
                take = getattr(node, "mode_key", None)
                return bool(take is not None and take(key, self))
        return False

    def _hotkey_press(self, x):
        """A left press on column ``x`` of the key bar. An entry made from
        an action id runs that action (``run_action``); a ``(key, label)``
        entry is dispatched as a key when its key text names one (see
        ``_hotkey_name``). True when the press was on an entry, whatever
        came of it."""
        bar = self._hotkey_bar()
        cols = self.cols
        hit = None
        for i, (x0, x1, key, _label) in enumerate(bar.spans(cols)):
            if x0 <= x < x1:
                hit = (i, key)
                break
        if hit is None:
            return False
        i, key = hit
        ids = bar.action_ids
        aid = ids[i] if i < len(ids) else None
        if aid is not None:
            self.run_action(aid)
            return True
        name = self._hotkey_name(key)
        if name is not None:
            self._dispatch_unrecorded(name)     # a macro holds the press
        return True

    #: Short forms a hand-written key bar uses for a key, besides the texts
    #: ``key_text`` makes.
    _HOTKEY_ALIASES = {"ESC": "ESCAPE", "DEL": "DELETE", "INS": "INSERT"}
    _hotkey_bases = None        # the key names without a modifier, built once

    @classmethod
    def _hotkey_base_names(cls):
        """The names of the keys that have one, without modifiers: what
        the decoders of both backends report (arrows, the edit block, F1 to
        F12, Enter, Tab, Escape, Backspace, the numeric pad)."""
        got = cls._hotkey_bases
        if got is None:
            from . import keynames
            got = set(keynames.KEYPAD_KEYS)
            got.update(n for n in keynames.CONTROL_KEYS.values() if "_" not in n)
            for table in ("_CSI", "_TILDE", "_SS3"):
                got.update(getattr(keyboard, table, {}).values())
            got.update(n for n in getattr(keyboard_win, "_VK", {}).values() if "_" not in n)
            got.add("BACKTAB")
            got.difference_update(("FOCUS_IN", "FOCUS_OUT"))
            cls._hotkey_bases = got = frozenset(got)
        return got

    @classmethod
    def _hotkey_name(cls, text):
        """The key name a key bar entry's key text stands for, or None when
        it names no key a press can send.

        Read back are the texts ``key_text`` makes (``"Ctrl+K"`` ->
        ``"CTRL_K"``, ``"Shift+F6"``, ``"Backtab"``, ``"Ctrl+\\"``,
        ``"NumEnter"``), the key names themselves (``"F5"``, ``"CTRL_K"``),
        the caret form of a control key (``"^O"`` -> ``"CTRL_O"``) and the
        short forms ``Esc``, ``Del`` and ``Ins``. Only names the keyboard
        backends report come out: a word that merely looks like a key name
        (``"QUIT"``, ``"F99"``) gives None. None too for a chord
        (``"Ctrl+K Ctrl+S"``) and for a single character, the space
        included: a press never types text, and a bar that numbers its
        entries ``1`` to ``10`` means F1 to F10."""
        text = str(text).strip()
        if not text or " " in text:
            return None
        if len(text) == 2 and text[0] == "^":
            from .keynames import control_key
            o = ord(text[1].upper()) - 64
            return control_key(o) if 0 < o < 32 else None
        held = set()
        rest = text
        while True:
            for mod in ("CTRL", "ALT", "SHIFT"):
                n = len(mod) + 1
                if (len(rest) > n and rest[:n - 1].upper() == mod and rest[n - 1] in "+_"
                        and mod not in held):
                    held.add(mod)
                    rest = rest[n:]
                    break
            else:
                break
        ctrl, alt, shift = "CTRL" in held, "ALT" in held, "SHIFT" in held
        base = None
        for name, shown in _actions._NAME_TEXT.items():
            if rest == shown or rest == name:
                base = name
        if base == "BACKSLASH":
            # only Ctrl+\ has a name of its own
            return keyboard.CTRL_BACKSLASH if (ctrl and not alt and not shift) else None
        if base is None:
            up = rest.upper()
            up = cls._HOTKEY_ALIASES.get(up, up)
            if up in cls._hotkey_base_names():
                base = up
        if base is not None:
            return _key_modified(base, ctrl, alt, shift)
        if len(rest) != 1 or not rest.isprintable() or rest.isspace():
            return None
        # A character: a key name only with Ctrl or Alt in front of it.
        if ctrl and (rest.isalpha() or rest.isdigit()):
            return _key_modified(rest.upper(), True, alt, shift)
        if alt and not ctrl and not shift:
            return "ALT_" + rest
        return None

    def _context_menu(self, w, x, y):
        """Right-click on ``w``: ``w.context_menu(app, lx, ly)`` returning a
        non-empty list opens it as a ``popup_list`` at the pointer and runs
        the pick. Items are menu-style dicts (``label``, ``action``),
        ``(label, callable)`` pairs or plain strings. Returns True when a
        menu was shown (the click is then consumed)."""
        hook = getattr(w, "context_menu", None)
        if not callable(hook):
            return False
        items = hook(self, x - w.x, y - w.y)
        if not items:
            return False
        items = self.menu_items(items)
        labels, actions = [], []
        for it in items:
            if isinstance(it, dict):
                labels.append(parse_hotkey(str(it.get("label", "")))[0])
                actions.append(it.get("action") or it.get("callable"))
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                labels.append(str(it[0])); actions.append(it[1])
            else:
                labels.append(str(it)); actions.append(None)
        idx = self.popup_list(x, y, None, labels)
        if idx is not None and callable(actions[idx]):
            actions[idx](self)
        return True

    def _widget_hotkey_match(self, ch):
        """Return the first enabled, non-hidden widget whose ``.hotkey`` equals
        ``ch`` (case-insensitive), or None. Only widgets that store ``.hotkey``
        (e.g. Button) participate; disabled or ``hidden`` widgets are skipped so
        ALT+letter never activates an inert control."""
        if not ch:
            return None
        want = ch.lower()
        for w in self.widgets:
            hk = getattr(w, "hotkey", None)
            if not hk or hk.lower() != want:
                continue
            if getattr(w, "disabled", False) or getattr(w, "hidden", False):
                continue
            return w
        return None

    def _dispatch(self, key):
        # The held modifier keys changed: the only event that is a 2-tuple.
        # It is taken out here, ahead of everything that reads an event as a
        # key name or as a mouse tuple.
        if isinstance(key, tuple) and key[0] == "MODS":
            self._set_mods(key[1])
            return
        if self._devon and not self._dev_busy:
            return self._devtools_dispatch(key)
        # Every event — key, mouse or resize — hides a shown tooltip first.
        self._hide_tooltip()
        if self._macro_rec is not None:
            self._note_event(key)
        # Escape ends a drag between widgets, and does nothing else. So does
        # the loss of the terminal's focus (the release may never arrive);
        # that report goes on.
        if self._dnd is not None and (key == "ESCAPE" or key == "FOCUS_OUT"):
            self.cancel_drag()
            if key == "ESCAPE":
                return
        # The keymap follows the legacy attributes: a changed one (or a
        # changed registry / override, which reset _keys_sig) rebuilds the
        # dispatch tables before this key is looked up.
        if (self.quit_key, self.copy_key, self.menu_key, self.tooltip_key,
                self.macro_record_key, self.macro_play_key, self.shortcuts,
                self.SHORTCUTS) != self._keys_sig:
            self._keys_sync()
        # Order (unchanged since before the action tables): global actions
        # below priority 20 (the macro keys), RESIZE / PASTE / mouse,
        # key_capture, EOF, focus reports, SHIFT_TAB -> BACKTAB, a pending
        # chord, global actions 20..59 (quit, copy, menu, shortcuts,
        # palette), ALT_x accelerators, global actions from 60 (Tab /
        # Shift+Tab), ESCAPE -> on_escape, the focused widget's key_capture
        # and on_key, its parents' actions, the fallback actions (help,
        # arrows).
        acts = self._g_pre
        if acts and key is not None:
            acts = acts.get(key)
            if acts is not None:
                for a in acts:
                    en = a.enabled
                    if en is not None and not en(self, self):
                        continue
                    if a.handler(self, self) is not False:
                        return
        blk = self._blockers
        if blk and key != self.quit_key:
            top = blk[-1]
            if isinstance(key, str):
                if (key not in ("EOF", "FOCUS_IN", "FOCUS_OUT") and top.blocks(self)):
                    if not top.on_key(key, self) and "_" in key:
                        plain = self._plain_key(key)
                        while plain is not None and not top.on_key(plain, self):
                            plain = self._plain_key(plain)
                    return
            elif key[0] == "PASTE" and top.blocks(self):
                return
        # A widget in a keyboard mode of its own (mode_hint: a Desk whose
        # window is placed with the keys) gets the key before the app's own
        # keys and before key_capture.
        if key.__class__ is str and self._mode_key(key):
            return
        if isinstance(key, tuple):
            if key[0] == "RESIZE":
                # Windows console backend's WINDOW_BUFFER_SIZE_EVENT; same
                # handling as the POSIX SIGWINCH flag path.
                self._apply_resize(key[1], key[2])
                return
            if key[0] == "PASTE":
                self._dispatch_paste(key[1])
                return
            if self.mouse_capture is not None:
                key = self.mouse_capture(self, key)
                if key is None:
                    return
            self._dispatch_mouse(key)
            return
        if (self.key_capture is not None
                and key not in ("EOF", "FOCUS_IN", "FOCUS_OUT")):
            key = self.key_capture(self, key)
            if key is None:
                return
        if key == "EOF":
            self.quit(); return
        if key in ("FOCUS_IN", "FOCUS_OUT"):
            self._set_focus_state(key == "FOCUS_IN")
            return
        if key == "SHIFT_TAB":
            key = "BACKTAB"
        if self._chord:
            self._dispatch_chord(key)
            return
        acts = self._g_main.get(key)
        if acts is not None:
            for a in acts:
                en = a.enabled
                if en is not None and not en(self, self):
                    continue
                if a.handler(self, self) is not False:
                    return
        if isinstance(key, str) and key.startswith("ALT_"):
            ch = key[4:]
            # Menubar labels take precedence.
            menus = self.menus()
            if menus:
                for i, (label, _) in enumerate(menus):
                    _, _, hk = parse_hotkey(label)
                    if hk == ch:
                        self._run_menubar(i); return
            # Then any focusable, enabled, visible widget with a matching hotkey
            # (e.g. Button "&Save"). Bare letters must NOT do this (would break
            # TextInput typing) — only the ALT_ form reaches here.
            w = self._widget_hotkey_match(ch)
            if w is not None:
                self._focus_widget(w)
                w.on_key("ENTER", self)
                return
        acts = self._g_post.get(key)
        if acts is not None:
            for a in acts:
                en = a.enabled
                if en is not None and not en(self, self):
                    continue
                if a.handler(self, self) is not False:
                    return
        if key == "ESCAPE":
            if self.on_escape and self.on_escape(self): return
        self._flash = ""
        w = self.focused()
        if w:
            capture = getattr(w, "key_capture", None)
            if capture is not None:
                key = capture(w, key, self)
                if key is None:
                    return
            if w.on_key(key, self):
                return
            # Key bubbling: the parents of the focused widget get the key
            # for their own actions (never their on_key, which forwards to
            # the children), innermost first.
            # (What ``parent.run_key_action(key, self)`` does, from the
            # tables kept with the focus path.)
            kept = self._path_kept
            if (kept is None or kept[0] is not w or kept[1] != _widgets._writes
                    or kept[2] != len(self.widgets)):
                kept = self._path_keep(w)
            for parent, table in kept[4]:
                acts = table.get(key)
                if acts is not None:
                    for a in acts:
                        en = a.enabled
                        if en is not None and not en(parent, self):
                            continue
                        if a.handler(parent, self) is not False:
                            return
        # The fallbacks, checked *after* the focused widget had its say: the
        # help key (tooltip_key, F1) and "?" — which reaches here only when
        # the widget did not consume it (text inputs do), so it is a safe
        # help key where F1 is eaten by the terminal — and the arrows, which
        # move the focus.
        acts = self._fb.get(key)
        if acts is not None:
            for a in acts:
                en = a.enabled
                if en is not None and not en(self, self):
                    continue
                if a.handler(self, self) is not False:
                    return
        # Nothing took a numeric-pad name (key_reports "keypad") or a name
        # only the kitty protocol tells apart (key_reports "kitty"): it is
        # the key it stands for, KP_PLUS a "+" and SHIFT_ENTER an ENTER.
        if key.__class__ is str and "_" in key:
            plain = self._plain_key(key)
            if plain is not None:
                self._dispatch_unrecorded(plain)    # a macro holds the key itself

    def _plain_key(self, key):
        """The key an unconsumed key name stands for, or None when it
        stands for itself. A numeric-pad name is the key of the main block
        (``keynames.keypad_fallback``: ``KP_PLUS`` a ``+``, ``CTRL_KP_ENTER``
        a ``CTRL_ENTER``). With "kitty" in ``key_reports``, Enter and Tab
        with Ctrl or Shift are what a terminal sends for them without the
        protocol (``_KITTY_PLAIN``: ``SHIFT_ENTER`` and ``CTRL_ENTER`` an
        ``ENTER``, ``CTRL_TAB`` a ``TAB``), so turning the protocol on
        does not take Shift+Enter away from a widget that knows only
        Enter."""
        if "KP_" in key:
            plain = _keypad_fallback(key)
            if plain is not None:
                return plain
        plain = _KITTY_PLAIN.get(key)
        if plain is not None and "kitty" in self._key_report_names():
            return plain
        return None

    def _dispatch_unrecorded(self, key):
        """``_dispatch(key)`` for a key that stands for an event a macro
        being recorded already holds (a numeric-pad name, a press on the key
        bar): it is not recorded a second time."""
        rec, self._macro_rec = self._macro_rec, None
        try:
            self._dispatch(key)
        finally:
            if self._macro_rec is None:
                self._macro_rec = rec

    def _set_mods(self, bits):
        """A ``("MODS", bits)`` event: keep ``mods``, ask for a frame, and
        ask the widget under a drag again (it is given the modifiers)."""
        bits = int(bits)
        if bits == self.mods:
            return
        self.mods = bits
        self.invalidate()
        d = self._dnd
        if d is not None:
            self._drag_over(d.x, d.y, bits)

    def _dispatch_paste(self, text):
        """A bracketed paste: the focused widget's ``on_paste(text, app)``
        when it has one and returns truthy; otherwise each character goes
        through ``on_key`` as typed, newlines as ENTER, tabs as TAB, other
        control characters skipped."""
        self._flash = ""
        w = self.focused()
        if w is None:
            return
        handler = getattr(w, "on_paste", None)
        if callable(handler) and handler(text, self):
            return
        for ch in text:
            if ch == "\n":
                w.on_key("ENTER", self)
            elif ch == "\t":
                w.on_key("TAB", self)
            elif ord(ch) >= 0x20 and ch != "\x7f":
                w.on_key(ch, self)

    def _set_focus_state(self, has):
        """Terminal focus report: update ``has_focus`` and call the
        ``on_focus(app, bool)`` hook on a change."""
        has = bool(has)
        if has == self.has_focus:
            return
        self.has_focus = has
        if self.on_focus:
            self.on_focus(self, has)
        self.invalidate()

    def on_tick(self):
        pass

    def _pump(self):
        """One loop step's input: pump a batch, run ``on_tick``, and on an
        idle tick poll the terminal size (the fallback for hosts that send no
        resize signal). The batch is queued on ``_pending`` and also
        returned; ``_had_input`` records whether there was any, for the
        frame-rate cap.

        An empty batch that came back in well under ``tick_interval`` means
        the pump did not block — the stdin behind it has hit EOF. After
        ``EOF_EMPTY_BATCHES`` of those in a row ``_stdin_gone`` is set and
        the app quits (a modal returns None), instead of busy-looping."""
        t0 = time.monotonic()
        if self._readers or self._readers_synced is not None:
            self._sync_readers()
        timeout = self._read_timeout()
        self._last_timeout = timeout
        return self._ingest(self.transport.read_events(timeout), t0)

    def _ingest(self, events, t0):
        """Everything one loop pass does with the batch ``_pump`` read, in
        this order: run ``post()``ed work, ``on_tick``, tooltip and toast
        timers, then queue the batch (or, for an empty one, EOF accounting
        and the resize poll). Dispatch and the paint follow in the caller.
        ``t0`` is when the read started. Callbacks of ``add_reader``
        descriptors the read found ready run first of all, then the
        ``call_later`` / ``call_every`` timers that are due."""
        readers = self._ran_readers = self._run_readers()
        if self._timers and self._run_timers():
            readers = self._ran_readers = True
        if readers:
            self._reader_frame = True
        ran = self._ran_posted = self._run_posted()
        if self._graphics_asked and self.transport.attributes() is not None:
            # The answer graphics_protocol() asked for: it ended the read
            # early, and what shows a picture is drawn again.
            self._graphics_asked = False
            self.invalidate()
            ran = True
        # A handler that ran may have changed anything: idle_repaint="auto"
        # composes after it, unless it returned False.
        self._ticked = (self.on_tick() is not False
                        and getattr(self.on_tick, "__func__", None) is not App.on_tick)
        self._tick_tooltip()
        self._tick_toasts()
        self._tick_fps()
        if self._anims:
            self._tick_anims()
        self._tick_animating()
        self._tick_caret(bool(events))
        if events:
            self._eof_hits = 0
            self._had_input = True
            self._backlog = len(events) >= getattr(keyboard, "PUMP_MAX", 64)
            if self.coalesce_resize and len(events) > 1:
                events = _last_resize_only(events)
            self._pending.extend(events)
            self._move_only = all(isinstance(e, tuple) and e[0] == "MOUSE_MOVE"
                                  for e in events)
        else:
            self._move_only = False
            self._backlog = False
            timeout = getattr(self, "_last_timeout", self.tick_interval)
            if ran or readers or self._winched:
                # post() / inject() / a reader fd / a resize signal woke the
                # read early: not a dead stdin.
                self._winched = False
                self._eof_hits = 0
            elif timeout is None:
                # A read without a timeout returns empty when it was woken
                # or stdin is gone. A resize signal or quit() explain it.
                if (self._resize_pending or not self._running
                        or time.monotonic() - t0 >= self.EOF_BLOCKING_INSTANT):
                    self._eof_hits = 0
                else:
                    self._eof_hits += 1
                    if self._eof_hits >= self.EOF_BLOCKING_BATCHES:
                        self._stdin_gone = True
                        self.quit()
            elif 0 < timeout < self.EOF_MIN_TIMEOUT:
                pass                # too short a wait to tell (EOF_MIN_TIMEOUT)
            elif time.monotonic() - t0 < timeout / 4:
                self._eof_hits += 1
                if self._eof_hits >= self.EOF_EMPTY_BATCHES:
                    self._stdin_gone = True
                    self.quit()
            else:
                self._eof_hits = 0
            if (self._winch_armed or self.tick_interval is None) and self.RESIZE_POLL > 0:
                # POSIX with SIGWINCH installed: the signal reports a
                # resize, the poll is only a safety net. tick_interval=None:
                # where nothing reports a resize the loop wakes for the
                # poll every RESIZE_POLL seconds (_tickless_due), elsewhere
                # it polls on passes that happen anyway.
                now = time.monotonic()
                if 0 <= now - self._size_polled < self.RESIZE_POLL:
                    return events
                self._size_polled = now
            self._poll_resize()
        return events

    #: A batch that holds several ``("RESIZE", cols, rows, None)`` events (a
    #: window dragged on Windows sends one per console record) keeps only the
    #: last one, where it stood; the other events keep their order. False
    #: applies every one, as before.
    coalesce_resize = True

    #: Seconds between two idle-tick size polls while a resize signal is
    #: installed (POSIX ``SIGWINCH``); 0 polls on every idle tick, as
    #: before. Without the signal (Windows, a transport that does not want
    #: it, a loop off the main thread) every idle tick polls.
    RESIZE_POLL = 1.0
    _winch_armed = False
    _winched = False             # SIGWINCH since the last empty batch
    _size_polled = 0.0

    # ---- suspend / external programs / workers -----------------------------
    def suspend(self):
        """Hand the terminal back for a while::

            with app.suspend():
                subprocess.call([os.environ.get("EDITOR", "vi"), path])

        Raw mode, mouse reporting and the rest are switched off on the way
        in (exactly as when the app quits) and on again on the way out, even
        if the body raises; the screen is then repainted in full and a
        terminal resize that happened meanwhile is picked up. Outside
        ``run()`` there is nothing to hand back and the body just runs."""
        return _Suspend(self)

    def _resume(self):
        """Take the terminal again after ``suspend()``."""
        self._enter_terminal()
        self._terminal_blank()
        self._poll_resize()
        self._needs_paint = True

    def _terminal_blank(self):
        """The terminal shows nothing this app drew (the alternate screen
        was just entered): the next frame paints every cell and shows the
        cursor again."""
        scr = self.screen
        scr._prev = None                 # whatever is on the terminal is gone
        scr.mark_all_dirty()
        scr._cursor_shown, scr._cursor_at = False, None
        scr._shape_sent = None           # the terminal's own shape again

    def run_external(self, argv, **kwargs):
        """Run a program with the terminal handed over (``suspend()``) and
        return its exit code. ``kwargs`` go to ``subprocess.call``."""
        import subprocess
        with self.suspend():
            return subprocess.call(argv, **kwargs)

    def run_worker(self, fn, *args, on_done=None, on_error=None,
                   on_progress=None, **kwargs):
        """Run ``fn(worker, *args, **kwargs)`` in a background thread and
        bring the outcome back to the loop thread::

            def load(worker, path):
                for i, row in enumerate(read(path)):
                    if worker.cancelled:
                        return None
                    worker.progress(i)
                return rows

            w = app.run_worker(load, path, on_done=show, on_progress=tick)

        ``on_done(result, app)``, ``on_error(exception, app)`` and
        ``on_progress(value, app)`` run on the loop thread (through
        ``post``), so they may touch widgets. Without ``on_error`` a failure
        is flashed on the status bar and kept in ``worker.error``. A worker
        cancelled with ``worker.cancel()`` reports nothing. Returns the
        ``Worker``."""
        worker = Worker(self, on_progress)

        def body():
            try:
                result = fn(worker, *args, **kwargs)
            except Exception as e:  # noqa: BLE001 — reported, not swallowed
                worker.error, worker.done = e, True
                if not worker.cancelled:
                    self.post(self._worker_failed, worker, on_error)
            else:
                worker.result, worker.done = result, True
                if not worker.cancelled and on_done is not None:
                    self.post(on_done, result, self)

        import threading
        worker.thread = threading.Thread(target=body, name="conui-worker",
                                         daemon=True)
        worker.thread.start()
        return worker

    def _worker_failed(self, worker, on_error):
        if on_error is not None:
            on_error(worker.error, self)
            return
        text = "worker failed: %s: %s" % (type(worker.error).__name__, worker.error)
        self.flash("".join("?" if ord(c) < 32 or 127 <= ord(c) < 160 else c
                           for c in text))

    # ---- messages (console_ui.events) --------------------------------------
    def on(self, name, fn):
        """Register ``fn(msg, app)`` for messages called ``name`` (``"*"``:
        every message) that reach the app: the last stop of every message
        emitted by a widget, after the widget and its parents. Returns
        ``fn``."""
        return _events.on(self, name, fn)

    def off(self, name, fn=None):
        """Remove an app-level handler (all of ``name`` when ``fn`` is
        None). True when something was removed."""
        return _events.off(self, name, fn)

    def emit(self, msg, sender=None, **data):
        """Deliver a message (a ``Message`` or a name plus keyword data)
        now, on this thread: from ``sender`` (or ``msg.sender``) through its
        parents to this app; with no sender, to the app's handlers only."""
        if not isinstance(msg, _events.Message):
            msg = _events.make(msg, sender, **data)
        elif sender is not None:
            msg.sender = sender
        return _events.deliver(msg.sender, msg, self)

    def post_message(self, msg, sender=None, **data):
        """``emit`` from any thread: the message is queued with ``post`` and
        delivered on the loop thread before the next batch of input."""
        if not isinstance(msg, _events.Message):
            msg = _events.make(msg, sender, **data)
        elif sender is not None:
            msg.sender = sender
        self.post(_events.deliver, msg.sender, msg, self)
        return msg

    _focus_seen = None

    def _note_focus(self):
        """Emit ``FocusChanged`` when the focused widget is not the one seen
        last time (``_compose`` calls this while something listens)."""
        w = self.focused()
        old = self._focus_seen
        if w is not old:
            self._focus_seen = w
            _events.deliver(w, _events.FocusChanged(w, old), self)

    def post(self, fn, *args):
        """Queue ``fn(*args)`` to run on the loop thread, before the next
        batch is dispatched, and wake the loop if it is blocked in the input
        read. Safe from any thread. A frame is painted after it ran (the
        posted work is assumed to have changed something)."""
        self._posted.append((fn, args))
        self.transport.wake()

    # ---- extra descriptors -------------------------------------------------
    def add_reader(self, fd, callback, *args):
        """Call ``callback(*args)`` on the loop thread whenever ``fd`` (an
        int, or an object with ``fileno()``: a socket, a pipe, a PTY master)
        is readable, as ``asyncio``'s ``add_reader`` does. On POSIX the loop
        waits on it together with the terminal: no thread, no polling, no
        extra wake-up while it is quiet. The callback reads what is there
        (put the descriptor in non-blocking mode and read until ``EAGAIN``,
        or read once: readiness is level-triggered, so whatever is left
        wakes the loop again).

        Callbacks run in the loop pass that sees the descriptor ready,
        before ``post()``ed work and before the input batch is dispatched.
        A callback that changes the picture calls ``invalidate()`` (or
        relies on ``idle_repaint``); that frame is paced like a frame that
        follows input: the first one after a quiet interval goes out at
        once, later ones at most ``fps`` a second.

        A second ``add_reader`` for the same descriptor replaces the
        callback. Call from the loop thread (or before ``run()``); call
        ``remove_reader`` before closing the descriptor.

        Where the transport cannot wait on descriptors (Windows,
        ``PipeTransport``, a transport of your own) a daemon thread per
        descriptor waits on it and wakes the loop; the callback still runs
        on the loop thread, and the thread waits for it before it looks at
        the descriptor again. On Windows only sockets can be waited on
        (``select``): another descriptor raises ``ValueError``."""
        fd = _fileno(fd)
        if sys.platform == "win32":
            _check_selectable(fd)
        self._readers[fd] = (callback, args)
        self._readers_gen += 1

    def remove_reader(self, fd):
        """Stop watching ``fd``. True when it was watched. A callback
        already due in this pass for it does not run."""
        fd = _fileno(fd)
        if self._readers.pop(fd, None) is None:
            return False
        self._readers_gen += 1
        self._sync_readers()
        return True

    def _sync_readers(self):
        """Hand the watched descriptors to the transport when the set or
        the transport changed since the last time."""
        tr = self.transport
        gen = self._readers_gen
        synced = self._readers_synced
        if synced is not None and synced[0] is tr and synced[1] == gen:
            return
        fds = tuple(sorted(self._readers))
        set_readers = getattr(tr, "set_readers", None)
        native = set_readers is not None and bool(set_readers(fds))
        threads = self._reader_threads
        want = () if native else fds
        for fd in list(threads):
            if fd not in want:
                threads.pop(fd).stop()
        for fd in want:
            if fd not in threads:
                threads[fd] = _ReaderThread(self, fd)
        self._readers_synced = (tr, gen) if fds else None

    def _run_readers(self):
        """Run the callbacks of the descriptors the read found readable
        (loop thread only). True when one ran."""
        ran = False
        readers = self._readers
        take = getattr(self.transport, "ready_readers", None)
        ready = take() if take is not None else ()
        for fd in ready:
            entry = readers.get(fd)
            if entry is not None:
                entry[0](*entry[1])
                ran = True
        queue = self._thread_ready
        while queue:
            fd, thread = queue.popleft()
            try:
                entry = readers.get(fd)
                if entry is not None and self._reader_threads.get(fd) is thread:
                    entry[0](*entry[1])
                    ran = True
            finally:
                thread.resume()          # look at the descriptor again
        return ran

    # ---- timers -------------------------------------------------------------
    def call_later(self, secs, fn, *args):
        """Run ``fn(*args)`` on the loop thread once, ``secs`` seconds from
        now (``time.monotonic``). Returns a ``TimerHandle``; its
        ``cancel()`` stops it. The loop's input read waits no longer than
        until the earliest timer is due, so a timer needs no tick and an
        idle app with timers wakes only when one is due.

        Timers run in a loop pass after the ``add_reader`` callbacks and
        before ``post()``ed work; a frame a timer invalidates is paced like
        a reader's (``fps``). A timer added by a timer's callback runs in a
        later pass at the earliest. Modal loops run timers too. Safe from
        any thread: from another one than the loop's the timer is added
        through ``post`` (its due time still counts from the call)."""
        return self._add_timer(secs, None, fn, args)

    def call_every(self, secs, fn, *args):
        """Run ``fn(*args)`` on the loop thread every ``secs`` seconds (> 0),
        the first time ``secs`` from now, until the returned handle's
        ``cancel()`` (which may be called from ``fn`` itself). Due times do
        not drift; when the loop falls behind, the missed runs are skipped,
        not caught up."""
        secs = float(secs)
        if not secs > 0:
            raise ValueError("call_every needs an interval > 0, not %r" % (secs,))
        return self._add_timer(secs, secs, fn, args)

    def set_timeout(self, secs, fn, *args):
        """``call_later`` under its browser name: ``fn(*args)`` once,
        ``secs`` seconds from now. Returns the ``TimerHandle``."""
        return self.call_later(secs, fn, *args)

    def set_interval(self, secs, fn, *args):
        """``call_every`` under its browser name: ``fn(*args)`` every
        ``secs`` seconds until the returned handle's ``cancel()``."""
        return self.call_every(secs, fn, *args)

    def debounce(self, secs, fn):
        """A callable that runs ``fn`` ``secs`` seconds after its last call,
        with the arguments of that call (``Debounced``)::

            search = app.debounce(0.3, lambda text: run_query(text))
            box.on_change = lambda value, app: search(value)

        ``fn`` runs on the loop thread; the callable may be called from any
        thread. ``cancel()``, ``flush()`` and ``pending`` on it."""
        return Debounced(self, secs, fn)

    def throttle(self, secs, fn, leading=True, trailing=True):
        """A callable that runs ``fn`` at most once per ``secs`` seconds
        (``Throttled``): at once when no window is open (``leading``), and
        once more with the last arguments when the window ends if it was
        called meanwhile (``trailing``). ``fn`` runs on the loop thread; the
        callable may be called from any thread. ``cancel()`` and
        ``pending`` on it."""
        return Throttled(self, secs, fn, leading, trailing)

    #: Shown ``LoadingOverlay`` widgets, oldest first (``App.loading``): the
    #: last one decides in ``_dispatch`` whether a key is taken.
    _blockers = ()

    def loading(self, widget=None, text="", progress=None, on_cancel=None):
        """Cover ``widget`` (the page when None) with a dimmed
        ``LoadingOverlay``: a spinner, ``text`` and an optional ``progress``
        (0..1). Returns a handle with ``update(text=, progress=)`` and
        ``close()``, also a context manager. While it is shown the covered
        area takes no keys or mouse; Esc calls ``on_cancel(app)`` when
        given. The spinner runs on a timer, so with ``tick_interval = None``
        nothing wakes the loop after ``close()``. Safe from any thread."""
        from .widgets_overlay import loading as _loading
        return _loading(self, widget, text, progress, on_cancel)

    def _off_loop(self):
        """True on a thread other than the one that ran the last loop pass
        (False before the first pass: setup code runs where ``run()`` will)."""
        ident = self._loop_ident
        return ident is not None and ident != _get_ident()

    def _add_timer(self, secs, interval, fn, args):
        handle = TimerHandle(time.monotonic() + max(0.0, float(secs)), interval,
                             fn, args)
        if self._off_loop():
            self.post(self._push_timer, handle)
        else:
            self._push_timer(handle)
        return handle

    def _push_timer(self, handle):
        if handle.cancelled:
            return
        self._timer_seq += 1
        heapq.heappush(self._timers, (handle.when, self._timer_seq, handle))

    def _run_timers(self):
        """Run the timers that are due (loop thread). True when one ran."""
        heap = self._timers
        now = time.monotonic()
        last = self._timer_seq           # timers added from here run later
        ran = False
        while heap and heap[0][0] <= now and heap[0][1] <= last:
            due, _seq, h = heapq.heappop(heap)
            if h.cancelled:
                continue
            if h.interval:
                nxt = due + h.interval
                if nxt <= now:
                    nxt = now + h.interval       # fell behind: skip, no burst
                h.when = nxt
                self._timer_seq += 1
                heapq.heappush(heap, (nxt, self._timer_seq, h))
            else:
                h.cancelled = True               # done: cancel() is a no-op
            h.fn(*h.args)
            ran = True
        return ran

    def _run_posted(self):
        """Run everything ``post()`` queued (loop thread only)."""
        posted = self._posted
        if not posted:
            return False
        while posted:
            fn, args = posted.popleft()
            fn(*args)
        self._needs_paint = True
        return True

    def inject(self, *events):
        """Queue synthetic input as if the user had typed it: key names and
        mouse / PASTE tuples, exactly what ``read_events`` yields. Thread-safe
        (it goes through ``post``); the events are dispatched in order, after
        any work already posted and before whatever the terminal delivers in
        the same pass. Works before ``run()`` and from inside a handler; a
        modal that is open receives them. A single list argument is
        flattened."""
        if len(events) == 1 and isinstance(events[0], list):
            events = events[0]
        self.post(self._pending.extend, tuple(events))

    # ---- macros -------------------------------------------------------------
    # Record what is dispatched (main loop and modals alike) and play it back
    # through inject(). Pointer motion, resizes and focus reports are not
    # recorded: replaying them would only add noise. Mouse events keep their
    # absolute cell coordinates, so a macro is for the same layout.
    macro_record_key = None      # toggles recording; None = no hotkey
    macro_play_key = None        # replays the last macro; None = no hotkey
    _MACRO_SKIP = ("MOUSE_MOVE", "RESIZE", "FOCUS_IN", "FOCUS_OUT", "EOF", "MODS")

    def start_macro(self):
        """Begin recording dispatched events into a fresh macro."""
        self._macro_rec = []

    def stop_macro(self):
        """Stop recording; returns the recorded events (also kept as
        ``app.macro``). The key that toggled recording off is not part of
        it. Returns ``[]`` when nothing was recording."""
        rec, self._macro_rec = self._macro_rec, None
        if rec is None:
            return []
        if rec and rec[-1] in self._keys_fresh().keys_for("app.macro_record"):
            rec.pop()
        self.macro = rec
        return list(rec)

    @property
    def recording_macro(self):
        return self._macro_rec is not None

    def _note_event(self, ev):
        rec = self._macro_rec
        if rec is None:
            return
        kind = ev[0] if isinstance(ev, tuple) else ev
        if kind not in self._MACRO_SKIP:
            rec.append(ev)

    def play_macro(self, events=None, interval=0.0):
        """Replay ``events`` (default: the last recorded macro) through
        ``inject``. With ``interval`` seconds > 0 they are injected one at a
        time from a daemon thread, so the screen shows each step."""
        events = list(self.macro if events is None else events)
        if not events:
            return
        if not interval:
            self.inject(*events)
            return

        def feed():
            for ev in events:
                self.inject(ev)
                time.sleep(interval)
        import threading
        threading.Thread(target=feed, daemon=True).start()

    @staticmethod
    def save_macro(path, events):
        """Write ``events`` as JSON (tuples become lists)."""
        import json
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(events), f)

    @staticmethod
    def load_macro(path):
        """Read a macro written by ``save_macro`` (lists become tuples)."""
        import json
        with open(path, encoding="utf-8") as f:
            return [tuple(e) if isinstance(e, list) else e for e in json.load(f)]

    def run(self):
        saved_transport = self._run_begin()
        try:
            token = self._install_resize_signal()
            try:
                # The old per-frame size poll also ran before the first frame,
                # so an App built with stale/explicit cols×rows still opened at
                # the real terminal size. Keep that.
                self._poll_resize()
                self._intro_paint()
                while self._running:
                    self._pump()
                    self._dispatch_pending()
                if self.intro_fade and self.intro_fade_out:
                    self._fade_out()
            finally:
                self._winch_armed = False
                self._restore_resize_signal(token)
        finally:
            self._run_end(saved_transport)

    def _run_begin(self):
        """Common start of ``run`` / ``run_async``: flags, input state, the
        optional recording wrapper and raw mode. Returns the transport to
        hand back to ``_run_end``."""
        self._key_report_names()        # ValueError before anything is changed
        self._running = True
        self._in_run = True
        self._pending.clear()
        _events.note_app(self)
        # Windows decodes motion records itself; tell it whether to report
        # them. Unconditional so this App's setting wins over any earlier
        # App's in the same process.
        keyboard_win.set_hover(self._hover_on())
        saved_transport = self.transport
        # The key reports (see key_reports) are this App's on the real
        # terminal only: _enter_terminal sets the process-wide switches
        # there and _leave_terminal puts them back.
        self._on_tty = isinstance(saved_transport, TtyTransport)
        rec = os.environ.get("CONUI_RECORD")
        if rec:
            self.transport = RecordingTransport(saved_transport, rec)
        try:
            self._enter_terminal()
        except BaseException:
            # the terminal was not taken: this is no run
            self._running = self._in_run = self._on_tty = False
            self.transport = saved_transport
            raise
        try:
            self._ask_graphics()
        except BaseException:
            self._running = False
            self._run_end(saved_transport)
            raise
        if self.run_paints_all:
            # A frame painted before this (repaint() before run(), an
            # earlier run()) is not on the alternate screen just entered.
            self._terminal_blank()
        return saved_transport

    #: The first frame of ``run()`` / ``run_async()`` paints every cell and
    #: shows the cursor again, whatever was painted before. False keeps the
    #: frame state of an earlier ``repaint()`` or ``run()``, as before: the
    #: first frame then sends only what changed since.
    run_paints_all = True

    #: True from the start of ``run()`` / ``run_async()`` until it returns,
    #: also after ``quit()``: a modal opened in that span ends with the loop.
    _in_run = False

    # True while run() is on a TtyTransport: only there does the app set the
    # process-wide key report switches.
    _on_tty = False
    # What the four switches were before this app took the terminal
    # (extended, keypad, mods, kitty), or None while it does not have it.
    _key_saved = None

    def _key_report_names(self):
        """``key_reports`` as a tuple of names out of ``KEY_REPORTS``
        (True: all of them). ValueError for a name that is not one."""
        want = self.key_reports
        if want is True:
            return self.KEY_REPORTS
        if not want:
            return ()
        names = (want,) if isinstance(want, str) else tuple(want)
        for name in names:
            if name not in self.KEY_REPORTS:
                raise ValueError("key_reports: %r is not one of %r"
                                 % (name, self.KEY_REPORTS))
        return names

    def _drop_graphics(self):
        """Take terminal-drawn pictures off the screen and give the
        terminal its cursor shape back (quit, suspend)."""
        out = self.screen.drop_graphics() + self.screen.reset_cursor_shape()
        if out:
            self._emit(out)

    def _run_end(self, saved_transport):
        try:
            self._drop_graphics()
            self._leave_terminal()
        finally:
            self._in_run = False
            self._inline_on = False
            self._on_tty = False
            self.transport = saved_transport

    def _leave_terminal(self):
        """``transport.exit`` (the end of ``run``, ``suspend``). A drag
        between widgets ends, and the process-wide key report switches go
        back to what they were when this app took the terminal, so whoever
        reads keys next (the program run meanwhile, a prompt after the app,
        the app this one was started from) finds its own."""
        try:
            if self._dnd is not None:
                self.cancel_drag()
        finally:
            try:
                self.transport.exit()
            finally:
                self._key_reports_back()

    def _key_reports_back(self):
        saved, self._key_saved = self._key_saved, None
        if saved is not None:
            keyboard.set_extended_keys(saved[0])
            keyboard.set_keypad_names(saved[1])
            keyboard.set_mod_events(saved[2])
            keyboard.set_kitty_keys(saved[3])

    # ---- terminal setup / inline mode ----------------------------------------
    _inline_on = False

    def _enter_terminal(self):
        """``transport.enter`` with this app's options (run start, resume).
        Each kwarg is passed only when opted in: with the defaults the
        transport makes exactly the historical RawMode() call, so the
        terminal receives the same bytes it always has and stand-ins with
        the old signature keep working. ``inline`` adds ``inline=N`` (and
        ``inline_keep=False`` when the area is to be erased at exit); the
        app is inline while the transport reports a region."""
        kw = {"hover": self._hover_on(), "paste": bool(self.paste),
              "focus": bool(self.focus_events)}
        if self._on_tty:
            # The key reports (see key_reports) at every entry: the start
            # of run(), and again after suspend() and run_external(), where
            # another program, or another App, had the terminal. What the
            # process had before is kept for _leave_terminal.
            names = self._key_report_names()
            if self._key_saved is None:
                self._key_saved = (keyboard.get_extended_keys(),
                                   keyboard.get_keypad_names(),
                                   keyboard.get_mod_events(),
                                   keyboard.get_kitty_keys())
            keyboard.set_extended_keys("extended" in names)
            keyboard.set_keypad_names("keypad" in names)
            keyboard.set_mod_events("mods" in names)
            keyboard.set_kitty_keys("kitty" in names)
            if os.name != "nt" and "mods" in names:
                # A key let go while another window has the focus is never
                # reported: the focus report is what releases it (the
                # Windows console says so by itself).
                kw["focus"] = True
        # The backend counts the held keys from 0 again at every enter, and
        # a drag between widgets does not outlive the terminal.
        if self.mods:
            self.mods = 0
        if self._dnd is not None:
            self.cancel_drag()
        n = int(self.inline or 0)
        if n > 0:
            kw["inline"] = n
            if not self.inline_keep:
                kw["inline_keep"] = False
        try:
            self.transport.enter(**kw)
        except BaseException:
            self._key_reports_back()
            raise
        self._inline_on = n > 0 and getattr(self.transport, "inline_region", None) is not None

    @property
    def inline_region(self):
        """``(top, rows)`` of the inline region while the app runs inline
        (``top`` is the terminal row, 1-based, where row 0 of the app is
        drawn), else None."""
        if not self._inline_on:
            return None
        return getattr(self.transport, "inline_region", None)

    def _inline_size(self, cols, rows):
        """A new terminal size while inline: the transport lays the region
        out again (a full repaint follows when it wrote anything); the app
        gets the region's height."""
        tr = self.transport
        fn = getattr(tr, "inline_resize", None)
        if fn is not None and fn(cols, rows):
            self._terminal_blank()
            self.screen.mark_all_dirty()
            self._needs_paint = True
        region = getattr(tr, "inline_region", None)
        return rows if region is None else region[1]

    def _dispatch_pending(self):
        """The back half of a loop pass: dispatch what ``_pump`` queued, then
        present at most one frame."""
        pending = self._pending
        while pending and self._running:
            self._dispatch(pending.popleft())
        # Historically force=True: the idle tick repaints unconditionally —
        # worker threads in consumers rely on it (idle_repaint=False opts
        # out; post()/invalidate() then drive paints). The one exception is
        # a batch of nothing but MOUSE_MOVE that changed nothing: hover
        # reports arrive at tens per second and would otherwise each cost a
        # full frame.
        # idle_repaint="auto": the idle tick paints when something changed
        # since the last frame (see _stale).
        idle = self._idle_mode()
        if idle == "auto":
            idle = self._stale()
        force = (idle or self._had_input) and not self._move_only
        if (force or self._needs_paint) and self._hold_tick_frame():
            self._needs_paint = True         # owed: painted when due
            return
        self._present_if_needed(force=force)

    def _idle_mode(self):
        """``idle_repaint`` as the loop applies it: ``True`` acts as
        ``"auto"`` while ``tick_interval`` is None (no idle frames: a pass
        a timer or a post caused paints only when something changed)."""
        idle = self.idle_repaint
        if idle is True and self.tick_interval is None:
            return "auto"
        return idle

    async def run_async(self):
        """``run()`` for an asyncio program: awaitable, returns when the app
        quits. Everything but the blocking input read stays on the calling
        event loop's thread (widget callbacks, ``on_tick``, ``post()``ed
        functions, your own tasks), so a callback may ``asyncio.create_task``
        or touch other loop-bound objects. The read runs in the default
        executor; ``post()``, ``inject()`` and ``quit()`` wake it at once
        through the transport.

        Limits: a pass is otherwise identical to ``run()``, so a modal dialog
        opened by a callback runs its own blocking loop and pauses the event
        loop while it is open, and the first-frame reveal sleeps between its
        passes. Cancelling the task quits the app and restores the terminal."""
        import asyncio
        loop = asyncio.get_running_loop()
        saved_transport = self._run_begin()
        fut = None
        try:
            token = self._install_resize_signal()
            try:
                self._poll_resize()
                self._intro_paint()
                while self._running:
                    t0 = time.monotonic()
                    if self._readers or self._readers_synced is not None:
                        self._sync_readers()
                    # As _pump: shorter while a widget animates, and ending
                    # at the next caret_blink flip.
                    timeout = self._read_timeout()
                    self._last_timeout = timeout
                    fut = loop.run_in_executor(
                        None, self.transport.read_events, timeout)
                    events = await fut
                    fut = None
                    self._ingest(events, t0)
                    self._dispatch_pending()
                if self.intro_fade and self.intro_fade_out:
                    self._fade_out()
            finally:
                self._winch_armed = False
                self._restore_resize_signal(token)
        finally:
            self._running = False
            if fut is not None:
                # Cancelled mid-read: the executor thread is still blocked in
                # read_events; wake it so it (and the loop's executor
                # shutdown) does not wait out tick_interval.
                self.transport.wake()
            self._run_end(saved_transport)

    # ---- overlays -----------------------------------------------------------
    @staticmethod
    def _fit(s, width):
        """Truncate ``s`` to ``width`` columns, marking a real cut with '…'.

        Thin alias for ``Screen.fit`` — the logic moved there in C1 so widgets
        can clip through ``Screen.text(clip=..., ellipsis=True)``. Identical
        results for anything measured in single-width characters; a
        double-width (CJK/emoji) glyph now correctly counts as two columns
        instead of one.
        """
        return Screen.fit(s, width)

    @staticmethod
    def _in_box(x, y, bx, by, bw, bh):
        return bx <= x < bx + bw and by <= y < by + bh

    def shell_window(self, argv=None, *, title="Shell", cwd=None):
        """Run an interactive shell over this screen. F11 maximises or
        restores, F12 closes. Return the exit status or None on dismissal.
        Raises OSError if the program or terminal cannot start."""
        from .shell_window import shell_window
        return shell_window(self, argv, title=title, cwd=cwd)

    def modal(self, handle, draw, *, finished=None):
        """Public entry point for a modal overlay: the ``_modal_loop`` (A3)
        template every built-in popup writes out by hand.

        ``draw(scr)`` paints the overlay on every frame and ``handle(ev)`` is
        called with one event at a time, returning ``App._CONTINUE`` to keep
        looping or any other value — including None — to finish; that value is
        what ``modal`` returns::

            def draw(scr):
                scr.box(10, 5, 20, 3, "accent", "winBg2", "single")

            def handle(ev):
                return None if ev == "ESCAPE" else App._CONTINUE

            app.modal(handle, draw)

        An optional ``finished()`` lets a reader or posted callback end the
        dialog without a keyboard event. The modal then returns None.

        The overlay is set before the loop and the *previous* one restored
        afterwards, so a dialog opened from inside a dialog leaves the outer
        one painting (the built-in popups go through here too). ``draw=None`` runs the loop without claiming
        ``overlay`` at all — what ``show_tooltip`` needs, since the tip is
        painted by ``repaint``'s own tooltip layer.

        A dialog takes the pointer, so a drag between widgets
        (``start_drag``) is cancelled when one opens. With ``draw=None``
        the drag goes on.

        This exists so widgets never have to reach into ``App`` privates for a
        modal: ``popup_list``, ``message_box`` and this are the whole public
        overlay surface.
        """
        # Without the callback the loop is called as before, so a subclass or
        # a test that replaces _modal_loop(handle) keeps working.
        args = (handle,) if finished is None else (handle, finished)
        if draw is None:
            # No overlay is claimed and the pointer is not taken: a drag
            # between widgets goes on (a host that gives this app one pass
            # of its loop, as an app shown inside a widget is given).
            return self._modal_loop(*args)
        # A dialog takes the pointer: a drag between widgets ends here.
        if self._dnd is not None:
            self.cancel_drag()
        prev = self.overlay
        self.overlay = draw
        try:
            return self._modal_loop(*args)
        finally:
            self.overlay = prev

    def _captured(self, ev):
        """``ev`` after the app-level captures, by the rules ``_dispatch``
        applies: mouse tuples go to ``mouse_capture`` (not RESIZE, not
        PASTE), keys to ``key_capture`` (not EOF, not the focus reports).
        None means a capture swallowed it."""
        if isinstance(ev, tuple):
            if ev[0] in ("RESIZE", "PASTE") or self.mouse_capture is None:
                return ev
            return self.mouse_capture(self, ev)
        if self.key_capture is None or ev in ("EOF", "FOCUS_IN", "FOCUS_OUT"):
            return ev
        return self.key_capture(self, ev)

    def _modal_loop(self, handle, finished=None):
        """Run a modal overlay's event loop; the caller has already set
        ``self.overlay`` and restores it in its own ``finally``.

        Paints once, then per batch: pump input, ``on_tick``, feed each event
        to ``handle(ev)``, paint. ``handle`` returns ``App._CONTINUE`` to keep
        going or any other value to finish — that value is returned as-is.
        RESIZE tuples are applied here (buffer resized, ``on_resize`` held
        back while the overlay is up) and never reach ``handle``. Events left
        in ``_pending`` when ``handle`` finishes stay there for the main loop,
        so nothing typed after the closing key is lost.

        Paints go through ``_present_if_needed(force=True)`` like the main
        loop's, so the fps cap applies and a pending SIGWINCH is consumed.
        Returns None (cancelled) if ``_pump`` finds stdin gone, and when
        the app quits while the dialog is open (``quit()`` from a timer, a
        posted function or a handler): a dialog of the running loop never
        outlives it. A dialog opened outside ``run()`` is not affected."""
        pending = self._pending
        live = self._in_run
        if live and not self._running:
            return None                 # opened after the quit, before run() ended
        self._present_if_needed(force=True)
        while True:
            if (live and not self._running) or (finished is not None and finished()):
                return None
            if not pending:
                self._pump()
                if self._stdin_gone or (live and not self._running):
                    return None
                if finished is not None and finished():
                    return None
            acted = bool(pending)
            while pending:
                ev = pending.popleft()
                if isinstance(ev, tuple):
                    if ev[0] == "RESIZE":
                        self._apply_resize(ev[1], ev[2])
                        continue
                    if ev[0] == "MODS":
                        self._set_mods(ev[1])       # never a mouse tuple
                        continue
                self._note_event(ev)
                if ev.__class__ is str and "_" in ev:
                    # A dialog does not say whether it took a key: it gets
                    # the key a numeric-pad name stands for, and with
                    # "kitty" in key_reports the key Shift+Enter is without
                    # the protocol (see _plain_key).
                    plain = self._plain_key(ev)
                    while plain is not None:
                        ev, plain = plain, self._plain_key(plain)
                if self.capture_modals:
                    ev = self._captured(ev)
                    if ev is None:
                        continue
                res = handle(ev)
                if res is not self._CONTINUE:
                    return res
            # idle_repaint="auto": a pass without events paints only when
            # something changed (see _stale); True and False paint always.
            force = acted or self._idle_mode() != "auto" or self._stale()
            if not acted and (force or self._needs_paint) and self._hold_tick_frame():
                self._needs_paint = True     # owed: painted when due
                continue
            self._present_if_needed(force=force)

    def popup_list(self, x, y, w, items, sel=0):
        """Modal dropdown list. Returns chosen index, or None if cancelled.

        ``w`` may be None: the box is then sized to the widest item (2 border
        columns + leading space + 1 padding), floored at 14. An explicit width
        is honoured as-is as long as the box fits on screen at ``x`` — Select's
        field-anchored dropdown and the Table view picker depend on it. Only a
        box that would run off the right/bottom edge is shrunk and shifted back
        into view (as popup_calendar does), and item text is always truncated
        to the box interior with a trailing '…', so a long label can never
        overwrite the right border or bleed onto the page behind the overlay.

        The clamp lives inside ``draw`` and is recomputed from the screen it is
        handed on every repaint: the event loop follows terminal resizes, and
        ``on_resize`` is deliberately suppressed while an overlay is up, so
        geometry frozen at popup-open time would go stale the moment the user
        resized mid-popup — and re-bleed onto a page nobody re-laid-out.

        Widths are measured in display cells (``Screen.display_width``), so a
        double-width (CJK/emoji) label is sized and truncated at the cell it
        really occupies.
        """
        auto_w = (max(14, max(display_width(it) for it in items) + 4) if items else 14)
        req_w = auto_w if w is None else w
        req_h = min(len(items), 8) + 2
        state = {"sel": sel, "top": 0}

        def geom(scr):
            """Clamp the requested box to *this* screen. Never returns a width
            below 2 (two border columns) or a height below 3, so the interior
            slices can't go negative on a pathologically small terminal."""
            bx, by, bw, bh = x, y, req_w, req_h
            if bx + bw > scr.cols:
                bw = max(2, min(bw, scr.cols - 2))
                bx = max(0, scr.cols - bw)
            if by + bh > scr.rows:
                bh = max(3, min(bh, scr.rows - 2))
                by = max(1, scr.rows - bh)
            return bx, by, bw, bh

        def draw(scr):
            bx, by, bw, bh = geom(scr)
            pal = self.palette
            m_bg, m_fg = _part(pal, "menu", "bg"), _part(pal, "menu", "fg")
            s_bg, s_fg = _part(pal, "menu", "selBg"), _part(pal, "menu", "selFg")
            scr.shadow(bx, by, bw, bh)
            scr.box(bx, by, bw, bh, _part(pal, "menu", "border"), m_bg, "single")
            vis = bh - 2
            if state["sel"] < state["top"]:
                state["top"] = state["sel"]
            if state["sel"] >= state["top"] + vis:
                state["top"] = state["sel"] - vis + 1
            for r in range(vis):
                idx = state["top"] + r
                if idx >= len(items):
                    break
                on = idx == state["sel"]
                bg, fg = (s_bg, s_fg) if on else (m_bg, m_fg)
                scr.fill(bx + 1, by + 1 + r, bw - 2, 1, " ", fg, bg)
                scr.text(bx + 1, by + 1 + r, self._fit(" " + str(items[idx]), bw - 2),
                         fg, bg, BOLD if on else 0)

        from .dialogs import list_id

        def handle(key):
            if isinstance(key, tuple):
                if len(key) < 3:
                    return self._CONTINUE        # ("PASTE", text): not a mouse event
                kind, mx, my = key[0], key[1], key[2]
                if kind == "MOUSE_DOWN":
                    # Hit-test against the SAME clamped geometry draw() uses,
                    # recomputed from the live screen — the box moves when
                    # the terminal is resized mid-popup.
                    bx, by, bw, bh = geom(self.screen)
                    if not self._in_box(mx, my, bx, by, bw, bh):
                        return None            # click outside dismisses
                    row = my - by - 1          # -1 for the top border
                    idx = state["top"] + row
                    if 0 <= row < bh - 2 and 0 <= idx < len(items):
                        return idx
                elif kind == "MOUSE_WHEEL_UP":
                    state["sel"] = max(0, state["sel"] - 1)
                elif kind == "MOUSE_WHEEL_DOWN":
                    state["sel"] = min(len(items) - 1, state["sel"] + 1)
                return self._CONTINUE          # MOUSE_UP / MOUSE_DRAG: ignore
            lid = list_id(self, key)
            if lid == "list.down":
                state["sel"] = min(len(items) - 1, state["sel"] + 1)
            elif lid == "list.up":
                state["sel"] = max(0, state["sel"] - 1)
            elif lid == "list.activate":
                return state["sel"]
            elif key in ("ESCAPE", "CTRL_Q", "CTRL_C"):
                return None
            return self._CONTINUE

        return self.modal(handle, draw)

    # month/year header (1) + weekday row (1) + up to 6 week rows + 2 borders
    _CAL_W = 23   # 7 columns * 3 chars + 2 border columns
    _CAL_H = 10   # header + weekday + 6 weeks + 2 borders

    def popup_calendar(self, x, y, date):
        """Modal calendar picker anchored at (x, y). Returns the chosen
        ``datetime.date``, or None if cancelled. Follows popup_list's overlay
        template: a draw callable and a key handler handed to ``modal()``,
        which restores the previous overlay afterwards.

        Navigation keys are routed through calendar_model.cal_move; ENTER
        accepts the highlighted day, ESCAPE (or Ctrl-Q/C) cancels, and a
        MOUSE_DOWN on a day cell selects+accepts that day, on the ``◂`` and
        ``▸`` beside the month shows the month before or after, and outside
        the box cancels."""
        import datetime
        from .calendar_model import cal_grid, cal_move
        if date is None:
            date = datetime.date.today()
        w, h = self._CAL_W, self._CAL_H
        if x + w > self.cols:
            x = max(0, self.cols - w)
        if y + h > self.rows:
            y = max(1, self.rows - h)
        state = {"date": date}

        def draw(scr):
            d = state["date"]
            grid = cal_grid(d.year, d.month)
            scr.shadow(x, y, w, h)
            scr.box(x, y, w, h, "accent", "winBg2", "single")
            months = i18n.list("cal.month.long")
            title = "%s %d" % (months[d.month - 1], d.year)
            scr.text_center(x, y + 1, w, title, "accent", "winBg2", BOLD)
            scr.put(x + 2, y + 1, "◂", "text", "winBg2")
            scr.put(x + w - 3, y + 1, "▸", "text", "winBg2")
            for c, lab in enumerate(i18n.list("cal.weekday.short")):
                scr.text(x + 1 + c * 3, y + 2, "%3s" % lab, "label", "winBg2")
            for r, week in enumerate(grid):
                yy = y + 3 + r
                for c, day in enumerate(week):
                    if day == 0:
                        continue
                    on = day == d.day
                    fg, bg = ("selFg", "selBg") if on else ("text", "winBg2")
                    scr.text(x + 1 + c * 3, yy, "%3d" % day, fg, bg, BOLD if on else 0)

        def handle(key):
            if isinstance(key, tuple):
                if len(key) < 3:
                    return self._CONTINUE        # ("PASTE", text): not a mouse event
                kind, mx, my = key[0], key[1], key[2]
                if kind == "MOUSE_DOWN":
                    if not self._in_box(mx, my, x, y, w, h):
                        return None            # click outside dismisses
                    d = state["date"]
                    if my == y + 1 and (mx < x + 4 or mx >= x + w - 4):
                        state["date"] = cal_move(d, "PGUP" if mx < x + 4 else "PGDN")
                        return self._CONTINUE
                    grid = cal_grid(d.year, d.month)
                    wr = my - (y + 3)
                    col = (mx - (x + 1)) // 3
                    if 0 <= wr < len(grid) and 0 <= col < 7 and mx >= x + 1:
                        day = grid[wr][col]
                        if day:
                            return datetime.date(d.year, d.month, day)
                return self._CONTINUE
            if key in ("LEFT", "RIGHT", "UP", "DOWN", "PGUP", "PGDN", "HOME"):
                state["date"] = cal_move(state["date"], key, today=datetime.date.today())
            elif key == "ENTER":
                return state["date"]
            elif key in ("ESCAPE", "CTRL_Q", "CTRL_C"):
                return None
            return self._CONTINUE

        return self.modal(handle, draw)

    #: Index of the open menu while the bar is drawn on demand (see
    #: ``open_menubar``), else None.
    _bar_open = None

    def open_menubar(self, index=0):
        """Open the menu bar on menu ``index`` and run it until a pick or
        Escape (what F10, the config's menu key and Alt+letter do). When the
        chrome draws no menu row (``chrome="none"``, or before the first
        frame) the bar is drawn over row 0 for as long as a menu is open and
        the row goes back to the page after. Does nothing without menus."""
        self._run_menubar(index)

    def _run_menubar(self, index):
        """Keyboard/mouse-driven menu bar: ←/→ switch menus, ↑/↓ items, Enter
        run. A click on another menubar label while a dropdown is open returns a
        ``("SWITCH", i)`` sentinel from ``_menu_loop`` so we hop to that menu.

        With no menu-bar row drawn (``chrome="none"``) the bar is drawn on
        demand over row 0 while the loop runs (``_draw_bar_overlay``)."""
        menus = self.menus()
        if not menus:
            return
        if self._menu_x:
            action = self._menubar_pick(index, menus, False)
        else:
            self._menu_x = self._menu_spans(menus)
            try:
                action = self._menubar_pick(index, menus, True)
            finally:
                self._bar_open = None
                self._menu_x = []
                self.invalidate()
        if action:
            action(self)

    def _menubar_pick(self, index, menus, on_demand):
        """The ``_run_menubar`` loop: the action of the item picked, or None."""
        idx = index % len(menus)
        while True:
            if on_demand:
                self._bar_open = idx
            label, items = menus[idx]
            items = self.menu_items(items)
            x0, _ = self._menu_x[idx]
            picks = [i for i, it in enumerate(items) if not it.get("sep") and not it.get("disabled")]
            # A theme menu opens on the theme in use, so opening it changes
            # nothing on screen.
            sel = next((i for i in picks if items[i].get("theme") == self.theme_key),
                       picks[0] if picks else 0)
            res = self._menu_loop(x0 - 1, 1, items, sel)
            if res == "LEFT":
                idx = (idx - 1) % len(menus)
            elif res == "RIGHT":
                idx = (idx + 1) % len(menus)
            elif isinstance(res, tuple) and res and res[0] == "SWITCH":
                idx = res[1] % len(menus)
            elif res is None:
                return None
            else:
                return items[res].get("action")

    def _menu_loop(self, x, y, items, sel):
        """One open dropdown. An item with a ``"theme"`` key is previewed while
        highlighted; the previous theme is back when the loop returns, and the
        chosen item's action is what applies a theme for good. A dropdown
        taller than the screen scrolls with the selection, and one that would
        leave the screen at the right is moved to the left."""
        w = max(14, max((display_width(parse_hotkey(it.get("label", ""))[0]) +
                         (display_width(it.get("hint", "")) + 3 if it.get("hint") else 0) + 4)
                        for it in items if not it.get("sep")))
        x = max(0, min(x, self.screen.cols - w))
        state = {"sel": sel, "top": 0}
        show = None                     # set once the preview is open

        def step(d):
            n = len(items)
            for _ in range(n):
                state["sel"] = (state["sel"] + d) % n
                it = items[state["sel"]]
                if not it.get("sep") and not it.get("disabled"):
                    break
            show(items[state["sel"]].get("theme"))

        def view(scr):
            """``(top, rows)`` of the items shown on this screen, with ``top``
            moved so the selection is among them. Recomputed on every use: a
            resize changes it."""
            rows = max(1, min(len(items), scr.rows - y - 2))
            top = min(state["top"], len(items) - rows)
            top = max(min(top, state["sel"]), state["sel"] - rows + 1)
            state["top"] = max(0, top)
            return state["top"], rows

        def draw(scr):
            top, rows = view(scr)
            h = rows + 2
            pal = self.palette          # a theme item previews another one
            m_bg, m_fg = _part(pal, "menu", "bg"), _part(pal, "menu", "fg")
            s_bg, s_fg = _part(pal, "menu", "selBg"), _part(pal, "menu", "selFg")
            border, off = _part(pal, "menu", "border"), _part(pal, "menu", "disabled")
            muted = _part(pal, "menu", "muted")
            scr.shadow(x, y, w, h)
            scr.box(x, y, w, h, border, m_bg, "single")
            for i, it in enumerate(items[top:top + rows], top):
                yy = y + 1 + i - top
                if it.get("sep"):
                    scr.box_divider(x, yy, w, _part(pal, "menu", "divider"), m_bg, "single")
                    continue
                on = i == state["sel"]
                fg = off if it.get("disabled") else (s_fg if on else m_fg)
                bg = s_bg if on else m_bg
                scr.fill(x + 1, yy, w - 2, 1, " ", fg, bg)
                text, hi, _ = parse_hotkey(it["label"])
                draw_hot(scr, x + 2, yy, text, hi, fg, bg, BOLD if on else 0)
                if it.get("hint"):
                    scr.text(x + w - 1 - display_width(it["hint"]), yy, it["hint"],
                             off if it.get("disabled") else (s_fg if on else muted), bg)
            if top > 0:
                scr.put(x + w - 2, y, "▲", border, m_bg)
            if top + rows < len(items):
                scr.put(x + w - 2, y + h - 1, "▼", border, m_bg)

        from .dialogs import list_id

        def handle(key):
            if isinstance(key, tuple):
                if len(key) < 3:
                    return self._CONTINUE        # ("PASTE", text): not a mouse event
                kind, mx, my = key[0], key[1], key[2]
                if kind == "MOUSE_DOWN":
                    # Click on a dropdown item -> activate immediately.
                    top, rows = view(self.screen)
                    idx = self._menu_item_at(items[top:top + rows], mx, my,
                                             (x, y, w, rows + 2))
                    if idx is not None:
                        return top + idx
                    # Click on a different menubar label -> switch menus.
                    mi = self._menubar_hit(mx, my)
                    if mi is not None:
                        return ("SWITCH", mi)
                    # Click anywhere else -> close the menu.
                    return None
                elif kind == "MOUSE_WHEEL_UP":
                    step(-1)
                elif kind == "MOUSE_WHEEL_DOWN":
                    step(1)
                return self._CONTINUE
            lid = list_id(self, key)
            if lid == "list.down":
                step(1)
            elif lid == "list.up":
                step(-1)
            elif key in ("LEFT", "RIGHT"):
                return key
            elif lid == "list.activate":
                return state["sel"]
            elif key in ("ESCAPE", "CTRL_Q", "CTRL_C"):
                return None
            elif isinstance(key, str):
                # Letter accelerator: a bare printable char (classic TV /
                # Windows behavior in an open menu) or its ALT_ form matches
                # an item's &-marked letter and activates it.
                ch = key[4:] if key.startswith("ALT_") else key
                idx = self._menu_accel_match(items, ch)
                if idx is not None:
                    return idx
            return self._CONTINUE

        with self._theme_preview() as show:
            if 0 <= sel < len(items):
                show(items[sel].get("theme"))
            return self.modal(handle, draw)

    def message_box(self, kind, title, lines, buttons=None):
        """Modal dialog. Returns the chosen button label."""
        from . import dialogs
        buttons = tuple(buttons) if buttons is not None else (i18n.t("dialog.ok"),)
        role = kind if kind in dialogs.ICONS else "info"
        i = dialogs.buttons_box(self, title, lines, buttons, len(buttons) - 1,
                                dialogs.ICONS[role], role, escape=0, pad=6, min_w=24, fill=False)
        return None if i is None else buttons[i]

    # ---- dialogs (E4) -------------------------------------------------------
    # Thin wrappers over console_ui/dialogs.py, which owns this family per the
    # plan's file layout. The import is function-local on purpose: dialogs.py
    # imports the widget modules, which import this one, so a module-level
    # import here would close that circle.
    def input_box(self, title, prompt, value="", masked=False):
        """Modal one-line prompt. Returns the string, or None if cancelled.
        See ``dialogs.input_box``."""
        from . import dialogs
        return dialogs.input_box(self, title, prompt, value=value, masked=masked)

    def confirm(self, title, text, yes=None, no=None):
        """Modal Yes/No dialog. True for yes; False for no, ESC or a close.
        See ``dialogs.confirm``."""
        from . import dialogs
        return dialogs.confirm(self, title, text, yes=yes, no=no)

    def choose(self, title, items, sel=0, on_highlight=None):
        """Modal single-select list. Returns the index, or None.
        See ``dialogs.choose``."""
        from . import dialogs
        return dialogs.choose(self, title, items, sel=sel,
                              on_highlight=on_highlight)

    #: A name under which ``file_dialog`` saves the folders files were chosen
    #: from, for the next run. None: they are forgotten when the program ends.
    recent_folders = None

    def file_dialog(self, title, start=".", mode="open", filters=None, *,
                    name="", ask_overwrite=False, links=True):
        """Modal file picker (``mode`` = "open" | "save" | "dir"). Returns the
        chosen path, or None. See ``dialogs.file_dialog``."""
        from . import dialogs
        return dialogs.file_dialog(self, title, start=start, mode=mode,
                                   filters=filters, name=name,
                                   ask_overwrite=ask_overwrite, links=links)

    def command_palette(self, commands=None, title=None):
        """Modal fuzzy command list over ``[(label, callback, keys), ...]``;
        runs the chosen ``callback(app)``. Without ``commands``: every
        enabled action the app and the focus path can run now
        (``palette_commands``); that list is what ``Ctrl+Shift+P`` (action
        ``app.palette``) opens. See ``dialogs.command_palette``."""
        from . import dialogs
        if commands is None:
            commands = self.palette_commands()
        return dialogs.command_palette(self, commands, title=title)

    def palette_commands(self):
        """``[(label, callback, keys text)]`` of the actions that can run
        now: the focused widget's and its parents' (group name in front),
        then the app's own; enabled ones only, the palette itself left
        out."""
        km = self._keys_fresh()
        reg = self.actions
        out, seen = [], set()

        def take(acts, target):
            cls = type(target) if target is not self else None
            for a in acts:
                if a.id in seen or a.id == "app.palette" or a.handler is None:
                    continue
                seen.add(a.id)
                if not a.is_enabled(target, self):
                    continue
                label = a.title()
                if a.group != "app":
                    label = "%s: %s" % (self.group_title(a.group), label)
                keys = ", ".join(self.key_text(k) for k in km._keys(a, cls))
                out.append((label, (lambda app, a=a, t=target: a.run(t, app)), keys))

        for w in self.focus_path():
            take(reg.for_class(type(w)), w)
        take(list(reg), self)
        return out

    def keys_dialog(self, title=None, save=True, app_name=None, path=None):
        """Modal list of every action with its keys: rebind by pressing a
        key (chords too), unbind, reset to the default; conflicts are
        marked. Changes apply at once and, when the app has a name in the
        config file (``config_name`` or ``app_name``), are saved to its
        block there. The action ``app.keys`` opens it (no default key).
        Returns True when a binding changed. See ``dialogs.keys_dialog``."""
        from . import dialogs
        return dialogs.keys_dialog(self, title=title, save=save, app_name=app_name,
                                   path=path)

    def help_popup(self, lines, title=None):
        """Boxed popup of text lines, dismissed by any key (scrollable when it
        does not fit). The bigger sibling of ``show_tooltip``'s keyboard
        fallback. See ``dialogs.help_popup``."""
        from . import dialogs
        return dialogs.help_popup(self, lines, title=title)


# Names this file used to bind at the top; they resolve on first access (see
# ``_lazy``), so ``console_ui.app.shutil`` and the rest keep working.
_lazy.install(globals(), {
    "contextlib": ("contextlib", None),
    "shutil": ("shutil", None),
    "threading": ("threading", None),
    "signal": ("signal", None),
    "datetime": ("datetime", None),
    "inspect": ("inspect", None),
    "json": ("json", None),
    "subprocess": ("subprocess", None),
    "cal_grid": ("console_ui.calendar_model", "cal_grid"),
    "cal_move": ("console_ui.calendar_model", "cal_move"),
    "intro": ("console_ui.intro", None),
})

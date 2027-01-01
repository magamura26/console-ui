"""
transport.py — the seam between ``App`` and whatever it talks to.

Every terminal touch the runtime makes goes through one object::

    class Transport:
        write(s)                      # frame bytes (str) out
        flush()
        read_events(first_timeout)    # -> list of decoded events (keys,
                                      #    mouse tuples, RESIZE, PASTE...)
        size(fallback=None)           # -> (cols, rows)
        enter(hover=False, ...)       # raw mode on  (App.run start)
        exit()                        # raw mode off (App.run end)
        inline_region                 # (top, rows) of an inline region | None
        inline_resize(cols, rows)     # lay the inline region out again
        bg_color()                    # terminal background '#rrggbb' | None
        ask_graphics(kitty=True)      # which pictures can it draw? | None
        wake()                        # make a blocked read_events return
        input_pending()               # would read_events return input now?
        set_readers(fds)              # watch extra fds in read_events?
        ready_readers()               # -> the watched fds found readable
        set_title(s) / bell()
        wants_sigwinch                # App arms SIGWINCH when True
        reports_resize                # reads deliver RESIZE events themselves
        last_write_s                  # seconds the last write + flush took

``TtyTransport`` is the default and is exactly the pre-2.4 behaviour:
``keyboard.RawMode``, ``keyboard.pump_input``, ``keyboard.query_bg_color``,
``sys.stdout`` and ``termsize.get_terminal_size``, every one of them looked up
**at call time** through its module, so the headless harness
(``console_ui.testing``) and the existing tests that patch those names keep
working unchanged.

``PipeTransport`` is the in-process backend: ``write`` appends to a list,
``read_events`` pulls already-decoded events from a queue, the size is fixed
(``resize()`` changes it and queues a RESIZE). Tests and embeddings (a web
front end, a bot) build an ``App(transport=PipeTransport(...))`` and need
no monkeypatching at all.

``RecordingTransport`` tees another transport's writes into an asciicast v2
file; ``App.run`` wraps the transport in one when ``CONUI_RECORD`` names a
file.

Inline mode (``App.inline = N``): ``enter(..., inline=N)`` (the keyword is
passed only when set, ``inline_keep=False`` only when the area is to be
erased at exit) draws in N rows under the cursor instead of on the
alternate screen (``keyboard.inline_layout``). ``inline_region`` is then
``(top, rows)``: the region's first terminal row (1-based) and its height;
None when the transport fell back to full screen (a Windows console without
virtual terminal processing) or is not inline. ``size()`` still answers
the whole terminal; the App draws ``rows`` rows. ``read_events`` hands
mouse reports over with region-relative rows (``inline_mouse``).
``inline_resize(cols, rows)`` is called by the App with each new terminal
size and returns True when it laid the region out again (the App then
repaints every cell).
"""
import os
import re
import sys
import time

from . import _lazy
from . import keyboard
from . import termsize

__all__ = ["Transport", "TtyTransport", "PipeTransport", "RecordingTransport",
           "inline_mouse"]

_TITLE_CONTROLS = re.compile("[\\x00-\\x1f\\x7f-\\x9f]")
_SURROGATES = re.compile("[\ud800-\udfff]")


#: May ``TtyTransport`` write a frame straight to the descriptor of the real
#: stdout? POSIX only. A Windows console takes its text through
#: ``sys.stdout``, which hands it to the console as UTF-16; a descriptor
#: write there would depend on the console's code page.
_DIRECT = os.name == "posix"


def _stdout_fd():
    """The descriptor ``TtyTransport.write`` writes a frame to, or None for
    "through ``sys.stdout``". A descriptor only where that is safe: on POSIX
    (``_DIRECT``), and only while ``sys.stdout`` is the stream the process
    started with. A replaced stream (``contextlib.redirect_stdout``, a test,
    a recorder) is never bypassed."""
    out = sys.stdout
    if not _DIRECT or out is None or out is not sys.__stdout__:
        return None
    try:
        return out.fileno()
    except (AttributeError, OSError, ValueError):
        return None


def _write_all(fd, data):
    """Write all of ``data`` (bytes) to descriptor ``fd``. ``os.write`` may
    take less than it is given (a pipe, a slow terminal), and a descriptor
    in non-blocking mode may take nothing for now: then wait until it is
    writable again."""
    view = memoryview(data)
    while view:
        try:
            n = os.write(fd, view)
        except BlockingIOError:
            import select           # rarely needed: not at start-up
            select.select([], [fd], [])
            continue
        view = view[n:]


#: Mouse reports outside an inline region that are dropped: a click, a
#: wheel notch or hover motion over the shell's output is not the app's.
#: Releases and drags are kept (with rows outside ``0 .. rows - 1``) so a
#: drag that leaves the region still ends.
_INLINE_DROP = frozenset(("MOUSE_DOWN", "MOUSE_MOVE", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"))


def inline_mouse(events, offset, rows):
    """``events`` with each mouse report's row made relative to an inline
    region whose first row is terminal row ``offset`` (0-based) and which
    is ``rows`` high; reports in ``_INLINE_DROP`` outside it are dropped.
    Other events pass unchanged. Returns a new list (or ``events`` itself
    when nothing in it is a mouse report)."""
    out = None
    for i, ev in enumerate(events):
        if not (isinstance(ev, tuple) and len(ev) >= 3 and isinstance(ev[0], str)
                and ev[0].startswith("MOUSE_")):
            if out is not None:
                out.append(ev)
            continue
        if out is None:
            out = list(events[:i])
        y = ev[2] - offset
        if not 0 <= y < rows and ev[0] in _INLINE_DROP:
            continue
        out.append((ev[0], ev[1], y) + tuple(ev[3:]))
    return events if out is None else out


def _kb():
    """The keyboard module as ``console_ui.app`` sees it. Normally this
    module's own import; a few legacy tests swap ``app.keyboard`` for a stub
    wholesale, and honouring that keeps them passing unchanged."""
    app_mod = sys.modules.get(__package__ + ".app")
    return getattr(app_mod, "keyboard", keyboard) if app_mod is not None else keyboard


class Transport:
    """Base class / protocol. Every method has a harmless default so a
    backend only overrides what it has."""

    # App arms a SIGWINCH handler only when this is True; a backend that
    # delivers ("RESIZE", cols, rows, None) tuples itself leaves it False.
    wants_sigwinch = False

    #: ``read_events`` delivers a ("RESIZE", cols, rows, None) tuple when
    #: the size changes. ``App(tick_interval=None)`` polls the size (a
    #: wake-up a second) only where neither this nor SIGWINCH reports it.
    reports_resize = False

    #: Seconds the last ``write`` took to hand its string over, the
    #: ``flush`` after it included. 0.0 for a backend that does not measure
    #: (an in-process one has nothing to wait for).
    last_write_s = 0.0

    def write(self, s):
        pass

    def flush(self):
        pass

    def read_events(self, first_timeout):
        """Block up to ``first_timeout`` seconds for input; return a list of
        decoded events (possibly empty)."""
        return []

    def size(self, fallback=None):
        return tuple(fallback) if fallback else (80, 24)

    def enter(self, hover=False, paste=False, focus=False, kitty=False):
        """Put the terminal in raw / alt-screen mode. Called once by run()."""

    def exit(self):
        """Undo ``enter``. Always called, even when run() raises."""

    #: ``(top, rows)`` while an inline region is set up, else None.
    inline_region = None

    def set_hover(self, on):
        """Pointer-motion reports on or off after ``enter`` (``App.set_hover``).
        No-op by default: a transport without a terminal has nothing to tell."""

    def inline_resize(self, cols, rows):
        """The terminal is now ``cols`` x ``rows``: lay the inline region
        out again. True when that wrote anything (the App repaints every
        cell). False by default (no inline region)."""
        return False

    def bg_color(self):
        """The terminal's background colour as '#rrggbb', or None."""
        return None

    def attributes(self):
        """The device attributes of the terminal, a frozenset of numbers (4
        is sixel graphics), or None while they are not known. The first call
        asks a terminal that can be asked; it never waits. None by default."""
        return None

    def can_ask_graphics(self):
        """Whether ``ask_graphics`` has a terminal to ask once the transport
        is entered. False by default."""
        return False

    def ask_graphics(self, kitty=True):
        """Ask the terminal which pictures it can draw and wait for what it
        says (``TtyTransport``): ``(answers, attributes)`` for
        ``termgfx.read_answers``. None when nobody can be asked, which is
        the default. ``App`` calls it once, between ``enter`` and the first
        frame. ``kitty=False`` leaves the kitty question out."""
        return None

    def wake(self):
        """Make a ``read_events`` blocked in another thread return early.
        No-op by default (the next tick picks the work up)."""

    def input_pending(self):
        """True when ``read_events`` would return input at once. Never
        blocks. False by default ("no pending input known"): the loop then
        paints the frame it was about to paint."""
        return False

    def set_readers(self, fds):
        """``App.add_reader``: watch the descriptors ``fds`` (a tuple of
        ints, possibly empty) in ``read_events`` from now on. A transport
        that can returns True; then a readable one makes ``read_events``
        return early (as ``wake`` does) and ``ready_readers`` reports it.
        False (the default) means "cannot": the App watches them itself."""
        return False

    def ready_readers(self):
        """The descriptors given to ``set_readers`` found readable since
        the last call; clears the record. Empty by default."""
        return ()

    def set_title(self, s):
        # The title sits inside an escape sequence: a control character in
        # it (ESC, BEL, the 8-bit terminator U+009C) would end the sequence
        # early and hand the rest to the terminal. A lone surrogate cannot be
        # encoded: U+FFFD, as in ``screen.clean``.
        s = _SURROGATES.sub("\ufffd", _TITLE_CONTROLS.sub("", str(s)))
        self.write("\x1b]2;%s\x1b\\" % s)
        self.flush()

    def bell(self):
        self.write("\x07")
        self.flush()


# Read ends of the wake pipes of the entered TtyTransports (POSIX), oldest
# first. The keyboard module selects on one: the newest. When that transport
# exits, the one before it gets the wake-up back.
_wake_pipes = []

# The entered TtyTransports, oldest first. The keyboard module watches the
# reader fds (``set_readers``) of the newest; when it exits, those of the
# one before it are watched again.
_entered = []


# --------------------------------------------------------------------------- #
class TtyTransport(Transport):
    """The real terminal: today's ``keyboard`` module plus ``sys.stdout``.

    Nothing is cached: ``keyboard.RawMode`` & co. are read from the module
    on every call, and ``sys.stdout`` on every write, so patches and
    ``contextlib.redirect_stdout`` take effect.

    ``write`` hands a frame over in one piece. On POSIX, while
    ``sys.stdout`` is the stream the process started with, the string is
    encoded once and written to the stream's descriptor until every byte is
    out (``_stdout_fd``, ``_write_all``). Everywhere else (a Windows
    console, a replaced ``sys.stdout``, a stream without a descriptor) it
    is one ``sys.stdout.write``, and ``flush`` sends it. ``last_write_s``
    is the time the last ``write`` and the ``flush`` after it took."""

    wants_sigwinch = sys.platform != "win32"
    # for a subclass with an __init__ of its own: not in raw mode, nothing typed
    _raw = _early = None

    @property
    def reports_resize(self):
        """Windows console backend: resizes arrive as console records (the
        msvcrt fallback reports none). POSIX: SIGWINCH does it."""
        if sys.platform != "win32":
            return False
        from . import keyboard_win
        return not keyboard_win._use_msvcrt[0]

    def __init__(self):
        self._raw = None
        # POSIX: (read_fd, write_fd) self-pipe; Windows: "win" while the
        # keyboard_win wake event is armed; None otherwise
        self._wake = None
        self._readers = ()           # fds App.add_reader asked to watch
        self.inline_region = None    # (top, rows) while inline
        self._mouse_off = 0          # 0-based terminal row of the region top
        # What was typed while ask_graphics waited, for the next read_events
        # (an empty list too: that read must not block, a wake() may have
        # ended one of the reads of the wait). None: nothing.
        self._early = None

    # -- output
    def write(self, s):
        t0 = time.perf_counter()
        fd = _stdout_fd()
        if fd is None:
            sys.stdout.write(s)
        else:
            out = sys.stdout
            out.flush()             # what went through the stream comes first
            _write_all(fd, s.encode(out.encoding or "utf-8", out.errors or "strict"))
        self.last_write_s = time.perf_counter() - t0

    def flush(self):
        t0 = time.perf_counter()
        sys.stdout.flush()
        self.last_write_s += time.perf_counter() - t0

    def paint_edges(self, screen):
        """Only address the local console while we own its alternate screen."""
        if (sys.platform == "win32" and self._raw is not None and not self.inline_region
                and sys.stdout is sys.__stdout__ and sys.stdout.isatty()):
            from .keyboard_win import paint_edges
            paint_edges(screen)

    # -- input
    def read_events(self, first_timeout):
        if self._early is not None:
            events, self._early = self._early, None
        else:
            events = _kb().pump_input(first_timeout=first_timeout)
        region = self.inline_region
        if region is not None and events:
            events = inline_mouse(events, self._mouse_off, region[1])
        return events

    def size(self, fallback=None):
        ts = termsize.get_terminal_size(tuple(fallback) if fallback else (80, 24))
        return ts.columns, ts.lines

    def enter(self, hover=False, paste=False, focus=False, kitty=False,
              inline=0, inline_keep=True):
        # Kwargs are passed only when opted in: the default call is exactly
        # the historical RawMode(), so stand-ins with the old signature
        # keep working and the terminal receives the same bytes as before.
        kw = {}
        if hover:
            kw["hover"] = True
        if paste:
            kw["paste"] = True
        if focus:
            kw["focus"] = True
        if kitty:
            kw["kitty"] = True
        if inline:
            kw["inline"] = int(inline)
            if not inline_keep:
                kw["inline_keep"] = False
        self._early = None
        self._raw = _kb().RawMode(**kw)
        self._raw.__enter__()
        self._sync_inline()
        self._open_wake()
        _entered.append(self)
        self._push_readers()

    #: What switches any-event tracking on and back to button-event tracking.
    HOVER_ON = "\x1b[?1003h"
    HOVER_OFF = "\x1b[?1003l\x1b[?1002h"

    def set_hover(self, on):
        """Switch pointer-motion reports while the terminal is entered. On
        POSIX this writes the tracking mode; on Windows the console reader
        has its own switch, which ``App.set_hover`` sets."""
        raw = self._raw
        if raw is None:
            return
        try:
            raw.hover = bool(on)
        except Exception:  # noqa: BLE001  a stand-in without the attribute
            pass
        if os.name != "nt":
            self.write(self.HOVER_ON if on else self.HOVER_OFF)
            self.flush()

    def _sync_inline(self):
        raw = self._raw
        region = getattr(raw, "region", None) if raw is not None else None
        if region is not None:
            region = (int(region[0]), int(region[1]))
            self._mouse_off = int(getattr(raw, "mouse_offset", region[0] - 1))
        self.inline_region = region

    def inline_resize(self, cols, rows):
        """Hand the new height to the RawMode's ``inline_resize``."""
        raw = self._raw
        fn = getattr(raw, "inline_resize", None) if self.inline_region is not None else None
        if fn is None:
            return False
        moved = bool(fn(rows))
        self._sync_inline()
        return moved

    def exit(self):
        raw, self._raw = self._raw, None
        self.inline_region = None
        try:
            if raw is not None:
                raw.__exit__(None, None, None)
        finally:
            self._close_wake()
            if self in _entered:
                _entered.remove(self)
                # back to the reader fds of the transport entered before
                # this one (an app run from a handler of a running app)
                set_fds = getattr(_kb(), "set_reader_fds", None)
                if set_fds is not None:
                    set_fds(_entered[-1]._readers if _entered else ())

    # -- extra descriptors (App.add_reader)
    def set_readers(self, fds):
        """POSIX: the keyboard module selects on ``fds`` next to stdin and
        the wake pipe (``keyboard.set_reader_fds``) while this transport is
        the newest entered one; True. False where the keyboard module has no
        such hook (Windows, a stand-in): the App then uses reader threads."""
        if getattr(_kb(), "set_reader_fds", None) is None:
            return False
        self._readers = tuple(fds)
        self._push_readers()
        return True

    def _push_readers(self):
        if _entered and _entered[-1] is self:
            set_fds = getattr(_kb(), "set_reader_fds", None)
            if set_fds is not None:
                set_fds(self._readers)

    def ready_readers(self):
        """``keyboard.take_ready_fds()`` while entered, else nothing."""
        if not (_entered and _entered[-1] is self):
            return ()
        take = getattr(_kb(), "take_ready_fds", None)
        return take() if take is not None else ()

    def bg_color(self):
        return _kb().query_bg_color()

    def attributes(self):
        """``keyboard.terminal_attributes()``; the first call while entered
        sends the question (``keyboard.ATTRIBUTES_QUERY``). The answer comes
        with the input, and ``read_events`` keeps it out of the events. A
        standard output that is no terminal is not asked."""
        kb = _kb()
        known = getattr(kb, "terminal_attributes", lambda: None)()
        if (known is None and self._raw is not None and sys.stdout.isatty()
                and getattr(kb, "expect_attributes", lambda: False)()):
            self.write(kb.ATTRIBUTES_QUERY)
            self.flush()
        return known

    def can_ask_graphics(self):
        """A standard output that is a terminal, with a keyboard backend that
        can keep the answers out of the keys (not msvcrt)."""
        if getattr(_kb(), "expect_answers", None) is None or not sys.stdout.isatty():
            return False
        if sys.platform == "win32":
            from . import keyboard_win
            return not keyboard_win._use_msvcrt[0]
        return True

    def ask_graphics(self, kitty=True):
        """One write with every question (``keyboard.KITTY_QUERY``,
        ``SIXEL_QUERY``, ``CELL_QUERY`` and, last, ``ATTRIBUTES_QUERY``, which
        every terminal answers), then reads until that last answer is there,
        for ``keyboard.ANSWERS_DEADLINE`` seconds at most. What was typed
        meanwhile is kept for ``read_events``, and an answer that comes later
        is kept out of the events by the keyboard module."""
        kb = _kb()
        names = ("kitty", "sixel", "cell") if kitty else ("sixel", "cell")
        if self._raw is None or not self.can_ask_graphics() or not kb.expect_answers(names):
            return None
        end = time.monotonic() + kb.ANSWERS_DEADLINE
        self.write((kb.KITTY_QUERY if kitty else "") + kb.SIXEL_QUERY + kb.CELL_QUERY
                   + kb.ATTRIBUTES_QUERY)
        self.flush()
        self._early = early = []
        while kb.terminal_attributes() is None and "EOF" not in early:
            left = end - time.monotonic()
            if left <= 0:
                break
            early.extend(kb.pump_input(first_timeout=left))
        return kb.terminal_answers(), kb.terminal_attributes()

    def input_pending(self):
        """``keyboard.input_pending()``: buffered bytes or a zero-timeout
        ``select`` on POSIX, a non-blocking console read on Windows. False
        while no real RawMode is entered (a stand-in reader in a test)."""
        if self._early:
            return True
        fn = getattr(_kb(), "input_pending", None)
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:                                # noqa: BLE001
            return False

    # -- wake pipe (App.post from a worker thread)
    def _open_wake(self):
        if sys.platform == "win32":
            # an event the console read waits on together with the console
            # handle (keyboard_win.wait_input)
            from . import keyboard_win
            if keyboard_win.arm_wake():
                self._wake = "win"
            return
        if not hasattr(os, "pipe"):
            return
        set_fd = getattr(keyboard, "set_wake_fd", None)
        if set_fd is None:
            return
        try:
            r, w = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w, False)
        except OSError:
            return
        self._wake = (r, w)
        _wake_pipes.append(r)
        set_fd(r)

    def _close_wake(self):
        if self._wake is None:
            return
        if self._wake == "win":
            self._wake = None
            from . import keyboard_win
            keyboard_win.disarm_wake()
            return
        r, w = self._wake
        self._wake = None
        if r in _wake_pipes:
            _wake_pipes.remove(r)
        set_fd = getattr(keyboard, "set_wake_fd", None)
        if set_fd is not None:
            # Back to the pipe of the transport entered before this one and
            # still open (an app run from a handler of a running app: the
            # outer loop reads again once the inner one is over), or None.
            set_fd(_wake_pipes[-1] if _wake_pipes else None)
        for fd in (r, w):
            try:
                os.close(fd)
            except OSError:
                pass

    def wake(self):
        """POSIX: one byte down the self-pipe ``read_events`` selects on.
        Windows: set the event the console read waits on together with the
        console handle (``keyboard_win.wake``). Callable from any thread;
        between enter and exit only."""
        w = self._wake
        if w is None:
            return
        if w == "win":
            from . import keyboard_win
            keyboard_win.wake()
            return
        try:
            os.write(w[1], b"\x00")
        except OSError:
            pass                       # full pipe = already awake

    def set_title(self, s):
        if sys.platform == "win32":
            from . import keyboard_win
            if keyboard_win.set_console_title(s):
                return
        Transport.set_title(self, s)


# --------------------------------------------------------------------------- #
class PipeTransport(Transport):
    """In-process backend: events in through a queue, ANSI out to a list.

    ``feed(*events)`` queues decoded events for the next ``read_events``;
    ``resize(cols, rows)`` changes ``size()`` and queues a RESIZE tuple;
    ``close()`` queues "EOF" (which ``App`` treats as quit). ``out`` holds
    every string written, ``text()`` joins them. A ``stream`` with a
    ``write`` method receives the output as well when given."""

    _WAKE = object()
    reports_resize = True           # resize() queues the RESIZE event

    def __init__(self, cols=80, rows=24, events=None, stream=None):
        self.cols, self.rows = int(cols), int(rows)
        if events is None:
            import queue
            events = queue.Queue()
        self.events = events
        self.out = []
        self.stream = stream
        self.entered = False
        self.titles = []
        self.bells = 0
        self.inline_region = None
        self._inline = 0

    # -- output
    def write(self, s):
        if s:
            self.out.append(s)
            if self.stream is not None:
                self.stream.write(s)

    def flush(self):
        if self.stream is not None and hasattr(self.stream, "flush"):
            self.stream.flush()

    def text(self):
        return "".join(self.out)

    def clear(self):
        del self.out[:]

    # -- input
    def feed(self, *events):
        """Queue events (key names, mouse tuples, ("PASTE", text)...). A
        list or tuple of events as the single argument is flattened."""
        if len(events) == 1 and isinstance(events[0], list):
            events = events[0]
        for ev in events:
            self.events.put(ev)

    def resize(self, cols, rows):
        self.cols, self.rows = int(cols), int(rows)
        self.events.put(("RESIZE", self.cols, self.rows, None))

    def close(self):
        self.events.put("EOF")

    def wake(self):
        self.events.put(self._WAKE)

    def input_pending(self):
        """Anything queued (a wake marker included: posted work waits)."""
        return not self.events.empty()

    def read_events(self, first_timeout):
        import queue
        try:
            first = self.events.get(timeout=first_timeout)
        except queue.Empty:
            return []
        out = []
        if first is not self._WAKE:
            out.append(first)
        limit = getattr(keyboard, "PUMP_MAX", 64)
        while len(out) < limit:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            if ev is not self._WAKE:
                out.append(ev)
        if self.inline_region is not None and out:
            out = self._inline_events(out)
        return out

    def _inline_events(self, events):
        """Mouse rows made region-relative, with the region a RESIZE read
        in the same batch gives from that event on."""
        region = self.inline_region
        out, run = [], []
        for ev in events:
            if isinstance(ev, tuple) and ev and ev[0] == "RESIZE":
                out.extend(inline_mouse(run, region[0] - 1, region[1]))
                run = []
                out.append(ev)
                n = keyboard.inline_rows(self._inline, ev[2])
                if n:
                    region = (ev[2] - n + 1, n)
            else:
                run.append(ev)
        out.extend(inline_mouse(run, region[0] - 1, region[1]))
        return out

    def size(self, fallback=None):
        return self.cols, self.rows

    def enter(self, hover=False, paste=False, focus=False, kitty=False,
              inline=0, inline_keep=True):
        """``inline=N``: an inline region of N rows (clamped) at the bottom
        of the pipe's screen, as a terminal that did not answer the cursor
        query would get. Nothing is written; mouse reports fed afterwards
        count rows from the top of the screen and are made region-relative
        like ``TtyTransport`` does."""
        self.entered = True
        self._inline = int(inline or 0)
        self.inline_region = None
        self._set_inline()

    def _set_inline(self):
        n = keyboard.inline_rows(self._inline, self.rows) if self._inline else 0
        old = self.inline_region
        self.inline_region = (self.rows - n + 1, n) if n else None
        return self.inline_region != old

    def inline_resize(self, cols, rows):
        if not self._inline:
            return False
        return self._set_inline()

    def exit(self):
        self.entered = False
        self.inline_region = None

    def bg_color(self):
        return "#000000"

    def set_title(self, s):
        self.titles.append(str(s))

    def bell(self):
        self.bells += 1


# --------------------------------------------------------------------------- #
class RecordingTransport(Transport):
    """Tee: forwards everything to ``inner`` and logs each write with a
    ``time.monotonic`` offset; ``exit()`` writes the asciicast v2 file."""

    def __init__(self, inner, path):
        self.inner = inner
        self.path = path
        self.events = []
        self._t0 = time.monotonic()
        self.wants_sigwinch = inner.wants_sigwinch

    @property
    def reports_resize(self):
        return getattr(self.inner, "reports_resize", False)

    @property
    def last_write_s(self):
        """The wrapped transport's ``last_write_s``."""
        return getattr(self.inner, "last_write_s", 0.0)

    def write(self, s):
        if s:
            self.events.append((time.monotonic() - self._t0, s))
        self.inner.write(s)

    def flush(self):
        self.inner.flush()

    def read_events(self, first_timeout):
        return self.inner.read_events(first_timeout)

    def size(self, fallback=None):
        return self.inner.size(fallback)

    @property
    def inline_region(self):
        """The wrapped transport's ``inline_region``."""
        return getattr(self.inner, "inline_region", None)

    def inline_resize(self, cols, rows):
        fn = getattr(self.inner, "inline_resize", None)
        return bool(fn(cols, rows)) if fn is not None else False

    def enter(self, **kw):
        self._t0 = time.monotonic()
        self.events = []
        self.inner.enter(**kw)

    def exit(self):
        try:
            self.inner.exit()
        finally:
            self.save()

    def save(self):
        import json
        cols, rows = self.inner.size((80, 24))
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"version": 2, "width": cols, "height": rows,
                                "timestamp": int(time.time()),
                                "env": {"TERM": "xterm-256color"}}) + "\n")
            for t, s in self.events:
                f.write(json.dumps([round(t, 6), "o", s]) + "\n")

    def bg_color(self):
        return self.inner.bg_color()

    def attributes(self):
        fn = getattr(self.inner, "attributes", None)
        return fn() if fn is not None else None

    def can_ask_graphics(self):
        fn = getattr(self.inner, "can_ask_graphics", None)
        return bool(fn()) if fn is not None else False

    def ask_graphics(self, kitty=True):
        """The wrapped transport's; the questions are not in the recording."""
        fn = getattr(self.inner, "ask_graphics", None)
        return fn(kitty) if fn is not None else None

    def wake(self):
        self.inner.wake()

    def input_pending(self):
        fn = getattr(self.inner, "input_pending", None)
        return bool(fn()) if fn is not None else False

    def set_readers(self, fds):
        fn = getattr(self.inner, "set_readers", None)
        return bool(fn(fds)) if fn is not None else False

    def ready_readers(self):
        fn = getattr(self.inner, "ready_readers", None)
        return fn() if fn is not None else ()

    def set_hover(self, on):
        self.inner.set_hover(on)

    def set_title(self, s):
        self.inner.set_title(s)

    def bell(self):
        self.inner.bell()


# Modules this file used to import at the top (see ``_lazy``).
_lazy.install(globals(), {"json": ("json", None),
                          "queue": ("queue", None),
                          "shutil": ("shutil", None)})

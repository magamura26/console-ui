"""
widgets_localterm.py -- a shell (or any program) in a widget (conmux plan, U7.1).

``LocalTerminal`` runs one child process on a PTY inside the app's own
process: ``ptyproc`` starts it, ``vt.Vt`` keeps the screen the child
describes, ``TerminalView`` draws it, and ``App.add_reader`` wakes the loop
when the child printed something. No thread, no polling while the child is
quiet.

    term = LocalTerminal(app, ["bash"], w=80, h=24, on_exit=lambda status: ...)
    app.add(term.view)              # a TerminalView; Flex and ScrollView hold it too
    app.key_capture = term.view.capture     # focused, it gets Tab and Ctrl+C too
    ...
    term.close()                    # hang up, reap; call it before the app ends

Linux and other POSIX systems only: constructing one on Windows raises
``OSError`` (there is no PTY). ``widgets_shell.ShellTerminal`` runs on both:
it is this class on POSIX and a pseudoconsole (ConPTY) on Windows. Importing
this module works everywhere.

Data flow
---------
Output. The master descriptor is non-blocking and watched with
``App.add_reader``. A callback reads until ``EAGAIN`` or ``READ_BUDGET``
(256 KiB), calls ``Vt.feed`` once with what it got and invalidates the app.
A flood leaves the loop room for input, timers and frames between two
callbacks. The emulator's replies (device attributes, cursor position,
colour queries) go back to the child through the same write path.

Synchronized output (mode 2026). A child that brackets a screen update with
``CSI ? 2026 h`` and ``CSI ? 2026 l`` is shown whole updates only: while the
mode is on after a feed the source is ``frozen`` (the view shows again what
it drew last, see ``GridSource``) and the app is not invalidated; the feed
that ends the update shows it. An update that is still open after
``SYNC_TIMEOUT`` seconds is shown as it is, and so is all output from then
until the mode goes off, so a child that never ends its update only
delays one frame.

Input. The view hands every key, paste and mouse event to a sink that
encodes it with ``keyenc`` using the child's current modes (``Vt.modes``:
application cursor keys, bracketed paste, mouse reporting, kitty flags) and
writes the bytes to the master. A write that does not fit (the child does
not read) leaves the rest in a queue of at most ``MAX_QUEUE`` bytes (input
that would overfill it is refused whole: ``write`` returns False); the
queue is flushed when the child next prints and by a 5 ms timer that runs
only while the queue is not empty. Nothing blocks the loop. A mouse event the
child did not ask for (mouse mode off) is not taken by the sink, so the view
selects text and the wheel scrolls the history, as in any terminal emulator.

Size. The view's size is the terminal's size: when a draw finds the view at
another size, ``Vt.resize`` and ``ptyproc.set_size`` follow (the child gets
SIGWINCH). The emulator does not reflow.

Colours. The 16 ANSI colours and the 256-colour cube come from ``palette``
(256 or 16 ``"#rrggbb"`` entries; xterm's defaults when None), the default
foreground and background are the roles ``fg`` and ``bg`` of the view, so
they follow the app's theme. Call ``retheme()`` after changing ``palette``.

End of the child. The master is read to its end (EIO / EOF), the child is
reaped with ``waitpid(WNOHANG)`` (on Linux 5.3+ a ``pidfd`` watched through
``add_reader`` tells when it exits, even while a grandchild keeps the PTY
open), ``[exited N]`` is written into the screen, ``status`` is set and
``on_exit(status)`` runs once. ``status`` is the exit code, or ``-N`` when the
child died of signal N (``os.waitstatus_to_exitcode``). The master descriptor
is closed at that point; the screen and the history stay readable.

``close()`` hangs up (SIGHUP to the child's process group, the master is
closed), reaps it when it is gone and sends SIGKILL after ``kill_after``
seconds when it is not, all through the app's timers and readers (no sleep).

A failed emulator. A panic in the native core makes ``Vt`` raise
RuntimeError and marks it ``failed`` (see ``vt_core``); every later call
raises too. The terminal takes that from a feed, a resize or a draw as an
end: it stops reading, closes as ``close()`` does (``on_exit`` is not
called), sets ``error`` and puts a new ``Vt`` of the same size in place of
the failed one, with the line ``[terminal emulator failed: pane closed]``.
The app's loop goes on. Any other RuntimeError goes on to the caller.

Environment of the child: ``TERM=xterm-256color``, ``COLORTERM=truecolor`` and
``CONUI_GRAPHICS=cells`` (a console_ui program in it draws pictures with cells)
over a copy of ``os.environ``, then ``env``. What is not emulated is
``Vt``'s list (no sixel or kitty graphics, no DECSLRM, no DECCOLM).
"""
import errno
import os
import sys

from .keyenc import encode_key, encode_mouse, encode_paste
from .widgets_term import GridSource, TerminalView

__all__ = ["LocalTerminal", "VtSource", "READ_BUDGET", "MAX_QUEUE",
           "SYNC_TIMEOUT"]

#: Bytes one reader callback takes from the PTY at most.
READ_BUDGET = 256 * 1024
#: Bytes of input kept for a child that does not read; more is refused.
MAX_QUEUE = 1 << 20
#: Seconds between attempts to flush the input queue.
FLUSH_EVERY = 0.005
#: Seconds a synchronized update (mode 2026) may hold the view back.
SYNC_TIMEOUT = 0.1

_WINDOWS_MSG = ("LocalTerminal needs a POSIX system (Linux, macOS, WSL): "
                "Windows has no PTY; use console_ui.widgets_shell.ShellTerminal")
_CHUNK = 65536


class VtSource(GridSource):
    """A ``vt.Vt`` as a ``GridSource``: visible rows through ``Vt.row``
    (default colours become the roles ``fg`` / ``bg``), history lines
    through ``Vt.history_rows`` (no history on the alternate screen). Rows
    are cached per generation, so a frame converts only what changed."""

    def __init__(self, vt, palette=None, fg="text", bg="winBg"):
        self.vt = vt
        self.palette = palette
        self.fg, self.bg = fg, bg
        self._rows = {}             # y -> (the Vt.row tuple, our row)
        self._key = None
        self._table = None          # cellcodec.screen_table over vt.styles
        self._tkey = None
        self._hist = {}
        self._epoch = 0

    def reset(self):
        """Forget what was converted (a palette or role change)."""
        self._key = None
        self._tkey = None
        self._epoch += 1

    # ---- GridSource -------------------------------------------------------
    @property
    def cols(self):
        return self.vt.cols

    @property
    def rows(self):
        return self.vt.rows

    @property
    def gen(self):
        return self.vt.gen

    @property
    def top(self):
        return self.vt.top

    @property
    def epoch(self):
        return self.vt.epoch + self._epoch

    @property
    def failed(self):
        # (readable on a failed pane, unlike everything else of it)
        return getattr(self.vt, "failed", False)

    @property
    def history(self):
        vt = self.vt
        if vt.modes.alt_screen:
            return 0
        return max(0, vt.top - vt.history_first)

    def cursor(self):
        x, y, visible, shape = self.vt.cursor()
        return x, y, visible, (shape or None)

    def rows_since(self, gen):
        return [y for y, _r in self.vt.rows_since(gen)]

    def row(self, y):
        vt = self.vt
        got = vt.row(y, self.palette, self.bg)
        key = (vt.epoch, self._epoch, id(self.palette))
        if key != self._key:
            self._key = key
            self._rows = {}
        c = self._rows.get(y)
        if c is not None and c[0] is got:
            return c[1]
        fg, bg = self.fg, self.bg
        ch, f, b, a = got
        out = (ch, [fg if v is None else v for v in f],
               [bg if v is None else v for v in b], a)
        self._rows[y] = (got, out)
        return out

    def blit(self, ch, fg, bg, at, base, stride, nrows, width, only):
        """Live rows straight into the cell lists of a ``Screen`` (see
        ``GridSource``): the emulator's own kernel when it has one (the
        compiled ``Vt``), the same cells as ``row`` through
        ``Screen.cells``. False without one: the view draws the rows."""
        kernel = getattr(self.vt, "blit", None)
        if kernel is None:
            return False
        return kernel(ch, fg, bg, at, base, stride, 0, nrows, 0, width, only,
                      self.palette, self.fg, self.bg)

    def history_row(self, line):
        vt = self.vt
        if line >= vt.top or line < vt.history_first:
            return None
        key = (vt.epoch, self._epoch)
        if self._tkey != key:
            self._tkey = key
            self._table = None
            self._hist = {}
        got = self._hist.get(line)
        if got is not None:
            return got
        rows = vt.history_rows(line, 1)
        if not rows:
            return None
        from .cellcodec import expand_row, screen_table
        self._table = screen_table(vt.styles, self.palette, self.fg, self.bg,
                                   self._table)
        r = rows[0]
        out = expand_row(r[0], r[1], self._table)
        if len(self._hist) > 512:
            self._hist.clear()
        self._hist[line] = out
        return out


class _FitView(TerminalView):
    """A ``TerminalView`` that makes its terminal the size of the view
    before it draws."""

    def __init__(self, *args, **kw):
        TerminalView.__init__(self, *args, **kw)
        object.__setattr__(self, "_lt", None)

    def draw(self, scr, t, app, focused):
        lt = self._lt
        if lt is not None and getattr(lt.vt, "failed", False):
            lt._pane_failed("failed in an earlier call")
        if lt is not None and self.w > 0 and self.h > 0:
            lt._fit(self.w, self.h)
        TerminalView.draw(self, scr, t, app, focused)


def _send_event(ev, modes, write):
    """Translate a terminal-view event for either a PTY or a pseudoconsole."""
    if isinstance(ev, str):
        write(encode_key(ev, modes))
        return True
    if isinstance(ev, tuple) and ev:
        kind = ev[0]
        if kind == "PASTE":
            write(encode_paste(ev[1], modes))
            return True
        data = encode_mouse(ev, modes)
        if data:
            write(data)
            return True
        if (kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and modes.alt_screen
                and modes.alt_scroll and not modes.mouse_mode):
            key = "UP" if kind == "MOUSE_WHEEL_UP" else "DOWN"
            write(encode_key(key, modes) * 3)
            return True
    return False


class LocalTerminal(object):
    """One child process on a PTY, drawn by ``view`` (see the module text).

    ``LocalTerminal(app, argv=None, x=0, y=0, w=80, h=24, env=None, cwd=None,
    on_exit=None, on_title=None, history_limit=10000, palette=None,
    fg="text", bg="winBg", kill_after=1.0, clipboard=False)``

    ``argv`` defaults to ``[$SHELL or /bin/sh]``. ``x, y, w, h`` place the
    view and give the first terminal size (a layout container resizes the
    view later; the terminal follows). ``env`` is a mapping added to the
    child's environment (a value of None removes the variable). ``on_exit``
    is called with ``status`` once, ``on_title`` with the new window title
    each time the child sets one. ``clipboard=True`` lets the child write
    the app's clipboard through OSC 52 (a clipboard read is never answered).
    A child that cannot start raises ``OSError`` here.

    Attributes: ``view`` (the ``TerminalView``), ``vt`` (the emulator),
    ``source`` (its ``GridSource``), ``pid``, ``status`` (None while the
    child runs, see the module text), ``closed``, ``title`` (OSC 0 / 2),
    ``error`` (None, or why the emulator failed; see the module text).
    Methods: ``write(bytes)`` (raw input to the child), ``send_key(name)``,
    ``paste(text)``, ``resize(cols, rows)`` (when the view is not what sets
    the size), ``retheme()``, ``close()``."""

    def __init__(self, app, argv=None, x=0, y=0, w=80, h=24, env=None, cwd=None,
                 on_exit=None, on_title=None, history_limit=10000, palette=None,
                 fg="text", bg="winBg", kill_after=1.0, clipboard=False):
        if os.name != "posix" or sys.platform == "win32":
            raise OSError(errno.ENOSYS, _WINDOWS_MSG)
        from . import ptyproc
        from .vt import Vt
        self.app = app
        self.on_exit = on_exit
        self.on_title = on_title
        self.kill_after = float(kill_after)
        self.status = None
        self.closed = False
        self.reaped = False             # waitpid has returned for the child
        self._ptyproc = ptyproc
        self._wq = bytearray()          # input the child has not taken yet
        self._wtimer = None
        self._ktimer = None
        self._rtimer = None
        self._stimer = None             # runs while the source is frozen
        self._sync_late = False         # the update in progress timed out
        self._eof = False
        self._title = ""
        self.dropped = 0                # input bytes refused by a full queue
        self.error = None               # why the emulator failed, see _pane_failed
        if argv is None:
            argv = [os.environ.get("SHELL") or "/bin/sh"]
        full = dict(os.environ)
        full["TERM"] = "xterm-256color"
        full["COLORTERM"] = "truecolor"
        full["CONUI_GRAPHICS"] = "cells"    # the emulator drops sixel and kitty pictures
        for k, v in (env or {}).items():
            if v is None:
                full.pop(k, None)
            else:
                full[k] = v
        w, h = max(1, int(w)), max(1, int(h))
        self._size = (w, h)             # a failed pane cannot tell its size
        self.vt = Vt(w, h, history_limit=history_limit, on_reply=self.write,
                     on_clipboard=self._clipboard if clipboard else None)
        self.source = VtSource(self.vt, palette, fg, bg)
        self.view = _FitView(x, y, w, h, self.source, self._sink, fg=fg, bg=bg)
        object.__setattr__(self.view, "_lt", self)
        self.pid, self.fd = ptyproc.spawn(argv, w, h, env=full, cwd=cwd)
        os.set_blocking(self.fd, False)
        app.add_reader(self.fd, self._on_master)
        self._pidfd = None
        try:
            self._pidfd = os.pidfd_open(self.pid)
        except (AttributeError, OSError):
            pass
        if self._pidfd is not None:
            app.add_reader(self._pidfd, self._on_pid)

    # ---- public -----------------------------------------------------------
    @property
    def title(self):
        """The window title the child set (OSC 0 / 2), "" until it does."""
        return self.vt.title

    @property
    def running(self):
        """True while the child has not exited and the terminal is open."""
        return self.status is None and not self.closed

    def write(self, data):
        """Send raw bytes to the child (what a keyboard would type). What
        the child does not take at once waits in a queue of ``MAX_QUEUE``
        bytes. True when all of ``data`` was taken. False when none of it
        was: it does not fit the queue (then ``dropped`` counts it), or the
        child is gone."""
        if self.fd is None:
            return False
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        if len(self._wq) + len(data) > MAX_QUEUE:
            self.dropped += len(data)
            return False
        if not data:
            return True
        if self._wq:
            self._enqueue(data)
            return True
        try:
            n = os.write(self.fd, data)
        except BlockingIOError:
            n = 0
        except InterruptedError:
            n = 0
        except OSError:
            return False                # the child is gone: EIO ends it
        if n < len(data):
            self._enqueue(data[n:])
        return True

    def send_key(self, name):
        """Type a key by name (``"ENTER"``, ``"CTRL_C"``, ``"UP"``, ...).
        Returns what ``write`` returns."""
        return self.write(encode_key(name, self.vt.modes))

    def paste(self, text):
        """Paste ``text`` (bracketed when the child asked for it). Returns
        what ``write`` returns."""
        return self.write(encode_paste(text, self.vt.modes))

    def alone(self):
        """None: not told here. See ``ShellTerminal.alone``."""
        return None

    def drain(self):
        """Read now what the child printed, without waiting for the loop."""
        if self.fd is not None:
            self._drain()               # the end of the output is for the loop

    def resize(self, cols, rows):
        """Set the terminal size now. A view in a layout does this itself
        on its next draw."""
        self._fit(cols, rows)

    def retheme(self):
        """Redraw with the current ``palette`` / ``fg`` / ``bg`` of the
        source (after assigning them)."""
        self.source.reset()
        self.app.invalidate()

    def close(self):
        """Hang up and reap the child; safe to call again. The reaping and
        the SIGKILL after ``kill_after`` seconds run on the app's loop."""
        if self.closed:
            return
        self.closed = True
        self.view.sink = None
        self._cancel("_wtimer")
        self._thaw()
        self._wq = bytearray()
        if self.fd is not None:
            self.app.remove_reader(self.fd)
        if self.status is not None or self.reaped:
            self._cleanup()
            return
        self._signal(self._sig("SIGHUP"))
        self._close_master()
        if self._try_reap() is not None:
            return
        self._ktimer = self.app.call_later(self.kill_after, self._kill)
        if self._pidfd is None:
            self._poll_reap()

    # ---- size, input ----------------------------------------------------------
    def _fit(self, cols, rows):
        vt = self.vt
        cols, rows = max(1, int(cols)), max(1, int(rows))
        try:
            if (cols, rows) == (vt.cols, vt.rows):
                return
            vt.resize(cols, rows)
        except RuntimeError as exc:
            if not getattr(vt, "failed", False):
                raise
            self._size = (cols, rows)
            self._pane_failed(exc)
            return
        self._size = (cols, rows)
        if self.fd is not None:
            try:
                self._ptyproc.set_size(self.fd, cols, rows)
            except OSError:
                pass

    def _sink(self, ev):
        if self.fd is None:
            # exited: keys and pastes are spent, the mouse still selects and
            # scrolls
            return not (isinstance(ev, tuple) and ev[0] != "PASTE")
        return _send_event(ev, self.vt.modes, self.write)

    def _enqueue(self, data):
        self._wq += data
        if self._wtimer is None:
            self._wtimer = self.app.call_later(FLUSH_EVERY, self._flush)

    def _flush(self):
        self._wtimer = None
        fd = self.fd
        while self._wq and fd is not None:
            try:
                n = os.write(fd, self._wq)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self._wq = bytearray()
                return
            del self._wq[:n]
        if self._wq and fd is not None:
            self._wtimer = self.app.call_later(FLUSH_EVERY, self._flush)

    # ---- output -----------------------------------------------------------------
    def _on_master(self):
        if self.fd is None:
            return
        eof = self._drain()
        if eof:
            self._eof = True
            self.app.remove_reader(self.fd)     # EIO stays readable
            self._exit_check()

    def _drain(self):
        """Read what the child printed (at most ``READ_BUDGET``), feed the
        emulator once, invalidate. True at the end of the output."""
        fd = self.fd
        parts = []
        total = 0
        eof = False
        while total < READ_BUDGET:
            try:
                data = os.read(fd, min(_CHUNK, READ_BUDGET - total))
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                eof = True
                break
            if not data:
                eof = True
                break
            parts.append(data)
            total += len(data)
        if parts:
            vt = self.vt
            try:
                vt.feed(parts[0] if len(parts) == 1 else b"".join(parts))
            except RuntimeError as exc:
                if not getattr(vt, "failed", False):
                    raise
                self._pane_failed(exc)
                return False            # closed: nothing more to read
            title = vt.title
            if title != self._title:
                self._title = title
                if self.on_title is not None:
                    self.on_title(title)
            if self._wq and self._wtimer is None:
                self._flush()
            if self._sync_check():
                self.app.invalidate()
        return eof

    # ---- synchronized output (mode 2026) ----------------------------------------
    def _sync_check(self):
        """After a feed: True when the screen may be shown. False inside
        a synchronized update; the source is then frozen for at most
        ``SYNC_TIMEOUT`` seconds."""
        src = self.source
        if not self.vt.modes.sync:
            self._sync_late = False
            if src.frozen:
                self._thaw()
            return True
        if self._sync_late:
            return True
        if not src.frozen:
            src.frozen = True
            self._stimer = self.app.call_later(SYNC_TIMEOUT, self._sync_timeout)
        return False

    def _sync_timeout(self):
        self._stimer = None
        if self.source.frozen:
            self.source.frozen = False
            self._sync_late = True      # shown as it comes until the mode is off
            self.app.invalidate()

    def _thaw(self):
        self.source.frozen = False
        self._cancel("_stimer")

    def _clipboard(self, selection, data):
        try:
            self.app.copy(data.decode("utf-8", "replace"))
        except Exception:               # noqa: BLE001 - a policy hook never breaks the loop
            pass

    # ---- the end of the child ---------------------------------------------------
    def _on_pid(self):
        """The pidfd is readable: the child has exited."""
        if self.closed:
            self._try_reap()
            return
        for _ in range(8):              # what it printed last
            if self.fd is None or self._drain():
                break
        self._exit_check()

    def _exit_check(self):
        status = self._try_reap()
        if self.closed:
            return                      # (a failed emulator closed it: close() reaps)
        if status is not None:
            self._finish(status)
        elif self._pidfd is None:
            self._poll_reap()           # no pidfd: look again soon

    def _poll_reap(self, delay=0.005):
        if self._rtimer is not None or self.reaped:
            return
        self._rtimer = self.app.call_later(delay, self._poll_tick, delay)

    def _poll_tick(self, delay):
        self._rtimer = None
        if self.reaped:
            return
        if self.closed:
            self._try_reap()
        else:
            if self.fd is not None and not self._eof:
                self._drain()
            status = self._try_reap()
            if status is not None and not self.closed:
                self._finish(status)
                return
        if not self.reaped:
            self._poll_reap(min(0.25, delay * 2))

    def _try_reap(self):
        """waitpid(WNOHANG): the exit code once the child is reaped, else
        None. After ``close`` it finishes the clean-up itself."""
        if self.reaped:
            return self.status
        try:
            pid, st = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            pid, st = self.pid, 0
        except InterruptedError:
            return None
        if pid == 0:
            return None
        self.reaped = True
        try:
            code = os.waitstatus_to_exitcode(st)
        except (AttributeError, ValueError):
            code = (os.WEXITSTATUS(st) if os.WIFEXITED(st)
                    else -os.WTERMSIG(st) if os.WIFSIGNALED(st) else st)
        if self.closed:
            self.status = code
            self._cleanup()
        return code

    def _finish(self, code):
        """The child was reaped while the terminal was open."""
        if self.status is not None:
            return
        self.status = code
        if self.fd is not None:
            for _ in range(8):          # whatever is left in the PTY
                if self._drain():
                    break
        if code >= 0:
            text = "[exited %d]" % code
        else:
            text = "[exited by signal %d]" % -code
        if getattr(self.vt, "failed", False):
            self._pane_failed("failed in an earlier call")
        vt = self.vt
        x = vt.cursor()[0]
        vt.feed(("\x1b[0m\x1b[?25l" + ("\r\n" if x else "") + "\x1b[2m" + text
                 + "\x1b[0m\r\n"))
        self._thaw()                    # (it may have died inside an update)
        self._cleanup()
        self.app.invalidate()
        if self.on_exit is not None:
            self.on_exit(code)

    def _pane_failed(self, exc):
        """The emulator failed (a panic in the native core, see
        ``vt_core``): it raises RuntimeError from now on. Reading stops,
        the child is hung up as ``close()`` does it, and the view gets a
        new ``Vt`` of the same size with one line that says so; ``error``
        keeps the reason. The loop goes on."""
        from .vt import Vt
        self.error = str(exc)
        cols, rows = self._size
        vt = Vt(cols, rows)
        vt.feed("\x1b[?25l\x1b[2m[terminal emulator failed: pane closed]\x1b[0m\r\n")
        self.vt = vt
        self.source.vt = vt
        self.source.reset()
        self.close()
        self.app.invalidate()

    def _cleanup(self):
        """Release descriptors, timers and readers."""
        self._cancel("_wtimer")
        self._cancel("_ktimer")
        self._cancel("_rtimer")
        self._thaw()
        self._wq = bytearray()
        if self.fd is not None:
            self.app.remove_reader(self.fd)
            self._close_master()
        if self._pidfd is not None:
            self.app.remove_reader(self._pidfd)
            try:
                os.close(self._pidfd)
            except OSError:
                pass
            self._pidfd = None

    def _close_master(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _cancel(self, name):
        h = getattr(self, name)
        if h is not None:
            h.cancel()
            setattr(self, name, None)

    @staticmethod
    def _sig(name):
        import signal
        return getattr(signal, name)

    def _signal(self, sig):
        try:
            os.killpg(self.pid, sig)
        except OSError:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def _kill(self):
        self._ktimer = None
        if not self.reaped:
            self._signal(self._sig("SIGKILL"))
            if self._try_reap() is None and self._pidfd is None:
                self._poll_reap()

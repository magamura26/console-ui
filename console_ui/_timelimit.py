"""
_timelimit.py - end a regular expression that takes too long.

A pattern a user typed can need more steps than anybody will wait for
(``(a+)+$`` on a line of thirty letters). ``re`` has no time limit, and it
holds the GIL while it matches, so the loop stands still, on a worker thread
too. What it does look at meanwhile, every few thousand steps on the main
thread, are signals: ``run`` has one raised when the time is up, and its
handler raises ``TooSlow`` out of the match.

POSIX: ``SIGALRM`` from ``setitimer``. Windows: a timer of the system calls
``PyErr_SetInterrupt``, which needs no GIL; no signal reaches the process or
the console. A Ctrl+C in the meantime goes to the handler it belongs to.

There is no limit, and ``fn`` runs as if called directly, off the main
thread, where another part of the program uses that timer or has a handler
that Python did not set, and on 32-bit Windows.
"""
import signal
import sys
import threading
import time

__all__ = ["TooSlow", "run"]


class TooSlow(Exception):
    """The time was up before the match had ended."""


def _arm(seconds):
    """``(signal number, start, stop)`` of a timer, or None without one."""
    if sys.platform != "win32":
        if not hasattr(signal, "setitimer") or signal.getitimer(signal.ITIMER_REAL)[0]:
            return None
        return (signal.SIGALRM, lambda: signal.setitimer(signal.ITIMER_REAL, seconds),
                lambda: signal.setitimer(signal.ITIMER_REAL, 0))
    k32, fire = _windows()
    if k32 is None:
        return None
    import ctypes
    timer = ctypes.c_void_p()

    def start():
        # WT_EXECUTEINTIMERTHREAD | WT_EXECUTEONLYONCE
        if not k32.CreateTimerQueueTimer(ctypes.byref(timer), None, fire, None,
                                         max(1, int(seconds * 1000)), 0, 0x28):
            timer.value = None

    def stop():
        if timer.value is not None:     # INVALID_HANDLE_VALUE: wait for a call under way
            k32.DeleteTimerQueueTimer(None, timer, ctypes.c_void_p(-1))

    return signal.SIGINT, start, stop


_win = []


def _windows():
    """``(kernel32, address of PyErr_SetInterrupt)``, or ``(None, None)``."""
    if not _win:
        try:
            import ctypes
            from ctypes import wintypes
            if ctypes.sizeof(ctypes.c_void_p) != 8:
                raise OSError("the callback has another calling convention")
            k32 = ctypes.WinDLL("kernel32")
            k32.CreateTimerQueueTimer.argtypes = [
                ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.ULONG]
            k32.DeleteTimerQueueTimer.argtypes = [ctypes.c_void_p] * 3
            _win.append((k32, ctypes.cast(ctypes.pythonapi.PyErr_SetInterrupt, ctypes.c_void_p)))
        except (ImportError, AttributeError, OSError):
            _win.append((None, None))
    return _win[0]


def run(fn, seconds):
    """``fn()``, or ``TooSlow`` when it has not ended after ``seconds``. Only
    for a ``fn`` that changes nothing: it can be left at any point."""
    if threading.current_thread() is not threading.main_thread():
        return fn()
    armed = _arm(seconds)
    if armed is None:
        return fn()
    signum, start, stop = armed
    old = signal.getsignal(signum)
    if old is None:
        return fn()
    running = [True]
    began = time.monotonic()

    def ended(num, frame):
        if time.monotonic() - began < seconds / 2.0:    # not the timer: Ctrl+C
            if callable(old):
                old(num, frame)
        elif running[0]:
            running[0] = False
            raise TooSlow()

    signal.signal(signum, ended)
    try:
        try:
            start()
            return fn()
        finally:
            running[0] = False      # (``ended`` can raise up to here)
    finally:
        stop()
        # (what has fired by now is dealt with before the handler changes)
        signal.signal(signum, old)

"""Give freed memory back to the system (X5.6).

A flood leaves the allocator with pages it no longer uses: rows built for
the screen, raw history blocks before their compression, read buffers.
glibc keeps them (only the top of the heap is trimmed on its own).
``trim()`` calls ``malloc_trim(0)``, which releases the free pages inside
every arena. It does not reach the small-object allocator of Python
(pymalloc keeps its 256 KiB arenas until all of one is free).

The server asks for a trim after the housekeeping that follows a flood
(``conmux.panes``) through a ``Trimmer``: the call takes milliseconds, and
``ctypes`` releases the GIL for it, so it runs on a thread that lives for
that call and the loop does not wait. Nothing asks on an idle server.

glibc only: where the C library has no ``malloc_trim`` (musl, macOS) or
``ctypes`` is missing, ``trim()`` does nothing and returns False, and a
``Trimmer`` starts no thread once that is known. ``ctypes`` is imported at
the first call, not with the server (it adds about 1 MB to the process,
once).
"""
import threading

__all__ = ["trim", "available", "Trimmer"]

_fn = None          # None: not looked up yet; False: not there


def _lookup():
    global _fn
    _fn = False
    try:
        import ctypes
        fn = ctypes.CDLL(None).malloc_trim      # AttributeError: no such symbol
        fn.argtypes = [ctypes.c_size_t]
        fn.restype = ctypes.c_int
        _fn = fn
    except Exception:  # noqa: BLE001 - no ctypes, no dlopen(NULL), no symbol
        _fn = False
    return _fn


def available():
    """True when ``trim`` does something on this system."""
    return bool(_lookup() if _fn is None else _fn)


def trim():
    """Ask the allocator to return its free pages. True when it was
    asked, False where it cannot be."""
    fn = _lookup() if _fn is None else _fn
    if not fn:
        return False
    try:
        fn(0)
    except Exception:  # noqa: BLE001
        return False
    return True


class Trimmer(object):
    """``request()`` runs ``trim()`` off the calling thread. One thread at
    a time, alive only for the call; a request made while it runs makes it
    trim once more before it ends, so what was freed last is covered."""

    def __init__(self):
        self._lock = threading.Lock()
        self._due = False
        self._thread = None         # the thread while it runs
        self._last = None           # the one started last (join)
        #: requests, and calls of ``trim`` that did something (stats, tests)
        self.requests = 0
        self.runs = 0

    def request(self):
        """Ask for a trim; returns at once. Nothing where the C library
        is known to have no such call."""
        if _fn is False:
            return
        self.requests += 1
        with self._lock:
            self._due = True
            if self._thread is not None:
                return
            t = self._thread = self._last = threading.Thread(
                target=self._run, name="conmux-trim", daemon=True)
        t.start()

    def _run(self):
        while True:
            with self._lock:
                if not self._due:
                    self._thread = None
                    return
                self._due = False
            if trim():
                self.runs += 1

    def join(self, timeout=None):
        """Wait for a trim in progress (shutdown, tests)."""
        t = self._last
        if t is not None:
            t.join(timeout)
            if not t.is_alive():
                self._last = None

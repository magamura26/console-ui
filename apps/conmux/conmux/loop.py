"""The server's event loop: one selector, one timer heap, no threads.

Every wait is ``selector.select(timeout)`` with the timeout taken from the
earliest timer; with no timer the wait has no timeout, so an idle server
makes no wake-up at all. Callbacks run on the loop thread; ``after_pass``
hooks run once after the I/O and the timers of a pass (the server cuts its
frames there, after every pane read in that pass was fed).

    loop = Loop()
    loop.add_reader(fd, on_read)            # fd or socket
    loop.add_writer(fd, on_write)
    h = loop.call_later(0.05, fn, arg)      # h.cancel()
    loop.after_pass.append(hook)
    while loop.running: loop.run_once()

Standard library only.
"""
import heapq
import itertools
import selectors
import time

__all__ = ["Loop", "Timer"]

_READ = selectors.EVENT_READ
_WRITE = selectors.EVENT_WRITE


class Timer(object):
    """A pending call; ``cancel()`` it, ``active`` tells whether it will run."""
    __slots__ = ("when", "fn", "args", "active")

    def __init__(self, when, fn, args):
        self.when = when
        self.fn = fn
        self.args = args
        self.active = True

    def cancel(self):
        self.active = False
        self.fn = None
        self.args = None


class Loop(object):
    def __init__(self, clock=time.monotonic):
        self.sel = selectors.DefaultSelector()
        self.clock = clock
        self._heap = []
        self._seq = itertools.count()
        self.after_pass = []
        self.running = True
        #: selector returns (every wake-up, with or without events)
        self.passes = 0
        #: errors raised by callbacks (logged by ``on_error``)
        self.errors = 0
        self.on_error = None

    # ---- fds -------------------------------------------------------------------
    def _set(self, fd, which, cb):
        try:
            key = self.sel.get_key(fd)
        except KeyError:
            key = None
        if key is None:
            if cb is None:
                return
            data = [None, None]
            data[which] = cb
            self.sel.register(fd, _READ if which == 0 else _WRITE, data)
            return
        data = key.data
        data[which] = cb
        mask = (_READ if data[0] is not None else 0) | (_WRITE if data[1] is not None else 0)
        if not mask:
            self.sel.unregister(fd)
        elif mask != key.events:
            self.sel.modify(fd, mask, data)

    def add_reader(self, fd, cb):
        self._set(fd, 0, cb)

    def remove_reader(self, fd):
        self._set(fd, 0, None)

    def add_writer(self, fd, cb):
        self._set(fd, 1, cb)

    def remove_writer(self, fd):
        self._set(fd, 1, None)

    def remove(self, fd):
        """Forget ``fd`` entirely (before it is closed)."""
        try:
            self.sel.unregister(fd)
        except (KeyError, ValueError):
            pass

    def watching(self, fd):
        try:
            key = self.sel.get_key(fd)
        except (KeyError, ValueError):
            return 0
        return key.events

    # ---- timers -----------------------------------------------------------------
    def call_at(self, when, fn, *args):
        t = Timer(when, fn, args)
        heapq.heappush(self._heap, (when, next(self._seq), t))
        return t

    def call_later(self, delay, fn, *args):
        return self.call_at(self.clock() + delay, fn, *args)

    def timers(self):
        """Number of live timers (tests: an idle server holds none)."""
        return sum(1 for _w, _s, t in self._heap if t.active)

    def _timeout(self):
        heap = self._heap
        while heap and not heap[0][2].active:
            heapq.heappop(heap)
        if not heap:
            return None
        d = heap[0][0] - self.clock()
        return d if d > 0 else 0

    # ---- running ----------------------------------------------------------------
    def _call(self, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - one bad callback must not stop the server
            self.errors += 1
            if self.on_error is not None:
                self.on_error(fn, e)
            else:
                raise

    def run_once(self, limit=None):
        """One pass: wait (at most ``limit`` seconds when given), handle
        the events, the due timers and the ``after_pass`` hooks."""
        timeout = self._timeout()
        if limit is not None and (timeout is None or timeout > limit):
            timeout = limit
        events = self.sel.select(timeout)
        self.passes += 1
        for key, mask in events:
            data = key.data
            if mask & _READ and data[0] is not None:
                self._call(data[0])
            if mask & _WRITE and data[1] is not None:
                self._call(data[1])
        heap = self._heap
        if heap:
            now = self.clock()
            while heap and heap[0][0] <= now:
                t = heapq.heappop(heap)[2]
                if t.active:
                    fn, args = t.fn, t.args
                    t.cancel()
                    self._call(fn, *args)
        for hook in self.after_pass:
            self._call(hook)

    def run(self):
        while self.running:
            self.run_once()

    def stop(self):
        self.running = False

    def close(self):
        self.sel.close()

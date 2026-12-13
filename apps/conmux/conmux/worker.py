"""One background thread for the server's slow work: compressing and
writing recording blocks, writing the flight-recorder ring, saving replays.

zlib and file writes release the GIL, so this runs beside the loop thread.
The loop thread only hands over references (``submit``); results come back
through a pipe the loop selects on, and ``on_done`` runs on the loop thread.

    w = Worker(loop)
    ok = w.submit(fn, (a, b), size=nbytes, on_done=cb)   # False: queue full
    cb(result, exc)                                     # on the loop thread

Bounded: jobs whose ``size`` would push the queued bytes past ``max_bytes``
are refused (``force=True`` jobs, such as closing a file, always go in).
The thread starts with the first job and then waits on a condition: an idle
server makes no wake-up for it. Standard library only.
"""
import collections
import os
import threading

__all__ = ["Worker", "MAX_QUEUE_BYTES"]

#: bytes of queued work the loop may hand over before jobs are refused
MAX_QUEUE_BYTES = 32 << 20


class Worker(object):
    def __init__(self, loop, max_bytes=MAX_QUEUE_BYTES, on_error=None):
        self.loop = loop
        self.max_bytes = max_bytes
        self.on_error = on_error
        self._cv = threading.Condition()
        self._jobs = collections.deque()
        self._done = collections.deque()
        self.queued = 0                 # bytes queued (loop thread's view)
        self.refused = 0                # jobs refused because the queue was full
        self.jobs = 0
        self._busy = False
        self._stop = False
        self._thread = None
        self._r = self._w = -1

    def _start(self):
        r, w = os.pipe()                # O_CLOEXEC: panes never inherit it
        os.set_blocking(r, False)
        os.set_blocking(w, False)
        self._r, self._w = r, w
        self.loop.add_reader(r, self._drain)
        t = threading.Thread(target=self._run, name="conmux-worker", daemon=True)
        self._thread = t
        t.start()

    def submit(self, fn, args=(), size=0, on_done=None, force=False):
        """Queue ``fn(*args)``; False when refused (queue over its cap)."""
        if self._stop:
            return False
        if not force and self.queued + size > self.max_bytes:
            self.refused += 1
            return False
        if self._thread is None:
            self._start()
        with self._cv:
            self.queued += size
            self._jobs.append((fn, args, size, on_done))
            self._cv.notify()
        return True

    def _run(self):
        cv = self._cv
        jobs = self._jobs
        while True:
            with cv:
                while not jobs and not self._stop:
                    self._busy = False
                    cv.notify_all()
                    cv.wait()
                if not jobs:
                    self._busy = False
                    cv.notify_all()
                    return
                fn, args, size, on_done = jobs.popleft()
                self._busy = True
            res = exc = None
            try:
                res = fn(*args)
            except Exception as e:  # noqa: BLE001 - reported on the loop thread
                exc = e
            with cv:
                self.queued -= size
                self.jobs += 1
            if on_done is not None or exc is not None:
                self._done.append((on_done, res, exc, fn))
                try:
                    os.write(self._w, b"x")
                except (BlockingIOError, OSError):
                    pass                # a byte is pending already

    def _drain(self):
        try:
            os.read(self._r, 4096)
        except (BlockingIOError, InterruptedError):
            pass
        self.run_done()

    def run_done(self):
        """Run the completion callbacks that are due (loop thread)."""
        done = self._done
        while done:
            on_done, res, exc, fn = done.popleft()
            if exc is not None and on_done is None:
                if self.on_error is not None:
                    self.on_error(fn, exc)
                continue
            if on_done is not None:
                on_done(res, exc)

    def wait_idle(self, timeout=None):
        """Block until every queued job ran (shutdown, tests); True when idle."""
        if self._thread is None:
            return True
        with self._cv:
            return self._cv.wait_for(lambda: not self._jobs and not self._busy, timeout)

    @property
    def idle(self):
        return not self._jobs and not self._busy

    def close(self, timeout=10.0):
        """Finish the queue, stop the thread, run the last callbacks."""
        if self._thread is not None:
            with self._cv:
                self._stop = True
                self._cv.notify_all()
            self._thread.join(timeout)
            self.run_done()
            self.loop.remove(self._r)
            os.close(self._r)
            os.close(self._w)
            self._thread = None
        self._stop = True

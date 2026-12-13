"""History compression off the loop thread (X5.6).

In a flood the emulator closes a 64 KiB history block every millisecond or
two and, with the byte budget full, has to compress each one; inside
``Vt.feed`` that is half of the loop thread's time. ``console_ui.vt`` hands
the raw block out instead (``on_compress(token, block)``) and takes the
compressed one back later (``Vt.compressed(token, data)``). This module is
the other side: one thread that compresses (zlib releases the GIL, so it
runs beside the feed) and gives the results to the loop thread.

    comp = Compressor(loop, deliver)
    comp.submit(pane_id, token, block)      # loop thread; the Vt's on_compress
    deliver(pane_id, token, data)           # loop thread, some passes later
    comp.forget(pane_id)                    # the pane is gone
    comp.close()                            # the server is going away

The thread exists only while there is work: it starts with a block and ends
after ``QUIET`` seconds without one, so an idle server runs no thread and
no timer. It sees bytes and nothing else: no pane, no emulator. Results
reach the loop through a wake pipe the loop selects on (one byte per batch
of results). Nothing here limits the queue: the emulator hands out at most
``console_ui.vt.PENDING_MAX`` blocks per pane and compresses the next one
itself.

A pane killed with blocks on the way: ``forget`` drops its queued blocks,
and a result that still arrives finds no pane (``deliver`` looks the pane
up by id, and ids are not reused). ``close`` drops the queue, waits for the
block in hand and closes the pipe; ``submit`` then raises, which makes the
emulator compress the block itself.
"""
import collections
import os
import threading

from console_ui import vt_history

__all__ = ["Compressor", "QUIET"]

#: seconds without a block after which the thread ends
QUIET = 0.25


class Compressor(object):
    def __init__(self, loop, deliver):
        self.loop = loop
        self.deliver = deliver
        self._cond = threading.Condition(threading.Lock())
        self._jobs = collections.deque()    # (pane id, token, raw block)
        self._done = collections.deque()    # (pane id, token, compressed block)
        self._thread = None                 # the thread while it takes jobs
        self._started = []                  # threads that may still be alive (close joins)
        self._notified = False              # a wake byte is on its way and not consumed
        self._closed = False
        self._r = self._w = -1
        #: blocks handed over, threads started, results delivered (stats, tests)
        self.blocks = 0
        self.starts = 0
        self.delivered = 0
        self.bytes_in = 0
        self.bytes_out = 0

    # ---- the loop thread -------------------------------------------------------------
    def submit(self, pane_id, token, block):
        """Queue one raw block; its compressed form comes through
        ``deliver``. Raises RuntimeError after ``close``."""
        if self._closed:
            raise RuntimeError("the compressor is closed")
        if self._r < 0:
            r, w = os.pipe()                # O_CLOEXEC: panes never inherit it
            os.set_blocking(r, False)
            os.set_blocking(w, False)
            self._r, self._w = r, w
            self.loop.add_reader(r, self._woken)
        self.blocks += 1
        self.bytes_in += len(block)
        t = None
        with self._cond:
            self._jobs.append((pane_id, token, block))
            if self._thread is None:
                t = self._thread = threading.Thread(
                    target=self._run, name="conmux-compress", daemon=True)
            else:
                self._cond.notify()
        if t is not None:
            # one takes jobs at a time; the one before may still be on its way out
            self._started = [x for x in self._started if x.is_alive()]
            self._started.append(t)
            self.starts += 1
            t.start()

    def forget(self, pane_id):
        """The pane is gone: its queued blocks are dropped (a result
        already made is dropped by ``deliver``'s owner)."""
        with self._cond:
            if self._jobs:
                keep = [j for j in self._jobs if j[0] != pane_id]
                if len(keep) != len(self._jobs):
                    self._jobs.clear()
                    self._jobs.extend(keep)

    def _woken(self):
        try:
            while os.read(self._r, 4096):
                pass
        except (BlockingIOError, InterruptedError):
            pass
        self.run_done()

    def run_done(self):
        """Deliver the results that are in (loop thread)."""
        with self._cond:
            items = list(self._done)
            self._done.clear()
            self._notified = False
        for pane_id, token, data in items:
            self.delivered += 1
            if data is not None:
                self.bytes_out += len(data)
            self.deliver(pane_id, token, data)

    @property
    def busy(self):
        """True while a thread is alive or results wait (tests)."""
        return bool(self._jobs or self._done or any(t.is_alive() for t in self._started))

    def stats(self):
        return {"blocks": self.blocks, "delivered": self.delivered, "threads": self.starts,
                "bytes_in": self.bytes_in, "bytes_out": self.bytes_out,
                "queued": len(self._jobs), "alive": int(self._thread is not None)}

    def close(self):
        """Stop: the queue is dropped, the block in hand is finished and
        dropped too, the pipe closed. No result is delivered after it."""
        self._closed = True
        with self._cond:
            self._jobs.clear()
            self._cond.notify_all()
        for t in self._started:
            t.join()
        self._started = []
        with self._cond:
            self._done.clear()
        if self._r >= 0:
            self.loop.remove(self._r)
            os.close(self._r)
            os.close(self._w)
            self._r = self._w = -1

    # ---- the thread ------------------------------------------------------------------
    def _run(self):
        cond = self._cond
        jobs = self._jobs
        me = threading.current_thread()
        compress = vt_history.compress_block
        while True:
            with cond:
                if not jobs and not self._closed:
                    cond.wait(QUIET)
                if not jobs or self._closed:
                    # under the lock, so the next submit starts a new thread
                    if self._thread is me:
                        self._thread = None
                    return
                pane_id, token, block = jobs.popleft()
            try:
                data = compress(block)
            except Exception:  # noqa: BLE001 - the emulator compresses it itself
                data = None
            with cond:
                if self._closed:
                    continue
                self._done.append((pane_id, token, data))
                wake = not self._notified
                self._notified = True
            if wake:
                try:
                    os.write(self._w, b"\0")
                except (BlockingIOError, InterruptedError):
                    pass                    # a wake is pending anyway
                except OSError:
                    pass                    # closed

"""The server's panes: spawning through a ``PtyHost``, feeding, budgets,
input, resizes, housekeeping, exits.

    ps = PaneSet(loop, sock_path, on_change, on_exit)
    pane = ps.spawn(argv, cols, rows, client_env, cwd)
    ps.write(pane, b"ls\\r")          # -> end offset, or -1
    ps.resize(pane, 120, 40)          # debounced: at most one per 50 ms
    ps.kill(pane)

``on_change(pane)`` runs after a feed that changed the pane's generation (or
its synchronized-output mode); ``on_exit(pane, status)`` when its process is
gone. Everything runs on the loop thread.

History blocks are compressed on a thread (``conmux.compress``, X5.6): the
emulator hands a raw block out, the compressed one comes back on the loop
thread and is given to the pane it came from, if that pane still lives. A
block under ``COMPRESS_MIN`` bytes stays in the feed: its zlib costs less
than the way to the thread and back (short lines: a block of 4 096 lines
of ``yes`` is 25 kB and takes 20 us).
When the housekeeping of a pane that printed ``TRIM_BYTES`` or more ends,
the allocator is asked to return its free pages (``conmux.memtrim``): on a
thread that lives for that one call (it takes milliseconds, and ``ctypes``
releases the GIL for it), so the loop does not wait for it.
A pane whose emulator failed (a panic in the native core) gets a new one
from ``model.Pane.vt_failed``, in a feed, a resize or a housekeeping; the
loop and the other panes go on.
"""
import os
import time

from conmux import compress as _compress
from conmux import host as _host
from conmux import memtrim
from conmux import model

__all__ = ["PaneSet", "RESIZE_INTERVAL", "QUIET"]

#: at most one resize of a pane per this many seconds
RESIZE_INTERVAL = 0.05
#: a pane is quiet (housekeeping may run) after this long without output
QUIET = 1.0
#: seconds of housekeeping per timer call at most
HOUSEKEEP_SLICE = 0.004
#: history compression on a thread (off: inside the feed, as before X5.6)
COMPRESS_THREAD = True
#: raw blocks smaller than this are compressed inside the feed all the same
COMPRESS_MIN = 32 << 10
#: a pane that printed this much since its last housekeeping ends the next
#: one with a trim of the allocator (0: never trim)
TRIM_BYTES = 1 << 20


class PaneSet(object):
    def __init__(self, loop, sock_path, on_change, on_exit, on_clipboard=None,
                 host=None, history=None, spill_factory=None, host_factory=None):
        self.loop = loop
        self.sock_path = sock_path
        self.on_change = on_change
        self.on_exit = on_exit
        self.on_clipboard = on_clipboard
        self.history = history
        self.spill_factory = spill_factory
        if host is None:
            host = (host_factory or _host.LocalPtyHost)(loop, self._output, self._exited)
        self.host = host
        self.panes = {}
        self._next = 1
        #: the thread side of history compression; None: inside the feed
        self.compressor = (_compress.Compressor(loop, self._compressed)
                           if COMPRESS_THREAD else None)
        self.trimmer = memtrim.Trimmer()
        self.base_env = dict(os.environ)
        #: recorder hooks (``conmux.recorder``): output after its feed, input
        #: the PTY took, a pane being forgotten
        self.on_output = None
        self.on_input = None
        self.on_forget = None

    def get(self, pane_id):
        return self.panes.get(pane_id)

    def peek_id(self):
        """The id the next ``spawn`` will use."""
        return self._next

    # ---- life ----------------------------------------------------------------------
    def spawn(self, argv, cols, rows, client_env=(), cwd=None):
        """A new pane running ``argv`` (None: ``$SHELL -l``) at the given
        size; raises OSError when the program cannot start."""
        pid_ = self._next
        if not argv:
            argv = [model.default_shell(self.base_env), "-l"]
        if not cwd or not os.path.isdir(cwd):
            cwd = self.base_env.get("HOME") or "/"
            if not os.path.isdir(cwd):
                cwd = "/"
        spill = self.spill_factory(pid_) if self.spill_factory is not None else None
        pane = model.Pane(pid_, cols, rows, argv, history=self.history,
                          on_reply=lambda data, i=pid_: self.host.write(i, data),
                          on_clipboard=(lambda sel, data, i=pid_: self._clipboard(i, sel, data)),
                          on_spill=spill.add if spill is not None else None)
        if self.compressor is not None:
            pane.vt.on_compress = lambda token, block, p=pane: self._compress(p, token, block)
        pane.spill = spill
        pane.on_reset = self._vt_reset
        env = model.pane_env(self.base_env, client_env, self.sock_path, pid_, cwd)
        try:
            pane.pid = self.host.spawn(pid_, argv, cols, rows, env, cwd)
        except BaseException:
            if spill is not None:
                spill.close()
            raise
        self._next += 1
        self.panes[pid_] = pane
        pane.last_out = self.loop.clock()
        return pane

    def adopt(self, pane_id, argv, cols, rows, pid=0, snapshot=None, spill=None, factory=None):
        """A pane whose process runs already (X9: taken over from another
        server through the PTY host): its emulator is ``snapshot``
        (``Vt.snapshot()`` bytes) when given, else blank at ``cols`` x
        ``rows``; ``spill`` an open ``SpillStore`` (None: a new one). The
        caller hands the host its master. ``factory``: the pane's class
        (F6.1: a file-manager pane), called like ``model.Pane``."""
        if spill is None and self.spill_factory is not None:
            spill = self.spill_factory(pane_id)
        pane = (factory or model.Pane)(
            pane_id, cols, rows, argv, history=self.history,
            on_reply=lambda data, i=pane_id: self.host.write(i, data),
            on_clipboard=(lambda sel, data, i=pane_id: self._clipboard(i, sel, data)),
            on_spill=spill.add if spill is not None else None)
        if self.compressor is not None:
            pane.vt.on_compress = lambda token, block, p=pane: self._compress(p, token, block)
        pane.spill = spill
        pane.on_reset = self._vt_reset
        if snapshot is not None:
            try:
                pane.vt.restore(snapshot)
            except ValueError:
                pass
            pane.cols, pane.rows = pane.vt.cols, pane.vt.rows
        pane.want = (cols, rows)
        pane.pid = pid
        self.panes[pane_id] = pane
        if pane_id >= self._next:
            self._next = pane_id + 1
        pane.last_out = self.loop.clock()
        return pane

    def register(self, make):
        """Register a pane that has no process yet (a file-manager pane,
        F3): ``make(pane_id)`` builds it with the id the next ``spawn``
        would have used. A process it starts later runs on the host under
        that id (``host.spawn(pane.id, ...)``)."""
        pid_ = self._next
        pane = make(pid_)
        pane.on_reset = self._vt_reset
        self._next += 1
        self.panes[pid_] = pane
        pane.last_out = self.loop.clock()
        return pane

    def kill(self, pane):
        """End the pane's process and forget the pane."""
        self.host.kill(pane.id)
        self.forget(pane)

    def forget(self, pane):
        """Drop a pane whose process is gone (or was killed)."""
        if self.panes.get(pane.id) is pane:
            del self.panes[pane.id]
            if self.on_forget is not None:
                self.on_forget(pane)
        for t in (pane.hk_timer, pane.resize_timer):
            if t is not None:
                t.cancel()
        pane.hk_timer = pane.resize_timer = None
        if self.compressor is not None:
            self.compressor.forget(pane.id)     # its blocks on the way are dropped
            pane.vt.on_compress = None          # and the pane -> callback -> pane cycle
        if pane.spill is not None:
            pane.spill.close()
            pane.spill = None

    def shutdown(self):
        self.host.shutdown()
        if self.compressor is not None:
            self.compressor.close()             # no result after this
        self.trimmer.join()
        for pane in list(self.panes.values()):
            self.forget(pane)

    # ---- output --------------------------------------------------------------------
    def _output(self, pane_id, data):
        pane = self.panes.get(pane_id)
        if pane is None or pane.dead:
            return
        vt = pane.vt
        gen = vt.gen
        sync = vt.modes.sync
        t_read = time.perf_counter()
        if pane.feed(data):
            self.host.set_budget(pane_id, pane.budget)
        if self.on_output is not None:
            self.on_output(pane, data)
        pane.hk_fed += len(data)
        now = self.loop.clock()
        pane.last_out = now
        if pane.hk_timer is None:
            pane.hk_timer = self.loop.call_at(now + QUIET, self._housekeep, pane)
        if pane.vt is not vt:
            # the emulator failed in this feed and was replaced (model.Pane):
            # the old one raises on every call, the new screen goes out
            pane.sync_since = None
            if not pane.out_t:
                pane.out_t = t_read
            self.on_change(pane)
            return
        if vt.gen != gen or vt.modes.sync != sync:
            if vt.modes.sync and not sync:
                pane.sync_since = now
            elif not vt.modes.sync:
                pane.sync_since = None
            if not pane.out_t:
                pane.out_t = t_read
            self.on_change(pane)

    def _housekeep(self, pane):
        """Compress history while the pane is quiet; reschedules itself
        while the pane is busy or work is left, stops when done."""
        pane.hk_timer = None
        if self.panes.get(pane.id) is not pane:
            return
        now = self.loop.clock()
        if now - pane.last_out < QUIET:
            pane.hk_timer = self.loop.call_at(pane.last_out + QUIET, self._housekeep, pane)
            return
        end = time.perf_counter() + HOUSEKEEP_SLICE
        more = True
        while more and time.perf_counter() < end:
            try:
                more = pane.vt.housekeep()
            except RuntimeError as exc:
                if not pane.vt_failed(exc):
                    raise
                self.on_change(pane)
                return
        if more:
            pane.hk_timer = self.loop.call_later(0.0, self._housekeep, pane)
        else:
            fed = pane.hk_fed
            pane.hk_fed = 0
            if TRIM_BYTES and fed >= TRIM_BYTES:
                # the flood is over and its history packed: what it left
                # free goes back to the system
                self.trimmer.request()

    def _compress(self, pane, token, block):
        """The emulator's ``on_compress``: the block goes to the thread,
        a small one back at once (None: compress it yourself)."""
        if len(block) < COMPRESS_MIN:
            pane.vt.compressed(token, None)
        else:
            self.compressor.submit(pane.id, token, block)

    def _compressed(self, pane_id, token, data):
        """A compressed history block is back from the thread."""
        pane = self.panes.get(pane_id)
        if pane is not None:
            pane.vt.compressed(token, data)

    def _vt_reset(self, pane):
        """``pane.on_reset``: its emulator failed and was replaced
        (``model.Pane``). Blocks on the way to the compressor belong to the
        old one; the spill store numbers lines the new one starts again."""
        if self.compressor is not None:
            self.compressor.forget(pane.id)
            pane.vt.on_compress = lambda token, block, p=pane: self._compress(p, token, block)
        if pane.spill is not None:
            pane.spill.close()
            pane.spill = None

    def _clipboard(self, pane_id, sel, data):
        pane = self.panes.get(pane_id)
        if pane is not None and self.on_clipboard is not None:
            self.on_clipboard(pane, sel, data)

    def _exited(self, pane_id, status):
        pane = self.panes.get(pane_id)
        if pane is None:
            return
        self.on_exit(pane, status)

    # ---- input ---------------------------------------------------------------------
    def write(self, pane, data):
        if pane.dead:
            return -1
        end = self.host.write(pane.id, data)
        if end >= 0 and self.on_input is not None:
            self.on_input(pane, data)
        return end

    def written(self, pane):
        return self.host.written(pane.id)

    # ---- size ----------------------------------------------------------------------
    def resize(self, pane, cols, rows):
        """Ask for a new size; applied at once when the last resize is
        ``RESIZE_INTERVAL`` old, else by one timer at that time."""
        pane.want = (max(1, cols), max(1, rows))
        if pane.want == (pane.cols, pane.rows):
            return
        now = self.loop.clock()
        if now >= pane.resize_ok:
            self._apply_size(pane)
        elif pane.resize_timer is None:
            pane.resize_timer = self.loop.call_at(pane.resize_ok, self._resize_due, pane)

    def _resize_due(self, pane):
        pane.resize_timer = None
        if self.panes.get(pane.id) is pane:
            self._apply_size(pane)

    def _apply_size(self, pane):
        cols, rows = pane.want
        if (cols, rows) == (pane.cols, pane.rows):
            return
        try:
            pane.vt.resize(cols, rows)
        except RuntimeError as exc:
            if not getattr(pane.vt, "failed", False):
                raise
            pane.cols, pane.rows = cols, rows   # the new emulator has the new size
            pane.vt_failed(exc)
        pane.cols, pane.rows = pane.vt.cols, pane.vt.rows
        pane.resize_ok = self.loop.clock() + RESIZE_INTERVAL
        if not pane.dead:
            self.host.resize(pane.id, pane.cols, pane.rows)
        if not pane.out_t:
            pane.out_t = time.perf_counter()
        self.on_change(pane)

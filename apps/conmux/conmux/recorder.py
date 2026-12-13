"""The recorder: one record encoder per pane (``Tap``), the places its
records go (``FileSink`` for a ``.cmrec`` file, ``RingSink`` for the flight
recorder), and the server glue (``RecorderService``: hooks, timers,
commands).

Activity only. A pane that does not change writes nothing and arms no
timer. A change (cell content, cursor position / visibility / shape,
title, size) marks the pane's tap dirty; after the pass (after the clients'
frames went out) the tap emits at once if its interval has passed, else
one timer per tap fires at the end of the interval: at most ``RATE``
records per second, ``FLOOD_RATE`` while the pane floods (its input rate
passed ``FLOOD_BPS``). A burst that leaves the grid, cursor and title as
they were writes nothing: the tap keeps one ``array('Q')`` of row hashes
(the only row hashes in conmux) and sends only rows whose hash changed.

One encoder, several sinks. DIFF and KEYFRAME bodies are encoded once and
handed to every sink that takes them; a stream-mode file takes the exact
PTY bytes (OUT) instead of DIFFs, plus the KEYFRAMEs (which make it
seekable) and RESIZE, MARK, INPUT, EXIT. A sink that is added, or that
asks for a key (30 s of activity, 2 MB since its last keyframe, an eighth
of a ring, data lost), makes the tap write a KEYFRAME to all sinks, so the
sinks always share the state the next DIFF builds on.

Off the loop thread. A sink collects ``(type, time, body)`` references
(no copy) and hands a block's worth to the worker thread (``conmux.worker``)
at 64 KiB, at a KEYFRAME (a key always starts a block), or when the one
flush timer fires a second after the first unflushed record. The worker
packs, checksums, compresses and writes; the loop thread never compresses
and never writes a recording. When the worker's queue is full a block is
dropped, counted, and the sink skips to the next KEYFRAME (written at the
next change).

INPUT is opt-in per recording and never written while the pane's
terminal has ECHO off (``read -s``, a password prompt, a raw-mode program).
"""
import os
import time
from array import array

from console_ui import cellcodec

from conmux import cmrec
from conmux import ring as _ring
from conmux.worker import Worker

__all__ = ["Tap", "Sink", "FileSink", "RingSink", "RecorderService", "RATE", "FLOOD_RATE",
           "FLOOD_BPS", "KEY_SECS", "KEY_BYTES", "BLOCK_RAW", "FLUSH_SECS",
           "keyframe_body", "MODES"]

#: records per second at most
RATE = 30.0
#: records per second while the pane floods
FLOOD_RATE = 4.0
#: input bytes per second above which a pane floods
FLOOD_BPS = 1 << 20
#: a sink gets a KEYFRAME after this many seconds of activity ...
KEY_SECS = 30.0
#: ... or this many raw record bytes
KEY_BYTES = 2 << 20
#: raw bytes of records that close a block
BLOCK_RAW = 64 << 10
#: seconds after the first unflushed record that its block is handed over
FLUSH_SECS = 1.0
MODES = ("diff", "stream")
DEFAULT_RING = _ring.DEFAULT_CAP
MIN_RING = _ring.MIN_CAP
#: subdirectories of the state dir
REC_DIR = "recordings"
REWIND_DIR = "rewind"

_MASK = (1 << 64) - 1


def remove_stale_rewinds(state_dir, server):
    """Delete rewind files a previous server of this name left (the caller
    holds the server's lock)."""
    d = os.path.join(state_dir, REWIND_DIR)
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    n = 0
    for name in names:
        if name.startswith(server + "-") and name.endswith(".cmrec"):
            try:
                os.unlink(os.path.join(d, name))
                n += 1
            except OSError:
                pass
    return n


def _row_hash(r):
    return (((hash("".join(r[0])) * 1000003) ^ hash(r[1].tobytes())) & _MASK) | 1


def keyframe_meta(vt):
    return {"cols": vt.cols, "rows": vt.rows, "top": vt.top, "title": vt.title,
            "cwd": vt.cwd, "modes": vt.modes.as_dict(),
            "region": [getattr(vt, "_top", 0), getattr(vt, "_bot", vt.rows - 1)]}


def keyframe_body(vt, extra=None):
    """A KEYFRAME body of emulator ``vt``: meta + cellcodec keyframe."""
    frame = cellcodec.encode_frame(
        vt.rows_since(-1), epoch=vt.epoch, gen=vt.gen, top=vt.top, full=True,
        size=(vt.cols, vt.rows), cursor=vt.cursor(), styles=vt.styles[1:],
        links=vt.links[1:])
    meta = keyframe_meta(vt)
    if extra:
        meta.update(extra)
    return cmrec.keyframe_payload(meta, frame)


class Sink(object):
    """Where records go: a list of ``(type, t_us, body)`` cut into blocks.
    Times are microseconds since ``origin`` (a clock value). ``submit(fn,
    args, size)`` hands a block to the worker (or runs it) and returns
    False when refused."""

    takes = frozenset()
    stream = False                      # takes OUT
    diffs = True                        # takes DIFF
    text = False                        # keeps trigram digests for search
    input = False                       # takes INPUT

    def __init__(self, origin, submit, arm=None):
        self.origin = origin
        self.submit = submit
        self.arm = arm
        self.items = []
        self.raw = 0
        self.grams = set()
        self.last_t = 0
        self.key_t = None
        self.raw_since_key = 0
        self.records = 0
        self.lost = 0
        self.skip = False
        self.need_key = False
        self.closed = False

    def t_us(self, now):
        t = int((now - self.origin) * 1e6)
        if t < self.last_t:
            t = self.last_t
        self.last_t = t
        return t

    def add(self, rtype, now, body):
        if self.closed or rtype not in self.takes:
            return
        if rtype == cmrec.KEYFRAME:
            if self.items:
                self.cut()
            self.skip = False
            self.need_key = False
            self.key_t = now
            self.raw_since_key = 0
        elif self.skip:
            return
        self.items.append((rtype, self.t_us(now), body))
        n = len(body) + 16
        self.raw += n
        self.raw_since_key += n
        self.records += 1
        if len(self.items) == 1 and self.arm is not None:
            self.arm()
        if self.raw >= BLOCK_RAW:
            self.cut()

    def wants_key(self, now):
        return (self.need_key or self.key_t is None or now - self.key_t >= KEY_SECS
                or self.raw_since_key >= KEY_BYTES)

    def cut(self):
        """Hand the collected records over as one block."""
        items = self.items
        if not items:
            return
        size = self.raw
        grams = self.grams
        self.items = []
        self.raw = 0
        self.grams = set()
        if not self.submit(self.write_block, (items, grams), size):
            self.lost += len(items)
            self.skip = True
            self.need_key = True

    def write_block(self, items, grams):        # worker thread
        raise NotImplementedError


class FileSink(Sink):
    """A ``.cmrec`` file. ``mode`` "diff" or "stream"; ``input`` records
    INPUT."""

    text = True

    def __init__(self, path, header, mode, origin, submit, arm=None, input=False, fd=None):
        Sink.__init__(self, origin, submit, arm)
        self.path = path
        self.mode = mode
        self.input = bool(input)
        self.stream = mode == "stream"
        self.diffs = not self.stream
        t = {cmrec.KEYFRAME, cmrec.RESIZE, cmrec.MARK, cmrec.EXIT}
        t.add(cmrec.OUT if self.stream else cmrec.DIFF)
        if self.input:
            t.add(cmrec.INPUT)
        self.takes = frozenset(t)
        self.writer = cmrec.FileWriter(path, header, fd=fd)
        self.bytes = self.writer.offset
        self.error = None

    def write_block(self, items, grams):
        if self.writer.closed:
            return 0
        try:
            n = self.writer.write_block(items, cmrec.bloom(grams))
        except OSError as e:
            self.error = e
            raise
        self.bytes = self.writer.offset
        return n

    def finish(self):                           # worker thread
        self.writer.finish()
        self.bytes = self.writer.offset
        return self.bytes


class RingSink(Sink):
    """The flight recorder of one pane."""

    takes = frozenset((cmrec.KEYFRAME, cmrec.DIFF, cmrec.MARK))

    def __init__(self, ring, origin, submit, arm=None):
        Sink.__init__(self, origin, submit, arm)
        self.ring = ring

    def wants_key(self, now):
        r = self.ring
        return (Sink.wants_key(self, now) or r.need_key
                or r.group_bytes >= r.cap // 8)

    def write_block(self, items, grams):
        raw, t0, t1, flags = cmrec.pack_records(items)
        return self.ring.put(cmrec.make_block(raw, t0, t1, len(items), flags), flags)


class Tap(object):
    """The record encoder of one emulator (``vt``) and its sinks.

    ``out(data, now)`` (PTY output), ``input(data, now)``, ``changed(now)``
    (after a feed or resize that changed the pane: returns the time the tap
    is due), ``emit(now)`` (encode what changed), ``close(now)``.
    ``bytes_in`` is a callable giving the pane's input byte count (the
    flood test)."""

    def __init__(self, vt, bytes_in=None):
        self.vt = vt
        self.bytes_in = bytes_in
        self.sinks = []
        self.hashes = array("Q")
        self.epoch = None
        self.gen = -1
        self.top = 0
        self.nst = 1
        self.nlk = 1
        self.cursor = None
        self.title = None
        self.size = (vt.cols, vt.rows)
        self.dirty = False
        self.next_ok = 0.0
        self.timer = None
        self.last = None
        self.mark_bytes = 0
        self.flooding = False
        self.need_key = False
        self.records = 0
        self.emits = 0
        self._mark = vt.marks[-1] if vt.marks else None
        self.stream = self.diffs = self.text = self.inputs = False

    def _update(self):
        s = self.sinks
        self.stream = any(k.stream for k in s)
        self.diffs = any(k.diffs for k in s)
        self.text = any(k.text for k in s)
        self.inputs = any(k.input for k in s)

    def attach(self, sink, now):
        """Add a sink; every sink gets a KEYFRAME now."""
        self.sinks.append(sink)
        self._update()
        self.emit(now, key=True)

    def detach(self, sink):
        if sink in self.sinks:
            self.sinks.remove(sink)
            self._update()

    def _to(self, rtype, now, body):
        for s in self.sinks:
            s.add(rtype, now, body)

    def out(self, data, now):
        if self.stream:
            for s in self.sinks:
                if s.stream:
                    s.add(cmrec.OUT, now, data)

    def input(self, data, now):
        for s in self.sinks:
            if s.input:
                s.add(cmrec.INPUT, now, bytes(data))

    def changed(self, now):
        vt = self.vt
        size = (vt.cols, vt.rows)
        if size != self.size:
            self.size = size
            self._to(cmrec.RESIZE, now, cmrec.resize_payload(vt.cols, vt.rows))
        self.dirty = True
        return now if now >= self.next_ok else self.next_ok

    def exit(self, status, now):
        if self.dirty:
            self.emit(now)
        self._to(cmrec.EXIT, now, cmrec.exit_payload(status))

    def mark(self, kind, line, text, now):
        self._to(cmrec.MARK, now, cmrec.mark_payload(kind, line, text))

    def _new_marks(self, now):
        marks = self.vt.marks
        if not marks or marks[-1] is self._mark:
            return
        i = len(marks)
        while i and marks[i - 1] is not self._mark:
            i -= 1
        for line, kind, arg in marks[i:]:
            self.mark(kind, line, arg, now)
        self._mark = marks[-1]

    def emit(self, now, key=False):
        """Encode what changed since the last record; True when a record was
        written. Sets the next due time (``RATE`` / ``FLOOD_RATE``)."""
        self.dirty = False
        if not self.sinks:
            return False
        vt = self.vt
        self.emits += 1
        if self.bytes_in is not None:
            b = self.bytes_in()
            if self.last is not None and now > self.last:
                self.flooding = (b - self.mark_bytes) / (now - self.last) > FLOOD_BPS
            self.mark_bytes = b
        self.last = now
        # a hair over 1/RATE: no 1 s window ever holds RATE + 1 records
        self.next_ok = now + 1.001 / (FLOOD_RATE if self.flooding else RATE)
        self._new_marks(now)
        if not key:
            key = self.need_key or vt.epoch != self.epoch
            if not key:
                for s in self.sinks:
                    if s.wants_key(now):
                        key = True
                        break
        if key:
            return self._key(now)
        return self._diff(now)

    def _key(self, now):
        vt = self.vt
        self.need_key = False
        lost = any(s.skip for s in self.sinks)
        body = keyframe_body(vt, {"resync": True} if lost else None)
        rows = vt.rows_since(-1)
        self.hashes = array("Q", [_row_hash(r) for _y, r in rows])
        self.epoch, self.gen, self.top = vt.epoch, vt.gen, vt.top
        self.nst, self.nlk = len(vt.styles), len(vt.links)
        self.cursor = vt.cursor()
        self.title = vt.title
        if self.text:
            self._grams(rows)
        self._to(cmrec.KEYFRAME, now, body)
        self.records += 1
        return True

    def _diff(self, now):
        vt = self.vt
        h = self.hashes
        shift = vt.top - self.top
        nrows = vt.rows
        if shift:
            if shift >= nrows:
                h = self.hashes = array("Q", bytes(8 * nrows))
            else:
                del h[:shift]
                h.extend(array("Q", bytes(8 * shift)))
        changed = []
        for y, r in vt.rows_since(self.gen):
            v = _row_hash(r)
            if h[y] != v:
                h[y] = v
                changed.append((y, r))
        cur = vt.cursor()
        title = vt.title
        self.gen = vt.gen
        if not changed and not shift and cur == self.cursor and title == self.title:
            return False
        nst, nlk = len(vt.styles), len(vt.links)
        if self.diffs:
            frame = cellcodec.encode_frame(
                changed, epoch=vt.epoch, gen=vt.gen, top=vt.top, size=(vt.cols, nrows),
                cursor=cur, styles=vt.styles_since(self.nst) if nst > self.nst else (),
                style_base=self.nst, links=vt.links_since(self.nlk) if nlk > self.nlk else (),
                link_base=self.nlk)
            body = cmrec.diff_payload(frame, title if title != self.title else None)
            for s in self.sinks:
                if s.diffs:
                    s.add(cmrec.DIFF, now, body)
            self.records += 1
        if self.text and changed:
            self._grams(changed)
        self.top = vt.top
        self.nst, self.nlk = nst, nlk
        self.cursor = cur
        self.title = title
        return True

    def _grams(self, rows):
        g = set()
        tg = cmrec.trigrams
        for _y, r in rows:
            g |= tg("".join(r[0]))
        if g:
            for s in self.sinks:
                if s.text:
                    s.grams |= g

    def flush(self):
        for s in self.sinks:
            s.cut()


def _secure_subdir(base, name):
    path = os.path.join(base, name)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    import stat
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError("%s is not a directory of yours" % path)
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


class RecorderService(object):
    """The server's side: one tap per pane that has a sink, the flight
    recorder rings, file recordings, the flush timer, the worker."""

    def __init__(self, server, ring_on=True, ring_size=_ring.DEFAULT_CAP, always=None):
        self.srv = server
        self.loop = server.loop
        self.worker = Worker(server.loop, on_error=self._worker_error)
        self.taps = {}                  # pane id -> Tap
        self.files = {}                 # pane id -> [FileSink]
        self.rings = {}                 # pane id -> RingSink
        self.ring_on = bool(ring_on)
        self.ring_size = int(ring_size)
        self.always = always            # None, "diff" or "stream"
        self._dirty = set()
        self._flush_timer = None
        self.lost = 0

    # ---- helpers ----
    def now(self):
        return self.loop.clock()

    def _submit(self, fn, args, size):
        return self.worker.submit(fn, args, size)

    def arm_flush(self):
        if self._flush_timer is None and self.loop.running:
            self._flush_timer = self.loop.call_later(FLUSH_SECS, self._flush)

    def _flush(self):
        self._flush_timer = None
        for tap in self.taps.values():
            tap.flush()

    def _worker_error(self, fn, exc):
        self.srv.log_error("recorder worker: %r: %s" % (fn, exc))

    def _tap(self, p):
        tap = self.taps.get(p.id)
        if tap is None:
            tap = self.taps[p.id] = Tap(p.vt, bytes_in=lambda p=p: p.bytes_in)
        return tap

    def _drop_tap(self, p):
        tap = self.taps.get(p.id)
        if tap is not None and not tap.sinks:
            if tap.timer is not None:
                tap.timer.cancel()
            del self.taps[p.id]
            self._dirty.discard(tap)

    # ---- pane life (hooks from the server) ----
    def pane_added(self, p):
        if self.ring_on:
            self.ring_start(p)
        w = p.window
        rec = w.session.options.get("record") if w is not None else None
        try:
            if rec:
                self.start(p, rec["mode"], None, rec.get("input", False), rec.get("dir"))
            elif self.always:
                self.start(p, self.always, None, False)
        except (OSError, ValueError) as e:
            self.srv.log_error("cannot record pane %d: %s" % (p.id, e))

    def pane_gone(self, p):
        now = self.now()
        tap = self.taps.get(p.id)
        if tap is not None and tap.dirty:
            tap.emit(now)
        for fs in list(self.files.get(p.id, ())):
            self._close_file(p, fs)
        self.ring_stop(p)
        self._drop_tap(p)

    def pane_exit(self, p, status):
        tap = self.taps.get(p.id)
        if tap is not None:
            tap.exit(status, self.now())

    def vt_reset(self, p):
        """The pane's emulator failed and was replaced (``model.Pane``):
        its tap follows the new one, starting with a KEYFRAME."""
        tap = self.taps.get(p.id)
        if tap is None:
            return
        vt = tap.vt = p.vt
        tap.need_key = True
        tap.size = (vt.cols, vt.rows)
        tap._mark = vt.marks[-1] if vt.marks else None
        tap.dirty = True
        self._dirty.add(tap)

    def output(self, p, data):
        tap = self.taps.get(p.id)
        if tap is not None and tap.stream:
            tap.out(data, self.loop.clock())

    def input(self, p, data):
        tap = self.taps.get(p.id)
        if tap is None or not tap.inputs:
            return
        if self.srv.ps.host.echo_off(p.id):
            return
        tap.input(data, self.now())

    def changed(self, p):
        tap = self.taps.get(p.id)
        if tap is not None:
            tap.changed(self.loop.clock())
            self._dirty.add(tap)

    def after_pass(self):
        if not self._dirty:
            return
        dirty = self._dirty
        self._dirty = set()
        now = self.loop.clock()
        for tap in dirty:
            if not tap.dirty:
                continue
            if now >= tap.next_ok:
                if tap.timer is not None:
                    tap.timer.cancel()
                    tap.timer = None
                tap.emit(now)
            elif tap.timer is None:
                tap.timer = self.loop.call_at(tap.next_ok, self._due, tap)

    def _due(self, tap):
        tap.timer = None
        if tap.dirty and tap.sinks:
            tap.emit(self.loop.clock())

    def recording(self, p):
        return bool(self.files.get(p.id))

    # ---- the flight recorder ----
    def ring_start(self, p, size=None):
        if p.id in self.rings:
            return self.rings[p.id]
        take = getattr(self.srv.ps.host, "take_ring", None)
        fd = take(p.id) if take is not None else -1
        name = "conmux-ring-p%d" % p.id
        origin = self.now()
        r = None
        if fd >= 0 and os.fstat(fd).st_size:
            # a ring a previous server wrote (X9): keep its blocks, go on after them
            r = _ring.Ring.adopt(fd, size or self.ring_size, name)
            if r.entries:
                origin -= time.time() - r.origin_us / 1e6
        if r is None:
            r = _ring.Ring(size or self.ring_size, name=name,
                           meta={"pane": p.id, "command": p.argv, "cols": p.cols, "rows": p.rows},
                           origin_wall=time.time(), fd=fd)
        sink = RingSink(r, origin, self._submit, self.arm_flush)
        sink.last_t = r.last_t()
        self.rings[p.id] = sink
        self._tap(p).attach(sink, self.now())
        return sink

    def ring_stop(self, p):
        sink = self.rings.pop(p.id, None)
        if sink is None:
            return
        tap = self.taps.get(p.id)
        if tap is not None:
            tap.detach(sink)
        sink.closed = True
        sink.items = []
        # the worker may still hold a block for it: close after the queue
        self.worker.submit(sink.ring.close, (), force=True) or sink.ring.close()
        self._drop_tap(p)

    # ---- file recordings ----
    def _state_dir(self, sub):
        base = self.srv.state_dir
        if base is None:
            raise OSError("no state directory")
        return _secure_subdir(base, sub)

    def new_path(self, p, sub="recordings", what="", directory=None):
        d = directory or self._state_dir(sub)
        w = p.window
        sname = w.session.name if w is not None else "x"
        stem = "%s-%s-p%d%s-%s" % (self.srv.name, sname, p.id, what, time.strftime("%Y%m%d-%H%M%S"))
        path = os.path.join(d, stem + ".cmrec")
        n = 1
        while os.path.lexists(path):
            path = os.path.join(d, "%s-%d.cmrec" % (stem, n))
            n += 1
        return path

    def header(self, p, mode, source="record", input=False):
        w = p.window
        from conmux import __version__
        return {"mode": mode, "cols": p.cols, "rows": p.rows, "start": time.time(),
                "pane": p.id, "session": w.session.name if w is not None else None,
                "command": p.argv, "title": p.vt.title, "input": bool(input),
                "term": "xterm-256color", "source": source,
                "server": "conmux %s" % __version__}

    def start(self, p, mode="diff", path=None, input=False, directory=None):
        """Start a file recording of pane ``p``; returns the sink."""
        if mode not in MODES:
            raise ValueError("mode must be 'diff' or 'stream'")
        if path is None:
            path = self.new_path(p, directory=directory)
        now = self.now()
        fs = FileSink(path, self.header(p, mode, input=input), mode, now,
                      self._submit, self.arm_flush, input=input)
        self.files.setdefault(p.id, []).append(fs)
        self._tap(p).attach(fs, now)
        return fs

    def _close_file(self, p, fs, on_done=None):
        tap = self.taps.get(p.id)
        if tap is not None:
            tap.detach(fs)
        lst = self.files.get(p.id)
        if lst and fs in lst:
            lst.remove(fs)
            if not lst:
                del self.files[p.id]
        fs.cut()
        fs.closed = True
        self.worker.submit(fs.finish, (), force=True, on_done=on_done)
        self._drop_tap(p)

    def stop(self, p, on_done=None):
        """Stop every file recording of ``p``; ``on_done(list of info)``
        once the files are complete. Returns the number stopped."""
        sinks = list(self.files.get(p.id, ()))
        if not sinks:
            return 0
        tap = self.taps.get(p.id)
        if tap is not None and tap.dirty:
            tap.emit(self.now())
        left = [len(sinks)]
        out = []

        def done(res, exc, fs=None):
            out.append(self.file_info(p.id, fs, exc))
            left[0] -= 1
            if not left[0] and on_done is not None:
                on_done(out)
        for fs in sinks:
            self._close_file(p, fs, lambda r, e, fs=fs: done(r, e, fs))
        return len(sinks)

    def file_info(self, pane_id, fs, exc=None):
        d = {"pane": pane_id, "path": fs.path, "mode": fs.mode, "input": fs.input,
             "bytes": fs.bytes, "records": fs.records, "lost": fs.lost}
        if exc is not None or fs.error is not None:
            d["error"] = str(exc or fs.error)
        return d

    # ---- replays from the ring ----
    def save_replay(self, p, path, minutes=None, on_done=None, what="-replay", sub="recordings"):
        """Write pane ``p``'s ring as a .cmrec; ``on_done(info, exc)``."""
        sink = self.rings.get(p.id)
        if sink is None:
            raise ValueError("pane %d has no flight recorder" % p.id)
        tap = self.taps.get(p.id)
        now = self.now()
        if tap is not None and tap.dirty:
            tap.emit(now)
        sink.cut()
        if path is None:
            path = self.new_path(p, sub=sub, what=what)
        fd = cmrec.open_new(path)
        r = sink.ring
        header = self.header(p, "diff", source="ring")
        header["start"] = r.origin_us / 1e6
        header["minutes"] = minutes

        def job():
            return _ring.write_cmrec(path, r.blocks(minutes), header, fd=fd)

        def done(res, exc):
            if on_done is not None:
                on_done({"pane": p.id, "path": path, "bytes": res or 0}, exc)
        self.worker.submit(job, (), force=True, on_done=done)
        return path

    # ---- reading ----
    def pane_status(self, p):
        rs = self.rings.get(p.id)
        tap = self.taps.get(p.id)
        return {"pane": p.id,
                "recordings": [self.file_info(p.id, fs) for fs in self.files.get(p.id, ())],
                "ring": dict(rs.ring.stats(), lost=rs.lost) if rs is not None else None,
                "records": tap.records if tap is not None else 0,
                "echo_off": bool(self.srv.ps.host.echo_off(p.id))}

    def stats(self):
        rings = {}
        total = touched = 0
        for pid, rs in sorted(self.rings.items()):
            st = rs.ring.stats()
            rings[str(pid)] = {"used": st["used"], "cap": st["cap"], "blocks": st["blocks"],
                               "touched": st["touched"], "fill": round(st["used"] / float(st["cap"]), 4)}
            total += st["used"]
            touched += st["touched"]
        pending = sum(sum(s.raw for s in t.sinks) for t in self.taps.values())
        return {"ring_on": self.ring_on, "ring_size": self.ring_size, "always": self.always,
                "rings": rings, "ring_bytes": total, "ring_touched": touched,
                "files": sum(len(v) for v in self.files.values()),
                "pending": pending, "queued": self.worker.queued,
                "worker_idle": self.worker.idle, "refused": self.worker.refused,
                "flush_timer": self._flush_timer is not None,
                "lost": sum(s.lost for t in self.taps.values() for s in t.sinks)}

    def prepare_exec(self, timeout=5.0):
        """Before the server execs itself (X9.2): what changed is encoded,
        file recordings are finished (complete and indexed: they end at the
        upgrade), every ring gets its last block, and the worker has
        written everything. The rings stay: the new server goes on in them."""
        now = self.now()
        for tap in list(self.taps.values()):
            if tap.dirty and tap.sinks:
                tap.emit(now)
        for pid, sinks in list(self.files.items()):
            p = self.srv.ps.get(pid)
            for fs in list(sinks):
                if p is not None:
                    self._close_file(p, fs)
        for rs in self.rings.values():
            rs.cut()
        if self._flush_timer is not None:
            self._flush_timer.cancel()
            self._flush_timer = None
        return self.worker.wait_idle(timeout)

    def close(self):
        """Server shutdown: flush everything, finish the files, stop the
        worker (blocks until the queue is written)."""
        for pid in list(self.taps):
            p = self.srv.ps.get(pid)
            if p is not None:
                self.pane_gone(p)
        for pid, sinks in list(self.files.items()):
            for fs in sinks:
                fs.cut()
                self.worker.submit(fs.finish, (), force=True)
        self.files.clear()
        for rs in list(self.rings.values()):
            self.worker.submit(rs.ring.close, (), force=True)
        self.rings.clear()
        if self._flush_timer is not None:
            self._flush_timer.cancel()
            self._flush_timer = None
        self.worker.close()

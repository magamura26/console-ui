"""The recording player, UI-free part: ``ReplaySource`` (a position in a
recording -> the screen at that moment) and ``replay``, the entry point of
``conmux replay FILE``.

    src = ReplaySource("x.cmrec")       # or an asciicast v2/v3 .cast file
    src.seek(12.5)                      # seconds from the first record
    src.step()                          # apply the next record -> its time
    src.mirror                          # cellcodec.Mirror of the screen
    src.text()                          # the screen as strings
    src.search("make: ***", after=src.time)    # -> time it appears, or None
    src.marks()                         # [(time, kind, line, text), ...]

A seek starts at the last block that begins with a KEYFRAME at or before
the target (``Reader.key_block``) and applies the records up to the target;
seeking forward inside the same key group continues from where it is.
Nothing but the index and the blocks in use is read (the reader maps the
file). Diff recordings drive a ``cellcodec.Mirror`` directly; stream
recordings feed their OUT bytes through a ``console_ui.vt.Vt`` rebuilt from
the KEYFRAME (grid, cursor, modes, title, scroll region; not the pen or the
tab stops), and the mirror follows the emulator with cell diffs, as a
client follows a pane.

The client (X3 follow-up) embeds the same object for a read-only replay
pane and for rewind (``rewind-open`` gives it a file); the standalone
player app is ``conmux.player_app`` (the only module here that loads UI).
"""
import os
from bisect import bisect_right

from conmux import cmrec

cellcodec = None            # console_ui.cellcodec, loaded by the first ReplaySource


def _load():
    global cellcodec
    if cellcodec is None:
        from console_ui import cellcodec as cc
        cellcodec = cc
    return cellcodec

__all__ = ["ReplaySource", "replay", "is_cast"]


def is_cast(path):
    """True for an asciicast file (JSON header line), False for .cmrec."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return path.endswith(".cast")
    return head[:1] == b"{"


class ReplaySource(object):
    """A recording opened for playing; positions in seconds from the first
    record. ``idle_cap`` is used by players for waits (``gap``)."""

    def __init__(self, path, idle_cap=2.0):
        _load()
        self.path = path
        self.idle_cap = idle_cap
        self._tmp = None
        if is_cast(path):
            from conmux import cast
            self._tmp = cast.import_temp(path)
            path = self._tmp
        try:
            self.reader = cmrec.Reader(path)
        except BaseException:
            self._drop_tmp()
            raise
        r = self.reader
        h = r.header
        self.header = h
        self.mode = h.get("mode", "diff")
        self.start_us = r.first_t
        self.end_us = r.last_t
        self.mirror = cellcodec.Mirror()
        self.vt = None
        self.title = h.get("title") or ""
        self.exit_status = None
        self.errors = 0
        #: why the screen stands still: its emulator failed (a panic in the
        #: native core); the next keyframe brings a new one. None: it did not
        self.failed = None
        self.pos = None                 # (block, record) of the last record applied
        self.t_us = self.start_us
        self._recs = None
        self._recs_i = -1
        self._vt_mgen = -1
        self._mfull = True
        self._stale = False
        self._valid = False
        if r.count:
            self.seek(0.0)

    # ---- life ----
    def close(self):
        self.reader.close()
        self._drop_tmp()

    def _drop_tmp(self):
        if self._tmp is not None:
            try:
                os.unlink(self._tmp)
            except OSError:
                pass
            self._tmp = None

    # ---- times ----
    @property
    def duration(self):
        return (self.end_us - self.start_us) / 1e6

    @property
    def time(self):
        return (self.t_us - self.start_us) / 1e6

    def _us(self, secs):
        return self.start_us + int(round(secs * 1e6))

    def marks(self):
        return [((m[0] - self.start_us) / 1e6, m[1], m[2], m[3]) for m in self.reader.marks]

    # ---- records ----
    def _records(self, bi):
        if self._recs_i != bi:
            self._recs = self.reader.records(bi)
            self._recs_i = bi
        return self._recs

    def _next(self):
        """``(block, index, record)`` after ``pos``, or None at the end."""
        r = self.reader
        if self.pos is None:
            bi, ri = 0, 0
        else:
            bi, ri = self.pos[0], self.pos[1] + 1
        while bi < r.count:
            recs = self._records(bi)
            if ri < len(recs):
                return bi, ri, recs[ri]
            bi += 1
            ri = 0
        return None

    def next_time(self):
        """Seconds of the next record, or None at the end."""
        n = self._next()
        return None if n is None else (n[2][1] - self.start_us) / 1e6

    def gap(self, speed=1.0):
        """Seconds a player waits before the next record at ``speed``, with
        idle gaps capped at ``idle_cap``; None at the end."""
        n = self._next()
        if n is None:
            return None
        d = max(0.0, (n[2][1] - self.t_us) / 1e6)
        if self.idle_cap and d > self.idle_cap:
            d = self.idle_cap
        return d / speed

    def step(self):
        """Apply the next record; its time in seconds, or None at the end."""
        n = self._next()
        if n is None:
            return None
        bi, ri, rec = n
        self._apply(rec)
        self.pos = (bi, ri)
        self.t_us = rec[1]
        return (rec[1] - self.start_us) / 1e6

    def _group(self, bi):
        keys = self.reader.keys
        i = bisect_right(keys, bi) - 1
        return keys[i] if i >= 0 else None

    def seek(self, secs):
        """Show the state at ``secs`` (clamped to the recording)."""
        r = self.reader
        if not r.count:
            return
        t = max(self.start_us, min(self.end_us, self._us(secs)))
        kb = r.key_block(t)
        if kb is None:
            kb = 0
        if self.pos is None or t < self.t_us or self._group(self.pos[0]) != kb or not self._valid:
            self._reset()
            self.pos = (kb, -1)
        while True:
            n = self._next()
            if n is None or n[2][1] > t:
                break
            self._apply(n[2])
            self.pos = (n[0], n[1])
        self.t_us = t
        self.sync()

    def _reset(self):
        self.mirror = cellcodec.Mirror()
        self.vt = None
        self._mfull = True
        self._valid = False
        self.exit_status = None
        self.failed = None

    def _apply(self, rec):
        rtype, _t, body = rec
        try:
            if rtype == cmrec.DIFF:
                if self.mode == "stream" or not self._valid:
                    return
                title, frame = cmrec.parse_diff(body)
                self.mirror.apply(frame)
                if title is not None:
                    self.title = title
            elif rtype == cmrec.OUT:
                if self.vt is not None:
                    self._feed(bytes(body))
            elif rtype == cmrec.KEYFRAME:
                meta, frame = cmrec.parse_keyframe(body)
                if self.mode == "stream":
                    if self.vt is None or meta.get("resync"):
                        self._rebuild(meta, frame)
                else:
                    self.mirror.apply(frame)
                    self._valid = True
                self.title = meta.get("title") or self.title
            elif rtype == cmrec.RESIZE:
                if self.vt is not None:
                    cols, rows = cmrec.parse_resize(body)
                    vt = self.vt
                    try:
                        vt.resize(cols, rows)
                    except RuntimeError as exc:
                        self._drop(vt, exc)
                    else:
                        self._stale = True
            elif rtype == cmrec.EXIT:
                self.exit_status = cmrec.parse_exit(body)
        except (cmrec.FormatError, cellcodec.CodecError, ValueError):
            self.errors += 1
            if self.mode != "stream":
                self._valid = False

    def _feed(self, data):
        """Feed the stream's emulator (see ``_drop``)."""
        vt = self.vt
        try:
            vt.feed(data)
        except RuntimeError as exc:
            self._drop(vt, exc)
            return
        self._stale = True

    def _drop(self, vt, exc):
        """``exc`` came from ``vt``: a failed one (see ``failed``) is
        dropped, the mirror keeps the last screen until a keyframe; any
        other RuntimeError goes on."""
        if not getattr(vt, "failed", False):
            raise exc
        self.vt = None
        self.errors += 1
        self.failed = "terminal emulator failed: %s" % exc

    def _rebuild(self, meta, frame):
        from console_ui.vt import Vt
        from conmux import ansi
        m = cellcodec.Mirror()
        m.apply(frame)
        self.vt = Vt(m.cols, m.height, history_limit=1000, history_bytes=1 << 20, warm_rows=200)
        self.failed = None
        self._feed(ansi.screen_ansi(m, meta))
        if self.vt is None:
            return
        self._mfull = True
        self._stale = True
        self._valid = True

    def sync(self):
        """Bring ``mirror`` up to the emulator (stream recordings)."""
        vt = self.vt
        if vt is None or not self._stale:
            return self.mirror
        try:
            return self._sync(vt)
        except RuntimeError as exc:
            self._drop(vt, exc)
            return self.mirror

    def _sync(self, vt):
        m = self.mirror
        if self._mfull or not m.valid or m.epoch != vt.epoch:
            m.apply(cellcodec.encode_frame(
                vt.rows_since(-1), epoch=vt.epoch, gen=vt.gen, top=vt.top, full=True,
                size=(vt.cols, vt.rows), cursor=vt.cursor(), styles=vt.styles[1:],
                links=vt.links[1:]))
            self._mfull = False
        else:
            ns, nl = len(m.styles), len(m.links)
            m.apply(cellcodec.encode_frame(
                vt.rows_since(self._vt_mgen), epoch=vt.epoch, gen=vt.gen, top=vt.top,
                size=(vt.cols, vt.rows), cursor=vt.cursor(),
                styles=vt.styles_since(ns) if len(vt.styles) > ns else (), style_base=ns,
                links=vt.links_since(nl) if len(vt.links) > nl else (), link_base=nl))
        self._vt_mgen = vt.gen
        self.title = vt.title or self.title
        self._stale = False
        return m

    # ---- reading the screen ----
    def text(self):
        """The screen as strings (trailing blanks cut)."""
        if self.vt is not None:
            return [line.rstrip(" ") for line in self.vt.text()]
        m = self.mirror
        return ["".join(r[0][:m.cols]).rstrip(" ") for r in m.rows]

    def _contains(self, needle):
        return needle in "\n".join(self.text()).lower()

    def search(self, needle, after=None):
        """Seconds of the first record after ``after`` (default: the current
        time) at which ``needle`` (case-insensitive) appears on the screen,
        or None. Blocks whose text digest rules the needle out are not
        decoded. The position is left at the hit (or where it was)."""
        needle = needle.lower()
        if not needle:
            return None
        r = self.reader
        after_us = self.t_us if after is None else self._us(after)
        grams = cmrec.trigrams(needle) if len(needle.strip()) >= 3 else set()
        here = self.time
        first = r.block_at(after_us)
        for bi in r.candidates(grams, first):
            # the state just before the block, or at ``after`` inside it
            t_before = max(after_us, r.t0s[bi] - 1)
            self.seek((t_before - self.start_us) / 1e6)
            was = self._contains(needle)
            while True:
                n = self._next()
                if n is None or n[0] != bi:
                    break
                self._apply(n[2])
                self.pos = (n[0], n[1])
                self.t_us = n[2][1]
                if n[2][1] <= after_us:
                    was = self._contains(needle)
                    continue
                now = self._contains(needle)
                if now and not was:
                    self.sync()
                    return (n[2][1] - self.start_us) / 1e6
                was = now
        self.seek(here)
        return None

    def jump_mark(self, direction=1, kinds=None):
        """Seconds of the next (``direction`` 1) or previous (-1) mark from
        the current time, the position moved there; None when there is none."""
        now = self.time
        ms = [m for m in self.marks() if kinds is None or m[1] in kinds]
        if direction > 0:
            cand = [m[0] for m in ms if m[0] > now + 1e-6]
            t = min(cand) if cand else None
        else:
            cand = [m[0] for m in ms if m[0] < now - 1e-6]
            t = max(cand) if cand else None
        if t is not None:
            self.seek(t)
        return t


def replay(path, export_cast=None, v3=False, export_text=None, speed=1.0, idle_cap=2.0):
    """``conmux replay FILE``: play it, or export it (``export_cast`` to an
    asciicast v2 file, v3 with ``v3``; ``export_text`` to plain text).
    Returns the exit status."""
    import sys
    if not os.path.exists(path):
        print("conmux: no such file: %s" % path, file=sys.stderr)
        return 1
    try:
        if export_cast or export_text:
            from conmux import cast
            src = path
            tmp = None
            if is_cast(path):
                tmp = src = cast.import_temp(path)
            try:
                if export_cast:
                    cast.export_cast(src, export_cast, v3=v3)
                if export_text:
                    cast.export_text(src, export_text)
            finally:
                if tmp is not None:
                    os.unlink(tmp)
            return 0
        from conmux import player_app
        return player_app.run(path, speed=speed, idle_cap=idle_cap)
    except (cmrec.FormatError, ValueError) as e:
        print("conmux: %s" % e, file=sys.stderr)
        return 1

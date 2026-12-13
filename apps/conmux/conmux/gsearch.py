"""Global search (X7.7): one search across the history of every pane (disk,
warm and cold tiers, the screen) and, optionally, the recordings in the
state dir.

``search-all`` is a server command that replies when the search is done
(``Deferred``) and runs without ever holding the loop for long:

* The panes are read in slices on the loop thread. A slice reads and matches
  chunks (at most ``CHUNK`` lines of memory history, or one block of the
  spill file) until ``SLICE`` seconds have passed, then a zero-delay timer
  gives the loop a pass (so input, other clients and the pane reads are
  served) and goes on. The chunk size shrinks when a chunk is slow. No
  slice is longer than one chunk past ``SLICE``; ``max_slice_ms`` in the
  result is the longest one measured.
* Newest lines come first: each pane is read from its end backwards, so a
  search that hits ``max`` results has the recent ones.
* Recordings are read on the background thread (``procs.background``): they
  are files, independent of the server's state; the thread checks the
  time budget and the cancel flag every few lines.
* Bounded: ``max`` results (default 200, at most 2000), a time budget
  (default 5 s, at most 30), one line of a pane at most once, snippets of at
  most 200 characters. One search per client: a new one, ``search-cancel``
  or a closing connection ends the old one, which answers with what it has
  (``cancelled``).

A regex that backtracks catastrophically holds the loop for as long as the
match takes inside one line; ``re`` cannot be interrupted. The chunk size
bounds only the work between two matches.

Imports no UI module.
"""
import os
import time
from bisect import bisect_left, bisect_right

from console_ui import vt as _vt

from conmux import layout
from conmux import paths
from conmux import proto
from conmux import scrollback
from conmux.commands import CmdError, Deferred, _bool, _int
from conmux.procs import background
from conmux.safe import visible

__all__ = ["SearchCommands", "SLICE", "CHUNK"]

#: seconds of reading and matching per slice
SLICE = 0.003
#: lines of memory history per chunk (halved while chunks are slow, down to MIN_CHUNK)
CHUNK = 1024
MIN_CHUNK = 64
#: a chunk slower than this makes the next one smaller
SLOW_CHUNK = 0.002
DEFAULT_MAX = 200
HARD_MAX = 2000
DEFAULT_BUDGET = 5.0
HARD_BUDGET = 30.0
SNIPPET = 200
#: lines of one recording read at most
REC_LINES = 2000000


def _cells(text):
    return scrollback._cells(text)


def _snippet(text, start, end):
    """``(snippet, x, cells)``: the line cut to ``SNIPPET`` characters around
    the match, the column (in cells) of the match in the whole line and its
    width."""
    x = _cells(text[:start])
    w = _cells(text[start:end])
    if len(text) > SNIPPET:
        a = max(0, min(start - 60, len(text) - SNIPPET))
        text = text[a:a + SNIPPET]
    return visible(text), x, w


def _blocks_before(spill, line):
    """``(first, rows)`` of the spilled block that holds ``line``, or of the
    newest block that ends before it; None when there is none."""
    best = None
    for seg in spill.segments:
        n = len(seg.first)
        if not n:
            continue
        i = bisect_right(seg.first, line) - 1
        if i < 0:
            continue
        f, r = seg.first[i], seg.rows[i]
        if best is None or f > best[0]:
            best = (f, r)
    return best


class _PaneCursor(object):
    __slots__ = ("pane", "session", "window", "index", "b", "stop", "started")

    def __init__(self, pane, session, window, index):
        self.pane = pane
        self.session = session
        self.window = window
        self.index = index
        self.b = 0                   # next chunk ends here (exclusive); lines below are unread
        self.stop = 0
        self.started = False


class Job(object):
    def __init__(self, srv, client, rx, cursors, limit, budget, tag):
        self.srv = srv
        self.client = client
        self.rx = rx
        self.cursors = cursors
        self.i = 0
        self.limit = limit
        self.t0 = time.monotonic()
        self.deadline = self.t0 + budget
        self.tag = tag
        self.results = []
        self.rec_results = []
        self.scanned = 0
        self.panes_done = 0
        self.slices = 0
        self.max_slice = 0.0
        self.chunk = CHUNK
        self.cancelled = False
        self.timed_out = False
        self.truncated = False
        self.timer = None
        self.deferred = Deferred()
        self.parts = 1               # panes; +1 while the recordings are read
        self.rec_files = 0
        self.rec_lines = 0
        self.finished = False

    # ---- the pane part (loop thread) ----
    def step(self):
        self.timer = None
        if self.finished:
            return
        t0 = time.perf_counter()
        end = t0 + SLICE
        try:
            while not self.cancelled and time.perf_counter() < end:
                if len(self.results) >= self.limit:
                    self.truncated = True
                    break
                if time.monotonic() > self.deadline:
                    self.timed_out = True
                    break
                if not self._chunk():
                    break
        except Exception as e:  # noqa: BLE001 - one bad pane must not leave the client waiting
            self.srv.log_error("search-all: %s" % e)
            self.cancelled = True
        dt = time.perf_counter() - t0
        self.slices += 1
        if dt > self.max_slice:
            self.max_slice = dt
        if (self.cancelled or self.timed_out or self.truncated or self.i >= len(self.cursors)):
            self.parts -= 1
            self._maybe_finish()
        else:
            self.timer = self.srv.loop.call_later(0, self.step)

    def _chunk(self):
        """Read and match one chunk; False when the panes are all done."""
        while self.i < len(self.cursors):
            cur = self.cursors[self.i]
            p = cur.pane
            if self.srv.ps.get(p.id) is not p or p.window is None:
                self.i += 1
                continue
            vt = p.vt
            if not cur.started:
                cur.started = True
                cur.stop = scrollback.lines_end(p)
                cur.b = cur.stop
            old = scrollback.oldest(p)
            b = min(cur.b, scrollback.lines_end(p))
            if b <= old:
                self.i += 1
                self.panes_done += 1
                continue
            t0 = time.perf_counter()
            a, texts = self._read(p, vt, old, b)
            if texts:
                self._match(cur, a, texts)
            cur.b = a
            self.scanned += max(0, b - a)
            if time.perf_counter() - t0 > SLOW_CHUNK and self.chunk > MIN_CHUNK:
                self.chunk //= 2
            return True
        return False

    def _read(self, p, vt, old, b):
        """``(first line, texts)`` of the chunk that ends at ``b``."""
        hf = vt.history_first
        top = vt.top
        if b > top:                                  # the screen
            a = max(top, old)
            first, rows = vt.lines(top, vt.rows)
            cols = vt.cols
            return a, ["".join(r[0][:cols]).rstrip(" ") for r in rows][a - first:b - first]
        if b > hf:                                   # history in memory
            a = max(hf, b - self.chunk, old)
            return a, vt.history_text(a, b - a)
        if p.spill is None:
            return old, []
        blk = _blocks_before(p.spill, b - 1)
        if blk is None:
            return old, []
        f, n = blk
        for first, rows, _st, _ln in p.spill.decoded(f, f + 1):
            texts = [_vt.plain_text(r[0]) for r in rows]
            hi = min(b, first + len(texts))
            return first, texts[:hi - first]
        return f, []

    def _match(self, cur, a, texts):
        """Add the lines of ``texts`` (lines ``a ..``) that match, newest
        first; one result per line."""
        rx = self.rx
        blob = "\n".join(texts)
        starts = [0]
        pos = 0
        for t in texts[:-1]:
            pos += len(t) + 1
            starts.append(pos)
        found = []
        at = 0
        n = len(texts)
        while at <= len(blob):
            m = rx.search(blob, at)
            if m is None:
                break
            i = bisect_right(starts, m.start()) - 1
            ls = starts[i]
            le = ls + len(texts[i])
            # a match may run across newlines (a pattern with \n or \s): the line
            # it starts on is the hit, only its part in that line is shown
            snip, x, w = _snippet(texts[i], m.start() - ls, min(m.end(), le) - ls)
            found.append((a + i, snip, x, w))
            at = starts[i + 1] if i + 1 < n else len(blob) + 1
        s, w_, p = cur.session, cur.window, cur.pane
        for line, snip, x, cells in reversed(found):
            if len(self.results) >= self.limit:
                self.truncated = True
                break
            self.results.append({
                "session": s.id, "session_name": s.name, "window": w_.id,
                "window_index": w_.index, "window_name": visible(w_.name),
                "pane": p.id, "pane_index": cur.index, "line": line, "x": x,
                "cells": cells, "text": snip})

    # ---- the recordings part (background thread) ----
    def search_files(self, directory):
        from conmux import cast
        from conmux import cmrec
        rx = self.rx
        uid = os.getuid()
        out = []
        try:
            names = sorted((n for n in os.listdir(directory) if n.endswith(".cmrec")),
                           reverse=True)
        except OSError:
            return {"results": out, "files": 0, "lines": 0}
        job = self
        files = lines = 0

        class Stop(Exception):
            pass

        for name in names:
            if job.cancelled or time.monotonic() > job.deadline or len(out) >= job.limit:
                break
            path = os.path.join(directory, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            import stat as _stat
            if not _stat.S_ISREG(st.st_mode) or st.st_uid != uid:
                continue

            class Sink(object):
                def __init__(self):
                    self.n = 0
                    self.part = ""

                def write(self, s):
                    self.part += s
                    if "\n" not in self.part:
                        return
                    pieces = self.part.split("\n")
                    self.part = pieces.pop()
                    for text in pieces:
                        self.line(text)

                def line(self, text):
                    nonlocal lines
                    self.n += 1
                    lines += 1
                    if not self.n & 127 and (job.cancelled or time.monotonic() > job.deadline):
                        raise Stop()
                    if self.n > REC_LINES:
                        raise Stop()
                    m = rx.search(text)
                    if m is not None:
                        snip, x, w = _snippet(text, m.start(), m.end())
                        out.append({"recording": visible(name),
                                    "path": path if visible(path) == path else None,
                                    "line": self.n - 1, "x": x, "cells": w, "text": snip})
                        if len(out) >= job.limit:
                            raise Stop()
            sink = Sink()
            try:
                r = cmrec.Reader(path)
            except (OSError, ValueError, cmrec.FormatError):
                continue
            files += 1
            try:
                try:
                    if r.header.get("mode", "diff") == "stream":
                        cast._text_stream(r, sink)
                    else:
                        cast._text_diff(r, sink)
                except Stop:
                    pass
                except (ValueError, OSError, cmrec.FormatError):
                    pass
            finally:
                r.close()
        return {"results": out, "files": files, "lines": lines}

    def recordings_done(self, res, exc):
        if exc is None and res:
            self.rec_results = res["results"]
            self.rec_files = res["files"]
            self.rec_lines = res["lines"]
        self.parts -= 1
        self._maybe_finish()

    # ---- the end ----
    def cancel(self):
        self.cancelled = True
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
            self.parts -= 1
            self._maybe_finish()

    def _maybe_finish(self):
        if self.parts > 0 or self.finished:
            return
        self.finished = True
        reg = getattr(self.srv, "_searches", None)
        if reg is not None and reg.get(self.client.fd) is self:
            del reg[self.client.fd]
        now = time.monotonic()
        res = {"tag": self.tag, "results": self.results, "recordings": self.rec_results,
               "scanned_lines": self.scanned, "panes": len(self.cursors),
               "panes_done": self.panes_done, "recording_files": self.rec_files,
               "recording_lines": self.rec_lines, "truncated": self.truncated or (
                   len(self.rec_results) >= self.limit),
               "timed_out": self.timed_out, "cancelled": self.cancelled,
               "elapsed": round(now - self.t0, 4), "slices": self.slices,
               "max_slice_ms": round(self.max_slice * 1000.0, 3)}
        self.deferred.done(res)


class SearchCommands(object):
    """``search-all`` and ``search-cancel`` (mixed into the server)."""

    def _search_registry(self):
        reg = getattr(self, "_searches", None)
        if reg is None:
            reg = self._searches = {}
            self.on_client_gone.append(self._search_gone)
        return reg

    def _search_gone(self, c):
        job = getattr(self, "_searches", {}).get(c.fd)
        if job is not None:
            job.cancel()

    def cmd_search_all(self, c, args):
        """``search-all {pattern, regex?, icase?, session?, all?, recordings?,
        max?, budget?, tag?}`` -> ``{tag, results: [{session, session_name,
        window, window_index, window_name, pane, pane_index, line, x, cells,
        text}], recordings: [{recording, path, line, x, cells, text}],
        scanned_lines, panes, panes_done, recording_files, recording_lines,
        truncated, timed_out, cancelled, elapsed, slices, max_slice_ms}``,
        answered when the search is done. A regex (``regex`` default true)
        matched per line, ``icase`` ignores case; every pane of every session
        (``session``: that one only; a read-only attach client: its own);
        ``recordings`` also reads the recordings in the state dir. Newest
        lines first. ``max`` results (default 200, at most 2000), ``budget``
        seconds (default 5, at most 30). One search per client: a new one or
        ``search-cancel`` ends the old, which answers with what it has."""
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not 1 <= len(pattern.encode("utf-8", "replace")) <= 4096:
            raise CmdError("bad-args", "pattern must be a string of 1 to 4096 bytes")
        flags = 0
        if _bool(args, "regex", True):
            flags |= proto.SB_REGEX
        if _bool(args, "icase", False):
            flags |= proto.SB_ICASE
        try:
            rx = scrollback.compile_pattern(pattern, flags)
        except scrollback.BadPattern as e:
            raise CmdError("bad-args", str(e))
        limit = _int(args, "max", DEFAULT_MAX, lo=1, hi=HARD_MAX)
        budget = args.get("budget", DEFAULT_BUDGET)
        if type(budget) not in (int, float) or not 0.05 <= budget <= HARD_BUDGET:
            raise CmdError("bad-args", "budget must be seconds from 0.05 to %d" % HARD_BUDGET)
        tag = args.get("tag")
        if tag is not None and (not isinstance(tag, str) or len(tag) > 64):
            raise CmdError("bad-args", "tag must be a string of at most 64 characters")
        if _bool(args, "all", False) or ("session" not in args):
            sessions = list(self.sessions)
        else:
            sessions = [self._session(c, args, "session")]
        if c.readonly and c.session is not None:
            sessions = [s for s in sessions if s is c.session]
        cursors = []
        for s in sessions:
            for w in s.windows:
                for i, pid in enumerate(w.order()):
                    cursors.append(_PaneCursor(w.panes[pid], s, w, i))
        reg = self._search_registry()
        old = reg.get(c.fd)
        if old is not None:
            old.cancel()
        job = Job(self, c, rx, cursors, limit, float(budget), tag)
        reg[c.fd] = job
        recordings = bool(_bool(args, "recordings", False))
        if recordings:
            try:
                directory = os.path.join(paths.state_dir(), "recordings")
            except paths.PathError:
                directory = None
            if directory is not None:
                job.parts += 1
                if not background(self).submit(job.search_files, (directory,),
                                               on_done=job.recordings_done):
                    job.parts -= 1
        job.timer = self.loop.call_later(0, job.step)
        return job.deferred

    def cmd_search_cancel(self, c, args):
        """``search-cancel {}`` -> ``{cancelled: bool}``: ends this client's
        running search (which answers with what it has)."""
        job = getattr(self, "_searches", {}).get(c.fd)
        if job is None:
            return {"cancelled": False}
        job.cancel()
        return {"cancelled": True}

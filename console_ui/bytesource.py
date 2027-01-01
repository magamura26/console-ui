"""
bytesource.py -- byte sources, a sparse line index and a chunked search
(conmux plan, U9.1 / U9.2). Headless: nothing here imports the UI, so the
editor's buffer (U10.1) and a server-side replica can use it.

``console_ui.widgets_view.FileViewer`` draws a file through these; it never
reads a whole file and never builds a ``str`` of one.

ByteSource contract
-------------------
A byte source is a random-access byte string that may change size::

    size            int: the length as last seen (a read or ``refresh()``
                    that sees another length updates it and notifies)
    read(off, n)    bytes [off, off + n) clipped to ``size`` (b"" past the
                    end), or ``PENDING`` (None) when the bytes are not at
                    hand yet. A pending read has already asked for the
                    missing bytes; when they arrive the source notifies
                    "data" and the same read then returns them. A reader
                    shows what it has and reads again after the notice.
    subscribe(fn)   fn(source, what) after a change; ``what`` is "data"
                    (bytes arrived), "size" (``size`` changed) or "error"
                    (``error`` changed). May be called from any thread:
                    a widget hands it to ``App.post``.
    unsubscribe(fn)
    refresh()       look again (a local file: its size and whether it was
                    removed or replaced); True when something changed
    error           None, or ``(code, detail)``: "removed", "replaced",
                    "io" (detail: the message), "fetch" (detail: the
                    message a remote side sent)
    pushes          True when the source reports size changes itself
                    (remote: the server sends them); False when someone has
                    to call ``refresh()`` to see a file grow
    max_read        the largest single read worth asking for (a search
                    reads in chunks no larger)
    close()

Implementations here:

``LocalSource(path)``
    A local file over ``mmap`` (``use_mmap=False``: ``os.pread`` / seek and
    read). Every read checks the file's size first and never touches a byte
    past it, so a file truncated while it is shown is seen as a shorter
    file, not a crash. POSIX keeps one mapping of the whole file, made
    again when the file grows past it or shrinks under it (a byte of a
    mapping past the end of the file would be ``SIGBUS``; the size check
    and the copy are not atomic, which leaves a window of microseconds).
    Windows maps a window per read and drops it at once: while a view of a
    file is mapped Windows refuses to truncate it, which would break a
    writer's log rotation, and a mapping longer than the file would grow
    the file. The file is opened with ``FILE_SHARE_DELETE`` there, so it can
    be deleted or renamed while shown, as on POSIX. An empty file is never
    mapped (``mmap`` refuses length 0 on both).

``BytesSource(data)``
    Bytes in memory; ``append(data)`` grows it (follow mode tests).

``BlockSource(fetch, size, block_size=256 KiB, cache_blocks=64)``
    The remote shape: a block cache in front of a ``fetch(off, n)``
    callback. ``read`` serves cached blocks; for a block not cached it calls
    ``fetch(off, n)`` once (``off`` is block aligned, ``n`` the block size
    or what is left before ``size``) and returns ``PENDING``. ``fetch`` may
    return the bytes at once (they are cached and the read goes on) or
    return None and send for them; whoever receives them calls
    ``deliver(off, data)`` (any thread), and the source notifies "data".
    ``fail(off, message)`` reports a block that will not come; reads of it
    stay pending (with ``error`` set) until ``retry()``. ``set_size(n)``
    is how the remote side reports a new length (follow mode: a cached
    partial last block is dropped so the new bytes are fetched). The cache
    keeps the ``cache_blocks`` most recently used blocks. conmux implements
    this over its socket: ``fetch`` sends FS_READ, the reply calls
    ``deliver`` (plan F4.1).

Line breaks
-----------
A displayed line ends after every ``\\n`` (its content excludes the
``\\n`` and a ``\\r`` before it) and, so that a file without newlines does
not make one endless line, at every multiple ``q`` of ``LINE_MAX`` such that
the ``LINE_MAX`` bytes before ``q`` hold no ``\\n`` (with UTF-8, moved
forward past continuation bytes, at most 3). A line shorter than
``LINE_MAX`` is never cut; a longer one is cut into pieces of at most
``2 * LINE_MAX`` bytes. The rule looks at no more than ``2 * LINE_MAX``
bytes around a position, so the start of the line holding any offset is
found without reading from the start of the file, forwards and backwards
alike. Line numbers count ``\\n`` only.

``LineIndex`` finds breaks through a ``PageCache`` (4 KiB pages, LRU) and
keeps a sparse list of checkpoints ``(offset, newlines before it)`` learnt
on the way (scrolling from the top, a go-to-line scan). Nothing is indexed
up front: opening a file, jumping to its end or to a percentage reads only
the bytes around the new position.

Search
------
``Searcher`` looks for literal bytes or a bytes regex, forwards from an
offset or backwards before it, one chunk at a time (``step(budget)`` returns
after ``budget`` seconds at most plus one chunk; the first chunk is 64 KiB
and each next one is sized from the rate of the last to take about a quarter
of the budget, between 16 KiB and 4 MiB). Chunks overlap by
``len(needle) - 1`` bytes for a literal, so every match is found, and by
``REGEX_SPAN`` bytes for a regex: a regex match longer than that which
starts near the end of a chunk can come out shortened. One regex search of
a chunk ends after ``REGEX_SECONDS`` (``console_ui._timelimit``: on the main
thread); a large chunk is tried once more as a small one, then the job ends
with ``error`` "slow", since the pattern would stop the loop. ``LineSeek`` finds
the start of line ``n`` the same way. Both stop (``waiting`` True) at a
pending read and go on with the next ``step`` after the source's notice.
"""
import bisect
import os
import sys
import threading
import time
from array import array
from collections import OrderedDict

__all__ = ["PENDING", "LINE_MAX", "REGEX_SPAN", "ByteSource", "LocalSource",
           "BytesSource", "BlockSource", "PageCache", "LineIndex", "Searcher",
           "LineSeek"]

#: What ``ByteSource.read`` returns while the bytes are not at hand.
PENDING = None

#: Longest piece a line without newlines is shown as is ``2 * LINE_MAX``.
LINE_MAX = 8192

#: Overlap between search chunks for a regex: the longest match that is
#: always found whole.
REGEX_SPAN = 4096

#: Seconds a regex may search one chunk; a usual one needs a few ms.
REGEX_SECONDS = 1.0

_NL = b"\n"


class ByteSource(object):
    """Base class of a byte source (see the module text). A subclass
    provides ``size`` and ``read``; the rest has working defaults."""

    error = None
    pushes = False
    max_read = 1 << 30
    _size = 0

    @property
    def size(self):
        return self._size

    def read(self, off, n):
        raise NotImplementedError

    def refresh(self):
        return False

    def close(self):
        pass

    # ---- notification -----------------------------------------------------
    def subscribe(self, fn):
        subs = self.__dict__.setdefault("_subs", [])
        if fn not in subs:
            subs.append(fn)

    def unsubscribe(self, fn):
        subs = self.__dict__.get("_subs")
        if subs and fn in subs:
            subs.remove(fn)

    def _notify(self, what):
        for fn in list(self.__dict__.get("_subs", ())):
            fn(self, what)

    def _set_error(self, err):
        if err != self.error:
            self.error = err
            self._notify("error")


# ---------------------------------------------------------------------------
# LocalSource
# ---------------------------------------------------------------------------
def _open_read(path):
    """A read-only descriptor of ``path``. On Windows through CreateFile with
    every share flag, so the file can still be written, truncated, renamed
    and deleted by others while it is open (as on POSIX)."""
    if sys.platform == "win32":
        try:
            import _winapi
            import msvcrt
        except ImportError:
            _winapi = None
        if _winapi is not None:
            # GENERIC_READ, FILE_SHARE_READ | WRITE | DELETE, OPEN_EXISTING,
            # FILE_ATTRIBUTE_NORMAL
            h = _winapi.CreateFile(path, 0x80000000, 7, 0, 3, 0x80, 0)
            try:
                return msvcrt.open_osfhandle(h, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            except OSError:
                _winapi.CloseHandle(h)
                raise
    return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))


class LocalSource(ByteSource):
    """A local file (see the module text). Raises ``OSError`` when the path
    cannot be opened, ``IsADirectoryError`` for a directory."""

    def __init__(self, path, use_mmap=True):
        self.path = os.fspath(path)
        fd = _open_read(self.path)
        try:
            st = os.fstat(fd)
            import stat as _stat
            if _stat.S_ISDIR(st.st_mode):
                raise IsADirectoryError(self.path)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        self._size = st.st_size
        self._ident = (st.st_dev, st.st_ino)
        self._win = sys.platform == "win32"
        mm = None
        if use_mmap:
            try:
                import mmap as mm
            except ImportError:
                mm = None
        self._mmap = mm
        self.use_mmap = mm is not None
        self._map = None            # POSIX: the mapping and its length
        self._map_len = 0
        self._lock = threading.Lock()
        self.bytes_read = 0
        self.reads = 0

    def close(self):
        with self._lock:
            if self._map is not None:
                self._map.close()
                self._map = None
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def _resized(self, cur):
        if cur != self._size:
            self._size = cur
            self._notify("size")

    def refresh(self):
        if self._fd is None:
            return False
        before = (self._size, self.error)
        try:
            cur = os.fstat(self._fd).st_size
        except OSError as e:
            self._set_error(("io", str(e)))
            return True
        self._resized(cur)
        try:
            st = os.stat(self.path)
            err = None if (st.st_dev, st.st_ino) == self._ident else ("replaced", None)
        except OSError:
            err = ("removed", None)
        if err is not None or (self.error is not None and self.error[0] in ("removed", "replaced")):
            self._set_error(err)
        return (self._size, self.error) != before

    def read(self, off, n):
        fd = self._fd
        if fd is None or n <= 0 or off < 0:
            return b""
        try:
            cur = os.fstat(fd).st_size
        except OSError as e:
            self._set_error(("io", str(e)))
            return b""
        if cur != self._size:
            self._resized(cur)
        end = min(off + n, cur)
        if off >= end:
            return b""
        try:
            data = self._read(fd, off, end - off, cur)
        except (OSError, ValueError, BufferError) as e:
            # the file shrank between the size check and the read (Windows
            # refuses a mapping longer than the file), or a read error
            try:
                cur2 = os.fstat(fd).st_size
            except OSError:
                cur2 = cur
            if cur2 < cur:
                self._resized(cur2)
                return self.read(off, n)
            self._set_error(("io", str(e)))
            return b""
        self.reads += 1
        self.bytes_read += len(data)
        return data

    def _read(self, fd, off, n, cur):
        mm = self._mmap
        if mm is not None and self._win:
            gran = mm.ALLOCATIONGRANULARITY
            base = off - off % gran
            m = mm.mmap(fd, off + n - base, access=mm.ACCESS_READ, offset=base)
            try:
                return m[off - base:off - base + n]
            finally:
                m.close()
        if mm is not None:
            with self._lock:
                m = self._map
                if m is None or self._map_len < off + n or self._map_len > cur:
                    if m is not None:
                        m.close()
                        self._map = None
                    m = self._map = mm.mmap(fd, cur, access=mm.ACCESS_READ)
                    self._map_len = cur
                return m[off:off + n]
        if hasattr(os, "pread"):
            return os.pread(fd, n, off)
        with self._lock:
            os.lseek(fd, off, 0)
            parts = []
            while n > 0:
                b = os.read(fd, n)
                if not b:
                    break
                parts.append(b)
                n -= len(b)
            return b"".join(parts)


# ---------------------------------------------------------------------------
# BytesSource
# ---------------------------------------------------------------------------
class BytesSource(ByteSource):
    """Bytes in memory as a source. ``append`` and ``truncate`` change it and
    notify "size", as a remote source does when its file changes."""

    pushes = True

    def __init__(self, data=b""):
        self._data = bytearray(data)
        self.bytes_read = 0
        self.reads = 0

    @property
    def size(self):
        return len(self._data)

    def read(self, off, n):
        if off < 0 or n <= 0:
            return b""
        data = bytes(self._data[off:off + n])
        self.reads += 1
        self.bytes_read += len(data)
        return data

    def append(self, data):
        if data:
            self._data += data
            self._notify("size")

    def truncate(self, n):
        if n < len(self._data):
            del self._data[n:]
            self._notify("size")


# ---------------------------------------------------------------------------
# BlockSource
# ---------------------------------------------------------------------------
class BlockSource(ByteSource):
    """A block cache in front of a ``fetch(off, n)`` callback (see the
    module text for the pending contract). ``cache_blocks`` is raised so
    that at least 64 KiB fit; ``max_read`` is half the cache."""

    pushes = True

    def __init__(self, fetch, size, block_size=256 * 1024, cache_blocks=64):
        if block_size < 1:
            raise ValueError("block_size must be at least 1")
        self.fetch = fetch
        self._size = int(size)
        self.block_size = int(block_size)
        self.cache_blocks = max(int(cache_blocks), 2 + (65536 + block_size - 1) // block_size)
        self.max_read = self.block_size * max(1, self.cache_blocks // 2)
        self._blocks = OrderedDict()    # block offset -> bytes
        self._wanted = set()            # block offsets asked for, not here yet
        self._failed = {}               # block offset -> message
        self._lock = threading.RLock()
        self.fetches = 0
        self.bytes_fetched = 0
        self.bytes_read = 0
        self.reads = 0

    @property
    def pending(self):
        """Block offsets asked for and not delivered yet."""
        with self._lock:
            return sorted(self._wanted)

    def cached(self):
        """Block offsets in the cache, least recently used first."""
        with self._lock:
            return list(self._blocks)

    def _request(self, b):
        with self._lock:
            if b in self._wanted or b in self._blocks or b in self._failed:
                return
            n = min(self.block_size, self._size - b)
            if n <= 0:
                return
            self._wanted.add(b)
            self.fetches += 1
        got = self.fetch(b, n)
        if got is not None:
            self._store(b, got)

    def read(self, off, n):
        size = self._size
        if off < 0 or n <= 0 or off >= size:
            return b""
        end = min(off + n, size)
        bs = self.block_size
        first = off - off % bs
        blocks = range(first, end, bs)
        with self._lock:
            missing = [b for b in blocks if b not in self._blocks]
        for b in missing:
            self._request(b)
        with self._lock:
            parts = []
            for b in blocks:
                blk = self._blocks.get(b)
                if blk is None:
                    return PENDING
                self._blocks.move_to_end(b)
                parts.append(blk)
        data = parts[0] if len(parts) == 1 else b"".join(parts)
        data = data[off - first:end - first]
        self.reads += 1
        self.bytes_read += len(data)
        return data

    def _store(self, off, data):
        with self._lock:
            self._wanted.discard(off)
            if off >= self._size:
                return False
            data = bytes(data)
            self._blocks[off] = data
            self._blocks.move_to_end(off)
            self.bytes_fetched += len(data)
            while len(self._blocks) > self.cache_blocks:
                self._blocks.popitem(last=False)
            short = (len(data) < min(self.block_size, self._size - off))
        if short:
            # the remote file ended earlier than we thought
            self.set_size(off + len(data))
        return True

    def deliver(self, off, data):
        """The bytes of the block at ``off`` arrived (any thread)."""
        with self._lock:
            if off not in self._wanted:
                return
        if self._store(off, data):
            self._notify("data")

    def fail(self, off, message):
        """The block at ``off`` will not come: reads of it stay pending and
        ``error`` is ``("fetch", message)`` until ``retry()``."""
        with self._lock:
            self._wanted.discard(off)
            self._failed[off] = message
        self._set_error(("fetch", message))

    def retry(self):
        """Forget failed blocks: the next read asks for them again."""
        with self._lock:
            self._failed.clear()
        self._set_error(None)
        self._notify("data")

    def set_size(self, n):
        """The remote file is now ``n`` bytes long (any thread)."""
        n = max(0, int(n))
        with self._lock:
            old = self._size
            if n == old:
                return
            self._size = n
            bs = self.block_size
            for b in list(self._blocks):
                blk = self._blocks[b]
                if b >= n or (n > old and len(blk) < bs) or b + len(blk) > n:
                    del self._blocks[b]
            for b in list(self._wanted):
                if b >= n or n > old:
                    # an answer to a request sized for the old length would
                    # be stored short: ask again
                    self._wanted.discard(b)
        self._notify("size")

    def drop_cache(self):
        with self._lock:
            self._blocks.clear()


# ---------------------------------------------------------------------------
# PageCache
# ---------------------------------------------------------------------------
class PageCache(object):
    """Small LRU of fixed pages in front of a source, keyed by offset (never
    by content). ``read`` returns bytes or ``PENDING``; a page shorter than
    ``page`` is the end of the source as it was when read and is read again
    when the source has grown. ``clear()`` after the source changed."""

    def __init__(self, source, page=4096, pages=256):
        self.source = source
        self.page = page
        self.pages = pages
        self._p = OrderedDict()

    def clear(self):
        self._p.clear()

    def _page(self, po):
        p = self._p.get(po)
        size = self.source.size
        if p is not None and (len(p) == self.page or po + len(p) >= size):
            if po + len(p) > size:
                p = p[:max(0, size - po)]
            self._p.move_to_end(po)
            return p
        p = self.source.read(po, self.page)
        if p is PENDING:
            return PENDING
        self._p[po] = p
        if len(self._p) > self.pages:
            self._p.popitem(last=False)
        return p

    def read(self, off, n):
        if n <= 0 or off < 0:
            return b""
        size = self.source.size
        end = min(off + n, size)
        if off >= end:
            return b""
        ps = self.page
        first = off - off % ps
        parts = []
        pending = False
        for po in range(first, end, ps):
            p = self._page(po)
            if p is PENDING:
                pending = True      # go on: ask for every missing page now
                continue
            if not pending:
                parts.append(p)
                if len(p) < ps:
                    break
        if pending:
            return PENDING
        data = parts[0] if len(parts) == 1 else b"".join(parts)
        return data[off - first:end - first]

    def byte(self, off):
        """The byte at ``off`` as an int, -1 past the end, or ``PENDING``."""
        b = self.read(off, 1)
        if b is PENDING:
            return PENDING
        return b[0] if b else -1


# ---------------------------------------------------------------------------
# LineIndex
# ---------------------------------------------------------------------------
class LineIndex(object):
    """Line breaks (see "Line breaks" in the module text) and a sparse index
    of line numbers over a ``PageCache``. Every method that has to read
    returns ``PENDING`` when the reader does."""

    #: Checkpoints closer than this to an existing one are not kept.
    SPACING = 64 * 1024

    def __init__(self, reader, utf8=False, line_max=LINE_MAX):
        self.reader = reader
        self.utf8 = utf8
        self.M = line_max
        self._co = array("q", [0])      # checkpoint offsets, sorted
        self._cn = array("q", [0])      # newlines before each

    # ---- raw searches -------------------------------------------------------
    def _find_nl(self, lo, hi):
        """First ``\\n`` in [lo, hi): its offset, -1, or PENDING. Reads in
        growing windows so a short line costs little."""
        r = self.reader
        w = 256
        while lo < hi:
            e = min(hi, lo + w)
            d = r.read(lo, e - lo)
            if d is PENDING:
                return PENDING
            i = d.find(_NL)
            if i >= 0:
                return lo + i
            if len(d) < e - lo:
                return -1
            lo = e
            w = min(w * 2, 1 << 16)
        return -1

    def _rfind_nl(self, lo, hi):
        """Last ``\\n`` in [lo, hi): its offset, -1, or PENDING."""
        r = self.reader
        lo = max(0, lo)
        w = 256
        while lo < hi:
            s = max(lo, hi - w)
            d = r.read(s, hi - s)
            if d is PENDING:
                return PENDING
            i = d.rfind(_NL)
            if i >= 0:
                return s + i
            hi = s
            w = min(w * 2, 1 << 16)
        return -1

    def _adj(self, q):
        """A forced break at ``q`` moved past UTF-8 continuation bytes."""
        if not self.utf8:
            return q
        d = self.reader.read(q, 3)
        if d is PENDING:
            return PENDING
        k = 0
        while k < len(d) and 0x80 <= d[k] < 0xC0:
            k += 1
        return q + k

    # ---- breaks -------------------------------------------------------------
    def start_of(self, p):
        """Start of the line holding offset ``p`` (``p == size`` gives the
        start of the line the end of the file is in or after)."""
        size = self.reader.source.size
        p = max(0, min(p, size))
        if p == 0:
            return 0
        M = self.M
        q0 = p - p % M
        n = self._rfind_nl(q0, p)
        if n is PENDING:
            return PENDING
        if n >= 0:
            return n + 1
        if q0 == 0:
            return 0
        n2 = self._rfind_nl(q0 - M, q0)
        if n2 is PENDING:
            return PENDING
        if n2 >= 0:
            return n2 + 1
        a = self._adj(q0)
        if a is PENDING:
            return PENDING
        if a <= p:
            return a
        return self.start_of(q0 - 1)

    def next_start(self, s):
        """``(content_end, next_start, newline)`` of the line starting at
        ``s``: its text is [s, content_end), the next line starts at
        ``next_start`` (``size`` at the end) and ``newline`` says whether a
        ``\\n`` ended it."""
        r = self.reader
        size = r.source.size
        if s >= size:
            return (size, size, False)
        M = self.M
        q1 = s - s % M + M
        i = self._find_nl(s, min(size, q1))
        if i is PENDING:
            return PENDING
        if i < 0 and q1 < size:
            forced = True
            if s > q1 - M:
                j = self._rfind_nl(q1 - M, s)
                if j is PENDING:
                    return PENDING
                forced = j < 0
            if forced:
                a = self._adj(q1)
                if a is PENDING:
                    return PENDING
                return (a, a, False)
            i = self._find_nl(q1, min(size, q1 + M))
            if i is PENDING:
                return PENDING
            if i < 0:
                q2 = q1 + M
                if q2 >= size:
                    return (size, size, False)
                a = self._adj(q2)
                if a is PENDING:
                    return PENDING
                return (a, a, False)
        if i < 0:
            return (size, size, False)
        ce = i
        if i > s:
            b = r.byte(i - 1)
            if b is PENDING:
                return PENDING
            if b == 13:
                ce = i - 1
        return (ce, i + 1, True)

    def last_start(self):
        """Start of the last line (0 for an empty file)."""
        size = self.reader.source.size
        return 0 if size == 0 else self.start_of(size - 1)

    # ---- line numbers -------------------------------------------------------
    def learn(self, off, newlines):
        """Remember that ``newlines`` ``\\n`` come before ``off``."""
        co = self._co
        i = bisect.bisect_right(co, off)
        if co[i - 1] == off:
            return
        if off - co[i - 1] < self.SPACING:
            return
        if i < len(co) and co[i] - off < self.SPACING:
            return
        co.insert(i, off)
        self._cn.insert(i, newlines)

    def checkpoint(self, off):
        """The nearest checkpoint at or before ``off``: ``(offset,
        newlines)``."""
        i = bisect.bisect_right(self._co, off) - 1
        return self._co[i], self._cn[i]

    def checkpoints(self):
        return list(zip(self._co, self._cn))

    def truncate(self, size):
        """Forget checkpoints past ``size`` (the source shrank)."""
        co = self._co
        while len(co) > 1 and co[-1] > size:
            co.pop()
            self._cn.pop()

    def count(self, a, b):
        """``\\n`` in [a, b) read straight from the source in 1 MiB chunks,
        or PENDING."""
        src = self.reader.source
        n = 0
        step = min(1 << 20, max(4096, getattr(src, "max_read", 1 << 20)))
        while a < b:
            d = src.read(a, min(step, b - a))
            if d is PENDING:
                return PENDING
            if not d:
                break
            n += d.count(_NL)
            a += len(d)
        return n

    def number_at(self, off, limit=1 << 16):
        """1-based number of the line holding ``off`` when the nearest
        checkpoint is at most ``limit`` bytes before it (counting what is
        between and learning the result), else None. PENDING while the
        bytes are not at hand."""
        co, cn = self.checkpoint(off)
        if off - co > limit:
            return None
        c = self.count(co, off)
        if c is PENDING:
            return PENDING
        self.learn(off, cn + c)
        return cn + c + 1


# ---------------------------------------------------------------------------
# Jobs: Searcher and LineSeek
# ---------------------------------------------------------------------------
class _Job(object):
    """A job run a slice at a time: ``step(budget)`` returns True when it
    finished. ``waiting`` is True after a slice that stopped at a pending
    read. ``progress`` is 0.0 to 1.0. ``cancel()`` finishes it."""

    done = False
    waiting = False
    cancelled = False
    progress = 0.0

    def cancel(self):
        self.cancelled = True
        self.done = True


_SLOW = object()        # what a search answers whose regex took too long


class Searcher(_Job):
    """Find ``needle`` (bytes) or ``regex`` (a compiled bytes pattern) in
    ``source``: forwards, the first match starting at or after ``start``;
    backwards, the last match starting before ``start``. ``end`` limits a
    forward search (default: the end of the source), ``stop`` a backward one
    (default 0). After it finished ``found`` is ``(start, end)`` or None.
    ``error`` is "slow" when the regex took too long for the text, else None.
    ``scanned`` counts the bytes looked at."""

    error = None

    def __init__(self, source, needle=None, regex=None, start=0, backwards=False,
                 end=None, stop=0, chunk=65536, overlap=None):
        if (needle is None) == (regex is None):
            raise ValueError("give needle or regex")
        if needle is not None and not needle:
            raise ValueError("empty needle")
        self.source = source
        self.needle = needle
        self.regex = regex
        self.backwards = backwards
        top = getattr(source, "max_read", 1 << 30)
        self.chunk = max(1, min(chunk, top))
        self.min_chunk = min(self.chunk, 16384)
        self.max_chunk = max(self.chunk, min(4 << 20, top))
        if overlap is None:
            overlap = len(needle) - 1 if needle is not None else REGEX_SPAN
        self.overlap = overlap
        size = source.size
        if backwards:
            self.lo = max(0, stop)
            self.pos = max(self.lo, min(start, size))
            self.total = max(1, self.pos - self.lo)
        else:
            self.hi = size if end is None else min(end, size)
            self.pos = max(0, start)
            self.total = max(1, self.hi - self.pos)
        self.first = self.pos
        self.found = None
        self.scanned = 0

    def _read(self, off, n):
        d = self.source.read(off, n)
        if d is PENDING:
            self.waiting = True
        return d

    def step(self, budget=0.008):
        if self.done:
            return True
        self.waiting = False
        t0 = time.monotonic()
        deadline = t0 + budget
        while not self.done:
            c0 = time.monotonic()
            n = self.chunk
            got = self._back() if self.backwards else self._fwd()
            if got is PENDING:
                return False
            if got is _SLOW:
                left = self.pos - self.lo if self.backwards else self.hi - self.pos
                if min(n, left) > self.min_chunk:
                    self.chunk = self.min_chunk
                    return False
                self.error = "slow"
                self.done = True
                break
            now = time.monotonic()
            # the next chunk should take about a quarter of the budget at
            # the rate this one went (a slow regex gets small chunks)
            if budget > 0 and now > c0:
                want = int(n / (now - c0) * budget / 4)
                self.chunk = max(self.min_chunk, min(self.max_chunk, want))
            if now >= deadline:
                break
        return self.done

    def _match(self, d, ctx, limit):
        """The match in ``d`` that counts, the first or (backwards) the last
        one that starts from ``ctx`` on and before ``limit``: None, or
        ``_SLOW``. An empty match shows nothing."""
        from . import _timelimit

        def look():
            last = None
            for m in self.regex.finditer(d, ctx):
                if m.start() >= limit:
                    break
                if m.end() > m.start():
                    last = m
                    if not self.backwards:
                        break
            return last

        try:
            return _timelimit.run(look, REGEX_SECONDS)
        except _timelimit.TooSlow:
            return _SLOW

    def _fwd(self):
        pos, hi = self.pos, self.hi
        if pos >= hi:
            self.done = True
            self.progress = 1.0
            return True
        wend = min(hi, pos + self.chunk)
        if self.needle is not None:
            d = self._read(pos, wend - pos + self.overlap)
            if d is PENDING:
                return PENDING
            i = d.find(self.needle)
            if i >= 0 and pos + i + len(self.needle) <= max(hi, pos):
                self.found = (pos + i, pos + i + len(self.needle))
                self.done = True
        else:
            ctx = min(pos, 256)
            d = self._read(pos - ctx, ctx + wend - pos + self.overlap)
            if d is PENDING:
                return PENDING
            m = self._match(d, ctx, wend - pos + ctx)
            if m is _SLOW:
                return _SLOW
            if m is not None:
                self.found = (pos - ctx + m.start(), pos - ctx + m.end())
                self.done = True
        self.scanned += wend - pos
        self.pos = wend
        self.progress = min(1.0, (wend - self.first) / float(self.total))
        if wend >= hi:
            self.done = True
        return True

    def _back(self):
        hi, lo = self.pos, self.lo
        if hi <= lo:
            self.done = True
            self.progress = 1.0
            return True
        wlo = max(lo, hi - self.chunk)
        if self.needle is not None:
            d = self._read(wlo, hi - wlo + self.overlap)
            if d is PENDING:
                return PENDING
            i = d.rfind(self.needle)
            if i >= 0 and wlo + i < hi:
                self.found = (wlo + i, wlo + i + len(self.needle))
                self.done = True
        else:
            ctx = min(wlo, 256)
            d = self._read(wlo - ctx, ctx + hi - wlo + self.overlap)
            if d is PENDING:
                return PENDING
            m = self._match(d, ctx, hi - wlo + ctx)
            if m is _SLOW:
                return _SLOW
            if m is not None:
                self.found = (wlo - ctx + m.start(), wlo - ctx + m.end())
                self.done = True
        self.scanned += hi - wlo
        self.pos = wlo
        self.progress = min(1.0, (self.first - wlo) / float(self.total))
        if wlo <= lo:
            self.done = True
        return True


class LineSeek(_Job):
    """Find where line ``n`` (1-based) starts, counting ``\\n`` from the
    nearest checkpoint of ``index`` and leaving a checkpoint per chunk.
    ``found`` is the offset; past the last line it is the start of the last
    line and ``beyond`` is True."""

    def __init__(self, index, n, chunk=1 << 20):
        self.index = index
        self.n = max(1, int(n))
        src = index.reader.source
        self.chunk = max(4096, min(chunk, getattr(src, "max_read", chunk)))
        want = self.n - 1
        # a checkpoint can sit anywhere in a line: start from the last one
        # with fewer newlines before it than wanted, then count forwards
        i = max(0, bisect.bisect_left(index._cn, want) - 1)
        self.pos, self.lines = index._co[i], index._cn[i]
        self.first = self.pos
        self.found = None
        self.beyond = False
        if want == 0:
            self.found = 0
            self.done = True

    def step(self, budget=0.008):
        if self.done:
            return True
        self.waiting = False
        src = self.index.reader.source
        deadline = time.monotonic() + budget
        want = self.n - 1
        while not self.done:
            size = src.size
            if self.pos >= size:
                last = self.index.last_start()
                if last is PENDING:
                    self.waiting = True
                    return False
                self.found = last
                self.beyond = True
                self.done = True
                break
            d = src.read(self.pos, min(self.chunk, size - self.pos))
            if d is PENDING:
                self.waiting = True
                return False
            c = d.count(_NL)
            if self.lines + c >= want:
                k = -1
                for _ in range(want - self.lines):
                    k = d.find(_NL, k + 1)
                self.found = self.pos + k + 1
                self.index.learn(self.found, want)
                self.done = True
                break
            self.pos += len(d)
            self.lines += c
            self.index.learn(self.pos, self.lines)
            self.progress = min(1.0, self.pos / float(max(1, size)))
            if time.monotonic() >= deadline:
                break
        return self.done

"""Archives as folders (F5.1): zip, tar (plain, gz, bz2, xz) and the
single-file gz / bz2 / xz formats are browsed and read like directories
through the file-system service (``FS_ARC``, spec in
``apps/conmux/docs/protocol.md``, "Archives"), and read by the archive jobs
of the job host (F5.2, ``conmux.jobops_archive``).

    src = open_file(path)                       # a regular file, read by pread
    idx = get_index(src, path, state_dir)       # the members (cached)
    scan = idx.listing(b"dir/sub", sort, flags, mask)   # packed rows, like fs.scan
    arc = Arc((path,), state_dir)               # an opened chain (nested archives)
    i, stream = arc.reader(b"dir/file")         # a seekable read of one member

Addressing. An archive is a *chain*: the absolute path of a file, then for
archives inside archives the member path of each nested archive (at most
``proto.MAX_ARC_LEVELS`` levels); the directory or member inside the
innermost one is a relative path. Member paths are normalised for browsing:
empty and ``.`` components dropped, a leading ``/`` dropped (the member is
flagged ``F_ABS``); a member with a ``..`` component is not listed (counted
in ``unsafe``) and never extracted.

Names are raw bytes, never transcoded: a tar name as stored (tarfile with
``surrogateescape``), a zip name as stored (no cp437 guess; an Info-ZIP
unicode path extra field is used when its CRC matches the name). They are
data: the client draws them through ``fm_model.display_name``.

Reading. A member is read through a seekable stream: zip stored members
directly by ``pread``; deflated members and the decoded stream of a
tar.gz / tar.bz2 / tar.xz / gz / bz2 / xz are decompressed forward with a
cache of ``CACHE_BLOCKS`` decoded blocks of ``BLOCK`` bytes; a read before
the decoder's position starts again from the nearest *checkpoint* (a copy of
the zlib decoder state, kept every few MiB, at most ``CKPT_MAX`` per
archive: gz and deflate only, bz2 and lzma decoders cannot be copied) or
from the start. Never a whole member in memory.

The tar member index (offsets, sizes, names, modes, times) is built once
per archive and kept in memory (``MEM_INDEXES`` archives) and in
``<state dir>/archives`` (0700; files 0600 through ``paths.open_private``)
keyed by the archive's device, inode, size and mtime; a stale or damaged
cache file is rebuilt, never trusted (magic, sha256 of the whole file, the
key inside it, every array checked). Zip indexes go there too (a large
central directory takes a while to parse).

Hostile archives. Every bound is checked before memory is taken: members
listed (``MAX_MEMBERS``, then ``truncated``), name length (``MAX_NAME``),
directory depth (``MAX_DEPTH``), nesting (``MAX_ARC_LEVELS``), one read of
tarfile while indexing (``INDEX_READ_CAP``: a pax header or GNU long name
claiming gigabytes), the central directory (``MAX_CD``), the decoded /
compressed ratio while indexing (``MAX_RATIO``), the lzma memory
(``LZMA_MEMLIMIT``). A member whose data overlaps another member or runs
past the end of the file, a truncated stream, a wrong size in a header give
an error for that member (``F_DAMAGED``) or one clean ``ArcError``.

External tools (``7z``, ``unrar``, ``zstd``) are found once with
``shutil.which`` and run with an argv list, never a shell; a format whose
tool is missing is simply not offered (``formats()``).

Standard library only (``zipfile`` is not used for reading: it decodes
names and takes the central directory on trust); imports no UI module.
Nothing here runs on the server's loop thread except ``start`` and the
callbacks it hands to the service.
"""
import bisect
import collections
import hashlib
import json
import os
import stat
import struct
import sys
import threading
import time
import zlib
from array import array

from conmux import proto

__all__ = ["ArcError", "open_file", "probe", "get_index", "Index", "Arc", "formats", "tools",
           "reset_tools", "normalize", "member_parts", "MAX_MEMBERS", "start"]

#: members of one archive indexed at most (then the listing says "truncated")
MAX_MEMBERS = 200000
#: bytes of a member path at most (longer ones are skipped and counted)
MAX_NAME = 4096
#: directory levels of a member path at most
MAX_DEPTH = 256
#: bytes of one decoded block, and blocks cached per stream
BLOCK = 64 << 10
CACHE_BLOCKS = 32
#: compressed bytes fed to a decoder at once
IN_CHUNK = 64 << 10
#: decoder checkpoints per archive, and their first spacing (doubled when full)
CKPT_MAX = 32
CKPT_SPACING = 4 << 20
#: one read of tarfile while indexing, and any other read
INDEX_READ_CAP = 4 << 20
READ_CAP = 16 << 20
#: indexing stops ("damaged") when the decoded bytes exceed MAX_RATIO times
#: the compressed bytes plus RATIO_SLACK
MAX_RATIO = 4000
RATIO_SLACK = 64 << 20
#: bytes of a zip central directory at most
MAX_CD = 256 << 20
#: memory an xz / lzma decoder may use
LZMA_MEMLIMIT = 256 << 20
#: single-file archives up to this compressed size are decoded once to know
#: their size (larger ones: gzip's trailer, or unknown)
SINGLE_DECODE_MAX = 32 << 20
#: archive indexes kept in memory, and their members in all
MEM_INDEXES = 8
MEM_MEMBERS = 1000000
#: archives a client keeps open (with their decoder state)
CLIENT_ARCS = 2
#: member streams an opened archive keeps
ARC_STREAMS = 2
#: the index cache in the state dir
CACHE_DIR = "archives"
CACHE_KEEP = 64
CACHE_MAX_BYTES = 256 << 20
#: bytes of a symbolic link target stored as a zip member's data
LINK_MAX = 4096

T_UNKNOWN, T_FILE, T_DIR, T_LINK = proto.T_UNKNOWN, proto.T_FILE, proto.T_DIR, proto.T_LINK
T_FIFO, T_SOCK, T_CHR, T_BLK = proto.T_FIFO, proto.T_SOCK, proto.T_CHR, proto.T_BLK

# member flags
F_DAMAGED = 0x01            # data overlaps another member / past the end / truncated
F_ENCRYPTED = 0x02
F_SYNTH = 0x04              # a directory the archive does not name (its members imply it)
F_SPARSE = 0x08
F_HARDLINK = 0x10           # tar hard link: ``links[i]`` is the member it names
F_UNSUPPORTED = 0x20        # zip compression method not handled
F_NOSIZE = 0x40             # size unknown (a large single-file bz2 / xz)
F_ABS = 0x80                # the stored path was absolute (written relative)

TAR_FORMATS = ("tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst")
SINGLE_FORMATS = ("gz", "bz2", "xz", "zst")
TOOL_FORMATS = ("7z", "rar")
#: formats whose index is cached in the state dir
CACHED = ("zip",) + TAR_FORMATS
_CODEC = {"tar.gz": "gz", "gz": "gz", "tar.bz2": "bz2", "bz2": "bz2", "tar.xz": "xz",
          "xz": "xz", "tar.zst": "zst", "zst": "zst"}
_SINGLE_EXT = {"gz": (b".gz", b".z", b"-gz"), "bz2": (b".bz2", b".bz"), "xz": (b".xz", b".lzma"),
               "zst": (b".zst", b".zstd")}
#: names whose file Enter opens as an archive (the server checks the magic)
EXTENSIONS = (".zip", ".jar", ".war", ".ear", ".apk", ".whl", ".epub", ".odt", ".ods", ".odp",
              ".docx", ".xlsx", ".pptx", ".nupkg", ".tar", ".tgz", ".taz", ".tar.gz", ".tbz",
              ".tbz2", ".tar.bz2", ".txz", ".tar.xz", ".gz", ".bz2", ".xz", ".lzma", ".tzst",
              ".tar.zst", ".zst", ".7z", ".rar", ".cbz", ".cbr")

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOCTTY = getattr(os, "O_NOCTTY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_PATH = getattr(os, "O_PATH", 0)


class ArcError(Exception):
    """A failure with a protocol error code (``not-archive``, ``damaged``,
    ``truncated``, ``encrypted``, ``unsupported``, ``not-found``,
    ``is-dir``, ``not-regular``, ``too-deep``, ``too-large``)."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


def _b2s(b):
    return bytes(b).decode("utf-8", "surrogateescape")


def _s2b(s):
    return s.encode("utf-8", "surrogateescape") if isinstance(s, str) else bytes(s)


def damaged(exc):
    """An exception from reading a hostile archive as an ``ArcError``."""
    if isinstance(exc, ArcError):
        return exc
    if isinstance(exc, OSError) and exc.errno is not None:
        return exc
    return ArcError("damaged", "damaged archive: %s" % (exc or exc.__class__.__name__))


# ---- external tools -----------------------------------------------------------------

TOOL_NAMES = (("7z", ("7z", "7za", "7zz")), ("unrar", ("unrar",)), ("zstd", ("zstd",)))
_TOOLS = None
_TOOLS_LOCK = threading.Lock()


def tools():
    """``{"7z": path or None, "unrar": ..., "zstd": ...}``, looked up once
    through ``shutil.which`` (``reset_tools`` forgets it: tests)."""
    global _TOOLS
    with _TOOLS_LOCK:
        if _TOOLS is None:
            import shutil
            found = {}
            for key, names in TOOL_NAMES:
                path = None
                for n in names:
                    path = shutil.which(n)
                    if path:
                        break
                found[key] = path
            _TOOLS = found
        return _TOOLS


def reset_tools():
    global _TOOLS
    with _TOOLS_LOCK:
        _TOOLS = None


def formats():
    """The formats offered with the tools installed now: ``{"browse":
    [...], "extract": [...], "pack": [...]}``."""
    t = tools()
    browse = ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz", "gz", "bz2", "xz"]
    pack = ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz"]
    if t.get("zstd"):
        browse += ["tar.zst", "zst"]
        pack.append("tar.zst")
    if t.get("7z"):
        browse += ["7z", "rar"]
        pack.append("7z")
    extract = list(browse)
    if t.get("unrar") and "rar" not in extract:
        extract.append("rar")
    return {"browse": browse, "extract": extract, "pack": pack}


# ---- byte sources ---------------------------------------------------------------------

def file_key(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


class FileSource(object):
    """A regular file read by ``pread``; counts the bytes it read."""

    def __init__(self, fd, st, path=None):
        self.fd = fd
        self.size = st.st_size
        self.key = file_key(st)
        self.mtime_ns = st.st_mtime_ns
        self.mode = st.st_mode
        self.path = path
        self.bytes_read = 0

    def pread(self, off, n):
        if n <= 0 or off >= self.size or self.fd < 0:
            return b""
        n = min(n, self.size - off)
        parts = []
        got = 0
        while got < n:
            b = os.pread(self.fd, n - got, off + got)
            if not b:
                break
            parts.append(b)
            got += len(b)
        self.bytes_read += got
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def close(self):
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def __del__(self):
        self.close()


def open_file(path):
    """A ``FileSource`` of the regular file ``path`` (symbolic links
    followed, as the viewer does). Anything else is refused before it is
    opened for reading (a FIFO or a device is never opened)."""
    if isinstance(path, str):
        path = os.fsencode(path)
    if _O_PATH:
        pfd = os.open(path, _O_PATH | _O_CLOEXEC)
        try:
            st = os.fstat(pfd)
            if not stat.S_ISREG(st.st_mode):
                raise ArcError("not-regular", "not a regular file")
            fd = os.open("/proc/self/fd/%d" % pfd, os.O_RDONLY | _O_CLOEXEC | _O_NOCTTY | _O_NONBLOCK)
        finally:
            os.close(pfd)
    else:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise ArcError("not-regular", "not a regular file")
        fd = os.open(path, os.O_RDONLY | _O_CLOEXEC | _O_NOCTTY | _O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArcError("not-regular", "not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return FileSource(fd, st, path)


class StreamSource(object):
    """A member of an archive as the source of a nested archive."""

    def __init__(self, stream, size, key, mtime_ns=0):
        self.stream = stream
        self.size = size
        self.key = key
        self.mtime_ns = mtime_ns
        self.mode = 0o100644
        self.path = None
        self.bytes_read = 0

    def pread(self, off, n):
        if n <= 0 or off >= self.size:
            return b""
        self.stream.seek(off)
        data = self.stream.read(min(n, self.size - off, READ_CAP))
        self.bytes_read += len(data)
        return data

    def close(self):
        self.stream.close()


# ---- seekable streams ---------------------------------------------------------------

class Stream(object):
    """Read-only and seekable: ``read(n)``, ``seek(off, whence)``,
    ``tell()`` (what tarfile needs). ``size`` -1: unknown. A read larger
    than ``cap`` is refused."""
    size = -1
    cap = READ_CAP
    pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        if whence == 1:
            off += self.pos
        elif whence == 2:
            if self.size < 0:
                raise ArcError("unsupported", "the size of this stream is not known")
            off += self.size
        if off < 0:
            raise ValueError("negative seek position")
        self.pos = off
        return off

    def read(self, n=-1):
        if n is None or n < 0:
            if self.size < 0:
                raise ArcError("too-large", "a read of unknown length")
            n = max(0, self.size - self.pos)
        if n > self.cap:
            raise ArcError("too-large", "a read of %d bytes (at most %d)" % (n, self.cap))
        if self.size >= 0:
            n = min(n, max(0, self.size - self.pos))
        if n <= 0:
            return b""
        data = self._read_at(self.pos, n)
        self.pos += len(data)
        return data

    def _read_at(self, p, n):
        raise NotImplementedError

    def close(self):
        pass


class RawStream(Stream):
    """``length`` bytes of a source from ``start`` (a stored zip member, a
    plain tar)."""

    def __init__(self, src, start, length):
        self.src = src
        self.start = start
        self.size = length
        self.pos = 0

    def _read_at(self, p, n):
        return self.src.pread(self.start + p, n)


class _Ckpts(object):
    """Decoder states (zlib copies) at block boundaries, shared by the
    streams of one archive; ``CKPT_MAX`` at most: when full the spacing
    doubles and every other one goes."""

    def __init__(self, spacing=None, maxn=None):
        self.lock = threading.Lock()
        self.spacing = spacing or CKPT_SPACING
        self.maxn = maxn or CKPT_MAX
        self.pos = []
        self.items = []

    def due(self, pos):
        return pos > 0 and pos % self.spacing == 0

    def add(self, item):
        with self.lock:
            p = item[0]
            if p % self.spacing:
                return
            i = bisect.bisect_left(self.pos, p)
            if i < len(self.pos) and self.pos[i] == p:
                return
            self.pos.insert(i, p)
            self.items.insert(i, item)
            while len(self.pos) > self.maxn:
                self.spacing *= 2
                keep = [k for k in range(len(self.pos)) if self.pos[k] % self.spacing == 0]
                self.pos = [self.pos[k] for k in keep]
                self.items = [self.items[k] for k in keep]

    def best(self, p):
        with self.lock:
            i = bisect.bisect_right(self.pos, p) - 1
            return self.items[i] if i >= 0 else None

    def __len__(self):
        return len(self.pos)


_ZKINDS = ("gz", "deflate")
_MAGIC = {"gz": b"\x1f\x8b", "bz2": b"BZh", "xz": b"\xfd7zXZ\x00"}


class CodecStream(Stream):
    """The decoded bytes of ``clen`` compressed bytes of ``src`` from
    ``start`` (-1: to the end). ``kind``: gz (members concatenated), bz2
    (streams concatenated), xz (streams concatenated), deflate (raw, a zip
    member), zip-bz2, zip-lzma. The decoder always stands on a block
    boundary; blocks read are cached (``CACHE_BLOCKS``)."""

    def __init__(self, src, start, clen, kind, size=-1, ckpts=None):
        self.src = src
        self.start = start
        self.clen = (src.size - start) if clen < 0 else clen
        self.kind = kind
        self.size = size
        self.pos = 0
        self.cache = collections.OrderedDict()
        self.ckpts = ckpts if kind in _ZKINDS else None
        self.ratio_cap = None       # (ratio, slack) while indexing
        self.eof_at = -1            # the decoded length once the end was reached
        self.truncated = False
        self.decoded = 0            # bytes decoded in all (stats)
        self.restarts = 0
        self._reset()

    # ---- the decoder ----
    def _reset(self):
        self.dec = self._new_dec()
        self.cpos = 0
        self.dpos = 0
        self.pending = b""
        self.extra = b""
        self.done = False
        self.members = 0

    def _new_dec(self):
        k = self.kind
        if k == "gz":
            return zlib.decompressobj(31)
        if k == "deflate":
            return zlib.decompressobj(-15)
        if k in ("bz2", "zip-bz2"):
            import bz2
            return bz2.BZ2Decompressor()
        if k == "xz":
            import lzma
            return lzma.LZMADecompressor(lzma.FORMAT_AUTO, memlimit=LZMA_MEMLIMIT)
        if k == "zip-lzma":
            return None                     # made once its header is read
        raise ArcError("unsupported", "no decoder for %s" % k)

    def _input(self):
        if self.pending:
            d, self.pending = self.pending, b""
            return d
        left = self.clen - self.cpos
        if left <= 0:
            return b""
        d = self.src.pread(self.start + self.cpos, min(IN_CHUNK, left))
        self.cpos += len(d)
        return d

    def _peek(self, n):
        while len(self.pending) < n:
            left = self.clen - self.cpos
            if left <= 0:
                break
            d = self.src.pread(self.start + self.cpos, min(IN_CHUNK, left))
            if not d:
                break
            self.cpos += len(d)
            self.pending += d
        return self.pending[:n]

    def _start_lzma(self):
        import lzma
        head = self._peek(4)
        if len(head) < 4:
            raise ArcError("damaged", "a truncated lzma member")
        psize = struct.unpack("<H", head[2:4])[0]
        h = self._peek(4 + psize)
        if len(h) < 4 + psize:
            raise ArcError("damaged", "a truncated lzma member")
        f = lzma._decode_filter_properties(lzma.FILTER_LZMA1, h[4:4 + psize])
        if f.get("dict_size", 0) > LZMA_MEMLIMIT:
            raise ArcError("unsupported", "an lzma dictionary of %d bytes" % f["dict_size"])
        self.pending = self.pending[4 + psize:]
        self.dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[f])

    def _next_member(self, unused):
        magic = _MAGIC.get(self.kind)
        self.pending = unused + self.pending
        if magic is None:
            self.done = True
            return
        if self.kind == "xz":               # stream padding: NUL bytes
            while True:
                if not self._peek(1):
                    break
                stripped = self.pending.lstrip(b"\0")
                if stripped:
                    self.pending = stripped
                    break
                self.pending = b""
        if self._peek(len(magic)) == magic:
            self.dec = self._new_dec()
            self.members += 1
        else:
            self.done = True                # the end (trailing bytes are ignored)

    def _step(self, want):
        if self.extra:
            out, self.extra = self.extra[:want], self.extra[want:]
            return out
        d = self.dec
        if self.kind in _ZKINDS:
            if d.unconsumed_tail:
                data = d.unconsumed_tail
            else:
                data = self._input()
                if not data:
                    out = b"" if d.eof else d.flush()
                    if not d.eof:
                        self.truncated = True
                    self.done = True
                    out, self.extra = out[:want], out[want:]
                    return out
            out = d.decompress(data, want)
            if d.eof:
                self._next_member(d.unused_data)
            return out
        if d is None:
            self._start_lzma()
            d = self.dec
        if d.needs_input:
            data = self._input()
            if not data:
                self.truncated = True
                self.done = True
                return b""
        else:
            data = b""
        out = d.decompress(data, want)
        if d.eof:
            self._next_member(d.unused_data)
        return out

    def _produce(self, want):
        parts = []
        got = 0
        idle = 0
        try:
            while got < want and not self.done:
                mark = (self.cpos, len(self.pending))
                chunk = self._step(want - got)
                if chunk:
                    parts.append(chunk)
                    got += len(chunk)
                    idle = 0
                elif mark == (self.cpos, len(self.pending)):
                    idle += 1
                    if idle > 10000:
                        raise ArcError("damaged", "the decoder makes no progress")
        except Exception as e:  # noqa: BLE001 - a hostile stream: one clean error
            raise damaged(e) from None
        data = parts[0] if len(parts) == 1 else b"".join(parts)
        self.dpos += len(data)
        self.decoded += len(data)
        rc = self.ratio_cap
        if rc is not None and self.dpos > self.cpos * rc[0] + rc[1]:
            raise ArcError("damaged", "decoded data over %d times the compressed size: stopped"
                           % rc[0])
        return data

    def _ckpt(self):
        c = self.ckpts
        if c is not None and not self.done and c.due(self.dpos):
            try:
                dec = self.dec.copy()
            except (ValueError, AttributeError):
                return
            c.add((self.dpos, self.cpos, self.pending, self.extra, self.members, dec))

    def _restore(self, c):
        pos, cpos, pending, extra, members, dec = c
        self.dec = dec.copy()
        self.dpos, self.cpos, self.pending, self.extra, self.members = pos, cpos, pending, extra, members
        self.done = False

    def _goto(self, start):
        """Put the decoder at ``start`` (a block boundary) or as close
        before it as a checkpoint allows."""
        c = self.ckpts.best(start) if self.ckpts is not None else None
        if start < self.dpos:
            self.restarts += 1
            if c is not None:
                self._restore(c)
            else:
                self._reset()
        elif c is not None and c[0] > self.dpos:
            self._restore(c)

    def _load_block(self, b):
        start = b * BLOCK
        if 0 <= self.eof_at <= start:
            return None
        self._goto(start)
        while self.dpos < start:
            data = self._produce(BLOCK)
            self._ckpt()
            if len(data) < BLOCK:
                self.eof_at = self.dpos
                return None
        data = self._produce(BLOCK)
        if len(data) < BLOCK:
            self.eof_at = self.dpos
        self._ckpt()
        if not data:
            return None
        self.cache[b] = data
        while len(self.cache) > CACHE_BLOCKS:
            self.cache.popitem(last=False)
        return data

    def _read_at(self, p, n):
        out = []
        while n > 0:
            b, off = divmod(p, BLOCK)
            blk = self.cache.get(b)
            if blk is None:
                blk = self._load_block(b)
                if blk is None:
                    break
            else:
                self.cache.move_to_end(b)
            piece = blk[off:off + n]
            if not piece:
                break
            out.append(piece)
            p += len(piece)
            n -= len(piece)
            if len(blk) < BLOCK:
                break
        return out[0] if len(out) == 1 else b"".join(out)

    def at_end(self):
        """True when the stream's end was reached (``eof_at`` is its length)."""
        return self.eof_at >= 0


class PipeStream(CodecStream):
    """The output of a tool (``zstd -dc``, ``7z x -so``) as a forward
    stream: a read before the position runs the tool again."""

    def __init__(self, argv, size=-1):
        self.argv = list(argv)
        self.proc = None
        Stream.__init__(self)
        self.size = size
        self.pos = 0
        self.cache = collections.OrderedDict()
        self.ckpts = None
        self.ratio_cap = None
        self.eof_at = -1
        self.truncated = False
        self.decoded = 0
        self.restarts = 0
        self.cpos = 0
        self._reset()

    def _reset(self):
        self._kill()
        self.dpos = 0
        self.done = False
        self.extra = b""
        self.cpos = 0

    def _kill(self):
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass
            try:
                p.stdout.close()
            except OSError:
                pass
            p.wait()

    def _step(self, want):
        import subprocess
        if self.proc is None:
            self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, close_fds=True)
        data = os.read(self.proc.stdout.fileno(), min(want, 1 << 20))
        if not data:
            self.done = True
            rc = self.proc.wait()
            if rc != 0:
                self.truncated = True
                if self.dpos == 0:
                    raise ArcError("damaged", "%s failed (exit %d)" % (
                        os.path.basename(self.argv[0]), rc))
        return data

    def _ckpt(self):
        pass

    def close(self):
        self._kill()

    def __del__(self):
        try:
            self._kill()
        except Exception:  # noqa: BLE001
            pass


class TarMember(Stream):
    """A tar member inside the decoded archive stream (sparse members
    through tarfile's block map)."""

    def __init__(self, base, offset, size, sparse=None):
        import tarfile
        self._f = tarfile._FileInFile(base, offset, size, sparse)
        self.size = size
        self.pos = 0

    def _read_at(self, p, n):
        import tarfile
        self._f.seek(p)
        try:
            return self._f.read(n)
        except tarfile.ReadError:
            raise ArcError("truncated", "the member is longer than the archive") from None


# ---- format probe -----------------------------------------------------------------

def is_tar_header(b):
    """True when ``b`` (512 bytes) is a tar header with a valid checksum."""
    if len(b) < 512 or b[:512] == bytes(512):
        return False
    field = b[148:156].split(b"\0", 1)[0].strip()
    try:
        want = int(field or b"x", 8)
    except ValueError:
        return False
    s = sum(b[:148]) + 8 * 32 + sum(b[156:512])
    signed = sum(struct.unpack("148b8x356b", b[:512])) + 256
    return want in (s, signed)


def _head_decoded(src, kind, n=1024):
    try:
        s = CodecStream(src, 0, -1, kind)
        return s.read(n)
    except Exception:  # noqa: BLE001 - not this format after all
        return b""


def probe(src, name=b""):
    """The archive format of ``src`` from its first bytes, or None."""
    head = src.pread(0, 1024)
    name = _s2b(name or b"").lower()
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    for magic, kind in ((b"\x1f\x8b", "gz"), (b"BZh", "bz2"), (b"\xfd7zXZ\x00", "xz")):
        if head.startswith(magic):
            if kind == "bz2" and head[4:10] != b"1AY&SY" and head[4:10] != b"\x17rE8P\x90":
                return None
            inner = _head_decoded(src, kind, 512)
            return ("tar." + kind) if is_tar_header(inner) else kind
    t = tools()
    if head.startswith(b"\x28\xb5\x2f\xfd") and t.get("zstd") and src.path is not None:
        try:
            s = PipeStream([t["zstd"], "-dcq", "--", src.path])
            inner = s.read(512)
            s.close()
        except (OSError, ArcError):
            inner = b""
        return "tar.zst" if is_tar_header(inner) else "zst"
    if head.startswith(b"7z\xbc\xaf\x27\x1c") and t.get("7z") and src.path is not None:
        return "7z"
    if head.startswith(b"Rar!\x1a\x07") and src.path is not None and (t.get("7z") or t.get("unrar")):
        return "rar"
    if is_tar_header(head[:512]):
        return "tar"
    if src.size >= 22 and name.endswith((b".zip", b".jar", b".exe", b".sfx")):
        tail = src.pread(max(0, src.size - 65557), 65557)
        if b"PK\x05\x06" in tail:
            return "zip"
    return None


# ---- the member index ---------------------------------------------------------------

def member_parts(raw):
    """``(parts, absolute, unsafe)`` of a stored member path: empty and
    ``.`` components dropped; ``unsafe`` when a ``..`` component is in it."""
    absolute = raw.startswith(b"/")
    parts = [c for c in raw.split(b"/") if c and c != b"."]
    return parts, absolute, b".." in parts


def normalize(path):
    """A path inside an archive as the index keys it (bytes; b"" the top);
    None when it holds ``..``."""
    parts, _a, unsafe = member_parts(_s2b(path))
    if unsafe:
        return None
    return b"/".join(parts)


_ARRAYS = (("offs", "I"), ("base", "I"), ("parent", "i"), ("types", "B"), ("modes", "I"),
           ("sizes", "q"), ("mtimes", "q"), ("data", "q"), ("aux", "q"), ("lim", "q"),
           ("method", "B"), ("flags", "B"), ("crc", "I"))
_INFO_INT = ("members", "unsafe", "skipped", "absolute", "special", "usize")
_I64 = (1 << 63) - 1


def _clamp(v, lo=0, hi=_I64):
    try:
        v = int(v)
    except (TypeError, ValueError, OverflowError):
        return lo
    return lo if v < lo else hi if v > hi else v


class ArcScan(object):
    """A directory inside an archive as the listing store wants it (the
    fields of ``fs.Scan``; no directory fd)."""
    __slots__ = ("dfd", "names", "offs", "types", "flags", "sizes", "mtimes", "modes", "n",
                 "order")


class Index(object):
    """The members of one archive in parallel arrays (see ``_ARRAYS``):
    the normalised path of member ``i`` is ``names[offs[i]:offs[i+1]]``,
    its name from ``base[i]`` on, ``parent[i]`` the directory it is in (-1:
    the top). ``data``: zip local header offset / tar data offset in the
    decoded stream; ``aux``: zip compressed size / tar header offset;
    ``lim``: zip, where the member's data must end. ``links``: link targets
    (symbolic and hard links of a tar). ``info``: members seen, ``unsafe``
    (``..``), ``skipped`` (too long / deep), ``absolute``, ``special``
    (devices, FIFOs), ``truncated``, ``damaged`` (text or None), ``usize``
    (decoded length of a compressed tar, when known)."""

    def __init__(self, fmt, default_mtime=0):
        self.format = fmt
        self.names = bytearray()
        for a, code in _ARRAYS:
            setattr(self, a, array(code))
        self.offs.append(0)
        self.links = {}
        self.sparse = {}
        self.info = {"members": 0, "unsafe": 0, "skipped": 0, "absolute": 0, "special": 0,
                     "usize": -1, "truncated": False, "damaged": None}
        self.dirs = {b"": -1}
        self.kids = None
        self.ckpts = _Ckpts() if _CODEC.get(fmt) == "gz" else None
        self.default_mtime = default_mtime
        self._paths = {}
        self.build_ms = 0.0

    @property
    def n(self):
        return len(self.types)

    def path(self, i):
        return bytes(self.names[self.offs[i]:self.offs[i + 1]])

    def name(self, i):
        return bytes(self.names[self.offs[i] + self.base[i]:self.offs[i + 1]])

    # ---- building ----
    def full(self):
        return self.info["members"] >= MAX_MEMBERS

    def add(self, raw, t, mode=0, size=0, mtime=0, data=0, aux=0, lim=0, method=0, flags=0,
            crc=0, link=None, sparse=None):
        """Add a member (later entries of the same path replace earlier
        ones, as an extract would leave them). False when the index is full."""
        if self.full():
            self.info["truncated"] = True
            return False
        self.info["members"] += 1
        parts, absolute, unsafe = member_parts(raw)
        if unsafe:
            self.info["unsafe"] += 1
            return True
        if not parts:
            return True                     # "./" or "/": the top itself
        if len(raw) > MAX_NAME or len(parts) > MAX_DEPTH:
            self.info["skipped"] += 1
            return True
        if absolute:
            flags |= F_ABS
            self.info["absolute"] += 1
        if t in (T_FIFO, T_CHR, T_BLK, T_SOCK):
            self.info["special"] += 1
        norm = b"/".join(parts)
        i = self._paths.get(norm)
        if i is None and t == T_DIR:
            i = self.dirs.get(norm)
        vals = (t, mode, _clamp(size), _clamp(mtime, -_I64, _I64), _clamp(data), _clamp(aux),
                _clamp(lim), method & 0xFF, flags & 0xFF, crc & 0xFFFFFFFF)
        if i is not None:
            if t != T_DIR and self.dirs.get(norm) == i:
                del self.dirs[norm]
            self._set(i, vals)
        else:
            par = self._dir(parts[:-1])
            i = self._append(norm, len(norm) - len(parts[-1]), par, vals)
            self._paths[norm] = i
        if t == T_DIR:
            self.dirs[norm] = i
        if link is not None:
            self.links[i] = link
        else:
            self.links.pop(i, None)
        if sparse:
            self.sparse[i] = sparse
        else:
            self.sparse.pop(i, None)
        return True

    def _set(self, i, vals):
        (self.types[i], self.modes[i], self.sizes[i], self.mtimes[i], self.data[i], self.aux[i],
         self.lim[i], self.method[i], self.flags[i], self.crc[i]) = vals

    def _append(self, norm, base, par, vals):
        i = len(self.types)
        self.names.extend(norm)
        self.offs.append(len(self.names))
        self.base.append(base)
        self.parent.append(par)
        for a, v in zip(("types", "modes", "sizes", "mtimes", "data", "aux", "lim", "method",
                         "flags", "crc"), vals):
            getattr(self, a).append(v)
        return i

    def _dir(self, parts):
        if not parts:
            return -1
        key = b"/".join(parts)
        i = self.dirs.get(key)
        if i is not None:
            return i
        par = self._dir(parts[:-1])
        i = self._append(key, len(key) - len(parts[-1]), par,
                         (T_DIR, 0o40755, 0, self.default_mtime, 0, 0, 0, 0, F_SYNTH, 0))
        self.dirs[key] = i
        return i

    def finish(self):
        self.names = bytes(self.names)
        self._paths = None
        self._kids()
        return self

    def _kids(self):
        kids = {}
        par = self.parent
        for i in range(len(par)):
            a = kids.get(par[i])
            if a is None:
                a = kids[par[i]] = array("I")
            a.append(i)
        self.kids = kids

    # ---- queries ----
    def lookup(self, member):
        """The index of member ``member`` (bytes path), or None."""
        norm = normalize(member)
        if not norm:
            return None
        d = self.dirs.get(norm)
        if d is not None:
            return d
        parent, _s, name = norm.rpartition(b"/")
        p = self.dirs.get(parent)
        if p is None:
            return None
        found = None
        for i in self.kids.get(p, ()):
            if self.name(i) == name:
                found = i               # the last one (they replace each other)
        return found

    def listing(self, inner, sort=proto.SORT_NAME, lflags=0, mask=""):
        """The directory ``inner`` as an ``ArcScan`` sorted and filtered
        like a directory listing."""
        from conmux import fs
        norm = normalize(inner)
        d = self.dirs.get(norm) if norm is not None else None
        if d is None:
            raise ArcError("not-found", "no folder %s in the archive" % proto.fs_display(_s2b(inner)))
        kids = self.kids.get(d, ())
        n = len(kids)
        names = bytearray()
        offs = array("I", [0])
        types = array("B")
        flags = array("B")
        sizes = array("q")
        mtimes = array("q")
        modes = array("I")
        bad = F_DAMAGED | F_ENCRYPTED | F_UNSUPPORTED
        for i in kids:
            names.extend(self.names[self.offs[i] + self.base[i]:self.offs[i + 1]])
            offs.append(len(names))
            t = self.types[i]
            types.append(t)
            f = self.flags[i]
            rf = proto.RF_ERROR if f & bad else 0
            if f & F_NOSIZE:
                rf |= proto.RF_NOSTAT
            flags.append(rf)
            sizes.append(self.sizes[i])
            mtimes.append(self.mtimes[i])
            m = self.modes[i]
            if not m & 0o170000:
                m |= {T_DIR: 0o040000, T_LINK: 0o120000, T_FIFO: 0o010000, T_CHR: 0o020000,
                      T_BLK: 0o060000}.get(t, 0o100000)
            modes.append(m & 0xFFFFFFFF)
        s = ArcScan()
        s.dfd = -1
        s.names = bytes(names)
        s.offs, s.types, s.flags, s.sizes, s.mtimes, s.modes, s.n = (offs, types, flags, sizes,
                                                                    mtimes, modes, n)
        s.order = fs.build_order(s.names, offs, types, flags, sizes, mtimes, n, sort, lflags, mask)
        return s

    def summary(self):
        d = dict(self.info)
        d["format"] = self.format
        d["entries"] = self.n
        return d

    # ---- the cache file ----
    def dumps(self, key):
        hdr = {"key": list(key), "format": self.format, "n": self.n, "nbytes": len(self.names),
               "info": self.info, "byteorder": sys.byteorder, "mtime": self.default_mtime,
               "items": dict((code, array(code).itemsize) for _a, code in _ARRAYS),
               "links": [[i, _b2s(v)] for i, v in self.links.items()],
               "sparse": [[i, v] for i, v in self.sparse.items()]}
        hj = json.dumps(hdr, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        parts = [CACHE_MAGIC, struct.pack("<I", len(hj)), hj, bytes(self.names)]
        parts += [getattr(self, a).tobytes() for a, _c in _ARRAYS]
        blob = b"".join(parts)
        return blob + hashlib.sha256(blob).digest()

    @classmethod
    def loads(cls, blob, key):
        """An index from a cache file, checked throughout; ``ValueError``
        when anything is off (the caller rebuilds)."""
        if len(blob) < len(CACHE_MAGIC) + 36 or not blob.startswith(CACHE_MAGIC):
            raise ValueError("not an index cache")
        body, digest = blob[:-32], blob[-32:]
        if hashlib.sha256(body).digest() != digest:
            raise ValueError("checksum")
        p = len(CACHE_MAGIC)
        (hl,) = struct.unpack_from("<I", body, p)
        p += 4
        hdr = json.loads(body[p:p + hl].decode("ascii"))
        p += hl
        if not isinstance(hdr, dict) or hdr.get("key") != list(key):
            raise ValueError("stale")
        if hdr.get("byteorder") != sys.byteorder:
            raise ValueError("byte order")
        fmt = hdr.get("format")
        if fmt not in CACHED:
            raise ValueError("format")
        n, nb = hdr.get("n"), hdr.get("nbytes")
        if type(n) is not int or type(nb) is not int or not 0 <= n <= MAX_MEMBERS * 2 or nb < 0:
            raise ValueError("counts")
        items = hdr.get("items") or {}
        idx = cls(fmt, _clamp(hdr.get("mtime"), -_I64, _I64))
        idx.names = body[p:p + nb]
        if len(idx.names) != nb:
            raise ValueError("names")
        p += nb
        for a, code in _ARRAYS:
            arr = array(code)
            if items.get(code) != arr.itemsize:
                raise ValueError("item size")
            cnt = n + 1 if a == "offs" else n
            ln = cnt * arr.itemsize
            if p + ln > len(body):
                raise ValueError("short")
            arr.frombytes(body[p:p + ln])
            p += ln
            setattr(idx, a, arr)
        if p != len(body):
            raise ValueError("trailing bytes")
        offs = idx.offs
        if offs[0] != 0 or offs[n] != nb or any(offs[k] > offs[k + 1] for k in range(n)):
            raise ValueError("offsets")
        for i in range(n):
            if idx.base[i] > offs[i + 1] - offs[i] or not -1 <= idx.parent[i] < n \
                    or idx.parent[i] == i or idx.types[i] > T_BLK:
                raise ValueError("entry %d" % i)
            pi = idx.parent[i]
            if pi >= 0 and idx.types[pi] != T_DIR:
                raise ValueError("parent of %d" % i)
        for i, s in hdr.get("links") or []:
            if type(i) is not int or not 0 <= i < n or not isinstance(s, str):
                raise ValueError("links")
            idx.links[i] = _s2b(s)
        for i, sp in hdr.get("sparse") or []:
            if type(i) is not int or not 0 <= i < n or not isinstance(sp, list):
                raise ValueError("sparse")
            out = []
            for pair in sp:
                if not (isinstance(pair, list) and len(pair) == 2
                        and all(type(v) is int and v >= 0 for v in pair)):
                    raise ValueError("sparse")
                out.append((pair[0], pair[1]))
            idx.sparse[i] = out
        info = hdr.get("info") or {}
        for k in _INFO_INT:
            idx.info[k] = _clamp(info.get(k, 0), -1)
        idx.info["truncated"] = bool(info.get("truncated"))
        dm = info.get("damaged")
        idx.info["damaged"] = dm if isinstance(dm, str) else None
        idx._paths = None
        dirs = {b"": -1}
        for i in range(n):
            if idx.types[i] == T_DIR:
                dirs[idx.path(i)] = i
        idx.dirs = dirs
        idx._kids()
        return idx


CACHE_MAGIC = b"conmux-arcidx 1\n"


# ---- building indexes ---------------------------------------------------------------

def _dos_time(md, mt):
    try:
        return int(time.mktime((1980 + (md >> 9), (md >> 5) & 15, md & 31, mt >> 11,
                                (mt >> 5) & 63, (mt & 31) * 2, 0, 0, -1))) * 10 ** 9
    except (OverflowError, ValueError):
        return 0


def zip_entries(src):
    """``(entries, info)``: the central directory of a zip, raw: each entry
    a dict (name bytes, sizes, offsets, method, flags, crc, mode, mtime).
    Raises ``ArcError`` when there is no usable central directory."""
    size = src.size
    if size < 22:
        raise ArcError("damaged", "too short for a zip")
    tlen = min(size, 65557)
    tail = src.pread(size - tlen, tlen)
    j = tail.rfind(b"PK\x05\x06")
    while j >= 0 and len(tail) - j < 22:
        j = tail.rfind(b"PK\x05\x06", 0, j)
    if j < 0:
        raise ArcError("damaged", "no end of central directory")
    eocd = size - tlen + j
    (_s, _d, _cd, _nd, n_total, cd_size, cd_off, _cl) = struct.unpack_from("<4sHHHHIIH", tail, j)
    z64 = 0
    if (n_total == 0xFFFF or cd_size == 0xFFFFFFFF or cd_off == 0xFFFFFFFF) and eocd >= 20:
        loc = src.pread(eocd - 20, 20)
        if loc[:4] == b"PK\x06\x07":
            e64 = struct.unpack("<4sIQI", loc)[2]
            rec = src.pread(e64, 56) if e64 < size else b""
            if len(rec) == 56 and rec[:4] == b"PK\x06\x06":
                vals = struct.unpack("<4sQHHIIQQQQ", rec)
                n_total, cd_size, cd_off = vals[7], vals[8], vals[9]
                z64 = 76
    concat = eocd - z64 - cd_size - cd_off
    if concat < 0 or cd_size > MAX_CD or cd_off + concat + cd_size > size:
        raise ArcError("damaged", "the central directory is not inside the file")
    cd_start = cd_off + concat
    cd = src.pread(cd_start, cd_size)
    out = []
    info = {"truncated": False, "damaged": None, "concat": concat, "cd_start": cd_start}
    p = 0
    ln = len(cd)
    while p + 46 <= ln:
        if cd[p:p + 4] != b"PK\x01\x02":
            info["damaged"] = "a bad central directory entry"
            break
        (_s, vmade, _vn, flag, method, mt, md, crc, csize, usize, nlen, xlen, clen, _ds, _ia,
         eattr, hoff) = struct.unpack_from("<4sHHHHHHIIIHHHHHII", cd, p)
        q = p + 46
        name = cd[q:q + nlen]
        extra = cd[q + nlen:q + nlen + xlen]
        p = q + nlen + xlen + clen
        if p > ln:
            info["damaged"] = "a truncated central directory"
            break
        if len(out) >= MAX_MEMBERS:
            info["truncated"] = True
            break
        mtime = _dos_time(md, mt)
        x = 0
        while x + 4 <= len(extra):
            xid, xl = struct.unpack_from("<HH", extra, x)
            xd = extra[x + 4:x + 4 + xl]
            x += 4 + xl
            if xid == 0x0001:
                k = 0
                for field in ("usize", "csize", "hoff"):
                    v = {"usize": usize, "csize": csize, "hoff": hoff}[field]
                    if v == 0xFFFFFFFF and k + 8 <= len(xd):
                        v = struct.unpack_from("<Q", xd, k)[0]
                        k += 8
                        if field == "usize":
                            usize = v
                        elif field == "csize":
                            csize = v
                        else:
                            hoff = v
            elif xid == 0x5455 and len(xd) >= 5 and xd[0] & 1:
                mtime = struct.unpack_from("<i", xd, 1)[0] * 10 ** 9
            elif xid == 0x7075 and len(xd) >= 5 and xd[0] == 1:
                if struct.unpack_from("<I", xd, 1)[0] == zlib.crc32(name):
                    u = xd[5:]
                    try:
                        u.decode("utf-8")
                        name = u
                    except UnicodeDecodeError:
                        pass
        unix = (vmade >> 8) == 3
        mode = (eattr >> 16) & 0xFFFF if unix else 0
        isdir = name.endswith(b"/") or stat.S_ISDIR(mode) or (not unix and eattr & 0x10)
        if not stat.S_IFMT(mode):
            mode |= (0o040755 if isdir else (0o100444 if (not unix and eattr & 1) else 0o100644))
        if isdir:
            t = T_DIR
        elif stat.S_ISLNK(mode):
            t = T_LINK
        elif stat.S_ISREG(mode):
            t = T_FILE
        else:
            t = {stat.S_IFIFO: T_FIFO, stat.S_IFCHR: T_CHR, stat.S_IFBLK: T_BLK,
                 stat.S_IFSOCK: T_SOCK}.get(stat.S_IFMT(mode), T_FILE)
        out.append({"name": name, "t": t, "mode": mode, "usize": usize, "csize": csize,
                    "hoff": hoff + concat, "method": method, "flag": flag, "crc": crc,
                    "mtime": mtime, "nlen": nlen, "mt": mt, "md": md, "vmade": vmade,
                    "eattr": eattr})
    # where each member's data must end: before the next local header (by
    # offset) or the central directory; a member that cannot fit overlaps
    order = sorted(range(len(out)), key=lambda k: out[k]["hoff"])
    for pos, k in enumerate(order):
        e = out[k]
        lim = out[order[pos + 1]]["hoff"] if pos + 1 < len(order) else cd_start
        e["lim"] = lim
        e["bad"] = e["hoff"] + 30 + e["nlen"] + e["csize"] > lim or e["hoff"] + 30 > size
    return out, info


ZIP_METHODS = (0, 8, 12, 14)


def build_zip(src, default_mtime=0):
    entries, zinfo = zip_entries(src)
    idx = Index("zip", default_mtime)
    for e in entries:
        fl = 0
        if e["flag"] & 1:
            fl |= F_ENCRYPTED
        if e["t"] in (T_FILE, T_LINK) and e["method"] not in ZIP_METHODS:
            fl |= F_UNSUPPORTED
        if e["bad"]:
            fl |= F_DAMAGED
        size = e["usize"] if e["t"] != T_DIR else 0
        if not idx.add(e["name"], e["t"], e["mode"], size, e["mtime"], e["hoff"], e["csize"],
                       e["lim"], e["method"], fl, e["crc"]):
            break
    idx.info["truncated"] = idx.info["truncated"] or zinfo["truncated"]
    idx.info["damaged"] = zinfo["damaged"]
    return idx.finish()


def _tar_type(ti):
    import tarfile
    if ti.isdir():
        return T_DIR
    if ti.issym():
        return T_LINK
    if ti.islnk():
        return T_FILE
    if ti.ischr():
        return T_CHR
    if ti.isblk():
        return T_BLK
    if ti.isfifo():
        return T_FIFO
    if ti.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.CONTTYPE) or ti.isreg():
        return T_FILE
    return T_FILE


_TYPE_BITS = {T_DIR: 0o040000, T_LINK: 0o120000, T_FIFO: 0o010000, T_CHR: 0o020000,
              T_BLK: 0o060000, T_FILE: 0o100000}


def tar_members(stream):
    """Yield the ``TarInfo`` of a tar stream (tarfile over our seekable
    stream, names as raw bytes through surrogateescape); a damaged tail
    ends the iteration with ``ArcError("damaged")`` raised after the last
    good member."""
    import tarfile
    try:
        tf = tarfile.open(fileobj=stream, mode="r:", encoding="utf-8", errors="surrogateescape")
    except Exception as e:  # noqa: BLE001
        raise damaged(e) from None
    while True:
        try:
            ti = tf.next()
        except Exception as e:  # noqa: BLE001
            raise damaged(e) from None
        tf.members = []                     # tarfile keeps every member otherwise
        if ti is None:
            return
        yield ti


def build_tar(stream, fmt, default_mtime=0):
    import tarfile
    idx = Index(fmt, default_mtime)
    if isinstance(stream, CodecStream) and not isinstance(stream, PipeStream):
        if stream.ckpts is not None:
            idx.ckpts = stream.ckpts
        stream.ratio_cap = (MAX_RATIO, RATIO_SLACK)
    stream.cap = INDEX_READ_CAP
    last = None
    try:
        for ti in tar_members(stream):
            t = _tar_type(ti)
            mode = (ti.mode & 0o7777) | _TYPE_BITS.get(t, 0o100000)
            fl = 0
            link = None
            sparse = None
            size = ti.size
            if ti.issym():
                link = _s2b(ti.linkname)
                size = len(link)
            elif ti.islnk():
                link = _s2b(ti.linkname)
                fl |= F_HARDLINK
                size = 0
            if ti.issparse():
                fl |= F_SPARSE
                sparse = [(_clamp(a), _clamp(b)) for a, b in (ti.sparse or [])][:100000]
            if t in (T_DIR, T_CHR, T_BLK, T_FIFO):
                size = 0
            mt = ti.mtime
            try:
                mtime = int(round(float(mt) * 1e9))
            except (TypeError, ValueError, OverflowError):
                mtime = 0
            last = idx.n
            if not idx.add(_s2b(ti.name), t, mode, size, mtime, ti.offset_data, ti.offset,
                           flags=fl, link=link, sparse=sparse):
                break
    except ArcError as e:
        idx.info["damaged"] = e.message
        if "unexpected end of data" in e.message and last is not None and last < idx.n:
            idx.flags[last] |= F_DAMAGED     # its data runs past the end
    except tarfile.TarError as e:
        idx.info["damaged"] = str(e)
    stream.cap = READ_CAP
    if isinstance(stream, CodecStream):
        stream.ratio_cap = None
        if stream.at_end():
            idx.info["usize"] = stream.eof_at
    elif stream.size >= 0:
        idx.info["usize"] = stream.size
    usize = idx.info["usize"]
    if usize >= 0:
        for i in range(idx.n):
            if idx.types[i] == T_FILE and not idx.flags[i] & (F_HARDLINK | F_SYNTH) \
                    and not idx.flags[i] & F_SPARSE and idx.data[i] + idx.sizes[i] > usize:
                idx.flags[i] |= F_DAMAGED
    return idx.finish()


def single_name(name, fmt):
    """The member name of a single-file archive: its name without the
    compression suffix."""
    base = os.path.basename(_s2b(name or b"data")) or b"data"
    low = base.lower()
    for ext in _SINGLE_EXT.get(fmt, ()):
        if low.endswith(ext) and len(base) > len(ext):
            return base[:-len(ext)]
    return base + b".out"


def build_single(src, fmt, name, stream_fn):
    idx = Index(fmt, src.mtime_ns)
    mtime = src.mtime_ns
    size = -1
    if fmt == "gz":
        head = src.pread(0, 10)
        if len(head) >= 8:
            m = struct.unpack_from("<I", head, 4)[0]
            if m:
                mtime = m * 10 ** 9
    if src.size <= SINGLE_DECODE_MAX and fmt != "zst":
        s = stream_fn()
        s.ratio_cap = (MAX_RATIO, RATIO_SLACK)
        try:
            s.seek(0)
            while s.read(1 << 20):
                pass
            size = s.pos
        except ArcError as e:
            idx.info["damaged"] = e.message
            size = s.pos
    elif fmt == "gz" and src.size < (1 << 32):
        size = struct.unpack("<I", src.pread(src.size - 4, 4))[0]
    fl = 0 if size >= 0 else F_NOSIZE
    mode = (src.mode & 0o777) | 0o100000
    idx.add(single_name(name, fmt), T_FILE, mode, max(size, 0), mtime, flags=fl)
    idx.info["usize"] = size
    return idx.finish()


def _7z_listing(tool, path):
    """Members of a 7z / rar through ``7z l -slt``: ``[(path bytes, is dir,
    size, mtime_ns)]``."""
    import subprocess
    try:
        p = subprocess.run([tool, "l", "-slt", "-ba", "-p-", "--", path], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise ArcError("damaged", "7z failed: %s" % e)
    if p.returncode != 0:
        raise ArcError("damaged", "7z could not list the archive (exit %d)" % p.returncode)
    out = []
    cur = {}
    for line in p.stdout.split(b"\n") + [b""]:
        line = line.rstrip(b"\r")
        if not line:
            if b"Path" in cur:
                attrs = cur.get(b"Attributes", b"")
                isdir = cur.get(b"Folder") == b"+" or attrs.startswith(b"D")
                try:
                    size = int(cur.get(b"Size") or b"0")
                except ValueError:
                    size = 0
                mt = 0
                m = cur.get(b"Modified")
                if m:
                    try:
                        mt = int(time.mktime(time.strptime(m[:19].decode("ascii"),
                                                           "%Y-%m-%d %H:%M:%S"))) * 10 ** 9
                    except (ValueError, UnicodeError, OverflowError):
                        mt = 0
                out.append((cur[b"Path"], isdir, size, mt))
                if len(out) > MAX_MEMBERS:
                    break
            cur = {}
            continue
        k, sep, v = line.partition(b" = ")
        if sep:
            cur[k] = v
    return out


def build_tool(src, fmt):
    t = tools()
    idx = Index(fmt, src.mtime_ns)
    if not t.get("7z"):
        raise ArcError("unsupported", "browsing %s needs 7z" % fmt)
    for path, isdir, size, mt in _7z_listing(t["7z"], src.path):
        if not idx.add(path.replace(b"\\", b"/") if b"/" not in path else path,
                       T_DIR if isdir else T_FILE, 0o040755 if isdir else 0o100644,
                       0 if isdir else size, mt):
            break
    return idx.finish()


def whole_stream(src, fmt, ckpts=None):
    """The decoded archive stream of a tar or single-file format."""
    if fmt == "tar":
        return RawStream(src, 0, src.size)
    kind = _CODEC.get(fmt)
    if kind == "zst":
        t = tools()
        if not t.get("zstd") or src.path is None:
            raise ArcError("unsupported", "zstd is not installed")
        return PipeStream([t["zstd"], "-dcq", "--", src.path])
    if kind is None:
        raise ArcError("unsupported", "no stream for %s" % fmt)
    return CodecStream(src, 0, -1, kind, ckpts=ckpts)


def build(src, fmt, name=b""):
    """A fresh index of ``src`` in format ``fmt``."""
    t0 = time.monotonic()
    try:
        if fmt == "zip":
            idx = build_zip(src, src.mtime_ns)
        elif fmt in TAR_FORMATS:
            ck = _Ckpts() if _CODEC.get(fmt) == "gz" else None
            idx = build_tar(whole_stream(src, fmt, ck), fmt, src.mtime_ns)
        elif fmt in SINGLE_FORMATS:
            idx = build_single(src, fmt, name, lambda: whole_stream(src, fmt))
        elif fmt in TOOL_FORMATS:
            idx = build_tool(src, fmt)
        else:
            raise ArcError("not-archive", "not an archive")
    except Exception as e:  # noqa: BLE001 - hostile data: one clean error
        raise damaged(e) from None
    idx.build_ms = (time.monotonic() - t0) * 1000
    return idx


# ---- the index caches -------------------------------------------------------------

_MEM = collections.OrderedDict()
_MEM_LOCK = threading.Lock()


def _mem_get(key):
    with _MEM_LOCK:
        idx = _MEM.get(key)
        if idx is not None:
            _MEM.move_to_end(key)
        return idx


def _mem_put(key, idx):
    with _MEM_LOCK:
        _MEM[key] = idx
        _MEM.move_to_end(key)
        total = sum(i.n for i in _MEM.values())
        while len(_MEM) > 1 and (len(_MEM) > MEM_INDEXES or total > MEM_MEMBERS):
            _k, old = _MEM.popitem(last=False)
            total -= old.n


def forget_memory():
    """Drop the in-memory indexes (tests, measurements)."""
    with _MEM_LOCK:
        _MEM.clear()


def cache_dir(state_dir):
    from conmux import paths
    return paths.private_subdir(state_dir, CACHE_DIR)


def cache_path(state_dir, key):
    h = hashlib.sha256(("%d:%d:%d:%d" % tuple(key)).encode("ascii")).hexdigest()[:40]
    return os.path.join(cache_dir(state_dir), h + ".idx")


def cache_load(state_dir, key):
    """The cached index of the archive ``key``, or None (missing, stale,
    damaged: a damaged file is removed)."""
    try:
        path = cache_path(state_dir, key)
    except (OSError, ValueError):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > (1 << 31):
            raise ValueError("not ours")
        parts = []
        got = 0
        while got < st.st_size:
            b = os.read(fd, min(st.st_size - got, 16 << 20))
            if not b:
                break
            parts.append(b)
            got += len(b)
        return Index.loads(b"".join(parts), key)
    except (ValueError, OSError, struct.error, UnicodeError, TypeError, KeyError, OverflowError):
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    finally:
        os.close(fd)


def cache_store(state_dir, key, idx):
    """Write the index (0600 through ``open_private``, renamed into place)
    and keep the cache within ``CACHE_KEEP`` files / ``CACHE_MAX_BYTES``."""
    from conmux import paths
    try:
        path = cache_path(state_dir, key)
        blob = idx.dumps(key)
        tmp = path + ".%s.tmp" % os.urandom(6).hex()
        fd = paths.open_private(tmp, os.O_WRONLY)
        try:
            mv = memoryview(blob)
            while mv:
                mv = mv[os.write(fd, mv):]
        finally:
            os.close(fd)
        os.rename(tmp, path)
        _prune(os.path.dirname(path))
    except (OSError, paths.PathError, ValueError):
        pass


def _prune(d):
    try:
        names = os.listdir(d)
    except OSError:
        return
    files = []
    now = time.time()
    for n in names:
        p = os.path.join(d, n)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if n.endswith(".tmp") and now - st.st_mtime > 3600:
            try:
                os.unlink(p)
            except OSError:
                pass
        elif n.endswith(".idx"):
            files.append((st.st_mtime, st.st_size, p))
    files.sort()
    total = sum(f[1] for f in files)
    while files and (len(files) > CACHE_KEEP or total > CACHE_MAX_BYTES):
        _m, sz, p = files.pop(0)
        total -= sz
        try:
            os.unlink(p)
        except OSError:
            pass


def get_index(src, name=b"", state_dir=None, mem_key=None):
    """``(index, how, ms)`` of ``src``: from memory, from the state dir's
    cache (top level archives) or built (and cached); ``how`` is "memory",
    "disk" or "built", ``ms`` the time it took. Raises ``ArcError``
    (``not-archive`` when no format matches)."""
    t0 = time.monotonic()
    key = mem_key or (("f",) + tuple(src.key))
    idx = _mem_get(key)
    how = "memory"
    if idx is None and state_dir and mem_key is None:
        idx = cache_load(state_dir, src.key)
        how = "disk"
    if idx is None:
        fmt = probe(src, name)
        if fmt is None:
            raise ArcError("not-archive", "not an archive (or a format whose tool is missing)")
        idx = build(src, fmt, name)
        how = "built"
        if state_dir and mem_key is None and fmt in CACHED:
            cache_store(state_dir, src.key, idx)
    if how != "memory":
        _mem_put(key, idx)
    return idx, how, (time.monotonic() - t0) * 1000


# ---- members ----------------------------------------------------------------------

def zip_data_start(src, hoff, csize, lim):
    """Where the data of the zip member whose local header is at ``hoff``
    starts (the header checked, the data inside ``lim``)."""
    h = src.pread(hoff, 30)
    if len(h) < 30 or h[:4] != b"PK\x03\x04":
        raise ArcError("damaged", "no local header for the member")
    nlen, xlen = struct.unpack_from("<HH", h, 26)
    start = hoff + 30 + nlen + xlen
    if start + csize > lim:
        raise ArcError("damaged", "the member's data runs into the next member")
    return start


def zip_open(src, hoff, csize, lim, method, usize, flags):
    """The stream of a zip member from its central directory fields."""
    if flags & F_ENCRYPTED:
        raise ArcError("encrypted", "the member is encrypted")
    if flags & F_UNSUPPORTED or method not in ZIP_METHODS:
        raise ArcError("unsupported", "zip compression method %d is not supported" % method)
    if flags & F_DAMAGED:
        raise ArcError("damaged", "the member's data overlaps another member or the end")
    start = zip_data_start(src, hoff, csize, lim)
    if method == 0:
        return RawStream(src, start, min(csize, usize))
    kind = {8: "deflate", 12: "zip-bz2", 14: "zip-lzma"}[method]
    return CodecStream(src, start, csize, kind, size=usize)


def zip_member(idx, i, src):
    """The stream of zip member ``i`` of an index (its local header checked)."""
    return zip_open(src, idx.data[i], idx.aux[i], idx.lim[i], idx.method[i], idx.sizes[i],
                    idx.flags[i])


class Arc(object):
    """An opened chain: the archive file and, for nested archives, each
    member opened as the source of the next level. The innermost index
    answers listings; ``reader`` gives member streams (kept, so a viewer
    paging through a member reuses the decoder)."""

    def __init__(self, chain, state_dir=None):
        self.chain = tuple(_s2b(c) for c in chain)
        if not 1 <= len(self.chain) <= proto.MAX_ARC_LEVELS:
            raise ArcError("too-deep", "archives nest %d levels at most" % proto.MAX_ARC_LEVELS)
        self.levels = []                # [source, index, whole stream or None]
        self.streams = collections.OrderedDict()
        self.how = []                   # per level: (memory | disk | built, ms)
        src = open_file(self.chain[0])
        self.levels.append([src, None, None])
        try:
            idx, how, ms = get_index(src, self.chain[0], state_dir)
            self.levels[0][1] = idx
            self.how.append((how, ms))
            for depth in range(1, len(self.chain)):
                member = self.chain[depth]
                pidx = self.levels[depth - 1][1]
                i = pidx.lookup(member)
                if i is None or pidx.types[i] != T_FILE or pidx.flags[i] & F_HARDLINK:
                    raise ArcError("not-found", "no member %s" % proto.fs_display(member))
                ms = self.member_stream(depth - 1, i)
                key = ("n",) + tuple(src.key) + self.chain[1:depth + 1]
                nsrc = StreamSource(ms, pidx.sizes[i], key, pidx.mtimes[i])
                idx, how, ms = get_index(nsrc, member, None, mem_key=key)
                self.how.append((how, ms))
                if idx.format in TOOL_FORMATS or _CODEC.get(idx.format) == "zst":
                    raise ArcError("unsupported", "%s inside an archive is not opened" % idx.format)
                self.levels.append([nsrc, idx, None])
        except BaseException:
            self.close()
            raise

    @property
    def index(self):
        return self.levels[-1][1]

    @property
    def source(self):
        return self.levels[0][0]

    def fresh(self):
        """Still the same file (device, inode, size, mtime)?"""
        st = os.stat(self.chain[0])
        return file_key(st) == self.levels[0][0].key

    def base_stream(self, lv):
        L = self.levels[lv]
        if L[2] is None:
            L[2] = whole_stream(L[0], L[1].format, L[1].ckpts)
        return L[2]

    def member_stream(self, lv, i):
        """A new stream of member ``i`` of level ``lv``."""
        src, idx = self.levels[lv][0], self.levels[lv][1]
        fmt = idx.format
        if fmt == "zip":
            return zip_member(idx, i, src)
        if fmt in TAR_FORMATS:
            if idx.flags[i] & F_DAMAGED:
                raise ArcError("damaged", "the member's data runs past the end of the archive")
            return TarMember(self.base_stream(lv), idx.data[i], idx.sizes[i], idx.sparse.get(i))
        if fmt in SINGLE_FORMATS:
            s = self.base_stream(lv)
            return s
        if fmt in TOOL_FORMATS:
            t = tools()
            if not t.get("7z") or src.path is None:
                raise ArcError("unsupported", "reading %s needs 7z" % fmt)
            return PipeStream([t["7z"], "x", "-so", "-p-", "--", src.path, idx.path(i)],
                              size=idx.sizes[i])
        raise ArcError("unsupported", "no reader for %s" % fmt)

    def reader(self, member):
        """``(i, stream)`` of a regular member (kept for the next read)."""
        idx = self.index
        i = idx.lookup(member)
        if i is None:
            raise ArcError("not-found", "no member %s in the archive" % proto.fs_display(_s2b(member)))
        t = idx.types[i]
        if t == T_DIR:
            raise ArcError("is-dir", "a folder")
        if t != T_FILE:
            raise ArcError("not-regular", "not a regular file")
        if idx.flags[i] & F_HARDLINK:
            j = idx.lookup(idx.links.get(i, b""))
            if j is None or j == i or idx.types[j] != T_FILE or idx.flags[j] & F_HARDLINK:
                raise ArcError("not-found", "a hard link to a member that is not there")
            i = j
        s = self.streams.get(i)
        if s is None:
            s = self.member_stream(len(self.levels) - 1, i)
            self.streams[i] = s
            while len(self.streams) > ARC_STREAMS:
                _k, old = self.streams.popitem(last=False)
                if old is not self.levels[-1][2]:
                    old.close()
        else:
            self.streams.move_to_end(i)
        return i, s

    def read(self, member, offset, length):
        """``(size, mtime_ns, offset, data)`` of a member range (size: the
        member's; when unknown, a lower bound that grows as it is read)."""
        idx = self.index
        i, s = self.reader(member)
        length = min(length, proto.FS_READ_MAX)
        try:
            s.seek(offset)
            data = s.read(length) if length else b""
        except Exception as e:  # noqa: BLE001
            raise damaged(e) from None
        size = idx.sizes[i]
        if idx.flags[i] & F_NOSIZE:
            if isinstance(s, CodecStream) and s.at_end():
                size = s.eof_at
            else:
                size = max(offset + len(data) + BLOCK, BLOCK)
        return size, idx.mtimes[i], offset, data

    def stat(self, member):
        idx = self.index
        if not member:
            d = idx.summary()
            d["chain"] = [_b2s(c) for c in self.chain]
            return d
        i = idx.lookup(member)
        if i is None:
            raise ArcError("not-found", "no member %s in the archive" % proto.fs_display(_s2b(member)))
        t = idx.types[i]
        names = ("unknown", "file", "dir", "link", "fifo", "socket", "char", "block")
        d = {"type": names[t], "mode": idx.modes[i], "size": idx.sizes[i],
             "mtime_ns": idx.mtimes[i], "flags": idx.flags[i], "format": idx.format,
             "path": _b2s(idx.path(i))}
        if i in idx.links:
            d["link" if t == T_LINK else "hardlink"] = _b2s(idx.links[i])
        return d

    def close(self):
        for s in self.streams.values():
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self.streams.clear()
        for L in self.levels:
            if L[2] is not None:
                try:
                    L[2].close()
                except Exception:  # noqa: BLE001
                    pass
        if self.levels:
            self.levels[0][0].close()


# ---- writing archives (the F5.2 jobs; tests) -------------------------------------

ZIP64_FROM = 0xF0000000         # a member this large gets a zip64 local header
_U32 = 0xFFFFFFFF


def dos_time(mtime_ns):
    """``(date, time)`` of a zip header (local time, 1980..2107)."""
    s = mtime_ns // 10 ** 9
    s = min(max(s, 315532800 + 86400), 4354819199)
    try:
        t = time.localtime(s)
    except (OverflowError, ValueError, OSError):
        t = time.localtime(315532800 + 86400)
    year = min(max(t.tm_year, 1980), 2107)
    return (((year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday,
            (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2))


def zip_name_flags(name):
    """0x800 (UTF-8) for a valid non-ASCII UTF-8 name, else 0 (ASCII, or
    raw bytes kept as they are: no flag that would lie)."""
    try:
        name.decode("ascii")
        return 0
    except UnicodeDecodeError:
        try:
            name.decode("utf-8")
            return 0x800
        except UnicodeDecodeError:
            return 0


class _ZipEntry(object):
    __slots__ = ("name", "flag", "method", "md", "mt", "crc", "csize", "usize", "hoff",
                 "eattr", "z64local", "xtime", "comp", "vneed")


class ZipWriter(object):
    """A zip written to the binary file object ``f`` (seekable): members
    from data (``begin`` / ``write`` / ``end``, deflated or stored), raw
    copies of another zip's members (``copy_raw``: compressed data as it
    is, a fresh local header), then ``close`` writes the central directory
    (zip64 records when needed). Names are raw bytes (UTF-8 flag only for
    valid non-ASCII UTF-8); Unix modes in the external attributes; the
    mtime also as an extended timestamp (0x5455)."""

    def __init__(self, f):
        self.f = f
        self.entries = []
        self.pos = f.tell()

    def _w(self, b):
        self.f.write(b)
        self.pos += len(b)

    @staticmethod
    def _xtime(mtime_ns):
        s = mtime_ns // 10 ** 9
        return struct.pack("<HHBi", 0x5455, 5, 1, s) if -(1 << 31) <= s < (1 << 31) else b""

    def begin(self, name, mode, mtime_ns, method=8, size_hint=0, level=6):
        if len(self.entries) >= (1 << 31):
            raise ArcError("too-large", "too many members")
        e = _ZipEntry()
        e.name = bytes(name)
        e.flag = zip_name_flags(e.name)
        e.method = method
        e.md, e.mt = dos_time(mtime_ns)
        e.crc = 0
        e.csize = e.usize = 0
        e.hoff = self.pos
        e.eattr = ((mode & 0xFFFF) << 16) | (0x10 if stat.S_ISDIR(mode) else 0)
        e.z64local = size_hint >= ZIP64_FROM
        e.xtime = self._xtime(mtime_ns)
        e.vneed = 45 if e.z64local else (20 if method else 10)
        extra = (struct.pack("<HHQQ", 1, 16, 0, 0) if e.z64local else b"") + e.xtime
        self._w(struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", e.vneed, e.flag, method, e.mt, e.md,
                            0, _U32 if e.z64local else 0, _U32 if e.z64local else 0,
                            len(e.name), len(extra)) + e.name + extra)
        e.comp = zlib.compressobj(level, zlib.DEFLATED, -15) if method == 8 else None
        return e

    def write(self, e, data):
        if not data:
            return
        e.crc = zlib.crc32(data, e.crc)
        e.usize += len(data)
        out = e.comp.compress(data) if e.comp is not None else data
        if out:
            e.csize += len(out)
            self._w(out)

    def end(self, e):
        if e.comp is not None:
            out = e.comp.flush()
            e.comp = None
            if out:
                e.csize += len(out)
                self._w(out)
        if not e.z64local and (e.usize >= _U32 or e.csize >= _U32):
            raise ArcError("too-large", "a member grew past 4 GiB while it was written")
        here = self.pos
        self.f.seek(e.hoff + 14)
        if e.z64local:
            self.f.write(struct.pack("<I", e.crc))
            self.f.seek(e.hoff + 30 + len(e.name) + 4)
            self.f.write(struct.pack("<QQ", e.usize, e.csize))
        else:
            self.f.write(struct.pack("<III", e.crc, e.csize, e.usize))
        self.f.seek(here)
        self.entries.append(e)

    def add_bytes(self, name, data, mode, mtime_ns, method=None):
        """A whole small member (a directory: ``name`` ends with "/", data
        b""; a symbolic link: its target as data, ``mode`` S_IFLNK)."""
        if method is None:
            method = 8 if len(data) > 64 else 0
        e = self.begin(name, mode, mtime_ns, method, len(data))
        self.write(e, data)
        self.end(e)

    def copy_raw(self, src, ent, step=1 << 20):
        """Copy member ``ent`` (a ``zip_entries`` dict) of the zip ``src``
        without decompressing it; a generator (one step per ``step`` bytes)."""
        start = zip_data_start(src, ent["hoff"], ent["csize"], ent["lim"])
        e = _ZipEntry()
        e.name = ent["name"]
        e.flag = ent["flag"] & ~0x8           # sizes are in the header now
        e.method = ent["method"]
        e.md, e.mt = ent["md"], ent["mt"]
        e.crc, e.csize, e.usize = ent["crc"], ent["csize"], ent["usize"]
        e.hoff = self.pos
        e.eattr = ent["eattr"]
        e.z64local = e.csize >= _U32 or e.usize >= _U32
        e.xtime = b""
        e.comp = None
        e.vneed = 45 if e.z64local else {0: 10, 8: 20, 12: 46, 14: 63}.get(e.method, 20)
        extra = struct.pack("<HHQQ", 1, 16, e.usize, e.csize) if e.z64local else b""
        self._w(struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", e.vneed, e.flag, e.method, e.mt,
                            e.md, e.crc, _U32 if e.z64local else e.csize,
                            _U32 if e.z64local else e.usize, len(e.name), len(extra))
                + e.name + extra)
        left = e.csize
        off = start
        while left > 0:
            b = src.pread(off, min(step, left))
            if not b:
                raise ArcError("damaged", "the member's data ends early")
            self._w(b)
            off += len(b)
            left -= len(b)
            yield
        self.entries.append(e)

    def close(self):
        cd_off = self.pos
        for e in self.entries:
            z64 = b""
            usize, csize, hoff = e.usize, e.csize, e.hoff
            vals = []
            if usize >= _U32:
                vals.append(usize)
                usize = _U32
            if csize >= _U32:
                vals.append(csize)
                csize = _U32
            if hoff >= _U32:
                vals.append(hoff)
                hoff = _U32
            if vals:
                z64 = struct.pack("<HH", 1, 8 * len(vals)) + b"".join(struct.pack("<Q", v) for v in vals)
            extra = z64 + e.xtime
            vneed = max(e.vneed, 45) if vals else e.vneed
            self._w(struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 0x0300 | 45, vneed, e.flag,
                                e.method, e.mt, e.md, e.crc, csize, usize, len(e.name), len(extra),
                                0, 0, 0, e.eattr, hoff) + e.name + extra)
        cd_size = self.pos - cd_off
        n = len(self.entries)
        if n >= 0xFFFF or cd_off >= _U32 or cd_size >= _U32:
            z64_off = self.pos
            self._w(struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, n, n, cd_size,
                                cd_off))
            self._w(struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_off, 1))
            self._w(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF,
                                min(cd_size, _U32), min(cd_off, _U32), 0))
        else:
            self._w(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, n, n, cd_size, cd_off, 0))


class TarWriter(object):
    """A tar (PAX format, names as raw bytes) written to the binary file
    object ``f`` (a compressor's or the part file): ``header`` then the
    member's data by ``write`` and ``end_member`` (pads to 512 bytes; a
    short member is padded with zeros up to its size), ``close`` writes
    the end blocks."""

    def __init__(self, f):
        import tarfile
        self.tarfile = tarfile
        self.f = f
        self.left = 0
        self.written = 0

    def header(self, name, t, mode, size, mtime_ns, link=b"", uid=0, gid=0):
        tf = self.tarfile
        ti = tf.TarInfo(_b2s(name))
        ti.type = {T_DIR: tf.DIRTYPE, T_LINK: tf.SYMTYPE, T_FILE: tf.REGTYPE}.get(t, tf.REGTYPE)
        if t == "hardlink":
            ti.type = tf.LNKTYPE
        ti.mode = mode & 0o7777
        ti.size = size if ti.type == tf.REGTYPE else 0
        ti.mtime = mtime_ns / 1e9 if mtime_ns % 10 ** 9 else mtime_ns // 10 ** 9
        ti.linkname = _b2s(link) if link else ""
        ti.uid, ti.gid = uid, gid
        buf = ti.tobuf(tf.PAX_FORMAT, "utf-8", "surrogateescape")
        self.f.write(buf)
        self.written += len(buf)
        self.left = ti.size
        return ti.size

    def write(self, data):
        data = data[:self.left]
        if data:
            self.f.write(data)
            self.left -= len(data)
            self.written += len(data)
        return len(data)

    def end_member(self):
        short = self.left
        if self.left:
            self.f.write(bytes(self.left))
            self.written += self.left
            self.left = 0
        pad = -self.written % 512
        if pad:
            self.f.write(bytes(pad))
            self.written += pad
        return short

    def close(self):
        self.f.write(bytes(1024))
        self.written += 1024
        pad = -self.written % (20 * 512)
        if pad:
            self.f.write(bytes(pad))
            self.written += pad


def compressor(fmt, raw, level=None):
    """A writable file object compressing into ``raw`` for a tar format
    (``raw`` itself for "tar"); closing it leaves ``raw`` open."""
    if fmt in ("tar", "zip"):
        return raw
    if fmt == "tar.gz":
        import gzip
        return gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=level or 6, mtime=0)
    if fmt == "tar.bz2":
        import bz2
        return bz2.BZ2File(raw, "wb", compresslevel=level or 9)
    if fmt == "tar.xz":
        import lzma
        return lzma.LZMAFile(raw, "wb", preset=level if level is not None else 6)
    raise ArcError("unsupported", "no compressor for %s" % fmt)


# ---- the file-system service's side (FS_ARC) ------------------------------------

def _state_dir():
    try:
        from conmux import paths
        return paths.state_dir()
    except (OSError, ValueError, Exception):  # noqa: BLE001 - no cache then
        return None


def _client_arc(cache, chain):
    """The client's opened ``Arc`` of ``chain`` (worker thread; the
    client's requests run one at a time)."""
    a = cache.get(chain)
    if a is not None:
        try:
            ok = a.fresh()
        except OSError:
            ok = False
        if ok:
            cache.move_to_end(chain)
            return a, "open"
        cache.pop(chain, None)
        a.close()
    a = Arc(chain, _state_dir())
    cache[chain] = a
    while len(cache) > CLIENT_ARCS:
        _k, old = cache.popitem(last=False)
        old.close()
    return a, a.how[-1][0]


def _fs_error(e):
    from conmux import fs
    e = damaged(e)
    if isinstance(e, ArcError):
        return fs.FsError(e.code, e.message)
    return e


def _job_open(cache, chain, inner, sort, lflags, mask):
    try:
        t0 = time.monotonic()
        a, how = _client_arc(cache, chain)
        idx = a.index
        s = idx.listing(inner, sort, lflags, mask)
        info = idx.summary()
        info["index"] = how
        info["index_ms"] = round(a.how[-1][1], 3)
        info["ms"] = round((time.monotonic() - t0) * 1000, 3)
        return s, info
    except Exception as e:  # noqa: BLE001
        raise _fs_error(e) from None


def _job_read(cache, chain, member, offset, length):
    try:
        return _client_arc(cache, chain)[0].read(member, offset, length)
    except Exception as e:  # noqa: BLE001
        raise _fs_error(e) from None


def _job_stat(cache, chain, member):
    try:
        return _client_arc(cache, chain)[0].stat(member)
    except Exception as e:  # noqa: BLE001
        raise _fs_error(e) from None


def start(svc, fc, r):
    """FS_ARC on the loop thread: queue the work for the pool (the service
    answers in request order like every FS request)."""
    from conmux import fs
    cache = getattr(fc, "arc_cache", None)
    if cache is None:
        cache = fc.arc_cache = collections.OrderedDict()
    op, p = r.op, r.params
    if op == proto.AR_OPEN:
        if len(fc.listings) >= fs.MAX_LISTINGS:
            raise fs.FsError("too-many", "at most %d listings per client" % fs.MAX_LISTINGS)
        sort, lflags, mask, chain, inner = p
        svc._submit(fc, r, _job_open, (cache, chain, inner, sort, lflags, mask),
                    lambda fc, r, res: _opened(svc, fc, r, res))
    elif op == proto.AR_READ:
        offset, length, chain, member = p
        svc._submit(fc, r, _job_read, (cache, chain, member, offset, length), svc._read_done)
    else:
        chain, member = p
        svc._submit(fc, r, _job_stat, (cache, chain, member), lambda fc, r, res: svc._ok(r, res))


def _opened(svc, fc, r, res):
    from conmux import fs
    s, info = res
    sort, lflags, mask, chain, _inner = r.params
    L = fs.Listing()
    L.id = fc.next_lid
    fc.next_lid += 1
    L.fc = fc
    L.path = chain[0]
    L.dfd = -1
    L.names, L.offs, L.types, L.flags, L.n = s.names, s.offs, s.types, s.flags, s.n
    L.sizes, L.mtimes, L.modes = s.sizes, s.mtimes, s.modes
    L.statted = s.n
    L.order = s.order
    L.version = 1
    L.sort, L.lflags, L.mask = sort, lflags, mask
    L.state = proto.LS_DONE
    L.job = 0
    L.next_lo = s.n
    L.closed = False
    L.sort_gen = 0
    L.reorder = False
    L.gone = 0
    fc.listings[L.id] = L
    out = dict(info)
    out.update({"listing": L.id, "version": L.version, "total": len(L.order), "nraw": L.n,
                "statted": L.n, "state": L.state})
    svc._ok(r, out)

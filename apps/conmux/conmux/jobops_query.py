"""Read-only jobs of the file manager's extras (F7): ``find`` (F7.1), ``du``
(F7.4), ``verify`` (F7.5) and ``compare`` (F7.2). They walk incrementally
like the host's own jobs (a bounded piece of work per step, so pause and
cancel act between steps and a deep tree costs memory by depth only), keep
result rows (``conmux.jobops``) and write no journal.

``find`` JR_START ``{op: "find", sources: [dir], options: {masks, text,
regex, icase, encoding, depth, dirs, binary, max_results}}``. ``masks`` is
a Far-style mask (``*.txt,*.log|*~``, case-insensitive), ``text`` a string or,
with ``regex``, a regular expression searched line by line in the files that
match (decoded with ``encoding``; files with a NUL in the first block are
skipped unless the encoding is UTF-16/32 or ``binary`` is true). Rows
``[path, kind, size, mtime_ns, line, snippet]`` (``kind`` ``f`` / ``d`` /
``l``; ``line`` and ``snippet`` only for a content hit). A regular
expression that backtracks catastrophically holds the host (``re`` cannot be
interrupted): lines are cut at 16 KiB for regular expressions to limit it.

``du`` ``{sources: [dir or file], options: {fresh, one_fs}}``: rows
``[path, bytes, disk, files, dirs, errors]`` as each source is done (apparent
size and ``st_blocks * 512``; every hard link counts). Per directory the
host caches ``(mtime_ns, ino, dev)`` with the sizes of its own files and its
sub-directory names; a directory whose mtime is unchanged is not read again
(a file that changed in place does not change its directory's mtime: ``fresh``
asks for a full read).

``verify`` ``{sources: [checksum file], options: {algo}}``: the lines of a
``sha256sum`` / ``md5sum`` file (also the ``*`` binary mark and the escaped
names of GNU tools), paths relative to the file's directory; rows ``[path,
status, detail]`` with status ``ok``, ``mismatch``, ``missing``, ``error``.

``compare`` ``{sources: [left dir, right dir], options: {recursive, by,
content, tolerance}}``: rows ``[rel, status, left_size, right_size]``,
status ``only-left``, ``only-right``, ``newer-left``, ``newer-right``,
``size``, ``content``, ``type``; only differences are listed. Content is
compared block by block (no hashing: the first difference ends it).
"""
import codecs
import errno
import os
import re
import stat

from conmux import jobops


def _hashlib():
    """hashlib on first use: it loads OpenSSL (about 3.5 MB of RSS), which an
    idle job host does not need (F8.2)."""
    import hashlib
    return hashlib


#: the job host module (``register`` sets it: it may be ``__main__``)
H = None

#: longest line searched with a regular expression
REGEX_LINE = 16 << 10
#: longest line kept whole when searching text
MAX_LINE = 1 << 20
#: directories the du cache keeps
DU_CACHE_MAX = 100000
_KIND = {stat.S_IFDIR: "d", stat.S_IFLNK: "l"}


def _kind(mode):
    return _KIND.get(stat.S_IFMT(mode), "f")


def _common(opts):
    """The options every job takes (limit, nice, unattended, max_results)."""
    H._opt_int(opts, "limit", 0, 0, 1 << 62)
    if opts.get("unattended", "wait") not in H.UNATTENDED:
        raise H.JobError("bad-args", "unattended must be one of %s" % ", ".join(H.UNATTENDED))
    if opts.get("nice") not in H.NICE:
        raise H.JobError("bad-args", "nice must be idle, low or normal")
    H._opt_int(opts, "max_results", jobops.DEFAULT_ROWS, 1, jobops.MAX_ROWS)


def _opts(spec):
    opts = spec.get("options") or {}
    if not isinstance(opts, dict):
        raise H.JobError("bad-args", "options must be an object")
    _common(opts)
    return opts


def _sources(spec, minimum=1, maximum=100000):
    srcs = spec.get("sources") or []
    if not isinstance(srcs, list) or not minimum <= len(srcs) <= maximum:
        raise H.JobError("bad-args", "sources must be a list of %d to %d paths"
                         % (minimum, maximum))
    return [H._check_path(s, "source") for s in srcs]


def _bool(opts, key, default=False):
    v = opts.get(key, default)
    if not isinstance(v, bool):
        raise H.JobError("bad-args", "option %s must be true or false" % key)
    return v


# ---- find ------------------------------------------------------------------------------

def parse_find(host, spec):
    opts = _opts(spec)
    srcs = _sources(spec)
    masks = opts.get("masks", "*")
    if not isinstance(masks, str) or len(masks) > 4096:
        raise H.JobError("bad-args", "masks must be a string")
    text = opts.get("text")
    if text is not None and (not isinstance(text, str) or "\0" in text or len(text) > 4096):
        raise H.JobError("bad-args", "text must be a string without NUL")
    enc = opts.get("encoding", "utf-8")
    try:
        codecs.lookup(enc)
    except (LookupError, TypeError):
        raise H.JobError("bad-args", "unknown encoding %r" % (enc,))
    if text and opts.get("regex"):
        try:
            re.compile(text)
        except re.error as e:
            raise H.JobError("bad-args", "bad regular expression: %s" % e)
    H._opt_int(opts, "depth", 0, 0, 1000)      # 1: the folder itself, 2: one level below ...
    for k in ("regex", "icase", "dirs", "binary", "text_icase"):
        _bool(opts, k, False)
    return {"op": "find", "sources": srcs, "target": None, "options": opts}


def _matcher(opts):
    """``(rx, utf16)``: the line matcher of the content search (None without
    text)."""
    text = opts.get("text")
    if not text:
        return None
    flags = re.IGNORECASE if opts.get("text_icase", opts.get("icase", True)) else 0
    pat = text if opts.get("regex") else re.escape(text)
    return re.compile(pat, flags)


def _scan_text(host, job, sfd, rx, enc, skip_binary):
    """Search one open file; returns ``(line, snippet)`` or None. A
    generator (``yield`` between blocks)."""
    dec = codecs.getincrementaldecoder(enc)(errors="replace")
    wide = enc.lower().replace("-", "").replace("_", "").startswith(("utf16", "utf32", "ucs"))
    cap = REGEX_LINE if job.opts.get("regex") else MAX_LINE
    mv = host._hbuf()
    off = 0
    carry = ""
    lineno = 1
    first = True
    while True:
        k = os.preadv(sfd, [mv], off)
        if not k:
            break
        chunk = bytes(mv[:k])
        if first and skip_binary and not wide and b"\0" in chunk:
            return None
        first = False
        off += k
        job.account(k)
        data = carry + dec.decode(chunk)
        lines = data.split("\n")
        carry = lines.pop()
        if len(carry) > cap:
            lines.append(carry)
            carry = ""
        for ln in lines:
            if rx.search(ln[:cap]):
                return lineno, ln.strip()[:200]
            lineno += 1
        yield
    tail = carry + dec.decode(b"", final=True)
    if tail and rx.search(tail[:cap]):
        return lineno, tail.strip()[:200]
    return None


def run_find(host, job):
    o = job.opts
    match = jobops.compile_mask(o.get("masks", "*") or "*")
    rx = _matcher(o)
    enc = o.get("encoding", "utf-8")
    skip_binary = not o.get("binary")
    depth = o.get("depth", 0)
    want_dirs = o.get("dirs", rx is None)
    job.max_rows = o.get("max_results", jobops.DEFAULT_ROWS)
    job.state = "running"
    for idx, src in enumerate(job.sources):
        try:
            st = os.lstat(src)
            if not stat.S_ISDIR(st.st_mode):
                raise H.JobError("not-dir", "%s is not a directory" % H._fs(src))
        except (OSError, H.JobError) as exc:
            job.file_error(idx, b"", exc)
            continue
        try:
            w = H.Walk(None, src, st)
        except OSError as exc:
            job.file_error(idx, b"", exc)
            continue
        n = 0
        try:
            while True:
                try:
                    ev = w.next()
                except OSError as exc:
                    job.file_error(idx, b"", exc)
                    break
                if ev is None:
                    break
                kind = ev[0]
                if kind == H.ENTER:
                    _, lv, rel, est = ev
                    if rel:
                        if want_dirs and match(os.fsdecode(os.path.basename(rel))):
                            _row(job, src, rel, est)
                        if depth and rel.count(b"/") + 1 >= depth:
                            w.skip()                # its entries would be deeper than ``depth``
                elif kind == H.ENTRY:
                    _, lv, name, rel, est = ev
                    job.files += 1
                    job.current = rel
                    if not match(name):
                        pass
                    elif rx is None:
                        _row(job, src, rel, est)
                    elif stat.S_ISREG(est.st_mode):
                        hit = None
                        try:
                            sfd, _fst = host._open_src(lv.ref, name, est)
                        except (OSError, H.JobError) as exc:
                            job.file_error(idx, rel, exc)
                            sfd = None
                        if sfd is not None:
                            try:
                                hit = yield from _scan_text(host, job, sfd, rx, enc, skip_binary)
                            except OSError as exc:
                                job.file_error(idx, rel, exc)
                            finally:
                                os.close(sfd)
                        if hit is not None:
                            _row(job, src, rel, est, hit)
                elif kind == H.ERROR:
                    job.file_error(idx, ev[3], ev[4])
                n += 1
                if n % H.WALK_STEP == 0:
                    job.dirty = True
                    yield
        finally:
            w.close()


def _row(job, src, rel, st, hit=None):
    row = [H._fs(H._join(src, rel)), _kind(st.st_mode), st.st_size, st.st_mtime_ns]
    if hit is not None:
        row += [hit[0], hit[1]]
    job.add_row(row)


# ---- du --------------------------------------------------------------------------------

def parse_du(host, spec):
    opts = _opts(spec)
    srcs = _sources(spec)
    for k in ("fresh", "one_fs"):
        _bool(opts, k, False)
    return {"op": "du", "sources": srcs, "target": None, "options": opts}


class _Frame(object):
    __slots__ = ("path", "st", "it", "subdirs", "pos", "own_b", "own_d", "own_f", "tot_b",
                 "tot_d", "tot_f", "tot_dirs", "errors", "cached")


def _du_cache(host):
    c = getattr(host, "du_cache", None)
    if c is None:
        c = host.du_cache = {}
    return c


def _du_frame(host, job, path, st, fresh):
    f = _Frame()
    f.path, f.st = path, st
    f.tot_b = f.tot_d = f.tot_f = f.tot_dirs = f.errors = 0
    f.pos = 0
    f.it = None
    f.subdirs = []
    f.cached = False
    c = None if fresh else _du_cache(host).get(path)
    if c is not None and c[0] == st.st_mtime_ns and c[1] == st.st_ino and c[2] == st.st_dev:
        f.own_b, f.own_d, f.own_f, f.subdirs = c[3], c[4], c[5], list(c[6])
        f.cached = True
        return f
    f.own_b = f.own_d = f.own_f = 0
    try:
        f.it = os.scandir(path)
    except OSError as exc:
        f.errors += 1
        job.file_error(0, path, exc)
        f.it = iter(())
    return f


def _du_finish(host, f):
    """The frame's own part is final: remember it."""
    if f.cached or f.errors:
        return
    cache = _du_cache(host)
    if len(cache) >= DU_CACHE_MAX:
        for k in list(cache)[:DU_CACHE_MAX // 2]:
            del cache[k]
    cache[f.path] = (f.st.st_mtime_ns, f.st.st_ino, f.st.st_dev, f.own_b, f.own_d, f.own_f,
                     tuple(f.subdirs))


def run_du(host, job):
    fresh = bool(job.opts.get("fresh"))
    one_fs = bool(job.opts.get("one_fs"))
    job.max_rows = job.opts.get("max_results", jobops.DEFAULT_ROWS)
    job.state = "running"
    n = 0
    for idx, src in enumerate(job.sources):
        job.current = src
        try:
            st = os.lstat(src)
        except OSError as exc:
            job.file_error(idx, b"", exc)
            job.add_row([H._fs(src), 0, 0, 0, 0, 1])
            continue
        if not stat.S_ISDIR(st.st_mode):
            job.files += 1
            job.add_row([H._fs(src), st.st_size, st.st_blocks * 512, 1, 0, 0])
            continue
        root = _du_frame(host, job, src, st, fresh)
        stack = [root]
        errors = 0
        while stack:
            f = stack[-1]
            if f.it is not None:
                # up to WALK_STEP entries of this directory per step
                for _ in range(H.WALK_STEP):
                    try:
                        e = next(f.it, None)
                    except OSError as exc:
                        f.errors += 1
                        job.file_error(idx, f.path, exc)
                        e = None
                    if e is None:
                        close = getattr(f.it, "close", None)
                        if close is not None:
                            close()
                        f.it = None
                        break
                    try:
                        es = e.stat(follow_symlinks=False)
                    except OSError as exc:
                        if exc.errno != errno.ENOENT:
                            f.errors += 1
                            job.file_error(idx, H._join(f.path, os.fsencode(e.name)), exc)
                        continue
                    job.files += 1
                    if stat.S_ISDIR(es.st_mode):
                        if not (one_fs and es.st_dev != root.st.st_dev):
                            f.subdirs.append(os.fsencode(e.name))
                    else:
                        f.own_b += es.st_size
                        f.own_d += es.st_blocks * 512
                        f.own_f += 1
                job.dirty = True
                if f.it is not None:
                    yield
                    continue
                _du_finish(host, f)
            if f.pos < len(f.subdirs):
                p = H._join(f.path, f.subdirs[f.pos])
                f.pos += 1
                try:
                    cst = os.lstat(p)
                except OSError as exc:
                    if exc.errno != errno.ENOENT:
                        f.errors += 1
                        job.file_error(idx, p, exc)
                    continue
                if stat.S_ISDIR(cst.st_mode):
                    stack.append(_du_frame(host, job, p, cst, fresh))
                    job.current = p
                n += 1
                if n % H.WALK_STEP == 0:
                    job.dirty = True
                    yield
                continue
            stack.pop()
            f.tot_b += f.own_b
            f.tot_d += f.own_d
            f.tot_f += f.own_f
            errors += f.errors
            if stack:
                parent = stack[-1]
                parent.tot_b += f.tot_b
                parent.tot_d += f.tot_d
                parent.tot_f += f.tot_f
                parent.tot_dirs += 1 + f.tot_dirs
        job.add_row([H._fs(src), root.tot_b, root.tot_d, root.tot_f, root.tot_dirs, errors])


# ---- verify ----------------------------------------------------------------------------

_HEXLEN = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
_HEX = re.compile(r"^[0-9a-fA-F]+$")


def parse_verify(host, spec):
    opts = _opts(spec)
    srcs = _sources(spec, 1, 1)
    algo = opts.get("algo")
    if algo is not None and algo not in ("md5", "sha1", "sha256", "sha512"):
        raise H.JobError("bad-args", "algo must be md5, sha1, sha256 or sha512")
    return {"op": "verify", "sources": srcs, "target": None, "options": opts}


def parse_checksum_line(line):
    """``(digest, path_str)`` of one line of a checksum file, or None for a
    blank line, a comment or something else. Understands ``digest  name``,
    ``digest *name`` and the GNU form with a leading backslash (``\\\\`` and
    ``\\n`` escapes in the name); the BSD form ``SHA256 (name) = digest``."""
    line = line.rstrip("\r\n")
    if not line or line.startswith("#"):
        return None
    m = re.match(r"^(MD5|SHA1|SHA256|SHA512) \((.*)\) = ([0-9a-fA-F]+)$", line)
    if m:
        return m.group(3).lower(), m.group(2)
    escaped = line.startswith("\\")
    if escaped:
        line = line[1:]
    sp = line.find(" ")
    if sp <= 0:
        return None
    digest, rest = line[:sp], line[sp + 1:]
    if not _HEX.match(digest) or len(digest) not in _HEXLEN:
        return None
    if rest[:1] in (" ", "*"):
        rest = rest[1:]
    else:
        return None
    if escaped:
        out = []
        i = 0
        while i < len(rest):
            c = rest[i]
            if c == "\\" and i + 1 < len(rest) and rest[i + 1] in ("\\", "n"):
                out.append("\\" if rest[i + 1] == "\\" else "\n")
                i += 2
            else:
                out.append(c)
                i += 1
        rest = "".join(out)
    if not rest or "\0" in rest:
        return None
    return digest.lower(), rest


def run_verify(host, job):
    path = job.sources[0]
    base = os.path.dirname(path) or b"/"
    forced = job.opts.get("algo")
    job.state = "scanning"
    entries = []
    try:
        with open(path, "rb") as f:
            raw = f.read(64 << 20)
    except OSError as exc:
        raise H.JobError("failed", "cannot read %s: %s" % (H._fs(path), exc.strerror))
    for line in raw.decode("utf-8", "surrogateescape").split("\n"):
        r = parse_checksum_line(line)
        if r is not None:
            entries.append(r)
        if len(entries) >= 1000000:
            break
    job.files_total = len(entries)
    sizes = []
    for i, (_d, rel) in enumerate(entries):
        p = os.path.join(base, os.fsencode(rel))
        try:
            sizes.append(os.stat(p).st_size)
        except OSError:
            sizes.append(0)
        if i % H.WALK_STEP == H.WALK_STEP - 1:
            yield
    job.bytes_total = sum(sizes)
    job.max_rows = job.opts.get("max_results", jobops.DEFAULT_ROWS)
    job.state = "running"
    job.state_changed = True
    bad = {"mismatch": 0, "missing": 0, "error": 0}
    for (digest, rel), size in zip(entries, sizes):
        p = os.path.join(base, os.fsencode(rel))
        job.current = os.fsencode(rel)
        algo = forced or _HEXLEN[len(digest)]
        if forced and len(digest) != _hashlib().new(forced).digest_size * 2:
            status, detail = "error", "the digest has the wrong length for %s" % forced
        else:
            status, detail = yield from _hash_check(host, job, p, algo, digest)
        job.file_done()
        if status != "ok":
            bad[status] += 1
            job.errors += 1
        job.add_row([H._fs(p), status, detail])
    job.message = "; ".join("%d %s" % (n, k) for k, n in bad.items() if n)


def _hash_check(host, job, path, algo, digest):
    try:
        fd = os.open(path, os.O_RDONLY | H._O_CLOEXEC | H._O_NONBLOCK | H._O_NOCTTY)
    except FileNotFoundError:
        return "missing", "no such file"
    except OSError as exc:
        return "error", exc.strerror or "cannot open"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "error", "not a regular file"
        h = _hashlib().new(algo)
        mv = host._hbuf()
        off = 0
        while True:
            k = os.preadv(fd, [mv], off)
            if not k:
                break
            h.update(mv[:k])
            off += k
            job.account(k)
            if k == H.BUF:
                yield
        got = h.hexdigest()
    except OSError as exc:
        return "error", exc.strerror or "read error"
    finally:
        os.close(fd)
    if got == digest:
        return "ok", ""
    return "mismatch", got


# ---- compare ---------------------------------------------------------------------------

def parse_compare(host, spec):
    opts = _opts(spec)
    srcs = _sources(spec, 2, 2)
    for k in ("recursive", "content"):
        _bool(opts, k, False)
    by = opts.get("by", ["size", "time"])
    if not isinstance(by, list) or not all(b in ("size", "time") for b in by):
        raise H.JobError("bad-args", "by must be a list of size and time")
    tol = opts.get("tolerance", 2)
    if type(tol) is not int or not 0 <= tol <= 86400:
        raise H.JobError("bad-args", "tolerance must be whole seconds, 0 to 86400")
    return {"op": "compare", "sources": srcs, "target": None, "options": opts}


def _listdir(path):
    out = {}
    with os.scandir(path) as it:
        for e in it:
            try:
                out[e.name] = e.stat(follow_symlinks=False)
            except OSError:
                continue
    return out


def _same_content(job, a, b):
    """Block by block; a generator returning True when the files are equal."""
    try:
        fa = os.open(a, os.O_RDONLY | H._O_CLOEXEC | H._O_NOFOLLOW)
    except OSError:
        return None
    try:
        try:
            fb = os.open(b, os.O_RDONLY | H._O_CLOEXEC | H._O_NOFOLLOW)
        except OSError:
            return None
        try:
            off = 0
            n = 1 << 20
            while True:
                x = os.pread(fa, n, off)
                y = os.pread(fb, n, off)
                if x != y:
                    return False
                if not x:
                    return True
                off += len(x)
                job.account(len(x))
                yield
        finally:
            os.close(fb)
    finally:
        os.close(fa)


def run_compare(host, job):
    o = job.opts
    by = o.get("by", ["size", "time"])
    tol = o.get("tolerance", 2) * 10 ** 9
    content = bool(o.get("content"))
    recursive = bool(o.get("recursive"))
    left, right = job.sources
    job.max_rows = o.get("max_results", jobops.DEFAULT_ROWS)
    job.state = "running"
    todo = [b""]
    n = 0
    while todo:
        rel = todo.pop()
        lp, rp = H._join(left, rel), H._join(right, rel)
        try:
            ls = _listdir(lp)
        except OSError as exc:
            job.file_error(0, rel, exc)
            ls = {}
        try:
            rs = _listdir(rp)
        except OSError as exc:
            job.file_error(1, rel, exc)
            rs = {}
        job.current = rel
        for name in sorted(set(ls) | set(rs)):
            relname = H._join(rel, os.fsencode(name))
            a, b = ls.get(name), rs.get(name)
            job.files += 1
            n += 1
            if a is None:
                job.add_row([H._fs(relname), "only-right", None, b.st_size])
            elif b is None:
                job.add_row([H._fs(relname), "only-left", a.st_size, None])
            elif stat.S_ISDIR(a.st_mode) and stat.S_ISDIR(b.st_mode):
                if recursive:
                    todo.append(relname)
            elif stat.S_IFMT(a.st_mode) != stat.S_IFMT(b.st_mode):
                job.add_row([H._fs(relname), "type", a.st_size, b.st_size])
            elif stat.S_ISREG(a.st_mode):
                status = None
                if "size" in by and a.st_size != b.st_size:
                    status = "size"
                elif "time" in by and abs(a.st_mtime_ns - b.st_mtime_ns) > tol:
                    status = "newer-left" if a.st_mtime_ns > b.st_mtime_ns else "newer-right"
                if status is None and content and a.st_size == b.st_size:
                    same = yield from _same_content(job, H._join(lp, os.fsencode(name)),
                                                    H._join(rp, os.fsencode(name)))
                    if same is False:
                        status = "content"
                if status is not None:
                    job.add_row([H._fs(relname), status, a.st_size, b.st_size])
            if n % H.WALK_STEP == 0:
                job.dirty = True
                yield
        job.dirty = True
        yield


def register(host_module):
    """Called by ``jobhost`` with itself: the ops are added to the registry."""
    global H
    H = host_module
    jobops.register("find", parse_find, run_find, journal=False, rows=True)
    jobops.register("du", parse_du, run_du, journal=False, rows=True)
    jobops.register("verify", parse_verify, run_verify, journal=False, rows=True)
    jobops.register("compare", parse_compare, run_compare, journal=False, rows=True)

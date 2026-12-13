"""Jobs of the file manager's extras that change names and times (F7):
``rename`` (F7.3, multi-rename) and ``utime`` (F7.7, the attributes dialog).

``rename`` JR_START ``{op: "rename", sources: [old path], options: {names:
[new path]}}``: the two lists have the same length; each new path is
absolute. Nothing is replaced: a target that exists (and is not itself one
of the sources of this job) refuses the whole job at the start with
``exists``; two equal targets, two equal sources and a source that is its
own target are ``bad-args``. At run time every rename is done with
``renameat2(RENAME_NOREPLACE)`` where the kernel has it (else a check and a
rename), so a file that appeared meanwhile is an error for that pair, not
lost. A name that another pair of the job frees (``a -> b, b -> a``) waits
until it is free; a cycle is broken by moving one source to a temporary name
beside it (``.conmux-rename-<job>-<n>``) first. Renames are committed in
batches (the directories ``fsync``ed, then the journal records), so a resume
finds a pair either done, or with its source (or its temporary name) still
there, or with its target there and the source gone (done, unrecorded).
Files are renamed with ``os.rename``: a target on another file system is an
error (``EXDEV``) for that pair.

``utime`` ``{op: "utime", sources: [path], options: {atime_ns, mtime_ns,
recursive}}``: sets the times (``null`` keeps one); symbolic links are
changed themselves, never followed; repeating it is harmless, so there is no
journal.
"""
import errno
import os
import stat

from conmux import jobops
from conmux import journal

#: the job host module (``register`` sets it: it may be ``__main__``)
H = None

RENAME_NOREPLACE = 1
_AT_FDCWD = -100
_NS_MAX = 1 << 62
BATCH = 256


def _renameat2(old, new):
    """Rename without replacing; OSError(EEXIST) when ``new`` is there.
    Falls back to a check and ``os.rename`` where ``renameat2`` is not."""
    lib = H._libc()
    fn = getattr(lib, "renameat2", None) if lib else None
    if fn is not None:
        import ctypes
        r = fn(_AT_FDCWD, ctypes.c_char_p(old), _AT_FDCWD, ctypes.c_char_p(new),
               ctypes.c_uint(RENAME_NOREPLACE))
        if r == 0:
            return
        e = ctypes.get_errno()
        if e not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(e, os.strerror(e))
    try:
        os.lstat(new)
    except FileNotFoundError:
        os.rename(old, new)
        return
    raise FileExistsError(errno.EEXIST, "File exists")


# ---- rename ----------------------------------------------------------------------------

def parse_rename(host, spec):
    opts = spec.get("options") or {}
    if not isinstance(opts, dict):
        raise H.JobError("bad-args", "options must be an object")
    H._opt_int(opts, "limit", 0, 0, 1 << 62)
    srcs = spec.get("sources") or []
    names = opts.get("names")
    if (not isinstance(srcs, list) or not srcs or len(srcs) > 100000
            or not isinstance(names, list) or len(names) != len(srcs)):
        raise H.JobError("bad-args", "rename needs sources and options.names of the same length")
    srcs = [H._check_path(s, "source") for s in srcs]
    dsts = [H._check_path(d, "new name") for d in names]
    if len(set(srcs)) != len(srcs):
        raise H.JobError("bad-args", "a source is listed twice")
    if len(set(dsts)) != len(dsts):
        raise H.JobError("bad-args", "two files would get the same name")
    for s, d in zip(srcs, dsts):
        if s == d:
            raise H.JobError("bad-args", "%s keeps its name" % H._fs(s))
        if d == b"/" or s == b"/":
            raise H.JobError("bad-args", "refusing to rename /")
    sset = set(srcs)
    for d in dsts:
        if d in sset:
            continue
        try:
            os.lstat(d)
        except FileNotFoundError:
            continue
        except OSError:
            continue
        raise H.JobError("exists", "%s exists" % H._fs(d))
    opts = dict(opts)
    opts["names"] = [H._fs(d) for d in dsts]
    return {"op": "rename", "sources": srcs, "target": None, "options": opts}


def _fsync_dir(path):
    try:
        fd = os.open(path or b"/", os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def run_rename(host, job):
    srcs = list(job.sources)
    dsts = [os.fsencode(n) for n in job.opts["names"]]
    n = len(srcs)
    job.files_total = n
    job.state = "running"
    jr = job.journal
    cur = list(srcs)                    # where each file is now (a temporary name after a cycle)
    pending = set()
    for i in range(n):
        if job.resume is not None and job.resume.has(i, b""):
            job.file_done()
            continue
        pending.add(i)
    held = {}                           # source path -> index, of the pending pairs
    for i in pending:
        held[cur[i]] = i
    batch = []                          # (index, dir) renamed, not yet journaled
    dirs = set()

    def commit():
        for d in dirs:
            _fsync_dir(d)
        for i in batch:
            if jr is not None:
                jr.done(i, b"", journal.K_MOVED)
        if jr is not None:
            jr.sync()
        del batch[:]
        dirs.clear()
    steps = 0
    while pending:
        moved = False
        for i in sorted(pending):
            d = dsts[i]
            if d in held and held[d] != i:
                continue                # waits for the file that has this name now
            job.current = cur[i]
            try:
                try:
                    _renameat2(cur[i], d)
                except FileNotFoundError:
                    # resumed: done but not recorded, or the source is gone
                    if job.resumed and os.path.lexists(d):
                        pass
                    else:
                        raise
                job.file_done()
                batch.append(i)
                dirs.add(os.path.dirname(d))
                dirs.add(os.path.dirname(cur[i]))
            except OSError as exc:
                job.file_error(i, b"", exc)
            pending.discard(i)
            held.pop(cur[i], None)
            moved = True
            steps += 1
            if len(batch) >= BATCH:
                commit()
                yield
            elif steps % H.WALK_STEP == 0:
                job.dirty = True
                yield
        if not moved and pending:
            # every pending name waits for another: a cycle. Move one source aside.
            i = min(pending)
            tmp = H._join(os.path.dirname(cur[i]), b".conmux-rename-%s-%d" % (
                job.id.encode("ascii", "replace"), i))
            if job.resumed and os.path.lexists(tmp) and not os.path.lexists(cur[i]):
                pass
            else:
                try:
                    os.rename(cur[i], tmp)
                except OSError as exc:
                    job.file_error(i, b"", exc)
                    pending.discard(i)
                    held.pop(cur[i], None)
                    continue
            held.pop(cur[i], None)
            cur[i] = tmp
            held[tmp] = i
    commit()
    yield


# ---- utime -----------------------------------------------------------------------------

def parse_utime(host, spec):
    opts = spec.get("options") or {}
    if not isinstance(opts, dict):
        raise H.JobError("bad-args", "options must be an object")
    for k in ("atime_ns", "mtime_ns"):
        v = opts.get(k)
        if v is not None and (type(v) is not int or not -_NS_MAX <= v <= _NS_MAX):
            raise H.JobError("bad-args", "%s must be an integer" % k)
    if opts.get("atime_ns") is None and opts.get("mtime_ns") is None:
        raise H.JobError("bad-args", "utime needs atime_ns or mtime_ns")
    if not isinstance(opts.get("recursive", False), bool):
        raise H.JobError("bad-args", "recursive must be true or false")
    H._opt_int(opts, "limit", 0, 0, 1 << 62)
    srcs = spec.get("sources") or []
    if not isinstance(srcs, list) or not srcs or len(srcs) > 100000:
        raise H.JobError("bad-args", "sources must be a list of paths")
    return {"op": "utime", "sources": [H._check_path(s, "source") for s in srcs],
            "target": None, "options": opts}


def _touch(job, idx, rel, dfd, name, st):
    a = job.opts.get("atime_ns")
    m = job.opts.get("mtime_ns")
    try:
        os.utime(name, ns=(st.st_atime_ns if a is None else a,
                           st.st_mtime_ns if m is None else m),
                 dir_fd=dfd, follow_symlinks=False)
        job.file_done()
    except NotImplementedError:
        job.skipped += 1
    except OSError as exc:
        job.file_error(idx, rel, exc)


def run_utime(host, job):
    rec = bool(job.opts.get("recursive"))
    job.files_total = len(job.sources)
    job.state = "running"
    for idx, src in enumerate(job.sources):
        try:
            st = os.lstat(src)
        except OSError as exc:
            job.file_error(idx, b"", exc)
            continue
        if rec and stat.S_ISDIR(st.st_mode):
            pfd = os.open(os.path.dirname(src) or b"/", os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC)
            try:
                w = H.Walk(pfd, os.path.basename(src), st, one_fs=True)
                n = 0
                try:
                    while True:
                        ev = w.next()
                        if ev is None:
                            break
                        if ev[0] == H.ENTRY:
                            _, lv, nm, rel, est = ev
                            _touch(job, idx, rel, lv.ref.fd, nm, est)
                        elif ev[0] == H.LEAVE:
                            _, lv, rel, est = ev
                            # the directory's own times last: its entries were touched first
                            _touch_fd(job, idx, rel, lv.ref.fd, est)
                        elif ev[0] == H.ERROR:
                            job.file_error(idx, ev[3], ev[4])
                        n += 1
                        if n % H.WALK_STEP == 0:
                            job.dirty = True
                            yield
                finally:
                    w.close()
            finally:
                os.close(pfd)
        else:
            _touch(job, idx, b"", None, src, st)
        job.dirty = True
        yield


def _touch_fd(job, idx, rel, fd, st):
    a = job.opts.get("atime_ns")
    m = job.opts.get("mtime_ns")
    try:
        os.utime(fd, ns=(st.st_atime_ns if a is None else a, st.st_mtime_ns if m is None else m))
        job.file_done()
    except OSError as exc:
        job.file_error(idx, rel, exc)


def register(host_module):
    """Called by ``jobhost`` with itself: the ops are added to the registry."""
    global H
    H = host_module
    jobops.register("rename", parse_rename, run_rename, journal=True)
    jobops.register("utime", parse_utime, run_utime, journal=False)

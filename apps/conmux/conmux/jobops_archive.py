"""Archive jobs of the job host (F5.2): extract, pack, add to a zip, delete
from a zip; journaled like copy jobs, with the same pause, cancel,
questions and unattended policy (``conmux.jobhost``, which imports this
module when such a job starts: an idle host does not load it).

Ops (``spec["op"]``, see ``apps/conmux/docs/protocol.md`` "Jobs"):

    extract     sources: archive files; target: an existing directory;
                options: chain (nested members, one source), base (the
                folder inside the archive the members are relative to),
                members (selected paths below base; all when empty),
                max_member / max_total / max_count / max_ratio, overwrite
    pack        sources: files and folders; target: the archive to make
                (must not exist); options: format (else from the name)
    zip-add     sources: files and folders; target: an existing zip;
                options: dir (folder inside the zip), overwrite
    zip-delete  sources: [the zip]; options: members (paths inside it)

Extraction is safe by construction: every member's path is normalised
(empty and ``.`` components dropped; a ``..`` component refuses the member;
a leading ``/`` is dropped and reported), then resolved below the target
one component at a time through directory descriptors opened with
``O_NOFOLLOW | O_DIRECTORY`` relative to their parent: a member that would
be written through a symbolic link (one that was there, or one the same
archive made earlier) or through a file is refused and reported. Files are
written to ``<name>.conmux-part`` (``O_NOFOLLOW``) and renamed when
complete and synced (the copy engine's batch); symbolic links are created
as links and never followed; hard links only to a file this job extracted;
devices, FIFOs and sockets are never created; modes are masked to 0777
and the umask (no setuid, setgid or sticky bit); nothing is chowned.

Bomb limits: a member over ``max_member`` or the total over ``max_total``
(declared sizes before writing, actual bytes while writing), more than
``max_count`` members, or a member whose decoded size passes
``max_ratio`` times its compressed size (checked once ``RATIO_FROM`` bytes
are written) raise a question "limit" (extract / skip / cancel; the
compression ratio is in it); while nobody is attached the job's
unattended policy answers (anything but ``wait`` skips). Answered
"extract", the member is extracted later from a stream of its own.

Resume: a killed extract resumes member by member (the journal's done
set; a member whose part was being written is extracted again from its
start; compressed streams are decoded again from their start, which the
job says). Pack and the zip rewrites restart their archive from the start
(a compressed stream cannot continue where it stopped) and say so.

External tools (``7z``, ``unrar``) extract into a fresh directory inside
the target, which is then walked with the same checks and moved; ``zstd``
is a decoder pipe (our own tar reader does the rest).

Standard library only; imports no UI module.
"""
import collections
import errno
import os
import stat
import struct
import sys
import zlib

from conmux import journal

#: the job host's own module (``register`` gets it: the host runs as
#: ``python3 -m conmux.jobhost``, i.e. ``__main__``, and a second copy
#: imported as ``conmux.jobhost`` would have other ``JobError``, ``WAIT``
#: and ``PARKED`` objects)
H = None
#: ``conmux.archives``, imported when an archive job is parsed or runs (an
#: idle host does not load it)
A = None


def _bind(host):
    global H, A
    H = sys.modules[type(host).__module__]
    if A is None:
        from conmux import archives
        A = archives


def register(host_module):
    """Called by ``jobhost`` with itself: the archive ops join the op table
    of ``conmux.jobops`` (journaled: they resume)."""
    global H
    H = host_module
    from conmux import jobops
    for op in OPS:
        jobops.register(op, parse_spec, run, journal=True)

__all__ = ["OPS", "parse_spec", "run", "DEFAULT_LIMITS"]

OPS = ("extract", "pack", "zip-add", "zip-delete")
DEFAULT_LIMITS = {"max_member": 16 << 30, "max_total": 64 << 30, "max_count": 200000,
                  "max_ratio": 200}
#: the ratio of a member is checked once this many bytes of it were written
RATIO_FROM = 16 << 20
#: bytes per read of a member (one step)
CHUNK = 1 << 20
#: directory descriptors kept open while extracting
DIR_CACHE = 64
OVERWRITE = ("ask", "overwrite", "skip", "newer", "rename")
_ZERO = bytes(CHUNK)


def pack_format(name):
    """The archive format of a file name (bytes or str), or None."""
    n = os.fsdecode(name).lower() if isinstance(name, bytes) else name.lower()
    for ext, fmt in ((".tar.gz", "tar.gz"), (".tgz", "tar.gz"), (".tar.bz2", "tar.bz2"),
                     (".tbz2", "tar.bz2"), (".tbz", "tar.bz2"), (".tar.xz", "tar.xz"),
                     (".txz", "tar.xz"), (".tar.zst", "tar.zst"), (".tzst", "tar.zst"),
                     (".tar", "tar"), (".zip", "zip"), (".jar", "zip"), (".7z", "7z")):
        if n.endswith(ext):
            return fmt
    return None


def _strs(v, what, maxn=100000, empty=True):
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > maxn or not all(isinstance(x, str) and "\0" not in x
                                                            for x in v):
        raise H.JobError("bad-args", "%s must be a list of paths" % what)
    if not empty and not v:
        raise H.JobError("bad-args", "%s must not be empty" % what)
    return v


def parse_spec(host, spec):
    """Check an archive job's description (``Host.parse_spec`` hands it
    over); returns the spec the job runs."""
    _bind(host)
    op = spec.get("op")
    opts = spec.get("options") or {}
    if not isinstance(opts, dict):
        raise H.JobError("bad-args", "options must be an object")
    srcs = spec.get("sources") or []
    if not isinstance(srcs, list) or not srcs or len(srcs) > 100000:
        raise H.JobError("bad-args", "sources must be a list of paths")
    srcs = [H._check_path(s, "source") for s in srcs]
    target = spec.get("target")
    H._opt_int(opts, "limit", 0, 0, 1 << 62)
    if opts.get("unattended", "wait") not in H.UNATTENDED:
        raise H.JobError("bad-args", "unattended must be one of %s" % ", ".join(H.UNATTENDED))
    if opts.get("nice") not in H.NICE:
        raise H.JobError("bad-args", "nice must be idle, low or normal")
    if opts.get("overwrite", "ask") not in OVERWRITE:
        raise H.JobError("bad-args", "overwrite must be one of %s" % ", ".join(OVERWRITE))
    if op == "extract":
        target = H._check_path(target, "target")
        try:
            if not stat.S_ISDIR(os.stat(target).st_mode):
                raise H.JobError("not-dir", "%s is not a directory" % os.fsdecode(target))
        except FileNotFoundError:
            raise H.JobError("not-found", "%s does not exist" % os.fsdecode(target)) from None
        chain = _strs(opts.get("chain"), "chain", A.proto.MAX_ARC_LEVELS - 1)
        if chain and len(srcs) != 1:
            raise H.JobError("bad-args", "a chain goes with one source")
        _strs(opts.get("members"), "members")
        if not isinstance(opts.get("base", ""), str):
            raise H.JobError("bad-args", "base must be a path inside the archive")
        for k, d in DEFAULT_LIMITS.items():
            H._opt_int(opts, k, d, 0, 1 << 62)
    elif op == "pack":
        target = H._check_path(target, "target")
        if os.path.lexists(target):
            raise H.JobError("exists", "%s exists" % os.fsdecode(target))
        if not os.path.isdir(os.path.dirname(target) or b"/"):
            raise H.JobError("not-found", "%s does not exist" % os.fsdecode(os.path.dirname(target)))
        fmt = opts.get("format") or pack_format(target)
        if fmt not in A.formats()["pack"]:
            raise H.JobError("unsupported", "packing %s is not offered here (formats: %s)" % (
                fmt or os.fsdecode(os.path.basename(target)), ", ".join(A.formats()["pack"])))
        opts = dict(opts, format=fmt)
    elif op == "zip-add":
        target = H._check_path(target, "target")
        try:
            src = A.open_file(target)
        except A.ArcError as e:
            raise H.JobError(e.code, e.message) from None
        try:
            if A.probe(src, target) != "zip":
                raise H.JobError("not-archive", "%s is not a zip" % os.fsdecode(target))
        finally:
            src.close()
        if not isinstance(opts.get("dir", ""), str):
            raise H.JobError("bad-args", "dir must be a path inside the zip")
    elif op == "zip-delete":
        if len(srcs) != 1:
            raise H.JobError("bad-args", "zip-delete takes one zip")
        _strs(opts.get("members"), "members", empty=False)
        target = None
    else:
        raise H.JobError("bad-args", "unknown archive op %r" % (op,))
    return {"op": op, "sources": srcs, "target": target, "options": opts}


def run(host, job):
    """The job's generator (``Host._run_job``)."""
    _bind(host)
    if job.op == "extract":
        yield from Extract(host, job).run()
    elif job.op == "pack":
        yield from Pack(host, job).run()
    else:
        yield from ZipRewrite(host, job).run()


# ---- waiting for a tool without polling ---------------------------------------------

def wait_process(host, job, proc):
    """A generator that yields ``WAIT`` until ``proc`` exits; a pidfd (or a
    thread writing to a pipe) on the host's loop wakes the job."""
    fds = []

    def wake():
        for fd in fds:
            try:
                host.loop.remove(fd)
            except (KeyError, ValueError, OSError):
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        del fds[:]
        if job.blocked:
            job.blocked = False
            if job.state == "waiting":
                job.state = "running"
            host._state(job)
            host._schedule()
    try:
        fd = os.pidfd_open(proc.pid)
        fds.append(fd)
    except (AttributeError, OSError):
        import threading
        r, w = os.pipe()
        fds.append(r)

        def waiter():
            proc.wait()
            try:
                os.write(w, b"x")
            finally:
                os.close(w)
        threading.Thread(target=waiter, daemon=True).start()
    host.loop.add_reader(fds[0], wake)
    try:
        while proc.poll() is None:
            yield H.WAIT
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if fds:
            wake()


# ---- extracting -----------------------------------------------------------------------

def previous_dirs(job):
    """A resumed extract: the directories the killed run made (its PART
    records that name directories below the target) as parts, so they get
    their final modes too; the tool directories it left are removed."""
    import shutil
    out = []
    if job.jpath is None:
        return out
    top = job.target.rstrip(b"/") + b"/"
    try:
        for _idx, path in journal.records(job.jpath, journal.R_PART):
            base = os.path.basename(path)
            if base.startswith(b".conmux-x-"):
                shutil.rmtree(path, ignore_errors=True)
                continue
            if not path.startswith(top) or base.endswith(H.PART_SUFFIX):
                continue
            try:
                if stat.S_ISDIR(os.lstat(path).st_mode):
                    out.append(tuple(path[len(top):].split(b"/")))
            except OSError:
                pass
    except (OSError, ValueError):
        pass
    return out


class DirTree(object):
    """Directories below the target, opened one component at a time with
    ``O_NOFOLLOW | O_DIRECTORY`` relative to their parent (created 0700
    when missing): a symbolic link or a file on the way refuses the path."""

    def __init__(self, root_fd, on_made=None):
        self.root = H.Ref(root_fd)
        self.cache = collections.OrderedDict()
        self.made = []                      # parts of the directories this job created
        self.on_made = on_made

    def get(self, parts, create=True):
        """A ``Ref`` (the caller puts it back) of directory ``parts``."""
        if not parts:
            return self.root.get()
        key = b"/".join(parts)
        r = self.cache.get(key)
        if r is not None and r.fd >= 0:
            self.cache.move_to_end(key)
            return r.get()
        parent = self.get(parts[:-1], create)
        try:
            fd = self._open(parent.fd, parts[-1], parts, create)
        finally:
            parent.put()
        r = H.Ref(fd)
        self.cache[key] = r
        while len(self.cache) > DIR_CACHE:
            _k, old = self.cache.popitem(last=False)
            old.put()
        return r.get()

    def _open(self, pfd, name, parts, create):
        try:
            return H.open_dir(pfd, name)
        except FileNotFoundError:
            if not create:
                raise
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                raise H.JobError("unsafe-path", "the path goes through a symbolic link or a file: "
                                 "refused") from None
            raise
        try:
            if self.on_made is not None:
                self.on_made(parts)         # journaled first: a resume finishes it too
            os.mkdir(name, 0o700, dir_fd=pfd)
            self.made.append(tuple(parts))
        except FileExistsError:
            pass
        try:
            return H.open_dir(pfd, name)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                raise H.JobError("unsafe-path", "the path goes through a symbolic link or a file: "
                                 "refused") from None
            raise

    def close(self):
        for r in self.cache.values():
            r.put()
        self.cache.clear()
        self.root.put()


class Member(object):
    """One member as the extract loop sees it."""
    __slots__ = ("raw", "t", "mode", "size", "mtime", "link", "hard", "csize", "crc", "open",
                 "reopen", "cpos")

    def __init__(self, raw, t, mode, size, mtime, link=None, hard=False, csize=-1, crc=None,
                 open=None, reopen=None, cpos=None):
        self.raw, self.t, self.mode, self.size, self.mtime = raw, t, mode, size, mtime
        self.link, self.hard, self.csize, self.crc = link, hard, csize, crc
        self.open, self.reopen, self.cpos = open, reopen, cpos


class Source(object):
    """One archive being extracted: its source, format and member
    iterator; open while questions about its members may still be
    answered."""

    def __init__(self, path, chain):
        self.path = path
        self.arc = None
        if chain:
            self.arc = A.Arc((path,) + tuple(os.fsencode(c) for c in chain))
            lvl = self.arc.levels[-1]
            self.src, self.format = lvl[0], lvl[1].format
            self.name = self.arc.chain[-1]
        else:
            self.src = A.open_file(path)
            self.format = A.probe(self.src, path)
            self.name = path
        if self.format is None:
            self.close()
            raise H.JobError("not-archive", "not an archive (or its tool is not installed)")
        if self.format not in A.formats()["extract"]:
            self.close()
            raise H.JobError("unsupported", "extracting %s is not offered here" % self.format)
        self.pending = 0                    # questions about its members not acted on yet
        self.walked = False
        self.ckpts = A._Ckpts()
        self.stream = None

    def _stream(self):
        return A.whole_stream(self.src, self.format, self.ckpts)

    def members(self):
        fmt = self.format
        if fmt == "zip":
            ents, info = A.zip_entries(self.src)
            for e in ents:
                if e["t"] in (A.T_FILE, A.T_LINK):
                    fl = (A.F_ENCRYPTED if e["flag"] & 1 else 0) | (A.F_DAMAGED if e["bad"] else 0)
                    if e["method"] not in A.ZIP_METHODS:
                        fl |= A.F_UNSUPPORTED

                    def op(e=e, fl=fl):
                        return A.zip_open(self.src, e["hoff"], e["csize"], e["lim"], e["method"],
                                          e["usize"], fl)
                    yield Member(e["name"], e["t"], e["mode"], e["usize"], e["mtime"], csize=e["csize"],
                                 crc=e["crc"], open=op, reopen=op)
                else:
                    yield Member(e["name"], e["t"], e["mode"], 0, e["mtime"])
            if info["damaged"]:
                raise A.ArcError("damaged", info["damaged"])
        elif fmt in A.TAR_FORMATS:
            self.stream = s = self._stream()
            for ti in A.tar_members(s):
                t = A._tar_type(ti)
                mode = ti.mode & 0o7777
                mt = ti.mtime
                try:
                    mtime = int(round(float(mt) * 1e9))
                except (TypeError, ValueError, OverflowError):
                    mtime = 0
                name = A._s2b(ti.name)
                if ti.issym() or ti.islnk():
                    yield Member(name, A.T_LINK, mode, 0, mtime, A._s2b(ti.linkname),
                                 hard=ti.islnk())
                    continue
                if t != A.T_FILE:
                    yield Member(name, t, mode, 0, mtime)
                    continue
                off, size, sparse = ti.offset_data, ti.size, ti.sparse

                def op(off=off, size=size, sparse=sparse):
                    return A.TarMember(s, off, size, sparse)

                def reop(off=off, size=size, sparse=sparse):
                    return A.TarMember(self._stream(), off, size, sparse)
                yield Member(name, t, mode, size, mtime, open=op, reopen=reop,
                             cpos=(lambda: getattr(s, "cpos", None)))
        elif fmt in A.SINGLE_FORMATS:
            def op():
                return self._stream()
            yield Member(A.single_name(self.name, fmt), A.T_FILE, (self.src.mode & 0o777),
                         -1, self.src.mtime_ns, open=op, reopen=op)
        else:
            raise A.ArcError("unsupported", "no reader for %s" % fmt)

    def close(self):
        if self.arc is not None:
            self.arc.close()
            self.arc = None
        elif getattr(self, "src", None) is not None:
            self.src.close()
        self.src = None


class Extract(object):
    def __init__(self, host, job):
        self.host = host
        self.job = job
        o = job.opts
        self.lim = dict((k, o.get(k, d) if o.get(k) is not None else d)
                        for k, d in DEFAULT_LIMITS.items())
        self.base = A.normalize(os.fsencode(o.get("base") or ""))
        if self.base is None:
            raise H.JobError("bad-args", "base holds ..")
        sel = set()
        for m in o.get("members") or []:
            n = A.normalize(os.fsencode(m))
            if n is None:
                raise H.JobError("bad-args", "a member holds ..")
            if n:
                sel.add(n)
        self.sel = sel
        self.total = 0                      # bytes written (actual)
        self.count = 0                      # members taken
        self.extracted = set()              # regular files written by this run (hard links)
        self.sources = []
        self.umask = host.umask
        self.tree = None

    # ---- helpers ----
    def rel_of(self, norm):
        """The output path of a member (or None: not selected)."""
        if self.base:
            if not norm.startswith(self.base + b"/"):
                return None
            rel = norm[len(self.base) + 1:]
        else:
            rel = norm
        if self.sel:
            parts = rel.split(b"/")
            for k in range(1, len(parts) + 1):
                if b"/".join(parts[:k]) in self.sel:
                    return rel
            return None
        return rel

    def report(self, idx, rel, code, message):
        self.job.file_error(idx, rel, H.JobError(code, message))

    def warn(self, idx, rel, code, message):
        job = self.job
        job.warnings += 1
        job.dirty = True
        self.host.event({"kind": "file", "job": job.id, "path": H._fs(job.src_path(idx, rel)),
                         "error": code, "message": message, "warning": True})

    def target_path(self, rel):
        return H._join(self.job.target, rel)

    # ---- the run ----
    def made(self, parts):
        if self.job.journal is not None:
            self.job.journal.part(0, self.target_path(b"/".join(parts)))

    def run(self):
        job = self.job
        tfd = os.open(job.target, H._DIR_FLAGS & ~H._O_NOFOLLOW)
        self.tree = DirTree(tfd, self.made)
        finals = []
        try:
            if job.resume is not None:
                job.message = ("resumed: members finished before are skipped; a compressed "
                               "archive is decoded again from its start")
                self.tree.made.extend(previous_dirs(job))
            for idx, path in enumerate(job.sources):
                yield from self.one(idx, path, finals)
            yield from self.host._wait_answers(job)
            if job.batch is not None and len(job.batch):
                job.batch.commit()
            self.finish_dirs(finals)
        finally:
            for s in self.sources:
                s.close()
            self.tree.close()

    def one(self, idx, path, finals):
        job = self.job
        try:
            s = Source(path, job.opts.get("chain"))
        except (A.ArcError, OSError, H.JobError) as e:
            job.file_error(idx, b"", e if not isinstance(e, A.ArcError) else H.JobError(e.code, e.message))
            return
        self.sources.append(s)
        if s.format in A.TOOL_FORMATS:
            yield from ToolExtract(self, idx, s, finals).run()
            return
        self.totals(idx, s)
        n = 0
        try:
            for m in s.members():
                if job.answered:
                    yield from self.host._drain(job)
                r = yield from self.member(idx, s, m, finals)
                if r == "stop":
                    break
                n += 1
                if job.batch.due():
                    job.batch.commit()
                if n % 64 == 0:
                    yield
        except A.ArcError as e:
            self.report(idx, b"", e.code, "%s (after %d members)" % (e.message, n))
        s.walked = True

    def totals(self, idx, s):
        """Files and bytes to do, when the archive tells them cheaply (a
        zip's directory, a tar index cached by browsing)."""
        job = self.job
        try:
            idx_ = None
            if s.format == "zip":
                idx_ = A.build_zip(s.src)
            elif s.format in A.TAR_FORMATS and s.arc is None:
                from conmux import paths
                idx_ = A.cache_load(paths.state_dir(), s.src.key)
            if idx_ is None:
                return
            for i in range(idx_.n):
                if idx_.types[i] != A.T_FILE or idx_.flags[i] & A.F_SYNTH:
                    continue
                if self.rel_of(idx_.path(i)) is None:
                    continue
                job.files_total += 1
                job.bytes_total += idx_.sizes[i]
        except Exception:  # noqa: BLE001 - totals are a nicety
            pass

    def member(self, idx, s, m, finals):
        """One member (a generator); returns "stop" to end the archive."""
        job = self.job
        parts, absolute, unsafe = A.member_parts(m.raw)
        norm = b"/".join(parts)
        if unsafe:
            if not self.sel:
                self.report(idx, m.raw, "unsafe-path", "a member path with .. is not extracted")
            return None
        if not parts:
            return None
        rel = self.rel_of(norm)
        if rel is None or not rel:
            return None
        if absolute:
            self.warn(idx, rel, "absolute-path", "the stored path was absolute: written below "
                                                 "the target")
        rparts = rel.split(b"/")
        if m.t == A.T_DIR:
            try:
                self.tree.get(rparts).put()
            except (OSError, H.JobError) as e:
                job.file_error(idx, rel, e)
                return None
            finals.append((tuple(rparts), m.mode, m.mtime))
            return None
        if m.t not in (A.T_FILE, A.T_LINK):
            self.report(idx, rel, "special", "device, FIFO and socket members are not created")
            return None
        self.count += 1
        if self.count > self.lim["max_count"] and job.auto.get("limit") != "extract":
            self.ask_limit(idx, s, m, rel, "count", self.count, self.lim["max_count"], resume_at=True)
            return "stop"
        job.current = rel
        if job.resume is not None and self.done_before(idx, rel, m):
            return None
        yield from self.write(idx, s, m, rel, rparts, set())
        return None

    def done_before(self, idx, rel, m):
        job = self.job
        known = job.resume.has(idx, rel)
        same = False
        if not known and m.t == A.T_FILE and not m.hard and m.size >= 0:
            try:
                d = self.tree.get(rel.split(b"/")[:-1], create=False)
            except (OSError, H.JobError):
                d = None
            if d is not None:
                try:
                    t = os.stat(rel.rsplit(b"/", 1)[-1], dir_fd=d.fd, follow_symlinks=False)
                    same = (stat.S_ISREG(t.st_mode) and t.st_size == m.size
                            and t.st_mtime_ns == m.mtime)
                except OSError:
                    pass
                finally:
                    d.put()
        if not known and not same:
            return False
        if not known and job.journal is not None:
            job.journal.done(idx, rel, journal.K_SAME, max(m.size, 0))
        if m.t == A.T_FILE and not m.hard:
            self.extracted.add(rel)
            job.bytes += max(m.size, 0)
        job.file_done()
        return True

    # ---- questions ----
    def ask_limit(self, idx, s, m, rel, reason, size, limit, ratio=None, resume_at=False):
        job = self.job
        info = {"reason": reason, "size": size, "limit": limit}
        if ratio is not None:
            info["ratio"] = round(ratio, 1)
        if m.csize is not None and m.csize >= 0:
            info["compressed"] = m.csize
        if m.size >= 0 and m.csize and m.csize > 0:
            info.setdefault("ratio", round(m.size / float(m.csize), 1))
        s.pending += 1
        count_at = self.count
        if resume_at:
            def do(answer, name, idx=idx, s=s):
                try:
                    if answer == "extract":
                        self.lim["max_count"] = 1 << 62
                        yield from self.rest_of(idx, s, count_at - 1)
                finally:
                    s.pending -= 1
            what = job.src_path(idx, b"")
            rec = None
        else:
            def do(answer, name, idx=idx, s=s, m=m, rel=rel):
                try:
                    if answer == "extract":
                        m.open = m.reopen
                        yield from self.write(idx, s, m, rel, rel.split(b"/"),
                                              set(("member", "total", "ratio")))
                        if job.batch is not None and len(job.batch):
                            job.batch.commit()
                finally:
                    s.pending -= 1
            what = job.src_path(idx, rel)
            rec = (idx, rel)
        self.host.ask(job, "limit", what, self.target_path(rel if not resume_at else b""), info,
                      do, rec)

    def rest_of(self, idx, s, skip):
        """After "extract" to the count question: the members after the
        first ``skip`` taken ones, without the count limit."""
        s2 = Source(s.path, self.job.opts.get("chain"))
        self.sources.append(s2)
        taken = 0
        finals = []
        try:
            for m in s2.members():
                parts, _a, unsafe = A.member_parts(m.raw)
                rel = self.rel_of(b"/".join(parts)) if parts and not unsafe else None
                if rel and m.t in (A.T_FILE, A.T_LINK):
                    taken += 1
                    if taken <= skip:
                        continue
                elif taken < skip:
                    continue
                yield from self.member(idx, s2, m, finals)
                if self.job.batch.due():
                    self.job.batch.commit()
        except A.ArcError as e:
            self.report(idx, b"", e.code, e.message)
        self.job.batch.commit()
        self.finish_dirs(finals)

    def conflict(self, idx, s, m, rel, dref, bname):
        """The target exists: the name to write, None to skip, or PARKED."""
        job = self.job
        how = job.opts.get("overwrite", "ask")
        if how == "ask":
            how = job.auto.get("exists")
        if how is None:
            info = {"source": {"size": m.size, "mtime_ns": m.mtime, "mode": m.mode}}
            try:
                t = os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
                info["target"] = {"size": t.st_size, "mtime_ns": t.st_mtime_ns, "mode": t.st_mode}
            except OSError:
                pass
            s.pending += 1

            def do(answer, name, idx=idx, s=s, m=m, rel=rel):
                try:
                    m.open = m.reopen
                    parts = rel.split(b"/")
                    d = self.tree.get(parts[:-1])
                    try:
                        if answer == "rename" and name:
                            nb = name
                        else:
                            nb = self.resolve(answer, m, d, parts[-1])
                        if nb is None:
                            if job.journal is not None:
                                job.journal.done(idx, rel, journal.K_SKIPPED)
                            return
                    finally:
                        d.put()
                    yield from self.write(idx, s, m, rel, parts, set(), name=nb, checked=True)
                    job.batch.commit()
                finally:
                    s.pending -= 1
            self.host.ask(job, "exists", job.src_path(idx, rel), self.target_path(rel), info, do,
                          (idx, rel))
            return H.PARKED
        return self.resolve(how, m, dref, bname)

    def resolve(self, how, m, dref, bname):
        job = self.job
        if how == "overwrite":
            return bname
        if how == "rename":
            return H.free_name(dref.fd, bname)
        if how == "newer":
            try:
                t = os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
            except FileNotFoundError:
                return bname
            if m.mtime > t.st_mtime_ns:
                return bname
        if how in ("skip", "newer"):
            job.skipped += 1
            job.dirty = True
            return None
        raise H.JobError("exists", "the target exists")

    # ---- writing ----
    def write(self, idx, s, m, rel, rparts, waive, name=None, checked=False):
        """Write one file or link (a generator)."""
        job = self.job
        try:
            dref = self.tree.get(rparts[:-1])
        except (OSError, H.JobError) as e:
            job.file_error(idx, rel, e)
            return
        try:
            bname = name or rparts[-1]
            if not checked:
                try:
                    os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
                    exists = True
                except FileNotFoundError:
                    exists = False
                if exists:
                    bname = self.conflict(idx, s, m, rel, dref, bname)
                    if bname is H.PARKED:
                        return
                    if bname is None:
                        if job.journal is not None:
                            job.journal.done(idx, rel, journal.K_SKIPPED)
                        return
            if m.t == A.T_LINK and m.hard:
                self.hardlink(idx, m, rel, dref, bname)
            elif m.t == A.T_LINK:
                self.symlink(idx, m, rel, dref, bname)
            else:
                yield from self.data(idx, s, m, rel, dref, bname, waive)
        except (OSError, H.JobError, A.ArcError) as e:
            if isinstance(e, A.ArcError):
                e = H.JobError(e.code, e.message)
            job.file_error(idx, rel, e)
        finally:
            dref.put()

    def part(self, idx, rel, bname):
        part = H.part_name(bname)
        if self.job.journal is not None:
            d = rel.rsplit(b"/", 1)[0] if b"/" in rel else b""
            self.job.journal.part(idx, H._join(self.target_path(d), part))
        return part

    def entry(self, idx, rel, dref, part, bname, fd, size):
        e = H._Entry()
        e.dref = dref.get()
        e.part = part
        e.name = bname
        e.fd = fd
        e.size = size
        e.sref = None
        e.sname = None
        e.st = None
        e.idx = idx
        e.rel = rel
        e.kind = "file"
        e.link = None
        return e

    def symlink(self, idx, m, rel, dref, bname):
        target = m.link
        if target is None:                  # a zip link: its data is the target
            st = m.open()
            target = st.read(A.LINK_MAX + 1)
            if len(target) > A.LINK_MAX:
                raise H.JobError("too-large", "a link target over %d bytes" % A.LINK_MAX)
        if not target or b"\0" in target:
            raise H.JobError("damaged", "an empty link target")
        part = self.part(idx, rel, bname)
        try:
            os.unlink(part, dir_fd=dref.fd)
        except FileNotFoundError:
            pass
        os.symlink(target, part, dir_fd=dref.fd)
        try:
            os.utime(part, ns=(m.mtime, m.mtime), dir_fd=dref.fd, follow_symlinks=False)
        except (OSError, NotImplementedError):
            pass
        self.job.batch.add(self.entry(idx, rel, dref, part, bname, -1, 0))
        # in place at once: a later member through it must find the link
        # (and be refused), not a missing name it would make a directory of
        self.job.batch.commit()

    def hardlink(self, idx, m, rel, dref, bname):
        parts, absolute, unsafe = A.member_parts(m.link or b"")
        lrel = self.rel_of(b"/".join(parts)) if parts and not unsafe and not absolute else None
        if not lrel:
            raise H.JobError("unsafe-link", "a hard link to a path outside the archive: refused")
        if lrel not in self.extracted:
            if not (self.job.resume is not None and self.job.resume.has(idx, lrel)):
                raise H.JobError("unsafe-link", "a hard link to a file this job did not extract: "
                                 "refused")
        self.job.batch.commit()             # the file it names is in place
        lparts = lrel.split(b"/")
        sref = self.tree.get(lparts[:-1], create=False)
        try:
            part = self.part(idx, rel, bname)
            try:
                os.unlink(part, dir_fd=dref.fd)
            except FileNotFoundError:
                pass
            os.link(lparts[-1], part, src_dir_fd=sref.fd, dst_dir_fd=dref.fd,
                    follow_symlinks=False)
        finally:
            sref.put()
        self.job.batch.add(self.entry(idx, rel, dref, part, bname, -1, 0))
        self.extracted.add(rel)

    def data(self, idx, s, m, rel, dref, bname, waive):
        job = self.job
        lim = self.lim
        if "member" not in waive and m.size > lim["max_member"] and job.auto.get("limit") != "extract":
            self.ask_limit(idx, s, m, rel, "member", m.size, lim["max_member"])
            return
        if ("total" not in waive and m.size > 0 and self.total + m.size > lim["max_total"]
                and job.auto.get("limit") != "extract"):
            self.ask_limit(idx, s, m, rel, "total", self.total + m.size, lim["max_total"])
            return
        if ("ratio" not in waive and m.csize and m.csize > 0 and m.size > RATIO_FROM
                and m.size > lim["max_ratio"] * m.csize and job.auto.get("limit") != "extract"):
            self.ask_limit(idx, s, m, rel, "ratio", m.size, lim["max_ratio"],
                           ratio=m.size / float(m.csize))
            return
        stream = m.open()
        part = self.part(idx, rel, bname)
        perm = m.mode & 0o777
        fd = os.open(part, H._PART_FLAGS, perm, dir_fd=dref.fd)
        written = 0
        crc = 0
        holes = False
        c0 = m.cpos() if m.cpos is not None else None
        ok = False
        try:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                n = len(chunk)
                if m.crc is not None:
                    crc = zlib.crc32(chunk, crc)
                over = None
                if "member" not in waive and written + n > lim["max_member"]:
                    over = ("member", written + n, lim["max_member"], None)
                elif "total" not in waive and self.total + n > lim["max_total"]:
                    over = ("total", self.total + n, lim["max_total"], None)
                elif "ratio" not in waive and written + n > RATIO_FROM:
                    used = (m.cpos() - c0) if c0 is not None and m.cpos() is not None else m.csize
                    if used and used > 0 and (written + n) > lim["max_ratio"] * used:
                        over = ("ratio", written + n, lim["max_ratio"], (written + n) / float(used))
                if over is not None and job.auto.get("limit") != "extract":
                    os.close(fd)
                    fd = -1
                    os.unlink(part, dir_fd=dref.fd)
                    self.total -= written
                    job.bytes -= written
                    self.ask_limit(idx, s, m, rel, over[0], over[1], over[2], over[3])
                    return
                if chunk == _ZERO[:n]:
                    holes = True
                else:
                    os.pwrite(fd, chunk, written)
                written += n
                self.total += n
                job.account(n)
                yield
            if holes:
                os.ftruncate(fd, written)
            if m.size >= 0 and written != m.size:
                raise H.JobError("truncated", "%d bytes of %d: the member's data ends early"
                                 % (written, m.size))
            if m.crc is not None and (crc & 0xFFFFFFFF) != m.crc:
                raise H.JobError("damaged", "the member's CRC does not match its data")
            os.utime(fd, ns=(m.mtime, m.mtime))
            if self.host.have_syncfs:
                os.close(fd)
                fd = -1
            job.batch.add(self.entry(idx, rel, dref, part, bname, fd, written))
            fd = -1
            ok = True
            self.extracted.add(rel)
        finally:
            if fd >= 0:
                os.close(fd)
            if not ok:
                try:
                    os.unlink(part, dir_fd=dref.fd)
                except OSError:
                    pass

    def finish_dirs(self, finals):
        """Modes and times of the directories, deepest first, once their
        contents are in (masked: no setuid, setgid, sticky; the umask)."""
        explicit = {}
        for parts, mode, mtime in finals:
            explicit[parts] = (mode, mtime)
        for parts in self.tree.made:
            explicit.setdefault(parts, (0o777, None))
        for parts in sorted(explicit, key=len, reverse=True):
            mode, mtime = explicit[parts]
            try:
                r = self.tree.get(list(parts), create=False)
            except (OSError, H.JobError):
                continue
            try:
                os.fchmod(r.fd, mode & 0o777 & ~self.umask)
                if mtime is not None:
                    os.utime(r.fd, ns=(mtime, mtime))
            except OSError as e:
                self.job.warn("dir", e)
            finally:
                r.put()
        del self.tree.made[:]


class ToolExtract(object):
    """7z / rar through ``7z`` or ``unrar``: into a fresh directory inside
    the target, then walked with the extract checks and moved."""

    def __init__(self, ex, idx, s, finals):
        self.ex = ex
        self.idx = idx
        self.s = s
        self.finals = finals

    def argv(self, tmp):
        t = A.tools()
        path = self.s.path
        if self.s.format == "rar" and t.get("unrar"):
            return [t["unrar"], "x", "-y", "-p-", "-o+", "--", path, tmp + b"/"]
        if t.get("7z"):
            return [t["7z"], "x", "-y", "-p-", b"-o" + tmp, "--", path]
        raise H.JobError("unsupported", "extracting %s needs 7z or unrar" % self.s.format)

    def run(self):
        import shutil
        import subprocess
        ex, job, idx = self.ex, self.ex.job, self.idx
        name = b".conmux-x-" + os.urandom(6).hex().encode()
        tmp = H._join(job.target, name)
        os.mkdir(tmp, 0o700)
        if job.journal is not None:
            job.journal.part(idx, tmp)
        try:
            argv = self.argv(tmp)
            proc = subprocess.Popen(argv, cwd=tmp, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    close_fds=True, start_new_session=True)
            yield from wait_process(self.ex.host, job, proc)
            if proc.returncode:
                ex.report(idx, b"", "tool", "%s exited with %d" % (
                    os.fsdecode(os.path.basename(argv[0])), proc.returncode))
            st = os.lstat(tmp)
            w = H.Walk(None, tmp, st)
            try:
                while True:
                    ev = w.next()
                    if ev is None:
                        break
                    if ev[0] == H.ENTER:
                        rel = ev[2]
                        if rel:
                            yield from self.entry(rel, None, ev[3])
                    elif ev[0] == H.ENTRY:
                        _k, lv, nm, rel, est = ev
                        yield from self.entry(rel, lv, est, nm)
                    elif ev[0] == H.ERROR:
                        job.file_error(idx, ev[3], ev[4])
            finally:
                w.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def entry(self, rel, lv, st, nm=None):
        ex, job, idx = self.ex, self.ex.job, self.idx
        out = ex.rel_of(rel)
        if not out:
            return
        rparts = out.split(b"/")
        if stat.S_ISDIR(st.st_mode):
            try:
                ex.tree.get(rparts).put()
                self.finals.append((tuple(rparts), stat.S_IMODE(st.st_mode), st.st_mtime_ns))
            except (OSError, H.JobError) as e:
                job.file_error(idx, out, e)
            return
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            ex.report(idx, out, "special", "device, FIFO and socket members are not created")
            return
        ex.count += 1
        if ex.count > ex.lim["max_count"] and job.auto.get("limit") != "extract":
            ex.report(idx, out, "limit", "over the member count limit (%d): not extracted"
                      % ex.lim["max_count"])
            return
        if stat.S_ISREG(st.st_mode) and (st.st_size > ex.lim["max_member"]
                                         or ex.total + st.st_size > ex.lim["max_total"]) \
                and job.auto.get("limit") != "extract":
            ex.report(idx, out, "limit", "over the size limit: not extracted")
            return
        if job.resume is not None and job.resume.has(idx, out):
            job.file_done()
            return
        try:
            dref = ex.tree.get(rparts[:-1])
        except (OSError, H.JobError) as e:
            job.file_error(idx, out, e)
            return
        try:
            bname = rparts[-1]
            try:
                os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
                bname = ex.resolve(job.opts.get("overwrite", "ask") if job.opts.get(
                    "overwrite", "ask") != "ask" else (job.auto.get("exists") or "skip"),
                    _St(st), dref, bname)
                if bname is None:
                    return
            except FileNotFoundError:
                pass
            if stat.S_ISREG(st.st_mode):
                os.chmod(nm, stat.S_IMODE(st.st_mode) & 0o777 & ~ex.umask, dir_fd=lv.ref.fd)
            os.rename(nm, bname, src_dir_fd=lv.ref.fd, dst_dir_fd=dref.fd)
            os.fsync(dref.fd)
            if job.journal is not None:
                job.journal.done(idx, out, journal.K_COPIED, st.st_size)
            ex.total += st.st_size if stat.S_ISREG(st.st_mode) else 0
            job.account(st.st_size if stat.S_ISREG(st.st_mode) else 0)
            job.file_done()
        except OSError as e:
            job.file_error(idx, out, e)
        finally:
            dref.put()
        yield


class _St(object):
    """What ``Extract.resolve`` reads of a member, from a stat."""

    def __init__(self, st):
        self.mtime = st.st_mtime_ns
        self.size = st.st_size


# ---- packing ----------------------------------------------------------------------------

def _commit_new(dref, part, name):
    """Put a finished part under ``name`` without replacing anything made
    meanwhile (a hard link, else a check and a rename), then sync the
    directory."""
    try:
        os.link(part, name, src_dir_fd=dref.fd, dst_dir_fd=dref.fd, follow_symlinks=False)
    except FileExistsError:
        raise H.JobError("exists", "the target was created meanwhile") from None
    except OSError:
        try:
            os.stat(name, dir_fd=dref.fd, follow_symlinks=False)
            raise H.JobError("exists", "the target was created meanwhile")
        except FileNotFoundError:
            os.rename(part, name, src_dir_fd=dref.fd, dst_dir_fd=dref.fd)
    else:
        os.unlink(part, dir_fd=dref.fd)
    os.fsync(dref.fd)


class _Out(object):
    """The writers of one archive being made."""

    def __init__(self, fmt, f, part_fd):
        self.fmt = fmt
        self.f = f
        self.proc = None
        self.zip = self.tar = self.comp = None
        if fmt == "zip":
            self.zip = A.ZipWriter(f)
        elif fmt == "tar.zst":
            import subprocess
            t = A.tools()
            if not t.get("zstd"):
                raise H.JobError("unsupported", "tar.zst needs zstd")
            f.flush()
            self.proc = subprocess.Popen([t["zstd"], "-q", "-c", "-"], stdin=subprocess.PIPE,
                                         stdout=part_fd, stderr=subprocess.DEVNULL, close_fds=True)
            self.comp = self.proc.stdin
            self.tar = A.TarWriter(self.comp)
        else:
            self.comp = A.compressor(fmt, f)
            self.tar = A.TarWriter(self.comp)

    def close(self):
        if self.zip is not None:
            self.zip.close()
        else:
            self.tar.close()
            if self.comp is not self.f:
                self.comp.close()
            if self.proc is not None:
                if self.proc.wait() != 0:
                    raise H.JobError("tool", "zstd exited with %d" % self.proc.returncode)
        self.f.flush()

    def abort(self):
        if self.proc is not None:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc.wait()


def walk_sources(job, sources, skip=None):
    """Yield ``(idx, name in the archive, parent fd, entry name, st)`` for
    every source and what is below it (no link followed); None between
    steps; errors reported to the job."""
    for idx, src in enumerate(sources):
        try:
            st = os.lstat(src)
        except OSError as e:
            job.file_error(idx, b"", e)
            continue
        base = os.path.basename(src) or b"root"
        if not stat.S_ISDIR(st.st_mode):
            pfd = os.open(os.path.dirname(src) or b"/", os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC)
            try:
                yield (idx, base, pfd, base, st)
            finally:
                os.close(pfd)
            continue
        w = H.Walk(None, src, st)
        n = 0
        try:
            while True:
                try:
                    ev = w.next()
                except (OSError, H.JobError) as e:
                    job.file_error(idx, b"", e)
                    break
                if ev is None:
                    break
                if ev[0] == H.ENTER:
                    _k, lv, rel, est = ev
                    yield (idx, H._join(base, rel), None, None, est)
                elif ev[0] == H.ENTRY:
                    _k, lv, nm, rel, est = ev
                    if skip is not None and (est.st_dev, est.st_ino) == skip:
                        continue
                    yield (idx, H._join(base, rel), lv.ref.fd, os.fsencode(nm), est)
                elif ev[0] == H.ERROR:
                    job.file_error(idx, ev[3], ev[4])
                n += 1
                if n % H.WALK_STEP == 0:
                    yield None
        finally:
            w.close()


def add_entry(job, out, aname, pfd, nm, st, links, step=CHUNK):
    """Write one walked entry into the archive (a generator)."""
    mode = st.st_mode
    if stat.S_ISDIR(mode):
        if out.zip is not None:
            out.zip.add_bytes(aname + b"/", b"", mode, st.st_mtime_ns)
        else:
            out.tar.header(aname, A.T_DIR, mode, 0, st.st_mtime_ns)
            out.tar.end_member()
        return
    if stat.S_ISLNK(mode):
        target = os.readlink(nm, dir_fd=pfd)
        if out.zip is not None:
            out.zip.add_bytes(aname, target, mode, st.st_mtime_ns, 0)
        else:
            out.tar.header(aname, A.T_LINK, mode, 0, st.st_mtime_ns, link=target)
            out.tar.end_member()
        job.file_done()
        return
    if not stat.S_ISREG(mode):
        raise H.JobError("special", "FIFOs, sockets and devices are not packed")
    if out.tar is not None and st.st_nlink > 1:
        key = (st.st_dev, st.st_ino)
        first = links.get(key)
        if first is not None:
            out.tar.header(aname, "hardlink", mode, 0, st.st_mtime_ns, link=first)
            out.tar.end_member()
            job.file_done()
            return
        links[key] = aname
    fd = os.open(nm, H._SRC_FLAGS, dir_fd=pfd)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_ino != st.st_ino:
            raise H.JobError("changed", "the file changed")
        size = fst.st_size
        if out.zip is not None:
            e = out.zip.begin(aname, fst.st_mode, fst.st_mtime_ns, 8, size)
        else:
            out.tar.header(aname, A.T_FILE, fst.st_mode, size, fst.st_mtime_ns)
        off = 0
        while True:
            b = os.pread(fd, step, off)
            if not b:
                break
            off += len(b)
            if out.zip is not None:
                out.zip.write(e, b)
            else:
                b = b[:max(0, size - (off - len(b)))]
                out.tar.write(b)
            job.account(len(b))
            if out.tar is not None and off >= size:
                break
            yield
        if out.zip is not None:
            out.zip.end(e)
        else:
            short = out.tar.end_member()
            if short:
                job.file_error(None, aname, H.JobError("changed", "the file shrank while it was "
                                                       "packed: padded with zeros"))
                return
        job.file_done()
    finally:
        os.close(fd)


class Pack(object):
    def __init__(self, host, job):
        self.host = host
        self.job = job

    def run(self):
        job = self.job
        fmt = job.opts["format"]
        target = job.target
        d, name = os.path.split(target)
        dref = H.Ref(os.open(d or b"/", os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC))
        try:
            if os.path.lexists(target):
                raise H.JobError("exists", "%s exists" % os.fsdecode(target))
            if job.resume is not None:
                job.message = "restarted the archive from its start (a compressed stream cannot " \
                              "continue where it stopped)"
            for ev in walk_sources(job, job.sources):
                if ev is None:
                    yield
                    continue
                st = ev[4]
                if not stat.S_ISDIR(st.st_mode):
                    job.files_total += 1
                    if stat.S_ISREG(st.st_mode):
                        job.bytes_total += st.st_size
            job.files = job.bytes = 0
            if fmt == "7z":
                yield from self.tool_pack(dref, name)
                return
            part = H.part_name(name)
            if job.journal is not None:
                job.journal.part(0, H._join(d, part))
            fd = os.open(part, H._PART_FLAGS, 0o666 & ~self.host.umask, dir_fd=dref.fd)
            pst = os.fstat(fd)
            f = os.fdopen(fd, "wb", buffering=1 << 20)
            out = None
            ok = False
            try:
                out = _Out(fmt, f, fd)
                links = {}
                for ev in walk_sources(job, job.sources, skip=(pst.st_dev, pst.st_ino)):
                    if ev is None:
                        yield
                        continue
                    idx, aname, pfd, nm, st = ev
                    job.current = aname
                    if job.answered:
                        yield from self.host._drain(job)
                    try:
                        yield from add_entry(job, out, aname, pfd, nm, st, links)
                    except (OSError, H.JobError) as e:
                        job.file_error(idx, aname, e)
                out.close()
                os.fsync(f.fileno())
                f.close()
                _commit_new(dref, part, name)
                ok = True
                if job.journal is not None:
                    job.journal.done(0, b"", journal.K_COPIED, os.stat(target).st_size)
                    job.journal.sync()
            finally:
                if not ok:
                    if out is not None:
                        out.abort()
                    try:
                        f.close()
                    except (OSError, ValueError):
                        pass
                    try:
                        os.unlink(part, dir_fd=dref.fd)
                    except OSError:
                        pass
        finally:
            dref.put()

    def tool_pack(self, dref, name):
        import shutil
        import subprocess
        job = self.job
        t = A.tools()
        if not t.get("7z"):
            raise H.JobError("unsupported", "7z archives need 7z")
        d = os.path.dirname(job.target) or b"/"
        tmpname = b".conmux-x-" + os.urandom(6).hex().encode()
        tmp = H._join(d, tmpname)
        os.mkdir(tmp, 0o700)
        if job.journal is not None:
            job.journal.part(0, tmp)
        try:
            out = H._join(tmp, b"out.7z")
            proc = subprocess.Popen([t["7z"], "a", "-t7z", "-snl", "-y", "--", out] + list(job.sources),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, close_fds=True,
                                    start_new_session=True)
            yield from wait_process(self.host, job, proc)
            if proc.returncode:
                raise H.JobError("tool", "7z exited with %d" % proc.returncode)
            tfd = os.open(tmp, os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC)
            try:
                os.link(b"out.7z", name, src_dir_fd=tfd, dst_dir_fd=dref.fd)
            finally:
                os.close(tfd)
            os.fsync(dref.fd)
            job.files, job.bytes = job.files_total, job.bytes_total
            if job.journal is not None:
                job.journal.done(0, b"", journal.K_COPIED)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---- rewriting a zip (add, delete) -------------------------------------------------------

class ZipRewrite(object):
    """zip-add and zip-delete: the kept members copied raw (not
    decompressed), the new ones written, through ``.conmux-part`` and a
    rename over the zip; never in place."""

    def __init__(self, host, job):
        self.host = host
        self.job = job

    def run(self):
        job = self.job
        path = job.target if job.op == "zip-add" else job.sources[0]
        d, name = os.path.split(path)
        if job.resume is not None:
            job.message = "restarted the rewrite from its start"
        src = A.open_file(path)
        dref = H.Ref(os.open(d or b"/", os.O_RDONLY | H._O_DIRECTORY | H._O_CLOEXEC))
        try:
            key0 = src.key
            mode0 = stat.S_IMODE(src.mode)
            ents, info = A.zip_entries(src)
            if info["damaged"] or any(e["bad"] for e in ents):
                raise H.JobError("damaged", "the zip is damaged (%s): not rewritten" % (
                    info["damaged"] or "overlapping members"))
            norm = []
            for e in ents:
                parts, _a, unsafe = A.member_parts(e["name"])
                norm.append(None if unsafe else b"/".join(parts))
            drop = set()
            plan = []                        # (src idx, archive name, pfd, entry name, st)
            if job.op == "zip-delete":
                want = set(A.normalize(os.fsencode(m)) or b"" for m in job.opts["members"])
                want.discard(b"")
                for k, n in enumerate(norm):
                    if n is None:
                        continue
                    parts = n.split(b"/")
                    if any(b"/".join(parts[:j]) in want for j in range(1, len(parts) + 1)):
                        drop.add(k)
                if not drop:
                    raise H.JobError("not-found", "no such member in the zip")
            else:
                prefix = A.normalize(os.fsencode(job.opts.get("dir") or "")) or b""
                yield from self.decide(ents, norm, prefix, drop, plan)
            part = H.part_name(name)
            if job.journal is not None:
                job.journal.part(0, H._join(d, part))
            fd = os.open(part, H._PART_FLAGS, 0o600, dir_fd=dref.fd)
            f = os.fdopen(fd, "wb", buffering=1 << 20)
            ok = False
            try:
                z = A.ZipWriter(f)
                for k, e in enumerate(ents):
                    if k in drop:
                        continue
                    yield from z.copy_raw(src, e)
                out = _Out.__new__(_Out)
                out.zip, out.tar, out.proc, out.f, out.fmt = z, None, None, f, "zip"
                for idx, aname, pfd, nm, st in plan:
                    job.current = aname
                    try:
                        yield from add_entry(job, out, aname, pfd, nm, st, {})
                    except (OSError, H.JobError) as e:
                        job.file_error(idx, aname, e)
                    finally:
                        if pfd is not None:
                            os.close(pfd)
                plan = []
                z.close()
                f.flush()
                os.fchmod(f.fileno(), mode0)
                os.fsync(f.fileno())
                f.close()
                cur = A.file_key(os.stat(path))
                if cur != key0:
                    raise H.JobError("changed", "the zip changed while it was rewritten: kept as "
                                     "it is")
                os.rename(part, name, src_dir_fd=dref.fd, dst_dir_fd=dref.fd)
                os.fsync(dref.fd)
                ok = True
                if job.op == "zip-delete":
                    job.message = "%d members deleted" % len(drop)
                if job.journal is not None:
                    job.journal.done(0, b"", journal.K_COPIED, os.stat(path).st_size)
                    job.journal.sync()
            finally:
                for p in plan:
                    if p[2] is not None:
                        try:
                            os.close(p[2])
                        except OSError:
                            pass
                if not ok:
                    try:
                        f.close()
                    except (OSError, ValueError):
                        pass
                    try:
                        os.unlink(part, dir_fd=dref.fd)
                    except OSError:
                        pass
        finally:
            src.close()
            dref.put()

    def decide(self, ents, norm, prefix, drop, plan):
        """zip-add: what goes in (``plan``: entries with their parent fds
        kept open) and which old members it replaces (``drop``); a name
        already in the zip follows the overwrite option (questions asked
        and waited for before anything is written)."""
        job = self.job
        have = {}
        for k, n in enumerate(norm):
            if n:
                have[n] = k
        pending = []
        for ev in walk_sources(job, job.sources):
            if ev is None:
                yield
                continue
            idx, aname, pfd, nm, st = ev
            full = H._join(prefix, aname)
            if stat.S_ISDIR(st.st_mode):
                if full not in have:
                    plan.append((idx, full, None, None, st))
                continue
            if not stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                job.file_error(idx, aname, H.JobError("special", "not added"))
                continue
            job.files_total += 1
            job.bytes_total += st.st_size if stat.S_ISREG(st.st_mode) else 0
            dup = os.dup(pfd)
            if full in have:
                pending.append((idx, full, dup, nm, st, have[full]))
            else:
                plan.append((idx, full, dup, nm, st))
        how = job.opts.get("overwrite", "ask")
        answers = {}
        for idx, full, dup, nm, st, k in pending:
            h = how if how != "ask" else job.auto.get("exists")
            if h is None:
                def do(answer, newname, key=(idx, full)):
                    answers[key] = (answer, newname)
                    return
                    yield  # noqa: unreachable - a generator
                ent = ents[k]
                self.host.ask(job, "exists", job.src_path(idx, full[len(prefix) + 1:] if prefix
                                                          else full),
                              job.target + b":/" + full,
                              {"source": {"size": st.st_size, "mtime_ns": st.st_mtime_ns},
                               "target": {"size": ent["usize"], "mtime_ns": ent["mtime"]}},
                              do, None)
            else:
                answers[(idx, full)] = (h, None)
        yield from self.host._wait_answers(job)
        taken = set(have)
        for idx, full, dup, nm, st, k in pending:
            answer, newname = answers.get((idx, full), ("skip", None))
            if answer == "overwrite" or (answer == "newer" and st.st_mtime_ns > ents[k]["mtime"]):
                drop.add(k)
                plan.append((idx, full, dup, nm, st))
            elif answer == "rename":
                head, _s, tail = full.rpartition(b"/")
                cand = newname or tail
                n = 2
                stem, dot, ext = tail.rpartition(b".")
                while H._join(head, cand) in taken:
                    cand = (b"%s (%d).%s" % (stem, n, ext)) if dot and stem else b"%s (%d)" % (tail, n)
                    n += 1
                taken.add(H._join(head, cand))
                plan.append((idx, H._join(head, cand), dup, nm, st))
            else:
                job.skipped += 1
                os.close(dup)

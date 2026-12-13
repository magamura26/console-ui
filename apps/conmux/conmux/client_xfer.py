"""Copy and move between hosts (F7.8): a job that runs in the client.

A transfer between a panel of this machine and a panel of another host (or
of two other hosts) needs the link, and the link is the client's: the server
never opens ssh connections. So this job is **client driven**: the client
reads ranges with FS_READ from the source side and writes them with FS_WRITE
(BEGIN, DATA, COMMIT: the atomic write of the file-system service, a
temporary file renamed when complete, ``WF_COMMIT`` for a file that fits in
one message) on the other side, file by file. It stops when the client
detaches or the link drops (unlike the jobs of a server's job host, which
go on) and can be resumed file by file when the user asks.

    Endpoint     one side: the client's own server or a ``RemoteHost``
    DirScan      a whole directory listing over FS_LIST (names, types, stats)
    XferJob      the job: scan, plan, up to ``CONCURRENT`` files in flight
                 (each with ``DEPTH`` reads and ``WBUF`` unacknowledged write
                 bytes: back pressure on both links), questions, pause, cancel,
                 per-file size check, optional sha256 pass, move (delete the
                 sources afterwards), journal, resume
    XferManager  ``app.fm.remote.xfers``: the jobs, the interrupted ones of
                 an earlier run of this client, the dialog

The jobs panel shows these jobs next to the others (``JobsClient.forward``
sends pause, resume, cancel and answers here); their summary says in plain
words that the transfer stops when the client detaches or the link drops.

The journal (``conmux.journal``, in ``<state dir>/xfer``, 0600, locked with
``flock`` while the job lives): a header (hosts, sources, target, options), a
record per finished entry; a client that dies leaves it unfinished and the
next client offers the job as "interrupted". Resume scans again and skips
the entries the journal holds; a file that was in flight starts over (no
offset inside a file: the temporary file of the write goes with the link).

Names are data. A name from a listing becomes a path component only when it
is one: not empty, at most 255 bytes, no ``/``, no NUL, not ``.`` or ``..``;
whatever else a (possibly hostile) host lists is skipped and reported, so the
target is never left. A symbolic link of the source tree is created as a link
only when its target is relative and stays inside the item being copied
(the same test the archive extract uses); a link that leaves the tree is
copied as the file it points to, a link to a folder or to nothing is
skipped with a note. A target that is a symbolic link is never written
through.

Not kept by this copy: times and ownership (the mode is), hard links, sparse
holes (the bytes are copied as they read).
"""
import errno
import os
import posixpath
import time

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import fm_model as M
from conmux import journal
from conmux import paths
from conmux import proto as P

__all__ = ["XferManager", "XferJob", "Endpoint", "edit_copy", "safe_name", "link_ok"]

#: bytes of one read or write (the most FS_READ answers)
CHUNK = P.FS_READ_MAX
#: reads in flight per file
DEPTH = 4
#: unacknowledged write bytes per file
WBUF = 4 * CHUNK
#: files in flight
CONCURRENT = 4
#: entries of a plan (more: the job refuses)
MAX_PLAN = 500000
#: bytes of a name
NAME_MAX = 255
#: seconds between two repaints of the jobs table for progress
REPAINT = 0.1
#: records between two fsyncs of the journal
SYNC_EVERY = 64

OVERWRITE = [("ask", "ask"), ("overwrite", "overwrite"), ("skip", "skip"), ("newer", "newer"),
             ("rename", "rename")]
VERIFY = [("size", "size"), ("sha256", "sha256")]
STOPS = "host to host: runs in this client and stops when it detaches or the link drops; r resumes"


def safe_name(name):
    """True when ``name`` (bytes of a listing) may be one component of a path
    we create: a name is data, never a path."""
    return (isinstance(name, bytes) and 0 < len(name) <= NAME_MAX and b"/" not in name
            and b"\0" not in name and name not in (b".", b".."))


def link_ok(rel_link, target):
    """May the link at ``rel_link`` (bytes, relative to the root of the item
    being copied, the item itself being ``b""``) with text ``target`` be
    created as a link? Relative, no NUL, and the target stays inside the
    item (after ``normpath``)."""
    if not target or b"\0" in target or target.startswith(b"/"):
        return False
    base = posixpath.dirname(rel_link)
    joined = posixpath.normpath(posixpath.join(base, target))
    return not (joined == b".." or joined.startswith(b"../") or joined.startswith(b"/"))


def _err(res):
    if isinstance(res, dict):
        return res.get("message") or res.get("error") or "failed"
    return str(res)


def _vis(b):
    return CF.vis(M.b2s(b) if isinstance(b, bytes) else str(b))


# ---- one side ------------------------------------------------------------------------------

class Endpoint(object):
    """One end of a transfer: this client's own server (``rhost`` None) or a
    ``RemoteHost``. Every request goes over that side's ``FsLink``; the
    callbacks run when the answer arrives (never when the link is lost)."""

    def __init__(self, fmc, rhost=None):
        self.fmc = fmc
        self.rhost = rhost

    @property
    def link(self):
        return self.rhost.link if self.rhost is not None else self.fmc.link

    @property
    def jobs(self):
        return self.rhost.jobs if self.rhost is not None else self.fmc.jobs

    @property
    def up(self):
        if self.rhost is not None:
            return self.rhost.up
        conn = self.fmc.app.conn
        return conn is not None and not conn.closed

    @property
    def label(self):
        return self.rhost.host if self.rhost is not None else "this machine"

    def spec(self):
        return None if self.rhost is None else {"host": self.rhost.host, "server": self.rhost.server}

    # ---- requests -------------------------------------------------------------------
    def stat(self, path, cb, follow=False):
        """``cb(ok, result)``: the stat (``type``, ``mode``, ``size``, ``mtime_ns``, ``target``
        of a link ...) or the error."""
        k = P.ST_STAT if follow else P.ST_LSTAT
        link = self.link
        link.send(P.FS_STAT, lambda req: P.encode_fs_stat(req, path, k), link.result(cb))

    def read(self, path, off, n, cb):
        """``cb(ok, size, mtime_ns, offset, data or the error dict)``."""
        link = self.link

        def got(mtype, d):
            if mtype == P.FS_DATA:
                cb(True, d[1], d[2], d[3], d[4])
            else:
                cb(False, 0, 0, 0, d[1] if mtype == P.FS_RESULT else {"error": "failed"})
        link.send(P.FS_READ, lambda req: P.encode_fs_read(req, path, off, n), got)

    def begin(self, path, data, flags, mode, cb):
        """FS_WRITE begin; returns the write handle (the request id), or None
        when it could not be sent."""
        link = self.link
        box = []

        def build(req):
            box.append(req)
            return P.encode_fs_write_begin(req, path, data, flags, mode)
        if not link.send(P.FS_WRITE, build, link.result(cb)):
            return None
        return box[0]

    def data(self, handle, data, cb):
        link = self.link
        link.send(P.FS_WRITE, lambda req: P.encode_fs_write_data(req, handle, data),
                  link.result(cb))

    def commit(self, handle, cb):
        link = self.link
        link.send(P.FS_WRITE, lambda req: P.encode_fs_write_commit(req, handle), link.result(cb))

    def abort(self, handle):
        link = self.link
        link.send(P.FS_WRITE, lambda req: P.encode_fs_write_abort(req, handle))

    def mkdir(self, path, mode, cb):
        link = self.link
        link.send(P.FS_WRITE, lambda req: P.encode_fs_mkdir(req, path, mode), link.result(cb))


class DirScan(object):
    """A directory listing taken whole: ``cb(rows)`` with ``[(name bytes, type,
    flags, mode, size, mtime_ns)]`` once every stat is in, or ``cb(None,
    error)``. Registers as the listing of its link (``listing_event``)."""

    def __init__(self, ep, path, cb):
        self.ep, self.path, self.cb = ep, path, cb
        self.lid = None
        self.version = 0
        self.total = 0
        self.rows = {}
        self.asked = False
        self.finished = False
        link = ep.link
        link.send(P.FS_LIST, lambda req: P.encode_fs_open(req, path, P.SORT_UNSORTED, 0),
                  link.result(self._opened))

    def _opened(self, ok, res):
        if not ok:
            self._end(None, res)
            return
        link = self.ep.link
        self.lid, self.version, self.total = res["listing"], res["version"], res["total"]
        link.listings[self.lid] = self
        if res.get("state") == P.LS_DONE or not self.total:
            self._fetch()                       # (an empty folder reports no further event)

    def listing_event(self, version, total, statted, nraw, state):
        if self.finished or self.lid is None:
            return
        if version != self.version:
            self.version = version
            self.rows.clear()
            self.asked = False
        self.total = total
        if state == P.LS_DONE and not self.asked:
            self._fetch()

    def _fetch(self):
        self.asked = True
        link = self.ep.link
        lid, ver = self.lid, self.version
        if self.total == 0:
            self._end([])
            return
        for first in range(0, self.total, P.MAX_WINDOW):
            cnt = min(P.MAX_WINDOW, self.total - first)
            link.send(P.FS_LIST, lambda req, f=first, c=cnt: P.encode_fs_window(req, lid, f, c),
                      self._rows)

    def _rows(self, mtype, d):
        if self.finished:
            return
        if mtype != P.FS_ROWS:
            self._end(None, d[1] if mtype == P.FS_RESULT else {"error": "failed"})
            return
        _req, lid, version, total, state, first, rows = d
        if version != self.version:
            return                              # an older order: the new one is asked for
        for j, r in enumerate(rows):
            self.rows[first + j] = r
        if len(self.rows) >= self.total:
            self._end([self.rows[k] for k in sorted(self.rows)])

    def _end(self, rows, err=None):
        if self.finished:
            return
        self.finished = True
        link = self.ep.link
        if self.lid is not None:
            link.listings.pop(self.lid, None)
            lid = self.lid
            link.send(P.FS_LIST, lambda req: P.encode_fs_close(req, lid))
        if rows is None:
            self.cb(None, err or {"error": "failed"})
        else:
            self.cb(rows, None)


# ---- the plan ------------------------------------------------------------------------------

class Entry(object):
    __slots__ = ("kind", "idx", "rel", "size", "mode", "mtime_ns", "extra")

    def __init__(self, kind, idx, rel, size=0, mode=0, mtime_ns=0, extra=None):
        self.kind, self.idx, self.rel = kind, idx, rel
        self.size, self.mode, self.mtime_ns, self.extra = size, mode, mtime_ns, extra


def _join(root, rel):
    """``root`` + "/" + ``rel`` (bytes); either may be empty."""
    if not rel:
        return root
    if not root:
        return rel
    return root + b"/" + rel


class _FileTask(object):
    """One file in flight: reads ahead, writes behind (see the module text)."""

    def __init__(self, job, entry, force=False, dst=None):
        self.job = job
        self.e = entry
        self.src = job.src_path(entry)
        self.dst = dst if dst is not None else job.dst_path(entry)
        self.force = force
        self.alive = True
        self.waiting = None             # id of the question this file waits for
        self.gen = 0
        self.handle = None
        self._reset()

    def _reset(self):
        self.gen += 1
        self.next_off = 0
        self.reads = 0
        self.arrived = {}
        self.write_off = 0
        self.sent = 0
        self.acked = 0
        self.committed = False
        self.begun = False

    # ---- reading --------------------------------------------------------------------
    def fill(self):
        job = self.job
        e = self.e
        while (self.alive and self.waiting is None and not job.stopped
               and self.reads < DEPTH and self.sent - self.acked < WBUF
               and (self.next_off < e.size or self.next_off == 0)):
            off = self.next_off
            n = min(CHUNK, e.size - off)
            self.next_off = off + max(n, 1) if n > 0 else 1
            self.reads += 1
            gen = self.gen
            job.src.read(self.src, off, n,
                         lambda ok, size, mt, o, data, off=off, gen=gen, n=n:
                         self._got(gen, off, n, ok, size, data))

    def _got(self, gen, off, n, ok, size, data):
        if gen != self.gen or not self.alive:
            return
        self.reads -= 1
        if not ok:
            self.fail(data.get("error", "failed"), data.get("message") or "read failed")
            return
        if size != self.e.size or len(data) != n:
            self.fail("changed", "the file changed while it was copied")
            return
        self.arrived[off] = data
        self._drain()

    # ---- writing --------------------------------------------------------------------
    def _drain(self):
        e = self.e
        while self.write_off in self.arrived and self.alive:
            off = self.write_off
            data = self.arrived.pop(off)
            self.write_off = off + max(len(data), 1) if data else 1
            last = off + len(data) >= e.size
            self.sent += len(data)
            gen = self.gen
            dst = self.job.dst
            if off == 0:
                flags = P.WF_FORCE if self.force else P.WF_EXCL
                if last:
                    flags |= P.WF_COMMIT
                self.handle = dst.begin(self.dst, data, flags, e.mode & 0o7777,
                                        lambda ok, res, gen=gen, n=len(data), last=last:
                                        self._began(gen, ok, res, n, last))
                if self.handle is None:
                    self.alive = False
                    return
                self.begun = True
                if last and not e.size:
                    pass
            else:
                dst.data(self.handle, data, lambda ok, res, gen=gen, n=len(data):
                         self._wrote(gen, ok, res, n))
                if last:
                    self._send_commit(gen)
        self.fill()

    def _send_commit(self, gen):
        self.job.dst.commit(self.handle, lambda ok, res, gen=gen: self._committed(gen, ok, res))

    def _began(self, gen, ok, res, n, last):
        if gen != self.gen or not self.alive:
            return
        if not ok:
            if res.get("error") == "exists" and not self.force:
                self.begun = False
                self.job.conflict(self)
            else:
                self.begun = False
                self.fail(res.get("error", "failed"), res.get("message") or "write failed")
            return
        self.acked += n
        self.job.add_bytes(n)
        if last:
            if self.e.size and "written" in res:
                pass
            self._finished(res)
            return
        self.fill()

    def _wrote(self, gen, ok, res, n):
        if gen != self.gen or not self.alive:
            return
        if not ok:
            self.fail(res.get("error", "failed"), res.get("message") or "write failed")
            return
        self.acked += n
        self.job.add_bytes(n)
        self.fill()

    def _committed(self, gen, ok, res):
        if gen != self.gen or not self.alive:
            return
        if not ok:
            self.fail(res.get("error", "failed"), res.get("message") or "commit failed")
            return
        self._finished(res)

    def _finished(self, res):
        if res.get("size", self.e.size) != self.e.size:
            self.fail("size", "the copy has %s bytes, the original %s"
                      % (res.get("size"), self.e.size))
            return
        self.committed = True
        self.alive = False
        self.job.file_done(self)

    # ---- ending ---------------------------------------------------------------------
    def fail(self, code, message):
        if not self.alive:
            return
        self.alive = False
        self.gen += 1
        if self.handle is not None and self.begun and not self.committed:
            self.job.dst.abort(self.handle)
        self.job.file_failed(self, code, message)

    def abort(self):
        """The job stops: the temporary file goes."""
        was = self.alive
        self.alive = False
        self.gen += 1
        if was and self.handle is not None and self.begun and not self.committed:
            self.job.dst.abort(self.handle)

    def restart(self, force=False, dst=None):
        """After an answer: the file starts over."""
        if self.handle is not None and self.begun and not self.committed:
            self.job.dst.abort(self.handle)
        self.force = force
        if dst is not None:
            self.dst = dst
        self.waiting = None
        self.alive = True
        self._reset()
        self.fill()


# ---- the job ---------------------------------------------------------------------------------

class XferJob(object):
    """One transfer (see the module text). ``sources``: bytes paths on
    ``src``; ``target``: a bytes path on ``dst``."""

    def __init__(self, mgr, jid, src, dst, sources, target, opts, move=False, journal_path=None):
        self.mgr = mgr
        self.app = mgr.app
        self.id = jid
        self.src, self.dst = src, dst
        self.sources = list(sources)
        self.target = target
        self.opts = dict(opts)
        self.move = move
        self.state = "queued"
        self.created = time.time()
        self.started = None
        self.ended = None
        self.message = STOPS
        self.files = self.files_total = 0
        self.bytes = self.bytes_total = 0
        self.errors = self.skipped = 0
        self.error_list = []
        self.current = ""
        self.speed = 0.0
        self.eta = None
        self.questions = []
        self.policy = {}                    # question type -> answer, set by "apply to all"
        self.paused = False
        self.stopped = True                 # nothing may start (not running)
        self.plan = []
        self.pos = 0
        self.tasks = []
        self.dir_wait = False
        self.dst_roots = []
        self.bad_dirs = []
        self.done_set = None
        self.jr = None
        self.jpath = journal_path
        self.records = 0
        self.last_paint = 0.0
        self.last_t = None
        self.last_b = 0
        self.qn = 0
        self.scan_stack = []
        self.item_ok = []
        self.keep = []                      # move: items whose source stays (something was skipped)
        self.skips = set()                  # (idx, rel) of files an answer or the option skipped
        self.renamed = {}                   # (idx, rel) -> target path after the answer "rename"
        self.note = ""                      # what the final message must say besides the errors
        self.after_scan = self._scanned
        self.sum = self._new_summary()
        self.gen = 0                        # bumped when a scan or run is abandoned
        self.on_end = None                  # fn(job) when the job ended (F4: edit the copy)
        self.fresh = set()                  # (idx, rel) of folders this job made
        self.qtask = {}                     # question id -> the file task that waits

    # ---- paths ------------------------------------------------------------------------
    def src_path(self, e):
        return _join(self.sources[e.idx], e.rel)

    def dst_path(self, e):
        return _join(self.dst_roots[e.idx], e.rel)

    # ---- the table entry ------------------------------------------------------------------
    def _new_summary(self):
        return {"job": self.id, "op": "move" if self.move else "copy", "state": self.state,
                "sources": [M.b2s(s) for s in self.sources], "target": M.b2s(self.target),
                "questions": [], "host": "%s -> %s" % (self.src.label, self.dst.label),
                "xfer": True, "created": self.created}

    def summary(self):
        s = self.sum
        s.update(state=self.state, files=self.files, files_total=self.files_total,
                 bytes=self.bytes, bytes_total=self.bytes_total, errors=self.errors,
                 skipped=self.skipped, current=self.current, speed=self.speed, eta=self.eta,
                 questions=list(self.questions), message=self.message, started=self.started,
                 ended=self.ended)
        return s

    def publish(self, force=False):
        """The jobs panel shows the counters now, or at most every ``REPAINT``
        seconds (progress): the summary in the table is updated in place."""
        now = time.monotonic()
        if not force and now - self.last_paint < REPAINT:
            return
        self.last_paint = now
        self.summary()
        self.app.fm.jobs.changed()

    def set_state(self, state):
        """A new state: a new summary dict goes into the table, so the jobs
        client sees the change from the old one (toasts, the questions)."""
        if state == self.state:
            return
        old = self.state
        self.state = state
        if state in CJ.ENDED and old not in CJ.ENDED:
            self.ended = time.time()
        self.sum = dict(self.sum)
        s = self.summary()
        jobs = self.app.fm.jobs
        jobs._set(s)
        self.last_paint = time.monotonic()
        jobs.changed()
        jobs.update_watch()
        jobs.maybe_dialog()

    # ---- progress -------------------------------------------------------------------------
    def add_bytes(self, n):
        self.bytes += n
        now = time.monotonic()
        if self.last_t is None:
            self.last_t, self.last_b = now, self.bytes - n
        dt = now - self.last_t
        if dt >= 0.25:
            inst = (self.bytes - self.last_b) / dt
            self.speed = inst if not self.speed else 0.6 * self.speed + 0.4 * inst
            self.last_t, self.last_b = now, self.bytes
            if self.speed > 0 and self.bytes_total:
                self.eta = max(0.0, (self.bytes_total - self.bytes) / self.speed)
        self.publish()

    # ---- starting ---------------------------------------------------------------------------
    def begin(self, resume=False):
        """Scan the sources, then run."""
        if self.state in CJ.ENDED and not resume:
            return
        self.gen += 1
        self.stopped = False
        self.paused = False
        self.started = self.started or time.time()
        self.plan = []
        self.pos = 0
        self.tasks = []
        self.files = self.files_total = self.errors = self.skipped = 0
        self.bytes = self.bytes_total = 0
        self.error_list = []
        self.item_ok = [True] * len(self.sources)
        self.keep = [False] * len(self.sources)
        self.skips = set()
        self.renamed = {}
        self.note = ""
        self.after_scan = self._scanned
        self.bad_dirs = []
        self.done_set = None
        if resume and self.jpath is not None:
            try:
                self.done_set = journal.load(self.jpath)
            except (OSError, ValueError):
                self.done_set = None
        self.message = STOPS
        self.ended = None
        self.set_state("scanning")
        if not self._open_journal(resume):
            return
        self._scan_targets()

    def _open_journal(self, resume):
        try:
            d = self.mgr.dir()
            if self.jr is not None:
                self.jr.close()
                self.jr = None
            if resume and self.jpath is not None and self.jpath.endswith(journal.DONE_SUFFIX):
                new = self.jpath[:-len(journal.DONE_SUFFIX)] + journal.SUFFIX
                os.rename(self.jpath, new)          # a cancelled transfer is taken up again
                self.jpath = new
                self.done_set = journal.load(new)
            if resume and self.jpath is not None and os.path.exists(self.jpath):
                st = self.done_set
                self.jr = journal.Journal.reopen(self.jpath, st.valid if st is not None
                                                 else journal.scan_end(self.jpath))
            else:
                header = {"op": "xfer", "id": self.id, "src": self.src.spec(),
                          "dst": self.dst.spec(),
                          "sources": [M.b2s(s) for s in self.sources],
                          "target": M.b2s(self.target), "move": self.move, "opts": self.opts,
                          "created": self.created}
                self.jr = journal.Journal.create(d, self._jname(), header)
                self.jpath = self.jr.path
            self.mgr.lock(self.jr)
        except (OSError, paths.PathError) as e:
            self.fail_job("the transfer journal cannot be written: %s" % getattr(e, "strerror", e))
            return False
        return True

    def _jname(self):
        return self.id.replace(":", "-")

    # ---- the target ------------------------------------------------------------------------
    def _scan_targets(self):
        """Is ``target`` a folder (copy into it) or a new name (one source)?"""
        gen = self.gen

        def got(ok, res):
            if gen != self.gen:
                return
            if ok and res.get("type") == "dir":
                self.dst_roots = [_join(self.target, posixpath.basename(s.rstrip(b"/")) or b"root")
                                  for s in self.sources]
            elif ok:
                self.fail_job("the target %s exists and is not a folder" % _vis(self.target))
                return
            elif len(self.sources) == 1 and res.get("error") == "not-found":
                self.dst_roots = [self.target]
            elif res.get("error") == "not-found":
                self.fail_job("the target folder %s does not exist" % _vis(self.target))
                return
            else:
                self.fail_job("the target %s: %s" % (_vis(self.target), _err(res)))
                return
            for r in self.dst_roots:
                if not r or not r.startswith(b"/"):
                    self.fail_job("the target is not an absolute path")
                    return
            self._scan_sources()
        self.dst.stat(self.target, got, follow=True)

    # ---- scanning ----------------------------------------------------------------------------
    def _scan_sources(self):
        self.scan_stack = []
        self._scan_item(0)

    def _scan_item(self, idx):
        gen = self.gen
        if idx >= len(self.sources):
            self.after_scan()
            return
        if not self.item_ok[idx] or self.keep[idx]:     # the second look of a move: it stays anyway
            self._scan_item(idx + 1)
            return

        def got(ok, res):
            if gen != self.gen:
                return
            if not ok:
                self._entry_error(idx, b"", res.get("error", "failed"), _err(res))
                self._scan_item(idx + 1)
                return
            t = res.get("type")
            if t == "dir":
                self._add(Entry("dir", idx, b"", 0, res.get("mode", 0o755) & 0o7777))
                self._scan_dir(idx, b"", lambda: self._scan_item(idx + 1))
            elif t == "file":
                self._add(Entry("file", idx, b"", res.get("size", 0), res.get("mode", 0o644) & 0o7777,
                                res.get("mtime_ns", 0)))
                self._scan_item(idx + 1)
            else:
                self._entry_error(idx, b"", "special", "not a regular file or folder (%s)" % t)
                self._scan_item(idx + 1)
        self.src.stat(self.sources[idx], got, follow=True)

    def _scan_dir(self, idx, rel, then):
        gen = self.gen
        path = _join(self.sources[idx], rel)

        def got(rows, err):
            if gen != self.gen:
                return
            if rows is None:
                self._entry_error(idx, rel, err.get("error", "failed"), _err(err))
                then()
                return
            subdirs = []
            links = []
            for name, etype, flags, mode, size, mtime in sorted(rows):
                if not safe_name(name):
                    self._entry_error(idx, _join(rel, name[:60]), "bad-name",
                                      "the name %s is not one component of a path: not copied"
                                      % CF.vis(M.b2s(name[:80])))
                    continue
                r = _join(rel, name)
                if flags & (P.RF_NOSTAT | P.RF_GONE | P.RF_ERROR):
                    self._entry_error(idx, r, "stat", "cannot be read")
                    continue
                if etype == P.T_DIR:
                    self._add(Entry("dir", idx, r, 0, mode & 0o7777))
                    subdirs.append(r)
                elif etype == P.T_FILE:
                    self._add(Entry("file", idx, r, size, mode & 0o7777, mtime))
                elif etype == P.T_LINK:
                    links.append(r)
                else:
                    self._entry_error(idx, r, "special", "not a regular file or folder: skipped",
                                      skipped=True)
                if len(self.plan) > MAX_PLAN:
                    self.fail_job("more than %d entries: too many for a transfer between hosts "
                                  "(pack them and copy the archive)" % MAX_PLAN)
                    return
            self._scan_links(idx, links, lambda: self._scan_subdirs(idx, subdirs, then))
        DirScan(self.src, path, got)

    def _scan_subdirs(self, idx, subdirs, then):
        gen = self.gen

        def step(i):
            if gen != self.gen:
                return
            if i >= len(subdirs):
                then()
                return
            self._scan_dir(idx, subdirs[i], lambda: step(i + 1))
        step(0)

    def _scan_links(self, idx, links, then):
        gen = self.gen

        def step(i):
            if gen != self.gen:
                return
            if i >= len(links):
                then()
                return
            rel = links[i]

            def got(ok, res):
                if gen != self.gen:
                    return
                if not ok:
                    self._entry_error(idx, rel, res.get("error", "failed"), _err(res))
                    step(i + 1)
                    return
                target = M.s2b(res.get("target", ""))
                if link_ok(rel, target):
                    self._add(Entry("link", idx, rel, 0, 0, 0, target))
                    step(i + 1)
                    return
                # leaves the tree (or is absolute): the file it points to is copied; a folder or
                # nothing is skipped
                def got2(ok2, res2):
                    if gen != self.gen:
                        return
                    if ok2 and res2.get("type") == "file":
                        self._add(Entry("file", idx, rel, res2.get("size", 0),
                                        res2.get("mode", 0o644) & 0o7777, res2.get("mtime_ns", 0)))
                    else:
                        self._entry_error(idx, rel, "link",
                                          "the link %s leaves the folder (or points to a folder or "
                                          "to nothing): not copied" % CF.vis(M.b2s(rel[-80:])),
                                          skipped=True)
                    step(i + 1)
                self.src.stat(_join(self.sources[idx], rel), got2, follow=True)
            self.src.stat(_join(self.sources[idx], rel), got)
        step(0)

    def _add(self, e):
        self.plan.append(e)
        if e.kind == "file":
            self.files_total += 1
            self.bytes_total += e.size
        self.current = "scanning: %d entries" % len(self.plan)
        self.publish()

    def _entry_error(self, idx, rel, code, message, skipped=False):
        """Something of the source could not become an entry."""
        if skipped:
            self.skipped += 1
        else:
            self.errors += 1
        self.item_ok[idx] = False
        path = M.b2s(_join(self.sources[idx], rel)) if rel is not None else ""
        if len(self.error_list) < CJ.KEEP_ERRORS:
            self.error_list.append((path, code, message))
        jobs = self.app.fm.jobs
        jobs.errors[self.id] = list(self.error_list)

    def _scanned(self):
        if not self.plan and not self.errors and not self.skipped:
            self.fail_job("nothing to copy")
            return
        self.set_state("running")
        self.pos = 0
        self.pump()

    # ---- running ------------------------------------------------------------------------------
    def _done_before(self, e):
        d = self.done_set
        return d is not None and d.has(e.idx, self._jkey(e))

    @staticmethod
    def _jkey(e):
        """The journal's name of an entry. A file carries its size and time
        (after a NUL, which no path holds): one that changed between two runs
        is not the one that was copied, so a resume copies it again."""
        if e.kind != "file":
            return e.rel
        return e.rel + b"\0%d.%d" % (e.size, e.mtime_ns)

    def pump(self):
        """Start what may start: directories one at a time (before what is
        in them), files up to ``CONCURRENT``."""
        if self.state in CJ.ENDED or self.stopped:
            return
        gen = self.gen
        for t in list(self.tasks):
            t.fill()
        while (not self.paused and not self.dir_wait and self.pos < len(self.plan)
               and len([t for t in self.tasks if t.alive]) < CONCURRENT):
            if gen != self.gen:
                return
            e = self.plan[self.pos]
            self.pos += 1
            if self._under_bad_dir(e):
                self.skipped += 1
                self.item_ok[e.idx] = False
                continue
            if self._done_before(e):
                self._count_before(e)
                continue
            if e.kind == "dir":
                self._make_dir(e)
            elif e.kind == "file":
                t = _FileTask(self, e, force=self.opts.get("overwrite") == "overwrite")
                self.tasks.append(t)
                self.current = _vis(self.src_path(e))
                if self.opts.get("overwrite") == "newer" or self._merged(e):
                    self._precheck(t)
                else:
                    t.fill()
            elif e.kind == "link":
                self._make_link(e)
        self.publish()
        self._maybe_finish()

    def _under_bad_dir(self, e):
        for idx, rel in self.bad_dirs:
            if e.idx == idx and (e.rel == rel or e.rel.startswith(rel + b"/") or not rel):
                return True
        return False

    def _count_before(self, e):
        if e.kind == "file":
            self.files += 1
            self.bytes += e.size

    def _make_dir(self, e):
        gen = self.gen
        path = self.dst_path(e)
        self.dir_wait = True

        def got(ok, res):
            if gen != self.gen:
                return
            if ok:
                self._dir_ready(e, fresh=True)
            elif res.get("error") == "exists":
                def got2(ok2, res2):
                    if gen != self.gen:
                        return
                    if ok2 and res2.get("type") == "dir":
                        self._dir_ready(e)          # a real folder: merge into it
                    else:
                        self._dir_failed(e, "exists", "%s exists and is not a folder"
                                         % _vis(path))
                self.dst.stat(path, got2)
            else:
                self._dir_failed(e, res.get("error", "failed"), _err(res))
        self.dst.mkdir(path, (e.mode & 0o7777) or 0o755, got)

    def _dir_ready(self, e, fresh=False):
        self.dir_wait = False
        if fresh:
            self.fresh.add((e.idx, e.rel))
        self._record(e, journal.K_COPIED)
        self.pump()

    def _dir_failed(self, e, code, message):
        self.dir_wait = False
        self.bad_dirs.append((e.idx, e.rel))
        self._entry_error(e.idx, e.rel, code, message)
        self.pump()

    def _make_link(self, e):
        """A link whose target stays inside the item: a ``symlink`` job on the
        side that receives it."""
        gen = self.gen
        path = M.b2s(self.dst_path(e))
        spec = {"op": "symlink", "target": path, "options": {"link_to": M.b2s(e.extra)}}
        self.dir_wait = True

        def done(ok, message, jid=None):
            if gen != self.gen:
                return
            self.dir_wait = False
            if ok:
                self._record(e, journal.K_LINKED)
            else:
                self._entry_error(e.idx, e.rel, "link", message or "the link was not made")
            self.pump()
        if not self.dst.up or not self.dst.jobs.available:
            done(False, "no job host to make the link")
            return
        from conmux import client_remote as CR
        CR.job_once(self.dst.jobs, spec, done)

    def _merged(self, e):
        """Does the file go into a folder that was there before (not made by
        this job)? Then its name may be a symbolic link."""
        if not e.rel:
            return True
        parent = posixpath.dirname(e.rel)
        return (e.idx, parent) not in self.fresh

    def _precheck(self, t):
        """Look at the target first (``lstat``): a symbolic link is never
        written through; with "newer" an equal or newer target is kept."""
        gen = self.gen

        def got(ok, res):
            if gen != self.gen or not t.alive:
                return
            if ok and res.get("type") == "link":
                t.fail("symlink", "the target is a symbolic link: not written through")
                return
            if ok and self.opts.get("overwrite") == "newer":
                if res.get("mtime_ns", 0) >= t.e.mtime_ns:
                    self._skip(t)
                    return
                t.force = True
            t.fill()
        self.dst.stat(t.dst, got)

    # ---- results of a file ---------------------------------------------------------------------
    def file_done(self, t):
        self.files += 1
        self._record(t.e, journal.K_COPIED, t.e.size)
        self.tasks = [x for x in self.tasks if x is not t]
        self.publish()
        self.pump()

    def file_failed(self, t, code, message):
        self.tasks = [x for x in self.tasks if x is not t]
        self._entry_error(t.e.idx, t.e.rel, code, message)
        self.pump()

    def _skip(self, t):
        self.tasks = [x for x in self.tasks if x is not t]
        self.skipped += 1
        self.files += 1
        self.bytes += t.e.size
        self.skips.add((t.e.idx, t.e.rel))
        if self.move:
            # the source of a file that was not copied stays; not in the
            # journal, so that a resume asks (and keeps it) again
            self.keep[t.e.idx] = True
        else:
            self._record(t.e, journal.K_SKIPPED, t.e.size)
        self.pump()

    def _record(self, e, kind, size=0):
        jr = self.jr
        if jr is None:
            return
        try:
            jr.done(e.idx, self._jkey(e), kind, size)
            self.records += 1
            if self.records % SYNC_EVERY == 0:
                jr.sync()
        except OSError:
            pass

    # ---- questions ------------------------------------------------------------------------------
    def conflict(self, t):
        """The file exists on the target: ask (or apply what was chosen for
        all)."""
        pol = self.opts.get("overwrite", "ask")
        ans = self.policy.get("exists") or (pol if pol in ("overwrite", "skip", "rename", "newer")
                                           else None)
        if ans is not None:
            self._apply(t, ans, None)
            return
        gen = self.gen
        qid = "q%d" % self._next_q()
        t.waiting = qid

        def got(ok, res):
            if gen != self.gen:
                return
            if ok and res.get("type") == "link":
                t.waiting = None
                t.fail("symlink", "the target is a symbolic link: not written through")
                return
            info = {"source": {"size": t.e.size, "mtime_ns": t.e.mtime_ns}}
            if ok:
                info["target"] = {"size": res.get("size"), "mtime_ns": res.get("mtime_ns")}
            q = {"job": self.id, "question": qid, "type": "exists",
                 "path": M.b2s(self.src_path(t.e)), "target": M.b2s(t.dst),
                 "choices": ["overwrite", "skip", "rename", "newer", "cancel"], "info": info}
            self.questions.append(q)
            self.qtask[qid] = t
            self.set_state("waiting")
            self.publish(True)
        self.dst.stat(t.dst, got)

    def _next_q(self):
        self.qn += 1
        return self.qn

    def answer(self, jid, q, answer, all_=False, name=None):
        found = None
        for x in self.questions:
            if x.get("question") == q.get("question"):
                found = x
        if found is None:
            return
        self.questions.remove(found)
        t = self.qtask.pop(found.get("question"), None)
        if all_ and answer in ("overwrite", "skip", "newer"):
            self.policy["exists"] = answer
        if self.state == "waiting" and not self.questions:
            self.set_state("running")
        if answer == "cancel":
            self.cancel()
            return
        if t is not None and t in self.tasks:
            self._apply(t, answer, name)
        self.publish(True)
        self.pump()

    def _apply(self, t, answer, name):
        if answer == "overwrite":
            t.restart(force=True)
        elif answer == "skip":
            t.abort()
            self._skip(t)
        elif answer == "newer":
            t.waiting = None
            if t.handle is not None and t.begun:
                self.dst.abort(t.handle)
            t.alive = True
            t._reset()
            self.opts_newer_for(t)
        elif answer == "rename":
            new = name.encode("utf-8", "surrogateescape") if isinstance(name, str) and name \
                else self._unique(t.dst)
            if not safe_name(new):
                new = self._unique(t.dst)
            dst = posixpath.dirname(t.dst) + b"/" + new
            if t.e.rel:
                self.renamed[(t.e.idx, t.e.rel)] = dst
            else:
                self.dst_roots[t.e.idx] = dst
            t.restart(force=False, dst=dst)
        else:
            t.restart(force=False)

    def opts_newer_for(self, t):
        saved = self.opts.get("overwrite")
        self.opts["overwrite"] = "newer"
        try:
            self._precheck(t)
        finally:
            self.opts["overwrite"] = saved

    @staticmethod
    def _unique(path):
        d, base = posixpath.split(path)
        return base + b".%d" % int(time.time() * 1000 % 100000)

    # ---- the end -----------------------------------------------------------------------------------
    def _maybe_finish(self):
        if self.state in CJ.ENDED or self.stopped or self.dir_wait:
            return
        if self.pos < len(self.plan) or any(t.alive or t.waiting for t in self.tasks):
            return
        if self.questions:
            return
        self.stopped = True
        if self.opts.get("verify") == "sha256" and self.files:
            self.set_state("running")
            self.current = "verifying with sha256 on both sides"
            self.publish(True)
            self._verify()
            return
        self._after_verify()

    def _after_verify(self):
        if self.move:
            self._delete_sources()
            return
        self._finish()

    def _finish(self):
        self.stopped = True
        jr, self.jr = self.jr, None
        state = "done" if (self.files or not self.errors) else "failed"
        if self.errors and not self.files:
            state = "failed"
            self.message = "nothing could be copied (%d errors)" % self.errors
        else:
            self.message = ("%d files with errors (see the details: Enter)" % self.errors) \
                if self.errors else ""
            if self.note:
                self.message = "; ".join(x for x in (self.note, self.message) if x)
        self.speed = 0.0
        self.eta = None
        if jr is not None:
            try:
                jr.finish({"state": state, "files": self.files, "bytes": self.bytes,
                           "errors": self.errors})
            except OSError:
                pass
        self.mgr.unlock_path(self.jpath)
        self.set_state(state)
        self.publish(True)
        self.mgr.job_ended(self)

    def fail_job(self, message):
        self.stopped = True
        for t in self.tasks:
            t.abort()
        self.tasks = []
        self.message = message
        jr, self.jr = self.jr, None
        if jr is not None:
            try:
                jr.finish({"state": "failed", "message": message})
            except OSError:
                pass
        self.mgr.unlock_path(self.jpath)
        self.set_state("failed")
        self.publish(True)
        self.mgr.job_ended(self)

    # ---- verify with sha256 ----------------------------------------------------------------------------
    def _verify(self):
        gen = self.gen
        items = [i for i in range(len(self.sources)) if self.item_ok[i]]
        if not items:
            self._after_verify()
            return
        results = {}
        pending = [2]

        def collect(side, ep, roots):
            spec = {"op": "checksum", "sources": [M.b2s(r) for r in roots],
                    "options": {"algo": "sha256", "max_results": 200000}}

            def done(ok, message, jid=None):
                if gen != self.gen:
                    return
                if not ok:
                    self.fail_job("verify: %s" % message)
                    return
                self._rows(ep, jid, roots, lambda rows: finish_side(side, rows))
            if not ep.jobs.available:
                self.fail_job("verify: %s has no job host" % ep.label)
                return
            from conmux import client_remote as CR
            CR.job_once(ep.jobs, spec, done, want_id=True)

        def finish_side(side, rows):
            results[side] = rows
            pending[0] -= 1
            if pending[0] == 0:
                self._compare(items, results)
        collect("src", self.src, [self.sources[i] for i in items])
        collect("dst", self.dst, [self.dst_roots[i] for i in items])

    def _rows(self, ep, jid, roots, cb):
        """All result rows of checksum job ``jid`` (windows of 500)."""
        gen = self.gen
        rows = []

        def step(first):
            def got(ok, res):
                if gen != self.gen:
                    return
                if not ok:
                    self.fail_job("verify: %s" % _err(res))
                    return
                rows.extend(res.get("rows", []))
                nxt = first + len(res.get("rows", []))
                if res.get("rows") and nxt < res.get("kept", 0):
                    step(nxt)
                else:
                    ep.jobs.send(P.JR_CONTROL, {"job": jid, "action": "release"})
                    cb((rows, bool(res.get("truncated"))))
            ep.jobs.control_results(jid, first, 500, got)
        step(0)

    def _compare(self, items, results):
        def table(rows, roots):
            out = {}
            for path, digest, size in rows:
                pb = M.s2b(path)
                for k, r in zip(items, roots):
                    if pb == r or pb.startswith(r + b"/"):
                        out[(k, pb[len(r):])] = digest
                        break
            return out
        (srows, strunc), (drows, dtrunc) = results["src"], results["dst"]
        s = table(srows, [self.sources[i] for i in items])
        d = table(drows, [self.dst_roots[i] for i in items])
        bad = 0
        renamed = {}
        for (k, rel), path in self.renamed.items():
            root = self.dst_roots[k]
            renamed[(k, b"/" + rel)] = (k, path[len(root):])
        skips = set((k, b"/" + rel if rel else b"") for k, rel in self.skips)
        for key, digest in s.items():
            if key in skips:
                continue                        # not copied: the target is another file
            if d.get(renamed.get(key, key)) != digest:
                bad += 1
                self._entry_error(key[0], key[1].lstrip(b"/"), "checksum",
                                  "sha256 differs on the two sides" if renamed.get(key, key) in d
                                  else "missing on the target after the copy")
        if strunc or dtrunc:
            self.note = "sha256 compared %d files only (more than the host keeps rows for)" % len(s)
            if self.move:                       # not all of it was verified as asked
                self.keep = [True] * len(self.sources)
        if bad:
            self.message = "%d files differ by sha256" % bad
            self._add_note(self.message)
        self._after_verify()

    # ---- move: the sources go after the copy is whole ---------------------------------------------------------
    def _delete_sources(self):
        """The delete takes whole trees, so the sources are scanned once more
        first: an item that holds anything that was not copied (new, or
        changed since the scan) stays, as does one with an error or a skipped
        file."""
        if not any(self._movable(i) for i in range(len(self.sources))):
            self._delete_checked()
            return
        plan, self.plan = self.plan, []
        totals = (self.files_total, self.bytes_total)

        def scanned():
            now, self.plan = self.plan, plan
            self.files_total, self.bytes_total = totals
            self.after_scan = self._scanned
            copied = dict(((e.idx, e.rel), e) for e in plan)
            for e in now:
                if not self._same(copied.get((e.idx, e.rel)), e):
                    self._entry_error(e.idx, e.rel, "changed",
                                      "new or changed while the copy ran: the source stays")
            self._delete_checked()
        self.after_scan = scanned
        self._scan_sources()

    def _movable(self, idx):
        return self.item_ok[idx] and not self.keep[idx]

    @staticmethod
    def _same(old, new):
        """Is ``new`` (the second look) the entry that was copied?"""
        if old is None or old.kind != new.kind:
            return False
        if new.kind == "file":
            return (old.size, old.mtime_ns) == (new.size, new.mtime_ns)
        return new.kind == "dir" or old.extra == new.extra

    def _delete_checked(self):
        gen = self.gen
        items = [self.sources[i] for i in range(len(self.sources)) if self._movable(i)]
        stay = len(self.sources) - len(items)
        if stay:
            self._add_note("copied, but %d of %d sources stay (not everything in them was copied)"
                           % (stay, len(self.sources)))
        if not items or not self.src.jobs.available or not self.src.up:
            if items:
                self._add_note("copied, but the sources stay: %s has no job host to delete them"
                               % self.src.label)
            self._finish()
            return
        spec = {"op": "delete", "sources": [M.b2s(s) for s in items], "options": {"trash": False}}

        def done(ok, message, jid=None):
            if gen != self.gen:
                return
            if not ok:
                self._add_note("copied; deleting the sources failed: %s" % message)
            self._finish()
        from conmux import client_remote as CR
        CR.job_once(self.src.jobs, spec, done)

    def _add_note(self, text):
        self.note = "; ".join(x for x in (self.note, text) if x)

    # ---- controls ------------------------------------------------------------------------------------------
    def control(self, jid, action, value=None, cb=None):
        ok, res = True, {}
        if action == "pause":
            if self.state in ("running", "scanning", "waiting"):
                self.paused = True
                self.set_state("paused")
        elif action == "resume":
            if self.state == "paused":
                self.paused = False
                self.set_state("waiting" if self.questions else "running")
                self.pump()
            elif self.state in ("interrupted", "cancelled"):
                self.resume()
        elif action == "cancel":
            self.cancel()
        elif action in ("limit", "unattended"):
            self.app.toast("not for a transfer between hosts (it runs in this client)",
                           "warning", 3)
        elif action in ("release", "results"):
            ok, res = False, {"error": "bad-args", "message": "a transfer keeps no result rows"}
        else:
            ok, res = False, {"error": "bad-args", "message": "unknown action %s" % action}
        self.publish(True)
        if cb is not None:
            res = dict(res)
            res["summary"] = self.summary()
            cb(ok, res)

    def cancel(self):
        if self.state in CJ.ENDED:
            return
        self.gen += 1
        self.stopped = True
        for t in self.tasks:
            t.abort()
        self.tasks = []
        self.questions = []
        jr, self.jr = self.jr, None
        if jr is not None:
            try:
                jr.finish({"state": "cancelled", "files": self.files})
                self.jpath = jr.path
            except OSError:
                pass
        self.mgr.unlock_path(self.jpath)
        self.message = "cancelled: %d of %d files were copied; r takes it up again" % (
            self.files, self.files_total)
        self.set_state("cancelled")
        self.publish(True)
        self.mgr.job_ended(self)

    def interrupt(self, reason):
        """A link of this job ended (or the client is stopping)."""
        if self.state in CJ.ENDED or self.state == "interrupted":
            return
        self.gen += 1
        self.stopped = True
        for t in self.tasks:
            t.abort()
        self.tasks = []
        self.questions = []
        self.speed = 0.0
        self.eta = None
        if self.jr is not None:
            try:
                self.jr.close()
            except OSError:
                pass
            self.jr = None
        self.mgr.unlock_path(self.jpath)
        self.message = "interrupted: %s; r resumes (%d of %d files were copied)" % (
            reason, self.files, self.files_total)
        self.set_state("interrupted")
        self.publish(True)

    def resume(self):
        """After an interruption: connect the hosts again (ssh may ask), scan,
        skip what the journal says is done."""
        if self.state not in ("interrupted", "cancelled"):
            return
        for ep in (self.src, self.dst):
            if ep.rhost is not None and not ep.up:
                if not self.mgr.fmc.remote.ensure(ep.rhost):
                    return
                self.mgr.fmc.remote.host_up(ep.rhost)
        if not (self.src.up and self.dst.up):
            self.app.toast("the connection to %s is not up" % (
                self.src.label if not self.src.up else self.dst.label), "warning", 3)
            return
        self.begin(resume=True)


# ---- the manager ---------------------------------------------------------------------------------------------

class XferManager(object):
    """``app.fm.remote.xfers``: the transfers of this client."""

    def __init__(self, mgr):
        self.remote = mgr
        self.fmc = mgr.fmc
        self.app = mgr.app
        self.jobs = {}
        self.n = 0
        self._dir = None
        self.locks = {}                 # journal path -> fd (flock held while the job lives)
        self.loaded = False

    # ---- the journal directory -------------------------------------------------------------------------------
    def dir(self):
        if self._dir is None:
            self._dir = paths.private_subdir(paths.state_dir(), "xfer")
        return self._dir

    def lock(self, jr):
        try:
            import fcntl
            fcntl.flock(jr.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.locks[jr.path] = jr.fd
        except (ImportError, OSError):
            pass

    def unlock_path(self, path):
        self.locks.pop(path, None)

    # ---- jobs -------------------------------------------------------------------------------------------------
    def new_id(self):
        self.n += 1
        return "x:%d-%d" % (os.getpid(), self.n)

    def endpoint(self, rhost):
        return Endpoint(self.fmc, rhost)

    def start(self, src_host, dst_host, sources, target, opts, move=False, info=None):
        """Start a transfer; returns the job."""
        job = XferJob(self, self.new_id(), self.endpoint(src_host), self.endpoint(dst_host),
                      sources, target, opts, move)
        self.register(job, info)
        job.begin()
        return job

    def register(self, job, info=None):
        self.jobs[job.id] = job
        jobs = self.fmc.jobs
        jobs.forward[job.id] = job
        jobs.own[job.id] = dict(info or {})
        job.sum = job._new_summary()
        jobs.jobs[job.id] = job.summary()

    def job_ended(self, job):
        self.remote.gc()
        cb, job.on_end = job.on_end, None
        if cb is not None:
            cb(job)

    def hosts_busy(self):
        out = set()
        for j in self.jobs.values():
            if j.state not in CJ.ENDED and j.state != "interrupted":
                for ep in (j.src, j.dst):
                    if ep.rhost is not None:
                        out.add(ep.rhost)
        return out

    def link_lost(self, rh, reason):
        for j in list(self.jobs.values()):
            if rh in (j.src.rhost, j.dst.rhost):
                j.interrupt("the link to %s ended" % rh.host)

    def link_up(self, rh):
        n = sum(1 for j in self.jobs.values() if j.state == "interrupted"
                and rh in (j.src.rhost, j.dst.rhost))
        if n:
            self.app.toast("%d interrupted transfer(s): the jobs panel (Alt+F11) resumes them with r"
                           % n, "info", 4)

    # ---- earlier runs ------------------------------------------------------------------------------------------
    def load_interrupted(self):
        """The unfinished journals of earlier clients (not locked: nobody
        runs them) become "interrupted" jobs in the table."""
        if self.loaded:
            return
        self.loaded = True
        d = os.path.join(paths.state_dir_path(), "xfer")
        if not os.path.isdir(d):
            return                      # nothing was ever transferred between hosts
        try:
            journal.remove_old(d)
        except OSError:
            pass
        unfinished, _fin = journal.list_journals(d)
        for p in unfinished:
            hdr = journal.read_header(p)
            if not hdr or hdr.get("op") != "xfer" or p in self.locks:
                continue
            if self._held(p):
                continue
            try:
                src = self._endpoint_of(hdr.get("src"))
                dst = self._endpoint_of(hdr.get("dst"))
                srcs = [M.s2b(s) for s in hdr["sources"]]
                job = XferJob(self, self.new_id(), src, dst, srcs, M.s2b(hdr["target"]),
                              hdr.get("opts") or {}, bool(hdr.get("move")), journal_path=p)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            job.created = hdr.get("created", time.time())
            job.state = "interrupted"
            job.message = "interrupted by an earlier run of the client; r resumes"
            self.register(job)
            job.sum = job._new_summary()
            self.fmc.jobs.jobs[job.id] = job.summary()
        self.fmc.jobs.changed()

    def _endpoint_of(self, spec):
        if spec is None:
            return self.endpoint(None)
        return self.endpoint(self.remote.host_of(spec["host"], spec.get("server", paths.DEFAULT_NAME)))

    @staticmethod
    def _held(path):
        try:
            import fcntl
            fd = os.open(path, os.O_RDONLY)
        except (ImportError, OSError):
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError as e:
                return e.errno in (errno.EWOULDBLOCK, errno.EAGAIN)
            return False
        finally:
            os.close(fd)

    def resume_all(self):
        n = 0
        for j in list(self.jobs.values()):
            if j.state == "interrupted":
                j.resume()
                n += 1
        if not n:
            self.app.toast("no interrupted transfers", "info", 2)

    def stop_all(self, reason="the client is closing"):
        for j in list(self.jobs.values()):
            if j.state not in CJ.ENDED:
                j.interrupt(reason)


# ---- the dialog (F5 / F6 between hosts) --------------------------------------------------------------------------------

def transfer_dialog(ctl, lst, parent, names, move, current_only, other_lst):
    """F5 / F6 with a host on either side: the form, then a streamed job."""
    app = ctl.app
    fmc = ctl.fmc
    mgr = fmc.remote
    st = ctl.state(lst)
    ost = ctl.state(other_lst)
    src_h, dst_h = st.host, ost.host
    for h in (src_h, dst_h):
        if h is not None and not h.up:
            if not mgr.ensure(h):
                return
            mgr.host_up(h)
    verb = "Move" if move else "Copy"
    n = len(names)
    what = CF.vis(names[0]) if n == 1 else "%d items" % n
    other_path = ost.path
    default = M.b2s(other_path) if other_path is not None else "/"
    safe = CF.safe_default(default)
    lines = ["%s %s from %s to %s:" % (verb, what, src_h.host if src_h else "this machine",
                                      dst_h.host if dst_h else "this machine"),
             "A transfer between hosts runs in this client: it stops when the client detaches",
             "or the link drops, and can be resumed from the jobs panel (Alt+F11, r)."]
    if safe != default:
        lines.append("(the other panel's folder has unusual characters: type the target)")
    fields = [
        {"id": "target", "kind": "text", "label": "Target:", "value": safe},
        {"id": "overwrite", "kind": "choice", "label": "If it exists:", "value": "ask",
         "choices": OVERWRITE},
        {"id": "verify", "kind": "choice", "label": "Verify:", "value": "size", "choices": VERIFY},
    ]

    def validate(v):
        t = v["target"].strip()
        if not t:
            return "the target is empty"
        if not t.startswith("/"):
            return "the target is an absolute path on %s" % (dst_h.host if dst_h else "this machine")
        return None
    jobs = fmc.jobs
    jobs.dialog = True
    try:
        vals = CF.run_form(app, verb, fields, lines, validate)
    finally:
        jobs.dialog = False
        jobs.maybe_dialog()
    if vals is None:
        return
    tb = posixpath.normpath(M.s2b(vals["target"].strip()))
    sources = [M.join(parent, M.s2b(x)) for x in names]
    opts = {"overwrite": vals["overwrite"], "verify": vals["verify"]}
    job = mgr.xfer_manager().start(src_h, dst_h, sources, tb, opts, move,
                                   {"pane": ctl.pane, "parent": M.b2s(parent), "names": list(names),
                                    "host": src_h})
    app.toast("%s started (jobs: Commands > Jobs)" % verb, "info", 2)
    return job


def edit_copy(ctl, side, path, row):
    """F4 on a file of another host: the file is not edited in place; offer a
    copy on this machine (the other panel's folder when it is one) and edit
    that copy."""
    app = ctl.app
    lst = ctl.list_of(side)
    st = ctl.state(lst)
    other = ctl.panels.other if ctl.panels.active is lst else ctl.panels.active
    ost = ctl.state(other)
    if ost.host is None and ost.path is not None:
        into = ost.path
    else:
        into = M.s2b(os.environ.get("HOME") or "/")
    name = posixpath.basename(path)
    if not safe_name(name):
        app.toast("this name cannot be copied", "warning", 3)
        return
    text = ("Editing a file of %s in place is not supported yet.\n"
            "Copy it to %s and edit the copy?" % (st.host.host, CF.vis(M.b2s(into))))
    if not app.confirm("Edit a remote file", text):
        return
    fmc = ctl.fmc

    def done(job):
        if job.state == "done":
            ctl.open_editor(_join(into, name))
    job = fmc.remote.xfer_manager().start(st.host, None, [path], into,
                                          {"overwrite": "ask", "verify": "size"}, False,
                                          {"pane": ctl.pane, "host": st.host})
    job.on_end = done

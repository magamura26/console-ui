"""Editor sessions in the server (F4.2): replicas, swap journals, the
one-writer lock, saving.

An editor session (``Session``) is one file being edited, keyed by its
``realpath``: the original as a ``console_ui.bytesource.LocalSource`` (the
server's own open descriptor, so a file replaced on disk keeps its old
bytes for the editor), an ``console_ui.editbuf.EditBuffer`` over it (the
replica: a piece table, never a copy of the file; its own operation log is
not kept), the swap journal (``conmux.edit_journal``), the writer (one
client and pane, or nobody) and the readers.

Flow. ED_OPEN: an existing session is joined (as the writer when nobody
writes, else read-only, told who writes); otherwise a swap journal left by
a server that is gone (unlocked, for this file) is offered first ("recover"
/ "discard"; one whose original changed size or mtime since is never
applied: it can only be discarded or kept), else a new session starts. The
answer (EDIT_RESULT) is followed by the session's operation log
(EDIT_DATA ``EDD_LOG`` pieces, read from the journal), which the client
replays over its own copy of the original: same text, cursor, undo and redo
stacks. The client reads the original's bytes through ED_READ (from the
session's descriptor, on a worker). The writer streams the records of every
change (EDIT_OPS, coalesced per client loop pass); each batch is validated
(``edit_journal.check_record``: structure, spans and cursor inside the
text, inserts capped) record by record as it is applied to the replica; a
malformed batch closes that connection only, and the replica is rebuilt
from the journal (which never holds a batch that failed), so it is as it
was. A batch that would take the session's unsaved inserted bytes past
``MAX_UNSAVED`` is refused as a whole and the writer told (EDIT_EVENT
``EDE_REOPEN``, it reloads from the server). Applied batches are appended
to the journal at once (``write``: a ``kill -9`` of the server loses none)
and ``fdatasync``-ed on a worker at most ``SYNC_DELAY`` seconds later (a
power loss loses at most that much). The lock is released by ED_CLOSE and
when the writer's connection goes; unsaved edits stay in the session for
the next writer.

Saving (ED_SAVE) is done by the server from the replica, on a worker: the
text is streamed (``editbuf.SaveJob``, 1 MiB writes) into a temporary file
next to the target through ``conmux.fs`` (the FS_WRITE machinery: refused
when the file changed since it was opened unless forced, fsync, rename,
directory fsync), so nothing crosses the socket. Then the session starts
over on the saved file (generation + 1, the journal back to a header, the
cursor kept, the undo history ends there) and the writer rebuilds its
buffer the same way. ED_RELOAD drops the edits and starts over on the file
as it is now. A save-as target that another session edits is refused.

Orphans. A journal is ``flock``-ed by the server that writes it; one that
can be locked has no server (crash, upgrade, reboot, ``kill-server`` with
unsaved edits) and is offered the next time its file is opened. The fm
model (``fm_model``: ``editor``) says which pane shows which file, so a
reattach reopens it.

No thread of its own, no timer while nothing is dirty. Imports only
headless console_ui modules (``bytesource``, ``editbuf``).
"""
import os
import stat
import time

from console_ui.bytesource import LocalSource
from console_ui.editbuf import EditBuffer, SaveJob

from conmux import edit_journal as J
from conmux import fm_model as M
from conmux import fs
from conmux import paths
from conmux import proto

__all__ = ["EditService", "Session", "MAX_UNSAVED", "SYNC_DELAY"]

#: unsaved inserted bytes per file at most (the replica's add buffer)
MAX_UNSAVED = 256 << 20
#: seconds between a journal write and its fdatasync at most
SYNC_DELAY = 0.5
#: bytes of one EDD_LOG piece
LOG_CHUNK = 1 << 20
#: ED_READs of one client running at once / queued at most
READS_RUNNING = 4
READS_QUEUED = 512
SWAP_DIR = "swap"
_O_PATH = getattr(os, "O_PATH", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


class EditError(Exception):
    def __init__(self, code, message, **extra):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.extra = extra


def _result_of(exc):
    if isinstance(exc, EditError):
        d = {"error": exc.code, "message": exc.message}
        d.update(exc.extra)
        return d
    return fs.error_result(exc)


class _NullLog(object):
    """The replica keeps no operation log of its own: the journal is it."""

    nbytes = 0

    def __init__(self, orig_size=0):
        self.orig_size = orig_size

    def add(self, body, cursor=False):
        pass

    def take(self):
        return b""

    def records(self):
        return []

    def __len__(self):
        return 0


def _replica(src, size):
    buf = EditBuffer(src, size)
    buf.log = _NullLog(size)
    return buf


def open_original(path):
    """``(LocalSource, stat)`` of the regular file ``path`` (bytes). The
    inode is checked before it is opened for reading (a FIFO or a device
    is never opened: no hang)."""
    if _O_PATH:
        pfd = os.open(path, _O_PATH | _O_CLOEXEC)
        try:
            st = os.fstat(pfd)
            if not stat.S_ISREG(st.st_mode):
                raise EditError("not-regular", "not a regular file")
            src = LocalSource(b"/proc/self/fd/%d" % pfd)
        finally:
            os.close(pfd)
    else:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise EditError("not-regular", "not a regular file")
        src = LocalSource(path)
    try:
        st2 = os.fstat(src._fd)
    except (AttributeError, OSError):
        st2 = st
    src.path = os.fsdecode(path)
    return src, st2


def apply_checked(buf, payload):
    """Validate and apply the records of ``payload`` one by one; returns
    how many were applied before one failed and the error (None)."""
    spans = J.split_records(payload)
    k = 0
    try:
        for s, b, e in spans:
            J.check_record(buf, payload[b:e])
            buf.apply_records(payload[s:e])
            k += 1
    except (ValueError, RuntimeError) as e:
        return k, spans, e
    return k, spans, None


# ---- work done on a worker (plain data in and out) ---------------------------------

def _scan(swapdir, key):
    """Journals in ``swapdir`` that no server holds, for ``key``: a list of
    ``(file, meta, journal mtime, bytes)``, newest first. Journals without
    a record (nothing to recover) are removed on the way."""
    out = []
    try:
        names = os.listdir(swapdir)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".cmswap"):
            continue
        full = os.path.join(swapdir, name)
        try:
            fd = os.open(full, os.O_RDWR | os.O_NOFOLLOW | _O_CLOEXEC)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                continue
            if not J.Journal.lock(fd):
                continue                    # a live server writes it
            try:
                head = os.pread(fd, J.MAX_META + 64, 0)
                meta, hl = J.parse_header(head)
            except (OSError, J.JournalError):
                continue
            if st.st_size <= hl:
                try:
                    os.unlink(full)         # nothing in it
                except OSError:
                    pass
                continue
            if meta.get("key") == key:
                out.append((full, meta, st.st_mtime, st.st_size))
        finally:
            os.close(fd)
    out.sort(key=lambda x: -x[2])
    return out


def _changed(meta, path):
    try:
        st = os.stat(path)
    except OSError:
        return True
    return st.st_size != meta["size"] or st.st_mtime_ns != meta["mtime_ns"]


def _prepare(path, answer, swapdir, trusted=None):
    """ED_OPEN without a live session: the original, or an orphan to offer
    or recover. Returns a dict. ``trusted``: lineages whose newest orphan
    is recovered without asking when its file did not change (F6.1: the
    pane that had the file open, after an upgrade, a crash or a restore)."""
    key = os.path.realpath(path)
    orphans = _scan(swapdir, M.b2s(key)) if swapdir else []
    if (orphans and answer is None and trusted
            and orphans[0][1].get("lineage") in trusted and not _changed(orphans[0][1], path)):
        res = _recover(key, path, orphans[0][0])
        res["auto"] = True
        return res
    if orphans and answer is None:
        full, meta, mtime, size = orphans[0]
        return {"key": key, "offer": {
            "journal": os.path.basename(full), "path": meta["path"], "time": mtime,
            "bytes": size, "changed": _changed(meta, path), "more": len(orphans) - 1}}
    discarded = False
    if orphans and answer == "discard":
        try:
            os.unlink(orphans[0][0])
            discarded = True
        except OSError:
            pass
        orphans = []
    if orphans and answer == "recover":
        return _recover(key, path, orphans[0][0])
    src, st = open_original(path)
    return {"key": key, "src": src, "st": st, "discarded": discarded}


def _recover(key, path, full):
    fd = os.open(full, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | _O_CLOEXEC)
    ok = False
    try:
        if not J.Journal.lock(fd):
            raise EditError("busy", "another server is recovering this journal")
        meta, frames, info = J.read_journal(J.read_all(fd))
        if _changed(meta, path):
            raise EditError("changed", "the file changed since the unsaved edits were made "
                            "(size or modification time): they cannot be applied")
        src, st = open_original(path)
        try:
            if st.st_size != meta["size"] or st.st_mtime_ns != meta["mtime_ns"]:
                raise EditError("changed", "the file changed since the unsaved edits were made")
            buf = _replica(src, meta["size"])
            nrec = 0
            cut = info if info["cut"] else None
            for off, payload in frames:
                k, spans, err = apply_checked(buf, payload)
                nrec += k
                if err is not None:
                    keep = payload[:spans[k - 1][2]] if k else b""
                    os.ftruncate(fd, off)
                    if keep:
                        J._write_all(fd, J.frame(keep))
                    cut = {"end": off, "cut": True, "why": "a record does not apply (%s)" % err,
                           "dropped": info["end"] - off}
                    break
            else:
                if info["cut"]:
                    os.ftruncate(fd, info["end"])
        except BaseException:
            src.close()
            raise
        j = J.Journal(fd, full, os.fstat(fd).st_size)
        j.frames = len(frames)
        ok = True
        return {"key": key, "src": src, "st": st, "buf": buf, "journal": j,
                "recovered": nrec, "cut": cut}
    finally:
        if not ok:
            os.close(fd)


class _Sink(object):
    """``SaveJob``'s writer: the chunks go to an ``fs`` write (set on the
    worker once it has begun)."""

    def __init__(self):
        self.w = None

    def write(self, data):
        fs.write_data(self.w, data)

    def close(self):
        pass

    def abort(self):
        pass


def _save(job, sink, path, flags, size, mtime_ns, umask):
    """On a worker: stream ``job`` into a temporary file next to ``path``,
    commit it (the FS_WRITE checks), open the saved file."""
    w = fs.write_begin(0, path, flags, 0, size, mtime_ns, b"", umask)
    sink.w = w
    try:
        while not job.step(3600.0):
            if job.waiting:
                raise EditError("failed", "the original could not be read")
        if job.error is not None:
            raise job.error
        res = fs.write_commit(w)
    except BaseException:
        fs.write_abort(w)
        raise
    src, st = open_original(path)
    return res, src, st


def _read(src, off, n):
    return src.read(off, n)


# ---- sessions ----------------------------------------------------------------------

class Session(object):
    __slots__ = ("eid", "key", "path", "src", "buf", "size", "mtime_ns", "dev", "ino", "gen",
                 "journal", "holder", "pane", "readers", "saving", "refused", "created",
                 "retired")

    def holder_name(self):
        c = self.holder
        if c is None:
            return None
        return "client %d (pid %d), pane %d" % (c.id, c.pid, self.pane)


class EditService(object):
    """EDIT / EDIT_OPS of one server (``core.Server`` creates it)."""

    def __init__(self, srv):
        self.srv = srv
        self.loop = srv.loop
        self.sessions = {}                  # eid -> Session
        self.by_key = {}                    # realpath bytes -> Session
        self.opening = {}                   # realpath bytes -> [(c, req, body)] waiting
        # ids start at a random point, so EDIT_OPS a client sent to the
        # server before an upgrade or a crash never name a session of this one
        self.next_eid = 1 + int.from_bytes(os.urandom(3), "little") * 64
        self.sync_timer = None
        self.reads = {}                     # client -> [running, deque of (s, gen, off, n)]
        self.closed = False
        self.syncs = 0
        self.refused = 0
        srv.msg_handlers[proto.EDIT] = self.on_edit
        srv.msg_handlers[proto.EDIT_OPS] = self.on_ops
        srv.on_client_gone.append(self.client_gone)
        srv.commands["edit-status"] = lambda c, args: self.status()

    @property
    def pool(self):
        return self.srv.fs.pool

    def swapdir(self):
        sd = self.srv.state_dir
        if sd is None:
            return None
        try:
            return paths._secure_dir(os.path.join(sd, SWAP_DIR), refuse_drvfs=False)
        except paths.PathError as e:
            self.srv.log_error("editor swap dir: %s" % e)
            return None

    # ---- messages ------------------------------------------------------------------
    def _result(self, c, req, ok, result=None):
        self.srv.send(c, proto.EDIT_RESULT, proto.encode_edit_result(req, ok, result or {}))

    def _fail(self, c, req, exc):
        if not isinstance(exc, (OSError, EditError, fs.FsError)):
            self.srv.log_error("edit request failed: %r" % (exc,))
        self._result(c, req, False, _result_of(exc))

    def on_edit(self, c, mtype, payload):
        if not c.caps & proto.CAP_FS:
            self.srv.close_client(c, proto.E_PROTOCOL, "EDIT without CAP_FS")
            return
        req, op, eid, p = proto.decode_edit(payload)
        if op == proto.ED_OPEN:
            self.open(c, req, p)
            return
        s = self.sessions.get(eid)
        if op == proto.ED_READ:
            if s is not None and (s.holder is c or _reads(s, c)) and p[0] == s.gen:
                self._queue_read(c, s, p)
            return                          # stale (closed, rebased): no answer
        if s is None:
            self._result(c, req, False, {"error": "no-such-edit", "message": "no editor %d" % eid})
            return
        pane = p.get("pane")
        # the writer is one client and one of its panes (another pane of the
        # same client reads only)
        writer = s.holder is c and (pane is None or pane == s.pane)
        try:
            if op == proto.ED_CLOSE:
                self.close_session(c, req, s, p, writer)
            elif not writer:
                raise EditError("read-only", "this editor is read-only here (%s writes)"
                                % (s.holder_name() or "nobody"))
            elif op == proto.ED_SAVE:
                self.save(c, req, s, p)
            else:
                self.reload(c, req, s)
        except (EditError, OSError, fs.FsError) as e:
            self._fail(c, req, e)

    def on_ops(self, c, mtype, payload):
        if not c.caps & proto.CAP_FS:
            self.srv.close_client(c, proto.E_PROTOCOL, "EDIT_OPS without CAP_FS")
            return
        eid, gen, records = proto.decode_edit_ops(payload)
        s = self.sessions.get(eid)
        if s is None:
            return                          # a session this server does not have (an
                                            # upgrade or a crash came between): dropped
        if s.holder is not c or c.readonly:
            self.srv.close_client(c, proto.E_PROTOCOL, "EDIT_OPS for an editor this client "
                                  "does not write")
            return
        if s.refused or gen != s.gen:
            return                          # sent before it heard of a refusal or a save
        data = bytes(records)
        try:
            spans = J.split_records(data)
            grow = 0
            for _s, b, e in spans:
                op, f = J.record_info(data[b:e])
                if op == J.OP_EDIT:
                    grow += f[3]
                elif op == J.OP_MULTI:
                    grow += f[4]
        except ValueError as e:
            self.srv.close_client(c, proto.E_PROTOCOL, "malformed EDIT_OPS: %s" % e)
            return
        if len(s.buf.add) + grow > MAX_UNSAVED:
            s.refused = True
            self.refused += 1
            self.srv.send(c, proto.EDIT_EVENT, proto.encode_edit_event(s.eid, proto.EDE_REOPEN, {
                "error": "too-large", "message": "the unsaved changes of this file would pass "
                "%d MiB; the last change was not kept: save the file first"
                % (MAX_UNSAVED >> 20)}))
            return
        k, _spans, err = apply_checked(s.buf, data)
        if err is not None:
            if k:
                self._rebuild(s)
            self.srv.close_client(c, proto.E_PROTOCOL, "malformed EDIT_OPS: %s" % err)
            return
        try:
            if s.journal is None:
                s.journal = self._new_journal(s)
            if s.journal is not None:
                s.journal.append(data)
                self._dirty()
        except OSError as e:
            self.srv.log_error("swap journal of %s: %s" % (s.path, e))

    # ---- opening -------------------------------------------------------------------
    def open(self, c, req, body):
        path = body.get("path")
        pane = body.get("pane", 0)
        answer = body.get("answer")
        if (not isinstance(path, str) or not path.startswith("/") or "\0" in path
                or type(pane) is not int or not 0 <= pane <= proto.MAX_ID
                or answer not in (None, "recover", "discard")):
            self._result(c, req, False, {"error": "bad-args", "message": "ED_OPEN wants an "
                                         "absolute path, a pane and an answer of recover, "
                                         "discard or null"})
            return
        pb = M.s2b(path)
        view = bool(body.get("view")) or c.readonly
        # a session open under this exact path is joined at once; anything
        # else is resolved on a worker (realpath and the opens may block)
        for s in self.sessions.values():
            if s.path == pb:
                self._attach(c, req, s, pane, view)
                return
        trusted = None
        if answer is None and not view and self._pane_edits(c, pane, path):
            fmp = getattr(self.srv, "fmp", None)
            trusted = frozenset(fmp.trusted) if fmp is not None else None
        if not self.pool.submit(_prepare, (pb, answer, self.swapdir(), trusted),
                                lambda res, exc: self._prepared(c, req, pb, pane, view, res, exc)):
            self._result(c, req, False, {"error": "failed", "message": "server shutting down"})

    def _pane_edits(self, c, pane, path):
        """Is ``pane`` a file-manager pane of ``c``'s session whose model
        says it edits ``path`` (it had the file open before a hand-over)?"""
        p = self.srv.find_pane(pane)
        if p is None or getattr(p, "kind", "pty") != "fm" or p.window is None:
            return False
        if c.session is None or p.window.session is not c.session:
            return False
        ed = p.fm.get("editor")
        return ed is not None and ed.get("path") == path

    def _prepared(self, c, req, pb, pane, view, res, exc):
        gone = self.srv.clients.get(c.fd) is not c or self.closed
        if exc is not None:
            if not gone:
                self._fail(c, req, exc)
            return
        s = self.by_key.get(res["key"])
        if s is not None or gone or "offer" in res:
            if res.get("src") is not None:
                res["src"].close()
            if res.get("journal") is not None:
                res["journal"].close()      # unlocked: still an orphan
            if gone:
                return
            if s is not None:
                self._attach(c, req, s, pane, view)
            else:
                self._result(c, req, True, {"offer": res["offer"]})
            return
        s = Session()
        s.eid = self.next_eid
        self.next_eid += 1
        s.key = res["key"]
        s.path = pb
        s.src = res["src"]
        st = res["st"]
        s.size, s.mtime_ns, s.dev, s.ino = st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino
        s.buf = res.get("buf") or _replica(s.src, s.size)
        if res.get("buf") is not None:
            s.size = s.buf.orig_size
        s.gen = 1
        s.journal = res.get("journal")
        s.holder = None
        s.pane = 0
        s.readers = set()
        s.saving = False
        s.refused = False
        s.created = time.time()
        s.retired = []
        self.sessions[s.eid] = s
        self.by_key[s.key] = s
        extra = {}
        if res.get("discarded"):
            extra["discarded"] = True
        if "recovered" in res:
            extra["recovered"] = res["recovered"]
            if res.get("auto"):
                extra["auto"] = True
            if res.get("cut"):
                extra["cut"] = res["cut"]
                self.srv.log_error("swap journal of %s cut: %s" % (M.b2s(pb), res["cut"]))
            if s.journal is not None:
                try:
                    s.journal.append(J.cursor_record(s.buf.cursor, s.buf.anchor, s.buf.mode))
                    self._dirty()
                except OSError:
                    pass
        self._attach(c, req, s, pane, view, extra)

    def _attach(self, c, req, s, pane, view, extra=None):
        if not view and (s.holder is None or (s.holder is c and s.pane == pane)):
            s.holder, s.pane = c, pane
            s.refused = False
            s.readers.discard((c, pane))
            writable = True
        else:
            s.readers.add((c, pane))
            writable = False
        gen = s.gen
        j = s.journal

        def send(log, exc):
            if self.srv.clients.get(c.fd) is not c or self.sessions.get(s.eid) is not s:
                return
            if s.gen != gen:
                self._attach(c, req, s, pane, view, extra)      # saved meanwhile: again
                return
            if exc is not None:
                self.srv.log_error("swap journal of %s unreadable: %r" % (M.b2s(s.path), exc))
                log = b""
            res = {"eid": s.eid, "gen": s.gen, "path": M.b2s(s.path), "size": s.size,
                   "mtime_ns": s.mtime_ns, "writable": writable, "holder": s.holder_name(),
                   "log_bytes": len(log), "modified": s.buf.modified}
            if extra:
                res.update(extra)
            self._result(c, req, True, res)
            for off in range(0, len(log), LOG_CHUNK):
                kind = proto.EDD_LOG_END if off + LOG_CHUNK >= len(log) else proto.EDD_LOG
                self.srv.send(c, proto.EDIT_DATA, *proto.edit_data_parts(
                    s.eid, s.gen, kind, off, log[off:off + LOG_CHUNK]))
        if j is None or j.frames == 0:
            send(b"", None)
        else:
            self.pool.submit(_journal_log, (j.path, j.end), send)

    def _new_journal(self, s):
        d = self.swapdir()
        if d is None:
            return None
        name = os.urandom(8).hex() + ".cmswap"
        return J.Journal.create(os.path.join(d, name), self._meta(s), paths.open_private)

    def _meta(self, s):
        return {"v": J.VERSION, "path": M.b2s(s.path), "key": M.b2s(s.key), "size": s.size,
                "mtime_ns": s.mtime_ns, "dev": s.dev, "ino": s.ino, "gen": s.gen,
                "created": time.time(), "server": self.srv.name, "pid": os.getpid(),
                "lineage": getattr(getattr(self.srv, "fmp", None), "lineage", None)}

    def _rebuild(self, s):
        """The replica as the journal has it (after a batch that failed half
        way)."""
        buf = _replica(s.src, s.size)
        if s.journal is not None and s.journal.frames:
            try:
                _meta, frames, _info = J.read_journal(J.read_all(s.journal.fd))
                for _off, payload in frames:
                    apply_checked(buf, payload)
            except (OSError, J.JournalError) as e:
                self.srv.log_error("swap journal of %s: %s" % (M.b2s(s.path), e))
        s.buf = buf

    # ---- reads -----------------------------------------------------------------------
    def _queue_read(self, c, s, p):
        st = self.reads.get(c)
        if st is None:
            st = self.reads[c] = [0, []]
        if len(st[1]) >= READS_QUEUED:
            self.srv.close_client(c, proto.E_PROTOCOL, "too many ED_READ requests")
            return
        st[1].append((s, s.src, p))
        self._run_reads(c, st)

    def _run_reads(self, c, st):
        while st[0] < READS_RUNNING and st[1]:
            s, src, (gen, off, n) = st[1].pop(0)
            if s.gen != gen or s.src is not src:
                continue
            st[0] += 1
            src_reads = getattr(src, "_cm_reads", 0)
            src._cm_reads = src_reads + 1

            def done(data, exc, s=s, src=src, gen=gen, off=off):
                st[0] -= 1
                src._cm_reads -= 1
                if src._cm_reads == 0 and getattr(src, "_cm_retired", False):
                    src.close()
                if self.reads.get(c) is not st:
                    return
                if exc is None and s.gen == gen and self.sessions.get(s.eid) is s:
                    self.srv.send(c, proto.EDIT_DATA, *proto.edit_data_parts(
                        s.eid, gen, proto.EDD_ORIG, off, data or b""))
                self._run_reads(c, st)
            if not self.pool.submit(_read, (src, off, n), done):
                st[0] -= 1
                src._cm_reads -= 1
                return

    def _retire(self, src):
        if getattr(src, "_cm_reads", 0):
            src._cm_retired = True
        else:
            src.close()

    # ---- save, reload, close -------------------------------------------------------
    def save(self, c, req, s, body):
        if s.saving:
            raise EditError("busy", "a save of this file is running")
        target = body.get("path")
        force = bool(body.get("force"))
        if target is None:
            tb = s.path
        elif isinstance(target, str) and target.startswith("/") and "\0" not in target:
            tb = M.s2b(target)
        else:
            raise EditError("bad-args", "save as wants an absolute path")
        same = tb == s.path or os.path.realpath(tb) == s.key
        if not same:
            other = self.by_key.get(os.path.realpath(tb))
            if other is not None and other is not s:
                raise EditError("locked", "%s is open in another editor" % M.display_name(target))
        flags = proto.WF_FORCE if force else 0
        if not same and not force:
            flags |= proto.WF_EXCL
        size, mt = (s.size, s.mtime_ns) if same else (-1, -1)
        sink = _Sink()
        job = SaveJob(s.buf, sink)
        version, gen = s.buf.version, s.gen
        s.saving = True

        def done(res, exc):
            s.saving = False
            if self.sessions.get(s.eid) is not s:
                if exc is None:
                    res[1].close()
                return
            if exc is not None:
                if self.srv.clients.get(c.fd) is c:
                    self._fail(c, req, exc)
                return
            info, src, st = res
            if s.buf.version != version or s.gen != gen:
                # edited while it was being written (a client must not):
                # the saved file is not the replica, keep the old base
                src.close()
                self._result(c, req, True, {"gen": s.gen, "rebased": False,
                                            "written": info["written"]})
                return
            self._rebase(s, s.path if same else tb, src, st)
            self._result(c, req, True, {"gen": s.gen, "rebased": True, "size": s.size,
                                        "mtime_ns": s.mtime_ns, "path": M.b2s(s.path),
                                        "written": info["written"]})
            self._rebased(s, "the file was saved by its writer")
        if not self.pool.submit(_save, (job, sink, tb, flags, size, mt, self.srv.fs.umask), done):
            s.saving = False
            raise EditError("failed", "server shutting down")

    def reload(self, c, req, s):
        if s.saving:
            raise EditError("busy", "a save of this file is running")
        gen = s.gen

        def done(res, exc):
            if self.sessions.get(s.eid) is not s:
                if exc is None:
                    res[0].close()
                return
            if exc is not None:
                self._fail(c, req, exc)
                return
            if s.gen != gen:
                res[0].close()
                self._fail(c, req, EditError("busy", "saved meanwhile"))
                return
            self._rebase(s, s.path, res[0], res[1])
            self._result(c, req, True, {"gen": s.gen, "rebased": True, "size": s.size,
                                        "mtime_ns": s.mtime_ns, "path": M.b2s(s.path)})
            self._rebased(s, "the writer reloaded the file from disk")
        self.pool.submit(open_original, (s.path,), done)

    def _rebase(self, s, path, src, st):
        """Start the session over on ``src`` (the file just saved, or as it
        is now): generation + 1, the journal back to a header, the cursor
        kept (``_rebased`` tells the readers, after the writer's answer)."""
        old = s.buf
        c_, a_, m_ = old.cursor, old.anchor, old.mode
        self._retire(s.src)
        newkey = os.path.realpath(path)
        if newkey != s.key:
            if self.by_key.get(s.key) is s:
                del self.by_key[s.key]
            s.key = newkey
            self.by_key[newkey] = s
        s.path = path
        s.src = src
        s.size, s.mtime_ns, s.dev, s.ino = st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino
        s.buf = _replica(src, s.size)
        s.buf.set_cursor(min(c_, s.size), min(a_, s.size), m_)
        s.gen += 1
        s.refused = False
        if s.journal is not None:
            try:
                s.journal.restart(self._meta(s))
                self._dirty()
            except OSError as e:
                self.srv.log_error("swap journal of %s: %s" % (M.b2s(s.path), e))
    def _rebased(self, s, why):
        for r in _clients(s):
            self.srv.send(r, proto.EDIT_EVENT, proto.encode_edit_event(s.eid, proto.EDE_REOPEN, {
                "message": why, "gen": s.gen}))

    def close_session(self, c, req, s, body, writer):
        if writer:
            s.holder = None
            if body.get("discard"):
                self._drop(s)
            else:
                self._maybe_drop(s)
                if self.sessions.get(s.eid) is s:
                    self._free(s)
        else:
            pane = body.get("pane")
            for r in list(s.readers):
                if r[0] is c and (pane is None or r[1] == pane):
                    s.readers.discard(r)
            self._maybe_drop(s)
        self._result(c, req, True, {})

    def _free(self, s):
        for r in _clients(s):
            self.srv.send(r, proto.EDIT_EVENT, proto.encode_edit_event(s.eid, proto.EDE_FREE, {
                "message": "the writer closed the file"}))

    def _maybe_drop(self, s):
        if s.holder is None and not s.readers and not s.saving and not s.buf.modified:
            self._drop(s)

    def _drop(self, s):
        """End the session: the journal is removed, readers open again."""
        self.sessions.pop(s.eid, None)
        if self.by_key.get(s.key) is s:
            del self.by_key[s.key]
        if s.journal is not None:
            s.journal.close(remove=True)
            s.journal = None
        self._retire(s.src)
        for r in _clients(s):
            self.srv.send(r, proto.EDIT_EVENT, proto.encode_edit_event(s.eid, proto.EDE_REOPEN, {
                "message": "the editor was closed"}))
        s.readers.clear()

    def client_gone(self, c):
        self.reads.pop(c, None)
        for s in list(self.sessions.values()):
            for r in [r for r in s.readers if r[0] is c]:
                s.readers.discard(r)
            if s.holder is c:
                s.holder = None
                self._free(s)
            self._maybe_drop(s)

    # ---- durability ------------------------------------------------------------------
    def _dirty(self):
        if self.sync_timer is None and not self.closed:
            self.sync_timer = self.loop.call_later(SYNC_DELAY, self._sync)

    def _sync(self):
        self.sync_timer = None
        for s in self.sessions.values():
            j = s.journal
            if j is None or not j.dirty or j.syncing or j.fd < 0:
                continue
            j.dirty = False
            j.syncing = True
            self.syncs += 1

            def done(res, exc, j=j):
                j.synced()
                if exc is not None:
                    self.srv.log_error("fdatasync of %s: %r" % (j.path, exc))
                if j.dirty and j.fd >= 0:
                    self._dirty()
            if not self.pool.submit(os.fdatasync, (j.fd,), done):
                j.syncing = False

    def close(self):
        """Server shutdown: journals of unsaved edits are synced and kept
        (the next server offers them), the others removed."""
        self.closed = True
        if self.sync_timer is not None:
            self.sync_timer.cancel()
            self.sync_timer = None
        for s in list(self.sessions.values()):
            j = s.journal
            if j is not None:
                keep = s.buf.modified
                if keep and j.fd >= 0:
                    try:
                        os.fdatasync(j.fd)
                    except OSError:
                        pass
                j.syncing = False
                j.close(remove=not keep)
            s.journal = None
            s.src.close()
        self.sessions.clear()
        self.by_key.clear()

    # ---- upgrade (F6.1) ----------------------------------------------------------------
    def saving(self):
        return any(s.saving for s in self.sessions.values())

    def export(self):
        """The sessions as plain data for ``conmux upgrade``: the new process
        rebuilds each replica from its journal (which holds every applied
        batch), under the same id and generation, with the same writer."""
        out = []
        for s in self.sessions.values():
            j = s.journal
            out.append({"eid": s.eid, "gen": s.gen, "path": s.path, "key": s.key,
                        "size": s.size, "mtime_ns": s.mtime_ns,
                        "journal": j.path if j is not None and j.fd >= 0 else None,
                        "holder": s.holder.id if s.holder is not None else 0, "pane": s.pane,
                        "readers": [[c.id, pane] for c, pane in s.readers],
                        "created": s.created})
        return {"sessions": out, "next_eid": self.next_eid}

    def adopt(self, state, clients):
        """After an upgrade: the sessions of ``export`` again (``clients``:
        id -> Client). A session whose journal or file cannot be taken
        over is dropped and its clients told to open again (EDE_REOPEN: the
        journal is an orphan then, offered as usual). Returns how many came
        back."""
        self.next_eid = max(self.next_eid, state.get("next_eid", 0))
        n = 0
        for d in state.get("sessions", ()):
            try:
                if d["journal"]:
                    res = _recover(d["key"], d["path"], d["journal"])
                else:
                    src, st = open_original(d["path"])
                    if (st.st_size, st.st_mtime_ns) != (d["size"], d["mtime_ns"]):
                        src.close()
                        raise EditError("changed", "the file changed during the upgrade")
                    res = {"key": d["key"], "src": src, "st": st}
            except (OSError, EditError, J.JournalError, ValueError, KeyError) as e:
                self.srv.log_error("upgrade: editor of %s not taken over: %s"
                                   % (M.b2s(d.get("path") or b"?"), e))
                for cid in [d.get("holder")] + [r[0] for r in d.get("readers", ())]:
                    c = clients.get(cid)
                    if c is not None:
                        self.srv.send(c, proto.EDIT_EVENT, proto.encode_edit_event(
                            d["eid"], proto.EDE_REOPEN, {"message": "the server was upgraded"}))
                continue
            s = Session()
            s.eid = d["eid"]
            s.key = res["key"]
            s.path = d["path"]
            s.src = res["src"]
            st = res["st"]
            s.size, s.mtime_ns, s.dev, s.ino = st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino
            s.buf = res.get("buf") or _replica(s.src, s.size)
            if res.get("buf") is not None:
                s.size = s.buf.orig_size
            s.gen = d["gen"]
            s.journal = res.get("journal")
            s.holder = clients.get(d["holder"]) if d["holder"] else None
            s.pane = d["pane"] if s.holder is not None else 0
            s.readers = set()
            for cid, pane in d.get("readers", ()):
                c = clients.get(cid)
                if c is not None:
                    s.readers.add((c, pane))
            s.saving = False
            s.refused = False
            s.created = d.get("created", time.time())
            s.retired = []
            self.sessions[s.eid] = s
            self.by_key[s.key] = s
            self.next_eid = max(self.next_eid, s.eid + 1)
            n += 1
            if s.journal is not None and s.journal.dirty:
                self._dirty()
        return n

    # ---- status ----------------------------------------------------------------------
    def status(self):
        """The ``edit-status`` command's result (tests, scripts)."""
        out = []
        for s in self.sessions.values():
            b = s.buf
            j = s.journal
            out.append({"eid": s.eid, "path": M.b2s(s.path), "gen": s.gen, "size": b.size,
                        "orig_size": s.size, "cursor": b.cursor, "anchor": b.anchor,
                        "mode": b.mode, "undo": b.undo_depth, "redo": b.redo_depth,
                        "modified": b.modified, "unsaved_bytes": len(b.add),
                        "holder": s.holder.id if s.holder is not None else None,
                        "pane": s.pane, "readers": sorted([r[0].id, r[1]] for r in s.readers),
                        "saving": s.saving,
                        "journal": os.path.basename(j.path) if j is not None else None,
                        "journal_bytes": j.end if j is not None else 0,
                        "journal_frames": j.frames if j is not None else 0,
                        "unsynced": bool(j.dirty or j.syncing) if j is not None else False})
        return {"sessions": out, "syncs": self.syncs, "refused": self.refused,
                "sync_timer": self.sync_timer is not None, "swap_dir": self.swapdir()}


def _clients(s):
    """The clients reading session ``s`` (each once)."""
    out = []
    for c, _pane in s.readers:
        if c not in out:
            out.append(c)
    return out


def _reads(s, c):
    return any(r[0] is c for r in s.readers)


def _journal_log(path, end):
    """On a worker: the records of the journal at ``path`` (whole frames
    up to ``end``), concatenated."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    try:
        data = os.pread(fd, end, 0) if end else J.read_all(fd)
    finally:
        os.close(fd)
    _meta, frames, _info = J.read_journal(data)
    return b"".join(p for _o, p in frames)

"""File-manager state that survives the server (F6.1).

The model of every file-manager pane (``conmux.fm_model``: both panels,
cursor, selection, sort, view, viewer offset, the file the editor shows)
comes back after:

* ``conmux upgrade``: the models, the pane kind and the pane ids go through
  the upgrade state (``core.Server.upgrade_state`` -> ``export_panes``), the
  editor sessions too (``edit_server.EditService.export``);
* a crash restart (the PTY host starts a new server): the session model the
  host keeps names the pane kind (``handover.model_state``: ``kind``,
  ``dirs``), the models come from this module's snapshot of the session
  (``load_current``);
* a fresh start after ``kill-server`` or a reboot: ``conmux restore`` /
  ``new -A`` (X7.3) rebuild the session from the resurrection file; its
  file-manager panes get their models from the snapshot (``restored``).
  The resurrection file still holds the directories, so a session without
  a snapshot gets those.

Snapshots. ``<state dir>/fm/<server>/<session>.json`` (both directories
0700, the file 0600 through ``paths.open_private`` under a temporary name,
``fsync``, rename, directory ``fsync``): written by one timer of ``DEBOUNCE``
seconds that is armed by the first change and gone once the write is done
(no timer while nothing is unsaved), on a worker thread of the file-system
service, and once more, synchronously, when the server stops cleanly. An
unchanged snapshot is not written again. Format (``FILE_VERSION`` 1)::

    {"version": 1, "server": NAME, "session": NAME, "session_id": 1,
     "lineage": "9f3c...",            # the server lineage (editor journals)
     "panes": [{"id": 3, "window": 0, "leaf": 1, "model": {...},
                "notes": ["..."]}]}   # e.g. a selection that was not saved

``window`` is the window index, ``leaf`` the pane's position among the
window's leaves (``layout.leaves``): what a restored session is matched by.
A snapshot holds no file contents (unsaved editor text lives only in the
swap journal) and is bounded: a side's selection of more than
``MAX_SEL_NAMES`` names is not stored (a note says so and the restored
pane shows it), and a file that would pass ``MAX_FILE`` bytes drops every
selection.

A server that starts fresh moves the snapshots it finds to
``<state dir>/fm/<server>/saved/`` (the pending ones: they belong to sessions
not restored yet, its own writes never replace them); ``restored`` takes
the one of a session that ``restore`` rebuilt and removes it.

A damaged or foreign snapshot (not JSON, a version this code does not know
or a newer one, another server's, a model ``fm_model.check_model`` refuses
or whose ``v`` is newer, a path that is not absolute, a file that is not a
regular file of the user or that others may write) is renamed
``<name>.damaged``; its panes get defaults (the directories of the
resurrection file or of the PTY host's model) and the first client that
attaches to the session gets a toast. Nothing of it is applied: the whole
file is checked before any pane changes.

Lineage. Every server has a lineage id: new at a fresh start, handed on by
``upgrade`` and by the PTY host (``handover.model_state``) to the server it
starts after a crash, and written into each editor swap journal and each
snapshot. A journal of a trusted lineage (this server's own, or that of a
snapshot it restored) is reopened without the recover question for the
pane whose model shows that file (``edit_server``); any other journal is
offered as before.

Standard library and conmux modules; no UI module.
"""
import json
import os
import stat
import threading

from conmux import fm_model as M
from conmux import layout
from conmux import paths
from conmux import proto

__all__ = ["FmPersist", "SnapshotError", "read_snapshot", "encode_session", "FILE_VERSION",
           "DEBOUNCE", "MAX_FILE", "MAX_SEL_NAMES", "fm_dir"]

FILE_VERSION = 1
#: seconds between the first change and the write it causes
DEBOUNCE = 1.0
#: bytes of a snapshot at most (larger: selections are dropped; read: refused)
MAX_FILE = 8 << 20
#: selected names of one side that a snapshot stores at most
MAX_SEL_NAMES = 50000
#: panes of one snapshot at most
MAX_PANES = 512
SAVED = "saved"
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


class SnapshotError(ValueError):
    """A snapshot that is damaged, foreign or too new (the message says which)."""


def fm_dir(state_dir, server):
    """``<state dir>/fm/<server>``, both levels created 0700 and checked."""
    return paths.private_subdir(paths.private_subdir(state_dir, "fm"), paths.valid_name(server))


# ---- writing ------------------------------------------------------------------------
def _fm_panes(s):
    """``[(window, leaf position, pane)]`` of the file-manager panes of ``s``."""
    out = []
    for w in s.windows:
        if w.tree is None:
            continue
        for k, pid in enumerate(layout.leaves(w.tree)):
            p = w.panes.get(pid)
            if p is not None and getattr(p, "kind", "pty") == "fm":
                out.append((w, k, p))
    return out


def pane_model(p):
    """``(model, notes)`` of an fm pane as a snapshot stores it."""
    m = M.copy_model(p.fm)
    m["shell"] = False                  # the shell is a process: never restored from disk
    notes = []
    for i, side in enumerate(m["sides"]):
        n = len(side["sel"])
        if n > MAX_SEL_NAMES:
            notes.append("the %s panel's selection of %d names was not saved (more than %d)"
                         % (("left", "right")[i], n, MAX_SEL_NAMES))
            side["sel"] = {}
            side["sel_all"] = False
    return m, notes


def _dump(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            + "\n").encode("ascii")


def encode_session(srv_name, s, lineage):
    """The bytes of session ``s``'s snapshot, or None when it has no
    file-manager pane."""
    panes = _fm_panes(s)
    if not panes:
        return None
    entries = []
    for w, k, p in panes[:MAX_PANES]:
        m, notes = pane_model(p)
        e = {"id": p.id, "window": w.index, "leaf": k, "model": m}
        if notes:
            e["notes"] = notes
        entries.append(e)
    data = {"version": FILE_VERSION, "server": srv_name, "session": s.name,
            "session_id": s.id, "lineage": lineage, "panes": entries}
    raw = _dump(data)
    if len(raw) > MAX_FILE:
        for e in entries:
            for i, side in enumerate(e["model"]["sides"]):
                if side["sel"] or side["sel_all"]:
                    e.setdefault("notes", []).append(
                        "the %s panel's selection was not saved (the snapshot would pass %d MiB)"
                        % (("left", "right")[i], MAX_FILE >> 20))
                    side["sel"] = {}
                    side["sel_all"] = False
        raw = _dump(data)
    return raw


def write_atomic(d, name, raw):
    """``d/name`` replaced by ``raw``: a temporary file created 0600 with
    ``O_EXCL | O_NOFOLLOW`` (``paths.open_private``), ``fsync``, rename,
    directory ``fsync``. Any thread."""
    path = os.path.join(d, name)
    tmp = os.path.join(d, ".%s.%d.%d.tmp" % (name, os.getpid(), threading.get_ident()))
    try:
        fd = paths.open_private(tmp, os.O_WRONLY)
    except FileExistsError:
        os.unlink(tmp)                  # ours, from a run that died
        fd = paths.open_private(tmp, os.O_WRONLY)
    try:
        try:
            mv = memoryview(raw)
            while mv:
                mv = mv[os.write(fd, mv):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(d)


def _fsync_dir(d):
    try:
        dfd = os.open(d, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _write_job(d, writes, removes):
    """On a worker: write and remove snapshot files; returns what failed."""
    errors = []
    for name, raw in writes:
        try:
            write_atomic(d, name + ".json", raw)
        except (OSError, paths.PathError) as e:
            errors.append((name, str(e)))
    for name in removes:
        try:
            os.unlink(os.path.join(d, name + ".json"))
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append((name, str(e)))
    return errors


# ---- reading ------------------------------------------------------------------------
def _int(v, lo, hi, what):
    if type(v) is not int or not lo <= v <= hi:
        raise SnapshotError("%s must be an integer from %d to %d" % (what, lo, hi))
    return v


def read_snapshot(path, server=None):
    """The checked data of the snapshot at ``path`` (pane models replaced
    by ``fm_model.check_model``'s result). Raises ``FileNotFoundError`` when
    there is none and ``SnapshotError`` for anything wrong with it; nothing
    is half-read."""
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC | _O_NONBLOCK)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise SnapshotError("cannot open it: %s" % (e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SnapshotError("not a regular file")
        if os.name == "posix":          # conmux runs on Linux; the tests import it elsewhere
            if st.st_uid != os.getuid():
                raise SnapshotError("not owned by you")
            if st.st_mode & 0o022:
                raise SnapshotError("writable by others")
        if st.st_size > MAX_FILE:
            raise SnapshotError("larger than %d MiB" % (MAX_FILE >> 20))
        parts = []
        total = 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            total += len(b)
            if total > MAX_FILE:
                raise SnapshotError("larger than %d MiB" % (MAX_FILE >> 20))
            parts.append(b)
    except OSError as e:
        raise SnapshotError("cannot read it: %s" % (e.strerror or e))
    finally:
        os.close(fd)
    try:
        data = json.loads(b"".join(parts).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise SnapshotError("not valid JSON (%s)" % e)
    return check_snapshot(data, server)


def check_snapshot(data, server=None):
    """``data`` checked as a whole (see ``read_snapshot``); a new dict."""
    if not isinstance(data, dict):
        raise SnapshotError("not an object")
    ver = data.get("version")
    if type(ver) is not int:
        raise SnapshotError("no version")
    if ver > FILE_VERSION:
        raise SnapshotError("version %d, written by a newer conmux (this one reads version %d)"
                            % (ver, FILE_VERSION))
    if ver != FILE_VERSION:
        raise SnapshotError("version %d is not known" % ver)
    if server is not None and data.get("server") != server:
        raise SnapshotError("written by server %r, not %r" % (data.get("server"), server))
    name = data.get("session")
    try:
        paths.valid_name(name)
    except paths.PathError as e:
        raise SnapshotError("session: %s" % e)
    lineage = data.get("lineage")
    if lineage is not None and (not isinstance(lineage, str) or not 0 < len(lineage) <= 64):
        raise SnapshotError("lineage must be a short string")
    sid = _int(data.get("session_id", 0), 0, proto.MAX_ID, "session_id")
    panes = data.get("panes")
    if not isinstance(panes, list) or len(panes) > MAX_PANES:
        raise SnapshotError("panes must be a list of at most %d" % MAX_PANES)
    out = []
    ids = set()
    places = set()
    for i, e in enumerate(panes):
        where = "panes[%d]" % i
        if not isinstance(e, dict):
            raise SnapshotError("%s: not an object" % where)
        pid = _int(e.get("id"), 1, proto.MAX_ID, where + ".id")
        win = _int(e.get("window"), 0, 9999, where + ".window")
        leaf = _int(e.get("leaf"), 0, 4096, where + ".leaf")
        if pid in ids or (win, leaf) in places:
            raise SnapshotError("%s: a pane twice" % where)
        ids.add(pid)
        places.add((win, leaf))
        m = e.get("model")
        if not isinstance(m, dict):
            raise SnapshotError("%s.model: not an object" % where)
        v = m.get("v")
        if type(v) is not int:
            raise SnapshotError("%s.model: no version" % where)
        if v > M.VERSION:
            raise SnapshotError("%s.model: version %d, newer than this conmux's %d"
                                % (where, v, M.VERSION))
        try:
            model = M.check_model(m)
        except (M.PatchError, TypeError, KeyError, AttributeError) as ex:
            raise SnapshotError("%s.model: %s" % (where, ex))
        model["shell"] = False
        notes = e.get("notes", [])
        if not isinstance(notes, list) or not all(isinstance(x, str) and len(x) < 1024
                                                  for x in notes) or len(notes) > 16:
            raise SnapshotError("%s.notes: a short list of text" % where)
        out.append({"id": pid, "window": win, "leaf": leaf, "model": model,
                    "notes": list(notes)})
    return {"version": ver, "server": data.get("server"), "session": name, "session_id": sid,
            "lineage": lineage, "panes": out}


def merge_crash(model, pd):
    """The model of an fm pane after a crash: the snapshot's (``model``, at
    most ``DEBOUNCE`` old, None when there is none) under what the PTY
    host's copy of the session model says, which the dead server sent after
    every change of it: the directories (a side whose directory differs
    starts there with no cursor and no selection) and the file the editor
    showed."""
    dirs = pd.get("dirs")
    if model is None:
        model = M.new_model(dirs[0], dirs[1]) if dirs else M.new_model()
    else:
        model = M.copy_model(model)
    if dirs:
        for i in (0, 1):
            side = model["sides"][i]
            try:
                path = M._path(dirs[i])
            except (M.PatchError, IndexError):
                continue
            if side["path"] != path:
                side.update(path=path, cursor=None, sel={}, sel_all=False)
    if "editor" in pd:
        ed = pd["editor"]
        try:
            model["editor"] = {"path": M._path(ed)} if ed is not None else None
        except M.PatchError:
            pass
    return model


# ---- the server's side --------------------------------------------------------------
class FmPersist(object):
    """Snapshots, their restore, the lineage and the per-session notices of
    one server (``core.Server`` creates it)."""

    def __init__(self, srv):
        self.srv = srv
        self.lineage = os.urandom(8).hex()
        self.trusted = set([self.lineage])
        self.timer = None
        self.dir = None
        self.failed = False
        self.written = {}               # session name -> bytes on disk (or being written)
        self.writing = False
        self.again = False
        self.writes = 0
        #: session name -> [toast text] for the first client that attaches to it
        self.notices = {}
        self.delay = DEBOUNCE
        try:
            self.delay = max(0.01, float(os.environ.get("CONMUX_FM_SNAPSHOT_DELAY") or DEBOUNCE))
        except ValueError:
            pass

    def stats(self):
        return {"writes": self.writes, "armed": self.timer is not None, "writing": self.writing,
                "delay": self.delay, "files": sorted(self.written), "lineage": self.lineage}

    def _dir(self):
        if self.dir is None and self.srv.state_dir is not None:
            try:
                self.dir = fm_dir(self.srv.state_dir, self.srv.name)
            except paths.PathError as e:
                if not self.failed:
                    self.failed = True
                    self.srv.log_error("file-manager snapshots: %s" % e)
        return self.dir

    def notice(self, session, text):
        lst = self.notices.setdefault(session, [])
        if text not in lst and len(lst) < 8:
            lst.append(text)

    def attached(self, c, s):
        """A client attached to ``s``: what went wrong restoring it."""
        msgs = self.notices.pop(s.name, None)
        if msgs and not c.readonly:
            for m in msgs:
                self.srv.send(c, proto.TOAST, proto.encode_toast(m[:4000], proto.TOAST_WARN, 0))
        elif msgs:
            self.notices[s.name] = msgs

    # ---- writing --------------------------------------------------------------
    def fm_changed(self, p, s, applied):
        """``FmService.on_change``: a model changed."""
        self.dirty(s)
        if "editor" in applied or any("path" in sp for sp in applied.get("sides", {}).values()):
            self.srv._model_dirty = True        # the PTY host's copy names them

    def cares(self, s):
        return s.name in self.written or any(getattr(p, "kind", "pty") == "fm"
                                             for w in s.windows for p in w.panes.values())

    def dirty(self, s=None):
        """Something a snapshot holds changed (``s``: in that session; a
        session without fm panes that has no snapshot is no change)."""
        if s is not None and not self.cares(s):
            return
        if self.writing:
            self.again = True
            return
        if self.timer is None and self.srv.state_dir is not None and self.srv.loop.running:
            self.timer = self.srv.loop.call_later(self.delay, self._fire)

    def _plan(self):
        """``(writes, removes)``: snapshots that changed, files to drop."""
        live = {}
        for s in self.srv.sessions:
            raw = encode_session(self.srv.name, s, self.lineage)
            if raw is not None:
                live[s.name] = raw
        writes = [(n, raw) for n, raw in live.items() if self.written.get(n) != raw]
        removes = [n for n in self.written if n not in live]
        return writes, removes

    def _fire(self):
        self.timer = None
        d = self._dir()
        if d is None:
            return
        writes, removes = self._plan()
        if not writes and not removes:
            return
        pool = self.srv.fs.pool
        self.writing = True
        self.again = False

        def done(errors, exc):
            self.writing = False
            failed = set(n for n, _e in (errors or ()))
            if exc is not None:
                failed = set(n for n, _r in writes) | set(removes)
                errors = [("*", repr(exc))]
            for n, raw in writes:
                if n not in failed:
                    self.written[n] = raw
                    self.writes += 1
            for n in removes:
                if n not in failed:
                    self.written.pop(n, None)
            if errors:
                if not self.failed:
                    self.failed = True
                    self.srv.log_error("file-manager snapshot: %s" % (errors,))
            else:
                self.failed = False
            if self.again:
                self.again = False
                self.dirty()
        if not pool.submit(_write_job, (d, writes, removes), done):
            self.writing = False

    def final(self):
        """The server stops cleanly: write what changed now, synchronously."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        d = self._dir()
        if d is None:
            return
        writes, removes = self._plan()
        errors = _write_job(d, writes, removes)
        if errors:
            self.srv.log_error("file-manager snapshot: %s" % (errors,))

    # ---- a fresh start ----------------------------------------------------------
    def begin(self):
        """A server that starts fresh: the snapshots the last one left
        become the pending ones (``saved/``)."""
        d = self._dir()
        if d is None:
            return
        try:
            names = os.listdir(d)
        except OSError:
            return
        try:
            sd = paths.private_subdir(d, SAVED)
        except paths.PathError as e:
            self.srv.log_error("file-manager snapshots: %s" % e)
            return
        for n in names:
            if not n.endswith(".json") or n.startswith("."):
                continue
            try:
                st = os.lstat(os.path.join(d, n))
                if stat.S_ISREG(st.st_mode):
                    os.replace(os.path.join(d, n), os.path.join(sd, n))
            except OSError as e:
                self.srv.log_error("file-manager snapshot %s: %s" % (n, e))

    def _read(self, path, session):
        """The snapshot at ``path`` or None; a damaged one is set aside and
        the session told."""
        try:
            return read_snapshot(path, self.srv.name)
        except FileNotFoundError:
            return None
        except SnapshotError as e:
            self.srv.log_error("file-manager snapshot %s: %s: set aside" % (path, e))
            try:
                os.replace(path, path + ".damaged")
            except OSError:
                pass
            self.notice(session, "file manager: the saved state of session %s was not used (%s); "
                        "the panels start in their directories" % (session, e))
            return None

    # ---- restore after reboot or kill-server (X7.3) -----------------------------
    def restored(self, s):
        """Session ``s`` was just rebuilt by ``restore`` / ``new -A``: its
        fm panes get the models of the pending snapshot of that name."""
        d = self._dir()
        if d is None:
            return 0
        path = os.path.join(d, SAVED, s.name + ".json")
        data = self._read(path, s.name)
        if data is None:
            return 0
        byplace = dict(((e["window"], e["leaf"]), e) for e in data["panes"])
        n = 0
        for w, k, p in _fm_panes(s):
            e = byplace.get((w.index, k))
            if e is None:
                continue
            self.apply_model(p, e["model"])
            for note in e["notes"]:
                self.notice(s.name, "file manager: " + note)
            n += 1
        if data.get("lineage"):
            self.trusted.add(data["lineage"])
        try:
            os.unlink(path)
        except OSError:
            pass
        self.dirty(s)
        return n

    # ---- crash restart ----------------------------------------------------------------
    def load_current(self, name, sid):
        """``{pane id: entry}`` of the snapshot the crashed server wrote for
        session ``name`` (its id ``sid`` must match), or {}."""
        d = self._dir()
        if d is None:
            return {}
        try:
            paths.valid_name(name)
        except paths.PathError:
            return {}
        data = self._read(os.path.join(d, name + ".json"), name)
        if data is None:
            return {}
        if data["session_id"] and data["session_id"] != sid:
            return {}
        if data.get("lineage"):
            self.trusted.add(data["lineage"])
        return dict((e["id"], e) for e in data["panes"])

    # ---- panes ------------------------------------------------------------------------
    def apply_model(self, p, model):
        """Give fm pane ``p`` the (checked) ``model``; the shell flag is the
        pane's own."""
        m = M.copy_model(model)
        m["shell"] = bool(p.pid)
        p.fm = m
        p.rev += 1

    def resync_clients(self):
        """After an upgrade: every client that shows file-manager panes gets
        their models again with ``resync`` (its listings, watches and reads
        were the old process's; it opens them again)."""
        for p in self.srv.ps.panes.values():
            if getattr(p, "kind", "pty") != "fm" or p.window is None:
                continue
            body = dict(p.fm, resync=True)
            for c in list(p.window.session.clients):
                if c.caps & proto.CAP_FS:
                    self.srv.send(c, proto.FM_STATE, proto.encode_fm_state(
                        0, p.id, p.rev, proto.FMS_FULL, 0, body))

    def export_panes(self):
        """Per fm pane what an upgrade hands to the new process (plain data)."""
        out = {}
        for p in self.srv.ps.panes.values():
            if getattr(p, "kind", "pty") != "fm":
                continue
            out[p.id] = {"model": M.copy_model(p.fm), "rev": p.rev, "env": list(p.env),
                         "shell_kind": p.shell_kind, "osc7": p.osc7,
                         "line": [p.line.count, p.line.esc, p.line._csi],
                         "cd_owed": p.cd_owed,
                         "cd_sent": M.b2s(p.cd_sent) if p.cd_sent is not None else None,
                         "shell_cwd": M.b2s(p.shell_cwd) if p.shell_cwd is not None else None}
        return out

    def adopt_pane(self, pd, rec, snap, sp, fstate, current):
        """An fm pane taken over from another server (``core.Server.adopt``):
        ``rec`` the PTY host's record of its shell (None: no shell runs),
        ``fstate`` what an upgrade handed over for it (None after a crash),
        ``current`` the crashed server's snapshot entries of its session."""
        from conmux import fm_server
        srv = self.srv
        ps = srv.ps
        pane_id = pd["id"]
        dirs = pd.get("dirs") or ["/", "/"]

        def factory(pid_, cols, rows, argv, **kw):
            return fm_server.FmPane(pid_, cols, rows, dirs[0], dirs[1], (), **kw)
        p = ps.adopt(pane_id, pd["argv"] if rec is not None else [], pd["cols"], pd["rows"],
                     pid=rec[0] if rec is not None else 0, snapshot=snap, spill=sp,
                     factory=factory)
        if snap is None:
            p.vt.title = fm_server.WINDOW_NAME
        model = None
        if fstate is not None:
            try:
                model = M.check_model(fstate["model"])
            except (M.PatchError, TypeError, KeyError, AttributeError):
                model = None
            p.rev = fstate.get("rev", 0)
            p.env = list(fstate.get("env") or [])
            if rec is not None:
                line = fstate.get("line") or [0, True, 0]
                p.line.count, p.line.esc, p.line._csi = line[0], bool(line[1]), line[2]
                p.osc7 = fstate.get("osc7") or ""
                p.cd_owed = bool(fstate.get("cd_owed"))
                cs = fstate.get("cd_sent")
                p.cd_sent = M.s2b(cs) if cs is not None else None
                sc = fstate.get("shell_cwd")
                p.shell_cwd = M.s2b(sc) if sc is not None else None
        else:
            e = (current or {}).get(pane_id)
            model = merge_crash(e["model"] if e is not None else None, pd)
            if rec is not None:
                p.line.esc = True           # what was typed before the crash is not known
                p.line.count = 1
        if model is None:
            model = M.new_model(dirs[0], dirs[1])
        self.apply_model(p, model)
        if rec is not None:
            p.argv = list(pd["argv"])
            p.shell_kind = (fstate or {}).get("shell_kind") or M.shell_kind(p.argv[0] if p.argv
                                                                           else "sh")
            if p.shell_cwd is None:
                p.shell_cwd = fm_server._readlink(rec[0])
        else:
            p.argv = []
            p.pid = 0
        return p

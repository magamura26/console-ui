"""Unfinished jobs when a server starts (F6.2) and the summary of what the
jobs did while nobody was attached.

At start (``start``) the server connects to the job host of its name when
one runs (its socket answers: the server crashed, was killed, or this is
the server the PTY host started after a crash) and starts one only when
unfinished journals wait in ``<state dir>/jobs`` (after a reboot or a
``kill -9`` of the host); otherwise no host runs until the first job.

Persistent jobs. A job is started *persistent* unless its options say
``"persistent": false``; a START without the option gets the default of
``<config dir>/jobs.json`` (``{"persistent": true}``, the default when the
file is missing; the file must be the user's own and not writable by
others). The option is recorded in the job's journal header, so the
decision is the one made when the job started. When a host says hello
(the server (re)connected or started it), every job in state
``interrupted`` (found unfinished in its journal when the host started)
that is persistent is resumed (``control resume``); the others wait for a
yes in the jobs panel. Nothing here changes what a job does or where it
writes: the journal's header is the job.

The summary. While no read-write client is attached to any session, the
outcome of every job is noted: finished, failed (or cancelled), resumed
after a restart, waiting (for a yes, or with an open question). The first
read-write client that attaches gets one toast with the counts and the
first names (the jobs panel lists the rest); then the notes are dropped.
They are kept in ``<state dir>/notices/<server>.jobs.json`` (0600 in a 0700
directory), so a restart or a reboot before anybody attached does not lose
them and a summary is shown once.

After a reboot nothing runs until a server is started (``conmux new``,
``conmux attach``, ``conmux restore``): see ``docs/journal.md`` for a
``systemd --user`` unit and a shell-profile line that start one at login.

Standard library and conmux modules; no UI module.
"""
import json
import os
import stat
import time

from conmux import paths
from conmux import proto

__all__ = ["JobsRestore", "load_default", "has_unfinished", "job_name", "summary_text"]

#: jobs remembered for the summary at most
MAX_NOTED = 200
#: names shown per kind in the toast
NAMES = 2
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def config_path():
    return os.path.join(paths.config_dir_path(), "jobs.json")


def load_default(path=None):
    """``(persistent default, error or None)`` from the user's
    ``jobs.json``; a file that is not the user's own, writable by others,
    too large or not ``{"persistent": bool}`` is ignored (with the
    error)."""
    path = path or config_path()
    try:
        fd = os.open(path, os.O_RDONLY | _O_CLOEXEC | _O_NONBLOCK)
    except FileNotFoundError:
        return True, None
    except OSError as e:
        return True, "cannot read %s: %s" % (path, e.strerror or e)
    try:
        st = os.fstat(fd)
        dst = os.stat(os.path.dirname(path))
        for what, s in (("file", st), ("directory", dst)):
            if os.name == "posix" and (s.st_uid != os.getuid() or s.st_mode & 0o022):
                return True, "%s %s is not yours alone: ignored" % (what, path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return True, "%s is not a small regular file: ignored" % path
        raw = os.read(fd, 65537)
    except OSError as e:
        return True, "cannot read %s: %s" % (path, e.strerror or e)
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return True, "%s is not valid JSON: %s" % (path, e)
    if not isinstance(data, dict) or set(data) - {"persistent"} or not isinstance(
            data.get("persistent", True), bool):
        return True, '%s: only {"persistent": true|false} is known' % path
    return data.get("persistent", True), None


def has_unfinished(state_dir):
    """True when ``<state dir>/jobs`` holds a journal of a job that did not
    end (the host is not asked: none may run)."""
    try:
        names = os.listdir(os.path.join(state_dir, "jobs"))
    except OSError:
        return False
    return any(n.endswith(".journal") for n in names)


def job_name(summary):
    """A short name of a job: its operation and first source (or target)."""
    srcs = summary.get("sources") or []
    first = srcs[0] if srcs else (summary.get("target") or "")
    base = os.path.basename(str(first).rstrip("/")) or str(first)
    more = " (+%d)" % (len(srcs) - 1) if len(srcs) > 1 else ""
    return "%s %s%s" % (summary.get("op", "job"), base, more)


_KINDS = (("done", "finished"), ("failed", "failed"), ("resumed", "resumed after a restart"),
          ("waiting", "wait for a yes"))


def summary_text(noted):
    """The toast for ``noted`` ({job id: {name, done, failed, resumed,
    waiting}}), or None when there is nothing to say."""
    parts = []
    for key, label in _KINDS:
        names = [v["name"] for _k, v in sorted(noted.items()) if v.get(key)]
        if not names:
            continue
        shown = ", ".join(names[:NAMES]) + (", ..." if len(names) > NAMES else "")
        if key == "waiting" and len(names) == 1:
            label = "waits for a yes"
        parts.append("%d %s (%s)" % (len(names), label, shown))
    if not parts:
        return None
    return "jobs while nobody was attached: %s; the jobs panel shows them" % "; ".join(parts)


class JobsRestore(object):
    """F6.2 for one server (``core.Server`` creates it after its
    ``JobService``)."""

    def __init__(self, srv):
        self.srv = srv
        self.svc = srv.jobs
        self.default, err = load_default()
        if err:
            srv.log_error("jobs: %s" % err)
        self.noted = {}
        self.since = time.time()
        self.path = None
        self.resumed = 0                # jobs resumed by this server
        self.delivered = 0
        self.svc.spec_hook = self.fill_spec
        self.svc.on_hello.append(self.host_up)
        self.svc.on_event.append(self.event)
        srv.on_client_gone.append(self.client_gone)
        self._load()

    def stats(self):
        return {"default": self.default, "noted": dict(self.noted), "resumed": self.resumed,
                "delivered": self.delivered, "since": self.since}

    # ---- start --------------------------------------------------------------------
    def start(self):
        """At server start (fresh, or after a crash): link to the host."""
        sd = self.srv.state_dir
        return self.svc.connect_at_start(spawn=sd is not None and has_unfinished(sd))

    def fill_spec(self, spec):
        """A START: the ``persistent`` option checked, the default filled in."""
        if not isinstance(spec, dict):
            return spec
        opts = spec.get("options")
        if opts is None:
            opts = {}
        if not isinstance(opts, dict):
            return spec                 # the host refuses it
        if "persistent" in opts:
            if not isinstance(opts["persistent"], bool):
                raise ValueError("persistent must be true or false")
            return spec
        out = dict(spec)
        out["options"] = dict(opts, persistent=self.default)
        return out

    def host_up(self, hello):
        """A host said hello: resume what is persistent, note the rest."""
        changed = False
        for j in hello.get("jobs") or ():
            jid = j.get("job")
            if not isinstance(jid, str):
                continue
            st = j.get("state")
            if st == "interrupted":
                if j.get("persistent", True):
                    self._resume(jid)
                    changed |= self._note(j, resumed=True, waiting=False, force=True)
                else:
                    changed |= self._note(j, waiting=True, force=True)
            elif st in ("done", "failed", "cancelled") and (j.get("ended") or 0) >= self.since:
                changed |= self._note(j, done=st == "done", failed=st != "done")
        if changed:
            self._save()
            self._deliver_now()

    def _resume(self, jid):
        def done(ok, res):
            if not ok:
                self.srv.log_error("jobs: resume of %s: %s" % (jid, res.get("message") or res))
        done.internal = True
        self.resumed += 1
        self.svc.call({"op": "control", "job": jid, "action": "resume"}, done)

    def event(self, kind, body):
        if kind != proto.JE_STATE or self._readers():
            return
        jid = body.get("job")
        st = body.get("state")
        if not isinstance(jid, str):
            return
        changed = False
        if st == "done":
            changed = self._note(body, done=True, waiting=False)
        elif st in ("failed", "cancelled"):
            changed = self._note(body, failed=True, waiting=False)
        elif st == "waiting" or (st == "interrupted" and not body.get("persistent", True)):
            changed = self._note(body, waiting=True)
        elif jid in self.noted and self.noted[jid].get("waiting"):
            changed = self._note(body, waiting=False)
        if changed:
            self._save()

    def _note(self, summary, force=False, **flags):
        """Note flags of a job; True when the notes changed."""
        if not force and self._readers():
            return False
        jid = summary["job"]
        cur = self.noted.get(jid)
        if cur is None:
            if len(self.noted) >= MAX_NOTED or not any(flags.values()):
                return False
            cur = self.noted[jid] = {"name": job_name(summary)}
        old = dict(cur)
        for k, v in flags.items():
            if v:
                cur[k] = True
            else:
                cur.pop(k, None)
        return cur != old

    # ---- clients --------------------------------------------------------------------
    def _readers(self, but=None):
        """Read-write clients attached to a session (but ``but``)."""
        return [c for c in self.srv.clients.values()
                if c is not but and c.session is not None and not c.readonly
                and not c.closing and c.mode == "attach"]

    def attached(self, c, s):
        """A client attached: the first read-write one gets the summary."""
        if c.readonly or c.mode != "attach" or self._readers(but=c):
            return
        self._deliver(c)

    def _deliver_now(self):
        rs = self._readers()
        if rs:
            self._deliver(max(rs, key=lambda c: c.used))

    def _deliver(self, c):
        text = summary_text(self.noted)
        if text is None:
            return
        failed = any(v.get("failed") or v.get("waiting") for v in self.noted.values())
        self.srv.send(c, proto.TOAST, proto.encode_toast(
            text[:4000], proto.TOAST_WARN if failed else proto.TOAST_INFO, 0))
        self.delivered += 1
        self.noted = {}
        self._save()

    def client_gone(self, c):
        if c.mode == "attach" and c.hello and not c.readonly and not self._readers(but=c):
            self.since = time.time()
            self._save()

    # ---- the file -------------------------------------------------------------------
    def _file(self):
        if self.path is None and self.srv.state_dir is not None:
            try:
                d = paths.private_subdir(self.srv.state_dir, "notices")
                self.path = os.path.join(d, self.srv.name + ".jobs.json")
            except paths.PathError as e:
                self.srv.log_error("jobs summary: %s" % e)
        return self.path

    def _load(self):
        path = self._file()
        if path is None:
            return
        try:
            fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC | _O_NONBLOCK)
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022
                    or st.st_size > (1 << 20)):
                raise ValueError("not a file of yours alone")
            data = json.loads(os.read(fd, 1 << 20).decode("utf-8"))
            noted = data.get("jobs") if isinstance(data, dict) else None
            if data.get("version") != 1 or not isinstance(noted, dict):
                raise ValueError("not a summary of this version")
            for jid, v in list(noted.items())[:MAX_NOTED]:
                if (isinstance(jid, str) and isinstance(v, dict)
                        and isinstance(v.get("name"), str)):
                    self.noted[jid] = dict((k, True) for k in ("done", "failed", "resumed",
                                                              "waiting") if v.get(k) is True)
                    self.noted[jid]["name"] = v["name"][:200]
            since = data.get("since")
            if isinstance(since, (int, float)):
                self.since = min(self.since, float(since))
        except (OSError, ValueError, UnicodeDecodeError, AttributeError) as e:
            self.srv.log_error("jobs summary %s: %s: removed" % (path, e))
            try:
                os.unlink(path)
            except OSError:
                pass
        finally:
            os.close(fd)

    def _save(self):
        path = self._file()
        if path is None:
            return
        from conmux import fm_persist
        try:
            if not self.noted:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                return
            raw = json.dumps({"version": 1, "since": self.since, "jobs": self.noted},
                             sort_keys=True).encode("ascii")
            fm_persist.write_atomic(os.path.dirname(path), os.path.basename(path), raw)
        except (OSError, paths.PathError) as e:
            self.srv.log_error("jobs summary: %s" % e)

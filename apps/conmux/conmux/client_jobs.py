"""The client side of jobs (F3.3): copy, move and delete from the panels, the
jobs panel, the questions a job asks.

    JobsClient      JOB_REQ / JOB_RESULT / JOB_EVENT of this connection:
                    one table of job summaries kept by the events of one
                    ``JR_WATCH``; the watch is on only while it is needed
                    (the jobs panel is open, a job of ours was just
                    started, or a job we know is still alive) and nothing
                    is asked on a timer. Toasts when a job ends or needs an
                    answer; the dialog for a question of a job this client
                    started; selection cleared for names a job moved,
                    deleted or copied
    JobsPanel       the jobs panel (modal, like the process panel): running,
                    paused, waiting and finished jobs with progress, speed,
                    ETA and the current file; pause, resume, cancel, limit,
                    policy, answer; the journals' history below
    fm_action       F5 / F6 / F8 and their Shift forms on the panels:
                    Far-style dialogs, then JR_START
    commands        the "Jobs" entry of the conmux View menu

Everything the user sees that can hold a file name goes through
``client_forms.vis``. A read-only client sees the panel and the toasts and
cannot start, control or answer (the server would refuse; the keys say so).
"""
import posixpath

from conmux import client_forms as CF
from conmux import fm_model as M
from conmux import proto as P
from conmux.client_conn import ServerGone
from conmux.client_forms import fmt_eta, fmt_rate, fmt_size, run_form, vis

__all__ = ["JobsClient", "panel_class", "open_panel", "fm_action", "commands"]

LIVE = ("queued", "scanning", "running", "paused", "waiting")
ENDED = ("done", "failed", "cancelled")
#: finished jobs kept in the client's table (the journals hold the rest)
KEEP = 200
#: file errors kept per job (for the details)
KEEP_ERRORS = 100
OVERWRITE = [("ask", "ask"), ("overwrite", "overwrite"), ("skip", "skip"), ("newer", "newer"),
             ("rename", "rename")]
VERIFY = [("size", "size"), ("sha256", "sha256"), ("md5", "md5")]
UNATTENDED = [("wait", "wait"), ("skip", "skip"), ("overwrite", "overwrite"),
              ("newer", "newer"), ("rename", "rename")]
_OP_LABEL = {"copy": "Copy", "move": "Move", "delete": "Delete", "trash": "Trash",
             "find": "Find", "du": "Folder sizes", "checksum": "Checksum", "verify": "Verify",
             "compare": "Compare", "rename": "Rename", "utime": "Times", "chmod": "Attributes",
             "chown": "Owner", "symlink": "Link", "mkdir": "Make folder",
             "extract": "Extract", "pack": "Pack", "zip-add": "Add to zip",
             "zip-delete": "Delete from zip"}
#: jobs that look and keep rows instead of changing files
QUERY_OPS = ("find", "du", "verify", "compare")


def _err(res):
    if isinstance(res, dict):
        return res.get("message") or res.get("error") or "failed"
    return str(res)


def _role(state):
    return {"done": "success", "failed": "danger", "cancelled": "warning", "waiting": "warning",
            "paused": "textDim", "queued": "textDim", "interrupted": "warning"}.get(state, "text")


def describe(job):
    """The sources and target of a job summary as one safe line."""
    srcs = job.get("sources") or []
    if not srcs:
        what = ""
    else:
        what = vis(posixpath.basename(srcs[0].rstrip("/")) or srcs[0])
        if len(srcs) > 1:
            what += " +%d" % (len(srcs) - 1)
    target = job.get("target")
    if target:
        what += (" -> " if what else "") + vis(target)
    if job.get("host"):
        what = "[%s] %s" % (vis(job["host"]), what)         # F7.8: a job of another host
    return what


def progress_text(j):
    """``"45%  12.3 MiB/s  ETA 0:12"`` or a file count."""
    bt, b = j.get("bytes_total") or 0, j.get("bytes") or 0
    ft, f = j.get("files_total") or 0, j.get("files") or 0
    if j.get("state") in ("done",):
        return "%d files  %s" % (f, fmt_size(b)) if b else "%d files" % f
    if bt:
        pct = min(100, int(100.0 * b / bt))
        return "%3d%%  %s  ETA %s" % (pct, fmt_rate(j.get("speed")), fmt_eta(j.get("eta")))
    if ft:
        return "%d/%d files" % (f, ft)
    return "%d files" % f if f else ""


# ---- the connection's part ---------------------------------------------------------------

class JobsClient(object):
    """See the module text. ``app.fm.jobs`` of a ``ClientApp``."""

    def __init__(self, app):
        self.app = app
        self.req = 0
        self.cbs = {}
        self.jobs = {}              # id -> summary
        self.history = []           # summaries of finished journals (JR_LIST)
        self.errors = {}            # id -> [(path, error, message)]
        self.own = {}               # id -> what this client started (names, panel, ...)
        self.watching = False
        self.starting = 0           # JR_START requests in flight
        self.panel = None
        self.loaded = False         # a JR_LIST answer has arrived (this connection)
        self.probed = False
        self.dialog = False         # a question dialog or a job form is open
        self.deferred = set()       # (job, question) the user dismissed with Esc
        self.host_up = None
        self.events_in = 0
        self.watches_sent = 0
        self.listeners = []         # fn(summary): called for every change of a job (F7 lists)
        self.rhost = None           # F7.8: the remote host whose job host this client talks to
        self.forward = {}           # F7.8: id of a job of another host or a transfer -> an object
                                    # with control(jid, action, value, cb) and answer(jid, q, ...)

    # ---- plumbing ----------------------------------------------------------------
    @property
    def available(self):
        conn = self.app.conn
        return conn is not None and bool((conn.caps or 0) & P.CAP_JOBS)

    @property
    def readonly(self):
        return self.app.readonly

    def send(self, op, body, cb=None):
        """JOB_REQ; ``cb(ok, result)``. False when it was not sent."""
        conn = self.app.conn
        if conn is None or conn.closed or not self.available:
            if cb is not None:
                cb(False, {"error": "no-host", "message": "the server has no job host"})
            return False
        self.req += 1
        req = self.req
        try:
            payload = P.encode_job_req(req, op, body)
        except P.ProtocolError as e:
            if cb is not None:
                cb(False, {"error": "bad-args", "message": str(e)})
            return False
        if cb is not None:
            self.cbs[req] = cb
        try:
            conn.send_msg(P.JOB_REQ, payload)
        except ServerGone as e:
            self.cbs.pop(req, None)
            self.app.lost(e.reason, retry=True)
            return False
        self.app._after_send()
        return True

    def reconnected(self):
        """A new connection: the watch, the answers owed and the
        questions of the old one are gone."""
        self.cbs.clear()
        self.watching = False
        self.loaded = False
        self.probed = False
        self.starting = 0
        if self.panel is not None or any(j.get("state") in LIVE for j in self.jobs.values()):
            self.update_watch()

    def on_message(self, mtype, payload):
        if mtype == P.JOB_RESULT:
            req, ok, res = P.decode_job_result(payload)
            cb = self.cbs.pop(req, None)
            if cb is not None:
                cb(ok, res)
        elif mtype == P.JOB_EVENT:
            kind, body = P.decode_job_event(payload)
            self.events_in += 1
            self.event(kind, body)

    def changed(self):
        if self.panel is not None:
            self.panel.rebuild()
        self.app.invalidate()

    # ---- the watch ----------------------------------------------------------------
    def want_watch(self):
        if self.panel is not None or self.starting:
            return True
        return any(j.get("state") in LIVE for j in self.jobs.values())

    def update_watch(self):
        """Send JR_WATCH when the wish changed; its answer is the list.
        True when a watch was just switched on."""
        want = self.want_watch() and self.available
        if want == self.watching:
            return False
        self.watching = want
        self.watches_sent += 1
        if want:
            self.send(P.JR_WATCH, {"on": True}, self._listed)
        else:
            self.send(P.JR_WATCH, {"on": False})
        return want

    def refresh_list(self):
        self.send(P.JR_LIST, {}, self._listed)

    def _listed(self, ok, res):
        if not ok:
            if self.panel is not None:
                self.panel.status = "jobs: %s" % _err(res)
            self.changed()
            return
        self.loaded = True
        seen = set()
        for s in res.get("jobs", []):
            if isinstance(s, dict) and "job" in s:
                seen.add(s["job"])
                self._set(s, live=True)
        known = set(self.jobs) | seen
        self.history = [h for h in res.get("history", [])
                        if isinstance(h, dict) and h.get("job") not in known]
        self.history.sort(key=lambda h: h.get("ended") or h.get("created") or 0, reverse=True)
        for jid in seen:
            for fn in list(self.listeners):
                fn(self.jobs[jid])
        self.changed()
        self.update_watch()
        self.maybe_dialog()

    def probe(self):
        """After attaching: ask once whether a job host with jobs is
        there (``job-status`` starts none) and watch if so."""
        if self.probed or self.readonly or not self.available:
            return
        self.probed = True
        from conmux import client_overlays as O

        def got(ok, res):
            if ok and res.get("connected") and res.get("jobs"):
                self.refresh_list()
                self.watching = True
                self.send(P.JR_WATCH, {"on": True}, self._listed)
        O.ask(self.app, "job-status", {}, got)

    # ---- events ---------------------------------------------------------------------
    def _set(self, s, live=False):
        """Store a summary; returns the old one."""
        jid = s["job"]
        old = self.jobs.get(jid)
        s.setdefault("questions", [])
        self.jobs[jid] = s
        s_state = s.get("state")
        o_state = old.get("state") if old is not None else None
        if s_state in ENDED and o_state is not None and o_state not in ENDED:
            self.finished(s)
        elif s_state in ENDED and old is None and jid in self.own:
            self.finished(s)
        elif s_state in ENDED:
            self.own_done(s)
        ended = [k for k, j in self.jobs.items() if j.get("state") in ENDED]
        if len(ended) > KEEP:
            ended.sort(key=lambda k: self.jobs[k].get("ended") or 0)
            for k in ended[:len(ended) - KEEP]:
                self.jobs.pop(k, None)
                self.errors.pop(k, None)
        return old

    def event(self, kind, body):
        jid = body.get("job")
        if kind == P.JE_STATE:
            if jid is None:
                return
            self._set(body)
            self.maybe_dialog()
        elif kind == P.JE_PROGRESS:
            j = self.jobs.get(jid)
            if j is None:
                j = self.jobs[jid] = {"job": jid, "op": "?", "sources": [], "target": None,
                                      "questions": []}
                self.refresh_list()
            for k in ("state", "bytes", "bytes_total", "files", "files_total", "current", "speed",
                      "eta", "errors", "skipped", "found"):
                if k in body:
                    j[k] = body[k]
        elif kind == P.JE_QUESTION:
            j = self.jobs.get(jid)
            if j is not None:
                qs = [q for q in j.get("questions", []) if q.get("question") != body.get("question")]
                qs.append(dict((k, v) for k, v in body.items()))
                j["questions"] = qs
                if jid not in self.own:
                    self.app.toast("%s job needs an answer (Jobs panel)"
                                   % _OP_LABEL.get(j.get("op"), j.get("op")), "warning", 4)
                self.maybe_dialog()
        elif kind == P.JE_ANSWERED:
            j = self.jobs.get(jid)
            if j is not None:
                j["questions"] = [q for q in j.get("questions", [])
                                  if q.get("question") != body.get("question")]
        elif kind == P.JE_FILE:
            lst = self.errors.setdefault(jid, [])
            if len(lst) < KEEP_ERRORS:
                lst.append((body.get("path", ""), body.get("error", ""), body.get("message", "")))
        elif kind == P.JE_HOST:
            up = body.get("state") == "up"
            if self.host_up is not None and up != self.host_up:
                self.app.toast("job host %s" % ("is back" if up else "is gone"),
                               "info" if up else "warning", 3)
            self.host_up = up
            if up and self.watching:
                self.refresh_list()
        j = self.jobs.get(jid)
        if j is not None:
            for fn in list(self.listeners):
                fn(j)
        self.changed()

    def finished(self, j):
        """A job we saw alive has ended."""
        if j.get("rjob") is not None:
            return                  # a copy of a job of another host: its own client says it
        op = j.get("op")
        label = _OP_LABEL.get(op, op or "job")
        st = j["state"]
        if st == "done" and op in QUERY_OPS:
            found = j.get("found")
            self.app.toast("%s done%s" % (label, (": %d found" % found) if found is not None
                                          and op == "find" else ""), "success", 3)
        elif st == "done":
            extra = []
            if j.get("errors"):
                extra.append("%d errors" % j["errors"])
            if j.get("skipped"):
                extra.append("%d skipped" % j["skipped"])
            self.app.toast("%s done: %d files%s" % (label, j.get("files") or 0,
                                                    (", " + ", ".join(extra)) if extra else ""),
                           "warning" if extra else "success", 4)
        elif st == "failed":
            self.app.toast("%s failed: %s" % (label, vis(j.get("message") or "")), "danger", 5)
        else:
            self.app.toast("%s cancelled" % label, "warning", 3)
        self.own_done(j)
        self.update_watch()

    def own_done(self, j):
        """Selection of names a job moved, deleted or (ours) copied is
        cleared in the panels that show them; lists of results lose the
        rows of what was moved or deleted."""
        if j.get("state") != "done" or j.get("rjob") is not None:
            return
        jid = j["job"]
        op = j.get("op")
        info = self.own.get(jid)
        if op not in ("move", "delete", "trash") and info is None:
            return
        if info is not None:
            if info.get("cleared"):
                return
            info["cleared"] = True
            if info.get("find") or op in QUERY_OPS or op in ("checksum", "chmod", "chown", "utime"):
                return
        fmc = self.app.fm
        by_parent = {}
        if info is not None and info.get("names") is not None and info.get("parent") is not None:
            by_parent[info["parent"].rstrip("/") or "/"] = list(info["names"])
        else:
            for s in j.get("sources") or []:
                by_parent.setdefault(posixpath.dirname(s.rstrip("/")) or "/", []).append(
                    posixpath.basename(s.rstrip("/")))
        gone = op in ("move", "delete", "trash")
        want = info["host"] if info is not None and "host" in info else self.rhost
        for ctl in list(fmc.ctls.values()):
            for i in (0, 1):
                lst = ctl.list_of(i)
                st = ctl.state(lst)
                if st.path is None or st.host is not want:
                    continue        # F7.8: only the panels of the host the job ran on
                names = by_parent.get(M.b2s(st.path).rstrip("/") or "/")
                if names and lst.source is not None:
                    lst.mark_names(names, False, self.app)
                    rm = getattr(lst.source, "remove", None)
                    if gone and rm is not None:
                        rm(names)

    # ---- own jobs ---------------------------------------------------------------------
    def start(self, spec, info=None, quiet=False, on_started=None, on_failed=None):
        """Start a job (``spec`` is a JR_START body); ``info`` what to
        remember of it for the selection and the dialogs; ``on_failed(message)``
        when it could not be started."""
        if self.readonly:
            self.app.toast("read-only: jobs cannot be started", "warning", 3)
            if on_failed is not None:
                on_failed("read-only")
            return False
        if not self.available:
            self.app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
            if on_failed is not None:
                on_failed("the server has no job host")
            return False
        self.starting += 1
        self.update_watch()
        label = _OP_LABEL.get(spec.get("op"), spec.get("op"))

        def got(ok, res):
            self.starting = max(0, self.starting - 1)
            if not ok:
                self.app.toast("%s: %s" % (label, vis(_err(res))), "danger", 5)
                self.update_watch()
                if on_failed is not None:
                    on_failed(_err(res))
                return
            jid = res.get("job")
            summ = res.get("summary")
            self.own[jid] = dict(info or {})
            if isinstance(summ, dict) and jid not in self.jobs:
                self._set(summ)
            elif jid in self.jobs and self.jobs[jid].get("state") in ENDED:
                self.finished(self.jobs[jid])
            if not quiet:
                self.app.toast("%s started (jobs: Commands > Jobs)" % label, "info", 2)
            if on_started is not None:
                on_started(jid)
            self.changed()
            self.update_watch()
            self.maybe_dialog()
        sent = self.send(P.JR_START, spec, got)
        if not sent:
            self.starting = max(0, self.starting - 1)
            if on_failed is not None:
                on_failed("the job could not be sent")
        return sent

    def control(self, jid, action, value=None, cb=None):
        if self.readonly:
            self.app.toast("read-only: jobs cannot be controlled", "warning", 3)
            return
        fw = self.forward.get(jid)
        if fw is not None:
            fw.control(jid, action, value, cb)
            return

        def got(ok, res):
            if not ok:
                self.app.toast("job: %s" % vis(_err(res)), "danger", 4)
            elif isinstance(res.get("summary"), dict):
                self._set(res["summary"])
                self.changed()
            if cb is not None:
                cb(ok, res)
        body = {"job": jid, "action": action}
        if value is not None:
            body["value"] = value
        self.send(P.JR_CONTROL, body, got)

    def control_results(self, jid, first, count, cb):
        """The result rows ``first`` ... of a job (JR_CONTROL ``results``):
        ``cb(ok, result)``; the result has ``rows``, ``total``, ``kept``,
        ``truncated``, ``state``."""
        self.send(P.JR_CONTROL, {"job": jid, "action": "results",
                                 "value": {"first": first, "count": count}}, cb)

    def forget_results(self, jid, cancel=False):
        """A list of results is closed: the job is cancelled when it still
        runs, its rows are let go."""
        if self.readonly:
            return
        if cancel:
            self.send(P.JR_CONTROL, {"job": jid, "action": "cancel"})
        self.send(P.JR_CONTROL, {"job": jid, "action": "release"})

    def answer(self, jid, q, answer, all_=False, name=None):
        if self.readonly:
            self.app.toast("read-only: jobs cannot be answered", "warning", 3)
            return
        fw = self.forward.get(jid)
        if fw is not None:
            fw.answer(jid, q, answer, all_, name)
            return
        body = {"job": jid, "question": q["question"], "answer": answer}
        if all_:
            body["all"] = True
        if name:
            body["name"] = name

        def got(ok, res):
            if not ok:
                self.app.toast("answer: %s" % vis(_err(res)), "danger", 4)
        self.send(P.JR_ANSWER, body, got)

    # ---- questions ---------------------------------------------------------------------
    def next_question(self, own_only=True):
        for jid, j in self.jobs.items():
            if own_only and jid not in self.own:
                continue
            for q in j.get("questions", []):
                if (jid, q.get("question")) not in self.deferred:
                    return j, q
        return None

    def maybe_dialog(self):
        """A question of a job this client started pops a dialog, unless
        something else is on the screen (then the toast and the panel
        say it)."""
        if self.dialog or self.readonly or self.panel is not None:
            return
        if self.app.overlay is not None or self.next_question() is None:
            return
        self.dialog = True
        self.app.call_later(0, self._dialog)

    def _dialog(self):
        try:
            nq = self.next_question()
            if nq is None:
                return
            j, q = nq
            self.ask_question(j, q)
        finally:
            self.dialog = False
        self.maybe_dialog()

    def ask_question(self, j, q):
        """The dialog for one question (``Esc`` leaves it open: the panel
        still shows it)."""
        kind = q.get("type")
        choices = [c for c in q.get("choices", [])]
        if not choices:
            return
        lines = question_lines(j, q)
        fields = [{"id": "answer", "kind": "choice", "label": "Answer:",
                   "value": choices[0], "choices": [(c, c) for c in choices]}]
        if "rename" in choices:
            fields.append({"id": "name", "kind": "text", "label": "New name:", "value": ""})
        fields.append({"id": "all", "kind": "check", "label": "Apply to all:", "value": False})

        def validate(v):
            if v.get("name") and v["answer"] != "rename":
                return "a new name goes with rename only"
            if v.get("name") and ("/" in v["name"] or "\0" in v["name"]
                                  or v["name"] in (".", "..")):
                return "the new name must be one path component"
            return None
        vals = run_form(self.app, "%s: %s" % (_OP_LABEL.get(j.get("op"), j.get("op")), kind),
                        fields, lines, validate)
        if vals is None:
            self.deferred.add((j["job"], q.get("question")))
            return
        a = vals["answer"]
        self.answer(j["job"], q, a, bool(vals.get("all")) and a != "retry",
                    vals.get("name") if a == "rename" else None)


def question_lines(j, q):
    kind = q.get("type")
    path = vis(q.get("path") or "")
    lines = []
    if kind == "exists":
        lines.append("The target exists:")
        lines.append("  " + vis(q.get("target") or ""))
        info = q.get("info") or {}
        for key, label in (("source", "source"), ("target", "target")):
            d = info.get(key)
            if isinstance(d, dict):
                lines.append("  %s: %s, %s" % (label, fmt_size(d.get("size")),
                                               CF.fmt_time((d.get("mtime_ns") or 0) / 1e9)))
        lines.append("  from: " + path)
    elif kind in ("denied", "error"):
        lines.append("%s: %s" % ("Permission denied" if kind == "denied" else "Error", path))
        msg = (q.get("info") or {}).get("message")
        if msg:
            lines.append("  " + vis(str(msg)))
    elif kind == "limit":                   # F5.2: an archive's bomb limits
        info = q.get("info") or {}
        why = {"member": "The member is larger than the member limit:",
               "total": "Extracting it would pass the total size limit:",
               "count": "The archive has more members than the count limit:",
               "ratio": "The member decompresses to far more than its compressed size:"}
        lines.append(why.get(info.get("reason"), "An archive limit is reached:"))
        lines.append("  " + path)
        if info.get("reason") == "count":
            lines.append("  members: more than %s" % info.get("limit"))
        else:
            lines.append("  size: %s, limit: %s" % (fmt_size(info.get("size")),
                                                     fmt_size(info.get("limit"))
                                                     if info.get("reason") != "ratio"
                                                     else "%s:1" % info.get("limit")))
        if info.get("ratio") is not None:
            lines.append("  compression ratio: %s:1" % info["ratio"])
        lines.append("Extract it anyway?")
    elif kind == "no-trash":
        lines.append("There is no trash on this volume:")
        lines.append("  " + path)
        lines.append("Delete it for good?")
    else:
        lines.append(path)
    return lines


# ---- the jobs panel ----------------------------------------------------------------------

def _panel_class():
    from conmux.client_overlays import Panel

    class JobsPanel(Panel):
        """Modal list of jobs (View > Jobs, file manager: Commands > Jobs)."""

        full = True

        def __init__(self, app, jobs):
            Panel.__init__(self, app, "jobs", "")
            self.jobs = jobs
            self.sel_id = None
            self.sel = 0
            self.rows = []
            self.show_history = True
            self.status = ""
            self.footer = ("Esc: close  Up/Down: select  p: pause/resume  c: cancel  "
                           "Enter: answer/details  l: limit  u: policy  r: resume  h: history")

        # ---- the list ------------------------------------------------------------
        def entries(self):
            jobs = self.jobs
            live = [j for j in jobs.jobs.values() if j.get("state") not in ENDED]
            live.sort(key=lambda j: j.get("created") or 0)
            ended = [j for j in jobs.jobs.values() if j.get("state") in ENDED]
            ended.sort(key=lambda j: j.get("ended") or j.get("created") or 0, reverse=True)
            out = [("job", j) for j in live]
            if ended:
                out.append(("head", "finished"))
                out += [("job", j) for j in ended]
            if self.show_history and jobs.history:
                out.append(("head", "history (journals)"))
                out += [("job", j) for j in jobs.history]
            return out

        def rebuild(self):
            self.rows = self.entries()
            sel = [i for i, (k, v) in enumerate(self.rows) if k == "job"]
            if not sel:
                self.sel = 0
                self.sel_id = None
            else:
                idx = None
                for i in sel:
                    if self.rows[i][1].get("job") == self.sel_id:
                        idx = i
                        break
                if idx is None:
                    idx = min(sel, key=lambda i: abs(i - self.sel)) if self.sel_id is not None \
                        else sel[0]
                self.sel = idx
                self.sel_id = self.rows[idx][1].get("job")
            w = max(40, self.app.screen.cols - 6) if self.app.screen is not None else 80
            self.lines = [self._line(k, v, w) for k, v in self.rows]
            if not self.lines:
                self.lines = [("no jobs" if self.jobs.loaded else "asking the server ...",
                               "textMuted")]
            self._keep_visible()

        def _line(self, kind, v, w):
            if kind == "head":
                return ("-- %s --" % v, "textMuted")
            j = v
            q = len(j.get("questions") or [])
            left = "%s%-11s %-7s " % ("?" if q else " ", j.get("state", "?"),
                                      j.get("op", "?"))
            right = progress_text(j)
            mid_w = max(8, w - len(left) - len(right) - 2)
            mid = describe(j)
            if len(mid) > mid_w:
                mid = mid[:mid_w - 1] + "…"
            return (left + mid.ljust(mid_w) + "  " + right, _role(j.get("state")))

        def _keep_visible(self):
            vis_n = max(1, self.visible_rows(self.app.screen)) if self.app.screen is not None else 10
            if self.sel < self.top:
                self.top = self.sel
            elif self.sel >= self.top + vis_n:
                self.top = self.sel - vis_n + 1

        def extra_rows(self):
            return 3

        def selected(self):
            if 0 <= self.sel < len(self.rows) and self.rows[self.sel][0] == "job":
                return self.rows[self.sel][1]
            return None

        def draw_line(self, scr, x, y, w, i, line):
            text, role = line if isinstance(line, tuple) else (line, "text")
            on = i == self.sel and i < len(self.rows) and self.rows[i][0] == "job"
            if on:
                scr.fill(x - 1, y, w + 2, 1, " ", "selFg", "selBg")
                scr.text(x, y, text, "selFg", "selBg", 0, clip=w, ellipsis=True)
            else:
                scr.text(x, y, text, role, "winBg2", 0, clip=w, ellipsis=True)

        def draw_extra(self, scr, x, y, w, h):
            base = y + h - 4
            j = self.selected()
            if j is None:
                scr.text(x + 2, base, self.status, "textMuted", "winBg2", 0, clip=w - 4,
                         ellipsis=True)
                return
            cur = vis(j.get("current") or "")
            scr.text(x + 2, base, ("now: %s" % cur) if cur else "", "textDim", "winBg2", 0,
                     clip=w - 4, ellipsis=True)
            bits = []
            for k, lab in (("errors", "errors"), ("skipped", "skipped"), ("warnings", "warnings")):
                if j.get(k):
                    bits.append("%d %s" % (j[k], lab))
            if j.get("limit"):
                bits.append("limit %s" % fmt_rate(j["limit"]))
            if j.get("unattended") and j["unattended"] != "wait":
                bits.append("unattended: %s" % j["unattended"])
            if j.get("message"):
                bits.append(vis(j["message"]))
            scr.text(x + 2, base + 1, "  ".join(bits), "textDim", "winBg2", 0, clip=w - 4,
                     ellipsis=True)
            qs = j.get("questions") or []
            if qs:
                scr.text(x + 2, base + 2, "%d question(s): %s (Enter)" % (
                    len(qs), vis(qs[0].get("type", ""))), "warning", "winBg2", 0,
                    clip=w - 4, ellipsis=True)
            elif self.status:
                scr.text(x + 2, base + 2, self.status, "textMuted", "winBg2", 0, clip=w - 4,
                         ellipsis=True)

        def draw(self, scr):
            self.rebuild_if_needed(scr)
            Panel.draw(self, scr)

        def rebuild_if_needed(self, scr):
            self.rebuild()

        # ---- keys ----------------------------------------------------------------
        def scroll_keys(self):
            return False

        def quit_on_q(self):
            return True

        def _move(self, d):
            idxs = [i for i, (k, _v) in enumerate(self.rows) if k == "job"]
            if not idxs:
                return
            if d in ("home", "end"):
                self.sel = idxs[0] if d == "home" else idxs[-1]
            else:
                pos = idxs.index(self.sel) if self.sel in idxs else 0
                pos = max(0, min(len(idxs) - 1, pos + d))
                self.sel = idxs[pos]
            self.sel_id = self.rows[self.sel][1].get("job")
            self._keep_visible()

        def on_key(self, ev):
            app = self.app
            cont = app._CONTINUE
            jobs = self.jobs
            if not isinstance(ev, str):
                return cont
            j = self.selected()
            if ev == "DOWN":
                self._move(1)
            elif ev == "UP":
                self._move(-1)
            elif ev == "PGDN":
                self._move(max(1, self.visible_rows(app.screen)))
            elif ev == "PGUP":
                self._move(-max(1, self.visible_rows(app.screen)))
            elif ev == "HOME":
                self._move("home")
            elif ev == "END":
                self._move("end")
            elif ev in ("h", "H"):
                self.show_history = not self.show_history
                self.rebuild()
            elif j is None:
                pass
            elif ev in ("p", "P", " "):
                if j.get("state") in ("paused", "interrupted"):
                    jobs.control(j["job"], "resume")
                elif j.get("state") in LIVE:
                    jobs.control(j["job"], "pause")
            elif ev in ("r", "R"):
                if j.get("state") in ("paused", "interrupted") or (
                        j.get("xfer") and j.get("state") == "cancelled"):
                    jobs.control(j["job"], "resume")
            elif ev in ("c", "C", "DELETE"):
                if j.get("state") not in ENDED:
                    if app.confirm("Cancel job", "Cancel the %s of %s?" % (
                            j.get("op"), describe(j))):
                        jobs.control(j["job"], "cancel")
            elif ev in ("l", "L"):
                self._limit(j)
            elif ev in ("u", "U"):
                self._policy(j)
            elif ev == "ENTER":
                qs = j.get("questions") or []
                if qs:
                    jobs.deferred.discard((j["job"], qs[0].get("question")))
                    jobs.ask_question(j, qs[0])
                else:
                    self._details(j)
            return cont

        def _limit(self, j):
            if j.get("state") in ENDED:
                return
            cur = j.get("limit") or 0
            text = self.app.input_box("Bandwidth limit", "Bytes per second (10M, 500k, 0 = none):",
                                      str(cur) if cur else "0")
            if text is None:
                return
            v = CF.parse_rate(text)
            if v is None:
                self.status = "not a number: %s" % vis(text)
                return
            self.jobs.control(j["job"], "limit", v)

        def _policy(self, j):
            if j.get("state") in ENDED:
                return
            items = ["wait (ask when somebody is back)", "skip", "overwrite", "newer", "rename"]
            keys = ["wait", "skip", "overwrite", "newer", "rename"]
            cur = j.get("unattended") or "wait"
            i = self.app.choose("When nobody is attached", items,
                                sel=keys.index(cur) if cur in keys else 0)
            if i is not None:
                self.jobs.control(j["job"], "unattended", keys[i])

        def _details(self, j):
            lines = ["job %s" % vis(j.get("job", "")), "",
                     "operation: %s   state: %s" % (j.get("op"), j.get("state"))]
            for s in (j.get("sources") or [])[:12]:
                lines.append("  from: " + vis(s))
            if len(j.get("sources") or []) > 12:
                lines.append("  ... %d more" % (len(j["sources"]) - 12))
            if j.get("target"):
                lines.append("  to:   " + vis(j["target"]))
            lines.append("files: %s of %s   bytes: %s of %s" % (
                j.get("files"), j.get("files_total"), fmt_size(j.get("bytes")),
                fmt_size(j.get("bytes_total"))))
            lines.append("started: %s   ended: %s" % (CF.fmt_time(j.get("started")),
                                                      CF.fmt_time(j.get("ended"))))
            if j.get("message"):
                lines.append("message: " + vis(j["message"]))
            errs = self.jobs.errors.get(j.get("job"), [])
            if errs:
                lines.append("")
                lines.append("errors:")
                for path, code, msg in errs[:20]:
                    lines.append("  %s: %s %s" % (vis(path), code, vis(msg)))
            self.app.help_popup(lines, "job")

    return JobsPanel


_PANEL = []


def panel_class():
    if not _PANEL:
        _PANEL.append(_panel_class())
    return _PANEL[0]


def open_panel(app):
    """The jobs panel over whatever is shown (from the file manager or
    from the View menu)."""
    jobs = app.fm.jobs
    if jobs.panel is not None:
        return
    panel = panel_class()(app, jobs)
    jobs.panel = panel
    jobs.dialog = True              # no question dialog on top: the panel has Enter
    panel.rebuild()
    if not jobs.update_watch() and jobs.available:
        jobs.refresh_list()
    app.fm.remote.panel_opened(panel)       # F7.8: the jobs of the hosts this client is on
    try:
        panel.run()
    finally:
        jobs.panel = None
        jobs.dialog = False
        jobs.update_watch()
        app.fm.remote.panel_closed()
    jobs.maybe_dialog()


# ---- F5 / F6 / F8 on the panels -------------------------------------------------------------

def selection_names(ctl, lst, cb, current_only=False):
    """The names F5 / F6 / F8 act on: the selection, else the row under the
    cursor (never ".."); ``cb(names)`` (asynchronous after Select all: the
    server lists them)."""
    from console_ui import widgets_files as WF
    r = lst.current()
    cur = r[WF.NAME] if r is not None and not (r[WF.FLAGS] or 0) & WF.PARENT else None
    if current_only:
        cb([cur] if cur is not None else [])
        return
    all_, marks = lst.selection_state()
    if not all_:
        names = list(marks)
        if not names and cur is not None:
            names = [cur]
        cb(names)
        return
    src = lst.source
    if src is None:
        cb([])
        return

    def got(ok, names):
        if not ok:
            ctl.app.toast("select all: %s" % vis(_err(names)), "danger", 4)
            return
        if len(names) >= P.MAX_NAMES:
            ctl.app.toast("too many names to act on at once", "danger", 4)
            return
        cb([n for n in names if n not in marks])
    src.names("*", got)


def _count_text(names, lst, st):
    n = len(names)
    one = vis(names[0]) if n == 1 else None
    return one if one is not None else "%d items" % n


def fm_action(ctl, name):
    """A job key of a file-manager pane: "copy" (F5), "move" (F6),
    "copy_current" (Shift+F5), "move_current" (Shift+F6), "delete" (F8),
    "delete_perm" (Shift+F8)."""
    app = ctl.app
    lst = ctl.target()
    st = ctl.state(lst)
    jobs = ctl.jobs_of(lst)
    if app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return
    if st.path is None or lst.source is None or ctl.is_placeholder(lst):
        if ctl.is_placeholder(lst):
            app.toast("not connected: Enter on the row connects", "warning", 3)
        return
    if not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return
    current_only = name.endswith("_current")
    base = name.replace("_current", "")
    other = ctl.panels.other if ctl.panels.active is lst else ctl.panels.active
    other_st = ctl.state(other)
    parent = st.path

    def go(names):
        if not names:
            app.toast("nothing selected", "warning", 2)
            return
        if base == "delete" or base == "delete_perm":
            _delete_dialog(ctl, lst, parent, names, permanent=base == "delete_perm")
        elif (not current_only and other_st.path is not None and not ctl.is_placeholder(other)
              and st.host is not other_st.host):
            from conmux import client_xfer as CX        # F7.8: between two hosts, streamed
            CX.transfer_dialog(ctl, lst, parent, names, base == "move", current_only, other)
        else:
            _transfer_dialog(ctl, lst, parent, names, move=base == "move",
                             current_only=current_only,
                             other_path=(other_st.path if other_st.path is not None
                                         and other_st.host is st.host else None))
    selection_names(ctl, lst, go, current_only)


def _sources(parent, names):
    return [M.b2s(M.join(parent, M.s2b(n))) for n in names]


def _transfer_dialog(ctl, lst, parent, names, move, current_only, other_path):
    app = ctl.app
    jobs = ctl.jobs_of(lst)
    n = len(names)
    verb = "Move" if move else "Copy"
    if n == 1 and current_only:
        default = names[0]
        prompt_name = vis(names[0])
        note = "Give the new name or path"
    else:
        default = M.b2s(other_path) if other_path is not None else M.b2s(parent)
        prompt_name = vis(names[0]) if n == 1 else "%d items" % n
        note = None
    safe = CF.safe_default(default)
    lines = ["%s %s%s" % (verb, prompt_name, " to:" if not note else ":")]
    if safe != default:
        lines.append("(the other panel's folder has unusual characters: type the target)")
        lines.append("   " + vis(default))
    if n > 1:
        lines.append("%d items selected in %s" % (n, vis(M.b2s(parent))))
    fields = [
        {"id": "target", "kind": "text", "label": "Target:", "value": safe},
        {"id": "overwrite", "kind": "choice", "label": "If it exists:", "value": "ask",
         "choices": OVERWRITE},
        {"id": "verify", "kind": "choice", "label": "Verify:", "value": "size",
         "choices": VERIFY},
        {"id": "unattended", "kind": "choice", "label": "Nobody attached:", "value": "wait",
         "choices": UNATTENDED},
        {"id": "limit", "kind": "text", "label": "Limit (B/s):", "value": "0"},
    ]

    def validate(v):
        if not v["target"].strip():
            return "the target is empty"
        if CF.parse_rate(v["limit"]) is None:
            return "the limit is not a number (10M, 500k, 0)"
        return None
    vals = _run(jobs, "%s" % verb, fields, lines, validate)
    if vals is None:
        return
    target = vals["target"].strip()
    tb = M.s2b(target)
    if not tb.startswith(b"/"):
        tb = M.join(parent, tb)
    tb = posixpath.normpath(tb) if tb != b"/" else tb
    opts = {"overwrite": vals["overwrite"], "verify": vals["verify"],
            "unattended": vals["unattended"]}
    lim = CF.parse_rate(vals["limit"])
    if lim:
        opts["limit"] = lim
    spec = {"op": "move" if move else "copy", "sources": _sources(parent, names),
            "target": M.b2s(tb), "options": opts}
    pane = ctl.pane
    jobs.start(spec, {"pane": pane, "parent": M.b2s(parent), "names": list(names)})


def _run(jobs, title, fields, lines, validate=None, **kw):
    """A job form: no question dialog opens on top of it."""
    jobs.dialog = True
    try:
        return run_form(jobs.app, title, fields, lines, validate, **kw)
    finally:
        jobs.dialog = False
        jobs.maybe_dialog()


def _delete_dialog(ctl, lst, parent, names, permanent):
    app = ctl.app
    jobs = ctl.jobs_of(lst)
    n = len(names)
    what = vis(names[0]) if n == 1 else "%d items" % n
    lines = ["Delete %s%s?" % (what, " for good" if permanent else ""),
             "in %s" % vis(M.b2s(parent))]
    if n > 1:
        for nm in names[:5]:
            lines.append("  " + vis(nm))
        if n > 5:
            lines.append("  ... and %d more" % (n - 5))
    all_, marks = lst.selection_state()
    size = lst.selected_bytes() if (marks or all_) else None
    if size is not None and (marks or all_):
        lines.append("%s known size" % fmt_size(size))
    if permanent:
        lines.append("They are removed at once and cannot be brought back.")
    else:
        lines.append("They go to the trash where the volume has one; where it has none you are asked.")
    fields = [{"id": "perm", "kind": "check", "label": "Delete for good:", "value": permanent}]
    vals = _run(jobs, "Delete", fields, lines)
    if vals is None:
        return
    perm = vals["perm"]
    spec = {"op": "delete", "sources": _sources(parent, names),
            "options": {"trash": not perm}}
    jobs.start(spec, {"pane": ctl.pane, "parent": M.b2s(parent), "names": list(names)})


# ---- the conmux registry ---------------------------------------------------------------------

def _can(app):
    fmc = getattr(app, "fm", None)
    return fmc is not None and fmc.jobs.available


def commands():
    """Commands for the conmux registry (View menu)."""
    from conmux.client_commands import Command as C
    return [C("jobs", "&Jobs", "View", "J", lambda a: open_panel(a), _can,
              help="the jobs panel: copy, move, delete and the file manager's other jobs")]

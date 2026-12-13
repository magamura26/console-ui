"""A fake job host for the client tests of F3.3 and F7 (runs on Windows too):
``FakeJobHost`` is a ``FakeFs`` that also answers JOB_REQ and the
``job-status`` command and can emit JOB_EVENTs; ``script_modal`` drives the
client's modals (the jobs panel, a form) with scripted keys and draws them
into the app's screen."""
import contextlib
from unittest import mock

from tests.test_client_fm import FakeFs, ROOT, fm_client, settle  # noqa: F401

from conmux import proto as P  # noqa: E402

CAPS = P.CAP_FS | P.CAP_JOBS


def summary(jid, op="copy", sources=(), target=None, state="running", **kw):
    d = {"job": jid, "op": op, "state": state, "sources": list(sources), "target": target,
         "files": 0, "files_total": 0, "bytes": 0, "bytes_total": 0, "errors": 0,
         "skipped": 0, "warnings": 0, "current": "", "speed": 0, "eta": None,
         "created": 1700000000.0, "started": 1700000000.0, "ended": None, "limit": 0,
         "nice": None, "message": "", "unattended": "wait", "auto": {}, "questions": []}
    d.update(kw)
    return d


class FakeJobHost(FakeFs):
    """What the server's job service would answer: JR_WATCH / JR_LIST with
    ``jobs`` and ``history``, JR_START with a new running job, JR_CONTROL,
    JR_ANSWER; every request is kept in ``job_reqs`` as ``(op, body)``."""

    def __init__(self, fs, dirs, model):
        FakeFs.__init__(self, fs, dirs, model)
        self.job_reqs = []
        self.watching = False
        self.jobs = {}
        self.history = []
        self.next_job = 0
        self.commands = []
        self.status = {"connected": False}
        self.start_error = None
        self.rows = {}              # job -> result rows (find, du, verify ...)
        self.kept = {}              # job -> rows the host keeps (a bound)
        self.released = []

    def answer(self, name, d):
        if name == "JOB_REQ":
            self.job(d)
        elif name == "COMMAND" and d[1] == "job-status":
            self.commands.append(d[1:])
            self.fs.reply(d[0], True, dict(self.status))
        else:
            FakeFs.answer(self, name, d)

    def result(self, req, ok, res):
        self.fs.send(P.JOB_RESULT, P.encode_job_result(req, ok, res))

    def event(self, kind, body):
        self.fs.send(P.JOB_EVENT, P.encode_job_event(kind, body))

    def listing(self):
        return {"jobs": list(self.jobs.values()), "history": list(self.history)}

    def job(self, d):
        req, op, body = d
        self.job_reqs.append((op, body))
        if op == P.JR_WATCH:
            self.watching = bool(body.get("on", True))
            self.result(req, True, self.listing())
        elif op == P.JR_LIST:
            self.result(req, True, self.listing())
        elif op == P.JR_START:
            if self.start_error is not None:
                self.result(req, False, {"error": self.start_error, "message": "refused"})
                return
            self.next_job += 1
            jid = "job-%d" % self.next_job
            s = summary(jid, body["op"], body.get("sources", []), body.get("target"),
                        files_total=len(body.get("sources", [])))
            self.jobs[jid] = s
            self.result(req, True, {"job": jid, "summary": s})
        elif op == P.JR_CONTROL:
            j = self.jobs.get(body["job"])
            if j is None:
                self.result(req, False, {"error": "no-such-job", "message": "no such job"})
                return
            act = body["action"]
            if act == "results":
                v = body["value"]
                allrows = self.rows.get(body["job"], [])
                cap = self.kept.get(body["job"], len(allrows))      # the host keeps only these
                rows = allrows[:cap]
                self.result(req, True, {"rows": rows[v["first"]:v["first"] + min(v["count"], 500)],
                                        "first": v["first"], "total": len(allrows),
                                        "kept": len(rows), "truncated": len(allrows) > len(rows),
                                        "state": j["state"], "summary": j})
                return
            if act == "release":
                self.released.append(body["job"])
                self.result(req, True, {"summary": j})
                return
            if act == "pause":
                j["state"] = "paused"
            elif act == "resume":
                j["state"] = "running"
            elif act == "cancel":
                j["state"] = "cancelled"
            elif act == "limit":
                j["limit"] = body["value"]
            elif act == "unattended":
                j["unattended"] = body["value"]
            self.result(req, True, {"summary": j})
        elif op == P.JR_ANSWER:
            self.result(req, True, {})
            j = self.jobs.get(body["job"])
            if j is not None:
                j["questions"] = [q for q in j["questions"] if q["question"] != body["question"]]
            self.event(P.JE_ANSWERED, {"job": body["job"], "question": body["question"],
                                       "answer": body["answer"]})

    def found(self, jid, rows, state="running", **kw):
        """The job finds ``rows``: a progress event says how many."""
        self.rows.setdefault(jid, []).extend(rows)
        j = self.jobs[jid]
        j["found"] = len(self.rows[jid])
        j["state"] = state
        j.update(kw)
        self.event(P.JE_PROGRESS, {"job": jid, "state": "running", "bytes": 0, "bytes_total": 0,
                                   "files": 0, "files_total": 0, "current": "", "speed": 0,
                                   "eta": None, "errors": 0, "skipped": 0,
                                   "found": len(self.rows[jid])})
        if state != "running":
            self.event(P.JE_STATE, dict(j))

    def reqs(self, op):
        return [b for o, b in self.job_reqs if o == op]


@contextlib.contextmanager
def script_modal(app, keys, drawn=None):
    """Replace ``app.modal`` by a driver: draw, then feed ``keys`` (a list
    of events; a callable is called, and is fed what it returns) to the
    handler until it returns something but ``_CONTINUE``. ``drawn`` (a
    list) collects the screen's rows after each draw."""
    result = []

    def modal(handle, draw):
        prev = app.overlay
        app.overlay = draw
        try:
            seq = list(keys)
            while True:
                draw(app.screen)
                if drawn is not None:
                    scr = app.screen
                    drawn.append(["".join(scr.ch[y * scr.cols:(y + 1) * scr.cols])
                                  for y in range(scr.rows)])
                if not seq:
                    result.append("script ended")
                    return None
                ev = seq.pop(0)
                if callable(ev):
                    ev = ev()
                    if ev is None:
                        continue
                r = handle(ev)
                if r is not app._CONTINUE:
                    result.append(r)
                    return r
        finally:
            app.overlay = prev
    with mock.patch.object(app, "modal", modal):
        yield result


def toasts(app):
    return [t[0] for t in app._toasts]

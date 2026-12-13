"""``RowFeed``: the result rows of one job, delivered in order as the job
reports them (F7.4, F7.2, F7.5; ``client_find.ResultSource`` keeps its own
copy for lists).

The job's progress events say how many rows exist (``found``); the feed asks
the host for the next window (JR_CONTROL ``results``, at most 500 rows an
answer) when there are rows it has not got, one request at a time, and calls
``on_rows(rows)``. When the job has ended and every row is in it calls
``on_end(summary)`` once, asks the host to let go of the rows and
unsubscribes. Nothing is asked on a timer.
"""
from conmux import client_forms as CF

__all__ = ["RowFeed"]

ENDED = ("done", "failed", "cancelled")
WINDOW = 500


class RowFeed(object):
    def __init__(self, jobs, jid, on_rows, on_end=None):
        self.jobs = jobs
        self.jid = jid
        self.on_rows = on_rows
        self.on_end = on_end
        self.fetched = 0
        self.total = 0
        self.cap = None             # set once the host says it dropped rows
        self.asking = False
        self.state = None
        self.summary = None
        self.closed = False
        self.error = None
        jobs.listeners.append(self._event)
        s = jobs.jobs.get(jid)
        if s is not None:
            self._event(s)

    def _event(self, s):
        if self.closed or s.get("job") != self.jid:
            return
        self.summary = s
        self.state = s.get("state")
        found = s.get("found")
        if isinstance(found, int):
            self.total = found
        self._fetch()
        self._maybe_end()

    def _want(self):
        return self.total if self.cap is None else min(self.total, self.cap)

    def _fetch(self):
        if self.closed or self.asking or self.fetched >= self._want():
            return
        self.asking = True
        first = self.fetched

        def got(ok, res):
            self.asking = False
            if self.closed:
                return
            if not ok:
                self.error = CF.vis(res.get("message") or res.get("error") or "failed")
                self.jobs.app.toast("job: %s" % self.error, "danger", 4)
                self._finish()
                return
            rows = res.get("rows", [])
            if res.get("truncated"):
                self.cap = res.get("kept", 0)
            self.total = max(self.total, res.get("total", 0))
            self.fetched = first + len(rows)
            if rows:
                self.on_rows(rows)
                self._fetch()
            self._maybe_end()
        self.jobs.control_results(self.jid, first, WINDOW, got)

    def _maybe_end(self):
        if (self.state in ENDED and not self.asking and self.fetched >= self._want()
                and not self.closed):
            self._finish()

    def _finish(self):
        if self.closed:
            return
        self.close()
        if self.on_end is not None:
            self.on_end(self.summary or {})

    def close(self, release=True):
        if self.closed:
            return
        self.closed = True
        try:
            self.jobs.listeners.remove(self._event)
        except ValueError:
            pass
        if release:
            self.jobs.forget_results(self.jid, cancel=self.state not in ENDED
                                     and self.state is not None)

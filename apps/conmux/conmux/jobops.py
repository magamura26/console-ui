"""The job host's added operations (F7): a registry, so that new job kinds
live in modules of their own and ``jobhost.py`` only looks them up.

    register(name, parse, run, journal=False, rows=False)
        ``parse(host, spec) -> {"op", "sources", "target", "options"}`` checks
        a JR_START body and returns it normalised (paths as bytes);
        ``run(host, job)`` is the job's generator, stepped like the host's
        own (``yield`` after a bounded piece of work, ``job.dirty = True``
        when the counters changed); ``journal`` says whether the job writes
        a journal (queries do not: there is nothing to resume); ``rows`` that
        it keeps result rows.

Result rows. A job that finds things (``find``, ``du``, ``verify``,
``compare``, ``checksum``) keeps its rows in ``job.rows`` (at most
``options.max_results``, default ``DEFAULT_ROWS``; ``job.rows_total`` counts
all) and says how many in the ``found`` field of its progress events and
summary. A client fetches them in windows with JR_CONTROL ``results``
``{first, count}`` (at most ``MAX_WINDOW`` rows an answer, JSON arrays whose
fields depend on the op) and lets go with ``release``; the host also drops
the rows of the older ended jobs (``KEEP_ROWS_JOBS``).

Standard library only (the host imports no UI module).
"""
import fnmatch

__all__ = ["register", "OPS", "ACTIONS", "action", "compile_mask", "DEFAULT_ROWS", "MAX_ROWS",
           "MAX_WINDOW", "control", "release_old"]

OPS = {}
ACTIONS = {}

#: result rows a job keeps unless ``options.max_results`` says otherwise
DEFAULT_ROWS = 10000
#: the most ``options.max_results`` may ask for
MAX_ROWS = 200000
#: rows in one ``results`` answer
MAX_WINDOW = 500
#: ended jobs that keep their rows (the newest)
KEEP_ROWS_JOBS = 6


class OpDef(object):
    __slots__ = ("name", "parse", "run", "journal", "rows")

    def __init__(self, name, parse, run, journal, rows):
        self.name, self.parse, self.run, self.journal, self.rows = name, parse, run, journal, rows


def register(name, parse, run, journal=False, rows=False):
    OPS[name] = OpDef(name, parse, run, journal, rows)


def action(name):
    """Decorator: a JR_CONTROL action ``fn(host, job, value) -> dict``."""
    def deco(fn):
        ACTIONS[name] = fn
        return fn
    return deco


def control(host, job, action_name, value):
    """The answer of an added JR_CONTROL action, or None when there is none
    of that name."""
    fn = ACTIONS.get(action_name)
    if fn is None:
        return None
    return fn(host, job, value)


@action("results")
def _results(host, job, value):
    import sys
    JobError = sys.modules[type(host).__module__].JobError
    if not isinstance(value, dict):
        raise JobError("bad-args", "results needs {first, count}")
    first, count = value.get("first", 0), value.get("count", MAX_WINDOW)
    if type(first) is not int or type(count) is not int or first < 0 or count < 0:
        raise JobError("bad-args", "first and count must be non-negative integers")
    count = min(count, MAX_WINDOW)
    rows = job.rows[first:first + count]
    return {"rows": rows, "first": first, "total": job.rows_total, "kept": len(job.rows),
            "truncated": job.rows_total > len(job.rows), "state": job.state,
            "summary": job.summary()}


@action("release")
def _release(host, job, value):
    job.rows = []
    job.rows_released = True
    return {"summary": job.summary()}


def release_old(host):
    """Drop the rows of all but the newest ``KEEP_ROWS_JOBS`` ended jobs."""
    ended = [j for j in host.jobs.values() if j.rows and j.state in ("done", "failed", "cancelled")]
    if len(ended) > KEEP_ROWS_JOBS:
        ended.sort(key=lambda j: j.ended or 0)
        for j in ended[:len(ended) - KEEP_ROWS_JOBS]:
            j.rows = []
            j.rows_released = True


# ---- masks ------------------------------------------------------------------------------

def compile_mask(text, icase=True):
    """Far-style masks: ``*.txt,*.log|*~,*.bak`` (comma or space separated
    globs, then ``|`` and the globs to leave out); an empty include part
    matches everything. Returns ``match(name) -> bool``."""
    inc, _bar, exc = text.partition("|")

    def globs(part):
        out = []
        for g in part.replace(",", " ").split():
            out.append(g.lower() if icase else g)
        return out
    incs, excs = globs(inc), globs(exc)
    if not incs and not exc.strip():
        incs = ["*"]

    def match(name):
        n = name.lower() if icase else name
        if incs and not any(fnmatch.fnmatchcase(n, g) for g in incs):
            return False
        return not any(fnmatch.fnmatchcase(n, g) for g in excs)
    return match

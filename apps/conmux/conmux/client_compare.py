"""Compare folders (F7.2): the two panels compared by name, size and time,
optionally by content (the host's ``compare`` job, which reads both files
block by block), and the differences selected in each panel the way Far's
"compare folders" does:

* the left panel gets the files that are only on the left, newer on the left,
  or differ in size, content or kind;
* the right panel gets the ones only on the right, newer on the right, or that
  differ in size, content or kind.

With ``recursive`` a difference below a folder selects that folder (its top
component) in the panel. The old selections are replaced. The job's rows
(``client_rows.RowFeed``) are read as they come; the host keeps at most
``MAX_ROWS`` of them (a toast says when there were more).
"""
from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import client_rows as CR
from conmux import fm_model as M

__all__ = ["compare_folders", "select_for", "MAX_ROWS"]

MAX_ROWS = 50000
LEFT = ("only-left", "newer-left", "size", "content", "type")
RIGHT = ("only-right", "newer-right", "size", "content", "type")


def select_for(rows, side):
    """The top-level names of ``rows`` (``[rel, status, ...]``) that go into
    the selection of ``side`` (0 left, 1 right)."""
    want = LEFT if side == 0 else RIGHT
    out = []
    seen = set()
    for r in rows:
        if r[1] in want:
            top = r[0].split("/", 1)[0]
            if top not in seen:
                seen.add(top)
                out.append(top)
    return out


def compare_folders(ctl):
    app = ctl.app
    jobs = app.fm.jobs
    if app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return
    if not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return
    lsts = [ctl.list_of(0), ctl.list_of(1)]
    sts = [ctl.state(x) for x in lsts]
    if any(s.path is None for s in sts) or not (ctl.panels.left_on and ctl.panels.right_on):
        app.toast("compare needs both panels", "warning", 3)
        return
    if any(getattr(x.source, "is_results", False) or x.source is None for x in lsts):
        app.toast("compare works on two folders, not on a list of results", "warning", 3)
        return
    left, right = M.b2s(sts[0].path), M.b2s(sts[1].path)
    if left == right:
        app.toast("both panels show the same folder", "warning", 3)
        return
    fields = [
        {"id": "size", "kind": "check", "label": "By size:", "value": True},
        {"id": "time", "kind": "check", "label": "By time (2 s apart):", "value": True},
        {"id": "content", "kind": "check", "label": "By content:", "value": False},
        {"id": "recursive", "kind": "check", "label": "Below folders too:", "value": False},
    ]
    lines = ["Compare", "  left:  %s" % CF.vis(left), "  right: %s" % CF.vis(right),
             "The selections of both panels are replaced by the differences."]
    vals = CJ._run(jobs, "Compare folders", fields, lines)
    if vals is None:
        return
    by = [k for k in ("size", "time") if vals[k]]
    opts = {"by": by, "content": bool(vals["content"]), "recursive": bool(vals["recursive"]),
            "max_results": MAX_ROWS}
    spec = {"op": "compare", "sources": [left, right], "options": opts}

    def started(jid):
        rows = []

        def on_end(summary):
            if summary.get("state") != "done":
                return
            counts = []
            for i, lst in enumerate(lsts):
                st = ctl.state(lst)
                if st.path is None or M.b2s(st.path) != (left, right)[i] or lst.source is None:
                    counts.append(0)
                    continue
                names = select_for(rows, i)
                lst.set_selection(dict.fromkeys(names), False)
                ctl._marks_changed(lst)
                counts.append(len(names))
            msg = "Compare: %d different (%d selected left, %d right)" % (
                len(rows), counts[0], counts[1])
            if summary.get("found", 0) > len(rows):
                msg += "; the list was cut at %d" % len(rows)
            app.toast(msg, "info" if rows else "success", 4)
            app.invalidate()
        CR.RowFeed(jobs, jid, rows.extend, on_end)
    jobs.start(spec, {"compare": True, "pane": ctl.pane}, quiet=True, on_started=started)

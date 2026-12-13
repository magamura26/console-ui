"""Folder sizes (F7.4): a ``du`` job in the job host for the selected folders
(or the one under the cursor, F3 on a folder, Shift+F3) or for every folder of
the panel (Alt+F3); the sizes arrive row by row (one per folder, as each is
done) and appear in the size column, where the server's listing has only
"Folder". The host caches per directory by its mtime (see
``jobops_query``); asking again for a folder that has a size recomputes it
(``fresh``). Nothing is computed on the server's loop thread and nothing is
asked on a timer.

``FsSource.set_dir_size(name, size)`` keeps the sizes by name together with
the folder's mtime when it was measured: a folder whose own mtime changed
shows "Folder" again.
"""
import posixpath

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import client_rows as CR
from conmux import fm_model as M

__all__ = ["folder_sizes"]


def folder_sizes(ctl, all_dirs=False, current_only=False):
    app = ctl.app
    jobs = app.fm.jobs
    if app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return
    if not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return
    lst = ctl.target()
    st = ctl.state(lst)
    src = lst.source
    if st.path is None or src is None or not hasattr(src, "set_dir_size"):
        app.toast("folder sizes need a folder", "warning", 2)
        return
    parent = M.b2s(st.path).rstrip("/") or ""

    def begin(names):
        if not names:
            app.toast("no folders", "warning", 2)
            return
        fresh = any(n in src.dsize for n in names)
        spec = {"op": "du", "sources": ["%s/%s" % (parent, n) for n in names],
                "options": {"fresh": fresh}}
        jobs.start(spec, {"du": True, "pane": ctl.pane, "parent": parent}, quiet=True,
                   on_started=lambda jid: _track(ctl, lst, src, jobs, jid, parent, len(names)))
    if all_dirs:
        def got_all(ok, names):
            if not ok:
                app.toast("folder sizes: %s" % CF.vis(CJ._err(names)), "danger", 4)
                return

            def got_files(ok2, files):
                if not ok2:
                    app.toast("folder sizes: %s" % CF.vis(CJ._err(files)), "danger", 4)
                    return
                fs = set(files)
                begin([n for n in names if n not in fs and n not in (".", "..")])
            src.names("*", got_files, True)
        src.names("*", got_all)
        return
    CJ.selection_names(ctl, lst, begin, current_only)


def _track(ctl, lst, src, jobs, jid, parent, count):
    """Feed the sizes of the rows into the source as they arrive."""
    def on_rows(rows):
        for r in rows:
            path = r[0]
            if posixpath.dirname(path) == parent or (not parent and posixpath.dirname(path) == "/"):
                src.set_dir_size(posixpath.basename(path), r[1], r[3], r[4])
        ctl.app.invalidate()
    CR.RowFeed(jobs, jid, on_rows)

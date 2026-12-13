"""Find file (F7.1, Alt+F7): the dialog, the job, and the result list as a
panel you can work in.

    find_dialog(ctl)     the Far-style dialog (masks, text, regular
                         expression, case, encoding, depth) over the
                         directory of the active panel, then JR_START
                         ``find``
    ResultSource         a ``FileList`` row source over the rows of the job
                         (``conmux.jobops_query``): rows are fetched in
                         windows of the host (JR_CONTROL ``results``) as the
                         job's progress events say there are more; sorting,
                         quick search and select-by-mask work on the rows
                         held here; names are the paths below the folder the
                         search started in, so F3 / F4 / F5 / F6 / F8 act
                         through the same code as in a folder; Enter goes to
                         the file's folder with the cursor on it; Esc or
                         Ctrl+PgUp leaves the list (cancelling a search
                         that still runs and letting the host drop its rows)

Names of files and the lines that matched are data: they are drawn through
``client_forms.vis``; the panel shows a matched line on the status line while
the cursor is on its file.
"""
import posixpath

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import fm_model as M
from conmux import proto as P

__all__ = ["find_dialog", "ResultSource", "ENCODINGS"]

ENCODINGS = [("utf-8", "UTF-8"), ("latin-1", "Latin-1"), ("cp1251", "cp1251"),
             ("cp1252", "cp1252"), ("utf-16-le", "UTF-16 LE"), ("utf-16-be", "UTF-16 BE")]
#: rows asked for at once (the host answers at most 500)
WINDOW = 500


def find_dialog(ctl):
    """Alt+F7: ask what to find, start the job, show its results."""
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
    if st.path is None or lst.source is None:
        return
    root = M.b2s(st.path)
    last = getattr(ctl.fmc, "find_last", None) or {}
    fields = [
        {"id": "masks", "kind": "text", "label": "File mask(s):", "value": last.get("masks", "*")},
        {"id": "text", "kind": "text", "label": "Containing text:", "value": last.get("text", "")},
        {"id": "regex", "kind": "check", "label": "Regular expression:",
         "value": last.get("regex", False)},
        {"id": "icase", "kind": "check", "label": "Ignore case:", "value": last.get("icase", True)},
        {"id": "encoding", "kind": "choice", "label": "Encoding:",
         "value": last.get("encoding", "utf-8"), "choices": ENCODINGS},
        {"id": "depth", "kind": "text", "label": "Depth (0 = all):", "value": "0"},
        {"id": "where", "kind": "choice", "label": "Search in:", "value": "here",
         "choices": [("here", "this folder"), ("selected", "selected folders"),
                     ("both", "both panels")]},
    ]

    def validate(v):
        if not v["masks"].strip():
            return "the mask is empty (use *)"
        if not v["depth"].strip().isdigit():
            return "the depth is a number"
        if v["regex"] and v["text"]:
            import re
            try:
                re.compile(v["text"])
            except re.error as e:
                return "regular expression: %s" % e
        return None
    lines = ["Find in %s" % CF.vis(root)]
    vals = jobs_form(jobs, "Find file", fields, lines, validate)
    if vals is None:
        return
    ctl.fmc.find_last = {k: vals[k] for k in ("masks", "text", "regex", "icase", "encoding")}
    where = vals["where"]

    def start(srcs):
        opts = {"masks": vals["masks"].strip(), "icase": True, "regex": bool(vals["regex"]),
                "text_icase": bool(vals["icase"]), "encoding": vals["encoding"],
                "depth": int(vals["depth"])}
        if vals["text"]:
            opts["text"] = vals["text"]
        spec = {"op": "find", "sources": srcs, "options": opts}
        title = "Find: %s%s" % (vals["masks"].strip(),
                                (" \"%s\"" % vals["text"]) if vals["text"] else "")
        jobs.start(spec, {"find": True, "pane": ctl.pane, "parent": root}, quiet=True,
                   on_started=lambda jid: ctl.show_results(lst, jid, title, root))
    if where == "here":
        start([root])
    elif where == "both":
        other = ctl.panels.other if ctl.panels.active is lst else ctl.panels.active
        ost = ctl.state(other)
        srcs = [root] + ([M.b2s(ost.path)] if ost.path is not None and ost.path != st.path else [])
        start(srcs)
    else:
        from conmux import client_jobs as CJ

        def got(names):
            dirs = []
            for n in names:
                p = M.b2s(M.join(st.path, M.s2b(n)))
                dirs.append(p)
            if not dirs:
                app.toast("nothing selected", "warning", 2)
                return
            start(dirs)
        CJ.selection_names(ctl, lst, got)


def jobs_form(jobs, title, fields, lines, validate=None):
    from conmux import client_jobs as CJ
    return CJ._run(jobs, title, fields, lines, validate)


class ResultSource(object):
    """See the module text. ``root`` is the folder the names are relative
    to (str)."""

    is_results = True
    #: ``display`` prefixes of the rows of a ``verify`` list
    TAGS = {"ok": "[ ok ] ", "mismatch": "[MISMATCH] ", "missing": "[missing] ",
            "error": "[error] "}

    def __init__(self, jobs, jid, root, title, on_change=None, kind="find", algo=None):
        self.kind = kind
        self.algo = algo
        self.tags = {}              # name -> prefix shown before it (verify)
        self.jobs = jobs
        self.jid = jid
        self.root = root
        self.title = title
        self.items = {}             # host index -> (name, size, mtime_ns, flags, snippet)
        self.fetched = 0            # rows 0 .. fetched-1 are in
        self.asking = False
        self.total = 0              # rows the host says it found
        self.cap = None             # the most rows it keeps, once it said it dropped some
        self.truncated = False
        self.state = "running"
        self.order = []             # host indices in the order shown
        self.pos = {}               # name -> position in order
        self.sort_key, self.desc, self.dirs_first = "name", False, True
        self.gen = 0
        self.epoch = 0
        self.closed = False
        self.dirty_order = True
        self.on_change = on_change
        self.total_size = None
        self.window = (0, 0)
        self.snippets = {}
        self.error = None
        jobs.listeners.append(self._job_event)
        s = jobs.jobs.get(jid)
        if s is not None:
            self._job_event(s)

    # ---- the job ----------------------------------------------------------------------
    def _job_event(self, s):
        if self.closed or s.get("job") != self.jid:
            return
        self.state = s.get("state", self.state)
        found = s.get("found")
        if isinstance(found, int):
            self.total = found
        self.fetch()
        if self.on_change is not None:
            self.on_change(self)
        self.jobs.app.invalidate()

    def live(self):
        return self.state in ("queued", "scanning", "running", "paused", "waiting")

    def fetch(self):
        """Ask for the rows the job has found that are not in yet."""
        if self.closed or self.asking:
            return
        want = self.total if self.cap is None else min(self.total, self.cap)
        if self.fetched >= want:
            return
        self.asking = True
        first = self.fetched

        def got(ok, res):
            self.asking = False
            if self.closed:
                return
            if not ok:
                self.error = CF.vis(res.get("message") or res.get("error") or "failed")
                self.jobs.app.toast("find: %s" % self.error, "danger", 4)
                return
            rows = res.get("rows", [])
            self.truncated = bool(res.get("truncated"))
            self.cap = res.get("kept", 0) if self.truncated else None
            self.total = max(self.total, res.get("total", 0))
            for j, r in enumerate(rows):
                self._add(first + j, r)
            self.fetched = first + len(rows)
            self.dirty_order = True
            self.gen += 1
            self.epoch += 1
            self.jobs.app.invalidate()
            if rows:
                self.fetch()
        self.jobs.control_results(self.jid, first, WINDOW, got)

    def display(self, name):
        """The text drawn for a name (``FileList.display_name``)."""
        return self.tags.get(name, "") + M.display_name(name)

    def _add(self, idx, r):
        path = r[0]
        pre = self.root.rstrip("/") + "/"
        rel = path[len(pre):] if path.startswith(pre) else path
        flags = 0
        size = mtime = None
        snippet = None
        if self.kind == "checksum":                    # [path, digest, size]
            size, snippet = r[2], "%s  %s" % (self.algo or "", r[1])
        elif self.kind == "verify":                    # [path, status, detail]
            snippet = "%s%s" % (r[1], (": " + r[2]) if r[2] else "")
            self.tags[rel] = self.TAGS.get(r[1], "[?] ")
        else:                                          # find: [path, kind, size, mtime, line, text]
            if r[1] == "d":
                flags |= WF.DIR
            elif r[1] == "l":
                flags |= WF.LINK
            size = None if r[1] == "d" else r[2]
            mtime = (r[3] or 0) / 1e9
            if len(r) >= 6:
                snippet = "line %s: %s" % (r[4], r[5])
        self.items[idx] = (rel, size, mtime, flags, snippet)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.jobs.listeners.remove(self._job_event)
        except ValueError:
            pass
        self.jobs.forget_results(self.jid, cancel=self.live())

    # ---- ordering -----------------------------------------------------------------------
    def _reorder(self):
        if not self.dirty_order:
            return
        self.dirty_order = False
        key = self.sort_key
        idxs = list(self.items)

        def ext(n):
            b = posixpath.basename(n)
            return posixpath.splitext(b)[1].lower()
        if key == "unsorted":
            idxs.sort()
        else:
            if key == "size":
                kf = lambda i: (self.items[i][1] or 0)
            elif key == "mtime":
                kf = lambda i: self.items[i][2]
            elif key == "ext":
                kf = lambda i: (ext(self.items[i][0]), self.items[i][0].lower())
            else:
                kf = lambda i: self.items[i][0].lower()
            idxs.sort(key=kf, reverse=self.desc)
            if self.dirs_first:
                dirs = [i for i in idxs if self.items[i][3] & WF.DIR]
                files = [i for i in idxs if not self.items[i][3] & WF.DIR]
                idxs = dirs + files
        self.order = idxs
        self.pos = {self.items[i][0]: p for p, i in enumerate(idxs)}

    def sort(self, key, descending=False, dirs_first=True):
        self.sort_key, self.desc = key, bool(descending)
        if dirs_first is not None:
            self.dirs_first = dirs_first
        self.dirty_order = True
        self.epoch += 1
        self.gen += 1

    def set_hide_dot(self, on):
        pass

    def refresh(self):
        pass

    # ---- the row source protocol ---------------------------------------------------------
    def count(self):
        self._reorder()
        return len(self.order)

    def row(self, i):
        self._reorder()
        if not 0 <= i < len(self.order):
            return None
        name, size, mtime, flags, _sn = self.items[self.order[i]]
        return (name, size, mtime, None, flags)

    def snippet(self, name):
        self._reorder()
        p = self.pos.get(name)
        return None if p is None else self.items[self.order[p]][4]

    def want(self, first, n):
        self.window = (first, n)

    def index_of(self, name):
        self._reorder()
        return self.pos.get(name)

    def find_prefix(self, prefix, start, forward):
        self._reorder()
        n = len(self.order)
        if not n:
            return None
        pre = prefix.lower()
        for k in range(n):
            i = (start + k) % n if forward else (start - k) % n
            nm = self.items[self.order[i]][0]
            if posixpath.basename(nm).lower().startswith(pre) or nm.lower().startswith(pre):
                return i
        return None

    def names_matching(self, mask):
        pred = WF.compile_mask(mask)
        self._reorder()
        return [self.items[i][0] for i in self.order if pred(posixpath.basename(self.items[i][0]))]

    def names(self, mask, cb, files_only=False):
        """As ``FsSource.names``: the rows are here, the answer is at once."""
        pred = WF.compile_mask(mask)
        self._reorder()
        out = []
        for i in self.order:
            nm, _s, _m, flags, _sn = self.items[i]
            if files_only and flags & WF.DIR:
                continue
            if pred(posixpath.basename(nm)):
                out.append(nm)
        cb(True, out)

    def remove(self, names):
        """Rows of files a job moved or deleted leave the list."""
        gone = set(names)
        for i in [i for i, it in self.items.items() if it[0] in gone]:
            del self.items[i]
        self.dirty_order = True
        self.epoch += 1
        self.gen += 1

    def totals(self):
        self._reorder()
        files = sum(1 for i in self.order if not self.items[i][3] & WF.DIR)
        return files, len(self.order) - files, None

    @property
    def loading(self):
        return self.live() or self.asking

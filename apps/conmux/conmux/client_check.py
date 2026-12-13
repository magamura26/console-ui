"""Checksums (F7.5): sha256 or md5 of the selected files as a job (the host's
``checksum`` op), the digests as a list of results you can work in
(``client_find.ResultSource``, the digest on the status line), optionally
written to a checksum file next to them (``sha256sum`` format, names
relative to the file, written by the host as a part file and renamed at the
end); and verifying a ``*.sha256`` / ``*.md5`` / ``SHA256SUMS`` file as a
job (the ``verify`` op) with ``ok`` / ``mismatch`` / ``missing`` / ``error``
for every file, shown in front of its name.

Nothing is overwritten unasked: an existing checksum file is named in a
question first.
"""
import posixpath

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import fm_model as M
from conmux import proto as P

__all__ = ["checksums", "verify_file", "ALGOS"]

ALGOS = [("sha256", "sha256"), ("md5", "md5")]
_SUMS = {"sha256": "SHA256SUMS", "md5": "MD5SUMS"}


def _ready(ctl):
    app = ctl.app
    jobs = app.fm.jobs
    if app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return None
    if not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return None
    lst = ctl.target()
    st = ctl.state(lst)
    if st.path is None or lst.source is None:
        return None
    if getattr(lst.source, "root", None) is not None:
        app.toast("this works in a folder, not in a list of results", "warning", 3)
        return None
    return jobs, lst, st


def checksums(ctl):
    """Commands > Checksums...: the selected files (or the one under the cursor)."""
    got = _ready(ctl)
    if got is None:
        return
    jobs, lst, st = got
    app = ctl.app

    def with_names(names):
        if not names:
            app.toast("nothing selected", "warning", 2)
            return
        parent = M.b2s(st.path).rstrip("/")
        one = names[0] if len(names) == 1 else None
        fields = [
            {"id": "algo", "kind": "choice", "label": "Algorithm:", "value": "sha256",
             "choices": ALGOS},
            {"id": "write", "kind": "check", "label": "Write a file:", "value": False},
            {"id": "name", "kind": "text", "label": "File name:",
             "value": CF.safe_default("%s.sha256" % one if one else "SHA256SUMS")},
        ]

        def validate(v):
            if v["write"]:
                n = v["name"].strip()
                if not n or "\0" in n or n in (".", "..") or n.endswith("/"):
                    return "give a file name for the checksums"
            return None
        lines = ["Checksums of %s" % (CF.vis(one) if one else "%d items" % len(names)),
                 "in %s" % CF.vis(parent or "/")]
        vals = CJ._run(jobs, "Checksums", fields, lines, validate)
        if vals is None:
            return
        algo = vals["algo"]
        out = None
        if vals["write"]:
            n = vals["name"].strip()
            out = n if n.startswith("/") else "%s/%s" % (parent, n)
        def go(exists):
            if exists is None:
                return
            if exists and not app.confirm("Overwrite", "%s exists. Replace it?" % CF.vis(out)):
                return
            opts = {"algo": algo, "relative": True}
            spec = {"op": "checksum", "sources": ["%s/%s" % (parent, n) for n in names],
                    "options": opts}
            if out is not None:
                spec["target"] = out
            title = "Checksums: %s" % algo
            jobs.start(spec, {"checksum": True, "pane": ctl.pane, "parent": parent}, quiet=True,
                       on_started=lambda jid: ctl.show_results(lst, jid, title, parent,
                                                               kind="checksum", algo=algo))
        if out is not None:
            _exists(ctl, out, go)
        else:
            go(False)
    CJ.selection_names(ctl, lst, with_names)


def _exists(ctl, path, cb):
    """FS_STAT of ``path``: ``cb(True)`` when it is there, ``cb(False)`` when
    it is not, ``cb(None)`` (after a toast) when it cannot be told."""
    link = ctl.fmc.link

    def got(ok, res):
        if ok:
            cb(True)
        elif isinstance(res, dict) and res.get("error") == "not-found":
            cb(False)
        else:
            ctl.app.toast("%s: %s" % (CF.vis(path), CF.vis(CJ._err(res))), "danger", 4)
            cb(None)
    link.send(P.FS_STAT, lambda req: P.encode_fs_stat(req, M.s2b(path), P.ST_LSTAT),
              link.result(got))


def verify_file(ctl):
    """Commands > Verify checksums: the checksum file under the cursor."""
    got = _ready(ctl)
    if got is None:
        return
    jobs, lst, st = got
    r = lst.current()
    if r is None or (r[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
        ctl.app.toast("put the cursor on a checksum file", "warning", 3)
        return
    parent = M.b2s(st.path).rstrip("/")
    name = r[WF.NAME]
    path = "%s/%s" % (parent, name)
    spec = {"op": "verify", "sources": [path], "options": {}}
    title = "Verify: %s" % name
    jobs.start(spec, {"verify": True, "pane": ctl.pane, "parent": parent}, quiet=True,
               on_started=lambda jid: ctl.show_results(lst, jid, title, parent, kind="verify"))

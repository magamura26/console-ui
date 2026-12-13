"""Archives in file-manager panes, the client's part (F5.1, F5.2).

    ArcLoc      where a panel is inside an archive: the chain (the archive
                file's absolute path, then the member paths of nested
                archives) and the folder inside the innermost one; the
                model's side field ``arc`` (``fm_model``)
    ArcSource   a ``client_fm.FsSource`` over an FS_ARC listing (the same
                listing store as directories: windows, sort, find, prefix,
                names); it watches the archive file and lists again when it
                changes
    ArcMember   a ``client_view.RemoteFile`` reading a member by FS_ARC
                ranges: the viewer (F3), the quick view (Ctrl+Q) and F4
                (read-only, with a note) page through a member without the
                whole member crossing the socket

Enter on a file whose name looks like an archive (``EXTENSIONS``), or
Ctrl+PgDn on any file, opens it as a folder; the server checks the magic
bytes and, when it is not an archive (or its tool is missing), the file
opens in the viewer instead. ``..`` at the top of an archive leaves it with
the cursor on the archive; nested archives open on Enter, up to
``MAX_LEVELS`` levels.

Archive jobs (F5.2): extract (F5 inside an archive; Shift+F2 or the
"Extract here" / "Extract to the other panel" commands on an archive),
pack (Shift+F1: a name prompt; an existing zip name adds to it), add to a
zip (F5 into a panel showing a zip), delete from a zip (F8 inside a zip).
They go through the client's one jobs link (``client_jobs``: its panel,
question dialogs and toasts) and run in the job host; read-only clients
browse and view archives but start no job.

Names are data: drawn through ``fm_model.display_name``.
"""
import posixpath

from conmux import client_view as CV
from conmux import fm_model as M
from conmux import proto as P

__all__ = ["ArcLoc", "ArcSource", "ArcMember", "is_archive_name", "MAX_LEVELS", "EXTENSIONS"]

MAX_LEVELS = P.MAX_ARC_LEVELS
#: names Enter opens as archives (the server decides by the magic bytes)
EXTENSIONS = (".zip", ".jar", ".war", ".ear", ".apk", ".whl", ".epub", ".odt", ".ods", ".odp",
              ".docx", ".xlsx", ".pptx", ".nupkg", ".tar", ".tgz", ".taz", ".tar.gz", ".tbz",
              ".tbz2", ".tar.bz2", ".txz", ".tar.xz", ".gz", ".bz2", ".xz", ".lzma", ".tzst",
              ".tar.zst", ".zst", ".7z", ".rar", ".cbz", ".cbr")


def is_archive_name(name):
    if isinstance(name, bytes):
        name = M.b2s(name)
    return name.lower().endswith(EXTENSIONS)


class ArcLoc(tuple):
    """``(chain, inner)``: ``chain`` a tuple of bytes (archive file, nested
    members), ``inner`` bytes (b"" the top)."""
    __slots__ = ()

    def __new__(cls, chain, inner=b""):
        return tuple.__new__(cls, (tuple(chain), bytes(inner).strip(b"/")))

    @property
    def chain(self):
        return self[0]

    @property
    def inner(self):
        return self[1]

    def child(self, name):
        n = M.s2b(name) if isinstance(name, str) else name
        return ArcLoc(self.chain, self.inner + b"/" + n if self.inner else n)

    def member(self, name):
        n = M.s2b(name) if isinstance(name, str) else name
        return self.inner + b"/" + n if self.inner else n

    def model(self):
        return {"chain": [M.b2s(c) for c in self.chain], "inner": M.b2s(self.inner)}

    @classmethod
    def from_model(cls, v):
        if not v:
            return None
        return cls([M.s2b(c) for c in v["chain"]], M.s2b(v.get("inner", "")))

    def title(self):
        name = posixpath.basename(self.chain[-1]) or self.chain[-1]
        return M.display_name(M.b2s(name + b":/" + self.inner))

    def host_dir(self):
        """The real directory holding the archive file."""
        return M.parent_of(self.chain[0])


def member_from_model(v):
    """``(chain, member)`` of a viewer's ``arc`` field, or None."""
    if not v:
        return None
    return tuple(M.s2b(c) for c in v["chain"]), M.s2b(v["member"])


def member_model(arc):
    chain, member = arc
    return {"chain": [M.b2s(c) for c in chain], "member": M.b2s(member)}


# ---- the row source ------------------------------------------------------------------

def _fs_source():
    from conmux import client_fm as F
    return F.FsSource


class ArcSource(object):
    """Made by ``make_source`` (a subclass of ``client_fm.FsSource``,
    which imports this module)."""


def make_source(link, loc, sort="name", desc=False, dirs_first=True, hide_dot=False,
                on_open=None, on_gone=None):
    cls = _arc_source_class()
    return cls(link, loc, sort, desc, dirs_first, hide_dot, on_open, on_gone)


_CLS = []


def _arc_source_class():
    if _CLS:
        return _CLS[0]
    Fs = _fs_source()

    class _ArcSource(Fs, ArcSource):
        """An FS_ARC listing of the folder ``loc.inner`` of ``loc.chain``."""

        def __init__(self, link, loc, sort, desc, dirs_first, hide_dot, on_open, on_gone):
            Fs.__init__(self, link, loc.chain[0], sort, desc, dirs_first, hide_dot, on_open,
                        on_gone)
            self.loc = loc
            self.parent = 1                     # ".." leaves the folder (or the archive)
            self.info = {}
            self.fallback = None                # fn() when the file is not an archive

        def open(self):
            if self.closed:
                return
            if self.opening:
                self.again = True
                return
            import time
            self.opening = True
            self.last_open = time.monotonic()
            code, flags = self.sent_sort = self._codes()
            chain, inner = self.loc.chain, self.loc.inner
            self.link.send(P.FS_ARC, lambda req: P.encode_fs_arc_open(req, chain, inner, code, flags),
                           self.link.result(self._opened))

        def _opened(self, ok, res):
            if ok:
                self.info = res
            Fs._opened(self, ok, res)

    _CLS.append(_ArcSource)
    return _ArcSource


class ArcMember(CV.RemoteFile):
    """A member of an archive as a ``BlockSource`` (FS_ARC reads); the
    watch is on the archive file."""

    def __init__(self, link, chain, member, size=0, **kw):
        CV.RemoteFile.__init__(self, link, chain[0], size, **kw)
        self.chain = tuple(chain)
        self.member = member

    def _send(self, off, n):
        chain, member = self.chain, self.member
        self.requests += 1
        self.link.send(P.FS_ARC, lambda req: P.encode_fs_arc_read(req, chain, member, off, n),
                       lambda mtype, d, off=off: self._got(off, mtype, d))

    def probe(self):
        if self.closed:
            return
        if self.probing:
            self.probe_again = True
            return
        self.probing = True
        chain, member = self.chain, self.member
        self.link.send(P.FS_ARC, lambda req: P.encode_fs_arc_read(req, chain, member, 0, 0),
                       self._probed)


def member_title(member):
    return M.display_name(M.b2s(posixpath.basename(member) or member))


def make_member_source(link, arc, size=0, watch=True):
    return ArcMember(link, arc[0], arc[1], size, watch=watch)


# ---- panel actions (called by client_fm.FmCtl) ----------------------------------------

def _row_size(row):
    return row[1] if row is not None and isinstance(row[1], int) else 0


def enter(ctl, lst, path, row, force=False):
    """Open the file ``path`` (bytes, a real file) of ``lst`` as an archive;
    when the server says it is not one, Enter views it (Ctrl+PgDn says so)."""
    from console_ui import widgets_files as WF
    name = row[WF.NAME] if row is not None else M.b2s(posixpath.basename(path))
    loc = ArcLoc((path,))

    def fallback():
        if force:
            ctl.app.toast("%s: not an archive (or its tool is not installed)" % M.display_name(name),
                          "warning", 3)
        else:
            ctl.fmc.open_file(ctl, ctl.side_of(lst), path, row)
    ctl.open_dir(lst, None, cursor=None, arc=loc, fallback=fallback)


def activate(ctl, lst, name, row):
    """Enter / Ctrl+PgDn on a row of a panel that shows an archive."""
    from console_ui import widgets_files as WF
    st = ctl.state(lst)
    loc = st.arc
    flags = row[WF.FLAGS] or 0
    if flags & WF.PARENT:
        go_parent(ctl, lst)
    elif flags & WF.DIR:
        ctl.open_dir(lst, None, arc=loc.child(name))
    elif is_archive_name(name) and len(loc.chain) < MAX_LEVELS:
        member = loc.member(name)
        nested = ArcLoc(loc.chain + (member,))

        def fallback():
            view_member(ctl, lst, row)
        ctl.open_dir(lst, None, arc=nested, fallback=fallback)
    else:
        view_member(ctl, lst, row)


def go_parent(ctl, lst):
    """``..`` / Ctrl+PgUp inside an archive: up one folder; at the top of a
    nested archive back to the archive holding it; at the top, out of the
    archive with the cursor on its file."""
    loc = ctl.state(lst).arc
    if loc.inner:
        head, _s, tail = loc.inner.rpartition(b"/")
        ctl.open_dir(lst, None, cursor=M.b2s(tail), arc=ArcLoc(loc.chain, head))
    elif len(loc.chain) > 1:
        member = loc.chain[-1]
        head, _s, tail = member.rpartition(b"/")
        ctl.open_dir(lst, None, cursor=M.b2s(tail), arc=ArcLoc(loc.chain[:-1], head))
    else:
        path = loc.chain[0]
        ctl.open_dir(lst, M.parent_of(path), cursor=M.b2s(posixpath.basename(path)))


def view_member(ctl, lst, row, edit=False):
    """F3 / Enter on a member: the viewer over FS_ARC reads. F4: the same,
    read-only, with a note (an archive member is not edited in place)."""
    from console_ui import widgets_files as WF
    loc = ctl.state(lst).arc
    if row is None or (row[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
        return
    arc = (loc.chain, loc.member(row[WF.NAME]))
    ctl.open_viewer(loc.chain[0], row, arc=arc)
    if edit:
        ctl.app.toast("archive members open read-only: extract them (F5) to edit", "info", 4)


def quick_target(ctl, lst, row):
    """The quick view's key for the member under the cursor (or None)."""
    from console_ui import widgets_files as WF
    loc = ctl.state(lst).arc
    if row is None or (row[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
        return None
    return ("arc", loc.chain, loc.member(row[WF.NAME]))


# ---- archive jobs (F5.2) ---------------------------------------------------------------

#: the archive formats a pack name may end with (the server says which it offers)
PACK_EXTS = (".zip", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tar", ".tar.zst",
             ".7z")


def _jobs(ctl):
    """The client's one jobs link (``client_jobs.JobsClient``): its panel,
    question dialogs and toasts serve the archive jobs too."""
    return ctl.fmc.jobs


def _start(ctl, spec, what):
    _jobs(ctl).start(spec, {"archive": what})


def _selected(lst):
    """The names a command acts on: the selection, else the row under the
    cursor (never ".."). ``(names, everything)``: ``everything`` when all
    rows are selected with no exception (then names may be incomplete)."""
    from console_ui import widgets_files as WF
    all_, marks = lst.selection_state()
    if all_ and not marks:
        return [], True
    if lst.selected_count():
        return [n for n in lst.selected_names() if n != ".."], False
    r = lst.current()
    if r is None or (r[WF.FLAGS] or 0) & WF.PARENT:
        return [], False
    return [r[WF.NAME]], False


def _other(ctl, lst):
    return ctl.panels.right if lst is ctl.panels.left else ctl.panels.left


def extract(ctl, lst, where):
    """Extract the selected members (inside an archive) or the archive under
    the cursor (outside) "here" (the folder holding the archive) or to the
    other panel's folder."""
    from console_ui import widgets_files as WF
    st = ctl.state(lst)
    oth = ctl.state(_other(ctl, lst))
    if st.arc is not None:
        loc = st.arc
        names, everything = _selected(lst)
        if not names and not everything:
            return
        target = loc.host_dir() if where == "here" else oth.path
        if target is None:
            ctl.app.toast("the other panel is not a folder", "warning", 3)
            return
        spec = {"op": "extract", "sources": [M.b2s(loc.chain[0])], "target": M.b2s(target),
                "options": {"chain": [M.b2s(c) for c in loc.chain[1:]], "base": M.b2s(loc.inner),
                            "members": [] if everything else names}}
        what = "extract from %s" % loc.title()
    else:
        r = lst.current()
        if r is None or st.path is None or (r[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
            return
        names, everything = _selected(lst)
        if everything:
            ctl.app.toast("select the archives to extract", "warning", 3)
            return
        target = st.path if where == "here" else oth.path
        if target is None:
            ctl.app.toast("the other panel is not a folder", "warning", 3)
            return
        spec = {"op": "extract", "sources": [M.b2s(M.join(st.path, M.s2b(n))) for n in names],
                "target": M.b2s(target), "options": {}}
        what = "extract %s" % (M.display_name(names[0]) if len(names) == 1 else
                               "%d archives" % len(names))
    _start(ctl, spec, what)


def extract_menu(ctl, lst):
    i = ctl.app.choose("Extract", ["Extract here", "Extract to the other panel"])
    if i is not None:
        extract(ctl, lst, "here" if i == 0 else "other")


def pack(ctl, lst):
    """Shift+F1: pack the selection (or the row under the cursor) into an
    archive named at a prompt (its extension chooses the format); the name
    of an existing zip adds to it."""
    st = ctl.state(lst)
    if st.path is None:
        ctl.app.toast("pack works on files of a folder (not inside an archive)", "warning", 3)
        return
    names, everything = _selected(lst)
    if everything:
        names = [n for n in lst.selected_names() if n != ".."]
    if not names:
        return
    base = names[0] if len(names) == 1 else (M.b2s(posixpath.basename(st.path)) or "archive")
    text = ctl.app.input_box("Pack", "Archive (.zip, .tar.gz, .tar.xz, .tar.bz2, .tar ...):",
                             M.display_name(base) + ".zip" if M.display_name(base) == base
                             else "archive.zip")
    if not text:
        return
    name = M.s2b(text.strip())
    target = name if name.startswith(b"/") else M.join(st.path, name)
    sources = [M.b2s(M.join(st.path, M.s2b(n))) for n in names]
    if not text.lower().endswith(PACK_EXTS):
        ctl.app.toast("the name must end with one of %s" % ", ".join(PACK_EXTS), "warning", 4)
        return
    label = M.display_name(M.b2s(posixpath.basename(target)))

    def got(ok, res):
        # the name of an existing zip: the files are added to it
        if ok and text.lower().endswith(".zip"):
            _start(ctl, {"op": "zip-add", "sources": sources, "target": M.b2s(target),
                         "options": {}}, "add to %s" % label)
        else:
            _start(ctl, {"op": "pack", "sources": sources, "target": M.b2s(target),
                         "options": {}}, "pack %s" % label)
    ctl.fmc.link.send(P.FS_STAT, lambda req: P.encode_fs_stat(req, target, P.ST_LSTAT),
                      ctl.fmc.link.result(got))


def add_to_zip(ctl, lst):
    """Add the selection of ``lst`` to the zip the other panel shows."""
    st = ctl.state(lst)
    oth = ctl.state(_other(ctl, lst))
    if st.path is None or oth.arc is None or len(oth.arc.chain) != 1:
        ctl.app.toast("the other panel must show a zip (not nested)", "warning", 3)
        return
    names, everything = _selected(lst)
    if everything:
        names = [n for n in lst.selected_names() if n != ".."]
    if not names:
        return
    loc = oth.arc
    _start(ctl, {"op": "zip-add", "sources": [M.b2s(M.join(st.path, M.s2b(n))) for n in names],
                      "target": M.b2s(loc.chain[0]), "options": {"dir": M.b2s(loc.inner)}},
                     "add to %s" % loc.title())


def delete_from_zip(ctl, lst):
    st = ctl.state(lst)
    loc = st.arc
    if loc is None or len(loc.chain) != 1 or (lst.source is not None and
                                              (lst.source.info or {}).get("format") != "zip"):
        ctl.app.toast("members can be deleted from a zip only (not nested)", "warning", 3)
        return
    names, everything = _selected(lst)
    if everything:
        names = [n for n in lst.selected_names() if n != ".."]
    if not names:
        return
    what = M.display_name(names[0]) if len(names) == 1 else "%d members" % len(names)
    if not ctl.app.confirm("Delete", "Delete %s from %s?" % (what, loc.title())):
        return
    _start(ctl, {"op": "zip-delete", "sources": [M.b2s(loc.chain[0])], "target": None,
                      "options": {"members": [M.b2s(loc.member(n)) for n in names]}},
                     "delete from %s" % loc.title())


def do(ctl, action):
    """The archive commands of the registry (``FmCtl.do_arc``)."""
    lst = ctl.target()
    if ctl.readonly:
        ctl.app.toast("read-only client: no jobs", "warning", 3)
        return
    if action == "extract_menu":
        extract_menu(ctl, lst)
    elif action == "extract_here":
        extract(ctl, lst, "here")
    elif action == "extract_other":
        extract(ctl, lst, "other")
    elif action == "pack":
        pack(ctl, lst)
    elif action == "add":
        add_to_zip(ctl, lst)
    elif action == "delete":
        delete_from_zip(ctl, lst)


#: commands that act on real files: refused while the panel shows an archive
#: (they would need a member as a real path; extract first)
REAL_FILE_COMMANDS = {
    "fm-find": "find", "fm-du": "folder sizes", "fm-du-all": "folder sizes",
    "fm-checksums": "checksums", "fm-verify": "verifying checksums",
    "fm-multi-rename": "multi-rename", "fm-attributes": "attributes",
    "fm-symlink": "symbolic links", "fm-mkdir": "making folders", "fm-usermenu": "the user menu",
    "fm-insert-name": "names on the command line", "fm-insert-path": "paths on the command line",
    "fm-info": "the info panel",
}
_COPY = ("fm-copy", "fm-copy-current")
_MOVE = ("fm-move", "fm-move-current")
_DELETE = ("fm-delete", "fm-delete-perm")


def intercept(fmc, cid, ctl):
    """Commands where an archive panel is involved (``FmClient.run``); True
    when handled here. Inside an archive F5 / Shift+F5 extract to the other
    panel, F6 / Shift+F6 say members cannot be moved, F8 / Shift+F8 delete
    from a zip; F5 into a panel that shows a zip adds to it; the commands
    that act on real files (``REAL_FILE_COMMANDS``, compare with either
    panel in an archive) are refused with a note."""
    lst = ctl.target()
    st = ctl.state(lst)
    oth = ctl.state(_other(ctl, lst))
    if cid == "fm-compare" and (st.arc is not None or oth.arc is not None):
        ctl.app.toast("compare works on folders, not inside an archive: extract it first",
                      "warning", 4)
        return True
    if st.arc is not None and cid in REAL_FILE_COMMANDS:
        ctl.app.toast("%s: not inside an archive (extract the members first)"
                      % REAL_FILE_COMMANDS[cid], "warning", 4)
        return True
    if cid not in _COPY + _MOVE + _DELETE:
        return False
    if st.arc is None and not (cid in _COPY and oth.arc is not None):
        return False
    if st.host is not None or oth.host is not None:     # F7.8: an archive here, a panel on another host
        ctl.app.toast("an archive and a panel of another host cannot be mixed: copy the archive "
                      "to this machine first", "warning", 4)
        return True
    if ctl.readonly:
        ctl.app.toast("read-only client: no jobs", "warning", 3)
        return True
    if cid in _COPY and st.arc is not None:
        extract(ctl, lst, "other")
    elif cid in _COPY:
        add_to_zip(ctl, lst)
    elif cid in _DELETE:
        delete_from_zip(ctl, lst)
    else:
        ctl.app.toast("members cannot be moved out of an archive: F5 extracts them", "warning", 3)
    ctl.touch()
    fmc.app.invalidate()
    return True


def _writable(app):
    fmc = getattr(app, "fm", None)
    return fmc is not None and fmc.active_ctl() is not None and not app.readonly


def commands(make):
    """The archive commands for the file-manager registry; ``make(cid,
    label, menu, key, handler, enabled)`` builds one."""
    def arc(action):
        return lambda a: a.fm.cmd("arc", action)
    return [
        make("fm-arc-extract", "E&xtract from archive...", "Files", "SHIFT_F2", arc("extract_menu"),
             _writable),
        make("fm-arc-extract-here", "Extract archive &here", "Files", None, arc("extract_here"),
             _writable),
        make("fm-arc-extract-other", "Extract archive to the other &panel", "Files", None,
             arc("extract_other"), _writable),
        make("fm-arc-pack", "&Pack into an archive...", "Files", "SHIFT_F1", arc("pack"), _writable),
        make("fm-arc-add", "Add to the &zip in the other panel", "Files", None, arc("add"),
             _writable),
        make("fm-arc-delete", "Delete from the zip", "Files", None, arc("delete"), _writable),
    ]

"""File attributes, links and the info panel (F7.7).

    Ctrl+A   the attributes dialog: the mode as nine check boxes, the special
             bits and an octal field that follow each other, owner and group
             (a name or a number), modified and accessed time, "recursive"
             for folders. What was changed is applied through the job host:
             ``chmod`` with ``set`` / ``clear`` bits (so on several files
             only the bits the user turned on or off change, the others keep
             theirs), ``chown`` (the host refuses what the user may not do),
             ``utime``; recursive changes name how many items they touch and
             ask first
    Alt+F6   create a symbolic link (the ``symlink`` op)
    Ctrl+L   the info panel: folder, mount point, file system type, size,
             used and free (``statvfs`` through FS_STAT), inodes, how many
             entries the folder has, the selection

Owner and group names are looked up on this machine (``pwd`` / ``grp``);
numbers always work. Times are local time of this machine.
"""
import posixpath
import time

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import fm_model as M
from conmux import proto as P

try:
    import grp
    import pwd
except ImportError:                 # Windows: no names, numbers only
    grp = pwd = None

__all__ = ["attributes", "make_symlink", "info_panel", "mode_text", "parse_octal", "bits_of",
           "mode_from_bits", "time_text", "parse_time"]

TIME_FMT = "%Y-%m-%d %H:%M:%S"


def mode_text(mode):
    """``0o754`` -> ``"rwxr-xr--"`` (with s, S, t, T for the special bits)."""
    out = []
    for shift, special, ch in ((6, 0o4000, "s"), (3, 0o2000, "s"), (0, 0o1000, "t")):
        r, w, x = mode >> shift & 4, mode >> shift & 2, mode >> shift & 1
        sp = bool(mode & special)
        out.append("r" if r else "-")
        out.append("w" if w else "-")
        out.append((ch if x else ch.upper()) if sp else ("x" if x else "-"))
    return "".join(out)


def parse_octal(text):
    """``"0644"`` -> 420; None when it is not an octal mode up to 07777."""
    t = text.strip()
    if not t or len(t) > 5 or any(c not in "01234567" for c in t):
        return None
    v = int(t, 8)
    return v if v <= 0o7777 else None


def bits_of(mode):
    """The five numbers the dialog's rows hold: user, group, other (rwx as
    0..7) and the special bits (setuid 4, setgid 2, sticky 1)."""
    return (mode >> 6 & 7, mode >> 3 & 7, mode & 7, mode >> 9 & 7)


def mode_from_bits(u, g, o, sp):
    return (sp & 7) << 9 | (u & 7) << 6 | (g & 7) << 3 | (o & 7)


def time_text(ns):
    if ns is None:
        return ""
    try:
        return time.strftime(TIME_FMT, time.localtime(ns // 10 ** 9))
    except (OverflowError, OSError, ValueError):
        return ""


def parse_time(text, original_ns):
    """The new time in ns when ``text`` names another second than the
    original; None when it is unchanged; ``ValueError`` when it is not a
    time. An unchanged second keeps the original's nanoseconds."""
    t = text.strip()
    if t == time_text(original_ns):
        return None
    secs = time.mktime(time.strptime(t, TIME_FMT))
    return int(secs) * 10 ** 9


def _id_of(text, lookup, what):
    """A uid or gid from a number or a name; ``(id, None)`` or ``(None, why)``;
    an empty text means unchanged (``(-1, None)``)."""
    t = text.strip()
    if not t:
        return -1, None
    if t.isdigit():
        return int(t), None
    if lookup is None:
        return None, "unknown %s %s" % (what, t)
    try:
        return (lookup(t).pw_uid if what == "user" else lookup(t).gr_gid), None
    except KeyError:
        return None, "unknown %s %s" % (what, t)


def _name_of(uid, gid):
    u = g = ""
    try:
        u = pwd.getpwuid(uid).pw_name if pwd else ""
    except KeyError:
        pass
    try:
        g = grp.getgrgid(gid).gr_name if grp else ""
    except KeyError:
        pass
    return u or str(uid), g or str(gid)


def _stat(ctl, path, cb, kind=P.ST_LSTAT, lst=None):
    link = ctl.link_of(lst if lst is not None else ctl.target())     # F7.8: the panel's host
    link.send(P.FS_STAT, lambda req: P.encode_fs_stat(req, M.s2b(path), kind), link.result(cb))


def _ready(ctl, write=True):
    app = ctl.app
    if write and app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return None
    lst = ctl.target()
    jobs = ctl.jobs_of(lst)
    if write and not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return None
    st = ctl.state(lst)
    if st.path is None or lst.source is None or ctl.is_placeholder(lst):
        return None
    return jobs, lst, st


# ---- the attributes dialog ---------------------------------------------------------------

def attributes(ctl):
    got = _ready(ctl)
    if got is None:
        return
    jobs, lst, st = got
    app = ctl.app
    parent = M.b2s(st.path).rstrip("/")

    def with_names(names):
        if not names:
            app.toast("nothing selected", "warning", 2)
            return
        first = "%s/%s" % (parent, names[0])

        def have(ok, res):
            if not ok:
                app.toast("%s: %s" % (CF.vis(names[0]), CF.vis(CJ._err(res))), "danger", 4)
                return
            _dialog(ctl, jobs, parent, names, res)
        _stat(ctl, first, have, lst=lst)
    CJ.selection_names(ctl, lst, with_names)


def _dialog(ctl, jobs, parent, names, st):
    app = ctl.app
    mode = st["mode"] & 0o7777
    u, g, o, sp = bits_of(mode)
    remote = jobs.rhost is not None             # F7.8: another host: its owners are numbers here
    uname, gname = (str(st["uid"]), str(st["gid"])) if remote else _name_of(st["uid"], st["gid"])
    t_m, t_a = time_text(st["mtime_ns"]), time_text(st["atime_ns"])
    n = len(names)
    what = CF.vis(names[0]) if n == 1 else "%d items" % n
    lines = ["Attributes of %s" % what]
    if n > 1:
        lines.append("Shown: %s. Only the bits you change are applied to all." % CF.vis(names[0]))
    lines.append("Type: %s   Size: %s" % (st.get("type", "?"), CF.fmt_size(st.get("size"))))
    fields = [
        {"id": "u", "kind": "bits", "label": "Owner:", "value": u, "names": ["read", "write",
                                                                             "execute"]},
        {"id": "g", "kind": "bits", "label": "Group:", "value": g, "names": ["read", "write",
                                                                             "execute"]},
        {"id": "o", "kind": "bits", "label": "Other:", "value": o, "names": ["read", "write",
                                                                             "execute"]},
        {"id": "sp", "kind": "bits", "label": "Special:", "value": sp,
         "names": ["setuid", "setgid", "sticky"]},
        {"id": "octal", "kind": "text", "label": "Mode (octal):", "value": "%04o" % mode},
        {"id": "user", "kind": "text", "label": "User:", "value": uname, "disabled": remote},
        {"id": "group", "kind": "text", "label": "Group name:", "value": gname,
         "disabled": remote},
        {"id": "mtime", "kind": "text", "label": "Modified:", "value": t_m},
        {"id": "atime", "kind": "text", "label": "Accessed:", "value": t_a},
        {"id": "rec", "kind": "check", "label": "Recursive:", "value": False},
    ]

    def on_change(changed, v):
        if changed in ("u", "g", "o", "sp"):
            return {"octal": "%04o" % mode_from_bits(v["u"], v["g"], v["o"], v["sp"])}
        if changed == "octal":
            m = parse_octal(v["octal"])
            if m is not None:
                a, b, c, d = bits_of(m)
                return {"u": a, "g": b, "o": c, "sp": d}
        return {}

    def plan(v):
        """``(chmod options, chown options, utime options, error)``."""
        m = parse_octal(v["octal"])
        if m is None:
            return None, None, None, "the mode is an octal number up to 7777"
        chmod = None
        if m != mode:
            chmod = {"set": m & ~mode, "clear": mode & ~m}
        uid, why = _id_of(v["user"], pwd.getpwnam if pwd else None, "user")
        if why:
            return None, None, None, why
        gid, why = _id_of(v["group"], grp.getgrnam if grp else None, "group")
        if why:
            return None, None, None, why
        chown = None
        if v["user"].strip() != uname or v["group"].strip() != gname:
            chown = {"uid": uid if v["user"].strip() != uname else -1,
                     "gid": gid if v["group"].strip() != gname else -1}
        ut = {}
        try:
            for key, orig, field in (("mtime_ns", st["mtime_ns"], "mtime"),
                                     ("atime_ns", st["atime_ns"], "atime")):
                if v[field].strip():
                    ns = parse_time(v[field], orig)
                    if ns is not None:
                        ut[key] = ns
        except ValueError:
            return None, None, None, "times are YYYY-MM-DD HH:MM:SS"
        return chmod, chown, (ut or None), None

    def validate(v):
        return plan(v)[3]
    vals = CJ._run(jobs, "Attributes", fields, lines, validate, on_change=on_change)
    if vals is None:
        return
    chmod, chown, ut, _err = plan(vals)
    if chmod is None and chown is None and ut is None:
        app.toast("nothing changed", "info", 2)
        return
    rec = bool(vals["rec"])
    if rec and (chmod or chown) and not app.confirm(
            "Recursive change",
            "Change %s of %s and everything below it?" % (
                " and ".join(x for x, y in (("the mode", chmod), ("the owner", chown)) if y), what)):
        return
    sources = ["%s/%s" % (parent, x) for x in names]
    info = {"pane": ctl.pane, "parent": parent, "names": list(names)}
    for op, opts in (("chmod", chmod), ("chown", chown), ("utime", ut)):
        if opts is None:
            continue
        o = dict(opts)
        if rec:
            o["recursive"] = True
        jobs.start({"op": op, "sources": sources, "options": o}, dict(info, attrs=True),
                   quiet=True)


# ---- symbolic links ----------------------------------------------------------------------

def make_symlink(ctl):
    got = _ready(ctl)
    if got is None:
        return
    jobs, lst, st = got
    app = ctl.app
    other = ctl.panels.other if ctl.panels.active is lst else ctl.panels.active
    ost = ctl.state(other)
    r = lst.current()
    cur = r[WF.NAME] if r is not None and not (r[WF.FLAGS] or 0) & WF.PARENT else None
    here = M.b2s(st.path).rstrip("/")
    there = M.b2s(ost.path).rstrip("/") if ost.path is not None else here
    target = "%s/%s" % (here, cur) if cur else ""
    link = "%s/%s" % (there, cur) if cur else "%s/" % there
    fields = [
        {"id": "link", "kind": "text", "label": "Link to create:", "value": CF.safe_default(link)},
        {"id": "to", "kind": "text", "label": "It points to:", "value": CF.safe_default(target)},
    ]

    def validate(v):
        if not v["link"].strip() or v["link"].strip().endswith("/"):
            return "give the full name of the link"
        if not v["to"]:
            return "say what the link points to"
        return None
    lines = ["Create a symbolic link"]
    if cur and (CF.safe_default(link) != link or CF.safe_default(target) != target):
        lines.append("(a name with unusual characters is not filled in: type it)")
    vals = CJ._run(jobs, "Symbolic link", fields, lines, validate)
    if vals is None:
        return
    path = vals["link"].strip()
    if not path.startswith("/"):
        path = "%s/%s" % (here, path)
    jobs.start({"op": "symlink", "target": path, "options": {"link_to": vals["to"]}},
               {"pane": ctl.pane, "parent": here, "names": []}, quiet=True)


# ---- the info panel ----------------------------------------------------------------------

def _panel_class():
    from conmux.client_overlays import Panel

    class InfoPanel(Panel):
        def __init__(self, app, lines):
            Panel.__init__(self, app, "info", "Esc: close")
            self.lines = lines

        def quit_on_q(self):
            return True
    return InfoPanel


_PANEL = []


def info_lines(path, vfs, mount, count_total, count_files, sel_count, sel_bytes):
    """The lines of the info panel (pure; ``vfs`` the statvfs answer or None,
    ``mount`` a mount-table entry or None)."""
    out = ["Folder:       %s" % CF.vis(path)]
    if mount is not None:
        out.append("Mounted on:   %s" % CF.vis(mount.get("dir", "")))
        out.append("Device:       %s" % CF.vis(mount.get("device", "")))
        out.append("File system:  %s" % CF.vis(mount.get("type", "")))
    if vfs is not None:
        total, free, avail = vfs.get("total", 0), vfs.get("free", 0), vfs.get("avail", 0)
        used = max(0, total - free)
        pct = int(100.0 * used / total) if total else 0
        out.append("Size:         %s" % CF.fmt_size(total))
        out.append("Used:         %s  (%d%%)" % (CF.fmt_size(used), pct))
        out.append("Free:         %s  (%s for you)" % (CF.fmt_size(free), CF.fmt_size(avail)))
        if vfs.get("files"):
            out.append("Inodes:       %d, %d free" % (vfs["files"], vfs.get("ffree", 0)))
        out.append("Read-only:    %s    Longest name: %s" % (
            "yes" if vfs.get("readonly") else "no", vfs.get("namemax", "?")))
    if count_total is not None:
        if count_files is not None:
            out.append("Entries:      %d  (%d folders, %d files)" % (
                count_total, count_total - count_files, count_files))
        else:
            out.append("Entries:      %d" % count_total)
    if sel_count:
        out.append("Selected:     %d%s" % (sel_count, (", %s" % CF.fmt_size(sel_bytes))
                                           if sel_bytes is not None else ""))
    return out


def info_panel(ctl):
    app = ctl.app
    lst = ctl.target()
    st = ctl.state(lst)
    src = lst.source
    if st.path is None or src is None:
        return
    path = M.b2s(st.path)
    results = bool(getattr(src, "is_results", False))
    data = {"total": None if results else getattr(src, "total", None)}
    want = {"vfs"} | (set() if results or not hasattr(src, "names") else {"files"})

    def finish(key):
        want.discard(key)
        if want:
            return
        mount = data.get("mount")
        lines = info_lines(path, data.get("vfs"), mount, data["total"], data.get("files"),
                           lst.selected_count(), lst.selected_bytes())
        if not _PANEL:
            _PANEL.append(_panel_class())
        app.call_later(0, lambda: _PANEL[0](app, lines).run())

    def got_vfs(ok, res):
        if ok:
            data["vfs"] = res
            if res.get("mount_dir") is not None:
                data["mount"] = {"dir": res["mount_dir"], "type": res.get("fstype", ""),
                                 "device": res.get("device", "")}
        else:
            app.toast("info: %s" % CF.vis(CJ._err(res)), "danger", 3)
        finish("vfs")

    def got_files(ok, names):
        data["files"] = len(names) if ok else None
        finish("files")
    _stat(ctl, path, got_vfs, P.ST_STATVFS)
    if "files" in want:
        src.names("*", got_files, True)

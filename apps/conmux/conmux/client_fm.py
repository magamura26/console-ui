"""The client side of file-manager panes (F3): Far-style panels drawn in a
pane's rectangle, fed by the server's file-system service and kept in step
with the pane's model in the server.

    FsLink      FS_* requests of this connection (``req`` -> callback), the
                listings and watches by id, byte counters
    FsSource    a ``FileList`` row source over one FS_LIST listing: ``want``
                sends LS_WINDOW for the rows the list shows (at most
                ``MAX_WINDOW`` per request), rows are cached per listing
                version and are ``None`` ("…") until they arrive; ``sort``,
                ``index_of``, ``find_prefix`` are answered by the server
                (LS_SORT, LS_FIND, LS_PREFIX); an FS_WATCH on the directory
                reopens the listing (at most every ``REFRESH_GAP`` seconds)
                and the list keeps cursor and selection by name
    FmCtl       one file-manager pane: the ``FilePanels``, the model as last
                agreed with the server, the patches in flight; local changes
                are coalesced into one FM_SET per loop pass (``App.post``,
                no timer); patches of other clients and of the server (the
                companion shell's directory) are applied to the panels
    FmView      the pane's widget: panels and the command line under them,
                or (Ctrl+O, model ``panels`` false) the pane's own emulator
                full size: the companion shell (``client_app.PaneView``)
    FmClient    the app's part: message routing, controllers per pane, the
                file-manager command registry (``fm_commands``: the Far keys,
                active only while a file-manager pane has the focus), the
                F9 menu bar (Left, Files, Commands, Options, Right) and the
                palette entries

Keys. ``ClientApp``'s ``key_capture`` takes every key first (so Tab and
Alt+letters are never the App's), handles the prefix (Ctrl+B still reaches
conmux) and its global keys, then gives the rest to the focused view:
``FmView.on_key`` looks the key up in the file-manager registry; quick
search (Alt+letters) stays the list's own; everything else is typed on the
command line, i.e. sent to the companion shell (started on first use).
Enter, the arrows Left/Right, Home, End and gray + - * go to the command
line instead of the panels while something is typed on it (``typed``).

Read-only clients browse locally: their panels move, nothing is sent (the
server would refuse it anyway); changes of other clients still arrive.

Viewer (F4.1, ``conmux.client_view``). F3 (and Enter) on a file opens the
viewer over the panels, Ctrl+Q the quick view in the passive panel; while
the viewer is open its keys come from the viewer commands of the registry
(menu "Viewer": F3 / F10 / Esc close, F2 wrap, F4 hex, F8 encoding, F7
search, Shift+F7 / Alt+F7 again, Alt+F8 go to, f follow, F9 its menu);
every other key goes to the ``FileViewer``. Its state is the model's
``viewer`` field.

Editor (F4.2, ``conmux.client_edit``). F4 on a file (F6 in the viewer)
opens the editor over the panels; the server keeps its replica. Its keys
come from the editor commands (menu "Editor": F2 save, Shift+F2 save as,
F10 / Esc close, F7 search, Shift+F7 / Alt+F7 again, Ctrl+F7 replace,
Alt+F8 go to, F8 encoding, Ctrl+Shift+R reload from disk, F9 its menu);
every other key goes to the ``EditorView``. The model's ``editor`` field
says which file the pane edits. "Recover unsaved changes" and "Discard
unsaved changes" (menu Files) answer the server's question about an
orphaned swap journal of the file under the cursor without waiting for it.

Jobs (F3.3, ``conmux.client_jobs``). F5 copy, F6 move or rename, F8 delete
(to the trash; Shift+F8 or the check box in the dialog for good), Shift+F5 /
Shift+F6 on the file under the cursor: Far-style dialogs, then JR_START;
Commands > Jobs (Alt+F11) opens the jobs panel (``FmClient.jobs`` holds the
connection's jobs).

Remote panels (F7.8, ``conmux.client_remote``, ``conmux.client_xfer``). Alt+F10
(or "Remote host..." in the Alt+F1 / Alt+F2 menu) switches a panel to a
directory of another host: the client opens a second connection through
``ssh host conmux proxy`` (HELLO mode "files": the remote server's file-system
and job services only), the panel's rows, viewer and watches use that
connection (``FmCtl.link_of``), delete, make folder, rename and attributes
are jobs of the remote job host (``FmCtl.jobs_of``), and copy or move between
hosts is a transfer driven by this client. The model's side says
``remote: {host, server, by}``; a client without the link shows "not
connected" (``PlaceholderSource``). Commands that need this machine's job host
or shell are refused there (``REMOTE_REFUSED``).

Hooks: ``FmClient.on_open_file(ctl, side, path, row)`` (Enter on a file),
``FmClient.on_view`` / ``on_edit`` (F3 / F4).
"""
import collections
import posixpath
import time

from console_ui import widgets_files as WF
from console_ui.widgets_files import PENDING, FilePanels, FileList, compile_mask

from conmux import client_archive as CA
from conmux import client_commands as _cmds
from conmux import client_edit as CE
from conmux import client_find as CFD
from conmux import client_jobs as CJ
from conmux import client_remote as CR
from conmux import client_view as CV
from conmux import fm_model as M
from conmux import proto as P
from conmux.client_app import PaneView
from conmux.client_conn import ServerGone

#: shortest gap between two re-reads of a directory a watch reports changed
REFRESH_GAP = 0.25
#: rows kept per listing beyond the window (older ones are dropped)
ROW_CACHE = 4096
#: rows asked for beyond the window on each side
PREFETCH = 16
#: keys that go to the command line instead of the panels while text is typed on it
CMDLINE_KEYS = frozenset(("ENTER", "LEFT", "RIGHT", "HOME", "END", "+", "-", "*"))
_SORT_CODE = {"name": P.SORT_NAME, "ext": P.SORT_EXT, "size": P.SORT_SIZE,
              "mtime": P.SORT_TIME, "unsorted": P.SORT_UNSORTED}
_SPECIAL = (P.T_FIFO, P.T_SOCK, P.T_CHR, P.T_BLK)
_PARENT_ROW = ("..", None, None, None, WF.PARENT | WF.DIR)
FM_MENUS = ("&Left", "&Files", "&Commands", "&Options", "&Right")
#: menus of the commands that act while the viewer (or the editor) is open
MODE_MENUS = ("Viewer", "Editor")


def fs_row(r):
    """An FS_ROWS row ``(name, type, flags, mode, size, mtime_ns)`` as a
    ``FileList`` row ``(name, size, mtime, mode, flags)``."""
    name, etype, flags, mode, size, mtime = r
    f = 0
    if etype == P.T_DIR or flags & P.RF_LINKDIR:
        f |= WF.DIR
    if etype == P.T_LINK:
        f |= WF.LINK
    if flags & P.RF_BROKEN:
        f |= WF.BROKEN
    if etype in _SPECIAL:
        f |= WF.SPECIAL
    if flags & (P.RF_NOSTAT | P.RF_GONE | P.RF_ERROR):
        return (M.b2s(name), None, None, None, f)
    return (M.b2s(name), None if f & WF.DIR else size, mtime / 1e9, mode, f)


# ---- FS requests ---------------------------------------------------------------

class FsLink(object):
    """FS_* requests over the app's connection. Callbacks get ``(mtype,
    decoded)``: FS_RESULT ``(ok, result)``, FS_ROWS the decoded rows."""

    def __init__(self, app):
        self.app = app
        self.req = 0
        self.cbs = {}
        self.listings = {}          # lid -> FsSource
        self.watches = {}           # wid -> FsSource
        self.bytes_in = 0           # payload + header bytes of FS_* messages received
        self.msgs_in = 0
        self.rows_in = 0

    def reset(self):
        """The connection was replaced: every listing and watch is gone."""
        self.cbs.clear()
        self.listings.clear()
        self.watches.clear()

    def send(self, mtype, build, cb=None):
        conn = self.app.conn
        if conn is None or conn.closed:
            return False
        self.req += 1
        req = self.req
        try:
            payload = build(req)
        except P.ProtocolError as e:
            if cb is not None:
                cb(P.FS_RESULT, (False, {"error": "bad-args", "message": str(e)}))
            return False
        if cb is not None:
            self.cbs[req] = cb
        try:
            conn.send_msg(mtype, payload)
        except ServerGone as e:
            self.cbs.pop(req, None)
            self.app.lost(e.reason, retry=True)
            return False
        self.app._after_send()
        return True

    def result(self, cb):
        """A callback for FS_RESULT answers: ``cb(ok, result)``."""
        def f(mtype, d):
            if mtype == P.FS_RESULT:
                cb(*d)
            else:
                cb(False, {"error": "failed", "message": "unexpected answer"})
        return f

    def on_message(self, mtype, payload):
        self.bytes_in += len(payload) + P.HEADER_SIZE
        self.msgs_in += 1
        if mtype == P.FS_RESULT:
            req, ok, res = P.decode_fs_result(payload)
            cb = self.cbs.pop(req, None)
            if cb is not None:
                cb(mtype, (ok, res))
        elif mtype == P.FS_ROWS:
            d = P.decode_fs_rows(payload)
            self.rows_in += len(d[6])
            cb = self.cbs.pop(d[0], None)
            if cb is not None:
                cb(mtype, d)
        elif mtype == P.FS_DATA:
            d = P.decode_fs_data(payload)
            cb = self.cbs.pop(d[0], None)
            if cb is not None:
                cb(mtype, (d[0], d[1], d[2], d[3], bytes(d[4])))
        elif mtype == P.FS_EVENT:
            kind, params = P.decode_fs_event(payload)
            if kind == P.EV_LISTING:
                src = self.listings.get(params[0])
                if src is not None:
                    src.listing_event(*params[1:])
            else:
                src = self.watches.get(params[0])
                if src is not None:
                    src.watch_event(params[1], params[3])


# ---- the row source ------------------------------------------------------------

class FsSource(object):
    """A ``FileList`` row source over one FS_LIST listing of ``path`` (see
    the module text and ``console_ui.widgets_files``). Rows are fetched by
    window; index ``i`` of the list is server position ``i - parent``
    (row 0 is ".." below the root)."""

    def __init__(self, link, path, sort="name", desc=False, dirs_first=True, hide_dot=False,
                 on_open=None, on_gone=None):
        self.link = link
        self.path = path
        self.parent = 1 if path != b"/" else 0
        self.sort_key, self.desc, self.dirs_first, self.hide_dot = sort, desc, dirs_first, hide_dot
        self.on_open = on_open
        self.on_gone = on_gone
        self.lid = None
        self.version = 0
        self.total = 0
        self.state = P.LS_STATTING
        self.statted = 0
        self.rows = {}              # server position -> (row, nostat)
        self.gen = 0
        self.epoch = 0
        self.asked = set()          # (lid, version, first, count) in flight
        self.found = {}             # name -> position or None (this version)
        self.finding = set()
        self.prefixes = {}          # (prefix, start, backward) -> position or None
        self.prefixing = set()
        self.window = (0, 0)
        self.stale = False
        self.wid = None
        self.closed = False
        self.opening = False
        self.again = False
        self.sent_sort = None
        self.last_open = 0.0
        self.timer = None
        self.error = None
        self.dsize = {}             # folder name -> (bytes, mtime when measured): F7.4

    # ---- the listing -------------------------------------------------------------
    def _codes(self):
        f = 0
        if self.desc:
            f |= P.LF_REVERSE
        if not self.dirs_first:
            f |= P.LF_MIXED
        if self.hide_dot:
            f |= P.LF_HIDE_DOT
        return _SORT_CODE.get(self.sort_key, P.SORT_NAME), f

    def open(self):
        """LS_OPEN (again: a refresh); the old listing goes when the new one
        is in."""
        if self.closed:
            return
        if self.opening:
            self.again = True
            return
        self.opening = True
        self.last_open = time.monotonic()
        code, flags = self.sent_sort = self._codes()
        path = self.path
        self.link.send(P.FS_LIST, lambda req: P.encode_fs_open(req, path, code, flags),
                       self.link.result(self._opened))

    def _opened(self, ok, res):
        self.opening = False
        if self.closed:
            if ok:
                self._close_lid(res.get("listing"))
            return
        if not ok:
            self.error = res
            if self.lid is None and self.on_open is not None:
                self.on_open(self, False, res)
            return
        first = self.lid is None
        old = self.lid
        self._adopt(res["listing"], res["version"], res["total"])
        self.state, self.statted = res.get("state", 0), res.get("statted", 0)
        if old is not None:
            self._close_lid(old)
        if self.wid is None:
            path = self.path
            self.link.send(P.FS_WATCH, lambda req: P.encode_fs_watch(req, path),
                           self.link.result(self._watched))
            self.wid = 0                    # asked
        if self.sent_sort != self._codes():
            self._send_sort()
        if first and self.on_open is not None:
            self.on_open(self, True, res)
        if self.again:
            self.again = False
            self.open()
        self._fetch()
        self.link.app.invalidate()

    def _close_lid(self, lid):
        if lid:
            self.link.listings.pop(lid, None)
            self.link.send(P.FS_LIST, lambda req: P.encode_fs_close(req, lid))

    def _watched(self, ok, res):
        if self.closed:
            if ok:
                wid = res["watch"]
                self.link.send(P.FS_WATCH, lambda req: P.encode_fs_unwatch(req, wid))
            return
        if ok:
            self.wid = res["watch"]
            self.link.watches[self.wid] = self
        else:
            self.wid = None

    def _adopt(self, lid, version, total):
        """A new order (new listing, new version): every cached row and
        answer is void; the list finds its cursor again by name."""
        if lid != self.lid:
            if self.lid:
                self.link.listings.pop(self.lid, None)
            self.link.listings[lid] = self
        self.lid, self.version, self.total = lid, version, total
        self.rows.clear()
        self.found.clear()
        self.prefixes.clear()
        self.finding.clear()
        self.prefixing.clear()
        self.asked.clear()
        self.stale = False
        self.epoch += 1
        self.gen += 1

    def listing_event(self, version, total, statted, nraw, state):
        if version != self.version:
            self._adopt(self.lid, version, total)
        else:
            self.total = total
        if statted != self.statted or state != self.state:
            self.statted, self.state = statted, state
            first, n = self.window
            lo = max(0, first - self.parent)
            for k in range(lo, min(self.total, first + n - self.parent)):
                e = self.rows.get(k)
                if e is not None and e[1]:
                    self.stale = True       # rows shown before their stat: ask again
                    break
        self.gen += 1
        self._fetch()
        self.link.app.invalidate()

    def watch_event(self, mask, name):
        if mask & P.W_GONE:
            if self.on_gone is not None:
                self.on_gone(self)
            return
        self.refresh_soon()

    def refresh_soon(self):
        """Read the directory again, at most once per ``REFRESH_GAP`` (one
        timer armed by the event, none while nothing changes)."""
        if self.closed or self.timer is not None:
            return
        wait = REFRESH_GAP - (time.monotonic() - self.last_open)
        if wait <= 0 and not self.opening:
            self.open()
        else:
            self.timer = self.link.app.call_later(max(0.0, wait), self._due)

    def _due(self):
        self.timer = None
        if not self.closed:
            self.open()

    def close(self):
        self.closed = True
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.lid:
            self._close_lid(self.lid)
            self.lid = None
        if self.wid:
            wid = self.wid
            self.link.watches.pop(wid, None)
            self.link.send(P.FS_WATCH, lambda req: P.encode_fs_unwatch(req, wid))
        self.wid = None

    # ---- rows ----------------------------------------------------------------------
    def count(self):
        return self.total + self.parent

    def row(self, i):
        if self.parent:
            if i == 0:
                return _PARENT_ROW
            i -= 1
        e = self.rows.get(i)
        r = e[0] if e is not None else None
        if r is not None and self.dsize and r[4] & WF.DIR:
            d = self.dsize.get(r[0])
            if d is not None and (d[1] is None or d[1] == r[2]):
                return (r[0], d[0], r[2], r[3], r[4])
        return r

    def set_dir_size(self, name, size, files=None, dirs=None):
        """A ``du`` job measured folder ``name``: its size shows in the size
        column while the folder's own mtime stays what it was then."""
        mtime = None
        for e in self.rows.values():
            if e[0][0] == name:
                mtime = e[0][2]
                break
        self.dsize[name] = (size, mtime)
        self.gen += 1

    def want(self, first, n):
        self.window = (first, n)
        self._fetch()

    def _fetch(self):
        if self.lid is None or self.closed:
            return
        first, n = self.window
        lo = max(0, first - self.parent)
        hi = min(self.total, first + n - self.parent)
        if hi <= lo:
            return
        if self.stale:
            self.stale = False
            runs = [(lo, hi)]
        else:
            runs = []
            k = lo
            rows = self.rows
            while k < hi:
                if k in rows:
                    k += 1
                    continue
                a = k
                while k < hi and k not in rows:
                    k += 1
                runs.append((a, k))
        lid, ver = self.lid, self.version
        for a, b in runs:
            for s in range(a, b, P.MAX_WINDOW):
                cnt = min(P.MAX_WINDOW, b - s)
                key = (lid, ver, s, cnt)
                if key in self.asked:
                    continue
                self.asked.add(key)
                self.link.send(P.FS_LIST, lambda req, s=s, cnt=cnt: P.encode_fs_window(req, lid, s, cnt),
                               lambda mtype, d, key=key: self._rows(mtype, d, key))

    def _rows(self, mtype, d, key):
        self.asked.discard(key)
        if mtype != P.FS_ROWS or self.closed:
            return
        _req, lid, version, total, state, first, rows = d
        if lid != self.lid or version < self.version:
            return
        if version > self.version:
            self._adopt(lid, version, total)
        self.total = total
        cache = self.rows
        for j, r in enumerate(rows):
            cache[first + j] = (fs_row(r), bool(r[2] & P.RF_NOSTAT))
        if len(cache) > ROW_CACHE:
            w0, wn = self.window
            keep_lo, keep_hi = w0 - ROW_CACHE // 2, w0 + wn + ROW_CACHE // 2
            for k in [k for k in cache if not keep_lo <= k < keep_hi]:
                del cache[k]
        self.gen += 1
        self.link.app.invalidate()

    # ---- answers from the server -------------------------------------------------
    def index_of(self, name):
        if name == "..":
            return 0 if self.parent else None
        for k, e in self.rows.items():
            if e[0][0] == name:
                return k + self.parent
        if name in self.found:
            v = self.found[name]
            return None if v is None else v + self.parent
        if self.lid is None:
            return PENDING
        if name not in self.finding:
            self.finding.add(name)
            lid, ver = self.lid, self.version

            def got(ok, res, name=name):
                self.finding.discard(name)
                if self.closed or self.lid != lid:
                    return
                if not ok:
                    self.found[name] = None
                elif res.get("version") == self.version:
                    self.found[name] = res.get("index")
                else:
                    return                  # a newer order: asked again when needed
                self.gen += 1
                self.link.app.invalidate()
            self.link.send(P.FS_LIST, lambda req: P.encode_fs_find(req, lid, M.s2b(name)),
                           self.link.result(got))
        return PENDING

    def find_prefix(self, prefix, start, forward):
        k = max(0, start - self.parent)
        key = (prefix.lower(), k, not forward)
        if key in self.prefixes:
            v = self.prefixes[key]
            return None if v is None else v + self.parent
        if self.lid is None:
            return PENDING
        if key not in self.prefixing:
            self.prefixing.add(key)
            lid = self.lid

            def got(ok, res, key=key):
                self.prefixing.discard(key)
                if self.closed or self.lid != lid:
                    return
                if ok and res.get("version") != self.version:
                    return
                self.prefixes[key] = res.get("index") if ok else None
                self.gen += 1
                self.link.app.invalidate()
            self.link.send(P.FS_LIST, lambda req: P.encode_fs_prefix(req, lid, k, prefix, not forward),
                           self.link.result(got))
        return PENDING

    def names_matching(self, mask):
        """Local fallback over the cached rows only; the panels ask the
        server (``FmCtl.select_mask`` sends LS_NAMES)."""
        pred = compile_mask(mask)
        return [e[0][0] for e in self.rows.values() if pred(e[0][0])]

    def names(self, mask, cb, files_only=False):
        """LS_NAMES: ``cb(ok, names_or_error)``."""
        if self.lid is None:
            cb(False, {"error": "failed", "message": "the listing is not open yet"})
            return
        lid = self.lid
        self.link.send(P.FS_LIST, lambda req: P.encode_fs_names(req, lid, mask,
                                                                P.LN_FILES if files_only else 0),
                       self.link.result(lambda ok, res: cb(ok, res.get("names", []) if ok else res)))

    def sort(self, key, descending=False, dirs_first=True):
        self.sort_key, self.desc = key, bool(descending)
        if dirs_first is not None:
            self.dirs_first = dirs_first
        if self.lid is not None and not self.opening:
            self._send_sort()

    def set_hide_dot(self, on):
        self.hide_dot = bool(on)
        if self.lid is not None and not self.opening:
            self._send_sort()

    def _send_sort(self):
        code, flags = self.sent_sort = self._codes()
        lid = self.lid

        def got(ok, res):
            if self.closed or self.lid != lid or not ok:
                return
            if res.get("version") != self.version:
                self._adopt(lid, res["version"], res["total"])
                self._fetch()
                self.link.app.invalidate()
        self.link.send(P.FS_LIST, lambda req: P.encode_fs_sort(req, lid, code, flags),
                       self.link.result(got))

    def refresh(self):
        self.open()

    def totals(self):
        return None

    total_size = None

    @property
    def loading(self):
        return self.lid is None or self.state != P.LS_DONE


# ---- one file-manager pane -------------------------------------------------------

class _Side(object):
    """What the controller keeps per panel (it follows the list on a swap)."""
    __slots__ = ("path", "pending", "want_cursor", "want_sel", "hide_dot", "sel_dirty",
                 "sel_cache", "remote", "arc", "host", "back")

    def __init__(self):
        self.host = None            # client_remote.RemoteHost while the panel shows another host (F7.8)
        self.back = None            # bytes: the folder of this machine the panel left for a host
        self.arc = None             # client_archive.ArcLoc while the side is inside an archive
        self.path = None            # bytes: the directory the model has for this side
        self.pending = None         # FsSource being opened
        self.want_cursor = None
        self.want_sel = None        # (all_, marks) to set once the new source is in
        self.hide_dot = False
        self.sel_dirty = True
        self.sel_cache = None
        self.remote = False


class FmCtl(object):
    """The panels of one file-manager pane and its model (module text)."""

    def __init__(self, fmc, pane):
        self.fmc = fmc
        self.app = fmc.app
        self.pane = pane
        self.model = None           # as agreed with the server plus our own patches
        self.rev = 0
        self.inflight = collections.deque()     # (req, patch_fields) not yet acknowledged
        self.typed = 0              # characters typed on the command line from here
        self.shell_asked = False
        self.side_override = None   # a Left / Right menu item acts on that side
        self.flush_posted = False
        self.patches_sent = 0
        self.closed = False
        self.viewer = None          # client_view.ViewerCtl while F3 shows a file
        self.editor = None          # client_edit.EditorCtl while F4 edits a file
        self.quick = None           # client_view.QuickView while Ctrl+Q is on
        lists = [self._make_list(), self._make_list()]
        self.sides = {id(l): _Side() for l in lists}
        self.panels = FilePanels(0, 0, 40, 10, left=lists[0], right=lists[1], keymap={})
        self.panels.on_switch = lambda i, app: self.touch()

    def _make_list(self):
        lst = FileList(0, 0, 10, 5, keymap={}, prefetch=PREFETCH)
        lst.display_name = M.display_name
        lst.prune_on_refresh = False
        lst.on_activate = lambda name, row, app, l=lst: self.activate(l, name, row)
        lst.on_parent = lambda app, l=lst: self.go_parent(l)
        lst.on_root = lambda app, l=lst: self.open_dir(l, b"/")
        lst.on_marks = lambda app, l=lst: self._marks_changed(l)
        lst.on_select = lambda i, app: self.touch()
        return lst

    # ---- sides -------------------------------------------------------------------
    def list_of(self, side):
        return self.panels.left if side == 0 else self.panels.right

    def side_of(self, lst):
        return 0 if lst is self.panels.left else 1

    def state(self, lst):
        return self.sides[id(lst)]

    def link_of(self, lst):
        """The ``FsLink`` of the connection a panel's files are on: this
        pane's server, or the host the panel shows (F7.8)."""
        h = self.state(lst).host
        return h.link if h is not None else self.fmc.link

    def jobs_of(self, lst):
        """The ``JobsClient`` of the job host a panel's files belong to."""
        h = self.state(lst).host
        return h.jobs if h is not None else self.fmc.jobs

    def is_placeholder(self, lst):
        return getattr(lst.source, "is_placeholder", False)

    def target(self):
        """The list a command acts on: the side a Left/Right menu item
        named, else the active panel."""
        if self.side_override is not None:
            return self.list_of(self.side_override)
        return self.panels.active

    @property
    def readonly(self):
        return self.app.readonly

    # ---- model in ----------------------------------------------------------------
    def request_full(self):
        self.fmc.send_fm(self.pane, P.FM_GET)

    def on_state(self, req, rev, kind, origin, body):
        if kind == P.FMS_GONE:
            return
        self.rev = rev
        if kind == P.FMS_FULL and isinstance(body, dict) and body.get("resync"):
            self.resync()               # F6.1: a new server process under this connection
        if kind == P.FMS_FULL:
            try:
                self.model = M.check_model(body)
                self.model["shell"] = bool(body.get("shell"))
            except M.PatchError:
                return
            self.inflight.clear()
            self._apply_full()
            return
        if (req and origin == self.fmc.client_id and self.inflight
                and self.inflight[0][0] == req):
            self.inflight.popleft()         # our own patch, applied
            return
        patch = self._filter(body)
        if not patch or self.model is None:
            return
        for i, sp in patch.get("sides", {}).items():
            if "sel_add" in sp or "sel_del" in sp:
                side = self.model["sides"][int(i)]
                side["sel"] = dict(side["sel"])
        try:
            M.apply_patch(self.model, patch, server=True)
        except M.PatchError:
            self.request_full()
            return
        self._apply_patch(patch)

    def _filter(self, patch):
        """A foreign patch without what our own patches in flight change
        (they come after it at the server, so ours win there too)."""
        if not self.inflight:
            return patch
        busy = {}
        for _req, fields in self.inflight:
            for k, v in fields.items():
                cur = busy.get(k)
                if v is True or cur is True:
                    busy[k] = True
                else:
                    busy[k] = v if cur is None else (cur | v)
        out = {}
        for k, v in patch.items():
            if k == "sides":
                sides = {}
                for i, sp in v.items():
                    keep = {}
                    for f, val in sp.items():
                        fid = i + "." + ("sel" if f.startswith("sel") else f)
                        b = busy.get(fid)
                        if b is None:
                            keep[f] = val
                        elif b is not True and f == "sel_add":
                            val = {n: s for n, s in val.items() if n not in b}
                            if val:
                                keep[f] = val
                        elif b is not True and f == "sel_del":
                            val = [n for n in val if n not in b]
                            if val:
                                keep[f] = val
                    if keep:
                        sides[i] = keep
                if sides:
                    out[k] = sides
            elif k not in busy:
                out[k] = v
        return out

    def _apply_full(self):
        m = self.model
        p = self.panels
        p.visible = m["panels"]
        p.left_on, p.right_on = m["show"]
        for i in (0, 1):
            self._apply_side(i, m["sides"][i], full=True)
        p.active_index = m["active"]
        if not m["shell"]:
            self.shell_asked = False
        self._sync_viewer(m.get("viewer"))
        self._sync_quick(bool(m.get("quick")))
        self._sync_editor(m.get("editor"))
        self.app.invalidate()

    def _apply_patch(self, patch):
        p = self.panels
        if "panels" in patch:
            p.visible = patch["panels"]
        if "show" in patch:
            p.left_on, p.right_on = patch["show"]
        sides = patch.get("sides", {})
        s0, s1 = sides.get("0", {}), sides.get("1", {})
        if "path" in s0 and "path" in s1:
            a, b = M.s2b(s0["path"]), M.s2b(s1["path"])
            l, r = self.state(p.left), self.state(p.right)
            if a != b and a == r.path and b == l.path and l.pending is None and r.pending is None:
                p.swap_panels()             # Ctrl+U on another client: no re-read
        for i, sp in sides.items():
            self._apply_side(int(i), sp, full=False)
        if "active" in patch:
            p.active_index = patch["active"]
        if "shell" in patch and not patch["shell"]:
            self.shell_asked = False
            self.typed = 0
        if "viewer" in patch:
            self._sync_viewer(patch["viewer"])
        if "quick" in patch:
            self._sync_quick(bool(patch["quick"]))
        if "editor" in patch:
            self._sync_editor(patch["editor"])
        self.app.invalidate()

    def _apply_side(self, i, sp, full):
        lst = self.list_of(i)
        st = self.state(lst)
        side = self.model["sides"][i]
        if "view" in sp:
            lst.set_view(sp["view"])
        resort = any(k in sp for k in ("sort", "desc", "dirs_first"))
        if resort:
            lst.sort_key, lst.sort_desc, lst.dirs_first = side["sort"], side["desc"], side["dirs_first"]
        if "hide_dot" in sp:
            st.hide_dot = side["hide_dot"]
        sel_now = any(k.startswith("sel") for k in sp)
        path = sp.get("path")
        want_arc = CA.ArcLoc.from_model(side.get("arc"))
        want_host, host_changed = CR.KEEP, False
        if full or "remote" in sp:                  # F7.8: the side is on another host (or back)
            rem = side.get("remote")
            want_host = self.fmc.remote.for_spec(rem)
            cur_host = getattr(st.pending, "rhost", None) if st.pending is not None else st.host
            host_changed = want_host is not cur_host
            if host_changed and cur_host is None and st.pending is None and st.path is not None:
                st.back = st.path
        if want_arc is not None and want_host is not CR.KEEP and want_host is not None:
            want_arc = None                         # no archives on another host
        if want_arc is not None and (full or ("arc" in sp and want_arc != st.arc)):
            self.open_dir(lst, None, cursor=side["cursor"], sel=(side["sel_all"], side["sel"]),
                          remote=True, arc=want_arc)
            return
        if want_arc is None and ((path is not None and (full or M.s2b(path) != st.path))
                                 or host_changed or ("arc" in sp and st.arc is not None)):
            self.open_dir(lst, M.s2b(side["path"]), cursor=side["cursor"],
                          sel=(side["sel_all"], side["sel"]), remote=True, host=want_host)
            rem = side.get("remote")
            if (full and rem is not None and want_host is not None and not want_host.up
                    and not want_host.attempted and rem.get("by") == 0 and not self.readonly):
                want_host.attempted = True          # nobody holds the link: this client does
                self.fmc.remote.connect_soon(want_host)
            return
        if st.pending is not None:          # being opened: set once it is in
            if "cursor" in sp:
                st.want_cursor = side["cursor"]
            if sel_now:
                st.want_sel = (side["sel_all"], side["sel"])
            return
        src = lst.source
        if resort and src is not None:
            lst.set_sort(lst.sort_key, lst.sort_desc, lst.dirs_first)
        if "hide_dot" in sp and src is not None:
            src.set_hide_dot(st.hide_dot)
            lst.set_cursor_name(lst.cursor_name or side["cursor"])
        if "cursor" in sp and side["cursor"] is not None:
            lst.set_cursor_name(side["cursor"])
        if sel_now:
            lst.set_selection(side["sel"], side["sel_all"])
            st.sel_dirty = True

    # ---- directories ---------------------------------------------------------------
    def open_dir(self, lst, path, cursor=None, sel=None, remote=False, arc=None, fallback=None,
                 host=CR.KEEP):
        """Show ``path`` (bytes) in ``lst`` once its listing is open; the
        old one stays until then. ``remote``: the model already says so (a
        failure walks up to a directory that opens). ``arc``: a folder
        inside an archive instead (``client_archive.ArcLoc``; F5.1);
        ``fallback()`` runs when that file is not an archive. ``host``: the
        ``client_remote.RemoteHost`` whose file system it is (F7.8; None:
        this machine's; default: the host the panel is on); a host without
        a link shows the "not connected" row."""
        st = self.state(lst)
        if st.pending is not None:
            st.pending.close()
        h = st.host if host is CR.KEEP else host
        on_open = lambda s, ok, res, l=lst: self._opened(l, s, ok, res)   # noqa: E731
        on_gone = lambda s, l=lst: self._gone(l, s)                        # noqa: E731
        if arc is not None and h is not None:
            self.app.toast("archives on another host are not supported yet: copy the file here",
                           "warning", 4)
            return
        if h is not None and not h.up:
            src = CR.PlaceholderSource(h, path, h.why, here=self._held_elsewhere(lst))
            src.rhost = h
            st.pending = src
            st.want_cursor = cursor
            st.want_sel = sel
            st.remote = remote
            if remote:
                st.path = path
            self._opened(lst, src, True, {})
            return
        if arc is not None:
            src = CA.make_source(self.fmc.link, arc, lst.sort_key, lst.sort_desc, lst.dirs_first,
                                 st.hide_dot, on_open=on_open, on_gone=on_gone)
            src.fallback = fallback
        else:
            src = FsSource(h.link if h is not None else self.fmc.link, path, lst.sort_key,
                           lst.sort_desc, lst.dirs_first, st.hide_dot, on_open=on_open,
                           on_gone=on_gone)
        src.rhost = h
        st.pending = src
        st.want_cursor = cursor
        st.want_sel = sel
        st.remote = remote
        if remote:
            st.path = None if arc is not None else path
            st.arc = arc
        src.open()

    def _opened(self, lst, src, ok, res):
        st = self.state(lst)
        if st.pending is not src:
            return
        st.pending = None
        arc = getattr(src, "loc", None)
        if not ok and arc is not None and src.fallback is not None and not st.remote \
                and res.get("error") in ("not-archive", "not-regular"):
            src.close()
            src.fallback()                  # not an archive after all: view it
            return
        if not ok:
            src.close()
            what = arc.title() if arc is not None else M.display_name(M.b2s(src.path))
            if st.remote or lst.source is None:
                up = M.parent_of(src.path)
                if up != src.path:
                    self.open_dir(lst, up, cursor=M.b2s(posixpath.basename(src.path.rstrip(b"/"))),
                                  remote=True, host=getattr(src, "rhost", None))
                    st.remote = False       # the model must hear of the new path
                    if self.model is not None:
                        self.touch()
            self.app.toast("%s: %s" % (what, res.get("message") or res.get("error")), "danger", 4)
            return
        old = lst.source
        lst.set_source(src)
        if getattr(old, "is_results", False):           # leaving a list of results
            lst.on_select = lambda i, app: self.touch()
            lst.display_name = M.display_name
        rh = getattr(src, "rhost", None)
        lst.title = arc.title() if arc is not None else M.display_name(M.b2s(src.path))
        if rh is not None:
            lst.title = ("remote: %s" % rh.name if getattr(src, "is_placeholder", False)
                         else "%s:%s" % (rh.host, lst.title))
        left = st.host
        st.host = rh
        st.arc = arc
        st.path = None if arc is not None else src.path
        if arc is not None and src.info.get("truncated"):
            lst.title += " [truncated]"
            self.app.toast("%s: only the first %d members are listed" % (
                arc.title(), src.info.get("members", 0)), "warning", 4)
        if old is not None:
            old.close()
        if left is not None and left is not rh:
            self.fmc.remote.gc()                # nothing shows that host any more
        if st.want_cursor:
            lst.set_cursor_name(st.want_cursor)
        if st.want_sel is not None:
            all_, marks = st.want_sel
            lst.set_selection(marks, all_)
        st.want_cursor = st.want_sel = None
        st.sel_dirty = True
        self.touch()
        self.app.invalidate()

    def _gone(self, lst, src):
        """The directory shown was deleted or moved away: up to its parent."""
        if lst.source is src:
            self.open_dir(lst, M.parent_of(src.path),
                          cursor=M.b2s(posixpath.basename(src.path.rstrip(b"/"))))

    def go_parent(self, lst):
        st = self.state(lst)
        if st.arc is not None and st.pending is None:
            CA.go_parent(self, lst)
            return
        path = st.path
        if self.leave_results(lst):
            return
        if path is None or path == b"/":
            return
        self.open_dir(lst, M.parent_of(path), cursor=M.b2s(posixpath.basename(path.rstrip(b"/"))))

    # ---- lists of results (F7.1, F7.5: find, checksums, verify) -------------------------
    def show_results(self, lst, jid, title, root, kind="find", algo=None):
        """Show the rows of job ``jid`` in ``lst`` instead of the folder
        (the folder stays in the model; leaving brings it back)."""
        st = self.state(lst)
        if st.path is None:
            return
        if st.pending is not None:
            st.pending.close()
            st.pending = None
        src = CFD.ResultSource(self.fmc.jobs, jid, root, title, kind=kind, algo=algo)
        old = lst.source
        lst.set_source(src)
        lst.title = title
        lst.on_select = lambda i, app, l=lst: self._result_select(l)
        lst.display_name = src.display
        if old is not None:
            old.close()
        self.app.invalidate()

    def _result_select(self, lst):
        src = lst.source
        if getattr(src, "is_results", False):
            name = lst.current_name()
            text = src.snippet(name) if name is not None else None
            if text:
                self.app.flash(M.display_name(text)[:200])

    def leave_results(self, lst):
        """Back from a list of results to the folder; True when it was one."""
        src = lst.source
        if not getattr(src, "is_results", False):
            return False
        st = self.state(lst)
        lst.on_select = lambda i, app: self.touch()
        lst.display_name = M.display_name
        if st.path is not None:
            self.open_dir(lst, st.path)
        return True

    def activate(self, lst, name, row):
        flags = row[WF.FLAGS] or 0
        st = self.state(lst)
        if getattr(lst.source, "is_placeholder", False):
            self.fmc.remote.reconnect(self, lst)        # Enter on "not connected"
            return
        if getattr(lst.source, "is_results", False) and st.path is not None:
            # a list of results: Enter goes to the folder of the file, cursor on it
            full = M.join(st.path, M.s2b(name))
            self.open_dir(lst, M.parent_of(full), cursor=M.b2s(posixpath.basename(full)))
            return
        if st.arc is not None:
            CA.activate(self, lst, name, row)
        elif flags & WF.PARENT:
            self.go_parent(lst)
        elif flags & WF.DIR:
            if st.path is not None:
                self.open_dir(lst, M.join(st.path, M.s2b(name)))
        elif st.path is not None and st.host is None and CA.is_archive_name(name):
            CA.enter(self, lst, M.join(st.path, M.s2b(name)), row)
        elif st.path is not None:
            self.fmc.open_file(self, self.side_of(lst), M.join(st.path, M.s2b(name)), row)

    # ---- model out -----------------------------------------------------------------
    def _marks_changed(self, lst):
        self.state(lst).sel_dirty = True
        self.touch()

    def touch(self):
        """Something may have changed: one FM_SET at the start of the next
        loop pass carries everything changed in this one."""
        if self.flush_posted or self.model is None or self.readonly:
            return
        self.flush_posted = True
        self.app.post(self.flush)

    def capture(self):
        """The model as the panels show it now."""
        m = self.model
        p = self.panels
        sides = []
        for i in (0, 1):
            lst = self.list_of(i)
            st = self.state(lst)
            s = dict(m["sides"][i])
            if st.path is not None:
                s["path"] = M.b2s(st.path)
            elif st.arc is not None:
                s["path"] = M.b2s(st.arc.host_dir())
            s["arc"] = st.arc.model() if st.arc is not None else None
            if not (st.pending is not None and st.remote):
                h = st.host
                if h is None:
                    s["remote"] = None
                else:
                    cur = s.get("remote")
                    by = cur["by"] if cur and (cur["host"], cur["server"]) == (h.host, h.server) else 0
                    me = self.fmc.client_id
                    if h.up and by == 0:
                        by = me
                    elif not h.up and by == me:
                        by = 0
                    s["remote"] = h.spec(by)
            s["view"] = lst.view
            if (st.pending is None and lst.source is not None
                    and not getattr(lst.source, "is_results", False)
                    and not getattr(lst.source, "is_placeholder", False)):
                s["sort"], s["desc"], s["dirs_first"] = lst.sort_key, lst.sort_desc, lst.dirs_first
                s["hide_dot"] = st.hide_dot
                c = lst.cursor_name if lst.resolving else lst.current_name()
                if c is not None:
                    s["cursor"] = c
                if st.sel_dirty:
                    st.sel_dirty = False
                    st.sel_cache = lst.selection_state()
                if st.sel_cache is not None:
                    s["sel_all"], s["sel"] = st.sel_cache
            sides.append(s)
        out = dict(m)
        out["sides"] = sides
        out["active"] = p.active_index
        out["panels"] = p.visible
        out["show"] = [p.left_on, p.right_on]
        out["viewer"] = (self.viewer.state() if self.viewer is not None
                         and self.viewer.host is None else None)   # a remote file's viewer is this client's
        out["quick"] = self.quick is not None
        ed = self.editor
        out["editor"] = {"path": M.b2s(ed.path)} if ed is not None else None
        return out

    def after_draw(self):
        """A draw put a cursor on its name (after a re-sort, a re-read, a
        new directory): the model hears of it when it differs."""
        if self.model is None or self.flush_posted or self.readonly:
            return
        for i in (0, 1):
            lst = self.list_of(i)
            st = self.state(lst)
            if (st.pending is None and not lst.resolving and lst.cursor_name is not None
                    and not getattr(lst.source, "is_results", False)
                    and lst.cursor_name != self.model["sides"][i]["cursor"]):
                self.touch()
                return

    def flush(self):
        self.flush_posted = False
        if self.model is None or self.readonly or self.closed:
            return
        cur = self.capture()
        patch = M.diff(self.model, cur)
        if not patch:
            return
        self.model = cur
        req = self.fmc.send_fm(self.pane, P.FM_SET, patch)
        if req:
            self.inflight.append((req, M.patch_fields(patch)))
            self.patches_sent += 1

    def close(self):
        self.closed = True
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
        if self.quick is not None:
            self.quick.close()
            self.quick = None
        if self.editor is not None:
            self.editor.finish()            # the lock goes, unsaved edits stay in the server
            self.editor = None
        for lst in (self.panels.left, self.panels.right):
            st = self.state(lst)
            if st.pending is not None:
                st.pending.close()
            if lst.source is not None:
                lst.source.close()

    def reconnected(self):
        """A new connection: listings are gone; get the model again."""
        for lst in (self.panels.left, self.panels.right):
            st = self.state(lst)
            if st.host is not None:
                continue                    # F7.8: another host's link is not this connection
            if st.pending is not None:
                st.pending.close()
                st.pending = None
            src = lst.source
            if src is not None:
                src.closed = True
            st.path = None
        if self.viewer is not None and self.viewer.host is None:
            self.viewer.restart()           # its requests were the old connection's
        if self.quick is not None and self.quick.link is self.fmc.link:
            self.quick.close()              # opens the file again when drawn
        if self.editor is not None:
            self.editor.reopen("reconnected")
        self.inflight.clear()
        self.request_full()

    def resync(self):
        """``conmux upgrade`` replaced the server under this connection (F6.1:
        it sends the model with ``resync``): its listings, watches and reads
        are gone; the editor's session was handed over and stays."""
        link = self.fmc.link
        for lst in (self.panels.left, self.panels.right):
            st = self.state(lst)
            if st.host is not None:
                continue
            for src in (st.pending, lst.source):
                if src is None:
                    continue
                src.closed = True
                if src.lid is not None and link.listings.get(src.lid) is src:
                    del link.listings[src.lid]
                if src.wid and link.watches.get(src.wid) is src:
                    del link.watches[src.wid]
                # the old process's ids: the new one numbers its listings and
                # watches from 1 again, so a later close() of this source
                # must not close (or unwatch) one of the new process (F8.1)
                src.lid = None
                src.wid = None
            st.pending = None
            st.path = None
        # a viewer or quick view of a remote panel (F7.8) is on its own link
        for owner, local in ((self.viewer, self.viewer is not None and self.viewer.host is None),
                             (self.quick, self.quick is not None and self.quick.link is link)):
            src = getattr(owner, "src", None) if local else None
            if src is not None and getattr(src, "wid", None):
                if link.watches.get(src.wid) is src:
                    del link.watches[src.wid]
                src.wid = None          # its close() must not unwatch a new one
        if self.viewer is not None and self.viewer.host is None:
            self.viewer.restart()
        if self.quick is not None and self.quick.link is self.fmc.link:
            self.quick.close()

    def _held_elsewhere(self, lst):
        """Does the model say another client holds the link of this panel's host?"""
        if self.model is None:
            return False
        rem = self.model["sides"][self.side_of(lst)].get("remote")
        return bool(rem) and rem.get("by", 0) not in (0, self.fmc.client_id)

    def remote_lost(self, rh, reason):
        """The link to ``rh`` ended: its panels show the placeholder, its
        viewers go (F7.8)."""
        for lst in (self.panels.left, self.panels.right):
            st = self.state(lst)
            if st.pending is not None and getattr(st.pending, "rhost", None) is rh:
                st.pending.close()
                st.pending = None
            if st.host is rh and not getattr(lst.source, "is_placeholder", False):
                old = lst.source
                ph = CR.PlaceholderSource(rh, st.path if st.path is not None else M.s2b(rh.home),
                                          reason)
                ph.rhost = rh
                lst.set_source(ph)
                lst.title = "remote: %s" % rh.name
                if old is not None:
                    old.close()
                self.touch()
        if self.viewer is not None and self.viewer.host is rh:
            self.close_viewer()
        if self.quick is not None and self.quick.link is rh.link:
            self.quick.close()
            self.quick = None
            self.touch()
        self.app.invalidate()

    # ---- the viewer (F4.1) ---------------------------------------------------------
    def open_viewer(self, path, row=None, state=None, arc=None, host=None):
        """F3 / Enter: view ``path`` (bytes) over the panels; ``arc``
        ``(chain, member)``: an archive member (F5.1); ``host``: a file of
        another host (F7.8: the viewer reads through that link and is not
        part of the shared model)."""
        if self.viewer is not None:
            self.viewer.close()
        size = row[1] if row is not None and isinstance(row[1], int) else 0
        self.viewer = CV.ViewerCtl(self, path, state, size, arc=arc, host=host)
        self.touch()
        self.app.invalidate()

    def close_viewer(self):
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
            self.touch()
            self.app.invalidate()

    def _sync_viewer(self, st):
        """The model's ``viewer`` (full state or a patch from elsewhere)."""
        if st is None:
            if self.viewer is not None:
                self.viewer.close()
                self.viewer = None
            return
        path = M.s2b(st["path"])
        arc = CA.member_from_model(st.get("arc"))
        if self.viewer is None or self.viewer.path != path or self.viewer.arc != arc:
            if self.viewer is not None:
                self.viewer.close()
            self.viewer = CV.ViewerCtl(self, path, st, arc=arc)
        else:
            self.viewer.apply(st)

    def toggle_quick(self):
        """Ctrl+Q: the quick view in the passive panel on / off."""
        self._sync_quick(self.quick is None)
        self.touch()
        self.app.invalidate()

    def _sync_quick(self, on):
        if on and self.quick is None:
            self.quick = CV.QuickView(self)
        elif not on and self.quick is not None:
            self.quick.close()
            self.quick = None

    # ---- the editor (F4.2) ----------------------------------------------------------
    def open_editor(self, path, answer=None):
        """F4: edit ``path`` (bytes) over the panels."""
        if self.editor is not None:
            if self.editor.path == path:
                return
            self.app.flash("close the editor of %s first" % M.display_name(M.b2s(self.editor.path)))
            return
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
        self.editor = CE.EditorCtl(self, path, answer)
        self.touch()
        self.app.invalidate()

    def close_editor(self, send=True, discard=False):
        ed = self.editor
        if ed is None:
            return
        self.editor = None
        ed.finish(send=send, discard=discard)
        self.touch()
        self.app.invalidate()

    def _sync_editor(self, st):
        ed = self.editor
        if st is None:
            if ed is None:
                return
            if ed.writable and ed.buf is not None and ed.buf.modified:
                self.touch()                # unsaved here: it stays open
                return
            self.close_editor()
            return
        path = M.s2b(st["path"])
        if ed is not None and ed.path == path:
            return
        if ed is not None:
            self.close_editor()
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
        self.editor = CE.EditorCtl(self, path)

    def discard_journal(self, path):
        """Files menu: drop an orphaned swap journal of ``path`` without
        opening the editor."""
        link = self.fmc.edit

        def got(ok, res):
            if not ok:
                self.app.toast("%s: %s" % (M.display_name(M.b2s(path)),
                                           res.get("message") or res.get("error")), "danger", 4)
                return
            if res.get("eid"):
                link.request(P.ED_CLOSE, res["eid"], {"pane": self.pane})
            self.app.toast("unsaved changes of %s discarded" % M.display_name(M.b2s(path))
                           if res.get("discarded") else
                           "no unsaved changes of %s were waiting" % M.display_name(M.b2s(path)),
                           "info", 3)
        link.request(P.ED_OPEN, 0, {"path": M.b2s(path), "pane": self.pane, "answer": "discard",
                                    "view": True}, got)

    def do_editor(self, action):
        ed = self.editor
        if ed is None:
            return
        v = ed.view
        if action == "close":
            ed.request_close()
        elif action == "escape":
            if v is None or not v.on_key("ESCAPE", self.app):
                ed.request_close()
        elif v is None or ed.state not in ("ready",):
            return
        elif action == "save":
            ed.save()
        elif action == "save_as":
            ed.save_as()
        elif action == "reload":
            if ed.buf is not None and ed.buf.modified:
                i = self.app.choose("Drop the changes and reload %s from disk?"
                                    % M.display_name(M.b2s(ed.path)), ["Reload", "Cancel"])
                if i != 0:
                    return
            ed.reload()
        elif action == "search":
            v.prompt_search(self.app)
        elif action == "next":
            v.find_next()
        elif action == "prev":
            v.find_prev()
        elif action == "replace":
            v.prompt_replace(self.app)
        elif action == "goto":
            v.prompt_goto(self.app)
        elif action == "encoding":
            v.cycle_encoding()
        if self.editor is ed:
            ed.changed()
        self.app.invalidate()

    def do_viewer(self, action):
        vc = self.viewer
        if vc is None:
            return
        if action == "edit":
            if vc.host is not None:             # a file of another host: F4 in the panel copies it
                self.app.toast("a file of %s is not edited in place: close the viewer, F4 in the "
                               "panel offers a copy to edit" % vc.host.host, "warning", 4)
                return
            self.open_editor(vc.path)
            return
        v = vc.view
        if action in ("close", "quit"):
            self.close_viewer()
        elif action == "escape":
            if not v.cancel():
                self.close_viewer()
        elif action == "wrap":
            v.set_wrap(not v.wrap)
        elif action == "hex":
            v.set_hex(not v.hex)
        elif action == "encoding":
            v.cycle_encoding()
        elif action == "follow":
            v.set_follow(not v.follow)
        elif action == "search":
            vc.prompt_search()
        elif action == "next":
            vc.search_again(False)
        elif action == "prev":
            vc.search_again(True)
        elif action == "goto":
            vc.prompt_goto()
        self.app.invalidate()

    # ---- the companion shell -----------------------------------------------------
    @property
    def shell(self):
        return bool(self.model and self.model.get("shell"))

    def ensure_shell(self):
        if self.readonly or self.shell or self.shell_asked:
            return
        self.shell_asked = True
        self.fmc.send_fm(self.pane, P.FM_SHELL)

    def type_key(self, key):
        """A key for the command line: to the companion shell (started by
        the first character typed; a control key alone does not start it)."""
        printable = isinstance(key, str) and len(key) == 1 and key.isprintable()
        if self.readonly or not (printable or self.shell or self.shell_asked):
            return
        self.ensure_shell()
        self.app.send_input(self.pane, key)
        if key in ("ENTER", "CTRL_C", "CTRL_U"):
            self.typed = 0
        elif key == "BACKSPACE":
            self.typed = max(0, self.typed - 1)
        elif printable:
            self.typed += 1

    def paste(self, text):
        if self.readonly:
            return
        self.ensure_shell()
        self.app.send_input(self.pane, ("PASTE", text))
        self.typed += len(text)

    # ---- actions (the commands' handlers) ----------------------------------------
    def do_list(self, action, *args):
        self.target().perform(action, *args, app=self.app)

    def do_panels(self, action):
        if action == "toggle_panels":
            self.ensure_shell()
        self.panels.perform(action, app=self.app)

    def do_view(self, view):
        self.target().set_view(view)

    def do_sort(self, key):
        self.target().sort(key, app=self.app)

    def do_sort_menu(self):
        keys = list(M.SORT_KEYS)
        lst = self.target()
        labels = ["By name", "By extension", "By modification time", "By size", "Unsorted"]
        i = self.app.choose("Sort modes", labels, sel=keys.index(lst.sort_key)
                            if lst.sort_key in keys else 0)
        if i is not None:
            lst.sort(keys[i], app=self.app)

    def do_toggle_hidden(self):
        lst = self.target()
        st = self.state(lst)
        st.hide_dot = not st.hide_dot
        if lst.source is not None:
            lst.set_cursor_name(lst.current_name())
            lst.source.set_hide_dot(st.hide_dot)

    def do_refresh(self):
        lst = self.target()
        if lst.source is not None:
            lst.refresh(app=self.app)

    def do_goto(self):
        lst = self.target()
        st = self.state(lst)
        cur = M.b2s(st.path) if st.path is not None else "/"
        if M.display_name(cur) != cur:
            cur = ""                        # never put control bytes into the input line
        text = self.app.input_box("Go to folder", "Folder:", cur)
        if not text:
            return
        path = M.s2b(text)
        if not path.startswith(b"/"):
            path = M.join(st.path or b"/", path)
        self.open_dir(lst, posixpath.normpath(path) if path != b"/" else path)

    def do_mounts(self, side=None):
        """Alt+F1 / Alt+F2: the mounts of the host the panel is on, "Remote
        host..." and (on a remote panel) the way back (F7.8)."""
        lst = self.target() if side is None else self.list_of(side)
        link = self.link_of(lst)

        def got(ok, res):
            if not ok:
                self.app.toast("mounts: %s" % (res.get("message") or res.get("error")), "danger", 4)
                dirs = []
            else:
                dirs = [m.get("dir") for m in res.get("mounts", []) if isinstance(m.get("dir"), str)]
            self.app.call_later(0, self._pick_mount, lst, dirs)
        h = self.state(lst).host
        if h is not None and not h.up:
            got(True, {"mounts": []})
            return
        link.send(P.FS_STAT, lambda req: P.encode_fs_stat(req, b"", P.ST_MOUNTS),
                  link.result(got))

    def _pick_mount(self, lst, dirs):
        st = self.state(lst)
        extra = ["Remote host..."] + (["Back to a folder of this machine"] if st.host is not None
                                      else [])
        i = self.app.choose("Mounts", extra + [M.display_name(d) for d in dirs])
        if i is None:
            return
        if i == 0:
            self.fmc.remote.switch(self, lst)
        elif i < len(extra):
            self.fmc.remote.leave(self, lst)
        else:
            self.open_dir(lst, M.s2b(dirs[i - len(extra)]))
            self.touch()

    def do_enter_dir(self):
        lst = self.target()
        r = lst.current()
        st = self.state(lst)
        if r is not None and (r[WF.FLAGS] or 0) & WF.DIR:
            lst.activate(app=self.app)
        elif r is not None and not (r[WF.FLAGS] or 0) & WF.PARENT:
            if st.arc is not None:          # Ctrl+PgDn on a member: into a nested archive
                CA.activate(self, lst, r[WF.NAME], r)
            elif st.path is not None and st.host is None:   # Ctrl+PgDn on a file: open it as an archive
                CA.enter(self, lst, M.join(st.path, M.s2b(r[WF.NAME])), r, force=True)

    def do_select_mask(self, select=True):
        lst = self.target()
        title = "Select" if select else "Deselect"
        mask = self.app.input_box(title, "Mask (*.txt,*.log|*~):", lst._last_mask)
        if not mask:
            return
        lst._last_mask = mask
        if mask.strip() in ("*", "*.*"):
            lst.select_all(self.app) if select else lst.clear_selection(self.app)
            return
        src = lst.source
        if src is None:
            return

        def got(ok, names):
            if not ok:
                self.app.toast("mask: %s" % (names.get("message") or names.get("error")), "danger", 4)
                return
            if lst.source is src:
                lst.mark_names(names, select, self.app)
                self.app.invalidate()
        src.names(mask, got)

    def do_mkdir(self):
        lst = self.target()
        st = self.state(lst)
        if st.path is None:
            return
        name = self.app.input_box("Make folder", "Create the folder:", "")
        if not name:
            return
        nb = M.s2b(name.strip())
        path = M.join(st.path, nb) if not nb.startswith(b"/") else nb

        def got(ok, res):
            if not ok:
                self.app.toast("make folder: %s" % (res.get("message") or res.get("error")),
                               "danger", 4)
                return
            if lst.source is not None and self.state(lst).path == st.path:
                lst.set_cursor_name(M.b2s(posixpath.basename(path)))
                lst.source.refresh()
                self.touch()
        if st.host is not None:
            self.fmc.remote.mkdir(self, lst, path, got)
            return
        self.fmc.link.send(P.FS_WRITE, lambda req: P.encode_fs_mkdir(req, path),
                           self.fmc.link.result(got))

    def do_insert(self, full):
        lst = self.target()
        st = self.state(lst)
        r = lst.current()
        if r is None or st.path is None or self.readonly:
            return
        name = r[WF.NAME]
        text = M.b2s(st.path) if (r[WF.FLAGS] or 0) & WF.PARENT and full else (
            M.b2s(M.join(st.path, M.s2b(name))) if full else name)
        self.fmc.send_fm(self.pane, P.FM_INSERT, {"text": text})
        self.typed += 1

    def do_cmdline_clear(self):
        if not self.typed and self.leave_results(self.target()):
            return
        if self.typed and not self.readonly:
            self.app.send_input(self.pane, "CTRL_E")
            self.app.send_input(self.pane, "CTRL_U")
        self.typed = 0

    def do_placeholder(self, what):
        self.app.flash(what)

    def do_arc(self, action):
        """The archive commands (F5.2)."""
        CA.do(self, action)


# ---- the widget --------------------------------------------------------------------

class FmView(PaneView):
    """A file-manager pane on screen: the panels and the command line under
    them; with the panels hidden (Ctrl+O) the pane's own emulator, i.e. the
    companion shell, as any pane."""

    def __init__(self, app, pane, source, ctl):
        PaneView.__init__(self, app, pane, source)
        object.__setattr__(self, "ctl", ctl)
        object.__setattr__(self, "_mode", None)

    def _panels_rect(self):
        h = self.h
        return self.x, self.y, self.w, (h - 1 if h >= 3 else h)

    def draw(self, scr, t, app, focused):
        ctl = self.ctl
        x, y, w, h = self.x, self.y, self.w, self.h
        if w <= 0 or h <= 0:
            return
        if ctl.model is None:
            scr.fill(x, y, w, h, " ", "text", "winBg")
            scr.text(x + 1, y, "file manager: loading…", "textDim", "winBg", clip=max(0, w - 2))
            return
        ed = ctl.editor
        if ed is not None and ed.view is None:
            scr.fill(x, y, w, h, " ", "text", "winBg")
            scr.text(x + 1, y, "editor: opening %s…" % M.display_name(M.b2s(ed.path)),
                     "textDim", "winBg", clip=max(0, w - 2))
            return
        mode = self.mode_widget()
        if mode is not None:
            object.__setattr__(self, "_mode", "file")
            mode.x, mode.y, mode.w, mode.h = x, y, w, h
            mode.draw(scr, t, app, focused)
            if ed is not None:
                ed.after_draw()
            return
        p = ctl.panels
        if not p.visible:
            if self._mode != "term":
                object.__setattr__(self, "_mode", "term")
                self._st.key = None             # draw every row again
            PaneView.draw(self, scr, t, app, focused)
            return
        object.__setattr__(self, "_mode", "panels")
        px, py, pw, ph = self._panels_rect()
        p.x, p.y, p.w, p.h = px, py, pw, ph
        scr.fill(px, py, pw, ph, " ", "text", "winBg")
        p.draw(scr, t, app, focused)
        if ctl.quick is not None:
            k = 1 - p.active_index
            other = p.other
            if p.left_on if k == 0 else p.right_on:
                ctl.quick.draw(scr, t, app, (other.x, other.y, other.w, other.h))
        ctl.after_draw()
        if ph < h:
            self._draw_cmdline(scr, x, y + h - 1, w, focused)

    def mode_widget(self):
        """The editor (F4.2) or the viewer (F4.1) shown instead of the
        panels, or None."""
        ctl = self.ctl
        if ctl.editor is not None:
            return ctl.editor.view
        if ctl.viewer is not None:
            return ctl.viewer.view
        return None

    def _draw_cmdline(self, scr, x, y, w, focused):
        """The command line: the companion shell's cursor row (its prompt
        and what is typed), or a placeholder prompt before it started."""
        ctl = self.ctl
        src = self.client.source(self.pane)
        m = src.mirror
        scr.fill(x, y, w, 1, " ", "text", "winBg")
        if ctl.shell and m.valid and m.height:
            cx, cy, _vis, _shape = m.cursor
            cy = max(0, min(cy, m.height - 1))
            r = src.row(cy)
            if r is not None:
                ch, fg, bg, at = r
                n = min(w, len(ch))
                scr.cells(x, y, list(ch[:n]), list(fg[:n]), list(bg[:n]), list(at[:n]))
            if focused and 0 <= cx < w and hasattr(scr, "cursor"):
                scr.cursor = (x + cx, y)
            return
        st = ctl.state(ctl.panels.active)
        prompt = M.display_name(M.b2s(st.path)) + "> " if st.path is not None else "> "
        if len(prompt) > w // 2:
            prompt = "…" + prompt[-(w // 2):]
        scr.text(x, y, prompt, "textDim", "winBg", clip=w)
        if focused and hasattr(scr, "cursor") and len(prompt) < w:
            scr.cursor = (x + len(prompt), y)

    # ---- keys --------------------------------------------------------------------
    def on_key(self, key, app):
        ctl = self.ctl
        if ctl.model is None:
            return True
        fmc = ctl.fmc
        if ctl.editor is not None:
            cid = fmc.edit_registry.global_table().get(key)
            if cid is not None:
                fmc.run(cid)
            else:
                ctl.editor.key(key, app)
            return True
        if ctl.viewer is not None:
            cid = fmc.view_registry.global_table().get(key)
            if cid is not None:
                fmc.run(cid)
            else:
                ctl.viewer.view.on_key(key, app)
                ctl.touch()
            return True
        p = ctl.panels
        if not p.visible:
            if fmc.registry.global_table().get(key) == "fm-toggle-panels":
                fmc.run("fm-toggle-panels")
            else:
                PaneView.on_key(self, key, app)
                ctl.typed = 0
            return True
        lst = p.active
        if lst.search_text is not None:
            if p.on_key(key, app):
                ctl.touch()
                return True
        cid = fmc.registry.global_table().get(key)
        if cid is not None and not (ctl.typed and key in CMDLINE_KEYS):
            fmc.run(cid)
            return True
        if (isinstance(key, str) and len(key) == 5 and key.startswith("ALT_")
                and key[4].isprintable()):
            p.on_key(key, app)              # quick search (Far)
            ctl.touch()
            return True
        ctl.type_key(key)
        return True

    def enter_copy_mode(self):
        """Copy mode is the shell's: only with the panels hidden (Ctrl+O)."""
        ctl = self.ctl
        if ctl.model is not None and ctl.panels.visible:
            self.client.flash("copy mode: hide the panels first (Ctrl+O)")
            return
        PaneView.enter_copy_mode(self)

    def on_paste(self, text, app):
        ctl = self.ctl
        if ctl.model is None:
            return True
        if ctl.editor is not None:
            ctl.editor.paste(text, app)
            return True
        if ctl.viewer is not None:
            return True
        if not ctl.panels.visible:
            return PaneView.on_paste(self, text, app)
        ctl.paste(text)
        return True

    # ---- mouse -------------------------------------------------------------------
    def _in_panels(self, ly):
        ctl = self.ctl
        return ctl.model is not None and ctl.panels.visible and ly < self._panels_rect()[3]

    def on_click(self, app, lx, ly, btn=0):
        ctl = self.ctl
        mode = self.mode_widget() if ctl.model is not None else None
        if mode is not None:
            self.client.pane_clicked(self.pane)
            mode.on_click(app, lx, ly, btn)
            ctl.touch()
            if ctl.editor is not None:
                ctl.editor.changed()
            return
        if ctl.model is not None and ctl.panels.visible:
            self.client.pane_clicked(self.pane)
            if ly < self._panels_rect()[3]:
                ctl.panels.on_click(app, lx, ly, btn)
                ctl.touch()
            return
        PaneView.on_click(self, app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        mode = self.mode_widget() if self.ctl.model is not None else None
        if mode is not None:
            if hasattr(mode, "on_drag"):
                mode.on_drag(app, lx, ly)
            if self.ctl.editor is not None:
                self.ctl.editor.changed()
            return
        if self.ctl.model is not None and self.ctl.panels.visible:
            self.ctl.panels.on_drag(app, lx, ly)
            self.ctl.touch()
            return
        PaneView.on_drag(self, app, lx, ly)

    def on_release(self, app, lx, ly):
        if self.ctl.model is not None and self.ctl.panels.visible:
            self.ctl.panels.on_release(app, lx, ly)
            return
        PaneView.on_release(self, app, lx, ly)

    def on_wheel(self, d, app):
        mode = self.mode_widget() if self.ctl.model is not None else None
        if mode is not None:
            r = mode.on_wheel(d, app)
            self.ctl.touch()
            if self.ctl.editor is not None:
                self.ctl.editor.changed()
            return r
        if self.ctl.model is not None and self.ctl.panels.visible:
            r = self.ctl.panels.on_wheel(d, app)
            self.ctl.touch()
            return r
        return PaneView.on_wheel(self, d, app)

    def context_menu(self, app, lx, ly):
        if self.ctl.model is not None and (self.ctl.panels.visible or self.mode_widget() is not None):
            return None                     # a right click selects (Far)
        return PaneView.context_menu(self, app, lx, ly)


# ---- commands ------------------------------------------------------------------------

def _fm(app):
    fmc = getattr(app, "fm", None)
    return fmc is not None and fmc.active_ctl() is not None


def _fm_writable(app):
    return _fm(app) and not app.readonly


def _never(app):
    return False


def _fm_jobs(app):
    return _fm_writable(app) and app.fm.jobs.available


def _fm_jobs_view(app):
    return _fm(app) and app.fm.jobs.available


def _viewer_open(app):
    fmc = getattr(app, "fm", None)
    ctl = fmc.active_ctl() if fmc is not None else None
    return ctl is not None and ctl.viewer is not None and ctl.editor is None


def _editor_open(app):
    fmc = getattr(app, "fm", None)
    ctl = fmc.active_ctl() if fmc is not None else None
    return ctl is not None and ctl.editor is not None


def _editor_writable(app):
    fmc = getattr(app, "fm", None)
    ctl = fmc.active_ctl() if fmc is not None else None
    return ctl is not None and ctl.editor is not None and ctl.editor.writable


def fm_commands():
    """The file-manager commands. ``global_key`` is the Far key, active
    only while a file-manager pane has the focus; ``menu`` is one of
    "Panel" (shown in both the Left and the Right menu, acting on that
    side; by key on the active panel), "Files", "Commands", "Options"."""
    C = _cmds.Command

    def act(name, *args):
        return lambda a: a.fm.cmd(name, *args)

    def lst(action, *args):
        return lambda a: a.fm.cmd("list", action, *args)

    def pan(action):
        return lambda a: a.fm.cmd("panels", action)

    def ph(text):
        return lambda a: a.fm.cmd("placeholder", text)

    def vw(action):
        return lambda a: a.fm.cmd("viewer", action)

    def ed(action):
        return lambda a: a.fm.cmd("editor", action)

    def c(cid, label, menu, key, handler, enabled=_fm):
        return C(cid, label, menu, None, handler, enabled, global_key=key)

    out = []
    for view, key, label in (("brief", "CTRL_1", "&Brief"), ("medium", "CTRL_2", "&Medium"),
                             ("full", "CTRL_3", "&Full"), ("wide", "CTRL_4", "&Wide"),
                             ("detailed", "CTRL_5", "&Detailed")):
        out.append(c("fm-view-" + view, label, "Panel", key, act("view", view)))
    for sort, key, label in (("name", "CTRL_F3", "Sort by &name"),
                             ("ext", "CTRL_F4", "Sort by e&xtension"),
                             ("mtime", "CTRL_F5", "Sort by &time"),
                             ("size", "CTRL_F6", "Sort by si&ze"),
                             ("unsorted", "CTRL_F7", "&Unsorted")):
        out.append(c("fm-sort-" + sort, label, "Panel", key, act("sort", sort)))
    out += [
        c("fm-sort-menu", "S&ort modes...", "Panel", "CTRL_F12", act("sort_menu")),
        c("fm-toggle-hidden", "&Hidden files on/off", "Panel", "CTRL_H", act("toggle_hidden")),
        c("fm-refresh", "&Re-read", "Panel", "CTRL_R", act("refresh")),
        c("fm-goto", "&Go to folder...", "Panel", "CTRL_G", act("goto")),
        c("fm-mounts", "M&ounts...", "Panel", None, act("mounts")),
        # Files
        c("fm-view", "&View", "Files", "F3", act("view_file")),
        c("fm-edit", "&Edit", "Files", "F4", act("edit_file")),
        c("fm-copy", "&Copy", "Files", "F5", act("job", "copy"), _fm_jobs),
        c("fm-move", "&Rename or move", "Files", "F6", act("job", "move"), _fm_jobs),
        c("fm-mkdir", "&Make folder...", "Files", "F7", act("mkdir"), _fm_writable),
        c("fm-delete", "&Delete", "Files", "F8", act("job", "delete"), _fm_jobs),
        c("fm-copy-current", "Copy the file under the cursor...", "Files", "SHIFT_F5",
          act("job", "copy_current"), _fm_jobs),
        c("fm-move-current", "Rename the file under the cursor...", "Files", "SHIFT_F6",
          act("job", "move_current"), _fm_jobs),
        c("fm-delete-perm", "Delete for &good", "Files", "SHIFT_F8", act("job", "delete_perm"),
          _fm_jobs),
        c("fm-quick-view", "&Quick view", "Files", "CTRL_Q", act("quick_view")),
        c("fm-du", "Folder si&zes", "Files", "SHIFT_F3", act("du"), _fm_jobs),
        c("fm-du-all", "Sizes of all fol&ders", "Files", "ALT_F3", act("du_all"), _fm_jobs),
        c("fm-attributes", "Fi&le attributes...", "Files", "CTRL_A", act("attributes"), _fm_jobs),
        c("fm-symlink", "Create a symbolic lin&k...", "Files", "ALT_F6", act("symlink"),
          _fm_jobs),
        c("fm-multi-rename", "Mu&lti-rename...", "Files", "CTRL_F8", act("multi_rename"),
          _fm_jobs),
        c("fm-checksums", "Chec&ksums...", "Files", "CTRL_F9", act("checksums"), _fm_jobs),
        c("fm-verify", "Verify checksu&ms", "Files", "CTRL_F10", act("verify"), _fm_jobs),
        c("fm-recover", "Recover &unsaved changes", "Files", "CTRL_SHIFT_F4", act("recover"),
          _fm_writable),
        c("fm-discard", "Discard unsaved c&hanges", "Files", "CTRL_SHIFT_F8", act("discard"),
          _fm_writable),
        c("fm-toggle-select", "&Select/deselect", "Files", "INSERT", lst("toggle_select")),
        c("fm-select-up", "Select and up", "Files", "SHIFT_UP", lst("select_up")),
        c("fm-select-down", "Select and down", "Files", "SHIFT_DOWN", lst("select_down")),
        c("fm-select-page-up", "Select a page up", "Files", "SHIFT_PGUP", lst("select_page_up")),
        c("fm-select-page-down", "Select a page down", "Files", "SHIFT_PGDN",
          lst("select_page_down")),
        c("fm-select-home", "Select to the top", "Files", "SHIFT_HOME", lst("select_home")),
        c("fm-select-end", "Select to the end", "Files", "SHIFT_END", lst("select_end")),
        c("fm-select-mask", "Select &group...", "Files", "+", act("select_mask", True)),
        c("fm-deselect-mask", "U&nselect group...", "Files", "-", act("select_mask", False)),
        c("fm-invert", "&Invert selection", "Files", "*", lst("invert_selection")),
        c("fm-select-all", "Select &all", "Files", None, lst("select_all")),
        c("fm-clear-selection", "C&lear selection", "Files", None, lst("clear_selection")),
        c("fm-insert-name", "Name to command line", "Files", "CTRL_ENTER",
          act("insert", False), _fm_writable),
        c("fm-insert-path", "Path to command line", "Files", "CTRL_F", act("insert", True),
          _fm_writable),
        # Commands
        c("fm-up", "Cursor up", "Commands", "UP", lst("up")),
        c("fm-down", "Cursor down", "Commands", "DOWN", lst("down")),
        c("fm-column-left", "Column left", "Commands", "LEFT", lst("column_left")),
        c("fm-column-right", "Column right", "Commands", "RIGHT", lst("column_right")),
        c("fm-page-up", "Page up", "Commands", "PGUP", lst("page_up")),
        c("fm-page-down", "Page down", "Commands", "PGDN", lst("page_down")),
        c("fm-home", "First item", "Commands", "HOME", lst("home")),
        c("fm-end", "Last item", "Commands", "END", lst("end")),
        c("fm-enter", "&Open", "Commands", "ENTER", lst("activate")),
        c("fm-enter-dir", "Enter &folder", "Commands", "CTRL_PGDN", act("enter_dir")),
        c("fm-parent", "&Parent folder", "Commands", "CTRL_PGUP", lst("parent")),
        c("fm-root", "&Root folder", "Commands", "\x1c", lst("root")),
        c("fm-switch", "Other &panel", "Commands", "TAB", pan("switch_panel")),
        c("fm-swap", "S&wap panels", "Commands", "CTRL_U", pan("swap_panels")),
        c("fm-toggle-panels", "Panels on/off (s&hell)", "Commands", "CTRL_O",
          pan("toggle_panels")),
        c("fm-shell-window", "&Shell in a window", "Commands", None,
          act("shell_window"), _fm_writable),
        c("fm-mounts-left", "Mounts, left panel...", "Commands", "ALT_F1", act("mounts", 0)),
        c("fm-mounts-right", "Mounts, right panel...", "Commands", "ALT_F2", act("mounts", 1)),
        c("fm-cmdline-clear", "Clear the command line", "Commands", "ESCAPE",
          act("cmdline_clear")),
        c("fm-jobs", "&Jobs", "Commands", "ALT_F11", act("jobs"), _fm_jobs_view),
        c("fm-find", "&Find file...", "Commands", "ALT_F7", act("find"), _fm_jobs),
        c("fm-info", "&Info panel", "Commands", "CTRL_L", act("info")),
        c("fm-compare", "Compare fol&ders...", "Commands", "ALT_F9", act("compare"), _fm_jobs),
        c("fm-usermenu", "&User menu...", "Commands", "F2", act("usermenu"), _fm_writable),
        c("fm-hotlist", "Folder &hotlist...", "Commands", "CTRL_D", act("hotlist")),
        c("fm-hotlist-add", "Add the folder to the hotlis&t", "Commands", None,
          act("hotlist_add")),
        c("fm-bookmark-set", "Set a book&mark...", "Commands", None, act("bookmark_set"))] + [
        c("fm-bookmark-%s" % n, "Go to bookmark &%s" % n, "Commands", "CTRL_%s" % n,
          act("bookmark_go", n)) for n in "67890"] + [
        # Options
        c("fm-toggle-left", "&Left panel on/off", "Options", "CTRL_F1", pan("toggle_left")),
        c("fm-toggle-right", "&Right panel on/off", "Options", "CTRL_F2", pan("toggle_right")),
        c("fm-menu", "&Menu bar", "Options", "F9", act("menu")),
    ]
    # the viewer (F4.1): these keys act while it is open (its own table)
    for cid, label, key, action in (
            ("fm-viewer-close", "&Close", "F3", "close"),
            ("fm-viewer-quit", "&Quit", "F10", "quit"),
            ("fm-viewer-escape", "Cancel or close", "ESCAPE", "escape"),
            ("fm-viewer-wrap", "&Wrap on/off", "F2", "wrap"),
            ("fm-viewer-hex", "&Hex on/off", "F4", "hex"),
            ("fm-viewer-encoding", "&Encoding", "F8", "encoding"),
            ("fm-viewer-search", "&Search...", "F7", "search"),
            ("fm-viewer-search-next", "Search &next", "SHIFT_F7", "next"),
            ("fm-viewer-search-prev", "Search &previous", "ALT_F7", "prev"),
            ("fm-viewer-goto", "&Go to...", "ALT_F8", "goto"),
            ("fm-viewer-follow", "&Follow the end on/off", "f", "follow")):
        out.append(c(cid, label, "Viewer", key, vw(action), _viewer_open))
    out.append(c("fm-viewer-edit", "&Edit this file", "Viewer", "F6", vw("edit"), _viewer_open))
    out.append(c("fm-viewer-menu", "&Menu", "Viewer", "F9", act("menu"), _viewer_open))
    # the editor (F4.2): its own table too
    for cid, label, key, action, en in (
            ("fm-edit-save", "&Save", "F2", "save", _editor_writable),
            ("fm-edit-save-as", "Save &as...", "SHIFT_F2", "save_as", _editor_writable),
            ("fm-edit-close", "&Close", "F10", "close", _editor_open),
            ("fm-edit-escape", "Cancel or close", "ESCAPE", "escape", _editor_open),
            ("fm-edit-search", "&Search...", "F7", "search", _editor_open),
            ("fm-edit-search-next", "Search &next", "SHIFT_F7", "next", _editor_open),
            ("fm-edit-search-prev", "Search &previous", "ALT_F7", "prev", _editor_open),
            ("fm-edit-replace", "&Replace...", "CTRL_F7", "replace", _editor_writable),
            ("fm-edit-goto", "&Go to...", "ALT_F8", "goto", _editor_open),
            ("fm-edit-encoding", "&Encoding", "F8", "encoding", _editor_open),
            ("fm-edit-reload", "Re&load from disk", "CTRL_SHIFT_R", "reload", _editor_writable)):
        out.append(c(cid, label, "Editor", key, ed(action), en))
    out.append(c("fm-edit-menu", "&Menu", "Editor", "F9", act("menu"), _editor_open))
    out += CA.commands(c)                       # F5.2: archive jobs
    out += CR.commands(c)                       # F7.8: remote panels
    return out


#: commands of the file manager extras (F7), imported when first used:
#: name -> (module, function, leading arguments)
_EXTRAS = {
    "du": ("client_sizes", "folder_sizes", ()),
    "du_all": ("client_sizes", "folder_sizes", (True,)),
    "du_current": ("client_sizes", "folder_sizes", (False, True)),
    "checksums": ("client_check", "checksums", ()),
    "verify": ("client_check", "verify_file", ()),
    "compare": ("client_compare", "compare_folders", ()),
    "multi_rename": ("client_rename", "multi_rename", ()),
    "attributes": ("client_attrs", "attributes", ()),
    "symlink": ("client_attrs", "make_symlink", ()),
    "info": ("client_attrs", "info_panel", ()),
    "usermenu": ("client_hotlist", "user_menu", ()),
    "hotlist": ("client_hotlist", "hotlist_menu", ()),
    "hotlist_add": ("client_hotlist", "hotlist_add", ()),
    "bookmark_set": ("client_hotlist", "bookmark_set", ()),
    "bookmark_go": ("client_hotlist", "bookmark_go", ()),
}


#: commands a panel that shows another host (F7.8) refuses, with the reason
REMOTE_REFUSED = {
    "shell_window": "a shell window runs on this machine",
    "find": "find runs on this machine's job host (use it in a local panel)",
    "du": "folder sizes run on this machine's job host",
    "du_all": "folder sizes run on this machine's job host",
    "du_current": "folder sizes run on this machine's job host",
    "checksums": "checksums run on this machine's job host",
    "verify": "verify runs on this machine's job host",
    "compare": "compare folders works on this machine's folders only",
    "symlink": "links are made on this machine only",
    "info": "the info panel describes this machine's volume",
    "usermenu": "the user menu types commands for this machine's shell",
    "insert": "names of another host are not typed into this machine's command line",
    "recover": "the editor works on this machine's files only",
    "discard": "the editor works on this machine's files only",
    "arc": "archives on another host are not supported yet",
}


# ---- the app's part ------------------------------------------------------------------

class FmClient(object):
    """See the module text. ``app.fm`` of a ``ClientApp``."""

    def __init__(self, app):
        self.app = app
        self.link = FsLink(app)
        self.ctls = {}              # pane id -> FmCtl
        self.req = 0
        cfg = app.cfg.get("fm") if isinstance(app.cfg, dict) else None
        cfg = cfg if isinstance(cfg, dict) else None
        cmds = fm_commands()
        self.registry = _cmds.Registry([c for c in cmds if c.menu not in MODE_MENUS], cfg)
        self.registry.set_prefix(app.registry.prefix)
        #: the viewer's commands (F4.1), active while it is open
        self.view_registry = _cmds.Registry([c for c in cmds if c.menu == "Viewer"], cfg)
        self.view_registry.set_prefix(app.registry.prefix)
        #: the editor's commands (F4.2), active while it is open
        self.edit_registry = _cmds.Registry([c for c in cmds if c.menu == "Editor"], cfg)
        self.edit_registry.set_prefix(app.registry.prefix)
        #: EDIT requests and editor sessions of this connection (F4.2)
        self.edit = CE.EditLink(app)
        #: Enter on a file: ``fn(ctl, side, path, row)`` (the viewer)
        self.on_open_file = self.view_file
        #: F3 and F4: ``fn(ctl, side, path, row)`` (F4.1, F4.2)
        self.on_view = self.view_file
        self.on_edit = self.edit_file
        #: jobs of this connection and the jobs panel (F3.3)
        self.jobs = CJ.JobsClient(app)
        #: connections to other hosts: remote panels (F7.8)
        self.remote = CR.RemoteManager(self)

    # ---- connection ----------------------------------------------------------------
    @property
    def available(self):
        conn = self.app.conn
        return conn is not None and bool((conn.caps or 0) & P.CAP_FS)

    @property
    def client_id(self):
        conn = self.app.conn
        return (conn.welcome or {}).get("client_id", 0) if conn is not None else 0

    def send_fm(self, pane, op, body=None):
        """FM to the server; returns its ``req`` (0 when it was not sent)."""
        conn = self.app.conn
        if conn is None or conn.closed or not self.available:
            return 0
        self.req += 1
        try:
            conn.send_msg(P.FM, P.encode_fm(self.req, pane, op, body))
        except ServerGone as e:
            self.app.lost(e.reason, retry=True)
            return 0
        except P.ProtocolError as e:
            self.app.toast("file manager: %s" % e, "danger", 4)
            return 0
        self.app._after_send()
        return self.req

    def on_message(self, mtype, payload):
        if mtype == P.FM_STATE:
            req, pane, rev, kind, origin, body = P.decode_fm_state(payload)
            ctl = self.ctls.get(pane)
            if ctl is not None:
                ctl.on_state(req, rev, kind, origin, body)
                self.app.invalidate()
        elif mtype in P.EDIT_SERVER_TYPES:
            self.edit.on_message(mtype, payload)
            self.app.invalidate()
        elif mtype in P.JOB_SERVER_TYPES:
            self.jobs.on_message(mtype, payload)
        else:
            self.link.on_message(mtype, payload)

    def layout_changed(self, lay):
        """LAYOUT: controllers of panes that are gone go (with their
        listings and watches). A controller is made when its pane is first
        shown (``make_view``) and kept while the pane lives, so a window
        switch back shows it at once; panes never shown cost nothing."""
        gone = False
        for pane in list(self.ctls):
            if pane not in lay.panes or lay.panes[pane].get("kind") != "fm":
                self.ctls.pop(pane).close()
                gone = True
        if gone:
            self.remote.gc()

    def reconnected(self):
        self.link.reset()
        self.edit.reset()
        self.jobs.reconnected()
        for ctl in self.ctls.values():
            ctl.reconnected()

    def make_view(self, pane, source):
        ctl = self.ctls.get(pane)
        if ctl is None:
            ctl = self.ctls[pane] = FmCtl(self, pane)
            self.remote.xfer_manager()      # interrupted transfers of an earlier run (F7.8)
            if self.available:
                ctl.request_full()
                self.jobs.probe()
        return FmView(self.app, pane, source, ctl)

    def active_ctl(self):
        v = self.app.active_view
        return v.ctl if isinstance(v, FmView) else None

    # ---- commands ------------------------------------------------------------------
    def registries(self):
        return (self.registry, self.view_registry, self.edit_registry)

    def mode_registry(self):
        """The registry whose keys act now: the viewer's while it is open."""
        ctl = self.active_ctl()
        if ctl is not None and ctl.editor is not None:
            return self.edit_registry
        if ctl is not None and ctl.viewer is not None:
            return self.view_registry
        return self.registry

    def view_file(self, ctl, side, path, row):
        ctl.open_viewer(path, row, host=ctl.state(ctl.list_of(side)).host)

    def edit_file(self, ctl, side, path, row):
        h = ctl.state(ctl.list_of(side)).host
        if h is not None:
            import conmux.client_xfer as CX
            CX.edit_copy(ctl, side, path, row)      # F4 on a remote file: copy here and edit
            return
        ctl.open_editor(path)

    def run(self, cid, side=None):
        """Run file-manager command ``cid`` (on ``side`` when a Left/Right
        menu item names one)."""
        cmd = None
        for reg in self.registries():
            cmd = reg.get(cid)
            if cmd is not None:
                break
        ctl = self.active_ctl()
        if cmd is None or ctl is None:
            return False
        if CA.intercept(self, cid, ctl):            # F5 / F6 / F8 where an archive is involved
            return True
        if not cmd.enabled(self.app):
            self.app.toast("%s: not available" % cmd.plain_label, "warning", 2)
            return False
        ctl.side_override = side
        try:
            cmd.handler(self.app)
        finally:
            ctl.side_override = None
        ctl.touch()
        self.app.invalidate()
        return True

    def cmd(self, name, *args):
        ctl = self.active_ctl()
        if ctl is None:
            return
        if name in REMOTE_REFUSED and ctl.state(ctl.target()).host is not None:
            self.app.toast("not on a panel that shows another host: %s" % REMOTE_REFUSED[name],
                           "warning", 4)
            return
        if name == "shell_window":
            st = ctl.state(ctl.target())
            if st.path is None or st.arc is not None:
                self.app.toast("Open a local folder to start a shell here", "warning", 3)
                return
            self.app.cmd_float_new(cwd=M.b2s(st.path))
            return
        if name in ("remote", "remote_connect", "remote_leave", "xfer_resume"):
            lst = ctl.target()
            if name == "remote":
                self.remote.switch(ctl, lst)
            elif name == "remote_connect":
                self.remote.reconnect(ctl, lst)
            elif name == "remote_leave":
                self.remote.leave(ctl, lst)
            else:
                self.remote.xfer_resume(ctl)
            return
        if name in ("view_file", "edit_file"):
            self._file_hook(ctl, name)
            return
        if name == "quick_view":
            ctl.toggle_quick()
            return
        if name in ("recover", "discard"):
            lst = ctl.target()
            r = lst.current()
            st = ctl.state(lst)
            if r is None or st.path is None or (r[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
                return
            path = M.join(st.path, M.s2b(r[WF.NAME]))
            if name == "recover":
                ctl.open_editor(path, "recover")
            else:
                ctl.discard_journal(path)
            return
        if name == "menu":
            self.open_menu()
            return
        if name == "jobs":
            CJ.open_panel(self.app)
            return
        if name == "job":
            CJ.fm_action(ctl, args[0])
            return
        if name == "find":
            CFD.find_dialog(ctl)
            return
        ex = _EXTRAS.get(name)
        if ex is not None:
            import importlib
            getattr(importlib.import_module("conmux." + ex[0]), ex[1])(ctl, *ex[2], *args)
            return
        getattr(ctl, "do_" + name)(*args)

    def _file_hook(self, ctl, name):
        lst = ctl.target()
        r = lst.current()
        st = ctl.state(lst)
        if getattr(lst.source, "is_placeholder", False):
            return
        if st.arc is not None:              # F3 / F4 on an archive member (F5.1)
            CA.view_member(ctl, lst, r, edit=name == "edit_file")
            return
        if (name == "view_file" and r is not None and st.path is not None
                and (r[WF.FLAGS] or 0) & WF.DIR and not (r[WF.FLAGS] or 0) & WF.PARENT):
            self.cmd("du_current")           # F3 on a folder: its size (F7.4)
            return
        if r is None or st.path is None or (r[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
            return
        path = M.join(st.path, M.s2b(r[WF.NAME]))
        fn = self.on_edit if name == "edit_file" else self.on_view
        if fn is not None:
            fn(ctl, ctl.side_of(lst), path, r)
        else:
            self.app.flash("no editor yet" if name == "edit_file" else "no viewer yet")

    def open_file(self, ctl, side, path, row):
        """Enter on a file (hook for F4.1)."""
        if self.on_open_file is not None:
            self.on_open_file(ctl, side, path, row)
        else:
            self.app.flash("%s: no viewer yet" % M.display_name(M.b2s(posixpath.basename(path))))

    def menubar(self):
        """The F9 menu bar: Left and Right hold the "Panel" commands for
        that side; Files, Commands, Options the commands of those menus."""
        reg = self.mode_registry()
        if reg is not self.registry:
            name = MODE_MENUS[0] if reg is self.view_registry else MODE_MENUS[1]
            reg = reg
            items = [{"label": c.label, "hint": reg.hint(c.id), "disabled": not c.enabled(self.app),
                      "command": c.id, "action": (lambda a, _id=c.id: self.run(_id))}
                     for c in reg]
            return [("&" + name, items)]
        out = []
        for m in FM_MENUS:
            name = m.replace("&", "")
            items = []
            if name in ("Left", "Right"):
                side = 0 if name == "Left" else 1
                for c in reg:
                    if c.menu == "Panel":
                        items.append({"label": c.label, "hint": reg.hint(c.id),
                                      "disabled": not c.enabled(self.app), "command": c.id,
                                      "action": (lambda a, _id=c.id, _s=side: self.run(_id, _s))})
            else:
                for c in reg:
                    if c.menu == name:
                        items.append({"label": c.label, "hint": reg.hint(c.id),
                                      "disabled": not c.enabled(self.app), "command": c.id,
                                      "action": (lambda a, _id=c.id: self.run(_id))})
            out.append((m, items))
        return out

    def open_menu(self):
        app = self.app
        app.menubar = self.menubar()
        app.call_later(0, app.open_menubar, 1)      # Left; the system menu is before it

    def palette_entries(self):
        return self.mode_registry().palette(self.app, self.run)

    def help_lines(self):
        """The file-manager keys for the help popup."""
        lines = self.registry.help_lines(menus=("Panel", "Files", "Commands", "Options"))
        out = ["File manager (keys without the prefix, in a file-manager pane)", ""] + lines[2:]
        for reg, menu in ((self.view_registry, "Viewer"), (self.edit_registry, "Editor")):
            out += [""] + reg.help_lines(menus=(menu,))[2:]
        return out

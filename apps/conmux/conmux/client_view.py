"""The file viewer of file-manager panes (F4.1): F3 views a file over the
panels, Ctrl+Q shows the file under the cursor in the other panel.

    RemoteFile  a ``console_ui.bytesource.BlockSource`` over FS_READ: a
                block that is read and not cached is asked for (one FS_READ
                of ``BLOCK`` bytes, plus the next block once a read reaches
                the second half of one: a small read-ahead); the answer's
                size and mtime keep the source's length and cache right; an
                FS_WATCH on the file asks for size and mtime again when it
                changes (``follow`` then stays on the end of a growing
                file). Closed, it drops every answer still on its way.
    ViewerCtl   the full viewer of one file-manager pane: a ``FileViewer``
                over a ``RemoteFile``; its state (path, offset, wrap, hex,
                follow, encoding, the last search) is the ``viewer`` field
                of the pane's model in the server, so a reattach from any
                client shows the same file at the same place
    QuickView   Ctrl+Q: a ``FileViewer`` drawn over the passive panel that
                follows the active panel's cursor. It switches files only
                when it is drawn, so a burst of cursor keys opens one file,
                not every file passed; the source of a file the cursor left
                is closed at once (its answers are dropped).

Only the blocks a frame shows (plus the read-ahead) cross the socket: a 10
GB file opens with one or two blocks. File contents are data: the viewer
draws control characters as visible glyphs, names go through
``fm_model.display_name``.
"""
import posixpath

from console_ui.bytesource import BlockSource
from console_ui.widgets_view import ENCODINGS, FileViewer

from conmux import fm_model as M
from conmux import proto as P

__all__ = ["RemoteFile", "ViewerCtl", "QuickView", "BLOCK", "CACHE_BLOCKS"]

#: bytes of one block fetched (a screen of text is a few KiB)
BLOCK = 64 * 1024
#: blocks kept per file
CACHE_BLOCKS = 64


class RemoteFile(BlockSource):
    """A file of the server as a ``BlockSource`` (see the module text).
    ``link`` is the pane's ``client_fm.FsLink``; ``size`` a first guess
    (the listing's), corrected by the first answer."""

    def __init__(self, link, path, size=0, block=BLOCK, cache_blocks=CACHE_BLOCKS, watch=True):
        BlockSource.__init__(self, self._fetch, max(0, int(size or 0)), block, cache_blocks)
        self.link = link
        self.path = path
        self.mtime_ns = None
        self.closed = False
        self.want_watch = watch
        self.wid = None
        self.probing = False
        self.probe_again = False
        self.known = False          # an answer told the real size
        self.on_known = None        # fn() after the first answer
        self.on_rewritten = None    # fn() when the bytes changed in place (same length)
        self.requests = 0           # FS_READs sent
        self.data_bytes = 0         # bytes of file data received

    # ---- requests ------------------------------------------------------------------
    def start(self):
        """Ask for the first block (whatever the size guess) and watch the
        file."""
        if self.closed:
            return
        with self._lock:
            self._wanted.add(0)
            self.fetches += 1
        self._send(0, self.block_size)
        if self.want_watch and self.wid is None:
            self.wid = 0                    # asked
            path = self.path
            self.link.send(P.FS_WATCH, lambda req: P.encode_fs_watch(req, path),
                           self.link.result(self._watched))

    def _fetch(self, off, n):
        if self.closed:
            return None
        self._send(off, n)
        return None

    def _send(self, off, n):
        path = self.path
        self.requests += 1
        self.link.send(P.FS_READ, lambda req: P.encode_fs_read(req, path, off, n),
                       lambda mtype, d, off=off: self._got(off, mtype, d))

    def read(self, off, n):
        data = BlockSource.read(self, off, n)
        size = self._size
        end = min(off + n, size)
        if end > 0 and not self.closed:
            bs = self.block_size
            b = (end - 1) - (end - 1) % bs
            if (end - b) * 2 >= bs and b + bs < size:
                self._request(b + bs)       # the next block, before it is needed
        return data

    def _got(self, off, mtype, d):
        if self.closed:
            return
        if mtype != P.FS_DATA:
            res = d[1] if mtype == P.FS_RESULT else {}
            msg = (res or {}).get("message") or (res or {}).get("error") or "read failed"
            with self._lock:
                self._wanted.discard(off)
            self.fail(off, msg)
            return
        _req, size, mtime, _off, data = d
        self.data_bytes += len(data)
        self._seen(size, mtime)
        # a block shorter than the file (as the answer says it is now) was
        # asked for an older, shorter length: ask again, do not store it
        full = len(data) >= min(self.block_size, max(0, size - off))
        if size != self._size:
            self.set_size(size)             # forgets what was asked for a longer one
        if full and off < size:
            with self._lock:
                self._wanted.add(off)
            self.deliver(off, data)
        else:
            with self._lock:
                self._wanted.discard(off)
            self._notify("data")            # readers read again (and ask again)

    def _seen(self, size, mtime):
        """An answer's size and mtime: a changed mtime at the same size means
        the bytes changed (drop the cache); a growth is an append."""
        first = not self.known
        self.known = True
        if self.mtime_ns is not None and mtime != self.mtime_ns and size <= self._size:
            self.drop_cache()
            if self.on_rewritten is not None:
                self.on_rewritten()
            if self.error is not None:
                self.retry()
            else:
                self._notify("data")
        self.mtime_ns = mtime
        if first and self.on_known is not None:
            if size != self._size:
                self.set_size(size)
            self.on_known()

    def probe(self):
        """Ask for size and mtime (a read of 0 bytes)."""
        if self.closed:
            return
        if self.probing:
            self.probe_again = True
            return
        self.probing = True
        path = self.path
        self.link.send(P.FS_READ, lambda req: P.encode_fs_read(req, path, 0, 0), self._probed)

    def _probed(self, mtype, d):
        self.probing = False
        if self.closed:
            return
        if mtype == P.FS_DATA:
            _req, size, mtime, _off, _data = d
            if self.error is not None and self.error[0] in ("removed", "fetch"):
                self._failed.clear()
                self._set_error(None)
            self._seen(size, mtime)
            if size != self._size:
                self.set_size(size)
        else:
            res = d[1] if mtype == P.FS_RESULT else {}
            code = "removed" if (res or {}).get("error") == "not-found" else "fetch"
            self._set_error((code, (res or {}).get("message") or ""))
        if self.probe_again:
            self.probe_again = False
            self.probe()

    # ---- the watch -------------------------------------------------------------------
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

    def watch_event(self, mask, name):
        if self.closed:
            return
        if mask & P.W_GONE:
            # deleted or moved away (an editor's save renames over it): the
            # path may name a new file now; watch that one
            self.link.watches.pop(self.wid, None)
            self.wid = None
            self.start_watch_again()
        self.probe()

    def start_watch_again(self):
        if self.want_watch and self.wid is None and not self.closed:
            self.wid = 0
            path = self.path
            self.link.send(P.FS_WATCH, lambda req: P.encode_fs_watch(req, path),
                           self.link.result(self._watched))

    def refresh(self):
        self.probe()
        return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        with self._lock:
            self._wanted.clear()
        if self.wid:
            wid = self.wid
            self.link.watches.pop(wid, None)
            self.link.send(P.FS_WATCH, lambda req: P.encode_fs_unwatch(req, wid))
        self.wid = None


def forget_bytes(view):
    """A ``FileViewer`` reads again what it shows (the file was rewritten
    in place: same offsets, other bytes). Its page and line caches are kept
    by offset and are not told by a "data" notice."""
    st = getattr(view, "_st", None)
    if st is None:
        return
    if getattr(st, "reader", None) is not None:
        st.reader.clear()
    if getattr(st, "lays", None) is not None:
        st.lays.clear()
    st.gen += 1
    view.invalidate(st.app)


def _title(path):
    return M.display_name(M.b2s(posixpath.basename(path.rstrip(b"/")) or path))


def search_args(text):
    """``(mode, query)`` of a search as typed (``hex:..``, ``re:..``)."""
    if text.startswith("hex:"):
        return "hex", text[4:]
    if text.startswith("re:"):
        return "regex", text[3:]
    return "text", text


class ViewerCtl(object):
    """The F3 viewer of one file-manager pane (see the module text)."""

    def __init__(self, fmctl, path, state=None, size=0, arc=None, host=None):
        self.fmctl = fmctl
        self.app = fmctl.app
        self.host = host            # F7.8: the remote host the file is on (None: this server's)
        self.link = host.link if host is not None else fmctl.fmc.link
        self.path = path
        self.arc = arc              # (chain, member): an archive member (F5.1)
        st = dict(state) if state else M.new_viewer(M.b2s(path))
        self.search_text = st.get("search", "")
        self.src = self._source(size)
        enc = st.get("encoding", "utf-8")
        self.view = FileViewer(0, 0, 40, 10, source=self.src, title=self._title(),
                               encoding=enc if enc in ENCODINGS else "utf-8",
                               wrap=st.get("wrap", True), hex=st.get("hex", False))
        self.want = None            # (offset, follow) to take once the size is known
        self._hook(self.src)
        self._place(st.get("offset", 0), st.get("follow", False))
        self.src.start()

    def _source(self, size):
        if self.arc is not None:
            from conmux import client_archive as CA
            return CA.make_member_source(self.link, self.arc, size)
        return RemoteFile(self.link, self.path, size)

    def _title(self):
        if self.arc is not None:
            from conmux import client_archive as CA
            return CA.member_title(self.arc[1])
        return _title(self.path)

    def _hook(self, src):
        src.on_known = self._known
        src.on_rewritten = lambda: forget_bytes(self.view)

    def _place(self, off, follow):
        """Go to ``off`` (or the end, following) once the file's size is
        known: before that every offset is past the end of a source of
        length 0."""
        if not self.src.known:
            self.want = (off, follow)
            return
        self.want = None
        if follow:
            self.view.set_follow(True)
        elif off:
            self.view.goto_offset(off)

    def _known(self):
        if self.want is not None:
            # once the answer that told the size has been taken in: the
            # source's size is still the guess while it is handled, and an
            # offset past the guess would be cut to 0 (F6.1: a viewer
            # restored at an offset came back at the top)
            self.app.post(self._known_now)

    def _known_now(self):
        if self.want is not None:
            off, follow = self.want
            self._place(off, follow)

    def state(self):
        """The ``viewer`` field of the model, as shown now."""
        v = self.view
        off, follow = self.want if self.want is not None else (int(v.top), bool(v.follow))
        out = {"path": M.b2s(self.path), "offset": off, "wrap": bool(v.wrap),
               "hex": bool(v.hex), "follow": follow, "encoding": v.encoding,
               "search": self.search_text}
        if self.arc is not None:
            from conmux import client_archive as CA
            out["arc"] = CA.member_model(self.arc)
        return out

    def apply(self, st):
        """A state from the model (another client's patch, a reattach)."""
        v = self.view
        if st.get("encoding") in ENCODINGS and st["encoding"] != v.encoding:
            v.set_encoding(st["encoding"])
        if st.get("wrap", v.wrap) != v.wrap:
            v.set_wrap(st["wrap"])
        if st.get("hex", v.hex) != v.hex:
            v.set_hex(st["hex"])
        self.search_text = st.get("search", self.search_text)
        follow = bool(st.get("follow", v.follow))
        off = st.get("offset")
        if not isinstance(off, int):
            off = v.top
        if follow != v.follow and not follow:
            v.set_follow(False)
        if follow != v.follow or (not follow and off != v.top):
            self._place(off, follow)

    def restart(self):
        """A new connection: the same file again, at the same place."""
        v = self.view
        top, follow = v.top, v.follow
        if self.want is not None:
            top, follow = self.want
        old = self.src
        old.close()
        self.src = self._source(old.size)
        self._hook(self.src)
        v.set_follow(False)
        v.set_source(self.src, title=self._title())
        self._place(top, follow)
        self.src.start()

    def close(self):
        self.view.close()
        self.src.close()

    # ---- commands --------------------------------------------------------------------
    def prompt_search(self, backwards=False):
        text = self.app.input_box("Search", "Text, hex:de ad or re:pattern:", self.search_text)
        if not text:
            return
        self.search_text = text
        mode, q = search_args(text)
        self.view.search(q, mode=mode, backwards=backwards)

    def search_again(self, backwards=False):
        v = self.view
        if v._st.last_search is None:
            if not self.search_text:
                self.prompt_search(backwards)
                return
            mode, q = search_args(self.search_text)
            v.search(q, mode=mode, backwards=backwards)
            return
        if backwards:
            v.find_prev()
        else:
            v.find_next()

    def prompt_goto(self):
        text = self.app.input_box("Go to", "Line, 50%, 0x1F00 or @8000:", "")
        if text:
            self.view.goto(text)


class QuickView(object):
    """Ctrl+Q (see the module text)."""

    def __init__(self, fmctl):
        self.fmctl = fmctl
        self.path = None
        self.src = None
        self.view = None
        self.opened = 0             # files opened (a burst of keys opens one)
        self.note = None            # text instead of a file (a directory, nothing)
        self.link = fmctl.fmc.link  # the link of the file shown (the active panel's host: F7.8)

    def target(self):
        """``(path, row)`` under the active panel's cursor, or None."""
        from console_ui import widgets_files as WF
        ctl = self.fmctl
        lst = ctl.panels.active
        r = lst.current()
        st = ctl.state(lst)
        if r is not None and getattr(st, "arc", None) is not None:
            from conmux import client_archive as CA
            return CA.quick_target(ctl, lst, r), r     # ("arc", chain, member) or None
        if r is None or st.path is None or getattr(lst.source, "is_placeholder", False):
            return None, r
        if (r[WF.FLAGS] or 0) & (WF.PARENT | WF.DIR):
            return None, r
        return M.join(st.path, M.s2b(r[WF.NAME])), r

    def sync(self):
        """Switch to the file under the cursor (at draw time)."""
        path, row = self.target()
        lst = self.fmctl.panels.active
        link = self.fmctl.link_of(lst)
        if path == self.path and link is self.link:
            return
        self.link = link
        self._close_src()
        self.path = path
        if path is None:
            self.note = None if row is None else M.display_name(row[0])
            return
        self.note = None
        size = row[1] if row is not None and isinstance(row[1], int) else 0
        if isinstance(path, tuple):                 # an archive member (F5.1)
            from conmux import client_archive as CA
            self.src = CA.make_member_source(link, path[1:], size)
            title = CA.member_title(path[2])
        else:
            self.src = RemoteFile(link, path, size, watch=True)
            title = _title(path)
        self.view = FileViewer(0, 0, 40, 10, source=self.src, title=title)
        self.src.on_rewritten = lambda v=self.view: forget_bytes(v)
        self.src.start()
        self.opened += 1

    def _close_src(self):
        if self.view is not None:
            self.view.close()
        if self.src is not None:
            self.src.close()
        self.view = self.src = None

    def draw(self, scr, t, app, rect, focused=False):
        self.sync()
        x, y, w, h = rect
        if w <= 0 or h <= 0:
            return
        if self.view is None:
            scr.fill(x, y, w, h, " ", "text", "winBg")
            scr.text(x + 1, y, "Quick view", "accent", "winBg", clip=max(0, w - 2))
            if self.note:
                scr.text(x + 1, y + 2, "Folder: %s" % self.note, "textDim", "winBg",
                         clip=max(0, w - 2), ellipsis=True)
            return
        v = self.view
        v.x, v.y, v.w, v.h = x, y, w, h
        v.draw(scr, t, app, focused)

    def close(self):
        self._close_src()
        self.path = None

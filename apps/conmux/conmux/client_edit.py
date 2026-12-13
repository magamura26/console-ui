"""The editor of file-manager panes (F4.2): F4 edits a file; the server
keeps a replica, so unsaved edits survive a killed client.

    EditLink        EDIT / EDIT_OPS of this connection: requests by ``req``,
                    sessions by ``eid``, byte counters
    RemoteOriginal  the original's bytes as a ``BlockSource`` over ED_READ:
                    read from the server's own descriptor of the file (the
                    replica's), so a file replaced on disk under the editor
                    does not change what the piece table points into
    EditorCtl       one pane's editor: opens the session (answering the
                    server's offer of an orphaned swap journal: recover /
                    discard / later), replays the session's operation log
                    over its own ``EditBuffer`` (same text, cursor, undo and
                    redo as the server's replica), shows an ``EditorView``,
                    streams every change (``OpLog.take()``) as EDIT_OPS once
                    per loop pass (``App.post``: no timer), saves through the
                    server (ED_SAVE: the server writes from its replica, so
                    nothing crosses the socket; a file changed on disk asks
                    overwrite / reload / save as), closes (save changes?).

Read-only: a client attached read-only, and a second client or pane while
another one writes, get the editor read-only, told who writes. Edits beyond
``MAX_UNSAVED`` bytes are refused before they are made; the server refuses
a batch past it too, and this editor then opens again from the server.

The model's ``editor`` field (``{"path"}``) says which pane edits which
file, so a reattach (another client, after a ``kill -9`` of this one)
opens it again and gets the server's replica.
"""
import posixpath

from console_ui.bytesource import PENDING, BlockSource
from console_ui.editbuf import EditBuffer
from console_ui.widgets_edit import EditorView

from conmux import edit_journal as J
from conmux import fm_model as M
from conmux import proto as P
from conmux.client_conn import ServerGone

__all__ = ["EditLink", "RemoteOriginal", "EditorCtl", "MAX_UNSAVED", "BLOCK"]

#: unsaved inserted bytes per file the editor accepts (the server's cap)
MAX_UNSAVED = 256 << 20
#: bytes of one ED_READ block
BLOCK = 64 * 1024
CACHE_BLOCKS = 64
#: lines of files up to this size are counted in the background (they are
#: read through the socket to count them)
AUTO_COUNT = 4 << 20
_EDITING = frozenset(("ENTER", "BACKSPACE", "DELETE", "TAB", "BACKTAB", "CTRL_V",
                      "SHIFT_INSERT", "CTRL_X", "SHIFT_DELETE"))


class EditLink(object):
    """EDIT requests over the app's connection (``app.fm.edit``)."""

    def __init__(self, app):
        self.app = app
        self.req = 0
        self.cbs = {}
        self.sessions = {}          # eid -> [EditorCtl] (two panes of this client may show one)
        self.bytes_in = 0
        self.ops_sent = 0           # EDIT_OPS messages
        self.ops_bytes = 0          # record bytes in them

    def reset(self):
        self.cbs.clear()
        self.sessions.clear()

    def join(self, eid, ctl):
        lst = self.sessions.setdefault(eid, [])
        if ctl not in lst:
            lst.append(ctl)

    def leave(self, eid, ctl):
        lst = self.sessions.get(eid)
        if lst and ctl in lst:
            lst.remove(ctl)
            if not lst:
                del self.sessions[eid]

    def _send(self, mtype, payload):
        conn = self.app.conn
        if conn is None or conn.closed:
            return False
        try:
            conn.send_msg(mtype, payload)
        except ServerGone as e:
            self.app.lost(e.reason, retry=True)
            return False
        self.app._after_send()
        return True

    def request(self, op, eid, body, cb=None):
        self.req += 1
        req = self.req
        try:
            payload = P.encode_edit(req, op, eid, body)
        except P.ProtocolError as e:
            if cb is not None:
                cb(False, {"error": "bad-args", "message": str(e)})
            return False
        if cb is not None:
            self.cbs[req] = cb
        if not self._send(P.EDIT, payload):
            self.cbs.pop(req, None)
            if cb is not None:
                cb(False, {"error": "failed", "message": "not connected"})
            return False
        return True

    def read(self, eid, gen, off, n):
        return self._send(P.EDIT, P.encode_edit_read(eid, gen, off, n))

    def ops(self, eid, gen, data):
        """Send the records ``data`` (split at record boundaries into
        EDIT_OPS of at most ``EDIT_OPS_MAX`` bytes). False when a record is
        larger than that or the send failed."""
        start = 0
        cut = 0
        for s, _b, e in J.split_records(data):
            if e - s > P.EDIT_OPS_MAX:
                return False
            if e - start > P.EDIT_OPS_MAX:
                if not self._ops1(eid, gen, data[start:cut]):
                    return False
                start = cut
            cut = e
        return self._ops1(eid, gen, data[start:])

    def _ops1(self, eid, gen, chunk):
        if not chunk:
            return True
        self.ops_sent += 1
        self.ops_bytes += len(chunk)
        return self._send(P.EDIT_OPS, P.encode_edit_ops(eid, gen, chunk))

    def on_message(self, mtype, payload):
        self.bytes_in += len(payload) + P.HEADER_SIZE
        if mtype == P.EDIT_RESULT:
            req, ok, res = P.decode_edit_result(payload)
            cb = self.cbs.pop(req, None)
            if cb is not None:
                cb(ok, res)
        elif mtype == P.EDIT_DATA:
            eid, gen, kind, off, data = P.decode_edit_data(payload)
            data = bytes(data)
            for ctl in list(self.sessions.get(eid, ())):
                ctl.on_data(gen, kind, off, data)
        elif mtype == P.EDIT_EVENT:
            eid, kind, body = P.decode_edit_event(payload)
            for ctl in list(self.sessions.get(eid, ())):
                ctl.on_event(kind, body)


class RemoteOriginal(BlockSource):
    """The original of a session (see the module text)."""

    def __init__(self, link, eid, gen, size, block=BLOCK, cache_blocks=CACHE_BLOCKS):
        BlockSource.__init__(self, self._fetch, size, block, cache_blocks)
        self.link = link
        self.eid = eid
        self.gen = gen
        self.closed = False
        self.requests = 0

    def _fetch(self, off, n):
        if not self.closed:
            self.requests += 1
            self.link.read(self.eid, self.gen, off, n)
        return None

    def read(self, off, n):
        data = BlockSource.read(self, off, n)
        size = self._size
        end = min(off + n, size)
        if end > 0 and not self.closed:
            bs = self.block_size
            b = (end - 1) - (end - 1) % bs
            if (end - b) * 2 >= bs and b + bs < size:
                self._request(b + bs)
        return data

    def got(self, off, data):
        if not self.closed:
            self.deliver(off, data)

    def close(self):
        self.closed = True
        with self._lock:
            self._wanted.clear()


def _name(path):
    return M.display_name(M.b2s(posixpath.basename(path.rstrip(b"/")) or path))


class EditorCtl(object):
    """The F4 editor of one file-manager pane (see the module text).
    ``state``: "opening", "offer" (asking about an orphan), "loading" (the
    log is arriving), "head" (waiting for the first block), "ready",
    "saving", "closed"."""

    def __init__(self, fmctl, path, answer=None):
        self.fmctl = fmctl
        self.app = fmctl.app
        self.link = fmctl.fmc.edit
        self.path = path
        self.state = "opening"
        self.eid = 0
        self.gen = 0
        self.size = 0
        self.writable = False
        self.holder = None
        self.src = None
        self.buf = None
        self.view = None
        self.log = None
        self.info = {}
        self.flush_posted = False
        self.sent = None            # (version, cursor, anchor, mode) when last flushed
        self.message = None
        self.open(answer)

    # ---- opening -------------------------------------------------------------------
    def open(self, answer=None):
        self.state = "opening"
        body = {"path": M.b2s(self.path), "pane": self.fmctl.pane,
                "view": bool(self.app.readonly)}
        if answer is not None:
            body["answer"] = answer
        self.link.request(P.ED_OPEN, 0, body, self._opened)

    def _opened(self, ok, res):
        if self.state == "closed":
            if ok and res.get("eid"):
                self.link.request(P.ED_CLOSE, res["eid"], {"pane": self.fmctl.pane})
            return
        if not ok:
            self.app.toast("%s: %s" % (_name(self.path), res.get("message") or res.get("error")),
                           "danger", 4)
            self.fmctl.close_editor(send=False)
            return
        if "offer" in res:
            self.state = "offer"
            self.app.call_later(0, self._ask_offer, res["offer"])
            return
        self.eid, self.gen, self.size = res["eid"], res["gen"], res["size"]
        self.writable = bool(res.get("writable"))
        self.holder = res.get("holder")
        self.info = res
        self.link.join(self.eid, self)
        self.src = RemoteOriginal(self.link, self.eid, self.gen, self.size)
        self.buf = EditBuffer(self.src, self.size)
        if res.get("log_bytes"):
            self.state = "loading"
            self.log = bytearray()
        else:
            self._replayed()

    def _ask_offer(self, offer):
        if self.state != "offer":
            return
        when = _when(offer.get("time"))
        what = M.display_name(offer.get("path") or M.b2s(self.path))
        if offer.get("changed"):
            i = self.app.choose("Unsaved changes of %s from %s: the file changed since, they "
                                "cannot be applied" % (what, when),
                                ["Discard them", "Keep them, open later"])
            answer = "discard" if i == 0 else None
        else:
            i = self.app.choose("Unsaved changes of %s from %s" % (what, when),
                                ["Recover", "Discard", "Later"])
            answer = ("recover", "discard")[i] if i in (0, 1) else None
        if answer is None:
            self.fmctl.close_editor(send=False)
            return
        self.open(answer)

    def on_data(self, gen, kind, off, data):
        if gen != self.gen:
            return
        if kind == P.EDD_ORIG:
            if self.src is not None:
                self.src.got(off, data)
            return
        if self.log is None or off != len(self.log):
            return                          # not ours (another pane's open of the same file)
        self.log += data
        if kind == P.EDD_LOG_END:
            log, self.log = bytes(self.log), None
            try:
                self.buf.apply_records(log)
            except (ValueError, RuntimeError) as e:
                self.app.toast("%s: the editor's log does not apply (%s)" % (_name(self.path), e),
                               "danger", 5)
                self.fmctl.close_editor()
                return
            self._replayed()

    def _replayed(self):
        """The log is in: wait for the first block (the encoding and line
        ending are guessed from it), then show the editor."""
        self.buf.log.take()                 # what the server sent is not sent back
        self.state = "head"
        head = self.src.read(0, min(65536, self.size)) if self.size else b""
        if head is PENDING:
            self.src.subscribe(self._head)
            return
        self._show()

    def _head(self, src, what):
        if self.state != "head" or what not in ("data", "error"):
            return
        src.unsubscribe(self._head)
        self.app.post(self._show)

    def _show(self):
        if self.state != "head":
            return
        old = self.view
        top = old.top if old is not None else None
        self.view = EditorView(0, 0, 40, 10, buffer=self.buf, path=M.b2s(self.path),
                               title=_name(self.path), read_only=not self.writable,
                               on_save=lambda v: self.save())
        self.view.auto_count = AUTO_COUNT
        if old is not None:
            old.close()
            if top is not None and top <= self.buf.size:
                self.view.top = top
        self.state = "ready"
        self.sent = self._mark()
        msgs = []
        if not self.writable:
            msgs.append("read-only: %s" % (("%s edits this file" % self.holder) if self.holder
                                            else "this client is read-only"))
        if self.info.get("recovered") is not None:
            msgs.append("recovered %d changes" % self.info["recovered"])
        if self.info.get("cut"):
            msgs.append("the swap journal was damaged: %s" % self.info["cut"].get("why", "cut"))
        if self.message:
            msgs.append(self.message)
            self.message = None
        self.view.message = "; ".join(msgs) or None
        self.fmctl.touch()
        self.app.invalidate()

    def reopen(self, message=None):
        """Open again from the server (a refusal, a stale view, a new
        connection)."""
        if self.state == "closed":
            return
        self.message = message
        if self.eid:
            self.link.leave(self.eid, self)
        if self.src is not None:
            self.src.close()
        if self.view is not None:
            self.view.set_read_only(True)   # what it shows is stale until the log is in
            self.view.message = "opening again…"
        self.eid = 0
        self.log = None
        self.open()

    def on_event(self, kind, body):
        if kind == P.EDE_REOPEN:
            if self.writable and body.get("gen") == self.gen:
                return                      # our own save (another pane of ours reads)
            self.reopen(body.get("message"))
        elif kind == P.EDE_FREE and not self.writable and not self.app.readonly:
            self.reopen("the writer left: you may edit now")

    # ---- changes -------------------------------------------------------------------
    def _mark(self):
        b = self.buf
        return (b.version, b.cursor, b.anchor, b.mode, b.undo_depth, b.redo_depth, b.saved_gid)

    def changed(self):
        """Something may have changed: one flush at the start of the next
        loop pass sends everything this pass did."""
        if self.flush_posted or self.state not in ("ready", "saving"):
            return
        self.flush_posted = True
        self.app.post(self.flush)

    def after_draw(self):
        if self.state == "ready" and self.buf is not None and self._mark() != self.sent:
            self.changed()

    def flush(self):
        self.flush_posted = False
        if self.buf is None or self.state not in ("ready", "saving"):
            return
        self.sent = self._mark()
        data = self.buf.log.take()
        if not data or not self.writable:
            return
        if not self.link.ops(self.eid, self.gen, data):
            self.view.message = "a change could not be sent to the server; opening again"
            self.app.call_later(0, self.reopen, "a change could not be sent to the server")

    def key(self, key, app):
        v = self.view
        if v is None:
            return
        if (self.writable and len(self.buf.add) >= MAX_UNSAVED - (1 << 20)
                and (key in _EDITING or (len(key) == 1 and key.isprintable()))):
            v.message = ("unsaved changes reach the %d MiB limit of a file: save it (F2)"
                         % (MAX_UNSAVED >> 20))
            app.invalidate()
            return
        v.on_key(key, app)
        self.changed()

    def paste(self, text, app):
        v = self.view
        if v is None:
            return
        if self.writable and len(self.buf.add) + len(text.encode("utf-8", "replace")) > MAX_UNSAVED:
            v.message = ("the paste would take the unsaved changes past %d MiB: save first"
                         % (MAX_UNSAVED >> 20))
            return
        v.on_paste(text, app)
        self.changed()

    # ---- save, reload, close -------------------------------------------------------
    def save(self, path=None, force=False, then=None):
        """F2 (``path``: save as). The server writes from its replica."""
        if self.state != "ready":
            return
        if not self.writable:
            self.view.message = "read-only: nothing is saved from here"
            return
        self.flush()
        self.state = "saving"
        self.view.set_read_only(True)
        self.view.message = "saving…"
        body = {"force": bool(force), "pane": self.fmctl.pane}
        if path is not None:
            body["path"] = M.b2s(path)
        self.link.request(P.ED_SAVE, self.eid, body,
                          lambda ok, res: self._saved(ok, res, path, then))
        self.app.invalidate()

    def _saved(self, ok, res, path, then):
        if self.state == "closed":
            return
        self.state = "ready"
        self.view.set_read_only(not self.writable)
        if ok:
            if res.get("rebased"):
                self._rebase(res)
            self.view.message = "saved (%d bytes)" % res.get("written", 0)
            if then is not None:
                then()
        else:
            code = res.get("error")
            msg = res.get("message") or code
            if code == "changed":
                self.app.call_later(0, self._ask_changed, path, then)
            elif code == "exists" and path is not None:
                self.app.call_later(0, self._ask_exists, path, then)
            else:
                self.view.message = "save failed: %s" % msg
        self.app.invalidate()

    def _ask_changed(self, path, then):
        i = self.app.choose("%s changed on disk since it was opened" % _name(path or self.path),
                            ["Overwrite it", "Reload it (drop my changes)", "Save as...",
                             "Cancel"])
        if i == 0:
            self.save(path, force=True, then=then)
        elif i == 1:
            self.reload()
        elif i == 2:
            self.save_as(then)

    def _ask_exists(self, path, then):
        i = self.app.choose("%s exists" % _name(path), ["Overwrite it", "Cancel"])
        if i == 0:
            self.save(path, force=True, then=then)

    def save_as(self, then=None):
        if self.state != "ready" or not self.writable:
            return
        cur = M.b2s(self.path)
        if M.display_name(cur) != cur:
            cur = ""
        text = self.app.input_box("Save as", "File name:", cur)
        if not text:
            return
        p = M.s2b(text)
        if not p.startswith(b"/"):
            p = M.join(M.parent_of(self.path), p)
        self.save(posixpath.normpath(p), then=then)

    def reload(self):
        """Drop the edits: edit the file as it is on disk now."""
        if self.state != "ready" or not self.writable:
            return
        self.state = "saving"
        self.link.request(P.ED_RELOAD, self.eid, {"pane": self.fmctl.pane}, self._reloaded)

    def _reloaded(self, ok, res):
        if self.state == "closed":
            return
        self.state = "ready"
        if ok:
            self._rebase(res)
            self.view.message = "reloaded from disk"
        else:
            self.view.message = "reload failed: %s" % (res.get("message") or res.get("error"))
        self.app.invalidate()

    def _rebase(self, res):
        """After a save or a reload: the saved file is the new original
        (the server did the same); the cursor stays, undo starts here."""
        b = self.buf
        c, a, m = b.cursor, b.anchor, b.mode
        v = self.view
        top, hs = v.top, v.hscroll
        if self.src is not None:
            self.src.close()
        self.gen, self.size = res["gen"], res["size"]
        newpath = M.s2b(res["path"]) if res.get("path") else self.path
        self.src = RemoteOriginal(self.link, self.eid, self.gen, self.size)
        self.buf = EditBuffer(self.src, self.size)
        self.buf.set_cursor(min(c, self.size), min(a, self.size), m)
        self.buf.log.take()
        v.set_buffer(self.buf, title=_name(newpath))
        if top <= self.size:
            v.top = top
        v.hscroll = hs
        if newpath != self.path:
            self.path = newpath
            v.path = M.b2s(newpath)
            self.fmctl.touch()
        self.sent = self._mark()

    def request_close(self):
        """F10 / Esc: ask to save a modified file, then close."""
        if self.state in ("ready",) and self.writable and self.buf.modified:
            i = self.app.choose("Save the changes to %s?" % _name(self.path),
                                ["Save", "Don't save", "Cancel"])
            if i == 0:
                self.save(then=lambda: self.fmctl.close_editor())
                return
            if i != 1:
                return
            self.fmctl.close_editor(discard=True)
            return
        self.fmctl.close_editor()

    def finish(self, send=True, discard=False):
        """Close the editor here (and the session's part of this client)."""
        if self.state == "closed":
            return
        if send and self.eid:
            self.flush()
            self.link.request(P.ED_CLOSE, self.eid, {"discard": bool(discard),
                                                     "pane": self.fmctl.pane})
        self.state = "closed"
        if self.eid:
            self.link.leave(self.eid, self)
        if self.view is not None:
            self.view.close()
        if self.src is not None:
            self.src.close()

    # ---- tests and the driver ------------------------------------------------------
    def dump(self, text_limit=1 << 20):
        b = self.buf
        out = {"path": M.b2s(self.path), "state": self.state, "eid": self.eid, "gen": self.gen,
               "writable": self.writable, "holder": self.holder, "size": self.size}
        if b is not None:
            text = None
            if b.size <= text_limit:
                d = b.read(0, b.size)
                text = d.decode("utf-8", "surrogateescape") if d is not None else None
            out.update({"text": text, "len": b.size, "cursor": b.cursor, "anchor": b.anchor,
                        "mode": b.mode, "undo": b.undo_depth, "redo": b.redo_depth,
                        "modified": b.modified, "unsaved": len(b.add)})
        if self.view is not None:
            out["read_only"] = self.view.read_only
            out["message"] = self.view.message
        out["ops_sent"] = self.link.ops_sent
        return out


def _when(t):
    import time
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(t)))
    except (TypeError, ValueError, OverflowError):
        return "an earlier session"

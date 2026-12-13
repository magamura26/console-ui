"""Test helpers for the file-system service (F1), Linux only.

    c = FsClient(srv.socket)             # a RawClient that offers CAP_FS
    c.hello(mode="control")
    res = c.open("/tmp/x")               # FS_RESULT of LS_OPEN
    c.wait_done(res["listing"])          # FS_EVENT listing with LS_DONE
    rows = c.window(res["listing"], 0, 50)[-1]
    ok, st = c.stat("/tmp/x/a")
    size, mtime, off, data = c.read("/tmp/x/a", 0, 100)

Every request waits for its own answer (matched by ``req``); FS_EVENTs are
collected in ``listing_events`` (lid -> last event) and ``watch_events``.
"""
import os
import shutil
import tempfile

from tests import support

if support.LINUX:
    from conmux import proto


class FsClient(support.RawClient):
    def __init__(self, path, timeout=support.TIMEOUT, connect=True):
        support.RawClient.__init__(self, path, timeout, connect)
        self.fs_answers = {}            # req -> (type, decoded)
        self.listing_events = {}        # lid -> (version, total, statted, nraw, state)
        self.all_listing_events = []
        self.watch_events = []          # (wid, mask, cookie, name)
        self.caps_offered = proto.CAP_FS

    def hello(self, size=(80, 25), session=None, mode="control", readonly=False, caps=None, **info):
        d = {"client": "test-fs", "mode": mode, "readonly": readonly}
        if size is not None:
            d["size"] = list(size)
        if session is not None:
            d["session"] = session
        d.update(info)
        self.caps_offered = proto.CAP_FS if caps is None else caps
        self.send(proto.HELLO, proto.encode_hello(d, caps=self.caps_offered))
        self.wait(lambda: self.welcome is not None or self.error is not None, what="WELCOME")
        if self.error is not None:
            raise support.Refused(self.error)
        return self.welcome

    def _handle(self, mtype, payload):
        if mtype == proto.WELCOME:
            v, codec, caps, info = proto.check_welcome(mtype, payload)
            self.welcome = info
            self.welcome_caps = caps
        elif mtype == proto.FS_RESULT:
            req, ok, res = proto.decode_fs_result(payload)
            self.fs_answers[req] = (mtype, (ok, res))
        elif mtype == proto.FS_ROWS:
            d = proto.decode_fs_rows(payload)
            self.fs_answers[d[0]] = (mtype, d)
        elif mtype == proto.FS_DATA:
            req, size, mt, off, data = proto.decode_fs_data(payload)
            self.fs_answers[req] = (mtype, (size, mt, off, bytes(data)))
        elif mtype == proto.FS_EVENT:
            kind, params = proto.decode_fs_event(payload)
            if kind == proto.EV_LISTING:
                self.listing_events[params[0]] = params[1:]
                self.all_listing_events.append(params)
            else:
                self.watch_events.append(params)
        else:
            support.RawClient._handle(self, mtype, payload)

    # ---- requests ----
    def next_req(self):
        self._req += 1
        return self._req

    def ask(self, mtype, payload, req, timeout=None):
        self.send(mtype, payload)
        self.wait(lambda: req in self.fs_answers, timeout, what="answer to %s %d" % (
            proto.NAMES[mtype], req))
        return self.fs_answers.pop(req)

    def result(self, mtype, payload, req, timeout=None):
        t, d = self.ask(mtype, payload, req, timeout)
        if t != proto.FS_RESULT:
            raise AssertionError("expected FS_RESULT, got %s" % proto.NAMES[t])
        return d

    def must(self, ans):
        ok, res = ans
        if not ok:
            raise AssertionError("FS request failed: %r" % (res,))
        return res

    def open(self, path, sort=0, flags=0, mask="", check=True):
        req = self.next_req()
        ans = self.result(proto.FS_LIST, proto.encode_fs_open(req, path, sort, flags, mask), req)
        return self.must(ans) if check else ans

    def window(self, lid, first=0, count=proto.MAX_WINDOW):
        """-> (req, lid, version, total, state, first, rows) or (False, error)."""
        req = self.next_req()
        t, d = self.ask(proto.FS_LIST, proto.encode_fs_window(req, lid, first, count), req)
        if t == proto.FS_RESULT:
            return d
        return d

    def sort(self, lid, sort=0, flags=0, mask="", check=True):
        req = self.next_req()
        ans = self.result(proto.FS_LIST, proto.encode_fs_sort(req, lid, sort, flags, mask), req)
        return self.must(ans) if check else ans

    def close_listing(self, lid):
        req = self.next_req()
        return self.result(proto.FS_LIST, proto.encode_fs_close(req, lid), req)

    def wait_done(self, lid, timeout=None):
        self.wait(lambda: self.listing_events.get(lid, (0, 0, 0, 0, 0))[4] == proto.LS_DONE,
                  timeout, what="listing %d done" % lid)
        return self.listing_events[lid]

    def rows(self, lid, count=proto.MAX_WINDOW):
        """Every row of the current order (several windows)."""
        out = []
        first = 0
        while True:
            d = self.window(lid, first, count)
            rows = d[6]
            out.extend(rows)
            first += len(rows)
            if first >= d[3] or not rows:
                return out

    def stat(self, path, kind=0):
        req = self.next_req()
        return self.result(proto.FS_STAT, proto.encode_fs_stat(req, path, kind), req)

    def read(self, path, offset=0, length=proto.FS_READ_MAX):
        """-> (size, mtime_ns, offset, data) or (False, error)."""
        req = self.next_req()
        t, d = self.ask(proto.FS_READ, proto.encode_fs_read(req, path, offset, length), req)
        return d

    def write(self, path, data, flags=proto.WF_COMMIT, mode=0, size=-1, mtime_ns=-1):
        req = self.next_req()
        return self.result(proto.FS_WRITE, proto.encode_fs_write_begin(
            req, path, data, flags, mode, size, mtime_ns), req)

    def write_begin(self, path, data=b"", flags=0, mode=0, size=-1, mtime_ns=-1):
        req = self.next_req()
        return req, self.result(proto.FS_WRITE, proto.encode_fs_write_begin(
            req, path, data, flags, mode, size, mtime_ns), req)

    def write_data(self, handle, data):
        req = self.next_req()
        return self.result(proto.FS_WRITE, proto.encode_fs_write_data(req, handle, data), req)

    def write_commit(self, handle):
        req = self.next_req()
        return self.result(proto.FS_WRITE, proto.encode_fs_write_commit(req, handle), req)

    def write_abort(self, handle):
        req = self.next_req()
        return self.result(proto.FS_WRITE, proto.encode_fs_write_abort(req, handle), req)

    def watch(self, path):
        req = self.next_req()
        return self.result(proto.FS_WATCH, proto.encode_fs_watch(req, path), req)

    def unwatch(self, wid):
        req = self.next_req()
        return self.result(proto.FS_WATCH, proto.encode_fs_unwatch(req, wid), req)

    def wait_watch(self, pred, timeout=None, what="watch event"):
        self.wait(lambda: any(pred(e) for e in self.watch_events), timeout, what=what)
        return [e for e in self.watch_events if pred(e)]


def by_name(rows):
    return dict((r[0], r) for r in rows)


class Tree(object):
    """A fresh directory under /tmp for one test, removed by ``close``
    (only what the test made: the directory it created)."""

    def __init__(self, prefix="conmux-fs-"):
        self.root = tempfile.mkdtemp(prefix=prefix, dir="/tmp")
        self.broot = os.fsencode(self.root)

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def bpath(self, *parts):
        return os.path.join(self.broot, *[os.fsencode(p) for p in parts])

    def file(self, name, data=b"", mode=None):
        p = os.path.join(self.broot, os.fsencode(name))
        with open(p, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(p, mode)
        return p

    def mkdir(self, name):
        p = os.path.join(self.broot, os.fsencode(name))
        os.mkdir(p)
        return p

    def close(self):
        # give back permissions a test took away, so everything can go
        for d, dirs, files in os.walk(self.root):
            for n in dirs:
                p = os.path.join(d, n)
                if not os.path.islink(p):
                    try:
                        os.chmod(p, 0o700)
                    except OSError:
                        pass
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        shutil.rmtree(self.root, ignore_errors=True)

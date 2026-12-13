import os
import random
import re
import selectors
import socket
import subprocess
import sys
import unittest

from conmux import proto as P

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(PKG))
SPEC = os.path.join(PKG, "docs", "protocol.md")
POSIX = os.name == "posix"

_CHARS = "abcXYZ019 -_/.=~é漢😀́\t"


def rtext(rnd, n=12):
    return "".join(rnd.choice(_CHARS) for _ in range(rnd.randint(0, n)))


def rid(rnd):
    return rnd.choice([1, 2, 127, 128, 300, rnd.randint(1, P.MAX_ID), P.MAX_ID])


def ru64(rnd):
    return rnd.choice([0, 1, 127, 128, 16383, 16384, rnd.randint(0, 1 << 40), (1 << 64) - 1])


def rjson(rnd, depth=0):
    k = rnd.randint(0, 5 if depth < 2 else 3)
    if k == 0:
        return rnd.randint(-(1 << 40), 1 << 40)
    if k == 1:
        return rtext(rnd)
    if k == 2:
        return rnd.choice([True, False, None, 0.5])
    if k == 3:
        return [rjson(rnd, depth + 1) for _ in range(rnd.randint(0, 3))]
    return {rtext(rnd, 6): rjson(rnd, depth + 1) for _ in range(rnd.randint(0, 3))}


def rlayout(rnd):
    panes, wins = [], []
    for wi in range(rnd.randint(1, 3)):
        wid = wi + 1
        n = rnd.randint(1, 4)
        ids = [len(panes) + i + 1 for i in range(n)]
        for p in ids:
            panes.append({"id": p, "window": wid, "flags": rnd.randint(0, 0xFFF),
                          "title": rtext(rnd)})
        if n == 1:
            tree = {"pane": ids[0], "rect": [0, 0, 80, 24]}
        else:
            tree = {"split": rnd.choice("hv"), "rect": [0, 0, 80, 24], "ratios": [0.5] * n,
                    "children": [{"pane": p, "rect": [i, 0, 10, 24]} for i, p in enumerate(ids)]}
        wins.append({"id": wid, "index": wi, "name": rtext(rnd), "active_pane": ids[0],
                     "zoomed": rnd.choice([0, ids[-1]]), "tree": tree})
    return {"session": {"id": rid(rnd), "name": rtext(rnd)}, "size": [80, 24],
            "active_window": 1, "windows": wins, "panes": panes,
            "future_key": rjson(rnd)}


def revent(rnd):
    k = rnd.randint(0, 3)
    if k == 0:
        return rnd.choice(["UP", "CTRL_RIGHT", "ALT_x", "a", "漢", "F12", "ENTER", "CTRL_SHIFT_PGDN"])
    if k == 1:
        kind = rnd.choice(P.MOUSE_KINDS)
        btn = None if "WHEEL" in kind or kind == "MOUSE_MOVE" else rnd.randint(0, 2)
        return (kind, rnd.randint(0, 0xFFFF), rnd.randint(0, 0xFFFF), btn)
    if k == 2:
        return ("PASTE", rtext(rnd, 200))
    return rnd.choice(["FOCUS_IN", "FOCUS_OUT"])


def samples(rnd):
    """[(type, payload, expected decode)] with random field values."""
    out = []
    caps = rnd.randint(0, P.CAPS_ALL)
    info = {"client": "conmux 0.1", "mode": "attach", "session": rtext(rnd), "readonly": False,
            "size": [rnd.randint(1, 4096), rnd.randint(1, 4096)], "ext": ["overview"]}
    out.append((P.HELLO, P.encode_hello(info, caps), (1, 1, 2, caps, info)))
    wi = {"server": "conmux", "pid": rnd.randint(1, 1 << 22)}
    out.append((P.WELCOME, P.encode_welcome(1, 1, caps, wi), (1, 1, caps, wi)))
    c, r = rnd.randint(1, 4096), rnd.randint(1, 4096)
    out.append((P.RESIZE, P.encode_resize(c, r), (c, r)))
    pane, seq, ev = rid(rnd), ru64(rnd), revent(rnd)
    out.append((P.INPUT, P.encode_input(pane, seq, ev), (pane, seq, ev)))
    req = ru64(rnd)
    args = P.spawn_args(cwd="/home/u/" + rtext(rnd), environ={"LANG": "C.UTF-8", "LC_ALL": rtext(rnd),
                                                           "HOME": "/x", "DISPLAY": ":0"},
                        direction=rnd.choice("hv"))
    out.append((P.COMMAND, P.encode_command(req, "split", args), (req, "split", args)))
    a2 = {"x": rjson(rnd)}
    out.append((P.COMMAND, P.encode_command(req, "list-sessions", a2), (req, "list-sessions", a2)))
    out.append((P.COMMAND, P.encode_command(0, "kill-server"), (0, "kill-server", {})))
    first, count = ru64(rnd), rnd.randint(1, P.MAX_PAGE_LINES)
    out.append((P.SCROLLBACK_REQ, P.encode_page_req(req, pane, first, count),
                (req, pane, P.SB_PAGE, (first, count))))
    pat, fl, mh = rtext(rnd) + "x", rnd.randint(0, 7), rnd.randint(1, P.MAX_HITS)
    out.append((P.SCROLLBACK_REQ, P.encode_search_req(req, rnd.choice([0, pane]), pat, first, fl, mh), None))
    out.append((P.SCROLLBACK_REQ, P.encode_marks_req(req, pane, first, count),
                (req, pane, P.SB_MARKS, (first, count))))
    out.append((P.DETACH, P.encode_detach(), None))
    lay = rlayout(rnd)
    out.append((P.LAYOUT, P.encode_layout(lay), lay))
    frame = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 300)))
    out.append((P.PANE_ROWS, P.encode_pane_rows(pane, frame), (pane, frame)))
    t = rtext(rnd, 40)
    out.append((P.TITLE, P.encode_title(pane, t), (pane, t)))
    out.append((P.BELL, P.encode_bell(pane), pane))
    lvl, tp = rnd.randint(0, 2), rnd.choice([0, pane])
    out.append((P.TOAST, P.encode_toast(t, lvl, tp), (lvl, tp, t)))
    st = rnd.randint(-255, 255)
    out.append((P.PANE_EXIT, P.encode_pane_exit(pane, st), (pane, st)))
    old = ru64(rnd)
    out.append((P.SCROLLBACK_PAGE, P.encode_scrollback_page(req, pane, old, frame), (req, pane, old, frame)))
    sj = {"panes": rjson(rnd)}
    out.append((P.STATS, P.encode_stats(sj), sj))
    out.append((P.REPLY, P.encode_reply(req, True, sj), (req, True, sj)))
    er = {"error": "no-such-pane", "message": t}
    out.append((P.REPLY, P.encode_reply(req, False, er), (req, False, er)))
    data = frame[:200]
    out.append((P.CLIPBOARD, P.encode_clipboard(pane, "c", data), (pane, "c", data)))
    code = rnd.randint(1, 7)
    out.append((P.ERROR, P.encode_error(code, t, sj), (code, t, sj)))
    out.append((P.EXT, P.encode_ext("overview", frame), ("overview", frame)))
    out.extend(fs_samples(rnd, req, frame))
    out.extend(job_samples(rnd, req))
    return out


def job_samples(rnd, req):
    """The JOB_* messages (F2); paths in JSON are surrogate-escaped."""
    body = {"op": "copy", "sources": ["/a\udcffb", "/c"], "target": "/t",
            "options": {"limit": rnd.randint(0, 1 << 40)}}
    op = rnd.randint(0, P.JR_WATCH)
    kind = rnd.randint(0, P.JE_HOST)
    ev = {"job": "j-%d" % rnd.randint(0, 99), "bytes": ru64(rnd) >> 2}
    return [(P.JOB_REQ, P.encode_job_req(req, op, body), (req, op, body)),
            (P.JOB_RESULT, P.encode_job_result(req, True, ev), (req, True, ev)),
            (P.JOB_EVENT, P.encode_job_event(kind, ev), (kind, ev))]


def fs_samples(rnd, req, data):
    """The FS_* messages (F1) with random fields; paths are raw bytes, also
    ones that are not UTF-8."""
    out = []
    path = b"/" + bytes(rnd.choice(b"abc\xff\xfe/ .") for _ in range(rnd.randint(0, 40)))
    lid = rid(rnd)
    sort, fl, mask = rnd.randint(0, 4), rnd.randint(0, 15), rnd.choice(["", "*.py", "*.c|x*"])
    out.append((P.FS_LIST, P.encode_fs_open(req, path, sort, fl, mask),
                (req, P.LS_OPEN, (sort, fl, mask, path))))
    first, count = ru64(rnd), rnd.randint(1, P.MAX_WINDOW)
    out.append((P.FS_LIST, P.encode_fs_window(req, lid, first, count),
                (req, P.LS_WINDOW, (lid, first, count))))
    out.append((P.FS_LIST, P.encode_fs_sort(req, lid, sort, fl, mask),
                (req, P.LS_SORT, (lid, sort, fl, mask))))
    out.append((P.FS_LIST, P.encode_fs_close(req, lid), (req, P.LS_CLOSE, (lid,))))
    kind = rnd.randint(0, 2)
    out.append((P.FS_STAT, P.encode_fs_stat(req, path, kind), (req, kind, path)))
    out.append((P.FS_STAT, P.encode_fs_stat(req, b"", P.ST_MOUNTS), (req, P.ST_MOUNTS, b"")))
    off, n = rnd.randint(0, 1 << 62), ru64(rnd)
    out.append((P.FS_READ, P.encode_fs_read(req, path, off, n), (req, off, n, path)))
    wfl, mode = rnd.randint(0, 7), rnd.randint(0, 0o7777)
    size, mt = rnd.choice([-1, 0, ru64(rnd) >> 2]), rnd.choice([-1, ru64(rnd) >> 2])
    out.append((P.FS_WRITE, P.encode_fs_write_begin(req, path, data, wfl, mode, size, mt),
                (req, P.WR_BEGIN, (wfl, mode, size, mt, path, data))))
    out.append((P.FS_WRITE, P.encode_fs_write_data(req, lid, data), (req, P.WR_DATA, (lid, data))))
    out.append((P.FS_WRITE, P.encode_fs_write_commit(req, lid), (req, P.WR_COMMIT, (lid,))))
    out.append((P.FS_WRITE, P.encode_fs_write_abort(req, lid), (req, P.WR_ABORT, (lid,))))
    out.append((P.FS_WATCH, P.encode_fs_watch(req, path), (req, P.WA_ADD, path)))
    out.append((P.FS_WATCH, P.encode_fs_unwatch(req, lid), (req, P.WA_REMOVE, lid)))
    res = {"listing": lid, "path": "/a\udcffb"}
    out.append((P.FS_RESULT, P.encode_fs_result(req, True, res), (req, True, res)))
    er = {"error": "not-found", "message": "x", "errno": 2}
    out.append((P.FS_RESULT, P.encode_fs_result(req, False, er), (req, False, er)))
    rows = [(path[1:][:rnd.randint(0, 300)], rnd.randint(0, 7), rnd.randint(0, 0x1F),
             rnd.randint(0, 0xFFFFFFFF), rnd.randint(-1, 1 << 40), rnd.randint(0, 1 << 62))
            for _ in range(rnd.randint(0, 5))]
    st = rnd.randint(0, 1)
    out.append((P.FS_ROWS, P.encode_fs_rows(req, lid, 3, 99, st, first, rows),
                (req, lid, 3, 99, st, first, rows)))
    out.append((P.FS_DATA, P.encode_fs_data(req, 123, mt, off, data), (req, 123, mt, off, data)))
    ev = (lid, 2, 10, 5, 12, st)
    out.append((P.FS_EVENT, P.encode_fs_listing_event(*ev), (P.EV_LISTING, ev)))
    wm = rnd.randint(1, 0x3FF)
    out.append((P.FS_EVENT, P.encode_fs_watch_event(lid, wm, 7, path[1:]),
                (P.EV_WATCH, (lid, wm, 7, path[1:]))))
    # F5.1: archives (a chain of the archive file and nested members)
    chain = (path,) + tuple(b"m\xff%d/in.zip" % k for k in range(rnd.randint(0, 2)))
    inner = bytes(rnd.choice(b"ab/\xfe.") for _ in range(rnd.randint(0, 20)))
    out.append((P.FS_ARC, P.encode_fs_arc_open(req, chain, inner, sort, fl, mask),
                (req, P.AR_OPEN, (sort, fl, mask, chain, inner))))
    out.append((P.FS_ARC, P.encode_fs_arc_read(req, chain, inner + b"x", off, n),
                (req, P.AR_READ, (off, n, chain, inner + b"x"))))
    out.append((P.FS_ARC, P.encode_fs_arc_stat(req, chain, inner), (req, P.AR_STAT, (chain, inner))))
    # F3: listing queries, mkdir, the file-manager model
    name = b"n\xff" + bytes(rnd.choice(b"abc .\xfe") for _ in range(rnd.randint(0, 20)))
    out.append((P.FS_LIST, P.encode_fs_find(req, lid, name), (req, P.LS_FIND, (lid, name))))
    start, back = ru64(rnd), rnd.choice([False, True])
    pre = rtext(rnd) + "q"
    out.append((P.FS_LIST, P.encode_fs_prefix(req, lid, start, pre, back),
                (req, P.LS_PREFIX, (lid, start, int(back), pre))))
    nfl = rnd.randint(0, 1)
    out.append((P.FS_LIST, P.encode_fs_names(req, lid, mask, nfl), (req, P.LS_NAMES, (lid, nfl, mask))))
    out.append((P.FS_WRITE, P.encode_fs_mkdir(req, path, mode), (req, P.WR_MKDIR, (mode, path))))
    pane, op = rid(rnd), rnd.randint(0, 3)
    body = {"sides": {"0": {"path": "/a\udcff", "sel_add": {"x": 3}}}, "z": rjson(rnd)}
    out.append((P.FM, P.encode_fm(req, pane, op, body), (req, pane, op, body)))
    out.append((P.FM, P.encode_fm(0, pane, P.FM_GET), (0, pane, P.FM_GET, {})))
    rev, kind, origin = ru64(rnd), rnd.randint(0, 2), rnd.choice([0, rid(rnd)])
    out.append((P.FM_STATE, P.encode_fm_state(req, pane, rev, kind, origin, body),
                (req, pane, rev, kind, origin, body)))
    # F4.2: editor sessions
    eid, gen = rid(rnd), ru64(rnd)
    ob = {"path": "/a\udcffb", "pane": pane, "answer": rnd.choice([None, "recover"])}
    out.append((P.EDIT, P.encode_edit(req, P.ED_OPEN, 0, ob), (req, P.ED_OPEN, 0, ob)))
    for op in (P.ED_SAVE, P.ED_CLOSE, P.ED_RELOAD):
        out.append((P.EDIT, P.encode_edit(req, op, eid, {"force": True}),
                    (req, op, eid, {"force": True})))
    n = rnd.randint(1, P.EDIT_READ_MAX)
    out.append((P.EDIT, P.encode_edit_read(eid, gen, off, n), (0, P.ED_READ, eid, (gen, off, n))))
    recs = data or b"\x01\x03"
    out.append((P.EDIT_OPS, P.encode_edit_ops(eid, gen, recs), (eid, gen, recs)))
    out.append((P.EDIT_RESULT, P.encode_edit_result(req, True, ob), (req, True, ob)))
    dk = rnd.randint(0, 2)
    out.append((P.EDIT_DATA, P.encode_edit_data(eid, gen, dk, off, data), (eid, gen, dk, off, data)))
    ek = rnd.randint(0, 1)
    out.append((P.EDIT_EVENT, P.encode_edit_event(eid, ek, {"message": "x"}),
                (eid, ek, {"message": "x"})))
    return out


def norm(v):
    if isinstance(v, memoryview):
        return bytes(v)
    if isinstance(v, tuple):
        return tuple(norm(x) for x in v)
    return v


class TestRoundTrip(unittest.TestCase):
    def test_every_message_randomised(self):
        rnd = random.Random(1)
        seen = set()
        for _ in range(300):
            for mtype, payload, want in samples(rnd):
                seen.add(mtype)
                got = norm(P.decode(mtype, payload))
                if want is not None:
                    self.assertEqual(got, want, P.NAMES[mtype])
                # bytearray and memoryview payloads decode the same
                self.assertEqual(norm(P.decode(mtype, bytearray(payload))), got)
                self.assertEqual(norm(P.decode(mtype, memoryview(payload))), got)
        self.assertEqual(seen, set(P.NAMES))

    def test_search_fields(self):
        b = P.encode_search_req(9, 0, "err(or)?", 12345, P.SB_REGEX | P.SB_BACKWARD, 50)
        self.assertEqual(P.decode_scrollback_req(b), (9, 0, P.SB_SEARCH, (12345, 5, 50, "err(or)?")))

    def test_input_sizes(self):
        self.assertEqual(P.encode_input(3, 17, "a"), b"\x03\x11\x00a")
        self.assertEqual(P.encode_input(3, 17, ("MOUSE_WHEEL_UP", 5, 6, None)), b"\x03\x11\x01\x03\x05\x06\xff")
        self.assertEqual(P.encode_input(3, 1, "FOCUS_IN"), b"\x03\x01\x03\x01")

    def test_surrogate_paths_survive_json(self):
        cwd = "/tmp/\udcff\udcfe"
        args = P.spawn_args(cwd=cwd, environ={})
        self.assertEqual(P.decode_command(P.encode_command(1, "new", args))[2]["cwd"], cwd)

    def test_client_env(self):
        env = {"LANG": "C", "LC_CTYPE": "x", "HOME": "/h", "SSH_AUTH_SOCK": "/s", "PATH": "/bin",
               "LC_BAD": "a\0b"}
        self.assertEqual(P.client_env(env), ["LANG=C", "LC_CTYPE=x", "SSH_AUTH_SOCK=/s"])

    def test_pane_rows_carries_a_cellcodec_frame(self):
        try:
            from console_ui import cellcodec
        except ImportError:  # pragma: no cover
            self.skipTest("console_ui not importable")
        row = [list("hello") + [" "] * 5, cellcodec.array("I", [0] * 10), 1]
        frame = cellcodec.encode_frame([(0, row)], epoch=1, gen=1, full=True, size=(10, 1),
                                       cursor=(5, 0, True, 0), ack=42)
        prefix, f = P.pane_rows_parts(7, frame)
        self.assertIs(f, frame)
        pane, mv = P.decode_pane_rows(prefix + frame)
        m = cellcodec.decode(mv)
        self.assertEqual((pane, m.ack, "".join(m.rows[0][0]).rstrip()), (7, 42, "hello"))

    def test_encoders_reject_bad_arguments(self):
        bad = [
            lambda: P.encode_input(0, 1, "a"),
            lambda: P.encode_input(1, -1, "a"),
            lambda: P.encode_input(1, 1, ""),
            lambda: P.encode_input(1, 1, "x" * 65),
            lambda: P.encode_input(1, 1, ("MOUSE_DOWN", -1, 0, 0)),
            lambda: P.encode_input(1, 1, ("MOUSE_NOPE", 1, 0, 0)),
            lambda: P.encode_input(1, 1, 42),
            lambda: P.encode_resize(0, 5),
            lambda: P.encode_command(1, "Bad Name"),
            lambda: P.encode_command(1, "split", {"cwd": "relative", "env": []}),
            lambda: P.encode_command(1, "new", {"cwd": "/", "env": ["NOEQUALS"]}),
            lambda: P.encode_page_req(1, 1, 0, 0),
            lambda: P.encode_page_req(1, 1, 0, P.MAX_PAGE_LINES + 1),
            lambda: P.encode_search_req(1, 1, "", 0),
            lambda: P.encode_layout({"session": {}}),
            lambda: P.encode_pane_rows(1, b""),
            lambda: P.encode_reply(1, False, {"x": 1}),
            lambda: P.encode_clipboard(1, "c", b"x" * (P.MAX_CLIPBOARD + 1)),
            lambda: P.encode_ext("Bad!"),
            lambda: P.encode_stats({"x": float("nan")}),
            lambda: P.pack(P.STATS, b"x" * (P.MAX_PAYLOAD + 1)),
        ]
        for i, f in enumerate(bad):
            with self.subTest(i=i):
                self.assertRaises(P.ProtocolError, f)

    def test_layout_validation(self):
        lay = rlayout(random.Random(3))
        lay["windows"][0]["tree"] = {"pane": 999, "rect": [0, 0, 1, 1]}
        self.assertRaises(P.ProtocolError, P.encode_layout, lay)
        deep = {"pane": 1, "rect": [0, 0, 1, 1]}
        for _ in range(40):
            deep = {"split": "h", "rect": [0, 0, 1, 1], "children": [deep, deep]}
        lay = rlayout(random.Random(3))
        lay["windows"][0]["tree"] = deep
        self.assertRaises(P.ProtocolError, P.encode_layout, lay)


class TestHandshake(unittest.TestCase):
    def test_accept(self):
        hello = P.encode_hello({"mode": "control"}, P.CAP_STATS | 0x400)
        v, codec, caps, info = P.accept_hello(hello)
        self.assertEqual((v, codec, caps, info["mode"]), (1, 1, P.CAP_STATS, "control"))
        w = P.encode_welcome(v, codec, caps, {"server": "x"})
        self.assertEqual(P.check_welcome(P.WELCOME, w)[:3], (1, 1, P.CAP_STATS))

    def test_future_client_falls_back(self):
        v = P.accept_hello(P.encode_hello(vmin=1, vmax=9))[0]
        self.assertEqual(v, 1)

    def test_version_mismatch_refused_cleanly(self):
        with self.assertRaises(P.Refused) as cm:
            P.accept_hello(P.encode_hello(vmin=2, vmax=3))
        e = cm.exception
        self.assertEqual(e.code, P.E_VERSION)
        self.assertIn("client speaks 2-3", e.message)
        self.assertIn("server speaks 1-1", e.message)
        # the client reads the refusal whatever version it speaks
        with self.assertRaises(P.Refused) as cm2:
            P.check_welcome(P.ERROR, e.payload(), vmin=2, vmax=3)
        self.assertEqual((cm2.exception.code, cm2.exception.message), (P.E_VERSION, e.message))
        self.assertEqual(cm2.exception.details, {"client": [2, 3], "server": [1, 1]})

    def test_client_refuses_unknown_server_version(self):
        with self.assertRaises(P.Refused) as cm:
            P.check_welcome(P.WELCOME, P.encode_welcome(5))
        self.assertEqual(cm.exception.code, P.E_VERSION)
        self.assertRaises(P.ProtocolError, P.check_welcome, P.LAYOUT, b"{}")

    def test_codec_and_garbage(self):
        with self.assertRaises(P.Refused) as cm:
            P.accept_hello(P.encode_hello(codecs=1 << 5))
        self.assertEqual(cm.exception.code, P.E_CODEC)
        for junk in (b"GET / HTTP/1.1", b"", P.encode_hello({"mode": "spy"}),
                     P.encode_hello({"size": [0, 1]}), P.encode_hello({"readonly": 1})):
            with self.subTest(junk=junk):
                with self.assertRaises(P.Refused) as cm:
                    P.accept_hello(junk)
                self.assertEqual(cm.exception.code, P.E_PROTOCOL)


def stream_of(rnd, n=40):
    msgs = []
    for _ in range(n):
        mtype, payload, _ = rnd.choice(samples(rnd))
        msgs.append((mtype, payload))
    return msgs, b"".join(P.pack(t, p) for t, p in msgs)


class FakeSource:
    """recv_into that hands out the stream in the given chunk sizes, then
    EAGAIN until more is released."""

    def __init__(self, data, sizes):
        self.data = data
        self.pos = 0
        self.sizes = list(sizes)
        self.allowed = 0

    def release(self):
        if self.sizes:
            self.allowed += self.sizes.pop(0)
            return True
        return False

    def recv_into(self, buf):
        avail = min(min(self.allowed, len(self.data)) - self.pos, len(buf))
        if avail <= 0:
            if self.pos >= len(self.data):
                return 0
            raise BlockingIOError
        buf[:avail] = self.data[self.pos:self.pos + avail]
        self.pos += avail
        return avail


def collect(reader, src):
    got = []
    while True:
        for t, p in reader.read():
            got.append((t, bytes(p)))
        if reader.eof:
            return got
        if not src.release() and src.pos >= len(src.data):
            src.allowed = len(src.data)


class TestReader(unittest.TestCase):
    def test_split_at_every_byte_boundary(self):
        rnd = random.Random(5)
        msgs, data = stream_of(rnd, 12)
        for k in range(len(data) + 1):
            src = FakeSource(data, [k, len(data) - k])
            got = collect(P.Reader(src, size=64), src)
            self.assertEqual(got, msgs, "split at %d" % k)

    def test_one_byte_at_a_time_and_random_chunks(self):
        rnd = random.Random(6)
        msgs, data = stream_of(rnd, 60)
        src = FakeSource(data, [1] * len(data))
        self.assertEqual(collect(P.Reader(src, size=64), src), msgs)
        for seed in range(20):
            r2 = random.Random(seed)
            sizes, left = [], len(data)
            while left > 0:
                s = min(left, r2.choice([1, 2, 3, 5, 7, 100, 1000, 70000]))
                sizes.append(s)
                left -= s
            src = FakeSource(data, sizes)
            self.assertEqual(collect(P.Reader(src, size=r2.choice([64, 4096])), src), msgs)

    def test_feed_every_boundary(self):
        rnd = random.Random(7)
        msgs, data = stream_of(rnd, 8)
        for k in range(len(data) + 1):
            r = P.Reader()
            got = []
            for part in (data[:k], data[k:]):
                r.feed(part)
                got.extend((t, bytes(p)) for t, p in r.messages())
            self.assertEqual(got, msgs)
            self.assertEqual(r.buffered, 0)

    def test_big_frame_grows_then_shrinks(self):
        big = os.urandom(3 << 20)
        data = P.pack(P.PANE_ROWS, P.encode_pane_rows(1, big)) + P.pack(P.BELL, P.encode_bell(2))
        src = FakeSource(data, [65536] * (len(data) // 65536 + 1))
        r = P.Reader(src, size=4096)
        got = collect(r, src)
        self.assertEqual(P.decode_pane_rows(got[0][1])[1].tobytes(), big)
        self.assertEqual(got[1], (P.BELL, b"\x02"))
        self.assertLessEqual(len(r._buf), 4096 * 2)  # shrank once empty

    def test_held_payload_survives_growth(self):
        r = P.Reader(size=64)
        r.feed(P.pack(P.BELL, b"\x05"))
        (t, p), = list(r.messages())
        r.feed(P.pack(P.STATS, b"{}" + b" " * 5000))  # forces a new buffer
        self.assertEqual(bytes(p), b"\x05")
        self.assertEqual(len(list(r.messages())), 1)

    def test_oversize_length_before_allocation(self):
        r = P.Reader(size=64)
        r.feed(P.HEADER.pack(P.MAX_PAYLOAD + 1, P.STATS))
        with self.assertRaises(P.ProtocolError):
            list(r.messages())
        self.assertEqual(len(r._buf), 64)
        r = P.Reader(size=64)
        r.feed(P.HEADER.pack(0xFFFFFFFF, P.STATS))
        with self.assertRaises(P.ProtocolError):
            r.feed(b"x")  # needs room for the frame: refused, not allocated
        self.assertEqual(len(r._buf), 64)
        src = FakeSource(P.HEADER.pack(P.MAX_PAYLOAD + 1, P.STATS), [5])
        r = P.Reader(src, size=64)
        src.release()
        with self.assertRaises(P.ProtocolError):
            list(r.read())
        # exactly the limit is fine (header only, no allocation yet)
        r = P.Reader(size=64)
        r.feed(P.HEADER.pack(P.MAX_PAYLOAD, P.STATS))
        self.assertEqual(list(r.messages()), [])

    def test_unknown_and_wrong_direction(self):
        r = P.Reader(accept=P.CLIENT_TYPES)
        r.feed(P.pack(0x20, b"abc"))
        with self.assertRaises(P.UnknownMessage) as cm:
            list(r.messages())
        self.assertEqual((cm.exception.msg_type, cm.exception.known), (0x20, False))
        self.assertIsInstance(cm.exception, P.ProtocolError)
        r = P.Reader(accept=P.CLIENT_TYPES)
        r.feed(P.pack(P.LAYOUT, b"{}"))
        with self.assertRaises(P.UnknownMessage) as cm:
            list(r.messages())
        self.assertTrue(cm.exception.known)
        self.assertRaises(P.UnknownMessage, P.decode, 0x99, b"")
        r = P.Reader()  # accept=None: any catalogued type
        r.feed(P.pack(0x99))
        self.assertRaises(P.UnknownMessage, list, r.messages())

    def test_eof_inside_frame(self):
        data = P.pack(P.BELL, b"\x01") + P.pack(P.TITLE, b"\x01abc")[:-1]
        src = FakeSource(data, [len(data)])
        src.release()
        r = P.Reader(src)
        got = []
        with self.assertRaises(P.ProtocolError):
            for t, p in r.read():
                got.append(t)
            for t, p in r.read():
                got.append(t)
        self.assertEqual(got, [P.BELL])

    def test_clean_eof(self):
        src = FakeSource(b"", [])
        r = P.Reader(src)
        self.assertEqual(list(r.read()), [])
        self.assertTrue(r.eof)

    def test_unparsed_handover(self):
        msgs, data = stream_of(random.Random(8), 5)
        r = P.Reader()
        r.feed(data[:len(data) // 2])
        first = [(t, bytes(p)) for t, p in r.messages()]
        r2 = P.Reader()
        r2.feed(r.unparsed() + data[len(data) // 2:])
        self.assertEqual(first + [(t, bytes(p)) for t, p in r2.messages()], msgs)


class FakeSink:
    """sendmsg that takes at most ``n`` bytes per call (0: EAGAIN)."""

    def __init__(self, plan):
        self.plan = list(plan)
        self.out = bytearray()
        self.calls = 0

    def sendmsg(self, bufs):
        self.calls += 1
        n = self.plan.pop(0) if self.plan else 1 << 30
        if n == 0:
            raise BlockingIOError
        data = b"".join(bytes(b) for b in bufs)
        n = min(n, len(data))
        self.out += data[:n]
        return n


class TestWriter(unittest.TestCase):
    def test_whole_send(self):
        s = FakeSink([])
        w = P.Writer(s)
        self.assertTrue(w.send(P.BELL, b"\x01"))
        self.assertFalse(w.pending)
        self.assertEqual(bytes(s.out), P.pack(P.BELL, b"\x01"))

    def test_partial_sends_keep_order_and_bytes(self):
        rnd = random.Random(9)
        msgs, data = stream_of(rnd, 30)
        for seed in range(30):
            r2 = random.Random(seed)
            s = FakeSink([r2.choice([0, 1, 3, 7, 50, 999]) for _ in range(4000)])
            w = P.Writer(s)
            for t, p in msgs:
                if r2.random() < 0.5 and t == P.PANE_ROWS:
                    w.send(t, *P.pane_rows_parts(*P.decode_pane_rows(p)))
                else:
                    w.send(t, p)
                if r2.random() < 0.3:
                    w.flush()
            while w.pending:
                w.flush()
            self.assertEqual(bytes(s.out), data)
            self.assertEqual(w.queued, 0)

    def test_pending_flag_and_queued(self):
        s = FakeSink([0, 0, 2])
        w = P.Writer(s)
        self.assertFalse(w.send(P.TITLE, b"\x01hello"))
        self.assertTrue(w.pending)
        self.assertEqual(w.queued, 11)
        self.assertFalse(w.send(P.BELL, b"\x01"))  # queued behind, no syscall
        self.assertEqual(s.calls, 1)
        self.assertFalse(w.flush())  # EAGAIN
        self.assertFalse(w.flush())  # 2 bytes
        self.assertEqual(w.queued, 15)
        self.assertTrue(w.flush())
        self.assertEqual(bytes(s.out), P.pack(P.TITLE, b"\x01hello") + P.pack(P.BELL, b"\x01"))

    def test_mutable_parts_are_copied_when_queued(self):
        s = FakeSink([3])
        w = P.Writer(s)
        buf = bytearray(b"\x01abcdef")
        w.send(P.TITLE, buf)
        buf[:] = b"\x01zzzzzz"
        while w.pending:
            w.flush()
        self.assertEqual(bytes(s.out), P.pack(P.TITLE, b"\x01abcdef"))

    def test_oversize_refused(self):
        w = P.Writer(FakeSink([]))
        self.assertRaises(P.ProtocolError, w.send, P.STATS, b"x" * P.MAX_PAYLOAD, b"y")


@unittest.skipUnless(hasattr(socket, "socketpair"), "no socketpair")
class TestSockets(unittest.TestCase):
    def test_nonblocking_socketpair_with_selector(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.setblocking(False)
        b.setblocking(False)
        try:
            a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
            b.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
        except OSError:
            pass
        rnd = random.Random(10)
        msgs, _ = stream_of(rnd, 200)
        msgs.append((P.PANE_ROWS, P.encode_pane_rows(1, os.urandom(1 << 20))))
        msgs.append((P.BELL, P.encode_bell(1)))
        w = P.Writer(a)
        r = P.Reader(b, size=1024)
        sel = selectors.DefaultSelector()
        self.addCleanup(sel.close)
        sel.register(b, selectors.EVENT_READ, "r")
        sel.register(a, selectors.EVENT_WRITE, "w")
        todo = list(msgs)
        got = []
        partial = False
        while len(got) < len(msgs):
            while todo and not w.pending:
                t, p = todo.pop(0)
                if not w.send(t, p):
                    partial = True
            for key, _ in sel.select(5):
                if key.data == "w" and w.pending:
                    w.flush()
                elif key.data == "r":
                    got.extend((t, bytes(p)) for t, p in r.read())
        self.assertEqual(got, [(t, bytes(p)) for t, p in msgs])
        if POSIX:  # Windows loopback TCP may buffer the whole megabyte
            self.assertTrue(partial, "the 1 MiB frame should not fit the socket buffer")
        sel.unregister(a)
        a.close()
        for _ in sel.select(5):
            list(r.read())
        self.assertTrue(r.eof)

    @unittest.skipUnless(POSIX, "pipes with readv/writev: POSIX")
    def test_pipe_fds(self):
        rfd, wfd = os.pipe()
        self.addCleanup(os.close, rfd)
        os.set_blocking(rfd, False)
        w = P.Writer(wfd)
        msgs, _ = stream_of(random.Random(11), 20)
        for t, p in msgs:
            self.assertTrue(w.send(t, p))
        os.close(wfd)
        r = P.Reader(rfd)
        got = []
        while not r.eof:
            got.extend((t, bytes(p)) for t, p in r.read())
        self.assertEqual(got, msgs)


class TestFuzz(unittest.TestCase):
    def check(self, mtype, data):
        try:
            P.decode(mtype, data)
        except P.ProtocolError:
            pass
        except Exception as e:  # pragma: no cover - this is the failure
            self.fail("%s raised %r on %r" % (P.NAMES[mtype], e, bytes(data)[:80]))

    def test_random_bytes(self):
        rnd = random.Random(12)
        for mtype in P.DECODERS:
            for _ in range(1500):
                n = rnd.choice([0, 1, 2, 3, 5, 8, 13, 40, 300])
                self.check(mtype, bytes(rnd.getrandbits(8) for _ in range(n)))
            for prefix in (P.MAGIC, b"{", b"[", b"\x01\x01\x00", b"\x01\x01\x01"):
                for _ in range(300):
                    tail = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(0, 30)))
                    self.check(mtype, prefix + tail)

    def test_mutated_valid_payloads(self):
        rnd = random.Random(13)
        for _ in range(40):
            for mtype, payload, _ in samples(rnd):
                for _ in range(15):
                    b = bytearray(payload)
                    op = rnd.randint(0, 3)
                    if op == 0 and b:
                        b[rnd.randrange(len(b))] ^= 1 << rnd.randrange(8)
                    elif op == 1:
                        del b[rnd.randint(0, len(b)):]
                    elif op == 2:
                        b.insert(rnd.randint(0, len(b)), rnd.getrandbits(8))
                    else:
                        b += bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 4)))
                    for t in P.DECODERS:  # also every other decoder
                        self.check(t, bytes(b))

    def test_hostile_json(self):
        for blob in (b"[" * 100000, b"{\"a\":" * 50000, b"1" * 10000, b"NaN", b"\xff",
                     b"{\"session\": {\"id\": 1e400}}", b"\"str\"", b"[]"):
            for t in (P.LAYOUT, P.STATS, P.HELLO, P.COMMAND):
                self.check(t, blob)
                self.check(t, P.MAGIC + b"\x01\x00\x01\x00\x02\x00" + blob)
                self.check(t, b"\x01\x05split" + blob)

    def test_reader_random_streams(self):
        rnd = random.Random(14)
        for _ in range(3000):
            data = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(0, 64)))
            r = P.Reader(accept=rnd.choice([None, P.CLIENT_TYPES, P.SERVER_TYPES]), size=64)
            try:
                r.feed(data)
                for t, p in r.messages():
                    self.check(t, p)
            except P.ProtocolError:
                pass


class TestSpecAndImports(unittest.TestCase):
    def test_every_message_type_in_spec(self):
        with open(SPEC, encoding="utf-8") as f:
            text = f.read()
        for code, name in P.NAMES.items():
            with self.subTest(name=name):
                self.assertRegex(text, r"\b%s\b" % name)
                self.assertIn("0x%02x" % code, text.lower())
        for name in dir(P):
            if re.match(r"\A(E|CAP|PF|SB|IN)_[A-Z_]+\Z", name):
                self.assertIn(name, text)

    def test_names_unique_and_directions(self):
        self.assertEqual(len(set(P.NAMES.values())), len(P.NAMES))
        self.assertEqual(P.CLIENT_TYPES | P.SERVER_TYPES, set(P.NAMES))
        self.assertEqual(P.CLIENT_TYPES & P.SERVER_TYPES, {P.ERROR, P.EXT})
        for t in P.NAMES:
            self.assertEqual(getattr(P, P.NAMES[t]), t)

    def test_standard_library_only(self):
        code = ("import sys\nimport conmux.proto\n"
                "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
                "sys.exit(1 if bad else 0)\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([ROOT, PKG])
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_sleep(self):
        with open(P.__file__, encoding="utf-8") as f:
            self.assertNotIn("sleep", f.read())


if __name__ == "__main__":
    unittest.main()

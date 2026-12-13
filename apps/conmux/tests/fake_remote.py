"""A stand-in remote file-system server for the tests of F7.8 (run by the ssh
stand-in as ``STANDIN_FAKE="from tests.fake_remote import main; main()"``).

It speaks just enough of the protocol over standard input and output (HELLO,
FS_STAT, FS_LIST, FS_READ, FS_WATCH, JOB_REQ) to play a host whose answers
cannot be trusted. ``FAKE_MODE``:

    hostile    ``/`` holds ``h``; ``/h`` lists names that are not one component of a
               path (``../escape``, ``/abs``, ``a/b``, ``.``, ``..``, a name of 65 535
               bytes, one with a newline and one with an escape sequence) next to
               ``ok.txt``; ``/h/ok.txt`` has 10 bytes. The directory ``/h/sub`` holds
               ``in.txt``. ``/h/link-up`` is a link to ``../../etc/passwd``; ``/h/link-ok`` one
               to ``ok.txt``.
    liar       ``/`` holds ``h`` with the file ``f`` that says it is 100 bytes, but every
               read answers with 7 bytes (and another file whose size changes between
               the listing and the read)
    nocaps     answers HELLO with no capabilities at all
"""
import os

from conmux import proto as P

LONG = b"L" * 65535


def send(mtype, payload):
    data = P.pack(mtype, payload)
    mv = memoryview(data)
    while mv:
        n = os.write(1, mv)
        mv = mv[n:]


def rows_for(path, mode):
    """``[(name, type, flags, mode, size, mtime_ns)]`` of a folder, or None."""
    d, f, ln = P.T_DIR, P.T_FILE, P.T_LINK
    if path == b"/":
        return [(b"h", d, 0, 0o755, 0, 0)]
    if mode == "liar" and path == b"/h":
        return [(b"f", f, 0, 0o644, 100, 0), (b"g", f, 0, 0o644, 50, 0)]
    if mode == "hostile" and path == b"/h":
        return [(b"../escape", f, 0, 0o644, 4, 0), (b"/abs", f, 0, 0o644, 4, 0),
                (b"a/b", f, 0, 0o644, 4, 0), (b".", d, 0, 0o755, 0, 0), (b"..", d, 0, 0o755, 0, 0),
                (LONG, f, 0, 0o644, 4, 0), (b"nl\nname", f, 0, 0o644, 4, 0),
                (b"esc\x1b[31mred", f, 0, 0o644, 4, 0), (b"ok.txt", f, 0, 0o644, 10, 0),
                (b"sub", d, 0, 0o755, 0, 0), (b"link-up", ln, 0, 0o777, 0, 0),
                (b"link-ok", ln, 0, 0o777, 0, 0)]
    if mode == "hostile" and path == b"/h/sub":
        return [(b"in.txt", f, 0, 0o644, 3, 0)]
    return None


def stat_of(path, mode):
    base = {"mode": 0o644, "uid": 0, "gid": 0, "mtime_ns": 0, "atime_ns": 0, "ctime_ns": 0,
            "nlink": 1, "ino": 1, "dev": 1}
    if path in (b"/", b"/h", b"/h/sub"):
        return dict(base, type="dir", mode=0o755, size=0)
    if path.endswith(b"/ok.txt"):
        return dict(base, type="file", size=10)
    if path.endswith(b"/in.txt"):
        return dict(base, type="file", size=3)
    if path in (b"/h/nl\nname", b"/h/esc\x1b[31mred"):
        return dict(base, type="file", size=4)
    if path == b"/h/link-up":
        return dict(base, type="link", target="../../etc/passwd", target_type="file")
    if path == b"/h/link-ok":
        return dict(base, type="link", target="ok.txt", target_type="file")
    if path == b"/h/f":
        return dict(base, type="file", size=100)
    if path == b"/h/g":
        return dict(base, type="file", size=50)
    return None


def main():
    mode = os.environ.get("FAKE_MODE", "hostile")
    r = P.Reader(0, accept=P.CLIENT_TYPES)
    listings = {}
    while True:
        for mtype, payload in r.read():
            if mtype == P.HELLO:
                version, codec, caps, info = P.accept_hello(bytes(payload))
                if mode == "nocaps":
                    caps = 0
                send(P.WELCOME, P.encode_welcome(version, codec, caps & (P.CAP_FS | P.CAP_JOBS), {
                    "server": "conmux fake", "pid": os.getpid(), "client_id": 1, "session": None,
                    "ext": [], "home": "/"}))
            elif mtype == P.FS_STAT:
                req, kind, path = P.decode_fs_stat(payload)
                st = stat_of(path, mode)
                if kind == P.ST_MOUNTS:
                    send(P.FS_RESULT, P.encode_fs_result(req, True, {"mounts": []}))
                elif st is None:
                    send(P.FS_RESULT, P.encode_fs_result(req, False, {"error": "not-found",
                                                                      "message": "No such file"}))
                else:
                    if kind == P.ST_STAT and st["type"] == "link":
                        st = dict(stat_of(b"/h/ok.txt", mode), type="file")
                    send(P.FS_RESULT, P.encode_fs_result(req, True, st))
            elif mtype == P.FS_LIST:
                req, op, params = P.decode_fs_list(payload)
                if op == P.LS_OPEN:
                    path = params[3]
                    rows = rows_for(path.rstrip(b"/") or b"/", mode)
                    if rows is None:
                        send(P.FS_RESULT, P.encode_fs_result(req, False, {"error": "not-found",
                                                                          "message": "No such file"}))
                        continue
                    lid = len(listings) + 1
                    listings[lid] = rows
                    send(P.FS_RESULT, P.encode_fs_result(req, True, {
                        "listing": lid, "version": 1, "total": len(rows), "nraw": len(rows),
                        "statted": len(rows), "state": P.LS_DONE}))
                elif op == P.LS_WINDOW:
                    lid, first, count = params
                    rows = listings.get(lid, [])
                    send(P.FS_ROWS, P.encode_fs_rows(req, lid, 1, len(rows), P.LS_DONE, first,
                                                     rows[first:first + count]))
                else:
                    send(P.FS_RESULT, P.encode_fs_result(req, True, {}))
            elif mtype == P.FS_READ:
                req, off, length, path = P.decode_fs_read(payload)
                st = stat_of(path, mode)
                if st is None or st["type"] != "file":
                    send(P.FS_RESULT, P.encode_fs_result(req, False, {"error": "not-found",
                                                                      "message": "No such file"}))
                    continue
                if mode == "liar" and path == b"/h/f":
                    send(P.FS_DATA, P.encode_fs_data(req, 100, 0, off, b"short!!"))
                elif mode == "liar" and path == b"/h/g":
                    send(P.FS_DATA, P.encode_fs_data(req, 51, 0, off, b"x" * min(length, 51)))
                else:
                    data = (b"0123456789" * 10)[:st["size"]][off:off + length]
                    send(P.FS_DATA, P.encode_fs_data(req, st["size"], 0, off, data))
            elif mtype == P.FS_WATCH:
                req = P.decode_fs_watch(payload)[0]
                send(P.FS_RESULT, P.encode_fs_result(req, True, {"watch": 1, "mode": 0}))
            elif mtype == P.JOB_REQ:
                req, op, body = P.decode_job_req(payload)
                send(P.JOB_RESULT, P.encode_job_result(req, False, {"error": "no-host",
                                                                    "message": "no job host here"}))
            elif mtype in (P.DETACH, P.ERROR):
                return
        if r.eof:
            return


if __name__ == "__main__":
    main()

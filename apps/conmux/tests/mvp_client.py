"""A headless conmux client in its own process, for test_mvp (X5.1) and the
benchmarks in apps/conmux/bench.

It runs ``conmux`` through its real command line entry point
(``conmux.cli.main``: argument parsing, the nested guard, ``conmux.client``
with its connect, server start and handshake, then ``ClientApp.run_client``
and the App's own loop). The one change: the client app draws to a
``PipeTransport`` of the given size instead of a terminal. Keys go into that
transport's input queue, as a terminal's would; JSON lines on stdin drive
it, answers are JSON lines on stdout.

    python3 mvp_client.py COLS ROWS new -L NAME
    python3 mvp_client.py COLS ROWS attach -L NAME [-t SESSION] [-r]

The first line out is ``{"started": pid}``; the last ``{"exit": status,
"message": text}``. Ops (one JSON object per line, ``op`` names it):

    keys        {"keys": [...]}          into the terminal input queue
    select      {"pane": p}              make p the active pane
    dump        {}                       layout, and every pane's mirror cell for cell
    wait_text   {"pane", "needle"}       until the needle is on the pane's mirror
    wait_panes  {"count"}                until the window has count panes, all with a keyframe
    wait_size   {"size": [c, r]}         until LAYOUT says the pane area is c x r
    wait_frame  {}                       until the next PANE_ROWS arrives
    stats       {}                       key latency samples (the client's ack ring)
    fm          {}                       file-manager panes (F3): model, panels, FS counters
    wait_fm     {"pane", "expect"}       until every dotted key of ``expect`` has its value
                                         in that pane's ``fm`` dump (``"sides.0.path"``)
    fmv         {}                       viewer, quick view and editor of every fm pane (F4)
    wait_fmv    {"pane", "expect"}       as wait_fm over the ``fmv`` dump; a ``.text`` key
                                         with a string waits for a row holding it
    jobs        {}                       the jobs this client knows, the jobs panel, toasts (F3.3)
    wait_jobs   {"expect": {...}}        until every key holds: ``state`` / ``states`` / ``toast`` /
                                         ``line`` (jobs panel text) or a key of the ``jobs`` dump
    latency     {"pane", "n", "interval"} key echo latency (benchmarks, see below)
    timers      {"reset": bool}          client-side stage timers (benchmarks)

``latency`` sends ``n`` keys (Greek and Cyrillic letters in turn) through
``ClientApp.handle_key`` to the active pane, either the next one
10-30 ms after the previous was painted (``interval`` 0) or one every
``interval`` seconds, and answers ``{"ok": true, "recv": [...], "paint":
[...]}``: seconds from just before ``handle_key`` to the frame acking the
key being decoded, and to the end of the App's repaint after it.

``timers`` (with ``MVP_TIMERS=1`` in the environment): seconds and calls of
``Mirror.apply`` (decode), ``App.repaint`` (paint) and the socket callback.

Waits answer ``{"ok": true}`` or, after ``timeout`` seconds (default 20),
``{"ok": false, "dump": ...}``. Waits are checked after every socket
callback; nothing polls or sleeps. Standard library and conmux only (this
file imports nothing from ``tests``: it is run by path).
"""
import collections
import json
import os
import random
import sys
import threading
import time

_lock = threading.Lock()


def say(obj):
    data = json.dumps(obj) + "\n"
    with _lock:
        sys.stdout.write(data)
        sys.stdout.flush()


def mirror_dump(m):
    """A cellcodec mirror cell for cell: per row the glyphs and the style
    of every cell as its full tuple (ids are the server's, but comparing
    tuples does not depend on that)."""
    styles = m.styles
    rows = []
    for r in m.rows:
        glyphs = list(r[0][:m.cols])
        ids = r[1][:m.cols]
        rows.append([glyphs, [list(styles[i]) if i < len(styles) else None for i in ids]])
    return {"valid": m.valid, "cols": m.cols, "height": m.height, "top": m.top,
            "epoch": m.epoch, "cursor": list(m.cursor), "rows": rows}


def text_of(m):
    return ["".join(r[0][:m.cols]).rstrip() for r in m.rows]


def make_transport(PipeTransport, cols, rows):
    class Quiet(PipeTransport):
        """A PipeTransport that counts what is painted instead of keeping
        it (a benchmark paints for minutes)."""
        painted = 0

        def write(self, s):
            self.painted += len(s)
    return Quiet(cols, rows)


def make_driven(ClientApp):
    class Driven(ClientApp):
        """ClientApp plus the waits of this driver (checked after every
        socket callback, on the loop thread)."""

        def __init__(self, *a, **kw):
            ClientApp.__init__(self, *a, **kw)
            self.waits = []
            self.frames_in = 0
            self.lat = None

        def pane_rows(self, pane, frame):
            self.frames_in += 1
            ClientApp.pane_rows(self, pane, frame)
            st = self.lat
            if st is not None and pane == st["pane"]:
                m = self.mirror(pane)
                if m is not None:
                    now = time.perf_counter()
                    for e in st["pending"]:
                        if e[0] <= m.ack and e[2] is None:
                            e[2] = now

        def repaint(self):
            ClientApp.repaint(self)
            if getattr(self, "waits", None):
                self.check_waits()          # a draw moves file-manager cursors (F3)
            st = self.lat
            if st is None or not st["pending"]:
                return
            m = self.mirror(st["pane"])
            if m is None:
                return
            now = time.perf_counter()
            q = st["pending"]
            while q and q[0][0] <= m.ack and q[0][2] is not None:
                seq, t0, trecv, timed = q.popleft()
                if timed:
                    st["paint"].append(now - t0)
                    st["recv"].append(trecv - t0)
                if not st["interval"] and not q:
                    self.call_later(st["rng"].uniform(0.010, 0.030), self._lat_send)
            if len(st["paint"]) >= st["n"] and not q:
                self.lat = None
                say({"ok": True, "paint": st["paint"], "recv": st["recv"]})

        # ---- key echo latency (benchmarks) ----
        LAT_KEYS = (u"\u03b1\u03b2\u03b3\u03b4\u03b5\u03b6\u03b7\u03b8\u03b9\u03ba\u03bb\u03bc"
                    u"\u03bd\u03be\u03bf\u03c0\u03c1\u03c3\u03c4\u03c5\u03c6\u03c7\u03c8\u03c9"
                    + "".join(chr(c) for c in range(0x430, 0x450)))

        def start_latency(self, pane, n, interval):
            plan = []
            i = 0
            while i < n:
                plan.append((self.LAT_KEYS[i % len(self.LAT_KEYS)], True))
                i += 1
            self.lat = {"pane": pane, "n": n, "interval": interval, "plan": plan, "i": 0,
                        "pending": collections.deque(), "paint": [], "recv": [],
                        "rng": random.Random(1)}
            self.call_later(0, self._lat_send)

        def _lat_send(self):
            st = self.lat
            if st is None or st["i"] >= len(st["plan"]):
                return
            key, timed = st["plan"][st["i"]]
            st["i"] += 1
            t0 = time.perf_counter()
            self.handle_key(key)
            st["pending"].append([self.conn.seq, t0, None, timed])
            if st["interval"]:
                self.call_later(st["interval"], self._lat_send)

        def on_readable(self):
            ClientApp.on_readable(self)
            self.check_waits()

        def check_waits(self):
            if not self.waits:
                return
            keep = []
            for w in self.waits:
                pred, timer = w
                if pred():
                    timer.cancel()
                    say({"ok": True})
                else:
                    keep.append(w)
            self.waits = keep

        def add_wait(self, pred, timeout, dump=None):
            if pred():
                say({"ok": True})
                return
            entry = []

            def expired():
                if entry in self.waits:
                    self.waits.remove(entry)
                    say({"ok": False, "dump": (dump or self.dump)()})
            entry.extend([pred, self.call_later(timeout, expired)])
            self.waits.append(entry)

        def mirror(self, pane):
            src = self.sources.get(pane)
            return src.mirror if src is not None and src.mirror.valid else None

        def dump(self):
            lay = self.layout
            out = {"layout": None, "panes": {}, "frames_in": self.frames_in,
                   "exit_message": self.exit_message}
            if lay is not None:
                out["layout"] = {"session": lay.session_name, "size": [lay.cols, lay.rows],
                                 "active": self.active_pane,
                                 "rects": dict((str(p), list(r)) for p, r in lay.rects.items())}
            for pane, src in self.sources.items():
                out["panes"][str(pane)] = mirror_dump(src.mirror)
            return out

        def fm_dump(self):
            from conmux import fm_model as M
            fmc = self.fm
            out = {"panes": {}, "fs_bytes": fmc.link.bytes_in, "fs_rows": fmc.link.rows_in,
                   "fs_msgs": fmc.link.msgs_in}
            for pane, ctl in fmc.ctls.items():
                p = ctl.panels
                sides = []
                for i in (0, 1):
                    lst = ctl.list_of(i)
                    st = ctl.state(lst)
                    src = lst.source
                    all_, marks = lst.selection_state()
                    first, n = lst.window()
                    rows = []
                    sizes = {}
                    if src is not None:
                        for k in range(first, first + n):
                            r = src.row(k)
                            rows.append(r[0] if r is not None else None)
                            if r is not None and r[1] is not None:
                                sizes[r[0]] = r[1]
                    sides.append({
                        "path": M.b2s(st.path) if st.path is not None else None,
                        "shown": (M.b2s(src.path) if getattr(src, "path", None) is not None
                                  else None) if src is not None else None,
                        "results": bool(getattr(src, "is_results", False)),
                        "sizes": sizes,
                        "title": lst.title,
                        "pending": st.pending is not None,
                        "rhost": st.host.host if st.host is not None else None,
                        "rserver": st.host.server if st.host is not None else None,
                        "rup": st.host.up if st.host is not None else None,
                        "placeholder": bool(getattr(src, "is_placeholder", False)),
                        "cursor": lst.current_name(), "resolving": lst.resolving,
                        "sort": lst.sort_key, "desc": lst.sort_desc, "view": lst.view,
                        "sel_all": all_, "sel": sorted(marks), "rows": rows,
                        "total": src.count() if src is not None else 0,
                        "loading": bool(src.loading) if src is not None else True})
                out["panes"][str(pane)] = {
                    "model": ctl.model, "rev": ctl.rev, "inflight": len(ctl.inflight),
                    "active": p.active_index, "panels": p.visible, "sides": sides,
                    "typed": ctl.typed, "patches_sent": ctl.patches_sent}
            return out

        def remote_dump(self):
            """The remote hosts of this client (F7.8): link state and the bytes that
            crossed (``RemoteHost.bytes_in`` counts what came in), the transfers."""
            mgr = self.fm.remote
            xf = mgr.xfers
            return {"hosts": {h.name: {"up": h.up, "why": h.why, "bytes_in": h.bytes_in,
                                       "fs_bytes": h.link.bytes_in, "fs_rows": h.link.rows_in,
                                       "home": h.home,
                                       "jobs": sorted(h.jobs.jobs)} for h in mgr.hosts.values()},
                    "xfers": {k: {"state": j.state, "files": j.files, "files_total": j.files_total,
                                  "bytes": j.bytes, "bytes_total": j.bytes_total,
                                  "errors": j.errors, "skipped": j.skipped, "message": j.message,
                                  "error_list": j.error_list[:20]}
                              for k, j in (xf.jobs.items() if xf is not None else [])}}

        def fmv_dump(self):
            from conmux import fm_model as M
            fmc = self.fm
            out = {"panes": {}, "fs_bytes": fmc.link.bytes_in, "fs_msgs": fmc.link.msgs_in,
                   "edit_bytes": fmc.edit.bytes_in}

            def text_of_view(v):
                try:
                    rows = v._screen()
                except Exception:  # noqa: BLE001 - not laid out yet
                    return [], True
                return ["".join(r[0]).rstrip() for r in rows.rows], bool(rows.pending)
            for pane, ctl in fmc.ctls.items():
                d = {"viewer": None, "quick": None, "overlay": self.overlay is not None}
                vc = ctl.viewer
                if vc is not None:
                    v = vc.view
                    text, pending = text_of_view(v)
                    d["viewer"] = {"path": M.b2s(vc.path), "top": v.top, "size": v.size,
                                   "wrap": v.wrap, "hex": v.hex, "follow": v.follow,
                                   "encoding": v.encoding, "text": text, "pending": pending,
                                   "requests": vc.src.requests, "data_bytes": vc.src.data_bytes,
                                   "known": vc.src.known, "state": vc.state()}
                q = ctl.quick
                if q is not None:
                    text, pending = text_of_view(q.view) if q.view is not None else ([], False)
                    d["quick"] = {"path": M.b2s(q.path) if q.path is not None else None,
                                  "opened": q.opened, "text": text, "pending": pending}
                ed = getattr(ctl, "editor", None)
                if ed is not None and hasattr(ed, "dump"):
                    d["editor"] = ed.dump()
                out["panes"][str(pane)] = d
            return out

        def jobs_dump(self):
            """The jobs this client knows (F3.3), what is on the screen."""
            jc = self.fm.jobs
            keep = ("job", "op", "state", "files", "files_total", "bytes", "bytes_total",
                    "errors", "skipped", "message", "limit", "target", "sources", "results",
                    "questions", "found", "rows_total")
            panel = jc.panel
            return {"jobs": {k: {f: v.get(f) for f in keep if f in v} for k, v in jc.jobs.items()},
                    "history": len(jc.history), "watching": jc.watching, "own": sorted(jc.own),
                    "overlay": self.overlay is not None, "panel": panel is not None,
                    "panel_lines": [ln[0] if isinstance(ln, tuple) else ln
                                    for ln in (panel.lines if panel is not None else [])],
                    "toasts": [t[0] for t in self._toasts], "events_in": jc.events_in,
                    "file_errors": {k: list(v) for k, v in jc.errors.items()},
                    "watches_sent": jc.watches_sent}

        def drive_op(self, m):
            op = m.get("op")
            timeout = float(m.get("timeout", 20.0))
            if op == "select":
                self.select_pane(int(m["pane"]))
                say({"ok": self.active_pane == int(m["pane"])})
            elif op == "dump":
                say(self.dump())
            elif op == "wait_text":
                pane, needle = int(m["pane"]), m["needle"]

                def pred():
                    mm = self.mirror(pane)
                    return mm is not None and any(needle in line for line in text_of(mm))
                self.add_wait(pred, timeout)
            elif op == "wait_cursor":
                pane, at = int(m["pane"]), [int(m["x"]), int(m["y"])]

                def pred():
                    mm = self.mirror(pane)
                    return mm is not None and list(mm.cursor[:2]) == at
                self.add_wait(pred, timeout)
            elif op == "wait_panes":
                n = int(m["count"])

                def pred():
                    lay = self.layout
                    return (lay is not None and len(lay.rects) == n
                            and all(self.mirror(p) is not None for p in lay.rects))
                self.add_wait(pred, timeout)
            elif op == "wait_size":
                want = list(m["size"])

                def pred():
                    lay = self.layout
                    return lay is not None and [lay.cols, lay.rows] == want and all(
                        self.mirror(p) is not None and
                        [self.mirror(p).cols, self.mirror(p).height] == list(lay.rects[p][2:])
                        for p in lay.rects)
                self.add_wait(pred, timeout)
            elif op == "wait_frame":
                n = self.frames_in
                self.add_wait(lambda: self.frames_in > n, timeout)
            elif op == "latency":
                self.start_latency(int(m["pane"]), int(m["n"]), float(m.get("interval", 0)))
            elif op == "timers":
                say({"timers": dict(TIMERS)})
                if m.get("reset"):
                    for k in TIMERS:
                        TIMERS[k] = [0.0, 0]
            elif op == "fm":
                say(self.fm_dump())
            elif op == "wait_fm":
                pane, expect = str(m["pane"]), m["expect"]

                def get(d, key):
                    for part in key.split("."):
                        if isinstance(d, list):
                            d = d[int(part)] if int(part) < len(d) else None
                        elif isinstance(d, dict):
                            d = d.get(part)
                        else:
                            return None
                    return d

                def pred():
                    d = self.fm_dump()["panes"].get(pane)
                    if d is None:
                        return False
                    for key, want in expect.items():
                        got = get(d, key)
                        if key.endswith(".rows") and isinstance(want, str):
                            if not isinstance(got, list) or want not in got:
                                return False
                        elif got != want:
                            return False
                    return True
                self.add_wait(pred, timeout, self.fm_dump)
            elif op == "remote":
                say(self.remote_dump())
            elif op == "jobctl":
                jc = self.fm.jobs
                jid = m.get("job")
                if jid is None:
                    ids = [k for k in jc.forward if k.startswith("x:")]
                    jid = ids[-1] if ids else None
                if jid is not None:
                    jc.control(jid, m["action"], m.get("value"))
                say({"ok": jid is not None})
            elif op == "wait_xfer":
                expect = m["expect"]

                def pred():
                    xf = self.remote_dump()["xfers"]
                    for key, want in expect.items():
                        if key == "states":             # exactly these states, sorted
                            if sorted(j["state"] for j in xf.values()) != want:
                                return False
                        elif key == "any":              # some transfer is in that state
                            if not any(j["state"] == want for j in xf.values()):
                                return False
                        elif key == "bytes_min":        # some transfer moved at least that
                            if not any(j["bytes"] >= want for j in xf.values()):
                                return False
                        elif key == "starting":         # a host has that many JR_STARTs unanswered
                            if not any(h.jobs.starting >= want
                                       for h in self.fm.remote.hosts.values()):
                                return False
                        elif key == "hosts_up":         # every host named is up / down
                            hs = self.remote_dump()["hosts"]
                            if any(hs.get(h, {}).get("up") != up for h, up in want.items()):
                                return False
                    return True
                self.add_wait(pred, timeout, self.remote_dump)
            elif op == "fmv":
                say(self.fmv_dump())
            elif op == "edit_log":
                ctl = self.fm.ctls.get(int(m["pane"]))
                ed = ctl.editor if ctl is not None else None
                if ed is None or ed.buf is None:
                    say({"error": "no editor"})
                else:
                    say({"log": ed.buf.log.export().hex(), "orig_size": ed.buf.orig_size})
            elif op == "wait_fmv":
                pane, expect = str(m["pane"]), m["expect"]

                def get(d, key):
                    for part in key.split("."):
                        if isinstance(d, (list, str)):
                            k = int(part) if part.isdigit() else len(d)
                            d = d[k] if k < len(d) else None
                        elif isinstance(d, dict):
                            d = d.get(part)
                        else:
                            return None
                    return d

                def pred():
                    d = self.fmv_dump()["panes"].get(pane)
                    if d is None:
                        return False
                    for key, want in expect.items():
                        got = get(d, key)
                        if key.endswith(".text") and isinstance(want, str) and isinstance(got, list):
                            if not any(want in r for r in got):
                                return False
                        elif got != want:
                            return False
                    return True
                self.add_wait(pred, timeout, self.fmv_dump)
            elif op == "jobs":
                say(self.jobs_dump())
            elif op == "wait_jobs":
                expect = m["expect"]

                def pred():
                    d = self.jobs_dump()
                    for key, want in expect.items():
                        if key == "state":              # some job is in that state
                            if not any(j["state"] == want for j in d["jobs"].values()):
                                return False
                        elif key == "states":           # exactly these states, sorted
                            if sorted(j["state"] for j in d["jobs"].values()) != want:
                                return False
                        elif key == "toast":
                            if not any(want in t for t in d["toasts"]):
                                return False
                        elif key == "line":
                            if not any(want in t for t in d["panel_lines"]):
                                return False
                        elif d.get(key) != want:
                            return False
                    return True
                self.add_wait(pred, timeout, self.jobs_dump)
            elif op == "stats":
                lat = self.conn.latency
                say({"samples": list(getattr(lat, "samples", []))})
            else:
                say({"error": "unknown op %r" % op})
    return Driven


TIMERS = {}


def install_timers(ClientApp):
    """Client-side stage timers (``MVP_TIMERS=1``): decode, paint, the
    socket callback as a whole."""
    from console_ui import cellcodec
    pc = time.perf_counter

    def wrap(name, fn):
        TIMERS[name] = [0.0, 0]

        def w(*a, **kw):
            t = pc()
            try:
                return fn(*a, **kw)
            finally:
                s = TIMERS[name]
                s[0] += pc() - t
                s[1] += 1
        return w
    cellcodec.Mirror.apply = wrap("decode", cellcodec.Mirror.apply)
    ClientApp.repaint = wrap("paint", ClientApp.repaint)
    ClientApp.on_readable = wrap("socket", ClientApp.on_readable)


def reader(app):
    """stdin -> the app: keys straight into the transport's input queue
    (the terminal's path), everything else posted to the loop thread."""
    buf = b""
    while True:
        try:
            d = os.read(0, 65536)
        except OSError:
            d = b""
        if not d:
            app.transport.close()           # EOF: the App quits
            return
        buf += d
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            m = json.loads(line)
            if m.get("op") == "keys":
                app.transport.feed(list(m["keys"]))
                say({"ok": True})
            else:
                app.post(app.drive_op, m)


def main():
    cols, rows = int(sys.argv[1]), int(sys.argv[2])
    argv = sys.argv[3:]
    from console_ui.transport import PipeTransport
    from conmux import cli
    from conmux import client
    from conmux.client_app import ClientApp
    if os.environ.get("MVP_TIMERS"):
        install_timers(ClientApp)
    Driven = make_driven(ClientApp)
    holder = {}

    def make_app(readonly=False, transport=None):
        app = Driven(readonly=readonly, transport=make_transport(PipeTransport, cols, rows), cfg={})
        holder["app"] = app
        t = threading.Thread(target=reader, args=(app,), daemon=True)
        t.start()
        say({"started": os.getpid()})
        return app

    client._make_app = make_app
    status = cli.main(argv)
    app = holder.get("app")
    say({"exit": status, "message": app.exit_message if app is not None else None})
    sys.stdout.flush()
    os._exit(status or 0)


if __name__ == "__main__":
    main()

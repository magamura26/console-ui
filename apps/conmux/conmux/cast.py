"""asciicast export and import, and plain-text export.

asciicast (docs.asciinema.org): v2 is a JSON header line ``{"version": 2,
"width", "height", "timestamp", "env", "title"}`` and event lines ``[time,
code, data]`` with ``time`` in seconds since the start; v3 is ``{"version":
3, "term": {"cols", "rows", "type"}, "timestamp", "title"}`` and events
``[interval, code, data]`` with ``interval`` the seconds since the previous
event. Codes: ``o`` output, ``i`` input, ``r`` resize (``"COLSxROWS"``),
``m`` marker, ``x`` exit (v3 only; data is the status).

    export_cast("x.cmrec", "x.cast", v3=False)
    export_text("x.cmrec", "x.txt")
    import_cast("x.cast", "x.cmrec")        # a stream recording with keyframes
    tmp = import_temp("x.cast")             # the same into a temp file

A stream recording exports losslessly: its OUT bytes are the ``o`` events
(UTF-8 decoded across record boundaries), after the first KEYFRAME painted
as the first event (the screen the recording started on). A diff
recording exports each state change as the ANSI that turns the previous
screen into the next (``conmux.ansi``). An emulator that fails on the way
(a panic in the native core) ends the call with a ValueError that says so. Files are read and written
incrementally; nothing holds a whole recording.
"""
import codecs
import json
import os
import tempfile

from console_ui import cellcodec

from conmux import ansi
from conmux import cmrec

__all__ = ["export_cast", "export_text", "import_cast", "import_temp", "events"]


def _feed(vt, data):
    """``vt.feed`` for the tools here: a failed emulator (a panic in the
    native core, ``console_ui.vt_core``) is a ValueError that says so, which
    ``conmux replay`` prints as a message."""
    try:
        vt.feed(data)
    except RuntimeError as exc:
        if not getattr(vt, "failed", False):
            raise
        raise ValueError("terminal emulator failed: %s" % exc)


def _jline(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": ")) + "\n"


def _mark_label(kind, text):
    if kind == "U":
        return text
    return "osc133-%s%s" % (kind, (":" + text) if text else "")


def events(path):
    """``(header info, iterator of (t_seconds, code, data))`` of a .cmrec as
    asciicast events (time from the first record)."""
    r = cmrec.Reader(path)
    h = r.header
    first = r.first_t
    mode = h.get("mode", "diff")

    def gen():
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        m = cellcodec.Mirror()
        started = False
        valid = False
        try:
            for bi in range(r.count):
                for rtype, t, body in r.records(bi):
                    ts = (t - first) / 1e6
                    if rtype == cmrec.OUT:
                        s = dec.decode(bytes(body))
                        if s:
                            yield ts, "o", s
                    elif rtype == cmrec.KEYFRAME:
                        meta, frame = cmrec.parse_keyframe(body)
                        if mode == "stream" and started and not meta.get("resync"):
                            continue
                        m.apply(frame)
                        valid = True
                        started = True
                        yield ts, "o", ansi.screen_ansi(m, meta)
                    elif rtype == cmrec.DIFF and mode != "stream" and valid:
                        title, frame = cmrec.parse_diff(body)
                        try:
                            ys = m.apply(frame)
                        except cellcodec.CodecError:
                            valid = False
                            continue
                        s = ansi.rows_ansi(m, ys, m.shift)
                        if title is not None:
                            s += "\x1b]2;%s\x1b\\" % title.replace("\x1b", "")
                        yield ts, "o", s
                    elif rtype == cmrec.RESIZE:
                        cols, rows = cmrec.parse_resize(body)
                        yield ts, "r", "%dx%d" % (cols, rows)
                    elif rtype == cmrec.INPUT:
                        yield ts, "i", bytes(body).decode("utf-8", "replace")
                    elif rtype == cmrec.MARK:
                        k, _line, text = cmrec.parse_mark(body)
                        yield ts, "m", _mark_label(k, text)
                    elif rtype == cmrec.EXIT:
                        yield ts, "x", str(cmrec.parse_exit(body))
            tail = dec.decode(b"", final=True)
            if tail:
                yield (r.last_t - first) / 1e6, "o", tail
        finally:
            r.close()

    info = {"cols": h.get("cols", 80), "rows": h.get("rows", 24),
            "timestamp": int(h.get("start") or 0), "title": h.get("title") or "",
            "term": h.get("term") or "xterm-256color"}
    # the first KEYFRAME has the size the recording started with
    for bi in range(min(r.count, 1)):
        for rtype, _t, body in r.records(bi):
            if rtype == cmrec.KEYFRAME:
                meta = cmrec.parse_keyframe(body)[0]
                info["cols"], info["rows"] = meta.get("cols", info["cols"]), meta.get("rows", info["rows"])
            break
    return info, gen()


def export_cast(path, out, v3=False):
    """Write ``path`` (.cmrec) as asciicast v2 (or v3) to ``out``."""
    info, evs = events(path)
    if v3:
        head = {"version": 3, "term": {"cols": info["cols"], "rows": info["rows"],
                                       "type": info["term"]},
                "timestamp": info["timestamp"]}
    else:
        head = {"version": 2, "width": info["cols"], "height": info["rows"],
                "timestamp": info["timestamp"], "env": {"TERM": info["term"]}}
    if info["title"]:
        head["title"] = info["title"]
    n = 0
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(_jline(head))
        prev = 0.0
        for ts, code, data in evs:
            if code == "x" and not v3:
                continue
            if v3:
                f.write(_jline([round(ts - prev, 6), code, data]))
                prev = ts
            else:
                f.write(_jline([round(ts, 6), code, data]))
            n += 1
    return n


def export_text(path, out):
    """Plain text of a recording: the lines in the order they scrolled off
    the screen, then the last screen."""
    r = cmrec.Reader(path)
    mode = r.header.get("mode", "diff")
    try:
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            if mode == "stream":
                _text_stream(r, f)
            else:
                _text_diff(r, f)
    finally:
        r.close()


def _frame_top(frame):
    """``(full, top)`` from a cellcodec frame header."""
    flags = frame[0]
    p = 1
    vals = []
    for _ in range(3):
        v, p = cmrec.decode_varint(frame, p)
        vals.append(v)
    return bool(flags & cellcodec.FLAG_FULL), vals[2]


def _screen_lines(lines):
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _text_diff(r, f):
    m = cellcodec.Mirror()
    for bi in range(r.count):
        for rtype, _t, body in r.records(bi):
            if rtype == cmrec.KEYFRAME:
                frame = cmrec.parse_keyframe(body)[1]
                if m.valid:
                    top = _frame_top(frame)[1]
                    if top > m.top:
                        for row in m.rows[:min(top - m.top, m.height)]:
                            f.write(ansi.plain_row(row[0], m.cols) + "\n")
                m.apply(frame)
            elif rtype == cmrec.DIFF and m.valid:
                frame = cmrec.parse_diff(body)[1]
                full, top = _frame_top(frame)
                if not full and top > m.top:
                    k = min(top - m.top, m.height)
                    for row in m.rows[:k]:
                        f.write(ansi.plain_row(row[0], m.cols) + "\n")
                try:
                    m.apply(frame)
                except cellcodec.CodecError:
                    pass
    if m.valid:
        for line in _screen_lines([ansi.plain_row(row[0], m.cols) for row in m.rows]):
            f.write(line + "\n")


def _text_stream(r, f):
    from console_ui.vt import Vt
    vt = None
    done = 0
    for bi in range(r.count):
        for rtype, _t, body in r.records(bi):
            if rtype == cmrec.KEYFRAME and vt is None:
                meta, frame = cmrec.parse_keyframe(body)
                m = cellcodec.Mirror()
                m.apply(frame)
                vt = Vt(m.cols, m.height, history_limit=200000, history_bytes=64 << 20)
                _feed(vt, ansi.screen_ansi(m, meta))
                done = vt.top
            elif vt is None:
                continue
            elif rtype == cmrec.OUT:
                _feed(vt, bytes(body))
                if vt.top - done >= 1000:
                    for line in vt.history_text(done, vt.top - done):
                        f.write(line.rstrip(" ") + "\n")
                    done = vt.top
            elif rtype == cmrec.RESIZE:
                vt.resize(*cmrec.parse_resize(body))
    if vt is not None:
        if vt.top > done:
            for line in vt.history_text(done, vt.top - done):
                f.write(line.rstrip(" ") + "\n")
        for line in _screen_lines([s.rstrip(" ") for s in vt.text()]):
            f.write(line + "\n")


# ---- import ------------------------------------------------------------------------
def _immediate(fn, args, size):
    fn(*args)
    return True


def import_cast(path, out, fd=None):
    """Convert asciicast v2/v3 ``path`` into a stream ``.cmrec`` at ``out``
    (``o`` events through ``console_ui.vt.Vt``, KEYFRAMEs every 30 s or
    2 MB so it seeks); returns the number of events read."""
    from console_ui.vt import Vt
    from conmux.recorder import FileSink, Tap
    with open(path, encoding="utf-8", errors="replace") as fin:
        try:
            head = json.loads(fin.readline())
        except ValueError as e:
            raise ValueError("%s: not an asciicast file: %s" % (path, e))
        if not isinstance(head, dict):
            raise ValueError("%s: not an asciicast file" % path)
        ver = head.get("version")
        if ver == 2:
            cols, rows = int(head.get("width", 80)), int(head.get("height", 24))
            term = (head.get("env") or {}).get("TERM") or "xterm-256color"
        elif ver == 3:
            t = head.get("term") or {}
            cols, rows = int(t.get("cols", 80)), int(t.get("rows", 24))
            term = t.get("type") or "xterm-256color"
        else:
            raise ValueError("%s: asciicast version %r is not supported" % (path, ver))
        cols = max(1, min(cols, 4096))
        rows = max(1, min(rows, 4096))
        vt = Vt(cols, rows, history_limit=0, history_bytes=0, warm_rows=0)
        header = {"mode": "stream", "cols": cols, "rows": rows,
                  "start": float(head.get("timestamp") or 0), "title": head.get("title") or "",
                  "term": term, "source": "asciicast v%d" % ver, "input": True}
        sink = FileSink(out, header, "stream", 0.0, _immediate, input=True, fd=fd)
        tap = Tap(vt)
        tap.attach(sink, 0.0)
        now = 0.0
        n = 0
        for line in fin:
            line = line.strip()
            if not line or line[0] != "[":
                continue
            try:
                ev = json.loads(line)
                ts, code, data = float(ev[0]), ev[1], ev[2]
            except (ValueError, IndexError, TypeError):
                continue
            now = now + max(0.0, ts) if ver == 3 else max(now, ts)
            n += 1
            if code == "o":
                b = str(data).encode("utf-8", "surrogatepass")
                _feed(vt, b)
                tap.out(b, now)
                tap.changed(now)
                if now >= tap.next_ok:
                    tap.emit(now)
            elif code == "r":
                try:
                    c, r_ = str(data).lower().split("x")
                    vt.resize(int(c), int(r_))
                except ValueError:
                    continue
                tap.changed(now)
            elif code == "i":
                tap.input(str(data).encode("utf-8", "surrogatepass"), now)
            elif code == "m":
                tap.mark("U", vt.top + vt.cy, str(data), now)
            elif code == "x":
                try:
                    tap.exit(int(data), now)
                except ValueError:
                    pass
        if tap.dirty:
            tap.emit(now)
        sink.cut()
        sink.finish()
    return n


def import_temp(path):
    """``import_cast`` into a new temp file (0600; in the state dir when
    there is one); the caller removes it."""
    d = None
    try:
        from conmux import paths
        d = paths.state_dir()
    except Exception:  # noqa: BLE001 - any error: the system temp dir
        d = None
    fd, tmp = tempfile.mkstemp(prefix="conmux-cast-", suffix=".cmrec", dir=d)
    try:
        import_cast(path, tmp, fd=fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp

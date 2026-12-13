"""Server side of scripting (X7.9): the commands behind ``conmux send-keys``,
``capture-pane``, ``list-panes`` and the JSON control mode, tmux-style
targets and the event subscriptions of control connections.

A mixin of ``conmux.core.Server`` (``ScriptCommands``); the logic lives
here so the shared command table stays small. Imports no UI module.

Pane text is data. Everything this module puts in a result goes through
``visible``: control characters (C0, DEL, C1, line and paragraph
separators, bidi overrides) and lone surrogates are replaced by visible
stand-ins, so a result printed on a terminal cannot inject an escape
sequence and a JSON result is valid for any bytes. The one exception is
``capture-pane`` with ``ansi``: the text then holds SGR sequences that
this module wrote itself (``ansi.sgr``) and nothing else.

Targets (tmux style) for the ``pane`` and ``window`` arguments of any
command, given as a string::

    %12            pane id               @3        window id
    main           session (its active window and pane)
    main:2         window of that index (or name) in session "main"
    main:2.1       the second pane of that window (layout order, from 0)
    main:2.%12     a pane by id (the window part is not checked)
    :2.1  .1       the current session's window 2 / the active window's pane 1
"""
import json

from console_ui import keyenc

from conmux import ansi
from conmux import layout
from conmux import proto
from conmux import scrollback
from conmux.safe import visible
from conmux.commands import CmdError, _bool, _int

__all__ = ["ScriptCommands", "Subs", "visible", "parse_target", "normalise_args"]

#: the most text capture-pane returns (the reply has a 16 MiB frame limit)
CAPTURE_MAX = 3 << 20
#: lines one ``output`` event carries at most, bytes of text, bytes per line
EVENT_LINES = 500
EVENT_BYTES = 256 << 10
EVENT_LINE_MAX = 8 << 10
#: a control client with this much queued gets no more events until it drains
EVENT_QUEUE_MAX = 1 << 20
EVENTS = ("output", "exit", "layout", "bell")


# ---- targets ------------------------------------------------------------------------

def parse_target(text):
    """``(session, window, pane)`` parts (each a string or None) of a target
    string."""
    if text.startswith("%"):
        return None, None, text
    if text.startswith("@"):
        return None, text, None
    if text.startswith("."):
        return None, None, text[1:]
    if ":" in text:
        sess, rest = text.split(":", 1)
        pane = None
        if "." in rest:
            rest, pane = rest.rsplit(".", 1)
        return sess or None, rest or None, pane
    return text, None, None


def _id_of(text, what):
    if text[1:].isdigit():
        return int(text[1:])
    raise CmdError("bad-args", "bad %s id %r" % (what, text))


def resolve(srv, c, text, level):
    """The ``(session, window, pane)`` objects a target string names; the
    pane is None for ``level`` ``"window"``. Raises ``CmdError``."""
    if not isinstance(text, str) or not text or len(text) > 256 or "\0" in text:
        raise CmdError("bad-args", "bad target")
    sess_t, win_t, pane_t = parse_target(text)
    pane = None
    if pane_t is not None and pane_t.startswith("%"):
        pane = srv.find_pane(_id_of(pane_t, "pane"))
        if pane is None:
            raise CmdError("no-such-pane", "no pane %s" % pane_t[1:])
        if win_t is None and sess_t is None:
            return pane.window.session, pane.window, pane
    if win_t is not None and win_t.startswith("@"):
        w = srv.find_window(_id_of(win_t, "window"))
        if w is None:
            raise CmdError("no-such-window", "no window %s" % win_t[1:])
        s = w.session
    else:
        w = None
        if sess_t is None:
            s = c.session if c.session is not None else srv.recent_session()
            if s is None:
                raise CmdError("no-such-session", "no sessions")
        else:
            s = srv.find_session(sess_t)
            if s is None and sess_t.isdigit():
                s = srv.find_session(int(sess_t))
            if s is None:
                raise CmdError("no-such-session", "no session %r" % visible(sess_t))
        if win_t is None:
            w = s.active
        elif win_t.isdigit():
            w = s.window_by_index(int(win_t))
        else:
            named = [x for x in s.windows if x.name == win_t]
            if not named:
                named = [x for x in s.windows if x.name.startswith(win_t)]
            w = named[0] if len(named) == 1 else None
            if len(named) > 1:
                raise CmdError("bad-args", "window name %r is ambiguous" % visible(win_t))
        if w is None:
            raise CmdError("no-such-window", "no window %r in session %s" % (
                visible(win_t or ""), s.name))
    if level == "window":
        if pane_t is not None:
            raise CmdError("bad-args", "a window target has no pane part")
        return s, w, None
    if pane is None:
        if pane_t is None or pane_t == "":
            pane = w.panes.get(w.active)
        elif pane_t.isdigit():
            ids = w.order()
            n = int(pane_t)
            pane = w.panes.get(ids[n]) if n < len(ids) else None
        else:
            raise CmdError("bad-args", "bad pane part %r" % visible(pane_t))
        if pane is None:
            raise CmdError("no-such-pane", "no pane %r in window %d" % (visible(pane_t or ""), w.index))
    return s, w, pane


def normalise_args(srv, c, args):
    """``args`` with a string ``pane`` or ``window`` turned into the id
    (a target as above); the same dict when there is none."""
    pv = args.get("pane")
    wv = args.get("window")
    if not isinstance(pv, str) and not isinstance(wv, str):
        return args
    args = dict(args)
    if isinstance(pv, str):
        args["pane"] = resolve(srv, c, pv, "pane")[2].id
    if isinstance(wv, str):
        args["window"] = resolve(srv, c, wv, "window")[1].id
    return args


def _in_scope(c, p):
    """A read-only attach client sees the panes of its own session only."""
    return not (c.readonly and c.session is not None and p.window is not None
                and p.window.session is not c.session)


# ---- capture ------------------------------------------------------------------------

def _bound(v, top, edge, default, name):
    if v is None:
        return default
    if v == "-":
        return edge
    if type(v) is not int or not -(1 << 31) < v < (1 << 31):
        raise CmdError("bad-args", "%s must be a line number or \"-\"" % name)
    return top + v


def _clean_runs(runs):
    return visible("".join(runs))


def _row_sgr(glyphs, ids, styles, strip):
    """One row as text with SGR sequences (``strip``: the blanks at its
    end with the default style are cut)."""
    end = min(len(glyphs), len(ids))
    if strip:
        while end and ids[end - 1] == 0 and glyphs[end - 1] in (" ", ""):
            end -= 1
    out = []
    run = []
    cur = 0
    for x in range(end):
        sid = ids[x]
        if sid != cur:
            if run:
                out.append(_clean_runs(run))
                run = []
            out.append(ansi.sgr(styles[sid] if sid < len(styles) else styles[0]))
            cur = sid
        run.append(glyphs[x])
    if run:
        out.append(_clean_runs(run))
    if cur:
        out.append("\x1b[0m")
    return "".join(out)


def _ansi_text(p, a, b):
    """Lines ``a .. b`` (absolute, inclusive) with SGR styles, wrapped rows
    joined; raises ``CmdError("too-large")``."""
    vt = p.vt
    top = vt.top
    rows = []                           # (glyphs, ids, styles, wrapped)
    if a < top:
        got, sources = scrollback._collect(p, a, min(b + 1, top))
        for line, glyphs, sids, k in got:
            rows.append((glyphs, sids, sources[k][0], scrollback._wrapped(p, line)))
    if b >= top:
        lo, hi = max(a, top) - top, b - top
        alt = bool(vt.modes.alt_screen)
        styles = vt.styles
        for y, row in vt.rows_since(-1):
            if lo <= y <= hi:
                wrapped = vt.row_wrapped(y, screen=True) if alt else vt.row_wrapped(top + y)
                rows.append((row[0], row[1], styles, wrapped))
    out = []
    cur = []
    size = 0
    for glyphs, ids, styles, wrapped in rows:
        s = _row_sgr(glyphs, ids, styles, not wrapped)
        cur.append(s)
        size += len(s) + 1
        if size > CAPTURE_MAX:
            raise CmdError("too-large", "the capture is larger than %d KiB: "
                           "ask for fewer lines (start, end)" % (CAPTURE_MAX >> 10))
        if not wrapped:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return "\n".join(out)


def _plain_text(p, a, b):
    try:
        text = scrollback.text_range(p, a, 0, b, None, cap=CAPTURE_MAX)
    except scrollback.TooLarge:
        raise CmdError("too-large", "the capture is larger than %d KiB: "
                       "ask for fewer lines (start, end)" % (CAPTURE_MAX >> 10))
    return visible(text, keep_newline=True)


def last_output_range(p):
    """``(first line, last line, exit status, truncated)`` of the output of
    the last finished command, cut by the pane's OSC 133 marks."""
    marks = p.vt.marks
    if not marks:
        raise CmdError("no-marks", "the shell in this pane sends no OSC 133 marks "
                       "(shell integration is not set up), so the output of a command "
                       "cannot be told from the rest")
    d = None
    for i in range(len(marks) - 1, -1, -1):
        if marks[i][1] == "D":
            d = i
            break
    if d is None:
        raise CmdError("no-output", "no command has finished in this pane yet")
    return output_range(p, d)


def output_range(p, d):
    """``(first line, last line, exit status, truncated)`` of the output of
    the command that ended with the D mark ``p.vt.marks[d]``. The one
    definition of "the output of a command": ``capture-pane
    --last-output`` and the copy-mode ``command-output`` (X7.4) both use it."""
    marks = p.vt.marks
    c_line = None
    for j in range(d - 1, -1, -1):
        if marks[j][1] == "C":
            c_line = marks[j][0]
            break
        if marks[j][1] == "D":
            break
    if c_line is None:
        raise CmdError("no-output", "the last command's output start (OSC 133 C) was not "
                       "marked; the shell sends no C mark")
    d_line = marks[d][0]
    arg = marks[d][2] if len(marks[d]) > 2 else None
    status = None
    if arg not in (None, ""):
        try:
            status = int(str(arg).split(";")[0])
        except ValueError:
            status = None
    old = scrollback.oldest(p)
    # The D mark is written where the output ends: at the start of a fresh
    # row when the output ended in a newline, then the prompt follows on
    # that same row. The marks carry no column, so the row of D is part of
    # the output only when the next prompt mark (A, else B) is on a later
    # row (a shell that fixes the cursor with a newline), or, when no
    # prompt mark follows, when the row is not blank.
    nxt = None
    for j in range(d + 1, len(marks)):
        if marks[j][1] in ("A", "B"):
            nxt = marks[j][0]
            break
    last = d_line
    if last > c_line:
        if nxt is not None:
            if nxt <= d_line:
                last = d_line - 1
        else:
            try:
                tail = scrollback.text_range(p, d_line, 0, d_line, None)
            except scrollback.TooLarge:
                tail = "x"
            if not tail.strip():
                last = d_line - 1
    if last < old:
        raise CmdError("out-of-range", "the output of the last command has scrolled out of the history")
    first = c_line
    truncated = False
    if first < old:
        first, truncated = old, True
    return first, last, status, truncated


def capture(srv, c, args):
    """``capture-pane``."""
    p = srv._pane(c, args)
    if not _in_scope(c, p):
        raise CmdError("no-such-pane", "no pane %d" % p.id)
    vt = p.vt
    x, y, _vis, _shape = vt.cursor()
    res = {"pane": p.id, "cursor": [x, y], "top": vt.top, "size": [p.cols, p.rows],
           "alt_screen": bool(vt.modes.alt_screen)}
    last = _bool(args, "last_output", False)
    use_ansi = bool(_bool(args, "ansi", False))
    if not (last or use_ansi or "start" in args or "end" in args):
        res["lines"] = [visible(line.rstrip(" ")) for line in vt.text()]
        return res
    old, end = scrollback.oldest(p), scrollback.lines_end(p)
    if last:
        a, b, status, truncated = last_output_range(p)
        res["exit_status"] = status
        res["truncated"] = truncated
    else:
        a = _bound(args.get("start"), vt.top, old, vt.top, "start")
        b = _bound(args.get("end"), vt.top, end - 1, vt.top + p.rows - 1, "end")
    a, b = max(a, old), min(b, end - 1)
    empty = a > b
    if empty:
        text = ""
        a = b = max(a, old)
    elif use_ansi:
        text = _ansi_text(p, a, b)
    else:
        text = _plain_text(p, a, b)
    res.update({"text": text, "first": a, "last": b, "ansi": use_ansi,
                "lines": [] if empty else text.split("\n")})
    return res


# ---- sending keys -------------------------------------------------------------------

_KITTY = {"kitty_flags": 9}
SEND_MAX = 1 << 20


def is_key_name(name):
    """True when ``name`` (two or more characters) is a key name console_ui
    knows, in some terminal mode."""
    if len(name) < 2:
        return False
    return bool(keyenc.encode_key(name, None) or keyenc.encode_key(name, _KITTY))


def send_keys(srv, c, args):
    """``send-keys``."""
    p = srv._pane(c, args)
    modes = p.vt.modes
    parts = []

    def key(name):
        if not isinstance(name, str) or not (len(name) == 1 or is_key_name(name)):
            raise CmdError("bad-args", "unknown key name %r" % visible(str(name)[:64]))
        parts.append(keyenc.encode_key(name, modes))

    def text(s):
        parts.append(s.encode("utf-8", "replace"))

    words = args.get("args")
    if words is not None:
        if (not isinstance(words, list) or len(words) > 4096
                or not all(isinstance(w, str) for w in words)):
            raise CmdError("bad-args", "args must be a list of strings")
        literal = bool(_bool(args, "literal", False))
        for w in words:
            if literal or not is_key_name(w):
                text(w)
            else:
                key(w)
    else:
        keys = args.get("keys", [])
        txt = args.get("text", "")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise CmdError("bad-args", "keys must be a list of key names")
        if not isinstance(txt, str):
            raise CmdError("bad-args", "text must be a string")
        for k in keys:
            key(k)
        text(txt)
    data = b"".join(parts)
    if len(data) > SEND_MAX:
        raise CmdError("too-large", "more than %d KiB of input" % (SEND_MAX >> 10))
    if data and srv.ps.write(p, data) < 0:
        raise CmdError("failed", "input dropped: the pane does not read")
    return {"pane": p.id, "bytes": len(data)}


# ---- listing -----------------------------------------------------------------------

def pane_row(s, w, p, index):
    vt = p.vt
    x, y, _v, _sh = vt.cursor()
    return {"id": p.id, "window": w.id, "index": w.index, "pane_index": index,
            "window_index": w.index, "window_name": visible(w.name),
            "session": s.id, "session_name": s.name, "pid": p.pid,
            "size": [p.cols, p.rows], "dead": p.dead, "status": p.status,
            "title": visible(vt.title), "active": w.active == p.id,
            "zoomed": w.zoomed == p.id, "command": [visible(a) for a in p.argv],
            "cwd": visible(vt.cwd), "cursor": [x, y], "alt_screen": bool(vt.modes.alt_screen),
            "bells": vt.bells, "kind": getattr(p, "kind", "pty"),
            "floating": p.id in w.frect}


def window_row(s, w):
    return {"id": w.id, "index": w.index, "name": visible(w.name), "session": s.id,
            "session_name": s.name, "active": s.active is w,
            "panes": w.order(),
            "active_pane": w.active, "zoomed": w.zoomed}


class ScriptCommands(object):
    """The commands of this module (mixed into the server)."""

    def _sessions_of(self, c, args):
        if _bool(args, "all"):
            return list(self.sessions)
        return [self._session(c, args, "session")]

    def cmd_list_panes(self, c, args):
        """``list-panes {session?, all?}`` -> ``{panes: [{id, window, index
        (the window's), pane_index, window_index, window_name, session,
        session_name, pid, size, dead, status, title, active, zoomed,
        command, cwd, cursor, alt_screen, bells}]}``."""
        out = []
        for s in self._sessions_of(c, args):
            for w in s.windows:
                for i, pid in enumerate(w.order()):
                    out.append(pane_row(s, w, w.panes[pid], i))
        return {"panes": out}

    def cmd_list_windows(self, c, args):
        """``list-windows {session?, all?}`` -> ``{windows: [{id, index, name,
        session, session_name, active, panes: [ids], active_pane, zoomed}]}``."""
        return {"windows": [window_row(s, w) for s in self._sessions_of(c, args)
                            for w in s.windows]}

    def cmd_resolve_target(self, c, args):
        """``resolve-target {target, level?: "pane"|"window"}`` -> ``{session,
        session_name, window, pane}`` (pane 0 for a window)."""
        level = args.get("level", "pane")
        if level not in ("pane", "window"):
            raise CmdError("bad-args", "level must be pane or window")
        s, w, p = resolve(self, c, args.get("target"), level)
        return {"session": s.id, "session_name": s.name, "window": w.id,
                "pane": p.id if p is not None else 0}

    def cmd_capture_pane(self, c, args):
        """``capture-pane {pane?, start?, end?, ansi?, last_output?}`` ->
        ``{pane, lines, cursor: [x, y], top, size, alt_screen}``: without
        the other arguments the visible rows as text. With them also
        ``{text, first, last, ansi, exit_status?, truncated?}``: lines
        ``start`` .. ``end`` (tmux numbers: 0 is the first visible row,
        negative lines are history, ``"-"`` is the oldest line or the last
        row), wrapped rows joined, ``ansi`` adds SGR styles; ``last_output``
        is the output of the last finished command (error ``no-marks`` when
        the shell sends no OSC 133 marks)."""
        return capture(self, c, args)

    def cmd_send_keys(self, c, args):
        """``send-keys {pane?, args?: [str], literal?}`` (each string a key
        name console_ui knows, else text; ``literal``: all text) or the
        older ``{pane?, keys?: [key names], text?: str}``: keys encoded with
        the pane's modes, text sent as it is -> ``{pane, bytes}``."""
        return send_keys(self, c, args)

    def cmd_subscribe(self, c, args):
        """``subscribe {events: ["output", "exit", "layout", "bell"], pane?}``
        (control connections that offered CAP_EXT): from now on the server
        sends EXT ``event`` messages (JSON) for those events."""
        if c.mode != "control":
            raise CmdError("failed", "only a control connection subscribes")
        if not c.caps & proto.CAP_EXT:
            raise CmdError("failed", "subscribing needs CAP_EXT in HELLO")
        ev = args.get("events", list(EVENTS))
        if (not isinstance(ev, list) or not ev
                or not all(isinstance(e, str) and e in EVENTS for e in ev)):
            raise CmdError("bad-args", "events must be a list of: %s" % ", ".join(EVENTS))
        pane = _int(args, "pane", lo=1)
        if pane is not None and self.find_pane(pane) is None:
            raise CmdError("no-such-pane", "no pane %d" % pane)
        return {"events": self.subs.subscribe(c, ev, pane)}

    def cmd_unsubscribe(self, c, args):
        """``unsubscribe {events?}``: none given, all."""
        ev = args.get("events")
        if ev is not None and (not isinstance(ev, list)
                               or not all(isinstance(e, str) for e in ev)):
            raise CmdError("bad-args", "events must be a list of event names")
        return {"events": self.subs.unsubscribe(c, ev)}


# ---- event subscriptions -------------------------------------------------------------

class _Sub(object):
    __slots__ = ("events", "pane", "out", "lost", "layouts")

    def __init__(self, events, pane):
        self.events = set(events)
        self.pane = pane
        self.out = {}                   # pane id -> next absolute line not yet sent
        self.lost = 0
        self.layouts = set()            # session ids changed since the last flush


class Subs(object):
    """The subscriptions of control connections. Costs nothing while there
    is none: the server's hooks test ``by`` first, and no timer is ever
    armed (layout events go out in the ``after_pass`` hook)."""

    def __init__(self, srv):
        self.srv = srv
        self.by = {}                    # client fd -> _Sub
        self.layout_subs = 0
        srv.loop.after_pass.append(self.flush)
        srv.on_client_gone.append(self.gone)

    # ---- (un)subscribing ----
    def subscribe(self, c, events, pane):
        sub = self.by.get(c.fd)
        if sub is None:
            sub = self.by[c.fd] = _Sub(events, pane)
        else:
            sub.events.update(events)
            sub.pane = pane
        if "output" in sub.events:
            for p in self.srv.ps.panes.values():
                if p.window is not None and p.id not in sub.out:
                    sub.out[p.id] = self._done(p, p.vt.top)
        return sorted(sub.events)

    def unsubscribe(self, c, events):
        sub = self.by.get(c.fd)
        if sub is None:
            return []
        if events is None:
            events = list(sub.events)
        sub.events.difference_update(events)
        if not sub.events:
            del self.by[c.fd]
            return []
        return sorted(sub.events)

    def gone(self, c):
        self.by.pop(c.fd, None)

    # ---- sending ----
    def _send(self, c, sub, obj):
        if c.closing or c.fd not in self.srv.clients:
            return
        if c.writer.queued > EVENT_QUEUE_MAX:
            sub.lost += 1
            return
        if sub.lost:
            n, sub.lost = sub.lost, 0
            self._raw(c, {"event": "lost", "count": n})
        self._raw(c, obj)

    def _raw(self, c, obj):
        body = json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        self.srv.send(c, proto.EXT, proto.encode_ext("event", body))

    def _clients(self, event, pane=None):
        srv = self.srv
        for fd, sub in list(self.by.items()):
            c = srv.clients.get(fd)
            if c is None:
                self.by.pop(fd, None)
                continue
            if event in sub.events and (pane is None or sub.pane is None or sub.pane == pane):
                yield c, sub

    # ---- hooks (called by the server) ----
    def pane_changed(self, p, bell):
        if bell:
            for c, sub in self._clients("bell", p.id):
                self._send(c, sub, {"event": "bell", "pane": p.id})
        for c, sub in self._clients("output", p.id):
            self._output(c, sub, p, False)

    def pane_exited(self, p, status):
        for c, sub in self._clients("output", p.id):
            self._output(c, sub, p, True)
        for c, sub in self._clients("exit", p.id):
            self._send(c, sub, {"event": "exit", "pane": p.id, "status": status})

    def layout_changed(self, s):
        for fd, sub in self.by.items():
            if "layout" in sub.events:
                sub.layouts.add(s.id)

    def flush(self):
        """After a pass: the layout events of the sessions that changed."""
        srv = self.srv
        for c, sub in self._clients("layout"):
            if not sub.layouts:
                continue
            ids, sub.layouts = sub.layouts, set()
            for sid in sorted(ids):
                s = next((x for x in srv.sessions if x.id == sid), None)
                if s is None:
                    self._send(c, sub, {"event": "layout", "session": sid, "gone": True})
                    continue
                self._send(c, sub, {
                    "event": "layout", "session": s.id, "name": s.name,
                    "active_window": s.active.id if s.active is not None else 0,
                    "windows": [window_row(s, w) for w in s.windows]})

    # ---- output lines ----
    @staticmethod
    def _done(p, nxt, final=False):
        """The absolute line below the last finished logical line of ``p``
        (the line the cursor is on is not finished; at the end of the
        pane's life it is, when it holds text)."""
        vt = p.vt
        if vt.modes.alt_screen:
            return nxt
        done = vt.top + vt.cy
        if final:
            texts = vt.text()
            if vt.cy < len(texts) and texts[vt.cy].strip():
                done += 1
        low = vt.history_first
        k = 0
        while done > low and k < 4096 and vt.row_wrapped(done - 1):
            done -= 1
            k += 1
        return done

    def _output(self, c, sub, p, final):
        vt = p.vt
        nxt = sub.out.get(p.id, 0)
        done = self._done(p, nxt, final)
        if done <= nxt:
            if done < nxt and not vt.modes.alt_screen:
                sub.out[p.id] = done        # the screen was cleared or the pane resized
            return
        first, count, skipped = nxt, done - nxt, 0
        if count > EVENT_LINES:
            skipped = count - EVENT_LINES
            first, count = done - EVENT_LINES, EVENT_LINES
        out = []
        size = 0
        for line, _rows, text in vt.logical_lines(first, count):
            t = visible(text.rstrip(" ")[:EVENT_LINE_MAX])
            out.append([line, t])
            size += len(t) + 8
            if size > EVENT_BYTES:
                skipped += done - (line + 1)
                done = line + 1
                break
        low = vt.history_first
        if nxt < low:
            skipped += low - nxt
        sub.out[p.id] = done
        self._send(c, sub, {"event": "output", "pane": p.id, "lines": out,
                            "skipped": skipped})

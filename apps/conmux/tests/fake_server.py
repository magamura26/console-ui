"""An in-process fake conmux server for the client tests.

It speaks the real protocol (``conmux.proto``) over a socket pair (or a
socket the test hands it): WELCOME, LAYOUT, PANE_ROWS frames encoded with
``cellcodec.encode_frame`` from scripted text grids, REPLY, and anything
else through ``send``. Everything the client sends is decoded and kept in
``got`` (``(type name, decoded)``), so a test can check it.

Two ways to drive it:

* synchronous (one thread): queue the server's messages, then let the
  client read them (``ClientApp.on_readable``), then ``take()`` what the
  client sent;
* threaded: ``expect(type, timeout)`` blocks until the client sent that
  message (the client runs ``App.run`` in the main thread).

It also stubs ``termios`` / ``tty`` where they do not exist (Windows), so
the console_ui keyboard module imports, and points ``XDG_*`` at temp dirs.
"""
import os
import socket
import sys
import tempfile
import types
from array import array

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules.setdefault("termios", types.ModuleType("termios"))
    sys.modules.setdefault("tty", types.ModuleType("tty"))

from console_ui import cellcodec  # noqa: E402

from conmux import proto as P  # noqa: E402

RED = (cellcodec.color_index(1), 0, cellcodec.BOLD, 0, 0)
BLUE_BG = (0, cellcodec.color_index(4), 0, 0, 0)


def isolate_env(test):
    """Fresh XDG_RUNTIME_DIR / XDG_STATE_HOME / XDG_CONFIG_HOME and no
    CONUI_CONFIG (a temporary file) for the duration of ``test`` (a TestCase)."""
    base = "/tmp" if os.path.isdir("/tmp") and os.name == "posix" else None
    d = tempfile.mkdtemp(prefix="cmx", dir=base)
    saved = {k: os.environ.get(k) for k in
             ("XDG_RUNTIME_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "CONUI_CONFIG",
              "CONMUX", "CONUI_NO_BELL")}
    for k, sub in (("XDG_RUNTIME_DIR", "run"), ("XDG_STATE_HOME", "state"),
                   ("XDG_CONFIG_HOME", "config")):
        p = os.path.join(d, sub)
        os.makedirs(p, mode=0o700)
        os.environ[k] = p
    # console_ui's config file (``bind-key``, the theme command save into it): a temporary one,
    # so a test never writes the user's (on Windows XDG_CONFIG_HOME does not reach it)
    os.environ["CONUI_CONFIG"] = os.path.join(d, "conui-config.json")
    os.environ.pop("CONMUX", None)
    os.environ["CONUI_NO_BELL"] = "1"

    def restore():
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    test.addCleanup(restore)
    return d


class FakePane(object):
    """A pane's grid on the fake server: rows of ``[glyphs, styles, gen]``
    as the emulator keeps them, a style table and the client's marks."""

    def __init__(self, pid, cols, rows):
        self.id = pid
        self.cols, self.height = cols, rows
        self.rows = [cellcodec.blank_row(cols) for _ in range(rows)]
        self.styles = [cellcodec.DEFAULT_STYLE]
        self.links = [""]           # OSC 8 targets, id = index (X7.10)
        self.link_mark = 1          # links the client has
        self.gen = 0
        self.epoch = 1
        self.top = 0
        self.cursor = (0, 0, True, 0)
        self.seen_gen = -1          # what the client has
        self.style_mark = 1
        self.top_seen = 0

    def style(self, st):
        if st not in self.styles:
            self.styles.append(st)
        return self.styles.index(st)

    def link(self, url):
        """The id of link ``url`` (made when new)."""
        if url not in self.links:
            self.links.append(url)
        return self.links.index(url)

    def write(self, y, text, x=0, style=cellcodec.DEFAULT_STYLE):
        """Write ``text`` (narrow characters) at ``(x, y)``."""
        sid = self.style(style)
        self.gen += 1
        row = self.rows[y]
        n = min(len(text), self.cols - x)
        row[0][x:x + n] = list(text[:n])
        row[1][x:x + n] = array(row[1].typecode, [sid] * n)
        row[2] = self.gen

    def fill(self, lines, style=cellcodec.DEFAULT_STYLE):
        """Every row from ``lines`` (padded with blanks)."""
        for y in range(self.height):
            t = lines[y] if y < len(lines) else ""
            self.write(y, t.ljust(self.cols)[:self.cols], 0, style)

    def scroll(self, k, new_lines=()):
        """``k`` lines scroll into history; ``new_lines`` fill the bottom."""
        self.gen += 1
        self.top += k
        del self.rows[:k]
        for i in range(k):
            r = cellcodec.blank_row(self.cols, self.gen)
            t = new_lines[i] if i < len(new_lines) else ""
            r[0][:len(t)] = list(t[:self.cols])
            self.rows.append(r)

    def text(self, y):
        return "".join(self.rows[y][0])

    def resize(self, cols, rows):
        self.cols, self.height = cols, rows
        self.rows = [cellcodec.blank_row(cols) for _ in range(rows)]
        self.epoch += 1
        self.seen_gen = -1

    def frame(self, full=False, ack=0, cursor=True):
        """The next frame for the client: a keyframe when ``full`` or when
        the client has nothing yet, else the rows changed since."""
        if full or self.seen_gen < 0:
            data = cellcodec.encode_frame(
                list(enumerate(self.rows)), epoch=self.epoch, gen=self.gen, top=self.top,
                ack=ack, full=True, size=(self.cols, self.height),
                cursor=self.cursor if cursor else None, styles=self.styles[1:],
                links=self.links[1:])
        else:
            if self.top > self.top_seen:
                shift = self.top - self.top_seen
                ys = set(range(max(0, self.height - shift), self.height))
            else:
                ys = set()
            ys.update(y for y, r in enumerate(self.rows) if r[2] > self.seen_gen)
            data = cellcodec.encode_frame(
                [(y, self.rows[y]) for y in sorted(ys)], epoch=self.epoch, gen=self.gen,
                top=self.top, ack=ack, size=(self.cols, self.height),
                cursor=self.cursor if cursor else None,
                styles=self.styles[self.style_mark:], style_base=self.style_mark,
                links=self.links[self.link_mark:], link_base=self.link_mark)
        self.seen_gen = self.gen
        self.top_seen = self.top
        self.style_mark = len(self.styles)
        self.link_mark = len(self.links)
        return data


def layout_obj(cols, rows, panes, tree, session="main", windows=None, active_window=1,
               active_pane=None, zoomed=0, flags=None, titles=None):
    """A LAYOUT dict with one window (id 1) holding ``tree``; ``panes`` are
    the pane ids; ``windows`` extra window dicts appended."""
    flags = flags or {}
    titles = titles or {}
    wins = [{"id": 1, "index": 0, "name": "bash",
             "active_pane": active_pane or panes[0], "zoomed": zoomed, "tree": tree,
             "floating": []}]
    plist = [{"id": p, "window": 1, "flags": flags.get(p, 0), "title": titles.get(p, "sh%d" % p)}
             for p in panes]
    for w in windows or ():
        wins.append(w)
        for p in w.get("_panes", ()):
            plist.append({"id": p, "window": w["id"], "flags": 0, "title": "w%d" % p})
        w.pop("_panes", None)
    return {"session": {"id": 1, "name": session}, "size": [cols, rows],
            "active_window": active_window, "windows": wins, "panes": plist}


def three_panes(cols, rows):
    """Pane 1 on the left, panes 2 (top) and 3 (bottom) on the right, one
    border column and one border row: ``(tree, rects)``."""
    lw = (cols - 1) // 2
    rx, rw = lw + 1, cols - lw - 1
    th = (rows - 1) // 2
    bh = rows - th - 1
    r1, r2, r3 = [0, 0, lw, rows], [rx, 0, rw, th], [rx, th + 1, rw, bh]
    tree = {"split": "h", "rect": [0, 0, cols, rows], "ratios": [0.5, 0.5],
            "children": [{"pane": 1, "rect": r1},
                         {"split": "v", "rect": [rx, 0, rw, rows], "ratios": [0.5, 0.5],
                          "children": [{"pane": 2, "rect": r2}, {"pane": 3, "rect": r3}]}]}
    return tree, {1: tuple(r1), 2: tuple(r2), 3: tuple(r3)}


def one_pane(cols, rows, pane=1):
    return {"pane": pane, "rect": [0, 0, cols, rows]}


class FakeServer(object):
    """See the module text. ``client_sock`` is the end the client uses
    (socket pair) unless a socket was given."""

    def __init__(self, sock=None):
        if sock is None:
            self.sock, self.client_sock = socket.socketpair()
        else:
            self.sock, self.client_sock = sock, None
        self.reader = P.Reader(self.sock, accept=P.CLIENT_TYPES)
        self.writer = P.Writer(self.sock)
        self.got = []               # (name, decoded) in arrival order
        self.panes = {}
        self.layout = None
        self.hello = None

    # ---- panes and frames --------------------------------------------------------
    def pane(self, pid, cols, rows):
        p = self.panes[pid] = FakePane(pid, cols, rows)
        return p

    def panes_from_layout(self, obj):
        """A FakePane per leaf of every window's tree, sized like its rect."""
        def walk(n):
            if n is None:
                return
            if "pane" in n:
                r = n["rect"]
                if n["pane"] not in self.panes:
                    self.pane(n["pane"], r[2], r[3])
                return
            for c in n["children"]:
                walk(c)
        for w in obj["windows"]:
            walk(w.get("tree"))
            for f in w.get("floating", ()):             # X7.1: the program's screen is the interior
                r = f["rect"]
                if f["pane"] not in self.panes:
                    self.pane(f["pane"], max(1, r[2] - 2), max(1, r[3] - 2))

    # ---- sending -----------------------------------------------------------------
    def send(self, mtype, payload=b""):
        self.writer.send(mtype, payload)
        while self.writer.pending:
            self.writer.flush()

    def welcome(self, info=None, version=P.PROTOCOL_VERSION, codec=P.CODEC_VERSION, caps=0):
        info = dict({"server": "fake", "pid": os.getpid(), "client_id": 1, "session": "main",
                     "ext": []}, **(info or {}))
        self.send(P.WELCOME, P.encode_welcome(version, codec, caps, info))

    def send_layout(self, obj):
        self.layout = obj
        self.send(P.LAYOUT, P.encode_layout(obj))

    def rows(self, pid, full=False, ack=0):
        self.send(P.PANE_ROWS, P.encode_pane_rows(pid, self.panes[pid].frame(full, ack)))

    def all_rows(self, full=True):
        for pid in sorted(self.panes):
            self.rows(pid, full)

    def reply(self, req, ok=True, result=None):
        self.send(P.REPLY, P.encode_reply(req, ok, result or ({} if ok else {"error": "failed"})))

    def attach_script(self, obj, fill=True):
        """WELCOME, LAYOUT and a keyframe for every pane of ``obj``; panes
        are filled with ``"pane N line Y"`` text when ``fill``."""
        self.panes_from_layout(obj)
        if fill:
            for pid, p in self.panes.items():
                p.fill(["pane %d line %d" % (pid, y) for y in range(p.height)])
        self.welcome()
        self.send_layout(obj)
        self.all_rows(True)

    # ---- receiving ---------------------------------------------------------------
    def take(self, timeout=0.0):
        """Decode what the client has sent so far (waiting up to ``timeout``
        seconds for the first frame); returns the new ``(name, decoded)``."""
        new = []
        self.sock.settimeout(timeout if timeout else 0.0)
        try:
            while True:
                got = False
                for mtype, payload in self.reader.read():
                    got = True
                    new.append((P.NAMES[mtype], P.decode(mtype, payload)))
                if not got or self.reader.eof:
                    break
                self.sock.settimeout(0.0)
        except (BlockingIOError, socket.timeout):
            pass
        for item in new:
            if item[0] == "HELLO":
                self.hello = item[1]
        self.got.extend(new)
        return new

    def expect(self, name, timeout=5.0):
        """Block until the client sent a message of type ``name``; returns
        its decoded form (earlier ones of other types stay in ``got``)."""
        import time
        end = time.monotonic() + timeout
        while True:
            for i, (n, d) in enumerate(self.got):
                if n == name:
                    del self.got[i]
                    return d
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("client sent no %s within %g s (got %r)"
                                     % (name, timeout, [n for n, _ in self.got]))
            self.take(min(left, 0.2))
            if self.reader.eof and not any(n == name for n, _ in self.got):
                raise AssertionError("client closed before sending %s" % name)

    def of(self, name):
        """Every received message of type ``name`` (decoded), oldest first."""
        return [d for n, d in self.got if n == name]

    def clear(self):
        del self.got[:]

    def close(self):
        for s in (self.sock, self.client_sock):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


# ---- the client side of a test ---------------------------------------------------

def make_client(test, cols=80, rows=25, obj=None, cfg=None, readonly=False, fill=True,
                session="main"):
    """``(app, fs)``: a ``ClientApp`` on a ``PipeTransport`` and its fake
    server. The server sent WELCOME, ``obj`` (default: three panes over the
    whole pane area) and a keyframe per pane; the client did its handshake
    and read them. Driven by hand (no ``App.run``): ``app.on_readable()``
    reads, ``compose(app)`` paints, ``fs.take()`` collects what was sent."""
    from console_ui.transport import PipeTransport
    from conmux.client_app import ClientApp
    from conmux.client_conn import Connection
    isolate_env(test)
    fs = FakeServer()
    test.addCleanup(fs.close)
    tp = PipeTransport(cols, rows)
    app = ClientApp(transport=tp, cfg={} if cfg is None else cfg, readonly=readonly)
    if obj is None:
        tree, _rects = three_panes(cols, rows - 1)
        obj = layout_obj(cols, rows - 1, [1, 2, 3], tree)
    fs.attach_script(obj, fill=fill)
    conn = Connection(fs.client_sock)
    conn.handshake(size=app.client_size(), session=session, readonly=readonly,
                   status_rows=1)
    app.conn = conn
    app.on_readable()
    fs.take()
    return app, fs


def compose(app):
    """Compose and render a frame (as a loop pass would); the Screen."""
    app.repaint()
    return app.screen


def row_text(scr, y, x0=0, x1=None):
    cols = scr.cols
    x1 = cols if x1 is None else x1
    return "".join(scr.ch[y * cols + x0:y * cols + x1])


def cell(scr, x, y):
    i = y * scr.cols + x
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def pump(app, fs=None):
    """Let the client read what the server sent; what it sent back."""
    app.on_readable()
    return fs.take() if fs is not None else None


def guard(app, secs=10.0):
    """Quit ``app``'s loop after ``secs`` whatever happens."""
    import threading
    t = threading.Timer(secs, lambda: app.post(app.quit))
    t.daemon = True
    t.start()
    return t

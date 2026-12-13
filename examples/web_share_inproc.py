#!/usr/bin/env python3
"""
web_share_inproc.py — host N conui apps in ONE process, one per browser tab.

Uses the runtime's Transport seam: ``WebSocketTransport`` writes the App's ANSI
frames to the socket and turns the browser's bytes into events with
``keyboard.decode_bytes`` — the same decoder the tty uses, so keys, SGR
mouse, bracketed paste, OSC 11 replies and focus reports all behave as on a
real terminal. No monkeypatching, no stdout proxy. Each connection runs
``build()`` (a factory, ``demo.build`` of the ``demo`` package by default)
and ``app.run()`` in its own thread.

    python3 examples/web_share_inproc.py                 # demo:build on :8701
    python3 examples/web_share_inproc.py --app demo:build --port 9001

Stdlib only; works anywhere Python runs (no pty needed). No TLS / auth:
bind to localhost or front it with a proxy.
"""
import argparse
import importlib
import json
import os
import queue
import socket
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, REPO)
import web_page  # noqa: E402
import wsproto  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui.transport import Transport  # noqa: E402


class WebSocketTransport(Transport):
    """Transport over one WebSocket: ANSI out as binary frames, browser
    bytes in through ``feed_bytes`` -> ``keyboard.decode_bytes``."""

    _WAKE = object()
    OSC11_QUERY = "\x1b]11;?\x1b\\"

    def __init__(self, sock, cols=80, rows=24):
        self.sock = sock
        self.cols, self.rows = int(cols), int(rows)
        self.events = queue.Queue()
        self.buf = bytearray()
        self._out = []
        self._bg = None
        self._bg_ready = threading.Event()
        self.closed = False

    # -- output (buffered per frame; flush sends one binary frame)
    def write(self, s):
        if s:
            self._out.append(s)

    def flush(self):
        if not self._out or self.closed:
            self._out = []
            return
        data = "".join(self._out).encode("utf-8")
        self._out = []
        try:
            wsproto.send(self.sock, data, wsproto.OP_BINARY)
        except OSError:
            self.closed = True
            self.events.put("EOF")

    # -- input
    def feed_bytes(self, data, flush=False):
        """Bytes from the browser: pick out an OSC 11 reply, decode the
        rest into events. ``flush`` resolves a trailing lone ESC."""
        self.buf.extend(data)
        bg, rest = keyboard.parse_bg_reply(bytes(self.buf))
        if bg is not None:
            self._bg = bg
            self._bg_ready.set()
            self.buf[:] = rest
        for ev in keyboard.decode_bytes(self.buf, flush=flush):
            self.events.put(ev)

    def resize(self, cols, rows):
        self.cols, self.rows = int(cols), int(rows)
        self.events.put(("RESIZE", self.cols, self.rows, None))

    def close(self):
        self.closed = True
        self.events.put("EOF")

    def wake(self):
        self.events.put(self._WAKE)

    def read_events(self, first_timeout):
        try:
            first = self.events.get(timeout=first_timeout)
        except queue.Empty:
            return []
        out = [] if first is self._WAKE else [first]
        while len(out) < keyboard.PUMP_MAX:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            if ev is not self._WAKE:
                out.append(ev)
        return out

    def size(self, fallback=None):
        return self.cols, self.rows

    def enter(self, hover=False, paste=False, focus=False, kitty=False):
        # Same requests the tty RawMode makes, built from its strings.
        rm = keyboard._PosixRawMode(fd=0, hover=hover, paste=paste, kitty=kitty, focus=focus)
        self.write(rm.enter_sequence())
        self.flush()

    def exit(self):
        self.write(keyboard._PosixRawMode.EXIT)
        self.flush()

    def bg_color(self):
        """Ask the page (OSC 11) and wait briefly for its reply."""
        if self._bg is None and not self.closed:
            self._bg_ready.clear()
            self.write(self.OSC11_QUERY)
            self.flush()
            self._bg_ready.wait(0.3)
        return self._bg


# --------------------------------------------------------------------------- #
def load_factory(spec):
    """``"module:function"`` -> callable. The module is imported from the
    repo root (``demo:build`` is ``build`` of the ``demo`` package)."""
    mod, _, fn = spec.partition(":")
    m = importlib.import_module(mod)
    return getattr(m, fn or "build")


#: Seconds the server waits, after its own close frame, for the peer to
#: answer or hang up before it closes the socket.
CLOSE_WAIT = 1.0


def reader_loop(transport, reader):
    """Socket -> transport until close. A partial escape sequence left in
    the decoder buffer is flushed after ESC_TIMEOUT of silence."""
    sock = reader.sock
    try:
        while not transport.closed:
            sock.settimeout(keyboard.ESC_TIMEOUT if transport.buf else None)
            try:
                op, payload = reader.next()
            except socket.timeout:
                transport.feed_bytes(b"", flush=True)
                continue
            if op == wsproto.OP_CLOSE:
                break
            if op == wsproto.OP_TEXT:
                transport.feed_bytes(payload)
            elif op == wsproto.OP_BINARY:
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(msg, dict) and msg.get("type") == "resize":
                    transport.resize(msg.get("cols", transport.cols), msg.get("rows", transport.rows))
    except OSError:
        pass
    finally:
        transport.close()


def wait_first_size(sock, min_cols, min_rows, timeout=3.0):
    """Read control messages until the first resize (default size on
    timeout). Returns ``(cols, rows, reader, early_text_bytes)``."""
    reader = wsproto.Reader(sock)
    sock.settimeout(timeout)
    early = b""
    try:
        while True:
            op, payload = reader.next()
            if op == wsproto.OP_CLOSE:
                return None
            if op == wsproto.OP_BINARY:
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(msg, dict) and msg.get("type") == "resize":
                    cols = max(int(msg.get("cols", 0) or 0), min_cols)
                    rows = max(int(msg.get("rows", 0) or 0), min_rows)
                    return cols, rows, reader, early
            elif op == wsproto.OP_TEXT:
                early += payload
    except (socket.timeout, OSError):
        return min_cols, min_rows, reader, early
    finally:
        sock.settimeout(None)


def run_app(sock, factory, min_cols, min_rows):
    """Handshake done: build the app on a WebSocketTransport and run it."""
    first = wait_first_size(sock, min_cols, min_rows)
    if first is None:
        return
    cols, rows, reader, early = first
    transport = WebSocketTransport(sock, cols, rows)
    app = factory()
    app.transport = transport
    if early:
        transport.feed_bytes(early)
    reading = threading.Thread(target=reader_loop, args=(transport, reader), daemon=True)
    reading.start()
    try:
        app.run()
    finally:
        transport.close()
        try:
            sock.sendall(wsproto.close_frame())
            # Close in order: our close frame, then our half of the stream,
            # then wait for the peer's answer (its close frame, or the end
            # of its stream) before the socket is closed. Closing while the
            # reader thread still waits in recv() resets the connection on
            # Windows, and the peer loses the close frame it had not read.
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        reading.join(CLOSE_WAIT)


def handle(sock, factory, min_cols, min_rows, bg):
    try:
        raw = wsproto.read_http_request(sock)
        if not raw:
            return
        method, path, headers = wsproto.parse_request(raw)
        if headers.get("upgrade", "").lower() == "websocket":
            resp = wsproto.handshake_response(headers)
            if resp is None:
                sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return
            sock.sendall(resp)
            run_app(sock, factory, min_cols, min_rows)
        elif method == "GET":
            sock.sendall(web_page.http_page(bg, min_cols, min_rows))
        else:
            sock.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
    except (OSError, ValueError):
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass


class Server:
    def __init__(self, host="127.0.0.1", port=8701, factory=None, min_cols=80,
                 min_rows=24, bg="#101014"):
        self.factory = factory or load_factory("demo:build")
        self.min_cols, self.min_rows, self.bg = int(min_cols), int(min_rows), bg
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, int(port)))
        self.sock.listen(8)
        self.host, self.port = self.sock.getsockname()[:2]
        self._stop = threading.Event()

    def serve_forever(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=handle, daemon=True,
                             args=(conn, self.factory, self.min_cols, self.min_rows, self.bg)).start()

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def close(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8701)
    ap.add_argument("--app", default="demo:build", help="module:factory returning an App")
    ap.add_argument("--cols", type=int, default=80, help="minimum columns")
    ap.add_argument("--rows", type=int, default=24, help="minimum rows")
    ap.add_argument("--bg", default="#101014")
    a = ap.parse_args(argv)
    srv = Server(a.host, a.port, load_factory(a.app), a.cols, a.rows, a.bg)
    print("conui web_share_inproc: http://%s:%d/  app %s" % (srv.host, srv.port, a.app))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()


if __name__ == "__main__":
    main()

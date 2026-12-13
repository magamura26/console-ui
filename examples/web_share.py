#!/usr/bin/env python3
"""
web_share.py — share any conui app (or any terminal program) as a web page.

The app runs *unchanged*
in a pseudo-terminal, one process per browser connection, and this server
bridges the pty's bytes to an xterm.js page over a WebSocket. Stdlib only.

    python3 examples/web_share.py                      # serves run_demo.py on :8700
    python3 examples/web_share.py --cmd "python3 run_demo.py --page forms" --port 9000
    python3 examples/web_share.py --cols 100 --rows 34 # size floors

Then open http://127.0.0.1:8700/ . The browser sends its size first; the
pty is created with TIOCSWINSZ already set so the app's first size poll
sees the real size, and later resizes are forwarded with SIGWINCH. The
page answers OSC 11 with its own background so ``App.intro_fade`` works.

No TLS and no authentication: bind to localhost (the default) or put a
reverse proxy in front. POSIX only (``pty.fork``).
"""
import argparse
import fcntl
import json
import os
import pty
import shlex
import signal
import socket
import struct
import sys
import termios
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import web_page  # noqa: E402
import wsproto  # noqa: E402

DEFAULT_CMD = [sys.executable or "python3", "run_demo.py"]
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------------------- #
# pty
# --------------------------------------------------------------------------- #
def set_winsize(fd, cols, rows):
    """TIOCSWINSZ on a pty fd (master or slave)."""
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", int(rows), int(cols), 0, 0))


def spawn_pty(argv, cols, rows, cwd=None, env=None):
    """Fork ``argv`` on a new pty sized ``cols`` x ``rows`` *before* exec, so
    the child's first ``get_terminal_size`` is right. Returns (pid, master_fd)."""
    pid, fd = pty.fork()
    if pid == 0:                                   # child
        try:
            set_winsize(0, cols, rows)
            e = dict(os.environ)
            e.setdefault("TERM", "xterm-256color")
            e.setdefault("COLORTERM", "truecolor")
            if env:
                e.update(env)
            if cwd:
                os.chdir(cwd)
            os.execvpe(argv[0], argv, e)
        finally:
            os._exit(127)
    set_winsize(fd, cols, rows)
    return pid, fd


def resize_pty(fd, pid, cols, rows):
    set_winsize(fd, cols, rows)
    try:
        os.kill(pid, signal.SIGWINCH)
    except OSError:
        pass


def _reap(pid):
    try:
        os.kill(pid, signal.SIGHUP)
    except OSError:
        pass
    for _ in range(20):
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
        except ChildProcessError:
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# one connection
# --------------------------------------------------------------------------- #
def parse_control(payload):
    """A browser control message (binary frame) -> dict, or None."""
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return msg if isinstance(msg, dict) else None


def clamp_size(msg, min_cols, min_rows):
    """``(cols, rows)`` from a resize message, floored at the minimums."""
    try:
        cols, rows = int(msg.get("cols", 0)), int(msg.get("rows", 0))
    except (TypeError, ValueError):
        cols = rows = 0
    return max(cols, min_cols), max(rows, min_rows)


def wait_first_size(reader, min_cols, min_rows, timeout=3.0):
    """Block until the browser's first resize message (or ``timeout``);
    returns ``(cols, rows)`` and the input bytes that arrived meanwhile."""
    reader.sock.settimeout(timeout)
    early = b""
    try:
        while True:
            op, payload = reader.next()
            if op == wsproto.OP_CLOSE:
                return None, early
            if op == wsproto.OP_BINARY:
                msg = parse_control(payload)
                if msg and msg.get("type") == "resize":
                    return clamp_size(msg, min_cols, min_rows), early
            elif op == wsproto.OP_TEXT:
                early += payload
    except (socket.timeout, OSError):
        return (min_cols, min_rows), early
    finally:
        reader.sock.settimeout(None)


def bridge(sock, argv, min_cols, min_rows, cwd=None):
    """Handshake done: run ``argv`` in a pty and pump both directions until
    either side closes."""
    reader = wsproto.Reader(sock)
    size, early = wait_first_size(reader, min_cols, min_rows)
    if size is None:
        return
    pid, fd = spawn_pty(argv, size[0], size[1], cwd=cwd)
    done = threading.Event()

    def pty_to_ws():
        try:
            while not done.is_set():
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                wsproto.send(sock, data, wsproto.OP_BINARY)
        except OSError:
            pass
        finally:
            done.set()
            try:
                sock.sendall(wsproto.close_frame())
            except OSError:
                pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    t = threading.Thread(target=pty_to_ws, daemon=True)
    t.start()
    try:
        if early:
            os.write(fd, early)
        while not done.is_set():
            op, payload = reader.next()
            if op == wsproto.OP_CLOSE:
                break
            if op == wsproto.OP_TEXT:
                os.write(fd, payload)
            elif op == wsproto.OP_BINARY:
                msg = parse_control(payload)
                if msg and msg.get("type") == "resize":
                    cols, rows = clamp_size(msg, min_cols, min_rows)
                    resize_pty(fd, pid, cols, rows)
    except OSError:
        pass
    finally:
        done.set()
        _reap(pid)
        try:
            os.close(fd)
        except OSError:
            pass


def handle(sock, argv, min_cols, min_rows, bg, cwd=None):
    """Serve the page on ``/``, the WebSocket on ``/ws``."""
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
            bridge(sock, argv, min_cols, min_rows, cwd=cwd)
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


# --------------------------------------------------------------------------- #
# server
# --------------------------------------------------------------------------- #
class Server:
    """Listening socket + accept loop in a daemon thread (``start()``), or
    ``serve_forever()`` in the caller's thread."""

    def __init__(self, host="127.0.0.1", port=8700, argv=None, min_cols=80,
                 min_rows=24, bg="#101014", cwd=None):
        self.argv = list(argv or DEFAULT_CMD)
        self.min_cols, self.min_rows, self.bg = int(min_cols), int(min_rows), bg
        self.cwd = cwd or REPO
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, int(port)))
        self.sock.listen(8)
        self.host, self.port = self.sock.getsockname()[:2]
        self._stop = threading.Event()
        self._thread = None

    def serve_forever(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=handle, daemon=True,
                             args=(conn, self.argv, self.min_cols, self.min_rows,
                                   self.bg, self.cwd)).start()

    def start(self):
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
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
    ap.add_argument("--port", type=int, default=8700)
    ap.add_argument("--cmd", default=None,
                    help="command to run per connection (default: python3 run_demo.py)")
    ap.add_argument("--cols", type=int, default=80, help="minimum columns")
    ap.add_argument("--rows", type=int, default=24, help="minimum rows")
    ap.add_argument("--bg", default="#101014", help="page background (#rrggbb)")
    a = ap.parse_args(argv)
    cmd = shlex.split(a.cmd) if a.cmd else DEFAULT_CMD
    srv = Server(a.host, a.port, cmd, a.cols, a.rows, a.bg)
    print("conui web_share: http://%s:%d/  running %s" % (srv.host, srv.port, " ".join(cmd)))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()


if __name__ == "__main__":
    main()

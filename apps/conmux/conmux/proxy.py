"""``conmux proxy`` (X7.13): the remote half of ``conmux attach --ssh``.

Copies standard input to the server's Unix socket and the socket to standard
output, byte for byte, until either side closes. ``ssh host conmux proxy``
therefore carries the conmux protocol over the ssh channel and nothing else:
sshd keeps the port and all authentication, conmux opens no network port. The
proxy runs as the logged-in user, so the server's ``SO_PEERCRED`` check holds
unchanged.

Standard library plus ``conmux.paths``: no UI module, no emulator, no
protocol parsing (the proxy never looks inside a frame). Event driven with
``poll`` (it blocks without a timeout when nothing moves; no sleep, no timer).
Standard output carries protocol bytes and nothing else: ``sys.stdout`` is
pointed at standard error before anything runs, and every message goes to
standard error.

Back pressure: one side is read only while less than ``HIGH`` bytes wait to be
written to the other, so a slow link slows the server's writes (its own slow
client rules apply) instead of piling up here.
"""
import errno
import os
import select
import socket
import stat
import sys

from conmux import paths

__all__ = ["run", "pump"]

#: Bytes read at once.
CHUNK = 256 * 1024
#: Stop reading one side while this much is queued for the other.
HIGH = 256 * 1024
#: Largest write to a pipe: PIPE_BUF bytes never block once ``poll`` says the
#: pipe is writable, and the descriptor is left in blocking mode (it may be
#: shared with other processes).
PIPE_WRITE = 4096

_RESET = (errno.ECONNRESET, errno.EPIPE, errno.ENOTCONN, errno.ECONNABORTED)


class _Out(object):
    """Writes to a descriptor without ever blocking: a socket with
    ``MSG_DONTWAIT``, a pipe or file in pieces of ``PIPE_WRITE``."""

    def __init__(self, fd):
        self.fd = fd
        self.sock = None
        try:
            if stat.S_ISSOCK(os.fstat(fd).st_mode):
                self.sock = socket.socket(fileno=os.dup(fd))
        except (OSError, ValueError):
            self.sock = None

    def write(self, view):
        """Bytes taken (0: not now); OSError for a closed or broken sink."""
        try:
            if self.sock is not None:
                return self.sock.send(view[:CHUNK], socket.MSG_DONTWAIT)
            return os.write(self.fd, view[:PIPE_WRITE])
        except (BlockingIOError, InterruptedError):
            return 0

    def close(self):
        if self.sock is not None:
            self.sock.close()


class _Queue(object):
    """Bytes waiting to be written; cheap partial consumption."""

    def __init__(self):
        self.buf = bytearray()
        self.off = 0

    def __len__(self):
        return len(self.buf) - self.off

    def add(self, data):
        if self.off and self.off >= len(self.buf) // 2:
            del self.buf[:self.off]
            self.off = 0
        self.buf += data

    def view(self):
        return memoryview(self.buf)[self.off:]

    def took(self, n):
        self.off += n
        if self.off >= len(self.buf):
            self.buf = bytearray()
            self.off = 0


def pump(rfd, wfd, sock):
    """Copy ``rfd`` to ``sock`` and ``sock`` to ``wfd`` until one side
    closes; what the other side was owed is written first. Returns 0 when a
    side closed cleanly, 1 after an I/O error (message on standard error)."""
    sock.setblocking(False)
    out = _Out(wfd)
    to_sock, to_out = _Queue(), _Queue()
    sfd = sock.fileno()
    poll = select.poll()
    registered = {}
    in_eof = sock_eof = False
    status = 0

    def want(fd, mask):
        old = registered.get(fd)
        if old == mask:
            return
        if mask == 0:
            if old is not None:
                poll.unregister(fd)
                del registered[fd]
        elif old is None:
            poll.register(fd, mask)
            registered[fd] = mask
        else:
            poll.modify(fd, mask)
            registered[fd] = mask

    try:
        while True:
            if in_eof and (sock_eof or not len(to_sock)):
                break                       # the client went away; its last bytes are in
            if sock_eof and not len(to_out):
                break                       # the server went away; its last bytes are out
            want(rfd, select.POLLIN if (not in_eof and not sock_eof and len(to_sock) < HIGH) else 0)
            smask = 0
            if not sock_eof and not in_eof and len(to_out) < HIGH:
                smask |= select.POLLIN
            if len(to_sock) and not sock_eof:
                smask |= select.POLLOUT
            want(sfd, smask)
            want(wfd, select.POLLOUT if len(to_out) and not in_eof else 0)
            try:
                events = poll.poll()
            except InterruptedError:
                continue
            for fd, ev in events:
                if fd == rfd:
                    try:
                        data = os.read(rfd, CHUNK)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        data = b""
                    if data:
                        to_sock.add(data)
                    else:
                        in_eof = True
                    continue
                if fd == sfd:
                    if ev & (select.POLLIN | select.POLLHUP | select.POLLERR):
                        try:
                            data = sock.recv(CHUNK)
                        except (BlockingIOError, InterruptedError):
                            data = None
                        except OSError:
                            data = b""
                        if data:
                            to_out.add(data)
                        elif data is not None:
                            sock_eof = True
                    if len(to_sock) and not sock_eof and ev & select.POLLOUT:
                        try:
                            n = sock.send(to_sock.view()[:CHUNK])
                        except (BlockingIOError, InterruptedError):
                            n = 0
                        except OSError as e:
                            if e.errno not in _RESET:
                                sys.stderr.write("conmux proxy: server socket: %s\n" % (e.strerror or e))
                                status = 1
                            sock_eof = True
                            to_sock = _Queue()
                            n = 0
                        to_sock.took(n)
                    continue
                if fd == wfd and len(to_out):
                    try:
                        n = out.write(to_out.view())
                    except OSError:
                        return status or 0      # the reader of our stdout went away
                    to_out.took(n)
    finally:
        out.close()
    return status


def _connect(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
    except BaseException:
        s.close()
        raise
    return s


def run(server, start=False):
    """``conmux proxy -L SERVER [--start]``: returns the exit status."""
    real_stdout = sys.stdout
    sys.stdout = sys.stderr                 # a stray print must not enter the protocol stream
    try:
        try:
            path = paths.socket_path(server)
            try:
                sock = _connect(path)
            except OSError as e:
                if e.errno not in (errno.ENOENT, errno.ECONNREFUSED) or not start:
                    if e.errno in (errno.ENOENT, errno.ECONNREFUSED):
                        sys.stderr.write("conmux proxy: no server running on %s\n" % path)
                    else:
                        sys.stderr.write("conmux proxy: %s: %s\n" % (path, e.strerror or e))
                    return 1
                from conmux import server as _server
                _server.start(server)
                sock = _connect(path)
        except paths.PathError as e:
            sys.stderr.write("conmux proxy: %s\n" % e)
            return 1
        except OSError as e:
            sys.stderr.write("conmux proxy: %s\n" % (e.strerror or e))
            return 1
        try:
            return pump(0, 1, sock)
        finally:
            sock.close()
    finally:
        sys.stdout = real_stdout

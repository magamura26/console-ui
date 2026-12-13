"""
wsproto.py — a minimal RFC 6455 WebSocket server side, stdlib only.

Enough for one browser tab talking to one terminal: the HTTP upgrade
handshake, frame encode/decode for text, binary, ping/pong and close, and a
tiny blocking reader over a socket. No extensions, no fragment reassembly
beyond concatenating continuation frames, no TLS (put it behind a reverse
proxy for that). Shared by ``web_share.py`` and ``web_share_inproc.py``;
the pure functions are unit-tested in ``tests/test_examples_web_share.py``.
"""
import base64
import hashlib
import os
import struct

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


# --------------------------------------------------------------------------- #
# handshake
# --------------------------------------------------------------------------- #
def parse_request(data):
    """Split a raw HTTP request (bytes, up to and including the blank line)
    into ``(method, path, headers)`` with lower-cased header names."""
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    method, path = (lines[0].split(" ") + ["", ""])[:2]
    headers = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, path, headers


def accept_key(key):
    """``Sec-WebSocket-Accept`` for a client's ``Sec-WebSocket-Key``."""
    return base64.b64encode(hashlib.sha1(key.strip().encode("ascii") + GUID).digest()).decode("ascii")


def handshake_response(headers):
    """The 101 response bytes for an upgrade request's headers, or None when
    the request is not a WebSocket upgrade."""
    if headers.get("upgrade", "").lower() != "websocket":
        return None
    key = headers.get("sec-websocket-key")
    if not key:
        return None
    return ("HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % accept_key(key)).encode("ascii")


def client_handshake(host, path="/", key=None):
    """Request bytes a client sends (used by the tests). Returns
    ``(request_bytes, expected_accept)``."""
    key = key or base64.b64encode(os.urandom(16)).decode("ascii")
    req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
           "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
           "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, key)).encode("ascii")
    return req, accept_key(key)


# --------------------------------------------------------------------------- #
# frames
# --------------------------------------------------------------------------- #
def encode_frame(payload, opcode=OP_TEXT, fin=True, mask=None):
    """One frame. ``payload`` is bytes (str is UTF-8 encoded). Servers send
    unmasked; ``mask`` (4 bytes) masks, as a client must."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    head = bytearray([(0x80 if fin else 0) | (opcode & 0x0F)])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head.append(mbit | n)
    elif n < 65536:
        head.append(mbit | 126)
        head += struct.pack(">H", n)
    else:
        head.append(mbit | 127)
        head += struct.pack(">Q", n)
    if mask:
        head += mask
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(head) + payload


def decode_frame(buf):
    """Decode the frame at the front of ``buf`` (bytes-like). Returns
    ``(fin, opcode, payload, consumed)`` or None when the buffer does not yet
    hold a whole frame. Unmasks client frames."""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    n = b1 & 0x7F
    pos = 2
    if n == 126:
        if len(buf) < 4:
            return None
        n = struct.unpack(">H", bytes(buf[2:4]))[0]
        pos = 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n = struct.unpack(">Q", bytes(buf[2:10]))[0]
        pos = 10
    mask = None
    if masked:
        if len(buf) < pos + 4:
            return None
        mask = bytes(buf[pos:pos + 4])
        pos += 4
    if len(buf) < pos + n:
        return None
    payload = bytes(buf[pos:pos + n])
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload, pos + n


def close_frame(code=1000, reason=""):
    return encode_frame(struct.pack(">H", code) + reason.encode("utf-8"), OP_CLOSE)


# --------------------------------------------------------------------------- #
# socket helpers
# --------------------------------------------------------------------------- #
def read_http_request(sock, limit=65536):
    """Read until the blank line; returns the raw bytes (b"" on EOF)."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            return b""
        data += chunk
        if len(data) > limit:
            raise ValueError("request too large")
    return data


def serve_handshake(sock):
    """Perform the server side of the handshake on an accepted socket.
    Returns ``(path, headers)``, or raises ValueError (a 400 is sent)."""
    raw = read_http_request(sock)
    if not raw:
        raise ValueError("closed before handshake")
    method, path, headers = parse_request(raw)
    resp = handshake_response(headers)
    if method != "GET" or resp is None:
        sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        raise ValueError("not a websocket upgrade")
    sock.sendall(resp)
    return path, headers


class Reader:
    """Blocking message reader over a socket: ``next()`` returns
    ``(opcode, payload)`` for text/binary (continuations joined), answers
    pings itself, and returns ``(OP_CLOSE, payload)`` on close / EOF."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = bytearray()
        self._frag = None

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            return False
        self.buf.extend(chunk)
        return True

    def next(self):
        while True:
            fr = decode_frame(self.buf)
            if fr is None:
                if not self._fill():
                    return OP_CLOSE, b""
                continue
            fin, op, payload, used = fr
            del self.buf[:used]
            if op == OP_PING:
                try:
                    self.sock.sendall(encode_frame(payload, OP_PONG))
                except OSError:
                    return OP_CLOSE, b""
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                return OP_CLOSE, payload
            if op == OP_CONT:
                if self._frag is None:
                    continue                      # stray continuation
                self._frag[1].extend(payload)
                if fin:
                    op0, data = self._frag
                    self._frag = None
                    return op0, bytes(data)
                continue
            if not fin:
                self._frag = (op, bytearray(payload))
                continue
            return op, payload


def send(sock, payload, opcode=None):
    """Send one message: str as text, bytes as binary unless ``opcode``."""
    if opcode is None:
        opcode = OP_TEXT if isinstance(payload, str) else OP_BINARY
    sock.sendall(encode_frame(payload, opcode))

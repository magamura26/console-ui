"""The conmux wire protocol: framing, the message catalogue, the handshake and
non-blocking I/O helpers. Spec: ``apps/conmux/docs/protocol.md``.

Standard library only. The server, the PTY host's parent and the CLI load it;
it imports nothing from console_ui (cell frames pass through as bytes).

Frame on the wire::

    [u32 length][u8 type][payload]      little-endian; length = payload bytes

``length`` counts the payload only (not the 5 header bytes) and is checked
against ``MAX_PAYLOAD`` (16 MiB) before anything is allocated.

Every decoder takes a bytes-like payload (``bytes``, ``bytearray`` or the
``memoryview`` a ``Reader`` yields), validates it completely and raises
``ProtocolError`` (a ``ValueError``) on anything malformed; no other exception
escapes a decoder. Encoders return the payload as ``bytes`` (PANE_ROWS and
SCROLLBACK_PAGE also have a ``*_parts`` form that returns a short prefix and
the frame unchanged, for ``Writer.send(type, *parts)`` without copying).

    w = Writer(sock)                         # non-blocking socket or fd
    w.send(INPUT, encode_input(3, 17, "CTRL_RIGHT"))
    w.send(PANE_ROWS, *pane_rows_parts(3, frame))
    if w.pending: ...                        # select for EVENT_WRITE, then w.flush()

    r = Reader(sock, accept=CLIENT_TYPES)
    for mtype, payload in r.read():          # payload valid until the next step
        pane, seq, event = decode_input(payload)
    if r.eof: ...
"""
import collections
import itertools
import json
import os
import re
import struct

__all__ = [
    "PROTOCOL_VERSION", "PROTOCOL_MIN", "CODEC_VERSION", "MAGIC",
    "HEADER", "HEADER_SIZE", "MAX_PAYLOAD",
    "HELLO", "RESIZE", "INPUT", "COMMAND", "SCROLLBACK_REQ", "DETACH",
    "WELCOME", "LAYOUT", "PANE_ROWS", "TITLE", "BELL", "TOAST", "PANE_EXIT",
    "SCROLLBACK_PAGE", "STATS", "REPLY", "CLIPBOARD", "ERROR", "EXT",
    "NAMES", "CLIENT_TYPES", "SERVER_TYPES",
    "CAP_STATS", "CAP_EXT", "CAP_FOCUS", "CAP_FLOATING", "CAP_OVERVIEW",
    "CAP_REPLAY", "CAP_FS", "CAP_JOBS", "CAPS_ALL",
    "PF_ZOOMED", "PF_RECORDING", "PF_DEAD", "PF_SYNC", "PF_ACTIVITY",
    "PF_SILENCE", "PF_FLOATING", "PF_MOUSE", "PF_ALTSCREEN",
    "PF_BRACKETED_PASTE", "PF_REPLAY", "PF_READONLY",
    "E_PROTOCOL", "E_VERSION", "E_CODEC", "E_DENIED", "E_SHUTDOWN",
    "E_NO_SESSION", "E_INTERNAL", "E_DETACHED",
    "IN_KEY", "IN_MOUSE", "IN_PASTE", "IN_FOCUS", "MOUSE_KINDS",
    "SB_PAGE", "SB_SEARCH", "SB_MARKS", "SB_REGEX", "SB_ICASE", "SB_BACKWARD",
    "MAX_PAGE_LINES", "MAX_HITS", "MAX_TEXT", "MAX_CLIPBOARD",
    "TOAST_INFO", "TOAST_WARN", "TOAST_ERROR",
    "SPAWN_COMMANDS", "PASSENV", "client_env", "spawn_args",
    "ProtocolError", "UnknownMessage", "Refused",
    "pack", "decode", "DECODERS",
    "encode_hello", "decode_hello", "accept_hello",
    "encode_welcome", "decode_welcome", "check_welcome",
    "encode_resize", "decode_resize",
    "encode_input", "decode_input",
    "encode_command", "decode_command",
    "encode_page_req", "encode_search_req", "encode_marks_req",
    "decode_scrollback_req",
    "encode_detach", "decode_detach",
    "encode_layout", "decode_layout",
    "pane_rows_parts", "encode_pane_rows", "decode_pane_rows",
    "encode_title", "decode_title",
    "encode_bell", "decode_bell",
    "encode_toast", "decode_toast",
    "encode_pane_exit", "decode_pane_exit",
    "scrollback_page_parts", "encode_scrollback_page", "decode_scrollback_page",
    "encode_stats", "decode_stats",
    "encode_reply", "decode_reply",
    "encode_clipboard", "decode_clipboard",
    "encode_error", "decode_error",
    "encode_ext", "decode_ext",
    "Reader", "Writer",
]

# ---- framing -------------------------------------------------------------------

PROTOCOL_VERSION = 1          # highest version this module speaks
PROTOCOL_MIN = 1              # lowest version this module speaks
CODEC_VERSION = 1             # cellcodec format version carried in PANE_ROWS
MAGIC = b"cmux"
HEADER = struct.Struct("<IB")  # payload length, message type
HEADER_SIZE = HEADER.size      # 5
MAX_PAYLOAD = 16 * 1024 * 1024

# ---- message types -------------------------------------------------------------
# client -> server
HELLO = 0x01
RESIZE = 0x02
INPUT = 0x03
COMMAND = 0x04
SCROLLBACK_REQ = 0x05
DETACH = 0x06
# server -> client
WELCOME = 0x41
LAYOUT = 0x42
PANE_ROWS = 0x43
TITLE = 0x44
BELL = 0x45
TOAST = 0x46
PANE_EXIT = 0x47
SCROLLBACK_PAGE = 0x48
STATS = 0x49
REPLY = 0x4A
CLIPBOARD = 0x4B
# both directions
ERROR = 0x7E
EXT = 0x7F

NAMES = {
    HELLO: "HELLO", RESIZE: "RESIZE", INPUT: "INPUT", COMMAND: "COMMAND",
    SCROLLBACK_REQ: "SCROLLBACK_REQ", DETACH: "DETACH",
    WELCOME: "WELCOME", LAYOUT: "LAYOUT", PANE_ROWS: "PANE_ROWS",
    TITLE: "TITLE", BELL: "BELL", TOAST: "TOAST", PANE_EXIT: "PANE_EXIT",
    SCROLLBACK_PAGE: "SCROLLBACK_PAGE", STATS: "STATS", REPLY: "REPLY",
    CLIPBOARD: "CLIPBOARD", ERROR: "ERROR", EXT: "EXT",
}
#: Types a server accepts (pass as ``Reader(accept=...)`` on the server side).
CLIENT_TYPES = frozenset((HELLO, RESIZE, INPUT, COMMAND, SCROLLBACK_REQ,
                          DETACH, ERROR, EXT))
#: Types a client accepts.
SERVER_TYPES = frozenset((WELCOME, LAYOUT, PANE_ROWS, TITLE, BELL, TOAST,
                          PANE_EXIT, SCROLLBACK_PAGE, STATS, REPLY, CLIPBOARD,
                          ERROR, EXT))

# ---- capability flags (HELLO offers, WELCOME answers the intersection) ---------
CAP_STATS = 0x01      # client wants STATS pushes (X7.12)
CAP_EXT = 0x02        # peer handles EXT messages (names listed in info["ext"])
CAP_FOCUS = 0x04      # client sends focus INPUT events
CAP_FLOATING = 0x08   # client draws floating panes in LAYOUT (X7.1)
CAP_OVERVIEW = 0x10   # client shows the live-thumbnail overview (X7.11)
CAP_REPLAY = 0x20     # client shows replay panes (rewind, recordings; X6)
CAP_FS = 0x40         # peer speaks the file-system messages FS_* (F1)
CAP_JOBS = 0x80       # peer speaks the job messages JOB_* (F2)
CAPS_ALL = 0xFF

# ---- per-pane flags in LAYOUT --------------------------------------------------
PF_ZOOMED = 0x001
PF_RECORDING = 0x002
PF_DEAD = 0x004             # process exited, pane kept (remain-on-exit)
PF_SYNC = 0x008             # synchronized input group (X7.6)
PF_ACTIVITY = 0x010         # activity monitor fired (X7.5)
PF_SILENCE = 0x020          # silence monitor fired (X7.5)
PF_FLOATING = 0x040         # floating pane (X7.1)
PF_MOUSE = 0x080            # the pane's program asked for mouse reports
PF_ALTSCREEN = 0x100        # the pane is on the alternate screen
PF_BRACKETED_PASTE = 0x200  # the pane has bracketed paste on (X7.10)
PF_REPLAY = 0x400           # read-only replay pane (X6.2, X6.4)
PF_READONLY = 0x800         # input to this pane is dropped

# ---- ERROR codes (connection level; the sender closes after an ERROR) ----------
E_PROTOCOL = 1     # malformed frame, unknown or unexpected type
E_VERSION = 2      # no common protocol version
E_CODEC = 3        # no common cellcodec version
E_DENIED = 4       # peer not allowed (uid, nested attach ...)
E_SHUTDOWN = 5     # server exits (kill-server, upgrade that drops the version)
E_NO_SESSION = 6   # attach target does not exist
E_INTERNAL = 7
E_DETACHED = 8     # another client detached this one (detach-client)

# ---- INPUT kinds ---------------------------------------------------------------
IN_KEY = 0
IN_MOUSE = 1
IN_PASTE = 2
IN_FOCUS = 3
MOUSE_KINDS = ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG", "MOUSE_WHEEL_UP",
               "MOUSE_WHEEL_DOWN", "MOUSE_MOVE")
_MOUSE_CODE = {k: i for i, k in enumerate(MOUSE_KINDS)}

# ---- SCROLLBACK_REQ ------------------------------------------------------------
SB_PAGE = 0
SB_SEARCH = 1
SB_MARKS = 2
SB_REGEX = 0x01
SB_ICASE = 0x02
SB_BACKWARD = 0x04
_SB_FLAGS = 0x07
MAX_PAGE_LINES = 4096
MAX_MARK_LINES = 1 << 24
MAX_HITS = 10000
MAX_PATTERN = 4096

TOAST_INFO = 0
TOAST_WARN = 1
TOAST_ERROR = 2

MAX_KEY = 64           # bytes of a key name
MAX_TEXT = 4096        # bytes of a title, toast, error message
MAX_CLIPBOARD = 100 * 1024
MAX_ID = (1 << 32) - 1
MAX_SIZE = 4096        # cols, rows of a client
_U64 = (1 << 64) - 1

# ---- commands ------------------------------------------------------------------
#: Commands that start a process; their args must carry ``cwd`` and ``env``.
SPAWN_COMMANDS = frozenset(("new", "new-window", "split", "apply-layout", "restore",
                            "float", "popup"))
#: Variables a client passes to a pane it spawns (plus every ``LC_*``).
PASSENV = ("DISPLAY", "WAYLAND_DISPLAY", "SSH_AUTH_SOCK", "SSH_CONNECTION",
           "LANG")
MAX_ENV = 1024
_CMD_RE = re.compile(r"\A[a-z][a-z0-9-]{0,63}\Z")
_EXT_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_ENV_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")


# ---- errors --------------------------------------------------------------------

class ProtocolError(ValueError):
    """A malformed frame or message. The connection should be closed."""


class UnknownMessage(ProtocolError):
    """A frame whose type is unknown, or not accepted in this direction.
    ``msg_type`` is the type byte; ``known`` tells which of the two."""

    def __init__(self, msg_type, known=False):
        self.msg_type = msg_type
        self.known = known
        if known:
            text = "unexpected message %s (0x%02x) in this direction" % (NAMES[msg_type], msg_type)
        else:
            text = "unknown message type 0x%02x" % msg_type
        ProtocolError.__init__(self, text)


class Refused(ProtocolError):
    """The handshake failed: send ``encode_error(e.code, e.message,
    e.details)`` (server side) and close. Raised by ``accept_hello`` and
    ``check_welcome`` (there it carries the peer's ERROR)."""

    def __init__(self, code, message, details=None):
        self.code = code
        self.message = message
        self.details = details or {}
        ProtocolError.__init__(self, message)

    def payload(self):
        return encode_error(self.code, self.message, self.details)


# ---- primitives ----------------------------------------------------------------

_SMALL = [bytes((i,)) for i in range(128)]


def _vb(n):
    """Unsigned LEB128 of ``n`` (0 to 2**64-1) as bytes."""
    if type(n) is not int:
        raise ProtocolError("varint must be an int: %r" % (n,))
    if 0 <= n < 0x80:
        return _SMALL[n]
    if not 0 <= n <= _U64:
        raise ProtocolError("varint out of range: %r" % (n,))
    out = bytearray()
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _uv(mv, p):
    """Varint at ``p`` -> (value, next p). Minimal form, at most 10 bytes,
    below 2**64. IndexError past the end (turned into ProtocolError)."""
    b = mv[p]
    if b < 0x80:
        return b, p + 1
    v = b & 0x7F
    shift = 7
    p += 1
    while True:
        b = mv[p]
        p += 1
        v |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
        if shift > 63:
            raise ProtocolError("varint longer than 10 bytes")
    if b == 0:
        raise ProtocolError("varint not in minimal form")
    if v > _U64:
        raise ProtocolError("varint above 2**64-1")
    return v, p


def _zz(n):
    return n << 1 if n >= 0 else ((-n) << 1) - 1


def _unzz(z):
    return z >> 1 if not z & 1 else -((z + 1) >> 1)


def _isint(v):
    return type(v) is int


def _check_id(v, what, zero=False):
    if not _isint(v) or not (0 if zero else 1) <= v <= MAX_ID:
        raise ProtocolError("bad %s: %r" % (what, v))
    return v


def _text(s, limit, what, errors="strict"):
    if not isinstance(s, str):
        raise ProtocolError("%s must be str" % what)
    try:
        b = s.encode("utf-8", errors)
    except UnicodeError:
        raise ProtocolError("%s is not encodable as UTF-8" % what) from None
    if len(b) > limit:
        raise ProtocolError("%s longer than %d bytes" % (what, limit))
    return b


def _take(mv, p, n):
    end = p + n
    if end > len(mv):
        raise ProtocolError("truncated")
    return mv[p:end], end


def _utf8(mv, limit, what):
    if len(mv) > limit:
        raise ProtocolError("%s longer than %d bytes" % (what, limit))
    return bytes(mv).decode("utf-8")


def _end(mv, p):
    if p != len(mv):
        raise ProtocolError("%d trailing bytes" % (len(mv) - p))


def _reject_constant(name):
    raise ProtocolError("JSON constant %s not allowed" % name)


def _jdump(obj):
    """Compact JSON, ASCII only (so surrogate-escaped paths survive)."""
    try:
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=True,
                          allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError) as e:
        raise ProtocolError("not JSON-serialisable: %s" % e) from None


def _jload(mv):
    """A JSON object (dict) from ``mv``; empty means ``{}``."""
    if not len(mv):
        return {}
    obj = json.loads(bytes(mv).decode("utf-8"), parse_constant=_reject_constant)
    if not isinstance(obj, dict):
        raise ProtocolError("JSON payload must be an object")
    return obj


def _decoder(fn):
    """Wrap a decoder body ``fn(mv)``: bytes-like in, ProtocolError only out."""
    def decode_(payload):
        try:
            return fn(memoryview(payload))
        except ProtocolError:
            raise
        except (IndexError, ValueError, TypeError, KeyError, AttributeError,
                OverflowError, RecursionError, struct.error) as e:
            raise ProtocolError("%s: %s" % (fn.__name__.lstrip("_"), e)) from None
    decode_.__name__ = fn.__name__.lstrip("_")
    decode_.__doc__ = fn.__doc__
    return decode_


def pack(mtype, payload=b""):
    """One complete frame as bytes (header + payload). For tests and blocking
    one-shot use; ``Writer.send`` avoids the concatenation."""
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError("payload of %d bytes over the 16 MiB limit" % len(payload))
    return HEADER.pack(len(payload), mtype) + bytes(payload)


# ---- HELLO / WELCOME / ERROR (layouts frozen across protocol versions) --------

_U16 = struct.Struct("<H")
_U16X2 = struct.Struct("<HH")


def encode_hello(info=None, caps=0, codecs=1 << CODEC_VERSION,
                 vmin=PROTOCOL_MIN, vmax=PROTOCOL_VERSION):
    """HELLO: ``magic, vmin:u16, vmax:u16, codecs:v, caps:v, info:JSON``.
    ``codecs`` is a bit set of the cellcodec versions the client decodes
    (bit n = version n). ``info`` keys: see the spec."""
    if not (_isint(vmin) and _isint(vmax) and 0 <= vmin <= vmax <= 0xFFFF):
        raise ProtocolError("bad version range %r-%r" % (vmin, vmax))
    return b"".join((MAGIC, _U16X2.pack(vmin, vmax), _vb(codecs), _vb(caps),
                     _jdump(info) if info else b""))


@_decoder
def _decode_hello(mv):
    """-> (vmin, vmax, codecs, caps, info)"""
    if bytes(mv[:4]) != MAGIC:
        raise ProtocolError("not a conmux HELLO (bad magic)")
    vmin, vmax = _U16X2.unpack_from(mv, 4)
    if vmin > vmax:
        raise ProtocolError("version range %d-%d is empty" % (vmin, vmax))
    codecs, p = _uv(mv, 8)
    caps, p = _uv(mv, p)
    return vmin, vmax, codecs, caps, _jload(mv[p:])


decode_hello = _decode_hello


#: HELLO ``mode``: a client of a session ("attach"), a script ("control"), or
#: one that only uses the file-system and job services ("files", F7.8: no
#: session, no pane, no layout; FS_*, JOB_*, DETACH only)
HELLO_MODES = ("attach", "control", "files")


def _check_info(info):
    mode = info.get("mode", "attach")
    if mode not in HELLO_MODES:
        raise ProtocolError("HELLO mode %r" % (mode,))
    if not isinstance(info.get("readonly", False), bool):
        raise ProtocolError("HELLO readonly must be a bool")
    size = info.get("size")
    if size is not None:
        if (not isinstance(size, list) or len(size) != 2
                or not all(_isint(v) and 1 <= v <= MAX_SIZE for v in size)):
            raise ProtocolError("HELLO size %r" % (size,))
    session = info.get("session")
    if session is not None and not isinstance(session, str):
        raise ProtocolError("HELLO session must be a string")
    ext = info.get("ext", [])
    if not isinstance(ext, list) or not all(isinstance(e, str) for e in ext):
        raise ProtocolError("HELLO ext must be a list of names")


def accept_hello(payload, caps=CAPS_ALL, codecs=(CODEC_VERSION,),
                 vmin=PROTOCOL_MIN, vmax=PROTOCOL_VERSION):
    """Server side of the handshake. ``payload`` is the first message's
    payload (the caller checks it was HELLO). Returns ``(version, codec,
    caps, info)``: the highest common protocol version, the highest common
    cellcodec version, the capability intersection and the client's info.
    Raises ``Refused`` (send ``e.payload()`` as ERROR, then close)."""
    try:
        cmin, cmax, ccodecs, ccaps, info = decode_hello(payload)
        _check_info(info)
    except Refused:
        raise
    except ProtocolError as e:
        raise Refused(E_PROTOCOL, "bad HELLO: %s" % e) from None
    v = min(cmax, vmax)
    if v < max(cmin, vmin):
        raise Refused(E_VERSION,
                      "protocol version mismatch: client speaks %d-%d, server speaks %d-%d"
                      % (cmin, cmax, vmin, vmax),
                      {"client": [cmin, cmax], "server": [vmin, vmax]})
    common = [c for c in codecs if 0 <= c < 64 and ccodecs >> c & 1]
    if not common:
        raise Refused(E_CODEC, "no common cellcodec version (server: %s)"
                      % ", ".join(map(str, codecs)), {"server": list(codecs)})
    return v, max(common), ccaps & caps, info


def encode_welcome(version, codec=CODEC_VERSION, caps=0, info=None):
    """WELCOME: ``magic, version:u16, codec:v, caps:v, info:JSON``."""
    if not (_isint(version) and 0 <= version <= 0xFFFF):
        raise ProtocolError("bad version %r" % (version,))
    return b"".join((MAGIC, _U16.pack(version), _vb(codec), _vb(caps),
                     _jdump(info) if info else b""))


@_decoder
def _decode_welcome(mv):
    """-> (version, codec, caps, info)"""
    if bytes(mv[:4]) != MAGIC:
        raise ProtocolError("not a conmux WELCOME (bad magic)")
    (version,) = _U16.unpack_from(mv, 4)
    codec, p = _uv(mv, 6)
    caps, p = _uv(mv, p)
    return version, codec, caps, _jload(mv[p:])


decode_welcome = _decode_welcome


def check_welcome(mtype, payload, vmin=PROTOCOL_MIN, vmax=PROTOCOL_VERSION,
                  codecs=(CODEC_VERSION,)):
    """Client side: the server's first message. Returns ``(version, codec,
    caps, info)``; raises ``Refused`` carrying the server's ERROR, or when
    the server chose a version or codec the client does not speak, and
    ``ProtocolError`` for anything else."""
    if mtype == ERROR:
        code, message, details = decode_error(payload)
        raise Refused(code, message, details)
    if mtype != WELCOME:
        raise ProtocolError("expected WELCOME, got %s" % NAMES.get(mtype, "0x%02x" % mtype))
    version, codec, caps, info = decode_welcome(payload)
    if not vmin <= version <= vmax:
        raise Refused(E_VERSION, "server chose protocol version %d, client speaks %d-%d"
                      % (version, vmin, vmax))
    if codec not in codecs:
        raise Refused(E_CODEC, "server chose cellcodec version %d" % codec)
    return version, codec, caps, info


def encode_error(code, message, details=None):
    """ERROR: ``code:v, len:v, message:UTF-8, details:JSON``."""
    m = _text(message, MAX_TEXT, "error message", "replace")
    return b"".join((_vb(code), _vb(len(m)), m, _jdump(details) if details else b""))


@_decoder
def _decode_error(mv):
    """-> (code, message, details)"""
    code, p = _uv(mv, 0)
    n, p = _uv(mv, p)
    m, p = _take(mv, p, n)
    return code, _utf8(m, MAX_TEXT, "error message"), _jload(mv[p:])


decode_error = _decode_error


# ---- client -> server ----------------------------------------------------------

def encode_resize(cols, rows):
    """RESIZE: ``cols:v, rows:v`` (the client's terminal size)."""
    if not (_isint(cols) and _isint(rows) and 1 <= cols <= MAX_SIZE and 1 <= rows <= MAX_SIZE):
        raise ProtocolError("bad size %rx%r" % (cols, rows))
    return _vb(cols) + _vb(rows)


@_decoder
def _decode_resize(mv):
    """-> (cols, rows)"""
    cols, p = _uv(mv, 0)
    rows, p = _uv(mv, p)
    _end(mv, p)
    if not (1 <= cols <= MAX_SIZE and 1 <= rows <= MAX_SIZE):
        raise ProtocolError("bad size %dx%d" % (cols, rows))
    return cols, rows


decode_resize = _decode_resize

_FOCUS = {"FOCUS_IN": b"\x01", "FOCUS_OUT": b"\x00"}
_KIND_KEY = b"\x00"
_KIND_MOUSE = b"\x01"
_KIND_PASTE = b"\x02"
_KIND_FOCUS = b"\x03"


def encode_input(pane, seq, event):
    """INPUT: ``pane:v, seq:v, kind:u8`` then by kind: key ``name:UTF-8``
    (rest), mouse ``code:u8 x:v y:v btn:u8`` (0xFF = None), paste
    ``text:UTF-8`` (rest), focus ``u8`` (1 in, 0 out). ``event`` is
    keyboard.py's vocabulary: a key name, ``("MOUSE_DOWN", x, y, btn)``,
    ``("PASTE", text)``, ``"FOCUS_IN"`` / ``"FOCUS_OUT"``."""
    if not (_isint(pane) and 1 <= pane <= MAX_ID):
        raise ProtocolError("bad pane id %r" % (pane,))
    head = _vb(pane) + _vb(seq)
    if isinstance(event, str):
        f = _FOCUS.get(event)
        if f is not None:
            return head + _KIND_FOCUS + f
        if not event:
            raise ProtocolError("empty key name")
        b = _text(event, MAX_KEY, "key name")
        return head + _KIND_KEY + b
    if isinstance(event, tuple):
        if len(event) == 2 and event[0] == "PASTE":
            return head + _KIND_PASTE + _text(event[1], MAX_PAYLOAD - 32, "paste", "replace")
        if len(event) == 4:
            kind, x, y, btn = event
            code = _MOUSE_CODE.get(kind)
            if code is not None and _isint(x) and _isint(y) and 0 <= x <= 0xFFFF and 0 <= y <= 0xFFFF:
                if btn is None:
                    bb = 0xFF
                elif _isint(btn) and 0 <= btn < 0xFF:
                    bb = btn
                else:
                    raise ProtocolError("bad mouse button %r" % (btn,))
                return b"".join((head, _KIND_MOUSE, _SMALL[code], _vb(x), _vb(y), bytes((bb,))))
    raise ProtocolError("not an input event: %r" % (event,))


@_decoder
def _decode_input(mv):
    """-> (pane, seq, event) with ``event`` in keyboard.py's vocabulary."""
    pane, p = _uv(mv, 0)
    if not 1 <= pane <= MAX_ID:
        raise ProtocolError("bad pane id %d" % pane)
    seq, p = _uv(mv, p)
    kind = mv[p]
    p += 1
    if kind == IN_KEY:
        n = len(mv) - p
        if not 1 <= n <= MAX_KEY:
            raise ProtocolError("key name of %d bytes" % n)
        return pane, seq, bytes(mv[p:]).decode("utf-8")
    if kind == IN_MOUSE:
        code = mv[p]
        if code >= len(MOUSE_KINDS):
            raise ProtocolError("mouse event code %d" % code)
        x, p = _uv(mv, p + 1)
        y, p = _uv(mv, p)
        bb = mv[p]
        _end(mv, p + 1)
        if x > 0xFFFF or y > 0xFFFF:
            raise ProtocolError("mouse position out of range")
        return pane, seq, (MOUSE_KINDS[code], x, y, None if bb == 0xFF else bb)
    if kind == IN_PASTE:
        return pane, seq, ("PASTE", bytes(mv[p:]).decode("utf-8"))
    if kind == IN_FOCUS:
        f = mv[p]
        _end(mv, p + 1)
        if f > 1:
            raise ProtocolError("focus value %d" % f)
        return pane, seq, "FOCUS_IN" if f else "FOCUS_OUT"
    raise ProtocolError("input kind %d" % kind)


decode_input = _decode_input


def client_env(environ=None):
    """The environment list a client passes with ``new``, ``new-window`` and
    ``split``: ``["NAME=value", ...]`` for ``PASSENV`` and every ``LC_*``."""
    environ = os.environ if environ is None else environ
    out = []
    for k in sorted(environ):
        if (k in PASSENV or k.startswith("LC_")) and _ENV_RE.match(k + "="):
            v = environ[k]
            if "\0" not in v:
                out.append("%s=%s" % (k, v))
    return out


def spawn_args(cwd=None, environ=None, **extra):
    """Args for a spawn command: ``{"cwd": ..., "env": [...], **extra}``,
    the cwd and environment taken from this process unless given."""
    if cwd is None:
        cwd = os.getcwd()
    args = {"cwd": cwd, "env": client_env(environ)}
    args.update(extra)
    return args


def _check_spawn(name, args):
    cwd = args.get("cwd")
    if not isinstance(cwd, str) or not cwd.startswith("/") or "\0" in cwd:
        raise ProtocolError("%s needs an absolute cwd" % name)
    env = args.get("env")
    if not isinstance(env, list) or len(env) > MAX_ENV:
        raise ProtocolError("%s needs an env list" % name)
    for e in env:
        if not isinstance(e, str) or not _ENV_RE.match(e) or "\0" in e:
            raise ProtocolError("%s: bad env entry %r" % (name, e))


def encode_command(req, name, args=None):
    """COMMAND: ``req:v, len:v, name:ASCII, args:JSON``. ``req`` (0 = no
    reply wanted) is echoed by the REPLY; ``name`` is a command id such as
    ``"split"``; spawn commands need ``cwd`` and ``env`` (``spawn_args``)."""
    if not isinstance(name, str) or not _CMD_RE.match(name):
        raise ProtocolError("bad command name %r" % (name,))
    args = args or {}
    if not isinstance(args, dict):
        raise ProtocolError("command args must be a dict")
    if name in SPAWN_COMMANDS:
        _check_spawn(name, args)
    nb = name.encode("ascii")
    return b"".join((_vb(req), _vb(len(nb)), nb, _jdump(args) if args else b""))


@_decoder
def _decode_command(mv):
    """-> (req, name, args)"""
    req, p = _uv(mv, 0)
    n, p = _uv(mv, p)
    nb, p = _take(mv, p, n)
    name = bytes(nb).decode("ascii")
    if not _CMD_RE.match(name):
        raise ProtocolError("bad command name %r" % name)
    args = _jload(mv[p:])
    if name in SPAWN_COMMANDS:
        _check_spawn(name, args)
    return req, name, args


decode_command = _decode_command


def encode_page_req(req, pane, first, count):
    """SCROLLBACK_REQ page: ``req:v pane:v 0:u8 first:v count:v``; lines by
    absolute number, ``1 <= count <= MAX_PAGE_LINES``."""
    _check_id(pane, "pane id")
    if not (_isint(count) and 1 <= count <= MAX_PAGE_LINES):
        raise ProtocolError("bad page size %r" % (count,))
    return b"".join((_vb(req), _vb(pane), b"\x00", _vb(first), _vb(count)))


def encode_search_req(req, pane, pattern, start, flags=0, max_hits=1000):
    """SCROLLBACK_REQ search: ``req:v pane:v 1:u8 start:v flags:u8
    max_hits:v pattern:UTF-8`` (rest). ``pane`` 0 searches every pane of the
    session. Hits come back in a REPLY."""
    _check_id(pane, "pane id", zero=True)
    if not (_isint(flags) and 0 <= flags <= _SB_FLAGS):
        raise ProtocolError("bad search flags %r" % (flags,))
    if not (_isint(max_hits) and 1 <= max_hits <= MAX_HITS):
        raise ProtocolError("bad max_hits %r" % (max_hits,))
    pb = _text(pattern, MAX_PATTERN, "pattern")
    if not pb:
        raise ProtocolError("empty pattern")
    return b"".join((_vb(req), _vb(pane), b"\x01", _vb(start), bytes((flags,)),
                     _vb(max_hits), pb))


def encode_marks_req(req, pane, first, count):
    """SCROLLBACK_REQ marks (OSC 133, bookmarks): ``req:v pane:v 2:u8 first:v
    count:v``. Marks come back in a REPLY."""
    _check_id(pane, "pane id")
    if not (_isint(count) and 1 <= count <= MAX_MARK_LINES):
        raise ProtocolError("bad line count %r" % (count,))
    return b"".join((_vb(req), _vb(pane), b"\x02", _vb(first), _vb(count)))


@_decoder
def _decode_scrollback_req(mv):
    """-> (req, pane, kind, params): page and marks ``(first, count)``,
    search ``(start, flags, max_hits, pattern)``."""
    req, p = _uv(mv, 0)
    pane, p = _uv(mv, p)
    if pane > MAX_ID:
        raise ProtocolError("bad pane id %d" % pane)
    kind = mv[p]
    p += 1
    if kind == SB_PAGE or kind == SB_MARKS:
        first, p = _uv(mv, p)
        count, p = _uv(mv, p)
        _end(mv, p)
        limit = MAX_PAGE_LINES if kind == SB_PAGE else MAX_MARK_LINES
        if pane == 0 or not 1 <= count <= limit:
            raise ProtocolError("bad scrollback request")
        return req, pane, kind, (first, count)
    if kind == SB_SEARCH:
        start, p = _uv(mv, p)
        flags = mv[p]
        max_hits, p = _uv(mv, p + 1)
        if flags & ~_SB_FLAGS or not 1 <= max_hits <= MAX_HITS:
            raise ProtocolError("bad search request")
        pattern = _utf8(mv[p:], MAX_PATTERN, "pattern")
        if not pattern:
            raise ProtocolError("empty pattern")
        return req, pane, kind, (start, flags, max_hits, pattern)
    raise ProtocolError("scrollback request kind %d" % kind)


decode_scrollback_req = _decode_scrollback_req


def encode_detach():
    """DETACH: empty."""
    return b""


@_decoder
def _decode_detach(mv):
    """-> None"""
    _end(mv, 0)
    return None


decode_detach = _decode_detach


# ---- server -> client ----------------------------------------------------------

def _rect(r, what):
    if (not isinstance(r, list) or len(r) != 4
            or not all(_isint(v) and 0 <= v <= 0xFFFF for v in r)):
        raise ProtocolError("%s: bad rect %r" % (what, r))


def _node(n, depth, leaves):
    if depth > 32 or len(leaves) > 4096:
        raise ProtocolError("layout tree too deep or too large")
    if not isinstance(n, dict):
        raise ProtocolError("layout node must be an object")
    _rect(n.get("rect"), "layout node")
    if "pane" in n:
        leaves.append(_check_id(n["pane"], "layout pane id"))
        return
    if n.get("split") not in ("h", "v"):
        raise ProtocolError("layout node needs pane or split h/v")
    ch = n.get("children")
    if not isinstance(ch, list) or len(ch) < 2:
        raise ProtocolError("split needs two or more children")
    for c in ch:
        _node(c, depth + 1, leaves)


def _check_layout(obj):
    s = obj.get("session")
    if not isinstance(s, dict) or not isinstance(s.get("name"), str):
        raise ProtocolError("layout session")
    _check_id(s.get("id"), "session id")
    size = obj.get("size")
    if (not isinstance(size, list) or len(size) != 2
            or not all(_isint(v) and 0 <= v <= 0xFFFF for v in size)):
        raise ProtocolError("layout size %r" % (size,))
    _check_id(obj.get("active_window"), "active window", zero=True)
    panes = obj.get("panes")
    if not isinstance(panes, list):
        raise ProtocolError("layout panes")
    known = set()
    for pn in panes:
        if not isinstance(pn, dict):
            raise ProtocolError("layout pane entry")
        known.add(_check_id(pn.get("id"), "pane id"))
        _check_id(pn.get("window"), "pane window")
        f = pn.get("flags", 0)
        if not _isint(f) or not 0 <= f <= 0xFFFFFFFF:
            raise ProtocolError("pane flags %r" % (f,))
    wins = obj.get("windows")
    if not isinstance(wins, list):
        raise ProtocolError("layout windows")
    for w in wins:
        if not isinstance(w, dict) or not isinstance(w.get("name"), str):
            raise ProtocolError("layout window entry")
        _check_id(w.get("id"), "window id")
        _check_id(w.get("index", 0), "window index", zero=True)
        _check_id(w.get("active_pane", 0), "active pane", zero=True)
        _check_id(w.get("zoomed", 0), "zoomed pane", zero=True)
        leaves = []
        if w.get("tree") is not None:
            _node(w["tree"], 0, leaves)
        fl = w.get("floating", [])
        if not isinstance(fl, list):
            raise ProtocolError("floating must be a list")
        for f in fl:
            if not isinstance(f, dict):
                raise ProtocolError("floating entry")
            leaves.append(_check_id(f.get("pane"), "floating pane"))
            _rect(f.get("rect"), "floating pane")
        missing = set(leaves) - known
        if missing:
            raise ProtocolError("layout names panes not listed: %s" % sorted(missing))


def encode_layout(obj):
    """LAYOUT: one JSON object (schema in the spec); validated here too."""
    if not isinstance(obj, dict):
        raise ProtocolError("layout must be a dict")
    _check_layout(obj)
    return _jdump(obj)


@_decoder
def _decode_layout(mv):
    """-> dict (validated)"""
    obj = _jload(mv)
    _check_layout(obj)
    return obj


decode_layout = _decode_layout


def pane_rows_parts(pane, frame):
    """PANE_ROWS as ``(prefix, frame)`` for ``Writer.send(PANE_ROWS,
    *parts)``: ``pane:v`` then one cellcodec frame, passed through."""
    if not (_isint(pane) and 1 <= pane <= MAX_ID):
        raise ProtocolError("bad pane id %r" % (pane,))
    if not len(frame):
        raise ProtocolError("empty frame")
    return _vb(pane), frame


def encode_pane_rows(pane, frame):
    """PANE_ROWS payload as one bytes object (copies the frame)."""
    a, b = pane_rows_parts(pane, frame)
    return a + bytes(b)


@_decoder
def _decode_pane_rows(mv):
    """-> (pane, frame memoryview); decode the frame with cellcodec."""
    pane, p = _uv(mv, 0)
    if not 1 <= pane <= MAX_ID or p >= len(mv):
        raise ProtocolError("bad PANE_ROWS")
    return pane, mv[p:]


decode_pane_rows = _decode_pane_rows


def encode_title(pane, title):
    """TITLE: ``pane:v, title:UTF-8`` (rest, at most MAX_TEXT bytes)."""
    _check_id(pane, "pane id")
    return _vb(pane) + _text(title, MAX_TEXT, "title", "replace")


@_decoder
def _decode_title(mv):
    """-> (pane, title)"""
    pane, p = _uv(mv, 0)
    if not 1 <= pane <= MAX_ID:
        raise ProtocolError("bad pane id")
    return pane, _utf8(mv[p:], MAX_TEXT, "title")


decode_title = _decode_title


def encode_bell(pane):
    """BELL: ``pane:v``."""
    return _vb(_check_id(pane, "pane id"))


@_decoder
def _decode_bell(mv):
    """-> pane"""
    pane, p = _uv(mv, 0)
    _end(mv, p)
    if not 1 <= pane <= MAX_ID:
        raise ProtocolError("bad pane id")
    return pane


decode_bell = _decode_bell


def encode_toast(text, level=TOAST_INFO, pane=0):
    """TOAST: ``level:u8, pane:v (0 = none), text:UTF-8`` (rest)."""
    if level not in (TOAST_INFO, TOAST_WARN, TOAST_ERROR):
        raise ProtocolError("bad toast level %r" % (level,))
    _check_id(pane, "pane id", zero=True)
    return _SMALL[level] + _vb(pane) + _text(text, MAX_TEXT, "toast", "replace")


@_decoder
def _decode_toast(mv):
    """-> (level, pane, text)"""
    level = mv[0]
    if level > TOAST_ERROR:
        raise ProtocolError("toast level %d" % level)
    pane, p = _uv(mv, 1)
    if pane > MAX_ID:
        raise ProtocolError("bad pane id")
    return level, pane, _utf8(mv[p:], MAX_TEXT, "toast")


decode_toast = _decode_toast


def encode_pane_exit(pane, status):
    """PANE_EXIT: ``pane:v, status:zigzag v``; status as subprocess's
    returncode: exit code >= 0, or minus the signal number."""
    _check_id(pane, "pane id")
    if not (_isint(status) and -255 <= status <= 255):
        raise ProtocolError("bad exit status %r" % (status,))
    return _vb(pane) + _vb(_zz(status))


@_decoder
def _decode_pane_exit(mv):
    """-> (pane, status)"""
    pane, p = _uv(mv, 0)
    z, p = _uv(mv, p)
    _end(mv, p)
    status = _unzz(z)
    if not 1 <= pane <= MAX_ID or not -255 <= status <= 255:
        raise ProtocolError("bad PANE_EXIT")
    return pane, status


decode_pane_exit = _decode_pane_exit


def scrollback_page_parts(req, pane, oldest, frame):
    """SCROLLBACK_PAGE as ``(prefix, frame)``: ``req:v pane:v oldest:v``
    then one self-contained cellcodec keyframe (``top`` = absolute number of
    its first line, ``height`` = lines returned, own style and link tables).
    ``oldest`` is the oldest line the pane still holds."""
    _check_id(pane, "pane id")
    if not len(frame):
        raise ProtocolError("empty frame")
    return b"".join((_vb(req), _vb(pane), _vb(oldest))), frame


def encode_scrollback_page(req, pane, oldest, frame):
    a, b = scrollback_page_parts(req, pane, oldest, frame)
    return a + bytes(b)


@_decoder
def _decode_scrollback_page(mv):
    """-> (req, pane, oldest, frame memoryview)"""
    req, p = _uv(mv, 0)
    pane, p = _uv(mv, p)
    oldest, p = _uv(mv, p)
    if not 1 <= pane <= MAX_ID or p >= len(mv):
        raise ProtocolError("bad SCROLLBACK_PAGE")
    return req, pane, oldest, mv[p:]


decode_scrollback_page = _decode_scrollback_page


def encode_stats(obj):
    """STATS: one JSON object (fields defined by X7.12)."""
    if not isinstance(obj, dict):
        raise ProtocolError("stats must be a dict")
    return _jdump(obj)


@_decoder
def _decode_stats(mv):
    """-> dict"""
    return _jload(mv)


decode_stats = _decode_stats


def encode_reply(req, ok, result=None):
    """REPLY: ``req:v, status:u8 (0 ok, 1 error), result:JSON``. An error
    result is ``{"error": "<code>", "message": "..."}``."""
    if not (_isint(req) and 0 <= req <= _U64):
        raise ProtocolError("bad request id %r" % (req,))
    result = result or {}
    if not isinstance(result, dict):
        raise ProtocolError("reply result must be a dict")
    if not ok and not isinstance(result.get("error"), str):
        raise ProtocolError("an error reply needs an error code")
    return b"".join((_vb(req), b"\x00" if ok else b"\x01", _jdump(result) if result else b""))


@_decoder
def _decode_reply(mv):
    """-> (req, ok, result)"""
    req, p = _uv(mv, 0)
    st = mv[p]
    if st > 1:
        raise ProtocolError("reply status %d" % st)
    result = _jload(mv[p + 1:])
    if st and not isinstance(result.get("error"), str):
        raise ProtocolError("error reply without an error code")
    return req, not st, result


decode_reply = _decode_reply


def encode_clipboard(pane, target, data):
    """CLIPBOARD (OSC 52 write, sent only to the client active on the pane's
    window): ``pane:v, len:v, target:ASCII, data`` (rest, raw bytes, at most
    100 KiB). ``target`` is OSC 52's selection string (``"c"``, ``"p"`` ...)."""
    _check_id(pane, "pane id")
    if not isinstance(target, str) or not re.match(r"\A[cpqs0-7]{0,8}\Z", target):
        raise ProtocolError("bad clipboard target %r" % (target,))
    data = bytes(data)
    if len(data) > MAX_CLIPBOARD:
        raise ProtocolError("clipboard data over 100 KiB")
    t = target.encode("ascii")
    return b"".join((_vb(pane), _vb(len(t)), t, data))


@_decoder
def _decode_clipboard(mv):
    """-> (pane, target, data bytes)"""
    pane, p = _uv(mv, 0)
    n, p = _uv(mv, p)
    t, p = _take(mv, p, n)
    target = bytes(t).decode("ascii")
    if not 1 <= pane <= MAX_ID or not re.match(r"\A[cpqs0-7]{0,8}\Z", target):
        raise ProtocolError("bad CLIPBOARD")
    if len(mv) - p > MAX_CLIPBOARD:
        raise ProtocolError("clipboard data over 100 KiB")
    return pane, target, bytes(mv[p:])


decode_clipboard = _decode_clipboard


def encode_ext(name, body=b""):
    """EXT: ``len:v, name:ASCII, body`` (rest, opaque). Only for names the
    peer listed in its HELLO / WELCOME ``info["ext"]``; a receiver ignores
    names it does not know."""
    if not isinstance(name, str) or not _EXT_RE.match(name):
        raise ProtocolError("bad extension name %r" % (name,))
    nb = name.encode("ascii")
    return _vb(len(nb)) + nb + bytes(body)


@_decoder
def _decode_ext(mv):
    """-> (name, body memoryview)"""
    n, p = _uv(mv, 0)
    nb, p = _take(mv, p, n)
    name = bytes(nb).decode("ascii")
    if not _EXT_RE.match(name):
        raise ProtocolError("bad extension name %r" % name)
    return name, mv[p:]


decode_ext = _decode_ext


DECODERS = {
    HELLO: decode_hello, RESIZE: decode_resize, INPUT: decode_input,
    COMMAND: decode_command, SCROLLBACK_REQ: decode_scrollback_req,
    DETACH: decode_detach, WELCOME: decode_welcome, LAYOUT: decode_layout,
    PANE_ROWS: decode_pane_rows, TITLE: decode_title, BELL: decode_bell,
    TOAST: decode_toast, PANE_EXIT: decode_pane_exit,
    SCROLLBACK_PAGE: decode_scrollback_page, STATS: decode_stats,
    REPLY: decode_reply, CLIPBOARD: decode_clipboard, ERROR: decode_error,
    EXT: decode_ext,
}


def decode(mtype, payload):
    """Decode by type; ``UnknownMessage`` for a type not in the catalogue."""
    d = DECODERS.get(mtype)
    if d is None:
        raise UnknownMessage(mtype)
    return d(payload)


# ---- file-system service (F1; only between peers that agreed on CAP_FS) --------
# Paths travel as raw bytes (what the kernel stores, ``os.fsencode`` of a
# str); a path in a request is absolute, without NUL. Paths inside JSON
# results are ``os.fsdecode`` strings (surrogateescape; the JSON is ASCII,
# so the lone surrogates survive and ``os.fsencode`` gives the bytes back).

# client -> server; every request starts with ``req:v`` and is answered in
# the order the client sent it (FS_RESULT, FS_ROWS or FS_DATA carry it back)
FS_LIST = 0x28
FS_STAT = 0x29
FS_READ = 0x2A
FS_WRITE = 0x2B
FS_WATCH = 0x2C
# server -> client
FS_RESULT = 0x68
FS_ROWS = 0x69
FS_DATA = 0x6A
FS_EVENT = 0x6B

FS_CLIENT_TYPES = frozenset((FS_LIST, FS_STAT, FS_READ, FS_WRITE, FS_WATCH))
FS_SERVER_TYPES = frozenset((FS_RESULT, FS_ROWS, FS_DATA, FS_EVENT))

# FS_LIST operations
LS_OPEN = 0
LS_WINDOW = 1
LS_SORT = 2
LS_CLOSE = 3
LS_FIND = 4                 # F3: index of a name in the current order
LS_PREFIX = 5               # F3: next name starting with a prefix (quick search)
LS_NAMES = 6                # F3: the names a mask selects
# LS_PREFIX / LS_NAMES flags
LP_BACKWARD = 0x01          # search towards the start (wrapping)
LN_FILES = 0x01             # names of files only (no directories)
#: names one LS_NAMES answer carries at most (then "truncated": true)
MAX_NAMES = 200000
# sort keys (directories first unless LF_MIXED; size and time: largest /
# newest first, LF_REVERSE turns every order round)
SORT_NAME = 0
SORT_EXT = 1
SORT_SIZE = 2
SORT_TIME = 3
SORT_UNSORTED = 4
# listing flags
LF_REVERSE = 0x01
LF_MIXED = 0x02             # directories sorted among the files
LF_HIDE_DOT = 0x04          # leave out names starting with "."
LF_CASE = 0x08              # names and masks compared case-sensitively
_LF_ALL = 0x0F
# listing state
LS_STATTING = 0             # names and types in, stats arriving
LS_DONE = 1                 # every stat in, final order
# entry types (FS_ROWS) and row flags
T_UNKNOWN = 0
T_FILE = 1
T_DIR = 2
T_LINK = 3
T_FIFO = 4
T_SOCK = 5
T_CHR = 6
T_BLK = 7
RF_NOSTAT = 0x01            # stat not done yet: mode, size and time are 0
RF_GONE = 0x02              # the entry vanished before its stat
RF_ERROR = 0x04             # stat failed (permission ...)
RF_LINKDIR = 0x08           # a symbolic link to a directory
RF_BROKEN = 0x10            # a symbolic link that leads nowhere (or loops)
# FS_STAT kinds
ST_LSTAT = 0
ST_STAT = 1
ST_STATVFS = 2
ST_MOUNTS = 3
# FS_WRITE operations and flags
WR_BEGIN = 0
WR_DATA = 1
WR_COMMIT = 2
WR_ABORT = 3
WR_MKDIR = 4                # F3: create a directory (F7)
WF_FORCE = 0x01             # replace even a file that changed since it was read
WF_EXCL = 0x02              # the file must not exist yet
WF_COMMIT = 0x04            # BEGIN carries all the data: commit at once
_WF_ALL = 0x07
# FS_WATCH operations
WA_ADD = 0
WA_REMOVE = 1
# FS_EVENT kinds and watch event bits
EV_LISTING = 0
EV_WATCH = 1
W_CREATE = 0x001
W_DELETE = 0x002
W_MODIFY = 0x004
W_MOVED_FROM = 0x008
W_MOVED_TO = 0x010
W_ATTRIB = 0x020
W_GONE = 0x040              # the watched path itself was deleted, moved, unmounted
W_OVERFLOW = 0x080          # events were lost: read the directory again
W_CHANGED = 0x100           # polled watch: something in it changed
W_ISDIR = 0x200
_W_ALL = 0x3FF

MAX_WINDOW = 1024           # rows per FS_ROWS
MAX_FS_PATH = 65536         # bytes of a path in a request (the OS says ENAMETOOLONG first)
MAX_MASK = 1024
FS_READ_MAX = 1 << 20       # bytes of one FS_DATA (a longer read is cut there)
_MAX_OFF = (1 << 63) - 1
#: one FS_ROWS row: type, flags, mode, size, mtime_ns, name length; the name follows
FS_ROW = struct.Struct("<BBIqqH")


def _fs_path(p, empty=False):
    if isinstance(p, str):
        try:
            p = os.fsencode(p)
        except UnicodeError:
            raise ProtocolError("path not encodable") from None
    if not isinstance(p, (bytes, bytearray, memoryview)):
        raise ProtocolError("path must be bytes or str")
    p = bytes(p)
    if not p and empty:
        return p
    if not p.startswith(b"/") or b"\0" in p or len(p) > MAX_FS_PATH:
        raise ProtocolError("path must be absolute, without NUL, at most %d bytes" % MAX_FS_PATH)
    return p


def _mask(m):
    b = _text(m, MAX_MASK, "mask")
    return _vb(len(b)) + b


def _check_sort(sort, flags):
    if not (_isint(sort) and SORT_NAME <= sort <= SORT_UNSORTED):
        raise ProtocolError("bad sort %r" % (sort,))
    if not (_isint(flags) and 0 <= flags <= _LF_ALL):
        raise ProtocolError("bad listing flags %r" % (flags,))


def encode_fs_open(req, path, sort=SORT_NAME, flags=0, mask=""):
    """FS_LIST open: ``req:v 0:u8 sort:u8 flags:u8 mlen:v mask path`` (rest).
    Answer: FS_RESULT ``{listing, version, total, nraw, statted, state}``
    once names and types are in and sorted; stats follow (FS_EVENT)."""
    _check_sort(sort, flags)
    return b"".join((_vb(req), b"\x00", bytes((sort, flags)), _mask(mask), _fs_path(path)))


def encode_fs_window(req, lid, first, count):
    """FS_LIST window: ``req:v 1:u8 lid:v first:v count:v`` (1 to
    MAX_WINDOW rows of the current order). Answer: FS_ROWS."""
    _check_id(lid, "listing id")
    if not (_isint(count) and 1 <= count <= MAX_WINDOW):
        raise ProtocolError("bad window size %r" % (count,))
    return b"".join((_vb(req), b"\x01", _vb(lid), _vb(first), _vb(count)))


def encode_fs_sort(req, lid, sort=SORT_NAME, flags=0, mask=""):
    """FS_LIST sort: ``req:v 2:u8 lid:v sort:u8 flags:u8 mlen:v mask``.
    Answer: FS_RESULT ``{listing, version, total}``."""
    _check_id(lid, "listing id")
    _check_sort(sort, flags)
    return b"".join((_vb(req), b"\x02", _vb(lid), bytes((sort, flags)), _mask(mask)))


def encode_fs_close(req, lid):
    """FS_LIST close: ``req:v 3:u8 lid:v``. Answer: FS_RESULT ``{}``."""
    _check_id(lid, "listing id")
    return b"".join((_vb(req), b"\x03", _vb(lid)))


def _fs_name(name):
    if isinstance(name, str):
        name = name.encode("utf-8", "surrogateescape")
    name = bytes(name)
    if not 1 <= len(name) <= 4096 or b"\0" in name or b"/" in name:
        raise ProtocolError("a name is 1 to 4096 bytes without NUL or /")
    return name


def encode_fs_find(req, lid, name):
    """FS_LIST find (F3): ``req:v 4:u8 lid:v name`` (rest, raw bytes).
    Answer: FS_RESULT ``{listing, version, index}``: the position of the
    entry called ``name`` in the current order, null when it is not in it."""
    _check_id(lid, "listing id")
    return b"".join((_vb(req), b"\x04", _vb(lid), _fs_name(name)))


def encode_fs_prefix(req, lid, start, prefix, backward=False):
    """FS_LIST prefix (F3, quick search): ``req:v 5:u8 lid:v start:v
    flags:u8 prefix`` (rest, UTF-8, 1 to 1024 bytes). Answer: FS_RESULT
    ``{listing, version, index}``: the first position at or after
    ``start`` (before it with ``LP_BACKWARD``), wrapping, whose decoded name
    starts with ``prefix`` compared case-insensitively; null when none."""
    _check_id(lid, "listing id")
    b = _text(prefix, MAX_MASK, "prefix")
    if not b:
        raise ProtocolError("empty prefix")
    return b"".join((_vb(req), b"\x05", _vb(lid), _vb(start),
                     _SMALL[LP_BACKWARD if backward else 0], b))


def encode_fs_names(req, lid, mask, flags=0):
    """FS_LIST names (F3, select by mask): ``req:v 6:u8 lid:v flags:u8
    mask`` (rest, UTF-8, at most 1024 bytes; the listing's own mask syntax,
    case as the listing's ``LF_CASE``). Answer: FS_RESULT ``{listing,
    version, names, truncated}``: the decoded names (surrogateescape) of the
    entries of the current order the mask matches, in that order, at most
    ``MAX_NAMES``; ``LN_FILES``: files only."""
    _check_id(lid, "listing id")
    if not (_isint(flags) and 0 <= flags <= LN_FILES):
        raise ProtocolError("bad names flags %r" % (flags,))
    return b"".join((_vb(req), b"\x06", _vb(lid), _SMALL[flags], _text(mask, MAX_MASK, "mask")))


def _dmask(mv, p):
    n, p = _uv(mv, p)
    m, p = _take(mv, p, n)
    return _utf8(m, MAX_MASK, "mask"), p


@_decoder
def _decode_fs_list(mv):
    """-> (req, op, params): open ``(sort, flags, mask, path)``, window
    ``(lid, first, count)``, sort ``(lid, sort, flags, mask)``, close
    ``(lid,)``, find ``(lid, name)``, prefix ``(lid, start, flags,
    prefix)``, names ``(lid, flags, mask)``"""
    req, p = _uv(mv, 0)
    op = mv[p]
    p += 1
    if op == LS_OPEN:
        sort, flags = mv[p], mv[p + 1]
        _check_sort(sort, flags)
        mask, p = _dmask(mv, p + 2)
        return req, op, (sort, flags, mask, _fs_path(mv[p:]))
    lid, p = _uv(mv, p)
    if not 1 <= lid <= MAX_ID:
        raise ProtocolError("bad listing id")
    if op == LS_WINDOW:
        first, p = _uv(mv, p)
        count, p = _uv(mv, p)
        _end(mv, p)
        if not 1 <= count <= MAX_WINDOW:
            raise ProtocolError("bad window size %d" % count)
        return req, op, (lid, first, count)
    if op == LS_SORT:
        sort, flags = mv[p], mv[p + 1]
        _check_sort(sort, flags)
        mask, p = _dmask(mv, p + 2)
        _end(mv, p)
        return req, op, (lid, sort, flags, mask)
    if op == LS_CLOSE:
        _end(mv, p)
        return req, op, (lid,)
    if op == LS_FIND:
        return req, op, (lid, _fs_name(mv[p:]))
    if op == LS_PREFIX:
        start, p = _uv(mv, p)
        flags = mv[p]
        if flags & ~LP_BACKWARD:
            raise ProtocolError("bad prefix flags")
        prefix = _utf8(mv[p + 1:], MAX_MASK, "prefix")
        if not prefix:
            raise ProtocolError("empty prefix")
        return req, op, (lid, start, flags, prefix)
    if op == LS_NAMES:
        flags = mv[p]
        if flags & ~LN_FILES:
            raise ProtocolError("bad names flags")
        return req, op, (lid, flags, _utf8(mv[p + 1:], MAX_MASK, "mask"))
    raise ProtocolError("FS_LIST op %d" % op)


decode_fs_list = _decode_fs_list


def encode_fs_stat(req, path, kind=ST_LSTAT):
    """FS_STAT: ``req:v kind:u8 path`` (rest; empty for ST_MOUNTS).
    Answer: FS_RESULT with the stat, statvfs or mount table (spec)."""
    if kind not in (ST_LSTAT, ST_STAT, ST_STATVFS, ST_MOUNTS):
        raise ProtocolError("bad stat kind %r" % (kind,))
    return _vb(req) + _SMALL[kind] + _fs_path(path, empty=kind == ST_MOUNTS)


@_decoder
def _decode_fs_stat(mv):
    """-> (req, kind, path)"""
    req, p = _uv(mv, 0)
    kind = mv[p]
    if kind > ST_MOUNTS:
        raise ProtocolError("FS_STAT kind %d" % kind)
    return req, kind, _fs_path(mv[p + 1:], empty=kind == ST_MOUNTS)


decode_fs_stat = _decode_fs_stat


def encode_fs_read(req, path, offset, length):
    """FS_READ: ``req:v offset:v length:v path`` (rest). Answer: FS_DATA
    with at most ``FS_READ_MAX`` bytes (0 asks only for size and mtime);
    only regular files are opened."""
    if not (_isint(offset) and 0 <= offset <= _MAX_OFF and _isint(length) and 0 <= length <= _U64):
        raise ProtocolError("bad read range %r+%r" % (offset, length))
    return b"".join((_vb(req), _vb(offset), _vb(length), _fs_path(path)))


@_decoder
def _decode_fs_read(mv):
    """-> (req, offset, length, path)"""
    req, p = _uv(mv, 0)
    offset, p = _uv(mv, p)
    length, p = _uv(mv, p)
    if offset > _MAX_OFF:
        raise ProtocolError("read offset out of range")
    return req, offset, length, _fs_path(mv[p:])


decode_fs_read = _decode_fs_read


def encode_fs_write_begin(req, path, data=b"", flags=0, mode=0, size=-1, mtime_ns=-1):
    """FS_WRITE begin: ``req:v 0:u8 flags:u8 mode:v size:zz mtime_ns:zz
    plen:v path data`` (rest). ``size``/``mtime_ns`` are what the client read
    (-1: no check); ``mode`` 0 keeps the file's mode (a new file follows the
    umask). The handle of the write is ``req``. Answer: FS_RESULT."""
    if not (_isint(flags) and 0 <= flags <= _WF_ALL):
        raise ProtocolError("bad write flags %r" % (flags,))
    if not (_isint(mode) and 0 <= mode <= 0o7777):
        raise ProtocolError("bad mode %r" % (mode,))
    if not (_isint(size) and -1 <= size <= _MAX_OFF and _isint(mtime_ns) and -1 <= mtime_ns <= _MAX_OFF):
        raise ProtocolError("bad expected size or mtime")
    pb = _fs_path(path)
    return b"".join((_vb(req), b"\x00", bytes((flags,)), _vb(mode), _vb(_zz(size)),
                     _vb(_zz(mtime_ns)), _vb(len(pb)), pb, bytes(data)))


def encode_fs_write_data(req, handle, data):
    """FS_WRITE data: ``req:v 1:u8 handle:v data`` (rest), appended."""
    return b"".join((_vb(req), b"\x01", _vb(handle), bytes(data)))


def encode_fs_write_commit(req, handle):
    """FS_WRITE commit: ``req:v 2:u8 handle:v`` (fsync, rename, fsync dir)."""
    return b"".join((_vb(req), b"\x02", _vb(handle)))


def encode_fs_mkdir(req, path, mode=0o777):
    """FS_WRITE mkdir (F3, F7 of the panels): ``req:v 4:u8 mode:v path``
    (rest); ``mode`` before the umask. Answer: FS_RESULT ``{path}``;
    errors as FS_WRITE (``exists``, ``permission``, ``read-only`` ...)."""
    if not (_isint(mode) and 0 <= mode <= 0o7777):
        raise ProtocolError("bad mode %r" % (mode,))
    return b"".join((_vb(req), b"\x04", _vb(mode), _fs_path(path)))


def encode_fs_write_abort(req, handle):
    """FS_WRITE abort: ``req:v 3:u8 handle:v`` (the temporary file goes)."""
    return b"".join((_vb(req), b"\x03", _vb(handle)))


@_decoder
def _decode_fs_write(mv):
    """-> (req, op, params): begin ``(flags, mode, size, mtime_ns, path,
    data)``, data ``(handle, data)``, commit and abort ``(handle,)``; data
    as bytes (copied)"""
    req, p = _uv(mv, 0)
    op = mv[p]
    p += 1
    if op == WR_BEGIN:
        flags = mv[p]
        if flags & ~_WF_ALL:
            raise ProtocolError("bad write flags")
        mode, p = _uv(mv, p + 1)
        z1, p = _uv(mv, p)
        z2, p = _uv(mv, p)
        n, p = _uv(mv, p)
        pb, p = _take(mv, p, n)
        size, mt = _unzz(z1), _unzz(z2)
        if mode > 0o7777 or not -1 <= size <= _MAX_OFF or not -1 <= mt <= _MAX_OFF:
            raise ProtocolError("bad FS_WRITE begin")
        return req, op, (flags, mode, size, mt, _fs_path(pb), bytes(mv[p:]))
    if op == WR_MKDIR:
        mode, p = _uv(mv, p)
        if mode > 0o7777:
            raise ProtocolError("bad mode")
        return req, op, (mode, _fs_path(mv[p:]))
    handle, p = _uv(mv, p)
    if op == WR_DATA:
        return req, op, (handle, bytes(mv[p:]))
    if op in (WR_COMMIT, WR_ABORT):
        _end(mv, p)
        return req, op, (handle,)
    raise ProtocolError("FS_WRITE op %d" % op)


decode_fs_write = _decode_fs_write


def encode_fs_watch(req, path):
    """FS_WATCH add: ``req:v 0:u8 path`` (rest). Answer: FS_RESULT
    ``{watch, mode}``; events come as FS_EVENT watch."""
    return _vb(req) + b"\x00" + _fs_path(path)


def encode_fs_unwatch(req, wid):
    """FS_WATCH remove: ``req:v 1:u8 wid:v``."""
    _check_id(wid, "watch id")
    return _vb(req) + b"\x01" + _vb(wid)


@_decoder
def _decode_fs_watch(mv):
    """-> (req, op, path or wid)"""
    req, p = _uv(mv, 0)
    op = mv[p]
    if op == WA_ADD:
        return req, op, _fs_path(mv[p + 1:])
    if op == WA_REMOVE:
        wid, p = _uv(mv, p + 1)
        _end(mv, p)
        if not 1 <= wid <= MAX_ID:
            raise ProtocolError("bad watch id")
        return req, op, wid
    raise ProtocolError("FS_WATCH op %d" % op)


decode_fs_watch = _decode_fs_watch


def encode_fs_result(req, ok, result=None):
    """FS_RESULT: ``req:v status:u8 (0 ok, 1 error) result:JSON``, as
    REPLY; an error is ``{"error": code, "message": ..., "errno"?: n}``."""
    return encode_reply(req, ok, result)


@_decoder
def _decode_fs_result(mv):
    """-> (req, ok, result)"""
    return decode_reply(mv)


decode_fs_result = _decode_fs_result


def fs_rows_parts(req, lid, version, total, state, first, nrows, block):
    """FS_ROWS as ``(prefix, block)``: ``req:v lid:v version:v total:v
    state:u8 first:v nrows:v`` then ``nrows`` rows, each ``FS_ROW`` (type,
    flags, mode:u32, size:i64, mtime_ns:i64, name length:u16) and the name
    bytes. ``block`` is the rows already packed (``pack_fs_row``)."""
    _check_id(lid, "listing id")
    if state not in (LS_STATTING, LS_DONE) or not (_isint(nrows) and 0 <= nrows <= MAX_WINDOW):
        raise ProtocolError("bad FS_ROWS header")
    return b"".join((_vb(req), _vb(lid), _vb(version), _vb(total), _SMALL[state],
                     _vb(first), _vb(nrows))), block


def pack_fs_row(name, etype, flags, mode, size, mtime_ns):
    return FS_ROW.pack(etype, flags, mode, size, mtime_ns, len(name)) + name


def encode_fs_rows(req, lid, version, total, state, first, rows):
    """FS_ROWS from ``rows`` = ``[(name bytes, type, flags, mode, size,
    mtime_ns)]`` (tests and small answers)."""
    try:
        block = b"".join(pack_fs_row(bytes(r[0]), *r[1:]) for r in rows)
    except (struct.error, TypeError, ValueError) as e:
        raise ProtocolError("bad row: %s" % e) from None
    a, b = fs_rows_parts(req, lid, version, total, state, first, len(rows), block)
    return a + b


@_decoder
def _decode_fs_rows(mv):
    """-> (req, lid, version, total, state, first, rows) with rows
    ``[(name bytes, type, flags, mode, size, mtime_ns)]``"""
    req, p = _uv(mv, 0)
    lid, p = _uv(mv, p)
    version, p = _uv(mv, p)
    total, p = _uv(mv, p)
    state = mv[p]
    first, p = _uv(mv, p + 1)
    nrows, p = _uv(mv, p)
    if not 1 <= lid <= MAX_ID or state > LS_DONE or nrows > MAX_WINDOW:
        raise ProtocolError("bad FS_ROWS header")
    rows = []
    size = FS_ROW.size
    for _ in range(nrows):
        etype, flags, mode, sz, mt, n = FS_ROW.unpack_from(mv, p)
        if etype > T_BLK or flags & ~0x1F:
            raise ProtocolError("bad FS_ROWS row")
        name, p = _take(mv, p + size, n)
        rows.append((bytes(name), etype, flags, mode, sz, mt))
    _end(mv, p)
    return req, lid, version, total, state, first, rows


decode_fs_rows = _decode_fs_rows


def encode_fs_data(req, size, mtime_ns, offset, data):
    """FS_DATA: ``req:v size:v mtime_ns:zz offset:v data`` (rest): the
    file's size and mtime when it was read, so a client cache sees a change."""
    if len(data) > FS_READ_MAX:
        raise ProtocolError("FS_DATA over %d bytes" % FS_READ_MAX)
    return b"".join((_vb(req), _vb(size), _vb(_zz(mtime_ns)), _vb(offset), bytes(data)))


@_decoder
def _decode_fs_data(mv):
    """-> (req, size, mtime_ns, offset, data memoryview)"""
    req, p = _uv(mv, 0)
    size, p = _uv(mv, p)
    z, p = _uv(mv, p)
    offset, p = _uv(mv, p)
    if len(mv) - p > FS_READ_MAX:
        raise ProtocolError("FS_DATA over %d bytes" % FS_READ_MAX)
    return req, size, _unzz(z), offset, mv[p:]


decode_fs_data = _decode_fs_data


def encode_fs_listing_event(lid, version, total, statted, nraw, state):
    """FS_EVENT listing: ``0:u8 lid:v version:v total:v statted:v nraw:v
    state:u8``: progress of the stats, or a new order (``version`` grew:
    ask for the window again)."""
    _check_id(lid, "listing id")
    if state not in (LS_STATTING, LS_DONE):
        raise ProtocolError("bad listing state")
    return b"".join((b"\x00", _vb(lid), _vb(version), _vb(total), _vb(statted), _vb(nraw),
                     _SMALL[state]))


def encode_fs_watch_event(wid, mask, cookie=0, name=b""):
    """FS_EVENT watch: ``1:u8 wid:v mask:v cookie:v name`` (rest, raw bytes;
    empty for the watched path itself). ``cookie`` pairs W_MOVED_FROM and
    W_MOVED_TO of one rename."""
    _check_id(wid, "watch id")
    if not (_isint(mask) and 0 < mask <= _W_ALL):
        raise ProtocolError("bad watch mask %r" % (mask,))
    if isinstance(name, str):
        name = os.fsencode(name)
    return b"".join((b"\x01", _vb(wid), _vb(mask), _vb(cookie), bytes(name)))


@_decoder
def _decode_fs_event(mv):
    """-> (kind, params): listing ``(lid, version, total, statted, nraw,
    state)``, watch ``(wid, mask, cookie, name bytes)``"""
    kind = mv[0]
    if kind == EV_LISTING:
        vals = []
        p = 1
        for _ in range(5):
            v, p = _uv(mv, p)
            vals.append(v)
        state = mv[p]
        _end(mv, p + 1)
        if not 1 <= vals[0] <= MAX_ID or state > LS_DONE:
            raise ProtocolError("bad listing event")
        return kind, tuple(vals) + (state,)
    if kind == EV_WATCH:
        wid, p = _uv(mv, 1)
        mask, p = _uv(mv, p)
        cookie, p = _uv(mv, p)
        if not 1 <= wid <= MAX_ID or not 0 < mask <= _W_ALL:
            raise ProtocolError("bad watch event")
        return kind, (wid, mask, cookie, bytes(mv[p:]))
    raise ProtocolError("FS_EVENT kind %d" % kind)


decode_fs_event = _decode_fs_event


def fs_display(name):
    """A name (bytes) as text to show: undecodable bytes as ``\\xNN``."""
    return bytes(name).decode("utf-8", "backslashreplace")


NAMES.update({
    FS_LIST: "FS_LIST", FS_STAT: "FS_STAT", FS_READ: "FS_READ", FS_WRITE: "FS_WRITE",
    FS_WATCH: "FS_WATCH", FS_RESULT: "FS_RESULT", FS_ROWS: "FS_ROWS", FS_DATA: "FS_DATA",
    FS_EVENT: "FS_EVENT",
})
CLIENT_TYPES = CLIENT_TYPES | FS_CLIENT_TYPES
SERVER_TYPES = SERVER_TYPES | FS_SERVER_TYPES
DECODERS.update({
    FS_LIST: decode_fs_list, FS_STAT: decode_fs_stat, FS_READ: decode_fs_read,
    FS_WRITE: decode_fs_write, FS_WATCH: decode_fs_watch, FS_RESULT: decode_fs_result,
    FS_ROWS: decode_fs_rows, FS_DATA: decode_fs_data, FS_EVENT: decode_fs_event,
})
__all__ += [
    "FS_LIST", "FS_STAT", "FS_READ", "FS_WRITE", "FS_WATCH", "FS_RESULT", "FS_ROWS",
    "FS_DATA", "FS_EVENT", "FS_CLIENT_TYPES", "FS_SERVER_TYPES", "FS_ROW",
    "MAX_WINDOW", "MAX_FS_PATH", "FS_READ_MAX",
    "encode_fs_open", "encode_fs_window", "encode_fs_sort", "encode_fs_close",
    "decode_fs_list", "encode_fs_stat", "decode_fs_stat", "encode_fs_read",
    "decode_fs_read", "encode_fs_write_begin", "encode_fs_write_data",
    "encode_fs_write_commit", "encode_fs_write_abort", "decode_fs_write",
    "encode_fs_watch", "encode_fs_unwatch", "decode_fs_watch",
    "encode_fs_result", "decode_fs_result", "fs_rows_parts", "pack_fs_row",
    "encode_fs_rows", "decode_fs_rows", "encode_fs_data", "decode_fs_data",
    "encode_fs_listing_event", "encode_fs_watch_event", "decode_fs_event", "fs_display",
    "encode_fs_find", "encode_fs_prefix", "encode_fs_names", "encode_fs_mkdir",
]


# ---- archives as folders (F5.1; only between peers that agreed on CAP_FS) -------
# An archive is addressed by a *chain*, a field of its own (never a magic
# string inside a path, which a real file name could equal): level 0 is the
# absolute path of the archive file; each further level is the path of a
# member of the level before that is itself an archive (archives inside
# archives, at most MAX_ARC_LEVELS levels in all). The directory or member
# inside the innermost archive follows as a relative path (raw bytes, b""
# for the top). Answers are the FS_RESULT / FS_DATA of the FS section; a
# listing opened by AR_OPEN lives in the same per-client store as LS_OPEN
# listings (LS_WINDOW, LS_SORT, LS_FIND, LS_PREFIX, LS_NAMES, LS_CLOSE).
FS_ARC = 0x2E               # client -> server: ``req:v op:u8 ...``
AR_OPEN = 0                 # list a directory inside an archive
AR_READ = 1                 # a byte range of a member
AR_STAT = 2                 # a member's stat; b"" member: the archive's summary
MAX_ARC_LEVELS = 3


def _arc_chain(chain):
    if isinstance(chain, (bytes, str)) or not 1 <= len(chain) <= MAX_ARC_LEVELS:
        raise ProtocolError("an archive chain has 1 to %d levels" % MAX_ARC_LEVELS)
    out = [_vb(len(chain))]
    for k, lv in enumerate(chain):
        b = _fs_path(lv) if k == 0 else _arc_member(lv, empty=False)
        out.append(_vb(len(b)))
        out.append(b)
    return b"".join(out)


def _arc_member(m, empty=True):
    if isinstance(m, str):
        m = m.encode("utf-8", "surrogateescape")
    if not isinstance(m, (bytes, bytearray, memoryview)):
        raise ProtocolError("a member path must be bytes or str")
    m = bytes(m)
    if (not m and not empty) or b"\0" in m or len(m) > MAX_FS_PATH:
        raise ProtocolError("a member path is at most %d bytes without NUL" % MAX_FS_PATH)
    return m


def _darc_chain(mv, p):
    n, p = _uv(mv, p)
    if not 1 <= n <= MAX_ARC_LEVELS:
        raise ProtocolError("bad archive chain")
    out = []
    for k in range(n):
        ln, p = _uv(mv, p)
        b, p = _take(mv, p, ln)
        out.append(_fs_path(b) if k == 0 else _arc_member(b, empty=False))
    return tuple(out), p


def encode_fs_arc_open(req, chain, inner=b"", sort=SORT_NAME, flags=0, mask=""):
    """FS_ARC open: ``req:v 0:u8 sort:u8 flags:u8 mlen:v mask chain inner``
    (rest). Answer: FS_RESULT ``{listing, version, total, nraw, statted,
    state, format, truncated, unsafe, damaged, index}`` (the listing is
    complete: state LS_DONE)."""
    _check_sort(sort, flags)
    return b"".join((_vb(req), b"\x00", bytes((sort, flags)), _mask(mask), _arc_chain(chain),
                     _arc_member(inner)))


def encode_fs_arc_read(req, chain, member, offset, length):
    """FS_ARC read: ``req:v 1:u8 offset:v length:v chain member`` (rest).
    Answer: FS_DATA (``size`` the member's, ``mtime_ns`` its time) with at
    most FS_READ_MAX bytes."""
    if not (_isint(offset) and 0 <= offset <= _MAX_OFF and _isint(length) and 0 <= length <= _U64):
        raise ProtocolError("bad read range %r+%r" % (offset, length))
    return b"".join((_vb(req), b"\x01", _vb(offset), _vb(length), _arc_chain(chain),
                     _arc_member(member, empty=False)))


def encode_fs_arc_stat(req, chain, member=b""):
    """FS_ARC stat: ``req:v 2:u8 chain member`` (rest; empty: the archive).
    Answer: FS_RESULT."""
    return b"".join((_vb(req), b"\x02", _arc_chain(chain), _arc_member(member)))


@_decoder
def _decode_fs_arc(mv):
    """-> (req, op, params): open ``(sort, flags, mask, chain, inner)``,
    read ``(offset, length, chain, member)``, stat ``(chain, member)``"""
    req, p = _uv(mv, 0)
    op = mv[p]
    p += 1
    if op == AR_OPEN:
        sort, flags = mv[p], mv[p + 1]
        _check_sort(sort, flags)
        mask, p = _dmask(mv, p + 2)
        chain, p = _darc_chain(mv, p)
        return req, op, (sort, flags, mask, chain, _arc_member(mv[p:]))
    if op == AR_READ:
        offset, p = _uv(mv, p)
        length, p = _uv(mv, p)
        if offset > _MAX_OFF:
            raise ProtocolError("read offset out of range")
        chain, p = _darc_chain(mv, p)
        return req, op, (offset, length, chain, _arc_member(mv[p:], empty=False))
    if op == AR_STAT:
        chain, p = _darc_chain(mv, p)
        return req, op, (chain, _arc_member(mv[p:]))
    raise ProtocolError("FS_ARC op %d" % op)


decode_fs_arc = _decode_fs_arc

NAMES[FS_ARC] = "FS_ARC"
FS_CLIENT_TYPES = FS_CLIENT_TYPES | frozenset((FS_ARC,))
CLIENT_TYPES = CLIENT_TYPES | frozenset((FS_ARC,))
DECODERS[FS_ARC] = decode_fs_arc
__all__ += ["FS_ARC", "AR_OPEN", "AR_READ", "AR_STAT", "MAX_ARC_LEVELS", "encode_fs_arc_open",
            "encode_fs_arc_read", "encode_fs_arc_stat", "decode_fs_arc"]


# ---- file-manager model (F3; only between peers that agreed on CAP_FS) ---------
# The server keeps the model of every file-manager pane (``conmux.fm_model``);
# a client asks for it, sends small patches, and gets every change made by
# any client (or by the server: the companion shell's directory).

FM = 0x2D                   # client -> server
FM_STATE = 0x6C             # server -> client
# FM operations
FM_GET = 0                  # send me the whole model (FM_STATE full)
FM_SET = 1                  # apply this patch
FM_SHELL = 2                # start the pane's companion shell now
FM_INSERT = 3               # type this word (quoted for the shell) on its command line
# FM_STATE kinds
FMS_FULL = 0                # body: the whole model
FMS_PATCH = 1               # body: a patch that was applied
FMS_GONE = 2                # the pane is not a file-manager pane (any more); body {error, message}


def encode_fm(req, pane, op, body=None):
    """FM: ``req:v pane:v op:u8 body:JSON``. ``req`` (client-chosen, 0 for
    none) comes back in the FM_STATE that answers FM_GET or acknowledges
    FM_SET."""
    _check_id(pane, "pane id")
    if not (_isint(req) and 0 <= req <= _U64):
        raise ProtocolError("bad request id %r" % (req,))
    if op not in (FM_GET, FM_SET, FM_SHELL, FM_INSERT):
        raise ProtocolError("bad FM op %r" % (op,))
    return b"".join((_vb(req), _vb(pane), _SMALL[op], _jdump(body) if body else b""))


@_decoder
def _decode_fm(mv):
    """-> (req, pane, op, body dict)"""
    req, p = _uv(mv, 0)
    pane, p = _uv(mv, p)
    op = mv[p]
    if not 1 <= pane <= MAX_ID or op > FM_INSERT:
        raise ProtocolError("bad FM header")
    return req, pane, op, _jload(mv[p + 1:])


decode_fm = _decode_fm


def encode_fm_state(req, pane, rev, kind, origin, body):
    """FM_STATE: ``req:v pane:v rev:v kind:u8 from:v body:JSON``. ``rev``
    counts the changes of that pane's model; ``from`` is the ``client_id``
    whose patch it was (0: the server); ``req`` is the FM request it
    answers (0: a change made by someone else)."""
    _check_id(pane, "pane id")
    if kind not in (FMS_FULL, FMS_PATCH, FMS_GONE):
        raise ProtocolError("bad FM_STATE kind %r" % (kind,))
    for v in (req, rev, origin):
        if not (_isint(v) and 0 <= v <= _U64):
            raise ProtocolError("bad FM_STATE field %r" % (v,))
    return b"".join((_vb(req), _vb(pane), _vb(rev), _SMALL[kind], _vb(origin),
                     _jdump(body) if body else b""))


@_decoder
def _decode_fm_state(mv):
    """-> (req, pane, rev, kind, from, body dict)"""
    req, p = _uv(mv, 0)
    pane, p = _uv(mv, p)
    rev, p = _uv(mv, p)
    kind = mv[p]
    origin, p = _uv(mv, p + 1)
    if not 1 <= pane <= MAX_ID or kind > FMS_GONE:
        raise ProtocolError("bad FM_STATE header")
    return req, pane, rev, kind, origin, _jload(mv[p:])


decode_fm_state = _decode_fm_state

NAMES.update({FM: "FM", FM_STATE: "FM_STATE"})
CLIENT_TYPES = CLIENT_TYPES | frozenset((FM,))
SERVER_TYPES = SERVER_TYPES | frozenset((FM_STATE,))
DECODERS.update({FM: decode_fm, FM_STATE: decode_fm_state})
__all__ += ["FM", "FM_STATE", "encode_fm", "decode_fm", "encode_fm_state", "decode_fm_state"]

# ---- jobs (F2; only between peers that agreed on CAP_JOBS) ----------------------
# Copy, move, delete, ... run in the job host (``conmux.jobhost``); the server
# routes these messages (``conmux.jobs``). Bodies are JSON objects; paths in
# them are ``os.fsdecode`` strings (surrogateescape; the JSON is ASCII, so a
# name that is not UTF-8 survives and ``os.fsencode`` gives the bytes back).

JOB_REQ = 0x30              # client -> server: ``req:v op:u8 body:JSON``
JOB_RESULT = 0x70           # server -> client: ``req:v status:u8 result:JSON`` (as REPLY)
JOB_EVENT = 0x71            # server -> client: ``kind:u8 body:JSON``, unsolicited

JOB_CLIENT_TYPES = frozenset((JOB_REQ,))
JOB_SERVER_TYPES = frozenset((JOB_RESULT, JOB_EVENT))

# JOB_REQ operations (START, CONTROL and ANSWER: not for read-only clients)
JR_START = 0                # {op, sources, target, options} -> {job}
JR_LIST = 1                 # {} -> {jobs, history}
JR_CONTROL = 2              # {job, action, value} -> {job state}
JR_ANSWER = 3               # {job, question, answer, all, name} -> {}
JR_WATCH = 4                # {on: bool} -> {jobs}: JOB_EVENTs to this client or not
_JR_LAST = JR_WATCH
# JOB_EVENT kinds
JE_PROGRESS = 0             # {job, state, bytes, bytes_total, files, files_total, current, speed, eta}
JE_STATE = 1                # the job's summary after a change of state
JE_QUESTION = 2             # {job, question, kind, path, target, choices, ...}
JE_ANSWERED = 3             # {job, question, answer}: drop it from the screen
JE_FILE = 4                 # {job, path, error, message}: one file failed or was skipped
JE_HOST = 5                 # {state: "up" | "gone", pid}
_JE_LAST = JE_HOST
MAX_JOB_BODY = 1 << 20      # bytes of a JOB_REQ body


def encode_job_req(req, op, body=None):
    """JOB_REQ: ``req:v op:u8 body:JSON``."""
    if not (_isint(op) and 0 <= op <= _JR_LAST):
        raise ProtocolError("bad JOB_REQ op %r" % (op,))
    b = _jdump(body or {})
    if len(b) > MAX_JOB_BODY:
        raise ProtocolError("JOB_REQ body over %d bytes" % MAX_JOB_BODY)
    return _vb(req) + _SMALL[op] + b


@_decoder
def _decode_job_req(mv):
    """-> (req, op, body dict)"""
    req, p = _uv(mv, 0)
    op = mv[p]
    if op > _JR_LAST:
        raise ProtocolError("JOB_REQ op %d" % op)
    if len(mv) - p - 1 > MAX_JOB_BODY:
        raise ProtocolError("JOB_REQ body over %d bytes" % MAX_JOB_BODY)
    return req, op, _jload(mv[p + 1:])


decode_job_req = _decode_job_req


def encode_job_result(req, ok, result=None):
    """JOB_RESULT: as REPLY; an error is ``{"error": code, "message": ...}``."""
    return encode_reply(req, ok, result)


@_decoder
def _decode_job_result(mv):
    """-> (req, ok, result)"""
    return decode_reply(mv)


decode_job_result = _decode_job_result


def encode_job_event(kind, body):
    """JOB_EVENT: ``kind:u8 body:JSON``."""
    if not (_isint(kind) and 0 <= kind <= _JE_LAST):
        raise ProtocolError("bad JOB_EVENT kind %r" % (kind,))
    return _SMALL[kind] + _jdump(body)


@_decoder
def _decode_job_event(mv):
    """-> (kind, body dict)"""
    kind = mv[0]
    if kind > _JE_LAST:
        raise ProtocolError("JOB_EVENT kind %d" % kind)
    return kind, _jload(mv[1:])


decode_job_event = _decode_job_event


NAMES.update({JOB_REQ: "JOB_REQ", JOB_RESULT: "JOB_RESULT", JOB_EVENT: "JOB_EVENT"})
CLIENT_TYPES = CLIENT_TYPES | JOB_CLIENT_TYPES
SERVER_TYPES = SERVER_TYPES | JOB_SERVER_TYPES
DECODERS.update({JOB_REQ: decode_job_req, JOB_RESULT: decode_job_result,
                 JOB_EVENT: decode_job_event})
__all__ += [
    "JOB_REQ", "JOB_RESULT", "JOB_EVENT", "JOB_CLIENT_TYPES", "JOB_SERVER_TYPES",
    "JR_START", "JR_LIST", "JR_CONTROL", "JR_ANSWER", "JR_WATCH",
    "JE_PROGRESS", "JE_STATE", "JE_QUESTION", "JE_ANSWERED", "JE_FILE", "JE_HOST",
    "encode_job_req", "decode_job_req", "encode_job_result", "decode_job_result",
    "encode_job_event", "decode_job_event",
]


# ---- editor sessions (F4.2; only between peers that agreed on CAP_FS) -----------
# The server keeps a replica of every open editor (``conmux.edit_server``):
# a piece table over the file plus a swap journal in the state dir. The
# client edits locally and streams the operation log (EDIT_OPS); the
# original's bytes come from the replica's own open file (ED_READ), so a
# file replaced on disk under the editor does not change what it edits.

EDIT = 0x34                 # client -> server: ``req:v op:u8 eid:v body``
EDIT_OPS = 0x35             # client -> server: ``eid:v gen:v records`` (no answer)
EDIT_RESULT = 0x74          # server -> client: ``req:v status:u8 result:JSON`` (as REPLY)
EDIT_DATA = 0x75            # server -> client: ``eid:v gen:v kind:u8 offset:v data``
EDIT_EVENT = 0x76           # server -> client: ``eid:v kind:u8 body:JSON``
# EDIT operations
ED_OPEN = 0                 # JSON {path, pane, answer?, view?}; eid 0
ED_READ = 1                 # ``gen:v offset:v length:v``: bytes of the original
ED_SAVE = 2                 # JSON {path?, force?}
ED_CLOSE = 3                # JSON {discard?}
ED_RELOAD = 4               # JSON {}: drop the edits, edit the file as it is on disk now
# EDIT_DATA kinds
EDD_ORIG = 0                # bytes of the original at ``offset`` (answer to ED_READ)
EDD_LOG = 1                 # a piece of the operation log (after an ED_OPEN result)
EDD_LOG_END = 2             # the last piece of it
# EDIT_EVENT kinds
EDE_REOPEN = 0              # what you show is stale (rebased, refused batch): open again
EDE_FREE = 1                # the writer left: open again to edit
#: bytes of one ED_READ / EDD_ORIG
EDIT_READ_MAX = 1 << 20
#: bytes of the records of one EDIT_OPS
EDIT_OPS_MAX = 15 << 20
_ED_JSON_OPS = (ED_OPEN, ED_SAVE, ED_CLOSE, ED_RELOAD)


def encode_edit(req, op, eid=0, body=None):
    """EDIT with a JSON body (ED_OPEN, ED_SAVE, ED_CLOSE, ED_RELOAD)."""
    if op not in _ED_JSON_OPS:
        raise ProtocolError("bad EDIT op %r" % (op,))
    if not (_isint(req) and 0 <= req <= _U64):
        raise ProtocolError("bad request id %r" % (req,))
    _check_id(eid, "edit id", zero=op == ED_OPEN)
    return b"".join((_vb(req), _SMALL[op], _vb(eid), _jdump(body) if body else b""))


def encode_edit_read(eid, gen, offset, length):
    """EDIT ED_READ: ``0:v 1:u8 eid:v gen:v offset:v length:v`` (1 to
    EDIT_READ_MAX bytes). Answer: EDIT_DATA ``EDD_ORIG``."""
    _check_id(eid, "edit id")
    if not (_isint(gen) and 0 <= gen <= _U64 and _isint(offset) and 0 <= offset <= _MAX_OFF
            and _isint(length) and 1 <= length <= EDIT_READ_MAX):
        raise ProtocolError("bad ED_READ %r %r+%r" % (gen, offset, length))
    return b"".join((b"\x00", _SMALL[ED_READ], _vb(eid), _vb(gen), _vb(offset), _vb(length)))


@_decoder
def _decode_edit(mv):
    """-> (req, op, eid, params): a dict for the JSON ops, ``(gen, offset,
    length)`` for ED_READ"""
    req, p = _uv(mv, 0)
    op = mv[p]
    eid, p = _uv(mv, p + 1)
    if op == ED_READ:
        gen, p = _uv(mv, p)
        off, p = _uv(mv, p)
        n, p = _uv(mv, p)
        _end(mv, p)
        if not 1 <= eid <= MAX_ID or off > _MAX_OFF or not 1 <= n <= EDIT_READ_MAX:
            raise ProtocolError("bad ED_READ")
        return req, op, eid, (gen, off, n)
    if op not in _ED_JSON_OPS:
        raise ProtocolError("EDIT op %d" % op)
    if eid > MAX_ID or (op != ED_OPEN and eid == 0):
        raise ProtocolError("bad edit id")
    return req, op, eid, _jload(mv[p:])


decode_edit = _decode_edit


def encode_edit_ops(eid, gen, records):
    """EDIT_OPS: ``eid:v gen:v records`` (rest: ``editbuf.OpLog`` records,
    1 to EDIT_OPS_MAX bytes)."""
    _check_id(eid, "edit id")
    if not (_isint(gen) and 0 <= gen <= _U64) or not 1 <= len(records) <= EDIT_OPS_MAX:
        raise ProtocolError("bad EDIT_OPS")
    return b"".join((_vb(eid), _vb(gen), bytes(records)))


@_decoder
def _decode_edit_ops(mv):
    """-> (eid, gen, records memoryview)"""
    eid, p = _uv(mv, 0)
    gen, p = _uv(mv, p)
    n = len(mv) - p
    if not 1 <= eid <= MAX_ID or not 1 <= n <= EDIT_OPS_MAX:
        raise ProtocolError("bad EDIT_OPS")
    return eid, gen, mv[p:]


decode_edit_ops = _decode_edit_ops


def encode_edit_result(req, ok, result=None):
    """EDIT_RESULT: as REPLY (``req:v status:u8 result:JSON``)."""
    return encode_reply(req, ok, result)


@_decoder
def _decode_edit_result(mv):
    """-> (req, ok, result)"""
    return decode_reply(mv)


decode_edit_result = _decode_edit_result


def edit_data_parts(eid, gen, kind, offset, data):
    """EDIT_DATA as ``(prefix, data)``."""
    _check_id(eid, "edit id")
    if kind not in (EDD_ORIG, EDD_LOG, EDD_LOG_END) or len(data) > EDIT_READ_MAX:
        raise ProtocolError("bad EDIT_DATA")
    return b"".join((_vb(eid), _vb(gen), _SMALL[kind], _vb(offset))), data


def encode_edit_data(eid, gen, kind, offset, data):
    a, b = edit_data_parts(eid, gen, kind, offset, data)
    return a + bytes(b)


@_decoder
def _decode_edit_data(mv):
    """-> (eid, gen, kind, offset, data memoryview)"""
    eid, p = _uv(mv, 0)
    gen, p = _uv(mv, p)
    kind = mv[p]
    off, p = _uv(mv, p + 1)
    if not 1 <= eid <= MAX_ID or kind > EDD_LOG_END or len(mv) - p > EDIT_READ_MAX:
        raise ProtocolError("bad EDIT_DATA")
    return eid, gen, kind, off, mv[p:]


decode_edit_data = _decode_edit_data


def encode_edit_event(eid, kind, body=None):
    _check_id(eid, "edit id")
    if kind not in (EDE_REOPEN, EDE_FREE):
        raise ProtocolError("bad EDIT_EVENT kind %r" % (kind,))
    return b"".join((_vb(eid), _SMALL[kind], _jdump(body) if body else b""))


@_decoder
def _decode_edit_event(mv):
    """-> (eid, kind, body dict)"""
    eid, p = _uv(mv, 0)
    kind = mv[p]
    if not 1 <= eid <= MAX_ID or kind > EDE_FREE:
        raise ProtocolError("bad EDIT_EVENT")
    return eid, kind, _jload(mv[p + 1:])


decode_edit_event = _decode_edit_event

NAMES.update({EDIT: "EDIT", EDIT_OPS: "EDIT_OPS", EDIT_RESULT: "EDIT_RESULT",
              EDIT_DATA: "EDIT_DATA", EDIT_EVENT: "EDIT_EVENT"})
EDIT_SERVER_TYPES = frozenset((EDIT_RESULT, EDIT_DATA, EDIT_EVENT))
CLIENT_TYPES = CLIENT_TYPES | frozenset((EDIT, EDIT_OPS))
SERVER_TYPES = SERVER_TYPES | EDIT_SERVER_TYPES
DECODERS.update({EDIT: decode_edit, EDIT_OPS: decode_edit_ops, EDIT_RESULT: decode_edit_result,
                 EDIT_DATA: decode_edit_data, EDIT_EVENT: decode_edit_event})
__all__ += ["EDIT", "EDIT_OPS", "EDIT_RESULT", "EDIT_DATA", "EDIT_EVENT", "EDIT_SERVER_TYPES",
            "encode_edit", "encode_edit_read", "decode_edit", "encode_edit_ops",
            "decode_edit_ops", "encode_edit_result", "decode_edit_result", "edit_data_parts",
            "encode_edit_data", "decode_edit_data", "encode_edit_event", "decode_edit_event"]

#: What a files-only connection (HELLO mode "files", F7.8) may send: the
#: file-system messages (FS_ARC included), JOB_REQ, DETACH, ERROR, EXT and
#: RESIZE; anything else closes it with E_DENIED.
FILES_MODE_TYPES = FS_CLIENT_TYPES | JOB_CLIENT_TYPES | frozenset((DETACH, ERROR, EXT, RESIZE))
__all__ += ["HELLO_MODES", "FILES_MODE_TYPES"]


# ---- I/O -----------------------------------------------------------------------

_IOV_MAX = 1024
_MIN_FREE = 4096
_SHRINK = 1 << 20


class Reader:
    """Frames from a socket (``recv_into``) or a file descriptor (``os.readv``,
    for pipes), into one reusable buffer that grows to the largest frame seen
    and shrinks back when empty.

    ``read()`` is a generator: it receives what is available and yields
    ``(type, payload)`` for every complete frame, payload a ``memoryview``
    into the buffer that stays valid only until the generator is resumed
    (``bytes(payload)`` to keep it). On a non-blocking source it never
    blocks; on a blocking one it blocks in at most one receive. Afterwards
    ``eof`` tells whether the peer closed. Raises ``ProtocolError`` for an
    oversize length, ``UnknownMessage`` for a type outside ``accept`` (both
    from the header, before the payload is read or space allocated), and
    ``ProtocolError`` at EOF inside a frame; ``OSError`` from the source
    (reset, ...) propagates.
    """

    def __init__(self, source=None, accept=None, size=65536, max_payload=MAX_PAYLOAD):
        if isinstance(source, int):
            self._fd, self._sock = source, None
        else:
            self._fd, self._sock = None, source
        self.accept = None if accept is None else frozenset(accept)
        self.max_payload = max_payload
        self._init = max(size, 64)
        self._buf = bytearray(self._init)
        self._mv = memoryview(self._buf)
        self._r = 0
        self._w = 0
        self.eof = False

    @property
    def buffered(self):
        """Bytes received and not yet yielded."""
        return self._w - self._r

    def _next(self):
        r = self._r
        if self._w - r < HEADER_SIZE:
            return None
        length, mtype = HEADER.unpack_from(self._buf, r)
        if length > self.max_payload:
            raise ProtocolError("frame length %d over the %d byte limit" % (length, self.max_payload))
        acc = self.accept
        if acc is None:
            if mtype not in NAMES:
                raise UnknownMessage(mtype)
        elif mtype not in acc:
            raise UnknownMessage(mtype, mtype in NAMES)
        end = r + HEADER_SIZE + length
        if end > self._w:
            return None
        self._r = end
        return mtype, self._mv[r + HEADER_SIZE:end]

    def _need(self):
        """Bytes the frame at the read position needs in total; the length
        is checked before anything is allocated for it."""
        if self._w - self._r < HEADER_SIZE:
            return HEADER_SIZE
        length = HEADER.unpack_from(self._buf, self._r)[0]
        if length > self.max_payload:
            raise ProtocolError("frame length %d over the %d byte limit" % (length, self.max_payload))
        return HEADER_SIZE + length

    def _room(self, extra=0):
        """Make room for the current frame (and ``extra`` bytes); return the
        free space at the end of the buffer."""
        pending = self._w - self._r
        cap = len(self._buf)
        if pending == 0:
            self._r = self._w = 0
            if cap > _SHRINK and cap > self._init and not extra:
                self._buf = bytearray(self._init)
                self._mv = memoryview(self._buf)
                cap = self._init
        need = max(self._need(), pending + extra)
        if need > cap:
            # A new buffer: memoryviews the caller still holds keep the old one.
            new = bytearray(max(need, min(cap * 2, HEADER_SIZE + self.max_payload)))
            new[0:pending] = self._mv[self._r:self._w]
            self._buf, self._mv = new, memoryview(new)
            self._r, self._w = 0, pending
        elif self._r and cap - self._w < max(need - pending, _MIN_FREE):
            self._buf[0:pending] = bytes(self._mv[self._r:self._w])
            self._r, self._w = 0, pending
        return len(self._buf) - self._w

    def _recv(self, space):
        try:
            if self._sock is not None:
                return self._sock.recv_into(self._mv[self._w:self._w + space])
            return os.readv(self._fd, [self._mv[self._w:self._w + space]])
        except (BlockingIOError, InterruptedError):
            return None

    def read(self):
        """One receive (when no complete frame is buffered already), then
        every complete frame. With level-triggered selectors, call it on
        each readable event; the buffer grows to the frame being received,
        so a large frame needs few calls."""
        m = self._next()
        if m is None and not self.eof:
            n = self._recv(self._room())
            if n is None:
                return
            if n == 0:
                self.eof = True
            else:
                self._w += n
            m = self._next()
        while m is not None:
            yield m
            m = self._next()
        if self.eof and self._w > self._r:
            raise ProtocolError("connection closed inside a frame")

    def messages(self):
        """Yield the complete frames already buffered (after ``feed``)."""
        m = self._next()
        while m is not None:
            yield m
            m = self._next()

    def feed(self, data):
        """Append bytes received some other way (tests, a handed-over
        buffer)."""
        n = len(data)
        self._room(n)
        self._buf[self._w:self._w + n] = data
        self._w += n

    def unparsed(self):
        """The bytes received and not yet yielded (a server upgrade hands
        them to the new process, which ``feed``s them)."""
        return bytes(self._mv[self._r:self._w])


class Writer:
    """Frames to a socket (``sendmsg``) or a file descriptor (``os.writev``).

    ``send(type, *parts)`` writes the header and the parts with one
    gather call, without joining them. What the kernel does not take is
    queued as memoryviews (parts that are not ``bytes`` are copied when
    queued, so a caller may reuse its buffers); ``pending`` is then true,
    the caller selects for writability and calls ``flush()``. Frames sent
    while ``pending`` is true go to the end of the queue, so order is kept.
    ``queued`` is the number of bytes waiting. ``OSError`` (EPIPE, reset)
    propagates. On a blocking socket ``while w.pending: w.flush()`` finishes.
    """

    def __init__(self, sink):
        if isinstance(sink, int):
            self._fd, self._sock = sink, None
            self._sendv = self._writev
        else:
            self._fd, self._sock = None, sink
            self._sendv = sink.sendmsg if hasattr(sink, "sendmsg") else self._send_joined
        self._q = collections.deque()
        self.queued = 0

    @property
    def pending(self):
        return bool(self._q)

    def _writev(self, bufs):
        return os.writev(self._fd, bufs)

    def _send_joined(self, bufs):  # platforms without sendmsg (Windows tests)
        return self._sock.send(b"".join(bufs))

    def send(self, mtype, *parts):
        """Send one frame; True when it went out whole, False when part of it
        is queued."""
        total = 0
        for p in parts:
            total += len(p)
        if total > MAX_PAYLOAD:
            raise ProtocolError("payload of %d bytes over the 16 MiB limit" % total)
        bufs = [HEADER.pack(total, mtype)]
        bufs.extend(parts)
        if self._q:
            self._queue(bufs, 0)
            return False
        try:
            n = self._sendv(bufs)
        except (BlockingIOError, InterruptedError):
            n = 0
        if n == total + HEADER_SIZE:
            return True
        self._queue(bufs, n)
        return False

    def _queue(self, bufs, skip):
        q = self._q
        for b in bufs:
            size = len(b)
            if skip >= size:
                skip -= size
                continue
            obj = b.obj if isinstance(b, memoryview) else b
            if type(obj) is bytes:
                mv = memoryview(b)[skip:]
            else:
                mv = memoryview(bytes(memoryview(b)[skip:]))
            skip = 0
            q.append(mv)
            self.queued += len(mv)

    def flush(self):
        """Send what is queued; True when the queue is empty."""
        q = self._q
        while q:
            bufs = list(itertools.islice(q, _IOV_MAX))
            offered = 0
            for b in bufs:
                offered += len(b)
            try:
                n = self._sendv(bufs)
            except (BlockingIOError, InterruptedError):
                return False
            self.queued -= n
            left = n
            while left:
                b = q[0]
                if left >= len(b):
                    q.popleft()
                    left -= len(b)
                else:
                    q[0] = b[left:]
                    left = 0
            if n < offered:
                return False
        return True

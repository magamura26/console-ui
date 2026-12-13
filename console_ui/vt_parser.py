"""
vt_parser.py: the byte-stream parser of the terminal emulator (console_ui.vt).

The states are those of the DEC ANSI parser (vt100.net, "A parser for DEC's
ANSI-compatible video terminals"): ground, escape, escape intermediate, CSI
entry / param / intermediate / ignore, DCS entry / param / intermediate /
passthrough / ignore, OSC string and SOS / PM / APC string. Input is UTF-8,
decoded incrementally, so a chunk may end anywhere: inside a multi-byte
character, inside a sequence, inside a string body.

Two paths give the same events:

* the fast path, in ground state: one regular expression takes a stretch of
  printable ASCII with CR and LF, another takes one complete CSI, ESC or OSC
  sequence, a run of non-ASCII text or one C0 control;
* the state machine (``_slow``), one character at a time, for everything the
  fast path does not match: a sequence cut by the end of the chunk, a control
  inside a sequence, DCS / SOS / PM / APC strings, C1 controls.

Text leaves the parser as runs, never as single characters.

``Parser`` calls these methods; ``console_ui.vt.Vt`` overrides them:

    _plain(s, a, e)       s[a:e] is printable ASCII, CR and LF only
    _text(s)              a run of printable ASCII (from the default _plain)
    _utext(s)             a run of code points from U+00A0 up
    _c0(c)                one C0 control (or DEL), never ESC
    _c1(o)                one C1 control that is executed (IND, NEL, HTS, RI, ...)
    _csi(p, inter, final) p: parameter characters with the private marker
    _esc(inter, final)
    _osc(body, term, cut) term: the terminator seen; cut: body was truncated
    _dcs(p, inter, final, body, cut)

Limits (hostile input cannot grow the parser): at most 32 parameters, each
clamped at 65 535 (``params``); at most 2 intermediates (a longer sequence is
dropped by the handler); an OSC 52 body is cut at 100 KiB, every other string
body at 4 KiB; SOS, PM and APC bodies are not kept at all.

Pure Python, standard library only, Python 3.9.
"""
import codecs
import re

MAX_PARAMS = 32
MAX_VALUE = 65535
MAX_STRING = 4096
MAX_OSC52 = 100 * 1024
MAX_INTER = 2

# parser states
GROUND = 0
ESCAPE = 1
ESC_INTER = 2
CSI_ENTRY = 3
CSI_PARAM = 4
CSI_INTER = 5
CSI_IGNORE = 6
DCS_ENTRY = 7
DCS_PARAM = 8
DCS_INTER = 9
DCS_PASS = 10
DCS_IGNORE = 11
OSC_STRING = 12
SPA_STRING = 13         # SOS, PM, APC: ignored to the string terminator

STATE_NAMES = ("ground", "escape", "escape_intermediate", "csi_entry",
               "csi_param", "csi_intermediate", "csi_ignore", "dcs_entry",
               "dcs_param", "dcs_intermediate", "dcs_passthrough",
               "dcs_ignore", "osc_string", "sos_pm_apc_string")

#: a stretch the flood path may take: printable ASCII, CR, LF
_PLAIN = re.compile("[\x20-\x7e\r\n]+")

#: one complete token in ground state. ``lastindex`` names the alternative:
#: 3 CSI, 4 non-ASCII text, 5 C0, 7 ESC, 9 OSC.
_TOK = re.compile(
    "\x1b\\[([<=>?]?[0-9;:]*)([\x20-\x2f]*)([\x40-\x7e])"
    "|([\xa0-\U0010ffff]+)"
    "|([\x00-\x1a\x1c-\x1f\x7f])"
    "|\x1b([\x20-\x2f]*)([\x30-\x4f\x51-\x57\x59\x5a\x5c\x60-\x7e])"
    "|\x1b\\]([\x20-\x7e\xa0-\U0010ffff]*)(\x07|\x1b\\\\)"
)

_OSC_RUN = re.compile("[\x20-\x7e\xa0-\U0010ffff]+")
_DCS_RUN = re.compile("[\x00-\x17\x19\x1c-\x7e\xa0-\U0010ffff]+")
#: what a string that is ignored skips in one step
_SKIP_RUN = re.compile("[^\x18\x1a\x1b\x80-\x9f]+")

_PCACHE = {}


def params(p):
    """The numbers of a CSI / DCS parameter string, as a tuple of ints.

    ``p`` may start with a private marker (``< = > ?``), which is skipped.
    ``;`` and ``:`` both separate; an empty parameter is 0; a value is clamped
    at 65 535; numbers after the 32nd are dropped. Never empty: ``""`` is
    ``(0,)``.
    """
    got = _PCACHE.get(p)
    if got is not None:
        return got
    q = p[1:] if p[:1] in ("<", "=", ">", "?") else p
    if ":" in q:
        q = q.replace(":", ";")
    out = []
    for part in q.split(";", MAX_PARAMS)[:MAX_PARAMS]:
        if not part:
            out.append(0)
        elif len(part) > 5:
            out.append(MAX_VALUE if part.lstrip("0")[5:] else min(int(part), MAX_VALUE))
        else:
            v = int(part)
            out.append(v if v < MAX_VALUE else MAX_VALUE)
    got = tuple(out)
    if len(_PCACHE) > 2048:
        _PCACHE.clear()
    if len(p) <= 32:
        _PCACHE[p] = got
    return got


def subparams(p):
    """Like ``params`` but keeps the ``:`` groups: a tuple of tuples, one per
    ``;`` separated parameter. The same limits (32 numbers in all)."""
    q = p[1:] if p[:1] in ("<", "=", ">", "?") else p
    out = []
    left = MAX_PARAMS
    for part in q.split(";"):
        if left <= 0:
            break
        sub = []
        for x in part.split(":"):
            if left <= 0:
                break
            left -= 1
            if not x:
                sub.append(0)
            elif len(x) > 5 and x.lstrip("0")[5:]:
                sub.append(MAX_VALUE)
            else:
                sub.append(min(int(x), MAX_VALUE))
        out.append(tuple(sub))
    return tuple(out)


class Parser(object):
    """The parser alone. ``feed`` never raises, whatever the input."""

    def __init__(self):
        self._st = GROUND
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self._dpend = False         # the decoder holds part of a character
        self._pbuf = ""             # parameter characters, canonical
        self._pnum = 0              # separators seen in _pbuf
        self._pdig = 0              # digits kept of the current parameter
        self._ibuf = ""             # intermediates (at most MAX_INTER + 1)
        self._final = ""            # final of a DCS
        self._sbuf = []             # pieces of a string body
        self._slen = 0
        self._scap = MAX_STRING
        self._scut = False

    # ---- events (overridden) ---------------------------------------------
    def _plain(self, s, a, e):
        for part in re.findall("[\x20-\x7e]+|[\r\n]", s[a:e]):
            if part == "\r" or part == "\n":
                self._c0(part)
            else:
                self._text(part)

    def _text(self, s):
        pass

    def _utext(self, s):
        pass

    def _c0(self, c):
        pass

    def _c1(self, o):
        pass

    def _csi(self, p, inter, final):
        pass

    def _esc(self, inter, final):
        pass

    def _osc(self, body, term, cut):
        pass

    def _dcs(self, p, inter, final, body, cut):
        pass

    # ---- input -----------------------------------------------------------
    def _decode(self, data):
        if type(data) is str:
            return data
        if type(data) is not bytes:
            data = bytes(data)
        if not self._dpend and data.isascii():
            return data.decode("ascii")
        s = self._dec.decode(data)
        self._dpend = bool(self._dec.getstate()[0])
        return s

    def feed(self, data):
        """Parse ``data`` (bytes, or already decoded ``str``)."""
        s = self._decode(data)
        if s:
            self._run(s)

    def _run(self, s):
        n = len(s)
        pos = 0
        if self._st:
            pos = self._slow(s, 0, n)
        plain = _PLAIN.match
        tok = _TOK.match
        while pos < n:
            m = plain(s, pos)
            if m is not None:
                e = m.end()
                self._plain(s, pos, e)
                if e >= n:
                    break
                pos = e
            m = tok(s, pos)
            if m is None:
                pos = self._slow(s, pos, n)
                continue
            i = m.lastindex
            if i == 3:
                self._csi(m.group(1), m.group(2), m.group(3))
            elif i == 4:
                self._utext(m.group(4))
            elif i == 5:
                self._c0(m.group(5))
            elif i == 7:
                self._esc(m.group(6), m.group(7))
            else:
                body = m.group(8)
                cut = False
                if len(body) > MAX_STRING:
                    cap = MAX_OSC52 if body[:3] == "52;" else MAX_STRING
                    if len(body) > cap:
                        body = body[:cap]
                        cut = True
                self._osc(body, m.group(9), cut)
            pos = m.end()

    # ---- the state machine -------------------------------------------------
    def _clear(self):
        self._pbuf = ""
        self._pnum = 0
        self._pdig = 0
        self._ibuf = ""
        self._final = ""

    def _str_start(self):
        self._sbuf = []
        self._slen = 0
        self._scap = MAX_STRING
        self._scut = False

    def _str_put(self, piece):
        room = self._scap - self._slen
        if len(piece) > room:
            if self._scap == MAX_STRING and self._st == OSC_STRING:
                head = ("".join(self._sbuf) + piece)[:3]
                if head == "52;":
                    self._scap = MAX_OSC52
                    room = self._scap - self._slen
            if len(piece) > room:
                self._scut = True
                if room <= 0:
                    return
                piece = piece[:room]
        self._sbuf.append(piece)
        self._slen += len(piece)

    def _str_take(self):
        body = "".join(self._sbuf)
        self._sbuf = []
        self._slen = 0
        return body

    def _param(self, c):
        """One parameter character (digit, ``;`` or ``:``), kept canonical:
        no leading zeros, a value over 65 535 becomes 65535, nothing after
        the 32nd number."""
        if self._pnum >= MAX_PARAMS:
            return
        if c == ";" or c == ":":
            self._pnum += 1
            self._pdig = 0
            if self._pnum < MAX_PARAMS:
                self._pbuf += c
            return
        d = self._pdig
        if d == 0:
            self._pbuf += c
            self._pdig = 1
        elif d < 0:
            return                          # already clamped
        else:
            buf = self._pbuf
            if d == 1 and buf[-1] == "0":
                self._pbuf = buf[:-1] + c   # a leading zero
            elif d < 5:
                self._pbuf = buf + c
                self._pdig = d + 1
                if d == 4 and int(self._pbuf[-5:]) > MAX_VALUE:
                    self._pbuf = self._pbuf[:-5] + "65535"
                    self._pdig = -1
            else:
                self._pbuf = buf[:-5] + "65535"
                self._pdig = -1

    def _collect(self, c):
        if len(self._ibuf) <= MAX_INTER:
            self._ibuf += c

    def _slow(self, s, pos, n):
        """Run the state machine from ``pos`` until it is back in ground
        state or the input ends; returns the new position."""
        st = self._st
        while pos < n:
            c = s[pos]
            o = ord(c)
            # ---- strings: take a whole run at once -------------------------
            if st >= DCS_PASS:
                if st == OSC_STRING:
                    m = _OSC_RUN.match(s, pos)
                    if m is not None:
                        self._st = st
                        self._str_put(m.group())
                        pos = m.end()
                        continue
                    if o == 0x07 or o == 0x9c or o == 0x1b:
                        body = self._str_take()
                        self._st = st = ESCAPE if o == 0x1b else GROUND
                        if o == 0x1b:
                            self._clear()
                        self._osc(body, "\x07" if o == 0x07 else "\x1b\\", self._scut)
                        pos += 1
                        if st == GROUND:
                            return pos
                        continue
                elif st == DCS_PASS:
                    m = _DCS_RUN.match(s, pos)
                    if m is not None:
                        self._st = st
                        self._str_put(m.group())
                        pos = m.end()
                        continue
                    if o == 0x9c or o == 0x1b:
                        body = self._str_take()
                        p, inter, final = self._pbuf, self._ibuf, self._final
                        self._st = st = ESCAPE if o == 0x1b else GROUND
                        if o == 0x1b:
                            self._clear()
                        self._dcs(p, inter, final, body, self._scut)
                        pos += 1
                        if st == GROUND:
                            return pos
                        continue
                else:                       # DCS_IGNORE, SPA_STRING
                    m = _SKIP_RUN.match(s, pos)
                    if m is not None:
                        pos = m.end()
                        continue
                    if o == 0x9c or o == 0x1b:
                        self._st = st = ESCAPE if o == 0x1b else GROUND
                        if o == 0x1b:
                            self._clear()
                        pos += 1
                        if st == GROUND:
                            return pos
                        continue
                # left over: CAN, SUB, DEL, a C0 that a string ignores, a C1
                if o == 0x18 or o == 0x1a:
                    self._sbuf = []
                    self._slen = 0
                    self._st = GROUND
                    return pos + 1
                if 0x80 <= o <= 0x9f:
                    # a C1 control ends the string; it is then read in ground
                    if st == OSC_STRING:
                        self._st = GROUND
                        self._osc(self._str_take(), "\x1b\\", self._scut)
                    elif st == DCS_PASS:
                        self._st = GROUND
                        self._dcs(self._pbuf, self._ibuf, self._final,
                                  self._str_take(), self._scut)
                    st = GROUND
                    continue
                pos += 1                    # ignored inside a string
                continue
            # ---- anywhere --------------------------------------------------
            if o == 0x1b:
                self._clear()
                st = ESCAPE
                pos += 1
                continue
            if o == 0x18 or o == 0x1a:
                self._st = GROUND
                return pos + 1
            if o >= 0x80:
                if o > 0x9f:
                    # text inside a sequence: the sequence is dropped
                    self._st = GROUND
                    return pos
                pos += 1
                if o == 0x9b:
                    self._clear()
                    st = CSI_ENTRY
                elif o == 0x90:
                    self._clear()
                    st = DCS_ENTRY
                elif o == 0x9d:
                    self._str_start()
                    st = OSC_STRING
                elif o == 0x98 or o == 0x9e or o == 0x9f:
                    st = SPA_STRING
                elif o == 0x9c:
                    self._st = GROUND
                    return pos
                else:
                    self._st = GROUND
                    self._c1(o)
                    return pos
                continue
            if st == GROUND:
                # only ESC and C1 reach here from the fast path
                self._st = GROUND
                return pos
            pos += 1
            if o < 0x20:
                if st < DCS_ENTRY:
                    self._st = st
                    self._c0(c)             # executed inside the sequence
                    st = self._st
                continue                    # DCS entry states ignore C0
            if o == 0x7f:
                continue
            # ---- printable ASCII, by state ---------------------------------
            if st == ESCAPE:
                if o < 0x30:
                    self._collect(c)
                    st = ESC_INTER
                elif o == 0x5b:
                    st = CSI_ENTRY
                elif o == 0x5d:
                    self._str_start()
                    st = OSC_STRING
                elif o == 0x50:
                    st = DCS_ENTRY
                elif o == 0x58 or o == 0x5e or o == 0x5f:
                    st = SPA_STRING
                else:
                    self._st = GROUND
                    self._esc("", c)
                    return pos
            elif st == ESC_INTER:
                if o < 0x30:
                    self._collect(c)
                else:
                    self._st = GROUND
                    self._esc(self._ibuf, c)
                    return pos
            elif st == CSI_ENTRY or st == CSI_PARAM:
                if o >= 0x40:
                    self._st = GROUND
                    self._csi(self._pbuf, "", c)
                    return pos
                if o < 0x30:
                    self._collect(c)
                    st = CSI_INTER
                elif o <= 0x3b:
                    self._param(c)
                    st = CSI_PARAM
                elif st == CSI_ENTRY:
                    self._pbuf = c          # private marker
                    st = CSI_PARAM
                else:
                    st = CSI_IGNORE
            elif st == CSI_INTER:
                if o >= 0x40:
                    self._st = GROUND
                    self._csi(self._pbuf, self._ibuf, c)
                    return pos
                if o < 0x30:
                    self._collect(c)
                else:
                    st = CSI_IGNORE
            elif st == CSI_IGNORE:
                if o >= 0x40:
                    self._st = GROUND
                    return pos
            elif st == DCS_ENTRY or st == DCS_PARAM:
                if o >= 0x40:
                    self._final = c
                    self._str_start()
                    st = DCS_PASS
                elif o < 0x30:
                    self._collect(c)
                    st = DCS_INTER
                elif o == 0x3a:
                    st = DCS_IGNORE
                elif o <= 0x3b:
                    self._param(c)
                    st = DCS_PARAM
                elif st == DCS_ENTRY:
                    self._pbuf = c
                    st = DCS_PARAM
                else:
                    st = DCS_IGNORE
            elif st == DCS_INTER:
                if o >= 0x40:
                    self._final = c
                    self._str_start()
                    st = DCS_PASS
                elif o < 0x30:
                    self._collect(c)
                else:
                    st = DCS_IGNORE
        self._st = st
        return pos

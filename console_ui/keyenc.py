"""
keyenc.py - the inverse of keyboard.py's decoder: key names, mouse tuples,
pastes and focus changes back to the bytes a terminal program expects.

A conmux server holds the PTY of every pane; the client sends it decoded
events (the vocabulary of ``keyboard.py``: ``"CTRL_RIGHT"``, ``"ALT_x"``,
``("MOUSE_DOWN", x, y, btn)``, ``("PASTE", text)`` ...) and the server turns
them into bytes with the *pane's* terminal modes, as tmux does. Pure
functions, standard library only, nothing imported from console_ui (the
server must not load the UI); the few tables shared with ``keynames.py`` are
copied, and a test keeps the copy in step.

    modes = Modes(decckm=True, bracketed_paste=True, mouse_mode=1002,
                  mouse_sgr=True)
    encode_key("UP", modes)                      # b"\\x1bOA"
    encode_key("CTRL_RIGHT", modes)              # b"\\x1b[1;5C"
    encode_mouse(("MOUSE_DOWN", 9, 4, 0), modes) # b"\\x1b[<0;10;5M"
    encode_paste("a\\nb", modes)                  # b"\\x1b[200~a\\rb\\x1b[201~"
    encode_focus(True, Modes(focus_events=True)) # b"\\x1b[I"

``Modes`` is a plain object the emulator fills (and ``Modes()`` is a freshly
reset terminal). ``encode_key``, ``encode_mouse``, ``encode_paste`` and
``encode_focus`` accept a ``Modes``, a dict of its fields, or None (defaults).

Encodings follow xterm ctlseqs "PC-Style Function Keys": cursor keys
``ESC [ A`` / ``ESC O A`` (DECCKM), F1-F4 ``ESC O P``.. , F5-F12 and the edit
keys ``ESC [ n ~``, modifiers as ``ESC [ 1 ; m A`` / ``ESC [ n ; m ~`` with
``m = 1 + shift + 2 alt + 4 ctrl`` (the decoder's reading), Shift+Tab
``ESC [ Z``. When the pane enabled kitty keyboard flags (bit 1, disambiguate,
or bit 8, all keys as escape codes) Escape, modified Enter / Tab / Backspace
and every Ctrl / Alt text key go out as ``ESC [ code ; m u``, which is the
form the decoder's CSI u branch reads; flags 2, 4 and 16 change nothing here
(only presses are sent, no alternate keys, no associated text). Keys that
have no encoding in the pane's mode are dropped (``b""``), never guessed.

What cannot be encoded or does not round-trip (decoder lossiness, fixed by
the terminal protocols, not by this module). ``keyboard._decode`` of the
bytes is compared in tests/test_conui_keyenc_fuzz.py, which states each class
exactly:

* Never encoded (``b""``): ``"UNKNOWN"``, ``"EOF"``, ``"PASTE"`` and mouse
  tuples passed to ``encode_key``; names that are not a key (``"CTRL_F13"``,
  ``"HYPER_a"``, "" ...); ``FOCUS_IN`` / ``FOCUS_OUT`` while the pane has not
  enabled 1004.
* Legacy mode (no kitty flags): the decoder produces ``CTRL_H`` / ``CTRL_I``
  / ``CTRL_J`` / ``CTRL_M`` as BACKSPACE / TAB / ENTER; Ctrl or Shift on
  ENTER, TAB, BACKSPACE and ESCAPE carries no extra byte (Ctrl+Backspace is
  ``^H``, which reads back as BACKSPACE); Alt+letter loses case (``ALT_A`` is
  ``ESC A``, read back as ``ALT_a``); Alt+Ctrl+x is ``ESC ^X``, read back as
  ``ALT_\\x18``; Alt+Enter reads back as ``ALT_\\r``, Alt+Tab ``ALT_\\t``,
  Alt+Backspace ``ALT_\\x7f``, Alt+Escape (``ESC ESC``) as two ESCAPE keys;
  Ctrl + a digit or punctuation without a control code (``CTRL_1``,
  ``CTRL_;``) and Alt + one of ``[ ] ^ _ O P`` (they would start an escape
  sequence in the pane) are dropped.
* Alt + a non-ASCII character is ``ESC`` + UTF-8 in legacy mode (what xterm
  sends and what readline's meta bindings expect); the decoder reads that as
  ``ALT_<latin-1 lead byte>`` followed by ``UNKNOWN`` per continuation byte.
  In kitty mode it is CSI u and round-trips (code points below U+E000 only).
* Application cursor keys (DECCKM): ``ESC O A`` .. ``ESC O D`` is what the
  pane asked for, and the decoder reads it as ``"UNKNOWN"``. HOME and END
  (``ESC O H`` / ``ESC O F``) and every modified key round-trip.
* Application keypad (DECKPAM): keyboard.py emits keypad names only after
  ``set_keypad_names(True)``, and then ``KP_PLUS``, ``KP_MINUS``, ``KP_STAR``
  and ``KP_ENTER`` (a keypad digit arrives as the digit). This module also
  takes ``KP_0``..``KP_9``, ``KP_MULTIPLY`` (the same key as ``KP_STAR``),
  ``KP_DIVIDE``, ``KP_DECIMAL``, ``KP_EQUAL`` and ``KP_SEPARATOR``. With the
  ``keypad`` mode they are ``ESC O p`` .. (the decoder reads those as
  ``UNKNOWN``), with kitty flag 8 the pad's own CSI u codes (57399 ..), else
  the plain character.
* ``CTRL_BACKSLASH`` (``set_extended_keys(True)``) is the key ``CTRL_\\``: 0x1c
  in legacy mode, CSI u in kitty mode. It reads back as ``CTRL_BACKSLASH``
  with the switch on. ``CTRL_SHIFT_1`` (same switch) has no legacy encoding,
  like ``CTRL_1``; its CSI u form reads back as ``CTRL_1`` with the switch off.
* ``SHIFT_BACKSPACE`` in kitty mode (``ESC [ 127 ; 2 u``) reads back as
  BACKSPACE: the decoder drops that Shift, as the Windows console does.
* Kitty spellings the decoder produces from CSI u with a control code and a
  modifier (``ALT_CTRL_A``, ``SHIFT_CTRL_A``) are the keys CTRL_ALT_A and
  CTRL_A; they encode as those and read back under the canonical spelling.
* Mouse: only SGR reports (1006) are read by the decoder. X10 (9) and the
  normal 1000 byte encoding (``ESC [ M cb cx cy``) come out as ``UNKNOWN``,
  and the release of a legacy report carries no button. Coordinates above 222
  cannot be sent in the legacy encoding and are dropped. Modifier bits
  (shift, alt, ctrl held during a click) are not part of the mouse tuples.
* Paste: ``\\r\\n`` and ``\\n`` are sent as ``\\r`` (what Enter sends), which
  the decoder turns back into ``\\n``; ``ESC [ 201 ~`` is removed from the
  text (repeatedly, so removal cannot join a new one), and with bracketed
  paste off every ESC is removed. Empty text sends nothing. Lone surrogates
  become ``?``. No other control character is touched.
"""

__all__ = ["Modes", "encode_key", "encode_mouse", "encode_paste",
           "encode_focus", "MOUSE_MODES"]

#: Values ``Modes.mouse_mode`` can take: off, X10 (9), normal (1000), button
#: motion (1002), any motion (1003).
MOUSE_MODES = (0, 9, 1000, 1002, 1003)


class Modes(object):
    """The terminal modes of one pane that change what its input looks like.

    ``decckm``           DECCKM ``CSI ? 1 h``: cursor keys send ``ESC O x``.
    ``keypad``           DECKPAM ``ESC =``: keypad keys send ``ESC O x``.
    ``bracketed_paste``  mode 2004.
    ``mouse_mode``       0 (off), 9, 1000, 1002 or 1003.
    ``mouse_sgr``        mode 1006: SGR coordinates instead of bytes.
    ``focus_events``     mode 1004.
    ``kitty_flags``      the active kitty keyboard flags (top of the pane's
                         stack, 0 when none): 1 disambiguate, 8 all keys.

    ``Modes()`` is a freshly reset terminal (everything off). The emulator may
    assign the attributes directly.
    """
    __slots__ = ("decckm", "keypad", "bracketed_paste", "mouse_mode",
                 "mouse_sgr", "focus_events", "kitty_flags")

    def __init__(self, decckm=False, keypad=False, bracketed_paste=False,
                 mouse_mode=0, mouse_sgr=False, focus_events=False,
                 kitty_flags=0):
        if mouse_mode not in MOUSE_MODES:
            raise ValueError("mouse_mode must be one of %r" % (MOUSE_MODES,))
        self.decckm = bool(decckm)
        self.keypad = bool(keypad)
        self.bracketed_paste = bool(bracketed_paste)
        self.mouse_mode = mouse_mode
        self.mouse_sgr = bool(mouse_sgr)
        self.focus_events = bool(focus_events)
        self.kitty_flags = int(kitty_flags)

    def reset(self):
        """Back to a freshly reset terminal (RIS)."""
        self.__init__()

    def copy(self):
        return Modes(**self.as_dict())

    def as_dict(self):
        return dict((k, getattr(self, k)) for k in self.__slots__)

    def __eq__(self, other):
        return isinstance(other, Modes) and self.as_dict() == other.as_dict()

    def __ne__(self, other):
        return not self == other

    __hash__ = None

    def __repr__(self):
        base = Modes.__init__.__defaults__          # defaults, in field order
        parts = ["%s=%r" % (k, getattr(self, k))
                 for k, d in zip(self.__slots__, base) if getattr(self, k) != d]
        return "Modes(%s)" % ", ".join(parts)


_DEFAULT = Modes()


def _coerce(modes):
    """A ``Modes`` for ``modes`` (Modes, dict of its fields, or None); other
    objects are read attribute by attribute with the defaults filling gaps."""
    if modes is None:
        return _DEFAULT
    if isinstance(modes, Modes):
        return modes
    if isinstance(modes, dict):
        return Modes(**modes)
    return Modes(**dict((k, getattr(modes, k)) for k in Modes.__slots__
                        if hasattr(modes, k)))


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------

ESC = b"\x1b"
CSI = b"\x1b["
SS3 = b"\x1bO"

_PREFIXES = (("CTRL_", 0), ("ALT_", 1), ("SHIFT_", 2))

# Copy of keynames.modified (test_conui_keyenc keeps the two equal).


def _spell(name, ctrl=False, alt=False, shift=False):
    if name == "TAB" and shift:
        name, shift = "BACKTAB", False
    elif name == "BACKTAB":
        shift = False
    parts = []
    if ctrl:
        parts.append("CTRL")
    if alt:
        parts.append("ALT")
    if shift:
        parts.append("SHIFT")
    parts.append(name)
    return "_".join(parts)


# Final byte of the cursor keys (ESC [ A, ESC O A, ESC [ 1 ; m A).
_CURSOR = {"UP": b"A", "DOWN": b"B", "RIGHT": b"C", "LEFT": b"D",
           "HOME": b"H", "END": b"F"}
# F1-F4: ESC O P unmodified, ESC [ 1 ; m P modified.
_SS3_F = {"F1": b"P", "F2": b"Q", "F3": b"R", "F4": b"S"}
# ESC [ n ~ keys.
_TILDE = {"INSERT": 2, "DELETE": 3, "PGUP": 5, "PGDN": 6,
          "F5": 15, "F6": 17, "F7": 18, "F8": 19, "F9": 20, "F10": 21,
          "F11": 23, "F12": 24}
# Keys with a C0 byte (or, with kitty, a CSI u code point).
_C0 = {"ENTER": (b"\r", 13), "TAB": (b"\t", 9), "BACKSPACE": (b"\x7f", 127),
       "ESCAPE": (b"\x1b", 27)}
# Keypad names: (character in normal mode, final byte after ESC O).
_KEYPAD = {"KP_%d" % i: (str(i), chr(ord("p") + i)) for i in range(10)}
_KEYPAD.update({"KP_ENTER": ("\r", "M"), "KP_PLUS": ("+", "k"),
                "KP_MINUS": ("-", "m"), "KP_MULTIPLY": ("*", "j"),
                "KP_STAR": ("*", "j"),
                "KP_DIVIDE": ("/", "o"), "KP_DECIMAL": (".", "n"),
                "KP_EQUAL": ("=", "X"), "KP_SEPARATOR": (",", "l")})
# Their CSI u codes, sent while the pane has kitty flag 8 (all keys).
_KEYPAD_U = {"KP_%d" % i: 57399 + i for i in range(10)}
_KEYPAD_U.update({"KP_DECIMAL": 57409, "KP_DIVIDE": 57410, "KP_MULTIPLY": 57411,
                  "KP_STAR": 57411, "KP_MINUS": 57412, "KP_PLUS": 57413,
                  "KP_ENTER": 57414, "KP_EQUAL": 57415, "KP_SEPARATOR": 57416})
# A second spelling of a key (keynames.CTRL_BACKSLASH).
_ALIASES = {"CTRL_BACKSLASH": "CTRL_\\"}
_NAMED_SEQ = frozenset(list(_CURSOR) + list(_SS3_F) + list(_TILDE) + list(_C0)
                       + ["BACKTAB"] + list(_KEYPAD))
# After ESC these bytes start a sequence in the pane; Alt+<them> is dropped.
_INTRODUCERS = frozenset(b"[]OP^_")
# Ctrl + punctuation control codes (Ctrl+letter is chr(ord - 64)).
_CTRL_PUNCT = {"@": 0, " ": 0, "[": 27, "\\": 28, "]": 29, "^": 30, "_": 31,
               "?": 127}


def _split(name):
    """``(ctrl, alt, shift, base)`` for a key name: the CTRL_ / ALT_ /
    SHIFT_ prefixes (each at most once, any order) and what is left, which
    must be a named key or one character. None when ``name`` is neither."""
    flags = [False, False, False]
    rest = name
    while True:
        for pre, i in _PREFIXES:
            if not flags[i] and rest.startswith(pre) and len(rest) > len(pre):
                flags[i] = True
                rest = rest[len(pre):]
                break
        else:
            break
    if rest in _NAMED_SEQ or len(rest) == 1:
        return flags[0], flags[1], flags[2], rest
    return None


def _mod(ctrl, alt, shift):
    return 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)


def _csi(params, final):
    return CSI + params.encode("ascii") + final


def _u_name(cp, ctrl, alt, shift):
    """The name keyboard._csi_u_event gives ESC [ cp ; mod u for a code point
    that is not a C0 control (a mirror of its tail, so the encoder can pick
    the code point and shift bit that read back as the name asked for)."""
    ch = chr(cp)
    if ch.isalpha() and len(ch.upper()) == 1:
        if ctrl:
            return _spell(ch.upper(), ctrl, alt, False)
        if alt:
            return "ALT_" + (ch.upper() if shift else ch.lower())
        return ch.upper() if shift else ch
    if ctrl or alt:
        return _spell(ch, ctrl, alt, False)
    return ch


def _u_ok(cp):
    return 0x20 <= cp < 0xe000 and cp != 0x7f and not 0xd800 <= cp <= 0xdfff


def _csi_u_char(name, c, ctrl, alt, shift):
    """CSI u bytes for a text key with Ctrl and/or Alt (or any key when all
    keys are escape codes), or None when the decoder could not read it back
    (a code point >= U+E000, which kitty uses for functional keys)."""
    lower = c.lower() if len(c.lower()) == 1 else c
    upper = c.upper() if len(c.upper()) == 1 else c
    cands = []
    for cp_ch in (lower, c, upper):
        for sh in (shift, not shift):
            cands.append((ord(cp_ch), sh))
    for cp, sh in cands:
        if _u_ok(cp) and _u_name(cp, ctrl, alt, sh) == name:
            return _csi_u(cp, _mod(ctrl, alt, sh))
    cp = ord(lower)
    if not _u_ok(cp):
        return None
    return _csi_u(cp, _mod(ctrl, alt, shift))


def _csi_u(cp, mod):
    if mod == 1:
        return _csi("%d" % cp, b"u")
    return _csi("%d;%d" % (cp, mod), b"u")


def _legacy_char(c, ctrl, alt, shift):
    """Bytes of a text key in the legacy (no kitty) encoding."""
    if ord(c) == 0x7f or ord(c) < 0x20:
        payload = c.encode("latin-1")
    elif ctrl:
        u = c.upper()
        if "A" <= u <= "Z" and len(u) == 1:
            payload = bytes([ord(u) - 64])
        elif c in _CTRL_PUNCT:
            payload = bytes([_CTRL_PUNCT[c]])
        else:
            return b""
    else:
        if shift and len(c.upper()) == 1:
            c = c.upper()
        payload = c.encode("utf-8", "replace")
    if alt:
        if len(payload) == 1 and payload[0] in _INTRODUCERS:
            return b""
        return ESC + payload
    return payload


def encode_key(name, modes=None):
    """Bytes the pane receives for the key ``name`` (a name keyboard.py
    returns, see the module docstring), or ``b""`` when the key has no
    encoding in the pane's modes. ``modes`` is a ``Modes``, a dict or None."""
    if not isinstance(name, str) or not name:
        return b""
    m = _coerce(modes)
    if name == "FOCUS_IN" or name == "FOCUS_OUT":
        return encode_focus(name == "FOCUS_IN", m)
    if len(name) == 1:
        o = ord(name)
        if o < 0x20 or o == 0x7f:
            return bytes([o])          # a control byte as the decoder names it
        if 0xd800 <= o <= 0xdfff:
            return b""
        flags = m.kitty_flags
        if flags & 8 and _u_ok(o):
            r = _csi_u_char(name, name, False, False, False)
            if r is not None:
                return r
        return name.encode("utf-8")
    name = _ALIASES.get(name, name)
    parts = _split(name)
    if parts is None:
        return b""
    ctrl, alt, shift, base = parts
    return _encode(name, ctrl, alt, shift, base, m)


def _encode(name, ctrl, alt, shift, base, m):
    kitty = m.kitty_flags & 9
    if base == "BACKTAB":
        base, shift = "TAB", True
    mods = ctrl or alt or shift
    if base in _CURSOR:
        if mods:
            return _csi("1;%d" % _mod(ctrl, alt, shift), _CURSOR[base])
        return (SS3 if m.decckm else CSI) + _CURSOR[base]
    if base in _TILDE:
        n = _TILDE[base]
        if mods:
            return _csi("%d;%d" % (n, _mod(ctrl, alt, shift)), b"~")
        return _csi("%d" % n, b"~")
    if base in _SS3_F:
        if mods:
            return _csi("1;%d" % _mod(ctrl, alt, shift), _SS3_F[base])
        return SS3 + _SS3_F[base]
    if base == "TAB" and shift:                    # Shift+Tab, with or without more
        if ctrl or alt:
            return _csi("1;%d" % _mod(ctrl, alt, True), b"Z")
        return CSI + b"Z"
    if base in _C0:
        byte, cp = _C0[base]
        if kitty and (mods or base == "ESCAPE" or kitty & 8):
            return _csi_u(cp, _mod(ctrl, alt, shift))
        if base == "BACKSPACE" and ctrl:
            byte = b"\x08"
        return ESC + byte if alt else byte
    if base in _KEYPAD:
        ch, final = _KEYPAD[base]
        if m.keypad and not mods:
            return SS3 + final.encode("ascii")
        if kitty & 8:
            return _csi_u(_KEYPAD_U[base], _mod(ctrl, alt, shift))
        base = ch
        if base == "\r":
            return _encode(name, ctrl, alt, shift, "ENTER", m)
    # base is one character
    c = base
    if ord(c) < 0x20 or ord(c) == 0x7f:
        # a control character under a prefix ("ALT_\r", "CTRL_\x1c"): the key
        # it stands for, with Ctrl added for the ones that are Ctrl+letter
        if c in "\r\n":
            return _encode(name, ctrl, alt, shift, "ENTER", m)
        if c == "\t":
            return _encode(name, ctrl, alt, shift, "TAB", m)
        if c in "\x08\x7f":
            return _encode(name, ctrl, alt, shift, "BACKSPACE", m)
        if c == "\x1b":
            return _encode(name, ctrl, alt, shift, "ESCAPE", m)
        c, ctrl = chr(ord(c) + 64), True            # NUL is Ctrl+@, 0x1c Ctrl+\\ ...
    if 0xd800 <= ord(c) <= 0xdfff:
        return b""
    lowered = c.lower()
    if not ctrl and len(lowered) == 1 and c != lowered and len(c.upper()) == 1 \
            and lowered.upper() == c:
        shift = True                               # an upper-case letter is Shift+letter
    if kitty and (ctrl or alt or kitty & 8):
        r = _csi_u_char(name, c, ctrl, alt, shift)
        if r is not None:
            return r
    return _legacy_char(c, ctrl, alt, shift)


# ---------------------------------------------------------------------------
# Mouse, paste, focus
# ---------------------------------------------------------------------------

_BUTTON_KINDS = ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG")


def _isint(v):
    return type(v) is int


def encode_mouse(ev, modes=None):
    """Report for the mouse tuple ``ev`` (``("MOUSE_DOWN", x, y, btn)`` ..., x
    and y 0-based cells relative to the pane), or ``b""`` when the pane did
    not ask for that event: nothing at ``mouse_mode`` 0; presses only at 9;
    press, release and wheel at 1000; plus drags at 1002; plus plain motion
    at 1003. SGR (``ESC [ < b ; x ; y M|m``) when ``mouse_sgr``, otherwise
    the byte form ``ESC [ M`` + three bytes (coordinates up to 222)."""
    m = _coerce(modes)
    mode = m.mouse_mode
    if mode not in (9, 1000, 1002, 1003):
        return b""
    if not isinstance(ev, tuple) or len(ev) != 4:
        return b""
    kind, x, y, btn = ev
    if not (_isint(x) and _isint(y)) or x < 0 or y < 0 or x > 0xfffe or y > 0xfffe:
        return b""
    if kind in _BUTTON_KINDS:
        if not _isint(btn) or not 0 <= btn <= 2:
            return b""
        code = btn
        if kind == "MOUSE_DOWN":
            pass
        elif kind == "MOUSE_UP":
            if mode == 9:
                return b""
        else:
            if mode < 1002:
                return b""
            code += 32
    elif kind == "MOUSE_WHEEL_UP" or kind == "MOUSE_WHEEL_DOWN":
        if mode == 9:
            return b""
        code = 64 + (1 if kind == "MOUSE_WHEEL_DOWN" else 0)
    elif kind == "MOUSE_MOVE":
        if mode != 1003:
            return b""
        code = 35
    else:
        return b""
    if m.mouse_sgr:
        final = b"m" if kind == "MOUSE_UP" else b"M"
        return CSI + ("<%d;%d;%d" % (code, x + 1, y + 1)).encode("ascii") + final
    if x > 222 or y > 222:
        return b""                                  # does not fit a byte
    if kind == "MOUSE_UP":
        code = 3                                    # release carries no button
    return CSI + b"M" + bytes([32 + code, 33 + x, 33 + y])


_PASTE_START = b"\x1b[200~"
_PASTE_END_TEXT = "\x1b[201~"


def encode_paste(text, modes=None):
    """Bytes that paste ``text`` into the pane. Bracketed (mode 2004 on):
    ``ESC [ 200 ~`` + text + ``ESC [ 201 ~``, with every ``ESC [ 201 ~``
    removed from the text first (repeatedly: removal must not join a new one),
    so pasted text cannot end the bracket. Off: every ESC removed, the rest
    is data. Line breaks become ``\\r`` as Enter sends it; empty text sends
    nothing."""
    if not isinstance(text, str):
        return b""
    m = _coerce(modes)
    text = text.replace("\r\n", "\r").replace("\n", "\r")
    if m.bracketed_paste:
        while _PASTE_END_TEXT in text:
            text = text.replace(_PASTE_END_TEXT, "")
    else:
        text = text.replace("\x1b", "")
    if not text:
        return b""
    body = text.encode("utf-8", "replace")
    if m.bracketed_paste:
        return _PASTE_START + body + _PASTE_END_TEXT.encode("ascii")
    return body


def encode_focus(gained, modes=None):
    """``ESC [ I`` (focus gained) or ``ESC [ O`` (lost) when the pane enabled
    focus events (1004), else ``b""``."""
    if not _coerce(modes).focus_events:
        return b""
    return CSI + (b"I" if gained else b"O")

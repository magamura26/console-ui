"""
keyboard.py — raw terminal mode + escape-sequence key parser.

read_key() returns a normalized key name (e.g. "UP", "ENTER", "TAB", "BACKTAB",
"ESCAPE", "F1".."F12", "BACKSPACE", "DELETE", "INSERT", "HOME", "END", "PGUP",
"PGDN"), an "ALT_x" / "CTRL_X" name, or a single printable character. Returns
None on timeout. Modifier keys held with a cursor, edit or function key are
spelled as prefixes in the fixed order CTRL, ALT, SHIFT: "CTRL_RIGHT",
"SHIFT_UP", "ALT_HOME", "CTRL_SHIFT_RIGHT", "CTRL_PGUP", "SHIFT_DELETE",
"CTRL_F1", "SHIFT_F11". Shift+Tab is always "BACKTAB". The Windows backend
uses the same spellings, so apps never branch on platform.

Reads with os.read on the tty fd (Python's buffered stdin can block a byte
at a time in raw mode), one chunk of whatever is available at a time, and
decodes from a module-level buffer: an escape sequence split across two
reads (the normal case on a slow SSH link) stays in the buffer until the
rest arrives instead of blocking the UI. On Windows, RawMode and read_key are
provided by keyboard_win.py (ReadConsoleInputW, with an msvcrt fallback)
instead; that backend delivers the same mouse tuples as this one. The rest
of this module (termios / tty / select) is Unix only.

Mouse events are returned as ("MOUSE_DOWN" | "MOUSE_UP" | "MOUSE_DRAG" |
"MOUSE_WHEEL_UP" | "MOUSE_WHEEL_DOWN", x, y, btn), 0-based cell coords,
btn 0=left 1=middle 2=right (None for wheel). ("MOUSE_MOVE", x, y, None) —
pointer motion with no button held — is emitted only when the terminal was
put into any-event tracking with RawMode(hover=True); it is off by default.
An event reported with Shift, Alt or Ctrl held is a ``MouseEvent``: the same
4-tuple, plus ``mods`` (``MOD_SHIFT`` 4, ``MOD_ALT`` 8, ``MOD_CTRL`` 16).

A lone ESC is disambiguated from the start of an escape sequence by waiting
ESC_TIMEOUT seconds (default 30 ms) for a second byte; the env var
CONUI_ESC_TIMEOUT (seconds, float) overrides it for slow links.

Bracketed paste: with RawMode(paste=True) the terminal wraps pasted text in
ESC [ 200~ ... ESC [ 201~, and the decoder delivers the whole paste as ONE
event ("PASTE", text) — a 2-tuple — with CR and CRLF normalised to "\n",
instead of one key per character (and ENTER per newline). Decoding is always
on; only the terminal request is opt-in. The Windows console backend accepts
paste= for parity but delivers native key records, so nothing changes there.

kitty keyboard protocol (CSI u) sequences are always decoded — ESC [ 13;2 u
is "SHIFT_ENTER", ESC [ 9;5 u "CTRL_TAB", ESC [ 97;5 u "CTRL_A", otherwise
the plain character with its modifier prefixes — but the terminal is only
asked to send them with RawMode(kitty=True) (ESC [ > 1 u, popped on exit) or
with ``set_kitty_keys(True)`` below. Whatever the switches say, the decoder
reads these kitty forms so:

* a third parameter is the text of the key and wins over its code point
  unless Ctrl or Alt is held: ESC [ 32;;97 u is "a". A key code of 0 with a
  text is that text. Text of more than one code point is a ("PASTE", text)
  event, which an App drops, like any paste, while a modal window blocks
  input. Malformed text makes the report "UNKNOWN";
* a second code point in the first parameter is the shifted character:
  ESC [ 49:33;2 u is "!";
* the numeric pad's codes (57399 to 57426) are the keys they stand for:
  ESC [ 57414 u is "ENTER", ESC [ 57417;5 u "CTRL_LEFT";
* modifier keys (57441 to 57454), Caps Lock, Scroll Lock and Num Lock (57358
  to 57360) are no event;
* the kind of event after the modifiers: a press or repeat is the key
  (ESC [ 1;5:1 C is "CTRL_RIGHT"), a release (ESC [ 1;5:3 C, ESC [ 97;1:3 u)
  is no event;
* Shift+Backspace is "BACKSPACE", as on Windows.

Four switches, all off by default, report more. Each holds for the whole
process; the first three for both backends:

* ``set_extended_keys(True)``: Ctrl+\\ is "CTRL_BACKSLASH" (else the raw
  "\\x1c" from a POSIX terminal, "CTRL_\\" from the kitty protocol),
  Ctrl+Shift+digit is "CTRL_SHIFT_1" (else "CTRL_1"), and the Windows console
  reports "CTRL_1", "ALT_1" and "ALT_;" where it otherwise delivers the bare
  character.
* ``set_keypad_names(True)``: the numeric pad's + - * and Enter are "KP_PLUS",
  "KP_MINUS", "KP_STAR" and "KP_ENTER", with the usual prefixes, instead of
  the main keyboard's names. ``keynames.keypad_fallback`` gives the plain key
  back for a widget that does not bind them.
* ``set_mod_events(True)``: ("MODS", bits), a 2-tuple, whenever the held Shift,
  Alt and Ctrl keys change (bits: ``MOD_SHIFT``, ``MOD_ALT``, ``MOD_CTRL``; 0
  when all are up), and with 0 when the terminal reports that it lost the
  focus. On POSIX that report has to be asked for (RawMode(focus=True)):
  without it a key released over another window is only noticed when the next
  modifier key moves.
* ``set_kitty_keys(True)``: every RawMode asks a POSIX terminal for the
  reports the other three need there, and gives them back on exit. Without
  the kitty protocol a terminal sends the same bytes for both + keys,
  Ctrl+Enter is Enter and a bare modifier sends nothing. No effect on Windows,
  whose console delivers native key records.

End of input (stdin closed, the tty hung up: os.read returns b"" or raises)
is delivered once as the plain key name "EOF" — read_key() returns "EOF",
pump_input() returns ["EOF"] — and as None / [] from then on. An App should
treat "EOF" like a quit request; without that, a loop that waits on a closed
stdin would spin.

Terminal resize is delivered as a 4-tuple too: ("RESIZE", cols, rows, None).
The Windows console backend emits it from WINDOW_BUFFER_SIZE_EVENT records;
on POSIX the App learns about resizes from SIGWINCH instead and no RESIZE
tuple ever comes out of read_key()/pump_input().

pump_input(fd, first_timeout) is the batched form used by App's event loop:
it blocks for the first event like read_key(timeout=...) and then decodes
whatever else is already buffered, so a burst (held key, paste, laggy SSH
link catching up) is read with one syscall, handled in one pass and painted
once. read_key(fd, timeout) is a thin wrapper returning one event from the
same buffer.
"""
import math
import re
import time
import os
import sys

from .keynames import (BACKSLASH_BYTE, CTRL_BACKSLASH, KEYPAD_KEYS, control_key,
                       modified)

# pump_input() never consumes more than this many events per call — bounds
# the time spent draining before the frame is painted.
PUMP_MAX = 64


def _esc_timeout_from_env(default=0.03):
    """Seconds read_key waits after a bare ESC for the rest of a sequence.

    ``CONUI_ESC_TIMEOUT`` (a float, seconds) overrides ``default``; unset,
    unparseable, negative or non-finite values fall back to it. Pure apart
    from the environ read, so the parsing is unit-testable."""
    raw = os.environ.get("CONUI_ESC_TIMEOUT")
    if raw is None:
        return default
    try:
        v = float(raw)
    except ValueError:
        return default
    if not math.isfinite(v) or v < 0:
        return default
    return v


# read_key looks this up at call time (not bound at definition), so a
# consumer may also assign keyboard.ESC_TIMEOUT directly.
ESC_TIMEOUT = _esc_timeout_from_env()
# Per-byte wait inside a terminal reply string (OSC/DCS) being skipped.
STRING_TIMEOUT = 0.1


# ---------------------------------------------------------------------------
# What the terminal is asked, and its answers.
#
# ``ESC [ c`` asks for the device attributes (DA1), the answer is
# ``ESC [ ? n ; n ; ... c``; attribute 4 says "sixel graphics". At the start
# of an app three more questions go before it (``TtyTransport.ask_graphics``):
#
#   name     question                          answer
#   kitty    ESC _ G i=31,...,a=q,... ESC \    ESC _ G i=31;OK ESC \
#   sixel    ESC [ ? 1 ; 1 ; 0 S               ESC [ ? 1 ; 0 ; colours S
#   cell     ESC [ 16 t                        ESC [ 6 ; height ; width t
#
# Every terminal answers ``ESC [ c``, and answers in the order of the
# questions, so that answer ends the wait (``ANSWERS_DEADLINE`` where nothing
# comes).
#
# An answer is input like any other, and no part of one may become a key.
# The readers of both backends take it out wherever it turns up: late, split
# over reads, or behind the answer to ``ESC [ c`` (a multiplexer may answer
# that one itself and hand the others on). Until every question is answered:
#
# * An ESC with nothing behind it may be the first byte of an answer, so it
#   becomes the Escape key only after ``ANSWER_GRACE`` seconds instead of
#   ``ESC_TIMEOUT``, while ``ESC [ c`` is unanswered and for ``ANSWER_WAIT``
#   seconds after the question; from then on the usual time holds, and what
#   follows such an ESC is still known for the rest of the answer.
# * Three and more characters of an answer (nobody types ``ESC [ ?``) are held
#   back without a time limit. When what follows shows that they are none they
#   are handed on as the input they are, a function key for example. Behind a
#   pause of ``ANSWER_WAIT`` seconds, or ``ANSWER_HOLD`` seconds after the
#   first of them, they are an answer that broke off, and dropped; so a text
#   answer without an end does not swallow what is typed for longer than that.
# * An answer longer than ``ANSWER_MAX`` is dropped with everything up to its
#   end, or up to a pause of ``ANSWER_GRACE`` seconds. One with a letter where
#   a number belongs has no end to know: up to the pause or the next ESC.
# ---------------------------------------------------------------------------
ATTRIBUTES_QUERY = "\x1b[c"
KITTY_QUERY = "\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"
SIXEL_QUERY = "\x1b[?1;1;0S"
CELL_QUERY = "\x1b[16t"
ANSWER_GRACE = 0.3
ANSWER_WAIT = 1.0
ANSWER_HOLD = 4.0
#: Seconds the start of an app waits for the answers, all of them together.
ANSWERS_DEADLINE = ANSWER_WAIT
#: Longest answer (bytes of its parameters) that is taken for one.
ANSWER_MAX = 256
# [when it was asked (time.monotonic) or None, the answer as a frozenset of
# numbers or None], shared with keyboard_win.py
_attributes = [None, None]
# The other questions: the names of those without an answer, and the text of
# the answers. ``_noted`` counts the answers kept: a read that kept one ends,
# so that whoever waits for it looks.
_open = set()
_answers = {}
_noted = [0]
# POSIX: [the beginning of an answer that was taken out of the buffer, how
# many of its characters were reported as keys, when its last piece came,
# when its first]
_cut = ["", 0, 0.0, 0.0]
# The rest of an answer that is dropped: ["", "csi", "broken" (a sequence with
# something else than numbers), "string" or "esc" (a string whose last
# character was an ESC), when its last character came]
_sink = ["", 0.0]
_ANSWER = re.compile(r"\x1b(?:\[(?:\?([0-9;]{0,%d})([cS])|(6;[0-9;]{0,%d})t)"
                     r"|_G([^\x07\x1b]{0,%d})(?:\x1b\\|\x07))" % ((ANSWER_MAX,) * 3))
_ANSWER_PART = re.compile(r"\x1b(?:\[(?:\?[0-9;]*|6(?:;[0-9;]*)?)?|_(?:G[^\x07\x1b]*\x1b?)?)?\Z")
# A letter in the place of a number. Not the ends of the other sequences that
# begin like an answer: the reports ESC [ ? ... n R u $y, and Page Down with
# modifiers, a cursor position and a key code behind ESC [ 6 ;
_BROKEN = re.compile(r"\x1b\[(?:\?[0-9;]*[^0-9;cSnRu\x00-/]|6;[0-9;]*[a-su-z\x80-\U0010ffff](?<!u))")
_KITTY_OK = "\x1b_Gi=31;OK\x1b\\"


def _can_ask():
    """Whether answers can be kept out of the keys: a RawMode is entered, and
    not with the msvcrt backend of Windows, which reads single characters."""
    if sys.platform == "win32":
        from . import keyboard_win
        return bool(keyboard_win._raw_on[0]) and not keyboard_win._use_msvcrt[0]
    return _raw_on[0] is not None


def expect_attributes():
    """Get ready for the answer to ``ATTRIBUTES_QUERY``: True when the caller
    is to send it now. False when it was sent before in this process, when no
    RawMode is entered, and for the msvcrt backend of Windows, which reads
    single characters and could not keep the answer out of the keys."""
    if _attributes[0] is not None or not _can_ask():
        return False
    _attributes[0] = time.monotonic()
    return True


def expect_answers(names):
    """Get ready for the answers to a round of questions: ``names`` out of
    ``"kitty"``, ``"sixel"`` and ``"cell"``, and ``ATTRIBUTES_QUERY``, which
    has to be the last. True when the caller is to send them now, False where
    ``expect_attributes`` says it for the same reasons, but for one: a round
    may follow an earlier question."""
    if not _can_ask():
        return False
    _open.clear()
    _open.update(names)
    _answers.clear()
    _attributes[:] = [time.monotonic(), None]
    return True


def terminal_answers():
    """The answers to the last round that have come: name -> the text between
    the ends of the sequence, as the terminal sent it. Not checked."""
    return dict(_answers)


def _outstanding():
    """Whether an answer may still come."""
    return bool(_open) or _answer_due()


def _note_answer(m):
    """Keep the answer that ``_ANSWER`` matched. The first one counts."""
    params, final, cell, kitty = m.groups()
    if final == "c":
        _note_attributes(params)
        return
    if final == "S":
        name, text = "sixel", params
        if text.partition(";")[0] != "1":
            return                      # of something else than the colours
    elif cell is not None:
        name, text = "cell", cell
    else:
        name, text = "kitty", kitty
    if name in _open:
        _open.discard(name)
        _answers[name] = text
        _noted[0] += 1


def _is_part(text, strict):
    """Whether ``text`` is the beginning of an answer. ``strict``: of a kitty
    answer only the one that says OK. Any character may stand in the others,
    so this is for text that may be typed: what comes after a pause, or
    behind Alt+_."""
    if strict and text[1:2] == "_":
        return _KITTY_OK.startswith(text)
    return _ANSWER_PART.match(text) is not None


def _too_long(text):
    return len(text) > ANSWER_MAX + 4   # ESC [ ? before the parameters, one ESC behind


def _start_sink(text):
    """Drop what follows ``text``, the beginning of an endless answer."""
    _sink[:] = ["broken" if _BROKEN.match(text) else "csi" if text[1] == "["
                else "esc" if text[-1] == "\x1b" else "string", time.monotonic()]


def _sunk(text):
    """How many characters at the front of ``text`` (what follows an endless
    answer) are dropped with it. 0 when it is over."""
    now = time.monotonic()
    kind, last = _sink
    _sink[1] = now
    if now - last > ANSWER_GRACE:
        _sink[0] = ""
        return 0
    if kind == "csi":
        n = 0
        while n < len(text) and text[n] in "0123456789;":
            n += 1
        if n < len(text):
            _sink[0] = ""
            if "@" <= text[n] <= "~":
                n += 1                  # the final byte
        return n
    if kind == "broken":
        n = text.find("\x1b")
        if n < 0:
            return len(text)
        _sink[0] = ""
        return n
    if kind == "esc":
        _sink[0] = ""
        return 1 if text[0] == "\\" else 0
    for n, ch in enumerate(text):
        if ch == "\x07":
            _sink[0] = ""
            return n + 1
        if ch == "\x1b":
            if n + 1 == len(text):
                _sink[0] = "esc"
                return n + 1
            _sink[0] = ""
            return n + 2 if text[n + 1] == "\\" else n
    return len(text)


def terminal_attributes():
    """The numbers of the terminal's answer to ``ATTRIBUTES_QUERY`` (a
    frozenset), or None while there is none."""
    return _attributes[1]


def _answer_due():
    """Whether an answer was asked for and has not come."""
    return _attributes[0] is not None and _attributes[1] is None


def _note_attributes(params):
    """Keep the answer; ``params`` is the text between ``?`` and ``c``."""
    if _attributes[1] is None:
        _attributes[1] = frozenset(int(n) for n in re.findall("[0-9]+", params))
        _noted[0] += 1


def _esc_grace():
    """Seconds an ESC with nothing behind it waits to become the key."""
    if _answer_due() and time.monotonic() - _attributes[0] < ANSWER_WAIT:
        return max(ESC_TIMEOUT, ANSWER_GRACE)
    return ESC_TIMEOUT


# Motion events: only the latest position matters, so a run of consecutive
# same-kind events collapses to its last member (drag, and hover motion when
# RawMode(hover=True) turned it on). Wheel events are deliberately NOT here —
# each notch is one scroll step.
_COALESCE_KINDS = frozenset({"MOUSE_DRAG", "MOUSE_MOVE"})


def _coalesce_append(events, ev):
    """Append ``ev`` to ``events``, replacing the tail instead when both are
    the same coalescable motion kind (see ``_COALESCE_KINDS``)."""
    if events and isinstance(ev, tuple) and ev[0] in _COALESCE_KINDS:
        prev = events[-1]
        if isinstance(prev, tuple) and prev[0] == ev[0]:
            events[-1] = ev
            return
    events.append(ev)


# ---------------------------------------------------------------------------
# Opt-in key reports (see the module docstring). One-element lists, shared
# with keyboard_win.py, which reads the same objects.
# ---------------------------------------------------------------------------
_extended = [False]
_keypad = [False]
_mod_events = [False]
_kitty = [False]
# Modifier bits of the last ("MODS", bits) event, for both backends.
_mods_held = [0]


def set_extended_keys(flag):
    """Turn the distinct names of Ctrl+\\, Ctrl+digit, Alt+digit and
    Alt+punctuation on or off, for the backends that otherwise deliver a
    plain character for them, and ``CTRL_SHIFT_1`` apart from ``CTRL_1``.
    Off by default."""
    _extended[0] = bool(flag)


def get_extended_keys():
    """Current state of ``set_extended_keys``."""
    return _extended[0]


def set_keypad_names(flag):
    """Report the numeric pad's + - * and Enter as ``KP_PLUS``, ``KP_MINUS``,
    ``KP_STAR`` and ``KP_ENTER`` (True), or as the main keys (the default).
    A POSIX terminal tells them apart only with ``set_kitty_keys(True)``."""
    _keypad[0] = bool(flag)


def get_keypad_names():
    """Current state of ``set_keypad_names``."""
    return _keypad[0]


def set_mod_events(flag):
    """Turn ``("MODS", bits)`` events on or off (off by default). A POSIX
    terminal needs ``set_kitty_keys(True)`` for them, and is asked for the
    key releases they need when a ``RawMode`` is entered with this switch
    on. The msvcrt fallback backend never reports them."""
    _mod_events[0] = bool(flag)
    _mods_held[0] = 0


def get_mod_events():
    """Current state of ``set_mod_events``."""
    return _mod_events[0]


def set_kitty_keys(flag):
    """Make every ``RawMode`` ask a POSIX terminal for the kitty keyboard
    protocol from its next ``__enter__`` on (off by default).

    Entering then pushes one level (``kitty_keys(True)``, with the releases
    when ``set_mod_events`` is on at that moment) and exiting pops one, so
    ``App.suspend`` hands the terminal back clean and takes the protocol up
    again:

    ================================  ==============  =====
    entered with                      push            pop
    ================================  ==============  =====
    switch on                         one, all flags  one
    switch on and ``kitty=True``      one, all flags  one
    switch off, ``kitty=True``        one, flag 1     one
    both off                          none            one
    the last row with ``plain=True``  none            none
    ================================  ==============  =====

    (The pop without a push has always been in the exit string; it is
    ignored where nothing was pushed.) Changing the switch while a
    ``RawMode`` is entered does not touch the terminal until the next
    enter."""
    _kitty[0] = bool(flag)


def get_kitty_keys():
    """Current state of ``set_kitty_keys``."""
    return _kitty[0]


#: kitty keyboard protocol flags ``kitty_keys`` asks for: disambiguate (1),
#: alternate keys (4), all keys as escape codes (8, without which the two +
#: keys are the same text), associated text (16).
KITTY_FLAGS = 1 | 4 | 8 | 16
#: Report key releases; added for ``("MODS", bits)`` events.
KITTY_RELEASES = 2


_KITTY_POP = "\x1b[<u"


def _kitty_push():
    return "\x1b[>%du" % (KITTY_FLAGS | (KITTY_RELEASES if _mod_events[0] else 0))


def kitty_keys(on=True, out=None):
    """The escape string that asks the terminal for the kitty keyboard
    protocol with ``KITTY_FLAGS`` (``on`` True: one push) or gives it back
    (one pop); written to ``out`` and flushed when that is given. A terminal
    without the protocol ignores both. Empty on Windows.

    An application names "kitty" in ``App.key_reports`` instead: the app
    then sets ``set_kitty_keys`` for as long as it has the terminal, and
    every ``RawMode`` enter and exit pushes and pops. This is for whoever
    writes to a terminal without a ``RawMode``: each push needs its own
    pop, on the same screen (the alternate screen has a stack of its own)."""
    if sys.platform == "win32":
        return ""
    seq = _kitty_push() if on else _KITTY_POP
    if out is not None:
        out.write(seq)
        out.flush()
    return seq


# ---------------------------------------------------------------------------
# The input buffer.
#
# Everything read from the tty lands here (one os.read of up to CHUNK bytes
# at a time) and the decoder consumes complete events from its front. An
# incomplete trailing sequence (a CSI split across two reads on a slow link,
# a UTF-8 lead byte without its continuation bytes, half an SGR mouse
# report) simply stays in the buffer for the next call instead of blocking
# the UI in a byte-at-a-time read. query_bg_color() also reads into it, so
# keystrokes that arrive while it waits for the terminal's OSC reply are
# decoded afterwards in order. ``_PUSHBACK`` is the historical name of that
# read-ahead store and is kept as an alias of the same bytearray.
# ---------------------------------------------------------------------------
_BUF = bytearray()
_PUSHBACK = _BUF
CHUNK = 4096
# Longest parameter string accepted in a CSI / SGR-mouse sequence before it
# is given up as garbage ("UNKNOWN"), and longest terminal reply string
# (OSC/DCS/APC/PM) swallowed before the sink gives up on finding its
# terminator.
CSI_PARAM_MAX = 32
STRING_MAX = 4096
# Longest bracketed paste (bytes between ESC [ 200~ and ESC [ 201~) held
# while waiting for its end marker; a longer one is delivered truncated.
PASTE_MAX = 1 << 20
_PASTE_END = b"\x1b[201~"

# ``_eof[0]``: os.read returned b"" (stdin closed / tty hung up).
# ``_eof[1]``: that has already been reported as the "EOF" event.
_eof = [False, False]
# Identity ``(fd, st_dev, st_ino)`` of the file the buffered bytes were read
# from. Bytes read from one open file are never decoded as another's input:
# a read from a different one (another fd, or the same fd number reopened
# on a new pipe) drops them first (``_fill``).
_buf_src = [None]
# Set by ``_wait`` when the buffer holds a lone ESC and ESC_TIMEOUT passed
# with nothing following it: the ESC is then a complete ESCAPE key.
_esc_expired = [False]
# time.monotonic() when a wait for the byte after a lone ESC was first cut
# short by a wake (see ``_wait``), else None.
_esc_t0 = [None]


def _reset():
    """Forget read-ahead bytes and EOF state (RawMode.__enter__). Bytes
    pushed into ``_PUSHBACK`` right after this are adopted by whichever fd
    is read next."""
    _BUF.clear()
    _cut[0] = _sink[0] = ""
    _eof[0] = _eof[1] = False
    _esc_expired[0] = False
    _esc_t0[0] = None
    _buf_src[0] = None
    _mods_held[0] = 0


def _lone_esc():
    return len(_BUF) == 1 and _BUF[0] == 0x1b


def _claim(fd):
    """Make the buffer ``fd``'s: drop bytes read from a different open
    file (see ``_buf_src``). Called once per read_key / pump_input."""
    try:
        st = os.fstat(fd)
        src = (fd, st.st_dev, st.st_ino)
    except OSError:
        src = (fd, None, None)
    if _buf_src[0] != src:
        if _buf_src[0] is not None:
            _BUF.clear()
            _cut[0] = _sink[0] = ""
            _eof[0] = _eof[1] = False
            _esc_expired[0] = False
            _esc_t0[0] = None
            _mods_held[0] = 0
        _buf_src[0] = src


# Decoder results that are not events.
_MORE = object()          # incomplete sequence at the end of the buffer
_MORE_STRING = object()   # incomplete OSC/DCS/APC/PM reply string
_SKIP = object()          # bytes consumed, nothing to report

_CSI = {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT",
        "H": "HOME", "F": "END", "Z": "BACKTAB",
        "P": "F1", "Q": "F2", "R": "F3", "S": "F4",
        # focus reports (RawMode(focus=True) -> ?1004h): never modified
        "I": "FOCUS_IN", "O": "FOCUS_OUT"}
_TILDE = {"1": "HOME", "2": "INSERT", "3": "DELETE", "4": "END",
          "5": "PGUP", "6": "PGDN",
          "11": "F1", "12": "F2", "13": "F3", "14": "F4", "15": "F5",
          "17": "F6", "18": "F7", "19": "F8", "20": "F9", "21": "F10",
          "23": "F11", "24": "F12"}
_SS3 = {"P": "F1", "Q": "F2", "R": "F3", "S": "F4", "H": "HOME", "F": "END"}


#: Modifier bits of ``MouseEvent.mods`` (the xterm button-field bits).
MOD_SHIFT, MOD_ALT, MOD_CTRL = 4, 8, 16


class MouseEvent(tuple):
    """A mouse event: the usual ``(name, x, y, btn)`` 4-tuple (equal to,
    and unpacked like, a plain one) that also carries ``mods``, the modifier
    keys held while it happened, as the bits ``MOD_SHIFT``, ``MOD_ALT`` and
    ``MOD_CTRL``. Only events with a modifier are of this class (a terminal
    reports them in SGR mouse mode, the Windows console in every mouse
    record); read it with ``getattr(ev, "mods", 0)``."""
    mods = 0


def _with_mods(ev, mods):
    if not mods:
        return ev
    out = MouseEvent(ev)
    out.mods = mods
    return out


def _sgr_mouse_event(params, final):
    """Decode the body of an SGR mouse report: ``params`` is the 'b;x;y'
    text, ``final`` 'M' (press / wheel / motion) or 'm' (release).

    Returns a 4-tuple ``(name, x, y, btn)`` (0-based x/y). ``btn`` is the
    button identity from the low 2 bits of the button field: 0=left,
    1=middle, 2=right (None for wheel events, which carry no button).
    Press/release/drag all report the same button id so app-side
    double-click logic can require the same button.

    Bit 32 marks motion. With a real button in the low bits that is a
    ``MOUSE_DRAG``; low bits == 3 means "no button" (the terminal only sends
    these under ?1003h any-event tracking) and yields ``("MOUSE_MOVE", x, y,
    None)``. Malformed bodies decode to ``"UNKNOWN"``."""
    try:
        b_s, x_s, y_s = params.split(";")
        b, x, y = int(b_s), int(x_s) - 1, int(y_s) - 1
    except ValueError:
        return "UNKNOWN"
    mods = b & 28        # Shift 4, Alt 8, Ctrl 16
    if b & 64:
        return _with_mods(("MOUSE_WHEEL_DOWN" if b & 1 else "MOUSE_WHEEL_UP", x, y, None), mods)
    btn = b & 3          # 0=left, 1=middle, 2=right, 3=none (motion only)
    if b & 32 and btn == 3:
        return _with_mods(("MOUSE_MOVE", x, y, None), mods)
    if final == "m":
        return _with_mods(("MOUSE_UP", x, y, btn), mods)
    if b & 32:
        return _with_mods(("MOUSE_DRAG", x, y, btn), mods)
    return _with_mods(("MOUSE_DOWN", x, y, btn), mods)


def _modifiers(code):
    """xterm / kitty modifier parameter (``2`` = Shift, ``3`` = Alt, ``5`` =
    Ctrl, sums for combinations, ``1`` or absent = none) as a
    ``(ctrl, alt, shift)`` triple. Meta (bit 8) counts as Alt."""
    bits = code - 1
    return bool(bits & 4), bool(bits & 10), bool(bits & 1)


# kitty functional key codes. The numeric pad: the key each one is.
_KITTY_PAD = {57399 + _i: str(_i) for _i in range(10)}
_KITTY_PAD.update({
    57409: ".", 57410: "/", 57411: "KP_STAR", 57412: "KP_MINUS", 57413: "KP_PLUS",
    57414: "KP_ENTER", 57415: "=", 57416: ",", 57417: "LEFT", 57418: "RIGHT",
    57419: "UP", 57420: "DOWN", 57421: "PGUP", 57422: "PGDN", 57423: "HOME",
    57424: "END", 57425: "INSERT", 57426: "DELETE"})
# Left and right modifier keys: the bit each one holds down. 0: super, hyper,
# meta and the ISO level shifts, which have no bit here.
_KITTY_MODS = {57441: MOD_SHIFT, 57442: MOD_CTRL, 57443: MOD_ALT,
               57444: 0, 57445: 0, 57446: 0,
               57447: MOD_SHIFT, 57448: MOD_CTRL, 57449: MOD_ALT,
               57450: 0, 57451: 0, 57452: 0, 57453: 0, 57454: 0}
_KITTY_LOCKS = frozenset((57358, 57359, 57360))      # caps, scroll, num lock


def _u_text(field):
    """The associated text of a CSI u report (code points joined by ``:``),
    "" when it is absent or holds a control character. ValueError when it is
    malformed."""
    text = "".join(chr(int(c)) for c in field.split(":") if c)
    for ch in text:
        if 0xd800 <= ord(ch) <= 0xdfff:
            raise ValueError(field)
        if ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f:
            return ""
    return text


def _csi_u_event(params):
    """kitty keyboard protocol ``ESC [ code;mod u``: ``code`` is the key's
    code point (optionally ``code:shifted:base``), ``mod`` the xterm-style
    modifier parameter (optionally ``mod:event``). Named keys take the usual
    prefixes (``SHIFT_ENTER``, ``CTRL_TAB``), letters become ``CTRL_A`` /
    ``ALT_a`` as the legacy encodings do, and anything else is the plain
    character, prefixed when Ctrl or Alt is held.

    What a terminal adds under ``KITTY_FLAGS`` is read too: the text of the
    key (a third parameter; more than one character of it is a
    ``("PASTE", text)`` event, which an App drops while a modal window
    blocks), the shifted character, the numeric pad's codes, bare modifier
    keys (``("MODS", bits)`` when asked for, else skipped), lock keys
    (skipped) and key releases (``event`` 3, skipped)."""
    parts = params.split(";")
    try:
        codes = parts[0].split(":")
        cp = int(codes[0])
        shifted = int(codes[1]) if len(codes) > 1 and codes[1] else 0
        mod_s, _sep, kind = (parts[1] if len(parts) > 1 else "").partition(":")
        mod = int(mod_s) if mod_s else 1
        text = _u_text(parts[2]) if len(parts) > 2 else ""
    except (ValueError, OverflowError):
        return "UNKNOWN"
    if mod < 1 or cp < 0 or cp > 0x10ffff or 0xd800 <= cp <= 0xdfff:
        return "UNKNOWN"
    ctrl, alt, shift = _modifiers(mod)
    bit = _KITTY_MODS.get(cp)
    if bit is not None:
        if not bit or kind == "2" or not _mod_events[0]:
            return _SKIP
        # The report's modifiers include the key's own press or release; a
        # second Shift still held keeps the bit when the first goes up.
        held = mod - 1
        bits = ((MOD_SHIFT if held & 1 else 0) | (MOD_ALT if held & 2 else 0)
                | (MOD_CTRL if held & 4 else 0))
        return ("MODS", bits if kind == "3" else bits | bit)
    if kind == "3" or cp in _KITTY_LOCKS:
        return _SKIP                              # a key going up; no key, as on Windows
    pad = _KITTY_PAD.get(cp)
    if pad is not None:
        if pad in KEYPAD_KEYS and not _keypad[0]:
            pad = KEYPAD_KEYS[pad]
        if len(pad) > 1:
            return modified(pad, ctrl, alt, shift)
        cp, shifted = ord(pad), 0
    name = control_key(cp) if cp < 0x20 or cp == 0x7f else None
    if name is not None:
        if name.startswith("CTRL_"):
            ctrl = False                          # a C0 Ctrl+letter code already says so
        elif name == "BACKSPACE" and not ctrl and not alt:
            shift = False                         # still deletes with Shift down, as on Windows
        return modified(name, ctrl, alt, shift)
    if text and not ctrl and not alt:
        return text if len(text) == 1 else ("PASTE", text)
    if cp < 0x20 or cp >= 0xe000:                 # unnamed control / kitty functional key
        if cp == BACKSLASH_BYTE and _extended[0]:
            return CTRL_BACKSLASH
        return "UNKNOWN"
    ch = chr(cp)
    if ch.isalpha() and len(ch.upper()) == 1:
        if ctrl:
            return modified(ch.upper(), ctrl, alt, False)
        if alt:
            return "ALT_" + (ch.upper() if shift else ch.lower())
        return ch.upper() if shift else ch
    if ctrl and not alt and ch == "\\" and _extended[0]:
        return CTRL_BACKSLASH
    if ctrl and shift and not alt and "0" <= ch <= "9" and _extended[0]:
        return modified(ch, True, False, True)    # CTRL_SHIFT_1
    if shift and not ctrl and 0x20 < shifted < 0xd800:
        ch = chr(shifted)                         # "!", ALT_! as ESC ! reads
    if ctrl or alt:
        return modified(ch, ctrl, alt, False)
    return ch


def _csi_event(params, final):
    """Name for a complete CSI sequence ``ESC [ params final``: the cursor /
    edit / function key named by the final byte (or by the first parameter
    for ``~``), prefixed with the modifiers in the second parameter —
    ``ESC [ 1;5 C`` is ``CTRL_RIGHT``, ``ESC [ 3;2 ~`` is ``SHIFT_DELETE``,
    ``ESC [ 1;5 P`` is ``CTRL_F1``. The kitty protocol may add the kind of
    event to the modifiers (``ESC [ 1;5:3 C``): 3, a key going up, is
    skipped."""
    if final == "u":
        return _csi_u_event(params)
    parts = params.split(";") if params else []
    mod_s, _sep, kind = (parts[1] if len(parts) > 1 else "").partition(":")
    try:
        mod = int(mod_s) if mod_s else 1
    except ValueError:
        return "UNKNOWN"
    if final == "~":
        name = _TILDE.get(parts[0] if parts else "")
    else:
        name = _CSI.get(final)
        if name is not None and parts and parts[0] not in ("", "1"):
            name = None                       # unknown first parameter
    if name is None or mod < 1:
        return "UNKNOWN"
    if kind == "3":
        return _SKIP
    return modified(name, *_modifiers(mod))


def _decode(buf):
    """Decode the event at the front of ``buf`` (bytes-like, non-empty).

    Returns ``(event, n)``: ``event`` is a key name, a character, a mouse
    tuple, or ``_SKIP`` (a terminal reply string that was swallowed, a key
    release), and
    ``n`` the number of bytes it occupied. Returns ``(_MORE, 0)`` when the
    buffer ends inside a sequence and ``(_MORE_STRING, 0)`` when it ends
    inside an OSC/DCS/APC/PM reply string. Pure: no I/O, no module state but
    the opt-in switches (``set_extended_keys`` and the others)."""
    o = buf[0]
    ln = len(buf)

    if o == 0x1b:
        if ln < 2:
            return _MORE, 0
        n = buf[1]
        if n == 0x5b:                                   # ESC [  CSI
            if ln < 3:
                return _MORE, 0
            j = 2
            mouse = buf[2] == 0x3c                      # ESC [ <  SGR mouse
            if mouse:
                j = 3
            start = j
            while j < ln and 0x30 <= buf[j] <= 0x3f:    # parameter bytes
                j += 1
            while j < ln and 0x20 <= buf[j] <= 0x2f:    # intermediate bytes
                j += 1
            private = buf[2] == 0x3f                    # ESC [ ?  an answer
            if j - start > (ANSWER_MAX if private else CSI_PARAM_MAX):
                return "UNKNOWN", j
            if j >= ln:
                return _MORE, 0
            fin = buf[j]
            if not 0x40 <= fin <= 0x7e:                 # not a final byte
                return "UNKNOWN", j
            params = buf[start:j].decode("ascii", "replace")
            final = chr(fin)
            if (private and final in "cS"               # an answer: never a key
                    or final == "t" and params.startswith("6;")):
                return _SKIP, j + 1
            if mouse:
                if final in ("M", "m"):
                    return _sgr_mouse_event(params, final), j + 1
                return "UNKNOWN", j + 1
            if final == "~" and params == "200":            # bracketed paste
                body = j + 1
                k = buf.find(_PASTE_END, body)
                if k == -1:
                    if ln - body <= PASTE_MAX:
                        return _MORE, 0
                    k, end = ln, ln
                else:
                    end = k + len(_PASTE_END)
                text = bytes(buf[body:k]).decode("utf-8", "replace")
                return ("PASTE", text.replace("\r\n", "\n").replace("\r", "\n")), end
            return _csi_event(params, final), j + 1
        if n == 0x4f:                                   # ESC O  SS3
            if ln < 3:
                return _MORE, 0
            return _SS3.get(chr(buf[2]), "UNKNOWN"), 3
        if n in (0x5d, 0x50, 0x5f, 0x5e):               # ESC ] P _ ^  strings
            # OSC / DCS / APC / PM: a terminal *reply* (a late OSC 11
            # background answer, a colour query, DA...), never a key. Swallow
            # it up to BEL or ESC \ (ST).
            k = buf.find(b"\x07", 2)
            st = buf.find(b"\x1b\\", 2)
            if st != -1 and (k == -1 or st < k):
                return _SKIP, st + 2
            if k != -1:
                return _SKIP, k + 1
            if ln > STRING_MAX:
                return _SKIP, ln
            return _MORE_STRING, 0
        if n == 0x1b:                                   # ESC ESC
            return "ESCAPE", 1
        return "ALT_" + chr(n).lower(), 2

    if o < 0x80:
        name = control_key(o)
        if name is None and o == BACKSLASH_BYTE and _extended[0]:
            name = CTRL_BACKSLASH
        return (name if name is not None else chr(o)), 1

    # UTF-8 multibyte: lead byte + continuation bytes.
    if o >= 0xf8 or o < 0xc0:
        return "UNKNOWN", 1                             # stray / invalid lead
    extra = 3 if o >= 0xf0 else 2 if o >= 0xe0 else 1
    j = 1
    while j <= extra and j < ln and 0x80 <= buf[j] <= 0xbf:
        j += 1
    if j <= extra:
        if j >= ln:
            return _MORE, 0                             # continuation bytes pending
        return "UNKNOWN", j                             # truncated by a non-continuation byte
    try:
        return bytes(buf[:j]).decode("utf-8"), j
    except UnicodeDecodeError:
        return "UNKNOWN", j


def _track_mods(ev):
    """``(event, again)``: a decoded event with ``("MODS", bits)`` reduced to
    changes of ``_mods_held`` (``_SKIP`` when nothing changed). When the focus
    is lost with a key down, ``("MODS", 0)`` comes first: ``again`` is then
    True and the bytes of the focus report stay for the next call."""
    if ev == "FOCUS_OUT":
        if _mods_held[0]:
            _mods_held[0] = 0
            return ("MODS", 0), True
    elif isinstance(ev, tuple) and ev[0] == "MODS":
        if ev[1] == _mods_held[0]:
            return _SKIP, False
        _mods_held[0] = ev[1]
    return ev, False


def decode_bytes(buf, flush=False):
    """Decode every complete event at the front of ``buf`` (a bytearray),
    consuming the bytes used, and return the events as a list. Bytes of an
    incomplete trailing sequence stay in ``buf`` for the next call, unless
    ``flush`` is True: a lone trailing ESC is then "ESCAPE", a truncated
    reply string is dropped and any other partial tail is reported as
    "UNKNOWN". Pure (no fd, no module state but the opt-in switches and,
    with ``set_mod_events(True)``, the modifiers held: one set per process)
    — the chunked decoder for an embedding that receives terminal bytes from
    somewhere other than a tty (a WebSocket, a pty, a test)."""
    events = []
    while buf:
        ev, n = _decode(buf)
        if ev is _MORE or ev is _MORE_STRING:
            if not flush:
                break
            if len(buf) == 1 and buf[0] == 0x1b:
                ev, n = "ESCAPE", 1
            elif ev is _MORE_STRING:
                ev, n = _SKIP, len(buf)
            else:
                ev, n = "UNKNOWN", len(buf)
        if _mod_events[0]:
            ev, again = _track_mods(ev)
            if again:
                n = 0
        del buf[:n]
        if ev is _SKIP:
            continue
        _coalesce_append(events, ev)
    return events


def _read_sgr_mouse(fd):
    """Decode one SGR mouse report whose ``ESC [ <`` prefix has already been
    consumed, reading its body ('b;x;y' + M/m) from ``fd``. Returns the same
    4-tuple as ``_sgr_mouse_event``. Reads only from ``fd`` (not the shared
    buffer) so it can be exercised on a bare pipe on any platform."""
    data = bytearray(b"\x1b[<")
    while True:
        try:
            chunk = os.read(fd, 64)
        except OSError:
            chunk = b""
        if not chunk:
            return "UNKNOWN"
        data += chunk
        ev, _n = _decode(data)
        if ev is not _MORE:
            return ev


_HEX = rb"([0-9a-fA-F]{1,4})"
_OSC_BG = re.compile(
    rb"\x1b\]11;(?:"
    rb"rgb:" + _HEX + rb"/" + _HEX + rb"/" + _HEX + rb"|"
    rb"rgba:" + _HEX + rb"/" + _HEX + rb"/" + _HEX + rb"/[0-9a-fA-F]{1,4}|"
    rb"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})"
    rb")(?:\x1b\\|\x07)")


def _top8(h):
    """Top 8 bits of a 1-4 hex-digit colour component as 0..255."""
    v = int(h, 16)
    if len(h) == 1:
        return v * 17                     # 0xf -> 0xff
    return v >> (4 * (len(h) - 2))


def parse_bg_reply(data):
    """``(hex, rest)``: the terminal's background from an OSC 11 reply inside
    ``data`` and the bytes around it, which are ordinary input. Accepts the
    xterm ``rgb:r/g/b`` form with 1-4 hex digits per component (4 is what
    xterm sends), ``rgba:r/g/b/a`` (alpha ignored) and ``#rrggbb`` /
    ``#rgb``. ``(None, data)`` when there is no complete reply."""
    m = _OSC_BG.search(data)
    if not m:
        return None, data
    g = m.groups()
    if g[0] is not None:
        comps = [_top8(c) for c in g[0:3]]
    elif g[3] is not None:
        comps = [_top8(c) for c in g[3:6]]
    else:
        h = g[6]
        step = len(h) // 3
        comps = [_top8(h[i * step:(i + 1) * step]) for i in range(3)]
    return "#%02x%02x%02x" % tuple(comps), data[:m.start()] + data[m.end():]


def query_bg_color(fd=None, out=None, timeout=0.15):
    """Ask the terminal for its background colour (OSC 11) and return it as
    ``'#rrggbb'``, or None when nothing arrives within ``timeout`` seconds.

    POSIX only, and only meaningful inside RawMode (the reply is read from
    the tty like a keystroke). Keystrokes that arrive while waiting stay in
    the input buffer and are decoded afterwards, so nothing typed is lost;
    a partial reply left behind by a timeout is swallowed by the decoder's
    reply-string sink once the rest of it arrives."""
    if sys.platform == "win32":
        return None
    if fd is None:
        fd = sys.stdin.fileno()
    if out is None:
        out = sys.stdout
    _claim(fd)
    try:
        out.write("\x1b]11;?\x1b\\")
        out.flush()
    except (OSError, ValueError):
        return None
    deadline = time.monotonic() + timeout
    color = None
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or not _fill(fd, left):
            break
        color, rest = parse_bg_reply(bytes(_BUF))
        if color is not None:
            _BUF[:] = rest
            break
    return color


# ---------------------------------------------------------------------------
# Inline mode (``App.inline = N``): the app draws in N rows under the cursor
# instead of on the alternate screen.
#
# Entering asks where the cursor is (CPR, ``ESC [ 6 n``, answered as
# ``ESC [ row ; col R``), prints the line feeds that make room for N rows
# (the terminal scrolls when the cursor is near the bottom), then sets a
# scroll region over those rows (DECSTBM, ``ESC [ top ; bottom r``) and
# origin mode (DECOM, ``ESC [ ? 6 h``). Under origin mode every absolute
# cursor move counts from the region's top row, so the renderers (Python and
# Rust) land inside the region unchanged. Leaving resets origin mode and the
# region and puts the cursor below the area (the last frame stays) or at its
# top after erasing it.
#
# The functions here are pure (strings in, strings out) and shared by the
# POSIX RawMode below and keyboard_win.RawMode, so the exact bytes can be
# tested on any platform.
# ---------------------------------------------------------------------------
CPR_QUERY = "\x1b[6n"
#: Seconds to wait for the answer to ``CPR_QUERY``; without one the cursor
#: is taken to be on the last row.
INLINE_CPR_TIMEOUT = 0.2
#: Fewest rows of an inline region: DECSTBM needs top < bottom.
INLINE_MIN_ROWS = 2
_CPR = re.compile(rb"\x1b\[(\d{1,5});(\d{1,5})R")


def parse_cpr_reply(data):
    """``((row, col), rest)``: the 1-based cursor position from a CPR
    answer inside ``data`` (bytes) and the bytes around it, which are
    ordinary input. ``(None, data)`` when there is no complete answer."""
    m = _CPR.search(data)
    if not m:
        return None, data
    pos = (int(m.group(1)), int(m.group(2)))
    return pos, data[:m.start()] + data[m.end():]


def query_cursor_pos(fd=None, out=None, timeout=INLINE_CPR_TIMEOUT):
    """Ask the terminal where the cursor is (CPR) and return ``(row,
    col)``, 1-based, or None when no answer arrives within ``timeout``.

    POSIX only, and only meaningful inside RawMode, like ``query_bg_color``
    (same buffer: keys typed while waiting are decoded afterwards)."""
    if sys.platform == "win32":
        return None
    if fd is None:
        fd = sys.stdin.fileno()
    if out is None:
        out = sys.stdout
    _claim(fd)
    try:
        out.write(CPR_QUERY)
        out.flush()
    except (OSError, ValueError):
        return None
    deadline = time.monotonic() + timeout
    pos = None
    while True:
        pos, rest = parse_cpr_reply(bytes(_BUF))
        if pos is not None:
            _BUF[:] = rest
            break
        left = deadline - time.monotonic()
        if left <= 0 or not _fill(fd, left):
            break
    return pos


def inline_rows(n, height):
    """The rows an inline region of ``n`` gets on a terminal ``height``
    rows high: ``n`` clamped to ``INLINE_MIN_ROWS .. height``; 0 when the
    terminal is lower than ``INLINE_MIN_ROWS`` (no region possible)."""
    height = int(height)
    if height < INLINE_MIN_ROWS:
        return 0
    return max(INLINE_MIN_ROWS, min(int(n), height))


def inline_layout(row, col, height, n):
    """``(seq, top, n)``: the bytes that make room for an ``n``-row region
    at the cursor and set it up, the region's first row (1-based) and its
    clamped height.

    ``row`` / ``col`` is the cursor as CPR answered (None: no answer, the
    cursor is taken to be on the last row, column 1). A cursor past column
    1 means its line holds text: the region starts on the next line. The
    ``n - 1`` line feeds scroll the terminal when the region would not fit
    below the cursor; the region then ends on the last row. Then DECSTBM
    over the region and DECOM, which both home the cursor to the region's
    top-left cell. ``n`` must be ``inline_rows`` of the height."""
    height = int(height)
    n = inline_rows(n, height)
    if row is None:
        row, col = height, 1
    row = max(1, min(int(row), height))
    parts = []
    if col is not None and int(col) > 1:
        parts.append("\r\n")
        row = min(row + 1, height)
    if n > 1:
        parts.append("\n" * (n - 1))
    top = min(row, height - n + 1)
    parts.append("\x1b[%d;%dr\x1b[?6h" % (top, top + n - 1))
    return "".join(parts), top, n


def inline_restore(top, n, keep=True):
    """The bytes that end an inline region at ``top`` (1-based), ``n``
    rows high: origin mode off, scroll region reset, then the cursor on the
    line below the area (``keep``: the last frame stays; at the bottom of
    the screen the line feed scrolls it up one row) or, with ``keep``
    False, on the area's first row after erasing from there to the end of
    the screen."""
    if keep:
        return "\x1b[?6l\x1b[r\x1b[%d;1H\n" % (top + n - 1)
    return "\x1b[?6l\x1b[r\x1b[%d;1H\x1b[J" % top


def inline_reanchor(top, n, old_height, height, want):
    """After a resize from ``old_height`` to ``height`` rows: ``(seq, row,
    n)``. ``seq`` resets origin mode and the region, erases the rows the old
    area may now occupy and puts the cursor on ``row``, where the new
    region of ``n`` rows (``want`` clamped to the new height) is laid out
    again with ``inline_layout`` (after asking the terminal where the
    cursor really is). A region that ended on the last row stays at the
    bottom (terminals keep the cursor's rows on screen when they shrink);
    any other keeps its top row while it fits."""
    n2 = inline_rows(want, height)
    if not n2:
        return "\x1b[?6l\x1b[r", None, 0
    if top + n - 1 >= old_height:
        row = height - n2 + 1
    else:
        row = min(top, height - n2 + 1)
    erase = max(1, min(top, row, height))
    seq = "\x1b[0m\x1b[?6l\x1b[r\x1b[%d;1H\x1b[J" % erase
    if row != erase:
        seq += "\x1b[%d;1H" % row
    return seq, row, n2


# The descriptor of the entered POSIX RawMode, None while none is entered:
# ``input_pending`` only looks at the terminal then.
_raw_on = [None]


class _PosixRawMode:
    """Context manager: raw input, alternate screen, hidden cursor, mouse
    reporting, optionally bracketed paste. Bound as ``RawMode`` on POSIX
    (the ``else:`` branch below); on Windows ``keyboard_win.RawMode`` takes
    its place.

    Defined at module level, like ``_read_sgr_mouse``, so the exact bytes it
    writes can be asserted on any platform: the ``hover=False`` default must
    never change what an SSH user's terminal receives. Only ``__enter__`` /
    ``__exit__`` touch termios/tty, and they import them lazily, so merely
    constructing the object is platform-neutral.

    ``hover=True`` requests any-event mouse tracking (``?1003h``), under
    which the terminal also reports pointer motion with no button held —
    surfaced as ``("MOUSE_MOVE", x, y, None)``. It stands in for ``?1002h``
    (a strict subset) rather than being added to it. Strictly opt-in:
    ?1003h floods a slow link with motion reports. Exit always releases
    every tracking mode either setting could have enabled, so the terminal
    is left clean regardless of how it was entered.

    ``paste=True`` turns on bracketed paste (``?2004h``): pasted text then
    arrives as one ``("PASTE", text)`` event instead of a stream of keys
    (see the module docstring). Opt-in so the default enter string stays
    byte-identical; exit always sends ``?2004l``.

    ``kitty=True`` pushes the kitty keyboard protocol's disambiguate flag
    (``ESC [ > 1 u``), under which the terminal reports Shift+Enter,
    Ctrl+Tab, Ctrl+letter and friends as CSI u sequences that the decoder
    always understands. Exit pops it (``ESC [ < u``). Off by default. With
    ``set_kitty_keys(True)`` every instance pushes the full set of flags
    instead, still one level (see there).

    ``inline=N`` (``App.inline``) enters without the alternate screen and
    without clearing it (``ENTER_INLINE``): after the enter string it asks
    the cursor position (``query_cursor_pos``), makes room for N rows and
    sets the scroll region and origin mode (``inline_layout``); ``region``
    is then ``(top, rows)`` and ``mouse_offset`` the 0-based row to take off
    mouse reports. Exit resets them and leaves the cursor below the area
    (``inline_keep=True``) or erases the area (``inline_keep=False``), see
    ``inline_restore``. A terminal lower than ``INLINE_MIN_ROWS`` gets the
    alternate screen after all (``region`` stays None).

    ``plain=True`` (``console_ui.prompt``): raw input only. Nothing is
    written on entry or exit but what ``paste`` / ``kitty`` / ``focus``
    ask for, read-ahead input is kept for the next reader, and exit does
    not discard type-ahead.
    """

    # ?1002h (button-event tracking) reports press, release, wheel AND
    # motion-while-held, which is what Widget.on_drag needs. ?1000h (the
    # setting before that) never emits motion, so drags were invisible.
    ENTER = "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[?1002h\x1b[?1006h"
    # ?1003h (any-event tracking): everything ?1002h reports, plus motion
    # with no button held.
    ENTER_HOVER = "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[?1003h\x1b[?1006h"
    # Releases ?1002l AND ?1003l whichever was requested (and the legacy
    # ?1000l), so a terminal never stays in a tracking mode after exit.
    EXIT = ("\x1b[<u\x1b[?1004l\x1b[?2004l\x1b[?1002l\x1b[?1003l\x1b[?1000l\x1b[?1006l"
            "\x1b[0m\x1b[?25h\x1b[?1049l")
    # Bracketed paste on; appended to ENTER / ENTER_HOVER when paste=True.
    PASTE_ON = "\x1b[?2004h"
    # kitty keyboard protocol, disambiguate-escape-codes flag; kitty=True.
    KITTY_ON = "\x1b[>1u"
    # Focus in/out reports (ESC [ I / ESC [ O); focus=True.
    FOCUS_ON = "\x1b[?1004h"
    # inline=N: ENTER / ENTER_HOVER without ?1049h (alternate screen) and
    # 2J (clear). The cursor stays hidden: the frames place it themselves.
    ENTER_INLINE = "\x1b[?25l\x1b[?1002h\x1b[?1006h"
    ENTER_INLINE_HOVER = "\x1b[?25l\x1b[?1003h\x1b[?1006h"
    # inline=N: EXIT up to the SGR reset; inline_restore() and ?25h follow.
    EXIT_INLINE = ("\x1b[<u\x1b[?1004l\x1b[?2004l\x1b[?1002l\x1b[?1003l\x1b[?1000l"
                   "\x1b[?1006l\x1b[0m")
    # inline=N on a terminal too low for a region: the alternate screen
    # after all, as ENTER would have asked for it.
    INLINE_FALLBACK = "\x1b[?1049h\x1b[2J"

    def __init__(self, fd=None, hover=False, paste=False, kitty=False, focus=False,
                 inline=0, inline_keep=True, plain=False):
        self.fd = fd if fd is not None else sys.stdin.fileno()
        self.hover = bool(hover)
        self.paste = bool(paste)
        self.kitty = bool(kitty)
        self.focus = bool(focus)
        self.inline = max(0, int(inline or 0))
        self.inline_keep = bool(inline_keep)
        self.plain = bool(plain)
        self.saved = None
        #: (top, rows) of the inline region while entered, else None.
        self.region = None
        #: Terminal height the region was laid out for.
        self.height = None
        #: 0-based terminal row of the region's top (mouse reports).
        self.mouse_offset = 0
        self._fallback = False
        # Whether __enter__ pushed a kitty keyboard level; None outside.
        self._pushed = None

    def _kitty_sequence(self):
        """The one kitty keyboard push of an enter, or ""."""
        if _kitty[0]:
            return _kitty_push()
        return self.KITTY_ON if self.kitty else ""

    def enter_sequence(self):
        """The escape string ``__enter__`` writes for this instance (before
        the cursor query of inline mode)."""
        if self.plain:
            seq = ""
        elif self.inline:
            seq = self.ENTER_INLINE_HOVER if self.hover else self.ENTER_INLINE
        else:
            seq = self.ENTER_HOVER if self.hover else self.ENTER
        if self.paste:
            seq += self.PASTE_ON
        seq += self._kitty_sequence()
        if self.focus:
            seq += self.FOCUS_ON
        return seq

    def exit_sequence(self):
        """The escape string ``__exit__`` writes: the same for every
        full-screen instance; inline mode ends the region it set up; plain
        mode undoes only what it asked for."""
        if self.plain:
            seq = ""
            pushed = self._pushed
            if self._kitty_sequence() if pushed is None else pushed:
                seq += _KITTY_POP
            if self.focus:
                seq += "\x1b[?1004l"
            if self.paste:
                seq += "\x1b[?2004l"
            return seq
        if self.inline and not self._fallback:
            seq = self.EXIT_INLINE
            if self.region is not None:
                seq += inline_restore(self.region[0], self.region[1], self.inline_keep)
            return seq + "\x1b[?25h"
        return self.EXIT

    def _height(self):
        from . import termsize
        return termsize.get_terminal_size((80, 24)).lines

    def _inline_enter(self):
        """Ask the cursor row, make room, set region and origin mode."""
        h = self._height()
        if not inline_rows(self.inline, h):
            self._fallback = True
            # The kitty level was pushed on the main screen and the exit pops
            # on the alternate one: move it over.
            push = self._kitty_sequence()
            sys.stdout.write((_KITTY_POP if push else "") + self.INLINE_FALLBACK + push)
            sys.stdout.flush()
            return
        pos = query_cursor_pos(self.fd, sys.stdout, INLINE_CPR_TIMEOUT)
        seq, top, n = inline_layout(pos[0] if pos else None, pos[1] if pos else None,
                                    h, self.inline)
        sys.stdout.write(seq)
        sys.stdout.flush()
        self.region, self.height, self.mouse_offset = (top, n), h, top - 1

    def inline_resize(self, height):
        """The terminal is now ``height`` rows high: lay the region out
        again (``inline_reanchor``, a new cursor query, ``inline_layout``).
        True when anything was written (the caller repaints in full)."""
        if self.region is None or height == self.height:
            return False
        top, n = self.region
        seq, row, n2 = inline_reanchor(top, n, self.height, height, self.inline)
        sys.stdout.write(seq)
        sys.stdout.flush()
        if not n2:
            # Too low for a region now: leave it off until the terminal
            # grows again; the app keeps drawing from the top.
            self.region, self.height, self.mouse_offset = None, height, 0
            return True
        pos = query_cursor_pos(self.fd, sys.stdout, INLINE_CPR_TIMEOUT)
        seq, top, n = inline_layout(pos[0] if pos else row, 1, height, n2)
        sys.stdout.write(seq)
        sys.stdout.flush()
        self.region, self.height, self.mouse_offset = (top, n), height, top - 1
        return True

    def __enter__(self):
        import termios
        import tty
        self.saved = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        if not self.plain:
            _reset()               # nothing read ahead belongs to this session
        self.region, self._fallback = None, False
        self._pushed = bool(self._kitty_sequence())
        try:
            sys.stdout.write(self.enter_sequence())
            sys.stdout.flush()
            if self.inline and not self.plain:
                self._inline_enter()
        except BaseException:
            # stdout is gone (closed pipe, EIO): do not leave the shell in
            # raw mode behind the exception.
            self._restore(termios, termios.TCSADRAIN)
            raise
        _raw_on[0] = self.fd
        return self

    # Reports the terminal sent before it processed EXIT are still unread at
    # exit: the mouse release after a click on Quit (sent while a quit fade
    # still runs), a focus-out, an OSC 11 reply. Left in the input queue,
    # the shell echoes them as "0;79;57m" at its next prompt. __exit__ waits
    # this long for the ones still on the wire, then restores the saved
    # termios with TCSAFLUSH, which discards the input queue in the same call.
    LATE_INPUT_WAIT = 0.08

    def __exit__(self, *exc):
        import termios
        _raw_on[0] = None
        try:
            seq = self.exit_sequence()
            if seq:
                sys.stdout.write(seq)
                sys.stdout.flush()
            if not self.plain:
                time.sleep(self.LATE_INPUT_WAIT)   # reports still on the wire
        finally:
            # tcsetattr must run even when the write fails (BrokenPipe/EIO
            # at exit used to leave the shell in raw mode) or the wait is
            # interrupted. Plain mode (a prompt) keeps type-ahead.
            self.region = self._pushed = None
            self._restore(termios, termios.TCSADRAIN if self.plain else termios.TCSAFLUSH)

    def _restore(self, termios, when):
        """Put the saved termios back. ``when`` is TCSADRAIN to keep unread
        input (a failed __enter__) or TCSAFLUSH to drop it (__exit__)."""
        if self.saved:
            saved, self.saved = self.saved, None
            termios.tcsetattr(self.fd, when, saved)




if sys.platform == "win32":
    from .keyboard_win import RawMode, read_key, pump_input, input_pending   # noqa: F401
else:
    import select

    RawMode = _PosixRawMode

    def input_pending(fd=None):
        """True when the next read would return input at once; never
        blocks. Bytes already in the buffer count (a sequence still being
        completed included), else ``select`` with a zero timeout on ``fd``.
        False while no RawMode is entered."""
        if _raw_on[0] is None:
            return False
        if fd is None:
            fd = _raw_on[0]
        if _BUF:
            return True
        try:
            return bool(select.select([fd], [], [], 0)[0])
        except (OSError, ValueError, AttributeError):
            return False

    # Optional second fd ``_select`` watches: App.post() writes a byte to it
    # from a worker thread so a blocked pump_input returns at once (with
    # whatever is readable, or []). Set by TtyTransport.enter via set_wake_fd.
    _wake_fd = [None]

    def set_wake_fd(fd):
        """Register (or with None, forget) the wake pipe's read end."""
        _wake_fd[0] = fd

    def _drain_wake(fd):
        try:
            while os.read(fd, 64):
                pass
        except OSError:
            pass                              # EAGAIN: empty

    # Extra descriptors ``_select`` watches next to the input fd and the wake
    # pipe: ``App.add_reader`` registers them through
    # ``TtyTransport.set_readers``. One that is readable is recorded in
    # ``_ready_fds`` and makes the read return like the wake pipe does; the
    # App collects them with ``take_ready_fds`` and runs the callbacks on
    # the loop thread. Nothing is read from them here.
    _reader_fds = [()]
    _ready_fds = set()

    def set_reader_fds(fds):
        """Watch these descriptors (an iterable of ints) in every read from
        now on; an empty one stops watching. Readiness recorded for a
        descriptor no longer in the set is forgotten."""
        fds = tuple(fds)
        _reader_fds[0] = fds
        if _ready_fds:
            _ready_fds.intersection_update(fds)

    def take_ready_fds():
        """The watched descriptors found readable since the last call (a
        list, possibly empty); clears the record."""
        if not _ready_fds:
            return []
        out = sorted(_ready_fds)
        _ready_fds.clear()
        return out

    def _select(fd, timeout):
        wfd = _wake_fd[0]
        extra = _reader_fds[0]
        if wfd is None and not extra:
            return bool(select.select([fd], [], [], timeout)[0])
        rlist = [fd]
        if wfd is not None:
            rlist.append(wfd)
        if extra:
            rlist.extend(extra)
        r = select.select(rlist, [], [], timeout)[0]
        woken = False
        if wfd is not None and wfd in r:
            _drain_wake(wfd)
            woken = True
        if extra:
            for x in r:
                if x != fd and x != wfd and x in extra:
                    _ready_fds.add(x)
                    woken = True
        if woken and fd not in r:
            raise _Woken()
        return fd in r

    def _wait(fd, timeout):
        """True when an event can be decoded now: either the buffer already
        holds a complete one, or ``fd`` becomes readable within ``timeout``
        seconds. A buffer holding only the start of a sequence does not
        count — the rest has to arrive first."""
        if _BUF:
            ev, _n = _decode(_BUF)
            if ev is not _MORE and ev is not _MORE_STRING:
                return True
            if _lone_esc():
                # Bare ESC vs. the start of a sequence: give the next byte
                # ESC_TIMEOUT to show up. Either way there is an event to
                # decode afterwards (the sequence, or ESCAPE itself).
                grace = _esc_grace()
                timeout = grace if timeout is None else min(timeout, grace)
                # A wake (post, a reader fd) during this wait does not start
                # the grace period over: a busy reader would otherwise keep
                # a lone ESC from ever becoming the ESCAPE key.
                t0 = _esc_t0[0]
                now = time.monotonic()
                if t0 is not None:
                    left = grace - (now - t0)
                    if left <= 0:
                        _esc_t0[0] = None
                        _esc_expired[0] = True
                        return True
                    timeout = min(timeout, left)
                try:
                    if not _select(fd, timeout):
                        since = now if t0 is None else t0
                        if grace > ESC_TIMEOUT and now + timeout < since + grace:
                            # The answer of the terminal may be under way: a
                            # read with a shorter limit does not end the wait.
                            _esc_t0[0] = since
                            return False
                        _esc_t0[0] = None
                        _esc_expired[0] = True
                except _Woken:
                    if _esc_t0[0] is None:
                        _esc_t0[0] = now
                    raise
                return True
        return _select(fd, timeout)

    def _fill(fd, timeout):
        """One ``os.read`` of up to ``CHUNK`` bytes into the buffer, after
        waiting at most ``timeout`` seconds for ``fd`` to become readable
        (None = block). Returns True when bytes were added; False on timeout
        and on EOF / a dead tty, which it records in ``_eof``."""
        if timeout is not None and not _select(fd, timeout):
            return False
        try:
            chunk = os.read(fd, CHUNK)
        except OSError:
            chunk = b""
        if not chunk:
            _eof[0] = True
            return False
        _BUF.extend(chunk)
        _eof[0] = _eof[1] = False
        _esc_expired[0] = False
        _esc_t0[0] = None
        return True

    def _eof_event():
        """"EOF" the first time stdin's end is seen, None after that."""
        if _eof[0] and not _eof[1]:
            _eof[1] = True
            return "EOF"
        return None

    def _take_answer(fd):
        """While an answer is outstanding: take one, or the beginning of one,
        off the front of the buffer. True when it did, or read more; False
        when the front is input for the decoder."""
        cut, reported, last, began = _cut if _cut[0] else ("", 0, 0.0, 0.0)
        text = cut + _BUF[:ANSWER_MAX + 16].decode("latin-1")
        if text[0] != "\x1b":
            return False
        m = _ANSWER.match(text)
        if m:
            del _BUF[:m.end() - len(cut)]
            _cut[0] = ""
            _note_answer(m)
            return True
        now = time.monotonic()
        held = len(cut) > reported          # characters nobody has seen
        paused = held and (now - last > ANSWER_WAIT or now - began > ANSWER_HOLD)
        m = None if paused else _BROKEN.match(text)
        if m:
            del _BUF[:m.end() - len(cut)]
            _cut[0] = ""
            _start_sink(m.group())
            return True
        if _is_part(text, reported or paused):
            if _too_long(text):
                del _BUF[:len(text) - len(cut)]
                _cut[0] = ""
                _start_sink(text)
                return True
            if len(text) > 2 and len(text) - reported > 1:
                _BUF.clear()
                _cut[:] = [text, reported, now, began if held else now]
                return True
            if not cut:
                return False                # ESC, ESC [ or ESC _: the decoder waits
            if _select(fd, STRING_TIMEOUT) and _fill(fd, None):
                return True
        _cut[0] = ""
        if held and not reported and (paused or cut[1] == "_"):
            if cut[-1] == "\x1b":           # an answer that broke off: only an ESC
                _BUF[:0] = b"\x1b"          # at its end begins something new
        elif held:
            _BUF[:0] = cut[reported:].encode("latin-1")
        return False

    def _next_event(fd, block):
        """Decode one event from the buffer, reading from ``fd`` as needed.
        ``block`` (``read_key(timeout=None)``) waits forever for the first
        byte; otherwise an empty buffer / fd returns None at once. An
        incomplete tail waits ESC_TIMEOUT (STRING_TIMEOUT for a reply
        string) for the rest once: then a lone ESC is ESCAPE, an
        unterminated reply string is dropped, and any other partial
        sequence stays buffered for the next call.

        Input that reports nothing (a key release) does not end a blocking
        wait; the wait for what follows it watches the wake pipe and the
        reader fds, as ``_wait`` does."""
        skipped = False
        while True:
            if not _BUF:
                if block and skipped:
                    _select(fd, None)          # raises _Woken
                if not _fill(fd, None if block else 0):
                    return _eof_event()
            if _sink[0]:
                del _BUF[:_sunk(_BUF.decode("latin-1"))]
                skipped = True
                if not _BUF:
                    continue
            if _outstanding():
                noted = _noted[0]
                if _take_answer(fd):
                    if _noted[0] != noted:
                        return None            # whoever waits looks at the answer
                    skipped = True
                    continue
            ev, n = _decode(_BUF)
            if ev is _MORE or ev is _MORE_STRING:
                if _lone_esc():
                    # _wait's ESC_TIMEOUT grace (already spent when the
                    # flag is set), then: more bytes -> a sequence, none ->
                    # the ESCAPE key.
                    if not _esc_expired[0] and not _wait(fd, _esc_grace()):
                        return None
                    if not _esc_expired[0]:
                        if _fill(fd, None):
                            continue
                        _BUF.clear()
                        return _eof_event()
                    _esc_expired[0] = False
                    if _outstanding():         # the rest may be that of an answer
                        _cut[:] = ["\x1b", 1, 0.0, 0.0]
                    ev, n = "ESCAPE", 1
                else:
                    more = _wait(fd, STRING_TIMEOUT if ev is _MORE_STRING else ESC_TIMEOUT)
                    if more:
                        if _fill(fd, None):
                            continue
                        _BUF.clear()           # EOF: the tail can never complete
                        return _eof_event()
                    if ev is _MORE_STRING:
                        if _outstanding() and _BUF == b"\x1b_":
                            _cut[:] = ["\x1b_", 2, 0.0, 0.0]    # as behind an ESC
                        _BUF.clear()           # truncated reply: never a key
                    return None                # other partials keep waiting
            if _mod_events[0]:
                ev, again = _track_mods(ev)
                if again:
                    return ev                  # the focus report stays buffered
            del _BUF[:n]
            if ev is _SKIP:
                skipped = True
                continue
            return ev

    class _Woken(Exception):
        """The wake fd fired while nothing was readable on the input fd:
        the current read returns empty (see ``_select``)."""

    def read_key(fd=None, timeout=None):
        """One event: a key name, a character, a mouse tuple, "EOF" once
        when stdin is closed, or None when nothing complete arrives within
        ``timeout`` seconds (None = wait forever)."""
        if fd is None:
            fd = sys.stdin.fileno()
        _claim(fd)
        try:
            if timeout is not None and not _wait(fd, timeout):
                return None
            return _next_event(fd, timeout is None)
        except _Woken:
            return None

    def pump_input(fd=None, first_timeout=None):
        """Read a batch of events. Blocks up to ``first_timeout`` seconds for
        the first one (None = forever), then decodes everything already
        buffered or readable without blocking, up to ``PUMP_MAX`` events.
        Returns a list (empty on timeout) of the same key names / tuples
        ``read_key`` yields, with consecutive drag / hover-motion events
        coalesced to the last one. ``["EOF"]`` once when stdin is closed,
        ``[]`` from then on."""
        if fd is None:
            fd = sys.stdin.fileno()
        _claim(fd)
        events = []
        try:
            # Also without a timeout: the wait watches the wake pipe and the
            # reader fds, so post() / add_reader end a read that blocks
            # forever (App.tick_interval = None).
            if not _wait(fd, first_timeout):
                return events
            first = _next_event(fd, first_timeout is None)
            if first is None:
                return events
            events.append(first)
            reads = 1
            while reads < PUMP_MAX:
                ev = _next_event(fd, False)
                if ev is None:
                    break
                reads += 1
                _coalesce_append(events, ev)
        except _Woken:
            pass                              # App.post(): return what we have
        return events

"""
prompt.py — a line editor for command-line tools.

    from console_ui.prompt import prompt, confirm, choose

    name = prompt("Index: ", default="main", history="~/.myhist",
                  completer=["main", "_internal", "summary"])
    secret = prompt("Token: ", mask="*")
    if confirm("Run the search?", default=True):
        ...
    mode = choose("Output:", ["table", "json", "csv"])

``prompt()`` reads one line in the terminal the program already runs in: no
alternate screen, no full-screen ``App``. It switches the terminal to raw
input (``keyboard.RawMode(plain=True)``, which writes nothing), reads keys
with ``keyboard.read_key`` (POSIX and the Windows console alike) and draws
the line with ``\\r``, ``ESC [ K`` and relative cursor moves only, plus one
row under it for a validation message or the completion candidates. When
stdin is not a terminal (a pipe, a file) it reads a plain line instead, so
the same tool runs in scripts.

Keys are actions (``console_ui.actions``) in a keymap of their own; the
defaults (``PROMPT_ACTIONS``) follow readline::

    ENTER            prompt.accept       accept (multi-line: new line; Enter
                                         on an empty last line accepts)
    ALT_ENTER        prompt.submit       accept, also in multi-line mode
    LEFT / CTRL_B    prompt.left         RIGHT / CTRL_F    prompt.right
    CTRL_LEFT/ALT_b  prompt.word_left    CTRL_RIGHT/ALT_f  prompt.word_right
    HOME / CTRL_A    prompt.home         END / CTRL_E      prompt.end
    BACKSPACE        prompt.backspace    DELETE            prompt.delete
    CTRL_W/ALT_BACKSPACE prompt.delete_word
    CTRL_K           prompt.kill_end     CTRL_U            prompt.kill_start
    CTRL_Y           prompt.yank         (what CTRL_K / CTRL_U / CTRL_W cut)
    UP / CTRL_P      prompt.history_prev DOWN / CTRL_N     prompt.history_next
    CTRL_R           prompt.search       reverse search in the history
    TAB              prompt.complete     ESCAPE            prompt.dismiss
    CTRL_C           prompt.interrupt    raises KeyboardInterrupt
    CTRL_D           prompt.eof          on an empty line raises EOFError,
                                         else deletes forward (CTRL_Z too
                                         on Windows)

Rebinding: ``keys`` is a dict of overrides in the config-file shape
(``{"prompt.accept": "CTRL_J", "prompt.yank": null}``), the name of an
application whose config block's ``"keys"`` entry holds them
(``config.load(app=name)["keys"]``), or a ready ``actions.Keymap``. With
``keys=None`` the ``"prompt"`` block of the config file is read::

    {"apps": {"prompt": {"keys": {"prompt.search": "CTRL_S"}}}}

History: a list (updated in place) or a file path (one entry per line,
``\\`` and newlines escaped). Accepted lines are added at the end, an
earlier copy of the same line is removed, and at most ``History.MAX``
(1 000) entries are kept. UP / DOWN walk it (the line being typed comes
back after the newest entry); CTRL_R searches it backwards as you type
(CTRL_R again: the next older match; ENTER accepts the match; ESCAPE or
CTRL_G puts the line back; any other key keeps the match and edits it).

Completion: ``completer`` is a list of words or ``completer(text, caret)
-> [candidates]``; the candidates replace the word before the caret (from
the last space). TAB completes the longest common prefix; a second TAB in a
row lists the candidates on the row under the line.

Validation: ``validate(text)`` returns None (or True) when the line is
fine, else the message to show (False: a generic one). The message appears
under the line and ENTER is refused until the line changes.

Masking: ``mask="*"`` draws one mask character per character typed
(``mask=""`` draws nothing); the text itself is never written to ``out``,
and history, search and completion are off.

This module does not import ``console_ui.app`` (no UI is loaded).
"""
import os
import sys
import unicodedata

from . import actions as _actions
from . import keyboard

__all__ = ["prompt", "confirm", "choose", "Prompt", "History", "PROMPT_ACTIONS",
           "prompt_keymap"]

#: Message shown when ``validate`` returns False.
INVALID = "Invalid input"


# ---------------------------------------------------------------------------
# text measure
# ---------------------------------------------------------------------------
def _cw(ch):
    """Terminal cells one character takes (0 for a combining mark)."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _width(s):
    return sum(_cw(c) for c in s)


def _clip(s, cells):
    """The longest prefix of ``s`` that fits in ``cells`` cells."""
    w = 0
    for i, c in enumerate(s):
        w += _cw(c)
        if w > cells:
            return s[:i]
    return s


def _clean(text, multiline):
    """Typed or pasted text as the buffer takes it: CR / CRLF become a
    newline (a space on one line), a tab a space, other controls go."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    if not multiline:
        text = text.replace("\n", " ")
    return "".join(c for c in text if c == "\n" or (c.isprintable() or _cw(c) == 0))


def _term_size():
    from . import termsize
    ts = termsize.get_terminal_size((80, 24))
    return ts.columns, ts.lines


# ---------------------------------------------------------------------------
# drawing: rows under the cursor, relative moves only
# ---------------------------------------------------------------------------
class _Painter:
    """Redraws a block of rows that starts on the row the cursor was on
    when the first frame was drawn. Each frame goes back to the block's
    first row (``ESC [ n A``, ``\\r``), writes every row followed by
    ``ESC [ K``, clears rows left over from a taller frame, and parks the
    cursor (``ESC [ n A``, ``\\r``, ``ESC [ n C``). A ``\\r\\n`` past the
    screen's last row scrolls the terminal, which moves the block with it,
    so relative moves stay right."""

    def __init__(self):
        self.cur = 0        # row of the cursor inside the block
        self.drawn = 0      # rows the last frame had

    def frame(self, rows, crow, ccol):
        out = []
        if self.cur:
            out.append("\x1b[%dA" % self.cur)
        out.append("\r")
        for i, row in enumerate(rows):
            if i:
                out.append("\r\n")
            out.append(row)
            out.append("\x1b[K")
        last = len(rows) - 1
        for _ in range(self.drawn - len(rows)):
            out.append("\r\n\x1b[K")
            last += 1
        up = last - crow
        if up > 0:
            out.append("\x1b[%dA" % up)
        out.append("\r")
        if ccol > 0:
            out.append("\x1b[%dC" % ccol)
        self.cur, self.drawn = crow, len(rows)
        return "".join(out)

    def leave(self, rows):
        """The final frame (``rows``, cursor at the end of the last one) and
        the line feed to the line after the block."""
        last = len(rows) - 1
        s = self.frame(rows, last, _width(rows[-1]) if rows else 0)
        # rows a taller earlier frame left are cleared; step past the block
        return s + "\r\n"


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------
class History:
    """The entries ``prompt`` walks with UP / DOWN and searches with CTRL_R.

    ``source``: a list (used and updated in place), a file path (read now,
    rewritten on each ``add``; a missing file is an empty history) or None.
    ``add`` drops empty entries, moves an entry already present to the end
    instead of repeating it, and keeps the newest ``MAX``."""

    MAX = 1000

    def __init__(self, source=None, max_entries=None):
        self.max = int(max_entries or self.MAX)
        self.path = None
        if source is None:
            self.items = []
        elif isinstance(source, list):
            self.items = source
        else:
            self.path = os.path.expanduser(os.fspath(source))
            self.items = self._load(self.path)
        self._trim()

    @staticmethod
    def _escape(s):
        return s.replace("\\", "\\\\").replace("\n", "\\n")

    @staticmethod
    def _unescape(s):
        out, i = [], 0
        while i < len(s):
            c = s[i]
            if c == "\\" and i + 1 < len(s):
                n = s[i + 1]
                out.append("\n" if n == "n" else n)
                i += 2
                continue
            out.append(c)
            i += 1
        return "".join(out)

    def _load(self, path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = [self._unescape(ln.rstrip("\r\n")) for ln in f]
        except OSError:
            return []
        out = []
        for ln in lines:
            if not ln:
                continue
            if ln in out:
                out.remove(ln)
            out.append(ln)
        return out

    def _trim(self):
        extra = len(self.items) - self.max
        if extra > 0:
            del self.items[:extra]

    def add(self, entry):
        if not entry:
            return
        try:
            self.items.remove(entry)
        except ValueError:
            pass
        self.items.append(entry)
        self._trim()
        if self.path:
            self.save()

    def save(self):
        """Write the file (an error is ignored: history is a convenience)."""
        if not self.path:
            return
        try:
            d = os.path.dirname(self.path)
            if d and not os.path.isdir(d):
                os.makedirs(d)
            with open(self.path, "w", encoding="utf-8", newline="\n") as f:
                for e in self.items:
                    f.write(self._escape(e) + "\n")
        except OSError:
            pass

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        return self.items[i]


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------
def _a_accept(ed, _app):
    return ed.accept(submit=False)


def _a_submit(ed, _app):
    return ed.accept(submit=True)


def _a_left(ed, _app):
    if ed.caret > 0:
        ed.caret -= 1


def _a_right(ed, _app):
    if ed.caret < len(ed.text):
        ed.caret += 1


def _word_left(text, i):
    while i > 0 and not text[i - 1].isalnum():
        i -= 1
    while i > 0 and text[i - 1].isalnum():
        i -= 1
    return i


def _word_right(text, i):
    n = len(text)
    while i < n and not text[i].isalnum():
        i += 1
    while i < n and text[i].isalnum():
        i += 1
    return i


def _a_word_left(ed, _app):
    ed.caret = _word_left(ed.text, ed.caret)


def _a_word_right(ed, _app):
    ed.caret = _word_right(ed.text, ed.caret)


def _line_bounds(text, caret):
    start = text.rfind("\n", 0, caret) + 1
    end = text.find("\n", caret)
    return start, (len(text) if end == -1 else end)


def _a_home(ed, _app):
    ed.caret = _line_bounds(ed.text, ed.caret)[0]


def _a_end(ed, _app):
    ed.caret = _line_bounds(ed.text, ed.caret)[1]


def _a_backspace(ed, _app):
    if ed.caret > 0:
        ed.set_text(ed.text[:ed.caret - 1] + ed.text[ed.caret:], ed.caret - 1)


def _a_delete(ed, _app):
    if ed.caret < len(ed.text):
        ed.set_text(ed.text[:ed.caret] + ed.text[ed.caret + 1:], ed.caret)


def _a_delete_word(ed, _app):
    i = ed.caret
    while i > 0 and ed.text[i - 1] == " ":
        i -= 1
    while i > 0 and ed.text[i - 1] not in " \n":
        i -= 1
    if i < ed.caret:
        ed.cut = ed.text[i:ed.caret]
        ed.set_text(ed.text[:i] + ed.text[ed.caret:], i)


def _a_kill_end(ed, _app):
    end = _line_bounds(ed.text, ed.caret)[1]
    if end > ed.caret:
        ed.cut = ed.text[ed.caret:end]
        ed.set_text(ed.text[:ed.caret] + ed.text[end:], ed.caret)


def _a_kill_start(ed, _app):
    start = _line_bounds(ed.text, ed.caret)[0]
    if start < ed.caret:
        ed.cut = ed.text[start:ed.caret]
        ed.set_text(ed.text[:start] + ed.text[ed.caret:], start)


def _a_yank(ed, _app):
    if ed.cut:
        ed.insert(ed.cut)


def _a_history_prev(ed, _app):
    if ed.multiline and "\n" in ed.text[:ed.caret]:
        _line_move(ed, -1)
        return
    ed.history_step(-1)


def _a_history_next(ed, _app):
    if ed.multiline and "\n" in ed.text[ed.caret:]:
        _line_move(ed, 1)
        return
    ed.history_step(1)


def _line_move(ed, d):
    """Multi-line: the caret to the same column of the line above / below."""
    text = ed.text
    start, end = _line_bounds(text, ed.caret)
    col = _width(text[start:ed.caret])
    if d < 0:
        pend = start - 1
        pstart = text.rfind("\n", 0, pend) + 1
    else:
        pstart = end + 1
        e = text.find("\n", pstart)
        pend = len(text) if e == -1 else e
    line = text[pstart:pend]
    ed.caret = pstart + len(_clip(line, col))


def _a_search(ed, _app):
    return ed.search_start()


def _a_complete(ed, _app):
    return ed.complete()


def _a_dismiss(ed, _app):
    if ed.candidates is None and ed.error is None:
        return False
    ed.candidates = ed.error = None


def _a_interrupt(ed, _app):
    raise KeyboardInterrupt


def _a_eof(ed, _app):
    if not ed.text:
        raise EOFError
    _a_delete(ed, _app)


#: ``(id, default keys, label, handler)`` of every prompt action.
PROMPT_ACTIONS = (
    ("prompt.accept", ("ENTER",), "Accept the line", _a_accept),
    ("prompt.submit", ("ALT_ENTER",), "Accept (also in multi-line mode)", _a_submit),
    ("prompt.left", ("LEFT", "CTRL_B"), "Character left", _a_left),
    ("prompt.right", ("RIGHT", "CTRL_F"), "Character right", _a_right),
    ("prompt.word_left", ("CTRL_LEFT", "ALT_b"), "Word left", _a_word_left),
    ("prompt.word_right", ("CTRL_RIGHT", "ALT_f"), "Word right", _a_word_right),
    ("prompt.home", ("HOME", "CTRL_A"), "Start of line", _a_home),
    ("prompt.end", ("END", "CTRL_E"), "End of line", _a_end),
    ("prompt.backspace", ("BACKSPACE",), "Delete left", _a_backspace),
    ("prompt.delete", ("DELETE",), "Delete right", _a_delete),
    ("prompt.delete_word", ("CTRL_W", "ALT_BACKSPACE"), "Delete word left", _a_delete_word),
    ("prompt.kill_end", ("CTRL_K",), "Cut to end of line", _a_kill_end),
    ("prompt.kill_start", ("CTRL_U",), "Cut to start of line", _a_kill_start),
    ("prompt.yank", ("CTRL_Y",), "Paste the last cut", _a_yank),
    ("prompt.history_prev", ("UP", "CTRL_P"), "Previous history entry", _a_history_prev),
    ("prompt.history_next", ("DOWN", "CTRL_N"), "Next history entry", _a_history_next),
    ("prompt.search", ("CTRL_R",), "Search the history", _a_search),
    ("prompt.complete", ("TAB",), "Complete", _a_complete),
    ("prompt.dismiss", ("ESCAPE",), "Hide the message or the candidates", _a_dismiss),
    ("prompt.interrupt", ("CTRL_C",), "Interrupt", _a_interrupt),
    ("prompt.eof", ("CTRL_D", "CTRL_Z") if sys.platform == "win32" else ("CTRL_D",),
     "End of input (empty line)", _a_eof),
)

# Keys the decoder spells with a raw control character after ALT_ (ESC
# followed by CR / DEL / BS): the names the keymap uses.
_ALT_NAMES = {"ALT_\r": "ALT_ENTER", "ALT_\n": "ALT_ENTER", "ALT_\x7f": "ALT_BACKSPACE",
              "ALT_\x08": "ALT_BACKSPACE"}


def _registry():
    reg = _actions.ActionRegistry()
    for aid, keys, label, fn in PROMPT_ACTIONS:
        reg.add(_actions.Action(aid, fn, keys=keys, label=label, scope="global",
                                group="prompt", help=label))
    return reg


def prompt_keymap(keys=None):
    """The keymap ``prompt`` uses: ``PROMPT_ACTIONS`` with the overrides
    ``keys`` names (see the module text). Only ``prompt.*`` entries of a
    config block are taken."""
    if isinstance(keys, _actions.Keymap):
        reg = keys.registry
        for aid, dkeys, label, fn in PROMPT_ACTIONS:
            if reg.get(aid) is None:
                reg.add(_actions.Action(aid, fn, keys=dkeys, label=label, scope="global",
                                        group="prompt", help=label))
        return keys
    km = _actions.Keymap(_registry())
    over = None
    if keys is None or isinstance(keys, str):
        from . import config
        block = config.load(app=keys or "prompt")
        over = block.get("keys") if isinstance(block, dict) else None
    elif isinstance(keys, dict):
        over = keys
    else:
        raise TypeError("keys: a dict, an app name or a Keymap, not %r" % (keys,))
    if isinstance(over, dict):
        km.load_overrides({k: v for k, v in over.items()
                           if isinstance(k, str) and k.rsplit(":", 1)[-1].startswith("prompt.")})
    return km


def _norm(key):
    return _ALT_NAMES.get(key, key)


# ---------------------------------------------------------------------------
# the editor
# ---------------------------------------------------------------------------
class Prompt:
    """The state and drawing of one ``prompt`` call; ``prompt()`` is
    ``Prompt(...).run()``. ``feed(key)`` handles one key (raising
    ``KeyboardInterrupt`` / ``EOFError``), ``render()`` returns the bytes
    that bring the terminal up to date, ``done`` / ``result`` tell when and
    what was accepted. ``width``: the terminal width (None: asked at each
    draw)."""

    def __init__(self, message="", default="", history=None, completer=None, validate=None,
                 mask=None, multiline=False, out=None, keys=None, width=None):
        head, _sep, last = str(message).rpartition("\n")
        self.head = head + "\n" if _sep else ""
        self.message = last
        self.multiline = bool(multiline)
        self.mask = None if mask is None else str(mask)[:1]
        self.text = _clean(str(default or ""), self.multiline)
        self.caret = len(self.text)
        self.completer = completer if self.mask is None else None
        self.validate = validate
        self.history = None
        if self.mask is None and history is not None:
            self.history = history if isinstance(history, History) else History(history)
        self.out = out
        self.keymap = prompt_keymap(keys)
        self.width = width
        self.done = False
        self.result = None
        self.error = None           # validation message under the line
        self.candidates = None      # completion candidates under the line
        self.cut = ""               # what CTRL_K / CTRL_U / CTRL_W took
        self._tabs = 0              # TABs in a row
        self._hidx = None           # history index being shown, None = own line
        self._draft = ""            # the own line while walking the history
        self._search = None         # [query, index or None, text, caret]
        self._pending = ()          # chord prefix
        self._hscroll = 0           # first char shown of the caret's line
        self._paint = _Painter()

    # -- editing primitives
    def set_text(self, text, caret=None):
        self.text = text
        self.caret = len(text) if caret is None else max(0, min(caret, len(text)))

    def insert(self, s):
        s = _clean(s, self.multiline)
        if s:
            self.set_text(self.text[:self.caret] + s + self.text[self.caret:],
                          self.caret + len(s))

    def accept(self, submit=False):
        text = self.text
        if self.multiline and not submit:
            if text.endswith("\n") and self.caret == len(text) or not text:
                text = text[:-1] if text.endswith("\n") else text
            else:
                self.insert("\n")
                return
        err = self._check(text)
        if err:
            self.error = err
            return
        self.text, self.caret = text, len(text)
        self.done = True
        self.result = text

    def _check(self, text):
        if self.validate is None:
            return None
        got = self.validate(text)
        if got is None or got is True:
            return None
        if got is False:
            return INVALID
        return str(got) or None

    # -- history
    def history_step(self, d):
        h = self.history
        if h is None or not len(h):
            return False
        if self._hidx is None:
            if d > 0:
                return False
            self._draft = self.text
            idx = len(h) - 1
        else:
            idx = self._hidx + d
            if idx < 0:
                return
            if idx >= len(h):
                self._hidx = None
                self.set_text(self._draft)
                return
        self._hidx = idx
        self.set_text(h[idx])

    def search_start(self):
        if self.history is None:
            return False
        if self._search is None:
            self._search = ["", None, self.text, self.caret]
        else:
            self._search_next(older=True)

    def _search_find(self, query, before):
        """Index of the newest history entry before ``before`` holding
        ``query``, or None."""
        h = self.history
        i = len(h) - 1 if before is None else before - 1
        while i >= 0:
            if query in h[i]:
                return i
            i -= 1
        return None

    def _search_show(self):
        q, idx, text, caret = self._search
        if idx is None:
            return
        entry = self.history[idx]
        self.text = entry
        self.caret = max(0, entry.find(q)) if q else len(entry)

    def _search_next(self, older):
        q, idx = self._search[0], self._search[1]
        if not q:
            return
        found = self._search_find(q, idx if older else None)
        if found is not None:
            self._search[1] = found
            self._search_show()

    def _search_end(self, keep):
        s, self._search = self._search, None
        if not keep:
            self.set_text(s[2], s[3])
        elif s[1] is not None:
            self._hidx = None

    def _search_key(self, key):
        """A key while searching; True when it was used up here."""
        ids = self.keymap.ids_for("global", key) if isinstance(key, str) else ()
        if "prompt.search" in ids:
            self._search_next(older=True)
            return True
        if key in ("ESCAPE", "CTRL_G"):
            self._search_end(keep=False)
            return True
        if "prompt.backspace" in ids:
            q = self._search[0][:-1]
            self._search[0] = q
            self._search[1] = None
            if q:
                self._search[1] = self._search_find(q, None)
            if self._search[1] is None:
                self.set_text(self._search[2], self._search[3])
            else:
                self._search_show()
            return True
        if isinstance(key, str) and len(key) == 1 and key.isprintable() and not ids:
            q = self._search[0] + key
            self._search[0] = q
            start = self._search[1]
            # the current match still holds the longer query: stay on it
            if start is not None and q in self.history[start]:
                found = start
            else:
                found = self._search_find(q, start)
            if found is not None:
                self._search[1] = found
                self._search_show()
            return True
        if "prompt.interrupt" in ids:
            return False
        self._search_end(keep=True)
        return False

    # -- completion
    def _word_start(self):
        i = self.caret
        while i > 0 and self.text[i - 1] not in " \n":
            i -= 1
        return i

    def complete(self):
        comp = self.completer
        if comp is None:
            return False
        start = self._word_start()
        word = self.text[start:self.caret]
        if callable(comp):
            cands = list(comp(self.text, self.caret) or ())
        else:
            cands = [w for w in comp if str(w).startswith(word)]
        cands = [str(c) for c in dict.fromkeys(cands)]
        if not cands:
            self._tabs = 0
            return
        if len(cands) == 1:
            self._replace_word(start, cands[0])
            self._tabs = 0
            return
        prefix = os.path.commonprefix(cands)
        if len(prefix) > len(word) and prefix.startswith(word):
            self._replace_word(start, prefix)
            self._tabs = 1
            return
        if self._tabs >= 1:
            self.candidates = cands
        self._tabs += 1

    def _replace_word(self, start, new):
        self.set_text(self.text[:start] + new + self.text[self.caret:], start + len(new))

    # -- keys
    def feed(self, key):
        """Handle one key (a key name or character from ``read_key``, a
        ``("PASTE", text)`` tuple; mouse and resize events only redraw)."""
        if key is None:
            return
        if isinstance(key, tuple):
            if key and key[0] == "PASTE" and len(key) > 1:
                self._edited()
                self.insert(key[1])
            return
        if key == "EOF":
            raise EOFError
        key = _norm(key)
        if self._search is not None and self._search_key(key):
            return
        seq = " ".join(self._pending + (key,))
        entries = self.keymap.table("global").get(seq, ())
        acts = [a for a in entries if a.id is not None]
        is_prefix = len(acts) < len(entries)
        before = (self.text, self._tabs)
        for a in acts:
            if a.id != "prompt.complete":
                self._tabs = 0
                self.candidates = None
            if a.id not in ("prompt.accept", "prompt.submit", "prompt.complete",
                            "prompt.dismiss"):
                self.error = None
            if a.run(self, None):
                self._pending = ()
                if self.text != before[0] and a.id not in ("prompt.history_prev",
                                                         "prompt.history_next"):
                    self.error = None
                return
        if is_prefix and len(self._pending) + 1 < _actions.MAX_CHORD:
            self._pending = self._pending + (key,)
            return
        had_pending, self._pending = bool(self._pending), ()
        if had_pending:
            return
        if len(key) == 1 and (key.isprintable() or _cw(key) == 0):
            self._edited()
            self.insert(key)

    def _edited(self):
        self._tabs = 0
        self.candidates = None
        self.error = None

    # -- drawing
    def _cols(self):
        if self.width:
            return int(self.width)
        return _term_size()[0]

    def _shown(self, text):
        if self.mask is None:
            return text
        return "".join("\n" if c == "\n" else self.mask for c in text)

    def _rows(self, final=False):
        """``(rows, caret_row, caret_col)`` for the current state."""
        cols = max(2, self._cols())
        avail_all = cols - 1          # never the last column: no pending wrap
        prefix0 = self.message
        if self._search is not None and not final:
            q = self._search[0]
            failed = q and self._search[1] is None
            prefix0 = "(%ssearch)'%s': " % ("failed " if failed else "", q)
        cont = " " * min(_width(prefix0), avail_all // 2)
        shown = self._shown(self.text)
        lines = shown.split("\n")
        # caret position in the shown text: same index (one mask char each)
        before = shown[:self.caret]
        crow = before.count("\n")
        ccol_chars = len(before) - (before.rfind("\n") + 1)
        rows = []
        caret_col = 0
        for i, line in enumerate(lines):
            prefix = prefix0 if i == 0 else cont
            prefix = _clip(prefix, avail_all - 1)
            avail = avail_all - _width(prefix)
            if i == crow and not final:
                hs = min(self._hscroll, ccol_chars)
                # keep the caret inside the visible part
                while hs < ccol_chars and _width(line[hs:ccol_chars]) > avail - 1:
                    hs += 1
                if hs > 0 and _width(line[hs:]) < avail - 1:
                    # room on the right: show more of the start again
                    while hs > 0 and _width(line[hs - 1:]) <= avail - 1:
                        hs -= 1
                    hs = min(hs, ccol_chars)
                self._hscroll = hs
                body = _clip(line[hs:], avail)
                caret_col = _width(prefix) + _width(line[hs:ccol_chars])
            else:
                body = _clip(line, avail)
            rows.append(prefix + body)
        if not final:
            extra = None
            if self.error:
                extra = self.error
            elif self.candidates:
                extra = "  ".join(self.candidates)
                if _width(extra) > avail_all:
                    shown_c, used = [], 0
                    for k, c in enumerate(self.candidates):
                        more = " +%d" % (len(self.candidates) - k)
                        w = _width(c) + (2 if shown_c else 0)
                        if used + w + len(more) + 1 > avail_all:
                            extra = "  ".join(shown_c) + more
                            break
                        shown_c.append(c)
                        used += w
            if extra is not None:
                rows.append(_clip(extra.replace("\n", " "), avail_all))
        return rows, crow, caret_col

    def start(self):
        """The bytes before the first frame: the message's leading lines."""
        return self.head.replace("\n", "\r\n")

    def render(self):
        rows, crow, ccol = self._rows()
        return self._paint.frame(rows, crow, ccol)

    def finish(self):
        """The last frame (no message row, no candidates) and the line
        feed that leaves the cursor on the line after the prompt."""
        rows, _crow, _ccol = self._rows(final=True)
        return self._paint.leave(rows)

    # -- running
    def run(self, read_key=None, raw=None):
        """Read keys until a line is accepted; returns it. ``read_key``
        (default ``keyboard.read_key``) and ``raw`` (default
        ``keyboard.RawMode(plain=True)``) are for tests and embeddings."""
        out = self.out if self.out is not None else sys.stdout
        if read_key is None:
            read_key = keyboard.read_key
        if raw is None:
            raw = keyboard.RawMode(plain=True)

        def write(s):
            if s:
                out.write(s)
                out.flush()

        with raw:
            write(self.start() + self.render())
            try:
                while not self.done:
                    self.feed(read_key())
                    if not self.done:
                        write(self.render())
            except (KeyboardInterrupt, EOFError):
                write(self.finish())
                raise
            write(self.finish())
        if self.history is not None:
            self.history.add(self.result)
        return self.result


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------
def _is_tty():
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def _line_input(text, out):
    """Pipe fallback: write ``text`` and read one line from stdin."""
    out.write(text)
    out.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\r\n")


def prompt(message="", default="", history=None, completer=None, validate=None,
           mask=None, multiline=False, out=None, keys=None):
    """Read one line; see the module text. Raises ``KeyboardInterrupt`` on
    Ctrl+C and ``EOFError`` on Ctrl+D (Ctrl+Z on Windows) with an empty
    line, or at the end of piped input."""
    if not _is_tty():
        o = out if out is not None else sys.stdout
        while True:
            line = _line_input(str(message), o)
            if not line and default:
                line = str(default)
            ed = Prompt(validate=validate, keys={} if keys is None else keys)
            err = ed._check(line)
            if not err:
                break
            o.write(err + "\n")
        if history is not None and mask is None:
            (history if isinstance(history, History) else History(history)).add(line)
        return line
    ed = Prompt(message, default, history, completer, validate, mask, multiline, out, keys)
    return ed.run()


class _Choice:
    """State of ``choose`` / ``confirm`` drawn with the same painter."""

    def __init__(self, keys):
        self.keymap = prompt_keymap(keys)
        self.paint = _Painter()

    def ids(self, key):
        if not isinstance(key, str):
            return ()
        return self.keymap.ids_for("global", _norm(key))


def _read_loop(state, read_key, raw, out, step, first, finish):
    """Shared loop: ``step(key) -> (frame or None, result, done)``."""
    if read_key is None:
        read_key = keyboard.read_key
    if raw is None:
        raw = keyboard.RawMode(plain=True)
    with raw:
        out.write(first)
        out.flush()
        try:
            while True:
                key = read_key()
                if key == "EOF":
                    raise EOFError
                ids = state.ids(key)
                if "prompt.interrupt" in ids:
                    raise KeyboardInterrupt
                frame, result, done = step(key, ids)
                if done:
                    out.write(finish(result))
                    out.flush()
                    return result
                if frame:
                    out.write(frame)
                    out.flush()
        except (KeyboardInterrupt, EOFError):
            out.write(finish(None))
            out.flush()
            raise


def confirm(message, default=False, out=None, keys=None, read_key=None, raw=None):
    """Ask a yes / no question: ``y`` / ``n`` answer at once, ENTER takes
    ``default``. Returns a bool; Ctrl+C / Ctrl+D as ``prompt``."""
    o = out if out is not None else sys.stdout
    hint = " [Y/n] " if default else " [y/N] "
    text = str(message) + hint
    if read_key is None and raw is None and not _is_tty():
        while True:
            ans = _line_input(text, o).strip().lower()
            if not ans:
                return bool(default)
            if ans in ("y", "yes"):
                return True
            if ans in ("n", "no"):
                return False
    state = _Choice(keys)
    eof_ids = ("prompt.eof",)

    def step(key, ids):
        if isinstance(key, str) and key.lower() in ("y", "n"):
            return None, key.lower() == "y", True
        if "prompt.accept" in ids:
            return None, bool(default), True
        if any(i in ids for i in eof_ids):
            raise EOFError
        return None, None, False

    def finish(result):
        ans = "" if result is None else ("yes" if result else "no")
        return state.paint.leave([_clip(text + ans, max(1, _term_size()[0] - 1))])

    first = state.paint.frame([text], 0, _width(text))
    return _read_loop(state, read_key, raw, o, step, first, finish)


def choose(message, options, default=0, out=None, keys=None, read_key=None, raw=None):
    """Pick one of ``options`` (strings, or ``(label, value)`` pairs) with
    UP / DOWN (the ``prompt.history_*`` keys), a digit 1-9, and ENTER.
    Returns the option (its value for a pair). The list is drawn under
    ``message`` and folded into one line ``message label`` when done."""
    items = []
    for opt in options:
        if isinstance(opt, tuple) and len(opt) == 2:
            items.append((str(opt[0]), opt[1]))
        else:
            items.append((str(opt), opt))
    if not items:
        raise ValueError("choose: no options")
    o = out if out is not None else sys.stdout
    sel = [max(0, min(int(default or 0), len(items) - 1))]
    if read_key is None and raw is None and not _is_tty():
        lines = [str(message)] + ["  %d) %s" % (i + 1, lab) for i, (lab, _v) in enumerate(items)]
        o.write("\n".join(lines) + "\n")
        while True:
            ans = _line_input("Choice [%d]: " % (sel[0] + 1), o).strip()
            if not ans:
                return items[sel[0]][1]
            if ans.isdigit() and 1 <= int(ans) <= len(items):
                return items[int(ans) - 1][1]
    state = _Choice(keys)

    def rows():
        cols, lines = _term_size()
        avail = max(1, cols - 1)
        room = max(1, lines - 2)
        top = 0
        if len(items) > room:
            top = max(0, min(sel[0] - room // 2, len(items) - room))
        out_rows = [_clip(str(message), avail)]
        for i in range(top, min(len(items), top + room)):
            mark = "> " if i == sel[0] else "  "
            out_rows.append(_clip(mark + items[i][0], avail))
        return out_rows, 1 + sel[0] - top

    def frame():
        r, crow = rows()
        return state.paint.frame(r, crow, 0)

    def step(key, ids):
        n = len(items)
        if "prompt.accept" in ids or "prompt.submit" in ids:
            return None, sel[0], True
        if "prompt.eof" in ids:
            raise EOFError
        if "prompt.history_prev" in ids:
            sel[0] = (sel[0] - 1) % n
        elif "prompt.history_next" in ids:
            sel[0] = (sel[0] + 1) % n
        elif "prompt.home" in ids:
            sel[0] = 0
        elif "prompt.end" in ids:
            sel[0] = n - 1
        elif isinstance(key, str) and len(key) == 1 and key.isdigit() and 1 <= int(key) <= n:
            sel[0] = int(key) - 1
            return None, sel[0], True
        else:
            return None, None, False
        return frame(), None, False

    def finish(result):
        cols = _term_size()[0]
        label = "" if result is None else items[result][0]
        return state.paint.leave([_clip(str(message) + " " + label, max(1, cols - 1))])

    got = _read_loop(state, read_key, raw, o, step, frame(), finish)
    return items[got][1]

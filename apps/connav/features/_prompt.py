"""Does the shell wait for a line? What its output tells about that.

The prompt of a shell of ConNAV ends with a mark that nobody sees
(``core.shells``). It has a word that only this shell was given, and the
folder the shell is in. ``Prompt`` counts these marks and the lines that went into
the shell since it was last known to wait, whoever sent them. Every line needs
a mark of its own: with two lines typed ahead, the mark between them says
nothing, because the second one may be a ``read`` that takes the next line. A
line that a program took as its input brings no mark. The count is too high
then, nothing is known any more, and ConNAV asks the user.

One case is worth more work, because it is a common one: a line of ConNAV's
own starts a program, and the user answers it in the terminal. An Enter in that
time is one that the program may have taken (``extra``). When one mark came for
the line and fewer than all of them for the others, more has to be seen:

* sh: the terminal belongs to the shell and is in the mode of its line editor,
  which it leaves for every command, no more lines were written after the mark
  than by the prompt itself, and nothing came for a second;
* cmd: it writes a line that it reads behind its prompt, so nothing visible
  may stand there, and nothing came for a second.

cmd needs more care in every case. It writes the prompt also before each
command of a ``for``, and the command after it. So

* the last thing it wrote must be the mark, everything it wrote was read, and
  that stays so for some time. The time counts between two looks at the output
  and not on a clock alone: a ConNAV that was held up looks twice, too;
* ConNAV's own line ends with a ``title`` that has a new word (``shells``).
  The terminal reports it, and it comes after the whole line, the ``for``
  included. The mark after it needs no waiting;
* a program can read the word from ``PROMPT`` in its environment and write a
  mark itself. In a shell window (``alone``) nothing is taken for the prompt
  while the shell is not the only program in its job;
* a line of the user has no such end. The line is read from the screen, or,
  when the screen was cleared meanwhile, taken from the keys if they were
  plain characters. After a ``for``, one that is not known, and more marks than
  lines (a batch file that shows its commands) nothing is known until a line of
  ConNAV's own came to its end.

Another size of the terminal says nothing about the shell, and is no reason to
think better of it than before. But Windows writes the whole screen again then,
which looks like a program that writes. That is left out of what the shell wrote
in one case only: the shell never got a line, what came has the form of such a
screen and as many rows as the new size, and the cursor is behind the
prompt again, as it was. A shell that is known to wait does so with every size.
"""
import re
import time

from console_ui.screen import display_width
from console_ui.vt import MAX_COLS

__all__ = ["Prompt", "QUIET", "SETTLE", "SLOW"]

#: Seconds without output after which ConNAV says that it cannot tell.
QUIET = 1.0
#: Seconds a mark must be the last thing cmd wrote: the first prompt, and the
#: one after a line of the user.
SETTLE, SLOW = 0.15, 0.5

#: What a terminal does not show: the sequences, also one that is not complete
#: yet, and the other control characters.
_UNSEEN = re.compile("\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\|\x1b?\\Z)|\x1b\\[[0-?]*[ -/]*(?:[@-~]|\\Z)|"
                     "\x1b[ -/]*(?:[0-~]|\\Z)|[\x00-\x09\x0b-\x1f\x7f]")
_END = "(?:\x07|\x1b\\\\)"
#: The screen as Windows writes it after another size: from its first cell on,
#: line by line, and then the cursor, which is placed unless it is there
#: already. Group 1: the lines. One that is too long goes on in the next row.
_AGAIN = re.compile("\x1b\\[\\?25l(?:\x1b\\[8;[0-9]+;[0-9]+t)?\x1b\\[H"
                    "((?:[^\x00-\x09\x0b\x0c\x0e-\x1f\x7f]|\x1b\\[[0-9;:]*[mK])*)"
                    "(?:\x1b\\[[0-9]+;[0-9]+H(?:\x1b\\[\\?25h)?|\x1b\\[\\?25h)")


def _fills(lines, cols, rows):
    """Are ``lines``, latin-1 for bytes, as many as a screen of that size has?"""
    said = _UNSEEN.sub("", lines).encode("latin-1").decode("utf-8", "replace")
    return rows == sum(max(1, -(-display_width(line) // max(1, cols)))
                       for line in said.split("\n"))


class Prompt:
    """``feed`` gets every piece of output and hands it to the emulator.
    Marks without ``token`` are texts like any other. ``cmd``: the
    ``shells.CmdShell``, None for a shell of the sh family. ``vt``: the
    emulator, whose screen has the lines cmd reads. ``alone()``: is it sure
    that nothing but cmd runs there? While it is not, nothing waits."""

    def __init__(self, token, cmd=None, vt=None, alone=None):
        self.cmd, self.vt, self._alone = cmd, vt, alone
        # the folder is in the mark itself: one that anything else reports
        # is never taken for that of the shell
        self._mark = "\x1b\\]133;[AB];%s(?:;([^\x07\x1b]*))?%s" % (token, _END)
        self._await(None)
        self.said = None                # the folder in the last mark
        self.count = 0                  # marks so far
        self.mute = False               # none came for too long
        self.last = time.monotonic()    # when something came
        self.used = False               # a line was sent
        self._pieces = 0                # of output, so far
        self._text = ""                 # since the last mark, or a piece of one
        self._feeds = 0                 # line feeds since the last mark
        self._usual = None              # as many as the prompt itself has
        self._from = None               # where a line begins that cmd will read
        self._shown = None              # the prompt as it stood there (``_above``)
        self._typing = ""               # a line that was begun; None: not known
        self._taken = False             # it is taken away with an interrupt
        self._seen = (None, 0.0)        # (pieces, when): the first look at them
        self._known()
        self._lines = 1                 # the first prompt

    def _await(self, own):
        """Look for the marks, and for the title ``own``."""
        self._own = own                 # the word at the end of ConNAV's line
        said = self._mark if own is None else \
            "%s|\x1b\\][02];%s%s" % (self._mark, re.escape(own), _END)
        self._find, self._line = re.compile(said), re.compile(said + "|\n")

    def _known(self):
        """The shell waits: nothing that was sent before counts any more."""
        self._base, self._place = self.count, self.said
        self._lines = self._extra = 0
        self._mine = False              # the last line is one of ConNAV's own
        self._lost = False              # the marks cannot tell any more
        self._loose = False             # an interrupt went to a program
        self._proven = False            # the mark that comes needs no time
        self._sure = False              # it waits, whatever is written now
        self._sizes = []                # those whose screen may still come
        self._again = False             # it came: is the prompt still the last thing there?
        self._plain = True              # all lines are known, and have no ``for``

    # ---- what the shell writes -------------------------------------------------
    def feed(self, data, show):
        """``data`` (bytes or text) came from the shell. ``show(piece)``
        gives it to the emulator, in pieces that end where the screen is
        looked at."""
        self.last = time.monotonic()
        self._pieces += 1
        if isinstance(data, str):
            data = data.encode("utf-8", "surrogateescape")
        text = self._text + data.decode("latin-1")
        old = len(text) - len(data)
        shown = at = end = 0            # of ``data``, and twice of ``text``
        while True:
            found = (self._find if self._from is None else self._line).search(text, at)
            if found is None:
                break
            at = found.end()
            said = found.group()
            if said == "\n":
                show(data[shown:found.start() - old])
                shown = found.start() - old
                self._read()
            elif not said.startswith("\x1b]133;"):
                # the whole line came to its end: marks inside of it are no prompts
                self._base, self._proven = self.count, True
                self._await(None)
            else:
                self.count += 1
                place = found.group(1)
                self.said = place.encode("latin-1").decode("utf-8", "surrogateescape") \
                    if place else None
                end, self._feeds = at, 0
                if self.cmd is not None and self.vt is not None:
                    if self._from is not None:
                        self._unread()
                    self._taken = False
                    show(data[shown:at - old])
                    shown = at - old
                    x, y = self.vt.cursor()[:2]
                    self._from = (self.vt.top + y, x, self.vt.cols)
                    self._shown = self._above(self._high(text[:found.start()]))[0]
        if shown < len(data):
            show(data[shown:] if shown else data)
        self._feeds += text.count("\n", max(end, old))
        text = text[end:]
        while self._sizes:
            found = _AGAIN.search(text)
            if found is None or _UNSEEN.sub("", text[:found.start()]):
                break
            fits = [n for n, size in enumerate(self._sizes) if _fills(found.group(1), *size)]
            if not fits:
                break
            # Windows leaves out a size when the next one follows at once
            del self._sizes[:fits[0] + 1]
            text, self._again = text[found.end():], True
        if self._again and self._from is None and self._still():
            x, y = self.vt.cursor()[:2]
            self._from = (self.vt.top + y, x, self.vt.cols)
        # a mark that is not whole yet stays, with the longest folder there is
        self._text = text if len(text) < 8192 else "+" + text[-4400:]

    @staticmethod
    def _high(before):
        """How many lines the prompt has, at most, that ends ``before``, the
        output in front of its mark: Windows can go to a line by its number,
        too."""
        said = before[max(0, before.rfind("\x1b]133;A")):]
        return said.count("\n") + len(re.findall("\x1b\\[[0-9;]*[A-Hdf]", said)) + 1

    def _above(self, high):
        """The last ``high`` lines up to the cursor and the one above them,
        the last one first, as far as they are on the screen; and whether the
        beginning of the last of these may be missing there. A line that goes
        on over some rows is one, whatever the width is."""
        vt, out = self.vt, []
        x, y = vt.cursor()[:2]
        line = vt.top + y
        while len(out) <= high and line >= vt.top:
            first = line
            while first > vt.top and vt.row_wrapped(first - 1):
                first -= 1
            said = vt.text_range(first, 0, line, MAX_COLS if out else x)
            out.append(said.rstrip() if out else said)
            line = first - 1
        return out, line < vt.top

    def _still(self):
        """Is the cursor behind the prompt, and nothing behind the cursor?"""
        if self._shown is None:
            return False
        now, cut = self._above(len(self._shown) - 1)
        for n, (a, b) in enumerate(zip(self._shown, now), 1):
            if a != b and not (cut and n == len(now) and b and a.endswith(b)):
                return False
        if not any(now):
            return False                # too low a screen to tell
        x, y = self.vt.cursor()[:2]
        line = self.vt.top + y
        return not self.vt.text_range(line, x, line + self.vt.rows, self.vt.cols).strip()

    def place(self):
        """The folder of the shell, as its prompt said it, or None: the one of
        now while it waits, else the one where it was when it got its line."""
        return self.said if self.waits() else self._place

    def _read(self):
        """cmd has read the line that stands behind the last prompt."""
        (line, col, cols), self._from = self._from, None
        vt, last = self.vt, self.vt.top + self.vt.cursor()[1]
        if cols != vt.cols or line < vt.history_first or last < line:
            self._unread()
        elif self.cmd.loops(vt.text_range(line, col, last, vt.cols)):
            self._forget()

    def _unread(self):
        """cmd has read a line that is not on the screen (any more)."""
        if not self._plain:
            self._forget()

    def _forget(self):
        # one of ConNAV's own says its end, and one that is taken away does not run
        if self._own is None and not self._taken:
            self._lost = True

    # ---- what goes to the shell ---------------------------------------------------
    def key(self, text=None):
        """A key without an Enter; ``text``: what it adds to the line, when
        that is all it does, and "\b" when it takes a character away."""
        if self.cmd is None:
            return
        waits = self.waits()
        if waits:
            self._sure = True           # what cmd writes now is the line
        if text is None or self._typing is None or not (self._typing or waits):
            self._typing = None
        else:
            self._typing = self._typing[:-1] if text == "\b" else self._typing + text

    def line(self):
        """An Enter: of the user, or in a text that was pasted."""
        waits = self.waits()
        if waits:
            self._known()
        if self.cmd is not None:
            said, self._typing = self._typing, ""
            self._plain = self._plain and bool(said or said == "" and waits) \
                and not self.cmd.loops(said)
        self.used, self._sure, self._proven = True, False, False
        if self._mine:
            self._extra += 1
        else:
            self._lost = self._lost or self._loose
            self._lines += 1

    def interrupt(self):
        """Ctrl+C or Ctrl+D. At the prompt it brings a new one."""
        self._typing = ""
        if self.waits():
            self._known()
            self.used, self._lines, self._proven, self._taken = True, 1, True, True
        else:
            self._loose, self._sure = True, False

    def command(self, own):
        """A line of ConNAV's own, sent while the shell waits. ``own``: the
        word its end reports; None for a sh, and for a line of cmd without
        one."""
        self._known()
        self.used, self._lines, self._mine = True, 1, True
        self._lost = own is None and self.cmd is not None
        self._await(own)

    def resized(self, cols, rows):
        """The terminal gets another size. What is known
        stays as it is; the screen that Windows writes then counts for no
        program where none can have been started: the shell waits, or it had
        no line yet. ``feed`` takes it for that only when nothing else stands
        behind the prompt."""
        if self.cmd is None:
            return
        self._sure = self.waits()
        if self._sure or not self.used:
            self._sizes.append((cols, rows))
        else:
            self._sizes = []

    def trust(self):
        """The user says that the shell waits."""
        self._known()
        self._await(None)
        self._sure = True

    # ---- does it wait? ------------------------------------------------------------------
    def look(self, editing=lambda: False):
        """"idle": it is known that the shell waits; "soon": that is only a
        matter of time; None: it is not known. Everything the shell wrote
        must have been read before. ``editing()``: has a line editor the
        terminal, as far as that can be asked?"""
        came, now = self.count - self._base, time.monotonic()
        if not self.count or self._own is not None or self._lost:
            return None
        if self.cmd is None:
            if came >= self._lines + self._extra:
                if now - self.last >= SETTLE:
                    # a program in the background can have written some, too
                    self._usual = self._feeds if self._usual is None else \
                        min(self._usual, self._feeds)
                return "idle" if self._usual is not None else "soon"
            if came < self._lines or self._usual is None or self._feeds > self._usual \
                    or not editing():
                return None
            need = QUIET
        elif self._alone is not None and not self._alone():
            return None
        else:
            if came > self._lines + self._extra:
                self._lost = True
                return None
            if self._sure:
                return "idle"
            if came < self._lines or _UNSEEN.sub("", self._text) or \
                    self._again and not self._still():
                return None
            if self._proven and not self._extra:
                self._sure = True
                return "idle"
            need = QUIET if came < self._lines + self._extra else SLOW if self.used else SETTLE
        if self._seen[0] != self._pieces:
            self._seen = (self._pieces, now)
        return "idle" if now - self._seen[1] >= need else "soon"

    def waits(self):
        return self.look() == "idle"

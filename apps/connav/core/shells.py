"""The shell ConNAV starts, and how a text becomes one word of its language.

    shell = shells.here()           # cmd.exe on Windows, a POSIX shell elsewhere
    shell.word("a & b")             # '"a & b"' or "'a & b'"
    shell.literal('"a & b"')        # "a & b", the way back

A file name is data of whoever made the file. It gets into a command line only
through ``word``, which gives a text that this shell reads as that name and as
nothing else, or raises ``NoWord``. Such a text is a whole word: it must not
stand inside quotes that are open, nor right after a character that changes
what a quote means; ``whole`` tells whether a place is fit for one. What is
read here is quotes, blanks and the marks between commands, not the whole
language. After anything else that can open a quoted text of its own or put
another text into the line (``$(``, a backquote, ``<<``, ``%NAME%``, ...) no
place is fit any more, because it cannot be told how the shell reads it.

A name is one word for the shell ConNAV types into; what a program does with
that word is not covered. ``eval``, ``ssh``, ``call``, ``cmd /c`` and others
put their arguments together and read them as a command once more, without the
quotes, so no place after one of them is fit either. Some builtins of bash run
what is in the brackets of "a[$(b)]", where they expect a variable or a number.
The tables here (``_AGAIN``, ...) have the known ones and cannot have all:
whoever writes a command that gives a file name to another program which runs
its argument, or its input, as a command has to take care of that. The right
way is a script that gets the name as an argument of its own::

    sh -c 'prog "$1"' _ <name>

``whole`` looks at what stands before a place, and ``put`` writes the name for
it. ``reads`` and ``takes`` look at the line that came out: it must have the
words it had, and the new ones as one word each, or the line is not used.

Quotes are for the shell only: the program sees the name without them. A name
whose first character is one of ``LEADS`` could be an option for it ("-rf",
"+x", "+!cmd" of an editor) or an argument with a meaning of its own ("@list",
a file with more arguments), and one with a "=" is a variable for ``env``,
``sudo``, ``make`` and the ``export`` of a sh. Such a name begins with "./"
instead (".\\" on Windows, where the "=" does not count). An absolute path is
none of all that. On Windows a "/" begins an option, also in the middle of a
word for the commands of cmd, and no name has one in it: a path that was typed
with "/" is written with "\\".

Windows: ``%COMSPEC%`` when that is a cmd.exe, else the one of the system
folder. It is started with ``/v:off``, so a "!" is a character, and with
``/e:on``, which ``cd /d`` needs. A word is put in double quotes. A "%" would
be read inside of them, so it stands outside with a "^" before it: cmd looks
for a variable whose name has a quote and a caret in it, finds none, and leaves
the text alone. Such a word still begins and ends with a quote, with an empty
quoted piece where the name begins or ends with the "%": a batch file takes
the first and the last quote away when it says ``%~1``, and what is left must
be safe between the quotes of ``"%~1"``. A backslash before a closing quote is doubled, because a
program would read it with the quote. There is no way to write a double quote,
a control character or half of a surrogate pair; no name on a Windows disk has
the first two. A name that cmd reads as another one has no word: Windows drops
a dot or a blank at the end of a part of a path, and takes some names for
devices (``odd``). Nor has one with a "!": a cmd with delayed expansion that
runs in this one would read it, and there is no quote against that.

A program on Windows gets its command line as one text and takes it apart by
rules of its own, mostly those of the C runtime, where a quote after a
backslash is no quote. ``reads`` follows those rules too, and in the middle of
a word (``out\\``) the whole word is written again: "out\\a b.txt".

POSIX: ``$SHELL`` when it is a sh, bash, dash, ash, ksh, mksh or zsh, else
``/bin/sh``: the rules here are not those of fish or csh. A word is put in
single quotes. One with anything that a line editor or the terminal would act
on (a control character, a byte that is no text) is written with ``printf`` and
octal numbers. A line feed at the end cannot be written.

What is typed into a terminal is read by a line editor first, so no word here
ever has a control character in it. The line editor or the terminal also has a
longest line, and what is longer is cut, maybe inside of a quote; ``sendable``
measures a line as they do. What the user has typed there is taken away with
Ctrl+C (``INTERRUPT``), which works in every editing mode, and the prompt that
comes then shows that it worked.

The prompt of cmd and of bash (also as ``sh``) tells ConNAV that the shell
waits, with a word in it that is made anew for every shell. cmd has it in its
environment (``env``), so every program that runs in it can write the mark
itself. ConNAV then takes the shell for idle and types the next command into
that program, which runs as the user anyway. bash gets it in a start file of
ConNAV's (``start_file``), which reads the start file of the user first and
adds to what that set: the mark after ``PROMPT_COMMAND``, ``ignorespace`` in
``HISTCONTROL``, and no empty or relative part in ``PATH``. The word is in no
environment. Until the first prompt is there the file can be read by the
programs of the user, as all of his files; then it is removed.

A line of ConNAV's own for cmd ends with ``& title`` and a new word (``cd``,
``proof``), which the terminal reports: the whole line came to its end.

Python standard library only; nothing here asks a file system.
"""
import os
import re
import sys

__all__ = ["CmdShell", "INTERRUPT", "NoGroup", "NoWord", "PosixShell", "here", "misread", "odd"]

_WINDOWS = os.name == "nt"
#: The first characters of a name that a program can take for something else.
LEADS = ("-", "+", "@")
#: What takes the line away that somebody began to type.
INTERRUPT = "\x03"
_DEVICE = re.compile("(con|prn|aux|nul|conin\\$|conout\\$|clock\\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])\\Z",
                     re.IGNORECASE)


def odd(path):
    """Does Windows read ``path`` as that of another file, or of a device?"""
    return any(part[-1] in ". " and part not in (".", "..")
               or _DEVICE.match(part.partition(".")[0].rstrip(" "))
               for part in re.split(r"[\\/]", path) if part)


def misread(path):
    """Does this system read ``path`` as another place than the engine, which
    means every name as it is written? The one rule for a path that the engine
    looked at and the system gets (to start something in, to run, to open):
    such a path is never handed on, for the look was at another place."""
    return _WINDOWS and odd(path)


def seat(term):
    """The path of the link that Linux keeps for the folder the shell in the
    terminal ``term`` is in; None on a system that has none."""
    return "/proc/%d/cwd" % term.pid if sys.platform.startswith("linux") else None


class NoWord(Exception):
    """This text cannot be written as a word of the shell. ``why``: the id of
    the text that says so (``{name}``)."""

    def __init__(self, value, why="line.no_word"):
        super().__init__(value)
        self.value, self.why = value, why


class NoGroup(Exception):
    """This command cannot be tied to a ``cd`` before it as a whole."""


class _Mark(str):
    """A mark between words, of the words of ``_read``."""


class _Word(str):
    """A word; ``known`` False: only the shell can tell what it says.
    ``raw``: how it stands in the line, for a shell of the sh family."""

    known, raw = True, ""


class _Shell:
    """What both have.

    ``program``    the full path of the program, ``args`` what it is started with
    ``limit``      what ``size`` may be at the most
    ``separator``  between two commands that run one after the other
    ``LIST``       the command that lists a folder"""

    LIST = "ls -l"
    args = ()
    limit = 4000
    separator = "; "

    def __init__(self, program):
        self.program = program

    def argv(self, start=None):
        """The command that starts it; ``start``: the path of the file with
        the text ``start_file``."""
        return [self.program] + list(self.args)

    def start_file(self, token):
        """The text of a start file for the shell, or None when it needs
        none."""
        return None

    def env(self, token, environ, start=None):
        """Variables for the shell. Its prompt has a mark, "OSC 133 ; A" or
        "B" with ``token`` and the folder it is in, right before it waits for
        a command (``features._prompt``). ``PATH`` loses its empty and relative parts,
        which mean the folder of the panel."""
        path = environ.get("PATH")
        if path is None:
            return {}
        kept = os.pathsep.join(p for p in self._parts(path) if os.path.isabs(p.strip('"')))
        return {} if kept == path else {"PATH": kept}

    @staticmethod
    def _parts(path):
        return path.split(os.pathsep)

    def go(self, path, proof):
        """The line that only goes to ``path``. ``proof``: a word the terminal
        reports when all of the line came to its end. Returns ``(line,
        proof)``, None for the ``proof`` when the line does not say it."""
        raise NotImplementedError

    def here(self, command, proof=None):
        """``command`` where the shell is; as ``go``."""
        raise NotImplementedError

    def cd(self, path, command, proof=None):
        """``command`` in the folder ``path``, in one line; no part of it runs
        when the shell cannot go there. As ``go``."""
        raise NotImplementedError

    def join(self, commands):
        """One line that runs ``commands`` one after the other."""
        out = ""
        for command in commands:
            if len(commands) > 1:
                command = self._apart(command)
            if out:
                # one that is put in the background ends with a mark of its own
                out += " " if out.endswith("&") else self.separator
            out += command.strip()
        return out

    def _apart(self, command):
        """``command`` so that nothing in it can reach the one after it: a
        quote that it leaves open would turn the quotes of the next one
        around."""
        raise NotImplementedError

    # ---- the line that came out --------------------------------------------------
    def _read(self, line):
        """``(state, words)``: how ``line`` is read. ``state`` is "" when
        nothing is open at its end; ``words`` has the marks between words
        too. What is not read here is a part of the state."""
        raise NotImplementedError

    def _as_read(self, word):
        """A text for ``word`` that ``_read`` can read."""
        return word

    def _readers(self):
        """The functions like ``_read`` that a line goes through."""
        return (self._read,)

    def put(self, before, value):
        """``(before, word)``: ``value`` as a word for the place after
        ``before``. In the middle of a word that may be another text for the
        whole of it, and ``before`` ends where it begins. ``NoWord``."""
        return before, self.word(value)

    def reads(self, texts, words):
        """``texts`` with ``words``, results of ``put``, between them: is the
        line read as if each of them were a plain word there?"""
        if len(texts) != len(words) + 1:
            raise ValueError("one text more than words")
        said, words = "".join(texts), [self._as_read(word) for word in words]
        for read in self._readers():
            marks = (c for c in map(chr, range(0xf0000, 0x10fffe)) if c not in said)
            plain, real, says = texts[0], texts[0], {}
            for word, after in zip(words, texts[1:]):
                mark = next(marks, None)
                state, value = read(word)
                if mark is None or state or len(value) != 1 or isinstance(value[0], _Mark):
                    return False
                says[ord(mark)] = str(value[0])
                plain, real = plain + mark + after, real + word + after
            state, found = read(plain)
            if read(real) != (state, [w.translate(says) for w in found]):
                return False
        return True

    def takes(self, before, gone, word, after, blank=""):
        """May ``word`` and ``blank`` take the place of ``gone`` in the line
        ``before + gone + after``? What stands after it must be read as it
        was."""
        if not self.whole(before) or not self.reads([before, blank + after], [word]):
            return False
        if not after:
            return True
        state, words = self._read(before + gone)
        if state:
            return False
        mark = "\ue000"                 # a plain character
        new = self._read(before + mark + blank + after)
        # in the middle of a word ``blank`` makes two of it
        rest = self._read(before + gone + blank + after)[1][len(words):]
        return new[0] == self._read(before + gone + after)[0] \
            and new[1][len(self._read(before + mark)[1]):] == rest

    def open_rest(self, before, after):
        """How many characters of ``after`` belong to the quoted text that
        ``before`` leaves open: 0 when none is open; None when it is not
        closed in ``after``, and there is something."""
        if not after or not self._read(before)[0]:
            return 0
        return next((n for n, c in enumerate(after, 1)
                     if c in "'\"" and not self._read(before + after[:n])[0]), None)

    # ---- the current command --------------------------------------------------------
    #: Marks that are no more than a blank, and those that may be a text.
    _DELIMITERS = _BRACKETS = ""

    def _commands(self, words):
        """The commands the end of ``words`` can belong to, each as a list of
        its words, without what they are redirected to. More than one when
        it is not sure that a mark begins another: "&>", which is a mark of
        its own for bash only, and brackets for cmd."""
        found, target = [[]], False
        for i, word in enumerate(words):
            mark = isinstance(word, _Mark)
            if mark and word in "<>":
                last = found[-1][-1] if found[-1] else ""
                if i and words[i - 1] is last and re.match(r"(?:\d+|\{\w+\})\Z", last):
                    for command in found:   # "2>": the number is a part of it
                        del command[-1:]
                target = True
            elif mark and (word in self._DELIMITERS or word in "&|" and i and
                           isinstance(words[i - 1], _Mark) and words[i - 1] in "<>"):
                pass                        # ">&", ">|"
            elif mark:
                more = word in self._BRACKETS or \
                    word == "&" and i + 1 < len(words) and words[i + 1] == ">" \
                    and isinstance(words[i + 1], _Mark)
                found, target = (found if more else []) + [[]], False
            elif target:
                target = False
            else:
                for command in found:
                    command.append(word)
        return found

    #: "-c", also among other letters.
    _RUNS = re.compile(r"[-+][A-Za-z]*c|--(?:[a-z]+-)?command")

    def _script(self, words, middle):
        """``words`` follow a shell. Is the place after them in the text that
        it runs because of "-c", or in that option? What comes after that
        text are arguments. ``middle``: the place is in the last word. A word
        that is not known can be the "-c", and it can be nothing at all, but
        not when it is a path ("$HOME/x.sh")."""
        runs = file = value = False
        for i, word in enumerate(words):
            if value:                   # that of "-o"
                value = not self._stays(word)
                continue
            option = word.startswith(("-", "+"))
            if self._RUNS.match(word) or not (file or self._stays(word)):
                runs = True
            elif not option:
                if runs:
                    return middle and i == len(words) - 1
                file = True             # of commands, or the value of an option
            value = option and word[:2] != "--" and ("o" in word or "O" in word)
        return runs

    @staticmethod
    def _stays(word):
        """Is ``word`` surely one, and no option when it does not look so?"""
        return word.known or "/" in word and not re.search(r"[*?\[{]", word)

    def _again(self, words, middle):
        """Does the command at the end of ``words`` read what stands at the
        place after them as a command, as far as that is known here?
        ``middle``: the place is in the last word, not after it."""
        raise NotImplementedError

    def size(self, line):
        """How long ``line`` is for what reads it, with the Enter after it:
        bytes in UTF-8, which the terminal gets. ``UnicodeEncodeError`` when
        it cannot be sent."""
        return len((line + "\r").encode("utf-8"))

    def sendable(self, line):
        """May ``line`` be typed into the shell as it is?"""
        try:
            return bool(line.strip()) and not _CONTROL.search(line) \
                and self.size(line) <= self.limit
        except UnicodeEncodeError:
            return False


#: What a terminal, a line editor or the pseudoconsole acts on.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_SURROGATE = re.compile("[\ud800-\udfff]")


class CmdShell(_Shell):
    """cmd.exe with extensions on and delayed expansion off."""

    LIST = "dir"
    args = ("/e:on", "/v:off")
    limit = 8000                        # of 8191
    separator = " & "

    # no "+", which joins files for ``copy``
    _PLAIN = re.compile(r"[A-Za-z0-9_.:\\@-]+\Z")

    def size(self, line):
        """In UTF-16, which cmd reads: a character beyond U+FFFF is two."""
        line.encode("utf-8")
        return len((line + "\r").encode("utf-16-le")) // 2

    @staticmethod
    def _parts(path):
        """A ";" in quotes is a character. One with a quote that stays open
        has the rest of ``PATH`` in it, and is left out."""
        return [p for p in re.findall(r'(?:[^;"]|"[^"]*(?:"|\Z))+', path) if p.count('"') % 2 == 0]

    def env(self, token, environ, start=None):
        """The prompt says where it is (OSC 7), and behind what the user has
        as prompt comes the mark: a ``for`` writes the prompt before each of
        its commands, and the command after it, so only a prompt with nothing
        behind it is one that waits. A program is not looked for in the
        current directory: that is a folder of anybody's files."""
        return dict(super().env(token, environ), NoDefaultCurrentDirectoryInExePath="1",
                    PROMPT="$e]7;$p$e\\$e]133;A$e\\%s$e]133;B;%s;$p$e\\" % (
                        environ.get("PROMPT") or "$P$G", token))

    def word(self, value):
        self._fits(value)
        value = value.replace("/", "\\")
        return self._quoted(".\\" + value if value.startswith(LEADS) else value)

    @staticmethod
    def _fits(value):
        if not value or '"' in value or _CONTROL.search(value) or _SURROGATE.search(value):
            raise NoWord(value)
        if odd(value):
            raise NoWord(value, "line.odd_name")
        if "!" in value:
            raise NoWord(value, "line.bang")

    def put(self, before, value):
        start, quoted, escaped = 0, False, False
        for at, c in enumerate(before):
            if escaped:
                escaped = False
            elif c == '"':
                quoted = not quoted
            elif c == "^" and not quoted:
                escaped = True
            elif not quoted and c in self._ENDS:
                start = at + 1
        raw = before[start:]
        said = self._quotes(raw)[1]
        if not said or not said[0]:
            return before[:start], self.word(value)
        if raw.endswith("+") and not quoted:
            return before, self.word(value)     # it joins two files for ``copy``
        self._fits(value)
        whole = said[0] + value.replace("/", "\\")
        self._fits(whole)
        if raw == said[0] and self._plain(value):
            return before, value
        return before[:start], self._quoted(whole)

    def _plain(self, value):
        """Can it stand there as it is? Digits before a ">" name a stream."""
        return self._PLAIN.match(value) and not value.isdigit()

    def _quoted(self, value):
        if self._plain(value):
            return value
        parts = value.split("%")
        # an empty piece only at the ends: inside, two quotes are one for a program
        return "^%".join(
            '"%s%s"' % (part, "\\" * (len(part) - len(part.rstrip("\\"))))
            if part or i in (0, len(parts) - 1) else "" for i, part in enumerate(parts))

    def go(self, path, proof):
        return "cd /d %s& title %s" % (self.word(path), proof), proof

    def cd(self, path, command, proof=None):
        line, proof = self.here(command, proof)
        return "cd /d %s && %s" % (self.word(path), line), proof

    def here(self, command, proof=None):
        """It can stand behind a ``cd``, too. One of several parts has to go in brackets. cmd takes any ")"
        outside of quotes for the end of them, so a command whose own
        brackets are not surely pairs is ``NoGroup``. ``for`` and ``if`` take
        all that follows them, the ``title`` too, so they go in brackets when
        that can be done; when not, and after ``rem``, there is no proof. Nor
        is there one when a variable is the command, or a quote stays open.
        ``title`` does not change the errorlevel. There is no blank before
        the "&": ``set`` and ``echo`` would take it for a part of the text."""
        bare = re.sub(r'\^.|"[^"]*(?:"|\Z)', "", command, flags=re.DOTALL)
        words = {re.split("[/.:]", word.lower().lstrip("@"))[0] for word in self._quotes(command)[1]
                 if not isinstance(word, _Mark)}
        pairs = "rem" not in words and self._paired(command)
        if "&" in bare.replace("&&", "") or "||" in bare:
            if not pairs:
                raise NoGroup(command)
            command = "(%s)" % command
        elif words & {"for", "if"} and pairs and not self._VARIABLE.search(command):
            command = "(%s)" % command
        elif words & {"for", "if", "rem"} or not self._closed(command) \
                or command.lstrip(" \t@(").startswith(("%", '"%')):
            proof = None
        return command + ("& title " + proof if proof else ""), proof

    def loops(self, line):
        """Is ``line`` one with a ``for``, or is that not known? A name of
        ``doskey`` can stand for anything, and is not seen here."""
        for command in self._commands(self._quotes(line)[1]):
            command = [re.sub('["@]', "", word).lower().partition("/")[0] for word in command]
            while command and (not command[0] or command[0] in self._BEFORE):
                del command[0]
            if command and ("%" in command[0] or "for" in command[:1] or
                            command[0] == "if" and "for" in command):
                return True
        return False

    def _paired(self, command):
        """Is every bracket in ``command`` one that groups, and has its
        partner? In a text of ``echo`` a "(" is none, but a ")" ends a group.
        After "if" it cannot be told here which one it is."""
        state, words = self._quotes(command)
        depth, first, last = 0, "", ""  # of the command; both empty where one begins
        for word in words:
            if not isinstance(word, _Mark):
                word = word.lower().lstrip("@")
                if last == ")" and (word == "else" or word == "do" and first == "for"):
                    first = last = ""
                else:
                    first, last = first or word or "@", word
            elif word == "(":
                if first and (first != "for" or last != "in"):
                    return False
                depth += 1
                last = "("
            elif word == ")":
                depth -= 1
                if depth < 0:
                    return False
                last = ")"
            elif word in "&|":
                first = last = ""
        return not state and not depth

    #: A variable: what it holds is put into the line before the quotes are
    #: read, and can have a quote in it.
    _VARIABLE = re.compile(r"%[^%\s\"^:]+(?::[^%]*)?%")
    #: What a ``for /f`` reads as a command goes through another cmd, which
    #: may take the first and the last quote away.
    _FOR = re.compile(r"for[\s,;=]*/f", re.IGNORECASE)

    #: One that is not closed yet, with a text to replace: a "%" somewhere
    #: later closes it, whatever stands between.
    _OPEN = re.compile(r"%[^%\s\"^:]+:[^%]*\Z")
    _DELIMITERS, _BRACKETS = ",;=", "()"
    #: What a word ends at.
    _ENDS = " \t,;=&|<>()"

    #: Commands that read their arguments as a command again. ``cmd`` is one
    #: without /c too: it does nothing with a name then. ``bash`` can be the
    #: one of WSL, which puts its arguments together.
    _AGAIN = frozenset(("cmd", "call", "start", "powershell", "pwsh", "wsl", "bash", "ssh",
                        "runas", "schtasks"))
    _SHELLS = frozenset(("sh", "dash", "zsh", "ksh"))
    #: Those that are found anywhere in a command, with the switches for it.
    _SWITCHES = {"cmd": ("/c", "/k", "/r"), "forfiles": ("/c",)}
    #: Words with a command after them, and those with one somewhere after.
    _BEFORE, _WITHIN = ("do", "else"), ("if", "for")
    _ENDING = re.compile(r"(?:\.(?:exe|com|cmd|bat))?\.*\Z")

    def _known(self, line):
        """Has ``line`` nothing in it that quotes and carets do not tell?"""
        return not self._VARIABLE.search(line) and not self._OPEN.search(line) \
            and not self._FOR.search(re.sub('[\\^"]', "", line))

    def _programs(self, word):
        """The names of programs that may be in ``word``: "cmd/c",
        "C:\\Windows\\cmd.exe", "call:x"."""
        return {self._ENDING.sub("", part.strip()) for part in re.split(r"[\\/]", word)} \
            | {found.group(1) for found in [re.match(r"(call|start)[^\w-]", word)] if found}

    def _again(self, words, middle):
        for command in self._commands(words):
            # a quote after a caret does not change which program it is
            command = [_Word(re.sub('["@]', "", word).lower()) for word in command]
            while command and (not command[0] or command[0] in self._BEFORE):
                del command[0]
            if not command:
                continue
            for i, word in enumerate(command):
                programs = self._programs(word)
                later = [s for w in command[i:] for s in re.findall("/[^/]*", w)]
                if any(name in programs and any(s.startswith(switches) for s in later)
                       for name, switches in self._SWITCHES.items()) \
                        or (i == 0 or command[0] in self._WITHIN or "%" in command[0]) \
                        and (programs & self._AGAIN or programs & self._SHELLS
                             and self._script(command[i + 1:], middle)):
                    return True
            if command[0] == "for" and "do" not in command and "in" in command:
                return True             # its command gets the name without quotes
        return False

    def whole(self, before):
        """Is what follows ``before`` surely the start of a word or the
        middle of one, outside of quotes, and not changed by what stands
        before it?"""
        # a "%" in the word before would begin a variable with this name
        return self._closed(before) and self._known(before) \
            and not re.search(r"%[^%\s\"]*\Z", before) \
            and not self._again(self._read(before)[1], bool(before[-1:].strip(self._ENDS)))

    def _apart(self, command):
        if not self._closed(command) or not self._known(command):
            raise NoGroup(command)
        return command

    def reads(self, texts, words):
        # each side of a "|" is read once more by a cmd of its own, without
        # the carets of the first time: what stood after one is no text then
        line = "".join(t + w for t, w in zip(texts, words + [""]))
        if any(word == "|" and isinstance(word, _Mark) for word in self._quotes(line)[1]) \
                and "^" in re.sub(r'"[^"]*"', "", "".join(texts)):
            return False
        return super().reads(texts, words)

    def _readers(self):
        return (self._read, lambda line: self._arguments(line, True),
                lambda line: self._arguments(line, False))

    def _arguments(self, line, twice):
        """``("", words)``: what the programs of ``line`` get as arguments by
        the rules of the C runtime. ``twice``: two quotes inside of quotes are
        one that stays, as with its newer versions; else they end it too."""
        parts, quoted, escaped = [""], False, False
        for c in line:
            if escaped or quoted or c not in '^&|<>()':
                quoted = quoted != (c == '"' and not escaped)
                escaped = False
                parts[-1] += c
            elif c == "^":
                escaped = True
            else:
                parts.append("")
        out = []
        for part in parts:
            word, quoted, at = None, False, 0
            while at < len(part):
                slashes = len(part) - at - len(part[at:].lstrip("\\"))
                at += slashes
                if part[at:at + 1] == '"':
                    word = (word or "") + "\\" * (slashes // 2)
                    if slashes % 2:
                        word += '"'
                    elif quoted and part[at + 1:at + 2] == '"':
                        word += '"'
                        quoted, at = twice, at + 1
                    else:
                        quoted = not quoted
                    at += 1
                    continue
                if slashes:
                    word = (word or "") + "\\" * slashes
                    continue
                if part[at] in " \t" and not quoted:
                    if word is not None:
                        out.append(_Word(word))
                    word = None
                else:
                    word = (word or "") + part[at]
                at += 1
            if word is not None:
                out.append(_Word(word))
            out.append(_Mark("&"))
        return "", out[:-1]

    def _closed(self, before):
        """Is every quote in ``before`` closed, and is no caret at its end?"""
        return not self._quotes(before)[0]

    def _read(self, line):
        # what a variable holds is there before the quotes are read
        found = self._VARIABLE.search(line)
        state, words = self._quotes(line if found is None else line[:found.start()])
        return state if found is None else "?" + state + line[found.start():], words

    @staticmethod
    def _quotes(line):
        words, word, state = [], None, ""
        for c in line:
            if state == "^":
                state, word = "", (word or "") + c
            elif c == '"':
                state, word = "" if state else c, word or ""
            elif state:
                word += c
            elif c == "^":
                state = c
            elif c in CmdShell._ENDS:
                if word is not None:
                    words.append(_Word(word))
                    word = None
                if c not in " \t":
                    words.append(_Mark(c))
            else:
                word = (word or "") + c
        if word is not None:
            words.append(_Word(word))
        return state, words

    def tail(self, line):
        """The last word of ``line``, open quotes and all: ``(where it
        begins, what it says)``; None when that is not known without the
        shell."""
        start, out, quoted, at = 0, [], False, 0
        while at < len(line):
            c = line[at]
            if c == '"':
                quoted = not quoted
            elif c == "^" and not quoted:
                at += 1
                if at < len(line):
                    out.append(line[at])
            elif not quoted and c in " ,;=&|<>()":
                start, out = at + 1, []
            else:
                out.append(c)
            at += 1
        return (start, "".join(out)) if self._known(line) and self.whole(line[:start]) else None

    def literal(self, said):
        """What a text of the command line says when it is one argument
        (spaces need no quotes, as with ``cd``); None when it has more in it
        than that."""
        out, quoted, at = [], False, 0
        if not self._known(said):
            return None
        while at < len(said):
            c = said[at]
            if c == '"':
                quoted = not quoted
            elif c == "^" and not quoted:
                at += 1
                out.append(said[at:at + 1])
            elif not quoted and c in "&|<>":
                return None
            else:
                out.append(c)
            at += 1
        return None if quoted else "".join(out)

    _CD = re.compile(r"(?:cd|chdir)(?:\s+/d)?(?:\s+(?=\S)|(?=[.\\]))(?!/)(.*)\Z",
                     re.IGNORECASE | re.DOTALL)
    _DRIVE = re.compile(r"[A-Za-z]:\Z")

    def cd_of(self, command):
        """Where a ``cd`` goes: the text of the folder, "" for the user's
        home folder, "-" for the last one; None when ``command`` is no plain
        ``cd``. A drive alone is one too."""
        command = command.strip()
        if self._DRIVE.match(command):
            return command + "\\"
        found = self._CD.match(command)
        said = None if found is None else self.literal(found.group(1).strip())
        if not said:
            return None
        if self._DRIVE.match(said):
            return said + "\\"
        if said == "~" or said[:2] in ("~\\", "~/"):
            return os.path.expanduser("~") + said[1:] if said[1:] else ""
        return said


#: The start files of ConNAV. A backslash before a command: no alias of the
#: user is meant. First the file the shell would have read by itself.
_START_BASH = """\
if [ -r ~/.bashrc ]; then
  . ~/.bashrc
fi
"""
_START_SH = """\
\\unset CONNAV_START
if [ -n "${CONNAV_ENV-}" ]; then
  ENV=$CONNAV_ENV
  \\unset CONNAV_ENV
  \\eval "__connav_file=\\"$ENV\\""
  if [ -r "$__connav_file" ]; then
    . "$__connav_file"
  fi
  \\unset __connav_file
else
  \\unset ENV
fi
"""
#: Then the prompt says that it is there and where, after what the user has in
#: ``PROMPT_COMMAND``. The name of a folder must not send anything of its own.
#: No program gets the variable: it would name a function it does not have.
_START = r"""
__connav_prompt() {
  \builtin printf '\033]7;%s\033\\\033]133;A;TOKEN;%s\033\\' "${PWD//[[:cntrl:]]/?}" \
    "${PWD//[[:cntrl:]]/?}"
}
__connav_start() {
  \local rest="${PATH-}:" kept=
  while [ -n "$rest" ]; do
    case $rest in
      /*) kept=$kept:${rest%%:*} ;;
      \~/*) case ${HOME-} in
        *:*) ;;
        /*) rest="$HOME/${rest#??}"; continue ;;
      esac ;;
    esac
    rest=${rest#*:}
  done
  PATH=${kept:+${kept#:}}
  if [ -z "$PATH" ]; then
    PATH=/usr/bin:/bin
  fi
  case :${HISTCONTROL-}: in
    *:ignorespace:*|*:ignoreboth:*) ;;
    *) HISTCONTROL=${HISTCONTROL:+$HISTCONTROL:}ignorespace ;;
  esac
  case "$(\builtin declare -p PROMPT_COMMAND 2>/dev/null)" in
    "declare -a"*)
      if (( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 501 )); then
        PROMPT_COMMAND+=(__connav_prompt)
      else
        PROMPT_COMMAND[0]="${PROMPT_COMMAND[0]:+${PROMPT_COMMAND[0]}
}__connav_prompt"
      fi ;;
    *)
      PROMPT_COMMAND="${PROMPT_COMMAND:+$PROMPT_COMMAND
}__connav_prompt" ;;
  esac
  \builtin export -n PROMPT_COMMAND
  \builtin export -nf __connav_prompt
}
__connav_start
\builtin unset -f __connav_start
"""


class PosixShell(_Shell):
    """A shell of the sh family."""

    #: The names whose rules these are, and whose prompt has the mark. A
    #: ``sh`` that is not bash gets no command: its prompt says nothing.
    KNOWN = ("sh", "bash")
    # A terminal in its usual mode keeps 4096 bytes of a line on Linux and 1024
    # on macOS and the BSDs, and drops the rest. bash and zsh read with an
    # editor that has no such limit, but not before their prompt is there, and
    # a line can be sent earlier. So the limit is the same for all of them.
    limit = 4000 if sys.platform.startswith("linux") else 1000

    _PLAIN = re.compile(r"[A-Za-z0-9_./:@%+,-]+\Z")
    _OCTAL_FREE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                            b"0123456789_./ ,:=@+-")
    _SPECIAL = "$`&|;<>(){}*?[]!#"
    #: What this module does not read, outside of single quotes: "$(", "${",
    #: "$[", "$'", '$"', "$name[", a backquote, "<<", "((", a "(" in a word,
    #: a comment, and the history: "!" before anything but a blank or "=".
    _NESTS = re.compile(r"""\$(?:[({\['"]|\w+\[)|`|<<|\(\(|!(?![ \t=]|\Z)""")
    #: And in double quotes, where "$'" and "$" before the end are as they look.
    _NESTS_QUOTED = re.compile(r"\$(?:[({\[]|\w+\[)|`|!(?![ \t=]|\Z)")
    #: The end of the word before a place, without what is quoted in it, when
    #: a name would not be read as itself there: "$HOME", "a[", "{x,", "~", "!".
    _TAKES = re.compile(r"\$(?:\w*|[?*@#!-])\Z|!\Z|[\[{]|^=\Z|(?:^|[=:])~[^/\0]*\Z")

    def __init__(self, program):
        super().__init__(program)
        self.name = os.path.basename(program)

    def argv(self, start=None):
        more = ["--rcfile", start] if start and self.name == "bash" else []
        return [self.program] + more + list(self.args)

    def env(self, token, environ, start=None):
        """bash as ``sh`` reads the file that ``ENV`` names; what the user has
        there goes on to the start file in ``CONNAV_ENV``. A sh expands the
        value of ``ENV``, a "$(...)" in it too, but not what comes out: so it
        names a variable that has the path."""
        env = super().env(token, environ)
        if start and self.name != "bash":
            env.update(ENV="$CONNAV_START", CONNAV_START=start, CONNAV_ENV=environ.get("ENV"))
        return env

    def start_file(self, token):
        return (_START_BASH if self.name == "bash" else _START_SH) + _START.replace("TOKEN", token)

    def word(self, value):
        # a name with "=" is a variable for env, sudo, make and export: a file
        # "BASH_ENV=$(x)" before a script runs x, and "./BASH_ENV" is none
        return self._quoted("./" + value if value.startswith(LEADS) or
                            "=" in value.split("/")[0] else value)

    def put(self, before, value):
        # quotes join: what stands before may be of any kind, and when it is
        # not empty the name is not the beginning of an argument
        state, words, bare = self._scan(before)
        # with something in it that is not read here there may be no word
        known = state != "?" and bare is not None and words[-1][2] and words[-1][1]
        return before, self._quoted(value) if known else self.word(value)

    def _quoted(self, value):
        try:
            data = value.encode("utf-8", "surrogateescape")
        except UnicodeEncodeError:
            raise NoWord(value) from None
        if not data or b"\0" in data or data.endswith(b"\n"):
            raise NoWord(value)
        if self._PLAIN.match(value) and not value.isdigit():
            return value                # digits before a ">" name a stream
        if value.isprintable():
            return "'%s'" % value.replace("'", "'\\''")
        return "\"$(printf '%s')\"" % "".join(
            chr(c) if c in self._OCTAL_FREE else "\\%03o" % c for c in data)

    # There is no ``proof``: every line of a sh brings one mark.
    def go(self, path, proof=None):
        return "cd %s" % self.word(path), None

    def cd(self, path, command, proof=None):
        return "cd %s && %s" % (self.word(path), self.here(command)[0]), None

    def here(self, command, proof=None):
        """It can stand behind a ``cd``, too. One of several parts goes
        through ``eval``: as one word it needs no brackets that it could
        close."""
        if re.search(r"[;&]|\|\|", command.replace("&&", "")):
            command = "eval " + self._quoted(command)
        return command, None

    def _scan(self, line):
        """``(state, words, bare)``. ``state``: "" outside of quotes, else
        what is open: a quote, "\\\\" after a backslash; "?" when there is
        something in ``line`` that is not read here (``_NESTS``), and nothing
        after that is known. ``words``: ``[start, text, known, raw]`` of every
        word up to there, ``known`` False when only the shell can tell what it
        says; a ``_Mark`` between commands. ``bare``: the word at the end
        that a next character belongs to, a zero for what is quoted in it,
        None when that would begin a word; after "?" what was not read."""
        words, state, word, at, bare = [], "", None, 0, ""
        if line[:1] == "^":                 # "^old^new" changes the last command
            return "?", words, line

        def more(c, sure=True):
            nonlocal word
            if word is None:
                word = [at, "", True, ""]
                words.append(word)
            word[1] += c
            word[2] = word[2] and sure

        while at < len(line):
            c, first = line[at], at
            if (not state and (self._NESTS.match(line, at) or (c == "(" and word is not None)
                               or (c == "#" and word is None))) or \
                    (state == '"' and self._NESTS_QUOTED.match(line, at)):
                return "?", words, line[at:]
            if word is None:
                bare = ""
            if state == "\\":
                more(c)
                state = ""
                bare += "\0"
            elif state == "'":
                if c == "'":
                    state = ""
                else:
                    more(c)
            elif state == '"':
                if c == '"':
                    state = ""
                elif c == "\\" and line[at + 1:at + 2] in ("$", "`", '"', "\\"):
                    at += 1
                    more(line[at])
                else:
                    more(c, c not in "$`!")
            elif c in " \t":
                word = None
            elif c == "\\":
                more("")
                state = c
            elif c in "'\"":
                more("")
                state = c
                bare += "\0"
            elif c in "&|;<>()":
                words.append(_Mark(c))
                word = None
            else:
                more(c, c not in self._SPECIAL and not (c == "~" and not word))
                bare += c
            at += 1
            if word is not None:
                word[3] += line[first:at]
        return state, words, None if word is None else bare

    def whole(self, before):
        """Is what follows ``before`` surely the start of a word or the
        middle of one, outside of quotes, and not changed by what stands
        before it?"""
        state, words, bare = self._scan(before)
        return not state and not self._TAKES.search(bare or "") \
            and not self._again(self._words(words), bare is not None)

    @staticmethod
    def _words(words):
        out = []
        for word in words:
            if not isinstance(word, _Mark):
                known, raw, word = word[2], word[3], _Word(word[1])
                word.known, word.raw = known, raw
            out.append(word)
        return out

    def _read(self, line):
        state, words, rest = self._scan(line)
        return state + rest if state == "?" else state, self._words(words)

    def _as_read(self, word):
        # one of ``_quoted`` that is one word, and not read here
        return "'\0'" if word.startswith('"$(printf ') else word

    #: Commands that put their arguments together and read them as a command
    #: again, keep one of them to run it later, or may do so.
    _AGAIN = frozenset((
        "eval", "trap", "alias", "complete", "watch", "parallel", "hyperfine", "su", "sg", "runuser",
        "script", "pwsh", "powershell", "ssh", "slogin", "autossh", "rsh", "mosh", "dbclient",
        "sshpass", "torsocks", "tmux", "xterm", "uxterm", "lxterm", "rxvt", "urxvt", "st", "konsole",
        "gnome-terminal", "mate-terminal", "xfce4-terminal", "x-terminal-emulator"))
    #: Those that run one argument, the one after -c, and give the others to
    #: it as "$1" and so on (POSIX, "sh -c command_string command_name ...").
    _SHELLS = frozenset(("sh", "bash", "dash", "ash", "ksh", "mksh", "zsh"))
    #: Those that run something after -c by other rules, or by unknown ones,
    #: and without it a program or a file.
    _OTHERS = frozenset(("csh", "tcsh", "fish", "yash", "flock"))
    #: Builtins that take an argument for a variable or a number: in "a[$(b)]"
    #: they run b. Always, and with one of these options.
    _COUNTS = frozenset(("let", "declare", "typeset", "local", "read", "mapfile", "readarray",
                         "unset", "getopts"))
    #: With an argument like this one.
    _TEST = re.compile(r"-(?:v|eq|ne|lt|le|gt|ge)\Z")
    _IN = re.compile(r"(?:shell|run|exec(?:-\w+)?)\Z")
    _WITH = {"[": _TEST, "test": _TEST, "printf": re.compile("-v"), "wait": re.compile(r"-\w*p"),
             "compgen": re.compile(r"-\w*[WC]"), "adb": _IN, "docker": _IN, "podman": _IN,
             "nerdctl": _IN, "kubectl": _IN}
    #: What runs the command after its options: the letters of those without
    #: and with a value, the long ones, how many words come before the command.
    #: What is not here is not known, and may be one that starts a shell.
    _RUNNERS = {
        "nohup": ("", "", "", 0), "builtin": ("", "", "", 0), "command": ("pvV", "", "", 0),
        "exec": ("cl", "a", "", 0), "nice": ("0123456789", "n", "adjustment=.*|[0-9]+", 0),
        "time": ("apvq", "fo", "append|portability|verbose|quiet|(?:format|output)=.*", 0),
        "timeout": ("vf", "sk", "foreground|preserve-status|verbose|(?:signal|kill-after)=.*", 1),
        "stdbuf": ("", "ioe", "(?:input|output|error)=.*", 0),
        "ionice": ("t", "cn", "ignore|(?:class|classdata)=.*", 0),
        "chrt": ("abdfiorv", "TPD", "all-tasks|batch|deadline|fifo|idle|other|rr|reset-on-fork|"
                 "verbose|sched-(?:runtime|period|deadline)=.*", 1),
        "taskset": ("ac", "", "all-tasks|cpu-list", 1),
        "prlimit": ("", "", "[a-z]+=[0-9a-z:]+|verbose", 0),
        "env": ("i0v", "uC", "ignore-environment|null|debug|(?:unset|chdir)=.*|"
                "(?:block|default|ignore)-signal(?:=.*)?", 0),
        "sudo": ("AbEHknPS", "ugpCDRTrth", "askpass|background|preserve-env(?:=.*)?|set-home|"
                 "non-interactive|preserve-groups|stdin|reset-timestamp|"
                 "(?:user|group|prompt|close-from|chdir|chroot|role|type|host)=.*", 0),
        "doas": ("nL", "Cu", "", 0)}
    _RUNNERS.update(dict.fromkeys(("setarch", "linux32", "linux64", "i386", "i686", "x86_64"), (
        "BFILRSTXZ3v", "", "32bit|fdpic-funcptrs|short-inode|addr-compat-layout|addr-no-randomize|"
        "whole-seconds|sticky-timeouts|read-implies-exec|mmap-page-zero|3gb|4gb|uname-2.6|verbose", 0)))
    #: Those of them that take NAME=VALUE before the command, and of any name:
    #: "a.b=1" is one for them and none for the shell.
    _SETTERS = frozenset(("env", "sudo", "doas"))
    #: Others that run the command somewhere among their arguments. A table
    #: like this one is never whole; the help says so.
    _WITHIN = frozenset((
        "function", "coproc", "jobs", "find", "xargs", "screen", "flock", "busybox", "toybox",
        "setsid", "chroot", "unshare", "nsenter", "setpriv", "choom", "catchsegv", "runcon", "pkexec",
        "gosu", "su-exec", "setuidgid", "softlimit", "chpst", "cgexec", "numactl", "schedtool",
        "uname26", "pipesz", "start-stop-daemon", "daemonize", "systemd-run", "systemd-inhibit",
        "dbus-run-session", "dbus-launch", "ip", "firejail", "bwrap", "proot", "fakeroot",
        "fakechroot", "faketime", "eatmydata", "proxychains", "proxychains4", "tsocks", "torify",
        "strace", "ltrace", "valgrind", "perf", "gdb", "lldb", "rr", "stap", "rlwrap", "unbuffer",
        "xvfb-run", "tini", "dumb-init", "toolbox", "distrobox", "entr", "socat", "caffeinate",
        "arch", "sandbox-exec"))
    #: The program that loads another one, by whatever name the system has it.
    _LOADER = re.compile(r"ld(?:-[\w.+-]*)?\.so(?:\.\d+)*\Z")
    #: Words with a command after them.
    _BEFORE = frozenset(("if", "then", "elif", "else", "while", "until", "do", "!", "{"))
    _ASSIGNS = re.compile(r"[A-Za-z_]\w*(?:\[.*\])?\+?=")
    #: What env takes a command apart with, and what sudo starts a shell with.
    _SPLITS = re.compile(r"-[A-Za-z0-9]*S|--split-string")
    _LOGIN = re.compile(r"-[A-Za-z]*[is]|--(?:shell|login)")
    #: What only the shell can tell, wherever it stands in a word.
    _EXPANDS = re.compile(r"\$[\w?*@#!-]|[*?{\[~]")
    #: What makes another word of it, or two: "ev{al,}" is "eval ev", and
    #: "/bin/s[h]" is "/bin/sh". It can be any command.
    _MAKES = re.compile(r"[$*?\[]|\{[^{}]*(?:,|\.\.)|~[+-]")
    #: A word that is one variable; a program below somebody's home folder.
    _VARIABLE = re.compile(r'("?)\$(?:[A-Za-z_]\w*|[\d?*@#!-])\1\Z')
    _AT_HOME = re.compile(r"~[\w.-]*/[^$`*?\[\]{}!]*\Z")
    #: What looks like the "-c" of a shell and is a word of ``find``.
    _FINDS = re.compile(r"-(?:exec(?:dir)?|cnewer|cmin|ctime|context)\Z")
    #: The commands whose arguments are assignments.
    _SETS = frozenset(("export", "readonly"))

    def _again(self, words, middle):
        # no mark ends a "[[", neither "&&" nor a bracket, and no "]]" in quotes
        ends = [word for word in words if not isinstance(word, _Mark)
                and (word == "[[" or word.raw == "]]")]
        if ends[-1:] == ["[["] or self._twice(words[:-1] if middle else words):
            return True
        return any(self._runs_again(command, middle) for command in self._commands(words))

    @staticmethod
    def _twice(words):
        """Does a redirection end ``words`` whose target bash expands a second
        time, quotes or not, to see whether it is a number? ">&" is the only
        one of them."""
        return len(words) > 1 and words[-2] == ">" and words[-1] == "&" \
            and isinstance(words[-2], _Mark) and isinstance(words[-1], _Mark)

    def _runs_again(self, command, middle):
        while True:
            while command and (command[0] in self._BEFORE or self._ASSIGNS.match(command[0])):
                if middle and len(command) == 1 and command[0] not in self._BEFORE:
                    return True         # PS4, BASH_ENV, one that ``declare -i`` was said of
                del command[0]
            if not command:
                return False
            first, rest = command[0], command[1:]
            if first.startswith("-"):
                return True             # an option of what is not known here
            if self._fixed(first) or self._AT_HOME.match(first.raw):
                name = first.rsplit("/", 1)[-1]
                if name not in self._RUNNERS:
                    break
                at = self._behind(name, rest, middle)
                if at is None:
                    return True
                command = rest[at:]
            elif self._VARIABLE.match(first.raw):
                # what it holds is the affair of who set it; when that is
                # nothing, it is no word, and the next one is the command;
                # and it can be "sudo -u", with the command further on
                if self._among(command, middle):
                    return True
                command = rest
            else:
                return True
        if name in self._SETS and middle and rest and self._ASSIGNS.match(rest[-1]):
            return True
        if self._reads_again(name, rest, middle):
            return True
        return (name in self._WITHIN or self._LOADER.match(name) is not None) \
            and self._among(rest, middle)

    def _among(self, words, middle):
        """The command begins at one of ``words``, and which one that is, is
        not known. Is there one with which it reads its arguments again?"""
        for i, word in enumerate(words):
            name, rest = word.rsplit("/", 1)[-1], words[i + 1:]
            if self._reads_again(name, rest, middle) \
                    or name in self._SETTERS and self._runs_again(words[i:], middle):
                return True
            if self._VARIABLE.match(word.raw):
                # "$SHELL -c", "$ENV A="
                if any(self._RUNS.match(w) and not self._FINDS.match(w) for w in rest) \
                        or middle and rest and self._ASSIGNS.match(rest[-1]):
                    return True
            elif self._MAKES.search(word.raw) and not self._fixed(word):
                return True
        return False

    def _reads_again(self, name, rest, middle):
        """Does the program ``name`` with the arguments ``rest``?"""
        return name in self._AGAIN or name in self._COUNTS \
            or name in self._WITH and any(self._WITH[name].match(word) for word in rest) \
            or name in self._SHELLS and (self._script(rest, middle)
                                         or self._builtin(rest, middle)) \
            or name in self._OTHERS and any(self._RUNS.match(word) for word in rest) \
            or name == "env" and any(self._SPLITS.match(word) for word in rest) \
            or name in ("sudo", "doas") and any(self._LOGIN.match(word) for word in rest)

    #: Scripts of the system that are no more than the builtin of that name.
    _SCRIPTS = frozenset(("alias", "command", "getopts", "jobs", "read", "unset", "wait"))

    def _builtin(self, words, middle):
        """``words`` follow a shell. Does it run one of ``_SCRIPTS``, and does
        that read its arguments again?"""
        value = False
        for i, word in enumerate(words):
            if not value and not word.startswith(("-", "+")):
                return word.rsplit("/", 1)[-1] in self._SCRIPTS \
                    and self._runs_again(words[i:], middle)
            value = not value and word[:2] != "--" and ("o" in word or "O" in word)
        return False

    def _fixed(self, word):
        return word.known or word.raw == "[" or not self._EXPANDS.search(word.raw)

    def _behind(self, name, words, middle):
        """Where in ``words``, the arguments of one of ``_RUNNERS``, the
        command begins; None when that is not known."""
        flags, valued, longs, before = self._RUNNERS[name]
        longs, at = re.compile("--(?:%s)\\Z" % longs), 0
        if name == "setarch" and words and not words[0].startswith("-"):
            at = 1
        ended = False
        while at < len(words):
            word = words[at]
            if not self._fixed(word):
                return None             # an option, a value and a command, or nothing
            if name in self._SETTERS and "=" in word and (ended or not word.startswith("-")):
                # sudo goes on with options; a path with "=" is a command for
                # it and a variable for env; the name can be the value of BASH_ENV
                if "/" in word.split("=")[0] or middle and at == len(words) - 1:
                    return None
                at += 1
                continue
            if ended or not word.startswith("-"):
                break
            if middle and at == len(words) - 1 and "=" not in word:
                return None             # the name makes it another one
            at += 1
            if word == "--":
                ended = True
                continue
            if longs.match(word) or word == "-" and name == "env":
                continue
            for i, c in enumerate(word[1:] or "-", 2):
                if c in valued:
                    if i == len(word):  # the value is a word of its own
                        if not all(map(self._fixed, words[at:at + 1])):
                            return None
                        at += 1
                    break
                if c not in flags:
                    return None
        if not all(map(self._fixed, words[at:at + before])):
            return None
        return at + before

    def _apart(self, command):
        # as one word for ``eval`` a command ends where its text does
        return "eval " + self._quoted(command) if self._scan(command)[0] else command

    def tail(self, line):
        """The last word of ``line``, open quotes and all: ``(where it
        begins, what it says)``; None when that is not known without the
        shell."""
        state, words, _bare = self._scan(line)
        if state in ("?", "\\"):
            return None
        if not words or isinstance(words[-1], _Mark) or (not state and line[-1:] in (" ", "\t")):
            start, said, known = len(line), "", True
        else:
            start, said, known, _raw = words[-1]
        return (start, said) if known and self.whole(line[:start]) else None

    def literal(self, said):
        """What a text of the command line says when it is one word; None
        when it is not, or only the shell can tell."""
        state, words, _bare = self._scan(said)
        if state or len(words) != 1 or isinstance(words[0], _Mark) or not words[0][2]:
            return None
        return words[0][1]

    def in_home(self, said):
        """What the word ``said``, which begins with ``~/``, names in the home
        folder, "" for that folder itself; None when it is not one word, or
        only the shell can tell. More than one ``/`` there is as one, in
        quotes too: what follows is no full path."""
        rest = said[2:].lstrip("/")
        word = None if rest[:1].isspace() else self.literal(rest) if rest else ""
        return word and word.lstrip("/")

    def cd_of(self, command):
        """Where a ``cd`` goes: the text of the folder, "" for the user's
        home folder, "-" for the last one; None when ``command`` is no plain
        ``cd``."""
        command = command.strip()
        if command == "cd":
            return ""
        if command[:3] not in ("cd ", "cd\t"):
            return None
        said = command[3:].strip()
        if said[:3] == "-- ":
            said = said[3:].strip()
        if said == "~" or said[:2] == "~/":
            rest = self.in_home(said) if said[2:] else ""
            home = os.path.expanduser("~")
            return None if rest is None else os.path.join(home, rest) if rest else ""
        return self.literal(said) or None


def here(environ=None):
    """The shell ConNAV starts on this system."""
    environ = os.environ if environ is None else environ
    if _WINDOWS:
        program = environ.get("COMSPEC") or ""
        if not os.path.isabs(program) or os.path.basename(program).lower() != "cmd.exe":
            program = os.path.join(environ.get("SystemRoot") or "C:\\Windows", "System32",
                                   "cmd.exe")
        return CmdShell(program)
    program = environ.get("SHELL") or ""
    if not os.path.isabs(program) or os.path.basename(program) not in PosixShell.KNOWN:
        program = "/bin/sh"
    return PosixShell(program)

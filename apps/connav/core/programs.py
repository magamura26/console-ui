"""Other programs on a file: how a command of the user becomes an argv list,
and how the program is started.

A command is a template: ``"C:\\Program Files\\Vim\\gvim.exe" --remote {file}``.
It is split into its parts once, by the quotes in it, and only then the file
name takes the place of ``{file}`` inside its part. So a name arrives as one
argument whatever it holds. No shell reads the command: ``%NAME%``, ``$NAME``,
``*``, ``|`` and ``>`` in it are plain characters.

A file name always goes out as a full path, which on every system begins with
a character that no program takes for an option of its own (a drive letter,
``/`` before a folder); a ``--`` is the business of the template.

``find`` says which file a program name means, and a program is started by the
full path of that file. The system would also look into the current folder, on
Windows before anything else and elsewhere for an empty or relative part of
``PATH``, and that folder can have anybody's files in it. So ConNAV looks
itself, in the folders of ``PATH`` that are full paths and, on Windows, on this
machine. A program that is named with a path has to have the full one.

A batch file is not started: Windows runs those through ``cmd``, which reads
``&`` and ``%`` in a file name as its own. Many programs have one in ``PATH``
that only starts them (``bin\\code.cmd`` for ``Code.exe``). For a ``.cmd`` or
``.bat`` that was found in a folder of ``PATH``, and only for such a one, the
``.exe`` of the same name is taken when it lies in that folder or in the one
right above it. Nothing higher, beside or of another name is looked at.

What the system has for a file (``open_system``). Windows adds an ending to a
name that has none and then runs what it finds: "README" would start a
"README.bat" beside it. It also drops a dot or a space at the end of a name,
and takes some names for devices. ``openable`` refuses such paths.
"""
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

from . import engine as _engine
from . import places
from .shells import misread

__all__ = ["BadCommand", "NAMES", "NoProgram", "answer", "argv_of", "default", "find",
           "open_system", "named", "openable", "output", "plain", "split", "start", "system_ssh",
           "with_program"]

_WINDOWS = sys.platform == "win32"
_FIELD = re.compile(r"\{file\}|\{line\}")
#: What Windows can start without another program.
_RUNS = (".exe", ".com")
_BATCH = (".bat", ".cmd")
#: The programs a file dialog shows first, as its filters: None for every file.
PROGRAMS = [("*.exe;*.com",) * 2, ("*",) * 2] if _WINDOWS else None
#: The first part of a command, with its quotes, as ``split`` reads it.
_FIRST = re.compile(r'[ \t\r\n]*(?:"[^"]*"|[^ \t\r\n"])+' if _WINDOWS else
                    r"""[ \t\r\n]*(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^ \t\r\n'"\\])+""", re.DOTALL)
#: An ending as Windows sees it: one with a blank in it is none.
_ENDING = re.compile(r"\.[^\s.]+\Z")
#: The variables a command comes from when the user gave none, and the
#: program when they are empty too: ``(name, does it open its own window?)``.
NAMES = {"viewer": (("PAGER",), ("more", False) if _WINDOWS else ("less", False)),
         "editor": (("VISUAL", "EDITOR"), ("notepad", True) if _WINDOWS else ("vi", False))}


class BadCommand(ValueError):
    """The text is no command: empty, or a quote is not closed."""


class NoProgram(Exception):
    """The program cannot be started, or not on this file. ``why`` is
    "missing", "batch", "no_ending", "odd_name" or "own_rules" (an ssh that
    makes other arguments of those it gets: ``remote.Remote.terminal``)."""

    def __init__(self, name, why="missing"):
        super().__init__(name)
        self.name, self.why = name, why


def split(command):
    """The parts of a command template. Quotes keep a part together; on
    Windows only ``"``, and a backslash is a plain character there."""
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if _WINDOWS:
        lexer.escape, lexer.quotes = "", '"'
    try:
        parts = list(lexer)
    except ValueError as e:
        raise BadCommand(str(e))
    if not parts or not parts[0] or "\0" in command:
        raise BadCommand("no program")
    return parts


def named(command):
    """The program of a command template when it is named with its full path,
    else None."""
    try:
        name = split(command)[0]
    except BadCommand:
        return None
    return name if (_full(name) if _WINDOWS else name.startswith("/")) else None


def with_program(command, path):
    """The command template with the program ``path``, in quotes, in the place
    of the one it has. The rest of the text stays as it is."""
    quote = '"%s"' % path if _WINDOWS else "'%s'" % path.replace("'", "'\"'\"'")
    first = _FIRST.match(command)
    return quote + (command[first.end():] if first else "")


def argv_of(command, path, line=None):
    """The argv list for the file ``path``: ``{file}`` and ``{line}`` in the
    parts of the template replaced in one step, so what the name holds is not
    looked at again; the path at the end when no part has ``{file}``."""
    parts = split(command)
    given = {"{file}": path, "{line}": str(line or 1)}
    out = parts[:1] + [_FIELD.sub(lambda m: given[m.group()], part) for part in parts[1:]]
    if not any("{file}" in part for part in parts[1:]):
        out.append(path)
    return out


def default(which):
    """``(command, own window)`` for "viewer" or "editor" when the user gave
    no command."""
    names, last = NAMES[which]
    for name in names:
        said = os.environ.get(name, "").strip()
        if said:
            try:
                split(said)
            except BadCommand:
                continue
            return said, False
    return last


def _is_file(engine, core, path):
    """Is there a file at a full path, on POSIX one that can be run? Asks
    the engine; and one that Windows would take for another is none."""
    if misread(path):
        return False
    try:
        at = core.loc_local(path)
        # /usr/bin is full of links; one that leads to a server is an error
        row = engine.stat(at, follow=not _WINDOWS)
        if _WINDOWS and (row[4] or 0) & places.LINK:
            try:
                engine.stat(at, follow=True)
            except core.EngineError as e:
                if e.code == "network-link":
                    return False            # a start would go there
                # the programs of the store are links of a kind of their own
    except (core.EngineError, UnicodeError, ValueError):
        return False
    return not (row[4] or 0) & places.DIR and (_WINDOWS or bool((row[3] or 0) & 0o111))


def _full(path):
    """Does a Windows path name its drive or server?"""
    return bool(re.match(r"[A-Za-z]:[\\/]|\\\\[^\\/]", path))


def _folders(engine, core):
    """The folders of ``PATH`` that are full paths, on Windows those on this
    machine: nobody typed or picked a server that is in there."""
    if not _WINDOWS:
        return [f for f in os.environ.get("PATH", os.defpath).split(":") if f.startswith("/")]
    out = []
    for folder in os.environ.get("PATH", "").split(";"):
        folder = folder.strip().strip('"')
        try:
            if _full(folder) and not places.on_server(engine, core, core.loc_local(folder)):
                out.append(os.path.normpath(folder))
        except (core.EngineError, UnicodeError, ValueError):
            pass
    return out


def find(engine, name):
    """The full path of the program ``name``, as it can be started. Raises
    ``NoProgram``. Waits for the disk."""
    core = _engine.load()
    if not _WINDOWS:
        paths = [name] if "/" in name else [os.path.join(f, name) for f in _folders(engine, core)]
        for path in paths:
            if path.startswith("/") and _is_file(engine, core, path):
                return path
        raise NoProgram(name)
    ends = _RUNS + _BATCH
    given = bool(re.search(r"[\\/:]", name))
    if given:
        if not _full(name):
            raise NoProgram(name)
        plain(name)
        stems = [name]
    else:
        stems = [f.rstrip("\\/") + "\\" + name for f in _folders(engine, core)]
    for stem in stems:
        own = os.path.splitext(stem)[1].lower() in ends
        for path in [stem] if own else [stem + end for end in ends]:
            if _is_file(engine, core, path):
                if not path.lower().endswith(_BATCH):
                    return path
                if given:
                    raise NoProgram(name, "batch")
                return _behind(engine, core, path)
    raise NoProgram(name)


def system_ssh(engine):
    """The full path of the ssh that comes with Windows, an optional feature of
    it, or None: it is not there, or this is not Windows. The system folder is
    what the system says (``GetSystemDirectoryW``), not ``SystemRoot`` or
    ``PATH``, which are the word of whoever started ConNAV. Waits for the
    disk."""
    core = _engine.load()
    folder = core.system_folder()
    path = None if folder is None else os.path.join(folder, "OpenSSH", "ssh.exe")
    return path if path is not None and _is_file(engine, core, path) else None


def _behind(engine, core, batch):
    """The program a batch file out of ``PATH`` stands for; see the module
    text for the rule."""
    folder, name = os.path.split(os.path.splitext(batch)[0])
    for at in (folder, os.path.dirname(folder)):
        path = os.path.join(at, name + ".exe")
        if _is_file(engine, core, path):
            return path
    raise NoProgram(batch, "batch")


def plain(path):
    """Raise ``NoProgram`` when a program that opens ``path``, or a plain open,
    gets another file on Windows, or a device."""
    if misread(path):
        raise NoProgram(os.path.basename(path), "odd_name")


def openable(path):
    """Raise ``NoProgram`` when Windows would give another file than ``path``
    to a program, or run one."""
    if not _WINDOWS:
        return
    name = os.path.basename(path)
    plain(path)
    if not _ENDING.search(name):
        raise NoProgram(name, "no_ending")


def check(engine, path):
    """Raise ``NoProgram`` when ``path``, which ``find`` gave, is no program of
    that place any more: right before the start, on a worker."""
    if not _is_file(engine, _engine.load(), path):
        raise NoProgram(path)


def start(argv):
    """Start a program that opens a window of its own; the ``Popen``. ConNAV
    shares no terminal with it. A thread waits for its end, so nothing of it
    stays behind, whether anybody asks for it or not. Raises ``OSError``."""
    if _WINDOWS:
        proc = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        null = subprocess.DEVNULL
        proc = subprocess.Popen(argv, stdin=null, stdout=null, stderr=null,
                                start_new_session=True)
    threading.Thread(target=proc.wait, name="connav-program", daemon=True).start()
    return proc


def output(shell, command, folder, most, seconds, stop):
    """What ``command``, a line for ``shell`` (``core.shells``), writes when it
    runs in ``folder``, a ``places.Here``: ``(bytes, are they all?, exit
    status)``. It has no input and no window, and what it says to its error output is dropped. It
    is ended after ``most`` bytes, after ``seconds``, or when ``stop()`` is
    True. Waits. Raises ``OSError``."""
    if not isinstance(folder, places.Here):
        raise TypeError("a folder nobody looked at")
    env, null = dict(os.environ), subprocess.DEVNULL
    env.update((name, value) for name, value in shell.env("", os.environ).items()
               if name in ("PATH", "NoDefaultCurrentDirectoryInExePath"))
    if _WINDOWS:
        proc = subprocess.Popen('"%s" /d /v:off /e:on /s /c "%s"' % (shell.program, command),
                                executable=shell.program, stdin=null, stdout=subprocess.PIPE,
                                stderr=null, cwd=folder, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        proc = subprocess.Popen([shell.program, "-c", command], stdin=null, stdout=subprocess.PIPE,
                                stderr=null, cwd=folder, env=env, start_new_session=True)
    return _written(proc, most, seconds, stop)


def answer(argv, most, seconds):
    """What the program ``argv`` writes, as ``output`` gives it: ``(bytes, are
    they all?, exit status)``. ``argv`` is a list with the full path of the
    program first (``find``); no shell reads it. The program has no input and
    no window, the folder and the environment of ConNAV, and what it says to
    its error output is dropped. It is ended after ``most`` bytes, after
    ``seconds``, or 5 seconds after it wrote its last byte. Waits. Raises
    ``OSError``."""
    null = subprocess.DEVNULL
    if _WINDOWS:
        proc = subprocess.Popen(argv, stdin=null, stdout=subprocess.PIPE, stderr=null,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        proc = subprocess.Popen(argv, stdin=null, stdout=subprocess.PIPE, stderr=null,
                                start_new_session=True)
    return _written(proc, most, seconds, lambda: False)


def _written(proc, most, seconds, stop):
    """What ``proc`` writes into its pipe: see ``output``. Its end is waited
    for here, also after it was ended."""
    out, size, end = [], [0], threading.Event()

    def read():
        # a program that the command left behind can keep the pipe open
        with proc.stdout as pipe:
            while size[0] <= most:
                data = pipe.read1(1 << 16)
                if not data:
                    break
                out.append(data)
                size[0] += len(data)
        end.set()

    try:
        threading.Thread(target=read, name="connav-output", daemon=True).start()
    except BaseException:
        _end(proc)                      # nobody reads it
        proc.stdout.close()
        proc.wait()
        raise
    until = time.monotonic() + seconds
    while not end.wait(0.05) and not stop() and time.monotonic() < until:
        pass
    whole = end.is_set() and size[0] <= most
    if not whole:
        _end(proc)
    try:
        status = proc.wait(5)
    except subprocess.TimeoutExpired:
        status, whole = None, False
        _end(proc)
        # as in ``start``: nothing of it stays behind, whenever it ends
        threading.Thread(target=proc.wait, name="connav-program", daemon=True).start()
    return b"".join(list(out))[:most], whole, status


def _end(proc):
    """End a command that was started here, with all that it started."""
    try:
        if _WINDOWS:
            tool = os.path.join(os.environ.get("SystemRoot") or "C:\\Windows", "System32", "taskkill.exe")
            subprocess.run([tool, "/pid", str(proc.pid), "/t", "/f"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass                            # it has ended


def open_system(path):
    """Open ``path`` with what the system has for it. The ``Popen`` of the
    program that hands it over, or None. Raises ``OSError`` and
    ``NoProgram``. Waits for the disk."""
    if _WINDOWS:
        openable(path)
        os.startfile(path)
        return None
    return start([find(_engine.get(), "xdg-open"), path])

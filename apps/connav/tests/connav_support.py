"""What the ConNAV tests share. Not a test module.

The tests are ``unittest.TestCase`` classes, so they run under pytest and
under ``python -m unittest discover -s apps/connav/tests`` (a system without
pytest). They need the engine: ``tools/build-connav.ps1`` or ``.sh``.
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
import weakref
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
for _p in (os.path.join(REPO, "tests"), REPO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

os.environ.pop("CONUI_LANG", None)      # the tests are in English, whoever runs them

from apps.connav.core import engine  # noqa: E402

WINDOWS = sys.platform == "win32"
LIMIT = 30.0                            # seconds anything may take before a test gives up

core = engine.load()


class Pipe:
    """A named pipe of this test, for Windows: a file system name that is no
    file. ``opened()``: did anybody open it since ``make()``? A link to
    ``name`` is made before that: Python looks at what a new link leads to.
    A service does not count: a virus scanner opens every new link by itself.
    There are some more of the same name, so that it is in nobody's way."""

    def __init__(self):
        import ctypes
        self._ctypes = ctypes
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateNamedPipeW.restype = ctypes.c_void_p
        self.name = "\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex()
        self._pipes, self._seen = [], False

    def make(self):
        # both ways, and a call that does not wait
        for _ in range(4):
            pipe = self._ctypes.c_void_p(self._api.CreateNamedPipeW(
                self.name, 3, 1, 4, 512, 512, 0, None))
            self._pipes.append(pipe)
            self._api.ConnectNamedPipe(pipe, None)

    def opened(self):
        number = self._ctypes.c_ulong
        for pipe in self._pipes:
            # "still listening" (536) until somebody opened it
            if not self._api.ConnectNamedPipe(pipe, None) and self._ctypes.get_last_error() == 536:
                continue
            who, where = number(0), number(1)
            self._api.GetNamedPipeClientProcessId(pipe, self._ctypes.byref(who))
            self._api.GetNamedPipeClientSessionId(pipe, self._ctypes.byref(where))
            self._seen = self._seen or who.value == os.getpid() or where.value != 0
            self._api.DisconnectNamedPipe(pipe)
            self._api.ConnectNamedPipe(pipe, None)
        return self._seen

    def close(self):
        for pipe in self._pipes:
            self._api.CloseHandle(pipe)

#: The home folder of whoever runs the tests. Nothing here writes in it.
REAL_HOME = os.path.realpath(os.path.expanduser("~"))
_HOMES = ("HOME", "USERPROFILE") if WINDOWS else ("HOME",)
_SHELLS = {"sh", "bash", "dash", "ash", "ksh", "mksh", "zsh", "fish", "csh", "tcsh", "cmd",
           "powershell", "pwsh"}
#: Folders of Windows where a shell of the sh family is the one of WSL.
_WSL_PLACES = {"system32", "syswow64", "windowsapps"}


class RealHome(AssertionError):
    """A test started a shell that would use the files of the user."""


def _program(word):
    """The name of a program, in small letters, without its folder and ending."""
    name = os.path.basename(os.fsdecode(word)).lower()
    stem, ending = os.path.splitext(name)
    return stem if ending in (".exe", ".com", ".cmd", ".bat") else name


def starts_wsl(program):
    """Does ``program`` start WSL? A shell there has the home folder that the
    user has there, whatever the environment of the test says. A shell of the sh
    family that is named without its folder counts: Windows looks for it in
    ``System32`` before it looks in ``PATH``."""
    name, program = _program(program), os.fsdecode(program)
    if not WINDOWS:
        return False
    if name.startswith("wsl"):
        return True
    if name not in _SHELLS - {"cmd", "powershell", "pwsh"}:
        return False
    at = os.path.normcase(os.path.abspath(program)).split("\\")
    return not os.path.dirname(program) or not _WSL_PLACES.isdisjoint(at[:-1])


def safe_shell(name="bash"):
    """The path of the shell ``name`` of the sh family that a test can start, or
    None: there is none, or it is the one of WSL."""
    at = shutil.which(name)
    return None if at is None or starts_wsl(at) else at


def own_shell(argv, env=None):
    """``RealHome`` when ``argv`` is a shell whose home folder is that of the
    user, or that keeps its history anywhere but in a file it was given: an
    interactive bash without ``HISTFILE`` writes ``~/.bash_history``. ``env``:
    its whole environment, None for that of this process. A shell of WSL
    always has the home folder of the user: see ``starts_wsl``."""
    env = os.environ if env is None else env
    argv = [argv] if isinstance(argv, (str, bytes)) else list(argv)
    if [_program(word) for word in argv[:1]] != ["env"]:
        del argv[1:]                    # env starts what is among its arguments
    for word in filter(starts_wsl, argv):
        raise RealHome("%s starts WSL, with the real home folder there" % os.fsdecode(word))
    names = [_program(word) for word in argv]
    name = next((name for name in names if name in _SHELLS), None)
    if name is None:
        return
    for key in _HOMES:
        home = env.get(key)
        if not home or os.path.realpath(home) == REAL_HOME:
            raise RealHome("%s runs with the real %s" % (name, key))
    if WINDOWS:
        return                          # cmd keeps its history in memory
    history = env.get("HISTFILE")
    if not history or os.path.join(os.path.realpath(history), "").startswith(
            os.path.join(REAL_HOME, "")):
        raise RealHome("%s has no HISTFILE of its own" % name)


def own_home(test, folder):
    """From now on until ``test`` ends the shells it starts have ``folder``
    as home folder and keep their history there."""
    values = dict.fromkeys(_HOMES, folder)
    values.update(HISTFILE=os.path.join(folder, "history"), ENV=None, BASH_ENV=None,
                  INPUTRC=None, ZDOTDIR=None)
    patch = mock.patch.dict(os.environ)
    patch.start()
    test.addCleanup(patch.stop)
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _guard():
    """Every way a test can start a shell goes through ``own_shell``. What
    a program starts that a test started is not seen here: it has the
    environment of the test."""
    system = os.system

    def by_system(command):
        own_shell("cmd" if WINDOWS else "sh")
        return system(command)

    def wrapped(call, name):
        def start(*args, **kw):
            # spawnv(mode, file, args), spawnl(mode, file, arg, ...), and
            # with an "e" the environment at the end; posix_spawn(file, args, env)
            if name.startswith("posix_spawn"):
                file, argv, env = (list(args) + [kw.get("env")])[:3]
            else:
                file, argv = args[1], list(args[2:])
                env = argv.pop() if "e" in name[5:] else None
                argv = argv[0] if "v" in name[5:] else argv
            own_shell([file] + list(argv)[1:], env)
            return call(*args, **kw)
        return start

    os.system = by_system
    for name in dir(os):
        if name.startswith(("spawn", "posix_spawn")):
            setattr(os, name, wrapped(getattr(os, name), name))
    popen = subprocess.Popen.__init__

    def started(self, args, *more, **kw):
        # "env" is the eleventh parameter; nobody gives it by its place
        own_shell("cmd" if kw.get("shell") and WINDOWS else "sh" if kw.get("shell") else args,
                  kw.get("env"))
        popen(self, args, *more, **kw)

    subprocess.Popen.__init__ = started
    if WINDOWS:
        from console_ui import _conpty
        spawn = _conpty._spawn

        def spawned(argv, w, h, cwd, env):
            full = dict(os.environ)
            for key, value in (env or {}).items():
                full.pop(key, None) if value is None else full.update({key: value})
            own_shell(argv or ["cmd.exe"], full)
            return spawn(argv, w, h, cwd, env)

        _conpty._spawn = spawned
    else:
        from console_ui import ptyproc
        spawn = ptyproc.spawn

        def spawned(argv, cols=80, rows=24, env=None, cwd=None):
            own_shell(argv, env)
            return spawn(argv, cols, rows, env=env, cwd=cwd)

        ptyproc.spawn = spawned


_guard()


def run(*args, **env):
    """``python -m apps.connav`` with ``args``: (exit code, stdout, stderr)."""
    full = dict(os.environ)
    full.update(env)
    full["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([sys.executable, "-m", "apps.connav"] + list(args), cwd=REPO, env=full,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def settle(src, until=None):
    """Poll ``src`` until the engine has nothing more for it (or ``until()``
    holds); how often ``poll()`` had news."""
    end = time.monotonic() + LIMIT
    n = 0
    while (src.loading or getattr(src, "busy", False)) if until is None else not until():
        if time.monotonic() > end:
            raise AssertionError("the engine did not finish")
        if src.poll():
            n += 1
        else:
            time.sleep(0.001)
    if until is None and src.poll():
        n += 1
    return n


def patient(call, *args):
    """A file call of the test's own (``os.replace``), tried again while
    Windows refuses it. A virus scanner that looks at a file which was
    just written keeps it open for a moment, and a replace then fails
    with "access is denied": about one in two hundred did, with no engine
    in the process. What stays refused is raised after ``LIMIT``."""
    end = time.monotonic() + LIMIT
    while True:
        try:
            return call(*args)
        except PermissionError:
            if not WINDOWS or time.monotonic() > end:
                raise
            time.sleep(0.02)


def idle(limit=LIMIT):
    """Wait until no engine thread is left; False when some stay."""
    end = time.monotonic() + limit
    while core.Engine.threads():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


def names(src):
    return [src.row(i)[0] for i in range(src.count())]


def handles():
    """How many handles (Windows) or descriptors the process holds."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetProcessHandleCount.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        n = wintypes.DWORD()
        if not k32.GetProcessHandleCount(k32.GetCurrentProcess(), ctypes.byref(n)):
            raise ctypes.WinError(ctypes.get_last_error())
        return n.value
    return len(os.listdir("/proc/self/fd"))


class Timer(object):
    """A timer of ``FakeApp``. Like the handle of a real ``App`` it does not
    hold its app."""

    def __init__(self, app, secs, fn):
        self._app, self.secs, self.fn = weakref.ref(app), secs, fn
        self.due = time.monotonic() + secs
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        app = self._app()
        if app is not None and self in app.timers:
            app.timers.remove(self)


class FakeApp(object):
    """The two things a ``Pump`` needs of an ``App``: ``call_every`` and
    ``invalidate``. ``spin`` runs the timers that are due."""

    def __init__(self):
        self.timers = []
        self.draws = 0

    def call_every(self, secs, fn, *args):
        t = Timer(self, secs, lambda: fn(*args))
        self.timers.append(t)
        return t

    def invalidate(self, now=False):
        self.draws += 1

    def spin(self, until, limit=LIMIT):
        """Run due timers until ``until()`` holds; False when it never did."""
        end = time.monotonic() + limit
        while not until():
            if time.monotonic() > end:
                return False
            now = time.monotonic()
            for t in list(self.timers):
                if not t.cancelled and t.due <= now:
                    t.due = now + t.secs
                    t.fn()
            time.sleep(0.001)
        return True


def _leads_on(path):
    """Is ``path`` a link of any kind? Asks for the entry itself."""
    st = os.lstat(path)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _take_away(path, links):
    """Remove the links at and below ``path``, or with ``links`` false all of
    it. What cannot be removed now stays."""
    try:
        if _leads_on(path):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)          # a junction
            return
        folder = stat.S_ISDIR(os.lstat(path).st_mode)
        if not links and (folder or WINDOWS):
            os.chmod(path, 0o700)       # it is no link; for Windows, its read-only mark
    except OSError:
        return
    try:
        if folder:
            for name in os.listdir(path):
                _take_away(os.path.join(path, name), links)
        if not links:
            (os.rmdir if folder else os.unlink)(path)
    except OSError:
        pass


def remove_tree(top):
    """Remove the folder ``top`` of a test: first every link in it, each by
    itself, then the rest. A link of a test can lead to the pipes of the
    machine, so nothing here goes through one, and no access list is
    changed."""
    _take_away(top, True)
    _take_away(top, False)


class Tree(unittest.TestCase):
    """A test with a folder of its own, removed afterwards."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-"))
        self.addCleanup(self._remove)
        self.engine = engine.get()

    def _remove(self):
        # a program that is ending still holds the folder it was started in
        end = time.monotonic() + 5.0
        remove_tree(self.dir)
        while os.path.lexists(self.dir) and time.monotonic() < end:
            time.sleep(0.02)
            remove_tree(self.dir)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def loc(self, *parts):
        return core.loc_local(self.path(*parts))

    def file(self, name, size=0, mtime=None, data=None):
        with open(self.path(name), "wb") as f:
            f.write(b"x" * size if data is None else data)
        if mtime is not None:
            os.utime(self.path(name), ns=(mtime, mtime))
        return self.path(name)

    def folder(self, name, mtime=None):
        os.mkdir(self.path(name))
        if mtime is not None:
            os.utime(self.path(name), ns=(mtime, mtime))
        return self.path(name)

    def link(self, target, name, isdir=False):
        """A symbolic link; False where the system does not let us make one."""
        try:
            os.symlink(target, self.path(name), target_is_directory=isdir)
        except (OSError, NotImplementedError):
            return False
        return True

    def device_link(self, *parts):
        """A folder link whose text is the device form of a pipe that nobody
        made; the text. Skips the test where this user may make no such
        link."""
        held = "\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex()
        if not self.link(held, os.path.join(*parts), True):
            self.skipTest("no symbolic links here")
        return held

    def source(self, *parts, **kw):
        """A settled ``ListingSource`` of the folder (or of one below it),
        closed at the end of the test."""
        kw.setdefault("check_every", None)
        src = engine.ListingSource(self.loc(*parts), engine=self.engine, **kw)
        self.addCleanup(src.close)
        settle(src)
        return src

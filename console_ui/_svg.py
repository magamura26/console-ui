"""SVG files, drawn by a helper process (``_svg_helper.py``).

A file from anywhere goes through a lot of compiled code. That it is bounded
there makes a refusal quick; that it is another process makes sure that a file
costs one picture and never the app. The module ``console_ui_svg`` is not
loaded here: the app looks where it is, and the helper loads it and says which
interface it has.

Life. The helper starts with the first SVG, and there is one for the whole app.
It ends IDLE_SECONDS after its last picture, with the app, at the end of the
time of a drawing, and past ``MEMORY`` or by a crash of its own; the next SVG
starts another one. A job object ends it with the app on Windows. Elsewhere it
ends itself when its stdin does, which is when the app is gone.

Threads. Each helper has one thread here, which starts it, talks to it and
waits for it. A caller waits for that thread and never for a pipe, and no
longer than its own deadline: then it ends the helper and goes. One that is
still starting it leaves alone, for the next picture.
"""
import atexit
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from importlib.util import find_spec

from . import _svg_helper as wire
from ._svg_helper import MEMORY, REASONS

#: Seconds without a picture after which the helper ends. Somebody who looks at
#: one SVG after the other has the next one at once, and nobody else pays.
IDLE_SECONDS = 300.0
#: Seconds the helper may take to start, and one drawing whoever waits for it.
START_SECONDS = 20.0
MAX_SECONDS = 30.0
#: A caller that has less time than this draws a frame. It does not wait for a
#: start, which takes longer; the helper starts beside it.
FRAME_SECONDS = 1.0
#: ``MAX_BYTES`` and ``MAX_PIXELS`` in ``rust/conui-svg/src/lib.rs``.
MAX_BYTES = 8 << 20
MAX_PIXELS = 16_000_000

NOT_DRAWN, LATE = REASONS[wire.UNKNOWN - 1], REASONS[wire.LATE - 1]
TOO_LONG_A_FILE = "SVG is past a bound: more than 8 MiB"
NO_MODULE = "SVG needs the module console-ui-svg"
BROKEN = "the module console-ui-svg does not work"
OTHER = NO_MODULE + " with interface %d, the one here has %d"
NO_PROCESS = "SVG needs to start a helper process, which is not possible here"
STARTING = "the helper process for SVG is still starting"

_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_svg_helper.py")
#: python, pythonw.exe, python3.14t, pypy3; not pythonservice.exe
_PYTHON = re.compile(r"(python|pypy)w?[\d.]*\w{0,3}(-intel64)?(\.exe)?", re.I)
#: The clock of IDLE_SECONDS, for the tests.
_clock = time.monotonic
#: What ``ask`` answers when the helper had ended before it got the request.
_GONE = object()


def _python():
    """The interpreter to start, or None. A program with an interpreter inside
    names itself there: that would start the app once more."""
    path = sys.executable
    if os.name == "nt":
        # python.exe of a virtual environment only starts this one, as a child
        path = getattr(sys, "_base_executable", None) or path
    if not path or getattr(sys, "frozen", False) or not os.path.isabs(path) \
            or not _PYTHON.fullmatch(os.path.basename(path)) or not os.path.isfile(_HELPER):
        return None
    return path


def _find():
    """``(path of the module, "")``, or ``(None, why there is none)``. Loads
    nothing."""
    try:
        spec = find_spec("console_ui_svg")
        path = spec and spec.origin
        if spec is None:
            return None, NO_MODULE
        if not path or not os.path.isabs(path) or not os.path.isfile(path):
            return None, BROKEN
    except (KeyboardInterrupt, SystemExit):
        raise
    except ImportError:
        return None, NO_MODULE
    except BaseException:
        return None, BROKEN
    return (path, "") if _python() else (None, NO_PROCESS)


def missing():
    """Why no SVG can be drawn here, or ``""``. Does not start anything."""
    return _find()[1]


def _place():
    """The working folder and the environment of the helper."""
    if os.name == "nt":
        import ctypes
        name = ctypes.create_unicode_buffer(260)
        # from the system, not from a variable: Python before 3.11 needs it
        if not 0 < ctypes.WinDLL("kernel32").GetSystemWindowsDirectoryW(name, 260) < 260:
            raise OSError("no Windows folder")
        return name.value, {"SYSTEMROOT": name.value}
    # an interpreter with a shared library may be found by these alone
    return "/", {k: os.environ[k] for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
                 if k in os.environ}


class _Request:
    def __init__(self, data, size, part, seconds):
        self.data, self.part, self.seconds = data, part, seconds
        self.kind = wire.OWN if size is None else wire.BOX if part is None else wire.PART
        self.size = (0, 0) if size is None else tuple(min(max(1, int(n)), 1 << 30) for n in size)
        self.done, self.answer = threading.Event(), NOT_DRAWN

    def head(self, number):
        return wire.REQUEST.pack(wire.ASK, number, self.kind, *self.size, len(self.data),
                                 *(self.part or (0.0,) * 4), self.seconds)

    def fits(self, w, h):
        """Is that a size this request can be answered with?"""
        if self.kind == wire.PART and (w, h) != self.size:
            return False
        if self.kind == wire.BOX and (w > self.size[0] or h > self.size[1]):
            return False
        return 0 < w and 0 < h and w * h <= MAX_PIXELS


class _Bad(Exception):
    """The helper said what it must not say, or nothing."""


class _Helper:
    """One process and the thread that talks to it."""

    def __init__(self, module, abi):
        self.module, self.abi = module, abi
        #: Guards what follows. The thread waits on it for the next request.
        self.changed = threading.Condition()
        self.request = self.process = self.job = None
        self.ready = self.ended = False
        self.killed = False
        self.apps = []                  # they draw again when it is ready
        self.said = NO_PROCESS          # to a request that was never sent
        self.count = 0
        self.thread = threading.Thread(target=self._run, name="conui-svg", daemon=True)
        self.thread.start()

    # -- the callers -------------------------------------------------------- #
    def ask(self, request, end):
        with self.changed:
            if self.ended:
                return _GONE
            self.request = request
            self.changed.notify_all()
        try:
            late = not request.done.wait(max(0.0, end - time.monotonic()))
        except BaseException:           # Ctrl-C: nobody waits for it any more
            self._leave(request)
            raise
        if late:
            return self._leave(request)
        if request.answer == LATE:
            # The helper said it, and what it began goes on in there.
            self.end()
        return request.answer

    def _leave(self, request):
        """Nobody waits for ``request`` any more. That ends a helper which has
        it. One that still starts has not: START_SECONDS is its time, and the
        next picture finds it ready."""
        with self.changed:
            if not self.ready and not self.ended:
                self.request = None
                return STARTING
        self.end()
        return LATE

    def tell(self, app):
        """Have ``app`` draw another frame as soon as this helper is ready."""
        with self.changed:
            if self.ended or app in self.apps:
                return
            if not self.ready:
                self.apps.append(app)
                return
        app.post(app.invalidate)

    def end(self):
        """End the process, whatever it does. Any thread, any number of times."""
        with self.changed:
            self.ended = True
            job, self.job = self.job, None
            self.apps = []
            # Once, and in here: nobody asks how the process ended before this,
            # so its number, which is that of its group too, is still its own.
            if self.process is not None and not self.killed:
                self.killed = True
                _kill(self.process)
            self.changed.notify_all()
        if job is not None:
            _close(job)

    # -- the thread ---------------------------------------------------------- #
    def _run(self):
        request = None
        late = threading.Timer(START_SECONDS, self.end)
        late.daemon = True
        try:
            late.start()
            self._start()
            self._hello()
            late.cancel()
            while True:
                request = self._next()
                if request is None:
                    return
                request.answer = self._talk(request)
                with self.changed:
                    self.request = None
                request.done.set()
                request = None
        except Exception:
            # The pipes, the process or its answers. The caller gets the text
            # that its request has, or that nothing could be started.
            pass
        finally:
            late.cancel()
            self.end()
            with self.changed:
                waiting, self.request = self.request, None
            self._release()
            if waiting is not None:
                if request is None:     # it was not sent
                    waiting.answer = _GONE if self.ready else self.said
                waiting.done.set()

    def _start(self):
        folder, variables = _place()
        # Neither gets a Ctrl-C of the terminal. No console, not a hidden one:
        # that would be a second process.
        more = {"creationflags": subprocess.DETACHED_PROCESS} if os.name == "nt" else \
            {"start_new_session": True}
        process = subprocess.Popen(
            [_python(), "-I", "-S", "-B", "-X", "utf8", _HELPER, self.module],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, close_fds=True, shell=False, cwd=folder, env=variables, **more)
        with self.changed:
            self.process = process
            ended = self.ended
        if ended:
            raise _Bad
        if os.name != "nt":
            os.set_blocking(process.stdin.fileno(), False)
        else:
            from . import _conpty
            # What cannot run as one process has no place here: a launcher
            # that starts the interpreter as another one fails with that.
            job = _conpty._job(int(process._handle), MEMORY, 1)
            if not job:                 # no bound, no drawing
                raise _Bad
            with self.changed:
                if not self.ended:
                    self.job, job = job, None
            if job:
                _close(job)
                raise _Bad

    def _hello(self):
        _number, code, abi, pid, *_rest = self._reply(0)
        if pid != self.process.pid:
            pass                        # started by the one that was started here
        elif code == wire.BROKEN:
            self.said = BROKEN
        elif code == wire.READY and abi != self.abi:
            self.said = OTHER % (self.abi, abi)
        elif code == wire.READY and not self._more():
            with self.changed:
                self.ready = True
                apps, self.apps = self.apps, []
            for app in apps:
                try:
                    app.post(app.invalidate)
                except Exception:       # it has ended
                    pass
            return
        raise _Bad

    def _next(self):
        """The next request, or None after IDLE_SECONDS and when it is over."""
        with self.changed:
            since = _clock()
            while not self.ended:
                if self.request is not None:
                    return self.request
                left = since + IDLE_SECONDS - _clock()
                if left <= 0:
                    self.ended = True
                    break
                self.changed.wait(left)
        return None

    def _talk(self, request):
        """The answer to one request. Raises what ends this helper."""
        # Did it end, or say something nobody asked for, since the last one?
        # Its end is something to read too.
        request.answer = _GONE
        if self._more():
            raise _Bad
        request.answer = NOT_DRAWN
        self.count += 1
        try:
            self._write(request.head(self.count))
            self._write(request.data)
            _number, code, w, h, flags, own_w, own_h = self._reply(self.count)
            if code == 0:
                if not (request.fits(w, h) and flags <= 3
                        and 0 < own_w < math.inf and 0 < own_h < math.inf):
                    raise _Bad
                said = (w, h, self._read(w * h * 4), own_w, own_h,
                        bool(flags & wire.NO_TEXT), bool(flags & wire.NO_PICTURES))
            elif 1 <= code <= len(REASONS):
                said = REASONS[code - 1]
                if code == wire.DAMAGED and w:
                    said += " at %d:%d" % (w, h)
            else:
                raise _Bad
            if self._more():
                raise _Bad
            return said
        except MemoryError:             # here, for the pixels
            raise _Bad from None

    def _write(self, data):
        view = memoryview(data)
        while view:
            if os.name != "nt":
                self._wait(self.process.stdin)
            # None: no room after all
            view = view[self.process.stdin.write(view) or 0:]

    def _read(self, count):
        data = bytearray(count)
        view = memoryview(data)
        while view:
            if os.name != "nt":
                self._wait(self.process.stdout)
            got = self.process.stdout.readinto(view)
            if not got:
                raise _Bad
            view = view[got:]
        return bytes(data)

    def _wait(self, pipe):
        """Until ``pipe`` can be used. A pipe ends with the last process that
        holds it, and on POSIX one that the helper started and that left its
        group is not ended with it: no thread is to wait for that."""
        import select
        poll = select.poll()
        poll.register(pipe, select.POLLOUT if pipe is self.process.stdin else select.POLLIN)
        while not poll.poll(500):
            if self.ended:
                raise _Bad

    def _reply(self, number):
        head = wire.REPLY.unpack(self._read(wire.REPLY.size))
        if head[0] != wire.ANSWER or head[1] != number:
            raise _Bad
        return head[1:]

    def _more(self):
        """Is there something to read, although nothing is expected?"""
        if os.name == "nt":
            import _winapi
            import msvcrt
            return _winapi.PeekNamedPipe(msvcrt.get_osfhandle(self.process.stdout.fileno()), 0)[0] > 0
        import select
        poll = select.poll()
        poll.register(self.process.stdout, select.POLLIN)
        return bool(poll.poll(0))

    def _release(self):
        process = self.process
        if process is None:
            return
        try:
            process.wait(MAX_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        for pipe in (process.stdin, process.stdout):
            try:
                pipe.close()
            except OSError:
                pass


def _close(job):
    import _winapi
    _winapi.CloseHandle(job)


def _kill(process):
    """End ``process``; on POSIX with what it started, on Windows the job does
    that."""
    try:
        if os.name == "nt":
            process.kill()
        elif process.returncode is None:
            # it was started as the first of a session and a group of its own
            os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
#: One request at a time, and the helper it goes to. ``_changing`` is held for a
#: moment only, also by the thread of the user interface.
_turn, _changing = threading.Lock(), threading.Lock()
_helper = None


def ready():
    """Is a helper there that has loaded the module?"""
    helper = _helper
    return helper is not None and helper.ready and not helper.ended


def tell(app):
    """Have ``app`` draw another frame once the helper that is starting is
    ready. Nothing when none is."""
    helper = _helper
    if helper is not None:
        helper.tell(app)


def _current(path, abi):
    global _helper
    with _changing:
        if _helper is None or _helper.ended or _helper.module != path:
            old, _helper = _helper, None
            if old is not None:
                old.end()
            _helper = _Helper(path, abi)
        return _helper


def draw(data, size, part, seconds, abi):
    """What ``console_ui_svg.draw`` answers for the same: ``(width, height,
    pixels, own width, own height, text is missing, pictures are missing)``, or
    a ``str`` that says why there is no picture. Not later than ``seconds``
    from now, and it raises nothing for what the helper does."""
    end = time.monotonic() + min(seconds, MAX_SECONDS)
    helper = _helper
    if helper is not None and helper.ready and not helper.ended:
        path = helper.module            # a look for it takes longer than a drawing
    else:
        path, why = _find()
        if path is None:
            return why
    if len(data) > MAX_BYTES:
        return TOO_LONG_A_FILE
    if not seconds > 0:
        return LATE
    try:
        if seconds < FRAME_SECONDS and not ready():
            _current(path, abi)
            return STARTING
        if not _turn.acquire(timeout=max(0.0, end - time.monotonic())):
            # behind a slow start it was not this file that took the time
            return LATE if ready() else STARTING
    except RuntimeError:                # no more threads
        return NO_PROCESS
    try:
        for _ in range(2):
            left = end - time.monotonic()
            if left <= 0:
                return LATE
            answer = _current(path, abi).ask(_Request(data, size, part, left), end)
            if answer is not _GONE:
                return answer
        return NOT_DRAWN
    except RuntimeError:
        return NO_PROCESS
    finally:
        _turn.release()


def close():
    """End the helper now and wait for that. The next SVG starts another one."""
    global _helper
    with _changing:
        helper, _helper = _helper, None
    if helper is not None:
        helper.end()
        if helper.process is not None:
            try:
                helper.process.wait(5)
            except subprocess.TimeoutExpired:
                pass


atexit.register(close)


def _forked():
    """In a child by ``fork``: the helper is the parent's. The child lets go of
    the pipe, or the helper would not see the end of the parent."""
    global _turn, _changing, _helper
    helper, _helper = _helper, None
    _turn, _changing = threading.Lock(), threading.Lock()
    if helper is not None and helper.process is not None:
        for pipe in (helper.process.stdin, helper.process.stdout):
            try:
                pipe.close()
            except OSError:
                pass


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forked)

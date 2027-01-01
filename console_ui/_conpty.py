"""Windows pseudoconsole behind ShellTerminal. Works only on Windows (it can
be imported elsewhere).

The two synchronous pipes have separate workers. Only the app thread
touches the emulator and the view. It also owns the pseudoconsole handle
until it hands it to a worker to be closed: before Windows 11 24H2
ClosePseudoConsole waits until the output pipe is empty.

Output. The pseudoconsole writes a pipe message for nearly every line, so
the reader collects what arrives (at most READ_BUDGET bytes) and the app
feeds all of it at once, one time per pass of its loop.

End of the child. Its last output can still be in the pipe when the process
has gone. The pseudoconsole is closed then, which ends the output, and the
exit is reported when the reader saw that end, or after DRAIN_SECS.

Closing. A program that is not attached to its console yet when that is
closed (the first 0.1 s or so) never hears of it and would live on, so what
is left after KILL_SECS is terminated.

This process ends without close(). Each program runs in a job object that
ends it, and what it started, with the last handle to the job: that is ours,
so any end of this process does it. Once the program itself has gone the job
lets go, and a window it had opened (``start notepad``) lives on. Without a
job (a parent job can forbid it) an atexit handler ends the program.

Ending a job (``_end_job``). TerminateJobObject names no order in which the
processes end, and a program whose helper ends first can go on with an empty
answer from it: an ``ssh`` with a program that brings its password would send
an empty one. So the processes are ended one by one, the oldest first, and
each is waited for: a process is older than what it started. That is done
again until none is left that can be opened, then the job is terminated. The
``conhost.exe`` of the system folder is left for that last step: when a
console ends, its programs are ended in no order. All of it has one deadline,
after which the job is terminated at once.

Finding the program. CreateProcess looks for a bare name in the current
directory before PATH, and that can be a folder of anybody's files. It never
gets to search here: ``_find`` names the file, and a program is started by
its full path.
"""
import atexit
import ctypes as C
from ctypes import wintypes as W
import errno
import os
import subprocess
import threading
import time

if os.name == "nt":
    import msvcrt
    import _winapi

from .keyenc import encode_key, encode_paste
from .vt import Vt
from .widgets_localterm import MAX_QUEUE, READ_BUDGET, _FitView, _send_event, VtSource

#: Seconds the output may take to end after the child exited.
DRAIN_SECS = 1.0
#: Seconds a closed program gets before it is terminated.
KILL_SECS = 1.0


class _Coord(C.Structure):
    _fields_ = [("X", W.SHORT), ("Y", W.SHORT)]


class _Startup(C.Structure):
    # STARTUPINFOEXW.
    _fields_ = ([("cb", W.DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR),
                 ("title", W.LPWSTR)] +
                [(name, W.DWORD) for name in ("x", "y", "w", "h", "cols", "rows", "fill", "flags")] +
                [("show", W.WORD), ("reserved_size", W.WORD), ("reserved_data", C.c_void_p),
                 ("stdin", W.HANDLE), ("stdout", W.HANDLE), ("stderr", W.HANDLE),
                 ("attributes", C.c_void_p)])


class _Process(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE),
                ("pid", W.DWORD), ("tid", W.DWORD)]


class _JobLimits(C.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION. LARGE_INTEGER and ULONGLONG
    # fields, then the flags and the sizes nobody sets here.
    _fields_ = [("times", C.c_int64 * 2), ("flags", W.DWORD),
                ("min_set", C.c_size_t), ("max_set", C.c_size_t),
                ("processes", W.DWORD), ("affinity", C.c_size_t),
                ("priority", W.DWORD), ("scheduling", W.DWORD),
                ("io", C.c_uint64 * 6), ("memory", C.c_size_t * 4)]


class _JobIds(C.Structure):
    # JOBOBJECT_BASIC_PROCESS_ID_LIST with room for one id.
    _fields_ = [("assigned", W.DWORD), ("listed", W.DWORD), ("ids", C.c_size_t * 1)]


#: Processes that one list of a job has room for; the next list has the rest.
LISTED_MOST = 1024


class _JobList(C.Structure):
    # JOBOBJECT_BASIC_PROCESS_ID_LIST with room for LISTED_MOST ids.
    _fields_ = [("assigned", W.DWORD), ("listed", W.DWORD), ("ids", C.c_size_t * LISTED_MOST)]


def _kernel32():
    """kernel32 with the types of what is called here, on an instance of
    its own (``ctypes.windll`` is shared by the whole process)."""
    api = C.WinDLL("kernel32", use_last_error=True)
    size, ptr = C.c_size_t, C.c_void_p
    for name, result, args in (
            ("InitializeProcThreadAttributeList", W.BOOL,
             (ptr, W.DWORD, W.DWORD, C.POINTER(size))),
            ("UpdateProcThreadAttribute", W.BOOL,
             (ptr, W.DWORD, size, W.HANDLE, size, ptr, ptr)),
            ("DeleteProcThreadAttributeList", None, (ptr,)),
            ("CreateProcessW", W.BOOL,
             (W.LPCWSTR, W.LPWSTR, ptr, ptr, W.BOOL, W.DWORD, ptr, W.LPCWSTR,
              C.POINTER(_Startup), C.POINTER(_Process))),
            ("ResumeThread", W.DWORD, (W.HANDLE,)),
            ("CreateJobObjectW", W.HANDLE, (ptr, W.LPCWSTR)),
            ("SetInformationJobObject", W.BOOL, (W.HANDLE, C.c_int, ptr, W.DWORD)),
            ("QueryInformationJobObject", W.BOOL,
             (W.HANDLE, C.c_int, ptr, W.DWORD, C.POINTER(W.DWORD))),
            ("AssignProcessToJobObject", W.BOOL, (W.HANDLE, W.HANDLE)),
            ("TerminateJobObject", W.BOOL, (W.HANDLE, W.UINT)),
            ("IsProcessInJob", W.BOOL, (W.HANDLE, W.HANDLE, C.POINTER(W.BOOL))),
            ("GetProcessTimes", W.BOOL, (W.HANDLE, ptr, ptr, ptr, ptr)),
            ("QueryFullProcessImageNameW", W.BOOL,
             (W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))),
            ("GetSystemDirectoryW", W.UINT, (W.LPWSTR, W.UINT)),
            ("CreatePseudoConsole", C.c_long,
             (_Coord, W.HANDLE, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))),
            ("ResizePseudoConsole", C.c_long, (W.HANDLE, _Coord)),
            ("ClosePseudoConsole", None, (W.HANDLE,))):
        fn = getattr(api, name, None)       # no ConPTY before version 1809
        if fn is not None:
            fn.restype, fn.argtypes = result, args
    return api


_api = _kernel32() if os.name == "nt" else None

#: Terminals whose program runs, for ``_end_live``.
_live = set()


@atexit.register
def _end_live():
    until = time.monotonic() + KILL_SECS        # one deadline for all of them
    for shell in list(_live):
        shell._terminate(until=until)


def _same(path):
    return os.path.normcase(path.replace("/", "\\"))


def _console_image():
    """The path of the program that is the console of others, "" when the
    system does not say. Nothing is looked up on a disk."""
    folder = C.create_unicode_buffer(32768)
    n = _api.GetSystemDirectoryW(folder, len(folder))
    return _same(folder.value + "\\conhost.exe") if 0 < n < len(folder) else ""


def _image(process):
    """The full path of the program of an open process, "" when unknown."""
    path, n = C.create_unicode_buffer(32768), W.DWORD(32768)
    return _same(path.value) if _api.QueryFullProcessImageNameW(process, 0, path, C.byref(n)) else ""


def _born(process):
    """When an open process was made; 0 when the system does not say, and
    that one goes first."""
    times = (W.FILETIME * 4)()
    if not _api.GetProcessTimes(process, *(C.byref(one) for one in times)):
        return 0
    return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime


def _end_job(job, until):
    """End every process of ``job``, the oldest first and each waited for
    (module text), until ``until`` (``time.monotonic()``) at the latest."""
    console = _console_image()
    while time.monotonic() < until:
        found = _JobList()
        # 3: JobObjectBasicProcessIdList; 234: there are more than have room
        if not _api.QueryInformationJobObject(job, 3, C.byref(found), C.sizeof(found),
                                              None) and C.get_last_error() != 234:
            break
        others = []
        for pid in found.ids[:min(found.listed, LISTED_MOST)]:
            try:
                # TERMINATE | SYNCHRONIZE | QUERY_LIMITED_INFORMATION
                process = _winapi.OpenProcess(0x101001, False, pid)
            except OSError:
                continue                # gone, or not ours to end: the last step has it
            inside = W.BOOL()
            # (a number can have gone to a process that is not in the job)
            if (_api.IsProcessInJob(process, job, C.byref(inside)) and inside.value
                    and _image(process) != console):
                others.append((_born(process), process))
            else:
                _winapi.CloseHandle(process)
        if not others:
            break
        for _when, process in sorted(others):
            try:
                _winapi.TerminateProcess(process, 1)
            except OSError:
                pass                    # it is exiting by itself
            left = max(0, int((until - time.monotonic()) * 1000))
            _winapi.WaitForSingleObject(process, left)
            _winapi.CloseHandle(process)
    _api.TerminateJobObject(job, 1)


def _limit(job, flags, memory=0, processes=0):
    info = _JobLimits(flags=flags, memory=(memory,), processes=processes)
    # 9: JobObjectExtendedLimitInformation
    return _api.SetInformationJobObject(job, 9, C.byref(info), C.sizeof(info))


def _job(process, memory=0, processes=0):
    """A job that ends ``process`` and its descendants with its last handle;
    None when there can be none. With ``memory`` each may have that many bytes
    at most, there are no more than ``processes`` at one time, and none can
    leave the job."""
    job = _api.CreateJobObjectW(None, None)
    if not job:
        return None
    # KILL_ON_JOB_CLOSE | BREAKAWAY_OK: a program that asks for a child
    # outside its job would otherwise fail to start it. PROCESS_MEMORY: 0x100,
    # ACTIVE_PROCESS: 8.
    flags = (0x2100 if memory else 0x2800) | (8 if processes else 0)
    if _limit(job, flags, memory, processes) and _api.AssignProcessToJobObject(job, process):
        return job
    _winapi.CloseHandle(job)
    return None


#: What CreateProcess, or cmd.exe for the last two, can start.
_RUNS = (".com", ".exe", ".bat", ".cmd")


def _variable(env, name):
    """``name`` as ``env`` sets it, else as this process has it."""
    for k, v in (env or {}).items():
        if v is not None and str(k).upper() == name:
            return str(v)
    return os.environ.get(name, "")


def _absolute(path):
    # Not os.path.isabs: before Python 3.13 it takes "\\dir", which is on
    # whatever drive is the current one.
    drive, rest = os.path.splitdrive(path)
    return rest[:1] in ("\\", "/") if drive[1:] == ":" else drive[:2] in ("\\\\", "//")


def _find(name, cwd=None, env=None):
    """The full path of the program ``name``, or FileNotFoundError.

    A bare name is looked for in the absolute entries of PATH only, never in
    the current directory (``shutil.which`` starts there). A name with a
    directory part is taken from ``cwd``. A name without an extension gets
    those of PATHEXT, in their order, that can be started."""
    if os.path.dirname(name):
        places = [os.path.join(cwd or os.curdir, name)]
    else:
        entries = (e.strip().strip('"') for e in _variable(env, "PATH").split(";"))
        places = [os.path.join(e, name) for e in entries if _absolute(e)]
    known = [e.strip().lower() for e in _variable(env, "PATHEXT").split(";")]
    known = [e for e in known if e in _RUNS] or list(_RUNS)
    if os.path.splitext(name)[1]:
        endings = [""] + known
    elif os.path.dirname(name):
        endings = known + [""]
    else:
        endings = known
    if name not in ("", ".", ".."):
        for place in places:
            for ending in endings:
                # (abspath also drops the trailing dots and spaces that
                # Windows ignores, so the extension is the real one)
                path = os.path.abspath(place + ending)
                if os.path.isfile(path):
                    return path
    raise FileNotFoundError(errno.ENOENT, "program not found", name)


def _cmd_exe():
    return os.path.join(os.environ.get("SystemRoot") or "C:\\Windows",
                        "System32", "cmd.exe")


def _command(argv, cwd, env=None):
    """``(program, command line, directory)`` for CreateProcess, which
    would stop reading any of them at a NUL."""
    argv = [os.fsdecode(a) for a in argv]
    if not argv:
        raise ValueError("no program to run")
    directory = os.fsdecode(cwd) if cwd is not None else None
    if any("\0" in a for a in argv) or "\0" in (directory or ""):
        raise ValueError("embedded null character")
    program = _find(argv[0], directory, env)
    if not program.lower().endswith((".bat", ".cmd")):
        return program, subprocess.list2cmdline([program] + argv[1:]), directory
    # CreateProcess hands a batch file to cmd.exe without the quotes a name
    # with "&" needs. /s: cmd takes off the outer pair and keeps the rest. A
    # "%" of the path is followed by a variable that is always empty, so that
    # no two of them name one.
    script = '"%s"' % program.replace("%", "%%cd:~,%")
    line = " ".join([script] + ([subprocess.list2cmdline(argv[1:])] if argv[1:] else []))
    cmd = _cmd_exe()
    return cmd, '"%s" /d /e:ON /v:OFF /s /c "%s"' % (cmd, line), directory


def _default_shell():
    return os.environ.get("COMSPEC") or _cmd_exe()


def _drives():
    """The current directories of the drives, which Windows keeps in hidden
    variables (``=C:``) that ``os.environ`` leaves out."""
    out = {}
    buf = C.create_unicode_buffer(32768)
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        name = "=%s:" % letter
        n = _api.GetEnvironmentVariableW(name, buf, len(buf))
        if 0 < n < len(buf):
            out[name] = (name, buf.value)
    return out


def _environment(env, drives=False):
    """The child's environment block: this process's variables, then
    ``env`` (None removes one). Names compare without case, as Windows does.
    None without ``env``: the child inherits. ``drives``: with the current
    directories of the drives, as a child that inherits gets them."""
    if not env:
        return None
    full = {k.upper(): (k, v) for k, v in os.environ.items()}
    if drives:
        full.update(_drives())
    for k, v in env.items():
        k = str(k)
        if v is None:
            full.pop(k.upper(), None)
            continue
        v = str(v)
        if "\0" in k or "\0" in v:
            raise ValueError("embedded null character")
        if not k or "=" in k:
            raise ValueError("illegal environment variable name")
        full[k.upper()] = (k, v)
    # Each entry ends with a NUL, the block with one more (the buffer's).
    text = "".join("%s=%s\0" % full[k] for k in sorted(full))
    return C.create_unicode_buffer(text or "\0")


def _start(console, program, cmd, directory, block):
    api = _api
    size = C.c_size_t()
    api.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
    data = C.create_string_buffer(size.value)
    if not api.InitializeProcThreadAttributeList(data, 1, 0, C.byref(size)):
        raise C.WinError(C.get_last_error())
    try:
        # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE takes the handle itself.
        if not api.UpdateProcThreadAttribute(data, 0, 0x20016, console, C.sizeof(console),
                                             None, None):
            raise C.WinError(C.get_last_error())
        si, pi = _Startup(), _Process()
        si.cb = C.sizeof(si)
        # STARTF_USESTDHANDLES with empty slots lets the new console fill
        # them. Otherwise a redirected parent's pipes can reach the child.
        si.flags = 0x100
        si.attributes = C.addressof(data)
        # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT |
        # CREATE_SUSPENDED: it is in its job before it can start anything.
        if not api.CreateProcessW(program, C.create_unicode_buffer(cmd), None, None, False,
                                  0x80404, block, directory, C.byref(si), C.byref(pi)):
            raise C.WinError(C.get_last_error())
        job = _job(pi.process)
        resumed = api.ResumeThread(pi.thread) != 0xFFFFFFFF
        error = C.get_last_error()
        _winapi.CloseHandle(pi.thread)
        if not resumed:
            _winapi.TerminateProcess(pi.process, 1)
            _winapi.CloseHandle(pi.process)
            if job:
                _winapi.CloseHandle(job)
            raise C.WinError(error)
        return pi.process, job, pi.pid
    finally:
        api.DeleteProcThreadAttributeList(data)


def _spawn(argv, w, h, cwd, env):
    """Return the host's pipe ends, HPCON, process, its job (or None) and its
    id. Never inherit application handles, and release both child ends on
    every path."""
    api = _api
    if not hasattr(api, "CreatePseudoConsole"):
        raise OSError("Shell windows need Windows 10 version 1809 or later (ConPTY)")
    program, cmd, directory = _command(argv, cwd, env)
    # the emulator drops sixel and kitty pictures
    block = _environment(dict({"CONUI_GRAPHICS": "cells"}, **(env or {})), not env)
    console = W.HANDLE()
    child_in, writer = os.pipe()
    try:
        reader, child_out = os.pipe()
        try:
            hr = api.CreatePseudoConsole(_Coord(w, h), W.HANDLE(msvcrt.get_osfhandle(child_in)),
                                         W.HANDLE(msvcrt.get_osfhandle(child_out)), 0,
                                         C.byref(console))
            if hr:
                raise C.WinError(hr)
            process, job, pid = _start(console, program, cmd, directory, block)
        finally:
            os.close(child_out)
    except BaseException:
        os.close(writer)
        if "reader" in locals():
            os.close(reader)
        if console:
            api.ClosePseudoConsole(console)
        raise
    finally:
        os.close(child_in)
    return reader, writer, console, process, job, pid


def _cells(n):
    return max(1, min(32767, int(n)))       # what a COORD holds


class WindowsShell:
    def __init__(self, app, argv=None, *, x=0, y=0, w=80, h=24, cwd=None, env=None,
                 on_exit=None, on_title=None, history_limit=10000):
        self.app = app
        self.on_exit = on_exit
        self.on_title = on_title
        self.status = self.error = None
        self.running = True
        self._title = ""
        self._code = None               # the exit code, once the process is gone
        self._exited = False            # the app thread knows of it
        self._ended = False             # the reader saw the end of the output
        self._timer = None
        self._stop = threading.Event()
        self._gone = threading.Event()  # the process has exited
        self._lock = threading.Condition()      # guards the next five
        self._input = bytearray()
        self._output = bytearray()
        self._feeding = False           # a _feed is queued
        self._process = self._job = None
        self.dropped = 0                # input bytes refused by a full queue
        w, h = _cells(w), _cells(h)
        self.vt = Vt(w, h, history_limit=history_limit, on_reply=self.write)
        self.source = VtSource(self.vt)
        self.view = _FitView(x, y, w, h, self.source, self._sink)
        object.__setattr__(self.view, "_lt", self)
        if argv is None:
            argv = [_default_shell()]
        reader, writer, self._console, self._process, self._job, self.pid = _spawn(
            argv, w, h, cwd, env)
        _live.add(self)
        fds = [reader, writer]          # those no worker has taken
        waiting = False
        try:
            threading.Thread(target=self._wait, daemon=True).start()
            waiting = True
            threading.Thread(target=self._read, args=(reader,), daemon=True).start()
            fds.remove(reader)
            threading.Thread(target=self._write, args=(writer,), daemon=True).start()
        except BaseException:
            self.running = False
            with self._lock:
                self._stop.set()
                self._lock.notify_all()
            self._terminate()
            for fd in fds:
                os.close(fd)
            console, self._console = self._console, None
            _api.ClosePseudoConsole(console)
            if not waiting:
                self._wait()
            raise

    @property
    def title(self):
        return self.vt.title

    # ---- workers ----------------------------------------------------------
    def _wait(self):
        try:
            _winapi.WaitForSingleObject(self._process, _winapi.INFINITE)
            self._code = _winapi.GetExitCodeProcess(self._process)
        finally:
            with self._lock:
                self._gone.set()
                _winapi.CloseHandle(self._process)
                if self._job:
                    # what it left running may go on (0x800: BREAKAWAY_OK)
                    _limit(self._job, 0x800)
                    _winapi.CloseHandle(self._job)
                self._process = self._job = None
            _live.discard(self)
        if self._stop.is_set():
            self.status = self._code    # closed before: nobody is told
        else:
            self.app.post(self._exit)

    def _kill(self):
        if not self._gone.wait(KILL_SECS):
            self._terminate(False)

    def _terminate(self, all_of_them=True, until=None):
        """End the program now, with everything in its job (in the order of
        ``_end_job``, until ``until`` or for KILL_SECS) or alone."""
        with self._lock:
            if self._process is None:
                return
            if all_of_them and self._job:
                _end_job(self._job, time.monotonic() + KILL_SECS if until is None else until)
                return
            try:
                _winapi.TerminateProcess(self._process, 1)
            except OSError:
                pass                    # it is exiting by itself

    def _read(self, fd):
        try:
            while True:
                data = os.read(fd, 32768)
                if not data:
                    return
                with self._lock:
                    # Bound pending output but drain during shutdown.
                    while len(self._output) >= READ_BUDGET and not self._stop.is_set():
                        self._lock.wait()
                    if self._stop.is_set():
                        continue
                    self._output += data
                    first, self._feeding = not self._feeding, True
                if first:
                    self.app.post(self._feed)
                # Let a few lines gather: a read for each costs a wake-up of
                # three processes, which a busy machine makes slow.
                time.sleep(0.001)
        except OSError:
            pass  # the pseudoconsole closed its pipe
        finally:
            os.close(fd)
            if not self._stop.is_set():
                self.app.post(self._end)

    def _write(self, fd):
        try:
            while True:
                with self._lock:
                    while not self._input and not self._stop.is_set():
                        self._lock.wait()
                    if self._stop.is_set():
                        break
                    data = bytes(self._input)
                    self._input.clear()
                while data:
                    data = data[os.write(fd, data):]
        except OSError:
            pass
        finally:
            os.close(fd)

    # ---- output and exit, on the app thread ---------------------------------
    def _feed(self):
        if not self.running:
            return
        with self._lock:
            if not self._output:
                self._feeding = False
                return
        # App drains posted work to exhaustion. Look for more on the next
        # pass so a flood cannot starve F12.
        self.app.call_later(0, self._feed)
        self._take()

    def _take(self):
        """Feed the emulator what the reader has collected."""
        with self._lock:
            data = bytes(self._output)
            self._output.clear()
            self._lock.notify_all()
        if not data:
            return
        try:
            self.vt.feed(data)
        except RuntimeError as exc:
            self._pane_failed(exc)
            return
        self.app.invalidate()
        title = self.vt.title
        if title != self._title:
            self._title = title
            if self.on_title is not None:
                self.on_title(title)

    def _exit(self):
        if not self.running:
            return
        self._exited = True
        self._release()
        if self._ended:
            self._finish()
        else:
            self._timer = self.app.call_later(DRAIN_SECS, self._finish)

    def _end(self):
        self._ended = True
        if self._exited:
            self._finish()

    def _finish(self):
        """The child exited and nothing more is expected from it."""
        if self.running:
            self._take()
        if not self.running:            # closed meanwhile, or the emulator failed
            return
        self.status = self._code
        self._shut()
        try:
            x = self.vt.cursor()[0]
            self.vt.feed("\x1b[0m\x1b[?25l" + ("\r\n" if x else "")
                         + "\x1b[2m[exited %d]\x1b[0m\r\n" % self.status)
        except RuntimeError as exc:
            if not getattr(self.vt, "failed", False):
                raise
            self._replace(exc)
        self.app.invalidate()
        if self.on_exit is not None:
            self.on_exit(self.status)

    # ---- size, input --------------------------------------------------------
    def write(self, data):
        if not self.running:
            return False
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        with self._lock:
            if len(self._input) + len(data) > MAX_QUEUE:
                self.dropped += len(data)
                return False
            self._input += data
            self._lock.notify_all()
        return True

    def send_key(self, name):
        return self.write(encode_key(name, self.vt.modes))

    def paste(self, text):
        return self.write(encode_paste(text, self.vt.modes))

    def alone(self):
        """See ``ShellTerminal.alone``."""
        with self._lock:
            if self._process is None or not self._job:
                return None
            found = _JobIds()
            # 3: JobObjectBasicProcessIdList; 234: there are more than have room
            if not _api.QueryInformationJobObject(self._job, 3, C.byref(found), C.sizeof(found),
                                                  None) and C.get_last_error() != 234:
                return None
            return found.assigned == 1

    def drain(self):
        if self.running:
            self._take()

    def resize(self, cols, rows):
        self._fit(cols, rows)

    def _sink(self, event):
        if not self.running:
            # exited: keys and pastes are spent, the mouse still selects and
            # scrolls
            return not (isinstance(event, tuple) and event[0] != "PASTE")
        return _send_event(event, self.vt.modes, self.write)

    def _fit(self, w, h):
        w, h = _cells(w), _cells(h)
        try:
            if (w, h) == (self.vt.cols, self.vt.rows):
                return
        except RuntimeError as exc:
            self._pane_failed(exc, (w, h))
            return
        if self._console is not None:
            hr = _api.ResizePseudoConsole(self._console, _Coord(w, h))
            if hr:
                self.error = str(C.WinError(hr))
                self.close()
                return
        try:
            self.vt.resize(w, h)
        except RuntimeError as exc:
            self._pane_failed(exc, (w, h))

    # ---- the end --------------------------------------------------------------
    def _pane_failed(self, error, size=None):
        """The emulator failed: say so in a fresh one and close, as
        ``LocalTerminal`` does. Any other error is the caller's."""
        if not getattr(self.vt, "failed", False):
            raise error if isinstance(error, BaseException) else RuntimeError(error)
        self._replace(error, size)
        self.close()
        self.app.invalidate()

    def _replace(self, error, size=None):
        self.error = str(error)
        cols, rows = size or (self.view.w, self.view.h)
        vt = Vt(_cells(cols), _cells(rows))
        vt.feed("\x1b[?25l\x1b[2m[terminal emulator failed: pane closed]\x1b[0m\r\n")
        self.vt = self.source.vt = vt
        self.source.reset()

    def _release(self):
        """Close the pseudoconsole on a worker, and see to it that the
        program goes (see the module text)."""
        console, self._console = self._console, None
        if console is None:
            return
        self._work(_api.ClosePseudoConsole, console, daemon=True)
        if not self._gone.is_set():
            # (not a daemon: an app that ends right after close() waits)
            self._work(self._kill, daemon=False)

    @staticmethod
    def _work(fn, *args, daemon):
        try:
            threading.Thread(target=fn, args=args, daemon=daemon).start()
        except RuntimeError:
            fn(*args)       # no new threads (close() in an atexit handler)

    def _shut(self):
        self.running = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        with self._lock:
            self._stop.set()
            self._lock.notify_all()
        self._release()

    def close(self):
        self.view.sink = None
        if self.running:
            self._shut()
            if self._code is not None:  # it exited just before this
                self.status = self._code

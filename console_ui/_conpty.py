"""Windows pseudoconsole for App.shell_window. Imported only on Windows.

The two synchronous pipes have separate workers. Only the app thread
touches the emulator, the view and the pseudoconsole handle.
"""
import ctypes as C
from ctypes import wintypes as W
import msvcrt
import os
import queue
import subprocess
import threading
import _winapi

from .vt import Vt
from .widgets_localterm import _FitView, _send_event, VtSource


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


def _start(api, console, argv, cwd):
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
        cmd = C.create_unicode_buffer(subprocess.list2cmdline(argv))
        directory = os.fsdecode(cwd) if cwd is not None else None
        if not api.CreateProcessW(None, cmd, None, None, False, 0x80000, None, directory,
                                  C.byref(si), C.byref(pi)):  # EXTENDED_STARTUPINFO_PRESENT
            raise C.WinError(C.get_last_error())
        _winapi.CloseHandle(pi.thread)
        return pi.process
    finally:
        api.DeleteProcThreadAttributeList(data)


def _spawn(api, argv, w, h, cwd):
    """Return the host's pipe ends, HPCON and process. Never inherit
    application handles, and release both child ends on every path."""
    if not hasattr(api, "CreatePseudoConsole"):
        raise OSError("Shell windows need Windows 10 version 1809 or later (ConPTY)")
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
            process = _start(api, console, argv, cwd)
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
    return reader, writer, console, process


class WindowsShell:
    def __init__(self, app, argv=None, *, w, h, cwd=None):
        self.app = app
        self.status = self.error = None
        self.running = True
        self._stop = threading.Event()
        self._input = queue.Queue(maxsize=64)
        self._slots = threading.Semaphore(8)
        self.vt = Vt(w, h, on_reply=self.write)
        self.view = _FitView(0, 0, w, h, VtSource(self.vt), self._sink)
        object.__setattr__(self.view, "_lt", self)
        self._api = C.WinDLL("kernel32", use_last_error=True)
        if argv is None:
            argv = [os.environ.get("COMSPEC") or "cmd.exe"]
        reader, writer, self._console, process = _spawn(self._api, argv, w, h, cwd)
        for fn, arg in ((self._read, reader), (self._write, writer), (self._wait, process)):
            threading.Thread(target=fn, args=(arg,), daemon=True).start()

    def _wait(self, process):
        try:
            _winapi.WaitForSingleObject(process, _winapi.INFINITE)
            status = _winapi.GetExitCodeProcess(process)
        finally:
            _winapi.CloseHandle(process)
        if not self._stop.is_set():
            self.app.post(self._exit, status)

    def _exit(self, status):
        if self.running:
            self.status = status
            self.close()

    def _read(self, fd):
        try:
            while True:
                data = os.read(fd, 32768)
                if not data:
                    return
                # Bound pending output but drain during shutdown. Older
                # Windows versions wait for the output pipe to empty.
                while not self._stop.is_set():
                    if self._slots.acquire(timeout=0.05):
                        self.app.post(self._feed, data)
                        break
        except OSError:
            pass  # the pseudoconsole closed its pipe
        finally:
            os.close(fd)

    def _feed(self, data):
        if self.running:
            # App drains posted work to exhaustion. Give the reader its
            # slot back on the next pass so a flood cannot starve F12.
            self.app.call_later(0, self._slots.release)
            try:
                self.vt.feed(data)
            except RuntimeError as exc:
                self._pane_failed(exc)
            self.app.invalidate()

    def _write(self, fd):
        try:
            while not self._stop.is_set():
                data = self._input.get()
                if data is None:
                    break
                while data:
                    data = data[os.write(fd, data):]
        except OSError:
            pass
        finally:
            os.close(fd)

    def write(self, data):
        if data and self.running:
            if len(data) > 1048576 or self._input.full():
                self.app.flash("Terminal input queue full")
                return
            self._input.put_nowait(data)

    def _sink(self, event):
        return _send_event(event, self.vt.modes, self.write)

    def _fit(self, w, h):
        if self.running and (w, h) != (self.vt.cols, self.vt.rows):
            hr = self._api.ResizePseudoConsole(self._console, _Coord(w, h))
            if hr:
                self._pane_failed(C.WinError(hr))
                return
            try:
                self.vt.resize(w, h)
            except RuntimeError as exc:
                self._pane_failed(exc)

    def _pane_failed(self, error):
        self.error = str(error)
        self.close()

    def close(self):
        if not self.running:
            return
        self.running = False
        self.view.sink = None
        self._stop.set()
        if not self._input.full():
            self._input.put_nowait(None)
        self._api.ClosePseudoConsole(self._console)

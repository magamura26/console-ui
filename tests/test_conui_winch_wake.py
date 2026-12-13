"""
SIGWINCH wakes an idle loop whose ``tick_interval`` is long (not only None).

A real child process on a real PTY runs an App with ``tick_interval = 3600``;
the parent changes the window size and sends no input. The new size has to
be drawn within a second, and a burst of resizes (a window edge being
dragged) must not be taken for a closed stdin.
"""
import os
import select
import struct
import sys
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import fcntl
    import pty
    import signal
    import termios
except ImportError:  # pragma: no cover - Windows
    pty = None

CHILD = r"""
import sys
sys.path.insert(0, sys.argv[1])
from console_ui.app import App
from console_ui.widgets import Label

app = App()
app.tick_interval = None if sys.argv[2] == "none" else float(sys.argv[2])
app.intro = None
app.intro_fade = False
app.caret_blink = 0
label = app.add(Label(2, 2, "SIZE=%dx%d;" % (app.cols, app.rows)))

def resized(a):
    label.text_ = "SIZE=%dx%d;" % (a.cols, a.rows)
    label.w = 30                      # wider than any size text

app.on_resize = resized
app.run()
"""


@unittest.skipUnless(pty is not None and sys.platform.startswith("linux"),
                     "a real PTY (Linux, WSL)")
class WinchWake(unittest.TestCase):
    def _start(self, tick):
        pid, fd = pty.fork()
        if pid == 0:                                  # pragma: no cover
            try:
                os.environ["TERM"] = "xterm"
                os.execv(sys.executable, [sys.executable, "-B", "-c", CHILD,
                                          REPO, tick])
            finally:
                os._exit(127)
        self.pid, self.fd, self.status, self.out = pid, fd, None, b""
        self.addCleanup(self._stop)

    def _stop(self):
        if self.status is None:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.fd)

    def _size(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self, secs, until=None):
        """Collect output for ``secs``, or until ``until`` shows up."""
        end = time.monotonic() + secs
        while True:
            if until is not None and until in self.out:
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            if not select.select([self.fd], [], [], left)[0]:
                continue
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return until is not None and until in self.out
            if not data:
                return until is not None and until in self.out
            self.out += data

    def _alive(self):
        if self.status is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
        return self.status is None

    def _ready(self):
        self._size(80, 24)
        self.assertTrue(self._read(10.0, b"SIZE="), self.out[-500:])
        self._read(0.5)                               # the first frames are out
        self.out = b""

    def _single(self, tick):
        self._start(tick)
        self._ready()
        self._size(101, 31)
        self.assertTrue(self._read(1.0, b"101x31;"),
                        "new size not drawn within 1 s: %r" % self.out[-300:])

    def _storm(self, tick):
        self._start(tick)
        self._ready()
        for i in range(80):                           # > EOF_EMPTY_BATCHES
            self._size(81 + i, 25 + i % 5)
            self._read(0.02)
        self.out = b""
        self._size(170, 40)
        self.assertTrue(self._read(1.0, b"170x40;"),
                        "last size not drawn: %r" % self.out[-300:])
        self._read(0.5)
        self.assertTrue(self._alive(), "the app quit during the resizes")

    def test_long_tick_draws_new_size(self):
        self._single("3600")

    def test_no_tick_draws_new_size(self):
        self._single("none")

    def test_long_tick_survives_resize_storm(self):
        self._storm("3600")

    def test_no_tick_survives_resize_storm(self):
        self._storm("none")


if __name__ == "__main__":
    unittest.main()

"""
U1.4: ``console_ui.ptyproc`` (spawn a program on a PTY, resize it, see
whether it echoes).

* ``spawn(["sh", "-c", "stty size"], 37, 11)`` prints "11 37";
* ``set_size`` delivers SIGWINCH and the new size;
* ``echo_off`` is True while ``read -s`` waits, False before;
* a missing program or cwd raises ``OSError`` in the parent;
* the module imports nothing from console_ui but itself;
* on Windows every call raises ``OSError`` with a clear message.
"""
import os
import select
import shutil
import subprocess
import sys
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import ptyproc  # noqa: E402

POSIX = os.name == "posix" and sys.platform != "win32"


def _read_until(fd, needle, timeout=10.0):
    """Bytes read from ``fd`` until ``needle`` shows up (or EOF / EIO /
    timeout); returns everything read."""
    buf = b""
    end = time.monotonic() + timeout
    while needle not in buf:
        left = end - time.monotonic()
        if left <= 0:
            break
        r = select.select([fd], [], [], left)[0]
        if not r:
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _wait(pid, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        p, status = os.waitpid(pid, os.WNOHANG)
        if p:
            return status
        time.sleep(0.01)
    os.kill(pid, 9)
    return os.waitpid(pid, 0)[1]


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Spawn(unittest.TestCase):
    def test_stty_size_reads_back_the_spawn_size(self):
        pid, fd = ptyproc.spawn(["sh", "-c", "stty size"], 37, 11)
        try:
            out = _read_until(fd, b"\n")
        finally:
            os.close(fd)
            _wait(pid)
        self.assertEqual(out.strip(), b"11 37")

    def test_set_size_delivers_sigwinch(self):
        code = ("import os, signal, sys\n"
                "def h(*a):\n"
                "    r, c = os.get_terminal_size(0).lines, os.get_terminal_size(0).columns\n"
                "    os.write(1, ('WINCH %d %d\\n' % (r, c)).encode())\n"
                "    sys.exit(0)\n"
                "signal.signal(signal.SIGWINCH, h)\n"
                "os.write(1, b'READY\\n')\n"
                "while True:\n"
                "    signal.pause()\n")
        pid, fd = ptyproc.spawn([sys.executable, "-c", code], 80, 24)
        try:
            self.assertIn(b"READY", _read_until(fd, b"READY"))
            self.assertEqual(ptyproc.get_size(fd), (80, 24))
            ptyproc.set_size(fd, 100, 30)
            out = _read_until(fd, b"\n", 10.0)
            out += _read_until(fd, b"30 100", 5.0) if b"WINCH" not in out else b""
            self.assertEqual(ptyproc.get_size(fd), (100, 30))
        finally:
            os.close(fd)
            status = _wait(pid)
        self.assertIn(b"WINCH 30 100", out)
        self.assertEqual(os.WEXITSTATUS(status), 0)

    def test_echo_off_during_read_s(self):
        bash = shutil.which("bash")
        script = 'read -s x; echo "got:$x"' if bash else 'stty -echo; read x; echo "got:$x"'
        pid, fd = ptyproc.spawn([bash or "sh", "-c", "echo ON; " + script], 80, 24)
        try:
            _read_until(fd, b"ON")
            end = time.monotonic() + 10
            while not ptyproc.echo_off(fd) and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(ptyproc.echo_off(fd))
            os.write(fd, b"secret\n")
            out = _read_until(fd, b"got:secret")
        finally:
            os.close(fd)
            _wait(pid)
        self.assertIn(b"got:secret", out)
        self.assertNotIn(b"secret\r\n", out.split(b"got:")[0])   # not echoed

    def test_echo_on_for_a_plain_program(self):
        pid, fd = ptyproc.spawn(["sh", "-c", "echo ON; read x"], 80, 24)
        try:
            _read_until(fd, b"ON")
            self.assertFalse(ptyproc.echo_off(fd))
            os.write(fd, b"\n")
        finally:
            os.close(fd)
            _wait(pid)

    def test_env_and_cwd(self):
        here = os.path.realpath(REPO)
        env = {"PATH": os.environ.get("PATH", "/bin:/usr/bin"), "PTYPROC_T": "yes"}
        pid, fd = ptyproc.spawn(["sh", "-c", 'echo "[$PTYPROC_T:$(pwd -P)]"'],
                                80, 24, env=env, cwd=here)
        try:
            out = _read_until(fd, b"]")
        finally:
            os.close(fd)
            _wait(pid)
        self.assertIn(("[yes:%s]" % here).encode(), out)

    def test_child_is_session_leader_with_controlling_tty(self):
        code = ("import os; print('S=%s T=%s F=%s' % (os.getsid(0) == os.getpid(), "
                "os.ttyname(0).startswith('/dev/'), os.tcgetpgrp(0) == os.getpgrp()))")
        pid, fd = ptyproc.spawn([sys.executable, "-c", code], 80, 24)
        try:
            out = _read_until(fd, b"F=")
            out += _read_until(fd, b"\n", 2.0)
        finally:
            os.close(fd)
            _wait(pid)
        self.assertIn(b"S=True T=True F=True", out)

    def test_missing_program_raises_in_the_parent(self):
        with self.assertRaises(OSError) as cm:
            ptyproc.spawn(["/nonexistent/program-xyz"], 80, 24)
        self.assertIn("program-xyz", str(cm.exception))

    def test_missing_cwd_raises(self):
        with self.assertRaises(OSError):
            ptyproc.spawn(["sh", "-c", "true"], 80, 24, cwd="/nonexistent/dir-xyz")

    def test_bad_size_raises(self):
        with self.assertRaises(ValueError):
            ptyproc.spawn(["sh", "-c", "true"], 0, 24)

    def test_master_fd_is_not_inherited(self):
        pid, fd = ptyproc.spawn(["sh", "-c", "true"], 80, 24)
        try:
            self.assertFalse(os.get_inheritable(fd))
        finally:
            os.close(fd)
            _wait(pid)


@unittest.skipIf(POSIX, "Windows behaviour")
class OnWindows(unittest.TestCase):
    def test_every_call_raises_oserror(self):
        for call in (lambda: ptyproc.spawn(["cmd"], 80, 24),
                     lambda: ptyproc.set_size(0, 80, 24),
                     lambda: ptyproc.get_size(0),
                     lambda: ptyproc.echo_off(0)):
            with self.assertRaises(OSError) as cm:
                call()
            self.assertIn("POSIX", str(cm.exception))


class Imports(unittest.TestCase):
    def test_standard_library_only(self):
        with open(ptyproc.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("from .", src)
        self.assertNotIn("import console_ui", src)
        for banned in ("login_tty", "tcsetwinsize", "pty.spawn"):
            self.assertNotIn(banned + "(", src)

    def test_imports_no_other_console_ui_module(self):
        code = ("import sys, console_ui.ptyproc; "
                "print(sorted(m for m in sys.modules if m.startswith('console_ui')))")
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        mods = eval(out.stdout)
        self.assertIn("console_ui.ptyproc", mods)


if __name__ == "__main__":
    unittest.main()

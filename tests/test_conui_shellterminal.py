"""
``ShellTerminal`` (``console_ui/widgets_shell.py``): one program in a widget,
with the same surface on a POSIX PTY and in a Windows pseudoconsole.

The programs are real (the platform's shell and this Python) and run inside
an ``App.run()`` loop on a ``PipeTransport``. A script is a generator that
yields the condition to wait for; a timer checks it, nothing sleeps. Every
run has a time limit, and a program that is still there after its test is
killed.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard  # noqa: E402
from console_ui import vt as vtmod  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets_shell import ShellTerminal  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402
from console_ui.widgets_window import Desk, Window  # noqa: E402

WINDOWS = os.name == "nt"
COLS, ROWS = 60, 12
LIMIT = 40.0                    # generous: the machine may be busy


class _RawStub:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False


def _py(code):
    return [sys.executable, "-u", "-c", code]


def _one_py(code):
    """As ``_py``, but one process. On Windows the ``python.exe`` of a virtual
    environment only starts the real one and waits for it: that makes two."""
    return [getattr(sys, "_base_executable", None) or sys.executable, "-u", "-c", code]


class Base(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(keyboard, "RawMode", _RawStub)
        patch.start()
        self.addCleanup(patch.stop)
        self.tp = PipeTransport(COLS, ROWS)
        self.addCleanup(self.tp.close)
        self.app = App(transport=self.tp, cols=COLS, rows=ROWS)
        self.app.intro = None
        self.app.caret_blink = 0
        self.app.tick_interval = 0.2
        self.exits = []

    def start(self, argv=None, add=True, **kw):
        kw = dict(dict(w=COLS, h=ROWS, on_exit=self.exits.append), **kw)
        term = ShellTerminal(self.app, argv, **kw)
        self.addCleanup(self._kill, term)
        if add:
            self.app.add(term.view)
            self.app.key_capture = term.view.capture
        return term

    @staticmethod
    def _kill(term):
        inner = term._term
        term.close()
        if WINDOWS:
            deadline = time.monotonic() + 3
            while term.status is None and time.monotonic() < deadline:
                time.sleep(0.01)
            if term.status is None:
                os.kill(inner.pid, signal.SIGTERM)      # TerminateProcess
        elif not inner.reaped:
            try:
                os.killpg(inner.pid, signal.SIGKILL)
            except OSError:
                pass
            os.waitpid(inner.pid, 0)

    def text(self, view):
        scr = self.app.screen
        return "\n".join(
            "".join(scr.ch[(view.y + y) * scr.cols + view.x:][:view.w]).rstrip()
            for y in range(view.h))

    def drive(self, script):
        """Run the app until the generator ``script`` ends."""
        app, state = self.app, {"cond": None, "error": None}
        deadline = time.monotonic() + LIMIT

        def step():
            try:
                if time.monotonic() > deadline:
                    raise AssertionError("timed out; screen:\n" + "\n".join(
                        "".join(app.screen.ch[y * app.cols:][:app.cols]).rstrip()
                        for y in range(app.rows)))
                while state["cond"] is None or state["cond"]():
                    state["cond"] = next(script)
            except StopIteration:
                app.quit()
            except BaseException as e:      # noqa: BLE001 - raised again below
                state["error"] = e
                app.quit()
        timer = app.call_every(0.005, step)
        try:
            app.run()
        finally:
            timer.cancel()          # a test may drive the app again
        if state["error"] is not None:
            raise state["error"]


class Shell(Base):
    def test_a_command_in_the_default_shell_and_its_exit_code(self):
        term = self.start()
        # the quoting keeps the typed line apart from what it prints
        line = "echo got^-it" if WINDOWS else "echo got''-it"

        def script():
            self.assertTrue(term.running)
            self.assertIsNone(term.status)
            term.write(line)
            term.send_key("ENTER")
            yield lambda: "got-it" in self.text(term.view)
            self.tp.feed(*"exit 3")         # through the app's keyboard
            self.tp.feed("ENTER")
            yield lambda: self.exits
            yield lambda: "[exited 3]" in self.text(term.view)
        self.drive(script())
        self.assertEqual(self.exits, [3])
        self.assertEqual(term.status, 3)
        self.assertFalse(term.running)
        self.assertIsNone(term.error)
        self.assertIsInstance(term.view, TerminalView)

    def test_drain_reads_what_came_without_the_loop(self):
        term = self.start([sys.executable, "-c", "print('he' + 're', flush=True); input()"])
        vt = term.view.source.vt
        end = time.monotonic() + LIMIT
        while "here" not in vt.text_range(0, 0, ROWS, COLS) and time.monotonic() < end:
            time.sleep(0.01)            # the loop of the app does not run
            term.drain()
        self.assertIn("here", vt.text_range(0, 0, ROWS, COLS))
        term.close()
        term.drain()                    # nothing to read any more

    def test_whether_the_program_has_started_another(self):
        code = ("import subprocess, sys\n"
                "def one(): return subprocess.Popen([sys.executable, '-c', 'input()'], "
                "stdin=subprocess.PIPE)\n"
                "input(); kids = [one() for _ in range(3)]; print('three', flush=True)\n"
                "input(); [k.communicate() for k in kids]; print('none', flush=True); input()")
        term = self.start(_one_py(code))
        if not WINDOWS:
            self.assertIsNone(term.alone())
            return
        self.assertIs(term.alone(), True)

        def script():
            for word, alone in (("three", False), ("none", True)):
                term.send_key("ENTER")
                yield lambda word=word: word in self.text(term.view)
                self.assertIs(term.alone(), alone)
            term.send_key("ENTER")
            yield lambda: self.exits
        self.drive(script())
        self.assertIsNone(term.alone())

    @unittest.skipUnless(WINDOWS, "a job object")
    def test_what_cannot_be_told_is_none(self):
        from console_ui import _conpty
        with mock.patch.object(_conpty, "_job", lambda process: None):
            term = self.start(_py("input()"))
        self.assertIsNone(term.alone())
        term = self.start(_one_py("input()"))
        with mock.patch.object(_conpty._api, "QueryInformationJobObject", return_value=0), \
                mock.patch.object(_conpty.C, "get_last_error", return_value=5):
            self.assertIsNone(term.alone())
        self.assertIs(term.alone(), True)

    @unittest.skipUnless(WINDOWS, "a job object")
    def test_the_end_of_all_takes_the_oldest_first(self):
        """A program, its child and the child of that: each is ended and
        waited for before the one it started, and none is left."""
        from console_ui import _conpty
        inner = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'input()'], " \
                "stdin=subprocess.PIPE); print('up', flush=True); input()"
        code = ("import subprocess, sys\n"
                "kid = subprocess.Popen([sys.executable, '-c', %r], stdin=subprocess.PIPE, "
                "stdout=subprocess.PIPE)\n"
                "kid.stdout.readline(); print('three', flush=True); input()" % inner)
        term = self.start(_one_py(code))
        ended, real = [], _conpty._winapi.TerminateProcess

        def end(process, status):
            # what was ended before must be gone by now
            gone = [_conpty._winapi.WaitForSingleObject(one, 0) == 0 for _age, one in ended]
            copy = _conpty._winapi.DuplicateHandle(
                _conpty._winapi.GetCurrentProcess(), process, _conpty._winapi.GetCurrentProcess(),
                0, False, _conpty._winapi.DUPLICATE_SAME_ACCESS)
            ended.append((_conpty._born(process), copy))
            self.assertTrue(all(gone))
            return real(process, status)

        def script():
            yield lambda: "three" in self.text(term.view)
            me = _conpty._winapi.GetCurrentProcess()
            # (a handle of our own: the terminal closes its one when the program is gone)
            job = _conpty._winapi.DuplicateHandle(me, term._term._job, me, 0, False,
                                                  _conpty._winapi.DUPLICATE_SAME_ACCESS)
            found = _conpty._JobList()

            def empty():
                return bool(_conpty._api.QueryInformationJobObject(
                    job, 3, _conpty.C.byref(found), _conpty.C.sizeof(found), None)
                ) and found.listed == 0
            try:
                with mock.patch.object(_conpty._winapi, "TerminateProcess", end):
                    term._term._terminate()
                yield empty
                yield lambda: self.exits
            finally:
                _conpty._winapi.CloseHandle(job)
        try:
            self.drive(script())
            ages = [age for age, _one in ended]
            self.assertGreaterEqual(len(ages), 3)
            self.assertEqual(ages, sorted(ages))
            self.assertNotIn(0, ages)
        finally:
            for _age, one in ended:
                _conpty._winapi.CloseHandle(one)

    def test_the_last_output_is_shown_before_the_exit_is_reported(self):
        for i in range(5):
            del self.exits[:]
            seen = []
            term = self.start(
                _py("for i in range(300): print('row', i)\nraise SystemExit(%d)" % i),
                add=False, on_exit=lambda st: seen.append(
                    (st, "\n".join(term._term.vt.text()))))

            def script():
                yield lambda: seen
            self.drive(script())
            self.assertEqual(seen[0][0], i)
            self.assertIn("row 299", seen[0][1])

    def test_a_missing_program_raises(self):
        with self.assertRaises(OSError):
            ShellTerminal(self.app, [os.path.join(sys.executable, "no-such-child")])
        self.assertEqual(self.app._readers, {})


class Child(Base):
    SIZE = ("import os\nwhile True:\n"
            "    print('size=%dx%d' % tuple(os.get_terminal_size()))\n    input()\n")

    def test_the_program_follows_the_size(self):
        term = self.start(_py(self.SIZE))

        def script():
            yield lambda: "size=%dx%d" % (COLS, ROWS) in self.text(term.view)
            term.view.w, term.view.h = 44, 10       # as a layout does it
            self.app.invalidate()
            yield lambda: term._term.vt.cols == 44
            term.write(b"\r")
            yield lambda: "size=44x10" in self.text(term.view)
            term.view.w, term.view.h = 50, 11       # by hand, before a draw
            term.resize(50, 11)
            term.write(b"\r")
            yield lambda: "size=50x11" in self.text(term.view)
        self.drive(script())

    def test_env_and_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = ("import os; print('[%s][%s][%s]' % (os.environ.get('SHT_ADD'), "
                    "os.environ.get('SHT_DROP'), os.environ.get('SHT_KEEP')));"
                    "print('here=' + os.path.basename(os.getcwd()))")
            drop = "sht_drop" if WINDOWS else "SHT_DROP"    # no case on Windows
            with mock.patch.dict(os.environ, {"SHT_DROP": "x", "SHT_KEEP": "kept"}):
                term = self.start(_py(code), cwd=tmp,
                                  env={"SHT_ADD": "\u017c=1", drop: None,
                                       "PYTHONIOENCODING": "utf-8"})

            def script():
                yield lambda: self.exits
                yield lambda: "[exited 0]" in self.text(term.view)
            self.drive(script())
            text = self.text(term.view)
            if not WINDOWS:             # (the console's code page decides there)
                self.assertIn("\u017c=1", text)
            self.assertIn("=1][None][kept]", text)
            self.assertIn("here=" + os.path.basename(tmp), text)

    def test_title(self):
        titles = []
        term = self.start(_py("print('\\x1b]0;my title\\x07ready'); input()"),
                          on_title=titles.append)

        def script():
            yield lambda: "my title" in titles
        self.drive(script())
        self.assertEqual(term.title, "my title")
        self.assertEqual(titles.count("my title"), 1)

    def test_paste_and_many_small_writes(self):
        term = self.start(_py("print('ready')\n"
                              "print('p=' + input() + '.')\n"
                              "print('n=%d' % len(input()))"))

        def script():
            yield lambda: "ready" in self.text(term.view)
            term.paste("pasted text")
            term.write(b"\r")
            yield lambda: "p=pasted text." in self.text(term.view)
            for _ in range(300):
                term.write(b"x")
            term.write("\r")
            yield lambda: "n=300" in self.text(term.view)
        self.drive(script())

    def test_scrollback_and_copy_mode(self):
        copied = []
        term = self.start(_py("for i in range(100): print('line %d.' % i)\ninput()"),
                          history_limit=50)
        view = term.view

        def script():
            yield lambda: "line 99." in self.text(view)
            self.assertNotIn("line 80.", self.text(view))
            self.tp.feed("SHIFT_PGUP", "PGUP")
            yield lambda: "line 80." in self.text(view)
            self.assertTrue(view.copy_mode)
            self.tp.feed("HOME", "SHIFT_END", "y")
            yield lambda: copied
            self.assertFalse(view.copy_mode)
            yield lambda: "line 99." in self.text(view)
        with mock.patch.object(self.app, "copy", copied.append):
            self.drive(script())
        self.assertRegex(copied[0], r"^line \d+\.$")
        self.assertLessEqual(view.source.history, 50)
        self.assertGreater(view.source.history, 20)

    def test_the_screen_stays_after_the_exit(self):
        term = self.start(_py("print('bye')"))

        def script():
            yield lambda: self.exits
            self.tp.feed("x", "ENTER", ("PASTE", "zzz"))
            term.write("late")
            term.view.w -= 5
            yield lambda: term._term.vt.cols == COLS - 5
            term.close()
            term.close()
            self.app.invalidate()
            yield lambda: "[exited 0]" in self.text(term.view)
            self.assertIn("bye", self.text(term.view))
        self.drive(script())
        self.assertEqual(self.exits, [0])
        self.assertEqual(term.status, 0)


class Close(Base):
    def test_close_ends_the_program_and_tells_nobody(self):
        term = self.start(_py("import time\nprint('ready')\ntime.sleep(60)"))

        def script():
            yield lambda: "ready" in self.text(term.view)
            t0 = time.monotonic()
            term.close()
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertFalse(term.running)
            yield lambda: term.status is not None
        self.drive(script())
        self.assertNotEqual(term.status, 0)
        self.assertEqual(self.exits, [])

    def test_close_right_after_the_start_leaves_no_program(self):
        # on Windows such a program can miss that its console was closed
        terms = [self.start(_py("input()"), add=False) for _ in range(4)]

        def script():
            for term in terms:
                term.close()
            yield lambda: all(term.status is not None for term in terms)
        self.drive(script())
        self.assertEqual(self.exits, [])

    def test_a_flood_does_not_starve_the_loop_and_ends_complete(self):
        beats = []
        term = self.start(_py("for i in range(1000): print('row', i)"))
        self.app.call_every(0.01, lambda: beats.append(time.monotonic()))

        def script():
            yield lambda: self.exits
            yield lambda: "row 999" in self.text(term.view)
        self.drive(script())
        gaps = [b - a for a, b in zip(beats, beats[1:])]
        self.assertLess(max(gaps), 1.0)

    def test_two_terminals_in_windows_of_one_desk(self):
        a = self.start(_py("print('first'); input(); print('more')"), add=False)
        b = self.start(_py("print('second'); input()"), add=False)
        desk = Desk([Window("a", "A", a.view, spot=(0.0, 0.0, 28, 8), raw=True),
                     Window("b", "B", b.view, spot=(1.0, 0.0, 28, 8), raw=True)],
                    taskbar=False)
        desk.x, desk.y, desk.w, desk.h = 0, 0, COLS, ROWS
        self.app.add(desk)

        def script():
            yield lambda: ("first" in self.text(a.view)
                           and "second" in self.text(b.view))
            self.tp.feed("ENTER")               # the top window is b
            yield lambda: self.exits == [0]
            self.assertTrue(a.running)
            a.write(b"\r")
            yield lambda: "more" in self.text(a.view)
            yield lambda: self.exits == [0, 0]
        self.drive(script())

    def test_a_failed_emulator_closes_the_terminal(self):
        term = self.start(_py("print('ready')\nwhile True: print(input())"))

        class Broken(vtmod.PyVt):
            failed = True

            def feed(self, data):
                raise RuntimeError("the native terminal emulator failed: test")

        def script():
            yield lambda: "ready" in self.text(term.view)
            term._term.vt = Broken(COLS, ROWS)
            term.write(b"x\r")
            yield lambda: "emulator failed: pane closed" in self.text(term.view)
            yield lambda: term.status is not None
        self.drive(script())
        self.assertIn("failed", term.error)
        self.assertFalse(term.running)
        self.assertEqual(self.exits, [])


    def test_input_that_does_not_fit_is_refused_whole(self):
        term = self.start(_py("print('ready')\nprint('got=' + input() + '.')"))
        big = "x" * ((1 << 20) + 1)

        def script():
            yield lambda: "ready" in self.text(term.view)
            self.assertIs(term.write(big), False)
            self.assertIs(term.paste(big), False)
            self.assertEqual(term.dropped, 2 * len(big))
            term.view.on_paste(big, self.app)           # through the app
            self.assertEqual(term.dropped, 3 * len(big))
            self.assertIs(term.write(b""), True)
            self.assertIs(term.paste("ok"), True)
            self.assertIs(term.send_key("ENTER"), True)
            yield lambda: "got=ok." in self.text(term.view)
            yield lambda: self.exits
            self.assertIs(term.write(b"x"), False)      # nobody there
            self.assertIs(term.paste("x"), False)
        self.drive(script())
        self.assertEqual(term.dropped, 3 * len(big))


class Import(unittest.TestCase):
    def test_importing_starts_nothing_and_loads_no_backend(self):
        code = ("import sys, subprocess, threading\n"
                "n = threading.active_count()\n"
                "import console_ui.widgets_shell as w\n"
                "assert w.__all__ == ['ShellTerminal']\n"
                "assert 'console_ui._conpty' not in sys.modules\n"
                "assert 'console_ui.ptyproc' not in sys.modules\n"
                "assert threading.active_count() == n\n")
        subprocess.run([sys.executable, "-c", code], cwd=REPO, check=True, timeout=30)

    def test_the_windows_backend_imports_everywhere(self):
        code = ("import os, sys\n"
                "import console_ui._conpty as c\n"
                "assert (c._api is None) == (os.name != 'nt')\n"
                "if c._api is None:\n"
                "    try:\n"
                "        c.WindowsShell(None)\n"
                "    except OSError:\n"
                "        sys.exit(0)\n"
                "    sys.exit('no OSError')\n")
        subprocess.run([sys.executable, "-c", code], cwd=REPO, check=True, timeout=30)


@unittest.skipUnless(WINDOWS, "the Windows environment block")
class Environment(unittest.TestCase):
    def test_block(self):
        from console_ui._conpty import _environment
        self.assertIsNone(_environment(None))
        with mock.patch.dict(os.environ, {"PATH": "p", "B": "2"}, clear=True):
            self.assertEqual(_environment({"Path": "q", "a": 1, "b": None})[:],
                             "a=1\0Path=q\0\0")
            self.assertEqual(_environment({"PATH": None, "B": None})[:], "\0\0")
        for bad in ({"A=B": "1"}, {"": "1"}, {"A\0": "1"}, {"A": "1\0B=2"}):
            with self.assertRaises(ValueError):
                _environment(bad)


class _Watched(object):
    """A handle on a process of a Windows test: it stays that process's
    after the end, whatever becomes of the id."""

    def __init__(self, test, pid):
        import _winapi
        self.api = _winapi
        try:                                # SYNCHRONIZE | TERMINATE
            self.handle = _winapi.OpenProcess(0x100001, False, pid)
        except OSError:
            self.handle = None              # gone already
            return
        test.addCleanup(self._close)

    def gone(self, secs):
        return self.handle is None or self.api.WaitForSingleObject(
            self.handle, int(secs * 1000)) == 0

    def _close(self):
        if not self.gone(0):
            self.api.TerminateProcess(self.handle, 1)
        self.api.CloseHandle(self.handle)


#: Starts a program that no console can reach, and tells its id.
DETACHED = ("import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],\n"
            "                     creationflags=8, close_fds=True)\n"     # DETACHED_PROCESS
            "open(sys.argv[1], 'w').write(str(p.pid) + '.')\n")


@unittest.skipUnless(WINDOWS, "a PTY hangs up by itself when its master is closed")
class Orphans(Base):
    def _host(self, end, setup="", argv=None):
        """The program of a host process that starts a terminal, runs
        ``end`` and never calls ``close()``."""
        code = ("import os, sys, time\n"
                "from console_ui.app import App\n"
                "from console_ui.transport import PipeTransport\n"
                "from console_ui.widgets_shell import ShellTerminal\n"
                "from console_ui import _conpty\n"
                "%s\n"
                "app = App(transport=PipeTransport(60, 12), cols=60, rows=12)\n"
                "term = ShellTerminal(app, %r)\n"
                "print(term._term.pid, term._term._job is not None, flush=True)\n"
                "%s\n" % (setup, argv or _py("import time; time.sleep(30)"), end))
        done = subprocess.run([sys.executable, "-c", code], cwd=REPO, timeout=LIMIT,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, universal_newlines=True)
        self.assertTrue(done.stdout, done.stderr)
        pid, job = done.stdout.split()
        return _Watched(self, int(pid)), job == "True", done

    def _pid_in(self, path, secs=10):
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            try:
                with open(path) as f:
                    text = f.read()
            except OSError:
                text = ""
            if text.endswith("."):
                return int(text[:-1])
            time.sleep(0.01)
        self.fail("the program did not start")

    def test_the_program_ends_with_the_host(self):
        for end in ("", "raise ValueError('unhandled')", "os._exit(3)"):
            with self.subTest(end=end):
                child, job, _done = self._host(end)
                self.assertTrue(job)
                self.assertTrue(child.gone(3))

    def test_without_a_job_the_atexit_handler_ends_it(self):
        child, job, _done = self._host("", setup="_conpty._job = lambda process: None")
        self.assertFalse(job)
        self.assertTrue(child.gone(3))

    def test_a_job_that_cannot_be_assigned_does_not_stop_the_start(self):
        from console_ui import _conpty
        with mock.patch.object(_conpty._api, "AssignProcessToJobObject", return_value=0):
            term = self.start(_py("print('ready')"))
        self.assertIsNone(term._term._job)

        def script():
            yield lambda: self.exits == [0]
        self.drive(script())

    def test_what_the_program_started_ends_with_the_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pid")
            wait = ("while not (os.path.exists(%r) and open(%r).read().endswith('.')):\n"
                    "    time.sleep(0.01)\n"
                    "os._exit(3)" % (path, path))
            code = DETACHED + "import time; time.sleep(30)"
            child, _job, _done = self._host(wait, argv=_py(code) + [path])
            other = _Watched(self, self._pid_in(path))
            self.assertTrue(child.gone(3))
            self.assertTrue(other.gone(3))

    def test_what_the_program_left_running_outlives_the_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pid")
            term = self.start(_py(DETACHED) + [path])

            def script():
                yield lambda: self.exits
            self.drive(script())
            other = _Watched(self, self._pid_in(path))
            term.close()
            self.assertIsNotNone(other.handle)
            self.assertFalse(other.gone(0.3))


@unittest.skipUnless(WINDOWS, "CreateProcess")
class Start(Base):
    def test_a_nul_is_refused(self):
        from console_ui import _conpty
        with mock.patch.object(_conpty, "_start") as start:
            for argv, cwd in ((["cmd.exe", "/c", "echo a\0b"], None),
                              (["cmd\0.exe"], None), (["cmd.exe"], "C:\\\0x")):
                with self.assertRaises(ValueError):
                    ShellTerminal(self.app, argv, cwd=cwd)
        start.assert_not_called()

    def test_the_default_shell_without_comspec_is_a_full_path(self):
        from console_ui import _conpty
        with mock.patch.dict(os.environ):
            os.environ.pop("COMSPEC", None)
            os.environ["SystemRoot"] = "X:\\Win"
            self.assertEqual(_conpty._default_shell(), "X:\\Win\\System32\\cmd.exe")
            del os.environ["SystemRoot"]
            self.assertEqual(_conpty._default_shell(), "C:\\Windows\\System32\\cmd.exe")
        with mock.patch.dict(os.environ):
            os.environ.pop("COMSPEC", None)
            term = self.start()

        def script():
            term.write("exit 4\r")
            yield lambda: self.exits == [4]
        self.drive(script())

    def test_a_worker_that_cannot_start_leaves_nothing(self):
        from console_ui import _conpty
        real, spawn = threading.Thread.start, _conpty._spawn
        for good in range(3):               # which start() fails
            with self.subTest(good=good):
                got, calls = [], []

                def spying(*args):
                    got.append(spawn(*args))
                    return got[0]

                def start(thread):
                    calls.append(thread)
                    if len(calls) > good:
                        raise RuntimeError("can't start new thread")
                    real(thread)

                closed = mock.Mock(side_effect=_conpty._api.ClosePseudoConsole)
                with mock.patch.object(_conpty, "_spawn", spying), \
                        mock.patch.object(_conpty._api, "ClosePseudoConsole", closed), \
                        mock.patch.object(threading.Thread, "start", start):
                    with self.assertRaisesRegex(RuntimeError, "new thread"):
                        ShellTerminal(self.app, _py("import time; time.sleep(30)"))
                reader, writer, _console, _process, _job, pid = got[0]
                self.assertTrue(_Watched(self, pid).gone(3))
                self.assertEqual(closed.call_count, 1)
                for thread in calls[:good]:
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
                for fd in (reader, writer):
                    with self.assertRaises(OSError):
                        os.fstat(fd)
                self.assertFalse([s for s in _conpty._live if s.pid == pid])


@unittest.skipUnless(WINDOWS, "CreateProcess")
class Search(Base):
    """Which file a program name starts. The programs are copies: of cmd.exe,
    which exits with the code it is told, and of hostname.exe, which cannot
    take that argument and exits with 1."""

    ARGS = ["/c", "exit 7"]

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._remove, tmp)
        # (the long name: the temporary directory can be a short one)
        self.tmp = os.path.realpath(tmp.name)
        self.on_path = self.folder("on path")
        self.untrusted = self.folder("untrusted")
        # Windows leaves the current directory out when this is set
        patch = mock.patch.dict(os.environ, {
            "PATH": self.on_path + ";" + os.environ["PATH"], "PATHEXT": ".COM;.EXE;.BAT;.CMD"})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)

    @staticmethod
    def _remove(tmp):
        for _ in range(100):                # a program just ended can still hold its file
            try:
                tmp.cleanup()
                return
            except OSError:
                time.sleep(0.05)

    def folder(self, *names):
        path = os.path.join(self.tmp, *names)
        os.makedirs(path, exist_ok=True)
        return path

    def put(self, folder, name="sht_tool.exe", good=True):
        source = "cmd.exe" if good else "hostname.exe"
        path = os.path.join(folder, name)
        shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", source), path)
        return path

    def script(self, folder, name, text="exit /b 5"):
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write("@echo off\n%s\n" % text)
        return path

    def in_directory(self, path):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(path)

    def exit_code(self, argv, **kw):
        del self.exits[:]
        term = self.start(argv, **kw)

        def script():
            yield lambda: self.exits
        self.drive(script())
        self.shown = "\n".join(term._term.vt.text())
        return self.exits[0]

    def test_a_program_planted_in_the_current_directory_does_not_run(self):
        self.put(self.on_path)
        self.put(self.untrusted, good=False)
        self.in_directory(self.untrusted)
        for name in ("sht_tool", "sht_tool.exe", "SHT_TOOL.EXE"):
            with self.subTest(name=name):
                self.assertEqual(self.exit_code([name] + self.ARGS), 7)
                self.assertEqual(
                    self.exit_code([name] + self.ARGS, cwd=self.untrusted), 7)

    def test_a_program_only_in_the_current_directory_is_not_found(self):
        from console_ui import _conpty
        self.put(self.untrusted)
        self.in_directory(self.untrusted)
        drive, rest = os.path.splitdrive(self.untrusted)
        path = ";;.;\"\";%s;%s;..\\untrusted;%s" % (drive, rest, os.environ["PATH"])
        threads, live = threading.active_count(), len(_conpty._live)
        with mock.patch.dict(os.environ, {"PATH": path}), \
                mock.patch.object(_conpty._api, "CreatePseudoConsole") as console, \
                mock.patch.object(_conpty.os, "pipe") as pipe:
            for name in ("sht_tool", "sht_tool.exe", "no-such-program", ""):
                with self.subTest(name=name):
                    with self.assertRaises(FileNotFoundError) as cm:
                        ShellTerminal(self.app, [name], cwd=self.untrusted)
                    self.assertEqual(cm.exception.filename, name)
        console.assert_not_called()
        pipe.assert_not_called()
        self.assertEqual(threading.active_count(), threads)
        self.assertEqual(len(_conpty._live), live)

    def test_a_relative_name_with_a_directory_is_the_callers_choice(self):
        self.put(self.folder("work"))
        self.put(self.folder("work", "sub"))
        self.put(self.untrusted, good=False)
        self.put(self.folder("untrusted", "sub"), good=False)
        self.in_directory(self.untrusted)
        work = self.folder("work")
        for name in (".\\sht_tool.exe", "sub\\sht_tool", "sub/sht_tool.exe"):
            with self.subTest(name=name):
                self.assertEqual(self.exit_code([name] + self.ARGS, cwd=work), 7)
        self.in_directory(work)             # without cwd: this process's
        self.assertEqual(self.exit_code([".\\sht_tool"] + self.ARGS), 7)
        with self.assertRaises(FileNotFoundError):
            ShellTerminal(self.app, ["sub\\other.exe"])

    def test_the_path_in_env_is_the_one_searched(self):
        self.put(self.on_path, good=False)
        self.put(self.folder("own"))
        env = {"Path": '.;"%s"' % self.folder("own")}
        self.assertEqual(self.exit_code(["sht_tool"] + self.ARGS, env=env), 7)
        with self.assertRaises(FileNotFoundError):
            ShellTerminal(self.app, ["hostname"], env=env)
        # one that env does not set, or removes, is this process's
        for env in ({"X": "1"}, {"PATH": None}):
            self.assertEqual(self.exit_code(["sht_tool"] + self.ARGS, env=env), 1)

    def test_extensions_in_the_order_of_pathext(self):
        from console_ui import _conpty
        for name in ("sht_tool.exe", "sht_tool.cmd", "sht_tool.py", "sht_tool"):
            self.script(self.on_path, name)
        for pathext, want in ((".PY;.CMD;.EXE", ".cmd"), (".EXE;.CMD", ".exe"),
                              (".PY", ".exe"), ("", ".exe")):
            found = _conpty._find("sht_tool", env={"PathExt": pathext})
            self.assertEqual(found, os.path.join(self.on_path, "sht_tool" + want))

    def test_a_batch_file_by_its_bare_name(self):
        self.script(self.on_path, "sht_batch.cmd",
                    "echo a=[%~1] b=[%~2] n=[%~n0]\nexit /b 5")
        self.script(self.untrusted, "sht_batch.cmd", "exit /b 1")
        self.put(self.untrusted, "cmd.exe", good=False)
        self.in_directory(self.untrusted)
        for name in ("sht_batch", "sht_batch.cmd"):
            with self.subTest(name=name):
                self.assertEqual(self.exit_code([name, "x y", "z"]), 5)
                self.assertIn("a=[x y] b=[z] n=[sht_batch]", self.shown)
        self.assertEqual(self.exit_code(["sht_batch"]), 5)

    def test_a_batch_file_whose_path_means_something_to_cmd(self):
        folder = self.folder("a & exit 1 & %SystemRoot% ^ (b)")
        self.script(folder, "it's %OS% & x.cmd", "echo a=[%~1]\nexit /b 5")
        self.assertEqual(self.exit_code([".\\it's %OS% & x.cmd", "x y"], cwd=folder), 5)
        self.assertIn("a=[x y]", self.shown)
        # Windows ignores a trailing dot: it is still a batch file
        self.assertEqual(self.exit_code([".\\it's %OS% & x.cmd."], cwd=folder), 5)

    def test_a_bare_comspec_is_searched_like_any_name(self):
        self.put(self.on_path, "sht_shell.exe")
        self.put(self.untrusted, "sht_shell.exe", good=False)
        self.in_directory(self.untrusted)
        with mock.patch.dict(os.environ, {"COMSPEC": "sht_shell.exe"}):
            term = self.start()

        def script():
            term.write("exit 4\r")
            yield lambda: self.exits
        self.drive(script())
        self.assertEqual(self.exits, [4])


if __name__ == "__main__":
    unittest.main()

"""
U7.1 (conmux plan): ``LocalTerminal`` (``console_ui/widgets_localterm.py``).

A child process on a PTY, drawn by a ``TerminalView`` inside a real
``App.run()`` loop on a ``PipeTransport`` (no terminal). ``sh -c`` scripts
stand in for programs; vim, less and bash run when they are installed.

* output appears in the view's cells; typed keys reach the child (``cat``,
  ``read``); application cursor keys follow the child's modes;
* the emulator's replies go back to the child (a cursor position report);
* a resized view resizes the PTY (``stty size``);
* a child that exits reports its status (exit code, signal) and the view
  shows ``[exited N]``;
* ``close()`` leaves no zombie and no descriptor, also for a child that
  ignores SIGHUP (SIGKILL after ``kill_after``);
* a flood (``yes | head -n 200000``) keeps the loop's timers running and
  ends with the right last lines;
* a write the child does not take at once is queued, not blocked on;
* synchronized output (mode 2026): an update is shown when it ends, never in
  the middle; one that does not end is shown after ``SYNC_TIMEOUT``; a view
  on a frozen source draws what it drew last;
* Windows: constructing one raises ``OSError``.

The loop is driven by a generator: each ``yield`` hands back a condition
the loop waits for (a timer checks it every 2 ms); nothing sleeps.
"""
import os
import shutil
import sys
import tempfile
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
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui import vt as vtmod  # noqa: E402
from console_ui import widgets_localterm  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets_localterm import LocalTerminal, VtSource  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402

POSIX = os.name == "posix" and sys.platform != "win32"
COLS, ROWS = 40, 10
SH = "/bin/sh"


class _RawStub:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False


def _fds():
    try:
        return sorted(os.listdir("/proc/self/fd"))
    except OSError:
        return None


class Rig(object):
    """An app with one terminal and the machinery to wait on it."""

    def __init__(self, argv, cols=COLS, rows=ROWS, **kw):
        self.tp = PipeTransport(cols, rows)
        self.patch = mock.patch.object(keyboard, "RawMode", _RawStub)
        self.patch.start()
        self.app = App(transport=self.tp, cols=cols, rows=rows)
        self.app.caret_blink = 0
        self.app.intro_fade = False
        self.app.tick_interval = 0.2
        self.exits = []
        self.fds_before = _fds()
        self.term = LocalTerminal(self.app, argv, 0, 0, cols, rows,
                                  on_exit=self.exits.append, **kw)
        self.app.add(self.term.view)
        self.app.key_capture = self.term.view.capture
        self.error = None

    def close(self):
        try:
            self.term.close()
        finally:
            self.patch.stop()
            self.tp.close()

    # ---- what is on the screen -----------------------------------------------
    def rows(self):
        """The view's rows as drawn into the app's screen."""
        scr = self.app.screen
        v = self.term.view
        out = []
        for y in range(v.h):
            i = (v.y + y) * scr.cols + v.x
            out.append("".join(scr.ch[i:i + v.w]).rstrip())
        return out

    def text(self):
        return "\n".join(self.rows())

    def has(self, needle):
        return lambda: needle in self.text()

    def type(self, *keys):
        self.tp.feed(*keys)

    # ---- the loop -------------------------------------------------------------
    def drive(self, script, timeout=20.0):
        """Run the app until ``script`` (a generator of conditions) ends."""
        app = self.app
        it = script(self)
        state = {"cond": None}
        deadline = time.monotonic() + timeout

        def step():
            if self.error is not None:
                return
            try:
                if time.monotonic() > deadline:
                    raise AssertionError("timed out; screen:\n%s" % self.text())
                while True:
                    cond = state["cond"]
                    if cond is not None and not cond():
                        return
                    state["cond"] = next(it)
            except StopIteration:
                app.quit()
            except BaseException as e:      # noqa: BLE001 - re-raised after run()
                self.error = e
                app.quit()
        app.call_every(0.002, step)
        app.run()
        if self.error is not None:
            raise self.error


def _run(test, argv, script, **kw):
    rig = Rig(argv, **kw)
    test.addCleanup(rig.close)
    rig.drive(script)
    return rig


def _sh(code):
    return [SH, "-c", code]


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Basics(unittest.TestCase):
    def test_output_appears_in_the_view(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("printf 'hello\\nworld\\n'"), script)
        rows = rig.rows()
        self.assertEqual(rows[0], "hello")
        self.assertEqual(rows[1], "world")
        self.assertEqual(rig.exits, [0])
        self.assertEqual(rig.term.status, 0)

    def test_the_child_sees_a_terminal_named_xterm_256color(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("echo $TERM $COLORTERM; test -t 0 && echo tty"), script)
        self.assertEqual(rig.rows()[:2], ["xterm-256color truecolor", "tty"])

    def test_env_adds_and_removes(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("echo [$FOO][${HOME-unset}]"), script,
                   env={"FOO": "bar", "HOME": None})
        self.assertEqual(rig.rows()[0], "[bar][unset]")

    def test_colours_come_from_the_palette_and_the_theme_roles(self):
        def script(r):
            yield r.has("[exited 0]")
        palette = ["#%02x0000" % (i + 1) for i in range(16)] + ["#000000"] * 240
        rig = _run(self, _sh("printf '\\033[31mred\\033[0m plain'"), script,
                   palette=palette)
        scr = rig.app.screen
        self.assertEqual(scr.fg[0], palette[1])
        self.assertEqual(scr.fg[4], "text")          # default fg: the theme's role
        self.assertEqual(scr.bg[0], "winBg")

    def test_title_is_exposed_and_reported(self):
        titles = []

        def script(r):
            yield r.has("[exited 0]")
        rig = Rig(_sh("printf '\\033]0;my title\\007'"), on_title=titles.append)
        self.addCleanup(rig.close)
        rig.drive(script)
        self.assertEqual(rig.term.title, "my title")
        self.assertEqual(titles, ["my title"])

    def test_typed_keys_reach_cat(self):
        def script(r):
            yield lambda: r.rows()[0] == "" or True
            r.type("h", "i", "ENTER")
            yield lambda: sum(1 for row in r.rows() if row == "hi") >= 2
            r.type("CTRL_D")
            yield r.has("[exited 0]")
        rig = _run(self, ["cat"], script)
        self.assertEqual(rig.rows()[:2], ["hi", "hi"])

    def test_read_gets_the_line(self):
        def script(r):
            r.type("a", "b", "ENTER")
            yield r.has("got:ab")
            yield r.has("[exited 0]")
        _run(self, _sh("read x; echo got:$x"), script)

    def test_application_cursor_keys_follow_the_child(self):
        def script(r):
            yield r.has("ready")
            r.type("UP", "ENTER")
            yield r.has("^[OA")
            r.type("CTRL_D")
            yield r.has("[exited 0]")
        _run(self, _sh("printf '\\033[?1h'; echo ready; cat -v"), script)

    def test_bracketed_paste_wraps_the_text(self):
        def script(r):
            yield r.has("ready")
            r.type(("PASTE", "x y"), "ENTER")
            yield r.has("^[[200~x y^[[201~")
            r.type("CTRL_D")
            yield r.has("[exited 0]")
        _run(self, _sh("printf '\\033[?2004h'; echo ready; cat -v"), script)

    def test_a_reply_to_a_query_reaches_the_child(self):
        # the child asks "where is the cursor?" (CSI 6 n); the emulator's
        # answer goes through the master back to its stdin
        child = ("import os, sys, termios, tty\n"
                 "tty.setraw(0)\n"
                 "os.write(1, b'\\x1b[6n')\n"
                 "buf = b''\n"
                 "while not buf.endswith(b'R'):\n"
                 "    buf += os.read(0, 32)\n"
                 "os.write(1, b'\\r\\nGOT ' + repr(buf).encode() + b'\\r\\n')\n")

        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, [sys.executable, "-c", child], script)
        self.assertIn("GOT b'\\x1b[1;1R'", rig.text())

    def test_the_view_is_the_terminal_size(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("stty size"), script, cols=33, rows=7)
        self.assertEqual(rig.rows()[0], "7 33")
        self.assertEqual((rig.term.vt.cols, rig.term.vt.rows), (33, 7))


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Resize(unittest.TestCase):
    def test_a_resized_view_resizes_the_pty(self):
        code = ('trap "stty size; exit 0" WINCH; echo ready; '
                'while :; do sleep 5 & wait $!; done')

        def script(r):
            yield r.has("ready")
            v = r.term.view
            v.w, v.h = 52, 12
            r.app.invalidate()
            yield r.has("12 52")
            yield r.has("[exited 0]")
        rig = _run(self, _sh(code), script)
        self.assertEqual((rig.term.vt.cols, rig.term.vt.rows), (52, 12))

    def test_resize_method(self):
        code = ('trap "stty size; exit 0" WINCH; echo ready; '
                'while :; do sleep 5 & wait $!; done')

        def script(r):
            yield r.has("ready")
            r.term.resize(30, 8)
            yield r.has("8 30")
            yield r.has("[exited 0]")
        _run(self, _sh(code), script)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Exit(unittest.TestCase):
    def test_exit_status_is_reported_once(self):
        def script(r):
            yield r.has("[exited 7]")
        rig = _run(self, _sh("echo bye; exit 7"), script)
        self.assertEqual(rig.exits, [7])
        self.assertEqual(rig.term.status, 7)
        self.assertIsNone(rig.term.fd)
        self.assertTrue(rig.term.reaped)
        self.assertEqual(rig.rows()[0], "bye")
        self.assertEqual(rig.rows()[1], "[exited 7]")

    def test_a_signal_is_a_negative_status(self):
        def script(r):
            yield r.has("[exited by signal 9]")
        rig = _run(self, _sh("kill -9 $$"), script)
        self.assertEqual(rig.exits, [-9])

    def test_keys_after_the_exit_are_spent(self):
        def script(r):
            yield r.has("[exited 0]")
            r.type("x", "ENTER", ("PASTE", "zzz"))
            yield lambda: True
        rig = _run(self, _sh("exit 0"), script)
        self.assertEqual(rig.exits, [0])

    def test_a_missing_program_raises_in_the_constructor(self):
        app = App(transport=PipeTransport(COLS, ROWS), cols=COLS, rows=ROWS)
        with self.assertRaises(OSError):
            LocalTerminal(app, ["/nonexistent/program"])
        self.assertEqual(app._readers, {})

    def test_no_zombie_and_no_descriptor_after_an_exit(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("exit 0"), script)
        with self.assertRaises(ChildProcessError):
            os.waitpid(rig.term.pid, os.WNOHANG)
        rig.tp.close()
        if rig.fds_before is not None:
            self.assertEqual(_fds(), rig.fds_before)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Close(unittest.TestCase):
    def _closed(self, code, **kw):
        def script(r):
            yield r.has("ready")
            r.term.close()
            yield lambda: r.term.reaped
        rig = Rig(_sh(code), **kw)
        self.addCleanup(rig.patch.stop)
        rig.drive(script)
        return rig

    def _check_gone(self, rig):
        with self.assertRaises(ChildProcessError):
            os.waitpid(rig.term.pid, os.WNOHANG)
        self.assertIsNone(rig.term.fd)
        self.assertEqual(rig.app._readers, {})
        rig.tp.close()
        if rig.fds_before is not None:
            self.assertEqual(_fds(), rig.fds_before)

    def test_close_hangs_up_and_reaps(self):
        rig = self._closed("echo ready; exec sleep 100")
        self._check_gone(rig)
        self.assertTrue(rig.term.closed)
        self.assertEqual(rig.term.status, -1)           # SIGHUP

    def test_a_child_that_ignores_sighup_is_killed_after_the_timer(self):
        t0 = time.monotonic()
        rig = self._closed('trap "" HUP; echo ready; while :; do sleep 5 & wait $!; done',
                           kill_after=0.1)
        self._check_gone(rig)
        self.assertEqual(rig.term.status, -9)
        self.assertGreaterEqual(time.monotonic() - t0, 0.1)

    def test_close_twice_and_after_exit(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("exit 0"), script)
        rig.term.close()
        rig.term.close()
        self.assertEqual(rig.exits, [0])


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Flood(unittest.TestCase):
    def test_a_flood_keeps_the_loop_alive_and_ends_with_the_last_lines(self):
        gaps = []
        last = [None]

        def beat():
            now = time.monotonic()
            if last[0] is not None:
                gaps.append(now - last[0])
            last[0] = now

        def script(r):
            r.app.call_every(0.01, beat)
            yield r.has("[exited 0]")
        rig = _run(self, _sh("yes | head -n 200000 | nl -ba"), script, cols=60, rows=12)
        rows = rig.rows()
        n = rows.index("[exited 0]")
        self.assertEqual(rows[n - 1].split(), ["200000", "y"])
        self.assertEqual(rows[n - 2].split(), ["199999", "y"])
        # the history holds what scrolled off
        vt = rig.term.vt
        self.assertGreater(vt.top, 150000)
        self.assertTrue(gaps)
        self.assertLess(max(gaps), 1.0, "the loop stalled for %.2f s" % max(gaps))
        self.assertEqual(rig.term.view.source.history, vt.top - vt.history_first)

    def test_a_read_is_one_feed(self):
        feeds = []

        def script(r):
            real = r.term.vt.feed

            def counting(data):
                feeds.append(len(data))
                return real(data)
            r.term.vt.feed = counting
            yield r.has("[exited 0]")
        _run(self, _sh("head -c 300000 /dev/zero | tr '\\0' x"), script, cols=80, rows=24)
        self.assertTrue(feeds)
        self.assertLessEqual(max(feeds), 256 * 1024 + 256)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Backlog(unittest.TestCase):
    def test_input_the_child_does_not_read_is_queued_not_blocked_on(self):
        total = 300000
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fifo = os.path.join(tmp, "go")
        os.mkfifo(fifo)
        code = ("stty raw -echo; echo ready; read x < %s; head -c %d | wc -c"
                % (fifo, total))

        def script(r):
            yield r.has("ready")
            r.term.write(b"x" * total)
            assert len(r.term._wq) > 0, "nothing queued: the PTY took it all"
            assert r.term._wtimer is not None
            # the loop is not blocked: this generator is running on it
            fd = os.open(fifo, os.O_WRONLY)
            os.write(fd, b"go\n")
            os.close(fd)
            yield lambda: not r.term._wq
            yield r.has(str(total))
            yield r.has("[exited 0]")
        rig = _run(self, _sh(code), script)
        self.assertEqual(rig.term.dropped, 0)
        self.assertIsNone(rig.term._wtimer)

    def test_the_queue_is_bounded(self):
        from console_ui import widgets_localterm as wl

        def script(r):
            yield r.has("ready")
            with mock.patch.object(wl, "MAX_QUEUE", 1000):
                r.term._wq = bytearray(b"y" * 990)
                assert r.term.write(b"z" * 11) is False     # whole, not cut
                assert r.term.paste("z" * 100) is False
                assert len(r.term._wq) == 990
                assert r.term.dropped == 111
                assert r.term.write(b"z" * 10) is True
            assert len(r.term._wq) == 1000
            r.term._wq = bytearray()
            r.term.close()
            yield lambda: r.term.reaped
        _run(self, _sh("stty raw -echo; echo ready; sleep 100"), script)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Mouse(unittest.TestCase):
    def test_mouse_goes_to_a_child_that_asked_for_it(self):
        def script(r):
            yield r.has("ready")
            r.type(("MOUSE_DOWN", 3, 2, 0), ("MOUSE_UP", 3, 2, 0), "ENTER")
            yield r.has("^[[<0;4;3M^[[<0;4;3m")
            r.type("CTRL_D")
            yield r.has("[exited 0]")
        _run(self, _sh("printf '\\033[?1000h\\033[?1006h'; echo ready; cat -v"), script)

    def test_without_mouse_mode_the_view_selects(self):
        def script(r):
            yield r.has("[exited 0]")
            v = r.term.view
            r.type(("MOUSE_DOWN", 0, 0, 0), ("MOUSE_DRAG", 4, 0, 0), ("MOUSE_UP", 4, 0, 0))
            yield lambda: v.selection is not None
        rig = _run(self, _sh("printf 'select me\\n'"), script)
        self.assertEqual(rig.term.view.copy_text(), "selec")


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class History(unittest.TestCase):
    def test_scrolled_off_lines_come_back_through_the_view(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("seq 1 100"), script, rows=8)
        src = rig.term.view.source
        self.assertIsInstance(src, VtSource)
        self.assertGreater(src.history, 90)
        first = src.top - src.history
        row = src.history_row(first)
        self.assertEqual("".join(row[0]).strip(), "1")
        self.assertEqual("".join(src.history_row(src.top - 1)[0]).strip(), "94")
        self.assertIsNone(src.history_row(first - 1))
        self.assertIsNone(src.history_row(src.top))
        rig.term.view.scroll_by(5)
        rig.app.invalidate()
        rig.app._compose(rig.app.screen)
        self.assertEqual(rig.rows()[0].strip(), "90")
        self.assertEqual(src.rows_since(0), list(range(8)))

    def test_no_history_on_the_alternate_screen(self):
        def script(r):
            yield r.has("[exited 0]")
        rig = _run(self, _sh("seq 1 50; printf '\\033[?1049hALT'"), script, rows=8)
        self.assertEqual(rig.term.view.source.history, 0)


def _vt_text(r):
    return "\n".join(r.term.vt.text())


def _count_draws(r):
    """The number of frames the view was drawn in, as a one-item list."""
    n = [0]
    view = r.term.view
    draw = view.draw

    def counting(*a, **kw):
        n[0] += 1
        return draw(*a, **kw)
    object.__setattr__(view, "draw", counting)
    return n


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class SyncOutput(unittest.TestCase):
    """Mode 2026: the view shows whole updates."""

    def test_an_update_is_shown_when_it_ends(self):
        seen = {}

        def script(r):
            draws = _count_draws(r)
            yield r.has("first")
            r.type("a", "ENTER")
            yield lambda: "SECOND" in _vt_text(r)
            # the emulator has the open update; frames go on without it
            seen["frozen"] = r.term.source.frozen
            n = draws[0]
            r.app.invalidate()
            yield lambda: draws[0] > n
            r.app.invalidate()
            yield lambda: draws[0] > n + 1
            seen["during"] = r.text()
            r.type("b", "ENTER")
            yield r.has("SECOND done")
            seen["after"] = r.term.source.frozen
            r.type("c", "ENTER")
            yield r.has("[exited 0]")
        with mock.patch.object(widgets_localterm, "SYNC_TIMEOUT", 30.0):
            rig = _run(self, _sh("stty -echo; printf 'first\\n'; read a; "
                                 "printf '\\033[?2026hSECOND'; read b; "
                                 "printf ' done\\033[?2026l\\n'; read c"), script)
        self.assertTrue(seen["frozen"])
        self.assertIn("first", seen["during"])
        self.assertNotIn("SECOND", seen["during"])
        self.assertFalse(seen["after"])
        self.assertIsNone(rig.term._stimer)

    def test_an_update_that_does_not_end_is_shown_after_the_timeout(self):
        t = {}

        def script(r):
            yield lambda: "stuck" in _vt_text(r)
            t["fed"] = time.monotonic()
            t["frozen"] = r.term.source.frozen
            yield r.has("stuck")
            t["shown"] = time.monotonic()
            # from here on the output is shown as it comes
            r.type("a", "ENTER")
            yield r.has("stuck more")
            t["late"] = r.term.source.frozen
            r.type("b", "ENTER")
            yield r.has("[exited 0]")
        _run(self, _sh("stty -echo; printf '\\033[?2026hstuck'; read a; "
                       "printf ' more'; read b"), script)
        self.assertTrue(t["frozen"])
        self.assertGreater(t["shown"] - t["fed"], 0.05)
        self.assertLess(t["shown"] - t["fed"], 2.0)
        self.assertFalse(t["late"])

    def test_a_child_that_dies_inside_an_update_shows_its_screen(self):
        def script(r):
            yield r.has("[exited 0]")
        with mock.patch.object(widgets_localterm, "SYNC_TIMEOUT", 30.0):
            rig = _run(self, _sh("printf 'before \\033[?2026hlast words'"), script)
        self.assertEqual(rig.rows()[0], "before last words")
        self.assertFalse(rig.term.source.frozen)
        self.assertIsNone(rig.term._stimer)


class FrozenView(unittest.TestCase):
    """A ``TerminalView`` on a frozen source (no PTY: runs everywhere)."""

    def setUp(self):
        self.vt = vtmod.Vt(12, 3)
        self.src = VtSource(self.vt)
        self.view = TerminalView(2, 1, 12, 3, self.src)
        self.scr = Screen(20, 6)

    def frame(self, focused=True):
        scr = self.scr
        scr.begin_frame()
        scr.cursor = None
        scr.fill(0, 0, scr.cols, scr.rows, ".", "text", "winBg")
        self.view.draw(scr, 0.0, None, focused)
        scr.end_frame()
        v = self.view
        return ["".join(scr.ch[(v.y + y) * scr.cols + v.x:][:v.w]).rstrip()
                for y in range(v.h)]

    def test_a_frozen_source_is_drawn_as_it_was(self):
        self.vt.feed("one\r\ntwo")
        self.assertEqual(self.frame(), ["one", "two", ""])
        cursor = self.scr.cursor
        self.vt.feed("\x1b[?2026h\x1b[2J\x1b[HNEW")
        self.src.frozen = True
        self.assertEqual(self.frame(), ["one", "two", ""])
        self.assertEqual(self.scr.cursor, cursor)
        self.assertEqual(self.frame(), ["one", "two", ""])
        self.vt.feed(" SCREEN\x1b[?2026l")
        self.src.frozen = False
        self.assertEqual(self.frame(), ["NEW SCREEN", "", ""])
        self.assertNotEqual(self.scr.cursor, cursor)

    def test_a_scroll_inside_the_update_is_caught_up_after_it(self):
        self.vt.feed("a\r\nb\r\nc")
        self.assertEqual(self.frame(), ["a", "b", "c"])
        self.src.frozen = True
        self.vt.feed("\r\nd\r\ne\r\nf\r\ng")
        self.assertEqual(self.frame(), ["a", "b", "c"])
        self.src.frozen = False
        self.assertEqual(self.frame(), ["e", "f", "g"])

    def test_a_view_that_moved_or_kept_nothing_draws_the_grid(self):
        self.vt.feed("one")
        self.src.frozen = True
        # nothing drawn yet: there is nothing to show again
        self.assertEqual(self.frame(), ["one", "", ""])
        self.vt.feed("\rtwo")
        self.assertEqual(self.frame(), ["one", "", ""])
        self.view.x = 3
        self.assertEqual(self.frame(), ["two", "", ""])


FAILED_TEXT = "[terminal emulator failed: pane closed]"


def _poison(vt):
    """Mark ``vt`` failed: a real panic of the native core, the attribute
    on the Python one."""
    from console_ui import _accel
    if vtmod.Vt is vtmod.PyVt or isinstance(vt, vtmod.PyVt):
        vt.failed = True
        return
    core = _accel.core
    try:
        core.VtCore._panic(vt, "index")
    except core.PanicException:
        pass


def _fail_on_feed(vt):
    """Make ``vt.feed`` fail as a failed native emulator does: RuntimeError,
    and ``failed`` is True from then on (works with either core)."""
    def broken(data):
        _poison(vt)
        raise RuntimeError("the native terminal emulator failed in feed: test")
    vt.feed = broken


class _Handle(object):
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _FakeApp(object):
    """The part of ``App`` a ``LocalTerminal`` uses, recorded."""

    def __init__(self):
        self.readers = {}
        self.timers = []
        self.invalidated = 0

    def add_reader(self, fd, callback):
        self.readers[fd] = callback

    def remove_reader(self, fd):
        self.readers.pop(fd, None)

    def call_later(self, delay, fn, *args):
        self.timers.append((delay, fn, args))
        return _Handle()

    def invalidate(self):
        self.invalidated += 1


def _bare_term(vt, cols=COLS, rows=ROWS):
    """A ``LocalTerminal`` without a child (runs everywhere): its master is
    the read end of a pipe that holds ``b"output"`` and is then closed; the
    signals it sends and its reaping are recorded, not done."""
    rfd, wfd = os.pipe()
    os.write(wfd, b"output\r\n")
    os.close(wfd)
    app = _FakeApp()
    t = LocalTerminal.__new__(LocalTerminal)
    t.__dict__.update(
        app=app, on_exit=None, on_title=None, kill_after=1.0, status=None,
        closed=False, reaped=False, _ptyproc=None, _wq=bytearray(), _wtimer=None,
        _ktimer=None, _rtimer=None, _stimer=None, _sync_late=False, _eof=False,
        _title="", dropped=0, error=None, _size=(cols, rows), vt=vt, pid=-1,
        fd=rfd, _pidfd=None)
    t.source = VtSource(vt)
    t.view = widgets_localterm._FitView(0, 0, cols, rows, t.source, t._sink)
    object.__setattr__(t.view, "_lt", t)
    t.signals = []
    t._signal = t.signals.append
    t._sig = lambda name: name
    t._try_reap = lambda: None
    app.add_reader(rfd, t._on_master)

    def cleanup():
        if t.fd is not None:
            os.close(t.fd)
    return t, cleanup


class _Quiet(unittest.TestCase):
    """Rust prints every panic on file descriptor 2: for the length of a
    test that goes nowhere."""

    def setUp(self):
        sys.stderr.flush()
        kept = os.dup(2)
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)

        def back():
            os.dup2(kept, 2)
            os.close(kept)
        self.addCleanup(back)


class FailedPane(_Quiet):
    """The emulator fails (a panic in the native core; ``vt.failed``): the
    reader callback does not raise into the loop, the terminal is closed as
    ``close()`` closes it and the view shows a fresh pane that says why.
    No PTY: runs everywhere."""

    def _check_closed(self, t, old):
        self.assertTrue(t.closed)
        self.assertIsNone(t.fd)
        self.assertEqual(t.app.readers, {})             # reading stopped
        self.assertEqual(t.signals, ["SIGHUP"])         # close(): hang up
        self.assertIsNotNone(t._ktimer)                 # ... and SIGKILL later
        self.assertIsNot(t.vt, old)
        self.assertIs(t.source.vt, t.vt)
        self.assertIs(getattr(t.vt, "failed", False), False)
        self.assertEqual((t.vt.cols, t.vt.rows), (COLS, ROWS))
        self.assertEqual(t.vt.text()[0].rstrip(), FAILED_TEXT)
        self.assertIn("failed", t.error)
        self.assertGreater(t.app.invalidated, 0)
        # the view draws the new pane
        scr = Screen(COLS, ROWS)
        scr.begin_frame()
        t.view.draw(scr, 0.0, None, True)
        scr.end_frame()
        self.assertEqual("".join(scr.ch[:COLS]).rstrip(), FAILED_TEXT)

    def test_a_feed_that_fails_closes_the_pane_with_a_message(self):
        old = vtmod.Vt(COLS, ROWS)
        _fail_on_feed(old)
        t, cleanup = _bare_term(old)
        self.addCleanup(cleanup)
        t.app.readers[t.fd]()                           # no RuntimeError
        self._check_closed(t, old)

    def test_a_native_panic_in_feed(self):
        from console_ui import _accel, vt_core
        if vtmod.Vt is vtmod.PyVt:
            self.skipTest("the accelerator is not active")
        core = _accel.core

        def trip(self, *args, **kw):
            return core.VtCore._panic(self, "detached")
        Trip = type("Trip", (core.VtCore,), {"feed": trip})
        V = vt_core.build(vtmod, types.SimpleNamespace(VtCore=Trip,
                                                       PanicException=core.PanicException))
        old = V(COLS, ROWS)
        t, cleanup = _bare_term(old)
        self.addCleanup(cleanup)
        t.app.readers[t.fd]()                           # no RuntimeError
        self.assertIs(old.failed, True)
        self._check_closed(t, old)

    def test_a_pane_that_failed_elsewhere_is_replaced_on_the_next_draw(self):
        from console_ui import _accel
        if vtmod.Vt is vtmod.PyVt:
            self.skipTest("the accelerator is not active")
        core = _accel.core
        old = vtmod.Vt(COLS, ROWS)
        t, cleanup = _bare_term(old)
        self.addCleanup(cleanup)
        with self.assertRaises(core.PanicException):
            core.VtCore._panic(old, "index")
        scr = Screen(COLS, ROWS)
        scr.begin_frame()
        t.view.draw(scr, 0.0, None, True)               # no RuntimeError
        scr.end_frame()
        self._check_closed(t, old)

    def test_a_resize_that_fails_takes_the_new_size(self):
        old = vtmod.Vt(COLS, ROWS)

        def broken(cols, rows):
            _poison(old)
            raise RuntimeError("the native terminal emulator failed in resize: test")
        old.resize = broken
        t, cleanup = _bare_term(old)
        self.addCleanup(cleanup)
        t.resize(COLS + 2, ROWS + 1)                    # no RuntimeError
        self.assertTrue(t.closed)
        self.assertEqual((t.vt.cols, t.vt.rows), (COLS + 2, ROWS + 1))
        self.assertEqual(t.vt.text()[0].rstrip(), FAILED_TEXT)

    def test_another_runtime_error_is_not_swallowed(self):
        old = vtmod.Vt(COLS, ROWS)

        def broken(data):
            raise RuntimeError("not the emulator")
        old.feed = broken
        t, cleanup = _bare_term(old)
        self.addCleanup(cleanup)
        with self.assertRaises(RuntimeError):
            t.app.readers[t.fd]()
        self.assertFalse(t.closed)
        self.assertIs(t.vt, old)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class FailedPaneInTheLoop(_Quiet):
    def test_the_loop_goes_on_and_the_child_is_hung_up(self):
        seen = {}

        def script(r):
            yield r.has("ready")
            _fail_on_feed(r.term.vt)
            r.type("x", "ENTER")                        # cat echoes it
            yield r.has(FAILED_TEXT)
            yield lambda: r.term.reaped
            seen["status"] = r.term.status
        rig = _run(self, _sh("echo ready; exec cat"), script)
        self.assertTrue(rig.term.closed)
        self.assertIsNone(rig.term.fd)
        self.assertEqual(rig.app._readers, {})
        self.assertEqual(seen["status"], -1)            # SIGHUP, as close() does
        self.assertEqual(rig.rows()[0], FAILED_TEXT)


def _have(*names):
    return all(shutil.which(n) for n in names)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class Programs(unittest.TestCase):
    """Real programs, when the machine has them (scripted keys)."""

    @unittest.skipUnless(_have("bash"), "bash is not installed")
    def test_a_bash_prompt_and_a_command(self):
        def script(r):
            yield r.has("PROMPT>")
            r.type(*"echo $((6*7))")
            r.type("ENTER")
            yield r.has("\n42")
            r.type(*"exit")
            r.type("ENTER")
            yield r.has("[exited 0]")
        # an interactive bash keeps its history in the home folder of the user
        rig = _run(self, ["bash", "--norc", "--noprofile", "-i"], script, cols=60, rows=12,
                   env={"PS1": "PROMPT> ", "HISTFILE": os.devnull, "HOME": tempfile.gettempdir()})
        self.assertIn("PROMPT> echo $((6*7))", rig.text())

    @unittest.skipUnless(_have("vim"), "vim is not installed")
    def test_vim_inserts_text_and_writes_the_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "out.txt")

        def script(r):
            yield lambda: "~" in r.text()          # vim's empty buffer
            r.type("i", *"hello vim")
            yield r.has("hello vim")
            r.type("ESCAPE")
            r.type(*":wq")
            r.type("ENTER")
            yield r.has("[exited 0]")
        rig = _run(self, ["vim", "-u", "NONE", "-i", "NONE", "-n", "-N", path], script,
                   cols=60, rows=12)
        with open(path) as f:
            self.assertEqual(f.read(), "hello vim\n")
        self.assertEqual(rig.term.status, 0)

    @unittest.skipUnless(_have("less"), "less is not installed")
    def test_less_pages_through_a_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "lines.txt")
        with open(path, "w") as f:
            f.write("".join("line %d\n" % i for i in range(1, 101)))

        def script(r):
            yield r.has("line 1\n")
            assert "line 40" not in r.text()
            r.type(" ")                            # next page
            yield r.has("line 12")
            r.type("G")                            # the end
            yield r.has("line 100")
            r.type("q")
            yield r.has("[exited 0]")
        _run(self, ["less", "-K", path], script, cols=40, rows=10,
             env={"LESSHISTFILE": "-", "LESS": None})


@unittest.skipIf(POSIX, "Windows only")
class OnWindows(unittest.TestCase):
    def test_constructing_raises_oserror_with_a_message(self):
        app = App(transport=PipeTransport(COLS, ROWS), cols=COLS, rows=ROWS)
        with self.assertRaises(OSError) as cm:
            LocalTerminal(app)
        self.assertIn("PTY", str(cm.exception))

    def test_the_module_imports(self):
        from console_ui import widgets_localterm
        self.assertTrue(hasattr(widgets_localterm, "LocalTerminal"))


if __name__ == "__main__":
    unittest.main()

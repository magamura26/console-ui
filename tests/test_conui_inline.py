"""
I1: inline mode (``App.inline = N``).

* the pure pieces (``keyboard.inline_layout`` / ``inline_restore`` /
  ``inline_reanchor`` / ``parse_cpr_reply``) produce the exact bytes: no
  ``?1049h``, no ``2J``, the room-making line feeds, DECSTBM over the N
  rows, DECOM, and the restore sequence;
* the POSIX RawMode and the Windows console RawMode write them (the
  Windows one is driven with a stand-in console), and a Windows console
  without VT falls back to full screen with a warning;
* the model terminal (``wire_interp``) replays enter + an App frame (Python
  or Rust renderer, whichever ``CONUI_CORE`` picks) + exit: the shell's
  lines stay, the frame lands in the region, the cursor ends below it;
* App on PipeTransport: ``rows`` is N, mouse rows are region-relative,
  resize clamps N; TtyTransport passes ``inline`` to RawMode only when set;
* on a real PTY (POSIX): 5 rows under existing output, the shell prompt
  below; at the bottom of the screen; without a CPR answer; erase at exit;
  a resize.
"""
import os
import select
import subprocess
import sys
import time
import types
import unittest
import warnings
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import app as app_mod  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui import keyboard_win  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.transport import (PipeTransport, RecordingTransport,  # noqa: E402
                                  Transport, TtyTransport, inline_mouse)
from console_ui.widgets import Label  # noqa: E402
from wire_interp import Terminal, mismatches  # noqa: E402

POSIX = os.name == "posix" and sys.platform != "win32"
PAL = THEMES["syard"]
RAW = keyboard._PosixRawMode


# --------------------------------------------------------------------------- #
class Layout(unittest.TestCase):
    def test_room_below_the_cursor(self):
        seq, top, n = keyboard.inline_layout(3, 1, 24, 5)
        self.assertEqual(seq, "\n\n\n\n\x1b[3;7r\x1b[?6h")
        self.assertEqual((top, n), (3, 5))

    def test_near_the_bottom_the_terminal_scrolls(self):
        seq, top, n = keyboard.inline_layout(22, 1, 24, 5)
        self.assertEqual(seq, "\n\n\n\n\x1b[20;24r\x1b[?6h")
        self.assertEqual(top, 20)

    def test_no_cpr_answer_means_the_last_row(self):
        seq, top, n = keyboard.inline_layout(None, None, 24, 5)
        self.assertEqual(seq, "\n\n\n\n\x1b[20;24r\x1b[?6h")
        self.assertEqual((top, n), (20, 5))

    def test_text_on_the_cursor_line_starts_the_region_below(self):
        seq, top, n = keyboard.inline_layout(3, 9, 24, 5)
        self.assertEqual(seq, "\r\n\n\n\n\n\x1b[4;8r\x1b[?6h")
        self.assertEqual(top, 4)
        seq, top, _ = keyboard.inline_layout(24, 9, 24, 5)
        self.assertEqual(seq, "\r\n\n\n\n\n\x1b[20;24r\x1b[?6h")
        self.assertEqual(top, 20)

    def test_rows_are_clamped(self):
        self.assertEqual(keyboard.inline_layout(1, 1, 10, 40)[1:], (1, 10))
        self.assertEqual(keyboard.inline_layout(5, 1, 10, 1),
                         ("\n\x1b[5;6r\x1b[?6h", 5, 2))
        self.assertEqual(keyboard.inline_rows(5, 1), 0)
        self.assertEqual(keyboard.inline_rows(0, 24), 2)

    def test_never_the_alternate_screen_or_a_clear(self):
        for row in (None, 1, 12, 24):
            seq = keyboard.inline_layout(row, 1, 24, 6)[0]
            self.assertNotIn("\x1b[?1049h", seq)
            self.assertNotIn("\x1b[2J", seq)

    def test_restore_keep_and_erase(self):
        self.assertEqual(keyboard.inline_restore(20, 5, True),
                         "\x1b[?6l\x1b[r\x1b[24;1H\n")
        self.assertEqual(keyboard.inline_restore(3, 5, False),
                         "\x1b[?6l\x1b[r\x1b[3;1H\x1b[J")

    def test_reanchor(self):
        # bottom-anchored region: stays at the bottom when the terminal shrinks
        seq, row, n = keyboard.inline_reanchor(20, 5, 24, 15, 5)
        self.assertEqual((row, n), (11, 5))
        self.assertEqual(seq, "\x1b[0m\x1b[?6l\x1b[r\x1b[11;1H\x1b[J")
        # ... and grows: the old area (from row 20) is erased first
        seq, row, n = keyboard.inline_reanchor(20, 5, 24, 30, 5)
        self.assertEqual((row, n), (26, 5))
        self.assertEqual(seq, "\x1b[0m\x1b[?6l\x1b[r\x1b[20;1H\x1b[J\x1b[26;1H")
        # a region in the middle keeps its top while it fits
        seq, row, n = keyboard.inline_reanchor(4, 5, 24, 30, 5)
        self.assertEqual((row, n), (4, 5))
        # N clamped to a lower terminal
        self.assertEqual(keyboard.inline_reanchor(20, 5, 24, 3, 5)[1:], (1, 3))

    def test_parse_cpr_reply(self):
        self.assertEqual(keyboard.parse_cpr_reply(b"a\x1b[12;40Rb"), ((12, 40), b"ab"))
        self.assertEqual(keyboard.parse_cpr_reply(b"\x1b[12;4"), (None, b"\x1b[12;4"))


# --------------------------------------------------------------------------- #
class PosixRawModeBytes(unittest.TestCase):
    """Only __enter__/__exit__ touch termios: the strings are checked here."""

    def test_inline_enter_has_no_alt_screen_and_no_clear(self):
        r = RAW(fd=0, inline=5)
        self.assertEqual(r.enter_sequence(), "\x1b[?25l\x1b[?1002h\x1b[?1006h")
        r = RAW(fd=0, inline=5, hover=True, paste=True)
        self.assertEqual(r.enter_sequence(), "\x1b[?25l\x1b[?1003h\x1b[?1006h\x1b[?2004h")

    def test_default_enter_unchanged(self):
        self.assertEqual(RAW(fd=0).enter_sequence(),
                         "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[?1002h\x1b[?1006h")
        self.assertEqual(RAW(fd=0).exit_sequence(), RAW.EXIT)

    def test_inline_exit(self):
        r = RAW(fd=0, inline=5)
        r.region = (20, 5)
        self.assertEqual(r.exit_sequence(),
                         "\x1b[<u\x1b[?1004l\x1b[?2004l\x1b[?1002l\x1b[?1003l\x1b[?1000l"
                         "\x1b[?1006l\x1b[0m\x1b[?6l\x1b[r\x1b[24;1H\n\x1b[?25h")
        r = RAW(fd=0, inline=5, inline_keep=False)
        r.region = (3, 5)
        self.assertTrue(r.exit_sequence().endswith(
            "\x1b[0m\x1b[?6l\x1b[r\x1b[3;1H\x1b[J\x1b[?25h"))
        self.assertNotIn("\x1b[?1049l", r.exit_sequence())

    def test_plain_writes_only_what_it_asked_for(self):
        self.assertEqual(RAW(fd=0, plain=True).enter_sequence(), "")
        self.assertEqual(RAW(fd=0, plain=True).exit_sequence(), "")
        r = RAW(fd=0, plain=True, paste=True)
        self.assertEqual((r.enter_sequence(), r.exit_sequence()),
                         ("\x1b[?2004h", "\x1b[?2004l"))

    def test_inline_enter_flow_with_cpr(self):
        """_inline_enter: query, layout, region; the bytes in order."""
        out = []
        r = RAW(fd=0, inline=5)
        with mock.patch.object(sys, "stdout", _Out(out)), \
                mock.patch.object(keyboard, "query_cursor_pos", return_value=(7, 1)), \
                mock.patch.object(RAW, "_height", return_value=24):
            r._inline_enter()
        self.assertEqual("".join(out), "\n\n\n\n\x1b[7;11r\x1b[?6h")
        self.assertEqual((r.region, r.mouse_offset), ((7, 5), 6))

    def test_too_low_terminal_falls_back_to_full_screen(self):
        out = []
        r = RAW(fd=0, inline=5)
        with mock.patch.object(sys, "stdout", _Out(out)), \
                mock.patch.object(RAW, "_height", return_value=1):
            r._inline_enter()
        self.assertEqual("".join(out), "\x1b[?1049h\x1b[2J")
        self.assertIsNone(r.region)
        self.assertEqual(r.exit_sequence(), RAW.EXIT)

    def test_resize_reanchors_and_asks_again(self):
        out = []
        r = RAW(fd=0, inline=5)
        r.region, r.height = (20, 5), 24
        with mock.patch.object(sys, "stdout", _Out(out)), \
                mock.patch.object(keyboard, "query_cursor_pos", return_value=None):
            self.assertFalse(r.inline_resize(24))
            self.assertTrue(r.inline_resize(15))
        self.assertEqual("".join(out), "\x1b[0m\x1b[?6l\x1b[r\x1b[11;1H\x1b[J"
                                       "\n\n\n\n\x1b[11;15r\x1b[?6h")
        self.assertEqual((r.region, r.height), ((11, 5), 15))


class _Out:
    def __init__(self, sink):
        self.sink = sink
        self.encoding = "utf-8"
        self.errors = "strict"

    def write(self, s):
        self.sink.append(s)

    def flush(self):
        pass


# --------------------------------------------------------------------------- #
class WindowsConsoleModes(unittest.TestCase):
    """keyboard_win._ScreenModes with a stand-in console."""

    def _modes(self, **kw):
        m = keyboard_win._ScreenModes()
        for k, v in kw.items():
            setattr(m, k, v)
        return m

    def test_inline_with_vt(self):
        out = []
        cur = [(3, 1, 30, 103), (3, 1, 30, 103)]
        m = self._modes(inline=5)
        with mock.patch.object(keyboard_win, "_write", out.append), \
                mock.patch.object(keyboard_win, "console_cursor", lambda: cur.pop(0)):
            m._enter_output(True)
            self.assertEqual(out, ["\x1b[?25l", "\n\n\n\n\x1b[3;7r\x1b[?6h"])
            self.assertEqual((m.region, m.mouse_offset), ((3, 5), 103))
            del out[:]
            m._exit_output()
        self.assertEqual(out, ["\x1b[0m\x1b[?6l\x1b[r\x1b[7;1H\n\x1b[?25h"])

    def test_legacy_console_without_vt_runs_full_screen_with_a_warning(self):
        out = []
        m = self._modes(inline=5)
        with mock.patch.object(keyboard_win, "_write", out.append), \
                warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            m._enter_output(False)
            m._exit_output()
        self.assertEqual(out, [keyboard_win.ENTER_SEQ, keyboard_win.EXIT_SEQ])
        self.assertIsNone(m.region)
        self.assertTrue(any("inline mode needs" in str(x.message) for x in w))

    def test_full_screen_and_plain_unchanged(self):
        out = []
        with mock.patch.object(keyboard_win, "_write", out.append):
            m = self._modes()
            m._enter_output(True)
            m._exit_output()
            p = self._modes(plain=True)
            p._enter_output(True)
            p._exit_output()
        self.assertEqual(out, [keyboard_win.ENTER_SEQ, keyboard_win.EXIT_SEQ])

    def test_resize(self):
        out = []
        m = self._modes(inline=5)
        m.region, m.height = (20, 5), 24
        cur = [(11, 1, 15, 50), (11, 1, 15, 50)]
        with mock.patch.object(keyboard_win, "_write", out.append), \
                mock.patch.object(keyboard_win, "console_cursor", lambda: cur.pop(0)):
            self.assertTrue(m.inline_resize(15))
        self.assertEqual(out, ["\x1b[0m\x1b[?6l\x1b[r\x1b[11;1H\x1b[J",
                               "\n\n\n\n\x1b[11;15r\x1b[?6h"])
        self.assertEqual((m.region, m.mouse_offset), ((11, 5), 50))

    def test_outer_rawmode_takes_the_options(self):
        r = keyboard_win.RawMode(inline=4, inline_keep=False)
        self.assertEqual((r.inline, r.inline_keep, r.plain), (4, False, False))
        self.assertIsNone(r.region)
        self.assertFalse(r.inline_resize(10))


# --------------------------------------------------------------------------- #
class _FrameTransport(Transport):
    """Keeps every string written; reports a fixed size and region."""
    wants_sigwinch = False

    def __init__(self, cols, rows, region):
        self.cols, self.rows = cols, rows
        self.inline_region = None
        self._region = region
        self.writes = []
        self.kw = None

    def write(self, s):
        self.writes.append(s)

    def size(self, fallback=None):
        return self.cols, self.rows

    def enter(self, **kw):
        self.kw = kw
        self.inline_region = self._region

    def exit(self):
        self.inline_region = None


def _crop(term, top, n):
    """The rows ``top .. top+n-1`` of a model terminal as a terminal of its own
    (for ``mismatches`` against the app's ``n``-row Screen)."""
    t = Terminal(term.cols, n)
    t.grid = term.grid[top * term.cols:(top + n) * term.cols]
    return t


class WireModel(unittest.TestCase):
    """Enter + an App frame + exit replayed into the strict model terminal."""

    COLS, ROWS = 40, 12

    def _shell(self, lines, scroll=True):
        t = Terminal(self.COLS, self.ROWS, scroll=scroll)
        for i, line in enumerate(lines):
            t.feed(line + "\r\n")
        return t

    def _app_frame(self, n, region):
        tr = _FrameTransport(self.COLS, self.ROWS, region)
        app = App(transport=tr, inline=n)
        app.chrome = "none"
        app.add(Label(1, 0, "INLINE ROW 0"))
        app.add(Label(1, n - 1, "LAST ROW"))
        app._enter_terminal()
        app._poll_resize()
        app.repaint()
        self.assertEqual((app.cols, app.rows), (self.COLS, n))
        self.assertEqual(tr.kw["inline"], n)
        return app, "".join(tr.writes)

    def _check(self, shell_lines, cursor_row, n, expect_top):
        term = self._shell(shell_lines)
        self.assertEqual(term.y, cursor_row - 1)
        seq, top, n = keyboard.inline_layout(term.y + 1, term.x + 1, self.ROWS, n)
        self.assertEqual(top, expect_top)
        term.feed(seq)
        self.assertTrue(term.origin)
        app, frame = self._app_frame(n, (top, n))
        self.assertNotIn("\x1b[?1049h", frame)
        self.assertNotIn("\x1b[2J", frame)
        term.feed(frame)
        # every cell of the frame landed inside the region
        self.assertEqual(mismatches(_crop(term, top - 1, n), app.screen, PAL), [])
        scrolled = term.scrolled
        term.feed(keyboard.inline_restore(top, n, True))
        return term, top, n, scrolled

    def test_frame_lands_in_the_region_under_the_shell_output(self):
        lines = ["$ ls", "a  b  c"]
        term, top, n, _ = self._check(lines, 3, 5, 3)
        self.assertEqual([term.text_row(y) for y in range(2)], lines)
        self.assertIn("INLINE ROW 0", term.text_row(2))
        self.assertIn("LAST ROW", term.text_row(6))
        self.assertEqual((term.x, term.y), (0, 7))     # the prompt goes below
        self.assertFalse(term.origin)
        self.assertEqual((term.top, term.bottom), (0, self.ROWS - 1))

    def test_at_the_bottom_the_shell_output_scrolls_up(self):
        lines = ["line %d" % i for i in range(10)]
        term, top, n, scrolled = self._check(lines, 11, 4, 9)
        self.assertEqual(scrolled, 2)                 # 3 line feeds from row 11 of 12
        # after the exit's line feed the frame moved up one more row
        self.assertEqual(term.text_row(0), "line 3")
        self.assertIn("INLINE ROW 0", term.text_row(7))
        self.assertIn("LAST ROW", term.text_row(10))
        self.assertEqual(term.y, self.ROWS - 1)

    def test_erase_at_exit(self):
        term = self._shell(["$ run"])
        seq, top, n = keyboard.inline_layout(2, 1, self.ROWS, 3)
        term.feed(seq)
        app, frame = self._app_frame(n, (top, n))
        term.feed(frame)
        term.feed(keyboard.inline_restore(top, n, False))
        self.assertEqual(term.text_row(0), "$ run")
        self.assertEqual([term.text_row(y) for y in range(1, 4)], ["", "", ""])
        self.assertEqual((term.x, term.y), (0, 1))

    def test_a_move_outside_the_region_is_caught(self):
        term = self._shell([])
        term.feed(keyboard.inline_layout(1, 1, self.ROWS, 3)[0])
        with self.assertRaises(AssertionError):
            term.feed("\x1b[4;1H")


# --------------------------------------------------------------------------- #
class AppOnPipe(unittest.TestCase):
    def test_rows_mouse_offset_and_resize(self):
        tp = PipeTransport(50, 20)
        app = App(transport=tp, inline=6)
        app.tick_interval = 0.02
        seen = []

        def cap(a, ev):
            seen.append((ev, a.rows))
            return None
        app.mouse_capture = cap
        # region = rows 15..20 (1-based) of the pipe's screen: offset 14
        tp.feed(("MOUSE_DOWN", 3, 16, 0),        # region row 2
                ("MOUSE_DOWN", 3, 2, 0),         # over the shell output: dropped
                ("MOUSE_UP", 3, 2, 0),           # a release outside is kept
                ("MOUSE_WHEEL_UP", 1, 0, None),  # dropped
                "r")

        def key(a, k):
            if k == "r":
                tp.resize(50, 4)
                tp.feed(("MOUSE_DOWN", 0, 3, 0))  # region is now rows 1..4: row 3
                tp.feed("CTRL_Q")
                return None
            return k
        app.key_capture = key
        app.run()
        self.assertEqual(seen, [(("MOUSE_DOWN", 3, 2, 0), 6),
                                (("MOUSE_UP", 3, -12, 0), 6),
                                (("MOUSE_DOWN", 0, 3, 0), 4)])
        self.assertFalse(app._inline_on)
        self.assertIsNone(tp.inline_region)

    def test_inline_attribute_and_kwargs(self):
        tp = PipeTransport(30, 10)
        app = App(transport=tp)
        self.assertEqual((app.inline, app.inline_keep), (0, True))
        app.inline = 3
        tp.feed("CTRL_Q")
        app.run()
        self.assertEqual(app.rows, 3)
        app2 = App(transport=PipeTransport(30, 10), inline=4, inline_keep=False)
        self.assertEqual((app2.inline, app2.inline_keep), (4, False))

    def test_full_screen_app_unchanged(self):
        tp = PipeTransport(30, 10)
        app = App(transport=tp)
        tp.feed(("MOUSE_DOWN", 1, 9, 0), "CTRL_Q")
        got = []
        app.mouse_capture = lambda a, ev: got.append(ev)
        app.run()
        self.assertEqual(app.rows, 10)
        self.assertEqual(got, [("MOUSE_DOWN", 1, 9, 0)])

    def test_recording_transport_reports_the_inner_region(self):
        inner = PipeTransport(30, 10)
        rec = RecordingTransport(inner, os.devnull)
        rec.enter(inline=4)
        self.assertEqual(rec.inline_region, (7, 4))
        inner.rows = 6
        self.assertTrue(rec.inline_resize(30, 6))
        self.assertEqual(rec.inline_region, (3, 4))
        inner.exit()


class InlineMouse(unittest.TestCase):
    def test_conversion(self):
        evs = ["a", ("MOUSE_DRAG", 1, 30, 0), ("MOUSE_MOVE", 1, 2, None),
               ("RESIZE", 80, 40, None), ("MOUSE_WHEEL_DOWN", 4, 12, None)]
        self.assertEqual(inline_mouse(evs, 10, 5),
                         ["a", ("MOUSE_DRAG", 1, 20, 0), ("RESIZE", 80, 40, None),
                          ("MOUSE_WHEEL_DOWN", 4, 2, None)])
        keys = ["a", "b"]
        self.assertIs(inline_mouse(keys, 10, 5), keys)


class TtyTransportOptions(unittest.TestCase):
    def _fake_kb(self, made):
        class FakeRaw:
            def __init__(self, **kw):
                made.append(kw)
                self.region = (10, 5) if kw.get("inline") else None
                self.mouse_offset = 42
                self.resized = []

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def inline_resize(self, h):
                self.resized.append(h)
                self.region = (h - 4, 5)
                self.mouse_offset = h - 5
                return True

        fake = types.SimpleNamespace(
            RawMode=FakeRaw,
            pump_input=lambda first_timeout=None: [("MOUSE_DOWN", 2, 44, 0), "x"])
        return fake

    def test_inline_kwargs_only_when_set(self):
        made = []
        fake = self._fake_kb(made)
        with mock.patch.object(app_mod, "keyboard", fake), \
                mock.patch("console_ui.transport.keyboard", fake):
            t = TtyTransport()
            t.enter()
            self.assertIsNone(t.inline_region)
            self.assertEqual(t.read_events(0), [("MOUSE_DOWN", 2, 44, 0), "x"])
            t.exit()
            t.enter(inline=5, inline_keep=False)
            self.assertEqual(t.inline_region, (10, 5))
            self.assertEqual(t.read_events(0), [("MOUSE_DOWN", 2, 2, 0), "x"])
            self.assertTrue(t.inline_resize(80, 30))
            self.assertEqual(t.inline_region, (26, 5))
            t.exit()
            self.assertIsNone(t.inline_region)
        self.assertEqual(made, [{}, {"inline": 5, "inline_keep": False}])


# --------------------------------------------------------------------------- #
CHILD = r"""
import os, sys, time
sys.path.insert(0, %(repo)r)
from console_ui.app import App
from console_ui.widgets import Label
for i in range(%(pre)d):
    print("shell line %%d" %% i)
sys.stdout.flush()
app = App(inline=5, inline_keep=%(keep)r)
app.chrome = "none"
app.add(Label(0, 0, "APP TOP"))
app.add(Label(0, 4, "APP BOTTOM"))
app.tick_interval = 0.05
app.idle_repaint = False
state = {"n": 0}
def tick():
    state["n"] += 1
    if state["n"] == 1:
        with open(%(info)r, "w") as f:
            f.write("REGION %%r ROWS %%d\n" %% (app.inline_region, app.rows))
app.call_every(0.1, tick)
app.call_later(%(quit)s, app.quit)
app.run()
sys.stdout.write("PROMPT$ ")
sys.stdout.flush()
time.sleep(0.2)
"""


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class RealPty(unittest.TestCase):
    """A child app on a PTY; its output goes through console_ui.vt, which
    answers the cursor query when ``answer`` is on."""

    COLS, ROWS = 60, 24

    def _run(self, pre=3, keep=True, answer=True, quit_after=0.6, resize=None):
        from console_ui import ptyproc, vt
        import tempfile
        info_fd, info = tempfile.mkstemp(suffix=".txt")
        os.close(info_fd)
        code = CHILD % {"repo": REPO, "pre": pre, "keep": keep, "quit": quit_after,
                        "info": info}
        env = dict(os.environ, TERM="xterm-256color", CONUI_CORE=os.environ.get(
            "CONUI_CORE", "py"))
        env.pop("COLUMNS", None)
        env.pop("LINES", None)
        pid, fd = ptyproc.spawn([sys.executable, "-c", code + "\n"], self.COLS, self.ROWS,
                                env=env)
        term = vt.Vt(self.COLS, self.ROWS,
                     on_reply=(lambda b: os.write(fd, b)) if answer else None)
        t0 = time.monotonic()
        resized = False
        try:
            while time.monotonic() - t0 < 15:
                if resize and not resized and time.monotonic() - t0 > quit_after / 2:
                    term.resize(*resize)
                    ptyproc.set_size(fd, *resize)
                    resized = True
                r = select.select([fd], [], [], 0.05)[0]
                if not r:
                    p, _st = os.waitpid(pid, os.WNOHANG)
                    if p:
                        pid = None
                        break
                    continue
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    break
                term.feed(data)
        finally:
            os.close(fd)
            if pid:
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass
        with open(info, encoding="utf-8") as f:
            err = f.read()
        os.unlink(info)
        return term, [r.rstrip() for r in term.text()], err

    def test_five_rows_under_existing_output_and_the_prompt_below(self):
        term, rows, err = self._run(pre=3)
        self.assertEqual(rows[0:3], ["shell line 0", "shell line 1", "shell line 2"])
        self.assertIn("APP TOP", rows[3])
        self.assertIn("APP BOTTOM", rows[7])
        self.assertEqual(rows[8].rstrip(), "PROMPT$")
        self.assertIn("REGION (4, 5) ROWS 5", err)
        x, y, visible, _shape = term.cursor()
        self.assertEqual((y, visible), (8, True))
        self.assertFalse(term.modes.origin)

    def test_at_the_bottom_of_the_screen(self):
        term, rows, err = self._run(pre=22)
        self.assertIn("REGION (20, 5) ROWS 5", err)
        # the exit's line feed scrolled the kept frame up one row
        self.assertIn("APP TOP", rows[18])
        self.assertIn("APP BOTTOM", rows[22])
        self.assertEqual(rows[23].rstrip(), "PROMPT$")
        self.assertEqual(rows[17], "shell line 21")

    def test_no_cpr_answer_uses_the_last_row(self):
        term, rows, err = self._run(pre=3, answer=False)
        self.assertIn("REGION (20, 5) ROWS 5", err)
        # the frame sat on rows 20-24; the exit's line feed scrolled one row
        self.assertEqual(rows[0:2], ["shell line 1", "shell line 2"])
        self.assertIn("APP TOP", rows[18])
        self.assertEqual(rows[23].rstrip(), "PROMPT$")

    def test_erase_at_exit(self):
        term, rows, err = self._run(pre=3, keep=False)
        self.assertEqual(rows[3].rstrip(), "PROMPT$")
        self.assertEqual([r.strip() for r in rows[4:9]], [""] * 5)

    def test_resize_keeps_the_region_on_screen(self):
        term, rows, err = self._run(pre=22, quit_after=1.2, resize=(60, 15))
        self.assertEqual(len(rows), 15)
        self.assertIn("APP BOTTOM", rows[13])
        self.assertEqual(rows[14].rstrip(), "PROMPT$")
        self.assertEqual(sum("APP TOP" in r for r in rows), 1)


if __name__ == "__main__":
    unittest.main()

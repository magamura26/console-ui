"""
testing.py — headless harness, frame snapshots and asciicast recording.

Drive a real ``App`` through its own ``run()`` loop without a terminal::

    from console_ui.testing import Harness
    h = Harness(build(), size=(100, 38))
    frames = h.run([["TAB", "ENTER"], [("MOUSE_DOWN", 5, 4, 0)]])
    assert frames[-1].find("Deploy started")

``Harness.run`` patches exactly what the headless test files patch by hand:
``keyboard.RawMode`` (no-op), ``keyboard.pump_input`` (replays the scripted
batches, then idle), ``keyboard.query_bg_color`` (black), ``termsize.get_terminal_size`` and
``shutil.get_terminal_size`` (the library's and the stdlib's, both pinned to
the harness size, following RESIZE events) and ``time.sleep`` (no-op), with ``sys.stdout`` redirected to a
buffer and ``App.pace`` off for the run. Nothing in ``app.py`` / ``keyboard.py`` is touched.

A loop pass is "pump one batch, ``on_tick``, dispatch, present". After each
pass a ``Frame`` is captured: copies of the Screen's ``ch``/``fg``/``bg``/
``at`` lists plus the ANSI bytes that pass wrote. The harness chains the
App's own ``on_tick`` (user-defined ones keep running) and quits the App
after the last batch plus ``max_ticks`` idle passes, so
``len(frames) == len(batches) + max_ticks`` unless the app quit earlier.

``assert_frame`` compares ``Frame.dump()`` against a golden file (update
with ``update=True`` or ``CONUI_UPDATE_SNAPSHOTS=1``). ``run(record=path)``
writes an asciicast v2 file from the captured ANSI; ``Recorder`` does the
same for a real session by teeing ``sys.stdout``.
"""
import contextlib
import difflib
import io
import json
import os
import shutil
import sys
import time
from unittest import mock

from . import keyboard
from . import app as _app_mod
from . import termsize

__all__ = ["Frame", "Harness", "Recorder", "assert_frame", "write_asciicast"]


# --------------------------------------------------------------------------- #
class Frame:
    """One captured frame: cell copies, size and the ANSI written for it."""

    __slots__ = ("ch", "fg", "bg", "at", "cols", "rows", "ansi")

    def __init__(self, ch, fg, bg, at, cols, rows, ansi=""):
        self.ch, self.fg, self.bg, self.at = ch, fg, bg, at
        self.cols, self.rows, self.ansi = cols, rows, ansi

    @classmethod
    def from_screen(cls, scr, ansi=""):
        return cls(list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at),
                   scr.cols, scr.rows, ansi)

    def cell(self, x, y):
        """``(ch, fg, bg, at)`` of the cell at ``x, y``."""
        if not (0 <= x < self.cols and 0 <= y < self.rows):
            raise IndexError("cell (%d, %d) outside %dx%d" % (x, y, self.cols, self.rows))
        i = y * self.cols + x
        return self.ch[i], self.fg[i], self.bg[i], self.at[i]

    def row(self, y):
        """Row ``y`` as a string of glyphs (wide glyphs occupy one cell here)."""
        return "".join(self.ch[y * self.cols:(y + 1) * self.cols])

    def text(self):
        """Every row joined with newlines."""
        return "\n".join(self.row(y) for y in range(self.rows))

    def find(self, text):
        """``(x, y)`` of the first row containing ``text``, else None."""
        for y in range(self.rows):
            x = self.row(y).find(text)
            if x >= 0:
                return x, y
        return None

    def dump(self, colors=False):
        """Text block; with ``colors`` also a fg block, a bg block (one letter
        per role, first-seen order) and a legend. Stable for golden files."""
        out = self.text()
        if not colors:
            return out
        letters = {}

        def code(role):
            role = str(role)
            if role not in letters:
                n = len(letters)
                letters[role] = (chr(ord("a") + n) if n < 26
                                 else chr(ord("A") + n - 26) if n < 52 else "?")
            return letters[role]

        def block(vals):
            return "\n".join("".join(code(vals[y * self.cols + x]) for x in range(self.cols))
                             for y in range(self.rows))
        fg_block = block(self.fg)
        bg_block = block(self.bg)
        legend = "\n".join("%s %s" % (c, r) for r, c in letters.items())
        return "\n".join([out, "--- fg", fg_block, "--- bg", bg_block, "--- legend", legend])

    def __repr__(self):
        return "<Frame %dx%d>" % (self.cols, self.rows)


# --------------------------------------------------------------------------- #
class _NoOpRawMode:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Harness:
    """Run ``app`` headless at ``size`` and capture a Frame per loop pass."""

    def __init__(self, app, size=(80, 24)):
        self.app = app
        self.size = tuple(size)
        self.frames = []
        self.initial = None          # Frame of the first paint, before pass 0
        self._batches = []
        self._idle = 0
        self._max_ticks = 1
        self._buf = None
        self._first_tick = True

    # ---- patch targets ------------------------------------------------------
    def _term_size(self, fallback=None):
        return os.terminal_size(self.size)

    def _pump(self, fd=None, first_timeout=None):
        if self._batches:
            batch = self._batches.pop(0)
            for ev in batch:
                if isinstance(ev, tuple) and ev and ev[0] == "RESIZE":
                    self.size = (int(ev[1]), int(ev[2]))
            return list(batch)
        self._idle += 1
        return []

    def _take_ansi(self):
        data = self._buf.getvalue()
        self._buf.seek(0)
        self._buf.truncate()
        return data

    def _on_tick(self, user_tick):
        frame = Frame.from_screen(self.app.screen, self._take_ansi())
        if self._first_tick:
            self._first_tick = False
            self.initial = frame
        else:
            self.frames.append(frame)
        if user_tick is not None:
            user_tick()
        if not self._batches and self._idle >= self._max_ticks:
            # Idle budget spent: stop the main loop, and tell a modal loop
            # (which only returns on EOF) that stdin is gone.
            self.app.quit()
            self.app._stdin_gone = True

    # ---- public -------------------------------------------------------------
    def run(self, batches, max_ticks=None, record=None):
        """Replay ``batches`` (one list of events per loop pass) through
        ``app.run()``; return the Frames, one per pass. ``record`` writes an
        asciicast v2 file of the captured output."""
        app = self.app
        self._batches = [list(b) for b in batches]
        self._idle = 0
        self._max_ticks = 1 if max_ticks is None else int(max_ticks)
        self._first_tick = True
        self.frames = []
        self._buf = io.StringIO()
        start_size = self.size
        user_tick = app.on_tick
        app.on_tick = lambda: self._on_tick(user_tick)
        # The scripted pump returns at once, which the loop's EOF detector
        # would read as a dead stdin; give it more idle passes than we use.
        had_eof = "EOF_EMPTY_BATCHES" in app.__dict__
        saved_eof = app.__dict__.get("EOF_EMPTY_BATCHES")
        app.EOF_EMPTY_BATCHES = self._max_ticks + len(self._batches) + 2
        # the same for a read without a timeout (tick_interval=None)
        had_eofb = "EOF_BLOCKING_BATCHES" in app.__dict__
        saved_eofb = app.__dict__.get("EOF_BLOCKING_BATCHES")
        app.EOF_BLOCKING_BATCHES = app.EOF_EMPTY_BATCHES
        app._stdin_gone, app._eof_hits = False, 0
        # One frame per pass: the fps cap is off here (time.sleep is a
        # no-op), and so is the pacing that would hold a frame for later.
        had_pace = "pace" in app.__dict__
        saved_pace = app.__dict__.get("pace")
        app.pace = False
        try:
            with mock.patch.object(keyboard, "RawMode", _NoOpRawMode), \
                    mock.patch.object(keyboard, "pump_input", self._pump), \
                    mock.patch.object(keyboard, "query_bg_color", lambda *a, **k: "#000000"), \
                    mock.patch.object(termsize, "get_terminal_size", self._term_size),                     mock.patch.object(shutil, "get_terminal_size", self._term_size), \
                    mock.patch.object(_app_mod.time, "sleep", lambda s: None), \
                    contextlib.redirect_stdout(self._buf):
                app.run()
            # The final pass presented after the last on_tick; capture it.
            self.frames.append(Frame.from_screen(app.screen, self._take_ansi()))
        finally:
            app.on_tick = user_tick
            if had_eof:
                app.EOF_EMPTY_BATCHES = saved_eof
            else:
                del app.EOF_EMPTY_BATCHES
            if had_eofb:
                app.EOF_BLOCKING_BATCHES = saved_eofb
            else:
                del app.EOF_BLOCKING_BATCHES
            if had_pace:
                app.pace = saved_pace
            else:
                del app.pace
        if record:
            write_asciicast(record, self.frames, start_size,
                            0.2 if app.tick_interval is None else app.tick_interval,
                            prelude=self.initial.ansi if self.initial else "")
        return self.frames

    def key(self, *events):
        """Run one batch of ``events`` and return the frame after it."""
        return self.run([list(events)])[0]

    def frame(self):
        """Compose the current frame without running the loop."""
        app = self.app
        with contextlib.redirect_stdout(io.StringIO()):
            app._compose(app.screen)
        return Frame.from_screen(app.screen)


# --------------------------------------------------------------------------- #
def assert_frame(frame, path, update=None):
    """Compare ``frame.dump()`` with the golden file at ``path``.

    ``update=True`` (or env ``CONUI_UPDATE_SNAPSHOTS=1``) rewrites the file
    instead; a missing file is always written. On a mismatch raises
    AssertionError carrying a unified diff."""
    if update is None:
        update = os.environ.get("CONUI_UPDATE_SNAPSHOTS", "") not in ("", "0")
    got = frame.dump()
    if update or not os.path.exists(path):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(got + "\n")
        return
    with open(path, encoding="utf-8") as f:
        want = f.read().rstrip("\n")
    if got != want:
        diff = "\n".join(difflib.unified_diff(
            want.splitlines(), got.splitlines(),
            fromfile=path, tofile="frame", lineterm=""))
        raise AssertionError("frame differs from snapshot %s\n%s" % (path, diff))


# --------------------------------------------------------------------------- #
def write_asciicast(path, frames, size, tick_interval, prelude=""):
    """Write ``frames`` as an asciicast v2 file. A synthetic clock advances
    by ``tick_interval`` per frame; ``prelude`` (the first paint) is at 0."""
    cols, rows = size
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"version": 2, "width": cols, "height": rows,
                            "timestamp": int(time.time()),
                            "env": {"TERM": "xterm-256color"}}) + "\n")
        t = 0.0
        if prelude:
            f.write(json.dumps([round(t, 6), "o", prelude]) + "\n")
        for fr in frames:
            t += tick_interval
            if fr.ansi:
                f.write(json.dumps([round(t, 6), "o", fr.ansi]) + "\n")


class Recorder:
    """Record a live session to asciicast v2: ``with Recorder(path): app.run()``.

    Replaces ``sys.stdout`` with a tee that forwards every write to the real
    stdout and logs it with a ``time.monotonic`` timestamp; the original
    stdout is restored on exit."""

    def __init__(self, path, size=None):
        self.path, self.size = path, size
        self._events = []
        self._t0 = None
        self._real = None

    def write(self, s):
        if s:
            self._events.append((time.monotonic() - self._t0, s))
        return self._real.write(s)

    def __getattr__(self, name):          # flush, isatty, encoding, fileno…
        return getattr(self._real, name)

    def __enter__(self):
        self._real, self._t0 = sys.stdout, time.monotonic()
        sys.stdout = self
        return self

    def __exit__(self, *exc):
        sys.stdout = self._real
        cols, rows = self.size or termsize.get_terminal_size((80, 24))
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"version": 2, "width": cols, "height": rows,
                                "timestamp": int(time.time()),
                                "env": {"TERM": "xterm-256color"}}) + "\n")
            for t, s in self._events:
                f.write(json.dumps([round(t, 6), "o", s]) + "\n")
        return False

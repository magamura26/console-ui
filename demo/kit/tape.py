"""
tape.py: the demo records itself, and a replay runs the screen back.

consoleUI has no history of what it drew. ``Tape`` is a frame effect on
the recorder's layer (``fx.RECORD``, 90): on every composed frame it looks
at the cells the app has just drawn (and what the effects below it
painted) and, when they changed, keeps a step. ``Replay`` is a full-screen
overlay (``fx.OVERLAY``, 100) that shows any recorded step under a scrub
bar, with the real renderer: the frame goes back on the screen as cells.

    from demo.kit import tape

    rec = tape.install(app)             # app.tape: recording from now on
    rec.count                           # steps kept
    frame, palette = rec.frame_at(i)    # an fx.Frame and the palette then
    rec.stats()                         # steps, bytes, seconds, oldest ...
    app.fx.play(tape.Replay(rec, back=5.0))     # the screen 5 s ago

What a step holds
-----------------
Cells, not bytes: the time (``app.clock()``), the rows that differ from the
step before (glyphs, and the colours and attributes run-length coded), the
palette when it changed (a theme switch changes no cell) and the size when
it changed. A step is JSON compressed with ``zlib``. Every ``KEYFRAME``
(64) steps, and whenever the size changed (a new segment), the step holds
every row, the size and the palette, so ``frame_at`` starts at the nearest
keyframe before it. At most ``RATE`` (10) steps a second: a frame that
comes sooner is left out, and once the time is up the tape asks for one
more frame (``app.invalidate()``), so the last state of a page that went
still is on the tape too. Past ``LIMIT`` (16 MiB) the oldest keyframe
group is dropped. ``stats()["bytes"]`` counts the steps as Python holds
them (the compressed bytes and the bookkeeping of each).

What it costs (measured at 100x30; ``tests/test_demo_tape.py`` holds the
memory bound): a frame that did not change 0.02 ms; a session of typing,
focus moves and page changes 0.35 ms a composed frame and 0.5 to 1.2 KB a
step; the animated Scenes page 0.6 ms a composed frame (a step of the
whole screen is about 1.9 ms and 4 KB, and ``RATE`` keeps it to ten a
second). A still page costs nothing more: no frame is composed for the
tape unless a frame it left out is still owed.

Never into the frame loop
-------------------------
Every call the host makes into the tape is guarded: an exception inside
the recorder turns the tape off (``on`` False, ``error`` says why) and the
app goes on. While a replay shows the tape is paused (``pause`` and
``resume`` count), so a replay is never recorded.

Privacy: the tape holds what the screen showed, typed text included, in
memory only, for the life of the process. Nothing is written unless the
person saves it (the Rewind page's Save button).

Replay
------
``Replay(tape, back=None, index=None, rect=None, close=False)`` opens at
the newest step and runs the screen back to ``index`` (or to the step
``back`` seconds before the newest) in ``SWEEP`` seconds. Then it holds
there, or with ``close`` it plays forward to the newest step in ``RETURN``
seconds and closes itself. ``rect`` is the area it covers, the whole screen
by default; the scrub bar is its last row (position, time back, keys).
Keys, by a sticky capture: Left and Right one step, PgUp and PgDn 10 s,
Home, End, Space plays forward at the recorded speed, Esc leaves; any key
stops the sweep. A click or a drag on the bar scrubs; the wheel steps. Its
``stop`` gives back the capture and the mouse link and resumes the tape.
"""
import bisect
import json
import sys
import zlib

from console_ui import BOLD, i18n
from console_ui.screen import Screen, display_width

from . import fx
from .hooks import Link

__all__ = ["Tape", "Replay", "install", "of", "LIMIT", "RATE", "KEYFRAME", "SWEEP", "RETURN"]

#: Bytes the steps may take before the oldest keyframe group goes.
LIMIT = 16 << 20
#: Most steps a second.
RATE = 10
#: A step that holds every row comes after this many steps.
KEYFRAME = 64
#: Seconds the replay takes to run back to where it opens.
SWEEP = 0.6
#: Seconds a closing replay takes to play forward again.
RETURN = 0.9
#: Seconds PgUp and PgDn move.
JUMP = 10.0
_PASS_KEYS = ("CTRL_Q", "CTRL_C")


def _t(key, **kw):
    return i18n.t("demo.rewind.bar." + key, **kw)


def _rle(values):
    """``[[value, count], ...]`` of a row."""
    out = []
    last = object()
    for v in values:
        if v == last:
            out[-1][1] += 1
        else:
            out.append([v, 1])
            last = v
    return out


def _glyphs(row):
    """A row's glyphs as one string when every cell holds one character
    (the common case: a third of the JSON), else the list."""
    text = "".join(row)
    # no empty cell, and as many characters as cells: one character each
    return text if len(text) == len(row) and "" not in row else row


def _unglyphs(got):
    return list(got) if isinstance(got, str) else got


def _unrle(pairs):
    out = []
    for v, n in pairs:
        out.extend([v] * n)
    return out


def _ease(p):
    p = 0.0 if p < 0 else 1.0 if p > 1 else p
    return p * p * (3.0 - 2.0 * p)


class Tape(fx.Effect):
    """The recorder; see the module text.

    ``count``   steps kept
    ``on``      False after a failure (``error`` holds it): nothing more is
                recorded
    ``paused``  True while ``pause`` was called more often than ``resume``
    """

    layer = fx.RECORD
    animating = False
    #: Bytes counted for each step besides its compressed bytes.
    STEP_COST = 64

    def __init__(self, app=None, limit=LIMIT, rate=RATE, keyframe=KEYFRAME):
        self.app = app
        self.limit = int(limit)
        self.gap = 1.0 / rate
        self.keyframe = int(keyframe)
        self.on = True
        self.error = None
        self.dropped = 0
        self._blobs = []                # compressed steps, oldest first
        self._times = []
        self._keys = []                 # indexes of the keyframes in _blobs
        self._bytes = 0
        self._last = None               # Frame of the last recorded state
        self._pal = None                # the palette last recorded: object and copy
        self._snap = None
        self._since_key = 0
        self._paused = 0
        self._owed = False
        self._cache = None              # (index, Frame, palette) of the last frame_at

    # ---- what is kept ----------------------------------------------------------
    @property
    def count(self):
        return len(self._blobs)

    @property
    def paused(self):
        return self._paused > 0

    def times(self):
        """The time of every step kept, oldest first (a new list)."""
        return list(self._times)

    def keyframes(self):
        """The indexes of the steps that hold every row (a new list)."""
        return list(self._keys)

    def stats(self):
        """``{"steps", "bytes", "seconds", "oldest", "newest", "keyframes",
        "dropped", "on"}``: ``seconds`` from the oldest step kept to the
        newest, ``oldest`` and ``newest`` their clock times (None when there
        is no step), ``dropped`` steps evicted so far."""
        times = self._times
        return {"steps": len(times), "bytes": self._bytes,
                "seconds": (times[-1] - times[0]) if times else 0.0,
                "oldest": times[0] if times else None,
                "newest": times[-1] if times else None,
                "keyframes": len(self._keys), "dropped": self.dropped, "on": self.on}

    def index_at(self, t):
        """The index of the last step at or before clock time ``t`` (0 when
        ``t`` is before the oldest)."""
        return max(0, bisect.bisect_right(self._times, t) - 1)

    def pause(self):
        self._paused += 1

    def resume(self):
        self._paused = max(0, self._paused - 1)

    def clear(self):
        """Forget every step."""
        self._blobs, self._times, self._keys = [], [], []
        self._bytes = 0
        self._last = self._pal = self._snap = None
        self._since_key = 0
        self._owed = False
        self._cache = None

    # ---- the effect --------------------------------------------------------------
    def step(self, app, now):
        try:
            if (self._owed and self.on and not self._paused and self._times
                    and now - self._times[-1] >= self.gap):
                self._owed = False
                app.invalidate()        # one more frame: the one that was left out
        except Exception as e:  # noqa: BLE001 (the tape never stops the app)
            self._fail(e)
        return True

    def paint(self, app, scr):
        if not self.on or self._paused:
            return
        try:
            self.record(scr, app.palette, app.clock())
        except Exception as e:  # noqa: BLE001 (the tape never stops the app)
            self._fail(e)

    def _fail(self, error):
        self.on = False
        self.error = error
        self._owed = False

    # ---- recording ---------------------------------------------------------------
    def record(self, scr, palette, now):
        """Look at ``scr`` (a screen or a frame) at clock time ``now`` and
        keep a step when it changed; see the module text. True when a step
        was kept."""
        last = self._last
        cols, rows = scr.cols, scr.rows
        resized = last is None or not last.fits(scr)
        recolored = palette is not self._pal or palette != self._snap
        ch, fg, bg, at = scr.ch, scr.fg, scr.bg, scr.at
        if not resized and not recolored and ch == last.ch and fg == last.fg \
                and bg == last.bg and at == last.at:
            self._owed = False
            return False
        if self._times and now - self._times[-1] < self.gap and not resized:
            self._owed = True
            return False
        key = resized or self._since_key >= self.keyframe - 1 or not self._keys
        doc = {"t": now}
        out = []
        for y in range(rows):
            a, e = y * cols, (y + 1) * cols
            if key or ch[a:e] != last.ch[a:e] or fg[a:e] != last.fg[a:e] \
                    or bg[a:e] != last.bg[a:e] or at[a:e] != last.at[a:e]:
                out.append([y, _glyphs(ch[a:e]), _rle(fg[a:e]), _rle(bg[a:e]),
                            _rle(at[a:e])])
        doc["r"] = out
        if key:
            doc["k"] = 1
            doc["s"] = [cols, rows]
        if key or recolored:
            doc["p"] = dict(palette)
        blob = zlib.compress(json.dumps(doc, separators=(",", ":"),
                                        ensure_ascii=False).encode("utf-8"), 6)
        if key:
            self._keys.append(len(self._blobs))
            self._since_key = 0
        else:
            self._since_key += 1
        self._blobs.append(blob)
        self._times.append(now)
        self._bytes += sys.getsizeof(blob) + self.STEP_COST
        self._last = fx.Frame.grab(scr)
        if recolored:
            self._pal, self._snap = palette, dict(palette)
        self._owed = False
        self._evict()
        return True

    def _evict(self):
        """Past ``limit``: drop the oldest keyframe group while another
        one is left."""
        while self._bytes > self.limit and len(self._keys) >= 2:
            cut = self._keys[1]
            for blob in self._blobs[:cut]:
                self._bytes -= sys.getsizeof(blob) + self.STEP_COST
            del self._blobs[:cut]
            del self._times[:cut]
            self._keys = [k - cut for k in self._keys[1:]]
            self.dropped += cut
            self._cache = None

    # ---- reading back ------------------------------------------------------------
    def _doc(self, i):
        return json.loads(zlib.decompress(self._blobs[i]).decode("utf-8"))

    def frame_at(self, i):
        """``(frame, palette)`` of step ``i`` (0 is the oldest kept,
        negative counts from the newest): a new ``fx.Frame`` with the
        colours as the app drew them, and the palette they were drawn
        with (a dict). IndexError outside the tape."""
        n = len(self._blobs)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError("step %d of %d" % (i, n))
        key = self._keys[bisect.bisect_right(self._keys, i) - 1]
        cache = self._cache
        if cache is not None and key <= cache[0] <= i:
            start, frame, palette = cache[0] + 1, cache[1], cache[2]
        else:
            start, frame, palette = key, None, None
        for j in range(start, i + 1):
            doc = self._doc(j)
            if "s" in doc:
                cols, rows = doc["s"]
                frame = fx.Frame(cols, rows)
            if "p" in doc:
                palette = doc["p"]
            cols = frame.cols
            for y, ch, fg, bg, at in doc["r"]:
                a, e = y * cols, (y + 1) * cols
                frame.ch[a:e] = _unglyphs(ch)
                frame.fg[a:e] = _unrle(fg)
                frame.bg[a:e] = _unrle(bg)
                frame.at[a:e] = _unrle(at)
        self._cache = (i, frame, palette)
        return fx.Frame.grab(frame), dict(palette)

    def to_cast(self):
        """``(frames, (cols, rows))`` for ``tour.write_cast``: every step
        rendered through one off-screen ``Screen`` of the newest step's
        size, the first and every one after a size or palette change
        whole. Times count from the oldest step."""
        n = len(self._blobs)
        if not n:
            return [], (0, 0)
        last, _pal = self.frame_at(n - 1)
        cols, rows = last.cols, last.rows
        scr = Screen(cols, rows)
        scr.color_mode = "truecolor"
        scr.plain = False
        t0 = self._times[0]
        out = []
        shape = None
        for i in range(n):
            frame, palette = self.frame_at(i)
            toned = frame.toned(fx.Tones(palette))
            whole = shape != (frame.cols, frame.rows, palette)
            if whole:
                scr.fill(0, 0, cols, rows, " ", "#000000", "#000000", 0)
            toned.put(scr)
            text = scr.render(palette, full=whole or i == 0)
            shape = (frame.cols, frame.rows, palette)
            if text:
                out.append((self._times[i] - t0, text))
        return out, (cols, rows)


# --------------------------------------------------------------------------- #
class Replay(fx.Effect):
    """The tape on the screen under a scrub bar; see the module text.

    ``index``    the step shown
    ``playing``  Space: running forward at the recorded speed
    """

    layer = fx.OVERLAY

    def __init__(self, tape, back=None, index=None, rect=None, close=False):
        self.tape = tape
        self.back = back
        self.target = index
        self.rect = rect
        self.close = bool(close)
        self.index = 0
        self.playing = False
        self.animating = True           # the sweep moves by itself
        self.phase = "sweep"            # "sweep", "return", "hold"
        self.app = None
        self._times = []
        self._t0 = None                 # the clock at the first step
        self._now = None
        self._pos = 0.0                 # Space: the recorded time being shown
        self._shown = None              # (index, toned frame)
        self._link = None
        self._held = False

    # ---- where it is ---------------------------------------------------------
    @property
    def count(self):
        return len(self._times)

    def area(self, scr):
        """``(x, y, w, h)`` it covers on ``scr``."""
        if self.rect is None:
            return 0, 0, scr.cols, scr.rows
        x, y, w, h = self.rect
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(scr.cols, x + w), min(scr.rows, y + h)
        return x0, y0, max(0, x1 - x0), max(0, y1 - y0)

    def seconds_back(self):
        """Recorded seconds between the step shown and the newest one."""
        if not self._times:
            return 0.0
        return self._times[-1] - self._times[self.index]

    def go(self, index):
        """Show step ``index`` (clamped); stops the sweep and Space."""
        self.phase = "hold"
        self.playing = False
        self.animating = False
        self._set(index)

    def _set(self, index):
        n = len(self._times)
        index = max(0, min(n - 1, int(index))) if n else 0
        if index != self.index:
            self.index = index
            if self.app is not None:
                self.app.invalidate()

    # ---- the effect ------------------------------------------------------------
    def start(self, app, now):
        from .. import nav                  # on use: nav imports the kit
        self.app = app
        tape = self.tape
        tape.pause()
        self._held = True
        self._times = tape.times()
        n = len(self._times)
        if self.target is None:
            back = 0.0 if self.back is None else float(self.back)
            self.target = tape.index_at(self._times[-1] - back) if n else 0
        self.target = max(0, min(n - 1, self.target)) if n else 0
        self.index = n - 1 if n else 0
        self._now = now
        nav.push_capture(app, self._key, sticky=True)
        self._link = Link(app, "mouse_capture", self._mouse, True)

    def stop(self, app):
        from .. import nav
        nav.pop_capture(app, self._key)
        if self._link is not None:
            self._link.cut()
            self._link = None
        if self._held:
            self._held = False
            self.tape.resume()
        app.invalidate()

    def step(self, app, now):
        times = self._times
        if not times:
            return True
        if self._t0 is None:
            self._t0 = now                  # time starts at the first tick
        dt = max(0.0, now - (self._now if self._now is not None else now))
        self._now = now
        el = now - self._t0
        newest, target = len(times) - 1, self.target
        if self.phase == "sweep":
            p = _ease(el / SWEEP) if SWEEP > 0 else 1.0
            t = times[newest] + (times[target] - times[newest]) * p
            self._set(self._index_at(t) if p < 1.0 else target)
            if p >= 1.0:
                if self.close:
                    self.phase, self._t0 = "return", now
                else:
                    self.phase, self.animating = "hold", False
            return True
        if self.phase == "return":
            p = min(1.0, el / RETURN) if RETURN > 0 else 1.0
            t = times[target] + (times[newest] - times[target]) * p
            self._set(self._index_at(t))
            return p < 1.0
        if self.playing:
            self._pos += dt
            self._set(self._index_at(self._pos))
            if self._pos >= times[newest]:
                self.playing = self.animating = False
        return True

    def _index_at(self, t):
        return max(0, bisect.bisect_right(self._times, t) - 1)

    def paint(self, app, scr):
        x, y, w, h = self.area(scr)
        if w < 1 or h < 1:
            return
        shown = self._shown
        if self._times and (shown is None or shown[0] != self.index):
            frame, palette = self.tape.frame_at(self.index)
            shown = self._shown = (self.index, frame.toned(fx.Tones(palette)))
        with scr.clip(x, y, w, h):
            if shown is None:
                scr.fill(x, y, w, h, " ", "text", "desktopBg", 0)
            else:
                frame = shown[1]
                if frame.cols < scr.cols or frame.rows < scr.rows:
                    scr.fill(x, y, w, h, " ", "text", "desktopBg", 0)
                frame.put(scr)
            self._bar(scr, x, y + h - 1, w)

    # ---- the bar ---------------------------------------------------------------
    def bar_track(self, scr):
        """``(x0, x1, y)`` of the part of the bar a click scrubs."""
        x, y, w, h = self.area(scr)
        head_w, keys = self._head_width(), _t("keys")
        x0 = min(x + w, x + head_w)
        x1 = x + w
        if w - head_w - display_width(keys) >= 12:
            x1 = x + w - display_width(keys)
        return x0, max(x0, x1), y + h - 1

    def _head(self, secs=None):
        secs = self.seconds_back() if secs is None else secs
        return " %s %s " % (_t("title"), _t("back", secs=i18n.fmt_number(secs, 1)))

    def _head_width(self):
        """The head at its widest (the oldest step), so the track stays put."""
        span = (self._times[-1] - self._times[0]) if self._times else 0.0
        return max(display_width(self._head()), display_width(self._head(span)))

    def _bar(self, scr, x, y, w):
        scr.fill(x, y, w, 1, " ", "accentFg", "accent", 0)
        head = self._head()
        scr.text(x, y, head, "accentFg", "accent", BOLD, clip=w)
        x0, x1, _y = self.bar_track(scr)
        keys = _t("keys")
        if x1 < x + w:
            scr.text(x1, y, keys, "accentFg", "accent", 0, clip=x + w - x1)
        span = x1 - x0 - 2
        if span < 2:
            return
        n = len(self._times)
        knob = int(round(self.index * (span - 1) / float(n - 1))) if n > 1 else span - 1
        track = "━" * knob + "●" + "─" * (span - knob - 1)
        scr.text(x0 + 1, y, track, "accentFg", "accent", 0, clip=span)

    # ---- input -----------------------------------------------------------------
    def _key(self, app, key):
        if key in _PASS_KEYS:
            return key
        n = len(self._times)
        if key == "ESCAPE":
            app.fx.drop(self)
            return None
        if not n:
            return None
        if key == "LEFT":
            self.go(self.index - 1)
        elif key == "RIGHT":
            self.go(self.index + 1)
        elif key in ("PGUP", "PGDN"):
            d = -JUMP if key == "PGUP" else JUMP
            self.go(self._index_at(self._times[self.index] + d))
        elif key == "HOME":
            self.go(0)
        elif key == "END":
            self.go(n - 1)
        elif key == " ":
            if self.playing:
                self.go(self.index)                 # stops
            else:
                self.go(0 if self.index >= n - 1 else self.index)
                self.playing = self.animating = True
                self._pos = self._times[self.index]
                self._now = None
        app.invalidate()
        return None

    def _mouse(self, app, ev, prev):
        if not (isinstance(ev, tuple) and len(ev) >= 3):
            return None
        name = ev[0]
        n = len(self._times)
        if name in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and n:
            self.go(self.index + (-1 if name == "MOUSE_WHEEL_UP" else 1))
        elif name in ("MOUSE_DOWN", "MOUSE_DRAG") and n:
            scr = app.screen
            x0, x1, y = self.bar_track(scr)
            if ev[2] == y and x1 - x0 > 3:
                span = x1 - x0 - 2
                at = max(0, min(span - 1, ev[1] - x0 - 1))
                self.go(int(round(at * (n - 1) / float(max(1, span - 1)))))
        return None                         # the app under the replay gets nothing


# --------------------------------------------------------------------------- #
def install(app):
    """Give ``app`` its tape (``app.tape``), recording from the next frame,
    and return it; calling it again keeps the one the app has. Called by
    ``demo.main`` for a real run and by ``tour.record_cast``."""
    tape = getattr(app, "tape", None)
    if tape is None:
        host = fx.install(app)
        tape = app.tape = Tape(app)
        host.play(tape)
    return tape


def of(app):
    """The tape of ``app``, or None."""
    return getattr(app, "tape", None)

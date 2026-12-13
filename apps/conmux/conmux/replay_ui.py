"""The player's transport and scrub bar, shared by the standalone player
(``player_app.PlayerApp``) and the client's rewind and replay views
(``client_app``, X6.5).

``ReplayDeck(app, src)`` drives a ``player.ReplaySource``: play / pause on
``App.call_later`` timers (the wait to the next record, idle gaps capped,
divided by the speed; nothing sleeps, no timer while paused), seeks, speed,
marks, search; ``source`` is the ``GridSource`` a ``TerminalView`` draws;
``draw_bar(scr, x, y, w)`` paints the one-row bar (state, time / duration,
speed, a track with a knob and the marks, the keys or a message);
``key(key)`` and ``mouse(ev, x, y, w)`` take the transport's keys and the
clicks on the track. The file is read through the source's reader (mapped,
one block at a time), never loaded whole.

Keys: Space play/pause, Left/Right -/+5 s, PgUp/PgDn -/+60 s, Home/End,
``+``/``-`` speed (0.25x to 16x), ``.`` one record, ``n``/``p`` next and
previous mark, ``/`` search, ``N`` search again. Leaving (q, Esc) is the
owner's.

Loads console_ui's UI: the server never imports it.
"""
import time

from console_ui.screen import BOLD
from console_ui.widgets_term import MirrorSource

__all__ = ["ReplayDeck", "ReplayMirror", "SPEEDS", "KEYS", "clock"]

SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
#: records applied in one timer call at most before the screen is drawn
_BATCH_SECS = 0.02
KEYS = " spc play  ←→ 5s  PgUp/Dn 1m  +/- speed  n/p mark  / find  q quit "


def clock(secs):
    secs = max(0, int(secs))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


class ReplayMirror(MirrorSource):
    """The ReplaySource's mirror as a ``GridSource`` (a seek may replace
    the mirror object)."""

    def __init__(self, src, palette=None):
        MirrorSource.__init__(self, src.mirror, palette)
        self.src = src

    def _check(self):
        if self.mirror is not self.src.mirror:
            self.mirror = self.src.mirror
            self._tkey = None
            self._epoch += 1
        return MirrorSource._check(self)


class ReplayDeck(object):
    """See the module text. ``on_change()`` is called after anything that
    changes what the bar shows (the owner repaints its status line)."""

    def __init__(self, app, src, speed=1.0, idle_cap=2.0, on_change=None, keys=KEYS,
                 palette=None):
        self.app = app
        self.src = src
        src.idle_cap = idle_cap
        self.speed = speed if speed in SPEEDS else 1.0
        self.playing = False
        self.message = ""
        self.needle = None
        self.keys = keys
        self.on_change = on_change
        self._timer = None
        self.source = ReplayMirror(src, palette)

    def changed(self):
        failed = getattr(self.src, "failed", None)
        if failed and not self.message:
            self.message = failed               # (the screen stands until a keyframe)
        self.app.invalidate()
        if self.on_change is not None:
            self.on_change()

    # ---- playing ----
    def play(self):
        if self.src.next_time() is None:
            self.src.seek(0.0)
        self.playing = True
        self._schedule()
        self.changed()

    def pause(self):
        self.playing = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.changed()

    def _schedule(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.playing:
            return
        gap = self.src.gap(self.speed)
        if gap is None:
            self.playing = False
            self.message = "end"
            self.changed()
            return
        self._timer = self.app.call_later(gap, self._tick)

    def _tick(self):
        self._timer = None
        src = self.src
        end = time.perf_counter() + _BATCH_SECS
        while src.step() is not None:
            g = src.gap(self.speed)
            if g is None or g > 0.008 or time.perf_counter() > end:
                break
        src.sync()
        self.changed()
        self._schedule()

    def seek(self, secs):
        self.src.seek(max(0.0, min(self.src.duration, secs)))
        self.changed()
        if self.playing:
            self._schedule()

    def close(self):
        """Stop the timer and close the file."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.playing = False
        self.src.close()

    # ---- input ----
    def key(self, key):
        """A transport key; False when the key is not one."""
        src = self.src
        self.message = ""
        if key == " ":
            self.pause() if self.playing else self.play()
        elif key == "LEFT":
            self.seek(src.time - 5)
        elif key == "RIGHT":
            self.seek(src.time + 5)
        elif key == "PGUP":
            self.seek(src.time - 60)
        elif key == "PGDN":
            self.seek(src.time + 60)
        elif key == "HOME":
            self.seek(0)
        elif key == "END":
            self.seek(src.duration)
        elif key in ("+", "="):
            i = SPEEDS.index(self.speed)
            self.speed = SPEEDS[min(len(SPEEDS) - 1, i + 1)]
            self._schedule()
        elif key in ("-", "_"):
            i = SPEEDS.index(self.speed)
            self.speed = SPEEDS[max(0, i - 1)]
            self._schedule()
        elif key == ".":
            self.pause()
            src.step()
            src.sync()
        elif key in ("n", "p"):
            t = src.jump_mark(1 if key == "n" else -1)
            self.message = "no more marks" if t is None else "mark"
            if self.playing:
                self._schedule()
        elif key == "/":
            self.pause()
            text = self.app.input_box("Search", "Text to find:", self.needle or "")
            if text:
                self.needle = text
                self.find()
        elif key == "N" and self.needle:
            self.find()
        else:
            return False
        self.changed()
        return True

    def find(self, needle=None):
        """Move to where ``needle`` (default: the last one) next appears."""
        if needle is not None:
            self.needle = needle
        t = self.src.search(self.needle)
        self.message = ("found at %s" % clock(t)) if t is not None else "not found"
        self.changed()
        return t

    def track(self, x0, w):
        """``(x0, x1)`` of the clickable track of a bar at ``x0``, ``w`` wide."""
        head = len(self.head())
        x1 = x0 + w - len(self.keys) if w - head - len(self.keys) >= 12 else x0 + w
        return x0 + head, max(x0 + head, x1)

    def mouse(self, ev, x0, y, w):
        """A mouse event (screen cells) for a bar at ``(x0, y)``, ``w``
        wide: the wheel steps 5 s, a click or drag on the track scrubs.
        True when taken."""
        if not (isinstance(ev, tuple) and len(ev) >= 3):
            return False
        name = ev[0]
        if name in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            self.seek(self.src.time + (-5 if name == "MOUSE_WHEEL_UP" else 5))
            return True
        if name in ("MOUSE_DOWN", "MOUSE_DRAG"):
            tx0, tx1 = self.track(x0, w)
            if ev[2] == y and tx1 - tx0 > 3:
                span = tx1 - tx0 - 2
                at = max(0, min(span - 1, ev[1] - tx0 - 1))
                self.seek(self.src.duration * at / float(max(1, span - 1)))
                return True
        return False

    # ---- the bar ----
    def head(self):
        src = self.src
        state = "▶" if self.playing else "‖"
        return " %s %s / %s %sx " % (state, clock(src.time), clock(src.duration),
                                      ("%g" % self.speed))

    def draw_bar(self, scr, x0, y, w):
        scr.fill(x0, y, w, 1, " ", "accentFg", "accent", 0)
        head = self.head()
        scr.text(x0, y, head, "accentFg", "accent", BOLD, clip=w)
        tx0, tx1 = self.track(x0, w)
        if tx1 < x0 + w:
            tail = (" " + self.message + " ") if self.message else self.keys
            scr.text(tx1, y, tail, "accentFg", "accent", 0, clip=x0 + w - tx1)
        span = tx1 - tx0 - 2
        if span < 2:
            return
        d = self.src.duration
        knob = int(round(self.src.time * (span - 1) / d)) if d > 0 else span - 1
        knob = max(0, min(span - 1, knob))
        track = list("━" * knob + "●" + "─" * (span - knob - 1))
        for t, _k, _l, _s in self.src.marks():
            if d > 0:
                i = int(round(t * (span - 1) / d))
                if 0 <= i < span and i != knob:
                    track[i] = "│"
        scr.text(tx0 + 1, y, "".join(track), "accentFg", "accent", 0, clip=span)

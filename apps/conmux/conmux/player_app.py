"""``conmux replay FILE``: the standalone player, a console_ui app.

The screen is a ``TerminalView`` over the ``ReplaySource``'s mirror; the
last row is the scrub bar. Transport, bar and keys are
``replay_ui.ReplayDeck``, the same piece the client's rewind and "open
recording" views use (the pattern of ``demo/kit/tape.py``'s ``Replay``).
Playing is driven by ``App.call_later``; nothing sleeps.

Keys: Space play/pause, Left/Right -/+5 s, PgUp/PgDn -/+60 s, Home/End,
``+``/``-`` speed (0.25x to 16x), ``.`` one record, ``n``/``p`` next and
previous mark, ``/`` search, ``N`` search again, ``q``/Esc quit. A click
or drag on the track scrubs; the wheel steps 5 s.

This module loads the UI; the server never imports it.
"""
from console_ui.app import App
from console_ui.widgets_term import TerminalView

from conmux.common_ui import about_lines
from conmux.player import ReplaySource
from conmux.replay_ui import KEYS, SPEEDS, ReplayDeck, ReplayMirror  # noqa: F401
from conmux.replay_ui import clock as _clock  # noqa: F401

__all__ = ["PlayerApp", "run", "SPEEDS"]

_Source = ReplayMirror


class PlayerApp(App):
    LOGO = "CONMUX"
    LOGO_PICTURE = True
    chrome = "none"
    idle_repaint = "auto"
    fps = 60

    def __init__(self, src, speed=1.0, idle_cap=2.0, **kw):
        App.__init__(self, title="conmux replay", **kw)
        self.intro = None
        self.src = src
        self.deck = ReplayDeck(self, src, speed=speed, idle_cap=idle_cap)
        self.term = self.add(TerminalView(0, 0, self.cols, max(1, self.rows - 1),
                                          source=self.deck.source))
        self.key_capture = self._key
        self.mouse_capture = self._on_mouse
        self.after_draw = self._bar
        self.on_resize = self._resized
        self.play()

    about_lines = about_lines

    # ---- the deck's state, as the player shows it ----
    playing = property(lambda self: self.deck.playing)
    speed = property(lambda self: self.deck.speed)
    message = property(lambda self: self.deck.message)
    needle = property(lambda self: self.deck.needle)
    _timer = property(lambda self: self.deck._timer)

    def play(self):
        self.deck.play()

    def pause(self):
        self.deck.pause()

    def _tick(self):
        self.deck._tick()

    def seek(self, secs):
        self.deck.seek(secs)

    # ---- input ----
    def _key(self, app, key):
        if key in ("q", "ESCAPE", "CTRL_C", "CTRL_Q"):
            self.pause()
            self.quit()
            return None
        self.deck.key(key)
        return None

    def track(self):
        """``(x0, x1, y)`` of the clickable track on the bar."""
        x0, x1 = self.deck.track(0, self.cols)
        return x0, x1, self.rows - 1

    def _on_mouse(self, app, ev):
        if self.deck.mouse(ev, 0, self.rows - 1, self.cols):
            return None
        return ev

    def _resized(self, app):
        self.term.w = self.cols
        self.term.h = max(1, self.rows - 1)
        self.invalidate()

    def _bar(self, app, scr):
        self.deck.draw_bar(scr, 0, self.rows - 1, self.cols)


def run(path, speed=1.0, idle_cap=2.0):
    """Play ``path`` full screen; returns the exit status."""
    src = ReplaySource(path, idle_cap=idle_cap)
    try:
        app = PlayerApp(src, speed=speed, idle_cap=idle_cap)
        app.run()
    finally:
        src.close()
    return 0

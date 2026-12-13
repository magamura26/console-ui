"""
rewind.py: the demo has recorded itself; the whole screen runs backwards.

consoleUI keeps no history of what it drew. The tape of
``demo/kit/tape.py`` records every frame of the session as cells (from the
first frame of a real run: ``demo.main`` installs it; the tour recorder
does too; this page installs one on its first visit when there is none),
and its ``Replay`` puts any recorded frame back on the screen under a scrub
bar.

What is on the page
-------------------
* The recorded time in big type and a line of numbers: steps kept, the
  memory they take, how long ago the oldest step is. They are read when the
  page is mounted, when a replay closes and after a save, not on every
  tick: a page that redrew numbers about the tape on every new step would
  make a new step with every redraw.
* ``Rewind`` (the focus on entry) and "How far back" (a slider, seconds,
  under the buttons): the screen runs back to that point and holds there
  under the bar.
* ``From the start``: back to the oldest step kept.
* ``Save .cast``: asks for a path (``app.file_dialog``), renders every step
  through an off-screen ``Screen`` (``Tape.to_cast``) and writes an
  asciicast v2 file with ``tour.write_cast``. Disabled in a static or a
  recording run; nothing is written unless the person pressed it and gave a
  path.

On the first entry of a live or recorded run the replay opens: the screen
runs back 5 s, plays forward to now and closes itself (1.5 s), when the
tape holds anything. In a recording run (the tour) the replay covers the
page area only, so the menu row, the status row and the tour's caption
bar stay as the tour draws them; while a tour plays, the scrub bar sits on
the row above the caption bar. A static run shows the page and plays
nothing.

What the page takes and gives back: the replay it opened (and with it the
replay's key capture and mouse link). The tape stays installed.
"""
import os

from console_ui import i18n
from console_ui.widgets import Button, Slider
from console_ui.widgets_layout import Flex

from ..kit import tape as tape_kit
from ..kit.bigtext import ROWS, BigText
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, Para
from ..registry import PageInfo

__all__ = ["RewindPage", "clock_text", "ENTRY_BACK"]

#: Seconds the replay runs back on the first entry.
ENTRY_BACK = 5.0


def _t(key, **kw):
    return i18n.t("demo.rewind." + key, **kw)


def clock_text(seconds):
    """``M:SS`` (``H:MM:SS`` from an hour on) of a number of seconds."""
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


class RewindPage(DemoPage):
    """The session on tape, run back under a scrub bar."""

    title = "@demo.rewind.title"
    help = "@demo.rewind.help"
    min_size = (56, 16)

    big = numbers = slider = rewind_btn = start_btn = save_btn = root = None
    replay = None               # the Replay this page opened

    # ---- the page ------------------------------------------------------------
    def content(self, app):
        self.big = BigText(0, 0, "0:00", colors=("accent", "info"))
        self.numbers = Line("", role="text")
        self.slider = Slider(0, 0, value=int(ENTRY_BACK), lo=1, hi=60, unit=_t("unit"))
        self.rewind_btn = Button(0, 0, _t("rewind"), variant="primary", on_activate=self.rewind)
        self.start_btn = Button(0, 0, _t("start"), on_activate=self.from_start)
        self.save_btn = Button(0, 0, _t("save"), on_activate=self.save,
                               disabled=bool(app.static or app.recording))
        how = _t("how")
        back = Flex(orientation="h", gap=2, sizes=[len(how) + 1, 44, "1fr"],
                    children=[Line(how, role="textDim"), self.slider, Line("")])
        buttons = Flex(orientation="h", gap=2,
                       sizes=[self.rewind_btn.w, self.start_btn.w, self.save_btn.w, "1fr"],
                       children=[self.rewind_btn, self.start_btn, self.save_btn, Line("")])
        self.root = Flex(orientation="v", fill=True,
                         sizes=[1, 1, ROWS, 1, 1, 1, 1, 1, 1, 1, "1fr", 1],
                         children=[Line(_t("lacks")), Line(""), self.big,
                                   Line(_t("recorded"), role="textMuted"), self.numbers,
                                   Line(""), buttons, Line(""), back, Line(""),
                                   Para(_t("about")), Line(_t("keys"), role="textMuted")])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self.refresh(app)
        return [Backdrop(), self.root]

    def refresh(self, app):
        """Read the tape: the big time, the numbers, the slider's range."""
        if self.big is None:
            return
        tape = tape_kit.of(app)
        st = tape.stats() if tape is not None else None
        span = st["seconds"] if st else 0.0
        self.big.set_text(clock_text(span))
        if st is None or not st["steps"]:
            self.numbers.set_text("[textMuted]%s[-]" % _t("empty"))
        elif not st["on"]:
            self.numbers.set_text("[danger]%s[-]" % _t("off", error=str(tape.error)[:60]))
        else:
            ago = max(0.0, app.clock() - st["oldest"])
            self.numbers.set_text(_t("numbers", steps=i18n.fmt_number(st["steps"]),
                                     kb=i18n.fmt_number(max(1, st["bytes"] // 1024)),
                                     ago=clock_text(ago)))
        self.slider.hi = max(1, int(span + 0.999))
        self.slider.value = max(self.slider.lo, min(self.slider.hi, self.slider.value))

    # ---- replays -------------------------------------------------------------
    def open_replay(self, app, back=None, index=None, close=False):
        """Play a ``Replay`` of the tape; None in a static run (its clock
        stands still) or with nothing on the tape."""
        tape = tape_kit.of(app)
        host = getattr(app, "fx", None)
        if app.static or tape is None or host is None or not tape.count:
            return None
        if self.replay is not None:
            host.drop(self.replay)
        rect = None if app.live else app.page_rect()
        tour = getattr(app, "tour", None)
        if rect is not None and getattr(tour, "alive", False):
            # the tour's caption bar is the last row of the page area and is
            # drawn over every effect: the scrub bar goes on the row above it
            x, y, w, h = rect
            rect = (x, y, w, max(1, h - 1))
        self.replay = host.play(tape_kit.Replay(tape, back=back, index=index, rect=rect,
                                                close=close))
        return self.replay

    def rewind(self, app):
        """``Rewind``: back as far as the slider says, and hold there."""
        return self.open_replay(app, back=float(self.slider.value))

    def from_start(self, app):
        """``From the start``: back to the oldest step kept."""
        return self.open_replay(app, index=0)

    def save(self, app):
        """``Save .cast``: the tape as an asciicast v2 file at a path the
        person gives. Returns the path, or None when nothing was written."""
        tape = tape_kit.of(app)
        if app.static or app.recording or tape is None or not tape.count:
            return None
        path = app.file_dialog(_t("save.title"), mode="save")
        if not path:
            return None
        path = os.path.abspath(path)
        if not path.lower().endswith(".cast"):
            path += ".cast"
        name = os.path.basename(path)
        if os.path.exists(path) and not app.confirm(_t("save.title"), _t("save.over", name=name)):
            return None
        from .. import tour                 # on use: the recorder is big
        tape.pause()
        try:
            frames, size = tape.to_cast()
            tour.write_cast(path, frames, size)
        except (OSError, ValueError) as e:
            app.toast(_t("save.failed", error="%s: %s" % (type(e).__name__, e)), "danger", 6)
            return None
        finally:
            tape.resume()
        app.toast(_t("save.done", path=path, steps=i18n.fmt_number(len(frames))), "success", 8)
        self.refresh(app)
        return path

    # ---- life cycle ----------------------------------------------------------
    def enter(self, app):
        tape_kit.install(app)
        self.refresh(app)
        st = self.state
        if app.static or st.get("arrived"):
            return
        # An empty tape (the page opened first, ``--page rewind``) has nothing
        # to run back: the next visit, with something on it, plays instead.
        st["arrived"] = self.open_replay(app, back=ENTRY_BACK, close=True) is not None

    def leave(self, app):
        host = getattr(app, "fx", None)
        if self.replay is not None and host is not None:
            host.drop(self.replay)
        self.replay = None
        return True

    def tick(self, app, now):
        r = self.replay
        if r is not None and not app.fx.playing(r):
            self.replay = None
            self.refresh(app)
            return True
        return False


PAGE = PageInfo("rewind", order=80, title="@demo.rewind.title", blurb="@demo.rewind.blurb",
                factory=RewindPage,
                tags=("replay", "record", "history", "tape", "time", "undo", "cast",
                      "asciicast", "scrub"))

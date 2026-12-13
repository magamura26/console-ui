"""
race.py: two terminals inside the app paint the same frames at modem speed.

consoleUI has no terminal emulator; ``demo/kit/vt.py`` has a small model
terminal. This page feeds two of them the bytes ``Screen.render`` writes for
the same 24 frames of a small app, once through the wire of console_ui 2.14
and once through the current one, at a baud rate that lets the eye follow:
both start together, and the one with fewer bytes to send finishes first.

How the lap is made (``Lap``)
-----------------------------
A specimen app (``Specimen``: a plain ``App`` in the outer theme with a
table of 20 hosts, a progress bar, a sparkline, a button and a log) runs in
a detached ``AppView`` that is never on the page. A script of 24 steps
(``SCRIPT``: the table scrolls, the progress moves, log lines arrive, the
focus moves, the theme changes twice) changes it; after each step the view
composes it and its cells are copied with ``blit`` into two mirror screens.
Each mirror's ``render(palette)`` is that side's stream for the step: the
first frame and the two theme changes are sent whole (``full=True``), as an
app does after a theme change.

The mirrors are made by ``mirror``: every wire switch is set on the
instance (``lean``, ``plain``, ``use_rep`` off, ``color_mode`` truecolor,
``sync_min``, and the four of ``resolve_wire_features``), so ``TERM``,
``COLORTERM``, the ``CONUI_*`` variables and the class defaults of
``Screen`` cannot change the byte totals. Mirror "2.14": ``wire = "2.14"``
and the four switches off. Mirror "new": ``wire`` None and the four on.

How it is sent (``Race``)
-------------------------
Each stream is cut into operations with ``vt.split`` (one escape sequence
or one glyph each). Per tick each side is paid ``dt * baud / 10`` bytes (a
start bit, eight data bits, a stop bit) and is fed every whole operation
the money covers: an escape sequence whole, text glyph by glyph. What is
left is kept for the next tick. ``Step`` feeds one operation a side.

What is on the page
-------------------
``Again`` (the focus on entry; Enter runs the lap again from a blank
screen), ``Pause`` / ``Go``, ``Step``, the baud strip (300, 1200, 9600,
38400, max = a million). Under each terminal: the bytes sent of the total,
a progress bar and the last operations the terminal applied. When both have
finished: the bytes of each, the share saved and how many seconds sooner
the new wire was at this baud.

On the first entry of a live or recorded run the lap starts at the lowest
baud at which the new wire finishes in ``TARGET`` (20) seconds or less. A
static run shows the first frame complete on both terminals and the totals.
The lap is made again when the size of the terminals, the theme or the
language changed; a race that was running starts again.

What the page takes and gives back: nothing but its tick rate, which
``DemoPage`` handles.
"""
import bisect

from console_ui import App, i18n, markup
from console_ui.forms import StatusLog
from console_ui.screen import Screen, display_width, resolve_color
from console_ui.widgets import Button, ProgressBar, Table
from console_ui.widgets_data import Sparkline
from console_ui.widgets_layout import Flex, Segmented

from ..kit import fx
from ..kit.appview import AppView
from ..kit.color import luma
from ..kit.page import DemoPage
from ..kit.vt import Vt, VtView, split
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["RacePage", "Race", "Lap", "Wire", "Specimen", "mirror", "entry_baud",
           "BAUDS", "SCRIPT", "TARGET", "WIRES"]

#: The baud strip; the last one is "max".
BAUDS = (300, 1200, 9600, 38400, 1000000)
#: Seconds the new wire may take at the entry baud.
TARGET = 20.0
#: The most seconds one tick pays for (a late tick does not jump ahead).
LONGEST_TICK = 0.25
#: The two sides: the 2.14 wire and the current one.
WIRES = ("2.14", "new")
#: What each of the 24 steps of a lap does to the specimen.
SCRIPT = (
    (),                         # the first frame, sent whole
    ("down",), ("down",), ("progress",), ("down", "log"), ("down",), ("progress",),
    ("tab", "log"), ("theme",), ("progress",), ("log",), ("pgdn",), ("progress",),
    ("down",), ("up",), ("progress",), ("tab", "theme"), ("log",), ("progress",),
    ("down",), ("log",), ("down",), ("progress",), ("log",),
)
#: The hosts in the specimen's table: name, CPU and memory in per cent.
HOSTS = tuple(("web-%02d" % (n + 1), (n * 37 + 11) % 97, (n * 53 + 29) % 89)
              for n in range(20))
#: Lines the specimen's log gets, in turn.
LOG_LINES = 4


def _t(key, **kw):
    return i18n.t("demo.race." + key, **kw)


def entry_baud(total, target=TARGET):
    """The lowest baud of ``BAUDS`` at which ``total`` bytes take ``target``
    seconds or less (the fastest when none does)."""
    for baud in BAUDS:
        if total * 10.0 / baud <= target:
            return baud
    return BAUDS[-1]


# --------------------------------------------------------------------------- #
# the specimen and the lap
# --------------------------------------------------------------------------- #
class Specimen:
    """The app the lap is made of. ``make(cols, rows)`` builds it (for an
    ``AppView``) and keeps its parts: ``app``, ``table``, ``progress``,
    ``spark``, ``log`` (None where the room is short). ``do(action, view,
    n)`` applies one action of ``SCRIPT``; True when the frame must be sent
    whole (a theme change)."""

    def __init__(self, theme):
        self.theme = theme
        self.app = self.table = self.progress = self.spark = self.log = None
        self.logged = 0

    def other_theme(self):
        """The theme of the first theme change: a light one after a dark
        outer theme, a dark one after a light one."""
        palette = self.app.palette
        dark = luma(resolve_color(palette, "winBg")) < 128
        return "github-light" if dark else "dracula"

    def make(self, cols, rows):
        a = App(cols=cols, rows=rows, theme=self.theme, title=_t("spec.title"))
        a.system_menu = False
        a.menubar = [(_t("spec.file"), [{"label": _t("spec.open")}]),
                     (_t("spec.view"), [{"label": _t("spec.zoom")}])]
        a.show_size = False
        a.STATUS_KEYS = ""              # the row is narrow: the focused widget's hint only
        x, y, w, h = a.page_rect()
        log_h = 4 if h >= 11 else 0
        th = max(3, h - 2 - log_h)
        cols_ = [{"title": _t("spec.host"), "w": max(6, w - 14)},
                 {"title": _t("spec.cpu"), "w": 4, "align": "right"},
                 {"title": _t("spec.mem"), "w": 4, "align": "right"}]
        self.table = Table(x, y, cols_, [list(r) for r in HOSTS], w=w, h=th, header="border")
        a.add(self.table)
        self.progress = ProgressBar(x, y + th, 12, w=w)
        a.add(self.progress)
        bw = display_width(_t("spec.stop")) + 4
        self.spark = Sparkline(x, y + th + 1, max(4, w - bw - 2), [3, 5, 4, 6, 5, 7])
        a.add(self.spark)
        a.add(Button(x + w - bw, y + th + 1, _t("spec.stop")))
        self.log = None
        if log_h:
            self.log = StatusLog(x, y + th + 2, w, log_h, title=_t("spec.log"), focusable=True)
            self.log.append("info", _t("spec.line.0", host=HOSTS[0][0]))
            a.add(self.log)
        self.app = a
        return a

    def do(self, action, view, n):
        if action in ("down", "up", "pgdn"):
            self.table.on_key(action.upper(), self.app)
        elif action == "progress":
            self.progress.value = min(100, self.progress.value + 12)
            self.spark.values = self.spark.values + [(n * 7) % 11 + 2]
        elif action == "log":
            self.logged += 1
            if self.log is not None:
                host = HOSTS[(n * 3) % len(HOSTS)][0]
                self.log.append("ok" if self.logged % 2 else "warn",
                                _t("spec.line.%d" % (self.logged % LOG_LINES), host=host))
        elif action == "tab":
            view.send("TAB")
        elif action == "theme":
            self.app.set_theme(self.theme if self.app.theme_key != self.theme
                               else self.other_theme())
            return True
        return False


def mirror(cols, rows, wire):
    """An off-screen ``Screen`` that renders like console_ui 2.14
    (``wire="2.14"``) or like the current version (``wire=None``), with
    every switch set on the instance; see the module text."""
    scr = Screen(cols, rows)
    scr.lean = True
    scr.plain = False
    scr.use_rep = False
    scr.color_mode = "truecolor"
    scr.sync_min = 2048
    scr.hardware_cursor = False
    scr.cursor = None
    scr.wire = wire
    now = wire is None
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = now
    return scr


class Wire:
    """One side of a lap: the streams of its steps cut into operations.

    ``name``    ``"2.14"`` or ``"new"``
    ``ops``     every operation of the lap, in order
    ``cum``     bytes sent once operation ``i`` went out (``cum[i]``)
    ``ends``    number of operations at the end of each step
    ``frames``  bytes of each step
    """

    def __init__(self, name):
        self.name = name
        self.ops, self.cum, self.ends, self.frames = [], [], [], []

    @property
    def total(self):
        return self.cum[-1] if self.cum else 0

    def add(self, text):
        """The stream of one more step."""
        sent = self.total
        cum = self.cum
        for op in split(text):
            sent += len(op.encode("utf-8"))
            self.ops.append(op)
            cum.append(sent)
        self.ends.append(len(self.ops))
        self.frames.append(len(text.encode("utf-8")))

    def sent(self, pos):
        """Bytes sent once ``pos`` operations went out."""
        return self.cum[pos - 1] if pos > 0 else 0

    def steps_done(self, pos):
        """Steps whose stream went out completely after ``pos`` operations."""
        return bisect.bisect_right(self.ends, pos)

    def reach(self, pos, budget):
        """How many operations have gone out once ``budget`` more bytes are
        paid after ``pos``: whole operations only."""
        return bisect.bisect_right(self.cum, self.sent(pos) + budget, pos)


class Lap:
    """The 24 frames of the specimen at ``cols`` x ``rows`` in ``theme``,
    through both wires: ``wires`` (two ``Wire``), ``first`` and ``last``
    (``fx.Frame`` of the specimen's first and last frame) with
    ``first_palette`` and ``palette``, ``key`` (what it was made for)."""

    def __init__(self, cols, rows, theme, script=SCRIPT, key=None):
        self.cols, self.rows, self.theme = cols, rows, theme
        self.key = key
        spec = Specimen(theme)
        view = AppView(0, 0, cols, rows, make=spec.make, live=False)
        self.wires = tuple(Wire(name) for name in WIRES)
        screens = (mirror(cols, rows, "2.14"), mirror(cols, rows, None))
        view.tick()
        inner = view.inner
        for n, actions in enumerate(script):
            full = n == 0
            for action in actions:
                full = spec.do(action, view, n) or full
            view.tick()
            src = inner.screen
            for wire, scr in zip(self.wires, screens):
                scr.blit(0, 0, cols, rows, src.ch, src.fg, src.bg, src.at)
                wire.add(scr.render(inner.palette, full=full))
            if n == 0:
                self.first, self.first_palette = fx.Frame.grab(src), inner.palette
        self.last, self.palette = fx.Frame.grab(inner.screen), inner.palette
        self.steps = len(script)


class Race:
    """Two ``Vt`` fed a ``Lap`` at ``baud``; see the module text.

    ``vts``      the two terminals (one per wire)
    ``pos``      operations each side has applied
    ``running``  the clock pays; False while paused and once finished
    """

    def __init__(self, lap, baud):
        self.lap = lap
        self.baud = baud
        self.vts = [Vt(lap.cols, lap.rows) for _ in lap.wires]
        self.pos = [0] * len(lap.wires)
        self.credit = [0.0] * len(lap.wires)
        self.running = False
        self.last = None            # the clock at the last paid tick

    def done(self, k):
        return self.pos[k] >= len(self.lap.wires[k].ops)

    @property
    def finished(self):
        return all(self.done(k) for k in range(len(self.vts)))

    @property
    def started(self):
        return any(self.pos)

    def again(self):
        """Blank terminals, from the first operation, running."""
        for vt in self.vts:
            vt.reset()
        self.pos = [0] * len(self.vts)
        self.credit = [0.0] * len(self.vts)
        self.running, self.last = True, None

    def go(self):
        """Run on; after the end, again."""
        if self.finished:
            self.again()
        else:
            self.running, self.last = True, None

    def pause(self):
        self.running, self.last = False, None

    def set_baud(self, baud):
        """Another rate from now on; what is painted stays, what the old
        rate had paid and not spent is dropped."""
        self.baud = baud
        self.credit = [0.0] * len(self.vts)

    def _feed(self, k, end):
        wire = self.lap.wires[k]
        pos = self.pos[k]
        if end <= pos:
            return False
        self.vts[k].feed("".join(wire.ops[pos:end]))
        self.pos[k] = end
        return True

    def step(self):
        """Pause, and feed one operation a side. True when one was fed."""
        self.pause()
        fed = False
        for k in range(len(self.vts)):
            if not self.done(k):
                fed = self._feed(k, self.pos[k] + 1) or fed
        return fed

    def show_first(self):
        """Both terminals show the first frame complete (a static run)."""
        for k, wire in enumerate(self.lap.wires):
            self._feed(k, wire.ends[0] if wire.ends else 0)

    def tick(self, now):
        """Pay the time since the last tick and feed what it buys. True when
        something was fed."""
        if not self.running:
            return False
        if self.last is None:
            self.last = now
            return False
        dt = min(LONGEST_TICK, max(0.0, now - self.last))
        self.last = now
        pay = dt * self.baud / 10.0
        fed = False
        for k, wire in enumerate(self.lap.wires):
            if self.done(k):
                self.credit[k] = 0.0
                continue
            self.credit[k] += pay
            pos = self.pos[k]
            end = wire.reach(pos, self.credit[k])
            if end > pos:
                self.credit[k] -= wire.sent(end) - wire.sent(pos)
                fed = self._feed(k, end) or fed
        if self.finished:
            self.running, self.last = False, None
        return fed


# --------------------------------------------------------------------------- #
class RacePage(DemoPage):
    """The 2.14 wire against the current one, at modem speed."""

    title = "@demo.race.title"
    help = "@demo.race.help"
    min_size = (60, 18)
    tick_interval = 0.04

    root = again_btn = pause_btn = step_btn = bauds = result = hint = None
    views = sent = bars = ops = ()

    # ---- the race ------------------------------------------------------------
    def baud(self):
        return BAUDS[max(0, min(len(BAUDS) - 1, int(self.state.get("baud", 2))))]

    def race(self):
        """The ``Race`` of this page, or None before the first mount."""
        return self.state.get("race")

    def _want(self, app):
        """What the lap must have been made for: the terminals' size, the
        theme and the language."""
        if not self.views:
            return None
        w = min(v.w for v in self.views)
        h = min(v.h for v in self.views)
        return (max(1, w), max(1, h), app.theme_key, i18n.ensure_loaded())

    def _follow(self, app):
        """Make the lap again when what it was made for changed. True when
        it was."""
        want = self._want(app)
        race = self.race()
        if want is None or (race is not None and race.lap.key == want):
            return False
        lap = Lap(want[0], want[1], app.theme_key, key=want)
        running = race is not None and race.running
        race = self.state["race"] = Race(lap, self.baud())
        if app.static or not running:
            race.show_first()
        else:
            race.again()
        for view, vt in zip(self.views, race.vts):
            view.vt = vt
        return True

    # ---- the page ------------------------------------------------------------
    def content(self, app):
        label_go, label_pause = _t("go"), _t("pause")
        width = max(display_width(label_go), display_width(label_pause))
        self._labels = (label_go.ljust(width), label_pause.ljust(width))
        self.again_btn = Button(0, 0, _t("again"), variant="primary", on_activate=self._again)
        self.pause_btn = Button(0, 0, self._labels[1], on_activate=self._toggle)
        self.step_btn = Button(0, 0, _t("step"), on_activate=self._step)
        options = [str(b) for b in BAUDS[:-1]] + [_t("max")]
        self.bauds = Segmented(0, 0, options, sel=BAUDS.index(self.baud()),
                               on_change=self._paced)
        baud_label = _t("baud")
        controls = Flex(orientation="h", gap=1,
                        sizes=[self.again_btn.w, self.pause_btn.w, self.step_btn.w,
                               display_width(baud_label), self.bauds.w, "1fr"],
                        children=[self.again_btn, self.pause_btn, self.step_btn,
                                  Line(baud_label, role="textDim"), self.bauds, Line("")])
        views, sent, bars, ops, sides = [], [], [], [], []
        for name in WIRES:
            view = VtView(0, 0, 10, 5, show_cursor=True)
            line = Line("", role="text")
            bar = ProgressBar(0, 0, 0, w=10)
            last = Line("", role="textMuted")
            caption = Line("[::b]%s[-]  [textMuted]%s[-]" % (_t("wire." + name),
                                                          _t("how." + name)), role="text")
            views.append(view)
            sent.append(line)
            bars.append(bar)
            ops.append(last)
            sides.append(Flex(orientation="v", sizes=[1, "1fr", 1, 1, 1],
                              children=[caption, view, line, bar, last]))
        self.views, self.sent, self.bars, self.ops = (tuple(views), tuple(sent), tuple(bars),
                                                     tuple(ops))
        self.result = Line("", role="text")
        self.hint = Line(_t("keys"), role="textMuted")
        body = Flex(orientation="h", gap=2, sizes=["1fr", "1fr"], children=sides)
        self.root = Flex(orientation="v", fill=True, sizes=[1, 1, 1, 1, "1fr", 1, 1],
                         children=[Line(_t("lacks")), Line(""), controls, Line(""), body,
                                   self.result, self.hint])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._follow(app)
        race = self.race()
        if "baud" not in self.state:
            new = race.lap.wires[WIRES.index("new")].total
            self.state["baud"] = BAUDS.index(entry_baud(new))
            self.bauds.sel = self.state["baud"]
            race.baud = self.baud()
        for view, vt in zip(self.views, race.vts):
            view.vt = vt
        self._show()
        return [Backdrop(), self.root]

    def _show(self):
        """The numbers, bars, operations and labels for the race as it is."""
        race = self.race()
        if race is None or not self.views:
            return
        lap = race.lap
        started = bool(self.state.get("started"))
        for k, wire in enumerate(lap.wires):
            pos = race.pos[k]
            sent, total = wire.sent(pos), wire.total
            if race.done(k):
                self.sent[k].set_text("[success::b]%s[-]" % _t("done", total=fmt_int(total)))
            else:
                self.sent[k].set_text(_t("sent", sent=fmt_int(sent), total=fmt_int(total),
                                         frame=wire.steps_done(pos), frames=lap.steps))
            self.bars[k].value = int(100 * sent / total) if total else 0
            self.views[k].show_cursor = started and not race.done(k)
            self.ops[k].set_text(markup.escape(fit_ops(race.vts[k].last, self.ops[k].w)))
        if race.finished or not started:
            self.result.set_text(self.verdict())
        elif race.running:
            self.result.set_text("[accent]%s[-]" % _t("racing", baud=self.baud_text()))
        else:
            self.result.set_text("[textMuted]%s[-]" % _t("paused", baud=self.baud_text()))
        if self.pause_btn is not None:
            label = self._labels[1] if race.running else self._labels[0]
            if self.pause_btn.text_ != label:
                self.pause_btn.label = self.pause_btn.text_ = label
                self.pause_btn.invalidate()

    def baud_text(self):
        baud = self.baud()
        return _t("max") if baud == BAUDS[-1] else fmt_baud(baud)

    def verdict(self):
        """The result line: bytes of each wire, the share saved, the seconds
        between the two at this baud."""
        lap = self.race().lap
        old, new = (w.total for w in lap.wires)
        pct = int(round(100.0 * (old - new) / old)) if old else 0
        secs = (old - new) * 10.0 / self.baud()
        return _t("result", old=fmt_int(old), new=fmt_int(new), pct=pct,
                  secs=i18n.fmt_number(secs, 1), baud=fmt_int(self.baud()))

    # ---- controls -------------------------------------------------------------
    def _again(self, app):
        race = self.race()
        if race is not None:
            self.state["started"] = True
            race.again()
            self._show()

    def _toggle(self, app):
        race = self.race()
        if race is None:
            return
        if race.running:
            race.pause()
        else:
            self.state["started"] = True
            race.go()
        self._show()

    def _step(self, app):
        race = self.race()
        if race is not None:
            race.step()
            self._show()

    def _paced(self, index, app):
        self.state["baud"] = index
        race = self.race()
        if race is not None:
            race.set_baud(self.baud())
        self._show()

    # ---- life cycle -----------------------------------------------------------
    def enter(self, app):
        race = self.race()
        if app.static or race is None or self.state.get("started"):
            return
        self.state["started"] = True
        race.again()
        self._show()

    def leave(self, app):
        race = self.race()
        if race is not None:
            race.last = None            # no jump when the page comes back
        return True

    def tick(self, app, now):
        rebuilt = self._follow(app)
        race = self.race()
        fed = race is not None and race.tick(now)
        if rebuilt or fed:
            self._show()
            return True
        return False


def fmt_int(n):
    return i18n.fmt_number(int(n))


def fmt_baud(baud):
    return i18n.fmt_number(int(baud))


def fit_ops(last, width):
    """The newest of ``last`` (``Vt.last``) that fit ``width`` columns,
    oldest first, apart by `` · ``."""
    out = []
    used = 0
    for item in reversed(last):
        w = display_width(item) + (3 if out else 0)
        if used + w > width:
            break
        out.append(item)
        used += w
    return " · ".join(reversed(out))


PAGE = PageInfo("race", order=70, title="@demo.race.title", blurb="@demo.race.blurb",
                factory=RacePage,
                tags=("terminal", "emulator", "wire", "bytes", "baud", "modem", "ansi",
                      "render", "performance", "escape sequence"))

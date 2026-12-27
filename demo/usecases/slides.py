"""
slides.py: a talk given from the terminal, about console_ui itself.

Nine slides, one shown at a time, with a cut between them:

1. the title in block letters (``BigText``);
2. what the library is, 3. what this demo shows, 4. how to start: Markdown
   (``MarkdownView``), from the string table;
5. a live chart: two made-up series from ``demo.kit.sim``, one new point
   every half second while the slide is shown;
6. a small running program in an ``AppView``: a slider that drives a
   progress bar, and a button; it takes the focus when the slide comes up;
7. one big number, the count of third-party packages: 0;
8. the keys of the deck; 9. the end.

The slides are real text in English, Hungarian, German,
Spanish and French (``demo/i18n/slides``). The deck is built once from ``Flex`` containers; the
slide shown is the one not ``hidden``, and ``B`` hides them all (a blank
screen, as a presenter does between two parts of a talk).

Keys and buttons
----------------
PgDn, Space and Right: next; PgUp and Left: previous; Home, End; ``1`` to
``9`` jump to a slide; ``C`` takes the next kind of cut; ``B`` blanks the
slide. The two buttons in the footer do the same for the mouse; the footer
also shows ``3 / 9`` and a thin rule that fills as the talk goes on.

On the slide with the running program, while its view has the focus, the
program gets Left, Right, Space, Home, End and Tab; PgUp, PgDn, the digits,
``C`` and ``B`` still turn the deck, and Ctrl+G hands the keys back. Esc,
F1 and F2 are the demo's, as everywhere.

Cuts
----
Every change of slide plays a ``Cut`` (``demo/kit/cuts.py``) over the slide
area only: the footer, the menu row and the status row are the new slide's
at once. The old picture is the last clean frame a watcher on layer 0
(``Keeper``, not animating) saw, kept while the page is mounted. On the
first entry of a live or recorded run the title slide arrives with a cut
from what the screen showed before. A static run changes slides without a
cut. A cut ends within 0.4 s, and with nothing moving the page writes
nothing (the chart slide and the program slide are the only ones that move).

What the page takes and gives back: its key capture, the watcher and the
cut. The slide shown is kept in ``self.state``.
"""
from console_ui import App, i18n, markdown, markup
from console_ui.themes import THEMES
from console_ui.widgets import Button, ProgressBar, Slider, Widget
from console_ui.widgets_data import LineChart
from console_ui.widgets_ext import MarkdownView
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit import fx, sim
from ..kit.appview import AppView
from ..kit.bigtext import ROWS, BigText, measure
from ..kit.cuts import KINDS, SECONDS, Cut
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["SlidesPage", "Keeper", "Fitted", "Linked", "Rule", "AppSlide", "SlideText", "SLIDES",
           "PAGE",
           "CHART_EVERY"]

#: The slides, in order; ``demo.slides.<id>.*`` holds each one's text.
SLIDES = ("title", "what", "demo", "start", "chart", "app", "number", "keys", "end")
#: Seconds between two new points on the chart slide.
CHART_EVERY = 0.5
#: The keys that turn the deck while the program's view has the focus.
DECK_KEYS = ("PGDN", "PGUP", "1", "2", "3", "4", "5", "6", "7", "8", "9", "c", "C", "b", "B")
#: The keys that move on, and back.
NEXT_KEYS = ("PGDN", " ", "RIGHT")
BACK_KEYS = ("PGUP", "LEFT")


def _t(key, **kw):
    return i18n.t("demo.slides." + key, **kw)


# --------------------------------------------------------------------------- #
# widgets
# --------------------------------------------------------------------------- #
class Fitted(BigText):
    """Block letters centred in the width they get; the first of ``texts``
    that fits is shown (the last one when none does)."""

    def __init__(self, texts, colors=("accent", "info")):
        super().__init__(0, 0, texts[0], colors=colors, align="center")
        self.texts = tuple(texts)

    def draw(self, scr, t, app, focused):
        for text in self.texts:
            if measure(text) <= self.w:
                break
        if text != self.text:
            self.set_text(text)
        super().draw(scr, t, app, focused)


class SlideText(MarkdownView):
    """Markdown as a slide: no frame, not a focus stop, and no scrollbar
    while all of the text shows (it keeps one, and the wheel, when a small
    terminal cuts the text)."""

    def __init__(self, text):
        super().__init__(0, 0, 40, 10, text)
        self.frame = "none"
        self.focusable = False

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        if self.w < 2 or self.h < 1:
            return
        width = max(1, self.frame_inset()[2] - 1)
        if len(markdown.render(self.text, width).rows) <= self.frame_inset()[3]:
            sx, sy, sh = self.scrollbar_span()
            i0 = sy * scr.cols + sx - 1
            for r in range(sh):
                i = i0 + r * scr.cols
                scr.cells(sx, sy + r, [" "], [scr.fg[i]], [scr.bg[i]])


class Linked(Slider):
    """A ``Slider`` that keeps a ``ProgressBar`` at its value."""

    bar = None

    def _follow(self):
        if self.bar is not None:
            self.bar.value = self.value

    def on_key(self, key, app):
        done = super().on_key(key, app)
        self._follow()
        return done

    def on_click(self, app, lx, ly, btn=0):
        super().on_click(app, lx, ly, btn)
        self._follow()

    def on_drag(self, app, lx, ly):
        super().on_drag(app, lx, ly)
        self._follow()


class Rule(Widget):
    """A thin rule that fills with the talk: ``share()`` is a function
    returning 0..1."""

    kind = "deckrule"
    stretch = "w"

    def __init__(self, share):
        super().__init__(0, 0, 10, 1, focusable=False)
        self.share = share

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        if w < 1 or self.h < 1:
            return
        on = int(round(max(0.0, min(1.0, self.share())) * w))
        scr.text(x, y, "━" * on, "accent", "winBg", 0)
        scr.text(x + on, y, "─" * (w - on), "border", "winBg", 0)


class AppSlide(AppView):
    """The view of the running program. F1 stays the demo's help."""

    def on_key(self, key, app):
        if key == "F1":
            return False
        return super().on_key(key, app)


class Keeper(fx.Effect):
    """Keeps the last clean frame the app drew (layer 0, so it reads the
    frame before any cut painted on it). Silent: it never asks for a frame."""

    layer = fx.WATCH
    animating = False

    def __init__(self):
        self.last = None

    def paint(self, app, scr):
        self.last = fx.Frame.grab(scr)

    def stop(self, app):
        self.last = None


# --------------------------------------------------------------------------- #
class SlidesPage(DemoPage):
    """See the module text."""

    title = "@demo.slides.title"
    help = "@demo.slides.help"
    min_size = (76, 18)
    tick_interval = 0.1

    app = root = stage = chart = deck = counter = cutname = prev_btn = next_btn = None
    program = None
    slides = ()
    _capture = None
    keeper = cut = None

    # ---- what is shown ------------------------------------------------------
    def index(self):
        return max(0, min(len(SLIDES) - 1, int(self.state.get("index", 0))))

    def kind(self):
        return KINDS[max(0, min(len(KINDS) - 1, int(self.state.get("kind", 1))))]

    def blank(self):
        return bool(self.state.get("blank"))

    def share(self):
        return (self.index() + 1) / float(len(SLIDES))

    # ---- building -----------------------------------------------------------
    def poster(self, big, short, lines, colors=("accent", "info")):
        kids = [Line(""), Fitted((big, short), colors), Line("")]
        sizes = ["1fr", ROWS, 1]
        for line, role in lines:
            kids.append(Line(line, role=role, align="center"))
            sizes.append(1)
        kids.append(Line(""))
        sizes.append("1fr")
        return Flex(orientation="v", sizes=sizes, pad=(0, 2), children=kids)

    def lesson(self, name, body, caption=None):
        kids = [Line("[accent::b]%s[-]" % markup.escape(_t(name + ".title"))), Line(""), body]
        sizes = [1, 1, "1fr"]
        if caption is not None:
            kids.append(Line(caption, role="textDim"))
            sizes.append(1)
        return Flex(orientation="v", sizes=sizes, pad=(1, 3), children=kids)

    def text(self, name):
        return SlideText(_t(name + ".body"))

    def make_program(self, cols, rows):
        """The program on slide 6: a slider, the progress bar it drives and a
        button that puts the slider back."""
        inner = App(cols=cols, rows=rows)
        inner.STATUS_KEYS = ""          # the row is narrow: the focused widget's hint only
        bar = ProgressBar(0, 0, value=40, w=20)
        slider = Linked(0, 0, value=40, w=20)
        slider.bar = bar

        def again(app):
            slider.value = 40
            slider._follow()

        button = Button(0, 0, _t("app.reset"), variant="primary", on_activate=again)
        inner.add(Flex(orientation="v", fill=True, frame="box", title=_t("app.window"),
                       pad=(0, 2), gap=1, sizes=[1, 1, 1], children=[slider, bar, button]))
        return inner

    def content(self, app):
        self.app = app
        st = self.state
        data = sim.for_app(app)
        walks = st.get("walks")
        if walks is None:
            walks = st["walks"] = (data.walk("slides.cpu", n=60, start=45.0, step=6.0),
                                   data.walk("slides.mem", n=60, start=60.0, step=2.0))
        self.chart = LineChart(0, 0, 40, 8, series=[w.values for w in walks],
                               labels=[_t("chart.cpu"), _t("chart.mem")], y_range=[0, 100])
        self.program = AppSlide(0, 0, 40, 8, make=self.make_program, theme=app.theme_key,
                                rebuild=False)
        self.program.status_hint = _t("app.status")
        chart_body = Flex(orientation="v", sizes=["1fr"], children=[self.chart])
        program_body = Flex(orientation="v", sizes=["1fr", 9, "1fr"], children=[
            Line(""), Flex(orientation="h", sizes=["1fr", 52, "1fr"],
                           children=[Line(""), self.program, Line("")]), Line("")])
        number = Flex(orientation="v", sizes=["1fr", ROWS, 1, 1, 1, "1fr"], pad=(0, 3), children=[
            Line(""), Fitted(("0",), ("warning", "danger")), Line(""),
            Line(_t("number.line"), role="text", align="center"),
            Line(_t("number.count", themes=len(THEMES), kinds=_kinds()), role="textDim",
                 align="center"), Line("")])
        self.slides = (
            self.poster("CONSOLE UI", "CUI", [(_t("title.line1"), "text"),
                                              (_t("title.line2"), "textDim")]),
            self.lesson("what", self.text("what")),
            self.lesson("demo", self.text("demo")),
            self.lesson("start", self.text("start")),
            self.lesson("chart", chart_body, _t("chart.caption")),
            self.lesson("app", program_body, _t("app.caption")),
            number,
            self.lesson("keys", self.text("keys")),
            self.poster(_t("end.big"), _t("end.big"), [(_t("end.line1"), "text"),
                                                     (_t("end.line2"), "textDim")],
                        ("success", "info")),
        )
        self.stage = Flex(orientation="v", children=list(self.slides))
        self.prev_btn = Button(0, 0, _t("prev"), style="flat", on_activate=self.step_back)
        self.next_btn = Button(0, 0, _t("next"), style="flat", on_activate=self.step_on)
        self.counter = Line("", role="text", whole=True)
        self.cutname = Line("", role="textMuted", align="right", whole=True)
        footer = Flex(orientation="h", gap=1, sizes=["auto", 7, "1fr", 14, "auto"], children=[
            self.prev_btn, self.counter, Rule(self.share), self.cutname, self.next_btn])
        self.root = Flex(orientation="v", fill=True, sizes=["1fr", 1],
                         children=[self.stage, footer])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.apply()
        return [Backdrop(), self.root]

    def apply(self):
        """Show the slide that is chosen (or none, when blanked) and the
        footer that goes with it."""
        here = self.index()
        blank = self.blank()
        for n, slide in enumerate(self.slides):
            slide.hidden = blank or n != here
        self.counter.set_text("%d / %d" % (here + 1, len(SLIDES)))
        self.cutname.set_text("[hotkey]C[-] %s" % markup.escape(_t("kind." + self.kind())))
        self.root.layout()

    def area(self):
        """``(x, y, w, h)`` of the slide area: what a cut moves."""
        s = self.stage
        return s.x, s.y, s.w, s.h

    # ---- changing slides ----------------------------------------------------
    def old_frame(self, app):
        """The last clean frame, when it is the screen's size."""
        keeper = self.keeper
        last = keeper.last if keeper is not None else None
        if last is None or (last.cols, last.rows) != (app.cols, app.rows):
            return None
        return last

    def play(self, app, old):
        """A cut over the slide area from ``old``. Nothing in a static run."""
        host = getattr(app, "fx", None)
        if host is None or app.static or old is None:
            return None
        if self.cut is not None:
            host.drop(self.cut)
        self.cut = host.play(Cut(old, self.kind(), SECONDS, self.area()))
        return self.cut

    def go(self, index, app=None):
        """Show slide ``index`` (0 based) with a cut. False when it is the
        slide already shown."""
        app = app or self.app
        index = max(0, min(len(SLIDES) - 1, int(index)))
        if index == self.index() and not self.blank():
            return False
        old = self.old_frame(app)
        was = self.program_shown()
        self.state["index"] = index
        self.state["blank"] = False
        self.apply()
        self.focus_for(app, was)
        self.play(app, old)
        app.invalidate()
        return True

    def step_on(self, app=None):
        return self.go(self.index() + 1, app)

    def step_back(self, app=None):
        return self.go(self.index() - 1, app)

    def next_kind(self, app=None):
        """Take the next kind of cut for the changes that follow."""
        app = app or self.app
        at = KINDS.index(self.kind())
        self.state["kind"] = (at + 1) % len(KINDS)
        self.cutname.set_text("[hotkey]C[-] %s" % markup.escape(_t("kind." + self.kind())))
        app.invalidate()
        return self.kind()

    def toggle_blank(self, app=None):
        """``B``: the slide goes (a cut to an empty stage) and comes back."""
        app = app or self.app
        old = self.old_frame(app)
        was = self.program_shown()
        self.state["blank"] = not self.blank()
        self.apply()
        self.focus_for(app, was)
        self.play(app, old)
        app.invalidate()
        return self.blank()

    def program_shown(self):
        """Is the slide with the running program the one on show?"""
        return SLIDES[self.index()] == "app" and not self.blank()

    def focus_for(self, app, was=False):
        """The running program takes the focus when its slide comes up; the
        keys go back to the footer when it goes (``was``: it was shown)."""
        if self.program_shown():
            focus(app, self.program)
        elif was:
            focus(app, self.next_btn)

    # ---- keys ---------------------------------------------------------------
    def _keys(self, app, key):
        """The page's place in the key chain; see the module text."""
        if self.root is None:
            return key
        if key in ("ESCAPE", "F1", "F2"):
            return key
        if app.focused() is self.program and not self.blank() and key not in DECK_KEYS:
            return self.program.capture_key(app, key)
        if key in NEXT_KEYS:
            self.step_on(app)
        elif key in BACK_KEYS:
            self.step_back(app)
        elif key == "HOME":
            self.go(0, app)
        elif key == "END":
            self.go(len(SLIDES) - 1, app)
        elif key in ("1", "2", "3", "4", "5", "6", "7", "8", "9"):
            self.go(int(key) - 1, app)
        elif key in ("c", "C"):
            self.next_kind(app)
        elif key in ("b", "B"):
            self.toggle_blank(app)
        else:
            return key
        return None

    # ---- life cycle ---------------------------------------------------------
    def enter(self, app):
        self._capture = nav.push_capture(app, self._keys)
        host = getattr(app, "fx", None)
        self.focus_for(app)
        if app.focused() is not self.program:
            focus(app, self.next_btn)       # Enter goes on, as the title says
        if host is None or app.static:
            return
        self.keeper = host.play(Keeper())
        st = self.state
        if not st.get("arrived"):
            st["arrived"] = True
            self.play(app, self.before(app))

    def before(self, app):
        """What the screen showed before this page: None when nothing was
        drawn yet or it was another size."""
        scr = getattr(app, "screen", None)
        if scr is None or (scr.cols, scr.rows) != (app.cols, app.rows):
            return None
        if scr.ch.count(" ") == len(scr.ch):
            return None
        return fx.Frame.grab(scr)

    def leave(self, app):
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        host = getattr(app, "fx", None)
        if host is not None:
            if self.cut is not None:
                host.drop(self.cut)
            if self.keeper is not None:
                host.drop(self.keeper)
        self.cut = self.keeper = None
        return True

    def tick(self, app, now):
        moved = False
        host = getattr(app, "fx", None)
        if self.cut is not None and (host is None or not host.playing(self.cut)):
            self.cut = None
        if app.static or self.root is None or self.blank():
            return None if moved else False
        name = SLIDES[self.index()]
        if name == "chart":
            due = self.state.get("chart_at")
            if due is None or now < due - CHART_EVERY or now >= due:
                self.state["chart_at"] = now + CHART_EVERY
                for walk in self.state["walks"]:
                    walk.step()
                self.chart.series = [w.values for w in self.state["walks"]]
                moved = True
        elif name == "app" and self.program.inner is not None:
            before = self.program.changes
            self.program.tick()
            moved = self.program.changes != before
        if moved:
            app.invalidate()
        return None if moved else False


def _kinds():
    """How many kinds of widget the library can build from a page document."""
    from console_ui.designer import kinds
    return len(kinds())


PAGE = PageInfo("slides", order=100, title="@demo.slides.title", blurb="@demo.slides.blurb",
                factory=SlidesPage,
                tags=("presentation", "talk", "slides", "deck", "cut", "chart", "markdown",
                      "bigtext", "appview"))

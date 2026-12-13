"""
chrome.py: the app's look and its four chrome modes.

Intro and transitions: an intro effect replayed on this page with
``App.reveal(effect)``, the page transition (``App.page_transition``) and
its duration, tried here with ``App.reveal(effect, old_rects)``. An effect
writes the frame as it is now, so each button first shows what the effect
starts from: the empty desktop for the intro, another page for the
transition.

Look: ``App.shadows``, ``App.shadow_style``, ``App.zebra``, ``App.dotted``
and ``App.show_size``. They change the whole app while the page is up and
the sample app on the right; ``leave`` puts every one of them back, the
transition and its duration too.

Chrome modes: ``App.chrome`` in each of its four values, each in an app of
its own shown by a kit ``AppView``, so this app keeps its chrome.

``Toggle`` and ``Slider`` have no change callback, so ``tick`` reads them,
and the ``Segmented`` strips with them, and applies what changed.
"""
import textwrap
import time

from console_ui import App, i18n, intro
from console_ui.widgets import Button, Label, Panel, Slider, Table, Toggle
from console_ui.widgets_layout import Flex, Grid, Segmented

from demo.kit.appview import AppView
from demo.kit.page import DemoPage
from demo.registry import PageInfo

__all__ = ["ChromePage", "MODES", "INTROS", "TRANSITIONS", "FLAGS", "make_sample",
           "make_mode", "PAGE"]

#: App.chrome values, in view order.
MODES = ("two-row", "one-row", "hotkeys", "none")
#: Intro effects (App.intro / App.reveal).
INTROS = tuple(intro.EFFECTS)
#: Page transitions; "none" is None on the app.
TRANSITIONS = ("none",) + tuple(intro.TRANSITION_EFFECTS)
#: App attributes this page changes and puts back.
FLAGS = ("shadows", "shadow_style", "zebra", "dotted", "show_size", "page_transition",
         "transition_duration")
#: Seconds the screen that an effect starts from stays up.
STAGE_PAUSE = 0.3
#: Sample table rows.
HOSTS = (("web-01", 42), ("web-02", 37), ("db-01", 81), ("db-02", 64), ("cache", 12),
         ("queue", 29), ("auth", 8), ("batch", 93), ("mail", 21), ("dns", 3))


def _t(key, **kw):
    return i18n.t("demo.chrome." + key, **kw)


# --------------------------------------------------------------------------- #
# The inner apps.
# --------------------------------------------------------------------------- #
def make_sample(theme, look):
    """``make(cols, rows)`` for the look sample: the dotted desktop, a panel
    with its shadow and a zebra table, in the flags of ``look()``."""
    def make(cols, rows):
        a = App(cols=cols, rows=rows, theme=theme, title=_t("box.sample"))
        a.chrome = "none"
        apply_look(a, look())
        pw = max(12, min(22, cols * 2 // 5))
        ph = max(4, min(7, rows - 3))
        a.add(Panel(2, 1, pw, ph, _t("sample.panel")))
        text = textwrap.wrap(_t("sample.text").replace("\n", " "), max(4, pw - 4))
        for i, line in enumerate(text[:ph - 2]):
            a.add(Label(4, 2 + i, line, role="textDim"))
        tx = pw + 5
        tw = cols - tx - 1
        if tw >= 12:
            cols_ = [{"title": _t("sample.host"), "w": max(6, tw - 9)},
                     {"title": _t("sample.cpu"), "w": 4, "align": "right"}]
            table = Table(tx, 1, cols_, [list(r) for r in HOSTS], w=tw, h=max(3, rows - 2),
                          header="border")
            table.focusable = False
            a.add(table)
        return a
    return make


def make_mode(mode, theme):
    """``make(cols, rows)`` for an app in chrome ``mode``."""
    def make(cols, rows):
        a = App(cols=cols, rows=rows, theme=theme, title=_t("mode." + mode))
        a.system_menu = False
        a.menubar = [(_t("menu.file"), [{"label": _t("menu.open")}, {"label": _t("menu.save")}]),
                     (_t("menu.view"), [{"label": _t("menu.zoom")}])]
        a.hotkeys = [("F1", _t("key.help")), ("F5", _t("key.run")), ("F10", _t("key.menu"))]
        a.chrome = mode
        a.shadows = False
        a.show_size = False
        x, y, w, h = a.page_rect()
        a.add(Panel(x, y, w, h, _t("mode." + mode)))
        lines = textwrap.wrap(_t("about." + mode).replace("\n", " "), max(4, w - 4))
        lines += ["", _t("rows", rows=h, total=rows)]
        if h - 2 < len(lines):
            lines = lines[:max(0, h - 4)] + lines[-1:]
        for i, line in enumerate(lines[:max(0, h - 2)]):
            a.add(Label(x + 2, y + 1 + i, line[:max(0, w - 4)],
                        role="accent" if i == len(lines) - 1 else "text"))
        room = h - 2 - len(lines) - 1
        if room >= 5 and w >= 16:
            cols_ = [{"title": _t("sample.host"), "w": max(6, w - 15)},
                     {"title": _t("sample.cpu"), "w": 4, "align": "right"}]
            table = Table(x + 2, y + len(lines) + 2, cols_, [list(r) for r in HOSTS],
                          w=w - 4, h=min(room, len(HOSTS) + 2), header="border")
            table.focusable = False
            a.add(table)
        if mode == "one-row":
            a.ONE_ROW_KEYS = "F10  ^Q"     # the menu labels keep their room
        return a
    return make


def apply_look(app, look):
    """Set the look flags of ``look`` (a dict) on ``app``."""
    for key in ("shadows", "zebra", "dotted", "show_size"):
        if key in look:
            setattr(app, key, look[key])
    if "shadow_style" in look:
        app.shadow_style = look["shadow_style"]


def _box(title, children, sizes=None, orientation="v", pad=(0, 1)):
    return Flex(orientation=orientation, frame="box", pad=pad, title=title, children=children,
                sizes=sizes)


class ChromePage(DemoPage):
    """Intro replay, transitions, look flags, and the four chrome modes."""

    title = "@demo.chrome.title"
    help = "@demo.chrome.help"
    min_size = (76, 20)
    tick_interval = 0.1

    intro_fx = transition = duration = style = sample = None
    toggles = {}
    views = ()
    boxes = ()

    def look(self):
        """The look the controls ask for."""
        st = self.state
        return {"shadows": st.get("shadows", True), "zebra": st.get("zebra", True),
                "dotted": st.get("dotted", True), "show_size": st.get("show_size", True),
                "shadow_style": st.get("shadow_style", "alpha")}

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        st = self.state
        self._theme = app.theme_key

        self.intro_fx = Segmented(0, 0, [_t("fx." + e) for e in INTROS],
                                  sel=st.get("intro", INTROS.index("windows")))
        self.intro_fx.tooltip = _t("tip.intro")
        # a strip like the intro's, not a Select: a closed Select is a filled
        # bar and reads as a third button above the two real ones
        self.transition = Segmented(0, 0, [_t("fx." + e) for e in TRANSITIONS],
                                    sel=st.get("transition", 0))
        self.transition.tooltip = _t("tip.transition")
        self.duration = Slider(0, 0, value=st.get("duration", 4), lo=1, hi=15, w=22, unit="00")
        self.duration.tooltip = _t("tip.duration")
        replay = Button(0, 0, _t("replay"), "primary", self.replay)
        trial = Button(0, 0, _t("try"), on_activate=self.try_transition)
        ms = Label(0, 0, _t("ms"), role="textDim")
        # each button sits in the box of what it plays
        intro_box = _box(_t("box.intro"),
                         [Flex(orientation="h", gap=1, sizes=[self.intro_fx.w, replay.w],
                               children=[self.intro_fx, replay])], sizes=[1])
        trans_box = _box(_t("box.transition"),
                         [self.transition,
                          Flex(orientation="h", gap=1, sizes=[22, ms.w, trial.w],
                               children=[self.duration, ms, trial])], sizes=[1, 1])
        # the left column is as wide as its widest row asks (two frame
        # columns and two of padding), and leaves the sample at least 20
        need = max(self.intro_fx.w + 1 + replay.w, self.transition.w,
                   22 + 1 + ms.w + 1 + trial.w) + 4

        look = self.look()
        self.toggles = {}
        for key in ("shadows", "zebra", "dotted", "show_size"):
            tg = Toggle(0, 0, on=look[key])
            tg.tooltip = _t("tip." + ("size" if key == "show_size" else key))
            self.toggles[key] = tg
        self.style = Segmented(0, 0, [_t("style.alpha"), _t("style.solid")],
                               sel=0 if look["shadow_style"] == "alpha" else 1)
        self.style.tooltip = _t("tip.style")
        labs = {k: Label(0, 0, _t(k), role="label")
                for k in ("shadows", "style", "zebra", "dotted", "size")}
        dialog = Button(0, 0, _t("dialog"), on_activate=self.show_dialog)
        look_box = Grid(frame="box", title=_t("box.look"), pad=(0, 1), gap=(0, 1),
                        columns=["auto", 6, "auto", "1fr"], rows=[1, 1, 1],
                        children=[labs["shadows"], self.toggles["shadows"], labs["style"],
                                  self.style,
                                  labs["zebra"], self.toggles["zebra"], labs["dotted"],
                                  self.toggles["dotted"],
                                  labs["size"], self.toggles["show_size"], dialog],
                        cells=[None] * 10 + [[2, 2, 1, 2]])
        first = max(labs[k].w for k in ("shadows", "zebra", "size")) + 1 + 6 + 1
        need = max(need, 4 + first + max(dialog.w, max(labs["style"].w, labs["dotted"].w)
                                         + 1 + max(self.style.w, 6)))
        left = max(46, min(need, app.page_rect()[2] - 21))

        self.sample = AppView(0, 0, 40, 10, make=make_sample(app.theme_key, self.look))
        sample_box = _box(_t("box.sample"), [self.sample], pad=0)

        self.views = []
        mode_boxes = []
        for mode in MODES:
            v = AppView(0, 0, 24, 8, make=make_mode(mode, app.theme_key))
            v.tooltip = _t("about." + mode).replace("\n", " ")
            self.views.append(v)
            mode_boxes.append(_box(_t("mode." + mode), [v], pad=0))
        modes = Flex(orientation="h", gap=1, children=mode_boxes)
        self.boxes = [intro_box, trans_box, look_box, sample_box] + mode_boxes

        self.root = Grid(fill=True, columns=[left, "1fr"], rows=[3, 4, 5, "1fr"], gap=(0, 1),
                         children=[intro_box, trans_box, look_box, sample_box, modes],
                         cells=[[0, 0], [1, 0], [2, 0], [0, 1, 3, 1], [3, 0, 1, 2]])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [self.root]

    # ---- actions --------------------------------------------------------------
    def rects(self):
        """``(x, y, w, h)`` of the page's boxes: the windows of the effects
        (the boxes are layout frames, not panels, so the app finds none)."""
        return [(b.x, b.y, b.w, b.h) for b in self.boxes]

    def _stage(self, app, widgets):
        """Show ``widgets`` in place of the page for ``STAGE_PAUSE`` seconds.
        An effect writes the page as it is: over a terminal that shows the
        page already, nothing would be seen to move."""
        saved = app.widgets
        app.widgets = widgets
        try:
            app.repaint()
        finally:
            app.widgets = saved
        if STAGE_PAUSE and not getattr(app, "static", False):
            time.sleep(STAGE_PAUSE)

    def replay(self, app):
        """Empty the desktop, then bring the page in by the chosen intro
        effect, as on an app's first frame."""
        effect = INTROS[self.intro_fx.sel]
        self._stage(app, [])
        app.reveal(effect, duration=self.duration.value / 10.0, rects=self.rects())
        return effect

    def try_transition(self, app):
        """Show another page for a moment, then come back by the chosen
        page transition, as PageManager does when it mounts a page."""
        effect = TRANSITIONS[self.transition.sel]
        x, y, w, h = app.page_rect()
        other = [Panel(x + 3, y + 1, max(10, w * 2 // 5), max(4, h - 5), _t("sample.panel")),
                 Panel(x + w // 2, y + 3, max(10, w // 2 - 4), max(4, h - 5),
                       _t("sample.panel"))]
        self._stage(app, other)
        if effect == "none":
            app.repaint()
            return None
        old = [(p.x, p.y, p.w + 2, p.h + 1) for p in other]
        app.reveal(effect, old_rects=old, duration=self.duration.value / 10.0,
                   rects=self.rects())
        return effect

    def show_dialog(self, app):
        on, off = _t("on"), _t("off")
        return app.message_box("info", _t("dialog.title"),
                               _t("dialog.text", style=app.shadow_style,
                                  shadows=on if app.shadows else off).split("\n"))

    # ---- life cycle -----------------------------------------------------------
    def enter(self, app):
        self.state["saved"] = {k: getattr(app, k) for k in FLAGS}
        self._apply(app)

    def leave(self, app):
        saved = self.state.pop("saved", None) or {}
        for key in FLAGS:
            if key in saved:
                setattr(app, key, saved[key])
        app.invalidate()
        return True

    def _apply(self, app):
        apply_look(app, self.look())
        effect = TRANSITIONS[self.state.get("transition", 0)]
        app.page_transition = None if effect == "none" else effect
        app.transition_duration = self.state.get("duration", 4) / 10.0
        inner = self.sample.inner if self.sample is not None else None
        if inner is not None:
            apply_look(inner, self.look())
        app.invalidate()

    def tick(self, app, now):
        st, changed = self.state, False
        for key, tg in self.toggles.items():
            if st.get(key, True) != tg.on:
                st[key] = tg.on
                changed = True
        style = ("alpha", "solid")[self.style.sel]
        if st.get("shadow_style", "alpha") != style:
            st["shadow_style"] = style
            changed = True
        for key, w, attr in (("intro", self.intro_fx, "sel"),
                             ("transition", self.transition, "sel"),
                             ("duration", self.duration, "value")):
            if st.get(key) != getattr(w, attr):
                st[key] = getattr(w, attr)
                changed = True
        if changed:
            self._apply(app)
        if app.theme_key != self._theme:
            self._theme = app.theme_key
            for v in [self.sample] + list(self.views):
                v.set_theme(app.theme_key)
            changed = True
        views = [self.sample] + list(self.views)
        before = [v.changes for v in views]
        for v in views:
            v.tick()
        # False: no setting changed and no app inside sent a new frame
        # (idle_repaint="auto" then composes nothing)
        if changed or [v.changes for v in views] != before:
            return None
        return False


PAGE = PageInfo("chrome", order=110, title="@demo.chrome.title", blurb="@demo.chrome.blurb",
                factory=ChromePage,
                tags=("chrome", "intro", "transition", "shadow", "zebra", "dotted", "appview",
                      "hotkeys", "menu bar", "status bar"))

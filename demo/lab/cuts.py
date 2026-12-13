"""
cuts.py: pages that slide, push, fold and melt into each other.

consoleUI changes a page in one frame; its page transition
(``App.page_transition``) dissolves the new frame in through a mask, and
nothing moves. This page uses the cuts of ``demo/kit/cuts.py``: a still of
the old page is kept, and on every frame the new page the app has just
drawn is mixed with it, row by row, for the eased progress of the cut.

What is on the page
-------------------
* The list of the eight cuts (``KINDS``); Enter on it, ``Try it`` and the
  keys ``1`` to ``8`` play the selected cut from a still of Home to this
  page. The still is taken by one ``AppView`` of the demo at the screen's
  size and theme that is never added to the page (as the Inception page
  takes its pictures); it is taken again when the size, the theme or the
  language changed.
* The film strip (``Strip``): the selected cut frozen at 20, 40, 60 and
  80 per cent between two small specimen pages, so each cut can be told
  from the others without playing it.
* The length strip (0.25, 0.4, 0.8 s).
* The switch "Use for every page change": while it is on, a ``CutWatch``
  plays the selected cut on every page change of the demo, on this page or
  any other, and ``App.page_transition`` is None (the library's transition
  would play over it). Off gives the transition back. A transition set
  later (on "Effects and bars") wins: the watch plays nothing while one is
  set, and the switch reads off on the next visit.

On the first entry of a live or recorded run the page arrives with the
selected cut, from the frame the screen showed before (Home's still when it
showed nothing yet). A static run plays nothing.

What the page takes and gives back: its key capture, the cut it played and
``App.page_transition`` while it arrives. The watch is the one thing that
outlives the page, on purpose, and only while the switch is on.
"""
from console_ui import BOLD, i18n
from console_ui.screen import Screen
from console_ui.widgets import Button, ListBox, Toggle, Widget
from console_ui.widgets_layout import Flex, Segmented

from .. import nav
from ..kit import fx
from ..kit.appview import AppView
from ..kit.bigtext import ROWS, measure, render
from ..kit.cuts import KINDS, SPEEDS, Cut, CutWatch, mix
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["CutsPage", "Strip", "CutList", "Switch", "specimen", "STEPS"]

#: Where the film strip freezes the cut.
STEPS = (0.2, 0.4, 0.6, 0.8)
#: The keys that pick a cut and play it.
DIGITS = {str(n + 1): n for n in range(len(KINDS))}


def _t(key, **kw):
    return i18n.t("demo.cuts." + key, **kw)


# --------------------------------------------------------------------------- #
# the film strip
# --------------------------------------------------------------------------- #
def specimen(w, h, letter, caption, fg, bg, edge):
    """A small page for the film strip: a box in ``edge`` on ``bg``, a big
    ``letter`` in the middle and ``caption`` on the bottom row, as an
    ``fx.Frame`` of ``w`` x ``h``."""
    n = max(0, w) * max(0, h)
    frame = fx.Frame(w, h, [" "] * n, [fg] * n, [bg] * n, [0] * n)
    if w < 1 or h < 1:
        return frame
    ch, fgs, ats = frame.ch, frame.fg, frame.at

    def put(x, y, c, color=fg, at=0):
        if 0 <= x < w and 0 <= y < h:
            i = y * w + x
            ch[i], fgs[i], ats[i] = c, color, at

    if w >= 2 and h >= 2:
        for x in range(1, w - 1):
            put(x, 0, "─", edge)
            put(x, h - 1, "─", edge)
        for y in range(1, h - 1):
            put(0, y, "│", edge)
            put(w - 1, y, "│", edge)
        put(0, 0, "┌", edge)
        put(w - 1, 0, "┐", edge)
        put(0, h - 1, "└", edge)
        put(w - 1, h - 1, "┘", edge)
    if h >= ROWS + 2 and w >= measure(letter) + 2:
        top = max(1, (h - ROWS) // 2)
        left = (w - measure(letter)) // 2
        for r, line in enumerate(render(letter)):
            for k, c in enumerate(line):
                if c != " ":
                    put(left + k, top + r, c)
    elif h >= 3:
        put(w // 2, (h - 1) // 2, letter, fg, BOLD)
    if h >= 3 and w >= 6:
        text = " %s " % caption
        text = text[:w - 2]
        left = (w - len(text)) // 2
        for k, c in enumerate(text):
            put(left + k, h - 1, c, fg, BOLD)
    return frame


class Strip(Widget):
    """The selected cut frozen at ``STEPS`` between two specimen pages: a
    2 x 2 grid of small pictures with the share of the cut over each, or
    one picture at half way where the room is short. ``kind`` is the cut
    shown; set it and the strip draws that one."""

    kind = "filmstrip"
    stretch = "both"

    def __init__(self, cut="slide"):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.cut = cut
        self._pages = None          # (w, h, old, new) of the specimens

    def panes(self):
        """``[(x, y, w, h, progress)]`` of the pictures, each with a caption
        row above it."""
        x, y, w, h = self.x, self.y, self.w, self.h
        if w >= 40 and h >= 10:
            pw, ph = (w - 2) // 2, (h - 3) // 2
            out = []
            for i, p in enumerate(STEPS):
                out.append((x + (i % 2) * (pw + 2), y + 1 + (i // 2) * (ph + 2), pw, ph, p))
            return out
        if w >= 4 and h >= 3:
            return [(x, y + 1, w, h - 1, 0.5)]
        return []

    def pages(self, w, h):
        """The two specimen pages at ``w`` x ``h``, made once per size and
        language."""
        key = (w, h, i18n.ensure_loaded())
        got = self._pages
        if got is None or got[0] != key:
            old = specimen(w, h, "A", _t("old"), "text", "winBg2", "border")
            new = specimen(w, h, "B", _t("new"), "accentFg", "accent", "accentFg")
            got = self._pages = (key, old, new)
        return got[1], got[2]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            for px, py, pw, ph, p in self.panes():
                old, new = self.pages(pw, ph)
                scr.text(px, py - 1, _t("step", n=int(round(p * 100))), "textMuted", "winBg", 0,
                         clip=pw)
                for r, row in enumerate(mix(self.cut, old, new, p)):
                    scr.cells(px, py + r, *row)


# --------------------------------------------------------------------------- #
# controls
# --------------------------------------------------------------------------- #
class CutList(ListBox):
    """The cuts; Enter plays the selected one (``on_try(app)``)."""

    kind = "cutlist"
    on_try = None

    def on_key(self, key, app):
        if key == "ENTER" and self.on_try is not None:
            self.on_try(app)
            return True
        return super().on_key(key, app)


class Switch(Toggle):
    """A ``Toggle`` that says when it flips: ``on_flip(on, app)``."""

    on_flip = None

    def _flipped(self, app):
        if self.on_flip is not None:
            self.on_flip(self.on, app)

    def on_key(self, key, app):
        done = super().on_key(key, app)
        if done:
            self._flipped(app)
        return done

    def on_click(self, app, lx, ly, btn=0):
        super().on_click(app, lx, ly, btn)
        self._flipped(app)


# --------------------------------------------------------------------------- #
class CutsPage(DemoPage):
    """Eight ways for one page to replace another, tried on this one."""

    title = "@demo.cuts.title"
    help = "@demo.cuts.help"
    min_size = (56, 16)

    listing = strip = speeds = switch = about = every = root = None
    cut = None                  # the cut this page played (entry or Try)
    _capture = None
    _held = None                # app.page_transition while the page arrives

    # ---- what is chosen -------------------------------------------------------
    def chosen(self):
        """Index of the selected cut."""
        return max(0, min(len(KINDS) - 1, int(self.state.get("kind", 0))))

    def seconds(self):
        return SPEEDS[max(0, min(len(SPEEDS) - 1, int(self.state.get("speed", 1))))]

    def watch(self, app):
        """The ``CutWatch`` the switch started, while it plays and no page
        transition is set; else None."""
        watch = self.state.get("watch")
        host = getattr(app, "fx", None)
        if watch is None or host is None or not host.playing(watch) or app.page_transition:
            return None
        return watch

    # ---- the page -------------------------------------------------------------
    def content(self, app):
        st = self.state
        k = self.chosen()
        self.listing = CutList(0, 0, ["%d  %s" % (n + 1, _t("kind." + kind))
                                      for n, kind in enumerate(KINDS)],
                               sel=k, w=30, h=len(KINDS) + 2, on_select=self._picked)
        self.listing.on_try = self.try_cut
        self.listing.status_hint = _t("status.list")
        self.speeds = Segmented(0, 0, [_t("speed.%d" % n) for n in range(len(SPEEDS))],
                                sel=int(st.get("speed", 1)), on_change=self._paced)
        self.switch = Switch(0, 0, on=self.watch(app) is not None)
        self.switch.on_flip = self._flipped
        trial = Button(0, 0, _t("try"), variant="primary", on_activate=self.try_cut)
        self.every = Line("", role="textMuted")
        self.strip = Strip(KINDS[k])
        self.about = Line("", role="text")
        self.hint = Line(_t("keys"), role="textMuted")
        self._describe()
        left = Flex(orientation="v", sizes=[len(KINDS) + 2, 1, 1, 1, 1, 1, 1, 1, 1, "1fr"],
                    children=[self.listing, Line(""), Line(_t("speed"), role="textDim"),
                              self.speeds, Line(""), Line(_t("every"), role="textDim"),
                              Flex(orientation="h", gap=1, sizes=[6, "1fr"],
                                   children=[self.switch, self.every]),
                              Line(""), trial, Line("")])
        right = Flex(orientation="v", sizes=["1fr", 1, 1],
                     children=[self.strip, self.about, self.hint])
        body = Flex(orientation="h", gap=2, sizes=[30, "1fr"], children=[left, right])
        self.root = Flex(orientation="v", fill=True, sizes=[1, 1, "1fr"],
                         children=[Line(_t("lacks")), Line(""), body])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def _describe(self):
        kind = KINDS[self.chosen()]
        if self.about is not None:
            self.about.set_text("[accent::b]%s:[-] %s" % (_t("kind." + kind), _t("line." + kind)))
        if self.strip is not None:
            self.strip.cut = kind
        if self.every is not None:
            on = self.switch is not None and self.switch.on
            self.every.set_text(_t("every.on") if on else "")

    # ---- choices --------------------------------------------------------------
    def _picked(self, index, app):
        self.state["kind"] = index
        self._describe()
        watch = self.state.get("watch")
        if watch is not None:
            watch.kind = KINDS[index]

    def _paced(self, index, app):
        self.state["speed"] = index
        watch = self.state.get("watch")
        if watch is not None:
            watch.seconds = self.seconds()

    def pick(self, index, app):
        """Select cut ``index`` (the list follows) and play it."""
        if self.listing is not None:
            self.listing.sel = index
        self._picked(index, app)
        self.try_cut(app)

    def _flipped(self, on, app):
        if on:
            self.watch_on(app)
        else:
            self.watch_off(app)
        self._describe()

    def watch_on(self, app):
        """Every page change plays the selected cut; the page transition is
        put aside until ``watch_off``."""
        st = self.state
        host = getattr(app, "fx", None)
        if host is None or self.watch(app) is not None:
            return
        held = self._held if self._held is not None else app.page_transition
        self._held = None
        st["saved_transition"] = held
        app.page_transition = None
        st["watch"] = host.play(CutWatch(KINDS[self.chosen()], self.seconds()))

    def watch_off(self, app, restore=True):
        """Stop the watch; ``restore`` gives the page transition back."""
        st = self.state
        watch = st.pop("watch", None)
        host = getattr(app, "fx", None)
        if watch is not None and host is not None:
            host.drop(watch)
        saved = st.pop("saved_transition", None)
        if restore and saved and not app.page_transition:
            app.page_transition = saved

    # ---- playing --------------------------------------------------------------
    def play(self, app, old):
        """Play the selected cut from ``old`` (a frame of the whole screen)
        to this page. Nothing in a static app, whose clock stands still."""
        host = getattr(app, "fx", None)
        if host is None or app.static or old is None:
            return None
        if self.cut is not None:
            host.drop(self.cut)
        self.cut = host.play(Cut(old, KINDS[self.chosen()], self.seconds(), app.page_rect()))
        return self.cut

    def try_cut(self, app):
        """``Try it``: from a still of Home to this page."""
        return self.play(app, self.home_still(app))

    def home_still(self, app):
        """The demo's Home as a frame of the screen's size, in the theme and
        language in force: one ``AppView`` that is never on the page."""
        key = (app.cols, app.rows, app.theme_key, i18n.ensure_loaded())
        kept = self.state.get("still")
        if kept is not None and kept[0] == key:
            return kept[1]
        cols, rows = app.cols, app.rows
        if cols < 1 or rows < 1:
            return None

        def make(c, r):
            from .. import build
            return build(c, r, static=app.static, registry=app.registry,
                         recording=app.recording)

        view = AppView(0, 0, cols, rows, make=make, live=False, theme=app.theme_key)
        view.tick()
        film = Screen(cols, rows)
        view.draw(film, app.palette, app, False)
        frame = fx.Frame.grab(film)
        self.state["still"] = (key, frame)
        return frame

    def before(self, app):
        """What the screen showed before this page, or None: a blank screen
        (nothing was drawn yet) or one of another size."""
        scr = getattr(app, "screen", None)
        if scr is None or (scr.cols, scr.rows) != (app.cols, app.rows):
            return None
        if scr.ch.count(" ") == len(scr.ch):
            return None
        return fx.Frame.grab(scr)

    # ---- life cycle -----------------------------------------------------------
    def _keys(self, app, key):
        """``1`` .. ``8`` pick a cut and play it."""
        index = DIGITS.get(key)
        if index is None:
            return key
        self.pick(index, app)
        return None

    def enter(self, app):
        st = self.state
        self._capture = nav.push_capture(app, self._keys)
        if st.get("watch") is not None and self.watch(app) is None:
            self.watch_off(app, restore=False)      # a transition was set meanwhile
            if self.switch is not None:
                self.switch.on = False
            self._describe()
        if app.static or st.get("arrived") or getattr(app, "fx", None) is None:
            return
        st["arrived"] = True
        old = self.before(app) or self.home_still(app)
        if app.page_transition:
            # App.reveal would hold the old frame for transition_duration
            # before the cut moves; the transition is given back on the next
            # tick (or on leave).
            self._held = app.page_transition
            app.page_transition = None
        self.play(app, old)

    def _give_back(self, app):
        if self._held is not None:
            if not app.page_transition:
                app.page_transition = self._held
            self._held = None

    def leave(self, app):
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        host = getattr(app, "fx", None)
        if self.cut is not None and host is not None:
            host.drop(self.cut)
        self.cut = None
        self._give_back(app)
        return True

    def tick(self, app, now):
        self._give_back(app)
        if self.cut is not None and not app.fx.playing(self.cut):
            self.cut = None
        return False


PAGE = PageInfo("cuts", order=90, title="@demo.cuts.title", blurb="@demo.cuts.blurb",
                factory=CutsPage,
                tags=("transition", "slide", "push", "wipe", "melt", "zoom", "cube", "doors",
                      "page change", "effect"))

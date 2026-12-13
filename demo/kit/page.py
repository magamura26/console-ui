"""
page.py: DemoPage, the base class of every page in the demo.

A page implements ``content(app)`` instead of ``build(app)``:

    class ChartsPage(DemoPage):
        min_size = (60, 16)        # page area, see below
        tick_interval = 0.1        # optional: the app ticks this fast here

        def content(self, app):
            return [...]           # the widgets, as Page.build would

        def enter(self, app): ...  # optional, after the widgets are mounted
        def leave(self, app): ...  # optional, undo what enter() did
        def tick(self, app, now): ...   # optional, once per app tick

What the base class adds to ``console_ui.pages.Page``:

* **Size guard.** ``min_size`` is ``(cols, rows)`` of the *page area*
  (``app.page_rect()``: the screen without the menu and status rows, so an
  80x24 terminal gives 80x22). Below it ``build`` returns one centred card
  that names the terminal size the page needs, and ``content``, ``enter``
  and ``tick`` are not called. ``DemoApp.refit`` remounts the page when a
  resize crosses the limit.
* **enter / leave in pairs.** ``PageManager`` calls ``on_enter`` again on
  every remount (a language switch, ``refresh()``) and does not call
  ``on_leave`` from ``back()``. Here ``leave`` always runs before the next
  ``enter`` of any page on the same app, so "save in enter, restore in
  leave" is safe. ``leave`` may return False to veto a ``goto``.
* **tick_interval.** Applied to ``app.tick_interval`` while the page is
  mounted; the app's own value comes back when another page is mounted.
  ``anim_interval`` does the same for ``app.ANIM_INTERVAL``, the time
  between frames while something on the page animates.
* **state.** A dict made once per page object. Widgets are rebuilt on every
  mount, so whatever must survive a remount lives here.
"""
from console_ui import BOLD, i18n
from console_ui.pages import Page
from console_ui.widgets import Widget


class SizeCard(Widget):
    """The one widget of a page that does not fit: a centred box naming the
    terminal size the page needs. Follows the page area on every draw and
    paints nothing outside it, down to 1x1."""

    def __init__(self, page):
        super().__init__(0, 0, 1, 1, focusable=False)
        self.page = page

    def lines(self, app):
        """``(title, [text lines])`` for the current sizes."""
        px, py, pw, ph = app.page_rect()
        cols, rows = self.page.min_size
        # The page area is the screen minus the chrome rows: name the
        # terminal size, which is what the person can change.
        need = (cols + app.cols - pw, rows + app.rows - ph)
        return (i18n.t("demo.shell.size.title"),
                [i18n.t("demo.shell.size.need", cols=need[0], rows=need[1]),
                 i18n.t("demo.shell.size.have", cols=app.cols, rows=app.rows)])

    def draw(self, scr, t, app, focused):
        px, py, pw, ph = app.page_rect()
        if pw <= 0 or ph <= 0:
            self.x, self.y, self.w, self.h = px, py, 0, 0
            return
        title, lines = self.lines(app)
        bw = min(pw, max(len(s) for s in lines + [title]) + 6)
        bh = min(ph, len(lines) + 4)
        bx = px + (pw - bw) // 2
        by = py + (ph - bh) // 2
        self.x, self.y, self.w, self.h = bx, by, bw, bh
        with scr.clip(bx, by, bw, bh):
            boxed = bw >= 4 and bh >= 3
            if boxed:
                scr.box(bx, by, bw, bh, "border", "winBg")
                scr.text(bx + 2, by, " " + title + " ", "title", "winBg", BOLD,
                         clip=bw - 4, ellipsis=True)
                ix, iy, iw, ih = bx + 2, by + 1, bw - 4, bh - 2
            else:
                scr.fill(bx, by, bw, bh, " ", "text", "winBg", 0)
                ix, iy, iw, ih = bx, by, bw, bh
            top = iy + max(0, (ih - len(lines)) // 2)
            for n, s in enumerate(lines[:ih]):
                scr.text(ix, top + n, s, "text", "winBg", 0, clip=iw, ellipsis=True)


class DemoPage(Page):
    """Base class of the demo's pages; see the module docstring."""

    #: (cols, rows) of page area needed. (0, 0) = any size.
    min_size = (0, 0)
    #: Seconds between app ticks while this page is mounted; None = the app's.
    tick_interval = None
    #: Seconds between animation frames while this page is mounted
    #: (``App.ANIM_INTERVAL``); None = the app's.
    anim_interval = None
    #: The ``PageInfo`` this page was made from (``PageInfo.make``), or None.
    info = None
    #: True while the size card is mounted instead of the content.
    guarded = False

    _entered = False

    @property
    def state(self):
        """The page's own dict: made on first use, kept for the life of the
        page object, never touched by a remount."""
        return self.__dict__.setdefault("_state", {})

    # ---- what a page implements ---------------------------------------------
    def content(self, app):
        """Return the page's widgets. Called on every mount that fits."""
        return []

    def enter(self, app):
        """After the content is mounted. Always paired with ``leave``."""

    def leave(self, app):
        """Before the content goes away. Return False to veto a ``goto``
        (ignored where the page is going away regardless)."""
        return True

    # ---- Page contract ------------------------------------------------------
    def fits(self, app):
        """Is the page area at least ``min_size``?"""
        _, _, w, h = app.page_rect()
        cols, rows = self.min_size
        return w >= cols and h >= rows

    def build(self, app):
        self.guarded = not self.fits(app)
        if self.guarded:
            return [SizeCard(self)]
        return list(self.content(app) or ())

    def on_enter(self, app):
        # Close whatever is still open on this app: this page before a
        # remount, or the page PageManager.back() left without on_leave.
        prev = getattr(app, "entered_page", None)
        if prev is not None:
            prev._close(app)
        base = getattr(app, "base_tick_interval", None)
        if base is None:
            base = app.base_tick_interval = app.tick_interval
        if self.tick_interval is None or self.guarded:
            app.tick_interval = base
        else:
            app.tick_interval = self.tick_interval
        anim = getattr(app, "base_anim_interval", None)
        if anim is None:
            anim = app.base_anim_interval = app.ANIM_INTERVAL
        app.ANIM_INTERVAL = (anim if self.anim_interval is None or self.guarded
                             else self.anim_interval)
        if not self.guarded:
            self._entered = True
            app.entered_page = self
            self.enter(app)

    def on_leave(self, app):
        if self._entered:
            if self.leave(app) is False:
                return False
            self._entered = False
            if getattr(app, "entered_page", None) is self:
                app.entered_page = None
        base = getattr(app, "base_tick_interval", None)
        if base is not None:
            app.tick_interval = base
        anim = getattr(app, "base_anim_interval", None)
        if anim is not None:
            app.ANIM_INTERVAL = anim
        return True

    def _close(self, app):
        """``leave`` without a veto, for a page that is already gone."""
        if getattr(app, "entered_page", None) is self:
            app.entered_page = None
        if self._entered:
            self._entered = False
            self.leave(app)

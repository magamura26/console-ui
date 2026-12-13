"""
app.py: DemoApp, the one App subclass of the demo.

It keeps the stock system menu (Help, Theme, Language, About, Quit) and
overrides only what the demo words differently: ``about()``,
``pick_lang()`` and ``show_help()`` (F1 twice, or the menu, reaches the
page's help from any control). ``on_tick`` hands the tick to the mounted page, to the
frame effects, to the tour when one plays, and to the screensaver. The menu bar
in front of the system menu and the keys named in the status row come from
``demo/nav.py``.

``demo.build()`` fills in ``pm`` (the PageManager), ``registry``, ``home``
and ``nav``; this module does not import any page.
"""
import time

from console_ui import App, __version__, i18n
from console_ui.widgets import Widget

from . import registry as _registry

#: The languages the demo has string tables for. The Language dialog lists
#: these and nothing else.
DEMO_LANGS = ["en", "hu", "de"]
#: The keys that ask for help (``App.tooltip_key`` is the first).
HELP_KEYS = ("F1", "?")
#: A control with neither help nor a tooltip: asked for its help, the
#: library answers with the page's.
_PLAIN = Widget(0, 0)



#: ``time.monotonic``'s value, read from ``time.perf_counter``: on Windows
#: before Python 3.13 ``monotonic`` moves in 15.6 ms steps, which caps an
#: animation at 64 different pictures a second however fast it is drawn.
_FINE_OFFSET = time.monotonic() - time.perf_counter()
_MONOTONIC = time.monotonic


def fine_clock():
    """Seconds on the ``time.monotonic`` scale, at ``perf_counter``
    resolution (the demo's ``App.clock``). A replaced ``time.monotonic``
    (a made-up clock: tours, tests) is followed as it is."""
    if time.monotonic is not _MONOTONIC:
        return time.monotonic()
    return time.perf_counter() + _FINE_OFFSET


class DemoApp(App):
    """``App`` plus the page plumbing the demo's pages rely on.

    ``static``    True freezes ``clock`` at 0.0 (first-frame snapshots)
    ``recording`` True for the app the tour recorder plays on: not static,
                  but on a made-up clock
    ``live``      (read only) True for the demo in front of a person: neither
                  static nor recording. Only a live app may show the wall
                  clock or let a worker's pace decide what is drawn
    ``clock``     callable returning seconds; ``tick(app, now)`` gets its value
    ``pm``        the ``PageManager`` (set by ``demo.build``)
    ``registry``  the ``demo.registry.Registry`` (set by ``demo.build``)
    ``home``      the Home page object (set by ``demo.build``)
    ``nav``       the ``demo.nav.Nav`` of this app (set by ``demo.build``)
    ``tour``      the ``demo.tour.Tour`` that is playing, else None (set and
                  cleared by ``demo/tour.py``)
    ``tour_speed``  the tour's speed factor: 0.5, 1.0 or 2.0
    ``saver``     the ``demo.saver.Saver`` of this app (set by ``demo.build``)
    ``fx``        the ``demo.kit.fx.FxHost`` of this app: effects that repaint
                  the finished frame (set by ``demo.build``)
    ``tape``      the ``demo.kit.tape.Tape`` recording the session: set by
                  ``demo.main`` for a real run, by the tour recorder, or by
                  the Rewind page on its first visit; else None
    ``idle_seconds``  seconds without a key or mouse event before the
                  screensaver starts; None: never
    ``tip_up``    True while the tooltip ``show_help`` put up is held
    """

    #: Set by ``demo.nav.install``. None: no menus of the demo, stock keys.
    nav = None
    #: The tour that is playing (``demo/tour.py``), or None.
    tour = None
    #: Speed factor of the tour; the Tour menu and ``+`` / ``-`` change it.
    tour_speed = 1.0
    #: The screensaver (``demo/saver.py``), or None.
    saver = None
    #: The frame-effects host (``demo/kit/fx.py``), or None.
    fx = None
    #: The tape that records the session (``demo/kit/tape.py``), or None.
    tape = None
    #: Idle seconds before the screensaver starts. None disables it.
    idle_seconds = 60.0
    #: True while ``show_help`` holds a control's tooltip on the screen.
    tip_up = False
    #: An idle pass composes a frame only when something changed (see
    #: ``App.idle_repaint`` and ``on_tick``); True composes on every tick.
    idle_repaint = "auto"

    def __init__(self, cols=None, rows=None, theme="syard", static=False,
                 transport=None, recording=False):
        _registry.register_strings()
        if i18n.ensure_loaded() not in DEMO_LANGS:
            i18n.set(DEMO_LANGS[0])
        super().__init__(cols=cols, rows=rows, theme=theme,
                         title=i18n.t("demo.shell.title"),
                         system_menu=True, transport=transport)
        self.static = bool(static)
        self.recording = bool(recording)
        self.clock = (lambda: 0.0) if self.static else fine_clock
        self.pm = None
        self.registry = None
        self.home = None
        self._page_objects = {}
        # Read and written by DemoPage (demo/kit/page.py).
        self.base_tick_interval = self.tick_interval
        self.base_anim_interval = self.ANIM_INTERVAL
        self.entered_page = None
        self.on_resize = type(self).refit
        # Text fields draw their own caret; keep the terminal cursor hidden.
        self.hardware_cursor = False
        # The drawn caret blinks; a static app (tests, snapshots) holds it.
        self.caret_blink = 0.0 if self.static else 0.5

    @property
    def live(self):
        """Neither static nor recording: see the class text."""
        return not self.static and not self.recording

    # ---- menu bar and status row --------------------------------------------
    def menus(self):
        """The section menus and the Tour menu (kept current by ``nav``),
        then the stock system menu."""
        nav = self.nav
        if nav is not None:
            bar = nav.menubar()
            if self.menubar is not bar:
                self.menubar = bar
        return super().menus()

    @property
    def STATUS_KEYS(self):  # noqa: N802 (the library reads this name)
        """The keys at the right of the status row: the demo's own once
        ``nav`` is installed, the library's before."""
        return None if self.nav is None else self.nav.status_keys()

    # ---- system menu ---------------------------------------------------------
    def about_lines(self):
        """The four lines of the About box, from the string table."""
        import platform                     # on use: about 6 ms to import on Windows
        return [i18n.t("demo.shell.about.name"),
                i18n.t("demo.shell.about.version", version=__version__),
                i18n.t("demo.shell.about.credit"),
                i18n.t("demo.shell.about.python", version=platform.python_version())]

    def about(self):
        self.message_box("info", i18n.t("menu.about.title"), self.about_lines())

    # ---- help ----------------------------------------------------------------
    def show_help(self, w=None):
        """F1 and ``?`` (the library calls this with the focused control),
        and Help in the system menu (it calls it without one).

        The library shows a control's tooltip in place of the page's help,
        so on a page where every control has one the page's help would be
        out of reach. Here a control's own ``help`` and its tooltip still
        come first, and the help key pressed again while the tooltip is up
        opens the page's help; the status row says so meanwhile. Without a
        control, and for a control with neither, the page's help opens at
        once."""
        if w is not None:
            if getattr(w, "help", None):
                return super().show_help(w)
            if self.show_tip(w):
                return None
        return super().show_help(_PLAIN)

    def show_tip(self, w):
        """Hold ``w``'s tooltip until the next event. True when there was a
        tooltip and that event was not a help key (which asks for more)."""
        keys = []
        capture, modals = self.key_capture, self.capture_modals

        def watch(app, key):
            # with capture_modals already on (the tour) the chain is asked first
            if modals and capture is not None:
                key = capture(app, key)
            if key is not None:
                keys.append(key)
            return key

        self.key_capture, self.capture_modals, self.tip_up = watch, True, True
        try:
            shown = self.show_tooltip(w)
        finally:
            self.key_capture, self.capture_modals, self.tip_up = capture, modals, False
        return bool(shown) and keys[-1:] not in ([key] for key in HELP_KEYS)

    def languages(self):
        """``[(code, native name)]``: ``i18n.available()`` cut to ``DEMO_LANGS``."""
        return [(code, name) for code, name in i18n.available() if code in DEMO_LANGS]

    def pick_lang(self):
        langs = self.languages()
        idx = self.choose(i18n.t("menu.language.title"), [name for _, name in langs])
        if idx is not None:
            self.set_lang(langs[idx][0])
            self._save_pref("lang", langs[idx][0])

    # ---- pages ---------------------------------------------------------------
    def current_page(self):
        return self.pm.current if self.pm is not None else None

    def page(self, page_id):
        """The page object for a registry id: made on first use, then the
        same object, so its ``state`` outlives navigation. KeyError for an
        unknown id."""
        obj = self._page_objects.get(page_id)
        if obj is None:
            info = self.registry.find(page_id) if self.registry is not None else None
            if info is None:
                raise KeyError(page_id)
            obj = self._page_objects[page_id] = info.make()
        return obj

    def open(self, page_id):
        """``pm.goto`` the page with this id (``"home"`` is the Home page).
        Returns what ``goto`` returns; KeyError for an unknown id."""
        target = self.home if page_id == "home" and self.home is not None else self.page(page_id)
        return self.pm.goto(target)

    def refit(self):
        """Remount the page when the page area crossed its ``min_size``
        (either way). Wired to ``on_resize``; True when it remounted."""
        page = self.current_page()
        fits = getattr(page, "fits", None)
        if fits is None or bool(getattr(page, "guarded", False)) == (not fits(self)):
            return False        # no size guard, or it already shows the right thing
        self.pm.refresh()
        return True

    # ---- time ----------------------------------------------------------------
    def on_tick(self):
        """The page's tick, the frame effects', the tour's and the
        screensaver's. False when neither the page (no ``tick``, or a
        ``tick`` that returned False) nor an effect nor a tour moved
        anything: with ``idle_repaint = "auto"`` the idle pass then composes
        nothing. The screensaver asks for its frames with ``invalidate()``."""
        moved = False
        page = self.current_page()
        tick = getattr(page, "tick", None)
        if tick is not None and not getattr(page, "guarded", False):
            moved = tick(self, self.clock()) is not False
        fx = self.fx
        if fx is not None and fx.tick(self.clock()):
            moved = True
        tour = self.tour
        if tour is not None:
            tour.tick()
            moved = True
        saver = self.saver
        if saver is not None:
            saver.tick()
        return None if moved else False

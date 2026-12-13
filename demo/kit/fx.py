"""
fx.py: the frame-effects host. Effects repaint the finished frame.

The library draws a frame from the desktop up and has no layer above it. The
host adds one: while an effect plays, the host holds a link in
``app.after_draw`` (the last thing a frame runs), and each effect may read
the cells the app has just drawn and write others over them. The app draws
every frame from scratch, so when the effect goes, the next frame is the
plain app again, with nothing to undo.

    from demo.kit import fx

    class Flip(fx.Effect):
        '''The screen upside down for one second.'''

        def start(self, app, now):
            self.t0 = now

        def step(self, app, now):
            return now - self.t0 < 1.0          # False: finished, the host drops it

        def paint(self, app, scr):
            was = fx.Frame.grab(scr)            # a copy of what the app drew
            for y in range(scr.rows):
                scr.cells(0, y, *was.row(scr.rows - 1 - y))

    app.fx.play(Flip())                         # ``app.fx``: set by ``demo.build``

The four pieces
---------------
``Frame``   the cells of a screen, copied: ``cols``, ``rows`` and the four
            flat lists ``ch``, ``fg``, ``bg``, ``at`` (index ``y * cols + x``).
            ``Frame.grab(scr)`` copies, ``put(scr, x, y)`` writes it back,
            ``row(y, x0, x1)`` gives the four slices ``Screen.cells`` takes.
``Tones``   a memo from a cell colour (a theme role, a hex literal, either
            with the shade mark) to ``(r, g, b)`` and to ``#rrggbb`` under
            one palette. ``app.fx.tones()`` is the one for ``app.palette``.
``Effect``  the protocol, below. Subclass it or write a class with the same
            six names.
``FxHost``  ``app.fx``: ``play(effect)``, ``drop(effect)``, ``effects``,
            ``tick(now)`` (called by ``DemoApp.on_tick``).

The effect protocol
-------------------
``layer``      where it paints among the playing effects, lowest first; read
               once, by ``play``. Effects of one layer paint in the order
               they were played.

               ====  ====================================================
               0     reads the clean frame and paints nothing (``WATCH``)
               10    effects (``EFFECT``, the default)
               90    the recorder: sees what the effects painted (``RECORD``)
               100   full-screen overlays: not recorded (``OVERLAY``)
               ====  ====================================================
``animating``  True: the picture changes by itself. While any playing effect
               says so the app ticks every ``FX_TICK`` seconds and composes a
               frame on every tick. False: the effect paints whenever the app
               draws a frame for a reason of its own, and asks for one with
               ``app.invalidate()`` when its own state changed. The host
               reads it on every tick and after every frame, so an effect
               may switch it (on in ``paint`` when it finds something to
               fade, off in ``step`` when the fade is over).
``start(app, now)``  called by ``play``, once, before the first frame.
               ``now`` is ``app.clock()`` everywhere in this module.
``step(app, now)``   called on every app tick, for every playing effect,
               animating or not. Return False (not None) when the effect is
               over: the host drops it. Move the state here, not in ``paint``:
               a frame may be composed twice between two ticks, or not at all.
``paint(app, scr)``  called once per composed frame, after everything the app
               draws (a modal dialog included) and after the effects of lower
               layers. It may

               * read ``scr.ch``, ``scr.fg``, ``scr.bg``, ``scr.at``,
                 ``scr.cols`` and ``scr.rows``: the frame so far;
               * write through the screen's drawing calls only (``cells``,
                 ``blit``, ``put``, ``fill``, ``text``), any cell of the
                 screen, the menu row and the status row included;
               * call ``app.fx.play`` and ``app.fx.drop``: an effect played
                 from a ``paint`` paints in the same frame.

               The caption bar of a playing tour is drawn again after the
               last effect: it stays on top of every layer.

               It may not keep the screen's own lists: take
               ``Frame.grab(scr)`` or a slice. The screen gets new lists when
               it is resized and the next frame overwrites them. It may not
               write into the lists directly, and it must not count on the
               size: the screen may have been resized since the last call
               (``Frame.fits(scr)``). An exception in ``paint`` (or in
               ``step``) drops the effect and the app goes on: the host
               keeps ``(effect, exception)`` in ``app.fx.error``. A host
               with ``strict`` set raises it on (a test does).
``stop(app)``  called by ``drop``, once, when the effect has left the list:
               finished, dropped by its owner, or failed.

3000 cells a frame (100x30) is the size to plan for. Write rows, not cells:
``scr.cells(x, y, chars, fgs, bgs, ats)`` with slices of a ``Frame`` is one
call per row. Measured at 100x30 with every colour mapped through
``tones``: ``Frame.grab`` 0.01 ms, the whole screen by rows 0.3 ms, by
``Frame.put`` 0.2 ms, by ``scr.put`` cell by cell 0.9 ms (the app's own frame
takes about 0.6 ms). Map colours with ``tones.hexes(row)``, one pass over a
memo.

What the host takes and gives back
----------------------------------
* **The hook.** No effect, no hook: ``install`` only makes the object, and an
  app with no effect playing has nothing of the host in ``app.after_draw``.
  The first ``play`` chains one ``hooks.Link`` there; the ``drop`` that
  empties the list cuts it. The link calls the hook that was there before,
  then every ``paint`` in layer order. The screensaver chains the same hook:
  either may start first and either may stop first (see ``hooks.Link``; after
  a cut out of order the slot is what it was one frame later).
* **The tick rate.** While an animating effect plays, ``app.tick_interval``
  is at most ``FX_TICK``. When the last one is gone it is set to what the
  mounted page asks for (its ``tick_interval``, else the app's
  ``base_tick_interval``), which is what ``Saver.stop`` does, and to the
  screensaver's rate while that still shows. A page that lowers
  ``app.tick_interval`` by hand sets it again after an effect ended.
* **Frames.** ``play`` and ``drop`` call ``app.invalidate()``; ``tick``
  returns True while an animating effect is alive, and on the tick that
  ended one, so ``DemoApp.on_tick`` composes. With nothing playing ``tick``
  returns False and a still page stays silent.

While a dialog is open
----------------------
Yes, ``after_draw`` runs while a message box is open. The library composes a
frame in one place, which calls ``after_draw`` after the overlay
(``console_ui/app.py``: "last, over the overlay (a modal included)"), and the
loop of ``App.modal`` runs ``on_tick`` and composes as the main loop does
(``tests/test_demo_fx.py`` holds a message box open and counts). So effects keep
stepping and painting while a message box, a menu or a file dialog is open,
and they paint over it. What does not work there is input: the app's
``key_capture`` and ``mouse_capture`` are not asked while a modal is open
(unless ``app.capture_modals`` is set), so an effect that ends on a key must
also end by itself.

A static app (``app.static``) has a clock that stands at 0.0: an effect that
ends by time never ends there. Pages show the end state in a static run and
play nothing.
"""
from console_ui.screen import resolve_color

from .hooks import Link

__all__ = ["FX_TICK", "WATCH", "EFFECT", "RECORD", "OVERLAY",
           "Frame", "Tones", "Effect", "FxHost", "install", "uninstall", "of"]

#: Seconds between two app ticks while an animating effect plays.
FX_TICK = 0.04
#: The layers; see the module text.
WATCH, EFFECT, RECORD, OVERLAY = 0, 10, 90, 100


class Frame:
    """The cells of a screen, copied: nothing in a ``Frame`` changes when the
    screen does.

    ``cols``, ``rows``            the size
    ``ch``, ``fg``, ``bg``, ``at``  flat lists, cell (x, y) at ``y * cols + x``,
                                  holding what a ``Screen`` holds: a glyph (a
                                  wide one is followed by ``""``), two colours
                                  (roles or hex) and the attribute bits

    A colour is whatever the app drew with, so a frame put back under another
    theme shows in that theme. ``toned`` gives one that does not.
    """

    __slots__ = ("cols", "rows", "ch", "fg", "bg", "at")

    def __init__(self, cols, rows, ch=None, fg=None, bg=None, at=None):
        """A frame of ``cols`` x ``rows`` cells from four lists of that many
        cells (kept, not copied). A list left out is blanks, ``"text"``,
        ``"winBg"`` or 0."""
        self.cols, self.rows = int(cols), int(rows)
        n = self.cols * self.rows
        self.ch = [" "] * n if ch is None else ch
        self.fg = ["text"] * n if fg is None else fg
        self.bg = ["winBg"] * n if bg is None else bg
        self.at = [0] * n if at is None else at

    @classmethod
    def grab(cls, scr):
        """A copy of the cells of ``scr``: a ``Screen``, or anything with
        ``cols``, ``rows`` and the four lists (another ``Frame``)."""
        return cls(scr.cols, scr.rows, list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at))

    def put(self, scr, x=0, y=0):
        """Write the frame to ``scr`` with its top left cell at (x, y), by
        ``Screen.blit``: clipped, and a wide glyph cut by an edge becomes a
        blank."""
        scr.blit(x, y, self.cols, self.rows, self.ch, self.fg, self.bg, self.at)

    def row(self, y, x0=0, x1=None):
        """``(ch, fg, bg, at)`` of row ``y`` from column ``x0`` up to, not
        including, ``x1`` (the end of the row when left out): four new lists
        of the same length, the arguments ``Screen.cells`` takes after x and
        y. A row outside the frame gives four empty lists. A slice may cut a
        wide glyph in half; ``Screen.cells`` writes a blank for the half."""
        cols = self.cols
        if not 0 <= y < self.rows:
            return [], [], [], []
        x1 = cols if x1 is None else max(0, min(cols, x1))
        x0 = max(0, min(x1, x0))
        a, e = y * cols + x0, y * cols + x1
        return self.ch[a:e], self.fg[a:e], self.bg[a:e], self.at[a:e]

    def cell(self, x, y):
        """``(ch, fg, bg, at)`` of one cell."""
        if not (0 <= x < self.cols and 0 <= y < self.rows):
            raise IndexError("cell (%d, %d) outside %dx%d" % (x, y, self.cols, self.rows))
        i = y * self.cols + x
        return self.ch[i], self.fg[i], self.bg[i], self.at[i]

    def fits(self, scr):
        """Is ``scr`` (a screen or a frame) the size of this frame?"""
        return self.cols == scr.cols and self.rows == scr.rows

    def same(self, other):
        """Do ``other`` (a screen or a frame) and this frame hold the same
        cells, size included?"""
        return (self.fits(other) and self.ch == other.ch and self.fg == other.fg
                and self.bg == other.bg and self.at == other.at)

    def toned(self, tones):
        """A new frame with every colour as ``#rrggbb`` under ``tones``: it
        shows the same in any theme."""
        return Frame(self.cols, self.rows, list(self.ch), tones.hexes(self.fg),
                     tones.hexes(self.bg), list(self.at))

    def __eq__(self, other):
        if not isinstance(other, Frame):
            return NotImplemented
        return self.same(other)

    __hash__ = None

    def __repr__(self):
        return "<Frame %dx%d>" % (self.cols, self.rows)


class _Memo(dict):
    """colour -> what ``make(colour)`` gave; called or indexed."""

    __slots__ = ("make",)

    def __init__(self, make):
        super().__init__()
        self.make = make

    def __missing__(self, color):
        if len(self) > Tones.LIMIT:
            self.clear()
        got = self[color] = self.make(color)
        return got

    def __call__(self, color):
        return self[color]


class Tones:
    """What the colours of cells are under one palette, remembered.

    ``rgb``  colour -> ``(r, g, b)``: ``tones.rgb(c)`` or ``tones.rgb[c]``
    ``hex``  colour -> ``"#rrggbb"``: ``tones.hex(c)`` or ``tones.hex[c]``

    A colour is what a cell holds: a theme role, a hex literal, either with
    the shade mark ``~``; anything else is black, as on screen
    (``console_ui.screen.resolve_color``). ``rgbs`` and ``hexes`` map a whole
    row or frame. The memo belongs to the palette it was made for, as that
    palette was then: ask ``fits(palette)`` before using one that was kept
    (a theme change makes a new palette, Theme morph edits one in place), or
    take ``app.fx.tones()``, which does.
    """

    #: Colours remembered before the memo starts again (a picture's pixels).
    LIMIT = 20000

    def __init__(self, palette):
        self.palette = palette
        self.snap = dict(palette) if isinstance(palette, dict) else palette
        self.rgb = _Memo(self._rgb)
        self.hex = _Memo(self._hex)

    def _rgb(self, color):
        return resolve_color(self.palette, color)

    def _hex(self, color):
        return "#%02x%02x%02x" % self.rgb[color]

    def rgbs(self, colors):
        """``[(r, g, b), ...]`` for a sequence of colours."""
        return list(map(self.rgb.__getitem__, colors))

    def hexes(self, colors):
        """``["#rrggbb", ...]`` for a sequence of colours."""
        return list(map(self.hex.__getitem__, colors))

    def fits(self, palette):
        """Is the memo still true for ``palette``: the same object, holding
        what it held when the memo was made?"""
        return palette is self.palette and palette == self.snap


class Effect:
    """Base class and protocol of a frame effect; see the module text."""

    #: Where it paints among the playing effects (lowest first).
    layer = EFFECT
    #: True: the app ticks fast and composes every tick while this plays.
    animating = True

    def start(self, app, now):
        """Called by ``FxHost.play``, before the first frame."""

    def step(self, app, now):
        """One app tick. Return False when the effect is over."""
        return True

    def paint(self, app, scr):
        """Read the frame in ``scr`` and write over it."""

    def stop(self, app):
        """Called once when the effect has left the host."""


class FxHost:
    """The effects of one app (``app.fx``); see the module text.

    ``effects``    the playing effects, in the order they paint (a tuple)
    ``animating``  True while one of them says it is animating
    ``error``      ``(effect, exception)`` of the last effect whose ``paint``
                   or ``step`` raised, else None
    """

    #: True: an exception in an effect's ``paint`` or ``step`` is raised on
    #: after the effect was dropped. False (the demo): a faulty effect goes
    #: and the demo goes on, as the tape does with its own faults.
    strict = False

    def __init__(self, app):
        self.app = app
        self.error = None
        self._effects = []
        self._link = None                   # the link in app.after_draw, while playing
        self._lowered = False               # the tick rate is the host's
        self._tones = None

    # ---- what plays ----------------------------------------------------------
    @property
    def effects(self):
        return tuple(self._effects)

    @property
    def animating(self):
        for e in self._effects:
            if e.animating:
                return True
        return False

    def playing(self, effect):
        """Is this effect object in the list?"""
        for e in self._effects:
            if e is effect:
                return True
        return False

    def play(self, effect):
        """Start ``effect`` and return it: it joins the list at its
        ``layer``, ``start(app, now)`` runs, and it paints from the next
        frame on (from this frame when called inside a ``paint``). An effect
        that already plays is left as it is."""
        if self.playing(effect):
            return effect
        app = self.app
        effects = self._effects
        layer = effect.layer
        i = len(effects)
        while i > 0 and effects[i - 1].layer > layer:
            i -= 1
        effects.insert(i, effect)
        if self._link is None:
            self._link = Link(app, "after_draw", self._after, False)
        try:
            effect.start(app, app.clock())
        except Exception:
            self._take(effect)
            self._settle()
            raise
        self._settle()
        return effect

    def drop(self, effect):
        """Take ``effect`` out and call its ``stop(app)``. True when it was
        playing. The next frame is drawn without it; when it was the last
        one the hook is cut and the tick rate given back."""
        if not self._take(effect):
            return False
        try:
            effect.stop(self.app)
        finally:
            self._settle()
        return True

    def clear(self):
        """Drop every effect, the top layer first."""
        for effect in reversed(self.effects):
            self.drop(effect)

    def _take(self, effect):
        effects = self._effects
        for i, e in enumerate(effects):
            if e is effect:
                del effects[i]
                return True
        return False

    def _settle(self):
        """After the list changed: the hook, the tick rate, a frame."""
        if not self._effects and self._link is not None:
            self._link.cut()
            self._link = None
        self._pace()
        self.app.invalidate()

    # ---- time ----------------------------------------------------------------
    def tick(self, now):
        """One app tick: ``step(app, now)`` of every playing effect; one
        that returns False is dropped. True when a frame is wanted: an
        animating effect is alive, or one ended on this tick."""
        if not self._effects:
            return False
        app = self.app
        ended = False
        for effect in tuple(self._effects):
            if not self.playing(effect):
                continue
            try:
                over = effect.step(app, now) is False
            except Exception as e:  # noqa: BLE001 (an effect never ends the demo)
                self._fault(effect, e)
                ended = True
                continue
            if over:
                self.drop(effect)
                ended = True
        self._pace()
        return ended or self.animating

    def rest_tick(self):
        """The tick rate of the app when no effect animates: what the mounted
        page asks for, or the screensaver's while it shows."""
        app = self.app
        page = app.current_page() if hasattr(app, "current_page") else None
        own = getattr(page, "tick_interval", None)
        base = getattr(app, "base_tick_interval", None)
        if own is not None and not getattr(page, "guarded", False):
            rate = own
        elif base is not None:
            rate = base
        else:
            rate = app.tick_interval
        saver = getattr(app, "saver", None)
        if saver is not None and getattr(saver, "showing", False):
            from .. import saver as saver_module        # on use: it imports the kit
            rate = min(rate, saver_module.TICK)
        return rate

    def _pace(self):
        app = self.app
        if self.animating:
            self._lowered = True
            if app.tick_interval > FX_TICK:
                app.tick_interval = FX_TICK
        elif self._lowered:
            self._lowered = False
            app.tick_interval = self.rest_tick()

    # ---- drawing -------------------------------------------------------------
    def tones(self):
        """The ``Tones`` of ``app.palette``, made again when the palette
        changed. Shared by every effect: take it in each ``paint``, do not
        keep it."""
        palette = self.app.palette
        tones = self._tones
        if tones is None or not tones.fits(palette):
            tones = self._tones = Tones(palette)
        return tones

    def _after(self, app, scr, prev):
        """The link in ``app.after_draw``: what was there, then the effects."""
        if prev is not None:
            prev(app, scr)
        self.paint(scr)

    def paint(self, scr):
        """Every effect's ``paint(app, scr)``, in layer order. An effect
        played by one of them paints in the same pass."""
        app = self.app
        effects = self._effects
        seen, held = set(), []              # held: an id stays one effect's
        while True:
            for effect in effects:
                if id(effect) not in seen:
                    break
            else:
                break
            seen.add(id(effect))
            held.append(effect)
            try:
                effect.paint(app, scr)
            except Exception as e:  # noqa: BLE001 (an effect never ends the demo)
                self._fault(effect, e)
        if held:
            self._on_top(scr)
        self._pace()

    def _fault(self, effect, error):
        """An effect raised: drop it, keep the fault in ``error``, and raise
        it on only when the host is ``strict``."""
        self.error = (effect, error)
        try:
            self.drop(effect)
        except Exception:  # noqa: BLE001 (its stop failed too: it is gone all the same)
            pass
        if self.strict:
            raise error

    def _on_top(self, scr):
        """What stays above every effect: the caption bar of a tour that
        plays (``demo/tour.py``). The tour draws it from its own link in
        ``after_draw``, which may sit under this one (the tour started
        first), so it is drawn again here."""
        app = self.app
        tour = getattr(app, "tour", None)
        if tour is not None and getattr(tour, "alive", False):
            tour.draw(app, scr)


# --------------------------------------------------------------------------- #
def install(app):
    """Give ``app`` its ``FxHost`` (``app.fx``). Called by ``demo.build``;
    calling it again keeps the one the app has. It takes no hook: that
    happens when the first effect plays."""
    host = getattr(app, "fx", None)
    if host is None:
        host = app.fx = FxHost(app)
    return host


def uninstall(app):
    """Drop every effect of ``app`` and take its host away."""
    host = getattr(app, "fx", None)
    if host is not None:
        host.clear()
        app.fx = None


def of(app):
    """The ``FxHost`` of ``app``, or None."""
    return getattr(app, "fx", None)

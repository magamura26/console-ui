"""
saver.py: the demo's screensaver.

After ``DemoApp.idle_seconds`` (60) without a key or a mouse event the whole
screen shows a ``Shader`` scene with the time in block letters drifting
across it. The scene changes every ``EFFECT_SECONDS``, going through the
effects registered in ``demo.kit.shader.EFFECTS`` (the kit's plasma and
starfield, the lab's fire). Any key or mouse event brings the demo back
exactly as it was; that event is swallowed, so it does not also press a
button (Ctrl+Q and Ctrl+C wake it and still quit).

    app.idle_seconds = 300      # five minutes
    app.idle_seconds = None     # never (the command line: --no-saver)

It never starts

* in a static app (first-frame snapshots, ``--check``, the tests' frames),
* while the tour plays or records,
* while a dialog, a menu or the F1 tooltip is open,
* in an app shown inside another (an ``AppView``: the demo inside itself,
  the thumbnails on Home), so a nested demo never covers its own view.

Time is ``app.clock()``. The clock in the letters is the local time for a
live app and the kit's fixed time otherwise (``demo.kit.sim.clock_hms``).

How it sits in the app
----------------------
``install(app)`` (called by ``demo.build``) makes one ``Saver`` and leaves
it in ``app.saver``. It takes one hook for good: a link in
``app.mouse_capture`` that notes activity and passes every event on.
``DemoApp.on_tick`` calls ``tick()`` and the demo's key capture
(``Nav.capture``) calls ``key()`` before anything else sees the key.

While it shows it takes three more and gives each back when it stops: a
link at the head of ``app.mouse_capture`` (so the wake-up click reaches no
page), ``app.before_draw`` (pictures the terminal draws itself would lie
over the scene, so they are turned off for the frame) and
``app.after_draw`` (the scene, over everything). The app's tick rate is
lowered to ``TICK`` for the animation and set back to what the mounted page
asks for. ``uninstall()`` stops it and takes the first link out again.

A link that is not the head of its chain when its time is up (a page put
its own in front) cannot be cut out; it then passes everything on and
leaves as soon as it is the head.
"""
from console_ui import BOLD, i18n
from console_ui.screen import display_width

from .kit import sim
from .kit.appview import ViewTransport
from .kit.bigtext import ROWS as BIG_ROWS
from .kit.bigtext import BigText
from .kit.color import hex_of, mix, to_rgb
from .kit.hooks import Link
from .kit.shader import EFFECTS, Shader

__all__ = ["Saver", "IDLE_SECONDS", "EFFECT_SECONDS", "TICK", "install", "uninstall", "of"]

#: Seconds without input before the saver starts (``DemoApp.idle_seconds``).
IDLE_SECONDS = 60.0
#: Seconds one scene stays up.
EFFECT_SECONDS = 20.0
#: Seconds between two frames of the saver.
TICK = 0.1
#: A gap this long between two ticks means the loop stood still (the app
#: was suspended, the machine slept): that is not idleness of the viewer.
STALL = 5.0
#: Seconds the banner takes from one side to the other and back.
DRIFT_X, DRIFT_Y = 47.0, 29.0
#: How far the cells under the banner are darkened (0..1).
SHADE = 0.6

_QUIT = ("CTRL_Q", "CTRL_C")
_BLACK = (0, 0, 0)


def _wave(t, period):
    """0..1..0 over ``period`` seconds, in straight lines."""
    f = (t / period) % 1.0
    return 2.0 * f if f < 0.5 else 2.0 - 2.0 * f


class Saver:
    """The screensaver of one app; see the module text.

    ``showing``  True while the scene covers the screen
    ``last``     ``app.clock()`` of the last key or mouse event
    ``started``  ``app.clock()`` when the scene came up
    ``watch``    the saver's standing link in ``app.mouse_capture`` (None
                 before ``install`` and after ``uninstall``)
    """

    def __init__(self, app):
        self.app = app
        self.showing = False
        self.last = app.clock()
        self.started = 0.0
        self._ticked = self.last
        self.watch = None                  # the standing mouse link
        self._links = []                    # the links taken while showing
        self._release = None                # swallows the wake-up press's release
        self._shader = Shader(0, 0, 1, 1, "plasma", clock=self.elapsed, static=False)
        self._effects = {}
        self._name = None
        self._big = BigText(0, 0, "", colors=("#ffffff",))
        self._shades = (None, {})           # (palette, colour -> darkened hex)

    # ---- install ------------------------------------------------------------
    def install(self):
        if self.watch is None:
            self.watch = Link(self.app, "mouse_capture", self._seen, True)
        return self

    def uninstall(self):
        """Stop, and take the standing mouse link out of the chain."""
        self.stop()
        self._drop_release()
        if self.watch is not None:
            self.watch.cut()
            self.watch = None

    def _seen(self, app, ev, prev):
        """The standing mouse link: note the activity, pass the event on."""
        self.touch()
        return prev(app, ev) if prev is not None else ev

    # ---- when ---------------------------------------------------------------
    def seconds(self):
        """The idle time that starts the saver, or None for never."""
        secs = getattr(self.app, "idle_seconds", None)
        return None if secs is None or secs <= 0 else float(secs)

    def allowed(self):
        """May the saver show now? See the list in the module text."""
        app = self.app
        return (self.seconds() is not None
                and not getattr(app, "static", False)
                and not getattr(app, "recording", False)
                and getattr(app, "tour", None) is None
                and app.overlay is None
                and not getattr(app, "tip_up", False)
                and not isinstance(app.transport, ViewTransport))

    def touch(self):
        """A key or mouse event arrived: the idle time starts again."""
        self.last = self.app.clock()

    def tick(self):
        """One app tick: start when the viewer has been idle long enough,
        stop when the saver may no longer show, else ask for the next
        frame."""
        now = self.app.clock()
        stalled = now - self._ticked > STALL or now < self._ticked
        self._ticked = now
        if not self.allowed():
            self.last = now
            if self.showing:
                self.stop()
            return
        if self.showing:
            self.app.invalidate()
            return
        if stalled or now < self.last:
            self.last = now
        elif now - self.last >= self.seconds():
            self.start()

    def elapsed(self):
        """Seconds the scene has been up (the shader's clock)."""
        return max(0.0, self.app.clock() - self.started)

    # ---- start and stop -----------------------------------------------------
    def start(self):
        if self.showing:
            return
        app = self.app
        self.showing = True
        self.started = app.clock()
        self._links = [Link(app, "mouse_capture", self._wake_mouse, True),
                       Link(app, "before_draw", self._before, False),
                       Link(app, "after_draw", self._after, False)]
        if app.tick_interval > TICK:
            app.tick_interval = TICK
        app.invalidate()

    def stop(self):
        """Give back what ``start`` took. Safe to call when not showing."""
        if not self.showing:
            return
        app = self.app
        self.showing = False
        for link in self._links:
            link.cut()
        self._links = []
        self.last = app.clock()
        # The tick rate the mounted page asks for (what DemoPage set).
        page = app.current_page() if hasattr(app, "current_page") else None
        own = getattr(page, "tick_interval", None)
        base = getattr(app, "base_tick_interval", None)
        if own is not None and not getattr(page, "guarded", False):
            app.tick_interval = own
        elif base is not None:
            app.tick_interval = base
        app.invalidate()

    # ---- input --------------------------------------------------------------
    def key(self, key):
        """A key arrived. True when the saver was showing: it stops and the
        key is spent (the caller passes Ctrl+Q and Ctrl+C on)."""
        self.touch()
        if not self.showing:
            return False
        self.stop()
        return True

    def _wake_mouse(self, app, ev, prev):
        """The mouse link while showing: any event wakes, none goes on. The
        drag and the release that follow a wake-up press are spent too."""
        self.touch()
        kind = ev[0] if isinstance(ev, tuple) and ev else None
        self.stop()
        if kind == "MOUSE_DOWN":
            self._spend_release()
        return None

    def _spend_release(self):
        """A link that swallows what belongs to the wake-up press (drags,
        then the release) and leaves at the first event that does not."""
        self._drop_release()

        def after(app, ev, prev):
            kind = ev[0] if isinstance(ev, tuple) and ev else None
            if kind == "MOUSE_DRAG":
                return None
            link.cut()
            if self._release is link:
                self._release = None
            if kind == "MOUSE_UP":
                return None
            return prev(app, ev) if prev is not None else ev

        link = self._release = Link(self.app, "mouse_capture", after, True)

    def _drop_release(self):
        if self._release is not None:
            self._release.cut()
            self._release = None

    # ---- drawing ------------------------------------------------------------
    def effect_names(self):
        """The scenes, in the order they are shown."""
        return sorted(EFFECTS)

    def effect_name(self, t=None):
        names = self.effect_names()
        t = self.elapsed() if t is None else t
        return names[int(t // EFFECT_SECONDS) % len(names)] if names else None

    def text(self):
        """What the block letters say: the time, ``HH:MM``."""
        h, m, _s = sim.clock_hms(self.app)
        return "%02d:%02d" % (h, m)

    def _before(self, app, scr, prev):
        if prev is not None:
            prev(app, scr)
        # A picture drawn by the terminal (kitty, sixel) lies over every
        # cell under it: none this frame, the scene covers the screen.
        scr.graphics_enabled = False

    def _dim(self, scr, palette, x, y, w, h):
        """Darken the cells of a rectangle, so letters read on any scene."""
        if self._shades[0] is not palette:
            self._shades = (palette, {})
        known = self._shades[1]
        cols, rows = scr.cols, scr.rows
        ch, fg, bg, put = scr.ch, scr.fg, scr.bg, scr.put

        def shade_of(c):
            got = known.get(c)
            if got is None:
                if len(known) > 4096:
                    known.clear()
                got = known[c] = hex_of(mix(to_rgb(palette, c), _BLACK, SHADE))
            return got

        xa, xb = max(0, x), min(cols, x + w)
        for yy in range(max(0, y), min(rows, y + h)):
            base = yy * cols
            glyphs = ch[base + xa:base + xb]
            if glyphs and all(len(g) == 1 and display_width(g) == 1 for g in set(glyphs)):
                # one narrow glyph per cell: the row in one write
                scr.cells(xa, yy, glyphs, list(map(shade_of, fg[base + xa:base + xb])),
                          list(map(shade_of, bg[base + xa:base + xb])))
                continue
            for xx in range(xa, xb):
                i = base + xx
                pair = []
                for c in (fg[i], bg[i]):
                    dark = known.get(c)
                    if dark is None:
                        if len(known) > 4096:
                            known.clear()
                        dark = known[c] = hex_of(mix(to_rgb(palette, c), _BLACK, SHADE))
                    pair.append(dark)
                put(xx, yy, ch[i], pair[0], pair[1])

    def _after(self, app, scr, prev):
        if prev is not None:
            prev(app, scr)
        self.draw(scr, app.palette)

    def draw(self, scr, palette):
        """The scene over the whole screen, then the banner."""
        app = self.app
        cols, rows = scr.cols, scr.rows
        if cols < 1 or rows < 1:
            return
        t = self.elapsed()
        name = self.effect_name(t)
        sh = self._shader
        if name != self._name and name is not None:
            self._name = name
            effect = self._effects.get(name)
            if effect is None:
                effect = self._effects[name] = EFFECTS[name]()
            sh.set_effect(effect)
        sh.x, sh.y, sh.w, sh.h = 0, 0, cols, rows
        sh.draw(scr, palette, app, False)
        text = self.text()
        hint = i18n.t("demo.shell.saver.hint")
        big = self._big
        if big.text != text:
            big.set_text(text)
        tw = big.text_width()
        if cols >= tw + 6 and rows >= BIG_ROWS + 4:
            bw = max(tw, min(display_width(hint), cols - 6)) + 4
            bh = BIG_ROWS + 3
            bx = int(round(_wave(t, DRIFT_X) * (cols - bw)))
            by = int(round(_wave(t, DRIFT_Y) * (rows - bh)))
            self._dim(scr, palette, bx, by, bw, bh)
            big.x, big.y = bx + (bw - tw) // 2, by + 1
            big.draw(scr, palette, app, False)
            # under the letters, on the darkened ground
            line = scr.fit(hint, bw - 2, ellipsis=True)
            lx = bx + (bw - display_width(line)) // 2
            for n, c in enumerate(line):
                i = (by + BIG_ROWS + 1) * cols + lx + n
                if 0 <= i < len(scr.bg):
                    scr.put(lx + n, by + BIG_ROWS + 1, c, "#d0d0d0", scr.bg[i], 0)
            return
        # too small for block letters: the time as plain text, in the middle
        line = scr.fit(text, cols, ellipsis=True)
        lx, ly = max(0, (cols - display_width(line)) // 2), rows // 2
        self._dim(scr, palette, lx - 1, ly, display_width(line) + 2, 1)
        for n, c in enumerate(line):
            i = ly * cols + lx + n
            if 0 <= i < len(scr.bg):
                scr.put(lx + n, ly, c, "#ffffff", scr.bg[i], BOLD)


# --------------------------------------------------------------------------- #
def install(app):
    """Give ``app`` its ``Saver`` (``app.saver``). Called by ``demo.build``;
    calling it again keeps the one the app has."""
    saver = getattr(app, "saver", None)
    if saver is None:
        saver = app.saver = Saver(app)
    return saver.install()


def uninstall(app):
    """Stop the saver of ``app`` and release its hooks."""
    saver = getattr(app, "saver", None)
    if saver is not None:
        saver.uninstall()
        app.saver = None


def of(app):
    """The ``Saver`` of ``app``, or None."""
    return getattr(app, "saver", None)

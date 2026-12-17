"""
widgets_overlay.py: a busy overlay.

``LoadingOverlay``  a dimmed layer over a widget (or the page) holding a
                    spinner, a message and an optional progress bar. While
                    it is shown it takes the keys and the mouse of what it
                    covers; Esc runs ``on_cancel`` when there is one.
``App.loading``     the usual way in (``app.loading(widget=None, text=...)``)::

    with app.loading(table, "Loading rows") as busy:
        for i, chunk in enumerate(chunks):
            busy.update(progress=i / len(chunks))

    # from a worker thread: every call goes through App.post
    h = app.loading(text="Syncing", on_cancel=stop)
    threading.Thread(target=work, args=(h,)).start()    # h.update / h.close

How it works
------------
* The overlay is a widget added last to ``app.widgets``: the hit-test sees
  it first, so a click or the wheel over the covered rect lands on it and
  is dropped. It follows the covered widget's rect (or ``app.page_rect()``)
  at every frame.
* Keys: ``App._dispatch`` asks ``App._blockers`` before anything else. The
  top overlay swallows a key when it covers the page, or the focused widget
  is the covered widget or inside it; ``Esc`` runs the ``overlay.cancel``
  action. ``quit_key`` always goes through.
* The spinner turns on an ``App.set_interval`` timer, never the idle tick:
  with ``tick_interval = None`` the loop wakes only for its frames while
  the overlay is shown, and for nothing after ``close()``.
"""
from . import i18n as _i18n
from .actions import widget_action
from .screen import BOLD, display_width
from .widgets import Widget, register

__all__ = ["LoadingOverlay", "LoadingHandle"]

_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_EIGHTHS = " ▏▎▍▌▋▊▉"
_UNSET = object()


def _within(w, target):
    """Is ``w`` the widget ``target`` or one of its descendants?"""
    if w is None:
        return False
    if w is target:
        return True
    kids = getattr(target, "children", None)
    if callable(kids):
        try:
            for c in kids():
                if _within(w, c):
                    return True
        except Exception:  # noqa: BLE001 - a container mid-rebuild
            return False
    return False


@register
class LoadingOverlay(Widget):
    """Dimmed layer with a spinner, a message and an optional progress bar.

    ``text`` is the message (empty: the translated "Loading…"), ``progress``
    a fraction 0..1 or None (just the spinner), ``on_cancel(app)`` is called
    on Esc (None: Esc is swallowed and a hint is not shown). Standing alone
    it covers its own rect; ``App.loading`` attaches it to a widget or the
    page and keeps the rect in step with it."""
    kind = "loading"
    PART = "loading"
    stretch = "both"
    min_wh = (1, 1)

    PROPS = Widget.PROPS + (
        ("text", "str", "", "Message; empty for the translated default."),
        ("progress", "str", None, "Fraction 0..1, or None for a spinner only."),
        ("on_cancel", "callable", None, "on_cancel(app) on Esc; None: not cancellable."),
    )

    #: Seconds between two spinner frames.
    FRAME_SECS = 0.08

    def __init__(self, x=0, y=0, w=40, h=8, text="", progress=None, on_cancel=None):
        super().__init__(x, y, w, h, focusable=False)
        self.text, self.progress, self.on_cancel = text, progress, on_cancel
        self.frame = 0
        self.steps = 0              # spinner frames shown so far
        self.target = None          # the covered widget, None = the page
        self.attached = False       # True while App.loading manages it
        self._timer = None
        self._app = None

    # ---- geometry ------------------------------------------------------------
    def _follow(self, app):
        """Take the covered rect (the target's, else the page's)."""
        if not self.attached:
            return
        t = self.target
        if t is not None:
            x, y, w, h = t.x, t.y, t.w, t.h
        else:
            x, y, w, h = app.page_rect()
        if (x, y, w, h) != (self.x, self.y, self.w, self.h):
            self.x, self.y, self.w, self.h = x, y, w, h

    def blocks(self, app):
        """Does this overlay take keys now: it covers the page, or the focus
        is on the covered widget (or inside it)."""
        if self.target is None:
            return True
        return _within(app.focused(), self.target)

    # ---- actions -------------------------------------------------------------
    @widget_action("overlay.cancel", keys=("ESCAPE",), label="@act.overlay.cancel",
                   enabled=lambda w, app: w.on_cancel is not None)
    def act_cancel(self, app):
        cb = self.on_cancel
        if cb is not None:
            cb(app)

    def on_key(self, key, app):
        self.run_key_action(key, app)
        return True                 # everything else is dropped too

    def on_wheel(self, d, app):
        return True

    # ---- drawing -------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self._follow(app)
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        for j in range(h):
            scr._shade_span(x, x + w, y + j)
        text = self.text or _i18n.t("loading.text")
        p = self.progress
        hint = None
        if self.on_cancel is not None:
            hint = _i18n.t("loading.cancel")
        tw = display_width(text) + 2
        bw = min(w, max(24, tw + 4, (display_width(hint) + 4) if hint else 0))
        rows = 1 + (1 if p is not None else 0) + (1 if hint else 0)
        bh = rows + 2
        if bh > h:
            bh = h
        bg, accent = self._part(t, "bg"), self._part(t, "accent")
        if bw < 4 or bh < 3:
            glyph = _FRAMES[self.frame % len(_FRAMES)]
            scr.put(x, y, glyph, accent, bg, BOLD)
            return
        bx, by = x + (w - bw) // 2, y + (h - bh) // 2
        scr.box(bx, by, bw, bh, self._part(t, "border"), bg)
        iw = bw - 4
        ry = by + 1
        dim = self._part(t, "dim")
        scr.put(bx + 2, ry, _FRAMES[self.frame % len(_FRAMES)], accent, bg, BOLD)
        scr.text(bx + 4, ry, _fit(text, iw - 2), self._part(t, "fg"), bg)
        ry += 1
        if p is not None and ry < by + bh - 1:
            frac = max(0.0, min(1.0, float(p)))
            label = " %3d%%" % round(frac * 100)
            n = max(1, iw - len(label))
            eighths = int(round(frac * n * 8))
            full, part = divmod(eighths, 8)
            bar = "█" * full + (_EIGHTHS[part] if part and full < n else "")
            bar += "░" * (n - len(bar))
            scr.text(bx + 2, ry, bar, accent, bg)
            scr.text(bx + 2 + n, ry, label, dim, bg)
            ry += 1
        if hint and ry < by + bh - 1:
            scr.text(bx + 2, ry, _fit(hint, iw), dim, bg)

    # ---- life cycle (loop thread) -------------------------------------------
    def _show(self, app):
        self._app = app
        self.attached = True
        self._follow(app)
        app.add(self)
        blk = list(app._blockers)
        blk.append(self)
        app._blockers = blk
        self._timer = app.set_interval(self.FRAME_SECS, self._step)
        app.invalidate()

    def _step(self):
        self.steps += 1
        self.frame = self.steps % len(_FRAMES)
        if self._app is not None:
            self._app.invalidate()

    def _hide(self):
        app = self._app
        if app is None:
            return
        self._app = None
        t, self._timer = self._timer, None
        if t is not None:
            t.cancel()
        self.attached = False
        for lst in (app.widgets, app.focus_list):
            if self in lst:
                lst.remove(self)
        app._blockers = [b for b in app._blockers if b is not self]
        app.invalidate()


def _fit(s, n):
    """``s`` cut to ``n`` display columns (with an ellipsis)."""
    if n <= 0:
        return ""
    if display_width(s) <= n:
        return s
    out, wd = "", 0
    for ch in s:
        cw = display_width(ch)
        if wd + cw > n - 1:
            break
        out += ch
        wd += cw
    return out + "…"


class LoadingHandle:
    """What ``App.loading`` returns: ``update(text=, progress=)``,
    ``close()``, a context manager. Every method is safe from any thread
    (off the loop's thread the work goes through ``App.post``)."""

    def __init__(self, app, overlay):
        self.app, self.overlay = app, overlay
        self.closed = False

    def _run(self, fn):
        if self.app._off_loop():
            self.app.post(fn)
        else:
            fn()

    def update(self, text=_UNSET, progress=_UNSET):
        """Change the message and / or the progress (a fraction 0..1, or
        None for a spinner only)."""
        ov = self.overlay

        def go():
            if text is not _UNSET:
                ov.text = str(text)
            if progress is not _UNSET:
                ov.progress = progress
            self.app.invalidate()
        self._run(go)

    def close(self):
        """Remove the overlay; its spinner timer stops. Idempotent."""
        if self.closed:
            return
        self.closed = True
        self._run(self.overlay._hide)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def loading(app, widget=None, text="", progress=None, on_cancel=None):
    """``App.loading``: show a ``LoadingOverlay`` over ``widget`` (the page
    when None) and return its ``LoadingHandle``."""
    ov = LoadingOverlay(0, 0, 1, 1, text=text, progress=progress, on_cancel=on_cancel)
    ov.target = widget
    h = LoadingHandle(app, ov)
    h._run(lambda: None if h.closed else ov._show(app))
    return h

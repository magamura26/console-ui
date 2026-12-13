"""
widgets.py: the small widgets and helpers more than one page uses.

    from demo.kit.widgets import Backdrop, Line, Para, Framed, focus, WheelGrid

``Backdrop``     one plain background under a whole page
``Line``         one row of styled text that follows its width
``Para``         word-wrapped text that fills its rect
``Framed``       a ``Panel`` with a body laid out inside its frame
``keep_indent``  a line of code whose indentation survives wrapping
``focus``        move the app's focus onto a widget
``wheel_to``     route a wheel turn to the focused widget, else a fallback
``WheelGrid``    a page-root ``Grid`` that routes the wheel that way
``WheelFlex``    a page-root ``Flex`` that does the same

Why the wheel helpers exist: the app's wheel event has no position and
goes to a top-level widget, and a layout hands it on to a direct child
only. A page whose scrolling widget sits deeper uses one of the two root
classes; ``wheel_fallback`` names the widget that gets the wheel when the
focused one does not take it.

Why ``focus`` exists: the library has no public "focus this widget". The
focus ring is public through ``app.focused()``, ``app.move_focus(d)`` and
``app.focus_idx``; ``focus`` steps through it until the widget has it.
"""
from console_ui import markup
from console_ui.screen import display_width
from console_ui.widgets import TextInput, Widget, paint, place
from console_ui.widgets_layout import Flex, Grid

__all__ = ["Backdrop", "Line", "Para", "Framed", "keep_indent", "focus", "wheel_to", "fitted",
           "WheelGrid", "WheelFlex"]

#: The most steps ``focus`` takes through the ring before it gives up.
RING_STEPS = 512


# --------------------------------------------------------------------------- #
# focus and wheel
# --------------------------------------------------------------------------- #
def focus(app, widget):
    """Move the app's focus onto ``widget``. False (and the focus where it
    was) when the focus ring does not hold it: a widget no layout has
    placed yet, one on a hidden tab, a disabled one."""
    if widget is None:
        return False
    start = app.focus_idx
    for _ in range(RING_STEPS):
        if app.focused() is widget:
            return True
        app.move_focus(1)
        if app.focus_idx == start:
            break                       # once around
    app.focus_idx = start
    return False


def _inside(widget, target, depth=0):
    if widget is target:
        return True
    hook = getattr(type(widget), "children", None)      # through the class, as the app does
    if hook is None or depth > 24:
        return False
    return any(_inside(c, target, depth + 1) for c in (hook(widget) or ()))


def wheel_to(root, app, fallback, d):
    """A wheel turn over ``root``: to the focused widget when it lies
    inside ``root`` and is not a text field, else to ``fallback``: a
    widget, None, or a function without arguments returning one of the two
    (for a page whose scrolling widget changes)."""
    f = app.focused()
    if f is not None and f is not root and not isinstance(f, TextInput) \
            and _inside(root, f) and f.on_wheel(d, app):
        return True
    if fallback is not None and not isinstance(fallback, Widget):
        fallback = fallback()
    if fallback is not None:
        return bool(fallback.on_wheel(d, app))
    return False


class WheelGrid(Grid):
    """A ``Grid`` for the root of a page: a wheel turn goes to the focused
    widget, wherever in the page it is, else to ``wheel_fallback``."""

    wheel_fallback = None

    def on_wheel(self, d, app):
        return wheel_to(self, app, self.wheel_fallback, d)


class WheelFlex(Flex):
    """A ``Flex`` for the root of a page: a wheel turn goes to the focused
    widget, wherever in the page it is, else to ``wheel_fallback``, else
    to a direct child as a plain ``Flex`` does."""

    wheel_fallback = None

    def on_wheel(self, d, app):
        if wheel_to(self, app, self.wheel_fallback, d):
            return True
        return super().on_wheel(d, app)


# --------------------------------------------------------------------------- #
# text
# --------------------------------------------------------------------------- #
def keep_indent(line):
    """``line`` with its leading spaces made non-breaking, so a wrapping
    ``TextView`` keeps the indentation of code."""
    body = line.lstrip(" ")
    return " " * (len(line) - len(body)) + body


class Backdrop(Widget):
    """One plain background under the whole page, in place of the desktop
    pattern."""

    kind = "backdrop"

    def __init__(self, bg="winBg"):
        super().__init__(0, 0, 1, 1, focusable=False)
        self.bg = bg

    def draw(self, scr, t, app, focused):
        self.x, self.y, self.w, self.h = app.page_rect()
        if self.w > 0 and self.h > 0:
            scr.fill(self.x, self.y, self.w, self.h, " ", "text", self.bg, 0)


#: What separates the items of a key hint ("Enter open  Esc back", "a · b").
ITEM_SEPARATORS = ("  ", " · ")


def fitted(spans, width):
    """``(spans, ellipsis)``: the part of ``spans`` to show in ``width``
    columns, and whether a ``…`` belongs after it.

    * Everything fits: all of it, no ellipsis.
    * A list of items (key hints: items apart by two blanks or by `` · ``):
      as many whole items as fit, no ellipsis. A hint line names the keys
      worth a row; the ones that drop off are in the page's F1 help.
    * Prose: whole words and the ellipsis.
    * One word wider than the row: cut inside it, with the ellipsis."""
    if markup.width(spans) <= width:
        return spans, False
    text = markup.plain(spans)
    best = 0
    for sep in ITEM_SEPARATORS:
        at = text.find(sep)
        while at >= 0:
            if at > best and display_width(text[:at].rstrip()) <= width:
                best = at
            at = text.find(sep, at + 1)
    if best:
        return markup.cut(spans, 0, len(text[:best].rstrip())), False
    for at in range(len(text) - 1, 0, -1):
        if text[at] == " " and text[at - 1] != " " and display_width(text[:at]) <= width - 1:
            return markup.cut(spans, 0, at), True
    end = len(text)
    while end > 0 and display_width(text[:end]) > width - 1:
        end -= 1
    return markup.cut(spans, 0, end), True


class Line(Widget):
    """One row of styled text that follows the width it is given.

    ``text`` uses the inline tags of ``console_ui.markup``
    (``"[hotkey]Enter[-] open"``); ``spans`` can be assigned directly for
    text that is not ours to parse. Too long for the row: cut where it
    reads best (``fitted``), never in the middle of a word when there is a
    better place. ``whole=True`` is for a short status beside other
    widgets: it shows all of its text or none of it."""

    kind = "line"
    stretch = "w"

    def __init__(self, text="", role="textDim", bg="winBg", align="left", whole=False):
        super().__init__(0, 0, 1, 1, focusable=False)
        self.role, self.bg, self.align = role, bg, align
        self.whole = bool(whole)
        self.spans = []
        self.set_text(text)

    def set_text(self, text):
        self.spans = markup.parse(str(text)) if text else []

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        if w < 1 or self.h < 1:
            return
        scr.fill(x, y, w, 1, " ", self.role, self.bg, 0)
        need = markup.width(self.spans)
        if need <= w:
            off = {"right": w - need, "center": (w - need) // 2}.get(self.align, 0)
            scr.text_spans(x + off, y, self.spans, self.role, self.bg, 0)
        elif not self.whole:
            spans, more = fitted(self.spans, w)
            used = scr.text_spans(x, y, spans, self.role, self.bg, 0, clip=w)
            if more and used < w:
                scr.put(x + used, y, "…", self.role, self.bg, 0)


class Para(Widget):
    """Word-wrapped text (inline colour tags allowed) that fills its rect."""

    stretch = "both"

    def __init__(self, text="", role="textMuted"):
        super().__init__(0, 0, 10, 1, focusable=False)
        self.role = role
        self.spans = markup.parse(text)

    def draw(self, scr, t, app, focused):
        if self.w < 1 or self.h < 1:
            return
        scr.fill(self.x, self.y, self.w, self.h, " ", self.role, "winBg", 0)
        for n, row in enumerate(markup.wrap(self.spans, self.w)[:self.h]):
            scr.text_spans(self.x, self.y + n, row, self.role, "winBg", 0, clip=self.w)


# --------------------------------------------------------------------------- #
# a framed body
# --------------------------------------------------------------------------- #
class Framed(Widget):
    """A ``Panel`` (or any framed widget) with ``body`` laid out inside its
    frame, ``pad`` cells in from the sides. The panel takes the whole rect;
    the body follows it on every layout. Natural size: the body's plus the
    frame and the padding."""

    stretch = "both"
    min_wh = (3, 3)
    focus_self = False

    def __init__(self, panel, body, pad=1):
        super().__init__(panel.x, panel.y, panel.w, panel.h, focusable=True)
        self.panel, self.body, self.pad = panel, body, pad
        self.frame = "none"
        self.fit()

    def children(self):
        return (self.panel, self.body)

    def body_rect(self):
        dx, dy, cw, ch = self.panel.frame_inset()
        return (self.x + dx + self.pad, self.y + dy, max(0, cw - 2 * self.pad), max(0, ch))

    def natural(self):
        own = getattr(type(self.body), "natural", None)
        nw, nh = own(self.body) if own is not None else (self.body.w, self.body.h)
        dx, dy, cw, ch = self.panel.frame_inset()
        return nw + 2 * self.pad + (self.panel.w - cw), nh + (self.panel.h - ch)

    def fit(self):
        place(self.panel, self.x, self.y, self.w, self.h)
        place(self.body, *self.body_rect())

    def placed(self, dx, dy):
        self.fit()

    def draw(self, scr, t, app, focused):
        self.fit()
        paint(self.panel, scr, t, app, False)
        ix, iy, iw, ih = self.body_rect()
        if iw > 0 and ih > 0:
            with scr.clip(ix, iy, iw, ih):
                paint(self.body, scr, t, app, app.focused() is self.body)

    # mouse: the body is the only thing to click
    def on_click(self, app, lx, ly, btn=0):
        b = self.body
        ax, ay = self.x + lx, self.y + ly
        if b.x <= ax < b.x + b.w and b.y <= ay < b.y + b.h:
            focus(app, b)
            b.on_click(app, ax - b.x, ay - b.y)

    def on_wheel(self, d, app):
        return bool(self.body.on_wheel(d, app))

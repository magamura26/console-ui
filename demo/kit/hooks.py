"""
hooks.py: Link, one link in a hook chain of the app.

``App`` has one slot per hook (``mouse_capture``, ``before_draw``,
``after_draw``, ``key_capture``): whoever sets it replaces whoever was there.
A ``Link`` takes the slot and keeps what was in it, so several parts of the
demo (the screensaver, the effects host, a page) can hold the same hook at
once and each can leave without knowing about the others.

    from demo.kit.hooks import Link

    def paint(app, scr, prev):          # ``prev``: the hook that was there, or None
        if prev is not None:
            prev(app, scr)              # the older hooks first
        scr.put(0, 0, "*", "accent", "winBg")

    link = Link(app, "after_draw", paint, False)
    ...
    link.cut()                          # app.after_draw is what it was

``passes`` says what kind of hook it is: True for a capture, which returns
the event to pass it on and None to spend it (``mouse_capture``,
``key_capture``); False for a hook whose return value nobody reads
(``before_draw``, ``after_draw``).

A link can only be taken out while it is the head of its chain. Cut while
something newer sits in front of it, it stays, calls nothing of its own,
passes every call on to what was there before, and leaves at the first call
that finds it at the head. So after any order of cuts the chain is whole,
and one more frame (or event) later the slot holds what it held at the
start.
"""

__all__ = ["Link"]


class Link:
    """A link in one of the app's hook chains (``mouse_capture``,
    ``before_draw``, ``after_draw``): ``fn`` while it is live, then what
    was there before. ``cut()`` takes it out when it is the head of the
    chain; otherwise it stays, passes everything on, and leaves at the
    first call that finds it at the head."""

    def __init__(self, app, attr, fn, passes):
        self.app, self.attr, self.fn = app, attr, fn
        self.passes = passes                # True: the hook returns the event
        self.prev = getattr(app, attr)
        self.live = True
        setattr(app, attr, self)

    def __call__(self, app, arg):
        if self.live:
            got = self.fn(app, arg, self.prev)
            return got if self.passes else None
        self.cut()
        if self.prev is not None:
            return self.prev(app, arg)
        return arg if self.passes else None

    def cut(self):
        self.live = False
        if getattr(self.app, self.attr) is self:
            setattr(self.app, self.attr, self.prev)

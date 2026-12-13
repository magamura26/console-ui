"""Messages the server raises on its own to the clients of a session
(X7.5, X7.6): toasts and bells. Pane text is data: whatever is put in a
toast is cut to ``MAX_TOAST`` characters and stripped of control
characters first.
"""
import re

from conmux import proto

__all__ = ["toast", "clean", "bell", "fmt_secs", "MAX_TOAST"]

MAX_TOAST = 200
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean(text, limit=MAX_TOAST):
    """``text`` without control characters, at most ``limit`` characters."""
    return _CTRL.sub(" ", text)[:limit]


def toast(srv, s, text, level=proto.TOAST_INFO, pane=0):
    """TOAST to every client of session ``s``."""
    if not s.clients:
        return
    data = proto.encode_toast(clean(text), level, pane)
    for c in list(s.clients):
        srv.send(c, proto.TOAST, data)


def bell(srv, s, pane):
    """The BELL a pane's program rings, raised for ``pane`` without one
    having been rung: to every client of session ``s``."""
    for c in s.clients:
        c.bells.add(pane)
        srv.wake(c)


def fmt_secs(s):
    """``3.2s``, ``2m05s``, ``1h03m``."""
    if s is None:
        return "?"
    if s < 60:
        return "%.1fs" % s if s < 10 else "%ds" % round(s)
    m = int(s // 60)
    if m < 60:
        return "%dm%02ds" % (m, int(s % 60))
    return "%dh%02dm" % (m // 60, m % 60)

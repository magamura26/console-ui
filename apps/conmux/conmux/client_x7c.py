"""The registry entries of X7.1 (floating panes and popups), X7.11 (the
overview) and X7.10 (themes, links), and the mixin that brings the three
features' handlers into ``client_app.ClientApp``.

This module imports no console_ui at module level (the registry is built
in tests that run without a UI); the handlers live in ``client_float``,
``client_overview`` and ``client_polish``, which do.
"""
from conmux import client_commands as _cc
from conmux import proto as P

__all__ = ["commands", "CLIENT_CAPS"]

#: the capabilities this client offers in HELLO besides ``CAP_FS``
CLIENT_CAPS = P.CAP_FLOATING | P.CAP_OVERVIEW


def _float_active(app):
    lay = app.layout
    return lay is not None and app.active_pane in lay.float_rects


def _can_float(app):
    lay = app.layout
    return _cc._writable_pane(app) and (_float_active(app) or len(lay.rects) > 1)


def _has_floats(app):
    return _cc._writable(app) and app.layout.nfloats > 0


def _on_float(app):
    return _cc._writable(app) and _float_active(app)


def commands():
    """The registry entries of these features (appended to the defaults)."""
    C = _cc.Command
    w = _cc._writable
    out = [
        # X7.1
        C("float-new", "New &floating pane", "Pane", "u", lambda a: a.cmd_float_new(), w,
          context=True, help="a shell above the layout, started in this pane's directory"),
        C("popup", "Run in a &popup...", "Pane", "Q", lambda a: a.cmd_popup(), w,
          help="a command in a floating pane that closes when the command ends"),
        C("popup-keep", "Run in a popup, keep it on &error...", "Pane", "ALT_q",
          lambda a: a.cmd_popup_keep(), w,
          help="like popup, but a command that fails leaves its output to read"),
        C("float-pane", "Float or sink this pane", "Pane", "g", lambda a: a.cmd_float_pane(),
          _can_float, context=True,
          help="a tiled pane floats above the layout; a floating one is tiled again"),
        C("float-toggle", "Show or hide floating panes", "Pane", ";",
          lambda a: a.cmd_float_toggle(), _has_floats,
          help="the floating panes keep running while they are hidden"),
    ]
    # a floating pane moves with Shift+arrows (4 columns, 2 rows) after the prefix; the
    # keys that move a tiled pane's border (Ctrl+arrows) resize a floating one
    for cid, label, k, dx, dy in (
            ("float-move-left", "Move floating pane left", "SHIFT_LEFT", -1, 0),
            ("float-move-right", "Move floating pane right", "SHIFT_RIGHT", 1, 0),
            ("float-move-up", "Move floating pane up", "SHIFT_UP", 0, -1),
            ("float-move-down", "Move floating pane down", "SHIFT_DOWN", 0, 1)):
        out.append(C(cid, label, "Pane", k, (lambda a, _x=dx, _y=dy: a.cmd_float_move(_x, _y)),
                     _on_float, repeat=True))
    return out

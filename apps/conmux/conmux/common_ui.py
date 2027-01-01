"""What the apps of conmux have alike: the rows of the About box and the
system menu.

This module is for the apps; the server never imports it."""
from conmux import __version__

__all__ = ["about_lines", "system_menu"]


def about_lines(app):
    """``App.about_lines`` of the client, the desk and the player."""
    return app.about_rows("Terminal Multiplexer", "ConMUX", __version__) + [
        "(c) 2026 by dprezzz of DEF IT"]


def system_menu(items, quit_hint):
    """The items of ``App.system_menu_items`` without the keys: the client
    and the desk send every key to a program. The last one, Quit, has the
    hint ``quit_hint``."""
    for it in items:
        if it.get("label"):
            it["label"] = it["label"].partition("  ")[0]
    items[-1]["hint"] = quit_hint
    return items

"""
console_ui — a text-mode (ANSI / truecolor) UI control framework for the
terminal. Build TUIs the same way you'd build a GUI: add widgets, run an event
loop, get keyboard-driven focus, dropdowns and modal dialogs for free.

    from console_ui import App
    from console_ui.widgets import Panel, Button, Checkbox

Unix terminals (macOS / Linux / SSH) and Windows 10+ consoles, both with
mouse. Truecolor (24-bit) required — every modern terminal emulator supports
it.
"""
import sys

#: Oldest supported interpreter; keep in step with ``requires-python`` in
#: pyproject.toml (tests/test_python_floor.py checks both and scans the
#: sources for syntax and stdlib calls newer than this).
MIN_PYTHON = (3, 9)
if sys.version_info < MIN_PYTHON:
    raise ImportError("console_ui needs Python %d.%d or newer (this is %d.%d)"
                      % (MIN_PYTHON + sys.version_info[:2]))

from . import _lazy

__all__ = ["App", "Screen", "BOX", "BOLD", "UNDERLINE", "ITALIC", "REVERSE",
           "EDGE_TOP", "EDGE_BOTTOM", "EDGE_LEFT", "EDGE_RIGHT",
           "DIM", "BLINK", "STRIKE", "hex_to_rgb",
           "themes", "widgets", "keyboard", "menus", "i18n", "transport",
           "core_backend"]
__version__ = "1.1.1"

# Everything else resolves on first access (PEP 562, see ``_lazy``), so a
# headless module (``console_ui.ptyproc``, ``vt``, ``cellcodec``,
# ``keyenc``) can be imported without loading the UI: ``import
# console_ui.ptyproc`` runs this file and nothing of app, widgets, menus,
# forms, themes, i18n, transport or keyboard. ``from console_ui import App``,
# ``from console_ui import *`` and ``console_ui.widgets`` work as before:
# the first access imports the module. The submodules listed after the
# public names are the ones the eager package import used to load as a side
# effect (``console_ui.forms`` and friends kept resolving).
_SCREEN_NAMES = ("Screen", "BOX", "BOLD", "UNDERLINE", "ITALIC", "REVERSE",
                 "EDGE_TOP", "EDGE_BOTTOM", "EDGE_LEFT", "EDGE_RIGHT",
                 "DIM", "BLINK", "STRIKE", "hex_to_rgb")
_table = {"App": ("console_ui.app", "App"),
          "core_backend": ("console_ui._accel", "core_backend")}
for _n in _SCREEN_NAMES:
    _table[_n] = ("console_ui.screen", _n)
for _m in ("app", "screen", "themes", "widgets", "keyboard", "keyboard_win",
           "keynames", "widgets_tree", "menus", "i18n", "transport", "forms", "markup",
           "textfx", "termsize", "_accel", "intro", "calendar_model"):
    _table[_m] = ("console_ui." + _m, None)
_lazy.install(globals(), _table)
del _n, _m, _table, _SCREEN_NAMES

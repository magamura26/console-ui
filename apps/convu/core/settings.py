"""What ConVU remembers between two starts: the block "convu" of the console_ui
configuration file ($CONUI_CONFIG, or the default place of console_ui.config).

"picture_mode" is a name of PICTURE_MODES. Anything else reads as not set.
"""

import json

from console_ui import config

APP = "convu"
PICTURE_MODES = ("half", "quad", "braille", "sixel", "kitty")

# A choice that could not be written still holds while the program runs.
_unsaved = {}


def saved_picture_mode():
    """The mode that was chosen, or None. The terminal may not have it."""
    mode = _unsaved.get("picture_mode") or config.load(app=APP).get("picture_mode")
    return mode if mode in PICTURE_MODES else None


def picture_mode():
    return saved_picture_mode() or PICTURE_MODES[0]


def set_picture_mode(mode):
    """Remember the mode. Returns None, or the reason it was not written.

    A configuration file that is there and cannot be read is not replaced.
    """
    _unsaved["picture_mode"] = mode
    try:
        try:
            with open(config.path(), encoding="utf-8") as file:
                if not isinstance(json.load(file), dict):
                    raise ValueError("the configuration file is damaged")
        except FileNotFoundError:
            pass
        config.save({**config.load(app=APP), "picture_mode": mode}, app=APP)
    except (OSError, ValueError, RecursionError) as exc:
        return str(exc)
    _unsaved.clear()
    return None

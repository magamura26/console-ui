"""
config.py — the user's per-machine preferences file.

``load(path=None)`` reads ``$CONUI_CONFIG`` or the default location
(``~/.config/conui/config.json``, or ``%APPDATA%\\conui\\config.json`` on
Windows) and returns a dict with only the recognised keys::

    {
      "theme": "dracula",            # a THEMES key
      "lang": "hu",                  # an i18n code, or "auto"
      "esc_timeout": 0.05,           # seconds, keyboard.ESC_TIMEOUT
      "intro": "windows",            # App.intro effect, or null
      "intro_fade": true,            # App.intro_fade
      "keys": {"quit": "CTRL_X", "menu": "F2", "help": "F1", "copy": "CTRL_INSERT",
               "fps": "F12", "uncapped": "SHIFT_F12", "theme": "CTRL_T",
               "language": null, "about": null}
    }

A key is any name ``read_key`` returns ("F5", "CTRL_K", "ALT_X",
"SHIFT_F12"); null turns the shortcut off.

Applications keep their own settings in the same file, one block per
application under ``"apps"``::

    {"theme": "dracula", "apps": {"conmux": {"prefix": "CTRL_B"}}}

``load(app="conmux")`` returns that application's block (any JSON values,
not filtered; ``{}`` when there is none) and ``save(cfg, app="conmux")``
replaces it, leaving the rest of the file as it is. ``load()`` without
``app`` still returns only console_ui's keys (``apps`` is not one of them),
so a file without the block loads exactly as before, and ``save(cfg)``
keeps the ``apps`` block of the file it rewrites.

An application's key bindings live in its block under ``"keys"``, by action
id (``console_ui.actions``): a key name, a list of them, or null to unbind;
a chord is key names joined by a space, and ``"Kind:id"`` binds for one
widget class only::

    {"apps": {"conmux": {"keys": {"app.fps": "CTRL_K", "app.about": null,
                                  "app.palette": ["F3", "CTRL_K CTRL_P"],
                                  "ListBox:list.down": "j"}}}}

``App.load_keys("conmux")`` applies it, ``App.save_keys()`` and the keys
dialog write it. The top-level ``keys`` block above keeps its nine names
and works as before; the application's block wins over it.

A missing file is an empty dict; an unreadable or malformed one is also an
empty dict (a warning is logged) — the app always starts.
``App.apply_config(cfg)`` applies the dict. ``save_pref(key, value)`` is how
the system menu's Theme / Language picks persist: it rewrites the file only
when one already exists, and never creates one unasked. ``save(cfg, path)``
writes one explicitly.
"""
import json
import os
import sys

from . import _lazy

__all__ = ["KEYS", "KEY_NAMES", "APPS_KEY", "default_path", "path", "load", "save",
           "save_pref"]

KEYS = ("theme", "lang", "esc_timeout", "intro", "intro_fade", "keys")
KEY_NAMES = ("quit", "menu", "help", "copy", "fps", "uncapped", "theme", "language",
             "about")
ENV_VAR = "CONUI_CONFIG"
#: Top-level key of the per-application blocks (``load(app=...)``).
APPS_KEY = "apps"


def default_path():
    """The platform default location (no env var considered)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "conui", "config.json")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "conui", "config.json")


def path(explicit=None):
    """Resolve the file to use: ``explicit`` > ``$CONUI_CONFIG`` > default."""
    return explicit or os.environ.get(ENV_VAR) or default_path()


def _clean(raw):
    """Keep only the recognised keys, with the ``keys`` block filtered too."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k in KEYS:
        if k not in raw:
            continue
        v = raw[k]
        if k == "keys":
            if isinstance(v, dict):
                out[k] = {n: v[n] for n in KEY_NAMES
                          if n in v and (v[n] is None or isinstance(v[n], str))}
        else:
            out[k] = v
    return out


def _app_name(app):
    if not isinstance(app, str) or not app:
        raise ValueError("config: app must be a non-empty str, not %r" % (app,))
    return app


def _app_block(raw, app):
    """The ``apps`` entry for ``app`` in a parsed file, or None."""
    apps = raw.get(APPS_KEY) if isinstance(raw, dict) else None
    block = apps.get(app) if isinstance(apps, dict) else None
    return block if isinstance(block, dict) else None


def load(path_=None, app=None):
    """Read the config file; see the module docstring. Never raises (but a
    bad ``app`` name is a ValueError). ``app``: that application's block
    instead of console_ui's keys."""
    if app is not None:
        _app_name(app)
    p = path(path_)
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        import logging
        logging.getLogger("console_ui.config").warning(
            "config: ignoring %s (%s)", p, e)
        return {}
    if app is not None:
        block = _app_block(raw, app)
        return {} if block is None else block
    return _clean(raw)


def _read_raw(p):
    """The parsed file as a dict, {} when missing, unreadable or not a dict."""
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save(cfg, path_=None, app=None):
    """Write ``cfg`` to the file, creating the directory if needed. Returns
    the path written. Without ``app``: console_ui's recognised keys only,
    and the ``apps`` block already in the file is kept. With ``app``:
    ``cfg`` (a dict of JSON values) becomes that application's block and
    the rest of the file stays as it is."""
    p = path(path_)
    if app is None:
        out = _clean(cfg)
        apps = _read_raw(p).get(APPS_KEY)
        if isinstance(apps, dict) and apps:
            out[APPS_KEY] = apps
    else:
        name = _app_name(app)
        if not isinstance(cfg, dict):
            raise TypeError("config.save: an app block is a dict, not %r" % type(cfg).__name__)
        out = _read_raw(p)
        apps = out.get(APPS_KEY)
        if not isinstance(apps, dict):
            apps = {}
        apps[name] = cfg
        out[APPS_KEY] = apps
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return p


def save_pref(key, value, path_=None):
    """Persist one preference *into an existing file*. ``key`` is a top-level
    key or ``"keys.<name>"``. Returns True when the file was updated, False
    when there is no config file (nothing is created) or it cannot be read."""
    p = path(path_)
    if not os.path.isfile(p):
        return False
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    if key.startswith("keys."):
        block = raw.get("keys")
        if not isinstance(block, dict):
            block = {}
        block[key[5:]] = value
        raw["keys"] = block
    else:
        raw[key] = value
    try:
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
            f.write("\n")
    except OSError:
        return False
    return True


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"logging": ("logging", None),
                          "_log": lambda: __import__("logging").getLogger("console_ui.config")})

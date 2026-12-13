"""Syntax highlighting for console_ui.

::

    from console_ui import syntax
    lang = syntax.get_language(name=None, filename=None, first_line=None)
    syntax.register_language(path_or_dict)     # validates; replaces same name
    syntax.languages()                          # sorted names
    syntax.highlight(text, lang)                # [[(start, end, role), ...] per line]
    hl = syntax.Highlighter(lang)               # the widget hook object
    hl = syntax.for_file("a.py", first_line)    # detect + Highlighter; None = plain
    hl.attach(get_line, line_count)             # optional; line_count is a callable
    hl.spans(index, text)                       # [(start, end, "syn.<token>")]
    hl.invalidate(index)
    hl.style(role)                              # (fg, attrs); hl.palette optional
    syntax.style_for(palette, role)             # (fg, attrs)
    syntax.styled(text, spans, palette, fg, bg) # runs for Screen.text_spans

``get_language`` returns None for plain text. ``CONUI_SYNTAX_DIR`` (read
once, at import) adds a directory of user definitions; a user file with a
shipped name replaces it. ``import console_ui`` does not import this
package, and importing it loads only the tokenizer: ``Highlighter``,
``style_for`` and ``styled`` (which need the theme module) load on first
use.
"""
from . import engine
from .engine import (Language, highlight, load_language, register_language,
                     tokenize_line, unregister_language)
from .detect import get_language, languages
from .tokens import TOKENS

__all__ = ["get_language", "register_language", "unregister_language",
           "load_language", "languages", "highlight", "tokenize_line",
           "Highlighter", "for_file", "style_for", "styled", "Language", "TOKENS"]

_LAZY = {"for_file": ("highlight", "for_file"),
         "Highlighter": ("highlight", "Highlighter"),
         "LineSourceHighlighter": ("source", "LineSourceHighlighter"),
         "style_for": ("theme", "style_for"),
         "styled": ("theme", "styled")}


def __getattr__(name):
    entry = _LAZY.get(name)
    if entry is None:
        raise AttributeError("module %r has no attribute %r" % (__name__, name))
    import importlib
    value = getattr(importlib.import_module("." + entry[0], __name__), entry[1])
    g = globals()
    g[name] = value
    # importing the submodule ``highlight`` rebinds this package's attribute
    # of that name to the module; put the function back (the module is
    # callable too, for code that imported it directly)
    g["highlight"] = engine.highlight
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY))

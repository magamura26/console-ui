"""Language detection.

``get_language(name=None, filename=None, first_line=None)`` tries, in order:

1. *name*: a language name or alias, case-insensitive (``"Python"``,
   ``"py"``); an extension works too (``"py"`` -> ``.py``), so Markdown
   fence info strings resolve;
2. *filename* (a path or a base name):
   a. an exact entry of a language's ``filenames`` (``"Makefile"``), then the
      same compared case-insensitively;
   b. a glob entry of ``filenames`` (``"Dockerfile.*"``, ``"*.mk"``) with
      ``fnmatch``, case-sensitive first, then case-insensitive;
   c. the longest matching extension, case-insensitive (``".d.ts"`` before
      ``".ts"``);
3. *first_line*: the languages' ``first_line`` patterns (a leading BOM is
   ignored), then the interpreter of a ``#!`` line looked up as a name or
   alias (``#!/usr/bin/env -S python3.11 -u`` tries ``python3.11``,
   ``python3`` and ``python``).

The first hit wins; None means plain text (widgets draw it unhighlighted).
When several languages declare the same extension, file name or pattern, the
alphabetically first name wins, so the answer does not depend on load order.
All definitions (user directory, registered, shipped) take part; the tables
are rebuilt when the registry changes.
"""
import re

from . import engine

_GLOB_CHARS = frozenset("*?[")
_SHEBANG = re.compile(r"^#!\s*(\S+)(.*)$")
_tables = [None, None]   # [registry version, tables]


def _build():
    langs = engine.all_languages()
    exact, exact_ci, globs, exts, firsts = {}, {}, [], {}, []
    for name in sorted(langs):
        lang = langs[name]
        for f in lang.filenames:
            if _GLOB_CHARS & set(f):
                globs.append((f, name))
            else:
                exact.setdefault(f, name)
                exact_ci.setdefault(f.lower(), name)
        for e in lang.extensions:
            exts.setdefault(e.lower(), name)
        for p in lang.first_line_patterns:
            firsts.append((re.compile(p), name))
    return {"langs": langs, "exact": exact, "exact_ci": exact_ci, "globs": globs,
            "exts": exts, "firsts": firsts}


def _get_tables():
    v = engine.registry_version()
    t = _tables[1]
    if t is None or _tables[0] != v:
        t = _build()
        # building may load shipped files (which bumps the version)
        _tables[0], _tables[1] = engine.registry_version(), t
    return t


def by_name(name):
    """Language for a name, alias or extension; None when unknown."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    return engine.find_language(name) if name else None


def by_filename(filename):
    """Language for a file name or path (rules 2a-2c above); None when
    unknown."""
    if not isinstance(filename, str) or not filename:
        return None
    base = re.split(r"[\\/]", filename)[-1]
    if not base:
        return None
    t = _get_tables()
    langs = t["langs"]
    name = t["exact"].get(base) or t["exact_ci"].get(base.lower())
    if name:
        return langs[name]
    if t["globs"]:
        from fnmatch import fnmatchcase
        low = base.lower()
        for pat, name in t["globs"]:
            if fnmatchcase(base, pat):
                return langs[name]
        for pat, name in t["globs"]:
            if fnmatchcase(low, pat.lower()):
                return langs[name]
    low = base.lower()
    exts = t["exts"]
    i = low.find(".")
    while i >= 0:
        name = exts.get(low[i:])
        if name:
            return langs[name]
        i = low.find(".", i + 1)
    return None


def _interpreters(line):
    m = _SHEBANG.match(line)
    if not m:
        return []
    prog, rest = m.group(1), m.group(2).split()
    prog = prog.replace("\\", "/").rsplit("/", 1)[-1]
    if prog == "env":
        args = [a for a in rest if not a.startswith("-") and "=" not in a]
        if not args:
            return []
        prog = args[0].rsplit("/", 1)[-1]
    out = [prog]
    base = prog
    while base and (base[-1].isdigit() or base[-1] == "."):
        base = base[:-1]
        if base and base[-1] != "." and base not in out:
            out.append(base)
    return out


def by_first_line(first_line):
    """Language for the first line of a text (``first_line`` patterns, then
    a ``#!`` interpreter); None when unknown."""
    if not isinstance(first_line, str) or not first_line:
        return None
    line = first_line.lstrip("﻿").split("\n", 1)[0].rstrip("\r")
    t = _get_tables()
    for rx, name in t["firsts"]:
        if rx.search(line):
            return t["langs"][name]
    for prog in _interpreters(line):
        lang = engine.find_language(prog)
        if lang is not None:
            return lang
    return None


def get_language(name=None, filename=None, first_line=None):
    """The :class:`~console_ui.syntax.engine.Language` for a name, a file
    name or a first line (tried in that order), or None (plain text)."""
    for fn, arg in ((by_name, name), (by_filename, filename),
                    (by_first_line, first_line)):
        if arg:
            lang = fn(arg)
            if lang is not None:
                return lang
    return None


def languages():
    """Sorted names of every known language (user, registered, shipped)."""
    names = set(engine.shipped_names())
    names.update(engine.registered())
    return sorted(names)


__all__ = ["get_language", "by_name", "by_filename", "by_first_line", "languages"]

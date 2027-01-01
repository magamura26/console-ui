"""
i18n.py — string tables for console_ui and the applications built on it.

One flat JSON table per language, ``<code>.json`` (BCP 47 primary subtag,
lower case), the text-mode equivalent of a macOS ``.strings`` file::

    {"_meta": {"language": "Magyar", "code": "hu", "locale": "hu-HU",
               "direction": "ltr", "decimal": ",", "group": " "},
     "dialog.ok": "Rendben", "file.hint": "… Enter: {action} …", "h.one": "{n} gép"}

``console_ui/i18n/en.json`` is the library's own table and the source of
truth for its key set. An application registers its own directory with
``add_dir``; tables with the same code are merged, application keys on top.

Lookup order for ``t(key)``: active language, then ``en``, then the key
itself (logged once). ``{name}`` placeholders are filled from keyword
arguments; an unknown name stays literal. Lists (weekday names, units) are
``|``-joined strings — every value is a string so a table can be handed to a
translator as-is.

Dates and numbers are table-driven (``fmt.*`` patterns, ``_meta.decimal`` /
``_meta.group``). ``locale.setlocale`` is never called: it is process-global
and unreliable on Windows consoles.

Nothing here imports the rest of console_ui, so every module may import it.
"""
import builtins
import os
import re
import types
import weakref

from . import _lazy

# ``LIB_DIR`` (the library's own tables, a ``pathlib.Path``) is built on first
# access: see the ``_lazy.install`` call at the end of the file.
_LIB_DIR_STR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "i18n")
DEFAULT = "en"
ENV_VAR = "CONUI_LANG"

_dirs = [_LIB_DIR_STR]
_tables = {}          # code -> merged dict (including "_meta")
_loaded = False
_warned = set()
_listeners = []      # zero-arg callables returning the listener (or None if dead)
lang = DEFAULT


def _logger():
    """The ``console_ui.i18n`` logger, with a ``NullHandler`` (a library must
    not print through ``logging.lastResort``). Fetched on the first message so
    that ``import console_ui`` does not import ``logging``."""
    import logging
    log = logging.getLogger("console_ui.i18n")
    if not any(isinstance(h, logging.NullHandler) for h in log.handlers):
        log.addHandler(logging.NullHandler())
    return log


class _Raw(str):
    """A placeholder that is not filled: carries its own source text."""


def _make_formatter():
    """Build ``_Formatter`` and ``_FMT`` (the ``string`` module is only needed
    once a message has placeholders)."""
    import string

    class _Formatter(string.Formatter):
        """``str.format`` restricted to plain ``{name}`` fields.

        Attribute or index access (``{n.__class__}``, ``{n[0]}``) is never
        evaluated and an unknown name is never an error: both come back as the
        literal field text, conversion and spec included, so a translated
        template cannot reach into the objects passed as parameters."""

        def get_field(self, field_name, args, kwargs):
            if "." in field_name or "[" in field_name:
                return _Raw(field_name), field_name
            return super().get_field(field_name, args, kwargs)

        def get_value(self, key, args, kwargs):
            if isinstance(key, str) and key not in kwargs:
                return _Raw(key)
            return super().get_value(key, args, kwargs)

        def convert_field(self, value, conversion):
            if isinstance(value, _Raw):
                return _Raw(value + "!" + conversion) if conversion else value
            return super().convert_field(value, conversion)

        def format_field(self, value, format_spec):
            if isinstance(value, _Raw):
                return "{" + value + (":" + format_spec if format_spec else "") + "}"
            return super().format_field(value, format_spec)

    _Formatter.__module__ = __name__
    _Formatter.__qualname__ = "_Formatter"
    g = globals()
    g["_Formatter"] = _Formatter
    g["_FMT"] = _Formatter()
    return _Formatter


def _formatter():
    return globals().get("_FMT") or (_make_formatter() and globals()["_FMT"])


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------
def add_dir(path):
    """Register a directory of ``<code>.json`` tables (merged over the
    library's). Re-reads everything if tables were already loaded."""
    global _loaded
    p = os.path.normpath(os.fspath(path))
    if p not in _dirs:
        _dirs.append(p)
    if _loaded:
        load(lang)


def _read_dir(d):
    out = {}
    try:
        names = os.listdir(d)
    except OSError:
        return out
    names = sorted(n for n in names if os.path.normcase(n).endswith(".json"))
    if not names:
        return out
    import json
    for name in names:
        code = name[:-5]
        if not re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)*", code):
            continue
        path = os.path.join(d, name)
        if os.path.isdir(path):
            continue
        with open(path, encoding="utf-8") as fh:
            out[code] = json.load(fh)
    return out


def load(lang_=None):
    """Read every table from every registered directory and activate a
    language. Returns the active code.

    * ``None`` — ``CONUI_LANG`` when it names a loaded table, else ``en``.
      The OS locale is *not* consulted, so an app that never asks for a
      language renders English everywhere.
    * ``"auto"`` — full detection, ``CONUI_LANG > LC_ALL > LC_MESSAGES >
      LANG > en`` (see ``detect(auto=True)``).
    * any other code — that table; a code with no table falls back to ``en``
      with a warning."""
    global _loaded, lang
    merged = {}
    for d in _dirs:
        for code, tb in _read_dir(d).items():
            tgt = merged.setdefault(code, {"_meta": {}})
            meta = dict(tgt.get("_meta") or {})
            meta.update(tb.get("_meta") or {})
            tgt.update({k: v for k, v in tb.items() if k != "_meta"})
            tgt["_meta"] = meta
    _tables.clear()
    _tables.update(merged)
    _loaded = True
    if lang_ is None:
        code = detect()
    elif lang_ == "auto":
        code = detect(auto=True)
    else:
        code = lang_
        if code not in _tables:
            _logger().warning("i18n: no table for %r, using en", code)
            code = DEFAULT
    lang = code
    return lang


def _ensure():
    if not _loaded:
        load(None)


def ensure_loaded():
    """Load the tables (as ``load(None)``) unless that already happened, and
    return the active code. Never re-detects and never resets a language
    chosen earlier with ``load`` or ``set``."""
    _ensure()
    return lang


def detect(auto=False):
    """The language to use when none was given explicitly. Only codes that
    have a table count; nothing usable -> ``en``.

    ``auto=False`` looks at ``CONUI_LANG`` only. ``auto=True`` walks
    ``CONUI_LANG`` > ``LC_ALL`` > ``LC_MESSAGES`` > ``LANG`` (primary subtag
    of e.g. ``hu_HU.UTF-8``)."""
    _ensure_tables_only()
    chain = (ENV_VAR, "LC_ALL", "LC_MESSAGES", "LANG") if auto else (ENV_VAR,)
    for var in chain:
        v = os.environ.get(var, "")
        if not v:
            continue
        code = re.split(r"[._@-]", v.strip().lower(), maxsplit=1)[0]
        if code in _tables:
            return code
    return DEFAULT


def _ensure_tables_only():
    # detect() is called from inside load(); tables are filled by then.
    if not _tables and not _loaded:
        for d in _dirs:
            for code, tb in _read_dir(d).items():
                _tables.setdefault(code, tb)


def reset():
    """Back to library-only tables, language ``en``, no listeners (tests)."""
    global _loaded, lang
    del _dirs[1:]
    _tables.clear()
    _warned.clear()
    del _listeners[:]
    _loaded = False
    lang = DEFAULT


# ---------------------------------------------------------------------------
# switching
# ---------------------------------------------------------------------------
def set(code):  # noqa: A001 — mirrors the JS API
    """Activate *code* and notify ``on_change`` listeners. Unknown -> ValueError."""
    global lang
    _ensure()
    if code not in _tables:
        raise ValueError("i18n: no table for language %r (have %s)"
                         % (code, ", ".join(sorted(_tables))))
    lang = code
    for ref in builtins.list(_listeners):
        fn = ref()
        if fn is None:
            if ref in _listeners:
                _listeners.remove(ref)
            continue
        fn(code)


def on_change(fn):
    """Call ``fn(code)`` after every ``set``. A bound method is held weakly
    (an ``App`` or ``PageManager`` that goes away drops out by itself); any
    other callable is held strongly until ``off_change``."""
    if isinstance(fn, types.MethodType):
        _listeners.append(weakref.WeakMethod(fn))
    else:
        _listeners.append(lambda f=fn: f)


def off_change(fn):
    """Remove every registration of *fn* (and any dead weak references)."""
    _listeners[:] = [r for r in _listeners if r() is not None and r() != fn]


def available():
    """``[(code, native name), ...]`` — ``en`` first, then sorted by code."""
    _ensure()
    codes = sorted(_tables, key=lambda c: (c != DEFAULT, c))
    return [(c, (_tables[c].get("_meta") or {}).get("language", c)) for c in codes]


def meta():
    _ensure()
    return dict(_tables.get(lang, {}).get("_meta") or {})


# ---------------------------------------------------------------------------
# lookup
# ---------------------------------------------------------------------------
def _lookup(key):
    tb = _tables.get(lang)
    if tb is not None and key in tb:
        return tb[key]
    en = _tables.get(DEFAULT)
    if en is not None and key in en:
        return en[key]
    return None


def has(key, code=None):
    _ensure()
    tb = _tables.get(code or lang)
    return bool(tb) and key in tb


def _fill(s, params):
    """Fill ``{name}`` placeholders; a malformed template comes back as-is."""
    s = str(s)
    if not params:
        return s
    try:
        return _formatter().vformat(s, (), params)
    except (ValueError, IndexError, KeyError):
        return s


def t(key, /, **params):
    """The string for *key* in the active language, ``{name}`` filled.

    *key* is positional-only so ``{key}`` is usable as a placeholder name."""
    _ensure()
    v = _lookup(key)
    if v is None:
        if key not in _warned:
            _warned.add(key)
            _logger().warning("i18n: missing key %s", key)
        return _fill(key, params)
    return _fill(v, params)


def plural(key, /, n, **params):
    """``key.one`` when ``n == 1`` and it exists, else ``key.other``, else ``key``.

    *key* is positional-only so ``{key}`` is usable as a placeholder name;
    ``n`` may be passed by keyword and fills ``{n}``."""
    _ensure()
    params["n"] = n
    if n == 1 and _lookup(key + ".one") is not None:
        return t(key + ".one", **params)
    if _lookup(key + ".other") is not None:
        return t(key + ".other", **params)
    return t(key, **params)


def list(key):  # noqa: A001 — mirrors the JS API; use builtins.list inside
    """A ``|``-joined table value as a Python list."""
    v = t(key)
    return v.split("|") if v else []


def resolve(value):
    """Spec helper: ``"@key"`` -> ``t(key)``, ``"@@x"`` -> ``"@x"``,
    anything else unchanged."""
    if isinstance(value, str) and value.startswith("@"):
        if value.startswith("@@"):
            return value[1:]
        return t(value[1:])
    return value


# ---------------------------------------------------------------------------
# formatting (table-driven; no locale module)
# ---------------------------------------------------------------------------
def fmt_date(d):
    return d.strftime(t("fmt.date"))


def fmt_time(tm, seconds=False):
    return tm.strftime(t("fmt.time.seconds" if seconds else "fmt.time"))


def fmt_datetime(dt):
    return dt.strftime(t("fmt.datetime"))


def date_letters(form=None, time=None):
    """How a date is typed, for a placeholder or a message: ``TT.MM.JJJJ`` for
    ``%d.%m.%Y`` in German. ``form`` None is the one of the language; ``time``
    (``"minutes"`` or ``"seconds"``) puts the clock behind it. A form with more
    in it than numbers is shown by an example."""
    form = form or t("fmt.date")
    said, letters = form, list("fmt.date.letters")
    for mark, letter in zip(("%Y", "%m", "%d"), letters):
        said = said.replace(mark, letter)
    if "%" in said:
        import datetime
        said = datetime.date(2026, 12, 31).strftime(form)
    if time:
        said += " " + ":".join(letters[3:6 if time == "seconds" else 5])
    return said


def fmt_number(x, digits=None):
    """Thousands grouping and decimal mark from ``_meta.group`` / ``_meta.decimal``.
    ``digits=None`` keeps an int as-is and a float at its shortest repr."""
    m = meta()
    dec, grp = m.get("decimal", "."), m.get("group", ",")
    if digits is None:
        s = ("%d" % x) if isinstance(x, int) else repr(float(x))
    else:
        s = "%.*f" % (digits, x)
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    whole, _, frac = s.partition(".")
    whole = "{:,}".format(int(whole)).replace(",", "\x00").replace("\x00", grp)
    out = whole + (dec + frac if frac else "")
    return "-" + out if neg else out


def fmt_bytes(n):
    """``1536 -> "1.5 KB"`` with unit words from ``units.bytes``."""
    units = list("units.bytes") or ["B"]
    n = float(n)
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return "%d %s" % (int(n), units[0])
    return "%s %s" % (fmt_number(n, digits=1), units[i])


#: The ways ``fmt_size`` writes a number of bytes, in the order a program steps
#: through them.
SIZE_MODES = ("auto_binary", "auto_decimal", "exact_bytes", "dynamic")


def _scaled(n, decimal, width=None):
    """``n`` bytes in the largest unit that leaves at least 1 of it: 2 decimals
    below 10, 1 below 100, none from 100. A ``width`` that is too small for that
    takes decimals away."""
    units = list("units.decimal" if decimal else "units.binary")
    base, last = 1000 if decimal else 1024, len(units) - 1
    i, v = 0, n
    # what is rounded up to the next border is written as that: 1.00 MiB, not
    # 1024 KiB; 10.0, not 10.00
    while i < last and round(v) >= base:
        i += 1
        v = n / base ** i
    digits = 0 if i == 0 else 2 if round(v, 2) < 10 else 1 if round(v, 1) < 100 else 0
    while True:
        s = "%s %s" % (("%.*f" % (digits, v)).replace(".", meta().get("decimal", ".")), units[i])
        if width is None or len(s) <= width:
            return s
        if digits:
            digits -= 1
        elif 0 < i < last and round(v) >= 1000:     # 1023 KiB: 1.0 MiB is shorter
            i += 1
            v, digits = n / base ** i, 2
        else:
            return s


def fmt_size(n, mode="auto_binary", width=None, unit=False):
    """``n`` bytes as text, in one of ``SIZE_MODES``:

    ``auto_binary``   ``12.4 MiB``, by 1024 (``units.binary``)
    ``auto_decimal``  ``13.0 MB``, by 1000 (``units.decimal``)
    ``exact_bytes``   ``13,002,342``, grouped as the language does
    ``dynamic``       the exact number where it fits ``width``, else as
                      ``auto_binary``; so too without a ``width``

    ``width`` is the room in a column. An exact number that is wider is
    written as ``auto_binary``; that needs 8 at the most, and decimals go when
    there is less (it always fits 7). ``unit``: the exact number gets its
    "B", for a sentence."""
    if mode not in SIZE_MODES:
        raise ValueError("unknown size mode %r" % (mode,))
    if mode == "exact_bytes" or mode == "dynamic" and width is not None:
        s = fmt_number(int(n))
        if unit:
            s += " " + list("units.binary")[0]
        if width is None or len(s) <= width:
            return s
    return _scaled(n, mode == "auto_decimal", width)


def fmt_size_both(n, mode="auto_binary"):
    """``1.45 GiB (1,556,925,644 B)``: scaled (by 1000 in the mode
    ``auto_decimal``, else by 1024) and exact; one of them where they are the
    same number."""
    s, exact = _scaled(n, mode == "auto_decimal"), fmt_size(n, "exact_bytes", unit=True)
    return exact if n < (1000 if mode == "auto_decimal" else 1024) else "%s (%s)" % (s, exact)


# ``set`` and ``list`` stay module functions (``i18n.set``, ``i18n.list``) but
# are kept out of ``__all__`` so ``from console_ui.i18n import *`` cannot
# shadow the builtins.
__all__ = ["LIB_DIR", "DEFAULT", "ENV_VAR", "add_dir", "load", "ensure_loaded", "detect",
           "on_change", "off_change", "available", "meta", "has", "t", "plural",
           "resolve", "fmt_date", "fmt_time", "fmt_datetime", "date_letters", "fmt_number",
           "fmt_bytes", "SIZE_MODES", "fmt_size", "fmt_size_both", "reset"]


# Names this file used to bind at import time; they resolve on first access
# (``import console_ui`` no longer pays for ``logging``, ``pathlib``,
# ``string``, ``json`` and ``datetime``).
_lazy.install(globals(), {
    "datetime": ("datetime", None),
    "json": ("json", None),
    "logging": ("logging", None),
    "string": ("string", None),
    'Path': ('pathlib', 'Path'),
    "LIB_DIR": lambda: __import__("pathlib").Path(_LIB_DIR_STR),
    "_log": _logger,
    "_Formatter": lambda: _make_formatter(),
    "_FMT": lambda: _make_formatter() and globals()["_FMT"],
})

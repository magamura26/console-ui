"""What a file must be besides its name: size, date and attributes, as a form.

The *facts* are the dict ``ListingSource`` and a search take (``size_min``,
``mtime_max_ns``, ``attrs_set``, ...). ``ask`` shows a form with them, for the
filter of a panel and for a search; ``words`` names the kinds that are set, for
a title; ``valid`` reads them out of a state file.
"""
import datetime
import os
import re
import time

from console_ui import i18n
from console_ui.calendar_model import read_date
from console_ui.dialogs import form_dialog
from console_ui.widgets_files import HIDDEN, LINK

from .. import text

__all__ = ["ask", "fields", "of", "valid", "words"]

_WINDOWS = os.name == "nt"
_NS = 10 ** 9
_DAY = 86400
_UNITS = {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}
_SIZE = re.compile(r"(\d+)(?:[.,](\d+))?\s*([kmgt]?)(?:i?b)?\Z", re.IGNORECASE)
_AGO = re.compile(r"(\d{1,6})\s*([mhdw])\Z", re.IGNORECASE)
_SPAN = {"m": 60, "h": 3600, "d": _DAY, "w": 7 * _DAY}
#: The attributes of the form: (name, the option of the engine, the bits, does
#: "yes" mean that they are set?). Unix knows "read only" as no right to write.
_BITS = (("hidden", "flags", HIDDEN, True), ("link", "flags", LINK, True)) + (
    (("readonly", "attrs", 0x1, True), ("system", "attrs", 0x4, True),
     ("archive", "attrs", 0x20, True)) if _WINDOWS else
    (("readonly", "mode", 0o200, False), ("executable", "mode", 0o100, True)))
#: The largest number the engine has room for.
_MOST = 2 ** 63 - 1
_KEYS = ("size_min", "size_max", "mtime_min_ns", "mtime_max_ns", "attrs_set", "attrs_clear",
         "mode_set", "mode_clear", "flags_set", "flags_clear")


def valid(data):
    """The facts in ``data``, which comes out of a file; None when there are
    none."""
    if not isinstance(data, dict):
        return None
    out = {}
    for key in _KEYS:
        value = data.get(key)
        low = -_MOST if key.startswith("mtime") else 0
        high = _MOST if key[:4] in ("size", "mtim") else 0xffff
        if type(value) is int and low <= value <= high:
            out[key] = value
    return out or None


def words(facts):
    """The kinds of facts that are set, "" for none: "size, date"."""
    said = [text.t("facts." + name) for name, start in (
        ("size", ("size_",)), ("date", ("mtime_",)), ("attributes", ("attrs_", "mode_", "flags_")))
        if any(key.startswith(start) for key in facts or ())]
    return ", ".join(said)


# ---------------------------------------------------------------------------
# between the facts and what the user types
# ---------------------------------------------------------------------------

def _size(said):
    found = _SIZE.match(said)
    if found is None:
        raise ValueError(text.t("facts.bad_size", text=said))
    whole, part, unit = found.groups()
    by = _UNITS[unit.lower()]
    value = int(whole) * by + (int(part) * by // 10 ** len(part) if part else 0)
    if value > _MOST:
        raise ValueError(text.t("facts.bad_size", text=said))
    return value


def _size_field(value):
    """What the field of a size holds, for the user to edit: ``_size`` reads
    exactly ``value`` out of it. No display of a size (``ui.sizes``)."""
    if value is None:
        return ""
    for unit in "tgmk":
        by = _UNITS[unit]
        if value and value % by == 0:
            return "%d%s" % (value // by, unit)
    return str(value)


def _to_the_second(said):
    """The time a text names with its seconds, or None."""
    return read_date(said, i18n.t("fmt.date"), "seconds") if said.count(":") == 2 else None


def _other_date(said):
    """What a date field takes besides a day and a day with hours and minutes:
    how long ago ("7d"), and a time to the second. Both stay as typed."""
    return _AGO.match(said) is not None or _to_the_second(said) is not None


def _date(said, end):
    """The ns a date names: a day (with ``end`` its last moment), a day with a
    time, or how long ago ("7d"). ``said`` is what the field of the form gives,
    a date or a text."""
    ago = _AGO.match(said) if isinstance(said, str) else None
    try:
        if ago is not None:
            return int((time.time() - int(ago.group(1)) * _SPAN[ago.group(2).lower()]) * _NS)
        step = datetime.timedelta(minutes=1)
        if isinstance(said, str):
            day = _to_the_second(said)
            if day is not None:
                step = datetime.timedelta(seconds=1)
            else:
                day = read_date(said, i18n.t("fmt.date"), "minutes")
        else:
            day = said
        if day is not None:
            if not isinstance(day, datetime.datetime):
                day, step = datetime.datetime(day.year, day.month, day.day), datetime.timedelta(days=1)
            return int((day + step).timestamp()) * _NS - 1 if end else int(day.timestamp()) * _NS
    except (OverflowError, OSError, ValueError):
        pass
    raise ValueError(text.t("facts.bad_date", text=said))


def _date_text(ns, end):
    if ns is None:
        return ""
    try:
        at = datetime.datetime.fromtimestamp((ns + 1 if end else ns) // _NS)
        if end:                         # the last moment of a day, of a minute or of a second
            if (at.hour, at.minute, at.second) == (0, 0, 0):
                return (at - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            at -= datetime.timedelta(minutes=1) if at.second == 0 else datetime.timedelta(seconds=1)
            return at.strftime("%Y-%m-%d %H:%M" + ("" if (ns + 1) // _NS % 60 == 0 else ":%S"))
        return at.strftime("%Y-%m-%d" + ("" if (at.hour, at.minute, at.second) == (0, 0, 0) else
                                         " %H:%M:%S" if at.second else " %H:%M"))
    except (OverflowError, OSError, ValueError):
        return ""


def fields(facts):
    """The fields of a form for ``facts``."""
    facts = facts or {}

    def line(name, value):
        return {"id": name, "kind": "text", "label": text.t("facts." + name), "value": value}

    def date(name, value):
        return dict(line(name, value), kind="date", time="minutes", parse=_other_date)

    out = [line("size_min", _size_field(facts.get("size_min"))),
           line("size_max", _size_field(facts.get("size_max"))),
           date("date_min", _date_text(facts.get("mtime_min_ns"), False)),
           date("date_max", _date_text(facts.get("mtime_max_ns"), True))]
    for name, option, bits, means in _BITS:
        value = "any"
        for end, says in (("_set", means), ("_clear", not means)):
            if facts.get(option + end, 0) & bits:
                value = "yes" if says else "no"
        out.append({"id": name, "kind": "radio", "label": text.t("facts." + name), "value": value,
                    "choices": [(v, text.t("facts.value." + v)) for v in ("any", "yes", "no")]})
    out.append({"kind": "label", "label": text.t("facts.about", form=i18n.date_letters())})
    return out


def of(got):
    """The facts of a form that was filled in, None for none. ``ValueError``
    with a sentence for what is no size and no date."""
    out = {}
    for key, name, read in (
            ("size_min", "size_min", _size), ("size_max", "size_max", _size),
            ("mtime_min_ns", "date_min", lambda said: _date(said, False)),
            ("mtime_max_ns", "date_max", lambda said: _date(said, True))):
        said = got[name]
        if isinstance(said, str):
            said = said.strip()
        if said:
            out[key] = read(said)
    for low, high in (("size_min", "size_max"), ("mtime_min_ns", "mtime_max_ns")):
        if low in out and high in out and out[low] > out[high]:
            raise ValueError(text.t("facts.crossed"))
    for name, option, bits, means in _BITS:
        if got[name] != "any":
            key = option + ("_set" if (got[name] == "yes") == means else "_clear")
            out[key] = out.get(key, 0) | bits
    return out or None


def ask(app, title, facts, more=(), wrong=None):
    """The form: the values of all fields with the facts as "facts", or None
    when it was left. ``more``: fields before those of the facts; ``wrong(got)``
    may refuse them with a sentence."""
    def check(got):
        try:
            of(got)
        except ValueError as e:
            return str(e)
        return None if wrong is None else wrong(got)

    got = form_dialog(app, title, list(more) + fields(facts), validate=check)
    if got is not None:
        got["facts"] = of(got)
    return got

"""
calendar_model.py — pure, stdlib-only date/calendar helpers for the DatePicker
widget and its popup_calendar overlay.

These functions are intentionally free of any I/O, terminal state, or wall-clock
reads (``cal_move`` takes ``today`` as a parameter) so they can be unit-tested
headlessly on any platform without stubbing termios/tty — importing this module
pulls in only ``calendar``, ``datetime`` and ``re`` from the standard library.
"""
import calendar
import datetime
import re


def cal_grid(year, month):
    """Weeks matrix for (year, month) as a list of week-rows, each a list of
    7 ints. Days outside the month are 0. Monday-first, matching stdlib
    ``calendar.monthcalendar`` (calendar's default first weekday)."""
    return calendar.monthcalendar(year, month)


def _add_month(d, delta):
    """Return ``d`` shifted by ``delta`` whole months, clamping the day to the
    last valid day of the target month (e.g. Jan 31 + 1 month -> Feb 28/29)."""
    m0 = d.month - 1 + delta
    year = d.year + m0 // 12
    month = m0 % 12 + 1
    if year < datetime.MINYEAR:
        return datetime.date.min
    if year > datetime.MAXYEAR:
        return datetime.date.max
    last = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(d.day, last))


def _add_days(d, n):
    """``d + n`` days, clamped to ``date.min`` / ``date.max``."""
    o = d.toordinal() + n
    return datetime.date.fromordinal(
        max(datetime.date.min.toordinal(), min(datetime.date.max.toordinal(), o)))


def cal_move(date, key, today=None):
    """Apply a navigation key to ``date`` and return a NEW ``datetime.date``.

    LEFT/RIGHT move by -1/+1 day, UP/DOWN by -7/+7 days, PGUP/PGDN by -1/+1
    month (day clamped to the target month's length), HOME jumps to ``today``.
    Any other key returns ``date`` unchanged.

    Pure and deterministic: ``today`` is passed in rather than read from the
    clock; when ``key == "HOME"`` and ``today`` is None, ``date`` itself is
    returned (no ``datetime.now()`` call here). Results are clamped to
    ``date.min`` / ``date.max``, so navigation is a no-op at the edges
    instead of raising OverflowError."""
    if key == "LEFT":
        return _add_days(date, -1)
    if key == "RIGHT":
        return _add_days(date, 1)
    if key == "UP":
        return _add_days(date, -7)
    if key == "DOWN":
        return _add_days(date, 7)
    if key == "PGUP":
        return _add_month(date, -1)
    if key == "PGDN":
        return _add_month(date, 1)
    if key == "HOME":
        return today if today is not None else date
    return date


# ---------------------------------------------------------------------------
# a date as text
# ---------------------------------------------------------------------------
_SEP = r"\s*[-./\s]\s*"
_TYPED = re.compile(r"([0-9]{1,4})" + _SEP + r"([0-9]{1,2})" + _SEP + r"([0-9]{1,4})\.?"
                    r"(?:(?:\s+|T)([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?)?\Z")
#: Longer than any date somebody types: not looked at.
_LONGEST = 64


def _order(form):
    """``"dmY"`` for ``"%d.%m.%Y"``; "" for a form that is not made of a year,
    a month and a day in numbers."""
    order = "".join(re.findall("%([Ymd])", form))
    rest = re.sub(r"%[Ymd]|[-./\s]", "", form)
    return order if not rest and sorted(order) == ["Y", "d", "m"] else ""


def read_date(text, form="%Y-%m-%d", time=None):
    """The ``datetime.date`` a typed ``text`` names, or None.

    ``form`` is the strftime pattern the date is written in, and says in which
    order the numbers stand. ``-``, ``/``, ``.`` and blanks separate them,
    whichever of them the form has. A first number of four digits is a year in
    every form: ``2026-12-30`` is always read. Two digits are a year where the
    form has the year last (``69`` to ``99`` are 19xx, as in ``strptime``).
    Nothing is guessed: a form that begins with the year refuses
    ``03/04/2026``, and a date without a year is none.

    ``time`` (``"minutes"`` or ``"seconds"``) allows a clock behind the day,
    ``14:05``, with ``"seconds"`` also ``14:05:09``; the answer is a
    ``datetime.datetime`` then, and still a ``date`` for a day alone."""
    text = text.strip()
    if len(text) > _LONGEST:
        return None
    order = _order(form)
    if not order:
        for more in ("",) + ((" %H:%M",) if time else ()) + (
                (" %H:%M:%S",) if time == "seconds" else ()):
            try:
                at = datetime.datetime.strptime(text, form + more)
            except ValueError:
                continue
            return at if more else at.date()
    found = _TYPED.match(text)
    if found is None:
        return None
    first, hour, minute, second = found.group(1, 4, 5, 6)
    if hour and not time or second and time != "seconds":
        return None
    if len(first) == 4:
        order = "Ymd"
    elif order[:1] in ("", "Y"):
        return None
    said = dict(zip(order, found.group(1, 2, 3)))
    if len(said["Y"]) not in (2, 4) or len(said["m"]) > 2 or len(said["d"]) > 2:
        return None
    year = int(said["Y"])
    if len(said["Y"]) == 2:
        year += 1900 if year > 68 else 2000
    try:
        day = datetime.date(year, int(said["m"]), int(said["d"]))
        if hour is None:
            return day
        return datetime.datetime.combine(
            day, datetime.time(int(hour), int(minute), int(second or 0)))
    except ValueError:
        return None


def write_date(d, form="%Y-%m-%d", time=None):
    """``d`` as ``read_date`` reads it: in the strftime pattern ``form``, with
    ``time`` and for a ``datetime`` with its clock behind it."""
    # strftime writes the year 99 as "99" on some systems
    text = d.strftime(form.replace("%Y", "%04d" % d.year))
    if time and isinstance(d, datetime.datetime):
        text += d.strftime(" %H:%M:%S" if time == "seconds" else " %H:%M")
    return text

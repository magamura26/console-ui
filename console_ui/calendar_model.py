"""
calendar_model.py — pure, stdlib-only date/calendar helpers for the DatePicker
widget and its popup_calendar overlay.

These functions are intentionally free of any I/O, terminal state, or wall-clock
reads (``cal_move`` takes ``today`` as a parameter) so they can be unit-tested
headlessly on any platform without stubbing termios/tty — importing this module
pulls in only ``calendar`` and ``datetime`` from the standard library.
"""
import calendar
import datetime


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

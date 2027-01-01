"""How ConNAV writes a number of bytes: one mode for all of it.

``mode`` is the setting ``size_display_mode`` (``features.sizes`` reads and
changes it), one of ``i18n.SIZE_MODES``. The panels have it as the
``size_mode`` of their lists; everything else that shows a size calls ``said``,
or ``cell`` for a column. What the user types and gets back in a field is
another thing: ``ui.facts``.
"""
from console_ui import i18n

__all__ = ["MODES", "both", "cell", "said"]

MODES = i18n.SIZE_MODES
mode = MODES[0]


def said(size):
    """``size`` in a sentence or a row, with its unit."""
    return i18n.fmt_size(size, mode, unit=True)


def cell(size, width):
    """``size`` for a column of ``width``."""
    return i18n.fmt_size(size, mode, width)


def both(size):
    """``size`` scaled and exact: "1.45 GiB (1,556,925,644 B)"."""
    return i18n.fmt_size_both(size, mode)

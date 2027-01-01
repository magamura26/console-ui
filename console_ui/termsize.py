"""
termsize.py - the terminal size, without importing ``shutil``.

``get_terminal_size(fallback)`` returns what ``shutil.get_terminal_size``
returns, step for step: the ``COLUMNS`` and ``LINES`` environment variables
win when they hold a positive integer, the missing dimension comes from
``os.get_terminal_size`` on the descriptor of the process's real stdout
(``sys.__stdout__``), and a failed query or a zero answer falls back to
*fallback*. The result is an ``os.terminal_size`` named tuple. The
``shutil`` meant is the one of Python 3.14: an older one (Python 3.9) hands
a zero answer on, and this module takes the fallback there too.

``shutil`` pulls in ``fnmatch``, ``bz2``, ``lzma`` and ``zstd`` (about 30 ms
of start-up on a slow disk) for this one function; ``console_ui`` calls this
module instead. A test that needs a fixed size patches
``console_ui.termsize.get_terminal_size``; ``console_ui.testing`` does so for
every headless run.
"""
import os
import sys

__all__ = ["get_terminal_size", "cell_pixels"]


def get_terminal_size(fallback=(80, 24)):
    """``os.terminal_size((columns, lines))`` for the controlling terminal."""
    try:
        columns = int(os.environ["COLUMNS"])
    except (KeyError, ValueError):
        columns = 0

    try:
        lines = int(os.environ["LINES"])
    except (KeyError, ValueError):
        lines = 0

    if columns <= 0 or lines <= 0:
        try:
            size = os.get_terminal_size(sys.__stdout__.fileno())
        except (AttributeError, ValueError, OSError):
            # stdout is None (pythonw), closed, detached, or not a terminal
            size = os.terminal_size(fallback)
        if columns <= 0:
            columns = size.columns or fallback[0]
        if lines <= 0:
            lines = size.lines or fallback[1]

    return os.terminal_size((columns, lines))


def cell_pixels():
    """``(width, height)`` of a character cell in pixels, or None where the
    terminal does not tell: POSIX asks the tty for its window size, which
    holds the pixels too (many terminals leave them 0); Windows has no such
    number."""
    try:
        import fcntl
        import struct
        import termios
        rows, cols, w, h = struct.unpack("HHHH", fcntl.ioctl(
            sys.__stdout__.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
    except (ImportError, AttributeError, ValueError, OSError):
        return None
    if not rows or not cols or w < cols * 2 or h < rows * 2:
        return None
    return w // cols, h // rows

"""
widgets_shell.py -- a live shell (or any program) in a widget, on Linux and
on Windows.

    term = ShellTerminal(app, w=80, h=24, on_exit=lambda status: ...)
    app.add(term.view)              # or Window("sh", "Shell", term.view, raw=True)
    app.key_capture = term.view.capture     # focused, it gets Tab and Ctrl+C too
    ...
    term.close()                    # hang up; call it before the app ends

``ShellTerminal`` is not modal: the app goes on, and any number of them run
side by side. On POSIX the program runs on a PTY
(``widgets_localterm.LocalTerminal``), on Windows in a pseudoconsole (ConPTY,
Windows 10 version 1809 or later). ``App.shell_window`` is one of these in a
modal window.

``view`` is a ``TerminalView``: scrollback, selection and copy mode are its
own (Shift+PgUp and the wheel scroll back, see ``widgets_term``). The size of
the view is the size of the terminal; a layout that resizes the view resizes
the program's screen with it.

Call everything here on the app's loop thread; the callbacks run there too.

What differs on Windows
-----------------------
* ``argv`` defaults to ``%COMSPEC%`` (cmd.exe).
* A bare program name is looked for in the absolute directories of PATH (the
  one in ``env``, else this process's) and nowhere else: not in the current
  directory, where Windows itself would look before PATH. Without an extension it
  gets those of PATHEXT that can be started (.com, .exe, .bat, .cmd). A
  relative name with a directory (``.\\tool.exe``) is taken from ``cwd``. The
  program receives its full path as ``argv[0]``. This is about starting the
  program: a cmd.exe that runs here still looks in its current directory
  first for what is typed into it, unless its environment has
  ``NoDefaultCurrentDirectoryInExePath``.
* A .bat or .cmd file is run by the cmd.exe of the system directory.
* ``argv`` becomes one command line by the rules of
  ``subprocess.list2cmdline``. When ``argv[0]`` is cmd.exe or a .bat or .cmd
  file, cmd reads that line again, and its own characters (``& | < > ^ %``)
  in later elements are NOT escaped: never pass a file name, or any other
  text that is not yours, through ``cmd /c`` or to a batch file.
* With ``env`` the current directories of the other drives (the hidden
  ``=C:`` variables) are not passed on, as with ``subprocess.Popen(env=...)``.
* ``TERM`` and ``COLORTERM`` are not set for the program; pass them in
  ``env`` when a program wants them. ``CONUI_GRAPHICS=cells`` is set, as on
  POSIX: no sixel or kitty picture gets through the emulator.
* A status is the unsigned exit code (no negative signal numbers); a program
  that had to be terminated after ``close()`` has status 1.
* An exit is reported when the program's output has ended, at most one second
  after the program did; output that arrives later is discarded.
* When this process ends without ``close()``, the program ends with it, and so
  does everything it started. After ``close()``, or once the program has
  exited, a window it had opened stays.
* The pseudoconsole reports a first title of its own, the path of the
  program, before the program sets one.
* A synchronized update (mode 2026) is not held back: the pseudoconsole
  sends its marks apart from the text they enclose.
"""
import os

from .widgets_localterm import LocalTerminal

__all__ = ["ShellTerminal"]


class ShellTerminal(object):
    """One program in a terminal, drawn by ``view`` (see the module text).

    ``argv`` defaults to the user's shell; it is a list, never a command line
    (on Windows see the warning about ``cmd /c`` in the module text).
    ``x, y, w, h`` place the view and
    give the first size. ``cwd`` is the program's directory, None keeps this
    process's. ``env`` is a mapping added to the program's environment (None
    as a value removes the variable). ``on_exit`` is called once with
    ``status`` when the program ends by itself, not after ``close()``;
    ``on_title`` with each new window title. ``history_limit`` is the number
    of lines kept for scrolling back. A program that cannot start raises
    ``OSError`` here.

    When the program ends, its last output and a line ``[exited N]`` stay on
    the view and can be scrolled and copied."""

    def __init__(self, app, argv=None, *, x=0, y=0, w=80, h=24, cwd=None, env=None,
                 on_exit=None, on_title=None, history_limit=10000):
        factory = LocalTerminal
        if os.name == "nt":
            from ._conpty import WindowsShell
            factory = WindowsShell
        self._term = factory(app, argv, x=x, y=y, w=w, h=h, cwd=cwd, env=env,
                             on_exit=on_exit, on_title=on_title,
                             history_limit=history_limit)

    @property
    def view(self):
        """The ``TerminalView`` to add to an app or to put in a window."""
        return self._term.view

    @property
    def status(self):
        """The exit code, None while the program runs. After ``close()`` it
        is set once the program is gone."""
        return self._term.status

    @property
    def running(self):
        """True until the program has exited or ``close()`` was called."""
        return self._term.running

    @property
    def title(self):
        """The window title the program set, "" until there is one."""
        return self._term.title

    @property
    def error(self):
        """None, or why the terminal failed and closed itself."""
        return self._term.error

    @property
    def dropped(self):
        """Bytes of input refused because the queue was full, those of keys
        and pastes that came through the view included."""
        return self._term.dropped

    def write(self, data):
        """Send raw input to the program (bytes, or text as UTF-8). Never
        blocks: what it does not read yet waits in a queue of 1 MiB. True
        when all of ``data`` was taken; False when none of it was, because
        it does not fit the queue or the program is gone."""
        return self._term.write(data)

    def send_key(self, name):
        """Type a key by name (``"ENTER"``, ``"CTRL_C"``, ``"UP"``, ...).
        Returns what ``write`` returns."""
        return self._term.send_key(name)

    def paste(self, text):
        """Paste ``text`` (bracketed when the program asked for it). Returns
        what ``write`` returns: a text over 1 MiB is refused whole."""
        return self._term.paste(text)

    def alone(self):
        """Windows: does the program run with nothing that it, or a program
        of its own, has started? A window program counts as well, for as long
        as it is open; one that was started outside the job of the terminal
        (``CREATE_BREAKAWAY_FROM_JOB``) does not. None when this cannot be
        told: the program has ended, there is no job, or this is POSIX, where
        ``os.tcgetpgrp`` names the foreground group."""
        return self._term.alone()

    def drain(self):
        """Give the emulator now what the program has written and nobody has
        read yet, without waiting for the loop. For an app that has to know
        whether something came."""
        self._term.drain()

    def resize(self, cols, rows):
        """Set the size now, before the next draw. The view decides the size
        at every draw, so a caller that places the view by hand sets its
        ``w`` and ``h`` as well."""
        self._term.resize(cols, rows)

    def close(self):
        """Hang up and let the program end; safe to call again. The view
        keeps what it shows and takes no more input."""
        self._term.close()

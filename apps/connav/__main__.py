"""``python -m connav`` (``python -m apps.connav`` from the checkout), and the
``connav`` command of the installed package.

Everything this module writes goes to a terminal that is not console_ui's
screen, so every line passes ``text.shown``: a file name, a path, a word of
the command line or a text of the engine never reaches the terminal as a
control sequence."""
import argparse
import os
import sys
import time

if not __package__:
    # "python apps/connav" from the checkout, whatever the working directory
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from apps.connav import __version__, text
    from apps.connav.core import engine
else:
    from . import __version__, text
    from .core import engine

#: Seconds the look for leftover part files may take at the start.
LEFTOVER_SECONDS = 2.0
#: Part files named at the start, at the most.
LEFTOVER_LINES = 50


def _write(stream, said):
    """Write ``said`` (escaped already) on a console of any encoding."""
    enc = getattr(stream, "encoding", None) or "utf-8"
    stream.write(said.encode(enc, "backslashreplace").decode(enc))


def _say(stream, line):
    """Print one line that may hold any file name: escaped (``text.shown``),
    on a console of any encoding."""
    _write(stream, text.shown(line) + "\n")


class _Parser(argparse.ArgumentParser):
    """An ``ArgumentParser`` whose every message is escaped: its errors
    repeat words of the command line, and its version line holds a text of
    the engine."""

    def _print_message(self, message, file=None):
        # the one place argparse writes from (help, usage, errors, version)
        if message:
            try:
                _write(file if file is not None else sys.stderr, text.shown(message, lines=True))
            except (AttributeError, OSError):
                pass


def _parser(**kw):
    try:
        # Python 3.14 colours its help with control sequences of its own,
        # which the escaping would spell out
        return _Parser(color=False, **kw)
    except TypeError:
        return _Parser(**kw)


def leftovers(folders, eng=None, seconds=LEFTOVER_SECONDS):
    """The lines that name what jobs that did not finish left in
    ``folders`` (location texts), in the folders themselves, not below
    them: part files, and entries a replace left under another name, each
    with what it is. An empty list when there are none. When a folder did not
    answer in ``seconds`` the search is given up, and a line says that it
    was not complete, also when nothing was found. Nothing is removed and
    nothing is asked: the lines say what is there. Waits ``seconds`` at
    the most, in all."""
    if __package__:
        from .core import jobs
    else:
        from apps.connav.core import jobs
    t = text.t
    found, complete, in_time = jobs.Jobs(eng).leftover_search(list(dict.fromkeys(folders)),
                                                               recursive=False, seconds=seconds)
    if not found:
        return [] if in_time else [t("cli.leftover.incomplete")]
    lines = [t("cli.leftover")]
    for path, size, mtime, form in found[:LEFTOVER_LINES]:
        key = "cli.leftover." + (form if form in jobs.LEFTOVER_FORMS else "part")
        if size is None and form in ("old", "new"):
            key += ".folder"            # a folder has no size, and says so by that
        lines.append(t(key, path=path, size=0 if size is None else size, time=_when(mtime)))
    if not complete or len(found) > LEFTOVER_LINES:
        lines.append(t("cli.leftover.more"))
    return lines


def _when(ns):
    """A time in ns as text, "?" for None and for one no clock can show."""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ns // 10 ** 9))
    except (OverflowError, OSError, TypeError, ValueError):
        return "?"


def main(argv=None):
    """Run ConNAV; the exit code. Without the file engine: one message that
    names the build script, and 2."""
    try:
        core = engine.load()
    except engine.EngineMissing as e:
        _say(sys.stderr, str(e))
        return 2
    t = text.t
    parser = _parser(prog="connav", description=t("cli.description"))
    parser.add_argument("left", nargs="?", help=t("cli.left"))
    parser.add_argument("right", nargs="?", help=t("cli.right"))
    parser.add_argument("--desk", action="store_true", help=t("cli.desk"))
    parser.add_argument("--layout", metavar="NAME", help=t("cli.layout"))
    parser.add_argument("--version", action="version",
                        version=t("cli.version", version=__version__, engine=core.__version__,
                                  abi=core.ENGINE_ABI))
    args = parser.parse_args(argv)
    here = core.loc_local(os.getcwd())
    folders = []                        # None: not named, the screen has its own
    for given in (args.left, args.right):
        if given is None:
            folders.append(None)
            continue
        try:
            folders.append(core.loc_resolve(here, given))
        except core.EngineError as e:
            _say(sys.stderr, t("cli.bad_folder", text=given, error=text.error(e.code)))
            return 2
        except UnicodeError:
            # a text the file system encoding cannot hold names no folder
            _say(sys.stderr, t("cli.bad_folder", text=given, error=text.error("invalid-name")))
            return 2
    if not _terminal():
        return _without_screen(core, folders[0] or here, folders[1] or folders[0] or here)
    if args.layout is not None:
        if __package__:
            from .core import layouts
        else:
            from apps.connav.core import layouts
        if not layouts.known(args.layout):
            _say(sys.stderr, "connav: " + t("layout.none", name=args.layout))
            return 2
    if __package__:
        from .app import ConnavApp
    else:
        from apps.connav.app import ConnavApp
    app = ConnavApp(folders[0], folders[1], here, look=leftovers, desk=args.desk,
                    layout=args.layout)
    app.saving = lambda: _say(sys.stderr, t("state.saving"))
    try:
        app.run()
    finally:
        app.close()
    if app.ended_by is not None:
        return 128 + app.ended_by       # the terminal may be gone: nothing to say
    for line in app.leftover_lines:
        _say(sys.stdout, line)
    for why in app.save_errors:
        _say(sys.stderr, t("cli.not_saved", why=why))
    return 0


def _terminal():
    """Can a screen be shown and typed at?"""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _without_screen(core, left, right):
    """The output of a run whose input or output is no terminal (a pipe, a
    script): the folders, and what jobs left in them."""
    _say(sys.stdout, text.t("cli.no_screen", version=__version__, left=left, right=right))
    try:
        for line in leftovers([left, right]):
            _say(sys.stdout, line)
    except core.EngineError:
        pass                            # the look is a service; the run goes on without it
    return 0


if __name__ == "__main__":
    sys.exit(main())

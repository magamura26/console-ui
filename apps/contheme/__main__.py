"""Command line of ConTheme.

    contheme [THEME_OR_FILE] [--out DIR] [--new KEY --from THEME]
    contheme --check FILE
    contheme --list

``--check`` prints the findings of a theme file: exit 0 without an ERROR,
1 with one, 2 when the file does not load. ``--list`` prints key, name and
folder of every theme. Neither draws a screen.
"""
import argparse
import os
import sys

if not __package__:
    # Support "python ." from the application's folder without changing the
    # working directory.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from apps.contheme import model
    from apps.contheme.text import t
else:
    from . import model
    from .text import t

from console_ui import config, themes  # noqa: E402

#: The theme opened when none is named and the config file names none.
DEFAULT_THEME = "syard"


def _parser():
    p = argparse.ArgumentParser(prog=t("cli.prog"), description=t("cli.description"))
    p.add_argument("theme", nargs="?", metavar="THEME_OR_FILE", help=t("cli.theme"))
    p.add_argument("--out", metavar="DIR", help=t("cli.out"))
    p.add_argument("--new", metavar="KEY", help=t("cli.new"))
    p.add_argument("--from", dest="base", metavar="THEME", help=t("cli.from"))
    p.add_argument("--check", metavar="FILE", help=t("cli.check"))
    p.add_argument("--list", action="store_true", help=t("cli.list"))
    return p


def check(path, out=None):
    """Print the findings of the theme file ``path``; return the exit code:
    0 without an ERROR, 1 with one, 2 when the file does not load."""
    out = out or sys.stdout
    try:
        draft = model.Draft.from_file(path)
    except (ValueError, OSError) as e:
        print(str(e), file=out)
        return 2
    found = draft.findings()
    for line in found:
        print(line, file=out)
    if not found:
        print(t("cli.no_findings"), file=out)
    return 1 if any(f.startswith("ERROR: ") for f in found) else 0


def list_themes(out=None):
    """Print key, name and folder of every theme of ``themes.THEMES``."""
    out = out or sys.stdout
    for key in list(themes.THEMES):
        if key.startswith("_"):
            continue
        path = model._theme_path(key)
        folder = os.path.dirname(path) if path else "-"
        try:
            name = themes.THEMES[key]["name"]
        except (ValueError, OSError) as e:
            name = t("cli.broken", error=e)
        print("%-20s %-28s %s" % (key, name, folder), file=out)
    return 0


def start_draft(args):
    """The draft the screen opens with, from the arguments; ValueError with
    a message for the user."""
    if args.new:
        if not args.base:
            raise ValueError(t("cli.new_needs_from"))
        return model.Draft.new(args.new, args.new, args.base)
    what = args.theme
    if what is None:
        what = config.load().get("theme")
        if not isinstance(what, str) or what not in themes.THEMES:
            what = DEFAULT_THEME
    if os.path.isfile(what):
        return model.Draft.from_file(what)
    if what in themes.THEMES:
        return model.Draft.from_theme(what)
    raise ValueError(t("cli.unknown", what=what))


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.list:
        return list_themes()
    if args.check:
        return check(args.check)
    try:
        draft = start_draft(args)
    except (ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if __package__:
        from .app import ThemeBuilder
    else:
        from apps.contheme.app import ThemeBuilder
    app = ThemeBuilder(draft, out=args.out)
    try:
        app.run()
    except OSError as e:
        print(t("cli.console", error=e), file=sys.stderr)
        return 1
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

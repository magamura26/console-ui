"""
demo: the consoleUI demo as a package. ``python demo_<major>_<minor>.py`` at
the repo root runs ``main()``.

    import demo
    app = demo.build(100, 30, static=True)   # headless: built, not running
    demo.main(["--page", "layout"])          # build and run

Layout: ``app.py`` (DemoApp), ``registry.py`` (the pages, found by scanning
``features/``, ``usecases/`` and ``lab/``), ``nav.py`` (menu bar, keys,
command palette), ``home.py`` (the main menu), ``kit/`` (shared pieces),
``i18n/<page id>/<code>.json`` (strings).

Command line (``main``): ``--page ID`` opens a page first, ``--theme KEY``
picks the theme, ``--list`` prints the pages, ``--check`` builds every page
headless and reports, ``--tour`` starts the tour, ``--record PATH`` writes the
tour to PATH as an asciicast without opening the UI, ``--no-saver`` runs
without the screensaver (``demo/saver.py``).
"""
import argparse
import os
import sys

from console_ui.pages import PageManager

from . import nav, registry, saver
from .app import DEMO_LANGS, DemoApp
from .home import HomePage
from .kit import fx, tape

__all__ = ["DEMO_LANGS", "DemoApp", "build", "main", "nav", "registry"]

# build() has a parameter called registry; the module keeps this name there.
_registry = registry


def build(cols=None, rows=None, static=False, page=None, registry=None, recording=False):
    """Build the demo without running it and return the ``DemoApp``.

    ``cols`` / ``rows``  screen size; None reads the terminal
    ``static``           True freezes the clock, for stable first frames
    ``recording``        ``DemoApp.recording``. An app that shows another
                         demo inside itself hands its own value on, so a
                         recording stays the same down to its thumbnails
    ``page``             id of the page to open on top of Home (KeyError
                         when the registry has no such page)
    ``registry``         a ``demo.registry.Registry`` to use in place of the
                         discovered one (tests, made-up pages)

    The app carries ``pm`` (PageManager), ``registry``, ``home``, ``nav``
    (menu bar, keys, Esc; see ``demo/nav.py``), ``saver`` (the
    screensaver; ``app.idle_seconds = None`` turns it off) and ``fx`` (the
    frame-effects host, ``demo/kit/fx.py``; it takes no hook until an effect
    plays)."""
    reg = _registry.discover() if registry is None else registry
    app = DemoApp(cols=cols, rows=rows, static=static, recording=recording)
    app.registry = reg
    app.pm = PageManager(app)
    app.home = HomePage()
    nav.install(app)
    saver.install(app)
    fx.install(app)
    app.pm.goto(app.home)
    if page is not None and page != nav.HOME:
        app.open(page)
    # After the first mount: a transition repaints at once, which must not
    # happen before run() has the terminal. A static app never animates.
    if not static:
        app.page_transition = "dissolve"
    return app


def _say(line):
    """Print one line, whatever the console's encoding can show of it."""
    try:
        print(line)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(enc, "replace").decode(enc))


def _record(path, theme=None):
    """``--record``: write the tour to ``path`` and print one line about
    it. True when the tour ran to its end without a step raising."""
    from . import tour

    info = tour.record_cast(path, theme=theme)
    mins, secs = divmod(int(round(info["seconds"])), 60)
    _say("%s  %d:%02d  %d pages  %d bytes" % (info["path"], mins, secs,
                                             len(set(info["pages"]) - {nav.HOME}),
                                             info["bytes"]))
    for step, error in info["errors"]:
        _say("  %r: %s: %s" % (step, type(error).__name__, error))
    return bool(info["ended"]) and not info["errors"]


def _prog_name():
    """The name ``--help`` and errors show: the launcher's file name
    (``run_demo.py``) when the demo was started from a ``.py`` file, else
    ``demo``."""
    name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if name.endswith(".py") and name != "__main__.py":
        return name
    return "demo"


def main(argv=None, prog=None):
    """Build the demo from the command line and run it.

    ``prog`` is the name usage and errors show; None takes it from
    ``sys.argv[0]`` (see ``_prog_name``). ``--list``, ``--check`` and
    ``--record`` do not run it: they print and leave through ``SystemExit``
    (0; 1 when ``--check`` found a page that raises or the recorded tour did
    not reach its end). An unknown ``--theme`` or ``--page`` leaves with 2."""
    ap = argparse.ArgumentParser(prog=prog or _prog_name(), description="The consoleUI demo.")
    ap.add_argument("--page", default=None, metavar="ID", help="open this page first")
    ap.add_argument("--theme", default=None, metavar="KEY", help="start in this theme")
    ap.add_argument("--list", action="store_true",
                    help="print 'id  section  title' for every page and exit")
    ap.add_argument("--check", action="store_true",
                    help="build every page headless at %s, print one line per page, "
                         "exit 1 if any raises"
                         % " and ".join("%dx%d" % s for s in nav.CHECK_SIZES))
    ap.add_argument("--tour", action="store_true", help="start the tour")
    ap.add_argument("--record", default=None, metavar="PATH",
                    help="play the tour headless, write it to PATH as an asciicast v2 "
                         "file (PATH is overwritten) and exit")
    ap.add_argument("--no-saver", action="store_true",
                    help="no screensaver (it starts after %d idle seconds)"
                         % DemoApp.idle_seconds)
    ap.add_argument("--no-cap", action="store_true",
                    help="no frame-rate limit: animations paint as fast as they can "
                         "(for comparing backends; also in the menu)")
    ap.add_argument("--fps", action="store_true", help="show the FPS counter")
    args = ap.parse_args(argv)
    if args.theme is not None and args.theme not in nav.theme_keys():
        ap.error("no theme %r; the themes are: %s" % (args.theme, ", ".join(nav.theme_keys())))
    if args.list:
        for line in nav.list_lines():
            _say(line)
        raise SystemExit(0)
    if args.check:
        raise SystemExit(1 if nav.check(out=_say) else 0)
    if args.record is not None:
        raise SystemExit(0 if _record(args.record, args.theme) else 1)
    if args.page not in (None, nav.HOME) and args.page not in _registry.discover():
        ap.error("no page with id %r (see --list)" % args.page)
    app = build(page=args.page)
    tape.install(app)                       # the session records itself (Rewind)
    if args.no_saver:
        app.idle_seconds = None
    if args.no_cap:
        app.uncapped = True
    if args.fps:
        app.show_fps = True
    if args.theme is not None:
        app.set_theme(args.theme)
    if args.tour:
        app.nav.tour("play")
    app.run()

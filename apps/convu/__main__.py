import argparse
import sys

if not __package__:
    # Support "python . file" from the checkout without changing the working directory.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from apps.convu.app import ViewerApp
    from apps.convu.core.document import safe
else:
    from .app import ViewerApp
    from .core.document import safe


def main(argv=None):
    parser = argparse.ArgumentParser(prog="convu", description="ConVU Viewer & Editor")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("-e", "--edit", action="store_true", help="edit files or open a new buffer")
    modes.add_argument("--diff", action="store_true", help="compare two files")
    parser.add_argument(
        "--pixel-engine",
        metavar="<kitty|sixel|blocks>[:<colors>]",
        help="what the terminal draws pictures with, instead of asking it",
    )
    parser.add_argument("paths", nargs="*", help="files to open in tabs")
    args = parser.parse_args(argv)
    if args.pixel_engine is not None:
        from console_ui import termgfx

        try:
            termgfx.tell(termgfx.parse_engine(args.pixel_engine))
        except ValueError:
            parser.error("--pixel-engine takes kitty, sixel or blocks, and sixel:<colors>")
    if args.diff and len(args.paths) != 2:
        parser.error("--diff requires two paths")
    app = ViewerApp(args.paths, args.diff, edit=args.edit)
    try:
        if app.errors:
            if not app.ws.docs:
                for error in app.errors:
                    print(safe(error), file=sys.stderr)
                return 1
            app.toast(safe(app.errors[0]), "warning")
        app.run()
        return 0
    finally:
        app.shutdown()


if __name__ == "__main__":
    sys.exit(main())

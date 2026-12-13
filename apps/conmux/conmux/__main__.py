"""``python -m conmux`` and the ``conmux`` console script."""
import sys


def main(argv=None):
    from conmux.cli import main as _main

    return _main(argv)


if __name__ == "__main__":
    sys.exit(main())

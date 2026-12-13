"""``python -m tests.bench.perf``: see the package docstring."""
import importlib
import sys

from . import hiqos  # noqa: F401  (opts the process out of power throttling)

TOOLS = {
    "frames": "frames",
    "latency": "latency",
    "wire": "wire",
    "micro": "micro",
    "imports": "imports",
    "prof": "prof",
    "prof-tour": "prof_tour",
    "showprof": "showprof",
    "gopage": "gopage",
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in TOOLS:
        mod = importlib.import_module("." + TOOLS[argv[0]], __package__)
        return mod.main(argv[1:]) or 0
    from .run import main as table
    return table(argv)


if __name__ == "__main__":
    sys.exit(main())

"""Start one of the programs in the ``lib`` folder beside this file.

    python run.py PROGRAM [ARGUMENT ...]

The start scripts of the installer and ``run.sh`` call it. ``lib`` goes first
on ``sys.path`` and nothing goes into the environment, so the programs a user
starts from here see no trace of it. The path is taken as it was given: when
it leads through the link ``current``, a server that starts itself anew finds
the release the link names by then.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")


def programs():
    try:
        names = os.listdir(LIB)
    except OSError:
        names = []
    return sorted(n for n in names if os.path.isfile(os.path.join(LIB, n, "__main__.py")))


def main():
    # this part runs on any Python 3, to say that it is too old
    if sys.version_info < (3, 9):
        sys.stderr.write("Python 3.9 or newer is needed, this is %d.%d (%s)\n"
                         % (sys.version_info[0], sys.version_info[1], sys.executable))
        return 1
    known = programs()
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in known:
        if name:
            sys.stderr.write("%s is not in %s\n" % (name, LIB))
        sys.stderr.write("programs here: %s\n" % (", ".join(known) or "none"))
        return 2
    sys.path[:] = [LIB] + [p for p in sys.path if p not in (HERE, LIB)]
    sys.argv = [name] + sys.argv[2:]
    from importlib import import_module
    return import_module(name + ".__main__").main()


if __name__ == "__main__":
    sys.exit(main())

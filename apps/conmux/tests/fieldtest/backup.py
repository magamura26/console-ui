"""Stand-in for the backup job of the field test (X5.4): writes
numbered lines and numbered files into ``--out`` for ``--seconds``, then
prints its done line and exits with ``--exit`` (default 0).

    python3 backup.py --out DIR [--seconds 3] [--files 6] [--exit 0]

Lines: ``backup: started ...`` (the healthy regex of the tests), one
``backup: file K/N ...`` per file, ``backup: done ...`` (the done regex).
Not a test module (no ``test`` prefix); the tests and ``conmux fieldtest
run --demo`` start it.
"""
import argparse
import os
import sys
import time


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--files", type=int, default=6)
    p.add_argument("--size", type=int, default=4096, help="bytes per file")
    p.add_argument("--exit", type=int, default=0)
    a = p.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    print("backup: started, %d files into %s" % (a.files, a.out), flush=True)
    step = a.seconds / max(1, a.files)
    total = 0
    for k in range(1, a.files + 1):
        time.sleep(step)
        body = b"".join(b"backup file %d line %d\n" % (k, i)
                        for i in range(max(1, a.size // 24)))
        path = os.path.join(a.out, "part-%04d.dat" % k)
        with open(path, "wb") as f:
            f.write(body)
        total += len(body)
        print("backup: file %d/%d %s %d bytes" % (k, a.files, os.path.basename(path), len(body)),
              flush=True)
    print("backup: done, %d files, %d bytes" % (a.files, total), flush=True)
    return a.exit


if __name__ == "__main__":
    sys.exit(main())

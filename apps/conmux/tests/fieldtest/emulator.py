"""Stand-in for the emulator of the field test (X5.4): prints a burst
of ``--burst`` lines every ``--interval`` seconds until stopped (SIGTERM,
SIGINT). A SIGHUP is logged (``emulator: got SIGHUP``) and otherwise ignored:
a dropped client must not reach the programs in the panes.

    python3 emulator.py [--interval 0.5] [--burst 20]
"""
import argparse
import signal
import sys
import time


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=0.5)
    p.add_argument("--burst", type=int, default=20)
    a = p.parse_args(argv)

    def hup(signum, frame):
        print("emulator: got SIGHUP, going on", flush=True)

    def stop(signum, frame):
        print("emulator: stopped by signal %d" % signum, flush=True)
        sys.exit(0)
    signal.signal(signal.SIGHUP, hup)
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, stop)
    print("emulator: emulator ready", flush=True)
    k = 0
    while True:
        time.sleep(a.interval)
        k += 1
        out = ["emulator: burst %d line %d of %d: restore point %08x verified" % (k, j, a.burst, k * 7919 + j)
               for j in range(1, a.burst + 1)]
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())

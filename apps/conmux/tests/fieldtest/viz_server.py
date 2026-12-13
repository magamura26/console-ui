"""Stand-in for the viz server of the field test (X5.4): prints a heartbeat
line every ``--interval`` seconds until it is stopped (SIGTERM, SIGINT,
SIGHUP end it with status 0). ``--die-after SECS`` makes it exit with
status 3 by itself after that long, ``--die-file PATH`` as soon as PATH
exists (a session that dies while detached).

    python3 viz_server.py [--interval 1] [--die-after SECS] [--die-file PATH]
"""
import argparse
import os
import signal
import sys
import time


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--die-after", type=float, default=0.0)
    p.add_argument("--die-file", default=None)
    a = p.parse_args(argv)

    def stop(signum, frame):
        print("viz: stopped by signal %d" % signum, flush=True)
        sys.exit(0)
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    t0 = time.monotonic()
    print("viz: listening, heartbeat every %.1f s" % a.interval, flush=True)
    k = 0
    while True:
        time.sleep(a.interval)
        k += 1
        print("viz: heartbeat %d at %.3f" % (k, time.monotonic() - t0), flush=True)
        if (a.die_after and time.monotonic() - t0 >= a.die_after) or (
                a.die_file and os.path.exists(a.die_file)):
            print("viz: crashing on purpose after %d heartbeats" % k, flush=True)
            return 3


if __name__ == "__main__":
    sys.exit(main())

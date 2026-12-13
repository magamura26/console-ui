"""Copy throughput of the job host against ``cp`` (F2.1 targets: >= 95 %
of ``cp`` for a 2 GiB file, >= 80 % for 20 000 small files).

    PYTHONPATH=.:apps/conmux python3 apps/conmux/tests/bench_jobs.py \\
        --src /tmp/cmx-bench --dst /tmp/cmx-bench-out [--dst /mnt/d/.../bench-out] \\
        [--rounds 5] [--big-mib 2048] [--small 20000]

``cp -a`` and a conmux copy job run back to back, alternating, ``rounds``
times per target; before each run the previous copy is removed and
``sync`` flushes the page cache's dirty pages (not timed). conmux is timed
from the start request to the job's ``done`` (it includes its fsyncs:
``cp`` does none, so ``cp + sync`` is printed as well). The load average
is printed with every run. Everything it creates lives under ``--src``
and the ``--dst`` directories, which must not exist before and are
removed at the end. Prints raw seconds, MB/s, files/s, best and median.
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from conmux import jobhost, proto  # noqa: E402


def loadavg():
    with open("/proc/loadavg") as f:
        return " ".join(f.read().split()[:3])


def make_sources(src, big_mib, nsmall):
    os.makedirs(src)
    big = os.path.join(src, "big.bin")
    chunk = os.urandom(1 << 20)
    with open(big, "wb") as f:
        for i in range(big_mib):
            f.write(chunk[i % 997:] + chunk[:i % 997])
    small = os.path.join(src, "small")
    os.mkdir(small)
    rnd = os.urandom(1 << 16)
    for i in range(nsmall):
        d = os.path.join(small, "d%03d" % (i // 200))
        if i % 200 == 0:
            os.mkdir(d)
        n = 512 + (i * 7919) % 8192
        with open(os.path.join(d, "f%05d.txt" % i), "wb") as f:
            f.write(rnd[i % 1024:i % 1024 + n])
    subprocess.check_call(["sync"])
    return big, small


class Host(object):
    def __init__(self, name):
        a, b = socket.socketpair()
        env = dict(os.environ)
        self.proc = subprocess.Popen([sys.executable, "-m", "conmux.jobhost", "--name", name,
                                      "--fd", str(b.fileno()), "--no-listen"],
                                     pass_fds=(b.fileno(),), env=env, start_new_session=True)
        b.close()
        a.setblocking(True)
        self.sock = a
        self.reader = proto.Reader(a, accept=jobhost.HOST_TYPES)
        self.writer = proto.Writer(a)
        self.req = 0
        self.send(jobhost.H_HELLO, {"version": 1})
        self.next(jobhost.H_HELLO)

    def send(self, t, obj):
        self.writer.send(t, jobhost.hdump(obj))
        while self.writer.pending:
            self.writer.flush()

    def next(self, want=None, job=None):
        while True:
            for t, p in self.reader.read():
                obj = jobhost.hload(p)
                if want is not None and t != want:
                    continue
                if job is not None and not (obj.get("kind") == "state" and obj.get("job") == job
                                            and obj.get("state") in ("done", "failed")):
                    continue
                return obj
            if self.reader.eof:
                raise SystemExit("host gone")

    def copy(self, src, dst):
        self.req += 1
        self.send(jobhost.H_REQ, {"op": "start", "req": self.req, "spec": {
            "op": "copy", "sources": [src], "target": dst}})
        jid = None
        while jid is None:
            obj = self.next()
            if obj.get("req") == self.req:
                if not obj["ok"]:
                    raise SystemExit("start failed: %r" % obj)
                jid = obj["result"]["job"]
        s = self.next(jobhost.H_EVENT, job=jid)
        if s["state"] != "done" or s["errors"]:
            raise SystemExit("job failed: %r" % s)
        return s

    def quit(self):
        self.req += 1
        self.send(jobhost.H_REQ, {"op": "quit", "req": self.req})
        self.sock.close()
        self.proc.wait()


def timed(fn):
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


def run(args):
    big, small = make_sources(args.src, args.big_mib, args.small)
    for var, sub in (("XDG_STATE_HOME", ".state"), ("XDG_RUNTIME_DIR", ".run")):
        os.environ[var] = os.path.join(args.src, sub)
        os.mkdir(os.environ[var], 0o700)
    host = Host("bench")
    results = []
    try:
        for dst in args.dst:
            os.makedirs(dst)
            for what, src, nbytes, nfiles in (
                    ("large", big, args.big_mib << 20, 1),
                    ("small", small, sum(os.path.getsize(os.path.join(d, f))
                                         for d, _x, fs in os.walk(small) for f in fs), args.small)):
                rows = {"cp": [], "cp+sync": [], "conmux": []}
                for r in range(args.rounds):
                    for tool in ("cp", "conmux") if r % 2 == 0 else ("conmux", "cp"):
                        out = os.path.join(dst, os.path.basename(src))
                        if os.path.lexists(out):
                            if os.path.isdir(out):
                                shutil.rmtree(out)
                            else:
                                os.unlink(out)
                        subprocess.check_call(["sync"])
                        la = loadavg()
                        if tool == "cp":
                            t = timed(lambda: subprocess.check_call(["cp", "-a", src, dst]))
                            ts = t + timed(lambda: subprocess.check_call(["sync"]))
                            rows["cp"].append(t)
                            rows["cp+sync"].append(ts)
                            print("%-6s %-5s %-6s round %d: %.3f s (with sync %.3f s)  load %s"
                                  % (dst[-12:], what, tool, r, t, ts, la), flush=True)
                        else:
                            t = timed(lambda: host.copy(src, dst))
                            rows["conmux"].append(t)
                            print("%-6s %-5s %-6s round %d: %.3f s  load %s"
                                  % (dst[-12:], what, tool, r, t, la), flush=True)
                results.append((dst, what, nbytes, nfiles, rows))
                out = os.path.join(dst, os.path.basename(src))
                if os.path.isdir(out):
                    shutil.rmtree(out)
                elif os.path.lexists(out):
                    os.unlink(out)
    finally:
        host.quit()
    print()
    print("target | set | tool | best s | median s | best MB/s | best files/s | conmux vs tool (best, median)")
    for dst, what, nbytes, nfiles, rows in results:
        cm = sorted(rows["conmux"])
        for tool in ("cp", "cp+sync", "conmux"):
            ts = sorted(rows[tool])
            best, med = ts[0], ts[len(ts) // 2]
            rel = ""
            if tool != "conmux":
                rel = "%.1f %% / %.1f %%" % (100.0 * best / cm[0], 100.0 * med / cm[len(cm) // 2])
            print("%s | %s | %s | %.3f | %.3f | %.1f | %.0f | %s" % (
                dst, what, tool, best, med, nbytes / best / 1e6, nfiles / best, rel))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", action="append", required=True)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--big-mib", type=int, default=2048)
    ap.add_argument("--small", type=int, default=20000)
    args = ap.parse_args()
    for p in [args.src] + args.dst:
        if os.path.exists(p):
            raise SystemExit("%s exists" % p)
    try:
        run(args)
    finally:
        for p in [args.src] + args.dst:
            shutil.rmtree(p, ignore_errors=True)


if __name__ == "__main__":
    main()

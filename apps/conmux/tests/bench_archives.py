"""F5.1 target: browse a 2 GB tar.gz, second open under 100 ms from the
cached index; view a member without reading the archive whole.

    PYTHONPATH=.:apps/conmux python3 apps/conmux/tests/bench_archives.py \\
        --dir /tmp/cmx-arc-bench [--mib 2048] [--files 3000] [--rounds 5]

Makes ``--files`` files of random bytes (about ``--mib`` MiB in all) and
packs them with ``tar | gzip -1`` into ``<dir>/big.tar.gz`` (``--dir``
must not exist; it is removed at the end unless ``--keep``). Then, each in
a fresh ``python3`` process (nothing in memory) with its own state dir:

1. first open: the index is built (the whole archive decoded once);
2. second open, ``--rounds`` times: the index from the state dir's cache,
   timed from ``Arc()`` to the sorted listing of the folder holding every
   member (what a panel needs for its first rows);
3. 64 KiB of the first, the middle and the last member by their place in
   the tar (then the middle and the first again: backwards, through the
   decoder checkpoints kept in memory): the bytes read from the archive
   file, against its size;
4. the same through a real server: FS_ARC open, its own ``ms`` and the
   round trip seen by the client.

Prints raw milliseconds, bytes and the load average with every line.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PKG))


def loadavg():
    with open("/proc/loadavg") as f:
        return " ".join(f.read().split()[:3])


CHILD = r"""
import json, os, sys, time
t0 = time.monotonic()
from conmux import archives as A
t_imp = time.monotonic()
path, state, what = sys.argv[1].encode(), sys.argv[2], sys.argv[3]
out = {"import_ms": (t_imp - t0) * 1000}
t1 = time.monotonic()
a = A.Arc((path,), state)
t2 = time.monotonic()
scan = a.index.listing(b"src")
t3 = time.monotonic()
out.update(how=a.how[0][0], index_ms=a.how[0][1], open_ms=(t2 - t1) * 1000,
           listing_ms=(t3 - t2) * 1000, total_ms=(t3 - t1) * 1000, entries=scan.n,
           bytes_read_open=a.source.bytes_read)
if what == "view":
    idx = a.index
    files = sorted((idx.data[i], idx.path(i)) for i in range(idx.n) if idx.types[i] == 1)
    picks = (("first", files[0]), ("middle", files[len(files) // 2]), ("last", files[-1]),
             ("middle-again", files[len(files) // 2]), ("first-again", files[0]))
    for label, (doff, nm) in picks:
        before = a.source.bytes_read
        t4 = time.monotonic()
        size, mt, off, data = a.read(nm, 4096 if label.endswith("again") else 0, 65536)
        out["view_" + label] = {"ms": (time.monotonic() - t4) * 1000, "got": len(data),
                                "bytes_read": a.source.bytes_read - before,
                                "member": nm.decode(), "data_offset": doff}
    out["checkpoints"] = len(idx.ckpts) if idx.ckpts is not None else 0
print(json.dumps(out))
"""


def child(path, state, what="open"):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([ROOT, PKG])
    p = subprocess.run([sys.executable, "-c", CHILD, path, state, what], env=env,
                       stdout=subprocess.PIPE, check=True)
    return json.loads(p.stdout)


def make(d, mib, nfiles):
    src = os.path.join(d, "src")
    os.makedirs(src)
    per = (mib << 20) // nfiles
    block = os.urandom(1 << 20)
    for k in range(nfiles):
        with open(os.path.join(src, "f%05d.bin" % k), "wb") as f:
            left = per
            while left > 0:
                n = min(left, len(block))
                # rotate the block so files differ (still incompressible)
                off = (k * 7919) % len(block)
                f.write((block[off:] + block[:off])[:n])
                left -= n
    out = os.path.join(d, "big.tar.gz")
    t0 = time.monotonic()
    subprocess.run("tar -C %s -cf - src | gzip -1 > %s" % (d, out), shell=True, check=True)
    shutil.rmtree(src)
    return out, time.monotonic() - t0


def via_server(path, d):
    sys.path.insert(0, ROOT)
    sys.path.insert(0, PKG)
    from conmux import proto
    from tests import support
    from tests.test_fs_archives import ArcClient
    env = support.TempEnv()
    try:
        srv = support.ServerProc(env, "bench")
        try:
            # a cache file in this server's state dir first (another process builds it)
            child(path, env.statedir())
            c = ArcClient(srv.socket, timeout=600)
            c.hello()
            rows = []
            for _ in range(5):
                t0 = time.monotonic()
                res = c.arc_open((os.fsencode(path),), b"src")
                rt = (time.monotonic() - t0) * 1000
                rows.append((res["index"], res["index_ms"], res["ms"], rt))
                c.close_listing(res["listing"])
                # the next open must not come from the client's open archive or memory:
                # a new connection, and the server's memory is per process, so only the
                # first round is "disk"; later rounds show the memory path
            c.close()
            return rows
        finally:
            srv.stop()
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--mib", type=int, default=2048)
    ap.add_argument("--files", type=int, default=3000)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    if os.path.exists(args.dir):
        sys.exit("%s exists" % args.dir)
    os.makedirs(args.dir)
    try:
        path, secs = make(args.dir, args.mib, args.files)
        print("archive %s: %d bytes, %d members, made in %.1f s; load %s" % (
            path, os.path.getsize(path), args.files, secs, loadavg()))
        state = os.path.join(args.dir, "state")
        os.makedirs(state, 0o700)
        r = child(path, state)
        print("first open (index built): %.1f ms, listing %.2f ms, read %d bytes; load %s" % (
            r["open_ms"], r["listing_ms"], r["bytes_read_open"], loadavg()))
        best = None
        for k in range(args.rounds):
            r = child(path, state, "view" if k == 0 else "open")
            print("second open #%d (%s): index %.2f ms, Arc() %.2f ms, listing of %d %.2f ms, "
                  "total %.2f ms, archive bytes read %d (import of the module %.1f ms); load %s" % (
                      k + 1, r["how"], r["index_ms"], r["open_ms"], r["entries"], r["listing_ms"],
                      r["total_ms"], r["bytes_read_open"], r["import_ms"], loadavg()))
            best = r["total_ms"] if best is None else min(best, r["total_ms"])
            if k == 0:
                for label in ("first", "middle", "last", "middle-again", "first-again"):
                    v = r["view_" + label]
                    print("  view 64 KiB of the %s member by position (%s at %d in the tar): "
                          "%.1f ms, %d bytes read of %d (%.2f %%)" % (
                              label, v["member"], v["data_offset"], v["ms"], v["bytes_read"],
                              os.path.getsize(path), 100.0 * v["bytes_read"] / os.path.getsize(path)))
                print("  decoder checkpoints kept in memory: %d" % r["checkpoints"])
        print("best second open: %.2f ms (target < 100 ms); load %s" % (best, loadavg()))
        for how, ims, ms, rt in via_server(path, args.dir):
            print("server FS_ARC open (%s): index %.2f ms, server %.2f ms, client round trip "
                  "%.2f ms; load %s" % (how, ims, ms, rt, loadavg()))
    finally:
        if not args.keep:
            shutil.rmtree(args.dir, ignore_errors=True)


if __name__ == "__main__":
    main()

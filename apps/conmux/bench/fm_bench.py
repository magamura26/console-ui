"""F8.2: the file manager's benchmarks, one entry point. Linux only.

    PYTHONPATH=.:apps/conmux python3 apps/conmux/bench/fm_bench.py [SECTION ...]
        [--work /tmp] [--nine-p DIR | --no-nine-p] [--rounds 5]
        [--big-mib 2048] [--small 20000] [--profile]

Sections (all when none is named), each printing raw numbers with the load
average of the moment (other work on the machine shows in them):

copy   Copy throughput of the job host against ``cp -a`` and ``cp -a`` +
       ``sync``: a ``--big-mib`` file and ``--small`` small files (512 B to
       8.7 KB in folders of 200), ext4 -> ext4 and ext4 -> 9p (``--nine-p``,
       default: ``$CONMUX_TEST_9P``, else the checkout when it lies on 9p).
       ``cp`` and conmux run in turn (the order flips every round), the
       previous copy removed and ``sync`` run before each (not timed); conmux
       is timed from START to the job's ``done`` (it includes its fsyncs) and
       the job host's CPU time is read around it. Best and median of
       ``--rounds``; conmux as % of ``cp`` (time of cp / time of conmux).
       ``--profile``: one more small-file run under a job host started with
       ``cProfile`` (where the time goes).
list   Listing through a real server and a raw client for 20 000 and
       200 000 empty files (warm cache): "first rows" = LS_OPEN to the first
       50 rows, "all stats" = LS_OPEN to LS_DONE, bytes per entry (the
       server's own count) and the server's RSS growth with the listing open;
       in turn with the baseline: ``os.scandir`` names only and with
       ``lstat`` in this process. Then the key latency of a terminal pane
       before / during repeated listings of the 200 000 (``fs_list.py``'s
       ``latency_run``, before and during in turn).
view   The viewer: first screen of a 1 GiB text file and of a 10 GiB sparse
       file, locally (``FileViewer`` over ``LocalSource``, 120x40, in this
       process) and through the server (a headless client's F3: key to the
       first rows on its screen; bytes on the socket and bytes read), in turn.
edit   The editor: open of the 1 GiB file to its first frame, locally
       (``EditorView``) and through the server (F4 to the text on the
       client's screen); an insert at its end (``EditBuffer.edit`` locally;
       through the server the typed key until the client shows it and until
       the server's replica has it); the save of an edited 100 MB file through
       the server (F2 to "saved", bytes on the socket) against writing the
       same 100 MB here (temporary file, ``fsync``, rename, directory
       ``fsync``: what the server's save does).
arc    ``tests/bench_archives.py`` (a 2 GB tar.gz: first and second open
       from the cached index, through the server too), then extraction of a
       1 GiB tar.gz and a 1 GiB zip by the job host against ``tar -xzf`` (and
       ``+ sync``) and ``python3 -m zipfile -e`` (``unzip`` is not installed
       on this box), in turn.
host   The job host: RSS and PSS idle (fresh, and after a copy); the time
       from the start of a new host to bytes moving again after ``kill -9``
       of the old one at half of a 1 GiB copy (and the bare start of a host,
       for comparison); ``conmux upgrade`` with two file-manager panes, an
       editor and two shells, and during a copy (job events numbered: none
       lost).

Everything it makes lives under ``--work`` (ext4 here) and its own
``.conmux-bench-*`` directory on 9p, is removed at the end, and stays under
8 GB at any time (free space is checked first). Nothing sleeps: waits are
``select`` with deadlines. Standard library and conmux only.
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

import common

from tests import support                       # noqa: E402  (common set the path)
from conmux import jobhost, proto               # noqa: E402

MB = 1 << 20
NINE_P = ("9p", "v9fs", "drvfs")
W, H = 120, 40


# ---- output --------------------------------------------------------------------------
def load():
    with open("/proc/loadavg") as f:
        return "load " + " ".join(f.read().split()[:3])


def out(text):
    print("%s  [%s]" % (text, load()))
    sys.stdout.flush()


def bm(values):
    """(best, median) of a list."""
    return min(values), statistics.median(values)


def section(title):
    print()
    print("-" * 78)
    print(title)
    print("-" * 78)
    sys.stdout.flush()


def fs_type(path):
    path = os.path.realpath(path)
    best, kind = "", "?"
    with open("/proc/self/mounts") as f:
        for line in f:
            p = line.split()
            mnt = p[1].replace("\\040", " ")
            if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best):
                best, kind = mnt, p[2]
    return kind


def free(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def need(path, nbytes):
    if free(path) < nbytes:
        raise SystemExit("%s: %d MB free, %d MB needed" % (path, free(path) // MB, nbytes // MB))


def rm(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def sync():
    subprocess.check_call(["sync"])


def proc_mem(pid):
    """(VmRSS kB, Pss kB)."""
    rss = pss = 0
    with open("/proc/%d/status" % pid) as f:
        for line in f:
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
    try:
        with open("/proc/%d/smaps_rollup" % pid) as f:
            for line in f:
                if line.startswith("Pss:"):
                    pss = int(line.split()[1])
    except OSError:
        pass
    return rss, pss


# ---- a job host on a socketpair (as the server starts it) ------------------------------
class Host(object):
    def __init__(self, name, profile=None, extra_env=None):
        a, b = socket.socketpair()
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([common.ROOT, common.PKG])
        env.update(extra_env or {})
        argv = [sys.executable] + (["-m", "cProfile", "-o", profile] if profile else []) + [
            "-m", "conmux.jobhost", "--name", name, "--fd", str(b.fileno()), "--no-listen"]
        self.t_spawn = time.perf_counter()
        self.proc = subprocess.Popen(argv, pass_fds=(b.fileno(),), env=env,
                                     start_new_session=True, stdin=subprocess.DEVNULL)
        b.close()
        self.pid = self.proc.pid
        self.sock = a
        self.reader = proto.Reader(a, accept=jobhost.HOST_TYPES)
        self.writer = proto.Writer(a)
        self.req = 0
        self.replies = {}
        self.events = []
        self.states = {}
        self.hello = None
        self.send(jobhost.H_HELLO, {"version": 1})
        self.wait(lambda: self.hello is not None)
        self.t_hello = time.perf_counter()

    def send(self, t, obj):
        self.writer.send(t, jobhost.hdump(obj))
        while self.writer.pending:
            self.writer.flush()

    def pump(self, timeout):
        import select
        if not select.select([self.sock], [], [], timeout)[0]:
            return
        for t, p in self.reader.read():
            obj = jobhost.hload(p)
            if t == jobhost.H_HELLO:
                self.hello = obj
            elif t == jobhost.H_REPLY:
                self.replies[obj["req"]] = obj
            elif t == jobhost.H_EVENT:
                obj["t"] = time.perf_counter()
                self.events.append(obj)
                if obj.get("kind") in ("state", "progress"):
                    self.states.setdefault(obj["job"], {}).update(obj)
        if self.reader.eof:
            raise SystemExit("job host %d went" % self.pid)

    def wait(self, pred, timeout=3600):
        end = time.monotonic() + timeout
        while not pred():
            if time.monotonic() > end:
                raise SystemExit("job host: timed out")
            self.pump(end - time.monotonic())

    def request(self, op, **kw):
        self.req += 1
        req = self.req
        kw.update(op=op, req=req)
        self.send(jobhost.H_REQ, kw)
        self.wait(lambda: req in self.replies)
        r = self.replies.pop(req)
        if not r["ok"]:
            raise SystemExit("%s failed: %r" % (op, r))
        return r["result"]

    def start(self, op, sources, target=None, **options):
        spec = {"op": op, "sources": list(sources), "options": options}
        if target is not None:
            spec["target"] = target
        return self.request("start", spec=spec)["job"]

    def done(self, jid, timeout=3600):
        self.wait(lambda: self.states.get(jid, {}).get("state") in ("done", "failed", "cancelled"),
                  timeout)
        s = self.states[jid]
        if s["state"] != "done" or s.get("errors"):
            raise SystemExit("job %s: %r" % (jid, s))
        return s

    def kill(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass
        self.proc.wait()
        self.sock.close()

    def quit(self):
        try:
            self.req += 1
            self.send(jobhost.H_REQ, {"op": "quit", "req": self.req})
        except OSError:
            pass
        self.sock.close()
        try:
            self.proc.wait(60)
        except subprocess.TimeoutExpired:
            self.kill()


def host_env(work, tag):
    """Private state and runtime dirs for the job hosts of this run."""
    d = tempfile.mkdtemp(prefix="fmb-%s-" % tag, dir=work)
    for var, sub in (("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        os.environ[var] = os.path.join(d, sub)
        os.makedirs(os.environ[var], 0o700, exist_ok=True)
    return d


def timed_job(h, op, sources, target, **options):
    """(seconds, host CPU seconds, summary) of one job, START to done."""
    c0 = support.proc_cpu_ticks(h.pid)
    t0 = time.perf_counter()
    jid = h.start(op, sources, target, **options)
    s = h.done(jid)
    t = time.perf_counter() - t0
    return t, (support.proc_cpu_ticks(h.pid) - c0) / float(common.CLK), s


# ---- copy -----------------------------------------------------------------------------
def make_copy_sources(src, big_mib, nsmall):
    os.makedirs(src)
    big = os.path.join(src, "big.bin")
    chunk = os.urandom(MB)
    with open(big, "wb") as f:
        for i in range(big_mib):
            k = i % 997
            f.write(chunk[k:] + chunk[:k])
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
    sync()
    return big, small


def bench_copy(a):
    section("copy: job host against cp -a and cp -a + sync")
    sbytes = 0
    need(a.work, (2 * a.big_mib + 2 * a.small * 9000 // MB + 512) * MB)
    tmp = host_env(a.work, "copy")
    src = os.path.join(tmp, "src")
    t = time.monotonic()
    big, small = make_copy_sources(src, a.big_mib, a.small)
    sbytes = sum(os.path.getsize(os.path.join(d, f)) for d, _x, fs in os.walk(small) for f in fs)
    out("sources: %s %d MiB, %s %d files %d bytes, made in %.1f s (%s)"
        % (big, a.big_mib, small, a.small, sbytes, time.monotonic() - t, fs_type(src)))
    targets = [("ext4", os.path.join(tmp, "dst"))]
    if a.nine_p:
        need(a.nine_p, (a.big_mib + 256) * MB)
        targets.append((fs_type(a.nine_p), tempfile.mkdtemp(prefix=".conmux-bench-",
                                                            dir=a.nine_p)))
    host = Host("bench")
    rows = []
    try:
        for kind, dst in targets:
            os.makedirs(dst, exist_ok=True)
            for what, path, nbytes, nfiles in (("large", big, a.big_mib * MB, 1),
                                               ("small", small, sbytes, a.small)):
                r = {"cp": [], "cp+sync": [], "conmux": [], "cpu": []}
                for k in range(a.rounds):
                    for tool in (("cp", "conmux") if k % 2 == 0 else ("conmux", "cp")):
                        target = os.path.join(dst, os.path.basename(path))
                        rm(target)
                        sync()
                        if tool == "cp":
                            t0 = time.perf_counter()
                            p = subprocess.run(["cp", "-a", path, dst], capture_output=True)
                            t1 = time.perf_counter()
                            sync()
                            t2 = time.perf_counter()
                            r["cp"].append(t1 - t0)
                            r["cp+sync"].append(t2 - t0)
                            out("%-5s %-5s round %d cp       %.3f s, + sync %.3f s%s"
                                % (kind, what, k + 1, t1 - t0, t2 - t0,
                                   "" if p.returncode == 0 else " (cp exit %d: %s)" % (
                                       p.returncode, p.stderr[:200].decode(errors="replace"))))
                        else:
                            secs, cpu, s = timed_job(host, "copy", [path], dst)
                            r["conmux"].append(secs)
                            r["cpu"].append(cpu)
                            out("%-5s %-5s round %d conmux   %.3f s (job host CPU %.2f s, %d files,"
                                " %d bytes)" % (kind, what, k + 1, secs, cpu, s["files"],
                                                s["bytes"]))
                rows.append((kind, what, nbytes, nfiles, r))
                rm(os.path.join(dst, os.path.basename(path)))
        if a.profile:
            prof = os.path.join(tmp, "host.prof")
            ph = Host("prof", profile=prof)
            dst = targets[0][1]
            rm(os.path.join(dst, "small"))
            sync()
            secs, cpu, _s = timed_job(ph, "copy", [small], dst)
            ph.quit()
            out("profiled small-file copy (cProfile, slower): %.3f s, host CPU %.2f s" % (secs, cpu))
            import pstats
            st = pstats.Stats(prof)
            st.sort_stats("tottime").print_stats(25)
            rm(os.path.join(dst, "small"))
    finally:
        host.quit()
        for _k, dst in targets[1:]:
            shutil.rmtree(dst, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    print("target | set | baseline | baseline best / median s | conmux best / median s | "
          "difference (best) s | conmux % of baseline (best / median) | conmux MB/s (best) | "
          "job host CPU median s")
    for kind, what, nbytes, nfiles, r in rows:
        cb, cm = bm(r["conmux"])
        for base in ("cp", "cp+sync"):
            b, m = bm(r[base])
            print("%s | %s | %s | %.3f / %.3f | %.3f / %.3f | %+.3f | %.1f %% / %.1f %% | %.1f | %.2f"
                  % (kind, what, base, b, m, cb, cm, cb - b, 100.0 * b / cb, 100.0 * m / cm,
                     nbytes / cb / 1e6, statistics.median(r["cpu"])))
    sys.stdout.flush()


# ---- listing -----------------------------------------------------------------------------
def bench_list(a):
    import fs_list
    from tests.fs_support import FsClient
    section("listing: server (first rows, all stats, bytes/entry) against os.scandir")
    root = tempfile.mkdtemp(prefix="fmb-list-", dir=a.work)
    try:
        dirs = {}
        for n in (20000, 200000):
            t = time.monotonic()
            dirs[n] = fs_list.make_dir(n, root)
            out("made %d empty files in %.1f s" % (n, time.monotonic() - t))
        env = support.TempEnv()
        srv = support.ServerProc(env, "fsb")
        try:
            for n, d in sorted(dirs.items()):
                base_n, base_l, first, done = [], [], [], []
                nbytes = rss_grow = None
                rounds = max(7, a.rounds)
                for k in range(rounds + 1):            # the first round warms the cache
                    t0 = time.perf_counter()
                    with os.scandir(d) as it:
                        names = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
                    t1 = time.perf_counter()
                    with os.scandir(d) as it:
                        stats_ = [e.stat(follow_symlinks=False) for e in it]
                    t2 = time.perf_counter()
                    assert len(names) == len(stats_) == n
                    c = FsClient(srv.socket, timeout=300)
                    c.hello()
                    r0 = support.rss_kb(srv.pid)
                    t3 = time.perf_counter()
                    lid = c.open(d)["listing"]
                    rows = c.window(lid, 0, 50)
                    t4 = time.perf_counter()
                    c.wait_done(lid, timeout=300)
                    t5 = time.perf_counter()
                    assert len(rows[6]) == 50
                    if nbytes is None:
                        mine = [m for m in c.ok("fs-status")["mine"] if m["listing"] == lid][0]
                        nbytes = mine["bytes"] / float(mine["entries"])
                        rss_grow = support.rss_kb(srv.pid) - r0
                    c.close_listing(lid)
                    c.close()
                    if k:
                        base_n.append((t1 - t0) * 1000)
                        base_l.append((t2 - t1) * 1000)
                        first.append((t4 - t3) * 1000)
                        done.append((t5 - t3) * 1000)
                        out("%d entries round %d: scandir names %.1f ms, with lstat %.1f ms; "
                            "server first rows %.1f ms, all stats %.1f ms"
                            % (n, k, base_n[-1], base_l[-1], first[-1], done[-1]))
                out("%d entries: scandir names best/median %.1f / %.1f ms, + lstat %.1f / %.1f ms;"
                    " server first rows %.1f / %.1f ms, all stats %.1f / %.1f ms; packed %.1f "
                    "B/entry; server RSS +%d kB with the listing open (first round)"
                    % ((n,) + bm(base_n) + bm(base_l) + bm(first) + bm(done) + (nbytes, rss_grow)))
        finally:
            srv.stop()
            env.close()
        res = {"before": [], "during": []}
        for rep in range(3):
            for what in ("before", "during"):
                r = fs_list.latency_run(500, dirs[200000] if what == "during" else None)
                res[what].append(r)
                out("key latency rep %d %-6s: server INPUT->frame p50 %.2f p99 %.2f ms (n %d); "
                    "client key->frame p50 %.2f p99 %.2f ms; %d listings of 200 000 meanwhile"
                    % (rep + 1, what, r["server"][0], r["server"][1], r["server"][2],
                       r["recv"]["p50"], r["recv"]["p99"], r["rounds"]))
        for k, i in (("p50", 0), ("p99", 1)):
            b = statistics.median([r["server"][i] for r in res["before"]])
            d = statistics.median([r["server"][i] for r in res["during"]])
            out("server key latency %s (median of 3): before %.2f ms, during %.2f ms: %s"
                % (k, b, d, common.fmt_change(b, d, " ms", 2)))
        for k in ("p50", "p99"):
            b = statistics.median([r["recv"][k] for r in res["before"]])
            d = statistics.median([r["recv"][k] for r in res["during"]])
            out("client key latency %s (median of 3): before %.2f ms, during %.2f ms: %s"
                % (k, b, d, common.fmt_change(b, d, " ms", 2)))
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---- the viewer and the editor ---------------------------------------------------------------
class Fm(object):
    """A headless client (``tests/mvp_client.py``) of a new session with one
    file-manager pane in ``env.root``."""

    def __init__(self, env, name="fmb"):
        self.env = env
        self.name = name
        self.d = common.Driver(env, ["new", "-L", name, "-s", "b"], (W, H))
        self.d.ok("wait_panes", count=1)
        self.d.ok("keys", keys=["CTRL_B", "f"])
        end = time.monotonic() + 30
        while not self.d.call("fm")["panes"]:
            if time.monotonic() > end:
                raise SystemExit("no file-manager pane")
            self.d.call("wait_frame", timeout=0.5)
        self.pane = int(list(self.d.call("fm")["panes"])[0])
        self.wait_fm({"sides.0.loading": False, "inflight": 0})

    def wait_fm(self, expect, timeout=60):
        return self.d.ok("wait_fm", pane=self.pane, expect=expect, timeout=timeout)

    def wait_fmv(self, expect, timeout=120):
        return self.d.ok("wait_fmv", pane=self.pane, expect=expect, timeout=timeout)

    def keys(self, *keys):
        self.d.ok("keys", keys=list(keys))

    def to(self, name):
        self.keys("ALT_" + name[0], *name[1:])
        self.wait_fm({"sides.0.cursor": name})
        self.keys("ESCAPE")
        self.wait_fm({"sides.0.cursor": name, "sides.0.resolving": False})

    def fmv(self):
        return self.d.call("fmv")

    def editor(self):
        return self.fmv()["panes"][str(self.pane)].get("editor")

    def ctl(self, cmd, args=None):
        with common.control.Control(self.env.socket(self.name), timeout=60) as c:
            return c.command(cmd, args or {})


def local_view(path, wrap=True):
    from console_ui.bytesource import LocalSource
    from console_ui.screen import Screen
    from console_ui.widgets_view import FileViewer
    t0 = time.perf_counter()
    src = LocalSource(path)
    v = FileViewer(0, 0, W, H, source=src, wrap=wrap)
    v.draw(Screen(W, H), 0, None, True)
    t = time.perf_counter() - t0
    n = src.bytes_read
    src.close()
    return t, n


def make_view_files(root):
    one = os.path.join(root, "v1g.txt")
    common.text_file(one, 1 << 30)
    ten = os.path.join(root, "v10g.bin")
    with open(ten, "wb") as f:
        f.write(b"".join(b"HEAD line %05d of the sparse file\n" % i for i in range(200)))
        f.seek(10 * (1 << 30) - 64)
        f.write(b"\nTAIL of the sparse file\n".rjust(64, b"\n"))
    hundred = os.path.join(root, "e100m.txt")
    common.text_file(hundred, 100 * MB)
    with open(one, "rb") as f:
        first1 = f.readline().decode().strip()[:30]
    return one, ten, hundred, first1


def bench_view_edit(a, sections):
    from console_ui.bytesource import LocalSource
    from console_ui.editbuf import EditBuffer
    from console_ui.screen import Screen
    from console_ui.widgets_edit import EditorView
    env = common.Env("fmv")
    try:
        need(env.root, 1200 * MB)
        one, ten, hundred, first1 = make_view_files(env.root)
        sync()
        fm = Fm(env)
        if "view" in sections:
            section("viewer: first screen, local (FileViewer) and through the server (F3)")
            for path, label, want in ((one, "1 GiB text", first1),
                                      (ten, "10 GiB sparse", "HEAD line 00000")):
                loc, srv_ms, loc_b, sock_b, data_b = [], [], [], [], []
                for k in range(a.rounds):
                    for how in (("local", "server") if k % 2 == 0 else ("server", "local")):
                        if how == "local":
                            t, n = local_view(path)
                            loc.append(t * 1000)
                            loc_b.append(n)
                            out("%s round %d local : first screen %.2f ms, %d bytes read"
                                % (label, k + 1, t * 1000, n))
                        else:
                            fm.to(os.path.basename(path))
                            b0 = fm.fmv()["fs_bytes"]
                            t0 = time.perf_counter()
                            fm.keys("F3")
                            fm.wait_fmv({"viewer.text": want})
                            t = time.perf_counter() - t0
                            d = fm.fmv()
                            v = d["panes"][str(fm.pane)]["viewer"]
                            srv_ms.append(t * 1000)
                            sock_b.append(d["fs_bytes"] - b0)
                            data_b.append(v["data_bytes"])
                            out("%s round %d server: F3 to the first rows on the client %.2f ms, "
                                "%d bytes on the socket, %d bytes of data read"
                                % (label, k + 1, t * 1000, sock_b[-1], data_b[-1]))
                            fm.keys("F10")
                            fm.wait_fmv({"viewer": None})
                out("%s: local best/median %.2f / %.2f ms (%d bytes read); server %.2f / %.2f ms "
                    "(%d bytes on the socket, %d read): %s (median)"
                    % ((label,) + bm(loc) + (statistics.median(loc_b),) + bm(srv_ms)
                       + (statistics.median(sock_b), statistics.median(data_b),
                          common.fmt_change(statistics.median(loc), statistics.median(srv_ms),
                                            " ms", 2))))
        if "edit" in sections:
            section("editor: open of 1 GiB, insert at its end, save of 100 MB through the server")
            loc, srv_ms, ins_l, ins_c, ins_s = [], [], [], [], []
            for k in range(a.rounds):
                for how in (("local", "server") if k % 2 == 0 else ("server", "local")):
                    if how == "local":
                        t0 = time.perf_counter()
                        v = EditorView(0, 0, W, H, path=one)
                        v.draw(Screen(W, H), 0, None, True)
                        loc.append((time.perf_counter() - t0) * 1000)
                        v.close()
                        src = LocalSource(one)
                        buf = EditBuffer(src)
                        ts = []
                        for i in range(200):
                            t0 = time.perf_counter()
                            buf.edit(buf.size, 0, b"x", new_group=(i % 50 == 0))
                            ts.append((time.perf_counter() - t0) * 1e6)
                        src.close()
                        ins_l.append(statistics.median(ts))
                        out("1 GiB round %d local : EditorView open + first frame %.2f ms; "
                            "EditBuffer.edit at the end median %.1f us (200)"
                            % (k + 1, loc[-1], ins_l[-1]))
                    else:
                        fm.to(os.path.basename(one))
                        b0 = fm.fmv()["edit_bytes"]
                        t0 = time.perf_counter()
                        fm.keys("F4")
                        end = time.monotonic() + 120
                        while True:                 # ready, and the first bytes of the file in
                            d = fm.fmv()
                            e = d["panes"][str(fm.pane)].get("editor")
                            if (e is not None and e["state"] == "ready"
                                    and d["edit_bytes"] - b0 >= 4096):
                                break
                            if time.monotonic() > end:
                                raise SystemExit("the editor did not open: %r" % e)
                        srv_ms.append((time.perf_counter() - t0) * 1000)
                        open_b = d["edit_bytes"] - b0
                        fm.keys("CTRL_END")
                        e = fm.editor()
                        fm.wait_fmv({"editor.cursor": e["len"]})
                        size0 = e["len"]
                        t0 = time.perf_counter()
                        fm.keys("x")
                        fm.wait_fmv({"editor.len": size0 + 1})
                        t1 = time.perf_counter()
                        with common.control.Control(env.socket(fm.name), timeout=60) as c:
                            while True:
                                ss = [s for s in c.command("edit-status", {})["sessions"]
                                      if s["path"] == one]
                                if ss and ss[0]["size"] == size0 + 1:
                                    break
                        t2 = time.perf_counter()
                        ins_c.append((t1 - t0) * 1000)
                        ins_s.append((t2 - t0) * 1000)
                        out("1 GiB round %d server: F4 to the editor ready with the first %d bytes"
                            " of the file on the client %.2f ms; typed key at the end: on the "
                            "client %.2f ms, in the server's replica %.2f ms (through the "
                            "driver's pipe)" % (k + 1, open_b, srv_ms[-1], ins_c[-1], ins_s[-1]))
                        fm.keys("CTRL_Z")
                        fm.wait_fmv({"editor.modified": False})
                        fm.keys("F10")
                        fm.wait_fmv({"editor": None})
            out("editor open 1 GiB: local best/median %.2f / %.2f ms, server %.2f / %.2f ms; "
                "insert at the end: local %.1f us (median), typed key on the client %.2f ms, in "
                "the replica %.2f ms (medians)"
                % (bm(loc) + bm(srv_ms) + (statistics.median(ins_l), statistics.median(ins_c),
                                            statistics.median(ins_s))))
            loc, srv_ms, sock_b = [], [], []
            data = None
            for k in range(a.rounds):
                for how in (("local", "server") if k % 2 == 0 else ("server", "local")):
                    if how == "local":
                        if data is None:
                            with open(hundred, "rb") as f:
                                data = f.read()
                        t0 = time.perf_counter()
                        tmp = os.path.join(env.root, ".save-test")
                        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                        mv = memoryview(b"X" + data)
                        while mv:
                            mv = mv[os.write(fd, mv[:8 * MB]):]
                        os.fsync(fd)
                        os.close(fd)
                        os.rename(tmp, os.path.join(env.root, "saved-copy.txt"))
                        dfd = os.open(env.root, os.O_RDONLY)
                        os.fsync(dfd)
                        os.close(dfd)
                        loc.append((time.perf_counter() - t0) * 1000)
                        out("100 MB round %d local : write + fsync + rename %.1f ms"
                            % (k + 1, loc[-1]))
                    else:
                        fm.to(os.path.basename(hundred))
                        fm.keys("F4")
                        fm.wait_fmv({"editor.state": "ready"})
                        fm.keys("X")
                        fm.wait_fmv({"editor.modified": True})
                        b0 = fm.fmv()["edit_bytes"]
                        t0 = time.perf_counter()
                        fm.keys("F2")
                        fm.wait_fmv({"editor.modified": False})
                        srv_ms.append((time.perf_counter() - t0) * 1000)
                        sock_b.append(fm.fmv()["edit_bytes"] - b0)
                        out("100 MB round %d server: F2 to saved %.1f ms, %d bytes on the socket"
                            % (k + 1, srv_ms[-1], sock_b[-1]))
                        fm.keys("F10")
                        fm.wait_fmv({"editor": None})
            out("save of 100 MB: local write best/median %.1f / %.1f ms; through the server %.1f"
                " / %.1f ms (%d bytes on the socket): %s (median)"
                % (bm(loc) + bm(srv_ms) + (statistics.median(sock_b), common.fmt_change(
                    statistics.median(loc), statistics.median(srv_ms), " ms", 1))))
    finally:
        env.close()


# ---- archives -------------------------------------------------------------------------------
def bench_arc(a):
    import zipfile
    section("archives: second open of a 2 GB tar.gz (tests/bench_archives.py)")
    need(a.work, (a.arc_mib + 600) * MB)
    d2 = os.path.join(a.work, "fmb-arc2-%d" % os.getpid())
    subprocess.run([sys.executable, os.path.join(common.PKG, "tests", "bench_archives.py"),
                    "--dir", d2, "--mib", str(a.arc_mib), "--files", "3000",
                    "--rounds", str(a.rounds)],
                   env=dict(os.environ, PYTHONPATH=os.pathsep.join([common.ROOT, common.PKG])),
                   check=True)
    sys.stdout.flush()
    section("archives: extraction by the job host against tar -xzf and python3 -m zipfile -e")
    xm = a.extract_mib
    need(a.work, (4 * xm + 200) * MB)
    tmp = host_env(a.work, "arc")
    try:
        src = os.path.join(tmp, "x")
        os.mkdir(src)
        block = os.urandom(MB)
        for k in range(xm):                         # 1 GiB in 1 024 files of 1 MiB
            sub = os.path.join(src, "d%02d" % (k // 100))
            if k % 100 == 0:
                os.mkdir(sub)
            off = (k * 7919) % MB
            with open(os.path.join(sub, "f%04d.bin" % k), "wb") as f:
                f.write(block[off:] + block[:off])
        tgz = os.path.join(tmp, "a.tar.gz")
        subprocess.run("tar -C %s -cf - x | gzip -1 > %s" % (tmp, tgz), shell=True, check=True)
        zp = os.path.join(tmp, "a.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for dd, _x, fs in os.walk(src):
                for f in sorted(fs):
                    p = os.path.join(dd, f)
                    z.write(p, os.path.relpath(p, tmp))
        total = xm * MB
        shutil.rmtree(src)
        sync()
        out("archives: %s %d bytes, %s %d bytes; %d MiB in %d members"
            % (tgz, os.path.getsize(tgz), zp, os.path.getsize(zp), xm, xm))
        host = Host("arc")
        try:
            for arc, label, base in ((tgz, "tar.gz", ["tar", "-xzf", tgz, "-C"]),
                                     (zp, "zip", [sys.executable, "-m", "zipfile", "-e", zp])):
                r = {"base": [], "base+sync": [], "conmux": [], "cpu": []}
                for k in range(a.rounds):
                    for how in (("base", "conmux") if k % 2 == 0 else ("conmux", "base")):
                        o = os.path.join(tmp, "out")
                        rm(o)
                        os.mkdir(o)
                        sync()
                        if how == "base":
                            t0 = time.perf_counter()
                            subprocess.run(base + [o], check=True)
                            t1 = time.perf_counter()
                            sync()
                            t2 = time.perf_counter()
                            r["base"].append(t1 - t0)
                            r["base+sync"].append(t2 - t0)
                            out("%s round %d %s: %.3f s, + sync %.3f s"
                                % (label, k + 1, " ".join(os.path.basename(x) for x in base[:2]),
                                   t1 - t0, t2 - t0))
                        else:
                            secs, cpu, s = timed_job(host, "extract", [arc], o)
                            r["conmux"].append(secs)
                            r["cpu"].append(cpu)
                            out("%s round %d conmux extract: %.3f s (job host CPU %.2f s, %d files)"
                                % (label, k + 1, secs, cpu, s["files"]))
                cb, cm = bm(r["conmux"])
                for base_k in ("base", "base+sync"):
                    b, m = bm(r[base_k])
                    out("%s extract: %s best/median %.3f / %.3f s (%.1f MB/s); conmux %.3f / %.3f s "
                        "(%.1f MB/s); conmux %.1f %% of the baseline's speed (best), difference "
                        "%+.3f s; job host CPU median %.2f s"
                        % (label, base_k, b, m, total / b / 1e6, cb, cm, total / cb / 1e6,
                           100.0 * b / cb, cb - b, statistics.median(r["cpu"])))
                rm(os.path.join(tmp, "out"))
        finally:
            host.quit()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- the job host ------------------------------------------------------------------------------
def bench_host(a):
    from tests.jobs_support import JobClient
    section("job host: idle memory, resume after kill -9, conmux upgrade")
    need(a.work, 2200 * MB)
    tmp = host_env(a.work, "host")
    try:
        f = os.path.join(tmp, "one.bin")
        with open(f, "wb") as fh:
            block = os.urandom(MB)
            for i in range(1024):
                fh.write(block[i % 1000:] + block[:i % 1000])
        small = os.path.join(tmp, "s.bin")
        with open(small, "wb") as fh:
            fh.write(os.urandom(4 * MB))
        sync()
        for k in range(a.rounds):
            h = Host("mem")
            fresh = proc_mem(h.pid)
            o = os.path.join(tmp, "o")
            rm(o)
            os.mkdir(o)
            timed_job(h, "copy", [small], o)
            after = proc_mem(h.pid)
            mods = len(h.request("status")["modules"])
            out("job host round %d: idle fresh VmRSS %d kB, PSS %d kB; idle after a copy VmRSS %d"
                " kB, PSS %d kB; %d modules; started in %.0f ms (spawn to HELLO)"
                % (k + 1, fresh[0], fresh[1], after[0], after[1], mods,
                   (h.t_hello - h.t_spawn) * 1000))
            h.quit()
        # resume after kill -9 at half of a 1 GiB copy
        for k in range(a.rounds):
            o = os.path.join(tmp, "o")
            rm(o)
            os.mkdir(o)
            sync()
            h = Host("res", extra_env={"CONMUX_JOB_SYNC_BYTES": str(64 * MB)})
            jid = h.start("copy", [f], o, limit=256 * MB)
            h.wait(lambda: h.states.get(jid, {}).get("bytes", 0) >= 512 * MB)
            h.kill()
            t0 = time.perf_counter()
            h2 = Host("res")
            t_hello = time.perf_counter()
            listed = h2.request("list")["jobs"]
            assert [j["state"] for j in listed] == ["interrupted"], listed
            part = os.path.join(o, "one.bin.conmux-part")
            h2.request("control", job=jid, action="resume")
            t_res = time.perf_counter()
            at = os.path.getsize(part)      # cut to the journaled offset by the resume
            while os.path.getsize(part) <= at:          # bytes moving again
                h2.pump(0.001)
            t1 = time.perf_counter()
            s = h2.done(jid)
            copied = sum(h2.request("status")["copy_methods"])
            out("resume round %d: host start to HELLO %.0f ms, to the part file growing again "
                "%.0f ms (the resume request answered %.0f ms after the start); it went on from "
                "%d bytes and copied %d of %d (not from 0)"
                % (k + 1, (t_hello - t0) * 1000, (t1 - t0) * 1000, (t_res - t0) * 1000, at,
                   copied, s["bytes_total"]))
            h2.quit()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # conmux upgrade: fm panes, an editor, two shells; then during a copy
    env = common.Env("upg")
    try:
        doc = os.path.join(env.root, "doc.txt")
        with open(doc, "w") as fh:
            fh.write("".join("line %03d\n" % i for i in range(200)))
        big = os.path.join(env.root, "big.bin")
        block = os.urandom(MB)
        with open(big, "wb") as fh:
            for i in range(512):
                fh.write(block[i:] + block[:i])
        fm = Fm(env, "upg")
        fm.keys("CTRL_B", "e")
        end = time.monotonic() + 30
        while len(fm.d.call("fm")["panes"]) < 2:
            if time.monotonic() > end:
                raise SystemExit("no second fm pane")
            fm.d.call("wait_frame", timeout=0.3)
        fm.pane = max(int(p) for p in fm.d.call("fm")["panes"])
        fm.wait_fm({"sides.0.loading": False})
        fm.to("doc.txt")
        fm.keys("F4")
        fm.wait_fmv({"editor.state": "ready"})
        fm.keys(*"edited ")
        fm.d.ok("keys", keys=["CTRL_B", "%"])           # two shells beside them
        fm.d.ok("keys", keys=["CTRL_B", "\""])
        secs = []
        for k in range(a.rounds):
            r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", "upg"],
                               env=env.env(), capture_output=True, text=True, timeout=120,
                               cwd=env.root)
            if r.returncode:
                raise SystemExit("upgrade: %s" % r.stderr)
            secs.append(float(r.stdout.rsplit(",", 1)[1].split()[0]))
            panes = len(fm.ctl("list-panes")["panes"])
            out("upgrade round %d with %d panes (2 fm, an editor, shells): %.3f s (%s)"
                % (k + 1, panes, secs[-1], r.stdout.strip()))
            fm.wait_fmv({"editor.state": "ready"})
        out("upgrade with fm panes: best/median %.3f / %.3f s" % bm(secs))
        c = JobClient(env.socket("upg"), timeout=120)
        c.hello(mode="control")
        ok, res = c.job(proto.JR_WATCH, {"on": True})
        n0 = len(c.job_events)
        o = os.path.join(env.root, "out")
        os.mkdir(o)
        c0 = sum(c.ok("job-status", {"start": True})["copy_methods"])
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [big], "target": o,
                                         "options": {"limit": 512 * MB // (3 * a.rounds + 3)}})
        if not ok:
            raise SystemExit("start: %r" % res)
        jid = res["job"]
        host = c.ok("job-status")["pid"]
        secs = []
        for k in range(a.rounds):
            c.wait(lambda: any(b.get("job") == jid and b.get("bytes", 0) > 0
                               for _k, b in c.job_events[n0:]), timeout=60)
            r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", "upg"],
                               env=env.env(), capture_output=True, text=True, timeout=120,
                               cwd=env.root)
            if r.returncode:
                raise SystemExit("upgrade: %s" % r.stderr)
            secs.append(float(r.stdout.rsplit(",", 1)[1].split()[0]))
            n_at = len(c.job_events)
            c.wait(lambda: len(c.job_events) > n_at + 1, timeout=60)
            by = max(b.get("bytes", 0) for _k, b in c.job_events if b.get("job") == jid)
            out("upgrade round %d during a copy: %.3f s; the copy at %d bytes" % (k + 1, secs[-1], by))
        s = c.wait_job(jid, "done", timeout=600)
        st = c.ok("job-status")
        ns = [b["n"] for _k, b in c.job_events[n0:] if "n" in b]
        lost = len(set(range(ns[0], ns[-1] + 1)) - set(ns))
        out("upgrade during a copy: best/median %.3f / %.3f s; job host the same: %s; %d job "
            "events, %d lost; %d bytes copied for %d"
            % (bm(secs) + (st["pid"] == host, len(ns), lost,
                           sum(st["copy_methods"]) - c0, s["bytes_total"])))
        c.close()
    finally:
        env.close()


def nine_p_default():
    for cand in (os.environ.get("CONMUX_TEST_9P"), common.ROOT):
        if cand and os.path.isdir(cand) and fs_type(cand) in NINE_P and os.access(cand, os.W_OK):
            return cand
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sections", nargs="*", default=[],
                    help="copy list view edit arc host (default: all)")
    ap.add_argument("--work", default="/tmp")
    ap.add_argument("--nine-p", default=None)
    ap.add_argument("--no-nine-p", action="store_true")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--big-mib", type=int, default=2048)
    ap.add_argument("--small", type=int, default=20000)
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--arc-mib", type=int, default=2048, help="the tar.gz opened twice")
    ap.add_argument("--extract-mib", type=int, default=1024, help="the archives extracted")
    a = ap.parse_args()
    known = ("copy", "list", "view", "edit", "arc", "host")
    sections = a.sections or list(known)
    for s in sections:
        if s not in known:
            ap.error("unknown section %r" % s)
    a.nine_p = None if a.no_nine_p else (a.nine_p or nine_p_default())
    print(common.header("conmux: file manager benchmarks (%s)" % " ".join(sections),
                        "see the header of apps/conmux/bench/fm_bench.py"))
    print("work dir %s (%s, %d MB free); 9p dir %s (%s); rounds %d; %d CPUs"
          % (a.work, fs_type(a.work), free(a.work) // MB, a.nine_p,
             fs_type(a.nine_p) if a.nine_p else "-", a.rounds, os.cpu_count()))
    saved = dict((k, os.environ.get(k)) for k in ("XDG_STATE_HOME", "XDG_RUNTIME_DIR"))
    try:
        if "copy" in sections:
            bench_copy(a)
        if "list" in sections:
            bench_list(a)
        if "view" in sections or "edit" in sections:
            bench_view_edit(a, sections)
        if "arc" in sections:
            bench_arc(a)
        if "host" in sections:
            bench_host(a)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    print()
    out("fm_bench done")


if __name__ == "__main__":
    main()

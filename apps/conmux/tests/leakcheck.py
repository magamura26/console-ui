"""Leak check: which processes does a test module leave running? (Linux only)

    python3 apps/conmux/tests/leakcheck.py tests.test_mvp [tests.test_x.Class ...]
    python3 apps/conmux/tests/leakcheck.py --all [-j 4] [--grace 6] [--keep]

Each target (a unittest name: module, class or test, as ``python3 -m
unittest`` takes it, with ``apps/conmux`` as the top directory) runs in a
child process with a fresh temp root of its own, exported to the child as

    CONMUX_LEAKCHECK=<root>     a marker every process the tests start inherits
    TMPDIR=<root>               where ``tempfile`` puts what has no other place

and, while a test runs, ``CONMUX_LEAKCHECK_TEST=<test id>`` (set in the
child's ``os.environ`` by its result class, so that a process started with
an exec by that test carries it). After the child exits the check waits up
to ``--grace`` seconds for the processes of that root to go (a pidfd per
process, no polling) and lists the ones still alive: pid, age, command
line, the test that started it when it can tell. A process belongs to the
root when its environment holds the marker or a value under the root, or
its command line names the root; processes that were alive before the
child started are never listed. Survivors are then killed (SIGKILL; they
are ours: the root is private to this run) unless ``--keep`` is given.

The exit status is 1 when any target leaked (or its tests failed with
``--strict``), else 0.
"""
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)                         # apps/conmux
ROOT = os.path.dirname(os.path.dirname(PKG))        # the repository

MARK = "CONMUX_LEAKCHECK"
TEST_VAR = "CONMUX_LEAKCHECK_TEST"


# ---- the child: run the tests, tag the environment per test ---------------------------
class _TaggingResult(unittest.TextTestResult):
    def startTest(self, test):
        os.environ[TEST_VAR] = test.id()
        super(_TaggingResult, self).startTest(test)

    def stopTest(self, test):
        super(_TaggingResult, self).stopTest(test)
        os.environ[TEST_VAR] = "(between tests, after %s)" % test.id()


def child_main(names):
    for p in (ROOT, PKG):
        if p not in sys.path:
            sys.path.insert(0, p)
    os.chdir(PKG)
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    runner = unittest.TextTestRunner(verbosity=1, resultclass=_TaggingResult)
    t0 = time.monotonic()
    res = runner.run(suite)
    sys.stdout.write("LEAKCHECK-RESULT %s\n" % json.dumps({
        "ran": res.testsRun, "failures": len(res.failures), "errors": len(res.errors),
        "skipped": len(res.skipped), "secs": round(time.monotonic() - t0, 2)}))
    sys.stdout.flush()
    return 0


# ---- the parent: find the processes of a root ------------------------------------------
_HZ = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def _uptime():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def all_pids():
    return set(int(d) for d in os.listdir("/proc") if d.isdigit())


def proc_info(pid, root):
    """``{pid, cmd, env test, age}`` when ``pid`` belongs to ``root``, else None."""
    rb = root.encode()
    envb = _read("/proc/%d/environ" % pid)
    cmd = _read("/proc/%d/cmdline" % pid)
    if envb is None or cmd is None:
        return None
    env = {}
    for item in envb.split(b"\0"):
        k, sep, v = item.partition(b"=")
        if sep:
            env[k] = v
    mine = (env.get(MARK.encode()) == rb or rb in cmd
            or any(v == rb or v.startswith(rb + b"/") for v in env.values()))
    if not mine:
        return None
    stat = _read("/proc/%d/stat" % pid) or b""
    age = None
    try:
        fields = stat.rsplit(b")", 1)[1].split()
        age = round(_uptime() - int(fields[19]) / float(_HZ), 1)
        state = fields[0].decode()
    except (IndexError, ValueError):
        state = "?"
    return {"pid": pid, "state": state, "age": age,
            "cmd": cmd.replace(b"\0", b" ").strip().decode("utf-8", "replace")[:300],
            "test": env.get(TEST_VAR.encode(), b"").decode("utf-8", "replace") or None}


def find(root, exclude):
    out = []
    for pid in sorted(all_pids() - exclude):
        info = proc_info(pid, root)
        if info is not None and info["state"] != "Z":
            out.append(info)
    return out


def wait_gone(pids, timeout):
    """Wait (pidfds, one deadline) until the pids exit or ``timeout`` passes."""
    fds = {}
    for pid in pids:
        try:
            fds[os.pidfd_open(pid)] = pid
        except OSError:
            pass
    end = time.monotonic() + timeout
    try:
        while fds:
            left = end - time.monotonic()
            if left <= 0:
                break
            r, _w, _x = select.select(list(fds), [], [], left)
            for fd in r:
                os.close(fd)
                del fds[fd]
    finally:
        for fd in fds:
            os.close(fd)


def check(target, grace=6.0, keep=False, timeout=900.0, verbose=False):
    """Run ``target`` in a child under a fresh root; return a report dict."""
    root = tempfile.mkdtemp(prefix="conmux-lc-", dir="/tmp")
    env = dict(os.environ)
    for k in ("CONMUX", "CONMUX_PANE", TEST_VAR):
        env.pop(k, None)
    env[MARK] = root
    env["TMPDIR"] = root
    env["PYTHONPATH"] = os.pathsep.join([ROOT, PKG] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    before = all_pids()
    t0 = time.monotonic()
    log = os.path.join(root, "leakcheck-child.log")
    with open(log, "wb") as out:
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--child", target],
                             env=env, cwd=PKG, stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT)
        try:
            p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    secs = time.monotonic() - t0
    exclude = before | {os.getpid()}
    left = find(root, exclude)
    if left:
        wait_gone([x["pid"] for x in left], grace)
        left = find(root, exclude)
    with open(log, "rb") as f:
        text = f.read().decode("utf-8", "replace")
    result = None
    for line in text.splitlines():
        if line.startswith("LEAKCHECK-RESULT "):
            result = json.loads(line.split(" ", 1)[1])
    if not keep:
        for x in left:
            try:
                os.kill(x["pid"], signal.SIGKILL)
            except OSError:
                pass
    rep = {"target": target, "status": p.returncode, "secs": round(secs, 1),
           "result": result, "leaked": left}
    if verbose or result is None or result["failures"] or result["errors"]:
        rep["log"] = text[-6000:]
    shutil.rmtree(root, ignore_errors=True)
    return rep


def modules():
    return sorted("tests." + n[:-3] for n in os.listdir(HERE)
                  if n.startswith("test_") and n.endswith(".py"))


def show(rep, out=sys.stdout):
    r = rep["result"] or {}
    out.write("%-40s %4ss ran %-4s fail %-2s err %-2s leaked %d\n" % (
        rep["target"], rep["secs"], r.get("ran", "?"), r.get("failures", "?"),
        r.get("errors", "?"), len(rep["leaked"])))
    for x in rep["leaked"]:
        out.write("    pid %-7d age %6ss  %s\n        test: %s\n"
                  % (x["pid"], x["age"], x["cmd"], x["test"]))
    if "log" in rep and (not rep["result"] or rep["result"]["failures"] or rep["result"]["errors"]):
        out.write("    --- child output (tail) ---\n")
        for line in rep["log"].splitlines()[-40:]:
            out.write("    | " + line + "\n")
    out.flush()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["--child"]:
        return child_main(argv[1:])
    grace, jobs, keep, strict, js = 6.0, 1, False, False, None
    targets = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--all":
            targets.extend(modules())
        elif a == "--grace":
            i += 1
            grace = float(argv[i])
        elif a == "-j":
            i += 1
            jobs = int(argv[i])
        elif a == "--keep":
            keep = True
        elif a == "--strict":
            strict = True
        elif a == "--json":
            i += 1
            js = argv[i]
        else:
            targets.append(a)
        i += 1
    if not targets:
        sys.stderr.write(__doc__)
        return 2
    if not sys.platform.startswith("linux"):
        sys.stderr.write("leakcheck: Linux only\n")
        return 2
    t0 = time.monotonic()
    reps = []
    if jobs <= 1:
        for t in targets:
            reps.append(check(t, grace, keep))
            show(reps[-1])
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(jobs) as ex:
            for rep in ex.map(lambda t: check(t, grace, keep), targets):
                reps.append(rep)
                show(rep)
    total = sum(len(r["leaked"]) for r in reps)
    bad = [r["target"] for r in reps if r["leaked"]]
    failed = [r["target"] for r in reps if not r["result"] or r["result"]["failures"]
              or r["result"]["errors"]]
    ran = sum((r["result"] or {}).get("ran", 0) for r in reps)
    sys.stdout.write("\nleakcheck: %d targets, %d tests, %d processes left by %d targets%s; "
                     "%d targets with failures/errors%s; %.0f s\n" % (
                         len(reps), ran, total, len(bad), (": " + ", ".join(bad)) if bad else "",
                         len(failed), (": " + ", ".join(failed)) if failed else "",
                         time.monotonic() - t0))
    if js:
        with open(js, "w") as f:
            json.dump(reps, f, indent=1)
    return 1 if total or (strict and failed) else 0


if __name__ == "__main__":
    sys.exit(main())

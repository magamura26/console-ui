"""Compare the pure-Python and Rust backends on the frame jobs and a few
micro measures; prints a Markdown table of py, rust and the change.

    python tools/core_compare.py [job ...]

Each measure runs in a fresh interpreter per backend (CONUI_CORE is read
once at import). Uses the frame jobs of ``tests.bench.perf prof``.
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS = ["scene_anim", "glass_anim", "home_anim", "datagrid_down",
        "datagrid_pgdn", "logs_down", "inputs_tab", "fixture_tab"]

MICRO = r'''
import time, random
from console_ui.screen import Screen
from console_ui import screen as S
PAL = {"winBg": "#000000", "text": "#cccccc", "accent": "#ff8800"}
def best(f, n):
    t = []
    for _ in range(5):
        a = time.perf_counter()
        for _ in range(n): f()
        t.append((time.perf_counter() - a) / n)
    return min(t) * 1e6
scr = Screen(200, 60)
def key():
    for i in range(0, 12000, 2):
        scr.ch[i] = "x"; scr.fg[i] = "accent" if i % 4 else "text"
    scr._dirty = bytearray(b"\x01") * 12000
    scr.render(PAL)
print("render keyframe 200x60", best(key, 20))
strs = ["Grüße 漢字 café %d ❤️" % i for i in range(5000)]
def seg():
    for s in strs: S.segments(s)
print("segments x5000", best(seg, 5))
def cel():
    for s in strs: S.cells(s)
print("cells x5000", best(cel, 5))
def info():
    S._WIDTH_CACHE.clear()
    for s in strs: S._str_info(s)
print("_str_info miss x5000", best(info, 5))
'''


def run(env_core, args):
    env = dict(os.environ, CONUI_CORE=env_core, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable] + args, cwd=ROOT, env=env,
                          capture_output=True, text=True, check=True).stdout


def frame(core, job):
    with tempfile.TemporaryDirectory() as d:
        out = run(core, ["-m", "tests.bench.perf", "prof", job, "--out", d])
    m = re.search(r"([\d.]+) ms/pass unprofiled", out)
    return float(m.group(1))


def micro(core):
    out = run(core, ["-c", MICRO])
    res = {}
    for line in out.splitlines():
        name, v = line.rsplit(" ", 1)
        res[name] = float(v)
    return res


def fmt(v, unit):
    return ("%.2f ms" % v) if unit == "ms" else ("%.0f us" % v)


def main(argv):
    jobs = argv or JOBS
    rows = []
    mp, mr = micro("py"), micro("rust")
    for k in mp:
        rows.append((k, mp[k], mr[k], "us"))
    for j in jobs:
        rows.append((j, frame("py", j), frame("rust", j), "ms"))
    print("| Measure | py | rust | change |")
    print("|---|---|---|---|")
    for name, p, r, u in rows:
        print("| %s | %s | %s | %+.1f%% |" % (name, fmt(p, u), fmt(r, u), (r - p) / p * 100))


if __name__ == "__main__":
    main(sys.argv[1:])

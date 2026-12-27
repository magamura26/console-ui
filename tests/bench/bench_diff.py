"""
bench_diff.py: ms per line diff (``widgets_diff.line_opcodes``).

Standalone tool (not a unittest):  python tests/bench/bench_diff.py [reps [nobig]]

Runs on the backend ``CONUI_CORE`` selects (py or rust) and prints it.

  repeated  both sides drawn from 20 distinct lines, no line unique: the
            input without anchors. 1 500 and 4 000 lines a side.
  edits     20 000 distinct lines, 5 % of them replaced, deleted or with a
            line inserted before them: the usual case.
  inserted  100 000 distinct lines, a line inserted after each: changes on
            one side only.
  removed   the same the other way round.
  tenth     a line inserted after every tenth of 100 000.
  double    ``inserted`` with empty lines, and one empty line in the old text:
            the search meets every insertion.
  big       only on the Rust backend: 200 000 lines a side of 20 distinct ones
            (the Python code takes minutes), and ``inserted``, ``removed`` and
            ``tenth`` of 1 000 000 lines.

Best of ``reps`` runs (default 3).
"""
import os
import random
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import console_ui  # noqa: E402
from console_ui.widgets_diff import line_opcodes  # noqa: E402


def repeated(n, seed=1):
    rnd = random.Random(seed)
    pool = ["    line of text number %d" % i for i in range(20)]
    return [rnd.choice(pool) for _ in range(n)], [rnd.choice(pool) for _ in range(n)]


def edits(n, share, seed=2):
    rnd = random.Random(seed)
    a = ["line %d of the file, some text" % i for i in range(n)]
    b = []
    for i, line in enumerate(a):
        if rnd.random() >= share:
            b.append(line)
            continue
        op = rnd.choice("rdi")
        if op == "r":
            b.append("changed %d" % i)
        elif op == "i":
            b.extend(("inserted %d" % i, line))
    return a, b


def spaced(n, every, new="new %d"):
    a = ["line %d of the file, some text" % i for i in range(n)]
    b = []
    for i, line in enumerate(a):
        b.append(line)
        if i % every == every - 1:
            b.append(new % i if "%" in new else new)
    return a, b


def one_sided(n):
    a, b = spaced(n, 1)
    return [("inserted", (a, b)), ("removed", (b, a)), ("tenth", spaced(n, 10))]


def best(fn, reps):
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t0)
    return min(out) * 1000.0


def main():
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    big = "nobig" not in sys.argv[2:]
    backend = console_ui.core_backend()
    print("Python %s, %s, backend %s" % (sys.version.split()[0], sys.platform, backend))
    cases = [("repeated", repeated(1500)), ("repeated", repeated(4000)),
             ("edits", edits(20000, 0.05))] + one_sided(100000)
    a, b = spaced(100000, 1, "")
    cases.append(("double", (a + [""], b + [""])))
    if backend == "rust" and big:
        cases += [("big", repeated(200000))] + one_sided(1000000)
    for name, (a, b) in cases:
        ops = line_opcodes(a, b)
        script = sum((o[2] - o[1]) + (o[4] - o[3]) for o in ops if o[0] != "equal")
        print("%-9s %7d / %7d lines %10.3f ms  %7d lines changed in %6d opcodes"
              % (name, len(a), len(b), best(lambda a=a, b=b: line_opcodes(a, b), reps),
                 script, len(ops)))


if __name__ == "__main__":
    main()

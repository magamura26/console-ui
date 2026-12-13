"""
Timing gate for the shipped syntax grammars: no line makes the pure-Python
tokenizer slow (regular-expression backtracking, "ReDoS").

Every ``console_ui/syntax/langs/*.json`` is tokenized on single lines of
``engine.MAX_LINE`` characters built from attack shapes (below), in every
program of the grammar: each state that can be on the stack (root and every
push or next target; a param state with a sample param) and each embed end
guard over an unknown embedded language. The tokenizer is the pure Python
one (``CONUI_SYNTAX_RUST=0``, ``CONUI_CORE=py``). A line may take at most
``BOUND`` seconds (a slow line is measured twice; the faster run counts).

Python's ``re`` cannot be interrupted, so the cases run in child processes
(this file run as a script), one per (grammar, program), ``WORKERS`` at a
time. A child prints the index of each case before it starts it and the
time of each slow case; the parent kills a child that is silent for
``STALL`` seconds, records the case as hung and starts a new child after it
(after ``MAX_HUNG`` hung cases the program is not run further).

Shapes ``prefix + unit*N + suffix`` filling ``MAX_LINE`` characters, over the
characters of ``ALPHABET`` (``!`` is a character no rule expects, so a match
that needs a closing character fails at the end of the line):

- every program: the named shapes (``NAMED``), each character ``c*N`` and
  ``c*N + "!"``, each unordered pair of distinct characters ``(x+y)*N``;
- the root state also, for each ordered pair: ``x + y*N + "!"`` and
  ``x*N + y``;
- ``CONUI_REDOS_FULL=1`` (about four times the work): every ordered pair
  ``(x+y)*N``, and in every program also ``x + y*N + "!"``, ``x*N + y``
  and ``x + y*N``.

Run as a script (``python tests/test_syntax_redos.py [LANG ...]``) it prints
every slow line.
"""
import os
import subprocess
import sys
import threading
import time

try:
    import queue
except ImportError:  # pragma: no cover
    import Queue as queue  # noqa: N813

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LANGS_DIR = os.path.join(REPO, "console_ui", "syntax", "langs")

#: Seconds one line may take.
BOUND = 0.5
#: A child silent this long is stuck in one case (reported as hung).
STALL = 8.0
#: Hung cases after which a program is not run further.
MAX_HUNG = 3
#: Children at a time.
WORKERS = max(2, min(12, (os.cpu_count() or 2) - 4))

ALPHABET = ["a", ".", ":", "-", "_", " ", "/", "\\", '"', "'",
            "<", "{", "[", "(", "=", "#", "*", "`"]

#: (prefix, unit, suffix): unit repeated to fill the line.
NAMED = [
    ("", "a.a.a.", ""),          # log: dotted name with no Exception/Error
    ("a", " ", ""),              # ini: key, then blanks
    ("{", "--", ""),             # toml
    ("{", "a", ">"),             # css
    ("<", "a:", "!"),            # bash
    ("", "a.", "("),
    ("", "a_", "!"),
    ("", "a: ", ""),
    ("", "a:", " "),
    ("", "a.a ", ""),
    ("", "- ", ""),
    ("", "* ", ""),
    ("", "[a](", ""),
    ("", "1.", ""),
    ("", "1e", ""),
    ("", "0x", ""),
    ("#", " ", "!"),
    ("a", "\t", "!"),
    ("", "a ", "="),
    ("", "a\t", ":"),
]


def _env():
    env = dict(os.environ)
    env["CONUI_SYNTAX_RUST"] = "0"
    env["CONUI_CORE"] = "py"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _full():
    return os.environ.get("CONUI_REDOS_FULL", "") == "1"


def lang_names():
    return sorted(f[:-5] for f in os.listdir(LANGS_DIR) if f.endswith(".json"))


def make_line(prefix, unit, suffix, n):
    room = n - len(prefix) - len(suffix)
    body = (unit * (room // len(unit) + 1))[:room]
    return prefix + body + suffix


def shapes(root, full):
    """The (prefix, unit, suffix) shapes of one program, in a fixed order."""
    out = list(NAMED)
    for c in ALPHABET:
        out.append(("", c, ""))
        out.append(("", c, "!"))
    for i, x in enumerate(ALPHABET):
        for j, y in enumerate(ALPHABET):
            if i < j or (full and i != j):
                out.append(("", x + y, ""))
    if root or full:
        for x in ALPHABET:
            for y in ALPHABET:
                if x != y:
                    out.append((x, y, "!"))
                    out.append(("", x, y))
                    if full:
                        out.append((x, y, ""))
    return out


def frame_states(lang):
    """The states that can be on the stack: root and every push or next
    target (a state that is only included never runs as a frame)."""
    names = {"root"}
    for st in lang.states.values():
        for r in st.flat:
            if r.push:
                names.update(r.push)
            if r.next:
                names.add(r.next)
    return names


def programs(lang):
    """[(label, state)]: one per frame state and one per embed end guard."""
    uses = {n for n, st in lang.states.items() if any(r.uses_param for r in st.flat)}
    frames = frame_states(lang)
    root = (lang.name, "root", None, None)
    out = []
    for sname in lang.states:
        if sname not in frames:
            continue
        param = "X" if sname in uses else None
        if sname == "root" and not param:
            out.append(("root", (root,)))
        else:
            out.append(("state %s" % sname, (root, (lang.name, sname, param, None))))
    for i in range(len(lang.embeds)):
        out.append(("embed %d end" % i, (root, ("", "code", None, (lang.name, i)))))
    return out


def _engine():
    import types
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    try:
        import termios  # noqa: F401
    except Exception:  # noqa: BLE001
        sys.modules["termios"] = types.ModuleType("termios")
        sys.modules["tty"] = types.ModuleType("tty")
    from console_ui.syntax import engine
    return engine


# --------------------------------------------------------------------------
# Child: python tests/test_syntax_redos.py --child LANG PROGRAM FIRST FULL
# --------------------------------------------------------------------------

def _child(name, prog, first, full):
    engine = _engine()
    from console_ui.syntax import _rust
    out = sys.stdout
    if _rust.ON:
        out.write("E the Rust tokenizer is on in the child\n")
        out.flush()
        return
    lang = engine.find_language(name)
    label, state = programs(lang)[prog]
    todo = shapes(label == "root", full)
    n = engine.MAX_LINE
    for i in range(first, len(todo)):
        p, u, s = todo[i]
        text = make_line(p, u, s, n)
        out.write("S %d\n" % i)
        out.flush()
        t0 = time.perf_counter()
        engine.tokenize_line_ids(lang, text, state)
        dt = time.perf_counter() - t0
        if dt > BOUND:
            t0 = time.perf_counter()
            engine.tokenize_line_ids(lang, text, state)
            dt = min(dt, time.perf_counter() - t0)
            if dt > BOUND:
                out.write("T %d %.3f\n" % (i, dt))
                out.flush()
    out.write("D\n")
    out.flush()


# --------------------------------------------------------------------------
# Parent
# --------------------------------------------------------------------------

def run_program(name, prog, full):
    """Run every case of one program in children. Returns (slow, error),
    slow = [(shape index, seconds, or None when hung)]."""
    slow = []
    first = 0
    while True:
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--child", name,
             str(prog), str(first), "1" if full else "0"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_env(),
            universal_newlines=True)
        lines = queue.Queue()

        def pump(f=proc.stdout, q=lines):
            for ln in f:
                q.put(ln)
            q.put(None)

        th = threading.Thread(target=pump)
        th.daemon = True
        th.start()
        current = None
        done = False
        hung = False
        other = []
        while True:
            try:
                ln = lines.get(timeout=STALL)
            except queue.Empty:
                hung = True
                break
            if ln is None:
                break
            parts = ln.split()
            if parts and parts[0] == "S":
                current = int(parts[1])
            elif parts and parts[0] == "T":
                slow.append((int(parts[1]), float(parts[2])))
            elif parts and parts[0] == "D":
                done = True
            else:
                other.append(ln.rstrip())
        if hung:
            proc.kill()
            proc.wait()
            if current is None:
                return slow, "child stalled before its first case"
            slow.append((current, None))
            if sum(1 for _i, t in slow if t is None) >= MAX_HUNG:
                return slow, None
            first = current + 1
            continue
        proc.wait()
        if not done:
            return slow, "child failed: %s" % "\n".join(other)[-2000:]
        return slow, None


_RESULTS = {}
_LOCK = threading.Lock()


def results(names=None):
    """{lang: [(label, shape, seconds or None)], or an error str}, for every
    shipped grammar (or *names*); computed once, WORKERS children at a time."""
    with _LOCK:
        if _RESULTS:
            return _RESULTS
        engine = _engine()
        full = _full()
        jobs = []
        labels = {}
        for nm in names or lang_names():
            progs = programs(engine.find_language(nm))
            labels[nm] = progs
            _RESULTS[nm] = []
            jobs += [(nm, k) for k in range(len(progs))]
        # biggest grammars first, so the tail is short
        jobs.sort(key=lambda j: -len(labels[j[0]]))
        jl = threading.Lock()
        got = []

        def worker():
            while True:
                with jl:
                    if not jobs:
                        return
                    nm, k = jobs.pop(0)
                r = run_program(nm, k, full)
                with jl:
                    got.append((nm, k, r))

        ths = [threading.Thread(target=worker) for _ in range(WORKERS)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        for nm, k, (slow, err) in got:
            label = labels[nm][k][0]
            if err is not None:
                _RESULTS[nm] = "%s %s: %s" % (nm, label, err)
                continue
            if isinstance(_RESULTS[nm], str):
                continue
            todo = shapes(label == "root", full)
            for i, t in slow:
                _RESULTS[nm].append((label, todo[i], t))
        return _RESULTS


def problems(name):
    """Lines of *name* over the bound, as text (empty when none)."""
    r = results()[name]
    if isinstance(r, str):
        return [r]
    return ["%s %s: %r + %r*N + %r: %s" % (
        name, label, p, u, s, "hung (> %.0f s)" % STALL if t is None else "%.2f s" % t)
        for label, (p, u, s), t in r]


def pytest_generate_tests(metafunc):  # pragma: no cover - pytest hook
    if "lang_name" in metafunc.fixturenames:
        metafunc.parametrize("lang_name", lang_names())


def test_grammar_lines_are_fast(lang_name):
    msgs = problems(lang_name)
    assert not msgs, "lines slower than %.1f s:\n%s" % (BOUND, "\n".join(msgs))


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--child":
        _child(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5] == "1")
    else:
        t0 = time.time()
        bad = 0
        names = sys.argv[1:] or lang_names()
        results(names)
        for nm in names:
            msgs = problems(nm)
            bad += len(msgs)
            print("%s: %s" % (nm, "ok" if not msgs else "%d slow" % len(msgs)))
            for m in msgs:
                print("  " + m)
        print("%.1f s" % (time.time() - t0))
        sys.exit(1 if bad else 0)

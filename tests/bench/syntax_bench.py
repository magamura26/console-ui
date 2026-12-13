"""
syntax_bench.py - benchmarks for syntax highlighting.

    python -m tests.bench.syntax_bench <subcommand> [--json OUT] [--reps 9]

Subcommands
  frame     frame cost of TextArea, TextView and MarkdownView at 200x60
            (G1 baseline; G2 repeats it with ``--highlight``)
  tokenize  tokenizer throughput per language: each shipped sample
            repeated to ~500 KB, line by line and in 60-line calls
  cold      cold screen highlight: fresh Highlighter, 60 x 80 Python screen
            (programs compiled, and with every program dropped first)
  key       re-highlight after one keystroke (state unchanged; a triple quote
            opening a string over 60 visible lines; a whole TextArea
            keystroke + draw, highlighter on and off)
  big       100 000-line file: warm screen with known states, cold jump to
            the end (approximate), exact via refine, memory (tracemalloc)
  profile   cProfile share of highlight painting in a highlighted frame
  gate      every bench x configuration (py, rust, rust-nokernel), each run
            a fresh process, interleaved rounds; g2-<box>-<config>.json
  compare   markdown table of the numeric leaves of two JSON files

The backend is chosen by the environment, read at import: ``CONUI_CORE=py``
(no accelerator at all: Screen, settle, render and tokenizer in Python),
``CONUI_CORE=rust`` with ``CONUI_SYNTAX_RUST=1`` (accelerator and the
tokenizer kernel) or ``=0`` (accelerator, Python tokenizer). The JSON
environment block records ``core_backend`` and ``kernel_on``.

Method (copied from bench_render.py): every number is the median of
``--reps`` runs (default 9; ``big`` 5) after ``--warmup`` untimed runs
(default 3; ``tokenize`` and ``big`` 1). ``gate`` takes the median of the
per-run medians over ``--rounds``.

``frame`` measures, per widget filling the screen, what App._compose and
App.repaint do every frame: frame mode (``begin_frame``), ``Screen.clear()``
and ``widget.draw()``, ``end_frame``, ``App._settle_dirty`` against the
frame-start snapshot (Rust ``settle_rows`` under CONUI_CORE=rust), then
``Screen.render()``. Two scenarios: ``still`` (nothing changes, the render
emits almost nothing) and ``scroll`` (the view's ``top`` alternates by one
row every frame, so every text row is repainted). It reports separately

  draw_ms         clear + widget.draw into the Screen (frame mode)
  settle_ms       App._settle_dirty
  render_ms       Screen.render (dirty cells only)
  frame_ms        draw + settle + render of the same run (median of sums)
  full_render_ms  Screen.render(full=True) of the drawn frame (a keyframe)
  bytes, full_bytes   UTF-8 size of the two render outputs

The documents are synthetic and deterministic (seeded generator), so runs
on different commits and boxes measure the same text.

The environment block records Python, platform, CONUI_CORE and
core_backend(), the commit id and the date. Reporting rule:
raw numbers for pure Python and Rust, the difference and the % change.

Stdlib only, Python 3.9 compatible.
"""
import argparse
import datetime
import json
import os
import platform
import random
import subprocess
import sys
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import _accel  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets_ext import MarkdownView, TextView  # noqa: E402
from console_ui.widgets_input import TextArea  # noqa: E402

PAL = THEMES["syard"]
DEFAULT_COLS, DEFAULT_ROWS = 200, 60
PY_LINES, MD_LINES = 2000, 1000
NA = "n/a"


# ---- documents -------------------------------------------------------------

_WORDS = ("value index count result buffer state token span line text width "
          "height row col style theme cache offset start end name item key "
          "node parent child source target window screen frame cell").split()


def _ident(rnd):
    return "_".join(rnd.choice(_WORDS) for _ in range(rnd.randint(1, 3)))


def _expr(rnd):
    kind = rnd.randint(0, 6)
    if kind == 0:
        return '"%s %s"' % (rnd.choice(_WORDS), rnd.choice(_WORDS))
    if kind == 1:
        return str(rnd.randint(0, 100000))
    if kind == 2:
        return "%s(%s, %s)" % (_ident(rnd), _ident(rnd), rnd.randint(0, 99))
    if kind == 3:
        return "[%s for %s in %s if %s]" % (_ident(rnd), "x", _ident(rnd), "x")
    if kind == 4:
        return "self.%s + %d * %s" % (_ident(rnd), rnd.randint(1, 9), _ident(rnd))
    if kind == 5:
        return "{%r: %s, %r: %s}" % (rnd.choice(_WORDS), _ident(rnd),
                                     rnd.choice(_WORDS), rnd.randint(0, 9))
    return "%s.%s(%s)" % (_ident(rnd), _ident(rnd), _ident(rnd))


def python_source(n_lines=PY_LINES, seed=1):
    """Deterministic Python-looking source of ``n_lines`` lines: classes,
    methods, docstrings, comments, strings, numbers, comprehensions, a few
    lines wider than 200 columns."""
    rnd = random.Random(seed)
    out = ['"""Synthetic module for the syntax benchmarks."""',
           "import os", "import re", "import sys", ""]
    while len(out) < n_lines:
        out.append("")
        out.append("class %s(object):" % "".join(
            w.title() for w in _ident(rnd).split("_")))
        out.append('    """%s %s %s."""' % tuple(rnd.choice(_WORDS) for _ in range(3)))
        for _ in range(rnd.randint(2, 5)):
            out.append("")
            out.append("    def %s(self, %s, %s=None):" % (_ident(rnd), _ident(rnd), _ident(rnd)))
            out.append('        """Return the %s of the %s.' % (rnd.choice(_WORDS), rnd.choice(_WORDS)))
            out.append("")
            out.append("        %s %s %s." % tuple(rnd.choice(_WORDS) for _ in range(3)))
            out.append('        """')
            for _ in range(rnd.randint(3, 12)):
                r = rnd.random()
                if r < 0.12:
                    out.append("        # %s %s %s" % tuple(rnd.choice(_WORDS) for _ in range(3)))
                elif r < 0.25:
                    out.append("        if %s is not None and %s > %d:" % (
                        _ident(rnd), _ident(rnd), rnd.randint(0, 50)))
                    out.append("            return %s" % _expr(rnd))
                elif r < 0.33:
                    out.append("        for %s in range(%d):" % (_ident(rnd), rnd.randint(1, 99)))
                    out.append("            %s += %s  # %s" % (_ident(rnd), _expr(rnd), rnd.choice(_WORDS)))
                elif r < 0.36:
                    out.append("        %s = (%s)" % (_ident(rnd), " + ".join(
                        _expr(rnd) for _ in range(rnd.randint(6, 10)))))
                else:
                    out.append("        %s = %s" % (_ident(rnd), _expr(rnd)))
            out.append("        return %s" % _expr(rnd))
    return "\n".join(out[:n_lines])


def markdown_source(n_lines=MD_LINES, seed=2):
    """Deterministic Markdown of about ``n_lines`` lines: headings,
    paragraphs with inline code / emphasis / links, bullet and numbered
    lists, block quotes and fenced code blocks (python, json, sh, none)."""
    rnd = random.Random(seed)
    code = python_source(400, seed + 10).split("\n")
    out = ["# Synthetic document", ""]
    sec = 0
    while len(out) < n_lines:
        sec += 1
        out += ["## Section %d: %s %s" % (sec, rnd.choice(_WORDS), rnd.choice(_WORDS)), ""]
        for _ in range(rnd.randint(1, 3)):
            words = []
            for _ in range(rnd.randint(30, 80)):
                w = rnd.choice(_WORDS)
                r = rnd.random()
                if r < 0.05:
                    w = "`%s()`" % w
                elif r < 0.09:
                    w = "**%s**" % w
                elif r < 0.12:
                    w = "*%s*" % w
                elif r < 0.14:
                    w = "[%s](#section-%d)" % (w, rnd.randint(1, 20))
                words.append(w)
            # source lines of about 90 columns, wrapped again by the view
            line = []
            for w in words:
                line.append(w)
                if sum(len(x) + 1 for x in line) > 90:
                    out.append(" ".join(line))
                    line = []
            if line:
                out.append(" ".join(line))
            out.append("")
        r = rnd.random()
        if r < 0.35:
            for i in range(rnd.randint(3, 8)):
                out.append("- %s %s `%s`" % (rnd.choice(_WORDS), rnd.choice(_WORDS), _ident(rnd)))
            out.append("")
        elif r < 0.5:
            for i in range(rnd.randint(3, 6)):
                out.append("%d. %s %s" % (i + 1, rnd.choice(_WORDS), rnd.choice(_WORDS)))
            out.append("")
        elif r < 0.6:
            out += ["> %s %s %s" % tuple(rnd.choice(_WORDS) for _ in range(3)), ""]
        lang = rnd.choice(("python", "python", "json", "sh", ""))
        out.append("```" + lang)
        if lang == "json":
            out += ['{"%s": %d, "%s": [1, 2, 3], "%s": "%s"}' % (
                rnd.choice(_WORDS), rnd.randint(0, 99), rnd.choice(_WORDS),
                rnd.choice(_WORDS), rnd.choice(_WORDS)) for _ in range(rnd.randint(3, 8))]
        elif lang == "sh":
            out += ["%s --%s %s | grep %s" % (rnd.choice(_WORDS), rnd.choice(_WORDS),
                                             rnd.choice(_WORDS), rnd.choice(_WORDS))
                    for _ in range(rnd.randint(2, 6))]
        else:
            a = rnd.randint(0, len(code) - 30)
            out += code[a:a + rnd.randint(8, 25)]
        out += ["```", ""]
    return "\n".join(out[:n_lines])


# ---- environment -----------------------------------------------------------

def _win_path(path):
    """``D:/x`` as WSL sees it (``/mnt/d/x``) when the first does not exist."""
    if not os.path.exists(path) and len(path) > 2 and path[1] == ":":
        alt = "/mnt/%s%s" % (path[0].lower(), path[2:].replace("\\", "/"))
        if os.path.exists(alt):
            return alt
    return path


def _commit_from_files():
    """The HEAD commit read from the files: WSL's git cannot follow a
    worktree's ``gitdir: D:/...`` written by Windows git."""
    try:
        gd = os.path.join(REPO, ".git")
        if os.path.isfile(gd):
            with open(gd, encoding="utf-8") as f:
                gd = _win_path(f.read().split("gitdir:", 1)[1].strip())
        common = gd
        if os.path.isfile(os.path.join(gd, "commondir")):
            with open(os.path.join(gd, "commondir"), encoding="utf-8") as f:
                common = _win_path(os.path.normpath(os.path.join(gd, f.read().strip())))
        with open(os.path.join(gd, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if not head.startswith("ref:"):
            return head[:7]
        ref = head[4:].strip()
        for base in (gd, common):
            fn = os.path.join(base, *ref.split("/"))
            if os.path.isfile(fn):
                with open(fn, encoding="utf-8") as f:
                    return f.read().strip()[:7]
        with open(os.path.join(common, "packed-refs"), encoding="utf-8") as f:
            for line in f:
                if line.rstrip().endswith(" " + ref):
                    return line.split()[0][:7]
    except Exception:  # noqa: BLE001
        pass
    return None


def environment():
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO,
            stderr=subprocess.DEVNULL).decode().strip() or None
    except Exception:  # noqa: BLE001
        commit = None
    if commit is None:
        commit = _commit_from_files()
    try:
        dirty = bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO,
            stderr=subprocess.DEVNULL).decode().strip())
    except Exception:  # noqa: BLE001
        dirty = None
    return {
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "CONUI_CORE": os.environ.get("CONUI_CORE"),
        "core_backend": _accel.core_backend(),
        "core_module": getattr(_accel.core, "__file__", None),
        "core_abi": getattr(_accel.core, "CORE_ABI", None),
        "commit": commit,
        "dirty": dirty,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
    }


# ---- helpers ---------------------------------------------------------------

class _FakeApp:
    """The App attributes the measured widgets read."""
    zebra = True
    palette = PAL       # a highlighting TextArea hands it to its highlighter

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def try_highlight(widget, language, line_numbers=True):
    """Attach a syntax highlighter and line numbers when that API exists.
    Returns a short description, or ``"n/a"`` when it does not (yet)."""
    if isinstance(widget, MarkdownView):    # its fences name their own languages
        if not hasattr(widget, "code_highlight"):
            return NA
        widget.code_highlight = True
        return "fenced code"
    if language is None:
        return NA
    try:
        from console_ui.syntax import Highlighter  # noqa: WPS433
        hl = Highlighter(language)
        if not hasattr(widget, "highlighter"):
            return NA
        widget.highlighter = hl
        if line_numbers and hasattr(widget, "line_numbers"):
            widget.line_numbers = True
        return "Highlighter(%r)%s" % (language, " + line_numbers"
                                      if getattr(widget, "line_numbers", False) else "")
    except (ImportError, AttributeError, TypeError, ValueError, KeyError):
        return NA


# ---- frame -----------------------------------------------------------------

def make_widgets(cols, rows, py_lines, md_lines):
    """``[(name, widget, focused, language)]`` filling a cols x rows screen."""
    src = python_source(py_lines)
    n = src.count("\n") + 1
    ta = TextArea(0, 0, cols, rows, text=src, wrap=False)
    ta.row, ta.col = n // 2, 8          # caret in the middle: draw scrolls there
    tv = TextView(0, 0, cols, rows, lines=src.split("\n"), title="source", wrap=False)
    tv.top = max(0, n // 2 - rows // 2)
    md = MarkdownView(0, 0, cols, rows, text=markdown_source(md_lines), title="doc")
    return [("TextArea", ta, True, "python"),
            ("TextView", tv, False, "python"),
            ("MarkdownView", md, False, None)]


def _snapshot(scr):
    return (list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at), bytearray(scr._dirty))


def _frame_one(widget, focused, cols, rows, reps, warmup, scroll):
    """One widget, App-style frames (see the module docstring)."""
    app = _FakeApp(cols, rows)
    scr = Screen(cols, rows)
    if isinstance(widget, MarkdownView) and widget.top == 0:
        # land somewhere in the middle of the laid-out document
        widget.top = max(0, len(widget._rows()) // 2)
    scr.clear()
    widget.draw(scr, PAL, app, focused)
    hl = getattr(widget, "highlighter", None)
    if hl is not None and hasattr(hl, "refine"):
        # warm cache: exact start states first, so no idle refine slice (a
        # jump far into the text is approximate at first) lands in the timing
        hl.refine(1e9)
        scr.clear()
        widget.draw(scr, PAL, app, focused)
    scr.render(PAL)
    base_top = widget.top
    keys = ("draw_ms", "settle_ms", "render_ms", "frame_ms", "full_render_ms")
    samples = dict((k, []) for k in keys)
    nbytes = full_bytes = 0
    for i in range(warmup + reps):
        if scroll:
            widget.top = base_top + ((i + 1) % 2)
        # App._compose copies the frame-start snapshot (often skipped there,
        # see _snap_at); here it is taken outside the timed region.
        ch0, fg0, bg0, at0, dirty0 = _snapshot(scr)
        t0 = time.perf_counter()
        scr.begin_frame()
        try:
            scr.clear()
            widget.draw(scr, PAL, app, focused)
        finally:
            scr.end_frame()
        t1 = time.perf_counter()
        App._settle_dirty(scr, ch0, fg0, bg0, at0, dirty0)
        t2 = time.perf_counter()
        out = scr.render(PAL)
        t3 = time.perf_counter()
        full = scr.render(PAL, full=True)
        t4 = time.perf_counter()
        if i < warmup:
            continue
        samples["draw_ms"].append((t1 - t0) * 1000.0)
        samples["settle_ms"].append((t2 - t1) * 1000.0)
        samples["render_ms"].append((t3 - t2) * 1000.0)
        samples["frame_ms"].append((t3 - t0) * 1000.0)
        samples["full_render_ms"].append((t4 - t3) * 1000.0)
        nbytes = len(out.encode("utf-8"))
        full_bytes = len(full.encode("utf-8"))
    widget.top = base_top
    r = dict((k, _median(samples[k])) for k in keys)
    r.update(bytes=nbytes, full_bytes=full_bytes, samples=samples)
    return r


SCENARIOS = ("still", "scroll")


def run_frame(cols=DEFAULT_COLS, rows=DEFAULT_ROWS, reps=9, warmup=3,
              py_lines=PY_LINES, md_lines=MD_LINES, highlight=False,
              line_numbers=True):
    """Frame cost of the three widgets; returns the JSON-ready dict.
    ``highlight`` attaches a Highlighter (plus line numbers unless
    ``line_numbers`` is False) where the widget takes one."""
    results = {}
    for name, w, focused, lang in make_widgets(cols, rows, py_lines, md_lines):
        if isinstance(w, MarkdownView) and hasattr(w, "code_highlight"):
            w.code_highlight = False        # on by default: off is the baseline
        hl = try_highlight(w, lang, line_numbers) if highlight else None
        if highlight and hl == NA:
            results[name] = {"highlight": NA}
            continue
        r = {"highlight": hl}
        for sc in SCENARIOS:
            r[sc] = _frame_one(w, focused, cols, rows, reps, warmup, sc == "scroll")
        if isinstance(w, MarkdownView):
            r["doc_lines"] = w.text.count("\n") + 1
        else:
            r["doc_lines"] = len(w.lines)
        r["display_rows"] = len(w._rows())
        results[name] = r
    return {
        "bench": "frame",
        "size": [cols, rows],
        "reps": reps,
        "warmup": warmup,
        "highlight": bool(highlight),
        "line_numbers": bool(highlight and line_numbers),
        "palette": "syard",
        "scenarios": list(SCENARIOS),
        "env": environment(),
        "results": results,
    }


def print_frame(data):
    env = data["env"]
    print("syntax_bench frame - %dx%d, median of %d (warmup %d), Python %s, "
          "core %s (CONUI_CORE=%s), commit %s, %s"
          % (data["size"][0], data["size"][1], data["reps"], data["warmup"],
             env["python"], env["core_backend"], env["CONUI_CORE"], env["commit"],
             env["platform"]))
    print()
    fmt = "%-14s %-7s %8s %9s %9s %9s %9s %7s %9s  %s"
    hdr = fmt % ("widget", "frame", "draw ms", "settle ms", "render ms", "frame ms",
                 "full ms", "bytes", "full B", "highlight")
    print(hdr)
    print("-" * len(hdr))
    for name, r in data["results"].items():
        for sc in SCENARIOS:
            m = r.get(sc)
            if m is None:
                print(fmt % ((name, sc) + (NA,) * 7 + (r.get("highlight"),)))
                continue
            print(fmt % (name, sc, "%.3f" % m["draw_ms"], "%.3f" % m["settle_ms"],
                         "%.3f" % m["render_ms"], "%.3f" % m["frame_ms"],
                         "%.3f" % m["full_render_ms"], m["bytes"], m["full_bytes"],
                         r["highlight"] or "off"))


# ---- shared for the G2 benches ----------------------------------------------

def _syntax():
    """The syntax modules, imported late (``frame`` runs without them)."""
    from console_ui.syntax import _rust, engine  # noqa: WPS433
    return engine, _rust


def _kernel_info():
    engine, _rust = _syntax()
    return {"kernel_available": _rust.available(), "kernel_on": _rust.enabled()}


def _envelope(bench, reps, warmup, results, **extra):
    d = {"bench": bench, "reps": reps, "warmup": warmup,
         "env": environment(), "results": results}
    d["env"].update(_kernel_info())
    d.update(extra)
    return d


def _timed(fn, reps, warmup, setup=None):
    """Median and samples (ms) of ``fn(state)``; ``setup()`` (untimed) makes
    the state of each run."""
    xs = []
    for i in range(warmup + reps):
        st = setup() if setup is not None else None
        t0 = time.perf_counter()
        fn(st)
        dt = (time.perf_counter() - t0) * 1000.0
        if i >= warmup:
            xs.append(dt)
    return _median(xs), xs


SAMPLES_DIR = os.path.join(REPO, "tests", "syntax")


def samples():
    """``[(language, sample path)]`` of the shipped languages' golden samples."""
    out = []
    for name in sorted(os.listdir(SAMPLES_DIR)):
        d = os.path.join(SAMPLES_DIR, name)
        if name.startswith("_") or not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".tokens"):
                out.append((name, os.path.join(d, fn)))
                break
    return out


def _read_lines(path):
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    return [x[:-1] if x.endswith("\r") else x for x in text.split("\n")]


def python_sample_screen(rows=60, cols=80):
    """The cold-screen text: the first ``rows`` lines of the shipped Python
    sample (repeated if shorter), each cut to ``cols`` characters."""
    lines = _read_lines(os.path.join(SAMPLES_DIR, "python", "sample.py"))
    out = []
    while len(out) < rows:
        out.extend(lines)
    return [x[:cols] for x in out[:rows]]


# ---- tokenize ----------------------------------------------------------------

def run_tokenize(reps=9, warmup=1, target_bytes=500000, chunk=60, langs=None):
    """Tokenizer throughput per language over its sample repeated to about
    ``target_bytes``: line by line (``tokenize_line_ids``, state carried) and
    in ``chunk``-line calls (``tokenize_lines_ids``)."""
    engine, _rust = _syntax()
    results = {}
    for lang, path in samples():
        if langs and lang not in langs:
            continue
        base = engine.find_language(lang)
        lines = _read_lines(path)
        nbytes = sum(len(x.encode("utf-8")) + 1 for x in lines)
        rep = max(1, -(-target_bytes // nbytes))
        doc = lines * rep
        n, size = len(doc), nbytes * rep

        def per_line(_):
            st = None
            tok = engine.tokenize_line_ids
            for x in doc:
                st = tok(base, x, st)[1]

        def chunks(_):
            st = None
            tok = engine.tokenize_lines_ids
            for i in range(0, n, chunk):
                st = tok(base, doc[i:i + chunk], st)[1][-1]

        r = {"sample": os.path.relpath(path, REPO).replace("\\", "/"),
             "lines": n, "bytes": size, "repeat": rep}
        for key, fn in (("line", per_line), ("chunk%d" % chunk, chunks)):
            ms, xs = _timed(fn, reps, warmup)
            r[key] = {"ms": ms, "lines_per_s": n / (ms / 1000.0),
                      "mb_per_s": size / (ms / 1000.0) / 1e6,
                      "us_per_line": ms * 1000.0 / n, "samples": xs}
        results[lang] = r
    return _envelope("tokenize", reps, warmup, results, target_bytes=target_bytes,
                     chunk=chunk)


def print_tokenize(data):
    env = data["env"]
    print("syntax_bench tokenize - ~%d KB per language, median of %d, Python %s, core %s, "
          "kernel %s" % (data["target_bytes"] // 1000, data["reps"], env["python"],
                         env["core_backend"], "on" if env["kernel_on"] else "off"))
    ck = "chunk%d" % data["chunk"]
    fmt = "%-11s %7s %12s %8s %12s %8s"
    print(fmt % ("language", "lines", "line l/s", "MB/s", ck + " l/s", "MB/s"))
    for lang, r in data["results"].items():
        print(fmt % (lang, r["lines"], "%.0f" % r["line"]["lines_per_s"],
                     "%.2f" % r["line"]["mb_per_s"], "%.0f" % r[ck]["lines_per_s"],
                     "%.2f" % r[ck]["mb_per_s"]))


# ---- cold ----------------------------------------------------------------------

def _purge_compiled():
    """Forget every compiled program: engine, ``re`` cache, kernel engines and
    the pattern translations."""
    import re
    engine, _rust = _syntax()
    engine.clear_compiled()
    re.purge()
    tc = getattr(_rust, "_tcache", None)
    if tc is not None:
        tc.clear()


def run_cold(reps=9, warmup=3, rows=60, cols=80):
    """Cold screen highlight: a fresh Highlighter attached to a 60 x 80
    Python screen, ``spans`` for every line (what the first highlighted frame
    asks). ``cold_ms`` with the language's programs compiled (a second file
    of a language already used), ``compile_ms`` with every program, regex
    and kernel engine dropped first (the first file of the process),
    ``tokenize_ms`` the bare ``tokenize_lines_ids`` of the same lines."""
    engine, _rust = _syntax()
    from console_ui.syntax import Highlighter  # noqa: WPS433
    lines = python_sample_screen(rows, cols)
    base = engine.find_language("python")

    def fresh():
        hl = Highlighter(base)
        hl.attach(lines.__getitem__, lambda: len(lines))
        return hl

    def screen(hl):
        for i, x in enumerate(lines):
            hl.spans(i, x)

    def compiled_fresh():
        _purge_compiled()
        return fresh()

    res = {"rows": rows, "cols": cols, "chars": sum(len(x) for x in lines)}
    res["cold_ms"], s1 = _timed(screen, reps, warmup, fresh)
    res["compile_ms"], s2 = _timed(screen, reps, warmup, compiled_fresh)
    res["tokenize_ms"], s3 = _timed(lambda _: engine.tokenize_lines_ids(base, lines),
                                    reps, warmup)
    res["samples"] = {"cold_ms": s1, "compile_ms": s2, "tokenize_ms": s3}
    return _envelope("cold", reps, warmup, {"python_screen": res})


# ---- key -------------------------------------------------------------------------

def _keystroke_line(lines, start):
    """First line at or after ``start`` that starts (after its indent) with an
    identifier: typing in it leaves the line's end state unchanged."""
    import re
    rx = re.compile(r"^\s*[a-z_]{3}")
    for i in range(start, len(lines)):
        if rx.match(lines[i]) and '"' not in lines[i] and "'" not in lines[i]:
            return i
    return start


def run_key(reps=9, warmup=3, rows=60, doc_lines=PY_LINES, cols=DEFAULT_COLS):
    """Re-highlight after one keystroke, the highlighter warm (every start
    state up to the screen known, the screen's spans cached) on a 60-line
    screen in the middle of a 2 000-line Python document:

    - ``same_state``: a character typed into an identifier (line 30 of the
      screen): ``invalidate`` + ``spans`` of the 60 visible lines;
    - ``open_string``: ``\"\"\"`` typed at the start of the screen's first
      line, so the lines below change state (they re-tokenize);
    - ``textarea``: the whole keystroke in a 200x60 TextArea, ``on_key("x")``
      + ``draw``, highlighter on and off (what the user waits for).
    """
    engine, _rust = _syntax()
    from console_ui.syntax import Highlighter  # noqa: WPS433
    base = engine.find_language("python")
    src = python_source(doc_lines).split("\n")
    top = len(src) // 2
    vis = range(top, top + rows)

    def warm(edit_line, insert_at, text):
        lines = list(src)
        hl = Highlighter(base)
        hl.attach(lines.__getitem__, lambda: len(lines))
        for j in range(vis[-1] + 1):    # every start state known (exact)
            hl.spans(j, lines[j])
        t0 = hl.tokenized
        line = lines[edit_line]
        k = insert_at(line)
        lines[edit_line] = line[:k] + text + line[k:]
        return hl, lines, edit_line, t0

    tok = {}

    def rehighlight(st):
        hl, lines, i, t0 = st
        hl.invalidate(i)
        for j in vis:
            hl.spans(j, lines[j])
        tok["n"] = hl.tokenized - t0

    res = {"rows": rows, "doc_lines": len(src), "top": top}
    kl = _keystroke_line(src, top + rows // 2)
    indent = lambda s: len(s) - len(s.lstrip()) + 1  # noqa: E731
    ms, xs = _timed(rehighlight, reps, warmup, lambda: warm(kl, indent, "x"))
    res["same_state"] = {"ms": ms, "line": kl - top, "tokenized": tok["n"], "samples": xs}
    ms, xs = _timed(rehighlight, reps, warmup, lambda: warm(top, lambda s: 0, '"""'))
    res["open_string"] = {"ms": ms, "line": 0, "tokenized": tok["n"], "samples": xs}

    # the whole keystroke in a TextArea
    app = _FakeApp(cols, rows)
    for name, on in (("textarea_plain", False), ("textarea_highlight", True)):
        def setup(on=on):
            ta = TextArea(0, 0, cols, rows, text="\n".join(src), wrap=False)
            ta.row, ta.col = kl, indent(src[kl])
            if on:
                ta.highlighter = Highlighter(base)
            scr = Screen(cols, rows)
            ta.draw(scr, PAL, app, True)
            if on:                      # exact states, nothing left to refine
                ta.highlighter.refine(1e9)
                ta.draw(scr, PAL, app, True)
            return ta, scr

        def stroke(st):
            ta, scr = st
            ta.on_key("x", app)
            scr.begin_frame()
            try:
                scr.clear()
                ta.draw(scr, PAL, app, True)
            finally:
                scr.end_frame()

        ms, xs = _timed(stroke, reps, warmup, setup)
        res[name] = {"ms": ms, "samples": xs}
    return _envelope("key", reps, warmup, {"python": res})


# ---- big ---------------------------------------------------------------------------

def _rss_free_tracemalloc(fn):
    """``(result, current bytes, peak bytes)`` traced while ``fn()`` runs."""
    import gc
    import tracemalloc
    gc.collect()
    tracemalloc.start()
    try:
        base, _ = tracemalloc.get_traced_memory()
        r = fn()
        gc.collect()
        cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return r, cur - base, peak - base


def run_big(reps=5, warmup=1, n_lines=100000, rows=60, window=4000, mem_lines=10000):
    """A 100 000-line Python file through LineSourceHighlighter:

    - ``warm_screen_ms``: every start state known (walked once), a screen
      whose spans are not cached (60 tokenized lines, tops 5 000 apart);
      ``cached_screen_ms`` the same screen again (cache hits only);
    - ``jump_end_ms``: a fresh highlighter, ``visible`` of the last screen
      (approximate: resync line or root); ``refine_ms`` the exact walk of
      the whole file (``refine`` without a time limit) and ``exact_end_ms``
      jump + refine + the exact screen;
    - memory (tracemalloc): ``per_line_b`` spans of ``mem_lines`` lines kept
      in the cache (window large enough), per line; ``total_100k_b`` the
      highlighter after the full walk with a full ``window`` of cached spans.
    """
    engine, _rust = _syntax()
    from console_ui.syntax import Highlighter, LineSourceHighlighter  # noqa: WPS433
    base = engine.find_language("python")
    src = python_source(n_lines).split("\n")
    n = len(src)
    count = src.__len__
    get = src.__getitem__
    engine.tokenize_lines_ids(base, src[:2000])     # programs compiled

    def walked():
        hl = LineSourceHighlighter(base, get, count, window=window)
        hl.visible(n - rows, rows)
        while not hl.refine(1e9):
            pass
        return hl

    res = {"lines": n, "rows": rows, "window": window}
    hl = walked()
    tops = iter(range(0, n - rows, 5000))
    holder = {}

    def warm_screen(_):
        t = next(tops, None)
        if t is None:
            t = 2500
        holder["top"] = t
        hl.visible(t, rows)

    t0 = hl.tokenized
    res["warm_screen_ms"], s1 = _timed(warm_screen, reps, warmup)
    res["warm_screen_tokenized"] = (hl.tokenized - t0) // (reps + warmup)
    res["cached_screen_ms"], s2 = _timed(lambda _: hl.visible(holder["top"], rows),
                                         reps, warmup)

    def fresh():
        return LineSourceHighlighter(base, get, count, window=window)

    info = {}

    def jump(h):
        h.visible(n - rows, rows)
        info["approximate"] = h.approximate
        info["tokenized"] = h.tokenized

    res["jump_end_ms"], s3 = _timed(jump, reps, warmup, fresh)
    res["jump_end_approximate"] = info["approximate"]
    res["jump_end_tokenized"] = info["tokenized"]

    parts = {"jump": [], "refine": [], "screen": []}
    for i in range(warmup + reps):
        h = fresh()
        t0 = time.perf_counter()
        h.visible(n - rows, rows)
        t1 = time.perf_counter()
        while not h.refine(1e9):
            pass
        t2 = time.perf_counter()
        h.visible(n - rows, rows)
        t3 = time.perf_counter()
        if i >= warmup:
            parts["jump"].append((t1 - t0) * 1000.0)
            parts["refine"].append((t2 - t1) * 1000.0)
            parts["screen"].append((t3 - t2) * 1000.0)
        info["exact"] = not h.approximate
    totals = [a + b + c for a, b, c in zip(parts["jump"], parts["refine"], parts["screen"])]
    res["refine_ms"] = _median(parts["refine"])
    res["exact_screen_ms"] = _median(parts["screen"])
    res["exact_end_ms"] = _median(totals)
    res["exact_after_refine"] = info["exact"]

    # memory per cached line
    mem_src = src[:mem_lines]

    def cache_lines():
        h = Highlighter(base, window=mem_lines * 2)
        h.attach(mem_src.__getitem__, mem_src.__len__)
        for i, x in enumerate(mem_src):
            h.spans(i, x)
        return h

    h, cur, peak = _rss_free_tracemalloc(cache_lines)
    nspans = sum(len(v[3]) for v in h._cache.values())
    res["mem_lines"] = mem_lines
    res["per_line_b"] = cur / float(mem_lines)
    res["spans_per_line"] = nspans / float(mem_lines)
    del h

    def full():
        h = walked()
        for t in range(n - window, n, rows):
            h.visible(t, rows)
        return h

    h, cur, peak = _rss_free_tracemalloc(full)
    res["total_100k_b"] = cur
    res["total_100k_peak_b"] = peak
    res["total_100k_cached_lines"] = len(h._cache)
    res["total_100k_states"] = len(h._states)
    del h
    res["samples"] = {"warm_screen_ms": s1, "cached_screen_ms": s2, "jump_end_ms": s3,
                      "exact_end_ms": totals}
    return _envelope("big", reps, warmup, {"python": res})


def _print_flat(data):
    env = data["env"]
    print("syntax_bench %s - median of %d (warmup %d), Python %s, core %s, kernel %s"
          % (data["bench"], data["reps"], data["warmup"], env["python"],
             env["core_backend"], "on" if env["kernel_on"] else "off"))
    for path, v in flatten(data["results"]):
        print("  %-48s %s" % (path, ("%.4f" % v) if isinstance(v, float) else v))


# ---- profile -------------------------------------------------------------------------

_PROFILE_FUNCS = (
    ("widgets_input.py", "_draw_hl"), ("widgets_ext.py", "_hl_row"),
    ("highlight.py", "spans"), ("highlight.py", "_miss"), ("highlight.py", "style"),
    ("screen.py", "text"), ("screen.py", "text_spans"), ("markup.py", "cut"),
    ("theme.py", "styled"), ("widgets_input.py", "_draw_gutter"),
    ("gutter.py", "draw"),
)


def run_profile(frames=60, cols=DEFAULT_COLS, rows=DEFAULT_ROWS, line_numbers=False):
    """cProfile of highlighted frames (still and scroll, as ``frame``), per
    widget: the share of the frame spent painting highlighted text
    (``_draw_hl`` / ``_hl_row`` minus the highlighter's ``spans``, and
    ``text_spans`` + ``markup.cut`` for MarkdownView fences)."""
    import cProfile
    import pstats
    results = {}
    for name, w, focused, lang in make_widgets(cols, rows, PY_LINES, MD_LINES):
        hl = try_highlight(w, lang, line_numbers)
        if hl == NA:
            continue
        app = _FakeApp(cols, rows)
        scr = Screen(cols, rows)
        if isinstance(w, MarkdownView) and w.top == 0:
            w.top = max(0, len(w._rows()) // 2)
        base_top = w.top
        out = {"highlight": hl}
        for sc in SCENARIOS:
            def frame(i, sc=sc):
                if sc == "scroll":
                    w.top = base_top + ((i + 1) % 2)
                scr.begin_frame()
                try:
                    scr.clear()
                    w.draw(scr, PAL, app, focused)
                finally:
                    scr.end_frame()
                scr.render(PAL)

            for i in range(5):
                frame(i)
                h = getattr(w, "highlighter", None)
                if h is not None and hasattr(h, "refine"):
                    h.refine(1e9)       # warm cache, as ``frame``
            prof = cProfile.Profile()
            prof.enable()
            for i in range(frames):
                frame(i)
            prof.disable()
            st = pstats.Stats(prof).stats
            total = sum(v[2] for v in st.values())
            found = {}
            for (fn, _line, fname), v in st.items():
                base = os.path.basename(fn)
                for b, f in _PROFILE_FUNCS:
                    if base == b and fname == f:
                        found["%s:%s" % (b, f)] = v
            r = {"total_ms": total * 1000.0 / frames}
            for k, v in found.items():
                r[k + "_ms"] = v[3] * 1000.0 / frames
            spans_from = 0.0
            sp = found.get("highlight.py:spans")
            paint = 0.0
            for owner in ("widgets_input.py:_draw_hl", "widgets_ext.py:_hl_row"):
                if owner in found:
                    if sp is not None:
                        for caller, cv in sp[4].items():
                            if os.path.basename(caller[0]) + ":" + caller[2] == owner:
                                spans_from += cv[3]
                    paint += found[owner][3]
            paint -= spans_from
            for k in ("screen.py:text_spans", "markup.py:cut"):
                if k in found and name == "MarkdownView":
                    paint += found[k][3]
            r["paint_ms"] = paint * 1000.0 / frames
            r["spans_ms"] = spans_from * 1000.0 / frames
            r["paint_share"] = paint / total if total else 0.0
            out[sc] = r
        w.top = base_top
        results[name] = out
    return _envelope("profile", frames, 5, results, size=[cols, rows],
                     line_numbers=bool(line_numbers))


# ---- flatten, merge, compare ----------------------------------------------------------

def flatten(d, prefix=""):
    """``[(dotted path, number)]`` of the numeric leaves (``samples`` and the
    environment left out)."""
    out = []
    if isinstance(d, dict):
        for k in sorted(d):
            if k in ("samples", "env", "rounds"):
                continue
            out.extend(flatten(d[k], prefix + ("." if prefix else "") + str(k)))
    elif isinstance(d, (int, float)) and not isinstance(d, bool):
        out.append((prefix, d))
    return out


def merge_rounds(rounds):
    """One result from several runs: numeric leaves are the median over the
    runs, everything else is the first run's (``samples`` dropped)."""
    first = rounds[0]
    if isinstance(first, dict):
        out = {}
        for k in first:
            if k == "samples":
                continue
            vals = [r[k] for r in rounds if isinstance(r, dict) and k in r]
            out[k] = merge_rounds(vals)
        return out
    nums = [v for v in rounds if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if nums and len(nums) == len(rounds) and not isinstance(first, bool):
        m = _median(nums)
        return int(m) if isinstance(first, int) and m == int(m) else m
    return first


def _strip_samples(d):
    if isinstance(d, dict):
        return dict((k, _strip_samples(v)) for k, v in d.items() if k != "samples")
    return d


def compare_rows(a, b, keys=None):
    """``[(path, a, b, b - a, % change)]`` over the numeric leaves both have."""
    fa, fb = dict(flatten(a)), dict(flatten(b))
    rows = []
    for k, va in flatten(a):
        if k not in fb or (keys and not any(s in k for s in keys)):
            continue
        vb = fb[k]
        pct = (vb - va) / va * 100.0 if va else float("nan")
        rows.append((k, va, vb, vb - va, pct))
    return rows


# ---- gate: every bench, every configuration, fresh processes, interleaved -------------

CONFIGS = {
    # name: (CONUI_CORE, CONUI_SYNTAX_RUST)
    "py": ("py", "0"),
    "rust": ("rust", "1"),
    "rust-nokernel": ("rust", "0"),
}

#: bench name -> (subcommand argv, configurations, tree): tree "g1" runs the
#: G1 commit's checkout given with --g1-tree
GATE_BENCHES = (
    ("tokenize", ["tokenize"], ("py", "rust"), "new"),
    ("cold", ["cold"], ("py", "rust"), "new"),
    ("key", ["key"], ("py", "rust", "rust-nokernel"), "new"),
    ("big", ["big"], ("py", "rust"), "new"),
    ("frame_g1", ["frame"], ("py", "rust"), "g1"),
    ("frame_off", ["frame"], ("py", "rust"), "new"),
    ("frame_on", ["frame", "--highlight", "--no-line-numbers"],
     ("py", "rust", "rust-nokernel"), "new"),
    ("frame_on_gutter", ["frame", "--highlight"], ("py", "rust", "rust-nokernel"), "new"),
    ("profile", ["profile"], ("py", "rust"), "new"),
)


def _child(argv, config, tree, out, extra_env=None):
    env = dict(os.environ)
    core, kernel = CONFIGS[config]
    env["CONUI_CORE"] = core
    env["CONUI_SYNTAX_RUST"] = kernel
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, "-m", "tests.bench.syntax_bench"] + argv + ["--json", out]
    subprocess.check_call(cmd, cwd=tree, env=env, stdout=subprocess.DEVNULL)
    with open(out, encoding="utf-8") as f:
        return json.load(f)


def run_gate(box, rounds, out_dir, g1_tree=None, only=None, reps=None, log=print):
    """Every bench of GATE_BENCHES (or ``only``) in each of its
    configurations, ``rounds`` times, each run a fresh process, the
    configurations rotated per round; the numeric results are the median
    over the rounds. Writes (or updates) ``g2-<box>-<config>.json``."""
    import tempfile
    benches = [b for b in GATE_BENCHES if not only or b[0] in only]
    if g1_tree is None:
        benches = [b for b in benches if b[3] != "g1"]
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    got = {}            # (config, bench) -> [round results]
    tmp = tempfile.mkdtemp(prefix="syntax-g2-")
    for rnd in range(rounds):
        for bname, argv, configs, tree in benches:
            if bname == "profile" and rnd:
                continue                    # one profile is enough
            order = list(configs)
            k = rnd % len(order)
            order = order[k:] + order[:k]   # rotate: no config always first
            for cfg in order:
                path = os.path.join(tmp, "%s-%s-%d.json" % (bname, cfg, rnd))
                a = list(argv)
                if reps and bname != "profile":
                    a += ["--reps", str(reps)]
                t0 = time.time()
                data = _child(a, cfg, g1_tree if tree == "g1" else REPO, path)
                got.setdefault((cfg, bname), []).append(data)
                log("round %d %-16s %-14s %.1fs" % (rnd + 1, bname, cfg, time.time() - t0))
    files = []
    for cfg in CONFIGS:
        mine = dict((b, v) for (c, b), v in got.items() if c == cfg)
        if not mine:
            continue
        fn = os.path.join(out_dir, "g2-%s-%s.json" % (box, cfg))
        doc = {"box": box, "config": cfg,
               "core": CONFIGS[cfg][0], "syntax_rust": CONFIGS[cfg][1],
               "env": None, "benches": {}}
        if os.path.exists(fn):
            # an earlier gate on this box: its other benches stay, the
            # benches run now replace theirs
            with open(fn, encoding="utf-8") as f:
                doc = json.load(f)
        for bname, runs in mine.items():
            merged = merge_rounds(runs)
            merged["n_rounds"] = len(runs)
            merged["rounds"] = [_strip_samples(r["results"]) for r in runs]
            merged["env"] = runs[0]["env"]
            doc["benches"][bname] = merged
            if bname != "frame_g1":
                doc["env"] = runs[0]["env"]
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
            f.write("\n")
        files.append(fn)
        log("wrote %s" % fn)
    return files


# ---- CLI ---------------------------------------------------------------------------------

def _write_json(path, data):
    if not path:
        return
    d = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(d):
        os.makedirs(d)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
    print("\nwrote %s" % path)


def cmd_frame(args):
    data = run_frame(args.cols, args.rows, args.reps, args.warmup,
                     args.py_lines, args.md_lines, args.highlight,
                     not args.no_line_numbers)
    print_frame(data)
    _write_json(args.json, data)
    return 0


def cmd_tokenize(args):
    data = run_tokenize(args.reps if args.reps is not None else 9,
                        args.warmup if args.warmup is not None else 1,
                        args.bytes, args.chunk,
                        args.lang.split(",") if args.lang else None)
    print_tokenize(data)
    _write_json(args.json, data)
    return 0


def _cmd(fn, **fixed):
    def run(args):
        kw = dict(fixed)
        kw["reps"] = args.reps if args.reps is not None else kw.get("reps", 9)
        kw["warmup"] = args.warmup if args.warmup is not None else kw.get("warmup", 3)
        data = fn(**kw)
        _print_flat(data)
        _write_json(args.json, data)
        return 0
    return run


def cmd_big(args):
    data = run_big(args.reps if args.reps is not None else 5,
                   args.warmup if args.warmup is not None else 1,
                   args.lines, window=args.window, mem_lines=args.mem_lines)
    _print_flat(data)
    _write_json(args.json, data)
    return 0


def cmd_profile(args):
    data = run_profile(args.frames, line_numbers=args.line_numbers)
    for name, r in data["results"].items():
        for sc in SCENARIOS:
            m = r[sc]
            print("%-13s %-6s total %.3f ms/frame, paint %.3f ms (%.1f %%), spans %.3f ms"
                  % (name, sc, m["total_ms"], m["paint_ms"], m["paint_share"] * 100.0,
                     m["spans_ms"]))
    _write_json(args.json, data)
    return 0


def cmd_gate(args):
    run_gate(args.box, args.rounds, args.out, args.g1_tree,
             args.only.split(",") if args.only else None, args.reps)
    return 0


def cmd_compare(args):
    with open(args.a, encoding="utf-8") as f:
        a = json.load(f)
    with open(args.b, encoding="utf-8") as f:
        b = json.load(f)
    a, b = a.get("benches", a), b.get("benches", b)
    print("| Metric | A | B | Difference | Change |")
    print("|---|---:|---:|---:|---:|")
    for k, va, vb, d, pct in compare_rows(a, b, args.keys.split(",") if args.keys else None):
        print("| %s | %.4g | %.4g | %+.4g | %+.1f %% |" % (k, va, vb, d, pct))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="python -m tests.bench.syntax_bench",
                                description="Syntax highlighting benchmarks.")
    sub = p.add_subparsers(dest="cmd")
    sub.required = True

    def common(sp, warmup=3):
        sp.add_argument("--json", metavar="OUT", help="write the results as JSON")
        sp.add_argument("--reps", type=int, default=None, help="timed runs (median), default 9")
        sp.add_argument("--warmup", type=int, default=None,
                        help="untimed runs first, default %d" % warmup)

    f = sub.add_parser("frame", help="frame cost of TextArea, TextView, MarkdownView")
    common(f)
    f.add_argument("--cols", type=int, default=DEFAULT_COLS)
    f.add_argument("--rows", type=int, default=DEFAULT_ROWS)
    f.add_argument("--py-lines", type=int, default=PY_LINES, dest="py_lines")
    f.add_argument("--md-lines", type=int, default=MD_LINES, dest="md_lines")
    f.add_argument("--highlight", action="store_true",
                   help="attach console_ui.syntax.Highlighter and line numbers where the "
                        "widget takes them (TextArea since E1)")
    f.add_argument("--no-line-numbers", action="store_true", dest="no_line_numbers",
                   help="with --highlight: the highlighter only, no line-number gutter")
    f.set_defaults(func=lambda a: cmd_frame(_defaults(a, 9, 3)))

    t = sub.add_parser("tokenize", help="tokenizer throughput per language")
    common(t, 1)
    t.add_argument("--bytes", type=int, default=500000, help="document size per language")
    t.add_argument("--chunk", type=int, default=60, help="lines per tokenize_lines_ids call")
    t.add_argument("--lang", help="comma-separated languages (default: all)")
    t.set_defaults(func=cmd_tokenize)

    c = sub.add_parser("cold", help="cold screen highlight (60x80 Python)")
    common(c)
    c.set_defaults(func=_cmd(run_cold))

    k = sub.add_parser("key", help="re-highlight after one keystroke")
    common(k)
    k.set_defaults(func=_cmd(run_key))

    b = sub.add_parser("big", help="100 000-line file: screens, jump, memory")
    common(b, 1)
    b.add_argument("--lines", type=int, default=100000)
    b.add_argument("--window", type=int, default=4000)
    b.add_argument("--mem-lines", type=int, default=10000, dest="mem_lines")
    b.set_defaults(func=cmd_big)

    pr = sub.add_parser("profile", help="cProfile share of highlight painting per frame")
    pr.add_argument("--json", metavar="OUT")
    pr.add_argument("--frames", type=int, default=60)
    pr.add_argument("--line-numbers", action="store_true", dest="line_numbers")
    pr.set_defaults(func=cmd_profile)

    g = sub.add_parser("gate", help="every bench x configuration in fresh processes, "
                                    "interleaved rounds; writes g2-<box>-<config>.json")
    g.add_argument("--box", required=True, help="box label, e.g. win or wsl")
    g.add_argument("--rounds", type=int, default=3)
    g.add_argument("--out", default=os.path.join(REPO, "bench-results", "syntax"))
    g.add_argument("--g1-tree", dest="g1_tree",
                   help="checkout of the G1 commit (git archive c77e7b5) for frame_g1")
    g.add_argument("--only", help="comma-separated bench names (see GATE_BENCHES)")
    g.add_argument("--reps", type=int, default=None, help="--reps for every child")
    g.set_defaults(func=cmd_gate)

    cp = sub.add_parser("compare", help="markdown table: numeric leaves of two JSON files")
    cp.add_argument("a")
    cp.add_argument("b")
    cp.add_argument("--keys", help="comma-separated substrings of the paths to keep")
    cp.set_defaults(func=cmd_compare)
    return p


def _defaults(args, reps, warmup):
    if args.reps is None:
        args.reps = reps
    if args.warmup is None:
        args.warmup = warmup
    return args


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

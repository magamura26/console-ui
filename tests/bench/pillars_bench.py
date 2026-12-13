"""pillars_bench.py: baselines and reruns for the newer widgets.

    python tests/bench/pillars_bench.py [--quick] [--json OUT]

Measures, on the backend ``CONUI_CORE`` selects (py or rust):

* idle: loop passes and CPU seconds of an App on ``PipeTransport`` that
  receives nothing for IDLE_S seconds, for the default loop and for
  ``idle_repaint="auto"`` and ``tick_interval=None`` ("idle_sleep";
  ``--idle-secs N`` sets IDLE_S). ``passes_per_s`` counts the pass that
  stops the measurement (as the baselines did: 0.2/s of it at 5 s);
  ``idle_passes`` is the exact count between the two marks, neither
  counted;
* timers: lateness of a ``call_later`` chain on an idle loop (p50 / p99 /
  max), with the default tick and with ``tick_interval=None``;
* anim: one 0.3 s ``App.animate`` on an idle ``tick_interval=None`` loop:
  frames painted, frame interval p50 / p99 / max, passes in the second
  after it ended (T3);
* idle_pty (``--pty SECS``, Linux): ``tests/bench/idle_pty.py``, an App on
  a real PTY with ``tick_interval=None``, passes and CPU ticks;
* keys: ns per ``App._dispatch`` of a key a focused widget handles (ListBox
  DOWN/UP, TextInput typing with an ``on_change`` callback) and of an app
  shortcut (F12 toggles the FPS indicator) and of a key nobody handles
  (focused widget at the top level, and three containers deep), and of a
  two-key chord once the action tables exist;
* frames: compose + full render of a 200x60 page holding one big widget
  (Tree of 2 000 nodes, DataTable of 2 000 rows; TreeTable, DiffView once
  they exist), ms per frame.

Numbers go to stdout as one JSON object; ``--json`` also writes it.
"""
import json
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from console_ui import App  # noqa: E402
from console_ui._accel import core_backend  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import DataTable, ListBox, TextInput  # noqa: E402
from console_ui.widgets_data import Tree  # noqa: E402

QUICK = "--quick" in sys.argv
IDLE_S = 2.0 if QUICK else 5.0
if "--idle-secs" in sys.argv:
    IDLE_S = float(sys.argv[sys.argv.index("--idle-secs") + 1])
KEYS = 5000 if QUICK else 20000


def _idle(**attrs):
    app = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    for k, v in attrs.items():
        setattr(app, k, v)
    app.add(ListBox(2, 2, ["item %d" % i for i in range(50)], w=30, h=10))
    passes = [0]
    orig = app._ingest

    def counting(events, t0):
        passes[0] += 1
        return orig(events, t0)

    app._ingest = counting
    marks = {}

    def start():
        marks["p"] = passes[0]           # this pass included
        marks["cpu"] = time.process_time()
        marks["t"] = time.monotonic()

    def stop():
        marks["p1"] = passes[0]          # this pass included
        marks["cpu1"] = time.process_time()
        marks["t1"] = time.monotonic()
        app.quit()

    # settle 0.5 s (first frame, intro), then measure
    t = threading.Timer(0.5, lambda: app.post(start))
    t2 = threading.Timer(0.5 + IDLE_S, lambda: app.post(stop))
    t.start()
    t2.start()
    app.run()
    span = marks["t1"] - marks["t"]
    return {"passes_per_s": round((marks["p1"] - marks["p"]) / span, 2),
            "idle_passes": marks["p1"] - marks["p"] - 1,
            "secs": round(span, 3),
            "cpu_s": round(marks["cpu1"] - marks["cpu"], 4),
            "cpu_pct": round(100.0 * (marks["cpu1"] - marks["cpu"]) / span, 3)}


def _timers(tick=0.2):
    app = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    app.idle_repaint = "auto"
    app.tick_interval = tick
    late = []
    n = 20 if QUICK else 60
    gap = 0.05

    def fire(due):
        late.append((time.monotonic() - due) * 1000.0)
        if len(late) >= n:
            app.quit()
            return
        nxt = time.monotonic() + gap
        app.call_later(gap, fire, nxt)

    app.call_later(0.3, fire, time.monotonic() + 0.3)
    app.run()
    late.sort()
    return {"n": len(late), "p50_ms": round(statistics.median(late), 3),
            "p99_ms": round(late[min(len(late) - 1, int(len(late) * 0.99))], 3),
            "max_ms": round(late[-1], 3)}


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))]


def _anim():
    """A 0.3 s animate on an idle tickless loop: frames and their spacing,
    and the passes in the second after the end."""
    from console_ui.widgets import Label
    app = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    app.tick_interval = None
    lab = Label(2, 2, "x")
    app.add(lab)
    paints = []
    passes = []
    orig_repaint = app.repaint
    orig_ingest = app._ingest

    def repaint():
        paints.append(time.monotonic())
        orig_repaint()

    def ingest(events, t0):
        passes.append(time.monotonic())
        return orig_ingest(events, t0)
    app.repaint = repaint
    app._ingest = ingest
    m = {}

    def go():
        m["t0"] = time.monotonic()
        app.animate(lab, "x", 60, duration=0.3, easing="linear",
                    on_done=lambda: m.update(t1=time.monotonic()))

    def stop():
        m["p_end"] = len(passes)
        app.quit()
    threading.Timer(0.3, lambda: app.post(go)).start()
    threading.Timer(1.8, lambda: app.post(stop)).start()
    app.run()
    frames = [f for f in paints if m["t0"] + 0.005 < f <= m["t1"] + 0.02]
    gaps = [(b - a) * 1000.0 for a, b in zip([m["t0"]] + frames[:-1], frames)]
    after = [p for p in passes if m["t1"] + 0.05 < p < m["t1"] + 1.05]
    return {"duration_s": 0.3, "anim_interval_s": app.ANIM_INTERVAL,
            "frames": len(frames), "want": int(round(0.3 / app.ANIM_INTERVAL)),
            "ended_after_s": round(m["t1"] - m["t0"], 4),
            "gap_p50_ms": round(statistics.median(gaps), 3),
            "gap_p99_ms": round(_pct(gaps, 0.99), 3),
            "gap_max_ms": round(max(gaps), 3),
            "passes_1s_after_end": len(after)}


def _ns_per(fn, n):
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return round((time.perf_counter() - t0) / n * 1e9, 1)


def _keys():
    app = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    lb = ListBox(2, 2, ["item %d" % i for i in range(1000)], w=30, h=10)
    app.add(lb)
    app._running = True
    disp = app._dispatch
    keys = ["DOWN", "UP"]
    i = [0]

    def nav():
        i[0] ^= 1
        disp(keys[i[0]])

    out = {"listbox_nav_ns": _ns_per(nav, KEYS)}

    app2 = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    changes = [0]
    ti = TextInput(2, 2, w=30)
    ti.on_change = lambda *a: changes.__setitem__(0, changes[0] + 1)
    app2.add(ti)
    app2._running = True
    d2 = app2._dispatch
    j = [0]

    def typing():
        j[0] += 1
        if j[0] % 20 == 0:
            ti.value = ""
            ti.cursor = 0
        d2("a")

    out["textinput_type_ns"] = _ns_per(typing, KEYS)
    out["textinput_on_change_calls"] = changes[0]
    out["app_shortcut_ns"] = _ns_per(lambda: disp("F12"), KEYS)
    out["unbound_key_ns"] = _ns_per(lambda: disp("CTRL_SHIFT_F11"), KEYS)
    # A key nobody handles with the focused widget three containers deep:
    # the key is also offered to the three parents' actions (A2).
    from console_ui.widgets_layout import Flex
    app3 = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    deep = ListBox(0, 0, ["item %d" % i for i in range(100)], w=30, h=10)
    app3.add(Flex(0, 1, 60, 12, children=[Flex(children=[Flex(children=[deep])])]))
    app3.repaint()
    app3._focus_widget(deep)
    app3._running = True
    d3 = app3._dispatch
    out["unbound_nested_ns"] = _ns_per(lambda: d3("CTRL_SHIFT_F11"), KEYS)
    if getattr(app, "actions", None) is not None:
        # A two-key chord through the action tables: ns per key (the first
        # key makes the prefix pending, the second runs the action).
        hits = [0]
        app.actions.add("bench.chord", lambda t, a: hits.__setitem__(0, hits[0] + 1),
                        keys="CTRL_K CTRL_S")
        timers = app._timers

        def chord():
            disp("CTRL_K")
            disp("CTRL_S")
            del timers[:]           # no loop runs here to retire the timeouts

        out["chord_key_ns"] = round(_ns_per(chord, KEYS // 2) / 2, 1)
        out["chord_runs"] = hits[0]
        app.actions.remove("bench.chord")
    return out


def _frame_ms(widget, n):
    app = App(transport=PipeTransport(200, 60), cols=200, rows=60)
    app.add(widget)
    scr = app.screen
    best = []
    for k in range(n):
        widget.invalidate()
        t0 = time.perf_counter()
        app._compose(scr)
        scr.render(app.palette, full=True)
        best.append((time.perf_counter() - t0) * 1000.0)
    best.sort()
    return round(best[0], 3), round(statistics.median(best), 3)


def _frames():
    n = 5 if QUICK else 15
    out = {}
    roots = ["root %d" % i for i in range(40)]
    kids = {r: ["%s / child %d" % (r, j) for j in range(50)] for r in roots}
    tree = Tree(0, 1, w=200, h=58, roots=roots, children=lambda node: kids.get(node, []))
    for r in roots:
        try:
            tree.expand(r)
        except Exception:  # noqa: BLE001 - older Tree API
            pass
    out["tree_2000_best_med_ms"] = _frame_ms(tree, n)
    rows = [["%d" % i, "name %d" % i, "%d" % (i * 7), "state"] for i in range(2000)]
    cols = [{"title": t, "w": w} for t, w in (("#", 6), ("Name", 40), ("Size", 12), ("State", 20))]
    dt = DataTable(0, 1, cols, rows, w=200, h=58)
    out["datatable_2000_best_med_ms"] = _frame_ms(dt, n)
    extra = os.environ.get("PILLARS_BENCH_EXTRA")
    if extra:
        # new widgets add themselves here (W phases): "module:factory"
        for spec in extra.split(","):
            mod, fn = spec.split(":")
            m = __import__(mod, fromlist=[fn])
            name, w = getattr(m, fn)()
            out[name + "_best_med_ms"] = _frame_ms(w, n)
    return out


def main():
    res = {"backend": core_backend(), "python": sys.version.split()[0],
           "platform": sys.platform, "quick": QUICK}
    res["idle_default"] = _idle()
    res["idle_auto"] = _idle(idle_repaint="auto")
    try:
        res["idle_sleep"] = _idle(idle_repaint="auto", tick_interval=None)
    except Exception as e:  # noqa: BLE001 - before T1 a None tick is invalid
        res["idle_sleep"] = "n/a (%s)" % type(e).__name__
    res["timers"] = _timers()
    res["timers_sleep"] = _timers(tick=None)
    res["anim"] = _anim()
    if "--pty" in sys.argv and sys.platform.startswith("linux"):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import idle_pty
        secs = float(sys.argv[sys.argv.index("--pty") + 1])
        res["idle_pty"] = idle_pty.measure(secs)
        res["idle_pty_default"] = idle_pty.measure(min(secs, 10.0), 0.2)
    res["keys"] = _keys()
    res["frames"] = _frames()
    text = json.dumps(res, indent=1)
    print(text)
    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()

"""consoleUI render and input benchmark (run from the repository root).

    python -m tests.bench.perf [--quick] [--json [PATH]] [--compare PATH]
    python -m tests.bench.perf TOOL [ARGS...]

The first form prints the baseline table
with the calibration figure, optionally writes it as JSON (default
``bench-results/perf/<date>-<commit>.json``) and compares it with an earlier
JSON (exit 1 on a regression beyond the tolerance in ``run.TOLERANCE``).
``tools/perf.ps1`` runs it and stores the JSON.

TOOL is one of the detailed tables or profilers:

    frames    per-frame compose / render / bytes for every scene and size
    latency   real loop on a thread: idle wake-ups, CPU, key latency
    wire      bytes of a highlight move and a typed character per size
    micro     ns per call of the screen primitives
    imports   import times, first frame, -X importtime top lists
    prof      cProfile of 300 loop passes of one job
    prof-tour cProfile of the recorded demo tour
    showprof  compact view of a .prof file
    gopage    the page used for the Go / Python CPU comparison

Every run opts the process out of Windows power throttling (``hiqos``).
Nothing in this package is a test: pytest collects only ``test_*.py``.
Importing the package does nothing; the entry points import what they use.
"""

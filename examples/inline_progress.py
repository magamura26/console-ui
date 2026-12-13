"""
inline_progress.py — an inline app: a progress table under the shell prompt.

    python examples/inline_progress.py            # 6 jobs, the table stays
    python examples/inline_progress.py --erase    # the table goes at the end
    python examples/inline_progress.py --jobs 3

The app draws in ``len(jobs) + 2`` rows under the cursor (``App(inline=N)``)
instead of taking the whole screen: what the shell printed before stays
above it, the frame is redrawn in place while the jobs run, and when the
last job is done the app quits and the shell prompt comes back under the
final table (``inline_keep``, the default) or where the table was
(``--erase``). Ctrl+C or q stop it early. Clicks on a row work as in any
app: the mouse rows are relative to the table.
"""
import argparse
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui.app import App  # noqa: E402
from console_ui.widgets import Label, ProgressBar  # noqa: E402

JOBS = ["index=main", "index=_internal", "index=summary", "index=web",
        "index=security", "index=metrics", "index=os", "index=network"]


class Job:
    def __init__(self, name, speed):
        self.name, self.speed, self.done = name, speed, 0.0


def build(app, jobs, cols):
    """One header row, one row per job, one status row."""
    name_w = max(len(j.name) for j in jobs) + 2
    bar_w = max(12, min(50, cols - name_w - 14))
    app.add(Label(0, 0, "Exporting %d indexes" % len(jobs), role="accent"))
    rows = []
    for i, job in enumerate(jobs):
        app.add(Label(2, i + 1, job.name))
        bar = app.add(ProgressBar(2 + name_w, i + 1, value=0, w=bar_w, style="eighth"))
        state = app.add(Label(2 + name_w + bar_w + 1, i + 1, "queued", role="textDim"))
        rows.append((job, bar, state))
    status = app.add(Label(0, len(jobs) + 1, "q / Ctrl+C: stop", role="textDim"))
    return rows, status


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--jobs", type=int, default=6, help="how many jobs (1-8)")
    ap.add_argument("--erase", action="store_true", help="erase the table at the end")
    args = ap.parse_args(argv)
    random.seed(7)
    jobs = [Job(n, random.uniform(1.5, 6.0)) for n in JOBS[:max(1, min(8, args.jobs))]]

    print("$ log-export --all")
    app = App(inline=len(jobs) + 2, inline_keep=not args.erase)
    app.chrome = "none"                    # no menu row / status bar: every row is ours
    app.tick_interval = 0.1
    app.dotted = False
    rows, status = build(app, jobs, app.cols)

    finished = []

    def step():
        left = 0
        for job, bar, state in rows:
            if job.done < 100:
                job.done = min(100.0, job.done + job.speed)
                left += 1
            bar.value = job.done
            state.text_ = "done" if job.done >= 100 else "%5.1f%%" % job.done
            state.role = "success" if job.done >= 100 else "textDim"
        if not left and not finished:
            finished.append(True)
            status.text_ = "All %d exports finished." % len(jobs)
            status.role = "success"
            app.call_later(0.3, app.quit)
        app.invalidate()

    def keys(a, key):
        if key == "q":
            a.quit()
            return None
        return key

    app.key_capture = keys
    app.call_every(0.1, step)
    app.run()
    print("export finished" if all(j.done >= 100 for j in jobs) else "export stopped")


if __name__ == "__main__":
    main()

"""
The page contract of the Lab pages, checked the same way
for each of the nine new pages.

Every page runs in the real loop (``App.run``) on the tour recorder's
transport and made-up clock, opened from Home as a person would open it, once
as a recording run and once as a live run (the screensaver off, the page
transition a live run has, with no time spent on it):

* its trick plays on the first entry with no key pressed: of the frames
  composed in the first 1.5 s some differ from the frame the page rests on;
* 2 s after the entry it is at rest and writes nothing for 2 s, unless it is
  one of the live pages of ``tests/test_demo_idle.py``;
* after it is left, ``app.mouse_capture``, ``app.after_draw``,
  ``app.hover``, ``app.tick_interval``, ``app.page_transition``, the key
  captures and the effects playing on ``app.fx`` are what they were before
  the page was opened. The tape (``app.tape``), which a real run and a
  recording install at the start, stays.

A static app plays nothing: no effect animates and two frames are the same.

Nothing sleeps and nothing reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import tour  # noqa: E402
from demo.kit import fx  # noqa: E402
from demo.kit import tape as tape_kit  # noqa: E402
from test_demo_idle import LIVE  # noqa: E402

#: The pages of the plan.
PAGES = ("race", "rewind", "cuts", "demolish", "xray", "gravity", "walk", "designer", "slides")
SIZE = (100, 30)
#: Seconds on Home before the page is opened (Home's own entrance is over).
HOME = 1.0
#: The trick shows within this many seconds of the entry.
SHOW = 1.5
#: The page is at rest this many seconds after the entry ...
REST = 2.0
#: ... and writes nothing for this many seconds.
QUIET = 2.0
#: Seconds on Home after the page was left, before the hooks are compared.
AFTER = 0.5


def _hooks(app):
    """What a page may take and must give back."""
    return {"mouse_capture": app.mouse_capture, "after_draw": app.after_draw,
            "key_capture": app.key_capture, "hover": app.hover,
            "tick_interval": app.tick_interval, "page_transition": app.page_transition,
            "captures": list(app.nav._captures), "effects": app.fx.effects}


def contract_run(page_id, recording=True):
    """Open ``page_id`` from Home on a made-up clock, wait, go back Home.
    Returns a dict: ``shots`` ``[(t, Frame)]`` of every frame composed while
    the page was mounted (``t`` from the entry), ``quiet`` the bytes written
    from ``REST`` to ``REST + QUIET`` after the entry, ``before`` and
    ``after`` the hooks (``_hooks``) on Home, ``tape`` the app's tape and
    ``errors``."""
    clock = tour._Clock()
    cols, rows = SIZE
    app = demo.build(cols, rows, static=True)
    tp = tour.CastTransport(cols, rows, clock)
    app.transport = tp
    app.static = False
    app.recording = recording
    app.idle_seconds = None
    app.caret_blink = 0.0
    app.clock = clock
    app.EOF_EMPTY_BATCHES = float("inf")
    if not recording:
        app.page_transition = "dissolve"     # what demo.build gives a live run
        app.transition_duration = 0.0        # played, but no time spent on it
    app.pm.refresh()
    rec = tape_kit.install(app)              # as demo.main and tour.record_cast do
    got = {"shots": [], "quiet": 0, "before": None, "after": None, "tape": rec, "errors": []}
    run = {"entry": None, "left": None, "mark": None}
    compose = app._compose

    def composed(scr, *args, **kw):
        out = compose(scr, *args, **kw)
        e, left = run["entry"], run["left"]
        if e is not None and left is None:
            got["shots"].append((clock.t - e, fx.Frame.grab(scr)))
        return out

    app._compose = composed

    def each_pass(t):
        if t.closing:
            return
        now = clock.t
        try:
            if run["entry"] is None and now >= HOME:
                got["before"] = _hooks(app)
                run["entry"] = now
                app.nav.go(page_id)
            elif run["entry"] is not None and run["left"] is None:
                since = now - run["entry"]
                if run["mark"] is None and since >= REST:
                    run["mark"] = len(t.frames)
                elif run["mark"] is not None and since >= REST + QUIET:
                    got["quiet"] = sum(len(s.encode("utf-8")) for _, s in t.frames[run["mark"]:])
                    run["left"] = now
                    app.nav.go("home")
            elif run["left"] is not None and now - run["left"] >= AFTER:
                got["after"] = _hooks(app)
                t.closing = True
                app.quit()
        except Exception as e:  # noqa: BLE001 (reported by the test)
            got["errors"].append(e)
            t.closing = True
            app.quit()

    tp.each_pass = each_pass
    with tour._made_up_time(clock):
        app.run()
    return got


class ContractTests(unittest.TestCase):
    def check(self, page_id, recording):
        got = contract_run(page_id, recording)
        self.assertEqual(got["errors"], [])
        shots = got["shots"]
        self.assertTrue(shots, "no frame composed on the page")
        rest = [f for t, f in shots if t <= REST]
        self.assertTrue(rest)
        early = [f for t, f in shots if t <= SHOW]
        # the trick: a frame of the first 1.5 s that is not the page at rest
        settled = rest[-1]
        self.assertTrue(any(not f.same(settled) for f in early),
                        "%s: nothing moved in the first %.1f s" % (page_id, SHOW))
        if page_id not in LIVE:
            self.assertEqual(got["quiet"], 0, "%s writes at rest" % page_id)
        before, after = got["before"], got["after"]
        self.assertIsNotNone(after)
        for key in ("mouse_capture", "after_draw", "key_capture", "hover", "tick_interval",
                    "page_transition", "captures"):
            self.assertEqual(after[key], before[key], "%s: %s" % (page_id, key))
        self.assertEqual(after["effects"], before["effects"], page_id)
        self.assertIn(got["tape"], after["effects"])        # the tape stays

    def test_every_page_in_a_recording_run(self):
        for page_id in PAGES:
            with self.subTest(page=page_id):
                self.check(page_id, recording=True)

    def test_every_page_in_a_live_run(self):
        for page_id in PAGES:
            with self.subTest(page=page_id):
                self.check(page_id, recording=False)

    def test_a_static_app_plays_nothing(self):
        for page_id in PAGES:
            with self.subTest(page=page_id):
                app = demo.build(SIZE[0], SIZE[1], static=True, page=page_id)
                h = Harness(app, size=SIZE)
                h.frame()
                first = fx.Frame.grab(app.screen)
                for _ in range(5):
                    app.on_tick()
                self.assertFalse(app.fx.animating, page_id)
                self.assertFalse(app.fx.tick(app.clock()), page_id)
                h.frame()
                self.assertTrue(fx.Frame.grab(app.screen).same(first), page_id)


class DocsTests(unittest.TestCase):
    """Phase F3 of the plan: the page list people read names every page."""

    def test_every_page_of_the_registry_is_in_the_page_list(self):
        with open(os.path.join(REPO, "docs", "demos.md"), encoding="utf-8") as f:
            text = f.read()
        for page_id in demo.registry.discover().ids():
            with self.subTest(page=page_id):
                self.assertIn("| `%s` |" % page_id, text)

    def test_no_document_still_counts_27_pages(self):
        skip = (os.path.join(REPO, "dist"), os.path.join(REPO, ".git"))
        found = []
        for root, dirs, files in os.walk(REPO):
            if root.startswith(skip):
                dirs[:] = []
                continue
            for name in files:
                if not name.endswith((".md", ".py", ".json", ".txt")):
                    continue
                if name != "test_demo_contract.py":
                    path = os.path.join(root, name)
                    with open(path, encoding="utf-8", errors="replace") as f:
                        if "27 pages" in f.read():
                            found.append(os.path.relpath(path, REPO))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()

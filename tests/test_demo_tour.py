"""
The demo's tour (demo/tour.py): the script, stepping it on a made-up clock,
whose key is whose, pause and speed, what is put back, and the recording.

Nothing here sleeps and nothing reaches a terminal. The whole tour runs once
in this file (``FullTourTests.setUpClass``, headless on its own clock); every
other test plays a short script over throwaway pages.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Frame, Harness  # noqa: E402
from console_ui.widgets import Button, TextInput  # noqa: E402
from demo import nav, tour  # noqa: E402
from demo import registry as demo_registry  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (80, 24)
HOME = nav.HOME


def _DEMO_KEYS():  # noqa: N802
    """The texts the status row may name the demo's keys with."""
    return tuple(nav.Nav.status_texts("demo.nav.status"))


def _TOUR_KEYS():  # noqa: N802
    """The same for the tour's keys."""
    return tuple(nav.Nav.status_texts("demo.nav.status.tour"))


class Probe(DemoPage):
    """A page with a text field (what it was sent) and a button that opens
    a message box."""

    def content(self, app):
        x, y, _, _ = app.page_rect()
        self.asked = getattr(self, "asked", 0)
        self.field = TextInput(x + 2, y + 1, 30)
        self.button = Button(x + 2, y + 3, "Ask", on_activate=self.ask)
        return [self.field, self.button]

    def ask(self, app):
        app.message_box("info", "A question", ["Probe dialog text"])
        self.asked += 1


class Big(DemoPage):
    min_size = (200, 60)

    def content(self, app):
        return []


def _registry():
    return Registry([
        PageInfo("alpha", section="features", order=1, title="Alpha page",
                 blurb="The first throwaway", factory=Probe),
        PageInfo("beta", section="features", order=2, title="Beta page",
                 blurb="The second one", factory=Probe),
        PageInfo("big", section="lab", order=1, title="Big page",
                 blurb="Needs a wall", factory=Big),
    ])


def _build():
    return demo.build(*SIZE, static=True, registry=_registry())


class Ticker:
    """A clock that is ``step`` seconds later every time it is read: the
    tour reads it once per pass of the app's loop."""

    def __init__(self, step=0.1):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


def _play(app, steps, on_end=None):
    return tour.play(app, steps=steps, clock=Ticker(), strict=True, on_end=on_end)


def _run(app, *batches):
    """Run the app's loop for one pass per batch of events; the frames."""
    return Harness(app, size=SIZE).run([list(b) for b in batches])


def _idle(app, passes):
    return _run(app, *([[]] * passes))


def _where(app):
    return nav.of(app).current_id()


def _field(page):
    return page.field


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        demo_registry.register_strings()

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def assertPutBack(self, app, theme):  # noqa: N802 (unittest's naming)
        self.assertIsNone(app.tour)
        # A recorded tour carries the tape (Rewind) and nothing else of the
        # effects host: its link is then the only one in after_draw.
        tape = getattr(app, "tape", None)
        self.assertEqual(app.fx.effects, (tape,) if tape is not None else ())
        if tape is None:
            self.assertIsNone(app.after_draw)
        else:
            self.assertIsNone(getattr(app.after_draw, "prev", "no link"))
        self.assertIs(app.mouse_capture, app.saver.watch)       # the screensaver's alone
        self.assertEqual(nav.of(app).captures(sticky=True), [])
        self.assertFalse(app.capture_modals)
        self.assertIsNone(app.overlay)
        self.assertEqual(app.theme_key, theme)
        self.assertIn(nav.of(app).status_keys(), _DEMO_KEYS())


# --------------------------------------------------------------------------- #
class ScriptTests(_Base):
    def test_home_then_every_page_once_in_menu_order_then_home(self):
        reg = demo_registry.discover()
        ids = [info.id for info in reg.pages()]
        steps = tour.build_script(reg)
        self.assertEqual([s.arg for s in steps if s.kind == "open"], [HOME] + ids + [HOME])
        self.assertEqual(len(ids), len(set(ids)))
        # a step belongs to the page opened before it
        at = None
        for s in steps:
            if s.kind == "open":
                at = s.arg
            else:
                self.assertIn(s.page, (at, None, tour.ANYWHERE), s)
        # the closing caption, on Home
        self.assertEqual([s.arg[0] for s in steps if s.kind == "caption"][-1], "home.bye")
        self.assertEqual(steps[-1].kind, "wait")

    def test_every_highlight_is_a_page_and_every_caption_a_string(self):
        reg = demo_registry.discover()
        ids = {info.id for info in reg.pages()}
        self.assertEqual(set(tour.HIGHLIGHTS) - ids, set())
        with open(os.path.join(REPO, "demo", "i18n", "tour", "en.json"), encoding="utf-8") as f:
            strings = json.load(f)
        used = {"demo.tour." + s.arg[0] for s in tour.build_script(reg)
                if s.kind == "caption" and isinstance(s.arg[0], str)}
        self.assertEqual(used - set(strings), set())
        written = {k for k in strings if k.split(".")[2] in ids | {HOME} and k.count(".") == 3}
        self.assertEqual(written - used, set())                     # no caption left behind
        self.assertTrue(all(len(strings[k]) <= 56 for k in used), "a caption fits 80 columns")

    def test_every_caption_is_in_every_language(self):
        reg = demo_registry.discover()
        used = {"demo.tour." + s.arg[0] for s in tour.build_script(reg)
                if s.kind == "caption" and isinstance(s.arg[0], str)}
        for lang in ("en", "hu", "de", "es", "fr"):
            with open(os.path.join(REPO, "demo", "i18n", "tour", lang + ".json"),
                      encoding="utf-8") as f:
                strings = json.load(f)
            self.assertEqual(used - set(strings), set(), lang)

    def test_the_new_lab_highlights_have_captions_that_fit_in_every_language(self):
        new = ("race", "rewind", "cuts", "demolish", "xray", "gravity", "walk", "designer",
               "slides")
        for lang in ("en", "hu", "de", "es", "fr"):
            with open(os.path.join(REPO, "demo", "i18n", "tour", lang + ".json"),
                      encoding="utf-8") as f:
                strings = json.load(f)
            for page in new:
                keys = [k for k in strings if k.startswith("demo.tour.%s." % page)]
                self.assertTrue(keys, (lang, page))
                for k in keys:
                    self.assertLessEqual(len(strings[k]), 56, (lang, k))

    def test_each_new_highlight_takes_at_most_twelve_seconds(self):
        for page in ("race", "rewind", "cuts", "demolish", "xray", "gravity", "walk",
                     "designer", "slides"):
            with self.subTest(page=page):
                self.assertLessEqual(tour.duration(tour._flat(tour.HIGHLIGHTS[page]())), 12.0)

    def test_at_twice_the_speed_no_key_is_spent_on_an_effect_still_playing(self):
        # A wait counts tour time, which runs twice as fast; the Demolition
        # wreck and the replay of Rewind run on the app's clock. The tour's
        # still() steps wait them out, so every key does what it is there for.
        seen = {}

        def watch(app, _tour):
            for e in app.fx.effects:
                seen.setdefault(app.nav.current_id(), set()).add(
                    (type(e).__name__, getattr(e, "close", None)))

        for page in ("demolish", "rewind"):
            def script(app, page=page):
                tour.set_speed(app, 2.0)
                return [tour.open_page(page)] + tour._flat(tour.HIGHLIGHTS[page]())

            info = tour.record_cast(None, size=(100, 30), steps=script, strict=True,
                                    watch=watch)
            self.assertTrue(info["ended"], page)
        names = {name for name, _close in seen["demolish"]}
        self.assertTrue({"Build", "Burst", "Quake"} <= names, names)
        self.assertIn(("Replay", True), seen["rewind"])         # the entry's
        self.assertIn(("Replay", False), seen["rewind"])        # and the slider's

    def test_a_still_step_takes_no_time_when_nothing_animates(self):
        steps = [tour.wait(1.0), tour.still(), tour.wait(1.0)]
        self.assertEqual(tour.duration(steps), 2.0)
        app = demo.build(100, 30, static=True)
        t = tour.Tour(app, steps=list(steps), clock=lambda: 0.0)
        t.alive = True
        t.t = 1.5
        t.index, t.due = 1, 1.0
        t._run()
        self.assertIsNone(t.hold)
        self.assertEqual(t.index, 3)
        self.assertEqual(t.due, 2.0)                # the wait after it counts from its due

    def test_a_step_marked_anywhere_runs_on_the_page_that_a_key_opened(self):
        steps = tour.anywhere(tour.wait(1), [tour.caption("home.hello")])
        self.assertEqual([s.page for s in steps], [tour.ANYWHERE] * 2)
        script = tour.build_script(demo_registry.discover())
        walk = [s for s in script if s.page == tour.ANYWHERE]
        self.assertEqual([s.kind for s in walk], ["wait"])
        at = script.index(walk[0])
        self.assertEqual([s.kind for s in script[at - 2:at]], ["caption", "keys"])
        self.assertEqual(script[at - 2].page, "walk")
        self.assertEqual(script[at + 1].arg, "tricks")

    def test_a_page_without_highlights_gets_its_blurb_and_a_few_seconds(self):
        reg = _registry()
        steps = tour.build_script(reg, highlights={})
        got = [(s.kind, s.arg, s.page) for s in steps]
        self.assertEqual(got[:1], [("open", HOME, None)])
        for pid in ("alpha", "beta", "big"):
            at = got.index(("open", pid, None))
            self.assertEqual(got[at + 1:at + 3], [("caption", (("blurb", pid), {}), pid),
                                                  ("wait", tour.PAGE_SECONDS, pid)])
        self.assertEqual(got[-3][:2], ("open", HOME))
        # the real table still gives a page that has no entry the default
        steps = tour.build_script(reg)
        self.assertEqual(sum(1 for s in steps if s.kind == "open"), 5)
        self.assertGreater(tour.duration(steps), 3 * tour.PAGE_SECONDS)

    def test_the_helpers_make_plain_steps(self):
        self.assertEqual(tour.typed("ab").arg, ("a", "b"))
        self.assertEqual(tour.press(3, 4), [("MOUSE_DOWN", 3, 4, 0), ("MOUSE_UP", 3, 4, 0)])
        path = tour.drag(lambda app, page: ((1, 1), (5, 1)), steps=4).arg(None, None)
        self.assertEqual(path[0], ("MOUSE_DOWN", 1, 1, 0))
        self.assertEqual(path[-1], ("MOUSE_UP", 5, 1, 0))
        self.assertEqual({e[0] for e in path[1:-1]}, {"MOUSE_DRAG"})
        self.assertEqual(tour.drag(lambda app, page: None).arg(None, None), [])
        self.assertEqual(tour.SPEEDS, (0.5, 1.0, 2.0))


# --------------------------------------------------------------------------- #
class SteppingTests(_Base):
    def test_a_static_app_does_not_move_until_it_is_advanced(self):
        app = _build()
        t = tour.play(app, steps=[tour.open_page("alpha"), tour.wait(1.0),
                                  tour.open_page("beta")], strict=True)
        self.assertIs(tour.playing(app), t)
        _idle(app, 6)                                   # the loop ticks, the clock stands still
        self.assertEqual((t.index, _where(app), t.alive), (0, HOME, True))
        now = app.clock()
        self.assertIs(tour.advance(app, now), t)        # not later: nothing
        self.assertEqual(t.index, 0)
        tour.advance(app, now + 0.1)
        self.assertEqual(_where(app), "alpha")
        tour.advance(app, now + 0.1)                    # the same time again
        tour.advance(app, now + 0.6)
        self.assertEqual(_where(app), "alpha")
        tour.advance(app, now + 60.0)                   # one call is MAX_STEP at most
        self.assertAlmostEqual(t.t, 0.1 + 0.5 + tour.MAX_STEP)
        self.assertEqual((_where(app), t.ended), ("beta", True))    # the last step: the end
        self.assertIsNone(tour.advance(app, now + 62.0))

    def test_a_short_script_runs_to_its_end_and_puts_everything_back(self):
        app = _build()
        theme = app.theme_key
        other = next(k for k in nav.theme_keys() if k != theme)
        ended = []
        t = _play(app, [tour.open_page("alpha"), tour.caption(("blurb", "alpha")),
                        tour.call(lambda a, page: a.set_theme(other)), tour.wait(1.5),
                        tour.open_page("beta"), tour.wait(0.3),
                        tour.open_page(HOME), tour.wait(0.2)], on_end=ended.append)
        self.assertTrue(app.capture_modals)
        self.assertEqual(nav.of(app).captures(sticky=True), [t.key])
        self.assertIn(nav.of(app).status_keys(), _TOUR_KEYS())
        frames = _idle(app, 3)
        self.assertEqual((_where(app), app.theme_key), ("alpha", other))
        bar = frames[-1].row(SIZE[1] - 2)
        self.assertIn("1/2", bar)                       # pages opened / pages in the script
        self.assertIn("Alpha page", bar)
        self.assertIn("The first throwaway", bar)
        _idle(app, 30)
        self.assertEqual(ended, [t])
        self.assertTrue(t.ended)
        self.assertFalse(t.alive)
        self.assertEqual(t.visited, ["alpha", "beta", HOME])
        self.assertEqual(_where(app), HOME)
        self.assertPutBack(app, theme)
        self.assertFalse(tour.stop(app))                # nothing left to stop

    def test_a_key_of_the_viewer_stops_it_and_goes_no_further(self):
        app = _build()
        theme = app.theme_key
        t = _play(app, [tour.open_page("alpha"), tour.focus(_field), tour.wait(30),
                        tour.open_page("beta")])
        _idle(app, 3)
        page = app.current_page()
        self.assertEqual((_where(app), t.alive), ("alpha", True))
        frames = _run(app, ["x"], [])
        self.assertFalse(t.alive)
        self.assertFalse(t.ended)
        self.assertEqual(_where(app), "alpha")          # stopped where it was
        self.assertIs(app.current_page(), page)
        self.assertEqual(page.field.value, "")          # the key went no further
        self.assertPutBack(app, theme)
        self.assertNotIn("▶", frames[-1].row(SIZE[1] - 2))
        _run(app, ["y"])
        self.assertEqual(page.field.value, "y")         # the next one is the page's
        _idle(app, 8)
        self.assertEqual(_where(app), "alpha")

    def test_a_mouse_press_stops_it_and_pointer_motion_does_not(self):
        app = _build()
        t = _play(app, [tour.open_page("alpha"), tour.wait(30)])
        _idle(app, 3)
        page = app.current_page()
        x, y = page.button.x + 1, page.button.y
        _run(app, [("MOUSE_MOVE", x, y)], [("MOUSE_MOVE", x + 1, y)])
        self.assertTrue(t.alive)
        _run(app, [("MOUSE_DOWN", x, y, 0)], [("MOUSE_UP", x, y, 0)], [])
        self.assertFalse(t.alive)
        self.assertEqual(page.asked, 0)                 # the press and its release were eaten
        self.assertIs(app.mouse_capture, app.saver.watch)
        self.assertIsNone(app.overlay)

    def test_space_pauses_and_resumes_and_plus_minus_set_the_speed(self):
        app = _build()
        t = _play(app, [tour.open_page("alpha"), tour.wait(1.0), tour.open_page("beta"),
                        tour.wait(30)])
        _idle(app, 3)
        self.assertEqual(_where(app), "alpha")
        frames = _run(app, [" "], [])
        self.assertTrue(t.paused)
        self.assertTrue(t.alive)
        self.assertIn("‖", frames[-1].row(SIZE[1] - 2))
        at = t.t
        _idle(app, 30)                                  # three seconds of the clock
        self.assertEqual((_where(app), t.t), ("alpha", at))
        frames = _run(app, [" "], [])
        self.assertFalse(t.paused)
        self.assertIn("▶", frames[-1].row(SIZE[1] - 2))
        _idle(app, 12)
        self.assertEqual(_where(app), "beta")
        self.assertEqual(tour.speed(app), 1.0)
        _run(app, ["+"])
        self.assertEqual((tour.speed(app), t.alive), (2.0, True))
        _run(app, ["+"], ["-"], ["-"], ["-"])
        self.assertEqual((tour.speed(app), t.alive), (0.5, True))
        before = t.t
        _idle(app, 9)                                   # ten ticks at half speed
        self.assertAlmostEqual(t.t - before, 0.5, places=6)
        self.assertEqual(tour.set_speed(app, 1.2), 1.0)

    def test_keys_and_clicks_a_step_injects_do_not_stop_it(self):
        app = _build()
        t = _play(app, [tour.open_page("alpha"), tour.click(_field),
                        tour.typed("ab", gap=0.1), tour.keys("END", "c"), tour.wait(30)])
        _idle(app, 16)
        self.assertTrue(t.alive)
        self.assertEqual(app.current_page().field.value, "abc")
        self.assertEqual(len(t.expected), 0)            # every one of them was seen again
        self.assertEqual(t.errors, [])
        _run(app, ["c"])                                # the same key from the viewer is not
        self.assertFalse(t.alive)
        self.assertEqual(app.current_page().field.value, "abc")

    def test_it_goes_on_while_a_dialog_is_open_and_closes_it_with_its_own_key(self):
        app = _build()
        pages = []
        t = _play(app, [tour.open_page("alpha"), tour.call(lambda a, page: pages.append(page)),
                        tour.click(lambda p: p.button),
                        tour.wait(0.6), tour.keys("ENTER"), tour.wait(0.4),
                        tour.open_page("beta"), tour.wait(30)])
        # One run of the loop: the harness ends a dialog that is open when a run ends.
        frames = _idle(app, 24)
        shown = [f.find("Probe dialog text") is not None for f in frames]
        self.assertGreaterEqual(shown.count(True), 4)   # it stayed up while the tour waited
        self.assertFalse(shown[-1])
        self.assertEqual(pages[0].asked, 1)             # closed by the tour's Enter
        self.assertTrue(t.alive)
        self.assertEqual(_where(app), "beta")           # and on to the next page
        self.assertIsNone(app.overlay)

    def test_a_stop_closes_the_dialog_the_tour_had_open(self):
        app = _build()
        t = _play(app, [tour.open_page("alpha"), tour.click(lambda p: p.button),
                        tour.wait(30)])
        frames = _run(app, *([[]] * 8 + [["x"]] + [[]] * 8))
        shown = [f.find("Probe dialog text") is not None for f in frames]
        self.assertTrue(shown[7])                       # open when the viewer's key came
        self.assertEqual(shown[11:], [False] * len(shown[11:]))     # closed, the loop ran on
        self.assertFalse(t.alive)
        self.assertEqual(app.current_page().asked, 1)   # message_box came back
        self.assertEqual(app.current_page().field.value, "")
        self.assertIsNone(app.overlay)
        self.assertFalse(app.capture_modals)

    def test_a_page_too_big_for_the_terminal_is_shown_and_passed_over(self):
        app = _build()

        def boom(a, page):
            raise AssertionError("a step of a page that shows its size card ran")

        step = tour.call(boom)
        step.page = "big"
        t = _play(app, [tour.open_page("big"), step, tour.open_page("alpha"), tour.wait(30)])
        frames = _idle(app, 3)
        self.assertEqual(_where(app), "big")
        self.assertIn(i18n.t("demo.tour.small")[:30], frames[-1].row(SIZE[1] - 2))
        _idle(app, int(tour.SMALL_SECONDS * 10) + 2)
        self.assertEqual((_where(app), t.alive), ("alpha", True))

    def test_a_step_that_raises_is_left_out_unless_strict(self):
        app = _build()

        def boom(a, page):
            raise ValueError("boom")

        steps = [tour.open_page("alpha"), tour.call(boom), tour.wait(0.2),
                 tour.open_page("beta"), tour.wait(30)]
        t = tour.play(app, steps=steps, clock=Ticker())
        _idle(app, 6)
        self.assertEqual((_where(app), t.alive, len(t.errors)), ("beta", True, 1))
        t = tour.play(app, steps=steps, clock=Ticker(), strict=True)     # play again: from the top
        self.assertEqual(t.index, 0)
        with self.assertRaises(ValueError):
            _idle(app, 6)
        tour.stop(app)

    def test_the_bar_is_the_last_row_of_the_page_area(self):
        app = _build()
        _play(app, [tour.open_page("alpha"), tour.caption(("blurb", "alpha")), tour.wait(30)])
        frames = _idle(app, 3)
        cols, rows = SIZE
        _px, py, _pw, ph = app.page_rect()
        self.assertEqual(py + ph - 1, rows - 2)
        bar, status = frames[-1].row(rows - 2), frames[-1].row(rows - 1)
        self.assertTrue(bar.startswith(" ▶ 1/1 "), bar)
        self.assertIn(i18n.t("demo.tour.hint.short"), bar)
        self.assertTrue(status.rstrip().endswith(_TOUR_KEYS()), status)   # the row stays the app's
        self.assertNotIn("▶", status)


# --------------------------------------------------------------------------- #
def _short(app):
    return [tour.open_page(HOME), tour.caption("home.hello"), tour.wait(0.6),
            tour.keys("DOWN", "DOWN", gap=0.2), tour.wait(0.4)]


def _read_cast(path):
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    return json.loads(lines[0]), [json.loads(line) for line in lines[1:] if line]


class RecordTests(_Base):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_record_cast_writes_the_same_file_every_time(self):
        one, two = os.path.join(self.dir, "one.cast"), os.path.join(self.dir, "two.cast")
        monotonic = __import__("time").monotonic
        info = tour.record_cast(one, size=SIZE, steps=_short, strict=True)
        self.assertIs(__import__("time").monotonic, monotonic)          # the clock is back
        tour.record_cast(two, size=SIZE, steps=_short, strict=True)
        with open(one, "rb") as f, open(two, "rb") as g:
            data = f.read()
            self.assertEqual(data, g.read())
        self.assertEqual(info["bytes"], len(data))
        self.assertTrue(info["ended"])
        self.assertEqual(info["pages"], [HOME])
        head, events = _read_cast(one)
        self.assertEqual((head["version"], head["width"], head["height"]), (2, 80, 24))
        self.assertEqual(len(events), info["events"])
        self.assertAlmostEqual(events[-1][0], info["seconds"], places=1)

    def test_dice_and_worker_threads_do_not_reach_the_recording(self):
        """The reveal effects of the Text page take their seeds from the
        ``random`` module and the Backup page runs its job in a worker
        thread: two recordings are the same file all the same, and the
        caller's dice are where they were."""
        import random
        real = demo_registry.discover()
        reg = Registry([real.find("text"), real.find("backup")])
        seen = {}

        def reveal(app, page):
            page.tabs.select(1, app)
            page.replay(app)

        def run(app, page):
            seen["started"] = page.start_backup(app)
            seen["page"] = page

        def steps(app):
            return [tour.open_page("text"), tour.call(reveal), tour.wait(1.0),
                    tour.open_page("backup"), tour.call(run), tour.wait(2.5),
                    tour.call(lambda app, page: seen.update(steps=page.gate.done)),
                    tour.open_page(HOME), tour.wait(0.3)]

        files = []
        random.seed(4711)
        before = random.getstate()
        for name in ("one.cast", "two.cast"):
            path = os.path.join(self.dir, name)
            info = tour.record_cast(path, steps=steps, registry=reg, strict=True)
            self.assertTrue(seen["started"])
            self.assertGreater(seen["steps"], 15)       # a step for every tick, each time
            seen.setdefault("first", seen["steps"])
            self.assertEqual(seen["steps"], seen["first"])
            self.assertTrue(info["ended"])
            self.assertEqual(info["errors"], [])
            self.assertEqual(info["pages"], ["text", "backup", HOME])
            with open(path, "rb") as f:
                files.append(f.read())
            random.seed(99)                         # whatever the caller rolled in between
        self.assertEqual(files[0], files[1])
        random.setstate(before)
        want = random.random()
        random.setstate(before)
        tour.record_cast(None, size=SIZE, steps=_short)
        self.assertEqual(random.random(), want)

    def test_write_cast_leaves_out_frames_that_changed_nothing(self):
        path = os.path.join(self.dir, "w.cast")
        nothing = tour.CAST_NOTHING
        frames = [(0.0, "first ▀▀"), (0.1, nothing), (0.2, nothing), (0.3, "second"),
                  (0.3, " more"), (0.4, nothing), (0.5, nothing)]
        self.assertEqual(tour.write_cast(path, frames, (80, 24)), 3)
        head, events = _read_cast(path)
        self.assertEqual((head["width"], head["height"]), (80, 24))
        self.assertEqual(events, [[0.0, "o", "first ▀▀"], [0.3, "o", "second more"],
                                  [0.5, "o", nothing]])       # the last one keeps the length
        with open(path, "rb") as f:
            data = f.read()
        self.assertIn("▀▀".encode("utf-8"), data)               # UTF-8, not \\u2580
        self.assertIn(b"\\u001b[H", data)                         # control characters stay escaped
        self.assertEqual(tour.write_cast(path, [], (80, 24)), 0)

    def test_record_says_where_the_file_went(self):
        app = _build()
        path = os.path.join(self.dir, tour.CAST_NAME)
        self.assertEqual(tour.record(app, path, steps=_short), path)
        head, events = _read_cast(path)
        self.assertEqual((head["version"], head["width"], head["height"]),
                         (2,) + tour.CAST_SIZE)
        self.assertTrue(events)
        self.assertTrue(all(kind == "o" and isinstance(text, str) for _, kind, text in events))
        frame = Harness(app, size=SIZE).frame()
        self.assertIsNotNone(frame.find(i18n.t("demo.tour.record.done", time="0:01",
                                               size="", path="")[:14]))

    def test_record_asks_before_it_overwrites(self):
        app = _build()
        path = os.path.join(self.dir, "there.cast")
        with open(path, "w", encoding="utf-8") as f:
            f.write("mine")
        with mock.patch.object(app, "confirm", return_value=False) as confirm:
            self.assertIsNone(tour.record(app, path, steps=_short))
        confirm.assert_called_once()
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "mine")
        with mock.patch.object(app, "confirm", return_value=True):
            self.assertEqual(tour.record(app, path, steps=_short), path)
        self.assertEqual(_read_cast(path)[0]["version"], 2)

    def test_record_stops_a_playing_tour_and_names_a_failure(self):
        app = _build()
        t = _play(app, [tour.wait(30)])
        with mock.patch.object(tour, "record_cast", side_effect=OSError("disk full")):
            self.assertIsNone(tour.record(app, os.path.join(self.dir, "no.cast")))
        self.assertFalse(t.alive)
        self.assertIsNotNone(Harness(app, size=SIZE).frame().find("disk full"))

    def test_the_command_line_records_without_running_the_demo(self):
        path = os.path.join(self.dir, "cli.cast")
        info = {"path": path, "bytes": 10, "seconds": 61.0, "events": 3, "steps": 5,
                "pages": [HOME, "alpha", HOME], "ended": True, "errors": []}
        said = []
        with mock.patch.object(tour, "record_cast", return_value=info) as record, \
                mock.patch.object(demo.DemoApp, "run", side_effect=AssertionError("ran")), \
                mock.patch.object(demo, "_say", said.append):
            with self.assertRaises(SystemExit) as stop:
                demo.main(["--record", path, "--theme", "dracula"])
            self.assertEqual(stop.exception.code, 0)
            record.assert_called_once_with(path, theme="dracula")
            self.assertIn(path, said[0])
            self.assertIn("1:01", said[0])
            info["ended"] = False
            with self.assertRaises(SystemExit) as stop:
                demo.main(["--record", path])
            self.assertEqual(stop.exception.code, 1)


# --------------------------------------------------------------------------- #
#: Seconds of the made-up clock per frame of the whole tour below. The
#: recorder's own step (``tour.CAST_STEP``) draws five times the
#: frames; the script, its steps and its length are the same.
FULL_STEP = 0.5


class FullTourTests(_Base):
    """The whole tour, once: headless at 100x30 on the recording's clock,
    every step's exception raised."""

    @classmethod
    def setUpClass(cls):
        i18n.reset()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.tmp.name, tour.CAST_NAME)
        cls.seen = {"bars": [], "text": object()}

        def watch(app, t):
            seen = cls.seen
            seen["app"] = app
            seen.setdefault("theme", app.theme_key)
            if t.alive and t.cur is not None and t.text is not seen["text"]:
                seen["text"] = t.text
                frame = Frame.from_screen(app.screen)
                seen["bars"].append((t.cur, frame.row(app.rows - 2), frame.row(app.rows - 1)))

        cls.info = tour.record_cast(cls.path, strict=True, watch=watch, step=FULL_STEP)
        cls.ids = [info.id for info in demo_registry.discover().pages()]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()
        i18n.reset()

    def test_it_ran_to_its_end_over_every_page_once(self):
        info = self.info
        self.assertTrue(info["ended"])
        self.assertEqual(info["errors"], [])
        self.assertEqual(info["pages"], [HOME] + self.ids + [HOME])
        self.assertEqual(info["steps"], len(tour.build_script(demo_registry.discover())))
        # three to five minutes at speed 1 (every page adds its stop). The
        # coarse clock here rounds the waits up: a second more in all than
        # with the recorder's own step.
        self.assertGreaterEqual(info["seconds"], 180.0)
        self.assertLessEqual(info["seconds"], 300.0 + 4 * FULL_STEP)

    def test_it_left_the_app_on_home_with_everything_put_back(self):
        app = self.seen["app"]
        self.assertEqual(_where(app), HOME)
        self.assertPutBack(app, self.seen["theme"])

    def test_the_caption_bar_was_there_on_every_page(self):
        bars = self.seen["bars"]
        total = len(self.ids)
        on = {page for page, _bar, _status in bars}
        self.assertEqual(on, set(self.ids) | {HOME})
        for page, bar, status in bars:
            self.assertTrue(bar.startswith(" ▶ "), (page, bar))
            self.assertIn("/%d " % total, bar[:12])
            # the tour's keys, as many of them as the focused widget's hint leaves room for
            self.assertTrue(status.rstrip().endswith(_TOUR_KEYS()), (page, status))
            self.assertNotIn("F10:menu", status)
        self.assertIn(i18n.t("demo.tour.home.hello"), "".join(bar for _p, bar, _s in bars[:3]))
        self.assertIn(i18n.t("demo.tour.home.bye"), bars[-1][1])
        self.assertTrue(bars[-1][1].startswith(" ▶ %d/%d " % (total, total)))
        # at 100 columns every caption leaves room for the hint
        hint = i18n.t("demo.tour.hint.short")
        self.assertEqual([bar for _p, bar, _s in bars if "│" in bar and hint not in bar], [])

    def test_the_file_is_an_asciicast(self):
        info = self.info
        self.assertEqual(info["path"], self.path)
        self.assertEqual(info["bytes"], os.path.getsize(self.path))
        self.assertGreater(info["bytes"], 100000)
        head, events = _read_cast(self.path)
        self.assertEqual(head["version"], 2)
        self.assertEqual((head["width"], head["height"]), tour.CAST_SIZE)
        self.assertEqual(head["title"], i18n.t("demo.tour.cast.title"))
        self.assertNotIn("timestamp", head)             # the same file on every run
        self.assertEqual(len(events), info["events"])
        times = [t for t, _kind, _text in events]
        self.assertEqual(times, sorted(times))
        self.assertEqual({kind for _t, kind, _text in events}, {"o"})
        self.assertAlmostEqual(times[-1], info["seconds"], delta=1.0)
        self.assertTrue(all(isinstance(text, str) and text for _t, _kind, text in events))


if __name__ == "__main__":
    unittest.main()

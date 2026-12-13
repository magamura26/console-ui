"""
The log explorer page: the level filter and "only hits" shrink the view, an
invalid regular expression turns the badge red and raises nothing, the
search marks and walks its matches, pause freezes the count, the tail
follows the newest line until the reader scrolls up, bookmarks toggle and
jump, and a log at its full size still composes a frame.

Headless: nothing reaches a terminal. Time is a fake clock assigned to
``app.clock``, so lines arrive only when a test moves it.
"""
import os
import sys
import time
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
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import logs  # noqa: E402

SIZE = (100, 30)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _build(cols=SIZE[0], rows=SIZE[1]):
    app = demo.build(cols, rows, static=True, page="logs")
    clock = Clock()
    app.clock = clock
    return app, app.pm.current, clock


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _type(app, text):
    for ch in text:
        app._dispatch(ch)


def _advance(app, clock, seconds=1.0, ticks=5):
    for _ in range(ticks):
        clock.now += seconds / ticks
        app.on_tick()


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


# --------------------------------------------------------------------------- #
class HistoryTests(_Base):
    def test_a_history_made_ahead_is_the_one_the_page_makes(self):
        import threading
        from demo.kit import sim
        logs._HISTORY.clear()
        app, page, _ = _build()                             # made by the page
        own = list(page.lines), dict(page.state["minutes"]), dict(page.state["seconds"])
        feed_at = page.state["feed"].snapshot()
        logs._HISTORY.clear()
        th = threading.Thread(target=logs.warm, args=(app,))   # made by a worker
        th.start()
        th.join()
        self.assertEqual(len(logs._HISTORY), 1)
        again, page2, _ = _build()                          # served from what it made
        self.assertEqual((list(page2.lines), page2.state["minutes"], page2.state["seconds"]), own)
        self.assertEqual(page2.state["feed"].snapshot(), feed_at)
        self.assertEqual(logs.history(sim.Sim(sim.SEED))[0], tuple(own[0]))


class FilterTests(_Base):
    def test_it_opens_on_tens_of_thousands_of_lines(self):
        app, page, _ = _build()
        self.assertEqual(len(page.lines), logs.HISTORY_LINES)
        self.assertGreaterEqual(logs.HISTORY_LINES, 20000)
        frame = _frame(app)
        self.assertIsNotNone(frame.find("30,000 of 30,000"))
        self.assertTrue(page.list.follow)
        self.assertEqual(page.list.sel, len(page.view) - 1)       # on the newest line

    def test_the_level_filter_reduces_the_row_count(self):
        app, page, _ = _build()
        total = len(page.view)
        counts = []
        for i in range(4):
            page.levels.select(i, app)
            counts.append(len(page.view))
        self.assertEqual(counts[0], total)
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertLess(counts[3], counts[0] // 4)
        lines = page.lines
        self.assertTrue(all(lines[i].level == "ERROR" for i in page.view))
        frame = _frame(app)
        self.assertIsNotNone(frame.find("{:,} of 30,000".format(counts[3])))

    def test_an_invalid_pattern_shows_an_error_badge_and_raises_nothing(self):
        app, page, _ = _build()
        self.assertTrue(logs.focus(app, page.search))
        _type(app, "([")
        self.assertIsNone(page.regex)
        self.assertEqual(page.badge.role, "danger")
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.logs.badge.bad")))
        app.on_tick()
        self.assertFalse(page.find(1, app))                       # nothing to walk
        app._dispatch("BACKSPACE")
        app._dispatch("BACKSPACE")
        _type(app, "timeout")
        self.assertIsNotNone(page.regex)
        self.assertEqual(page.badge.role, "info")
        self.assertNotEqual(page.badge.role, "danger")

    def test_the_search_walks_its_matches(self):
        app, page, _ = _build()
        page._typed("deadlock", app)
        self.assertGreater(page.matches, 0)
        self.assertTrue(page.find(1, app))
        first = page.lines[page.view[page.list.sel]]
        self.assertIn("deadlock", first.text)
        self.assertFalse(page.list.follow)
        logs.focus(app, page.list)
        app._dispatch("n")
        second = page.lines[page.view[page.list.sel]]
        self.assertIn("deadlock", second.text)
        self.assertNotEqual(first.seq, second.seq)
        app._dispatch("N")
        self.assertEqual(page.lines[page.view[page.list.sel]].seq, first.seq)
        frame = _frame(app)
        y = page.list.y + 1 + page.list.sel - page.list.top
        x = frame.row(y).find("deadlock")
        self.assertGreater(x, 0)
        self.assertEqual(frame.cell(x, y)[1], "selFg")            # the selected row ...
        page.list.select(page.list.sel - 1, app)
        frame = _frame(app)
        hit = [(xx, yy) for yy in range(frame.rows) for xx in range(frame.cols - 8)
               if frame.row(yy)[xx:xx + 8] == "deadlock" and frame.cell(xx, yy)[1] == "hotkey"]
        self.assertTrue(hit)                                      # ... and a marked one

    def test_only_hits_hides_the_rest(self):
        app, page, _ = _build()
        page._typed("timeout", app)
        page.only.checked = True
        app.on_tick()
        self.assertEqual(len(page.view), page.matches)
        self.assertTrue(all("timeout" in page.lines[i].text for i in page.view))
        self.assertLess(len(page.view), 3000)

    def test_esc_clears_the_search_first(self):
        app, page, _ = _build()
        page.search.value = "error"
        page._typed("error", app)
        app.nav.escape()
        self.assertEqual(page.state["query"], "")
        self.assertIs(app.pm.current, page)
        app.nav.escape()
        self.assertIs(app.pm.current, app.home)


# --------------------------------------------------------------------------- #
class TailTests(_Base):
    def test_lines_arrive_with_time_and_pause_freezes_the_count(self):
        app, page, clock = _build()
        n0 = len(page.lines)
        for _ in range(10):
            app.on_tick()                                         # no time passed
        self.assertEqual(len(page.lines), n0)
        _advance(app, clock, 2.0)
        n1 = len(page.lines)
        self.assertGreater(n1, n0)
        page.toggle_pause(app)
        _advance(app, clock, 5.0)
        self.assertEqual(len(page.lines), n1)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.logs.st.paused")))
        page.toggle_pause(app)
        _advance(app, clock, 2.0)
        self.assertGreater(len(page.lines), n1)

    def test_the_tail_follows_unless_the_reader_scrolled_up(self):
        app, page, clock = _build()
        logs.focus(app, page.list)
        _advance(app, clock, 1.0)
        self.assertEqual(page.list.sel, len(page.view) - 1)
        for _ in range(5):
            app._dispatch("UP")
        self.assertFalse(page.list.follow)
        held = page.state["sel_seq"]
        _advance(app, clock, 2.0)
        self.assertEqual(page.state["sel_seq"], held)             # the view stays
        self.assertGreater(page.state["unseen"], 0)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.logs.st.scrolled",
                                               n="{:,}".format(page.state["unseen"]))))
        app._dispatch("END")
        self.assertTrue(page.list.follow)
        self.assertEqual(page.list.sel, len(page.view) - 1)
        self.assertEqual(page.state["unseen"], 0)

    def test_bookmarks_toggle_and_jump(self):
        app, page, _ = _build()
        logs.focus(app, page.list)
        app._dispatch("b")
        a = page.state["sel_seq"]
        for _ in range(40):
            app._dispatch("UP")
        app._dispatch("b")
        b = page.state["sel_seq"]
        self.assertEqual(sorted(page.state["marks"]), sorted([a, b]))
        app._dispatch("]")
        self.assertEqual(page.state["sel_seq"], a)
        app._dispatch("]")                                        # wraps around
        self.assertEqual(page.state["sel_seq"], b)
        frame = _frame(app)
        self.assertIsNotNone(frame.find("◆"))
        self.assertIsNotNone(frame.find(i18n.t("demo.logs.marks.title", n=2)))
        app._dispatch("b")                                        # off again
        self.assertEqual(list(page.state["marks"]), [a])

    def test_a_full_log_still_composes_quickly(self):
        app, page, _ = _build()
        page.ingest(app, logs.MAX_LINES)                          # past the cap
        self.assertLessEqual(len(page.lines), logs.MAX_LINES)
        page.newest(app)
        h = Harness(app, size=SIZE)
        h.frame()
        t0 = time.perf_counter()
        for _ in range(5):
            h.frame()
        per = (time.perf_counter() - t0) / 5
        self.assertLess(per, 0.25)
        self.assertEqual(check.bounds_problems(app), [])

    def test_state_survives_a_remount(self):
        app, page, _ = _build()
        page.levels.select(2, app)
        page._typed("timeout", app)
        page.toggle_mark(app)
        app.pm.refresh()
        _frame(app)
        self.assertEqual(page.levels.sel, 2)
        self.assertEqual(page.search.value, "timeout")
        self.assertEqual(len(page.state["marks"]), 1)
        self.assertTrue(all(page.lines[i].level in ("WARN", "ERROR") for i in page.view))


if __name__ == "__main__":
    unittest.main()

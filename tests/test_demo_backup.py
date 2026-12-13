"""
The backup console page: a run driven by ``run_worker`` moves the progress
bar and writes to the log, Cancel stops the worker, a fault ends in a
failure toast, the restore wizard refuses an empty target and restores
once it has one, leaving the page cancels a run, and nothing moves by
itself in a static app.

Headless: nothing reaches a terminal. Every worker thread a test starts is
joined before the test ends.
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
from demo.usecases import backup  # noqa: E402

SIZE = (100, 30)


def _build(cols=SIZE[0], rows=SIZE[1]):
    app = demo.build(cols, rows, static=True, page="backup")
    return app, app.pm.current


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _steps(app, page, n):
    """Tick ``n`` times; after each tick wait until the worker has taken
    the step, then run what it posted."""
    for _ in range(n):
        want = page.gate.done + 1
        app.on_tick()
        end = time.monotonic() + 5
        while page.gate.done < want and not page.worker.done and time.monotonic() < end:
            time.sleep(0.002)
        app._run_posted()


def _finish(app, page):
    """Tick until the worker ends, then deliver its outcome."""
    end = time.monotonic() + 20
    while not page.worker.done and time.monotonic() < end:
        _steps(app, page, 1)
    page.worker.thread.join(5)
    app._run_posted()


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.workers = []

    def tearDown(self):
        for w in self.workers:
            w.cancel()
            if w.thread is not None:
                w.thread.join(5)
                self.assertFalse(w.thread.is_alive())
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def start(self, app, page):
        self.assertTrue(page.start_backup(app))
        self.workers.append(page.worker)
        return page.worker


# --------------------------------------------------------------------------- #
class RunTests(_Base):
    def test_a_run_moves_the_progress_bar_and_writes_the_log(self):
        app, page = _build()
        job = page.selected_job()
        log_before = len(page.state["log"])
        self.start(app, page)
        self.assertEqual(job[1], "running")
        self.assertEqual(page.progress.value, 0)
        _steps(app, page, 8)
        self.assertGreater(page.progress.value, 0)
        self.assertGreater(page.state["run"]["done"] + page.state["run"]["mbdone"], 0)
        self.assertGreater(len(page.state["log"]), log_before)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.backup.log.start", job=job[0],
                                               target=job[3])[:20]))
        self.assertIsNotNone(frame.find(page.state["run"]["file"][:20]))
        _finish(app, page)
        self.assertEqual(page.state["run"]["state"], "done")
        self.assertEqual(page.progress.value, 100)
        self.assertEqual(job[1], "ok")
        self.assertTrue(any("backed up" in toast_text(tt) for tt in app._toasts))

    def test_cancel_stops_the_worker(self):
        app, page = _build()
        worker = self.start(app, page)
        _steps(app, page, 3)
        self.assertFalse(page.cancel_btn.disabled)
        self.assertTrue(page.cancel_run(app))
        worker.thread.join(5)
        self.assertFalse(worker.thread.is_alive())
        self.assertTrue(worker.cancelled)
        self.assertEqual(page.state["run"]["state"], "cancelled")
        value = page.progress.value
        for _ in range(5):                       # nothing moves any more
            app.on_tick()
        app._run_posted()
        self.assertEqual(page.progress.value, value)
        self.assertTrue(page.cancel_btn.disabled)
        self.assertFalse(page.run_btn.disabled)

    def test_the_cancel_button_runs_cancel(self):
        app, page = _build()
        worker = self.start(app, page)
        page.cancel_btn.activate(app)
        worker.thread.join(5)
        self.assertTrue(worker.cancelled)

    def test_a_fault_ends_in_a_failure_toast(self):
        app, page = _build()
        page.o_fault.checked = True
        app.on_tick()                            # the option is polled
        self.assertTrue(page.state["options"]["fault"])
        self.start(app, page)
        _finish(app, page)
        self.assertEqual(page.state["run"]["state"], "failed")
        self.assertEqual(page.selected_job()[1], "failed")
        self.assertTrue(any(tt[1] == "danger" for tt in app._toasts))
        self.assertEqual(page.state["log"][-1][0], "error")

    def test_leaving_the_page_cancels_the_run(self):
        app, page = _build()
        worker = self.start(app, page)
        app.nav.escape()                         # back to Home
        worker.thread.join(5)
        self.assertTrue(worker.cancelled)
        self.assertIs(app.pm.current, app.home)

    def test_a_static_app_does_not_move_by_itself(self):
        app, page = _build()
        first = _frame(app).text()
        for _ in range(20):
            app.on_tick()
        self.assertEqual(_frame(app).text(), first)
        self.assertIsNone(page.worker)
        again, _ = _build()
        self.assertEqual(_frame(again).text(), first)


def toast_text(toast):
    """The text of an entry of ``app._toasts`` (text first in the tuple)."""
    return str(toast[0])


# --------------------------------------------------------------------------- #
class WizardTests(_Base):
    def test_the_wizard_refuses_an_empty_target(self):
        app, page = _build()
        page.seg.select(2, app)
        self.assertTrue(page.wizard_next(app))           # a snapshot is selected
        self.assertEqual(page.state["wiz"]["step"], 1)
        self.assertFalse(page.wizard_next(app))          # nothing typed
        self.assertEqual(page.state["wiz"]["step"], 1)
        self.assertEqual(page.validate(app), [i18n.t("demo.backup.err.empty")])
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.backup.err.empty")))
        page._set_target("restore/here", app)           # relative: refused too
        self.assertFalse(page.wizard_next(app))
        self.assertEqual(page.validate(app), [i18n.t("demo.backup.err.absolute")])

    def test_a_restore_runs_to_the_end(self):
        app, page = _build()
        page.seg.select(2, app)
        page.wizard_next(app)
        page._use_scratch(app)
        self.assertTrue(page.state["wiz"]["target"].startswith("/restore/"))
        self.assertTrue(page.wizard_next(app))
        self.assertEqual(page.state["wiz"]["step"], 2)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(page.state["wiz"]["target"]))
        self.assertTrue(page.wizard_next(app))           # Restore
        self.workers.append(page.worker)
        self.assertEqual(page.state["run"]["kind"], "restore")
        _finish(app, page)
        self.assertEqual(page.state["run"]["state"], "done")
        self.assertEqual(page.r_progress.value, 100)
        self.assertTrue(any(tt[1] == "success" for tt in app._toasts))

    def test_esc_goes_back_a_step_first(self):
        app, page = _build()
        page.seg.select(2, app)
        page.wizard_next(app)
        app.nav.escape()
        self.assertEqual(page.state["wiz"]["step"], 0)
        self.assertIs(app.pm.current, page)
        app.nav.escape()
        self.assertIs(app.pm.current, app.home)


# --------------------------------------------------------------------------- #
class SourcesAndStateTests(_Base):
    def test_space_toggles_a_folder_and_its_children(self):
        app, page = _build()
        page.seg.select(1, app)
        tree = page.tree
        root = tree.roots[0]
        self.assertEqual(page.check_state(root), "all")
        tree.sel = 0
        tree.on_key(" ", app)
        self.assertEqual(page.check_state(root), "none")
        tree.on_key(" ", app)
        self.assertEqual(page.check_state(root), "all")
        self.assertEqual(page.check_state(tree.roots[1]), "some")   # media is out

    def test_save_schedule_updates_the_job(self):
        app, page = _build()
        page.seg.select(1, app)
        page.f_repeat.select(1, app)
        page.f_keep.set_value(90, app)
        self.assertTrue(page.save_schedule(app))
        job = page.state["jobs"][0]
        self.assertTrue(job[6].startswith(i18n.t("demo.backup.repeat.weekly").lower()))
        self.assertIn("90", page.state["log"][-1][1])

    def test_a_target_typed_with_the_keys_reaches_the_wizard(self):
        # a plain TextInput tells on_change about a paste only
        app, page = _build()
        page.seg.select(2, app)
        page.wizard_next(app)
        self.assertFalse(page.wizard_next(app))          # nothing typed: an error
        self.assertTrue(page.state["wiz"]["error"])
        for key in "/srv/typed":
            page.w_target.on_key(key, app)
        page.tick(app, app.clock())
        self.assertEqual(page.state["wiz"]["target"], "/srv/typed")
        self.assertEqual(page.state["wiz"]["error"], "")    # typing clears it
        app.pm.refresh()                                     # kept for a remount
        self.assertEqual(page.w_target.value, "/srv/typed")
        for key in ("BACKSPACE",) * 6:
            page.w_target.on_key(key, app)
        self.assertTrue(page.wizard_next(app))               # read without a tick too
        self.assertEqual(page.state["wiz"]["target"], "/srv")
        self.assertEqual(page.state["wiz"]["step"], 2)

    def test_state_survives_a_remount(self):
        app, page = _build()
        page.seg.select(2, app)
        page.wizard_next(app)
        page._set_target("/srv/restore", app)
        app.pm.refresh()
        _frame(app)
        self.assertEqual(page.state["view"], 2)
        self.assertEqual(page.state["wiz"]["step"], 1)
        self.assertEqual(page.w_target.value, "/srv/restore")
        self.assertFalse(page.views[2].hidden)

    def test_every_view_fits_at_every_size(self):
        for view in range(3):
            for size in ((140, 40), (100, 30), (80, 24)):
                with self.subTest(view=view, size=size):
                    app, page = _build(*size)
                    page.seg.select(view, app)
                    _frame(app)
                    self.assertEqual(check.bounds_problems(app), [])


if __name__ == "__main__":
    unittest.main()

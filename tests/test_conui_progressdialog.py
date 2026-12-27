"""
Headless tests for dialogs.progress_dialog: it returns at once, a timer moves
its bars, and its buttons work by keyboard and mouse.
"""
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402

SIZE = (100, 30)


class _Run:
    """An app whose F5 opens a progress box; what the callbacks said."""

    def __init__(self, pause=True, background=True, tick=False):
        self.app = App(cols=SIZE[0], rows=SIZE[1])
        self.log = []
        self.box = None
        self.pause, self.background, self.tick = pause, background, tick
        self.seen = []                  # keys that reached the page
        self.app.key_capture = self.capture

    def capture(self, app, key):
        self.seen.append(key)           # every key that got past the blockers
        if app._blockers:
            return key
        if key != "F5":
            return None
        self.box = dialogs.progress_dialog(
            app, "Copying", on_cancel=lambda a: self.log.append("cancel"),
            on_pause=(lambda a, p: self.log.append(("pause", p))) if self.pause else None,
            on_background=(lambda a: self.log.append("background"))
            if self.background else None)
        self.log.append("returned")
        if self.tick:
            app.call_later(0, self.step)
        return None

    def step(self):
        self.box.update("a.bin", 50, 200, speed=2048, eta=65, file_done=75,
                        file_total=100)

    def run(self, batches):
        self.frames = Harness(self.app, size=SIZE).run([["F5"]] + batches)
        return self

    def find(self, text):
        for f in reversed(self.frames):
            at = f.find(text)
            if at:
                return at
        return None


def _click(x, y):
    return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]


class TestProgress(unittest.TestCase):
    def test_returns_at_once_and_a_timer_updates_it(self):
        r = _Run(tick=True).run([[], []])
        self.assertEqual(r.log, ["returned"])
        text = r.frames[-1].text()
        for want in ("Copying", "a.bin", " 75%", " 25%", "2.0 KB/s", "ETA 1:05",
                     "Pause", "Background", "Cancel"):
            self.assertIn(want, text)

    def test_keys_pause_resume_and_cancel(self):
        r = _Run().run([["ENTER"]])
        self.assertIn("Resume", r.frames[-1].text())
        r = _Run().run([["ENTER"], [" "], ["ESCAPE"]])
        self.assertEqual(r.log, ["returned", ("pause", True), ("pause", False), "cancel"])
        self.assertTrue(r.box.shown)        # the caller closes it
        r = _Run().run([["BACKTAB"], ["ENTER"]])
        self.assertEqual(r.log, ["returned", "cancel"])

    def test_keys_do_not_reach_the_page(self):
        r = _Run().run([["x", "F10", "F5"]])
        self.assertEqual(r.seen, ["F5"])        # only the one that opened the box
        self.assertEqual(r.log, ["returned"])

    def test_background_hides_and_show_brings_it_back(self):
        r = _Run().run([["TAB"], ["ENTER"], ["x"]])
        self.assertEqual(r.log, ["returned", "background"])
        self.assertFalse(r.box.shown)
        self.assertNotIn("Copying", r.frames[-1].text())
        self.assertEqual(r.seen, ["F5", "x"])
        self.assertEqual(r.app.widgets, [])
        r.box.update("b.bin", 1, 2)
        r.box.show()
        self.assertIn("b.bin", Harness(r.app, size=SIZE).frame().text())

    def test_close_is_idempotent_and_final(self):
        r = _Run().run([])
        r.box.close()
        r.box.close()
        r.box.show()
        self.assertFalse(r.box.shown)
        self.assertEqual((r.app.widgets, list(r.app._blockers)), ([], []))

    def test_only_cancel_without_the_other_callbacks(self):
        r = _Run(pause=False, background=False).run([["ENTER"]])
        self.assertEqual(r.log, ["returned", "cancel"])
        self.assertNotIn("Pause", r.frames[-1].text())
        self.assertNotIn("Background", r.frames[-1].text())

    def test_mouse_buttons_and_no_double_click_press(self):
        probe = _Run().run([[]])
        px, py = probe.find("Pause")
        cx, cy = probe.find("Cancel")
        r = _Run().run([_click(px, py), _click(cx, cy)])
        self.assertEqual(r.log, ["returned", ("pause", True), "cancel"])
        r = _Run().run([_click(2, 2), _click(2, 2)])     # double click beside it
        self.assertEqual(r.log, ["returned"])

    def test_title_drag_moves_the_box(self):
        tx, ty = _Run().run([[]]).find(" Copying ")
        r = _Run().run([[("MOUSE_DOWN", tx, ty, 0)], [("MOUSE_DRAG", tx + 5, ty - 3, 0)],
                        [("MOUSE_UP", tx + 5, ty - 3, 0)]])
        self.assertEqual(r.find(" Copying "), (tx + 5, ty - 3))

    def test_a_modal_dialog_on_top_takes_the_keys(self):
        app = App(cols=SIZE[0], rows=SIZE[1])
        got = []

        def capture(a, key):
            if key != "F5":
                return key
            dialogs.progress_dialog(a, "Copying", on_cancel=lambda x: got.append("cancel"))
            got.append(dialogs.form_dialog(a, "Exists", [
                {"id": "all", "kind": "check", "label": "All", "value": False}]))
            return None

        app.key_capture = capture
        frames = Harness(app, size=SIZE).run([["F5"], [" "], ["ENTER"]])
        self.assertEqual(got, [{"all": True, "button": "ok"}])
        self.assertIn("Copying", frames[-1].text())


def _outside_is_untouched(test, size, box, app):
    """Nothing but the box differs between the frame with and without it."""
    with_box = Harness(app, size=size).frame()
    x, y, w, h = box._rect(app.screen)
    box.hide()
    without = Harness(app, size=size).frame()
    box.show()
    test.assertTrue(x >= 0 and y >= 0 and x + w <= size[0] and y + h <= size[1])
    for row in range(size[1]):
        for col in range(size[0]):
            if not (x <= col < x + w and y <= row < y + h):
                test.assertEqual(with_box.cell(col, row)[0], without.cell(col, row)[0],
                                 (col, row))
    for row in range(y + 1, y + h - 1):
        test.assertEqual(with_box.cell(x, row)[0] + with_box.cell(x + w - 1, row)[0],
                         "\u2502\u2502", row)
    return with_box, (x, y, w, h)


class TestShape(unittest.TestCase):
    def box(self, size, chrome=None):
        app = App(cols=size[0], rows=size[1])
        Harness(app, size=size).run([])
        box = dialogs.progress_dialog(app, "Copying", on_cancel=lambda a: None,
                                      on_pause=lambda a, p: None,
                                      on_background=lambda a: None)
        box.update("a.bin", 1, 4, file_done=1, file_total=2)
        return app, box

    def test_narrow_and_low_screens(self):
        for size in ((40, 10), (30, 8), (24, 6)):
            app, box = self.box(size)
            frame, (x, y, w, h) = _outside_is_untouched(self, size, box, app)
            text = frame.text()
            self.assertIn("25%", text, size)
            buttons = frame.row(y + h - 2)
            self.assertNotIn("\u2588", buttons, size)
            row = box._button_row(x, w)
            self.assertEqual(len(row), 3)
            self.assertTrue(all(x < a <= b <= x + w - 1 for a, b, _i, _t in row), (size, row))
            self.assertTrue(all(t for *_r, t in row), size)

    def test_values_that_are_not_numbers_are_not_shown(self):
        nan, inf = float("nan"), float("inf")
        app, box = self.box(SIZE)
        for speed, eta in ((nan, inf), (inf, nan), (-1, -5), (None, None)):
            box.update("a", nan, inf, speed=speed, eta=eta, file_done=inf, file_total=nan)
            text = Harness(app, size=SIZE).frame().text()
            for bad in ("/s", "ETA", "%", "nan", "inf"):
                self.assertNotIn(bad, text.replace("Background", ""), (speed, eta))

    def test_total_none_and_zero(self):
        app, box = self.box(SIZE)
        for total in (None, 0):
            box.update("a", 5, total, file_done=None, file_total=total)
            text = Harness(app, size=SIZE).frame().text()
            self.assertNotIn("%", text)
            self.assertIn("\u2591", text)


class TestThreads(unittest.TestCase):
    def test_update_and_close_from_another_thread(self):
        app = App(cols=SIZE[0], rows=SIZE[1])
        seen = []

        def from_thread(fn, *args):
            t = threading.Thread(target=fn, args=args)
            t.start()
            t.join(5)

        def step():
            seen.append((box[0].text, box[0].shown, box[0].closed))
            if len(seen) == 1:
                from_thread(box[0].update, "from a worker", 1, 2)
                seen.append((box[0].text, box[0].shown, box[0].closed))
                app.call_later(0, step)
            elif len(seen) == 3:
                from_thread(box[0].close)
                seen.append((box[0].text, box[0].shown, box[0].closed))
                app.call_later(0, step)

        box = []

        def capture(a, key):
            box.append(dialogs.progress_dialog(a, "Copying", on_cancel=lambda x: None))
            a.call_later(0, step)
            return None

        app.key_capture = capture
        Harness(app, size=SIZE).run([["F5"], [], [], []])
        self.assertEqual(seen, [("", True, False), ("", True, False),
                                ("from a worker", True, False),
                                ("from a worker", True, False),
                                ("from a worker", False, True)])


class TestPage(unittest.TestCase):
    """The box against what the rest of the app does."""

    def app(self):
        app = App(cols=SIZE[0], rows=SIZE[1])
        ran = []
        app.menubar = [("&File", [{"label": "&Go", "action": lambda a: ran.append("go")}])]
        Harness(app, size=SIZE).run([])
        return app, ran

    def open(self, app, log=None):
        return dialogs.progress_dialog(
            app, "Copying", on_cancel=lambda a: log is not None and log.append("cancel"),
            on_pause=lambda a, p: log is not None and log.append("pause"))

    def test_the_menu_bar_is_dead_while_the_box_is_up(self):
        app, ran = self.app()
        kept = []

        def mine(a, ev):
            kept.append(ev[0])
            return ev

        def before(a, scr):
            pass

        app.mouse_capture, app.before_draw = mine, before
        x = Harness(app, size=SIZE).frame().find("File")[0]
        pick = [_click(x, 0), ["ENTER"]]
        Harness(app, size=SIZE).run(pick)
        self.assertEqual(ran, ["go"])           # without a box the click works
        log = []
        box = self.open(app, log)
        Harness(app, size=SIZE).run([_click(x, 0), ["x"]])
        self.assertEqual(ran, ["go"])
        self.assertIsNone(app.overlay)
        self.assertIn("MOUSE_DOWN", kept)       # the earlier capture still sees it
        px, py = Harness(app, size=SIZE).frame().find("Pause")
        Harness(app, size=SIZE).run([_click(px, py)])
        self.assertEqual(log, ["pause"])
        box.close()
        self.assertIs(app.mouse_capture, mine)
        self.assertIs(app.before_draw, before)

    def test_two_boxes_closed_in_either_order_restore_the_hooks(self):
        for order in ((0, 1), (1, 0)):
            app, _ran = self.app()
            boxes = [self.open(app), self.open(app)]
            for i in order:
                boxes[i].close()
            self.assertIsNone(app.mouse_capture, order)
            self.assertIsNone(app.before_draw, order)

    def test_a_modal_on_top_gets_its_mouse(self):
        app, _ran = self.app()
        app.capture_modals = True
        got = []

        def capture(a, key):
            if key != "F5":
                return key
            self.open(a)
            got.append(dialogs.form_dialog(a, "Exists", [
                {"id": "all", "kind": "check", "label": "Everything", "value": False}]))
            return None

        app.key_capture = capture
        probe = Harness(app, size=SIZE).run([["F5"]])
        x, y = next(f.find("Everything") for f in probe if f.find("Everything"))
        for b in list(app._blockers):
            b.close()
        got.clear()
        Harness(app, size=SIZE).run([["F5"], _click(x, y), ["ENTER"]])
        self.assertEqual(got, [{"all": True, "button": "ok"}])

    def test_it_comes_back_when_the_widget_list_is_replaced(self):
        app, _ran = self.app()
        box = self.open(app)
        app.widgets, app.focus_list = [], []
        text = Harness(app, size=SIZE).frame().text()
        self.assertIn("Copying", text)
        self.assertEqual(app.widgets, [box])
        app.widgets = []
        box.update("again", 1, 2)
        self.assertEqual(app.widgets, [box])

    def test_it_stays_above_a_widget_added_later(self):
        app, _ran = self.app()
        log = []
        box = self.open(app, log)
        clicked = []

        class Late(Widget):
            def draw(self, scr, t, a, focused):
                scr.fill(self.x, self.y, self.w, self.h, "#", "text", "winBg")

            def on_click(self, a, lx, ly, btn=0):
                clicked.append(1)

        late = app.add(Late(0, 1, SIZE[0], SIZE[1] - 3))
        frame = Harness(app, size=SIZE).frame()
        self.assertIs(app.widgets[-1], box)
        px, py = frame.find("Pause")
        Harness(app, size=SIZE).run([_click(px, py)])
        self.assertEqual((log, clicked), (["pause"], []))
        box.close()
        self.assertEqual(app.widgets, [late])


if __name__ == "__main__":
    unittest.main()

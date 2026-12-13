"""
Hook points (2.9.0): ``App.key_capture`` / ``App.mouse_capture``,
``Widget.key_capture``, ``App.before_draw`` / ``App.after_draw`` and
``Widget.after_draw``.

Same headless strategy as the rest of the suite: stub termios/tty before any
console_ui import, build a real ``App``, feed ``_dispatch`` directly and
compose frames with ``_compose``; never ``run()``.

The draw-cache tests compare a cached app with an uncached twin, the same
contract ``test_conui_widget_cache.py`` pins: identical buffers and identical
wire bytes on every frame.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.forms import FieldRow  # noqa: E402
from console_ui.widgets import (Button, Checkbox, Label, Panel,  # noqa: E402
                                TextInput, Widget)
from console_ui.widgets_layout import Collapsible  # noqa: E402

COLS, ROWS = 60, 16


def _app(cache=True):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.widget_cache = cache
    return app


def _frame(app):
    scr = app.screen
    app._compose(scr)
    out = scr.render(app.palette)
    return (list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at), out)


def _cell(app, x, y):
    return app.screen.ch[y * app.screen.cols + x]


def _row(app, y, x0, x1):
    cols = app.screen.cols
    return "".join(c or " " for c in app.screen.ch[y * cols + x0:y * cols + x1])


class TestAppKeyCapture(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.ti = self.app.add(TextInput(2, 2, w=10))

    def test_swallows_a_key(self):
        self.app.key_capture = lambda app, key: None if key == "x" else key
        self.app._dispatch("x")
        self.app._dispatch("y")
        self.assertEqual(self.ti.value, "y")

    def test_remaps_a_key(self):
        self.app.key_capture = lambda app, key: "b" if key == "a" else key
        self.app._dispatch("a")
        self.assertEqual(self.ti.value, "b")

    def test_receives_the_app(self):
        seen = []
        self.app.key_capture = lambda app, key: seen.append(app) or key
        self.app._dispatch("a")
        self.assertEqual(seen, [self.app])

    def test_sees_the_quit_key(self):
        self.app._running = True
        self.app.key_capture = lambda app, key: None if key == "CTRL_Q" else key
        self.app._dispatch("CTRL_Q")
        self.assertTrue(self.app._running)

    def test_eof_bypasses_capture(self):
        seen = []
        self.app._running = True
        self.app.key_capture = lambda app, key: seen.append(key)   # swallow all
        self.app._dispatch("EOF")
        self.assertFalse(self.app._running)
        self.assertEqual(seen, [])

    def test_focus_reports_bypass_capture(self):
        seen = []
        self.app.key_capture = lambda app, key: seen.append(key)   # swallow all
        self.app._dispatch("FOCUS_OUT")
        self.assertFalse(self.app.has_focus)
        self.assertEqual(seen, [])

    def test_is_not_offered_mouse_resize_or_paste(self):
        seen = []
        self.app.key_capture = lambda app, key: seen.append(key)   # swallow all
        self.app._dispatch(("MOUSE_DOWN", 3, 2, 0))
        self.app._dispatch(("RESIZE", 50, 14))
        self.app._dispatch(("PASTE", "hi"))
        self.assertEqual(seen, [])
        self.assertEqual((self.app.cols, self.app.rows), (50, 14))
        self.assertEqual(self.ti.value, "hi")


class TestAppMouseCapture(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.cb = self.app.add(Checkbox(2, 2, "Wrap"))
        self.other = self.app.add(Checkbox(2, 4, "Other"))

    def test_swallows_a_click(self):
        self.app.mouse_capture = lambda app, ev: None
        self.app._dispatch(("MOUSE_DOWN", 3, 2, 0))
        self.assertFalse(self.cb.checked)

    def test_rewrites_a_click(self):
        self.app.mouse_capture = lambda app, ev: (ev[0], ev[1], 4) + tuple(ev[3:])
        self.app._dispatch(("MOUSE_DOWN", 3, 2, 0))
        self.assertFalse(self.cb.checked)
        self.assertTrue(self.other.checked)

    def test_is_not_offered_keys_resize_or_paste(self):
        seen = []
        ti = self.app.add(TextInput(2, 6, w=10))
        self.app._focus_widget(ti)
        self.app.mouse_capture = lambda app, ev: seen.append(ev)   # swallow all
        self.app._dispatch("a")
        self.app._dispatch(("RESIZE", 50, 14))
        self.app._dispatch(("PASTE", "hi"))
        self.assertEqual(seen, [])
        self.assertEqual((self.app.cols, self.app.rows), (50, 14))
        self.assertEqual(ti.value, "ahi")


class TestWidgetKeyCapture(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_consumes_before_on_key(self):
        ti = self.app.add(TextInput(2, 2, w=10))
        ti.key_capture = lambda w, key, app: None if key == "x" else key
        self.app._dispatch("x")
        self.app._dispatch("y")
        self.assertEqual(ti.value, "y")

    def test_remaps_a_key(self):
        ti = self.app.add(TextInput(2, 2, w=10))
        ti.key_capture = lambda w, key, app: key.upper()
        self.app._dispatch("a")
        self.assertEqual(ti.value, "A")

    def test_receives_widget_key_and_app(self):
        seen = []
        ti = self.app.add(TextInput(2, 2, w=10))
        ti.key_capture = lambda w, key, app: seen.append((w, key, app)) or key
        self.app._dispatch("a")
        self.assertEqual(seen, [(ti, "a", self.app)])

    def test_only_the_focused_widget_is_asked(self):
        seen = []
        first = self.app.add(TextInput(2, 2, w=10))
        second = self.app.add(TextInput(2, 4, w=10))
        second.key_capture = lambda w, key, app: seen.append(key)
        self.app._dispatch("a")
        self.assertEqual(first.value, "a")
        self.assertEqual(seen, [])

    def test_a_consumed_arrow_does_not_move_focus(self):
        first = self.app.add(Button(2, 2, "One"))
        self.app.add(Button(2, 4, "Two"))
        first.key_capture = lambda w, key, app: None
        self.app._dispatch("DOWN")
        self.assertIs(self.app.focused(), first)

    def test_synthetic_enter_bypasses_capture(self):
        fired = []
        self.app.add(Button(2, 2, "One"))
        save = self.app.add(Button(2, 4, "&Save",
                                   on_activate=lambda a: fired.append(1)))
        save.key_capture = lambda w, key, app: None
        self.app._dispatch("ALT_s")
        self.assertEqual(fired, [1])

    def test_app_capture_runs_first(self):
        order = []
        ti = self.app.add(TextInput(2, 2, w=10))
        self.app.key_capture = lambda app, key: order.append("app") or key
        ti.key_capture = lambda w, key, app: order.append("widget") or key
        self.app._dispatch("a")
        self.assertEqual(order, ["app", "widget"])


class TestAppDrawHooks(unittest.TestCase):
    def test_before_draw_paints_under_widgets(self):
        app = _app()
        app.add(Label(5, 5, "AB"))
        app.before_draw = lambda a, scr: scr.text(4, 5, "xxxx", "text", "desktopBg")
        _frame(app)
        self.assertEqual(_row(app, 5, 4, 8), "xABx")

    def test_before_draw_receives_app_and_screen(self):
        app = _app()
        seen = []
        app.before_draw = lambda a, scr: seen.append((a, scr))
        _frame(app)
        self.assertEqual(seen, [(app, app.screen)])

    def test_after_draw_paints_over_the_overlay(self):
        app = _app()
        app.overlay = lambda scr: scr.text(0, 5, "OVER", "text", "winBg")
        app.after_draw = lambda a, scr: scr.put(0, 5, "#", "text", "winBg")
        _frame(app)
        self.assertEqual(_row(app, 5, 0, 4), "#VER")

    def test_after_draw_receives_app_and_screen(self):
        app = _app()
        seen = []
        app.after_draw = lambda a, scr: seen.append((a, scr))
        _frame(app)
        self.assertEqual(seen, [(app, app.screen)])

    def test_noop_hooks_change_nothing(self):
        plain, hooked = _app(), _app()
        for app in (plain, hooked):
            app.add(Panel(2, 2, 30, 8, "Box"))
            app.add(Label(4, 4, "caption"))
            app.add(Button(4, 6, "&Save"))
        hooked.before_draw = lambda a, scr: None
        hooked.after_draw = lambda a, scr: None
        hooked.key_capture = lambda a, key: key
        hooked.mouse_capture = lambda a, ev: ev
        for step in ("first", "second"):
            self.assertEqual(_frame(plain), _frame(hooked), step)
        for app in (plain, hooked):
            app._dispatch("TAB")
            app._dispatch(("MOUSE_DOWN", 5, 6, 0))
        self.assertEqual(_frame(plain), _frame(hooked), "after input")


class _Sparse(Widget):
    """A cached widget that paints one cell of a three-cell rect, so the
    other two show whatever lies underneath."""

    kind = "sparse-test"
    cache_draw = True

    def __init__(self, x, y):
        super().__init__(x, y, 3, 1, focusable=False)

    def draw(self, scr, t, app, focused):
        scr.put(self.x + 1, self.y, "S", "text", "winBg")


class TestDrawHooksAndTheWidgetCache(unittest.TestCase):
    def _same(self, a, b, step):
        fa, fb = _frame(a), _frame(b)
        self.assertEqual(fa[4], fb[4], "wire bytes differ at %s" % (step,))
        for k, name in enumerate(("ch", "fg", "bg", "at")):
            self.assertEqual(fa[k], fb[k], "%s differs at %s" % (name, step))

    def test_before_draw_under_a_cached_widget_stays_identical(self):
        state = {"n": 0}

        def under(app, scr):
            scr.fill(0, 3, scr.cols, 3, chr(65 + state["n"] % 26), "text", "desktopBg")

        cached, plain = _app(True), _app(False)
        ws = []
        for app in (cached, plain):
            ws.append([app.add(_Sparse(10, 4)), app.add(Label(20, 4, "label"))])
        self._same(cached, plain, "no hook 0")
        self._same(cached, plain, "no hook 1")
        cached.before_draw = plain.before_draw = under
        for n in range(4):
            state["n"] = n
            self._same(cached, plain, "hook %d" % n)
        # a widget moves while the hook is set, then the hook goes away
        for pair in ws:
            pair[0].x = 30
        state["n"] = 9
        self._same(cached, plain, "hook, moved")
        cached.before_draw = plain.before_draw = None
        self._same(cached, plain, "hook cleared 0")
        self._same(cached, plain, "hook cleared 1")

    def test_widget_after_draw_on_a_cached_widget_stays_identical(self):
        state = {"n": 0}

        def mark(w, scr, app, focused):
            scr.put(w.x, w.y, chr(65 + state["n"] % 26), "text", "winBg")

        cached, plain = _app(True), _app(False)
        for app in (cached, plain):
            lab = app.add(Label(10, 4, "label"))     # Label is cache_draw
            lab.after_draw = mark
        for n in range(4):
            state["n"] = n
            self._same(cached, plain, "frame %d" % n)
        self.assertEqual(_cell(cached, 10, 4), "D")

    def test_widget_after_draw_painting_outside_its_rect_stays_identical(self):
        state = {"n": 0}

        def spill(w, scr, app, focused):
            # paints a row far from the hooked widget, under a later one
            scr.fill(28, 8, 8, 1, chr(65 + state["n"] % 26), "text", "desktopBg")

        cached, plain = _app(True), _app(False)
        for app in (cached, plain):
            hooked = app.add(Label(4, 4, "hooked"))
            hooked.after_draw = spill
            app.add(_Sparse(30, 8))               # cached, drawn after it
        for n in range(4):
            state["n"] = n
            self._same(cached, plain, "frame %d" % n)
        self.assertEqual(_row(cached, 8, 30, 33), "DSD")


class TestWidgetAfterDraw(unittest.TestCase):
    @staticmethod
    def _hash(w, scr, app, focused):
        scr.put(w.x, w.y, "#", "text", "winBg")

    def test_runs_after_the_widget_drew(self):
        app = _app()
        lab = app.add(Label(5, 5, "AB"))
        lab.after_draw = self._hash
        _frame(app)
        self.assertEqual(_row(app, 5, 5, 7), "#B")

    def test_receives_widget_screen_app_and_focus(self):
        app = _app()
        seen = []
        first = app.add(Button(2, 2, "One"))
        second = app.add(Button(2, 4, "Two"))
        for w in (first, second):
            w.after_draw = lambda w, scr, a, focused: seen.append((w, scr, a, focused))
        _frame(app)
        self.assertEqual(seen, [(first, app.screen, app, True),
                                (second, app.screen, app, False)])

    def test_runs_with_the_cache_switched_off(self):
        app = _app(cache=False)
        lab = app.add(Label(5, 5, "AB"))
        lab.after_draw = self._hash
        _frame(app)
        self.assertEqual(_cell(app, 5, 5), "#")

    def test_runs_for_a_container_child(self):
        app = _app()
        lab = Label(6, 6, "AB")
        lab.after_draw = self._hash
        app.add(Collapsible(4, 5, 30, "Section", children=[lab], open=True))
        _frame(app)
        self.assertEqual(_row(app, 6, 6, 8), "#B")

    def test_runs_for_a_fieldrow_control(self):
        app = _app()
        row = app.add(FieldRow(2, 5, "name", "Name", {"kind": "text"}, "v",
                               label_w=10, control_w=12))
        row.control.after_draw = self._hash
        _frame(app)
        self.assertEqual(_cell(app, row.control.x, row.control.y), "#")


if __name__ == "__main__":
    unittest.main()

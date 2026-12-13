"""Wizard / Stepper: validation, Back, data, Finish, Cancel,
Stepper drawing, mouse on the buttons and the focus ring inside the wizard."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import REGISTRY, Checkbox, Label, TextInput, Widget  # noqa: E402
from console_ui.widgets_wizard import Stepper, Wizard  # noqa: E402


def row(scr, y):
    return "".join(scr.ch[y * scr.cols + x] for x in range(scr.cols))


def type_text(app, s):
    for ch in s:
        app._dispatch(ch)


def named(w, n):
    w.name = n
    return w


class Panel(Widget):
    """A step widget with two named inputs and a custom collect()."""
    kind = "wzpanel"

    def __init__(self):
        super().__init__(0, 0, 20, 3)
        self.a = named(TextInput(0, 0, w=14), "a")
        self.b = named(TextInput(0, 0, w=14), "b")

    def children(self):
        self.a.x, self.a.y = self.x, self.y
        self.b.x, self.b.y = self.x, self.y + 1
        return (self.a, self.b)

    def draw(self, scr, t, app, focused):
        from console_ui.widgets import paint
        for c in self.children():
            paint(c, scr, t, app, app.focused() is c)


class Fixture(unittest.TestCase):
    def make(self, validate=None, **kw):
        self.finished, self.cancelled = [], []
        app = App(cols=60, rows=20)
        app.intro = None
        self.name = named(TextInput(0, 0, w=20), "name")
        self.agree = named(Checkbox(0, 0, "Agree"), "agree")
        steps = [("Name", self.name, validate),
                 ("Terms", lambda wiz: self.agree),
                 ("Done", Label(0, 0, "all set"))]
        wiz = Wizard(2, 1, 50, 14, steps, title="Setup",
                     on_finish=lambda d, a: self.finished.append(d),
                     on_cancel=lambda a: self.cancelled.append(1), **kw)
        app.add(wiz)
        self.app, self.wiz = app, wiz
        return app, wiz


class StepperTests(unittest.TestCase):
    def draw(self, st, cols=40):
        scr = Screen(cols, 3)
        st.draw(scr, None, None, False)
        return row(scr, 0)

    def test_golden(self):
        st = Stepper(0, 0, 40, ["Account", "Profile", "Done"], current=1)
        self.assertEqual(self.draw(st), " ✓ Account › 2 Profile › 3 Done ".ljust(40))

    def test_compact_when_narrow(self):
        st = Stepper(0, 0, 22, ["Account", "Profile", "Done"], current=1)
        self.assertEqual(self.draw(st, 22).rstrip(), " ✓ › 2 Profile › 3")

    def test_click_only_done_steps(self):
        got = []
        st = Stepper(0, 0, 40, ["Account", "Profile", "Done"], current=1,
                     clickable=True, on_select=lambda i, app: got.append(i))
        st.on_click(None, 30, 0)                 # a todo step
        self.assertEqual(got, [])
        st.on_click(None, 3, 0)                  # the done step
        self.assertEqual((got, st.current), ([0], 0))

    def test_not_clickable(self):
        got = []
        st = Stepper(0, 0, 40, ["A", "B"], current=1, on_select=lambda i, a: got.append(i))
        st.on_click(None, 1, 0)
        self.assertEqual(got, [])

    def test_registered(self):
        self.assertIs(REGISTRY["stepper"], Stepper)
        self.assertIs(REGISTRY["wizard"], Wizard)


class WizardTests(Fixture):
    def test_validate_refuses_and_shows_error(self):
        app, wiz = self.make(lambda w: None if w.data.get("name") else "Name required")
        self.assertFalse(wiz.next(app))
        self.assertEqual((wiz.index, wiz.error), (0, "Name required"))
        frame = Harness(app, size=(60, 20)).frame()
        self.assertIn("Name required", frame.dump())
        self.name.value = "ann"
        self.assertTrue(wiz.next(app))
        self.assertEqual((wiz.index, wiz.error), (1, ""))

    def test_back_keeps_values(self):
        app, wiz = self.make()
        self.name.value = "ann"
        wiz.next(app)
        self.agree.checked = True
        wiz.back(app)
        self.assertEqual((wiz.index, self.name.value), (0, "ann"))
        wiz.next(app)
        self.assertTrue(self.agree.checked)
        self.assertEqual(wiz.data, {"name": "ann", "agree": True})
        self.assertFalse(wiz.back(app) and wiz.back(app))   # first step: refused

    def test_finish_passes_data(self):
        app, wiz = self.make()
        self.name.value = "bob"
        wiz.next(app)
        self.agree.checked = True
        wiz.next(app)
        self.assertEqual(wiz.index, 2)
        self.assertTrue(wiz.finish_btn.hidden is False and wiz.next_btn.hidden)
        wiz.next(app)
        self.assertEqual(self.finished, [{"name": "bob", "agree": True}])
        self.assertTrue(wiz.finished)

    def test_collect_method_and_callable_step(self):
        class C(Label):
            def collect(self):
                return {"x": 1, "y": 2}
        built = []

        def build(w):
            built.append(dict(w.data))
            return C(0, 0, "c")
        app = App(cols=40, rows=14)
        app.intro = None
        wiz = Wizard(0, 0, 40, 12, [("One", C(0, 0, "c")), ("Two", build)])
        app.add(wiz)
        wiz.next(app)
        self.assertEqual(built, [{"x": 1, "y": 2}])      # built lazily, sees data
        wiz.collect()
        self.assertEqual(wiz.data, {"x": 1, "y": 2})

    def test_nested_named_fields(self):
        app = App(cols=40, rows=14)
        app.intro = None
        panel = Panel()
        wiz = Wizard(0, 0, 40, 12, [("P", panel)])
        app.add(wiz)
        panel.a.value, panel.b.value = "1", "2"
        wiz.collect()
        self.assertEqual(wiz.data, {"a": "1", "b": "2"})

    def test_cancel(self):
        app, wiz = self.make()
        wiz.cancel(app)
        self.assertEqual(self.cancelled, [1])
        self.assertTrue(wiz.cancelled)
        self.assertEqual(self.finished, [])

    def test_step_widget_is_placed_in_body(self):
        app, wiz = self.make()
        bx, by, bw, bh = wiz.body_rect()
        self.assertEqual((self.name.x, self.name.y), (bx, by))
        wiz.next(app)
        self.assertEqual((self.agree.x, self.agree.y), (bx, by))

    def test_spec_roundtrip_keeps_widget_steps(self):
        wiz = Wizard(0, 0, 40, 12, [("A", Label(0, 0, "hello")), ("B", None)], title="T")
        d = wiz.to_spec()
        w2 = Widget.from_spec(d)
        self.assertEqual([s[0] for s in w2.steps], ["A", "B"])
        self.assertEqual(w2.title, "T")


class KeyAndFocusTests(Fixture):
    def test_nav_keys_from_a_focused_child(self):
        app, wiz = self.make()
        self.assertIs(app.focused(), self.name)
        type_text(app, "zed")
        self.assertEqual(self.name.value, "zed")
        app._dispatch("CTRL_PGDN")
        self.assertEqual(wiz.index, 1)
        self.assertIs(app.focused(), self.agree)          # first control of the step
        app._dispatch("ALT_b")
        self.assertEqual(wiz.index, 0)
        self.assertIs(app.focused(), self.name)
        app._dispatch("ALT_n")
        app._dispatch("CTRL_PGUP")
        self.assertEqual(wiz.index, 0)

    def test_nav_key_runs_validate(self):
        app, wiz = self.make(lambda w: "no")
        app._dispatch("CTRL_PGDN")
        self.assertEqual((wiz.index, wiz.error), (0, "no"))

    def test_ring_is_step_then_buttons(self):
        app, wiz = self.make()
        ring = app._focus_ring()
        self.assertIn(self.name, ring)
        self.assertIn(wiz.next_btn, ring)
        self.assertNotIn(wiz.finish_btn, ring)             # hidden until the last step
        self.assertNotIn(wiz.back_btn, ring)               # disabled on step one
        self.assertNotIn(wiz, ring)                        # not a stop itself
        app._dispatch("TAB")
        self.assertIs(app.focused(), wiz.cancel_btn)
        app._dispatch("TAB")
        self.assertIs(app.focused(), wiz.next_btn)
        app._dispatch("ENTER")                             # activates Next
        self.assertEqual(wiz.index, 1)
        ring = app._focus_ring()
        self.assertIn(wiz.back_btn, ring)
        self.assertNotIn(self.name, ring)                  # old step is out of the ring

    def test_mouse_on_buttons(self):
        app, wiz = self.make()
        nb = wiz.next_btn
        app._dispatch(("MOUSE_DOWN", nb.x + 3, nb.y, 0))
        self.assertEqual(wiz.index, 1)
        app._dispatch(("MOUSE_UP", nb.x + 3, nb.y, 0))
        bb = wiz.back_btn
        app._dispatch(("MOUSE_DOWN", bb.x + 3, bb.y, 0))
        self.assertEqual(wiz.index, 0)
        app._dispatch(("MOUSE_UP", bb.x + 3, bb.y, 0))
        cb = wiz.cancel_btn
        app._dispatch(("MOUSE_DOWN", cb.x + 3, cb.y, 0))
        self.assertEqual(self.cancelled, [1])

    def test_mouse_on_stepper_goes_back_only(self):
        app, wiz = self.make()
        wiz.next(app)
        wiz.next(app)
        self.assertEqual(wiz.index, 2)
        x0, x1, _i, _l, _s = wiz.stepper.spans()[0]
        app._dispatch(("MOUSE_DOWN", x0 + 2, wiz.stepper.y, 0))
        self.assertEqual((wiz.index, wiz.stepper.current), (0, 0))

    def test_frame_draws(self):
        app, wiz = self.make()
        txt = Harness(app, size=(60, 20)).frame().dump()
        for s in ("Setup", "Name", "Terms", "Cancel", "Next"):
            self.assertIn(s, txt)


if __name__ == "__main__":
    unittest.main()

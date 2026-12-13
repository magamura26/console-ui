"""The live inspector (console_ui.devtools)."""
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

from console_ui import devtools  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Button, Checkbox, ListBox  # noqa: E402
from console_ui.widgets_layout import Tabs  # noqa: E402

COLS, ROWS = 120, 30


_APPS = []


class Base(unittest.TestCase):
    """Closes every inspector a test opened: a ``"*"`` listener left in
    ``events._live`` would change what other test files see."""

    def tearDown(self):
        while _APPS:
            a = _APPS.pop()
            a._dev_user = False
            if a._dev is not None:
                a._dev.open = False
                devtools.sync(a)


def _app(cols=COLS, rows=ROWS):
    a = App(cols=cols, rows=rows, transport=PipeTransport(cols=cols, rows=rows))
    a.intro = None
    a._running = True
    _APPS.append(a)
    for w, name in ((ListBox(2, 3, ["a", "b", "c"], w=20, h=6), "lst"),
                    (Checkbox(2, 11, "Flag"), "flag"),
                    (Button(30, 3, "&Go"), "go")):
        w.name = name
        a.add(w)
    return a


def _text(app):
    app.repaint()
    s = app.screen
    return "\n".join("".join(s.ch[y * s.cols:(y + 1) * s.cols]) for y in range(s.rows))


class OpenClose(Base):
    def test_ctrl_f12_opens_and_closes(self):
        a = _app()
        self.assertIsNone(a._dev)
        a._dispatch("CTRL_F12")
        self.assertTrue(a._dev.open)
        self.assertIn("Inspector", _text(a))
        a._dispatch("CTRL_F12")
        self.assertFalse(a._dev.open)
        self.assertNotIn("Inspector", _text(a))

    def test_escape_closes(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("ESCAPE")
        self.assertFalse(a._dev.open)

    def test_panel_never_in_widgets(self):
        a = _app()
        n = len(a.widgets)
        a._dispatch("CTRL_F12")
        _text(a)
        self.assertEqual(len(a.widgets), n)
        self.assertFalse(any(w is a._dev.tt for w in a.widgets))
        a._dispatch("CTRL_F12")
        self.assertEqual(len(a.widgets), n)

    def test_f12_still_toggles_fps_and_uncapped(self):
        a = _app()
        a._dispatch("F12")
        self.assertTrue(a.show_fps)
        a._dispatch("SHIFT_F12")
        self.assertTrue(a.uncapped)
        a._dispatch("CTRL_F12")           # open: F12 still reaches the app
        a._dispatch("F12")
        self.assertFalse(a.show_fps)

    def test_keys_do_not_reach_the_app_while_open(self):
        a = _app()
        lst = a.widgets[0]
        a.focus_idx = 0
        a._dispatch("CTRL_F12")
        a._dispatch("DOWN")
        self.assertEqual(lst.sel, 0)
        a._dispatch("CTRL_F12")
        a._dispatch("DOWN")
        self.assertEqual(lst.sel, 1)

    def test_rebindable(self):
        a = _app()
        a.keymap.bind("devtools.inspector", "F9")
        a._dispatch("CTRL_F12")
        self.assertIsNone(a._dev)
        a._dispatch("F9")
        self.assertTrue(a._dev.open)

    def test_narrow_screen_is_modal_style(self):
        a = _app(80, 24)
        a._dispatch("CTRL_F12")
        _text(a)
        self.assertEqual(a._dev.rect, (0, 0, 80, 24))
        b = _app()
        b._dispatch("CTRL_F12")
        _text(b)
        self.assertEqual(b._dev.rect, (COLS - devtools.WIDTH, 0, devtools.WIDTH, ROWS))


class Tree(Base):
    def test_tree_lists_widgets_with_rect(self):
        a = _app()
        a._dispatch("CTRL_F12")
        txt = _text(a)
        self.assertIn("listbox lst", txt)
        self.assertIn("2,3 20x6", txt)

    def test_pick_selects_widget_and_shows_rect(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("p")
        self.assertTrue(a._dev.pick)
        a._dispatch(("MOUSE_MOVE", 32, 3))
        self.assertIs(a._dev.hover, a.widgets[2])
        a._dispatch(("MOUSE_DOWN", 32, 3, 0))
        self.assertFalse(a._dev.pick)
        self.assertIs(a._dev.target, a.widgets[2])
        txt = _text(a)
        self.assertIn("Rect: 30,3", txt)
        self.assertIn("button go", txt)

    def test_pick_does_not_click_the_app(self):
        a = _app()
        hits = []
        a.widgets[2].on_activate = lambda app: hits.append(1)
        a._dispatch("CTRL_F12")
        a._dispatch("p")
        a._dispatch(("MOUSE_DOWN", 32, 3, 0))
        a._dispatch(("MOUSE_UP", 32, 3, 0))
        self.assertEqual(hits, [])

    def test_pick_finds_nested_widget(self):
        a = _app()
        inner = Checkbox(4, 16, "In tab")
        a.add(Tabs(2, 14, 40, 8, [("One", [inner])]))
        a._dispatch("CTRL_F12")
        _text(a)
        d = a._dev
        d.pick = True
        hit = d.deep_hit(inner.x, inner.y)
        self.assertIs(hit, inner)
        d.select(inner)
        self.assertIs(d.target, inner)


class Tabs_(Base):
    def test_tab_switch(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("2")
        self.assertIn("Focus path", _text(a))
        a._dispatch("3")
        a._dispatch("TAB")
        self.assertEqual(a._dev.tab, 3)

    def test_focus_tab_shows_attributes_and_props(self):
        a = _app()
        a.focus_idx = 0
        a._dispatch("CTRL_F12")
        a._dispatch("2")
        txt = _text(a)
        self.assertIn("lst", txt)
        self.assertIn("focusable", txt)
        self.assertIn("tooltip", txt)

    def test_styles_tab_lists_roles(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("p")
        a._dispatch(("MOUSE_DOWN", 32, 3, 0))
        a._dispatch("3")
        txt = _text(a)
        self.assertIn("button go", txt)
        self.assertIn("#", txt)


class Recording(Base):
    def test_key_and_changed_in_events(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("4")
        a.widgets[1].checked = True           # Checkbox.checked is watched
        a.focus_idx = 1
        a._dispatch("CTRL_F12")               # close, keep the ring
        # a key with the panel closed but recording
        a.devtools = True
        a._dispatch(" ")
        kinds = [(e[1], e[2]) for e in a._dev.ring]
        self.assertTrue(any(k == "key" and w == " " for k, w in kinds), kinds)
        self.assertTrue(any(k == "msg" and w.startswith("changed") for k, w in kinds), kinds)

    def test_events_tab_shows_entries(self):
        a = _app()
        a._dispatch("CTRL_F12")
        a._dispatch("4")
        a.widgets[1].checked = True
        txt = _text(a)
        self.assertIn("changed", txt)

    def test_handler_recorded(self):
        a = _app()
        a.devtools = True
        a._dispatch("CTRL_Q")
        ent = [e for e in a._dev.ring if e[1] == "key"][-1]
        self.assertEqual(ent[3], "app.quit")

    def test_closed_and_off_records_nothing(self):
        a = _app()
        a._dispatch("a")
        a.widgets[1].checked = True
        self.assertFalse(a._devon)
        self.assertIsNone(a._dev)

    def test_ring_is_500(self):
        a = _app()
        a.devtools = True
        for _ in range(700):
            a._dispatch("x")
        self.assertEqual(len(a._dev.ring), 500)

    def test_devtools_off_removes_listener(self):
        from console_ui import events
        a = _app()
        base = events._live.get("*", 0)
        a.devtools = True
        self.assertEqual(events._live.get("*", 0), base + 1)
        a.devtools = False
        self.assertEqual(events._live.get("*", 0), base)


class TimersActions(Base):
    def test_call_later_in_timers(self):
        a = _app()

        def my_timer_fn():
            pass
        h = a.call_later(30, my_timer_fn)
        a.call_every(60, lambda: None)
        a._dispatch("CTRL_F12")
        a._dispatch("5")
        txt = _text(a)
        self.assertIn("my_timer_fn", txt)
        self.assertIn("every 60.00s", txt)
        h.cancel()
        self.assertNotIn("my_timer_fn", _text(a))

    def test_animation_in_timers(self):
        a = _app()
        a.animate(a.widgets[2], "x", 40, duration=5)
        a._dispatch("CTRL_F12")
        a._dispatch("5")
        self.assertIn("button go.x", _text(a))

    def test_conflict_in_actions(self):
        a = _app()
        a.actions.add("my.one", lambda app, t: None, keys="F7")
        a.actions.add("my.two", lambda app, t: None, keys="F7")
        a._dispatch("CTRL_F12")
        a._dispatch("6")
        txt = _text(a)
        self.assertIn("my.one, my.two", txt)
        self.assertIn("devtools.inspector", txt)

    def test_enabled_state_for_focus(self):
        a = _app()
        a.actions.add("my.off", lambda app, t: None, keys="F8",
                      enabled=lambda t, app: False)
        a._dispatch("CTRL_F12")
        a._dispatch("6")
        d = a._dev
        d.scroll["actions"] = 0
        txt = _text(a)
        self.assertIn("- my.off", txt)


if __name__ == "__main__":
    unittest.main()

"""
Draw cache (per-widget invalidation).

``App._draw_widgets`` skips ``draw()`` for ``cache_draw`` widgets whose state
did not change and replays their last cells. The contract is byte identity:
a cached app and an uncached twin driven through the same random edits, moves,
focus changes and events must hold identical buffers and render identical
bytes on every frame.
"""
import os
import random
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
from console_ui.widgets import (Badge, Button, Checkbox, Label, Panel,  # noqa: E402
                                ProgressBar, Slider, Table, TextInput, Toggle, Widget)
from console_ui.widgets_layout import Rule  # noqa: E402
from console_ui.screen import Screen  # noqa: E402

COLS, ROWS = 90, 30


def _page(app):
    """Overlapping panels, labels over panels, cached and uncached widgets."""
    ws = [
        Panel(2, 3, 40, 10, "Left"),
        Label(4, 4, "caption over a panel"),
        Button(4, 6, "&Save"),
        Checkbox(4, 8, "&Wrap"),
        Toggle(4, 10),
        Panel(30, 6, 40, 12, "Overlaps"),
        ProgressBar(32, 8, 40, w=30),
        Slider(32, 10),
        Badge(32, 12, "NEW"),
        Rule(2, 20, 60, title="rule"),
        TextInput(4, 22, w=20),
        Table(46, 20, [{"title": "A", "w": 8}, {"title": "B", "w": 8}],
              [["a%d" % i, "b%d" % i] for i in range(8)], h=8),
    ]
    ws[-1].cache_draw = True            # a replace-or-invalidate table
    for w in ws:
        app.add(w)
    return ws


def _twin(cache):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.widget_cache = cache
    return app, _page(app)


def _frame(app):
    scr = app.screen
    app._compose(scr)
    out = scr.render(app.palette)
    return (list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at), out)


class TestDrawCache(unittest.TestCase):
    def _same(self, a, b, step):
        fa, fb = _frame(a), _frame(b)
        self.assertEqual(fa[4], fb[4], "wire bytes differ at step %s" % (step,))
        for k, name in enumerate(("ch", "fg", "bg", "at")):
            self.assertEqual(fa[k], fb[k], "%s differs at step %s" % (name, step))

    def test_random_edits_stay_byte_identical(self):
        for seed in range(int(os.environ.get("CONUI_CACHE_SEEDS", "6"))):
            rnd = random.Random(seed)
            a, wa = _twin(True)
            b, wb = _twin(False)
            self._same(a, b, "start")
            for step in range(150):
                i = rnd.randrange(len(wa))
                op = rnd.choice(("text", "move", "hide", "resize", "key", "tab",
                                 "click", "value", "noop", "noop", "noop", "table"))
                for app, ws in ((a, wa), (b, wb)):
                    rnd2 = random.Random(seed * 1000 + step)
                    w = ws[i]
                    if op == "text" and hasattr(w, "text_"):
                        w.text_ = "t%d" % rnd2.randrange(5)
                    elif op == "move":
                        w.x = max(0, w.x + rnd2.randrange(-3, 4))
                        w.y = max(1, w.y + rnd2.randrange(-2, 3))
                    elif op == "hide":
                        w.hidden = not w.hidden
                    elif op == "resize":
                        w.w = max(3, w.w + rnd2.randrange(-4, 5))
                    elif op == "key":
                        app._dispatch(rnd2.choice([" ", "DOWN", "UP", "ENTER", "x"]))
                    elif op == "tab":
                        app._dispatch("TAB")
                    elif op == "click":
                        app._dispatch(("MOUSE_DOWN", rnd2.randrange(COLS),
                                       rnd2.randrange(1, ROWS - 1), 0))
                    elif op == "value" and hasattr(w, "value") and isinstance(w.value, int):
                        w.value = rnd2.randrange(0, 100)
                    elif op == "table":
                        t = ws[-1]
                        t.rows[rnd2.randrange(8)][0] = "z%d" % rnd2.randrange(9)
                        t.invalidate()
                self._same(a, b, (seed, step, op, i))

    def test_unchanged_widgets_are_not_drawn(self):
        app, ws = _twin(True)
        counts = {}
        for w in ws:
            orig = w.draw

            def counted(scr, t, app_, focused, _w=w, _o=orig):
                counts[id(_w)] = counts.get(id(_w), 0) + 1
                return _o(scr, t, app_, focused)
            object.__setattr__(w, "draw", counted)
        _frame(app)
        first = dict(counts)
        _frame(app)
        _frame(app)
        for w in ws:
            if w.cache_draw and not (w.y <= 0 < w.y + w.h):
                self.assertEqual(counts[id(w)], first[id(w)], type(w).__name__)
            else:
                self.assertGreater(counts[id(w)], first[id(w)], type(w).__name__)

    def test_assignment_and_invalidate_redraw_one_widget(self):
        app, ws = _twin(True)
        label = ws[1]
        _frame(app)
        n = []
        orig = label.draw
        object.__setattr__(label, "draw", lambda *a: (n.append(1), orig(*a))[1])
        _frame(app)
        self.assertEqual(n, [])
        label.text_ = "changed"                       # rebinding is noticed
        _frame(app)
        self.assertEqual(len(n), 1)
        _frame(app)
        self.assertEqual(len(n), 1)
        label.invalidate()                            # the in-place escape hatch
        _frame(app)
        self.assertEqual(len(n), 2)

    def test_same_value_assignment_does_not_dirty(self):
        w = Label(1, 1, "x")
        object.__setattr__(w, "_inv", False)
        w.text_ = "x"
        w.x = 1
        self.assertFalse(w._inv)
        w.text_ = "y"
        self.assertTrue(w._inv)

    def test_overlapped_widget_redraws_when_the_widget_under_it_changes(self):
        app, ws = _twin(True)
        panel, label = ws[0], ws[1]                  # label sits on the panel
        _frame(app)
        panel.title = "Renamed"
        twin, tws = _twin(False)
        tws[0].title = "Renamed"
        _frame(twin)
        twin.screen._prev = None          # compare whole frames, not deltas
        fa, fb = _frame(app), _frame(twin)
        self.assertEqual(fa[:4], fb[:4])

    def test_off_switch_is_the_old_path(self):
        app, ws = _twin(False)
        n = []
        orig = ws[1].draw
        object.__setattr__(ws[1], "draw", lambda *a: (n.append(1), orig(*a))[1])
        _frame(app)
        _frame(app)
        self.assertEqual(len(n), 2)

    def test_base_widgets_default(self):
        self.assertFalse(Widget.cache_draw)
        for cls in (Label, Button, Checkbox, Toggle, Badge, Slider, ProgressBar, Panel, Rule):
            self.assertTrue(cls.cache_draw, cls.__name__)
        self.assertFalse(Table.cache_draw)
        self.assertFalse(TextInput.cache_draw)


if __name__ == "__main__":
    unittest.main()

"""
The idle tick: ``App.idle_repaint = "auto"`` composes a frame only when
something changed, the animation check keeps its widgets between ticks, a
caret flip redraws one top-level widget, and the size is polled less often
while a resize signal is installed.

Every new behaviour is compared with the old one, which its switch brings
back: ``idle_repaint = True``, ``anim_registry = False``,
``caret_narrow = False``, ``RESIZE_POLL = 0``.
"""
import os
import random
import sys
import threading
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App, i18n  # noqa: E402
from console_ui import app as app_mod  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Button, Label, ListBox, TextInput, Widget  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class ScriptT(Transport):
    """Never blocks: ``read_events`` returns the next scripted batch (or
    nothing). Counts ``size()`` calls and keeps what was written."""
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.batches = []
        self.out = []
        self.sizes = 0

    def write(self, s):
        if s:
            self.out.append(s)

    def flush(self):
        pass

    def read_events(self, first_timeout):
        return self.batches.pop(0) if self.batches else []

    def size(self, fallback=None):
        self.sizes += 1
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


def make(mode="auto", cols=60, rows=16, cls=App):
    """An app on a ScriptT with a Label, a ListBox and a Button, painted
    and settled; ``app.frames`` counts composed frames."""
    app = cls(cols=cols, rows=rows, transport=ScriptT(cols, rows))
    app.idle_repaint = mode
    app.intro, app.intro_fade = None, False
    app.fps = 0
    app.EOF_EMPTY_BATCHES = float("inf")
    app.label = Label(2, 2, "caption")
    app.listbox = ListBox(2, 4, ["one", "two", "three"], w=20, h=8)
    app.button = Button(30, 4, "Go")
    for w in (app.label, app.listbox, app.button):
        app.add(w)
    app.frames = 0
    compose = app._compose

    def counted(*a, **k):
        app.frames += 1
        return compose(*a, **k)

    app._compose = counted
    app._running = True
    app._poll_resize()
    app.invalidate()
    for _ in range(3):
        step(app)
    return app


def step(app, events=()):
    """One loop pass; returns how many frames it composed."""
    n = app.frames
    if events:
        app.transport.batches.append(list(events))
    app._pump()
    app._dispatch_pending()
    return app.frames - n


def text(app):
    scr = app.screen
    return "\n".join("".join(scr.ch[y * scr.cols:(y + 1) * scr.cols]) for y in range(scr.rows))


class _Base(unittest.TestCase):
    def setUp(self):
        self._lang = i18n.lang
        i18n.set("en")
        self.addCleanup(i18n.set, self._lang)
        self.clock = Clock()
        patcher = mock.patch.object(app_mod.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)


# --------------------------------------------------------------------------- #
class TheThreeSettings(_Base):
    def test_true_is_the_default_and_composes_every_idle_pass(self):
        self.assertIs(App.idle_repaint, True)
        app = make(True)
        self.assertEqual([step(app) for _ in range(5)], [1] * 5)

    def test_false_composes_nothing_by_itself(self):
        app = make(False)
        self.assertEqual([step(app) for _ in range(5)], [0] * 5)
        app.label.text_ = "changed"            # a write is not enough for False
        self.assertEqual(step(app), 0)
        app.invalidate()
        self.assertEqual(step(app), 1)

    def test_auto_composes_nothing_while_nothing_changes(self):
        app = make("auto")
        writes = W.write_count()
        self.assertEqual([step(app) for _ in range(10)], [0] * 10)
        self.assertEqual(W.write_count(), writes)       # and an idle pass writes nothing
        self.assertEqual(app.transport.out[3:], [])

    def test_auto_input_composes(self):
        app = make("auto")
        self.assertEqual(step(app, ["TAB"]), 1)
        self.assertEqual(step(app), 0)

    def test_a_batch_of_pointer_moves_alone_composes_nothing(self):
        for mode in (True, "auto"):
            with self.subTest(mode=mode):
                app = make(mode)
                self.assertEqual(step(app, [("MOUSE_MOVE", 1, 1, None)]), 0)


class WhatMovesTheEpoch(_Base):
    """Each change makes the next idle pass compose one frame; the pass
    after that composes none."""

    def once(self, change, mode="auto", app=None):
        app = app or make(mode)
        self.assertEqual(step(app), 0)
        change(app)
        self.assertEqual(step(app), 1, "the change was not composed")
        self.assertEqual(step(app), 0, "composed again with nothing new")
        return app

    def test_widget_attribute_write(self):
        app = self.once(lambda app: setattr(app.label, "text_", "changed"))
        self.assertIn("changed", text(app))

    def test_writing_the_same_value_is_not_a_change(self):
        app = make()
        app.label.text_ = "caption"
        app.button.x = app.button.x
        self.assertEqual(step(app), 0)

    def test_widget_invalidate(self):
        self.once(lambda app: app.listbox.invalidate())

    def test_widget_layout_changed(self):
        self.once(lambda app: app.listbox.layout_changed())

    def test_layouts_changed(self):
        self.once(lambda app: W.layouts_changed())

    def test_app_invalidate(self):
        self.once(lambda app: app.invalidate())

    def test_posted_work(self):
        seen = []
        self.once(lambda app: app.post(seen.append, 1))
        self.assertEqual(seen, [1])

    def test_injected_key(self):
        app = self.once(lambda app: app.inject("TAB"))
        self.assertIsNot(app.focused(), None)

    def test_toast_shown_and_expired(self):
        app = self.once(lambda app: app.toast("saved", secs=3))
        self.assertIn("saved", text(app))
        self.clock.now += 5
        self.assertEqual(step(app), 1)          # the frame that takes it away
        self.assertNotIn("saved", text(app))
        self.assertEqual(step(app), 0)

    def test_flash(self):
        app = self.once(lambda app: app.flash("done!"), app=make(cols=120))
        self.assertIn("done!", text(app))

    def test_theme(self):
        self.once(lambda app: app.set_theme("mono" if app.theme_key != "mono" else "amber"))

    def test_language(self):
        self.once(lambda app: app.set_lang("de"))

    def test_resize(self):
        def grow(app):
            app.transport.cols, app.transport.rows = 70, 20
        app = self.once(grow)
        self.assertEqual((app.cols, app.rows), (70, 20))

    def test_whole_screen_owed(self):
        self.once(lambda app: setattr(app.screen, "_prev", None))

    def test_resume_after_suspend(self):
        self.once(lambda app: app._resume())

    def test_focus_report(self):
        self.once(lambda app: app._set_focus_state(not app.has_focus))

    def test_caret_flip(self):
        app = make()
        field = TextInput(30, 9, w=20, value="abc")
        app.add(field)
        app._focus_widget(field)
        app.caret_blink = 0.5
        step(app)
        step(app)
        self.assertEqual(step(app), 0)
        self.clock.now += 0.5
        self.assertEqual(step(app), 1)
        self.assertEqual(step(app), 0)
        self.clock.now += 0.5
        self.assertEqual(step(app), 1)

    def test_animating_widget_composes_every_tick_while_it_animates(self):
        class Pulse(Widget):
            animating = False

            def draw(self, scr, pal, app, focused):
                scr.put(self.x, self.y, "*", "text", "winBg")

        app = make()
        p = Pulse(40, 8, 1, 1)
        app.add(p)
        step(app)
        self.assertEqual(step(app), 0)
        p.animating = True
        self.assertEqual([step(app) for _ in range(4)], [1] * 4)
        p.animating = False
        self.assertEqual(step(app), 1)          # the write itself
        self.assertEqual(step(app), 0)

    def test_on_tick_override_composes_every_tick(self):
        class Ticking(App):
            def on_tick(self):
                pass

        app = make(cls=Ticking)
        self.assertEqual([step(app) for _ in range(4)], [1] * 4)

    def test_on_tick_set_on_the_instance_composes_every_tick(self):
        app = make()
        app.on_tick = lambda: None
        self.assertEqual([step(app) for _ in range(4)], [1] * 4)

    def test_on_tick_returning_false_says_nothing_changed(self):
        class Quiet(App):
            changed = False

            def on_tick(self):
                return self.changed and None

        app = make(cls=Quiet)
        self.assertEqual([step(app) for _ in range(4)], [0] * 4)
        app.changed = True                      # on_tick returns None again
        self.assertEqual(step(app), 1)
        app.changed = False
        self.assertEqual(step(app), 0)
        # ...and what the handler wrote is seen even when it returns False
        app.label.text_ = "by the handler"
        self.assertEqual(step(app), 1)

    def test_on_tick_return_value_means_nothing_for_true_and_false(self):
        class Quiet(App):
            def on_tick(self):
                return False

        self.assertEqual(step(make(True, cls=Quiet)), 1)
        self.assertEqual(step(make(False, cls=Quiet)), 0)

    def test_write_from_another_thread(self):
        def work(app):
            t = threading.Thread(target=setattr, args=(app.label, "text_", "from a thread"))
            t.start()
            t.join()
        app = self.once(work)
        self.assertIn("from a thread", text(app))

    def test_a_draw_that_writes_is_composed_until_it_settles(self):
        class Settling(Widget):
            n = 0

            def draw(self, scr, pal, app, focused):
                if self.n < 3:
                    self.n += 1
                scr.put(self.x, self.y, str(self.n), "text", "winBg")

        app = make()
        s = Settling(40, 8, 1, 1)
        app.add(s)
        got = [step(app) for _ in range(6)]
        self.assertEqual(s.n, 3)
        self.assertEqual(got[-2:], [0, 0])
        self.assertEqual(sum(got), 4)           # three that wrote, one that did not

    def test_a_widget_of_another_app_counts_too(self):
        # the count is one for the process: more frames than needed, never fewer
        app, other = make(), make()
        self.assertEqual(step(app), 1)          # building the other one wrote
        self.assertEqual(step(app), 0)
        other.label.text_ = "elsewhere"
        self.assertEqual(step(app), 1)


class WhatAutoCannotSee(_Base):
    """Documented limits: these reach the screen with the next change."""

    def test_list_changed_in_place_shows_with_the_next_change(self):
        app = make("auto")
        app.listbox.items.append("four")        # in place, nothing announced
        for _ in range(5):
            self.assertEqual(step(app), 0)
        self.assertNotIn("four", text(app))
        app.label.text_ = "something else"      # any change composes a frame
        self.assertEqual(step(app), 1)
        self.assertIn("four", text(app))

    def test_list_changed_in_place_then_invalidate_shows_at_once(self):
        app = make("auto")
        app.listbox.items.append("four")
        app.listbox.invalidate()
        self.assertEqual(step(app), 1)
        self.assertIn("four", text(app))

    def test_true_shows_an_in_place_change_at_the_next_tick(self):
        # ...once the draw cache is told: the idle frame alone replays the
        # widget's cached cells, with or without "auto"
        app = make(True)
        app.listbox.cache_draw = False
        step(app)
        app.listbox.items.append("four")
        step(app)
        self.assertIn("four", text(app))

    def test_app_attribute_needs_invalidate(self):
        app = make("auto")
        app.title = "another title"
        self.assertEqual(step(app), 0)
        app.invalidate()
        self.assertEqual(step(app), 1)


class Modals(_Base):
    def run_modal(self, mode, batches):
        app = make(mode)
        app.transport.batches.extend(batches)
        n = app.frames
        seen = []

        def handle(ev):
            seen.append(ev)
            return None if ev == "ESCAPE" else App._CONTINUE

        app.modal(handle, lambda scr: scr.put(1, 1, "#", "text", "winBg"))
        return app.frames - n, seen

    def test_auto_modal_composes_on_open_and_on_events_only(self):
        frames, seen = self.run_modal("auto", [[], [], [], ["x"], [], [], ["ESCAPE"]])
        self.assertEqual(seen, ["x", "ESCAPE"])
        self.assertEqual(frames, 2)             # the opening frame and "x"

    def test_true_and_false_modal_compose_every_pass(self):
        for mode in (True, False):
            with self.subTest(mode=mode):
                frames, _ = self.run_modal(mode, [[], [], [], ["x"], [], [], ["ESCAPE"]])
                self.assertEqual(frames, 7)

    def test_auto_modal_sees_a_change(self):
        app = make("auto")
        n = app.frames
        ticks = []

        def on_tick():
            ticks.append(1)
            if len(ticks) == 3:
                app.label.text_ = "while the dialog is up"
            if len(ticks) == 6:
                app.transport.batches.append(["ESCAPE"])
            return False

        app.on_tick = on_tick
        app.modal(lambda ev: None, lambda scr: None)
        self.assertEqual(app.frames - n, 2)     # the opening frame and the change
        self.assertIn("while the dialog is up", text(app))

    def test_events_left_over_are_composed(self):
        # events queued before the loop read anything still paint
        app = make("auto")
        app._pending.extend(["x", "y"])
        n = app.frames
        seen = []

        def handle(ev):
            seen.append(ev)
            if ev == "y":
                app.transport.batches.append(["ESCAPE"])
            return None if ev == "ESCAPE" else App._CONTINUE

        app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["x", "y", "ESCAPE"])
        self.assertEqual(app.frames - n, 2)


# --------------------------------------------------------------------------- #
class Anim(Widget):
    """``animating`` is a plain attribute."""
    animating = False

    def draw(self, scr, pal, app, focused):
        pass


class Computed(Widget):
    """``animating`` is computed on the fly; ``reads`` counts the calls."""
    on = False
    reads = 0

    @property
    def animating(self):
        object.__setattr__(self, "reads", self.reads + 1)
        return self.on

    def draw(self, scr, pal, app, focused):
        pass


class Plain(Widget):
    def draw(self, scr, pal, app, focused):
        pass


class Box(Widget):
    """A container over a list it does not announce changes of."""
    def __init__(self, kids=()):
        super().__init__(0, 0, 1, 1)
        self.kids = list(kids)

    def children(self):
        return tuple(self.kids)

    def draw(self, scr, pal, app, focused):
        pass


def old_walk(app, redraw=None):
    """``App._tick_animating`` as it was before the kept lists: one pass
    over the widgets on every tick. Kept here as the reference. With
    ``redraw`` (a list) the widgets it would invalidate are collected there
    and nothing is touched, so the reference leaves no trace (an
    ``invalidate()`` counts as a widget write, which makes the real one walk
    again)."""
    def walk(w):
        if getattr(w, "hidden", False):
            return False
        hit = bool(getattr(w, "animating", False))
        for c in app._children_of(w):
            hit = walk(c) or hit
        if hit:
            if redraw is not None:
                redraw.append(w)
            else:
                w.invalidate()
                object.__setattr__(w, "_wc", None)
        return hit

    anim = False
    for w in app.widgets:
        anim = walk(w) or anim
    if redraw is not None:
        return anim
    app._animating = anim
    if anim:
        app.invalidate()


def expected(app):
    """What ``outcome`` must report, by the old walk, touching nothing."""
    ws = everything(app)
    redraw = []
    anim = old_walk(app, redraw)
    ids = set(id(w) for w in redraw)
    hit = [i for i, w in enumerate(ws) if id(w) in ids]
    return (anim, anim, hit, hit)


def everything(app):
    seen, out = set(), []

    def walk(w):
        if id(w) in seen:
            return
        seen.add(id(w))
        out.append(w)
        for c in getattr(w, "kids", ()):
            walk(c)

    for w in app.pool:
        walk(w)
    return out


def tree(rng):
    """A random tree: an App whose widgets are leaves and nested boxes."""
    def leaf():
        k = rng.randrange(4)
        w = (Anim, Computed, Plain, Plain)[k](0, 0, 1, 1)
        if k == 0:
            w.animating = rng.random() < 0.2
        elif k == 1:
            object.__setattr__(w, "on", rng.random() < 0.2)
        return w

    def box(depth):
        return Box([box(depth + 1) if depth < 2 and rng.random() < 0.3 else leaf()
                    for _ in range(rng.randrange(0, 4))])

    app = App(cols=20, rows=6, transport=ScriptT(20, 6))
    app.pool = [box(0) if rng.random() < 0.5 else leaf() for _ in range(rng.randrange(1, 7))]
    for w in app.pool:
        app.add(w)
    return app


def mutate(app, rng):
    """One random change of the kinds an application makes."""
    ws = everything(app)
    w = rng.choice(ws)
    boxes = [b for b in ws if isinstance(b, Box)]
    k = rng.randrange(11)
    if k == 0:
        w.hidden = not w.hidden
    elif k == 1 and isinstance(w, Anim):
        w.animating = not w.animating
    elif k == 2 and isinstance(w, Computed):
        object.__setattr__(w, "on", not w.on)       # no write is counted
    elif k == 3 and boxes:
        b = rng.choice(boxes)                       # in place: no write either
        new = Computed(0, 0, 1, 1)
        object.__setattr__(new, "on", rng.random() < 0.5)
        b.kids.append(new)
    elif k == 4 and boxes:
        b = rng.choice(boxes)
        if b.kids:
            b.kids.pop(rng.randrange(len(b.kids)))
    elif k == 5 and isinstance(w, Plain):
        w.animating = rng.random() < 0.5            # an instance gains the attribute
    elif k == 6:
        new = Anim(0, 0, 1, 1)
        new.animating = rng.random() < 0.5
        app.pool.append(new)
        app.widgets.append(new)                     # the list in place
    elif k == 7 and len(app.widgets) > 1:
        app.widgets.pop(rng.randrange(len(app.widgets)))
    elif k == 8:
        app.widgets = list(reversed(app.widgets))
    elif k == 9 and boxes:
        rng.shuffle(rng.choice(boxes).kids)
    # k == 10: nothing


def outcome(app, tick):
    """Run ``tick`` from a clean slate; what it left behind."""
    ws = everything(app)
    mark = object()
    for w in ws:
        object.__setattr__(w, "_inv", False)
        object.__setattr__(w, "_wc", mark)
    app._needs_paint = False
    app._animating = None
    tick()
    return (app._animating, app._needs_paint,
            [i for i, w in enumerate(ws) if w._inv],
            [i for i, w in enumerate(ws) if w._wc is None])


class AnimatingCheck(_Base):
    SEEDS = int(os.environ.get("CONUI_ANIM_SEEDS", "150"))

    def test_same_outcome_as_the_walk_on_every_tick(self):
        for seed in range(self.SEEDS):
            rng = random.Random(seed)
            app = tree(rng)
            for stepno in range(40):
                for _ in range(rng.choice((0, 0, 1, 1, 2))):
                    mutate(app, rng)
                want = expected(app)
                got = outcome(app, app._tick_animating)
                self.assertEqual(got, want, "seed %d step %d" % (seed, stepno))
                if stepno % 7 == 0:             # the two walks agree, too
                    self.assertEqual(outcome(app, lambda: old_walk(app)), want)

    def test_the_switch_walks_every_tick(self):
        rng = random.Random(7)
        app = tree(rng)
        app.anim_registry = False
        for _ in range(20):
            mutate(app, rng)
            want = expected(app)
            self.assertEqual(outcome(app, app._tick_animating), want)
            self.assertIsNone(app._anim_kept)

    def test_the_lists_are_kept_while_nothing_changes(self):
        app = App(cols=20, rows=6, transport=ScriptT(20, 6))
        inner = Box([Computed(0, 0, 1, 1), Plain(0, 0, 1, 1)])
        for w in (Plain(0, 0, 1, 1), Box([inner, Anim(0, 0, 1, 1)]), Label(0, 0, "x")):
            app.add(w)
        app._tick_animating()
        kept = app._anim_kept
        self.assertIsNotNone(kept)
        self.assertEqual(len(kept[3]), 2)                   # the two boxes
        self.assertEqual(sorted(type(w).__name__ for w, _ in kept[2]),
                         ["Anim", "Computed", "Label"])
        with mock.patch.object(app, "_tick_animating_walk",
                               side_effect=AssertionError("walked")):
            for _ in range(5):
                app._tick_animating()
        self.assertIs(app._anim_kept, kept)

    def test_a_computed_animating_is_read_on_every_tick(self):
        for registry in (True, False):
            with self.subTest(registry=registry):
                app = App(cols=20, rows=6, transport=ScriptT(20, 6))
                app.anim_registry = registry
                c = Computed(0, 0, 1, 1)
                app.add(Box([c]))
                for _ in range(6):
                    app._tick_animating()
                self.assertEqual(c.reads, 6)
                self.assertFalse(app._animating)
                object.__setattr__(c, "on", True)           # it starts by itself
                app._tick_animating()
                self.assertTrue(app._animating)
                self.assertTrue(app._needs_paint)

    def test_while_it_animates_the_lists_stay(self):
        app = App(cols=20, rows=6, transport=ScriptT(20, 6))
        a = Anim(0, 0, 1, 1)
        box = Box([a])
        app.add(box)
        a.animating = True
        app._tick_animating()
        kept = app._anim_kept
        self.assertIsNotNone(kept)
        with mock.patch.object(app, "_tick_animating_walk",
                               side_effect=AssertionError("walked")):
            for _ in range(3):
                object.__setattr__(box, "_inv", False)
                app._tick_animating()
                self.assertTrue(box._inv)               # the container is redrawn
                self.assertTrue(app._animating)

    def test_child_list_changed_in_place_is_seen_at_once(self):
        app = App(cols=20, rows=6, transport=ScriptT(20, 6))
        box = Box([Plain(0, 0, 1, 1)])
        app.add(box)
        app._tick_animating()
        self.assertFalse(app._animating)
        late = Computed(0, 0, 1, 1)
        object.__setattr__(late, "on", True)
        writes = W.write_count()
        box.kids.append(late)
        self.assertEqual(W.write_count(), writes)       # nothing was announced
        app._tick_animating()
        self.assertTrue(app._animating)
        box.kids.remove(late)
        app._tick_animating()
        self.assertFalse(app._animating)

    def test_something_that_is_not_a_widget_is_walked_every_tick(self):
        class Duck:
            hidden = False
            animating = False

            def invalidate(self):
                pass

        app = App(cols=20, rows=6, transport=ScriptT(20, 6))
        duck = Duck()
        app.widgets.append(duck)
        app.add(Plain(0, 0, 1, 1))
        app._tick_animating()
        self.assertIsNone(app._anim_kept)
        self.assertFalse(app._animating)
        duck.animating = True                   # no Widget write to notice
        app._tick_animating()
        self.assertTrue(app._animating)
        duck.hidden = True
        app._tick_animating()
        self.assertFalse(app._animating)

    def test_a_computed_hidden_is_walked_every_tick(self):
        class Shy(Anim):
            shy = False
            hidden = property(lambda self: self.shy, lambda self, v: None)

        app = App(cols=20, rows=6, transport=ScriptT(20, 6))
        s = Shy(0, 0, 1, 1)
        s.animating = True
        app.add(s)
        app._tick_animating()
        self.assertIsNone(app._anim_kept)
        self.assertTrue(app._animating)
        object.__setattr__(s, "shy", True)
        app._tick_animating()
        self.assertFalse(app._animating)

    def test_label_reveal_runs_and_ends(self):
        app = make("auto")
        lab = Label(2, 13, "revealed text", reveal="wipe")
        app.add(lab)
        lab.start_reveal()
        frames = 0
        for _ in range(200):
            frames += step(app)
            if not app._animating:
                break
            self.clock.now += 0.05
        self.assertFalse(lab.animating)
        self.assertGreater(frames, 2)
        step(app)
        self.assertEqual(step(app), 0)
        self.assertIn("revealed text", text(app))


# --------------------------------------------------------------------------- #
class CaretFlip(_Base):
    def build(self, nested):
        app = App(cols=60, rows=16, transport=ScriptT(60, 16))
        app.fps = 0
        app.EOF_EMPTY_BATCHES = float("inf")
        field = TextInput(2, 2, w=20, value="abc")
        others = [Label(30, 2, "one"), ListBox(30, 4, ["a", "b"], w=12, h=4), Button(2, 12, "Go")]
        if nested:
            holder = Flex(0, 1, 28, 8, orientation="v", children=[Button(0, 0, "In"), field])
            app.add(holder)
        else:
            holder = field
            app.add(field)
        for w in others:
            app.add(w)
        app._running = True
        app._poll_resize()
        app._focus_widget(field)
        app.caret_blink = 0.5
        for _ in range(3):
            app._pump()
            app._dispatch_pending()
        return app, holder, others

    def flip(self, app):
        for w in app.widgets:
            object.__setattr__(w, "_inv", False)
        on = app.screen.caret_on
        self.clock.now += 0.5
        app._tick_caret()
        self.assertNotEqual(app.screen.caret_on, on)
        return [w for w in app.widgets if w._inv]

    def test_only_the_widget_with_the_focused_field_is_redrawn(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                app, holder, _ = self.build(nested)
                self.assertEqual(self.flip(app), [holder])
                self.assertIsNone(holder._wc)
                self.assertTrue(app._needs_paint)

    def test_the_switch_redraws_every_widget(self):
        app, _, _ = self.build(True)
        app.caret_narrow = False
        self.assertEqual(self.flip(app), list(app.widgets))

    def test_nothing_focused_redraws_every_widget(self):
        app, _, _ = self.build(False)
        app.focus_list = []
        self.assertIsNone(app.focused())
        self.assertEqual(self.flip(app), list(app.widgets))

    def test_focused_widget_outside_every_tree_redraws_every_widget(self):
        app, _, _ = self.build(False)
        stray = TextInput(2, 14, w=10)
        app.focus_list = [stray]
        app.focus_i = 0
        self.assertIs(app.focused(), stray)
        self.assertEqual(self.flip(app), list(app.widgets))

    def test_same_frames_with_and_without_the_switch(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                a, _, _ = self.build(nested)
                b, _, _ = self.build(nested)
                b.caret_narrow = False
                for i in range(8):
                    self.clock.now += 0.5
                    for app in (a, b):
                        del app.transport.out[:]
                        app._pump()
                        app._dispatch_pending()
                    self.assertEqual(text(a), text(b))
                    self.assertEqual(a.screen.bg, b.screen.bg)
                    self.assertEqual(a.transport.out, b.transport.out)
                    self.assertTrue(a.transport.out, "flip %d sent nothing" % i)


# --------------------------------------------------------------------------- #
class SizePoll(_Base):
    def polls(self, app, passes, dt):
        n = app.transport.sizes
        for _ in range(passes):
            self.clock.now += dt
            step(app)
        return app.transport.sizes - n

    def test_without_a_resize_signal_every_idle_pass_polls(self):
        app = make()
        self.assertFalse(app._winch_armed)
        self.assertEqual(self.polls(app, 10, 0.2), 10)

    def test_with_the_signal_installed_one_poll_a_second(self):
        app = make()
        app._winch_armed = True
        self.polls(app, 1, 5.0)                 # a poll is due: it happens here
        self.assertEqual(self.polls(app, 4, 0.2), 0)
        self.assertEqual(self.polls(app, 1, 0.2), 1)    # a second has passed
        self.assertEqual(self.polls(app, 20, 0.2), 4)

    def test_the_switch_polls_every_pass_again(self):
        app = make()
        app._winch_armed = True
        app.RESIZE_POLL = 0
        self.assertEqual(self.polls(app, 10, 0.2), 10)

    def test_the_signal_is_applied_at_once(self):
        app = make()
        app._winch_armed = True
        self.polls(app, 1, 5.0)
        app.transport.cols, app.transport.rows = 80, 24
        self.assertEqual(self.polls(app, 2, 0.2), 0)
        self.assertEqual(app.cols, 60)          # not polled yet, no signal yet
        app._resize_pending = True              # what the SIGWINCH handler does
        self.assertEqual(step(app), 1)
        self.assertEqual((app.cols, app.rows), (80, 24))

    def test_a_resize_without_the_signal_is_found_within_a_second(self):
        app = make()
        app._winch_armed = True
        self.polls(app, 1, 5.0)
        app.transport.cols = 72
        self.polls(app, 5, 0.2)
        self.assertEqual(app.cols, 72)

    def test_install_arms_only_when_the_signal_exists(self):
        app = make()
        app.transport.wants_sigwinch = True
        calls = []

        class Sig:
            SIGWINCH = 28
            SIG_DFL = 0

            @staticmethod
            def signal(num, handler):
                calls.append((num, handler))
                return None

        with mock.patch.object(app_mod, "signal", Sig):
            token = app._install_resize_signal()
        self.assertTrue(app._winch_armed)
        self.assertEqual(token[0], 28)
        calls[0][1](28, None)                   # the handler only raises the flag
        self.assertTrue(app._resize_pending)

        class NoSig:
            pass

        with mock.patch.object(app_mod, "signal", NoSig):
            self.assertIsNone(app._install_resize_signal())
        self.assertFalse(app._winch_armed)

        class Refuses(Sig):
            @staticmethod
            def signal(num, handler):
                raise ValueError("signal only works in main thread")

        with mock.patch.object(app_mod, "signal", Refuses):
            self.assertIsNone(app._install_resize_signal())
        self.assertFalse(app._winch_armed)

        app.transport.wants_sigwinch = False
        with mock.patch.object(app_mod, "signal", Sig):
            self.assertIsNone(app._install_resize_signal())
        self.assertFalse(app._winch_armed)

    def test_run_disarms_when_it_ends(self):
        app = make()
        app.transport.wants_sigwinch = True
        seen = []

        class Sig:
            SIGWINCH = 28
            SIG_DFL = 0

            @staticmethod
            def signal(num, handler):
                return None

        def on_tick():
            seen.append(app._winch_armed)
            app.quit()

        app.on_tick = on_tick
        with mock.patch.object(app_mod, "signal", Sig):
            app.run()
        self.assertEqual(seen, [True])
        self.assertFalse(app._winch_armed)


if __name__ == "__main__":
    unittest.main()

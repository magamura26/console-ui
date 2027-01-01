"""
``App.idle_repaint = "auto"`` and the library's own widgets.

"auto" composes an idle frame only when something says the picture
changed: an attribute assignment on a widget, ``Widget.invalidate()``, a
widget that reports ``animating``. A library method that changes a list or
a dict of its widget **in place** assigns nothing, so it has to call
``invalidate()`` itself, or the change stays unpainted until something else
happens. This file holds

* one case per such method: called from outside any handler (as a worker
  thread or a timer would), the next idle passes must paint it;
* a scan of the widget classes that fails when a method changes
  ``self.<attr>`` in place and neither calls ``invalidate()`` /
  ``layout_changed()`` nor is listed in ``QUIET`` with the reason;
* the animated ``Image``: it reports ``animating``, a still one does not;
* the documented limit: a public list changed by the application
  (``listbox.items.append(x)``) needs ``invalidate()``.
"""
import ast
import importlib
import inspect
import os
import sys
import textwrap
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App  # noqa: E402
from console_ui.forms import LogPanel, StatusLog  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import CheckTable, Label, ListBox, Table, Widget  # noqa: E402
from console_ui.widgets_data import Canvas, PropertyGrid, Sparkline, Tree  # noqa: E402
from console_ui.widgets_ext import Spinner, TextView  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402
from console_ui.widgets_input import CheckList, MaskedInput, TextArea  # noqa: E402
from console_ui.widgets_layout import Flex, Grid  # noqa: E402


class Quiet(Transport):
    """No input, counts the frames written."""

    def __init__(self):
        self.writes = 0

    def write(self, s):
        if s:
            self.writes += 1

    def read_events(self, first_timeout):
        return []

    def size(self, fallback=None):
        return 100, 30


class Rig:
    """An app with ``widget`` on it, painted and settled, ``idle_repaint``
    as given; ``idle(n)`` runs n idle passes and returns how many frames
    were composed and whether the cells changed."""

    def __init__(self, widget, idle="auto"):
        self.app = app = App(cols=100, rows=30)
        app.intro, app.intro_fade = None, False
        app.idle_repaint = idle
        app.screen.wire = None          # the current wire, whatever CONUI_WIRE says
        if widget is not None:
            app.add(widget)
        app.transport = Quiet()
        app.fps = 0
        app.EOF_EMPTY_BATCHES = float("inf")
        app._running = True
        app._poll_resize()
        app.invalidate()
        for _ in range(3):
            self._pass()
        self.composed = 0
        orig = app._compose

        def compose(scr, trace=None):
            self.composed += 1
            return orig(scr, trace)

        app._compose = compose

    def _pass(self):
        # an idle pass whose tick is due (the last one was a second ago)
        self.app._ingest([], time.monotonic() - 1.0)
        self.app._dispatch_pending()

    def cells(self):
        scr = self.app.screen
        return list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)

    def idle(self, n=3):
        before, c0 = self.cells(), self.composed
        for _ in range(n):
            self._pass()
        return self.composed - c0, self.cells() != before


def bitmap(rgb, w=4, h=2):
    return Bitmap(w, h, bytearray(list(rgb) + [255]) * (w * h))


def gif(clock, smooth=True):
    w = Image(2, 2, 8, 4)
    w.frames = [(bitmap((255, 0, 0)), 0.05), (bitmap((0, 0, 255)), 0.05)]
    w.bitmap = w.frames[0][0]
    w.clock = clock
    w.smooth = smooth
    return w


# --------------------------------------------------------------------------- #
# one case per library method that changes its widget in place:
# name -> () -> (widget, call)
# --------------------------------------------------------------------------- #
CASES = {}


def case(name):
    def deco(fn):
        CASES[name] = fn
        return fn
    return deco


@case("StatusLog.append")
def _():
    w = StatusLog(2, 2, 40, 8)
    return w, lambda: w.append("info", "NEW line")


@case("StatusLog.append, full")
def _():
    w = StatusLog(2, 2, 40, 5)
    for i in range(10):
        w.append("info", "l%d" % i)
    return w, lambda: w.append("info", "NEW line")


@case("LogPanel.append")
def _():
    w = LogPanel(2, 2, 40, 8)
    return w, lambda: w.append("info", "NEW line")


@case("Table.sort_by")
def _():
    w = Table(2, 2, [{"title": "A", "w": 8}], [["b"], ["c"], ["a"]], w=14, h=6)
    return w, lambda: w.sort_by(0)


@case("Table.cycle_view")
def _():
    views = [("up", lambda v: str(v).upper()), ("len", lambda v: str(len(str(v))))]
    w = Table(2, 2, [{"title": "A", "w": 8, "views": views}], [["bb"], ["c"]], w=14, h=6)
    return w, lambda: w.cycle_view(0)


@case("CheckTable.toggle")
def _():
    w = CheckTable(2, 2, [{"title": "A", "w": 8}], [["a"], ["b"]], w=20, h=6)
    return w, lambda: w.toggle(0)


@case("CheckTable.check_all")
def _():
    w = CheckTable(2, 2, [{"title": "A", "w": 8}], [["a"], ["b"]], w=20, h=6)
    return w, lambda: w.check_all()


@case("CheckTable.check_none")
def _():
    w = CheckTable(2, 2, [{"title": "A", "w": 8}], [["a"], ["b"]], w=20, h=6)
    w.check_all()
    return w, lambda: w.check_none()


@case("PropertyGrid._set")
def _():
    w = PropertyGrid(2, 2, 40, 6, items=[("name", "old", "str")])
    return w, lambda: w._set(0, "NEW", None)


@case("Canvas.plot")
def _():
    w = Canvas(2, 2, 20, 5)
    return w, lambda: w.plot(3, 3)


@case("Canvas.unplot")
def _():
    w = Canvas(2, 2, 20, 5)
    w.plot(3, 3)
    return w, lambda: w.unplot(3, 3)


@case("CheckList.toggle")
def _():
    w = CheckList(2, 2, ["one", "two", "three"])
    return w, lambda: w.toggle(1)


@case("MaskedInput.set_value")
def _():
    w = MaskedInput(2, 2, mask="999.999")
    return w, lambda: w.set_value("123.456")


@case("MaskedInput.on_paste")
def _():
    w = MaskedInput(2, 2, mask="999.999")
    return w, lambda: w.on_paste("12", None)


@case("MaskedInput.on_key")
def _():
    w = MaskedInput(2, 2, mask="999.999")
    return w, lambda: w.on_key("7", None)


@case("TextArea.on_paste")
def _():
    w = TextArea(2, 2, 30, 5, text="abc")
    return w, lambda: w.on_paste("NEW", None)


@case("TextArea.on_key DELETE")
def _():
    w = TextArea(2, 2, 30, 5, text="abc")
    return w, lambda: w.on_key("DELETE", None)


@case("Tree.expand")
def _():
    roots = [{"label": "root", "children": [{"label": "kid"}]}]
    w = Tree(2, 2, 30, 8, roots=roots, children=lambda n: n.get("children", ()),
             label=lambda n: n["label"])
    return w, lambda: w.expand(roots[0])


@case("Flex.add")
def _():
    w = Flex(2, 2, 40, 6, "v", children=[Label(0, 0, "one")])
    return w, lambda: w.add(Label(0, 0, "NEW"))


@case("Flex.remove")
def _():
    kid = Label(0, 0, "two")
    w = Flex(2, 2, 40, 6, "v", children=[Label(0, 0, "one"), kid])
    return w, lambda: w.remove(kid)


@case("Grid.add")
def _():
    w = Grid(2, 2, 40, 6, rows=[1, 1], columns=[10, 10], children=[Label(0, 0, "one")])
    return w, lambda: w.add(Label(0, 0, "NEW"))


@case("Spinner.tick")
def _():
    w = Spinner(2, 2, "busy")
    w.active = True
    return w, w.tick


@case("TextView.set_text")
def _():
    w = TextView(2, 2, 40, 6, lines=["old"])
    return w, lambda: w.set_text("NEW text")


class TestMutatorsRepaintUnderAuto(unittest.TestCase):
    def test_every_case(self):
        for name, make in CASES.items():
            with self.subTest(name):
                widget, call = make()
                rig = Rig(widget, "auto")
                self.assertEqual(rig.idle(), (0, False), "not settled before the call")
                call()
                composed, changed = rig.idle()
                self.assertGreaterEqual(composed, 1, "no frame was composed")
                self.assertTrue(changed, "the cells did not change")
                # and it settles again: nothing composes on every tick
                self.assertEqual(rig.idle(), (0, False), "it keeps composing")

    def test_the_same_cells_as_with_idle_repaint_true(self):
        for name, make in CASES.items():
            with self.subTest(name):
                got = []
                for idle in ("auto", True):
                    widget, call = make()
                    rig = Rig(widget, idle)
                    call()
                    rig.idle()
                    got.append(rig.cells()[0])
                self.assertEqual(got[0], got[1])

    def test_a_call_that_changes_nothing_composes_nothing(self):
        w = Canvas(2, 2, 20, 5)
        w.plot(3, 3)
        rig = Rig(w, "auto")
        w.plot(3, 3)                    # the dot is set already
        w.unplot(5, 5)                  # that one never was
        w.plot(-1, 0)                   # outside
        self.assertEqual(rig.idle(), (0, False))


class TestPublicListsNeedInvalidate(unittest.TestCase):
    """The documented limit: the application changes a public list in
    place. Nothing is assigned, so "auto" cannot see it."""

    CASES = (
        ("ListBox.items", lambda: ListBox(2, 2, ["a"], w=12, h=5),
         lambda w: w.items.append("NEW")),
        ("Table.rows", lambda: Table(2, 2, [{"title": "A", "w": 8}], [["r0"]], w=14, h=6),
         lambda w: w.rows.append(["NEW"])),
        ("TextView.lines", lambda: TextView(2, 2, 40, 6, lines=["old"]),
         lambda w: w.lines.append("NEW")),
        ("Sparkline.values", lambda: Sparkline(2, 2, 20, [1, 2, 3]),
         lambda w: w.values.append(9)),
    )

    def test_not_seen_until_invalidate(self):
        for name, make, change in self.CASES:
            with self.subTest(name):
                w = make()
                rig = Rig(w, "auto")
                change(w)
                self.assertEqual(rig.idle(), (0, False))
                w.invalidate()
                composed, changed = rig.idle()
                self.assertGreaterEqual(composed, 1)
                self.assertTrue(changed)

    def test_seen_at_once_with_idle_repaint_true(self):
        for name, make, change in self.CASES:
            with self.subTest(name):
                w = make()
                rig = Rig(w, True)
                change(w)
                self.assertTrue(rig.idle()[1])


class TestAnimatedImage(unittest.TestCase):
    def test_an_animation_reports_animating_a_still_picture_does_not(self):
        clock = [0.0]
        w = gif(lambda: clock[0])
        self.assertTrue(w.animating)
        w.animate = False
        self.assertFalse(w.animating)
        w.animate = True
        w.frames = w.frames[:1]
        self.assertFalse(w.animating)
        still = Image(2, 2, 8, 4, source=bitmap((9, 9, 9)))
        self.assertFalse(still.animating)
        self.assertFalse(Image(2, 2, 8, 4).animating)       # nothing loaded

    def test_the_frames_change_under_auto(self):
        # Up to this fix the frame was picked inside draw() and nothing
        # told "auto" to compose: the picture froze on its first frame.
        for idle in ("auto", True):
            clock = [0.0]
            w = gif(lambda: clock[0])
            rig = Rig(w, idle)
            self.assertEqual(w.frame_index, 0)
            shown = [rig.cells()[2]]                        # the background roles
            for _ in range(3):
                clock[0] += 0.05
                composed, changed = rig.idle(1)
                self.assertEqual(composed, 1, idle)
                self.assertTrue(changed, idle)
                shown.append(rig.cells()[2])
            self.assertEqual(w.frame_index, 1)
            self.assertEqual(shown[0], shown[2])            # it loops
            self.assertNotEqual(shown[0], shown[1])

    def test_the_app_ticks_at_animation_speed_while_it_plays(self):
        clock = [0.0]
        w = gif(lambda: clock[0])
        rig = Rig(w, "auto")
        rig.idle(1)
        app = rig.app
        self.assertTrue(app._animating)
        self.assertLessEqual(app._read_timeout(), app.ANIM_INTERVAL)
        w.animate = False
        rig.idle(1)
        self.assertFalse(app._animating)
        self.assertGreater(app._read_timeout(), app.ANIM_INTERVAL)

    def test_a_still_picture_costs_nothing(self):
        w = Image(2, 2, 8, 4, source=bitmap((200, 10, 10)))
        rig = Rig(w, "auto")
        self.assertEqual(rig.idle(5), (0, False))
        self.assertFalse(rig.app._animating)
        self.assertEqual(rig.app.transport.writes, 1)       # the first frame only

    def test_an_unchanged_frame_sends_nothing(self):
        # between two frames of the animation the app composes (it ticks
        # at animation speed) and the terminal gets nothing
        clock = [0.0]
        w = gif(lambda: clock[0])
        rig = Rig(w, "auto")
        n = rig.app.transport.writes
        clock[0] += 0.01
        composed, changed = rig.idle(1)
        self.assertEqual((composed, changed), (1, False))
        self.assertEqual(rig.app.transport.writes, n)

    def test_smooth_false_reports_only_a_frame_that_is_due(self):
        clock = [0.0]
        w = gif(lambda: clock[0], smooth=False)
        self.assertFalse(w.animating)                       # not started: not drawn yet
        rig = Rig(w, "auto")
        self.assertFalse(w.animating)
        self.assertEqual(rig.idle(), (0, False))            # nothing due: no compose
        clock[0] += 0.05
        self.assertTrue(w.animating)
        composed, changed = rig.idle(1)
        self.assertEqual((composed, changed), (1, True))
        self.assertEqual(w.frame_index, 1)
        self.assertFalse(w.animating)


class TestRevealEndsPlain(unittest.TestCase):
    def run_reveal(self, make, dt):
        clock = [100.0]
        w = make()
        w._reveal._clock = lambda: clock[0]
        rig = Rig(w, "auto")
        plain = rig.cells()[0]
        w.start_reveal()
        for _ in range(int(4 / dt) + 4):
            clock[0] += dt
            rig.idle(1)
        return rig.cells()[0] == plain, w.animating

    def test_text_view_and_label(self):
        # Up to this fix a TextView whose effect ended between two ticks
        # kept its last scrambled frame: the tick saw "not animating" and
        # "auto" composed nothing.
        def text_view():
            return TextView(1, 1, 50, 6, lines=["hello world, a line of text", "second line"],
                            reveal="scramble", reveal_duration=1.0)

        def label():
            w = Label(1, 1, "hello world, a caption")
            w.reveal = "scramble"
            w.reveal_duration = 1.0
            return w

        for make in (text_view, label):
            for dt in (0.011, 0.07, 0.3, 0.6):
                self.assertEqual(self.run_reveal(make, dt), (True, False), (make.__name__, dt))

    def test_reveal_all_from_outside_a_handler(self):
        clock = [100.0]
        w = TextView(1, 1, 50, 6, lines=["hello world, a line of text"],
                     reveal="scramble", reveal_duration=5.0)
        w._reveal._clock = lambda: clock[0]
        rig = Rig(w, "auto")
        plain = rig.cells()[0]
        w.start_reveal()
        clock[0] += 0.5
        rig.idle(1)
        self.assertNotEqual(rig.cells()[0], plain)          # in the middle of the effect
        w.reveal_all()
        rig.idle(2)
        self.assertEqual(rig.cells()[0], plain)


# --------------------------------------------------------------------------- #
# the scan
# --------------------------------------------------------------------------- #
MODULES = ("widgets", "widgets_data", "widgets_ext", "widgets_input", "widgets_layout",
           "widgets_image", "forms", "dialogs", "designer", "markdown", "menus", "pages",
           "pathfield")
MUTATORS = {"append", "extend", "insert", "pop", "remove", "clear", "sort", "reverse",
            "update", "setdefault", "add", "discard", "popitem", "appendleft", "popleft",
            "rotate", "difference_update", "intersection_update",
            "symmetric_difference_update"}

#: (class, method) -> why an in-place change there needs no ``invalidate()``.
QUIET = {
    ("TextInput", "_snapshot"): "undo history, never drawn",
    ("TextInput", "undo"): "undo history; the text itself is assigned",
    ("TextInput", "redo"): "undo history; the text itself is assigned",
    ("TextArea", "_snapshot"): "undo history, never drawn",
    ("TextArea", "undo"): "undo history; the lines are assigned",
    ("TextArea", "redo"): "undo history; the lines are assigned",
    ("Tree", "_key"): "a cache of node keys, never drawn",
    ("Tree", "_children_of"): "a cache of loaded children; expand() says it changed",
    ("Tree", "expand"): "assigns _rows_ver, which counts as a change",
    ("Tree", "collapse"): "assigns _rows_ver, which counts as a change",
    ("Tree", "expand_all"): "assigns _rows_ver, which counts as a change",
    ("TextView", "_reveal_check_size"): "runs on a resize, which repaints",
    ("TextView", "start_reveal"): "the effect it starts is reported by animating",
    ("TextView", "_reveal_start_visible"): "the effect it starts is reported by animating",
    ("TextView", "_reveal_draw"): "inside draw()",
    ("Flex", "_adopt"): "its callers, add() and the constructor, say it",
    ("_Layout", "_natural"): "a cache of natural sizes, filled while laying out",
    ("Image", "_draw_pixels"): "kitty image ids, inside draw()",
    ("PathField", "_enter"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "_notice"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "_ask"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "_run_next"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "_answered"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "open_matches"): "the lookups under way, never drawn; an answer says it",
    ("PathField", "_touched"): "the lookups under way, never drawn; an answer says it",
}


def _root(node, alias):
    """The ``self`` attribute an expression hangs on (directly, or through
    a local name bound to ``self.<attr>``), or None."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "self"):
            return node.attr
        node = node.value
    if isinstance(node, ast.Name):
        return alias.get(node.id)
    return None


def in_place_changes(fn):
    """``(what it changes in place, does it call invalidate/layout_changed)``
    for a function, from its source."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError):
        return [], False
    alias, hits, says = {}, [], False
    for n in ast.walk(tree):
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)):
            v = n.value
            if (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                    and v.value.id == "self"):
                alias[n.targets[0].id] = v.attr
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            f = n.func
            if f.attr in ("invalidate", "layout_changed"):
                says = True
            if f.attr in MUTATORS:
                a = _root(f.value, alias)
                if a:
                    hits.append("%s.%s()" % (a, f.attr))
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, ast.AugAssign):
            targets = [n.target]
        elif isinstance(n, ast.Delete):
            targets = n.targets
        else:
            targets = []
        for t in targets:
            for tt in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
                if isinstance(tt, ast.Subscript):
                    a = _root(tt.value, alias)
                    if a:
                        hits.append("%s[...] =" % a)
    return sorted(set(hits)), says


def widget_methods():
    """(class, method name, function) of every method defined on a Widget
    subclass of the library, constructors left out."""
    seen = set()
    for m in MODULES:
        mod = importlib.import_module("console_ui." + m)
        for cls in vars(mod).values():
            if not (inspect.isclass(cls) and issubclass(cls, Widget)) or cls in seen:
                continue
            if cls.__module__ != mod.__name__:
                continue
            seen.add(cls)
            for name, fn in cls.__dict__.items():
                if isinstance(fn, property):
                    fn = fn.fget
                if isinstance(fn, (staticmethod, classmethod)):
                    fn = fn.__func__
                if inspect.isfunction(fn) and name != "__init__":
                    yield cls, name, fn


class TestEveryInPlaceMutatorSaysSo(unittest.TestCase):
    def test_scan(self):
        silent, found = [], set()
        for cls, name, fn in widget_methods():
            hits, says = in_place_changes(fn)
            if not hits:
                continue
            found.add((cls.__name__, name))
            if not says and (cls.__name__, name) not in QUIET:
                silent.append("%s.%s changes %s in place and does not call invalidate()"
                              % (cls.__name__, name, ", ".join(hits)))
        self.assertEqual(silent, [])
        # the list of exceptions holds nothing that is gone
        self.assertEqual(sorted(k for k in QUIET if k not in found), [])
        # and the scan sees the methods this file has cases for
        for key in (("Canvas", "plot"), ("Canvas", "unplot"), ("Table", "sort_by"),
                    ("StatusLog", "append"), ("CheckList", "toggle")):
            self.assertIn(key, found)

    def test_the_scan_finds_what_it_should(self):
        class W(Widget):
            def direct(self):
                self.items.append(1)

            def through_a_name(self):
                rows = self.rows
                rows[0] = 2

            def nested(self):
                self.cols[0]["w"] = 3

            def deleted(self):
                del self.marks[0]

            def says_so(self):
                self.items.append(1)
                self.invalidate()

            def assigns(self):
                self.items = [1]

        self.assertEqual(in_place_changes(W.direct), (["items.append()"], False))
        self.assertEqual(in_place_changes(W.through_a_name), (["rows[...] ="], False))
        self.assertEqual(in_place_changes(W.nested), (["cols[...] ="], False))
        self.assertEqual(in_place_changes(W.deleted), (["marks[...] ="], False))
        self.assertEqual(in_place_changes(W.says_so), (["items.append()"], True))
        self.assertEqual(in_place_changes(W.assigns), ([], False))


if __name__ == "__main__":
    unittest.main()

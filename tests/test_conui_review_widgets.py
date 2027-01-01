"""
Tests for the 2026-10 review follow-ups on the widget / dialog side: ``dialogs.buttons_box`` and the
``confirm`` built on it, per-class ``hint`` attributes, ``LogPanel``,
movable / resizable dialogs, the ASCII glyph mode and widget plugin
discovery for specs.

Headless throughout: the dialog tests reuse the ``_drive`` harness from
``test_conui_dialogs`` (canned keys fed to the modal loop, repaint recorded).
"""
import hashlib
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from test_conui_dialogs import _app, _drive, _paint_overlay, _row, _screen_text  # noqa: E402
from console_ui import dialogs  # noqa: E402
from console_ui.screen import Screen  # noqa: E402


def _digest(scr):
    h = hashlib.sha1()
    for lst in (scr.ch, scr.fg, scr.bg, scr.at):
        h.update(repr(lst).encode("utf-8"))
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# 1. buttons_box / confirm                                                     #
# --------------------------------------------------------------------------- #
class TestButtonsBox(unittest.TestCase):
    # Digests of confirm's overlay (100x34 App) recorded from the stand-alone
    # implementation before confirm became a buttons_box wrapper.
    GOLDEN = {
        "default": "4237ca153f82473bfa96fc6d00a0111b4b66016a",
        "left": "6065383bf1bd192c6c3f1a492a9661947d9a9e6e",
        "multiline": "0ffd4acaf7cb45010e0bed2407b3d6bfc08250e7",
        "long_title": "db874677f5c9b32cfce93eac9388f2bdb1202912",
        "wide": "7aa392fb36181a7861fe7419be01533f4d25ecaa",
    }
    CASES = {
        "default": (["ENTER"], dict(title="Delete", text="Remove 3 files?")),
        "left": (["LEFT", "ENTER"], dict(title="Delete", text="Remove 3 files?")),
        "multiline": (["ENTER"], dict(title="T", text=["one", "two lines here", "three"],
                                      yes="Save", no="Discard")),
        "long_title": (["ENTER"], dict(title="A rather long title for the dialog", text="x")),
        "wide": (["TAB", "ENTER"], dict(title="日本", text="日本語テキスト and more")),
    }

    # the digests were recorded with flat shadows
    @mock.patch.object(Screen, "shadow_style", "solid")
    def test_confirm_paints_byte_identical_to_the_old_implementation(self):
        for name, (keys, kw) in self.CASES.items():
            app = _app()
            _res, frames = _drive(app, keys, lambda: dialogs.confirm(app, **kw))
            self.assertEqual(_digest(_paint_overlay(app, frames[-1])),
                             self.GOLDEN[name], name)

    MSG_GOLDEN = {
        "one": "745acfeff1cdc36ad0b2c700ade6ee3adb0948f5",
        "two": "cf7322de61fc728a981b8863793f6e4f77584e5a",
        "multi": "fbf974bb61d02afc93331231521f162b6ec882a9",
        "wide": "3c07e3e7db793677b12d5c7e210a8c1416e5107a",
        "unk": "1b4d4b939ab3f652e9c8e55b15e8451b332d5b25",
    }
    MSG_CASES = {
        "one": (["ENTER"], ("info", "T", ["x"], None)),
        "two": (["LEFT", "ENTER"], ("warning", "Delete", ["Remove 3 files?"], ("Yes", "No"))),
        "multi": (["ENTER"], ("danger", "A longer title here",
                              ["one", "two lines here", "three"], ("A", "B", "C"))),
        "wide": (["TAB", "ENTER"], ("success", "日本", ["日本語テキスト and more"], ("OK", "Cancel"))),
        "unk": (["ENTER"], ("weird", "T", ["long line " * 6], ("OK",))),
    }

    # the digests were recorded with flat shadows
    @mock.patch.object(Screen, "shadow_style", "solid")
    def test_message_box_paints_byte_identical_to_the_old_implementation(self):
        for name, (keys, a) in self.MSG_CASES.items():
            app = _app()
            _res, frames = _drive(app, keys, lambda: app.message_box(*a))
            self.assertEqual(_digest(_paint_overlay(app, frames[-1])),
                             self.MSG_GOLDEN[name], name)

    def test_message_box_escape_returns_first_button(self):
        app = _app()
        res, _ = _drive(app, ["ESCAPE"], lambda: app.message_box("info", "T", ["x"], ("A", "B")))
        self.assertEqual(res, "A")

    def _box(self, keys, **kw):
        app = _app()
        kw.setdefault("title", "T")
        kw.setdefault("lines", ["a line"])
        kw.setdefault("buttons", ("One", "Two", "Three"))
        res, frames = _drive(app, keys, lambda: dialogs.buttons_box(app, **kw))
        return app, res, frames

    def test_returns_the_index_and_defaults_to_the_last_button(self):
        self.assertEqual(self._box(["ENTER"])[1], 2)
        self.assertEqual(self._box(["ENTER"], default=0)[1], 0)
        self.assertEqual(self._box(["LEFT", "ENTER"])[1], 1)
        self.assertEqual(self._box(["RIGHT", " "])[1], 0)       # wraps

    def test_escape_returns_the_escape_value(self):
        self.assertIsNone(self._box(["ESCAPE"])[1])
        self.assertEqual(self._box(["ESCAPE"], escape=0)[1], 0)

    def test_hotkeys_answer_at_once(self):
        self.assertEqual(self._box(["t"], hotkeys={"t": 1})[1], 1)
        self.assertEqual(self._box(["T"], hotkeys={"t": 1})[1], 1)
        # an unmapped letter does nothing and the script's ESCAPE ends it
        self.assertIsNone(self._box(["z"], hotkeys={"t": 1})[1])

    def test_icon_role_and_lines_are_drawn(self):
        app, _res, frames = self._box(["ENTER"], icon="✓", role="success",
                                      lines="Saved.\nTwo")
        scr = _paint_overlay(app, frames[0])
        body = _screen_text(scr)
        self.assertIn("✓", body)
        self.assertIn("Saved.", body)
        self.assertIn("Two", body)
        self.assertIn("One", body)

    def test_click_on_a_button_returns_its_index(self):
        app = _app()

        def run():
            return dialogs.buttons_box(app, "T", ["a line"], ("One", "Two", "Three"))

        _res, frames = _drive(app, ["ESCAPE"], run)
        scr = _paint_overlay(app, frames[0])
        row = next(y for y in range(scr.rows) if "Two" in _row(scr, y))
        col = _row(scr, row).index("Two")
        res, _ = _drive(app, [("MOUSE_DOWN", col, row, 0)], run)
        self.assertEqual(res, 1)

    def test_message_box_geometry_is_reachable_through_pad_and_min_w(self):
        # App.message_box's width rule is max(title+8, line+6, 24); the
        # default rule is max(title+8, line+8, 28).
        app = _app()
        _res, frames = _drive(app, ["ENTER"], lambda: dialogs.buttons_box(
            app, "T", ["x"], ("OK",), pad=6, min_w=24))
        scr = _paint_overlay(app, frames[0])
        top = next(y for y in range(scr.rows) if "┌" in _row(scr, y))
        line = _row(scr, top)
        self.assertEqual(line.rindex("┐") - line.index("┌") + 1, 24)

    def test_the_box_is_as_wide_as_its_buttons(self):
        buttons = ("Wait for all of them", "Cancel all of them", "Stay here")
        app, _res, frames = self._box(["ENTER"], buttons=buttons)
        scr = _paint_overlay(app, frames[0])
        rows = [_row(scr, y) for y in range(scr.rows)]
        row = next(row for row in rows if buttons[0] in row)
        self.assertEqual([one for one in buttons if one not in row], [])
        self.assertEqual(row.count("│"), 2)


class FormWidth(unittest.TestCase):
    def test_a_long_label_makes_the_form_wider(self):
        long = "Ask before an entry goes to the trash of the system"
        fields = [{"id": "a", "kind": "check", "label": long}, {"id": "b", "kind": "radio",
                  "label": "Which", "choices": [("x", "every one of them"), ("y", "some")]}]
        app = _app()
        _res, frames = _drive(app, ["ESCAPE"], lambda: dialogs.form_dialog(app, "T", fields))
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn(long + " [", body)
        self.assertIn("every one of them", body)


class DropDown(unittest.TestCase):
    def test_a_menu_at_the_right_edge_stays_on_the_screen(self):
        app = _app()
        items = [{"label": "An &entry with a long name"}, {"label": "Gr&öße"}]
        x = app.screen.cols - 10
        res, frames = _drive(app, ["Ö"], lambda: app._menu_loop(x, 1, items, 0))
        self.assertEqual(res, 1)                # an accented letter, in either case
        body = _screen_text(_paint_overlay(app, frames[0]))
        self.assertIn("An entry with a long name", body)
        self.assertIn("┐", body)


# --------------------------------------------------------------------------- #
# 3. LogPanel + logging handler                                                #
# --------------------------------------------------------------------------- #
class TestLogPanel(unittest.TestCase):
    def _panel(self, **kw):
        from console_ui.forms import LogPanel
        return LogPanel(0, 0, 40, 5, **kw)          # 3 visible rows

    def test_follows_the_tail_until_scrolled_up(self):
        p = self._panel()
        for i in range(10):
            p.append("info", "l%d" % i)
        self.assertEqual(p.top, 10 - p._vis())
        p.on_key("HOME", None)
        for i in range(5):
            p.append("info", "more%d" % i)
        self.assertEqual(p.top, 0)                   # frozen
        p.on_key("END", None)
        p.append("info", "last")
        self.assertEqual(p.top, len(p._rows()) - p._vis())

    def test_bounded_by_max_lines(self):
        p = self._panel(max_lines=20)
        for i in range(200):
            p.append("info", "l%d" % i)
        self.assertLessEqual(len(p.lines), 25)
        self.assertGreaterEqual(len(p.lines), 20)
        self.assertEqual(p.lines[-1][1], "l199")

    def test_handler_posts_through_the_app(self):
        import logging
        p = self._panel()
        posted = []

        class A:
            def post(self, fn, *a):
                posted.append((fn, a))
        log = logging.getLogger("conui.test.logpanel")
        log.propagate = False
        log.setLevel(logging.DEBUG)
        h = p.handler(A(), fmt="%(levelname)s %(message)s")
        log.addHandler(h)
        try:
            log.warning("disk %d%%", 91)
            log.error("boom")
        finally:
            log.removeHandler(h)
        self.assertEqual([a for _f, a in posted],
                         [("warn", "WARNING disk 91%"), ("error", "ERROR boom")])
        self.assertTrue(all(f == p.append for f, _a in posted))
        for f, a in posted:
            f(*a)
        self.assertEqual([r for r, _t in p.lines], ["warn", "error"])

    def test_handler_without_app_appends_directly_and_levels_map(self):
        import logging
        p = self._panel()
        h = p.handler(fmt="%(message)s")
        rec = logging.LogRecord("x", logging.CRITICAL, "f", 1, "bad", None, None)
        h.emit(rec)
        h.emit(logging.LogRecord("x", logging.DEBUG, "f", 1, "dbg", None, None))
        self.assertEqual(p.lines, [("danger", "bad"), ("info", "dbg")])

    def test_works_from_a_worker_thread_with_a_real_app(self):
        import logging
        import threading
        app = _app()
        p = app.add(self._panel())
        log = logging.getLogger("conui.test.logpanel.thread")
        log.propagate = False
        h = p.handler(app, fmt="%(message)s")
        log.addHandler(h)
        t = threading.Thread(target=lambda: log.warning("from worker"))
        t.start()
        t.join()
        log.removeHandler(h)
        app._run_posted()
        self.assertEqual(p.lines, [("warn", "from worker")])


# --------------------------------------------------------------------------- #
# 4. Movable / resizable dialogs                                               #
# --------------------------------------------------------------------------- #
def _box_of(scr, glyph="┌"):
    """``(x, y, w, h)`` of the first single-line box on the screen."""
    top = next(y for y in range(scr.rows) if glyph in _row(scr, y))
    line = _row(scr, top)
    x = line.index(glyph)
    w = line.index("┐", x) - x + 1
    h = 1
    while "└" not in _row(scr, top + h - 1)[x:x + 1]:
        h += 1
    return x, top, w, h


class TestMovableDialogs(unittest.TestCase):
    def _run(self, make, events):
        app = _app()
        res, frames = _drive(app, events, lambda: make(app))
        return app, res, frames

    def test_untouched_dialog_is_centred_as_before(self):
        win = dialogs._Win()
        app = _app()
        self.assertEqual(win.rect(app.screen, 30, 8), dialogs._center(app.screen, 30, 8))

    def test_title_bar_drag_moves_a_buttons_box(self):
        make = lambda a: dialogs.buttons_box(a, "T", ["a line"], ("One", "Two"))
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        ev = [("MOUSE_DOWN", x + 3, y, 0), ("MOUSE_DRAG", x + 8, y + 3, 0),
              ("MOUSE_UP", x + 8, y + 3, 0), "ESCAPE"]
        app, _r, frames = self._run(make, ev)
        nx, ny, nw, nh = _box_of(_paint_overlay(app, frames[-1]))
        self.assertEqual((nx, ny, nw, nh), (x + 5, y + 3, w, h))

    def test_drag_is_clamped_to_the_screen(self):
        make = lambda a: dialogs.buttons_box(a, "T", ["a line"], ("One",))
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        ev = [("MOUSE_DOWN", x + 3, y, 0), ("MOUSE_DRAG", 9999, 9999, 0), "ESCAPE"]
        app, _r, frames = self._run(make, ev)
        scr = _paint_overlay(app, frames[-1])
        nx, ny, nw, nh = _box_of(scr)
        self.assertEqual((nx + nw, ny + nh), (scr.cols, scr.rows))

    def test_a_click_on_the_title_does_not_activate_anything(self):
        make = lambda a: dialogs.buttons_box(a, "T", ["l"], ("One", "Two"), default=0)
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        res, _ = _drive(app, [("MOUSE_DOWN", x + 2, y, 0), ("MOUSE_UP", x + 2, y, 0),
                              "ENTER"], lambda: make(app))
        self.assertEqual(res, 0)

    def test_corner_drag_resizes_choose_and_rows_follow(self):
        items = ["item %d" % i for i in range(30)]
        make = lambda a: dialogs.choose(a, "Pick", items)
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        cx, cy = x + w - 1, y + h - 1
        ev = [("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", cx + 6, cy + 4, 0),
              ("MOUSE_UP", cx + 6, cy + 4, 0), "ESCAPE"]
        app, _r, frames = self._run(make, ev)
        scr = _paint_overlay(app, frames[-1])
        nx, ny, nw, nh = _box_of(scr)
        self.assertEqual((nx, ny, nw, nh), (x, y, w + 6, h + 4))
        shown = sum(1 for r in range(ny, ny + nh) if "item " in _row(scr, r))
        self.assertEqual(shown, nh - 4)

    def test_resize_stops_at_the_minimum(self):
        items = ["a", "b", "c"]
        make = lambda a: dialogs.choose(a, "Pick", items)
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        ev = [("MOUSE_DOWN", x + w - 1, y + h - 1, 0), ("MOUSE_DRAG", x, y, 0), "ESCAPE"]
        app, _r, frames = self._run(make, ev)
        _nx, _ny, nw, nh = _box_of(_paint_overlay(app, frames[-1]))
        self.assertEqual((nw, nh), (16, 5))

    def test_fixed_layout_dialogs_have_no_resize_corner(self):
        make = lambda a: dialogs.buttons_box(a, "T", ["l"], ("One",))
        app, _r, frames = self._run(make, ["ESCAPE"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        ev = [("MOUSE_DOWN", x + w - 1, y + h - 1, 0), ("MOUSE_DRAG", x + w + 5, y + h + 3, 0),
              "ESCAPE"]
        app, _r, frames = self._run(make, ev)
        self.assertEqual(_box_of(_paint_overlay(app, frames[-1]))[2:], (w, h))

    def test_file_dialog_and_palette_move_and_resize(self):
        import tempfile
        conf = tempfile.mkdtemp()           # not the user's pins
        self.addCleanup(os.rmdir, conf)
        env = mock.patch.dict(os.environ, {"CONUI_CONFIG": os.path.join(conf, "config.json")})
        env.start()
        self.addCleanup(env.stop)
        cmds = [("Save", None), ("Open", None)]
        for make in (lambda a: dialogs.file_dialog(a, "Open", tempfile.gettempdir()),
                     lambda a: dialogs.command_palette(a, cmds)):
            app, _r, frames = self._run(make, ["ESCAPE"])
            x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
            ev = [("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", x + 6, y + 1, 0),
                  ("MOUSE_UP", x + 6, y + 1, 0),
                  ("MOUSE_DOWN", x + 2 + w - 1, y + 1 + h - 1, 0),
                  ("MOUSE_DRAG", x + 2 + w + 1, y + 1 + h + 1, 0),
                  ("MOUSE_UP", x + 2 + w + 1, y + 1 + h + 1, 0), "ESCAPE"]
            app, _r, frames = self._run(make, ev)
            self.assertEqual(_box_of(_paint_overlay(app, frames[-1])),
                             (x + 2, y + 1, w + 2, h + 2))

    def test_help_popup_moves_on_title_drag_and_other_click_dismisses(self):
        make = lambda a: dialogs.help_popup(a, ["one", "two"])
        app, _r, frames = self._run(make, ["x"])
        x, y, w, h = _box_of(_paint_overlay(app, frames[0]))
        ev = [("MOUSE_DOWN", x + 3, y, 0), ("MOUSE_DRAG", x + 5, y + 2, 0),
              ("MOUSE_UP", x + 5, y + 2, 0), "x"]
        app, _r, frames = self._run(make, ev)
        self.assertEqual(_box_of(_paint_overlay(app, frames[-1]))[:2], (x + 2, y + 2))


# --------------------------------------------------------------------------- #
# 5. Plain (ASCII) glyph mode                                                  #
# --------------------------------------------------------------------------- #
class TestPlainMode(unittest.TestCase):
    def _screen(self):
        from console_ui.screen import Screen
        from console_ui.themes import THEMES
        scr = Screen(40, 6)
        scr.clear()
        scr.box(0, 0, 20, 5, "border", "winBg", "single")
        scr.text(2, 1, "► OK ◄ ✓ ✕ … ░█▁", "text", "winBg")
        scr.text(2, 2, "café 日本", "text", "winBg")
        return scr, THEMES["syard"]

    def test_env_switch(self):
        from console_ui.screen import resolve_plain
        self.assertTrue(resolve_plain({"CONUI_PLAIN": "1"}))
        self.assertTrue(resolve_plain({"CONUI_PLAIN": " Yes "}))
        self.assertFalse(resolve_plain({"CONUI_PLAIN": "0"}))
        self.assertFalse(resolve_plain({}))

    def test_off_by_default_and_wire_unchanged(self):
        from console_ui.screen import Screen
        self.assertFalse(Screen.plain)
        scr, pal = self._screen()
        out = scr.render(pal, full=True)
        self.assertIn("┌", out)
        self.assertIn("►", out)

    def test_plain_swaps_chrome_glyphs_for_ascii_on_the_wire_only(self):
        scr, pal = self._screen()
        scr.plain = True
        out = scr.render(pal, full=True)
        for ch in "┌┐└┘─│►◄✓✕…░█▁":
            self.assertNotIn(ch, out)
        text = "".join(seg.split("m", 1)[-1] for seg in out.split("["))
        self.assertIn("+------------------+", text)
        self.assertIn("> OK < v x ~ .#_", text)
        # letters and CJK are content, not chrome
        self.assertIn("café", out)
        self.assertIn("日本", out)
        # the buffer itself is untouched
        self.assertEqual(scr.ch[scr._i(0, 0)], "┌")

    def test_every_table_target_is_one_ascii_cell(self):
        from console_ui.screen import PLAIN_TABLE
        for src, dst in PLAIN_TABLE.items():
            self.assertEqual(len(dst), 1, hex(src))
            self.assertTrue(dst.isascii(), hex(src))

    def test_spinner_and_every_border_style_are_covered(self):
        from console_ui.screen import BOX, PLAIN_TABLE
        for st in BOX.values():
            for g in st.values():
                self.assertIn(ord(g), PLAIN_TABLE, g)
        from console_ui.widgets_ext import Spinner
        frames = Spinner._FRAMES
        for g in frames:
            self.assertIn(ord(g), PLAIN_TABLE, g)


# --------------------------------------------------------------------------- #
# 6. Widget plugin discovery                                                   #
# --------------------------------------------------------------------------- #
PLUGIN_SRC = """
from console_ui.widgets import Label, register

@register
class Shout(Label):
    kind = "shout_%(n)s"
"""


class TestPluginDiscovery(unittest.TestCase):
    def setUp(self):
        from console_ui import spec
        from console_ui.widgets import REGISTRY
        self.spec, self.REGISTRY = spec, REGISTRY
        self._reg = dict(REGISTRY)
        self._state = (spec._discovered, list(spec.PLUGIN_ERRORS))
        self._env = os.environ.get(spec.ENV_VAR)
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        self.REGISTRY.clear()
        self.REGISTRY.update(self._reg)
        self.spec._discovered = self._state[0]
        self.spec.PLUGIN_ERRORS[:] = self._state[1]
        if self._env is None:
            os.environ.pop(self.spec.ENV_VAR, None)
        else:
            os.environ[self.spec.ENV_VAR] = self._env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plugin(self, n, text=None):
        path = os.path.join(self.tmp, "plug_%s.py" % n)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text if text is not None else PLUGIN_SRC % {"n": n})
        return path

    def test_env_var_loads_a_file_plugin_and_a_spec_can_use_it(self):
        path = self._plugin("a")
        self.assertNotIn("shout_a", self.REGISTRY)
        n = self.spec.discover(force=True, env={self.spec.ENV_VAR: path})
        self.assertEqual(n, 1)
        self.assertIn("shout_a", self.REGISTRY)

    def test_unknown_kind_triggers_discovery_once(self):
        self._plugin("b")
        sys.path.insert(0, self.tmp)
        try:
            os.environ[self.spec.ENV_VAR] = "plug_b"
            self.spec._discovered = False
            ws = self.spec.load_page({"widgets": [{"kind": "shout_b", "x": 1, "y": 1,
                                                   "text": "hi"}]})
            self.assertEqual(ws[0].kind, "shout_b")
            self.assertEqual(self.spec.discover(), 0)         # already done
        finally:
            sys.path.remove(self.tmp)
            sys.modules.pop("plug_b", None)

    def test_module_attr_class_list_and_callable_forms(self):
        text = PLUGIN_SRC % {"n": "c"} + """
class Quiet(Label):
    kind = "quiet_c"

CLASSES = [Quiet]

def hook(registry):
    registry["hooked_c"] = Quiet
"""
        self._plugin("c", text)
        sys.path.insert(0, self.tmp)
        try:
            env = {self.spec.ENV_VAR: "plug_c:Quiet; plug_c:CLASSES, plug_c:hook"}
            self.assertEqual(self.spec.discover(force=True, env=env), 3)
        finally:
            sys.path.remove(self.tmp)
            sys.modules.pop("plug_c", None)
        self.assertIn("quiet_c", self.REGISTRY)
        self.assertIs(self.REGISTRY["hooked_c"], self.REGISTRY["quiet_c"])

    def test_a_broken_plugin_is_reported_not_raised(self):
        bad = self._plugin("bad", "raise RuntimeError('nope')\n")
        good = self._plugin("d")
        n = self.spec.discover(force=True, env={self.spec.ENV_VAR: bad + "," + good})
        self.assertEqual(n, 1)
        self.assertIn("shout_d", self.REGISTRY)
        self.assertEqual(len(self.spec.PLUGIN_ERRORS), 1)
        self.assertIn("nope", self.spec.PLUGIN_ERRORS[0][1])
        with self.assertRaises(self.spec.SpecError) as cm:
            self.spec.load_page({"widgets": [{"kind": "zzz_missing"}]})
        self.assertIn("nope", str(cm.exception))

    def test_entry_points_group_is_read(self):
        from unittest import mock
        path = self._plugin("e")

        class EP:
            name, value = "shout_e", "plug_e"

            def load(self_):
                return self.spec._load_object(path)

        with mock.patch.object(self.spec, "_entry_points", lambda: [EP()]):
            self.assertEqual(self.spec.discover(force=True, env={}), 1)
        self.assertIn("shout_e", self.REGISTRY)

    def test_entry_points_api_on_this_python_does_not_raise(self):
        self.assertIsInstance(self.spec._entry_points(), list)


if __name__ == "__main__":
    unittest.main()

"""Actions and keymaps in the App: built-in actions, the
dispatch through the keymap, legacy attributes, chords, key bubbling to
parents, generated menus, hotkey bar, command palette, help."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import config, i18n, menus  # noqa: E402
from console_ui import actions as A  # noqa: E402
from console_ui.actions import Action, widget_action  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.dialogs import HotkeyBar  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Button, ListBox, TextInput, Widget  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402

COLS, ROWS = 80, 24


def _app(**kw):
    a = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS), **kw)
    a.intro = None
    a._running = True
    return a


def _script(app, events):
    """Make the next modal read ``events`` (then ESCAPE) instead of the
    terminal; returns the list of events it consumed."""
    fed = []
    events = list(events)

    def loop(handle):
        for ev in events + ["ESCAPE"] * 4:
            fed.append(ev)
            res = handle(ev)
            if res is not app._CONTINUE:
                return res
        return None

    app._modal_loop = loop
    return fed


class Leaf(Widget):
    """Takes ``x`` only; has one action of its own."""
    kind = "leaf"

    def __init__(self):
        super().__init__(0, 0, 5, 1)
        self.log = []

    @widget_action("leaf.poke", keys=("F6",), label="Poke")
    def act_poke(self, app):
        self.log.append("poke")

    @widget_action("leaf.save", keys=("CTRL_K CTRL_S",), label="Save leaf")
    def act_save(self, app):
        self.log.append("save")

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if key == "x":
            self.log.append("x")
            return True
        return False


class Box(Flex):
    """A container with actions of its own."""
    kind = "box"

    def __init__(self, children, tag="box"):
        super().__init__(0, 1, 40, 5, orientation="h", children=children)
        self.tag = tag
        self.log = []

    @widget_action("box.close", keys=("F8", "x"), label="Close box")
    def act_close(self, app):
        self.log.append("close")

    @widget_action("box.poke", keys=("F6",), label="Box poke")
    def act_box_poke(self, app):
        self.log.append("poke")

    @widget_action("box.never", keys=("F7",), enabled=lambda w, a: False)
    def act_never(self, app):
        self.log.append("never")


class Builtins(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_registry_and_keymap_exist_with_the_builtin_ids(self):
        a = _app()
        a._keys_fresh()
        ids = [x.id for x in a.actions]
        for want in ("app.quit", "app.menu", "app.help", "app.copy", "app.fps",
                     "app.uncapped", "app.theme", "app.language", "app.about",
                     "app.macro_record", "app.macro_play", "app.palette",
                     "focus.next", "focus.prev", "focus.forward", "focus.back"):
            self.assertIn(want, ids)
        km = a.keymap
        self.assertEqual(km.keys_for("app.quit"), ("CTRL_Q", "CTRL_C"))
        self.assertEqual(km.keys_for("app.fps"), ("F12",))
        self.assertEqual(km.keys_for("app.uncapped"), ("SHIFT_F12",))
        self.assertEqual(km.keys_for("app.menu"), ("F10",))
        self.assertEqual(km.keys_for("app.help"), ("F1", "?"))
        self.assertEqual(km.keys_for("app.copy"), ("CTRL_INSERT",))
        self.assertEqual(km.keys_for("app.palette"), ("CTRL_SHIFT_P", "ALT_x"))
        self.assertEqual(km.keys_for("focus.next"), ("TAB",))
        self.assertEqual(km.keys_for("focus.prev"), ("BACKTAB",))
        self.assertEqual(km.keys_for("app.theme"), ())
        self.assertEqual(km.keys_for("app.macro_record"), ())

    def test_only_the_inspector_binds_ctrl_f12(self):
        a = _app()
        a._keys_fresh()
        self.assertEqual([x.id for x in a.keymap.resolve("global", None, "CTRL_F12")],
                         ["devtools.inspector"])
        self.assertEqual(a.keymap.resolve("fallback", None, "CTRL_F12"), [])

    def test_no_conflicts_by_default(self):
        a = _app()
        a.add(ListBox(2, 2, ["a", "b"]))
        a._keys_fresh()
        self.assertEqual(a.keymap.conflicts(a._action_classes()), [])

    def test_priorities_follow_the_dispatch_order(self):
        a = _app()
        a._keys_fresh()
        prio = {x.id: x.priority for x in a.actions}
        order = ["app.macro_record", "app.quit", "app.copy", "app.menu", "app.fps",
                 "app.keys", "focus.next"]
        self.assertEqual(sorted(order, key=lambda i: prio[i]), order)
        self.assertEqual([prio[i] for i in order], [10, 20, 30, 40, 50, 55, 60])
        # the palette runs after the widget, the accelerators and help
        scope = {x.id: x.scope for x in a.actions}
        self.assertEqual((scope["app.palette"], scope["app.help"]), ("fallback", "fallback"))
        self.assertLess(prio["app.help"], prio["app.palette"])

    def test_every_builtin_has_a_label_in_every_language(self):
        a = _app()
        a._keys_fresh()
        for code in ("en", "de", "es", "fr", "hu"):
            i18n.set(code)
            for act in a.actions:
                self.assertTrue(i18n.has("act." + act.id), "%s act.%s" % (code, act.id))
                self.assertNotEqual(act.title(), "")
            for group in ("app", "focus"):
                self.assertTrue(i18n.has("act.group." + group))
        i18n.set("en")


class Dispatch(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_quit_keys(self):
        for key in ("CTRL_Q", "CTRL_C", "EOF"):
            a = _app()
            a._dispatch(key)
            self.assertFalse(a._running, key)

    def test_legacy_attributes_are_folded_in_on_change(self):
        a = _app()
        a._dispatch("F9")
        self.assertTrue(a._running)
        a.quit_key = "F9"
        a._dispatch("F9")
        self.assertFalse(a._running)
        a._running = True
        a.quit_key = None
        a._dispatch("F9")
        self.assertTrue(a._running)
        a._dispatch("CTRL_Q")                   # always works
        self.assertFalse(a._running)

    def test_shortcuts_attribute_and_in_place_change(self):
        a = _app()
        a.shortcuts = dict(App.SHORTCUTS, fps="CTRL_K")
        a._dispatch("F12")
        self.assertFalse(a.show_fps)
        a._dispatch("CTRL_K")
        self.assertTrue(a.show_fps)
        a.shortcuts["fps"] = "F5"               # in place: say so
        a.keys_changed()
        a._dispatch("F5")
        self.assertFalse(a.show_fps)
        self.assertEqual(a.shortcut("fps"), "F5")

    def test_a_subclass_shortcut_of_its_own(self):
        hits = []

        class Mine(App):
            SHORTCUTS = dict(App.SHORTCUTS, reload="F5")
            SHORTCUT_ACTIONS = dict(App.SHORTCUT_ACTIONS, reload="do_reload")

            def do_reload(self):
                hits.append(1)

        a = Mine(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS))
        a._dispatch("F5")
        self.assertEqual(hits, [1])
        self.assertEqual(a.keymap.keys_for("app.reload"), ("F5",))

    def test_macro_keys_run_before_key_capture(self):
        a = _app()
        a.macro_record_key = "F3"
        seen = []
        a.key_capture = lambda app, key: seen.append(key)   # swallows everything
        a._dispatch("F3")
        self.assertTrue(a.recording_macro)
        a._dispatch("F3")
        self.assertFalse(a.recording_macro)
        self.assertEqual(a.macro, [])           # the toggle key is not part of it
        self.assertEqual(seen, [])
        a._dispatch("CTRL_Q")                   # quit is after the capture
        self.assertTrue(a._running)
        self.assertEqual(seen, ["CTRL_Q"])

    def test_copy_falls_through_without_a_selection(self):
        a = _app()
        got = []

        class W(Widget):
            def on_key(self, key, app):
                got.append(key)
                return True

        a.add(W(0, 0, 5, 1))
        a._dispatch("CTRL_INSERT")
        self.assertEqual(got, ["CTRL_INSERT"])

    def test_help_keys_after_the_widget(self):
        a = _app()
        shown = []
        a.show_help = lambda w=None: shown.append(w)
        ti = a.add(TextInput(2, 2, w=10, value=""))
        a._dispatch("?")
        self.assertEqual((ti.value, shown), ("?", []))
        a._dispatch("F1")
        self.assertEqual(shown, [ti])
        a.tooltip_key = None                    # the F1 fallback off, "?" stays
        a._dispatch("F1")
        self.assertEqual(len(shown), 1)

    def test_arrows_move_focus_when_the_widget_declines(self):
        a = _app()
        a.add(Button(2, 2, "one"))
        a.add(Button(2, 4, "two"))
        a._dispatch("DOWN")
        self.assertEqual(a.focus_idx, 1)
        a._dispatch("LEFT")
        self.assertEqual(a.focus_idx, 0)
        a._dispatch("TAB")
        self.assertEqual(a.focus_idx, 1)
        a._dispatch("SHIFT_TAB")
        self.assertEqual(a.focus_idx, 0)

    def test_an_application_action(self):
        a = _app()
        hits = []
        a.actions.add("app.save", lambda t, app: hits.append(t), keys="CTRL_S",
                      label="&Save")
        a.add(TextInput(2, 2, w=10))
        a._dispatch("CTRL_S")                   # global: before the widget
        self.assertEqual(hits, [a])
        self.assertTrue(a.run_action("app.save"))
        self.assertEqual(len(hits), 2)
        a.actions.remove("app.save")
        a._dispatch("CTRL_S")
        self.assertEqual(len(hits), 2)

    def test_a_disabled_or_declining_global_action_lets_the_key_through(self):
        a = _app()
        got = []

        class W(Widget):
            def on_key(self, key, app):
                got.append(key)
                return True

        a.add(W(0, 0, 5, 1))
        on = [False]
        a.actions.add("app.maybe", lambda t, app: got.append("action"), keys="F5",
                      enabled=lambda t, app: on[0])
        a.actions.add("app.decline", lambda t, app: False, keys="F4")
        a._dispatch("F5")
        a._dispatch("F4")
        on[0] = True
        a._dispatch("F5")
        self.assertEqual(got, ["F5", "F4", "action"])

    def test_fallback_action_of_the_application(self):
        a = _app()
        hits = []
        a.actions.add("app.last", lambda t, app: hits.append(1), keys="F7",
                      scope="fallback")
        a.add(Button(2, 2, "one"))
        a._dispatch("F7")
        self.assertEqual(hits, [1])


class ConfigKeys(unittest.TestCase):
    def setUp(self):
        i18n.set("en")
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "config.json")

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_rebinding_fps_moves_f12_and_the_menu_text(self):
        self._write({"apps": {"demo": {"keys": {"app.fps": "CTRL_K"}, "other": 1}}})
        a = _app(system_menu=True)
        self.assertEqual(a.load_keys("demo", self.path), [])
        a._dispatch("F12")
        self.assertFalse(a.show_fps)            # F12 is no longer the key
        a._dispatch("CTRL_K")
        self.assertTrue(a.show_fps)
        labels = [i["label"] for i in a.system_menu_items() if "label" in i]
        self.assertIn("&FPS counter  Ctrl+K", labels)
        self.assertEqual(a.shortcut("fps"), "CTRL_K")
        self.assertEqual(a.config_name, "demo")

    def test_legacy_block_still_works_and_the_app_block_wins(self):
        self._write({"keys": {"fps": "F5", "quit": "CTRL_X"},
                     "apps": {"demo": {"keys": {"app.fps": ["F6", "F7"], "app.about": "F2",
                                                "app.uncapped": None}}}})
        a = _app(system_menu=True)
        a.apply_config(config.load(self.path))
        a._dispatch("F5")
        self.assertTrue(a.show_fps)
        a.load_keys("demo", self.path)
        a._dispatch("F5")
        self.assertTrue(a.show_fps)             # F5 no longer toggles
        a._dispatch("F7")
        self.assertFalse(a.show_fps)
        a._dispatch("SHIFT_F12")
        self.assertFalse(a.uncapped)            # unbound by null
        a._dispatch("CTRL_X")                   # the legacy quit key
        self.assertFalse(a._running)

    def test_bad_entries_are_returned_not_fatal(self):
        self._write({"apps": {"demo": {"keys": {"app.fps": 5, "nope": "F5"}}}})
        a = _app()
        bad = a.load_keys("demo", self.path)
        self.assertEqual(sorted(b[0] for b in bad), ["app.fps", "nope"])
        a._dispatch("F12")
        self.assertTrue(a.show_fps)

    def test_save_keys_round_trip_keeps_the_rest_of_the_block(self):
        self._write({"theme": "mono", "apps": {"demo": {"other": 1}}})
        a = _app()
        a.config_name = "demo"
        a.keymap.bind("app.fps", "F9")
        a.keymap.bind("leaf.save", ["CTRL_K CTRL_W"], kind="Leaf")
        a.save_keys(path=self.path)
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["theme"], "mono")
        self.assertEqual(raw["apps"]["demo"], {
            "other": 1, "keys": {"app.fps": "F9", "Leaf:leaf.save": "CTRL_K CTRL_W"}})
        b = _app()
        b.load_keys("demo", self.path)
        b._dispatch("F9")
        self.assertTrue(b.show_fps)
        b.keymap.reset()
        b.save_keys(path=self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["apps"]["demo"], {"other": 1})

    def test_no_name_is_an_error(self):
        with self.assertRaises(ValueError):
            _app().load_keys()


class Chords(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _app(self):
        a = _app()
        self.hits = []
        a.actions.add("app.save_all", lambda t, app: self.hits.append("all"),
                      keys="CTRL_K s", label="Save all")
        a.actions.add("app.deep", lambda t, app: self.hits.append("deep"),
                      keys="CTRL_K CTRL_L F2", label="Deep")
        self.leaf = a.add(Leaf())
        return a

    def test_a_chord_runs_an_action(self):
        a = self._app()
        a._dispatch("CTRL_K")
        self.assertTrue(a._chord)
        self.assertEqual(a.keymap.pending, ("CTRL_K",))
        self.assertIn("Ctrl+K", a._flash)       # shown in the status row
        self.assertEqual(self.hits, [])
        a._dispatch("s")
        self.assertEqual(self.hits, ["all"])
        self.assertFalse(a._chord)
        self.assertEqual(a._flash, "")
        self.assertEqual(self.leaf.log, [])

    def test_a_widget_chord_and_a_three_key_chord(self):
        a = self._app()
        a._dispatch("CTRL_K")
        a._dispatch("CTRL_S")
        self.assertEqual(self.leaf.log, ["save"])
        a._dispatch("CTRL_K")
        a._dispatch("CTRL_L")
        self.assertEqual(a.keymap.pending, ("CTRL_K", "CTRL_L"))
        a._dispatch("F2")
        self.assertEqual(self.hits, ["deep"])
        self.assertEqual(a.keymap.pending, ())

    def test_a_key_that_completes_nothing_cancels_and_is_dropped(self):
        a = self._app()
        a._dispatch("CTRL_K")
        a._dispatch("x")                        # "x" alone would reach the leaf
        self.assertEqual((self.hits, self.leaf.log), ([], []))
        self.assertFalse(a._chord)
        a._dispatch("x")
        self.assertEqual(self.leaf.log, ["x"])
        a._dispatch("CTRL_K")
        a._dispatch("ESCAPE")
        self.assertFalse(a._chord)

    def test_timeout_forgets_the_prefix(self):
        a = self._app()
        now = [50.0]
        a.keymap.clock = lambda: now[0]
        a._dispatch("CTRL_K")
        self.assertIsNotNone(a._chord_timer)
        now[0] += a.keymap.CHORD_TIMEOUT + 0.1
        a._dispatch("s")                        # too late: an ordinary "s"
        self.assertEqual(self.hits, [])
        self.assertFalse(a._chord)
        a._dispatch("CTRL_K")
        a._chord_timeout()                      # what the timer calls
        self.assertFalse(a._chord)
        self.assertEqual(a.keymap.pending, ())
        self.assertEqual(a._flash, "")

    def test_mouse_and_focus_reports_do_not_cancel(self):
        a = self._app()
        a._dispatch("CTRL_K")
        a._dispatch(("MOUSE_MOVE", 1, 1, None))
        a._dispatch("FOCUS_OUT")
        self.assertTrue(a._chord)
        a._dispatch("s")
        self.assertEqual(self.hits, ["all"])


class Bubbling(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _app(self):
        a = _app()
        self.leaf = Leaf()
        self.inner = Box([self.leaf], "inner")
        self.outer = Box([self.inner], "outer")
        a.add(self.outer)
        a.repaint()
        self.assertTrue(a._focus_widget(self.leaf))
        return a

    def test_focus_path(self):
        a = self._app()
        self.assertEqual(a.focus_path(), (self.leaf, self.inner, self.outer))
        self.assertEqual(a.path_of(self.outer), (self.outer,))
        self.assertEqual(a.path_of(self.inner), (self.inner, self.outer))
        stray = Leaf()
        self.assertEqual(a.path_of(stray), (stray,))
        self.assertEqual(a.path_of(None), ())
        self.assertIs(a.focus_path(), a.focus_path())       # kept

    def test_a_parent_action_gets_the_key_the_child_declined(self):
        a = self._app()
        a._dispatch("F8")
        self.assertEqual((self.inner.log, self.outer.log), (["close"], []))

    def test_the_child_wins_then_the_innermost_parent(self):
        a = self._app()
        a._dispatch("F6")                       # leaf.poke
        self.assertEqual((self.leaf.log, self.inner.log), (["poke"], []))
        a._dispatch("x")                        # the leaf types it
        self.assertEqual((self.leaf.log, self.inner.log), (["poke", "x"], []))
        a.keymap.unbind("leaf.poke")
        a._dispatch("F6")                       # now the parent's box.poke
        self.assertEqual((self.inner.log, self.outer.log), (["poke"], []))

    def test_a_disabled_parent_action_does_not_consume(self):
        a = self._app()
        hits = []
        a.actions.add("app.last", lambda t, app: hits.append(1), keys="F7",
                      scope="fallback")
        a._dispatch("F7")
        self.assertEqual((self.inner.log, self.outer.log, hits), ([], [], [1]))

    def test_path_follows_a_focus_move(self):
        a = self._app()
        other = a.add(Button(2, 10, "other"))
        a._focus_widget(other)
        self.assertEqual(a.focus_path(), (other,))
        a._dispatch("F8")                       # no parent: nothing runs
        self.assertEqual(self.inner.log, [])

    def test_find_and_run_widget_actions(self):
        a = self._app()
        act, target = a.find_action("box.close")
        self.assertEqual((act.id, target), ("box.close", self.inner))
        self.assertTrue(a.run_action("box.close"))
        self.assertTrue(a.run_action("box.close", self.outer))
        self.assertEqual((self.inner.log, self.outer.log), (["close"], ["close"]))
        self.assertFalse(a.run_action("box.never"))
        self.assertEqual(a.find_action("no.such"), (None, None))
        self.assertEqual(a.action_keys("box.close"), ("F8", "x"))


class Surfaces(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_system_menu_is_generated_from_the_actions(self):
        a = _app(system_menu=True)
        items = a.system_menu_items()
        self.assertEqual([it.get("action_id") for it in items if not it.get("sep")],
                         [i for i in App.SYSTEM_MENU if i])
        self.assertEqual(sum(1 for it in items if it.get("sep")), 2)
        fps = [it for it in items if it.get("action_id") == "app.fps"][0]
        self.assertEqual((fps["label"], fps["hint"], fps["checked"]),
                         ("&FPS counter  F12", "off", False))
        a.quit_key = "CTRL_X"
        a.tooltip_key = "F5"
        labels = [it["label"] for it in a.system_menu_items() if not it.get("sep")]
        self.assertEqual(labels[0], "&Help  F5")
        self.assertEqual(labels[-1], "&Quit  Ctrl+Q")

    def test_menu_item_naming_an_action(self):
        a = _app()
        hits = []
        on = [True]
        a.actions.add("app.save", lambda t, app: hits.append(1), keys="CTRL_S",
                      label="&Save", enabled=lambda t, app: on[0])
        plain = {"label": "&Plain", "action": lambda app: hits.append("plain")}
        items = [{"action": "app.save"}, {"sep": True}, plain,
                 {"action": "app.fps", "label": "Frames"}, {"action": "no.such"}]
        out = a.menu_items(items)
        self.assertEqual(out[0]["label"], "&Save  Ctrl+S")
        self.assertNotIn("disabled", out[0])
        out[0]["action"](a)
        self.assertEqual(hits, [1])
        self.assertIs(out[2], plain)            # untouched
        self.assertEqual((out[3]["label"], out[3]["hint"]), ("Frames", "off"))
        self.assertTrue(out[4]["disabled"])
        on[0] = False
        self.assertTrue(a.menu_items(items)[0]["disabled"])
        same = [plain, {"sep": True}]
        self.assertIs(a.menu_items(same), same)  # no action ids: as before

    def test_the_menu_bar_runs_an_action_item(self):
        a = _app(system_menu=False)
        hits = []
        a.actions.add("app.save", lambda t, app: hits.append(1), keys="CTRL_S",
                      label="&Save")
        a.menubar = [("&File", [{"action": "app.save"}])]
        a.repaint()
        fed = _script(a, ["ENTER"])
        a._dispatch("F10")
        self.assertEqual((hits, fed), ([1], ["ENTER"]))

    def test_action_items(self):
        a = _app()
        items = menus.action_items(a, ["app.theme", None, "app.quit", "-",
                                       {"label": "x"}, {"action": "app.about"}])
        self.assertEqual([it.get("label", "-") for it in items],
                         ["&Theme…", "-", "&Quit  Ctrl+Q", "-", "x", "&About"])

    def test_a_widget_action_in_a_menu_needs_the_widget_in_the_focus_path(self):
        a = _app()
        leaf = a.add(Leaf())
        btn = a.add(Button(2, 5, "b"))
        item = menus.action_item(a, "leaf.poke")
        self.assertEqual(item["label"], "Poke  F6")
        self.assertNotIn("disabled", item)
        item["action"](a)
        self.assertEqual(leaf.log, ["poke"])
        a._focus_widget(btn)
        self.assertTrue(menus.action_item(a, "leaf.poke")["disabled"])

    def test_hotkey_bar_from_actions(self):
        a = _app()
        bar = HotkeyBar.from_actions(a, ["app.help", "app.menu", "app.theme",
                                         ("F5", "Run"), "app.quit", "no.such"])
        self.assertEqual(bar.keys, [("F1", "Help"), ("F10", "Menu bar"), ("F5", "Run"),
                                    ("Ctrl+Q", "Quit")])
        self.assertEqual(bar.action_ids, ["app.help", "app.menu", None, "app.quit"])
        self.assertEqual(bar.action_at(2, 80), "app.help")
        self.assertIsNone(bar.action_at(79, 80))

    def test_app_hotkeys_accepts_ids_and_follows_a_rebind(self):
        a = _app()
        a.chrome = "hotkeys"
        a.hotkeys = ["app.help", "app.fps", ("F5", "Run")]
        a.repaint()
        row = a.screen.row_text(ROWS - 1) if hasattr(a.screen, "row_text") else None
        if row is None:
            n = a.screen.cols
            row = "".join(a.screen.ch[(ROWS - 1) * n:(ROWS) * n])
        self.assertIn("F1 Help", row)
        self.assertIn("F12 FPS counter", row)
        self.assertIn("F5 Run", row)
        a.keymap.bind("app.fps", "CTRL_K")
        a.repaint()
        n = a.screen.cols
        row = "".join(a.screen.ch[(ROWS - 1) * n:(ROWS) * n])
        self.assertIn("Ctrl+K FPS counter", row)

    def test_palette_lists_enabled_actions_only(self):
        a = _app()
        on = [False]
        a.actions.add("app.save", lambda t, app: None, keys="CTRL_S", label="&Save…",
                      enabled=lambda t, app: on[0])
        leaf = Leaf()
        box = a.add(Box([leaf]))
        a.repaint()
        a._focus_widget(leaf)
        cmds = a.palette_commands()
        labels = [c[0] for c in cmds]
        self.assertNotIn("Save", labels)
        self.assertNotIn("Box: Box.never", labels)
        self.assertFalse(any("never" in l.lower() for l in labels))
        self.assertIn("Leaf: Poke", labels)
        self.assertIn("Box: Close box", labels)
        self.assertIn("Quit", labels)
        self.assertNotIn("Command palette", labels)
        self.assertLess(labels.index("Leaf: Poke"), labels.index("Quit"))
        keys = dict((c[0], c[2]) for c in cmds)
        self.assertEqual(keys["Quit"], "Ctrl+Q, Ctrl+C")
        self.assertEqual(keys["Box: Close box"], "F8, x")
        on[0] = True
        self.assertIn("Save", [c[0] for c in a.palette_commands()])
        # a widget action of a widget outside the focus path is not offered
        a._focus_widget(a.add(Button(2, 10, "b")))
        self.assertFalse(any(l.startswith("Leaf:") for l in
                             [c[0] for c in a.palette_commands()]))
        self.assertEqual(box.log, [])

    def test_palette_without_arguments_runs_the_pick(self):
        a = _app()
        hits = []
        a.actions.add("app.zzz", lambda t, app: hits.append(1), label="Zzzunique")
        fed = _script(a, list("zzzu") + ["ENTER"])
        a.command_palette()
        self.assertEqual(hits, [1])
        self.assertEqual(fed[-1], "ENTER")

    def test_ctrl_shift_p_opens_the_palette(self):
        a = _app()
        opened = []
        a.command_palette = lambda commands=None, title=None: opened.append(commands)
        a.add(TextInput(2, 2, w=10))
        a._dispatch("CTRL_SHIFT_P")
        self.assertEqual(opened, [None])
        a.keymap.bind("app.palette", "F3")
        a._dispatch("CTRL_SHIFT_P")
        a._dispatch("F3")
        self.assertEqual(len(opened), 2)

    def test_alt_x_opens_the_palette_unless_an_accelerator_has_it(self):
        a = _app()
        opened = []
        a.command_palette = lambda commands=None, title=None: opened.append(commands)
        a.add(TextInput(2, 2, w=10))
        a._dispatch("ALT_x")
        self.assertEqual(opened, [None])
        a.menubar = [("E&xtra", [{"label": "One", "action": lambda app: None}])]
        ran = []
        a._run_menubar = lambda i: ran.append(i)
        a._dispatch("ALT_x")
        self.assertEqual((len(opened), ran), (1, [1]))      # after the system menu

    def test_help_keys_lists_actions_the_focused_widget_first(self):
        a = _app()
        leaf = Leaf()
        a.add(Box([leaf]))
        a.repaint()
        a._focus_widget(leaf)
        lines = a.help_keys()
        self.assertIn("F6  Poke", lines)
        self.assertIn("Ctrl+K Ctrl+S  Save leaf", lines)
        self.assertIn("F8, x  Close box", lines)
        self.assertIn("Ctrl+Q, Ctrl+C  Quit", lines)
        self.assertIn("F12  FPS counter", lines)
        self.assertIn("Leaf:", lines)
        self.assertIn("Application:", lines)
        self.assertLess(lines.index("Leaf:"), lines.index("Box:"))
        self.assertLess(lines.index("Box:"), lines.index("Application:"))
        self.assertFalse(any("Theme" in l for l in lines))  # no key: not listed
        a.keymap.bind("app.fps", "CTRL_K")
        self.assertIn("Ctrl+K  FPS counter", a.help_keys())

    def test_key_text_is_the_actions_one(self):
        self.assertEqual(App.key_text("CTRL_SHIFT_K"), "Ctrl+Shift+K")
        self.assertEqual(App.key_text("CTRL_K CTRL_S"), "Ctrl+K Ctrl+S")
        self.assertEqual(App.key_text(None), "")
        self.assertIs(A.key_text, A.key_text)


if __name__ == "__main__":
    unittest.main()

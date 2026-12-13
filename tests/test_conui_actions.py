"""console_ui.actions: Action, ActionRegistry, widget_action,
Keymap (layers, chords, conflicts, unreachable, overrides)."""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import actions as A  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.actions import Action, ActionRegistry, Keymap, widget_action  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Lst(Widget):
    kind = "lst"

    def __init__(self):
        super().__init__(0, 0, 10, 5)
        self.sel = 0
        self.log = []

    @widget_action("list.down", keys=("DOWN",))
    def act_down(self, app):
        if self.sel >= 3:
            return False
        self.sel += 1

    @widget_action("list.up", keys=("UP",), label="Go up")
    def act_up(self, app):
        if self.sel <= 0:
            return False
        self.sel -= 1

    @widget_action("list.activate", keys=("ENTER", " "))
    def act_activate(self, app):
        self.log.append("activate")

    @widget_action("list.save", keys=("CTRL_K CTRL_S",))
    def act_save(self, app):
        self.log.append("save")

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if isinstance(key, str) and len(key) == 1:
            self.log.append("typed " + key)
            return True
        return False


class SubLst(Lst):
    kind = "sublst"

    def act_down(self, app):            # overrides the method, same action
        self.sel += 2

    @widget_action("list.top", keys=("HOME",), enabled=lambda w, a: w.sel > 0)
    def act_top(self, app):
        self.sel = 0


class NoUp(SubLst):
    act_up = None                       # removes list.up


class FakeApp:
    """An app double with a keymap and the chord entry points."""

    def __init__(self, keymap):
        self.keymap = keymap

    def _chord_begin(self, seq):
        self.keymap.begin(seq)
        return True


class KeyStrings(unittest.TestCase):
    def test_valid_keys(self):
        for k in ("F5", "CTRL_K", "ALT_x", "a", "?", " ", "CTRL_SHIFT_RIGHT", "BACKTAB",
                  "CTRL_K CTRL_S", "CTRL_K CTRL_S F2", "CTRL_[", "SHIFT_F12", "PGDN"):
            self.assertTrue(A.valid_key(k), k)

    def test_invalid_keys(self):
        for k in ("", None, 5, "ab", "CTRL_", "f5", "A B C D", "CTRL_K  CTRL_S", "F5 ",
                  "CTRL_K \t"):
            self.assertFalse(A.valid_key(k), repr(k))

    def test_split_and_normalise(self):
        self.assertEqual(A.split_keys("CTRL_K CTRL_S"), ("CTRL_K", "CTRL_S"))
        self.assertEqual(A.split_keys(" "), (" ",))
        self.assertEqual(A.check_key("SHIFT_TAB"), "BACKTAB")
        with self.assertRaises(ValueError):
            A.check_key("nope")

    def test_key_text(self):
        self.assertEqual(A.key_text("CTRL_SHIFT_K"), "Ctrl+Shift+K")
        self.assertEqual(A.key_text("F12"), "F12")
        self.assertEqual(A.key_text("CTRL_K CTRL_S"), "Ctrl+K Ctrl+S")
        self.assertEqual(A.key_text(" "), "Space")
        self.assertEqual(A.key_text(None), "")

    def test_ids(self):
        self.assertTrue(A.valid_id("app.quit"))
        self.assertTrue(A.valid_id("text.word_left"))
        for bad in ("quit", "App.quit", "app.", "app..x", "app quit", 3):
            self.assertFalse(A.valid_id(bad), repr(bad))


class ActionObject(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_fields_and_validation(self):
        a = Action("app.save", lambda t, app: None, keys="CTRL_S", label="&Save…")
        self.assertEqual(a.keys, ("CTRL_S",))
        self.assertEqual(a.group, "app")
        self.assertEqual(a.scope, "global")
        self.assertEqual(a.menu_label(), "&Save…")
        self.assertEqual(a.title(), "Save")
        with self.assertRaises(ValueError):
            Action("save")
        with self.assertRaises(ValueError):
            Action("app.save", scope="page")
        with self.assertRaises(ValueError):
            Action("app.save", keys=("not a key",))

    def test_label_from_the_table_or_the_id(self):
        self.assertEqual(Action("list.page_down").title(), "Page down")
        self.assertEqual(Action("x.y", label="@dialog.ok").title(), i18n.t("dialog.ok"))

    def test_run_respects_enabled_and_false(self):
        hits = []
        a = Action("app.x", lambda t, app: hits.append(1))
        self.assertTrue(a.run(None, None))
        b = Action("app.y", lambda t, app: False)
        self.assertFalse(b.run(None, None))
        c = Action("app.z", lambda t, app: hits.append(2), enabled=lambda t, app: False)
        self.assertFalse(c.run(None, None))
        self.assertEqual(hits, [1])
        self.assertIsNone(a.is_checked(None, None))
        self.assertTrue(Action("app.c", checked=lambda t, app: 1).is_checked(None, None))

    def test_copy(self):
        a = Action("app.x", keys="F5", priority=30)
        b = a.copy(keys=("F6",))
        self.assertEqual((b.id, b.keys, b.priority, a.keys), ("app.x", ("F6",), 30, ("F5",)))


class Registry(unittest.TestCase):
    def test_add_get_remove_iterate(self):
        r = ActionRegistry()
        seen = []
        r.on_change.append(lambda: seen.append(r.version))
        q = r.add("app.quit", lambda t, a: None, keys="CTRL_Q", priority=20)
        r.add(Action("app.help", scope="fallback", keys=("F1", "?")))
        r.add("app.copy", keys="CTRL_INSERT", priority=30)
        r.add("app.macro", priority=10)
        self.assertIs(r.get("app.quit"), q)
        self.assertIn("app.help", r)
        self.assertNotIn("app.nope", r)
        self.assertEqual([a.id for a in r], ["app.macro", "app.quit", "app.copy", "app.help"])
        self.assertEqual([a.id for a in r.by_scope("fallback")], ["app.help"])
        self.assertTrue(r.remove("app.copy"))
        self.assertFalse(r.remove("app.copy"))
        self.assertEqual(len(r), 3)
        self.assertEqual(seen, [1, 2, 3, 4, 5])

    def test_replacing_an_id(self):
        r = ActionRegistry()
        r.add("app.x", keys="F5")
        r.add("app.x", keys="F6")
        self.assertEqual(r.get("app.x").keys, ("F6",))
        self.assertEqual(len(r), 1)

    def test_class_actions_through_the_mro(self):
        r = ActionRegistry()
        self.assertEqual([a.id for a in r.for_class(Lst)],
                         ["list.down", "list.up", "list.activate", "list.save"])
        self.assertEqual([a.id for a in r.for_class(SubLst)],
                         ["list.down", "list.up", "list.activate", "list.save", "list.top"])
        # the subclass's method is what the inherited action runs
        self.assertIs(r.get("list.down", SubLst).handler, SubLst.act_down)
        self.assertIs(r.get("list.down", Lst).handler, Lst.act_down)
        # name = None removes
        self.assertNotIn("list.up", [a.id for a in r.for_class(NoUp)])
        self.assertIn(Lst, A.WIDGET_CLASSES)
        self.assertIn(SubLst, A.WIDGET_CLASSES)     # declares list.top
        self.assertNotIn(NoUp, A.WIDGET_CLASSES)    # declares nothing itself
        self.assertEqual([a.id for a in Lst.key_actions()],
                         ["list.down", "list.up", "list.activate", "list.save"])

    def test_widget_action_added_for_a_kind(self):
        r = ActionRegistry()
        with self.assertRaises(ValueError):
            r.add("list.export", scope="widget")
        ex = r.add("list.export", lambda w, a: w.log.append("export"), keys="F5",
                   scope="widget", kind=Lst)
        self.assertIs(r.get("list.export", SubLst), ex)
        self.assertIs(r.get("list.export"), ex)
        self.assertNotIn("list.export", [a.id for a in ActionRegistry().for_class(Lst)])
        self.assertIn(Lst, r.known_classes())
        km = Keymap(r)
        w = SubLst()
        self.assertTrue(w.run_key_action("F5", FakeApp(km)))
        self.assertEqual(w.log, ["export"])
        self.assertFalse(w.run_key_action("F5"))    # no app: class defaults only

    def test_groups_and_all(self):
        r = ActionRegistry()
        r.add("app.quit")
        r.add("focus.next")
        ids = [a.id for a in r.all([Lst])]
        self.assertEqual(ids[:2], ["app.quit", "focus.next"])
        self.assertIn("list.down", ids)
        groups = dict(r.groups(r.all([Lst])))
        self.assertEqual([a.id for a in groups["app"]], ["app.quit"])
        self.assertEqual(len(groups["list"]), 4)

    def test_decorator_validates(self):
        with self.assertRaises(ValueError):
            widget_action("down")
        with self.assertRaises(ValueError):
            widget_action("list.down", keys=("bad key name",))


class WidgetDispatch(unittest.TestCase):
    def test_defaults_without_an_app(self):
        w = Lst()
        self.assertTrue(w.on_key("DOWN", None))
        self.assertEqual(w.sel, 1)
        self.assertTrue(w.on_key("UP", None))
        self.assertFalse(w.on_key("UP", None))      # at the top: handler said False
        self.assertTrue(w.on_key(" ", None))
        self.assertEqual(w.log, ["activate"])
        self.assertTrue(w.on_key("x", None))        # typing is left in on_key
        self.assertFalse(w.on_key("F9", None))
        self.assertFalse(w.on_key("CTRL_K", None))  # a chord needs an app

    def test_an_app_double_without_a_keymap(self):
        w = Lst()
        self.assertTrue(w.on_key("DOWN", object()))
        self.assertEqual(w.sel, 1)

    def test_enabled_predicate(self):
        w = SubLst()
        self.assertFalse(w.run_key_action("HOME"))  # sel == 0: disabled, not consumed
        w.on_key("DOWN", None)
        self.assertEqual(w.sel, 2)                  # the override ran
        self.assertTrue(w.run_key_action("HOME"))
        self.assertEqual(w.sel, 0)

    def test_overrides_null_and_kind(self):
        km = Keymap()
        app = FakeApp(km)
        self.assertEqual(km.load_overrides({
            "list.down": "j", "list.up": None, "SubLst:list.down": ["n", "CTRL_N"],
            "lst:list.activate": "F2"}), [])
        a, b = Lst(), SubLst()
        self.assertFalse(a.run_key_action("DOWN", app))     # the old key is free
        self.assertTrue(a.run_key_action("j", app))
        self.assertEqual(a.sel, 1)
        self.assertFalse(a.run_key_action("UP", app))       # unbound
        self.assertEqual(a.sel, 1)
        self.assertFalse(b.run_key_action("j", app))        # kind override wins
        self.assertTrue(b.run_key_action("CTRL_N", app))
        self.assertTrue(a.run_key_action("F2", app))        # by ``kind`` string,
        self.assertTrue(b.run_key_action("F2", app))        # inherited
        self.assertEqual(km.keys_for("list.down", Lst), ("j",))
        self.assertEqual(km.keys_for("list.down", SubLst), ("n", "CTRL_N"))
        self.assertEqual(km.keys_for("list.up"), ())
        self.assertEqual(km.default_keys("list.up"), ("UP",))
        self.assertEqual(km.overrides(), {
            "list.down": "j", "list.up": None, "SubLst:list.down": ["n", "CTRL_N"],
            "lst:list.activate": "F2"})
        km.reset("list.up")
        self.assertTrue(a.run_key_action("UP", app))
        km.reset()
        self.assertTrue(a.run_key_action("DOWN", app))
        self.assertEqual(km.overrides(), {})

    def test_bad_overrides_are_reported_and_ignored(self):
        km = Keymap()
        bad = km.load_overrides({"list.down": 5, "nodots": "F5", "list.up": "no such key",
                                 "list.activate": ["F2", 3], ":list.save": "F3",
                                 "later.action": "F9"})
        self.assertEqual(sorted(b[0] for b in bad),
                         [":list.save", "list.activate", "list.down", "list.up", "nodots"])
        self.assertEqual(km.overrides(), {"later.action": "F9"})
        self.assertEqual(km.load_overrides(["x"]), [("", ["x"], "not a table")])

    def test_bind_and_version(self):
        km = Keymap()
        v = km.version
        km.bind("list.down", "j")
        self.assertGreater(km.version, v)
        self.assertTrue(km.is_overridden("list.down"))
        v = km.version
        km.bind("list.down", "j")
        self.assertEqual(km.version, v)             # no change, no bump
        km.unbind("list.down", kind="SubLst")
        self.assertEqual(km.keys_for("list.down", SubLst), ())
        self.assertEqual(km.keys_for("list.down", Lst), ("j",))
        with self.assertRaises(ValueError):
            km.bind("list.down", "bad key name")


class Layers(unittest.TestCase):
    def _km(self):
        r = ActionRegistry()
        r.add("app.quit", keys=("CTRL_Q", "CTRL_C"), priority=20)
        r.add("app.fps", keys="F12")
        r.add("app.help", keys=("F1", "?"), scope="fallback")
        return Keymap(r)

    def test_defaults_legacy_user(self):
        km = self._km()
        self.assertEqual(km.keys_for("app.fps"), ("F12",))
        km.set_legacy({"app.fps": "CTRL_K", "app.quit": ("CTRL_Q", "CTRL_C", "CTRL_X")})
        self.assertEqual(km.keys_for("app.fps"), ("CTRL_K",))
        self.assertEqual([a.id for a in km.resolve("global", None, "CTRL_X")], ["app.quit"])
        self.assertEqual(km.resolve("global", None, "F12"), [])
        km.load_overrides({"app.fps": "F9"})
        self.assertEqual(km.keys_for("app.fps"), ("F9",))
        self.assertEqual(km.default_keys("app.fps"), ("CTRL_K",))
        km.set_legacy({"app.fps": None})
        self.assertEqual(km.keys_for("app.fps"), ("F9",))
        km.reset()
        self.assertEqual(km.keys_for("app.fps"), ())
        km.set_legacy({})
        self.assertEqual(km.keys_for("app.fps"), ("F12",))

    def test_tables_follow_registry_changes(self):
        km = self._km()
        self.assertEqual(km.resolve("global", None, "F5"), [])
        km.registry.add("app.reload", keys="F5")
        self.assertEqual([a.id for a in km.resolve("global", None, "F5")], ["app.reload"])
        km.registry.remove("app.reload")
        self.assertEqual(km.resolve("global", None, "F5"), [])

    def test_priority_orders_one_key(self):
        km = self._km()
        km.registry.add("app.first", keys="F12", priority=10)
        self.assertEqual([a.id for a in km.resolve("global", None, "F12")],
                         ["app.first", "app.fps"])
        self.assertEqual([a.id for a in km.resolve("fallback", None, "?")], ["app.help"])
        self.assertEqual(km.ids_for("global", "F12"), ("app.first", "app.fps"))
        self.assertEqual(km.ids_for(Lst, "DOWN"), ("list.down",))
        self.assertEqual(km.ids_for(Lst, "CTRL_K"), ())      # a chord prefix only
        self.assertEqual(km.ids_for(Lst, "F9"), ())


class Chords(unittest.TestCase):
    def test_table_holds_prefix_and_full_chord(self):
        km = Keymap()
        self.assertTrue(km.is_prefix("widget", Lst, "CTRL_K"))
        self.assertFalse(km.is_prefix("widget", Lst, "DOWN"))
        self.assertEqual(km.resolve("widget", Lst, "CTRL_K"), [])
        self.assertEqual([a.id for a in km.resolve("widget", Lst, "CTRL_K CTRL_S")],
                         ["list.save"])

    def test_complete(self):
        km = Keymap()
        app = FakeApp(km)
        w = Lst()
        self.assertTrue(w.on_key("CTRL_K", app))    # prefix: consumed, pending
        self.assertEqual(km.pending, ("CTRL_K",))
        acts = km.resolve("widget", Lst, " ".join(km.pending + ("CTRL_S",)))
        km.cancel()
        self.assertTrue(acts[0].run(w, app))
        self.assertEqual(w.log, ["save"])
        self.assertEqual(km.pending, ())

    def test_cancel_by_a_key_that_completes_nothing(self):
        km = Keymap()
        app = FakeApp(km)
        w = Lst()
        w.on_key("CTRL_K", app)
        self.assertEqual(km.resolve("widget", Lst, "CTRL_K x"), [])
        self.assertFalse(km.is_prefix("widget", Lst, "CTRL_K x"))
        km.cancel()
        self.assertEqual(km.pending, ())

    def test_timeout(self):
        now = [100.0]
        km = Keymap(clock=lambda: now[0])
        km.begin(("CTRL_K",))
        self.assertFalse(km.expired())
        now[0] += km.CHORD_TIMEOUT / 2
        self.assertFalse(km.expired())
        now[0] += km.CHORD_TIMEOUT
        self.assertTrue(km.expired())
        km.cancel()
        self.assertFalse(km.expired())

    def test_three_keys(self):
        r = ActionRegistry()
        r.add("app.deep", keys="CTRL_K CTRL_L F2")
        km = Keymap(r)
        self.assertTrue(km.is_prefix("global", None, "CTRL_K"))
        self.assertTrue(km.is_prefix("global", None, "CTRL_K CTRL_L"))
        self.assertEqual([a.id for a in km.resolve("global", None, "CTRL_K CTRL_L F2")],
                         ["app.deep"])
        with self.assertRaises(ValueError):
            r.add("app.deeper", keys="F1 F2 F3 F4")


class Reports(unittest.TestCase):
    def test_conflicts(self):
        r = ActionRegistry()
        r.add("app.a", keys="F5")
        r.add("app.b", keys="F6")
        r.add("app.help", keys="F5", scope="fallback")      # other scope: no conflict
        km = Keymap(r)
        self.assertEqual(km.conflicts(classes=[Lst]), [])
        km.bind("app.b", "F5")
        self.assertEqual(km.conflicts(classes=[]), [("F5", "global", None, ("app.a", "app.b"))])
        km.reset()
        km.bind("list.up", "DOWN")
        self.assertEqual(km.conflicts(classes=[Lst]),
                         [("DOWN", "widget", Lst, ("list.down", "list.up"))])
        # one entry for the id pair, not one per class that has it
        self.assertEqual(len(km.conflicts(classes=[Lst, SubLst])), 1)
        km.reset()
        km.bind("list.up", "DOWN", kind="SubLst")           # only there
        got = km.conflicts(classes=[Lst, SubLst])
        self.assertEqual([(c[0], c[2]) for c in got], [("DOWN", SubLst)])

    def test_a_binding_on_a_chord_prefix_is_a_conflict(self):
        km = Keymap()
        km.bind("list.up", "CTRL_K")
        self.assertEqual(km.conflicts(classes=[Lst]),
                         [("CTRL_K", "widget", Lst, ("list.up", "list.save"))])

    def test_unreachable(self):
        r = ActionRegistry()
        r.add("app.palette", keys="CTRL_SHIFT_P")
        r.add("app.ok", keys=("F5", "CTRL_K", "ALT_x", "CTRL_RIGHT", "SHIFT_F12"))
        r.add("app.tab", keys="CTRL_I")
        r.add("app.sym", keys="CTRL_1")
        km = Keymap(r)
        self.assertEqual(km.unreachable("linux", classes=[]),
                         [("CTRL_1", ("app.sym",)), ("CTRL_I", ("app.tab",)),
                          ("CTRL_SHIFT_P", ("app.palette",))])
        self.assertEqual(km.unreachable("win32", classes=[]),
                         [("CTRL_1", ("app.sym",)), ("CTRL_SHIFT_P", ("app.palette",))])
        self.assertIsInstance(km.unreachable(classes=[]), list)


class Headless(unittest.TestCase):
    def test_import_loads_no_ui_module(self):
        code = ("import sys, json\nimport console_ui.actions\n"
                "print(json.dumps(sorted(m for m in sys.modules "
                "if m.startswith('console_ui'))))")
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout),
                         ["console_ui", "console_ui._lazy", "console_ui.actions",
                          "console_ui.i18n"])

    def test_forget_rebuilds(self):
        class Tmp(Widget):
            @widget_action("tmp.go", keys="F5")
            def go(self, app):
                pass

        km = Keymap()
        self.assertEqual([a.id for a in km.resolve("widget", Tmp, "F5")], ["tmp.go"])

        def go2(self, app):
            pass
        go2._conui_action = dict(Tmp.go._conui_action, id="tmp.other")
        Tmp.other = go2
        A.forget(Tmp)
        self.assertEqual(sorted(a.id for a in km.resolve("widget", Tmp, "F5")),
                         ["tmp.go", "tmp.other"])
        A.WIDGET_CLASSES.remove(Tmp)


if __name__ == "__main__":
    unittest.main()

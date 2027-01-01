"""
Navigation of the demo (demo/nav.py): the menu bar made from the registry,
the command palette, F2, Alt+arrows, Alt+digits, Esc, the capture chain a
page hooks into, the Tour seam and the command line.

The registry is made in the test. Headless: nothing reaches a terminal.
"""
import contextlib
import importlib.util
import io
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Button, Label, parse_hotkey  # noqa: E402
from demo import nav, registry  # noqa: E402
from demo.app import DemoApp  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (100, 30)


def _page(text):
    class Throwaway(DemoPage):
        def content(self, app):
            x, y, _, _ = app.page_rect()
            return [Label(x + 2, y + 1, text + " content"), Button(x + 2, y + 3, "A button")]

    return Throwaway


def _registry(extra=()):
    return Registry([
        PageInfo("alpha", section="features", order=1, title="Alpha page",
                 blurb="The first throwaway", factory=_page("alpha")),
        PageInfo("beta", section="features", order=2, title="Beta page",
                 blurb="The second one", factory=_page("beta")),
        PageInfo("gamma", section="lab", order=1, title="Gamma trick",
                 blurb="A lab thing", factory=_page("gamma")),
    ] + list(extra))


def _build(page=None, static=True, reg=None):
    return demo.build(*SIZE, static=static, page=page,
                      registry=_registry() if reg is None else reg)


def _frame(app):
    return Harness(app, size=SIZE).frame()


def _where(app):
    return app.nav.current_id()


def _labels(items):
    return [parse_hotkey(it["label"])[0] for it in items if not it.get("sep")]


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        # the hints of a keyboard that delivers Alt+digit, whatever runs the test
        digits = mock.patch.object(nav, "DIGIT_KEYS", True)
        digits.start()
        self.addCleanup(digits.stop)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


# --------------------------------------------------------------------------- #
class MenuBarTests(_Base):
    def test_the_labels(self):
        app = _build()
        labels = [parse_hotkey(label)[0] for label, _ in app.menus()]
        self.assertEqual(labels, [App.SYSTEM_MENU_LABEL, "Features", "Use cases", "Lab", "Tour"])
        row = _frame(app).row(0)
        at = [row.find(label) for label in labels]
        self.assertTrue(all(a >= 0 for a in at), row)
        self.assertEqual(at, sorted(at))
        # Alt+letter opens each of them
        self.assertEqual([parse_hotkey(label)[2] for label, _ in app.menus()[1:]],
                         ["f", "u", "l", "t"])

    def test_section_menus_list_their_pages_then_home(self):
        app = _build()
        menus = dict((parse_hotkey(label)[0], items) for label, items in app.menus())
        self.assertEqual(_labels(menus["Features"]), ["Alpha page", "Beta page", "Home"])
        self.assertEqual(_labels(menus["Lab"]), ["Gamma trick", "Home"])
        self.assertEqual(_labels(menus["Use cases"]), [i18n.t("demo.nav.empty"), "Home"])
        self.assertTrue(menus["Use cases"][0]["disabled"])
        self.assertEqual(_labels(menus["Tour"]), ["Play", "Stop", "Record", "Half speed",
                                                  "Normal speed", "Double speed"])
        self.assertEqual(menus["Features"][-1]["hint"], "F2")
        # every item of a menu has its own accelerator
        for name in ("Features", "Lab", "Tour"):
            keys = [parse_hotkey(it["label"])[2] for it in menus[name] if not it.get("sep")]
            self.assertEqual(len(keys), len(set(keys)), name)
            self.assertTrue(all(keys), name)

    def test_alt_digit_hints_follow_the_current_section(self):
        app = _build()

        def hints(name):
            menus = dict((parse_hotkey(label)[0], items) for label, items in app.menus())
            return [it.get("hint") for it in menus[name] if not it.get("sep")]

        self.assertEqual(hints("Features"), ["Alt+1", "Alt+2", "F2"])     # Home: its highlight
        self.assertEqual(hints("Lab"), [None, "F2"])
        app.open("gamma")
        self.assertEqual(hints("Features"), [None, None, "F2"])
        self.assertEqual(hints("Lab"), ["Alt+1", "F2"])
        self.assertIs(app.menus()[1][1], app.menus()[1][1])               # built once per state

    def test_no_alt_digit_hint_where_the_keyboard_has_no_such_key(self):
        app = _build()
        with mock.patch.object(nav, "DIGIT_KEYS", False):
            hints = [it.get("hint") for it in app.menus()[1][1] if not it.get("sep")]
            self.assertEqual(hints, [None, None, "F2"])
            self.assertEqual([c[2] for c in app.nav.commands()], ["F2", "", "", ""])
        self.assertEqual(app.menus()[1][1][0].get("hint"), "Alt+1")

    def test_only_nine_pages_get_a_digit(self):
        many = [PageInfo("p%02d" % n, section="usecases", order=n, title="Page %d" % n,
                         blurb="b", factory=_page("p%d" % n)) for n in range(11)]
        app = _build(page="p00", reg=_registry(many))
        items = app.menus()[2][1]
        self.assertEqual([it.get("hint") for it in items[:11]],
                         ["Alt+%d" % n for n in range(1, 10)] + [None, None])

    def test_a_menu_item_opens_its_page(self):
        app = _build()
        frames = Harness(app, size=SIZE).run([["F10"], ["RIGHT", "DOWN"], ["ENTER"]], max_ticks=2)
        self.assertIsNotNone(frames[0].find("Beta page"))                 # the open menu
        self.assertEqual(_where(app), "beta")
        self.assertIsNotNone(frames[-1].find("beta content"))

    def test_an_empty_section_menu_opens_and_closes(self):
        app = _build(reg=Registry([]))
        frames = Harness(app, size=SIZE).run([["ALT_u"], ["ESCAPE"]], max_ticks=2)
        self.assertIsNotNone(frames[0].find(i18n.t("demo.nav.empty")))
        self.assertEqual(_where(app), "home")

    def test_the_status_row_names_the_nav_keys(self):
        app = _build(page="alpha")
        row = _frame(app).row(SIZE[1] - 1)
        self.assertIn(i18n.t("demo.nav.status"), row)
        self.assertEqual(app.STATUS_KEYS, i18n.t("demo.nav.status"))
        self.assertIsNone(DemoApp(cols=40, rows=10).STATUS_KEYS)          # no nav: the stock keys


# --------------------------------------------------------------------------- #
class KeyTests(_Base):
    def test_ctrl_p_lists_home_and_every_page(self):
        app = _build()
        frames = Harness(app, size=SIZE).run([["CTRL_P"]], max_ticks=2)
        box = frames[0]
        self.assertIsNotNone(box.find(i18n.t("demo.nav.palette.title")))
        for text in (i18n.t("demo.nav.palette.home"), "Alpha page", "Beta page", "Gamma trick"):
            self.assertIsNotNone(box.find(text), text)
        self.assertEqual([c[0] for c in app.nav.commands()],
                         ["Home", "Alpha page  ·  Features", "Beta page  ·  Features",
                          "Gamma trick  ·  Lab"])
        self.assertEqual([c[2] for c in app.nav.commands()], ["F2", "Alt+1", "Alt+2", ""])

    def test_ctrl_p_goes_to_the_picked_page(self):
        app = _build()
        Harness(app, size=SIZE).run([["CTRL_P"], ["g", "a", "m"], ["ENTER"]], max_ticks=2)
        self.assertEqual(_where(app), "gamma")
        Harness(app, size=SIZE).run([["CTRL_P"], ["h", "o", "m", "e"], ["ENTER"]], max_ticks=2)
        self.assertEqual(_where(app), "home")
        Harness(app, size=SIZE).run([["CTRL_P"], ["ESCAPE"]], max_ticks=2)
        self.assertEqual(_where(app), "home")

    def test_f2_goes_home(self):
        app = _build(page="gamma")
        app._dispatch("F2")
        self.assertEqual(_where(app), "home")
        app._dispatch("F2")                                               # already there
        self.assertEqual(_where(app), "home")

    def test_alt_arrows_step_through_the_registry_order(self):
        app = _build()
        seen = []
        for _ in range(5):
            app._dispatch("ALT_RIGHT")
            seen.append(_where(app))
        self.assertEqual(seen, ["alpha", "beta", "gamma", "home", "alpha"])
        seen = []
        for _ in range(3):
            app._dispatch("ALT_LEFT")
            seen.append(_where(app))
        self.assertEqual(seen, ["home", "gamma", "beta"])
        self.assertEqual(app.nav.ring(), ["home", "alpha", "beta", "gamma"])

    def test_the_key_names_both_keyboards_emit(self):
        from console_ui import keyboard
        from console_ui.keynames import modified
        self.assertEqual(modified("LEFT", alt=True), "ALT_LEFT")          # the Windows console
        self.assertEqual(modified("RIGHT", alt=True), "ALT_RIGHT")
        self.assertEqual(keyboard._csi_event("1;3", "D"), "ALT_LEFT")     # xterm: ESC [ 1;3 D
        self.assertEqual(keyboard._csi_event("1;3", "C"), "ALT_RIGHT")

    def test_alt_digits_open_pages_of_the_current_section(self):
        app = _build()
        app._dispatch("ALT_2")                                            # Home: features
        self.assertEqual(_where(app), "beta")
        app._dispatch("ALT_1")
        self.assertEqual(_where(app), "alpha")
        app.open("gamma")
        app._dispatch("ALT_1")                                            # lab has one page
        self.assertEqual(_where(app), "gamma")
        self.assertEqual(app.nav.capture(app, "ALT_2"), "ALT_2")          # no such page: passed on
        self.assertEqual(_where(app), "gamma")
        app._dispatch("F2")
        app._dispatch("RIGHT")                                            # the highlight to Lab
        app._dispatch("ALT_1")
        self.assertEqual(_where(app), "gamma")

    def test_esc_goes_back_and_home_is_the_root(self):
        app = _build()
        for key in ("ALT_RIGHT", "ALT_RIGHT", "ALT_RIGHT"):
            app._dispatch(key)
        seen = []
        for _ in range(5):
            app._dispatch("ESCAPE")
            seen.append(_where(app))
        self.assertEqual(seen, ["beta", "alpha", "home", "home", "home"])
        self.assertTrue(app.nav.escape())                                 # consumed, even there
        # a page opened directly, with no history behind it, still leads Home
        fresh = _build()
        fresh.pm.goto(fresh.page("beta"), remember=False)
        fresh._dispatch("ESCAPE")
        self.assertEqual(_where(fresh), "home")

    def test_esc_never_quits(self):
        app = _build(page="alpha")
        frames = Harness(app, size=SIZE).run([["ESCAPE"], ["ESCAPE"], ["ESCAPE"], ["TAB"]])
        self.assertEqual(len(frames), 5)                                  # every batch ran
        self.assertEqual(_where(app), "home")

    def test_a_page_may_take_esc_first(self):
        class Closing(DemoPage):
            open_panel = True

            def content(self, app):
                return [Label(2, 2, "closing")]

            def escape(self, app):
                was, self.open_panel = self.open_panel, False
                return was

        reg = Registry([PageInfo("closing", section="lab", title="Closing", blurb="b",
                                 factory=Closing)])
        app = _build(page="closing", reg=reg)
        app._dispatch("ESCAPE")
        self.assertEqual(_where(app), "closing")                          # it closed its panel
        app._dispatch("ESCAPE")
        self.assertEqual(_where(app), "home")

    def test_keys_reach_the_widgets_when_nav_does_not_want_them(self):
        app = _build(page="alpha")
        self.assertEqual(app.nav.capture(app, "x"), "x")
        self.assertEqual(app.nav.capture(app, "F3"), "F3")
        self.assertEqual(app.nav.capture(app, "ALT_x"), "ALT_x")
        self.assertIsNone(app.nav.capture(app, "F2"))


# --------------------------------------------------------------------------- #
class CaptureChainTests(_Base):
    def test_a_page_capture_runs_before_the_nav_keys(self):
        app = _build(page="alpha")
        seen = []

        def take_f2(a, key):
            seen.append(key)
            return None if key == "F2" else key

        self.assertEqual(app.key_capture, app.nav.capture)                # one capture, nav's
        nav.push_capture(app, take_f2)
        app._dispatch("F2")
        self.assertEqual(_where(app), "alpha")                            # the page took it
        app._dispatch("ALT_RIGHT")
        self.assertEqual(_where(app), "beta")                             # passed on to nav
        self.assertEqual(seen, ["F2", "ALT_RIGHT"])

    def test_last_pushed_is_asked_first_and_may_rewrite(self):
        app = _build(page="alpha")
        order = []

        def first(a, key):
            order.append("first")
            return key

        def second(a, key):
            order.append("second")
            return "F2" if key == "F9" else key

        nav.push_capture(app, first)
        nav.push_capture(app, second)
        app._dispatch("F9")
        self.assertEqual(order, ["second", "first"])
        self.assertEqual(_where(app), "home")                             # F9 became F2

    def test_pop_removes_one(self):
        app = _build(page="alpha")
        hits = []

        def a(app_, key):
            hits.append("a")
            return None

        def b(app_, key):
            hits.append("b")
            return key

        nav.push_capture(app, a)
        nav.push_capture(app, b)
        self.assertTrue(nav.pop_capture(app, a))
        self.assertFalse(nav.pop_capture(app, a))
        app._dispatch("x")
        self.assertEqual(hits, ["b"])
        self.assertTrue(nav.pop_capture(app))                             # the last one
        self.assertEqual(app.nav.captures(), [])

    def test_a_capture_goes_with_its_page(self):
        app = _build(page="alpha")
        nav.push_capture(app, lambda a, key: None)                        # swallows everything
        app._dispatch("F2")
        self.assertEqual(_where(app), "alpha")
        app.open("beta")                                                  # the page forgot to pop
        app._dispatch("F2")
        self.assertEqual(_where(app), "home")
        self.assertEqual(app.nav.captures(), [])

    def test_a_bound_method_pops_by_equality(self):
        class Holder:
            def capture(self, app, key):
                return key

        app = _build(page="alpha")
        holder = Holder()
        nav.push_capture(app, holder.capture)
        self.assertTrue(nav.pop_capture(app, holder.capture))             # another bound object

    def test_install_keeps_the_nav(self):
        app = _build()
        self.assertIs(nav.install(app), app.nav)
        self.assertIs(nav.of(app), app.nav)
        self.assertEqual(app.on_escape, app.nav.escape)


# --------------------------------------------------------------------------- #
class TourTests(_Base):
    def test_without_a_tour_module_a_toast_says_so(self):
        app = _build()
        with mock.patch.dict(sys.modules, {"demo.tour": None}):           # as if it were not there
            self.assertIsNone(nav.tour_module())
            self.assertFalse(app.nav.tour("play"))
        self.assertIsNone(app.tour)
        self.assertIsNotNone(_frame(app).find(i18n.t("demo.nav.tour.later")))

    def test_the_tour_menu_calls_the_tour_module(self):
        calls = []
        spec = importlib.util.spec_from_loader("demo.tour", loader=None)
        fake = importlib.util.module_from_spec(spec)
        fake.play = lambda app: calls.append(("play", app))
        fake.stop = lambda app: calls.append(("stop", app))
        app = _build()
        with mock.patch.dict(sys.modules, {"demo.tour": fake}):
            self.assertIs(nav.tour_module(), fake)
            tour_menu = app.menus()[4][1]
            for item in tour_menu[:2]:
                item["action"](app)
            self.assertEqual(calls, [("play", app), ("stop", app)])
            self.assertFalse(app.nav.tour("record"))                      # the fake has none
        self.assertIsNot(nav.tour_module(), fake)

    def test_the_speed_items_set_the_speed_and_mark_it(self):
        app = _build()

        def speeds():
            items = [it for it in app.menus()[4][1] if not it.get("sep")][3:]
            return items, [bool(it.get("hint")) for it in items]

        items, marks = speeds()
        self.assertEqual(len(items), len(nav.TOUR_SPEEDS))
        self.assertEqual(marks, [factor == 1.0 for factor, _ in nav.TOUR_SPEEDS])
        items[-1]["action"](app)
        self.assertEqual(app.nav.tour_speed(), nav.TOUR_SPEEDS[-1][0])
        self.assertEqual(speeds()[1], [False] * (len(items) - 1) + [True])

    def test_the_status_row_names_the_tour_keys_while_it_plays(self):
        app = _build()
        self.assertEqual(app.nav.status_keys(), i18n.t("demo.nav.status"))
        self.assertTrue(app.nav.tour("play"))
        self.assertEqual(app.nav.status_keys(), i18n.t("demo.nav.status.tour"))
        self.assertTrue(app.nav.tour("stop"))
        self.assertEqual(app.nav.status_keys(), i18n.t("demo.nav.status"))

    def test_a_sticky_capture_is_asked_first_and_on_every_page(self):
        app = _build()
        seen = []
        nav.push_capture(app, lambda a, key: seen.append(("page", key)) or key)
        sticky = nav.push_capture(app, lambda a, key: seen.append(("sticky", key)) or key,
                                  sticky=True)
        app.nav.capture(app, "x")
        self.assertEqual(seen, [("sticky", "x"), ("page", "x")])
        nav.go(app, "alpha")                                              # the page's own is gone
        del seen[:]
        app.nav.capture(app, "y")
        self.assertEqual(seen, [("sticky", "y")])
        nav.pop_capture(app, sticky)
        del seen[:]
        app.nav.capture(app, "z")
        self.assertEqual(seen, [])


# --------------------------------------------------------------------------- #
class BuildTests(_Base):
    def test_page_transition_after_the_first_mount_and_never_when_static(self):
        self.assertIsNone(_build().page_transition)
        self.assertIsNone(_build(page="alpha").page_transition)
        live = _build(static=False, page="alpha")
        self.assertEqual(live.page_transition, "dissolve")
        frames = Harness(live, size=SIZE).run([["F2"], ["ALT_RIGHT"], ["ESCAPE"]])
        self.assertEqual(_where(live), "home")
        self.assertEqual(len(frames), 4)

    def test_every_built_app_has_nav(self):
        for app in (_build(), demo.build(40, 12, static=True), demo.build(1, 1, static=True)):
            self.assertIsInstance(app.nav, nav.Nav)
            self.assertEqual(app.key_capture, app.nav.capture)
            self.assertEqual(app.on_escape, app.nav.escape)

    def test_build_takes_a_registry(self):
        reg = _registry()
        app = demo.build(*SIZE, static=True, registry=reg)
        self.assertIs(app.registry, reg)
        self.assertIs(demo.build(*SIZE, static=True).registry, registry.discover())


# --------------------------------------------------------------------------- #
class CommandLineTests(_Base):
    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                demo.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_list_prints_id_section_title(self):
        with mock.patch.object(registry, "discover", return_value=_registry()):
            code, out, _ = self._main("--list")
        self.assertEqual(code, 0)
        self.assertEqual([line.split(None, 2) for line in out.splitlines()],
                         [["alpha", "features", "Alpha page"], ["beta", "features", "Beta page"],
                          ["gamma", "lab", "Gamma trick"]])

    def test_list_of_the_real_registry(self):
        code, out, _ = self._main("--list")
        self.assertEqual(code, 0)
        self.assertEqual([line.split()[0] for line in out.splitlines()],
                         registry.discover().ids())

    def test_check_builds_home_and_every_page(self):
        with mock.patch.object(registry, "discover", return_value=_registry()):
            code, out, _ = self._main("--check")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual([line.split()[:2] for line in lines],
                         [["ok", "home"], ["ok", "alpha"], ["ok", "beta"], ["ok", "gamma"]])
        for line in lines:
            self.assertIn("100x30", line)
            self.assertIn("80x24", line)

    def test_check_of_the_real_registry_passes(self):
        code, out, _ = self._main("--check")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), len(registry.discover()) + 1)

    def test_check_reports_a_page_that_raises_and_exits_1(self):
        class Broken(DemoPage):
            def content(self, app):
                raise ValueError("boom")

        class Roomy(DemoPage):
            min_size = (90, 26)

        reg = _registry([PageInfo("broken", section="lab", order=5, title="Broken", blurb="b",
                                  factory=Broken),
                         PageInfo("roomy", section="lab", order=6, title="Roomy", blurb="b",
                                  factory=Roomy)])
        lines = []
        self.assertEqual(nav.check(reg, out=lines.append), 1)
        by_id = {line.split()[1]: line for line in lines}
        self.assertTrue(by_id["broken"].startswith("FAIL"))
        self.assertIn("ValueError: boom", by_id["broken"])
        self.assertTrue(by_id["roomy"].startswith("ok"))
        self.assertIn("80x24 (size card)", by_id["roomy"])
        self.assertNotIn("100x30 (size card)", by_id["roomy"])
        with mock.patch.object(registry, "discover", return_value=reg):
            code, out, _ = self._main("--check")
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)

    def test_an_unknown_theme_exits_2_with_the_list(self):
        code, out, err = self._main("--theme", "no-such-theme")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        for key in nav.theme_keys():
            self.assertIn(key, err)
        self.assertIn("dracula", nav.theme_keys())

    def test_an_unknown_page_exits_2(self):
        code, _, err = self._main("--page", "no_such_page")
        self.assertEqual(code, 2)
        self.assertIn("no_such_page", err)

    def test_page_theme_and_tour_reach_the_app(self):
        ran = []
        with mock.patch.object(registry, "discover", return_value=_registry()), \
                mock.patch.object(DemoApp, "run", lambda self: ran.append(self)):
            code, _, _ = self._main("--page", "gamma", "--theme", "dracula", "--tour")
        self.assertIsNone(code)                                           # ran and came back
        app = ran[0]
        self.assertEqual(_where(app), "gamma")
        self.assertEqual(app.theme_key, "dracula")
        self.assertFalse(app.static)
        self.assertIsNotNone(app.tour)                                    # the tour plays
        self.assertTrue(app.tour.alive)
        self.assertTrue(app.nav.tour("stop"))
        self.assertIsNone(app.tour)

    def test_page_home_is_home(self):
        ran = []
        with mock.patch.object(DemoApp, "run", lambda self: ran.append(self)):
            self._main("--page", "home")
        self.assertEqual(_where(ran[0]), "home")

    def test_usage_names_the_launcher(self):
        with mock.patch.object(sys, "argv", [os.path.join("x", "run_demo.py"), "--help"]):
            code, out, _ = self._main("--help")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("usage: run_demo.py "), out[:60])
        with mock.patch.object(sys, "argv", [os.path.join("x", "run_demo.py")]):
            code, _, err = self._main("--page", "no_such_page")
        self.assertEqual(code, 2)
        self.assertIn("run_demo.py: error:", err)
        for argv0 in (os.path.join("pkg", "__main__.py"), "", "-c"):      # no launcher file
            with mock.patch.object(sys, "argv", [argv0]):
                self.assertEqual(demo._prog_name(), "demo")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            demo.main(["--help"], prog="launch_me.py")
        self.assertTrue(out.getvalue().startswith("usage: launch_me.py "))

    def test_the_launcher_passes_its_own_name(self):
        launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "run_demo.py")
        with open(launcher, encoding="utf-8") as f:
            self.assertIn("main(prog=Path(__file__).name)", f.read())


if __name__ == "__main__":
    unittest.main()

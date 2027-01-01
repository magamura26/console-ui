"""
Tests for the demo shell: the launcher file, demo.build(), DemoApp (system
menu, About, Language, ticks), the page registry and DemoPage (size guard,
enter / leave pairs, tick_interval, state).

Headless: frames come from console_ui.testing.Harness, nothing reaches a
terminal.
"""
import importlib
import importlib.util
import os
import platform
import re
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import console_ui  # noqa: E402
import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.pages import PageManager  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Label, parse_hotkey  # noqa: E402
from demo import registry  # noqa: E402
from demo.app import DEMO_LANGS, DemoApp  # noqa: E402
from demo.kit.page import DemoPage, SizeCard  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (100, 30)
#: The launcher has no version in its name: an update replaces the file.
LAUNCHER = "run_demo.py"
NUMBERED = re.compile(r"demo_\d+_\d+\.py\Z")


def _launchers():
    return sorted(f for f in os.listdir(REPO) if f == LAUNCHER)


def _version():
    major, minor = console_ui.__version__.split(".")[:2]
    return int(major), int(minor)


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


class Probe(DemoPage):
    """A page that records what the shell does to it."""

    def __init__(self, min_size=(0, 0), tick_interval=None):
        self.min_size = min_size
        self.tick_interval = tick_interval
        self.calls = []
        self.ticks = []

    def content(self, app):
        self.calls.append("content")
        return [Label(2, 2, "probe content")]

    def enter(self, app):
        self.calls.append("enter")

    def leave(self, app):
        self.calls.append("leave")
        return True

    def tick(self, app, now):
        self.ticks.append(now)


# --------------------------------------------------------------------------- #
class LauncherTests(_Base):
    def test_exactly_one_launcher_and_none_with_a_version_in_its_name(self):
        self.assertEqual(_launchers(), [LAUNCHER])
        self.assertEqual([f for f in os.listdir(REPO) if NUMBERED.match(f)], [])

    def test_no_demo_module_shadows_the_package(self):
        self.assertFalse(os.path.exists(os.path.join(REPO, "demo.py")))
        self.assertTrue(os.path.isdir(os.path.dirname(demo.__file__)))
        self.assertEqual(os.path.basename(os.path.dirname(demo.__file__)), "demo")

    def test_importing_the_launcher_runs_nothing(self):
        path = os.path.join(REPO, _launchers()[0])
        spec = importlib.util.spec_from_file_location("demo_launcher_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        before = list(sys.path)
        try:
            spec.loader.exec_module(mod)        # would block in run() if unguarded
        finally:
            sys.path[:] = before
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("from demo import main", src)
        self.assertIn('if __name__ == "__main__":', src)

    def test_web_share_serves_the_launcher(self):
        with open(os.path.join(REPO, "examples", "web_share.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"%s"]' % _launchers()[0], src)
        self.assertNotIn('"demo.py"', src)


# --------------------------------------------------------------------------- #
class BuildTests(_Base):
    def test_build_composes_static(self):
        app = demo.build(*SIZE, static=True)
        self.assertIsInstance(app, DemoApp)
        self.assertFalse(app._running)
        app._compose(app.screen)
        frame = Harness(app, size=SIZE).frame()
        self.assertIsNotNone(frame.find(i18n.t("demo.home.search")))
        self.assertIsNotNone(frame.find(console_ui.__version__))     # the hero subtitle
        self.assertTrue(app.static)
        self.assertEqual(app.clock(), 0.0)
        self.assertIsInstance(app.pm, PageManager)
        self.assertIs(app.pm.current, app.home)
        self.assertIsInstance(app.registry, Registry)
        self.assertEqual((app.cols, app.rows), SIZE)

    def test_build_live_uses_a_moving_clock(self):
        app = demo.build(*SIZE)
        self.assertFalse(app.static)
        self.assertGreater(app.clock(), 0.0)

    def test_composes_from_1x1_up(self):
        for size in ((1, 1), (2, 1), (3, 2), (9, 4), (40, 12), (80, 24), (140, 40)):
            with self.subTest(size=size):
                app = demo.build(*size, static=True)
                frame = Harness(app, size=size).frame()
                self.assertEqual((frame.cols, frame.rows), size)

    def test_runs_through_the_real_loop(self):
        app = demo.build(*SIZE, static=True)
        frames = Harness(app, size=SIZE).run([["TAB"], [("RESIZE", 30, 8, None)], ["TAB"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (30, 8))
        self.assertFalse(app._running)

    def test_unknown_page_id(self):
        with self.assertRaises(KeyError):
            demo.build(*SIZE, static=True, page="no_such_page")

    def test_strings_come_back_after_an_i18n_reset(self):
        demo.build(*SIZE, static=True)
        i18n.reset()
        self.assertFalse(i18n.has("demo.shell.title"))
        app = demo.build(*SIZE, static=True)
        self.assertTrue(i18n.has("demo.shell.title"))
        self.assertEqual(app.title, i18n.t("demo.shell.title"))

    def test_a_language_the_demo_lacks_is_not_kept(self):
        registry.register_strings()
        i18n.set("hu")
        demo.build(*SIZE, static=True)
        self.assertIn(i18n.lang, DEMO_LANGS)


# --------------------------------------------------------------------------- #
class SystemMenuTests(_Base):
    def _labels(self):
        keys = ("menu.help", "menu.theme", "menu.language", "menu.fps", "menu.uncapped",
                "menu.about", "menu.quit")
        extra = {"menu.fps": "  F12", "menu.uncapped": "  Shift+F12"}
        return [parse_hotkey(i18n.t(k) + extra.get(k, ""))[0] for k in keys]

    def test_items_are_the_stock_seven(self):
        app = demo.build(*SIZE, static=True)
        self.assertEqual(app.menus()[0][0], App.SYSTEM_MENU_LABEL)    # first, before nav's
        labels = [parse_hotkey(it["label"])[0]
                  for it in app.system_menu_items() if not it.get("sep")]
        self.assertEqual(labels, self._labels())

    def test_menu_opens_through_the_harness(self):
        app = demo.build(*SIZE, static=True)
        # F10 opens the first menu: the system menu.
        frames = Harness(app, size=SIZE).run([["F10"], ["RIGHT", "LEFT"]], max_ticks=2)
        rows = []
        for label in self._labels():
            pos = frames[1].find(label)
            self.assertIsNotNone(pos, label)
            rows.append(pos[1])
        self.assertEqual(rows, sorted(rows))          # Help .. Quit, top to bottom
        self.assertEqual(len(set(rows)), len(rows))
        self.assertFalse(app._running)

    def test_about_shows_version_and_python(self):
        app = demo.build(*SIZE, static=True)
        hk = parse_hotkey(i18n.t("menu.about"))[2]
        frames = Harness(app, size=SIZE).run([["F10"], ["RIGHT", "LEFT"], [hk]], max_ticks=2)
        box = frames[2]
        self.assertIsNotNone(box.find(i18n.t("menu.about.title")))
        self.assertIsNotNone(box.find(console_ui.__version__))
        self.assertIsNotNone(box.find("Python " + platform.python_version()))
        self.assertIsNotNone(box.find(i18n.t("demo.shell.about.name")))
        self.assertIsNone(frames[-1].find("Python " + platform.python_version()))

    def test_about_is_four_lines_from_the_table(self):
        app = demo.build(*SIZE, static=True)
        lines = app.about_lines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0], i18n.t("demo.shell.about.name"))
        self.assertIn(console_ui.__version__, lines[1])
        self.assertEqual(lines[2], i18n.t("demo.shell.about.credit"))
        self.assertEqual(lines[3], "Python " + platform.python_version())
        self.assertTrue(all(line and not line.startswith("demo.") for line in lines))

    def test_credit_line_lives_in_the_string_table_only(self):
        app = demo.build(*SIZE, static=True)
        credit = app.about_lines()[2]
        paths = [os.path.join(REPO, _launchers()[0])]
        for base, _dirs, files in os.walk(os.path.join(REPO, "demo")):
            paths += [os.path.join(base, f) for f in files if f.endswith(".py")]
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                self.assertNotIn(credit, fh.read(), path)

    def test_language_dialog_offers_the_demo_languages_only(self):
        app = demo.build(*SIZE, static=True)
        self.assertEqual(DEMO_LANGS, ["en", "hu", "de", "es", "fr"])
        self.assertEqual(sorted(code for code, _ in app.languages()), sorted(DEMO_LANGS))
        hk = parse_hotkey(i18n.t("menu.language"))[2]
        frames = Harness(app, size=SIZE).run([["F10"], ["RIGHT", "LEFT"], [hk]], max_ticks=2)
        box = frames[2]
        self.assertIsNotNone(box.find(i18n.t("menu.language.title")))
        names = dict(i18n.available())
        for code, name in names.items():
            if code in DEMO_LANGS:
                self.assertIsNotNone(box.find(name), code)
            else:
                self.assertIsNone(box.find(name), code)


# --------------------------------------------------------------------------- #
class RegistryTests(_Base):
    def test_discovery_scans_the_three_sections(self):
        reg = registry.discover()
        self.assertIs(registry.discover(), reg)               # scanned once
        self.assertEqual(list(reg.by_section()), list(registry.SECTIONS))
        self.assertEqual(registry.SECTIONS, ("features", "usecases", "lab"))
        self.assertEqual(len(reg.ids()), len(set(reg.ids())))
        self.assertEqual([p.id for p in reg], reg.ids())
        self.assertEqual(registry.pages(), reg.pages())
        self.assertIsNone(registry.find("no_such_page"))
        for info in reg:
            self.assertIn(info.section, registry.SECTIONS)
            self.assertIs(reg.find(info.id), info)

    def test_every_string_directory_is_registered(self):
        dirs = registry.string_dirs()
        self.assertIn("shell", [d.name for d in dirs])
        self.assertFalse(i18n.has("demo.shell.title"))
        registry.register_strings()
        self.assertTrue(i18n.has("demo.shell.title"))        # demo/i18n/shell
        self.assertTrue(i18n.has("demo.system.i18n.title"))              # demo/i18n/system
        self.assertTrue(i18n.has("demo.system.i18n.title", "hu"))

    def test_page_info_checks_its_arguments(self):
        with self.assertRaises(ValueError):
            PageInfo("Bad Id", factory=Probe)
        with self.assertRaises(ValueError):
            PageInfo("x", section="nowhere", factory=Probe)
        with self.assertRaises(TypeError):
            PageInfo("x")

    def test_page_info_min_size_and_make(self):
        class Sized(DemoPage):
            min_size = (60, 16)

        info = PageInfo("sized", section="lab", factory=Sized)
        self.assertEqual(info.min_size, (60, 16))             # read from the class
        page = info.make()
        self.assertIs(page.info, info)
        self.assertEqual(page.min_size, (60, 16))
        over = PageInfo("over", section="lab", factory=Sized, min_size=(90, 28))
        self.assertEqual(over.min_size, (90, 28))
        self.assertEqual(over.make().min_size, (90, 28))      # PageInfo wins
        self.assertEqual(PageInfo("plain", factory=Probe).min_size, (0, 0))

    def test_registry_orders_and_looks_up(self):
        infos = [PageInfo("zeta", section="lab", order=1, factory=Probe),
                 PageInfo("beta", section="features", order=20, factory=Probe),
                 PageInfo("alpha", section="features", order=20, factory=Probe),
                 PageInfo("first", section="features", order=5, factory=Probe),
                 PageInfo("app", section="usecases", factory=Probe)]
        reg = Registry(infos)
        self.assertEqual(reg.ids(), ["first", "alpha", "beta", "app", "zeta"])
        self.assertEqual(len(reg), 5)
        self.assertIn("app", reg)
        self.assertNotIn("nope", reg)
        self.assertEqual([p.id for p in reg.by_section("features")], ["first", "alpha", "beta"])
        self.assertEqual({k: len(v) for k, v in reg.by_section().items()},
                         {"features": 3, "usecases": 1, "lab": 1})
        self.assertIs(reg.find("zeta"), infos[0])
        with self.assertRaises(ValueError):
            reg.by_section("nowhere")
        with self.assertRaises(ValueError):
            Registry([PageInfo("dup", section="lab", factory=Probe),
                      PageInfo("dup", section="features", factory=Probe)])
        with self.assertRaises(ValueError):
            Registry([PageInfo("loose", factory=Probe)])       # no section

    def _package(self, root, name, files):
        base = os.path.join(root, name)
        for rel, text in files.items():
            path = os.path.join(base, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def test_scan_reads_page_from_each_module(self):
        page = ("from demo.kit.page import DemoPage\n"
                "from demo.registry import PageInfo\n"
                "PAGE = PageInfo(%r, order=%d, factory=DemoPage%s)\n")
        name = "demo_scan_fixture"
        with tempfile.TemporaryDirectory() as root:
            self._package(root, name, {
                "__init__.py": "",
                "features/__init__.py": "",
                "features/two.py": page % ("two", 2, ""),
                "features/one.py": page % ("one", 1, ""),
                "features/helper.py": "VALUE = 1\n",
                "features/_private.py": "raise RuntimeError('never imported')\n",
                "usecases/__init__.py": "",
                "lab/__init__.py": "",
                "lab/trick.py": page % ("trick", 1, ", section='lab'"),
                "wrong/__init__.py": "",
                "wrong/lost.py": page % ("lost", 1, ", section='lab'"),
                "untyped/__init__.py": "",
                "untyped/bad.py": "PAGE = 'not a PageInfo'\n",
            })
            sys.path.insert(0, root)
            try:
                found = registry.scan(package=name)
                self.assertEqual(sorted((p.section, p.id) for p in found),
                                 [("features", "one"), ("features", "two"), ("lab", "trick")])
                self.assertEqual({p.id: p.module for p in found},
                                 {"one": name + ".features.one", "two": name + ".features.two",
                                  "trick": name + ".lab.trick"})
                self.assertEqual(Registry(found).ids(), ["one", "two", "trick"])
                # a PAGE that names another section than its package
                with self.assertRaises(ValueError):
                    registry.scan(sections=("wrong",), package=name)
                with self.assertRaises(TypeError):
                    registry.scan(sections=("untyped",), package=name)
            finally:
                sys.path.remove(root)
                for mod in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
                    del sys.modules[mod]
                importlib.invalidate_caches()

    def test_app_opens_pages_by_id_and_keeps_the_object(self):
        app = demo.build(*SIZE, static=True)
        app.registry = Registry([PageInfo("probe", section="lab", factory=Probe)])
        self.assertTrue(app.open("probe"))
        page = app.pm.current
        self.assertIsInstance(page, Probe)
        self.assertIs(page.info, app.registry.find("probe"))
        self.assertTrue(app.open("home"))
        self.assertIs(app.pm.current, app.home)
        app.open("probe")
        self.assertIs(app.pm.current, page)                   # same object, state kept
        with self.assertRaises(KeyError):
            app.open("nope")


# --------------------------------------------------------------------------- #
class DemoPageTests(_Base):
    def _app(self, cols=100, rows=30):
        return demo.build(cols, rows, static=True)

    def test_content_replaces_build(self):
        app = self._app()
        page = Probe()
        app.pm.goto(page)
        self.assertEqual(page.calls, ["content", "enter"])
        self.assertFalse(page.guarded)
        self.assertIsNotNone(Harness(app, size=SIZE).frame().find("probe content"))

    def test_size_guard_shows_one_card(self):
        app = self._app(40, 12)
        page = Probe(min_size=(60, 20))
        app.pm.goto(page)
        self.assertTrue(page.guarded)
        self.assertEqual(page.calls, [])                      # no content, no enter
        self.assertEqual(len(app.widgets), 1)
        self.assertIsInstance(app.widgets[0], SizeCard)
        frame = Harness(app, size=(40, 12)).frame()
        self.assertIsNone(frame.find("probe content"))
        self.assertIsNotNone(frame.find(i18n.t("demo.shell.size.title")))
        # the card names the terminal size: page area plus the two chrome rows
        self.assertIsNotNone(frame.find("60x22"))
        card = app.widgets[0]
        px, py, pw, ph = app.page_rect()
        self.assertTrue(px <= card.x and card.x + card.w <= px + pw)
        self.assertTrue(py <= card.y and card.y + card.h <= py + ph)
        self.assertLess(abs((card.x - px) - (px + pw - card.x - card.w)), 2)   # centred

    def test_min_size_is_the_page_area(self):
        page = Probe(min_size=(80, 22))
        self.assertTrue(page.fits(self._app(80, 24)))         # 80x24 leaves 80x22
        self.assertFalse(page.fits(self._app(80, 23)))
        self.assertFalse(page.fits(self._app(79, 24)))
        self.assertTrue(Probe().fits(self._app(1, 1)))

    def test_guard_draws_inside_any_page_area(self):
        for size in ((1, 1), (2, 2), (3, 3), (5, 4), (12, 5), (30, 8), (59, 30)):
            with self.subTest(size=size):
                app = self._app(*size)
                app.pm.goto(Probe(min_size=(60, 20)))
                before = Harness(self._app(*size), size=size).frame()
                frame = Harness(app, size=size).frame()
                self.assertEqual(frame.row(0), before.row(0))             # menu row untouched
                if size[1] > 2:
                    self.assertEqual(frame.row(size[1] - 1), before.row(size[1] - 1))

    def test_resize_across_the_limit_remounts(self):
        app = self._app(40, 12)
        page = Probe(min_size=(60, 20))
        app.pm.goto(page)
        frames = Harness(app, size=(40, 12)).run(
            [[("RESIZE", 100, 30, None)], [("RESIZE", 110, 30, None)], [("RESIZE", 50, 10, None)]])
        self.assertIsNotNone(frames[0].find("probe content"))
        self.assertIsNone(frames[0].find(i18n.t("demo.shell.size.title")))
        self.assertIsNotNone(frames[2].find(i18n.t("demo.shell.size.title")))
        # mounted once at 100x30, kept at 110x30, closed when it stopped fitting
        self.assertEqual(page.calls, ["content", "enter", "leave"])
        self.assertTrue(page.guarded)

    def test_tick_reaches_the_current_page(self):
        app = self._app()
        page = Probe()
        app.pm.goto(page)
        Harness(app, size=SIZE).run([["TAB"]], max_ticks=2)
        self.assertEqual(page.ticks, [0.0, 0.0, 0.0])         # one per pass, frozen clock
        self.assertEqual(app.on_tick, DemoApp.on_tick.__get__(app))
        app.on_tick()
        self.assertEqual(len(page.ticks), 4)
        app.pm.goto(app.home)                                 # Home has no tick
        app.on_tick()
        self.assertEqual(len(page.ticks), 4)

    def test_no_tick_while_guarded(self):
        app = self._app(40, 12)
        page = Probe(min_size=(60, 20), tick_interval=0.05)
        app.pm.goto(page)
        app.on_tick()
        self.assertEqual(page.ticks, [])
        self.assertEqual(app.tick_interval, App.tick_interval)

    def test_tick_interval_applied_and_restored(self):
        app = self._app()
        base = app.base_tick_interval             # Home, mounted now, has its own
        fast = Probe(tick_interval=0.05)
        app.pm.goto(fast)
        self.assertEqual(app.tick_interval, 0.05)
        app.pm.refresh()
        self.assertEqual(app.tick_interval, 0.05)
        app.pm.goto(Probe())
        self.assertEqual(app.tick_interval, base)
        app.pm.goto(fast)
        self.assertEqual(app.tick_interval, 0.05)
        app.pm.back()                                         # back() skips on_leave
        self.assertEqual(app.tick_interval, base)

    def test_anim_interval_applied_and_restored(self):
        app = self._app()
        base = app.base_anim_interval
        self.assertEqual(base, App.ANIM_INTERVAL)
        slow = Probe()
        slow.anim_interval = 0.1
        app.pm.goto(slow)
        self.assertEqual(app.ANIM_INTERVAL, 0.1)
        app.pm.goto(Probe())
        self.assertEqual(app.ANIM_INTERVAL, base)
        app.pm.goto(slow)
        app.pm.back()                                         # back() skips on_leave
        self.assertEqual(app.ANIM_INTERVAL, base)
        small = Probe(min_size=(500, 200))                    # the size card: the app's own
        small.anim_interval = 0.1
        app.pm.goto(small)
        self.assertEqual(app.ANIM_INTERVAL, base)

    def test_enter_and_leave_come_in_pairs(self):
        app = self._app()
        a, b = Probe(), Probe()
        app.pm.goto(a)
        app.pm.refresh()                                      # e.g. a language switch
        self.assertEqual(a.calls, ["content", "enter", "content", "leave", "enter"])
        app.pm.goto(b)
        self.assertEqual(a.calls[-1], "leave")
        self.assertEqual(a.calls.count("enter"), a.calls.count("leave"))
        app.pm.back()                                         # PageManager calls no on_leave here
        self.assertEqual(b.calls, ["content", "enter", "leave"])
        self.assertEqual(a.calls[-2:], ["content", "enter"])
        self.assertIs(app.entered_page, a)

    def test_leave_can_veto_a_goto(self):
        class Sticky(Probe):
            def leave(self, app):
                self.calls.append("leave")
                return False

        app = self._app()
        page = Sticky()
        app.pm.goto(page)
        self.assertFalse(app.pm.goto(Probe()))
        self.assertIs(app.pm.current, page)
        self.assertIs(app.entered_page, page)

    def test_state_survives_a_remount(self):
        app = self._app()
        page = Probe()
        state = page.state
        state["n"] = 7
        app.pm.goto(page)
        app.pm.refresh()
        app.pm.goto(app.home)
        app.pm.back()
        self.assertIs(page.state, state)
        self.assertEqual(page.state, {"n": 7})
        self.assertIsNot(Probe().state, state)                # one dict per page object

    def test_works_on_a_plain_app(self):
        app = App(cols=60, rows=20)
        base = app.tick_interval
        pm = PageManager(app)
        page = Probe(tick_interval=0.1)
        pm.goto(page)
        self.assertEqual(app.tick_interval, 0.1)
        pm.goto(Probe())
        self.assertEqual(app.tick_interval, base)
        self.assertEqual(page.calls, ["content", "enter", "leave"])


if __name__ == "__main__":
    unittest.main()

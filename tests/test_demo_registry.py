"""
Every page the demo's registry holds, whatever it holds: it opens by id,
composes at five terminal sizes with nothing outside its container, takes
twenty ticks, finds its strings, and has F1 help.

The tests loop over ``demo.registry.discover()`` with ``subTest``, so they
pass with no page at all and cover a page from the moment its module
exists. The checks themselves live in ``tests/demo_pagecheck.py``; the last
class here runs them on throwaway pages, so an empty registry does not
leave them untested.

Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Button, Label, Widget  # noqa: E402
from console_ui.widgets_layout import Flex, ScrollView, SplitPane, Tabs  # noqa: E402
from demo import registry  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

#: Ids of the pages that have no F1 help yet. A page without help is either
#: given help or named here; a page named here that has help fails too, so
#: the list can only shrink. It has to be empty when the demo ships.
HELP_MISSING = []


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.reg = registry.discover()

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


# --------------------------------------------------------------------------- #
class RegistryPageTests(_Base):
    def test_ids_are_unique(self):
        ids = self.reg.ids()
        self.assertEqual(len(ids), len(set(ids)), ids)
        for info in self.reg:
            with self.subTest(page=info.id):
                self.assertIs(self.reg.find(info.id), info)

    def test_every_page_follows_the_page_contract(self):
        for info in self.reg:
            with self.subTest(page=info.id):
                self.assertEqual(check.contract_problems(info), [])

    def test_no_page_shadows_a_demopage_member(self):
        """``state``, ``info``, ``fits``, ``guarded`` and the rest of the
        base class belong to the shell: a page that defines one of them, on
        the class or on itself while it mounts, is reported."""
        for info in self.reg:
            with self.subTest(page=info.id):
                self.assertEqual(check.shadow_problems(info.factory), [])
                self.assertEqual(check.mounted_shadow_problems(self.reg, info.id), [])

    def test_every_page_opens_by_id(self):
        for info in self.reg:
            with self.subTest(page=info.id):
                app = check.build(self.reg, None, *check.DESIGN)
                self.assertTrue(app.open(info.id))
                page = app.pm.current
                self.assertIs(page.info, info)
                self.assertFalse(page.guarded)            # it fits the design size
                check.frame(app)
                app.nav.escape()                          # and Esc leads back
                self.assertIs(app.pm.current, app.home)

    def test_every_page_composes_at_every_size_inside_its_containers(self):
        for info in self.reg:
            for size in check.SIZES:
                with self.subTest(page=info.id, size=size):
                    self.assertEqual(check.compose_problems(self.reg, info.id, (size,)), [])

    def test_twenty_ticks_raise_nothing(self):
        for info in self.reg:
            with self.subTest(page=info.id):
                app = check.tick(self.reg, info.id)
                self.assertEqual(check.bounds_problems(app), [])

    def test_every_string_key_is_in_the_pages_own_table(self):
        for info in self.reg:
            with self.subTest(page=info.id):
                self.assertEqual(check.string_problems(info), [])

    def test_every_page_has_help(self):
        missing = sorted(info.id for info in self.reg if not check.has_help(info))
        self.assertEqual(missing, sorted(HELP_MISSING))

    def test_every_help_is_the_pages_own_and_names_its_keys(self):
        seen = {}
        for info in self.reg:
            with self.subTest(page=info.id):
                self.assertEqual(check.help_problems(info), [])
                text = check.help_text(info.make())
                self.assertNotIn(text, seen, "the same help as %s" % seen.get(text))
                seen[text] = info.id

    def test_f1_shows_the_help_of_the_page_that_is_up(self):
        """From any control: at once when it has no tooltip, else with the
        help key pressed again while the tooltip is up. Help in the system
        menu opens it without the tooltip."""
        tips = 0
        for info in self.reg:
            with self.subTest(page=info.id):
                app = check.build(self.reg, info.id, *check.DESIGN)
                self.assertIs(app.page_help, app.pm.current.help)
                first = _probe(check.help_text(app.pm.current, app))
                self.assertTrue(first)
                frames = Harness(app, size=check.DESIGN).run([["F1"], ["F1"], []])
                if frames[0].find(first) is None:
                    # the tooltip first, the way to the help beside it
                    tips += 1
                    self.assertTrue(getattr(app.focused(), "tooltip", None))
                    self.assertIn("F1", frames[0].row(app.rows - 1)[app.cols // 2:])
                    self.assertIsNotNone(frames[1].find(first), first)
                else:
                    self.assertFalse(getattr(app.focused(), "tooltip", None))
                    self.assertIsNone(frames[1].find(first))    # any key closes it
                self.assertIsNone(app.overlay)
                self.assertFalse(app.tip_up)
                self.assertIs(app.key_capture.__self__, app.nav)
                self.assertFalse(app.capture_modals)
        self.assertGreater(tips, 2)

    def test_f1_tooltip_goes_with_any_other_key_and_the_menu_skips_it(self):
        app = check.build(self.reg, "layout", *check.DESIGN)
        first = _probe(check.help_text(app.pm.current, app))
        frames = Harness(app, size=check.DESIGN).run([["F1"], ["x"], []])
        self.assertTrue(getattr(app.focused(), "tooltip", None))
        self.assertIn("F1", frames[0].row(app.rows - 1)[app.cols // 2:])
        self.assertNotIn("F1 ", frames[1].row(app.rows - 1)[app.cols // 2:])
        self.assertTrue(all(f.find(first) is None for f in frames))
        self.assertIsNone(app.overlay)
        # Help in the system menu: no control is given, the page's help opens
        seen = []
        app.help_popup = lambda lines, title=None: seen.append(list(lines))
        app.show_help()
        self.assertIn(first, "\n".join(seen[0]))
        # "?" asks for more as F1 does
        app = check.build(self.reg, "layout", *check.DESIGN)
        del seen[:]
        app.help_popup = lambda lines, title=None: seen.append(list(lines))
        Harness(app, size=check.DESIGN).run([["F1"], ["?"], []])
        self.assertEqual(len(seen), 1)


def _probe(text):
    """The start of the first line of a help text long enough to be found
    only in the help popup, not on the page under it."""
    lines = [line.strip() for line in text.split("\n")]
    return next((line for line in lines if len(line) >= 25), lines[0])[:30]


# --------------------------------------------------------------------------- #
class Good(DemoPage):
    """A page that does everything right."""

    title = "Good"
    help = ["Good page", "Nothing to see."]
    min_size = (30, 8)

    def content(self, app):
        self.state["ticks"] = 0
        return [Flex(orientation="v", fill=True, pad=1, children=[
            Label(0, 0, "good content"), Button(0, 0, "&OK")])]

    def tick(self, app, now):
        self.state["ticks"] += 1


class Crate(Widget):
    """A container of the demo's own kind: it only says what it holds."""

    def __init__(self, x, y, w, h):
        super().__init__(x, y, w, h, focusable=False)
        self.inside = Label(x + w + 5, y, "beside the crate")

    def children(self):
        return (self.inside,)

    def draw(self, scr, t, app, focused):
        self.inside.draw(scr, t, app, False)


class Leaky(DemoPage):
    """A page whose widgets leave their containers."""

    min_size = (30, 8)

    def content(self, app):
        x, y, w, h = app.page_rect()
        tabs = Tabs(x, y, 30, 6, pages=[("One", [Label(x + 40, y + 2, "outside the tabs")])])
        scroll = ScrollView(x, y + 6, 20, 4, children=[Label(30, 0, "right of the view")])
        return [tabs, scroll, Crate(x + 30, y, 20, 6), Label(x + w - 2, y + h - 1, "off the page")]


class Stubborn(DemoPage):
    """A page that overrides what DemoPage owns."""

    def build(self, app):
        return []


class Shadowy(DemoPage):
    """A page that reuses names the base class owns."""

    info = "about this page"
    guarded = True

    def fits(self, app):
        return True

    def _entered(self, row, app):
        """A callback that happens to be called what DemoPage calls its flag."""

    def validate(self, app):                # the library's hook: allowed
        return []

    def tick(self, app, now):               # an override point
        pass


class SelfShadowy(DemoPage):
    """A page that overwrites the base class's members on itself."""

    def content(self, app):
        self.fits = lambda app: True
        self.build_count = 1                # a name of its own: fine
        return [Label(0, 0, "x")]


class Mixed(Shadowy):
    """Inherits the faults: they are found through the bases."""


def _info(page_id, factory, **kw):
    kw.setdefault("section", "lab")
    kw.setdefault("title", page_id.title())
    kw.setdefault("blurb", "A throwaway page")
    return PageInfo(page_id, factory=factory, **kw)


class CheckSelfTests(_Base):
    """The checks, on pages made here: a good one passes, each fault is seen."""

    def test_a_good_page_passes_every_check(self):
        info = _info("good", Good)
        reg = Registry([info])
        self.assertEqual(check.contract_problems(info), [])
        self.assertEqual(check.compose_problems(reg, "good"), [])
        self.assertTrue(check.has_help(info))
        self.assertEqual(check.string_problems(info), [])
        app = check.tick(reg, "good")
        self.assertEqual(app.pm.current.state["ticks"], check.TICKS)
        self.assertIsNotNone(check.frame(app).find("good content"))

    def test_a_child_outside_its_container_is_reported(self):
        reg = Registry([_info("leaky", Leaky)])
        app = check.build(reg, "leaky", 100, 30)
        check.frame(app)
        seen = {(where, what) for where, what, _rect, _room in check.bounds_problems(app)}
        self.assertEqual(seen, {("/Tabs", "Label"), ("/ScrollView", "Label"),
                                ("/Crate", "Label"), ("page", "Label")})
        self.assertNotEqual(check.compose_problems(reg, "leaky", ((100, 30),)), [])
        # below min_size the size card stands in, and that is inside the page
        self.assertEqual(check.compose_problems(reg, "leaky", ((20, 6), (1, 1))), [])

    def test_room_of_each_container_kind(self):
        flex = Flex(2, 3, 20, 6, pad=1, children=[Label(0, 0, "x")])
        self.assertEqual(check.room(flex), flex.inner_rect())
        tabs = Tabs(0, 0, 20, 6, pages=[("One", [])])
        self.assertEqual(check.room(tabs), tabs.content_rect())
        view = ScrollView(5, 5, 20, 6, children=[Label(0, 9, "low")])
        self.assertEqual(check.room(view), (0, 0, 18, 10))        # content coordinates
        split = SplitPane(1, 1, 20, 6, first=Label(0, 0, "a"), second=Label(0, 0, "b"))
        self.assertEqual(check.room(split), (1, 1, 20, 6))

    def test_contract_faults_are_reported(self):
        self.assertIn("overrides DemoPage.build",
                      check.contract_problems(_info("stubborn", Stubborn)))
        self.assertIn("id 'home' is reserved", check.contract_problems(_info("home", Good)))
        self.assertIn("no blurb", check.contract_problems(_info("mute", Good, blurb="")))
        big = check.contract_problems(_info("big", Good, min_size=(120, 20)))
        self.assertEqual(len(big), 1)
        self.assertIn("min_size 120x20", big[0])
        self.assertFalse(check.has_help(_info("helpless", Leaky)))
        self.assertEqual(check.help_text(Good()), "Good page\nNothing to see.")
        self.assertEqual(check.help_problems(_info("good", Good)),
                         ["help has fewer than 8 lines", "help names 0 keys ()"])
        wordy = type("Wordy", (Good,), {"help": "\n".join(
            ["Wordy", "", "Enter opens", "Esc closes", "Tab moves", "↑ ↓ scroll", "", "Try it."])})
        self.assertEqual(check.help_problems(_info("wordy", wordy)), [])
        self.assertEqual(check.help_problems(_info("echo", wordy, blurb=wordy.help)),
                         ["help is the blurb"])

    def test_shadowed_members_are_reported(self):
        self.assertEqual(check.shadow_problems(Good), [])
        self.assertEqual(check.shadow_problems(Shadowy),
                         ["Shadowy defines DemoPage._entered", "Shadowy defines DemoPage.fits",
                          "Shadowy defines DemoPage.guarded", "Shadowy defines DemoPage.info"])
        self.assertEqual(check.shadow_problems(Mixed), check.shadow_problems(Shadowy))
        self.assertEqual(check.shadow_problems(Stubborn), [])     # build: named by the contract
        for name in check.OVERRIDES:
            self.assertNotIn(name, check.base_members())
        for name in ("state", "info", "fits", "guarded", "build", "on_enter", "on_leave"):
            self.assertIn(name, check.base_members())
        # the contract check carries them
        self.assertIn("Shadowy defines DemoPage.info",
                      check.contract_problems(_info("shadowy", Shadowy)))
        # on the page object, after content()
        reg = Registry([_info("selfish", SelfShadowy), _info("good", Good)])
        self.assertEqual(check.mounted_shadow_problems(reg, "good"), [])
        self.assertEqual(check.mounted_shadow_problems(reg, "selfish"),
                         ["SelfShadowy sets self.fits"])
        page = Good()
        page.info = "not a PageInfo"
        self.assertEqual(check.instance_shadow_problems(page, _info("good", Good)),
                         ["Good overwrote self.info"])

    def test_string_faults_are_reported(self):
        info = _info("strung", Good, title="@demo.strung.title", blurb="@demo.strung.blurb")
        source = 't("demo.strung.used"); t("demo.strung.opt." + name); see demo.strung.title.'
        self.assertEqual(check.string_refs(info, source),
                         ["demo.strung.blurb", "demo.strung.opt.", "demo.strung.title",
                          "demo.strung.title.", "demo.strung.used"])
        # no table at all: every key is a problem
        self.assertEqual(len(check.string_problems(info, None, source)), 5)
        table = {"demo.strung.title": "T", "demo.strung.opt.a": "A", "demo.other.x": "X"}
        problems = check.string_problems(info, table, source)
        self.assertIn("demo.strung.blurb is not in demo/i18n/strung/en.json", problems)
        self.assertIn("demo.strung.used is not in demo/i18n/strung/en.json", problems)
        self.assertIn("demo.other.x is outside demo.strung.*", problems)
        self.assertIn("demo.strung.title is in the file but not loaded", problems)
        self.assertEqual(len(problems), 4)        # the prefix and the sentence end pass

    def test_the_shell_tables_are_loaded_and_namespaced(self):
        for name in ("home", "nav", "shell"):
            with self.subTest(table=name):
                table = check.string_table(name)
                self.assertTrue(table)
                for key in table:
                    self.assertTrue(key.startswith("demo.%s." % name), key)
                    self.assertTrue(i18n.has(key, "en"), key)
        self.assertIsNone(check.string_table("no_such_page"))


if __name__ == "__main__":
    unittest.main()

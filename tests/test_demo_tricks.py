"""
The lab page ``tricks``: the index of what the demo does without a widget
for it.

Twenty-two entries, each with a name, what is missing, how it is done, a
specimen and a target. Enter on the list and the button open the target
page; Home and the tour are targets without a registry entry; a target that
is not in the registry gives a toast and stays. The card fits what it shows
to its height, and every entry's texts are whole at the least size.

Most tests use a registry of this page, ``glass`` and ``scene``; the link
test uses the demo's own. Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n, markup, themes  # noqa: E402
from console_ui.screen import Screen, display_width  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import nav  # noqa: E402
from demo import registry as demo_registry  # noqa: E402
from demo.kit import color  # noqa: E402
from demo.lab import glass, scene, tricks  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

KEYS = [key for key, _target in tricks.TRICKS]


def _registry():
    return Registry([
        PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                 blurb="@demo.glass.blurb", factory=glass.GlassPage),
        PageInfo("scene", section="lab", order=50, title="@demo.scene.title",
                 blurb="@demo.scene.blurb", factory=scene.ScenePage),
        PageInfo("tricks", section="lab", order=70, title="@demo.tricks.title",
                 blurb="@demo.tricks.blurb", factory=tricks.TricksPage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _click(app, x, y):
    return _send(app, ("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0))


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="tricks", registry=_registry())
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    def at(self, key):
        """Mark the entry ``key`` with the keyboard."""
        n = KEYS.index(key)
        return _send(self.app, "HOME", *["DOWN"] * n)


# --------------------------------------------------------------------------- #
class EntryTests(_Case):
    def test_twenty_two_entries_each_with_its_strings_and_a_specimen(self):
        self.assertEqual(len(tricks.TRICKS), 22)
        self.assertEqual(len(set(KEYS)), 22)
        self.assertEqual(set(tricks.ART), set(KEYS))
        for key in KEYS:
            for part in ("name", "lacks", "how"):
                k = "demo.tricks.%s.%s" % (key, part)
                text = i18n.t(k)
                self.assertNotEqual(text, k)
                self.assertTrue(text.strip(), k)
            self.assertLessEqual(len(i18n.t("demo.tricks.%s.name" % key)), 24, key)
            self.assertLessEqual(len(i18n.t("demo.tricks.%s.lacks" % key)), 60, key)
            self.assertLessEqual(len(i18n.t("demo.tricks.%s.how" % key)), 175, key)

    def test_every_target_is_a_page_of_the_demo(self):
        for key, target in tricks.TRICKS:
            if target in (tricks.HOME, tricks.TOUR):
                continue
            self.assertIsNotNone(demo_registry.find(target), (key, target))
        self.assertEqual(tricks.HOME, nav.HOME)
        targets = {target for _key, target in tricks.TRICKS}
        for own in ("desktop", "glass", "inception", "morph", "scene", "bigtype", "race",
                    "rewind", "cuts", "demolish", "xray", "gravity", "walk", "designer",
                    "slides"):
            self.assertIn(own, targets)                 # the lab's own pages are all linked
        self.assertNotIn("tricks", targets)

    def test_the_demo_itself_names_a_page_for_every_entry(self):
        app = demo.build(100, 30, static=True, page="tricks")
        page = app.current_page()
        absent = i18n.t("demo.tricks.where.absent")
        for n, (key, target) in enumerate(tricks.TRICKS):
            where = page.where(app, n)
            self.assertNotEqual(where, absent, key)
            if target not in (tricks.HOME, tricks.TOUR):
                self.assertIn(nav.page_title(app.registry.find(target)), where)

    def test_specimens_are_small_and_made_of_single_cells(self):
        scr = Screen(40, 8)
        for theme in ("syard", "github-light", "turbovision", "mono"):
            pal = themes.THEMES[theme]
            for key in KEYS:
                rows = tricks.ART[key](pal)
                self.assertTrue(1 <= len(rows) <= 5, key)
                for row in rows:
                    self.assertLessEqual(markup.width(row), 34, key)
                    for text, fg, bg, _at in row:
                        for ch in text:
                            self.assertEqual(display_width(ch), 1, (key, ch))
                        for c in (fg, bg):
                            if c is not None:
                                self.assertRegex(color.to_hex(pal, c), "^#[0-9a-f]{6}$")
                    scr.text_spans(0, 0, row, "text", "winBg2", 0, clip=40)

    def test_boxes_in_specimens_close(self):
        pal = themes.THEMES["syard"]
        rows = [markup.plain(r) for r in tricks.ART["inception"](pal)]
        self.assertEqual(len({len(r) for r in rows}), 1)
        rows = [markup.plain(r) for r in tricks.ART["windows"](pal)]
        self.assertEqual({len(r) for r in rows[1:]}, {22})
        self.assertEqual(rows[1].index("╭"), rows[3].index("╰"))
        self.assertEqual(rows[1].rindex("╮"), rows[3].rindex("╯"))
        for key in ("heat", "editor", "wall", "morph", "scene", "bigtype", "thumbs", "glass"):
            rows = [markup.width(r) for r in tricks.ART[key](pal)]
            self.assertEqual(len(set(rows)), 1, key)

    def test_specimens_follow_the_theme(self):
        dark, light = themes.THEMES["syard"], themes.THEMES["github-light"]
        for key in ("heat", "mdpic", "glass", "scene", "bigtype"):
            self.assertNotEqual(tricks.ART[key](dark), tricks.ART[key](light), key)
        # the wall and the fade show other themes: the same under every theme
        for key in ("wall", "morph"):
            self.assertEqual(tricks.ART[key](dark), tricks.ART[key](light), key)
        wall = tricks.ART["wall"](dark)
        tiles = [span for row in wall for span in row if span[0] == "▀▀▀"]
        self.assertEqual(len(tiles), len(themes.ordered()))
        self.assertEqual(tiles[0][2], color.to_hex(themes.THEMES[themes.ordered()[0]], "winBg"))


# --------------------------------------------------------------------------- #
class PageTests(_Case):
    def test_the_page_says_what_it_is(self):
        frame = _frame(self.app)
        self.assertIn("What the framework lacks", frame.row(1))
        self.assertFalse(self.page.guarded)

    def test_the_list_has_the_focus_and_the_card_follows_it(self):
        app, page = self.app, self.page
        self.assertIs(app.focused(), page.index)
        self.assertEqual(page.index.items, [i18n.t("demo.tricks.%s.name" % k) for k in KEYS])
        frame = _frame(app)
        card = page.card
        self.assertIn(i18n.t("demo.tricks.spark.name"), frame.row(card.y)[card.x:])
        self.assertIn("1 / 22", frame.row(card.y))
        frame = _send(app, "DOWN", "DOWN")
        self.assertEqual((page.index.sel, card.index, page.state["sel"]), (2, 2, 2))
        self.assertIn(i18n.t("demo.tricks.mdpic.name"), frame.row(card.y)[card.x:])
        self.assertIn("3 / 22", frame.row(card.y))
        text = "\n".join(frame.row(y)[card.x:card.x + card.w]
                         for y in range(card.y, card.y + card.h))
        self.assertIn(i18n.t("demo.tricks.label.lacks"), text)
        self.assertIn(i18n.t("demo.tricks.mdpic.lacks"), text)
        self.assertIn(i18n.t("demo.tricks.label.how"), text)
        self.assertIn("![alt](ridge.png)", text)                # the specimen
        frame = _send(app, "END")
        self.assertEqual(card.index, 21)
        self.assertIn("22 / 22", frame.row(card.y))

    def test_a_click_marks_an_entry(self):
        app, page = self.app, self.page
        _click(app, page.index.x + 4, page.index.y + 1 + 5)
        self.assertEqual((page.index.sel, page.card.index), (5, 5))

    def test_the_wheel_moves_the_list_wherever_the_focus_is(self):
        app, page = self.app, self.page
        _send(app, ("MOUSE_WHEEL_DOWN", 50, 10, None))
        self.assertEqual((page.index.sel, page.card.index), (1, 1))
        _send(app, "TAB")
        self.assertIs(app.focused(), page.button)
        _send(app, ("MOUSE_WHEEL_DOWN", 50, 10, None), ("MOUSE_WHEEL_DOWN", 50, 10, None))
        self.assertEqual((page.index.sel, page.card.index), (3, 3))
        _send(app, ("MOUSE_WHEEL_UP", 50, 10, None))
        self.assertEqual(page.state["sel"], 2)

    def test_the_mark_outlives_a_remount_and_a_visit(self):
        app = self.app
        self.at("glass")
        app.pm.refresh()
        self.assertEqual((self.page.index.sel, self.page.card.index), (6, 6))
        app.open("scene")
        app.open("tricks")
        self.assertEqual(self.page.index.sel, 6)
        self.assertIn(i18n.t("demo.tricks.glass.name"), _frame(app).row(self.page.card.y))


class LinkTests(_Case):
    def test_enter_opens_the_page(self):
        app = self.app
        frame = self.at("glass")
        self.assertIn(i18n.t("demo.glass.title"), frame.text())
        with mock.patch.dict("demo.kit.assets._gif", {"worker": object()}):
            _send(app, "ENTER")
        self.assertEqual(app.nav.current_id(), "glass")

    def test_the_button_opens_it_too(self):
        app, page = self.app, self.page
        self.at("scene")
        _send(app, "TAB")
        self.assertIs(app.focused(), page.button)
        _send(app, "ENTER")
        self.assertEqual(app.nav.current_id(), "scene")
        app.open("tricks")
        page = self.page
        self.assertEqual(page.index.sel, KEYS.index("scene"))
        _click(app, page.button.x + 3, page.button.y)
        self.assertEqual(app.nav.current_id(), "scene")

    def test_the_card_says_where(self):
        app, page = self.app, self.page
        frame = self.at("scene")
        card = page.card
        text = "\n".join(frame.row(y)[card.x:] for y in range(card.y, card.y + card.h))
        self.assertIn(i18n.t("demo.tricks.label.where"), text)
        self.assertIn("%s · %s" % (i18n.t("demo.scene.title"), nav.section_title("lab")), text)
        self.assertEqual(page.where(app, KEYS.index("thumbs")), i18n.t("demo.tricks.where.home"))
        self.assertEqual(page.where(app, KEYS.index("tour")), i18n.t("demo.tricks.where.tour"))

    def test_home_is_a_target_without_a_registry_entry(self):
        app = self.app
        self.at("thumbs")
        _send(app, "ENTER")
        self.assertIs(app.current_page(), app.home)

    def test_a_page_that_is_not_there_gives_a_toast_and_stays(self):
        app, page = self.app, self.page
        frame = self.at("spark")                                # datagrid: not in this registry
        self.assertIn(markup.plain(markup.parse(i18n.t("demo.tricks.where.absent"))),
                      frame.text())
        with mock.patch.object(app, "toast") as toast:
            _send(app, "ENTER")
            self.assertFalse(page.go(app))
        self.assertEqual(toast.call_count, 2)
        self.assertEqual(toast.call_args[0][0], i18n.t("demo.tricks.where.absent"))
        self.assertEqual(app.nav.current_id(), "tricks")

    def test_the_tour_entry_plays_the_tour(self):
        app = self.app
        self.at("tour")
        with mock.patch.object(nav.Nav, "tour", return_value=True) as tour:
            _send(app, "ENTER")
        tour.assert_called_once_with("play")
        self.assertEqual(app.nav.current_id(), "tricks")
        if nav.tour_module() is None:                           # no tour yet: a toast, no error
            with mock.patch.object(app, "toast") as toast:
                self.assertFalse(self.page.go(app))
            toast.assert_called_once()

    def test_nothing_is_left_behind(self):
        app = self.app
        before = (app.key_capture, app.mouse_capture, app.theme_key)
        app.open("scene")
        app.open("tricks")
        app.open("scene")
        after = (app.key_capture, app.mouse_capture, app.theme_key)
        scene_page = app.current_page()
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[2], after[2])
        app.open("tricks")
        self.assertEqual(app.mouse_capture, before[1])
        self.assertIsNone(scene_page.mandel.worker)


# --------------------------------------------------------------------------- #
class IndexInTheDemoTests(unittest.TestCase):
    """The page in the demo's own registry: last in Lab, reachable at 80x24,
    and every entry opens the page it names."""

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def test_it_is_the_last_page_of_lab(self):
        lab = [i.id for i in demo_registry.discover().by_section()["lab"]]
        # 14 pages everywhere, plus the Shell page where there is a PTY
        self.assertEqual(len(lab), 14 if sys.platform == "win32" else 15)
        self.assertEqual(lab[-1], "tricks")
        self.assertEqual(demo_registry.find("tricks").order, 990)

    def test_home_at_80x24_scrolls_the_lab_list_to_tricks(self):
        app = demo.build(80, 24, static=True)
        home = app.current_page()
        _frame(app)
        _send(app, "RIGHT", "RIGHT", *["DOWN"] * 20)
        lab = [pl for pl in home.lists if pl.section == "lab"][0]
        self.assertEqual(lab.rows[lab.sel].id, "tricks")
        frame = _frame(app)
        self.assertTrue(any(frame.row(y)[lab.x:lab.x + lab.w].strip().endswith(
            i18n.t("demo.tricks.title")) for y in range(lab.y, lab.y + lab.h)))

    def test_the_lab_menu_at_80x24_lists_all_fourteen_pages(self):
        app = demo.build(80, 24, static=True)
        frames = Harness(app, size=(80, 24)).run([["F10"], ["RIGHT"], ["RIGHT", "RIGHT"]], max_ticks=2)
        frame = frames[2]
        for info in demo_registry.discover().by_section()["lab"]:
            self.assertIsNotNone(frame.find(nav.page_title(info)), info.id)

    def test_every_entry_opens_its_page(self):
        app = demo.build(100, 30, static=True, page="tricks")
        _frame(app)
        for n, (key, target) in enumerate(tricks.TRICKS):
            if target in (tricks.HOME, tricks.TOUR):
                continue
            app.current_page().state["sel"] = n
            with mock.patch.dict("demo.kit.assets._gif", {"worker": object()}):
                self.assertTrue(app.current_page().go(app), key)
            self.assertEqual(app.nav.current_id(), target, key)
            app.open("tricks")


# --------------------------------------------------------------------------- #
class CardTests(_Case):
    def plan(self, n, w, h):
        card = tricks.Card(n)
        card.where = "x"
        return card, card.plan(w, h, self.app.palette)

    def test_a_tall_card_has_everything_with_air(self):
        for n in range(len(KEYS)):
            card, rows = self.plan(n, 60, 30)
            kinds = [kind for kind, _payload in rows]
            art = tricks.ART[KEYS[n]](self.app.palette)
            self.assertEqual(kinds[0], "title")
            self.assertEqual(kinds.count("band"), len(art) + 4, KEYS[n])      # two rows of air
            self.assertEqual(kinds.count("gap"), 4)
            missing, how = card.texts(card.text_width(60))
            self.assertEqual(card.text_width(60), 60 - tricks.LABEL)
            self.assertEqual(card.text_width(200), tricks.MEASURE)
            self.assertEqual(kinds.count("text"), len(missing) + len(how) + 1)
            labels = [payload[0] for kind, payload in rows if kind == "text" and payload[0]]
            self.assertEqual(labels, [i18n.t("demo.tricks.label." + k)
                                      for k in ("lacks", "how", "where")])

    def test_a_short_card_gives_up_the_air_then_the_specimen_then_the_gaps(self):
        n = KEYS.index("scene")                                 # five rows of specimen
        card, full = self.plan(n, 60, 40)
        texts = [k for k, _p in full].count("text")
        base = 1 + texts + 3                                    # title, texts, their gaps
        seen = []
        for h in range(40, -1, -1):
            _card, rows = self.plan(n, 60, h)
            kinds = [k for k, _p in rows]
            self.assertLessEqual(len(rows), h)
            seen.append((kinds.count("band"), kinds.count("gap"), kinds.count("text")))
            if h >= base + 1 + 5:
                self.assertEqual(kinds.count("text"), texts, h)
                self.assertGreaterEqual(kinds.count("band"), 5, h)
            elif h >= base:
                self.assertEqual((kinds.count("band"), kinds.count("text")), (0, texts), h)
            elif h >= base - 3:
                self.assertEqual(kinds.count("text"), texts, h)        # only gaps went
        self.assertEqual(seen[0], (9, 4, texts))
        self.assertIn((7, 4, texts), seen)
        self.assertIn((5, 4, texts), seen)
        self.assertIn((0, 3, texts), seen)
        self.assertIn((0, 0, texts), seen)
        self.assertEqual(seen[-1], (0, 0, 0))

    def test_every_entry_is_whole_at_every_size_the_page_takes(self):
        app = self.app
        width, height = tricks.TricksPage.min_size
        for size in ((140, 40), (100, 30), (80, 24), (width, height + 2)):
            _send(app, ("RESIZE", size[0], size[1], None))
            page = self.page
            self.assertFalse(page.guarded, size)
            for n, key in enumerate(KEYS):
                frame = self.at(key)
                card = page.card
                rows = card.plan(card.w, card.h, app.palette)
                missing, how = card.texts(card.text_width(card.w))
                self.assertLessEqual(max(markup.width(r) for r in missing + how), tricks.MEASURE)
                self.assertEqual([k for k, _p in rows].count("text"),
                                 len(missing) + len(how) + 1, (size, key))
                last = markup.plain(how[-1]).strip()
                text = "\n".join(frame.row(y)[card.x:card.x + card.w]
                                 for y in range(card.y, card.y + card.h))
                self.assertIn(last, text, (size, key))
                self.assertEqual(check.bounds_problems(app), [], (size, key))
            if size[1] >= 30:
                self.assertIn("band", [k for k, _p in rows])
        _send(app, ("RESIZE", width - 1, height + 2, None))
        self.assertTrue(self.page.guarded)

    def test_a_card_without_room_draws_nothing_wrong(self):
        scr = Screen(30, 6)
        card = tricks.Card(3)
        for w, h in ((0, 5), (5, 0), (3, 2), (30, 6), (12, 1)):
            card.x, card.y, card.w, card.h = 0, 0, w, h
            card.draw(scr, self.app.palette, self.app, False)


if __name__ == "__main__":
    unittest.main()

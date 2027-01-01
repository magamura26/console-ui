"""
The page designer page (demo/usecases/designer.py): the library's designer
application inside one AppView. It starts on a small sign-up form with
nothing to undo, takes the keys while its view has the focus, keeps its
Design over leaving, a resize and a theme change, builds the form on the
first live entry and ends that at the first key, and opens no file in a
static or recorded run.

Headless: nothing sleeps, nothing reaches a terminal and no file is written.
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
from console_ui import dialogs, i18n  # noqa: E402
from console_ui.designer import Design  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import designer as page_module  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402

FORM = ("widgets", 0, "children")


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _text(frame):
    return "\n".join(frame.row(y) for y in range(frame.rows))


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="designer")
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    @property
    def design(self):
        return self.app.page("designer").design()

    @property
    def inner(self):
        return self.page.view.inner

    def go_live(self, fresh=True):
        """The same app with a clock the test moves, as a person sees it
        (neither static nor recorded); the page mounted again."""
        self.clock = [0.0]
        self.app.static = False
        self.app.recording = False
        self.app.idle_seconds = None
        self.app.clock = lambda: self.clock[0]
        self.app.pm.refresh()
        _frame(self.app)

    def wait(self, seconds, step=0.05):
        end = self.clock[0] + seconds
        got = []
        while self.clock[0] < end - 1e-9:
            self.clock[0] = min(end, self.clock[0] + step)
            got.append(self.app.on_tick())
            _frame(self.app)
        return got


# --------------------------------------------------------------------------- #
class PageTests(_Case):
    def test_the_page_builds_the_designer_over_a_sign_up_form(self):
        page, design = self.page, self.design
        self.assertIsInstance(page, page_module.DesignerPage)
        self.assertFalse(page.guarded)
        view = page.view
        self.assertEqual((self.inner.cols, self.inner.rows), (view.w, view.h))
        self.assertIs(self.inner.designer.design, design)
        self.assertEqual([r.label for r in design.rows()][:3],
                         ["page", "flex", 'label "Create your account"'])
        self.assertEqual(len(design.rows()), 7)
        text = _text(_frame(self.app))
        for word in ("Page", "Widgets", "Properties", "Create your account", "Name", "Email",
                     "Send me the newsletter", "Sign up", "Start over"):
            self.assertIn(word, text)
        self.assertEqual(check.bounds_problems(self.app), [])

    def test_the_form_starts_clean_and_nothing_can_be_undone(self):
        design = self.design
        self.assertFalse(design.dirty)
        self.assertFalse(design.undo())
        self.assertEqual(design.check(), "")
        self.assertEqual(design.selected, ("widgets", 0))

    def test_the_kinds_list_has_the_focus_and_the_view_has_the_outer_one(self):
        self.assertIs(self.app.focused(), self.page.view)
        self.assertIs(self.inner.focused(), self.inner.designer.palette)

    def test_enter_on_the_palette_adds_a_widget(self):
        design = self.design
        before = len(design.rows())
        self.assertNotIn("NEW", _text(_frame(self.app)))
        frame = _send(self.app, "ENTER")                    # the first kind: a badge
        self.assertEqual(len(design.rows()), before + 1)
        self.assertEqual(design.kind_of(design.selected), "widget")
        self.assertEqual(design.node(design.selected)["kind"], "badge")
        self.assertIn("NEW", _text(frame))
        self.assertTrue(design.dirty)

    def test_a_label_set_with_set_prop_shows_in_the_preview(self):
        design, page = self.design, self.page
        self.assertEqual(design.set_prop(FORM + (0,), "text", "Join the club"), "")
        page.view.inner.designer.refresh()
        page.view.refresh()
        text = _text(_frame(self.app))
        self.assertIn("Join the club", text)
        self.assertNotIn("Create your account", text)

    def test_undo_takes_an_added_widget_back(self):
        design = self.design
        rows = len(design.rows())
        _send(self.app, "ENTER")
        self.assertIn("NEW", _text(_frame(self.app)))
        frame = _send(self.app, "CTRL_Z")
        self.assertEqual(len(design.rows()), rows)
        self.assertNotIn("NEW", _text(frame))
        frame = _send(self.app, "CTRL_Y")                   # and redo brings it again
        self.assertEqual(len(design.rows()), rows + 1)
        self.assertIn("NEW", _text(frame))

    def test_tab_goes_through_the_designer_and_not_out_of_the_page(self):
        inner = self.inner
        first = inner.focused()
        _send(self.app, "TAB")
        self.assertIsNot(inner.focused(), first)
        self.assertIs(self.app.focused(), self.page.view)

    def test_escape_f10_and_the_alt_keys_are_the_designers(self):
        app = self.app
        # the menu F10 opens reads on by itself: its Esc comes from the same script
        frames = Harness(app, size=(100, 30)).run([["F10"], ["ESCAPE"], []])
        self.assertTrue([f for f in frames if "About" in _text(f)])     # the designer's menu
        self.assertNotIn("About", _text(frames[-1]))
        self.assertEqual(app.nav.current_id(), "designer")
        _send(app, "ESCAPE")
        self.assertEqual(app.nav.current_id(), "designer")  # Esc did not go back
        _send(app, "ALT_1")                                 # nor did Alt+digit leave
        self.assertEqual(app.nav.current_id(), "designer")

    def test_ctrl_g_leaves_the_view_and_start_over_brings_the_form_back(self):
        app, page = self.app, self.page
        old = self.design
        _send(app, "ENTER", "ENTER")
        self.assertEqual(len(old.rows()), 9)
        _send(app, "CTRL_G")
        self.assertIs(app.focused(), page.again)
        _send(app, "ENTER")                                 # the button: start over
        new = page.design()
        self.assertIsNot(new, old)
        self.assertEqual(len(new.rows()), 7)
        self.assertFalse(new.dirty)
        self.assertIs(page.view.inner.designer.design, new)
        self.assertIs(app.focused(), page.view)
        _send(app, "TAB")
        self.assertIs(app.focused(), page.view)

    def test_f1_is_the_help_of_the_page_not_of_the_designer(self):
        frames = Harness(self.app, size=(100, 30)).run([["F1"], []])
        self.assertIn("the library's own editor", _text(frames[0]))

    def test_f2_goes_home_and_ctrl_q_still_quits(self):
        app = self.app
        with mock.patch.object(app, "quit") as quit_:
            _send(app, "CTRL_Q")
            quit_.assert_called_once_with()
        _send(app, "F2")
        self.assertEqual(app.nav.current_id(), "home")

    def test_the_designers_own_quit_quits_the_demo(self):
        app = self.app
        with mock.patch.object(app, "quit") as quit_:
            self.inner.designer.quit()
            quit_.assert_called_once_with()


# --------------------------------------------------------------------------- #
class KeptTests(_Case):
    def test_the_design_survives_leaving_and_coming_back(self):
        app = self.app
        design = self.design
        _send(app, "ENTER")
        rows = len(design.rows())
        selected = design.selected
        app.open("home")
        _frame(app)
        app.open("designer")
        frame = _frame(app)
        self.assertIs(self.page.design(), design)
        self.assertIs(self.page.view.inner.designer.design, design)
        self.assertEqual(len(design.rows()), rows)
        self.assertEqual(design.selected, selected)
        self.assertIn("NEW", _text(frame))
        _send(app, "CTRL_Z")                                # the history came along
        self.assertEqual(len(design.rows()), rows - 1)

    def test_a_resize_builds_the_view_again_over_the_same_design(self):
        app = self.app
        design = self.design
        _send(app, "ENTER")
        for size in ((120, 34), (80, 24), (100, 30)):
            _send(app, ("RESIZE", size[0], size[1], None))
            self.assertIs(self.page.design(), design)
            self.assertEqual(len(design.rows()), 8)
            self.assertIs(self.page.view.inner.designer.design, design)
            self.assertIn("NEW", _text(_frame(app)))
            self.assertEqual(check.bounds_problems(app), [])

    def test_a_theme_change_keeps_the_design_and_the_inner_theme_follows(self):
        app = self.app
        design = self.design
        _send(app, "ENTER")
        for key in ("github-light", "dracula", "monokai"):
            app.set_theme(key)
            frame = _frame(app)
            self.assertIs(self.page.design(), design)
            self.assertEqual(len(design.rows()), 8)
            self.assertEqual(self.page.view.inner.theme_key, key)
            self.assertIn("NEW", _text(frame))

    def test_nothing_is_saved_on_leave_and_no_dialog_opens_in_a_static_run(self):
        app = self.app
        with mock.patch.object(Design, "save", side_effect=AssertionError("saved")), \
                mock.patch.object(Design, "open", side_effect=AssertionError("opened")), \
                mock.patch.object(dialogs, "file_dialog",
                                  side_effect=AssertionError("a file dialog")):
            _send(app, "ENTER", "CTRL_S", "CTRL_O")
            self.inner.designer.save()
            self.inner.designer.save(ask=True)
            self.inner.designer.open()
            app.open("home")
            _frame(app)
            app.open("designer")
            _frame(app)

    def test_leaving_takes_the_key_capture_and_the_tick_rate_back(self):
        app = self.app
        base = app.base_tick_interval
        self.assertEqual(app.tick_interval, page_module.DesignerPage.tick_interval)
        keys = self.page._keys
        self.assertIn(keys, app.nav.captures())
        app.open("guide")                                   # a page with no rate of its own
        _frame(app)
        self.assertNotIn(keys, app.nav.captures())
        self.assertEqual(app.tick_interval, base)


# --------------------------------------------------------------------------- #
class FilesTests(_Case):
    def recording(self):
        self.app.static = False
        self.app.recording = True
        self.app.pm.refresh()
        _frame(self.app)

    def test_ctrl_s_and_ctrl_o_open_nothing_in_a_recorded_run(self):
        self.recording()
        with mock.patch.object(dialogs, "file_dialog",
                               side_effect=AssertionError("a file dialog")) as dlg:
            frame = _send(self.app, "CTRL_S")
            self.assertIn("No files in this run", _text(frame))
            _send(self.app, "CTRL_O")
            self.assertEqual(dlg.call_count, 0)
        self.assertIs(self.app.current_page(), self.page)

    def test_the_menu_commands_open_nothing_either(self):
        self.recording()
        ctl = self.inner.designer
        with mock.patch.object(dialogs, "file_dialog",
                               side_effect=AssertionError("a file dialog")):
            self.assertFalse(ctl.save())
            self.assertFalse(ctl.save(ask=True))
            self.assertFalse(ctl.open())

    def test_ctrl_s_and_ctrl_o_are_spent_when_the_view_does_not_have_the_focus(self):
        self.recording()
        _send(self.app, "CTRL_G")
        self.assertIsNot(self.app.focused(), self.page.view)
        with mock.patch.object(dialogs, "file_dialog",
                               side_effect=AssertionError("a file dialog")):
            _send(self.app, "CTRL_S", "CTRL_O")

    def test_in_a_live_run_ctrl_s_and_ctrl_o_are_the_designers_own(self):
        self.go_live()
        with mock.patch.object(dialogs, "file_dialog", return_value=None) as dlg:
            _send(self.app, "CTRL_S")
            self.assertEqual(dlg.call_count, 1)
            self.assertEqual(dlg.call_args[1].get("mode"), "save")
            self.assertIs(dlg.call_args[1].get("ask_overwrite"), True)
            _send(self.app, "CTRL_O")
            self.assertEqual(dlg.call_count, 2)
            self.assertEqual(dlg.call_args[1].get("mode"), "open")


# --------------------------------------------------------------------------- #
class ArrivalTests(_Case):
    def test_a_static_run_shows_the_finished_form(self):
        self.assertIsNone(self.page.state.get("build"))
        self.assertEqual(len(self.design.rows()), 7)

    def test_the_form_builds_itself_on_the_first_live_entry(self):
        self.go_live()
        self.assertEqual(len(self.design.rows()), 2)        # the page and the empty form
        self.assertNotIn("Sign up", _text(_frame(self.app)))
        self.wait(0.5)
        mid = len(self.design.rows())
        self.assertTrue(2 < mid < 7, mid)
        self.assertIn("Create your account", _text(_frame(self.app)))
        got = self.wait(1.0)
        self.assertEqual(len(self.design.rows()), 7)
        self.assertEqual(self.design.doc, page_module.starter().doc)
        self.assertFalse(self.design.dirty)
        self.assertFalse(self.design.undo())
        self.assertIn("Sign up", _text(_frame(self.app)))
        self.assertIsNone(self.page.state.get("build"))
        self.assertEqual(got[-5:], [False] * 5)             # at rest 1.5 s after entry
        self.assertEqual(check.bounds_problems(self.app), [])

    def test_a_key_during_the_arrival_ends_it_and_is_the_designers(self):
        self.go_live()
        self.wait(0.3)
        self.assertLess(len(self.design.rows()), 7)
        _send(self.app, "ENTER")
        self.assertEqual(len(self.design.rows()), 8)        # the whole form, and a badge
        self.assertIsNone(self.page.state.get("build"))
        self.assertEqual(self.design.doc["widgets"][0]["children"][-1]["kind"], "badge")
        self.assertEqual(self.design.undo(), True)
        self.assertEqual(len(self.design.rows()), 7)

    def test_leaving_during_the_arrival_leaves_the_whole_form(self):
        self.go_live()
        self.wait(0.3)
        self.app.open("home")
        _frame(self.app)
        self.assertEqual(len(self.design.rows()), 7)
        self.app.open("designer")
        _frame(self.app)
        self.assertEqual(len(self.design.rows()), 7)
        self.assertIsNone(self.page.state.get("build"))

    def test_a_resize_during_the_arrival_goes_on_building_and_does_not_start_again(self):
        self.go_live()
        self.wait(0.3)
        _send(self.app, ("RESIZE", 90, 28, None))
        self.assertLess(len(self.design.rows()), 7)
        self.assertIsNotNone(self.page.state.get("build"))
        self.wait(1.2)
        self.assertEqual(len(self.design.rows()), 7)
        self.assertEqual(self.design.doc, page_module.starter().doc)

    def test_a_remount_during_the_arrival_ends_it(self):
        self.go_live()
        self.wait(0.3)
        _send(self.app, ("RESIZE", 60, 16, None))           # the size card
        _send(self.app, ("RESIZE", 100, 30, None))          # mounted again
        self.assertEqual(len(self.design.rows()), 7)
        self.assertIsNone(self.page.state.get("build"))

    def test_it_plays_once(self):
        self.go_live()
        self.wait(1.5)
        self.app.open("home")
        _frame(self.app)
        self.app.open("designer")
        _frame(self.app)
        self.assertEqual(len(self.design.rows()), 7)
        self.assertIsNone(self.page.state.get("build"))


# --------------------------------------------------------------------------- #
class SizeTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def test_the_form_is_whole_at_the_smallest_size_and_one_less_shows_the_size_card(self):
        cols, rows = page_module.DesignerPage.min_size
        self.assertLessEqual(cols, 100)
        self.assertLessEqual(rows, 28)
        app = demo.build(cols, rows + 2, static=True, page="designer")
        text = _text(_frame(app))
        self.assertFalse(app.current_page().guarded)
        for word in ("Page", "Widgets", "Properties", "Preview", "Create your account", "Name",
                     "Email", "Send me the newsletter", "Sign up", "Start over"):
            self.assertIn(word, text)
        self.assertEqual(check.bounds_problems(app), [])
        for size in ((cols - 1, rows + 2), (cols, rows + 1)):
            app = demo.build(size[0], size[1], static=True, page="designer")
            _frame(app)
            self.assertTrue(app.current_page().guarded, size)

    def test_it_composes_in_every_language_at_two_sizes(self):
        for lang in ("en", "hu", "de", "es", "fr"):
            for size in ((100, 30), (80, 24)):
                with self.subTest(lang=lang, size=size):
                    i18n.reset()
                    os.environ["CONUI_LANG"] = lang
                    app = demo.build(size[0], size[1], static=True, page="designer")
                    frame = _frame(app)
                    rows = [frame.row(y) for y in range(frame.rows)]
                    self.assertIn(i18n.t("demo.designer.reset").strip(), rows[-2])
                    self.assertNotIn("…", rows[-2].rstrip()[-3:])
                    self.assertEqual(check.bounds_problems(app), [])
                    text = "\n".join(rows)
                    for key in ("title", "news"):               # the form is in that language
                        self.assertIn(i18n.t("demo.designer.form." + key), text)
        os.environ.pop("CONUI_LANG", None)


class IdleTests(unittest.TestCase):
    def test_a_recorded_run_and_a_live_run_write_nothing_after_the_arrival(self):
        for live in (False, True):
            with self.subTest(live=live):
                _app, nbytes, composed = idle_run("designer", live_app=live)
                self.assertEqual(nbytes, 0)
                self.assertEqual(composed, 0)


if __name__ == "__main__":
    unittest.main()

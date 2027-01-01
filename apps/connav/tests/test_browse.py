"""Tests of the file dialog behind the path fields: which field has its button,
where the dialog starts, and what becomes of its answer.

The dialog itself is the library's and has its own tests. Here a function
stands in for it: the real one asks every drive of the machine for its free
space."""
import os
from unittest import mock

import test_sftp_screens
from connav_support import WINDOWS
from screen_support import core, unittest
from test_fileops import typed

from apps.connav.core import places, programs, state
from apps.connav.features import fileops

#: The end of a field and its button.
BUTTON = "\u2595 \u2026"


def run(name):
    return lambda s: s.app.post(s.app.run_action, name)


class Browse(test_sftp_screens.SiteCase):
    def setUp(self):
        super().setUp()
        self.folder("c")
        # no test is about how fast the disk answers
        patch = mock.patch.object(places, "GLANCE", 60.0)
        patch.start()
        self.addCleanup(patch.stop)

    def screen(self, *answers, at=()):
        """A screen whose file dialog gives ``answers``, one after the other;
        ``self.asked``: ``(start, mode, name)`` of every time."""
        s = super().screen(*at)
        self.asked, left = [], list(answers)

        def dialog(title, start=".", mode="open", filters=None, *, name="", ask_overwrite=False,
                   links=True):
            self.assertFalse(ask_overwrite)     # ConNAV asks that itself
            self.assertTrue(callable(links))    # the library follows none by itself
            self.links = links
            self.asked.append((start, mode, name))
            return left.pop(0)
        s.app.file_dialog = dialog
        return s

    # ---- a destination -----------------------------------------------------------------
    def test_the_answer_lands_in_the_field_of_a_copy(self):
        s = self.screen(self.path("c"))
        s.play(s.to("one.txt"), "F5", s.shot, "F4", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(BUTTON))
        self.assertTrue(s.shots[1].find(self.path("c")))
        self.assertEqual(self.asked, [(self.path("b"), "dir", "")])
        self.assertEqual(self.read("c", "one.txt"), b"x" * 30)

    def test_a_click_on_the_button(self):
        s = self.screen(self.path("c"))
        s.play(s.to("one.txt"), "F5", s.shot, "ESCAPE")
        x, y = s.shots[0].find(BUTTON)
        s.play("F5", ("MOUSE_DOWN", x + 2, y, 0), ("MOUSE_UP", x + 2, y, 0), "ENTER")
        self.assertEqual(self.asked, [(self.path("b"), "dir", "")])
        self.assertEqual(self.read("c", "one.txt"), b"x" * 30)

    def test_where_the_dialog_starts(self):
        s = self.screen(*[None] * 6)
        for said, start in (("sub", self.path("a", "sub")), ("sub" + os.sep, self.path("a", "sub")),
                            (os.path.join("sub", "new"), self.path("a", "sub")),
                            (os.path.join("none", "new"), self.path("a")),
                            ("", self.path("a")), ("sftp:box/x", self.path("a"))):
            with self.subTest(said):
                s.play(s.to("one.txt"), "F5", typed(said) if said else run_clear, "F4", s.shot,
                       "ESCAPE")
                self.assertEqual(self.asked.pop(), (start, "dir", ""))
                self.assertTrue(s.shots[-1].find(said))         # no answer changes nothing

    def test_a_folder_behind_a_link_that_leads_away_is_not_started_in(self):
        eng = self.counting()
        s = self.screen(None)
        eng.away.add(self.loc("a", "sub"))
        s.play(s.to("one.txt"), "F5", typed("sub"), "F4", "ESCAPE")
        self.assertEqual(self.asked, [(self.path("a"), "dir", "")])

    def test_a_link_is_followed_as_in_a_panel(self):
        """The function the dialog gets, for links that stay here and others."""
        eng = self.counting()
        s = self.screen(None, None)
        s.play(s.to("one.txt"), "F5", "F4", "ESCAPE")
        away = self.path("a", "sub")
        self.assertTrue(self.links(away))
        eng.away.add(self.loc("a", "sub"))
        self.assertFalse(self.links(away))
        self.assertFalse(self.links(os.path.join(away, "deep")))
        self.assertTrue(self.links(self.path("a", "gone")))     # nothing there, and it is here
        if WINDOWS:
            self.assertFalse(self.links(self.path("a", "sub.")))
        # the user said yes to that link in a panel
        found = places.way(eng, core, self.loc("a", "sub"))
        s.app.allowed.add(found.block)
        s.play(s.to("one.txt"), "F5", "F4", "ESCAPE")
        self.assertTrue(self.links(away))
        self.assertNotIn(self.loc("a", "sub"), eng.listed)

    def test_no_button_in_an_archive(self):
        self.zip(a__txt=b"packed")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER", s.to("a.txt"), "F5", "F4", s.shot, "ENTER")
        self.assertIsNone(s.shots[0].find(BUTTON))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.read("b", "a.txt"), b"packed")

    def test_no_button_on_a_site(self):
        self.sites(test_sftp_screens.BOX)
        s = self.connected(self.screen())
        s.play(s.to("a.txt"), "F5", "F4", s.shot, "ENTER")
        self.assertIsNone(s.shots[0].find(BUTTON))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.read("b", "a.txt"), b"from the server\n")

    def test_no_button_where_the_folder_is_on_a_server(self):
        eng = self.counting(self.loc("b"))
        s = self.screen()
        self.assertFalse(places.on_disk(eng, core, self.loc("b")))
        self.assertFalse(fileops.browser(s.app, self.loc("b"), "dir", "x", None, None))
        self.assertTrue(fileops.browser(s.app, self.loc("a"), "dir", "x", None, None))

    def test_a_file_to_pack_into(self):
        s = self.screen(self.path("c", "mine.zip"))
        s.play(s.to("one.txt"), "SHIFT_F1", "F4", "ENTER")
        self.assertEqual([one[:2] for one in self.asked], [(self.path("b"), "save")])
        self.assertTrue(self.asked[0][2].endswith(".zip"), self.asked)
        self.assertTrue(os.path.isfile(self.path("c", "mine.zip")))

    # ---- the other fields ---------------------------------------------------------------
    def test_go_to_folder(self):
        s = self.screen(self.path("c"))
        s.play(run("pane.go_to"), "F4", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(self.path("c")))
        self.assertEqual(self.asked, [(self.path("a"), "dir", "")])
        self.assertEqual(s.left.location, self.loc("c"))

    def test_the_folder_of_a_hotlist_entry(self):
        state.save("hotlist", {"version": 1, "bookmarks": {},
                               "entries": [{"name": "it", "path": self.loc("b")}]})
        s = self.screen(self.path("c"))
        s.play("CTRL_D", "F4", "TAB", "F4", "ENTER", "ESCAPE")
        self.assertEqual(self.asked, [(self.path("b"), "dir", "")])
        self.assertEqual(state.load("hotlist")["entries"], [{"name": "it", "path": self.loc("c")}])

    def test_the_sides_of_a_compare(self):
        s = self.screen(self.path("c"))
        s.play("SHIFT_F3", "F4", s.shot, "ESCAPE")
        self.assertEqual(self.asked, [(self.path("a"), "dir", "")])
        self.assertTrue(s.shots[0].find(os.sep + "c " + BUTTON))

    def test_the_program_of_the_editor(self):
        name = self.path("c", "my tool.exe")
        self.file(name)
        self.settings(viewer="external", viewer_command="old -x {file}")
        s = self.screen(name)
        s.play(run("options.programs"), "TAB", "F4", "ENTER")
        self.assertEqual(self.asked, [(self.path("a"), "open", "")])
        said = state.settings()["viewer_command"]
        self.assertEqual(programs.split(said), [name, "-x", "{file}"])
        self.assertTrue(said.endswith(" -x {file}"), said)

    def test_the_program_in_a_command(self):
        path = "C:\\a b\\p.exe" if WINDOWS else "/a b/it's"
        for said, rest in (("", ""), ("old", ""), ('"o l d" -x  {file}', " -x  {file}"),
                           (" old\t-x", "\t-x"), ('o"l d"x "{file}"', ' "{file}"')):
            with self.subTest(said):
                new = programs.with_program(said, path)
                self.assertTrue(new.endswith(rest))
                self.assertEqual(programs.split(new), [path] + programs.split("x" + rest)[1:])
                self.assertEqual(programs.named(new), path)
        self.assertIsNone(programs.named("old -x"))
        self.assertIsNone(programs.named('"open'))

    def test_a_disk_that_sleeps_is_passed_over(self):
        s = self.screen()
        with mock.patch.object(places, "folder_at", side_effect=[("timed-out", None),
                                                                 (None, None)]):
            self.assertEqual(places.there(s.app.engine, core, [self.loc("b"), self.loc("a")]),
                             (self.path("a"), None))


def run_clear(s):
    """The text of the field goes."""
    s._batches[:0] = [["END"], ["SHIFT_HOME"], ["DELETE"]]


if __name__ == "__main__":
    unittest.main()

"""F1: every action of the registry has a line in it.

The help is built from the registry, so a command that a feature adds gets its
line by itself. Walked here: the panels, the desk and each kind of window. A
command that the menus leave out in the one mode (``shown``) has its line in
the other."""
import os
import unittest

from apps.connav import text
from apps.connav.ui.viewer import DocumentWindow

from screen_support import ScreenCase


class Help(ScreenCase):

    def lines_of(self, s):
        """The ids that have a line in the help that is up now."""
        rows = s.app.help_rows()
        for aid, line in rows:
            if aid is not None:
                title = s.app.actions.get(aid).title()
                self.assertTrue(title.strip(), aid)
                self.assertNotEqual(title, "act." + aid)
                self.assertIn(title, line, aid)
        return {aid for aid, _line in rows if aid is not None}

    def test_every_action_has_a_line(self):
        s = self.screen()
        named = self.lines_of(s)
        listed = {cmd.id for cmd in s.app.commands.values() if cmd.listed(s.app)}
        s.play("ALT_F9")
        named |= self.lines_of(s)
        listed |= {cmd.id for cmd in s.app.commands.values() if cmd.listed(s.app)}
        # what no menu of this system has in either mode: conmux on Windows
        hidden = set(s.app.commands) - listed
        self.assertEqual(hidden, {"desk.conmux"} if os.name == "nt" else set())
        every = {action.id for action in s.app.actions.all()} | set(s.app.commands)
        self.assertEqual(sorted(every - named - hidden), [])
        self.assertGreater(len(every), 250)

    def test_every_page_and_kind_has_its_texts(self):
        s = self.screen()
        for name in s.app.HELP_PAGES:
            self.assertTrue(text.has("help.page." + name), name)
            self.assertTrue(text.has("help.page.%s.text" % name), name)
        for action in s.app.actions.all():
            if action.id not in s.app.commands:
                kind = action.id.partition(".")[0]
                self.assertTrue(text.has("help.kind." + kind), kind)

    def test_the_keys_in_front_come_first(self):
        s = self.screen()
        self.file("a/one.txt", data=b"x\n")
        s.play("CTRL_R", s.to("one.txt"), "F3")
        self.assertIsInstance(s.app.front, DocumentWindow)
        rows = s.app.help_rows()
        first = [aid for aid, _line in rows if aid is not None][0]
        self.assertTrue(first.startswith("doc."), first)


if __name__ == "__main__":
    unittest.main()

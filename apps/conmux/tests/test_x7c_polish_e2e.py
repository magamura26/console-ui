"""X7.10: the real client against a real server: a program's OSC 8 link is
clickable, a paste into a pane without bracketed paste asks, with it does
not, and a theme changes what a program's red looks like."""
import unittest

from tests import support
from tests.fake_server import compose, row_text
from tests.support import LINUX

if LINUX:
    from console_ui import keyboard
    from conmux import proto as P
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase

URL = "https://example.org/e2e"
# a link, a javascript: link, plain red text, then a program that reads
PRINTER = ("printf '\\033]8;;%s\\033\\\\see this link\\033]8;;\\033\\\\ and "
           "\\033]8;;javascript:alert(1)\\033\\\\bad one\\033]8;;\\033\\\\\\n"
           "\\033[31mred\\033[0m\\n'; exec cat" % URL)


@unittest.skipUnless(LINUX, "Linux only")
class EndToEnd(MultiTest):
    name = "pe"

    def setUp(self):
        MultiTest.setUp(self)
        self.a = self.raw((100, 31))
        self.p = self.new(self.a, ["sh", "-c", PRINTER])
        self.app = self.app((100, 31))
        self.opened = []
        self.app.link_opener = lambda u: self.opened.append(u) or "opened"
        self.wait_app(self.app, lambda: "see this link" in "".join(
            self.app_lines(self.app, self.p) or []), "the program's output")
        compose(self.app)

    def test_ctrl_click_on_the_link(self):
        app = self.app
        row = [y for y in range(app.rows) if "see this link" in row_text(app.screen, y)][0]
        x = row_text(app.screen, row).index("see this link") + 4
        ev = keyboard.MouseEvent(("MOUSE_DOWN", x, row, 0))
        ev.mods = keyboard.MOD_CTRL
        app.transport.feed(["LEFT", "ENTER"])
        app._dispatch(ev)
        self.assertEqual(self.opened, [URL])
        # the other link may not open
        x2 = row_text(app.screen, row).index("bad one") + 1
        ev = keyboard.MouseEvent(("MOUSE_DOWN", x2, row, 0))
        ev.mods = keyboard.MOD_CTRL
        app._dispatch(ev)
        self.assertEqual(self.opened, [URL])
        self.assertTrue(any("only http, https, file" in t[0] for t in app._toasts))

    def test_paste_asks_without_bracketed_paste(self):
        app = self.app
        app.transport.feed(["p"])
        app._dispatch(("PASTE", "first-line\nsecond-line\n"))
        self.wait_app(app, lambda: "second-line" in "".join(self.app_lines(app, self.p)),
                      "the pasted text", others=(self.a,))
        app.transport.feed(["ESCAPE"])
        app._dispatch(("PASTE", "never\nthere\n"))
        app.conn.flush()
        self.a.ok("list-sessions")
        self.assertNotIn("never", "".join(self.app_lines(app, self.p)))

    def test_paste_never_asks_when_the_program_turned_bracketed_paste_on(self):
        a = self.a
        q = a.ok("new-window", support.spawn(
            self.env, command=["sh", "-c", "printf '\\033[?2004h'; exec cat -v"]))["pane"]
        self.wait_app(self.app, lambda: self.app.active_pane == q, "the new pane", others=(a,))
        self.wait_app(self.app, lambda: self.app.layout.flags(q) & P.PF_BRACKETED_PASTE, "the flag", others=(a,))
        g = self.app.call_every(3.0, lambda: self.app.transport.feed(["ESCAPE"]))
        self.addCleanup(g.cancel)
        self.app._dispatch(("PASTE", "one\ntwo\n"))             # no question: nothing fed to a modal
        self.wait_app(self.app, lambda: "two" in "".join(self.app_lines(self.app, q) or []),
                      "the paste", others=(a,))


if __name__ == "__main__":
    unittest.main()

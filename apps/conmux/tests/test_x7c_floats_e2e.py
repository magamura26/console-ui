"""X7.1: the real client against a real server: a floating pane from the
keyboard, moved and resized with the mouse, closed with its button; what is
drawn under it after it moves."""
import unittest

from tests import support
from tests.fake_server import compose, row_text
from tests.support import LINUX

if LINUX:
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase


@unittest.skipUnless(LINUX, "Linux only")
class EndToEnd(MultiTest):
    name = "fe"

    def setUp(self):
        MultiTest.setUp(self)
        self.a = self.raw((100, 31))
        self.p = self.new(self.a, ["sh", "-c", "exec cat"])
        self.app = self.app((100, 31))
        self.wait_app(self.app, lambda: self.app.active_pane == self.p and
                      self.app_lines(self.app, self.p) is not None, "the first frame")

    def rect(self, pane):
        lay = self.app.layout
        return lay.float_rects.get(pane) if lay is not None else None

    def test_keyboard_mouse_and_what_is_under_it(self):
        app = self.app
        app.handle_key("CTRL_B")
        app.handle_key("u")
        self.wait_app(app, lambda: app.layout is not None and len(app.layout.floating) == 1,
                      "the floating pane")
        f = app.layout.floating[0]
        self.assertEqual(app.active_pane, f)
        self.assertEqual(self.rect(f)[2:], (60, 18))                # 60% of 100 x 30
        self.wait_app(app, lambda: self.app_lines(app, f) is not None, "its frame")
        v = app.views[f]
        r = self.rect(f)
        self.assertEqual((v.x, v.y, v.w, v.h), (r[0] + 1, r[1] + 1, 58, 16))
        # typing goes to the floating pane
        for ch in "float-text":
            app.handle_key(ch)
        app.handle_key("ENTER")
        self.wait_app(app, lambda: "float-text" in "".join(self.app_lines(app, f)), "the echo")
        # the pane under it prints meanwhile
        for ch in "under":
            self.a.key(self.p, ch)
        self.a.key(self.p, "ENTER")
        self.wait_app(app, lambda: "under" in "".join(self.app_lines(app, self.p)), "output below")
        scr = compose(app)
        self.assertIn("float-text", row_text(scr, r[1] + 1, r[0] + 1, r[0] + 59))
        # drag the title bar: the server's rectangle follows, the old place shows the tiled pane
        tx, ty = r[0] + 10, r[1]
        app._dispatch(("MOUSE_DOWN", tx, ty, 0))
        app._dispatch(("MOUSE_DRAG", tx - 5, ty + 4, 0))
        app._dispatch(("MOUSE_UP", tx - 5, ty + 4, 0))
        want = (r[0] - 5, r[1] + 4, r[2], r[3])
        self.assertEqual(self.rect(f), want)
        self.wait_app(app, lambda: self.a.layout is not None and
                      [x["rect"] for x in self.a.layout["windows"][0]["floating"]] == [list(want)]
                      and app.layout.float_rects[f] == want, "the move to reach the server",
                      others=(self.a,))
        self.a.wait(lambda: [x["rect"] for x in self.a.layout["windows"][0]["floating"]]
                    == [list(want)])
        scr = compose(app)
        # the cells the float left: the tiled pane's text ("under" on its second row) is back
        self.assertEqual(row_text(scr, 1, 0, 5), "under")
        self.assertEqual(row_text(scr, 1 + 0, 5, 6), " ")
        # resize with the grip
        gx, gy = want[0] + want[2] - 1, want[1] + want[3] - 1
        app._dispatch(("MOUSE_DOWN", gx, gy, 0))
        app._dispatch(("MOUSE_DRAG", gx - 20, gy - 6, 0))
        app._dispatch(("MOUSE_UP", gx - 20, gy - 6, 0))
        self.wait_app(app, lambda: app.views[f].w == 38 and app.views[f].h == 10, "the resize")
        self.wait_app(app, lambda: app.sources[f].mirror.cols == 38 and
                      app.sources[f].mirror.height == 10, "the pane at its new size",
                      others=(self.a,))
        # the close button
        r = self.rect(f)
        app._dispatch(("MOUSE_DOWN", r[0] + r[2] - 3, r[1], 0))
        app._dispatch(("MOUSE_UP", r[0] + r[2] - 3, r[1], 0))
        self.wait_app(app, lambda: not app.layout.floating and f not in app.views
                      and app.active_pane == self.p, "the float to close")
        self.assertEqual(self.a.ok("list-panes", {})["panes"][0]["id"], self.p)
        self.assertEqual(len(self.a.ok("list-panes", {})["panes"]), 1)

    def test_a_popup_from_the_keyboard_closes_with_its_command(self):
        app = self.app
        app.transport.feed(list("sh -c 'echo ran-it; sleep 0.4'") + ["ENTER"])
        app.handle_key("CTRL_B")
        app.handle_key("Q")
        self.wait_app(app, lambda: app.layout is not None and len(app.layout.floating) == 1,
                      "the popup")
        f = app.layout.floating[0]
        self.wait_app(app, lambda: "ran-it" in "".join(self.app_lines(app, f) or []), "its output")
        self.wait_app(app, lambda: not app.layout.floating, "the popup to close")
        self.assertEqual(app.active_pane, self.p)
        self.assertIsNone(app.exit_message)


if __name__ == "__main__":
    unittest.main()

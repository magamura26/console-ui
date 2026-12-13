"""X7.11: the real client against a real server: open the overview with its
key, see both windows as dots, jump with the arrows and Enter, and nothing
is left running afterwards."""
import unittest

from tests import support
from tests.fake_server import row_text
from tests.support import LINUX

if LINUX:
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase


def braille_cells(app):
    n = 0
    for y in range(app.rows):
        n += sum(1 for ch in row_text(app.screen, y) if 0x2801 <= ord(ch) <= 0x28FF)
    return n


@unittest.skipUnless(LINUX, "Linux only")
class EndToEnd(MultiTest):
    name = "oe"

    def test_open_look_and_jump(self):
        a = self.raw((120, 41))
        p1 = self.new(a, ["sh", "-c", "exec cat"], name="first")

        def fill(p):
            a.wait(lambda: p in a.mirrors)
            for _ in range(6):
                a.type(p, "dots dots dots dots dots dots dots dots dots\r")
            a.wait_text(p, "dots dots")
        fill(p1)
        w2 = a.ok("new-window", support.spawn(self.env, command=["sh", "-c", "exec cat"],
                                              name="second"))
        p2 = w2["pane"]
        fill(p2)
        app = self.app((120, 41))
        self.wait_app(app, lambda: app.layout is not None and app.layout.window_id == w2["window"]
                      and self.app_lines(app, p2) is not None, "the second window")
        seen = []

        def look():
            app.repaint()
            text = "\n".join(row_text(app.screen, y) for y in range(app.rows))
            if "0:sh" in text and "1:second *" in text and braille_cells(app) > 40:
                seen.append(text)
                app.transport.feed(["LEFT", "ENTER"])
                h.cancel()
        h = app.call_every(0.1, look)
        g = app.call_later(15, lambda: (seen.append("TIMEOUT\n" + "\n".join(
            row_text(app.screen, y) for y in range(app.rows))), app.transport.feed(["ESCAPE"])))
        self.addCleanup(g.cancel)
        app.handle_key("CTRL_B")
        app.handle_key("W")
        self.assertTrue(seen and not seen[0].startswith("TIMEOUT"), seen)
        self.assertIn("Overview: session", seen[0])
        self.wait_app(app, lambda: app.layout.window_id != w2["window"], "the jump", others=(a,))
        self.assertEqual(app.layout.window["index"], 0)
        self.assertIsNone(app.ov_panel)
        # closed: the server has no timer for it any more and counts nothing
        stats = a.ok("stats")
        end = 0
        while stats["timers"] and end < 100:
            a.pump(0.1)
            stats = a.ok("stats")
            end += 1
        self.assertEqual(stats["overview"]["open"], 0)
        t = stats["overview"]["ticks"]
        a.pump(1.2)
        self.assertEqual(a.ok("stats")["overview"]["ticks"], t)


if __name__ == "__main__":
    unittest.main()

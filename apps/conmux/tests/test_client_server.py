"""The real client app (headless, PipeTransport) against a real foreground
server (``support.ServerProc``, Linux only): new and the first paint of a
shell prompt, a typed command echoed with its output, split, select-pane,
zoom, resize, kill-pane, detach and reattach with the screen intact, the
server going away."""
import select
import sys
import time
import unittest

from tests.fake_server import isolate_env, row_text

LINUX = sys.platform.startswith("linux")
PREFIX = "CTRL_B"
COLS, ROWS = 100, 31


@unittest.skipUnless(LINUX, "the server is Linux only")
class RealServer(unittest.TestCase):
    def setUp(self):
        from tests.support import ServerProc, TempEnv
        isolate_env(self)
        self.env = TempEnv()
        self.addCleanup(self.env.close)
        self.srv = ServerProc(self.env, "t")
        self.addCleanup(self.srv.stop)

    def client(self, session=None, new=True):
        from console_ui.transport import PipeTransport
        from conmux.client_app import STATUS_ROWS, ClientApp
        from conmux.client_conn import Connection
        from tests.support import spawn
        app = ClientApp(transport=PipeTransport(COLS, ROWS), cfg={})
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), session=session, new=new,
                       status_rows=STATUS_ROWS)
        app.conn = conn
        if new:
            app.startup = ("new", spawn(self.env, name="work", command=["sh"]))
        self.addCleanup(app.stop)
        app.start()
        return app

    def wait(self, app, pred, what, timeout=15.0):
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            if left <= 0:
                self.fail("timed out waiting for %s\nserver log:\n%s" % (what, self.srv.log()))
            if app.conn.closed:
                self.fail("connection closed while waiting for %s: %s" % (what, app.exit_message))
            select.select([app.conn.sock], [], [], min(left, 0.5))
            app.on_readable()
            if app.conn.pending:
                app.conn.flush()

    def screen_text(self, app):
        app.repaint()
        return [row_text(app.screen, y) for y in range(app.rows)]

    def pane_text(self, app, pane):
        m = app.sources[pane].mirror
        return ["".join(r[0]).rstrip() for r in m.rows] if m.valid else []

    def prompt(self, app, pane):
        return any(line.endswith("$") or line.endswith("#") for line in self.pane_text(app, pane))

    def keys(self, app, *keys):
        for k in keys:
            app._dispatch(k)
        app.conn.flush()

    def test_full_session(self):
        app = self.client()
        self.wait(app, lambda: app.layout is not None and app.active_pane
                  and app.active_pane in app.sources and app.sources[app.active_pane].mirror.valid,
                  "the first layout and keyframe")
        self.assertEqual(app.layout.session_name, "work")
        self.assertEqual((app.layout.cols, app.layout.rows), (COLS, ROWS - 1))
        p1 = app.active_pane
        self.wait(app, lambda: self.prompt(app, p1), "a shell prompt")
        scr = self.screen_text(app)
        self.assertTrue(any(l.rstrip().endswith("$") or l.rstrip().endswith("#") for l in scr[:30]))
        self.assertTrue(scr[ROWS - 1].startswith("[work] 0:"))

        # a typed command: echoed, and its output on a line of its own
        self.keys(app, *list("echo hi-$((40+2))"), "ENTER")
        self.wait(app, lambda: "hi-42" in self.pane_text(app, p1), "the command's output")
        self.assertTrue(any("echo hi-$((40+2))" in l for l in self.pane_text(app, p1)))
        self.assertIn("hi-42", [l.strip() for l in self.screen_text(app)[:30]])
        self.assertGreaterEqual(len(app.conn.latency.samples), 1)

        # split: two panes, both with a shell
        self.keys(app, PREFIX, "%")
        self.wait(app, lambda: len(app.layout.rects) == 2, "the split")
        p2 = [p for p in app.layout.rects if p != p1][0]
        self.wait(app, lambda: p2 in app.sources and self.prompt(app, p2), "the second shell")
        r1, r2 = app.layout.rects[p1], app.layout.rects[p2]
        self.assertLess(r1[0], r2[0])                 # side by side
        self.assertEqual(app.views[p2].w, r2[2])
        scr = self.screen_text(app)
        self.assertEqual(scr[5][r2[0] - 1], "│")       # the shared border

        # select-pane by direction
        act = app.layout.active_pane
        other = p1 if act == p2 else p2
        self.keys(app, PREFIX, "LEFT" if other == p1 else "RIGHT")
        app._repeat_until = 0.0
        self.wait(app, lambda: app.layout.active_pane == other, "select-pane")

        # resize: the active pane grows by one column
        w0 = app.layout.rects[other][2]
        self.keys(app, PREFIX, "CTRL_RIGHT")
        app._repeat_until = 0.0
        self.wait(app, lambda: app.layout.rects[other][2] == w0 + 1, "resize-pane")

        # zoom and back
        self.keys(app, PREFIX, "z")
        self.wait(app, lambda: app.layout.zoomed == other, "zoom")
        self.assertEqual(app.views[other].w, COLS)
        self.keys(app, PREFIX, "z")
        self.wait(app, lambda: not app.layout.zoomed and len(app.layout.rects) == 2, "unzoom")

        # kill-pane: one pane left
        self.keys(app, PREFIX, "x")
        self.wait(app, lambda: len(app.layout.rects) == 1, "kill-pane")
        left = list(app.layout.rects)[0]
        self.wait(app, lambda: left in app.sources and app.sources[left].mirror.valid,
                  "the remaining pane")
        before = self.pane_text(app, left)

        # detach, then attach again: the same screen
        self.keys(app, PREFIX, "d")
        self.assertEqual((app.exit_message, app.exit_status),
                         ("[detached (from session work)]", 0))
        app.stop()
        self.assertTrue(app.conn.closed)
        app2 = self.client(session="work", new=False)
        self.wait(app2, lambda: app2.layout is not None and left in app2.sources
                  and app2.sources[left].mirror.valid, "the reattach")
        self.assertEqual(self.pane_text(app2, left), before)
        if left == p1:
            self.assertIn("hi-42", [l.strip() for l in self.screen_text(app2)[:30]])

        # the server goes away: one line, exit status 1
        self.srv.stop()
        end = time.monotonic() + 15
        while app2.exit_message is None and time.monotonic() < end:
            select.select([app2.conn.sock], [], [], 0.5)
            app2.on_readable()
        self.assertEqual(app2.exit_status, 1)
        self.assertTrue(app2.exit_message.startswith("conmux: "), app2.exit_message)
        self.assertNotIn("\n", app2.exit_message)

    def test_rejected_frame_is_repaired_by_refresh_client(self):
        app = self.client()
        self.wait(app, lambda: app.active_pane in app.sources
                  and app.sources[app.active_pane].mirror.valid, "the first keyframe")
        p = app.active_pane
        self.wait(app, lambda: self.prompt(app, p), "a shell prompt")
        src = app.sources[p]
        src.mirror.valid = False                    # as after a frame it had to reject
        self.keys(app, *list("echo again"), "ENTER")
        self.wait(app, lambda: src.stale or src.mirror.valid, "a frame")
        self.wait(app, lambda: src.mirror.valid and not src.stale, "a keyframe after refresh")
        self.wait(app, lambda: "again" in self.pane_text(app, p), "the output")


if __name__ == "__main__":
    unittest.main()

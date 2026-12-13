"""``attach --no-status``: a client without the status row (the inner client
of a desk window): the panes are as tall as the terminal, and messages and
state marks are drawn over the last line only while there is something to say."""
import socket
import sys
import threading
import unittest
from unittest import mock

from tests.fake_server import (FakeServer, compose, guard, isolate_env, layout_obj,  # noqa: F401
                               one_pane, row_text)
from tests.multi_support import MultiTest

from conmux import cli  # noqa: E402

LINUX = sys.platform.startswith("linux")


class Parser(unittest.TestCase):
    def test_flag(self):
        p = cli.build_parser()
        self.assertFalse(p.parse_args(["attach"]).no_status)
        self.assertTrue(p.parse_args(["attach", "--no-status", "-t", "work"]).no_status)

    def test_dispatch_hands_the_flag_to_attach(self):
        args = cli.build_parser().parse_args(["attach", "--no-status"])
        _mod, func, build = cli.DISPATCH["attach"]
        self.assertEqual(func, "attach")
        self.assertIs(build(args)[-1], True)

    def test_refused_with_ssh(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as e:
            cli.main(["attach", "--no-status", "--ssh", "host"])
        self.assertEqual(e.exception.code, 2)


class NoStatus(MultiTest):
    def client(self, size=(80, 25), status_rows=0):
        """A ClientApp on the real server, as ``attach`` builds it."""
        from console_ui.transport import PipeTransport
        from conmux.client_app import ClientApp
        from conmux.client_conn import Connection
        app = ClientApp(transport=PipeTransport(size[0], size[1]), cfg={})
        app.set_status_rows(status_rows)
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), session=None, status_rows=app.status_rows)
        app.conn = conn
        self.addCleanup(app.stop)
        app.start()
        return app

    def attached(self, status_rows=0):
        a = self.raw((80, 25))
        pane = self.new(a, ["cat"])
        a.close()
        app = self.client(status_rows=status_rows)
        self.wait_app(app, lambda: self.app_lines(app, pane) is not None
                      and app.sources[pane].mirror.height == 25 - status_rows)
        return app, pane

    def last(self, app):
        return row_text(compose(app), app.rows - 1)

    def seen_while_open(self, app, call):
        """Run ``call`` (it opens a modal), press Escape; every row of the
        last frame drawn while it was open."""
        shots = []

        def shot(a, scr):
            if a.overlay is not None:
                shots.append([row_text(scr, y) for y in range(scr.rows)])
        app.after_draw = shot
        app.transport.feed(["ESCAPE"])
        g = guard(app, 15)
        try:
            call()
        finally:
            g.cancel()
            app.after_draw = None
        self.assertTrue(shots, "the dialog was never drawn")
        return "\n".join(shots[-1])

    def test_the_pane_is_as_tall_as_the_terminal(self):
        app, pane = self.attached()
        self.assertEqual(app.layout.rows, 25)
        self.assertEqual(app.sources[pane].mirror.height, 25)
        self.assertEqual((app.views[pane].y, app.views[pane].h), (0, 25))
        self.assertTrue(app.status.hidden)
        self.assertNotIn("[", self.last(app))

    def test_without_the_flag_nothing_changes(self):
        app, pane = self.attached(status_rows=1)
        self.assertEqual(app.sources[pane].mirror.height, 24)
        self.assertFalse(app.status.hidden)
        self.assertIn("0:", self.last(app))

    def test_a_message_covers_the_last_line_until_the_next_key(self):
        app, pane = self.attached()
        before = self.last(app)
        app.flash("not found: needle")
        self.assertIn("not found: needle", self.last(app))
        app.handle_key("x")
        self.assertNotIn("needle", self.last(app))
        self.assertEqual(self.last(app)[:10], before[:10])

    def test_an_error_toast_is_visible(self):
        app, _pane = self.attached()
        app.command("select-window", {"window": 999999})
        self.wait_app(app, lambda: app._toasts, "the error reply")
        scr = compose(app)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("select-window:", text)

    def test_the_prefix_mark_and_copy_mode_show(self):
        app, _pane = self.attached()
        app.handle_key(app.registry.prefix)
        self.assertTrue(self.last(app).rstrip().endswith("^" + app.prefix_label()))
        app.handle_key("ESCAPE")
        self.assertNotIn(app.prefix_label(), self.last(app))
        app.cmd_copy_mode()
        self.assertTrue(self.last(app).rstrip().endswith("COPY"))

    def test_a_prompt_is_visible(self):
        app, _pane = self.attached()
        seen = self.seen_while_open(app, app.cmd_rename_session)
        self.assertIn("Session name:", seen)

    def test_the_overview_covers_the_last_line(self):
        app, _pane = self.attached()
        seen = self.seen_while_open(app, lambda: app.run_command("overview"))
        self.assertIn("Esc: close", seen.split("\n")[-1])    # its hint is on the last row

    def test_no_clock_timer(self):
        app, _pane = self.attached()
        self.assertIsNone(app._clock)

    def test_reconnect_says_the_same_status_rows(self):
        from conmux.client_conn import Connection
        app, _pane = self.attached()
        self.addCleanup(app.conn.close, 0)          # the reconnect replaces it
        new = mock.Mock()
        new.sock = socket.socket()
        self.addCleanup(new.sock.close)
        with mock.patch.object(Connection, "connect", return_value=new), \
                mock.patch.object(app, "add_reader"):
            self.assertTrue(app._reconnect("gone"))
        self.assertEqual(new.start_handshake.call_args.kwargs["status_rows"], 0)
        new.closed = True


@unittest.skipUnless(LINUX, "Unix sockets: Linux only")
class EntryPoint(unittest.TestCase):
    def test_attach_no_status_says_so_in_hello(self):
        isolate_env(self)
        from console_ui.transport import PipeTransport
        from conmux import client, paths
        from conmux.client_app import ClientApp
        ls = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ls.bind(paths.socket_path("t"))
        ls.listen(1)
        self.addCleanup(ls.close)
        state = {}

        def serve():
            c, _ = ls.accept()
            f = FakeServer(c)
            state["hello"] = f.expect("HELLO")[4]
            f.welcome()
            f.send_layout(layout_obj(80, 25, [1], one_pane(80, 25)))
            c.close()
        th = threading.Thread(target=serve, daemon=True)
        th.start()
        app = ClientApp(transport=PipeTransport(80, 25), cfg={})
        with mock.patch.object(client, "_make_app", lambda *a, **k: app), \
                mock.patch.object(client, "_print"):
            g = guard(app, 15)
            client.attach("t", None, False, False, no_status=True)
            g.cancel()
        th.join(5)
        self.assertEqual(state["hello"]["status_rows"], 0)
        self.assertEqual(app.status_rows, 0)


if __name__ == "__main__":
    unittest.main()

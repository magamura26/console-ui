"""X3.1: the client app against the fake server: attach and first paint,
diff frames, layout changes, typed keys as INPUT, status line and clock,
messages, server loss, the CLI entry points."""
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

from tests.fake_server import (BLUE_BG, RED, FakeServer, cell, compose, guard,  # noqa: F401
                               isolate_env, layout_obj, make_client, one_pane, pump,
                               row_text, three_panes)

from console_ui import cellcodec  # noqa: E402

from conmux import proto as P  # noqa: E402
from conmux.client_conn import Latency  # noqa: E402

LINUX = sys.platform.startswith("linux")


class AttachAndPaint(unittest.TestCase):
    def test_handshake_hello_fields(self):
        app, fs = make_client(self)
        vmin, vmax, codecs, caps, info = fs.hello
        self.assertEqual((vmin, vmax), (P.PROTOCOL_MIN, P.PROTOCOL_VERSION))
        self.assertTrue(codecs >> P.CODEC_VERSION & 1)
        self.assertEqual(info["mode"], "attach")
        self.assertEqual(info["session"], "main")
        self.assertEqual(info["size"], [80, 25])        # the terminal ...
        self.assertEqual(info["status_rows"], 1)        # ... less the status line
        self.assertNotIn("new", info)
        self.assertFalse(info["readonly"])

    def test_first_paint_equals_the_scripted_grids(self):
        app, fs = make_client(self)
        scr = compose(app)
        for pid, (x, y, w, h) in three_panes(80, 24)[1].items():
            pane = fs.panes[pid]
            for yy in range(h):
                self.assertEqual(row_text(scr, y + yy, x, x + w), pane.text(yy),
                                 "pane %d row %d" % (pid, yy))

    def test_borders_join_and_highlight_the_active_pane(self):
        app, fs = make_client(self)
        scr = compose(app)
        # vertical border at column 39, horizontal at row 11 from column 40
        self.assertEqual(cell(scr, 39, 5)[0], "│")
        self.assertEqual(cell(scr, 39, 11)[0], "├")
        self.assertEqual(cell(scr, 60, 11)[0], "─")
        self.assertEqual(app.active_pane, 1)
        self.assertEqual(cell(scr, 39, 5)[1], "accent")          # next to pane 1
        self.assertEqual(cell(scr, 60, 11)[1], "border")         # between 2 and 3
        # title of pane 3 in the border row above it
        self.assertIn("sh3", row_text(scr, 11, 40, 80))

    def test_styles_go_through_the_palette(self):
        app, fs = make_client(self, cfg={"palette": ["#000000", "#ff1111"]})
        p = fs.panes[2]
        p.write(0, "RED", 0, RED)
        p.write(1, "BG", 2, BLUE_BG)
        fs.rows(2)
        pump(app)
        scr = compose(app)
        x, y = three_panes(80, 24)[1][2][:2]
        ch, fg, bg, at = cell(scr, x, y)
        self.assertEqual((ch, fg, at & cellcodec.BOLD), ("R", "#ff1111", cellcodec.BOLD))
        self.assertEqual(cell(scr, x + 2, y + 1)[2], cellcodec.xterm_palette()[4])
        self.assertEqual(cell(scr, x + 5, y + 1)[1:3], ("text", "winBg"))   # default colours

    def test_cursor_of_the_active_pane(self):
        app, fs = make_client(self)
        p = fs.panes[1]
        p.cursor = (4, 2, True, 6)
        p.write(2, "$ ", 0)
        fs.rows(1)
        pump(app)
        scr = compose(app)
        self.assertEqual(scr.cursor, (4, 2))
        self.assertEqual(scr.cursor_shape, 6)

    def test_status_line(self):
        obj = layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0],
                         windows=[{"id": 2, "index": 1, "name": "vim", "active_pane": 4,
                                   "zoomed": 0, "tree": one_pane(80, 24, 4), "_panes": [4]}])
        app, fs = make_client(self, obj=obj)
        scr = compose(app)
        st = row_text(scr, 24)
        self.assertTrue(st.startswith("[main] 0:bash* 1:vim"), st)
        self.assertIn('"sh1"', st)
        self.assertIn(time.strftime("%H:", time.localtime()), st)


class Frames(unittest.TestCase):
    def _count_draws(self, app):
        counts = {}
        for pid, v in app.views.items():
            orig = v._draw_row

            def counted(*a, _p=pid, _o=orig):
                counts[_p] = counts.get(_p, 0) + 1
                return _o(*a)
            object.__setattr__(v, "_draw_row", counted)
        return counts

    def test_diff_frame_repaints_only_that_pane(self):
        app, fs = make_client(self)
        compose(app)
        counts = self._count_draws(app)
        fs.panes[2].write(3, "changed!", 0)
        fs.rows(2)
        pump(app)
        self.assertTrue(app._needs_paint)         # a paint is owed in this pass
        scr = compose(app)
        self.assertEqual(counts, {2: 1})          # one row of one pane
        x, y = three_panes(80, 24)[1][2][:2]
        self.assertEqual(row_text(scr, y + 3, x, x + 8), "changed!")

    def test_scroll_sends_only_new_lines_and_shifts(self):
        app, fs = make_client(self)
        compose(app)
        counts = self._count_draws(app)
        p = fs.panes[1]
        p.scroll(2, ["new a", "new b"])
        fs.rows(1)
        pump(app)
        scr = compose(app)
        self.assertEqual(counts, {1: 2})
        self.assertEqual(row_text(scr, 0, 0, 13), "pane 1 line 2")
        self.assertEqual(row_text(scr, 23, 0, 5), "new b")

    def test_latency_from_the_frame_ack(self):
        app, fs = make_client(self)
        for k in "abc":
            app._dispatch(k)
        sent = fs.take()
        self.assertEqual([d[1] for n, d in sent if n == "INPUT"], [1, 2, 3])
        fs.panes[1].write(0, "abc", 0)
        fs.rows(1, ack=2)
        pump(app)
        lat = app.conn.latency
        self.assertEqual(len(lat.samples), 2)
        self.assertEqual(len(lat.pending[1]), 1)
        self.assertIsNotNone(lat.p50)

    def test_frame_acking_own_keys_is_painted_at_once(self):
        # X5.5: a frame that acknowledges keys of this client skips the fps
        # cap (invalidate(now=True)), once per key; other frames do not
        app, fs = make_client(self)
        compose(app)
        app._dispatch("a")
        fs.take()
        fs.panes[1].write(0, "a", 0)
        fs.rows(1, ack=1)
        pump(app)
        self.assertTrue(app._paint_now)           # the echo of "a"
        compose(app)
        app._paint_now = False
        fs.panes[1].write(0, "ab", 0)
        fs.rows(1, ack=1)                         # same ack: not an echo of ours
        pump(app)
        self.assertTrue(app._needs_paint)
        self.assertFalse(app._paint_now)
        fs.panes[2].write(0, "x", 0)
        fs.rows(2)                                # another pane, no ack
        pump(app)
        self.assertFalse(app._paint_now)

    def test_rejected_frame_marks_pane_stale(self):
        app, fs = make_client(self)
        bad = cellcodec.encode_frame([], epoch=99, gen=100, top=0, size=(39, 24))
        fs.send(P.PANE_ROWS, P.encode_pane_rows(1, bad))
        sent = pump(app, fs)
        self.assertTrue(app.sources[1].stale)
        self.assertIsNone(app.exit_message)
        self.assertIn(("COMMAND", (0, "refresh-client", {"pane": 1})), sent)


class LayoutChanges(unittest.TestCase):
    def test_layout_change_rebuilds_views(self):
        app, fs = make_client(self)
        compose(app)
        obj = layout_obj(80, 24, [2], one_pane(80, 24, 2))
        fs.send_layout(obj)
        fs.panes[2].resize(80, 24)
        fs.panes[2].fill(["only pane"])
        fs.rows(2, full=True)
        pump(app)
        scr = compose(app)
        self.assertEqual(list(app.views), [2])
        self.assertEqual(app.active_pane, 2)
        self.assertNotIn(1, app.sources)
        self.assertEqual(row_text(scr, 0, 0, 9), "only pane")
        self.assertNotIn("│", row_text(scr, 5))

    def test_zoomed_pane_fills_the_window(self):
        tree, _ = three_panes(80, 24)
        app, fs = make_client(self)
        fs.send_layout(layout_obj(80, 24, [1, 2, 3], tree, zoomed=2, active_pane=2))
        pump(app)
        self.assertEqual(list(app.views), [2])
        v = app.views[2]
        self.assertEqual((v.x, v.y, v.w, v.h), (0, 0, 80, 24))
        self.assertIn("0:bash*Z", row_text(compose(app), 24))

    def test_letterbox_when_the_session_is_smaller(self):
        obj = layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0])
        app, fs = make_client(self, cols=100, rows=30, obj=obj)
        scr = compose(app)
        # the layout covers 80x24 of a 100x29 pane area: the rest is desktop
        self.assertEqual(app.layout.cols, 80)
        self.assertNotIn("pane", row_text(scr, 26))
        self.assertNotIn("pane", row_text(scr, 0, 81, 100))
        self.assertEqual(app.views[3].y + app.views[3].h, 24)

    def test_title_bell_toast_exit_clipboard(self):
        app, fs = make_client(self)
        fs.send(P.TITLE, P.encode_title(1, "vim notes"))
        fs.send(P.TOAST, P.encode_toast("hello", P.TOAST_WARN))
        fs.send(P.PANE_EXIT, P.encode_pane_exit(3, 2))
        fs.send(P.BELL, P.encode_bell(2))
        fs.send(P.CLIPBOARD, P.encode_clipboard(1, "c", "copied text".encode()))
        with mock.patch.object(app, "copy") as copy:
            pump(app)
        copy.assert_called_once_with("copied text")
        self.assertEqual(app.layout.title(1), "vim notes")
        self.assertEqual(app.transport.titles[-1], "main: vim notes")
        texts = [t[0] for t in app._toasts]
        self.assertIn("hello", texts)
        self.assertTrue(any("pane 3 exited (status 2)" in t for t in texts))
        self.assertIn('"vim notes"', row_text(compose(app), 24))


class Input(unittest.TestCase):
    def test_keys_go_to_the_active_pane_with_growing_seq(self):
        app, fs = make_client(self)
        keys = ["l", "s", "ENTER", "CTRL_C", "CTRL_Q", "ESCAPE", "F10", "TAB", "ALT_x"]
        for k in keys:
            app._dispatch(k)
        got = [d for n, d in fs.take() if n == "INPUT"]
        self.assertEqual([g[2] for g in got], keys)
        self.assertEqual([g[1] for g in got], list(range(1, len(keys) + 1)))
        self.assertEqual({g[0] for g in got}, {1})
        self.assertIsNone(app.exit_message)
        self.assertFalse(app._bar_open)

    def test_paste_goes_as_input_paste(self):
        app, fs = make_client(self)
        app.transport.feed(["p"])           # X7.10: asked first (no bracketed paste in this pane)
        app._dispatch(("PASTE", "echo hi\nls\n"))
        self.assertIn(("INPUT", (1, 1, ("PASTE", "echo hi\nls\n"))), fs.take())

    def test_readonly_sends_no_input(self):
        app, fs = make_client(self, readonly=True)
        self.assertTrue(fs.hello[4]["readonly"])
        app._dispatch("x")
        self.assertEqual(fs.take(), [])
        self.assertIn("RO", row_text(compose(app), 24))


class Typeahead(unittest.TestCase):
    def _bare_client(self):
        """A client after WELCOME, before any LAYOUT (as right after ``new``)."""
        from console_ui.transport import PipeTransport
        from conmux.client_app import ClientApp
        from conmux.client_conn import Connection
        isolate_env(self)
        fs = FakeServer()
        self.addCleanup(fs.close)
        app = ClientApp(transport=PipeTransport(80, 25), cfg={})
        fs.welcome({"session": None})
        conn = Connection(fs.client_sock)
        conn.handshake(size=app.client_size(), new=True, status_rows=1)
        app.conn = conn
        app.on_readable()
        fs.take()
        return app, fs

    def test_keys_and_pastes_before_the_first_layout_are_sent_with_it(self):
        app, fs = self._bare_client()
        for ev in ("l", "s", "ENTER", "CTRL_C", ("PASTE", "x y")):
            app._dispatch(ev)
        self.assertEqual(fs.take(), [])                 # no pane to send them to yet
        self.assertEqual(len(app.typeahead), 5)
        obj = layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0], active_pane=2)
        fs.panes_from_layout(obj)
        fs.send_layout(obj)                             # (WELCOME came already)
        fs.all_rows(True)
        pump(app)
        got = [d for n, d in fs.take() if n == "INPUT"]
        self.assertEqual(got, [(2, 1, "l"), (2, 2, "s"), (2, 3, "ENTER"), (2, 4, "CTRL_C"),
                               (2, 5, ("PASTE", "x y"))])
        self.assertEqual(len(app.typeahead), 0)
        app._dispatch("q")                              # and then straight through
        self.assertEqual(fs.take(), [("INPUT", (2, 6, "q"))])

    def test_typeahead_is_bounded(self):
        from conmux import client_app
        app, fs = self._bare_client()
        for i in range(client_app.TYPEAHEAD_EVENTS + 44):
            app._dispatch("a" if i < 44 else "b")
        self.assertEqual(list(app.typeahead), ["b"] * client_app.TYPEAHEAD_EVENTS)
        app._dispatch(("PASTE", "p" * client_app.TYPEAHEAD_CHARS))
        self.assertEqual(list(app.typeahead), [("PASTE", "p" * client_app.TYPEAHEAD_CHARS)])
        app._dispatch(("PASTE", "q" * (client_app.TYPEAHEAD_CHARS + 1)))
        self.assertEqual(list(app.typeahead), [])        # larger than the bound: dropped
        self.assertEqual(app._typeahead_chars, 0)


class Lifecycle(unittest.TestCase):
    def test_server_loss_ends_with_one_line(self):
        app, fs = make_client(self)
        fs.sock.close()
        app.on_readable()
        self.assertEqual(app.exit_message, "conmux: the server closed the connection")
        self.assertEqual(app.exit_status, 1)
        self.assertTrue(app.conn.closed)

    def test_server_error_message(self):
        app, fs = make_client(self)
        fs.send(P.ERROR, P.encode_error(P.E_SHUTDOWN, "kill-server"))
        app.on_readable()
        self.assertEqual(app.exit_message, "conmux: the server exited (kill-server)")

    def test_refused_handshake(self):
        isolate_env(self)
        from conmux.client_conn import Connection
        fs = FakeServer()
        self.addCleanup(fs.close)
        fs.send(P.ERROR, P.encode_error(P.E_NO_SESSION, "no session called x"))
        conn = Connection(fs.client_sock)
        with self.assertRaises(P.Refused) as cm:
            conn.handshake(size=(80, 24), session="x")
        self.assertEqual(cm.exception.message, "no session called x")

    def test_idle_client_wakes_once_a_minute(self):
        app, fs = make_client(self)
        app._schedule_clock()
        t = app._read_timeout()
        left = 60.0 - time.time() % 60.0
        self.assertLessEqual(t, 60.1)
        self.assertAlmostEqual(t, left + 0.02, delta=0.5)
        self.assertEqual(app.tick_interval, 3600.0)
        self.assertEqual((app.fps, app.idle_repaint, app.capture_modals), (60, "auto", True))

    def test_resize_is_debounced(self):
        app, fs = make_client(self)
        app._sent_size = app.client_size()
        app._apply_resize(100, 30)
        app._apply_resize(120, 40)
        self.assertEqual(fs.take(), [])
        self.assertIsNotNone(app._resize_timer)
        app._resize_timer.fn()                    # the timer fires once
        self.assertEqual(fs.take(), [("RESIZE", (120, 40))])
        self.assertEqual((app.status.y, app.status.w), (39, 120))

    def test_latency_percentiles(self):
        lat = Latency()
        for i in range(1, 101):
            lat.samples.append(i / 1000.0)
        self.assertAlmostEqual(lat.p50, 0.050, delta=0.002)
        self.assertAlmostEqual(lat.p99, 0.099, delta=0.002)
        lat.samples.extend([0.0] * 2000)
        self.assertEqual(len(lat.samples), 1000)


class RunLoop(unittest.TestCase):
    """The real ``App.run`` loop: the socket through ``add_reader``."""

    def test_type_echo_and_server_loss(self):
        app, fs = make_client(self)
        done = {}

        def server():
            try:
                inp = fs.expect("INPUT", 8)
                p = fs.panes[1]
                p.write(0, "echo:" + inp[2], 0)
                fs.rows(1, ack=inp[1])
                done["echo"] = True
                fs.expect("INPUT", 8)             # the second key: then go away
                fs.sock.shutdown(socket.SHUT_RDWR)
            except Exception as e:  # noqa: BLE001
                done["error"] = e
        th = threading.Thread(target=server, daemon=True)
        th.start()
        g = guard(app, 15)
        app.transport.feed("q")
        frames = []
        orig = app.repaint

        def repaint():
            orig()
            frames.append(row_text(app.screen, 0, 0, 6))
        app.repaint = repaint

        def later():
            app.transport.feed("w")
        threading.Timer(0.5, later).start()
        status = app.run_client()
        g.cancel()
        th.join(5)
        self.assertNotIn("error", done)
        self.assertEqual(status, 1)
        self.assertEqual(app.exit_message, "conmux: the server closed the connection")
        self.assertIn("echo:q", frames)
        self.assertEqual(len(app.conn.latency.samples), 1)


@unittest.skipUnless(LINUX, "Unix sockets: Linux only")
class EntryPoints(unittest.TestCase):
    def setUp(self):
        isolate_env(self)
        from conmux import paths
        self.path = paths.socket_path("t")

    def _listener(self):
        ls = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ls.bind(self.path)
        ls.listen(4)
        self.addCleanup(ls.close)
        return ls

    def _app(self):
        from console_ui.transport import PipeTransport
        from conmux.client_app import ClientApp
        return ClientApp(transport=PipeTransport(80, 25), cfg={})

    def test_attach_without_server(self):
        from conmux import client
        err, started = [], []
        with mock.patch.object(client, "_print", err.append), \
                mock.patch.object(client, "_start_server", started.append):
            self.assertEqual(client.attach("t", None, False, False), 1)
        self.assertEqual(started, [])                # only new starts a server
        self.assertTrue(err[0].startswith("conmux: no server running on "), err)

    def test_new_starts_the_server_and_attaches_on_one_connection(self):
        from conmux import client
        state = {}

        def start(name):
            state["started"] = name
            ls = self._listener()

            def serve():
                try:
                    c1, _ = ls.accept()
                    f = FakeServer(c1)
                    state["hello"] = f.expect("HELLO")[4]
                    f.welcome({"session": None})
                    req, name_, args = f.expect("COMMAND")
                    state["new"] = (name_, args)
                    f.reply(req, True, {"session": 3, "name": "work", "window": 1, "pane": 1})
                    f.panes_from_layout(layout_obj(80, 24, [1], one_pane(80, 24), session="work"))
                    f.panes[1].fill(["hello from work"])
                    f.send_layout(layout_obj(80, 24, [1], one_pane(80, 24), session="work"))
                    f.all_rows(True)
                    # "z" was typed before the layout existed: kept, then sent
                    state["input"] = f.expect("INPUT", 10)
                    c1.close()                        # then the server goes away
                except Exception as e:  # noqa: BLE001
                    state["error"] = e
            threading.Thread(target=serve, daemon=True).start()

        app = self._app()
        app.transport.feed("z")
        err = []
        with mock.patch.object(client, "_start_server", start), \
                mock.patch.object(client, "_make_app", lambda *a, **k: app), \
                mock.patch.object(client, "_print", err.append):
            g = guard(app, 15)
            status = client.new_session("t", "work", False)
            g.cancel()
        self.assertNotIn("error", state)
        self.assertEqual(state["started"], "t")
        self.assertEqual(state["hello"]["mode"], "attach")
        self.assertTrue(state["hello"]["new"])
        self.assertIsNone(state["hello"]["session"])
        self.assertEqual((state["hello"]["size"], state["hello"]["status_rows"]), ([80, 25], 1))
        name, args = state["new"]
        self.assertEqual(name, "new")
        self.assertEqual(args["name"], "work")
        self.assertEqual(args["cwd"], os.getcwd())
        self.assertIsInstance(args["env"], list)
        self.assertNotIn("size", args)               # the server takes the pane area
        self.assertEqual(state["input"], (1, 1, "z"))
        self.assertEqual(app.layout.session_name, "work")
        self.assertEqual(status, 1)
        self.assertEqual(err, ["conmux: the server closed the connection"])

    def test_new_refused_by_the_server(self):
        from conmux import client
        state = {}

        def start(name):
            ls = self._listener()

            def serve():
                c1, _ = ls.accept()
                f = FakeServer(c1)
                f.expect("HELLO")
                f.welcome({"session": None})
                req, _n, _a = f.expect("COMMAND")
                f.reply(req, False, {"error": "failed", "message": "session work exists"})
                state["done"] = True
                try:
                    f.take(5)
                except OSError:
                    pass
            threading.Thread(target=serve, daemon=True).start()

        app = self._app()
        err = []
        with mock.patch.object(client, "_start_server", start), \
                mock.patch.object(client, "_make_app", lambda *a, **k: app), \
                mock.patch.object(client, "_print", err.append):
            g = guard(app, 15)
            status = client.new_session("t", "work", False)
            g.cancel()
        self.assertEqual(status, 1)
        self.assertEqual(err, ["conmux: new: session work exists"])


if __name__ == "__main__":
    unittest.main()

"""X3.3: terminal resize to the server, mouse focus, events forwarded when
the pane asked for the mouse, border drags (throttled resize-pane), the
wheel (history pages from the server, or forwarded), paste."""
import unittest

from tests.fake_server import (compose, layout_obj, make_client, pump, row_text,  # noqa: F401
                               three_panes)

from console_ui import cellcodec  # noqa: E402

from conmux import client_app  # noqa: E402
from conmux import proto as P  # noqa: E402

RECTS = three_panes(80, 24)[1]


def with_flags(flags):
    return layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0], flags=flags)


def commands(sent):
    return [(d[1], d[2]) for n, d in sent if n == "COMMAND"]


def inputs(sent):
    return [(d[0], d[2]) for n, d in sent if n == "INPUT"]


class Focus(unittest.TestCase):
    def test_click_focuses_a_pane(self):
        app, fs = make_client(self)
        compose(app)
        x, y = RECTS[3][:2]
        app._dispatch(("MOUSE_DOWN", x + 3, y + 1, 0))
        app._dispatch(("MOUSE_UP", x + 3, y + 1, 0))
        sent = fs.take()
        self.assertEqual(commands(sent), [("select-pane", {"pane": 3})])
        self.assertEqual(inputs(sent), [])          # the pane did not ask for the mouse
        self.assertEqual(app.active_pane, 3)
        self.assertIs(app.focused(), app.views[3])
        fs.panes[3].cursor = (2, 1, True, 0)
        fs.rows(3)
        pump(app)
        scr = compose(app)
        self.assertEqual(scr.cursor, (x + 2, y + 1))
        self.assertEqual(scr.fg[5 * 80 + 39], "border")       # pane 1's border dims
        app._dispatch("k")
        self.assertEqual(inputs(fs.take()), [(3, "k")])

    def test_click_forwarded_when_the_pane_wants_the_mouse(self):
        app, fs = make_client(self, obj=with_flags({2: P.PF_MOUSE}))
        compose(app)
        x, y = RECTS[2][:2]
        app._dispatch(("MOUSE_DOWN", x + 5, y + 2, 0))
        app._dispatch(("MOUSE_DRAG", x + 7, y + 2, 0))
        app._dispatch(("MOUSE_UP", x + 7, y + 2, 0))
        sent = fs.take()
        self.assertEqual(commands(sent), [("select-pane", {"pane": 2})])
        self.assertEqual(inputs(sent), [(2, ("MOUSE_DOWN", 5, 2, 0)),
                                        (2, ("MOUSE_DRAG", 7, 2, 0)),
                                        (2, ("MOUSE_UP", 7, 2, 0))])

    def test_click_on_the_status_line_selects_a_window(self):
        from tests.test_client_commands import two_windows
        app, fs = make_client(self, obj=two_windows())
        compose(app)
        st = row_text(app.screen, 24)
        x = st.index("1:vim")
        app._dispatch(("MOUSE_DOWN", x + 1, 24, 0))
        self.assertEqual(commands(fs.take()), [("select-window", {"window": 2})])


class BorderDrag(unittest.TestCase):
    def test_drag_vertical_border_throttled(self):
        app, fs = make_client(self)
        compose(app)
        clock = [100.0]
        orig = client_app.time.monotonic
        client_app.time.monotonic = lambda: clock[0]
        self.addCleanup(setattr, client_app.time, "monotonic", orig)
        app._dispatch(("MOUSE_DOWN", 39, 5, 0))
        self.assertIsNotNone(app.border_drag)
        app._dispatch(("MOUSE_DRAG", 45, 5, 0))   # first move goes at once
        app._dispatch(("MOUSE_DRAG", 47, 5, 0))   # within 50 ms: held
        app._dispatch(("MOUSE_DRAG", 50, 6, 0))
        sent = fs.take()
        self.assertEqual(commands(sent), [
            ("resize-pane", {"pane": 1, "move": "right", "amount": 6, "level": 0})])
        timer = app.border_drag["timer"]
        self.assertIsNotNone(timer)
        clock[0] += 0.05
        timer.fn()                                 # the throttle timer fires
        self.assertEqual(commands(fs.take()), [
            ("resize-pane", {"pane": 1, "move": "right", "amount": 5, "level": 0})])
        app._dispatch(("MOUSE_DRAG", 30, 6, 0))   # back left, held
        app._dispatch(("MOUSE_UP", 30, 6, 0))     # the release sends the rest
        self.assertEqual(commands(fs.take()), [
            ("resize-pane", {"pane": 1, "move": "left", "amount": 20, "level": 0})])
        self.assertIsNone(app.border_drag)
        self.assertEqual(inputs(fs.got), [])

    def test_drag_horizontal_border_and_clamp(self):
        app, fs = make_client(self)
        compose(app)
        app._dispatch(("MOUSE_DOWN", 60, 11, 0))
        app._dispatch(("MOUSE_UP", 60, 0, 0))     # clamped: pane 2 keeps a row
        self.assertEqual(commands(fs.take()), [
            ("resize-pane", {"pane": 2, "move": "up", "amount": 10, "level": 1})])

    def test_junction_and_pane_cells_are_not_borders_of_the_wrong_split(self):
        app, fs = make_client(self)
        lay = app.layout
        self.assertEqual(lay.boundary_at(39, 11)["split"], "h")
        self.assertIsNone(lay.boundary_at(10, 10))
        self.assertEqual(lay.boundary_at(40, 11)["pane"], 2)


class Wheel(unittest.TestCase):
    def _scrolled_pane(self, app, fs, k=100):
        p = fs.panes[1]
        for i in range(k // 4):
            p.scroll(4, ["out %d" % (4 * i + j) for j in range(4)])
        fs.rows(1)
        pump(app)
        return p

    def test_wheel_scrolls_history_paged_from_the_server(self):
        app, fs = make_client(self)
        compose(app)
        self._scrolled_pane(app, fs, 100)
        compose(app)
        self.assertEqual(app.sources[1].history, 100)
        app.mouse_at = (5, 5)
        app._dispatch(("MOUSE_WHEEL_UP", 5, 5, None))
        v = app.views[1]
        self.assertTrue(v.copy_mode)
        self.assertEqual(v.scroll, 3)
        compose(app)
        reqs = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"]
        self.assertEqual(len(reqs), 1)
        req, pane, kind, (first, count) = reqs[0]
        self.assertEqual((pane, kind, first, count), (1, P.SB_PAGE, 0, 100))
        rows = []
        for n in range(count):
            r = cellcodec.blank_row(39)
            t = "hist %d" % n
            r[0][:len(t)] = list(t)
            rows.append((n, r))
        frame = cellcodec.encode_frame(rows, top=first, full=True, size=(39, count))
        fs.send(P.SCROLLBACK_PAGE, P.encode_scrollback_page(req, 1, 0, frame))
        pump(app)
        scr = compose(app)
        self.assertEqual(row_text(scr, 0, 0, 7), "hist 97")
        self.assertEqual(row_text(scr, 3, 0, 6), "out 76")       # the live grid below
        self.assertEqual(fs.take(), [])                      # page kept: no new request
        app._dispatch(("MOUSE_WHEEL_DOWN", 5, 5, None))
        self.assertFalse(v.copy_mode)                        # back to live
        self.assertEqual(inputs(fs.take()), [])

    def test_out_of_range_page_is_not_asked_again(self):
        app, fs = make_client(self)
        self._scrolled_pane(app, fs, 8)
        app.mouse_at = (5, 5)
        app._dispatch(("MOUSE_WHEEL_UP", 5, 5, None))
        compose(app)
        req = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"][0][0]
        fs.reply(req, False, {"error": "out-of-range"})
        pump(app)
        compose(app)
        self.assertEqual([n for n, d in fs.take() if n == "SCROLLBACK_REQ"], [])
        self.assertEqual(app._toasts, [])

    def test_wheel_forwarded_on_mouse_or_alternate_screen(self):
        app, fs = make_client(self, obj=with_flags({1: P.PF_ALTSCREEN, 2: P.PF_MOUSE}))
        compose(app)
        app.mouse_at = (4, 6)
        app._dispatch(("MOUSE_WHEEL_UP", 4, 6, None))
        x, y = RECTS[2][:2]
        app.mouse_at = (x + 1, y + 2)
        app._dispatch(("MOUSE_WHEEL_DOWN", x + 1, y + 2, None))   # not the active pane
        self.assertEqual(inputs(fs.take()), [(1, ("MOUSE_WHEEL_UP", 4, 6, None)),
                                             (2, ("MOUSE_WHEEL_DOWN", 1, 2, None))])
        self.assertFalse(app.views[1].copy_mode)


class PasteAndResize(unittest.TestCase):
    def test_paste_to_the_active_pane(self):
        app, fs = make_client(self)
        app.select_pane(2)
        fs.take()
        app.transport.feed(["p"])           # X7.10: two lines into a pane without bracketed paste
        app._dispatch(("PASTE", "a\nb"))
        self.assertEqual(inputs(fs.take()), [(2, ("PASTE", "a\nb"))])
        self.assertTrue(app.paste)                 # bracketed paste asked of the terminal

    def test_terminal_resize_then_the_servers_layout(self):
        app, fs = make_client(self)
        app._sent_size = app.client_size()
        app.transport.resize(100, 31)
        app._apply_resize(100, 31)
        app._resize_timer.fn()
        self.assertEqual(fs.take(), [("RESIZE", (100, 31))])
        tree, rects = three_panes(100, 30)
        for pid, r in rects.items():
            fs.panes[pid].resize(r[2], r[3])
            fs.panes[pid].fill(["big %d" % pid])
        fs.send_layout(layout_obj(100, 30, [1, 2, 3], tree))
        fs.all_rows(True)
        pump(app)
        scr = compose(app)
        self.assertEqual((app.views[3].x, app.views[3].w), (rects[3][0], rects[3][2]))
        x, y = rects[3][:2]
        self.assertEqual(row_text(scr, y, x, x + 5), "big 3")
        self.assertEqual(row_text(scr, 30)[:6], "[main]")
        app._apply_resize(100, 31)                 # no change: nothing sent
        self.assertEqual(fs.take(), [])


if __name__ == "__main__":
    unittest.main()

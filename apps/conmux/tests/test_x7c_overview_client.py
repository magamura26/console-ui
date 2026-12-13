"""X7.11 on the client against the fake server: the grid of thumbnails, what
is painted from an EXT ``overview``, the keys and the mouse, the requests."""
import unittest

from tests.fake_server import (compose, layout_obj, make_client, one_pane, pump,  # noqa: F401
                               row_text, three_panes)

from conmux import client_overview as O  # noqa: E402
from conmux import overview as ov  # noqa: E402
from conmux import proto as P  # noqa: E402


class Win(object):
    def __init__(self, wid, index, name, active=1):
        self.id, self.index, self.name, self.active, self.zoomed = wid, index, name, active, 0


class Sess(object):
    id = 1

    def __init__(self, active):
        self.active = active


def message(sizes, W, H, active=1, labels=None, dots=(), active_pane=1):
    """An EXT overview body for windows ``(id, index, name)``."""
    wins = [Win(*w) for w in sizes]
    parts = []
    for w in wins:
        masks = bytearray(W * H)
        for (gx, gy, m) in dots:
            masks[gy * W + gx] = m
        panes = [{"id": 10 + w.id, "r": [0, 0, W, H], "fm": False, "float": False}]
        w.active = 10 + w.id
        parts.append((w, masks, panes, labels or []))
    return ov.encode(Sess(next(w for w in wins if w.id == active)), W, H, parts)


def two_windows():
    tree, _ = three_panes(80, 24)
    return layout_obj(80, 24, [1, 2, 3], tree,
                      windows=[{"id": 2, "index": 1, "name": "vim", "active_pane": 4,
                                "zoomed": 0, "tree": one_pane(80, 24, 4), "_panes": [4]},
                               {"id": 3, "index": 2, "name": "logs", "active_pane": 5,
                                "zoomed": 0, "tree": one_pane(80, 24, 5), "_panes": [5]}])


def run_panel(test, steps, readonly=False, obj=None, cols=100, rows=30):
    """Open the overview in a client on the fake server and run ``steps`` (a
    callable each 30 ms on the app's own loop; the last one must close the
    panel). Returns ``(app, fs, sent, shots)``."""
    app, fs = make_client(test, cols=cols, rows=rows, obj=obj or two_windows(), readonly=readonly)
    sent = []
    shots = []
    queue = list(steps)

    def tick():
        for name, d in fs.take():
            if name == "COMMAND":
                req, cmd, args = d
                sent.append((cmd, args))
                fs.reply(req, True, {"interval": 0.5, "max_windows": 64} if cmd == "overview-open" else {})
        app.on_readable()
        if queue:
            step = queue.pop(0)
            step(app, fs, sent, shots)
        else:
            app.transport.feed("ESCAPE")
    h = app.call_every(0.03, tick)
    test.addCleanup(h.cancel)
    app.registry.get("overview").handler(app)
    h.cancel()
    for name, d in fs.take():
        if name == "COMMAND":
            sent.append((d[1], d[2]))
    return app, fs, sent, shots


def shot(app, shots):
    app.repaint()
    shots.append([row_text(app.screen, y) for y in range(app.rows)])


class Fit(unittest.TestCase):
    def test_one_window_takes_the_screen(self):
        k, W, H = O.fit(1, (98, 27), 0.3)
        self.assertEqual((k, W), (1, 80))                       # W_MAX
        self.assertEqual(H, 24)

    def test_four_windows_two_by_two(self):
        k, W, H = O.fit(4, (98, 27), 0.3)
        self.assertEqual(k, 2)
        self.assertTrue(30 <= W <= 48 and 3 <= H <= 12, (W, H))
        # the whole grid fits: 2 rows of (H + 3) and the gap
        self.assertLessEqual(2 * (H + 3) + 1, 27)
        self.assertLessEqual(2 * (W + 2) + 2, 98)

    def test_many_windows_shrink_and_stay_within_limits(self):
        for n in (1, 2, 3, 5, 9, 16, 30, 64):
            for avail in ((98, 27), (60, 20), (200, 59), (30, 10)):
                k, W, H = O.fit(n, avail, 0.3)
                self.assertTrue(ov.W_MIN <= W <= ov.W_MAX and ov.H_MIN <= H <= ov.H_MAX,
                                (n, avail, k, W, H))
                self.assertTrue(1 <= k <= n)

    def test_the_shape_follows_the_window(self):
        _k, W, H = O.fit(1, (98, 40), 1.0)                      # a square window
        self.assertEqual(H, 24)
        _k, W2, H2 = O.fit(2, (98, 40), 0.25)
        self.assertLess(H2, W2)


class Panel(unittest.TestCase):
    def test_open_asks_for_a_size_that_fits_and_paints_what_comes(self):
        def feed(app, fs, sent, shots):
            W, H = sent[0][1]["w"], sent[0][1]["h"]
            body = message([(1, 0, "bash"), (2, 1, "vim"), (3, 2, "logs")], W, H, active=1,
                           dots=[(0, 0, 0xFF), (1, 0, 0x01)],
                           labels=[[2, 1, "files"]])
            fs.send(P.EXT, P.encode_ext("overview", body))

        def look(app, fs, sent, shots):
            shot(app, shots)
        app, fs, sent, shots = run_panel(self, [feed, look, look])
        self.assertEqual([c for c, _a in sent], ["overview-open", "overview-close"])
        args = sent[0][1]
        self.assertTrue(ov.W_MIN <= args["w"] <= ov.W_MAX and ov.H_MIN <= args["h"] <= ov.H_MAX)
        text = "\n".join(shots[-1])
        self.assertIn("Overview: session main", text)
        self.assertIn("0:bash *", text)                          # the active window is marked
        self.assertIn("1:vim", text)
        self.assertIn("2:logs", text)
        self.assertIn("⣿⠁", text)                      # the dots of the message
        self.assertIn("files", text)                             # a label of a file-manager pane
        self.assertIn("╔", text)                                 # the active window's double box
        self.assertIn("┌", text)

    def test_the_first_frame_says_it_is_waiting(self):
        def look(app, fs, sent, shots):
            shot(app, shots)
        app, fs, sent, shots = run_panel(self, [look])
        self.assertIn("asking the server", "\n".join(shots[0]))

    def test_arrows_and_enter_go_to_a_window(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message(
                [(1, 0, "bash"), (2, 1, "vim"), (3, 2, "logs")], a["w"], a["h"], active=1)))

        def keys(app, fs, sent, shots):
            app.transport.feed(["RIGHT", "RIGHT", "LEFT", "ENTER"])
        app, fs, sent, shots = run_panel(self, [feed, keys, lambda *a: None, lambda *a: None])
        self.assertEqual([c for c in sent if c[0] != "overview-open"][-2:],
                         [("overview-close", {}), ("select-window", {"window": 2})]
                         if sent[-1][0] == "select-window" else
                         [("select-window", {"window": 2}), ("overview-close", {})])

    def test_escape_closes_and_stops_the_asking(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message([(1, 0, "bash")], a["w"], a["h"])))
        app, fs, sent, shots = run_panel(self, [feed])
        self.assertEqual([c for c, _a in sent], ["overview-open", "overview-close"])
        self.assertIsNone(app.ov_panel)
        self.assertIsNone(app.ov_data)
        # a message that was already on its way is dropped, not kept
        fs.send(P.EXT, P.encode_ext("overview", message([(1, 0, "bash")], 20, 5)))
        pump(app)
        self.assertIsNone(app.ov_data)
        self.assertEqual([c for c in fs.take() if c[0] == "COMMAND"], [])

    def test_digits_select_by_window_number(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message(
                [(1, 0, "bash"), (2, 1, "vim"), (3, 2, "logs")], a["w"], a["h"], active=1)))

        def keys(app, fs, sent, shots):
            app.transport.feed(["2", "ENTER"])
        app, fs, sent, shots = run_panel(self, [feed, keys, lambda *a: None])
        self.assertIn(("select-window", {"window": 3}), sent)

    def test_a_click_goes_to_that_window(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message(
                [(1, 0, "bash"), (2, 1, "vim"), (3, 2, "logs")], a["w"], a["h"], active=1)))

        def look(app, fs, sent, shots):
            shot(app, shots)
            row = [y for y, t in enumerate(shots[-1]) if "1:vim" in t][0]
            col = shots[-1][row].index("1:vim")
            app.transport.feed([("MOUSE_DOWN", col + 1, row - 1, 0)])
        app, fs, sent, shots = run_panel(self, [feed, look, lambda *a: None])
        self.assertIn(("select-window", {"window": 2}), sent)

    def test_a_read_only_client_looks_but_does_not_switch(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message(
                [(1, 0, "bash"), (2, 1, "vim")], a["w"], a["h"], active=1)))

        def keys(app, fs, sent, shots):
            app.transport.feed(["RIGHT", "ENTER"])
        app, fs, sent, shots = run_panel(self, [feed, keys, lambda *a: None], readonly=True)
        self.assertEqual([c for c, _a in sent], ["overview-open", "overview-close"])
        self.assertTrue(any("read-only" in t[0] for t in app._toasts))

    def test_bad_messages_are_ignored(self):
        def feed(app, fs, sent, shots):
            fs.send(P.EXT, P.encode_ext("overview", b"\x01\xff\xff\xff\xff"))
            fs.send(P.EXT, P.encode_ext("overview", b"junk"))
            fs.send(P.EXT, P.encode_ext("somethingelse", b"x"))
            shot(app, shots)
        app, fs, sent, shots = run_panel(self, [feed, lambda *a: None])
        self.assertIn("asking the server", "\n".join(shots[0]))
        self.assertIsNone(app.exit_message)

    def test_a_resize_asks_for_another_size(self):
        def feed(app, fs, sent, shots):
            a = sent[0][1]
            fs.send(P.EXT, P.encode_ext("overview", message([(1, 0, "bash")], a["w"], a["h"])))

        def resize(app, fs, sent, shots):
            app.transport.resize(60, 20)
            app._dispatch(("RESIZE", 60, 20))
        app, fs, sent, shots = run_panel(self, [feed, resize, lambda *a: None, lambda *a: None])
        opens = [a for c, a in sent if c == "overview-open"]
        self.assertGreaterEqual(len(opens), 2, sent)
        self.assertLess(opens[-1]["w"], opens[0]["w"])

    def test_the_registry_entry(self):
        app, fs = make_client(self, obj=two_windows())
        cmd = app.registry.get("overview")
        self.assertTrue(cmd.enabled(app))
        self.assertEqual((cmd.menu, app.registry.binding("overview")[0]), ("View", "W"))
        self.assertIn("View: Overview", [e[0] for e in app.registry.palette(app, app.run_command)])

    def test_caps_offered_in_hello(self):
        from conmux.client_x7c import CLIENT_CAPS
        self.assertTrue(CLIENT_CAPS & P.CAP_OVERVIEW and CLIENT_CAPS & P.CAP_FLOATING)


class Codec(unittest.TestCase):
    def test_round_trip_and_limits(self):
        body = message([(1, 0, "a"), (2, 1, "b")], 10, 4, dots=[(3, 1, 0xA5)])
        d = ov.decode(body)
        self.assertEqual((d["w"], d["h"], len(d["windows"])), (10, 4, 2))
        self.assertEqual(d["windows"][1]["masks"][1 * 10 + 3], 0xA5)
        self.assertEqual(d["windows"][0]["name"], "a")
        for bad in (b"", b"\x02\x00\x00\x00\x00", body[:-1], body + b"x", body[:6]):
            with self.assertRaises(ValueError):
                ov.decode(bad)

    def test_braille(self):
        self.assertEqual(ov.braille(0), "⠀")
        self.assertEqual(ov.braille(255), "⣿")


if __name__ == "__main__":
    unittest.main()

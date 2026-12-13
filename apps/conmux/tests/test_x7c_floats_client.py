"""X7.1 on the client against the fake server: the floating layer's frames and
views, repainting under a moved float, the mouse (title bar, corners,
buttons), the keys, and the registry entries."""
import unittest
from unittest import mock

from tests.fake_server import compose, layout_obj, make_client, pump, row_text, three_panes

from conmux import client_commands as C  # noqa: E402
from conmux import client_float  # noqa: E402
from conmux import proto as P  # noqa: E402
from conmux.client_layout import Layout  # noqa: E402

PREFIX = "CTRL_B"
COLS, ROWS = 80, 25                     # the pane area is 80 x 24


def float_obj(floats, active=None, hidden=False, flags=None, titles=None):
    """Three tiled panes and ``floats`` = ``[(pane id, outer rect)]`` (bottom to top)."""
    tree, _r = three_panes(COLS, ROWS - 1)
    flags = dict(flags or {})
    for pid, _r in floats:
        flags[pid] = flags.get(pid, 0) | P.PF_FLOATING
    obj = layout_obj(COLS, ROWS - 1, [1, 2, 3] + [p for p, _r in floats], tree,
                     active_pane=active, flags=flags, titles=titles)
    w = obj["windows"][0]
    w["floating"] = [{"pane": p, "rect": list(r), "z": z} for z, (p, r) in enumerate(floats)]
    w["floats_hidden"] = hidden
    for p in obj["panes"]:
        p["window"] = 1
    return obj


def commands(fs):
    return [(d[1], d[2]) for n, d in fs.take() if n == "COMMAND"]


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(P.os, "getcwd", lambda: "/home/test")
        p.start()
        self.addCleanup(p.stop)

    def client(self, floats=((4, (20, 5, 30, 8)),), **kw):
        app, fs = make_client(self, obj=float_obj(list(floats), **kw))
        compose(app)
        return app, fs


class Drawing(Base):
    def test_frame_and_view_are_inside_the_rectangle(self):
        app, fs = self.client()
        lay = app.layout
        self.assertEqual((lay.floating, lay.nfloats), ([4], 1))
        v = app.views[4]
        self.assertEqual((v.x, v.y, v.w, v.h), (21, 6, 28, 6))
        scr = compose(app)
        self.assertEqual(row_text(scr, 5, 20, 22)[0], "╭")
        self.assertEqual(row_text(scr, 5, 49, 50), "╮")
        self.assertEqual(row_text(scr, 12, 20, 21), "╰")
        self.assertEqual(row_text(scr, 12, 49, 50), "◢")
        self.assertEqual(row_text(scr, 8, 20, 21), "│")
        self.assertEqual(row_text(scr, 6, 21, 33), "pane 4 line ")
        self.assertIn(" sh4 ", row_text(scr, 5, 20, 50))            # the title
        self.assertIn(" ↓ × ", row_text(scr, 5, 20, 50))            # the buttons
        # the tiled panes are under it, where it is not
        self.assertEqual(row_text(scr, 5, 0, 12), "pane 1 line ")
        self.assertEqual(row_text(scr, 13, 40, 52), "pane 3 line ")

    def test_the_active_float_has_the_accent_colour(self):
        app, fs = self.client(active=4)
        scr = compose(app)
        i = 5 * scr.cols + 20
        self.assertEqual(scr.fg[i], "accent")
        app.select_pane(1)
        scr = compose(app)
        self.assertEqual(scr.fg[i], "border")

    def test_z_order_decides_which_one_covers_the_other(self):
        app, fs = self.client(floats=((4, (10, 3, 30, 8)), (5, (20, 5, 30, 8))))
        scr = compose(app)
        self.assertEqual(row_text(scr, 6, 21, 29), "pane 5 l")      # 5 is on top: its body shows
        self.assertEqual(row_text(scr, 5, 20, 21), "╭")
        app.select_pane(4)                                         # raises it, at once
        scr = compose(app)
        self.assertEqual(app.layout.floating, [5, 4])
        # where they overlap 4's body shows now: its row 1 (screen row 5) from column 9 (x 20)
        self.assertEqual(row_text(scr, 5, 20, 24), "pane 4 line 1"[9:13])
        # and 5's own frame is still drawn where 4 does not reach it
        self.assertEqual(row_text(scr, 5, 40, 41), "─")

    def test_nothing_is_left_behind_where_a_float_was(self):
        app, fs = self.client()
        compose(app)
        before = [row_text(app.screen, y) for y in range(24)]
        # the float moves away: the same layout without it
        fs.send_layout(float_obj([(4, (60, 14, 20, 8))]))
        pump(app)
        scr = compose(app)
        # the cells where it was show the tiled panes again, exactly as they were drawn
        app2, fs2 = make_client(self, obj=float_obj([]))
        scr2 = compose(app2)
        for y in range(5, 13):
            self.assertEqual(row_text(scr, y, 0, 59), row_text(scr2, y, 0, 59), y)
        self.assertEqual(row_text(scr, 14, 60, 61), "╭")

    def test_hidden_floats_are_not_drawn_and_have_no_view(self):
        app, fs = self.client(hidden=True)
        self.assertEqual((app.layout.floating, app.layout.nfloats), ([], 1))
        self.assertNotIn(4, app.views)
        scr = compose(app)
        self.assertNotIn("╭", row_text(scr, 5))
        self.assertIn("FLOAT 1 hidden", row_text(scr, 24))

    def test_status_line_counts_floats(self):
        app, fs = self.client(floats=((4, (20, 5, 30, 8)), (5, (22, 6, 30, 8))))
        self.assertIn("FLOAT 2", row_text(compose(app), 24))

    def test_a_dead_popup_says_so(self):
        app, fs = self.client(flags={4: P.PF_DEAD})
        self.assertIn("[ended]", row_text(compose(app), 5, 20, 50))

    def test_a_small_frame_still_draws(self):
        app, fs = self.client(floats=((4, (30, 5, 10, 4)),))
        scr = compose(app)
        self.assertEqual(row_text(scr, 5, 30, 31), "╭")
        self.assertNotIn("↓", row_text(scr, 5, 30, 40))            # no room for buttons

    def test_keys_go_to_the_active_floating_pane(self):
        app, fs = self.client(active=4)
        fs.take()
        app._dispatch("x")
        sent = [d for n, d in fs.take() if n == "INPUT"]
        self.assertEqual([(d[0], d[2]) for d in sent], [(4, "x")])

    def test_cursor_is_in_the_floating_pane(self):
        app, fs = self.client(active=4)
        fs.panes[4].cursor = (3, 2, True, 0)
        fs.rows(4)
        pump(app)
        scr = compose(app)
        self.assertEqual(scr.cursor, (21 + 3, 6 + 2))


class Mouse(Base):
    def test_clicking_the_body_selects_and_raises(self):
        app, fs = self.client(floats=((4, (10, 3, 30, 8)), (5, (20, 5, 30, 8))))
        app._dispatch(("MOUSE_DOWN", 15, 5, 0))                    # inside 4, outside 5
        app._dispatch(("MOUSE_UP", 15, 5, 0))
        self.assertEqual(commands(fs), [("select-pane", {"pane": 4})])
        self.assertEqual(app.layout.floating, [5, 4])
        self.assertEqual(app.active_pane, 4)

    def test_dragging_the_title_bar_moves(self):
        app, fs = self.client(active=4)
        clock = [100.0]
        with mock.patch.object(client_float.time, "monotonic", lambda: clock[0]):
            app._dispatch(("MOUSE_DOWN", 30, 5, 0))
            app._dispatch(("MOUSE_DRAG", 33, 6, 0))                # the first move goes at once
            self.assertEqual(app.layout.float_rects[4], (23, 6, 30, 8))
            self.assertEqual((app.views[4].x, app.views[4].y), (24, 7))      # the view follows
            app._dispatch(("MOUSE_DRAG", 36, 8, 0))                # within 50 ms: held
            app._dispatch(("MOUSE_DRAG", 40, 9, 0))
            clock[0] += 1.0
            app._dispatch(("MOUSE_UP", 40, 9, 0))
        self.assertEqual(commands(fs), [("float-move", {"pane": 4, "x": 23, "y": 6}),
                                        ("float-move", {"pane": 4, "x": 30, "y": 9})])
        self.assertEqual(app.layout.float_rects[4], (30, 9, 30, 8))

    def test_a_move_stops_at_the_window_edge(self):
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 30, 5, 0))
        app._dispatch(("MOUSE_DRAG", 300, 200, 0))
        app._dispatch(("MOUSE_UP", 300, 200, 0))
        self.assertEqual(app.layout.float_rects[4], (50, 16, 30, 8))

    def test_dragging_the_corner_resizes(self):
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 49, 12, 0))                   # the grip
        app._dispatch(("MOUSE_DRAG", 59, 15, 0))
        app._dispatch(("MOUSE_UP", 59, 15, 0))
        self.assertEqual(commands(fs), [("float-resize", {"pane": 4, "x": 20, "y": 5,
                                                          "w": 40, "h": 11})])

    def test_dragging_a_top_corner_moves_the_origin(self):
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 20, 5, 0))                    # top left
        app._dispatch(("MOUSE_DRAG", 15, 3, 0))
        app._dispatch(("MOUSE_UP", 15, 3, 0))
        self.assertEqual(commands(fs), [("float-resize", {"pane": 4, "x": 15, "y": 3,
                                                          "w": 35, "h": 10})])

    def test_a_corner_stops_at_the_minimum_size(self):
        r = client_float.drag_rect("tl", (20, 5, 30, 8), 100, 50, (80, 24))
        self.assertEqual(r, [40, 9, 10, 4])                         # the far corner stays put
        r = client_float.drag_rect("br", (20, 5, 30, 8), -100, -50, (80, 24))
        self.assertEqual(r, [20, 5, 10, 4])
        r = client_float.drag_rect("br", (20, 5, 30, 8), 100, 100, (80, 24))
        self.assertEqual(r, [20, 5, 60, 19])

    def test_the_buttons(self):
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 20 + 30 - 3, 5, 0))           # the cross
        app._dispatch(("MOUSE_UP", 20 + 30 - 3, 5, 0))
        self.assertEqual(commands(fs), [("kill-pane", {"pane": 4})])
        app._dispatch(("MOUSE_DOWN", 20 + 30 - 5, 5, 0))           # the arrow
        app._dispatch(("MOUSE_UP", 20 + 30 - 5, 5, 0))
        self.assertEqual(commands(fs), [("sink-pane", {"pane": 4})])

    def test_a_border_under_a_float_is_not_dragged(self):
        # the vertical border of the tiled layout is at x = 39: the float covers it
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 39, 8, 0))
        self.assertIsNone(app.border_drag)
        app._dispatch(("MOUSE_UP", 39, 8, 0))
        fs.take()
        app._dispatch(("MOUSE_DOWN", 39, 20, 0))                   # below the float: it is
        self.assertIsNotNone(app.border_drag)

    def test_read_only_clients_cannot_move_or_close(self):
        app, fs = make_client(self, obj=float_obj([(4, (20, 5, 30, 8))], active=4), readonly=True)
        compose(app)
        app._dispatch(("MOUSE_DOWN", 30, 5, 0))
        app._dispatch(("MOUSE_DRAG", 40, 9, 0))
        app._dispatch(("MOUSE_UP", 40, 9, 0))
        app._dispatch(("MOUSE_DOWN", 47, 5, 0))
        app._dispatch(("MOUSE_UP", 47, 5, 0))
        self.assertEqual([c for c in commands(fs) if c[0] != "select-pane"], [])
        self.assertEqual(app.layout.float_rects[4], (20, 5, 30, 8))

    def test_a_layout_during_a_drag_does_not_pull_the_frame_back(self):
        app, fs = self.client(active=4)
        app._dispatch(("MOUSE_DOWN", 30, 5, 0))
        app._dispatch(("MOUSE_DRAG", 40, 5, 0))
        fs.send_layout(float_obj([(4, (25, 5, 30, 8))], active=4))   # an earlier step
        pump(app)
        self.assertEqual(app.layout.float_rects[4], (30, 5, 30, 8))
        app._dispatch(("MOUSE_UP", 40, 5, 0))

    def test_the_wheel_over_a_float_goes_to_it(self):
        app, fs = self.client(active=4, flags={4: P.PF_MOUSE})
        app._dispatch(("MOUSE_WHEEL_UP", 30, 8, None))
        sent = [d for n, d in fs.take() if n == "INPUT"]
        self.assertEqual([d[0] for d in sent], [4])


class Keys(Base):
    def run_keys(self, app, *keys):
        app._dispatch(PREFIX)
        for k in keys:
            app._dispatch(k)

    def test_new_float_starts_in_the_directory_of_the_active_pane(self):
        app, fs = self.client(floats=())
        self.run_keys(app, "u")
        got = commands(fs)
        self.assertEqual(got[0][0], "float")
        self.assertEqual(got[0][1]["window"], 1)
        self.assertTrue(got[0][1]["inherit"])
        self.assertEqual(got[0][1]["cwd"], "/home/test")

    def test_popup_asks_for_the_command(self):
        app, fs = self.client(floats=())
        app.transport.feed(list("ls -l 'a b'") + ["ENTER"])
        self.run_keys(app, "Q")
        got = commands(fs)
        self.assertEqual(got[0][0], "popup")
        self.assertEqual(got[0][1]["command"], ["ls", "-l", "a b"])
        self.assertFalse(got[0][1]["keep"])
        app.transport.feed(list("make") + ["ENTER"])
        self.run_keys(app, "ALT_q")
        got = commands(fs)
        self.assertEqual((got[0][1]["command"], got[0][1]["keep"]), (["make"], True))

    def test_popup_cancelled_or_unsplittable(self):
        app, fs = self.client(floats=())
        app.transport.feed(["ESCAPE"])
        self.run_keys(app, "Q")
        self.assertEqual(commands(fs), [])
        app.transport.feed(list("echo 'unclosed") + ["ENTER"])
        self.run_keys(app, "Q")
        self.assertEqual(commands(fs), [])
        self.assertTrue(any("not a command" in t[0] for t in app._toasts))

    def test_float_or_sink_the_active_pane(self):
        app, fs = self.client(active=2)
        self.run_keys(app, "g")
        self.assertEqual(commands(fs), [("float-pane", {"pane": 2})])
        app.select_pane(4)
        fs.take()
        self.run_keys(app, "g")
        self.assertEqual(commands(fs), [("sink-pane", {"pane": 4})])

    def test_toggle_the_layer(self):
        app, fs = self.client()
        self.run_keys(app, ";")
        self.assertEqual(commands(fs), [("float-toggle", {"window": 1})])

    def test_toggle_is_not_available_without_floats(self):
        app, fs = self.client(floats=())
        self.run_keys(app, ";")
        self.assertEqual(commands(fs), [])
        self.assertTrue(any("not available" in t[0] for t in app._toasts))

    def test_move_keys_move_a_floating_pane_only(self):
        app, fs = self.client(active=4)
        self.run_keys(app, "SHIFT_LEFT")
        self.assertEqual(commands(fs), [("float-move", {"pane": 4, "dx": -4, "dy": 0})])
        app._dispatch("SHIFT_DOWN")                                 # repeat: no prefix needed
        self.assertEqual(commands(fs), [("float-move", {"pane": 4, "dx": 0, "dy": 2})])
        app.select_pane(1)
        fs.take()
        self.run_keys(app, "SHIFT_UP")
        self.assertEqual(commands(fs), [])

    def test_the_border_keys_resize_a_floating_pane_through_the_server(self):
        app, fs = self.client(active=4)
        self.run_keys(app, "CTRL_RIGHT")
        self.assertEqual(commands(fs), [("resize-pane", {"pane": 4, "move": "right", "amount": 1})])

    def test_next_pane_visits_the_floats(self):
        app, fs = self.client(active=3)
        self.run_keys(app, "o")
        self.assertEqual(app.active_pane, 4)
        self.run_keys(app, "o")
        self.assertEqual(app.active_pane, 1)

    def test_a_dead_popup_closes_on_escape_q_or_enter(self):
        for key in ("ESCAPE", "q", "ENTER"):
            app, fs = self.client(active=4, flags={4: P.PF_DEAD})
            fs.take()
            app._dispatch(key)
            self.assertEqual(commands(fs), [("kill-pane", {"pane": 4})], key)
        app, fs = self.client(active=4)                              # a live one gets the key
        fs.take()
        app._dispatch("q")
        self.assertEqual([(d[0], d[2]) for n, d in fs.take() if n == "INPUT"], [(4, "q")])

    def test_save_layout_tells_what_it_left_out(self):
        app, fs = self.client()
        app.transport.feed(list("mine") + ["ENTER"])
        self.run_keys(app, "S")
        req, name, _args = [d for n, d in fs.take() if n == "COMMAND"][0]
        self.assertEqual(name, "dump-layout")
        fs.reply(req, True, {"layout": {"version": 1, "windows": [
            {"name": "w", "layout": {"cwd": "/tmp"}}]},
            "notes": ["1 floating pane not saved: a layout file holds the tiled panes"]})
        pump(app)
        self.assertTrue(any("1 floating pane not saved" in t[0] for t in app._toasts),
                        app._toasts)


class Registry(Base):
    def test_entries_are_in_every_surface(self):
        reg = C.Registry(C.default_commands())
        want = {"float-new": ("Pane", "u"), "popup": ("Pane", "Q"), "popup-keep": ("Pane", "ALT_q"),
                "float-pane": ("Pane", "g"), "float-toggle": ("Pane", ";"),
                "float-move-left": ("Pane", "SHIFT_LEFT")}
        for cid, (menu, key) in want.items():
            cmd = reg.get(cid)
            self.assertEqual((cmd.menu, reg.binding(cid)[0]), (menu, key), cid)
        self.assertEqual(reg.hint("float-new"), "Ctrl+B u")
        keys = [k for k in (reg.binding(c.id)[0] for c in reg) if k]
        self.assertEqual(len(keys), len(set(keys)), "a key is bound twice")

    def test_read_only_clients_cannot_use_them(self):
        app, fs = make_client(self, obj=float_obj([(4, (20, 5, 30, 8))]), readonly=True)
        for cid in ("float-new", "popup", "popup-keep", "float-pane", "float-toggle",
                    "float-move-left"):
            self.assertFalse(app.registry.get(cid).enabled(app), cid)

    def test_palette_and_menu_list_them(self):
        app, fs = self.client()
        labels = [e[0] for e in app.registry.palette(app, app.run_command)]
        self.assertIn("Pane: New floating pane", labels)
        self.assertIn("Pane: Run in a popup...", labels)
        menu = dict(app.registry.menubar(app, app.run_command))
        self.assertIn("New &floating pane", [i["label"] for i in menu["&Pane"]])

    def test_the_layout_parses_the_floating_part(self):
        lay = Layout(float_obj([(4, (20, 5, 30, 8)), (5, (22, 6, 30, 8))]))
        self.assertEqual(lay.float_at(30, 8), 5)
        self.assertEqual(lay.float_at(21, 5), 4)
        self.assertEqual(lay.float_at(2, 2), 0)
        self.assertEqual(lay.pane_at(30, 8), 5)
        self.assertEqual(lay.view_rect(4), (21, 6, 28, 6))
        self.assertEqual(lay.view_rect(1), lay.rects[1])
        self.assertEqual(lay.cycle(), [1, 2, 3, 4, 5])


if __name__ == "__main__":
    unittest.main()

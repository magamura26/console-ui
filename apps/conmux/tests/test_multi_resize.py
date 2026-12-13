"""X4.1 (defects carried over from X3): resize keys move the border in the
direction of the arrow, as tmux does (the rightmost pane shrinks on
"resize right"); a border drag inside a nested split of the same direction
moves the boundary that was grabbed (3-level layout)."""
import unittest

from conmux import layout
from conmux.layout import Leaf

from tests.multi_support import MultiTest
from tests.support import spawn

R = (0, 0, 81, 24)


def three_levels():
    """``h[ v[ h[1, 2], 3 ], 4 ]``: the root boundary (left of 4) has panes
    2 and 3 on its left; pane 2's nearest horizontal split is the inner one."""
    t = Leaf(1)
    t = layout.split(t, 1, 4, "h")
    t = layout.split(t, 1, 3, "v")
    t = layout.split(t, 1, 2, "h")
    return t


class MoveBorder(unittest.TestCase):
    def test_arrow_direction_like_tmux(self):
        t = layout.split(Leaf(1), 1, 2, "h")
        r = layout.place(t, R)
        # pane 1 has a neighbour on the right: right grows it, left shrinks it
        g = layout.place(layout.move_border(t, R, 1, "right", 5), R)
        self.assertEqual((g[1][2], g[2][0]), (r[1][2] + 5, r[2][0] + 5))
        g = layout.place(layout.move_border(t, R, 1, "left", 5), R)
        self.assertEqual(g[1][2], r[1][2] - 5)
        # the rightmost pane: right moves its left border right (it shrinks)
        g = layout.place(layout.move_border(t, R, 2, "right", 5), R)
        self.assertEqual((g[2][0], g[2][2]), (r[2][0] + 5, r[2][2] - 5))
        g = layout.place(layout.move_border(t, R, 2, "left", 5), R)
        self.assertEqual((g[2][0], g[2][2]), (r[2][0] - 5, r[2][2] + 5))
        # vertical likewise: the bottom pane shrinks on down
        v = layout.split(Leaf(1), 1, 2, "v")
        r = layout.place(v, R)
        g = layout.place(layout.move_border(v, R, 2, "down", 3), R)
        self.assertEqual((g[2][1], g[2][3]), (r[2][1] + 3, r[2][3] - 3))
        g = layout.place(layout.move_border(v, R, 1, "down", 3), R)
        self.assertEqual(g[1][3], r[1][3] + 3)
        # no split along that axis: nothing moves; minimums hold
        self.assertEqual(layout.move_border(v, R, 1, "right", 3), v)
        g = layout.place(layout.move_border(t, R, 2, "right", 500), R)
        self.assertEqual(g[2][2], layout.MIN_COLS)

    def test_level_names_the_boundary_in_a_three_level_layout(self):
        t = three_levels()
        r = layout.place(t, R)
        self.assertLess(r[1][0], r[2][0])
        self.assertLess(r[2][0], r[4][0])
        self.assertEqual(r[3][1], r[1][1] + r[1][3] + 1)
        # what X3's drag did: pane 2's nearest split is the inner one
        wrong = layout.place(layout.resize(t, R, 2, dx=5), R)
        self.assertEqual(wrong[4], r[4])                 # the root boundary stayed
        # the root boundary, named by level 0
        g = layout.place(layout.move_border(t, R, 2, "right", 5, level=0), R)
        self.assertEqual(g[4][0], r[4][0] + 5)
        self.assertEqual(g[3][2], r[3][2] + 5)
        self.assertEqual(g[1][2] + g[2][2], r[1][2] + r[2][2] + 5)
        # level 2 is the inner split: only the 1|2 boundary moves
        g = layout.place(layout.move_border(t, R, 1, "right", 4, level=2), R)
        self.assertEqual((g[2][0], g[4]), (r[2][0] + 4, r[4]))
        # a level that is not a border of that axis after the pane
        for pane, d, lvl in ((2, "right", 2), (1, "right", 1), (2, "down", 0), (2, "right", 9)):
            with self.assertRaises(ValueError):
                layout.move_border(t, R, pane, d, 1, level=lvl)

    def test_client_drag_sends_the_level_of_the_grabbed_boundary(self):
        from conmux import proto as P
        from tests.fake_server import compose, layout_obj, make_client
        t = three_levels()
        cols, rows = R[2], R[3]
        obj = layout_obj(cols, rows, [1, 2, 3, 4], layout.to_json(t, R))
        app, fs = make_client(self, cols=cols, rows=rows + 1, obj=obj)
        compose(app)
        r = layout.place(t, R)
        x = r[4][0] - 1                                  # the root boundary column
        y = r[2][1] + 1                                  # beside pane 2
        b = app.layout.boundary_at(x, y)
        self.assertEqual((b["depth"], b["pane"]), (0, 2))
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x + 5, y, 0))
        sent = [(d[1], d[2]) for n, d in fs.take() if n == "COMMAND"]
        self.assertEqual(sent, [("resize-pane", {"pane": 2, "move": "right", "amount": 5,
                                                 "level": 0})])
        # the inner boundary (between 1 and 2) has its own level
        x2 = r[2][0] - 1
        b2 = app.layout.boundary_at(x2, y)
        self.assertEqual((b2["depth"], b2["pane"]), (2, 1))
        self.assertIsNotNone(P)


class OnTheServer(MultiTest):
    def test_resize_keys_and_a_three_level_drag(self):
        a = self.raw((81, 25))
        p1 = self.new(a, ["cat"])
        p4 = a.ok("split", spawn(self.env, pane=p1, dir="h", command=["cat"]))["pane"]
        p3 = a.ok("split", spawn(self.env, pane=p1, dir="v", command=["cat"]))["pane"]
        p2 = a.ok("split", spawn(self.env, pane=p1, dir="h", command=["cat"]))["pane"]

        def rects():
            out = {}

            def walk(n):
                if "pane" in n:
                    out[n["pane"]] = tuple(n["rect"])
                for ch in n.get("children", ()):
                    walk(ch)
            walk(a.layout["windows"][0]["tree"])
            return out
        r = rects()
        self.assertLess(r[p2][0], r[p4][0])
        # the rightmost pane on "right": its left border moves right
        a.ok("resize-pane", {"pane": p4, "move": "right", "amount": 2})
        a.wait(lambda: rects()[p4][0] == r[p4][0] + 2, what="move right")
        self.assertEqual(rects()[p4][2], r[p4][2] - 2)
        r = rects()
        # the real client drags the root boundary beside pane 2
        app = self.app((81, 25))
        self.wait_app(app, lambda: app.layout is not None and len(app.layout.rects) == 4,
                      "the layout")
        x, y = r[p4][0] - 1, r[p2][1] + 1
        self.assertEqual(app.layout.boundary_at(x, y)["depth"], 0)
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x - 6, y, 0))
        app.conn.flush()
        a.wait(lambda: rects()[p4][0] == r[p4][0] - 6, what="the root boundary moved")
        g = rects()
        self.assertEqual(g[p3][2], r[p3][2] - 6)
        self.assertEqual(g[p1][2] + g[p2][2], r[p1][2] + r[p2][2] - 6)
        # a bad level is refused
        ok, res = a.command("resize-pane", {"pane": p2, "move": "right", "level": 2})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))


if __name__ == "__main__":
    unittest.main()

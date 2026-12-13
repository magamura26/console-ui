"""X2.3: layout arithmetic (pure; runs on every platform)."""
import itertools
import random
import unittest

from conmux import layout, proto
from conmux.layout import Leaf, Split


def check_tiling(test, node, rect):
    """Every pane inside ``rect``, no two overlapping, splits exact."""
    rects = layout.place(node, rect)
    x0, y0, w0, h0 = rect
    for p, (x, y, w, h) in rects.items():
        test.assertGreaterEqual(w, 0)
        test.assertGreaterEqual(h, 0)
        test.assertTrue(x0 <= x and x + w <= x0 + w0 and y0 <= y and y + h <= y0 + h0,
                        (p, (x, y, w, h), rect))
    for (a, ra), (b, rb) in itertools.combinations(rects.items(), 2):
        ox = min(ra[0] + ra[2], rb[0] + rb[2]) - max(ra[0], rb[0])
        oy = min(ra[1] + ra[3], rb[1] + rb[3]) - max(ra[1], rb[1])
        test.assertFalse(ox > 0 and oy > 0, (a, ra, b, rb))
    js = layout.to_json(node, rect)
    mw, mh = layout.min_size(node)
    fits = w0 >= mw and h0 >= mh

    def walk(n):
        if "pane" in n:
            test.assertEqual(tuple(n["rect"]), rects[n["pane"]])
            return
        x, y, w, h = n["rect"]
        kids = n["children"]
        along = sum(k["rect"][2 if n["split"] == "h" else 3] for k in kids) + len(kids) - 1
        if fits:
            test.assertEqual(along, w if n["split"] == "h" else h)
        for k in kids:
            walk(k)
    walk(js)
    if fits:
        for p, (x, y, w, h) in rects.items():
            test.assertGreaterEqual(w, layout.MIN_COLS, (p, rect))
            test.assertGreaterEqual(h, layout.MIN_ROWS, (p, rect))
    return rects


class TestDistribute(unittest.TestCase):
    def test_even_and_remainders(self):
        self.assertEqual(layout.distribute(100, [0.5, 0.5], [2, 2]), [50, 50])
        self.assertEqual(layout.distribute(199, [0.5, 0.5], [2, 2]), [100, 99])
        out = layout.distribute(101, [1 / 3.0] * 3, [2, 2, 2])
        self.assertEqual(sum(out), 101)
        self.assertLessEqual(max(out) - min(out), 1)

    def test_minimums(self):
        self.assertEqual(layout.distribute(10, [0.9, 0.1], [2, 5]), [5, 5])
        self.assertEqual(layout.distribute(3, [0.5, 0.5], [2, 2]), [2, 1])
        self.assertEqual(layout.distribute(0, [0.5, 0.5], [2, 2]), [0, 0])
        self.assertEqual(layout.distribute(7, [1.0], [2]), [7])


class TestTree(unittest.TestCase):
    R = (0, 0, 200, 59)

    def three(self):
        t = layout.split(Leaf(1), 1, 2, "h")
        return layout.split(t, 2, 3, "v")

    def test_protocol_example(self):
        t = layout.split(Leaf(1), 1, 2, "h")
        self.assertEqual(layout.place(t, self.R), {1: (0, 0, 100, 59), 2: (101, 0, 99, 59)})
        js = layout.to_json(t, self.R)
        self.assertEqual(js["split"], "h")
        self.assertEqual(js["ratios"], [0.5, 0.5])

    def test_three_panes(self):
        t = self.three()
        self.assertEqual(layout.leaves(t), [1, 2, 3])
        rects = check_tiling(self, t, self.R)
        self.assertEqual(rects[2], (101, 0, 99, 29))
        self.assertEqual(rects[3], (101, 30, 99, 29))

    def test_same_direction_adds_a_sibling(self):
        t = layout.split(layout.split(Leaf(1), 1, 2, "h"), 2, 3, "h")
        self.assertIsInstance(t, Split)
        self.assertEqual(len(t.children), 3)
        self.assertAlmostEqual(sum(t.ratios), 1.0)
        t = layout.split(t, 1, 4, "h", before=True)
        self.assertEqual(layout.leaves(t), [4, 1, 2, 3])

    def test_remove_collapses(self):
        t = self.three()
        t2 = layout.remove(t, 3)
        self.assertEqual(t2, Split("h", [Leaf(1), Leaf(2)], [0.5, 0.5]))
        self.assertEqual(layout.remove(layout.remove(t2, 2), 1), None)
        # a nested split of the same direction merges into its grandparent
        t = layout.split(layout.split(Leaf(1), 1, 2, "h"), 2, 3, "v")
        t = layout.split(t, 3, 4, "h")
        t = layout.remove(t, 2)
        self.assertEqual(t.dir, "h")
        self.assertEqual(layout.leaves(t), [1, 3, 4])
        self.assertAlmostEqual(sum(t.ratios), 1.0)
        check_tiling(self, t, self.R)

    def test_resize(self):
        t = layout.split(Leaf(1), 1, 2, "h")
        t = layout.resize(t, self.R, 1, dx=10)
        self.assertEqual(layout.place(t, self.R)[1][2], 110)
        t = layout.resize(t, self.R, 2, dx=-5)      # last child: takes from the one before
        self.assertEqual(layout.place(t, self.R)[2][2], 84)
        t = layout.resize(t, self.R, 1, dx=1000)    # clamped at the neighbour's minimum
        self.assertEqual(layout.place(t, self.R)[2][2], layout.MIN_COLS)
        t3 = layout.resize(self.three(), self.R, 2, dy=4)
        self.assertEqual(layout.place(t3, self.R)[2][3], 33)
        self.assertEqual(layout.resize(Leaf(1), self.R, 1, dx=5), Leaf(1))

    def test_neighbour(self):
        t = self.three()
        self.assertEqual(layout.neighbour(t, self.R, 1, "right"), 2)
        self.assertEqual(layout.neighbour(t, self.R, 3, "left"), 1)
        self.assertEqual(layout.neighbour(t, self.R, 2, "down"), 3)
        self.assertEqual(layout.neighbour(t, self.R, 3, "up"), 2)
        self.assertIsNone(layout.neighbour(t, self.R, 1, "left"))

    def test_can_split_and_min_size(self):
        t = self.three()
        self.assertEqual(layout.min_size(t), (5, 3))
        self.assertTrue(layout.can_split(t, self.R, 3, "v"))
        self.assertFalse(layout.can_split(t, (0, 0, 10, 4), 3, "v"))
        self.assertFalse(layout.can_split(t, (0, 0, 7, 59), 3, "h"))

    def test_survives_resizes(self):
        t = self.three()
        for w in range(1, 260, 7):
            for h in range(1, 90, 5):
                check_tiling(self, t, (0, 0, w, h))

    def test_random_trees(self):
        rnd = random.Random(7)
        for _ in range(60):
            t = Leaf(1)
            n = 1
            for _ in range(rnd.randint(1, 9)):
                n += 1
                t = layout.split(t, rnd.choice(layout.leaves(t)), n, rnd.choice("hv"),
                                 rnd.uniform(0.1, 0.9), rnd.random() < 0.3)
                if rnd.random() < 0.3:
                    t = layout.resize(t, (0, 0, 160, 50), rnd.choice(layout.leaves(t)),
                                      rnd.randint(-20, 20), rnd.randint(-10, 10))
            self.assertEqual(sorted(layout.leaves(t)), sorted(set(layout.leaves(t))))
            for size in ((160, 50), (40, 12), (300, 80), (3, 2)):
                check_tiling(self, t, (0, 0) + size)
            while len(layout.leaves(t)) > 1:
                t = layout.remove(t, rnd.choice(layout.leaves(t)))
                check_tiling(self, t, (0, 0, 120, 40))

    def test_json_passes_the_protocol_check(self):
        t = self.three()
        obj = {"session": {"id": 1, "name": "0"}, "size": [200, 59], "active_window": 1,
               "windows": [{"id": 1, "index": 0, "name": "sh", "active_pane": 1, "zoomed": 0,
                            "tree": layout.to_json(t, self.R), "floating": []}],
               "panes": [{"id": i, "window": 1, "flags": 0} for i in (1, 2, 3)]}
        self.assertEqual(proto.decode_layout(proto.encode_layout(obj)), obj)


if __name__ == "__main__":
    unittest.main()

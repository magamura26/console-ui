"""X7.1 against a real server: floating panes and popups.

The server owns the geometry (outer rectangles in the window's cells,
clamped to the pane area); a floating pane is an ordinary pane that is not
in the layout tree: it has frames, input, a size (the interior), flags
(``PF_FLOATING``), synchronized input; tiled panes under it keep running."""
import os
import subprocess
import sys
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import floats, proto
    from conmux.client_layout import Layout

SH = ["sh", "-c", "exec cat -v"]


def floating(layout, wid=None):
    """``{pane: rect}`` of the first (or given) window's floating panes."""
    w = [x for x in layout["windows"] if wid in (None, x["id"])][0]
    return dict((f["pane"], f["rect"]) for f in w["floating"])


@unittest.skipUnless(LINUX, "Linux only")
class Base(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "t", extra_env={
            "SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "", "CONUI_NO_BELL": "1"})
        self.addCleanup(self.srv.stop)
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.c = self.client(size=(100, 31), new=True)          # pane area 100 x 30
        self.a = self.c.ok("new", self.spawn(command=SH))["pane"]
        self.c.wait(lambda: self.a in self.c.mirrors, what="a frame")

    def client(self, **hello):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        extra.setdefault("cwd", self.home)
        return support.spawn(self.env, **extra)

    def lay(self, c=None):
        return Layout((c or self.c).layout)

    def new_float(self, **extra):
        args = self.spawn(command=SH)
        args.update(extra)
        res = self.c.ok("float", args)
        self.c.wait(lambda: res["pane"] in self.c.mirrors and
                    res["pane"] in floating(self.c.layout), what="the float's frame")
        return res

    def entry(self, pane, c=None):
        return [p for p in (c or self.c).layout["panes"] if p["id"] == pane][0]


class Floats(Base):
    def test_a_float_is_a_pane_above_the_layout(self):
        res = self.new_float(w=40, h=10)
        f = res["pane"]
        rect = floating(self.c.layout)[f]
        self.assertEqual(rect[2:], [42, 12])                    # outer = screen + frame
        self.assertEqual(rect[0], (100 - 42) // 2 + 0)
        e = self.entry(f)
        self.assertTrue(e["flags"] & proto.PF_FLOATING)
        self.assertEqual(e["size"], [40, 10])                   # the program's screen
        self.assertEqual(self.c.mirrors[f].cols, 40)
        self.assertEqual(self.c.mirrors[f].height, 10)
        w = self.c.layout["windows"][0]
        self.assertEqual(w["active_pane"], f)
        self.assertIn(f, [p["id"] for p in self.c.layout["panes"]])
        # the tiled pane did not change size and is not in the tree of the layout
        lay = self.lay()
        self.assertEqual(lay.order, [self.a])
        self.assertEqual(lay.rects[self.a][2:], (100, 30))
        self.assertEqual(lay.floating, [f])
        self.assertEqual(lay.active_pane, f)
        # input goes to the floating pane, and to nobody else
        self.c.type(f, "hello\r")
        self.c.wait_text(f, "hello")
        self.assertNotIn("hello", self.c.screen(self.a))

    def test_the_pane_under_a_float_keeps_running(self):
        f = self.new_float(w=30, h=8)["pane"]
        self.c.type(self.a, "under\r")
        self.c.wait_text(self.a, "under")
        # move the float over the whole area and back: the pane under it is current
        self.c.ok("float-move", {"pane": f, "x": 0, "y": 0})
        self.c.type(self.a, "more\r")
        self.c.wait_text(self.a, "more")
        self.assertIn("under", self.c.screen(self.a))

    def test_move_and_resize_are_clamped_to_the_window(self):
        f = self.new_float(w=30, h=8)["pane"]
        r = self.c.ok("float-move", {"pane": f, "x": 500, "y": 500})["rect"]
        self.assertEqual(r, [100 - 32, 30 - 10, 32, 10])
        r = self.c.ok("float-move", {"pane": f, "dx": -1000, "dy": -1000})["rect"]
        self.assertEqual(r[:2], [0, 0])
        res = self.c.ok("float-resize", {"pane": f, "w": 2, "h": 1})
        self.assertEqual(res["rect"][2:], [floats.MIN_W, floats.MIN_H])
        res = self.c.ok("float-resize", {"pane": f, "w": 4096, "h": 4096})
        self.assertEqual(res["rect"], [0, 0, 100, 30])
        self.assertEqual(res["size"], [98, 28])
        self.c.wait(lambda: self.c.mirrors[f].cols == 98 and self.c.mirrors[f].height == 28)
        self.assertEqual(floating(self.c.layout)[f], [0, 0, 100, 30])
        # resize-pane works on a floating pane too: the program's screen
        res = self.c.ok("resize-pane", {"pane": f, "cols": 20, "rows": 5})
        self.assertEqual(res["size"], [20, 5])
        res = self.c.ok("resize-pane", {"pane": f, "move": "right", "amount": 3})
        self.assertEqual(res["size"], [23, 5])
        res = self.c.ok("resize-pane", {"pane": f, "dx": -3, "dy": 2})
        self.assertEqual(res["size"], [20, 7])

    def test_the_rectangle_is_clamped_again_when_the_window_changes(self):
        f = self.new_float(w=40, h=10)["pane"]
        self.c.ok("float-move", {"pane": f, "x": 58, "y": 20})
        before = floating(self.c.layout)[f]
        self.assertEqual(before, [58, 18, 42, 12])
        self.c.resize(60, 21)                                   # 60 x 20
        self.c.wait(lambda: self.c.layout["size"] == [60, 20])
        self.assertEqual(floating(self.c.layout)[f], [18, 8, 42, 12])
        self.assertEqual(self.entry(f)["size"], [40, 10])
        self.c.resize(20, 9)                                    # smaller than the float
        self.c.wait(lambda: self.c.layout["size"] == [20, 8])
        r = floating(self.c.layout)[f]
        self.assertEqual(r, [0, 0, 20, 8])
        self.c.wait(lambda: self.entry(f)["size"] == [18, 6])
        self.c.resize(100, 31)                                  # and it gets its size back
        self.c.wait(lambda: self.c.layout["size"] == [100, 30])
        self.assertEqual(floating(self.c.layout)[f], before)

    def test_z_order_and_selecting(self):
        f1 = self.new_float(w=20, h=5)["pane"]
        f2 = self.new_float(w=20, h=5)["pane"]
        order = lambda: [f["pane"] for f in sorted(self.c.layout["windows"][0]["floating"],
                                                   key=lambda f: f["z"])]
        self.assertEqual(order(), [f1, f2])
        self.c.ok("select-pane", {"pane": f1})
        self.c.wait(lambda: order() == [f2, f1], what="f1 on top")
        self.assertEqual(self.c.layout["windows"][0]["active_pane"], f1)
        self.c.ok("select-pane", {"pane": self.a})
        self.c.wait(lambda: self.c.layout["windows"][0]["active_pane"] == self.a)
        self.assertEqual(order(), [f2, f1])

    def test_hide_and_show_the_layer(self):
        f = self.new_float(w=30, h=8)["pane"]
        res = self.c.ok("float-toggle", {})
        self.assertEqual(res, {"hidden": True, "floats": 1})
        self.c.wait(lambda: self.c.layout["windows"][0]["floats_hidden"])
        lay = self.lay()
        self.assertEqual((lay.floating, lay.nfloats), ([], 1))
        self.assertEqual(lay.active_pane, self.a)               # the tiled pane has the focus
        # it keeps running: no frame is sent while it is hidden, the screen is there after
        self.c.drain(0.2)
        n = len(self.c.frames)
        seq = self.c.type(f, "x")                               # (input still reaches it)
        self.c.ok("capture-pane", {"pane": f})                  # a round trip
        self.c.drain(0.3)
        self.assertFalse([fr for fr in self.c.frames[n:] if fr[0] == f], "frames of a hidden pane")
        self.assertEqual(self.c.ok("capture-pane", {"pane": f})["lines"][0], "x")
        res = self.c.ok("float-toggle", {})
        self.assertEqual(res["hidden"], False)
        self.c.wait(lambda: not self.c.layout["windows"][0]["floats_hidden"])
        self.c.wait(lambda: self.c.frames and self.c.frames[-1][0] == f or
                    any(fr[0] == f and fr[4] for fr in self.c.frames[n:]), what="a keyframe")
        self.assertEqual(self.lay().floating, [f])
        self.c.wait_text(f, "x")

    def test_selecting_a_hidden_float_shows_the_layer(self):
        f = self.new_float(w=30, h=8)["pane"]
        self.c.ok("float-toggle", {})
        self.c.wait(lambda: self.c.layout["windows"][0]["floats_hidden"])
        self.c.ok("select-pane", {"pane": f})
        self.c.wait(lambda: not self.c.layout["windows"][0]["floats_hidden"])
        self.assertEqual(self.lay().floating, [f])

    def test_toggle_without_floats_is_an_error(self):
        ok, res = self.c.command("float-toggle", {})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "failed")

    def test_float_a_tiled_pane_and_sink_it_again(self):
        b = self.c.ok("split", self.spawn(dir="h", command=SH))["pane"]
        self.c.wait(lambda: len(self.lay().rects) == 2)
        res = self.c.ok("float-pane", {"pane": b})
        self.assertEqual(res["pane"], b)
        self.c.wait(lambda: b in floating(self.c.layout))
        lay = self.lay()
        self.assertEqual(lay.order, [self.a])
        self.assertEqual(lay.rects[self.a][2:], (100, 30))      # the neighbour took the space
        self.assertEqual(self.entry(b)["size"], [floating(self.c.layout)[b][2] - 2,
                                                  floating(self.c.layout)[b][3] - 2])
        self.c.ok("float-move", {"pane": b, "x": 0, "y": 0})
        # sink: it is a leaf of the tree again, next to the pane that was active
        self.c.ok("select-pane", {"pane": self.a})
        self.c.ok("sink-pane", {"pane": b})
        self.c.wait(lambda: not floating(self.c.layout) and len(self.lay().rects) == 2)
        lay = self.lay()
        self.assertEqual(sorted(lay.order), sorted([self.a, b]))
        self.assertFalse(self.entry(b)["flags"] & proto.PF_FLOATING)
        # the pane kept its screen across both moves
        self.c.type(b, "still-here\r")
        self.c.wait_text(b, "still-here")

    def test_a_window_keeps_one_tiled_pane(self):
        ok, res = self.c.command("float-pane", {"pane": self.a})
        self.assertFalse(ok)
        self.assertIn("one tiled pane", res["message"])
        f = self.new_float()["pane"]
        ok, res = self.c.command("split", self.spawn(pane=f, command=SH))
        self.assertFalse(ok)                                    # a float is not split
        ok, res = self.c.command("zoom-pane", {"pane": f})
        self.assertFalse(ok)
        ok, res = self.c.command("sink-pane", {"pane": self.a})
        self.assertFalse(ok)
        ok, res = self.c.command("float-move", {"pane": self.a, "x": 3})
        self.assertFalse(ok)

    def test_the_last_tiled_pane_ends_and_a_float_takes_its_place(self):
        f = self.new_float(w=30, h=8)["pane"]
        self.c.ok("kill-pane", {"pane": self.a})
        self.c.wait(lambda: not floating(self.c.layout) and self.lay().order == [f])
        self.assertFalse(self.entry(f)["flags"] & proto.PF_FLOATING)
        self.assertEqual(self.lay().rects[f][2:], (100, 30))
        self.c.wait(lambda: self.entry(f)["size"] == [100, 30])
        self.assertEqual(self.c.layout["windows"][0]["active_pane"], f)

    def test_killing_a_float_returns_the_focus(self):
        f = self.new_float()["pane"]
        self.assertEqual(self.c.layout["windows"][0]["active_pane"], f)
        self.c.ok("kill-pane", {"pane": f})
        self.c.wait(lambda: not floating(self.c.layout))
        self.assertEqual(self.c.layout["windows"][0]["active_pane"], self.a)

    def test_at_most_16_floats_per_window(self):
        for _ in range(floats.MAX_FLOATS):
            self.c.ok("float", self.spawn(command=["sleep", "300"], w=10, h=2))
        ok, res = self.c.command("float", self.spawn(command=["sleep", "300"]))
        self.assertFalse(ok)
        self.assertIn("at most %d" % floats.MAX_FLOATS, res["message"])

    def test_bad_arguments(self):
        for args in ({"w": 0}, {"w": "150%"}, {"w": "abc"}, {"h": -4}, {"x": -1}, {"w": True},
                     {"command": "ls"}, {"command": []}):
            ok, res = self.c.command("float", self.spawn(**args))
            self.assertFalse(ok, args)
            self.assertEqual(res["error"], "bad-args", (args, res))
        f = self.new_float()["pane"]
        for cmd, args in (("float-move", {"pane": f, "x": "3"}),
                          ("float-resize", {"pane": f, "w": 0}),
                          ("float-toggle", {"on": "yes"})):
            ok, res = self.c.command(cmd, args)
            self.assertFalse(ok, (cmd, args))
            self.assertEqual(res["error"], "bad-args", (cmd, res))

    def test_scripting_sees_floating_panes(self):
        f = self.new_float()["pane"]
        panes = self.c.ok("list-panes", {})["panes"]
        self.assertEqual([(p["id"], p["pane_index"], p["floating"]) for p in panes],
                         [(self.a, 0, False), (f, 1, True)])
        win = self.c.ok("list-windows", {})["windows"][0]
        self.assertEqual(win["panes"], [self.a, f])
        res = self.c.ok("resolve-target", {"target": ":0.1"})
        self.assertEqual(res["pane"], f)
        self.c.ok("send-keys", {"pane": "%%%d" % f, "literal": True, "args": ["via-keys"]})
        self.c.wait_text(f, "via-keys")

    def test_a_floating_pane_joins_the_synchronized_group(self):
        f = self.new_float(w=30, h=6)["pane"]
        res = self.c.ok("sync-panes", {"on": True})
        self.assertEqual(res["panes"], sorted([self.a, f]))
        self.c.wait(lambda: self.entry(f)["flags"] & proto.PF_SYNC)
        self.assertTrue(self.lay().synced())
        self.c.type(f, "both\r")
        self.c.wait_text(f, "both")
        self.c.wait_text(self.a, "both")

    def test_zoom_leaves_the_floating_layer_in_place(self):
        b = self.c.ok("split", self.spawn(dir="h", command=SH))["pane"]
        f = self.new_float(w=30, h=6)["pane"]
        self.c.ok("zoom-pane", {"pane": b})
        self.c.wait(lambda: self.c.layout["windows"][0]["zoomed"] == b)
        lay = self.lay()
        self.assertEqual((lay.zoomed, lay.floating), (b, [f]))
        self.c.type(f, "over-zoom\r")
        self.c.wait_text(f, "over-zoom")                        # frames of a float while zoomed

    def test_presets_arrange_tiled_panes_only(self):
        b = self.c.ok("split", self.spawn(dir="h", command=SH))["pane"]
        f = self.new_float(w=30, h=6)["pane"]
        before = floating(self.c.layout)[f]
        self.c.ok("select-layout", {"name": "even-vertical"})
        self.c.wait(lambda: self.lay().rects[self.a][3] != self.lay().rects[b][3] or
                    self.lay().rects[self.a][0] == self.lay().rects[b][0])
        self.assertEqual(floating(self.c.layout)[f], before)
        self.assertEqual(sorted(self.lay().order), sorted([self.a, b]))

    def test_the_directory_of_the_active_pane(self):
        sub = os.path.join(self.home, "work")
        os.mkdir(sub)
        sh = self.c.ok("new-window", self.spawn(command=["sh"]))["pane"]
        self.c.wait(lambda: sh in self.c.mirrors)
        self.c.type(sh, "cd %s\r" % sub)
        self.c.type(sh, "echo mark-$((6*7))\r")
        self.c.wait_text(sh, "mark-42")
        res = self.c.ok("float", self.spawn(command=["sh", "-c", "pwd; exec cat"], inherit=True,
                                            cwd="/"))
        self.c.wait_text(res["pane"], sub)
        res = self.c.ok("float", self.spawn(command=["sh", "-c", "pwd; exec cat"], cwd="/"))
        self.c.wait_text(res["pane"], "/")
        self.assertNotIn(sub, self.c.screen(res["pane"]))

    def test_dump_layout_says_what_it_leaves_out(self):
        self.new_float()
        res = self.c.ok("dump-layout", {})
        self.assertEqual(len(res["notes"]), 1)
        self.assertIn("1 floating pane not saved", res["notes"][0])
        leaves = []

        def walk(n):
            leaves.append(n) if "split" not in n else [walk(k) for k in n["children"]]
        walk(res["layout"]["windows"][0]["layout"])
        self.assertEqual(len(leaves), 1)                        # the tiled pane only
        res = self.c.ok("dump-layout", {"all": True})
        self.assertIn("1 floating pane not saved", res["notes"][0])


class Popups(Base):
    def test_a_popup_closes_when_its_command_ends(self):
        res = self.c.ok("popup", self.spawn(command=["sh", "-c", "echo popped; sleep 0.3"],
                                            w=30, h=5))
        p = res["pane"]
        self.c.wait(lambda: p in floating(self.c.layout))
        self.c.wait_text(p, "popped")
        self.c.wait(lambda: p not in floating(self.c.layout), what="the popup to close")
        self.assertEqual(self.lay().active_pane, self.a)
        self.assertNotIn(p, [x["id"] for x in self.c.layout["panes"]])
        self.assertNotIn(p, self.c.exits)               # a clean end is no news

    def test_a_failing_popup_closes_too_unless_kept(self):
        res = self.c.ok("popup", self.spawn(command=["sh", "-c", "echo bad; exit 3"]))
        p = res["pane"]
        self.c.wait(lambda: p not in floating(self.c.layout))
        self.assertEqual(self.c.exits.get(p), 3)        # a failure is announced

    def test_kept_on_error_stays_with_its_output(self):
        res = self.c.ok("popup", self.spawn(command=["sh", "-c", "echo oops; exit 3"], keep=True))
        p = res["pane"]
        self.c.wait(lambda: self.entry(p)["flags"] & proto.PF_DEAD, what="the popup to end")
        self.c.wait_text(p, "oops")
        self.c.wait_text(p, "exited with status 3")
        self.assertIn(p, floating(self.c.layout))
        self.assertTrue(self.entry(p)["flags"] & proto.PF_FLOATING)
        self.assertEqual(self.c.exits.get(p), 3)
        self.c.ok("kill-pane", {"pane": p})
        self.c.wait(lambda: p not in floating(self.c.layout))

    def test_kept_popup_that_succeeds_closes(self):
        res = self.c.ok("popup", self.spawn(command=["sh", "-c", "echo fine"], keep=True))
        p = res["pane"]
        self.c.wait(lambda: p not in floating(self.c.layout))

    def test_a_missing_program_is_an_error_not_a_pane(self):
        ok, res = self.c.command("popup", self.spawn(command=["/no/such/program-x7"]))
        self.assertFalse(ok)
        self.assertEqual(floating(self.c.layout), {})

    def test_popup_sizes(self):
        res = self.c.ok("popup", self.spawn(command=SH))
        self.assertEqual(res["rect"][2:], [80, 21])              # 80% x 70% of 100 x 30
        self.assertEqual(res["rect"][:2], [10, 4])               # centred
        res = self.c.ok("popup", self.spawn(command=SH, w="50%", h=6, x=0, y=1))
        self.assertEqual(res["rect"], [0, 1, 50, 8])

    def test_conmux_popup_on_the_command_line(self):
        def cli(*argv):
            return subprocess.run([sys.executable, "-m", "conmux", "popup", "-L", "t"] + list(argv),
                                  env=support.child_env(self.env), capture_output=True, text=True,
                                  timeout=30, cwd=self.home)
        r = cli("-w", "30", "-h", "4", "--", "sh", "-c", "pwd; exec cat")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.c.wait(lambda: len(floating(self.c.layout)) == 1)
        p = list(floating(self.c.layout))[0]
        self.c.wait_text(p, self.home)                           # the directory of the caller
        self.assertEqual(self.entry(p)["size"], [30, 4])
        r = cli("-E", "-w", "bogus", "--", "true")
        self.assertEqual(r.returncode, 2)
        self.assertIn("cells (80) or a share (50%)", r.stderr)


class TwoClients(Base):
    def test_a_second_client_and_a_reattach_see_the_same_rectangles(self):
        f = self.new_float(w=30, h=6)["pane"]
        self.c.ok("float-move", {"pane": f, "x": 7, "y": 5})
        d = self.client(size=(100, 31))
        d.wait(lambda: f in floating(d.layout))
        self.assertEqual(floating(d.layout)[f], [7, 5, 32, 8])
        d.wait(lambda: f in d.mirrors)
        # moved by the other one: both are told
        d.ok("float-move", {"pane": f, "dx": 3, "dy": 1})
        self.c.wait(lambda: floating(self.c.layout)[f] == [10, 6, 32, 8])
        d.wait(lambda: floating(d.layout)[f] == [10, 6, 32, 8])
        # detach and attach again: the same rectangle (it lives in the server)
        self.c.detach()
        self.c.wait(lambda: self.c.closed)
        e = self.client(size=(100, 31))
        e.wait(lambda: f in floating(e.layout))
        self.assertEqual(floating(e.layout)[f], [10, 6, 32, 8])

    def test_read_only_clients_see_floats_but_cannot_change_them(self):
        f = self.new_float(w=30, h=6)["pane"]
        ro = self.client(size=(60, 20), readonly=True)
        ro.wait(lambda: f in floating(ro.layout))
        for cmd, args in (("float", self.spawn(command=SH)), ("popup", self.spawn(command=SH)),
                          ("float-pane", {"pane": self.a}), ("sink-pane", {"pane": f}),
                          ("float-toggle", {}), ("float-move", {"pane": f, "x": 1}),
                          ("float-resize", {"pane": f, "w": 20}),
                          ("resize-pane", {"pane": f, "dx": 1})):
            ok, res = ro.command(cmd, args)
            self.assertFalse(ok, cmd)
            self.assertEqual(res["error"], "read-only", cmd)
        self.assertEqual(floating(self.c.layout)[f][2:], [32, 8])


if __name__ == "__main__":
    unittest.main()

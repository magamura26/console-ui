"""X7.11 against a real server: the overview (EXT ``overview``, drawn by the
server at 2 Hz and only while some client has it open)."""
import os
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import floats, overview, proto
    from tests.fs_support import FsClient
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase
    FsClient = object


class OvClient(FsClient):
    """A client that offers ``CAP_OVERVIEW`` and keeps the overview messages."""

    def __init__(self, path):
        FsClient.__init__(self, path)
        self.caps_offered = proto.CAP_FS | proto.CAP_OVERVIEW
        self.ovs = []               # (time, decoded)
        self.bodies = []

    def hello(self, size=(80, 25), **kw):
        kw.setdefault("mode", "attach")
        kw.setdefault("caps", proto.CAP_FS | proto.CAP_OVERVIEW)
        return FsClient.hello(self, size=size, **kw)

    def _handle(self, mtype, payload):
        if mtype == proto.EXT:
            name, body = proto.decode_ext(payload)
            if name == "overview":
                self.bodies.append(bytes(body))
                self.ovs.append((time.monotonic(), overview.decode(body)))
            return
        FsClient._handle(self, mtype, payload)

    def last(self):
        return self.ovs[-1][1]


def glyphs(win, W, H):
    """A window's masks as rows of braille text."""
    m = win["masks"]
    return ["".join(overview.braille(b) for b in m[y * W:(y + 1) * W]) for y in range(H)]


def lit(win, W, H, x0, y0, x1, y1):
    m = win["masks"]
    return sum(bin(m[y * W + x]).count("1") for y in range(y0, y1) for x in range(x0, x1))


@unittest.skipUnless(LINUX, "Linux only")
class Overview(MultiTest):
    name = "ov"
    W, H = 40, 12

    def setUp(self):
        MultiTest.setUp(self)
        self.c = self.client()
        self.p1 = self.c.ok("new", spawn(self.env, command=["sh", "-c", "exec cat"]))["pane"]
        self.c.wait(lambda: self.p1 in self.c.mirrors)

    def client(self, size=(100, 31), **kw):
        c = OvClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(size=size, **kw)
        return c

    def open(self, c=None, W=None, H=None):
        c = c or self.c
        n = len(c.ovs)
        c.ok("overview-open", {"w": W or self.W, "h": H or self.H})
        c.wait(lambda: len(c.ovs) > n, what="the first overview")
        return c.last()

    def quiet(self):
        """Wait until the server has no timer left (housekeeping done)."""
        end = time.monotonic() + 15
        while self.stats()["timers"]:
            self.assertLess(time.monotonic(), end)
            self.c.pump(0.2)

    def stats(self, c=None):
        return (c or self.c).ok("stats")

    # ---- what it shows -------------------------------------------------------------
    def test_one_message_with_every_window(self):
        w2 = self.c.ok("new-window", spawn(self.env, command=["sh", "-c", "exec cat"], name="logs"))
        self.c.wait(lambda: len(self.c.layout["windows"]) == 2)
        ov = self.open()
        self.assertEqual((ov["w"], ov["h"], ov["truncated"]), (40, 12, 0))
        self.assertEqual([(w["index"], w["name"]) for w in ov["windows"]], [(0, "sh"), (1, "logs")]
                         if ov["windows"][0]["name"] == "sh" else
                         [(0, ov["windows"][0]["name"]), (1, "logs")])
        self.assertEqual(ov["active"], self.c.layout["active_window"])
        self.assertEqual(ov["session"], self.c.layout["session"]["id"])
        for w in ov["windows"]:
            self.assertEqual(len(w["masks"]), 40 * 12)
        self.assertEqual(ov["windows"][1]["active_pane"], w2["pane"])

    def test_text_becomes_dots_where_it_is(self):
        ov = self.open()
        self.assertEqual(lit(ov["windows"][0], 40, 12, 0, 0, 40, 12), 0)    # an empty shell
        line = "x" * 90
        for i in range(5):
            # wait for the echo and cat's copy, else the next echo mixes into the copy
            self.c.type(self.p1, line + "\r")
            self.c.wait(lambda: self.c.text(self.p1).count(line) == 2 * (i + 1), what="line copy")
        self.c.wait(lambda: lit(self.c.last()["windows"][0], 40, 12, 0, 0, 40, 12) > 0,
                    what="dots")
        win = self.open()["windows"][0]                 # a fresh drawing of the finished screen
        top = lit(win, 40, 12, 0, 0, 40, 4)             # 10 lines of 30 are in the top 4 rows
        self.assertGreater(top, 20)
        self.assertEqual(lit(win, 40, 12, 0, 6, 40, 12), 0)
        self.assertEqual(lit(win, 40, 12, 38, 0, 40, 12), 0)   # nothing printed at the right edge
        self.assertTrue(all(0x2800 <= ord(ch) <= 0x28FF for row in glyphs(win, 40, 12) for ch in row))

    def test_panes_are_drawn_where_they_are_with_an_outline(self):
        p2 = self.c.ok("split", spawn(self.env, dir="h", command=["sh", "-c", "exec cat"]))["pane"]
        self.c.wait(lambda: p2 in self.c.mirrors)
        ov = self.open()
        win = ov["windows"][0]
        rects = dict((p["id"], p["r"]) for p in win["panes"])
        self.assertEqual(sorted(rects), sorted([self.p1, p2]))
        a, b = rects[self.p1], rects[p2]
        self.assertEqual((a[0], a[1], a[3]), (0, 0, 12))
        self.assertTrue(18 <= a[2] <= 21 and 19 <= b[0] <= 21 and b[2] == 40 and b[3] == 12, rects)
        # the outline: the top left glyph of a pane has its top and left dots
        m = win["masks"]
        self.assertEqual(m[0] & 0x4F, 0x4F)         # the corner: the left column and the top dots
        self.assertTrue(lit(win, 40, 12, 0, 0, 40, 1) >= 40)       # the top line runs across
        # the active pane is the new one
        self.assertEqual(win["active_pane"], p2)

    def test_a_floating_pane_covers_what_is_under_it_and_a_hidden_one_does_not(self):
        for _ in range(25):
            self.c.type(self.p1, "z" * 90 + "\r")
        self.c.wait_text(self.p1, "z" * 90)
        ov = self.open()
        before = lit(ov["windows"][0], 40, 12, 14, 3, 26, 9)
        self.assertGreater(before, 30)
        f = self.c.ok("float", spawn(self.env, command=["sh", "-c", "exec cat"], w="30%", h="30%",
                                     x=35, y=8))["pane"]
        n = len(self.c.ovs)
        self.c.wait(lambda: len(self.c.ovs) > n, what="the float in it")
        win = self.c.last()["windows"][0]
        fp = [p for p in win["panes"] if p["id"] == f][0]
        self.assertTrue(fp["float"])
        x0, y0, x1, y1 = fp["r"]
        inner = lit(win, 40, 12, x0 + 1, y0 + 1, x1 - 1, y1 - 1)
        self.assertEqual(inner, 0)                  # an empty float: the text below is gone
        self.assertGreater(lit(win, 40, 12, x0, y0, x1, y0 + 1), 0)     # but its outline is there
        self.c.ok("float-toggle", {})
        n = len(self.c.ovs)
        self.c.wait(lambda: len(self.c.ovs) > n, what="the hidden layer")
        win = self.c.last()["windows"][0]
        self.assertEqual([p["id"] for p in win["panes"]], [self.p1])
        self.assertEqual(lit(win, 40, 12, x0, y0, x1, y1), lit(
            ov["windows"][0], 40, 12, x0, y0, x1, y1))

    def test_a_file_manager_pane_gets_a_label_not_dots(self):
        c = self.client()
        res = c.ok("fm-new", {"cwd": self.env.root, "env": []})
        c.wait(lambda: any(p.get("kind") == "fm" for p in c.layout["panes"]))
        ov = self.open(c)
        win = ov["windows"][0]
        fm = [p for p in win["panes"] if p["fm"]]
        self.assertEqual(len(fm), 1)
        self.assertEqual(fm[0]["id"], res["pane"])
        self.assertEqual(len(win["labels"]), 1)
        gx, gy, text = win["labels"][0]
        self.assertEqual(text, "files")
        x0, y0, x1, y1 = fm[0]["r"]
        self.assertTrue(x0 <= gx and gx + len(text) <= x1 and y0 <= gy < y1)
        self.assertEqual(sum(win["masks"][gy * 40 + gx + i] for i in range(len(text))), 0)

    def test_window_names_are_data(self):
        self.c.ok("rename-window", {"name": "a\x1b]0;x\x07b"}) if False else None
        # a name with a control character cannot be set through the protocol; the encoder
        # still makes one visible when it gets one (a restored session, a future path)
        class W(object):
            id, index, active = 1, 0, 1
            name = "evil\x1b[31m\x07name"
            zoomed = 0
        class S(object):
            id, active = 1, W()
        body = overview.encode(S(), 8, 3, [(W(), bytes(24), [], [])])
        text = overview.decode(body)["windows"][0]["name"]
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertIn("evil", text)

    # ---- when it is drawn and sent ---------------------------------------------------------
    def test_no_timer_and_no_work_while_no_overview_is_open(self):
        self.quiet()
        st0 = self.stats()
        self.assertEqual(st0["overview"]["open"], 0)
        self.c.drain(1.6)
        st1 = self.stats()
        self.assertEqual((st1["timers"], st1["passes"] - st0["passes"]), (0, 1))   # our request only
        self.assertEqual(st1["overview"]["ticks"], 0)

    def test_open_ticks_twice_a_second_and_close_ends_it(self):
        self.open()
        t0 = self.stats()["overview"]["ticks"]
        end = time.monotonic() + 2.1
        while time.monotonic() < end:
            self.c.pump(0.05)
        t1 = self.stats()["overview"]["ticks"]
        self.assertTrue(3 <= t1 - t0 <= 6, t1 - t0)                # 2 Hz
        self.c.ok("overview-close")
        self.quiet()
        a = self.stats()
        self.c.drain(1.3)
        b = self.stats()
        self.assertEqual((b["timers"], b["passes"] - a["passes"]), (0, 1))
        self.assertEqual(b["overview"]["open"], 0)

    def test_an_unchanged_screen_sends_nothing_a_change_sends_one_message(self):
        self.open()
        self.c.drain(1.3)
        n = len(self.c.ovs)
        self.c.drain(1.3)
        self.assertEqual(len(self.c.ovs), n)                       # nothing changed: nothing sent
        self.c.type(self.p1, "change\r")
        self.c.wait(lambda: len(self.c.ovs) > n, what="the change")
        # idle again; the pane under a window that did not change is not drawn again
        drawn = self.stats()["overview"]["drawn"]
        self.c.drain(1.2)
        self.assertEqual(self.stats()["overview"]["drawn"], drawn)

    def test_a_closed_connection_ends_the_ticks(self):
        d = self.client()
        d.ok("overview-open", {"w": 20, "h": 6})
        c0 = self.stats()["overview"]
        self.assertEqual(c0["open"], 1)
        d.close()
        self.c.drain(1.3)
        a = self.stats()
        self.c.drain(1.3)
        b = self.stats()
        self.assertEqual(a["overview"]["open"], 0)
        self.assertEqual(b["overview"]["ticks"], a["overview"]["ticks"])

    def test_two_clients_two_sizes(self):
        d = self.client(size=(60, 20))
        self.open()
        self.open(d, 16, 4)
        self.assertEqual((self.c.last()["w"], self.c.last()["h"]), (40, 12))
        self.assertEqual((d.last()["w"], d.last()["h"]), (16, 4))
        self.assertEqual(len(d.last()["windows"][0]["masks"]), 64)

    def test_a_read_only_client_may_open_it(self):
        ro = self.client(size=(60, 20), readonly=True)
        ov = self.open(ro, 20, 5)
        self.assertEqual(len(ov["windows"]), 1)
        ok, res = ro.command("overview-close")
        self.assertTrue(ok)
        ok, res = ro.command("select-window", {"index": 0})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "read-only")

    def test_bad_requests(self):
        for args in ({}, {"w": 4, "h": 5}, {"w": 20, "h": 99}, {"w": "20", "h": 5},
                     {"w": 20}, {"w": True, "h": 5}):
            ok, res = self.c.command("overview-open", args)
            self.assertFalse(ok, args)
            self.assertEqual(res["error"], "bad-args", args)
        ctl = self.client(mode="control", size=None)
        ok, res = ctl.command("overview-open", {"w": 20, "h": 5})
        self.assertFalse(ok)
        self.assertEqual(self.stats()["overview"]["open"], 0)

    def test_the_message_is_bounded(self):
        for i in range(70):
            self.c.ok("new-window", spawn(self.env, command=["sleep", "300"]))
        ov = self.open(None, 80, 24)
        n = len(ov["windows"])
        self.assertEqual(n, overview.MAX_GLYPHS // (80 * 24))
        self.assertEqual(n + ov["truncated"], 71)
        self.assertLessEqual(len(self.c.bodies[-1]), overview.MAX_GLYPHS + 30000)
        ov = self.open(None, 40, 12)
        self.assertEqual(len(ov["windows"]), 64)                   # at most MAX_WINDOWS
        self.assertEqual(ov["truncated"], 71 - 64)
        self.assertLess(len(self.c.bodies[-1]), 64 * 40 * 12 + 64 * 400)

    def test_size_of_a_four_window_session(self):
        for i in range(3):
            self.c.ok("new-window", spawn(self.env, command=["sh", "-c", "exec cat"]))
        self.open()
        self.assertEqual(len(self.c.ovs[-1][1]["windows"]), 4)
        size = len(self.c.bodies[-1])
        self.assertLess(size, 4 * 40 * 12 + 1600)                  # masks plus a small header
        self.assertGreater(size, 4 * 40 * 12)

    def test_the_overview_survives_an_upgrade(self):
        self.open()
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", self.name],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        n = len(self.c.ovs)
        self.c.type(self.p1, "after-upgrade\r")
        self.c.wait(lambda: len(self.c.ovs) > n, what="an overview after the upgrade")
        self.assertEqual(self.stats()["overview"]["open"], 1)


if __name__ == "__main__":
    unittest.main()

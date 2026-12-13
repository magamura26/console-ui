"""X2.3: sessions, windows, layout and commands over the protocol."""
import os
import subprocess
import sys
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import proto


def leaves(tree):
    if "pane" in tree:
        return [tree["pane"]]
    out = []
    for c in tree["children"]:
        out.extend(leaves(c))
    return out


def rects(tree, out=None):
    out = {} if out is None else out
    if "pane" in tree:
        out[tree["pane"]] = tuple(tree["rect"])
    else:
        for c in tree["children"]:
            rects(c, out)
    return out


@unittest.skipUnless(LINUX, "Linux only")
class ModelTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "m")
        self.addCleanup(self.srv.stop)
        self.addCleanup(self._log_on_failure)

    def _log_on_failure(self):
        out = getattr(self, "_outcome", None)
        errs = getattr(getattr(out, "result", None), "errors", []) + \
            getattr(getattr(out, "result", None), "failures", [])
        if any(t is self for t, _ in errs) or "Traceback" in self.srv.log():
            sys.stderr.write("\n--- server log ---\n%s\n" % self.srv.log())

    def client(self, size=(120, 41), **kw):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(size=size, **kw)
        return c

    def new(self, c, **kw):
        kw.setdefault("command", ["cat"])
        return c.ok("new", spawn(self.env, **kw))

    def window(self, c):
        lay = c.layout
        for w in lay["windows"]:
            if w["id"] == lay["active_window"]:
                return w
        raise AssertionError("no active window")

    def sizes_settled(self, c):
        """Every pane's emulator size equals its rect in the last LAYOUT."""
        lay = c.layout
        if lay is None:
            return False
        want = {}
        for w in lay["windows"]:
            for p, r in rects(w["tree"]).items():
                want[p] = [r[2], r[3]]
        return all(pn["size"] == want[pn["id"]] for pn in lay["panes"] if pn["id"] in want)


class TestSessions(ModelTest):
    def test_new_attaches_and_sends_layout(self):
        c = self.client(size=(120, 41))
        res = self.new(c, name="work")
        self.assertEqual(res["name"], "work")
        lay = c.layout
        self.assertEqual(lay["session"], {"id": res["session"], "name": "work"})
        self.assertEqual(lay["size"], [120, 40])            # one status row
        w = self.window(c)
        self.assertEqual(w["tree"], {"pane": res["pane"], "rect": [0, 0, 120, 40]})
        self.assertEqual(w["name"], "cat")
        self.assertEqual(lay["panes"][0]["size"], [120, 40])
        ls = c.ok("ls")["sessions"]
        self.assertEqual([(s["name"], s["windows"], s["attached"]) for s in ls], [("work", 1, 1)])

    def test_three_panes_survive_resizes(self):
        c = self.client(size=(200, 60))
        a = self.new(c)["pane"]
        b = c.ok("split", spawn(self.env, command=["cat"], dir="h"))["pane"]
        d = c.ok("split", spawn(self.env, command=["cat"], dir="v", pane=b))["pane"]
        w = self.window(c)
        self.assertEqual(leaves(w["tree"]), [a, b, d])
        self.assertEqual(w["active_pane"], d)
        r = rects(w["tree"])
        self.assertEqual(r, {a: (0, 0, 100, 59), b: (101, 0, 99, 29), d: (101, 30, 99, 29)})
        for size in ((80, 24), (300, 90), (31, 9), (200, 60), (150, 50)):
            c.resize(*size)
            c.wait(lambda: c.layout["size"] == [size[0], size[1] - 1], what="layout %r" % (size,))
            c.wait(lambda: self.sizes_settled(c), what="pane sizes %r" % (size,))
            got = rects(self.window(c)["tree"])
            self.assertEqual(sorted(got), sorted([a, b, d]))
        panes = c.ok("list-panes")["panes"]
        self.assertEqual([p["size"] for p in panes],
                         [list(rects(self.window(c)["tree"])[p["id"]][2:]) for p in panes])

    def test_split_too_small(self):
        c = self.client(size=(4, 3))
        self.new(c)
        ok, res = c.command("split", spawn(self.env, command=["cat"], dir="h"))
        self.assertFalse(ok)
        self.assertEqual(res["error"], "failed")

    def test_kill_select_zoom_resize(self):
        c = self.client(size=(200, 60))
        a = self.new(c)["pane"]
        b = c.ok("split", spawn(self.env, command=["cat"], dir="h"))["pane"]
        self.assertEqual(c.ok("select-pane", {"dir": "left"})["pane"], a)
        self.assertEqual(self.window(c)["active_pane"], a)
        res = c.ok("resize-pane", {"dx": 20})
        self.assertEqual(res["size"], [120, 59])
        self.assertEqual(rects(self.window(c)["tree"])[b], (121, 0, 79, 59))
        res = c.ok("resize-pane", {"pane": b, "cols": 50})
        self.assertEqual(res["size"], [50, 59])
        self.assertEqual(c.ok("zoom-pane")["zoomed"], a)
        w = self.window(c)
        self.assertEqual(w["tree"], {"pane": a, "rect": [0, 0, 200, 59]})
        flags = dict((p["id"], p["flags"]) for p in c.layout["panes"])
        self.assertTrue(flags[a] & proto.PF_ZOOMED)
        c.wait(lambda: self.sizes_settled(c) and c.layout["panes"][0]["size"] == [200, 59])
        self.assertEqual(c.ok("zoom-pane")["zoomed"], 0)
        c.ok("kill-pane", {"pane": a})
        w = self.window(c)
        self.assertEqual(w["tree"], {"pane": b, "rect": [0, 0, 200, 59]})
        self.assertEqual(w["active_pane"], b)
        ok, res = c.command("kill-pane", {"pane": a})
        self.assertEqual((ok, res["error"]), (False, "no-such-pane"))

    def test_windows(self):
        c = self.client()
        first = self.new(c)
        res = c.ok("new-window", spawn(self.env, command=["cat"], name="two"))
        self.assertEqual(res["index"], 1)
        self.assertEqual(c.layout["active_window"], res["window"])
        self.assertEqual([w["name"] for w in c.layout["windows"]], ["cat", "two"])
        self.assertEqual(c.ok("select-window", {"index": 0})["window"], first["window"])
        self.assertEqual(c.ok("select-window", {"delta": 1})["window"], res["window"])
        self.assertEqual(c.ok("select-window", {"last": True})["window"], first["window"])
        c.ok("rename-window", {"name": "main"})
        c.ok("rename-session", {"name": "renamed"})
        self.assertEqual(c.layout["session"]["name"], "renamed")
        self.assertEqual(c.layout["windows"][0]["name"], "main")
        c.ok("kill-window", {"window": first["window"]})
        self.assertEqual([w["id"] for w in c.layout["windows"]], [res["window"]])
        self.assertEqual(c.layout["active_window"], res["window"])
        ok, res2 = c.command("rename-session", {"name": "bad/name"})
        self.assertEqual((ok, res2["error"]), (False, "bad-args"))
        ok, res2 = c.command("select-window", {"index": 9})
        self.assertEqual(res2["error"], "no-such-window")

    def test_process_exit_closes_the_pane(self):
        c = self.client(size=(100, 31))
        a = self.new(c)["pane"]
        b = c.ok("split", spawn(self.env, command=["sh", "-c", "read x; exit 7"]))["pane"]
        c.ok("send-keys", {"pane": b, "keys": ["ENTER"]})
        c.wait(lambda: b in c.exits, what="PANE_EXIT")
        self.assertEqual(c.exits[b], 7)
        c.wait(lambda: leaves(self.window(c)["tree"]) == [a])
        self.assertEqual(self.window(c)["active_pane"], a)

    def test_remain_on_exit(self):
        c = self.client()
        self.new(c)
        c.ok("set-option", {"name": "remain-on-exit", "value": True})
        b = c.ok("split", spawn(self.env, command=["sh", "-c", "echo hi; exit 5"]))["pane"]
        c.wait(lambda: b in c.exits)
        self.assertEqual(c.exits[b], 5)
        c.wait(lambda: any(p["id"] == b and p["flags"] & proto.PF_DEAD for p in c.layout["panes"]))
        lines = c.ok("capture-pane", {"pane": b})["lines"]
        self.assertIn("hi", lines)
        self.assertIn("[process exited with status 5]", lines)
        c.ok("kill-pane", {"pane": b})
        self.assertEqual(len(c.layout["panes"]), 1)

    def test_last_pane_ends_session_then_server(self):
        c = self.client()
        p = self.new(c, command=["sh", "-c", "read x; exit 0"])["pane"]
        c.ok("send-keys", {"pane": p, "keys": ["ENTER"]})
        c.wait(lambda: c.closed, what="close")
        self.assertEqual(c.error[0], proto.E_NO_SESSION)
        self.assertEqual(self.srv.wait(20), 0)
        self.assertIn("last session gone", self.srv.log())

    def test_attach_by_name_and_control(self):
        c = self.client()
        self.new(c, name="one")
        self.new(c, name="two")
        self.assertEqual(c.layout["session"]["name"], "two")
        d = self.client(session="one")
        self.assertEqual(d.layout["session"]["name"], "one")
        e = support.RawClient(self.srv.socket)
        self.addCleanup(e.close)
        with self.assertRaises(support.Refused):
            e.hello(session="nope")
        self.assertEqual(e.error[0], proto.E_NO_SESSION)
        # the most recent session when none is named; none with "new"
        f = self.client(new=True)
        self.assertIsNone(f.welcome["session"])
        self.assertIsNone(f.layout)
        g = self.client()
        self.assertEqual(g.welcome["session"], "one")       # d attached to it last
        env = support.child_env(self.env)
        r = subprocess.run([sys.executable, "-m", "conmux", "ls", "-L", "m"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^one: 1 window \(created .+\) \(attached\)$")
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-session", "-L", "m", "-t", "one"],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        d.wait(lambda: d.closed)
        self.assertEqual(d.error[0], proto.E_NO_SESSION)
        self.assertEqual([s["name"] for s in c.ok("ls")["sessions"]], ["two"])
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-session", "-L", "m", "-t", "nope"],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no session", r.stderr)

    def test_read_only_client(self):
        c = self.client()
        p = self.new(c)["pane"]
        ro = self.client(readonly=True)
        self.assertEqual(ro.layout["session"]["name"], c.layout["session"]["name"])
        ok, res = ro.command("split", spawn(self.env, command=["cat"]))
        self.assertEqual((ok, res["error"]), (False, "read-only"))
        ro.key(p, "x")
        ok, _ = c.command("ls")
        self.assertTrue(ok)
        self.assertEqual(c.ok("capture-pane", {"pane": p})["lines"][0], "")

    def test_bad_args_and_new_failures(self):
        c = self.client()
        self.new(c)
        ok, res = c.command("split", spawn(self.env, command=["cat"], dir="x"))
        self.assertEqual(res["error"], "bad-args")
        ok, res = c.command("new", spawn(self.env, command=["/nonexistent/prog"]))
        self.assertEqual((ok, res["error"]), (False, "failed"))
        ok, res = c.command("resize-pane", {"dx": "wide"})
        self.assertEqual(res["error"], "bad-args")
        ok, res = c.command("select-pane", {"dir": "sideways"})
        self.assertEqual(res["error"], "bad-args")

    def test_cwd_and_env_of_new_panes(self):
        c = self.client()
        cwd = os.path.join(self.env.root, "w d")
        os.mkdir(cwd)
        args = spawn(self.env, cwd=cwd, command=["sh", "-c", 'pwd; echo "L=$LANG T=$TERM"; exec cat'])
        args["env"] = ["LANG=C.UTF-8"]
        p = c.ok("new", args)["pane"]
        lines = []
        c.wait(lambda: lines.append(c.ok("capture-pane", {"pane": p})["lines"]) or
               "L=C.UTF-8 T=xterm-256color" in lines[-1], what="capture")
        self.assertIn(os.path.realpath(cwd), lines[-1])


if __name__ == "__main__":
    unittest.main()

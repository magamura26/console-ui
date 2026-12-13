"""X7.2 against a real server: presets by command, layout files (as data in
``new`` and ``apply-layout``), ``dump-layout``, invalid data changes nothing,
read-only clients, the command line (``conmux layouts``, ``new --layout``)."""
import json
import os
import subprocess
import sys
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import layout, layouts, proto
    from conmux.client_layout import Layout


def rects_of(c):
    return Layout(c.layout).rects


class Base(unittest.TestCase):
    NAME = "t"

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.extra = {"SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "",
                      "CONUI_NO_BELL": "1"}
        self.srv = support.ServerProc(self.env, self.NAME, extra_env=self.extra)
        self.addCleanup(self.srv.stop)
        self.addCleanup(support.kill_conmux, self.env.runtime)

    def client(self, **hello):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        return support.spawn(self.env, cwd=self.home, **extra)

    def panes(self, c, **args):
        return c.ok("list-panes", args)["panes"]

    def wait_sizes(self, c):
        """Until every pane's emulator has the size LAYOUT gives it."""
        def pred():
            lay = c.layout
            if lay is None:
                return False
            rects = rects_of(c)
            for p in lay["panes"]:
                r = rects.get(p["id"])
                if r is not None and list(p["size"]) != [r[2], r[3]]:
                    return False
            return True
        c.wait(pred, what="pane sizes")


@unittest.skipUnless(LINUX, "Linux only")
class Presets(Base):
    def four_panes(self):
        c = self.client(size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"]))
        c.wait(lambda: c.layout is not None)
        for d in ("h", "v", "v"):
            c.ok("split", self.spawn(dir=d))
        c.wait(lambda: len(rects_of(c)) == 4)
        return c

    def test_every_preset_gives_the_tree_the_module_computes(self):
        c = self.four_panes()
        area = (0, 0) + tuple(c.layout["size"])
        initial = Layout(c.layout).order
        for name in layouts.PRESETS:
            before = c.layouts
            res = c.ok("select-layout", {"name": name})
            self.assertEqual((res["name"], res["panes"]), (name, 4))
            c.wait(lambda: c.layouts > before)
            want = layout.place(layouts.preset_tree(name, initial), area)
            self.assertEqual(rects_of(c), want, name)
            self.wait_sizes(c)
        # the order of the panes is kept
        self.assertEqual(Layout(c.layout).order, initial)

    def test_cycle_wraps_and_ends_zoom(self):
        c = self.four_panes()
        pane = Layout(c.layout).active_pane
        c.ok("zoom-pane", {"pane": pane})
        c.wait(lambda: c.layout["windows"][0]["zoomed"] == pane)
        seen = []
        for _ in range(len(layouts.PRESETS) + 1):
            seen.append(c.ok("select-layout", {"cycle": True})["name"])
        self.assertEqual(seen, list(layouts.PRESETS) + [layouts.PRESETS[0]])
        c.wait(lambda: c.layout["windows"][0]["zoomed"] == 0)

    def test_tmux_style_targets_work_for_the_layout_commands(self):
        c = self.four_panes()
        name = c.layout["session"]["name"]
        res = c.ok("select-layout", {"name": "tiled", "window": "%s:0" % name})
        self.assertEqual(res["name"], "tiled")
        pane = Layout(c.layout).order[0]
        res = c.ok("sync-pane", {"pane": "%%%d" % pane})
        self.assertEqual(res["panes"], [pane])
        data = c.ok("dump-layout", {"window": "@%d" % c.layout["windows"][0]["id"]})["layout"]
        self.assertEqual(len(layouts.parse(data)[0].panes), 4)

    def test_bad_names_and_single_pane(self):
        c = self.client(size=(80, 25), new=True)
        c.ok("new", self.spawn(command=["sh"]))
        c.wait(lambda: c.layout is not None)
        ok, res = c.command("select-layout", {"name": "diagonal"})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "bad-args")
        ok, res = c.command("select-layout", {})
        self.assertFalse(ok)
        res = c.ok("select-layout", {"name": "tiled"})        # one pane: nothing to arrange
        self.assertEqual(res["panes"], 1)

    def test_read_only_client_cannot(self):
        c = self.four_panes()
        ro = self.client(readonly=True)
        ok, res = ro.command("select-layout", {"name": "tiled"})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "read-only")
        ok, res = ro.command("apply-layout", self.spawn(layout={"version": 1, "windows": [{"layout": {}}]}))
        self.assertEqual(res["error"], "read-only")
        self.assertEqual(len(self.panes(c)), 4)

    def test_pane_content_survives_a_preset(self):
        c = self.four_panes()
        pane = Layout(c.layout).order[0]
        c.type(pane, "echo kept-$((20+22))\r")
        c.wait_text(pane, "kept-42")
        c.ok("select-layout", {"name": "main-vertical"})
        self.wait_sizes(c)
        c.drain(0.2)
        c.wait_text(pane, "kept-42")


SPEC = {"version": 1, "windows": [
    {"name": "dev", "layout": {"split": "h", "ratios": [3, 1], "children": [
        {"cwd": "work", "title": "editor", "focus": True,
         "command": ["sh", "-c", "echo started-in-$(basename $PWD); sleep 600"]},
        {"split": "v", "children": [{"cwd": "/tmp"}, {"cwd": "~"}]}]}},
    {"name": "logs", "index": 7, "preset": "even-vertical",
     "panes": [{"command": ["sh", "-c", "echo log-one; sleep 600"]}, {}]}]}


@unittest.skipUnless(LINUX, "Linux only")
class Files(Base):
    def setUp(self):
        Base.setUp(self)
        os.mkdir(os.path.join(self.home, "work"), 0o700)

    def test_new_session_from_a_layout(self):
        c = self.client(size=(100, 31), new=True)
        res = c.ok("new", self.spawn(layout=SPEC, name="proj"))
        self.assertEqual(res["name"], "proj")
        c.wait(lambda: c.layout is not None and len(c.layout["windows"]) == 2)
        lay = c.layout
        self.assertEqual([w["name"] for w in lay["windows"]], ["dev", "logs"])
        self.assertEqual([w["index"] for w in lay["windows"]], [0, 7])
        self.assertEqual(lay["active_window"], lay["windows"][0]["id"])
        # panes of the first window, at the size the layout gives them
        rects = rects_of(c)
        self.assertEqual(len(rects), 3)
        self.wait_sizes(c)
        r0 = sorted(rects.values())[0]
        self.assertAlmostEqual(r0[2] / 100.0, 0.75, delta=0.03)       # ratios [3, 1]
        info = dict((p["id"], p) for p in self.panes(c))
        first = Layout(lay).order[0]
        self.assertEqual(Layout(lay).active_pane, first)              # focus: true
        c.wait_text(first, "started-in-work")
        self.assertEqual(info[first]["title"], "editor")
        self.assertEqual(info[first]["command"][0], "sh")
        # directories: relative to the cwd of the client, absolute, ~
        want = [os.path.join(self.home, "work"), "/tmp", self.home]
        got = [os.path.realpath("/proc/%d/cwd" % info[p]["pid"]) for p in Layout(lay).order]
        self.assertEqual(got, [os.path.realpath(w) for w in want])
        # the second window: a preset over a pane list
        wid = lay["windows"][1]["id"]
        self.assertEqual(lay["windows"][1]["tree"]["split"], "v")
        c.ok("select-window", {"window": wid})
        c.wait(lambda: c.layout["active_window"] == wid)
        c.wait_text(Layout(c.layout).order[0], "log-one")

    def test_invalid_layout_creates_nothing(self):
        keep = self.client(size=(80, 25), new=True)
        keep.ok("new", self.spawn(command=["sh"], name="keep"))
        keep.wait(lambda: keep.layout is not None)
        n_panes = len(self.panes(keep, all=True))
        bad = dict(SPEC)
        bad["windows"] = [SPEC["windows"][0],
                          {"name": "x", "layout": {"split": "h", "children": [{"bogus": 1}, {}]}}]
        c = self.client(mode="control")
        ok, res = c.command("new", self.spawn(layout=bad, name="nope"))
        self.assertFalse(ok)
        self.assertEqual(res["error"], "bad-args")
        self.assertIn("unknown key 'bogus'", res["message"])
        ok, res = c.command("apply-layout", self.spawn(layout=bad, session="keep"))
        self.assertEqual(res["error"], "bad-args")
        ok, res = c.command("apply-layout", self.spawn(layout="notadict", session="keep"))
        self.assertEqual(res["error"], "bad-args")
        self.assertEqual([s["name"] for s in c.ok("ls")["sessions"]], ["keep"])
        self.assertEqual(len(self.panes(c, all=True)), n_panes)
        self.assertEqual(len(keep.layout["windows"]), 1)

    def test_a_pane_that_cannot_start_leaves_nothing_behind(self):
        keep = self.client(size=(80, 25), new=True)
        keep.ok("new", self.spawn(command=["sh"], name="keep"))
        keep.wait(lambda: keep.layout is not None)
        n_panes = len(self.panes(keep, all=True))
        spec = {"version": 1, "windows": [
            {"name": "a", "panes": [{}, {"command": ["/nonexistent/program"]}]}]}
        c = self.client(mode="control")
        ok, res = c.command("apply-layout", self.spawn(layout=spec, session="keep"))
        if ok:
            # this host starts the program inside the pane (exec fails after the
            # fork): the pane is there and ends at once; nothing else to undo
            return
        self.assertEqual(res["error"], "failed")
        self.assertEqual(len(self.panes(c, all=True)), n_panes)

    def test_apply_layout_adds_windows_to_the_session(self):
        c = self.client(size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="s"))
        c.wait(lambda: c.layout is not None)
        res = c.ok("apply-layout", self.spawn(layout=SPEC))
        self.assertEqual(len(res["windows"]), 2)
        self.assertEqual(len(res["panes"]), 5)
        c.wait(lambda: len(c.layout["windows"]) == 3)
        names = [w["name"] for w in c.layout["windows"]]
        self.assertEqual(sorted(names), sorted(["sh", "dev", "logs"]))
        # the first window of the layout is shown
        shown = [w for w in c.layout["windows"] if w["id"] == c.layout["active_window"]][0]
        self.assertEqual(shown["name"], "dev")
        # asking again: index 7 is taken, the window gets another number
        c.ok("apply-layout", self.spawn(layout=SPEC))
        c.wait(lambda: len(c.layout["windows"]) == 5)
        idx = [w["index"] for w in c.layout["windows"]]
        self.assertEqual(len(idx), len(set(idx)))

    def test_dump_round_trip(self):
        c = self.client(size=(100, 31), new=True)
        c.ok("new", self.spawn(layout=SPEC, name="d"))
        c.wait(lambda: c.layout is not None and len(c.layout["windows"]) == 2)
        first, second, third = Layout(c.layout).order
        # a shell that announces its directory with OSC 7
        c.type(third, "printf '\\033]7;file://h/var/tmp\\007'; echo osc7-$((1+2))\r")
        c.wait_text(third, "osc7-3")
        c.ok("resize-pane", {"pane": first, "dx": -10})
        c.drain(0.3)
        data = c.ok("dump-layout", {})["layout"]
        specs = layouts.parse(data)
        ws = specs[0]
        self.assertEqual(ws.name, "dev")
        self.assertEqual(len(ws.panes), 3)
        self.assertEqual(ws.panes[0]["command"][0], "sh")           # declared in the layout
        self.assertEqual(ws.panes[0]["title"], "editor")
        self.assertIsNone(ws.panes[1]["command"])                   # a shell: none invented
        self.assertIsNone(ws.panes[2]["command"])
        self.assertEqual(ws.panes[2]["cwd"], "/var/tmp")            # OSC 7
        self.assertEqual(os.path.realpath(ws.panes[1]["cwd"]), os.path.realpath("/tmp"))  # /proc
        self.assertEqual(ws.active, 0)
        self.assertLess(ws.tree.ratios[0], 0.75)                    # the resize is in it
        whole = c.ok("dump-layout", {"all": True})["layout"]
        self.assertEqual([w["name"] for w in whole["windows"]], ["dev", "logs"])
        self.assertEqual([w["index"] for w in whole["windows"]], [0, 7])
        self.assertTrue(whole["windows"][0]["active"])
        layouts.parse(whole)
        # a dump applied to a new session gives the same structure
        c2 = self.client(mode="control")
        c2.ok("new", self.spawn(layout=whole, name="copy"))
        copy = c2.ok("dump-layout", {"all": True, "session": "copy"})["layout"]
        self.assertEqual(layouts.parse(copy)[0].tree.dir, "h")
        self.assertEqual(len(layouts.parse(copy)[0].panes), 3)


@unittest.skipUnless(LINUX, "Linux only")
class FileManagerPanes(Base):
    """A file-manager pane (F3) has no process: a layout and a dump record it
    as ``kind: "fm"`` with its two directories, and building one gives an fm
    pane again (its shell starts on demand)."""

    def test_dump_and_apply_keep_the_fm_pane_with_its_directories(self):
        os.mkdir(os.path.join(self.home, "right"), 0o700)
        c = self.client(size=(100, 31), new=True)
        c.ok("new", self.spawn(command=["sh"], name="s"))
        c.wait(lambda: c.layout is not None)
        fm = c.ok("fm-new", support.spawn(self.env, cwd="/tmp", right=os.path.join(self.home, "right")))
        data = c.ok("dump-layout", {"all": True, "session": "s"})["layout"]
        ws = layouts.parse(data)[0]
        kinds = [p["kind"] for p in ws.panes]
        self.assertEqual(kinds, ["shell", "fm"])
        fmspec = ws.panes[1]
        self.assertEqual((fmspec["cwd"], fmspec["right"], fmspec["command"]),
                         ("/tmp", os.path.join(self.home, "right"), None))
        # applying it makes an fm pane again, not a shell
        res = c.ok("apply-layout", self.spawn(layout=data))
        newfm = [p for p in res["panes"] if p not in (1, fm["pane"])][-1]
        st = c.ok("fm-state", {"pane": newfm})
        self.assertEqual([s["path"] for s in st["model"]["sides"]],
                         ["/tmp", os.path.join(self.home, "right")])
        self.assertIsNone(st["shell"])                      # no process yet
        info = dict((p["id"], p) for p in c.ok("list-panes", {"all": True})["panes"])
        self.assertEqual(info[newfm]["pid"], 0)

    def test_an_fm_only_window_is_named_files(self):
        spec = {"version": 1, "windows": [{"layout": {"kind": "fm", "cwd": "/tmp"}}]}
        c = self.client(size=(100, 31), new=True)
        c.ok("new", self.spawn(layout=spec, name="f"))
        c.wait(lambda: c.layout is not None)
        self.assertEqual(c.layout["windows"][0]["name"], "files")
        self.assertEqual(c.layout["panes"][0].get("kind"), "fm")

    def test_validation(self):
        bad = {"version": 1, "windows": [{"layout": {"kind": "fm", "command": ["ls"]}}]}
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.parse(bad)
        self.assertIn("no command", str(cm.exception))
        for leaf in ({"right": "/x"}, {"kind": "tab"}):
            with self.assertRaises(layouts.LayoutError):
                layouts.parse({"version": 1, "windows": [{"layout": leaf}]})
        c = self.client(mode="control")
        ok, res = c.command("new", self.spawn(layout=bad, name="x"))
        self.assertEqual((ok, res["error"]), (False, "bad-args"))


@unittest.skipUnless(LINUX, "Linux only")
class CommandLine(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.cenv = support.child_env(self.env, HOME=self.env.root, CONUI_NO_BELL="1",
                                      SHELL="/bin/sh")
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.env.apply()

    def conmux(self, *args, **kw):
        return subprocess.run([sys.executable, "-m", "conmux"] + list(args), env=self.cenv,
                              capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, **kw)

    def put(self, name, data, mode=0o600):
        d = os.path.join(self.env.configdir(), "layouts")
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, name + ".json")
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        os.chmod(path, mode)

    def test_layouts_lists_and_checks(self):
        r = self.conmux("layouts")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no layout files", r.stdout)
        self.put("good", SPEC)
        self.put("broken", {"version": 1, "windows": [{}]})
        self.put("loose", SPEC, 0o666)
        r = self.conmux("layouts")
        self.assertEqual(r.returncode, 1)
        self.assertIn("good\n", r.stdout)
        self.assertIn("broken: INVALID", r.stdout)
        self.assertIn("loose: INVALID: ", r.stdout)
        self.assertIn("writable by others", r.stdout)
        r = self.conmux("layouts", "good")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("window 0 (dev): 3 panes, split h/v", r.stdout)
        self.assertIn("window 1 (logs): 2 panes", r.stdout)
        r = self.conmux("layouts", "broken")
        self.assertEqual(r.returncode, 1)
        self.assertIn("broken.json", r.stderr)

    def test_new_with_a_bad_layout_starts_nothing(self):
        self.put("broken", {"version": 1, "windows": [{"layout": {"split": "z"}}]})
        r = self.conmux("new", "--layout", "broken", "-L", "t")
        self.assertEqual(r.returncode, 1)
        self.assertIn("windows[0].layout.split", r.stderr)
        r = self.conmux("new", "--layout", "missing", "-L", "t")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not exist", r.stderr)
        self.assertEqual(support.server_pids(self.env.runtime), [])     # no server was started
        self.put("loose", SPEC, 0o666)
        r = self.conmux("new", "--layout", "loose", "-L", "t")
        self.assertEqual(r.returncode, 1)
        self.assertIn("writable by others", r.stderr)

    def test_save_layout_from_a_running_session(self):
        srv = support.ServerProc(self.env, "t", extra_env={"SHELL": "/bin/sh", "HOME": self.env.root})
        self.addCleanup(srv.stop)
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(size=(100, 31), new=True)
        c.ok("new", support.spawn(self.env, layout=SPEC, name="s"))
        c.wait(lambda: c.layout is not None)
        r = self.conmux("save-layout", "saved", "-t", "s", "-L", "t")
        self.assertEqual(r.returncode, 0, r.stderr)
        path = os.path.join(self.env.configdir(), "layouts", "saved.json")
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        data, specs = layouts.load_file("saved")
        self.assertEqual(len(specs), 1)
        self.assertEqual(len(specs[0].panes), 3)
        r = self.conmux("save-layout", "saved", "-t", "s", "-L", "t")
        self.assertEqual(r.returncode, 1)
        self.assertIn("exists", r.stderr)
        r = self.conmux("save-layout", "saved", "-t", "s", "--session", "--force", "-L", "t")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(layouts.load_file("saved")[1]), 2)


@unittest.skipUnless(LINUX, "Linux only")
class EndToEnd(unittest.TestCase):
    """The real command line and a headless client process."""

    def test_new_layout_then_a_preset_by_key(self):
        from tests.test_mvp import Driver
        env = support.TempEnv()
        self.addCleanup(env.close)
        home = os.path.join(env.root, "home")
        os.mkdir(home, 0o700)
        d = os.path.join(env.configdir(), "layouts")
        os.makedirs(d, mode=0o700)
        path = os.path.join(d, "dev.json")
        with open(path, "w") as f:
            json.dump(SPEC, f)
        os.chmod(path, 0o600)
        os.mkdir(os.path.join(home, "work"), 0o700)
        cenv = support.child_env(env, SHELL="/bin/sh", HOME=home, PS1="$ ", ENV="",
                                 CONUI_NO_BELL="1", LANG="C.UTF-8")
        self.addCleanup(support.kill_conmux, env.runtime)
        a = Driver(env, ["new", "-L", "e2e", "-s", "proj", "--layout", "dev"], (110, 34), cenv)
        self.addCleanup(a.close)
        a.ok("wait_panes", count=3)
        dump = a.call("dump")
        self.assertEqual(dump["layout"]["session"], "proj")
        rects = dict((int(k), v) for k, v in dump["layout"]["rects"].items())
        order = sorted(rects)
        self.assertEqual(rects[order[0]][:2], [0, 0])
        self.assertGreater(rects[order[0]][2], 70)                    # ratios [3, 1]
        a.keys("CTRL_B", "ALT_3")                                      # main-horizontal
        end = support.time.monotonic() + 20
        while True:
            rects = dict((int(k), v) for k, v in a.call("dump")["layout"]["rects"].items())
            if rects[order[0]][2] == 110:                              # now full width on top
                break
            self.assertLess(support.time.monotonic(), end)
            a.call("wait_frame", timeout=0.5)
        self.assertEqual(rects[order[1]][1], rects[order[2]][1])
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)


if __name__ == "__main__":
    unittest.main()

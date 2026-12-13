"""X7.3, the pure parts (every platform): the saved-sessions file (reading, damage, merge, atomic write) and the snapshot of a session model."""
import json
import os
import shutil
import stat
import tempfile
import unittest

from conmux import layout, layouts, model, resurrect

POSIX = os.name == "posix"


def entry(name="a", order=1, size=(80, 24), **layout_kw):
    lay = {"version": 1, "name": name,
           "windows": [{"name": "w", "index": 0, "active": True,
                        "layout": {"split": "h", "ratios": [0.5, 0.5], "children": [
                            {"cwd": "/tmp", "focus": True},
                            {"cwd": "/", "command": ["top"], "title": "t"}]}}]}
    lay.update(layout_kw)
    return {"name": name, "order": order, "size": list(size),
            "options": {"remain-on-exit": False}, "layout": lay}


def data(*entries):
    return {"version": 1, "server": "x", "sessions": list(entries)}


class Saved(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmxr", dir="/tmp" if POSIX else None)
        self.addCleanup(shutil.rmtree, self.root, True)

    def put(self, name, obj, mode=0o600, raw=None):
        path = os.path.join(self.root, name)
        with open(path, "w") as f:
            f.write(raw if raw is not None else json.dumps(obj))
        if POSIX:
            os.chmod(path, mode)
        return path

    def test_reads_a_good_file(self):
        p = self.put("x.json", data(entry("a", 2), entry("b", 1)))
        d, sess = resurrect.read_file(p)
        self.assertEqual([s.name for s in sess], ["a", "b"])
        s = sess[0]
        self.assertEqual((s.order, s.size, s.remain, s.npanes()), (2, (80, 24), False, 2))
        self.assertEqual(s.specs[0].panes[1]["command"], ["top"])

    def test_missing_is_not_damage(self):
        with self.assertRaises(FileNotFoundError):
            resurrect.read_file(os.path.join(self.root, "none.json"))

    def test_every_kind_of_damage_is_one_clear_error(self):
        cases = {
            "junk": "{not json", "empty": "", "null": "null", "list": "[]",
            "version": json.dumps(dict(data(entry()), version=9)),
            "noversion": json.dumps({"sessions": []}),
            "sessions": json.dumps({"version": 1, "sessions": {}}),
            "entry": json.dumps(data("x")),
            "name": json.dumps(data(dict(entry(), name="bad/name"))),
            "twice": json.dumps(data(entry("a"), entry("a"))),
            "size": json.dumps(data(dict(entry(), size=[0, 24]))),
            "size2": json.dumps(data(dict(entry(), size="big"))),
            "order": json.dumps(data(dict(entry(), order=-1))),
            "options": json.dumps(data(dict(entry(), options={"remain-on-exit": 3}))),
            "layout": json.dumps(data(dict(entry(), layout={"version": 1, "windows": [{}]}))),
            "layoutver": json.dumps(data(dict(entry(), layout={"version": 5, "windows": []}))),
            "many": json.dumps(data(*[entry("n%d" % i) for i in range(resurrect.MAX_SESSIONS + 1)])),
        }
        for name, raw in cases.items():
            p = self.put(name + ".json", None, raw=raw)
            with self.assertRaises(resurrect.ResurrectError, msg=name):
                resurrect.read_file(p)

    def test_truncated_file(self):
        raw = json.dumps(data(entry("a")))
        p = self.put("t.json", None, raw=raw[:len(raw) // 2])
        with self.assertRaises(resurrect.ResurrectError):
            resurrect.read_file(p)

    @unittest.skipUnless(POSIX, "modes")
    def test_not_ours_alone(self):
        p = self.put("w.json", data(entry()), 0o666)
        with self.assertRaises(resurrect.ResurrectError) as cm:
            resurrect.read_file(p)
        self.assertIn("not yours alone", str(cm.exception))
        os.mkfifo(os.path.join(self.root, "f.json"))
        with self.assertRaises(resurrect.ResurrectError):
            resurrect.read_file(os.path.join(self.root, "f.json"))
        os.symlink(self.put("real.json", data(entry())), os.path.join(self.root, "l.json"))
        with self.assertRaises(resurrect.ResurrectError):          # a link is never followed
            resurrect.read_file(os.path.join(self.root, "l.json"))

    def test_merge_keeps_newer_by_name_and_older_below(self):
        new = data(entry("a", 10), entry("c", 12))
        old = data(entry("a", 5, size=(10, 10)), entry("b", 3), entry("d", 4))
        out = resurrect.merge(new, old)
        names = [s["name"] for s in out["sessions"]]
        self.assertEqual(sorted(names), ["a", "b", "c", "d"])
        a = [s for s in out["sessions"] if s["name"] == "a"][0]
        self.assertEqual(a["size"], [80, 24])                      # the newer one
        orders = dict((s["name"], s["order"]) for s in out["sessions"])
        self.assertLess(orders["b"], orders["a"])
        self.assertLess(orders["b"], orders["d"])
        self.assertLess(orders["d"], orders["a"])

    @unittest.skipUnless(POSIX, "modes")
    def test_atomic_write_is_private_and_leaves_no_temp(self):
        d = os.path.join(self.root, "r")
        os.mkdir(d, 0o700)
        resurrect.write_atomic(d, "x.json", b"{}\n", sync=True)
        resurrect.write_atomic(d, "x.json", b'{"a": 1}\n')
        self.assertEqual(os.listdir(d), ["x.json"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "x.json")).st_mode), 0o600)
        with open(os.path.join(d, "x.json")) as f:
            self.assertEqual(f.read(), '{"a": 1}\n')
        # a stale temporary file of a crashed run does not block the write
        stale = os.path.join(d, ".x.json.%d.tmp" % os.getpid())
        with open(stale, "w") as f:
            f.write("old")
        resurrect.write_atomic(d, "x.json", b"{}\n")
        self.assertEqual(os.listdir(d), ["x.json"])


class FakeServer(object):
    name = "x"

    def __init__(self):
        self.sessions = []


class Snapshot(unittest.TestCase):
    def make(self):
        s = model.Session(1, "work", (100, 30))
        s.used = 7
        s.options["remain-on-exit"] = True
        w = model.Window(1, s, 0, "main")
        panes = [model.Pane(i, 50, 30, ["sh"]) for i in (1, 2, 3)]
        panes[0].restart = ["vim", "a b"]
        panes[0].vt.feed("\x1b]2;editor\x07")
        panes[1].vt.feed("\x1b]7;file://h/srv/app%20x\x07")
        w.tree = layout.Split("h", [layout.Leaf(1), layout.Split("v", [layout.Leaf(2),
                                                                       layout.Leaf(3)])], [2, 1])
        for p in panes:
            w.panes[p.id] = p
            p.window = w
        w.active = 2
        s.windows.append(w)
        s.active = w
        srv = FakeServer()
        srv.sessions.append(s)
        return srv

    def test_snapshot_is_valid_and_complete(self):
        srv = self.make()
        d = resurrect.snapshot(srv, cwd_of=lambda p: layouts.pane_cwd(p) or "/home")
        raw = json.loads(json.dumps(d))
        path = os.path.join(tempfile.mkdtemp(), "s.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "w") as f:
            json.dump(raw, f)
        if POSIX:
            os.chmod(path, 0o600)
            _d, sess = resurrect.read_file(path)
            s = sess[0]
            self.assertEqual((s.name, s.order, s.size, s.remain), ("work", 7, (100, 30), True))
            ws = s.specs[0]
            self.assertEqual(ws.panes[0]["command"], ["vim", "a b"])
            self.assertEqual(ws.panes[0]["title"], "editor")
            self.assertEqual(ws.panes[1]["cwd"], "/srv/app x")          # OSC 7
            self.assertEqual(ws.panes[2]["cwd"], "/home")
            self.assertIsNone(ws.panes[1]["command"])                     # no command is invented
            self.assertEqual(ws.active, 1)
            self.assertAlmostEqual(ws.tree.ratios[0], 2 / 3.0, places=3)

    def test_scrollback_and_screens_are_not_in_it(self):
        srv = self.make()
        for p in srv.sessions[0].panes():
            p.vt.feed("secret output line\r\n" * 500)
        text = json.dumps(resurrect.snapshot(srv, cwd_of=lambda p: None))
        self.assertNotIn("secret output", text)
        self.assertLess(len(text), 4000)


if __name__ == "__main__":
    unittest.main()

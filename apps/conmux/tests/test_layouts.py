"""X7.2: layout presets and layout files, the pure parts (every platform):
the preset trees, the validator and its messages, reading and writing the
files (owner, mode, size), dumping a live window as a layout."""
import json
import os
import shutil
import stat
import tempfile
import unittest

from conmux import layout
from conmux import layouts
from conmux.layout import Leaf, Split

from tests.test_server_layout import check_tiling

POSIX = os.name == "posix"
RECT = (0, 0, 200, 59)


def good(**extra):
    d = {"version": 1, "windows": [{"name": "dev", "layout": {"split": "h", "ratios": [3, 1],
         "children": [{"cwd": "~/p", "command": ["vim", "x"], "focus": True},
                      {"split": "v", "children": [{"command": "make watch"}, {}]}]}}]}
    d.update(extra)
    return d


class Presets(unittest.TestCase):
    def test_every_preset_tiles_for_every_count(self):
        for name in layouts.PRESETS:
            for n in range(1, 13):
                ids = list(range(10, 10 + n))
                t = layouts.preset_tree(name, ids)
                self.assertEqual(sorted(layout.leaves(t)), ids, (name, n))
                rects = check_tiling(self, t, RECT)
                self.assertEqual(len(rects), n)

    def test_even(self):
        t = layouts.preset_tree("even-horizontal", [1, 2, 3])
        self.assertEqual(t, Split("h", [Leaf(1), Leaf(2), Leaf(3)]))
        t = layouts.preset_tree("even-vertical", [1, 2, 3])
        self.assertEqual(t, Split("v", [Leaf(1), Leaf(2), Leaf(3)]))
        r = layout.place(layouts.preset_tree("even-horizontal", [1, 2, 3, 4]), (0, 0, 83, 20))
        self.assertEqual(sorted(x[2] for x in r.values()), [20, 20, 20, 20])

    def test_main(self):
        t = layouts.preset_tree("main-vertical", [1, 2, 3, 4])
        rects = layout.place(t, RECT)
        self.assertEqual(rects[1][:2], (0, 0))
        self.assertEqual(rects[1][3], 59)                       # the main pane is full height
        self.assertAlmostEqual(rects[1][2] / 200.0, layouts.MAIN_RATIO, delta=0.02)
        self.assertEqual(len(set(r[0] for k, r in rects.items() if k != 1)), 1)   # a column
        t = layouts.preset_tree("main-horizontal", [1, 2, 3])
        rects = layout.place(t, RECT)
        self.assertEqual(rects[1][2], 200)                      # full width on top
        self.assertAlmostEqual(rects[1][3] / 59.0, layouts.MAIN_RATIO, delta=0.03)
        self.assertEqual(rects[2][1], rects[3][1])              # the others side by side

    def test_tiled_grid(self):
        t = layouts.preset_tree("tiled", [1, 2, 3, 4])
        self.assertEqual(t, Split("v", [Split("h", [Leaf(1), Leaf(2)]),
                                        Split("h", [Leaf(3), Leaf(4)])]))
        t = layouts.preset_tree("tiled", [1, 2, 3, 4, 5])       # 3 columns, last row of 2
        self.assertEqual(len(t.children), 2)
        self.assertEqual(len(t.children[0].children), 3)
        self.assertEqual(len(t.children[1].children), 2)
        t = layouts.preset_tree("tiled", [1, 2, 3])
        self.assertEqual(layout.leaves(t), [1, 2, 3])
        self.assertEqual(layouts.preset_tree("tiled", [7]), Leaf(7))

    def test_cycle_and_errors(self):
        seen = []
        cur = None
        for _ in range(len(layouts.PRESETS) + 1):
            cur = layouts.next_preset(cur)
            seen.append(cur)
        self.assertEqual(seen[:-1], list(layouts.PRESETS))
        self.assertEqual(seen[-1], layouts.PRESETS[0])
        self.assertEqual(layouts.next_preset("nonsense"), layouts.PRESETS[0])
        with self.assertRaises(layouts.LayoutError):
            layouts.preset_tree("diagonal", [1, 2])
        with self.assertRaises(ValueError):
            layouts.preset_tree("tiled", [])

    def test_relabel(self):
        t = layouts.preset_tree("tiled", [0, 1, 2, 3, 4])
        u = layouts.relabel(t, {i: i + 100 for i in range(5)})
        self.assertEqual(layout.leaves(u), [100, 101, 102, 103, 104])


class Validator(unittest.TestCase):
    def test_the_documented_example_is_valid(self):
        import re
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(os.path.dirname(here), "docs", "layouts.md"), encoding="utf-8") as f:
            text = f.read()
        block = re.search(r"```json\n(.*?)```", text, re.S).group(1)
        specs = layouts.parse(json.loads(block))
        self.assertEqual([len(w.panes) for w in specs], [3, 2])

    def test_a_good_file(self):
        specs = layouts.parse(good())
        self.assertEqual(len(specs), 1)
        ws = specs[0]
        self.assertEqual(ws.name, "dev")
        self.assertEqual(len(ws.panes), 3)
        self.assertEqual(ws.panes[0], {"cwd": "~/p", "command": ["vim", "x"], "title": None,
                                       "focus": True, "kind": "shell", "right": None})
        self.assertEqual(ws.panes[1]["command"], ["make", "watch"])    # a string is split
        self.assertEqual(ws.active, 0)
        self.assertEqual(layout.leaves(ws.tree), [0, 1, 2])
        self.assertAlmostEqual(ws.tree.ratios[0], 0.75)

    def test_panes_and_preset(self):
        d = {"version": 1, "windows": [{"preset": "main-vertical",
                                        "panes": [{}, {"cwd": "/tmp"}, {"focus": True}]}]}
        ws = layouts.parse(d)[0]
        self.assertEqual(ws.tree, layouts.preset_tree("main-vertical", [0, 1, 2]))
        self.assertEqual(ws.active, 2)
        d["windows"][0].pop("preset")
        self.assertEqual(layouts.parse(d)[0].tree.dir, "h")            # the default: even-horizontal

    def test_single_pane_window(self):
        ws = layouts.parse({"version": 1, "windows": [{"layout": {"cwd": "/"}}]})[0]
        self.assertEqual(ws.tree, Leaf(0))

    def bad(self, data, needle):
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.parse(data)
        self.assertIn(needle, str(cm.exception))

    def test_messages_name_the_key(self):
        g = good()
        g["windows"][0]["layout"]["children"][1]["children"][0]["cmd"] = "x"
        self.bad(g, "layout.windows[0].layout.children[1].children[0]: unknown key 'cmd'")
        g = good()
        g["windows"][0]["layout"]["split"] = "x"
        self.bad(g, "windows[0].layout.split")
        g = good()
        g["windows"][0]["layout"]["ratios"] = [1, 0]
        self.bad(g, "ratios[1]")
        g = good()
        g["windows"][0]["layout"]["ratios"] = [1]
        self.bad(g, "one number per child")
        g = good()
        g["windows"][0]["layout"]["children"][0]["command"] = []
        self.bad(g, "children[0].command: is empty")
        g = good()
        g["windows"][0]["layout"]["children"][0]["command"] = [1]
        self.bad(g, "command[0]: must be a string")
        g = good()
        g["windows"][0]["layout"]["children"][0]["cwd"] = "a\0b"
        self.bad(g, "children[0].cwd")
        g = good()
        g["windows"][0]["name"] = ""
        self.bad(g, "windows[0].name")
        g = good()
        g["windows"][0]["layout"]["children"][1]["children"][0]["focus"] = True
        self.bad(g, "more than one pane has focus")

    def test_top_level(self):
        self.bad([], "must be a JSON object")
        self.bad({"windows": []}, '"version": 1')
        self.bad({"version": 1}, "windows")
        self.bad({"version": 1, "windows": []}, "1 to")
        self.bad({"version": 1, "windows": [{}]}, '"layout"')
        self.bad({"version": 1, "windows": [{"layout": {}, "panes": [{}]}]}, "cannot be combined")
        self.bad({"version": 1, "windows": [{"panes": [{}], "preset": "x"}]}, "preset")
        self.bad({"version": 1, "extra": 1, "windows": [{"layout": {}}]}, "unknown key 'extra'")
        self.bad({"version": True, "windows": [{"layout": {}}]}, "version")

    def test_newer_and_older_versions(self):
        self.bad(dict(good(), version=2), "newer conmux")
        self.bad(dict(good(), version=0), "not known")

    def test_limits(self):
        deep = {}
        for _ in range(layouts.MAX_DEPTH + 2):
            deep = {"split": "h", "children": [deep, {}]}
        self.bad({"version": 1, "windows": [{"layout": deep}]}, "deep")
        wide = {"split": "h", "children": [{} for _ in range(layouts.MAX_PANES + 1)]}
        self.bad({"version": 1, "windows": [{"layout": wide}]}, "children")
        self.bad({"version": 1, "windows": [{"panes": [{}] * (layouts.MAX_PANES + 1)}]}, "panes")
        self.bad({"version": 1, "windows": [{"layout": {}}] * (layouts.MAX_WINDOWS + 1)}, "windows")
        self.bad({"version": 1, "windows": [{"index": 1, "layout": {}},
                                            {"index": 1, "layout": {}}]}, "same index")

    def test_strings_are_data_only(self):
        # a command is words, never run through a shell by conmux; control
        # characters in a title or directory are refused
        g = good()
        g["windows"][0]["layout"]["children"][0]["title"] = "a\x1b]0;x\x07"
        self.bad(g, "control character")
        self.assertEqual(layouts.valid_title("a\x1b[31mb\x07"), "a[31mb")

    def test_resolve_cwd(self):
        self.assertIsNone(layouts.resolve_cwd(None, "/x"))
        self.assertEqual(layouts.resolve_cwd("/a/../b", "/x"), "/b")
        self.assertEqual(layouts.resolve_cwd("sub", "/x"), "/x/sub")
        if POSIX:
            self.assertEqual(layouts.resolve_cwd("~", "/x"), os.path.expanduser("~"))


@unittest.skipUnless(POSIX, "file modes")
class Files(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmxl", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.base = os.path.join(self.root, "layouts")

    def put(self, name, text, mode=0o600):
        os.makedirs(self.base, mode=0o700, exist_ok=True)
        path = os.path.join(self.base, name + ".json")
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def test_save_and_load_round_trip(self):
        path = layouts.save_file("dev", good(), self.base)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.base).st_mode), 0o700)
        self.assertEqual([n for n in os.listdir(self.base)], ["dev.json"])   # no temp file left
        data, specs = layouts.load_file("dev", self.base)
        self.assertEqual(data, good())
        self.assertEqual(len(specs[0].panes), 3)
        self.assertEqual(layouts.list_files(self.base), [("dev", None)])

    def test_save_refuses_an_invalid_layout_and_writes_nothing(self):
        with self.assertRaises(layouts.LayoutError):
            layouts.save_file("bad", {"version": 1, "windows": [{}]}, self.base)
        self.assertFalse(os.path.exists(self.base))

    def test_names_are_plain(self):
        for n in ("../x", "a/b", "", ".." + "/" * 3, "x" * 65):
            with self.assertRaises(layouts.LayoutError):
                layouts.load_file(n, self.base)

    def test_missing(self):
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("nope", self.base)
        self.assertIn("does not exist", str(cm.exception))
        self.put("other", json.dumps(good()))
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("nope", self.base)
        self.assertIn("nope", str(cm.exception))

    def test_writable_by_others_is_refused(self):
        for mode in (0o666, 0o662, 0o620):
            self.put("w", json.dumps(good()), mode)
            with self.assertRaises(layouts.LayoutError) as cm:
                layouts.load_file("w", self.base)
            self.assertIn("writable by others", str(cm.exception))
        self.put("w", json.dumps(good()), 0o644)                 # readable is fine
        layouts.load_file("w", self.base)

    def test_directory_writable_by_others_is_refused(self):
        self.put("d", json.dumps(good()))
        os.chmod(self.base, 0o777)
        try:
            with self.assertRaises(layouts.LayoutError) as cm:
                layouts.load_file("d", self.base)
            self.assertIn("directory", str(cm.exception))
        finally:
            os.chmod(self.base, 0o700)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "needs root to chown")
    def test_foreign_owner_is_refused(self):
        path = self.put("o", json.dumps(good()))
        os.chown(path, 12345, 12345)
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("o", self.base)
        self.assertIn("not owned by you", str(cm.exception))

    def test_not_regular_not_json_too_large(self):
        os.makedirs(self.base, mode=0o700)
        os.mkfifo(os.path.join(self.base, "fifo.json"), 0o600)
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("fifo", self.base)
        self.assertIn("not a regular file", str(cm.exception))
        self.put("junk", "{not json")
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("junk", self.base)
        self.assertIn("not valid JSON", str(cm.exception))
        self.put("big", " " * (layouts.MAX_FILE + 1))
        with self.assertRaises(layouts.LayoutError) as cm:
            layouts.load_file("big", self.base)
        self.assertIn("larger", str(cm.exception))
        self.put("bytes", "\xff\xfe", 0o600)
        self.put("nil", "null")
        with self.assertRaises(layouts.LayoutError):
            layouts.load_file("nil", self.base)

    def test_symlinked_file_of_ours_is_fine(self):
        real = self.put("real", json.dumps(good()))
        os.symlink(real, os.path.join(self.base, "link.json"))
        layouts.load_file("link", self.base)

    def test_list_marks_bad_files(self):
        self.put("a", json.dumps(good()))
        self.put("b", json.dumps({"version": 1, "windows": [{}]}))
        self.put("c", "[]", 0o666)
        out = dict(layouts.list_files(self.base))
        self.assertIsNone(out["a"])
        self.assertIn("layout", out["b"])
        self.assertIn("writable by others", out["c"])


class FakeVt(object):
    def __init__(self, title="", cwd=""):
        self.title = title
        self.cwd = cwd


class FakePane(object):
    def __init__(self, pid, title="", cwd="", restart=None):
        self.id = pid
        self.vt = FakeVt(title, cwd)
        self.restart = restart
        self.pid = 0
        self.dead = False


class FakeWindow(object):
    def __init__(self, tree, panes, active, name="w", index=0):
        self.tree = tree
        self.panes = dict((p.id, p) for p in panes)
        self.active = active
        self.name = name
        self.index = index


class Dump(unittest.TestCase):
    def test_window_round_trips_through_the_validator(self):
        panes = [FakePane(1, "vim", "file://host/home/u/my%20dir", ["vim", "a b"]),
                 FakePane(2, "", "", None), FakePane(3, "t\x1bx", "", None)]
        tree = Split("h", [Leaf(1), Split("v", [Leaf(2), Leaf(3)], [1, 3])], [2, 1])
        w = FakeWindow(tree, panes, 2, "main", 4)
        d = layouts.window_to_spec(w, lambda p: None if p.id != 1 else layouts.pane_cwd(p),
                                   include_index=True, active=True)
        data = {"version": 1, "windows": [d]}
        data = json.loads(json.dumps(data))
        ws = layouts.parse(data)[0]
        self.assertEqual((ws.name, ws.index, ws.is_active, ws.active), ("main", 4, True, 1))
        self.assertEqual(ws.panes[0]["cwd"], "/home/u/my dir")
        self.assertEqual(ws.panes[0]["command"], ["vim", "a b"])
        self.assertIsNone(ws.panes[1]["command"])           # a shell: no command is invented
        self.assertEqual(ws.panes[2]["title"], "tx")
        self.assertAlmostEqual(ws.tree.ratios[0], 2 / 3.0, places=3)
        self.assertAlmostEqual(ws.tree.children[1].ratios[1], 0.75, places=3)

    def test_pane_cwd_sources(self):
        p = FakePane(1, cwd="file:///a/b%20c")
        self.assertEqual(layouts.pane_cwd(p), "/a/b c")
        p = FakePane(1, cwd="http://evil/x")                # not a file URL: ignored
        self.assertIsNone(layouts.pane_cwd(p))
        p = FakePane(1, cwd="file://h/" + "x" * 5000)
        self.assertIsNone(layouts.pane_cwd(p))
        if os.path.isdir("/proc/self"):
            p = FakePane(1)
            p.pid = os.getpid()
            self.assertEqual(layouts.pane_cwd(p), os.getcwd())
            p.dead = True
            self.assertIsNone(layouts.pane_cwd(p))


if __name__ == "__main__":
    unittest.main()

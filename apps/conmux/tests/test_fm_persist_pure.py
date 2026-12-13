"""F6.1 / F6.2 without a server: the snapshot format (bounded, private,
atomic), every way a snapshot can be refused (damaged, foreign, too new),
the merge after a crash, and the pieces of F6.2 that need no process (the
``persistent`` default, the summary text)."""
import json
import os
import shutil
import stat
import tempfile
import unittest

from tests import support

from conmux import fm_model as M
from conmux import fm_persist as P
from conmux import jobs_restore as R

POSIX = os.name == "posix"


class _W(object):
    def __init__(self, index, panes, tree):
        self.index = index
        self.panes = panes
        self.tree = tree


class _S(object):
    def __init__(self, name, sid, windows):
        self.name = name
        self.id = sid
        self.windows = windows


class _FmPane(object):
    kind = "fm"

    def __init__(self, pid, model):
        self.id = pid
        self.fm = model
        self.pid = 0
        self.rev = 0


def session(models, name="work"):
    """A session of one window: a PTY pane (id 1) and fm panes 2, 3 ..."""
    from conmux import layout
    panes = {1: type("Pty", (), {"kind": "pty", "id": 1})()}
    kids = [layout.Leaf(1)]
    for i, m in enumerate(models):
        panes[2 + i] = _FmPane(2 + i, m)
        kids.append(layout.Leaf(2 + i))
    tree = layout.Split("h", kids, [1.0 / len(kids)] * len(kids)) if len(kids) > 1 else kids[0]
    return _S(name, 7, [_W(3, panes, tree)])


def rich_model(root="/srv/data"):
    m = M.new_model(root, "/tmp")
    M.apply_patch(m, {"active": 1, "quick": True, "show": [True, False],
                      "viewer": {"path": root + "/log.txt", "offset": 123456, "wrap": False,
                                 "hex": True, "encoding": "latin-1", "search": "re:err.r"},
                      "editor": {"path": root + "/notes.txt"},
                      "sides": {"0": {"sort": "size", "desc": True, "view": "brief",
                                      "cursor": "b.bin", "sel": {"a.txt": 3, "b\udcffx": None},
                                      "hide_dot": True},
                                "1": {"cursor": "x", "sel_all": True, "sel": {"skip": 1}}}})
    return m


class Format(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="conmux-f6-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def write(self, data, name="work.json", mode=0o600):
        path = os.path.join(self.d, name)
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        with open(path, "wb") as f:
            f.write(raw)
        os.chmod(path, mode)
        return path

    def test_round_trip_field_by_field_and_no_shell(self):
        m = rich_model()
        m["shell"] = True
        raw = P.encode_session("srv", session([m]), "abc123")
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(raw, raw.decode("ascii").encode("ascii"))     # ASCII only
        path = self.write(raw)
        data = P.read_snapshot(path, "srv")
        self.assertEqual(data["session"], "work")
        self.assertEqual(data["session_id"], 7)
        self.assertEqual(data["lineage"], "abc123")
        [e] = data["panes"]
        self.assertEqual((e["id"], e["window"], e["leaf"]), (2, 3, 1))
        want = M.copy_model(m)
        want["shell"] = False
        self.assertEqual(e["model"], want)
        self.assertEqual(e["notes"], [])
        # a session without fm panes has no snapshot
        self.assertIsNone(P.encode_session("srv", session([]), "x"))

    def test_huge_selection_is_not_stored_and_noted(self):
        m = M.new_model("/d")
        m["sides"][1]["sel"] = dict(("f%07d" % i, i) for i in range(P.MAX_SEL_NAMES + 1))
        m["sides"][0]["sel"] = {"keep": 1}
        raw = P.encode_session("srv", session([m]), "l")
        self.assertLess(len(raw), 10000)
        data = P.check_snapshot(json.loads(raw.decode()), "srv")
        e = data["panes"][0]
        self.assertEqual(e["model"]["sides"][1]["sel"], {})
        self.assertEqual(e["model"]["sides"][0]["sel"], {"keep": 1})
        self.assertIn("right panel's selection of %d names" % (P.MAX_SEL_NAMES + 1),
                      e["notes"][0])

    def test_file_cap_drops_every_selection(self):
        long = "n" * 3000
        models = []
        for k in range(4):
            m = M.new_model("/d%d" % k)
            m["sides"][0]["sel"] = dict(("%s%06d" % (long, i), None) for i in range(1000))
            models.append(m)
        old = P.MAX_FILE
        P.MAX_FILE = 4 << 20
        try:
            raw = P.encode_session("srv", session(models), "l")
        finally:
            P.MAX_FILE = old
        self.assertLess(len(raw), 4 << 20)
        data = P.check_snapshot(json.loads(raw.decode()))
        for e in data["panes"]:
            self.assertEqual(e["model"]["sides"][0]["sel"], {})
            self.assertTrue(any("would pass" in n for n in e["notes"]))

    def good(self):
        return json.loads(P.encode_session("srv", session([rich_model()]), "l").decode())

    def test_refused_damaged_foreign_too_new(self):
        cases = {}
        cases["not json"] = b"{\"version\": 1, "
        cases["not an object"] = [1, 2]
        d = self.good()
        d["version"] = 2
        cases["newer file"] = d
        d = self.good()
        d["version"] = 0
        cases["unknown version"] = d
        d = self.good()
        d["server"] = "other"
        cases["another server"] = d
        d = self.good()
        d["panes"][0]["model"]["v"] = M.VERSION + 1
        cases["newer model"] = d
        d = self.good()
        d["panes"][0]["model"]["sides"][0]["path"] = "relative/dir"
        cases["relative path"] = d
        d = self.good()
        d["panes"][0]["model"]["viewer"]["path"] = "x"
        cases["relative viewer"] = d
        d = self.good()
        d["panes"][0]["model"]["sides"][0]["sort"] = "colour"
        cases["model refused"] = d
        d = self.good()
        d["panes"][0]["model"]["sides"] = []
        cases["no sides"] = d
        d = self.good()
        d["panes"].append(dict(d["panes"][0]))
        cases["a pane twice"] = d
        d = self.good()
        d["panes"][0]["id"] = "2"
        cases["id not int"] = d
        d = self.good()
        d["session"] = "../etc"
        cases["bad session name"] = d
        for what, data in sorted(cases.items()):
            with self.subTest(what=what):
                path = self.write(data)
                with self.assertRaises(P.SnapshotError) as cm:
                    P.read_snapshot(path, "srv")
                self.assertTrue(str(cm.exception))
        with self.assertRaises(FileNotFoundError):
            P.read_snapshot(os.path.join(self.d, "none.json"), "srv")

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_refused_unless_a_regular_file_of_ours_alone(self):
        path = self.write(self.good(), mode=0o622)
        with self.assertRaisesRegex(P.SnapshotError, "writable by others"):
            P.read_snapshot(path, "srv")
        os.chmod(path, 0o600)
        self.assertEqual(P.read_snapshot(path, "srv")["session"], "work")
        link = os.path.join(self.d, "link.json")
        os.symlink(path, link)
        with self.assertRaises(P.SnapshotError):
            P.read_snapshot(link, "srv")                # O_NOFOLLOW
        fifo = os.path.join(self.d, "fifo.json")
        os.mkfifo(fifo, 0o600)
        with self.assertRaisesRegex(P.SnapshotError, "regular"):
            P.read_snapshot(fifo, "srv")                # no hang on a FIFO
        big = self.write(b" " * (P.MAX_FILE + 1), "big.json")
        with self.assertRaisesRegex(P.SnapshotError, "larger"):
            P.read_snapshot(big, "srv")

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_atomic_write_is_private_and_leaves_no_temp(self):
        P.write_atomic(self.d, "a.json", b"one")
        P.write_atomic(self.d, "a.json", b"two")
        self.assertEqual(sorted(os.listdir(self.d)), ["a.json"])
        st = os.stat(os.path.join(self.d, "a.json"))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        with open(os.path.join(self.d, "a.json"), "rb") as f:
            self.assertEqual(f.read(), b"two")

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_fm_dir_is_0700_at_both_levels(self):
        d = P.fm_dir(self.d, "srv")
        self.assertEqual(d, os.path.join(self.d, "fm", "srv"))
        for p in (os.path.join(self.d, "fm"), d):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o700)

    def test_merge_after_a_crash(self):
        snap = rich_model("/a")
        pd = {"dirs": ["/a", "/b"], "editor": "/a/other.txt"}
        m = P.merge_crash(snap, pd)
        self.assertEqual(m["sides"][0], snap["sides"][0])          # same directory: all kept
        self.assertEqual(m["sides"][1]["path"], "/b")              # moved since the snapshot
        self.assertEqual((m["sides"][1]["cursor"], m["sides"][1]["sel"],
                          m["sides"][1]["sel_all"]), (None, {}, False))
        self.assertEqual(m["sides"][1]["sort"], snap["sides"][1]["sort"])
        self.assertEqual(m["editor"], {"path": "/a/other.txt"})
        self.assertEqual(m["viewer"], snap["viewer"])
        self.assertEqual(P.merge_crash(snap, {"dirs": ["/a", "/tmp"], "editor": None})["editor"],
                         None)
        # no snapshot: the directories and the editor of the host's model
        m = P.merge_crash(None, pd)
        self.assertEqual([s["path"] for s in m["sides"]], ["/a", "/b"])
        self.assertEqual(m["editor"], {"path": "/a/other.txt"})
        self.assertEqual(M.check_model(m), m)


class JobsPieces(unittest.TestCase):
    def test_fill_spec(self):
        jr = R.JobsRestore.__new__(R.JobsRestore)
        jr.default = True
        s = jr.fill_spec({"op": "copy", "sources": ["/a"], "target": "/b"})
        self.assertIs(s["options"]["persistent"], True)
        jr.default = False
        s = jr.fill_spec({"op": "copy", "options": {"limit": 5}})
        self.assertEqual(s["options"], {"limit": 5, "persistent": False})
        s = jr.fill_spec({"op": "copy", "options": {"persistent": True}})
        self.assertIs(s["options"]["persistent"], True)
        with self.assertRaises(ValueError):
            jr.fill_spec({"op": "copy", "options": {"persistent": "yes"}})

    def test_summary_text(self):
        self.assertIsNone(R.summary_text({}))
        noted = {"1": {"name": "copy a", "done": True, "resumed": True},
                 "2": {"name": "copy b", "waiting": True},
                 "3": {"name": "move c", "failed": True},
                 "4": {"name": "copy d", "done": True},
                 "5": {"name": "copy e", "done": True}}
        t = R.summary_text(noted)
        self.assertIn("3 finished (copy a, copy d, ...)", t)
        self.assertIn("1 failed (move c)", t)
        self.assertIn("1 resumed after a restart (copy a)", t)
        self.assertIn("1 waits for a yes (copy b)", t)
        self.assertEqual(R.job_name({"op": "copy", "sources": ["/x/big.bin", "/x/y"]}),
                         "copy big.bin (+1)")

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_default_from_the_config_file(self):
        d = tempfile.mkdtemp(prefix="conmux-f6c-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "jobs.json")
        self.assertEqual(R.load_default(path), (True, None))
        for raw, want, err in ((b'{"persistent": false}', False, False),
                               (b'{"persistent": true}', True, False),
                               (b'{"persistent": 1}', True, True),
                               (b'{"other": 1}', True, True),
                               (b"nope", True, True)):
            with open(path, "wb") as f:
                f.write(raw)
            os.chmod(path, 0o600)
            got, e = R.load_default(path)
            self.assertEqual((got, e is not None), (want, err), raw)
        with open(path, "wb") as f:
            f.write(b'{"persistent": false}')
        os.chmod(path, 0o666)
        got, e = R.load_default(path)
        self.assertEqual(got, True)
        self.assertIn("not yours alone", e)

    def test_has_unfinished(self):
        d = tempfile.mkdtemp(prefix="conmux-f6j-")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertFalse(R.has_unfinished(d))
        os.mkdir(os.path.join(d, "jobs"))
        open(os.path.join(d, "jobs", "x.done"), "w").close()
        self.assertFalse(R.has_unfinished(d))
        open(os.path.join(d, "jobs", "x.journal"), "w").close()
        self.assertTrue(R.has_unfinished(d))


if __name__ == "__main__":
    unittest.main()

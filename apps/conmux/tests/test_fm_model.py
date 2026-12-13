"""F3: the file-manager model (``conmux.fm_model``): patches, diffs, the
names shown, the shell quoting of an injected ``cd`` (run through real
shells on Linux), OSC 7 and the command-line tracker."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from conmux import fm_model as M

LINUX = sys.platform.startswith("linux")
#: names that must survive every path: space, quotes, $, backquote,
#: newline, a control byte, a byte that is not UTF-8, a leading dash
HOSTILE = [b"plain", b"sp ace", b"it's", b'dq"x', b"$(touch PWNED)", b"`touch PWNED`",
           b"new\nline", b"tab\tc", b"esc\x1b[31mred", b"bad\xff\xfebytes", b"-dash",
           b"trail\n", b"back\\slash", b"pct%d%s", b"star*q?", b"caf\xc3\xa9", b";rm -rf x;"]


class Patches(unittest.TestCase):
    def test_new_model_is_plain_json(self):
        m = M.new_model("/home/u", "/tmp")
        self.assertEqual(json.loads(json.dumps(m)), m)
        self.assertEqual(m["sides"][1]["path"], "/tmp")
        self.assertEqual(M.check_model(m), m)

    def test_diff_then_apply_gives_the_new_model(self):
        a = M.new_model("/a")
        b = M.copy_model(a)
        b["active"] = 1
        b["panels"] = False
        b["show"] = [True, False]
        b["sides"][0].update(path="/a/b", cursor="x", sort="size", desc=True, view="brief",
                             hide_dot=True)
        b["sides"][1]["sel"] = {"f%d" % i: i for i in range(5)}
        p = M.diff(a, b)
        self.assertEqual(json.loads(json.dumps(p)), p)
        c = M.copy_model(a)
        M.apply_patch(c, p)
        self.assertEqual(c, b)
        self.assertEqual(M.diff(b, c), {})

    def test_selection_deltas_and_all_except(self):
        a = M.new_model("/a")
        a["sides"][0]["sel"] = {"n%d" % i: None for i in range(100)}
        b = M.copy_model(a)
        del b["sides"][0]["sel"]["n3"]
        b["sides"][0]["sel"]["new"] = 7
        p = M.diff(a, b)
        self.assertEqual(p, {"sides": {"0": {"sel_add": {"new": 7}, "sel_del": ["n3"]}}})
        M.apply_patch(a, p)
        self.assertEqual(a, b)
        c = M.copy_model(b)
        c["sides"][0]["sel_all"] = True
        c["sides"][0]["sel"] = {"keep-out": None}
        p = M.diff(b, c)
        self.assertEqual(p["sides"]["0"], {"sel_all": True, "sel": {"keep-out": None}})

    def test_malformed_patches_change_nothing(self):
        m = M.new_model("/a")
        before = M.copy_model(m)
        for bad in ({"active": 2}, {"active": True}, {"panels": 1}, {"show": [True]},
                    {"sides": {"2": {}}}, {"sides": {"0": {"path": "rel"}}},
                    {"sides": {"0": {"path": "/a\0b"}}}, {"sides": {"0": {"sort": "colour"}}},
                    {"sides": {"0": {"view": "huge"}}}, {"sides": {"0": {"cursor": "a/b"}}},
                    {"sides": {"0": {"sel": {"x": -1}}}}, {"sides": {"0": {"sel_del": "x"}}},
                    {"sides": {"0": {"bogus": 1}}}, {"unknown": 1}, {"shell": True}, []):
            with self.subTest(bad=bad):
                with self.assertRaises(M.PatchError):
                    M.apply_patch(m, bad)
                self.assertEqual(m, before)
        M.apply_patch(m, {"shell": True}, server=True)
        self.assertTrue(m["shell"])

    def test_viewer_and_quick_view_fields(self):
        """F4.1: the viewer state and the quick view travel in the model."""
        m = M.new_model("/a")
        self.assertIsNone(m["viewer"])
        self.assertFalse(m["quick"])
        st = M.new_viewer("/a/log\udcff")
        st.update(offset=12345, wrap=False, encoding="cp437", search="re:err(or)?")
        M.apply_patch(m, {"viewer": st, "quick": True})
        self.assertEqual(m["viewer"], st)
        self.assertEqual(M.diff(M.new_model("/a"), m), {"viewer": st, "quick": True})
        back = M.check_model(json.loads(json.dumps(m, ensure_ascii=True)))
        self.assertEqual(back["viewer"], st)
        self.assertEqual(M.patch_fields({"viewer": None, "quick": False}),
                         {"viewer": True, "quick": True})
        before = M.copy_model(m)
        for bad in ({"viewer": {"path": "rel"}}, {"viewer": {"path": "/a", "offset": -1}},
                    {"viewer": {"path": "/a", "offset": True}},
                    {"viewer": {"path": "/a", "encoding": "ebcdic"}},
                    {"viewer": {"path": "/a", "wrap": 1}},
                    {"viewer": {"path": "/a", "search": "x\0"}},
                    {"viewer": {"path": "/a", "search": "x" * 5000}},
                    {"viewer": {"path": "/a", "bogus": 1}}, {"viewer": []}, {"quick": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(M.PatchError):
                    M.apply_patch(m, bad)
                self.assertEqual(m, before)
        M.apply_patch(m, {"viewer": None})
        self.assertIsNone(m["viewer"])

    def test_patch_fields(self):
        f = M.patch_fields({"active": 1, "sides": {"1": {"cursor": "a", "sel_add": {"x": 1},
                                                         "sel_del": ["y"]}}})
        self.assertEqual(f, {"active": True, "1.cursor": True, "1.sel": {"x", "y"}})
        self.assertEqual(M.patch_fields({"sides": {"0": {"sel": {}, "sel_all": False}}}),
                         {"0.sel": True})

    def test_surrogate_names_survive_json(self):
        name = M.b2s(b"bad\xff")
        m = M.new_model("/" + name)
        M.apply_patch(m, {"sides": {"0": {"cursor": name, "sel": {name: 3}}}})
        back = json.loads(json.dumps(m, ensure_ascii=True))
        self.assertEqual(M.s2b(back["sides"][0]["cursor"]), b"bad\xff")
        self.assertEqual(M.s2b(back["sides"][0]["path"]), b"/bad\xff")

    def test_paths(self):
        self.assertEqual(M.parent_of(b"/a/b"), b"/a")
        self.assertEqual(M.parent_of(b"/a"), b"/")
        self.assertEqual(M.parent_of(b"/"), b"/")
        self.assertEqual(M.parent_of("/a/b/"), "/a")
        self.assertEqual(M.join(b"/", b"x"), b"/x")
        self.assertEqual(M.join(b"/a/", b"x"), b"/a/x")


class Shown(unittest.TestCase):
    def test_display_name_escapes_controls_and_bad_bytes(self):
        self.assertEqual(M.display_name("plain é 漢"), "plain é 漢")
        self.assertEqual(M.display_name(M.b2s(b"a\xffb")), "a\\xffb")
        self.assertEqual(M.display_name("esc\x1b[2Jx"), "esc\\x1b[2Jx")
        self.assertEqual(M.display_name("nl\nx\x7f\x9b"), "nl\\x0ax\\x7f\\x9b")
        self.assertEqual(M.display_name("rtl‮evil"), "rtl\\u202eevil")
        for raw in HOSTILE:
            shown = M.display_name(M.b2s(raw))
            self.assertTrue(all(ch.isprintable() for ch in shown), shown)


class Quoting(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(M.shell_word(b"/usr/lib"), b"/usr/lib")
        self.assertEqual(M.shell_word(b"/a b"), b"'/a b'")
        self.assertEqual(M.shell_word(b"it's"), b"\"$(printf 'it\\047s')\"")
        self.assertEqual(M.cd_command(b"/x y"), b" cd -- '/x y'\r")
        self.assertIsNone(M.shell_word(b"it's", "fish"))
        self.assertEqual(M.shell_word(b"a b", "fish"), b"'a b'")
        self.assertEqual(M.shell_kind("/usr/bin/fish"), "fish")
        self.assertEqual(M.shell_kind(b"-bash"), "posix")

    def test_every_word_is_printable_ascii(self):
        for raw in HOSTILE:
            w = M.shell_word(b"/tmp/" + raw)
            self.assertTrue(all(0x20 <= c < 0x7f for c in w), w)
            cmd = M.cd_command(b"/tmp/" + raw)
            self.assertEqual(cmd.count(b"\r"), 1)
            self.assertTrue(cmd.endswith(b"\r"))

    @unittest.skipUnless(LINUX, "runs real shells")
    def test_real_shells_reach_every_directory(self):
        root = tempfile.mkdtemp(prefix="conmux-fmq-", dir="/tmp")
        self.addCleanup(shutil.rmtree, root, True)
        rootb = os.fsencode(root)
        shells = [s for s in ("/bin/sh", "/bin/bash", "/bin/dash", "/bin/zsh", "/bin/ksh")
                  if os.path.exists(s)]
        self.assertTrue(shells)
        for raw in HOSTILE:
            d = rootb + b"/" + raw
            os.mkdir(d)
            for sh in shells:
                with self.subTest(shell=sh, name=raw):
                    script = M.cd_command(d)[:-1] + b" && pwd -P | od -An -tx1"
                    r = subprocess.run([sh, "-c", script], cwd=root, capture_output=True,
                                       timeout=20)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    got = bytes(int(x, 16) for x in r.stdout.split())
                    self.assertEqual(got, d + b"\n")
                    w = M.shell_word(raw)
                    r = subprocess.run([sh, "-c", b"printf %s " + w + b" | od -An -tx1"],
                                       capture_output=True, timeout=20)
                    self.assertEqual(bytes(int(x, 16) for x in r.stdout.split()),
                                     raw.rstrip(b"\n") if w.startswith(b'"$(') else raw)
        self.assertFalse(os.path.exists(os.path.join(root, "PWNED")))


class Osc7AndLine(unittest.TestCase):
    def test_osc7(self):
        self.assertEqual(M.parse_osc7("file://host/home/u"), b"/home/u")
        self.assertEqual(M.parse_osc7("file:///a%20b/%FF"), b"/a b/\xff")
        self.assertIsNone(M.parse_osc7("http://x/y"))
        self.assertIsNone(M.parse_osc7("file://host"))
        self.assertIsNone(M.parse_osc7("file:///a%00b"))

    def test_line_tracker(self):
        t = M.LineTracker()
        self.assertTrue(t.empty)
        t.feed(b"ls")
        self.assertFalse(t.empty)
        t.feed(b"\x7f\x7f")
        self.assertTrue(t.empty)
        t.feed(b"echo x\r")
        self.assertTrue(t.empty)
        t.feed(b"ab\x1b[D")                 # a cursor key with text: unknown
        t.feed(b"\x7f\x7f")
        self.assertFalse(t.empty)
        t.feed(b"\x15")                     # Ctrl+U
        self.assertTrue(t.empty)
        t.feed(b"\x1b[A")                   # history up on an empty line: still empty
        self.assertTrue(t.empty)
        t.feed(b"x\x17")                    # Ctrl+W: unknown
        self.assertFalse(t.empty)
        t.feed(b"\x03")
        self.assertTrue(t.empty)
        t.feed(b"\x1b[200~paste\x1b[201~")
        self.assertFalse(t.empty)


if __name__ == "__main__":
    unittest.main()

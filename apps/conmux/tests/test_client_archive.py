"""F5.1 in the client, against the in-process fake server (runs on Windows
too): Enter on an archive opens it as a folder (FS_ARC listing, windows of
rows), folders inside it, ``..`` back to the archive's folder and out of it
with the cursor on the archive; a file named like an archive that is not
one opens in the viewer; F3 / Enter / Ctrl+Q / F4 on a member read it by
FS_ARC ranges (F4 read-only with a note); nested archives; the side's
``arc`` and the viewer's ``arc`` in the model, sent once and applied from
other clients; a read-only client browses archives."""
import unittest

from tests.fake_server import compose
from tests.test_client_fm import ROOT, ctl_of, fm_client, settle

from conmux import client_archive as CA  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402

ARC = ROOT + b"/pack.zip"
NESTED = b"in/inner.tar"
DATA = b"".join(b"member line %05d\n" % i for i in range(5000))
T = 1700000000 * 10 ** 9


class FakeArcs(object):
    """Answers FS_ARC from ``tree``: chain -> {inner: [names]} (a name
    ending in "/" is a folder) and member data."""

    def __init__(self, fake):
        self.fake = fake
        self.opens = []             # (chain, inner)
        self.reads = []             # (chain, member, offset, length)
        self.tree = {
            (ARC,): {b"": ["docs/", "in/", "readme.txt"], b"docs": ["a.txt", "b.txt"],
                     b"in": ["inner.tar"]},
            (ARC, NESTED): {b"": ["x.txt"]},
        }
        self.data = {((ARC,), b"readme.txt"): DATA, ((ARC,), b"docs/a.txt"): b"AAA\n",
                     ((ARC, NESTED), b"x.txt"): b"nested x\n"}
        orig = fake.answer

        def answer(name, d):
            if name == "FS_ARC":
                self.answer(d)
            else:
                orig(name, d)
        fake.answer = answer

    def answer(self, d):
        fs = self.fake.fs
        req, op, p = d
        if op == P.AR_OPEN:
            sort, flags, mask, chain, inner = p
            self.opens.append((chain, inner))
            dirs = self.tree.get(chain)
            if dirs is None:
                fs.send(P.FS_RESULT, P.encode_fs_result(req, False, {
                    "error": "not-archive", "message": "not an archive"}))
                return
            names = dirs.get(inner)
            if names is None:
                fs.send(P.FS_RESULT, P.encode_fs_result(req, False, {
                    "error": "not-found", "message": "no folder"}))
                return
            fk = self.fake
            lid = fk.next_lid
            fk.next_lid += 1
            order = sorted([n for n in names if n.endswith("/")]) + \
                sorted([n for n in names if not n.endswith("/")])
            fk.listings[lid] = [b"<arc>", order, 1]
            fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                "listing": lid, "version": 1, "total": len(order), "nraw": len(order),
                "statted": len(order), "state": P.LS_DONE, "format": "zip", "truncated": False}))
        elif op == P.AR_READ:
            off, length, chain, member = p
            self.reads.append((chain, member, off, length))
            data = self.data.get((chain, member))
            if data is None:
                fs.send(P.FS_RESULT, P.encode_fs_result(req, False, {"error": "not-found",
                                                                     "message": "no member"}))
                return
            fs.send(P.FS_DATA, P.encode_fs_data(req, len(data), T, off,
                                                data[off:off + min(length, P.FS_READ_MAX)]))
        else:
            fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {"format": "zip"}))


def arc_client(test, readonly=False):
    dirs = {ROOT: ["sub/", "pack.zip", "fake.zip", "notes.txt"], ROOT + b"/sub": [], b"/": ["data/"]}
    app, fake = fm_client(test, readonly=readonly, dirs=dirs)
    arcs = FakeArcs(fake)
    fake.files[ROOT + b"/fake.zip"] = b"not a zip\n"
    return app, fake, arcs


def goto(app, fake, name):
    lst = ctl_of(app).panels.active
    lst.set_cursor_name(name)
    settle(app, fake)
    assert lst.current_name() == name, (lst.current_name(), name)


class Browse(unittest.TestCase):
    def test_enter_folders_parent_and_out(self):
        app, fake, arcs = arc_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.left
        goto(app, fake, "pack.zip")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(arcs.opens[-1], ((ARC,), b""))
        st = ctl.state(lst)
        self.assertEqual(st.arc, CA.ArcLoc((ARC,), b""))
        self.assertIsNone(st.path)
        self.assertEqual([lst.source.row(i)[0] for i in range(4)],
                         ["..", "docs", "in", "readme.txt"])
        self.assertIn("pack.zip:/", lst.title)
        side = fake.model["sides"][0]
        self.assertEqual(side["arc"], {"chain": [M.b2s(ARC)], "inner": ""})
        self.assertEqual(side["path"], M.b2s(ROOT))
        goto(app, fake, "docs")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(arcs.opens[-1], ((ARC,), b"docs"))
        self.assertEqual(fake.model["sides"][0]["arc"]["inner"], "docs")
        app._dispatch("CTRL_PGUP")
        settle(app, fake)
        self.assertEqual(st.arc.inner, b"")
        self.assertEqual(lst.current_name(), "docs")
        goto(app, fake, "..")
        app._dispatch("ENTER")                   # ".." at the top: out of the archive
        settle(app, fake)
        self.assertIsNone(st.arc)
        self.assertEqual(st.path, ROOT)
        self.assertEqual(lst.current_name(), "pack.zip")
        self.assertIsNone(fake.model["sides"][0]["arc"])

    def test_a_file_named_like_an_archive_that_is_not_one_opens_in_the_viewer(self):
        app, fake, arcs = arc_client(self)
        ctl = ctl_of(app)
        goto(app, fake, "fake.zip")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertIsNone(ctl.state(ctl.panels.left).arc)
        self.assertIsNotNone(ctl.viewer)
        self.assertEqual(ctl.viewer.path, ROOT + b"/fake.zip")
        self.assertIsNone(ctl.viewer.arc)

    def test_ctrl_pgdn_opens_any_file_as_an_archive(self):
        app, fake, arcs = arc_client(self)
        goto(app, fake, "notes.txt")
        app._dispatch("CTRL_PGDN")
        settle(app, fake)
        self.assertEqual(arcs.opens[-1], ((ROOT + b"/notes.txt",), b""))
        self.assertIsNone(ctl_of(app).viewer)             # not an archive: a note, no viewer

    def test_view_quick_view_and_read_only_f4_on_members(self):
        app, fake, arcs = arc_client(self)
        ctl = ctl_of(app)
        goto(app, fake, "pack.zip")
        app._dispatch("ENTER")
        settle(app, fake)
        goto(app, fake, "readme.txt")
        app._dispatch("F3")
        settle(app, fake)
        v = ctl.viewer
        self.assertIsNotNone(v)
        self.assertEqual(v.arc, ((ARC,), b"readme.txt"))
        self.assertTrue(arcs.reads)
        self.assertTrue(all(r[0] == (ARC,) and r[1] == b"readme.txt" for r in arcs.reads))
        self.assertLess(sum(r[3] for r in arcs.reads), len(DATA) + 1)
        self.assertEqual(fake.model["viewer"]["arc"], {"chain": [M.b2s(ARC)], "member": "readme.txt"})
        app._dispatch("F3")                     # close
        settle(app, fake)
        self.assertIsNone(ctl.viewer)
        toasts = []
        app.toast = lambda text, role="info", secs=3: toasts.append(text)
        app._dispatch("F4")
        settle(app, fake)
        self.assertIsNotNone(ctl.viewer)        # read-only: the viewer, not the editor
        self.assertIsNone(ctl.editor)
        self.assertTrue(any("read-only" in t for t in toasts))
        app._dispatch("F3")
        settle(app, fake)
        n = len(arcs.reads)
        app._dispatch("CTRL_Q")
        settle(app, fake)
        compose(app)
        settle(app, fake)
        self.assertGreater(len(arcs.reads), n)
        self.assertEqual(arcs.reads[-1][1], b"readme.txt")

    def test_nested_archive(self):
        app, fake, arcs = arc_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.left
        goto(app, fake, "pack.zip")
        app._dispatch("ENTER")
        settle(app, fake)
        goto(app, fake, "in")
        app._dispatch("ENTER")
        settle(app, fake)
        goto(app, fake, "inner.tar")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(arcs.opens[-1], ((ARC, NESTED), b""))
        self.assertEqual(lst.source.row(1)[0], "x.txt")
        goto(app, fake, "x.txt")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(ctl.viewer.arc, ((ARC, NESTED), b"x.txt"))
        app._dispatch("F3")
        settle(app, fake)
        app._dispatch("CTRL_PGUP")              # back to the folder holding the nested archive
        settle(app, fake)
        self.assertEqual(ctl.state(lst).arc, CA.ArcLoc((ARC,), b"in"))
        self.assertEqual(lst.current_name(), "inner.tar")

    def test_model_from_another_client_opens_the_archive(self):
        app, fake, arcs = arc_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.left
        fake.rev += 1
        fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, fake.rev, P.FMS_PATCH, 7, {
            "sides": {"0": {"arc": {"chain": [M.b2s(ARC)], "inner": "docs"}, "cursor": "b.txt"}},
            "viewer": {"path": M.b2s(ARC), "arc": {"chain": [M.b2s(ARC)], "member": "docs/a.txt"},
                       "offset": 0, "wrap": True, "hex": False, "follow": False,
                       "encoding": "utf-8", "search": ""}}))
        app.on_readable()
        settle(app, fake)
        self.assertEqual(ctl.state(lst).arc, CA.ArcLoc((ARC,), b"docs"))
        self.assertEqual(lst.cursor_name, "b.txt")      # resolved when the panel is drawn
        self.assertEqual(ctl.viewer.arc, ((ARC,), b"docs/a.txt"))
        self.assertEqual(fake.sets, [])

    def test_read_only_client_browses_archives(self):
        app, fake, arcs = arc_client(self, readonly=True)
        ctl = ctl_of(app)
        goto(app, fake, "pack.zip")
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(ctl.state(ctl.panels.left).arc, CA.ArcLoc((ARC,), b""))
        goto(app, fake, "readme.txt")
        app._dispatch("F3")
        settle(app, fake)
        self.assertIsNotNone(ctl.viewer)
        self.assertEqual(fake.sets, [])


def job_reqs(fake):
    return [d for n, d in fake.other if n == "JOB_REQ"]


def jobs_client(test, readonly=False):
    app, fake, arcs = arc_client(test, readonly=readonly)
    app.conn.caps |= P.CAP_JOBS
    return app, fake, arcs


class Jobs(unittest.TestCase):
    """F5.2 in the client: the archive commands send JOB_REQ starts."""

    def enter_archive(self, app, fake):
        goto(app, fake, "pack.zip")
        app._dispatch("ENTER")
        settle(app, fake)

    def starts(self, fake):
        return [body for req, op, body in job_reqs(fake) if op == P.JR_START]

    def test_f5_inside_an_archive_extracts_to_the_other_panel(self):
        app, fake, arcs = jobs_client(self)
        self.enter_archive(app, fake)
        goto(app, fake, "docs")
        app._dispatch("INSERT")
        app._dispatch("F5")
        fake.serve(app)
        st = self.starts(fake)
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]["op"], "extract")
        self.assertEqual(st[0]["sources"], [M.b2s(ARC)])
        self.assertEqual(st[0]["target"], M.b2s(ROOT))       # the right panel shows ROOT
        self.assertEqual(st[0]["options"]["members"], ["docs"])
        self.assertEqual(st[0]["options"]["base"], "")
        self.assertTrue(any(op == P.JR_WATCH for _r, op, _b in job_reqs(fake)))

    def test_shift_f2_extract_here_and_shift_f1_pack(self):
        app, fake, arcs = jobs_client(self)
        goto(app, fake, "pack.zip")
        app.transport.feed(["ENTER"])               # the menu's first item: extract here
        app._dispatch("SHIFT_F2")
        fake.serve(app)
        st = self.starts(fake)
        self.assertEqual((st[-1]["op"], st[-1]["target"], st[-1]["sources"]),
                         ("extract", M.b2s(ROOT), [M.b2s(ARC)]))
        goto(app, fake, "notes.txt")
        app.transport.feed(["BACKSPACE"] * len("notes.txt.zip") + list("notes.tar.xz") + ["ENTER"])
        app._dispatch("SHIFT_F1")
        fake.serve(app)
        st = self.starts(fake)
        self.assertEqual((st[-1]["op"], st[-1]["target"]), ("pack", M.b2s(ROOT + b"/notes.tar.xz")))
        self.assertEqual(st[-1]["sources"], [M.b2s(ROOT + b"/notes.txt")])

    def test_f8_inside_a_zip_deletes_members_after_a_yes(self):
        app, fake, arcs = jobs_client(self)
        self.enter_archive(app, fake)
        goto(app, fake, "readme.txt")
        app.confirm = lambda title, text, yes=None, no=None: True
        app._dispatch("F8")
        fake.serve(app)
        st = self.starts(fake)
        self.assertEqual((st[-1]["op"], st[-1]["sources"], st[-1]["options"]["members"]),
                         ("zip-delete", [M.b2s(ARC)], ["readme.txt"]))

    def test_f5_into_a_panel_showing_a_zip_adds_to_it(self):
        app, fake, arcs = jobs_client(self)
        ctl = ctl_of(app)
        self.enter_archive(app, fake)               # left: inside the zip
        app._dispatch("TAB")                        # right: ROOT
        settle(app, fake)
        goto(app, fake, "notes.txt")
        app._dispatch("F5")
        fake.serve(app)
        st = self.starts(fake)
        self.assertEqual((st[-1]["op"], st[-1]["target"], st[-1]["sources"]),
                         ("zip-add", M.b2s(ARC), [M.b2s(ROOT + b"/notes.txt")]))
        del ctl

    def test_jobs_go_through_the_shared_jobs_link_and_its_limit_question(self):
        from conmux import client_jobs as CJ
        app, fake, arcs = jobs_client(self)
        self.enter_archive(app, fake)
        goto(app, fake, "readme.txt")
        app._dispatch("SHIFT_F5")                   # Shift+F5 inside an archive: extract too
        fake.serve(app)
        req = [r for r, op, b in job_reqs(fake) if op == P.JR_START][-1]
        fake.fs.send(P.JOB_RESULT, P.encode_job_result(req, True, {"job": "j1"}))
        app.on_readable()
        self.assertIn("j1", app.fm.jobs.own)       # one link, one req counter
        q = {"job": "j1", "question": 1, "type": "limit", "path": "/data/pack.zip/readme.txt",
             "choices": ["extract", "skip", "cancel"],
             "info": {"reason": "ratio", "size": 1 << 30, "limit": 200, "ratio": 1030.0}}
        text = "\n".join(CJ.question_lines({"job": "j1", "op": "extract"}, q))
        self.assertIn("1030", text)
        self.assertIn("decompresses", text)
        self.assertEqual(CJ._OP_LABEL["extract"], "Extract")
        toasts = []
        app.toast = lambda text, role="info", secs=3: toasts.append(text)
        app._dispatch("SHIFT_F6")                   # members are not moved
        self.assertTrue(any("cannot be moved" in t for t in toasts))

    def test_real_file_commands_are_refused_inside_an_archive(self):
        app, fake, arcs = jobs_client(self)
        self.enter_archive(app, fake)
        goto(app, fake, "docs")
        fake.fs.take()
        del fake.other[:]
        toasts = []
        app.toast = lambda text, role="info", secs=3: toasts.append(text)
        keys = ("ALT_F7", "SHIFT_F3", "ALT_F3", "CTRL_F9", "CTRL_F10", "CTRL_F8", "CTRL_A",
                "ALT_F6", "F7", "F2", "CTRL_L", "ALT_F9", "CTRL_ENTER", "CTRL_F")
        for k in keys:
            app._dispatch(k)
        fake.serve(app)
        self.assertEqual(len(toasts), len(keys), toasts)
        self.assertTrue(all("archive" in t for t in toasts), toasts)
        self.assertEqual(job_reqs(fake), [])
        self.assertFalse([n for n, d in fake.other if n in ("FS_WRITE", "INPUT", "FM")
                          and not (n == "FM" and d[2] == P.FM_SET)])
        # compare also when only the other panel is in an archive
        app._dispatch("TAB")
        settle(app, fake)
        del toasts[:]
        app._dispatch("ALT_F9")
        self.assertTrue(toasts and "archive" in toasts[0])

    def test_read_only_client_starts_no_job(self):
        app, fake, arcs = jobs_client(self, readonly=True)
        self.enter_archive(app, fake)
        goto(app, fake, "readme.txt")
        app._dispatch("F5")
        app._dispatch("ALT_F9")
        app._dispatch("SHIFT_F1")
        fake.serve(app)
        self.assertEqual(job_reqs(fake), [])


class Model(unittest.TestCase):
    def test_arc_fields_are_checked(self):
        m = M.new_model("/a")
        M.apply_patch(m, {"sides": {"0": {"arc": {"chain": ["/a/x.zip", "in.tar"], "inner": "d"}}}})
        self.assertEqual(m["sides"][0]["arc"]["inner"], "d")
        for bad in ({"chain": [], "inner": ""}, {"chain": ["rel.zip"], "inner": ""},
                    {"chain": ["/a", "b", "c", "d"], "inner": ""}, {"chain": ["/a"]},
                    {"chain": ["/a"], "inner": "x\0"}, "x"):
            with self.assertRaises(M.PatchError):
                M.check_patch({"sides": {"0": {"arc": bad}}})
        with self.assertRaises(M.PatchError):
            M.check_patch({"viewer": {"path": "/a", "arc": {"chain": ["/a"], "member": ""}}})
        self.assertEqual(M.diff(M.new_model("/a"), m)["sides"]["0"]["arc"]["chain"],
                         ["/a/x.zip", "in.tar"])


if __name__ == "__main__":
    unittest.main()

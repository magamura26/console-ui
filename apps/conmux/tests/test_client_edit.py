"""F4.2 in the client, against the in-process fake server (runs on Windows
too): F4 opens the editor over the panels; the changes of one loop pass go
out as one EDIT_OPS whose records rebuild the client's text, cursor and
undo on a replica; a cursor move alone is sent; the session's log is
replayed on open and not sent back; a read-only open (another writer, or a
read-only client) sends nothing; F2 saves through the server and rebuilds
the buffer on the saved file; closing a modified file asks; the editor's
keys come from its own registry table (unique, in its F9 menu and the
palette); a foreign ``editor`` patch opens it here; malformed ``editor``
values are refused by the model."""
import unittest

from tests.fake_server import compose, row_text  # noqa: F401
from tests.test_client_fm import ROOT, FakeFs, ctl_of, fm_client, settle

from console_ui.bytesource import BytesSource  # noqa: E402
from console_ui.editbuf import EditBuffer  # noqa: E402

from conmux import client_edit as CE  # noqa: E402
from conmux import edit_journal as J  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402

DOC = b"".join(b"line %03d of the document\n" % i for i in range(100))
PATH = ROOT + b"/doc.txt"


class FakeEditFs(FakeFs):
    """FakeFs plus a toy editor service: one session per path."""

    def __init__(self, *a, **kw):
        FakeFs.__init__(self, *a, **kw)
        self.ops = []               # (eid, gen, records)
        self.edits = []             # (op, eid, body) of EDIT requests other than reads
        self.reads = []
        self.writable = True
        self.log = b""
        self.gen = 1

    def answer(self, name, d):
        fs = self.fs
        if name == "EDIT":
            req, op, eid, p = d
            if op == P.ED_OPEN:
                self.edits.append((op, eid, p))
                path = M.s2b(p["path"])
                data = self.files[path]
                w = self.writable and not p.get("view")
                fs.send(P.EDIT_RESULT, P.encode_edit_result(req, True, {
                    "eid": 7, "gen": self.gen, "path": p["path"], "size": len(data),
                    "mtime_ns": 5, "writable": w,
                    "holder": None if w else "client 9 (pid 1), pane 3",
                    "log_bytes": len(self.log), "modified": bool(self.log)}))
                if self.log:
                    fs.send(P.EDIT_DATA, P.encode_edit_data(7, self.gen, P.EDD_LOG_END, 0, self.log))
            elif op == P.ED_READ:
                gen, off, n = p
                self.reads.append((gen, off, n))
                data = self.files[PATH]
                fs.send(P.EDIT_DATA, P.encode_edit_data(eid, gen, P.EDD_ORIG, off,
                                                        data[off:off + n]))
            elif op == P.ED_SAVE:
                self.edits.append((op, eid, p))
                self.gen += 1
                fs.send(P.EDIT_RESULT, P.encode_edit_result(req, True, {
                    "gen": self.gen, "rebased": True, "size": len(self.files[PATH]),
                    "mtime_ns": 6, "path": M.b2s(PATH), "written": len(self.files[PATH])}))
            else:
                self.edits.append((op, eid, p))
                fs.send(P.EDIT_RESULT, P.encode_edit_result(req, True, {}))
        elif name == "EDIT_OPS":
            eid, gen, recs = d
            self.ops.append((eid, gen, bytes(recs)))
        else:
            FakeFs.answer(self, name, d)


def edit_client(test, readonly=False, writable=True, log=b""):
    import tests.test_client_fm as T
    saved = T.FakeFs
    T.FakeFs = FakeEditFs
    try:
        app, fake = fm_client(test, readonly=readonly,
                              dirs={ROOT: ["sub/", "doc.txt"], ROOT + b"/sub": [],
                                    b"/": ["data/"]})
    finally:
        T.FakeFs = saved
    fake.files[PATH] = DOC
    fake.writable = writable
    fake.log = log
    app._dispatch("END")                     # doc.txt
    settle(app, fake)
    app._dispatch("F4")
    settle(app, fake, 6)
    return app, fake


def replica_of(fake):
    """A buffer built the server's way from what the client sent."""
    buf = EditBuffer(BytesSource(DOC))
    if fake.log:
        buf.apply_records(fake.log)
    for _eid, _gen, recs in fake.ops:
        for s, b, e in J.split_records(recs):
            J.check_record(buf, recs[b:e])
            buf.apply_records(recs[s:e])
    return buf


class Editor(unittest.TestCase):
    def test_f4_opens_and_one_pass_sends_one_batch(self):
        app, fake = edit_client(self)
        ctl = ctl_of(app)
        ed = ctl.editor
        self.assertIsNotNone(ed)
        self.assertEqual(ed.state, "ready")
        self.assertTrue(ed.writable)
        self.assertEqual(fake.model["editor"], {"path": M.b2s(PATH)})
        self.assertLessEqual(len(fake.reads), 2)        # the first block (and read-ahead)
        for k in "abc":
            app._dispatch(k)
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(len(fake.ops), 1)               # one pass: one EDIT_OPS
        rep = replica_of(fake)
        b = ed.buf
        self.assertEqual(rep.read(0, rep.size), b.read(0, b.size))
        self.assertEqual((rep.cursor, rep.undo_depth), (b.cursor, b.undo_depth))
        # a cursor move alone is sent too
        app._dispatch("DOWN")
        settle(app, fake)
        self.assertEqual(len(fake.ops), 2)
        self.assertEqual(replica_of(fake).cursor, ed.buf.cursor)
        app._dispatch("CTRL_Z")
        settle(app, fake)
        rep = replica_of(fake)
        self.assertEqual((rep.read(0, rep.size), rep.redo_depth),
                         (ed.buf.read(0, ed.buf.size), 1))

    def test_log_replayed_on_open_and_not_sent_back(self):
        src = EditBuffer(BytesSource(DOC))
        src.insert(0, b"FROM THE SERVER ")
        src.set_cursor(5)
        app, fake = edit_client(self, log=src.log.take())
        ed = ctl_of(app).editor
        self.assertEqual(ed.buf.read(0, 16), b"FROM THE SERVER ")
        self.assertEqual((ed.buf.cursor, ed.buf.undo_depth), (5, 1))
        settle(app, fake)
        self.assertEqual(fake.ops, [])
        app._dispatch("CTRL_Z")
        settle(app, fake)
        self.assertEqual(ed.buf.read(0, 4), b"line")
        self.assertEqual(replica_of(fake).read(0, 4), b"line")

    def test_read_only_sends_nothing(self):
        for readonly, writable in ((False, False), (True, True)):
            app, fake = edit_client(self, readonly=readonly, writable=writable)
            ed = ctl_of(app).editor
            self.assertFalse(ed.writable)
            self.assertTrue(ed.view.read_only)
            if readonly:
                self.assertTrue(fake.edits[0][2]["view"])
            else:
                self.assertIn("client 9", ed.view.message)
            for k in "xyz":
                app._dispatch(k)
            app._dispatch("DOWN")
            settle(app, fake)
            self.assertEqual(fake.ops, [])
            self.assertEqual(ed.buf.read(0, 4), b"line")

    def test_save_rebuilds_on_the_saved_file(self):
        app, fake = edit_client(self)
        ed = ctl_of(app).editor
        app._dispatch("X")
        settle(app, fake)
        fake.files[PATH] = b"X" + DOC                   # what the server wrote
        app._dispatch("F2")
        settle(app, fake, 6)
        self.assertEqual(fake.edits[-1][0], P.ED_SAVE)
        self.assertEqual(len(fake.ops), 1)               # the change went before the save
        self.assertEqual((ed.gen, ed.buf.modified, ed.buf.cursor), (2, False, 1))
        self.assertEqual(ed.buf.read(0, 5), b"Xline")
        self.assertEqual(ed.buf.undo_depth, 0)
        self.assertIn("saved", ed.view.message)

    def test_close_asks_when_modified(self):
        app, fake = edit_client(self)
        ctl = ctl_of(app)
        app._dispatch("Q")
        settle(app, fake)
        app.transport.feed(["DOWN", "ENTER"])            # "Don't save"
        app._dispatch("F10")
        settle(app, fake)
        self.assertIsNone(ctl.editor)
        self.assertEqual(fake.edits[-1][0], P.ED_CLOSE)
        self.assertTrue(fake.edits[-1][2]["discard"])
        self.assertIsNone(fake.model["editor"])

    def test_registry_and_menus(self):
        app, fake = edit_client(self)
        reg = app.fm.edit_registry
        calls = []
        for c in reg:
            c.handler = (lambda a, _id=c.id: calls.append(_id))
            c.enabled = (lambda a: True)
        seen = {}
        for c in reg:
            key = reg.binding(c.id)[1]
            self.assertTrue(key, c.id)
            self.assertNotIn(key, seen)
            seen[key] = c.id
            self.assertEqual(c.menu, "Editor")
            app._dispatch(key)
            self.assertEqual(calls[-1:], [c.id], c.id)
        bar = app.fm.menubar()
        self.assertEqual([m for m, _ in bar], ["&Editor"])
        self.assertEqual(len(app.fm.palette_entries()), len(reg))
        self.assertTrue(any("Editor" in line for line in app.fm.help_lines()))
        panel = {c.id for c in app.fm.registry}
        self.assertTrue({"fm-edit", "fm-recover", "fm-discard", "fm-view",
                         "fm-quick-view"} <= panel)
        self.assertIn("fm-viewer-edit", {c.id for c in app.fm.view_registry})

    def test_foreign_editor_patch_opens_it_here(self):
        import tests.test_client_fm as T
        saved = T.FakeFs
        T.FakeFs = FakeEditFs
        try:
            app, fake = fm_client(self, dirs={ROOT: ["doc.txt"], b"/": ["data/"]})
        finally:
            T.FakeFs = saved
        fake.files[PATH] = DOC
        fake.rev += 1
        fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, fake.rev, P.FMS_PATCH, 7,
                                                   {"editor": {"path": M.b2s(PATH)}}))
        app.on_readable()
        settle(app, fake, 6)
        ed = ctl_of(app).editor
        self.assertIsNotNone(ed)
        self.assertEqual(ed.state, "ready")
        self.assertEqual(fake.sets, [])

    def test_ops_are_split_at_record_boundaries(self):
        sent = []

        class Link(CE.EditLink):
            def _ops1(self, eid, gen, chunk):
                sent.append(chunk)
                return True
        link = Link(None)
        buf = EditBuffer(BytesSource(b""))
        for i in range(40):
            buf.insert(buf.size, b"x" * 1000)
        data = buf.log.take()
        saved = P.EDIT_OPS_MAX
        P.EDIT_OPS_MAX = 5000
        try:
            self.assertTrue(link.ops(7, 1, data))
        finally:
            P.EDIT_OPS_MAX = saved
        self.assertEqual(b"".join(sent), data)
        self.assertTrue(all(len(c) <= 5000 for c in sent))
        for c in sent:
            J.split_records(c)                          # each piece is whole records


class Model(unittest.TestCase):
    def test_editor_field(self):
        m = M.new_model("/a")
        self.assertIsNone(m["editor"])
        M.apply_patch(m, {"editor": {"path": "/a/b\udcff"}})
        self.assertEqual(m["editor"], {"path": "/a/b\udcff"})
        self.assertEqual(M.check_model(m)["editor"], {"path": "/a/b\udcff"})
        self.assertEqual(M.patch_fields({"editor": None}), {"editor": True})
        before = M.copy_model(m)
        for bad in ({"editor": {"path": "rel"}}, {"editor": {"path": "/a", "x": 1}},
                    {"editor": "/a"}, {"editor": {}}):
            with self.assertRaises(M.PatchError):
                M.apply_patch(m, bad)
            self.assertEqual(m, before)


if __name__ == "__main__":
    unittest.main()

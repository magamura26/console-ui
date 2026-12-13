"""F4.1 in the client, against the in-process fake server (runs on Windows
too): F3 / Enter open the viewer over the panels, only the blocks a frame
shows are asked for, the viewer's keys come from its own registry table
(every one reaches its command, F9 and the palette list them), its state
travels in the pane's model (and a foreign patch opens it here at the same
place), the remote source follows a growing file and a rewritten one, and
the quick view follows the cursor without opening every file it passes."""
import unittest

from tests.fake_server import compose, row_text  # noqa: F401
from tests.test_client_fm import ROOT, ctl_of, fm_client, settle

from conmux import client_fm as F  # noqa: E402
from conmux import client_view as CV  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402

BIG = 10 * 1024 * 1024


def screen_text(app):
    scr = compose(app)
    return "\n".join(row_text(scr, y) for y in range(scr.rows))


def lines(n, start=0):
    return "".join("line %06d of the file\n" % i for i in range(start, start + n)).encode()


def open_on(test, name, data, key="F3"):
    """A client whose cursor is on ``name`` (a file of ROOT holding
    ``data``) after ``key`` was pressed."""
    dirs = {ROOT: ["sub/", name, "zz.txt"], ROOT + b"/sub": [], b"/": ["data/"]}
    app, fake = fm_client(test, dirs=dirs)
    fake.files[ROOT + b"/" + name.encode()] = data
    fake.files[ROOT + b"/zz.txt"] = b"zz file\n"
    app._dispatch("DOWN")
    app._dispatch("DOWN")                   # "..", "sub", name
    settle(app, fake)
    if key:
        app._dispatch(key)
        settle(app, fake)
    return app, fake


class Viewer(unittest.TestCase):
    def test_f3_opens_shows_and_closes(self):
        app, fake = open_on(self, "a.log", lines(50))
        ctl = ctl_of(app)
        self.assertIsNotNone(ctl.viewer)
        text = screen_text(app)
        self.assertIn("line 000000 of the file", text)
        self.assertEqual(fake.model["viewer"]["path"], M.b2s(ROOT + b"/a.log"))
        for key in ("F3", "F10", "ESCAPE"):
            app._dispatch(key)
            settle(app, fake)
            self.assertIsNone(ctl.viewer, key)
            self.assertIsNone(fake.model["viewer"])
            app._dispatch("F3")
            settle(app, fake)
            self.assertIsNotNone(ctl.viewer)

    def test_only_the_blocks_shown_are_read(self):
        app, fake = open_on(self, "big.log", lines(BIG // 24))
        self.assertLessEqual(len(fake.reads), 2, fake.reads)
        self.assertLessEqual(fake.read_bytes, 2 * CV.BLOCK)
        app._dispatch("END")
        settle(app, fake)
        self.assertIn("line %06d" % (BIG // 24 - 1), screen_text(app))
        self.assertLessEqual(fake.read_bytes, 5 * CV.BLOCK)

    def test_keys_and_model(self):
        app, fake = open_on(self, "a.log", lines(2000))
        ctl = ctl_of(app)
        v = ctl.viewer.view
        app._dispatch("F2")
        app._dispatch("F4")
        settle(app, fake)
        self.assertEqual((v.wrap, v.hex), (False, True))
        self.assertEqual((fake.model["viewer"]["wrap"], fake.model["viewer"]["hex"]), (False, True))
        app._dispatch("F4")
        app._dispatch("F8")
        app._dispatch("PGDN")
        app._dispatch("PGDN")
        settle(app, fake)
        self.assertEqual(fake.model["viewer"]["encoding"], "latin-1")
        self.assertGreater(fake.model["viewer"]["offset"], 0)
        self.assertEqual(fake.model["viewer"]["offset"], v.top)
        # search: the text is remembered in the model
        app.transport.feed(list("line 001500") + ["ENTER"])
        app._dispatch("F7")
        settle(app, fake)
        for _ in range(20):
            app.run_timers() if hasattr(app, "run_timers") else None
            settle(app, fake, 1)
        self.assertEqual(fake.model["viewer"]["search"], "line 001500")

    def test_every_viewer_key_reaches_its_command_and_menus_list_them(self):
        app, fake = open_on(self, "a.log", lines(10))
        reg = app.fm.view_registry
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
            self.assertEqual(c.menu, "Viewer")
            app._dispatch(key)
            self.assertEqual(calls[-1:], [c.id], c.id)
        bar = app.fm.menubar()
        self.assertEqual([m for m, _ in bar], ["&Viewer"])
        self.assertEqual([it["command"] for it in bar[0][1]], [c.id for c in reg])
        self.assertEqual(len(app.fm.palette_entries()), len(reg))
        self.assertTrue(any("Viewer" in line for line in app.fm.help_lines()))
        # every viewer command id is also in fm_commands() (one table)
        ids = set(c.id for c in F.fm_commands())
        self.assertTrue(set(c.id for c in reg) <= ids)

    def test_foreign_patch_opens_here_at_the_same_place(self):
        dirs = {ROOT: ["a.log"], b"/": ["data/"]}
        app, fake = fm_client(self, dirs=dirs)
        data = lines(5000)
        fake.files[ROOT + b"/a.log"] = data
        off = data.index(b"line 003000")
        st = M.new_viewer(M.b2s(ROOT + b"/a.log"))
        st.update(offset=off, wrap=False)
        fake.rev += 1
        fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, fake.rev, P.FMS_PATCH, 7, {"viewer": st}))
        app.on_readable()
        settle(app, fake)
        ctl = ctl_of(app)
        self.assertIsNotNone(ctl.viewer)
        self.assertEqual(ctl.viewer.view.top, off)
        self.assertFalse(ctl.viewer.view.wrap)
        self.assertIn("line 003000", screen_text(app))
        self.assertEqual(fake.sets, [])              # nothing echoed back

    def test_growing_and_rewritten_file(self):
        app, fake = open_on(self, "a.log", lines(10))
        ctl = ctl_of(app)
        src = ctl.viewer.src
        v = ctl.viewer.view
        app._dispatch("f")                           # follow
        settle(app, fake)
        self.assertTrue(v.follow)
        path = ROOT + b"/a.log"
        fake.files[path] = lines(500)
        src.watch_event(P.W_MODIFY, b"")             # what FS_EVENT brings
        settle(app, fake)
        self.assertEqual(src.size, len(lines(500)))
        self.assertIn("line 000499", screen_text(app))
        # same size, new bytes (a rewrite): the cache is dropped
        fake.files[path] = lines(500).replace(b"line", b"LINE")
        src.mtime_ns -= 1
        src.watch_event(P.W_MODIFY, b"")
        settle(app, fake)
        self.assertIn("LINE 000499", screen_text(app))

    def test_quick_view_follows_the_cursor(self):
        names = ["f%02d.txt" % i for i in range(12)]
        dirs = {ROOT: ["sub/"] + names, ROOT + b"/sub": [], b"/": ["data/"]}
        app, fake = fm_client(self, dirs=dirs)
        for n in names:
            fake.files[ROOT + b"/" + n.encode()] = ("content of %s\n" % n).encode() * 3
        ctl = ctl_of(app)
        app._dispatch("CTRL_Q")
        settle(app, fake)
        self.assertTrue(fake.model["quick"])
        self.assertIsNotNone(ctl.quick)
        app._dispatch("DOWN")
        app._dispatch("DOWN")                       # f00.txt
        settle(app, fake)
        self.assertIn("content of f00.txt", screen_text(app))
        opened = ctl.quick.opened
        before = len(fake.reads)
        for _ in range(6):
            app._dispatch("DOWN")                   # one burst: f06.txt
        settle(app, fake)
        self.assertIn("content of f06.txt", screen_text(app))
        self.assertEqual(ctl.quick.opened, opened + 1)
        self.assertEqual({p for p, _o, _n in fake.reads[before:]}, {ROOT + b"/f06.txt"})
        app._dispatch("CTRL_Q")
        settle(app, fake)
        self.assertFalse(fake.model["quick"])
        self.assertIsNone(ctl.quick)


class Source(unittest.TestCase):
    def test_answers_after_close_are_dropped(self):
        class Link(object):
            def __init__(self):
                self.sent = []
                self.watches = {}

            def send(self, mtype, build, cb=None):
                self.sent.append((mtype, build(len(self.sent) + 1), cb))
                return True

            def result(self, cb):
                return lambda mtype, d: cb(*d)
        link = Link()
        src = CV.RemoteFile(link, b"/x", 100)
        src.start()
        self.assertEqual(src.read(0, 10), None)
        _t, _p, cb = link.sent[0]
        src.close()
        cb(P.FS_DATA, (1, 100, 5, 0, b"y" * 100))
        self.assertEqual(src.cached(), [])
        self.assertEqual(src.read(0, 10), None)

    def test_read_ahead_one_block(self):
        class Link(object):
            def __init__(self):
                self.sent = []
                self.watches = {}

            def send(self, mtype, build, cb=None):
                self.sent.append((mtype, P.decode(mtype, build(1)), cb))
                return True
        link = Link()
        src = CV.RemoteFile(link, b"/x", 10 * CV.BLOCK, watch=False)
        src.read(CV.BLOCK - 10, 5)                  # second half of block 0
        offs = [d[1] for t, d, _cb in link.sent]
        self.assertEqual(offs, [0, CV.BLOCK])


if __name__ == "__main__":
    unittest.main()

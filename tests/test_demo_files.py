"""
The file commander page: the preview widget picked for each kind of file,
an unreadable file, a large file read in a worker and capped, the keys for
going up, refreshing and switching panes, the PropertyGrid of preview
properties, and that nothing is written.

The page is pointed at demo/assets/files/ (a fixture folder of this test)
or at a temporary folder, never at the live repository, so files other
work adds do not change the results. Headless; every worker is joined.
"""
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_data import HexView, PropertyGrid  # noqa: E402
from console_ui.widgets_ext import MarkdownView, TextView  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402
from demo.usecases import files as fp  # noqa: E402

FIXTURE = os.path.join(REPO, "demo", "assets", "files")
SIZE = (100, 30)


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _snapshot(folder):
    out = {}
    for base, _dirs, names in os.walk(folder):
        for n in names:
            p = os.path.join(base, n)
            st = os.stat(p)
            out[p] = (st.st_size, st.st_mtime_ns)
    return out


class _Base(unittest.TestCase):
    root = FIXTURE
    first = "notes.md"

    def setUp(self):
        i18n.reset()
        self._patches = [mock.patch.object(fp.FilesPage, "root", self.root),
                         mock.patch.object(fp.FilesPage, "first", self.first)]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        i18n.reset()

    def build(self, cols=SIZE[0], rows=SIZE[1]):
        app = demo.build(cols, rows, static=True, page="files")
        _frame(app)
        return app, app.pm.current

    def pick(self, page, name):
        page.select(os.path.join(self.root, *name.split("/")))
        return page.preview


# --------------------------------------------------------------------------- #
class PreviewTests(_Base):
    def test_first_frame(self):
        app, page = self.build()
        frame = _frame(app)
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "notes.md"))
        self.assertIsInstance(page.preview, MarkdownView)
        for text in ("Fixture notes", "nested/", "picture.png", "blob.bin",
                     i18n.t("demo.files.root")):
            self.assertIsNotNone(frame.find(text), text)
        # static: no modified time, so the frame is the same on every machine
        self.assertEqual(page.info_r.pairs[1][1], "—")
        self.assertIs(app.focused(), page.tree)
        self.assertEqual(_frame(app).dump(colors=True), frame.dump(colors=True))

    def test_each_kind_gets_its_preview(self):
        app, page = self.build()
        for name, cls in (("picture.png", Image), ("notes.md", MarkdownView),
                          ("plain.txt", TextView), ("blob.bin", HexView)):
            with self.subTest(file=name):
                widget = self.pick(page, name)
                self.assertIs(type(widget), cls)
                self.assertIs(page.preview, widget)
                self.assertIn(widget, page.right.children())
                _frame(app)
        pic = self.pick(page, "picture.png")
        self.assertEqual(pic.error, "")
        self.assertEqual((pic.bitmap.w, pic.bitmap.h), (48, 32))
        self.assertIn("48 × 32", page.info_r.pairs[0][1])
        text = self.pick(page, "plain.txt")
        self.assertEqual(len(text.lines), 12)
        self.assertEqual(page.info_r.pairs[0][1], i18n.t("demo.files.kind.text", n=12))
        hexv = self.pick(page, "blob.bin")
        self.assertEqual(hexv.data[:4], b"\x00\x01\x02\x03")

    def test_sniff_reads_bytes_before_names(self):
        self.assertEqual(fp.sniff(b"\x89PNG\r\n\x1a\nrest", "x.txt")[0], "picture")
        self.assertEqual(fp.sniff(b"GIF89a....", "x")[1], "GIF")
        self.assertEqual(fp.sniff(b"\xff\xd8\xff\xe0", "photo")[1], "JPEG")
        self.assertEqual(fp.sniff(b"BM....", "pic.bmp")[0], "picture")
        self.assertEqual(fp.sniff(b"BM is also how text starts", "a.txt")[0], "text")
        self.assertEqual(fp.sniff(b"# Title\n", "notes.md")[0], "markdown")
        self.assertEqual(fp.sniff(b"plain\x00binary", "a.md")[0], "binary")
        self.assertEqual(fp.sniff(b"\xc3\xa9t\xc3", "cut.txt")[0], "text")   # cut character
        self.assertEqual(fp.sniff(b"", "empty")[0], "empty")

    def test_a_folder_lists_its_entries(self):
        app, page = self.build()
        view = self.pick(page, "nested")
        self.assertIsInstance(view, TextView)
        self.assertIn("deeper.txt", "\n".join(view.lines))
        self.assertIn(i18n.t("demo.files.kind.folder", dirs=0, files=1), page.info_r.pairs[0][1])

    def test_an_unreadable_file_shows_a_message(self):
        app, page = self.build()
        ghost = fp.FileNode(os.path.join(FIXTURE, "not-there.txt"), "not-there.txt", False)
        page.show(ghost)
        self.assertIsInstance(page.preview, fp.Message)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.files.unreadable")))
        self.assertEqual(page.info_r.pairs[0][1], i18n.t("demo.files.kind.error"))


class LargeFileTests(_Base):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        with open(os.path.join(self.root, "big.log"), "w", encoding="utf-8") as fh:
            for i in range(12000):
                fh.write("%06d the quick brown fox jumps over the lazy dog\n" % i)
        with open(os.path.join(self.root, "small.txt"), "w", encoding="utf-8") as fh:
            fh.write("small\n")
        self.first = "small.txt"
        super().setUp()

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_large_file_is_read_in_a_worker_and_capped(self):
        app, page = self.build()
        size = os.path.getsize(os.path.join(self.root, "big.log"))
        self.assertGreater(size, fp.CAP)
        page.select(os.path.join(self.root, "big.log"))
        worker = page.worker
        self.assertIsNotNone(worker)
        self.assertIsInstance(page.preview, fp.Message)       # reading...
        worker.thread.join(10)
        Harness(app, size=SIZE).run([[]], max_ticks=1)        # deliver the result
        self.assertIsNone(page.worker)
        self.assertIsInstance(page.preview, TextView)
        shown = sum(len(line) + 1 for line in page.preview.lines)
        self.assertLessEqual(shown, fp.CAP + 1)
        self.assertLess(len(page.preview.lines), 12000)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.files.capped", shown=fp.human(fp.CAP),
                                               size=fp.human(size))))
        self.assertFalse(worker.thread.is_alive())

    def test_moving_on_cancels_the_read(self):
        app, page = self.build()
        page.select(os.path.join(self.root, "big.log"))
        worker = page.worker
        page.select(os.path.join(self.root, "small.txt"))
        self.assertTrue(worker.cancelled)
        worker.thread.join(10)
        Harness(app, size=SIZE).run([[]], max_ticks=1)
        self.assertEqual(page.preview.lines, ["small"])         # the late result is dropped


class KeyTests(_Base):
    def test_backspace_goes_up_to_the_folder(self):
        app, page = self.build()
        self.pick(page, "nested/deeper.txt")
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "nested", "deeper.txt"))
        app._dispatch("BACKSPACE")
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "nested"))
        node = page.tree.rows()[page.tree.sel][0]
        self.assertFalse(page.tree.is_expanded(node))

    def test_f5_reads_again_and_keeps_the_place(self):
        app, page = self.build()
        self.pick(page, "nested/deeper.txt")
        app._dispatch("F5")
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "nested", "deeper.txt"))
        self.assertEqual(page.tree.rows()[page.tree.sel][0].name, "deeper.txt")

    def test_f6_and_tab_switch_panes(self):
        app, page = self.build()
        self.pick(page, "plain.txt")
        self.assertIs(app.focused(), page.tree)
        app._dispatch("F6")
        self.assertIs(app.focused(), page.preview)
        app._dispatch("F6")
        self.assertIs(app.focused(), page.tree)
        app._dispatch("TAB")
        self.assertIs(app.focused(), page.preview)

    def test_f3_views_the_file_and_goes_back(self):
        from console_ui.widgets_view import FileViewer
        app, page = self.build()
        self.pick(page, "plain.txt")
        app._dispatch("F3")
        viewer = page.preview
        self.assertIsInstance(viewer, FileViewer)
        self.assertIs(app.focused(), viewer)
        self.assertIn(viewer, page.right.children())
        with open(os.path.join(FIXTURE, "plain.txt"), "rb") as f:
            first = f.readline().decode("utf-8").strip()
        self.assertIsNotNone(_frame(app).find(first[:20]))
        app._dispatch("F3")
        self.assertIs(type(page.preview), TextView)
        self.assertIsNone(viewer.source.__dict__.get("_fd"))     # closed
        self.pick(page, "nested")
        app._dispatch("F3")
        self.assertNotIsInstance(page.preview, FileViewer)        # not for a folder

    def test_f4_edits_in_memory_and_goes_back(self):
        from console_ui.widgets_edit import EditorView
        app, page = self.build()
        self.pick(page, "plain.txt")
        path = os.path.join(FIXTURE, "plain.txt")
        with open(path, "rb") as f:
            before = f.read()
        app._dispatch("F4")
        editor = page.preview
        self.assertIsInstance(editor, EditorView)
        self.assertIs(app.focused(), editor)
        self.assertIsNotNone(_frame(app).find(before.decode("utf-8").splitlines()[0][:20]))
        app._dispatch("TAB")
        self.assertIs(app.focused(), editor)             # Tab indented, kept the focus
        self.assertIn(editor.buffer.read(0, 1), (b"\t", b" "))
        for key in ("CTRL_Z", "Z", "BACKSPACE", "Y"):
            app._dispatch(key)
        self.assertIs(page.preview, editor)              # Backspace edited, did not go up
        self.assertEqual(editor.buffer.read(0, 1), b"Y")
        self.assertEqual(editor.buffer.read(1, 10), before[:10])
        editor.on_key("F2", app)        # no on_save: nothing written (F2 is the demo's page list)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        app._dispatch("F4")
        self.assertIs(type(page.preview), TextView)
        self.assertIsNone(editor.source.__dict__.get("_fd"))     # closed

    def test_arrows_move_the_preview_along(self):
        app, page = self.build()
        before = page.state["path"]
        app._dispatch("DOWN")
        self.assertNotEqual(page.state["path"], before)

    def test_nothing_is_written(self):
        before = _snapshot(FIXTURE)
        app, page = self.build()
        for name in ("picture.png", "notes.md", "plain.txt", "blob.bin", "nested/deeper.txt"):
            self.pick(page, name)
            _frame(app)
        for key in ("F5", "BACKSPACE", "F6", "DOWN", "ENTER"):
            app._dispatch(key)
        self.assertEqual(_snapshot(FIXTURE), before)


class PropertyTests(_Base):
    """The PropertyGrid under the preview: one row per editor kind."""

    def grid_keys(self, app, page, *keys):
        self.assertTrue(focus_on(app, page.props))
        for key in keys:
            app._dispatch(key)

    def row(self, page, name):
        return page.props.items[fp.PROPS.index(name)]

    def test_the_grid_shows_the_defaults(self):
        app, page = self.build()
        self.assertIsInstance(page.props, PropertyGrid)
        self.assertEqual([spec.split(":")[0] for _k, _v, spec in page.props.items],
                         ["enum", "bool", "bool", "int"])
        self.assertEqual(self.row(page, "show")[1], i18n.t("demo.files.show.auto"))
        self.assertEqual(self.row(page, "kb")[1], fp.CAP // 1024)
        frame = _frame(app)
        for key in ("demo.files.props", "demo.files.prop.show", "demo.files.prop.kb"):
            self.assertIsNotNone(frame.find(i18n.t(key)), key)
        # the grid comes after the preview, so Tab from the tree reaches the preview first
        kids = page.right.children()
        self.assertLess(kids.index(page.preview), kids.index(page.props))

    def test_show_as_cycles_auto_plain_hex(self):
        app, page = self.build()
        self.assertIsInstance(page.preview, MarkdownView)              # notes.md
        self.grid_keys(app, page, "ENTER")                             # auto -> plain
        self.assertEqual(page.state["show"], "plain")
        self.assertIs(type(page.preview), TextView)
        self.assertIn("# Fixture notes", "\n".join(page.preview.lines))
        app._dispatch("ENTER")                                         # plain -> hex
        self.assertIsInstance(page.preview, HexView)
        with open(os.path.join(FIXTURE, "notes.md"), "rb") as fh:
            self.assertEqual(page.preview.data, fh.read())
        self.assertIs(app.focused(), page.props)                       # focus stays
        kids = page.right.children()
        self.assertLess(kids.index(page.preview), kids.index(page.props))
        app._dispatch("ENTER")                                         # hex -> auto
        self.assertIsInstance(page.preview, MarkdownView)

    def test_wrap_and_hidden(self):
        app, page = self.build()
        self.pick(page, "plain.txt")
        self.assertFalse(page.preview.wrap)
        self.grid_keys(app, page, "DOWN", "ENTER")                     # Wrap lines
        self.assertTrue(page.state["wrap"])
        self.assertTrue(page.preview.wrap)
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "plain.txt"))
        app._dispatch("DOWN")
        app._dispatch("ENTER")                                         # Hidden files
        self.assertTrue(page.state["hidden"])
        self.assertTrue(self.row(page, "hidden")[1])
        focus_on(app, page.tree)
        app._dispatch(".")                                             # the key does the same
        self.assertFalse(page.state["hidden"])
        self.assertFalse(self.row(page, "hidden")[1])                  # and the grid follows

    def test_preview_kb_caps_the_read_and_backspace_edits_it(self):
        app, page = self.build()
        self.pick(page, "blob.bin")
        self.assertEqual(len(page.preview.data), 1038)
        self.grid_keys(app, page, "DOWN", "DOWN", "DOWN", "ENTER",
                       "BACKSPACE", "BACKSPACE", "BACKSPACE", "1", "ENTER")
        self.assertEqual(page.state["path"], os.path.join(FIXTURE, "blob.bin"))  # not "up"
        self.assertEqual(page.state["kb"], 1)
        self.assertEqual(len(page.preview.data), 1024)
        self.assertNotEqual(page.status.spans, [])
        self.grid_keys(app, page, "ENTER", "9", "9", "9", "ENTER")     # 1999: clamped
        self.assertEqual(page.state["kb"], fp.CAP // 1024)
        self.assertEqual(self.row(page, "kb")[1], fp.CAP // 1024)

    def test_the_properties_survive_a_remount(self):
        app, page = self.build()
        self.grid_keys(app, page, "ENTER", "ENTER")                    # hex
        app.pm.refresh()
        self.assertIs(app.pm.current, page)
        self.assertEqual(self.row(page, "show")[1], i18n.t("demo.files.show.hex"))
        self.assertIsInstance(page.preview, HexView)

    def test_read_entry_show(self):
        path = os.path.join(FIXTURE, "notes.md")
        self.assertEqual(fp.read_entry(None, path)["kind"], "markdown")
        self.assertEqual(fp.read_entry(None, path, show="plain")["kind"], "text")
        hexed = fp.read_entry(None, os.path.join(FIXTURE, "picture.png"), show="hex")
        self.assertEqual((hexed["kind"], hexed["data"][:4]), ("binary", b"\x89PNG"))


class IgnoreTests(unittest.TestCase):
    def test_gitignore_patterns_hide_entries(self):
        rules = [("__pycache__", True, False), ("*.pyc", False, False),
                 ("build-out", True, False), (".cache/worktrees", True, True)]
        self.assertTrue(fp.ignored("build-out", "build-out", True, rules))
        self.assertTrue(fp.ignored("demo/x.pyc", "x.pyc", False, rules))
        self.assertFalse(fp.ignored("build-out", "build-out", False, rules))
        self.assertTrue(fp.ignored(".cache/worktrees", "worktrees", True, rules))
        self.assertFalse(fp.ignored("demo/worktrees", "worktrees", True, rules))


if __name__ == "__main__":
    unittest.main()

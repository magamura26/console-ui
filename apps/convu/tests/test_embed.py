import subprocess
import sys
import time
from concurrent.futures import CancelledError

import pytest
from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness
from console_ui.widgets_layout import SplitPane
from apps.convu.embed import DocumentSession, DocumentWorkspace, DocumentPane, DocumentHost
from apps.convu import properties
from apps.convu.core import persistence, session


def test_import():
    subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import sys, apps.convu.embed; assert not {'apps.convu.app','apps.convu.__main__','conmux','demo'} & sys.modules.keys()",
        ],
        check=True,
    )


class CountingSource(BytesSource):
    closes = 0

    def close(self):
        self.closes += 1


@pytest.mark.parametrize("owned", [True, False])
def test_mount_ownership(owned):
    app = App()
    host = DocumentHost(app)
    src = CountingSource(b"abc")
    doc = DocumentSession.from_source(src, "example.txt", owns_source=owned)
    p = DocumentPane(doc, host)
    with pytest.raises(ValueError):
        DocumentPane(doc, host)
    assert not p.invoke("editor")
    assert not p.invoke("close")
    assert p.invoke("hex") and doc.view.hex
    p.detach()
    assert not p.invoke("hex")
    assert not src.closes
    p.attach()
    assert p.dispose() and p.dispose()
    assert src.closes == int(owned)


def shown_boxes(monkeypatch):
    """The rows of every Properties box that would open, as {id: value}."""
    boxes = []

    def run(box):
        boxes.append({row: value for row, _label, value in box.rows})
        return properties.CLOSE

    monkeypatch.setattr(properties.PropertiesBox, "run", run)
    return boxes


def test_the_properties_have_both_forms_of_the_size(monkeypatch):
    app, boxes = App(), shown_boxes(monkeypatch)
    doc = DocumentSession.from_source(BytesSource(b"x\n" * 768), "note.txt", owns_source=True)
    pane = DocumentPane(doc, DocumentHost(app))
    assert pane.invoke("info")
    assert boxes[0]["size"] == "1.50 KiB (1,536 B)"
    pane.dispose()


def test_a_host_of_private_copies_names_the_file_itself(tmp_path, monkeypatch):
    class Host(DocumentHost):
        def place(self, doc):
            return "the place of " + doc.name

        def reason(self, error):
            return getattr(error, "strerror", None) or super().reason(error)

    path = tmp_path / "copy.txt"
    for kind, place in ((DocumentHost, str(path)), (Host, "the place of copy.txt")):
        path.write_text("text\n")
        app, boxes, said = App(), shown_boxes(monkeypatch), []
        app.toast = lambda text, *_args: said.append(text)
        space = DocumentWorkspace(kind(app), features=("viewer", "editor"))
        space.open_path(str(path))
        for mode in ("source", "editor"):
            assert space.set_mode(mode) and space.invoke("info")
        assert [box["place"] for box in boxes] == [place] * 2

        def refuse(sink):
            raise PermissionError(13, "Permission denied", str(path))

        with monkeypatch.context() as patch:
            patch.setattr(persistence.FileSink, "close", refuse)
            space.active_pane.editor.insert_text("x")
            space.invoke("save")
        path.unlink()
        assert space.open_path(str(path) + "x") is None
        said.append(space.errors[-1])
        assert len(said) == 2
        for text in said:
            assert ("copy.txt" in text) == (kind is DocumentHost), text
        assert "copy.txt" not in space.active_pane.editor.message
        space.dispose(discard=True)


def test_two_hosts_in_one_app():
    app = App()
    events = []
    host = DocumentHost(app, notify=events.append)
    left = DocumentPane(DocumentSession.from_source(BytesSource(b"read only"), "reader"), host)
    doc = DocumentSession.new()
    right = DocumentPane(doc, host, features={"editor"})
    theme = app.palette
    keys = app.action_keys("app.quit")
    app.add(SplitPane(0, 1, 80, 20, first=left, second=right))
    h = Harness(app)
    assert "read only" in h.key().text()
    h.key("TAB", "x")
    assert doc.dirty and doc.buffer.read(0, 1) == b"x"
    assert events[-1].document_id == doc.id
    left.detach()
    assert app.focused() is right.editor
    h.key("y")
    assert doc.buffer.read(0, 2) == b"xy"
    left.attach()
    assert app.action_keys("app.quit") == keys and app.palette is theme
    assert not right.dispose()
    result = []
    right.request_close(result.append)
    assert result == [False] and not doc.closed
    right.detach()
    revision = doc.revision
    right.attach()
    right.editor.undo()
    assert doc.revision > revision
    host.confirm_discard = lambda _: True
    right.request_close(result.append)
    assert result == [False, True] and doc.closed
    left.dispose()


def test_workspace_isolation(tmp_path):
    a = App()
    p = tmp_path / "test.txt"
    p.write_text("test data")
    w1, w2 = [DocumentWorkspace(DocumentHost(a), features={"viewer"}) for _ in range(2)]
    a.add(SplitPane(0, 1, 80, 18, first=w1, second=w2))
    one, two = w1.open_path(p), w2.open_path(p)
    assert one.id != two.id
    assert Harness(a).key().text().count("test data") == 2
    assert w1.invoke("hex") and one.view.hex and not two.view.hex
    assert not w1.invoke("open") and not w1.invoke("diff")
    w1.dispose()
    assert w2.invoke("wrap") and not two.view.wrap
    assert not w1.invoke("wrap")
    w2.dispose()


def test_a_host_that_opens_and_writes_itself(tmp_path, monkeypatch):
    """reload with a path or a source, save with a path: no dialog, and the
    document is about the path that was given."""
    app = App()
    monkeypatch.setattr(app, "file_dialog", lambda *a, **kw: pytest.fail("a dialog"))
    one, two = tmp_path / "one.txt", tmp_path / "two.py"
    one.write_text("first")
    two.write_text("second")
    workspace = DocumentWorkspace(DocumentHost(app), features={"viewer", "editor"})
    app.add(workspace)
    h = Harness(app)
    doc = workspace.open_path(one)
    one.write_text("newer")
    workspace.reload(doc)                       # as ever: its own path
    assert "newer" in h.key().text() and workspace.ws.active.path == str(one)
    workspace.reload(workspace.ws.active, str(two))
    doc = workspace.ws.active
    assert "second" in h.key().text() and doc.path == str(two)
    workspace.reload(doc, str(tmp_path / "shown"), BytesSource(b"from a source"))
    doc = workspace.ws.active
    assert "from a source" in h.key().text() and doc.name == "shown"
    workspace.reload(doc, str(two))
    doc = workspace.ws.active

    def until(there):
        end = time.monotonic() + 20
        while not there() and time.monotonic() < end:
            h.key()
            time.sleep(0.01)

    assert workspace.invoke("editor")
    until(lambda: doc.buffer is not None and workspace.active_pane.editor is not None)
    workspace.active_pane.editor.on_key("x", app)
    assert doc.dirty
    ended, target = [], tmp_path / "three.md"
    workspace.save(path=str(target), callback=ended.append)
    until(lambda: ended)
    assert ended == [True] and target.read_text() == "xsecond"
    assert two.read_text() == "second" and not doc.dirty
    assert (doc.path, doc.name) == (str(target), "three.md")
    workspace.dispose()


def test_tile_shares_one_column(tmp_path):
    app = App()
    workspace = DocumentWorkspace(DocumentHost(app), features={"viewer", "compare"})
    app.add(workspace)
    for name in ("left", "right"):
        path = tmp_path / name
        path.write_text(name)
        workspace.open_path(path)
    left, right = workspace.ws.docs
    workspace.pair(left)
    frame = Harness(app).key().text()
    assert "left" in frame and "right" in frame
    assert right.widget.w + left.widget.w == workspace.w + 1
    assert right.widget.y == left.widget.y == workspace.y
    workspace.dispose()


def test_stable_original(tmp_path):
    path = tmp_path / "sample.py"
    path.write_bytes(b"abc")
    doc = DocumentSession.open(path, editable=True)
    buf = doc.buffer
    path.write_bytes(b"def")
    assert buf.read(0, 3) == b"abc"
    assert doc.promote() is buf
    doc.state.bookmarks.append(1)
    buf.edit(0, 1, b"x")
    assert doc.dirty and doc.revision and not doc.state.bookmarks
    with pytest.raises(RuntimeError):
        doc.close()
    buf.undo()
    assert not doc.dirty
    doc.close()
    assert buf.original.file.closed


def test_abort_promotion(tmp_path, monkeypatch):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"z" * (session.CHUNK + 1))
    doc = DocumentSession.open(path)
    with pytest.raises(CancelledError):
        doc.promote(lambda n, total: False)
    assert doc.buffer is doc.pending is None
    with monkeypatch.context() as m:

        def full():
            raise OSError("no space")

        m.setattr(session.tempfile, "TemporaryFile", full)
        with pytest.raises(OSError):
            doc.promote()
    steps = doc.promotion()
    assert next(steps)[0] == session.CHUNK
    snap = doc.pending
    path.write_bytes(b"new")
    with pytest.raises(OSError):
        next(steps)
    assert snap.file.closed and doc.buffer is None
    doc.close()


def test_cancel_late_step(tmp_path):
    path = tmp_path / "doc.py"
    path.write_text("pass")
    doc = DocumentSession.open(path)
    host = DocumentHost(App())
    calls = []
    host.schedule = calls.append
    pane = DocumentPane(doc, host, features={"viewer", "editor"})
    assert pane.invoke("editor")
    pane.detach()
    calls.pop()()
    assert doc.buffer is None and doc.pending is None
    pane.dispose()


def test_sample_wheel_follows_pointer_without_moving_focus(tmp_path):
    from examples.convu_embed import SampleHost

    p = tmp_path / "long.md"
    p.write_text("# Title\n" + "reader\n" * 100)
    app = SampleHost(p)
    # Harness stops its event loop via quit after each frame. Keep the panes mounted.
    app.quit = lambda: App.quit(app)
    try:
        app.notes.session.buffer.edit(0, 0, b"notes\n" * 100)
        harness = Harness(app, (80, 16))
        harness.key()
        focus = app.focused()
        reader = app.reader.session.view
        editor = app.notes.editor
        harness.key(("MOUSE_WHEEL_DOWN", 8, 6, 0))
        offset = reader.visible_range()[0]
        assert offset > 0 and editor.top == 0
        harness.key(("MOUSE_WHEEL_DOWN", 60, 6, 0))
        assert editor.top > 0 and reader.visible_range()[0] == offset
        harness.key(("MOUSE_WHEEL_UP", 8, 6, 0))
        assert reader.visible_range()[0] == 0 and app.focused() is focus
    finally:
        app.notes.dispose(discard=True)
        app.reader.dispose()


def test_sample(tmp_path):
    from examples.convu_embed import SampleHost

    p = tmp_path / "read.txt"
    p.write_text("Reader contents")
    app = SampleHost(p)
    assert "Reader contents" in Harness(app).key("F6").text()
    app.quit()
    assert app.notes.session.closed and app.reader.session.closed


@pytest.mark.parametrize("size", [(40, 12), (80, 24), (120, 36)])
@pytest.mark.parametrize("theme", ["ayu-light", "ayu-dark"])
def test_hosts_and_themes(tmp_path, size, theme):
    from examples.convu_embed import SampleHost
    from apps.convu.app import ViewerApp

    path = tmp_path / "notes.md"
    path.write_bytes(b"# Sample\n\n**text**")
    for app in (ViewerApp([path], edit=True), SampleHost(path)):
        app.set_theme(theme)
        if isinstance(app, ViewerApp):
            assert app.run_action("convu.live")
        else:
            app.toggle_live()
        frame = Harness(app, size).frame()
        assert "Sample" in frame.text()
        if isinstance(app, ViewerApp):
            app.shutdown()
        else:
            app.quit()

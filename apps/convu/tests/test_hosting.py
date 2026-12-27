"""What a host such as a file manager needs: describe, show, release, save."""

import io
import os
import sys
import tarfile
import time
import zipfile

import pytest
from console_ui.app import App
from console_ui.bytesource import PENDING, ByteSource, BytesSource
from console_ui.testing import Harness

from apps.convu.core.document import DocumentModel, FileSource
from apps.convu.embed import (
    DocumentHost,
    DocumentPane,
    DocumentSession,
    DocumentWorkspace,
    describe,
)
from apps.convu.renderers import markdown
from apps.convu.renderers.compare import compare
from apps.convu.tests import pictures


def _zip():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("a.txt", "hello")
    return stream.getvalue()


def _tar():
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        info = tarfile.TarInfo("a.txt")
        info.size = 5
        archive.addfile(info, io.BytesIO(b"hello"))
    return stream.getvalue()


@pytest.mark.parametrize(
    "name,data,kind",
    [
        ("a.txt", b"hello", "text"),
        ("empty", b"", "text"),
        ("main.py", b"pass", "text"),
        ("README.md", b"# Title", "markdown"),
        ("README.MDX", b"# Title", "markdown"),
        ("fake.md", b"\0\1", "binary"),
        ("fake.png", b"no picture", "text"),
        ("a.exe", b"MZ\0\0", "binary"),
        ("latin.txt", b"\xff\xe9", "binary"),
        ("photo", pictures.png(), "image"),
        ("photo.jpg", pictures.jpeg(), "image"),
        ("a.gif", pictures.gif(), "image"),
        ("a.bmp", pictures.bmp(), "image"),
        ("a.ppm", pictures.ppm(), "image"),
        ("a.pgm", pictures.pgm(), "image"),
        ("broken.png", pictures.png()[:20], "image"),
        ("a.zip", _zip(), "archive"),
        ("report.docx", _zip(), "archive"),
        ("a.tar", _tar(), "archive"),
        ("a.gz", b"\x1f\x8b\x08\0\0", "binary"),
    ],
    ids=lambda value: value if isinstance(value, str) else "data",
)
def test_describe(tmp_path, tracked, name, data, kind):
    path = tmp_path / name
    path.write_bytes(data)
    assert describe(path) == describe(str(path)) == describe(BytesSource(data), name) == kind
    assert len(tracked) == 2 and all(source._fd is None for source in tracked)
    # The same detection as a session.
    doc = DocumentModel(path)
    assert doc.binary == (kind in ("binary", "archive") or bool(doc.image and doc.binary))
    assert bool(doc.image) == (kind == "image")
    doc.close()


def test_describe_edges(tmp_path):
    assert describe(tmp_path) == describe(tmp_path / "missing") == describe("a\0b") == "unreadable"
    path = tmp_path / "long.md"
    path.write_bytes(b"a" * (markdown.PREVIEW_LIMIT + 1))
    assert describe(path) == "text"
    assert describe(BytesSource(b"# Title")) == "text"

    class Failing(ByteSource):
        _size = 5

        def __init__(self, error):
            self.reason = error

        def read(self, off, n):
            raise self.reason("gone")

    for error in (OSError, RuntimeError, EOFError, KeyError):
        assert describe(Failing(error)) == "unreadable"

    class Pending(ByteSource):
        _size = 5

        def read(self, off, n):
            return PENDING

    assert describe(Pending()) == "text"


class Tracked(FileSource):
    opened = []

    def __init__(self, path):
        super().__init__(path)
        self.opened.append(self)


@pytest.fixture
def tracked(monkeypatch):
    from apps.convu import embed
    from apps.convu.core import document

    Tracked.opened = []
    monkeypatch.setattr(document, "FileSource", Tracked)
    monkeypatch.setattr(embed, "FileSource", Tracked)
    return Tracked.opened


def _pane(path, features=("viewer",), notify=None):
    app = App()
    host = DocumentHost(app, notify=notify)
    pane = app.add(DocumentPane(DocumentSession.open(path), host, features))
    pane.w, pane.h = 60, 15
    pane.layout()
    return app, pane


def test_show_twenty_documents(tmp_path, tracked):
    contents = [("text", b"row\n" * 50), ("binary", b"\0\1"), ("image", pictures.png())]
    paths = []
    for i in range(20):
        path = tmp_path / f"{i}-file.txt"
        path.write_bytes(contents[i % 3][1] + (b"%d" % i if i % 3 == 0 else b""))
        paths.append(path)
    events = []
    app, pane = _pane(paths[0], notify=events.append)
    harness = Harness(app)
    harness.key()
    for i, path in enumerate(paths[1:], 1):
        old = pane.session
        assert pane.show(DocumentSession.open(path))
        assert old.closed and old.owner is None and not old.listeners
        assert pane.attached and app.focused() is pane.session.widget
        mode = {"text": "source", "binary": "hex", "image": "image"}[contents[i % 3][0]]
        assert pane.session.state.mode == mode
        assert f"{i}-file.txt" in harness.key().text()
        assert sum(s._fd is not None for s in tracked) == 1
    assert len(tracked) == 20 and pane.w == 60
    assert [e.kind for e in events].count("closed") == 19
    pane.dispose()
    assert all(s._fd is None for s in tracked)
    # A disposed pane can go on with another document.
    assert pane.show(DocumentSession.open(paths[0])) and pane.attached
    pane.dispose()


def test_show_refuses_without_side_effects(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("abc")
    app, pane = _pane(path, {"viewer", "editor"})
    doc = pane.session
    doc.promote()
    doc.buffer.edit(0, 0, b"x")
    other = DocumentSession.from_source(BytesSource(b"other"), "other")
    assert not pane.show(other) and pane.session is doc and not other.closed and pane.attached
    assert pane.show(doc)
    assert pane.show(other, discard=True) and doc.closed
    with pytest.raises(ValueError):
        pane.show(doc)
    assert pane.session is other and pane.attached
    edited = DocumentSession.new()
    edited.buffer.edit(0, 0, b"x")
    viewer = DocumentPane(DocumentSession.new(), pane.host)
    with pytest.raises(ValueError):
        viewer.show(edited)
    assert viewer.attached
    space = DocumentWorkspace(pane.host, features=("viewer",))
    space.open_path(path)
    with pytest.raises(ValueError):
        space.active_pane.show(edited)
    edited.close(discard=True)
    for item in (viewer, pane, space):
        item.dispose()


@pytest.mark.parametrize("stage", ["set_source", "refresh_view", "host"])
def test_show_brings_the_old_document_back_after_an_exception(tmp_path, stage, monkeypatch):
    path = tmp_path / "a.txt"
    path.write_bytes(b"old document\n" * 90)
    app, pane = _pane(path)
    harness = Harness(app)
    harness.key("PGDN")
    before = harness.key().text()
    old = pane.session
    new = DocumentSession.from_source(BytesSource(pictures.png()), "new", owns_source=True)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            patch.undo()
            raise RuntimeError("broken")

        if stage == "set_source":
            new.view.set_source(None)
            patch.setattr(new.view, "set_source", fail)
        elif stage == "refresh_view":
            patch.setattr(DocumentPane, "refresh_view", fail)
        else:
            from apps.convu.renderers import image_view

            patch.setattr(image_view.ImageRenderer, "attach", fail)
        with pytest.raises(RuntimeError):
            pane.show(new)
    assert pane.session is old and pane.attached and old.owner is pane and not old.closed
    assert harness.key().text() == before
    assert not new.closed and new.owner is None and not new.listeners
    # Nothing is wrong with the session itself, and it is still the caller's.
    assert pane.show(new) and "PNG  6 x 4" in harness.key().text()
    pane.dispose()


def _replace(path):
    new = path.with_name("new")
    new.write_bytes(b"replacement")
    os.replace(new, path)


def _when_scanned(change, path):
    """A virus scanner may hold a new file for a moment, also one that nobody
    viewed. A handle that ConVU had left open would outlast the retries."""
    for _ in range(40):
        try:
            return change(path)
        except PermissionError:
            time.sleep(0.05)
    change(path)


def _rename_folder(path):
    os.rename(path.parent, path.parent.with_name("renamed"))


CHANGES = [os.remove, _replace, _rename_folder, lambda p: os.rename(p, p.with_name("other"))]


@pytest.mark.parametrize("change", CHANGES, ids=["remove", "replace", "folder", "rename"])
@pytest.mark.parametrize(
    "data",
    [b"shown page\n" * 90, b"\0shown page", pictures.png()],
    ids=["text", "binary", "image"],
)
def test_release_then_change(tmp_path, change, data):
    folder = tmp_path / "folder"
    folder.mkdir()
    path = folder / "a.txt"
    path.write_bytes(data)
    app, pane = _pane(path)
    harness = Harness(app)
    before = harness.key().text()
    assert pane.release() and pane.release() and pane.session.released
    _when_scanned(change, path)
    assert harness.key().text() == before
    # Small files are kept whole, so every view goes on working.
    assert pane.set_mode("hex") and data[:6].hex(" ").upper() in harness.key().text()
    assert pane.dispose() and not pane.release()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing rules")
@pytest.mark.parametrize("change", [_replace, _rename_folder])
def test_open_viewer_blocks_on_windows(tmp_path, change):
    """The reason release() exists. If this fails, Windows became more lenient."""
    folder = tmp_path / "folder"
    folder.mkdir()
    path = folder / "a.txt"
    path.write_bytes(b"text")
    app, pane = _pane(path)
    with pytest.raises(PermissionError):
        change(path)
    pane.release()
    change(path)
    pane.dispose()


def test_release_keeps_the_page_of_a_large_file(tmp_path):
    path = tmp_path / "large.txt"
    path.write_bytes(b"".join(b"line %07d\n" % i for i in range(300000)))
    app, pane = _pane(path)
    harness = Harness(app)
    harness.key()
    view = pane.session.view
    path_size = path.stat().st_size
    view.goto_offset(path_size // 2)
    before = harness.key().row(5)[:60]
    assert "line 0150" in before and pane.release()
    path.unlink()
    frame = harness.key()
    assert frame.row(5)[:60] == before and "File released" in frame.text()
    view.scroll(3)
    assert harness.key().row(2)[:60] == before
    assert len(pane.session.source.kept[1]) == FileSource.KEEP
    # Far away there is nothing left to read. The page on screen stays.
    top = view.top
    view.goto_offset(path_size // 4)
    assert view.top == top and harness.key().row(2)[:60] == before
    with pytest.raises(OSError):
        pane.session.promote()
    pane.dispose()


def test_release_cancels_a_switch_to_the_editor(tmp_path):
    path = tmp_path / "large.txt"
    path.write_bytes(b"some text\n" * 900000)
    events = []
    app, pane = _pane(path, {"viewer", "editor"}, events.append)
    harness = Harness(app)
    assert pane.set_mode("editor") and pane.steps
    del events[:]
    assert pane.release() and pane.steps is None and pane.timer is None
    assert "some text" in harness.key().text()
    assert pane.session.state.mode == "source" and pane.session.buffer is None and not events
    pane.dispose()


def _settle(harness, view):
    """Let the posted end of a search arrive. A few turns must be enough."""
    for _ in range(4):
        frame = harness.key()
    assert not view.busy
    return frame


def test_jobs_after_release_end(tmp_path):
    path = tmp_path / "large.txt"
    path.write_bytes(b"".join(b"line %07d\n" % i for i in range(300000)))
    app, pane = _pane(path)
    harness = Harness(app)
    harness.key()
    view = pane.session.view
    middle = path.stat().st_size // 2
    view.goto_offset(middle)
    harness.key()
    assert pane.release()
    start, data = pane.session.source.kept
    for job in (
        lambda: view.search("zzzz"),
        lambda: view.search("zzzz", backwards=True),
        lambda: view.search("z+x", mode="regex"),
        lambda: view.goto_line(5),
        lambda: view.goto_line(290000),
        view.end,
    ):
        job()
        assert "File released" in _settle(harness, view).text()
    # Everything inside the kept part is found, up to its very ends.
    first, last = data[13 * 400 :].split(b"\n")[1], data.rstrip(b"\n").split(b"\n")[-2]
    for needle, backwards in ((first, True), (last, False), (b"line 0151000", False)):
        view.goto_offset(middle)
        view.search(needle.decode(), backwards=backwards)
        _settle(harness, view)
        assert view.match[0] == start + data.index(needle)
    pane.dispose()


def test_goto_line_inside_the_kept_part(tmp_path):
    path = tmp_path / "large.txt"
    path.write_bytes(b"".join(b"line %07d\n" % i for i in range(1, 300000)))
    app, pane = _pane(path)
    harness = Harness(app)
    harness.key()
    assert pane.release()
    pane.session.view.goto_line(20000)
    assert "line 0020000" in _settle(harness, pane.session.view).row(1)
    pane.dispose()


def test_markdown_and_compare_after_release(tmp_path):
    large, small = tmp_path / "large.md", tmp_path / "small.md"
    large.write_bytes(b"# Title\n\nword\n" * 120000)
    small.write_bytes(b"# Title")
    events = []
    app, pane = _pane(large, notify=events.append)
    assert pane.release() and not pane.set_mode("markdown")
    assert events[-1].kind == "error" and "File released" in events[-1].value
    other = DocumentModel(small)
    with pytest.raises(ValueError, match="File released"):
        compare(pane.session, other)
    other.close()
    pane.show(DocumentSession.open(small))
    assert pane.release() and pane.set_mode("markdown")
    pane.dispose()


def test_release_while_editing_and_supplied_sources(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("abc")
    app, pane = _pane(path, {"viewer", "editor"})
    doc = pane.session
    doc.promote()
    assert pane.set_mode("editor") and pane.release()
    path.unlink()
    pane.editor.insert_text("x")
    assert pane.invoke("hex") and doc.view.source.read(0, 4) == b"xabc"
    pane.dispose(discard=True)
    pane = DocumentPane(DocumentSession.from_source(BytesSource(b"a"), "a"), pane.host)
    assert not pane.release()
    pane.dispose()


def _workspace(path, features):
    app = App()
    space = app.add(DocumentWorkspace(DocumentHost(app), features=features))
    return app, space, space.open_path(path)


def test_hosted_save_from_the_editor(tmp_path):
    path, copy = tmp_path / "a.txt", tmp_path / "copy.txt"
    path.write_text("abc")
    app, space, doc = _workspace(path, ("viewer", "editor"))
    events = []
    space.host.notify = events.append
    ids = {cmd.id for cmd in space.commands()}
    assert {"save", "save_as", "reload", "close", "editor"} <= ids
    assert not {"open", "tabs", "tile"} & ids
    harness = Harness(app)
    assert space.set_mode("editor")
    harness.key()
    app.move_focus(1)  # From the tab row to the editor.
    assert app.focused() is space.active_pane.editor
    harness.key("x")
    assert doc.dirty and space.invoke("save")
    harness.key()
    assert not doc.saving and not doc.dirty and path.read_text() == "xabc"
    app.file_dialog = lambda *args, **kwargs: str(copy)
    assert space.invoke("save_as")
    harness.key()
    assert copy.read_text() == "xabc" and doc.name == "copy.txt"
    assert [e.kind for e in events].count("saved") == 2
    copy.write_text("changed")
    space.invoke("reload")
    assert doc.closed and space.ws.active.source.read(0, 7) == b"changed"
    assert space.invoke("close") and not space.ws.docs
    space.dispose()


def test_save_and_close_with_the_viewer_alone(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("abc")
    app, space, doc = _workspace(path, ("viewer",))
    ids = {cmd.id for cmd in space.commands()}
    assert {"save", "save_as", "reload", "close"} <= ids and not {"editor", "new", "undo"} & ids
    assert not space.invoke("save") and not space.set_mode("editor")
    doc.promote()
    doc.buffer.edit(0, 1, b"X")
    assert "Xbc" in Harness(app).key().text()
    assert space.invoke("save") and not doc.dirty and path.read_text() == "Xbc"
    doc.buffer.edit(0, 1, b"Y")
    app.choose = lambda *args: 0
    assert space.invoke("close")
    assert doc.closed and path.read_text() == "Ybc"
    space.dispose()


def test_released_document_saves_and_reloads(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("abc")
    app, space, doc = _workspace(path, ("viewer", "editor"))
    assert space.active_pane.release()
    _replace(path)
    space.invoke("reload")
    assert space.ws.active is not doc and "replacement" in Harness(app).key().text()
    space.dispose()


def test_sample_reader_changes_documents(tmp_path, monkeypatch):
    from examples.convu_embed import SampleHost

    note, picture = tmp_path / "a.md", tmp_path / "b.png"
    note.write_text("# Title")
    picture.write_bytes(pictures.png())
    app = SampleHost(note)
    app.quit = lambda: App.quit(app)
    try:
        harness = Harness(app)
        app.open(picture)
        assert "PNG  6 x 4" in harness.key().text()
        app.open(note)
        assert app.reader.session.state.mode == "markdown"
        app.open(tmp_path)
        assert app.reader.session.name == "a.md"
        opened = []
        real = DocumentSession.open

        def tracked_open(path):
            opened.append(real(path))
            return opened[-1]

        def refuse(session):
            if len(opened) == 1:
                return False
            raise ValueError("no")

        monkeypatch.setattr(DocumentSession, "open", tracked_open)
        app.reader.show, show = refuse, app.reader.show
        app.open(picture)
        app.open(picture)
        app.reader.show = show
        assert len(opened) == 2 and all(session.closed for session in opened)

        def vanished(path):
            raise FileNotFoundError(path)

        monkeypatch.setattr(DocumentSession, "open", vanished)
        app.open(picture)
        assert app.reader.session.name == "a.md" and app.reader.attached
    finally:
        app.notes.dispose(discard=True)
        app.reader.dispose()


def test_sample_editor_saves(tmp_path):
    from examples.convu_embed import EditorHost

    path = tmp_path / "a.txt"
    path.write_text("abc")
    app = EditorHost(path)
    request = app.quit
    app.quit = lambda: App.quit(app)
    harness = Harness(app)
    harness.key("h", "w")
    harness.key("CTRL_S")
    assert path.read_text() == "hwabc"
    harness.key("x")
    app.choose = lambda *args: 2
    request()
    assert app.editor.ws.docs
    app.choose = lambda *args: 1
    request()
    assert app.editor.disposed and path.read_text() == "hwabc"

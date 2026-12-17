import os
from pathlib import Path

import pytest

from console_ui.app import App
from apps.convu.embed import DocumentWorkspace, DocumentHost
from apps.convu.core import persistence


@pytest.fixture
def mounted(tmp_path):
    app = App()
    w = DocumentWorkspace(DocumentHost(app), features={"viewer", "editor", "compare"})
    path = tmp_path / "source.py"
    path.write_bytes(b"\xef\xbb\xbf# comment\r\npass\n")
    doc = w.open_path(path)
    doc.promote()
    w.set_mode("editor")
    editor = w.active_pane.editor
    editor.insert_text("x")
    try:
        yield w, doc, editor, path
    finally:
        w.dispose(discard=True)


def test_save_twice(mounted):
    w, doc, editor, path = mounted
    initial = path.read_bytes()
    assert w.save() and not doc.dirty
    first = path.read_bytes()
    assert first == initial[:3] + b"x" + initial[3:]
    editor.insert_text("y")
    assert doc.dirty and w.save()
    assert path.read_bytes() != first
    editor.undo()
    assert doc.dirty and doc.buffer.read(0, doc.buffer.size) == first
    editor.undo()
    assert doc.buffer.read(0, doc.buffer.size) == initial
    editor.redo()
    editor.redo()
    assert not doc.dirty


@pytest.mark.parametrize("stage", ["__init__", "write", "close"])
def test_failed_save(mounted, monkeypatch, stage):
    w, doc, editor, path = mounted
    before = path.read_bytes()

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(persistence.FileSink, stage, fail)
    results = []
    w.save(callback=results.append)
    assert results == [False]
    assert doc.dirty and not doc.saving and not editor.read_only
    assert path.read_bytes() == before and list(path.parent.iterdir()) == [path]


def test_conflict(mounted):
    w, doc, editor, path = mounted
    path.unlink()
    w.host.app.choose = lambda *a: None
    assert not w.save() and doc.dirty and not path.exists()
    path.write_bytes(b"external")
    assert not w.save() and path.read_bytes() == b"external"
    w.host.app.choose = lambda *a: 2
    assert w.save() and not doc.dirty and path.read_bytes() != b"external"


def test_delay_and_cancel(mounted):
    w, doc, editor, path = mounted
    pending = []
    real = editor.save
    editor.save = lambda sink, on_done: pending.append((sink, on_done)) or True
    assert w.save() and editor.read_only
    assert not w.save()
    w.back()
    assert not doc.saving and doc.dirty and not editor.read_only
    assert list(path.parent.iterdir()) == [path]
    assert w.save()
    path.write_bytes(b"external")
    sink, done = pending[-1]
    real(sink, done)
    assert doc.dirty and doc.conflict and not doc.saving
    assert path.read_bytes() == b"external"


def test_save_as(mounted):
    w, doc, editor, path = mounted
    target = path.with_suffix(".md")
    target.write_bytes(b"keep")
    other = w.open_path(target)
    w.select(0)
    app = w.host.app
    calls = []
    app.confirm = lambda *a: calls.append(a) or True
    app.file_dialog = lambda *a, **k: target
    assert not w.save(save_as=True) and not calls
    assert Path(doc.path) == path and target.read_bytes() == b"keep"
    w.select(1)
    w.close_tab()
    assert other.closed and w.save(save_as=True)
    assert len(calls) == 1 and Path(doc.path) == target
    assert editor.syntax == "markdown"
    assert target.read_bytes() == doc.buffer.read(0, doc.buffer.size)


def test_dirty_comparison(mounted):
    w, doc, editor, path = mounted
    assert w.compare_saved() and w.diff.change_count()
    w.unpair()
    b = w.new(path.with_suffix(".txt"))
    w.active_pane.editor.insert_text("abc")
    w.pair(doc, True)
    assert w.diff.change_count()
    editor.insert_text("change")
    assert w.stale and w.refresh_compare() and not w.stale


def test_buffer_modes(mounted):
    w, doc, editor, path = mounted
    w.new(path.with_suffix(".md"))
    draft = w.ws.active
    w.pair(doc)
    assert w.set_mode("live") and not w.ws.pair
    assert w.set_mode("editor") and w.ws.pair == (draft, doc)
    w.select(0)
    assert w.set_mode("hex") and doc.view.source.read(3, 1) == b"x"
    assert w.set_mode("source") and not doc.view.hex
    assert w.set_mode("editor") and w.active_pane.editor is editor
    assert editor.undo() and not doc.dirty


def test_reload_cannot_discard_without_confirmation(mounted):
    w, doc, editor, path = mounted
    path.write_bytes(b"\x00new")
    w.host.app.confirm = lambda *a: False
    assert not w.reload(doc) and not doc.closed and doc.dirty
    w.host.app.confirm = lambda *a: True
    assert w.reload(doc)
    assert w.ws.active.id == doc.id and w.ws.active.state.mode == "hex"
    assert w.active_pane.editor is None and doc.closed


def test_reject_alias(mounted):
    w, doc, editor, path = mounted
    another = path.with_name("another")
    another.write_bytes(b"keep")
    alias = path.with_name("alias")
    try:
        os.link(another, alias)
    except OSError:
        pytest.skip("Hard links unavailable")
    w.open_path(another)
    w.select(0)
    w.host.app.file_dialog = lambda *a, **k: alias
    assert not w.save(save_as=True)
    assert another.read_bytes() == alias.read_bytes() == b"keep"


def test_replay_one_event(mounted):
    w, doc, editor, path = mounted
    events = []
    doc.listeners.append(lambda d: events.append((d.revision, d.dirty)))
    editor.on_key("j", None)
    editor.on_key("k", None)
    before = doc.revision
    editor.undo()
    editor.redo()
    assert events[-2:] == [(before + 1, True), (before + 2, True)]

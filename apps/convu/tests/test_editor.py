"""Editor adapter tests. Mutation and colouring belong to ConsoleUI."""

import pytest

from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness
from console_ui.themes import THEMES
from console_ui.widgets_edit import EditorView

from apps.convu.embed import DocumentHost, DocumentSession
from apps.convu.renderers.editor import EditorRenderer, read_only_reason


@pytest.fixture
def sample(tmp_path):
    p = tmp_path / "sample.py"
    p.write_bytes(b'\n  \n"""doc\ncontinued\n"""\n' + b"def test():\n    pass\n" * 25)
    doc = DocumentSession.open(p, editable=True)
    renderer = EditorRenderer()
    try:
        yield renderer, doc, DocumentHost(App())
    finally:
        renderer.release(doc)
        doc.close(discard=True)


def test_syntax_and_scrolling(sample):
    renderer, doc, host = sample
    app = host.app
    v = app.add(renderer.attach(doc, host))
    assert isinstance(v, EditorView) and v.syntax == doc.view.syntax
    assert v.syntax and v is renderer.attach(doc, host)
    h = Harness(app)
    assert "continued" in h.key().text()
    app.set_theme(next(key for key in THEMES if key != app.theme_key))
    assert "def test()" in h.key(("MOUSE_WHEEL_DOWN", 4, 4, 0)).text()
    assert v.top > 0
    top = v.top
    renderer.set_syntax(doc, None)
    renderer.release(doc)
    v = renderer.attach(doc, host)
    assert v.syntax is None and v.top == top
    renderer.set_syntax(doc, "json")
    assert v.syntax == doc.view.syntax and v.syntax
    renderer.set_syntax(doc, "auto")
    assert v.syntax.lower() == "python"


def test_logical_revisions_and_saved_group(sample):
    renderer, doc, host = sample
    v = renderer.attach(doc, host)
    assert not v.modified and not doc.dirty
    assert v.on_paste("first line\n", None)
    assert doc.revision == 1 and doc.dirty
    doc.buffer.mark_saved()
    assert not doc.dirty
    assert v.replace_all("pass", "return")
    assert doc.revision == 2 and doc.dirty
    assert v.undo()
    assert doc.revision == 3 and not doc.dirty
    assert v.redo()
    assert doc.revision == 4 and doc.dirty
    renderer.release(doc)
    renderer.release(doc)
    assert renderer.attach(doc, host).undo()
    assert doc.revision == 5 and not doc.dirty


def test_byte_anchor_and_columns(sample):
    renderer, doc, host = sample
    doc.view.on_wheel(1, host.app)
    start = doc.view.visible_range()[0]
    assert start > 0
    v = renderer.attach(doc, host)
    assert v.top == v.cursor == start
    v.goto_offset(0)
    value = "\t\U0001f600e\u0301"
    v.on_paste(value, None)
    assert v.cursor == len(value.encode())
    assert v.position()[1] == v.tab_size + 4
    v.on_key("SHIFT_HOME", None)
    assert v.selection()
    before = v.cursor, v.anchor, v.selection()
    renderer.release(doc)
    v = renderer.attach(doc, host)
    assert (v.cursor, v.anchor, v.selection()) == before


def test_block_and_indent_settings(sample):
    renderer, doc, host = sample
    v = renderer.attach(doc, host)
    v.tab_size, v.indent_size, v.use_tabs = 4, 2, True
    v.goto_offset(3)
    v.on_key("ALT_SHIFT_DOWN", None)
    v.on_key("ALT_SHIFT_RIGHT", None)
    block = v.block()
    assert block
    renderer.release(doc)
    v = renderer.attach(doc, host)
    assert (v.tab_size, v.indent_size, v.use_tabs) == (4, 2, True)
    assert v.block() == block


def test_save_only_forwards_to_host(sample, tmp_path):
    renderer, doc, host = sample
    saved = []
    renderer.on_save = saved.append
    v = renderer.attach(doc, host)
    p = tmp_path / "sample.py"
    original = p.read_bytes()
    v.on_paste("new text", host.app)
    assert v.on_key("F2", host.app)
    assert saved == [v] and doc.dirty
    assert p.read_bytes() == original


def test_unavailable(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"\x00")
    for doc in (DocumentSession.open(path), DocumentSession.from_source(BytesSource(), "member")):
        try:
            assert read_only_reason(doc)
            with pytest.raises(PermissionError):
                EditorRenderer().attach(doc, DocumentHost(App()))
            assert doc.buffer is None
        finally:
            doc.close()

from console_ui.bytesource import BytesSource

from apps.convu.core.session import DocumentSession
from apps.convu.renderers.buffer_view import BufferRenderer
from apps.convu.renderers.hex_view import toggle


def test_buffer_view(tmp_path):
    p = tmp_path / "long.py"
    original = b"pass\n" * 100
    p.write_bytes(original)
    doc = DocumentSession.open(p)
    renderer = BufferRenderer()
    view = renderer.attach(doc, None)
    assert view.source is doc.source
    view.goto_offset(40)
    buf = doc.promote()
    renderer.attach(doc, None)
    assert view.visible_range()[0] == 40
    assert view.key_capture(view, "f", None) is None and not view.follow
    view.selection = view.match = (1, 4)
    buf.edit(0, 5, b"\xff\0\x1b[0m")
    assert view.match is view.selection is None
    toggle(doc)
    assert view.hex and view.source.read(0, 3) == b"\xff\0\x1b"
    buf.edit(1, buf.size - 1, b"")
    assert view.top == 0
    toggle(doc)
    renderer.release(doc)
    renderer.release(doc)
    assert doc.buffer is buf and not doc.listeners
    buf.undo()
    buf.undo()
    assert not doc.dirty and p.read_bytes() == original
    doc.close()


def test_hidden_view_refreshes_once_on_return():
    doc = DocumentSession.new()
    renderer = BufferRenderer()
    view = renderer.attach(doc, None)
    doc.state.mode = "editor"
    doc.buffer.edit(0, 0, b"hello")
    assert renderer.revision != doc.revision
    renderer.attach(doc, None)
    assert view.source.size == 5 and renderer.revision == doc.revision
    renderer.release(doc)
    doc.close(discard=True)


def test_borrowed_binary():
    doc = DocumentSession.from_source(BytesSource(b"\x00"), "archive")
    renderer = BufferRenderer()
    assert renderer.attach(doc, None).source is doc.source
    assert doc.view.hex and renderer.source is None
    doc.close()

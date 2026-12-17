from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness

from apps.convu.core.document import DocumentModel
from apps.convu.renderers import markdown


def document(text):
    return DocumentModel("demo.MD", BytesSource(text.encode()))


def test_preview_dialect_and_links():
    doc = document(
        "# Heading\n\n[local](#heading) [other](https://example.org)\n\n"
        "> **quote**\n\n- list\n\n| key | value |\n|---|---|\n| a | b |\n"
        "\n```python\nprint(42)"
    )
    assert markdown.recognized(doc)
    assert markdown.show(doc) is None
    app = App()
    view = app.add(doc.widget)
    view.w, view.h = 65, 23
    h = Harness(app)
    frame = h.frame()
    for token in ("Heading", "quote", "list", "value", "print(42)"):
        assert token in frame.text()
    assert view.links == ["#heading", "https://example.org"]
    messages = []
    app.toast = messages.append
    view.on_region("0", app)
    assert not messages
    view.on_region("1", app)
    assert messages == ["https://example.org"]
    palette = app.palette
    app.set_theme("ayu-light")
    next_frame = h.frame()
    assert "print(42)" in next_frame.text()
    assert app.palette is not palette
    doc.close()


def test_width_and_source_roundtrip():
    doc = document("# Repeat\n\n" + "word " * 100 + "\n\n# Repeat\n\n" + "body\n\n" * 40)
    doc.view.goto_offset(20)
    source_top = doc.view.top
    assert markdown.show(doc) is None
    app = App()
    view = app.add(doc.widget)
    h = Harness(app)
    h.frame()
    assert view.scroll_to_heading(1)
    before = view.top
    view.w = 23
    h.frame()
    assert view.top == view.headings[1][2] > before
    saved = view.top
    doc.state.mode = "source"
    assert doc.widget.top == source_top
    assert markdown.show(doc) is None
    assert doc.widget.top == saved
    doc.close()


def test_limit_and_binary_fallback():
    for size, accepted in [(markdown.PREVIEW_LIMIT, True), (markdown.PREVIEW_LIMIT + 1, False)]:
        doc = document("x\n" * (size // 2) + "x" * (size % 2))
        assert (markdown.show(doc) is None) == accepted
        assert (doc.widget is doc.view) != accepted
        doc.close()
    doc = document("\x00")
    assert not markdown.recognized(doc)
    assert markdown.show(doc)
    assert doc.widget is doc.view
    doc.close()


def test_growth_during_read(tmp_path, monkeypatch):
    p = tmp_path / "changing.md"
    p.write_bytes(b"hello")
    doc = DocumentModel(p)
    original = doc.source.read

    def grow(offset, count):
        monkeypatch.setattr(doc.source, "read", original)
        with p.open("ab") as stream:
            stream.write(b"!")
        return original(offset, count)

    monkeypatch.setattr(doc.source, "read", grow)
    assert "changed" in markdown.show(doc)
    assert doc.widget is doc.view
    doc.close()

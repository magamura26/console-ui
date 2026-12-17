import pytest

from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness

from apps.convu.core.document import DocumentModel
from apps.convu.renderers import plain, syntax


@pytest.mark.parametrize(
    "filename,lang", [("test.json", "json"), ("module.py", "python"), ("data.unknown", None)]
)
def test_language_selection(filename, lang):
    doc = DocumentModel(filename, BytesSource(b'{"a": 1}\n'))
    try:
        view = syntax.SyntaxRenderer().widget(doc)
        assert view.syntax == lang
        if lang:
            assert lang in syntax.languages()
            assert syntax.highlighter(doc) is not syntax.highlighter(doc)
        else:
            assert syntax.highlighter(doc) is None
        assert syntax.configure(doc, "python").syntax == "python"
        assert syntax.configure(doc, "unknown-grammar").syntax is None
        assert syntax.highlighter(doc) is None
    finally:
        doc.close()


def test_source_presentation():
    doc = DocumentModel(
        "test.py", BytesSource("first\nprint('界e\u0301')\t\t\x1b[31m\n".encode() + b"tail\n" * 30)
    )
    try:
        app = App(cols=80, rows=24)
        view = app.add(doc.view)
        view.y = 1
        view.goto_offset(6)
        view.set_wrap(False)
        view.hscroll = 1
        view.selection = (7, 9)
        plain.configure(doc, line_numbers=True, show_whitespace=True)
        assert view.syntax is None
        assert (view.top, view.hscroll, view.selection) == (6, 1, (7, 9))
        harness = Harness(app)
        before = harness.frame()
        assert "界" in before.text() and "·" in before.text()
        assert "\x1b" not in before.text()
        syntax.configure(doc)
        assert (view.top, view.hscroll) == (6, 1)
        app.set_theme("ayu-light")
        assert "界" in harness.frame().text()
    finally:
        doc.close()

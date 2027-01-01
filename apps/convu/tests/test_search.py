from unittest.mock import Mock

import pytest
from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness
from console_ui.widgets_ext import MarkdownView

from apps.convu.core.document import DocumentModel
from apps.convu.core.search import search, symbols
from apps.convu.renderers import navigation as nav


def document(data=b"first\nsecond\nthird\n", name="test.txt"):
    return DocumentModel(name, BytesSource(data))


def test_chunk_boundary_and_repetition():
    doc = document(b"a" * 65534 + b"needle needle")
    assert search(doc, "needle")
    assert doc.view.match == (65534, 65540)
    nav.repeat(Mock(), doc)
    assert doc.view.match == (65541, 65547)
    nav.repeat(Mock(), doc, True)
    assert doc.view.match == (65534, 65540)


def test_modes_and_case():
    doc = document()
    for invalid in ("", "re:", "hex:", "re:(", "hex:0"):
        assert not search(doc, invalid)
    assert search(doc, "hex:73 65")
    assert doc.view.match == (6, 8)
    nav.toggle_case(Mock(), doc)
    assert search(doc, "re:TH.RD")
    assert doc.view.match == (13, 18)
    assert search(doc, "missing")
    assert doc.view.message and not doc.view.match


def test_bookmarks_and_outline():
    app = Mock()
    doc = document(b"class A:\n    def run(self): pass\n" + b"\n" * 20, "a.py")
    assert symbols(doc) == [(1, "A"), (2, "run")]
    app.popup_list.return_value = 1
    nav.outline(app, doc)
    assert doc.view.top == 9
    nav.bookmark(app, doc)
    assert doc.state.bookmarks == [9]
    assert document().state.bookmarks == []
    app.popup_list.return_value = 0
    doc.view.home()
    nav.bookmarks(app, doc)
    assert doc.view.top == 9
    nav.bookmark(app, doc)
    assert not doc.state.bookmarks
    assert symbols(document(b"# One\n~~~\n## fake\n~~~\n", "a.md")) == [(1, "# One")]


@pytest.mark.parametrize("target", ["1", "70%", "0x0", "@90000", "-20", "invalid"])
def test_goto(target):
    doc, app = document(), Mock()
    app.input_box.return_value = target
    nav.goto(app, doc)
    assert 0 <= doc.view.top <= doc.view.size


def test_preview_and_source():
    app = Mock()
    doc = document(b"first\nsecond\n" + b"\n" * 20)
    doc.preview = MarkdownView(0, 0, 40, 4, "# A\nfirst\n\nsecond")
    doc.state.mode = "markdown"
    assert search(doc, "first")
    assert doc.preview.highlight.search("first")
    assert search(doc, "missing")
    assert not doc.preview.highlight.found
    assert not search(doc, "hex:00")
    app.input_box.return_value = "@6"
    nav.goto(app, doc)
    assert doc.widget is doc.view
    assert doc.view.top == 6


def test_incremental_cancel_and_stale_timer():
    doc, app = document(), App()
    callback = []
    app.call_later = lambda delay, fn, value: callback.append(lambda: fn(value)) or Mock()

    def modal(handle, draw):
        draw(app.screen)
        handle(("PASTE", "second"))
        callback[-1]()
        assert doc.view.match == (6, 12)
        return handle("ESCAPE")

    app.modal = modal
    nav.find(app, doc)
    assert doc.view.match is None and doc.view.top == 0
    assert doc.state.query == ""
    doc.close()
    callback[-1]()
    assert not doc.view.match


def test_the_field_says_what_is_wrong_with_a_pattern():
    """Two rows below the field: the mark and the message. Enter stays."""
    app, doc = App(cols=60, rows=12), document("tea\nár 13\n".encode())
    app.add(doc.view)
    app.key_capture = lambda app, key: nav.find(app, doc) if key == "F7" else key
    frames = Harness(app, size=(60, 12)).run(
        [["F7"]] + [[k] for k in "re:ár (\\d+"] + [["ENTER"], ["F1"], ["ESCAPE"], [")"], ["ENTER"], []])
    wrong = frames[-8]
    assert "( without its ) (character 4)" in wrong.row(11)
    assert wrong.row(9).index("(\\d+") == wrong.row(10).index("▲")
    assert frames[-7].text() == wrong.text()                # Enter
    assert frames[-6].find("a number")                      # F1
    assert "F1" in frames[-4].row(11)                       # and right again
    assert doc.state.query == "re:ár (\\d+)"
    assert doc.view.match == (4, 10)

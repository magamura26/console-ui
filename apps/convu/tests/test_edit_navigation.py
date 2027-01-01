from unittest.mock import Mock

import pytest

from console_ui.app import App
from console_ui.testing import Harness
from console_ui.widgets_edit import EditorView

from apps.convu.core.session import DocumentSession
from apps.convu.renderers import edit_navigation
from apps.convu.renderers.edit_navigation import EditNavigation, invoke


@pytest.fixture(autouse=True)
def answers(monkeypatch):
    """``app.input_box`` answers for the box of the search too."""
    monkeypatch.setattr(edit_navigation, "search_box",
                        lambda app, title, prompt, value="", encoding="":
                        app.input_box(title, prompt, value=value))


@pytest.fixture
def mounted():
    doc = DocumentSession.new()
    editor = EditorView(0, 0, 60, 12, buffer=doc.buffer)
    try:
        yield Mock(), doc, editor
    finally:
        editor.close()
        doc.close(discard=True)


def load(editor, text):
    editor.insert_text(text)
    editor.goto_offset(0)


def test_find_repeat_and_case(mounted):
    app, doc, editor = mounted
    load(editor, "🍵 Tea tea\n")
    app.input_box.return_value = "tea"
    invoke("case", *mounted)
    assert invoke("find", *mounted)
    assert editor.selection() == (5, 8)
    assert invoke("next", *mounted)
    assert editor.selection() == (9, 12)
    assert invoke("previous", *mounted)
    assert editor.selection() == (5, 8)
    invoke("previous", *mounted)
    assert "not found" in editor.message
    app.input_box.return_value = None
    assert not invoke("find", *mounted)
    assert doc.state.query == "tea"
    assert not invoke("find", app, DocumentSession.new(), editor)


def test_regex_replace_unicode_and_undo(mounted):
    app, doc, editor = mounted
    load(editor, "ár 13 ár 35")
    before = doc.buffer.undo_depth
    app.input_box.side_effect = [r"re:(ár) (?P<n>\d+)", r"\g<n> \1"]
    assert invoke("replace_all", *mounted)
    assert editor.text(0, editor.size) == "13 ár 35 ár"
    assert "2" in app.toast.call_args.args[0]
    assert doc.buffer.undo_depth == before + 1
    editor.undo()
    assert editor.text(0, editor.size) == "ár 13 ár 35"


@pytest.mark.parametrize(
    "query, replacement",
    [
        ("re:(", "x"),
        ("re:", "x"),
        ("re:(.)", r"\3"),
        ("re:(.)", r"\g<missing>"),
        ("hex:61", "x"),
        ("a", None),
        (None, None),
    ],
)
def test_invalid_or_cancelled(mounted, query, replacement):
    app, doc, editor = mounted
    load(editor, "aaa")
    app.input_box.side_effect = [query, replacement]
    revision = doc.revision
    assert not invoke("replace_all", *mounted)
    assert doc.revision == revision and not doc.state.query


def test_zero_width_and_hex(mounted):
    app, doc, editor = mounted
    load(editor, "abc")
    app.input_box.side_effect = ["re:(?=a)", "x", "hex:61"]
    version = doc.revision
    assert invoke("replace_all", *mounted)
    assert "not found" in editor.message
    assert invoke("find", *mounted)
    assert editor.selection() == (0, 1)
    assert doc.revision == version


def test_replace_next(mounted):
    app, doc, editor = mounted
    load(editor, "cat cat")
    app.input_box.side_effect = ["cat", "fox", "cat", "fox"]
    assert invoke("replace", *mounted)
    assert editor.selection() == (0, 3)
    assert invoke("replace", *mounted)
    assert editor.text(0, editor.size) == "fox cat"
    assert editor.selection() == (4, 7)


def test_goto_outline_and_bookmarks(mounted):
    app, doc, editor = mounted
    editor.set_syntax("python")
    load(editor, "# one\ndef foo(): pass")
    app.popup_list.return_value = 0
    assert invoke("outline", *mounted)
    assert editor.cursor == 6
    assert invoke("mark", *mounted)
    app.input_box.return_value = "1:2"
    assert invoke("goto", *mounted)
    assert editor.cursor == 1
    assert invoke("marks", *mounted)
    assert editor.cursor == 6
    editor.insert_text("# ")
    assert not doc.state.bookmarks
    assert not invoke("outline", *mounted)


def test_cancel_active_job(mounted):
    _, doc, editor = mounted
    load(editor, "word " * 30000)
    app = App()
    app.add(editor)
    editor.slice_budget = 0
    Harness(app).run([[]], max_ticks=0)
    app.input_box = Mock(side_effect=["word", "another"])
    orig = doc.revision
    navigation = EditNavigation(editor)
    assert navigation.invoke("replace_all", app, doc)
    assert editor.busy == "replace"
    navigation.release(doc)
    assert not editor.busy and doc.revision == orig

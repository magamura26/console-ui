from types import SimpleNamespace

import pytest
from console_ui.app import App
from console_ui.testing import Harness
from console_ui.widgets import place
from console_ui.widgets_edit import EditorView

from apps.convu.core.host import DocumentHost
from apps.convu.core.session import DocumentSession
from apps.convu.renderers.live_preview import LivePreview
from apps.convu.renderers import markdown


class Timer:
    cancelled = False

    def __init__(self, fn):
        self.fire = fn

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def mount():
    mounted = []

    def create(doc, encoding="utf-8"):
        app = App()
        timers = []

        def later(delay, fn):
            assert delay == 0.180
            timers.append(Timer(fn))
            return timers[-1]

        app.call_later = later
        editor = EditorView(0, 1, 80, 14, buffer=doc.buffer, encoding=encoding)
        live = LivePreview(editor)
        mounted.append((doc, editor, live))
        split = app.add(live.attach(doc, DocumentHost(app)))
        return SimpleNamespace(
            app=app,
            editor=editor,
            live=live,
            split=split,
            timers=timers,
            preview=live.preview,
            harness=Harness(app, (120, 25)),
        )

    yield create
    for doc, editor, live in mounted:
        live.release(doc)
        editor.close()
        doc.close(discard=True)


def test_current_buffer_undo_and_stale_timers(mount, tmp_path):
    p = tmp_path / "draft.md"
    original = b"\xef\xbb\xbf# Old\n"
    p.write_bytes(original)
    doc = DocumentSession.open(p, editable=True)
    s = mount(doc)
    assert s.preview.text == "# Old\n"
    doc.buffer.edit(5, 3, b"New")
    assert s.preview.text == "# Old\n"
    first = s.timers[-1]
    doc.buffer.undo()
    assert first.cancelled
    s.timers[-1].fire()
    first.fire()
    assert s.preview.text == "# Old\n"
    doc.buffer.redo()
    s.timers[-1].fire()
    assert s.preview.text == "# New\n"
    assert markdown.show(doc) is None
    assert doc.preview.text == s.preview.text
    assert p.read_bytes() == original


def test_reflow_cancellation_and_narrow_view(mount):
    doc = DocumentSession.new()
    doc.view.set_syntax("markdown")
    s = mount(doc)
    doc.buffer.edit(0, 0, b"# Title\n\n```python\nprint(123)\n```")
    s.editor.select_all()
    selection = s.editor.selection()
    first = s.timers[-1]
    s.split.set_ratio(0.4)
    ratio = s.split.ratio
    assert first.cancelled
    first.fire()
    assert not s.preview.text
    s.timers[-1].fire()
    assert "print(123)" in s.harness.frame().text()
    focus = s.app.focused()
    s.app.set_theme("ayu-light")
    assert "print(123)" in s.harness.frame().text()
    assert s.editor.selection() == selection and s.app.focused() is focus
    place(s.split, 0, 1, 40, 10)
    assert s.split.children() == (s.editor,)
    assert s.live.toggle_narrow()
    assert s.split.children() == (s.preview,)
    assert "Title" in s.harness.frame().text()
    place(s.split, 0, 1, 72, 10)
    assert s.split.children() == (s.editor, s.preview)
    assert s.split.ratio == ratio
    assert s.editor.selection() == selection


def test_suspension_resume_and_close(mount):
    doc = DocumentSession.new("x.md")
    s = mount(doc)
    doc.buffer.edit(0, 0, b"Hi")
    s.live.suspend()
    doc.buffer.edit(2, 0, b"!")
    assert len(s.timers) == 1 and s.timers[0].cancelled
    s.timers[0].fire()
    assert s.preview.text == ""
    s.live.resume()
    assert s.preview.text == "Hi!"
    doc.buffer.edit(0, 0, b"late")
    s.live.release(doc)
    doc.close(discard=True)
    assert s.timers[-1].cancelled
    s.timers[-1].fire()
    assert s.preview.text == "Hi!"


def test_independent_scroll_duplicate_heading_and_width(mount):
    doc = DocumentSession.new("draft.md")
    content = b"# Same\n\n" + b"word " * 120 + b"\n\n# Same\n\n" + b"body\n\n" * 60
    doc.buffer.edit(0, 0, content)
    s = mount(doc)
    s.harness.frame()
    assert s.preview.scroll_to_heading(1)
    editor_top = s.editor.top
    s.app.mouse_at = (65, 5)
    assert s.split.on_wheel(1, s.app)
    offset = s.preview.top - s.preview.headings[1][2]
    assert offset > 0 and s.editor.top == editor_top
    doc.buffer.edit(0, 0, b"# Earlier\n\n")
    s.timers[-1].fire()
    assert s.preview.top == s.preview.headings[2][2] + offset
    s.split.set_ratio(0.65)
    s.harness.frame()
    assert s.preview.top == s.preview.headings[2][2] + offset


def test_limit_and_encoding(mount):
    doc = DocumentSession.new("x.md")
    s = mount(doc, "latin-1")
    doc.buffer.edit(0, 0, b"x" * (markdown.PREVIEW_LIMIT + 1))
    s.timers[-1].fire()
    assert s.live.paused and "2 MiB" in s.preview.text
    doc.buffer.edit(0, doc.buffer.size, b"# caf\xe9\n\n| bad |\n\n```\n\x1b[2J")
    s.timers[-1].fire()
    assert not s.live.paused
    assert "caf\xe9" in s.harness.frame().text()
    assert "\x1b" not in s.preview.text


def test_preview_follows_the_editor_cursor(mount):
    doc = DocumentSession.new("draft.md")
    text = b"".join(b"# H%d\n\npara %d\n\n" % (i, i) for i in range(60))
    doc.buffer.edit(0, 0, text)
    s = mount(doc)
    s.harness.frame()
    inset = s.preview.frame_inset()[1]
    for n in (40, 1, 24):
        s.editor.goto_offset(text.index(b"# H%d\n" % n))
        frame = s.harness.frame().text().splitlines()
        row = s.editor.cursor_row()
        assert row is not None
        y = s.preview.y + inset + row
        shown = frame[y][s.preview.x:s.preview.x + s.preview.w]
        assert ("H%d " % n) in shown + " "
    # a wheel scroll of the preview stays until the cursor moves
    s.app.mouse_at = (s.preview.x + 2, s.preview.y + 2)
    top = s.preview.top
    assert s.split.on_wheel(1, s.app)
    s.harness.frame()
    assert s.preview.top != top
    moved = s.preview.top
    s.harness.frame()
    assert s.preview.top == moved
    s.editor.goto_offset(text.index(b"# H30\n"))
    s.harness.frame()
    assert s.preview.top != moved


def test_preview_follows_lazily(mount):
    doc = DocumentSession.new("draft.md")
    text = b"".join(b"# H%d\n\npara %d\n\n" % (i, i) for i in range(60))
    doc.buffer.edit(0, 0, text)
    s = mount(doc)
    s.editor.goto_offset(0)
    s.harness.frame()
    assert s.preview.top == 0
    vis = s.preview.frame_inset()[3]
    margin = max(1, int(vis * s.live.follow_margin))

    def pos():
        line = s.editor.position()[0]
        return s.preview.row_of_line(line - 1) - s.preview.top

    # small moves in the middle of the preview leave it still
    for _ in range(4):
        s.editor.on_key("DOWN", s.app)
        s.harness.frame()
    assert s.preview.top == 0 and margin <= pos() <= vis - 1 - margin
    # walking down: once the line reaches the bottom zone the preview
    # scrolls just enough to keep it at the edge of that zone
    tops = []
    for _ in range(40):
        s.editor.on_key("DOWN", s.app)
        s.harness.frame()
        assert 0 <= pos() <= vis - 1
        tops.append(s.preview.top)
    assert tops[-1] > 0
    assert all(b - a <= 4 for a, b in zip(tops, tops[1:]))
    # a page key takes the line off the preview: it lines up with the editor
    s.editor.goto_offset(0)
    s.harness.frame()
    before = s.editor.position()[0]
    s.editor.on_key("PGDN", s.app)
    s.harness.frame()
    assert s.editor.position()[0] > before
    assert pos() == s.editor.cursor_row()

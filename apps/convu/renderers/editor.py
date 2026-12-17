"""Editable presentation of a promoted session, independent of the CLI."""

from dataclasses import dataclass

from console_ui.widgets_edit import EditorView

from ..core.renderer_base import BaseRenderer


def read_only_reason(doc):
    """Return a displayable reason, or None when editing is available."""
    if doc.closed:
        return "Document is closed."
    if doc.can_edit:
        return None
    if doc.virtual:
        return "Read-only archive member or supplied source."
    if doc.binary:
        return "Read-only binary data or unsupported text encoding."
    return "Read-only file. Check write permissions."


@dataclass
class _Preferences:
    tab_size: int
    indent_size: int
    use_tabs: bool
    overwrite: bool


class _Editor(EditorView):
    insert_caret = "underline"  # small caret for INS, block for OVR
    trail = True                # a fading trail on cursor jumps

    def status_text(self):
        left, right = super().status_text()
        prefix = "EDIT *" if self.modified else "EDIT"
        return f"{prefix}  {left}", right


class EditorRenderer(BaseRenderer):
    """Own one EditorView, borrowing its session's buffer and undo history.

    The pane finishes cancellable promotion before attaching. The session is
    already listening to EditBuffer, so do not count edits again in on_change.
    F2 delegates to the host's save coordinator if one has been supplied.
    """

    def __init__(self, on_save=None):
        self.on_save = on_save
        self.editor = None

    def widget(self, doc):
        if self.editor is None or self.editor.buffer is not doc.buffer:
            raise RuntimeError("Editor is not attached to this document")
        return self.editor

    def attach(self, doc, host):
        reason = read_only_reason(doc)
        if reason:
            raise PermissionError(reason)
        if doc.buffer is None:
            raise RuntimeError("Finish document promotion before editing")
        if self.editor is not None:
            return self.widget(doc)
        prefs = getattr(doc, "editor_preferences", None)
        self.editor = _Editor(
            0,
            0,
            40,
            10,
            buffer=doc.buffer,
            path=doc.path,
            title=doc.name,
            encoding=doc.view.encoding,
            syntax=doc.view.syntax,
            on_save=self.on_save,
            tab_size=prefs.tab_size if prefs else doc.view.tab_size,
            indent_size=prefs.indent_size if prefs else 4,
            use_tabs=prefs.use_tabs if prefs else None,
        )
        if prefs:
            self.editor.overwrite = prefs.overwrite
            self.restore(doc)
        elif not doc.buffer.version and doc.buffer.cursor == self.editor.bom:
            # A wrapped viewer can begin mid-line. EditorView resolves the
            # byte anchor to a character boundary, including UTF-8 and BOM.
            start = doc.view.visible_range()[0]
            pan = doc.view.hscroll if not doc.view.hex else 0
            if start or pan:
                self.editor.goto_offset(start, col=pan or None)
            if not doc.view.hex:
                # top is the physical line anchor even when its first
                # visible wrapped row begins at a later byte.
                self.editor.top = max(self.editor.bom, doc.view.top)
                self.editor.hscroll = max(self.editor.hscroll, pan)
        return self.editor

    def set_syntax(self, doc, language):
        """Pass 'auto', a language name, or None for plain text."""
        editor = self.widget(doc)
        editor.set_syntax(language)
        doc.view.set_syntax(language)
        doc.state.syntax = language
        editor.invalidate()

    def capture(self, doc):
        editor = self.widget(doc)
        doc.state.editor_top = editor.top
        doc.state.editor_pan = editor.hscroll
        doc.editor_preferences = _Preferences(
            editor.tab_size, editor.indent_size, editor.use_tabs, editor.overwrite
        )
        if doc.view.encoding != editor.encoding:
            doc.view.set_encoding(editor.encoding)
        doc.state.encoding = editor.encoding

    def restore(self, doc):
        editor = self.widget(doc)
        # EditBuffer already holds the byte cursor, selection anchor and
        # block mode. goto_offset here would collapse an existing selection.
        editor.top = max(editor.bom, min(editor.size, doc.state.editor_top))
        editor.hscroll = max(0, doc.state.editor_pan)

    def invalidate(self, doc):
        self.widget(doc).invalidate()

    def release(self, doc):
        if self.editor is not None:
            self.capture(doc)
            self.editor.close()
            self.editor = None

"""Editor-only navigation. The host chooses accelerators and the active editor.

Use the framework's sliced byte searches and replacement jobs. They skip
zero-length matches and use Python bytes templates for regex replacement.
"""

import re
from types import SimpleNamespace

from console_ui.searchbox import search_box

from ..core.document import safe
from ..core.renderer_base import BaseRenderer
from ..core.search import search_args, symbols
from .navigation import toggle_case


class EditNavigation(BaseRenderer):
    """Borrow the mounted editor. Its pane owns its lifetime and pending jobs."""

    def __init__(self, editor):
        self.editor = editor

    def widget(self, doc):
        return self.editor

    def capture(self, doc):
        doc.state.editor_top = self.editor.top
        doc.state.editor_pan = self.editor.hscroll

    def restore(self, doc):
        self.editor.top = doc.state.editor_top
        self.editor.hscroll = doc.state.editor_pan

    def invalidate(self, doc):
        self.editor.invalidate()

    def release(self, doc):
        if self.editor.busy in ("count", "search", "replace"):
            self.editor.cancel(quiet=True)

    def invoke(self, name, app, doc):
        editor = self.editor
        if (
            doc.closed
            or editor is None
            or doc.buffer is None
            or editor.buffer is not doc.buffer
            or editor.busy in ("save", "replace")
        ):
            return False
        if name == "case":
            toggle_case(app, doc)
        elif name in ("find", "next", "previous", "replace", "replace_all"):
            return self.prompt(name, app, doc)
        elif name == "goto":
            target = app.input_box("Go to", "Line, line:column, 50%, 0x1F00 or @8000")
            if not target:
                return False
            if not editor.goto(target):
                app.toast(safe(editor.message or "Invalid location"), "warning")
                return False
        elif name == "outline":
            # symbols() limits the read to 512 KiB and at most 500 entries.
            # Use the editor's active language for untitled and overridden files.
            ext = {"python": "py", "markdown": "md"}.get((editor.syntax or "").lower())
            source = SimpleNamespace(
                name="outline." + ext if ext else doc.name, source=doc.buffer, view=editor
            )
            entries = symbols(source)
            if not entries:
                app.toast("No outline available")
                return False
            labels = [f"{line:5}  {title}" for line, title in entries]
            i = app.popup_list(2, 1, None, labels)
            return i is not None and editor.goto_line(entries[i][0])
        elif name == "mark":
            marks = doc.state.bookmarks
            if editor.cursor in marks:
                marks.remove(editor.cursor)
                app.toast("Bookmark removed")
            else:
                marks.append(editor.cursor)
                marks.sort()
                app.toast(f"Bookmarked byte {editor.cursor}")
        elif name == "marks":
            marks = doc.state.bookmarks
            if not marks:
                app.toast("No bookmarks in this file")
                return False
            i = app.popup_list(2, 1, None, [f"@{n}   0x{n:X}" for n in marks])
            return i is not None and editor.goto_offset(marks[i])
        else:
            return False
        return True

    def prompt(self, name, app, doc):
        editor = self.editor
        replacing = name in ("replace", "replace_all")
        query = doc.state.query
        if replacing and (editor.read_only or not doc.can_edit):
            app.toast("Read-only document", "warning")
            return False
        if name not in ("next", "previous") or not query:
            title = {"replace": "Replace next", "replace_all": "Replace all"}.get(name, "Find")
            prompt = "Text or re:pattern" if replacing else "Text, re:pattern or hex:bytes"
            query = search_box(app, title, prompt, value=query, encoding=editor.encoding)
        if query is None:
            return False
        mode, term = search_args(query)
        if not term or (replacing and mode == "hex"):
            app.toast("Hex searches are read-only" if term else "Enter a search term", "warning")
            return False
        options = dict(mode=mode, ignore_case=doc.state.ignore_case)
        try:
            if replacing:
                repl = app.input_box(title, "Replace with", value=getattr(doc, "replacement", ""))
                if repl is None:
                    return False
                if mode == "regex":
                    # Check even missing named groups before an asynchronous
                    # match.expand() can raise from the framework timer.
                    flags = re.MULTILINE | (re.IGNORECASE if doc.state.ignore_case else 0)
                    rx = re.compile(term.encode(editor.encoding), flags)
                    rx.sub(repl.encode(editor.encoding), b"", count=1)
                if name == "replace_all":
                    started = editor.replace_all(term, repl, on_done=_report(app, doc), **options)
                else:
                    before = doc.revision
                    started = editor.replace_next(term, repl, **options)
                    if doc.revision != before:
                        app.toast("Replaced 1 match")
                if started:
                    doc.replacement = repl
            else:
                started = editor.search(term, backwards=name == "previous", **options)
        except (ValueError, re.error, IndexError, OverflowError, RecursionError) as exc:
            app.toast(safe(exc), "warning")
            return False
        if not started:
            app.toast(safe(editor.message or "Invalid search"), "warning")
            return False
        doc.state.query = query
        return True


def _report(app, doc):
    def done(editor, count):
        if not doc.closed and editor.buffer is doc.buffer:
            app.toast(safe(editor.message or f"Replaced {count} matches"))

    return done


def invoke(name, app, doc, editor):
    return EditNavigation(editor).invoke(name, app, doc)

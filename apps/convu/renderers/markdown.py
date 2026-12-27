"""ConsoleUI Markdown preview.

Images are links with alt text. HTML is literal except for comments and
line breaks. Footnotes, definition lists and lazy quotes have no special
layout. The source viewer remains available for the original text.
"""

from console_ui.widgets_ext import MarkdownView

from ..core.document import RELEASED, safe, trouble
from ..core.renderer_base import BaseRenderer

PREVIEW_LIMIT = 2 * 1024 * 1024
SUFFIXES = (".md", ".markdown", ".mkd", ".mdown", ".mdx")


def recognized(doc):
    return (
        not doc.binary
        and doc.view.syntax == "markdown"
        and (
            getattr(doc, "untitled", False)
            or doc.name.lower().endswith(SUFFIXES)
        )
    )


def _read(doc, encoding=None):
    source = getattr(doc, "buffer", None)
    if source is None:
        if doc.partial:
            raise ValueError(RELEASED)
        source = doc.source
        source.refresh()
    size = source.size
    if size > PREVIEW_LIMIT:
        raise ValueError("Markdown preview limited to 2 MiB. Showing source.")
    data = bytearray()
    while len(data) < size:
        chunk = source.read(len(data), min(65536, size - len(data)))
        if chunk is None:
            raise ValueError(trouble(source) or "File is not fully available yet.")
        if (
            not isinstance(chunk, (bytes, bytearray, memoryview))
            or not chunk
            or source.size != size
            or len(data) + len(chunk) > size
        ):
            raise ValueError("File changed during preview. Reload to try again.")
        data.extend(chunk)
    if b"\0" in data:
        raise ValueError("Binary content. Use Hex or Source.")
    encoding = encoding or doc.view.encoding
    text = data.decode("utf-8-sig" if encoding == "utf-8" else encoding)
    return text.translate(_CONTROLS)


_CONTROLS = {code: "\ufffd" for code in (*range(32), *range(127, 160)) if code not in (9, 10, 13)}


def _destination(url, app):
    app.toast(safe(url))


class Preview(MarkdownView):
    """Keep the current section on screen when the width changes."""

    last_width = None

    def anchor(self):
        """Track the occurrence of a heading, even when earlier sections move."""
        occurrences = {}
        found = None
        for _, name, row in self.headings:
            if row > self.top:
                break
            occurrences[name] = occurrences.get(name, 0) + 1
            found = (name, occurrences[name], self.top - row)
        return self.top, found

    def replace(self, text, anchor):
        self.set_text(text)
        self.last_width = None
        top, section = anchor
        if not top and not section:
            return
        self.scroll_to(top)  # Recompute the heading table and clamp the fallback.
        self.last_width = self.w
        if section:
            label, occurrence, offset = section
            for _, name, row in self.headings:
                if name == label:
                    occurrence -= 1
                    if occurrence == 0:
                        self.scroll_to(row + offset)
                        break

    def draw(self, scr, t, app, focused):
        if self.last_width is not None and self.w != self.last_width:
            for index in reversed(range(len(self.headings))):
                row = self.headings[index][2]
                if row <= self.top:
                    offset = self.top - row
                    # Indices distinguish headings with identical labels.
                    if self.scroll_to_heading(index):
                        self.scroll_to(self.headings[index][2] + offset)
                    break
        self.last_width = self.w
        super().draw(scr, t, app, focused)


class MarkdownRenderer(BaseRenderer):
    def widget(self, doc):
        text = _read(doc)
        if doc.preview is None:
            v = doc.view
            doc.preview = Preview(
                v.x, v.y, v.w, v.h, text, title=doc.name, on_link=_destination, code_highlight=True
            )
            self.restore(doc)
        elif doc.preview.text != text:
            self.capture(doc)
            doc.preview.set_text(text)
            self.restore(doc)
        return doc.preview

    def capture(self, doc):
        doc.state.preview_top = doc.preview.top

    def restore(self, doc):
        doc.preview.top = doc.state.preview_top

    def release(self, doc):
        if doc.preview is not None:
            self.capture(doc)
            doc.preview = None


def show(doc):
    """Return a displayable error on fallback, otherwise activate preview."""
    if not recognized(doc):
        return "Choose a Markdown document to preview."
    try:
        MarkdownRenderer().widget(doc)
    except (ValueError, OSError) as exc:
        doc.state.mode = "hex" if doc.view.hex else "source"
        return safe(exc)
    doc.view.cancel(quiet=True)
    doc.state.mode = "markdown"

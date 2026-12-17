"""Use the document's paged viewer for source text in every language."""

from ..core.renderer_base import BaseRenderer


class PlainRenderer(BaseRenderer):
    def widget(self, doc):
        return configure(doc)


def configure(doc, *, line_numbers=None, show_whitespace=None):
    view = doc.view
    view.set_hex(False)
    view.set_syntax(None)
    doc.state.mode = "source"
    if line_numbers is not None:
        view.line_numbers = line_numbers
    if show_whitespace is not None:
        view.show_whitespace = show_whitespace
    return view

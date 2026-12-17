"""ConsoleUI language selection for source and diff views."""

from console_ui import syntax

from ..core.renderer_base import BaseRenderer


class SyntaxRenderer(BaseRenderer):
    def __init__(self, language="auto"):
        self.language = language

    def widget(self, doc):
        return configure(doc, self.language)


def languages():
    return syntax.languages()


def configure(doc, language="auto"):
    """Use None for plain text. A broken user grammar must not block reading."""
    view = doc.view
    view.set_hex(False)
    doc.state.mode = "source"
    try:
        view.set_syntax(language)
    except (OSError, ValueError, TypeError, KeyError):
        view.set_syntax(None)
        view.message = "Language unavailable. Showing plain text."
    return view


def highlighter(doc):
    """Return a fresh stateful highlighter per diff side, honoring overrides."""
    if doc.view.syntax is None:
        return None
    try:
        return syntax.for_file(name=doc.view.syntax)
    except (OSError, ValueError, TypeError, KeyError):
        return None

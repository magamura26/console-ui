"""
syntax.py: syntax highlighting, in an editor and in Markdown.

A list of every language ``console_ui.syntax`` knows, an editable
``TextArea`` with a line-number gutter whose ``highlighter`` follows the
picked language (each language opens with a short sample; what you type in
it is kept while you look at the others), and a ``MarkdownView`` whose
fenced code blocks are coloured by the same engine. The colours are the
syntax roles of the app's theme: change the theme with the menu and both
views follow. A status line names the language, the line count and the
tokenizer in use (the Rust kernel when the build has it, else Python).

Nothing here is specific to the page: a ``TextView`` takes the same
``highlighter=`` and ``line_numbers=``, and ``syntax.Highlighter`` is the
one object a widget needs.
"""
from console_ui import i18n, syntax
from console_ui.widgets import ListBox
from console_ui.widgets_ext import MarkdownView
from console_ui.widgets_input import TextArea
from console_ui.widgets_layout import Flex, Grid

from demo.features._syntax_samples import sample
from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["SyntaxPage", "PAGE", "DEFAULT", "engine_name"]

#: The language the page opens with when the library has it.
DEFAULT = "python"


def engine_name():
    """``"rust"`` when the tokenizer kernel is in use, else ``"python"``."""
    try:
        from console_ui.syntax import _rust
        return "rust" if _rust.enabled() else "python"
    except Exception:  # noqa: BLE001 - a status line must never break the page
        return "python"


class SyntaxPage(DemoPage):
    """The language list, the editor and the Markdown view; see the module text."""

    title = "@demo.syntax.title"
    help = "@demo.syntax.help"
    min_size = (64, 20)

    app = None
    names = ()
    langs = editor = md = status = None

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.names = syntax.languages()
        if self.state.get("lang") not in self.names:
            self.state["lang"] = DEFAULT if DEFAULT in self.names else self.names[0]
        self.state.setdefault("texts", {})
        name = self.state["lang"]

        self.langs = ListBox(0, 0, list(self.names), self.names.index(name), w=18, h=8,
                             on_select=self._pick)
        self.langs.frame = "none"
        self.langs.tooltip = t("demo.syntax.tip.lang")
        picker = Flex(orientation="v", frame="box", title=t("demo.syntax.lang"),
                      children=[self.langs])

        self.editor = TextArea(0, 0, w=40, h=10, text=self._text(name), wrap=False,
                               line_numbers=True, on_change=self._edited)
        self.editor.tooltip = t("demo.syntax.tip.edit")
        self.editor.highlighter = syntax.Highlighter(name, app=app)

        self.md = MarkdownView(0, 0, 40, 10, text=self.markdown(), title=t("demo.syntax.md.title"))

        self.status = Line(role="accent")
        hint = Line(t("demo.syntax.hint"), role="textMuted")
        self._status()
        root = Grid(fill=True, pad=(0, 1), gap=(0, 1),
                    columns=[20, "1fr"], rows=[1, "1fr", "1fr", 1],
                    children=[self.status, picker, self.editor, self.md, hint],
                    cells=[[0, 0, 1, 2], [1, 0, 2, 1], [1, 1], [2, 1], [3, 0, 1, 2]],
                    variants=[(124, 0, {"columns": [20, "1fr", "1fr"], "rows": [1, "1fr", 1],
                                        "cells": [[0, 0, 1, 3], [1, 0], [1, 1], [1, 2],
                                                  [2, 0, 1, 3]]})])
        return [Backdrop(), root]

    # ---- the texts ----------------------------------------------------------
    def _text(self, name):
        """What the editor shows for ``name``: the person's edit, else the sample."""
        return self.state["texts"].get(name, sample(name))

    @staticmethod
    def markdown():
        """The Markdown document: prose from the string table, three fences."""
        t = i18n.t
        return "\n".join([
            "# " + t("demo.syntax.md.head"), "", t("demo.syntax.md.intro"), "",
            t("demo.syntax.md.cap.python"), "",
            "```python", "def greet(name):", '    return f"Hello, {name}!"', "```", "",
            t("demo.syntax.md.cap.json"), "",
            "```json", '{"ok": true, "items": [1, 2.5, null]}', "```", "",
            t("demo.syntax.md.cap.bash"), "",
            "```bash", 'for f in *.txt; do wc -l "$f"; done', "```", "",
            t("demo.syntax.md.outro"), ""])

    # ---- reacting -----------------------------------------------------------
    def _pick(self, index, app):
        """A language was chosen: keep the edit, show the next text, colour it."""
        if not 0 <= index < len(self.names):
            return
        name = self.names[index]
        if name == self.state["lang"]:
            return
        self.state["texts"][self.state["lang"]] = self.editor.text
        self.state["lang"] = name
        # a new highlighter, then the text: set_text tells it everything changed
        self.editor.highlighter = syntax.Highlighter(name, app=app)
        self.editor.set_text(self._text(name))
        self._status()
        app.invalidate()

    def _edited(self, text, app):
        self.state["texts"][self.state["lang"]] = text
        self._status()

    def _status(self):
        t = i18n.t
        name = self.state["lang"]
        engine = t("demo.syntax.engine." + engine_name())
        n = len(self.editor.lines)
        self.status.set_text(t("demo.syntax.status", lang=name,
                               lines=i18n.plural("demo.syntax.lines", n), engine=engine))


PAGE = PageInfo("syntax", order=85, title="@demo.syntax.title", blurb="@demo.syntax.blurb",
                factory=SyntaxPage,
                tags=("syntax", "highlight", "colour", "textarea", "markdown", "code",
                      "line numbers", "themes"))

"""Per-document search and bounded source outlines."""

import ast
import re

from .document import safe


def search_args(text):
    for prefix, mode in (("hex:", "hex"), ("re:", "regex")):
        if text.startswith(prefix):
            return mode, text[len(prefix) :]
    return "text", text


class _Literal:
    """Track hits during MarkdownView's own row scan without a second pass."""

    def __init__(self, term, ignore_case):
        self.pattern = re.compile(re.escape(term), re.I if ignore_case else 0)
        self.found = False

    def search(self, text):
        hit = self.pattern.search(text)
        if hit:
            self.found = True
        return hit

    def finditer(self, text):
        return self.pattern.finditer(text)


def search(doc, text, backwards=False, repeat=False):
    """Run a query on the active widget. Caller handles preview/source changes."""
    mode, term = search_args(text)
    if doc.closed or not term:
        return False
    if doc.widget is not doc.view:
        if mode != "text":
            return False
        doc.preview.highlight = _Literal(term, doc.state.ignore_case)
        (doc.preview.find_prev if backwards else doc.preview.find_next)()
    else:
        view = doc.view
        view.cancel(quiet=True)
        if not repeat:
            view.match = None
        if not view.search(term, mode=mode, backwards=backwards, ignore_case=doc.state.ignore_case):
            return False
    doc.state.query = text
    return True


def symbols(doc):
    """Return one-based source lines and labels for bounded Python and Markdown."""
    source = getattr(doc, "buffer", None) or doc.source
    ext = doc.name.lower().rsplit(".", 1)[-1]
    if ext not in ("py", "pyw", "md", "markdown") or source.size > 512 * 1024:
        return []
    data = source.read(0, source.size) or b""
    text = data.decode(doc.view.encoding, "replace").lstrip("\ufeff")
    if ext in ("py", "pyw"):
        try:
            tree = ast.parse(text)
        except (ValueError, SyntaxError, RecursionError):
            return []
        kinds = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        return sorted((n.lineno, n.name) for n in ast.walk(tree) if isinstance(n, kinds))[:500]
    result = []
    fence = None
    for i, line in enumerate(text.splitlines(), 1):
        block = re.match(r" {0,3}(\x60{3,}|~{3,})", line)
        if block:
            if not fence:
                fence = block[1]
            elif block[1].startswith(fence) and not line[block.end() :].strip():
                fence = None
        elif not fence and re.match(r" {0,3}#{1,6}\s", line):
            result.append((i, safe(line.strip()[:120])))
            if len(result) == 500:
                break
    return result

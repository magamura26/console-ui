"""Highlighting for large line-indexed sources.

A :class:`LineSourceHighlighter` is a :class:`~.highlight.Highlighter`
attached to a source that is not a Python list: anything that answers
``get_line(i) -> str`` and ``line_count() -> int``, such as the
``ByteSource`` plus sparse line index of conmux U9.1 or the piece table of
U10.1. The engine is the Highlighter's; this class only adds the viewer
side::

    hl = LineSourceHighlighter("python", source.get_line, source.line_count)
    rows = hl.visible(top, height)   # one span list per visible line
    hl.style(role)                   # colours, as for any Highlighter

What it reads and keeps:

- ``visible(first, n)`` reads exactly the ``n`` visible lines through
  ``get_line`` when their start states are known (a warm screen); it never
  reads the whole source. A jump far past the known states (more than
  ``budget_lines`` lines, or a walk over ``budget_ms``) highlights from a
  guessed state (``approximate`` is True), reading only the visible lines
  plus at most ``resync_scan`` earlier ones; the exact walk then reads each
  line once, in idle slices (``app.call_later``) or, without an app, one
  slice at the start of later ``visible`` calls (see ``refine``).
- one end-state id per line walked (``array('i')``, 4 bytes a line: 400 KB
  for 100 000 lines) and the spans of at most ``window`` lines around the
  last request; nothing else per line.

Wiring for conmux (U9/U10, not built yet):

- ``FileViewer`` (U9, read-only): build the highlighter when the file is
  opened (language from ``syntax.get_language(filename=..., first_line=...)``;
  None means no highlighter), pass the line index's ``get_line`` and
  ``line_count``, and call ``visible(top, rows)`` in ``draw``. A read-only
  source never calls ``invalidate``. Follow mode (U9.2): construct with
  ``follow=True`` (``visible`` then notices a grown ``line_count`` itself)
  or call ``appended()`` when the index grows; a shrunk file (truncated or
  rotated) resets the cache. Wrapped rows: highlight logical lines, then cut
  the spans per row. Hex mode: no highlighting.
- ``EditorView`` (U10.2): same construction over the piece table's line
  index, ``follow=False``. Call ``invalidate(i)`` after every edit of line
  ``i``, as ``TextArea`` does: for an edit that inserts or deletes
  lines, call it **after** the buffer changed, with ``i`` the first touched
  line; ``line_count()`` then differs from the last call and the stored
  states after ``i`` move with the lines (``Highlighter.invalidate``).
  Never call ``appended()`` from an editor.
- Both: pass ``app`` so the exact walk after a jump runs in idle slices and
  the widget repaints when it is done (``on_refined``, default
  ``app.invalidate()``); set ``palette`` from ``app.palette`` before
  drawing, or use ``syntax.style_for(app.palette, role)``.
"""
from .highlight import Highlighter

__all__ = ["LineSourceHighlighter"]


class LineSourceHighlighter(Highlighter):
    """A :class:`Highlighter` attached to ``get_line(i)`` / ``line_count()``
    with a viewer API (``visible``) and follow mode (``appended``).

    Keyword arguments are the Highlighter's (``app``, ``on_refined``,
    ``window``, ``budget_lines``, ``budget_ms``, ``resync_scan``) plus
    ``follow``: when True, ``visible`` calls ``appended()`` first."""

    def __init__(self, lang, get_line, line_count, follow=False, **kw):
        self._in_visible = False
        Highlighter.__init__(self, lang, **kw)
        self.follow = bool(follow)
        self.attach(get_line, line_count)

    def visible(self, first, n):
        """Span lists of lines ``first .. first + n - 1`` (clipped to the
        source), as :meth:`spans` returns them; reads only those lines when
        their start states are known."""
        if self.follow:
            self.appended()
        if self.app is None and self._approx_start:
            # without an app, the exact walk advances one slice per screen,
            # before it is drawn, instead of inside the per-line calls
            Highlighter._maybe_slice(self)
        count = self._line_count()
        if first < 0:
            first = 0
        last = min(count, first + max(0, n))
        get_line = self._get_line
        spans = self.spans
        self._in_visible = True
        try:
            return [spans(i, get_line(i)) for i in range(first, last)]
        finally:
            self._in_visible = False

    def appended(self):
        """Follow mode: the source may have grown at its end (its last line
        may have grown too). True when ``line_count()`` changed. A shrunk
        source resets the cache."""
        n = self._line_count()
        old = self._n or 0
        if n == old:
            return False
        if n < old:
            self.reset()
            return True
        # lines inserted after the old last line, which is re-checked
        self.invalidate(old - 1 if old else 0)
        return True

    def _maybe_slice(self):
        if not self._in_visible:
            Highlighter._maybe_slice(self)

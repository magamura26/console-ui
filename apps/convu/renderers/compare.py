from bisect import bisect_right
from console_ui.widgets_diff import DiffView
from ..core.diff_engine import MAX_TEXT, check_cost, lines, snapshot
from . import syntax, hex_view


class ByteMarks:
    def __init__(self, data, other):
        self.data, self.other = data, other

    def spans(self, index, text):
        return hex_view.spans(self.data, self.other, index)

    def style(self, role):
        return "winBg", role, 0


class Comparison(DiffView):
    preferred = "split"

    def jump(self, delta):
        changes = self.changes()
        if not changes:
            return
        headers = [i for i, row in enumerate(self.rows()) if row[0] == "h"]
        starts = []
        for i, row in enumerate(changes):
            if not i or bisect_right(headers, row) != bisect_right(headers, changes[i - 1]):
                starts.append(i)
        at = bisect_right(starts, self.current) - 1
        if self.current < 0:
            at = -1 if delta > 0 else 0
        self.goto_change(starts[(at + delta) % len(starts)])

    def fit(self, rect):
        self.x, self.y, self.w, self.h = rect
        mode = self.preferred if self.w >= 56 else "unified"
        if self.mode != mode:
            current = self.current
            self.toggle_mode()
            self.goto_change(current)

    def switch(self):
        self.preferred = "split" if self.preferred == "unified" else "unified"
        self.fit((self.x, self.y, self.w, self.h))


def label(doc):
    return f"{doc.name} [r{doc.revision}*]" if getattr(doc, "dirty", False) else doc.name


def compare(a, b):
    binary = a.binary or b.binary or a.view.hex or b.view.hex
    limit = hex_view.MAX_BYTES if binary else MAX_TEXT
    left, right = snapshot(a, limit), snapshot(b, limit)
    if not binary:
        try:
            x, y = lines(left, a.view.encoding), lines(right, b.view.encoding)
            check_cost(x, y)
        except UnicodeDecodeError:
            binary = True
    if binary:
        x, y = hex_view.rows(left), hex_view.rows(right)
    title = " (unchanged)" if x == y else ""
    view = Comparison(
        0, 0, a_lines=x, b_lines=y, mode="split", a_title=label(a), b_title=label(b) + title
    )
    if binary:
        view.highlighter = ByteMarks(left, right)
        view.highlighter_b = ByteMarks(right, left)
    else:
        view.highlighter = syntax.highlighter(a)
        view.highlighter_b = syntax.highlighter(b)
    return view

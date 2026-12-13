"""
``EditorView`` and ``FileViewer`` colour through the syntax
engine (``console_ui.syntax``), replacing the conmux colourer (U10.3,
``console_ui/syntax/legacy.py``, deleted with its tests).

Checked: every shipped language is detected from its sample's file name
and coloured in the editor as ``syntax.highlight`` colours the same text;
multi-line constructs carry their state to the lines below while typing,
and undo restores them; an edit re-tokenizes only as far as its effect
reaches (``tokenized`` counts the lines); a jump far into a big file is
coloured from a guess and exact after ``refine`` (or idle slices through
``app.call_later``) without reading the whole file; random edits, undo and
redo through the editor's API leave the colours of every line equal to a
full highlight of the buffer; ``FileViewer`` colours only when asked,
follows a growing file and never colours the hex mode.
"""
import os
import random
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n, syntax  # noqa: E402
from console_ui.bytesource import BytesSource  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.syntax import style_for  # noqa: E402
from console_ui.widgets_edit import EditorView  # noqa: E402
from console_ui.widgets_view import FileViewer, PENDING  # noqa: E402

SAMPLES = os.path.join(REPO, "tests", "syntax")
COLS, ROWS = 100, 30


def draw(view, cols=COLS, rows=ROWS, app=None):
    scr = Screen(cols, rows)
    view.draw(scr, 0, app, False)
    return scr


def cell(view, scr, row, col):
    """(fg, attrs) of a text cell of the view (row, col inside the frame)."""
    dx, dy, _cw, _ch = view.frame_inset()
    i = (view.y + dy + row) * scr.cols + view.x + dx + col
    return scr.fg[i], scr.at[i]


def colour(role):
    fg, at = style_for(None, role)
    return (fg or "text", at)


def editor_lines(v):
    """``(start, text)`` of every line of the editor, from the top."""
    out = []
    s = v.bom
    size = v.buffer.size
    while True:
        ce, ns, nl = v._next(s)
        out.append((s, v._lay(s, ce).text))
        if ns <= s or (ns >= size and not nl):
            return out
        s = ns


def buffer_text(v):
    return v.text(v.bom, v.buffer.size)


class Counting(BytesSource):
    """A BytesSource that counts the bytes read from it."""

    def __init__(self, data):
        BytesSource.__init__(self, data)
        self.bytes_read = 0

    def read(self, off, n):
        d = BytesSource.read(self, off, n)
        if d is not None:
            self.bytes_read += len(d)
        return d


class FakeApp(object):
    """call_later runs nothing by itself: ``run()`` fires the timers."""

    palette = None

    def __init__(self):
        self.timers = []
        self.invalidated = 0

    def call_later(self, secs, fn, *args):
        t = types.SimpleNamespace(fn=fn, args=args, cancelled=False)
        t.cancel = lambda: setattr(t, "cancelled", True)
        self.timers.append(t)
        return t

    def run(self, limit=100000):
        n = 0
        while self.timers and n < limit:
            t = self.timers.pop(0)
            if not t.cancelled:
                t.fn(*t.args)
            n += 1
        return n

    def invalidate(self, *a):
        self.invalidated += 1

    def post(self, fn, *args):
        fn(*args)


class StartsTests(unittest.TestCase):
    def test_gap_buffer_against_a_list(self):
        from bisect import bisect_right
        from console_ui.widgets_view import _Starts
        rng = random.Random(3)
        for _round in range(20):
            first = rng.randrange(5)
            st, model = _Starts(first), [first]
            for _ in range(400):
                r = rng.random()
                if r < 0.35:
                    s = model[-1] + rng.randrange(1, 9)
                    st.append(s)
                    model.append(s)
                elif r < 0.75 and len(model) > 1:
                    k = rng.randrange(len(model) - 1)
                    j = rng.randrange(k + 1, len(model) + 1)
                    d = rng.randrange(-3, 12)
                    lo = model[k] + 1
                    hi = (model[j] + d) if j < len(model) else lo + 40
                    if hi <= lo:
                        continue
                    new = sorted(rng.sample(range(lo, hi), min(hi - lo, rng.randrange(4))))
                    model[k + 1:j] = new
                    for i in range(k + 1 + len(new), len(model)):
                        model[i] += d
                    st.replace(k, j, new, d)
                elif r < 0.85 and len(model) > 1:
                    k = rng.randrange(1, len(model) + 1)
                    del model[k:]
                    st.truncate(k)
                elif r < 0.9:
                    d = rng.randrange(-first, 10)
                    model = [x + d for x in model]
                    first += d
                    st.shift_all(d)
                self.assertEqual(len(st), len(model))
                self.assertEqual([st.get(i) for i in range(len(model))], model)
                self.assertEqual(st.last(), model[-1])
                for _q in range(3):
                    s = rng.randrange(model[-1] + 5)
                    self.assertEqual(st.find(s), bisect_right(model, s) - 1)


class LanguageTests(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_every_language_is_detected_and_coloured_in_the_editor(self):
        names = [n for n in sorted(os.listdir(SAMPLES)) if not n.startswith("_")]
        self.assertEqual(len(names), 23)
        for name in names:
            folder = os.path.join(SAMPLES, name)
            sample = [f for f in os.listdir(folder) if not f.endswith(".tokens")][0]
            path = os.path.join(folder, sample)
            with self.subTest(language=name):
                v = EditorView(0, 0, COLS, ROWS, path=path)
                try:
                    self.assertEqual(v.syntax, name)
                    lang = syntax.get_language(name=name)
                    lines = editor_lines(v)
                    want = syntax.highlight("\n".join(t for _s, t in lines), lang)
                    got = [v._st.syn.spans(s, t) for s, t in lines]
                    self.assertEqual(got, want)
                    # and the screen shows those colours
                    scr = draw(v)
                    coloured = 0
                    for r, (s, ce, _ns) in enumerate(v._screen().lines):
                        lay = v._lay(s, ce)
                        if lay.cidx is not None or not lay.plain:
                            continue
                        k = lines.index((s, lay.text))
                        for a, b, role in want[k]:
                            exp = colour(role)
                            if a < v._inner_w() and exp != ("text", 0):
                                self.assertEqual(cell(v, scr, r, a), exp, (r, a, role))
                                coloured += 1
                    self.assertGreater(coloured, 0)
                finally:
                    v.close()

    def test_names_aliases_and_extensions(self):
        v = EditorView(0, 0, 60, 14, source=BytesSource(b"x = 1\n"), syntax="py")
        self.assertEqual(v.syntax, "python")
        v.set_syntax("shell")
        self.assertEqual(v.syntax, "bash")
        v.set_syntax(".rs")
        self.assertEqual(v.syntax, "rust")
        v.set_syntax(None)
        self.assertIsNone(v.syntax)
        self.assertIsNone(v._st.syn)
        with self.assertRaises(ValueError):
            v.set_syntax("no-such-language")
        w = EditorView(0, 0, 60, 14, source=BytesSource(b"#!/usr/bin/env python3\nx\n"),
                       title="script")
        self.assertEqual(w.syntax, "python")             # from the shebang
        p = EditorView(0, 0, 60, 14, source=BytesSource(b"x = 1\n"), title="notes.txt")
        self.assertIsNone(p.syntax)
        p.set_syntax("python")
        self.assertEqual(p.syntax, "python")
        n = EditorView(0, 0, 60, 14, source=BytesSource(b"x = 1\n"), title="a.py", syntax=None)
        self.assertIsNone(n.syntax)


class MultiLineTests(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def test_typing_a_string_recolours_below_and_undo_restores(self):
        data = b"a = 1\nb = 2\nc = 3\nd = 4\n"
        v = EditorView(0, 0, 60, 14, source=BytesSource(data), syntax="python")
        number = colour("syn.number")
        self.assertEqual(cell(v, draw(v, 60, 14), 2, 4), number)    # 3: a number
        v.insert_text('s = """')
        text = buffer_text(v)
        want = syntax.highlight(text, "python")
        self.assertEqual(want[2], [(0, 5, "syn.string")])
        self.assertEqual(cell(v, draw(v, 60, 14), 2, 4), colour("syn.string"))
        v.on_key("CTRL_Z", None)
        self.assertEqual(cell(v, draw(v, 60, 14), 2, 4), number)
        v.on_key("CTRL_Y", None)
        self.assertEqual(cell(v, draw(v, 60, 14), 2, 4), colour("syn.string"))

    def test_heredoc_and_block_scalar_in_the_view(self):
        v = EditorView(0, 0, 60, 14, source=BytesSource(b"cat <<EOF\nif x\nEOF\nif y\n"),
                       title="t.sh")
        self.assertEqual(v.syntax, "bash")
        scr = draw(v, 60, 14)
        self.assertEqual(cell(v, scr, 1, 0), colour("syn.string"))        # in the heredoc
        self.assertEqual(cell(v, scr, 3, 0), colour("syn.keyword.control"))  # a keyword again
        y = EditorView(0, 0, 60, 14, source=BytesSource(b"k: >\n  if: 1\nz: 2\n"),
                       title="c.yaml")
        scr = draw(y, 60, 14)
        self.assertEqual(cell(y, scr, 1, 2), colour("syn.string"))
        self.assertEqual(cell(y, scr, 2, 0), colour("syn.property"))

    def test_a_block_comment_spans_the_screen_and_closes(self):
        lines = ["int x%d = %d;" % (i, i) for i in range(60)]
        lines[5] = "/* open"
        lines[40] = "close */ int y;"
        v = EditorView(0, 0, 60, 14, source=BytesSource("\n".join(lines).encode() + b"\n"),
                       title="a.c")
        v.goto_line(30)
        scr = draw(v, 60, 14)
        rows = v._screen().lines
        k = [i for i, (s, _ce, _ns) in enumerate(rows) if v.text(s, s + 3) == "int"][0]
        self.assertEqual(cell(v, scr, k, 0), colour("syn.comment"))
        self.assertFalse(v._st.syn.approximate)


class EditCostTests(unittest.TestCase):
    """The conmux StateCache tests, on the syntax Highlighter: an edit costs
    as many lines as its effect reaches (``tokenized``)."""

    def setUp(self):
        i18n.set("en")

    def _view(self, n=400):
        lines = ["x%d = %d" % (i, i) for i in range(n)]
        lines[10] = 'doc = """start'
        lines[20] = 'end"""'
        lines[35] = 'y = 1  # """'          # closes a string opened above it
        data = ("\n".join(lines) + "\n").encode()
        v = EditorView(0, 0, 60, 14, source=BytesSource(data), syntax="python")
        draw(v, 60, 14)
        v.goto_line(300)
        draw(v, 60, 14)                       # states known down to line 300
        return v

    def _span_of(self, v, line):
        s = v.buffer.line_start(line + 1)
        ce, _ns, _nl = v._next(s)
        return v._st.syn.spans(s, v._lay(s, ce).text)

    def _in_string(self, v, line):
        s = v.buffer.line_start(line + 1)
        ce, _ns, _nl = v._next(s)
        return self._span_of(v, line) == [(0, ce - s, "syn.string")]

    def test_states_follow_the_text(self):
        v = self._view()
        self.assertTrue(self._in_string(v, 15))
        self.assertFalse(self._in_string(v, 25))
        syn = v._st.syn
        before = syn.tokenized
        for i in (5, 15, 25, 299):
            self._span_of(v, i)
        self.assertEqual(syn.tokenized, before)          # known: nothing tokenized
        self.assertFalse(syn.approximate)

    def test_an_edit_that_keeps_the_state_tokenizes_one_line(self):
        v = self._view()
        syn = v._st.syn
        v.goto_line(51)
        draw(v, 60, 14)
        v.insert_text("# ")                               # x50 = 50 -> # x50 = 50
        before = syn.tokenized
        draw(v, 60, 14)                                   # line 50 is on screen
        self.assertEqual(syn.tokenized - before, 1)
        self._span_of(v, 299)
        self.assertEqual(syn.tokenized - before, 1)

    def test_an_edit_off_screen_tokenizes_one_line(self):
        v = self._view()
        syn = v._st.syn
        s = v.buffer.line_start(51)
        v.buffer.edit(s, 0, b"zz")                         # through the buffer: no scroll
        before = syn.tokenized
        self._span_of(v, 299)
        self.assertEqual(syn.tokenized - before, 1)

    def test_an_edit_that_opens_a_string_runs_until_the_states_agree(self):
        v = self._view()
        syn = v._st.syn
        v.goto_line(31)
        draw(v, 60, 14)
        v.insert_text('s = """')                          # line 30 opens; line 35 closes
        before = syn.tokenized
        draw(v, 60, 14)
        self._span_of(v, 299)
        self.assertEqual(syn.tokenized - before, 6)        # lines 30 .. 35
        self.assertTrue(self._in_string(v, 33))
        before = syn.tokenized
        v.on_key("CTRL_Z", None)
        draw(v, 60, 14)
        self._span_of(v, 299)
        self.assertEqual(syn.tokenized - before, 6)
        self.assertFalse(self._in_string(v, 33))

    def test_inserting_and_deleting_lines_shifts_the_states(self):
        v = self._view()
        syn = v._st.syn
        v.goto_line(51)
        v.insert_text("a = 1\nb = 2\nc = 3\n")            # three new lines at 50
        before = syn.tokenized
        self._span_of(v, 302)
        self.assertLessEqual(syn.tokenized - before, 5)    # 50 .. 53 (+1)
        self.assertTrue(self._in_string(v, 18))
        before = syn.tokenized
        v.on_key("CTRL_Z", None)
        self._span_of(v, 299)
        self.assertLessEqual(syn.tokenized - before, 3)
        lines = editor_lines(v)
        want = syntax.highlight("\n".join(t for _s, t in lines), "python")
        self.assertEqual([syn.spans(s, t) for s, t in lines], want)


def big_python(n=20000, open_at=14000, close_at=15500):
    lines = ["v%d = %d  # line" % (i, i) for i in range(n)]
    lines[open_at] = 'doc = """open'
    lines[close_at] = 'shut"""'
    return ("\n".join(lines) + "\n").encode()


class FarJumpTests(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _jump_reads(self, syntax_):
        src = Counting(big_python())
        v = EditorView(0, 0, 60, 14, source=src, syntax=syntax_)
        draw(v, 60, 14)
        v.goto_line(15101)                                # inside the string
        before = src.bytes_read
        scr = draw(v, 60, 14)
        return v, scr, src.bytes_read - before

    def test_far_jump_is_approximate_then_exact_after_refine(self):
        _v, _scr, plain = self._jump_reads(None)
        v, scr, coloured = self._jump_reads("python")
        syn = v._st.syn
        self.assertTrue(syn.approximate)
        # coloured from a guess (200 lines above, root state): code, not string
        self.assertNotEqual(cell(v, scr, 0, 0), colour("syn.string"))
        # the editor itself counts the lines up to the cursor; colouring the
        # far screen reads only around it, not the whole file
        self.assertLess(coloured - plain, 64 << 10)
        self.assertLess(syn.tokenized, 1000)
        n = 0
        while not syn.refine(50):
            n += 1
            self.assertLess(n, 1000)
        self.assertFalse(syn.approximate)
        scr = draw(v, 60, 14)
        self.assertEqual(cell(v, scr, 0, 0), colour("syn.string"))
        lines = editor_lines(v)
        s, t = [x for x in lines if x[0] == v.top][0]
        self.assertEqual(syn.spans(s, t), [(0, len(t), "syn.string")])

    def test_without_an_app_each_screen_refines_a_slice(self):
        v = EditorView(0, 0, 60, 14, source=BytesSource(big_python()), syntax="python")
        v.goto_line(15101)
        draw(v, 60, 14)
        self.assertTrue(v._st.syn.approximate)
        for _ in range(2000):
            if not v._st.syn.approximate:
                break
            draw(v, 60, 14)
        self.assertFalse(v._st.syn.approximate)
        self.assertEqual(cell(v, draw(v, 60, 14), 0, 0), colour("syn.string"))

    def test_with_an_app_idle_slices_refine_and_repaint(self):
        app = FakeApp()
        v = EditorView(0, 0, 60, 14, source=BytesSource(big_python()), syntax="python")
        v.goto_line(15101)
        draw(v, 60, 14, app=app)
        self.assertTrue(v._st.syn.approximate)
        self.assertTrue(app.timers)
        app.run()
        self.assertFalse(v._st.syn.approximate)
        self.assertGreater(app.invalidated, 0)
        self.assertEqual(cell(v, draw(v, 60, 14, app=app), 0, 0), colour("syn.string"))

    def test_typing_while_far_and_far_beyond_refine_bytes(self):
        v = EditorView(0, 0, 60, 14, source=BytesSource(big_python()), syntax="python")
        syn = v._st.syn
        syn.REFINE_BYTES = 1000                            # a far line stays a guess
        v.goto_line(15101)
        draw(v, 60, 14)
        self.assertTrue(syn.approximate)
        self.assertFalse(syn.refine(10))
        v.insert_text("x")
        draw(v, 60, 14)
        self.assertTrue(syn.approximate)
        syn.REFINE_BYTES = 64 << 20
        while not syn.refine(50):
            pass
        lines = editor_lines(v)
        want = syntax.highlight("\n".join(t for _s, t in lines), "python")
        top = [i for i, (s, _t) in enumerate(lines) if s == v.top][0]
        for i in range(top, top + 12):
            s, t = lines[i]
            self.assertEqual(syn.spans(s, t), want[i], i)


class FuzzTests(unittest.TestCase):
    """Random edits, undo and redo through the editor's API: the colours of
    every line equal a full highlight of the buffer."""

    POOL = ["x = 1", 's = """', '"""', "t = '''a", "a'''", "# c", "", 'q = "x"',
            "def f(a):", "    return a  # ok", "\tif x:"]
    TYPED = ['"""', "'''", "#", '"', "x", "\n", "\n    ", " = (", ")", "\\"]

    def setUp(self):
        i18n.set("en")

    def _check(self, v, label, sample=None):
        syn = v._st.syn
        lines = editor_lines(v)
        text = buffer_text(v)
        if v.newline == "\n":
            want = syntax.highlight(text, "python")
            self.assertEqual(len(want), len(lines), label)
        else:
            want = syntax.highlight("\n".join(t for _s, t in lines), "python")
        idx = range(len(lines)) if sample is None else sample(len(lines))
        for i in idx:
            s, t = lines[i]
            self.assertEqual(syn.spans(s, t), want[i], (label, i))

    def _check_far(self, v, label):
        """A far part colours the lines from its first one as if the text
        began there."""
        far = v._st.syn.far
        if far is None:
            return
        self.far_seen = getattr(self, "far_seen", 0) + 1
        lines = [x for x in editor_lines(v) if x[0] >= far.first]
        self.assertEqual(lines[0][0], far.first, label)
        want = syntax.highlight("\n".join(t for _s, t in lines), "python")
        for i in range(min(len(far.starts), len(lines))):
            s, t = lines[i]
            self.assertEqual(far.starts.get(i), s, (label, i))
            self.assertEqual(far.hl.spans(i, t), want[i], (label, i))

    def _fuzz(self, seed, steps, far=False, crlf=False):
        rng = random.Random(seed)
        n = 400 if far else 150
        nl = "\r\n" if crlf else "\n"
        text = nl.join(rng.choice(self.POOL) for _ in range(n)) + nl
        data = (b"\xef\xbb\xbf" if crlf else b"") + text.encode()
        v = EditorView(0, 0, 70, 16, source=BytesSource(data), syntax="python")
        if far:
            v._st.syn.SCAN_BYTES = 300                    # far jumps on a small file
            v._st.syn.FAR_LINES = 20
        for step in range(steps):
            buf = v.buffer
            if far and rng.random() < 0.3:
                v._st.syn.reset()                         # forget: the next jump is far
            r = rng.random()
            if r < 0.45:
                v.goto_offset(rng.randrange(buf.size + 1))
                v.insert_text(rng.choice(self.TYPED + self.POOL))
            elif r < 0.6:
                v.goto_offset(rng.randrange(buf.size + 1))
                for _ in range(rng.randrange(1, 12)):
                    v.on_key(rng.choice(("BACKSPACE", "DELETE")), None)
            elif r < 0.7:
                a = rng.randrange(buf.size + 1)
                v.goto_offset(a)
                for _ in range(rng.randrange(1, 40)):
                    v.on_key(rng.choice(("SHIFT_RIGHT", "SHIFT_DOWN")), None)
                if rng.random() < 0.5:
                    v.on_key("DELETE", None)
                else:
                    v.insert_text(rng.choice(self.POOL) + "\n" + rng.choice(self.POOL))
            elif r < 0.8:
                v.undo()
            elif r < 0.88:
                v.redo()
            elif r < 0.92:
                v.replace_all('"""', "'''" if rng.random() < 0.5 else '"""\n')
            else:
                v.goto_offset(rng.randrange(buf.size + 1))
                v.on_key("ENTER", None)
            if rng.random() < 0.5:
                draw(v, 70, 16)
            if far:
                self._check_far(v, (seed, step))
                if rng.random() < 0.3:
                    while not v._st.syn.refine(1000):
                        pass
                    self._check(v, (seed, step))
            elif rng.random() < 0.25:
                self._check(v, (seed, step))
            else:
                # a few lines only: later states are found by walks
                self._check(v, (seed, step),
                            sample=lambda m: sorted(rng.sample(range(m), min(m, 3))))
        if far:
            while not v._st.syn.refine(1000):
                pass
        self._check(v, (seed, "end"))

    def test_fuzz(self):
        for seed in range(6):
            self._fuzz(seed, 120)

    def test_fuzz_crlf_and_bom(self):
        for seed in range(2):
            self._fuzz(50 + seed, 100, crlf=True)

    def test_fuzz_with_far_jumps(self):
        for seed in range(3):
            self._fuzz(100 + seed, 80, far=True)
        self.assertGreater(self.far_seen, 20)


class ViewerTests(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _text_cell(self, v, scr, row, col):
        return cell(v, scr, row, col)

    def test_no_colours_unless_asked(self):
        data = b'def f():\n    return "s"\n'
        v = FileViewer(0, 0, 60, 14, source=BytesSource(data), title="x.py")
        self.assertIsNone(v.syntax)
        self.assertEqual(cell(v, draw(v, 60, 14), 0, 0), ("text", 0))
        a = FileViewer(0, 0, 60, 14, source=BytesSource(data), title="x.py", syntax="auto")
        self.assertEqual(a.syntax, "python")
        scr = draw(a, 60, 14)
        self.assertEqual(cell(a, scr, 0, 0), colour("syn.keyword"))
        self.assertEqual(cell(a, scr, 1, 11), colour("syn.string"))
        self.assertIn("python", a.status_text()[0])
        a.set_hex(True)
        scr = draw(a, 60, 14)
        for col in range(40):
            self.assertEqual(cell(a, scr, 0, col)[1], 0)
            self.assertIn(cell(a, scr, 0, col)[0], ("text", "textDim"))
        a.set_hex(False)
        a.set_syntax(None)
        self.assertEqual(cell(a, draw(a, 60, 14), 0, 0), ("text", 0))

    def test_unwrapped_long_line_is_coloured_from_its_whole_text(self):
        line = "x = " + " + ".join(str(i) for i in range(400)) + '  # end'
        data = ('s = """a\nb"""\n' + line + "\n").encode()
        v = FileViewer(0, 0, 60, 14, source=BytesSource(data), title="x.py", wrap=False,
                       syntax="auto")
        scr = draw(v, 60, 14)
        self.assertEqual(cell(v, scr, 1, 0), colour("syn.string"))
        self.assertEqual(cell(v, scr, 2, 4), colour("syn.number"))
        self.assertFalse(v._st.syn.approximate)

    def test_follow_colours_the_growing_end(self):
        src = BytesSource(b"x = 1\ns = '''open\n")
        v = FileViewer(0, 0, 60, 14, source=src, title="log.py", syntax="python", follow=True)
        scr = draw(v, 60, 14)
        syn = v._st.syn
        src.append(b"inside\nstill'''\ny = 2")
        scr = draw(v, 60, 14)
        want = syntax.highlight(src.read(0, src.size).decode(), "python")
        self.assertEqual(want[2], [(0, 6, "syn.string")])
        before = syn.tokenized
        src.append(b"34\n")                               # the last line grows
        draw(v, 60, 14)
        self.assertLessEqual(syn.tokenized - before, 2)
        text = src.read(0, src.size).decode()
        want = syntax.highlight(text, "python")
        starts = [0]
        for ln in text.split("\n")[:-1]:
            starts.append(starts[-1] + len(ln) + 1)
        for i, s in enumerate(starts[:len(want)]):
            t = text.split("\n")[i]
            if t:
                self.assertEqual(syn.spans(s, t), want[i], i)
        src.truncate(6)                                   # shrank: starts again
        draw(v, 60, 14)
        self.assertEqual(syn.spans(0, "x = 1"), syntax.highlight("x = 1", "python")[0])

    def test_viewer_far_jump_then_exact(self):
        v = FileViewer(0, 0, 60, 14, source=BytesSource(big_python()), title="big.py",
                       syntax="auto", wrap=False)
        v.goto_line(15101)
        draw(v, 60, 14)
        syn = v._st.syn
        self.assertTrue(syn.approximate)
        while not syn.refine(50):
            pass
        self.assertEqual(cell(v, draw(v, 60, 14), 0, 0), colour("syn.string"))

    def test_pending_reads_wait(self):
        """A remote source: the colouring stops at a pending read and goes
        on when the data arrives."""
        from console_ui.bytesource import BlockSource
        data = big_python(3000, 100, 2900)
        asked = []

        def fetch(off, n):
            asked.append((off, n))

        src = BlockSource(fetch, len(data), block_size=4096)
        v = FileViewer(0, 0, 60, 14, source=src, title="r.py", syntax="python")
        for _ in range(200):
            scr = draw(v, 60, 14)
            if not asked:
                break
            todo, asked[:] = list(asked), []
            for off, n in todo:
                src.deliver(off, data[off:off + n])
        scr = draw(v, 60, 14)
        self.assertEqual(cell(v, scr, 0, 0)[0], "text")
        v.goto_line(2000)
        for _ in range(500):
            scr = draw(v, 60, 14)
            v._st.syn.refine(50)
            if not asked and not v._st.syn.approximate:
                break
            todo, asked[:] = list(asked), []
            for off, n in todo:
                src.deliver(off, data[off:off + n])
        self.assertFalse(v._st.syn.approximate)
        self.assertEqual(cell(v, draw(v, 60, 14), 0, 0), colour("syn.string"))


if __name__ == "__main__":
    unittest.main()

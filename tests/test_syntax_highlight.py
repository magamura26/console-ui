"""
Incremental Highlighter of console_ui.syntax: cache hits,
early stop after an edit (count of tokenized lines asserted), inserted and
deleted lines, a 500-edit fuzz on a 2 000-line text against a full
re-highlight after every edit, the scan budget with resync and the
approximate flag, idle refinement through an app's call_later, the
top-down mode without attach, the span window and style(), the compact
cache (shared span tuples, G2).
"""
import os
import random
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.syntax import engine, theme  # noqa: E402
from console_ui.syntax.highlight import Highlighter  # noqa: E402

# A small C-like language: block comments and strings span lines.
CLIKE = {
    "schema": 1, "name": "zz-clike", "resync": "^fn\\b",
    "keywords": {"keyword": ["fn", "let"], "keyword.control": ["if", "return"]},
    "states": {
        "root": [
            {"match": "//.*$", "token": "comment"},
            {"match": "/\\*", "token": "comment", "push": "comment"},
            {"match": "\"", "token": "string", "push": "string"},
            {"match": "\\{", "token": "punctuation", "push": "root"},
            {"match": "\\}", "token": "punctuation", "pop": True},
            {"match": "[A-Za-z_]\\w*", "keywords": True},
            {"match": "[0-9]+", "token": "number"},
        ],
        "comment": {"default": "comment", "rules": [
            {"match": "\\*/", "token": "comment", "pop": True}]},
        "string": {"default": "string", "rules": [
            {"match": "\\\\.", "token": "string.escape"},
            {"match": "\"", "token": "string", "pop": True}]},
    },
}


def lang():
    return engine.load_language(CLIKE)


def program(n, seed=1):
    rnd = random.Random(seed)
    pieces = ["fn f%d() {", "  let x = %d", "  if x { return 1 }", "  // note %d",
              "  /* start %d", "  end */ let y = 2", "  \"multi %d", "  line\" x",
              "}", "", "let z = \"q\\\"%d\""]
    out = []
    for i in range(n):
        p = rnd.choice(pieces)
        out.append(p % i if "%d" in p else p)
    return out


def reference(lg, lines):
    out = []
    st = None
    for ln in lines:
        sp, st = engine.tokenize_line(lg, ln, st)
        out.append(sp)
    return out


class FakeApp(object):
    def __init__(self):
        self.timers = []
        self.invalidated = 0

    def call_later(self, secs, fn, *args):
        app = self

        class H(object):
            def cancel(self):
                if entry in app.timers:
                    app.timers.remove(entry)
        entry = (fn, args)
        self.timers.append(entry)
        return H()

    def run_timers(self, limit=100000):
        n = 0
        while self.timers and n < limit:
            fn, args = self.timers.pop(0)
            fn(*args)
            n += 1
        return n

    def invalidate(self):
        self.invalidated += 1


class TestBasics(unittest.TestCase):
    def setUp(self):
        self.lang = lang()
        self.lines = program(300)
        self.ref = reference(self.lang, self.lines)

    def attached(self, **kw):
        kw.setdefault("budget_ms", 1e9)
        hl = Highlighter(self.lang, **kw)
        hl.attach(lambda i: self.lines[i], lambda: len(self.lines))
        return hl

    def test_top_down_equals_reference(self):
        for hl in (Highlighter(self.lang), self.attached()):
            self.assertEqual([hl.spans(i, t) for i, t in enumerate(self.lines)], self.ref)

    def test_random_access_walks_through_get_line(self):
        hl = self.attached()
        self.assertEqual(hl.spans(250, self.lines[250]), self.ref[250])
        self.assertEqual(hl.tokenized, 251)
        self.assertEqual(hl.spans(100, self.lines[100]), self.ref[100])
        self.assertEqual(hl.tokenized, 252)   # the walk stored every end state
        self.assertFalse(hl.approximate)

    def test_cached_hit_tokenizes_nothing(self):
        hl = self.attached()
        first = [hl.spans(i, t) for i, t in enumerate(self.lines)]
        n = hl.tokenized
        again = [hl.spans(i, t) for i, t in enumerate(self.lines)]
        self.assertEqual(hl.tokenized, n)
        self.assertTrue(all(a is b for a, b in zip(first, again)))

    def test_language_by_name_and_roles(self):
        engine.register_language(CLIKE)
        try:
            hl = Highlighter("zz-clike")
            self.assertEqual(hl.spans(0, "fn x"), [(0, 2, "syn.keyword")])
        finally:
            engine.unregister_language("zz-clike")

    def test_text_change_without_invalidate_is_noticed(self):
        hl = self.attached()
        for i, t in enumerate(self.lines):
            hl.spans(i, t)
        self.lines[10] = "/* opened"
        ref = reference(self.lang, self.lines)
        self.assertEqual([hl.spans(i, t) for i, t in enumerate(self.lines)], ref)

    def test_state_accessor(self):
        hl = self.attached()
        self.assertEqual(hl.state(0), engine.root_state(self.lang))
        self.assertIsNone(hl.state(5))
        hl.spans(4, self.lines[4])
        self.assertIsNotNone(hl.state(5))

    def test_style(self):
        hl = Highlighter(self.lang)
        self.assertEqual(hl.style("syn.keyword"), theme.style_for(None, "syn.keyword"))
        from console_ui import themes
        pal = themes.THEMES[sorted(themes.THEMES)[0]]
        hl.palette = pal
        self.assertEqual(hl.style("syn.comment"), theme.style_for(pal, "syn.comment"))
        self.assertEqual(hl.style("syn.nosuch"), (None, 0))

    def test_window_bounds_the_cache(self):
        lines = program(3000)
        hl = Highlighter(self.lang, window=200, budget_ms=1e9)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        ref = reference(self.lang, lines)
        for i, t in enumerate(lines):
            self.assertEqual(hl.spans(i, t), ref[i])
            self.assertLessEqual(len(hl._cache), 250)
        # evicted lines come back from the stored end states, no walk
        n = hl.tokenized
        self.assertEqual(hl.spans(5, lines[5]), ref[5])
        self.assertEqual(hl.tokenized, n + 1)


class TestEarlyStop(unittest.TestCase):
    def setUp(self):
        self.lang = lang()
        self.lines = ["let a%d = %d" % (i, i) for i in range(200)]
        self.lines[50] = "/* comment opens"
        self.lines[60] = "comment closes */ let b"
        self.hl = Highlighter(self.lang, budget_ms=1e9)
        self.hl.attach(lambda i: self.lines[i], lambda: len(self.lines))
        self.screen()

    def screen(self):
        got = [self.hl.spans(i, t) for i, t in enumerate(self.lines)]
        self.assertEqual(got, reference(self.lang, self.lines))

    def test_edit_inside_a_comment_retokenizes_one_line(self):
        n = self.hl.tokenized
        self.lines[55] = "still comment, longer now"
        self.hl.invalidate(55)
        self.screen()
        self.assertEqual(self.hl.tokenized - n, 1)

    def test_closing_the_comment_early_retokenizes_until_the_state_settles(self):
        n = self.hl.tokenized
        self.lines[55] = "now */ closed"          # lines 56-59 become code
        self.hl.invalidate(55)
        self.screen()
        # 55..59 change state; 60 ends in root as before: early stop there
        self.assertEqual(self.hl.tokenized - n, 6)

    def test_opening_a_comment_runs_to_the_old_close(self):
        n = self.hl.tokenized
        self.lines[20] = "/* new comment"
        self.hl.invalidate(20)
        self.screen()
        # 20..49 become comment; line 50 ended inside a comment before too
        # (its opener is now text): the states re-join there
        self.assertEqual(self.hl.tokenized - n, 31)

    def test_invalidate_of_several_lines_waits_for_the_last(self):
        n = self.hl.tokenized
        self.lines[100] = "let changed = 1"
        self.lines[110] = "let changed = 2"
        self.hl.invalidate(100)
        self.hl.invalidate(110)
        self.screen()
        self.assertEqual(self.hl.tokenized - n, 2)

    def test_inserted_and_deleted_lines_shift_the_states(self):
        n = self.hl.tokenized
        self.lines[30:30] = ["let new1", "let new2"]
        self.hl.invalidate(29)
        self.screen()
        self.assertLessEqual(self.hl.tokenized - n, 4)
        n = self.hl.tokenized
        del self.lines[70:73]
        self.hl.invalidate(69)
        self.screen()
        self.assertLessEqual(self.hl.tokenized - n, 3)

    def test_deleting_whole_lines_from_the_first_changed_one(self):
        # delete lines 50..52 (the comment opener among them): new line 50 is
        # old line 53, so line 50's stored state belongs to a deleted line
        del self.lines[50:53]
        self.hl.invalidate(50)
        self.screen()

    def test_random_access_after_an_edit(self):
        self.lines[55] = "now */ closed"
        self.hl.invalidate(55)
        self.assertEqual(self.hl.spans(58, self.lines[58]),
                         reference(self.lang, self.lines)[58])
        self.screen()


class TestFuzz(unittest.TestCase):
    def test_500_random_edits_on_2000_lines(self):
        lg = lang()
        rnd = random.Random(7)
        lines = program(2000, seed=3)
        # no time budget: an approximate (guessed) state is inexact by design
        hl = Highlighter(lg, budget_ms=1e9)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        snippets = ["/*", "*/", "\"", "{", "}", "let", " 12 ", "// c", "\\\"", "x"]
        for step in range(500):
            kind = rnd.random()
            i = rnd.randrange(len(lines))
            if kind < 0.5:              # change one line
                t = lines[i]
                p = rnd.randrange(len(t) + 1)
                lines[i] = t[:p] + rnd.choice(snippets) + t[p + rnd.randrange(3):]
                hl.invalidate(i)
            elif kind < 0.65:           # split a line (Enter)
                t = lines[i]
                p = rnd.randrange(len(t) + 1)
                lines[i:i + 1] = [t[:p], t[p:]]
                hl.invalidate(i)
                hl.invalidate(i + 1)
            elif kind < 0.8 and len(lines) > 10:   # join with the next line
                if i + 1 < len(lines):
                    lines[i:i + 2] = [lines[i] + lines[i + 1]]
                    hl.invalidate(i)
            elif kind < 0.9:            # paste several lines
                new = [rnd.choice(snippets) * rnd.randrange(1, 3) for _ in range(rnd.randrange(1, 5))]
                lines[i:i + 1] = [lines[i] + new[0]] + new[1:]
                for k in range(i, i + len(new)):
                    hl.invalidate(k)
            elif len(lines) > 20:       # delete whole lines
                k = rnd.randrange(1, 5)
                del lines[i:i + k]
                hl.invalidate(min(i, len(lines) - 1))
            ref = reference(lg, lines)
            order = list(range(len(lines)))
            if step % 3 == 1:           # a far jump first, then everything
                j = rnd.randrange(len(lines))
                self.assertEqual(hl.spans(j, lines[j]), ref[j], "step %d jump %d" % (step, j))
            elif step % 3 == 2:
                rnd.shuffle(order)
            for k in order:
                self.assertEqual(hl.spans(k, lines[k]), ref[k], "step %d line %d" % (step, k))
            self.assertFalse(hl.approximate)


class TestBudget(unittest.TestCase):
    def big(self, n):
        return ["fn f%d() {" % i if i % 50 == 0 else "  let v = %d" % i
                for i in range(n)]

    def test_jump_beyond_the_budget_is_approximate_then_refined(self):
        lg = lang()
        lines = self.big(30000)
        lines[10] = "/* never closed"       # the exact state: comment to the end
        app = FakeApp()
        refined = []
        hl = Highlighter(lg, app=app, on_refined=lambda: refined.append(1),
                         budget_lines=1000)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        top = 29900
        got = [hl.spans(i, lines[i]) for i in range(top, top + 60)]
        self.assertTrue(hl.approximate)
        # resync: started at the nearest "fn" line, not 29 900 lines earlier
        self.assertLess(hl.tokenized, 200)
        self.assertEqual(got[0], engine.tokenize_line(lg, lines[top],
                                                      engine.tokenize_line(
                                                          lg, lines[top - 1])[1])[0])
        self.assertTrue(app.timers)
        app.run_timers()
        self.assertFalse(hl.approximate)
        self.assertEqual(refined, [1])
        ref = reference(lg, lines)
        self.assertEqual([hl.spans(i, lines[i]) for i in range(top, top + 60)],
                         ref[top:top + 60])
        self.assertEqual(ref[top], [(0, len(lines[top]), "syn.comment")])

    def test_without_an_app_refine_is_explicit_or_on_later_calls(self):
        lg = lang()
        lines = self.big(5000)
        lines[3] = "/* open"
        # a slice of 0.5 ms cannot walk 4000 lines even with the Rust kernel
        # (the first slice runs inside the first spans() call)
        hl = Highlighter(lg, budget_lines=100, budget_ms=0.5)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        hl.spans(4000, lines[4000])
        self.assertTrue(hl.approximate)
        while not hl.refine(ms=50):
            pass
        self.assertFalse(hl.approximate)
        self.assertEqual(hl.spans(4000, lines[4000]), reference(lg, lines)[4000])

    def test_time_budget_also_cuts_the_walk(self):
        lg = lang()
        lines = self.big(20000)
        hl = Highlighter(lg, budget_ms=0.0, app=FakeApp())
        hl.attach(lambda i: lines[i], lambda: len(lines))
        hl.spans(15000, lines[15000])
        self.assertTrue(hl.approximate)

    def test_invalidate_drops_the_approximate_chain(self):
        lg = lang()
        lines = self.big(5000)
        hl = Highlighter(lg, budget_lines=100, app=FakeApp())
        hl.attach(lambda i: lines[i], lambda: len(lines))
        hl.spans(4000, lines[4000])
        self.assertTrue(hl.approximate)
        hl.invalidate(10)
        self.assertFalse(hl.approximate)


class TestUnattached(unittest.TestCase):
    def test_unseen_predecessor_starts_from_root(self):
        lg = lang()
        hl = Highlighter(lg)
        self.assertEqual(hl.spans(0, "/* open"), [(0, 7, "syn.comment")])
        # line 1 continues the comment (top-down)
        self.assertEqual(hl.spans(1, "text"), [(0, 4, "syn.comment")])
        # a jump to an unseen line: root
        self.assertEqual(hl.spans(40, "let"), [(0, 3, "syn.keyword")])
        n = hl.tokenized
        self.assertEqual(hl.spans(40, "let"), [(0, 3, "syn.keyword")])
        self.assertEqual(hl.tokenized, n)

    def test_invalidate_without_attach(self):
        lg = lang()
        lines = ["let a", "/* x", "y */", "let b"]
        hl = Highlighter(lg)
        for i, t in enumerate(lines):
            hl.spans(i, t)
        lines[1] = "let x"
        hl.invalidate(1)
        self.assertEqual([hl.spans(i, t) for i, t in enumerate(lines)],
                         reference(lg, lines))


class TestBigSource(unittest.TestCase):
    def test_jump_to_the_end_of_100000_lines(self):
        lg = lang()
        lines = ["fn f%d() { let x = \"s\" }" % i if i % 40 == 0 else
                 "  let y%d = %d // c" % (i, i) for i in range(100000)]
        hl = Highlighter(lg, app=FakeApp())
        hl.attach(lambda i: lines[i], lambda: len(lines))
        t0 = time.perf_counter()
        top = len(lines) - 60
        for i in range(top, len(lines)):
            hl.spans(i, lines[i])
        first = time.perf_counter() - t0
        self.assertTrue(hl.approximate)
        self.assertLess(first, 1.0)   # reported, not a benchmark
        hl.app.run_timers()
        self.assertFalse(hl.approximate)
        ref_state = None
        for t in lines[:top]:
            ref_state = engine.tokenize_line_ids(lg, t, ref_state)[1]
        self.assertEqual(hl.state(top), ref_state)


class TestCompactCache(unittest.TestCase):
    """G2: cached lines share their span tuples, lines without tokens share
    one empty list, and the bulk walk (nothing stored past the frontier)
    keeps the bookkeeping of the per-line one."""

    def test_span_tuples_are_shared_between_lines(self):
        lg = lang()
        lines = ["  let x = 1", "  let x = 1", "", "", "fn f() {", "}"]
        hl = Highlighter(lg, budget_ms=1e9)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        got = [hl.spans(i, t) for i, t in enumerate(lines)]
        self.assertEqual(got, reference(lg, lines))
        self.assertIsNot(got[0], got[1])
        for a, b in zip(got[0], got[1]):
            self.assertIs(a, b)
        self.assertEqual(got[2], [])
        self.assertIs(got[2], got[3])

    def test_span_memo_is_bounded_by_the_window(self):
        lg = lang()
        lines = ["let v%d = %d" % (i, i) + " " * (i % 50) + "x" * (i % 7)
                 for i in range(400)]
        hl = Highlighter(lg, window=16, budget_ms=1e9)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        for i, t in enumerate(lines):
            self.assertEqual(hl.spans(i, t), reference(lg, [t])[0] if i == 0 else
                             engine.tokenize_line(lg, t, hl.state(i))[0])
            self.assertLessEqual(len(hl._span_memo), 16 + 16)

    def test_bulk_walk_matches_the_reference_states(self):
        lg = lang()
        lines = program(3000, seed=7)
        hl = Highlighter(lg, budget_ms=1e9)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        self.assertEqual(hl.spans(2999, lines[2999]), reference(lg, lines)[2999])
        st = None
        for i, t in enumerate(lines[:2999]):
            st = engine.tokenize_line_ids(lg, t, st)[1]
        self.assertEqual(hl.state(2999), st)
        # an edit far above, then a walk over stored states (early stop path)
        lines[10] = "  /* open"
        hl.invalidate(10)
        self.assertEqual(hl.spans(2999, lines[2999]), reference(lg, lines)[2999])


if __name__ == "__main__":
    unittest.main()

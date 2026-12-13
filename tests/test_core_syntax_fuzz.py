"""Differential fuzz of the Rust tokenizer kernel against
the Python reference tokenizer over every shipped language.

For each language in ``console_ui/syntax/langs``: every sample under
``tests/syntax/<lang>/`` line by line with the state carried (fixtures),
then ``CONUI_SYNTAX_FUZZ_N`` random mutations (default 200; the big run uses
2000): a window of the sample, started in the state Python reaches there,
with characters and lines inserted, deleted, duplicated and swapped, text
spliced from the samples of other languages and random non-ASCII
(combining marks, CJK, emoji, Indic, Arabic, superscripts, connector
punctuation, Kelvin sign, dotted/dotless i, odd spaces; no surrogates).
Spans and end states must equal Python's per line (the kernel with the
Python engine for the lines it declines, as ``engine.tokenize_line_ids``
does) and through ``engine.tokenize_lines_ids`` batches. Skipped without a
kernel. ``CONUI_SYNTAX_FUZZ_SEED`` changes the seed.
"""
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from test_core_syntax import (  # noqa: E402
    SYNTAX_DIR, _Kernel, kernel, py_lines, read_lines, rust_lines)
from console_ui.syntax import _rust, engine  # noqa: E402
from console_ui.syntax.highlight import Highlighter  # noqa: E402

N = int(os.environ.get("CONUI_SYNTAX_FUZZ_N", "200"))
SEED = int(os.environ.get("CONUI_SYNTAX_FUZZ_SEED", "20261211"))
WINDOW = 40

NON_ASCII = [
    "\u00e9", "\u00fc", "\u00df", "\u00f1", "\u0416", "\u4e2d", "\u6587", "\u65e5",
    "\ud55c", "\U0001F600", "\U0001F389", "\u0301", "\u0308", "\u20dd", "\u200d",
    "\ufe0f", "\u00b2", "\u00bd", "\u203f", "\u212a", "\u0130", "\u0131", "\x1c",
    "\u00a0", "\u2028", "\u3000", "\u0627", "\u0915", "\u093f", "\u2167", "\u00c9",
]
ASCII = list("abcdefxyzABCXYZ_0123456789 \t\"'`\\/{}[]()<>=,:;.#@$%-+*!?&|~^")


def language_samples():
    """[(Language, [[lines] per sample])] for every shipped language."""
    out = []
    for name in engine.shipped_names():
        lang = engine.find_language(name)
        d = os.path.join(SYNTAX_DIR, name)
        files = []
        if os.path.isdir(d):
            files = [os.path.join(d, f) for f in sorted(os.listdir(d))
                     if not f.endswith(".tokens") and os.path.isfile(os.path.join(d, f))]
        out.append((lang, [read_lines(f) for f in files]))
    return out


def rand_text(rng, pool_lines):
    k = rng.randrange(4)
    if k == 0:
        return rng.choice(NON_ASCII)
    if k == 1:
        return rng.choice(ASCII)
    src = rng.choice(pool_lines) if pool_lines else ""
    i = rng.randint(0, len(src))
    return src[i:i + rng.randint(1, 10)]


def mutate(rng, lines, pool_lines):
    lines = list(lines) or [""]
    for _ in range(rng.randint(1, 5)):
        k = rng.randrange(len(lines))
        s = lines[k]
        i = rng.randint(0, len(s))
        op = rng.randrange(9)
        if op <= 2:                                   # insert characters
            s = s[:i] + rand_text(rng, pool_lines) + s[i:]
        elif op == 3 and s:                           # delete characters
            s = s[:i] + s[i + rng.randint(1, 4):]
        elif op == 4 and s:                           # duplicate a piece
            j = rng.randint(i, len(s))
            s = s[:i] + s[i:j] * 2 + s[j:]
        elif op == 5:                                 # insert / duplicate a line
            lines.insert(rng.randrange(len(lines) + 1),
                         rng.choice(lines + pool_lines[:1] if pool_lines else lines))
            continue
        elif op == 6 and len(lines) > 1:              # delete a line
            del lines[k]
            continue
        elif op == 7 and len(lines) > 1:              # swap two lines
            j = rng.randrange(len(lines))
            lines[k], lines[j] = lines[j], lines[k]
            continue
        else:                                         # random line
            s = "".join(rand_text(rng, pool_lines) for _ in range(rng.randint(0, 8)))
        lines[k] = s
    return lines


def first_diff(got, want, lines):
    for k, (g, w) in enumerate(zip(got, want)):
        if g != w:
            return "line %d %r:\n  rust %r\n  py   %r" % (k, lines[k], g, w)
    return "length %d != %d" % (len(got), len(want))


@unittest.skipIf(kernel is None, "console_ui_core with syntax_tokenize is not built")
class Fuzz(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.k = _Kernel().__enter__()
        cls.langs = language_samples()
        cls.pool = [ln for _, samples in cls.langs for s in samples for ln in s if ln]

    @classmethod
    def tearDownClass(cls):
        cls.k.__exit__()

    def test_every_shipped_language_has_samples(self):
        self.assertEqual(len(self.langs), len(engine.shipped_names()))
        for lang, samples in self.langs:
            self.assertTrue(samples, lang.name)

    def test_fixtures(self):
        for lang, samples in self.langs:
            full = all(p["rust"] for p in _rust.report(lang))
            for lines in samples:
                want = py_lines(lang, lines)
                self.assertEqual(rust_lines(lang, lines), want, lang.name)
                if full:
                    # coverage: no ASCII line of a fully translated language
                    # goes to Python
                    st = None
                    for ln in lines:
                        r = _rust.tokenize_line(lang, ln, st)
                        if r is None:
                            self.assertFalse(ln.isascii(), (lang.name, ln))
                            r = engine._tokenize_line_py(lang, ln, st)
                        st = r[1]
                spans, ends = engine.tokenize_lines_ids(lang, lines)
                self.assertEqual(list(zip(spans, ends)), want, lang.name)

    def test_mutations(self):
        rng = random.Random(SEED)
        totals = {}
        for lang, samples in self.langs:
            # start states of every sample line (the window starts there)
            starts = []
            for lines in samples:
                st = None
                for k, ln in enumerate(lines):
                    starts.append((lines, k, st))
                    st = engine._tokenize_line_py(lang, ln, st)[1]
            counts = [0, 0]
            for n in range(N):
                lines, k, st = rng.choice(starts)
                window = mutate(rng, lines[k:k + rng.randint(1, WINDOW)], self.pool)
                want = py_lines(lang, window, st)
                got = rust_lines(lang, window, st, counts)
                if got != want:
                    self.fail("%s mutation %d (seed %d), per line: %s"
                              % (lang.name, n, SEED, first_diff(got, want, window)))
                spans, ends = engine.tokenize_lines_ids(lang, window, st)
                got = list(zip(spans, ends))
                if got != want:
                    self.fail("%s mutation %d (seed %d), batch: %s"
                              % (lang.name, n, SEED, first_diff(got, want, window)))
            totals[lang.name] = counts
            self.assertGreater(counts[0], counts[1], "%s: most lines in Rust %r"
                               % (lang.name, counts))
        if os.environ.get("CONUI_SYNTAX_FUZZ_REPORT"):
            for name, (r, p) in sorted(totals.items()):
                print("%-12s rust %7d python %6d (%.1f %% in Rust)"
                      % (name, r, p, 100.0 * r / max(1, r + p)))


class HighlighterWalk(unittest.TestCase):
    """The Highlighter's batched walk (``tokenize_lines_ids`` in chunks)
    gives the states and spans of a line-by-line pass, kernel on or off."""

    def check(self, lang, lines):
        want = py_lines(lang, lines)
        hl = Highlighter(lang, budget_lines=10 ** 9, budget_ms=10 ** 6)
        hl.attach(lambda i: lines[i], lambda: len(lines))
        last = len(lines) - 1
        roles = engine.ROLES
        self.assertEqual(hl.spans(last, lines[last]),
                         [(s, e, roles[t]) for s, e, t in want[last][0]], lang.name)
        for i in range(1, len(lines)):
            self.assertEqual(hl.state(i), want[i - 1][1], (lang.name, i))
        self.assertLessEqual(hl.overscan, hl.tokenized + 1)
        # an edit near the top: the walk re-joins the stored chain
        lines[1] = lines[1] + " x"
        hl.invalidate(1)
        want = py_lines(lang, lines)
        self.assertEqual(hl.spans(last, lines[last]),
                         [(s, e, roles[t]) for s, e, t in want[last][0]], lang.name)
        for i in range(1, len(lines)):
            self.assertEqual(hl.state(i), want[i - 1][1], (lang.name, i))

    def test_every_language(self):
        rng = random.Random(SEED)
        pool = []
        langs = language_samples()
        for _, samples in langs:
            for s in samples:
                pool += [x for x in s if x]
        modes = [False, True] if kernel is not None else [False]
        for on in modes:
            k = _Kernel().__enter__() if on else None
            saved = _rust.ON
            try:
                if not on:
                    _rust.set_enabled(False)
                for lang, samples in langs:
                    lines = []
                    for s in samples:
                        lines += s
                    lines = mutate(rng, lines * 3, pool)
                    with self.subTest(lang=lang.name, kernel=on):
                        self.check(lang, lines)
            finally:
                if k is not None:
                    k.__exit__()
                _rust.set_enabled(saved)


if __name__ == "__main__":
    unittest.main()

"""The Rust tokenizer kernel (``console_ui_core.
syntax_tokenize``, glue in ``console_ui/syntax/_rust.py``) against the
Python reference tokenizer (``engine._tokenize_line_py``).

Whatever ``CONUI_CORE`` says, the kernel is pinned to the reference here:
spans and end states, line by line with the state carried, over the samples
of every language with a sample directory (``tests/syntax/<lang>/``, the two
engine test languages included) and over random mutations of them; the
batch call against the per-line call; the pattern translator over a table
of constructs on random strings; the lines and programs that must go to
Python (and still give the same result). Skipped when the extension is not
built or has no syntax kernel (an older wheel with the same CORE_ABI).
The big differential fuzz over all languages is phase F2.
"""
import os
import random
import sys
import types
import unittest
import warnings

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import _accel  # noqa: E402
from console_ui.syntax import _rust, engine  # noqa: E402

try:
    import console_ui_core as kernel
except ImportError:
    kernel = None
if kernel is not None and (getattr(kernel, "syntax_tokenize", None) is None
                           or getattr(kernel, "CORE_ABI", None) != _accel.CORE_ABI):
    kernel = None

SYNTAX_DIR = os.path.join(REPO, "tests", "syntax")
ENGINE_DIR = os.path.join(SYNTAX_DIR, "_engine")
N_MUT = int(os.environ.get("CONUI_SYNTAX_MUTATIONS", "300"))

#: Characters mutations insert: ASCII, Latin, CJK, an astral emoji, a
#: combining mark, superscript two (No: \w in Python, not in Rust), Kelvin
#: sign, dotted/dotless i, information separator (\s in Python only),
#: no-break space, line separator, zero-width joiner.
POOL = (list("abcxyzABC_019 \t\"'\\/{}[]()<>=,:;.#@$%-+*!?&|~`^")
        + ["\u00e9", "\u00fc", "\u4e2d", "\U0001F600", "\u0301", "\u00b2",
           "\u212a", "\u0130", "\u0131", "\x1c", "\u00a0", "\u2028", "\u200d"])


class _Kernel(object):
    """Make the kernel the active syntax backend for the duration of a test
    (also under CONUI_CORE=py or CONUI_SYNTAX_RUST=0)."""

    def __enter__(self):
        self.core, self.on = _accel.core, _rust.ON
        if _accel.core is None or getattr(_accel.core, "syntax_tokenize", None) is None:
            _accel.core = kernel
        _rust.set_enabled(True)
        return self

    def __exit__(self, *exc):
        _accel.core = self.core
        _rust.set_enabled(self.on)


def py_lines(lang, lines, state=None):
    out = []
    for line in lines:
        spans, state = engine._tokenize_line_py(lang, line, state)
        out.append((spans, state))
    return out


def rust_lines(lang, lines, state=None, counts=None):
    """Per line through the kernel, Python for the lines it declines."""
    out = []
    for line in lines:
        r = _rust.tokenize_line(lang, line, state)
        if r is None:
            r = engine._tokenize_line_py(lang, line, state)
            if counts is not None:
                counts[1] += 1
        elif counts is not None:
            counts[0] += 1
        spans, state = r
        out.append((spans, state))
    return out


def samples():
    """[(language key, [sample paths])] as the golden runner finds them: the
    folder name is the language, except in ``_engine`` (test-only
    definitions next to their samples) where the file extension is."""
    out = {}
    for folder in sorted(os.listdir(SYNTAX_DIR)):
        d = os.path.join(SYNTAX_DIR, folder)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if not os.path.isfile(p) or f.endswith(".tokens"):
                continue
            if folder == "_engine":
                if f.endswith(".json"):
                    continue
                key = os.path.splitext(f)[1]
            else:
                key = folder
            out.setdefault(key, []).append(p)
    return sorted(out.items())


def read_lines(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    return [x[:-1] if x.endswith("\r") else x for x in text.split("\n")]


def mutate(rng, lines):
    lines = list(lines)
    for _ in range(rng.randint(1, 4)):
        k = rng.randrange(len(lines))
        s = lines[k]
        op = rng.randrange(6)
        i = rng.randint(0, len(s))
        if op == 0:
            s = s[:i] + rng.choice(POOL) + s[i:]
        elif op == 1 and s:
            s = s[:i] + s[i + 1:]
        elif op == 2 and s:
            j = rng.randint(i, len(s))
            s = s[:i] + s[i:j] * 2 + s[j:]
        elif op == 3:
            src = rng.choice(lines)
            j = rng.randint(0, len(src))
            s = s[:i] + src[j:j + rng.randint(1, 8)] + s[i:]
        elif op == 4:
            lines.insert(rng.randrange(len(lines) + 1), rng.choice(lines))
            continue
        else:
            s = "".join(rng.choice(POOL) for _ in range(rng.randint(0, 12)))
        lines[k] = s
    return lines


@unittest.skipIf(kernel is None, "console_ui_core with syntax_tokenize is not built")
class KernelVsPython(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.k = _Kernel().__enter__()
        cls.mine = []
        for f in ("enga.json", "engb.json"):
            lang = engine.register_language(os.path.join(ENGINE_DIR, f))
            cls.mine.append(lang.name)

    @classmethod
    def tearDownClass(cls):
        for n in cls.mine:
            engine.unregister_language(n)
        cls.k.__exit__()

    def languages(self):
        out = []
        for name, files in samples():
            lang = engine.find_language(name)
            if lang is not None:
                out.append((lang, files))
        return out

    def test_samples_all_lines_in_rust_and_equal(self):
        seen = set()
        for lang, files in self.languages():
            seen.add(lang.name)
            for path in files:
                lines = read_lines(path)
                counts = [0, 0]
                with self.subTest(lang=lang.name, sample=os.path.basename(path)):
                    self.assertEqual(rust_lines(lang, lines, counts=counts), py_lines(lang, lines))
                    if lang.name in ("json", "enga", "engb"):
                        # these use nothing the kernel declines
                        self.assertEqual(counts[1], 0, "lines declined: %r" % counts)
        self.assertTrue({"json", "enga", "engb"} <= seen)

    def test_random_mutations(self):
        rng = random.Random(0xF1)
        for lang, files in self.languages():
            base = [read_lines(p) for p in files]
            counts = [0, 0]
            for n in range(N_MUT):
                lines = mutate(rng, rng.choice(base))
                got = rust_lines(lang, lines, counts=counts)
                want = py_lines(lang, lines)
                if got != want:
                    for k, (g, w) in enumerate(zip(got, want)):
                        if g != w:
                            self.fail("%s mutation %d line %d %r:\nrust %r\npy   %r"
                                      % (lang.name, n, k, lines[k], g, w))
            self.assertGreater(counts[0], counts[1], "%s: most lines run in Rust" % lang.name)

    def test_batch_equals_per_line(self):
        rng = random.Random(7)
        for lang, files in self.languages():
            base = [read_lines(p) for p in files]
            for _ in range(20):
                lines = mutate(rng, rng.choice(base)) * rng.randint(1, 3)
                spans, ends = _rust.tokenize_lines(lang, lines, None)
                want = py_lines(lang, lines)
                self.assertEqual(list(zip(spans, ends)), want, lang.name)
                # from a state in the middle, and through the engine API
                mid = len(lines) // 2
                st = want[mid - 1][1] if mid else None
                got = engine.tokenize_lines_ids(lang, lines[mid:], st)
                self.assertEqual(list(zip(*got)), want[mid:], lang.name)

    def test_engine_dispatch_and_switch(self):
        lang = engine.find_language("json")
        line = '{"a": [1, true, "x\\n"]}'
        want = engine._tokenize_line_py(lang, line, None)
        self.assertEqual(engine.tokenize_line_ids(lang, line), want)
        calls = []
        orig = _rust.tokenize_line

        def spy(*a):
            calls.append(a)
            return orig(*a)
        _rust.tokenize_line = spy
        try:
            engine.tokenize_line_ids(lang, line)
            self.assertEqual(len(calls), 1)
            _rust.set_enabled(False)
            self.assertEqual(engine.tokenize_line_ids(lang, line), want)
            self.assertEqual(len(calls), 1)
        finally:
            _rust.tokenize_line = orig
            _rust.set_enabled(True)
        self.assertEqual(engine.highlight('{"a":\n 1}', lang),
                         [[(0, 1, "syn.punctuation"), (1, 4, "syn.property"),
                           (4, 5, "syn.punctuation")],
                          [(1, 2, "syn.number"), (2, 3, "syn.punctuation")]])


def one_rule(pattern, extra=None, token="keyword", name="zz-tr"):
    rule = {"match": pattern, "token": token}
    if extra:
        rule.update(extra)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)   # [[ and && in classes
        lang = engine.load_language({"schema": 1, "name": name, "states": {
            "root": {"default": "string", "rules": [rule]}}})
        engine._program(lang, engine.root_state(lang))  # compiled while quiet
    return lang


#: Patterns the translator must take (each a one-rule language).
TRANSLATED = [
    "[[]", "[&&]+", "[--]", "[a-]", "[-a]", "[]x]+", "[^]x]+", "[\\]]", "[\\b]",
    "[\\w-]+", "[^\\s\\d]+", "[\\W]", "[\\S]+", "[~~]", "[\\x41-\\x43]+",
    "a{", "a{x}", "{}", "a{,2}b", "a{2,}", "a{2}", "a{1,2}?", "a*?b", "a+?", "a??b",
    "\\Z", "a$", "^a", "\\Aa", "\\bab\\b", "\\Ba", "\\d+", "\\D+", "\\w+", "\\W+",
    "\\s+", "\\S+", "\\0", "\\x41", "\\u00e9", "\\N{BULLET}", "\\<a\\>", "\\/\\'\\\"",
    "[\\101-\\103]", "(?i:sel)", "(?i:[a-c]+)", "(?s:a.b)", "(?m:^a$)",
    "(?i:a(?-i:b))", "a(?#comment)b", "a|", "(?:ab|a)*c", "\\t", "\\.\\*\\+",
    "a(?=b)", "\\w+(?=\\s*\\()", "x(?!y)", "x(?![a-c])", "x(?!\\w)",
    "x(?!\\d)", "x(?!$)", "x(?!.)", "x(?!\\Z)", "(?=x)", "a(?=b)|c(?=d)",
    "(?!)a", "\u00e9+", "[\u00e0-\u00ff]+", "\\u4e2d", "[^\\x00-\\x7f]+",
]

#: Patterns that send their lines to Python (still the same result).
UNTRANSLATED = ["(?<=a)b", "(?<!a)b", "a(?=b)c", "(?:a(?=b))", "a(?!bc)",
                "(?x:a b)", "(?a:\\w)", "(?i:\u00e9)", "(?i:[\u00e0-\u00ff])"]

STRINGS = "abcxyABC_01 \t\"'/\\<>.*+()[]{}~&-\u00e9\u00c9\u4e2d\u00b2\u0301\u212a\u0130\u0131\x1c\u2022\x08"


@unittest.skipIf(kernel is None, "console_ui_core with syntax_tokenize is not built")
class Translator(unittest.TestCase):
    def setUp(self):
        self.k = _Kernel().__enter__()
        self.rng = random.Random(42)

    def tearDown(self):
        self.k.__exit__()

    def texts(self, n=300):
        out = ["", "sel SEL Sel", "a{x}b{2}", "ab abc ab\u00e9", "x( xy x x1", "aaab"]
        for _ in range(n):
            out.append("".join(self.rng.choice(STRINGS) for _ in range(self.rng.randint(0, 14))))
        return out

    def check(self, pattern, extra=None):
        lang = one_rule(pattern, extra)
        declined = 0
        for t in self.texts():
            want = engine._tokenize_line_py(lang, t, None)
            r = _rust.tokenize_line(lang, t, None)
            if r is None:
                declined += 1
                r = engine._tokenize_line_py(lang, t, None)
            self.assertEqual(r, want, "pattern %r on %r" % (pattern, t))
        return declined

    def test_translated_patterns_equal(self):
        for p in TRANSLATED:
            with self.subTest(pattern=p):
                _rust.translate("(" + p + ")")       # does not raise
                self.check(p)

    def test_translated_patterns_run_in_rust_on_ascii(self):
        for p in TRANSLATED:
            lang = one_rule(p)
            r = _rust.tokenize_line(lang, "sel ab x( a1", None)
            self.assertIsNotNone(r, p)

    def test_untranslated_patterns_go_to_python(self):
        for p in UNTRANSLATED:
            with self.subTest(pattern=p):
                with self.assertRaises(_rust.Untranslatable):
                    _rust.translate("(" + p + ")")
                lang = one_rule(p)
                self.assertIsNone(_rust.tokenize_line(lang, "ab", None))
                self.check(p)

    def test_groups_keywords_and_params_through_the_map(self):
        lang = engine.load_language({
            "schema": 1, "name": "zz-map", "case_insensitive": True,
            "keywords": {"keyword": ["sel", "\u00e9t\u00e9"]},
            "states": {
                "root": [
                    {"match": "(a)(?=(b))", "groups": ["number", "string"]},
                    {"match": "<<([a-z.]+)", "token": "operator", "push": "h",
                     "param": {"group": 1}},
                    {"match": "\\w+", "keywords": True, "token": "variable"}],
                "h": {"default": "string", "rules": [
                    {"match": "^{{param}}$", "token": "operator", "pop": True}]}}})
        lines = ["ab sel SEL x", "<<e.f", "exf", "e.f", "\u00c9T\u00c9 sel", "ab"]
        self.assertEqual(rust_lines(lang, lines), py_lines(lang, lines))
        # the non-ASCII word of a case-insensitive language goes to Python
        self.assertIsNone(_rust.tokenize_line(lang, "\u00c9T\u00c9", None))
        self.assertIsNotNone(_rust.tokenize_line(lang, "ab sel", None))


@unittest.skipIf(kernel is None, "console_ui_core with syntax_tokenize is not built")
class Declines(unittest.TestCase):
    """Lines and states the kernel leaves to Python, and engine life cycle."""

    def setUp(self):
        self.k = _Kernel().__enter__()

    def tearDown(self):
        self.k.__exit__()

    def test_python_lines(self):
        lang = one_rule("\\bab\\b")
        self.assertIsNone(_rust.tokenize_line(lang, "a\nb", None))       # newline
        self.assertIsNone(_rust.tokenize_line(lang, "ab \ud800", None))   # lone surrogate
        self.assertIsNone(_rust.tokenize_line(lang, "ab \u0301", None))   # \b, combining mark
        self.assertIsNotNone(_rust.tokenize_line(lang, "ab \u00e9 \u4e2d", None))
        self.assertEqual(engine.tokenize_line_ids(lang, "ab \ud800"),
                         engine._tokenize_line_py(lang, "ab \ud800", None))
        ci = one_rule("(?i:ab)")
        self.assertIsNone(_rust.tokenize_line(ci, "AB \u00e9", None))     # case folding
        self.assertIsNotNone(_rust.tokenize_line(ci, "AB e", None))
        with self.assertRaises(TypeError):
            engine.tokenize_line_ids(lang, b"ab")                       # as in Python

    def test_offsets_are_code_points(self):
        lang = one_rule("[a-z]+")
        for t in ("\U0001F600ab \u00e9cd", "\u4e2d\u4e2dxy", "ab\u0301cd"):
            self.assertEqual(_rust.tokenize_line(lang, t, None),
                             engine._tokenize_line_py(lang, t, None))

    def test_stack_cap_overflow_is_counted(self):
        lang = engine.load_language({"schema": 1, "name": "zz-cap", "states": {
            "root": [{"match": "\\{", "token": "punctuation", "push": "root"}]}})
        before = engine.stats()["overflow"]
        spans, end = engine.tokenize_line_ids(lang, "{" * 100)
        self.assertEqual(len(end), engine.MAX_FRAMES)
        self.assertEqual(engine.stats()["overflow"] - before, 100 - engine.MAX_FRAMES + 1)
        self.assertIsNotNone(_rust.tokenize_line(lang, "{", None))

    def test_registry_change_drops_the_engine(self):
        host = engine.register_language({"schema": 1, "name": "zz-host2", "states": {
            "root": [{"match": "```(\\w*)", "token": "meta",
                      "embed": {"language_group": 1, "end": "^```$", "end_token": "meta"}}]}})
        try:
            _, end = engine.tokenize_line_ids(host, "```zzlate2")
            self.assertEqual(end[-1][0], "")
            ctx = host._rust_ctx
            engine.register_language({"schema": 1, "name": "zzlate2", "states": {
                "root": [{"match": "[0-9]", "token": "number"}]}})
            try:
                _, end = engine.tokenize_line_ids(host, "```zzlate2")
                self.assertEqual(end[-1][0], "zzlate2")
                self.assertIsNot(host._rust_ctx, ctx)
                self.assertEqual(engine.tokenize_line_ids(host, "1", end)[0], [(0, 1, 9)])
            finally:
                engine.unregister_language("zzlate2")
        finally:
            engine.unregister_language("zz-host2")

    def test_full_tables_start_a_new_engine(self):
        lang = one_rule("a")
        self.assertIsNotNone(_rust.tokenize_line(lang, "a", None))
        ctx = lang._rust_ctx
        self.assertGreater(ctx.core.syntax_size(ctx.eng), 0)
        self.assertFalse(ctx.resolve(4, None))          # what a Reset answer does
        self.assertIsNone(lang.__dict__.get("_rust_ctx"))
        self.assertIsNotNone(_rust.tokenize_line(lang, "a", None))

    def test_state_lists_and_foreign_states(self):
        lang = engine.find_language("json")
        st = [("json", "string", None, None)]
        want = engine._tokenize_line_py(lang, 'ab"', st)
        self.assertEqual(engine.tokenize_line_ids(lang, 'ab"', st), want)
        # a frame of a language that is not registered: code
        st = (("json", "root", None, None), ("", "code", None, ("json", 0)))
        self.assertEqual(engine.tokenize_line_ids(lang, "x y", st),
                         engine._tokenize_line_py(lang, "x y", st))


class Fallback(unittest.TestCase):
    """Without the kernel (CONUI_CORE=py, an older wheel) nothing changes."""

    def test_switched_off_uses_python(self):
        on = _rust.ON
        try:
            _rust.set_enabled(False)
            self.assertFalse(_rust.enabled())
            lang = engine.find_language("json")
            self.assertEqual(engine.tokenize_line_ids(lang, '{"a": 1}'),
                             engine._tokenize_line_py(lang, '{"a": 1}', None))
        finally:
            _rust.set_enabled(on)

    def test_no_core(self):
        saved, on = _accel.core, _rust.ON
        try:
            _accel.core = None
            self.assertFalse(_rust.available())
            self.assertFalse(_rust.set_enabled(True))
            lang = engine.load_language({"schema": 1, "name": "zz-nocore", "states": {
                "root": [{"match": "a", "token": "keyword"}]}})
            self.assertIsNone(_rust.tokenize_line(lang, "a", None))
            self.assertEqual(engine.tokenize_line_ids(lang, "ba"), ([(1, 2, 2)], engine.root_state(lang)))
        finally:
            _accel.core = saved
            _rust.set_enabled(on)

    def test_default_is_on_when_available(self):
        """G2 gate decision: the kernel is the default tokenizer for every
        language whenever the loaded core has it; CONUI_SYNTAX_RUST=0 (or
        off/no/false) switches it off."""
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); "
                "from console_ui.syntax import _rust; "
                "print(int(_rust.available()), int(_rust.enabled()))" % REPO)
        for value, want_on in ((None, True), ("", True), ("1", True), ("0", False),
                               ("off", False), ("no", False), ("false", False)):
            env = dict(os.environ)
            env.pop("CONUI_SYNTAX_RUST", None)
            if value is not None:
                env["CONUI_SYNTAX_RUST"] = value
            out = subprocess.check_output([sys.executable, "-c", code], env=env)
            avail, on = out.decode().split()
            self.assertEqual(on == "1", want_on and avail == "1", (value, out))


class Linter(unittest.TestCase):
    """tools/syntax_check.py --rust / --strict (translation is checked even
    without the kernel)."""

    def run_tool(self, *args):
        import contextlib
        import io
        import json
        import tempfile
        sys.path.insert(0, os.path.join(REPO, "tools"))
        try:
            import syntax_check
        finally:
            sys.path.pop(0)
        d = tempfile.mkdtemp()
        path = os.path.join(d, "zzlb.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"schema": 1, "name": "zzlb", "states": {
                "root": [{"match": "(?<![a-z])[0-9]+", "token": "number"},
                         {"match": "\\w+", "token": "variable", "push": "s"}],
                "s": [{"match": "x", "token": "keyword", "pop": True}]}}, f)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = syntax_check.main([path] + list(args))
        os.remove(path)
        os.rmdir(d)
        return code, buf.getvalue()

    def test_plain_output_unchanged(self):
        code, out = self.run_tool()
        self.assertEqual((code, out), (0, "1 file(s) clean\n"))

    def test_rust_report(self):
        code, out = self.run_tool("--rust")
        self.assertEqual(code, 0)
        self.assertIn("zzlb: 1/2 programs in Rust", out)
        self.assertIn("python-only state 'root': untranslatable: lookbehind", out)

    def test_strict_and_json(self):
        code, _ = self.run_tool("--strict")
        self.assertEqual(code, 1)
        code, out = self.run_tool("--rust", "--json")
        import json
        obj = json.loads(out)
        self.assertEqual(code, 0)
        progs = {p["program"]: p for p in obj["rust"]["zzlb"]}
        self.assertFalse(progs["state 'root'"]["rust"])
        self.assertTrue(progs["state 's'"]["rust"])


if __name__ == "__main__":
    unittest.main()

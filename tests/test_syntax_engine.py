"""
Tokenizer of console_ui.syntax: span format, multi-line
states, keywords, groups, push/pop/next, include, embeds with guards (nested,
unknown language), param states (heredocs) and their LRU, eol_pop, the
zero-width guard, the stack cap, the line cap and the language registry.
"""
import os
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

from console_ui.syntax import engine  # noqa: E402
from console_ui.syntax.tokens import TOKENS  # noqa: E402

ENGINE_DIR = os.path.join(REPO, "tests", "syntax", "_engine")


def lang_of(states, name="t", **extra):
    d = {"schema": 1, "name": name, "states": states}
    d.update(extra)
    return engine.load_language(d)


def names(spans):
    """id spans -> [(start, end, token name)]."""
    return [(s, e, TOKENS[t]) for s, e, t in spans]


def tok(lang, text, state=None):
    spans, end = engine.tokenize_line_ids(lang, text, state)
    return names(spans), end


def pieces(lang, text, state=None):
    """[(text piece, token)] - easier to read in assertions."""
    spans, end = engine.tokenize_line_ids(lang, text, state)
    return [(text[s:e], TOKENS[t]) for s, e, t in spans], end


def lines(lang, text):
    """[(pieces, end_state)] per line."""
    out = []
    state = None
    for line in text.split("\n"):
        p, state = pieces(lang, line, state)
        out.append((p, state))
    return out


TDQ = {
    "root": [
        {"match": "#.*$", "token": "comment"},
        {"match": "\"\"\"", "token": "string", "push": "tdq"},
        {"match": "[a-z]+", "keywords": True, "token": "variable"},
        {"match": "[0-9]+", "token": "number"},
    ],
    "tdq": {"default": "string", "rules": [
        {"match": "\"\"\"", "token": "string", "pop": True},
        {"match": "\\\\.", "token": "string.escape"},
    ]},
}


class TestSpans(unittest.TestCase):
    def setUp(self):
        self.lang = lang_of(TDQ, keywords={"keyword": ["if"], "constant": ["none"]})

    def test_roles_at_the_api_edge(self):
        spans, end = engine.tokenize_line(self.lang, "if x 12")
        self.assertEqual(spans, [(0, 2, "syn.keyword"), (3, 4, "syn.variable"),
                                 (5, 7, "syn.number")])
        self.assertEqual(end, engine.root_state(self.lang))
        self.assertEqual(engine.root_state(self.lang), (("t", "root", None, None),))

    def test_untokenized_text_is_omitted(self):
        self.assertEqual(pieces(self.lang, "  ++ 1")[0], [("1", "number")])

    def test_adjacent_equal_tokens_merge(self):
        self.assertEqual(tok(self.lang, "12ab34")[0],
                         [(0, 2, "number"), (2, 4, "variable"), (4, 6, "number")])
        lang = lang_of({"root": [{"match": "[0-9]", "token": "number"}]})
        self.assertEqual(tok(lang, "123 45")[0], [(0, 3, "number"), (4, 6, "number")])

    def test_keywords_and_fallback(self):
        self.assertEqual(pieces(self.lang, "if none nonee")[0],
                         [("if", "keyword"), ("none", "constant"), ("nonee", "variable")])

    def test_case_insensitive_keywords(self):
        lang = lang_of({"root": [{"match": "[A-Za-z]+", "keywords": True}]},
                       case_insensitive=True, keywords={"keyword": ["Select"]})
        self.assertEqual(pieces(lang, "SELECT select SeLeCt other")[0],
                         [("SELECT", "keyword"), ("select", "keyword"),
                          ("SeLeCt", "keyword")])
        cs = lang_of({"root": [{"match": "[A-Za-z]+", "keywords": True}]},
                     keywords={"keyword": ["Select"]})
        self.assertEqual(pieces(cs, "SELECT Select")[0], [("Select", "keyword")])

    def test_empty_line(self):
        self.assertEqual(tok(self.lang, ""), ([], engine.root_state(self.lang)))

    def test_state_is_hashable(self):
        _, end = tok(self.lang, 'x """ open')
        self.assertEqual(hash(end), hash(tuple(end)))
        self.assertEqual(end, (("t", "root", None, None), ("t", "tdq", None, None)))

    def test_language_by_name(self):
        engine.register_language({"schema": 1, "name": "zz-by-name", "states": {
            "root": [{"match": "a", "token": "keyword"}]}})
        try:
            self.assertEqual(engine.tokenize_line("zz-by-name", "a")[0],
                             [(0, 1, "syn.keyword")])
        finally:
            engine.unregister_language("zz-by-name")
        with self.assertRaisesRegex(ValueError, "unknown language 'zz-by-name'"):
            engine.tokenize_line("zz-by-name", "a")

    def test_highlight(self):
        out = engine.highlight('if 1\r\n"""a\n\\n"""2', self.lang)
        self.assertEqual(out, [
            [(0, 2, "syn.keyword"), (3, 4, "syn.number")],
            [(0, 4, "syn.string")],
            [(0, 2, "syn.string.escape"), (2, 5, "syn.string"), (5, 6, "syn.number")],
        ])
        self.assertEqual(engine.highlight("", self.lang), [[]])
        self.assertEqual(len(engine.highlight("1\n", self.lang)), 2)


class TestMultiLine(unittest.TestCase):
    def test_string_continues_on_next_lines(self):
        lang = lang_of(TDQ, keywords={"keyword": ["if"]})
        out = lines(lang, 'a = """first\nmiddle \\t # no comment\nlast""" 7\n# c')
        self.assertEqual(out[0][0], [("a", "variable"), ('"""first', "string")])
        self.assertEqual(out[0][1][-1][1], "tdq")
        self.assertEqual(out[1][0], [("middle ", "string"), ("\\t", "string.escape"),
                                     (" # no comment", "string")])
        self.assertEqual(out[1][1][-1][1], "tdq")
        self.assertEqual(out[2][0], [('last"""', "string"), ("7", "number")])
        self.assertEqual(out[2][1], engine.root_state(lang))
        self.assertEqual(out[3][0], [("# c", "comment")])

    def test_eol_pop(self):
        lang = lang_of({
            "root": [{"match": "^#", "token": "meta", "push": "pp"},
                     {"match": "[0-9]+", "token": "number"}],
            "pp": {"default": "meta", "eol_pop": True, "rules": [
                {"match": "\"", "token": "string", "push": "str"},
                {"match": "[0-9]+", "token": "number"}]},
            "str": {"default": "string", "eol_pop": True, "rules": [
                {"match": "\"", "token": "string", "pop": True}]},
        })
        out = lines(lang, '#define X 1 "abc\n2')
        self.assertEqual(out[0][0], [("#define X ", "meta"), ("1", "number"),
                                     (" ", "meta"), ('"abc', "string")])
        # both eol_pop frames popped at the end of the line
        self.assertEqual(out[0][1], engine.root_state(lang))
        self.assertEqual(out[1][0], [("2", "number")])

    def test_eol_pop_stops_at_a_frame_without_it(self):
        lang = lang_of({
            "root": [{"match": "/\\*", "token": "comment", "push": "c"}],
            "c": {"default": "comment", "rules": [
                {"match": "\\*/", "token": "comment", "pop": True},
                {"match": "@", "token": "meta", "push": "tag"}]},
            "tag": {"default": "meta", "eol_pop": True, "rules": []},
        })
        _, end = tok(lang, "/* x @tag")
        self.assertEqual([f[1] for f in end], ["root", "c"])

    def test_dollar_rule_runs_at_the_end_of_every_line(self):
        lang = lang_of({
            "root": [{"match": "<", "token": "tag", "push": "inner"}],
            "inner": {"default": "string", "rules": [
                {"match": "$", "token": None, "pop": True}]},
        })
        self.assertEqual(tok(lang, "<abc"), ([(0, 1, "tag"), (1, 4, "string")],
                                             engine.root_state(lang)))
        self.assertEqual(tok(lang, "<")[1], engine.root_state(lang))
        self.assertEqual(tok(lang, "", (("t", "root", None, None),
                                         ("t", "inner", None, None)))[1],
                         engine.root_state(lang))


class TestActions(unittest.TestCase):
    def test_groups_with_null_and_default(self):
        lang = lang_of({
            "root": [{"match": "(def)(\\s+)([a-z]+)", "groups": ["keyword", None, "function"]},
                     {"match": "\\[", "token": "punctuation", "push": "inner"}],
            "inner": {"default": "string", "rules": [
                {"match": "(a)-(b)", "groups": [None, "number"]},
                {"match": "\\]", "token": "punctuation", "pop": True}]},
        })
        self.assertEqual(pieces(lang, "def  foo")[0],
                         [("def", "keyword"), ("foo", "function")])
        # null group and the text between groups get the state's default
        self.assertEqual(pieces(lang, "[xa-by]")[0],
                         [("[", "punctuation"), ("xa-", "string"), ("b", "number"),
                          ("y", "string"), ("]", "punctuation")])

    def test_optional_group_that_does_not_take_part(self):
        lang = lang_of({"root": [{"match": "(a)?(b)", "groups": ["keyword", "number"]}]})
        self.assertEqual(pieces(lang, "b ab")[0],
                         [("b", "number"), ("a", "keyword"), ("b", "number")])

    def test_first_rule_wins_at_the_same_position(self):
        lang = lang_of({"root": [{"match": "ab", "token": "keyword"},
                                 {"match": "abc", "token": "string"},
                                 {"match": "b+", "token": "number"}]})
        self.assertEqual(pieces(lang, "abc bb")[0],
                         [("ab", "keyword"), ("bb", "number")])

    def test_leftmost_match_wins(self):
        lang = lang_of({"root": [{"match": "zz", "token": "keyword"},
                                 {"match": "a", "token": "string"}]})
        self.assertEqual(pieces(lang, "xa zz")[0], [("a", "string"), ("zz", "keyword")])

    def test_push_list_next_and_pop_count(self):
        lang = lang_of({
            "root": [{"match": "<", "token": "tag", "push": ["attrs", "name"]}],
            "name": [{"match": "[a-z]+", "token": "tag", "pop": True}],
            "attrs": [{"match": "[a-z]+", "token": "attribute"},
                      {"match": "=", "token": "operator", "push": "value"},
                      {"match": ">", "token": "tag", "pop": True}],
            "value": [{"match": "\"", "token": "string", "next": "str"}],
            "str": {"default": "string", "rules": [
                {"match": "(\")(>)", "groups": ["string", "tag"], "pop": 2},
                {"match": "\"", "token": "string", "pop": True}]},
        })
        p, end = pieces(lang, '<a href="x" title="y">z')
        self.assertEqual(p, [("<a", "tag"), ("href", "attribute"), ("=", "operator"),
                             ('"x"', "string"), ("title", "attribute"), ("=", "operator"),
                             ('"y"', "string"), (">", "tag")])
        self.assertEqual(end, engine.root_state(lang))
        _, mid = tok(lang, '<a b="x')
        self.assertEqual([f[1] for f in mid], ["root", "attrs", "str"])

    def test_pop_never_removes_the_bottom_frame(self):
        lang = lang_of({"root": [{"match": "\\)", "token": "punctuation", "pop": 3}]})
        self.assertEqual(tok(lang, ")))"), ([(0, 3, "punctuation")],
                                            engine.root_state(lang)))

    def test_next_on_the_root_frame(self):
        lang = lang_of({
            "root": [{"match": "---", "token": "meta", "next": "body"}],
            "body": {"default": "string", "rules": [
                {"match": "---", "token": "meta", "next": "root"}]},
        })
        out = lines(lang, "---\ntext\n--- x")
        self.assertEqual(out[0][1], (("t", "body", None, None),))
        self.assertEqual(out[1][0], [("text", "string")])
        self.assertEqual(out[2][1], engine.root_state(lang))

    def test_include_is_inlined_in_order(self):
        lang = lang_of({
            "root": [{"match": "a", "token": "keyword"}, {"include": "more"},
                     {"match": "[a-z]", "token": "variable"}],
            "more": {"default": "error", "rules": [{"match": "b", "token": "number"},
                                                   {"match": "x", "token": None}]},
        })
        # the included null token takes the *including* state's default (none)
        self.assertEqual(pieces(lang, "abcx")[0],
                         [("a", "keyword"), ("b", "number"), ("c", "variable")])

    def test_zero_width_push_then_pop(self):
        lang = lang_of({
            "root": [{"match": "(?=%)", "token": None, "push": "pct"}],
            "pct": [{"match": "%[a-z]+", "token": "label", "pop": True},
                    {"match": "%", "token": "error", "pop": True}],
        })
        self.assertEqual(pieces(lang, "a %done %")[0],
                         [("%done", "label"), ("%", "error")])


class TestZeroWidthGuard(unittest.TestCase):
    def test_empty_match_without_stack_change_advances(self):
        lang = lang_of({"root": {"default": "string", "rules": [
            {"match": "x*", "token": "keyword"}]}})
        self.assertEqual(pieces(lang, "abxxc")[0],
                         [("ab", "string"), ("xx", "keyword"), ("c", "string")])
        lang = lang_of({"root": [{"match": "(?=a)", "token": "keyword"}]})
        self.assertEqual(tok(lang, "aaa"), ([], engine.root_state(lang)))

    def test_push_pop_loop_terminates(self):
        lang = lang_of({
            "root": {"default": "comment", "rules": [
                {"match": "(?=a)", "token": None, "push": "s"}]},
            "s": {"default": "string", "rules": [
                {"match": "(?=a)", "token": None, "pop": True}]},
        })
        spans, end = engine.tokenize_line_ids(lang, "aaa")
        # 8 stack changes allowed per position, then one character advances
        self.assertEqual(sum(e - s for s, e, _ in spans), 3)
        self.assertIn(len(end), (1, 2))

    def test_endless_zero_width_push(self):
        lang = lang_of({"root": [{"match": "", "token": None, "push": "root"}]})
        spans, end = engine.tokenize_line_ids(lang, "abc")
        self.assertEqual(spans, [])
        self.assertLessEqual(len(end), engine.MAX_FRAMES)
        _, end = engine.tokenize_line_ids(lang, "")
        self.assertEqual(len(end), 1 + engine.MAX_EMPTY)

    def test_zero_width_end_at_eol(self):
        lang = lang_of({"root": [{"match": "$", "token": None, "push": "x"}],
                        "x": [{"match": "$", "token": None, "pop": True}]})
        spans, end = engine.tokenize_line_ids(lang, "abc")
        self.assertEqual(spans, [])


class TestCaps(unittest.TestCase):
    def test_stack_cap(self):
        lang = lang_of({"root": [{"match": "\\{", "token": "punctuation", "push": "root"},
                                 {"match": "\\}", "token": "punctuation", "pop": True}]})
        before = engine.stats()["overflow"]
        spans, end = engine.tokenize_line_ids(lang, "{" * 100)
        self.assertEqual(len(end), engine.MAX_FRAMES)
        self.assertEqual(engine.stats()["overflow"] - before, 100 - engine.MAX_FRAMES + 1)
        self.assertEqual(names(spans), [(0, 100, "punctuation")])
        _, end = engine.tokenize_line_ids(lang, "}" * 40, end)
        self.assertEqual(end, engine.root_state(lang))

    def test_push_list_stops_at_the_cap(self):
        lang = lang_of({"root": [{"match": "x", "token": "keyword", "push": ["root", "root"]}]})
        _, end = engine.tokenize_line_ids(lang, "x" * 20)
        self.assertEqual(len(end), engine.MAX_FRAMES)

    def test_line_cap(self):
        lang = lang_of({
            "root": [{"match": "[a-z]+", "token": "variable"},
                     {"match": "\"", "token": "string", "push": "s"}],
            "s": {"default": "string", "rules": [{"match": "\"", "token": "string",
                                                   "pop": True}]},
        })
        n = engine.MAX_LINE
        text = "a " * (n // 2 - 1) + '"x' + ' "' + "b" * 10000
        spans, end = engine.tokenize_line_ids(lang, text)
        # the string opened before the cap runs to the end of the line
        self.assertEqual(names(spans[-1:]), [(n - 2, len(text), "string")])
        self.assertEqual([f[1] for f in end], ["root", "s"])
        # in root (no default) the text after the cap is left untokenized
        spans, end = engine.tokenize_line_ids(lang, "ab " * 10000)
        self.assertLessEqual(spans[-1][1], n)
        self.assertEqual(end, engine.root_state(lang))


class TestParam(unittest.TestCase):
    def setUp(self):
        self.lang = lang_of({
            "root": [{"match": "<<([A-Za-z.]+)", "token": "operator", "push": "here",
                      "param": {"group": 1}},
                     {"match": "[a-z]+", "token": "variable"}],
            "here": {"default": "string", "rules": [
                {"match": "^{{param}}$", "token": "operator", "pop": True},
                {"match": "\\$[a-z]+", "token": "variable"}]},
        })

    def test_heredoc(self):
        out = lines(self.lang, "cat <<EOF\nbody $x\n EOF\nEOFX\nEOF\nafter")
        self.assertEqual(out[0][0], [("cat", "variable"), ("<<EOF", "operator")])
        self.assertEqual(out[0][1][-1], ("t", "here", "EOF", None))
        self.assertEqual(out[1][0], [("body ", "string"), ("$x", "variable")])
        self.assertEqual(out[2][0], [(" EOF", "string")])
        self.assertEqual(out[3][0], [("EOFX", "string")])
        self.assertEqual(out[4][0], [("EOF", "operator")])
        self.assertEqual(out[4][1], engine.root_state(self.lang))
        self.assertEqual(out[5][0], [("after", "variable")])

    def test_param_is_escaped(self):
        out = lines(self.lang, "<<E.F\nEXF\nE.F")
        self.assertEqual(out[0][1][-1][2], "E\\.F")
        self.assertEqual(out[1][0], [("EXF", "string")])
        self.assertEqual(out[2][1], engine.root_state(self.lang))

    def test_nested_different_params(self):
        lang = lang_of({
            "root": [{"match": "<<([A-Z]+)", "token": "operator", "push": "here",
                      "param": {"group": 1}}],
            "here": {"default": "string", "rules": [
                {"match": "^{{param}}$", "token": "operator", "pop": True},
                {"match": "<<([A-Z]+)", "token": "operator", "push": "here",
                 "param": {"group": 1}}]},
        })
        out = lines(lang, "<<A\n<<B\nA\nB\nA")
        self.assertEqual([f[2] for f in out[1][1]], [None, "A", "B"])
        self.assertEqual(out[2][0], [("A", "string")])
        self.assertEqual([f[2] for f in out[3][1]], [None, "A"])
        self.assertEqual(out[4][1], engine.root_state(lang))

    def test_param_programs_are_lru_capped(self):
        state = None
        for i in range(engine.PARAM_PROGRAMS + 40):
            _, st = engine.tokenize_line_ids(self.lang, "<<D%s" % "".join(
                chr(97 + int(c)) for c in str(i)))
            engine.tokenize_line_ids(self.lang, "x", st)
            state = st
        self.assertLessEqual(len(self.lang._param_programs), engine.PARAM_PROGRAMS)
        # an evicted value compiles again
        _, st = engine.tokenize_line_ids(self.lang, "<<Da")
        self.assertEqual(engine.tokenize_line_ids(self.lang, "Da", st)[1],
                         engine.root_state(self.lang))
        self.assertIsNotNone(state)


class TestEmbed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.host = engine.register_language({
            "schema": 1, "name": "zz-host", "states": {
                "root": [
                    {"match": "```(\\w*)", "token": "meta",
                     "embed": {"language_group": 1, "end": "^```$", "end_token": "meta"}},
                    {"match": "<s>", "token": "tag",
                     "embed": {"language": "zz-inner", "end": "</s>", "end_token": "tag"}},
                    {"match": "[a-z]+", "token": "variable"},
                ]}})
        cls.inner = engine.register_language({
            "schema": 1, "name": "zz-inner", "aliases": ["inner"], "extensions": [".inr"],
            "states": {
                "root": [
                    {"match": "\"", "token": "string", "push": "str"},
                    {"match": "\\[\\[", "token": "punctuation",
                     "embed": {"language": "zz-host", "end": "\\]\\]",
                               "end_token": "punctuation"}},
                    {"match": "[0-9]+", "token": "number"},
                    {"match": "\\)", "token": "punctuation", "pop": 5},
                    {"match": "!", "token": "operator", "next": "bang"},
                ],
                "str": {"default": "string", "rules": [
                    {"match": "\"", "token": "string", "pop": True}]},
                "bang": {"default": "error", "rules": [
                    {"match": "!", "token": "operator", "next": "root"}]},
            }})

    @classmethod
    def tearDownClass(cls):
        engine.unregister_language("zz-host")
        engine.unregister_language("zz-inner")

    def test_embed_by_name_with_end_guard(self):
        p, end = pieces(self.host, "ab <s>12 \"x</s> cd")
        self.assertEqual(p, [("ab", "variable"), ("<s>", "tag"), ("12", "number"),
                             ('"x', "string"), ("</s>", "tag"), ("cd", "variable")])
        self.assertEqual(end, engine.root_state(self.host))

    def test_embed_from_a_capture_group_over_lines(self):
        out = lines(self.host, "```inr\n1 \"two\n``` 3\n```\nab")
        self.assertEqual(out[0][0], [("```inr", "meta")])
        self.assertEqual(out[0][1][-1], ("zz-inner", "root", None, ("zz-host", 0)))
        self.assertEqual(out[1][0], [("1", "number"), ('"two', "string")])
        self.assertEqual(out[2][0], [("``` 3", "string")])  # end needs a whole line
        self.assertEqual(out[3][0], [("```", "meta")])
        self.assertEqual(out[3][1], engine.root_state(self.host))
        self.assertEqual(out[4][0], [("ab", "variable")])

    def test_embed_by_extension(self):
        # "inr" is no name or alias: found as the extension ".inr"
        p, end = pieces(self.host, "```inr")
        self.assertEqual(end[-1][0], "zz-inner")
        p, end = pieces(self.host, "```inner")
        self.assertEqual(end[-1][0], "zz-inner")

    def test_unknown_embedded_language_is_code(self):
        out = lines(self.host, "```nosuchlang\nanything \"here\n```")
        self.assertEqual(out[0][1][-1], ("", "code", None, ("zz-host", 0)))
        self.assertEqual(out[1][0], [('anything "here', "code")])
        self.assertEqual(out[2][1], engine.root_state(self.host))

    def test_nested_embeds(self):
        p, end = pieces(self.host, "<s>1 [[ab <s>2]] 3</s> x")
        self.assertEqual(p, [("<s>", "tag"), ("1", "number"), ("[[", "punctuation"),
                             ("ab", "variable"), ("<s>", "tag"), ("2", "number"),
                             ("]]", "punctuation"), ("3", "number"), ("</s>", "tag"),
                             ("x", "variable")])
        self.assertEqual(end, engine.root_state(self.host))

    def test_outer_end_closes_inner_embeds(self):
        p, end = pieces(self.host, "<s>[[ab <s>\"str</s> x")
        # the outermost </s> is tried first: it pops everything above it
        self.assertEqual(p[-2:], [("</s>", "tag"), ("x", "variable")])
        self.assertEqual(end, engine.root_state(self.host))
        _, end = tok(self.host, "<s>[[ab <s>\"str")
        self.assertEqual([f[1] for f in end], ["root", "root", "root", "root", "str"])
        self.assertEqual([f[3] for f in end],
                         [None, ("zz-host", 1), ("zz-inner", 0), ("zz-host", 1), None])

    def test_pop_stops_at_the_embedded_root(self):
        p, end = pieces(self.host, "<s>)))")
        self.assertEqual(end[-1], ("zz-inner", "root", None, ("zz-host", 1)))
        p, end = pieces(self.host, "</s>", end)
        self.assertEqual(end, engine.root_state(self.host))

    def test_next_keeps_the_guard(self):
        _, end = tok(self.host, "<s>!abc")
        self.assertEqual(end[-1], ("zz-inner", "bang", None, ("zz-host", 1)))
        p, end = pieces(self.host, "x</s>y", end)
        self.assertEqual(p, [("x", "error"), ("</s>", "tag"), ("y", "variable")])

    def test_language_registered_after_the_state_was_made(self):
        _, end = tok(self.host, "```zzlate")
        self.assertEqual(end[-1][0], "")
        engine.register_language({"schema": 1, "name": "zzlate", "states": {
            "root": [{"match": "[0-9]", "token": "number"}]}})
        try:
            _, end = tok(self.host, "```zzlate")
            self.assertEqual(pieces(self.host, "1", end)[0], [("1", "number")])
        finally:
            engine.unregister_language("zzlate")


class TestEngineSampleLanguages(unittest.TestCase):
    """Spot checks on the test-only languages of tests/syntax/_engine (the
    golden runner covers them line by line)."""

    @classmethod
    def setUpClass(cls):
        cls.a = engine.register_language(os.path.join(ENGINE_DIR, "enga.json"))
        cls.b = engine.register_language(os.path.join(ENGINE_DIR, "engb.json"))

    @classmethod
    def tearDownClass(cls):
        engine.unregister_language("enga")
        engine.unregister_language("engb")

    def test_end_guard_fires_inside_an_open_string_of_a_nested_embed(self):
        p, end = pieces(self.a, '@engb select [[ "open @end let y')
        self.assertEqual(p[-3:], [("@end", "meta"), ("let", "keyword"), ("y", "variable")])
        self.assertEqual(end, engine.root_state(self.a))

    def test_case_insensitive_language(self):
        p, _ = pieces(self.b, "SeLeCt Int FROM t")
        self.assertEqual(p, [("SeLeCt", "keyword"), ("Int", "type"), ("FROM", "keyword")])


class TestRegistry(unittest.TestCase):
    def tearDown(self):
        for n in ("zz-reg", "json"):
            engine.unregister_language(n)

    def test_register_find_replace_unregister(self):
        d = {"schema": 1, "name": "zz-reg", "aliases": ["ZR"], "extensions": [".zrg"],
             "states": {"root": [{"match": "a", "token": "keyword"}]}}
        lang = engine.register_language(d)
        self.assertIs(engine.find_language("zz-reg"), lang)
        self.assertIs(engine.find_language("zr"), lang)
        self.assertIs(engine.find_language(".ZRG"), lang)
        self.assertIs(engine.find_language("zrg"), lang)
        self.assertIn("zz-reg", engine.registered())
        d2 = dict(d, states={"root": [{"match": "a", "token": "number"}]})
        lang2 = engine.register_language(d2)
        self.assertIs(engine.find_language("zr"), lang2)
        self.assertEqual(engine.tokenize_line("zz-reg", "a")[0], [(0, 1, "syn.number")])
        engine.unregister_language("zz-reg")
        self.assertIsNone(engine.find_language("zr"))
        self.assertIsNone(engine.find_language(""))
        self.assertIsNone(engine.find_language(None))

    def test_shipped_json_loads_lazily(self):
        self.assertIn("json", engine.shipped_names())
        engine.unregister_language("json")
        lang = engine.find_language(".json")
        self.assertIsNotNone(lang)
        self.assertEqual(lang.name, "json")
        self.assertIs(engine.find_language("jsonc"), lang)

    def test_registered_language_wins_over_shipped(self):
        mine = engine.register_language({"schema": 1, "name": "json", "states": {
            "root": [{"match": ".+", "token": "error"}]}})
        self.assertIs(engine.find_language("json"), mine)
        engine.unregister_language("json")
        self.assertIsNot(engine.find_language("json"), mine)

    def test_unregistered_language_tokenizes_itself(self):
        lang = engine.load_language({"schema": 1, "name": "zz-loose", "states": {
            "root": [{"match": "\"", "token": "string", "push": "s"}],
            "s": {"default": "string", "rules": [{"match": "\"", "token": "string",
                                                   "pop": True}]}}})
        self.assertIsNone(engine.find_language("zz-loose"))
        self.assertEqual(engine.tokenize_line(lang, '"a"')[0], [(0, 3, "syn.string")])


class TestJson(unittest.TestCase):
    def test_shipped_json_is_lint_clean(self):
        path = os.path.join(engine.LANGS_DIR, "json.json")
        self.assertEqual(engine.check(path), [])

    def test_tokens(self):
        lang = engine.find_language("json")
        p, _ = pieces(lang, '{"k\\"x": [1.5e3, true, null, "a\\nb\\q"], "z" :tru}')
        self.assertEqual(p, [
            ("{", "punctuation"), ('"k\\"x"', "property"), (":", "punctuation"),
            ("[", "punctuation"), ("1.5e3", "number"), (",", "punctuation"),
            ("true", "constant"), (",", "punctuation"), ("null", "constant"),
            (",", "punctuation"), ('"a', "string"), ("\\n", "string.escape"),
            ("b", "string"), ("\\q", "error"), ('"', "string"), ("],", "punctuation"),
            ('"z"', "property"), (":", "punctuation"),
            ("tru", "error"), ("}", "punctuation")])


if __name__ == "__main__":
    unittest.main()

"""
Validator of console_ui.syntax definitions: one failing
definition per rule of the validator, each asserting the message (file,
state, rule index), a valid sample that loads, and the linter's exit codes.
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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

# The example definition of the syntax file format (schema 1).
SAMPLE = {
    "schema": 1,
    "name": "python",
    "title": "Python",
    "aliases": ["py", "python3"],
    "extensions": [".py", ".pyw", ".pyi"],
    "filenames": ["SConstruct"],
    "first_line": ["^#!.*\\bpython[0-9.]*\\b"],
    "case_insensitive": False,
    "vars": {"ident": "[A-Za-z_][A-Za-z0-9_]*"},
    "keywords": {
        "keyword": ["def", "class", "lambda"],
        "keyword.control": ["if", "else", "for", "while", "return"],
        "constant": ["True", "False", "None"],
    },
    "states": {
        "root": [
            {"match": "#.*$", "token": "comment"},
            {"match": "(def)(\\s+)({{ident}})", "groups": ["keyword", None, "function"]},
            {"match": "\"\"\"", "token": "string", "push": "tdq"},
            {"match": "{{ident}}", "keywords": True},
            {"include": "numbers"},
        ],
        "tdq": {"default": "string", "rules": [
            {"match": "\"\"\"", "token": "string", "pop": True},
            {"match": "\\\\.", "token": "string.escape"},
        ]},
        "numbers": [{"match": "\\b\\d+(?:\\.\\d*)?\\b", "token": "number"}],
    },
}


def sample():
    return copy.deepcopy(SAMPLE)


def root(d):
    return d["states"]["root"]


class TestValidSample(unittest.TestCase):
    def test_sample_loads(self):
        lang = engine.load_language(sample())
        self.assertEqual(lang.name, "python")
        self.assertEqual(lang.title, "Python")
        self.assertEqual(lang.aliases, ("py", "python3"))
        self.assertEqual(lang.extensions, (".py", ".pyw", ".pyi"))
        self.assertEqual(set(lang.states), {"root", "tdq", "numbers"})
        self.assertEqual(lang.keywords["def"], engine.TOKEN_ID["keyword"])
        self.assertEqual(lang.states["tdq"].default, engine.TOKEN_ID["string"])
        r = lang.states["root"].rules[1]
        self.assertEqual(r.pattern, "(def)(\\s+)([A-Za-z_][A-Za-z0-9_]*)")
        self.assertEqual(r.ngroups, 3)
        self.assertEqual(r.groups, (engine.TOKEN_ID["keyword"], None,
                                    engine.TOKEN_ID["function"]))
        # include inlined in the flat list
        self.assertEqual(len(lang.states["root"].flat), 5)
        self.assertEqual(lang.states["root"].flat[-1].token, engine.TOKEN_ID["number"])

    def test_check_returns_no_problems(self):
        self.assertEqual(engine.check(sample()), [])

    def test_sample_loads_from_a_file(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "py.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(SAMPLE, f)
            lang = engine.load_language(p)
            self.assertEqual(lang.source, p)
        finally:
            shutil.rmtree(d)

    def test_every_vocabulary_token_is_accepted(self):
        d = sample()
        root(d)[:] = [{"match": "x%d" % i, "token": t} for i, t in enumerate(TOKENS)]
        d["states"] = {"root": root(d)}
        engine.load_language(d)

    def test_vars_expand_recursively(self):
        d = sample()
        d["vars"].update({"a": "{{b}}+", "b": "[{{c}}]", "c": "xy"})
        root(d).append({"match": "{{a}}", "token": "variable"})
        lang = engine.load_language(d)
        self.assertEqual(lang.states["root"].rules[-1].pattern, "[xy]+")

    def test_allowed_regex_features(self):
        d = sample()
        for p in ("(?i:select)", "(?=x)y", "(?<=a)b", "(?<!a)b", "[*+]x", "a*?b",
                  "a{2,3}?", "[\\1]", "\\\\1", "(?:a|b)+", "(?i-s:x)"):
            root(d).append({"match": p, "token": "operator"})
        self.assertEqual(engine.check(d), [])


class TestValidatorRules(unittest.TestCase):
    """Each test breaks one rule and asserts the message."""

    def bad(self, d, pattern):
        problems = engine.check(d, source="defs.json")
        self.assertTrue(problems, "expected a problem matching %r" % pattern)
        self.assertTrue(any(re.search(pattern, p) for p in problems),
                        "%r not in %r" % (pattern, problems))
        with self.assertRaises(ValueError) as cm:
            engine.load_language(d, source="defs.json")
        self.assertTrue(str(cm.exception).startswith("defs.json: "), str(cm.exception))
        return problems

    # top level ------------------------------------------------------------
    def test_not_an_object(self):
        self.assertEqual(engine.check([1], source="defs.json"),
                         ["defs.json: a definition must be a JSON object"])

    def test_schema(self):
        d = sample()
        d["schema"] = 2
        self.bad(d, r"^defs\.json: 'schema' must be 1 \(got 2\)$")
        del d["schema"]
        self.bad(d, r"'schema' must be 1 \(got None\)")

    def test_unknown_top_key(self):
        d = sample()
        d["colour"] = "red"
        self.bad(d, r"^defs\.json: unknown key 'colour'$")

    def test_name(self):
        d = sample()
        d["name"] = "Python Lang"
        self.bad(d, r"'name' must be a lower-case name")
        del d["name"]
        self.bad(d, r"'name' must be a lower-case name .*got None")

    def test_title_type(self):
        d = sample()
        d["title"] = 3
        self.bad(d, r"'title' must be a string")

    def test_string_lists(self):
        for key in ("aliases", "extensions", "filenames", "first_line"):
            d = sample()
            d[key] = "x"
            self.bad(d, r"'%s' must be a list of strings" % key)

    def test_extension_dot(self):
        d = sample()
        d["extensions"] = ["py"]
        self.bad(d, r"extension 'py' must start with '\.'")

    def test_case_insensitive_type(self):
        d = sample()
        d["case_insensitive"] = "yes"
        self.bad(d, r"'case_insensitive' must be true or false")

    def test_first_line_regex(self):
        d = sample()
        d["first_line"] = ["^#!(python"]
        self.bad(d, r"^defs\.json: first_line 0: bad regex")

    def test_first_line_may_start_with_flags(self):
        d = sample()
        d["first_line"] = ["(?i)^#!.*python"]
        self.assertEqual(engine.check(d), [])

    def test_resync(self):
        d = sample()
        d["resync"] = "^(def"
        self.bad(d, r"resync: bad regex")
        d["resync"] = 5
        self.bad(d, r"'resync' must be a regex string")

    # vars -----------------------------------------------------------------
    def test_vars_type(self):
        d = sample()
        d["vars"] = ["x"]
        self.bad(d, r"'vars' must be an object")

    def test_var_param_reserved(self):
        d = sample()
        d["vars"]["param"] = "x"
        self.bad(d, r"var 'param': the name 'param' is reserved")

    def test_var_value_type(self):
        d = sample()
        d["vars"]["n"] = 3
        self.bad(d, r"var 'n': value must be a string")

    def test_var_unknown_reference(self):
        d = sample()
        d["vars"]["a"] = "{{nope}}"
        self.bad(d, r"var 'a': unknown var 'nope'")

    def test_var_cycle(self):
        d = sample()
        d["vars"].update({"a": "{{b}}", "b": "x{{c}}", "c": "{{a}}"})
        root(d).append({"match": "{{a}}", "token": "variable"})
        self.bad(d, r"var cycle: a -> b -> c -> a")

    def test_var_self_cycle(self):
        d = sample()
        d["vars"]["a"] = "x{{a}}"
        self.bad(d, r"var cycle: a -> a")

    def test_unknown_var_in_rule(self):
        d = sample()
        root(d).append({"match": "{{identt}}", "token": "variable"})
        self.bad(d, r"^defs\.json: state 'root' rule 5: unknown var 'identt'$")

    # keywords -------------------------------------------------------------
    def test_keywords_type(self):
        d = sample()
        d["keywords"] = ["def"]
        self.bad(d, r"'keywords' must be an object")

    def test_keywords_unknown_token(self):
        d = sample()
        d["keywords"]["keywrd"] = ["x"]
        self.bad(d, r"keywords 'keywrd': unknown token 'keywrd'")

    def test_keywords_values(self):
        d = sample()
        d["keywords"]["keyword"] = "def"
        self.bad(d, r"keywords 'keyword': must be a list of non-empty strings")

    def test_keyword_listed_twice(self):
        d = sample()
        d["keywords"]["builtin"] = ["def"]
        self.bad(d, r"keywords 'builtin': keyword 'def' is also listed under 'keyword'")

    def test_keyword_twice_case_insensitive(self):
        d = sample()
        d["case_insensitive"] = True
        d["keywords"]["builtin"] = ["DEF"]
        self.bad(d, r"keyword 'DEF' is also listed under 'keyword'")

    def test_keywords_true_without_table(self):
        d = sample()
        del d["keywords"]
        self.bad(d, r"state 'root' rule 3: 'keywords': true but the definition has "
                    r"no 'keywords' table")

    def test_keywords_must_be_true(self):
        d = sample()
        root(d)[3]["keywords"] = "yes"
        self.bad(d, r"state 'root' rule 3: 'keywords' must be true")

    # states ---------------------------------------------------------------
    def test_states_missing(self):
        d = sample()
        del d["states"]
        self.bad(d, r"'states' must be a non-empty object")

    def test_no_root(self):
        d = sample()
        d["states"]["main"] = d["states"].pop("root")
        self.bad(d, r"'states' has no 'root' state")

    def test_bad_state_name(self):
        d = sample()
        d["states"]["has space"] = []
        root(d).append({"match": "x", "token": "error", "push": "has space"})
        self.bad(d, r"state 'has space': bad state name")

    def test_state_shape(self):
        d = sample()
        d["states"]["tdq"] = "rules"
        self.bad(d, r"state 'tdq': a state must be a list of rules")

    def test_state_unknown_key(self):
        d = sample()
        d["states"]["tdq"]["colour"] = 1
        self.bad(d, r"^defs\.json: state 'tdq': unknown key 'colour'$")

    def test_state_default_token(self):
        d = sample()
        d["states"]["tdq"]["default"] = "strng"
        self.bad(d, r"state 'tdq': unknown default token 'strng'")

    def test_state_eol_pop_type(self):
        d = sample()
        d["states"]["tdq"]["eol_pop"] = 1
        self.bad(d, r"state 'tdq': 'eol_pop' must be true or false")

    def test_unreachable_state(self):
        d = sample()
        d["states"]["orphan"] = [{"match": "x", "token": "error"}]
        self.bad(d, r"^defs\.json: state 'orphan': unreachable state")

    # rules ----------------------------------------------------------------
    def test_rule_not_object(self):
        d = sample()
        root(d).append("x")
        self.bad(d, r"state 'root' rule 5: a rule must be an object")

    def test_rule_unknown_key(self):
        d = sample()
        root(d)[0]["colour"] = "x"
        self.bad(d, r"^defs\.json: state 'root' rule 0: unknown key 'colour'$")

    def test_rule_needs_match(self):
        d = sample()
        root(d).append({"token": "comment"})
        self.bad(d, r"state 'root' rule 5: 'match' \(a regex string\) is required")

    def test_rule_needs_token(self):
        d = sample()
        root(d).append({"match": "x"})
        self.bad(d, r"state 'root' rule 5: a rule needs 'token', 'groups' or 'keywords'")

    def test_unknown_token(self):
        d = sample()
        root(d)[0]["token"] = "coment"
        self.bad(d, r"^defs\.json: state 'root' rule 0: unknown token 'coment'$")

    def test_null_token_is_allowed(self):
        d = sample()
        root(d)[0]["token"] = None
        self.assertEqual(engine.check(d), [])

    def test_groups_with_token(self):
        d = sample()
        root(d)[1]["token"] = "keyword"
        self.bad(d, r"state 'root' rule 1: 'groups' cannot be combined with 'token'")

    def test_groups_shape(self):
        d = sample()
        root(d)[1]["groups"] = "keyword"
        self.bad(d, r"state 'root' rule 1: 'groups' must be a non-empty list")

    def test_group_token(self):
        d = sample()
        root(d)[1]["groups"] = ["keyword", None, "fn"]
        self.bad(d, r"state 'root' rule 1: unknown group token 'fn'")

    def test_group_count(self):
        d = sample()
        root(d)[1]["groups"] = ["keyword", None]
        self.bad(d, r"state 'root' rule 1: 'groups' has 2 entries but the pattern has 3 "
                    r"capture group\(s\)")

    def test_capture_groups_need_groups(self):
        d = sample()
        root(d).append({"match": "(a|b)c", "token": "variable"})
        self.bad(d, r"state 'root' rule 5: the pattern has 1 capture group\(s\) but the "
                    r"rule has no 'groups'")

    def test_bad_regex(self):
        d = sample()
        root(d).append({"match": "(unclosed", "token": "error"})
        self.bad(d, r"state 'root' rule 5: bad regex '\(unclosed'")

    def test_atomic_group(self):
        d = sample()
        root(d).append({"match": "(?>ab)c", "token": "error"})
        self.bad(d, r"state 'root' rule 5: regex: atomic group")

    def test_possessive_quantifiers(self):
        for p in ("a*+", "a++", "a?+", "a{2}+", "a{1,3}+"):
            d = sample()
            root(d).append({"match": p, "token": "error"})
            self.bad(d, r"state 'root' rule 5: regex: possessive quantifier")

    def test_backreference(self):
        d = sample()
        root(d).append({"match": "(a)\\1", "groups": ["error"]})
        self.bad(d, r"state 'root' rule 5: regex: backreference \\1 is not allowed")

    def test_named_backreference(self):
        d = sample()
        root(d).append({"match": "(?P=x)", "token": "error"})
        self.bad(d, r"state 'root' rule 5: regex: named backreference")

    def test_named_group(self):
        d = sample()
        root(d).append({"match": "(?P<x>a)", "groups": ["error"]})
        self.bad(d, r"state 'root' rule 5: regex: named group")

    def test_global_flags(self):
        for p in ("(?i)select", "x(?s).", "(?im)x"):
            d = sample()
            root(d).append({"match": p, "token": "keyword"})
            self.bad(d, r"state 'root' rule 5: regex: global inline flag \(\?[a-z]+\) is "
                        r"not allowed; use a scoped group")

    # actions --------------------------------------------------------------
    def test_two_actions(self):
        d = sample()
        root(d)[2]["pop"] = True
        self.bad(d, r"state 'root' rule 2: only one of push, pop, next, embed per rule "
                    r"\(got push, pop\)")

    def test_push_unknown_state(self):
        d = sample()
        root(d)[2]["push"] = "tdqq"
        self.bad(d, r"^defs\.json: state 'root' rule 2: push of unknown state 'tdqq'$")

    def test_push_list_unknown_state(self):
        d = sample()
        root(d)[2]["push"] = ["tdq", "nope"]
        self.bad(d, r"state 'root' rule 2: push of unknown state 'nope'")

    def test_push_shape(self):
        d = sample()
        root(d)[2]["push"] = []
        self.bad(d, r"state 'root' rule 2: 'push' must be a state name or a non-empty list")

    def test_pop_value(self):
        d = sample()
        d["states"]["tdq"]["rules"][0]["pop"] = 0
        self.bad(d, r"state 'tdq' rule 0: 'pop' must be true or a positive count")

    def test_next_unknown_state(self):
        d = sample()
        d["states"]["tdq"]["rules"][0] = {"match": "\"\"\"", "token": "string",
                                         "next": "nowhere"}
        self.bad(d, r"state 'tdq' rule 0: next to unknown state 'nowhere'")

    def test_include_unknown_state(self):
        d = sample()
        root(d)[4]["include"] = "number"
        self.bad(d, r"^defs\.json: state 'root' rule 4: include of unknown state 'number'$")

    def test_include_with_other_keys(self):
        d = sample()
        root(d)[4]["token"] = "number"
        self.bad(d, r"state 'root' rule 4: 'include' cannot be combined with token")

    def test_include_cycle(self):
        d = sample()
        d["states"]["numbers"].append({"include": "more"})
        d["states"]["more"] = [{"include": "numbers"}]
        self.bad(d, r"include cycle: numbers -> more -> numbers")

    def test_include_self_cycle(self):
        d = sample()
        d["states"]["numbers"].append({"include": "numbers"})
        self.bad(d, r"state 'numbers': include cycle: numbers -> numbers")

    # param ----------------------------------------------------------------
    def heredoc(self):
        d = sample()
        root(d).append({"match": "<<([A-Z]+)", "token": "meta", "push": "here",
                        "param": {"group": 1}})
        d["states"]["here"] = {"default": "string", "rules": [
            {"match": "^{{param}}$", "token": "meta", "pop": True}]}
        return d

    def test_param_sample_is_valid(self):
        self.assertEqual(engine.check(self.heredoc()), [])
        lang = engine.load_language(self.heredoc())
        self.assertTrue(lang.states["here"].rules[0].uses_param)
        self.assertEqual(lang.states["root"].rules[5].param, 1)

    def test_param_needs_push(self):
        d = self.heredoc()
        del root(d)[5]["push"]
        root(d)[5]["pop"] = True
        self.bad(d, r"state 'root' rule 5: 'param' needs 'push' or 'next'")

    def test_param_shape(self):
        d = self.heredoc()
        root(d)[5]["param"] = 1
        self.bad(d, r"state 'root' rule 5: 'param' must be \{\"group\": n\}")

    def test_param_group_range(self):
        d = self.heredoc()
        root(d)[5]["param"] = {"group": 2}
        self.bad(d, r"state 'root' rule 5: param group 2 is not a capture group of the "
                    r"pattern \(it has 1\)")

    def test_param_state_entered_without_param(self):
        d = self.heredoc()
        root(d).append({"match": "<<<", "token": "meta", "push": "here"})
        self.bad(d, r"state 'root' rule 6: pushes 'here', which uses \{\{param\}\}, "
                    r"without 'param'")

    def test_param_on_state_without_param_use(self):
        d = self.heredoc()
        root(d)[5]["push"] = "tdq"
        self.bad(d, r"state 'root' rule 5: 'param' given but state 'tdq' never uses")

    def test_root_uses_param(self):
        d = sample()
        root(d).append({"match": "{{param}}", "token": "meta"})
        self.bad(d, r"state 'root': uses \{\{param\}\}, but root is never entered")

    def test_next_to_param_state_without_param(self):
        d = self.heredoc()
        d["states"]["tdq"]["rules"].append({"match": "x", "token": "meta", "next": "here"})
        self.bad(d, r"state 'tdq' rule 2: next to 'here', which uses \{\{param\}\}, "
                    r"without 'param'")

    # embed ----------------------------------------------------------------
    def embed(self, **e):
        d = sample()
        spec = {"language": "sql", "end": "'''", "end_token": "string"}
        spec.update(e)
        for k in [k for k, v in spec.items() if v is None]:
            del spec[k]
        root(d).append({"match": "sql'''", "token": "string", "embed": spec})
        return d

    def test_embed_sample_is_valid(self):
        self.assertEqual(engine.check(self.embed()), [])
        lang = engine.load_language(self.embed())
        self.assertEqual(lang.embeds[0].language, "sql")
        self.assertEqual(lang.embeds[0].end, "'''")
        self.assertEqual(lang.states["root"].rules[5].embed, 0)

    def test_embed_shape(self):
        d = sample()
        root(d).append({"match": "x", "token": "string", "embed": "sql"})
        self.bad(d, r"state 'root' rule 5: 'embed' must be an object")

    def test_embed_unknown_key(self):
        self.bad(self.embed(lang="x"), r"state 'root' rule 5: embed: unknown key 'lang'")

    def test_embed_language_and_group(self):
        d = self.embed(language_group=1)
        root(d)[5]["match"] = "(sql)'''"
        root(d)[5]["groups"] = ["string"]
        del root(d)[5]["token"]
        self.bad(d, r"embed: needs exactly one of 'language' and 'language_group'")
        self.bad(self.embed(language=None), r"embed: needs exactly one of")

    def test_embed_language_group_range(self):
        self.bad(self.embed(language=None, language_group=1),
                 r"state 'root' rule 5: embed: language_group 1 is not a capture group")

    def test_embed_language_group_capture_needs_no_groups(self):
        d = self.embed(language=None, language_group=1)
        root(d)[5]["match"] = "```(\\w+)"
        self.assertEqual(engine.check(d), [])

    def test_embed_needs_end(self):
        self.bad(self.embed(end=None), r"embed: 'end' \(a regex string\) is required")

    def test_embed_end_regex(self):
        self.bad(self.embed(end="(?>x)"), r"embed end regex: atomic group")
        self.bad(self.embed(end="(x"), r"bad embed end regex")

    def test_embed_end_groups(self):
        self.bad(self.embed(end="(''')"), r"embed: 'end' may not have capture groups")

    def test_embed_end_param(self):
        self.bad(self.embed(end="{{param}}"), r"embed: \{\{param\}\} is not allowed in 'end'")

    def test_embed_end_token(self):
        self.bad(self.embed(end_token="strng"), r"unknown end_token 'strng'")

    def test_embed_with_push(self):
        d = self.embed()
        root(d)[5]["push"] = "tdq"
        self.bad(d, r"only one of push, pop, next, embed per rule \(got push, embed\)")

    def test_embed_unknown_language_when_names_known(self):
        d = self.embed(language="sqlx")
        self.assertEqual(engine.check(d), [])  # names unknown: checked lazily
        problems = engine.check(d, languages=["sql", "python"], source="defs.json")
        self.assertEqual(problems, ["defs.json: state 'root' rule 5: embed of unknown "
                                    "language 'sqlx'"])
        self.assertEqual(engine.check(self.embed(), languages=["sql"]), [])

    # files ----------------------------------------------------------------
    def test_invalid_json_file(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "broken.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write("{\"schema\": 1,")
            problems = engine.check(p)
            self.assertEqual(len(problems), 1)
            self.assertTrue(problems[0].startswith(p + ": not valid JSON"), problems)
            with self.assertRaisesRegex(ValueError, "not valid JSON"):
                engine.load_language(p)
        finally:
            shutil.rmtree(d)

    def test_several_problems_counted_in_the_message(self):
        d = sample()
        root(d)[0]["token"] = "x1"
        root(d)[1]["groups"] = ["x2", None, None]
        with self.assertRaisesRegex(ValueError, r"unknown token 'x1' \(\+1 more\)$"):
            engine.load_language(d, source="defs.json")


class TestRegexScan(unittest.TestCase):
    def test_clean(self):
        for p in ("abc", "[*+?]+", "a*?", "a+?", "a??", "\\d{2,}", "x{,3}", "\\{2}+",
                  "[\\]+]+", "[]a]", "[^]a]+", "(?:x)", "(?=a)", "(?<=a)", "\\0"):
            self.assertEqual(engine.regex_problems(p), [], p)

    def test_leading_flags(self):
        self.assertEqual(engine.regex_problems("(?i)abc", leading_flags_ok=True), [])
        self.assertTrue(engine.regex_problems("a(?i)bc", leading_flags_ok=True))
        self.assertTrue(engine.regex_problems("(?i)abc"))

    def test_problems_are_not_repeated(self):
        self.assertEqual(len(engine.regex_problems("a++b++")), 1)


class TestLinter(unittest.TestCase):
    TOOL = os.path.join(REPO, "tools", "syntax_check.py")

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write(self, name, data):
        p = os.path.join(self.dir, name)
        with open(p, "w", encoding="utf-8") as f:
            if isinstance(data, str):
                f.write(data)
            else:
                json.dump(data, f)
        return p

    def run_tool(self, *args):
        r = subprocess.run([sys.executable, self.TOOL] + list(args),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, cwd=REPO)
        return r.returncode, r.stdout

    def test_clean_files_exit_0(self):
        self.write("py.json", SAMPLE)
        code, out = self.run_tool(self.dir)
        self.assertEqual(code, 0, out)
        self.assertIn("1 file(s) clean", out)

    def test_problems_exit_1_one_line_each(self):
        good = self.write("py.json", SAMPLE)
        d = sample()
        d["name"] = "broken"
        root(d)[0]["token"] = "coment"
        root(d)[2]["push"] = ["tdq", "nope"]
        bad = self.write("broken.json", d)
        self.write("notjson.json", "{")
        code, out = self.run_tool(self.dir)
        self.assertEqual(code, 1)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 3, out)
        self.assertIn(bad + ": state 'root' rule 0: unknown token 'coment'", lines)
        self.assertIn(bad + ": state 'root' rule 2: push of unknown state 'nope'", lines)
        self.assertTrue(any("notjson.json: not valid JSON" in ln for ln in lines))
        code, out = self.run_tool(good)
        self.assertEqual(code, 0)

    def test_json_output(self):
        d = sample()
        root(d)[0]["token"] = "coment"
        bad = self.write("broken.json", d)
        code, out = self.run_tool("--json", bad)
        self.assertEqual(code, 1)
        res = json.loads(out)
        self.assertEqual(res["files"], 1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["problems"], [{
            "file": bad,
            "message": bad + ": state 'root' rule 0: unknown token 'coment'"}])

    def test_missing_path_exit_1(self):
        code, out = self.run_tool(os.path.join(self.dir, "nope.json"))
        self.assertEqual(code, 1)
        self.assertIn("no such file or directory", out)

    def test_embed_names_known_from_checked_files(self):
        host = sample()
        host["states"]["root"].append({"match": "sql'''", "token": "string",
                                       "embed": {"language": "sqlite", "end": "'''"}})
        self.write("py.json", host)
        code, out = self.run_tool(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("embed of unknown language 'sqlite'", out)
        self.write("sql.json", {"schema": 1, "name": "sql", "aliases": ["sqlite"],
                                "states": {"root": [{"match": "x", "token": "keyword"}]}})
        code, out = self.run_tool(self.dir)
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()

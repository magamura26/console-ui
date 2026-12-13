"""Theme roles of console_ui.syntax: ``style_for`` and
``styled``, the derived defaults, ``tuning.json``, the user theme ``"syntax"``
object and the contrast of every token on every bundled theme."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import screen, themes                       # noqa: E402
from console_ui.syntax import theme as syn                  # noqa: E402
from console_ui.syntax.tokens import TOKEN_SET, TOKENS, parent, role   # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "syntax_contrast", os.path.join(REPO, "tools", "syntax_contrast.py"))
contrast_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contrast_tool)

BUNDLED = sorted(themes.THEMES)
ROLES = set(themes.ROLE_KEYS)


def _hexok(s):
    return len(s) == 7 and s[0] == "#" and all(c in "0123456789abcdef" for c in s[1:])


def _write_theme(directory, name, base="syard", **extra):
    data = dict(themes.THEMES[base])
    data["name"] = name
    data.update(extra)
    path = os.path.join(directory, name + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


class TestStyleFor(unittest.TestCase):
    def test_every_token_resolves_on_every_bundled_theme(self):
        self.assertGreaterEqual(len(BUNDLED), 21)
        for key in BUNDLED:
            p = themes.THEMES[key]
            for token in TOKENS:
                with self.subTest(theme=key, token=token):
                    fg, at = syn.style_for(p, role(token))
                    self.assertTrue(fg is None or fg in ROLES or _hexok(fg), fg)
                    self.assertIsInstance(at, int)
                    self.assertEqual(at & ~(screen.BOLD | screen.ITALIC | screen.UNDERLINE
                                            | screen.DIM | screen.REVERSE | screen.STRIKE), 0)
                    self.assertEqual(syn.style_for(p, token), (fg, at))   # bare name

    def test_role_names_stay_role_names_where_contrast_allows(self):
        # syard needs no blending: every coloured token is a palette role
        p = themes.THEMES["syard"]
        for token in TOKENS:
            fg, _ = syn.style_for(p, token)
            self.assertTrue(fg is None or fg in ROLES, (token, fg))

    def test_plan_table(self):
        p = themes.THEMES["syard"]
        sf = lambda t: syn.style_for(p, "syn." + t)         # noqa: E731
        self.assertEqual(sf("comment"), ("textMuted", screen.ITALIC))
        self.assertEqual(sf("keyword"), ("accent", 0))
        self.assertEqual(sf("keyword.control"), ("accent", screen.BOLD))
        self.assertEqual(sf("string"), ("success", 0))
        self.assertEqual(sf("number"), ("warning", 0))
        self.assertEqual(sf("function")[0], "info")
        self.assertEqual(sf("heading"), ("title", screen.BOLD))
        self.assertEqual(sf("link"), ("link", screen.UNDERLINE))
        self.assertEqual(sf("strong"), (None, screen.BOLD))
        self.assertEqual(sf("emphasis"), (None, screen.ITALIC))
        self.assertEqual(sf("error"), ("danger", screen.UNDERLINE))
        self.assertEqual(sf("deleted"), ("danger", 0))

    def test_plain_tokens_use_the_widget_text_colour(self):
        for key in BUNDLED:
            p = themes.THEMES[key]
            for token in ("punctuation", "operator", "variable"):
                self.assertEqual(syn.style_for(p, token), (None, 0), (key, token))

    def test_dotted_token_falls_back_to_parent(self):
        p = themes.THEMES["syard"]
        self.assertEqual(syn.style_for(p, "comment.doc"), syn.style_for(p, "comment"))
        self.assertEqual(syn.style_for(p, "string.escape")[0], "warning")   # own entry

    def test_unknown_token_is_plain(self):
        p = themes.THEMES["syard"]
        self.assertEqual(syn.style_for(p, "syn.nonsense"), (None, 0))
        self.assertEqual(syn.style_for(p, ""), (None, 0))

    def test_low_contrast_colour_is_blended_not_kept(self):
        # turbovision's success green is 1.3:1 on its grey: the string colour is a hex
        fg, _ = syn.style_for(themes.THEMES["turbovision"], "string")
        self.assertTrue(_hexok(fg), fg)

    def test_colour_equal_to_the_text_colour_is_skipped(self):
        p = dict(themes.THEMES["syard"])
        p["accent"] = p["inputFg"]                  # keyword would be plain text
        self.assertEqual(syn.style_for(p, "keyword")[0], "link")

    def test_every_derived_token_is_in_the_vocabulary(self):
        self.assertLessEqual(set(syn._DERIVED), TOKEN_SET)
        for token in TOKENS:        # a dotted token without an entry has a parent with one
            t = token
            while t not in syn._DERIVED and parent(t):
                t = parent(t)
            self.assertIn(t, syn._DERIVED, token)


class TestNoPalette(unittest.TestCase):
    def test_every_token_is_a_role_name_or_plain(self):
        for token in TOKENS:
            for name in (token, role(token)):
                fg, at = syn.style_for(None, name)
                self.assertTrue(fg is None or fg in ROLES, (token, fg))
                self.assertIsInstance(at, int)

    def test_matches_the_derived_set_of_an_untuned_roomy_theme(self):
        p = themes.THEMES["syard"]         # nothing blended, nothing tuned
        for token in TOKENS:
            self.assertEqual(syn.style_for(None, token), syn.style_for(p, token), token)

    def test_never_blends_or_tunes(self):
        # turbovision blends and mono is tuned with a palette; without one they are the table
        self.assertEqual(syn.style_for(None, "string"), ("success", 0))
        self.assertEqual(syn.style_for(None, "keyword"), ("accent", 0))
        self.assertEqual(syn.style_for(None, "comment.doc"), syn.style_for(None, "comment"))
        self.assertEqual(syn.style_for(None, "syn.nonsense"), (None, 0))

    def test_styled_without_a_palette(self):
        runs = syn.styled("if x", [(0, 2, "syn.keyword")], None, "inputFg", "winBg2")
        self.assertEqual(runs, [("if", "accent", "winBg2", 0), (" x", "inputFg", "winBg2", 0)])


class TestCache(unittest.TestCase):
    def test_second_call_hits_the_cache(self):
        p = dict(themes.THEMES["dracula"])
        syn.style_for(p, "keyword")
        entry = syn._cache[id(p)]
        calls = []
        orig = syn._build
        syn._build = lambda *a: calls.append(1) or orig(*a)
        try:
            self.assertEqual(syn.style_for(p, "string"), syn.style_for(p, "syn.string"))
            self.assertEqual(syn.style_for(p, "number"), syn.style_for(p, "syn.number"))
        finally:
            syn._build = orig
        self.assertEqual(calls, [])
        self.assertIs(syn._cache[id(p)], entry)

    def test_mutated_palette_is_not_served_stale(self):
        p = dict(themes.THEMES["dracula"])
        before = syn.style_for(p, "string")
        self.assertEqual(before[0], "success")
        p["success"] = "#010101"                    # now far too dark for its background
        after = syn.style_for(p, "string")
        self.assertNotEqual(after, before)
        self.assertNotEqual(after[0], "success")

    def test_other_palette_other_answer(self):
        a = dict(themes.THEMES["dracula"])
        b = dict(themes.THEMES["turbovision"])
        self.assertNotEqual(syn.style_for(a, "string"), syn.style_for(b, "string"))
        # a palette that has the id of a dead one never sees its table
        syn._cache[id(b)] = (a, tuple(map(a.get, syn._WATCHED)), {"syn.keyword": ("bogus", 0)})
        self.assertNotEqual(syn.style_for(b, "syn.keyword"), ("bogus", 0))

    def test_cache_is_bounded(self):
        for i in range(syn._CACHE_MAX * 2):
            syn.style_for(dict(themes.THEMES["dracula"], name="n%d" % i), "keyword")
        self.assertLessEqual(len(syn._cache), syn._CACHE_MAX)


class TestStyled(unittest.TestCase):
    P = themes.THEMES["syard"]

    def test_covers_the_text_exactly(self):
        text = "def f(x): return 1  # hi"
        spans = [(0, 3, "syn.keyword"), (4, 5, "syn.function"), (10, 16, "syn.keyword"),
                 (17, 18, "syn.number"), (20, 24, "syn.comment")]
        runs = syn.styled(text, spans, self.P, "inputFg", "winBg2")
        self.assertEqual("".join(r[0] for r in runs), text)
        self.assertTrue(all(r[1] is not None and r[2] == "winBg2" for r in runs))
        self.assertEqual(runs[0], ("def", "accent", "winBg2", 0))
        gap = [r for r in runs if r[0] == " "][0]
        self.assertEqual(gap, (" ", "inputFg", "winBg2", 0))
        self.assertEqual(runs[-1], ("# hi", "textMuted", "winBg2", screen.ITALIC))

    def test_no_spans_is_one_plain_run(self):
        self.assertEqual(syn.styled("abc", [], self.P, "inputFg", "winBg2"),
                         [("abc", "inputFg", "winBg2", 0)])

    def test_empty_text(self):
        self.assertEqual(syn.styled("", [(0, 3, "syn.keyword")], self.P, "inputFg", "winBg2"), [])

    def test_plain_token_takes_the_given_colour(self):
        runs = syn.styled("a+b", [(1, 2, "syn.operator")], self.P, "inputFg", "winBg2")
        self.assertEqual(runs, [("a+b", "inputFg", "winBg2", 0)])      # merged: same style

    def test_neighbours_with_one_style_merge(self):
        runs = syn.styled("ifelse", [(0, 2, "syn.keyword"), (2, 6, "syn.keyword")],
                          self.P, "inputFg", "winBg2")
        self.assertEqual(runs, [("ifelse", "accent", "winBg2", 0)])

    def test_overlap_and_overrun_are_clipped(self):
        text = "abcdef"
        spans = [(0, 4, "syn.keyword"), (2, 5, "syn.string"), (5, 99, "syn.number"), (-3, 0, "syn.type")]
        runs = syn.styled(text, spans, self.P, "inputFg", None)
        self.assertEqual("".join(r[0] for r in runs), text)
        self.assertEqual([r[0] for r in runs], ["abcd", "e", "f"])

    def test_bold_and_underline_attrs_pass_through(self):
        runs = syn.styled("x", [(0, 1, "syn.link")], self.P, "inputFg", "winBg2")
        self.assertEqual(runs[0][3], screen.UNDERLINE)

    def test_runs_draw_through_text_spans(self):
        scr = screen.Screen(30, 2)
        text = "if x: pass"
        runs = syn.styled(text, [(0, 2, "syn.keyword.control"), (6, 10, "syn.keyword")],
                          self.P, "inputFg", "winBg2")
        self.assertEqual(scr.text_spans(0, 0, runs, "inputFg", "winBg2"), len(text))


class TestUserSyntaxObject(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_plain_theme_is_unchanged(self):
        path = _write_theme(self.dir.name, "plain")
        p = themes.load_theme(path)
        self.assertIs(type(p), dict)
        self.assertEqual(len(p), 36)

    def test_syntax_object_is_kept_out_of_the_palette(self):
        path = _write_theme(self.dir.name, "mine", syntax={"keyword": "#FF00AA", "string": "danger"})
        p = themes.load_theme(path)
        self.assertEqual(len(p), 36)
        self.assertEqual(set(p) - {"name"}, themes.ROLE_KEYS)
        self.assertNotIn("syntax", p)
        self.assertEqual(p.syntax, {"keyword": "#ff00aa", "string": "danger"})
        plain = dict(p)
        self.assertEqual(p, plain)
        self.assertEqual(plain, p)
        self.assertEqual(json.loads(json.dumps(p)), plain)

    def test_style_for_reads_it_first(self):
        path = _write_theme(self.dir.name, "mine", syntax={
            "keyword": "#ff00aa", "string": "danger", "comment": "#808080"})
        p = themes.load_theme(path)
        self.assertEqual(syn.style_for(p, "keyword"), ("#ff00aa", 0))
        self.assertEqual(syn.style_for(p, "keyword.control"), ("accent", screen.BOLD))
        self.assertEqual(syn.style_for(p, "string"), ("danger", 0))
        self.assertEqual(syn.style_for(p, "comment"), ("#808080", screen.ITALIC))    # attrs kept
        self.assertEqual(syn.style_for(p, "comment.doc"), ("#808080", screen.ITALIC))
        self.assertEqual(syn.style_for(p, "number"), ("warning", 0))                 # untouched

    def test_user_override_beats_tuning(self):
        base = dict(themes.THEMES["mono"])
        p = themes.Palette(base)
        p.syntax = {"keyword": "#123456"}
        self.assertEqual(syn.style_for(p, "keyword")[0], "#123456")
        self.assertEqual(syn.style_for(p, "keyword")[1], screen.BOLD)              # tuned attrs

    def test_bad_token_names_the_key(self):
        path = _write_theme(self.dir.name, "bad", syntax={"keywrod": "#ffffff"})
        with self.assertRaises(ValueError) as cm:
            themes.load_theme(path)
        self.assertIn("keywrod", str(cm.exception))
        self.assertIn("bad.json", str(cm.exception))

    def test_bad_values_name_the_key(self):
        for bad in ("red", "#12345", "text2", 5, None, ["#fff"]):
            with self.subTest(value=bad):
                path = _write_theme(self.dir.name, "bad", syntax={"string": bad})
                with self.assertRaises(ValueError) as cm:
                    themes.load_theme(path)
                self.assertIn("string", str(cm.exception))

    def test_syntax_must_be_an_object(self):
        path = _write_theme(self.dir.name, "bad", syntax=["keyword"])
        with self.assertRaises(ValueError):
            themes.load_theme(path)

    def test_role_name_must_be_a_palette_role(self):
        path = _write_theme(self.dir.name, "bad", syntax={"string": "name"})
        with self.assertRaises(ValueError):
            themes.load_theme(path)

    def test_extra_palette_keys_are_still_rejected(self):
        path = _write_theme(self.dir.name, "bad", syn_keyword="#ffffff")
        with self.assertRaises(ValueError):
            themes.load_theme(path)

    def test_user_theme_dir_loads_it(self):
        _write_theme(self.dir.name, "mine", syntax={"keyword": "#00ff00"})
        tm = themes.ThemeMap(user=self.dir.name)
        self.assertEqual(syn.style_for(tm["mine"], "keyword"), ("#00ff00", 0))


class TestTuning(unittest.TestCase):
    def test_file_parses_and_names_bundled_themes(self):
        path = os.path.join(os.path.dirname(syn.__file__), "tuning.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        tuned = syn._check_tuning(data)
        self.assertLessEqual(set(tuned), set(BUNDLED))
        for key in ("mono", "amber", "green", "turbovision", "solarized-light"):
            self.assertIn(key, tuned)

    def test_tuning_applies_to_the_bundled_palette(self):
        mono = themes.THEMES["mono"]
        self.assertEqual(syn.style_for(mono, "keyword"), ("inputFg", screen.BOLD))
        self.assertEqual(syn.style_for(mono, "string"), ("textDim", 0))
        self.assertEqual(syn.style_for(themes.THEMES["amber"], "string"), ("warning", 0))

    def test_tuning_does_not_follow_a_name_onto_other_colours(self):
        p = dict(themes.THEMES["mono"])
        p["winBg2"] = "#202020"              # a user theme that kept the name, not the colours
        self.assertEqual(syn.style_for(p, "keyword")[1], 0)

    def test_untuned_theme_is_derived(self):
        self.assertEqual(syn.style_for(themes.THEMES["dracula"], "keyword"), ("accent", 0))

    def test_bad_tuning_is_rejected(self):
        for bad in ({"mono": {"nope": "#ffffff"}},
                    {"mono": {"keyword": "chartreuse"}},
                    {"mono": {"keyword": {"attrs": ["sparkly"]}}},
                    {"mono": {"keyword": {"colour": "accent"}}},
                    {"mono": ["keyword"]}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    syn._check_tuning(bad)


class TestContrast(unittest.TestCase):
    def test_every_token_on_every_theme(self):
        for key in BUNDLED:
            with self.subTest(theme=key):
                self.assertEqual(contrast_tool.problems(key, themes.THEMES[key]), [])

    def test_ratio_floor(self):
        for key in BUNDLED:
            for token, (a, b) in contrast_tool.measure(themes.THEMES[key]).items():
                floor = 2.2 if token.startswith("comment") else 3.0
                self.assertGreaterEqual(min(a, b), floor - 1e-9, (key, token))

    def test_four_main_tokens_are_pairwise_distinct(self):
        for key in BUNDLED:
            p = themes.THEMES[key]
            styles = {t: syn.style_for(p, t) for t in contrast_tool.DISTINCT}
            self.assertEqual(len(set(styles.values())), len(styles), (key, styles))

    def test_monochrome_themes_use_attributes(self):
        for key in contrast_tool.MONOCHROME:
            p = themes.THEMES[key]
            self.assertTrue(any(syn.style_for(p, t)[1] for t in ("keyword", "string", "number")), key)

    def test_the_table_in_the_docs_is_current(self):
        path = os.path.join(REPO, "docs", "syntax-contrast.md")
        with open(path, encoding="utf-8", newline="") as f:
            have = f.read().replace("\r\n", "\n")
        self.assertEqual(have, contrast_tool.render(),
                         "run: python tools/syntax_contrast.py --write")


if __name__ == "__main__":
    unittest.main()

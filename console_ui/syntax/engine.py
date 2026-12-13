"""console_ui.syntax.engine: definition loader and validator,
compiler, tokenizer and language registry.

A syntax definition is a JSON object in schema 1 (``docs/guide/en/programmer/syntax-files.md``). :func:`load_language` takes a path or a dict,
expands ``{{var}}`` references, validates everything and returns a
:class:`Language`; any problem raises one ``ValueError`` that names the file,
the state and the rule index (rules count from 0)::

    defs.json: state 'root' rule 2: unknown token 'strng'

:func:`check` runs the same validation and returns every problem as a list of
strings instead of raising (``tools/syntax_check.py`` prints them).

Validation covers: schema number, names, unknown keys at every level, token
names (the fixed vocabulary of :mod:`console_ui.syntax.tokens`), state
references (include/push/next), unreachable states, include and var cycles,
regex compile errors, capture-group counts, ``{{param}}`` use, embedded
language names (only when the caller passes the known names) and the
Python-3.9 / alternation feature ban: atomic groups ``(?>``, possessive
quantifiers, backreferences ``\\1``-``\\9`` and ``(?P=``, named groups
``(?P<``, and global inline flags such as ``(?i)``; only scoped flags
``(?i:...)`` are allowed.

Semantics fixed here (the format reference in the plan leaves them open):

- a null token (``"token": null``, a null entry in ``groups``, a null
  ``end_token``, the fallback of ``keywords``) means the default token of the
  state the rule runs in; with no default the text stays untokenized;
- ``case_insensitive`` applies to the keyword lookup only; patterns use
  scoped ``(?i:...)`` groups;
- in a ``groups`` match, text outside every group gets the state default;
  a group nested in an earlier one is clipped (the earlier group wins);
- capture groups are allowed without ``groups`` only when ``param`` or
  ``embed.language_group`` uses them (they then take the rule's token);
- ``param`` goes to the last state of a ``push`` list (or to the ``next``
  state); a state whose rules (includes inlined) contain ``{{param}}`` must
  be entered with a param, and a param must go to such a state;
- a pop never removes the bottom frame nor the root frame of an embed
  (only the embed's ``end`` does); ``next`` keeps the frame's guard;
- the ``end`` guards of all embeds on the stack are tried, outermost first,
  before the rules of the top state; an outer end pops the inner embeds too;
- ``eol_pop`` pops consecutive eol_pop frames on top of the stack at the end
  of the line, never an embed's root frame.

Tokenizer API (A2; the incremental Highlighter and the public package API
build on it):

- ``root_state(lang)``; ``tokenize_line(lang, text, state=None) -> (spans,
  end_state)`` with spans ``(start, end, "syn.<token>")``;
  ``tokenize_line_ids`` the same with token ids (``TOKENS[id]``);
  ``highlight(text, lang)`` -> one span list per line;
- registry: ``register_language``, ``unregister_language``,
  ``find_language`` (name, alias or extension; shipped ``langs/*.json`` load
  lazily), ``registered``, ``all_languages``, ``shipped_names``,
  ``registry_version``, ``clear_compiled``; the ``CONUI_SYNTAX_DIR`` user
  directory (``user_dir()``, read at import) is registered before any lookup;
- limits: ``MAX_FRAMES`` (stack frames), ``MAX_LINE`` (characters tokenized
  per line), ``MAX_EMPTY`` (stack-changing empty matches per position),
  ``PARAM_PROGRAMS`` (LRU of param states); ``stats()``.
"""
import json
import os
import re
from collections import OrderedDict

from .tokens import ROLE_PREFIX, TOKENS, TOKEN_SET

SCHEMA = 1

#: The ``{{param}}`` placeholder of param states (see "Definition format").
PARAM_REF = "{{param}}"

#: Token name -> internal token id (index into ``TOKENS``).
TOKEN_ID = {t: i for i, t in enumerate(TOKENS)}

_TOP_KEYS = frozenset((
    "schema", "name", "title", "aliases", "extensions", "filenames",
    "first_line", "case_insensitive", "vars", "keywords", "states", "resync"))
_STATE_KEYS = frozenset(("default", "eol_pop", "rules"))
_RULE_KEYS = frozenset((
    "match", "token", "groups", "keywords", "push", "pop", "next",
    "include", "embed", "param"))
_EMBED_KEYS = frozenset(("language", "language_group", "end", "end_token"))
_PARAM_KEYS = frozenset(("group",))

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.+#-]*$")
_STATE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VAR_REF = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
_FLAGS_RE = re.compile(r"\(\?[aiLmsux-]+\)")
_BRACE_QUANT = re.compile(r"\{(?:\d+(?:,\d*)?|,\d+)\}")


# --------------------------------------------------------------------------
# Regex feature scan
# --------------------------------------------------------------------------

def regex_problems(pattern, leading_flags_ok=False):
    """Banned-feature problems in the regex text *pattern* (a list of str,
    empty when clean). Escapes and character classes are skipped, so ``[*+]``
    is not a possessive quantifier and ``[\\1]`` is not a backreference.
    *leading_flags_ok* allows global flags at index 0 (patterns used alone,
    such as ``first_line``; never rule patterns, which sit inside an
    alternation where nothing is at the start)."""
    out = []
    p = pattern
    i, n = 0, len(p)
    quant = False  # the previous item was a quantifier
    while i < n:
        c = p[i]
        if c == "\\":
            d = p[i + 1:i + 2]
            if d and d in "123456789":
                out.append("backreference \\%s is not allowed" % d)
            i += 2
            quant = False
            continue
        if c == "[":
            j = i + 1
            if p[j:j + 1] == "^":
                j += 1
            if p[j:j + 1] == "]":
                j += 1
            while j < n and p[j] != "]":
                j += 2 if p[j] == "\\" else 1
            i = j + 1
            quant = False
            continue
        if c == "(":
            if p.startswith("(?>", i):
                out.append("atomic group (?>...) is not allowed (Python 3.11+)")
            elif p.startswith("(?P=", i):
                out.append("named backreference (?P=...) is not allowed")
            elif p.startswith("(?P<", i) or (
                    p.startswith("(?<", i) and p[i + 3:i + 4] not in ("=", "!")):
                out.append("named group (?P<...>) is not allowed")
            else:
                fm = _FLAGS_RE.match(p, i)
                if fm and not (leading_flags_ok and i == 0):
                    out.append("global inline flag %s is not allowed; use a scoped "
                               "group such as (?i:...)" % fm.group(0))
            i += 1
            quant = False
            continue
        if c in "*+?":
            if quant and c == "+":
                out.append("possessive quantifier is not allowed (Python 3.11+)")
                quant = False
            elif quant and c == "?":
                quant = False  # lazy modifier
            else:
                quant = True
            i += 1
            continue
        if c == "{":
            qm = _BRACE_QUANT.match(p, i)
            if qm:
                i = qm.end()
                quant = True
                continue
        quant = False
        i += 1
    seen = []
    for m in out:
        if m not in seen:
            seen.append(m)
    return seen


# --------------------------------------------------------------------------
# Validated model
# --------------------------------------------------------------------------

class Rule(object):
    """One validated rule. Tokens are ids (``TOKEN_ID``) or None for a null
    token (null means: the default token of the state the rule runs in)."""
    __slots__ = ("state", "index", "include", "pattern", "uses_param", "ngroups",
                 "token", "groups", "keywords", "push", "pop", "next",
                 "param", "embed")

    def __init__(self, state, index):
        self.state = state          # owner state name
        self.index = index          # position in the owner's rule list
        self.include = None         # state name for an include rule
        self.pattern = None         # vars expanded; may contain {{param}}
        self.uses_param = False
        self.ngroups = 0            # capture groups of the pattern
        self.token = None           # token id or None
        self.groups = None          # tuple of token id/None per group, or None
        self.keywords = False
        self.push = None            # tuple of state names
        self.pop = 0                # frames to pop
        self.next = None            # state name
        self.param = 0              # capture group stored as param (1-based)
        self.embed = -1             # index into Language.embeds


class State(object):
    """One validated state: default token id (or None), eol_pop, rules
    (as written, includes unresolved) and flat (includes inlined)."""
    __slots__ = ("name", "default", "eol_pop", "rules", "flat")

    def __init__(self, name):
        self.name = name
        self.default = None
        self.eol_pop = False
        self.rules = []
        self.flat = []


class Embed(object):
    """An ``embed`` action: a fixed ``language`` name or a ``language_group``
    (capture group of the embedding rule), the ``end`` guard pattern and the
    ``end_token`` id (None: the default token of the state it fires in)."""
    __slots__ = ("language", "language_group", "end", "end_token")

    def __init__(self, language, language_group, end, end_token):
        self.language = language
        self.language_group = language_group
        self.end = end
        self.end_token = end_token


def _strs(data, key):
    v = data.get(key)
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return tuple(v)
    return ()


class Language(object):
    """A validated syntax definition. Attributes mirror the JSON keys;
    ``keywords`` maps a word (lower-cased when ``case_insensitive``) to a
    token id; ``states`` maps a name to a :class:`State`; ``embeds`` is the
    list of :class:`Embed` actions referenced by ``Rule.embed``."""

    def __init__(self, data, source):
        self.source = source
        self.data = data
        name = data.get("name")
        self.name = name if isinstance(name, str) else "?"
        title = data.get("title")
        self.title = title if isinstance(title, str) and title else self.name
        self.aliases = _strs(data, "aliases")
        self.extensions = tuple(e.lower() for e in _strs(data, "extensions"))
        self.filenames = _strs(data, "filenames")
        self.first_line = _strs(data, "first_line")
        self.case_insensitive = data.get("case_insensitive") is True
        self.resync = data.get("resync")
        #: first_line / resync with vars expanded (set by the validator)
        self.first_line_patterns = ()
        self.resync_pattern = None
        self.vars = {}
        self.keywords = {}
        self.states = {}
        self.embeds = []
        # compiled programs, filled by the tokenizer
        self._programs = {}
        self._param_programs = None

    def __repr__(self):
        return "<Language %s from %s>" % (self.name, self.source)


class _Problems(object):
    def __init__(self, source):
        self.source = source
        self.items = []

    def add(self, where, msg):
        self.items.append("%s: %s%s" % (self.source, where, msg))


def _where(state, index=None):
    if index is None:
        return "state '%s': " % state
    return "state '%s' rule %d: " % (state, index)


def _str_list(P, data, key):
    v = data.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        P.add("", "'%s' must be a list of strings" % key)
        return False
    return True


def _token(P, where, value, what="token"):
    """Token name or None -> (ok, id or None)."""
    if value is None:
        return True, None
    if not isinstance(value, str) or value not in TOKEN_SET:
        P.add(where, "unknown %s %r" % (what, value))
        return False, None
    return True, TOKEN_ID[value]


def _expand_vars(P, raw):
    """Fully expand the ``vars`` table (values may refer to other vars);
    reports unknown references and cycles. Returns name -> expanded text."""
    done = {}
    bad = set()

    def visit(name, chain):
        if name in done:
            return done[name]
        if name in bad:
            return None
        if name in chain:
            cyc = chain[chain.index(name):] + [name]
            P.add("", "var cycle: " + " -> ".join(cyc))
            bad.update(cyc)
            return None
        failed = []

        def sub(m):
            ref = m.group(1)
            if ref == "param":
                return m.group(0)
            if ref not in raw:
                P.add("var '%s': " % name, "unknown var '%s'" % ref)
                failed.append(ref)
                return m.group(0)
            v = visit(ref, chain + [name])
            if v is None:
                failed.append(ref)
                return m.group(0)
            return v

        val = _VAR_REF.sub(sub, raw[name])
        if failed:
            bad.add(name)
            return None
        done[name] = val
        return val

    for name in raw:
        visit(name, [])
    return done


def _expand(P, where, pattern, vars_, raw_vars):
    failed = []

    def sub(m):
        ref = m.group(1)
        if ref == "param":
            return m.group(0)
        if ref in vars_:
            return vars_[ref]
        if ref not in raw_vars:  # a broken var was reported already
            P.add(where, "unknown var '%s'" % ref)
        failed.append(ref)
        return m.group(0)

    out = _VAR_REF.sub(sub, pattern)
    return None if failed else out


def _compile_check(P, where, pattern, leading_flags_ok=False, what="regex"):
    """Feature scan + compile; returns the group count or None on error."""
    probe = pattern.replace(PARAM_REF, "p")
    errs = regex_problems(probe, leading_flags_ok)
    for e in errs:
        P.add(where, "%s: %s" % (what, e))
    if errs:
        return None
    try:
        return re.compile(probe).groups
    except re.error as e:
        P.add(where, "bad %s %r: %s" % (what, pattern, e))
        return None
    except (OverflowError, RecursionError) as e:  # pragma: no cover
        P.add(where, "bad %s %r: %s" % (what, pattern, e))
        return None


def _check_top(P, data):
    for k in sorted(set(data) - _TOP_KEYS):
        P.add("", "unknown key '%s'" % k)
    if data.get("schema") != SCHEMA:
        P.add("", "'schema' must be %d (got %r)" % (SCHEMA, data.get("schema")))
    name = data.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        P.add("", "'name' must be a lower-case name such as 'python' (got %r)" % (name,))
    if "title" in data and not isinstance(data["title"], str):
        P.add("", "'title' must be a string")
    for key in ("aliases", "extensions", "filenames", "first_line"):
        _str_list(P, data, key)
    exts = data.get("extensions", [])
    if isinstance(exts, list):
        for e in exts:
            if isinstance(e, str) and not (e.startswith(".") and len(e) > 1):
                P.add("", "extension %r must start with '.'" % e)
    if "case_insensitive" in data and not isinstance(data["case_insensitive"], bool):
        P.add("", "'case_insensitive' must be true or false")


def _check_vars(P, data):
    raw = data.get("vars", {})
    if not isinstance(raw, dict):
        P.add("", "'vars' must be an object")
        return {}, {}
    good = {}
    for k, v in raw.items():
        if k == "param":
            P.add("var 'param': ", "the name 'param' is reserved for param states")
        elif not _VAR_NAME_RE.match(k):
            P.add("var '%s': " % k, "bad var name")
        elif not isinstance(v, str):
            P.add("var '%s': " % k, "value must be a string")
        else:
            good[k] = v
    return _expand_vars(P, good), raw


def _check_first_line(P, lang, vars_, raw_vars):
    pats = []
    for i, pat in enumerate(lang.first_line):
        where = "first_line %d: " % i
        exp = _expand(P, where, pat, vars_, raw_vars)
        if exp is not None and _compile_check(P, where, exp, leading_flags_ok=True) is not None:
            pats.append(exp)
    lang.first_line_patterns = tuple(pats)
    if lang.resync is not None:
        if not isinstance(lang.resync, str):
            P.add("", "'resync' must be a regex string")
        else:
            exp = _expand(P, "resync: ", lang.resync, vars_, raw_vars)
            if exp is not None and _compile_check(P, "resync: ", exp,
                                                  leading_flags_ok=True) is not None:
                lang.resync_pattern = exp


def _check_keywords(P, lang, data):
    kw = data.get("keywords", {})
    if not isinstance(kw, dict):
        P.add("", "'keywords' must be an object")
        return
    owner = {}
    for tok, words in kw.items():
        where = "keywords '%s': " % tok
        ok, tid = _token(P, where, tok)
        if not ok:
            continue
        if tid is None:
            continue
        if not isinstance(words, list) or not all(isinstance(w, str) and w for w in words):
            P.add(where, "must be a list of non-empty strings")
            continue
        for w in words:
            key = w.lower() if lang.case_insensitive else w
            if key in owner and owner[key] != tok:
                P.add(where, "keyword %r is also listed under '%s'" % (w, owner[key]))
                continue
            owner[key] = tok
            lang.keywords[key] = tid


def _check_rule(P, lang, sname, i, r, state_names, vars_, raw_vars):
    """Validate one rule dict; returns a :class:`Rule` or None."""
    where = _where(sname, i)
    if not isinstance(r, dict):
        P.add(where, "a rule must be an object")
        return None
    for k in sorted(set(r) - _RULE_KEYS):
        P.add(where, "unknown key '%s'" % k)
    rule = Rule(sname, i)
    if "include" in r:
        extra = sorted(set(r) - {"include"})
        if extra:
            P.add(where, "'include' cannot be combined with %s" % ", ".join(extra))
            return None
        inc = r["include"]
        if not isinstance(inc, str) or inc not in state_names:
            P.add(where, "include of unknown state %r" % (inc,))
            return None
        rule.include = inc
        return rule

    ok = True
    pat = r.get("match")
    if not isinstance(pat, str):
        P.add(where, "'match' (a regex string) is required")
        return None
    pat = _expand(P, where, pat, vars_, raw_vars)
    if pat is None:
        return None
    ngroups = _compile_check(P, where, pat)
    if ngroups is None:
        return None
    rule.pattern = pat
    rule.uses_param = PARAM_REF in pat
    rule.ngroups = ngroups

    has_tok, has_grp, has_kw = "token" in r, "groups" in r, "keywords" in r
    if not (has_tok or has_grp or has_kw):
        P.add(where, "a rule needs 'token', 'groups' or 'keywords'")
        ok = False
    if has_grp and (has_tok or has_kw):
        P.add(where, "'groups' cannot be combined with 'token' or 'keywords'")
        ok = False
    if has_tok:
        good, rule.token = _token(P, where, r["token"])
        ok = ok and good
    if has_kw:
        if r["keywords"] is not True:
            P.add(where, "'keywords' must be true")
            ok = False
        elif not lang.keywords and not lang.data.get("keywords"):
            P.add(where, "'keywords': true but the definition has no 'keywords' table")
            ok = False
        else:
            rule.keywords = True
    if has_grp:
        g = r["groups"]
        if not isinstance(g, list) or not g:
            P.add(where, "'groups' must be a non-empty list of tokens or null")
            ok = False
        else:
            toks = []
            for t in g:
                good, tid = _token(P, where, t, "group token")
                ok = ok and good
                toks.append(tid)
            if len(g) != ngroups:
                P.add(where, "'groups' has %d entries but the pattern has %d capture "
                             "group(s)" % (len(g), ngroups))
                ok = False
            rule.groups = tuple(toks)

    # actions
    acts = [k for k in ("push", "pop", "next", "embed") if k in r]
    if len(acts) > 1:
        P.add(where, "only one of push, pop, next, embed per rule (got %s)" % ", ".join(acts))
        ok = False
    if "push" in r:
        v = r["push"]
        names = [v] if isinstance(v, str) else v
        if not isinstance(names, list) or not names or not all(isinstance(x, str) for x in names):
            P.add(where, "'push' must be a state name or a non-empty list of names")
            ok = False
        else:
            for x in names:
                if x not in state_names:
                    P.add(where, "push of unknown state '%s'" % x)
                    ok = False
            rule.push = tuple(names)
    if "pop" in r:
        v = r["pop"]
        if v is True:
            rule.pop = 1
        elif isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            rule.pop = v
        else:
            P.add(where, "'pop' must be true or a positive count")
            ok = False
    if "next" in r:
        v = r["next"]
        if not isinstance(v, str) or v not in state_names:
            P.add(where, "next to unknown state %r" % (v,))
            ok = False
        else:
            rule.next = v
    if "param" in r:
        v = r["param"]
        if not ("push" in r or "next" in r):
            P.add(where, "'param' needs 'push' or 'next'")
            ok = False
        elif not isinstance(v, dict) or set(v) - _PARAM_KEYS or "group" not in v:
            P.add(where, "'param' must be {\"group\": n}")
            ok = False
        else:
            gi = v["group"]
            if not isinstance(gi, int) or isinstance(gi, bool) or not 1 <= gi <= ngroups:
                P.add(where, "param group %r is not a capture group of the pattern "
                             "(it has %d)" % (gi, ngroups))
                ok = False
            else:
                rule.param = gi
    if "embed" in r:
        good = _check_embed(P, lang, where, r["embed"], rule, ngroups, vars_, raw_vars)
        ok = ok and good
    if ngroups and not has_grp and not rule.param and not (
            rule.embed >= 0 and lang.embeds[rule.embed].language_group):
        P.add(where, "the pattern has %d capture group(s) but the rule has no 'groups' "
                     "(use (?:...) for grouping)" % ngroups)
        ok = False
    return rule if ok else None


def _check_embed(P, lang, where, e, rule, ngroups, vars_, raw_vars):
    if not isinstance(e, dict):
        P.add(where, "'embed' must be an object")
        return False
    ok = True
    for k in sorted(set(e) - _EMBED_KEYS):
        P.add(where, "embed: unknown key '%s'" % k)
        ok = False
    language, group = e.get("language"), e.get("language_group")
    if ("language" in e) == ("language_group" in e):
        P.add(where, "embed: needs exactly one of 'language' and 'language_group'")
        ok = False
    elif "language" in e and (not isinstance(language, str) or not language):
        P.add(where, "embed: 'language' must be a language name")
        ok = False
    elif "language_group" in e and (
            not isinstance(group, int) or isinstance(group, bool) or not 1 <= group <= ngroups):
        P.add(where, "embed: language_group %r is not a capture group of the pattern "
                     "(it has %d)" % (group, ngroups))
        ok = False
    end = e.get("end")
    if not isinstance(end, str) or not end:
        P.add(where, "embed: 'end' (a regex string) is required")
        return False
    end = _expand(P, where, end, vars_, raw_vars)
    if end is None:
        return False
    if PARAM_REF in end:
        P.add(where, "embed: {{param}} is not allowed in 'end'")
        return False
    n = _compile_check(P, where, end, what="embed end regex")
    if n is None:
        return False
    if n:
        P.add(where, "embed: 'end' may not have capture groups (use (?:...))")
        ok = False
    good, end_tok = _token(P, where, e.get("end_token"), "end_token")
    ok = ok and good
    if not ok:
        return False
    rule.embed = len(lang.embeds)
    lang.embeds.append(Embed(language if "language" in e else None,
                             group if "language_group" in e else 0, end, end_tok))
    return True


def _check_states(P, lang, data, vars_, raw_vars):
    states = data.get("states")
    if not isinstance(states, dict) or not states:
        P.add("", "'states' must be a non-empty object")
        return False
    if "root" not in states:
        P.add("", "'states' has no 'root' state")
    names = set(states)
    for sname in states:
        if not _STATE_NAME_RE.match(sname):
            P.add(_where(sname), "bad state name")
    for sname, sv in states.items():
        st = State(sname)
        where = _where(sname)
        if isinstance(sv, dict):
            for k in sorted(set(sv) - _STATE_KEYS):
                P.add(where, "unknown key '%s'" % k)
            if "default" in sv:
                _, st.default = _token(P, where, sv["default"], "default token")
            if "eol_pop" in sv:
                if not isinstance(sv["eol_pop"], bool):
                    P.add(where, "'eol_pop' must be true or false")
                st.eol_pop = sv["eol_pop"] is True
            rules = sv.get("rules", [])
        else:
            rules = sv
        if not isinstance(rules, list):
            P.add(where, "a state must be a list of rules or "
                         "{\"default\", \"eol_pop\", \"rules\"}")
            rules = []
        for i, r in enumerate(rules):
            rule = _check_rule(P, lang, sname, i, r, names, vars_, raw_vars)
            if rule is not None:
                st.rules.append(rule)
        lang.states[sname] = st
    return True


def _include_cycles(P, lang):
    """Report include cycles; fill State.flat for the acyclic ones."""
    colour = {}
    flat = {}

    def visit(name, chain):
        c = colour.get(name)
        if c == 2:
            return flat.get(name)
        if c == 1:
            cyc = chain[chain.index(name):] + [name]
            P.add(_where(cyc[0]), "include cycle: " + " -> ".join(cyc))
            return None
        colour[name] = 1
        out = []
        good = True
        for r in lang.states[name].rules:
            if r.include is not None:
                sub = visit(r.include, chain + [name])
                if sub is None:
                    good = False
                else:
                    out.extend(sub)
            else:
                out.append(r)
        colour[name] = 2
        if good:
            flat[name] = out
        return flat.get(name)

    ok = True
    for name in lang.states:
        if visit(name, []) is None:
            ok = False
    for name, st in lang.states.items():
        st.flat = flat.get(name, [])
    return ok


def _raw_targets(sv):
    """State names a raw state refers to (include, push, next), read from the
    JSON so that a rule rejected for another reason still counts."""
    rules = sv.get("rules", []) if isinstance(sv, dict) else sv
    out = []
    for r in rules if isinstance(rules, list) else ():
        if not isinstance(r, dict):
            continue
        for k in ("include", "push", "next"):
            v = r.get(k)
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, list):
                out += [x for x in v if isinstance(x, str)]
    return out


def _reachability(P, lang):
    if "root" not in lang.states:
        return
    raw = lang.data["states"]
    seen = {"root"}
    todo = ["root"]
    while todo:
        for t in _raw_targets(raw[todo.pop()]):
            if t not in seen and t in lang.states:
                seen.add(t)
                todo.append(t)
    for name in lang.states:
        if name not in seen:
            P.add(_where(name), "unreachable state (no include, push or next from root "
                                "leads to it)")


def _param_states(P, lang):
    uses = {n for n, st in lang.states.items()
            if any(r.uses_param for r in st.flat)}
    if "root" in uses:
        P.add(_where("root"), "uses {{param}}, but root is never entered with a param")
    for sname, st in lang.states.items():
        for r in st.rules:
            if r.push:
                for k, t in enumerate(r.push):
                    last = k == len(r.push) - 1
                    if t in uses and not (last and r.param):
                        P.add(_where(sname, r.index),
                              "pushes '%s', which uses {{param}}, without 'param' "
                              "(param goes to the last pushed state)" % t)
                    elif last and r.param and t not in uses:
                        P.add(_where(sname, r.index),
                              "'param' given but state '%s' never uses {{param}}" % t)
            if r.next:
                if r.next in uses and not r.param:
                    P.add(_where(sname, r.index),
                          "next to '%s', which uses {{param}}, without 'param'" % r.next)
                elif r.param and r.next not in uses:
                    P.add(_where(sname, r.index),
                          "'param' given but state '%s' never uses {{param}}" % r.next)


def _check_embed_names(P, lang, languages):
    known = {str(x).lower() for x in languages}
    known.add(lang.name)
    for sname, st in lang.states.items():
        for r in st.rules:
            if r.embed >= 0:
                name = lang.embeds[r.embed].language
                if name is not None and name.lower() not in known:
                    P.add(_where(sname, r.index),
                          "embed of unknown language '%s'" % name)


def _validate(data, source, languages=None):
    """-> (Language or None, problems list)."""
    P = _Problems(source)
    if not isinstance(data, dict):
        P.add("", "a definition must be a JSON object")
        return None, P.items
    _check_top(P, data)
    lang = Language(data, source)
    vars_, raw_vars = _check_vars(P, data)
    lang.vars = vars_
    _check_first_line(P, lang, vars_, raw_vars)
    _check_keywords(P, lang, data)
    if _check_states(P, lang, data, vars_, raw_vars):
        if _include_cycles(P, lang):
            _reachability(P, lang)
            _param_states(P, lang)
        if languages is not None:
            _check_embed_names(P, lang, languages)
    return (None if P.items else lang), P.items


def _read(src):
    """path or dict -> (data, source name)."""
    if isinstance(src, dict):
        return src, "<%s>" % (src.get("name") if isinstance(src.get("name"), str) else "dict")
    if not isinstance(src, (str, bytes, os.PathLike)):
        return src, "<%s>" % type(src).__name__
    path = os.fspath(src)
    with open(path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
        except ValueError as e:
            raise ValueError("%s: not valid JSON: %s" % (path, e))
    return data, path


def check(src, languages=None, source=None):
    """Validate a definition (path or dict) and return every problem as a list
    of strings (empty when valid). *languages*: optional iterable of known
    language names/aliases; when given, ``embed`` language names are checked
    against it. A file that is not JSON gives one problem."""
    try:
        data, name = _read(src)
    except (OSError, ValueError) as e:
        return [str(e)]
    return _validate(data, source or name, languages)[1]


def load_language(src, languages=None, source=None):
    """Load and validate one definition (a path or an already parsed dict).
    Returns a :class:`Language`; raises ``ValueError`` with the first problem
    (``"<file>: state 'x' rule n: ..."``; ``"(+n more)"`` appended when there
    are several). Does not register the language."""
    data, name = _read(src)
    lang, problems = _validate(data, source or name, languages)
    if problems:
        msg = problems[0]
        if len(problems) > 1:
            msg += " (+%d more)" % (len(problems) - 1)
        raise ValueError(msg)
    return lang


# --------------------------------------------------------------------------
# Registry (A2). The public API and detection of A4 build on these.
# --------------------------------------------------------------------------

#: Directory of the shipped definitions (``langs/<name>.json``).
LANGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "langs")

_REGISTRY = {}           # name -> Language
_GENERATION = [0]        # bumped by clear_compiled (the Rust glue drops its engines)
_INDEX = {}              # lower-case name / alias / extension -> name
_SHIPPED = []            # [names] of langs/*.json, listed once
_SHIPPED_TRIED = set()   # shipped names loaded (or found replaced) already
_VERSION = [0]           # bumped on every (un)registration (detection caches)

#: ``CONUI_SYNTAX_DIR``: a directory of user definitions, read once at
#: import (like ``CONUI_THEMES_DIR``). Its ``*.json`` are registered before
#: any lookup, so a user file with a shipped name replaces the shipped one.
_USER_DIR = os.environ.get("CONUI_SYNTAX_DIR")
_USER_LOADED = [False]


def _ensure_user():
    """Register the user directory's definitions (once). A broken file
    raises its ValueError, like a broken user theme."""
    if _USER_LOADED[0]:
        return
    _USER_LOADED[0] = True
    d = _USER_DIR
    if not d or not os.path.isdir(d):
        return
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            register_language(os.path.join(d, f))


def user_dir():
    """The ``CONUI_SYNTAX_DIR`` read at import, or None."""
    return _USER_DIR or None


def _reindex():
    """Rebuild the lookup index: names win over aliases, aliases over
    extensions; among equals the first registered wins."""
    _INDEX.clear()
    for name in _REGISTRY:
        _INDEX[name] = name
    for name, lang in _REGISTRY.items():
        for a in lang.aliases:
            _INDEX.setdefault(a.lower(), name)
    for name, lang in _REGISTRY.items():
        for e in lang.extensions:
            _INDEX.setdefault(e, name)


def clear_compiled():
    """Drop every compiled program (done on each (un)registration, since
    programs of one language may hold the embed guards of another)."""
    _GENERATION[0] += 1
    for lang in _REGISTRY.values():
        lang._programs = {}
        lang._param_programs = None


def register_language(src, source=None):
    """Load and validate a definition (path, dict or :class:`Language`) and
    register it under its name, replacing a registered language of the same
    name. Returns the :class:`Language`."""
    _ensure_user()
    lang = src if isinstance(src, Language) else load_language(src, source=source)
    _REGISTRY[lang.name] = lang
    _VERSION[0] += 1
    _reindex()
    clear_compiled()
    return lang


def unregister_language(name):
    """Remove a registered language (no error when absent). A shipped
    definition of that name can be loaded again by :func:`find_language`."""
    _SHIPPED_TRIED.discard(name)
    if _REGISTRY.pop(name, None) is not None:
        _VERSION[0] += 1
        _reindex()
        clear_compiled()


def registered():
    """``{name: Language}`` of the languages registered (or lazily loaded)
    so far; a copy."""
    _ensure_user()
    return dict(_REGISTRY)


def all_languages():
    """``{name: Language}`` of every language: the user directory, the
    registered ones and every shipped definition (loaded now if needed)."""
    _ensure_user()
    for n in shipped_names():
        _load_shipped(n)
    return dict(_REGISTRY)


def registry_version():
    """A number that changes whenever a language is (un)registered."""
    return _VERSION[0]


def shipped_names():
    """Sorted names of the shipped definitions (``langs/*.json`` file names
    without the extension); no file is opened."""
    if not _SHIPPED:
        try:
            _SHIPPED[:] = sorted(f[:-5] for f in os.listdir(LANGS_DIR)
                                 if f.endswith(".json"))
        except OSError:
            pass
    return list(_SHIPPED)


def _load_shipped(name):
    """Register ``langs/<name>.json`` unless a language of that name is
    registered already. True when it is registered afterwards."""
    if name in _REGISTRY:
        return True
    if name in _SHIPPED_TRIED or name not in shipped_names():
        return False
    _SHIPPED_TRIED.add(name)
    lang = load_language(os.path.join(LANGS_DIR, name + ".json"))
    if lang.name not in _REGISTRY:
        register_language(lang)
    return True


def find_language(key):
    """The registered language for *key*: a name, an alias or an extension
    (``".py"``, also ``"py"`` when no name or alias is ``"py"``), compared
    case-insensitively. Shipped definitions load on first use and never
    replace a registered language of the same name. None when unknown."""
    if not isinstance(key, str) or not key:
        return None
    if not _USER_LOADED[0]:
        _ensure_user()
    k = key.lower()
    for attempt in (0, 1, 2):
        name = _INDEX.get(k)
        if name is None and not k.startswith("."):
            name = _INDEX.get("." + k)
        if name is not None:
            return _REGISTRY[name]
        if attempt == 0:
            _load_shipped(k)
        elif attempt == 1:
            # an alias or extension of a shipped file not loaded yet
            pending = [n for n in shipped_names()
                       if n not in _SHIPPED_TRIED and n not in _REGISTRY]
            if not pending:
                break
            for n in pending:
                _load_shipped(n)
    return None


# --------------------------------------------------------------------------
# Compiler and tokenizer (A2)
# --------------------------------------------------------------------------
#
# A state is a tuple of frames ``(language, state, param, guard)``:
#   language  name of the language whose state this is ("" for the body of an
#             embed whose language is unknown: everything gets ``code``)
#   state     state name in that language
#   param     re.escape()d text captured by a ``param`` push, or None
#   guard     None, or ``(host language, embed index)`` on the frame an
#             ``embed`` pushed: the host's ``end`` pattern is tried first, in
#             the same alternation, while this frame or any above it is on top
# The bottom frame is never popped; a pop never removes a guarded frame (only
# its ``end`` does, together with everything above it).
#
# A compiled program is ``(regex, actions, default, eol_pop)``: one
# alternation of the active guards' end patterns (outermost first), then the
# state's rules with includes inlined, each wrapped in a capture group.
# ``actions[m.lastindex]`` is the action of the alternative that matched (the
# wrapping group closes last; the rule's own groups follow it). An action is
# ``(kind, token, extra, op, arg1, arg2)``; tokens are ids, -1 for none.

K_TOK, K_KW, K_GRP, K_END = 0, 1, 2, 3
O_NONE, O_PUSH, O_POP, O_NEXT, O_EMBED, O_END = 0, 1, 2, 3, 4, 5

#: Frames above this are not pushed (the push is ignored and counted).
MAX_FRAMES = 32
#: Characters of a line that are tokenized; the rest gets the default token.
MAX_LINE = 20000
#: Empty matches that change the stack allowed at one position.
MAX_EMPTY = 8
#: Compiled param programs kept per language (LRU).
PARAM_PROGRAMS = 256

#: Token id -> role name (``"syn.keyword"``).
ROLES = tuple(ROLE_PREFIX + t for t in TOKENS)

_CODE = TOKEN_ID["code"]
_NEVER = "(?!)"
_STATS = {"overflow": 0}


def stats():
    """Counters: ``overflow`` = pushes ignored because the stack was full."""
    return dict(_STATS)


def _as_language(lang):
    if isinstance(lang, Language):
        return lang
    found = find_language(lang)
    if found is None:
        raise ValueError("unknown language %r" % (lang,))
    return found


def root_state(lang):
    """The start state of *lang* (a Language or a name): one root frame."""
    return ((_as_language(lang).name, "root", None, None),)


def _resolve(name, base):
    """Language name of a frame -> Language (*base* first, so a language
    that is not registered still finds itself); None when unknown."""
    if name == base.name:
        return base
    lang = _REGISTRY.get(name)
    return lang if lang is not None else find_language(name)


def _action(lang, r, g, dflt):
    tok = dflt if r.token is None else r.token
    if r.groups is not None:
        kind = K_GRP
        extra = tuple((g + 1 + k, dflt if t is None else t) for k, t in enumerate(r.groups))
    elif r.keywords:
        kind, extra = K_KW, (lang.keywords, lang.case_insensitive)
    else:
        kind, extra = K_TOK, None
    if r.push:
        op, a1, a2 = O_PUSH, r.push, (g + r.param if r.param else 0)
    elif r.pop:
        op, a1, a2 = O_POP, r.pop, 0
    elif r.next:
        op, a1, a2 = O_NEXT, r.next, (g + r.param if r.param else 0)
    elif r.embed >= 0:
        lg = lang.embeds[r.embed].language_group
        op, a1, a2 = O_EMBED, r.embed, (g + lg if lg else 0)
    else:
        op, a1, a2 = O_NONE, None, 0
    return (kind, tok, extra, op, a1, a2)


def compile_state(lang, sname, param, guards, base):
    """Build the program for a frame: *lang* (None for an unknown embedded
    language: ``code`` body), state name, escaped *param* or None, the
    active *guards* (outermost first) and the *base* language of the call.
    Returns ``(regex or None, actions, default token id or -1, eol_pop)``."""
    st = lang.states.get(sname) if lang is not None else None
    if st is None:
        dflt, eol = _CODE, False
    else:
        dflt = -1 if st.default is None else st.default
        eol = st.eol_pop
    parts = []
    acts = [None]
    for j, (hname, idx) in enumerate(guards):
        host = _resolve(hname, base)
        if host is None or idx >= len(host.embeds):
            pat, tok = _NEVER, dflt
        else:
            emb = host.embeds[idx]
            pat = emb.end
            tok = dflt if emb.end_token is None else emb.end_token
        parts.append("(" + pat + ")")
        acts.append((K_END, tok, None, O_END, j, 0))
    if st is not None:
        for r in st.flat:
            g = len(acts)
            pat = r.pattern
            if r.uses_param:
                pat = pat.replace(PARAM_REF, _NEVER if param is None else param)
            parts.append("(" + pat + ")")
            acts.append(_action(lang, r, g, dflt))
            acts.extend([None] * r.ngroups)
    regex = re.compile("|".join(parts)) if parts else None
    return regex, tuple(acts), dflt, eol


def _program(base, stack):
    """The compiled program for the top of *stack* (cached on the language:
    a dict for plain states, an LRU of PARAM_PROGRAMS for param states)."""
    top = stack[-1]
    guards = tuple([f[3] for f in stack if f[3] is not None])
    lname, sname, param = top[0], top[1], top[2]
    lang = _resolve(lname, base) if lname else None
    owner = lang if lang is not None else base
    key = (lname, sname, param, guards)
    if param is None:
        progs = owner._programs
        prog = progs.get(key)
        if prog is None:
            prog = progs[key] = compile_state(lang, sname, None, guards, base)
        return prog
    progs = owner._param_programs
    if progs is None:
        progs = owner._param_programs = OrderedDict()
    prog = progs.get(key)
    if prog is None:
        prog = progs[key] = compile_state(lang, sname, param, guards, base)
        if len(progs) > PARAM_PROGRAMS:
            progs.popitem(last=False)
    else:
        progs.move_to_end(key)
    return prog


def _floor(stack):
    """Lowest stack length a pop may leave: just above the topmost guarded
    frame, or 1 (the bottom frame)."""
    i = len(stack) - 1
    while i > 0:
        if stack[i][3] is not None:
            return i + 1
        i -= 1
    return 1


def _param(m, g):
    if not g:
        return None
    v = m.group(g)
    return re.escape(v if v is not None else "")


def _apply(stack, act, m, base):
    """Run the stack action of a matched rule; True when the stack changed."""
    op = act[3]
    if op == O_POP:
        k = min(act[4], len(stack) - _floor(stack))
        if k <= 0:
            return False
        del stack[-k:]
        return True
    if op == O_PUSH:
        names = act[4]
        param = _param(m, act[5])
        lname = stack[-1][0]
        last = len(names) - 1
        changed = False
        for i, nm in enumerate(names):
            if len(stack) >= MAX_FRAMES:
                _STATS["overflow"] += 1
                break
            stack.append((lname, nm, param if i == last else None, None))
            changed = True
        return changed
    if op == O_NEXT:
        top = stack[-1]
        new = (top[0], act[4], _param(m, act[5]), top[3])
        if new == top:
            return False
        stack[-1] = new
        return True
    if op == O_EMBED:
        if len(stack) >= MAX_FRAMES:
            _STATS["overflow"] += 1
            return False
        hname = stack[-1][0]
        host = _resolve(hname, base)
        emb = host.embeds[act[4]]
        key = m.group(act[5]) if act[5] else emb.language
        target = None
        if key:
            target = base if key == base.name else find_language(key)
        guard = (hname, act[4])
        if target is None:
            stack.append(("", "code", None, guard))
        else:
            stack.append((target.name, "root", None, guard))
        return True
    if op == O_END:
        j = act[4]
        c = -1
        for i, f in enumerate(stack):
            if f[3] is not None:
                c += 1
                if c == j:
                    del stack[i:]
                    return True
    return False


def _groups(append, m, pairs, s, e, dflt, ps, pe, pt):
    """Emit the spans of a ``groups`` match into the pending-span chain;
    returns the new pending span. Text of the match outside every group,
    and text before a later group, gets *dflt*; an inner group that starts
    inside an earlier one is clipped (the earlier group wins)."""
    cur = s
    for gi, t in pairs:
        gs = m.start(gi)
        if gs < 0:
            continue
        ge = m.end(gi)
        if gs < cur:
            gs = cur
        if ge <= gs:
            continue
        if gs > cur and dflt >= 0:
            ps, pe, pt = _pend(append, ps, pe, pt, cur, gs, dflt)
        if t >= 0:
            ps, pe, pt = _pend(append, ps, pe, pt, gs, ge, t)
        cur = ge
    if cur < e and dflt >= 0:
        ps, pe, pt = _pend(append, ps, pe, pt, cur, e, dflt)
    return ps, pe, pt


def _pend(append, ps, pe, pt, s, e, t):
    """Add span (s, e, t) after the pending span (ps, pe, pt): merged when
    adjacent with the same token, else the pending one is flushed."""
    if pt == t and pe == s:
        return ps, e, t
    if pt >= 0:
        append((ps, pe, pt))
    return s, e, t


def tokenize_line_ids(lang, text, state=None):
    """Tokenize one line (no newline in *text*). *lang*: Language or name;
    *state*: the end state of the previous line, or None for the root of
    *lang*. Returns ``(spans, end_state)`` with spans ``(start, end,
    token_id)`` (str indices, end exclusive, sorted, non-overlapping,
    adjacent equal tokens merged, untokenized text omitted). Runs in the
    Rust kernel when it is available (``_rust``), with the same result."""
    base = lang if isinstance(lang, Language) else _as_language(lang)
    if _rust.ON:
        r = _rust.tokenize_line(base, text, state)
        if r is not None:
            return r
    return _tokenize_line_py(base, text, state)


def tokenize_lines_ids(lang, lines, state=None):
    """Tokenize consecutive *lines* (a list of str without newlines) from
    *state*, as :func:`tokenize_line_ids` line by line; returns ``(spans per
    line, end state per line)``. One kernel call covers many lines."""
    base = lang if isinstance(lang, Language) else _as_language(lang)
    if _rust.ON:
        r = _rust.tokenize_lines(base, lines, state)
        if r is not None:
            return r
    out, ends = [], []
    for text in lines:
        spans, state = _tokenize_line_py(base, text, state)
        out.append(spans)
        ends.append(state)
    return out, ends


def _tokenize_line_py(base, text, state):
    """The reference tokenizer (pure Python) behind tokenize_line_ids."""
    stack = list(state) if state else [(base.name, "root", None, None)]
    n = len(text)
    limit = n if n <= MAX_LINE else MAX_LINE
    spans = []
    append = spans.append
    prog = _program(base, stack)
    progs = [None] * (len(stack) - 1)   # program per frame, filled lazily
    progs.append(prog)
    regex, acts, dflt, eol = prog
    ps = pe = 0
    pt = -1                              # pending span (merged before append)
    pos = 0
    zw_at = -1
    zw_n = 0
    # One search per token; the Python work per match is constant (no loop
    # over characters). Text between matches gets the state's default token.
    while regex is not None:
        m = regex.search(text, pos, limit)
        if m is None:
            break
        s, e = m.span()
        if s > pos and dflt >= 0:
            if pt == dflt and pe == pos:
                pe = s
            else:
                if pt >= 0:
                    append((ps, pe, pt))
                ps, pe, pt = pos, s, dflt
        act = acts[m.lastindex]
        if e > s:
            kind = act[0]
            if kind == 2:                # K_GRP
                ps, pe, pt = _groups(append, m, act[2], s, e, dflt, ps, pe, pt)
            else:
                t = act[1]
                if kind == 1:            # K_KW
                    kw, ci = act[2]
                    w = text[s:e]
                    t = kw.get(w.lower() if ci else w, t)
                if t >= 0:
                    if pt == t and pe == s:
                        pe = e
                    else:
                        if pt >= 0:
                            append((ps, pe, pt))
                        ps, pe, pt = s, e, t
            pos = e
            if not act[3]:
                continue
            old = len(stack)
            if not _apply(stack, act, m, base):
                continue
        else:
            # Empty match: a stack change is allowed MAX_EMPTY times at one
            # position; otherwise advance one character with the default.
            old = len(stack)
            if act[3] and not (zw_at == s and zw_n >= MAX_EMPTY) and _apply(stack, act, m, base):
                if zw_at == s:
                    zw_n += 1
                else:
                    zw_at, zw_n = s, 1
                pos = s
            else:
                if s >= limit:
                    pos = s
                    break
                if dflt >= 0:
                    ps, pe, pt = _pend(append, ps, pe, pt, s, s + 1, dflt)
                pos = s + 1
                continue
        # the stack changed: find the program of the new top
        k = len(stack)
        if k < old:
            del progs[k:]
            prog = progs[-1]
            if prog is None:
                prog = progs[-1] = _program(base, stack)
        else:
            if k > old:
                progs.extend([None] * (k - old))
            prog = progs[-1] = _program(base, stack)
        regex, acts, dflt, eol = prog
    if dflt >= 0:
        if pos < limit:
            ps, pe, pt = _pend(append, ps, pe, pt, pos, limit, dflt)
        if limit < n:
            ps, pe, pt = _pend(append, ps, pe, pt, limit, n, dflt)
    if pt >= 0:
        append((ps, pe, pt))
    while eol and len(stack) > 1 and stack[-1][3] is None:
        stack.pop()
        del progs[len(stack):]
        prog = progs[-1]
        if prog is None:
            prog = progs[-1] = _program(base, stack)
        eol = prog[3]
    return spans, tuple(stack)


def tokenize_line(lang, text, state=None):
    """Like :func:`tokenize_line_ids` with roles: spans are ``(start, end,
    "syn.<token>")``. Returns ``(spans, end_state)``; *end_state* is a
    hashable tuple to pass as *state* for the next line."""
    spans, end = tokenize_line_ids(lang, text, state)
    roles = ROLES
    return [(s, e, roles[t]) for s, e, t in spans], end


def highlight(text, lang):
    """Tokenize a whole text: one span list (as :func:`tokenize_line`) per
    line of ``text.split("\\n")``; a trailing ``"\\r"`` is never tokenized."""
    base = _as_language(lang)
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    roles = ROLES
    return [[(s, e, roles[t]) for s, e, t in spans]
            for spans in tokenize_lines_ids(base, lines)[0]]


from . import _rust  # noqa: E402  (imports this module back)

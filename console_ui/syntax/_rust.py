"""console_ui.syntax._rust: glue between the tokenizer of
:mod:`console_ui.syntax.engine` and the optional Rust kernel
(``console_ui_core.syntax_tokenize``). Not public API.

The Python engine stays the reference; the kernel must give the same spans
and end states, or not answer. How the work is split:

- Python compiles a state exactly as before (``engine._program``: one
  alternation per (language, state, param, guards)); this module translates
  that pattern from Python ``re`` syntax into the syntax of the Rust
  ``regex`` crate (:func:`translate`) and sends each alternative with the
  action table reduced to numbers. The kernel compiles the alternatives as
  one multi-pattern regex (``regex_automata``, the engine of ``regex``) and
  caches it under the same key. The limits (``MAX_FRAMES``, ``MAX_LINE``,
  ``MAX_EMPTY``) are read when a language's kernel engine is created.
- Line states stay the engine's tuples of frames at the API; the kernel
  works on interned stack ids, and :class:`_Ctx` maps between the two.
  Language/state names become ids assigned here.
- The kernel answers a line, or says what it needs first: a program (Python
  compiles it, also for param states, on demand), an embedded language by
  name (``find_language`` runs here), or "Python must tokenize this line".
  The line is then retried from its start state, so a partial answer never
  escapes.

Compatibility (decided per program, once): a pattern the translator or the
regex crate cannot take sends the lines that reach its state to Python; the
translator takes everything the definitions may use except lookbehind,
lookahead that is not at the end of a rule's top-level branch (a trailing
negative lookahead only for one character), conditionals and the ``x``,
``a``, ``L``, ``u`` flags. Lines that cannot be told apart from Python's
rules are sent to Python too: lines with a newline or lone surrogates;
non-ASCII lines in a program with case-insensitive parts (Python's and
Rust's case folding differ off ASCII); non-ASCII lines with a character on
which Python's ``\\w`` and Rust's Unicode ``\\b`` disagree, in a program
that uses ``\\b``. ``\\w``, ``\\d`` and ``\\s`` are translated into
Python's own sets (``[\\p{L}\\p{N}_]``, ``\\p{Nd}``, ``\\s`` plus
``\\x1c-\\x1f``), limited to the Unicode version of this Python.

``CONUI_SYNTAX_RUST=0`` (read once at import) keeps the Python tokenizer
even when the kernel is there; :func:`set_enabled` switches at run time
(the measure gate compares both).
"""
import os
import unicodedata

from .. import _accel
from . import engine

_ENV = (os.environ.get("CONUI_SYNTAX_RUST") or "").strip().lower()
_WANT = _ENV not in ("0", "off", "no", "false")

#: True when :func:`engine.tokenize_line_ids` should try the kernel.
ON = False

#: Attempts per line before the line goes to Python (each need resolved
#: makes progress; this only bounds a bug).
_TRIES = 64
#: Translated patterns kept (shared by all engines).
_CACHE_MAX = 4096


def _core():
    core = _accel.core
    if core is None or getattr(core, "syntax_tokenize", None) is None:
        return None
    return core


def available():
    """Whether the loaded accelerator has the syntax kernel."""
    return _core() is not None


def enabled():
    """Whether the kernel is in use (available and not switched off)."""
    return ON


def set_enabled(flag):
    """Use the kernel (when available) or not; returns the new state."""
    global ON, _WANT
    _WANT = bool(flag)
    ON = _WANT and available()
    return ON


set_enabled(_WANT)


# --------------------------------------------------------------------------
# Pattern translation: Python re -> regex crate
# --------------------------------------------------------------------------

class Untranslatable(ValueError):
    """The pattern uses something the kernel cannot do exactly."""


_classes = {}


def _age():
    v = unicodedata.unidata_version.split(".")
    return "%s.%s" % (v[0], v[1] if len(v) > 1 else "0")


def classes(age=True):
    """Python's ``\\w``, ``\\d``, ``\\s`` as ``regex`` classes (each one
    bracketed class, usable inside another class), limited to this Python's
    Unicode version when *age*."""
    key = bool(age)
    c = _classes.get(key)
    if c is None:
        lim = "&&\\p{Age=%s}" % _age() if age else ""
        c = _classes[key] = {
            "w": "[\\p{L}\\p{N}_%s]" % lim,
            "d": "[\\p{Nd}%s]" % lim,
            "s": "[\\s\\x{1C}-\\x{1F}]",
        }
    return c


_SIMPLE = {"n": 10, "t": 9, "r": 13, "f": 12, "v": 11, "a": 7}
_HEX = "0123456789abcdefABCDEF"
_OCT = "01234567"
_DIGITS = "0123456789"
_NEVER = "[^\\x{0}-\\x{10FFFF}]"
_ANY = "[\\s\\S]"


def _cp(c):
    return "\\x{%X}" % c


class _T(object):
    """One translation (see :func:`translate`)."""

    def __init__(self, p, cls):
        self.p = p
        self.i = 0
        self.cls = cls
        self.out = []
        self.pyg = 0           # Python groups opened
        self.rg = 0            # Rust groups opened
        self.gmap = [0]        # Python group -> Rust group
        self.la = {}           # Rust wrapper group -> [lookahead groups]
        self.alts = []         # [(Rust wrapper group, start, end)] in self.out
        self.uses_b = False
        self.uses_i = False
        # open groups: (kind, case-insensitive inside, Rust wrapper or 0)
        self.stack = []
        self.ci = False
        self.wrapper = 0

    def fail(self, why):
        raise Untranslatable("%s at %d in %r" % (why, self.i, self.p))

    def peek(self, k=0):
        j = self.i + k
        return self.p[j] if j < len(self.p) else ""

    def lit(self, c):
        """Code point *c* as a literal."""
        if c >= 0x80 and self.ci:
            self.fail("non-ASCII literal in a case-insensitive part")
        ch = chr(c)
        if ch.isascii() and (ch.isalnum() or ch == "_"):
            return ch
        return _cp(c)

    def hexnum(self, n):
        s = self.p[self.i:self.i + n]
        if len(s) != n or any(x not in _HEX for x in s):
            self.fail("bad hex escape")
        self.i += n
        return int(s, 16)

    def escape_cp(self, d, in_class):
        """Code point of a character escape (``\\`` and *d* consumed), or
        None when *d* is not one."""
        if d in _SIMPLE:
            return _SIMPLE[d]
        if d == "x":
            return self.hexnum(2)
        if d == "u":
            return self.hexnum(4)
        if d == "U":
            c = self.hexnum(8)
            if c > 0x10FFFF:
                self.fail("bad code point")
            return c
        if d == "N":
            if self.peek() != "{":
                self.fail("bad \\N escape")
            j = self.p.find("}", self.i)
            if j < 0:
                self.fail("bad \\N escape")
            try:
                c = ord(unicodedata.lookup(self.p[self.i + 1:j]))
            except KeyError:
                self.fail("unknown character name")
            self.i = j + 1
            return c
        if d == "0" or (in_class and d in _OCT):
            s = d
            while len(s) < 3 and self.peek() in _OCT and self.peek():
                s += self.p[self.i]
                self.i += 1
            return int(s, 8)
        if d in _DIGITS:
            if (d in _OCT and self.peek() in _OCT and self.peek(1) in _OCT
                    and self.peek() and self.peek(1)):
                s = d + self.p[self.i:self.i + 2]
                self.i += 2
                c = int(s, 8)
                if c > 0o377:
                    self.fail("bad octal escape")
                return c
            self.fail("backreference")
        if d == "b" and in_class:
            return 8
        if d.isascii() and d.isalnum():
            return None
        return ord(d)

    def class_escape(self, d):
        """A class item for ``\\d \\w \\s \\D \\W \\S`` or None."""
        k = d.lower()
        if k in ("d", "w", "s"):
            c = self.cls[k]
            return c if d == k else "[^" + c + "]"
        return None

    # -- character classes --------------------------------------------------

    def char_class(self):
        """``[`` consumed; returns (negated, [items]) with items Rust class
        items; the closing ``]`` is consumed."""
        neg = False
        if self.peek() == "^":
            neg = True
            self.i += 1
        items = []
        first = True
        while True:
            c = self.peek()
            if not c:
                self.fail("unterminated class")
            if c == "]" and not first:
                self.i += 1
                break
            first = False
            lo, item = self.class_atom()
            if item is None and self.peek() == "-" and self.peek(1) not in ("]", ""):
                self.i += 1
                hi, item2 = self.class_atom()
                if item2 is not None:
                    self.fail("bad character range")
                if hi < lo:
                    self.fail("bad character range")
                if self.ci and hi >= 0x80:
                    self.fail("non-ASCII range in a case-insensitive part")
                items.append(_cp(lo) + "-" + _cp(hi))
            elif item is None:
                if self.ci and lo >= 0x80:
                    self.fail("non-ASCII literal in a case-insensitive part")
                items.append(_cp(lo))
            else:
                items.append(item)
        return neg, items

    def class_atom(self):
        """-> (code point, None) or (None, class item)."""
        c = self.p[self.i]
        self.i += 1
        if c != "\\":
            return ord(c), None
        d = self.peek()
        if not d:
            self.fail("trailing backslash")
        self.i += 1
        item = self.class_escape(d)
        if item is not None:
            return None, item
        cp = self.escape_cp(d, True)
        if cp is None:
            self.fail("bad escape \\%s in a class" % d)
        return cp, None

    @staticmethod
    def class_text(neg, items):
        return "[" + ("^" if neg else "") + "".join(items) + "]"

    # -- the main loop ------------------------------------------------------

    def run(self):
        n = len(self.p)
        while self.i < n:
            self.step()
        if self.stack:
            self.fail("unbalanced parenthesis")
        return "".join(self.out)

    def step(self):
        """Translate one item (a literal, escape, class, group opening or
        closing, quantifier, ``|`` or anchor)."""
        c = self.p[self.i]
        self.i += 1
        out = self.out
        if c == "\\":
            out.append(self.escape())
        elif c == "[":
            out.append(self.class_text(*self.char_class()))
        elif c == "(":
            self.group()
        elif c == ")":
            if not self.stack:
                self.fail("unbalanced parenthesis")
            kind, self.ci, _ = self.stack.pop()
            if kind == "wrap":
                self.wrapper = 0
                self.alts[-1][2] = len(out)
            out.append(")")
        elif c in "*+?":
            out.append(c)
            if self.peek() == "?":
                self.i += 1
                out.append("?")
        elif c == "{":
            out.append(self.brace())
        elif c in "|.^$":
            out.append(c)
        else:
            out.append(self.lit(ord(c)))

    def brace(self):
        """``{`` consumed: a repetition, or a literal ``{`` (sre rules)."""
        p, j = self.p, self.i
        if self.peek() == "}":
            return self.lit(0x7B)
        lo = hi = ""
        while j < len(p) and p[j] in _DIGITS:
            lo += p[j]
            j += 1
        comma = j < len(p) and p[j] == ","
        if comma:
            j += 1
            while j < len(p) and p[j] in _DIGITS:
                hi += p[j]
                j += 1
        else:
            hi = lo
        if j >= len(p) or p[j] != "}":
            return self.lit(0x7B)
        self.i = j + 1
        rep = "{%s,%s}" % (lo or "0", hi) if comma else "{%s}" % lo
        if self.peek() == "?":
            self.i += 1
            rep += "?"
        return rep

    def escape(self):
        d = self.peek()
        if not d:
            self.fail("trailing backslash")
        self.i += 1
        if d == "A":
            return "\\A"
        if d == "Z":
            return "\\z"
        if d in ("b", "B"):
            self.uses_b = True
            return "\\" + d
        item = self.class_escape(d)
        if item is not None:
            return item
        cp = self.escape_cp(d, False)
        if cp is None:
            self.fail("bad escape \\%s" % d)
        return self.lit(cp)

    def group(self):
        p = self.p
        out = self.out
        if self.peek() != "?":
            self.pyg += 1
            self.rg += 1
            self.gmap.append(self.rg)
            kind = "cap"
            out.append("(")
            if not self.stack:
                kind = "wrap"
                self.wrapper = self.rg
                self.alts.append([self.rg, len(out), None])
            self.stack.append((kind, self.ci, 0))
            return
        self.i += 1
        c = self.peek()
        if c == ":":
            self.i += 1
            self.stack.append(("nc", self.ci, 0))
            out.append("(?:")
            return
        if c == "#":
            j = p.find(")", self.i)
            if j < 0:
                self.fail("unterminated comment")
            self.i = j + 1
            return
        if c in ("=", "!"):
            self.i += 1
            self.lookahead(c == "=")
            return
        if c == "<" and self.peek(1) in ("=", "!"):
            self.fail("lookbehind")
        if c in ("P", "<", "("):
            self.fail("named group, backreference or conditional")
        # scoped flags (?imsx-imsx:...)
        j = self.i
        on, off, neg = "", "", False
        while j < len(p) and p[j] not in ":)":
            if p[j] == "-":
                neg = True
            elif neg:
                off += p[j]
            else:
                on += p[j]
            j += 1
        if j >= len(p) or p[j] != ":":
            self.fail("global flags")
        bad = set(on + off) - set("ims")
        if bad:
            self.fail("flag %s" % "".join(sorted(bad)))
        self.i = j + 1
        ci = self.ci
        if "i" in on:
            ci = True
            self.uses_i = True
        if "i" in off:
            ci = False
        self.stack.append(("nc", self.ci, 0))
        self.ci = ci
        out.append("(?%s%s:" % (on, "-" + off if off else ""))

    def lookahead(self, positive):
        """``(?=`` / ``(?!`` consumed."""
        p = self.p
        if not positive and self.peek() == ")":
            self.i += 1
            self.out.append(_NEVER)    # (?!) never matches
            return
        if positive and self.peek() == ")":
            self.i += 1
            self.out.append("(?:)")
            return
        # only at the end of a top-level branch of a rule (inside a wrapper)
        if len(self.stack) != 1 or self.stack[0][0] != "wrap":
            self.fail("lookahead not at the top level of a rule")
        w = self.wrapper
        if positive:
            self.rg += 1
            la = self.rg
            self.out.append("(")
            self.stack.append(("la", self.ci, w))
            depth = len(self.stack)
            # translate the body in place up to its closing parenthesis; a
            # lookaround inside fails in group() (not at the top level)
            n = len(p)
            while True:
                if self.i >= n:
                    self.fail("unterminated lookahead")
                if p[self.i] == ")" and len(self.stack) == depth:
                    break
                self.step()
            self.i += 1
            self.stack.pop()
            self.out.append(")")
        else:
            body = self.single_atom()
            if body is None:
                self.fail("negative lookahead of more than one character")
            self.rg += 1
            la = self.rg
            if body == _ANY:
                self.out.append("(" + body + ")")       # (?!$): a character follows
            else:
                self.out.append("(" + body + "|\\z)")   # (?!c): another one, or the end
        nxt = self.peek()
        if nxt not in ("|", ")"):
            self.fail("lookahead not at the end of a rule branch")
        self.la.setdefault(w, []).append(la)

    def single_atom(self):
        """Body of a negative lookahead that is one character test,
        returned as the complementary atom (``(?!x)`` -> ``[^x]``); the
        closing parenthesis is consumed. None when it is not one."""
        start = self.i
        c = self.peek()
        res = None
        if c == "[":
            self.i += 1
            neg, items = self.char_class()
            res = self.class_text(not neg, items)
        elif c == "\\":
            self.i += 1
            d = self.peek()
            self.i += 1
            if d in ("Z", "A", "b", "B") or not d:
                if d == "Z":
                    res = _ANY     # not at the end: any next character
                else:
                    res = None
            else:
                item = self.class_escape(d)
                if item is not None:
                    res = "[^" + item + "]"
                else:
                    cp = self.escape_cp(d, False)
                    if cp is not None:
                        res = "[^" + _cp(cp) + "]"
        elif c == "$":
            self.i += 1
            res = _ANY
        elif c == ".":
            self.i += 1
            res = "\\n"
        elif c and c not in "()|*+?{^":
            self.i += 1
            res = "[^" + _cp(ord(c)) + "]"
        if res is None or self.peek() != ")":
            self.i = start
            return None
        self.i += 1
        return res


def translate(pattern, cls=None):
    """Translate the pattern of a compiled program (``(r1)|(r2)|...``, as
    ``engine.compile_state`` builds it) into ``regex`` syntax.

    Returns ``(rust_pattern, group_map, lookaheads, uses_b, uses_i, alts)``:
    ``group_map[g]`` is the Rust group of Python group *g* in the whole
    translated alternation; ``lookaheads`` maps a Rust wrapper group to the
    groups standing for its trailing lookaheads; ``alts`` lists ``(wrapper
    group, pattern inside the wrapper)`` per alternative (inside it, group
    ``k`` is group ``wrapper + k`` of the whole). Raises
    :class:`Untranslatable`."""
    t = _T(pattern, cls or classes())
    out = t.run()
    alts = []
    for w, a, b in t.alts:
        if b is None:  # pragma: no cover - run() checks the balance
            t.fail("unbalanced parenthesis")
        alts.append((w, "".join(t.out[a:b])))
    if t.pyg and len(t.alts) == 0:
        t.fail("no alternatives")
    return out, t.gmap, t.la, t.uses_b, t.uses_i, alts


_tcache = {}


def _translate_cached(pattern, cls):
    key = (pattern, cls["w"])
    r = _tcache.get(key)
    if r is None:
        try:
            r = translate(pattern, cls)
        except Untranslatable as e:
            r = e
        except (RecursionError, ValueError) as e:  # pragma: no cover
            r = Untranslatable(str(e))
        if len(_tcache) >= _CACHE_MAX:
            _tcache.clear()
        _tcache[key] = r
    return r


# --------------------------------------------------------------------------
# Engines (one per base language)
# --------------------------------------------------------------------------

class _Ctx(object):
    """The kernel engine of one base language and the id tables."""

    def __init__(self, base, core):
        self.base = base
        self.core = core
        self.gen = engine._GENERATION[0]
        self.lang_ids = {}
        self.lang_names = []
        self.gids = {}
        self.gnames = []
        self.ids = {}            # state tuple -> stack id
        self.tuples = []         # stack id -> state tuple (None: not decoded)
        self.kw = set()          # language ids whose keywords were sent
        code = self.gid("", "code")
        word = classes(True)["w"]
        self.eng = core.syntax_new(code, word, engine.MAX_FRAMES, engine.MAX_LINE,
                                   engine.MAX_EMPTY)
        self.cls = classes(core.syntax_unicode(self.eng))

    def lid(self, name):
        i = self.lang_ids.get(name)
        if i is None:
            i = self.lang_ids[name] = len(self.lang_names)
            self.lang_names.append(name)
        return i

    def gid(self, lname, sname):
        k = (lname, sname)
        i = self.gids.get(k)
        if i is None:
            i = self.gids[k] = len(self.gnames)
            self.gnames.append(k)
        return i

    def sid(self, state):
        """Stack id of a state tuple (interned on first use)."""
        sid = self.ids.get(state)
        if sid is None:
            frames = []
            for lname, sname, param, guard in state:
                if guard is None:
                    frames.append((self.gid(lname, sname), param, -1, 0))
                else:
                    frames.append((self.gid(lname, sname), param, self.lid(guard[0]), guard[1]))
            sid = self.core.syntax_intern(self.eng, frames)
            self.ids[state] = sid
            self._keep(sid, state)
        return sid

    def _keep(self, sid, state):
        t = self.tuples
        if sid >= len(t):
            t.extend([None] * (sid + 1 - len(t)))
        t[sid] = state

    def state(self, sid):
        """State tuple of a stack id."""
        t = self.tuples
        if sid < len(t):
            st = t[sid]
            if st is not None:
                return st
        out = []
        for gid, param, glang, gidx in self.core.syntax_frames(self.eng, sid):
            lname, sname = self.gnames[gid]
            guard = None if glang < 0 else (self.lang_names[glang], gidx)
            out.append((lname, sname, param, guard))
        st = tuple(out)
        self._keep(sid, st)
        self.ids.setdefault(st, sid)
        return st

    def resolve(self, code, arg):
        """Handle a need (1 program, 2 embed, 4 reset). False when this
        engine is no longer valid (the caller falls back to Python)."""
        if code == 1:
            self.compile(arg)
        elif code == 2:
            self.embed(arg)
        else:
            if self.base.__dict__.get("_rust_ctx") is self:
                self.base._rust_ctx = None
            return False
        return engine._GENERATION[0] == self.gen

    def embed(self, key):
        base = self.base
        target = base if key == base.name else engine.find_language(key)
        if target is None:
            gid = self.gid("", "code")
        else:
            gid = self.gid(target.name, "root")
        self.core.syntax_embed(self.eng, key, gid)

    def compile(self, sid):
        """Compile the program of stack *sid* in Python, translate it and
        install it in the kernel. Returns ``(reason, uses_b, uses_i)``:
        *reason* is None, or why the program's lines go to Python."""
        base = self.base
        stack = self.state(sid)
        regex, acts, dflt, eol = engine._program(base, stack)
        core = self.core
        if regex is None:
            core.syntax_compile(self.eng, sid, [], dflt, eol, False, False, True)
            return None, False, False
        tr = _translate_cached(regex.pattern, self.cls)
        if isinstance(tr, Exception):
            core.syntax_compile(self.eng, sid, [], dflt, eol, False, False, False)
            return "untranslatable: %s" % tr, False, False
        _, gmap, las, uses_b, uses_i, walts = tr
        wpat = dict(walts)
        lname = stack[-1][0]
        alts = []
        for g in range(1, len(acts)):
            act = acts[g]
            if act is None:
                continue
            kind, tok, extra, op, a1, a2 = act
            w = gmap[g]             # the wrapper; its pattern's group k is w + k
            pat = wpat[w]
            la = [x - w for x in las.get(w, ())]
            if kind == engine.K_KW:
                lid = self.lid(lname)
                if lid not in self.kw:
                    core.syntax_keywords(self.eng, lid, extra[0], bool(extra[1]))
                    self.kw.add(lid)
                k, karg = 1, lid
            elif kind == engine.K_GRP:
                k, karg = 2, [(gmap[gi] - w, t) for gi, t in extra]
            else:
                k, karg = 0, None
            pg = gmap[a2] - w if a2 else 0
            if op == engine.O_PUSH:
                alt = (pat, la, k, karg, tok, 1, [self.gid(lname, s) for s in a1], pg, None)
            elif op == engine.O_POP:
                alt = (pat, la, k, karg, tok, 2, a1, 0, None)
            elif op == engine.O_NEXT:
                alt = (pat, la, k, karg, tok, 3, self.gid(lname, a1), pg, None)
            elif op == engine.O_EMBED:
                host = engine._resolve(lname, base)
                name = None if a2 else host.embeds[a1].language
                alt = (pat, la, k, karg, tok, 4, self.lid(lname), pg, (a1, name))
            elif op == engine.O_END:
                alt = (pat, la, k, karg, tok, 5, a1, 0, None)
            else:
                alt = (pat, la, k, karg, tok, 0, None, 0, None)
            alts.append(alt)
        if len(alts) != len(walts):  # pragma: no cover - one action per wrapper
            core.syntax_compile(self.eng, sid, [], dflt, eol, False, False, False)
            return "alternatives and actions differ", uses_b, uses_i
        err = core.syntax_compile(self.eng, sid, alts, dflt, eol, uses_b, uses_i, True)
        return (None if err is None else "regex: %s" % err), uses_b, uses_i


def _ctx(base):
    """The valid engine of *base*, created on demand; None without kernel."""
    ctx = base.__dict__.get("_rust_ctx")
    if ctx is not None and ctx.gen == engine._GENERATION[0]:
        return ctx
    core = _core()
    if core is None:
        return None
    ctx = _Ctx(base, core)
    base._rust_ctx = ctx
    return ctx


def _start(base, state):
    if not state:
        return ((base.name, "root", None, None),)
    return state if type(state) is tuple else tuple(state)


def tokenize_line(base, text, state):
    """``engine.tokenize_line_ids`` through the kernel: ``(spans, end)`` or
    None when the Python engine must do this line."""
    st = _start(base, state)
    for _ in range(3):      # a fresh engine after a registry change or reset
        ctx = _ctx(base)
        if ctx is None:
            return None
        try:
            sid = ctx.ids.get(st)
            if sid is None:
                sid = ctx.sid(st)
        except (TypeError, ValueError, KeyError, IndexError):
            return None
        tok = ctx.core.syntax_tokenize
        eng = ctx.eng
        for _ in range(_TRIES):
            spans, b, c = tok(eng, text, sid)
            if spans is not None:
                if c:
                    engine._STATS["overflow"] += c
                t = ctx.tuples
                end = t[b] if b < len(t) else None
                return spans, (end if end is not None else ctx.state(b))
            if b == 3:
                return None
            if not ctx.resolve(b, c):
                break       # stale: loading an embedded language registered it
        else:
            return None
    return None


def tokenize_lines(base, lines, state, _depth=0):
    """Tokenize consecutive *lines* from *state*: ``(spans per line, end
    state per line)``, the kernel doing every line it can in one call and
    the Python engine the others. None when there is no kernel."""
    ctx = _ctx(base)
    if ctx is None:
        return None
    if type(lines) is not list:
        lines = list(lines)
    st = _start(base, state)
    try:
        sid = ctx.sid(st)
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    py = engine._tokenize_line_py
    out = []
    ends = []                 # stack ids
    n = len(lines)
    i = 0
    tries = 0
    while i < n:
        done, sp, en, code, arg, ov = ctx.core.syntax_tokenize_lines(ctx.eng, lines, i, sid)
        if ov:
            engine._STATS["overflow"] += ov
        if sp:
            out.extend(sp)
            ends.extend(en)
            sid = en[-1]
            tries = 0
        i = done
        if code == 0:
            break
        tries += 1
        if code == 3 or tries > _TRIES:
            spans, end = py(base, lines[i], ctx.state(sid))
            out.append(spans)
            sid = ctx.sid(end)
            ends.append(sid)
            i += 1
            tries = 0
            continue
        if not ctx.resolve(code, arg):
            # the engine went stale (loading an embedded language registered
            # it, or a reset): the rest on a fresh engine, else in Python
            state_now = ctx.state(sid)
            ends = [ctx.state(x) for x in ends]
            rest = tokenize_lines(base, lines[i:], state_now, _depth + 1) if _depth < 2 else None
            if rest is not None:
                return out + rest[0], ends + rest[1]
            while i < n:
                spans, state_now = py(base, lines[i], state_now)
                out.append(spans)
                ends.append(state_now)
                i += 1
            return out, ends
    # few distinct stack ids per batch: decode each once
    tup = dict((x, ctx.state(x)) for x in set(ends))
    return out, [tup[x] for x in ends]


# --------------------------------------------------------------------------
# Report (tools/syntax_check.py --rust)
# --------------------------------------------------------------------------

def _first_line(msg):
    msg = str(msg).strip().splitlines()
    return msg[0] if msg else ""


def report(lang):
    """Which programs of *lang* the kernel takes. One dict per state
    (compiled alone; a param state with a sample param ``X``) and per embed
    end guard (compiled over an unknown embedded language)::

        {"program": "state 'tdq'" | "state 'here' (param)" |
                    "embed 2 end guard", "rust": bool, "reason": str or None,
         "declines": [line classes sent to Python]}

    ``rust`` False means every line that reaches the program goes to Python.
    Without the kernel only the translation is checked (``reason`` says so
    when it passes). Lines with a newline or lone surrogates always go to
    Python and are not listed."""
    core = _core()
    out = []
    ctx = _Ctx(lang, core) if core is not None else None
    uses = {n for n, st in lang.states.items() if any(r.uses_param for r in st.flat)}
    items = []
    for sname in lang.states:
        param = "X" if sname in uses else None
        label = "state '%s'%s" % (sname, " (param)" if param else "")
        kw = lang.case_insensitive and any(r.keywords for r in lang.states[sname].flat)
        items.append((label, ((lang.name, "root", None, None),
                              (lang.name, sname, param, None)) if sname != "root" or param
                      else ((lang.name, "root", None, None),), kw))
    for i in range(len(lang.embeds)):
        items.append(("embed %d end guard" % i,
                      ((lang.name, "root", None, None), ("", "code", None, (lang.name, i))),
                      False))
    for label, stack, ci in items:
        if ctx is not None:
            reason, ub, ui = ctx.compile(ctx.sid(stack))
        else:
            regex = engine._program(lang, stack)[0]
            reason, ub, ui = None, False, False
            if regex is not None:
                tr = _translate_cached(regex.pattern, classes())
                if isinstance(tr, Exception):
                    reason = "untranslatable: %s" % tr
                else:
                    ub, ui = tr[3], tr[4]
                    reason = None
        declines = []
        if reason is None:
            if ui:
                declines.append("non-ASCII lines (case-insensitive pattern)")
            if ub:
                declines.append("non-ASCII lines with a character Python's \\w and "
                                "Rust's \\b disagree on (combining marks, No, Pc)")
            if ci:
                declines.append("non-ASCII keyword candidates (case-insensitive keywords)")
        out.append({"program": label, "rust": reason is None,
                    "reason": _first_line(reason) if reason else
                    (None if ctx is not None else "translation only (no kernel)"),
                    "declines": declines})
    return out

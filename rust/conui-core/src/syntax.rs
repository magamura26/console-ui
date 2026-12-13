//! Line tokenizer of `console_ui.syntax`: the kernel behind
//! `console_ui/syntax/_rust.py`.
//!
//! The Python engine (`console_ui/syntax/engine.py`) stays the reference and
//! does everything that needs the definitions: it compiles a state into one
//! alternation (`compile_state`), the glue translates each alternative from
//! Python `re` syntax into `regex` syntax and hands them here together with
//! the action table, already reduced to numbers. Nothing in this module
//! knows a language or state name.
//!
//! The alternatives are compiled as one multi-pattern regex
//! (`regex_automata::meta`, the engine of the `regex` crate): leftmost-first
//! over patterns in order is the same as leftmost-first over the
//! alternation, and the pattern id of a match is the alternative (Python's
//! `m.lastindex`) without asking for capture groups; groups are resolved,
//! anchored at the match start, only for alternatives that use them.
//!
//! Numbers used here, all assigned by the Python side:
//! - a *state* is a global state id (one per language/state name pair);
//! - a *frame* is interned from `(state, param, guard)`; `param` is an
//!   interned string (the `re.escape`d capture of a `param` push) or `NONE`,
//!   the guard is `(host language id, embed index)` or `NONE`;
//! - a *stack* is an interned list of frames (the line state), bottom first;
//! - a *program* belongs to every stack with the same key: top frame's
//!   state and param plus the guards on the stack, outermost first (the key
//!   of `engine._program`).
//!
//! Semantics are those of `engine.tokenize_line_ids`: leftmost-first search
//! from the current position, the alternative found by its wrapper group
//! (Python's `m.lastindex`), its own groups, keyword lookup, state default
//! for the gaps, the zero-width guard, push/pop/next/embed/end, `eol_pop`,
//! the stack cap and the line cap. Offsets are UTF-8 byte offsets inside;
//! spans are returned in code point offsets, as Python `str` indices.
//!
//! When the kernel cannot answer it says why ([`Need`]) before changing
//! anything visible, and the caller retries the whole line: a program to
//! compile, an embedded language to resolve by name, or a line the Python
//! engine must tokenize (a program the regex crate cannot run, or a
//! non-ASCII line where Python's and Rust's Unicode rules may differ).

use std::collections::HashMap;

use regex_automata::meta::{Cache, Regex};
use regex_automata::util::captures::Captures;
use regex_automata::{Anchored, Input, PatternID};

/// "No value" for frame fields and table slots.
pub const NONE: u32 = u32::MAX;

/// Interned tables beyond this many entries (frames, params, stacks,
/// programs together) make [`Engine::tokenize`] answer [`Need::Reset`].
pub const DEFAULT_CAP: usize = 200_000;

/// One frame of the line state.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Frame {
    pub state: u32,
    /// Interned param string or `NONE`.
    pub param: u32,
    /// Guard: host language id or `NONE`.
    pub glang: u32,
    /// Guard: embed index in the host (0 without a guard).
    pub gidx: u32,
}

/// How a match is coloured.
#[derive(Clone, Debug)]
pub enum Kind {
    /// The alternative's token.
    Tok,
    /// Keyword table of the language id; the alternative's token is the fallback.
    Kw(u32),
    /// `(group, token)` pairs, groups of the alternative's pattern.
    Grp(Vec<(usize, i32)>),
}

/// Stack action after a match (groups of the alternative's own pattern,
/// 0 = none).
#[derive(Clone, Debug)]
pub enum Op {
    None,
    /// States to push; the param (from the group) goes to the last one.
    Push(Vec<u32>, usize),
    Pop(usize),
    /// Replace the top state (keeps its guard).
    Next(u32, usize),
    /// Push the embedded language's root guarded by `(host, idx)`; the
    /// language name comes from `group` or is the fixed `name`.
    Embed { host: u32, idx: u32, group: usize, name: Option<String> },
    /// The end pattern of the `j`-th guard (outermost first) matched.
    End(usize),
}

/// One alternative of a program.
#[derive(Clone, Debug)]
pub struct Alt {
    /// The alternative's pattern in `regex` syntax.
    pub pattern: String,
    /// Groups standing for a trailing lookahead: the match really ends where
    /// the first of them that took part starts.
    pub la: Vec<usize>,
    pub kind: Kind,
    /// Token id, -1 for none.
    pub tok: i32,
    pub op: Op,
}

/// A program as the caller describes it.
#[derive(Clone, Debug, Default)]
pub struct Spec {
    /// The alternatives in order (none when the state has no rules).
    pub alts: Vec<Alt>,
    /// Default token id, -1 for none.
    pub dflt: i32,
    pub eol_pop: bool,
    /// Uses `\b` / `\B` (Rust's Unicode word rule may differ from Python's).
    pub uses_b: bool,
    /// Uses case-insensitive matching (case folding differs off ASCII).
    pub uses_i: bool,
    /// False when the caller could not translate the pattern: lines that
    /// reach this program go to Python (`dflt` and `eol_pop` still count).
    pub ok: bool,
}

/// Limits of `engine.py` (`MAX_FRAMES`, `MAX_LINE`, `MAX_EMPTY`).
#[derive(Clone, Copy, Debug)]
pub struct Limits {
    pub max_frames: usize,
    pub max_line: usize,
    pub max_empty: usize,
}

impl Default for Limits {
    fn default() -> Self {
        Limits { max_frames: 32, max_line: 20000, max_empty: 8 }
    }
}

/// Why a line was not tokenized.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Need {
    /// Compile the program of this stack ([`Engine::add_program`]).
    Program(u32),
    /// Resolve this embedded language name ([`Engine::set_embed`]).
    Embed(String),
    /// The Python engine must tokenize this line.
    Python,
    /// The interned tables are full: start a new engine.
    Reset,
}

/// A tokenized line.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Line {
    /// `(start, end, token)` in code points, sorted, merged, gaps omitted.
    pub spans: Vec<(usize, usize, i32)>,
    /// Stack id of the end state.
    pub end: u32,
    /// Pushes ignored because the stack was full.
    pub overflow: u32,
}

struct Program {
    regex: Option<Regex>,
    alts: Vec<Alt>,
    /// Per alternative: capture groups must be resolved after a match.
    caps: Vec<bool>,
    dflt: i32,
    eol_pop: bool,
    uses_b: bool,
    uses_i: bool,
    ok: bool,
}

type ProgKey = (u32, u32, Vec<(u32, u32)>);

#[derive(Default)]
struct Tables {
    frames: Vec<Frame>,
    frame_ix: HashMap<Frame, u32>,
    params: Vec<String>,
    param_ix: HashMap<String, u32>,
    stacks: Vec<Vec<u32>>,
    stack_ix: HashMap<Vec<u32>, u32>,
    /// Program per stack, `NONE` until looked up.
    stack_prog: Vec<u32>,
}

impl Tables {
    fn frame(&mut self, f: Frame) -> u32 {
        if let Some(&i) = self.frame_ix.get(&f) {
            return i;
        }
        let i = self.frames.len() as u32;
        self.frames.push(f);
        self.frame_ix.insert(f, i);
        i
    }

    fn param(&mut self, s: &str) -> u32 {
        if let Some(&i) = self.param_ix.get(s) {
            return i;
        }
        let i = self.params.len() as u32;
        self.params.push(s.to_string());
        self.param_ix.insert(s.to_string(), i);
        i
    }

    fn stack(&mut self, s: &[u32]) -> u32 {
        if let Some(&i) = self.stack_ix.get(s) {
            return i;
        }
        let i = self.stacks.len() as u32;
        self.stacks.push(s.to_vec());
        self.stack_ix.insert(s.to_vec(), i);
        self.stack_prog.push(NONE);
        i
    }

    fn key(&self, s: &[u32]) -> ProgKey {
        let top = self.frames[*s.last().expect("empty stack") as usize];
        let guards = s
            .iter()
            .map(|&f| self.frames[f as usize])
            .filter(|f| f.glang != NONE)
            .map(|f| (f.glang, f.gidx))
            .collect();
        (top.state, top.param, guards)
    }

    /// Lowest stack length a pop may leave (`engine._floor`).
    fn floor(&self, s: &[u32]) -> usize {
        let mut i = s.len() - 1;
        while i > 0 {
            if self.frames[s[i] as usize].glang != NONE {
                return i + 1;
            }
            i -= 1;
        }
        1
    }
}

/// Python's `re.escape` (3.7+): a backslash before each special character.
pub fn py_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 4);
    for c in s.chars() {
        if "()[]{}?*+-|^$\\.&~# \t\n\r\u{b}\u{c}".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

/// Spans being built: the pending span is merged with an adjacent one of
/// the same token before it is pushed (`engine._pend`).
struct Pend {
    out: Vec<(usize, usize, i32)>,
    s: usize,
    e: usize,
    t: i32,
}

impl Pend {
    #[inline]
    fn add(&mut self, s: usize, e: usize, t: i32) {
        if self.t == t && self.e == s {
            self.e = e;
            return;
        }
        if self.t >= 0 {
            self.out.push((self.s, self.e, self.t));
        }
        self.s = s;
        self.e = e;
        self.t = t;
    }

    fn finish(mut self) -> Vec<(usize, usize, i32)> {
        if self.t >= 0 {
            self.out.push((self.s, self.e, self.t));
        }
        self.out
    }
}

/// Byte offset of code point `n` of `s` (or `s.len()`).
fn char_byte(s: &str, n: usize) -> usize {
    s.char_indices().nth(n).map_or(s.len(), |(b, _)| b)
}

/// Spans with byte offsets -> code point offsets (offsets never decrease).
fn to_chars(text: &str, spans: &mut [(usize, usize, i32)]) {
    let (mut b, mut c) = (0usize, 0usize);
    let mut conv = |x: usize| -> usize {
        if x > b {
            c += text[b..x].chars().count();
            b = x;
        }
        c
    };
    for sp in spans.iter_mut() {
        sp.0 = conv(sp.0);
        sp.1 = conv(sp.1);
    }
}

/// The tokenizer state shared by all lines of one base language.
pub struct Engine {
    lim: Limits,
    cap: usize,
    code_state: u32,
    /// Matches a character on which Rust's Unicode `\b` and Python's may
    /// disagree; `None`: every non-ASCII line goes to Python.
    delta: Option<Regex>,
    t: Tables,
    progs: Vec<Program>,
    /// Search cache and capture slots per program.
    scratch: Vec<Option<(Cache, Captures)>>,
    prog_ix: HashMap<ProgKey, u32>,
    keywords: HashMap<u32, (HashMap<String, i32>, bool)>,
    embeds: HashMap<String, u32>,
}

impl Engine {
    /// A new engine. `code_state` is the state of an embed whose language is
    /// unknown (everything `code`). `word` is Python's `\w` as a `regex`
    /// class (e.g. `[\p{L}\p{N}_&&\p{Age=15.0}]`); with `None`, or when it
    /// does not compile, non-ASCII lines are left to Python.
    pub fn new(lim: Limits, code_state: u32, word: Option<&str>) -> Engine {
        let delta = word.and_then(|w| Regex::new(&format!(r"[\w~~{}]", w)).ok());
        Engine {
            lim,
            cap: DEFAULT_CAP,
            code_state,
            delta,
            t: Tables::default(),
            progs: Vec::new(),
            scratch: Vec::new(),
            prog_ix: HashMap::new(),
            keywords: HashMap::new(),
            embeds: HashMap::new(),
        }
    }

    /// Whether non-ASCII lines can be tokenized here at all.
    pub fn unicode(&self) -> bool {
        self.delta.is_some()
    }

    pub fn set_cap(&mut self, cap: usize) {
        self.cap = cap;
    }

    /// Entries in the interned tables.
    pub fn size(&self) -> usize {
        self.t.frames.len() + self.t.params.len() + self.t.stacks.len() + self.progs.len()
    }

    pub fn intern_frame(&mut self, f: Frame) -> u32 {
        self.t.frame(f)
    }

    pub fn intern_param(&mut self, s: &str) -> u32 {
        self.t.param(s)
    }

    pub fn intern_stack(&mut self, frames: &[u32]) -> u32 {
        assert!(!frames.is_empty(), "a stack has at least one frame");
        assert!(frames.iter().all(|&f| (f as usize) < self.t.frames.len()), "unknown frame");
        self.t.stack(frames)
    }

    pub fn stack(&self, sid: u32) -> Option<&[u32]> {
        self.t.stacks.get(sid as usize).map(|v| v.as_slice())
    }

    pub fn frame(&self, fid: u32) -> Option<Frame> {
        self.t.frames.get(fid as usize).copied()
    }

    pub fn param(&self, pid: u32) -> Option<&str> {
        self.t.params.get(pid as usize).map(|s| s.as_str())
    }

    pub fn set_keywords(&mut self, lang: u32, words: HashMap<String, i32>, case_insensitive: bool) {
        self.keywords.insert(lang, (words, case_insensitive));
    }

    /// The embedded language named `key` starts in `state` (a root state,
    /// or `code_state` for an unknown language).
    pub fn set_embed(&mut self, key: &str, state: u32) {
        self.embeds.insert(key.to_string(), state);
    }

    /// Install the program of stack `sid`. On error (the pattern does not
    /// compile, a group number is out of range) the program is still
    /// installed, as one whose lines go to Python, and the message returned.
    pub fn add_program(&mut self, sid: u32, spec: Spec) -> Result<(), String> {
        let stack = self.t.stacks.get(sid as usize).ok_or("unknown stack")?.clone();
        let key = self.t.key(&stack);
        let mut err = None;
        let mut regex = None;
        if spec.ok && !spec.alts.is_empty() {
            let pats: Vec<&str> = spec.alts.iter().map(|a| a.pattern.as_str()).collect();
            let cfg = Regex::config().nfa_size_limit(Some(64 << 20)).hybrid_cache_capacity(8 << 20);
            match Regex::builder().configure(cfg).build_many(&pats) {
                Ok(r) => regex = Some(r),
                Err(e) => err = Some(e.to_string()),
            }
        }
        if let Some(re) = &regex {
            for (i, a) in spec.alts.iter().enumerate() {
                let n = re.group_info().group_len(PatternID::must(i));
                let mut gs = a.la.clone();
                if let Kind::Grp(p) = &a.kind {
                    gs.extend(p.iter().map(|x| x.0));
                }
                match &a.op {
                    Op::Push(_, g) | Op::Next(_, g) | Op::Embed { group: g, .. } => gs.push(*g),
                    _ => {}
                }
                if gs.into_iter().any(|g| g >= n) {
                    err = Some("group number out of range".to_string());
                    break;
                }
            }
        }
        let ok = spec.ok && err.is_none();
        let caps = spec
            .alts
            .iter()
            .map(|a| {
                !a.la.is_empty()
                    || matches!(a.kind, Kind::Grp(_))
                    || matches!(a.op, Op::Push(_, g) | Op::Next(_, g) | Op::Embed { group: g, .. } if g > 0)
            })
            .collect();
        let scratch = if ok { regex.as_ref().map(|r| (r.create_cache(), r.create_captures())) } else { None };
        let prog = Program {
            regex: if ok { regex } else { None },
            alts: if ok { spec.alts } else { Vec::new() },
            caps: if ok { caps } else { Vec::new() },
            dflt: spec.dflt,
            eol_pop: spec.eol_pop,
            uses_b: spec.uses_b,
            uses_i: spec.uses_i,
            ok,
        };
        let pid = match self.prog_ix.get(&key) {
            Some(&p) => {
                self.progs[p as usize] = prog;
                self.scratch[p as usize] = scratch;
                p
            }
            None => {
                let p = self.progs.len() as u32;
                self.progs.push(prog);
                self.scratch.push(scratch);
                self.prog_ix.insert(key, p);
                p
            }
        };
        self.t.stack_prog[sid as usize] = pid;
        match err {
            Some(e) => Err(e),
            None if !spec.ok => Err("not translated".to_string()),
            None => Ok(()),
        }
    }

    #[cfg(test)]
    fn stack_prog_of(&self, sid: u32) -> usize {
        self.t.stack_prog[sid as usize] as usize
    }

    /// Program of the stack, or the need to compile it.
    fn lookup(&mut self, stack: &[u32]) -> Result<usize, Need> {
        let sid = self.t.stack(stack);
        let p = self.t.stack_prog[sid as usize];
        if p != NONE {
            return Ok(p as usize);
        }
        match self.prog_ix.get(&self.t.key(stack)) {
            Some(&p) => {
                self.t.stack_prog[sid as usize] = p;
                Ok(p as usize)
            }
            None => Err(Need::Program(sid)),
        }
    }

    /// Program for the top of `stack`, checked for use on this line.
    fn enter(&mut self, stack: &[u32], text: &str, ascii: bool, delta: &mut Option<bool>) -> Result<usize, Need> {
        let p = self.lookup(stack)?;
        let pr = &self.progs[p];
        if !pr.ok {
            return Err(Need::Python);
        }
        if !ascii {
            if pr.uses_i {
                return Err(Need::Python);
            }
            if pr.uses_b {
                let re = &self.delta;
                let d = *delta.get_or_insert_with(|| re.as_ref().is_none_or(|r| r.is_match(text)));
                if d {
                    return Err(Need::Python);
                }
            }
        }
        Ok(p)
    }

    /// Tokenize one line starting in stack `sid` (see the module docs).
    pub fn tokenize(&mut self, text: &str, sid: u32) -> Result<Line, Need> {
        if self.size() > self.cap {
            return Err(Need::Reset);
        }
        let start = match self.t.stacks.get(sid as usize) {
            Some(s) => s.clone(),
            None => return Err(Need::Python),
        };
        let bytes = text.as_bytes();
        if bytes.contains(&b'\n') {
            return Err(Need::Python); // Python's `$` matches before a final newline
        }
        let ascii = text.is_ascii();
        if !ascii && self.delta.is_none() {
            return Err(Need::Python);
        }
        let n = text.len();
        let limit = if n <= self.lim.max_line || ascii { n.min(self.lim.max_line) } else { char_byte(text, self.lim.max_line) };
        let hay = &text[..limit];
        let mut delta: Option<bool> = None;
        let mut stack = start;
        let mut p = self.enter(&stack, text, ascii, &mut delta)?;
        let mut pend = Pend { out: Vec::new(), s: 0, e: 0, t: -1 };
        let mut pos = 0usize;
        let mut zw_at = usize::MAX;
        let mut zw_n = 0usize;
        let mut overflow = 0u32;
        loop {
            let prog = &self.progs[p];
            let Some(re) = prog.regex.as_ref() else { break };
            let (cache, caps) = self.scratch[p].as_mut().expect("program without scratch");
            let Some(m) = re.search_with(cache, &Input::new(hay).range(pos..)) else { break };
            let (s, mut e) = (m.start(), m.end());
            let ai = m.pattern().as_usize();
            let alt = &prog.alts[ai];
            if prog.caps[ai] {
                // the same match, anchored to its start and its pattern
                let inp = Input::new(hay).range(s..).anchored(Anchored::Pattern(m.pattern()));
                re.search_captures_with(cache, &inp, caps);
                if !caps.is_match() {
                    return Err(Need::Python); // cannot happen
                }
                for &g in &alt.la {
                    if let Some(sp) = caps.get_group(g) {
                        e = sp.start;
                        break;
                    }
                }
            }
            let dflt = prog.dflt;
            if s > pos && dflt >= 0 {
                pend.add(pos, s, dflt);
            }
            let changed;
            if e > s {
                match &alt.kind {
                    Kind::Grp(pairs) => {
                        let mut cur = s;
                        for &(gi, t) in pairs {
                            let Some(sp) = caps.get_group(gi) else { continue };
                            let (mut gs, ge) = (sp.start, sp.end);
                            if gs < cur {
                                gs = cur;
                            }
                            if ge <= gs {
                                continue;
                            }
                            if gs > cur && dflt >= 0 {
                                pend.add(cur, gs, dflt);
                            }
                            if t >= 0 {
                                pend.add(gs, ge, t);
                            }
                            cur = ge;
                        }
                        if cur < e && dflt >= 0 {
                            pend.add(cur, e, dflt);
                        }
                    }
                    kind => {
                        let mut t = alt.tok;
                        if let Kind::Kw(lang) = kind {
                            if let Some((words, ci)) = self.keywords.get(lang) {
                                let w = &hay[s..e];
                                let hit = if !*ci {
                                    words.get(w)
                                } else if w.is_ascii() {
                                    words.get(&w.to_ascii_lowercase())
                                } else {
                                    return Err(Need::Python); // str.lower() off ASCII
                                };
                                if let Some(&k) = hit {
                                    t = k;
                                }
                            }
                        }
                        if t >= 0 {
                            pend.add(s, e, t);
                        }
                    }
                }
                pos = e;
                if matches!(alt.op, Op::None) {
                    continue;
                }
                changed = apply(&mut self.t, &self.embeds, self.code_state, &self.lim, &mut stack, &alt.op, caps, hay, &mut overflow)?;
                if !changed {
                    continue;
                }
            } else {
                // Empty match: a stack change is allowed max_empty times at one
                // position; otherwise advance one character with the default.
                let ok = !matches!(alt.op, Op::None) && !(zw_at == s && zw_n >= self.lim.max_empty);
                if ok && apply(&mut self.t, &self.embeds, self.code_state, &self.lim, &mut stack, &alt.op, caps, hay, &mut overflow)? {
                    if zw_at == s {
                        zw_n += 1;
                    } else {
                        zw_at = s;
                        zw_n = 1;
                    }
                    pos = s;
                } else {
                    if s >= limit {
                        pos = s;
                        break;
                    }
                    let cl = if ascii { 1 } else { hay[s..].chars().next().map_or(1, |c| c.len_utf8()) };
                    if dflt >= 0 {
                        pend.add(s, s + cl, dflt);
                    }
                    pos = s + cl;
                    continue;
                }
            }
            p = self.enter(&stack, text, ascii, &mut delta)?;
        }
        let dflt = self.progs[p].dflt;
        if dflt >= 0 {
            if pos < limit {
                pend.add(pos, limit, dflt);
            }
            if limit < n {
                pend.add(limit, n, dflt);
            }
        }
        let mut spans = pend.finish();
        let mut eol = self.progs[p].eol_pop;
        while eol && stack.len() > 1 && self.t.frames[*stack.last().unwrap() as usize].glang == NONE {
            stack.pop();
            let q = self.lookup(&stack)?;
            eol = self.progs[q].eol_pop;
        }
        if !ascii {
            to_chars(text, &mut spans);
        }
        let end = self.t.stack(&stack);
        Ok(Line { spans, end, overflow })
    }
}

/// Run the stack action of a match (`engine._apply`); true when the stack
/// changed. Asks for an embedded language it has not been told about.
#[allow(clippy::too_many_arguments)]
fn apply(
    t: &mut Tables,
    embeds: &HashMap<String, u32>,
    code_state: u32,
    lim: &Limits,
    stack: &mut Vec<u32>,
    op: &Op,
    caps: &Captures,
    hay: &str,
    overflow: &mut u32,
) -> Result<bool, Need> {
    let group_text = |g: usize| -> &str { caps.get_group(g).map_or("", |sp| &hay[sp.start..sp.end]) };
    match op {
        Op::None => Ok(false),
        Op::Pop(k) => {
            let k = (*k).min(stack.len() - t.floor(stack));
            if k == 0 {
                return Ok(false);
            }
            stack.truncate(stack.len() - k);
            Ok(true)
        }
        Op::Push(states, g) => {
            let param = if *g > 0 { t.param(&py_escape(group_text(*g))) } else { NONE };
            let last = states.len() - 1;
            let mut changed = false;
            for (i, &st) in states.iter().enumerate() {
                if stack.len() >= lim.max_frames {
                    *overflow += 1;
                    break;
                }
                let f = t.frame(Frame { state: st, param: if i == last { param } else { NONE }, glang: NONE, gidx: 0 });
                stack.push(f);
                changed = true;
            }
            Ok(changed)
        }
        Op::Next(st, g) => {
            let top = t.frames[*stack.last().unwrap() as usize];
            let param = if *g > 0 { t.param(&py_escape(group_text(*g))) } else { NONE };
            let new = Frame { state: *st, param, glang: top.glang, gidx: top.gidx };
            if new == top {
                return Ok(false);
            }
            let f = t.frame(new);
            *stack.last_mut().unwrap() = f;
            Ok(true)
        }
        Op::Embed { host, idx, group, name } => {
            if stack.len() >= lim.max_frames {
                *overflow += 1;
                return Ok(false);
            }
            let key = if *group > 0 { group_text(*group) } else { name.as_deref().unwrap_or("") };
            let state = if key.is_empty() {
                code_state
            } else {
                match embeds.get(key) {
                    Some(&s) => s,
                    None => return Err(Need::Embed(key.to_string())),
                }
            };
            let f = t.frame(Frame { state, param: NONE, glang: *host, gidx: *idx });
            stack.push(f);
            Ok(true)
        }
        Op::End(j) => {
            let mut c = 0usize;
            for i in 0..stack.len() {
                if t.frames[stack[i] as usize].glang != NONE {
                    if c == *j {
                        if i == 0 {
                            return Err(Need::Python); // Python fails on an empty stack too
                        }
                        stack.truncate(i);
                        return Ok(true);
                    }
                    c += 1;
                }
            }
            Ok(false)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    type Spans = Vec<(usize, usize, i32)>;

    // Token ids used in the tests.
    const STR: i32 = 1;
    const ESC: i32 = 2;
    const KW: i32 = 3;
    const VAR: i32 = 4;
    const NUM: i32 = 5;
    const OP: i32 = 6;
    const TAG: i32 = 7;
    const META: i32 = 8;
    const CODE: i32 = 9;

    /// One rule: pattern, kind (groups relative to the rule: 1 = its first
    /// own group), token, op (groups relative as well).
    struct R(&'static str, Kind, i32, Op);

    /// Build a program like `compile_state`: guard ends first (as `End`
    /// alternatives with the end token), then the rules.
    fn program(ends: &[(&str, i32)], rules: &[R], dflt: i32, eol_pop: bool, param: Option<&str>) -> Spec {
        let mut alts = vec![];
        for (j, (p, t)) in ends.iter().enumerate() {
            alts.push(Alt { pattern: p.to_string(), la: vec![], kind: Kind::Tok, tok: *t, op: Op::End(j) });
        }
        for r in rules {
            let pattern = r.0.replace("{{param}}", param.unwrap_or("[^\\s\\S]"));
            alts.push(Alt { pattern, la: vec![], kind: r.1.clone(), tok: r.2, op: r.3.clone() });
        }
        Spec { alts, dflt, eol_pop, uses_b: false, uses_i: false, ok: true }
    }

    /// A tiny two-language world: state ids, programs, embed resolution.
    struct World {
        e: Engine,
        /// state -> (default, eol_pop, rules)
        defs: HashMap<u32, (i32, bool, Vec<R>)>,
        /// embed index of host language 0 -> end pattern, end token
        ends: Vec<(&'static str, i32)>,
        langs: HashMap<&'static str, u32>,
    }

    impl World {
        fn new() -> World {
            World { e: Engine::new(Limits::default(), 999, Some(r"[\p{L}\p{N}_]")), defs: HashMap::new(), ends: vec![], langs: HashMap::new() }
        }

        fn root(&mut self, state: u32) -> u32 {
            let f = self.e.intern_frame(Frame { state, param: NONE, glang: NONE, gidx: 0 });
            self.e.intern_stack(&[f])
        }

        fn compile(&mut self, sid: u32) {
            let stack = self.e.stack(sid).unwrap().to_vec();
            let top = self.e.frame(*stack.last().unwrap()).unwrap();
            let ends: Vec<(&str, i32)> = stack
                .iter()
                .map(|&f| self.e.frame(f).unwrap())
                .filter(|f| f.glang != NONE)
                .map(|f| self.ends[f.gidx as usize])
                .collect();
            let param = if top.param == NONE { None } else { Some(self.e.param(top.param).unwrap().to_string()) };
            let spec = match self.defs.get(&top.state) {
                Some((d, eol, rules)) => {
                    let mut s = program(&ends, rules, *d, *eol, param.as_deref());
                    // End tokens default to the state default (as compile_state)
                    for a in s.alts.iter_mut() {
                        if matches!(a.op, Op::End(_)) && a.tok < 0 {
                            a.tok = *d;
                        }
                    }
                    s
                }
                None => program(&ends, &[], CODE, false, None),
            };
            self.e.add_program(sid, spec).unwrap();
        }

        fn line(&mut self, text: &str, sid: u32) -> Result<Line, Need> {
            loop {
                match self.e.tokenize(text, sid) {
                    Err(Need::Program(s)) => self.compile(s),
                    Err(Need::Embed(k)) => {
                        let st = self.langs.get(k.as_str()).copied().unwrap_or(999);
                        self.e.set_embed(&k, st);
                    }
                    r => return r,
                }
            }
        }

        fn lines(&mut self, text: &str, mut sid: u32) -> Vec<(Spans, u32)> {
            text.split('\n')
                .map(|l| {
                    let r = self.line(l, sid).unwrap();
                    sid = r.end;
                    (r.spans, r.end)
                })
                .collect()
        }

        fn depth(&self, sid: u32) -> usize {
            self.e.stack(sid).unwrap().len()
        }
    }

    fn tdq() -> World {
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![
            R("#.*$", Kind::Tok, 0, Op::None),
            R("\"\"\"", Kind::Tok, STR, Op::Push(vec![1], 0)),
            R("[a-z]+", Kind::Kw(0), VAR, Op::None),
            R("[0-9]+", Kind::Tok, NUM, Op::None),
        ]));
        w.defs.insert(1, (STR, false, vec![
            R("\"\"\"", Kind::Tok, STR, Op::Pop(1)),
            R(r"\\.", Kind::Tok, ESC, Op::None),
        ]));
        w.e.set_keywords(0, [("let".to_string(), KW)].into_iter().collect(), false);
        w
    }

    #[test]
    fn multi_line_string() {
        let mut w = tdq();
        let r = w.root(0);
        let out = w.lines("let x = \"\"\"abc\nmid \\n dle\nend\"\"\" 42", r);
        assert_eq!(out[0].0, vec![(0, 3, KW), (4, 5, VAR), (8, 14, STR)]);
        assert_eq!(w.depth(out[0].1), 2);
        assert_eq!(out[1].0, vec![(0, 4, STR), (4, 6, ESC), (6, 10, STR)]);
        assert_eq!(out[2].0, vec![(0, 6, STR), (7, 9, NUM)]);
        assert_eq!(out[2].1, r);
    }

    #[test]
    fn groups_default_and_merging() {
        let mut w = World::new();
        w.defs.insert(0, (STR, false, vec![
            R("(fn)(\\s+)([a-z]+)", Kind::Grp(vec![(1, KW), (2, STR), (3, VAR)]), -1, Op::None),
            R("(x)?y", Kind::Grp(vec![(1, NUM)]), -1, Op::None),
        ]));
        let r = w.root(0);
        let l = w.line("fn  go y xy", r).unwrap();
        // the null group and the gaps get the default; equal neighbours merge
        assert_eq!(l.spans, vec![(0, 2, KW), (2, 4, STR), (4, 6, VAR), (6, 9, STR), (9, 10, NUM), (10, 11, STR)]);
    }

    #[test]
    fn first_rule_wins_and_leftmost_wins() {
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![
            R("ab", Kind::Tok, KW, Op::None),
            R("abc", Kind::Tok, VAR, Op::None),
            R("b", Kind::Tok, NUM, Op::None),
        ]));
        let r = w.root(0);
        assert_eq!(w.line("abc", r).unwrap().spans, vec![(0, 2, KW)]);
        assert_eq!(w.line("xbab", r).unwrap().spans, vec![(1, 2, NUM), (2, 4, KW)]);
    }

    fn embed_world() -> World {
        // language 0 "host" (states 0..), language 1 "inner" (states 10..)
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![
            R("<s>", Kind::Tok, TAG, Op::Embed { host: 0, idx: 0, group: 0, name: Some("inner".into()) }),
            R("```(\\w*)", Kind::Tok, META, Op::Embed { host: 0, idx: 1, group: 1, name: None }),
            R("[a-z]+", Kind::Tok, VAR, Op::None),
        ]));
        w.defs.insert(10, (-1, false, vec![
            R("\"", Kind::Tok, STR, Op::Push(vec![11], 0)),
            R("[0-9]+", Kind::Tok, NUM, Op::None),
            R("[a-z]+", Kind::Tok, KW, Op::Pop(1)),
        ]));
        w.defs.insert(11, (STR, false, vec![R("\"", Kind::Tok, STR, Op::Pop(1))]));
        w.ends = vec![("</s>", TAG), ("^```$", META)];
        w.langs.insert("inner", 10);
        w
    }

    #[test]
    fn embed_guard_fires_inside_a_string() {
        let mut w = embed_world();
        let r = w.root(0);
        let out = w.lines("a <s>1 \"open\nstill</s>b", r);
        assert_eq!(out[0].0, vec![(0, 1, VAR), (2, 5, TAG), (5, 6, NUM), (7, 12, STR)]);
        assert_eq!(w.depth(out[0].1), 3);
        assert_eq!(out[1].0, vec![(0, 5, STR), (5, 9, TAG), (9, 10, VAR)]);
        assert_eq!(out[1].1, r);
    }

    #[test]
    fn pop_stops_at_the_embedded_root_and_unknown_language_is_code() {
        let mut w = embed_world();
        let r = w.root(0);
        let l = w.line("<s>abc def", r).unwrap();
        assert_eq!(w.depth(l.end), 2); // the pops never remove the embed's root
        let out = w.lines("```nope\nx = 1\n```", r);
        assert_eq!(out[1].0, vec![(0, 5, CODE)]);
        assert_eq!(out[2].0, vec![(0, 3, META)]);
        assert_eq!(out[2].1, r);
        let out = w.lines("```inner\n1\n```", r);
        assert_eq!(out[1].0, vec![(0, 1, NUM)]);
        assert_eq!(out[2].1, r);
    }

    #[test]
    fn heredoc_param() {
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![
            R("<<([A-Z.]+)", Kind::Tok, OP, Op::Push(vec![1], 1)),
            R("[a-z]+", Kind::Tok, VAR, Op::None),
        ]));
        w.defs.insert(1, (STR, false, vec![R("^{{param}}$", Kind::Tok, OP, Op::Pop(1))]));
        let r = w.root(0);
        let out = w.lines("cat <<E.F\nEXF\n E.F\nE.F\nx", r);
        let top = *w.e.stack(out[0].1).unwrap().last().unwrap();
        assert_eq!(w.e.param(w.e.frame(top).unwrap().param), Some("E\\.F"));
        assert_eq!(out[1].0, vec![(0, 3, STR)]);
        assert_eq!(out[2].0, vec![(0, 4, STR)]);
        assert_eq!(out[3].0, vec![(0, 3, OP)]);
        assert_eq!(out[3].1, r);
        assert_eq!(out[4].0, vec![(0, 1, VAR)]);
    }

    #[test]
    fn zero_width_guard() {
        let mut w = World::new();
        // an empty match without a stack change advances one character
        w.defs.insert(0, (STR, false, vec![R("x*", Kind::Tok, KW, Op::None)]));
        let r = w.root(0);
        assert_eq!(w.line("abxxc", r).unwrap().spans, vec![(0, 2, STR), (2, 4, KW), (4, 5, STR)]);
        // endless zero-width push: MAX_EMPTY pushes at one position
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![R("", Kind::Tok, -1, Op::Push(vec![0], 0))]));
        let r = w.root(0);
        let l = w.line("", r).unwrap();
        assert_eq!(w.depth(l.end), 1 + 8);
        let l = w.line("abc", r).unwrap();
        assert!(w.depth(l.end) <= 32);
        // push/pop loop terminates and every character is coloured once
        let mut w = World::new();
        w.defs.insert(0, (NUM, false, vec![R("(?:)", Kind::Tok, -1, Op::Push(vec![1], 0))]));
        w.defs.insert(1, (STR, false, vec![R("(?:)", Kind::Tok, -1, Op::Pop(1))]));
        let r = w.root(0);
        let l = w.line("aaa", r).unwrap();
        assert_eq!(l.spans.iter().map(|s| s.1 - s.0).sum::<usize>(), 3);
    }

    #[test]
    fn stack_cap_and_line_cap() {
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![
            R("\\{", Kind::Tok, OP, Op::Push(vec![0], 0)),
            R("\\}", Kind::Tok, OP, Op::Pop(1)),
        ]));
        let r = w.root(0);
        let l = w.line(&"{".repeat(100), r).unwrap();
        assert_eq!(w.depth(l.end), 32);
        assert_eq!(l.overflow, 100 - 32 + 1);
        assert_eq!(l.spans, vec![(0, 100, OP)]);
        let l = w.line(&"}".repeat(40), l.end).unwrap();
        assert_eq!(l.end, r);
        // line cap: in a state with a default, the rest gets the default
        let mut w = World::new();
        w.e.lim.max_line = 10;
        w.defs.insert(0, (-1, false, vec![R("[a-z]+", Kind::Tok, VAR, Op::None), R("\"", Kind::Tok, STR, Op::Push(vec![1], 0))]));
        w.defs.insert(1, (STR, false, vec![R("\"", Kind::Tok, STR, Op::Pop(1))]));
        let r = w.root(0);
        let l = w.line("ab \"x  \"   yy", r).unwrap();
        assert_eq!(l.spans, vec![(0, 2, VAR), (3, 8, STR)]); // root has no default
        let l = w.line("ab \"x   yyyyyyy", r).unwrap();
        assert_eq!(l.spans, vec![(0, 2, VAR), (3, 15, STR)]);
        let l = w.line("é abcdefgh xyz", r).unwrap(); // the cap counts code points
        assert_eq!(l.spans, vec![(2, 10, VAR)]);
    }

    #[test]
    fn eol_pop() {
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![R("#", Kind::Tok, META, Op::Push(vec![1], 0))]));
        w.defs.insert(1, (META, true, vec![R("\"", Kind::Tok, STR, Op::Push(vec![2], 0))]));
        w.defs.insert(2, (STR, true, vec![]));
        let r = w.root(0);
        let l = w.line("#if \"x", r).unwrap();
        assert_eq!(l.end, r);
        assert_eq!(l.spans, vec![(0, 4, META), (4, 6, STR)]);
    }

    #[test]
    fn non_ascii_offsets_and_python_lines() {
        let mut w = tdq();
        let r = w.root(0);
        let l = w.line("é 12 \"\"\"ü", r).unwrap();
        assert_eq!(l.spans, vec![(2, 4, NUM), (5, 9, STR)]);
        assert_eq!(w.e.tokenize("a\nb", r), Err(Need::Python));
        // a case-insensitive program sends non-ASCII lines to Python
        let mut w = World::new();
        w.defs.insert(0, (-1, false, vec![R("(?i:abc)", Kind::Tok, KW, Op::None)]));
        let r = w.root(0);
        w.compile(r);
        let p = w.e.stack_prog_of(r);
        w.e.progs[p].uses_i = true;
        assert_eq!(w.e.tokenize("ABC", r).unwrap().spans, vec![(0, 3, KW)]);
        assert_eq!(w.e.tokenize("ABC é", r), Err(Need::Python));
        // \b: only lines with a character the word rules disagree on
        w.e.progs[p].uses_i = false;
        w.e.progs[p].uses_b = true;
        assert!(w.e.tokenize("abc é", r).is_ok());
        assert_eq!(w.e.tokenize("abc \u{301}", r), Err(Need::Python)); // combining mark
        assert_eq!(w.e.tokenize("abc \u{b2}", r), Err(Need::Python)); // superscript two (No)
    }

    #[test]
    fn trailing_lookahead_groups() {
        // `[a-z]+(?=\()` written as `[a-z]+(\()` with the group as lookahead
        let mut e = Engine::new(Limits::default(), 999, None);
        let f = e.intern_frame(Frame { state: 0, param: NONE, glang: NONE, gidx: 0 });
        let r = e.intern_stack(&[f]);
        let spec = Spec {
            alts: vec![
                Alt { pattern: r"[a-z]+(\()".into(), la: vec![1], kind: Kind::Tok, tok: KW, op: Op::None },
                Alt { pattern: "[a-z]+".into(), la: vec![], kind: Kind::Tok, tok: VAR, op: Op::None },
            ],
            dflt: -1,
            eol_pop: false,
            uses_b: false,
            uses_i: false,
            ok: true,
        };
        e.add_program(r, spec).unwrap();
        assert_eq!(e.tokenize("f(x) y", r).unwrap().spans, vec![(0, 1, KW), (2, 3, VAR), (5, 6, VAR)]);
    }

    #[test]
    fn untranslated_and_bad_programs_go_to_python() {
        let mut e = Engine::new(Limits::default(), 999, None);
        let f = e.intern_frame(Frame { state: 0, param: NONE, glang: NONE, gidx: 0 });
        let r = e.intern_stack(&[f]);
        assert!(e.add_program(r, Spec { alts: vec![Alt { pattern: "a(?=b)".into(), la: vec![], kind: Kind::Tok, tok: 1, op: Op::None }], dflt: -1, ok: true, ..Spec::default() }).is_err());
        assert_eq!(e.tokenize("ab", r), Err(Need::Python));
        assert!(e.add_program(r, Spec { alts: vec![Alt { pattern: "a".into(), la: vec![], kind: Kind::Grp(vec![(1, 2)]), tok: 1, op: Op::None }], dflt: -1, ok: true, ..Spec::default() }).is_err());
        assert_eq!(e.tokenize("ab", r), Err(Need::Python));
        assert!(e.add_program(r, Spec { ok: false, ..Spec::default() }).is_err());
        assert_eq!(e.tokenize("ab", r), Err(Need::Python));
        assert_eq!(e.tokenize("ab", 77), Err(Need::Python));
    }

    #[test]
    fn reset_when_full() {
        let mut w = tdq();
        let r = w.root(0);
        w.e.set_cap(1);
        assert_eq!(w.e.tokenize("x", r), Err(Need::Reset));
    }

    #[test]
    fn escape_like_python() {
        assert_eq!(py_escape("a.b-c d\t#~&"), "a\\.b\\-c\\ d\\\t\\#\\~\\&");
        assert_eq!(py_escape("é_x/"), "é_x/");
    }

    #[test]
    fn regex_crate_features_the_translation_relies_on() {
        // empty class never matches; nested classes, Age, symmetric difference
        assert!(!Regex::new(r"[^\x{0}-\x{10FFFF}]").unwrap().is_match("a\u{10FFFF}"));
        let w = Regex::new(r"^[\p{L}\p{N}_&&\p{Age=13.0}]+$").unwrap();
        assert!(w.is_match("aé_²9"));
        assert!(!w.is_match("\u{301}"));
        assert!(Regex::new(r"[\w~~[\p{L}\p{N}_]]").unwrap().is_match("\u{301}"));
        assert!(Regex::new(r"[\x{5B}[^\s\x{1C}-\x{1F}]]").is_ok());
        // ASCII and Unicode word boundaries agree on ASCII text
        assert!(Regex::new(r"\bab\b").unwrap().is_match("x ab."));
    }
}

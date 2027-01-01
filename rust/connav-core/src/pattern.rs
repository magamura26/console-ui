//! Patterns a user typed, compiled: for the search in files (`find/scan.rs`)
//! and for the names of a multi-rename (`rename.rs`).
//!
//! The matcher is `regex-automata`: it goes over the text once, in time
//! proportional to the text times the size of the pattern, whatever the
//! pattern is. There is no backtracking, so there are no backreferences and
//! no look-around either; a pattern with one of them is `invalid-pattern`.
//! The syntax is that of the Rust `regex` crate, which is near Python's
//! `re`.
//!
//! A pattern is bounded three ways: `MAX_PATTERN` bytes of text, the depth
//! of its groups (the parser's own bound, 250), and `NFA_LIMIT` bytes for
//! each compiled automaton, which stops `(\w{1000}){1000}` while it is
//! built. A pattern for a search in files (`Rules::lines`) has a fourth
//! bound, the places a match may be at at the same time (`crowd.rs`): with
//! too many of them it would crawl over a text that is made for it. Beyond a
//! bound the answer is `pattern-too-large`. A pattern for names has a bound
//! for the memory of its groups in its place (`GROUPS_LIMIT`), and none for
//! what it costs: that is measured while it runs (`rename.rs`).
//!
//! A plain text (`plain`) is no pattern: it is looked for as its bytes, up to
//! `MAX_PLAIN` of them. Only one with letters for a search that does not tell
//! case apart, or for whole words, is a pattern, with the bounds above.
//!
//! Errors. `invalid-pattern` and `pattern-too-large` say in `detail` where
//! and why: `position <n>: <words>`, with the character of the pattern the
//! words are about, counted from 0, or only the words when no place is
//! known. The words are the parser's, in English, for a line of details.
//! Two forms of `pattern-too-large` for a search have a number a caller can
//! use, and are always written like this:
//!
//! ```text
//! position 1: the counted repeat .{0,N} is too large for a search; N may be 170, perhaps some more
//! the text is too long for this search; 2300 characters may be, perhaps some more
//! ```
//!
//! The number is one that was tried and is taken in this very pattern (or for
//! the beginning of this text). It is near the largest one and need not be it,
//! and the words say so.

use regex_automata::meta;
use regex_automata::nfa::thompson;
use regex_automata::util::captures::Captures;
use regex_automata::util::look::Look;
use regex_automata::util::prefilter::Prefilter;
use regex_automata::util::syntax;
use regex_automata::{Input, Match, MatchKind};

use crate::error::{Code, Error, Result};

mod crowd;

/// The code of an error that says: this is no pattern.
pub const INVALID_PATTERN: &str = "invalid-pattern";
/// The code of an error that says: the pattern, or what it compiles to, is
/// larger than the engine allows.
pub const PATTERN_TOO_LARGE: &str = "pattern-too-large";

/// Bytes of the text of a pattern.
pub const MAX_PATTERN: usize = 32 * 1024;
/// Bytes of a plain text that is no pattern: as many as the search over the
/// pieces of a very long line finds for certain (`find/scan.rs`).
pub const MAX_PLAIN: usize = 64 * 1024;
/// Bytes of one compiled automaton (there are two, for the two directions).
const NFA_LIMIT: usize = 4 << 20;
/// Bytes of the table for patterns that need no search for their groups.
const ONEPASS_LIMIT: usize = 1 << 20;
/// Bytes for the places of all groups, in the slowest matcher: it has a row of
/// them for each state, twice, and may copy all of it for one byte of the text.
/// A pattern of 1000 states may have 2000 groups.
const GROUPS_LIMIT: usize = 64 << 20;
/// Bytes a search may use to remember states it has worked out, for each
/// direction. When a pattern needs more, the search goes on without.
const CACHE_LIMIT: usize = 4 << 20;

#[derive(Clone, Copy, Debug, Default)]
pub struct Rules {
    /// Upper and lower case are different letters.
    pub case: bool,
    /// The match begins and ends at the border of a word.
    pub word: bool,
    /// `^` and `$` are the start and the end of a line, and a line ends with
    /// `\n`. (A `\r` before that is no part of the line: who searches takes
    /// it off, `find/scan.rs`. A `\r` anywhere else is a character.)
    pub lines: bool,
}

/// A compiled pattern.
#[derive(Debug)]
pub struct Pattern {
    regex: meta::Regex,
    /// The bytes it stands for, where it is a plain text and no pattern;
    /// `regex` is of no use then.
    plain: Option<(Prefilter, Vec<u8>)>,
    /// The matcher for a search in files, where the one of the library may be
    /// slow.
    crowd: Option<Box<crowd::Crowd>>,
    /// It asks for the start or the end of the whole text (`\A`, `\z`).
    whole: bool,
    states: usize,
}

fn error(code: &'static str, position: Option<usize>, words: &str) -> Error {
    let detail = match position {
        Some(at) => format!("position {at}: {words}"),
        None => words.to_string(),
    };
    Error::new(Code::Other(code)).with_detail(detail)
}

/// `invalid-pattern` for the character `position` of a pattern.
pub fn invalid(position: Option<usize>, words: &str) -> Error {
    error(INVALID_PATTERN, position, words)
}

/// The position and the words of a parser error. The crate that has the
/// parser is no dependency of this one, so its error is read as the text it
/// makes, which for a pattern of one line is
///
/// ```text
/// regex parse error:
///     a(b
///      ^
/// error: unclosed group
/// ```
fn read_error(pattern: &str, message: &str) -> Error {
    let words = message.rsplit("error: ").next().unwrap_or(message).trim();
    let mut lines = message.lines().skip(1);
    let position = match (lines.next(), lines.next()) {
        (Some(shown), Some(marks)) if shown.get(4..) == Some(pattern) => marks.find('^').and_then(|at| at.checked_sub(4)),
        _ => None,
    };
    invalid(position, words)
}

/// `text` as a pattern that matches exactly it.
pub fn literal(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 8);
    for c in text.chars() {
        if c.is_ascii() && !c.is_ascii_alphanumeric() {
            out.push_str(&format!("\\x{:02X}", c as u32));
        } else {
            out.push(c);
        }
    }
    out
}

/// A pattern that matches exactly `bytes`, whatever they are as text.
pub fn bytes(bytes: &[u8]) -> Result<Pattern> {
    let mut text = String::with_capacity(bytes.len() * 4 + 8);
    text.push_str("(?-u)");
    for b in bytes {
        text.push_str(&format!("\\x{b:02X}"));
    }
    build(&text, &syntax_of(Rules { case: true, ..Rules::default() }), Care::None)
}

fn syntax_of(rules: Rules) -> syntax::Config {
    // utf8(false): a file may hold any bytes, and a pattern may ask for them
    syntax::Config::new().utf8(false).case_insensitive(!rules.case).multi_line(rules.lines)
}

/// The plain text `text`, for a search.
pub fn plain(text: &str, rules: Rules) -> Result<Pattern> {
    let too_long = |n: usize| error(PATTERN_TOO_LARGE, None, &format!("the text is too long for this search; {n} characters may be, perhaps some more"));
    // (a character that is no letter is the same in both cases)
    if !rules.word && (rules.case || !text.chars().any(char::is_alphabetic)) {
        if text.len() > MAX_PLAIN {
            return Err(too_long(text.char_indices().take_while(|(at, c)| at + c.len_utf8() <= MAX_PLAIN).count()));
        }
        if let Some(finder) = Prefilter::new(MatchKind::LeftmostFirst, &[text]) {
            let none = meta::Regex::builder().build_many::<&str>(&[]);
            let regex = none.map_err(|e| invalid(None, &e.to_string()))?;
            return Ok(Pattern { regex, plain: Some((finder, text.as_bytes().to_vec())), crowd: None, whole: false, states: 1 });
        }
    }
    compile_as_typed(&literal(text), rules, Care::Full).map_err(|e| {
        if e.code.as_str() != PATTERN_TOO_LARGE {
            return e;
        }
        let begin = |n: usize| text.char_indices().nth(n).map_or(text, |(end, _)| &text[..end]);
        largest(text.chars().count(), |n, care| compile_as_typed(&literal(begin(n)), rules, care).is_ok()).map_or(e, too_long)
    })
}

/// A number below `refused` for which `taken` says yes, near the largest
/// one. None: there is none.
fn largest(refused: usize, taken: impl Fn(usize, Care) -> bool) -> Option<usize> {
    let (mut low, mut high) = (refused / 2, refused);
    while low > 0 && !taken(low, Care::Trial) {
        (low, high) = (low / 2, low);
    }
    if low == 0 {
        return None;
    }
    let near = |mut low: usize, mut high: usize, care: Care, tries: usize| {
        for _ in 0..tries {
            if high - low <= 1 + low / 20 {
                break;
            }
            let middle = (low + high) / 2;
            if taken(middle, care) {
                low = middle;
            } else {
                high = middle;
            }
        }
        low
    };
    low = near(low, high, Care::Trial, usize::MAX);
    // the trial is quick, and it refuses a shape that has large sets and few
    // of them: a careful look tells whether this is such a one. (Such a look
    // takes long when the answer is no, so there are few of these.)
    let trial = low;
    let mut more = low + low / 4 + 1;
    while more < refused && taken(more, Care::Full) {
        (low, more) = (more, more * 2);
    }
    Some(if low > trial { near(low, more.min(refused), Care::Full, 2) } else { low })
}

/// A counted repeat in the text of a pattern: `{n}`, `{n,}`, `{n,m}`.
#[derive(Debug, PartialEq)]
struct Repeat {
    /// Where what it repeats begins, its `{`, and behind its `}`.
    item: usize,
    open: usize,
    end: usize,
    least: usize,
    /// `Some(None)`: `{n,}`.
    most: Option<Option<usize>>,
}

impl Repeat {
    fn count(&self) -> usize {
        self.most.flatten().unwrap_or(self.least)
    }

    /// Its braces with `n`, written as `shown`, for the larger number.
    fn with(&self, n: usize, shown: &str) -> String {
        match self.most {
            None => format!("{{{shown}}}"),
            Some(None) => format!("{{{shown},}}"),
            Some(Some(_)) => format!("{{{},{shown}}}", self.least.min(n)),
        }
    }
}

/// The counted repeats of `text`, which is a pattern.
fn repeats(text: &str) -> Vec<Repeat> {
    let b = text.as_bytes();
    let mut out = Vec::new();
    // (every mark of the syntax is ASCII, so bytes will do)
    let (mut at, mut item, mut groups) = (0, 0, Vec::new());
    // behind the `}` of the `{` at `at`
    let shut = |at: usize| at + b[at..].iter().position(|c| *c == b'}').map_or(b.len() - at, |n| n + 1);
    // behind the end of the class that begins at `at`
    let class = |mut at: usize| {
        let mut depth = 0usize;
        while at < b.len() {
            match b[at] {
                b'\\' => at += 1,
                b'[' => {
                    depth += 1;
                    // a bracket right at the start is one of the class
                    at += (b.get(at + 1) == Some(&b'^')) as usize;
                    at += (b.get(at + 1) == Some(&b']')) as usize;
                }
                b']' => {
                    depth -= 1;
                    if depth == 0 {
                        return at + 1;
                    }
                }
                _ => {}
            }
            at += 1;
        }
        b.len()
    };
    while at < b.len() {
        match b[at] {
            b'\\' => {
                item = at;
                at += 2;
                if matches!(b.get(at - 1), Some(b'p' | b'P' | b'x' | b'u' | b'U' | b'b')) && b.get(at) == Some(&b'{') {
                    at = shut(at);
                }
                // (in a comment anything may stand behind it)
                while b.get(at).is_some_and(|c| c & 0xC0 == 0x80) {
                    at += 1;
                }
            }
            b'[' => {
                item = at;
                at = class(at);
            }
            b'(' => {
                groups.push(at);
                at += 1;
            }
            b')' => {
                item = groups.pop().unwrap_or(at);
                at += 1;
            }
            b'{' => {
                let end = shut(at);
                let inner = text.get(at + 1..end - 1).unwrap_or_default();
                let number = |s: &str| s.trim().parse::<usize>().ok();
                let found = match inner.split_once(',') {
                    None => number(inner).map(|n| (n, None)),
                    Some((n, m)) if m.trim().is_empty() => number(n).map(|n| (n, Some(None))),
                    Some((n, m)) => number(n).zip(number(m)).map(|(n, m)| (n, Some(Some(m)))),
                };
                if let Some((least, most)) = found {
                    out.push(Repeat { item, open: at, end, least, most });
                }
                at = end;
            }
            b'*' | b'+' | b'?' => at += 1,
            _ => {
                item = at;
                at += 1;
                while b.get(at).is_some_and(|c| c & 0xC0 == 0x80) {
                    at += 1;
                }
            }
        }
    }
    out
}

/// `e`, that `text` is too large, with the counted repeat that makes it so
/// and a number that would do (module text), where there is one.
fn with_limit(e: Error, text: &str, taken: impl Fn(&str, Care) -> bool) -> Error {
    if e.code.as_str() != PATTERN_TOO_LARGE || text.len() > MAX_PATTERN {
        return e;
    }
    let mut all = repeats(text);
    // the largest first; it is one of three, or it is not said
    all.sort_by_key(|r| std::cmp::Reverse(r.count()));
    for r in all.iter().take(3) {
        let put = |n: usize| format!("{}{}{}", &text[..r.open], r.with(n, &n.to_string()), &text[r.end..]);
        if let Some(n) = largest(r.count(), |n, care| taken(&put(n), care)) {
            let shape = format!("{}{}", &text[r.item..r.open], r.with(n, "N"));
            let words = format!("the counted repeat {shape} is too large for a search; N may be {n}, perhaps some more");
            return error(PATTERN_TOO_LARGE, Some(text[..r.item].chars().count()), &words);
        }
    }
    e
}

/// How much is done to find out whether a pattern is quick on every text
/// (`crowd.rs`).
#[derive(Clone, Copy, PartialEq)]
enum Care {
    /// Nothing: it is not for a search.
    None,
    /// Nothing, and its groups are wanted.
    Groups,
    /// The trial alone. What passes it is taken; what does not may be.
    Trial,
    /// The trial, and a walk through all the sets of places, which can take
    /// a second.
    Full,
}

/// `compile`, for a pattern for names whose groups are asked for: `each_match`
/// of any other knows the whole match only. `Pattern::fits` says whether they
/// can be had.
pub fn compile_with_groups(text: &str, rules: Rules) -> Result<Pattern> {
    compile_as_typed(text, rules, Care::Groups)
}

/// Compiles the pattern `text` as the user typed it.
pub fn compile(text: &str, rules: Rules) -> Result<Pattern> {
    if !rules.lines {
        return compile_as_typed(text, rules, Care::None);
    }
    compile_as_typed(text, rules, Care::Full).map_err(|e| with_limit(e, text, |text, care| compile_as_typed(text, rules, care).is_ok()))
}

fn compile_as_typed(text: &str, rules: Rules, care: Care) -> Result<Pattern> {
    if text.len() > MAX_PATTERN {
        return Err(error(PATTERN_TOO_LARGE, None, "the text of the pattern is too long"));
    }
    let syntax = syntax_of(rules);
    // alone first, so that a position is one in what was typed
    if let Err(e) = syntax::parse_with(text, &syntax) {
        return Err(read_error(text, &e.to_string()));
    }
    if !rules.word {
        return build(text, &syntax, care);
    }
    let around = |inner: &str| format!(r"\b{{start-half}}(?:{inner})\b{{end-half}}");
    let whole = around(text);
    if syntax::parse_with(&whole, &syntax).is_ok() {
        return build(&whole, &syntax, care);
    }
    // a pattern that ends in a comment, after `(?x)`: the comment ends with
    // the line
    build(&around(&format!("{text}\n")), &syntax, care)
}

fn build(text: &str, syntax: &syntax::Config, care: Care) -> Result<Pattern> {
    let too_large = || error(PATTERN_TOO_LARGE, None, "the compiled pattern is too large");
    // for what the matcher does not tell: which places the pattern asks for
    // and how large it is
    let nfa = thompson::Compiler::new()
        .syntax(*syntax)
        .configure(thompson::Config::new().nfa_size_limit(Some(NFA_LIMIT)).which_captures(thompson::WhichCaptures::None))
        .build(text)
        .map_err(|e| if e.to_string().contains("exceeded limit") { too_large() } else { invalid(None, &e.to_string()) })?;
    let looks = nfa.look_set_any();
    let whole = looks.contains(Look::Start) || looks.contains(Look::End);
    let states = nfa.states().len();
    let crowd = if !matches!(care, Care::None | Care::Groups) {
        let reverse = || {
            let config = thompson::Config::new().nfa_size_limit(Some(NFA_LIMIT)).which_captures(thompson::WhichCaptures::None).reverse(true);
            thompson::Compiler::new().syntax(*syntax).configure(config).build(text).ok()
        };
        let begin = || Prefilter::from_hir_prefix(MatchKind::LeftmostFirst, &syntax::parse_with(text, syntax).ok()?);
        match crowd::look_at(nfa, care == Care::Full, reverse, begin) {
            crowd::Kind::Small => None,
            crowd::Kind::Crowded(crowd) => Some(crowd),
            crowd::Kind::Slow => return Err(error(PATTERN_TOO_LARGE, None, "a match may be at too many places of the pattern at the same time")),
        }
    } else {
        None
    };
    // (the library can keep empty matches out of the characters itself, but
    // only of a text that is UTF-8: for another one it panics. So that is
    // done here, in `each_match`)
    let config = meta::Config::new()
        .utf8_empty(false)
        .which_captures(if care == Care::Groups { thompson::WhichCaptures::All } else { thompson::WhichCaptures::Implicit })
        .nfa_size_limit(Some(NFA_LIMIT))
        .onepass_size_limit(Some(ONEPASS_LIMIT))
        .hybrid_cache_capacity(CACHE_LIMIT);
    let regex = meta::Regex::builder().syntax(*syntax).configure(config).build(text).map_err(|e| {
        if e.size_limit().is_some() {
            too_large()
        } else {
            invalid(None, &e.to_string())
        }
    })?;
    Ok(Pattern { regex, plain: None, crowd, whole, states })
}

impl Pattern {
    /// Does it ask for the start or the end of the whole text? Then a match
    /// depends on what is handed over as the text.
    pub fn is_about_the_whole(&self) -> bool {
        self.whole
    }

    /// The states of the automaton: a search takes at most so many steps
    /// for one byte.
    pub fn states(&self) -> usize {
        self.states
    }

    pub fn is_match(&self, text: &[u8]) -> bool {
        if self.crowd.is_some() || self.plain.is_some() {
            return self.find(text).is_some();
        }
        self.regex.is_match(text)
    }

    /// The first match in `text`.
    pub fn find(&self, text: &[u8]) -> Option<Match> {
        self.find_in(text, 0, text.len())
    }

    /// The first match between `from` and `to`; what is around them counts
    /// for the borders of words and lines.
    pub fn find_in(&self, text: &[u8], from: usize, to: usize) -> Option<Match> {
        if let Some((finder, bytes)) = &self.plain {
            let mut from = from;
            // (what the finder names is a candidate by its description, so
            // it is compared)
            while let Some(found) = finder.find(text, (from..to).into()) {
                if text[found.start..to].starts_with(bytes) {
                    return Some(Match::must(0, found.start..found.start + bytes.len()));
                }
                from = found.start + 1;
            }
            return None;
        }
        match &self.crowd {
            Some(crowd) => crowd.find_in(text, from, to),
            None => self.regex.find(Input::new(text).span(from..to)),
        }
    }

    /// The matches of `text` with their groups, from left to right, none
    /// inside another, and no empty one inside a character. `each` answers
    /// false to end it. (The groups are those of `compile_with_groups`. Not for
    /// what `plain` made: that is only searched
    /// for.)
    pub fn each_match(&self, text: &[u8], mut each: impl FnMut(&Captures) -> bool) {
        let inside = |m: Match| m.is_empty() && text.get(m.start()).is_some_and(|b| b & 0xC0 == 0x80);
        for found in self.regex.captures_iter(text) {
            if found.get_match().is_some_and(inside) {
                continue;
            }
            if !each(&found) {
                return;
            }
        }
    }

    /// Is there room for the places of its groups (`GROUPS_LIMIT`)?
    pub fn fits(&self) -> Result<()> {
        // (each group is two states more, and two places of a word)
        let places = 2 * self.groups();
        if (self.states + places).saturating_mul(places * 2 * size_of::<usize>()) > GROUPS_LIMIT {
            return Err(error(PATTERN_TOO_LARGE, None, "the pattern has too many groups for its size"));
        }
        Ok(())
    }

    /// How many groups there are, the whole match included.
    pub fn groups(&self) -> usize {
        self.regex.captures_len()
    }

    /// The number of the group called `name`.
    pub fn group(&self, name: &str) -> Option<usize> {
        self.regex.group_info().to_index(regex_automata::PatternID::ZERO, name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn typed(text: &str) -> Pattern {
        compile_with_groups(text, Rules { case: true, ..Rules::default() }).unwrap()
    }

    fn wrong(text: &str, rules: Rules) -> (&'static str, String) {
        let e = compile(text, rules).expect_err(text);
        (e.code.as_str(), e.detail.unwrap_or_default())
    }

    /// Empty matches: never inside a character, as the library has it for a
    /// text that is UTF-8, and no panic for one that is not.
    #[test]
    fn a_match_of_nothing_is_in_no_character() {
        const PIECES: [&[u8]; 8] = [b"x", b"y", b"a", b"b", "\u{e4}".as_bytes(), "\u{4e2d}".as_bytes(), b"\x80", b"\xe4"];
        let mut dice = 7u64;
        let mut next = |n: usize| {
            dice ^= dice << 13;
            dice ^= dice >> 7;
            dice ^= dice << 17;
            (dice % n as u64) as usize
        };
        let mut good = 0;
        for text in [r"(.*x.{0,9}y)?", r"(?-u:(.*x.{0,9}y)?)", "x*", "(x|yy)*?", ".*", "(.y)?", r"\b", "(ab|b)?", "a?.??", ""] {
            for lines in [true, false] {
                let rules = Rules { case: true, lines, ..Rules::default() };
                let own = compile(text, rules).unwrap();
                // (this one is right for good text)
                let library = meta::Regex::builder().syntax(syntax_of(rules)).build(text).unwrap();
                for _ in 0..400 {
                    let kinds = if next(2) == 0 { 6 } else { 8 };
                    let line: Vec<u8> = (0..next(12)).flat_map(|_| PIECES[next(kinds)].iter().copied()).collect();
                    let mut found = Vec::new();
                    own.each_match(&line, |c| {
                        found.push(c.get_match().unwrap().range());
                        true
                    });
                    if std::str::from_utf8(&line).is_ok() {
                        good += 1;
                        assert_eq!(found, library.find_iter(&line).map(|m| m.range()).collect::<Vec<_>>(), "{text} {line:?}");
                    }
                    for from in 0..=line.len() {
                        own.find_in(&line, from, line.len());
                    }
                }
            }
        }
        assert!(good > 1000, "{good}");
    }

    #[test]
    fn an_error_says_where_it_is() {
        for word in [false, true] {
            let rules = Rules { word, ..Rules::default() };
            assert_eq!(wrong("a(b", rules), (INVALID_PATTERN, "position 1: unclosed group".into()));
            assert_eq!(wrong("\u{e4}\u{4e2d}[z-a]", rules), (INVALID_PATTERN, "position 3: invalid character class range, the start must be <= the end".into()));
            assert_eq!(wrong("a)b", rules), (INVALID_PATTERN, "position 1: unopened group".into()));
            let (code, words) = wrong("*", rules);
            assert!(code == INVALID_PATTERN && words.starts_with("position 0: "), "{words}");
            // no backreference and no look-around: they are what makes
            // other matchers slow
            assert_eq!(wrong(r"(a)\1", rules).0, INVALID_PATTERN);
            assert!(wrong("x(?=a)", rules).1.starts_with("position 1: "));
            // two lines: the words, and no place
            let (code, words) = wrong("a\nb(", rules);
            assert!(code == INVALID_PATTERN && !words.starts_with("position"), "{words}");
        }
    }

    #[test]
    fn a_pattern_that_is_too_large_is_refused_soon() {
        let began = std::time::Instant::now();
        for text in [r"(\w{1000}){1000}", r"((((x{100}){100}){100}){100}){100}", r"\pL{5000}"] {
            assert_eq!(wrong(text, Rules::default()).0, PATTERN_TOO_LARGE, "{text}");
        }
        assert_eq!(wrong(&"a".repeat(MAX_PATTERN + 1), Rules::default()).0, PATTERN_TOO_LARGE);
        assert!(compile(&"a".repeat(MAX_PATTERN), Rules::default()).is_ok());
        assert_eq!(wrong(&"(".repeat(10_000), Rules::default()).0, INVALID_PATTERN);
        assert!(began.elapsed() < std::time::Duration::from_secs(30), "{:?}", began.elapsed());
    }

    #[test]
    fn whole_words() {
        let words = Rules { word: true, ..Rules::default() };
        let hit = |p: &str, t: &str| compile(p, words).unwrap().find(t.as_bytes()).map(|m| (m.start(), m.end()));
        assert_eq!(hit("cat", "concat cat"), Some((7, 10)));
        assert_eq!(hit("cat", "cats"), None);
        assert_eq!(hit("a|ab", "ab"), Some((0, 2)));
        // a border next to what is no letter
        assert_eq!(hit(r"\+1", "a +1"), Some((2, 4)));
        assert_eq!(hit("\u{e9}t\u{e9}", "l'\u{e9}t\u{e9}."), Some((2, 7)));
        assert_eq!(hit("(?x)cat # a comment", "a cat"), Some((2, 5)));
        assert_eq!(hit("(?x)cat # a )", "cats cat"), Some((5, 8)));
    }

    #[test]
    fn a_text_that_is_taken_as_it_is() {
        let odd = r"a.b*[c](d){2}\ ^$|?+-#&~ x";
        let p = compile(&literal(odd), Rules { case: true, ..Rules::default() }).unwrap();
        assert_eq!(p.find(format!("--{odd}--").as_bytes()).map(|m| (m.start(), m.end())), Some((2, 2 + odd.len())));
        assert!(p.find(b"aXb").is_none());
        let every: Vec<u8> = (0..=255).collect();
        assert_eq!(bytes(&every).unwrap().find(&every).map(|m| m.len()), Some(256));
    }

    #[test]
    fn groups_have_numbers_and_names() {
        let p = typed(r"(?P<year>\d+)-(\d+)");
        assert_eq!((p.groups(), p.group("year"), p.group("none")), (3, Some(1), None));
        let mut seen = Vec::new();
        p.each_match(b"1-2 3-4", |c| {
            seen.push((c.get_group(1).map(|s| s.start), c.get_group(2).map(|s| s.start)));
            true
        });
        assert_eq!(seen, [(Some(0), Some(2)), (Some(4), Some(6))]);
        assert!(!p.is_about_the_whole() && typed(r"a\z").is_about_the_whole() && typed("^a").is_about_the_whole());
        let lines = compile("^a$", Rules { lines: true, ..Rules::default() }).unwrap();
        assert!(!lines.is_about_the_whole());
    }

    /// What a refusal says: the repeat and a number that is taken, and that
    /// number with that repeat is taken indeed.
    #[test]
    fn a_refusal_names_a_number_that_would_do() {
        let lines = |case: bool, word: bool| Rules { case, word, lines: true };
        for (text, rules, shape, at) in [
            (r"\w{100}", lines(false, false), r"\w{N}", 0),
            (r"\p{L}{100}", lines(true, false), r"\p{L}{N}", 0),
            (r"\(.{0,175}\)", lines(false, false), ".{0,N}", 2),
            (".{700}", lines(false, false), ".{N}", 0),
            (".{0,200}", lines(false, true), ".{0,N}", 0),
            ("[^,]{600},", lines(false, true), "[^,]{N}", 0),
            ("\u{e4}\u{4e2d}x{3}(a|[b{9}]).{5,9000}y{1,2}", lines(true, false), ".{5,N}", 16),
            (r"x(\{|[]{7}]|.{2}){4000,}y", lines(true, false), r"(\{|[]{7}]|.{2}){N,}", 1),
            ("(?x) \u{e4} # {8} ( \\\u{e4} [\n .{ 700 } b", lines(true, false), "", 0),
        ] {
            let (code, words) = wrong(text, rules);
            assert_eq!(code, PATTERN_TOO_LARGE);
            if shape.is_empty() {
                // (a comment is read as if it were none: then nothing is said)
                assert!(!words.contains("repeat"), "{words}");
                continue;
            }
            let start = format!("position {at}: the counted repeat {shape} is too large for a search; N may be ");
            let n: usize = words.strip_prefix(&start).and_then(|w| w.strip_suffix(", perhaps some more")).unwrap_or_else(|| panic!("{text}: {words}")).parse().unwrap();
            eprintln!("{text} {rules:?}: {n}");
            let old = repeats(text).into_iter().max_by_key(Repeat::count).unwrap();
            let with = |n: usize| format!("{}{}{}", &text[..old.item], shape.replace('N', &n.to_string()), &text[old.end..]);
            assert!(compile(&with(n), rules).is_ok(), "{text}: {n}");
            assert!(compile(&with(n + n / 3 + 2), rules).is_err(), "{text}: {n}");
        }
        // no repeat is the reason, and one that is no search
        assert_eq!(wrong(&r"\w".repeat(3000), lines(true, false)).0, PATTERN_TOO_LARGE);
        assert!(!wrong(&r"\w".repeat(3000), lines(true, false)).1.contains("repeat"));
        assert_eq!(wrong(r"(\w{1000}){1000}", Rules::default()).1, "the compiled pattern is too large");
        // a text
        let long = "ab".repeat(20_000);
        for (rules, most) in [(lines(false, false), None), (lines(true, true), None), (lines(true, false), Some(MAX_PLAIN))] {
            let long = if most.is_some() { "\u{e4}b".repeat(30_000) } else { long.clone() };
            let e = plain(&long, rules).unwrap_err();
            let words = e.detail.unwrap_or_default();
            let n = words.strip_prefix("the text is too long for this search; ").and_then(|w| w.strip_suffix(" characters may be, perhaps some more"));
            let n: usize = n.unwrap_or_else(|| panic!("{words}")).parse().unwrap();
            eprintln!("a text, {rules:?}: {n}");
            assert_eq!(e.code.as_str(), PATTERN_TOO_LARGE);
            let begin = |n: usize| long.chars().take(n).collect::<String>();
            assert!(plain(&begin(n), rules).is_ok() && plain(&begin(n + n / 3), rules).is_err());
            assert!(most.is_none_or(|most| begin(n).len() <= most && begin(n + 1).len() > most));
        }
    }

    /// A plain text is found as its bytes, also a long one, and one of equal
    /// characters.
    #[test]
    fn a_plain_text_is_no_pattern() {
        let prose: String = (0..4000).map(|i| format!("w{i}. ")).collect::<String>()[..20_000].to_string();
        let case = Rules { case: true, lines: true, ..Rules::default() };
        let either = Rules { case: false, ..case };
        for (text, rules) in [("a".repeat(30_000), case), (prose, case), ("-".repeat(MAX_PLAIN), either), (".*\u{e4}(".into(), case), ("x".into(), case)] {
            let p = plain(&text, rules).unwrap();
            assert!(p.plain.is_some() && p.states() == 1);
            let n = text.len();
            let cut = text.char_indices().last().unwrap().0;
            let data = format!("{}|{text}|{text}", &text[..cut]);
            assert_eq!(p.find(data.as_bytes()).map(|m| m.range()), Some(cut + 1..cut + 1 + n));
            assert_eq!(p.find_in(data.as_bytes(), cut + 2, data.len()).map(|m| m.range()), Some(cut + n + 2..cut + 2 * n + 2));
            assert_eq!(p.find_in(data.as_bytes(), cut + 2, data.len() - 1), None);
            assert!(p.is_match(data.as_bytes()) && !p.is_match(&data.as_bytes()[..cut + 1]));
        }
        // letters without case, and whole words, are what they were
        assert_eq!(plain("Ab", either).unwrap().find(b"--aB").map(|m| m.start()), Some(2));
        assert_eq!(plain("\u{c4}", either).unwrap().find("--\u{e4}".as_bytes()).map(|m| m.start()), Some(2));
        assert_eq!(plain("ab", Rules { word: true, ..case }).unwrap().find(b"abc ab").map(|m| m.start()), Some(4));
        assert_eq!(plain("--", Rules { word: true, ..case }).unwrap().find(b"a--b").map(|m| m.start()), compile("--", Rules { word: true, ..case }).unwrap().find(b"a--b").map(|m| m.start()));
        assert_eq!(plain("Ab", case).unwrap().find(b"ab AB Ab").map(|m| m.start()), Some(6));
        // a sign that is no letter by its kind and has two cases
        for (one, other) in [("\u{24b6}", "\u{24d0}"), ("\u{2160}", "\u{2170}")] {
            assert!(plain(one, either).unwrap().find(other.as_bytes()).is_some(), "{one}");
        }
    }

    /// Made-up patterns, by their pieces: none of them panics, and one that
    /// compiles can be used.
    #[test]
    fn no_pattern_panics() {
        const PIECES: &[&str] = &[
            "a", "(", ")", "[", "]", "{", "}", "*", "+", "?", "|", "^", "$", ".", "\\", "\\b", "\\B", "\\w", "\\W", "\\d", "\\s", "\\pL", "\\x", "\\x{", "\\u", "\\z",
            "\\A", "-", ",", "1", "9999", "{2,3}", "{0}", "(?i)", "(?x)", "(?-u)", "(?s)", "(?P<n>", "(?:", "[^", "[a-", "&&", "[[:alpha:]]", "#", " ", "\n", "\u{e4}", "\u{1f600}", "\0", "\\1", "\\k",
            "\\xFF", "(?R)", "\\b{start-half}", "\\b{", "--", "~~",
        ];
        let mut seed = 0x9E37_79B9_7F4A_7C15u64;
        let mut next = |n: usize| {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            (seed % n as u64) as usize
        };
        let text: Vec<u8> = (0..=255u8).chain("a1 \u{e4}\u{1f600}\r\nab".bytes()).collect();
        let (began, mut compiled, mut refused) = (std::time::Instant::now(), 0, 0);
        while began.elapsed() < std::time::Duration::from_secs(3) {
            let made: String = (0..1 + next(12)).map(|_| PIECES[next(PIECES.len())]).collect();
            let rules = Rules { case: next(2) == 0, word: next(2) == 0, lines: next(2) == 0 };
            match compile(&made, rules) {
                Ok(p) => {
                    compiled += 1;
                    let _ = (p.is_match(&text), p.find(&text), p.find_in(&text, 3, text.len() - 2));
                    p.each_match(&text, |_| true);
                }
                Err(e) => {
                    refused += 1;
                    assert!(matches!(e.code.as_str(), INVALID_PATTERN | PATTERN_TOO_LARGE), "{made:?}: {e}");
                    let detail = e.detail.expect("words");
                    repeats(&made);
                    if let Some(rest) = detail.strip_prefix("position ") {
                        let at: usize = rest.split(':').next().and_then(|n| n.parse().ok()).expect("a number");
                        assert!(at <= made.chars().count(), "{made:?}: {detail}");
                    }
                }
            }
        }
        assert!(compiled > 100 && refused > 100, "{compiled} {refused}");
    }
}

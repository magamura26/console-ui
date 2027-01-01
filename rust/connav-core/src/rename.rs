//! Multi-rename: the new names of a list of entries, from a pattern.
//!
//! `plan` is a pure function: names and rules go in, new names and what is
//! wrong with them come out, and no file system is asked. The screen calls
//! it for the preview at every key; the job of kind `rename`
//! (`ops/rename.rs`) gets the names it computed and checks everything again
//! against the folder.
//!
//! The pattern language is that of conmux (`client_rename.py`):
//!
//! ```text
//! name      [N] the old name without its extension, [N2-5] its characters
//!           2 to 5 (from 1; [N3-] from 3 on, [N-3] up to 3, [N2] only the
//!           second), [E] the old extension without its dot (with the same
//!           ranges), [C] the counter, [P] the name of the folder, [[] and
//!           []] a bracket; any other text stays as it is. Default: [N]
//! ext       the same for the extension; an empty result leaves the dot
//!           out. Default: [E]
//! search, replace
//!           over the whole new name; with `regex` the pattern is one of
//!           `pattern.rs`, and the replacement has \1, \g<1>, \g<name> and
//!           \\ for the groups and a backslash
//! case, ext_case
//!           keep, lower, upper, title, first: of the part before the last
//!           dot and of the one after it
//! start, step, width
//!           of the counter; it goes on with every name
//! ```
//!
//! What differs from there. The regular expressions are those of the Rust
//! engine: linear in time, without backreferences and look-around in the
//! pattern. An empty match right after another match is not replaced (in
//! Python 3.7 and later it is). In a replacement a backslash before a
//! letter that means nothing is an error, as in Python, and so are \n, \t
//! and their kind, which Python would turn into control characters. The
//! default `ignore case` is off, as there. A name is checked for the place
//! it is in: `Place` says whether names that differ by case are one name
//! there and which system's rules a name must keep.
//!
//! What a pattern costs. For most patterns that is some nanoseconds for a
//! byte; there are some that take a hundred thousand times as long, and which
//! ones depends on the matcher that the library takes for the name at hand. So
//! it is not guessed: a plan with a pattern has a time (`Limits::budget`), and
//! the clock is looked at before each name and after each match in one. When
//! the time is over the plan ends with `pattern-too-large`. `Limits::stop` is
//! looked at in the same places, also without a pattern. What cannot be
//! interrupted is one match; a name of more than `MAX_SEARCHED` bytes is not
//! searched, and `pattern.rs` bounds the size of a pattern, so that this takes
//! less than a second.
//!
//! Collisions. Two new names are equal: `dup`, for both. A new name is one
//! that an entry of the folder has which is not in the list: `exists`. An
//! entry that is in the list gives its name away, so a chain (a to b, b to
//! c) and an exchange (a and b) are no collision; when it keeps its name
//! (`same`), the two are `dup`.

use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

use crate::error::{Code, Error, Result};
use crate::events::Value;
use crate::location::Flavor;
use crate::pattern::{self, Pattern, Rules as PatternRules};
use crate::provider::{check_entry_name, Control};
use crate::text::Text;

/// The code of an error that says: the replacement is none (a group that is
/// not there, a backslash that means nothing).
pub const INVALID_REPLACEMENT: &str = "invalid-replacement";
/// The reason of a new name that is too long.
pub const TOO_LONG: &str = "name-too-long";
/// The reason of a new name that is no text: the pattern took a character
/// apart, and what is left of it is none.
pub const NOT_TEXT: &str = "not-text";
/// Bytes of one mask or replacement.
const MAX_MASK: usize = 4096;
/// Bytes a new name may have while it is made; one that is longer is no
/// name anywhere.
const MAX_MADE: usize = 64 * 1024;
/// Bytes of a name that a pattern is still tried with: a name on Windows has
/// 765 of them at the most, one on Unix 255.
const MAX_SEARCHED: usize = 1024;
/// The bounds of the counter.
const MAX_COUNT: i64 = 1_000_000_000_000;
const MAX_STEP: i64 = 1_000_000_000;
const MAX_WIDTH: usize = 32;

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Case {
    #[default]
    Keep,
    Lower,
    Upper,
    /// Every word with a capital, the rest small; words end at spaces.
    Title,
    /// The first letter a capital, the rest small.
    First,
}

/// What the new names are made of (see the module text).
#[derive(Clone, Debug)]
pub struct Rules {
    pub name: Text,
    pub ext: Text,
    pub search: Text,
    pub replace: Text,
    pub regex: bool,
    pub ignore_case: bool,
    pub case: Case,
    pub ext_case: Case,
    pub start: i64,
    pub step: i64,
    pub width: usize,
}

impl Default for Rules {
    fn default() -> Rules {
        Rules {
            name: Text::from("[N]"),
            ext: Text::from("[E]"),
            search: Text::new(),
            replace: Text::new(),
            regex: false,
            ignore_case: false,
            case: Case::Keep,
            ext_case: Case::Keep,
            start: 1,
            step: 1,
            width: 1,
        }
    }
}

impl Rules {
    /// Reads the rules from pairs of a key and a value; a key that is not
    /// known, or a value that is none for it, is `invalid-argument`.
    pub fn parse(pairs: &[(String, Value)]) -> Result<Rules> {
        let mut r = Rules::default();
        for (key, value) in pairs {
            let bad = || Error::new(Code::InvalidArgument).with_detail(format!("the rule {key}"));
            let text = || match value {
                Value::Text(t) if t.len() <= MAX_MASK || key == "search" => Ok(t.clone()),
                _ => Err(bad()),
            };
            let flag = || match value {
                Value::Bool(b) => Ok(*b),
                _ => Err(bad()),
            };
            let int = |low: i64, high: i64| match value {
                Value::Int(i) => i64::try_from(*i).ok().filter(|i| (low..=high).contains(i)).ok_or_else(bad),
                _ => Err(bad()),
            };
            let case = || match value {
                Value::Text(t) => match t.to_str() {
                    Some("keep") => Ok(Case::Keep),
                    Some("lower") => Ok(Case::Lower),
                    Some("upper") => Ok(Case::Upper),
                    Some("title") => Ok(Case::Title),
                    Some("first") => Ok(Case::First),
                    _ => Err(bad()),
                },
                _ => Err(bad()),
            };
            match key.as_str() {
                "name" => r.name = text()?,
                "ext" => r.ext = text()?,
                "search" => r.search = text()?,
                "replace" => r.replace = text()?,
                "regex" => r.regex = flag()?,
                "ignore_case" => r.ignore_case = flag()?,
                "case" => r.case = case()?,
                "ext_case" => r.ext_case = case()?,
                "start" => r.start = int(-MAX_COUNT, MAX_COUNT)?,
                "step" => r.step = int(-MAX_STEP, MAX_STEP)?,
                "width" => r.width = int(1, MAX_WIDTH as i64)? as usize,
                _ => return Err(bad()),
            }
        }
        Ok(r)
    }
}

/// When a plan ends before it is whole (module text, "What a pattern costs").
#[derive(Clone, Debug)]
pub struct Limits {
    /// How long a plan with a pattern may take.
    pub budget: Duration,
    /// Ends the plan with `cancelled`.
    pub stop: Control,
}

impl Limits {
    /// Ten seconds: every pattern people write does some hundred thousand names
    /// in less than one.
    pub const BUDGET: Duration = Duration::from_secs(10);
}

impl Default for Limits {
    fn default() -> Limits {
        Limits { budget: Limits::BUDGET, stop: Control::new() }
    }
}

/// The folder the names are in, as far as it matters here.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Place {
    /// Names that differ only by case are one name (`Caps::CASE_BLIND`).
    pub case_blind: bool,
    /// Whose rules a name keeps.
    pub flavor: Flavor,
}

impl Default for Place {
    fn default() -> Place {
        Place { case_blind: cfg!(windows), flavor: Flavor::NATIVE }
    }
}

impl Place {
    /// What two names of one entry have in common.
    pub fn key(&self, name: &Text) -> Text {
        if self.case_blind {
            // small letters of the capitals: characters with one capital
            // (`ſ` and `s`) are one here, which is the safe side
            Text::from_code_points(upper(name).lower().chars())
        } else {
            name.clone()
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Status {
    /// The name stays.
    Same,
    Ok,
    /// Another new name is the same.
    Dup,
    /// An entry that is not renamed has the name.
    Exists,
    /// It is no name here; `Planned::why` says why.
    Invalid,
}

impl Status {
    pub fn as_str(self) -> &'static str {
        match self {
            Status::Same => "same",
            Status::Ok => "ok",
            Status::Dup => "dup",
            Status::Exists => "exists",
            Status::Invalid => "invalid",
        }
    }
}

/// One row of the preview.
#[derive(Clone, Debug, PartialEq)]
pub struct Planned {
    pub old: Text,
    pub new: Text,
    pub status: Status,
    /// `invalid-name`, `name-too-long` or `not-text`, for `Status::Invalid`.
    pub why: Option<&'static str>,
}

/// The capital letters of `name`.
fn upper(name: &Text) -> Text {
    let mut out = Text::new();
    for c in name.chars() {
        match char::from_u32(c) {
            Some(c) => c.to_uppercase().for_each(|c| out.push_code_point(c as u32)),
            None => out.push_code_point(c),
        }
    }
    out
}

/// The name and the extension: what follows the last dot, unless the name
/// begins with that dot (`.bashrc` has none).
fn split(name: &Text) -> (Text, Option<Text>) {
    let b = name.as_bytes();
    let part = |b: &[u8]| Text::from_generalized(b).unwrap_or_default();
    match b.iter().rposition(|c| *c == b'.') {
        Some(at) if at > 0 => (part(&b[..at]), Some(part(&b[at + 1..]))),
        _ => (name.clone(), None),
    }
}

/// A piece of a mask.
#[derive(Clone, Debug, PartialEq)]
enum Piece {
    Text(Vec<u32>),
    /// Characters `from` to `to` of the old name (or its extension), from 1.
    Old { ext: bool, from: usize, to: usize },
    Counter,
    Folder,
}

/// A mask, taken apart. Any text is a mask: what is no token stays as it is.
fn pieces(mask: &Text) -> Vec<Piece> {
    let m: Vec<u32> = mask.chars().collect();
    let mut out: Vec<Piece> = Vec::new();
    let mut text: Vec<u32> = Vec::new();
    let mut at = 0;
    while at < m.len() {
        match token(&m[at..]) {
            Some((n, piece)) => {
                at += n;
                match piece {
                    Piece::Text(c) => text.extend(c),
                    piece => {
                        if !text.is_empty() {
                            out.push(Piece::Text(std::mem::take(&mut text)));
                        }
                        out.push(piece);
                    }
                }
            }
            None => {
                text.push(m[at]);
                at += 1;
            }
        }
    }
    if !text.is_empty() {
        out.push(Piece::Text(text));
    }
    out
}

/// The token `m` begins with, and its length.
fn token(m: &[u32]) -> Option<(usize, Piece)> {
    let is = |at: usize, c: char| m.get(at) == Some(&(c as u32));
    if !is(0, '[') {
        return None;
    }
    let single = match m.get(1).and_then(|c| char::from_u32(*c))? {
        '[' => Some(Piece::Text(vec!['[' as u32])),
        ']' => Some(Piece::Text(vec![']' as u32])),
        'C' => Some(Piece::Counter),
        'P' => Some(Piece::Folder),
        'N' | 'E' => None,
        _ => return None,
    };
    if let Some(piece) = single {
        return is(2, ']').then_some((3, piece));
    }
    let mut at = 2;
    let mut number = || {
        let from = at;
        let mut n = 0usize;
        while let Some(d) = m.get(at).and_then(|c| char::from_u32(*c)).and_then(|c| c.to_digit(10)) {
            n = n.saturating_mul(10).saturating_add(d as usize);
            at += 1;
        }
        let some = (at > from).then_some(n);
        let dash = is(at, '-');
        (some, dash, at)
    };
    let (from, dash, end) = number();
    let (from, to, end) = if dash {
        at = end + 1;
        let mut number = || {
            let from = at;
            let mut n = 0usize;
            while let Some(d) = m.get(at).and_then(|c| char::from_u32(*c)).and_then(|c| c.to_digit(10)) {
                n = n.saturating_mul(10).saturating_add(d as usize);
                at += 1;
            }
            ((at > from).then_some(n), at)
        };
        let (to, end) = number();
        (from.unwrap_or(1).max(1), to.unwrap_or(usize::MAX), end)
    } else {
        match from {
            None => (1, usize::MAX, end),
            // [N0] is no character
            Some(0) => (1, 0, end),
            Some(n) => (n, n, end),
        }
    };
    is(end, ']').then_some((end + 1, Piece::Old { ext: is(1, 'E'), from, to }))
}

/// A replacement for a regular expression, taken apart.
#[derive(Clone, Debug, PartialEq)]
enum Part {
    Text(Vec<u8>),
    Group(usize),
}

fn bad_replacement(at: usize, words: &str) -> Error {
    Error::new(Code::Other(INVALID_REPLACEMENT)).with_detail(format!("position {at}: {words}"))
}

fn replacement(text: &Text, pattern: &Pattern) -> Result<Vec<Part>> {
    let r: Vec<u32> = text.chars().collect();
    let mut out = Vec::new();
    let mut plain = Text::new();
    let mut at = 0;
    let known = |n: usize, at: usize| if n < pattern.groups() { Ok(n) } else { Err(bad_replacement(at, "no such group")) };
    while at < r.len() {
        if r[at] != '\\' as u32 {
            plain.push_code_point(r[at]);
            at += 1;
            continue;
        }
        let digit = |i: usize| r.get(i).and_then(|c| char::from_u32(*c)).and_then(|c| c.to_digit(10)).map(|d| d as usize);
        let group = match r.get(at + 1).and_then(|c| char::from_u32(*c)) {
            Some('\\') => {
                plain.push_str("\\");
                at += 2;
                continue;
            }
            Some('1'..='9') => {
                let first = digit(at + 1).unwrap_or(0);
                let (n, end) = match digit(at + 2) {
                    Some(second) => (first * 10 + second, at + 3),
                    None => (first, at + 2),
                };
                let n = known(n, at)?;
                at = end;
                n
            }
            Some('g') if r.get(at + 2) == Some(&('<' as u32)) => {
                let Some(close) = r[at + 3..].iter().position(|c| *c == '>' as u32) else {
                    return Err(bad_replacement(at, "no > after \\g<"));
                };
                let name = Text::from_code_points(r[at + 3..at + 3 + close].iter().copied()).to_string_lossy();
                let n = if !name.is_empty() && name.bytes().all(|b| b.is_ascii_digit()) {
                    known(name.parse().unwrap_or(usize::MAX), at)?
                } else {
                    pattern.group(&name).ok_or_else(|| bad_replacement(at, "no such group"))?
                };
                at += close + 4;
                n
            }
            Some(c) if c.is_ascii_alphanumeric() => return Err(bad_replacement(at, "a backslash that means nothing")),
            Some(_) => {
                // as in Python: the backslash stays
                plain.push_str("\\");
                at += 1;
                continue;
            }
            None => return Err(bad_replacement(at, "a backslash at the end")),
        };
        if !plain.is_empty() {
            out.push(Part::Text(std::mem::take(&mut plain).as_bytes().to_vec()));
        }
        out.push(Part::Group(group));
    }
    if !plain.is_empty() {
        out.push(Part::Text(plain.as_bytes().to_vec()));
    }
    Ok(out)
}

/// `name` with every match replaced, or why there is no such name
/// (`TOO_LONG`, `NOT_TEXT`). `go` is asked after each match; when it says no
/// the answer means nothing.
fn replaced(name: &Text, pattern: &Pattern, with: &[Part], go: &mut dyn FnMut() -> bool) -> std::result::Result<Text, &'static str> {
    let b = name.as_bytes();
    if b.len() > MAX_SEARCHED {
        return Err(TOO_LONG);
    }
    let mut out: Vec<u8> = Vec::with_capacity(b.len());
    let mut done = 0;
    let mut fits = true;
    pattern.each_match(b, |c| {
        let Some(m) = c.get_match() else { return true };
        out.extend_from_slice(&b[done..m.start()]);
        done = m.end();
        for part in with {
            match part {
                Part::Text(t) => out.extend_from_slice(t),
                Part::Group(n) => {
                    if let Some(span) = c.get_group(*n) {
                        out.extend_from_slice(&b[span.range()]);
                    }
                }
            }
            fits = out.len() <= MAX_MADE;
            if !fits {
                break;
            }
        }
        fits && go()
    });
    if !fits {
        return Err(TOO_LONG);
    }
    out.extend_from_slice(&b[done..]);
    // (a pair of halves that came together is one character)
    Text::from_generalized(&out).map(|t| Text::from_code_points(t.chars())).ok_or(NOT_TEXT)
}

fn cased(text: &Text, how: Case) -> Text {
    let first = |t: &Text| {
        let mut chars = t.chars();
        let head = Text::from_code_points(chars.next());
        let mut out = upper(&head);
        out.push(&Text::from_code_points(chars).lower());
        out
    };
    match how {
        Case::Keep => text.clone(),
        Case::Lower => text.lower(),
        Case::Upper => upper(text),
        Case::First => first(text),
        Case::Title => {
            let all: Vec<u32> = text.chars().collect();
            let mut out = Text::new();
            for (i, word) in all.split(|c| *c == ' ' as u32).enumerate() {
                if i > 0 {
                    out.push_str(" ");
                }
                out.push(&first(&Text::from_code_points(word.iter().copied())));
            }
            out
        }
    }
}

/// Is the name longer than a file system takes: 255 bytes on Unix, 255
/// UTF-16 units on Windows?
fn too_long(name: &Text, flavor: Flavor) -> bool {
    match flavor {
        Flavor::Unix => name.len() > 255 && name.to_bytes().is_none_or(|b| b.len() > 255),
        Flavor::Windows => name.len() > 255 && name.to_wide().len() > 255,
    }
}

/// The new names of `names`, the entries to rename, in their order.
/// `folder`: the name of the folder they are in, for `[P]`. `existing`: the
/// names in that folder (those of `names` may be among them). An error is
/// one of the rules as a whole: `invalid-pattern`, `pattern-too-large`,
/// `invalid-replacement`, with the place in its `detail`; or `limits` ended it.
pub fn plan(names: &[Text], folder: &Text, existing: &[Text], place: Place, rules: &Rules, limits: &Limits) -> Result<Vec<Planned>> {
    let search = if rules.search.is_empty() {
        None
    } else {
        let Some(text) = rules.search.to_str() else {
            return Err(pattern::invalid(None, "half a character"));
        };
        let how = PatternRules { case: !rules.ignore_case, ..PatternRules::default() };
        let (p, with) = if rules.regex {
            let p = pattern::compile_with_groups(text, how)?;
            let with = replacement(&rules.replace, &p)?;
            if with.iter().any(|part| matches!(part, Part::Group(n) if *n > 0)) {
                p.fits()?;
                (p, with)
            } else {
                // (without the work for groups nobody asks for)
                (pattern::compile(text, how)?, with)
            }
        } else {
            (pattern::compile(&pattern::literal(text), how)?, vec![Part::Text(rules.replace.as_bytes().to_vec())])
        };
        Some((p, with))
    };
    let (name_mask, ext_mask) = (pieces(&rules.name), pieces(&rules.ext));
    let mut count = rules.start;
    let began = Instant::now();
    let mut ended = None;
    let mut go = || {
        if ended.is_none() {
            ended = limits.stop.check().err();
        }
        if ended.is_none() && search.is_some() && began.elapsed() >= limits.budget {
            ended = Some(Error::new(Code::Other(pattern::PATTERN_TOO_LARGE)).with_detail("the pattern takes too long for these names"));
        }
        ended.is_none()
    };
    let mut out = Vec::with_capacity(names.len());
    for old in names {
        if !go() {
            break;
        }
        let (base, ext) = split(old);
        let ext = ext.unwrap_or_default();
        let counter = format!("{count:0width$}", width = rules.width);
        count = count.saturating_add(rules.step);
        let made = (|| {
            let parts: [Vec<u32>; 2] = [base.chars().collect(), ext.chars().collect()];
            let expand = |mask: &[Piece]| -> std::result::Result<Text, &'static str> {
                let mut out = Text::new();
                for piece in mask {
                    match piece {
                        Piece::Text(t) => t.iter().for_each(|c| out.push_code_point(*c)),
                        Piece::Old { ext, from, to } => {
                            let old = &parts[*ext as usize];
                            let to = (*to).min(old.len());
                            old.get(from - 1..to).unwrap_or_default().iter().for_each(|c| out.push_code_point(*c));
                        }
                        Piece::Counter => out.push_str(&counter),
                        Piece::Folder => out.push(folder),
                    }
                    if out.len() > MAX_MADE {
                        return Err(TOO_LONG);
                    }
                }
                Ok(out)
            };
            let mut new = expand(&name_mask)?;
            let ext = expand(&ext_mask)?;
            if !ext.is_empty() {
                new.push_str(".");
                new.push(&ext);
            }
            if let Some((p, with)) = &search {
                new = replaced(&new, p, with, &mut go)?;
            }
            if (rules.case, rules.ext_case) != (Case::Keep, Case::Keep) {
                let (base, ext) = split(&new);
                new = cased(&base, rules.case);
                if let Some(ext) = ext {
                    new.push_str(".");
                    new.push(&cased(&ext, rules.ext_case));
                }
            }
            Ok(new)
        })();
        let (new, why) = match made {
            Err(why) => (old.clone(), Some(why)),
            Ok(new) if new == *old => (new, None),
            Ok(new) if check_entry_name(&new, place.flavor).is_err() => (new, Some(Code::InvalidName.as_str())),
            Ok(new) if too_long(&new, place.flavor) => (new, Some(TOO_LONG)),
            Ok(new) => (new, None),
        };
        let status = match why {
            Some(_) => Status::Invalid,
            None if new == *old => Status::Same,
            None => Status::Ok,
        };
        out.push(Planned { old: old.clone(), new, status, why });
    }
    // (the last name may be one that was given up)
    go();
    if let Some(e) = ended {
        return Err(e);
    }
    collide(&mut out, existing, place);
    Ok(out)
}

/// Finds the new names that cannot be had (see the module text).
fn collide(rows: &mut [Planned], existing: &[Text], place: Place) {
    let keys: Vec<Text> = rows.iter().map(|r| place.key(&r.new)).collect();
    let mut wanted: HashMap<&Text, usize> = HashMap::new();
    for (row, key) in rows.iter().zip(&keys) {
        if row.status != Status::Invalid {
            *wanted.entry(key).or_default() += 1;
        }
    }
    let leaving: HashSet<Text> = rows.iter().map(|r| place.key(&r.old)).collect();
    let staying: HashSet<Text> = existing.iter().map(|n| place.key(n)).filter(|k| !leaving.contains(k)).collect();
    for (row, key) in rows.iter_mut().zip(&keys) {
        if row.status != Status::Ok {
            continue;
        }
        if wanted.get(key).is_some_and(|n| *n > 1) {
            row.status = Status::Dup;
        } else if staying.contains(key) {
            row.status = Status::Exists;
        }
    }
}

#[cfg(test)]
mod tests;

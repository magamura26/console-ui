//! What is searched for in a file, and the search over its bytes, which
//! come block by block.
//!
//! Lines. A text or a regular expression is looked for in each line by
//! itself: a match never spans two lines, `^` and `$` (and `\A`, `\z`) are
//! the start and the end of the line, and the line's `\n` or `\r\n` is no
//! part of it. A `\r` that is not before a `\n` ends no line, for the
//! numbers of the lines as for a pattern: it is a character of its line. Hex
//! bytes are looked for in the bytes as they are; there a line has no
//! meaning.
//!
//! Decoding. A file that is not UTF-8 is turned into UTF-8 as its blocks
//! come (`Decoder`), so there is one matcher and one meaning of "letter"
//! for every encoding. UTF-8 is searched as it is: bytes that are no UTF-8
//! match nothing but a pattern that asks for them (`(?-u:\xFF)`).
//!
//! Blocks and memory. `Scanner` keeps the part of the text it has not dealt
//! with (`win`): the beginning of a line whose end has not come yet. Whole
//! lines are searched in groups of up to `group` bytes: one search tells
//! whether the group has a match at all, and only a group that has one is
//! gone through line by line. So a text without a match is passed at the
//! speed of the matcher, and the work is at most two passes over the text,
//! whatever the pattern: a search is never started over the rest of the
//! file once for each match. (A pattern with `\A` or `\z` is searched line
//! by line from the start.)
//!
//! A line that is longer than `group` (a file without lines, a disk image)
//! is searched in pieces that overlap by `reach`. A match of up to `reach`
//! bytes is found wherever it lies; a longer one may be missed when it
//! crosses the end of a piece. `reach` is 64 KiB, and less for a pattern
//! that compiles to a very large automaton, so that one search, which cannot
//! be stopped, takes a fraction of a second (`WORK`).
//!
//! At most `4 * reach`, one block and its decoded form are in memory.

use regex_automata::Match;

use super::codepages;
use crate::error::Result;
use crate::pattern::Pattern;
use crate::text::Text;

/// See the module text.
const REACH: usize = 64 * 1024;
const MIN_REACH: usize = 4 * 1024;
/// States times bytes of one search, about: what bounds its time.
const WORK: usize = 200_000_000;
/// Bytes of the line a hit shows, and how many of them stand before the
/// match when the line is longer.
pub const LINE_KEEP: usize = 512;
const BEFORE: usize = 128;
/// Bytes kept before the place the search goes on at: what `^` and `\b`
/// look back to. The longest character has four.
const BEHIND: usize = 4;
/// Bytes at the start of a file that decide whether it is binary.
pub const BINARY_LOOK: usize = 8000;

/// The encoding a file is read in.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Encoding {
    /// UTF-16 when the file starts with its mark (`FF FE`, `FE FF`), else
    /// UTF-8.
    Auto,
    Utf8,
    Latin1,
    Cp1250,
    Cp437,
    Utf16Le,
    Utf16Be,
}

impl Encoding {
    pub const ALL: [Encoding; 7] =
        [Encoding::Auto, Encoding::Utf8, Encoding::Latin1, Encoding::Cp1250, Encoding::Cp437, Encoding::Utf16Le, Encoding::Utf16Be];

    /// The names are those of the viewer.
    pub fn as_str(self) -> &'static str {
        match self {
            Encoding::Auto => "auto",
            Encoding::Utf8 => "utf-8",
            Encoding::Latin1 => "latin-1",
            Encoding::Cp1250 => "cp1250",
            Encoding::Cp437 => "cp437",
            Encoding::Utf16Le => "utf-16-le",
            Encoding::Utf16Be => "utf-16-be",
        }
    }

    pub fn parse(name: &str) -> Option<Encoding> {
        Encoding::ALL.into_iter().find(|e| e.as_str() == name)
    }

    /// The encoding of a file that starts with `head`, and the bytes of its
    /// mark, which are no text.
    fn of(self, head: &[u8]) -> (Encoding, usize) {
        let (le, be) = (head.starts_with(&[0xFF, 0xFE]), head.starts_with(&[0xFE, 0xFF]));
        match self {
            Encoding::Auto if le => (Encoding::Utf16Le, 2),
            Encoding::Auto if be => (Encoding::Utf16Be, 2),
            Encoding::Auto | Encoding::Utf8 => (Encoding::Utf8, if head.starts_with(&[0xEF, 0xBB, 0xBF]) { 3 } else { 0 }),
            Encoding::Utf16Le => (self, if le { 2 } else { 0 }),
            Encoding::Utf16Be => (self, if be { 2 } else { 0 }),
            other => (other, 0),
        }
    }
}

/// Turns blocks of a file into UTF-8.
enum Decoder {
    /// The bytes as they are.
    Raw,
    Table(&'static [u16; 128]),
    /// `half`: a byte whose other half is in the next block. `high`: the
    /// first half of a pair.
    Wide { big: bool, half: Option<u8>, high: Option<u16> },
}

fn push_char(out: &mut Vec<u8>, c: u32) {
    let mut buf = [0u8; 4];
    out.extend_from_slice(char::from_u32(c).unwrap_or('\u{FFFD}').encode_utf8(&mut buf).as_bytes());
}

impl Decoder {
    fn new(encoding: Encoding) -> Decoder {
        match encoding {
            Encoding::Auto | Encoding::Utf8 => Decoder::Raw,
            Encoding::Latin1 => Decoder::Table(&codepages::LATIN1),
            Encoding::Cp1250 => Decoder::Table(&codepages::CP1250),
            Encoding::Cp437 => Decoder::Table(&codepages::CP437),
            Encoding::Utf16Le => Decoder::Wide { big: false, half: None, high: None },
            Encoding::Utf16Be => Decoder::Wide { big: true, half: None, high: None },
        }
    }

    /// Adds `block` to `out`. `last`: nothing comes after it.
    fn add(&mut self, block: &[u8], last: bool, out: &mut Vec<u8>) {
        match self {
            Decoder::Raw => out.extend_from_slice(block),
            Decoder::Table(table) => {
                let mut rest = block;
                while !rest.is_empty() {
                    let plain = rest.iter().position(|b| *b >= 0x80).unwrap_or(rest.len());
                    out.extend_from_slice(&rest[..plain]);
                    rest = &rest[plain..];
                    while let Some((&b, more)) = rest.split_first().filter(|(b, _)| **b >= 0x80) {
                        push_char(out, table[(b - 0x80) as usize] as u32);
                        rest = more;
                    }
                }
            }
            Decoder::Wide { big, half, high } => {
                let big = *big;
                let mut unit = |a: u8, b: u8| {
                    let u = if big { u16::from_be_bytes([a, b]) } else { u16::from_le_bytes([a, b]) };
                    if let Some(first) = high.take() {
                        if (0xDC00..0xE000).contains(&u) {
                            push_char(out, 0x10000 + ((first as u32 - 0xD800) << 10) + (u as u32 - 0xDC00));
                            return;
                        }
                        // half a pair alone: no character
                        push_char(out, 0xFFFD);
                    }
                    if (0xD800..0xDC00).contains(&u) {
                        *high = Some(u);
                    } else {
                        // (a second half without a first is none either)
                        push_char(out, u as u32);
                    }
                };
                let mut block = block;
                if let (Some(a), Some((&b, more))) = (*half, block.split_first()) {
                    unit(a, b);
                    *half = None;
                    block = more;
                }
                let pairs = block.chunks_exact(2);
                if let [a] = pairs.remainder() {
                    *half = Some(*a);
                }
                for pair in pairs {
                    unit(pair[0], pair[1]);
                }
                if last {
                    for _ in 0..high.take().is_some() as usize + half.take().is_some() as usize {
                        push_char(out, 0xFFFD);
                    }
                }
            }
        }
    }

    /// The bytes of the file that `text`, a part of what `add` made, stands
    /// for.
    fn raw_len(&self, text: &[u8]) -> u64 {
        let chars = || text.iter().filter(|b| **b & 0xC0 != 0x80).count() as u64;
        match self {
            Decoder::Raw => text.len() as u64,
            Decoder::Table(_) => chars(),
            // two bytes a character, four for one of a pair
            Decoder::Wide { .. } => 2 * (chars() + text.iter().filter(|b| **b >= 0xF0).count() as u64),
        }
    }
}

/// What is looked for.
pub enum Needle {
    /// In each line.
    Text(Pattern),
    /// These many bytes, anywhere.
    Bytes(Pattern, usize),
}

/// One place that matches.
#[derive(Clone, Debug, PartialEq)]
pub struct Hit {
    /// The line, counted from 1; None for hex bytes.
    pub line: Option<u64>,
    /// Where the match begins, in bytes from the start of the file.
    pub offset: u64,
    /// The line without its end, or `LINE_KEEP` bytes of a longer one, with
    /// the match in it; empty for hex bytes.
    pub text: Text,
    /// Where the match is in `text`: its first character and how many.
    pub at: usize,
    pub len: usize,
}

/// Is a file that starts with `head` one of bytes and not of text? It is
/// when a NUL is among them, as in `grep` and `git`. A file in UTF-16 is
/// full of them and is text.
pub fn is_binary(head: &[u8], encoding: Encoding) -> bool {
    !matches!(encoding.of(head).0, Encoding::Utf16Le | Encoding::Utf16Be) && head[..head.len().min(BINARY_LOOK)].contains(&0)
}

/// The search over one file after the other. See the module text.
pub struct Scanner<'n> {
    needle: &'n Needle,
    encoding: Encoding,
    /// Every line with a match (every place, for hex bytes), or the first.
    every: bool,
    reach: usize,
    group: usize,
    decoder: Decoder,
    /// Room for lines without the `\r` before their ends.
    flat: Vec<u8>,
    begun: bool,
    /// The first bytes, until there are enough to see a mark.
    head: Vec<u8>,
    /// Decoded text; what is before `at` is dealt with.
    win: Vec<u8>,
    at: usize,
    /// `at` is the start of a line.
    fresh: bool,
    /// The line at `at` is dealt with up to its end.
    pass: bool,
    /// The offset in the file and the lines before `win[known]`.
    known: usize,
    offset: u64,
    lines: u64,
}

/// What became of the text so far.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Next {
    /// Give the next block.
    More,
    /// Nothing more is wanted of this file.
    Enough,
}

impl<'n> Scanner<'n> {
    pub fn new(needle: &'n Needle, encoding: Encoding, every: bool) -> Scanner<'n> {
        let (Needle::Text(p) | Needle::Bytes(p, _)) = needle;
        let mut reach = (WORK / 4 / p.states().max(1)).clamp(MIN_REACH, REACH);
        if let Needle::Bytes(_, n) = needle {
            reach = reach.max(*n);
        }
        Scanner {
            needle,
            encoding,
            every,
            reach,
            group: 4 * reach,
            decoder: Decoder::Raw,
            flat: Vec::new(),
            begun: false,
            head: Vec::new(),
            win: Vec::new(),
            at: 0,
            fresh: true,
            pass: false,
            known: 0,
            offset: 0,
            lines: 0,
        }
    }

    /// Begins a new file.
    pub fn restart(&mut self) {
        self.begun = false;
        self.head.clear();
        self.win.clear();
        (self.at, self.known, self.offset, self.lines) = (0, 0, 0, 0);
        (self.fresh, self.pass) = (true, false);
    }

    /// Takes the next bytes of the file; `last`: there are no more. `hit`
    /// gets each match. `rest` is called between two searches: its error
    /// ends the call.
    pub fn feed(
        &mut self,
        block: &[u8],
        last: bool,
        rest: &mut dyn FnMut() -> Result<()>,
        hit: &mut dyn FnMut(Hit) -> Result<()>,
    ) -> Result<Next> {
        if self.begun {
            self.decoder.add(block, last, &mut self.win);
        } else {
            self.head.extend_from_slice(block);
            if self.head.len() < 3 && !last {
                return Ok(Next::More);
            }
            self.begun = true;
            let (encoding, mark) = match self.needle {
                Needle::Text(_) => self.encoding.of(&self.head),
                Needle::Bytes(..) => (Encoding::Utf8, 0),
            };
            self.decoder = Decoder::new(encoding);
            self.offset = mark as u64;
            self.decoder.add(&self.head[mark..], last, &mut self.win);
            self.head.clear();
        }
        let next = match self.needle {
            Needle::Text(p) => self.text(p, last, rest, hit)?,
            Needle::Bytes(p, n) => self.bytes(p, *n, last, rest, hit)?,
        };
        // what is dealt with goes, but for the bytes a pattern looks back to
        let cut = self.at.saturating_sub(BEHIND);
        self.know(cut);
        self.win.drain(..cut);
        self.at -= cut;
        self.known -= cut;
        Ok(next)
    }

    /// Counts the lines and the bytes of the file up to `win[to]`.
    fn know(&mut self, to: usize) {
        if to > self.known {
            let part = &self.win[self.known..to];
            self.offset += self.decoder.raw_len(part);
            self.lines += part.iter().filter(|b| **b == b'\n').count() as u64;
            self.known = to;
        }
    }

    fn bytes(
        &mut self,
        p: &Pattern,
        n: usize,
        last: bool,
        rest: &mut dyn FnMut() -> Result<()>,
        hit: &mut dyn FnMut(Hit) -> Result<()>,
    ) -> Result<Next> {
        while self.win.len() - self.at >= n {
            rest()?;
            let end = self.win.len().min(self.at + self.group);
            match p.find_in(&self.win, self.at, end) {
                Some(m) => {
                    hit(Hit { line: None, offset: self.offset + (m.start() - self.known) as u64, text: Text::new(), at: 0, len: 0 })?;
                    if !self.every {
                        return Ok(Next::Enough);
                    }
                    self.at = m.end();
                }
                // a match that begins among the last bytes ends behind them
                None => self.at = end + 1 - n,
            }
        }
        if last {
            self.at = self.win.len();
        }
        Ok(Next::More)
    }

    fn text(
        &mut self,
        p: &Pattern,
        last: bool,
        rest: &mut dyn FnMut() -> Result<()>,
        hit: &mut dyn FnMut(Hit) -> Result<()>,
    ) -> Result<Next> {
        loop {
            rest()?;
            if self.pass {
                // the rest of a long line that has its match
                match self.win[self.at..].iter().position(|b| *b == b'\n') {
                    Some(n) => {
                        self.at += n + 1;
                        (self.fresh, self.pass) = (true, false);
                    }
                    None => {
                        self.at = self.win.len();
                        return Ok(Next::More);
                    }
                }
            }
            let left = self.win.len() - self.at;
            if left == 0 {
                return Ok(Next::More);
            }
            let part = &self.win[self.at..self.at + left.min(self.group)];
            if self.fresh {
                // whole lines
                let whole = match part.iter().rposition(|b| *b == b'\n') {
                    Some(n) => n + 1,
                    None if last && left <= self.group => left,
                    None => 0,
                };
                if whole > 0 {
                    if self.group_of_lines(p, self.at + whole, hit)? == Next::Enough {
                        return Ok(Next::Enough);
                    }
                    self.at += whole;
                    continue;
                }
            }
            // a piece of a long line: up to its end, when that is near
            let (end, over) = match part.iter().position(|b| *b == b'\n') {
                Some(n) => (self.at + n, true),
                None if last && left <= self.group => (self.win.len(), true),
                // a piece is searched when what stands behind it is known
                None if !last && left <= self.group + BEHIND => return Ok(Next::More),
                None => (self.at + self.group, false),
            };
            let found = {
                // (`end < win.len()`: a `\n` is there)
                let to = if over && end < self.win.len() { end - self.win[self.at..end].ends_with(b"\r") as usize } else { end };
                // the search sees what stands around the piece, but not
                // over the ends of the line
                let from = if self.fresh { self.at } else { self.at.saturating_sub(BEHIND) };
                let seen = &self.win[from..if over { to } else { self.win.len().min(to + BEHIND) }];
                p.find_in(seen, self.at - from, to - from).map(|m| (Match::must(0, m.start() + from..m.end() + from), to))
            };
            match found {
                Some((m, to)) => {
                    hit(self.hit(m, self.at, to))?;
                    if !self.every {
                        return Ok(Next::Enough);
                    }
                    (self.at, self.pass, self.fresh) = (m.end(), true, false);
                }
                None if over => {
                    self.at = (end + 1).min(self.win.len());
                    self.fresh = true;
                }
                None => {
                    self.at = end - self.reach;
                    self.fresh = false;
                }
            }
        }
    }

    /// Searches the whole lines from `at` to `end`.
    fn group_of_lines(&mut self, p: &Pattern, end: usize, hit: &mut dyn FnMut(Hit) -> Result<()>) -> Result<Next> {
        let mut at = self.at;
        if !p.is_about_the_whole() {
            // a match in a line is one in the group, and none begins before
            // the first of the group
            let group = &self.win[at..end];
            let lines = |part: &[u8]| part.iter().filter(|b| **b == b'\n').count();
            let skip = if group.contains(&b'\r') {
                // as the lines are for the pattern: without their ends
                self.flat.clear();
                for line in group.split_inclusive(|b| *b == b'\n') {
                    match line.strip_suffix(b"\r\n") {
                        Some(line) => {
                            self.flat.extend_from_slice(line);
                            self.flat.push(b'\n');
                        }
                        None => self.flat.extend_from_slice(line),
                    }
                }
                p.find(&self.flat).map(|m| lines(&self.flat[..m.start()]))
            } else {
                p.find(group).map(|m| lines(&group[..m.start()]))
            };
            let Some(skip) = skip else { return Ok(Next::More) };
            at += group.split_inclusive(|b| *b == b'\n').take(skip).map(<[u8]>::len).sum::<usize>();
        }
        while at < end {
            let (mut to, next) = match self.win[at..end].iter().position(|b| *b == b'\n') {
                Some(n) => (at + n, at + n + 1),
                None => (end, end),
            };
            if next > to && self.win[at..to].ends_with(b"\r") {
                to -= 1;
            }
            if let Some(m) = p.find(&self.win[at..to]) {
                let m = Match::must(0, at + m.start()..at + m.end());
                hit(self.hit(m, at, to))?;
                if !self.every {
                    return Ok(Next::Enough);
                }
            }
            at = next;
        }
        Ok(Next::More)
    }

    /// The match `m` in the line, or the part of one, from `from` to `to`.
    fn hit(&mut self, m: Match, from: usize, to: usize) -> Hit {
        self.know(from);
        let offset = self.offset + self.decoder.raw_len(&self.win[from..m.start()]);
        // to the next character that begins at or after `i`
        let whole = |mut i: usize, end: usize| {
            for _ in 0..3 {
                if i < end && self.win[i] & 0xC0 == 0x80 {
                    i += 1;
                }
            }
            i
        };
        let start = if to - from <= LINE_KEEP || m.start() - from <= BEFORE { from } else { whole(m.start() - BEFORE, m.start()) };
        let end = if to - start <= LINE_KEEP { to } else { whole(start + LINE_KEEP - 3, to) };
        let chars = |a: usize, b: usize| Text::from_bytes(&self.win[a..b.max(a)]).chars().count();
        Hit {
            line: Some(self.lines + 1),
            offset,
            text: Text::from_bytes(&self.win[start..end]),
            at: chars(start, m.start().min(end)),
            len: chars(m.start().min(end), m.end().min(end)),
        }
    }
}

#[cfg(test)]
mod tests;

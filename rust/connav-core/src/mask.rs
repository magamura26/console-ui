//! Far masks: `*.txt;*.md`, `*.*|*.bak`.
//!
//! The reference is `compile_mask` of `console_ui/widgets_files.py`; this is
//! the same rule written once more, and the differential test in
//! `apps/connav/tests` holds the two together:
//!
//! * patterns are separated by `,` or `;`; what follows the first `|` are
//!   the patterns that exclude; blanks around a pattern do not count and an
//!   empty pattern is dropped; no including pattern means every name;
//! * `*` is any run of characters, `?` is one character, both match every
//!   character, a newline too; `[abc]`, `[a-z]` and `[!abc]` (or `[^abc]`)
//!   are one character of a set, a `]` right after the `[` belongs to the
//!   set, a `[` that never closes is itself; `*.*` means every name;
//! * the whole name must match;
//! * case is ignored unless asked for, on every system, by the rule of
//!   Python's `re.IGNORECASE`: two characters are the same when their
//!   lower-case forms are, plus the few pairs that module adds (`ſ` and `s`,
//!   the final sigma and the sigma, and so on). A set holds a character when
//!   it holds one that is the same in this sense: `[K]` (the Kelvin sign)
//!   holds `k`, and `[!K]` does not.
//!
//! Where Far differs: Far splits at `,` and `;` only outside of quotes and
//! knows `<group>` names and `/regex/` masks; none of that is here.
//!
//! Matching. What stands before the first `*` and behind the last one has its
//! place in the name; each piece between two of them is looked for from left to
//! right and takes the first place where it fits. (A later place leaves less
//! room for the rest, so there is nothing to go back to.) So a mask such as
//! `*.txt` looks at the end of a name and nowhere else, and no mask costs more
//! than the length of the name times that of the mask.
//!
//! A mask has `MAX_MASK` characters at the most; a longer one is the error
//! `limit`, before anything is done with it. That is some seven hundred
//! endings, and it bounds what a pasted text can cost: a mask is tried with
//! every name of a folder, and a form tries it at every key.

use std::sync::{Arc, Mutex, OnceLock, PoisonError};

use crate::error::{Code, Error, Result};
use crate::text::Text;

/// Characters of a mask, at the most (as many as the bytes of a mask of the
/// multi-rename, `rename.rs`).
pub const MAX_MASK: usize = 4096;
/// Masks that `read` keeps: a list of colour groups asks for each of its masks
/// with every name.
const KEPT: usize = 16;

/// What one character of a name has to be.
#[derive(Clone, Debug, PartialEq, Eq)]
enum Token {
    Any,
    Lit {
        c: u32,
        /// Its lower-case form, and what is the same as that one.
        low: u32,
        kin: &'static [u32],
    },
    Set {
        negated: bool,
        /// The members as written: what counts when case counts.
        ranges: Vec<(u32, u32)>,
        /// The members, their lower-case forms and what `re` takes for the
        /// same as one of these: sorted ranges that do not touch.
        folded: Vec<(u32, u32)>,
        /// The ranges that reach beyond U+FFFF, as written (see `fold`).
        wide: Vec<(u32, u32)>,
    },
}

/// One pattern: the pieces between its stars.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct Glob {
    first: Vec<Token>,
    /// What comes behind the first star, None when there is none: the pieces
    /// between two stars (no one is empty), and what is behind the last.
    rest: Option<(Vec<Vec<Token>>, Vec<Token>)>,
    /// The characters a name has at the least.
    least: usize,
}

/// A compiled mask.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Mask {
    yes: Vec<Glob>,
    no: Vec<Glob>,
    case: bool,
}

/// The pairs Python's `re` treats as one letter beyond lower-casing
/// (`re._casefix._EXTRA_CASES`, Python 3.14), as groups.
const SAME: &[&[u32]] = &[
    &[0x69, 0x131],
    &[0x73, 0x17F],
    &[0xB5, 0x3BC],
    &[0x345, 0x3B9, 0x1FBE],
    &[0x390, 0x1FD3],
    &[0x3B0, 0x1FE3],
    &[0x3B2, 0x3D0],
    &[0x3B5, 0x3F5],
    &[0x3B8, 0x3D1],
    &[0x3BA, 0x3F0],
    &[0x3C0, 0x3D6],
    &[0x3C1, 0x3F1],
    &[0x3C2, 0x3C3],
    &[0x3C6, 0x3D5],
    &[0x432, 0x1C80],
    &[0x434, 0x1C81],
    &[0x43E, 0x1C82],
    &[0x441, 0x1C83],
    &[0x442, 0x1C84, 0x1C85],
    &[0x44A, 0x1C86],
    &[0x463, 0x1C87],
    &[0x1C88, 0xA64B],
    &[0x1E61, 0x1E9B],
    &[0xFB05, 0xFB06],
];

/// The lower-case form Python's `re` compares: the first character of the
/// full mapping.
fn lower(c: u32) -> u32 {
    if c < 0x80 {
        return if (0x41..=0x5A).contains(&c) { c + 0x20 } else { c };
    }
    match char::from_u32(c) {
        Some(ch) => ch.to_lowercase().next().map_or(c, |l| l as u32),
        None => c,
    }
}

fn upper(c: u32) -> u32 {
    match char::from_u32(c) {
        Some(ch) => {
            let mut it = ch.to_uppercase();
            match (it.next(), it.next()) {
                (Some(u), None) => u as u32,
                _ => c,
            }
        }
        None => c,
    }
}

/// The group of `c` (already lower-case) in `SAME`, or nothing.
fn same(c: u32) -> &'static [u32] {
    if c < 0x69 {
        return &[];
    }
    SAME.iter().find(|g| g.contains(&c)).copied().unwrap_or(&[])
}

fn is_space(c: u32) -> bool {
    // str.isspace(): White_Space and the four separators U+001C..U+001F
    (0x1C..=0x1F).contains(&c) || char::from_u32(c).is_some_and(|ch| ch.is_whitespace())
}

/// A character of a name, and its lower-case form.
type Letter = (u32, u32);

impl Token {
    fn lit(c: u32) -> Token {
        let low = lower(c);
        Token::Lit { c, low, kin: same(low) }
    }

    fn matches(&self, (c, l): Letter, case: bool) -> bool {
        match self {
            Token::Any => true,
            Token::Lit { c: own, low, kin } => *own == c || (!case && (*low == l || kin.contains(&l))),
            Token::Set { negated, ranges, folded, wide } => {
                let hit = if case {
                    ranges.iter().any(|&(lo, hi)| lo <= c && c <= hi)
                } else {
                    // as `re` does it: the lower-case form of c is looked up
                    // in the folded set
                    let at = folded.partition_point(|&(_, hi)| hi < l);
                    folded.get(at).is_some_and(|&(lo, _)| lo <= l)
                        || (!wide.is_empty() && {
                            let u = upper(l);
                            wide.iter().any(|&(lo, hi)| (lo <= l && l <= hi) || (lo <= u && u <= hi))
                        })
                };
                hit != *negated
            }
        }
    }
}

/// The last character `re` keeps in its table of a set; a range that goes
/// on beyond it is compared as a range.
const TABLE_END: u32 = 0xFFFF;

/// The characters up to `TABLE_END` that are not their own lower-case form,
/// with that form.
fn capitals() -> &'static [Letter] {
    static ALL: OnceLock<Vec<Letter>> = OnceLock::new();
    ALL.get_or_init(|| (0..=TABLE_END).map(|c| (c, lower(c))).filter(|(c, l)| c != l).collect())
}

/// Sorts `ranges` and makes one of those that touch.
fn joined(mut ranges: Vec<(u32, u32)>) -> Vec<(u32, u32)> {
    ranges.sort_unstable();
    let mut out: Vec<(u32, u32)> = Vec::with_capacity(ranges.len());
    for (lo, hi) in ranges {
        match out.last_mut() {
            Some(last) if lo <= last.1.saturating_add(1) => last.1 = last.1.max(hi),
            _ => out.push((lo, hi)),
        }
    }
    out
}

/// What a set holds when case is ignored, after `_optimize_charset` of
/// Python's `re._compiler`: `(folded, wide)`. Each member up to U+FFFF is
/// there with its lower-case form and with the characters that count as the
/// same as that one; a member beyond is there with its lower-case form; a
/// range that reaches beyond U+FFFF is kept whole as well, and holds a
/// character whose lower-case form, or the upper-case form of that, lies in
/// it. (`re` leaves out a member that is not its own lower-case form. Here it
/// stays: only lower-case forms are looked up.) The work is that of the capitals
/// in a range, not of its characters.
fn fold(ranges: &[(u32, u32)]) -> (Vec<(u32, u32)>, Vec<(u32, u32)>) {
    let mut members = Vec::new();
    let mut more = Vec::new();
    let mut wide = Vec::new();
    for &(lo, hi) in ranges {
        if lo <= TABLE_END {
            members.push((lo, hi.min(TABLE_END)));
        } else if lo == hi {
            more.push((lower(lo), lower(lo)));
        }
        if hi > TABLE_END && lo != hi {
            wide.push((lo, hi));
        }
    }
    let members = joined(members);
    let has = |all: &[(u32, u32)], c: u32| all.get(all.partition_point(|&(_, hi)| hi < c)).is_some_and(|&(lo, _)| lo <= c);
    let capitals = capitals();
    let mut low: Vec<(u32, u32)> = Vec::new();
    for &(lo, hi) in &members {
        let (from, to) = (capitals.partition_point(|c| c.0 < lo), capitals.partition_point(|c| c.0 <= hi));
        low.extend(capitals[from..to].iter().filter(|&&(_, l)| !has(&members, l)).map(|&(_, l)| (l, l)));
    }
    low.extend(members);
    let low = joined(low);
    for group in SAME.iter().filter(|group| group.iter().any(|&c| has(&low, c))) {
        more.extend(group.iter().map(|&c| (c, c)));
    }
    more.extend(low);
    (joined(more), wide)
}

impl Glob {
    /// One pattern, after `_glob` of `widgets_files.py`.
    fn parse(pat: &[u32], whole: &Text) -> Result<Glob> {
        let bad = |why: &str| Error::new(Code::InvalidMask).with_path(whole).with_detail(why);
        let mut pieces = Vec::new();
        let mut tokens = Vec::new();
        let (mut i, n) = (0, pat.len());
        // the first ] from the last place that was looked at; n: there is none
        let mut close = 0;
        while i < n {
            let c = pat[i];
            i += 1;
            if c == '*' as u32 {
                pieces.push(std::mem::take(&mut tokens));
            } else if c == '?' as u32 {
                tokens.push(Token::Any);
            } else if c == '[' as u32 {
                // the set ends at the first ] after its first character
                if close <= i {
                    close = (i + 1..n).find(|&j| pat[j] == ']' as u32).unwrap_or(n);
                }
                if close == n {
                    tokens.push(Token::lit(c));
                    continue;
                }
                let mut body = &pat[i..close];
                i = close + 1;
                let negated = matches!(body.first(), Some(&x) if x == '!' as u32 || x == '^' as u32);
                if negated {
                    body = &body[1..];
                }
                if body.is_empty() {
                    return Err(bad("an empty set"));
                }
                let mut ranges = Vec::new();
                let mut k = 0;
                while k < body.len() {
                    let lo = body[k];
                    k += 1;
                    if k < body.len() && body[k] == '-' as u32 {
                        if k + 1 == body.len() {
                            // a - at the end is itself
                            ranges.push((lo, lo));
                            ranges.push(('-' as u32, '-' as u32));
                            break;
                        }
                        let hi = body[k + 1];
                        k += 2;
                        if hi < lo {
                            return Err(bad("a range that runs backwards"));
                        }
                        ranges.push((lo, hi));
                    } else {
                        ranges.push((lo, lo));
                    }
                }
                let (folded, wide) = fold(&ranges);
                tokens.push(Token::Set { negated, ranges, folded, wide });
            } else {
                tokens.push(Token::lit(c));
            }
        }
        let least = pieces.iter().map(Vec::len).sum::<usize>() + tokens.len();
        if pieces.is_empty() {
            return Ok(Glob { first: tokens, rest: None, least });
        }
        let first = pieces.remove(0);
        pieces.retain(|piece| !piece.is_empty());
        Ok(Glob { first, rest: Some((pieces, tokens)), least })
    }

    /// The pattern `*`.
    fn all() -> Glob {
        Glob { rest: Some(Default::default()), ..Glob::default() }
    }

    fn matches(&self, name: &[Letter], case: bool) -> bool {
        let fits = |piece: &[Token], at: &[Letter]| piece.iter().zip(at).all(|(token, c)| token.matches(*c, case));
        if name.len() < self.least {
            return false;
        }
        let Some((middle, last)) = &self.rest else {
            return name.len() == self.least && fits(&self.first, name);
        };
        let (body, end) = name.split_at(name.len() - last.len());
        if !fits(last, end) || !fits(&self.first, body) {
            return false;
        }
        let mut body = &body[self.first.len()..];
        middle.iter().all(|piece| {
            // a letter first, where there is one: most places have another
            let key = piece.iter().rposition(|token| matches!(token, Token::Lit { .. })).unwrap_or(0);
            match body.windows(piece.len()).position(|at| piece[key].matches(at[key], case) && fits(piece, at)) {
                Some(at) => {
                    body = &body[at + piece.len()..];
                    true
                }
                None => false,
            }
        })
    }
}

impl Mask {
    /// `parse`, for a caller that asks for the same masks again and again: the
    /// last `KEPT` of them are kept.
    pub fn read(text: &Text, case: bool) -> Result<Arc<Mask>> {
        static LAST: Mutex<Vec<(Text, Arc<Mask>)>> = Mutex::new(Vec::new());
        let held = || LAST.lock().unwrap_or_else(PoisonError::into_inner);
        let is = |(of, mask): &(Text, Arc<Mask>)| mask.case == case && of == text;
        {
            let mut last = held();
            if let Some(at) = last.iter().position(is) {
                // the last one asked for is the first
                last[..=at].rotate_right(1);
                return Ok(last[0].1.clone());
            }
        }
        let mask = Arc::new(Mask::parse(text, case)?);
        let mut last = held();
        last.retain(|one| !is(one));
        last.truncate(KEPT - 1);
        last.insert(0, (text.clone(), mask.clone()));
        Ok(mask)
    }

    /// Compiles `text`. `case`: upper and lower case differ.
    pub fn parse(text: &Text, case: bool) -> Result<Mask> {
        if text.chars().nth(MAX_MASK).is_some() {
            return Err(Error::new(Code::Limit).with_detail(format!("a mask of more than {MAX_MASK} characters")));
        }
        let p: Vec<u32> = text.chars().collect();
        let bar = p.iter().position(|&c| c == '|' as u32);
        let (inc, exc) = match bar {
            Some(at) => (&p[..at], &p[at + 1..]),
            None => (&p[..], &p[..0]),
        };
        let build = |part: &[u32]| -> Result<Vec<Glob>> {
            let mut out = Vec::new();
            for raw in part.split(|&c| c == ',' as u32 || c == ';' as u32) {
                let start = raw.iter().position(|&c| !is_space(c)).unwrap_or(raw.len());
                let end = raw.iter().rposition(|&c| !is_space(c)).map_or(start, |e| e + 1);
                let pat = &raw[start..end];
                if pat.is_empty() {
                    continue;
                }
                let all = ['*' as u32, '.' as u32, '*' as u32];
                out.push(if pat == all { Glob::all() } else { Glob::parse(pat, text)? });
            }
            Ok(out)
        };
        Ok(Mask { yes: build(inc)?, no: build(exc)?, case })
    }

    /// Does the mask select `name`?
    pub fn matches(&self, name: &Text) -> bool {
        let name: Vec<Letter> = name.chars().map(|c| (c, if self.case { c } else { lower(c) })).collect();
        let yes = self.yes.is_empty() || self.yes.iter().any(|g| g.matches(&name, self.case));
        yes && !self.no.iter().any(|g| g.matches(&name, self.case))
    }

    /// True when the mask selects every name.
    pub fn is_all(&self) -> bool {
        self.no.is_empty() && (self.yes.is_empty() || self.yes.contains(&Glob::all()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn m(mask: &str, name: &str) -> bool {
        Mask::parse(&Text::from(mask), false).unwrap().matches(&Text::from(name))
    }

    #[test]
    fn far_masks() {
        assert!(m("*.txt;*.md", "a.TXT"));
        assert!(m("*.txt;*.md", "b.md"));
        assert!(!m("*.txt;*.md", "c.rs"));
        assert!(m("*.txt, *.md", "b.md"));
        assert!(m("*.*", "no_extension"));
        assert!(m("*.*|*.bak", "x.txt"));
        assert!(!m("*.*|*.bak", "x.BAK"));
        assert!(!m("*.*|*.bak;*~", "x~"));
        assert!(m("|*.bak", "x.txt"));
        assert!(m("", "anything"));
        assert!(m("a?c", "abc"));
        assert!(!m("a?c", "ac"));
        assert!(!m("a?c", "abbc"));
        assert!(m("*a*b*c", "xxaxxbxxc"));
        assert!(!m("*a*b*c", "xxaxxcxxb"));
        assert!(m("*.tar.*", "x.tar.gz"));
        assert!(!m("*.txt", "x.txt.bak"));
        assert!(m("a*", "a"));
        assert!(m("**", ""));
    }

    #[test]
    fn sets() {
        assert!(m("[abc].txt", "B.txt"));
        assert!(!m("[abc].txt", "d.txt"));
        assert!(m("[a-c]x", "bx"));
        assert!(m("[!a-c]x", "dx"));
        assert!(!m("[!a-c]x", "Bx"));
        assert!(m("[^a-c]x", "dx"));
        assert!(m("[]]x", "]x"));
        assert!(m("[a-]x", "-x"));
        assert!(m("[a-]x", "ax"));
        assert!(m("[x", "[x"));
        assert!(m("a[", "a["));
        assert!(m("[\\-a]", "^")); // a range from \ to a
        assert_eq!(Mask::parse(&Text::from("[z-a]"), false).unwrap_err().code, Code::InvalidMask);
        assert_eq!(Mask::parse(&Text::from("[!]x]"), false).unwrap_err().code, Code::InvalidMask);
    }

    #[test]
    fn a_star_matches_a_newline() {
        assert!(m("*", "two\nlines"));
        assert!(m("*.txt", "two\nlines.txt"));
        assert!(m("two?lines", "two\nlines"));
    }

    #[test]
    fn case() {
        assert!(m("*.JPG", "photo.jpg"));
        assert!(m("ÄRGER*", "ärger.txt"));
        assert!(m("strasse", "STRASSE"));
        assert!(m("ſ", "S")); // long s
        assert!(m("ς", "Σ"));
        assert!(m("[α-ω]", "Σ"));
        // a member that only shares its lower-case form with the character
        assert!(m("[\u{212a}]", "k")); // the Kelvin sign
        assert!(m("[\u{212a}]", "K"));
        assert!(m("[k]", "\u{212a}"));
        assert!(!m("[!\u{212a}]", "k"));
        assert!(!m("[!k]", "\u{212a}"));
        assert!(m("[\u{130}]", "i")); // the capital I with a dot
        assert!(m("[\u{1c5}]", "\u{1c6}")); // Dž and dž
        assert!(m("[\u{2126}]", "\u{3c9}")); // the ohm sign and omega
        assert!(m("[\u{1e9e}]", "\u{df}")); // the capital sharp s
        assert!(m("[\u{df}]", "\u{1e9e}"));
        assert!(m("[\u{2125}-\u{212b}]", "k")); // a range that holds the Kelvin sign
        assert!(m("[\u{2125}-\u{212b}]", "\u{e5}")); // and the Angstrom sign
        assert!(!m("[!\u{2125}-\u{212b}]", "k"));
        assert!(m("[A-Z]", "\u{131}")); // the i without a dot is an i for `re`
        assert!(m("[\u{10400}]", "\u{10428}")); // beyond U+FFFF
        assert!(m("[\u{10428}-\u{10429}]", "\u{10400}"));
        assert!(m("[\u{10400}-\u{10401}]", "\u{10428}"));
        let exact = Mask::parse(&Text::from("[\u{212a}]"), true).unwrap();
        assert!(!exact.matches(&Text::from("k")));
        assert!(exact.matches(&Text::from("\u{212a}")));
        let exact = Mask::parse(&Text::from("*.JPG"), true).unwrap();
        assert!(!exact.matches(&Text::from("photo.jpg")));
        assert!(exact.matches(&Text::from("photo.JPG")));
    }

    #[test]
    fn names_that_are_not_unicode() {
        let mut name = Text::from("bad");
        name.push_code_point(0xDCFF);
        name.push_str(".txt");
        let mask = Mask::parse(&Text::from("bad?.txt"), false).unwrap();
        assert!(mask.matches(&name));
        assert!(Mask::parse(&Text::from("*.txt"), false).unwrap().matches(&name));
    }

    #[test]
    fn a_mask_that_was_read_is_kept() {
        let text = |n: usize| Text::from(format!("*.kept{n}"));
        let first = Mask::read(&text(0), false).unwrap();
        assert!(Arc::ptr_eq(&first, &Mask::read(&text(0), false).unwrap()));
        // case is a part of it
        let other = Mask::read(&text(0), true).unwrap();
        assert!(!Arc::ptr_eq(&first, &other));
        let name = Text::from("a.KEPT0");
        assert!(first.matches(&name) && !other.matches(&name));
        for n in 1..KEPT + 1 {
            assert_eq!(*Mask::read(&text(n), false).unwrap(), Mask::parse(&text(n), false).unwrap());
        }
        assert!(!Arc::ptr_eq(&first, &Mask::read(&text(0), false).unwrap()));
        for _ in 0..2 {
            assert_eq!(Mask::read(&Text::from("[z-a]"), false).unwrap_err().code, Code::InvalidMask);
        }
    }

    /// The end of a set is looked for once, however many could begin.
    #[test]
    fn where_a_set_ends() {
        for (mask, yes, no) in [
            ("[[[[", "[[[[", "["),
            ("[a][", "a[", "a"),
            ("[]a]", "]", "b"),
            ("[]a]x[]", "ax[]", "]x"),
            ("[[]b[a]", "[ba", "[b[a]"),
            ("[a]]", "a]", "a"),
            ("[ab]*[cd]*[]]", "a1c]", "a1c"),
        ] {
            assert!(m(mask, yes) && !m(mask, no), "{mask}");
        }
    }

    #[test]
    fn a_mask_has_an_end() {
        for (n, c) in [(MAX_MASK, "a"), (MAX_MASK, "\u{1f600}"), (MAX_MASK, "*")] {
            assert!(Mask::parse(&Text::from(c.repeat(n)), false).is_ok());
            for more in [1, 5 * MAX_MASK] {
                let e = Mask::parse(&Text::from(c.repeat(n + more)), false).unwrap_err();
                assert_eq!((e.code, e.detail.as_deref()), (Code::Limit, Some("a mask of more than 4096 characters")));
            }
        }
    }

    /// Many stars, and many sets of many characters.
    #[test]
    fn a_long_pattern_is_not_slow() {
        assert!(!m(&("*a".repeat(40) + "*b"), &"a".repeat(250)));
        assert!(!m(&("*a*a*a*a".repeat(500) + "*b"), &"a".repeat(60_000)));
        // (a set of every character is not written out)
        let sets = "[ -\u{ffff}]".repeat(800);
        assert!(m(&sets, &"k".repeat(800)));
    }

    /// Both ways at once: the set of the positions that are still possible,
    /// which goes back for nothing and leaves nothing out.
    fn slowly(glob: &Glob, name: &[Letter], case: bool) -> bool {
        let mut tokens: Vec<Option<&Token>> = glob.first.iter().map(Some).collect();
        if let Some((middle, last)) = &glob.rest {
            for piece in middle.iter().chain([last]) {
                tokens.push(None);
                tokens.extend(piece.iter().map(Some));
            }
        }
        let close = |live: &mut Vec<bool>| (0..tokens.len()).for_each(|i| live[i + 1] |= live[i] && tokens[i].is_none());
        let mut live = vec![false; tokens.len() + 1];
        live[0] = true;
        close(&mut live);
        for &c in name {
            let mut next = vec![false; tokens.len() + 1];
            for (i, token) in tokens.iter().enumerate().filter(|(i, _)| live[*i]) {
                match token {
                    None => next[i] = true,
                    Some(token) => next[i + 1] |= token.matches(c, case),
                }
            }
            close(&mut next);
            live = next;
        }
        live[tokens.len()]
    }

    #[test]
    fn the_first_place_is_enough() {
        let mut dice = 0x9E37_79B9_7F4A_7C15u64;
        let mut roll = |n: usize| {
            dice ^= dice << 13;
            dice ^= dice >> 7;
            dice ^= dice << 17;
            (dice % n as u64) as usize
        };
        let (mut yes, mut no) = (0, 0);
        for _ in 0..200_000 {
            let mask: String = (0..roll(9)).map(|_| ["*", "*", "?", "a", "b", "A", "[ab]", "[!a]"][roll(8)]).collect();
            let name: String = (0..roll(9)).map(|_| ["a", "b", "B", "c"][roll(4)]).collect();
            let case = roll(2) == 0;
            let glob = Glob::parse(&Text::from(mask.as_str()).chars().collect::<Vec<_>>(), &Text::new()).unwrap();
            let letters: Vec<Letter> = Text::from(name.as_str()).chars().map(|c| (c, if case { c } else { lower(c) })).collect();
            let want = slowly(&glob, &letters, case);
            assert_eq!(glob.matches(&letters, case), want, "{mask} {name} {case}");
            *if want { &mut yes } else { &mut no } += 1;
        }
        assert!(yes > 20_000 && no > 20_000, "{yes} {no}");
    }

    /// What `fold` says without going through a range, against each character
    /// of it, as `re` does it.
    #[test]
    fn a_set_holds_what_its_characters_are() {
        // (what is looked up is a lower-case form, and has no other)
        for c in 0..=0x10_FFFF {
            assert_eq!(lower(lower(c)), lower(c), "{c:x}");
        }
        assert!(SAME.iter().flat_map(|group| group.iter()).all(|&c| lower(c) == c && c <= TABLE_END));
        let forms: Vec<u32> = (0..=0x10_FFFF).filter(|&c| lower(c) == c && (c < 0x1_1000 || c % 997 == 0)).collect();
        let sets: &[&[(u32, u32)]] = &[
            &[(0x41, 0x5A)],
            &[(0x20, 0xFFFF)],
            &[(0x212A, 0x212A)],
            &[(0x2125, 0x212B), (0x41, 0x41), (0x3A3, 0x3A3)],
            &[(0x100, 0x17F), (0x150, 0x250), (0x251, 0x251)],
            &[(0xFB05, 0xFB05), (0x130, 0x130), (0x131, 0x131)],
            &[(0x1_0400, 0x1_0400), (0xFFFF, 0x1_0001)],
            &[(0x1_0400, 0x1_0410)],
            &[(0x1E00, 0x1FFF)],
        ];
        for ranges in sets {
            let mut points = std::collections::HashSet::new();
            for &(lo, hi) in *ranges {
                if lo == hi {
                    points.insert(lower(lo));
                    if lo <= TABLE_END {
                        points.extend(same(lower(lo)));
                    }
                    continue;
                }
                for c in lo..=hi.min(TABLE_END) {
                    points.insert(lower(c));
                    points.extend(same(lower(c)));
                }
            }
            let (folded, _) = fold(ranges);
            assert!(folded.windows(2).all(|w| w[0].1 + 1 < w[1].0), "{folded:x?}");
            for &c in &forms {
                assert_eq!(folded.iter().any(|&(lo, hi)| lo <= c && c <= hi), points.contains(&c), "{ranges:x?} {c:x}");
            }
        }
    }

    #[test]
    fn all() {
        assert!(Mask::parse(&Text::from("*.*"), false).unwrap().is_all());
        assert!(Mask::parse(&Text::from(""), false).unwrap().is_all());
        assert!(!Mask::parse(&Text::from("*.*|*.bak"), false).unwrap().is_all());
    }
}

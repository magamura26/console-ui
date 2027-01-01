use std::time::{Duration, Instant};

use super::*;
use crate::pattern::{bytes, compile, literal, Rules};

const LINES: Rules = Rules { case: false, word: false, lines: true };

fn text(pattern: &str) -> Needle {
    Needle::Text(compile(pattern, LINES).unwrap())
}

fn hex(b: &[u8]) -> Needle {
    Needle::Bytes(bytes(b).unwrap(), b.len())
}

/// The hits in `data`, which comes in blocks of `chunk` bytes. `reach`: in
/// the place of the one the scanner works out.
fn scan(needle: &Needle, encoding: Encoding, every: bool, data: &[u8], chunk: usize, reach: Option<usize>) -> Vec<Hit> {
    let mut s = Scanner::new(needle, encoding, every);
    if let Some(reach) = reach {
        (s.reach, s.group) = (reach, 4 * reach);
    }
    let mut hits = Vec::new();
    let blocks = data.len().div_ceil(chunk).max(1);
    for i in 0..blocks {
        let block = &data[i * chunk..data.len().min((i + 1) * chunk)];
        let next = s.feed(block, i + 1 == blocks, &mut || Ok(()), &mut |h| {
            hits.push(h);
            Ok(())
        });
        // what is held is bounded, whatever the text is
        assert!(s.win.len() <= s.group + 4 * chunk + 2 * BEHIND, "{} bytes are held", s.win.len());
        if next.unwrap() == Next::Enough {
            assert!(!every);
            break;
        }
    }
    hits
}

fn places(hits: &[Hit]) -> Vec<(Option<u64>, u64)> {
    hits.iter().map(|h| (h.line, h.offset)).collect()
}

/// A line is matched by itself, whatever the blocks are: a match that spans
/// the end of a block is found at every size of a block.
#[test]
fn a_match_over_the_end_of_a_block() {
    let data = b"first line\r\nthe needle is here\r\n\r\nlast needle";
    for chunk in 1..=data.len() {
        let hits = scan(&text("needle"), Encoding::Auto, true, data, chunk, None);
        assert_eq!(places(&hits), [(Some(2), 16), (Some(4), 39)], "{chunk}");
        assert_eq!(hits[0], Hit { line: Some(2), offset: 16, text: Text::from("the needle is here"), at: 4, len: 6 });
        assert_eq!(scan(&text("needle"), Encoding::Auto, false, data, chunk, None), hits[..1]);
        let hits = scan(&hex(b"e\r\n"), Encoding::Auto, true, data, chunk, None);
        assert_eq!(places(&hits), [(None, 9), (None, 29)], "{chunk}");
    }
}

#[test]
fn a_line_is_what_a_pattern_sees() {
    let find = |p: &str, data: &[u8]| places(&scan(&text(p), Encoding::Utf8, true, data, 5, None));
    let data = b"ab\r\nb\n\nab";
    assert_eq!(find("^b", data), [(Some(2), 4)]);
    assert_eq!(find("b$", data), [(Some(1), 1), (Some(2), 4), (Some(4), 8)]);
    assert_eq!(find(r"\Ab", data), [(Some(2), 4)]);
    assert_eq!(find(r"b\z", data), [(Some(1), 1), (Some(2), 4), (Some(4), 8)]);
    // no match goes over the end of a line, and no end is one of a line
    assert_eq!(find(r"b\s+b", data), []);
    assert_eq!(find(r"\r|\n", data), []);
    assert_eq!(find("^$", data), [(Some(3), 6)]);
    assert_eq!(find("(?s)b.+a", data), []);
    // a `\r` that is not before a `\n` ends no line: it is a character, for
    // the pattern as for the number of the line
    let odd = b"a\rnee\rb\r\nnee\r";
    for data in [&odd[..], &[&b"x".repeat(9), &odd[..]].concat()] {
        assert_eq!(find("^nee", data).iter().map(|h| h.0).collect::<Vec<_>>(), [Some(2)]);
        assert_eq!(find("nee$", data), []);
        assert_eq!(find("nee.b$", data).iter().map(|h| h.0).collect::<Vec<_>>(), [Some(1)]);
        assert_eq!(find(r"nee\s$", data).iter().map(|h| h.0).collect::<Vec<_>>(), [Some(2)]);
    }
    // an empty file has no line
    assert_eq!(find("^$", b""), []);
    assert_eq!(find("^", b"\n"), [(Some(1), 0)]);
}

/// A piece of a long line ends in the middle of the character that says
/// whether the word goes on: it is not decided before that has come.
#[test]
fn what_stands_behind_a_piece_counts() {
    for (behind, hits) in [("\u{e4}", 0), ("\u{4e2d}", 0), ("\u{1f600}", 1), (".", 1)] {
        let mut data = " ".repeat(62) + "ab" + behind;
        data.push_str(&" ".repeat(500));
        for chunk in 60..72 {
            let found = scan(&text(r"\bab\b"), Encoding::Utf8, true, data.as_bytes(), chunk, Some(16));
            assert_eq!(found.len(), hits, "{behind} {chunk}");
        }
    }
}

/// Against a search that has the whole file: random texts, patterns, sizes
/// of blocks, with lines longer than the scanner looks at in one go.
#[test]
fn the_same_hits_as_a_search_over_whole_lines() {
    let mut seed = 0xDEAD_BEEF_u64;
    let mut next = |n: usize| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % n as u64) as usize
    };
    // matches of these are shorter than the reach of 16 bytes
    let patterns = ["ab", "a[bc]{1,3}d", "^a", "d$", r"\bab\b", r"\Aa", r"b\z", "\u{e4}b", "a.c", "^$", r"c\B"];
    let (began, mut found, mut runs) = (Instant::now(), 0, 0);
    while began.elapsed() < Duration::from_secs(3) || runs < 500 || found <= 1000 {
        runs += 1;
        let data: String = (0..next(600)).map(|_| ["a", "b", "c", "d", " ", "\u{e4}", "\n", "\r\n", "\u{4e2d}", "ab", "\r"][if next(4) == 0 { 6 + next(5) } else { next(6) }]).collect();
        let long = data.replace('\n', if next(2) == 0 { "" } else { "\n" });
        let pattern = patterns[next(patterns.len())];
        let p = compile(pattern, LINES).unwrap();
        let mut want = Vec::new();
        let mut at = 0;
        for (i, line) in long.split_inclusive('\n').enumerate() {
            let own = line.strip_suffix("\r\n").or(line.strip_suffix('\n')).unwrap_or(line);
            if let Some(m) = p.find(own.as_bytes()) {
                want.push((Some(i as u64 + 1), (at + m.start()) as u64));
            }
            at += line.len();
        }
        let chunk = 1 + next(97);
        let got = places(&scan(&Needle::Text(p), Encoding::Utf8, true, long.as_bytes(), chunk, Some(16)));
        assert_eq!(got, want, "{pattern:?} {long:?} {chunk}");
        found += want.len();
        // the same for bytes
        let part = [&b"ab"[..], b"b\r\n", b"\xC3"][next(3)];
        let mut want = Vec::new();
        let mut at = 0;
        while let Some(n) = long.as_bytes()[at..].windows(part.len()).position(|w| w == part) {
            want.push((None, (at + n) as u64));
            at += n + part.len();
        }
        assert_eq!(places(&scan(&hex(part), Encoding::Auto, true, long.as_bytes(), chunk, Some(16))), want);
    }
    assert!(found > 1000, "{found}");
}

/// The bytes of `text` in an encoding, made by hand.
fn utf16(text: &str, big: bool, mark: bool) -> Vec<u8> {
    let units = mark.then_some(0xFEFF).into_iter().chain(text.encode_utf16());
    units.flat_map(|u| if big { u.to_be_bytes() } else { u.to_le_bytes() }).collect()
}

#[test]
fn encodings() {
    let line = "x \u{1f600} Stra\u{df}e \u{4e2d}";
    for (big, named) in [(false, Encoding::Utf16Le), (true, Encoding::Utf16Be)] {
        for (mark, encoding) in [(true, Encoding::Auto), (true, named), (false, named)] {
            let data = utf16(&format!("one\r\n{line}\n"), big, mark);
            for chunk in [1, 2, 3, 5, 7, 64, 4096] {
                let hits = scan(&text("STRA\u{df}E"), encoding, true, &data, chunk, None);
                let offset = 2 * (mark as u64 + 5 + 5);
                assert_eq!(hits, [Hit { line: Some(2), offset, text: Text::from(line), at: 4, len: 6 }], "{big} {mark} {chunk}");
            }
            // the mark is no character of the first line
            assert_eq!(places(&scan(&text("^one$"), encoding, true, &data, 3, None)), [(Some(1), 2 * mark as u64)]);
        }
    }
    // no mark: this is no text in UTF-8
    assert!(scan(&text("one"), Encoding::Auto, true, &utf16("one", false, false), 64, None).is_empty());
    // halves of pairs, and half a unit at the end, are no characters
    let odd = [0x61, 0x00, 0x00, 0xD8, 0x62, 0x00, 0x00, 0xDC, 0x63, 0x00, 0x00, 0xD8, 0x64];
    for chunk in 1..=odd.len() {
        let hits = scan(&text("b.c.+"), Encoding::Utf16Le, true, &odd, chunk, None);
        assert_eq!((hits[0].text.to_string_lossy().as_str(), hits[0].offset), ("a\u{FFFD}b\u{FFFD}c\u{FFFD}\u{FFFD}", 4), "{chunk}");
    }
    // one byte a character: "Příliš" and a line of box drawing
    let cz = b"\nP\xF8\xEDli\x9A";
    let hits = scan(&text("P\u{158}\u{cd}LI\u{161}"), Encoding::Cp1250, true, cz, 3, None);
    assert_eq!(hits, [Hit { line: Some(2), offset: 1, text: Text::from("P\u{159}\u{ed}li\u{161}"), at: 0, len: 6 }]);
    assert!(scan(&text("P\u{158}\u{cd}LI\u{161}"), Encoding::Latin1, true, cz, 3, None).is_empty());
    assert_eq!(places(&scan(&text("\u{e9}.\u{e0}"), Encoding::Latin1, true, b"\xE8\xE9\xFF\xE0", 1, None)), [(Some(1), 1)]);
    assert_eq!(places(&scan(&text("\u{2554}\u{2550}+\u{2557}"), Encoding::Cp437, true, b"ab \xC9\xCD\xCD\xBB", 4, None)), [(Some(1), 3)]);
    // the mark of UTF-8
    let marked = b"\xEF\xBB\xBFabc";
    for chunk in [1, 2, 3, 4, 64] {
        assert_eq!(places(&scan(&text("^abc"), Encoding::Auto, true, marked, chunk, None)), [(Some(1), 3)], "{chunk}");
    }
    // files shorter than a mark
    assert_eq!(places(&scan(&text("^a$"), Encoding::Auto, true, b"a", 1, None)), [(Some(1), 0)]);
    assert_eq!(places(&scan(&text("^ab$"), Encoding::Auto, true, b"ab", 2, None)), [(Some(1), 0)]);
    // the first and the last pair of halves there is, and their neighbours
    for c in ['\u{10000}', '\u{103FF}', '\u{10FC00}', '\u{10FFFF}', '\u{D7FF}', '\u{E000}'] {
        let hits = scan(&text(&format!("^a{c}b$")), Encoding::Utf16Le, true, &utf16(&format!("a{c}b"), false, false), 3, None);
        assert_eq!(places(&hits), [(Some(1), 0)], "{c:?}");
    }
    // the first half of a pair, and then no second one
    let hits = scan(&text("^a\u{FFFD}\u{E000}b$"), Encoding::Utf16Le, true, &[0x61, 0, 0, 0xD8, 0, 0xE0, 0x62, 0], 3, None);
    assert_eq!(places(&hits), [(Some(1), 0)]);
    // bytes that are no UTF-8 are passed, and found by who asks for them
    assert_eq!(places(&scan(&text(r"b(?-u:\xFF)c"), Encoding::Auto, true, b"\xFFab\xFFc", 2, None)), [(Some(1), 2)]);
    for e in Encoding::ALL {
        assert_eq!(Encoding::parse(e.as_str()), Some(e));
    }
    assert_eq!(Encoding::parse("utf-32"), None);
}

#[test]
fn what_is_binary() {
    assert!(is_binary(b"a\0b", Encoding::Auto) && is_binary(b"\0", Encoding::Cp437));
    assert!(!is_binary(b"", Encoding::Auto) && !is_binary(b"a\xFF\x01", Encoding::Auto));
    assert!(!is_binary(&utf16("ab", false, true), Encoding::Auto));
    assert!(is_binary(&utf16("ab", false, false), Encoding::Auto) && !is_binary(&utf16("ab", false, false), Encoding::Utf16Le));
    let mut far = vec![b'a'; BINARY_LOOK + 1];
    far[BINARY_LOOK] = 0;
    assert!(!is_binary(&far, Encoding::Auto));
    far[BINARY_LOOK - 1] = 0;
    assert!(is_binary(&far, Encoding::Auto));
}

/// A hit shows a bounded part of a long line, with the match in it.
#[test]
fn a_long_line_is_shown_in_part() {
    let find = |data: &str| {
        let hits = scan(&text("needle"), Encoding::Auto, true, data.as_bytes(), 1000, None);
        assert_eq!(hits.len(), 1);
        let hit = hits.into_iter().next().unwrap();
        assert!(hit.text.len() <= LINE_KEEP);
        let shown: String = hit.text.to_string_lossy().chars().skip(hit.at).take(hit.len).collect();
        assert_eq!(shown, "needle");
        assert_eq!(data.as_bytes()[hit.offset as usize..][..6], *b"needle");
        hit
    };
    let hit = find(&format!("{}needle{}", "a".repeat(5000), "b".repeat(5000)));
    assert_eq!((hit.at, hit.line, hit.offset), (128, Some(1), 5000));
    assert_eq!(find(&format!("{}needle{}", "a".repeat(100), "b".repeat(5000))).at, 100);
    // characters are not cut apart
    let hit = find(&format!("\n{}needle{}", "\u{4e2d}".repeat(4001), "\u{e4}".repeat(5000)));
    assert_eq!(hit.line, Some(2));
    assert!(!hit.text.to_string_lossy().contains('\u{FFFD}'));
    // a match that is longer than what is shown
    let hits = scan(&text("a+b"), Encoding::Auto, true, format!("{}b", "a".repeat(9000)).as_bytes(), 999, None);
    assert_eq!((hits[0].at, hits[0].text.len(), hits[0].len), (0, 509, 509));
}

/// Patterns that make a backtracking matcher try a number of ways that
/// doubles with every character: with one this test would not end. No clock
/// is asked, so other work of the machine makes no difference.
#[test]
fn a_pattern_that_would_backtrack_comes_to_its_end() {
    for pattern in ["(a+)+$", "(a|aa)+$", "(a*)*b", "^(([a-z])+.)+[A-Z]([a-z])+$"] {
        let needle = Needle::Text(compile(pattern, Rules { case: true, ..LINES }).unwrap());
        // one line; and lines of 64 characters, each of which is one a
        // backtracking matcher does not come back from. (One that tries a
        // number of ways that grows with the square of the line needs 2^42
        // steps for the one line.)
        let size = 1usize << 21;
        for data in ["a".repeat(size) + "!", ("a".repeat(64) + "!\n").repeat(size / 66)] {
            assert!(scan(&needle, Encoding::Utf8, true, data.as_bytes(), 1 << 20, None).is_empty(), "{pattern}");
        }
    }
}

#[test]
fn literals_are_taken_as_they_are() {
    let needle = Needle::Text(compile(&literal("a.b (c)"), LINES).unwrap());
    assert_eq!(places(&scan(&needle, Encoding::Auto, true, b"aXb (c)\nA.B (C)", 4, None)), [(Some(2), 8)]);
}

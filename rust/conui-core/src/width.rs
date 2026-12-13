//! Character widths and display clusters: the Rust side of `_char_width`,
//! `segments`, `_str_info` and `cells` in `console_ui/screen.py`.
//!
//! The Unicode properties come from the caller (`Props`): the Python binding
//! answers them from Python's own `unicodedata`, so Rust and Python agree on
//! every Python version. This module holds only the cluster rules.

/// Unicode properties of one code point, as Python's `unicodedata` gives
/// them: `combining` is a non-zero canonical combining class, `wide` an
/// East Asian width of W or F.
pub trait Props {
    fn combining(&mut self, c: char) -> bool;
    fn wide(&mut self, c: char) -> bool;
}

/// `_char_width`: cells taken by one code point on its own.
pub fn char_width(p: &mut impl Props, c: char) -> u8 {
    let o = c as u32;
    if o == 0x200D || o == 0xFE0F || o == 0xFE0E || (0x1F3FB..=0x1F3FF).contains(&o) {
        return 0;
    }
    if p.combining(c) {
        return 0;
    }
    if p.wide(c) { 2 } else { 1 }
}

/// `_emoji_text_base`.
pub fn emoji_text_base(o: u32) -> bool {
    (0x2600..=0x27BF).contains(&o)
        || (0x2B00..=0x2BFF).contains(&o)
        || (0x1F000..=0x1F6FF).contains(&o)
        || (0x1F900..=0x1F9FF).contains(&o)
}

/// One display cluster: byte range `start..end` of the input and its width.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Cluster {
    pub start: usize,
    pub end: usize,
    pub width: u8,
}

/// `segments`: split `s` into display clusters (same rules, same order).
pub fn segments(p: &mut impl Props, s: &str) -> Vec<Cluster> {
    let mut out: Vec<Cluster> = Vec::new();
    let mut zwj = false;
    let mut ri = false;
    for (i, c) in s.char_indices() {
        let e = i + c.len_utf8();
        let o = c as u32;
        if o == 0x200D {
            if let Some(last) = out.last_mut() {
                last.end = e;
                zwj = true;
            }
            continue;
        }
        if zwj {
            zwj = false;
            out.last_mut().unwrap().end = e;
            continue;
        }
        if o == 0xFE0F {
            if let Some(last) = out.last_mut() {
                last.end = e;
                let first = s[last.start..].chars().next().unwrap() as u32;
                if last.width == 1 && emoji_text_base(first) {
                    last.width = 2;
                }
            }
            continue;
        }
        if o == 0xFE0E {
            if let Some(last) = out.last_mut() {
                last.end = e;
                if last.width == 2 {
                    last.width = 1;
                }
            }
            continue;
        }
        if (0x1F3FB..=0x1F3FF).contains(&o) {
            match out.last_mut() {
                Some(last) => last.end = e,
                None => out.push(Cluster { start: i, end: e, width: 0 }),
            }
            continue;
        }
        if (0x1F1E6..=0x1F1FF).contains(&o) {
            if ri {
                out.last_mut().unwrap().end = e;
                ri = false;
            } else {
                out.push(Cluster { start: i, end: e, width: 2 });
                ri = true;
            }
            continue;
        }
        ri = false;
        if p.combining(c) {
            match out.last_mut() {
                Some(last) => last.end = e,
                None => out.push(Cluster { start: i, end: e, width: 0 }),
            }
            continue;
        }
        let w = if p.wide(c) { 2 } else { 1 };
        out.push(Cluster { start: i, end: e, width: w });
    }
    out
}

/// `_str_info`: `(display width, narrow)`; `narrow` means every code point
/// is its own width-1 cell.
pub fn str_info(p: &mut impl Props, s: &str) -> (usize, bool) {
    if s.is_ascii() {
        return (s.len(), true);
    }
    let mut w = 0usize;
    let mut narrow = true;
    for cl in segments(p, s) {
        w += cl.width as usize;
        if cl.width != 1 || s[cl.start..cl.end].chars().count() != 1 {
            narrow = false;
        }
    }
    (w, narrow)
}

/// `_str_width` / `display_width` of a `str`.
pub fn str_width(p: &mut impl Props, s: &str) -> usize {
    if s.is_ascii() {
        return s.len();
    }
    let mut it = s.chars();
    if let (Some(c), None) = (it.next(), it.clone().next()) {
        // one code point: what `segments` makes of it alone
        let o = c as u32;
        return match o {
            0x200D | 0xFE0F | 0xFE0E | 0x1F3FB..=0x1F3FF => 0,
            0x1F1E6..=0x1F1FF => 2,
            _ if p.combining(c) => 0,
            _ if p.wide(c) => 2,
            _ => 1,
        };
    }
    str_info(p, s).0
}

/// `cells`: one entry per column; a wide cluster is followed by the empty
/// placeholder, a width-0 cluster is appended to the cell before it (to the
/// glyph, not to a placeholder) or dropped when nothing is before it.
pub fn cells(p: &mut impl Props, s: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for cl in segments(p, s) {
        let t = &s[cl.start..cl.end];
        match cl.width {
            1 => out.push(t.to_string()),
            2 => {
                out.push(t.to_string());
                out.push(String::new());
            }
            _ => {
                let n = out.len();
                if n > 0 {
                    let k = if out[n - 1].is_empty() { n - 2 } else { n - 1 };
                    out[k].push_str(t);
                }
            }
        }
    }
    out
}

/// `cells` as byte ranges of `s`: one per column; a placeholder is an
/// empty range. A width-0 cluster extends the glyph before it (its text
/// follows that glyph's directly) or is dropped when nothing is before it.
pub fn cell_spans(p: &mut impl Props, s: &str) -> Vec<(usize, usize)> {
    let mut out: Vec<(usize, usize)> = Vec::new();
    for cl in segments(p, s) {
        match cl.width {
            1 => out.push((cl.start, cl.end)),
            2 => {
                out.push((cl.start, cl.end));
                out.push((cl.end, cl.end));
            }
            _ => {
                let n = out.len();
                if n > 0 {
                    let k = if out[n - 1].0 == out[n - 1].1 { n - 2 } else { n - 1 };
                    out[k].1 = cl.end;
                }
            }
        }
    }
    out
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// A tiny stand-in for unicodedata: enough for the cases below.
    pub struct Fake;
    impl Props for Fake {
        fn combining(&mut self, c: char) -> bool {
            matches!(c as u32, 0x0300..=0x036F | 0x20D0..=0x20FF)
        }
        fn wide(&mut self, c: char) -> bool {
            matches!(c as u32, 0x1100..=0x115F | 0x2E80..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF | 0xFF00..=0xFF60 | 0x1F300..=0x1F64F | 0x1F900..=0x1F9FF)
        }
    }

    fn seg(s: &str) -> Vec<(String, u8)> {
        segments(&mut Fake, s).iter().map(|c| (s[c.start..c.end].to_string(), c.width)).collect()
    }

    #[test]
    fn ascii_and_wide() {
        assert_eq!(seg("a漢"), vec![("a".into(), 1), ("漢".into(), 2)]);
        assert_eq!(str_info(&mut Fake, "a漢"), (3, false));
        assert_eq!(cells(&mut Fake, "a漢b"), vec!["a", "漢", "", "b"]);
    }

    #[test]
    fn marks_join_the_cell_before() {
        assert_eq!(seg("e\u{301}x"), vec![("e\u{301}".into(), 1), ("x".into(), 1)]);
        assert_eq!(seg("\u{301}x"), vec![("\u{301}".into(), 0), ("x".into(), 1)]);
        assert_eq!(cells(&mut Fake, "漢\u{301}"), vec!["漢\u{301}", ""]);
        assert_eq!(cells(&mut Fake, "\u{301}x"), vec!["x"]);
        let s = "a漢\u{301}b";
        let sp: Vec<&str> = cell_spans(&mut Fake, s).iter().map(|&(a, e)| &s[a..e]).collect();
        assert_eq!(sp, cells(&mut Fake, s));
    }

    #[test]
    fn selectors_flags_zwj_skin_tones() {
        assert_eq!(seg("\u{2764}\u{FE0F}"), vec![("\u{2764}\u{FE0F}".into(), 2)]);
        assert_eq!(seg("\u{1F600}\u{FE0E}"), vec![("\u{1F600}\u{FE0E}".into(), 1)]);
        assert_eq!(seg("\u{1F1ED}\u{1F1FA}\u{1F1E9}"), vec![("\u{1F1ED}\u{1F1FA}".into(), 2), ("\u{1F1E9}".into(), 2)]);
        assert_eq!(seg("\u{1F468}\u{200D}\u{1F469}"), vec![("\u{1F468}\u{200D}\u{1F469}".into(), 2)]);
        assert_eq!(seg("\u{1F44D}\u{1F3FD}"), vec![("\u{1F44D}\u{1F3FD}".into(), 2)]);
        assert_eq!(seg("\u{1F3FD}"), vec![("\u{1F3FD}".into(), 0)]);
        assert_eq!(char_width(&mut Fake, '\u{200D}'), 0);
        assert_eq!(char_width(&mut Fake, '漢'), 2);
        for c in ["\u{200D}", "\u{FE0F}", "\u{1F3FD}", "\u{1F1ED}", "\u{301}", "漢", "é"] {
            assert_eq!(str_width(&mut Fake, c), str_info(&mut Fake, c).0, "{c:?}");
        }
    }
}

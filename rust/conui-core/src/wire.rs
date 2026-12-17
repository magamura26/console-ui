//! Pieces of the current lean wire (`console_ui/screen.py`): cursor moves,
//! attribute deltas, erase and REP forms. Byte-for-byte the Python rules.

use std::fmt::Write;

pub const BOLD: i64 = 1;
pub const DIM: i64 = 16;
const EDGE_TOP: i64 = 0x400;
const EDGE_BOTTOM: i64 = 0x800;
const UNDERLINE: i64 = 2;
/// Side edges are overlays, independent of ANSI state. Bottom and
/// underline share one SGR state even when a cell requests both.
pub const VISIBLE_ON_BLANK: i64 = 74 | EDGE_TOP | EDGE_BOTTOM;

fn sgr_attrs(at: i64) -> i64 {
    if at & EDGE_BOTTOM != 0 { (at & !EDGE_BOTTOM) | UNDERLINE } else { at }
}

/// `_ATTR_SGR`: (flag, sequence) in emission order.
pub const ATTR_SGR: [(i64, &str); 8] = [
    (1, "\x1b[1m"),
    (2, "\x1b[4m"),
    (4, "\x1b[3m"),
    (8, "\x1b[7m"),
    (16, "\x1b[2m"),
    (32, "\x1b[5m"),
    (64, "\x1b[9m"),
    (EDGE_TOP, "\x1b[53m"),
];

/// `_ATTR_PARAM`: (flag, set, clear).
const ATTR_PARAM: [(i64, &str, &str); 8] = [
    (1, "1", "22"),
    (2, "4", "24"),
    (4, "3", "23"),
    (8, "7", "27"),
    (16, "2", "22"),
    (32, "5", "25"),
    (64, "9", "29"),
    (EDGE_TOP, "53", "55"),
];

/// `_attr_params(cat, at)`.
pub fn attr_params(cat: i64, at: i64) -> String {
    let (cat, at) = (sgr_attrs(cat), sgr_attrs(at));
    let off = cat & !at;
    let mut on = at & !cat;
    if off & (BOLD | DIM) != 0 {
        on |= at & (BOLD | DIM);
    }
    let mut ps: Vec<&str> = Vec::new();
    for (flag, _set, clear) in ATTR_PARAM {
        if off & flag != 0 && !ps.contains(&clear) {
            ps.push(clear);
        }
    }
    for (flag, set, _clear) in ATTR_PARAM {
        if on & flag != 0 {
            ps.push(set);
        }
    }
    ps.join(";")
}

/// Append the full-SGR attribute codes of `at` (the tail of `sgr_new`).
pub fn push_attr_sgr(out: &mut String, at: i64) {
    if at != 0 {
        let at = sgr_attrs(at);
        for (flag, code) in ATTR_SGR {
            if at & flag != 0 {
                out.push_str(code);
            }
        }
    }
}

/// `_move(fx, fy, tx, ty)`; `from` None is the unknown position.
pub fn push_move(out: &mut String, from: Option<(i64, i64)>, tx: i64, ty: i64) {
    let mut cup = String::new();
    if tx != 0 {
        let _ = write!(cup, "\x1b[{};{}H", ty + 1, tx + 1);
    } else if ty != 0 {
        let _ = write!(cup, "\x1b[{}H", ty + 1);
    } else {
        cup.push_str("\x1b[H");
    }
    let Some((fx, fy)) = from else {
        out.push_str(&cup);
        return;
    };
    let mut rel = String::new();
    if fy != ty {
        if ty != 0 {
            let _ = write!(rel, "\x1b[{}d", ty + 1);
        } else {
            rel.push_str("\x1b[d");
        }
    }
    let d = tx - fx;
    if d > 0 {
        if d == 1 {
            rel.push_str("\x1b[C");
        } else {
            let _ = write!(rel, "\x1b[{}C", d);
        }
    } else if d < 0 {
        let cub = if d == -1 { "\x1b[D".to_string() } else { format!("\x1b[{}D", -d) };
        let cha = if tx != 0 { format!("\x1b[{}G", tx + 1) } else { "\x1b[G".to_string() };
        rel.push_str(if cha.len() < cub.len() { &cha } else { &cub });
    }
    out.push_str(if rel.len() < cup.len() { &rel } else { &cup });
}

/// `"\x1b[%d;%dH"` (absolute CUP with both parameters, as the renderer
/// writes it inline).
pub fn push_cup(out: &mut String, x: i64, y: i64) {
    let _ = write!(out, "\x1b[{};{}H", y + 1, x + 1);
}

/// `_CUF[d]` / `"\x1b[%dC"`.
pub fn push_cuf(out: &mut String, d: i64) {
    match d {
        0 => {}
        1 => out.push_str("\x1b[C"),
        _ => {
            let _ = write!(out, "\x1b[{}C", d);
        }
    }
}

/// `_ech_cuf(n)`.
pub fn push_ech_cuf(out: &mut String, n: usize) {
    let seq = format!("\x1b[{}X\x1b[{}C", n, n);
    if seq.len() < n {
        out.push_str(&seq);
    } else {
        out.extend(std::iter::repeat_n(' ', n));
    }
}

/// The character after byte `e` of `s` has no width and is >= U+0300 (a
/// combining mark: the blank or glyph before it is its base).
fn mark_follows(s: &str, e: usize, cw: &mut impl FnMut(char) -> u8) -> bool {
    match s[e..].chars().next() {
        Some(c) => c >= '\u{300}' && cw(c) == 0,
        None => false,
    }
}

/// `_ERASE_RE.sub(_erase_sub, t)`: every stretch of 8 or more blanks.
pub fn erase_mid(t: &str, cw: &mut impl FnMut(char) -> u8) -> String {
    let b = t.as_bytes();
    let mut out = String::with_capacity(t.len());
    let mut i = 0;
    let mut last = 0;
    while i < b.len() {
        if b[i] == b' ' {
            let a = i;
            while i < b.len() && b[i] == b' ' {
                i += 1;
            }
            let n = i - a;
            if n >= 8 {
                out.push_str(&t[last..a]);
                if mark_follows(t, i, cw) {
                    push_ech_cuf(&mut out, n - 1);
                    out.push(' ');
                } else {
                    push_ech_cuf(&mut out, n);
                }
                last = i;
            }
        } else {
            i += 1;
        }
    }
    out.push_str(&t[last..]);
    out
}

/// `_erase_end(t, edge, mid)` -> (text, back).
pub fn erase_end(t: &str, edge: bool, mid: bool, cw: &mut impl FnMut(char) -> u8) -> (String, usize) {
    let head = t.trim_end_matches(' ');
    let back = t.len() - head.len();
    let (head, tail, back) = if back >= 8 {
        (head, if edge { "\x1b[K".to_string() } else { format!("\x1b[{}X", back) }, back)
    } else {
        (t, String::new(), 0)
    };
    let mut h = if mid && head.contains("        ") { erase_mid(head, cw) } else { head.to_string() };
    h.push_str(&tail);
    (h, back)
}

/// `_REP_RE.sub(_rep_cells, t)`: runs of 5 or more of one code point.
pub fn rep_cells(t: &str, cw: &mut impl FnMut(char) -> u8) -> String {
    let chars: Vec<(usize, char)> = t.char_indices().collect();
    let mut out = String::with_capacity(t.len());
    let mut k = 0;
    while k < chars.len() {
        let (a, g) = chars[k];
        let mut j = k + 1;
        while j < chars.len() && chars[j].1 == g {
            j += 1;
        }
        let count = j - k;
        if count < 5 {
            out.push(g);
            k += 1;
            continue;
        }
        let e = if j < chars.len() { chars[j].0 } else { t.len() };
        if !(g.is_ascii() || cw(g) == 1) {
            out.push_str(&t[a..e]);
        } else if mark_follows(t, e, cw) {
            if count < 6 {
                out.push_str(&t[a..e]);
            } else {
                out.push(g);
                let _ = write!(out, "\x1b[{}b", count - 2);
                out.push(g);
            }
        } else {
            out.push(g);
            let _ = write!(out, "\x1b[{}b", count - 1);
        }
        k = j;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cw(c: char) -> u8 {
        if ('\u{300}'..='\u{36f}').contains(&c) { 0 } else if c == '漢' { 2 } else { 1 }
    }

    fn mv(from: Option<(i64, i64)>, tx: i64, ty: i64) -> String {
        let mut s = String::new();
        push_move(&mut s, from, tx, ty);
        s
    }

    #[test]
    fn moves() {
        assert_eq!(mv(None, 0, 0), "\x1b[H");
        assert_eq!(mv(None, 0, 6), "\x1b[7H");
        assert_eq!(mv(None, 4, 6), "\x1b[7;5H");
        assert_eq!(mv(Some((3, 6)), 3, 6), "");
        assert_eq!(mv(Some((3, 6)), 4, 6), "\x1b[C");
        assert_eq!(mv(Some((3, 6)), 13, 6), "\x1b[10C");
        assert_eq!(mv(Some((9, 6)), 1, 6), "\x1b[8D");
        assert_eq!(mv(Some((3, 2)), 3, 6), "\x1b[7d");
    }

    #[test]
    fn attr_deltas() {
        assert_eq!(attr_params(0, 1), "1");
        assert_eq!(attr_params(1, 0), "22");
        assert_eq!(attr_params(17, 16), "22;2");
        assert_eq!(attr_params(2 | 8, 64), "24;27;9");
        assert_eq!(attr_params(EDGE_TOP, EDGE_BOTTOM), "55;4");
        assert_eq!(attr_params(EDGE_BOTTOM | UNDERLINE, UNDERLINE), "");
        assert_eq!(attr_params(EDGE_BOTTOM, 0), "24");
    }

    #[test]
    fn erase_forms() {
        let mut f = cw;
        let sp = " ".repeat(20);
        assert_eq!(erase_mid(&format!("a{sp}b"), &mut f), "a\x1b[20X\x1b[20Cb");
        assert_eq!(erase_mid("a          b", &mut f), "a          b");
        assert_eq!(erase_mid(&format!("a{sp}\u{301}b"), &mut f), "a\x1b[19X\x1b[19C \u{301}b");
        assert_eq!(erase_end(&format!("ab{sp}"), true, false, &mut f), ("ab\x1b[K".to_string(), 20));
        assert_eq!(erase_end(&format!("ab{sp}"), false, false, &mut f), ("ab\x1b[20X".to_string(), 20));
        assert_eq!(erase_end("ab   ", false, false, &mut f), ("ab   ".to_string(), 0));
    }

    #[test]
    fn rep_forms() {
        let mut f = cw;
        assert_eq!(rep_cells("xaaaaay", &mut f), "xa\x1b[4by");
        assert_eq!(rep_cells("aaaa", &mut f), "aaaa");
        assert_eq!(rep_cells("aaaaa\u{301}", &mut f), "aaaaa\u{301}");
        assert_eq!(rep_cells("aaaaaa\u{301}", &mut f), "a\x1b[4ba\u{301}");
        assert_eq!(rep_cells("漢漢漢漢漢", &mut f), "漢漢漢漢漢");
    }
}

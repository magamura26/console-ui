//! The terminal emulator of `console_ui/vt.py` with native storage: the
//! Rust twin of `console_ui.vt.Vt` (conmux plan, U5.1).
//!
//! Python is the reference. This is a port of its paths, not a second
//! design: the parser (`parser.rs`) has the same fast path and the same
//! state machine, the text paths (`emu.rs`) the same run, cluster and bulk
//! paths with the same entry conditions, the history (`history.rs`) the
//! same tiers, limits and block format. Where the Python code has a cache
//! that can be seen from outside (the SGR cache, the erase-style cache) the
//! cache is here too.
//!
//! Storage. A cell is a `u32` glyph and a `u32` style id, kept as two
//! vectors per row. A glyph is `CONT` (the second half of a wide glyph, the
//! `""` of the Python rows), one code point, or `CLUSTER | index` into the
//! pane's table of longer clusters. Text is code points (`u32`) everywhere,
//! so a lone surrogate from a Python `str` passes through as it does there.
//!
//! What the emulator cannot do alone comes from a `Host`: the Unicode
//! properties of a code point (Python's `unicodedata`, so no width table
//! lives here), zlib, base64 and the spill hook.

mod csi;
mod emu;
mod history;
mod parser;
#[cfg(test)]
mod tests;

pub use emu::{Last, Pend, Saved, Vt};
pub use history::{block_info, decode_block, pack_block, Decoded, Stats, Warm, WrapDump};
pub use parser::{params, subparams};

use std::collections::HashMap;

pub const COLOR_INDEX: u32 = 0x0100_0000;
pub const COLOR_RGB: u32 = 0x0200_0000;

pub const BOLD: u32 = 1;
pub const UNDERLINE: u32 = 2;
pub const ITALIC: u32 = 4;
pub const REVERSE: u32 = 8;
pub const DIM: u32 = 16;
pub const BLINK: u32 = 32;
pub const STRIKE: u32 = 64;
pub const HIDDEN: u32 = 0x80;
pub const UNDERLINE2: u32 = 0x100;
pub const UNDERCURL: u32 = 0x200;
pub const OVERLINE: u32 = 0x400;
const UNDER: u32 = UNDERLINE | UNDERLINE2 | UNDERCURL;

pub const MAX_COLS: usize = 4096;
pub const MAX_ROWS: usize = 4096;
pub const MAX_CELLS: usize = 1 << 20;
pub const MAX_STYLES: usize = 1 << 20;
pub const MAX_LINKS: usize = 1 << 16;
pub const MAX_URL: usize = 8192;
/// The URL text the link table holds at most, counted as four bytes a code
/// point; over it a new URL is no link (id 0), as over `MAX_LINKS`.
pub const MAX_LINK_BYTES: usize = 4 << 20;
/// Code points one cell holds at most (a base character with its marks, a
/// ZWJ sequence, a flag); what does not fit is dropped (`segments`).
pub const MAX_CLUSTER: usize = 32;
pub const STYLE_LIMIT: usize = 16384;
/// History blocks the compress hook may hold at a time; the next one is
/// compressed inside `feed`.
pub const PENDING_MAX: usize = 8;

/// Cell separator of a warm row whose cells are not one code point each.
pub const SEP: u32 = 0x1f;
const ZWJ: u32 = 0x200D;

/// A style: fg, bg, attributes, underline colour, link id.
pub type Style = [u32; 5];
pub type Glyph = u32;
/// The second cell of a wide glyph (`""` in a Python row).
pub const CONT: Glyph = 0;
pub const BLANK: Glyph = 0x20;
/// Tag of a glyph that is an index into the cluster table.
pub const CLUSTER: Glyph = 0x8000_0000;

/// What the emulator asks of its surroundings.
pub trait Host {
    /// Unicode properties of a code point as Python's `unicodedata` gives
    /// them: bit 0 a non-zero combining class, bit 1 East Asian width W or F.
    fn props(&mut self, cp: u32) -> u8;
    /// A zlib stream (level 1) of `raw`.
    fn deflate(&mut self, raw: &[u8]) -> Vec<u8>;
    /// The first `max` bytes a zlib stream unpacks to, and whether that
    /// was the whole stream with nothing after it.
    fn inflate(&mut self, z: &[u8], max: usize) -> Result<(Vec<u8>, bool), String>;
    /// `base64.b64decode(text, validate=True)`; None when it is not base64.
    fn b64decode(&mut self, text: &[u32]) -> Option<Vec<u8>>;
    /// An OSC number with characters that are not ASCII: `Some(n)` when
    /// Python's `str.isdigit` and `int` take it, else None.
    fn digits(&mut self, text: &[u32]) -> Option<u64>;
    /// A block leaves the memory. False when the hook failed.
    fn spill(&mut self, first: i64, rows: u32, block: &[u8]) -> bool;
    /// A raw block to compress elsewhere; the answer comes back through
    /// `Vt::compressed`. `pending`: the tokens that are out, this one
    /// included. False when the hook failed.
    fn compress_out(&mut self, token: u64, block: &[u8], pending: &[u64]) -> bool;
    /// The answers the hook gave before it returned (it cannot reach the
    /// emulator while the emulator is calling it): `(token, block)`.
    fn answers(&mut self) -> Vec<(u64, Option<Vec<u8>>)>;
}

/// One row of a grid: glyphs, style ids, generation of the last write.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Row {
    pub g: Vec<Glyph>,
    pub s: Vec<u32>,
    pub gen: i64,
}

/// The table of clusters longer than one code point.
#[derive(Default)]
pub struct Interner {
    list: Vec<Box<[u32]>>,
    map: HashMap<Box<[u32]>, u32>,
}

impl Interner {
    pub fn len(&self) -> usize {
        self.list.len()
    }
    pub fn is_empty(&self) -> bool {
        self.list.is_empty()
    }
    /// The glyph of a cell's text.
    pub fn glyph(&mut self, t: &[u32]) -> Glyph {
        match t.len() {
            0 => CONT,
            1 => t[0],
            _ => {
                if let Some(&i) = self.map.get(t) {
                    return CLUSTER | i;
                }
                let i = self.list.len() as u32;
                let b: Box<[u32]> = t.into();
                self.list.push(b.clone());
                self.map.insert(b, i);
                CLUSTER | i
            }
        }
    }
    /// The code points of a glyph, appended to `out`.
    pub fn push_text(&self, g: Glyph, out: &mut Vec<u32>) {
        if g & CLUSTER != 0 {
            out.extend_from_slice(&self.list[(g & !CLUSTER) as usize]);
        } else if g != CONT {
            out.push(g);
        }
    }
    pub fn text(&self, g: Glyph) -> Vec<u32> {
        let mut v = Vec::new();
        self.push_text(g, &mut v);
        v
    }
    pub fn cluster(&self, g: Glyph) -> &[u32] {
        &self.list[(g & !CLUSTER) as usize]
    }
    fn last_cp(&self, g: Glyph) -> u32 {
        if g & CLUSTER != 0 {
            *self.list[(g & !CLUSTER) as usize].last().unwrap()
        } else {
            g
        }
    }
}

/// The modes of a pane: the fields of `console_ui.vt.Modes`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Modes {
    pub decckm: bool,
    pub keypad: bool,
    pub bracketed_paste: bool,
    pub mouse_mode: u32,
    pub mouse_sgr: bool,
    pub focus_events: bool,
    pub kitty_flags: u32,
    pub mouse_utf8: bool,
    pub mouse_urxvt: bool,
    pub alt_scroll: bool,
    pub sync: bool,
    pub reverse_screen: bool,
    pub autowrap: bool,
    pub insert: bool,
    pub origin: bool,
    pub newline: bool,
    pub alt_screen: bool,
    pub cursor_visible: bool,
    pub cursor_shape: u32,
    pub cursor_blink: bool,
}

impl Default for Modes {
    fn default() -> Self {
        Modes {
            decckm: false,
            keypad: false,
            bracketed_paste: false,
            mouse_mode: 0,
            mouse_sgr: false,
            focus_events: false,
            kitty_flags: 0,
            mouse_utf8: false,
            mouse_urxvt: false,
            alt_scroll: false,
            sync: false,
            reverse_screen: false,
            autowrap: true,
            insert: false,
            origin: false,
            newline: false,
            alt_screen: false,
            cursor_visible: true,
            cursor_shape: 0,
            cursor_blink: false,
        }
    }
}

// ---- character classes (what the patterns of vt.py are made of) -----------

#[inline]
fn is_print(c: u32) -> bool {
    (0x20..=0x7e).contains(&c)
}

#[inline]
fn is_ri(c: u32) -> bool {
    (0x1F1E6..=0x1F1FF).contains(&c)
}

#[inline]
fn is_skin(c: u32) -> bool {
    (0x1F3FB..=0x1F3FF).contains(&c)
}

#[inline]
fn is_special(c: u32) -> bool {
    c == ZWJ || c == 0xFE0F || c == 0xFE0E
}

#[inline]
fn props(h: &mut dyn Host, c: u32) -> u8 {
    if c < 0x80 || (0xD800..=0xDFFF).contains(&c) || c > 0x10FFFF {
        0
    } else {
        h.props(c)
    }
}

/// The class of a code point in `width_classes()` of vt.py.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Cl {
    None,
    /// narrow, BMP
    N,
    /// narrow, plane 1
    N2,
    W,
    M,
}

fn class(h: &mut dyn Host, c: u32) -> Cl {
    if !(0xA0..=0x1FFFF).contains(&c) || (0xD800..=0xDFFF).contains(&c) {
        return Cl::None;
    }
    if is_special(c) || is_skin(c) || is_ri(c) {
        return Cl::None;
    }
    let p = h.props(c);
    if p & 1 != 0 {
        Cl::M
    } else if p & 2 != 0 {
        Cl::W
    } else if c < 0x10000 {
        Cl::N
    } else {
        Cl::N2
    }
}

/// `screen._char_width`.
fn char_width(h: &mut dyn Host, c: u32) -> u8 {
    if is_special(c) || is_skin(c) {
        return 0;
    }
    let p = props(h, c);
    if p & 1 != 0 {
        0
    } else if p & 2 != 0 {
        2
    } else {
        1
    }
}

/// `_str_info(c) == (1, True)` for one code point: a narrow cell on its
/// own that joins nothing.
fn narrow_cp(h: &mut dyn Host, c: u32) -> bool {
    if is_special(c) || is_skin(c) || is_ri(c) {
        return false;
    }
    props(h, c) == 0
}

/// `_wide1`: alone a glyph two columns wide that nothing later joins.
fn wide_cp(h: &mut dyn Host, c: u32) -> bool {
    if is_special(c) || is_skin(c) || is_ri(c) {
        return false;
    }
    let p = props(h, c);
    p & 1 == 0 && p & 2 != 0
}

fn emoji_text_base(o: u32) -> bool {
    (0x2600..=0x27BF).contains(&o)
        || (0x2B00..=0x2BFF).contains(&o)
        || (0x1F000..=0x1F6FF).contains(&o)
        || (0x1F900..=0x1F9FF).contains(&o)
}

/// `_segments` of vt.py (`screen.segments` held to the cell limit) over
/// code points: `(start, end, width)` per cluster, none longer than
/// `MAX_CLUSTER`. A cluster that is full takes nothing more: a mark, a
/// joiner, a selector or a skin tone that comes then is dropped (it is in
/// no cluster's span), and a character that would have joined it (after a
/// ZWJ, or as the second regional indicator) is a cluster of its own.
fn segments(h: &mut dyn Host, s: &[u32]) -> Vec<(usize, usize, u8)> {
    // (a cluster that is not full has dropped nothing, so the code point
    // that joins it is the one after its end: the span stays one slice)
    #[inline]
    fn room(c: &(usize, usize, u8)) -> bool {
        c.1 - c.0 < MAX_CLUSTER
    }
    let mut out: Vec<(usize, usize, u8)> = Vec::new();
    let mut zwj = false;
    let mut ri = false;
    for (i, &o) in s.iter().enumerate() {
        let e = i + 1;
        if o == ZWJ {
            if let Some(last) = out.last_mut() {
                if room(last) {
                    last.1 = e;
                    zwj = true;
                }
            }
            continue;
        }
        if zwj {
            zwj = false;
            let last = out.last_mut().unwrap();
            if room(last) {
                last.1 = e;
                continue;
            }
            // no room: it is what it would be without the joiner
        }
        if o == 0xFE0F {
            if let Some(last) = out.last_mut() {
                if room(last) {
                    last.1 = e;
                    if last.2 == 1 && emoji_text_base(s[last.0]) {
                        last.2 = 2;
                    }
                }
            }
            continue;
        }
        if o == 0xFE0E {
            if let Some(last) = out.last_mut() {
                if room(last) {
                    last.1 = e;
                    if last.2 == 2 {
                        last.2 = 1;
                    }
                }
            }
            continue;
        }
        if is_skin(o) {
            match out.last_mut() {
                Some(last) => {
                    if room(last) {
                        last.1 = e;
                    }
                }
                None => out.push((i, e, 0)),
            }
            continue;
        }
        if is_ri(o) {
            if ri && room(out.last().unwrap()) {
                out.last_mut().unwrap().1 = e;
                ri = false;
            } else {
                out.push((i, e, 2));
                ri = true;
            }
            continue;
        }
        ri = false;
        let p = props(h, o);
        if p & 1 != 0 {
            match out.last_mut() {
                Some(last) => {
                    if room(last) {
                        last.1 = e;
                    }
                }
                None => out.push((i, e, 0)),
            }
            continue;
        }
        out.push((i, e, if p & 2 != 0 { 2 } else { 1 }));
    }
    out
}

/// DEC special graphics: what `ESC ( 0` makes of 0x5f-0x7e.
const DEC_GRAPHICS: [u32; 32] = [
    0x20, 0x25C6, 0x2592, 0x2409, 0x240C, 0x240D, 0x240A, 0xB0, 0xB1, 0x2424, 0x240B, 0x2518, 0x2510, 0x250C, 0x2514,
    0x253C, 0x23BA, 0x23BB, 0x2500, 0x23BC, 0x23BD, 0x251C, 0x2524, 0x2534, 0x252C, 0x2502, 0x2264, 0x2265, 0x3C0,
    0x2260, 0xA3, 0xB7,
];

#[inline]
fn dec_graphic(c: u32) -> u32 {
    if (0x5f..=0x7e).contains(&c) {
        DEC_GRAPHICS[(c - 0x5f) as usize]
    } else {
        c
    }
}

/// UTF-8 of code points, a surrogate as three bytes (Python's
/// `surrogatepass`).
pub fn utf8_push(out: &mut Vec<u8>, c: u32) {
    if c < 0x80 {
        out.push(c as u8);
    } else if c < 0x800 {
        out.push(0xC0 | (c >> 6) as u8);
        out.push(0x80 | (c & 0x3F) as u8);
    } else if c < 0x10000 {
        out.push(0xE0 | (c >> 12) as u8);
        out.push(0x80 | ((c >> 6) & 0x3F) as u8);
        out.push(0x80 | (c & 0x3F) as u8);
    } else {
        out.push(0xF0 | (c >> 18) as u8);
        out.push(0x80 | ((c >> 12) & 0x3F) as u8);
        out.push(0x80 | ((c >> 6) & 0x3F) as u8);
        out.push(0x80 | (c & 0x3F) as u8);
    }
}

pub fn utf8_of(s: &[u32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len());
    for &c in s {
        utf8_push(&mut out, c);
    }
    out
}

/// The code points of UTF-8 written by `utf8_push` (surrogates allowed).
/// None when the bytes are not that.
pub fn utf8_cps(b: &[u8]) -> Option<Vec<u32>> {
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    let n = b.len();
    while i < n {
        let c = b[i];
        if c < 0x80 {
            out.push(c as u32);
            i += 1;
            continue;
        }
        let (k, min, mut v) = if c & 0xE0 == 0xC0 {
            (1, 0x80, (c & 0x1F) as u32)
        } else if c & 0xF0 == 0xE0 {
            (2, 0x800, (c & 0x0F) as u32)
        } else if c & 0xF8 == 0xF0 {
            (3, 0x10000, (c & 0x07) as u32)
        } else {
            return None;
        };
        for j in 1..=k {
            let d = *b.get(i + j)?;
            if d & 0xC0 != 0x80 {
                return None;
            }
            v = (v << 6) | (d & 0x3F) as u32;
        }
        if v < min || v > 0x10FFFF {
            return None;
        }
        out.push(v);
        i += k + 1;
    }
    Some(out)
}

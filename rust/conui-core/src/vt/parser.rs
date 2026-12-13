//! The byte-stream parser: `console_ui/vt_parser.py`.
//!
//! Two paths give the same events, as there: `tok` takes one complete
//! sequence in ground state (the regular expression `_TOK`), `Vt::slow` is
//! the DEC ANSI state machine for everything else. They are kept apart
//! because they are not the same to the last character: the fast path hands
//! on the parameter characters as they were written, the state machine in
//! canonical form, and the text of an unknown sequence in `unknown_log`
//! shows which one it was.

use super::emu::Vt;
use super::Host;

pub const MAX_PARAMS: usize = 32;
pub const MAX_VALUE: u32 = 65535;
pub const MAX_STRING: usize = 4096;
pub const MAX_OSC52: usize = 100 * 1024;
pub const MAX_INTER: usize = 2;

pub const GROUND: u8 = 0;
pub const ESCAPE: u8 = 1;
pub const ESC_INTER: u8 = 2;
pub const CSI_ENTRY: u8 = 3;
pub const CSI_PARAM: u8 = 4;
pub const CSI_INTER: u8 = 5;
pub const CSI_IGNORE: u8 = 6;
pub const DCS_ENTRY: u8 = 7;
pub const DCS_PARAM: u8 = 8;
pub const DCS_INTER: u8 = 9;
pub const DCS_PASS: u8 = 10;
pub const DCS_IGNORE: u8 = 11;
pub const OSC_STRING: u8 = 12;
pub const SPA_STRING: u8 = 13;

/// The numbers of a parameter string: at most 32, each at most 65 535.
#[derive(Clone, Copy)]
pub struct Params {
    v: [u32; MAX_PARAMS],
    n: usize,
}

impl std::ops::Deref for Params {
    type Target = [u32];
    fn deref(&self) -> &[u32] {
        &self.v[..self.n]
    }
}

fn number(part: &[u8]) -> u32 {
    // digits only; leading zeros do not count towards the length
    let mut v: u32 = 0;
    for &d in part {
        v = v * 10 + (d.wrapping_sub(b'0')) as u32;
        if v > MAX_VALUE {
            return MAX_VALUE;
        }
    }
    v
}

fn skip_marker(p: &[u8]) -> &[u8] {
    match p.first() {
        Some(b'<') | Some(b'=') | Some(b'>') | Some(b'?') => &p[1..],
        _ => p,
    }
}

/// `vt_parser.params`: never empty, `""` is `[0]`.
pub fn params(p: &[u8]) -> Params {
    let q = skip_marker(p);
    let mut out = Params { v: [0; MAX_PARAMS], n: 0 };
    for part in q.split(|&c| c == b';' || c == b':') {
        if out.n >= MAX_PARAMS {
            break;
        }
        out.v[out.n] = number(part);
        out.n += 1;
    }
    out
}

/// `vt_parser.subparams`: one group per `;`, its numbers split at `:`; 32
/// numbers in all.
pub fn subparams(p: &[u8]) -> Vec<Vec<u32>> {
    let q = skip_marker(p);
    let mut out = Vec::new();
    let mut left = MAX_PARAMS;
    for part in q.split(|&c| c == b';') {
        if left == 0 {
            break;
        }
        let mut sub = Vec::new();
        for x in part.split(|&c| c == b':') {
            if left == 0 {
                break;
            }
            left -= 1;
            sub.push(number(x));
        }
        out.push(sub);
    }
    out
}

/// The state of the parser between two chunks.
pub struct Parser {
    pub st: u8,
    /// bytes of a UTF-8 character cut by the end of a chunk
    pend: [u8; 4],
    npend: usize,
    pub pbuf: Vec<u8>,
    pnum: usize,
    pdig: i32,
    pub ibuf: Vec<u8>,
    fin: u8,
    pub sbuf: Vec<u32>,
    scap: usize,
    scut: bool,
}

impl Default for Parser {
    fn default() -> Self {
        Parser {
            st: GROUND,
            pend: [0; 4],
            npend: 0,
            pbuf: Vec::new(),
            pnum: 0,
            pdig: 0,
            ibuf: Vec::new(),
            fin: 0,
            sbuf: Vec::new(),
            scap: MAX_STRING,
            scut: false,
        }
    }
}

#[inline]
fn cont(b: u8) -> bool {
    b & 0xC0 == 0x80
}

impl Parser {
    /// Python's incremental UTF-8 decoder with `errors="replace"`: the
    /// code points of `data` after what the last call left over; a
    /// character cut by the end stays for the next call.
    pub fn decode(&mut self, data: &[u8], out: &mut Vec<u32>) {
        if self.npend == 0 {
            // the common case: ASCII to the end
            let k = data.iter().position(|&b| b >= 0x80).unwrap_or(data.len());
            out.extend(data[..k].iter().map(|&b| b as u32));
            if k < data.len() {
                self.decode_from(&data[k..], out);
            }
            return;
        }
        let mut all = Vec::with_capacity(self.npend + data.len());
        all.extend_from_slice(&self.pend[..self.npend]);
        all.extend_from_slice(data);
        self.npend = 0;
        self.decode_from(&all, out);
    }

    fn decode_from(&mut self, s: &[u8], out: &mut Vec<u32>) {
        let n = s.len();
        let mut i = 0;
        const BAD: u32 = 0xFFFD;
        while i < n {
            let ch = s[i];
            if ch < 0x80 {
                out.push(ch as u32);
                i += 1;
                continue;
            }
            let left = n - i;
            if ch < 0xE0 {
                if ch < 0xC2 {
                    out.push(BAD);
                    i += 1;
                    continue;
                }
                if left < 2 {
                    break;
                }
                if !cont(s[i + 1]) {
                    out.push(BAD);
                    i += 1;
                    continue;
                }
                out.push(((ch as u32 & 0x1F) << 6) | (s[i + 1] as u32 & 0x3F));
                i += 2;
                continue;
            }
            if ch < 0xF0 {
                if left < 2 {
                    break;
                }
                let c2 = s[i + 1];
                if !cont(c2) || (if c2 < 0xA0 { ch == 0xE0 } else { ch == 0xED }) {
                    if ch == 0xED && left == 2 && cont(c2) {
                        // CPython keeps a surrogate cut by the end of the
                        // chunk: it is an error only when the rest is there
                        break;
                    }
                    out.push(BAD);
                    i += 1;
                    continue;
                }
                if left < 3 {
                    break;
                }
                if !cont(s[i + 2]) {
                    out.push(BAD);
                    i += 2;
                    continue;
                }
                out.push(((ch as u32 & 0x0F) << 12) | ((c2 as u32 & 0x3F) << 6) | (s[i + 2] as u32 & 0x3F));
                i += 3;
                continue;
            }
            if ch < 0xF5 {
                if left < 2 {
                    break;
                }
                let c2 = s[i + 1];
                if !cont(c2) || (if c2 < 0x90 { ch == 0xF0 } else { ch == 0xF4 }) {
                    out.push(BAD);
                    i += 1;
                    continue;
                }
                if left < 3 {
                    break;
                }
                if !cont(s[i + 2]) {
                    out.push(BAD);
                    i += 2;
                    continue;
                }
                if left < 4 {
                    break;
                }
                if !cont(s[i + 3]) {
                    out.push(BAD);
                    i += 3;
                    continue;
                }
                out.push(
                    ((ch as u32 & 0x07) << 18)
                        | ((c2 as u32 & 0x3F) << 12)
                        | ((s[i + 2] as u32 & 0x3F) << 6)
                        | (s[i + 3] as u32 & 0x3F),
                );
                i += 4;
                continue;
            }
            out.push(BAD);
            i += 1;
        }
        self.npend = n - i;
        self.pend[..self.npend].copy_from_slice(&s[i..]);
    }

    fn clear(&mut self) {
        self.pbuf.clear();
        self.pnum = 0;
        self.pdig = 0;
        self.ibuf.clear();
        self.fin = 0;
    }

    fn str_start(&mut self) {
        self.sbuf.clear();
        self.scap = MAX_STRING;
        self.scut = false;
    }

    fn str_put(&mut self, piece: &[u32]) {
        let mut piece = piece;
        let mut room = self.scap.saturating_sub(self.sbuf.len());
        if piece.len() > room {
            if self.scap == MAX_STRING && self.st == OSC_STRING {
                let mut head = [0u32; 3];
                let mut k = 0;
                for &c in self.sbuf.iter().chain(piece.iter()).take(3) {
                    head[k] = c;
                    k += 1;
                }
                if k == 3 && head == [0x35, 0x32, 0x3b] {
                    self.scap = MAX_OSC52;
                    room = self.scap - self.sbuf.len();
                }
            }
            if piece.len() > room {
                self.scut = true;
                if room == 0 {
                    return;
                }
                piece = &piece[..room];
            }
        }
        self.sbuf.extend_from_slice(piece);
    }

    /// One parameter character, kept canonical: no leading zeros, a value
    /// over 65 535 becomes 65535, nothing after the 32nd number.
    fn param(&mut self, c: u8) {
        if self.pnum >= MAX_PARAMS {
            return;
        }
        if c == b';' || c == b':' {
            self.pnum += 1;
            self.pdig = 0;
            if self.pnum < MAX_PARAMS {
                self.pbuf.push(c);
            }
            return;
        }
        let d = self.pdig;
        if d == 0 {
            self.pbuf.push(c);
            self.pdig = 1;
        } else if d < 0 {
        } else {
            let n = self.pbuf.len();
            if d == 1 && self.pbuf[n - 1] == b'0' {
                self.pbuf[n - 1] = c;
            } else if d < 5 {
                self.pbuf.push(c);
                self.pdig = d + 1;
                if d == 4 {
                    let n = self.pbuf.len();
                    let mut v = 0u32;
                    for &x in &self.pbuf[n - 5..] {
                        v = v * 10 + (x - b'0') as u32;
                    }
                    if v > MAX_VALUE {
                        self.pbuf.truncate(n - 5);
                        self.pbuf.extend_from_slice(b"65535");
                        self.pdig = -1;
                    }
                }
            } else {
                self.pbuf.truncate(n - 5);
                self.pbuf.extend_from_slice(b"65535");
                self.pdig = -1;
            }
        }
    }

    fn collect(&mut self, c: u8) {
        if self.ibuf.len() <= MAX_INTER {
            self.ibuf.push(c);
        }
    }
}

/// One complete token in ground state (`_TOK`).
pub enum Tok {
    /// parameters `a..pe`, intermediates `pe..ie`, the final at `ie`
    Csi { a: usize, pe: usize, ie: usize },
    /// a run of code points from U+00A0 up, to `end`
    Text { end: usize },
    C0,
    /// intermediates `a..ie`, the final at `ie`
    Esc { a: usize, ie: usize },
    /// body `a..be`, terminated by BEL or by ESC \; `end` after it
    Osc { a: usize, be: usize, bel: bool, end: usize },
}

/// The finals `_TOK` takes after ESC. Not `\\`: in the Python pattern the
/// backslash of `\x5c` escapes the character after it, so `ESC \\` (ST on
/// its own) goes through the state machine there, and so it does here.
#[inline]
fn esc_final(c: u32) -> bool {
    matches!(c, 0x30..=0x4f | 0x51..=0x57 | 0x59 | 0x5a | 0x60..=0x7e)
}

pub fn tok(s: &[u32], pos: usize) -> Option<Tok> {
    let n = s.len();
    let c = s[pos];
    if c == 0x1b {
        if pos + 1 < n && s[pos + 1] == 0x5b {
            let a = pos + 2;
            let mut i = a;
            if i < n && (0x3c..=0x3f).contains(&s[i]) {
                i += 1;
            }
            while i < n && (0x30..=0x3b).contains(&s[i]) {
                i += 1;
            }
            let pe = i;
            while i < n && (0x20..=0x2f).contains(&s[i]) {
                i += 1;
            }
            if i < n && (0x40..=0x7e).contains(&s[i]) {
                return Some(Tok::Csi { a, pe, ie: i });
            }
            return None;
        }
        let a = pos + 1;
        let mut i = a;
        while i < n && (0x20..=0x2f).contains(&s[i]) {
            i += 1;
        }
        if i < n && esc_final(s[i]) {
            return Some(Tok::Esc { a, ie: i });
        }
        if a < n && s[a] == 0x5d {
            let b = a + 1;
            let mut i = b;
            while i < n && ((0x20..=0x7e).contains(&s[i]) || s[i] >= 0xa0) {
                i += 1;
            }
            if i < n && s[i] == 0x07 {
                return Some(Tok::Osc { a: b, be: i, bel: true, end: i + 1 });
            }
            if i + 1 < n && s[i] == 0x1b && s[i + 1] == 0x5c {
                return Some(Tok::Osc { a: b, be: i, bel: false, end: i + 2 });
            }
        }
        return None;
    }
    if c >= 0xa0 {
        let mut i = pos + 1;
        while i < n && s[i] >= 0xa0 {
            i += 1;
        }
        return Some(Tok::Text { end: i });
    }
    if c < 0x20 || c == 0x7f {
        return Some(Tok::C0);
    }
    None
}

impl Vt {
    /// The state machine from `pos` until it is back in ground state or
    /// the input ends; returns the new position.
    pub(super) fn slow(&mut self, h: &mut dyn Host, s: &[u32], mut pos: usize) -> usize {
        let n = s.len();
        let mut st = self.p.st;
        while pos < n {
            let o = s[pos];
            if st >= DCS_PASS {
                if st == OSC_STRING {
                    let mut e = pos;
                    while e < n && ((0x20..=0x7e).contains(&s[e]) || s[e] >= 0xa0) {
                        e += 1;
                    }
                    if e > pos {
                        self.p.st = st;
                        self.p.str_put(&s[pos..e]);
                        pos = e;
                        continue;
                    }
                    if o == 0x07 || o == 0x9c || o == 0x1b {
                        let body = std::mem::take(&mut self.p.sbuf);
                        st = if o == 0x1b { ESCAPE } else { GROUND };
                        self.p.st = st;
                        if o == 0x1b {
                            self.p.clear();
                        }
                        let cut = self.p.scut;
                        self.osc(h, &body, o == 0x07, cut);
                        self.p.sbuf = body;
                        self.p.sbuf.clear();
                        pos += 1;
                        if st == GROUND {
                            return pos;
                        }
                        continue;
                    }
                } else if st == DCS_PASS {
                    let mut e = pos;
                    while e < n && (matches!(s[e], 0x00..=0x17 | 0x19 | 0x1c..=0x7e) || s[e] >= 0xa0) {
                        e += 1;
                    }
                    if e > pos {
                        self.p.st = st;
                        self.p.str_put(&s[pos..e]);
                        pos = e;
                        continue;
                    }
                    if o == 0x9c || o == 0x1b {
                        self.p.sbuf.clear();
                        let (p, inter, fin) = (self.p.pbuf.clone(), self.p.ibuf.clone(), self.p.fin);
                        st = if o == 0x1b { ESCAPE } else { GROUND };
                        self.p.st = st;
                        if o == 0x1b {
                            self.p.clear();
                        }
                        self.dcs(&p, &inter, fin);
                        pos += 1;
                        if st == GROUND {
                            return pos;
                        }
                        continue;
                    }
                } else {
                    let mut e = pos;
                    while e < n && !matches!(s[e], 0x18 | 0x1a | 0x1b | 0x80..=0x9f) {
                        e += 1;
                    }
                    if e > pos {
                        pos = e;
                        continue;
                    }
                    if o == 0x9c || o == 0x1b {
                        st = if o == 0x1b { ESCAPE } else { GROUND };
                        self.p.st = st;
                        if o == 0x1b {
                            self.p.clear();
                        }
                        pos += 1;
                        if st == GROUND {
                            return pos;
                        }
                        continue;
                    }
                }
                // left over: CAN, SUB, DEL, a C0 that a string ignores, a C1
                if o == 0x18 || o == 0x1a {
                    self.p.sbuf.clear();
                    self.p.st = GROUND;
                    return pos + 1;
                }
                if (0x80..=0x9f).contains(&o) {
                    // a C1 control ends the string; it is then read in ground
                    if st == OSC_STRING {
                        self.p.st = GROUND;
                        let body = std::mem::take(&mut self.p.sbuf);
                        let cut = self.p.scut;
                        self.osc(h, &body, false, cut);
                    } else if st == DCS_PASS {
                        self.p.st = GROUND;
                        self.p.sbuf.clear();
                        let (p, inter, fin) = (self.p.pbuf.clone(), self.p.ibuf.clone(), self.p.fin);
                        self.dcs(&p, &inter, fin);
                    }
                    st = GROUND;
                    continue;
                }
                pos += 1;
                continue;
            }
            // ---- anywhere ---------------------------------------------------
            if o == 0x1b {
                self.p.clear();
                st = ESCAPE;
                pos += 1;
                continue;
            }
            if o == 0x18 || o == 0x1a {
                self.p.st = GROUND;
                return pos + 1;
            }
            if o >= 0x80 {
                if o > 0x9f {
                    // text inside a sequence: the sequence is dropped
                    self.p.st = GROUND;
                    return pos;
                }
                pos += 1;
                match o {
                    0x9b => {
                        self.p.clear();
                        st = CSI_ENTRY;
                    }
                    0x90 => {
                        self.p.clear();
                        st = DCS_ENTRY;
                    }
                    0x9d => {
                        self.p.str_start();
                        st = OSC_STRING;
                    }
                    0x98 | 0x9e | 0x9f => st = SPA_STRING,
                    0x9c => {
                        self.p.st = GROUND;
                        return pos;
                    }
                    _ => {
                        self.p.st = GROUND;
                        self.c1(h, o);
                        return pos;
                    }
                }
                continue;
            }
            if st == GROUND {
                self.p.st = GROUND;
                return pos;
            }
            pos += 1;
            if o < 0x20 {
                if st < DCS_ENTRY {
                    self.p.st = st;
                    self.c0(h, o);
                    st = self.p.st;
                }
                continue;
            }
            if o == 0x7f {
                continue;
            }
            let c = o as u8;
            match st {
                ESCAPE => {
                    if o < 0x30 {
                        self.p.collect(c);
                        st = ESC_INTER;
                    } else if o == 0x5b {
                        st = CSI_ENTRY;
                    } else if o == 0x5d {
                        self.p.str_start();
                        st = OSC_STRING;
                    } else if o == 0x50 {
                        st = DCS_ENTRY;
                    } else if o == 0x58 || o == 0x5e || o == 0x5f {
                        st = SPA_STRING;
                    } else {
                        self.p.st = GROUND;
                        self.esc(h, &[], c);
                        return pos;
                    }
                }
                ESC_INTER => {
                    if o < 0x30 {
                        self.p.collect(c);
                    } else {
                        self.p.st = GROUND;
                        let inter = std::mem::take(&mut self.p.ibuf);
                        self.esc(h, &inter, c);
                        self.p.ibuf = inter;
                        return pos;
                    }
                }
                CSI_ENTRY | CSI_PARAM => {
                    if o >= 0x40 {
                        self.p.st = GROUND;
                        let p = std::mem::take(&mut self.p.pbuf);
                        self.csi(h, &p, &[], c);
                        self.p.pbuf = p;
                        return pos;
                    }
                    if o < 0x30 {
                        self.p.collect(c);
                        st = CSI_INTER;
                    } else if o <= 0x3b {
                        self.p.param(c);
                        st = CSI_PARAM;
                    } else if st == CSI_ENTRY {
                        self.p.pbuf.clear();
                        self.p.pbuf.push(c);
                        st = CSI_PARAM;
                    } else {
                        st = CSI_IGNORE;
                    }
                }
                CSI_INTER => {
                    if o >= 0x40 {
                        self.p.st = GROUND;
                        let p = std::mem::take(&mut self.p.pbuf);
                        let inter = std::mem::take(&mut self.p.ibuf);
                        self.csi(h, &p, &inter, c);
                        self.p.pbuf = p;
                        self.p.ibuf = inter;
                        return pos;
                    }
                    if o < 0x30 {
                        self.p.collect(c);
                    } else {
                        st = CSI_IGNORE;
                    }
                }
                CSI_IGNORE => {
                    if o >= 0x40 {
                        self.p.st = GROUND;
                        return pos;
                    }
                }
                DCS_ENTRY | DCS_PARAM => {
                    if o >= 0x40 {
                        self.p.fin = c;
                        self.p.str_start();
                        st = DCS_PASS;
                    } else if o < 0x30 {
                        self.p.collect(c);
                        st = DCS_INTER;
                    } else if o == 0x3a {
                        st = DCS_IGNORE;
                    } else if o <= 0x3b {
                        self.p.param(c);
                        st = DCS_PARAM;
                    } else if st == DCS_ENTRY {
                        self.p.pbuf.clear();
                        self.p.pbuf.push(c);
                        st = DCS_PARAM;
                    } else {
                        st = DCS_IGNORE;
                    }
                }
                DCS_INTER => {
                    if o >= 0x40 {
                        self.p.fin = c;
                        self.p.str_start();
                        st = DCS_PASS;
                    } else if o < 0x30 {
                        self.p.collect(c);
                    } else {
                        st = DCS_IGNORE;
                    }
                }
                _ => {}
            }
        }
        self.p.st = st;
        pos
    }
}

//! The emulator: state, `feed`, the text paths and the screen operations
//! of `console_ui/vt.py`, in the order they have there.

use std::collections::{BTreeMap, HashMap, VecDeque};

use super::history::{Block, Decoded, Warm};
use super::parser::{self, Parser, Tok, GROUND, MAX_OSC52, MAX_STRING};
use super::*;

const CR: u32 = 0x0d;
const LF: u32 = 0x0a;
const ESC: u32 = 0x1b;

/// What REP repeats: the last character of a run written as text (the
/// character set in force at REP time applies to it), or the last cell.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Last {
    None,
    Chr(u32),
    Cell(Glyph),
    Wide(Glyph),
}

/// A callback the feed collected: a reply, or an OSC 52 write
/// (selection, data).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Pend {
    Reply(Vec<u8>),
    Clip(Vec<u32>, Vec<u8>),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Saved {
    pub cx: usize,
    pub cy: usize,
    pub wrap: bool,
    pub sid: u32,
    pub origin: bool,
    pub g0: bool,
    pub g1: bool,
    pub gl: usize,
}

/// A multiply hasher for the small integer and byte keys of the caches.
#[derive(Default, Clone, Copy)]
pub struct Fx(u64);

impl std::hash::Hasher for Fx {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.0 = (self.0.rotate_left(5) ^ b as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
        }
    }
    fn write_u32(&mut self, n: u32) {
        self.0 = (self.0.rotate_left(5) ^ n as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
    fn write_usize(&mut self, n: usize) {
        self.0 = (self.0.rotate_left(5) ^ n as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
}
pub type FxMap<K, V> = HashMap<K, V, std::hash::BuildHasherDefault<Fx>>;

pub struct Vt {
    pub(super) p: Parser,
    pub cols: usize,
    pub rows: usize,
    pub gen: i64,
    pub top: i64,
    pub epoch: i64,
    pub modes: Modes,
    pub history_limit: i64,
    pub history_bytes: i64,
    pub warm_rows: i64,
    /// the callbacks that exist: without one, nothing is collected for it
    pub reply_on: bool,
    pub clip_on: bool,
    pub spill_on: bool,
    pub compress_on: bool,
    /// times the compress hook failed or answered with another block
    pub compress_errors: u64,
    /// blocks handed to the compress hook: (token, block uid)
    pub(super) hpend: Vec<(u64, u64)>,
    /// raw bytes of those blocks
    pub(super) hpb: usize,
    /// the last token given
    pub htok: u64,
    pub(super) hbusy: bool,
    pub pend: Vec<Pend>,
    pub title: Vec<u32>,
    pub cwd: Vec<u32>,
    pub marks: Vec<(i64, u32, Vec<u32>)>,
    /// marks ever added: `marks[0]` is number `marks_total - marks.len()`
    pub marks_total: u64,
    pub default_fg: [u8; 3],
    pub default_bg: [u8; 3],
    pub cursor_color: [u8; 3],
    pub(super) links_at: usize,
    pub spill_errors: u64,
    pub links: Vec<Vec<u32>>,
    pub(super) lids: HashMap<Vec<u32>, u32>,
    /// four times the code points of `links`: held to `MAX_LINK_BYTES`
    pub link_bytes: usize,
    pub unknown: u64,
    pub unknown_log: Vec<Vec<u32>>,
    /// entries ever added to the log (its first is number total - len)
    pub unknown_total: u64,
    pub styles: Vec<Style>,
    pub(super) sids: FxMap<Style, u32>,
    pub sid: u32,
    pub(super) sgrc: FxMap<Vec<u8>, u32>,
    pub(super) key: Vec<u8>,
    pub(super) compact_at: usize,
    pub(super) left: usize,
    pub(super) bmap: FxMap<u32, u32>,
    pub(super) g: i64,
    pub(super) misc: bool,
    pub main: VecDeque<Row>,
    pub alt: Option<VecDeque<Row>>,
    pub on_alt: bool,
    /// soft wraps: absolute line -> cells (main screen and warm tier)
    pub wm: BTreeMap<i64, u32>,
    /// the same for the alternate screen, by row
    pub wa: BTreeMap<i64, u32>,
    pub warm: VecDeque<Warm>,
    pub hfirst: i64,
    pub cold: VecDeque<Block>,
    pub cold_bytes: usize,
    pub nraw: usize,
    pub(super) hcache: Option<(u64, std::sync::Arc<Decoded>)>,
    pub(super) block_id: u64,
    pub(super) nb: usize,
    pub(super) hkeep: i64,
    pub hslack: i64,
    pub(super) hmax: i64,
    pub cx: usize,
    pub cy: usize,
    pub wrap: bool,
    pub rtop: usize,
    pub rbot: usize,
    pub awm: bool,
    pub irm: bool,
    pub origin: bool,
    pub lnm: bool,
    /// G0 and G1 are DEC special graphics
    pub gset: [bool; 2],
    pub gl: usize,
    pub(super) cmap: bool,
    pub tmode: bool,
    pub saved: [Option<Saved>; 2],
    pub tabs: Vec<usize>,
    pub last: Last,
    pub kitty: [Vec<u32>; 2],
    pub xtsave: BTreeMap<u32, bool>,
    pub hfull: bool,
    /// False sends every stretch through the run path
    pub bulk: bool,
    /// False sends text that is not ASCII through the cluster path only
    pub narrow: bool,
    pub bells: u64,
    pub clusters: Interner,
    pub(super) clusters_at: usize,
    buf: Vec<u32>,
    /// calls of the bulk paths (tests count them)
    pub bulk_calls: u64,
}

macro_rules! scr {
    ($s:expr) => {
        if $s.on_alt {
            $s.alt.as_mut().unwrap()
        } else {
            &mut $s.main
        }
    };
}
pub(super) use scr;

pub(super) fn size(cols: i64, rows: i64) -> (usize, usize) {
    let cols = cols.clamp(1, MAX_COLS as i64) as usize;
    let rows = rows.clamp(1, MAX_ROWS.min(MAX_CELLS / cols) as i64) as usize;
    (cols, rows)
}

#[inline]
fn count(s: &[u32], c: u32) -> usize {
    s.iter().filter(|&&x| x == c).count()
}

fn count_crlf(s: &[u32]) -> usize {
    s.windows(2).filter(|w| w[0] == CR && w[1] == LF).count()
}

/// The end of the stretch of printable ASCII, CR and LF at `pos`.
#[inline]
fn stretch_end(s: &[u32], pos: usize) -> usize {
    let mut e = pos;
    // (blocks first: a test without an early way out is done 4 or 8 at a time)
    while e + 32 <= s.len() {
        let all = s[e..e + 32].iter().fold(true, |a, &c| a & (is_print(c) | (c == CR) | (c == LF)));
        if !all {
            break;
        }
        e += 32;
    }
    while e < s.len() && (is_print(s[e]) || s[e] == CR || s[e] == LF) {
        e += 1;
    }
    e
}

/// What follows a run of text: an SGR sequence (kind 2, its parameters
/// `a..b`), CR LF (kind 3) or neither; and where that ends.
#[inline]
fn after(s: &[u32], e1: usize) -> (u8, usize, usize) {
    let n = s.len();
    if e1 + 1 < n {
        if s[e1] == ESC && s[e1 + 1] == 0x5b {
            let mut i = e1 + 2;
            while i < n && (0x30..=0x3b).contains(&s[i]) {
                i += 1;
            }
            if i < n && s[i] == 0x6d {
                return (2, i, i + 1);
            }
        } else if s[e1] == CR && s[e1 + 1] == LF {
            return (3, e1, e1 + 2);
        }
    }
    (0, e1, e1)
}

impl Vt {
    pub fn new(cols: i64, rows: i64, history_limit: i64, history_bytes: i64, warm_rows: i64) -> Vt {
        let (cols, rows) = size(cols, rows);
        let mut v = Vt {
            p: Parser::default(),
            cols,
            rows,
            gen: 0,
            top: 0,
            epoch: 0,
            modes: Modes::default(),
            history_limit: history_limit.max(0),
            history_bytes: history_bytes.max(0),
            warm_rows: warm_rows.max(0),
            reply_on: false,
            clip_on: false,
            spill_on: false,
            compress_on: false,
            compress_errors: 0,
            hpend: Vec::new(),
            hpb: 0,
            htok: 0,
            hbusy: false,
            pend: Vec::new(),
            title: Vec::new(),
            cwd: Vec::new(),
            marks: Vec::new(),
            marks_total: 0,
            default_fg: [229, 229, 229],
            default_bg: [0, 0, 0],
            cursor_color: [229, 229, 229],
            links_at: 4096,
            spill_errors: 0,
            links: vec![Vec::new()],
            lids: HashMap::new(),
            link_bytes: 0,
            unknown: 0,
            unknown_log: Vec::new(),
            unknown_total: 0,
            styles: vec![[0; 5]],
            sids: FxMap::default(),
            sid: 0,
            sgrc: FxMap::default(),
            key: Vec::new(),
            compact_at: STYLE_LIMIT,
            left: 0,
            bmap: FxMap::default(),
            g: 0,
            misc: false,
            main: VecDeque::new(),
            alt: None,
            on_alt: false,
            wm: BTreeMap::new(),
            wa: BTreeMap::new(),
            warm: VecDeque::new(),
            hfirst: 0,
            cold: VecDeque::new(),
            cold_bytes: 0,
            nraw: 0,
            hcache: None,
            block_id: 0,
            nb: 0,
            hkeep: 0,
            hslack: 0,
            hmax: 0,
            cx: 0,
            cy: 0,
            wrap: false,
            rtop: 0,
            rbot: rows - 1,
            awm: true,
            irm: false,
            origin: false,
            lnm: false,
            gset: [false, false],
            gl: 0,
            cmap: false,
            tmode: false,
            saved: [None, None],
            tabs: Vec::new(),
            last: Last::None,
            kitty: [Vec::new(), Vec::new()],
            xtsave: BTreeMap::new(),
            hfull: true,
            bulk: true,
            narrow: true,
            bells: 0,
            clusters: Interner::default(),
            clusters_at: 1024,
            buf: Vec::new(),
            bulk_calls: 0,
        };
        v.lids.insert(Vec::new(), 0);
        v.sids.insert([0; 5], 0);
        v.bmap.insert(0, 0);
        v.main = v.plain_rows(rows);
        v.hlimits();
        v.reset_state();
        v
    }

    pub(super) fn plain_rows(&self, n: usize) -> VecDeque<Row> {
        (0..n).map(|_| Row { g: vec![BLANK; self.cols], s: vec![0; self.cols], gen: self.g }).collect()
    }

    /// Everything RIS resets except the cells and the history.
    pub(super) fn reset_state(&mut self) {
        self.cx = 0;
        self.cy = 0;
        self.wrap = false;
        self.rtop = 0;
        self.rbot = self.rows - 1;
        self.awm = true;
        self.irm = false;
        self.origin = false;
        self.lnm = false;
        self.gset = [false, false];
        self.gl = 0;
        self.cmap = false;
        self.tmode = false;
        self.saved = [None, None];
        self.tabs = (8..self.cols).step_by(8).collect();
        self.last = Last::None;
        self.sid = 0;
        self.modes = Modes::default();
        self.modes.alt_screen = self.on_alt;
        self.kitty = [Vec::new(), Vec::new()];
        self.xtsave.clear();
        self.hfull = !self.on_alt;
    }

    pub(super) fn upd(&mut self) {
        self.cmap = self.gset[self.gl];
        self.tmode = self.irm || self.cmap;
        self.hfull = !self.on_alt && self.rtop == 0 && self.rbot == self.rows - 1;
    }

    /// The rows of the screen shown.
    pub fn screen(&self) -> &VecDeque<Row> {
        if self.on_alt {
            self.alt.as_ref().unwrap()
        } else {
            &self.main
        }
    }

    // ---- styles -----------------------------------------------------------
    pub fn intern_style(&mut self, st: Style) -> u32 {
        if let Some(&sid) = self.sids.get(&st) {
            return sid;
        }
        let sid = self.styles.len();
        if sid >= MAX_STYLES {
            // the table is full of styles in use: the text is kept, its
            // colours are not, until rows leave and it is compacted
            self.left = 1 << 20;
            return 0;
        }
        self.sids.insert(st, sid as u32);
        self.styles.push(st);
        sid as u32
    }

    /// The style of an erased cell: the pen's background alone (BCE).
    pub(super) fn bsid(&mut self) -> u32 {
        if let Some(&b) = self.bmap.get(&self.sid) {
            return b;
        }
        let bg = self.styles[self.sid as usize][1];
        let b = if bg != 0 { self.intern_style([0, bg, 0, 0, 0]) } else { 0 };
        if self.bmap.len() > 1024 {
            self.bmap.clear();
        }
        self.bmap.insert(self.sid, b);
        b
    }

    pub(super) fn blank_row(&mut self) -> Row {
        let b = self.bsid();
        Row { g: vec![BLANK; self.cols], s: vec![b; self.cols], gen: self.g }
    }

    // ---- input --------------------------------------------------------------
    /// Take what the program wrote, as bytes: UTF-8, cut anywhere.
    pub fn feed(&mut self, h: &mut dyn Host, data: &[u8]) {
        let mut buf = std::mem::take(&mut self.buf);
        buf.clear();
        self.p.decode(data, &mut buf);
        self.feed_cps(h, &buf);
        if buf.capacity() > (1 << 20) {
            buf = Vec::new();
        }
        self.buf = buf;
    }

    /// The same for text that is decoded already (a Python `str`).
    pub fn feed_cps(&mut self, h: &mut dyn Host, s: &[u32]) {
        if s.is_empty() {
            return;
        }
        let g = self.gen + 1;
        self.g = g;
        let before = (self.cx, self.cy, self.top, self.epoch);
        self.nb = 0;
        self.run(h, s);
        if self.misc || before != (self.cx, self.cy, self.top, self.epoch) || self.screen().iter().any(|r| r.gen == g) {
            self.gen = g;
            self.misc = false;
        }
        if self.warm.len() as i64 > self.hmax {
            self.hflush(h);
        }
        if self.styles.len() > self.compact_at
            || (self.left >= 1024 && self.styles.len() > STYLE_LIMIT)
            || self.links.len() > self.links_at
        {
            self.compact_styles();
        }
        self.clusters_gc(false);
    }

    /// `Vt._run`: the parser's loop with the frequent cases in line.
    pub(super) fn run(&mut self, h: &mut dyn Host, s: &[u32]) {
        let n = s.len();
        let mut pos = 0;
        if self.p.st != GROUND {
            pos = self.slow(h, s, 0);
        }
        while pos < n {
            let mut e1 = pos;
            while e1 < n && is_print(s[e1]) {
                e1 += 1;
            }
            let (kind, pb, e) = after(s, e1);
            if e > pos {
                if kind == 2 {
                    if e1 > pos {
                        self.text(h, &s[pos..e1]);
                    }
                    self.sgr_cps(&s[e1 + 2..pb]);
                    pos = e;
                    continue;
                }
                if kind == 3 {
                    if e < n && s[e] != ESC {
                        let c = s[e];
                        if is_print(c) || c == CR || c == LF {
                            let mut e2 = stretch_end(s, pos);
                            if e2 < n && s[e2] >= 0xa0 && self.narrow {
                                // it may go on with text that is not ASCII
                                let e3 = self.nbulk(h, s, pos);
                                if e3 != pos {
                                    pos = e3;
                                    continue;
                                }
                                if !s[e..e2].contains(&LF) {
                                    // one line end: the rest of the stretch
                                    // starts a run that goes on past it
                                    e2 = 0;
                                }
                            }
                            if e2 != 0 {
                                self.plain(h, &s[pos..e2]);
                                pos = e2;
                                continue;
                            }
                        } else if c >= 0xa0 && self.narrow {
                            let e3 = self.nbulk(h, s, pos);
                            if e3 != pos {
                                pos = e3;
                                continue;
                            }
                        }
                    }
                    if e1 > pos {
                        self.text(h, &s[pos..e1]);
                    }
                    self.cx = 0;
                    self.wrap = false;
                    self.lf(h);
                    pos = e;
                    continue;
                }
                if e >= n {
                    self.text(h, &s[pos..e]);
                    break;
                }
                let c = s[e];
                let mut e = e;
                if c == CR || c == LF {
                    e = stretch_end(s, pos);
                    self.plain(h, &s[pos..e]);
                    if e >= n {
                        break;
                    }
                } else if c >= 0xa0 && self.narrow {
                    e = self.mixed(h, s, pos, e);
                    if e >= n {
                        break;
                    }
                    if s[e] < 0xa0 {
                        pos = e;
                        continue;
                    }
                    // a wide glyph or a mark is next: no ASCII to look for
                } else {
                    self.text(h, &s[pos..e]);
                }
                pos = e;
            } else if s[pos] == CR || s[pos] == LF {
                let e = stretch_end(s, pos);
                self.plain(h, &s[pos..e]);
                if e >= n {
                    break;
                }
                pos = e;
            }
            match parser::tok(s, pos) {
                None => {
                    let q = self.slow(h, s, pos);
                    // (the state machine always takes ESC and C1; nothing
                    // else reaches it from ground state)
                    pos = if q == pos && self.p.st == GROUND { pos + 1 } else { q };
                }
                Some(Tok::Csi { a, pe, ie }) => {
                    if s[ie] == 0x6d && pe == ie {
                        self.sgr_cps(&s[a..pe]);
                    } else {
                        let p: Vec<u8> = s[a..pe].iter().map(|&c| c as u8).collect();
                        let inter: Vec<u8> = s[pe..ie].iter().map(|&c| c as u8).collect();
                        self.csi(h, &p, &inter, s[ie] as u8);
                    }
                    pos = ie + 1;
                }
                Some(Tok::Text { end }) => {
                    if self.narrow && class(h, s[pos]) == Cl::N {
                        // a narrow run starts the text
                        let e = self.mixed(h, s, pos, pos);
                        if e != pos {
                            pos = e;
                            continue;
                        }
                    }
                    self.utext(h, &s[pos..end]);
                    pos = end;
                }
                Some(Tok::C0) => {
                    self.c0(h, s[pos]);
                    pos += 1;
                }
                Some(Tok::Esc { a, ie }) => {
                    let inter: Vec<u8> = s[a..ie].iter().map(|&c| c as u8).collect();
                    self.esc(h, &inter, s[ie] as u8);
                    pos = ie + 1;
                }
                Some(Tok::Osc { a, be, bel, end }) => {
                    let mut body = &s[a..be];
                    let mut cut = false;
                    if body.len() > MAX_STRING {
                        let cap = if body[..3] == [0x35, 0x32, 0x3b] { MAX_OSC52 } else { MAX_STRING };
                        if body.len() > cap {
                            body = &body[..cap];
                            cut = true;
                        }
                    }
                    self.osc(h, body, bel, cut);
                    pos = end;
                }
            }
        }
    }

    /// `s` is printable ASCII, CR and LF only.
    pub(super) fn plain(&mut self, h: &mut dyn Host, seg: &[u32]) {
        let n = seg.len();
        let nl = count(seg, LF);
        if nl == 1 && n >= 2 && seg[n - 2] == CR && seg[n - 1] == LF && seg.iter().position(|&c| c == CR) == Some(n - 2)
        {
            if n > 2 {
                self.text(h, &seg[..n - 2]);
            }
            self.cx = 0;
            self.wrap = false;
            self.lf(h);
            return;
        }
        if nl == 0 {
            for (k, part) in seg.split(|&c| c == CR).enumerate() {
                if k > 0 {
                    self.cx = 0;
                    self.wrap = false;
                }
                if !part.is_empty() {
                    self.text(h, part);
                }
            }
            return;
        }
        if nl > self.rows && self.hfull && self.awm && !self.tmode && !self.lnm && self.bulk {
            let j = seg.iter().rposition(|&c| c == LF).unwrap() + 1;
            if count_crlf(&seg[..j]) == nl && count(&seg[..j], CR) == nl {
                let mut lines: Vec<&[u32]> = Vec::with_capacity(nl);
                let mut a = 0;
                for k in 0..j {
                    if seg[k] == LF {
                        lines.push(&seg[a..k - 1]);
                        a = k + 1;
                    }
                }
                self.bulk_lines(h, &lines);
                if j < n {
                    self.plain(h, &seg[j..]);
                }
                return;
            }
        }
        for (k, part) in seg.split(|&c| c == LF).enumerate() {
            if !part.is_empty() {
                for (q, sub) in part.split(|&c| c == CR).enumerate() {
                    if q > 0 {
                        self.cx = 0;
                        self.wrap = false;
                    }
                    if !sub.is_empty() {
                        self.text(h, sub);
                    }
                }
            }
            if k < nl {
                self.lf(h);
                if self.lnm {
                    self.cx = 0;
                    self.wrap = false;
                }
            }
        }
    }

    /// `Vt._bulk`: lines of printable ASCII, each followed by CR LF, more
    /// of them than the screen has rows. Lines that scroll off before the
    /// stretch ends go to the warm tier as text.
    fn bulk_lines(&mut self, h: &mut dyn Host, lines: &[&[u32]]) {
        self.bulk_calls += 1;
        let n = lines.len();
        let bot = self.rows - 1;
        let mut i = 0;
        loop {
            // the normal way, until a line feed scrolls: the bottom row is
            // then a fresh blank one with the cursor at its start
            if i >= n {
                return;
            }
            let t = lines[i];
            i += 1;
            if !t.is_empty() {
                self.text(h, t);
            }
            self.cx = 0;
            self.wrap = false;
            let scrolls = self.cy == bot;
            self.lf(h);
            if scrolls && n - i >= bot + 1 {
                break;
            }
        }
        let cols = self.cols;
        let rest = &lines[i..];
        let mut vis: Vec<&[u32]> = Vec::with_capacity(rest.len());
        let base = self.top + bot as i64;
        for t in rest {
            if t.len() <= cols {
                vis.push(t);
            } else {
                let q = base + vis.len() as i64;
                vis.extend(t.chunks(cols));
                // every piece but the last continues on the next row
                for line in q..base + vis.len() as i64 - 1 {
                    self.wm.insert(line, cols as u32);
                }
            }
        }
        let k = vis.len() - bot;
        for y in 0..bot {
            let w = self.warm_of(&self.main[y]);
            self.warm.push_back(w);
        }
        let g = self.g;
        let sid = self.sid;
        let b = self.bsid();
        for t in &vis[..k] {
            let m = t.len();
            let mut e = m;
            while e > 0 && t[e - 1] == BLANK {
                e -= 1;
            }
            let text: Box<[u8]> = t[..e].iter().map(|&c| c as u8).collect();
            self.warm.push_back(Warm { t: text, r: history::runs_parts(&[(m, sid), (cols - m, b)]) });
        }
        // the rows of the screen are reused: no allocation per line
        let mut y = 0;
        for t in &vis[k..] {
            let m = t.len();
            let r = &mut self.main[y];
            r.g.clear();
            r.g.extend_from_slice(t);
            r.g.resize(cols, BLANK);
            r.s.clear();
            r.s.resize(m, sid);
            r.s.resize(cols, b);
            r.gen = g;
            y += 1;
        }
        let r = &mut self.main[bot];
        r.g.clear();
        r.g.resize(cols, BLANK);
        r.s.clear();
        r.s.resize(cols, b);
        r.gen = g;
        self.top += vis.len() as i64;
        self.cy = bot;
        if let Some(t) = rest.iter().rev().find(|t| !t.is_empty()) {
            self.last = Last::Chr(t[t.len() - 1]);
        }
        if self.warm.len() as i64 > self.hmax + 4096 {
            self.hflush(h);
        }
    }

    // ---- text -----------------------------------------------------------------
    /// A run of printable ASCII at the cursor, in the pen's style.
    pub(super) fn text(&mut self, h: &mut dyn Host, s: &[u32]) {
        let n = s.len();
        if n == 0 {
            return;
        }
        let cols = self.cols;
        let cx = self.cx;
        let e = cx + n;
        if e <= cols && !self.wrap && !self.tmode {
            let (g, sid) = (self.g, self.sid);
            let row = &mut scr!(self)[self.cy];
            if row.g[cx] == CONT && cx > 0 {
                row.g[cx - 1] = BLANK;
            }
            if e < row.g.len() && row.g[e] == CONT {
                row.g[e] = BLANK;
            }
            row.g[cx..e].copy_from_slice(s);
            row.s[cx..e].fill(sid);
            row.gen = g;
            if e == cols {
                self.cx = cols - 1;
                self.wrap = self.awm;
                self.nowrap();
            } else {
                self.cx = e;
            }
            self.last = Last::Chr(s[n - 1]);
            return;
        }
        if self.cmap && s.iter().any(|c| (0x5f..=0x7e).contains(c)) {
            let cl: Vec<Glyph> = s.iter().map(|&c| dec_graphic(c)).collect();
            self.put_cells(h, &cl);
            return;
        }
        if self.irm {
            self.put_cells(h, s);
            self.last = Last::Chr(s[n - 1]);
            return;
        }
        let awm = self.awm;
        let (g, sid) = (self.g, self.sid);
        let mut i = 0;
        while i < n {
            if self.wrap {
                self.wrap = false;
                self.awrap(h, cols);
            }
            let cx = self.cx;
            let k = (cols - cx).min(n - i);
            let e = cx + k;
            let row = &mut scr!(self)[self.cy];
            if row.g[cx] == CONT && cx > 0 {
                row.g[cx - 1] = BLANK;
            }
            if e < row.g.len() && row.g[e] == CONT {
                row.g[e] = BLANK;
            }
            row.g[cx..e].copy_from_slice(&s[i..i + k]);
            row.s[cx..e].fill(sid);
            row.gen = g;
            i += k;
            if e == cols {
                self.cx = cols - 1;
                self.nowrap();
                if awm {
                    self.wrap = true;
                } else if i < n {
                    i = n - 1; // no autowrap: the last one stays
                }
            } else {
                self.cx = e;
            }
        }
        self.last = Last::Chr(s[n - 1]);
    }

    /// Autowrap: the cursor goes to the start of the next row, and the row
    /// it leaves is marked: its first `used` cells continue there.
    fn awrap(&mut self, h: &mut dyn Host, used: usize) {
        let cy = self.cy;
        if cy == self.rbot || cy < self.rows - 1 {
            let key = self.wr_base() + cy as i64;
            self.wr().insert(key, used as u32);
        }
        self.cx = 0;
        self.lf(h);
    }

    #[inline]
    pub(super) fn wr_base(&self) -> i64 {
        if self.on_alt {
            0
        } else {
            self.top
        }
    }

    #[inline]
    pub(super) fn wr(&mut self) -> &mut BTreeMap<i64, u32> {
        if self.on_alt {
            &mut self.wa
        } else {
            &mut self.wm
        }
    }

    /// The last column of the cursor's row was written or erased: the
    /// line does not continue on the next row (until it wraps again).
    #[inline]
    pub(super) fn nowrap(&mut self) {
        let key = self.wr_base() + self.cy as i64;
        let wr = self.wr();
        if !wr.is_empty() {
            wr.remove(&key);
        }
    }

    /// Rows `a .. b - 1` of the screen are new: no wrap marks.
    pub(super) fn wdrop(&mut self, a: usize, b: usize) {
        let base = self.wr_base();
        let wr = self.wr();
        if wr.is_empty() {
            return;
        }
        let keys: Vec<i64> = wr.range(base + a as i64..base + b as i64).map(|(&k, _)| k).collect();
        for k in keys {
            wr.remove(&k);
        }
    }

    /// `Vt._mixed`: `s[pos..e]` is printable ASCII and `s[e]` is not
    /// ASCII. Take the run of ASCII and narrow characters that starts at
    /// `pos`, with the SGR sequence or the CR LF after it, or the ASCII
    /// alone. Returns where the input goes on.
    fn mixed(&mut self, h: &mut dyn Host, s: &[u32], pos: usize, e: usize) -> usize {
        if !self.awm {
            // without autowrap the cursor can stay on the last column, and
            // what follows the ASCII then joins the cell before that one
            if e > pos {
                self.text(h, &s[pos..e]);
            }
            return e;
        }
        if e == pos {
            // the run starts with the character: not after a joiner, which
            // would take it into the cell before
            let px = if self.wrap { self.cols as isize - 1 } else { self.cx as isize - 1 };
            if px >= 0 {
                let px = px as usize;
                let g = &self.screen()[self.cy].g;
                let mut c = g[px];
                if c == CONT && px > 0 {
                    c = g[px - 1];
                }
                if c != CONT && self.clusters.last_cp(c) == ZWJ {
                    return pos;
                }
            }
        }
        // the pattern `run`: ASCII and narrow characters, not ending with
        // a narrow one before a character that could join it
        let n = s.len();
        let mut k = pos;
        while k < n && (is_print(s[k]) || class(h, s[k]) == Cl::N) {
            k += 1;
        }
        let ok = (k > 0 && is_print(s[k - 1]))
            || k >= n
            || s[k] <= 0x9f
            || matches!(class(h, s[k]), Cl::N | Cl::N2 | Cl::W);
        if !ok {
            if k > pos {
                k -= 1;
            } else {
                // no match at all
                if e > pos {
                    self.text(h, &s[pos..e]);
                }
                return e;
            }
        }
        if k <= e {
            // nothing past the ASCII
            if e > pos {
                self.text(h, &s[pos..e]);
            }
            return e;
        }
        let (kind, pb, end) = after(s, k);
        if kind == 3 && end < n && pos >= self.nb {
            let e = self.nbulk(h, s, pos);
            if e != pos {
                return e;
            }
        }
        self.ntext(h, &s[pos..k]);
        if kind == 2 {
            self.sgr_cps(&s[k + 2..pb]);
        } else if kind == 3 {
            self.cx = 0;
            self.wrap = false;
            self.lf(h);
        }
        end
    }

    /// `Vt._nbulk`: the bulk path for lines that are not ASCII. Returns
    /// where the input goes on: `pos` when nothing was taken.
    fn nbulk(&mut self, h: &mut dyn Host, s: &[u32], pos: usize) -> usize {
        if pos < self.nb || !(self.bulk && self.narrow && self.hfull && self.awm && !self.tmode && !self.lnm) {
            return pos;
        }
        let n = s.len();
        let mut e = pos;
        while e < n {
            let c = s[e];
            if is_print(c) || c == CR || c == LF || matches!(class(h, c), Cl::N | Cl::W | Cl::M) {
                e += 1;
            } else {
                break;
            }
        }
        let j = match s[pos..e].iter().rposition(|&c| c == LF) {
            Some(k) => pos + k + 1,
            None => {
                self.nb = e;
                return pos;
            }
        };
        let seg = &s[pos..j];
        let nl = count(seg, LF);
        if nl <= self.rows || count_crlf(seg) != nl || count(seg, CR) != nl {
            self.nb = e;
            return pos;
        }
        // a mark that is not after ASCII, a narrow character or a mark
        for i in 0..seg.len() {
            if seg[i] >= 0xa0 && class(h, seg[i]) == Cl::M {
                let ok = i > 0 && (is_print(seg[i - 1]) || matches!(class(h, seg[i - 1]), Cl::N | Cl::M));
                if !ok {
                    self.nb = e;
                    return pos;
                }
            }
        }
        let mut lines: Vec<&[u32]> = Vec::with_capacity(nl);
        let mut a = 0;
        for k in 0..seg.len() {
            if seg[k] == LF {
                lines.push(&seg[a..k - 1]);
                a = k + 1;
            }
        }
        let cols = self.cols;
        // how many cells each line is; 0x8000_0000 marks a line whose
        // cells are not its characters
        let mut cells: Vec<u32> = Vec::with_capacity(lines.len());
        for t in &lines {
            let mut m = 0usize;
            let mut clusters = false;
            let mut tail = 0usize; // blanks at the end
            let mut marks = 0usize; // marks in a row
            for &c in t.iter() {
                if c == BLANK {
                    tail += 1;
                    m += 1;
                    marks = 0;
                    continue;
                }
                tail = 0;
                if c < 0xa0 {
                    m += 1;
                    marks = 0;
                } else {
                    match class(h, c) {
                        Cl::W => {
                            m += 2;
                            clusters = true;
                            marks = 0;
                        }
                        Cl::M => {
                            clusters = true;
                            marks += 1;
                            if marks >= MAX_CLUSTER {
                                // a cell over the limit: the normal way cuts it
                                self.nb = e;
                                return pos;
                            }
                        }
                        _ => {
                            m += 1;
                            marks = 0;
                        }
                    }
                }
            }
            let _ = tail;
            if m > cols {
                self.nb = e;
                return pos;
            }
            cells.push(m as u32 | if clusters { 0x8000_0000 } else { 0 });
        }
        self.bulk_calls += 1;
        let n = lines.len();
        let bot = self.rows - 1;
        let mut i = 0;
        loop {
            if i >= n {
                return j;
            }
            let t = lines[i];
            i += 1;
            if !t.is_empty() {
                self.run(h, t);
            }
            self.cx = 0;
            self.wrap = false;
            let scrolls = self.cy == bot;
            self.lf(h);
            if scrolls && n - i >= bot + 1 {
                break;
            }
        }
        let k = n - i - bot; // lines that never reach the grid
        for y in 0..bot {
            let w = self.warm_of(&self.main[y]);
            self.warm.push_back(w);
        }
        let sid = self.sid;
        let b = self.bsid();
        for q in i..i + k {
            let t = lines[q];
            let m = (cells[q] & 0x7fff_ffff) as usize;
            let mut end = t.len();
            while end > 0 && t[end - 1] == BLANK {
                end -= 1;
            }
            let mut text: Vec<u8> = Vec::with_capacity(end + 8);
            if cells[q] & 0x8000_0000 == 0 {
                for &c in &t[..end] {
                    utf8_push(&mut text, c);
                }
            } else {
                // the cells joined with SEP: none before a mark, one more
                // (the empty cell) after a wide glyph
                text.push(SEP as u8);
                for (x, &c) in t[..end].iter().enumerate() {
                    let cl = if c < 0xa0 { Cl::None } else { class(h, c) };
                    if x > 0 && cl != Cl::M {
                        text.push(SEP as u8);
                    }
                    utf8_push(&mut text, c);
                    if cl == Cl::W {
                        text.push(SEP as u8);
                    }
                }
            }
            self.warm.push_back(Warm { t: text.into(), r: history::runs_parts(&[(m, sid), (cols - m, b)]) });
        }
        // the last lines are written from the top of an empty screen
        let g = self.g;
        for r in self.main.iter_mut() {
            r.g.clear();
            r.g.resize(cols, BLANK);
            r.s.clear();
            r.s.resize(cols, b);
            r.gen = g;
        }
        self.top += (bot + k) as i64;
        self.cy = 0;
        let mut any = false;
        for t in &lines[i + k..] {
            if !t.is_empty() {
                self.run(h, t);
                any = true;
            }
            self.cx = 0;
            self.wrap = false;
            self.lf(h);
        }
        if !any {
            // what REP repeats is the last glyph that was written
            if let Some(t) = lines[i..i + k].iter().rev().find(|t| !t.is_empty()) {
                let mut q = t.len();
                while q > 1 && class(h, t[q - 1]) == Cl::M {
                    q -= 1;
                }
                let c = t[q - 1];
                if c >= 0xa0 && class(h, c) == Cl::W {
                    self.last = Last::Wide(c);
                } else if q < t.len() && c >= 0x80 {
                    self.last = Last::Cell(self.clusters.glyph(&t[q - 1..]));
                } else {
                    self.last = Last::Chr(c);
                }
            }
        }
        if self.warm.len() as i64 > self.hmax + 4096 {
            self.hflush(h);
        }
        j
    }

    /// `Vt._ntext`: a run of printable ASCII and narrow characters, one
    /// cell each.
    fn ntext(&mut self, h: &mut dyn Host, s: &[u32]) {
        let cols = self.cols;
        let cx = self.cx;
        let n = s.len();
        let e = cx + n;
        if e <= cols && !self.wrap && !self.tmode {
            let (g, sid) = (self.g, self.sid);
            let row = &mut scr!(self)[self.cy];
            if row.g[cx] == CONT && cx > 0 {
                row.g[cx - 1] = BLANK;
            }
            if e < row.g.len() && row.g[e] == CONT {
                row.g[e] = BLANK;
            }
            row.g[cx..e].copy_from_slice(s);
            row.s[cx..e].fill(sid);
            row.gen = g;
            if e == cols {
                self.cx = cols - 1;
                self.wrap = self.awm;
                self.nowrap();
            } else {
                self.cx = e;
            }
            self.last = Last::Chr(s[n - 1]);
            return;
        }
        if self.cmap {
            let cl: Vec<Glyph> = s.iter().map(|&c| dec_graphic(c)).collect();
            self.put_cells(h, &cl);
        } else {
            self.put_cells(h, s);
        }
        if s[n - 1] <= 0x7e {
            // REP repeats the last character as `text` leaves it: the ASCII
            // at the end of the run, unless the character set made other
            // glyphs of it
            let mut a = n;
            while a > 0 && is_print(s[a - 1]) {
                a -= 1;
            }
            if !self.cmap || !s[a..].iter().any(|c| (0x5f..=0x7e).contains(c)) {
                self.last = Last::Chr(s[n - 1]);
            }
        }
    }

    /// Cells at the cursor (a wide glyph is itself and then `CONT`): the
    /// general path, with wrapping, insert mode and wide glyphs that do not
    /// fit before the margin.
    pub(super) fn put_cells(&mut self, h: &mut dyn Host, cl: &[Glyph]) {
        let cols = self.cols;
        let awm = self.awm;
        let (stamp, sid) = (self.g, self.sid);
        let n = cl.len();
        let mut i = 0;
        while i < n {
            if self.wrap {
                self.wrap = false;
                self.awrap(h, cols);
            }
            let cx = self.cx;
            let mut k = (cols - cx).min(n - i);
            if i + k < n && cl[i + k] == CONT {
                k -= 1; // a wide glyph is not cut by the margin
                if k == 0 {
                    if cols < 2 {
                        i += 2; // it fits nowhere
                    } else if awm {
                        self.awrap(h, cx); // the last cell is not the line's
                    } else {
                        self.cx = cols - 2;
                    }
                    continue;
                }
            }
            let e = cx + k;
            if self.irm {
                self.ins_cells(self.cy, cx, k);
            }
            let row = &mut scr!(self)[self.cy];
            if row.g[cx] == CONT && cx > 0 {
                row.g[cx - 1] = BLANK;
            }
            if e < row.g.len() && row.g[e] == CONT {
                row.g[e] = BLANK;
            }
            row.g[cx..e].copy_from_slice(&cl[i..i + k]);
            row.s[cx..e].fill(sid);
            row.gen = stamp;
            i += k;
            if e >= cols {
                self.cx = cols - 1;
                self.nowrap();
                if awm {
                    self.wrap = true;
                } else if i < n {
                    i = n - if cl[n - 1] != CONT { 1 } else { 2 };
                }
            } else {
                self.cx = e;
            }
        }
        if n > 0 {
            self.last = if cl[n - 1] != CONT {
                Last::Cell(cl[n - 1])
            } else if n > 1 {
                Last::Wide(cl[n - 2])
            } else {
                Last::None
            };
        }
    }

    /// `Vt._utext`: a run of text that is not ASCII. A mark, a joiner, a
    /// selector or the second half of a flag joins the cell before the
    /// cursor, while that cell has room (`MAX_CLUSTER`, `segments`).
    pub(super) fn utext(&mut self, h: &mut dyn Host, s: &[u32]) {
        let cols = self.cols;
        let mut px = if self.wrap { cols as isize - 1 } else { self.cx as isize - 1 };
        let mut prev: Option<Glyph> = None;
        if px >= 0 {
            let g = &self.screen()[self.cy].g;
            if g[px as usize] == CONT && px > 0 {
                px -= 1;
            }
            if g[px as usize] != CONT {
                prev = Some(g[px as usize]);
            }
        }
        let px = px.max(0) as usize;
        let prev_zwj = prev.map_or(false, |p| self.clusters.last_cp(p) == ZWJ);
        if self.narrow && !prev_zwj {
            let mut all_w = true;
            let mut all_m = true;
            for &c in s {
                match class(h, c) {
                    Cl::W => all_m = false,
                    Cl::M => all_w = false,
                    _ => {
                        all_w = false;
                        all_m = false;
                    }
                }
                if !all_w && !all_m {
                    break;
                }
            }
            if all_w {
                // wide glyphs that join nothing: each is itself and CONT
                let cl: Vec<Glyph> = s.iter().flat_map(|&c| [c, CONT]).collect();
                self.put_cells(h, &cl);
                return;
            }
            if all_m {
                if let Some(p) = prev {
                    let g = &self.screen()[self.cy].g;
                    if p & CLUSTER == 0
                        && (p < 0x80 || class(h, p) == Cl::N)
                        && (px + 1 >= g.len() || g[px + 1] != CONT)
                    {
                        // marks on a narrow character: its cell, as wide as
                        // it was (and no more of them than a cell holds)
                        let k = s.len().min(MAX_CLUSTER - 1);
                        let mut t = Vec::with_capacity(1 + k);
                        t.push(p);
                        t.extend_from_slice(&s[..k]);
                        let gl = self.clusters.glyph(&t);
                        let stamp = self.g;
                        let row = &mut scr!(self)[self.cy];
                        row.g[px] = gl;
                        row.gen = stamp;
                        return;
                    }
                }
            }
        }
        if !prev_zwj {
            if s.iter().all(|&c| narrow_cp(h, c)) {
                self.put_cells(h, s);
                return;
            }
            if s.iter().all(|&c| wide_cp(h, c)) {
                let cl: Vec<Glyph> = s.iter().flat_map(|&c| [c, CONT]).collect();
                self.put_cells(h, &cl);
                return;
            }
        }
        let mut cl: Vec<Glyph> = Vec::new();
        let mut joined = false;
        if let Some(p) = prev {
            let o = s[0];
            if prev_zwj || char_width(h, o) == 0 || (is_ri(o) && p & CLUSTER == 0 && is_ri(p)) {
                // (the cell before is at most MAX_CLUSTER code points, and a
                // full one comes back from `segments` as it is: the table of
                // clusters has it already, so marks without end add nothing)
                let mut t = self.clusters.text(p);
                t.extend_from_slice(s);
                let segs = segments(h, &t);
                self.join(px, &t[segs[0].0..segs[0].1], segs[0].2);
                for &(a, e, w) in &segs[1..] {
                    if w == 1 {
                        cl.push(self.clusters.glyph(&t[a..e]));
                    } else if w == 2 {
                        cl.push(self.clusters.glyph(&t[a..e]));
                        cl.push(CONT);
                    }
                }
                joined = true;
            }
        }
        if !joined {
            for (a, e, w) in segments(h, s) {
                if w == 1 {
                    cl.push(self.clusters.glyph(&s[a..e]));
                } else if w == 2 {
                    cl.push(self.clusters.glyph(&s[a..e]));
                    cl.push(CONT);
                }
            }
        }
        if !cl.is_empty() {
            self.put_cells(h, &cl);
        }
    }

    /// The glyph at column `x` of the cursor's row grew to `text`, `w`
    /// columns wide.
    fn join(&mut self, x: usize, text: &[u32], w: u8) {
        let cols = self.cols;
        let awm = self.awm;
        let gl = self.clusters.glyph(text);
        let stamp = self.g;
        let row = &mut scr!(self)[self.cy];
        // (the width of the pane, not the length of the row: a row keeps its
        // cells beyond the width of a pane made narrower, and a CONT at
        // `cols` is the kept half of a glyph the width cuts, not a second
        // cell of this one on the screen)
        let w0 = if x + 1 < cols && row.g[x + 1] == CONT { 2 } else { 1 };
        let mut moved: Option<(usize, bool, bool)> = None;
        if w == 2 && w0 == 1 {
            // a selector made it wide: it takes the next cell too
            if x + 2 <= cols {
                if x + 2 < row.g.len() && row.g[x + 2] == CONT {
                    row.g[x + 2] = BLANK;
                }
                row.g[x + 1] = CONT;
                row.s[x + 1] = row.s[x];
                if x + 2 >= cols {
                    moved = Some((cols - 1, awm, true));
                } else {
                    moved = Some((x + 2, false, false));
                }
            }
        } else if w == 1 && w0 == 2 {
            // a selector made it narrow: its second cell is free again
            row.g[x + 1] = BLANK;
            moved = Some((x + 1, false, false));
        } else if w == 1 && x + 1 == cols && cols < row.g.len() && row.g[cols] == CONT {
            // a glyph the width cuts is narrow now: the half the row kept is
            // not part of it (the cursor stays where it is, at the last
            // column with the wrap pending)
            row.g[cols] = BLANK;
        }
        row.g[x] = gl;
        row.gen = stamp;
        if let Some((cx, wrap, nowrap)) = moved {
            self.cx = cx;
            self.wrap = wrap;
            if nowrap {
                self.nowrap();
            }
        }
    }

    pub(super) fn rep(&mut self, h: &mut dyn Host, n: usize) {
        let n = n.min(self.cols * self.rows);
        match self.last {
            Last::None => {}
            Last::Chr(c) => {
                let s = vec![c; n];
                if c < 0x80 {
                    self.text(h, &s);
                } else {
                    self.ntext(h, &s); // a narrow character of a mixed run
                }
                self.last = Last::Chr(c);
            }
            Last::Cell(g) => {
                let cl = vec![g; n];
                self.put_cells(h, &cl);
            }
            Last::Wide(g) => {
                let cl: Vec<Glyph> = (0..n).flat_map(|_| [g, CONT]).collect();
                self.put_cells(h, &cl);
            }
        }
    }

    // ---- cursor movement --------------------------------------------------------
    /// Index: one row down, scrolling at the bottom margin.
    pub(super) fn lf(&mut self, h: &mut dyn Host) {
        let _ = &h;
        let cy = self.cy;
        if cy == self.rbot {
            if self.hfull {
                let mut r = self.main.pop_front().unwrap();
                let w = self.warm_of(&r);
                self.warm.push_back(w);
                let b = self.bsid();
                let cols = self.cols;
                r.g.clear();
                r.g.resize(cols, BLANK);
                r.s.clear();
                r.s.resize(cols, b);
                r.gen = self.g;
                self.main.push_back(r);
                self.top += 1;
            } else {
                self.scroll_up(self.rtop, self.rbot, 1, true);
            }
        } else if cy < self.rows - 1 {
            self.cy = cy + 1;
        }
    }

    /// Reverse index: one row up, scrolling at the top margin.
    pub(super) fn ri(&mut self) {
        let cy = self.cy;
        if cy == self.rtop {
            self.scroll_down(self.rtop, self.rbot, 1);
        } else if cy > 0 {
            self.cy = cy - 1;
        }
    }

    /// Rows `top..=bot` move up by `n`. With `hist` on the main screen and
    /// `top == 0` the rows that leave go to the history.
    pub(super) fn scroll_up(&mut self, top: usize, bot: usize, n: usize, hist: bool) {
        let n = n.min(bot + 1 - top);
        if n == 0 {
            return;
        }
        let g = self.g;
        if hist && top == 0 && !self.on_alt {
            for _ in 0..n {
                let r = self.main.pop_front().unwrap();
                let w = self.warm_of(&r);
                self.warm.push_back(w);
            }
            for _ in 0..n {
                let r = self.blank_row();
                self.main.insert(bot + 1 - n, r);
            }
            if !self.wm.is_empty() && bot < self.rows - 1 {
                // so did their wrap marks
                let (lo, hi) = (self.top + bot as i64 + 1, self.top + (self.rows + n) as i64);
                wshift(&mut self.wm, lo, hi, n as i64);
            }
            self.top += n as i64;
            // the rows below the region kept their place on the screen
            // while the line numbers moved: they are sent again
            for r in self.main.iter_mut().skip(bot + 1) {
                r.gen = g;
            }
            return;
        }
        for _ in 0..n {
            scr!(self).remove(top);
        }
        for _ in 0..n {
            let r = self.blank_row();
            scr!(self).insert(bot + 1 - n, r);
        }
        for r in scr!(self).iter_mut().skip(top).take(bot + 1 - top) {
            r.gen = g;
        }
        let base = self.wr_base();
        let wr = self.wr();
        if !wr.is_empty() {
            wshift(wr, base + top as i64, base + bot as i64 + 1, -(n as i64));
        }
    }

    pub(super) fn scroll_down(&mut self, top: usize, bot: usize, n: usize) {
        let n = n.min(bot + 1 - top);
        if n == 0 {
            return;
        }
        let g = self.g;
        for _ in 0..n {
            scr!(self).remove(bot + 1 - n);
        }
        for _ in 0..n {
            let r = self.blank_row();
            scr!(self).insert(top, r);
        }
        for r in scr!(self).iter_mut().skip(top).take(bot + 1 - top) {
            r.gen = g;
        }
        let base = self.wr_base();
        let wr = self.wr();
        if !wr.is_empty() {
            wshift(wr, base + top as i64, base + bot as i64 + 1, n as i64);
        }
    }

    pub(super) fn tab(&mut self, n: usize) {
        let mut cx = self.cx;
        let last = self.cols - 1;
        for _ in 0..n.min(self.cols) {
            let i = self.tabs.partition_point(|&t| t <= cx);
            cx = if i < self.tabs.len() { self.tabs[i] } else { last };
            if cx >= last {
                cx = last;
                break;
            }
        }
        self.cx = cx;
    }

    pub(super) fn back_tab(&mut self, n: usize) {
        let mut cx = self.cx;
        for _ in 0..n.min(self.cols) {
            // bisect_right(tabs, cx - 1) - 1: the last stop before cx
            let i = self.tabs.partition_point(|&t| t < cx);
            cx = if i > 0 { self.tabs[i - 1] } else { 0 };
            if cx == 0 {
                break;
            }
        }
        self.cx = cx;
        self.wrap = false;
    }

    /// Absolute position; `y` counts from the region top in origin mode.
    pub(super) fn goto(&mut self, x: usize, y: usize) {
        let mut y = y;
        if self.origin {
            y += self.rtop;
            if y > self.rbot {
                y = self.rbot;
            }
        } else if y >= self.rows {
            y = self.rows - 1;
        }
        self.cx = x.min(self.cols - 1);
        self.cy = y;
        self.wrap = false;
    }

    pub(super) fn up(&mut self, n: usize) {
        let cy = self.cy;
        let lim = if cy >= self.rtop { self.rtop } else { 0 };
        self.cy = lim.max(cy.saturating_sub(n));
        self.wrap = false;
    }

    pub(super) fn down(&mut self, n: usize) {
        let cy = self.cy;
        let lim = if cy <= self.rbot { self.rbot } else { self.rows - 1 };
        self.cy = lim.min(cy + n);
        self.wrap = false;
    }

    // ---- erase, insert, delete --------------------------------------------------
    /// Cells `a..b` of the cursor's row become blanks in the erase style.
    pub(super) fn erase(&mut self, a: usize, b: usize) {
        if b <= a {
            return;
        }
        if b >= self.cols {
            self.nowrap();
        }
        let bs = self.bsid();
        let stamp = self.g;
        let row = &mut scr!(self)[self.cy];
        if a > 0 && row.g[a] == CONT {
            row.g[a - 1] = BLANK;
        }
        if b < row.g.len() && row.g[b] == CONT {
            row.g[b] = BLANK;
        }
        row.g[a..b].fill(BLANK);
        row.s[a..b].fill(bs);
        row.gen = stamp;
    }

    /// Rows `a..b` become blank rows of the pane width.
    pub(super) fn erase_rows(&mut self, a: usize, b: usize) {
        for y in a..b {
            let r = self.blank_row();
            scr!(self)[y] = r;
        }
        self.wdrop(a, b);
    }

    /// Drop the cells a narrower pane kept beyond its width.
    fn cut_tail(&mut self) {
        let cols = self.cols;
        let row = &mut scr!(self)[self.cy];
        if row.g.len() > cols {
            if row.g[cols] == CONT {
                row.g[cols - 1] = BLANK;
            }
            row.g.truncate(cols);
            row.s.truncate(cols);
        }
    }

    pub(super) fn ed(&mut self, mode: u32) {
        let cy = self.cy;
        match mode {
            0 => {
                self.cut_tail();
                self.erase(self.cx, self.cols);
                self.erase_rows(cy + 1, self.rows);
            }
            1 => {
                self.erase_rows(0, cy);
                self.erase(0, self.cx + 1);
            }
            2 => self.erase_rows(0, self.rows),
            3 => self.hclear(),
            _ => {}
        }
    }

    pub(super) fn el(&mut self, mode: u32) {
        match mode {
            0 => {
                self.cut_tail();
                self.erase(self.cx, self.cols);
            }
            1 => self.erase(0, self.cx + 1),
            2 => {
                let r = self.blank_row();
                scr!(self)[self.cy] = r;
                self.nowrap();
            }
            _ => {}
        }
    }

    /// ICH: `n` blanks at column `x`, the rest of the row moves right and
    /// falls off the margin.
    pub(super) fn ins_cells(&mut self, cy: usize, x: usize, n: usize) {
        let cols = self.cols;
        let n = n.min(cols - x);
        if n == 0 {
            return;
        }
        let bs = self.bsid();
        let stamp = self.g;
        let row = &mut scr!(self)[cy];
        let g = &mut row.g;
        if x > 0 && g[x] == CONT {
            g[x - 1] = BLANK;
            g[x] = BLANK;
        }
        if cols - n > x && g[cols - n] == CONT {
            g[cols - n - 1] = BLANK;
        }
        if g.len() > cols && g[cols] == CONT {
            g[cols] = BLANK;
        }
        g.copy_within(x..cols - n, x + n);
        g[x..x + n].fill(BLANK);
        row.s.copy_within(x..cols - n, x + n);
        row.s[x..x + n].fill(bs);
        row.gen = stamp;
    }

    /// DCH: `n` cells at column `x` go, the rest of the row moves left,
    /// blanks come in at the margin.
    pub(super) fn del_cells(&mut self, cy: usize, x: usize, n: usize) {
        let cols = self.cols;
        let n = n.min(cols - x);
        if n == 0 {
            return;
        }
        let bs = self.bsid();
        let stamp = self.g;
        let row = &mut scr!(self)[cy];
        let g = &mut row.g;
        if x > 0 && g[x] == CONT {
            g[x - 1] = BLANK;
            g[x] = BLANK;
        }
        if x + n < cols && g[x + n] == CONT {
            g[x + n] = BLANK;
        }
        if g.len() > cols && g[cols] == CONT {
            g[cols - 1] = BLANK;
            g[cols] = BLANK;
        }
        g.copy_within(x + n..cols, x);
        g[cols - n..cols].fill(BLANK);
        row.s.copy_within(x + n..cols, x);
        row.s[cols - n..cols].fill(bs);
        row.gen = stamp;
    }

    /// Drop the clusters no cell holds any more, when the table has grown.
    pub(super) fn clusters_gc(&mut self, force: bool) {
        if !force && self.clusters.len() <= self.clusters_at {
            return;
        }
        let old = std::mem::take(&mut self.clusters);
        let mut new = Interner::default();
        let mut map: HashMap<Glyph, Glyph> = HashMap::new();
        let mut one = |g: &mut Glyph| {
            if *g & CLUSTER != 0 {
                *g = *map.entry(*g).or_insert_with(|| new.glyph(old.cluster(*g)));
            }
        };
        for r in self.main.iter_mut().chain(self.alt.iter_mut().flatten()) {
            for g in r.g.iter_mut() {
                one(g);
            }
        }
        match &mut self.last {
            Last::Cell(g) | Last::Wide(g) => one(g),
            _ => {}
        }
        self.clusters = new;
        self.clusters_at = 1024.max(2 * self.clusters.len());
    }
}

/// Rows moved by `d`: so do the wrap marks of the lines `lo .. hi - 1`; a
/// mark that leaves that span is dropped.
pub(super) fn wshift(wr: &mut BTreeMap<i64, u32>, lo: i64, hi: i64, d: i64) {
    let got: Vec<(i64, u32)> = wr.range(lo..hi).map(|(&k, &w)| (k, w)).collect();
    for (k, _) in &got {
        wr.remove(k);
    }
    for (k, w) in got {
        let k = k + d;
        if lo <= k && k < hi {
            wr.insert(k, w);
        }
    }
}

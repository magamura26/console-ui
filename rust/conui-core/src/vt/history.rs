//! The scrollback: warm rows, cold blocks in the format of
//! `console_ui/vt_history.py` (byte for byte, so either implementation
//! reads the other's blocks), the limits, and what reads lines back.

use std::collections::{BTreeMap, HashSet};
use std::sync::Arc;

use super::emu::{size, wshift, FxMap, Last, Vt};
use super::*;

pub const RAW: &[u8; 4] = b"CVB1";
pub const RAW2: &[u8; 4] = b"CVB2";
pub const ZIP: &[u8; 4] = b"CVZ1";
const HEAD: usize = 32;
pub const BLOCK_BYTES: usize = 60000;
pub const BLOCK_ROWS: usize = 4096;
pub const MAX_RAW: usize = 16 << 20;

/// A warm row: the text of the line as `compact_row` of vt.py makes it
/// (UTF-8) and its style runs, pairs `(cells, style id)`.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct Warm {
    pub t: Box<[u8]>,
    pub r: Box<[u32]>,
}

/// A cold block: raw or compressed bytes of `n` rows from line `first`.
pub struct Block {
    pub first: i64,
    pub n: usize,
    pub data: Vec<u8>,
    /// changes with the data (the key of the decoded-block cache)
    id: u64,
    /// stays (what a block handed to the compress hook is known by)
    uid: u64,
}

/// What a block decodes to.
#[derive(Debug, PartialEq, Eq)]
pub struct Decoded {
    pub first: i64,
    pub rows: Vec<Warm>,
    pub styles: Vec<Style>,
    pub links: Vec<Vec<u32>>,
    /// row index -> cells, for the rows autowrap continued
    pub wraps: BTreeMap<u32, u32>,
}

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Stats {
    pub first: i64,
    pub top: i64,
    pub warm_rows: usize,
    pub warm_bytes: usize,
    pub cold_rows: usize,
    pub cold_bytes: usize,
    pub blocks: usize,
    pub raw_blocks: usize,
    pub pending_blocks: usize,
}

/// `(marks of history and main screen from history_first on, marks of the
/// alternate screen)`.
pub type WrapDump = (BTreeMap<i64, u32>, Option<BTreeMap<i64, u32>>);

/// The style runs of a row: pairs `(cells, style id)` without the default
/// style at the end.
pub fn runs_of(s: &[u32]) -> Box<[u32]> {
    let mut n = s.len();
    while n > 0 && s[n - 1] == 0 {
        n -= 1;
    }
    if n == 0 {
        return Box::default();
    }
    let mut out = Vec::new();
    let mut i = 0;
    while i < n {
        let id = s[i];
        let mut j = i + 1;
        while j < n && s[j] == id {
            j += 1;
        }
        out.push((j - i) as u32);
        out.push(id);
        i = j;
    }
    out.into()
}

/// The same for a row given as stretches `(cells, style id)`.
pub(super) fn runs_parts(parts: &[(usize, u32)]) -> Box<[u32]> {
    if parts.iter().all(|&(n, id)| n == 0 || id == 0) {
        return Box::default();
    }
    let mut out: Vec<u32> = Vec::new();
    for &(n, id) in parts {
        if n == 0 {
            continue;
        }
        let k = out.len();
        if k > 0 && out[k - 1] == id {
            out[k - 2] += n as u32;
        } else {
            out.push(n as u32);
            out.push(id);
        }
    }
    let k = out.len();
    if k > 0 && out[k - 1] == 0 {
        out.truncate(k - 2);
    }
    out.into()
}

fn le32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn rd32(b: &[u8], i: usize) -> u32 {
    u32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]])
}

fn cp_count(t: &[u8]) -> usize {
    t.iter().filter(|&&b| b & 0xC0 != 0x80).count()
}

/// `json.dumps` of a list of strings, as Python writes it.
fn json_links(links: &[Vec<u32>]) -> Vec<u8> {
    let mut out = vec![b'['];
    for (i, u) in links.iter().enumerate() {
        if i > 0 {
            out.extend_from_slice(b", ");
        }
        out.push(b'"');
        for &c in u {
            match c {
                0x22 => out.extend_from_slice(b"\\\""),
                0x5c => out.extend_from_slice(b"\\\\"),
                0x0a => out.extend_from_slice(b"\\n"),
                0x0d => out.extend_from_slice(b"\\r"),
                0x09 => out.extend_from_slice(b"\\t"),
                0x08 => out.extend_from_slice(b"\\b"),
                0x0c => out.extend_from_slice(b"\\f"),
                0x20..=0x7e => out.push(c as u8),
                _ if c < 0x10000 => out.extend_from_slice(format!("\\u{:04x}", c).as_bytes()),
                _ => {
                    let v = c - 0x10000;
                    out.extend_from_slice(
                        format!("\\u{:04x}\\u{:04x}", 0xd800 | (v >> 10), 0xdc00 | (v & 0x3ff)).as_bytes(),
                    );
                }
            }
        }
        out.push(b'"');
    }
    out.push(b']');
    out
}

/// A JSON list of strings; anything else is None.
fn parse_links(b: &[u8]) -> Option<Vec<Vec<u32>>> {
    let s = utf8_cps(b)?;
    let n = s.len();
    let ws = |i: &mut usize| {
        while *i < n && matches!(s[*i], 0x20 | 0x09 | 0x0a | 0x0d) {
            *i += 1;
        }
    };
    let mut i = 0;
    ws(&mut i);
    if i >= n || s[i] != 0x5b {
        return None;
    }
    i += 1;
    let mut out = Vec::new();
    ws(&mut i);
    if i < n && s[i] == 0x5d {
        i += 1;
    } else {
        loop {
            ws(&mut i);
            if i >= n || s[i] != 0x22 {
                return None;
            }
            i += 1;
            let mut u: Vec<u32> = Vec::new();
            loop {
                let c = *s.get(i)?;
                i += 1;
                if c == 0x22 {
                    break;
                }
                if c < 0x20 {
                    return None;
                }
                if c != 0x5c {
                    u.push(c);
                    continue;
                }
                let e = *s.get(i)?;
                i += 1;
                match e {
                    0x22 | 0x5c | 0x2f => u.push(e),
                    0x62 => u.push(8),
                    0x66 => u.push(12),
                    0x6e => u.push(10),
                    0x72 => u.push(13),
                    0x74 => u.push(9),
                    0x75 => {
                        let hex4 = |i: usize| -> Option<u32> {
                            let mut v = 0u32;
                            for k in 0..4 {
                                v = v * 16 + char::from_u32(*s.get(i + k)?)?.to_digit(16)?;
                            }
                            Some(v)
                        };
                        let mut v = hex4(i)?;
                        i += 4;
                        if (0xd800..0xdc00).contains(&v) && s.get(i) == Some(&0x5c) && s.get(i + 1) == Some(&0x75) {
                            if let Some(lo) = hex4(i + 2) {
                                if (0xdc00..0xe000).contains(&lo) {
                                    v = 0x10000 + ((v - 0xd800) << 10) + (lo - 0xdc00);
                                    i += 6;
                                }
                            }
                        }
                        u.push(v);
                    }
                    _ => return None,
                }
            }
            out.push(u);
            ws(&mut i);
            match s.get(i) {
                Some(0x2c) => i += 1,
                Some(0x5d) => {
                    i += 1;
                    break;
                }
                _ => return None,
            }
        }
    }
    ws(&mut i);
    if i != n {
        return None;
    }
    Some(out)
}

/// A raw block of `rows`, whose first line has the absolute number
/// `first`. `styles` and `links` are the pane's tables; the block gets its
/// own, with only what it uses. `wraps`: the pane's wrap marks by line.
pub fn pack_block(
    first: i64,
    rows: &[&Warm],
    styles: &[Style],
    links: &[Vec<u32>],
    wraps: &BTreeMap<i64, u32>,
) -> Vec<u8> {
    let n = rows.len();
    let mut wrap_bytes: Vec<u8> = Vec::new();
    let mut magic = RAW;
    let hit: Vec<(i64, u32)> = wraps.range(first..first + n as i64).map(|(&k, &w)| (k, w)).collect();
    if !hit.is_empty() {
        le32(&mut wrap_bytes, hit.len() as u32);
        for (k, w) in hit {
            le32(&mut wrap_bytes, (k - first) as u32);
            le32(&mut wrap_bytes, w);
        }
        magic = RAW2;
    }
    let mut local: Vec<Style> = vec![[0; 5]];
    let mut run_bytes: Vec<u8> = Vec::new();
    let link_bytes: Vec<u8>;
    if rows.iter().all(|w| w.r.is_empty()) {
        run_bytes.resize(4 * n, 0);
        link_bytes = b"[\"\"]".to_vec();
    } else {
        let mut ids: FxMap<u32, u32> = FxMap::default();
        ids.insert(0, 0);
        let mut lids: FxMap<u32, u32> = FxMap::default();
        let mut llist: Vec<Vec<u32>> = vec![Vec::new()];
        for w in rows {
            le32(&mut run_bytes, (w.r.len() >> 1) as u32);
            for pair in w.r.chunks(2) {
                let sid = pair[1];
                let lid = match ids.get(&sid) {
                    Some(&l) => l,
                    None => {
                        let mut st = styles.get(sid as usize).copied().unwrap_or([0; 5]);
                        if st[4] != 0 {
                            let link = match lids.get(&st[4]) {
                                Some(&l) => l,
                                None => {
                                    let l = llist.len() as u32;
                                    lids.insert(st[4], l);
                                    llist.push(links.get(st[4] as usize).cloned().unwrap_or_default());
                                    l
                                }
                            };
                            st[4] = link;
                        }
                        let l = local.len() as u32;
                        ids.insert(sid, l);
                        local.push(st);
                        l
                    }
                };
                le32(&mut run_bytes, pair[0]);
                le32(&mut run_bytes, lid);
            }
        }
        link_bytes = json_links(&llist);
    }
    let nt: usize = rows.iter().map(|w| w.t.len()).sum::<usize>() + n.saturating_sub(1);
    let mut out = Vec::with_capacity(HEAD + 20 * local.len() + link_bytes.len() + nt + run_bytes.len() + wrap_bytes.len());
    out.extend_from_slice(magic);
    out.extend_from_slice(&(first as u64).to_le_bytes());
    le32(&mut out, n as u32);
    le32(&mut out, local.len() as u32);
    le32(&mut out, link_bytes.len() as u32);
    le32(&mut out, nt as u32);
    le32(&mut out, run_bytes.len() as u32);
    for st in &local {
        for &v in st {
            le32(&mut out, v);
        }
    }
    out.extend_from_slice(&link_bytes);
    for (i, w) in rows.iter().enumerate() {
        if i > 0 {
            out.push(b'\n');
        }
        out.extend_from_slice(&w.t);
    }
    out.extend_from_slice(&run_bytes);
    out.extend_from_slice(&wrap_bytes);
    out
}

/// The compressed form of a raw block (a compressed one as it is).
pub fn compress_block(h: &mut dyn Host, data: &[u8]) -> Vec<u8> {
    if data.len() >= 4 && &data[..4] == ZIP {
        return data.to_vec();
    }
    let mut out = ZIP.to_vec();
    out.extend_from_slice(&h.deflate(data));
    out
}

/// `(first line, rows)` of a block, without unpacking a raw one.
pub fn block_info(h: &mut dyn Host, data: &[u8]) -> Result<(i64, usize), String> {
    let head: Vec<u8> = if data.len() >= 4 && &data[..4] == ZIP {
        h.inflate(&data[4..], HEAD)?.0
    } else {
        data[..data.len().min(HEAD)].to_vec()
    };
    if head.len() < HEAD || (&head[..4] != RAW && &head[..4] != RAW2) {
        return Err("not a scrollback block".into());
    }
    let first = u64::from_le_bytes(head[4..12].try_into().unwrap()) as i64;
    Ok((first, rd32(&head, 12) as usize))
}

/// A block, raw or compressed, decoded with nothing else at hand.
pub fn decode_block(h: &mut dyn Host, data: &[u8]) -> Result<Decoded, String> {
    let unzipped;
    let mut data = data;
    if data.len() >= 4 && &data[..4] == ZIP {
        let (raw, whole) = h.inflate(&data[4..], MAX_RAW).map_err(|e| format!("damaged scrollback block: {e}"))?;
        if !whole {
            return Err("scrollback block too large or cut".into());
        }
        unzipped = raw;
        data = &unzipped;
    }
    if data.len() < HEAD || (&data[..4] != RAW && &data[..4] != RAW2) {
        return Err("not a scrollback block".into());
    }
    let two = &data[..4] == RAW2;
    let first = u64::from_le_bytes(data[4..12].try_into().unwrap()) as i64;
    let n = rd32(data, 12) as usize;
    let ns = rd32(data, 16) as usize;
    let nl = rd32(data, 20) as usize;
    let nt = rd32(data, 24) as usize;
    let nr = rd32(data, 28) as usize;
    let mut p = HEAD;
    let end = p + 20 * ns + nl + nt + nr;
    let mut wraps = BTreeMap::new();
    if two {
        if data.len() < end || (data.len() - end) % 8 != 4 {
            return Err("scrollback block with wrong lengths".into());
        }
        let w = &data[end..];
        let cnt = rd32(w, 0) as usize;
        if w.len() / 4 != 1 + 2 * cnt {
            return Err("scrollback block with wrong wraps".into());
        }
        let mut last: i64 = -1;
        for i in 0..cnt {
            let (k, c) = (rd32(w, 4 + 8 * i), rd32(w, 8 + 8 * i));
            if !(last < k as i64 && (k as usize) < n) || c == 0 || c as usize > MAX_COLS {
                return Err("scrollback block with wrong wraps".into());
            }
            last = k as i64;
            wraps.insert(k, c);
        }
        data = &data[..end];
    }
    if end != data.len() || ns < 1 || nr % 4 != 0 {
        return Err("scrollback block with wrong lengths".into());
    }
    let mut styles: Vec<Style> = Vec::with_capacity(ns);
    for i in 0..ns {
        let mut st = [0u32; 5];
        for (k, v) in st.iter_mut().enumerate() {
            *v = rd32(data, p + 20 * i + 4 * k);
        }
        styles.push(st);
    }
    p += 20 * ns;
    let links = match parse_links(&data[p..p + nl]) {
        Some(l) if !l.is_empty() => l,
        _ => return Err("scrollback block with wrong tables".into()),
    };
    p += nl;
    let text = &data[p..p + nt];
    if utf8_cps(text).is_none() {
        return Err("damaged scrollback block: text".into());
    }
    // no cell holds a control character (vt_history.has_control)
    let ctl = |i: usize| -> bool {
        let b = text[i];
        (b < 0x20 && b != 0x0a && b != 0x1f) || b == 0x7f || (b == 0xC2 && text.get(i + 1).map_or(false, |&c| (0x80..=0x9f).contains(&c)))
    };
    if (0..text.len()).any(ctl) {
        return Err("scrollback block with a control character in a row".into());
    }
    let texts: Vec<&[u8]> = text.split(|&b| b == b'\n').collect();
    p += nt;
    if texts.len() != n {
        return Err("scrollback block with wrong tables".into());
    }
    // a row is never wider than the widest pane (vt_history.MAX_ROW_CELLS)
    if nt > MAX_COLS {
        for t in &texts {
            if t.len() > MAX_COLS {
                let cells = if t.first() == Some(&(SEP as u8)) { t.iter().filter(|&&b| b == SEP as u8).count() } else { cp_count(t) };
                if cells > MAX_COLS {
                    return Err("scrollback block with a row wider than a pane".into());
                }
            }
        }
    }
    for st in &styles {
        if st[4] as usize >= links.len() {
            return Err("scrollback block with a link out of range".into());
        }
    }
    let rb = &data[p..p + nr];
    let mut rows: Vec<Warm> = Vec::with_capacity(n);
    if nr == 4 * n && rb.iter().all(|&b| b == 0) {
        for t in texts {
            rows.push(Warm { t: t.into(), r: Box::default() });
        }
        return Ok(Decoded { first, rows, styles, links, wraps });
    }
    let total = nr / 4;
    let mut i = 0;
    for t in texts {
        if i >= total {
            return Err("scrollback block with short runs".into());
        }
        let c = rd32(rb, 4 * i) as usize * 2;
        i += 1;
        if c > 0 {
            if i + c > total {
                return Err("scrollback block with a style out of range".into());
            }
            let pairs: Vec<u32> = (0..c).map(|k| rd32(rb, 4 * (i + k))).collect();
            if pairs.chunks(2).any(|q| q[1] as usize >= ns) {
                return Err("scrollback block with a style out of range".into());
            }
            if pairs.chunks(2).map(|q| q[0] as u64).sum::<u64>() > MAX_COLS as u64 {
                return Err("scrollback block with a row wider than a pane".into());
            }
            rows.push(Warm { t: t.into(), r: pairs.into() });
            i += c;
        } else {
            rows.push(Warm { t: t.into(), r: Box::default() });
        }
    }
    if i != total {
        return Err("scrollback block with extra runs".into());
    }
    Ok(Decoded { first, rows, styles, links, wraps })
}

/// The glyph cells of a warm row's text, as code points per cell.
fn text_cells(t: &[u32]) -> Vec<&[u32]> {
    if t.first() == Some(&SEP) {
        t[1..].split(|&c| c == SEP).collect()
    } else {
        t.chunks(1).collect()
    }
}

/// A warm row's text as a person reads it.
pub fn plain_text(t: &[u32]) -> Vec<u32> {
    if t.first() == Some(&SEP) {
        t.iter().copied().filter(|&c| c != SEP).collect()
    } else {
        t.to_vec()
    }
}

fn warm_cps(t: &[u8]) -> Vec<u32> {
    utf8_cps(t).unwrap_or_default()
}

/// `vt.row_text`: the plain text of the cells `col0 .. col1 - 1` of a warm
/// row's text. `cells` is the row's wrap mark: when it is not 0 the row is
/// exactly that many cells, blanks at the end included.
pub fn row_text(text: &[u32], cells: usize, col0: usize, col1: Option<usize>) -> Vec<u32> {
    if text.first() == Some(&SEP) {
        let mut cl: Vec<Vec<u32>> = text[1..].split(|&c| c == SEP).map(|c| c.to_vec()).collect();
        if cells != 0 {
            let n = cl.len();
            if n < cells {
                cl.resize(cells, vec![BLANK]);
            } else if n > cells {
                if cl[cells].is_empty() {
                    cl[cells - 1] = vec![BLANK];
                }
                cl.truncate(cells);
            }
        }
        let mut col0 = col0;
        if 0 < col0 && col0 < cl.len() && cl[col0].is_empty() {
            col0 -= 1;
        }
        let e = col1.unwrap_or(cl.len()).min(cl.len());
        let mut out = Vec::new();
        if col0 < e {
            for c in &cl[col0..e] {
                out.extend_from_slice(c);
            }
        }
        return out;
    }
    let mut t: Vec<u32> = text.to_vec();
    if cells != 0 {
        t.resize(cells, BLANK);
    }
    let e = col1.unwrap_or(t.len()).min(t.len());
    if col0 < e {
        t[col0..e].to_vec()
    } else {
        Vec::new()
    }
}

impl Vt {
    // ---- rows and their warm form ------------------------------------------
    /// `_cells_compact`: the text of a glyph list as the warm tier keeps it.
    pub fn compact_cps(&self, g: &[Glyph]) -> Vec<u32> {
        if g.iter().all(|&c| c != CONT && c & CLUSTER == 0) {
            let mut n = g.len();
            while n > 0 && g[n - 1] == BLANK {
                n -= 1;
            }
            return g[..n].to_vec();
        }
        let mut n = g.len();
        while n > 0 && g[n - 1] == BLANK {
            n -= 1;
        }
        let mut out = Vec::with_capacity(2 * n + 1);
        out.push(SEP);
        for (i, &c) in g[..n].iter().enumerate() {
            if i > 0 {
                out.push(SEP);
            }
            self.clusters.push_text(c, &mut out);
        }
        out
    }

    /// `_cells_text`: the first `k` cells of a glyph list as a warm row's
    /// text; a wide glyph cut by `k` is a blank, as it is drawn.
    fn cells_text(&self, g: &[Glyph], k: usize) -> Vec<u32> {
        if g.len() > k {
            let mut cut = g[..k].to_vec();
            if k > 0 && g[k] == CONT {
                cut[k - 1] = BLANK;
            }
            return self.compact_cps(&cut);
        }
        self.compact_cps(g)
    }

    pub(super) fn warm_of(&self, r: &Row) -> Warm {
        let g = &r.g;
        let mut n = g.len();
        while n > 0 && g[n - 1] == BLANK {
            n -= 1;
        }
        // (every cell one ASCII character: the common row, and its text is its cells)
        let ascii = g[..n].iter().fold(true, |a, &c| a & (c.wrapping_sub(0x20) < 0x60));
        let t: Box<[u8]> = if ascii { g[..n].iter().map(|&c| c as u8).collect() } else { utf8_of(&self.compact_cps(g)).into() };
        Warm { t, r: runs_of(&r.s) }
    }

    /// `expand_row`: a row at least `cols` wide from a warm row. A cell of
    /// more than `MAX_CLUSTER` code points (no pane writes one; a snapshot
    /// or a block from elsewhere may hold it) is cut.
    pub fn expand_row(&mut self, t: &[u8], runs: &[u32], cols: usize, gen: i64) -> Row {
        let cps = warm_cps(t);
        let mut g: Vec<Glyph> = if cps.first() == Some(&SEP) {
            text_cells(&cps).into_iter().map(|c| self.clusters.glyph(&c[..c.len().min(MAX_CLUSTER)])).collect()
        } else {
            cps
        };
        let mut s: Vec<u32> = Vec::new();
        for q in runs.chunks(2) {
            // (the doors check this: a snapshot and a block are refused
            // when a row is wider than MAX_COLS; here it is the last line)
            let k = (q[0] as usize).min(MAX_COLS.saturating_sub(s.len()));
            s.resize(s.len() + k, q[1]);
        }
        let n = cols.max(g.len()).max(s.len());
        g.resize(n, BLANK);
        s.resize(n, 0);
        Row { g, s, gen }
    }

    // ---- limits -------------------------------------------------------------
    /// After a limit changed: the warm tier is flushed when it holds
    /// `hmax` rows, down to `hkeep`.
    pub(super) fn hlimits(&mut self) {
        self.hkeep = self.history_limit.min(self.warm_rows.saturating_mul(4));
        self.hslack = 16.max(1024.min(self.hkeep / 4));
        self.hmax = self.hkeep.saturating_add(self.hslack);
    }

    pub fn set_history(&mut self, h: &mut dyn Host, limit: Option<i64>, bytes: Option<i64>, warm: Option<i64>) {
        if let Some(v) = limit {
            self.history_limit = v.max(0);
        }
        if let Some(v) = bytes {
            self.history_bytes = v.max(0);
        }
        if let Some(v) = warm {
            self.warm_rows = v.max(0);
        }
        self.hlimits();
        self.hflush(h);
    }

    /// The oldest block leaves the memory: to the spill hook, or nowhere.
    fn evict(&mut self, h: &mut dyn Host) {
        if self.nraw == self.cold.len() {
            self.nraw -= 1;
        }
        let b = self.cold.pop_front().unwrap();
        self.cold_bytes -= b.data.len();
        if let Some(k) = self.hpend.iter().position(|&(_, uid)| uid == b.uid) {
            // it was handed out: its answer is no longer wanted
            self.hpend.remove(k);
            self.hpb -= b.data.len();
        }
        if self.spill_on {
            let z = compress_block(h, &b.data);
            if !h.spill(b.first, b.n as u32, &z) {
                self.spill_errors += 1;
            }
        }
    }

    /// Up to `limit` rows from the head of the warm tier become one raw
    /// block.
    fn pack(&mut self, limit: usize) {
        // block_rows: how many of the first `limit` rows make one block
        let n = self.warm.len().min(limit).min(BLOCK_ROWS);
        let mut acc = 0usize;
        let mut k = 0;
        for w in self.warm.iter().take(n) {
            acc += cp_count(&w.t) + 4 * w.r.len() + 5;
            if acc > BLOCK_BYTES {
                break;
            }
            k += 1;
        }
        let mut k = k.max(1);
        let data = loop {
            let rows: Vec<&Warm> = self.warm.iter().take(k).collect();
            let data = pack_block(self.hfirst, &rows, &self.styles, &self.links, &self.wm);
            if data.len() <= 65536 || k == 1 {
                break data;
            }
            k = (k / 2).max(1); // text that is three bytes a character
        };
        self.block_id += 1;
        self.cold_bytes += data.len();
        self.cold.push_back(Block { first: self.hfirst, n: k, data, id: self.block_id, uid: self.block_id });
        self.nraw += 1;
        self.warm.drain(..k);
        self.wforget(self.hfirst, self.hfirst + k as i64);
        self.hfirst += k as i64;
        self.left += k;
    }

    /// The lines `a .. b - 1` left the warm tier: so do their wrap marks.
    fn wforget(&mut self, a: i64, b: i64) {
        if self.wm.is_empty() || b <= a {
            return;
        }
        let gone: Vec<i64> = self.wm.range(a..b).map(|(&k, _)| k).collect();
        for k in gone {
            self.wm.remove(&k);
        }
    }

    fn compress_one(&mut self, h: &mut dyn Host) {
        let i = self.cold.len() - self.nraw;
        let z = compress_block(h, &self.cold[i].data);
        self.block_id += 1;
        let b = &mut self.cold[i];
        self.cold_bytes -= b.data.len();
        b.data = z;
        b.id = self.block_id;
        self.cold_bytes += b.data.len();
        self.nraw -= 1;
    }

    /// Hold the history to its limits (`Vt._hflush`).
    pub(super) fn hflush(&mut self, h: &mut dyn Host) {
        let low = self.top.saturating_sub(self.history_limit);
        while !self.cold.is_empty() && self.cold[0].first + self.cold[0].n as i64 <= low {
            self.evict(h);
        }
        if !self.spill_on && self.cold.is_empty() && self.hfirst < low {
            let d = ((low - self.hfirst) as usize).min(self.warm.len());
            self.warm.drain(..d);
            self.wforget(self.hfirst, self.hfirst + d as i64);
            self.hfirst += d as i64;
            self.left += d;
        }
        let keep = self.hkeep;
        let small = self.hslack / 2;
        while self.warm.len() as i64 - keep > small {
            self.pack((self.warm.len() as i64 - keep) as usize);
        }
        while !self.cold.is_empty() && self.cold[0].first + self.cold[0].n as i64 <= low {
            self.evict(h);
        }
        if (self.cold_bytes - self.hpb) as i64 > self.history_bytes && !self.cold.is_empty() {
            self.hsqueeze(h);
        }
    }

    /// The cold tier is over `history_bytes`: raw blocks are compressed
    /// (handed out when there is somebody to do it and fewer than
    /// `PENDING_MAX` are out), then the oldest blocks leave. A block handed
    /// out counts nothing here: its size is not known yet.
    pub fn hsqueeze(&mut self, h: &mut dyn Host) {
        self.hbusy = true;
        while (self.cold_bytes - self.hpb) as i64 > self.history_bytes && !self.cold.is_empty() {
            if self.nraw == 0 {
                self.evict(h);
            } else if self.compress_on && self.hpend.len() < PENDING_MAX {
                self.hand_out(h);
            } else {
                self.compress_one(h);
            }
        }
        self.hbusy = false;
    }

    /// The oldest raw block of the tail goes to the compress hook; it
    /// stays in the history, raw, until `compressed` brings its other form.
    fn hand_out(&mut self, h: &mut dyn Host) {
        let i = self.cold.len() - self.nraw;
        self.htok += 1;
        let tok = self.htok;
        self.nraw -= 1;
        self.hpend.push((tok, self.cold[i].uid));
        self.hpb += self.cold[i].data.len();
        let pending: Vec<u64> = self.hpend.iter().map(|p| p.0).collect();
        let ok = h.compress_out(tok, &self.cold[i].data, &pending);
        // (an answer given inside the hook: the Python class takes it there)
        for (t, data) in h.answers() {
            self.compressed(h, t, data.as_deref());
        }
        if !ok {
            // a failing worker must not stop the pane
            self.compress_errors += 1;
            self.compressed(h, tok, None);
        }
    }

    /// The answer to the compress hook: `block` is the compressed form of
    /// the raw block that went out with `token`, or None (the caller gave
    /// up: the block is compressed here). True when the block took its
    /// compressed form; false when it had left the history in the meantime
    /// or the token is not one of this pane's.
    pub fn compressed(&mut self, h: &mut dyn Host, token: u64, block: Option<&[u8]>) -> bool {
        let Some(k) = self.hpend.iter().position(|&(t, _)| t == token) else {
            return false;
        };
        let (_, uid) = self.hpend.remove(k);
        let Some(i) = self.cold.iter().position(|b| b.uid == uid) else {
            return false;
        };
        let raw_len = self.cold[i].data.len();
        self.hpb -= raw_len;
        let mut data: Option<Vec<u8>> = None;
        if let Some(z) = block {
            let ok = z.len() >= 4 && &z[..4] == ZIP && block_info(h, z).ok() == Some((self.cold[i].first, self.cold[i].n));
            if ok {
                data = Some(z.to_vec());
            } else {
                self.compress_errors += 1; // not that block: made here
            }
        }
        let data = match data {
            Some(d) => d,
            None => compress_block(h, &self.cold[i].data),
        };
        self.block_id += 1;
        let new_id = self.block_id;
        let b = &mut self.cold[i];
        let old_id = b.id;
        b.data = data;
        b.id = new_id;
        self.cold_bytes = self.cold_bytes - raw_len + b.data.len();
        if let Some((cid, _)) = self.hcache.as_mut() {
            if *cid == old_id {
                *cid = new_id; // the same rows
            }
        }
        if (self.cold_bytes - self.hpb) as i64 > self.history_bytes && !self.hbusy {
            self.hsqueeze(h);
        }
        true
    }

    /// The blocks that are out with the compress hook: (token, index in
    /// `cold`), in the order they went out.
    pub fn pending_blocks(&self) -> Vec<(u64, usize)> {
        self.hpend.iter().filter_map(|&(tok, uid)| self.cold.iter().position(|b| b.uid == uid).map(|i| (tok, i))).collect()
    }

    /// Raw bytes of those blocks.
    pub fn pending_bytes(&self) -> usize {
        self.hpb
    }

    /// One step of work for an idle moment; true while there is more.
    pub fn housekeep(&mut self, h: &mut dyn Host) -> bool {
        let mut over = self.warm.len() as i64 - self.warm_rows;
        if self.nraw > 0 {
            self.compress_one(h);
        } else if over > self.hslack / 2 {
            self.pack(over as usize);
            self.compress_one(h);
            over = self.warm.len() as i64 - self.warm_rows;
        } else {
            return false;
        }
        if (self.cold_bytes - self.hpb) as i64 > self.history_bytes {
            self.hflush(h);
        }
        self.nraw > 0 || over > self.hslack / 2
    }

    /// `CSI 3 J`: the scrollback is gone (it is not spilled).
    pub(super) fn hclear(&mut self) {
        self.warm.clear();
        self.wforget(self.hfirst, self.top);
        self.hfirst = self.top;
        self.cold.clear();
        self.cold_bytes = 0;
        self.nraw = 0;
        self.hpend.clear(); // their answers are dropped
        self.hpb = 0;
        self.hcache = None;
        self.epoch += 1;
    }

    /// Absolute number of the oldest line of history in memory.
    pub fn history_first(&self) -> i64 {
        let first = self.cold.front().map_or(self.hfirst, |b| b.first);
        first.max(self.top.saturating_sub(self.history_limit))
    }

    /// The decoded rows of cold block `i`; the last one is kept.
    fn block(&mut self, h: &mut dyn Host, i: usize) -> Result<Arc<Decoded>, String> {
        let id = self.cold[i].id;
        if let Some((cid, d)) = &self.hcache {
            if *cid == id {
                return Ok(d.clone());
            }
        }
        let d = Arc::new(decode_block(h, &self.cold[i].data)?);
        self.hcache = Some((id, d.clone()));
        Ok(d)
    }

    fn hspan(&self, first: Option<i64>, count: Option<i64>) -> (i64, i64) {
        let lo = self.history_first();
        let first = first.unwrap_or(lo);
        let a = first.max(lo);
        let b = match count {
            None => self.top,
            Some(c) => self.top.min(first.saturating_add(c)),
        };
        (a, b)
    }

    /// The stored pieces of the history lines `a .. b - 1`: the rows, and
    /// the block they are from (None: rows over the pane's own tables).
    fn hparts(&mut self, h: &mut dyn Host, a: i64, b: i64) -> Result<Vec<(Vec<Warm>, Option<Arc<Decoded>>)>, String> {
        let mut out = Vec::new();
        for i in 0..self.cold.len() {
            let (first, end) = (self.cold[i].first, self.cold[i].first + self.cold[i].n as i64);
            if end <= a {
                continue;
            }
            if first >= b {
                break;
            }
            let d = self.block(h, i)?;
            let lo = (a.max(first) - first) as usize;
            let hi = ((b.min(end) - first) as usize).min(d.rows.len());
            out.push((d.rows[lo.min(hi)..hi].to_vec(), Some(d)));
        }
        let wf = self.hfirst;
        let wa = a.max(wf) - wf;
        let wb = (b - wf).min(self.warm.len() as i64);
        if wb > wa {
            out.push((self.warm.range(wa as usize..wb as usize).cloned().collect(), None));
        }
        Ok(out)
    }

    /// The history lines `first .. first + count - 1` as plain text.
    pub fn history_text(&mut self, h: &mut dyn Host, first: Option<i64>, count: Option<i64>) -> Result<Vec<Vec<u32>>, String> {
        let (a, b) = self.hspan(first, count);
        let mut out = Vec::new();
        for (rows, _) in self.hparts(h, a, b)? {
            out.extend(rows.iter().map(|w| plain_text(&warm_cps(&w.t))));
        }
        Ok(out)
    }

    /// The same lines as rows of this pane (the styles of a cold block are
    /// added to the pane's table).
    pub fn history_rows(&mut self, h: &mut dyn Host, first: Option<i64>, count: Option<i64>) -> Result<Vec<Row>, String> {
        let (a, b) = self.hspan(first, count);
        let cols = self.cols;
        let mut out = Vec::new();
        for (rows, blk) in self.hparts(h, a, b)? {
            let Some(d) = blk else {
                for w in &rows {
                    out.push(self.expand_row(&w.t, &w.r, cols, 0));
                }
                continue;
            };
            let mut ids: Option<Vec<u32>> = None;
            for w in &rows {
                let mut row = self.expand_row(&w.t, &w.r, cols, 0);
                if !w.r.is_empty() {
                    if ids.is_none() {
                        let lmap: Vec<u32> = d.links.iter().map(|u| self.link_id(u)).collect();
                        ids = Some(
                            d.styles
                                .iter()
                                .map(|st| self.intern_style([st[0], st[1], st[2], st[3], lmap[st[4] as usize]]))
                                .collect(),
                        );
                    }
                    let ids = ids.as_ref().unwrap();
                    for v in row.s.iter_mut() {
                        *v = ids[*v as usize];
                    }
                }
                out.push(row);
            }
        }
        Ok(out)
    }

    /// Rows by absolute line number across the history and the main
    /// screen: `(first line returned, rows)`.
    pub fn lines(&mut self, h: &mut dyn Host, first: i64, count: i64) -> Result<(i64, Vec<Row>), String> {
        self.clusters_gc(false);
        let lo = self.history_first();
        let a = first.max(lo);
        let b = first.saturating_add(count);
        let mut out = if a < self.top { self.history_rows(h, Some(a), Some((b.min(self.top) - a).max(0)))? } else { Vec::new() };
        if b > self.top {
            let y0 = (a.max(self.top) - self.top) as usize;
            let y1 = ((b - self.top) as usize).min(self.main.len());
            for y in y0..y1 {
                out.push(self.main[y].clone());
            }
        }
        Ok((a, out))
    }

    /// `(text, cells)` of the lines `a .. b - 1` of the history and the
    /// main screen: the text as the warm tier keeps it, and the wrap mark.
    fn wrows(&mut self, h: &mut dyn Host, a: i64, b: i64) -> Result<Vec<(Vec<u32>, u32)>, String> {
        let top = self.top;
        let mut out = Vec::new();
        for i in 0..self.cold.len() {
            let (first, end) = (self.cold[i].first, self.cold[i].first + self.cold[i].n as i64);
            if end <= a {
                continue;
            }
            if first >= b {
                break;
            }
            let d = self.block(h, i)?;
            for k in (a.max(first) - first)..(b.min(end) - first) {
                let w = d.wraps.get(&(k as u32)).copied().unwrap_or(0);
                out.push((warm_cps(&d.rows[k as usize].t), w));
            }
        }
        let wf = self.hfirst;
        for n in a.max(wf)..b.min(top) {
            out.push((warm_cps(&self.warm[(n - wf) as usize].t), self.wm.get(&n).copied().unwrap_or(0)));
        }
        let cols = self.cols;
        for n in a.max(top)..b.min(top + self.main.len() as i64) {
            let w = self.wm.get(&n).copied().unwrap_or(0);
            let k = if w != 0 { w as usize } else { cols };
            out.push((self.cells_text(&self.main[(n - top) as usize].g, k), w));
        }
        Ok(out)
    }

    /// The same for the rows `a .. b - 1` of the screen shown.
    fn wrows_screen(&self, a: i64, b: i64) -> Vec<(Vec<u32>, u32)> {
        let base = self.wr_base();
        let wr = if self.on_alt { &self.wa } else { &self.wm };
        let rows = self.screen();
        let cols = self.cols;
        let mut out = Vec::new();
        for y in a.max(0)..b.min(rows.len() as i64) {
            let w = wr.get(&(base + y)).copied().unwrap_or(0);
            let k = if w != 0 { w as usize } else { cols };
            out.push((self.cells_text(&rows[y as usize].g, k), w));
        }
        out
    }

    /// True when the line continues on the next row: autowrap took the
    /// cursor there. With `screen`, `line` is a row of the screen shown.
    pub fn row_wrapped(&mut self, h: &mut dyn Host, line: i64, screen: bool) -> Result<bool, String> {
        if screen {
            let wr = if self.on_alt { &self.wa } else { &self.wm };
            return Ok(0 <= line && line < self.rows as i64 && wr.contains_key(&(self.wr_base() + line)));
        }
        if line < self.history_first() {
            return Ok(false);
        }
        if line >= self.hfirst {
            return Ok(self.wm.contains_key(&line));
        }
        for i in 0..self.cold.len() {
            let first = self.cold[i].first;
            if first <= line && line < first + self.cold[i].n as i64 {
                return Ok(self.block(h, i)?.wraps.contains_key(&((line - first) as u32)));
            }
        }
        Ok(false)
    }

    /// `Vt.text_range`.
    pub fn text_range(
        &mut self,
        h: &mut dyn Host,
        line0: i64,
        col0: i64,
        line1: i64,
        col1: i64,
        screen: bool,
    ) -> Result<Vec<u32>, String> {
        let (lo, hi) = if screen { (0, self.rows as i64) } else { (self.history_first(), self.top + self.main.len() as i64) };
        let (mut line0, mut col0, mut line1) = (line0, col0, line1);
        let mut col1 = Some(col1);
        if line0 < lo {
            line0 = lo;
            col0 = 0;
        }
        if line1 >= hi {
            line1 = hi - 1;
            col1 = None;
        } else if col1.unwrap() < 0 {
            col1 = Some(0);
        }
        if col0 < 0 {
            col0 = 0;
        }
        if line1 < line0 || (line1 == line0 && col1.map_or(false, |c| c <= col0)) {
            return Ok(Vec::new());
        }
        let src = if screen { self.wrows_screen(line0, line1 + 1) } else { self.wrows(h, line0, line1 + 1)? };
        let mut out = Vec::new();
        let mut n = line0;
        for (t, w) in src {
            if n == line0 || n == line1 {
                let c0 = if n == line0 { col0 as usize } else { 0 };
                let c1 = if n == line1 { col1.map(|c| c as usize) } else { None };
                out.extend(row_text(&t, w as usize, c0, c1));
            } else if w != 0 || t.first() == Some(&SEP) {
                out.extend(row_text(&t, w as usize, 0, None));
            } else {
                out.extend(t);
            }
            if w == 0 && n < line1 {
                out.push(0x0a);
            }
            n += 1;
        }
        Ok(out)
    }

    /// `Vt.logical_lines`: `(line, rows, text)` per whole line.
    pub fn logical_lines(
        &mut self,
        h: &mut dyn Host,
        first: Option<i64>,
        count: Option<i64>,
    ) -> Result<Vec<(i64, i64, Vec<u32>)>, String> {
        let lo = self.history_first();
        let hi = self.top + self.main.len() as i64;
        let first = first.unwrap_or(lo);
        let a = first.max(lo);
        let b = match count {
            None => hi,
            Some(c) => hi.min(first.saturating_add(c)),
        };
        let mut out = Vec::new();
        let mut parts: Vec<u32> = Vec::new();
        let mut start = a;
        let mut n = a;
        for (t, w) in self.wrows(h, a, b)? {
            if w != 0 || t.first() == Some(&SEP) {
                parts.extend(row_text(&t, w as usize, 0, None));
            } else {
                parts.extend(t);
            }
            n += 1;
            if w == 0 || n == b {
                out.push((start, n - start, std::mem::take(&mut parts)));
                start = n;
            }
        }
        Ok(out)
    }

    /// The wrap marks as tests compare them, whatever tier a line is in.
    pub fn wrap_dump(&mut self, h: &mut dyn Host) -> Result<WrapDump, String> {
        let lo = self.history_first();
        let mut out = BTreeMap::new();
        for i in 0..self.cold.len() {
            let d = self.block(h, i)?;
            for (&k, &w) in &d.wraps {
                if d.first + k as i64 >= lo {
                    out.insert(d.first + k as i64, w);
                }
            }
        }
        for (&n, &w) in &self.wm {
            if n >= lo {
                out.insert(n, w);
            }
        }
        Ok((out, if self.on_alt { Some(self.wa.clone()) } else { None }))
    }

    /// `(first line, plain text of each line)` per stored piece.
    pub fn history_chunks(&mut self, h: &mut dyn Host) -> Result<Vec<(i64, Vec<Vec<u32>>)>, String> {
        let (a, b) = self.hspan(None, None);
        let mut n = a;
        let mut out = Vec::new();
        for (rows, _) in self.hparts(h, a, b)? {
            let k = rows.len() as i64;
            out.push((n, rows.iter().map(|w| plain_text(&warm_cps(&w.t))).collect()));
            n += k;
        }
        Ok(out)
    }

    pub fn history_stats(&self) -> Stats {
        Stats {
            first: self.history_first(),
            top: self.top,
            warm_rows: self.warm.len(),
            warm_bytes: self.warm.iter().map(|w| w.t.len() + 4 * w.r.len() + 32).sum::<usize>(),
            cold_rows: self.cold.iter().map(|b| b.n).sum(),
            cold_bytes: self.cold_bytes,
            blocks: self.cold.len(),
            raw_blocks: self.nraw + self.hpend.len(),
            pending_blocks: self.hpend.len(),
        }
    }

    /// The history as `(cells, styles)` per line, the styles with the link
    /// as its URL: the same whatever tier a line is in.
    #[allow(clippy::type_complexity)]
    pub fn hist_dump(&mut self, h: &mut dyn Host) -> Result<Vec<(Vec<Vec<u32>>, Vec<([u32; 4], Vec<u32>)>)>, String> {
        let (a, b) = self.hspan(None, None);
        let mut out = Vec::new();
        for (rows, blk) in self.hparts(h, a, b)? {
            for w in &rows {
                let cps = warm_cps(&w.t);
                // (cut as `expand_row` cuts, which the Python class reads these rows with)
                let cells: Vec<Vec<u32>> = text_cells(&cps).into_iter().map(|c| c[..c.len().min(MAX_CLUSTER)].to_vec()).collect();
                let mut st = Vec::new();
                for q in w.r.chunks(2) {
                    let s = match &blk {
                        Some(d) => (d.styles[q[1] as usize], &d.links),
                        None => (self.styles[q[1] as usize], &self.links),
                    };
                    let one = ([s.0[0], s.0[1], s.0[2], s.0[3]], s.1[s.0[4] as usize].clone());
                    for _ in 0..q[0] {
                        st.push(one.clone());
                    }
                }
                let n = cells.len().max(st.len());
                let mut cells = cells;
                cells.resize(n, vec![BLANK]);
                st.resize(n, ([0; 4], Vec::new()));
                out.push((cells, st));
            }
        }
        Ok(out)
    }

    /// The id of a hyperlink target in the pane's link table; 0 (no link)
    /// for a new one the table has no room for: `MAX_LINKS` entries,
    /// `MAX_LINK_BYTES` of text. (A target is held twice, as the key of
    /// `lids` and as the entry of `links`; the budget counts it once.)
    pub fn link_id(&mut self, url: &[u32]) -> u32 {
        if let Some(&l) = self.lids.get(url) {
            return l;
        }
        if self.links.len() >= MAX_LINKS || url.len() > MAX_URL {
            return 0;
        }
        let n = self.link_bytes + 4 * url.len();
        if n > MAX_LINK_BYTES {
            return 0;
        }
        let l = self.links.len() as u32;
        self.lids.insert(url.to_vec(), l);
        self.links.push(url.to_vec());
        self.link_bytes = n;
        l
    }

    /// Renumber the style table to the styles still in use, when it holds
    /// more than twice as many (`Vt._compact_styles`).
    pub(super) fn compact_styles(&mut self) {
        self.left = 0;
        let mut used: HashSet<u32> = HashSet::new();
        for r in self.main.iter().chain(self.alt.iter().flatten()) {
            let mut last = u32::MAX;
            for &s in &r.s {
                if s != last {
                    used.insert(s);
                    last = s;
                }
            }
        }
        for w in &self.warm {
            for q in w.r.chunks(2) {
                used.insert(q[1]);
            }
        }
        used.insert(0);
        used.insert(self.sid);
        for sv in self.saved.iter().flatten() {
            used.insert(sv.sid);
        }
        let mut used_links: HashSet<u32> = used.iter().map(|&i| self.styles[i as usize][4]).collect();
        used_links.insert(0);
        let (ns, nl) = (self.styles.len(), self.links.len());
        if ns <= 2 * used.len() && !(nl > self.links_at && nl > 2 * used_links.len()) {
            self.compact_at = STYLE_LIMIT.max(2 * ns);
            self.links_at = self.links_at.max(2 * nl);
            return;
        }
        let mut order: Vec<u32> = used.into_iter().collect();
        order.sort_unstable();
        let mut remap = vec![0u32; ns];
        for (i, &o) in order.iter().enumerate() {
            remap[o as usize] = i as u32;
        }
        let mut lorder: Vec<u32> = used_links.into_iter().collect();
        lorder.sort_unstable();
        let mut lremap = vec![0u32; nl];
        for (i, &o) in lorder.iter().enumerate() {
            lremap[o as usize] = i as u32;
        }
        self.links = lorder.iter().map(|&i| std::mem::take(&mut self.links[i as usize])).collect();
        self.lids = self.links.iter().enumerate().map(|(i, u)| (u.clone(), i as u32)).collect();
        self.link_bytes = 4 * self.links.iter().map(|u| u.len()).sum::<usize>();
        self.links_at = 4096.max(2 * lorder.len());
        let styles: Vec<Style> = order
            .iter()
            .map(|&i| {
                let st = self.styles[i as usize];
                [st[0], st[1], st[2], st[3], lremap[st[4] as usize]]
            })
            .collect();
        self.sids = styles.iter().enumerate().map(|(i, st)| (*st, i as u32)).collect();
        self.styles = styles;
        for r in self.main.iter_mut().chain(self.alt.iter_mut().flatten()) {
            for s in r.s.iter_mut() {
                *s = remap[*s as usize];
            }
        }
        for w in self.warm.iter_mut() {
            for q in w.r.chunks_mut(2) {
                q[1] = remap[q[1] as usize];
            }
        }
        self.sid = remap[self.sid as usize];
        for sv in self.saved.iter_mut().flatten() {
            sv.sid = remap[sv.sid as usize];
        }
        self.sgrc.clear();
        self.bmap.clear();
        self.bmap.insert(0, 0);
        self.compact_at = STYLE_LIMIT.max(2 * self.styles.len());
        self.epoch += 1;
        self.misc = true;
    }

    // ---- size ---------------------------------------------------------------
    /// A new size, without reflow (`Vt.resize`).
    pub fn resize(&mut self, cols: i64, rows: i64) {
        let (cols, rows) = size(cols, rows);
        if cols == self.cols && rows == self.rows {
            return;
        }
        let old_rows = self.rows;
        let old_cols = self.cols;
        self.gen += 1;
        self.g = self.gen;
        self.cols = cols;
        self.bmap.clear();
        self.bmap.insert(0, 0);
        if rows != old_rows {
            if self.on_alt {
                let mcy = self.saved[0].map_or(self.cy, |sv| sv.cy);
                let mcy = self.resize_rows(mcy.min(old_rows - 1), rows, true);
                if let Some(sv) = self.saved[0].as_mut() {
                    sv.cy = mcy;
                }
                self.cy = self.resize_rows(self.cy, rows, false);
            } else {
                self.cy = self.resize_rows(self.cy, rows, true);
            }
            self.rows = rows;
        }
        let g = self.g;
        for r in self.main.iter_mut().chain(self.alt.iter_mut().flatten()) {
            if r.g.len() < cols {
                r.g.resize(cols, BLANK);
                r.s.resize(cols, 0);
            }
            r.gen = g;
        }
        self.rtop = 0;
        self.rbot = rows - 1;
        if self.cx >= cols {
            self.cx = cols - 1;
        }
        self.wrap = false;
        self.tabs.retain(|&t| t < cols);
        let from = 8.max(old_cols + 7 - (old_cols + 7) % 8);
        self.tabs.extend((from..cols).step_by(8));
        self.upd();
        self.epoch += 1;
        self.clusters_gc(false);
    }

    /// Give a grid the new height; returns the cursor row.
    fn resize_rows(&mut self, cy: usize, rows: usize, main: bool) -> usize {
        let old = if main { self.main.len() } else { self.alt.as_ref().unwrap().len() };
        let mut cy = cy as i64;
        if rows < old {
            let mut d = old - rows;
            let below = d.min(old - 1 - cy as usize);
            if below > 0 {
                let grid = if main { &mut self.main } else { self.alt.as_mut().unwrap() };
                grid.truncate(old - below);
                let lim = (if main { self.top } else { 0 }) + (old - below) as i64;
                let wr = if main { &mut self.wm } else { &mut self.wa };
                wr.split_off(&lim);
            }
            d -= below;
            if d > 0 {
                if main {
                    for _ in 0..d {
                        let r = self.main.pop_front().unwrap();
                        let w = self.warm_of(&r);
                        self.warm.push_back(w);
                    }
                    self.top += d as i64;
                } else {
                    if !self.wa.is_empty() {
                        wshift(&mut self.wa, 0, old as i64, -(d as i64));
                    }
                    self.alt.as_mut().unwrap().drain(..d);
                }
                cy -= d as i64;
            }
        } else if rows > old {
            let d = rows - old;
            let k = if main { d.min(self.warm.len()).min((self.top - self.history_first()).max(0) as usize) } else { 0 };
            if k > 0 {
                let (cols, g) = (self.cols, self.g);
                for _ in 0..k {
                    let w = self.warm.pop_back().unwrap();
                    let r = self.expand_row(&w.t, &w.r, cols, g);
                    self.main.push_front(r);
                }
                self.top -= k as i64;
                cy += k as i64;
            }
            let more = self.plain_rows(d - k);
            let grid = if main { &mut self.main } else { self.alt.as_mut().unwrap() };
            grid.extend(more);
        }
        cy.clamp(0, rows as i64 - 1) as usize
    }

    /// The visible rows as code points, cut at the pane width.
    pub fn screen_text(&self) -> Vec<Vec<u32>> {
        let cols = self.cols;
        self.screen()
            .iter()
            .map(|r| {
                let mut out = Vec::with_capacity(cols);
                for &g in &r.g[..cols] {
                    self.clusters.push_text(g, &mut out);
                }
                out
            })
            .collect()
    }

    /// What REP repeats, for a snapshot: a string, or cells.
    pub fn last_cells(&self) -> Option<Result<u32, Vec<Vec<u32>>>> {
        match self.last {
            Last::None => None,
            Last::Chr(c) => Some(Ok(c)),
            Last::Cell(g) => Some(Err(vec![self.clusters.text(g)])),
            Last::Wide(g) => Some(Err(vec![self.clusters.text(g), Vec::new()])),
        }
    }

    /// Become what a snapshot holds: grids and warm rows as warm rows.
    #[allow(clippy::too_many_arguments)]
    pub fn load_rows(&mut self, main: &[(Warm, i64)], alt: Option<&[(Warm, i64)]>, warm: Vec<Warm>, cold: Vec<(i64, usize, Vec<u8>)>) {
        let cols = self.cols;
        self.main = main.iter().map(|(w, g)| self.expand_row(&w.t, &w.r, cols, *g)).collect();
        self.alt = alt.map(|a| a.iter().map(|(w, g)| self.expand_row(&w.t, &w.r, cols, *g)).collect());
        self.on_alt = self.alt.is_some();
        self.warm = warm.into();
        self.cold.clear();
        self.cold_bytes = 0;
        for (first, n, data) in cold {
            self.block_id += 1;
            self.cold_bytes += data.len();
            self.cold.push_back(Block { first, n, data, id: self.block_id, uid: self.block_id });
        }
        self.hpend.clear();
        self.hpb = 0;
        self.hcache = None;
    }

    /// Piece `i` of the history as `(first line, plain text of each
    /// line)`; None past the last piece.
    #[allow(clippy::type_complexity)]
    pub fn history_chunk(&mut self, h: &mut dyn Host, i: usize) -> Result<Option<(i64, Vec<Vec<u32>>)>, String> {
        let (a, b) = self.hspan(None, None);
        let mut k = 0;
        for j in 0..self.cold.len() {
            let (first, end) = (self.cold[j].first, self.cold[j].first + self.cold[j].n as i64);
            if end <= a {
                continue;
            }
            if first >= b {
                break;
            }
            if k == i {
                let d = self.block(h, j)?;
                let lo = (a.max(first) - first) as usize;
                let hi = ((b.min(end) - first) as usize).min(d.rows.len());
                let rows = d.rows[lo.min(hi)..hi].iter().map(|w| plain_text(&warm_cps(&w.t))).collect();
                return Ok(Some((a.max(first), rows)));
            }
            k += 1;
        }
        let wf = self.hfirst;
        let wa = a.max(wf) - wf;
        let wb = (b - wf).min(self.warm.len() as i64);
        if wb > wa && k == i {
            let rows = self.warm.range(wa as usize..wb as usize).map(|w| plain_text(&warm_cps(&w.t))).collect();
            return Ok(Some((a.max(wf), rows)));
        }
        Ok(None)
    }

    /// `(state, parameter characters, intermediates, string length)` of
    /// the parser.
    pub fn parser_state(&self) -> (u8, &[u8], &[u8], usize) {
        (self.p.st, &self.p.pbuf, &self.p.ibuf, self.p.sbuf.len())
    }

    /// After `styles` was replaced: the link table, and the indexes of both.
    pub fn set_tables(&mut self, links: Vec<Vec<u32>>) {
        self.sids = self.styles.iter().enumerate().map(|(i, st)| (*st, i as u32)).collect();
        self.lids = links.iter().enumerate().map(|(i, u)| (u.clone(), i as u32)).collect();
        self.link_bytes = 4 * links.iter().map(|u| u.len()).sum::<usize>();
        self.links = links;
    }

    pub fn warm_row(&self, r: &Row) -> Warm {
        self.warm_of(r)
    }

    /// After the fields of a snapshot were set: what follows from them.
    pub fn finish_load(&mut self) {
        self.g = self.gen + 1;
        self.cx = self.cx.min(self.cols - 1);
        self.cy = self.cy.min(self.rows - 1);
        if !(self.rtop < self.rbot && self.rbot < self.rows) {
            self.rtop = 0;
            self.rbot = self.rows - 1;
        }
        self.nraw = self.nraw.min(self.cold.len());
        if (self.sid as usize) >= self.styles.len() {
            self.sid = 0;
        }
        // a style of a snapshot that names a link the table does not have
        // (the Python class would fail when it reads it): no link
        let nl = self.links.len() as u32;
        if self.styles.iter().any(|st| st[4] >= nl) {
            for st in self.styles.iter_mut() {
                if st[4] >= nl {
                    st[4] = 0;
                }
            }
            self.sids = self.styles.iter().enumerate().rev().map(|(i, st)| (*st, i as u32)).collect();
        }
        self.gl &= 1;
        self.marks_total = self.marks.len() as u64;
        self.tabs.retain(|&t| t < self.cols);
        self.hlimits();
        self.upd();
    }

    /// The glyph of a cell's text (for `load_rows` callers and tests).
    pub fn glyph_of(&mut self, t: &[u32]) -> Glyph {
        self.clusters.glyph(t)
    }

}

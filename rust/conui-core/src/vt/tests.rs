//! Unit cases of the U3 tests (tests/test_conui_vt_*.py), on the Rust
//! emulator alone. The stand-in host has a few Unicode ranges, zlib in
//! stored blocks and a plain base64; the real one is Python (conui-py), and
//! the differential fuzz there compares the two emulators.

use super::*;

#[derive(Default)]
pub struct Fake {
    pub spilled: Vec<(i64, u32, Vec<u8>)>,
    pub out: Vec<(u64, Vec<u8>)>,
}

impl Host for Fake {
    fn props(&mut self, c: u32) -> u8 {
        let comb = matches!(c, 0x0300..=0x036F | 0x20D0..=0x20FF);
        let wide = matches!(c, 0x1100..=0x115F | 0x2E80..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF | 0xFF00..=0xFF60 | 0x1F300..=0x1F64F | 0x1F900..=0x1F9FF);
        (comb as u8) | ((wide as u8) << 1)
    }
    fn deflate(&mut self, raw: &[u8]) -> Vec<u8> {
        let mut out = vec![0x78, 0x01];
        let mut chunks = raw.chunks(65535).peekable();
        if chunks.peek().is_none() {
            out.extend_from_slice(&[1, 0, 0, 0xff, 0xff]);
        }
        while let Some(c) = chunks.next() {
            out.push(chunks.peek().is_none() as u8);
            out.extend_from_slice(&(c.len() as u16).to_le_bytes());
            out.extend_from_slice(&(!(c.len() as u16)).to_le_bytes());
            out.extend_from_slice(c);
        }
        let (mut a, mut b) = (1u32, 0u32);
        for &x in raw {
            a = (a + x as u32) % 65521;
            b = (b + a) % 65521;
        }
        out.extend_from_slice(&((b << 16) | a).to_be_bytes());
        out
    }
    fn inflate(&mut self, z: &[u8], max: usize) -> Result<(Vec<u8>, bool), String> {
        let mut out = Vec::new();
        let mut i = 2;
        loop {
            let last = *z.get(i).ok_or("cut")?;
            let n = u16::from_le_bytes([*z.get(i + 1).ok_or("cut")?, *z.get(i + 2).ok_or("cut")?]) as usize;
            i += 5;
            out.extend_from_slice(z.get(i..i + n).ok_or("cut")?);
            i += n;
            if out.len() >= max {
                out.truncate(max);
                return Ok((out, false));
            }
            if last & 1 != 0 {
                break;
            }
        }
        Ok((out, i + 4 == z.len()))
    }
    fn b64decode(&mut self, text: &[u32]) -> Option<Vec<u8>> {
        let val = |c: u32| -> Option<u32> {
            Some(match c {
                0x41..=0x5a => c - 0x41,
                0x61..=0x7a => c - 0x61 + 26,
                0x30..=0x39 => c - 0x30 + 52,
                0x2b => 62,
                0x2f => 63,
                _ => return None,
            })
        };
        if text.len() % 4 != 0 {
            return None;
        }
        let mut out = Vec::new();
        for q in text.chunks(4) {
            let pad = q.iter().rev().take_while(|&&c| c == 0x3d).count();
            let mut v = 0u32;
            for &c in &q[..4 - pad] {
                v = (v << 6) | val(c)?;
            }
            v <<= 6 * pad as u32;
            out.extend_from_slice(&v.to_be_bytes()[1..4 - pad]);
        }
        Some(out)
    }
    fn digits(&mut self, _text: &[u32]) -> Option<u64> {
        None
    }
    fn spill(&mut self, first: i64, rows: u32, block: &[u8]) -> bool {
        self.spilled.push((first, rows, block.to_vec()));
        true
    }
    fn compress_out(&mut self, token: u64, block: &[u8], _pending: &[u64]) -> bool {
        self.out.push((token, block.to_vec()));
        true
    }
    fn answers(&mut self) -> Vec<(u64, Option<Vec<u8>>)> {
        Vec::new()
    }
}

fn vt(cols: i64, rows: i64) -> Vt {
    Vt::new(cols, rows, 10000, 4 << 20, 2000)
}

fn feed(v: &mut Vt, s: &str) {
    v.feed(&mut Fake::default(), s.as_bytes());
}

fn lines(v: &Vt) -> Vec<String> {
    v.screen_text().iter().map(|r| r.iter().map(|&c| char::from_u32(c).unwrap()).collect::<String>().trim_end().to_string()).collect()
}

fn st(s: &[Vec<u32>]) -> Vec<String> {
    s.iter().map(|r| r.iter().map(|&c| char::from_u32(c).unwrap()).collect()).collect()
}

/// Everything a mirror or a test can see of a pane.
fn dump(v: &mut Vt) -> String {
    let mut h = Fake::default();
    let hist = v.hist_dump(&mut h).unwrap();
    let wraps = v.wrap_dump(&mut h).unwrap();
    format!(
        "{:?} {:?} {} {} {} {:?} {:?} {:?} {:?} {:?} {:?} {:?} {:?} {:?} {} {:?} {:?} {:?} {:?}",
        v.screen().iter().map(|r| (v.compact_cps(&r.g), r.s.clone(), r.gen)).collect::<Vec<_>>(),
        (v.cx, v.cy, v.wrap),
        v.gen,
        v.top,
        v.epoch,
        v.modes,
        v.styles,
        v.links,
        v.title,
        v.marks,
        v.pend,
        v.tabs,
        hist,
        wraps,
        v.unknown,
        v.unknown_log,
        v.last_cells(),
        (v.rtop, v.rbot, v.sid, v.saved),
        v.history_stats(),
    )
}

#[test]
fn text_cursor_and_wrap() {
    let mut v = vt(10, 3);
    feed(&mut v, "hello\r\nworld");
    assert_eq!(lines(&v), ["hello", "world", ""]);
    assert_eq!((v.cx, v.cy, v.gen), (5, 1, 1));
    feed(&mut v, "123456789");
    assert_eq!(lines(&v), ["hello", "world12345", "6789"]);
    assert!(v.row_wrapped(&mut Fake::default(), 1, false).unwrap());
    let t = v.text_range(&mut Fake::default(), 1, 0, 2, MAX_COLS as i64, false).unwrap();
    assert_eq!(st(&[t]), ["world123456789"]);
    feed(&mut v, "\r\nx\r\ny");
    assert_eq!(v.top, 2);
    assert_eq!(st(&v.history_text(&mut Fake::default(), None, None).unwrap()), ["hello", "world12345"]);
    let ll = v.logical_lines(&mut Fake::default(), None, None).unwrap();
    assert_eq!((ll[1].0, ll[1].1), (1, 2));
}

#[test]
fn cursor_moves_erase_insert_delete() {
    let mut v = vt(10, 4);
    feed(&mut v, "abcdefghij\x1b[2;3Hxy\x1b[1;1H\x1b[2P\x1b[3@");
    assert_eq!(lines(&v), ["   cdefghi", "  xy", "", ""]);
    feed(&mut v, "\x1b[1;5H\x1b[K\x1b[2;1H\x1b[1K\x1b[4;1Hzz\x1b[1J");
    assert_eq!(lines(&v), ["", "", "", ""]);
    feed(&mut v, "\x1b[H1\r\n2\r\n3\r\n4\x1b[2;3r\x1b[2;1H\x1b[M");
    assert_eq!(lines(&v), ["1", "3", "", "4"]);
    feed(&mut v, "\x1b[L");
    assert_eq!(lines(&v), ["1", "", "3", "4"]);
    feed(&mut v, "\x1b[r\x1b[4;1H\n");
    assert_eq!((v.top, lines(&v)), (1, vec!["".to_string(), "3".into(), "4".into(), "".into()]));
    feed(&mut v, "\x1b[H\x1bM");
    assert_eq!(lines(&v), ["", "", "3", "4"]);
    feed(&mut v, "\x1b[1;1Hab\x1b[3b\x1b[2X");
    assert_eq!(lines(&v)[0], "abbbb");
    assert_eq!(v.cx, 5);
}

#[test]
fn sgr_styles_and_bce() {
    let mut v = vt(20, 3);
    feed(&mut v, "\x1b[1;31mA\x1b[0;38;5;200;48;2;1;2;3mB\x1b[4:3;58:2::9:8:7mC\x1b[m\x1b[41m\x1b[K");
    assert_eq!(v.styles[1], [COLOR_INDEX | 1, 0, BOLD, 0, 0]);
    assert_eq!(v.styles[2], [COLOR_INDEX | 200, COLOR_RGB | 0x010203, 0, 0, 0]);
    assert_eq!(v.styles[3], [COLOR_INDEX | 200, COLOR_RGB | 0x010203, UNDERLINE | UNDERCURL, COLOR_RGB | 0x090807, 0]);
    let r = &v.screen()[0];
    assert_eq!(&r.s[..4], &[1, 2, 3, 4]);
    assert_eq!(v.styles[4], [0, COLOR_INDEX | 1, 0, 0, 0]);
    assert!(r.s[3..].iter().all(|&s| s == 4));
    feed(&mut v, "\x1b[0m\x1b]8;;http://e.org/\x07L\x1b]8;;\x07");
    assert_eq!(st(&v.links), ["", "http://e.org/"]);
    assert_eq!(v.styles[v.screen()[0].s[3] as usize][4], 1);
}

#[test]
fn wide_marks_and_charsets() {
    let mut v = vt(6, 2);
    feed(&mut v, "a漢e\u{301}\x1b(0qx\x1b(Bq");
    let cells = v.compact_cps(&v.screen()[0].g.clone());
    let s: String = cells.iter().map(|&c| char::from_u32(c).unwrap()).collect();
    assert_eq!(s, "\x1fa\x1f漢\x1f\x1fe\u{301}\x1f─\x1f│");
    assert_eq!((v.cx, v.cy), (1, 1));
    assert_eq!(lines(&v)[1], "q");
    // a wide glyph that does not fit wraps whole
    let mut v = vt(5, 2);
    feed(&mut v, "abcd漢");
    assert_eq!(lines(&v), ["abcd", "漢"]);
    assert_eq!(v.wm.get(&0), Some(&4));
}

#[test]
fn alternate_screen_modes_and_replies() {
    let mut v = vt(10, 3);
    v.reply_on = true;
    feed(&mut v, "main\x1b[?1049h\x1b[2Jalt\x1b[6n\x1b[c\x1b[>c\x1b[?2004h\x1b[?25l\x1b[?2004$p\x1b]11;?\x07");
    assert!(v.modes.alt_screen && v.modes.bracketed_paste && !v.modes.cursor_visible);
    assert_eq!(lines(&v)[0], "    alt");
    let replies: Vec<String> = v.pend.iter().map(|p| match p {
        Pend::Reply(b) => String::from_utf8(b.clone()).unwrap(),
        _ => String::new(),
    }).collect();
    assert_eq!(replies, ["\x1b[1;8R", "\x1b[?62;22c", "\x1b[>1;10;0c", "\x1b[?2004;1$y", "\x1b]11;rgb:0000/0000/0000\x07"]);
    let e = v.epoch;
    feed(&mut v, "\x1b[?1049l");
    assert_eq!((lines(&v)[0].as_str(), v.cx, v.epoch), ("main", 4, e + 1));
    // a title is never reported; OSC 52 goes to the policy callback only
    v.pend.clear();
    v.clip_on = true;
    feed(&mut v, "\x1b]2;title\x07\x1b[21t\x1b]52;c;aGk=\x07\x1b]52;c;?\x07");
    assert_eq!(st(&[v.title.clone()]), ["title"]);
    assert_eq!(v.pend, [Pend::Clip(vec![0x63], b"hi".to_vec())]);
}

#[test]
fn every_split_gives_the_same_pane() {
    let stream = "ab\x1b[1;32mcd\x1b[0m\r\n\x1b]0;t\x1b\\é漢\u{301}x\x1b[2;1H\x1b[?7lzz\x1b[?7h\x1bP+q\x1b\\\x1b(0q\x1b(B\x1b[38;2;1;2;3mQ\x1b[007Z\n\u{9b}5C!";
    let b = stream.as_bytes();
    let mut whole = vt(12, 4);
    whole.feed(&mut Fake::default(), b);
    let want = lines(&whole);
    for k in 1..b.len() {
        let mut v = vt(12, 4);
        v.feed(&mut Fake::default(), &b[..k]);
        v.feed(&mut Fake::default(), &b[k..]);
        assert_eq!(lines(&v), want, "split at {k}");
        assert_eq!((v.cx, v.cy, v.sid), (whole.cx, whole.cy, whole.sid), "split at {k}");
        assert_eq!(v.styles, whole.styles, "split at {k}");
    }
}

#[test]
fn bulk_path_equals_run_path() {
    let mut text = String::new();
    for i in 0..300 {
        text.push_str(&format!("line {i} {}\r\n", "x".repeat(i % 37)));
    }
    text.push_str("tail");
    for cols in [8i64, 20, 80] {
        let mut a = vt(cols, 6);
        let mut b = vt(cols, 6);
        b.bulk = false;
        a.feed(&mut Fake::default(), text.as_bytes());
        b.feed(&mut Fake::default(), text.as_bytes());
        assert!(a.bulk_calls > 0 && b.bulk_calls == 0);
        assert_eq!(dump(&mut a), dump(&mut b), "cols {cols}");
    }
    // lines that are not ASCII: the same through the other bulk path
    let mut text = String::new();
    for i in 0..100 {
        text.push_str(&format!("Zeile {i} größer 漢字 e\u{301}\r\n"));
    }
    let mut a = vt(40, 6);
    let mut b = vt(40, 6);
    b.bulk = false;
    let mut c = vt(40, 6);
    c.narrow = false;
    for v in [&mut a, &mut b, &mut c] {
        v.feed(&mut Fake::default(), text.as_bytes());
    }
    assert!(a.bulk_calls > 0 && b.bulk_calls == 0);
    assert_eq!(dump(&mut a), dump(&mut b));
    assert_eq!(dump(&mut a), dump(&mut c));
}

#[test]
fn history_tiers_blocks_and_limits() {
    let mut h = Fake::default();
    let mut v = Vt::new(40, 5, 3000, 1 << 20, 100);
    v.spill_on = true;
    for i in 0..5000 {
        v.feed(&mut h, format!("\x1b[3{}mrow {i}\x1b[0m \x1b[1mb\x1b[m\r\n", i % 8).as_bytes());
    }
    let s = v.history_stats();
    assert_eq!(s.top, 5000 - 4);
    assert_eq!(s.first, s.top - 3000);
    assert!(s.blocks > 0 && s.warm_rows <= 500);
    assert!(!h.spilled.is_empty());
    let (first, n, block) = h.spilled[0].clone();
    assert_eq!(first, 0);
    let d = decode_block(&mut h, &block).unwrap();
    assert_eq!((d.first, d.rows.len()), (0, n as usize));
    assert_eq!(d.rows[3].t.as_ref(), b"row 3 b");
    assert_eq!(d.styles[d.rows[3].r[1] as usize], [COLOR_INDEX | 3, 0, 0, 0, 0]);
    let t = v.history_text(&mut h, Some(s.first), Some(2)).unwrap();
    assert_eq!(st(&t), [format!("row {} b", s.first), format!("row {} b", s.first + 1)]);
    while v.housekeep(&mut h) {}
    assert_eq!(v.history_stats().raw_blocks, 0);
    let rows = v.history_rows(&mut h, Some(s.first), Some(1)).unwrap();
    assert_eq!(v.styles[rows[0].s[0] as usize][0] & 0xff, (s.first % 8) as u32);
    // a block with wrap marks is a CVB2 block and reads back
    let w = Warm { t: b"abc".to_vec().into(), r: vec![2, 1].into() };
    let mut wm = std::collections::BTreeMap::new();
    wm.insert(7i64, 3u32);
    let raw = pack_block(7, &[&w, &w], &[[0; 5], [1, 2, 3, 4, 1]], &[vec![], vec![0x75]], &wm);
    assert_eq!(&raw[..4], b"CVB2");
    let d = decode_block(&mut h, &raw).unwrap();
    assert_eq!((d.first, d.links.len(), d.wraps.get(&0)), (7, 2, Some(&3)));
    assert_eq!(d.styles[1], [1, 2, 3, 4, 1]);
    assert!(decode_block(&mut h, &raw[..raw.len() - 1]).is_err());
}

#[test]
fn blocks_are_compressed_elsewhere_and_come_back() {
    let mut h = Fake::default();
    let mut a = Vt::new(60, 5, 100000, 40000, 50);
    let mut b = Vt::new(60, 5, 100000, 40000, 50);
    b.compress_on = true;
    let mut seen = 0;
    let mut most = 0;
    for i in 0..6000 {
        let line = format!("row {i} {}\r\n", "x".repeat(i % 50));
        a.feed(&mut Fake::default(), line.as_bytes());
        b.feed(&mut h, line.as_bytes());
        most = most.max(b.history_stats().pending_blocks);
        if i % 40 == 0 {
            // the answers, the newest first; the first of all is not the block
            let mut out = std::mem::take(&mut h.out);
            out.reverse();
            for (tok, raw) in out {
                let z = super::history::compress_block(&mut h, &raw);
                let _ = b.compressed(&mut h, tok, Some(if seen == 0 { &raw } else { &z }));
                seen += 1;
            }
        }
    }
    assert!(seen > 3, "{seen}");
    assert!(most > 0 && most <= PENDING_MAX, "{most}");
    assert_eq!(b.compress_errors, 1);
    assert!(!b.compressed(&mut h, 1 << 40, None));
    loop {
        for (tok, _) in std::mem::take(&mut h.out) {
            b.compressed(&mut h, tok, None);
        }
        if !b.housekeep(&mut h) && h.out.is_empty() {
            break;
        }
    }
    while a.housekeep(&mut Fake::default()) {}
    assert_eq!(b.history_stats().pending_blocks, 0);
    // the same lines, cut into the same blocks
    assert_eq!(a.history_text(&mut h, None, None).unwrap(), b.history_text(&mut h, None, None).unwrap());
    let blocks = |v: &Vt| v.cold.iter().map(|b| (b.first, b.n)).collect::<Vec<_>>();
    assert_eq!(blocks(&a), blocks(&b));
}

#[test]
fn resize_keeps_cells_and_returns_history() {
    let mut v = vt(10, 3);
    feed(&mut v, "0123456789\r\nb\r\nc\r\nd");
    v.resize(4, 3);
    assert_eq!(lines(&v), ["b", "c", "d"]);
    v.resize(10, 4);
    assert_eq!(lines(&v), ["0123456789", "b", "c", "d"]);
    assert_eq!((v.top, v.cy, v.epoch), (0, 3, 2));
    v.resize(10, 2);
    assert_eq!((v.top, lines(&v)), (2, vec!["c".to_string(), "d".into()]));
}

#[test]
fn style_table_is_compacted() {
    let mut h = Fake::default();
    let mut v = Vt::new(20, 4, 50, 0, 10);
    for i in 0..40000u32 {
        v.feed(&mut h, format!("\x1b[38;2;{};{};{}mx\r\n", i & 255, (i >> 8) & 255, 7).as_bytes());
    }
    assert!(v.styles.len() < STYLE_LIMIT, "{}", v.styles.len());
    assert!(v.epoch > 0);
}

#[test]
fn the_tables_never_pass_the_codec_limits() {
    // (tests/test_conui_vt_sgr.py and test_conui_vt_replies.py fill the
    // Python tables the same way)
    let mut v = vt(20, 3);
    feed(&mut v, "\x1b[31mA");
    v.styles.resize(MAX_STYLES, [0; 5]);
    v.compact_at = 1 << 30;
    feed(&mut v, "\x1b[38;2;9;9;9mB\x1b[31mC");
    // B kept its text and lost its colour; the feed ended with a compaction
    assert_eq!(lines(&v)[0], "ABC");
    assert_eq!(&v.screen()[0].s[..3], &[1, 0, 1]);
    assert_eq!(v.styles, vec![[0; 5], [COLOR_INDEX | 1, 0, 0, 0, 0]]);
    feed(&mut v, "\x1b[38;2;9;9;9mD");
    assert_eq!(v.styles[v.screen()[0].s[3] as usize], [COLOR_RGB | 0x090909, 0, 0, 0, 0]);

    let mut v = vt(30, 3);
    for i in 0..MAX_LINKS - 1 {
        v.link_id(&format!("u{i}").chars().map(|c| c as u32).collect::<Vec<_>>());
    }
    v.links_at = 1 << 30;
    assert_eq!(v.links.len(), MAX_LINKS);
    feed(&mut v, "\x1b]8;;http://one-too-many/\x07A");
    assert_eq!(v.styles[v.screen()[0].s[0] as usize][4], 0);
    assert_eq!(v.links.len(), MAX_LINKS);
    let long: String = "x".repeat(MAX_URL + 1);
    feed(&mut v, &format!("\x1b]8;;{long}\x07B"));
    assert_eq!(v.styles[v.screen()[0].s[1] as usize][4], 0);
}

#[test]
fn a_cell_holds_at_most_max_cluster_code_points() {
    // (tests/test_conui_vt_narrow.py, TestClusterCap.) Every mark fed to a
    // cell made a longer copy of it in the table of clusters: 18 kB of
    // output for 148 MB.
    let mark = char::from_u32(0x301).unwrap();
    let zwj = char::from_u32(0x200D).unwrap();
    let man = char::from_u32(0x1F468).unwrap();
    for unit in [format!("{mark}\x07"), format!("{mark}\x1b[m"), format!("{mark}"), format!("{zwj}\x07")] {
        for narrow in [true, false] {
            let mut v = vt(80, 24);
            v.narrow = narrow;
            feed(&mut v, "a");
            for _ in 0..6000 {
                feed(&mut v, &unit);
            }
            let row = &v.screen()[0];
            assert_eq!(v.clusters.text(row.g[0]).len(), MAX_CLUSTER, "{unit:?}");
            assert_eq!(row.g[1], BLANK);
            assert_eq!((v.cx, v.cy), (1, 0));
            // the table holds the cell as it grew, and no more
            assert!(v.clusters.len() < MAX_CLUSTER, "{unit:?}: {}", v.clusters.len());
        }
    }
    // one run, however long, on a narrow character and on a wide one
    for first in ["a", "\u{6f22}"] {
        let mut v = vt(80, 24);
        feed(&mut v, &format!("{first}{}z", mark.to_string().repeat(500_000)));
        let row = &v.screen()[0];
        assert_eq!(v.clusters.text(row.g[0]).len(), MAX_CLUSTER);
        assert_eq!(v.clusters.len(), 1);
        assert!(row.g[1] == 'z' as u32 || row.g[2] == 'z' as u32);
    }
    // a chain of people: what does not fit after the joiner is a cell of its own
    let mut v = vt(80, 24);
    feed(&mut v, &man.to_string());
    for _ in 0..100 {
        feed(&mut v, &zwj.to_string());
        feed(&mut v, &man.to_string());
    }
    let cells: Vec<Vec<u32>> = v.screen()[0].g.iter().filter(|&&g| g != CONT && g != BLANK).map(|&g| v.clusters.text(g)).collect();
    assert_eq!(cells.iter().map(|c| c.len()).collect::<Vec<_>>(), vec![32, 32, 32, 32, 32, 32, 9]);
    assert_eq!(cells.iter().flatten().filter(|&&c| c == man as u32).count(), 101);
    assert!(cells[..6].iter().all(|c| c[31] == zwj as u32));
    // a row of a snapshot with a longer cell is cut when it becomes cells
    let mut text = vec![SEP, 'e' as u32];
    text.extend(std::iter::repeat(mark as u32).take(50));
    text.extend([SEP, 'x' as u32]);
    let row = v.expand_row(&utf8_of(&text), &[], 4, 0);
    assert_eq!(v.clusters.text(row.g[0]).len(), MAX_CLUSTER);
    assert_eq!(row.g[1..], ['x' as u32, BLANK, BLANK]);
}

#[test]
fn a_selector_on_a_glyph_the_width_cuts() {
    // (tests/test_conui_vt_limits.py, TestJoinAfterShrink.) A row keeps its
    // cells beyond the width of a pane made narrower. The selector took the
    // kept half of the glyph for its second cell and put the cursor on it,
    // at column `cols`: the next write was outside the row.
    let wide = "\u{6f22}";
    for (sel, follow) in [("\u{fe0e}", "\n\n\n\n\nx"), ("\u{fe0e}", "\x1b[1K"), ("\u{fe0e}", "xy"), ("\u{301}", "\x1b[2@"), ("\u{fe0e}\u{fe0f}", "\x1b[P")] {
        for cols in 1..10i64 {
            let mut v = vt(10, 4);
            let n = (10 - (cols - 1)) as usize;
            feed(&mut v, &format!("\x1b[1;{cols}H{}{}\x1b7", wide.repeat(n / 2), "x".repeat(n % 2)));
            v.resize(cols, 4);
            feed(&mut v, &format!("\x1b8{sel}"));
            assert!(v.cx < v.cols, "{cols} {sel:?}: the cursor is at {} of {}", v.cx, v.cols);
            feed(&mut v, follow);
            assert!(v.cx < v.cols && v.cy < v.rows, "{cols} {sel:?} {follow:?}");
            assert!(v.screen().iter().all(|r| r.g.len() >= v.cols && r.s.len() == r.g.len()));
        }
    }
    // the pane of the review: the glyph is narrow, the kept half is a blank
    // and no part of it, the cursor stays in the last column, a wrap pending
    let mut v = vt(10, 4);
    feed(&mut v, &format!("\x1b[H{}\x1b7", wide.repeat(5)));
    v.resize(7, 4);
    feed(&mut v, "\x1b8\u{fe0e}");
    assert_eq!((v.cx, v.cy, v.wrap), (6, 0, true));
    let row = &v.screen()[0];
    assert_eq!(v.clusters.text(row.g[6]), vec![0x6f22, 0xfe0e]);
    assert_eq!(&row.g[7..], &[BLANK, 0x6f22, CONT]);
    feed(&mut v, "\n\n\n\n\nx");
    assert_eq!((v.cx, v.cy), (1, 3));
    assert_eq!(lines(&v), vec!["", "", "", "x"]);
}

#[test]
fn the_link_table_holds_max_link_bytes() {
    // (tests/test_conui_vt_limits.py, TestLinkBudget.) 2000 targets of 4000
    // characters, a character of text in each: the table takes the ones
    // that fit in MAX_LINK_BYTES, four bytes a code point.
    let url = |i: usize| format!("{:<4000}", format!("http://host/{i:05}/")).replace(' ', "x");
    let mut v = vt(80, 24);
    for i in 0..2000 {
        feed(&mut v, &format!("\x1b]8;;{}\x07{}", url(i), (b'a' + (i % 10) as u8) as char));
    }
    let fit = MAX_LINK_BYTES / (4 * 4000);
    assert_eq!(v.links.len(), 1 + fit);
    assert_eq!(v.link_bytes, 4 * v.links.iter().map(|u| u.len()).sum::<usize>());
    assert!(v.link_bytes <= MAX_LINK_BYTES);
    let cps = |t: &str| t.chars().map(|c| c as u32).collect::<Vec<u32>>();
    assert_eq!(v.link_id(&cps(&url(5))), 6); // known: found
    assert_eq!(v.link_id(&cps(&url(5000))), 0); // new: no room
    assert_eq!(v.link_id(&cps("http://small/")), 1 + fit as u32); // new and small: it fits
    // the last cell written has no link, the first one has its own
    let last = &v.screen()[v.cy];
    assert_eq!(v.styles[last.s[v.cx - 1] as usize][4], 0);
    // the table rebuilt (a snapshot loaded): counted again
    let links = vec![Vec::new(), cps("ab"), cps("cde")];
    v.set_tables(links);
    assert_eq!(v.link_bytes, 20);
}

#[test]
fn random_bytes_never_panic_and_state_is_bounded() {
    let mut seed = 0x2545F4914F6CDD1Du64;
    let mut rnd = move || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed
    };
    let alphabet: &[&[u8]] = &[
        b"\x1b", b"[", b"]", b"P", b"\\", b"\x07", b";", b":", b"?", b"0", b"1", b"9", b"m", b"H", b"J", b"K", b"h", b"l",
        b"\r", b"\n", b"a", b" ", b"\xe6\xbc\xa2", b"\xcc\x81", b"\xc3\xa9", b"\x9b", b"\xff", b"\xe2\x80\x8d", b"r", b"L",
        b"M", b"@", b"b", b"\x0e", b"\x0f", b"\x18", b"X", b"$", b"q", b"#", b"8", b"\xf0\x9f\x98\x80", b"\xef\xb8\x8f",
    ];
    let mut h = Fake::default();
    for round in 0..300 {
        let mut v = Vt::new(1 + (rnd() % 30) as i64, 1 + (rnd() % 8) as i64, 200, 4096, 10);
        v.reply_on = true;
        v.clip_on = true;
        v.spill_on = round % 2 == 0;
        for _ in 0..200 {
            let mut chunk = Vec::new();
            for _ in 0..rnd() % 40 {
                if rnd() % 4 == 0 {
                    chunk.push(rnd() as u8);
                } else {
                    chunk.extend_from_slice(alphabet[(rnd() % alphabet.len() as u64) as usize]);
                }
            }
            v.feed(&mut h, &chunk);
            if rnd() % 50 == 0 {
                v.resize(1 + (rnd() % 30) as i64, 1 + (rnd() % 8) as i64);
            }
            assert!(v.p.pbuf.len() <= 6 * 32 + 1 && v.p.ibuf.len() <= 3 && v.p.sbuf.len() <= parser::MAX_OSC52);
            assert!(v.cx < v.cols && v.cy < v.rows);
        }
        v.pend.clear();
        dump(&mut v);
    }
}

/// Throughput of the emulator alone (no Python, zlib as stored blocks):
/// `cargo test --release -p conui-core bench_feed -- --ignored --nocapture`
#[test]
#[ignore]
fn bench_feed() {
    let mut seed = 7u64;
    let mut rnd = move || {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        (seed >> 33) as usize
    };
    let alpha = b"abcdefghijklmnopqrstuvwxyz0123456789 /._-";
    let lines: Vec<String> = (0..4700).map(|_| (0..20 + rnd() % 101).map(|_| alpha[rnd() % alpha.len()] as char).collect()).collect();
    let mut plain = String::new();
    for _ in 0..12 {
        for l in &lines {
            plain.push_str(l);
            plain.push_str("\r\n");
        }
    }
    let mut log = String::new();
    for i in 0..30000 {
        let l = &lines[i % 4700];
        log.push_str(&format!(
            "\x1b[90m2026-12-11 10:{:02}:{:02}\x1b[0m \x1b[{}m{}\x1b[0m worker[{}]: {}\x1b[0m\r\n",
            i / 60 % 60,
            i % 60,
            [32, 32, 32, 33, 31][i % 5],
            ["INFO ", "INFO ", "DEBUG", "WARN ", "ERROR"][i % 5],
            i % 17,
            l[..l.len().min(70)].replacen('/', "\x1b[36m/\x1b[39m", 1)
        ));
    }
    let mut uni = String::new();
    for i in 0..8000 {
        uni.push_str(&format!("{} größe naïve 漢字かな ──│ \u{1f600} é {}\r\n", i, &lines[i % 4700][..20]));
    }
    for (name, data, bulk) in [("plain", &plain, true), ("plain, no bulk", &plain, false), ("log", &log, true), ("unicode", &uni, true)] {
        for size in [65536usize, 1230] {
            let mut best = f64::MAX;
            for _ in 0..5 {
                let mut h = Fake::default();
                let mut v = Vt::new(200, 60, 10000, 4 << 20, 2000);
                v.bulk = bulk;
                let t = std::time::Instant::now();
                for c in data.as_bytes().chunks(size) {
                    v.feed(&mut h, c);
                }
                best = best.min(t.elapsed().as_secs_f64());
            }
            println!("{name:16} {size:6} {:8.1} MB/s", data.len() as f64 / 1e6 / best);
        }
    }
}

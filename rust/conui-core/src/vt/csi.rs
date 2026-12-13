//! Controls, escape sequences, SGR, modes and replies: the handlers of
//! `console_ui/vt.py` from `_sgr` to `_csi_u`.

use super::emu::{scr, Pend, Saved, Vt};
use super::parser::{params, subparams, MAX_INTER, MAX_OSC52};
use super::*;

const DA1: &str = "\x1b[?62;22c";
const DA2: &str = "\x1b[>1;10;0c";
const XTVERSION: &str = "\x1bP>|console_ui vt 1\x1b\\";

/// DEC private modes that are accepted and change nothing here.
fn dec_ignored(n: u32) -> bool {
    matches!(
        n,
        2 | 3 | 4 | 8 | 18 | 19 | 30 | 35 | 38 | 40 | 41 | 42 | 44 | 45 | 67 | 1001 | 1010 | 1011 | 1016 | 1034
            | 1035 | 1036 | 1037 | 1039 | 1040 | 1041 | 1042 | 1043 | 1044 | 1045 | 1046 | 1050 | 1051 | 1052
            | 1053 | 1060 | 1061 | 2027 | 2031 | 2048
    )
}

fn osc_ignored(n: u64) -> bool {
    matches!(n, 1 | 4 | 5 | 104 | 105 | 13..=19 | 110..=119 | 9 | 99 | 777 | 22 | 46 | 50 | 51 | 176 | 1337)
}

/// CSI sequences with a marker or an intermediate that are accepted and
/// change nothing: marker + intermediates + final.
fn csi_ignored(key: &[u8]) -> bool {
    matches!(
        key,
        b">m" | b">n" | b"?m" | b">t" | b">T" | b"\"q" | b"\"p" | b">s" | b">p" | b" t" | b" u" | b"$}" | b"$~"
            | b">f" | b"?g" | b"=c" | b"%m"
    )
}

fn cps(s: &str) -> Vec<u32> {
    s.chars().map(|c| c as u32).collect()
}

fn or1(v: u32) -> usize {
    if v == 0 {
        1
    } else {
        v as usize
    }
}

impl Vt {
    // ---- SGR ------------------------------------------------------------------
    /// The pen after `CSI p m`, `p` as code points (all ASCII).
    pub(super) fn sgr_cps(&mut self, p: &[u32]) {
        let mut key = std::mem::take(&mut self.key);
        key.clear();
        key.extend_from_slice(&self.sid.to_le_bytes());
        key.extend(p.iter().map(|&c| c as u8));
        self.sid = match self.sgrc.get(key.as_slice()) {
            Some(&sid) => sid,
            None => self.sgr(&key),
        };
        self.key = key;
    }

    fn sgr_bytes(&mut self, p: &[u8]) {
        let mut key = std::mem::take(&mut self.key);
        key.clear();
        key.extend_from_slice(&self.sid.to_le_bytes());
        key.extend_from_slice(p);
        self.sid = match self.sgrc.get(key.as_slice()) {
            Some(&sid) => sid,
            None => self.sgr(&key),
        };
        self.key = key;
    }

    /// The style id of the pen after `CSI p m` (`key`: the pen's id and
    /// `p`); remembered per pen and parameter string.
    fn sgr(&mut self, key: &[u8]) -> u32 {
        let sid = self.sid;
        let p = &key[4..];
        if matches!(p.first(), Some(b'<') | Some(b'=') | Some(b'>') | Some(b'?')) {
            return sid; // XTMODKEYS and its query: not SGR
        }
        let [mut fg, mut bg, mut at, mut ul, link] = self.styles[sid as usize];
        let groups = subparams(p);
        let n = groups.len();
        let mut i = 0;
        while i < n {
            let gp = &groups[i];
            let c = gp[0];
            i += 1;
            match c {
                0 => {
                    fg = 0;
                    bg = 0;
                    at = 0;
                    ul = 0;
                }
                1 => at |= BOLD,
                2 => at |= DIM,
                3 => at |= ITALIC,
                4 => {
                    at &= !UNDER;
                    let sub = if gp.len() > 1 { gp[1] } else { 1 };
                    if sub == 2 {
                        at |= UNDERLINE | UNDERLINE2;
                    } else if sub == 3 {
                        at |= UNDERLINE | UNDERCURL;
                    } else if sub != 0 {
                        at |= UNDERLINE;
                    }
                }
                5 | 6 => at |= BLINK,
                7 => at |= REVERSE,
                8 => at |= HIDDEN,
                9 => at |= STRIKE,
                21 => at = (at & !UNDER) | UNDERLINE | UNDERLINE2,
                22 => at &= !(BOLD | DIM),
                23 => at &= !ITALIC,
                24 => at &= !UNDER,
                25 => at &= !BLINK,
                27 => at &= !REVERSE,
                28 => at &= !HIDDEN,
                29 => at &= !STRIKE,
                30..=37 => fg = COLOR_INDEX | (c - 30),
                38 | 48 | 58 => {
                    let mut col: Option<u32> = None;
                    if gp.len() > 1 {
                        // 38:5:n, 38:2:r:g:b, 38:2:space:r:g:b
                        if gp[1] == 5 && gp.len() > 2 {
                            col = Some(COLOR_INDEX | gp[2].min(255));
                        } else if gp[1] == 2 && gp.len() >= 5 {
                            let (r, g, b) = if gp.len() >= 6 { (gp[3], gp[4], gp[5]) } else { (gp[2], gp[3], gp[4]) };
                            col = Some(COLOR_RGB | r.min(255) << 16 | g.min(255) << 8 | b.min(255));
                        }
                    } else if i < n {
                        // 38;5;n and 38;2;r;g;b
                        let kind = groups[i][0];
                        if kind == 5 {
                            if i + 1 < n {
                                col = Some(COLOR_INDEX | groups[i + 1][0].min(255));
                            }
                            i += 2;
                        } else if kind == 2 {
                            if i + 3 < n {
                                col = Some(
                                    COLOR_RGB
                                        | groups[i + 1][0].min(255) << 16
                                        | groups[i + 2][0].min(255) << 8
                                        | groups[i + 3][0].min(255),
                                );
                            }
                            i += 4;
                        } else {
                            i += 1;
                        }
                    }
                    if let Some(col) = col {
                        match c {
                            38 => fg = col,
                            48 => bg = col,
                            _ => ul = col,
                        }
                    }
                }
                39 => fg = 0,
                40..=47 => bg = COLOR_INDEX | (c - 40),
                49 => bg = 0,
                53 => at |= OVERLINE,
                55 => at &= !OVERLINE,
                59 => ul = 0,
                90..=97 => fg = COLOR_INDEX | (c - 82),
                100..=107 => bg = COLOR_INDEX | (c - 92),
                _ => {} // fonts 10-20, 26, 50-52, 54, 60-65, 73-75: nothing to keep
            }
        }
        let new = self.intern_style([fg, bg, at, ul, link]);
        if self.sgrc.len() > 4096 {
            self.sgrc.clear();
        }
        if p.len() <= 32 {
            self.sgrc.insert(key.to_vec(), new);
        }
        new
    }

    // ---- controls -------------------------------------------------------------
    pub(super) fn c0(&mut self, h: &mut dyn Host, c: u32) {
        match c {
            0x0a | 0x0b | 0x0c => {
                self.lf(h);
                if self.lnm {
                    self.cx = 0;
                    self.wrap = false;
                }
            }
            0x0d => {
                self.cx = 0;
                self.wrap = false;
            }
            0x08 => {
                if self.cx > 0 {
                    self.cx -= 1;
                }
                self.wrap = false;
            }
            0x09 => self.tab(1),
            0x07 => {
                self.bells += 1;
                self.misc = true;
            }
            0x0e => {
                self.gl = 1;
                self.upd();
            }
            0x0f => {
                self.gl = 0;
                self.upd();
            }
            _ => {} // NUL, ENQ (never answered), DEL and the rest: nothing
        }
    }

    pub(super) fn c1(&mut self, h: &mut dyn Host, o: u32) {
        match o {
            0x84 => self.lf(h),
            0x85 => {
                self.cx = 0;
                self.wrap = false;
                self.lf(h);
            }
            0x88 => self.hts(),
            0x8d => self.ri(),
            _ => {}
        }
    }

    // ---- replies and strings ----------------------------------------------------
    /// Answer the program. Every reply is built here from numbers and
    /// fixed text: nothing a program wrote is ever sent back to it.
    fn reply(&mut self, text: String) {
        if self.reply_on {
            self.pend.push(Pend::Reply(text.into_bytes()));
        }
    }

    pub(super) fn unknown(&mut self, what: Vec<u32>) {
        self.unknown += 1;
        self.unknown_total += 1;
        self.unknown_log.push(what);
        if self.unknown_log.len() > 32 {
            self.unknown_log.drain(..16);
        }
    }

    fn unknown_s(&mut self, what: String) {
        self.unknown(cps(&what));
    }

    fn dsr(&mut self, a: &[u32]) {
        if a[0] == 5 {
            self.reply("\x1b[0n".into());
        } else if a[0] == 6 {
            let y = if self.origin { self.cy as i64 - self.rtop as i64 } else { self.cy as i64 };
            self.reply(format!("\x1b[{};{}R", y + 1, self.cx + 1));
        } else {
            self.unknown_s(format!("CSI {}n", a[0]));
        }
    }

    fn dec_dsr(&mut self, a: &[u32]) {
        let n = a[0];
        match n {
            6 => {
                let y = if self.origin { self.cy as i64 - self.rtop as i64 } else { self.cy as i64 };
                self.reply(format!("\x1b[?{};{};1R", y + 1, self.cx + 1));
            }
            15 => self.reply("\x1b[?13n".into()),       // no printer
            25 => self.reply("\x1b[?20n".into()),       // user-defined keys unlocked
            26 => self.reply("\x1b[?27;1;0;0n".into()), // keyboard: North American
            53 | 55 | 56 | 62 | 63 | 75 | 85 | 996 => {}
            _ => self.unknown_s(format!("CSI ?{}n", n)),
        }
    }

    /// DECRQM: 1 set, 2 reset, 4 permanently reset, 0 not known.
    fn decrqm(&mut self, n: u32, private: bool) {
        if private {
            let state = match self.dec_mode_get(n) {
                None => {
                    if dec_ignored(n) {
                        4
                    } else {
                        0
                    }
                }
                Some(true) => 1,
                Some(false) => 2,
            };
            self.reply(format!("\x1b[?{};{}$y", n, state));
        } else {
            let state = match n {
                4 => {
                    if self.irm {
                        1
                    } else {
                        2
                    }
                }
                20 => {
                    if self.lnm {
                        1
                    } else {
                        2
                    }
                }
                2 | 12 => 4,
                _ => 0,
            };
            self.reply(format!("\x1b[{};{}$y", n, state));
        }
    }

    pub(super) fn osc(&mut self, h: &mut dyn Host, body: &[u32], bel: bool, cut: bool) {
        let (code, rest, has_sep) = match body.iter().position(|&c| c == 0x3b) {
            Some(k) => (&body[..k], &body[k + 1..], true),
            None => (body, &body[body.len()..], false),
        };
        let _ = has_sep;
        let mut what = cps("OSC ");
        let n: u64 = if !code.is_empty() && code.len() <= 5 && code.iter().all(|c| (0x30..=0x39).contains(c)) {
            code.iter().fold(0u64, |v, &c| v * 10 + (c - 0x30) as u64)
        } else if !code.is_empty() && code.len() <= 5 && code.iter().any(|&c| c >= 0x80) {
            // digits that are not ASCII: Python's isdigit() and int() decide
            match h.digits(code) {
                Some(n) => n,
                None => {
                    what.extend_from_slice(&code[..code.len().min(8)]);
                    self.unknown(what);
                    return;
                }
            }
        } else {
            what.extend_from_slice(&code[..code.len().min(8)]);
            self.unknown(what);
            return;
        };
        match n {
            0 | 2 => {
                if rest != self.title.as_slice() {
                    self.title = rest.to_vec();
                    self.misc = true;
                }
            }
            8 => {
                let url = match rest.iter().position(|&c| c == 0x3b) {
                    Some(k) => &rest[k + 1..],
                    None => &rest[rest.len()..],
                };
                let st = self.styles[self.sid as usize];
                let link = if url.is_empty() { 0 } else { self.link_id(url) };
                if st[4] != link {
                    self.sid = self.intern_style([st[0], st[1], st[2], st[3], link]);
                }
            }
            133 => self.mark(rest),
            7 => {
                if rest != self.cwd.as_slice() {
                    self.cwd = rest.to_vec();
                    self.misc = true;
                }
            }
            10 | 11 | 12 => {
                // a list: each further parameter is for the next colour
                let mut n = n;
                for part in rest.split(|&c| c == 0x3b).take(3) {
                    if part == [0x3f] && n <= 12 {
                        let rgb = [self.default_fg, self.default_bg, self.cursor_color][(n - 10) as usize];
                        self.reply(format!(
                            "\x1b]{};rgb:{:02x}{:02x}/{:02x}{:02x}/{:02x}{:02x}{}",
                            n,
                            rgb[0],
                            rgb[0],
                            rgb[1],
                            rgb[1],
                            rgb[2],
                            rgb[2],
                            if bel { "\x07" } else { "\x1b\\" }
                        ));
                    }
                    n += 1;
                }
            }
            52 => self.osc52(h, rest, cut),
            _ if osc_ignored(n) => {}
            _ => self.unknown_s(format!("OSC {}", n)),
        }
    }

    fn osc52(&mut self, h: &mut dyn Host, rest: &[u32], cut: bool) {
        let Some(k) = rest.iter().position(|&c| c == 0x3b) else {
            return;
        };
        let (sel, data) = (&rest[..k], &rest[k + 1..]);
        if cut || !self.clip_on || data == [0x3f] || sel.len() > 16 {
            return; // a read is never answered
        }
        if let Some(raw) = h.b64decode(data) {
            if raw.len() <= MAX_OSC52 {
                self.pend.push(Pend::Clip(sel.to_vec(), raw));
            }
        }
    }

    /// OSC 133: A prompt starts, B the command line starts, C its output
    /// starts, D it ended (argument: the exit status).
    fn mark(&mut self, rest: &[u32]) {
        let Some(&kind) = rest.first() else {
            return;
        };
        if !(0x41..=0x44).contains(&kind) || self.on_alt {
            return;
        }
        let arg = if rest.len() > 2 { rest[2..rest.len().min(66)].to_vec() } else { Vec::new() };
        self.marks.push((self.top + self.cy as i64, kind, arg));
        self.marks_total += 1;
        if self.marks.len() > 4096 {
            self.marks.drain(..1024);
        }
        self.misc = true;
    }

    pub(super) fn dcs(&mut self, p: &[u8], inter: &[u8], fin: u8) {
        // DECRQSS ($q), XTGETTCAP (+q) and the rest: nothing is answered,
        // because the answer would repeat what the program sent
        let mut key = inter.to_vec();
        key.push(fin);
        if !matches!(key.as_slice(), b"$q" | b"+q" | b"q" | b"+p" | b"=s" | b"|" | b"{" | b"p" | b"z") {
            let mut what = cps("DCS ");
            what.extend(p.iter().take(16).map(|&c| c as u32));
            what.extend(inter.iter().take(4).map(|&c| c as u32));
            what.push(fin as u32);
            self.unknown(what);
        }
    }

    fn hts(&mut self) {
        let cx = self.cx;
        let i = self.tabs.partition_point(|&t| t <= cx);
        if i == 0 || self.tabs[i - 1] != cx {
            self.tabs.insert(i, cx);
        }
    }

    // ---- ESC --------------------------------------------------------------------
    pub(super) fn esc(&mut self, h: &mut dyn Host, inter: &[u8], fin: u8) {
        if inter.is_empty() {
            match fin {
                b'7' => self.save_cursor(),
                b'8' => self.restore_cursor(),
                b'M' => self.ri(),
                b'D' => self.lf(h),
                b'E' => {
                    self.cx = 0;
                    self.wrap = false;
                    self.lf(h);
                }
                b'H' => self.hts(),
                b'c' => self.ris(),
                b'=' => {
                    self.modes.keypad = true;
                    self.misc = true;
                }
                b'>' => {
                    self.modes.keypad = false;
                    self.misc = true;
                }
                b'Z' => self.reply(DA1.into()), // DECID
                // ST; single and locking shifts; memory lock; bell
                b'\\' | b'N' | b'O' | b'n' | b'o' | b'l' | b'm' | b'|' | b'}' | b'~' | b'g' => {}
                _ => self.unknown_s(format!("ESC {}", fin as char)),
            }
            return;
        }
        let name = || -> Vec<u32> {
            let mut w = cps("ESC ");
            w.extend(inter.iter().map(|&c| c as u32));
            w.push(fin as u32);
            w
        };
        if inter.len() > MAX_INTER {
            self.unknown(name());
            return;
        }
        if inter.len() == 1 && matches!(inter[0], b'(' | b')' | b'*' | b'+' | b'-' | b'.' | b'/') {
            if inter[0] == b'(' || inter[0] == b')' {
                self.gset[if inter[0] == b'(' { 0 } else { 1 }] = fin == b'0';
                self.upd();
            }
            return;
        }
        if inter == b"#" {
            if fin == b'8' {
                self.decaln();
            } else if !matches!(fin, b'3' | b'4' | b'5' | b'6') {
                self.unknown_s(format!("ESC #{}", fin as char));
            }
            return;
        }
        if inter == b"%" || inter == b" " {
            return; // character set selection, 7/8-bit controls
        }
        self.unknown(name());
    }

    fn slot(&self) -> usize {
        if self.on_alt {
            1
        } else {
            0
        }
    }

    pub(super) fn save_cursor(&mut self) {
        self.saved[self.slot()] = Some(Saved {
            cx: self.cx,
            cy: self.cy,
            wrap: self.wrap,
            sid: self.sid,
            origin: self.origin,
            g0: self.gset[0],
            g1: self.gset[1],
            gl: self.gl,
        });
    }

    pub(super) fn restore_cursor(&mut self) {
        match self.saved[self.slot()] {
            None => {
                self.cx = 0;
                self.cy = 0;
                self.wrap = false;
                self.origin = false;
                self.modes.origin = false;
                self.gset = [false, false];
                self.gl = 0;
                self.sid = 0;
            }
            Some(sv) => {
                self.cx = sv.cx.min(self.cols - 1);
                self.cy = sv.cy.min(self.rows - 1);
                self.wrap = sv.wrap && self.cx == self.cols - 1;
                self.sid = if (sv.sid as usize) < self.styles.len() { sv.sid } else { 0 };
                self.origin = sv.origin;
                self.modes.origin = sv.origin;
                self.gset = [sv.g0, sv.g1];
                self.gl = sv.gl;
            }
        }
        self.upd();
    }

    fn decaln(&mut self) {
        let (cols, g) = (self.cols, self.g);
        for r in scr!(self).iter_mut() {
            *r = Row { g: vec![0x45; cols], s: vec![0; cols], gen: g };
        }
        self.wdrop(0, self.rows);
        self.rtop = 0;
        self.rbot = self.rows - 1;
        self.cx = 0;
        self.cy = 0;
        self.wrap = false;
        self.upd();
    }

    /// Full reset. The history stays.
    fn ris(&mut self) {
        if self.on_alt {
            self.alt = None;
            self.on_alt = false;
            self.wa.clear();
        }
        self.reset_state();
        self.erase_rows(0, self.rows);
        self.title.clear();
        self.epoch += 1;
        self.misc = true;
    }

    /// Soft reset: modes and pen, not the cells.
    fn decstr(&mut self) {
        self.irm = false;
        self.modes.insert = false;
        self.origin = false;
        self.modes.origin = false;
        self.awm = true;
        self.modes.autowrap = true;
        self.modes.decckm = false;
        self.modes.keypad = false;
        self.modes.cursor_visible = true;
        self.rtop = 0;
        self.rbot = self.rows - 1;
        self.gset = [false, false];
        self.gl = 0;
        self.saved[self.slot()] = None;
        self.sid = 0;
        self.wrap = false;
        self.upd();
        self.misc = true;
    }

    // ---- CSI --------------------------------------------------------------------
    pub(super) fn csi(&mut self, h: &mut dyn Host, p: &[u8], inter: &[u8], fin: u8) {
        if fin == b'm' && inter.is_empty() {
            self.sgr_bytes(p);
            return;
        }
        if !inter.is_empty() || p.first().map_or(false, |&c| c > b';') {
            self.csi_ext(h, p, inter, fin);
            return;
        }
        let a = params(p);
        if !self.csi_plain(h, fin, &a) {
            let mut w = cps("CSI ");
            w.extend(p.iter().map(|&c| c as u32));
            w.push(fin as u32);
            self.unknown(w);
        }
    }

    /// The table `_CSI`; false when the final is not in it.
    fn csi_plain(&mut self, h: &mut dyn Host, fin: u8, a: &[u32]) -> bool {
        match fin {
            b'A' => self.up(or1(a[0])),
            b'B' | b'e' => self.down(or1(a[0])),
            b'C' | b'a' => {
                self.cx = (self.cols - 1).min(self.cx + or1(a[0]));
                self.wrap = false;
            }
            b'D' => {
                self.cx = self.cx.saturating_sub(or1(a[0]));
                self.wrap = false;
            }
            b'E' => {
                self.down(or1(a[0]));
                self.cx = 0;
            }
            b'F' => {
                self.up(or1(a[0]));
                self.cx = 0;
            }
            b'G' | b'`' => {
                self.cx = self.cols.min(or1(a[0])) - 1;
                self.wrap = false;
            }
            b'H' | b'f' => {
                let x = if a.len() > 1 { or1(a[1]) - 1 } else { 0 };
                self.goto(x, or1(a[0]) - 1);
            }
            b'd' => self.goto(self.cx, or1(a[0]) - 1),
            b'I' => self.tab(or1(a[0])),
            b'Z' => self.back_tab(or1(a[0])),
            b'J' => self.ed(a[0]),
            b'K' => self.el(a[0]),
            b'X' => self.erase(self.cx, self.cols.min(self.cx + or1(a[0]))),
            b'@' => self.ins_cells(self.cy, self.cx, or1(a[0])),
            b'P' => self.del_cells(self.cy, self.cx, or1(a[0])),
            b'L' => {
                let cy = self.cy;
                if self.rtop <= cy && cy <= self.rbot {
                    self.scroll_down(cy, self.rbot, or1(a[0]));
                    self.cx = 0;
                    self.wrap = false;
                }
            }
            b'M' => {
                let cy = self.cy;
                if self.rtop <= cy && cy <= self.rbot {
                    self.scroll_up(cy, self.rbot, or1(a[0]), false);
                    self.cx = 0;
                    self.wrap = false;
                }
            }
            b'S' => self.scroll_up(self.rtop, self.rbot, or1(a[0]), true),
            b'T' => {
                if a.len() <= 1 {
                    // with more: mouse highlight tracking
                    self.scroll_down(self.rtop, self.rbot, or1(a[0]));
                }
            }
            b'b' => self.rep(h, or1(a[0])),
            b'r' => {
                let top = or1(a[0]) - 1;
                let mut bot = (if a.len() > 1 && a[1] != 0 { a[1] as usize } else { self.rows }) - 1;
                if bot >= self.rows {
                    bot = self.rows - 1;
                }
                if top < bot {
                    self.rtop = top;
                    self.rbot = bot;
                    self.upd();
                    self.goto(0, 0);
                }
            }
            b'g' => {
                if a[0] == 0 {
                    let cx = self.cx;
                    if let Ok(i) = self.tabs.binary_search(&cx) {
                        self.tabs.remove(i);
                    }
                } else if a[0] == 3 {
                    self.tabs.clear();
                }
            }
            b'h' => {
                for &n in a {
                    self.ansi_mode(n, true);
                }
            }
            b'l' => {
                for &n in a {
                    self.ansi_mode(n, false);
                }
            }
            b's' => {
                if a == [0] {
                    self.save_cursor();
                } else {
                    self.unknown_s("CSI s with parameters (left and right margins)".into());
                }
            }
            b'u' => self.restore_cursor(),
            b't' | b'i' => {} // window operations (the title is never reported); media copy
            b'c' => {
                if a[0] == 0 {
                    self.reply(DA1.into());
                }
            }
            b'n' => self.dsr(a),
            _ => return false,
        }
        true
    }

    fn csi_ext(&mut self, h: &mut dyn Host, p: &[u8], inter: &[u8], fin: u8) {
        let name = || -> Vec<u32> {
            let mut w = cps("CSI ");
            w.extend(p.iter().map(|&c| c as u32));
            w.extend(inter.iter().map(|&c| c as u32));
            w.push(fin as u32);
            w
        };
        if inter.len() > MAX_INTER {
            self.unknown(name());
            return;
        }
        let mut key: Vec<u8> = Vec::with_capacity(4);
        if let Some(&c) = p.first() {
            if c > b';' {
                key.push(c);
            }
        }
        key.extend_from_slice(inter);
        key.push(fin);
        let a = params(p);
        match key.as_slice() {
            b"?h" | b"?l" => {
                for &n in a.iter() {
                    self.dec_mode(n, fin == b'h');
                }
            }
            b"!p" => self.decstr(),
            b"?J" | b"?K" => {
                // selective erase: as the plain one
                self.csi_plain(h, fin, &a);
            }
            b" q" => {
                // DECSCUSR
                self.modes.cursor_shape = if a[0] <= 6 { a[0] } else { 0 };
                self.misc = true;
            }
            b">u" => {
                // kitty keyboard: push
                let k = &mut self.kitty[if self.on_alt { 1 } else { 0 }];
                k.push(a[0] & 31);
                if k.len() > 16 {
                    k.remove(0);
                }
                self.modes.kitty_flags = *k.last().unwrap();
                self.misc = true;
            }
            b"<u" => {
                // pop
                let k = &mut self.kitty[if self.on_alt { 1 } else { 0 }];
                let n = or1(a[0]);
                let keep = k.len().saturating_sub(n);
                k.truncate(keep);
                self.modes.kitty_flags = k.last().copied().unwrap_or(0);
                self.misc = true;
            }
            b"=u" => {
                // set
                let how = if a.len() > 1 && a[1] != 0 { a[1] } else { 1 };
                let k = &mut self.kitty[if self.on_alt { 1 } else { 0 }];
                let cur = k.last().copied().unwrap_or(0);
                let mut new = a[0] & 31;
                if how == 2 {
                    new |= cur;
                } else if how == 3 {
                    new = cur & !new;
                }
                match k.last_mut() {
                    Some(v) => *v = new,
                    None => k.push(new),
                }
                self.modes.kitty_flags = new;
                self.misc = true;
            }
            b">c" => {
                if a[0] == 0 {
                    self.reply(DA2.into());
                }
            }
            b">q" => {
                if a[0] == 0 {
                    self.reply(XTVERSION.into());
                }
            }
            b"?u" => self.reply(format!("\x1b[?{}u", self.modes.kitty_flags)),
            b"?n" => self.dec_dsr(&a),
            b"?$p" => self.decrqm(a[0], true),
            b"$p" => self.decrqm(a[0], false),
            b"?s" => {
                // XTSAVE
                for &n in a.iter() {
                    if let Some(v) = self.dec_mode_get(n) {
                        self.xtsave.insert(n, v);
                    }
                }
            }
            b"?r" => {
                // XTRESTORE
                for &n in a.iter() {
                    if let Some(&v) = self.xtsave.get(&n) {
                        self.dec_mode(n, v);
                    }
                }
            }
            k if csi_ignored(k) => {}
            _ => self.unknown(name()),
        }
    }

    /// The state of DEC private mode `n`, or None when it is not kept.
    fn dec_mode_get(&self, n: u32) -> Option<bool> {
        let m = &self.modes;
        Some(match n {
            1 => m.decckm,
            5 => m.reverse_screen,
            6 => m.origin,
            7 => m.autowrap,
            12 => m.cursor_blink,
            25 => m.cursor_visible,
            66 => m.keypad,
            1004 => m.focus_events,
            1005 => m.mouse_utf8,
            1006 => m.mouse_sgr,
            1007 => m.alt_scroll,
            1015 => m.mouse_urxvt,
            2004 => m.bracketed_paste,
            2026 => m.sync,
            47 | 1047 | 1049 => m.alt_screen,
            9 | 1000 | 1002 | 1003 => m.mouse_mode == n,
            _ => return None,
        })
    }

    fn ansi_mode(&mut self, n: u32, on: bool) {
        match n {
            4 => {
                self.irm = on;
                self.modes.insert = on;
                self.upd();
            }
            20 => {
                self.lnm = on;
                self.modes.newline = on;
            }
            2 | 12 => {} // keyboard lock, local echo
            _ => {
                self.unknown_s(format!("CSI {}{}", n, if on { "h" } else { "l" }));
                return;
            }
        }
        self.misc = true;
    }

    fn dec_mode(&mut self, n: u32, on: bool) {
        match n {
            1 => self.modes.decckm = on,
            5 => self.modes.reverse_screen = on,
            6 => {
                self.origin = on;
                self.modes.origin = on;
                self.goto(0, 0);
            }
            7 => {
                self.awm = on;
                self.modes.autowrap = on;
                if !on {
                    self.wrap = false;
                }
            }
            12 => self.modes.cursor_blink = on,
            25 => self.modes.cursor_visible = on,
            47 | 1047 => self.alt_screen(on, false),
            1048 => {
                if on {
                    self.save_cursor();
                } else {
                    self.restore_cursor();
                }
            }
            1049 => self.alt_screen(on, true),
            66 => self.modes.keypad = on,
            9 | 1000 | 1002 | 1003 => {
                if on {
                    self.modes.mouse_mode = n;
                } else if self.modes.mouse_mode == n {
                    self.modes.mouse_mode = 0;
                }
            }
            1004 => self.modes.focus_events = on,
            1005 => self.modes.mouse_utf8 = on,
            1006 => self.modes.mouse_sgr = on,
            1007 => self.modes.alt_scroll = on,
            1015 => self.modes.mouse_urxvt = on,
            2004 => self.modes.bracketed_paste = on,
            2026 => self.modes.sync = on,
            _ if dec_ignored(n) || (n == 69 && !on) => return, // 69: left and right margins stay off
            _ => {
                self.unknown_s(format!("CSI ?{}{}", n, if on { "h" } else { "l" }));
                return;
            }
        }
        self.misc = true;
    }

    /// Modes 47, 1047 (`save` false) and 1049 (`save` true). The alternate
    /// grid exists only while it is shown.
    fn alt_screen(&mut self, on: bool, save: bool) {
        if on == self.on_alt {
            return;
        }
        if on {
            if save {
                self.save_cursor();
            }
            self.alt = Some(self.plain_rows(self.rows));
            self.on_alt = true;
            self.wa.clear();
        } else {
            self.on_alt = false;
            self.alt = None;
            self.wa.clear();
            self.saved[1] = None;
            if save {
                self.restore_cursor();
            }
        }
        self.wrap = false;
        self.modes.alt_screen = on;
        self.modes.kitty_flags = self.kitty[if on { 1 } else { 0 }].last().copied().unwrap_or(0);
        self.upd();
        self.epoch += 1;
        self.misc = true;
    }
}

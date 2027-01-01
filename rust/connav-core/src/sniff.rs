//! What kind of file an entry is, for one line of a dialog: from its facts
//! and, for a file, from its first `HEAD` bytes. No other program is asked,
//! and nothing beyond these bytes is read.
//!
//! The answer is a word that never changes (`KINDS`), which a screen has its
//! own text for, and `detail`: what the bytes say of themselves, the version
//! of a format, a size, a name (`v3.0 bin i386/x86_64 patchelf-0.15.0-1.el9`
//! for a package). `detail` is written by whoever made the file, to be shown
//! and not to be believed: it is one line of characters that draw something,
//! `DETAIL` cells wide at the most (`line`).
//!
//! `shown` is the one function of the engine for such a text. Other texts
//! that somebody else wrote leave the engine as they are, because a caller
//! has to give them back or compare them: the names of entries and of the
//! members of archives, the text of a link (`Engine::read_link`, the detail
//! of a question), the paths in the errors and the log lines of a job, the
//! names of accounts. Who draws them passes them through `shown`. (The screen
//! itself puts U+FFFD for every control character, `console_ui/screen.py`,
//! `clean`, and no more than that.)
//!
//! The bytes are anybody's: every number in them is looked up in the head by
//! `Head`, which has no byte outside it, and no length of theirs is ever
//! used to take memory or to go on in a loop (`any_bytes_are_harmless`).

use std::sync::OnceLock;

use regex_automata::meta::Regex;

use crate::provider::{Entry, BROKEN, SPECIAL};
use crate::text::Text;

/// Bytes that are looked at.
pub const HEAD: usize = 4096;
/// Cells of `Info::detail`.
const DETAIL: usize = 200;
/// Marks (accents and the like) that are left on one character.
const MARKS: usize = 2;

/// Every value of `Info::kind`.
pub const KINDS: [&str; 44] = [
    // by the facts
    "folder", "link", "broken-link", "device", "pipe", "socket", "special", "empty", "not-here", "unreadable",
    // programs
    "elf", "pe", "mach-o", "java-class", "wasm", "script",
    // packages and archives
    "rpm", "deb", "ar", "gzip", "xz", "zstd", "bzip2", "lz4", "zip", "jar", "epub", "office", "open-document", "tar", "7z", "rar", "cab",
    // documents and pictures
    "pdf", "postscript", "png", "jpeg", "gif", "webp", "bmp",
    // others
    "sqlite", "media", "text", "data",
];

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Info {
    /// One of `KINDS`.
    pub kind: &'static str,
    pub detail: String,
}

fn info(kind: &'static str, detail: impl Into<String>) -> Info {
    Info { kind, detail: line(&detail.into()) }
}

/// What a character may be to be in a line: a letter, a number, punctuation
/// or a symbol, and a mark that goes onto the character before it. What the
/// Unicode standard gives no picture of its own (`Default_Ignorable`: joiners,
/// fillers, variation selectors, tags) is neither, and the blank that counts
/// as a symbol (U+2800) is not either.
fn drawn() -> &'static [Regex; 2] {
    static CLASSES: OnceLock<[Regex; 2]> = OnceLock::new();
    CLASSES.get_or_init(|| {
        [r"^[[\p{L}\p{N}\p{P}\p{S}]--[\p{Default_Ignorable_Code_Point}\x{2800}]]$", r"^[\p{M}--\p{Default_Ignorable_Code_Point}]$"]
            .map(|class| Regex::new(class).expect("a class of characters"))
    })
}

/// The cells of a terminal a drawn character takes: two for the wide ones of
/// East Asia and for pictures. Where terminals differ it is two, so a line is
/// never wider than it was counted.
fn cells(c: char) -> usize {
    match c as u32 {
        0x1100..=0x115F | 0x2300..=0x23FF | 0x25A0..=0x27BF | 0x2900..=0x2BFF | 0x2E80..=0xA4CF | 0xA960..=0xA97F => 2,
        0xAC00..=0xD7FF | 0xF900..=0xFAFF | 0xFE10..=0xFE19 | 0xFE30..=0xFE6F | 0xFF01..=0xFF60 | 0xFFE0..=0xFFE6 => 2,
        0x1_6FE0..=0x1_B2FF | 0x1_D300..=0x1_D37F | 0x1_F000..=0x1_FAFF | 0x2_0000..=0x3_FFFF => 2,
        _ => 1,
    }
}

/// `s` as a detail: `shown` without the blanks at its end, `DETAIL` cells
/// wide at the most.
pub fn line(s: &str) -> String {
    clean(s.trim_end().chars(), DETAIL)
}

/// `text` as one line that shows as it is, `most` cells wide at the most (an
/// `…` is its end when there was more). What is allowed stays: the characters
/// of `drawn`, the plain space, and `MARKS` marks on one character. Every other
/// character, one that nobody can see or that turns the direction of a text
/// among them, is a `?`, and so is a byte of a name that is no Unicode. The
/// result is to be drawn and nothing else: two names can look the same.
pub fn shown(text: &Text, most: usize) -> String {
    // (a surrogate without its partner is no character: U+0000 is not drawn)
    clean(text.chars().map(|c| char::from_u32(c).unwrap_or('\0')), most)
}

fn clean(s: impl Iterator<Item = char>, most: usize) -> String {
    let [shown, mark] = drawn();
    let (mut out, mut width, mut marks) = (String::new(), 0, MARKS);
    // (the end of what has room when the end mark comes too)
    let mut room = 0;
    if most == 0 {
        return out;
    }
    for c in s {
        let is = |class: &Regex| class.is_match(c.encode_utf8(&mut [0; 4]) as &str);
        let (c, wide) = if c == ' ' || c.is_ascii_graphic() || is(shown) {
            marks = 0;
            (c, cells(c))
        } else if marks < MARKS && is(mark) {
            marks += 1;
            // (some take a cell of their own)
            (c, 1)
        } else {
            ('?', 1)
        };
        if width + wide > most {
            out.truncate(room);
            out.push('\u{2026}');
            break;
        }
        out.push(c);
        width += wide;
        if width < most {
            room = out.len();
        }
    }
    out
}

/// What the facts of the entry say, where they are enough. None: it is a
/// file whose bytes have to be looked at.
pub fn of_entry(entry: &Entry) -> Option<Info> {
    let stat = entry.stat.as_ref();
    let mode = stat.and_then(|s| s.mode).unwrap_or(0) & 0o170000;
    if entry.is_link() {
        return Some(info(if entry.flags & BROKEN != 0 { "broken-link" } else { "link" }, ""));
    }
    if entry.is_dir() {
        return Some(info("folder", ""));
    }
    match mode {
        0o020000 => return Some(info("device", "character device")),
        0o060000 => return Some(info("device", "block device")),
        0o010000 => return Some(info("pipe", "")),
        0o140000 => return Some(info("socket", "")),
        _ => {}
    }
    if entry.flags & SPECIAL != 0 {
        return Some(info("special", ""));
    }
    // FILE_ATTRIBUTE_OFFLINE, _RECALL_ON_OPEN, _RECALL_ON_DATA_ACCESS: the
    // bytes are at a service that keeps the file, and to read one fetches it
    if stat.is_some_and(|s| s.attrs & 0x0044_1000 != 0) {
        return Some(info("not-here", ""));
    }
    (stat.and_then(|s| s.size) == Some(0)).then(|| info("empty", ""))
}

/// The first bytes of a file. Beyond them there is nothing.
#[derive(Clone, Copy)]
struct Head<'a>(&'a [u8]);

impl<'a> Head<'a> {
    fn at(&self, from: usize, len: usize) -> Option<&'a [u8]> {
        self.0.get(from..from.checked_add(len)?)
    }

    fn has(&self, from: usize, what: &[u8]) -> bool {
        self.at(from, what.len()) == Some(what)
    }

    fn byte(&self, at: usize) -> Option<u8> {
        self.0.get(at).copied()
    }

    fn u16(&self, at: usize, big: bool) -> Option<u16> {
        let b: [u8; 2] = self.at(at, 2)?.try_into().ok()?;
        Some(if big { u16::from_be_bytes(b) } else { u16::from_le_bytes(b) })
    }

    fn u32(&self, at: usize, big: bool) -> Option<u32> {
        let b: [u8; 4] = self.at(at, 4)?.try_into().ok()?;
        Some(if big { u32::from_be_bytes(b) } else { u32::from_le_bytes(b) })
    }

    /// The bytes from `from` up to one that is in `ends`, or `len` of them.
    fn word(&self, from: usize, len: usize, ends: &[u8]) -> &'a [u8] {
        let rest = self.0.get(from..).unwrap_or_default();
        let rest = &rest[..rest.len().min(len)];
        &rest[..rest.iter().position(|b| ends.contains(b)).unwrap_or(rest.len())]
    }
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).trim().to_string()
}

/// `width x height`, when both are there.
fn size(width: Option<u32>, height: Option<u32>) -> String {
    match (width, height) {
        (Some(w), Some(h)) => format!("{w} x {h}"),
        _ => String::new(),
    }
}

/// What the first bytes of a file say. `whole`: they are all it has.
pub fn of_bytes(head: &[u8], whole: bool) -> Info {
    let h = Head(&head[..head.len().min(HEAD)]);
    let whole = whole && head.len() <= HEAD;
    if h.0.is_empty() {
        return info("empty", "");
    }
    if h.has(0, b"\x7fELF") {
        return elf(h);
    }
    if h.has(0, b"MZ") {
        if let Some(found) = pe(h) {
            return found;
        }
    }
    if h.has(0, b"\xed\xab\xee\xdb") {
        return rpm(h);
    }
    if h.has(0, b"!<arch>\n") {
        let deb = h.has(8, b"debian-binary");
        return if deb { info("deb", format!("v{}", text(h.word(68, 8, b"\n")))) } else { info("ar", "") };
    }
    if h.has(0, b"PK\x03\x04") {
        return zip(h);
    }
    if h.has(0, b"PK\x05\x06") {
        return info("zip", "no entries");
    }
    if h.has(0, b"\x1f\x8b\x08") {
        // the name comes first only when nothing else does
        let named = h.byte(3).is_some_and(|f| f & 0x0C == 0x08);
        return info("gzip", if named { text(h.word(10, 256, b"\0")) } else { String::new() });
    }
    if h.has(0, b"\x89PNG\r\n\x1a\n") {
        return info("png", size(h.u32(16, true).filter(|_| h.has(12, b"IHDR")), h.u32(20, true)));
    }
    if h.has(0, b"GIF87a") || h.has(0, b"GIF89a") {
        let n = |at| h.u16(at, false).map(u32::from);
        return info("gif", size(n(6), n(8)));
    }
    if h.has(0, b"\xff\xd8\xff") {
        return info("jpeg", jpeg(h));
    }
    if h.has(0, b"RIFF") && h.has(8, b"WEBP") {
        return info("webp", "");
    }
    if h.has(0, b"BM") && h.u32(14, false).is_some_and(|n| (12..=124).contains(&n)) {
        return info("bmp", if h.u32(14, false) == Some(12) { String::new() } else { size(h.u32(18, false), h.u32(22, false).map(|n| (n as i32).unsigned_abs())) });
    }
    if h.has(0, b"%PDF-") {
        return info("pdf", format!("v{}", text(h.word(5, 8, b"\r\n \t%"))));
    }
    if h.has(0, b"%!PS") {
        return info("postscript", text(h.word(2, 40, b"\r\n")));
    }
    if h.has(0, b"\xca\xfe\xba\xbe") {
        // a class file and a program for several machines begin alike: the
        // second has the number of machines where the first has its version
        return match h.u32(4, true) {
            Some(n) if n < 40 => info("mach-o", format!("{n} architectures")),
            Some(n) => info("java-class", format!("v{}.{}", n & 0xffff, n >> 16)),
            None => info("data", ""),
        };
    }
    for (magic, bits) in [(&b"\xfe\xed\xfa\xce"[..], 32), (b"\xce\xfa\xed\xfe", 32), (b"\xfe\xed\xfa\xcf", 64), (b"\xcf\xfa\xed\xfe", 64)] {
        if h.has(0, magic) {
            return info("mach-o", format!("{bits}-bit"));
        }
    }
    if h.has(0, b"SQLite format 3\0") {
        return info("sqlite", "v3");
    }
    if h.has(0, b"Rar!\x1a\x07") {
        return info("rar", if h.has(6, b"\x01\0") { "v5" } else { "v4" });
    }
    for (magic, kind) in [
        (&b"\xfd7zXZ\0"[..], "xz"),
        (b"\x28\xb5\x2f\xfd", "zstd"),
        (b"\x04\x22\x4d\x18", "lz4"),
        (b"7z\xbc\xaf\x27\x1c", "7z"),
        (b"MSCF\0\0\0\0", "cab"),
        (b"\0asm", "wasm"),
    ] {
        if h.has(0, magic) {
            return info(kind, "");
        }
    }
    if h.has(0, b"BZh") && h.byte(3).is_some_and(|b| b.is_ascii_digit()) && (h.has(4, b"1AY&SY") || h.has(4, b"\x17rE8P\x90")) {
        return info("bzip2", "");
    }
    if h.has(257, b"ustar") {
        return info("tar", text(h.word(0, 100, b"\0")));
    }
    if let Some(what) = media(h) {
        return info("media", what);
    }
    if h.has(0, b"#!") {
        return info("script", text(h.word(2, 256, b"\r\n")));
    }
    of_text(h.0, whole)
}

fn elf(h: Head) -> Info {
    let (Some(class @ 1..=2), Some(data @ 1..=2)) = (h.byte(4), h.byte(5)) else { return info("elf", "") };
    let big = data == 2;
    let kind = match h.u16(16, big) {
        Some(1) => "object file",
        Some(2) => "program",
        Some(3) => "program or shared library",
        Some(4) => "core dump",
        _ => "",
    };
    let machine = h.u16(18, big).map_or(String::new(), |n| match n {
        2 => "SPARC".into(),
        3 => "i386".into(),
        8 => "MIPS".into(),
        20 => "PowerPC".into(),
        21 => "PowerPC64".into(),
        22 => "S/390".into(),
        40 => "ARM".into(),
        42 => "SuperH".into(),
        43 => "SPARC64".into(),
        50 => "IA-64".into(),
        62 => "x86-64".into(),
        183 => "AArch64".into(),
        243 => "RISC-V".into(),
        247 => "BPF".into(),
        258 => "LoongArch".into(),
        n => format!("machine {n}"),
    });
    let order = if big { "big-endian" } else { "little-endian" };
    info("elf", format!("{}-bit {order} {machine} {kind}", u32::from(class) * 32))
}

fn pe(h: Head) -> Option<Info> {
    let at = h.u32(0x3c, false)? as usize;
    if !h.has(at, b"PE\0\0") {
        // (further back than the head, or a program of DOS)
        return Some(info("pe", if at < HEAD { "DOS" } else { "" })).filter(|_| h.0.len() >= 64);
    }
    let machine = match h.u16(at + 4, false)? {
        0x014c => "i386".into(),
        0x8664 => "x86-64".into(),
        0x01c0 | 0x01c4 => "ARM".into(),
        0xaa64 => "AArch64".into(),
        n => format!("machine {n:#x}"),
    };
    let library = h.u16(at + 22, false)? & 0x2000 != 0;
    let what = match h.u16(at + 24 + 68, false) {
        _ if library => " library",
        Some(1) => " driver",
        Some(2) => " program with windows",
        Some(3) => " console program",
        _ => "",
    };
    Some(info("pe", format!("{machine}{what}")))
}

/// The lead of a package: its version, what it is for and its name, as the
/// program `file` shows them.
fn rpm(h: Head) -> Info {
    let (Some(major), Some(minor), Some(kind), Some(arch)) = (h.byte(4), h.byte(5), h.u16(6, true), h.u16(8, true)) else { return info("rpm", "") };
    let kind = match kind {
        0 => "bin",
        1 => "src",
        _ => "?",
    };
    let arch = match arch {
        1 => "i386/x86_64".into(),
        2 => "Alpha".into(),
        3 => "Sparc".into(),
        4 => "MIPS".into(),
        5 => "PowerPC".into(),
        9 => "IA64".into(),
        12 => "ARM".into(),
        14 => "S/390".into(),
        15 => "S/390x".into(),
        16 => "PowerPC64".into(),
        19 => "AArch64".into(),
        n => format!("arch {n}"),
    };
    info("rpm", format!("v{major}.{minor} {kind} {arch} {}", text(h.word(10, 66, b"\0"))))
}

/// An archive, or one of the formats that are one: its first entry tells.
fn zip(h: Head) -> Info {
    let len = h.u16(26, false).unwrap_or(0) as usize;
    let name = h.at(30, len).unwrap_or_default();
    let more = h.u16(28, false).unwrap_or(0) as usize;
    match name {
        b"mimetype" => {
            let what = h.word(30 + len + more, 80, b"\0P\r\n");
            if what == b"application/epub+zip" {
                return info("epub", "");
            }
            if let Some(kind) = what.strip_prefix(b"application/vnd.oasis.opendocument.") {
                return info("open-document", text(kind));
            }
            info("zip", text(what))
        }
        b"[Content_Types].xml" | b"_rels/.rels" => info("office", ""),
        b"META-INF/" | b"META-INF/MANIFEST.MF" => info("jar", ""),
        _ => {
            let version = h.u16(4, false).unwrap_or(0) & 0xff;
            info("zip", format!("v{}.{}", version / 10, version % 10))
        }
    }
}

/// The size of a picture, when its frame begins in the head.
fn jpeg(h: Head) -> String {
    let mut at = 2usize;
    // (each round goes on by two bytes at least, so this ends)
    while let (Some(0xff), Some(mark)) = (h.byte(at), h.byte(at + 1)) {
        if matches!(mark, 0xc0..=0xcf) && !matches!(mark, 0xc4 | 0xc8 | 0xcc) {
            let n = |at| h.u16(at, true).map(u32::from);
            return size(n(at + 7), n(at + 5));
        }
        match h.u16(at + 2, true) {
            Some(len) if mark != 0xda => at += 2 + len as usize,
            _ => break,
        }
    }
    String::new()
}

fn media(h: Head) -> Option<String> {
    if h.has(0, b"RIFF") && (h.has(8, b"WAVE") || h.has(8, b"AVI ")) {
        return Some(text(h.word(8, 4, b"")));
    }
    if h.has(4, b"ftyp") {
        return Some(format!("MP4 {}", text(h.word(8, 4, b""))));
    }
    let known = [(&b"OggS"[..], "Ogg"), (b"fLaC", "FLAC"), (b"ID3", "MP3"), (b"\x1a\x45\xdf\xa3", "Matroska")];
    known.iter().find(|(magic, _)| h.has(0, magic)).map(|(_, name)| name.to_string())
}

/// Is it text, and in which form? What is none of these is data.
fn of_text(b: &[u8], whole: bool) -> Info {
    let ends = |crlf: usize, lf: usize| match (crlf, lf) {
        (0, _) => "",
        (n, all) if n == all => ", CRLF",
        _ => ", CRLF and LF",
    };
    for (mark, big) in [(&b"\xff\xfe"[..], false), (b"\xfe\xff", true)] {
        if b.starts_with(mark) {
            let units = b[2..].chunks_exact(2).map(|c| if big { u16::from_be_bytes([c[0], c[1]]) } else { u16::from_le_bytes([c[0], c[1]]) });
            let odd = units.filter(|u| *u < 32 && !matches!(u, 9 | 10 | 12 | 13)).count();
            return if odd == 0 { info("text", if big { "UTF-16 BE" } else { "UTF-16 LE" }) } else { info("data", "") };
        }
    }
    let (marked, body) = match b.strip_prefix(b"\xef\xbb\xbf") {
        Some(body) => (true, body),
        None => (false, b),
    };
    // (the controls a text has: tab, the line ends, form feed, backspace,
    // escape for colours)
    if body.iter().any(|c| (*c < 32 && !matches!(c, 7..=13 | 27)) || *c == 127) {
        return info("data", "");
    }
    let lf = body.iter().filter(|c| **c == b'\n').count();
    let ends = ends(body.windows(2).filter(|w| w == b"\r\n").count(), lf);
    let form = match std::str::from_utf8(body) {
        Ok(_) if marked => "UTF-8 with a mark",
        Ok(_) if body.is_ascii() => "ASCII",
        Ok(_) => "UTF-8",
        // a character that goes on behind the head
        Err(e) if !whole && e.error_len().is_none() => "UTF-8",
        // bytes of 0x80 to 0x9F are letters in the code pages of Windows
        Err(_) if body.iter().filter(|c| **c >= 0x80).count() * 3 <= body.len() => "8-bit",
        Err(_) => return info("data", ""),
    };
    info("text", format!("{form}{ends}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::provider::{Stat, DIR, LINK};
    use crate::text::Text;

    fn put(len: usize, parts: &[(usize, &[u8])]) -> Vec<u8> {
        let mut out = vec![0u8; len];
        for (at, bytes) in parts {
            out[*at..at + bytes.len()].copy_from_slice(bytes);
        }
        out
    }

    fn samples() -> Vec<(Vec<u8>, &'static str, &'static str)> {
        let zip = |name: &[u8], data: &[u8]| {
            let mut out = put(30, &[(0, b"PK\x03\x04"), (4, &[20, 0]), (26, &(name.len() as u16).to_le_bytes())]);
            out.extend_from_slice(name);
            out.extend_from_slice(data);
            out
        };
        let mut pe = put(400, &[(0, b"MZ"), (0x3c, &[0x80]), (0x80, b"PE\0\0"), (0x84, &[0x64, 0x86]), (0x96, &[0x22, 0]), (0x98 + 68, &[3])]);
        let console = pe.clone();
        pe[0x97] = 0x20;
        vec![
            (put(64, &[(0, b"\x7fELF"), (4, &[2, 1, 1]), (16, &[3, 0]), (18, &[62, 0])]), "elf", "64-bit little-endian x86-64 program or shared library"),
            (put(64, &[(0, b"\x7fELF"), (4, &[1, 2, 1]), (16, &[0, 2]), (18, &[0, 20])]), "elf", "32-bit big-endian PowerPC program"),
            (b"\x7fELF".to_vec(), "elf", ""),
            (console, "pe", "x86-64 console program"),
            (pe, "pe", "x86-64 library"),
            (put(100, &[(0, b"MZ"), (0x3c, &[0x40])]), "pe", "DOS"),
            (put(96, &[(0, b"\xed\xab\xee\xdb\x03\0\0\0\0\x01patchelf-0.15.0-1.el9")]), "rpm", "v3.0 bin i386/x86_64 patchelf-0.15.0-1.el9"),
            (put(96, &[(0, b"\xed\xab\xee\xdb\x03\0\0\x01\0\x13a\x1b[2J\xff")]), "rpm", "v3.0 src AArch64 a?[2J\u{fffd}"),
            (b"!<arch>\ndebian-binary   1410122664  0     0     100644  4         `\n2.0\n".to_vec(), "deb", "v2.0"),
            (b"!<arch>\nx.o/            0           0     0     644     4         `\n".to_vec(), "ar", ""),
            (zip(b"a.txt", b"x"), "zip", "v2.0"),
            (zip(b"mimetype", b"application/epub+zipPK"), "epub", ""),
            (zip(b"mimetype", b"application/vnd.oasis.opendocument.textPK"), "open-document", "text"),
            (zip(b"[Content_Types].xml", b""), "office", ""),
            (zip(b"META-INF/", b""), "jar", ""),
            (b"PK\x05\x06\0\0".to_vec(), "zip", "no entries"),
            (b"\x1f\x8b\x08\x08\0\0\0\0\0\x03notes.txt\0abc".to_vec(), "gzip", "notes.txt"),
            (b"\x1f\x8b\x08\0\0\0\0\0\0\x03abc".to_vec(), "gzip", ""),
            (b"\xfd7zXZ\0\0".to_vec(), "xz", ""),
            (b"\x28\xb5\x2f\xfd\0".to_vec(), "zstd", ""),
            (b"BZh91AY&SY\0".to_vec(), "bzip2", ""),
            (b"BZh9 is no such file".to_vec(), "text", "ASCII"),
            (put(512, &[(0, b"dir/first"), (257, b"ustar\x0000")]), "tar", "dir/first"),
            (b"7z\xbc\xaf\x27\x1c\0\x04".to_vec(), "7z", ""),
            (b"%PDF-1.7\n%\xe2\xe3".to_vec(), "pdf", "v1.7"),
            (put(33, &[(0, b"\x89PNG\r\n\x1a\n"), (12, b"IHDR"), (18, &[2, 0]), (23, &[9])]), "png", "512 x 9"),
            (put(40, &[(0, b"\xff\xd8\xff\xe0\0\x10JFIF"), (20, &[0xff, 0xc0, 0, 17, 8, 0, 48, 0, 64])]), "jpeg", "64 x 48"),
            (b"\xff\xd8\xff\xe0\0\x10JFIF".to_vec(), "jpeg", ""),
            (b"GIF89a\x10\0\x20\0".to_vec(), "gif", "16 x 32"),
            (b"#!/usr/bin/env python3\r\nx".to_vec(), "script", "/usr/bin/env python3"),
            (b"\xca\xfe\xba\xbe\0\0\0\x34".to_vec(), "java-class", "v52.0"),
            (b"\xca\xfe\xba\xbe\0\0\0\x02".to_vec(), "mach-o", "2 architectures"),
            (b"SQLite format 3\0".to_vec(), "sqlite", "v3"),
            (b"a line\nanother\n".to_vec(), "text", "ASCII"),
            (b"a line\r\nanother\r\n".to_vec(), "text", "ASCII, CRLF"),
            (b"a line\r\nanother\n".to_vec(), "text", "ASCII, CRLF and LF"),
            ("gr\u{fc}n\n".as_bytes().to_vec(), "text", "UTF-8"),
            (b"\xef\xbb\xbfa".to_vec(), "text", "UTF-8 with a mark"),
            (b"gr\xfcn\n".to_vec(), "text", "8-bit"),
            (b"\xff\xfea\0\n\0".to_vec(), "text", "UTF-16 LE"),
            (b"\xfe\xff\0a".to_vec(), "text", "UTF-16 BE"),
            (b"\xff\xfe\x01\0".to_vec(), "data", ""),
            (b"\0\x01\x02".to_vec(), "data", ""),
            (b"\xff\xfd\xfc".to_vec(), "data", ""),
            (Vec::new(), "empty", ""),
        ]
    }

    #[test]
    fn what_the_bytes_say() {
        for (bytes, kind, detail) in samples() {
            let found = of_bytes(&bytes, true);
            assert_eq!((found.kind, found.detail.as_str()), (kind, detail), "{:?}", String::from_utf8_lossy(&bytes[..bytes.len().min(20)]));
        }
        // a character that the head cuts in two
        let long = [b"a".repeat(HEAD - 1), "\u{4e2d}".as_bytes().to_vec()].concat();
        assert_eq!(of_bytes(&long, true).detail, "UTF-8");
        assert_eq!(of_bytes(&long[..HEAD], false).detail, "UTF-8");
        assert_eq!(of_bytes(&long[..HEAD], true).detail, "8-bit");
        assert_eq!(of_bytes(&[b"#!".to_vec(), b"x".repeat(900)].concat(), true).detail.chars().count(), DETAIL);
    }

    #[test]
    fn what_the_facts_say() {
        let of = |flags: u32, mode: Option<u32>, size: u64, attrs: u32| {
            let stat = Stat { mode, size: Some(size), attrs, ..Stat::default() };
            of_entry(&Entry { name: Text::from("x"), flags, stat: Some(stat) }).map(|i| i.kind)
        };
        assert_eq!(of(DIR, Some(0o040755), 0, 0), Some("folder"));
        assert_eq!(of(DIR | LINK, Some(0o120777), 0, 0), Some("link"));
        assert_eq!(of(BROKEN | LINK, Some(0o120777), 0, 0), Some("broken-link"));
        assert_eq!(of(SPECIAL, Some(0o020600), 0, 0), Some("device"));
        assert_eq!(of(SPECIAL, Some(0o060600), 0, 0), Some("device"));
        assert_eq!(of(SPECIAL, Some(0o010600), 0, 0), Some("pipe"));
        assert_eq!(of(SPECIAL, Some(0o140600), 0, 0), Some("socket"));
        assert_eq!(of(SPECIAL, None, 0, 0), Some("special"));
        assert_eq!(of(0, None, 9, 0x40_0020), Some("not-here"));
        assert_eq!(of(0, None, 0, 0x20), Some("empty"));
        assert_eq!(of(0, Some(0o100644), 1, 0), None);
        assert_eq!(of_entry(&Entry { name: Text::from("x"), flags: 0, stat: None }), None);
    }

    #[test]
    fn a_line_shows_as_it_is() {
        assert_eq!(line("a\nb\u{202e}c\u{7f}\u{9b}d \t"), "a?b?c??d");
        for same in ["", "x86-64, version 1", "\u{4e2d}\u{6587} \u{c4}\u{e9}\u{3a9}\u{416}\u{5d0}\u{627}\u{905}\u{ac00}", "a\u{301}\u{302}b\u{301}", "\u{20ac}\u{a7}\u{2603}\u{1f600}\u{bd}\u{2167}", "\u{fffd}"] {
            assert_eq!(line(same), same);
        }
        // nobody sees these, or they turn a text: one of each block
        let hidden = "\u{0}\u{1b}\u{85}\u{a0}\u{ad}\u{34f}\u{61c}\u{70f}\u{115f}\u{1160}\u{17b4}\u{180b}\u{180e}\u{1680}\u{2003}\u{200b}\u{200d}\u{200f}\u{2028}\u{202a}\u{202e}\u{2060}\u{2066}\u{2069}\u{206f}\u{2800}\u{3000}\u{3164}\u{e000}\u{fe0f}\u{feff}\u{ffa0}\u{fff9}\u{fffb}\u{ffff}\u{110bd}\u{1bca0}\u{1d173}\u{e0001}\u{e0041}\u{e0100}\u{f0000}\u{10ffff}";
        for c in hidden.chars() {
            assert_eq!(line(&format!("a{c}b")), "a?b", "{:x}", c as u32);
        }
        // a number that no version of the standard has given to anybody
        assert_eq!(line("\u{378}\u{40000}"), "??");
        // a stack of marks, and marks on nothing
        assert_eq!(line(&format!("a{}b", "\u{301}".repeat(5))), "a\u{301}\u{301}???b");
        assert_eq!(line("\u{301}a"), "?a");
        assert_eq!(line("\n\u{301}"), "??");
    }

    #[test]
    fn a_text_for_a_screen() {
        let of = |s: &str, most| shown(&Text::from(s), most);
        assert_eq!(of("a\u{202e}b\r\n ", 9), "a?b?? ");
        // (a byte that is no UTF-8, and half of a pair)
        assert_eq!(shown(&Text::from_bytes(b"a\xffb"), 9), "a?b");
        assert_eq!(shown(&Text::from_code_points([0xd800, 'x' as u32]), 9), "?x");
        for (s, most, want) in [
            ("abc", 3, "abc"),
            ("abcd", 3, "ab\u{2026}"),
            ("abcd", 1, "\u{2026}"),
            ("a", 1, "a"),
            ("abcd", 0, ""),
            ("\u{4e2d}\u{4e2d}", 4, "\u{4e2d}\u{4e2d}"),
            ("\u{4e2d}\u{4e2d}", 3, "\u{4e2d}\u{2026}"),
            ("\u{4e2d}", 1, "\u{2026}"),
            ("", 5, ""),
        ] {
            assert_eq!(of(s, most), want, "{s} {most}");
        }
        let long = "x".repeat(1 << 16);
        assert_eq!(of(&long, usize::MAX), long);
    }

    #[test]
    fn a_line_has_an_end() {
        let wide = |s: &str| s.chars().map(cells).sum::<usize>();
        for (c, most) in [('x', DETAIL), ('\u{4e2d}', DETAIL / 2), ('\u{1f600}', DETAIL / 2)] {
            let fits = c.to_string().repeat(most);
            assert_eq!(line(&fits), fits);
            let long = line(&format!("{fits}{c}"));
            assert!(long.ends_with('\u{2026}') && wide(&long) <= DETAIL && wide(&long) >= DETAIL - 1, "{long}");
        }
        assert_eq!(line(&format!("{}\u{4e2d}", "x".repeat(DETAIL - 1))), format!("{}\u{2026}", "x".repeat(DETAIL - 1)));
        // (spaces at the end are none)
        assert_eq!(line(&format!("{}    ", "x".repeat(DETAIL))), "x".repeat(DETAIL));
        let marks = line(&"a\u{301}\u{301}".repeat(DETAIL));
        assert!(wide(&marks) <= DETAIL, "{}", wide(&marks));
        assert!(line(&"\u{301}".repeat(1 << 16)).len() < 4 * DETAIL);
    }

    /// Every sample cut at every length and with bytes that lie, and bytes
    /// from nowhere: an answer of `KINDS`, one line, and no panic.
    #[test]
    fn any_bytes_are_harmless() {
        let mut dice = 0x9E37_79B9_7F4A_7C15u64;
        let mut next = || {
            dice ^= dice << 13;
            dice ^= dice >> 7;
            dice ^= dice << 17;
            dice
        };
        let ok = |bytes: &[u8], whole: bool| {
            let found = of_bytes(bytes, whole);
            assert!(KINDS.contains(&found.kind), "{}", found.kind);
            assert!(found.detail.chars().count() <= DETAIL && !found.detail.chars().any(char::is_control), "{:?}", found.detail);
        };
        for (bytes, ..) in samples() {
            for len in 0..=bytes.len() {
                ok(&bytes[..len], len % 2 == 0);
            }
            for _ in 0..4000 {
                let mut b = bytes.clone();
                b.resize(b.len() + (next() % 64) as usize, 0xff);
                for _ in 0..1 + next() % 6 {
                    if !b.is_empty() {
                        // (behind the mark mostly, so that the format stays)
                        let at = (4 + next() as usize % b.len()).min(b.len() - 1);
                        b[at] = [0, 0xff, 0x7f, 0x80, next() as u8][next() as usize % 5];
                    }
                }
                ok(&b, next() % 2 == 0);
            }
        }
        for _ in 0..3000 {
            let b: Vec<u8> = (0..next() % 600).map(|_| next() as u8).collect();
            ok(&b, true);
        }
        ok(&vec![0xff; 3 * HEAD], true);
        // segments of a picture that go on to the end of the head
        ok(&[b"\xff\xd8".to_vec(), b"\xff\xe0\0\x02".repeat(HEAD)].concat(), true);
    }
}

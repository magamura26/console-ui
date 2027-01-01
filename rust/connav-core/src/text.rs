//! `Text`: a string that holds any file name, the same way on every system.
//!
//! A file name is not always Unicode. On Linux it is bytes; on Windows it is
//! UTF-16 that may hold a surrogate without its partner. Python shows both as
//! a `str` with lone surrogates: an undecodable byte `0xNN` becomes U+DCNN
//! ("surrogateescape", what `os.listdir` gives on Linux), and a lone UTF-16
//! surrogate stays the code point it is (Windows).
//!
//! `Text` stores exactly that sequence of code points, as UTF-8 that is
//! allowed to encode a surrogate in three bytes ("generalized UTF-8", the
//! encoding known as WTF-8). Consequences the engine relies on:
//!
//! * a `Text` and the Python `str` of the same name have the same code
//!   points, so comparing the bytes of two `Text`s orders them as Python
//!   orders the two `str`s (by code point);
//! * the conversion from and to the system's own form is lossless
//!   (`from_os`, `to_os`): list a directory, pass a name back, and the same
//!   file opens;
//! * names of other origins (an archive member, a remote file) are bytes and
//!   enter with `from_bytes`, which escapes like Linux does, on every system.
//!
//! Invariant: the bytes are well-formed generalized UTF-8, and a high
//! surrogate is never followed by a low one (the pair is stored as the one
//! character it encodes). Every constructor keeps it.

use std::ffi::{OsStr, OsString};
use std::fmt;

use crate::error::Result;
#[cfg(unix)]
use crate::error::{Code, Error};

#[derive(Clone, PartialEq, Eq, Hash, PartialOrd, Ord, Default)]
pub struct Text(Vec<u8>);

impl Text {
    pub fn new() -> Text {
        Text(Vec::new())
    }

    /// The stored bytes (generalized UTF-8).
    pub fn as_bytes(&self) -> &[u8] {
        &self.0
    }

    /// Has it more than `most` UTF-16 units? For a short text only its
    /// length in bytes is looked at.
    pub fn is_longer(&self, most: usize) -> bool {
        // (each byte is one unit, or a character has fewer units than bytes)
        self.len() > most && self.as_bytes().iter().map(|b| usize::from(b & 0xc0 != 0x80) + usize::from(*b >= 0xf0)).sum::<usize>() > most
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// The text as `&str` when it holds no lone surrogate.
    pub fn to_str(&self) -> Option<&str> {
        std::str::from_utf8(&self.0).ok()
    }

    /// For messages and logs only: surrogates become U+FFFD.
    pub fn to_string_lossy(&self) -> String {
        String::from_utf8_lossy(&self.0).into_owned()
    }

    /// The code points, lone surrogates included.
    pub fn chars(&self) -> Chars<'_> {
        Chars { bytes: &self.0, at: 0 }
    }

    pub fn starts_with(&self, prefix: &Text) -> bool {
        self.0.starts_with(&prefix.0)
    }

    /// From code points. A value that is no code point (above U+10FFFF) is
    /// U+FFFD.
    pub fn from_code_points<I: IntoIterator<Item = u32>>(points: I) -> Text {
        let mut t = Text::new();
        for c in points {
            t.push_code_point(c);
        }
        t
    }

    /// Appends one code point, joining it with a high surrogate before it.
    pub fn push_code_point(&mut self, c: u32) {
        let c = if c > 0x10FFFF { 0xFFFD } else { c };
        if (0xDC00..=0xDFFF).contains(&c) {
            let n = self.0.len();
            if n >= 3 && self.0[n - 3] == 0xED && (0xA0..=0xAF).contains(&self.0[n - 2]) {
                let hi = 0xD000 | ((self.0[n - 2] as u32 & 0x3F) << 6) | (self.0[n - 1] as u32 & 0x3F);
                self.0.truncate(n - 3);
                push_raw(&mut self.0, 0x10000 + ((hi - 0xD800) << 10) + (c - 0xDC00));
                return;
            }
        }
        push_raw(&mut self.0, c);
    }

    /// Appends `other`.
    pub fn push(&mut self, other: &Text) {
        let first_low = other.0.len() >= 3 && other.0[0] == 0xED && (0xB0..=0xBF).contains(&other.0[1]);
        if first_low {
            // may complete a pair with the last character here
            let mut it = other.chars();
            if let Some(c) = it.next() {
                self.push_code_point(c);
            }
            self.0.extend_from_slice(&other.0[3..]);
        } else {
            self.0.extend_from_slice(&other.0);
        }
    }

    pub fn push_str(&mut self, s: &str) {
        self.0.extend_from_slice(s.as_bytes());
    }

    /// From bytes that are a name somewhere else (an archive, a remote
    /// host): valid UTF-8 is taken as it is, every other byte `0xNN` becomes
    /// U+DCNN. `to_bytes` is the way back.
    pub fn from_bytes(bytes: &[u8]) -> Text {
        match std::str::from_utf8(bytes) {
            Ok(_) => Text(bytes.to_vec()),
            Err(_) => {
                let mut out = Vec::with_capacity(bytes.len() + 8);
                for chunk in bytes.utf8_chunks() {
                    out.extend_from_slice(chunk.valid().as_bytes());
                    for &b in chunk.invalid() {
                        push_raw(&mut out, 0xDC00 + b as u32);
                    }
                }
                Text(out)
            }
        }
    }

    /// The bytes `from_bytes` was given. None when the text holds a
    /// surrogate that stands for no byte (anything but U+DC80..U+DCFF).
    pub fn to_bytes(&self) -> Option<Vec<u8>> {
        if self.to_str().is_some() {
            return Some(self.0.clone());
        }
        let mut out = Vec::with_capacity(self.0.len());
        let b = &self.0;
        let mut i = 0;
        while i < b.len() {
            if b[i] == 0xED && i + 2 < b.len() && b[i + 1] >= 0xA0 {
                let c = 0xD000 | ((b[i + 1] as u32 & 0x3F) << 6) | (b[i + 2] as u32 & 0x3F);
                if !(0xDC80..=0xDCFF).contains(&c) {
                    return None;
                }
                out.push((c - 0xDC00) as u8);
                i += 3;
            } else {
                out.push(b[i]);
                i += 1;
            }
        }
        Some(out)
    }

    /// From UTF-16 that may hold lone surrogates (a Windows name).
    pub fn from_wide(wide: &[u16]) -> Text {
        let mut out = Vec::with_capacity(wide.len() + wide.len() / 2);
        let mut i = 0;
        while i < wide.len() {
            let u = wide[i] as u32;
            i += 1;
            if (0xD800..=0xDBFF).contains(&u) && i < wide.len() {
                let v = wide[i] as u32;
                if (0xDC00..=0xDFFF).contains(&v) {
                    i += 1;
                    push_raw(&mut out, 0x10000 + ((u - 0xD800) << 10) + (v - 0xDC00));
                    continue;
                }
            }
            push_raw(&mut out, u);
        }
        Text(out)
    }

    /// As UTF-16, lone surrogates kept.
    pub fn to_wide(&self) -> Vec<u16> {
        let mut out = Vec::with_capacity(self.0.len());
        for c in self.chars() {
            if c >= 0x10000 {
                let c = c - 0x10000;
                out.push(0xD800 + (c >> 10) as u16);
                out.push(0xDC00 + (c & 0x3FF) as u16);
            } else {
                out.push(c as u16);
            }
        }
        out
    }

    /// From a name or path as this system gives it. Lossless.
    pub fn from_os(s: &OsStr) -> Text {
        if let Some(valid) = s.to_str() {
            return Text(valid.as_bytes().to_vec());
        }
        #[cfg(unix)]
        {
            use std::os::unix::ffi::OsStrExt;
            Text::from_bytes(s.as_bytes())
        }
        #[cfg(windows)]
        {
            use std::os::windows::ffi::OsStrExt;
            let wide: Vec<u16> = s.encode_wide().collect();
            Text::from_wide(&wide)
        }
    }

    /// The form this system takes. Fails with `invalid-name` for a text no
    /// name of this system can be: on Unix a surrogate that stands for no
    /// byte.
    pub fn to_os(&self) -> Result<OsString> {
        if let Some(valid) = self.to_str() {
            return Ok(OsString::from(valid.to_owned()));
        }
        #[cfg(unix)]
        {
            use std::os::unix::ffi::OsStringExt;
            match self.to_bytes() {
                Some(bytes) => Ok(OsString::from_vec(bytes)),
                None => Err(Error::new(Code::InvalidName).with_path(self)),
            }
        }
        #[cfg(windows)]
        {
            use std::os::windows::ffi::OsStringExt;
            Ok(OsString::from_wide(&self.to_wide()))
        }
    }

    /// Like `to_os`, for showing: what cannot be converted is replaced.
    pub fn to_os_lossy(&self) -> OsString {
        self.to_os().unwrap_or_else(|_| OsString::from(self.to_string_lossy()))
    }

    /// What Python's `str.lower()` gives for the same string: the full
    /// Unicode mapping (one character may become two; a capital sigma at the
    /// end of a word becomes the final form). Surrogates stay, and they end a
    /// word on both sides, as in Python, where they are neither cased nor
    /// ignorable. Rust and Python each carry their own Unicode tables; a
    /// character that only one of them knows may come out differently.
    pub fn lower(&self) -> Text {
        if self.0.is_ascii() {
            return Text(self.0.to_ascii_lowercase());
        }
        if let Some(s) = self.to_str() {
            return Text(s.to_lowercase().into_bytes());
        }
        let b = &self.0;
        let mut out = Vec::with_capacity(b.len());
        let (mut i, mut start) = (0, 0);
        let flush = |out: &mut Vec<u8>, from: usize, to: usize| {
            if to > from {
                // between two surrogates the bytes are plain UTF-8
                if let Ok(s) = std::str::from_utf8(&b[from..to]) {
                    out.extend_from_slice(s.to_lowercase().as_bytes());
                } else {
                    out.extend_from_slice(&b[from..to]);
                }
            }
        };
        while i < b.len() {
            if b[i] == 0xED && i + 2 < b.len() && b[i + 1] >= 0xA0 {
                flush(&mut out, start, i);
                out.extend_from_slice(&b[i..i + 3]);
                i += 3;
                start = i;
            } else {
                i += 1;
            }
        }
        flush(&mut out, start, b.len());
        Text(out)
    }

    /// Checks bytes from outside: generalized UTF-8, pairs joined.
    pub fn from_generalized(bytes: &[u8]) -> Option<Text> {
        if std::str::from_utf8(bytes).is_ok() {
            return Some(Text(bytes.to_vec()));
        }
        let mut t = Text::new();
        let mut i = 0;
        while i < bytes.len() {
            let (c, n) = decode(bytes, i)?;
            t.push_code_point(c);
            i += n;
        }
        Some(t)
    }
}

/// One code point at `i` of generalized UTF-8, and its length; None when the
/// bytes are malformed there.
fn decode(b: &[u8], i: usize) -> Option<(u32, usize)> {
    let b0 = *b.get(i)? as u32;
    let cont = |k: usize| -> Option<u32> {
        let v = *b.get(i + k)? as u32;
        if v & 0xC0 == 0x80 {
            Some(v & 0x3F)
        } else {
            None
        }
    };
    if b0 < 0x80 {
        Some((b0, 1))
    } else if (0xC2..=0xDF).contains(&b0) {
        Some((((b0 & 0x1F) << 6) | cont(1)?, 2))
    } else if (0xE0..=0xEF).contains(&b0) {
        let c = ((b0 & 0x0F) << 12) | (cont(1)? << 6) | cont(2)?;
        if c < 0x800 {
            None
        } else {
            Some((c, 3))
        }
    } else if (0xF0..=0xF4).contains(&b0) {
        let c = ((b0 & 0x07) << 18) | (cont(1)? << 12) | (cont(2)? << 6) | cont(3)?;
        if !(0x10000..=0x10FFFF).contains(&c) {
            None
        } else {
            Some((c, 4))
        }
    } else {
        None
    }
}

fn push_raw(out: &mut Vec<u8>, c: u32) {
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

/// The code points of a `Text`.
pub struct Chars<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Iterator for Chars<'_> {
    type Item = u32;

    fn next(&mut self) -> Option<u32> {
        if self.at >= self.bytes.len() {
            return None;
        }
        match decode(self.bytes, self.at) {
            Some((c, n)) => {
                self.at += n;
                Some(c)
            }
            None => {
                // cannot happen while the invariant holds
                self.at += 1;
                Some(0xFFFD)
            }
        }
    }
}

impl From<&str> for Text {
    fn from(s: &str) -> Text {
        Text(s.as_bytes().to_vec())
    }
}

impl From<String> for Text {
    fn from(s: String) -> Text {
        Text(s.into_bytes())
    }
}

impl fmt::Debug for Text {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("\"")?;
        for c in self.chars() {
            match char::from_u32(c) {
                Some(ch) => write!(f, "{}", ch.escape_debug())?,
                None => write!(f, "\\u{{{:x}}}", c)?,
            }
        }
        f.write_str("\"")
    }
}

impl fmt::Display for Text {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_string_lossy())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bytes_round_trip_and_escape_like_python() {
        // b"caf\xc3\xa9 \xff\xfe.txt".decode("utf-8", "surrogateescape")
        let raw = b"caf\xc3\xa9 \xff\xfe.txt";
        let t = Text::from_bytes(raw);
        let points: Vec<u32> = t.chars().collect();
        assert_eq!(points, vec![0x63, 0x61, 0x66, 0xE9, 0x20, 0xDCFF, 0xDCFE, 0x2E, 0x74, 0x78, 0x74]);
        assert_eq!(t.to_bytes().unwrap(), raw);
        assert!(t.to_str().is_none());
        // a truncated sequence: each byte on its own
        let t = Text::from_bytes(b"\xe2\x82a\xf0\x9f\x98");
        let points: Vec<u32> = t.chars().collect();
        assert_eq!(points, vec![0xDCE2, 0xDC82, 0x61, 0xDCF0, 0xDC9F, 0xDC98]);
        assert_eq!(t.to_bytes().unwrap(), b"\xe2\x82a\xf0\x9f\x98");
        // an encoded surrogate is not UTF-8: three escaped bytes
        let t = Text::from_bytes(b"\xed\xa0\x80");
        assert_eq!(t.chars().collect::<Vec<_>>(), vec![0xDCED, 0xDCA0, 0xDC80]);
    }

    #[test]
    fn wide_round_trip_keeps_lone_surrogates() {
        let wide = [0x61, 0xD800, 0x62, 0xD83D, 0xDE00, 0xDC00];
        let t = Text::from_wide(&wide);
        assert_eq!(t.chars().collect::<Vec<_>>(), vec![0x61, 0xD800, 0x62, 0x1F600, 0xDC00]);
        assert_eq!(t.to_wide(), wide);
        assert!(t.to_bytes().is_none()); // U+D800 stands for no byte
    }

    #[test]
    fn byte_order_is_code_point_order() {
        let mut names = vec![
            Text::from_code_points([0x1F600]),
            Text::from_code_points([0xE000]),
            Text::from_code_points([0xDCFF]),
            Text::from_code_points([0xD7FF]),
            Text::from("z"),
        ];
        names.sort();
        let firsts: Vec<u32> = names.iter().map(|t| t.chars().next().unwrap()).collect();
        assert_eq!(firsts, vec![0x7A, 0xD7FF, 0xDCFF, 0xE000, 0x1F600]);
    }

    #[test]
    fn pairs_are_joined() {
        let mut t = Text::from_code_points([0x61, 0xD83D]);
        t.push(&Text::from_code_points([0xDE00, 0x62]));
        assert_eq!(t.chars().collect::<Vec<_>>(), vec![0x61, 0x1F600, 0x62]);
        assert_eq!(t.to_str(), Some("a\u{1F600}b"));
        assert_eq!(Text::from_generalized(b"\xed\xa0\xbd\xed\xb8\x80").unwrap().to_str(), Some("\u{1F600}"));
        assert!(Text::from_generalized(b"\xff").is_none());
        assert!(Text::from_generalized(b"\xc0\x80").is_none());
    }

    #[test]
    fn lower_is_python_lower() {
        // values from Python 3.14: "...".lower()
        assert_eq!(Text::from("README.TXT").lower(), Text::from("readme.txt"));
        assert_eq!(Text::from("Straße").lower(), Text::from("straße"));
        assert_eq!(Text::from("İstanbul").lower(), Text::from("i\u{307}stanbul"));
        assert_eq!(Text::from("ΟΔΟΣ").lower(), Text::from("οδος"));
        assert_eq!(Text::from("ΟΔΟΣ ΣΑΣ.TXT").lower(), Text::from("οδος σασ.txt"));
        assert_eq!(Text::from("ΑΣ.Σ").lower(), Text::from("ασ.ς"));
        assert_eq!(Text::from("Σ").lower(), Text::from("σ"));
        // a surrogate ends the word on both sides
        let mut t = Text::from("ΑΣ");
        t.push_code_point(0xDCFF);
        t.push_str("ΑΣ");
        let mut want = Text::from("ας");
        want.push_code_point(0xDCFF);
        want.push_str("ας");
        assert_eq!(t.lower(), want);
        let mut t = Text::new();
        t.push_code_point(0xDCFF);
        t.push_str("Σ");
        let mut want = Text::new();
        want.push_code_point(0xDCFF);
        want.push_str("σ");
        assert_eq!(t.lower(), want);
    }

    #[test]
    fn os_round_trip() {
        let t = Text::from("plain name.txt");
        assert_eq!(Text::from_os(&t.to_os().unwrap()), t);
        #[cfg(unix)]
        {
            let t = Text::from_bytes(b"bad\xff\xfename");
            assert_eq!(Text::from_os(&t.to_os().unwrap()), t);
            assert!(Text::from_code_points([0xD800]).to_os().is_err());
        }
        #[cfg(windows)]
        {
            let t = Text::from_wide(&[0x61, 0xD800, 0x62]);
            assert_eq!(Text::from_os(&t.to_os().unwrap()), t);
        }
    }
}

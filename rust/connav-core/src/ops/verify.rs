//! The job of kind `verify`: are the files that a checksum file names what
//! they were? (The job of kind `checksum` with a destination writes such a
//! file.)
//!
//! Each source is a checksum file: lines `<hex>  <name>` or `<hex> *<name>`,
//! as `sha256sum`, `md5sum` and this engine write them, with `\\`, `\n` and
//! `\r` in the name when the line begins with a backslash. 64 digits are a
//! SHA-256, 32 an MD5, 8 a CRC-32; one file may mix them. Empty lines and
//! lines that begin with `#` or `;` say nothing.
//!
//! A checksum file is data that anybody may have written. A name in it is a
//! path below the folder the checksum file is in, and is gone to from open
//! folder to open folder without following a link: a name that is absolute,
//! has a `..`, a drive or a stream in it (`:` on Windows) is not looked up
//! at all, and one that leads through a link is an error. For a link that
//! leads away (`ops.rs`, "Links that lead away") that is `network-link` with
//! the link and its text, and the one link that is gone through is one of
//! that kind with its pair in the option `away`: the user was asked about
//! it. The file is read in blocks, and a line of more than `MAX_LINE` bytes
//! is none. A name that is longer than a path can be (`location::MAX_PATH`)
//! is a `bad-name`: it is not looked up, and not kept.
//!
//! `files_done` counts the files that are as they were. Everything else is
//! a result `(location, status, expected, actual, size)`, of which the first
//! `RESULT_KEEP` are kept, and a log line:
//!
//! ```text
//! status       log                        actual, size
//! mismatch     mismatch (error)           the digest and the length read
//! missing      not-found (error)          None
//! unreadable   the call's code (error)    None
//! bad-name     invalid-name (left out)    None; the location is that of the
//!                                         checksum file, detail: the line
//! (none)       corrupt (left out)         a line that is none: the checksum
//!                                         file, detail: the line's number
//! ```

use super::{Algo, Run};
use crate::error::{Code, Error, Result};
use crate::events::Value;
use crate::jobs::{LogKind, RESULT_KEEP};
use crate::provider::{Dir, Reader};
use crate::text::Text;

/// The code of a file that is not what the checksum file says.
pub const MISMATCH: &str = "mismatch";
/// The most bytes of one line: a name of 32767 UTF-16 units, escaped.
const MAX_LINE: usize = 256 * 1024;
/// Folders below the checksum file's.
const MAX_STEPS: usize = super::MAX_DEPTH as usize;

/// What a line says.
#[derive(Debug, PartialEq)]
enum Line {
    Nothing,
    Bad,
    Sum { algo: Algo, hex: String, name: Vec<u8> },
}

fn read_line(line: &[u8]) -> Line {
    let line = line.strip_suffix(b"\r").unwrap_or(line);
    if line.is_empty() || matches!(line[0], b'#' | b';') {
        return Line::Nothing;
    }
    let (escaped, line) = match line.strip_prefix(b"\\") {
        Some(rest) => (true, rest),
        None => (false, line),
    };
    let digits = line.iter().take_while(|b| b.is_ascii_hexdigit()).count();
    let algo = match digits {
        64 => Algo::Sha256,
        32 => Algo::Md5,
        8 => Algo::Crc32,
        _ => return Line::Bad,
    };
    let (hex, rest) = line.split_at(digits);
    let Some(rest) = rest.strip_prefix(b" ") else { return Line::Bad };
    let name = rest.strip_prefix(b" ").or_else(|| rest.strip_prefix(b"*")).unwrap_or(rest);
    let name = if escaped {
        let mut out = Vec::with_capacity(name.len());
        let mut bytes = name.iter();
        while let Some(&b) = bytes.next() {
            out.push(match b {
                b'\\' => match bytes.next() {
                    Some(b'\\') => b'\\',
                    Some(b'n') => b'\n',
                    Some(b'r') => b'\r',
                    _ => return Line::Bad,
                },
                other => other,
            });
        }
        out
    } else {
        name.to_vec()
    };
    if name.is_empty() {
        return Line::Bad;
    }
    Line::Sum { algo, hex: String::from_utf8_lossy(hex).to_ascii_lowercase(), name }
}

/// The names on the way to the file `name`, when it is a path below the
/// folder it is written in. None: it is not, or cannot be one.
fn way(name: &[u8]) -> Option<Vec<Text>> {
    if Text::from_bytes(name).is_longer(crate::location::MAX_PATH) {
        return None;
    }
    let sep = |b: &u8| *b == b'/' || (cfg!(windows) && *b == b'\\');
    let mut out = Vec::new();
    for part in name.split(sep) {
        if part == b"." {
            continue;
        }
        if part.is_empty() || part == b".." || part.contains(&0) || (cfg!(windows) && part.contains(&b':')) {
            return None;
        }
        // (a name that is no UTF-8 is written by this engine in the form of
        // `Text`, and by other programs as its bytes)
        out.push(Text::from_generalized(part).unwrap_or_else(|| Text::from_bytes(part)));
    }
    (!out.is_empty() && out.len() <= MAX_STEPS).then_some(out)
}

/// The folders between the checksum file's and the last file that was
/// looked at, open: the next one is mostly in the same.
#[derive(Default)]
struct Open {
    names: Vec<Text>,
    dirs: Vec<Box<dyn Dir>>,
}

impl Run<'_> {
    pub(super) fn verify(&mut self) -> Result<()> {
        let job = self.job;
        for (loc, away) in self.sources() {
            job.checkpoint()?;
            let Some((dir, name)) = self.open_source((loc, away), false)? else { continue };
            let path = loc.to_text();
            // the user named the file: through a link, too
            let Some(mut reader) = self.guarded(&path, |run| dir.open_read(&name, true, &run.ctl))? else { continue };
            self.verify_file(&*dir, &path, &mut *reader)?;
        }
        Ok(())
    }

    fn verify_file(&mut self, dir: &dyn Dir, path: &Text, reader: &mut dyn Reader) -> Result<()> {
        let mut open = Open::default();
        let mut buf = vec![0u8; 64 * 1024];
        let mut line: Vec<u8> = Vec::new();
        let (mut offset, mut number, mut too_long) = (0u64, 0u64, false);
        loop {
            let Some(n) = self.guarded(path, |_| reader.read_at(offset, &mut buf))? else { return Ok(()) };
            let mut block = &buf[..n];
            if offset == 0 {
                // the mark some editors put before UTF-8
                block = block.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(block);
            }
            offset += n as u64;
            let mut parts = block.split(|b| *b == b'\n').peekable();
            while let Some(part) = parts.next() {
                too_long |= line.len() + part.len() > MAX_LINE;
                if !too_long {
                    line.extend_from_slice(part);
                }
                // the line goes on in the next block, if there is one
                if parts.peek().is_none() && n > 0 {
                    break;
                }
                number += 1;
                let said = if too_long { Line::Bad } else { read_line(&line) };
                self.verify_line(dir, &mut open, path, number, said)?;
                line.clear();
                too_long = false;
            }
            if n == 0 {
                return Ok(());
            }
        }
    }

    fn verify_line(&mut self, dir: &dyn Dir, open: &mut Open, path: &Text, number: u64, line: Line) -> Result<()> {
        self.job.checkpoint()?;
        let at_line = format!("line {number}");
        let (algo, hex, name) = match line {
            Line::Nothing => return Ok(()),
            Line::Bad => {
                self.job.log(LogKind::LeftOut, Code::Corrupt.as_str(), path, 0, Some(&at_line));
                self.job.update(|c| c.skipped += 1);
                return Ok(());
            }
            Line::Sum { algo, hex, name } => (algo, hex, name),
        };
        let row = |location: &Text, status: &str, actual: Option<&str>, size: Option<u64>| {
            vec![Value::Text(location.clone()), Value::from(status), Value::from(hex.as_str()), Value::from(actual), Value::from(size)]
        };
        let Some(way) = way(&name) else {
            self.job.log(LogKind::LeftOut, Code::InvalidName.as_str(), path, 0, Some(&at_line));
            self.job.update(|c| c.skipped += 1);
            self.job.found(row(path, "bad-name", None, None), RESULT_KEEP);
            return Ok(());
        };
        // for messages: the text of the path, whether it can be gone or not
        let mut shown = dir.path().clone();
        let sep = if self.src_scheme == crate::location::LOCAL && cfg!(windows) { "\\" } else { "/" };
        for step in &way {
            if !shown.as_bytes().ends_with(sep.as_bytes()) {
                shown.push_str(sep);
            }
            shown.push(step);
        }
        let shown = super::location_text(&self.src_scheme, &shown);
        self.job.update(|c| c.current = shown.clone());
        self.job.seam("verify", &shown);
        let read = self.guarded(&shown, |run| {
            let opened = open.file(dir, &way, run);
            match opened {
                Ok(mut reader) => run.digest(&mut *reader, algo).map(Ok),
                // not a matter of trying again
                Err(e) if !matches!(e.code, Code::Cancelled | Code::Busy | Code::Permission | Code::NotReady | Code::Io) => Ok(Err(e)),
                Err(e) => Err(e),
            }
        })?;
        match read {
            Some(Ok((actual, _))) if actual == hex => self.job.update(|c| c.files_done += 1),
            Some(Ok((actual, size))) => {
                self.job.log(LogKind::Error, MISMATCH, &shown, 0, None);
                self.job.update(|c| c.errors += 1);
                self.job.found(row(&shown, MISMATCH, Some(&actual), Some(size)), RESULT_KEEP);
            }
            Some(Err(e)) => {
                self.job.log_error(LogKind::Error, &e, &shown);
                self.job.update(|c| c.errors += 1);
                let status = if e.code == Code::NotFound { "missing" } else { "unreadable" };
                self.job.found(row(&shown, status, None, None), RESULT_KEEP);
            }
            // (the log has its line)
            None => self.job.found(row(&shown, "unreadable", None, None), RESULT_KEEP),
        }
        Ok(())
    }
}

impl Open {
    /// Opens the file at the end of `way` below `dir`.
    fn file(&mut self, dir: &dyn Dir, way: &[Text], run: &Run<'_>) -> Result<Box<dyn Reader>> {
        let Some((name, folders)) = way.split_last() else { return Err(Error::new(Code::InvalidName)) };
        let same = self.names.iter().zip(folders).take_while(|(a, b)| a == b).count();
        self.names.truncate(same);
        self.dirs.truncate(same);
        for step in &folders[same..] {
            let up = self.dirs.last().map_or(dir, |d| &**d);
            let next = passed(up, step, run, |follow| up.open_dir(step, follow, &run.ctl))?;
            self.dirs.push(next);
            self.names.push(step.clone());
        }
        let last = self.dirs.last().map_or(dir, |d| &**d);
        passed(last, name, run, |follow| last.open_read(name, follow, &run.ctl))
    }
}

/// `open` for the entry `name` of `dir`, without following a link. Where it
/// is one that leads away the error says so, or `open` follows it with its
/// pair (module text).
fn passed<T>(dir: &dyn Dir, name: &Text, run: &Run<'_>, open: impl Fn(bool) -> Result<T>) -> Result<T> {
    let refused = match open(false) {
        Err(e) if matches!(e.code, Code::NotADirectory | Code::Unsupported) => e,
        done => return done,
    };
    match dir.stat(name, true, &run.ctl) {
        Err(e) if e.leads_away() => Err(e),
        // (it was passed, so it has its pair)
        Ok(_) if dir.leads_away(name) => open(true),
        _ => Err(refused),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sum(line: &[u8]) -> Option<(Algo, String, Vec<u8>)> {
        match read_line(line) {
            Line::Sum { algo, hex, name } => Some((algo, hex, name)),
            _ => None,
        }
    }

    #[test]
    fn the_forms_of_a_line() {
        let name = |line: &str| sum(line.as_bytes()).map(|(_, _, n)| String::from_utf8(n).unwrap());
        for line in ["0123abCD  a b", "0123abCD *a b", "0123abCD a b", "0123abCD  a b\r"] {
            assert_eq!(sum(line.as_bytes()), Some((Algo::Crc32, "0123abcd".into(), b"a b".to_vec())), "{line}");
        }
        assert_eq!(name(&format!("{}  x", "0".repeat(32))).as_deref(), Some("x"));
        assert_eq!(sum(format!("{}  x", "0".repeat(64)).as_bytes()).map(|s| s.0), Some(Algo::Sha256));
        assert_eq!(name(r"\01234567 *a\\b\nc\rd").as_deref(), Some("a\\b\nc\rd"));
        assert_eq!(name(r"01234567 *a\\b\n").as_deref(), Some(r"a\\b\n"));
        // a third space, or a star after the star, is one of the name
        assert_eq!(name("01234567   x").as_deref(), Some(" x"));
        assert_eq!(name("01234567 **x").as_deref(), Some("*x"));
        for bad in ["0123456  x", "012345678  x", "01234567x", "01234567", "01234567 ", "01234567  ", "xyz  a", r"\01234567  a\", r"\01234567  a\t", " 01234567  x"] {
            assert_eq!(read_line(bad.as_bytes()), Line::Bad, "{bad}");
        }
        for nothing in ["", "\r", "# 01234567  x", "; note"] {
            assert_eq!(read_line(nothing.as_bytes()), Line::Nothing);
        }
    }

    #[test]
    fn a_name_stays_below_its_folder() {
        let way = |name: &str| way(name.as_bytes()).map(|w| w.iter().map(|t| t.to_string_lossy()).collect::<Vec<_>>().join("|"));
        assert_eq!(way("a/b c/d").as_deref(), Some("a|b c|d"));
        assert_eq!(way("./a/./b").as_deref(), Some("a|b"));
        for out in ["/a", "//./b", "a//b", "../a", "a/../b", "..", ".", "", "a/", "a\0b"] {
            assert_eq!(way(out), None, "{out}");
        }
        if cfg!(windows) {
            assert_eq!(way(r"a\b").as_deref(), Some("a|b"));
            for out in [r"C:\a", "C:a", r"\\.\a", r"\a", r"..\a", "a:stream", r"\\.\pipe\a"] {
                assert_eq!(way(out), None, "{out}");
            }
        } else {
            assert_eq!(way(r"a\b").as_deref(), Some(r"a\b"));
        }
        assert!(way(&"a/".repeat(MAX_STEPS - 1).as_str().to_string().add_name()).is_some());
        assert!(way(&"a/".repeat(MAX_STEPS).as_str().to_string().add_name()).is_none());
        let most = crate::location::MAX_PATH;
        assert!(way(&"a".repeat(most)).is_some() && way(&"\u{20ac}".repeat(most)).is_some());
        assert!(way(&"a".repeat(most + 1)).is_none() && way(&"\u{1f600}".repeat(most / 2 + 1)).is_none());
    }

    trait AddName {
        fn add_name(self) -> String;
    }

    impl AddName for String {
        fn add_name(mut self) -> String {
            self.push('f');
            self
        }
    }
}

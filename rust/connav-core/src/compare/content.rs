//! What two files are to each other: by their facts, and by what is in them.
//! Nothing is read as a whole; two blocks are held at a time.

use sha2::{Digest, Sha256};

use super::{Content, Rules, Side, State};
use crate::error::{Code, Error, Result};
use crate::jobs::Job;
use crate::provider::{Origin, Reader, Stat};
use crate::text::Text;

/// What the facts of two files say.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Verdict {
    Is(State),
    /// The facts agree, and the content is asked for.
    Read,
    /// A fact that is asked for is not known.
    Unknown,
}

/// Compares the facts of two files by the criteria (`compare.rs`).
pub(crate) fn facts(rules: &Rules, left: &Side, right: &Side) -> Verdict {
    let mut unknown = false;
    if rules.time {
        match (left.mtime_ns, right.mtime_ns) {
            (Some(l), Some(r)) => {
                let apart = l.saturating_sub(r.saturating_add(i128::from(rules.offset) * 1_000_000_000));
                if apart > rules.tolerance_ns {
                    return Verdict::Is(State::LeftNewer);
                }
                if apart < -rules.tolerance_ns {
                    return Verdict::Is(State::RightNewer);
                }
            }
            _ => unknown = true,
        }
    }
    if rules.size && rules.content != Content::Text {
        match (left.size, right.size) {
            (Some(l), Some(r)) if l != r => return Verdict::Is(State::Different),
            (Some(_), Some(_)) => {}
            _ => unknown = true,
        }
    }
    if unknown {
        Verdict::Unknown
    } else if rules.content != Content::None {
        Verdict::Read
    } else {
        Verdict::Is(State::Equal)
    }
}

/// Is an open file what it was, as far as both looks tell?
pub(crate) fn is_unchanged(before: Option<&Stat>, now: Option<&Stat>) -> bool {
    let side = |st: Option<&Stat>| Side::of(0, st, false);
    side(before).is_still(&side(now))
}

/// The bytes of a file, a block at a time.
struct Blocks<'a> {
    reader: &'a mut dyn Reader,
    path: &'a Text,
    offset: u64,
    buf: Vec<u8>,
}

impl<'a> Blocks<'a> {
    fn new(reader: &'a mut dyn Reader, path: &'a Text, chunk: usize) -> Blocks<'a> {
        Blocks { reader, path, offset: 0, buf: vec![0; chunk] }
    }

    /// The next block: full, but for the last one; empty at the end.
    fn next(&mut self, job: &Job) -> Result<&[u8]> {
        let mut len = 0;
        while len < self.buf.len() {
            job.checkpoint()?;
            job.seam("read", self.path);
            match self.reader.read_at(self.offset, &mut self.buf[len..])? {
                0 => break,
                n => {
                    len += n;
                    self.offset = self.offset.checked_add(n as u64).ok_or_else(|| Error::new(Code::Limit).with_detail("a file longer than 2^64 bytes"))?;
                    job.update(|c| c.bytes_done = c.bytes_done.saturating_add(n as u64));
                }
            }
        }
        Ok(&self.buf[..len])
    }
}

/// The SHA-256 of what `reader` gives, and how many bytes that were.
pub(crate) fn digest(job: &Job, reader: &mut dyn Reader, path: &Text, chunk: usize) -> Result<([u8; 32], u64)> {
    let mut sum = Sha256::new();
    let mut blocks = Blocks::new(reader, path, chunk);
    loop {
        let block = blocks.next(job)?;
        if block.is_empty() {
            return Ok((sum.finalize().into(), blocks.offset));
        }
        sum.update(block);
    }
}

/// A file that is read, with the SHA-256 of what was read of it from its start
/// on, however often a part of it is read.
pub(crate) struct Summed<'a> {
    reader: &'a mut dyn Reader,
    sum: Sha256,
    /// Where what is in the sum ends.
    end: u64,
}

impl<'a> Summed<'a> {
    pub fn new(reader: &'a mut dyn Reader) -> Summed<'a> {
        Summed { reader, sum: Sha256::new(), end: 0 }
    }

    /// Reads what is left of the file; the sum of all of it.
    pub fn finish(mut self, job: &Job, path: &Text, chunk: usize) -> Result<[u8; 32]> {
        let from = self.end;
        let mut blocks = Blocks { offset: from, ..Blocks::new(&mut self, path, chunk) };
        while !blocks.next(job)?.is_empty() {}
        Ok(self.sum.finalize().into())
    }
}

impl Reader for Summed<'_> {
    fn size(&self) -> Option<u64> {
        self.reader.size()
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let n = self.reader.read_at(offset, buf)?;
        if let Some(seen) = self.end.checked_sub(offset).filter(|seen| *seen < n as u64) {
            self.sum.update(&buf[seen as usize..n]);
            self.end = offset + n as u64;
        }
        Ok(n)
    }

    fn stat(&self) -> Option<Stat> {
        self.reader.stat()
    }

    fn mount_id(&self) -> Option<u64> {
        self.reader.mount_id()
    }

    fn origin(&self) -> Origin {
        self.reader.origin()
    }
}

/// Do both files hold the same bytes?
pub(crate) fn same_bytes(job: &Job, readers: [&mut dyn Reader; 2], paths: &[Text; 2], chunk: usize) -> std::result::Result<bool, (usize, Error)> {
    let [left, right] = readers;
    let (mut left, mut right) = (Blocks::new(left, &paths[0], chunk), Blocks::new(right, &paths[1], chunk));
    loop {
        let l = left.next(job).map_err(|e| (0, e))?;
        let r = right.next(job).map_err(|e| (1, e))?;
        if l != r {
            return Ok(false);
        }
        if l.is_empty() {
            return Ok(true);
        }
    }
}

/// Do both files hold the same, in the sense of `Rules::content`? The error
/// says which side failed.
pub(crate) fn same(job: &Job, rules: &Rules, readers: [&mut dyn Reader; 2], paths: &[Text; 2]) -> std::result::Result<bool, (usize, Error)> {
    let [left, right] = readers;
    match rules.content {
        Content::None => Ok(true),
        Content::Bytes => same_bytes(job, [left, right], paths, rules.chunk),
        Content::Hash => {
            let l = digest(job, left, &paths[0], rules.chunk).map_err(|e| (0, e))?;
            let r = digest(job, right, &paths[1], rules.chunk).map_err(|e| (1, e))?;
            Ok(l == r)
        }
        Content::Text => match same_text(job, [&mut *left, &mut *right], paths, rules)? {
            Some(same) => Ok(same),
            // not a text of one byte a character: byte by byte
            None => same_bytes(job, [left, right], paths, rules.chunk),
        },
    }
}

/// `same`, with the sums of both files, each of which is read to its end.
/// Without `compare` nothing but the sums is asked for.
#[allow(clippy::type_complexity)]
pub(crate) fn same_and_sums(job: &Job, rules: &Rules, compare: bool, readers: [&mut dyn Reader; 2], paths: &[Text; 2]) -> std::result::Result<(bool, [[u8; 32]; 2]), (usize, Error)> {
    let [left, right] = readers;
    if !compare || rules.content == Content::Hash {
        let l = digest(job, left, &paths[0], rules.chunk).map_err(|e| (0, e))?;
        let r = digest(job, right, &paths[1], rules.chunk).map_err(|e| (1, e))?;
        return Ok((l == r, [l.0, r.0]));
    }
    let (mut left, mut right) = (Summed::new(left), Summed::new(right));
    let same = same(job, rules, [&mut left, &mut right], paths)?;
    let l = left.finish(job, &paths[0], rules.chunk).map_err(|e| (0, e))?;
    let r = right.finish(job, &paths[1], rules.chunk).map_err(|e| (1, e))?;
    Ok((same, [l, r]))
}

/// Takes from the bytes of a text what does not count.
struct Plain {
    white_space: bool,
    /// Something that counts was seen.
    begun: bool,
    /// What does not count yet, and counts if something follows: a blank for
    /// white space, a line end without it.
    waits: bool,
    /// The last byte was a carriage return.
    cr: bool,
}

impl Plain {
    fn new(white_space: bool) -> Plain {
        Plain { white_space, begun: false, waits: false, cr: false }
    }

    /// Adds what counts of `block` to `out`. False: there is a NUL in it.
    fn feed(&mut self, block: &[u8], out: &mut Vec<u8>) -> bool {
        for &c in block {
            if c == 0 {
                return false;
            }
            if self.white_space {
                if matches!(c, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c) {
                    self.waits = self.begun;
                    continue;
                }
                if std::mem::take(&mut self.waits) {
                    out.push(b' ');
                }
                self.begun = true;
                out.push(c);
                continue;
            }
            let after_cr = std::mem::replace(&mut self.cr, c == b'\r');
            if c == b'\n' && after_cr {
                continue;
            }
            if std::mem::take(&mut self.waits) {
                out.push(b'\n');
            }
            if c == b'\n' || c == b'\r' {
                self.waits = true;
            } else {
                out.push(c);
            }
        }
        true
    }
}

/// None: one of them has a NUL or begins with the mark of UTF-16, so a byte
/// is no character.
fn same_text(job: &Job, readers: [&mut dyn Reader; 2], paths: &[Text; 2], rules: &Rules) -> std::result::Result<Option<bool>, (usize, Error)> {
    let [left, right] = readers;
    let mut blocks = [Blocks::new(left, &paths[0], rules.chunk), Blocks::new(right, &paths[1], rules.chunk)];
    let mut plain = [Plain::new(rules.white_space), Plain::new(rules.white_space)];
    // what counts of each side and was not compared yet, and where that
    // begins; at most a block of each
    let mut left_over = [Vec::new(), Vec::new()];
    let mut ended = [false, false];
    loop {
        for side in [0, 1] {
            while left_over[side].is_empty() && !ended[side] {
                let first = blocks[side].offset == 0;
                let block = blocks[side].next(job).map_err(|e| (side, e))?;
                ended[side] = block.is_empty();
                if (first && (block.starts_with(&[0xff, 0xfe]) || block.starts_with(&[0xfe, 0xff]))) || !plain[side].feed(block, &mut left_over[side]) {
                    return Ok(None);
                }
            }
        }
        let n = left_over[0].len().min(left_over[1].len());
        if n == 0 {
            // (a line end that waits at the end does not count)
            return Ok(Some(left_over[0].is_empty() && left_over[1].is_empty()));
        }
        if left_over[0][..n] != left_over[1][..n] {
            return Ok(Some(false));
        }
        for rest in &mut left_over {
            rest.drain(..n);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plain(white_space: bool, text: &[u8], cut: usize) -> Vec<u8> {
        let mut out = Vec::new();
        let mut p = Plain::new(white_space);
        for block in text.chunks(cut) {
            assert!(p.feed(block, &mut out));
        }
        out
    }

    #[test]
    fn what_counts_of_a_text() {
        // however the blocks fall
        for cut in [1, 2, 3, 100] {
            assert_eq!(plain(true, b"  a \t\r\n b\x0cc \n", cut), b"a b c");
            assert_eq!(plain(true, b"ab", cut), b"ab");
            assert_eq!(plain(true, b" \n ", cut), b"");
            assert_eq!(plain(false, b"a \r\nb\rc\n\n\nd\r\n", cut), b"a \nb\nc\n\n\nd");
            assert_eq!(plain(false, b"\r\n\r\na", cut), b"\n\na");
        }
        assert!(!Plain::new(true).feed(b"a\0", &mut Vec::new()));
    }

    fn side(size: u64, mtime_s: i128) -> Side {
        Side { size: Some(size), mtime_ns: Some(mtime_s * 1_000_000_000), ..Side::default() }
    }

    #[test]
    fn facts_with_tolerance_and_offset() {
        let rules = Rules::default();
        let is = |rules: &Rules, l: &Side, r: &Side| facts(rules, l, r);
        assert_eq!(is(&rules, &side(1, 10), &side(1, 12)), Verdict::Is(State::Equal));
        assert_eq!(is(&rules, &side(2, 10), &side(1, 12)), Verdict::Is(State::Different));
        // a nanosecond more than the tolerance
        let mut late = side(1, 12);
        late.mtime_ns = late.mtime_ns.map(|t| t + 1);
        assert_eq!(is(&rules, &side(1, 10), &late), Verdict::Is(State::RightNewer));
        assert_eq!(is(&rules, &late, &side(1, 10)), Verdict::Is(State::LeftNewer));
        let exact = Rules { tolerance_ns: 0, ..Rules::default() };
        assert_eq!(is(&exact, &side(1, 12), &late), Verdict::Is(State::RightNewer));
        // an hour that the clock of the right side is behind
        let zone = Rules { offset: 3600, ..Rules::default() };
        assert_eq!(is(&zone, &side(1, 3610), &side(1, 10)), Verdict::Is(State::Equal));
        assert_eq!(is(&zone, &side(1, 10), &side(1, 10)), Verdict::Is(State::RightNewer));
        // what is not known decides nothing, unless something else does
        let unknown = Side { size: Some(1), ..Side::default() };
        assert_eq!(is(&rules, &unknown, &side(1, 1)), Verdict::Unknown);
        assert_eq!(is(&rules, &unknown, &side(2, 1)), Verdict::Is(State::Different));
        assert_eq!(is(&Rules { time: false, ..Rules::default() }, &unknown, &side(1, 1)), Verdict::Is(State::Equal));
        // the size of a text says nothing, that of other content does
        let text = Rules { content: Content::Text, ..Rules::default() };
        assert_eq!(is(&text, &side(1, 1), &side(2, 1)), Verdict::Read);
        assert_eq!(is(&Rules { content: Content::Bytes, ..Rules::default() }, &side(1, 1), &side(2, 1)), Verdict::Is(State::Different));
        // no overflow at the ends of what a time can be
        let ends = [Side { mtime_ns: Some(i128::MIN), ..side(1, 0) }, Side { mtime_ns: Some(i128::MAX), ..side(1, 0) }];
        assert_eq!(is(&zone, &ends[0], &ends[1]), Verdict::Is(State::RightNewer));
        assert_eq!(is(&zone, &ends[1], &ends[0]), Verdict::Is(State::LeftNewer));
    }
}

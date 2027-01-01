//! The bytes of an archive: the file itself (`Blob`), a run of deflated
//! bytes in it (`Inflater`), and a packed file as a whole (`Decoded`).
//!
//! Nothing here takes memory because a number in the archive says so: the
//! buffers have fixed sizes, and a place is compared with the length of the
//! file before it is read.
//!
//! Going back in packed bytes means to unpack from the start again. For
//! deflate there are marks: a copy of the decoder's state now and then
//! (`Mark`, some 45 KB each), from which unpacking goes on. bzip2 and xz
//! have none.
//!
//! A decoder that gave an error is never asked again: what it does then is
//! not written down anywhere (the one for xz goes round for ever, the one
//! for bzip2 says that the data is at its end). `Decoded` lets go of it and
//! keeps the error, so that a read that reaches the same place gets the same
//! error. The control is looked at for every 64 KiB that go in or come out,
//! so a cancel and a time limit end any of this soon.
//!
//! Crates, and where what is used of them is described:
//! `miniz_oxide::inflate::stream` (docs.rs/miniz_oxide, `inflate`: consumes
//! input and fills output as far as both go, `MZError::Buf` when it can do
//! neither, `MZStatus::StreamEnd` behind the last block, and bytes behind
//! the stream are not counted as consumed; `InflateState` is `Clone`);
//! `bzip2::read::MultiBzDecoder` (docs.rs/bzip2: all streams of the file one
//! after the other); `lzma_rust2::XzReader::new_mem_limit`
//! (docs.rs/lzma-rust2: the limit is in KiB and is looked at before the
//! dictionary is made; the kinds of its errors are in its `lib.rs`:
//! `OutOfMemory` for the limit, `Unsupported` for a check or a flag it does
//! not know).

use std::io::Read;
use std::sync::{Arc, Mutex};

use miniz_oxide::inflate::stream::{inflate, InflateState};
use miniz_oxide::{DataFormat, MZError, MZFlush, MZStatus};

use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::provider::{Control, Origin, Reader};

/// Packed bytes read at a time.
const INPUT: usize = 64 << 10;
/// Marks kept for one stream, and the first distance between two of them
/// (doubled, and every second mark dropped, when there are too many).
const MARKS: usize = 48;
const MARK_EVERY: u64 = 4 << 20;
/// Memory the xz decoder may take, in KiB: the largest dictionary and what
/// the decoder has beside it (some 100 KiB). The next larger dictionary the
/// format has is half as large again.
const XZ_MEMORY: u32 = (super::MAX_DICTIONARY >> 10) as u32 + 1024;
/// The most a gzip head may be long (its name and comment have no limit of
/// their own).
const GZIP_HEAD: usize = 128 << 10;

pub fn corrupt(why: &str) -> Error {
    Error::new(Code::Corrupt).with_detail(why)
}

/// An open file, shared by everything that reads the archive.
#[derive(Clone)]
pub struct Blob {
    inner: Arc<Mutex<Box<dyn Reader>>>,
    pub len: u64,
    /// Of the outermost file, and what is in memory for this one.
    pub origin: Origin,
}

impl Blob {
    pub fn new(reader: Box<dyn Reader>) -> Result<Blob> {
        let len = reader.size().ok_or_else(|| Error::unsupported("a file whose length is not known"))?;
        let origin = reader.origin();
        Ok(Blob { inner: Arc::new(Mutex::new(reader)), len, origin })
    }

    /// Fills `buf` from `at` on, as far as the file goes.
    pub fn read_at(&self, at: u64, buf: &mut [u8]) -> Result<usize> {
        let room = self.len.saturating_sub(at).min(buf.len() as u64) as usize;
        let mut inner = lock(&self.inner);
        let mut got = 0;
        while got < room {
            match inner.read_at(at + got as u64, &mut buf[got..room])? {
                0 => break,
                n => got += n,
            }
        }
        Ok(got)
    }

    /// Fills all of `buf`; `corrupt` when the file ends before that.
    pub fn exact(&self, at: u64, buf: &mut [u8]) -> Result<()> {
        if self.read_at(at, buf)? < buf.len() {
            return Err(corrupt("the file is cut short"));
        }
        Ok(())
    }
}

/// A file in memory: an archive that is a member of another one. It is kept
/// in pieces, so that it can grow without a copy of itself.
#[derive(Default)]
pub struct Memory {
    pieces: Vec<Vec<u8>>,
    len: usize,
    /// The origin of the archive it is in, with this one counted.
    origin: Origin,
}

/// The length of each piece but the last.
const PIECE: usize = 1 << 20;

impl Memory {
    pub fn new(origin: Origin) -> Memory {
        Memory { origin, ..Memory::default() }
    }

    pub fn len(&self) -> u64 {
        self.len as u64
    }

    pub fn push(&mut self, mut data: &[u8]) {
        self.len += data.len();
        self.origin.held += data.len() as u64;
        while !data.is_empty() {
            if self.pieces.last().is_none_or(|p| p.len() == PIECE) {
                self.pieces.push(Vec::new());
            }
            if let Some(last) = self.pieces.last_mut() {
                let n = data.len().min(PIECE - last.len());
                last.extend_from_slice(&data[..n]);
                data = &data[n..];
            }
        }
    }

    #[cfg(test)]
    pub fn of(data: &[u8]) -> Box<Memory> {
        let mut out = Memory::default();
        out.push(data);
        Box::new(out)
    }
}

impl Reader for Memory {
    fn size(&self) -> Option<u64> {
        Some(self.len())
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let from = usize::try_from(offset).unwrap_or(usize::MAX);
        let rest = self.pieces.get(from / PIECE).and_then(|p| p.get(from % PIECE..)).unwrap_or_default();
        let n = buf.len().min(rest.len());
        buf[..n].copy_from_slice(&rest[..n]);
        Ok(n)
    }

    fn origin(&self) -> Origin {
        self.origin.clone()
    }
}

/// Deflated bytes from `next` to at most `end` of the file.
pub struct Inflater {
    blob: Blob,
    /// Where the bytes behind `buf` start in the file.
    next: u64,
    end: u64,
    buf: Vec<u8>,
    lo: usize,
    state: Box<InflateState>,
    done: bool,
}

/// A place to go on from.
#[derive(Clone)]
pub struct Mark {
    /// Unpacked bytes before it.
    pub pos: u64,
    next: u64,
    state: Box<InflateState>,
    crc: crc32fast::Hasher,
    len: u32,
}

impl Inflater {
    pub fn new(blob: &Blob, from: u64, end: u64) -> Inflater {
        Inflater {
            blob: blob.clone(),
            next: from,
            end: end.min(blob.len),
            buf: Vec::new(),
            lo: 0,
            state: InflateState::new_boxed(DataFormat::Raw),
            done: false,
        }
    }

    fn at_mark(blob: &Blob, end: u64, mark: &Mark) -> Inflater {
        Inflater { state: mark.state.clone(), ..Inflater::new(blob, mark.next, end) }
    }

    /// The place in the file behind the last packed byte that was used.
    pub fn used(&self) -> u64 {
        self.next - (self.buf.len() - self.lo) as u64
    }

    fn mark(&self, pos: u64, crc: &crc32fast::Hasher, len: u32) -> Mark {
        Mark { pos, next: self.used(), state: self.state.clone(), crc: crc.clone(), len }
    }

    /// Unpacks into `out`; 0 behind the last byte (or for an empty `out`).
    pub fn read(&mut self, out: &mut [u8], ctl: &Control) -> Result<usize> {
        if out.is_empty() {
            return Ok(0);
        }
        while !self.done {
            if self.lo == self.buf.len() {
                // empty blocks use input and give nothing, for as long as
                // the file has some
                ctl.check()?;
                let n = self.end.saturating_sub(self.next).min(INPUT as u64) as usize;
                self.buf.resize(n, 0);
                self.lo = 0;
                if let Err(e) = self.blob.exact(self.next, &mut self.buf) {
                    // nothing was read: the next call reads it again
                    self.buf.clear();
                    return Err(e);
                }
                self.next += n as u64;
            }
            let empty = self.lo == self.buf.len();
            // each round uses input, gives output, or ends in one of the
            // branches below
            let r = inflate(&mut self.state, &self.buf[self.lo..], out, MZFlush::None);
            self.lo += r.bytes_consumed;
            match r.status {
                Ok(MZStatus::StreamEnd) => self.done = true,
                Ok(_) | Err(MZError::Buf) if r.bytes_written == 0 && (empty || r.bytes_consumed == 0) => {
                    return Err(corrupt(if empty { "the packed data is cut short" } else { "the packed data is damaged" }));
                }
                Ok(_) | Err(MZError::Buf) => {}
                Err(_) => return Err(corrupt("the packed data is damaged")),
            }
            if r.bytes_written > 0 {
                return Ok(r.bytes_written);
            }
        }
        Ok(0)
    }
}

/// Marks of one stream, in the order of their places.
#[derive(Clone, Default)]
pub struct Marks {
    list: Vec<Mark>,
    every: u64,
}

impl Marks {
    /// Bytes of memory it takes.
    pub fn weight(&self) -> u64 {
        (self.list.len() * (std::mem::size_of::<Mark>() + std::mem::size_of::<InflateState>())) as u64
    }

    fn due(&self, pos: u64) -> bool {
        pos >= self.list.last().map_or(0, |m| m.pos) + self.every.max(MARK_EVERY)
    }

    fn add(&mut self, mark: Mark) {
        self.list.push(mark);
        if self.list.len() > MARKS {
            self.every = self.every.max(MARK_EVERY) * 2;
            let mut keep = false;
            self.list.retain(|_| {
                keep = !keep;
                !keep
            });
        }
    }

    /// The last mark at or before `pos`.
    fn before(&self, pos: u64) -> Option<&Mark> {
        self.list[..self.list.partition_point(|m| m.pos <= pos)].last()
    }
}

/// The deflated bytes of one member, from any place.
pub struct Deflated {
    blob: Blob,
    from: u64,
    end: u64,
    inner: Inflater,
    pos: u64,
    /// For a viewer, which goes back.
    marks: Option<Marks>,
}

impl Deflated {
    pub fn new(blob: &Blob, from: u64, end: u64, marks: bool) -> Deflated {
        Deflated { blob: blob.clone(), from, end, inner: Inflater::new(blob, from, end), pos: 0, marks: marks.then(Marks::default) }
    }

    pub fn pos(&self) -> u64 {
        self.pos
    }

    pub fn read(&mut self, out: &mut [u8], ctl: &Control) -> Result<usize> {
        let n = self.inner.read(out, ctl)?;
        self.pos += n as u64;
        if let Some(marks) = self.marks.as_mut().filter(|m| m.due(self.pos)) {
            marks.add(self.inner.mark(self.pos, &crc32fast::Hasher::new(), 0));
        }
        Ok(n)
    }

    /// Goes to `to`; short of it when the data ends before that.
    pub fn seek(&mut self, to: u64, ctl: &Control) -> Result<()> {
        let mark = self.marks.as_ref().and_then(|m| m.before(to));
        if to < self.pos || mark.is_some_and(|m| m.pos > self.pos) {
            (self.inner, self.pos) = match mark {
                Some(m) => (Inflater::at_mark(&self.blob, self.end, m), m.pos),
                None => (Inflater::new(&self.blob, self.from, self.end), 0),
            };
        }
        let mut scrap = vec![0; INPUT];
        while self.pos < to {
            ctl.check()?;
            let n = (to - self.pos).min(INPUT as u64) as usize;
            if self.read(&mut scrap[..n], ctl)? == 0 {
                break;
            }
        }
        Ok(())
    }
}

/// How a whole file is packed.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Packing {
    Gzip,
    Bzip2,
    Xz,
}

/// What a `Feed` shares with the `Decoded` it is for.
#[derive(Default)]
struct Line {
    /// Of the read that is going on.
    ctl: Control,
    /// An error of the engine does not fit through `std::io::Error`; it
    /// waits here.
    failed: Option<Error>,
}

/// The blob as the decoders of other crates want it.
struct Feed {
    blob: Blob,
    pos: u64,
    line: Arc<Mutex<Line>>,
}

impl Read for Feed {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        let ctl = lock(&self.line).ctl.clone();
        // a decoder may take in much before it gives anything back
        match ctl.check().and_then(|()| self.blob.read_at(self.pos, buf)) {
            Ok(n) => {
                self.pos += n as u64;
                Ok(n)
            }
            Err(e) => {
                lock(&self.line).failed = Some(e);
                Err(std::io::Error::other("the archive cannot be read"))
            }
        }
    }
}

struct Gzip {
    inner: Inflater,
    crc: crc32fast::Hasher,
    /// Unpacked bytes of this part of the file, modulo 2^32.
    len: u32,
    ended: bool,
}

enum Decoder {
    Gzip(Box<Gzip>),
    Other(Box<dyn Read + Send>, Arc<Mutex<Line>>),
}

/// The unpacked bytes of a whole packed file.
pub struct Decoded {
    blob: Blob,
    packing: Packing,
    /// None: the last one gave an error (module text).
    decoder: Option<Decoder>,
    pos: u64,
    /// A read that goes up to this place, or further, meets damage in the
    /// packed bytes: the error it gets.
    broken: Option<(u64, Error)>,
    pub marks: Arc<Marks>,
    /// Set while the archive is read for the first time.
    pub marking: bool,
}

/// The place behind the gzip head at `at` (RFC 1952, 2.3).
pub(super) fn gzip_head(blob: &Blob, at: u64) -> Result<u64> {
    let bad = || corrupt("not a gzip head");
    let mut head = vec![0; GZIP_HEAD.min(blob.len.saturating_sub(at) as usize)];
    blob.exact(at, &mut head)?;
    if head.len() < 10 || head[..3] != [0x1f, 0x8b, 8] || head[3] & 0xe0 != 0 {
        return Err(bad());
    }
    let mut i = 10;
    if head[3] & 4 != 0 {
        let len = head.get(i..i + 2).ok_or_else(bad)?;
        i += 2 + usize::from(u16::from_le_bytes([len[0], len[1]]));
    }
    // the name and the comment, each with a zero at its end
    for flag in [8, 16] {
        if head[3] & flag != 0 {
            i += 1 + head.get(i..).and_then(|rest| rest.iter().position(|&b| b == 0)).ok_or_else(bad)?;
        }
    }
    if head[3] & 2 != 0 {
        i += 2;
    }
    if i > head.len() {
        return Err(bad());
    }
    Ok(at + i as u64)
}

impl Decoder {
    fn new(blob: &Blob, packing: Packing) -> Result<Decoder> {
        let line = Arc::new(Mutex::new(Line::default()));
        let feed = Feed { blob: blob.clone(), pos: 0, line: line.clone() };
        Ok(match packing {
            Packing::Gzip => Decoder::Gzip(Box::new(Gzip {
                inner: Inflater::new(blob, gzip_head(blob, 0)?, blob.len),
                crc: crc32fast::Hasher::new(),
                len: 0,
                ended: false,
            })),
            Packing::Bzip2 => Decoder::Other(Box::new(bzip2::read::MultiBzDecoder::new(feed)), line),
            Packing::Xz => Decoder::Other(
                Box::new(lzma_rust2::XzReader::new_mem_limit(std::io::BufReader::with_capacity(INPUT, feed), true, XZ_MEMORY)),
                line,
            ),
        })
    }
}

/// What an error of the crates that unpack says.
fn decoder_error(e: &std::io::Error) -> Error {
    use std::io::ErrorKind;
    match e.kind() {
        ErrorKind::OutOfMemory => Error::new(Code::Limit).with_detail("the archive needs too much memory to unpack"),
        ErrorKind::Unsupported => Error::new(Code::Other(super::PACKING_METHOD)).with_detail(e.to_string()),
        // the one missing feature that comes as damage (lzma-rust2, `xz.rs`,
        // `BlockHeader::parse`)
        ErrorKind::InvalidInput if e.to_string() == "unsupported filter type found" => {
            Error::new(Code::Other(super::PACKING_METHOD)).with_detail(e.to_string())
        }
        _ => corrupt("the packed data is damaged").with_detail(e.to_string()),
    }
}

impl Decoded {
    pub fn new(blob: &Blob, packing: Packing) -> Result<Decoded> {
        let decoder = Some(Decoder::new(blob, packing)?);
        Ok(Decoded { blob: blob.clone(), packing, decoder, pos: 0, broken: None, marks: Arc::default(), marking: false })
    }

    /// Up to `out.len()` bytes; 0 at the end of the last part.
    fn read(&mut self, out: &mut [u8], ctl: &Control) -> Result<usize> {
        if out.is_empty() {
            return Ok(0);
        }
        ctl.check()?;
        match self.unpack(out, ctl) {
            Ok(n) => {
                self.pos += n as u64;
                if self.marking && self.marks.due(self.pos) {
                    if let Some(Decoder::Gzip(gz)) = &self.decoder {
                        let mark = gz.inner.mark(self.pos, &gz.crc, gz.len);
                        Arc::make_mut(&mut self.marks).add(mark);
                    }
                }
                Ok(n)
            }
            Err(e) => {
                self.decoder = None;
                // The damage is somewhere before the end of what was asked
                // for, and stays there. Any other error (a cancel, a file
                // that cannot be read just now) says nothing about the
                // next read.
                if matches!(e.code, Code::Corrupt | Code::Limit | Code::Other(super::PACKING_METHOD)) {
                    self.broken = Some((self.pos + out.len() as u64, e.clone()));
                }
                Err(e)
            }
        }
    }

    fn unpack(&mut self, out: &mut [u8], ctl: &Control) -> Result<usize> {
        match self.decoder.as_mut() {
            None => Err(corrupt("the packed data is damaged")),
            Some(Decoder::Other(inner, line)) => {
                lock(line).ctl = ctl.clone();
                let r = inner.read(out);
                r.map_err(|e| lock(line).failed.take().unwrap_or_else(|| decoder_error(&e)))
            }
            Some(Decoder::Gzip(gz)) => loop {
                if gz.ended {
                    return Ok(0);
                }
                let n = gz.inner.read(out, ctl)?;
                if n > 0 {
                    gz.crc.update(&out[..n]);
                    gz.len = gz.len.wrapping_add(n as u32);
                    return Ok(n);
                }
                // the sums behind the data, then the next part or the end
                let at = gz.inner.used();
                let mut sums = [0; 8];
                self.blob.exact(at, &mut sums)?;
                let word = |i: usize| u32::from_le_bytes([sums[i], sums[i + 1], sums[i + 2], sums[i + 3]]);
                if word(0) != gz.crc.clone().finalize() || word(4) != gz.len {
                    return Err(corrupt("the check sum of the packed data is wrong"));
                }
                let mut magic = [0; 2];
                if self.blob.read_at(at + 8, &mut magic)? == 2 && magic == [0x1f, 0x8b] {
                    gz.inner = Inflater::new(&self.blob, gzip_head(&self.blob, at + 8)?, self.blob.len);
                    gz.crc = crc32fast::Hasher::new();
                    gz.len = 0;
                } else {
                    gz.ended = true;
                }
            },
        }
    }

    /// Fills `buf` from `at` on, as far as the data goes. Reading on where
    /// the last read ended costs nothing extra.
    pub fn read_at(&mut self, at: u64, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        if let Some((_, e)) = self.broken.as_ref().filter(|(to, _)| at.saturating_add(buf.len() as u64) >= *to) {
            return Err(e.clone());
        }
        let mark = self.marks.before(at);
        if self.decoder.is_none() || at < self.pos || mark.is_some_and(|m| m.pos > self.pos) {
            let (decoder, pos) = match mark {
                Some(m) => {
                    let inner = Inflater::at_mark(&self.blob, self.blob.len, m);
                    (Decoder::Gzip(Box::new(Gzip { inner, crc: m.crc.clone(), len: m.len, ended: false })), m.pos)
                }
                None => (Decoder::new(&self.blob, self.packing)?, 0),
            };
            (self.decoder, self.pos) = (Some(decoder), pos);
        }
        let mut scrap = Vec::new();
        while self.pos < at {
            scrap.resize(INPUT, 0);
            let n = (at - self.pos).min(INPUT as u64) as usize;
            if self.read(&mut scrap[..n], ctl)? == 0 {
                return Ok(0);
            }
        }
        let mut got = 0;
        while got < buf.len() {
            let to = buf.len().min(got + INPUT);
            match self.read(&mut buf[got..to], ctl)? {
                0 => break,
                n => got += n,
            }
        }
        Ok(got)
    }
}

/// The bytes a tar is in.
pub enum Stream {
    Plain(Blob),
    Packed(Box<Decoded>),
}

impl Stream {
    pub fn read_at(&mut self, at: u64, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        match self {
            Stream::Plain(blob) => blob.read_at(at, buf),
            Stream::Packed(decoded) => decoded.read_at(at, buf, ctl),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn noise(n: usize) -> Vec<u8> {
        let mut x = 7u32;
        (0..n).map(|i| { x = x.wrapping_mul(1_103_515_245).wrapping_add(12345); if i % 5 == 0 { (x >> 16) as u8 } else { b'a' } }).collect()
    }

    fn gz(data: &[u8]) -> Vec<u8> {
        let mut out = vec![0x1f, 0x8b, 8, 8, 0, 0, 0, 0, 0, 3, b'n', 0];
        out.extend(miniz_oxide::deflate::compress_to_vec(data, 6));
        out.extend(crc32fast::hash(data).to_le_bytes());
        out.extend((data.len() as u32).to_le_bytes());
        out
    }

    #[test]
    fn gzip_parts_marks_and_going_back() {
        let data = noise(30 << 20);
        let mut file = gz(&data[..20 << 20]);
        file.extend(gz(b""));
        file.extend(gz(&data[20 << 20..]));
        let blob = Blob::new(Memory::of(&file)).unwrap();
        let ctl = Control::new();
        let mut d = Decoded::new(&blob, Packing::Gzip).unwrap();
        d.marking = true;
        let mut all = vec![0; data.len() + 9];
        assert_eq!(d.read_at(0, &mut all, &ctl).unwrap(), data.len());
        assert!(all[..data.len()] == data[..]);
        assert_eq!(d.marks.list.len(), 7);
        let marks = d.marks.clone();
        let mut again = Decoded::new(&blob, Packing::Gzip).unwrap();
        again.marks = marks;
        for at in [25 << 20, 3, 21 << 20, (20 << 20) - 5, 12 << 20] {
            let mut buf = [0; 100];
            assert_eq!(again.read_at(at, &mut buf, &ctl).unwrap(), 100);
            assert_eq!(buf[..], data[at as usize..at as usize + 100]);
        }
        let mut buf = [0; 4];
        assert_eq!(again.read_at(data.len() as u64 + 5, &mut buf, &ctl).unwrap(), 0);
    }

    #[test]
    fn a_member_from_any_place() {
        let data = noise(12 << 20);
        let packed = miniz_oxide::deflate::compress_to_vec(&data, 6);
        let blob = Blob::new(Memory::of(&packed)).unwrap();
        for marks in [false, true] {
            let mut d = Deflated::new(&blob, 0, blob.len, marks);
            for at in [11 << 20, 5, 9 << 20, 0, 4 << 20] {
                d.seek(at, &Control::new()).unwrap();
                assert_eq!(d.pos(), at);
                let mut buf = [0; 50];
                assert!(d.read(&mut buf[..1], &Control::new()).unwrap() == 1 && buf[0] == data[at as usize]);
            }
            assert_eq!(d.marks.map(|m| m.list.len()), marks.then_some(2));
        }
    }

    #[test]
    fn many_marks_get_further_apart() {
        let blob = Blob::new(Memory::of(b"")).unwrap();
        let from = Inflater::new(&blob, 0, 0);
        let mut m = Marks::default();
        for i in 1..=3000u64 {
            let pos = i * (1 << 20);
            if m.due(pos) {
                m.add(from.mark(pos, &crc32fast::Hasher::new(), 0));
            }
        }
        assert!(m.list.len() <= MARKS && m.list.len() > MARKS / 3, "{}", m.list.len());
        assert!(m.list.windows(2).all(|w| w[0].pos < w[1].pos));
        assert!(m.before(1).is_none());
    }

    #[test]
    fn damaged_packed_files() {
        let good = gz(&noise(300_000));
        let ctl = Control::new();
        let read = |file: Vec<u8>, packing| {
            let blob = Blob::new(Memory::of(&file)).unwrap();
            let mut d = Decoded::new(&blob, packing)?;
            d.read_at(0, &mut vec![0; 400_000], &ctl)
        };
        assert_eq!(read(good.clone(), Packing::Gzip).unwrap(), 300_000);
        for n in [0, 5, 11, 100, good.len() - 9, good.len() - 1] {
            assert_eq!(read(good[..n].to_vec(), Packing::Gzip).unwrap_err().code, Code::Corrupt, "{n}");
        }
        for at in [good.len() - 1, good.len() - 5, good.len() / 2] {
            let mut bad = good.clone();
            bad[at] ^= 0x55;
            assert_eq!(read(bad, Packing::Gzip).unwrap_err().code, Code::Corrupt, "{at}");
        }
        assert_eq!(read(b"BZh9nonsense".to_vec(), Packing::Bzip2).unwrap_err().code, Code::Corrupt);
        assert_eq!(read(b"\xfd7zXZ\0nonsense".to_vec(), Packing::Xz).unwrap_err().code, Code::Corrupt);
    }
}

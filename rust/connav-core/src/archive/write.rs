//! Writing the two formats: the file being made (`Out`), deflated data
//! (`Packer`), the heads of a zip and the blocks of a tar.
//!
//! What a zip gets is described in APPNOTE.TXT 6.3.10: a local head (4.3.7)
//! before each member, the directory (4.3.12) and its end (4.3.14 to
//! 4.3.16). The zip64 forms are used where a number does not fit, and in a
//! local head also where it might not. A tar is ustar, with a pax head in
//! front of a member whose name, link, size or time ustar cannot hold.
//!
//! `miniz_oxide::deflate::stream::deflate` (docs.rs/miniz_oxide): uses input
//! and fills output as far as both go; with `MZFlush::Finish` it is done at
//! `MZStatus::StreamEnd`; without it, `MZError::Buf` says that there was
//! nothing to do.

use miniz_oxide::deflate::core::CompressorOxide;
use miniz_oxide::deflate::stream::deflate;
use miniz_oxide::{DataFormat, MZError, MZFlush, MZStatus};

use super::zip::{Record, CENTRAL, DESCRIPTOR, END, END64, LOCAL, LOCATOR64, SIZES_BEHIND};
use crate::error::{Code, Error, Result};
use crate::provider::{Attrs, Writer};
use crate::text::Text;

/// Bytes kept back before they are written.
const HELD: usize = 256 << 10;
/// The value that says "see the zip64 field".
pub const MAX32: u64 = 0xffff_ffff;

/// The file that is being made. Small writes are gathered.
pub struct Out {
    writer: Box<dyn Writer>,
    /// Bytes given to `writer`.
    given: u64,
    held: Vec<u8>,
    id: Option<(u64, u64)>,
}

impl Out {
    pub fn new(writer: Box<dyn Writer>) -> Out {
        let id = writer.identity();
        Out { writer, given: 0, held: Vec::with_capacity(HELD), id }
    }

    pub fn len(&self) -> u64 {
        self.given + self.held.len() as u64
    }

    fn flush(&mut self) -> Result<()> {
        if !self.held.is_empty() {
            self.writer.write(&self.held)?;
            self.given += self.held.len() as u64;
            self.held.clear();
        }
        Ok(())
    }

    pub fn write(&mut self, data: &[u8]) -> Result<()> {
        if self.held.len() + data.len() > HELD {
            self.flush()?;
        }
        if data.len() >= HELD {
            self.writer.write(data)?;
            self.given += data.len() as u64;
        } else {
            self.held.extend_from_slice(data);
        }
        Ok(())
    }

    /// Writes over what is there already.
    pub fn rewrite(&mut self, at: u64, data: &[u8]) -> Result<()> {
        if at < self.given {
            self.flush()?;
            return self.writer.rewrite(at, data);
        }
        let from = (at - self.given) as usize;
        match self.held.get_mut(from..from + data.len()) {
            Some(place) => {
                place.copy_from_slice(data);
                Ok(())
            }
            None => Err(Error::new(Code::InvalidArgument).with_detail("behind the last byte")),
        }
    }

    /// Takes everything behind the first `len` bytes away.
    pub fn cut(&mut self, len: u64) -> Result<()> {
        if len >= self.given {
            self.held.truncate((len - self.given) as usize);
            return Ok(());
        }
        self.held.clear();
        self.writer.cut(len)?;
        self.given = len;
        Ok(())
    }

    pub fn identity(&self) -> Option<(u64, u64)> {
        self.id
    }

    /// `Writer::name_now`.
    pub fn name_now(&self) -> Option<Text> {
        self.writer.name_now()
    }

    /// `Writer::mark`.
    pub fn mark(&mut self) -> Result<()> {
        self.writer.mark()
    }

    /// Gives the file its name.
    pub fn commit(mut self, attrs: &Attrs, sync: bool) -> Result<()> {
        self.flush()?;
        if sync {
            self.writer.sync()?;
        }
        self.writer.commit(attrs)
    }
}

/// Deflates.
#[derive(Clone)]
pub struct Packer {
    state: Box<CompressorOxide>,
    level: u8,
}

impl Packer {
    pub fn new(level: u8) -> Packer {
        let mut state = Box::<CompressorOxide>::default();
        state.set_format_and_level(DataFormat::Raw, level);
        Packer { state, level }
    }

    /// Ready for other data.
    pub fn start(&mut self) {
        self.state.reset();
        self.state.set_format_and_level(DataFormat::Raw, self.level);
    }

    /// Packs `data` and gives what comes out to `sink`; `end`: that was all.
    pub fn feed(&mut self, mut data: &[u8], end: bool, sink: &mut dyn FnMut(&[u8]) -> Result<()>) -> Result<()> {
        let mut out = [0u8; 32 << 10];
        let flush = if end { MZFlush::Finish } else { MZFlush::None };
        // each round uses input or fills the output, or ends the loop
        while end || !data.is_empty() {
            let r = deflate(&mut self.state, data, &mut out, flush);
            data = &data[r.bytes_consumed..];
            sink(&out[..r.bytes_written])?;
            match r.status {
                Ok(MZStatus::StreamEnd) => break,
                Ok(_) => {}
                Err(MZError::Buf) if !end && data.is_empty() => break,
                Err(_) => return Err(Error::new(Code::Internal).with_detail("the packer failed")),
            }
        }
        Ok(())
    }
}

fn put16(out: &mut Vec<u8>, n: u16) {
    out.extend_from_slice(&n.to_le_bytes());
}

fn put32(out: &mut Vec<u8>, n: u32) {
    out.extend_from_slice(&n.to_le_bytes());
}

fn put64(out: &mut Vec<u8>, n: u64) {
    out.extend_from_slice(&n.to_le_bytes());
}

fn low(n: u64) -> u32 {
    n.min(MAX32) as u32
}

/// The extra fields of `extra` without those of the numbers in `without`,
/// and without bytes that are no field.
pub fn without(extra: &[u8], without: &[u16]) -> Vec<u8> {
    let mut out = Vec::new();
    for (id, data) in super::zip::extras(extra) {
        if !without.contains(&id) {
            put16(&mut out, id);
            put16(&mut out, data.len() as u16);
            out.extend_from_slice(data);
        }
    }
    out
}

fn too_long() -> Error {
    Error::new(Code::Limit).with_detail("a name or a field of more than 65535 bytes")
}

/// The local head of `r`, with its sizes and check sum. `wide`: with the
/// zip64 field, whatever the sizes are; the head then has the same length
/// for every size. `extra`: the other fields of this head.
pub fn local(r: &Record, extra: &[u8], wide: bool) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(50 + r.name.len() + extra.len());
    let extra_len = extra.len() + if wide { 20 } else { 0 };
    put32(&mut out, LOCAL);
    put16(&mut out, if wide { 45 } else { 20 });
    put16(&mut out, r.flags);
    put16(&mut out, r.method);
    put16(&mut out, r.time);
    put16(&mut out, r.date);
    put32(&mut out, r.crc);
    put32(&mut out, if wide { MAX32 as u32 } else { low(r.packed) });
    put32(&mut out, if wide { MAX32 as u32 } else { low(r.size) });
    put16(&mut out, u16::try_from(r.name.len()).map_err(|_| too_long())?);
    put16(&mut out, u16::try_from(extra_len).map_err(|_| too_long())?);
    out.extend_from_slice(&r.name);
    if wide {
        put16(&mut out, 1);
        put16(&mut out, 16);
        put64(&mut out, r.size);
        put64(&mut out, r.packed);
    }
    out.extend_from_slice(extra);
    Ok(out)
}

/// The sizes behind the data of a member that has `SIZES_BEHIND` (4.3.9).
pub fn descriptor(r: &Record, wide: bool) -> Vec<u8> {
    let mut out = Vec::new();
    if r.flags & SIZES_BEHIND != 0 {
        put32(&mut out, DESCRIPTOR);
        put32(&mut out, r.crc);
        for n in [r.packed, r.size] {
            if wide {
                put64(&mut out, n);
            } else {
                put32(&mut out, low(n));
            }
        }
    }
    out
}

/// The entry of `r` in the directory. `r.extra` has no zip64 field.
pub fn central(r: &Record) -> Result<Vec<u8>> {
    let mut long = Vec::new();
    for n in [r.size, r.packed, r.offset] {
        if n >= MAX32 {
            put64(&mut long, n);
        }
    }
    let extra_len = r.extra.len() + if long.is_empty() { 0 } else { 4 + long.len() };
    let mut out = Vec::with_capacity(46 + r.name.len() + extra_len + r.comment.len());
    put32(&mut out, CENTRAL);
    put16(&mut out, r.made_by);
    put16(&mut out, if long.is_empty() { 20 } else { 45 });
    put16(&mut out, r.flags);
    put16(&mut out, r.method);
    put16(&mut out, r.time);
    put16(&mut out, r.date);
    put32(&mut out, r.crc);
    put32(&mut out, low(r.packed));
    put32(&mut out, low(r.size));
    put16(&mut out, u16::try_from(r.name.len()).map_err(|_| too_long())?);
    put16(&mut out, u16::try_from(extra_len).map_err(|_| too_long())?);
    put16(&mut out, u16::try_from(r.comment.len()).map_err(|_| too_long())?);
    put16(&mut out, 0);
    put16(&mut out, r.internal);
    put32(&mut out, r.external);
    put32(&mut out, low(r.offset));
    out.extend_from_slice(&r.name);
    if !long.is_empty() {
        put16(&mut out, 1);
        put16(&mut out, long.len() as u16);
        out.extend_from_slice(&long);
    }
    out.extend_from_slice(&r.extra);
    out.extend_from_slice(&r.comment);
    Ok(out)
}

/// The end of a zip whose directory of `count` entries starts at `from` and
/// has `size` bytes.
pub fn end(count: u64, from: u64, size: u64, comment: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    if count >= 0xffff || from >= MAX32 || size >= MAX32 {
        put32(&mut out, END64);
        put64(&mut out, 44);
        put16(&mut out, 45);
        put16(&mut out, 45);
        put32(&mut out, 0);
        put32(&mut out, 0);
        put64(&mut out, count);
        put64(&mut out, count);
        put64(&mut out, size);
        put64(&mut out, from);
        put32(&mut out, LOCATOR64);
        put32(&mut out, 0);
        put64(&mut out, from + size);
        put32(&mut out, 1);
    }
    put32(&mut out, END);
    put16(&mut out, 0);
    put16(&mut out, 0);
    put16(&mut out, count.min(0xffff) as u16);
    put16(&mut out, count.min(0xffff) as u16);
    put32(&mut out, low(size));
    put32(&mut out, low(from));
    put16(&mut out, comment.len() as u16);
    out.extend_from_slice(comment);
    out
}

/// What the head of a tar member says.
pub struct TarHead<'a> {
    pub name: &'a [u8],
    /// `0` a file, `2` a link, `5` a folder.
    pub kind: u8,
    pub link: &'a [u8],
    pub size: u64,
    pub mode: u32,
    pub mtime: i64,
    pub uid: u32,
    pub gid: u32,
}

/// The largest number eleven octal digits hold, and seven.
const OCTAL11: u64 = 0o777_7777_7777;
const OCTAL7: u64 = 0o777_7777;

fn octal(field: &mut [u8], n: u64) {
    let digits = field.len() - 1;
    let text = format!("{n:0digits$o}");
    field[..digits].copy_from_slice(text.as_bytes());
}

fn block(h: &TarHead, name: &[u8], prefix: &[u8]) -> [u8; 512] {
    let mut b = [0u8; 512];
    let short = |field: &mut [u8], text: &[u8]| {
        let n = text.len().min(field.len());
        field[..n].copy_from_slice(&text[..n]);
    };
    short(&mut b[..100], name);
    octal(&mut b[100..108], u64::from(h.mode & 0o7777));
    octal(&mut b[108..116], u64::from(h.uid).min(OCTAL7));
    octal(&mut b[116..124], u64::from(h.gid).min(OCTAL7));
    octal(&mut b[124..136], h.size.min(OCTAL11));
    octal(&mut b[136..148], u64::try_from(h.mtime).unwrap_or(0).min(OCTAL11));
    b[156] = h.kind;
    short(&mut b[157..257], h.link);
    b[257..265].copy_from_slice(b"ustar\x0000");
    octal(&mut b[329..337], 0);
    octal(&mut b[337..345], 0);
    short(&mut b[345..500], prefix);
    b[148..156].fill(b' ');
    let sum: u64 = b.iter().map(|&n| u64::from(n)).sum();
    octal(&mut b[148..155], sum);
    b
}

/// One pax record: its length counts its own digits.
fn pax(out: &mut Vec<u8>, key: &str, value: &[u8]) {
    let rest = key.len() + value.len() + 3;
    let mut len = rest + 1;
    while rest + len.to_string().len() != len {
        len = rest + len.to_string().len();
    }
    out.extend_from_slice(format!("{len} {key}=").as_bytes());
    out.extend_from_slice(value);
    out.push(b'\n');
}

/// Zeros up to the next block.
pub fn padding(len: u64) -> &'static [u8] {
    const ZEROS: [u8; 512] = [0; 512];
    &ZEROS[..(len.wrapping_neg() % 512) as usize]
}

/// The head of a member, with a pax head before it when it needs one.
pub fn tar_head(h: &TarHead) -> Vec<u8> {
    let mut more = Vec::new();
    // a name that is no UTF-8 is not translated by anybody who reads this
    // (POSIX.1-2017, pax, "hdrcharset")
    let odd = |text: &[u8]| std::str::from_utf8(text).is_err();
    let mut name = (h.name, &b""[..]);
    let mut long_name = !h.name.is_ascii();
    if h.name.len() > 100 {
        // the name can be cut at a "/" in two parts of 155 and 100 bytes
        let cut = (0..h.name.len().min(156)).rev().find(|&i| h.name[i] == b'/' && i > 0 && h.name.len() - i - 1 <= 100 && i + 1 < h.name.len());
        match cut.filter(|_| !long_name) {
            Some(i) => name = (&h.name[i + 1..], &h.name[..i]),
            None => long_name = true,
        }
    }
    let long_link = h.link.len() > 100 || !h.link.is_ascii();
    if (long_name && odd(h.name)) || (long_link && odd(h.link)) {
        pax(&mut more, "hdrcharset", b"BINARY");
    }
    if long_name {
        pax(&mut more, "path", h.name);
    }
    if long_link {
        pax(&mut more, "linkpath", h.link);
    }
    if h.size > OCTAL11 {
        pax(&mut more, "size", h.size.to_string().as_bytes());
    }
    if h.mtime < 0 || h.mtime as u64 > OCTAL11 {
        pax(&mut more, "mtime", h.mtime.to_string().as_bytes());
    }
    for (key, id) in [("uid", h.uid), ("gid", h.gid)] {
        if u64::from(id) > OCTAL7 {
            pax(&mut more, key, id.to_string().as_bytes());
        }
    }
    let mut out = Vec::with_capacity(512);
    if !more.is_empty() {
        let head = TarHead { name: b"pax", kind: b'x', link: b"", size: more.len() as u64, mode: 0o644, mtime: 0, uid: 0, gid: 0 };
        out.extend_from_slice(&block(&head, head.name, b""));
        out.extend_from_slice(&more);
        out.extend_from_slice(padding(more.len() as u64));
    }
    out.extend_from_slice(&block(h, name.0, name.1));
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_pax_length_counts_itself() {
        for n in [1usize, 80, 86, 87, 88, 89, 90, 91, 92, 93, 985, 986, 987, 988, 989, 990] {
            let mut out = Vec::new();
            pax(&mut out, "path", &vec![b'a'; n]);
            let text = String::from_utf8(out.clone()).unwrap();
            assert_eq!(text.split(' ').next().unwrap().parse::<usize>().unwrap(), out.len(), "{n}");
        }
    }

    #[test]
    fn packed_data_comes_back() {
        let data: Vec<u8> = (0..300_000u32).map(|i| (i.wrapping_mul(i) >> 7) as u8).collect();
        let mut p = Packer::new(6);
        for _ in 0..2 {
            p.start();
            let mut out = Vec::new();
            let mut sink = |b: &[u8]| {
                out.extend_from_slice(b);
                Ok(())
            };
            for part in data.chunks(70_001) {
                p.feed(part, false, &mut sink).unwrap();
            }
            p.feed(b"", false, &mut sink).unwrap();
            p.feed(b"", true, &mut sink).unwrap();
            assert!(miniz_oxide::inflate::decompress_to_vec(&out).unwrap() == data);
        }
    }

    #[test]
    fn padding_to_a_block() {
        assert_eq!([0, 1, 511, 512, 513].map(|n| padding(n).len()), [0, 511, 1, 0, 511]);
    }
}

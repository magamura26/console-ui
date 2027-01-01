//! Reading a zip (APPNOTE.TXT 6.3.10, "ZIP File Format Specification"; the
//! section numbers below are its own).
//!
//! The directory at the end of the file is the truth about the members, as
//! in every program that does not read a zip as a stream. Its numbers are
//! those of whoever made the file: each place is compared with the length
//! of the file, two members that share bytes are both damaged, and the size
//! a member says it has unpacked is a promise that the reader holds it to.

use super::index::{At, Fault, Index, Node, What};
use super::names::{self, zip_text};
use super::source::{corrupt, Blob, Deflated};
use super::{time, MAX_DIRECTORY, MAX_LINK, MAX_MEMBERS};
use crate::error::{Code, Error, Result};
use crate::provider::{Control, Origin, Reader, Stat};

pub const LOCAL: u32 = 0x0403_4b50;
pub const CENTRAL: u32 = 0x0201_4b50;
pub const END: u32 = 0x0605_4b50;
pub const END64: u32 = 0x0606_4b50;
pub const LOCATOR64: u32 = 0x0706_4b50;
pub const DESCRIPTOR: u32 = 0x0807_4b50;
/// Flags (4.4.4): encrypted; sizes behind the data; the name is UTF-8.
pub const ENCRYPTED: u16 = 1;
pub const SIZES_BEHIND: u16 = 8;
pub const UTF8: u16 = 0x800;

pub const STORED: u16 = 0;
pub const DEFLATED: u16 = 8;

/// One member as the directory has it.
#[derive(Clone, Debug)]
pub struct Record {
    pub name: Vec<u8>,
    pub extra: Vec<u8>,
    pub comment: Vec<u8>,
    pub made_by: u16,
    pub flags: u16,
    pub method: u16,
    pub time: u16,
    pub date: u16,
    pub crc: u32,
    pub packed: u64,
    pub size: u64,
    pub internal: u16,
    pub external: u32,
    /// Its local head, from the start of the file.
    pub offset: u64,
    /// Where the next member, or the directory, starts.
    pub limit: u64,
    /// Its entry in the tree; None for one that is left out. An entry that
    /// several members of one name have shows the last one (`Node::at`).
    pub node: Option<u32>,
}

pub struct Zip {
    pub records: Vec<Record>,
    pub comment: Vec<u8>,
    /// Bytes before the first member (the program of a self-extracting zip).
    pub prefix: u64,
}

pub fn u16_at(b: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([b[at], b[at + 1]])
}

pub fn u32_at(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([b[at], b[at + 1], b[at + 2], b[at + 3]])
}

pub fn u64_at(b: &[u8], at: usize) -> u64 {
    u64::from(u32_at(b, at)) | u64::from(u32_at(b, at + 4)) << 32
}

/// The extra fields (4.5.1): number and data of each. A field that is
/// longer than what is left ends the list.
pub fn extras(mut extra: &[u8]) -> impl Iterator<Item = (u16, &[u8])> {
    std::iter::from_fn(move || {
        let head = extra.get(..4)?;
        let (id, len) = (u16_at(head, 0), usize::from(u16_at(head, 2)));
        let data = extra.get(4..4 + len)?;
        extra = &extra[4 + len..];
        Some((id, data))
    })
}

struct Directory {
    from: u64,
    size: u64,
    /// What must be added to every offset: a program was put in front of
    /// the zip without counting it.
    shift: u64,
    comment: Vec<u8>,
}

/// Finds the end records (4.3.14 to 4.3.16).
fn directory(blob: &Blob) -> Result<Directory> {
    let none = || Error::new(Code::Other(super::NOT_AN_ARCHIVE)).with_detail("no zip directory");
    let from = blob.len.saturating_sub(22 + 0xffff);
    let mut tail = vec![0; (blob.len - from) as usize];
    blob.exact(from, &mut tail)?;
    // the last one whose comment fits in what is behind it
    let at = (0..=tail.len().checked_sub(22).ok_or_else(none)?)
        .rev()
        .find(|&i| u32_at(&tail, i) == END && i + 22 + usize::from(u16_at(&tail, i + 20)) <= tail.len());
    let Some(at) = at else {
        // cut off, or no zip at all
        let mut magic = [0; 4];
        blob.exact(0, &mut magic)?;
        return Err(if u32_at(&magic, 0) == LOCAL { corrupt("the zip directory is missing") } else { none() });
    };
    let end = &tail[at..];
    let comment = end[22..22 + usize::from(u16_at(end, 20))].to_vec();
    let mut place = from + at as u64;
    let (mut disk, mut first) = (u32::from(u16_at(end, 4)), u32::from(u16_at(end, 6)));
    let mut count = u64::from(u16_at(end, 10));
    let mut size = u64::from(u32_at(end, 12));
    let mut offset = u64::from(u32_at(end, 16));
    let mut locator = [0; 20];
    if place >= 20 {
        blob.exact(place - 20, &mut locator)?;
    }
    if u32_at(&locator, 0) == LOCATOR64 {
        // where the locator says, or right before it when something was put
        // in front of the zip
        let mut found = None;
        for at in [u64_at(&locator, 8), (place - 20).saturating_sub(56)] {
            let mut end64 = [0; 56];
            if at.checked_add(56).is_some_and(|e| e <= place - 20) && found.is_none() {
                blob.exact(at, &mut end64)?;
                if u32_at(&end64, 0) == END64 {
                    found = Some((at, end64));
                }
            }
        }
        let (at, end64) = found.ok_or_else(|| corrupt("the zip64 record is missing"))?;
        place = at;
        (disk, first) = (u32_at(&end64, 16), u32_at(&end64, 20));
        count = u64_at(&end64, 32);
        size = u64_at(&end64, 40);
        offset = u64_at(&end64, 48);
    }
    if disk != first {
        return Err(Error::new(Code::Other(super::PACKING_METHOD)).with_detail("a zip in several files"));
    }
    if count > MAX_MEMBERS || size > MAX_DIRECTORY {
        return Err(Error::new(Code::Limit).with_detail(format!("{count} members, a directory of {size} bytes")));
    }
    let shift = offset.checked_add(size).and_then(|end| place.checked_sub(end)).ok_or_else(|| corrupt("the zip directory is not where it should be"))?;
    Ok(Directory { from: offset + shift, size, shift, comment })
}

/// Reads the directory a piece at a time.
struct Pieces<'a> {
    blob: &'a Blob,
    next: u64,
    end: u64,
    buf: Vec<u8>,
    lo: usize,
}

impl Pieces<'_> {
    /// The next `n` bytes (at most three times 64 KiB: what the 16-bit
    /// lengths of one record can add up to).
    fn take(&mut self, n: usize) -> Result<&[u8]> {
        if self.buf.len() - self.lo < n {
            self.buf.drain(..self.lo);
            self.lo = 0;
            let had = self.buf.len();
            let more = self.end.saturating_sub(self.next).min((256 << 10) as u64) as usize;
            if had + more < n {
                return Err(corrupt("the zip directory is cut short"));
            }
            self.buf.resize(had + more, 0);
            self.blob.exact(self.next, &mut self.buf[had..])?;
            self.next += more as u64;
        }
        self.lo += n;
        Ok(&self.buf[self.lo - n..self.lo])
    }

    fn left(&self) -> u64 {
        self.end - self.next + (self.buf.len() - self.lo) as u64
    }
}

fn record(p: &mut Pieces, shift: u64) -> Result<Record> {
    let h: [u8; 46] = p.take(46)?.try_into().map_err(|_| corrupt("the zip directory is cut short"))?;
    if u32_at(&h, 0) != CENTRAL {
        return Err(corrupt("the zip directory is damaged"));
    }
    let name = p.take(usize::from(u16_at(&h, 28)))?.to_vec();
    let extra = p.take(usize::from(u16_at(&h, 30)))?.to_vec();
    let comment = p.take(usize::from(u16_at(&h, 32)))?.to_vec();
    let mut r = Record {
        name,
        comment,
        made_by: u16_at(&h, 4),
        flags: u16_at(&h, 8),
        method: u16_at(&h, 10),
        time: u16_at(&h, 12),
        date: u16_at(&h, 14),
        crc: u32_at(&h, 16),
        packed: u64::from(u32_at(&h, 20)),
        size: u64::from(u32_at(&h, 24)),
        internal: u16_at(&h, 36),
        external: u32_at(&h, 38),
        offset: u64::from(u32_at(&h, 42)),
        limit: 0,
        node: None,
        extra,
    };
    // 4.5.3: the values that did not fit, in this order, only those
    if let Some((_, long)) = extras(&r.extra).find(|(id, _)| *id == 1) {
        let mut at = 0;
        let mut found = [r.size, r.packed, r.offset];
        for value in &mut found {
            if *value == 0xffff_ffff {
                *value = long.get(at..at + 8).map(|b| u64_at(b, 0)).ok_or_else(|| corrupt("a zip64 field is cut short"))?;
                at += 8;
            }
        }
        [r.size, r.packed, r.offset] = found;
    }
    // a place no file has is found below, not here
    r.offset = r.offset.saturating_add(shift);
    Ok(r)
}

/// Made on DOS or Windows (4.4.2.2: 0 MS-DOS, 10 NTFS, 14 VFAT)?
fn on_dos(r: &Record) -> bool {
    matches!(r.made_by >> 8, 0 | 10 | 14)
}

fn node_of(r: &Record, number: u32) -> Node {
    // 3 Unix, 19 OS X: the upper half of the external attributes is st_mode
    let unix = if matches!(r.made_by >> 8, 3 | 19) { r.external >> 16 } else { 0 };
    let slash = r.name.last() == Some(&b'/') || (on_dos(r) && r.name.last() == Some(&b'\\'));
    let what = match unix & 0o170_000 {
        _ if slash => What::Folder,
        0o040_000 => What::Folder,
        0o120_000 => What::Link,
        0o100_000 | 0 => What::File,
        _ => What::Special,
    };
    let mut node = Node::new(what);
    node.at = At::Zip(number);
    node.own = true;
    node.size = if what == What::Folder { 0 } else { r.size };
    node.packed = r.packed;
    // a mode of nothing at all is one that was never set
    node.mode = Some(unix & 0o777).filter(|&m| m != 0);
    node.mtime_ns = time::of_zip(r);
    node.fault = if r.flags & ENCRYPTED != 0 {
        Some(Fault::Encrypted)
    } else if !matches!(r.method, STORED | DEFLATED) {
        Some(Fault::Method(r.method))
    } else if (r.method == STORED && r.size != r.packed) || (what == What::Link && r.size > MAX_LINK) {
        Some(Fault::Damaged)
    } else {
        None
    };
    node
}

pub fn read(blob: &Blob, ctl: &Control) -> Result<(Zip, Index)> {
    let dir = directory(blob)?;
    let mut pieces = Pieces { blob, next: dir.from, end: dir.from + dir.size, buf: Vec::new(), lo: 0 };
    let mut records = Vec::new();
    let mut index = Index::default();
    while pieces.left() > 0 {
        if records.len() % 1024 == 0 {
            ctl.check()?;
        }
        if records.len() as u64 >= MAX_MEMBERS {
            return Err(Error::new(Code::Limit).with_detail(format!("more than {MAX_MEMBERS} members")));
        }
        let r = record(&mut pieces, dir.shift)?;
        index.hold(r.name.len() + r.extra.len() + r.comment.len())?;
        records.push(r);
    }
    // each member has the bytes up to the next one
    let mut order: Vec<u32> = (0..records.len() as u32).collect();
    order.sort_by_key(|&i| records[i as usize].offset);
    let mut next = dir.from;
    let mut damaged = vec![false; records.len()];
    let mut later = None;
    for &i in order.iter().rev() {
        let r = &mut records[i as usize];
        r.limit = next;
        let least = 30 + r.name.len() as u64;
        if r.offset.checked_add(least).and_then(|n| n.checked_add(r.packed)).is_none_or(|end| end > next) {
            damaged[i as usize] = true;
            // the two share bytes: neither is what it says
            if let Some(l) = later.filter(|_| r.offset < dir.from) {
                damaged[l as usize] = true;
            }
        }
        if r.offset < dir.from {
            next = r.offset;
            later = Some(i);
        }
    }
    let prefix = if records.is_empty() { dir.from } else { next };
    for i in 0..records.len() {
        let r = &records[i];
        // 4.6.9: a name in UTF-8 that belongs to these very name bytes
        let better = extras(&r.extra)
            .find(|(id, d)| *id == 0x7075 && d.len() > 5 && d[0] == 1 && u32_at(d, 1) == crc32fast::hash(&r.name))
            .and_then(|(_, d)| std::str::from_utf8(&d[5..]).ok());
        let text = match better {
            Some(name) => crate::text::Text::from(name),
            None => zip_text(&r.name, r.flags & UTF8 != 0, on_dos(r)),
        };
        let parts = match names::parts(&text, on_dos(r)) {
            Ok(parts) => parts,
            Err(code) => {
                index.leave_out(text, code);
                continue;
            }
        };
        let mut node = node_of(r, i as u32);
        if damaged[i] {
            node.fault = Some(Fault::Damaged);
        }
        records[i].node = index.add(&parts, node, &text)?;
    }
    Ok((Zip { records, comment: dir.comment, prefix }, index))
}

/// The local head of a member: where its extra field starts, how long that
/// is, and where the data starts.
pub fn local_head(blob: &Blob, r: &Record) -> Result<(u64, u16, u64)> {
    let mut h = vec![0; 30 + r.name.len()];
    blob.exact(r.offset, &mut h)?;
    if u32_at(&h, 0) != LOCAL || usize::from(u16_at(&h, 26)) != r.name.len() || h[30..] != r.name[..] {
        return Err(corrupt("a member is not where the directory says"));
    }
    let extra = u16_at(&h, 28);
    let from = r.offset + h.len() as u64;
    let data = from + u64::from(extra);
    if data.checked_add(r.packed).is_none_or(|end| end > r.limit) {
        return Err(corrupt("a member runs into the next one"));
    }
    Ok((from, extra, data))
}

enum Bytes {
    Stored { blob: Blob, from: u64 },
    Deflated(Box<Deflated>),
}

/// Reads one member. The bytes are never more than the directory says, and
/// a reader that goes from the start to the end finds out whether they are
/// fewer and whether the check sum is right: the call that would give the
/// last byte fails when they are not.
pub struct MemberReader {
    bytes: Bytes,
    size: u64,
    crc: u32,
    /// The sum of the bytes from the start to `summed`.
    sum: crc32fast::Hasher,
    summed: u64,
    stat: Stat,
    origin: Origin,
    ctl: Control,
}

impl MemberReader {
    pub fn new(blob: &Blob, r: &Record, stat: Stat, view: bool, ctl: &Control) -> Result<MemberReader> {
        let (_, _, data) = local_head(blob, r)?;
        let bytes = if r.method == STORED {
            Bytes::Stored { blob: blob.clone(), from: data }
        } else {
            Bytes::Deflated(Box::new(Deflated::new(blob, data, data + r.packed, view)))
        };
        Ok(MemberReader { bytes, size: r.size, crc: r.crc, sum: crc32fast::Hasher::new(), summed: 0, stat, origin: blob.origin.clone(), ctl: ctl.clone() })
    }
}

impl Reader for MemberReader {
    fn size(&self) -> Option<u64> {
        Some(self.size)
    }

    fn stat(&self) -> Option<Stat> {
        Some(self.stat.clone())
    }

    fn origin(&self) -> Origin {
        self.origin.clone()
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let want = self.size.saturating_sub(offset).min(buf.len() as u64) as usize;
        let end = offset + want as u64;
        let short = || corrupt("the member is shorter than the archive says");
        match &mut self.bytes {
            Bytes::Stored { blob, from } => blob.exact(*from + offset.min(self.size), &mut buf[..want])?,
            Bytes::Deflated(d) if want > 0 || (self.size == 0 && d.pos() == 0) => {
                d.seek(offset, &self.ctl)?;
                let mut got = 0;
                while got < want {
                    match d.read(&mut buf[got..want], &self.ctl)? {
                        0 => return Err(short()),
                        n => got += n,
                    }
                }
                if end == self.size && d.read(&mut [0; 1], &self.ctl)? != 0 {
                    return Err(corrupt("the member is longer than the archive says"));
                }
            }
            Bytes::Deflated(_) => {}
        }
        if offset == 0 {
            self.sum = crc32fast::Hasher::new();
            self.summed = 0;
        }
        if offset == self.summed && (want > 0 || self.size == 0) {
            self.sum.update(&buf[..want]);
            self.summed = end;
            if end == self.size && self.sum.clone().finalize() != self.crc {
                self.summed = 0;
                return Err(corrupt("the check sum of the member is wrong"));
            }
        }
        Ok(want)
    }
}

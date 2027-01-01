//! Reading a tar: the old form, ustar and pax (POSIX.1-2017, "pax",
//! "ustar Interchange Format" and "pax Extended Header"), and the long
//! names of GNU tar (GNU tar manual, "Basic Tar Format"), plain or packed as
//! a whole.
//!
//! A tar has no directory: the heads are read one after the other, each
//! right behind the data of the one before. A plain tar is read by jumping
//! over the data, a packed one is unpacked once from start to end for it.
//! When it ends early or a head is damaged, the members before that place
//! are there, the last one is damaged when its bytes are not all there, and
//! `ArchiveFacts::left_out` has a line `corrupt` for the rest.

use std::collections::HashMap;
use std::sync::Arc;

use super::index::{At, Fault, Index, Node, What};
use super::live::Live;
use super::names;
use super::source::{corrupt, Stream};
use super::{MAX_LINK, MAX_MEMBERS, MAX_META, MAX_OWNER};
use crate::error::{Code, Error, Result};
use crate::provider::{Control, Origin, Reader, Stat};
use crate::text::Text;

pub const BLOCK: usize = 512;

/// A number in octal, or in the binary form of GNU tar (first bit set).
/// None: no number, or one below zero or beyond 63 bits.
fn number(field: &[u8]) -> Option<u64> {
    if field[0] & 0x80 != 0 {
        if field[0] & 0x40 != 0 {
            return None;
        }
        let mut n = u64::from(field[0] & 0x3f);
        for &b in &field[1..] {
            n = n.checked_mul(256)?.checked_add(u64::from(b))?;
        }
        return i64::try_from(n).ok().map(|_| n);
    }
    let text = std::str::from_utf8(field).ok()?.trim_matches(|c| c == ' ' || c == '\0');
    if text.is_empty() {
        return Some(0);
    }
    u64::from_str_radix(text, 8).ok().filter(|&n| n <= i64::MAX as u64)
}

fn until_nul(field: &[u8]) -> &[u8] {
    &field[..field.iter().position(|&b| b == 0).unwrap_or(field.len())]
}

/// Is the check sum of the head right (both ways it was ever made)?
pub fn is_head(h: &[u8]) -> bool {
    let Some(want) = h.get(148..156).and_then(number) else { return false };
    let bytes = || h[..BLOCK].iter().enumerate().map(|(i, &b)| if (148..156).contains(&i) { b' ' } else { b });
    bytes().map(u64::from).sum::<u64>() == want || bytes().map(|b| i64::from(b as i8)).sum::<i64>() == want as i64
}

/// What the heads before a member say about it.
#[derive(Default)]
struct Meta {
    name: Option<Vec<u8>>,
    link: Option<Vec<u8>>,
    size: Option<u64>,
    mtime_ns: Option<i128>,
    uid: Option<u32>,
    gid: Option<u32>,
    owner: Option<Vec<u8>>,
    group: Option<Vec<u8>>,
    sparse: bool,
}

/// Seconds with a fraction, as nanoseconds.
fn pax_time(v: &str) -> Option<i128> {
    let (minus, v) = v.strip_prefix('-').map_or((false, v), |rest| (true, rest));
    let (whole, part) = v.split_once('.').unwrap_or((v, ""));
    let whole: i64 = whole.parse().ok()?;
    let mut nanos = 0i128;
    for i in 0..9 {
        nanos = nanos * 10 + i128::from(part.as_bytes().get(i).map_or(Some(0), |b| b.is_ascii_digit().then(|| b - b'0'))?);
    }
    let ns = i128::from(whole) * 1_000_000_000 + nanos;
    Some(if minus { -ns } else { ns })
}

/// The records of a pax head: "length key=value\n", the length counting
/// everything.
fn pax(mut data: &[u8], meta: &mut Meta) -> Result<()> {
    let bad = || corrupt("a pax head is damaged");
    while !data.is_empty() && data[0] != 0 {
        let space = data.iter().take(20).position(|&b| b == b' ').ok_or_else(bad)?;
        let len: usize = std::str::from_utf8(&data[..space]).ok().and_then(|s| s.parse().ok()).ok_or_else(bad)?;
        let line = data.get(space + 1..len).and_then(|l| l.strip_suffix(b"\n")).ok_or_else(bad)?;
        data = &data[len..];
        let eq = line.iter().position(|&b| b == b'=').ok_or_else(bad)?;
        let (key, value) = (&line[..eq], &line[eq + 1..]);
        let text = || std::str::from_utf8(value).ok();
        match key {
            b"path" => meta.name = Some(value.to_vec()),
            b"linkpath" => meta.link = Some(value.to_vec()),
            b"size" => meta.size = Some(text().and_then(|s| s.parse().ok()).filter(|&n| n <= i64::MAX as u64).ok_or_else(bad)?),
            b"mtime" => meta.mtime_ns = text().and_then(pax_time),
            b"uid" => meta.uid = text().and_then(|s| s.parse().ok()),
            b"gid" => meta.gid = text().and_then(|s| s.parse().ok()),
            b"uname" => meta.owner = Some(value.to_vec()),
            b"gname" => meta.group = Some(value.to_vec()),
            _ if key.starts_with(b"GNU.sparse.") => meta.sparse = true,
            _ => {}
        }
    }
    Ok(())
}

pub struct Read {
    pub index: Index,
    /// Unpacked bytes up to the end of the last member.
    pub len: u64,
}

struct Names(HashMap<Vec<u8>, Arc<Text>>);

impl Names {
    /// One copy of each name of an owner (with `MAX_OWNER` and the count,
    /// the table itself stays below some megabytes).
    fn get(&mut self, raw: &[u8], index: &mut Index) -> Result<Option<Arc<Text>>> {
        if raw.is_empty() || raw.len() > MAX_OWNER {
            return Ok(None);
        }
        if let Some(name) = self.0.get(raw) {
            return Ok(Some(name.clone()));
        }
        if self.0.len() > 10_000 {
            self.0.clear();
        }
        let name = Arc::new(Text::from_bytes(raw));
        index.hold(name.len())?;
        self.0.insert(raw.to_vec(), name.clone());
        Ok(Some(name))
    }
}

/// Reads all heads. `len`: how long a plain tar is.
pub fn read(stream: &mut Stream, ctl: &Control) -> Result<Read> {
    let mut index = Index::default();
    let mut owners = Names(HashMap::new());
    let mut meta = Meta::default();
    let mut at = 0u64;
    let mut members = 0u64;
    // the last member that has bytes, and where they end
    let mut last: Option<(u32, u64)> = None;
    let mut h = [0u8; BLOCK];
    let broken = loop {
        ctl.check()?;
        match stream.read_at(at, &mut h, ctl) {
            Err(e) if e.code == Code::Corrupt => break Some(e),
            Err(e) => return Err(e),
            // no end mark: many programs leave it out
            Ok(0) => {
                let end = last.map_or(at, |(_, end)| end);
                let whole = end == 0 || stream.read_at(end - 1, &mut [0], ctl)? == 1;
                break (!whole).then(|| corrupt("the archive is cut short"));
            }
            Ok(BLOCK) => {}
            Ok(_) => break Some(corrupt("the archive is cut short")),
        }
        if h.iter().all(|&b| b == 0) {
            break None;
        }
        if !is_head(&h) {
            if at == 0 {
                return Err(Error::new(Code::Other(super::NOT_AN_ARCHIVE)).with_detail("no tar head"));
            }
            break Some(corrupt("a head is damaged"));
        }
        members += 1;
        if members > MAX_MEMBERS {
            return Err(Error::new(Code::Limit).with_detail(format!("more than {MAX_MEMBERS} members")));
        }
        let kind = h[156];
        let Some(mut size) = number(&h[124..136]) else { break Some(corrupt("a size is damaged")) };
        let mut data = at + BLOCK as u64;
        // heads that belong to the next member
        if matches!(kind, b'x' | b'g' | b'L' | b'K' | b'X') {
            if size > MAX_META {
                return Err(Error::new(Code::Limit).with_detail(format!("a head of {size} bytes")));
            }
            let mut more = vec![0; size as usize];
            match stream.read_at(data, &mut more, ctl) {
                Ok(n) if n == more.len() => {}
                Ok(_) => break Some(corrupt("the archive is cut short")),
                Err(e) if e.code == Code::Corrupt => break Some(e),
                Err(e) => return Err(e),
            }
            match kind {
                b'x' | b'X' => {
                    if let Err(e) = pax(&more, &mut meta) {
                        break Some(e);
                    }
                }
                b'L' => meta.name = Some(until_nul(&more).to_vec()),
                b'K' => meta.link = Some(until_nul(&more).to_vec()),
                // facts for all members that follow: none that is used here
                _ => {}
            }
            at = data + size.div_ceil(BLOCK as u64) * BLOCK as u64;
            continue;
        }
        let meta = std::mem::take(&mut meta);
        // a link, a folder and a device have no data, whatever they say
        let bare = matches!(kind, b'1'..=b'6');
        size = if bare { 0 } else { meta.size.unwrap_or(size) };
        if kind == b'S' {
            // more places of a sparse file, in heads of their own form
            let mut more = h[482] != 0;
            let mut block = [0u8; BLOCK];
            while more {
                ctl.check()?;
                // a stream that ends or fails here does so again below
                more = matches!(stream.read_at(data, &mut block, ctl), Ok(BLOCK)) && block[504] != 0;
                data += BLOCK as u64;
            }
        }
        let Some(end) = data.checked_add(size) else { break Some(corrupt("a size is damaged")) };
        let Some(next) = end.checked_next_multiple_of(BLOCK as u64) else { break Some(corrupt("a size is damaged")) };

        let posix = &h[257..263] == b"ustar\0";
        let raw = meta.name.unwrap_or_else(|| {
            let (name, prefix) = (until_nul(&h[..100]), until_nul(&h[345..500]));
            if posix && !prefix.is_empty() {
                [prefix, b"/", name].concat()
            } else {
                name.to_vec()
            }
        });
        let link = meta.link.unwrap_or_else(|| until_nul(&h[157..257]).to_vec());
        let what = match kind {
            b'5' | b'D' => What::Folder,
            b'2' => What::Link,
            b'3' | b'4' | b'6' => What::Special,
            // a folder of the old form is a file whose name ends so
            b'0' | 0 if raw.last() == Some(&b'/') => What::Folder,
            _ => What::File,
        };
        let name = Text::from_bytes(&raw);
        // a volume label, a part of a file from another volume
        let odd = matches!(kind, b'V' | b'M' | b'N');
        let parts = names::parts(&name, false);
        let mut node = Node::new(what);
        node.own = true;
        node.size = if what == What::File { size } else { 0 };
        node.mode = number(&h[100..108]).map(|m| m as u32 & 0o777);
        node.mtime_ns = meta.mtime_ns.or_else(|| number(&h[136..148]).map(|s| i128::from(s) * 1_000_000_000));
        node.uid = meta.uid.or_else(|| number(&h[108..116]).and_then(|n| u32::try_from(n).ok()));
        node.gid = meta.gid.or_else(|| number(&h[116..124]).and_then(|n| u32::try_from(n).ok()));
        if &h[257..262] == b"ustar" {
            node.owner = owners.get(meta.owner.as_deref().unwrap_or(until_nul(&h[265..297])), &mut index)?;
            node.group = owners.get(meta.group.as_deref().unwrap_or(until_nul(&h[297..329])), &mut index)?;
        }
        node.at = At::Tar(data);
        if kind == b'S' || meta.sparse {
            node.fault = Some(Fault::Sparse);
        }
        if what == What::Link {
            if link.len() as u64 > MAX_LINK {
                index.leave_out(name, names::NAME_LIMIT);
                at = next;
                continue;
            }
            node.link = Some(Text::from_bytes(&link));
        }
        if kind == b'1' {
            // another name of a member that came before: the same bytes
            let target = names::parts(&Text::from_bytes(&link), false).ok().and_then(|parts| {
                parts.iter().try_fold(super::index::ROOT, |at, part| index.find(at, part))
            });
            match target.map(|id| index.node(id)).filter(|t| t.what == What::File) {
                Some(t) => (node.size, node.at, node.fault) = (t.size, t.at, t.fault),
                None => node.fault = Some(Fault::NoTarget),
            }
        }
        match parts {
            _ if odd => {}
            Err(code) => index.leave_out(name, code),
            Ok(parts) => {
                let added = index.add(&parts, node, &name)?;
                last = added.filter(|_| size > 0).map(|id| (id, end));
            }
        }
        at = next;
        if let Stream::Plain(blob) = stream {
            if end > blob.len {
                break Some(corrupt("the archive is cut short"));
            }
        }
    };
    if let Some(e) = broken {
        if let Some((id, end)) = last {
            let whole = match stream.read_at(end.saturating_sub(1), &mut [0], ctl) {
                Ok(n) => n == 1,
                Err(e) if e.code == Code::Corrupt => false,
                Err(e) => return Err(e),
            };
            if !whole {
                index.node_mut(id).fault = Some(Fault::Damaged);
            }
        }
        index.leave_out(Text::new(), e.code.as_str());
    }
    Ok(Read { index, len: at })
}

/// Reads one member out of the tar.
pub struct MemberReader {
    live: Arc<Live>,
    from: u64,
    size: u64,
    stat: Stat,
    origin: Origin,
    ctl: Control,
}

impl MemberReader {
    /// Opens the archive file, if `live` has not done that: the mark of the
    /// web is read through the handle the bytes come from, and an archive
    /// that cannot be opened gives an error here and not a file without its
    /// mark.
    pub fn new(live: &Arc<Live>, from: u64, size: u64, stat: Stat, ctl: &Control) -> Result<MemberReader> {
        let origin = live.blob(ctl)?.origin;
        Ok(MemberReader { live: live.clone(), from, size, stat, origin, ctl: ctl.clone() })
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
        if want == 0 {
            return Ok(0);
        }
        let got = self.live.with_stream(&self.ctl, |s| s.read_at(self.from + offset, &mut buf[..want], &self.ctl))?;
        if got < want {
            return Err(corrupt("the member is shorter than the archive says"));
        }
        Ok(got)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers() {
        assert_eq!(number(b"0000644\0"), Some(0o644));
        assert_eq!(number(b"   644 \0"), Some(0o644));
        assert_eq!(number(b"\0\0\0\0"), Some(0));
        assert_eq!(number(b"\x80\0\0\0\0\0\0\x02\0\0\0\0"), Some(0x2_0000_0000));
        for bad in [&b"9\0"[..], b"-1\0\0", b"\xff\xff\xff\xff", b"\x80\0\0\0\xff\xff\xff\xff\xff\xff\xff\xff", b"\x81\0\0\0\0\0\0\0\0\0\0\0"] {
            assert_eq!(number(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn pax_heads() {
        let read = |s: &[u8]| {
            let mut m = Meta::default();
            pax(s, &mut m).map(|()| m)
        };
        let m = read(b"12 path=a\xff\n20 mtime=1.25\xc3\n").err();
        assert!(m.is_some(), "a length that is wrong");
        let m = read(b"10 path=a\n14 mtime=1.25\n11 size=77\n").unwrap();
        assert_eq!((m.name.as_deref(), m.mtime_ns, m.size), (Some(&b"a"[..]), Some(1_250_000_000), Some(77)));
        assert_eq!(pax_time("-1.5"), Some(-1_500_000_000));
        for bad in [&b"99 path=a\n"[..], b"x", b"3 a", b"0 path=a\n", b"5 a\n", b"30 size=99999999999999999999999\n", b"99999999999999999999 a=b\n"] {
            assert_eq!(read(bad).err().map(|e| e.code), Some(Code::Corrupt), "{bad:?}");
        }
    }
}

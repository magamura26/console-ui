//! Archives that are open, and the provider that shows them as folders.
//!
//! The tree of an archive is read once and kept (`Core::cache`) as long as
//! the file has the same length, time and identity. Every call looks at
//! those three first, so a file that was replaced is read again. Two writes
//! within one step of the system's clock look the same by them, so a file
//! that was written less than such a step ago is read after a short rest
//! (`CLOCK_STEP`): a write that comes later has another time. (Where the
//! file system keeps whole seconds, FAT for one, two writes of the same
//! length within a second or two are still taken for one.) The trees
//! of the archives used last are kept when nobody uses them, up to
//! `KEPT_BYTES`; one that is larger than that goes with its last user.
//!
//! `Live` is one use of an archive: a job, a listing, a viewer. It opens
//! the file when bytes of it are needed and holds it until it goes. The
//! members of a packed tar come out of one stream per use, which goes on
//! where the last read ended; so members that are read in the order of the
//! archive cost one pass. A listing gives them in that order.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, TryLockError, Weak};
use std::time::Duration;

use super::edit;
use super::index::{At, Index, What, ROOT};
use super::source::{corrupt, Blob, Decoded, Marks, Memory, Packing, Stream};
use super::{
    by_format, tar, zip, Format, ARCHIVE_FIXED, MAX_DEPTH, MAX_LEVELS, MAX_LINK, MAX_NESTED, MAX_NODES, NOT_AN_ARCHIVE, PACKING_METHOD,
};
use crate::allow::Allowed;
use crate::engine::Shared;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::location::{Flavor, Location};
use crate::provider::{
    check_entry_name, ArchiveFacts, Attrs, Batch, Caps, Control, Dir, Entry, LinkKind, Origin, Provider, Reader, Space, Stat, Step,
    WriteOptions, Writer, CHANGED,
};
use crate::text::Text;

/// The read-only bit of Windows.
const READ_ONLY: u32 = 1;

/// Do the facts of a file say that this user may not change it? Only what
/// is at hand is looked at: the file may be far away, and it is not opened
/// for this. A file system that is mounted read-only is not seen.
pub(super) fn is_read_only(stat: &Stat) -> bool {
    if stat.attrs & READ_ONLY != 0 {
        return true;
    }
    let Some(mode) = stat.mode else { return false };
    if mode & 0o222 == 0 {
        return true;
    }
    // somebody else's file that only its owner may write
    #[cfg(unix)]
    {
        let me = crate::sys::unix::euid();
        if me != 0 && mode & 0o022 == 0 && stat.uid.is_some_and(|uid| uid != me) {
            return true;
        }
    }
    false
}

/// Archives of one scheme whose trees are kept, and the memory they may take
/// together.
const KEPT: usize = 8;
const KEPT_BYTES: u64 = 256 << 20;
/// A tar without members has at most one record of blocks (GNU tar manual,
/// "The Blocking Factor of an Archive"). More zeros than that are no tar.
const EMPTY_TAR: usize = 10_240;

/// What tells one state of a file from another.
#[derive(Clone, Debug)]
pub struct Key {
    size: Option<u64>,
    mtime_ns: Option<i128>,
    id: Option<(u64, u64)>,
}

/// The time a file gets when it is written goes in steps of the system's
/// clock: 15.6 ms at the most on Windows, 10 ms on Linux.
const CLOCK_STEP: Duration = Duration::from_millis(20);

/// How long until a write gives a file another time than `mtime_ns`, at
/// `now_ns`. Zero: it does now.
fn until_settled(mtime_ns: i128, now_ns: i128) -> Duration {
    let step = CLOCK_STEP.as_nanos() as i128;
    // (a time to come is one of another clock, unless it is near)
    let left = if mtime_ns > now_ns + step { 0 } else { mtime_ns + step - now_ns };
    Duration::from_nanos(left.clamp(0, 2 * step) as u64)
}

impl Key {
    pub fn of(stat: &Stat) -> Key {
        Key { size: stat.size, mtime_ns: stat.mtime_ns, id: stat.dev.zip(stat.ino) }
    }

    /// See `until_settled`.
    fn unsettled(&self) -> Duration {
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as i128);
        self.mtime_ns.map_or(Duration::ZERO, |mtime| until_settled(mtime, now))
    }

    pub fn same(&self, other: &Key) -> bool {
        self.size == other.size && self.mtime_ns == other.mtime_ns && (self.id.is_none() || other.id.is_none() || self.id == other.id)
    }
}

/// An archive that was read.
pub struct Opened {
    pub key: Key,
    /// Unlike every other archive's: the `Stat::dev` of its entries.
    pub serial: u64,
    pub format: &'static Format,
    pub index: Index,
    pub zip: Option<zip::Zip>,
    marks: Arc<Marks>,
    /// Bytes of the file, and for a tar what it is unpacked.
    file: u64,
    unpacked: u64,
}

impl Opened {
    /// Bytes of memory it takes.
    fn weight(&self) -> u64 {
        // the texts of the records are counted in the tree
        let records = self.zip.as_ref().map_or(0, |z| z.records.len() * std::mem::size_of::<zip::Record>());
        self.index.weight() + records as u64 + self.marks.weight()
    }
}

pub fn new_serial() -> u64 {
    static NEXT: AtomicU64 = AtomicU64::new(0xa6c4_17e0_0000_0000);
    NEXT.fetch_add(1, Ordering::Relaxed)
}

/// An archive in the cache: kept, or only known as long as somebody else
/// has it.
#[derive(Default)]
struct Held {
    kept: Option<Arc<Opened>>,
    known: Weak<Opened>,
}

impl Held {
    fn get(&self) -> Option<Arc<Opened>> {
        self.kept.clone().or_else(|| self.known.upgrade())
    }
}

type Slot = Arc<Mutex<Held>>;

pub struct Core {
    shared: Weak<Shared>,
    pub(super) scheme: &'static str,
    cache: Mutex<Vec<(Text, Slot)>>,
}

fn zeros(data: &[u8]) -> bool {
    data.iter().all(|&b| b == 0)
}

/// Are these the bytes of a tar without members: two blocks of zeros or
/// more, up to `EMPTY_TAR`? `head`: the first of them; `rest` reads on.
fn is_empty_tar(head: &[u8], rest: impl FnOnce(&mut [u8]) -> Result<usize>) -> Result<bool> {
    if head.len() < tar::BLOCK || !zeros(head) {
        return Ok(false);
    }
    let mut more = vec![0; EMPTY_TAR + 1 - head.len()];
    let n = rest(&mut more)?;
    Ok(n >= tar::BLOCK && n < more.len() && zeros(&more[..n]))
}

/// How a file is packed, and whether it is a tar or a zip.
fn sniff(blob: &Blob, ctl: &Control) -> Result<Option<&'static Format>> {
    let mut head = vec![0; tar::BLOCK];
    let n = blob.read_at(0, &mut head)?;
    head.truncate(n);
    let packing = match head.as_slice() {
        [b'P', b'K', 3, 4, ..] | [b'P', b'K', 5, 6, ..] => return Ok(by_format("zip")),
        [0x1f, 0x8b, 8, ..] => Packing::Gzip,
        [b'B', b'Z', b'h', b'1'..=b'9', ..] => Packing::Bzip2,
        [0xfd, b'7', b'z', b'X', b'Z', 0, ..] => Packing::Xz,
        h => {
            let is_tar = (n == tar::BLOCK && tar::is_head(h)) || is_empty_tar(h, |more| blob.read_at(n as u64, more))?;
            return Ok(is_tar.then(|| by_format("tar")).flatten());
        }
    };
    let mut inside = vec![0; tar::BLOCK];
    let mut decoded = Decoded::new(blob, packing)?;
    let got = decoded.read_at(0, &mut inside, ctl)?;
    let head = &inside[..got];
    let is_tar = (got == tar::BLOCK && tar::is_head(head)) || is_empty_tar(head, |more| decoded.read_at(got as u64, more, ctl))?;
    Ok(is_tar.then(|| by_format(name_of(packing))).flatten())
}

fn name_of(packing: Packing) -> &'static str {
    match packing {
        Packing::Gzip => "tar.gz",
        Packing::Bzip2 => "tar.bz2",
        Packing::Xz => "tar.xz",
    }
}

fn stream_of(blob: &Blob, format: &Format, marks: &Arc<Marks>) -> Result<Stream> {
    let packing = match format.name {
        "tar.gz" => Packing::Gzip,
        "tar.bz2" => Packing::Bzip2,
        "tar.xz" => Packing::Xz,
        _ => return Ok(Stream::Plain(blob.clone())),
    };
    let mut decoded = Decoded::new(blob, packing)?;
    decoded.marks = marks.clone();
    Ok(Stream::Packed(Box::new(decoded)))
}

/// The bytes of the file. One whose places cost more the further back they
/// are (a member of another archive) is read into memory.
pub(super) fn blob_of(provider: &Arc<dyn Provider>, mut reader: Box<dyn Reader>, ctl: &Control) -> Result<Blob> {
    if provider.caps().has(Caps::RANDOM_READ) {
        return Blob::new(reader);
    }
    let too_large = || Error::new(Code::Limit).with_detail(format!("archives in archives of more than {MAX_NESTED} bytes"));
    // what this one is read from may be in memory too
    let origin = reader.origin();
    let room = MAX_NESTED.saturating_sub(origin.held);
    if reader.size().is_none_or(|n| n > room) {
        return Err(too_large());
    }
    let mut data = Memory::new(origin);
    let mut chunk = vec![0; 256 << 10];
    loop {
        ctl.check()?;
        let n = reader.read_at(data.len(), &mut chunk)?;
        if n == 0 {
            return Blob::new(Box::new(data));
        }
        if data.len() + n as u64 > room {
            return Err(too_large());
        }
        data.push(&chunk[..n]);
    }
}

pub fn probe(shared: &Arc<Shared>, file: &Location, away: &Allowed, ctl: &Control) -> Result<Option<&'static Format>> {
    let (provider, path) = shared.resolve(file)?;
    let blob = blob_of(&provider, provider.open_read_checked(&path, away, ctl)?, ctl)?;
    match sniff(&blob, ctl) {
        // packed, and damaged at its start: no archive that can be read
        Err(e) if e.code == Code::Corrupt => Ok(None),
        Ok(None) => {
            // a zip behind a program
            match zip::read(&blob, ctl) {
                Ok(_) => Ok(by_format("zip")),
                Err(e) if matches!(e.code, Code::Cancelled | Code::TimedOut) => Err(e),
                Err(_) => Ok(None),
            }
        }
        other => other,
    }
}

impl Core {
    fn shared(&self) -> Result<Arc<Shared>> {
        self.shared.upgrade().ok_or_else(|| Error::new(Code::Closed))
    }

    fn location(&self, path: &Text) -> Location {
        Location { scheme: self.scheme.to_string(), path: path.clone() }
    }

    /// The archive file and the member path of a provider path.
    pub fn split(&self, path: &Text) -> Result<(Location, Text)> {
        let (outer, member) = self
            .location(path)
            .nested_parts()
            .ok_or_else(|| Error::new(Code::InvalidName).with_path(path).with_detail("no place in an archive"))?;
        let mut levels = 1;
        let mut at = outer.clone();
        while let Some((up, _)) = at.nested_parts() {
            levels += 1;
            at = up;
        }
        if levels > MAX_LEVELS {
            return Err(Error::new(Code::Limit).with_path(path).with_detail("too many archives in each other"));
        }
        Ok((outer, member))
    }

    /// The provider and the path of the archive file.
    pub(super) fn outer(&self, outer: &Location) -> Result<(Arc<dyn Provider>, Text)> {
        self.shared()?.resolve(outer)
    }

    fn slot(&self, name: &Text) -> Slot {
        let mut cache = lock(&self.cache);
        let slot = match cache.iter().position(|(n, _)| n == name) {
            Some(at) => cache.remove(at).1,
            None => Slot::default(),
        };
        cache.insert(0, (name.clone(), slot.clone()));
        cache.truncate(KEPT);
        slot
    }

    /// Lets go of the trees that are too many: those used last stay.
    fn trim(&self) {
        let cache = lock(&self.cache);
        let mut bytes = 0;
        for (_, slot) in cache.iter() {
            // one that is being read counts nothing yet; who reads it comes
            // here after that
            let Ok(mut held) = slot.try_lock() else { continue };
            let Some(n) = held.kept.as_ref().map(|o| o.weight()) else { continue };
            if bytes + n > KEPT_BYTES {
                held.kept = None;
            } else {
                bytes += n;
            }
        }
    }

    /// The facts of the file `path` an archive is in.
    fn facts(provider: &Arc<dyn Provider>, path: &Text, away: &Allowed, ctl: &Control) -> Result<Entry> {
        provider.stat_checked(path, true, away, ctl)
    }

    /// Opens the archive at `outer`. `view`: for a reader that is kept for
    /// long and must not hold the file. `away`: the links that may be passed;
    /// each time the file is looked at or opened the way to it is gone by
    /// the rule of the `_checked` calls of `Provider`, and the pairs are
    /// compared anew.
    pub fn live(self: &Arc<Self>, outer: &Location, view: bool, away: &Allowed, ctl: &Control) -> Result<Arc<Live>> {
        let name = outer.to_text();
        let about = |e: Error| if e.path.is_none() { e.with_path(&name) } else { e };
        let (provider, path) = self.outer(outer)?;
        let entry = Core::facts(&provider, &path, away, ctl)?;
        if entry.is_dir() {
            return Err(Error::new(Code::IsADirectory).with_path(&name));
        }
        let stat = entry.stat.unwrap_or_default();
        let (key, read_only) = (Key::of(&stat), is_read_only(&stat));
        let slot = self.slot(&name);
        // somebody else may be reading this archive just now: wait for that
        let mut opened = loop {
            match slot.try_lock() {
                Ok(guard) => break guard,
                Err(TryLockError::Poisoned(p)) => break p.into_inner(),
                Err(TryLockError::WouldBlock) => {
                    ctl.check()?;
                    ctl.rest(Duration::from_millis(5));
                }
            }
        };
        let live = |opened: &Arc<Opened>, blob| {
            Arc::new(Live { core: self.clone(), outer: outer.clone(), view, away: away.clone(), read_only, opened: opened.clone(), blob: Mutex::new(blob), stream: Mutex::new(None) })
        };
        if let Some(o) = opened.get().filter(|o| o.key.same(&key)) {
            return Ok(live(&o, None));
        }
        *opened = Held::default();
        let (mut blob, mut key) = self.open(outer, view, away, ctl).map_err(about)?;
        // (somebody who writes it all the time is not waited for)
        for _ in 0..3 {
            let rest = key.unsettled();
            if rest.is_zero() {
                break;
            }
            drop(blob);
            ctl.check()?;
            ctl.rest(rest);
            (blob, key) = self.open(outer, view, away, ctl).map_err(about)?;
        }
        let fresh = Arc::new(self.read(&blob, key, ctl).map_err(about)?);
        *opened = Held { kept: Some(fresh.clone()), known: Arc::downgrade(&fresh) };
        drop(opened);
        self.trim();
        Ok(live(&fresh, Some(blob)))
    }

    fn open(&self, outer: &Location, view: bool, away: &Allowed, ctl: &Control) -> Result<(Blob, Key)> {
        let (provider, path) = &self.outer(outer)?;
        let reader = if view { provider.open_view_checked(path, away, ctl)? } else { provider.open_read_checked(path, away, ctl)? };
        let stat = match reader.stat() {
            Some(stat) => stat,
            None => Core::facts(provider, path, away, ctl)?.stat.unwrap_or_default(),
        };
        Ok((blob_of(provider, reader, ctl)?, Key::of(&stat)))
    }

    fn read(&self, blob: &Blob, key: Key, ctl: &Control) -> Result<Opened> {
        let mut opened = Opened {
            key,
            serial: new_serial(),
            format: &super::FORMATS[0],
            index: Index::default(),
            zip: None,
            marks: Arc::default(),
            file: blob.len,
            unpacked: 0,
        };
        if self.scheme == "zip" {
            let (zip, index) = zip::read(blob, ctl)?;
            (opened.zip, opened.index) = (Some(zip), index);
            return Ok(opened);
        }
        opened.format = match sniff(blob, ctl)? {
            Some(f) if f.scheme == "tar" => f,
            _ => {
                let mut magic = [0; 4];
                let zstd = blob.read_at(0, &mut magic)? == 4 && magic == [0x28, 0xb5, 0x2f, 0xfd];
                return Err(Error::new(Code::Other(if zstd { PACKING_METHOD } else { NOT_AN_ARCHIVE })));
            }
        };
        let mut stream = stream_of(blob, opened.format, &opened.marks)?;
        if let Stream::Packed(d) = &mut stream {
            d.marking = true;
        }
        let read = tar::read(&mut stream, ctl)?;
        if let Stream::Packed(d) = &stream {
            opened.marks = d.marks.clone();
        }
        (opened.index, opened.unpacked) = (read.index, read.len);
        Ok(opened)
    }
}

/// One use of an open archive (module text).
pub struct Live {
    core: Arc<Core>,
    pub outer: Location,
    view: bool,
    /// See `Core::live`.
    away: Allowed,
    /// `is_read_only`, when the archive was asked for.
    read_only: bool,
    pub opened: Arc<Opened>,
    blob: Mutex<Option<Blob>>,
    stream: Mutex<Option<Stream>>,
}

impl Live {
    pub fn index(&self) -> &Index {
        &self.opened.index
    }

    /// The file, opened now if it was not. `changed` when it is not the one
    /// the tree was read from.
    pub fn blob(&self, ctl: &Control) -> Result<Blob> {
        let mut held = lock(&self.blob);
        if let Some(blob) = held.as_ref() {
            return Ok(blob.clone());
        }
        let (blob, key) = self.core.open(&self.outer, self.view, &self.away, ctl)?;
        if !key.same(&self.opened.key) {
            return Err(Error::new(Code::Other(CHANGED)).with_path(&self.outer.to_text()));
        }
        *held = Some(blob.clone());
        Ok(blob)
    }

    /// Lets go of the file, so that another one can take its name.
    pub fn close(&self) {
        *lock(&self.stream) = None;
        *lock(&self.blob) = None;
    }

    pub fn with_stream<T>(&self, ctl: &Control, f: impl FnOnce(&mut Stream) -> Result<T>) -> Result<T> {
        let mut held = lock(&self.stream);
        if held.is_none() {
            let blob = self.blob(ctl)?;
            *held = Some(stream_of(&blob, self.opened.format, &self.opened.marks)?);
        }
        match held.as_mut() {
            Some(stream) => f(stream),
            None => Err(Error::new(Code::Closed)),
        }
    }

    pub fn reader(self: &Arc<Self>, id: u32, ctl: &Control) -> Result<Box<dyn Reader>> {
        let node = self.index().node(id);
        match node.what {
            What::Folder => return Err(Error::new(Code::IsADirectory)),
            What::Special => return Err(Error::unsupported("not a file")),
            What::File | What::Link => {}
        }
        if let Some(fault) = node.fault {
            return Err(fault.error());
        }
        let stat = self.index().stat(id, self.opened.serial);
        match (node.at, &self.opened.zip) {
            (At::Zip(n), Some(zip)) => {
                Ok(Box::new(zip::MemberReader::new(&self.blob(ctl)?, &zip.records[n as usize], stat, self.view, ctl)?))
            }
            (At::Tar(from), _) => Ok(Box::new(tar::MemberReader::new(self, from, node.size, stat, ctl)?)),
            _ => Err(corrupt("a member without bytes")),
        }
    }

    /// What the link holds.
    pub fn link_text(self: &Arc<Self>, id: u32, ctl: &Control) -> Result<Text> {
        if let Some(text) = &self.index().node(id).link {
            return Ok(text.clone());
        }
        let mut reader = self.reader(id, ctl)?;
        // the parser marked a longer one as damaged
        let mut text = vec![0; reader.size().unwrap_or(0).min(MAX_LINK) as usize];
        let n = reader.read_at(0, &mut text)?;
        Ok(Text::from_bytes(&text[..n]))
    }

    /// The node at a member path; `follow`: where a link at its end leads.
    fn find(self: &Arc<Self>, member: &Text, follow: bool, ctl: &Control) -> Result<u32> {
        let text = |id| self.link_text(id, ctl);
        let id = self.index().walk(member, &text)?;
        if follow && self.index().node(id).what == What::Link {
            return self.index().end_of(id, &text)?.ok_or_else(|| Error::new(Code::NotFound));
        }
        Ok(id)
    }

    /// The entry `id` under the name `name_of` has.
    fn entry(self: &Arc<Self>, id: u32, name_of: u32, ctl: &Control) -> Entry {
        let text = |id| self.link_text(id, ctl);
        Entry { name: self.index().node(name_of).name.clone(), ..self.index().entry(id, self.opened.serial, &text) }
    }
}

/// The path of the entry `name` in the folder `dir` of a nested scheme.
pub fn join(dir: &Text, name: &Text) -> Text {
    let mut out = dir.clone();
    if !dir.as_bytes().ends_with(b"/") {
        out.push_str("/");
    }
    for (i, part) in name.as_bytes().split(|&b| b == b'!').enumerate() {
        if i > 0 {
            out.push_str("!!");
        }
        // cut at a character of one byte
        out.push(&Text::from_generalized(part).unwrap_or_default());
    }
    out
}

/// Can `name` be the name of a new entry in an archive? `root`: in its
/// first folder, where a name must not look like a drive.
pub fn check_member_name(name: &Text, root: bool) -> Result<()> {
    check_entry_name(name, Flavor::Unix)?;
    let bad = |why: &str| Err(Error::new(Code::InvalidName).with_path(name).with_detail(why));
    // what this module itself would refuse to show again
    let mut path = Text::from(if root { "" } else { "x/" });
    path.push(name);
    if super::names::parts(&path, false).is_err() {
        return bad("a name that would not be safe to unpack");
    }
    if name.to_bytes().is_none() {
        return bad("a name that is no text");
    }
    Ok(())
}

/// A folder of an archive, for reading. Its changing calls each write the
/// archive anew: a job goes through `Provider::batch`.
struct ArchiveDir {
    provider: ArchiveProvider,
    live: Arc<Live>,
    node: u32,
    path: Text,
}

impl ArchiveDir {
    fn child(&self, name: &Text) -> Result<u32> {
        self.live.index().find(self.node, name).ok_or_else(|| Error::new(Code::NotFound).with_path(&self.child_path(name)))
    }

    /// The entry `name`, or where it leads.
    fn target(&self, name: &Text, follow: bool, ctl: &Control) -> Result<u32> {
        let id = self.child(name)?;
        if !follow || self.live.index().node(id).what != What::Link {
            return Ok(id);
        }
        self.live
            .index()
            .end_of(id, &|id| self.live.link_text(id, ctl))?
            .ok_or_else(|| Error::new(Code::NotFound).with_path(&self.child_path(name)))
    }

    fn about<T>(&self, name: &Text, r: Result<T>) -> Result<T> {
        r.map_err(|e| if e.path.is_none() { e.with_path(&self.child_path(name)) } else { e })
    }
}

impl Dir for ArchiveDir {
    fn path(&self) -> &Text {
        &self.path
    }

    fn child_path(&self, name: &Text) -> Text {
        join(&self.path, name)
    }

    fn caps(&self) -> Caps {
        self.provider.caps()
    }

    fn untrusted(&self) -> bool {
        true
    }

    fn in_archive(&self) -> bool {
        true
    }

    fn identity(&self) -> Option<(u64, u64)> {
        Some((self.live.opened.serial, u64::from(self.node)))
    }

    fn own_stat(&self) -> Option<Stat> {
        Some(self.live.index().stat(self.node, self.live.opened.serial))
    }

    fn check_name(&self, name: &Text) -> Result<()> {
        check_member_name(name, self.node == super::index::ROOT)
    }

    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        for id in self.live.index().kids(self.node) {
            ctl.check()?;
            sink(self.live.entry(id, id, ctl))?;
        }
        Ok(())
    }

    fn stat(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let id = self.target(name, follow, ctl)?;
        Ok(self.live.entry(id, self.child(name)?, ctl))
    }

    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
        let id = self.target(name, follow, ctl)?;
        if self.live.index().node(id).what != What::Folder {
            return Err(Error::new(Code::NotADirectory).with_path(&self.child_path(name)));
        }
        Ok(Box::new(ArchiveDir { provider: self.provider.clone(), live: self.live.clone(), node: id, path: self.child_path(name) }))
    }

    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>> {
        let id = self.target(name, follow, ctl)?;
        if self.live.index().node(id).what == What::Link {
            return Err(Error::unsupported("a link").with_path(&self.child_path(name)));
        }
        self.about(name, self.live.reader(id, ctl))
    }

    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        self.provider.open_write(&self.child_path(name), options, ctl)
    }

    fn mkdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.provider.mkdir(&self.child_path(name), ctl)
    }

    fn remove(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.provider.remove(&self.child_path(name), ctl)
    }

    fn rmdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.provider.rmdir(&self.child_path(name), ctl)
    }

    fn read_link(&self, name: &Text, ctl: &Control) -> Result<(Text, LinkKind)> {
        let id = self.child(name)?;
        if self.live.index().node(id).what != What::Link {
            return Err(Error::new(Code::InvalidArgument).with_path(&self.child_path(name)).with_detail("not a link"));
        }
        Ok((self.about(name, self.live.link_text(id, ctl))?, LinkKind::Symbolic))
    }

    fn link(&self, kind: LinkKind, target: &Text, name: &Text, ctl: &Control) -> Result<()> {
        self.provider.link(kind, target, &self.child_path(name), ctl)
    }

    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        self.provider.set_attrs(&self.child_path(name), attrs, follow, ctl)
    }

    fn set_own_attrs(&self, _attrs: &Attrs, _ctl: &Control) -> Result<()> {
        Err(self.provider.unsupported(&self.path))
    }

    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, ctl: &Control) -> Result<()> {
        match to.as_any().downcast_ref::<ArchiveDir>().filter(|to| to.live.outer == self.live.outer) {
            Some(to) => self.provider.rename(&self.child_path(name), &to.child_path(to_name), replace, ctl),
            None => Err(Error::new(Code::CrossDevice).with_path(&self.child_path(name))),
        }
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// A member for a viewer. Before each read it looks whether the archive is
/// still the one it knows; when it is not, it opens the member of that name
/// in the new one.
struct ViewReader {
    core: Arc<Core>,
    member: Text,
    live: Arc<Live>,
    inner: Box<dyn Reader>,
    ctl: Control,
}

impl ViewReader {
    fn new(core: &Arc<Core>, outer: &Location, member: Text, away: &Allowed, ctl: &Control) -> Result<ViewReader> {
        let live = core.live(outer, true, away, ctl)?;
        let id = live.find(&member, true, ctl)?;
        let inner = live.reader(id, ctl)?;
        Ok(ViewReader { core: core.clone(), member, live, inner, ctl: ctl.clone() })
    }

    fn look(&mut self) -> Result<()> {
        let ctl = self.ctl.clone();
        let (provider, path) = self.core.outer(&self.live.outer)?;
        let now = Key::of(&Core::facts(&provider, &path, &self.live.away, &ctl)?.stat.unwrap_or_default());
        if !now.same(&self.live.opened.key) {
            *self = ViewReader::new(&self.core, &self.live.outer, self.member.clone(), &self.live.away, &ctl)?;
        }
        Ok(())
    }
}

impl Reader for ViewReader {
    fn size(&self) -> Option<u64> {
        self.inner.size()
    }

    fn stat(&self) -> Option<Stat> {
        self.inner.stat()
    }

    fn origin(&self) -> Origin {
        self.inner.origin()
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        self.look()?;
        self.inner.read_at(offset, buf)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.look()?;
        Ok(self.inner.size())
    }
}

/// The writer of `Provider::open_write`: the archive is written anew when
/// the member is complete.
struct OnceWriter {
    inner: Box<dyn Writer>,
    batch: Box<dyn Batch>,
}

impl Writer for OnceWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        self.inner.write(data)
    }

    fn commit(self: Box<Self>, attrs: &Attrs) -> Result<()> {
        self.inner.commit(attrs)?;
        self.batch.commit(&mut |step| alone(step, &Control::new()))
    }

    fn abort(self: Box<Self>) {
        self.inner.abort();
    }
}

/// The provider of one scheme.
#[derive(Clone)]
pub struct ArchiveProvider {
    core: Arc<Core>,
    /// See `Core::live`.
    away: Allowed,
}

impl ArchiveProvider {
    pub fn new(shared: &Arc<Shared>, scheme: &'static str) -> ArchiveProvider {
        ArchiveProvider { core: Arc::new(Core { shared: Arc::downgrade(shared), scheme, cache: Mutex::new(Vec::new()) }), away: Allowed::none() }
    }

    /// The provider that answers a `_checked` call.
    fn checked(&self, away: &Allowed) -> ArchiveProvider {
        ArchiveProvider { core: self.core.clone(), away: self.away.and(away) }
    }

    fn about<T>(&self, path: &Text, r: Result<T>) -> Result<T> {
        r.map_err(|e| if e.path.is_none() { e.with_path(path) } else { e })
    }

    fn open(&self, path: &Text, follow: bool, ctl: &Control) -> Result<(Arc<Live>, u32)> {
        let (outer, member) = self.core.split(path)?;
        let live = self.core.live(&outer, false, &self.away, ctl)?;
        let id = live.find(&member, follow, ctl).map_err(|e| Error { path: Some(path.clone()), ..e })?;
        Ok((live, id))
    }

    /// One change: `f` gets the folder of `path` and the name in it.
    fn once<T>(&self, path: &Text, ctl: &Control, f: impl FnOnce(&dyn Dir, &Text) -> Result<T>) -> Result<(T, Box<dyn Batch>)> {
        let at = self.core.location(path);
        let up = at.parent().filter(|_| !at.is_root()).ok_or_else(|| Error::new(Code::InvalidArgument).with_path(path))?;
        let batch = edit::begin(&self.core, &up.path, &self.away, ctl)?;
        let dir = batch.open_dir(&up.path, ctl)?.ok_or_else(|| Error::new(Code::NotFound).with_path(&up.path))?;
        let done = f(&*dir, &at.name())?;
        Ok((done, batch))
    }

    fn change(&self, path: &Text, ctl: &Control, f: impl FnOnce(&dyn Dir, &Text) -> Result<()>) -> Result<()> {
        let ((), batch) = self.once(path, ctl, f)?;
        batch.commit(&mut |step| alone(step, ctl))
    }
}

impl Provider for ArchiveProvider {
    fn scheme(&self) -> &str {
        self.core.scheme
    }

    /// `MODE` and `TIMES` say that entries have them. A tar has them and
    /// takes no change; that `set_attrs` answers.
    fn caps(&self) -> Caps {
        let both = Caps::READ | Caps::SYMLINK | Caps::MODE | Caps::TIMES | Caps::WATCH | Caps::SPACE;
        if self.core.scheme == "zip" {
            Caps(both | Caps::WRITE | Caps::MKDIR | Caps::DELETE | Caps::RENAME)
        } else {
            Caps(both)
        }
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let dir = self.open_dir(path, true, ctl)?.ok_or_else(|| Error::new(Code::NotADirectory).with_path(path))?;
        dir.list(ctl, sink)
    }

    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let dir = self.open_dir(path, false, ctl)?.ok_or_else(|| Error::new(Code::NotADirectory).with_path(path))?;
        dir.list(ctl, sink)
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let (live, id) = self.open(path, false, ctl)?;
        let end = if follow { self.open(path, true, ctl)?.1 } else { id };
        Ok(live.entry(end, id, ctl))
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (live, id) = self.open(path, true, ctl)?;
        self.about(path, live.reader(id, ctl))
    }

    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (outer, member) = self.core.split(path)?;
        Ok(Box::new(self.about(path, ViewReader::new(&self.core, &outer, member, &self.away, ctl))?))
    }

    fn open_write(&self, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let (inner, batch) = self.once(path, ctl, |dir, name| dir.open_write(name, options, ctl))?;
        Ok(Box::new(OnceWriter { inner, batch }))
    }

    fn mkdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        self.change(path, ctl, |dir, name| dir.mkdir(name, ctl))
    }

    fn remove(&self, path: &Text, ctl: &Control) -> Result<()> {
        self.change(path, ctl, |dir, name| dir.remove(name, ctl))
    }

    fn rmdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        self.change(path, ctl, |dir, name| dir.rmdir(name, ctl))
    }

    fn rename(&self, from: &Text, to: &Text, replace: bool, ctl: &Control) -> Result<()> {
        if self.core.split(from)?.0 != self.core.split(to)?.0 {
            return Err(Error::new(Code::CrossDevice).with_path(from));
        }
        let target = self.core.location(to);
        let up = target.parent().filter(|_| !target.is_root()).ok_or_else(|| Error::new(Code::InvalidArgument).with_path(to))?;
        let at = self.core.location(from);
        let folder = at.parent().filter(|_| !at.is_root()).ok_or_else(|| Error::new(Code::InvalidArgument).with_path(from))?;
        let batch = edit::begin(&self.core, from, &self.away, ctl)?;
        let open = |path: &Text| batch.open_dir(path, ctl)?.ok_or_else(|| Error::new(Code::NotFound).with_path(path));
        open(&folder.path)?.rename_to(&at.name(), &*open(&up.path)?, &target.name(), replace, ctl)?;
        batch.commit(&mut |step| alone(step, ctl))
    }

    fn link(&self, kind: LinkKind, target: &Text, at: &Text, ctl: &Control) -> Result<()> {
        self.change(at, ctl, |dir, name| dir.link(kind, target, name, ctl))
    }

    fn read_link(&self, path: &Text, ctl: &Control) -> Result<Text> {
        let (live, id) = self.open(path, false, ctl)?;
        if live.index().node(id).what != What::Link {
            return Err(Error::new(Code::InvalidArgument).with_path(path).with_detail("not a link"));
        }
        self.about(path, live.link_text(id, ctl))
    }

    fn set_attrs(&self, path: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        self.change(path, ctl, |dir, name| dir.set_attrs(name, attrs, follow, ctl))
    }

    fn space(&self, path: &Text, ctl: &Control) -> Result<Space> {
        let (provider, path) = self.core.outer(&self.core.split(path)?.0)?;
        provider.space(&path, ctl)
    }

    fn join(&self, dir: &Text, name: &Text) -> Text {
        join(dir, name)
    }

    fn open_dir(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        let (live, id) = self.open(path, follow, ctl)?;
        if live.index().node(id).what != What::Folder {
            return Err(Error::new(Code::NotADirectory).with_path(path));
        }
        Ok(Some(Box::new(ArchiveDir { provider: self.clone(), live, node: id, path: path.clone() })))
    }

    /// The archive's own time: a change of anything in it is a new file.
    fn watch_time(&self, path: &Text, ctl: &Control) -> Option<i128> {
        self.watch_time_checked(path, &self.away, ctl)
    }

    // The calls with the links that may lead away (`Provider`): the pairs
    // are for the way to the file the archive is in, at every look at it and
    // every open of it (`Core::live`). A link in an archive leads to a place
    // in the archive.

    fn list_checked(&self, path: &Text, away: &Allowed, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.checked(away).list(path, ctl, sink)
    }

    fn stat_checked(&self, path: &Text, follow: bool, away: &Allowed, ctl: &Control) -> Result<Entry> {
        self.checked(away).stat(path, follow, ctl)
    }

    fn open_view_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.checked(away).open_view(path, ctl)
    }

    fn open_read_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.checked(away).open_read(path, ctl)
    }

    fn read_link_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Text> {
        self.checked(away).read_link(path, ctl)
    }

    fn open_dir_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        self.checked(away).open_dir(path, true, ctl)
    }

    fn batch_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Result<Option<Box<dyn Batch>>> {
        self.checked(away).batch(path, ctl)
    }

    fn archive_checked(&self, paths: &[Text], follow: bool, away: &Allowed, ctl: &Control) -> Result<Option<ArchiveFacts>> {
        self.checked(away).archive(paths, follow, ctl)
    }

    fn watch_time_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Option<i128> {
        let (provider, path) = self.core.outer(&self.core.split(path).ok()?.0).ok()?;
        provider.watch_time_checked(&path, away, ctl)
    }

    fn batch(&self, path: &Text, ctl: &Control) -> Result<Option<Box<dyn Batch>>> {
        edit::begin(&self.core, path, &self.away, ctl).map(Some)
    }

    fn archive(&self, paths: &[Text], follow: bool, ctl: &Control) -> Result<Option<ArchiveFacts>> {
        let Some(first) = paths.first() else { return Ok(None) };
        let (outer, _) = self.core.split(first)?;
        let live = self.core.live(&outer, false, &self.away, ctl)?;
        let (opened, index) = (&live.opened, live.index());
        let mut facts = ArchiveFacts {
            format: opened.format.name,
            left_out: index.left_out.clone(),
            left_out_count: index.left_out_count,
            changeable: opened.format.changes && live.outer.is_local() && !live.read_only,
            ..ArchiveFacts::default()
        };
        let mut tops = Vec::with_capacity(paths.len());
        for path in paths {
            let (file, member) = self.core.split(path)?;
            if file != outer {
                return Err(Error::new(Code::InvalidArgument).with_path(path).with_detail("a place in another archive"));
            }
            // the archive's own folder stands for its entries, as in a job; a
            // link that leads to it does not
            let whole = member.as_bytes().iter().all(|&b| b == b'/');
            tops.push((live.find(&member, true, ctl).map_err(|e| Error { path: Some(path.clone()), ..e })?, whole));
        }
        // The walk is the one a copy makes, entry for entry (`ops.rs`): a
        // folder that several links lead to is written for each of them, one
        // that is entered already is not entered again, and the same depth
        // and the same number of entries end it.
        let mut steps = 0;
        // the bytes that were counted, by their place: hard links, links to
        // one member, and two sources that are one member, share theirs
        let mut seen = HashSet::new();
        // where the links lead: many paths may go through one link
        let mut ends = HashMap::new();
        let text = |id| live.link_text(id, ctl);
        'all: for (top, whole) in tops {
            // the folders the walk is in, and what is still to come in each
            let first = if whole { index.kids(ROOT) } else { vec![top] };
            let mut open = vec![(None, first.into_iter())];
            loop {
                let depth = open.len() - 1;
                let Some((_, kids)) = open.last_mut() else { break };
                let Some(id) = kids.next() else {
                    if depth == 0 {
                        break;
                    }
                    open.pop();
                    continue;
                };
                ctl.check()?;
                let mut at = id;
                if follow {
                    if index.node(id).what == What::Link {
                        match *ends.entry(id).or_insert_with(|| index.end_of(id, &text).ok().flatten()) {
                            Some(end) => at = end,
                            // it leads nowhere: the copy has nothing to write
                            None => continue,
                        }
                    }
                    steps += 1;
                    if steps > MAX_NODES {
                        // here the copy ends, with an error
                        break 'all;
                    }
                }
                let node = index.node(at);
                if node.what == What::Folder {
                    if depth < MAX_DEPTH as usize && !open.iter().any(|(folder, _)| *folder == Some(at)) {
                        // a place that was asked about is not below itself
                        facts.folders += u64::from(depth > 0 || whole);
                        open.push((Some(at), index.kids(at).into_iter()));
                    }
                    continue;
                }
                facts.files += 1;
                facts.bytes = facts.bytes.saturating_add(node.size);
                if seen.insert(node.at) {
                    let own = if opened.zip.is_some() { node.packed } else { node.size };
                    facts.packed = facts.packed.saturating_add(own);
                }
            }
        }
        if opened.zip.is_none() {
            // a tar is packed as a whole: the members' share of the file
            let share = u128::from(facts.packed) * u128::from(opened.file) / u128::from(opened.unpacked.max(1));
            facts.packed = u64::try_from(share).unwrap_or(u64::MAX);
        }
        facts.packed = facts.packed.min(opened.file);
        Ok(Some(facts))
    }
}

/// A step of a change that is no job: there is no log to write to, so an
/// archive that would lose its mark is left as it was.
fn alone(step: Step, ctl: &Control) -> Result<()> {
    match step {
        Step::Unmarked(e) => Err(e),
        _ => ctl.check(),
    }
}

/// The error of a change to an archive that takes none.
pub fn fixed(path: &Text, why: &str) -> Error {
    Error::new(Code::Other(ARCHIVE_FIXED)).with_path(path).with_detail(why)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::archive::tests::{inside, zip_of, zm};
    use crate::local::mark_away;
    use crate::provider::NETWORK_LINK;

    #[test]
    fn a_time_a_write_can_repeat() {
        const MS: i128 = 1_000_000;
        let t = 1_700_000_001_000 * MS;
        for (now, want) in [(0, 20), (5, 15), (19, 1), (20, 0), (3_600_000, 0), (-20, 40), (-21, 0), (-3_600_000, 0)] {
            assert_eq!(until_settled(t, t + now * MS), Duration::from_millis(want), "{now}");
        }
    }
    use crate::testutil::TempTree;

    /// An archive that was written a moment ago is read after a rest, an
    /// older one at once.
    #[test]
    fn a_file_that_was_just_written_is_given_a_moment() {
        let t = TempTree::new("live-rest");
        let engine = crate::engine::Engine::new();
        let p = ArchiveProvider::new(engine.shared(), "zip");
        // the rests of a call that finds the file with the time now + `ahead`
        let rests = |ahead: i64| {
            t.file("m.zip", &zip_of(&[zm("a", b"a")]));
            let now = std::time::SystemTime::now();
            let step = Duration::from_millis(ahead.unsigned_abs());
            let file = std::fs::File::options().write(true).open(t.native("m.zip")).unwrap();
            file.set_modified(if ahead < 0 { now - step } else { now + step }).unwrap();
            drop(file);
            let ctl = Control::new();
            p.list_checked(&inside(&t, "m.zip", "").path, &Allowed::none(), &ctl, &mut |_| Ok(())).unwrap();
            ctl.rests.load(std::sync::atomic::Ordering::Acquire)
        };
        assert_eq!((rests(-60_000), rests(3_600_000)), (0, 0));
        // (a machine that is busy can be too late for the moment, not each time)
        let seen = (0..500).map(|_| rests(15)).find(|n| *n > 0);
        assert!(seen.is_some_and(|n| n <= 3), "{seen:?}");
    }

    /// `shown/m.zip` with the member `near`, and `away/m.zip`, on a place
    /// that is not on this machine, with `far`.
    fn tree() -> TempTree {
        let t = TempTree::new("live-way");
        t.dir("shown");
        t.dir("away");
        t.file("shown/m.zip", &zip_of(&[zm("near", b"n")]));
        t.file("away/m.zip", &zip_of(&[zm("far", b"far away"), zm("near", b"not so near")]));
        t
    }

    /// Does `f`, which looks at the way to the archive and then waits,
    /// because another call reads the archive just now. In that time the
    /// folder on the way becomes a link that leads away.
    fn swapped<T: Send>(t: &TempTree, p: &ArchiveProvider, ctl: &Control, f: impl FnOnce() -> T + Send) -> T {
        let file = inside(t, "shown/m.zip", "").path;
        let slot = p.core.slot(&p.core.split(&file).unwrap().0.to_text());
        let held = slot.lock().unwrap();
        let before = ctl.rests.load(std::sync::atomic::Ordering::Acquire);
        std::thread::scope(|s| {
            let call = s.spawn(f);
            let began = std::time::Instant::now();
            while ctl.rests.load(std::sync::atomic::Ordering::Acquire) == before {
                assert!(began.elapsed() < Duration::from_secs(30), "the call does not wait");
                std::thread::sleep(Duration::from_millis(1));
            }
            std::fs::rename(t.native("shown"), t.native("was")).unwrap();
            #[cfg(unix)]
            std::os::unix::fs::symlink(t.native("away"), t.native("shown")).unwrap();
            #[cfg(windows)]
            t.junction("shown", "away");
            drop(held);
            call.join().unwrap()
        })
    }

    /// The pair of the link that `swapped` puts there.
    fn coming(t: &TempTree) -> Allowed {
        #[cfg(unix)]
        std::os::unix::fs::symlink(t.native("away"), t.native("to-come")).unwrap();
        #[cfg(windows)]
        t.junction("to-come", "away");
        let text = crate::local::LocalProvider::new().read_link(&t.path("to-come"), &Control::new()).unwrap();
        Allowed::new([(t.path("shown"), text)])
    }

    /// A listing without a pair: the file is opened by the way that is
    /// looked at as it is gone, so the listing ends with the link. A
    /// listing that has the pair of the link goes on.
    #[test]
    fn the_way_to_an_archive_is_looked_at_as_it_is_opened() {
        for named in [false, true] {
            let t = tree();
            let away = if named { coming(&t) } else { Allowed::none() };
            let _mark = mark_away(&t.native("away"));
            let engine = crate::engine::Engine::new();
            let p = ArchiveProvider::new(engine.shared(), "zip");
            let ctl = Control::new();
            let mut names = Vec::new();
            let listed = swapped(&t, &p, &ctl, || {
                p.list_checked(&inside(&t, "shown/m.zip", "").path, &away, &ctl, &mut |e| {
                    names.push(e.name.to_string_lossy());
                    Ok(())
                })
            });
            if named {
                assert_eq!((listed.map_err(|e| e.code), names), (Ok(()), vec!["far".to_string(), "near".to_string()]));
            } else {
                assert_eq!((listed.map_err(|e| e.code), names), (Err(Code::Other(NETWORK_LINK)), Vec::new()));
            }
        }
    }

    /// The same for a reader of a member that is open and opens the archive
    /// again, because the file is another one than it was.
    #[test]
    fn a_reader_that_opens_its_archive_again_looks_at_the_way() {
        for named in [false, true] {
            let t = tree();
            let away = if named { coming(&t) } else { Allowed::none() };
            let _mark = mark_away(&t.native("away"));
            let engine = crate::engine::Engine::new();
            let p = ArchiveProvider::new(engine.shared(), "zip");
            let ctl = Control::new();
            let mut reader = p.open_view_checked(&inside(&t, "shown/m.zip", "near").path, &away, &ctl).unwrap();
            t.file("shown/m.zip", &zip_of(&[zm("near", b"nearer")]));
            let mut buf = [0u8; 16];
            let read = swapped(&t, &p, &ctl, || reader.read_at(0, &mut buf).map(|n| buf[..n].to_vec()));
            if named {
                assert_eq!(read.unwrap(), b"not so near");
            } else {
                assert_eq!(read.unwrap_err().code, Code::Other(NETWORK_LINK));
            }
        }
    }
}

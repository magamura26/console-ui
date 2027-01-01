//! Changes to a zip, and new archives.
//!
//! `Editor` is a `provider::Batch`: a tree (`Index`) that a job changes
//! through folders of the kind `EditDir`, and a new file beside the target
//! that gets the bytes. A new member is written there at once, in the order
//! the job brings them; what stays of an old zip follows at the commit,
//! copied as it is packed, with a head that is made again; then the new
//! links, the folders and the directory. The writer of the new file is the
//! one of the folder the archive is in (`Dir::open_write`), so its rules
//! hold: a part file nobody else has, removed on an error, a cancel or a
//! drop, and renamed over the old archive as the last step.
//!
//! Before that step the old file is looked at again: when it is not the one
//! the tree was read from, the commit fails with `changed` and nothing was
//! done.
//!
//! What a changed zip keeps: its mark of the web (`archive`), the comment,
//! bytes in front of the zip (the program of one that unpacks itself), every
//! member that was not touched with its name, times, extra fields and
//! comment, also the members that are not shown (`ArchiveFacts::left_out`) and the encrypted ones. A
//! member whose bytes are not where the directory says cannot be copied:
//! the commit fails with `corrupt` and names it; without it (the job
//! removes it) the rest can be written.
//!
//! Limits of a batch, each the error `unsupported`: a member the batch has
//! written cannot be read or renamed, only replaced and (zip) removed. The
//! bytes of one that was replaced stay in the new file as a gap.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use super::index::{At, Index, Node, What, ROOT};
use super::live::{check_member_name, fixed, join, new_serial, Core, Key, Live};
use super::write::{self, Out, Packer, TarHead};
use super::zip::{self, Record};
use super::{enter, names, time, Format, MAX_DEPTH, MAX_NAME};
use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::location::Location;
use crate::provider::{
    one_folder, open_dir_checked, Attrs, Batch, Caps, Control, Dir, Entry, LinkKind, Reader, Stat, Step, WriteMode, WriteOptions, Writer, CHANGED,
};
use crate::text::Text;

/// A member up to this size is held in memory until it is complete: its
/// head then says at once how long it is, and it is stored when packing
/// does not make it smaller.
const SMALL: usize = 1 << 20;
/// A member that may get longer than this has a head for long sizes.
const WIDE: u64 = 2 << 30;
/// Packed bytes copied at a time.
const COPY: usize = 1 << 20;
/// The level of a member that is added to a zip.
pub const LEVEL: u8 = 6;
/// Made on Unix by the version 6.3 of the format.
const MADE_BY: u16 = 3 << 8 | 63;
/// The mode of a file, a folder and a link that came without one.
const FILE_MODE: u32 = 0o644;
const FOLDER_MODE: u32 = 0o755;

/// The packed stream of a tar.
#[derive(Clone)]
struct Gz {
    packer: Packer,
    crc: crc32fast::Hasher,
    len: u32,
}

struct State {
    /// None for a new archive.
    live: Option<Arc<Live>>,
    index: Index,
    serial: u64,
    /// The scheme path of the archive, for messages.
    path: Text,
    /// The folder the archive is in, its name there, and what it is.
    folder: Box<dyn Dir>,
    name: Text,
    replace: bool,
    old: Option<Stat>,
    tar: bool,
    gz: Option<Gz>,
    packer: Packer,
    level: u8,
    out: Option<Out>,
    /// A member is being written.
    writing: bool,
    changed: bool,
    sync: bool,
    /// The new file could not be put right after an error.
    broken: bool,
    /// The members written here; for a zip with their directory entries.
    new: HashMap<u32, Option<Record>>,
    /// Entries of the old archive with another place or name.
    moved: HashSet<u32>,
}

/// See the module text.
pub struct Editor {
    state: Arc<Mutex<State>>,
}

/// Starts changes to the zip that `path` is in. `away`: the links that may
/// be passed on the way to the file (the `_checked` calls of `Provider`).
pub fn begin(core: &Arc<Core>, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Batch>> {
    let (outer, _) = core.split(path)?;
    if core.scheme != "zip" {
        return Err(fixed(path, "a tar"));
    }
    if !outer.is_local() {
        return Err(fixed(path, "not a file of this machine"));
    }
    let (provider, file) = core.outer(&outer)?;
    let entry = provider.stat_checked(&file, false, away, ctl)?;
    if entry.is_link() {
        return Err(fixed(path, "a link to an archive"));
    }
    let folder = outer.parent().ok_or_else(|| Error::new(Code::InvalidArgument).with_path(path))?;
    let folder = open_dir_checked(&provider, &folder.path, away, ctl)?;
    // a rename would replace a file that is read-only: Unix asks the folder
    folder.may_write(&outer.name(), ctl)?;
    let live = core.live(&outer, false, away, ctl)?;
    let state = State {
        index: live.index().clone(),
        serial: live.opened.serial,
        path: Location::nested(core.scheme, &outer, &Text::new()).path,
        folder,
        name: outer.name(),
        replace: true,
        old: entry.stat,
        tar: false,
        gz: None,
        packer: Packer::new(LEVEL),
        level: LEVEL,
        out: None,
        writing: false,
        changed: false,
        sync: false,
        broken: false,
        new: HashMap::new(),
        moved: HashSet::new(),
        live: Some(live),
    };
    Ok(Box::new(Editor { state: Arc::new(Mutex::new(state)) }))
}

/// A new archive `file` of the form `format` in the open folder `folder`.
/// `old`: the file it takes the place of. Its folder is opened with
/// `enter(file, format)`. An archive without members is written too.
pub fn pack(folder: Box<dyn Dir>, file: &Location, format: &Format, level: u8, old: Option<Stat>) -> Result<Box<dyn Batch>> {
    if !format.makes {
        return Err(Error::unsupported("this format is not made here").with_detail(format.name));
    }
    let level = level.min(9);
    let state = State {
        live: None,
        index: Index::default(),
        serial: new_serial(),
        path: enter(file, format).path,
        folder,
        name: file.name(),
        replace: old.is_some(),
        old,
        tar: format.scheme == "tar",
        gz: (format.name == "tar.gz").then(|| Gz { packer: Packer::new(level), crc: crc32fast::Hasher::new(), len: 0 }),
        packer: Packer::new(level),
        level,
        out: None,
        writing: false,
        changed: true,
        sync: false,
        broken: false,
        new: HashMap::new(),
        moved: HashSet::new(),
    };
    Ok(Box::new(Editor { state: Arc::new(Mutex::new(state)) }))
}

fn now_ns() -> i128 {
    match std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(_) => 0,
    }
}

fn mode_of(node: &Node) -> u32 {
    match node.what {
        What::Folder => 0o040_000 | node.mode.unwrap_or(FOLDER_MODE),
        What::Link => 0o120_000 | 0o777,
        _ => 0o100_000 | node.mode.unwrap_or(FILE_MODE),
    }
}

/// The directory entry of a member that is made here, without what is only
/// known when its bytes are written.
fn record_of(node: &Node, name: Vec<u8>) -> Record {
    let mtime = node.mtime_ns.unwrap_or_else(now_ns);
    let (date, time) = time::dos(mtime);
    let folder = node.what == What::Folder;
    Record {
        flags: if !name.is_ascii() && std::str::from_utf8(&name).is_ok() { zip::UTF8 } else { 0 },
        name,
        extra: time::extra(mtime),
        comment: Vec::new(),
        made_by: MADE_BY,
        method: zip::STORED,
        time,
        date,
        crc: 0,
        packed: 0,
        size: 0,
        internal: 0,
        // the mode of Unix above, the folder bit of DOS below
        external: mode_of(node) << 16 | if folder { 0x10 } else { 0 },
        offset: 0,
        limit: 0,
        node: None,
    }
}

/// Writes into a tar, through the packer when it has one.
fn tar_put(gz: &mut Option<Gz>, out: &mut Out, data: &[u8]) -> Result<()> {
    match gz {
        None => out.write(data),
        Some(gz) => {
            gz.crc.update(data);
            gz.len = gz.len.wrapping_add(data.len() as u32);
            gz.packer.feed(data, false, &mut |b| out.write(b))
        }
    }
}

impl State {
    fn text(&self, id: u32, ctl: &Control) -> Result<Text> {
        match (&self.index.node(id).link, &self.live) {
            (Some(text), _) => Ok(text.clone()),
            (None, Some(live)) => live.link_text(id, ctl),
            (None, None) => Err(Error::new(Code::NotFound)),
        }
    }

    fn check(&self) -> Result<()> {
        if self.broken {
            return Err(Error::new(Code::Closed).with_path(&self.path).with_detail("the new archive could not be put right"));
        }
        Ok(())
    }

    /// The bytes of the member name of `id`, a folder's with its slash.
    fn member_name(&self, id: u32) -> Result<Vec<u8>> {
        self.name_below(&self.index.path(id), self.index.node(id).what == What::Folder)
    }

    fn name_below(&self, path: &[&Text], folder: bool) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        for (i, part) in path.iter().enumerate() {
            if i > 0 {
                out.push(b'/');
            }
            out.extend(part.to_bytes().ok_or_else(|| Error::new(Code::InvalidName).with_path(part))?);
        }
        if folder {
            out.push(b'/');
        }
        // what this module would not show again it does not make
        if out.len() > MAX_NAME || path.len() > MAX_DEPTH as usize {
            return Err(Error::new(Code::Limit).with_detail("the name is too long for an archive"));
        }
        Ok(out)
    }

    /// The name of a member `name` that will be in the folder `parent`.
    fn new_name(&self, parent: u32, name: &Text, folder: bool) -> Result<Vec<u8>> {
        let mut path = self.index.path(parent);
        path.push(name);
        self.name_below(&path, folder)
    }

    /// The new file, made now if it was not, with what comes first in it.
    fn ready(&mut self, ctl: &Control) -> Result<()> {
        self.check()?;
        if self.out.is_some() {
            return Ok(());
        }
        let zone = match &self.live {
            Some(live) => live.blob(ctl)?.origin.zone,
            None => None,
        };
        let options = WriteOptions {
            mode: if self.replace { WriteMode::Replace } else { WriteMode::Create },
            unix_mode: self.old.as_ref().and_then(|s| s.mode).map(|m| m & 0o777),
            zone,
            ..WriteOptions::default()
        };
        let mut out = Out::new(self.folder.open_write(&self.name, &options, ctl)?);
        if self.gz.is_some() {
            // RFC 1952: deflate, no name, no time, made on an unknown system
            out.write(&[0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 0xff])?;
        }
        if let Some(live) = &self.live {
            let prefix = live.opened.zip.as_ref().map_or(0, |z| z.prefix);
            if prefix > 0 {
                copy(&live.blob(ctl)?, 0, prefix, &mut out, &mut |_| ctl.check())?;
            }
        }
        self.out = Some(out);
        Ok(())
    }

    /// Puts the new file back to how it was when a member began.
    /// `lost`: the packed stream went on and there is no way back.
    fn roll_back(&mut self, start: u64, gz: Option<Gz>, lost: bool) {
        self.writing = false;
        self.broken |= lost && gz.is_none();
        if gz.is_some() {
            self.gz = gz;
        }
        if let Some(out) = self.out.as_mut() {
            if out.len() != start && out.cut(start).is_err() {
                self.broken = true;
            }
        }
    }

    /// Takes the entry out of the tree, for good.
    fn drop_entry(&mut self, id: u32) {
        self.index.unlink(id);
        self.new.remove(&id);
        self.changed = true;
    }

    /// Makes `node` the entry `name` of `parent`, in the place of a file or
    /// a link that is there.
    fn place(&mut self, parent: u32, name: &Text, node: Node) -> Result<u32> {
        if self.index.is_full() {
            // before the old entry goes
            return Err(Error::new(Code::Limit).with_path(name).with_detail("too many entries"));
        }
        if let Some(old) = self.index.find(parent, name) {
            self.drop_entry(old);
        }
        let id = self.index.insert(parent, name, node)?;
        self.changed = true;
        Ok(id)
    }
}

/// Copies `len` bytes from `at` on.
fn copy(blob: &super::source::Blob, at: u64, len: u64, out: &mut Out, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()> {
    let mut buf = vec![0; COPY.min(usize::try_from(len).unwrap_or(COPY))];
    let mut done = 0;
    while done < len {
        step(Step::Bytes(0))?;
        let n = (len - done).min(buf.len() as u64) as usize;
        blob.exact(at + done, &mut buf[..n])?;
        out.write(&buf[..n])?;
        done += n as u64;
        step(Step::Bytes(n as u64))?;
    }
    Ok(())
}

impl State {
    /// Writes the members of the old zip that stay. Gives the directory.
    fn keep(&mut self, ctl: &Control, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<Vec<Vec<u8>>> {
        let mut entries = Vec::new();
        let Some(live) = self.live.clone() else { return Ok(entries) };
        let Some(old) = live.opened.zip.as_ref() else { return Ok(entries) };
        // which entries have another name than before: they, and what is
        // below them (a folder is before what is in it)
        let mut elsewhere = vec![false; self.index.nodes.len()];
        for id in self.index.below(ROOT) {
            let node = self.index.node(id);
            elsewhere[id as usize] = id != ROOT && (elsewhere[node.parent as usize] || self.moved.contains(&id));
        }
        let stays = |i: usize, r: &Record| match r.node {
            None => true,
            Some(id) => {
                let node = self.index.node(id);
                let shown = node.at == At::Zip(i as u32);
                // of several members of one name the last one is shown; the
                // others stay as long as the name does
                !node.gone && matches!(node.at, At::Zip(_)) && (shown || !(elsewhere[id as usize] || node.touched))
            }
        };
        let list: Vec<usize> = (0..old.records.len()).filter(|&i| stays(i, &old.records[i])).collect();
        step(Step::Total(list.iter().map(|&i| old.records[i].packed).fold(0, u64::saturating_add)))?;
        if list.is_empty() {
            return Ok(entries);
        }
        let blob = live.blob(ctl)?;
        for i in list {
            step(Step::Bytes(0))?;
            let mut r = old.records[i].clone();
            let about = |e: Error| e.with_path(&Text::from_bytes(&old.records[i].name));
            let (extra_at, extra_len, data) = zip::local_head(&blob, &r).map_err(about)?;
            let mut extra = vec![0; usize::from(extra_len)];
            blob.exact(extra_at, &mut extra)?;
            let (node, touched) = match r.node {
                Some(id) => (Some(id).filter(|&id| elsewhere[id as usize] || self.index.node(id).touched), self.index.node(id).touched),
                None => (None, false),
            };
            // the numbers for long sizes are made again
            let mut gone = vec![1u16];
            if let Some(id) = node {
                // a name of ours: in UTF-8, made on Unix
                let fresh = record_of(self.index.node(id), self.member_name(id)?);
                gone.push(0x7075);
                r.name = fresh.name;
                r.flags = (r.flags & !zip::UTF8) | fresh.flags;
                r.made_by = MADE_BY;
                r.external = fresh.external | (r.external & 0xffff);
                if touched {
                    gone.extend([0x5455, 0x000a]);
                    if r.flags & zip::ENCRYPTED == 0 {
                        // the encryption may have used the time of the head
                        (r.time, r.date) = (fresh.time, fresh.date);
                    }
                }
            }
            if r.flags & zip::ENCRYPTED == 0 {
                r.flags &= !zip::SIZES_BEHIND;
            }
            extra = write::without(&extra, &gone);
            r.extra = write::without(&r.extra, &gone);
            if touched {
                let stamp = r.node.and_then(|id| self.index.node(id).mtime_ns).map(time::extra).unwrap_or_default();
                extra.extend_from_slice(&stamp);
                r.extra.extend_from_slice(&stamp);
            }
            let wide = r.packed >= write::MAX32 || r.size >= write::MAX32;
            let Some(out) = self.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            r.offset = out.len();
            out.write(&write::local(&r, &extra, wide)?)?;
            copy(&blob, data, r.packed, out, step)?;
            out.write(&write::descriptor(&r, wide))?;
            entries.push(write::central(&r)?);
        }
        Ok(entries)
    }

    /// The folders that need a member of their own (the archive names them,
    /// or nothing is in them) and the links that were made here.
    fn bare(&self) -> Vec<u32> {
        let mut links = Vec::new();
        let mut folders = Vec::new();
        for id in self.index.below(ROOT) {
            let node = self.index.node(id);
            if id == ROOT || node.at != At::Nowhere || self.new.contains_key(&id) {
                continue;
            }
            match node.what {
                What::Link => links.push(id),
                What::Folder if node.own || self.index.is_empty(id) => folders.push(id),
                _ => {}
            }
        }
        links.extend(folders);
        links
    }

    fn finish_zip(&mut self, ctl: &Control, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()> {
        let mut entries = self.keep(ctl, step)?;
        let mut new: Vec<&Record> = self.new.values().flatten().collect();
        new.sort_by_key(|r| r.offset);
        for r in new {
            entries.push(write::central(r)?);
        }
        for id in self.bare() {
            step(Step::Bytes(0))?;
            let node = self.index.node(id);
            let mut r = record_of(node, self.member_name(id)?);
            let text = node.link.as_ref().map(|t| t.to_bytes().ok_or_else(|| Error::new(Code::InvalidName).with_path(t))).transpose()?.unwrap_or_default();
            r.crc = crc32fast::hash(&text);
            (r.size, r.packed) = (text.len() as u64, text.len() as u64);
            let Some(out) = self.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            r.offset = out.len();
            out.write(&write::local(&r, &r.extra, false)?)?;
            out.write(&text)?;
            entries.push(write::central(&r)?);
        }
        let Some(out) = self.out.as_mut() else { return Err(Error::new(Code::Closed)) };
        let from = out.len();
        for entry in &entries {
            out.write(entry)?;
        }
        let comment = self.live.as_ref().and_then(|l| l.opened.zip.as_ref()).map_or(&[][..], |z| &z.comment);
        let size = out.len() - from;
        out.write(&write::end(entries.len() as u64, from, size, comment))
    }

    fn finish_tar(&mut self, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()> {
        for id in self.bare() {
            step(Step::Bytes(0))?;
            let head = self.tar_head(self.index.node(id), &self.member_name(id)?)?;
            let Some(out) = self.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            tar_put(&mut self.gz, out, &head)?;
        }
        let Some(out) = self.out.as_mut() else { return Err(Error::new(Code::Closed)) };
        // two empty blocks are the end
        tar_put(&mut self.gz, out, &[0; 1024])?;
        if let Some(gz) = &mut self.gz {
            gz.packer.feed(b"", true, &mut |b| out.write(b))?;
            out.write(&gz.crc.clone().finalize().to_le_bytes())?;
            out.write(&gz.len.to_le_bytes())?;
        }
        Ok(())
    }

    fn tar_head(&self, node: &Node, name: &[u8]) -> Result<Vec<u8>> {
        let link = match &node.link {
            Some(t) => t.to_bytes().ok_or_else(|| Error::new(Code::InvalidName).with_path(t))?,
            None => Vec::new(),
        };
        let seconds = node.mtime_ns.unwrap_or_else(now_ns).div_euclid(1_000_000_000);
        Ok(write::tar_head(&TarHead {
            name,
            kind: match node.what {
                What::Folder => b'5',
                What::Link => b'2',
                _ => b'0',
            },
            link: &link,
            size: node.size,
            mode: mode_of(node) & 0o777,
            mtime: i64::try_from(seconds).unwrap_or(0),
            uid: node.uid.unwrap_or(0),
            gid: node.gid.unwrap_or(0),
        }))
    }

    /// Is the old archive still the file the tree was read from?
    fn look(&self, ctl: &Control) -> Result<()> {
        let Some(live) = &self.live else { return Ok(()) };
        // (in the folder that is held: the new file goes there)
        let now = self.folder.stat(&self.name, false, ctl)?;
        if now.is_link() || !Key::of(&now.stat.unwrap_or_default()).same(&live.opened.key) {
            return Err(Error::new(Code::Other(CHANGED)).with_path(&live.outer.to_text()));
        }
        Ok(())
    }

    fn commit(&mut self, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()> {
        self.check()?;
        if self.writing {
            return Err(Error::new(Code::Busy).with_path(&self.path));
        }
        if !self.changed {
            return Ok(());
        }
        // `step` is what stops a commit
        let ctl = Control::new();
        self.ready(&ctl)?;
        let done = if self.tar { self.finish_tar(step) } else { self.finish_zip(&ctl, step) };
        match done {
            // what looks damaged may be a file that somebody writes to
            Err(e) if e.code == Code::Corrupt => return Err(self.look(&ctl).err().unwrap_or(e)),
            other => other?,
        }
        step(Step::Bytes(0))?;
        self.look(&ctl)?;
        if let Some(live) = &self.live {
            live.close();
        }
        let Some(mut out) = self.out.take() else { return Err(Error::new(Code::Closed)) };
        if let Err(e) = out.mark() {
            step(Step::Unmarked(e))?;
        }
        let mode = self.old.as_ref().and_then(|s| s.mode).map(|m| m & 0o777).filter(|_| self.folder.caps().has(Caps::MODE));
        out.commit(&Attrs { mode, ..Attrs::default() }, self.sync)
    }
}

impl Batch for Editor {
    fn open_dir(&self, path: &Text, ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        let state = lock(&self.state);
        let scheme = if state.tar { "tar" } else { "zip" };
        let parts = |path: &Text| Location { scheme: scheme.to_string(), path: path.clone() }.nested_parts();
        let (Some((outer, member)), Some((own, _))) = (parts(path), parts(&state.path)) else { return Ok(None) };
        if outer != own {
            return Ok(None);
        }
        let node = state.index.walk(&member, &|id| state.text(id, ctl)).map_err(|e| Error { path: Some(path.clone()), ..e })?;
        if state.index.node(node).what != What::Folder {
            return Err(Error::new(Code::NotADirectory).with_path(path));
        }
        drop(state);
        Ok(Some(Box::new(EditDir { state: self.state.clone(), node, path: path.clone() })))
    }

    fn changed(&self) -> bool {
        lock(&self.state).changed
    }

    fn is_output(&self, dir: &dyn Dir, name: &Text, id: Option<(u64, u64)>) -> bool {
        // (it is a file of this machine; and a folder of this batch asks the same state)
        if dir.untrusted() {
            return false;
        }
        let mut state = lock(&self.state);
        let old = state.old.as_ref().and_then(|s| s.dev.zip(s.ino));
        if id.is_some() && (id == old || id == state.out.as_ref().and_then(Out::identity)) {
            return true;
        }
        let blind = dir.caps().has(Caps::CASE_BLIND);
        let is = |own: &Text| if blind { own.lower() == name.lower() } else { own == name };
        let archive = is(&state.name);
        if !archive && !state.out.as_ref().and_then(Out::name_now).is_some_and(|part| is(&part)) {
            return false;
        }
        // Where the volume has no numbers, another path can lead to the folder of
        // the archive: it is that folder when the part file is in it, which is made
        // now if it was not. What has the name of the part file itself is taken for
        // it in every folder there.
        one_folder(dir, &*state.folder).unwrap_or_else(|| {
            let ctl = Control::new();
            let part = state.ready(&ctl).ok().and_then(|()| state.out.as_ref().and_then(Out::name_now)).filter(|_| archive);
            part.is_none_or(|part| !matches!(dir.stat(&part, false, &ctl), Err(e) if e.code == Code::NotFound))
        })
    }

    fn commit(self: Box<Self>, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()> {
        let mut state = lock(&self.state);
        let done = state.commit(step);
        // the part file goes with its writer, also when a folder of this
        // batch is still held somewhere
        state.out = None;
        state.broken = true;
        let path = state.path.clone();
        done.map_err(|e| if e.path.is_none() { e.with_path(&path) } else { e })
    }
}

impl Drop for Editor {
    fn drop(&mut self) {
        let mut state = lock(&self.state);
        state.out = None;
        state.broken = true;
    }
}

/// A folder of an archive as the batch has left it.
struct EditDir {
    state: Arc<Mutex<State>>,
    node: u32,
    path: Text,
}

impl EditDir {
    fn not_found(&self, name: &Text) -> Error {
        Error::new(Code::NotFound).with_path(&self.child_path(name))
    }

    fn child(&self, state: &State, name: &Text) -> Result<u32> {
        state.index.find(self.node, name).ok_or_else(|| self.not_found(name))
    }

    fn target(&self, state: &State, name: &Text, follow: bool, ctl: &Control) -> Result<u32> {
        let id = self.child(state, name)?;
        if !follow || state.index.node(id).what != What::Link {
            return Ok(id);
        }
        state.index.end_of(id, &|id| state.text(id, ctl))?.ok_or_else(|| self.not_found(name))
    }

    /// Is the folder still in the archive, and can `name` be made in it?
    fn may_make(&self, state: &State, name: &Text, folder: bool) -> Result<()> {
        state.check()?;
        self.check_name(name)?;
        if state.index.node(self.node).gone {
            return Err(Error::new(Code::NotFound).with_path(&self.path));
        }
        state.new_name(self.node, name, folder).map(drop).map_err(|e| e.with_path(&self.child_path(name)))
    }

    fn unsupported(&self, name: &Text, why: &str) -> Error {
        Error::unsupported(why).with_path(&self.child_path(name))
    }

    fn set(&self, state: &mut State, id: u32, attrs: &Attrs, name: &Text) -> Result<()> {
        state.check()?;
        if state.new.contains_key(&id) {
            return Err(self.unsupported(name, "a member that was written just now"));
        }
        let owner = (attrs.uid.is_some() || attrs.gid.is_some()) && !state.tar;
        if owner || attrs.ctime_ns.is_some() || attrs.win_attrs.is_some() || (attrs.mode.is_none() && attrs.mtime_ns.is_none()) {
            return Err(self.unsupported(name, "an archive has a mode and a time of change"));
        }
        let node = state.index.node_mut(id);
        node.mode = attrs.mode.map(|m| m & 0o777).or(node.mode);
        node.mtime_ns = attrs.mtime_ns.or(node.mtime_ns);
        node.uid = attrs.uid.or(node.uid);
        node.gid = attrs.gid.or(node.gid);
        (node.own, node.touched) = (true, true);
        state.changed = true;
        Ok(())
    }
}

impl Dir for EditDir {
    fn path(&self) -> &Text {
        &self.path
    }

    fn child_path(&self, name: &Text) -> Text {
        join(&self.path, name)
    }

    fn caps(&self) -> Caps {
        let both = Caps::WRITE | Caps::MKDIR | Caps::SYMLINK | Caps::MODE | Caps::TIMES | Caps::RENAME;
        Caps(both | if lock(&self.state).tar { Caps::OWNER } else { Caps::READ | Caps::DELETE })
    }

    fn untrusted(&self) -> bool {
        true
    }

    fn in_archive(&self) -> bool {
        true
    }

    fn identity(&self) -> Option<(u64, u64)> {
        Some((lock(&self.state).serial, u64::from(self.node)))
    }

    fn own_stat(&self) -> Option<Stat> {
        let state = lock(&self.state);
        Some(state.index.stat(self.node, state.serial))
    }

    fn check_name(&self, name: &Text) -> Result<()> {
        check_member_name(name, self.node == ROOT)
    }

    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let kids = lock(&self.state).index.kids(self.node);
        for id in kids {
            ctl.check()?;
            let entry = {
                let state = lock(&self.state);
                if state.index.node(id).gone {
                    continue;
                }
                state.index.entry(id, state.serial, &|id| state.text(id, ctl))
            };
            sink(entry)?;
        }
        Ok(())
    }

    fn stat(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let state = lock(&self.state);
        let id = self.target(&state, name, follow, ctl)?;
        Ok(Entry { name: name.clone(), ..state.index.entry(id, state.serial, &|id| state.text(id, ctl)) })
    }

    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
        let state = lock(&self.state);
        let id = self.target(&state, name, follow, ctl)?;
        if state.index.node(id).what != What::Folder {
            return Err(Error::new(Code::NotADirectory).with_path(&self.child_path(name)));
        }
        Ok(Box::new(EditDir { state: self.state.clone(), node: id, path: self.child_path(name) }))
    }

    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>> {
        let state = lock(&self.state);
        let id = self.target(&state, name, follow, ctl)?;
        let node = state.index.node(id);
        if node.what == What::Link {
            return Err(self.unsupported(name, "a link"));
        }
        match &state.live {
            Some(live) if node.at != At::Nowhere => {
                live.reader(id, ctl).map_err(|e| if e.path.is_none() { e.with_path(&self.child_path(name)) } else { e })
            }
            _ if node.what == What::Folder => Err(Error::new(Code::IsADirectory).with_path(&self.child_path(name))),
            _ => Err(self.unsupported(name, "a member that was written just now")),
        }
    }

    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let mut state = lock(&self.state);
        self.may_make(&state, name, false)?;
        let path = self.child_path(name);
        if options.mode == WriteMode::Append {
            return Err(self.unsupported(name, "a member is not appended to"));
        }
        if let Some(there) = state.index.find(self.node, name) {
            if options.mode == WriteMode::Create {
                return Err(Error::new(Code::Exists).with_path(&path));
            }
            if state.index.node(there).what == What::Folder {
                return Err(Error::new(Code::IsADirectory).with_path(&path));
            }
        }
        if state.writing {
            return Err(Error::new(Code::Busy).with_path(&path));
        }
        state.ready(ctl)?;
        state.writing = true;
        let mut node = Node::new(What::File);
        node.own = true;
        take_attrs(&mut node, &options.attrs);
        node.mode = node.mode.or(options.unix_mode.map(|m| m & 0o777).filter(|_| self.keeps_modes(options)));
        Ok(Box::new(MemberWriter {
            state: self.state.clone(),
            parent: self.node,
            name: name.clone(),
            path,
            node,
            start: state.out.as_ref().map_or(0, Out::len),
            before: None,
            lost: false,
            record: None,
            wide: false,
            hint: options.size_hint,
            crc: crc32fast::Hasher::new(),
            held: Vec::new(),
            streaming: false,
            finished: false,
        }))
    }

    fn mkdir(&self, name: &Text, _ctl: &Control) -> Result<()> {
        let mut state = lock(&self.state);
        self.may_make(&state, name, true)?;
        if state.index.find(self.node, name).is_some() {
            return Err(Error::new(Code::Exists).with_path(&self.child_path(name)));
        }
        let mut node = Node::new(What::Folder);
        node.own = true;
        node.mtime_ns = Some(now_ns());
        state.place(self.node, name, node).map(drop)
    }

    fn new_folder_mode(&self) -> (Option<u32>, Option<Error>) {
        (Some(FOLDER_MODE), None)
    }

    fn remove(&self, name: &Text, _ctl: &Control) -> Result<()> {
        let mut state = lock(&self.state);
        state.check()?;
        let id = self.child(&state, name)?;
        if state.index.node(id).what == What::Folder {
            return Err(Error::new(Code::IsADirectory).with_path(&self.child_path(name)));
        }
        if state.tar && state.new.contains_key(&id) {
            return Err(self.unsupported(name, "a tar takes nothing back"));
        }
        state.drop_entry(id);
        Ok(())
    }

    fn rmdir(&self, name: &Text, _ctl: &Control) -> Result<()> {
        let mut state = lock(&self.state);
        state.check()?;
        let id = self.child(&state, name)?;
        if state.index.node(id).what != What::Folder {
            return Err(Error::new(Code::NotADirectory).with_path(&self.child_path(name)));
        }
        if !state.index.is_empty(id) {
            return Err(Error::new(Code::NotEmpty).with_path(&self.child_path(name)));
        }
        state.drop_entry(id);
        Ok(())
    }

    fn read_link(&self, name: &Text, ctl: &Control) -> Result<(Text, LinkKind)> {
        let state = lock(&self.state);
        let id = self.child(&state, name)?;
        if state.index.node(id).what != What::Link {
            return Err(Error::new(Code::InvalidArgument).with_path(&self.child_path(name)).with_detail("not a link"));
        }
        Ok((state.text(id, ctl)?, LinkKind::Symbolic))
    }

    /// The text is kept as it is, but for the separator of Windows in a
    /// relative one: an archive has "/".
    fn link(&self, kind: LinkKind, target: &Text, name: &Text, _ctl: &Control) -> Result<()> {
        if !matches!(kind, LinkKind::Symbolic | LinkKind::SymbolicFile | LinkKind::SymbolicFolder) {
            return Err(self.unsupported(name, "only a symbolic link"));
        }
        let mut state = lock(&self.state);
        self.may_make(&state, name, false)?;
        if state.index.find(self.node, name).is_some() {
            return Err(Error::new(Code::Exists).with_path(&self.child_path(name)));
        }
        let text = if cfg!(windows) && names::steps(target).is_some() {
            Text::from_code_points(target.chars().map(|c| if c == '\\' as u32 { '/' as u32 } else { c }))
        } else {
            target.clone()
        };
        match text.to_bytes() {
            Some(b) if !b.is_empty() && b.len() as u64 <= super::MAX_LINK => {}
            _ => return Err(Error::new(Code::InvalidName).with_path(target).with_detail("a link text an archive does not hold")),
        }
        let mut node = Node::new(What::Link);
        node.own = true;
        node.mtime_ns = Some(now_ns());
        node.link = Some(text);
        state.place(self.node, name, node).map(drop)
    }

    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        let mut state = lock(&self.state);
        let id = self.target(&state, name, follow, ctl)?;
        self.set(&mut state, id, attrs, name)
    }

    fn set_own_attrs(&self, attrs: &Attrs, _ctl: &Control) -> Result<()> {
        let mut state = lock(&self.state);
        if self.node == ROOT {
            return Ok(());
        }
        self.set(&mut state, self.node, attrs, &Text::new())
    }

    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, _ctl: &Control) -> Result<()> {
        let from = self.child_path(name);
        let Some(to) = to.as_any().downcast_ref::<EditDir>().filter(|to| Arc::ptr_eq(&to.state, &self.state)) else {
            return Err(Error::new(Code::CrossDevice).with_path(&from));
        };
        let mut state = lock(&self.state);
        let id = self.child(&state, name)?;
        let folder = state.index.node(id).what == What::Folder;
        to.may_make(&state, to_name, folder)?;
        if folder && state.index.is_below(to.node, id) {
            return Err(Error::new(Code::InvalidArgument).with_path(&from).with_detail("a folder into itself"));
        }
        if !state.new.is_empty() && state.index.below(id).iter().any(|n| state.new.contains_key(n)) {
            return Err(self.unsupported(name, "a member that was written just now"));
        }
        if let Some(there) = state.index.find(to.node, to_name) {
            let there_path = to.child_path(to_name);
            if there == id {
                return Ok(());
            }
            if !replace {
                return Err(Error::new(Code::Exists).with_path(&there_path));
            }
            if state.index.node(there).what == What::Folder {
                return Err(Error::new(Code::IsADirectory).with_path(&there_path));
            }
            if folder {
                return Err(Error::new(Code::NotADirectory).with_path(&there_path));
            }
            state.drop_entry(there);
        }
        state.index.relink(id, to.node, to_name);
        state.moved.insert(id);
        state.changed = true;
        Ok(())
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

impl EditDir {
    /// Is the mode bits a caller gives for a new file those of a source
    /// that has modes? A copy from a system without them says so by giving
    /// none in `attrs`.
    fn keeps_modes(&self, options: &WriteOptions) -> bool {
        options.attrs == Attrs::default()
    }
}

fn take_attrs(node: &mut Node, attrs: &Attrs) {
    node.mode = attrs.mode.map(|m| m & 0o777).or(node.mode);
    node.mtime_ns = attrs.mtime_ns.or(node.mtime_ns);
    node.uid = attrs.uid.or(node.uid);
    node.gid = attrs.gid.or(node.gid);
}

/// Writes one member.
struct MemberWriter {
    state: Arc<Mutex<State>>,
    parent: u32,
    name: Text,
    path: Text,
    node: Node,
    /// Where the member starts in the new file, and the packed stream of a
    /// tar at that point.
    start: u64,
    before: Option<Gz>,
    /// The packed stream got a small member, and `before` was not kept.
    lost: bool,
    record: Option<Record>,
    wide: bool,
    hint: Option<u64>,
    crc: crc32fast::Hasher,
    held: Vec<u8>,
    /// The head is written, and `held` is not used any more.
    streaming: bool,
    finished: bool,
}

impl MemberWriter {
    /// The member is a long one: writes its head and what was held.
    fn stream(&mut self, state: &mut State) -> Result<()> {
        let name = state.new_name(self.parent, &self.name, false)?;
        self.streaming = true;
        let held = std::mem::take(&mut self.held);
        if state.tar {
            let Some(hint) = self.hint else { return Err(Error::unsupported("a file whose length is not known")) };
            self.before = state.gz.clone();
            let mut node = self.node.clone();
            node.size = hint;
            let head = state.tar_head(&node, &name)?;
            let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            tar_put(&mut state.gz, out, &head)?;
        } else {
            self.wide = self.hint.is_none_or(|n| n >= WIDE);
            let mut r = record_of(&self.node, name);
            r.method = if state.level == 0 { zip::STORED } else { zip::DEFLATED };
            let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            r.offset = out.len();
            out.write(&write::local(&r, &r.extra, self.wide)?)?;
            state.packer.start();
            self.record = Some(r);
        }
        self.data(state, &held)
    }

    fn data(&mut self, state: &mut State, data: &[u8]) -> Result<()> {
        let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
        if state.tar {
            tar_put(&mut state.gz, out, data)
        } else if state.level == 0 {
            out.write(data)
        } else {
            state.packer.feed(data, false, &mut |b| out.write(b))
        }
    }

    /// The end of the member: its bytes are all there, `node.size` of them.
    fn end(&mut self, state: &mut State) -> Result<Option<Record>> {
        let size = self.node.size;
        if state.tar {
            if !self.streaming {
                let name = state.new_name(self.parent, &self.name, false)?;
                let head = state.tar_head(&self.node, &name)?;
                self.lost = state.gz.is_some();
                let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
                tar_put(&mut state.gz, out, &head)?;
                tar_put(&mut state.gz, out, &self.held)?;
            } else if self.hint != Some(size) {
                return Err(self.grew());
            }
            let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            tar_put(&mut state.gz, out, write::padding(size))?;
            return Ok(None);
        }
        if !self.streaming {
            let mut r = record_of(&self.node, state.new_name(self.parent, &self.name, false)?);
            let mut packed = Vec::new();
            if state.level > 0 && !self.held.is_empty() {
                state.packer.start();
                state.packer.feed(&self.held, true, &mut |b| {
                    packed.extend_from_slice(b);
                    Ok(())
                })?;
            }
            let smaller = !packed.is_empty() && packed.len() < self.held.len();
            let data = if smaller { &packed } else { &self.held };
            r.method = if smaller { zip::DEFLATED } else { zip::STORED };
            (r.crc, r.size, r.packed) = (self.crc.clone().finalize(), size, data.len() as u64);
            let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
            r.offset = out.len();
            out.write(&write::local(&r, &r.extra, false)?)?;
            out.write(data)?;
            return Ok(Some(r));
        }
        let Some(mut r) = self.record.take() else { return Err(Error::new(Code::Closed)) };
        let Some(out) = state.out.as_mut() else { return Err(Error::new(Code::Closed)) };
        if state.level > 0 {
            state.packer.feed(b"", true, &mut |b| out.write(b))?;
        }
        let head = write::local(&r, &r.extra, self.wide)?.len();
        // the times that came with the commit, where the head has the room
        let fresh = record_of(&self.node, r.name.clone());
        if fresh.extra.len() == r.extra.len() {
            (r.extra, r.time, r.date, r.external) = (fresh.extra, fresh.time, fresh.date, fresh.external);
        }
        (r.crc, r.size, r.packed) = (self.crc.clone().finalize(), size, out.len() - r.offset - head as u64);
        if !self.wide && (r.size >= write::MAX32 || r.packed >= write::MAX32) {
            return Err(self.grew());
        }
        out.rewrite(r.offset, &write::local(&r, &r.extra, self.wide)?)?;
        Ok(Some(r))
    }

    fn grew(&self) -> Error {
        Error::new(Code::Other(CHANGED)).with_path(&self.path).with_detail("the file is not as long as it was")
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        let shared = self.state.clone();
        let mut state = lock(&shared);
        state.check()?;
        take_attrs(&mut self.node, attrs);
        let record = self.end(&mut state)?;
        self.node.packed = record.as_ref().map_or(self.node.size, |r| r.packed);
        let id = state.place(self.parent, &self.name, self.node.clone())?;
        state.new.insert(id, record);
        state.writing = false;
        self.finished = true;
        Ok(())
    }
}

impl Writer for MemberWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        let shared = self.state.clone();
        let mut state = lock(&shared);
        state.check()?;
        self.crc.update(data);
        self.node.size += data.len() as u64;
        let r = if self.streaming {
            if state.tar && self.hint.is_some_and(|n| self.node.size > n) {
                Err(self.grew())
            } else {
                self.data(&mut state, data)
            }
        } else {
            self.held.extend_from_slice(data);
            if self.held.len() > SMALL {
                self.stream(&mut state)
            } else {
                Ok(())
            }
        };
        r.map_err(|e| if e.path.is_none() { e.with_path(&self.path) } else { e })
    }

    fn commit(mut self: Box<Self>, attrs: &Attrs) -> Result<()> {
        let path = self.path.clone();
        self.finish(attrs).map_err(|e| if e.path.is_none() { e.with_path(&path) } else { e })
    }

    fn abort(self: Box<Self>) {
        drop(self);
    }

    /// The archive is written to the medium as a whole, before its name.
    fn sync(&mut self) -> Result<()> {
        lock(&self.state).sync = true;
        Ok(())
    }
}

impl Drop for MemberWriter {
    fn drop(&mut self) {
        if !self.finished {
            let before = self.before.take();
            lock(&self.state).roll_back(self.start, before, self.lost);
        }
    }
}

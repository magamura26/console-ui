//! Files that are there twice, in one place or in two.
//!
//! Each place is gone through by the walk of a compare, with its rules for
//! masks (`include`, `exclude`, `ignore`), the filter, `recursive`, links and
//! mounts; a link is never followed. Of the files that are left those of one
//! size are read, and those of one size and one SHA-256 are a group. SHA-256
//! and no shorter sum: nobody can make two files with one, so an equal sum
//! says "the same" also for files that came from somewhere else.
//!
//! ```text
//! proof    "bytes" (default): the files of a group were compared byte by
//!          byte, too, each with the first one. "hash": the sum alone; the
//!          rows say so (`Twin::proof`), and it is the caller's to say it to
//!          the user before something goes because of it
//! empty    files without a byte are a group, too (off)
//! enter_mounts   go into what is mounted in the places (off)
//! ```
//!
//! Mounts. Without `enter_mounts` a mount in a place is one row, as in a
//! compare, and nothing of it is opened. With it the search goes into the mounts
//! of this machine; those of another one, and the tables of the kernel, stay out
//! all the same, the former with a line in the log. A place that is a mount
//! itself is searched: somebody named it. Where the system has no table of mounts
//! (macOS, the BSDs) a mount is known by its device alone. Windows: a volume that
//! is mounted at a folder is a link there, and no link is followed, whatever the
//! option says.
//!
//! Two names of one file (hard links) take no room twice: they are rows of the
//! group with the same `file` number, and a group in which there is only one
//! file is none.
//!
//! The two places may be one, or one in the other, folders or folders of an
//! archive: an entry that both have is looked at once and is one row, of the
//! first place that has it. Which entry it is: what its folder is, with its
//! name; in an archive what the file of the archive is, with the path in there;
//! where the system does not tell what a folder is, the location.
//!
//! What cannot be read, and a file that changes meanwhile, has its line in
//! the log and is in no group. The groups are there when the job is done,
//! those that would free the most bytes first. There are at most `MAX_ROWS`
//! entries in all.

use std::collections::{HashMap, HashSet};
use std::sync::{Mutex, MutexGuard};

use super::content;
use super::walk::Walker;
use super::ways::{changed, Way};
use super::{Compared, Data, Rules, Side, State, TOP};
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::jobs::{Job, LogKind};
use crate::location::Location;
use crate::provider::{Control, Reader};
use crate::text::Text;

/// One file of a group.
#[derive(Clone, Debug, PartialEq)]
pub struct Twin {
    /// The number of the group, from 0.
    pub group: u32,
    pub size: u64,
    /// Which of the places it is in (0 or 1).
    pub place: usize,
    pub location: Text,
    pub mtime_ns: Option<i128>,
    /// Rows of a group with one number are names of one file.
    pub file: u32,
    /// "bytes" or "hash".
    pub proof: &'static str,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct TwinsInfo {
    pub done: bool,
    pub groups: u64,
    pub rows: u64,
    /// Bytes that all but one file of each group take.
    pub spare: u64,
    /// Files that were looked at.
    pub files: u64,
}

#[derive(Default)]
struct Groups {
    info: TwinsInfo,
    rows: Vec<Twin>,
}

/// The result of one search for duplicates.
pub struct Twins {
    /// The rows of both places, as of a compare in which nothing is paired.
    pub(crate) found: Compared,
    groups: Mutex<Groups>,
}

impl Twins {
    pub(crate) fn new(rules: Rules, places: &[Location]) -> Twins {
        let place = |n: usize| places.get(n).or(places.first()).cloned().unwrap_or(Location { scheme: String::new(), path: Text::new() });
        Twins { found: Compared::new(rules, [place(0), place(1)]), groups: Mutex::default() }
    }

    fn groups(&self) -> MutexGuard<'_, Groups> {
        lock(&self.groups)
    }

    pub fn info(&self) -> TwinsInfo {
        self.groups().info.clone()
    }

    /// The rows from `lo` up to `hi`; those of a group are together.
    pub fn rows(&self, lo: usize, hi: usize) -> Vec<Twin> {
        let groups = self.groups();
        let hi = hi.min(groups.rows.len());
        groups.rows.get(lo..hi).unwrap_or_default().to_vec()
    }
}

/// A file that was read.
struct Read {
    row: u32,
    side: usize,
    facts: Side,
}

struct Hasher<'a> {
    job: &'a Job,
    ctl: Control,
    out: &'a Compared,
    ways: Vec<Way>,
}

pub(crate) fn run(job: &Job, twins: &Twins) -> Result<()> {
    let done = search(job, twins);
    // (the groups are what is kept)
    twins.found.data().nodes = Vec::new();
    done
}

fn search(job: &Job, twins: &Twins) -> Result<()> {
    let mut ways = Vec::new();
    let mut walker = Walker::new(job, &twins.found);
    walker.into_mounts = twins.found.rules.enter_mounts;
    for n in 0..job.spec.sources.len() {
        let root = walker.root(n, n)?;
        let dirs = if n == 0 { [Some(&*root), None] } else { [None, Some(&*root)] };
        walker.folders(TOP, dirs, 0)?;
        ways.push(Way::new(root));
    }
    let rules = &twins.found.rules;
    let mut sizes: HashMap<u64, Vec<(u32, usize)>> = HashMap::new();
    let mut files = 0;
    let mut known: HashSet<Which> = HashSet::new();
    let two = job.spec.sources.len() == 2;
    let data = twins.found.data();
    for (row, node) in data.nodes.iter().enumerate() {
        for side in [0, 1] {
            let Some(there) = node.sides[side].as_ref().filter(|s| !s.is_folder() && node.state == State::only(side)) else { continue };
            if two && which(&data, row as u32, side).is_some_and(|which| !known.insert(which)) {
                continue;
            }
            files += 1;
            if let Some(size) = there.size.filter(|size| *size > 0 || rules.empty) {
                sizes.entry(size).or_default().push((row as u32, side));
            }
        }
    }
    drop(data);
    drop(known);
    let mut todo: Vec<(u32, usize, u64)> =
        sizes.into_iter().filter(|(_, rows)| rows.len() > 1).flat_map(|(size, rows)| rows.into_iter().map(move |(row, side)| (row, side, size))).collect();
    // (in the order of the walk: a folder is opened once)
    todo.sort_unstable();
    job.update(|c| {
        c.files_done = 0;
        c.files_total = Some(todo.len() as u64);
        c.bytes_total = Some(todo.iter().fold(0u64, |sum, (_, _, size)| sum.saturating_add(*size)));
    });
    let mut hasher = Hasher { job, ctl: job.ctl.clone(), out: &twins.found, ways };
    let mut same: HashMap<(u64, [u8; 32]), Vec<Read>> = HashMap::new();
    for (row, side, size) in todo {
        if let Some((sum, facts)) = hasher.sum(row, side, size)? {
            same.entry((size, sum)).or_default().push(Read { row, side, facts });
        }
        job.update(|c| c.files_done += 1);
    }
    let mut groups: Vec<(u64, Vec<(Read, u32)>)> = Vec::new();
    for ((size, _), reads) in same {
        let mut group = numbered(reads);
        if rules.proof_bytes && group.iter().any(|(_, file)| *file > 0) {
            group = hasher.proved(group)?;
        }
        let other = group.iter().filter(|(_, file)| *file > 0).map(|(_, file)| *file).max().unwrap_or(0);
        if other > 0 {
            groups.push((size.saturating_mul(u64::from(other)), group));
        }
    }
    groups.sort_by_key(|(spare, group)| (std::cmp::Reverse(*spare), group[0].0.row));
    let mut found = Groups::default();
    found.info = TwinsInfo { done: true, groups: groups.len() as u64, rows: 0, spare: 0, files };
    let proof = if rules.proof_bytes { "bytes" } else { "hash" };
    {
        let data = twins.found.data();
        for (n, (spare, group)) in groups.into_iter().enumerate() {
            found.info.spare = found.info.spare.saturating_add(spare);
            for (read, file) in group {
                let Some(location) = data.place(read.row, read.side) else { continue };
                let size = read.facts.size.unwrap_or(0);
                found.rows.push(Twin { group: n as u32, size, place: read.side, location: location.to_text(), mtime_ns: read.facts.mtime_ns, file, proof });
            }
        }
    }
    found.info.rows = found.rows.len() as u64;
    *twins.groups() = found;
    Ok(())
}

/// Which entry a row is, from whichever place it was come to.
#[derive(PartialEq, Eq, Hash)]
enum Which {
    In(u64, u64, Text),
    Member(Within, Vec<Text>),
    At(Text),
}

/// Which archive a member is in.
#[derive(PartialEq, Eq, Hash)]
enum Within {
    File(u64, u64),
    /// One of a volume without numbers: by the volume, the size and the time, so
    /// that one archive under two paths is one (`ArchiveFile::is`).
    Like(u64, Option<u64>, Option<i128>),
    At(Text),
}

fn which(data: &Data, row: u32, side: usize) -> Option<Which> {
    let (node, root) = (&data.nodes[row as usize], &data.roots[side]);
    let place = data.place(row, side)?;
    if root.in_archive {
        let within = match root.archive.as_ref().map(|file| (file.facts.dev, file.facts.ino, &file.facts)) {
            Some((Some(dev), Some(ino), _)) => Within::File(dev, ino),
            Some((Some(dev), None, facts)) => Within::Like(dev, facts.size, facts.mtime_ns),
            _ => Within::At(super::outermost(&place).1),
        };
        return Some(Which::Member(within, super::members(&place)));
    }
    let above = if node.parent == TOP { root.id } else { data.nodes[node.parent as usize].sides[side].as_ref().and_then(|s| s.dev.zip(s.ino)) };
    Some(match above {
        Some((dev, ino)) => Which::In(dev, ino, node.name().clone()),
        None => Which::At(place.to_text()),
    })
}

/// The files with numbers, one for the names of one file. The numbers count
/// from 0 without a gap. The files of a volume that does not say which file is
/// which share one number: two of them can be one file by two paths, and none of
/// them is shown as the spare of another.
fn numbered(reads: Vec<Read>) -> Vec<(Read, u32)> {
    let mut known: HashMap<(u64, Option<u64>), u32> = HashMap::new();
    let mut next = 0;
    reads
        .into_iter()
        .map(|read| {
            let mut new = || {
                next += 1;
                next - 1
            };
            let file = match read.facts.dev {
                Some(dev) => *known.entry((dev, read.facts.ino)).or_insert_with(new),
                None => new(),
            };
            (read, file)
        })
        .collect()
}

impl Hasher<'_> {
    /// A line in the log for a file that is in no group. `Err` ends the job.
    fn failed(&self, e: Error, path: &Text) -> Result<()> {
        if e.code == Code::Cancelled {
            return Err(e);
        }
        if e.code == Code::NotFound || e.leads_away() {
            self.job.log_error(LogKind::LeftOut, &e, path);
            self.job.update(|c| c.skipped += 1);
        } else {
            self.job.log_error(LogKind::Error, &e, path);
            self.job.update(|c| c.errors += 1);
        }
        Ok(())
    }

    /// Opens the file of the row, when it is still what `was` says.
    fn open(&mut self, row: u32, side: usize, was: &Side) -> Result<Box<dyn Reader>> {
        let (steps, name) = {
            let data = self.out.data();
            let node = &data.nodes[row as usize];
            (data.steps(node.parent, side, |_| None), node.name().clone())
        };
        let way = &mut self.ways[side];
        way.go(&steps, &self.ctl).map_err(|(_, e)| e)?;
        let dir = way.here();
        let reader = dir.open_read(&name, false, &self.ctl)?;
        if !was.is_still(&Side::of(was.flags, reader.stat().as_ref(), dir.in_archive())) {
            return Err(changed(&dir.child_path(&name), "it is not what was found"));
        }
        Ok(reader)
    }

    fn text_of(&self, row: u32, side: usize) -> Text {
        self.out.data().place(row, side).map(|loc| loc.to_text()).unwrap_or_default()
    }

    /// The sum of a file and its facts. None: it is in no group.
    fn sum(&mut self, row: u32, side: usize, size: u64) -> Result<Option<([u8; 32], Side)>> {
        self.job.checkpoint()?;
        let path = self.text_of(row, side);
        self.job.update(|c| c.current = path.clone());
        self.job.seam("file", &path);
        let done = (|| {
            let was = self.out.data().nodes[row as usize].sides[side].clone().unwrap_or_default();
            let mut reader = self.open(row, side, &was)?;
            let before = reader.stat();
            let (sum, len) = content::digest(self.job, &mut *reader, &path, self.out.rules.chunk)?;
            if len != size || !content::is_unchanged(before.as_ref(), reader.stat().as_ref()) {
                return Err(changed(&path, "it changed while it was read"));
            }
            Ok((sum, Side::of(was.flags, before.as_ref(), self.ways[side].here().in_archive())))
        })();
        match done {
            // (what an archive tells of a member has no more than the walk)
            Ok((sum, facts)) => Ok(Some((sum, Side { size: Some(size), ..facts }))),
            Err(e) => self.failed(e, &path).map(|()| None),
        }
    }

    /// The files of a group that hold the bytes of its first one.
    fn proved(&mut self, group: Vec<(Read, u32)>) -> Result<Vec<(Read, u32)>> {
        let mut out: Vec<(Read, u32)> = Vec::with_capacity(group.len());
        // what became of each file, by its number
        let mut told: HashMap<u32, Option<u32>> = HashMap::new();
        let mut next = 0;
        for (read, file) in group {
            let number = match told.get(&file) {
                Some(number) => *number,
                None if out.is_empty() => Some(0),
                None => {
                    let first = &out[0].0;
                    let (first_row, first_side, first_facts) = (first.row, first.side, first.facts.clone());
                    let paths = [self.text_of(first_row, first_side), self.text_of(read.row, read.side)];
                    let same = (|| {
                        let mut a = self.open(first_row, first_side, &first_facts).map_err(|e| (0, e))?;
                        let mut b = self.open(read.row, read.side, &read.facts).map_err(|e| (1, e))?;
                        content::same_bytes(self.job, [&mut *a, &mut *b], &paths, self.out.rules.chunk)
                    })();
                    match same {
                        Ok(true) => {
                            next += 1;
                            Some(next)
                        }
                        Ok(false) => None,
                        Err((side, e)) => {
                            self.failed(e, &paths[side])?;
                            None
                        }
                    }
                }
            };
            told.insert(file, number);
            if let Some(number) = number {
                out.push((read, number));
            }
        }
        Ok(out)
    }
}

//! The table of mounts, and which mount a place is in (Unix).
//!
//! Three rules of the engine are about mounts: a search does not go into one
//! of another machine (`find.rs`), a link does not lead into one without its
//! pair (`local/follow_unix.rs`), and a job that removes does not take one
//! along (`ops.rs`). All three ask here.
//!
//! By a path. The table (`/proc/self/mountinfo`, proc(5)) has a line for each
//! mount: its number, the number of the mount it lies on, and its true path.
//! Which mount a path leads into is found as the kernel finds it, from the
//! root down: at each point the mount that lies on the one the path is in,
//! then the one that lies on that, until nothing lies on top. So the order of
//! the lines says nothing, a mount that was moved on top of another counts,
//! and one that is covered (by another at its point, or by one at a folder
//! above it) does not. Nothing is asked of a mount for that.
//!
//! By what is open. A path says where a name leads now, and the table what
//! was mounted when it was read. So a folder or a file that was opened on
//! another device than the folder it is in is asked for the number of its
//! mount (`mnt_id` in `/proc/self/fdinfo`), and the line with that number
//! says what it is ([`Mounts::crossed`]). A mount that is held open keeps its
//! number, and the table is as it is now, so the answer is about this folder
//! and no other. One without a line is not known. Where the system does not
//! tell the number the device decides. A part of a file system with a device
//! number of its own (a subvolume of btrfs) has the number of its mount, and
//! is no other mount.
//!
//! As it is now. The kernel tells, through the open table, whether a mount
//! came or went since it was read (poll(2); proc(5), "/proc/pid/mounts").
//! That is asked before every answer, and costs one call when nothing
//! changed. Between an answer and the use of a name there is a moment left;
//! a folder that is opened is judged after it was opened, and before
//! anything in it is listed or read.
//!
//! No table. Linux has one, with a line for the root at the least. When it
//! cannot be read, or is empty, what is mounted where is not known
//! ([`Mounts::is_blind`]): there may be a mount of another machine anywhere.
//! A link then leads to the disk it is on and to the one of the root, and
//! elsewhere with its pair only; a search and a job that removes stay on the
//! device they are on; a place is `unknown`. A program that runs in a root
//! of its own (chroot(2)) in which nothing is mounted sees an empty table,
//! too. macOS and the BSDs have no such file. No mount is known there, a link
//! and a search go as ever, and a job that removes stays on its device.
//! Without a table that job also looks through a folder before it renames it
//! or puts it into the trash (`ops.rs`, "Mounts of another machine").

use std::collections::HashMap;
#[cfg(any(target_os = "linux", target_os = "android"))]
use std::fs::File;
use std::sync::{Arc, Mutex};

use crate::events::lock;
use crate::provider::{reason, Dir};
#[cfg(unix)]
use crate::roots;
use crate::text::Text;

/// What a mount is that a search does not go into.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[cfg_attr(not(unix), allow(dead_code))]
pub(crate) enum Apart {
    /// It is a place of the search itself.
    Own,
    /// Another machine, and why it counts as one (`provider::reason`).
    Away(&'static str),
    /// Tables of the kernel (`/proc`, `/sys`).
    Kernel,
}

/// One line of the table.
#[derive(Clone, Debug)]
pub(crate) struct Line {
    pub id: u64,
    /// The mount it lies on.
    pub parent: u64,
    /// As `Stat::dev`.
    pub dev: u64,
    pub point: Text,
    pub what: Option<Apart>,
}

/// A mount of another machine a place is in.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Far {
    pub point: Text,
    pub why: &'static str,
}

/// Where a walk came to: see `Mounts::crossed`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum Into {
    /// It is where it was.
    Same,
    /// Into another mount.
    Mount(Option<Apart>),
    /// Into one that is not in the table, or the table cannot be read.
    Unknown,
    /// To another device, on a system without a table.
    Device,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Known {
    Read,
    /// There should be a table (module text, "No table").
    Unreadable,
    /// The system has none.
    Nowhere,
}

/// The table, with the drives a search goes into by themselves.
pub(crate) struct Mounts {
    known: Known,
    lines: Vec<Line>,
    /// The lines at each point, and the lengths the points have, short ones
    /// first.
    at: HashMap<Vec<u8>, Vec<usize>>,
    lengths: Vec<usize>,
    /// The places of the search itself. Each drive is one of its own.
    own: Vec<Text>,
    /// Another number each time the table was read again.
    stamp: u64,
    /// The file it was read from.
    #[cfg(any(target_os = "linux", target_os = "android"))]
    file: Option<File>,
    #[cfg(all(test, unix))]
    seen: u64,
}

// (Windows asks by a path nowhere)
#[cfg_attr(not(unix), allow(dead_code))]
impl Mounts {
    /// The table as it is now.
    pub fn read() -> Mounts {
        #[cfg(all(test, unix))]
        let seen = roots::lines::count();
        #[cfg(unix)]
        let (lines, _file) = roots::read_mounts().unzip();
        #[cfg(not(unix))]
        let lines: Option<Vec<Line>> = None;
        let linux = cfg!(any(target_os = "linux", target_os = "android"));
        let known = match &lines {
            Some(lines) if !lines.is_empty() => Known::Read,
            _ if linux => Known::Unreadable,
            _ => Known::Nowhere,
        };
        let mut mounts = Mounts::of(lines.unwrap_or_default());
        mounts.known = known;
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            mounts.file = _file;
        }
        #[cfg(all(test, unix))]
        {
            mounts.seen = seen;
        }
        mounts
    }

    pub(crate) fn of(lines: Vec<Line>) -> Mounts {
        let mut at: HashMap<Vec<u8>, Vec<usize>> = HashMap::new();
        for (i, line) in lines.iter().enumerate() {
            at.entry(line.point.as_bytes().to_vec()).or_default().push(i);
        }
        let mut lengths: Vec<usize> = at.keys().map(Vec::len).collect();
        lengths.sort_unstable();
        lengths.dedup();
        Mounts {
            known: Known::Read,
            lines,
            at,
            lengths,
            own: Vec::new(),
            stamp: 0,
            #[cfg(any(target_os = "linux", target_os = "android"))]
            file: None,
            #[cfg(all(test, unix))]
            seen: 0,
        }
    }

    pub fn with(mut self, own: Vec<Text>) -> Mounts {
        self.own = own;
        self
    }

    /// Reads the table again when something was mounted or unmounted since.
    pub fn refresh(&mut self) {
        if self.changed() {
            let (own, stamp) = (std::mem::take(&mut self.own), self.stamp);
            *self = Mounts::read().with(own);
            self.stamp = stamp + 1;
        }
    }

    fn changed(&self) -> bool {
        #[cfg(all(test, unix))]
        if self.seen != roots::lines::count() {
            return true;
        }
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            // (none: it could not be opened, and perhaps can be now)
            !self.file.as_ref().is_some_and(crate::sys::unix::mounts_unchanged)
        }
        #[cfg(not(any(target_os = "linux", target_os = "android")))]
        false
    }

    /// Changes when the table was read again: what was found by it before
    /// may be another now.
    pub fn stamp(&self) -> u64 {
        self.stamp
    }

    /// See the module text, "No table".
    pub fn is_blind(&self) -> bool {
        self.known == Known::Unreadable
    }

    /// Was there a table to read? False also on a system that has none.
    pub fn has_table(&self) -> bool {
        self.known == Known::Read
    }

    /// May there be a mount of another machine?
    pub fn any_away(&self) -> bool {
        self.is_blind() || self.lines.iter().any(|line| matches!(line.what, Some(Apart::Away(_))))
    }

    /// Does the line `i` lie on the line `on`? None: on nothing that has a
    /// line.
    fn lies_on(&self, i: usize, on: Option<usize>) -> bool {
        let line = &self.lines[i];
        match on {
            Some(on) => i != on && line.parent == self.lines[on].id,
            None => !self.lines.iter().any(|other| other.id == line.parent && other.id != line.id),
        }
    }

    /// The mounts the true path `path` goes through, the outermost first; the
    /// last is the one it leads into.
    fn way(&self, path: &Text) -> Vec<usize> {
        let path = path.as_bytes();
        let mut way: Vec<usize> = Vec::new();
        for &len in &self.lengths {
            if len > path.len() {
                break;
            }
            if len != path.len() && len != 1 && path[len] != b'/' {
                continue;
            }
            let Some(here) = self.at.get(&path[..len]) else { continue };
            // (one round for each mount at this point)
            for _ in here {
                let on = way.last().copied();
                // One mount can lie on another at one point. (A kernel before
                // 4.11 can have two there: then the one of another machine.)
                let away = |i: usize| matches!(self.lines[i].what, Some(Apart::Away(_)));
                let Some(next) = here.iter().copied().filter(|&i| !way.contains(&i) && self.lies_on(i, on)).max_by_key(|&i| (away(i), i)) else { break };
                way.push(next);
            }
        }
        way
    }

    /// The number of the mount `path` leads into.
    #[cfg(all(test, unix))]
    pub fn under(&self, path: &Text) -> Option<u64> {
        self.way(path).last().map(|&i| self.lines[i].id)
    }

    /// Is there a mount at `path`? `path` is a true path, here and below.
    pub fn knows(&self, path: &Text) -> bool {
        self.way(path).last().is_some_and(|&i| self.lines[i].point == *path)
    }

    /// The names of the folder `path` at which something is mounted, whatever
    /// it is. `path` is a true path.
    pub fn names_in(&self, path: &Text) -> Vec<Text> {
        let above = path.as_bytes();
        let above = above.strip_suffix(b"/").unwrap_or(above);
        let name = |line: &Line| {
            let name = line.point.as_bytes().strip_prefix(above)?.strip_prefix(b"/")?;
            if name.is_empty() || name.contains(&b'/') || !self.knows(&line.point) {
                return None;
            }
            Text::from_generalized(name)
        };
        self.lines.iter().filter_map(name).collect()
    }

    /// What is done about a mount at `path`.
    pub fn at(&self, path: &Text) -> Option<Apart> {
        if self.own.contains(path) {
            return Some(Apart::Own);
        }
        self.way(path).last().map(|&i| &self.lines[i]).filter(|line| line.point == *path)?.what
    }

    /// The mount of another machine that `path` leads into, if it is one.
    pub fn far(&self, path: &Text) -> Option<Far> {
        self.way(path).last().and_then(|&i| self.lines[i].far())
    }

    /// Why `path` counts as a place of another machine: the way to it goes
    /// through one, also when a mount of this machine lies in that one. A
    /// question to such a path asks the other machine first. One that is
    /// covered at its own point is not asked: the way goes on in the mount on
    /// top of it.
    pub fn why(&self, path: &Text) -> Option<&'static str> {
        if self.is_blind() {
            return Some(reason::UNKNOWN);
        }
        let way = self.way(path);
        let covered = |at: usize| way.get(at + 1).is_some_and(|&next| self.lines[next].point == self.lines[way[at]].point);
        (0..way.len()).rev().filter(|&at| !covered(at)).find_map(|at| self.lines[way[at]].far()).map(|far| far.why)
    }

    /// The mounts of another machine below the folder `path`, by their paths,
    /// also what is covered there now. One at `path` itself is not among them.
    pub fn away_below(&self, path: &Text) -> Vec<Text> {
        let above = path.as_bytes();
        let above = above.strip_suffix(b"/").unwrap_or(above);
        let below = |point: &Text| point.as_bytes().strip_prefix(above).is_some_and(|rest| rest.len() > 1 && rest[0] == b'/');
        let mut found: Vec<Text> = self.lines.iter().filter(|line| line.far().is_some() && below(&line.point)).map(|line| line.point.clone()).collect();
        found.sort_by(|a, b| a.as_bytes().cmp(b.as_bytes()));
        found.dedup();
        found
    }

    /// Is `path` in a table of the kernel?
    pub fn in_kernel(&self, path: &Text) -> bool {
        self.way(path).last().is_some_and(|&i| self.lines[i].what == Some(Apart::Kernel))
    }

    /// Is what lies on the device `dev` made by the kernel?
    #[cfg(target_os = "linux")]
    pub fn is_kernel(&self, dev: Option<u64>) -> bool {
        self.lines.iter().any(|line| Some(line.dev) == dev && line.what == Some(Apart::Kernel))
    }

    /// The line of what is open: `id` the number of its mount, `dev` its
    /// device.
    fn line_of(&self, id: Option<u64>, dev: Option<u64>) -> Option<&Line> {
        if id.is_some() {
            return self.lines.iter().find(|line| Some(line.id) == id);
        }
        // one device is one file system, wherever it is mounted
        let mut same = self.lines.iter().filter(|line| Some(line.dev) == dev);
        same.clone().find(|line| line.far().is_some()).or_else(|| same.next())
    }

    /// The mount of another machine that something is in that was come to by
    /// `path` and is held: `dev` is its device, and `id` tells the number of
    /// its mount. When the mount the path leads into has that device, that is
    /// the answer; else the number says it. The error: it is not known.
    pub fn held(&self, path: &Text, dev: Option<u64>, id: impl FnOnce() -> Option<u64>) -> Result<Option<Far>, ()> {
        match self.known {
            Known::Unreadable => return Err(()),
            Known::Nowhere => return Ok(None),
            Known::Read => {}
        }
        if let Some(line) = self.way(path).last().map(|&i| &self.lines[i]).filter(|line| Some(line.dev) == dev) {
            return Ok(line.far());
        }
        self.line_of(id(), dev).map(Line::far).ok_or(())
    }

    /// A walk in the open folder `from`, whose device is `dev`, came to an
    /// entry of it on the device `to`, and `id` tells the number of the
    /// entry's mount: where is it now? The table is asked only when the
    /// device is another.
    pub fn crossed(&mut self, from: &dyn Dir, dev: Option<u64>, to: Option<u64>, id: impl FnOnce() -> Option<u64>) -> Into {
        if dev.is_some() && dev == to {
            return Into::Same;
        }
        if self.known == Known::Nowhere {
            return Into::Device;
        }
        let id = id();
        if id.is_some() && id == from.mount_id(None) {
            return Into::Same;
        }
        self.refresh();
        match self.line_of(id, to) {
            Some(line) => Into::Mount(if self.own.contains(&line.point) { Some(Apart::Own) } else { line.what }),
            None => Into::Unknown,
        }
    }
}

impl Line {
    fn far(&self) -> Option<Far> {
        match self.what {
            Some(Apart::Away(why)) => Some(Far { point: self.point.clone(), why }),
            _ => None,
        }
    }
}

/// The table for several that work together: read when it is first asked for,
/// and always as it is now.
#[derive(Clone, Default)]
#[cfg_attr(not(unix), allow(dead_code))]
pub(crate) struct Table(Arc<Mutex<Option<Mounts>>>);

#[cfg_attr(not(unix), allow(dead_code))]
impl Table {
    pub fn now<R>(&self, ask: impl FnOnce(&mut Mounts) -> R) -> R {
        let mut held = lock(&self.0);
        let mounts = held.get_or_insert_with(Mounts::read);
        mounts.refresh();
        ask(mounts)
    }
}

#[cfg(test)]
mod tests;

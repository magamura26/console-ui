//! Find files: the job of kind `find`.
//!
//! The scope is the job's sources: a folder is searched with everything
//! below it, a file is looked at itself (a list of marked items, the folders
//! of both panels, any list of locations), `tmp:1` is everything in that
//! temp panel. With `roots` it is every drive of this machine instead
//! (`roots::searched`); a network drive is not among them, and nothing is
//! asked about it.
//!
//! Options (`Query`, read by `set`):
//!
//! ```text
//! mask          a Far mask with exclusions, for the names; case does not
//!               count. Without it: every name.
//! contains      what the file must hold; without it only the names count
//! search        "plain" (default), "regex", "hex" (pairs of hex digits;
//!               spaces, commas, colons and 0x between them do not count)
//! case, words   upper and lower case differ; whole words only (both off)
//! encoding      "auto" (default: UTF-16 by its mark, else UTF-8), "utf-8",
//!               "latin-1", "cp1250", "cp437", "utf-16-le", "utf-16-be"
//! skip_binary   leave out files with a NUL among their first bytes (off)
//! every_line    a result for every line that matches (every place, for
//!               hex), not only for the first of each file (off)
//! size_min, size_max, mtime_min_ns, mtime_max_ns, attrs_set, attrs_clear,
//! mode_set, mode_clear, flags_set, flags_clear       see `filter.rs`
//! folders       folders are results too (on); never with `contains` or a
//!               size
//! depth         folder levels below each source; 0: its own entries only
//! follow_links  go on behind links (off)
//! away          links that lead away from this machine and may be passed,
//!               pairs (location, text), as for every job (`allow.rs`)
//! roots         the drives of this machine, and no sources
//! max_results   results that are kept (`jobs::RESULT_KEEP`, at most
//!               `MAX_KEPT`)
//! chunk         bytes read at a time (as for every job)
//! ```
//!
//! A result is `(location, flags, size, mtime_ns, line, offset, text, at,
//! length)`: the entry as a listing has it (size None for a folder and a
//! link), and for `contains` the place (`scan::Hit`). The first
//! `max_results` are kept, in the order they are found; `Summary::found`
//! counts all. The counters: `files_done` is the number of entries looked
//! at, `bytes_done` the bytes read, `current` the folder or file in hand.
//!
//! What a search does not do. It asks no question: what cannot be read is a
//! line in the log and the search goes on (`errors` = `cancel` ends it with
//! the first error instead). It changes nothing. It reads no file as a
//! whole, and holds the entries of a folder only where it has to come back
//! to them: its folders, its links when they are followed, and its files
//! that match so far when their content counts.
//!
//! Links. A link is an entry with a name. Without `follow_links` it is
//! compared as itself and never followed; every folder is entered from the
//! open folder it is in and as a folder, so one that is swapped for a link
//! during the search is not entered either. With `follow_links` a link
//! counts as what it leads to, unless it leads away from this machine and is
//! not among the pairs of `away`: it is then not entered, nothing is asked of
//! the place, and the log has the line `network-link` (left out) with the
//! link and its text. A folder that was searched already is
//! not searched again behind a link (the note `searched`), which also ends
//! links that go in a circle. The links in an archive are never followed.
//!
//! Mounts. A search does not go into a mount of another machine it meets
//! below a source (`network-link`, left out, with the reason): nobody named
//! that place. A file that is such a mount is not read. A source that is one,
//! or is in one, is entered as named. The tables of the kernel (`/proc`,
//! `/sys`) are passed without a word unless a source names them, and with
//! `roots` so is each drive below another, which is searched as itself; the
//! same goes for a link that leads to one of these.
//!
//! What is mounted where is asked twice (`mounts.rs`). Before an entry is
//! opened, of the table of mounts, which has true paths. So the folder that
//! is held open is asked for the path the system has for it, and that path
//! with the name of the entry is looked up: the path as it is spelled may
//! have a link in it, and says nothing. Nothing is asked of the mount for
//! that. The table is as it is at that moment, however long ago the folder
//! was listed. When the system does not tell the path (one longer than any it
//! gives) and there is a mount of another machine, no folder below is entered
//! (`network-link`, the reason `unknown`).
//!
//! After it was opened, a folder or a file that is on another device than the
//! folder it is in is asked which mount it is in, and that mount decides: it
//! may have come since the look at the table. One of another machine is let
//! go, and so is one the table does not have (`unknown`), before anything in
//! it is listed or read. The listing of the folder above asks every entry for
//! its facts (`lstat`), a mount point like any other: that question, and an
//! open in the moment a mount is made, are what a search asks of a mount it
//! does not go into.
//!
//! Where a system that should have a table does not give it, a search stays on
//! the device of each source: a folder or a file on another one is left out
//! with the reason `unknown`. On a system that has no such table (macOS, the
//! BSDs) a search goes into every mount.
//!
//! A source that is, or is behind, a link that leads away is left out in the
//! same way when the link is not among those pairs.
//!
//! Log lines: `not-found` (left out) for a file or a folder that went away
//! during the search, `network-link` (left out), `searched` (a note),
//! `limit` (an error) for a folder more than `ops::MAX_DEPTH` deep, and the
//! code of any other failure (an error).

use std::collections::{HashMap, HashSet};

use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::events::Value;
use crate::filter::Filter;
use crate::jobs::{Job, LogKind, RESULT_KEEP};
use crate::local::LocalProvider;
use crate::location::{Location, LOCAL};
use crate::mask::Mask;
use crate::ops::{OnError, MAX_DEPTH, NETWORK_LINK};
use crate::pattern;
use crate::provider::{self, reason, Control, Dir, Entry, Provider, DIR, LINK, SPECIAL};
use crate::mounts::{Apart, Into, Mounts};
use crate::roots;
use crate::temp;
use crate::text::Text;

pub mod codepages;
pub mod scan;

use scan::{Encoding, Hit, Needle, Next, Scanner};

/// The note about a folder that was searched before.
pub const SEARCHED: &str = "searched";
/// The most results `max_results` can ask for.
pub const MAX_KEPT: usize = 100_000;
/// Entries between two looks whether the job was stopped or paused, and
/// two chances for a progress event.
const LOOK_EVERY: u64 = 256;

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Search {
    #[default]
    Plain,
    Regex,
    Hex,
}

/// The options of a search (see the module text).
#[derive(Clone, Debug)]
pub struct Query {
    pub mask: Option<Text>,
    pub contains: Option<Text>,
    pub search: Search,
    pub case: bool,
    pub words: bool,
    pub encoding: Encoding,
    pub skip_binary: bool,
    pub every_line: bool,
    pub filter: Filter,
    pub folders: bool,
    pub depth: Option<u32>,
    pub roots: bool,
    pub max_results: usize,
}

impl Default for Query {
    fn default() -> Query {
        Query {
            mask: None,
            contains: None,
            search: Search::Plain,
            case: false,
            words: false,
            encoding: Encoding::Auto,
            skip_binary: false,
            every_line: false,
            filter: Filter::default(),
            folders: true,
            depth: None,
            roots: false,
            max_results: RESULT_KEEP,
        }
    }
}

impl Query {
    /// Reads one option. None: it is no option of a search. `Some(false)`:
    /// it is, and the value is none for it. The bits of attributes and
    /// modes are options of every job (`ops::Options`) and come from there.
    pub fn set(&mut self, key: &str, value: &Value) -> Option<bool> {
        fn put<T>(to: &mut T, value: Option<T>) -> bool {
            match value {
                Some(v) => {
                    *to = v;
                    true
                }
                None => false,
            }
        }
        let flag = match value {
            Value::Bool(b) => Some(*b),
            _ => None,
        };
        let text = match value {
            Value::Text(t) => Some(t.clone()),
            _ => None,
        };
        let word = text.as_ref().and_then(|t| t.to_str().map(str::to_string)).unwrap_or_default();
        let int = match value {
            Value::Int(i) => Some(*i),
            _ => None,
        };
        let bits = || int.and_then(|i| u32::try_from(i).ok());
        Some(match key {
            "mask" => put(&mut self.mask, text.map(Some)),
            "contains" => put(&mut self.contains, text.map(Some)),
            "search" => put(
                &mut self.search,
                match word.as_str() {
                    "plain" => Some(Search::Plain),
                    "regex" => Some(Search::Regex),
                    "hex" => Some(Search::Hex),
                    _ => None,
                },
            ),
            "case" => put(&mut self.case, flag),
            "words" => put(&mut self.words, flag),
            "encoding" => put(&mut self.encoding, Encoding::parse(&word)),
            "skip_binary" => put(&mut self.skip_binary, flag),
            "every_line" => put(&mut self.every_line, flag),
            "size_min" | "size_max" | "mtime_min_ns" | "mtime_max_ns" | "flags_set" | "flags_clear" => return self.filter.set(key, value),
            "folders" => put(&mut self.folders, flag),
            "depth" => put(&mut self.depth, bits().map(Some)),
            "roots" => put(&mut self.roots, flag),
            "max_results" => put(&mut self.max_results, int.and_then(|i| usize::try_from(i).ok()).filter(|n| (1..=MAX_KEPT).contains(n))),
            _ => return None,
        })
    }

    /// What the files must hold, compiled. None: nothing.
    pub fn needle(&self) -> Result<Option<Needle>> {
        let Some(text) = &self.contains else { return Ok(None) };
        if text.is_empty() {
            return Ok(None);
        }
        let Some(text) = text.to_str() else {
            return Err(pattern::invalid(None, "half a character"));
        };
        let rules = pattern::Rules { case: self.case, word: self.words, lines: true };
        Ok(Some(match self.search {
            Search::Plain => {
                if let Some(at) = text.chars().position(|c| c == '\n' || c == '\r') {
                    return Err(pattern::invalid(Some(at), "a line break: a text is looked for in one line"));
                }
                Needle::Text(pattern::plain(text, rules)?)
            }
            Search::Regex => Needle::Text(pattern::compile(text, rules)?),
            Search::Hex => {
                let bytes = hex_bytes(text)?;
                let n = bytes.len();
                Needle::Bytes(pattern::bytes(&bytes)?, n)
            }
        }))
    }
}

/// The most bytes a search for hex bytes takes.
const MAX_HEX: usize = 4096;

/// The bytes of `de ad BE EF`, `deadbeef`, `0xde, 0xad`, `de:ad`.
fn hex_bytes(text: &str) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    let mut half: Option<(usize, u32)> = None;
    let mut chars = text.chars().enumerate().peekable();
    while let Some((at, c)) = chars.next() {
        if c.is_whitespace() || c == ',' || c == ':' {
            continue;
        }
        if c == '0' && half.is_none() && matches!(chars.peek(), Some((_, 'x' | 'X'))) {
            chars.next();
            continue;
        }
        let Some(digit) = c.to_digit(16) else {
            return Err(pattern::invalid(Some(at), "no hex digit"));
        };
        match half.take() {
            None => half = Some((at, digit)),
            Some((_, high)) => out.push((high * 16 + digit) as u8),
        }
        if out.len() > MAX_HEX {
            return Err(Error::new(Code::Other(pattern::PATTERN_TOO_LARGE)).with_detail(format!("more than {MAX_HEX} bytes")));
        }
    }
    match half {
        Some((at, _)) => Err(pattern::invalid(Some(at), "half a byte")),
        None if out.is_empty() => Err(pattern::invalid(None, "no bytes")),
        None => Ok(out),
    }
}

/// What a caller is told before the job starts: an option that is wrong.
/// Asks no file system, so a form can call it at every key.
pub fn check(query: &Query) -> Result<()> {
    if let Some(mask) = &query.mask {
        Mask::parse(mask, false)?;
    }
    query.needle().map(drop)
}

/// A folder's entry that is dealt with after the listing.
struct Later {
    entry: Entry,
    /// The entry itself is a result, as far as its name and facts go.
    fits: bool,
}

/// Where the folder in hand is, for the table of mounts.
pub(crate) struct At {
    /// Its true path, where the system tells it.
    path: Option<Text>,
    dev: Option<u64>,
}

impl At {
    pub(crate) fn of(dir: &dyn Dir) -> At {
        At { path: dir.true_path(), dev: dir.identity().map(|id| id.0) }
    }

    /// What the entry `entry` of this folder, no link, is as a mount point, by
    /// the table.
    pub(crate) fn apart(&self, mounts: &mut Mounts, entry: &Entry) -> Option<Apart> {
        mounts.refresh();
        if mounts.is_blind() {
            // (what it is on is seen when it is open)
            return None;
        }
        let Some(folder) = &self.path else {
            // (a file of the folder's own file system is no mount)
            let dev = entry.stat.as_ref().and_then(|s| s.dev);
            let other = dev.is_some() && self.dev.is_some() && dev != self.dev;
            return (mounts.any_away() && (other || entry.is_dir())).then_some(Apart::Away(reason::UNKNOWN));
        };
        mounts.at(&LocalProvider.join(folder, &entry.name))
    }

    /// The names in this folder at which something is mounted, by the table;
    /// None where there is no table that tells.
    pub(crate) fn mounted(&self, mounts: &mut Mounts) -> Option<Vec<Text>> {
        mounts.refresh();
        self.path.as_ref().filter(|_| mounts.has_table()).map(|path| mounts.names_in(path))
    }

    /// Is the entry on another device than this folder?
    pub(crate) fn is_other_device(&self, entry: &Entry) -> bool {
        let dev = entry.stat.as_ref().and_then(|s| s.dev);
        dev.is_some() && self.dev.is_some() && dev != self.dev
    }

    /// What an entry of this folder `dir`, no link, is that was opened, is on
    /// the device `dev`, and has the mount that `id` tells.
    pub(crate) fn opened(&self, mounts: &mut Mounts, dir: &dyn Dir, dev: Option<u64>, id: impl FnOnce() -> Option<u64>) -> Option<Apart> {
        match mounts.crossed(dir, self.dev, dev, id) {
            Into::Same | Into::Device => None,
            Into::Mount(what) => what,
            Into::Unknown => Some(Apart::Away(reason::UNKNOWN)),
        }
    }

    /// What the folder `sub` is that a followed link in this one led to, as
    /// far as a walk passes it without a word: tables of the kernel, or a
    /// place that is gone through as itself. (A link that leads to another
    /// machine was passed with its pair, or was not passed.)
    pub(crate) fn followed(&self, mounts: &mut Mounts, sub: &dyn Dir) -> Option<Apart> {
        let to = sub.true_path()?;
        mounts.refresh();
        let kernel = mounts.in_kernel(&to) && !self.path.as_ref().is_some_and(|from| mounts.in_kernel(from));
        if kernel { Some(Apart::Kernel) } else { mounts.at(&to).filter(|what| *what == Apart::Own) }
    }
}

/// The error for a mount of another machine a search does not go into.
pub(crate) fn not_searched(why: &'static str) -> Error {
    Error::new(Code::Other(NETWORK_LINK)).with_detail("a mount of another machine is not searched").with_reason(why)
}

struct Finder<'a> {
    job: &'a Job,
    ctl: Control,
    q: &'a Query,
    follow: bool,
    mask: Option<Mask>,
    filter: Filter,
    /// The scheme of the scope in hand.
    scheme: String,
    scanner: Option<Scanner<'a>>,
    buf: Vec<u8>,
    /// The folders that were searched, with the levels that were left below
    /// each. Empty when no folder can come twice.
    seen: HashMap<(u64, u64), u32>,
    twice: bool,
    /// Mount points that are not entered (Unix; see "Mounts").
    mounts: Mounts,
    looked: u64,
}

/// Runs the job on the calling thread (the job's own).
pub(crate) fn run(job: &Job) -> Result<()> {
    let options = &job.spec.options;
    let q = &options.find;
    let needle = q.needle()?;
    let (places, mounts) = if q.roots {
        let all = roots::searched();
        (all.places, all.mounts)
    } else {
        (job.spec.sources.clone(), Mounts::read())
    };
    let mut scope: Vec<Location> = Vec::new();
    let mut known = HashSet::new();
    for loc in places {
        if known.insert(loc.to_text()) {
            scope.push(loc);
        }
    }
    drop(known);
    let filter = Filter {
        attrs_set: options.attrs_set,
        attrs_clear: options.attrs_clear,
        mode_set: options.mode_set,
        mode_clear: options.mode_clear,
        ..q.filter.clone()
    };
    let mut finder = Finder {
        job,
        ctl: job.ctl.clone(),
        q,
        follow: options.follow_links,
        mask: q.mask.as_ref().map(|m| Mask::parse(m, false)).transpose()?,
        filter,
        scheme: String::new(),
        scanner: needle.as_ref().map(|n| Scanner::new(n, q.encoding, q.every_line)),
        buf: vec![0; if needle.is_some() { options.chunk } else { 0 }],
        seen: HashMap::new(),
        twice: options.follow_links || scope.len() > 1,
        mounts,
        looked: 0,
    };
    for loc in &scope {
        job.checkpoint()?;
        finder.scope(loc, &options.away)?;
    }
    Ok(())
}

impl Finder<'_> {
    /// What to do about a failed call: a line in the log, or the end of the
    /// job (see the module text).
    fn failed(&mut self, e: Error, path: &Text) -> Result<()> {
        if e.code == Code::Cancelled {
            return Err(e);
        }
        if e.code == Code::NotFound || e.leads_away() {
            self.job.log_error(LogKind::LeftOut, &e, path);
            self.job.update(|c| c.skipped += 1);
            return Ok(());
        }
        if self.job.spec.options.errors == OnError::Cancel {
            return Err(Error { path: Some(path.clone()), ..e });
        }
        self.job.log(LogKind::Error, e.code.as_str(), path, e.errno, e.detail.as_deref());
        self.job.update(|c| c.errors += 1);
        Ok(())
    }

    fn text_of(&self, dir: &dyn Dir, name: &Text) -> Text {
        Location { scheme: self.scheme.clone(), path: dir.child_path(name) }.to_text()
    }

    /// One place of the scope. `away`: the links that may lead away.
    fn scope(&mut self, loc: &Location, away: &Allowed) -> Result<()> {
        let shared = self.job.shared().clone();
        if loc.scheme == temp::SCHEME {
            // a panel, or a row of one: the real places
            let items = match temp::real_places(&shared, loc, away) {
                Ok(items) => items,
                Err(e) => return self.failed(e, &loc.to_text()),
            };
            self.twice |= items.len() > 1;
            for item in items {
                self.job.checkpoint()?;
                match item {
                    Ok((real, away)) => self.scope(&real, &away)?,
                    Err(e) => {
                        let about = e.path.clone().unwrap_or_else(|| loc.to_text());
                        self.failed(e, &about)?;
                    }
                }
            }
            return Ok(());
        }
        let text = loc.to_text();
        self.scheme = loc.scheme.clone();
        self.job.update(|c| c.current = text.clone());
        let ctl = self.ctl.clone();
        let opened = (|| {
            let (provider, path) = shared.resolve(loc)?;
            // (a link on the way that leads away needs its pair)
            match provider::open_dir_checked(&provider, &path, away, &ctl) {
                Ok(dir) => Ok((dir, None)),
                Err(e) if e.code == Code::NotADirectory => {
                    let Some(parent) = loc.parent().filter(|_| !loc.is_root()) else { return Err(e) };
                    let (provider, path) = shared.resolve(&parent)?;
                    let dir = provider::open_dir_checked(&provider, &path, away, &ctl)?;
                    // the user named the file: through a link, too
                    let entry = dir.stat(&loc.name(), true, &ctl)?;
                    Ok((dir, Some(entry)))
                }
                Err(e) => Err(e),
            }
        })();
        match opened {
            Err(e) => self.failed(e, &text),
            Ok((dir, None)) => self.folder(&*dir, 0),
            Ok((dir, Some(entry))) => {
                self.count(1);
                if self.fits(&*dir, &entry) {
                    self.file(&*dir, &entry, true, None)?;
                }
                Ok(())
            }
        }
    }

    fn count(&mut self, entries: u64) {
        self.job.update(|c| c.files_done += entries);
    }

    /// Does the entry have a name and facts that are asked for?
    fn fits(&self, dir: &dyn Dir, e: &Entry) -> bool {
        if self.mask.as_ref().is_some_and(|m| !m.matches(&e.name)) {
            return false;
        }
        let odd = e.flags & (DIR | SPECIAL) != 0;
        if (e.is_dir() && !e.is_link() && !self.q.folders) || (odd && self.scanner.is_some()) {
            return false;
        }
        if self.filter.needs_stat() && e.stat.is_none() {
            // listed without its facts
            return dir.stat(&e.name, false, &self.ctl).is_ok_and(|e| self.filter.takes(&e));
        }
        self.filter.takes(e)
    }

    /// Searches the open folder `dir`, `depth` levels below its source.
    fn folder(&mut self, dir: &dyn Dir, depth: u32) -> Result<()> {
        self.job.checkpoint()?;
        let here = Location { scheme: self.scheme.clone(), path: dir.path().clone() }.to_text();
        let below = self.q.depth.unwrap_or(MAX_DEPTH).saturating_sub(depth);
        if self.twice {
            if let Some(id) = dir.identity().filter(|id| provider::is_number(id.1)) {
                match self.seen.get(&id) {
                    Some(&done) if done >= below => {
                        self.job.log(LogKind::Note, SEARCHED, &here, 0, None);
                        return Ok(());
                    }
                    _ => self.seen.insert(id, below),
                };
            }
        }
        self.job.update(|c| c.current = here.clone());
        self.job.seam("folder", &here);
        let enter = self.q.depth.is_none_or(|most| depth < most);
        let follow = self.follow && !dir.untrusted();
        let mut later: Vec<Later> = Vec::new();
        let mut waits: u64 = 0;
        let ctl = self.ctl.clone();
        let listed = dir.list(&ctl, &mut |entry| {
            self.looked += 1;
            waits += 1;
            if waits == LOOK_EVERY {
                self.job.checkpoint()?;
                self.count(std::mem::take(&mut waits));
            }
            let real = entry.is_dir() && !entry.is_link();
            if follow && entry.is_link() {
                later.push(Later { entry, fits: false });
                return Ok(());
            }
            let fits = self.fits(dir, &entry);
            if fits && self.scanner.is_none() {
                self.result(dir, &entry, None)?;
            }
            if real && enter || (fits && self.scanner.is_some() && !entry.is_link()) {
                later.push(Later { entry, fits });
            }
            Ok(())
        });
        self.count(waits);
        if let Err(e) = listed {
            self.failed(e, &here)?;
        }
        // asked now, when the entries are listed and before one is entered
        let at = (!later.is_empty() && self.scheme == LOCAL && cfg!(unix)).then(|| At::of(dir));
        for Later { entry, fits } in later {
            self.job.checkpoint()?;
            if entry.is_link() {
                self.link(dir, entry, enter, depth, at.as_ref())?;
                continue;
            }
            match at.as_ref().and_then(|at| at.apart(&mut self.mounts, &entry)) {
                Some(Apart::Away(why)) => {
                    let text = self.text_of(dir, &entry.name);
                    self.failed(not_searched(why), &text)?;
                    continue;
                }
                Some(Apart::Own | Apart::Kernel) => continue,
                None => {}
            }
            if entry.is_dir() {
                self.enter(dir, &entry.name, false, depth, at.as_ref())?;
            } else if fits {
                self.file(dir, &entry, false, at.as_ref())?;
            }
        }
        Ok(())
    }

    /// Searches the folder `name` of `dir`. `at`: where the folder it is in
    /// is, for a folder of this machine.
    fn enter(&mut self, dir: &dyn Dir, name: &Text, follow: bool, depth: u32, at: Option<&At>) -> Result<()> {
        let text = self.text_of(dir, name);
        if depth >= MAX_DEPTH {
            return self.failed(Error::new(Code::Limit).with_detail("too deep"), &text);
        }
        self.job.seam("enter", &text);
        match dir.open_dir(name, follow, &self.ctl) {
            Ok(sub) => {
                let what = match at {
                    None => None,
                    Some(at) if !follow => at.opened(&mut self.mounts, dir, sub.identity().map(|id| id.0), || sub.mount_id(None)),
                    Some(at) => at.followed(&mut self.mounts, &*sub),
                };
                match what {
                    Some(Apart::Away(why)) => return self.failed(not_searched(why), &text),
                    Some(Apart::Own | Apart::Kernel) => return Ok(()),
                    None => {}
                }
                self.folder(&*sub, depth + 1)
            }
            Err(e) => self.failed(e, &text),
        }
    }

    /// A link, when links are followed: it counts as what it leads to.
    fn link(&mut self, dir: &dyn Dir, entry: Entry, enter: bool, depth: u32, at: Option<&At>) -> Result<()> {
        let target = match dir.stat(&entry.name, true, &self.ctl) {
            Ok(target) => Entry { name: entry.name.clone(), ..target },
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(e) => {
                // it leads away, or nowhere: it is the link itself
                if e.code != Code::NotFound {
                    let text = self.text_of(dir, &entry.name);
                    self.failed(e, &text)?;
                }
                if self.scanner.is_none() && self.fits(dir, &entry) {
                    self.result(dir, &entry, None)?;
                }
                return Ok(());
            }
        };
        let folder = target.is_dir();
        // as a listing shows it: a link, with the facts of the target
        let shown = |target: &Entry| Entry { flags: target.flags | LINK, ..target.clone() };
        if self.fits(dir, &Entry { flags: target.flags & !LINK, ..target.clone() }) {
            if self.scanner.is_none() {
                self.result(dir, &shown(&target), None)?;
            } else if !folder {
                self.file(dir, &shown(&target), true, at)?;
            }
        }
        if folder && enter {
            self.enter(dir, &entry.name, true, depth, at)?;
        }
        Ok(())
    }

    fn result(&mut self, dir: &dyn Dir, e: &Entry, hit: Option<Hit>) -> Result<()> {
        let st = e.stat.as_ref();
        let size = st.and_then(|s| s.size).filter(|_| !e.is_dir() && (!e.is_link() || self.follow));
        let mut row = vec![
            Value::Text(self.text_of(dir, &e.name)),
            Value::from(e.flags),
            Value::from(size),
            st.and_then(|s| s.mtime_ns).map(Value::Int).unwrap_or(Value::None),
        ];
        match hit {
            Some(h) if h.line.is_some() => {
                row.extend([Value::from(h.line), Value::from(h.offset), Value::Text(h.text), Value::from(h.at), Value::from(h.len)]);
            }
            // (bytes have a place in the file and none in a line)
            Some(h) => row.extend([Value::None, Value::from(h.offset), Value::None, Value::None, Value::None]),
            None => row.extend(std::iter::repeat_with(|| Value::None).take(5)),
        }
        self.job.found(row, self.q.max_results);
        Ok(())
    }

    /// A file that fits: a result when it holds what is asked for, or when
    /// nothing is.
    fn file(&mut self, dir: &dyn Dir, e: &Entry, follow: bool, at: Option<&At>) -> Result<()> {
        let Some(mut scanner) = self.scanner.take() else {
            return self.result(dir, e, None);
        };
        let mut buf = std::mem::take(&mut self.buf);
        let done = self.scan(dir, e, follow, at, &mut scanner, &mut buf);
        self.scanner = Some(scanner);
        self.buf = buf;
        match done {
            Err(e2) => {
                let text = self.text_of(dir, &e.name);
                self.failed(e2, &text)
            }
            Ok(()) => Ok(()),
        }
    }

    fn scan(&mut self, dir: &dyn Dir, e: &Entry, follow: bool, at: Option<&At>, scanner: &mut Scanner<'_>, buf: &mut [u8]) -> Result<()> {
        let text = self.text_of(dir, &e.name);
        self.job.update(|c| c.current = text.clone());
        self.job.seam("file", &text);
        let mut reader = dir.open_read(&e.name, follow, &self.ctl)?;
        if let Some(at) = at.filter(|_| !follow) {
            match at.opened(&mut self.mounts, dir, reader.stat().and_then(|st| st.dev), || reader.mount_id()) {
                Some(Apart::Away(why)) => return Err(not_searched(why)),
                Some(Apart::Own | Apart::Kernel) => return Ok(()),
                None => {}
            }
        }
        let size = reader.size();
        let job = self.job;
        scanner.restart();
        let mut offset = 0u64;
        loop {
            job.checkpoint()?;
            job.seam("read", &text);
            let mut n = reader.read_at(offset, buf)?;
            // (a reader may give less than it has: the first look needs more)
            while offset == 0 && self.q.skip_binary && n > 0 && n < scan::BINARY_LOOK.min(buf.len()) {
                let more = reader.read_at(n as u64, &mut buf[n..])?;
                if more == 0 {
                    break;
                }
                n += more;
            }
            if offset == 0 && self.q.skip_binary && scan::is_binary(&buf[..n], self.q.encoding) {
                return Ok(());
            }
            offset += n as u64;
            job.update(|c| c.bytes_done = c.bytes_done.saturating_add(n as u64));
            // the end is known without another call when the length is
            let last = n == 0 || (n < buf.len() && size == Some(offset));
            let next = scanner.feed(&buf[..n], last, &mut || job.checkpoint(), &mut |hit| self.result(dir, e, Some(hit)))?;
            if last || next == Next::Enough {
                return Ok(());
            }
        }
    }
}

#[cfg(test)]
mod tests;

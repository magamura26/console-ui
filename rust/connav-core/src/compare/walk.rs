//! The walk of a compare, on the thread of its job (see `compare.rs`). A
//! search for duplicates goes through each of its places with the same walk,
//! as a compare in which the other side has nothing.

use super::content::{self, Verdict};
use super::{wide, Compared, Content, Link, Links, Node, Root, Rules, Side, State, CLASH, COVERED, HIDDEN, TOP, WHY_CASE, WHY_HIDDEN, WHY_LINK, WHY_MOUNT, WHY_NO_FACTS, WHY_SYSTEM, WHY_TARGET, WHY_TYPE};
use crate::error::{Code, Error, Result};
use crate::find::{not_searched, At};
use crate::jobs::{Job, LogKind};
use crate::location::{Location, LOCAL, MAX_PATH};
use crate::mounts::{Apart, Into, Mounts};
use crate::ops::{CHANGED, MAX_DEPTH, NETWORK_LINK, SPECIAL_FILE};
use crate::provider::{is_number, number_of, open_dir_checked, reason, Caps, Control, Dir, Entry, LinkKind, Reader, BROKEN, DIR, LINK, SPECIAL};
use crate::text::Text;
use std::collections::{HashMap, HashSet};

/// Entries between two looks whether the job was stopped or paused.
const LOOK_EVERY: u64 = 256;

/// Spellings of one name that are asked about; when there are more, none of
/// them is taken for one a folder could tell from the others.
const MAX_SPELLINGS: usize = 8;

/// A folder of each side, open; None where a side has none.
pub(crate) type Dirs<'d> = [Option<&'d dyn Dir>; 2];

/// Why something is not compared: the reason and more about it.
pub(crate) type Why = (&'static str, Option<String>);

pub(crate) struct Walker<'a> {
    job: &'a Job,
    ctl: Control,
    rules: &'a Rules,
    out: &'a Compared,
    mounts: Mounts,
    schemes: [String; 2],
    /// Does the side not tell upper from lower case, as far as the provider
    /// says?
    blind: [bool; 2],
    /// Goes into a mount of this machine: a search for duplicates can.
    pub into_mounts: bool,
    /// What the folders are that are open, for a followed link that leads
    /// into one of them.
    stack: [Vec<(u64, u64)>; 2],
    /// The files of the archives the sides are in.
    files: [Option<super::ArchiveFile>; 2],
}

/// One entry of the folder in hand, with what the other side has of it.
struct Found {
    entries: [Option<Entry>; 2],
    /// What the entry holds, where it is a link that counts as itself.
    links: [Option<Box<Link>>; 2],
    /// Why it is alone.
    why: Option<&'static str>,
    /// `CLASH` and `COVERED`.
    marks: u8,
}

impl Found {
    fn new(entries: [Option<Entry>; 2]) -> Found {
        Found { entries, links: [None, None], why: None, marks: 0 }
    }

    /// The side that has it, when the other one has nothing.
    fn alone(&self) -> Option<usize> {
        match &self.entries {
            [Some(_), None] => Some(0),
            [None, Some(_)] => Some(1),
            _ => None,
        }
    }
}

fn is_folder(e: &Entry) -> bool {
    e.flags & DIR != 0
}

fn is_link(e: &Entry) -> bool {
    e.flags & LINK != 0
}

/// The entries of both sides in pairs of one name.
fn paired(lists: [Vec<Entry>; 2]) -> Vec<Found> {
    let [left, right] = lists;
    let mut right: Vec<Option<Entry>> = right.into_iter().map(Some).collect();
    let by_name: HashMap<Text, usize> = right.iter().enumerate().filter_map(|(n, e)| Some((e.as_ref()?.name.clone(), n))).collect();
    let mut out: Vec<Found> = Vec::with_capacity(left.len().max(right.len()));
    for e in left {
        let there = by_name.get(&e.name).and_then(|&n| right[n].take());
        out.push(Found::new([Some(e), there]));
    }
    drop(by_name);
    out.extend(right.into_iter().flatten().map(|e| Found::new([None, Some(e)])));
    out
}

/// The name with each letter A to Z in the other case; None without one.
fn flipped(name: &Text) -> Option<Text> {
    let mut out = Text::new();
    let mut any = false;
    for c in name.chars() {
        let letter = u8::try_from(c).ok().filter(u8::is_ascii_alphabetic);
        any |= letter.is_some();
        out.push_code_point(letter.map_or(c, |c| u32::from(c ^ 0x20)));
    }
    any.then_some(out)
}

/// Compares the two sources of the job.
pub(crate) fn run(job: &Job, out: &Compared) -> Result<()> {
    let mut walker = Walker::new(job, out);
    let done = walker.both();
    out.close(done.is_ok());
    done
}

impl<'a> Walker<'a> {
    pub fn new(job: &'a Job, out: &'a Compared) -> Walker<'a> {
        Walker {
            job,
            ctl: job.ctl.clone(),
            rules: &out.rules,
            out,
            mounts: Mounts::read(),
            schemes: [String::new(), String::new()],
            blind: [false; 2],
            into_mounts: false,
            stack: [Vec::new(), Vec::new()],
            files: [None, None],
        }
    }

    fn both(&mut self) -> Result<()> {
        let left = self.root(0, 0)?;
        let right = self.root(1, 1)?;
        if self.is_one_in_other([&*left, &*right]) {
            self.out.data().overlap = true;
        }
        self.folders(TOP, [Some(&*left), Some(&*right)], 0)
    }

    /// Is one of the two sides, which are open, the other or in it?
    fn is_one_in_other(&self, dirs: [&dyn Dir; 2]) -> bool {
        let data = self.out.data();
        super::overlaps([&data.places[0], &data.places[1]], dirs, [0, 1].map(|side| data.roots[side].archive.as_ref()))
    }

    /// Is the entry the file the other side is read from? (Its folder may be
    /// reached by a link the text of the place does not show.) Asked only of
    /// one that has its size and its time.
    fn is_the_archive(&self, side: usize, dir: &dyn Dir, entry: &Entry) -> bool {
        let Some(file) = self.files[1 - side].as_ref().filter(|_| !dir.in_archive() && !is_folder(entry)) else { return false };
        let facts = |e: &Entry| Side::of(e.flags, e.stat.as_ref(), false);
        let seen = facts(entry);
        if (seen.size, seen.mtime_ns) != (file.facts.size, file.facts.mtime_ns) {
            return false;
        }
        file.is(&seen) || (seen.ino.is_none() && dir.stat(&entry.name, is_link(entry), &self.ctl).is_ok_and(|e| file.is(&facts(&e))))
    }

    /// Does the folder `dir` take `other`, a name that is not in its listing,
    /// for the name of its entry `entry`? None: it does not say.
    fn is_one_name(&self, dir: &dyn Dir, entry: &Entry, other: &Text) -> Result<Option<bool>> {
        let id = |e: &Entry| e.stat.as_ref().and_then(|s| s.dev.zip(s.ino));
        let there = match dir.stat(other, false, &self.ctl) {
            Ok(there) => there,
            Err(e) if e.code == Code::NotFound => return Ok(Some(false)),
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(_) => return Ok(None),
        };
        match dir.stat(&entry.name, false, &self.ctl) {
            // (no numbers: it answers to a name it does not list)
            Ok(own) => Ok(Some(id(&own).is_none() || id(&own) == id(&there))),
            Err(e) if e.code == Code::Cancelled => Err(e),
            Err(_) => Ok(None),
        }
    }

    /// Can the folder of the side `side` tell upper from lower case? Asked by
    /// one of its entries, when it has one with a letter; without one the
    /// provider says it.
    fn is_blind(&self, side: usize, dirs: Dirs<'_>, found: &[Found]) -> Result<bool> {
        let Some(dir) = dirs[side] else { return Ok(self.blind[side]) };
        let entry = found.iter().filter_map(|f| f.entries[side].as_ref()).find_map(|e| Some((e, flipped(&e.name)?)));
        let Some((entry, other)) = entry else { return Ok(self.blind[side]) };
        if found.iter().any(|f| f.entries[side].as_ref().is_some_and(|e| e.name == other)) {
            return Ok(false);
        }
        Ok(self.is_one_name(dir, entry, &other)?.unwrap_or(true))
    }

    /// Pairs the names that are left over and that a folder takes for one, and
    /// marks the others (module text of `compare.rs`, "Names").
    fn spelled(&self, dirs: Dirs<'_>, found: &mut Vec<Found>) -> Result<()> {
        if found.iter().all(|f| f.alone().is_none()) {
            return Ok(());
        }
        let mut groups: HashMap<Text, Vec<usize>> = HashMap::new();
        for (n, f) in found.iter().enumerate() {
            if let Some(e) = f.entries.iter().flatten().next() {
                groups.entry(wide(&e.name)).or_default().push(n);
            }
        }
        let mut blind: [Option<bool>; 2] = [None, None];
        for rows in groups.into_values().filter(|rows| rows.len() > 1) {
            self.job.checkpoint()?;
            let two = [0, 1].map(|side| rows.iter().copied().find(|&n| rows.len() == 2 && found[n].alone() == Some(side)));
            if let [Some(l), Some(r)] = two {
                let (Some(left), Some(right)) = (&found[l].entries[0], &found[r].entries[1]) else { continue };
                let one = [(dirs[0], left, right), (dirs[1], right, left)].map(|(dir, own, other)| dir.map_or(Ok(None), |dir| self.is_one_name(dir, own, &other.name)));
                let [in_left, in_right] = one;
                let (in_left, in_right) = (in_left?, in_right?);
                if in_left == Some(true) || in_right == Some(true) {
                    found[l].entries[1] = found[r].entries[1].take();
                    continue;
                }
                for (n, there) in [(l, in_right), (r, in_left)] {
                    found[n].why = Some(WHY_CASE);
                    found[n].marks |= if there == Some(false) { 0 } else { CLASH };
                }
                continue;
            }
            for &n in &rows {
                let Some(side) = found[n].alone() else { continue };
                let to = 1 - side;
                let Some(own) = &found[n].entries[side] else { continue };
                let there: Vec<&Entry> = rows.iter().filter_map(|&n| found[n].entries[to].as_ref()).collect();
                let mut clash = rows.len() > MAX_SPELLINGS;
                if let (false, false, Some(dir)) = (clash, there.is_empty(), dirs[to]) {
                    for entry in there {
                        clash |= self.is_one_name(dir, entry, &own.name)? != Some(false);
                    }
                } else if !clash {
                    clash = match blind[to] {
                        Some(blind) => blind,
                        None => *blind[to].insert(self.is_blind(to, dirs, found)?),
                    };
                }
                found[n].why = Some(WHY_CASE);
                found[n].marks |= if clash { CLASH } else { 0 };
            }
        }
        found.retain(|f| f.entries.iter().any(Option::is_some));
        Ok(())
    }

    /// Opens the source `source` of the job as the side `side`.
    pub fn root(&mut self, side: usize, source: usize) -> Result<Box<dyn Dir>> {
        let place = &self.job.spec.sources[source];
        let away = &self.job.through.sources[source];
        self.job.update(|c| c.current = place.to_text());
        self.job.checkpoint()?;
        let shared = self.job.shared();
        let archive = super::archive_file(shared, place, away, &self.ctl);
        self.files[side] = archive.clone();
        let (provider, path) = shared.resolve(place)?;
        let dir = open_dir_checked(&provider, &path, away, &self.ctl)?;
        self.schemes[side] = place.scheme.clone();
        self.blind[side] = dir.caps().has(Caps::CASE_BLIND);
        let mut data = self.out.data();
        data.places[side] = place.clone();
        data.away[side] = away.clone();
        data.roots[side] = Root { id: dir.identity().filter(|_| !dir.in_archive()), archive, in_archive: dir.in_archive(), caps: dir.caps(), unnumbered: false };
        drop(data);
        Ok(dir)
    }

    fn text_of(&self, side: usize, path: Text) -> Text {
        Location { scheme: self.schemes[side].clone(), path }.to_text()
    }

    /// The log line for what could not be compared, and the reason of the
    /// row. `Err` ends the job.
    fn failed(&self, e: Error, path: &Text) -> Result<Why> {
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
        let more = e.reason.map(str::to_string).or(e.detail);
        Ok((e.code.as_str(), more))
    }

    fn set(&self, id: u32, state: State, why: Option<Why>) {
        self.out.data().change(id, |node| {
            node.state = state;
            node.why = why.as_ref().map(|w| w.0);
            node.detail = why.and_then(|w| w.1).map(String::into_boxed_str);
        });
    }

    /// The entries of the open folder `dir`.
    fn list(&self, side: usize, dir: &dyn Dir) -> Result<Vec<Entry>> {
        let mut found = Vec::new();
        let mut waits = 0u64;
        let listed = dir.list(&self.ctl, &mut |entry| {
            waits += 1;
            if waits == LOOK_EVERY {
                self.job.checkpoint()?;
                self.job.update(|c| c.files_done += std::mem::take(&mut waits));
            }
            if found.len() >= self.rules.most {
                return Err(super::too_many(self.rules.most).with_path(&self.text_of(side, dir.path().clone())));
            }
            found.push(entry);
            Ok(())
        });
        self.job.update(|c| c.files_done += waits);
        listed?;
        if self.schemes[side] == LOCAL && !dir.in_archive() && found.iter().any(|e| !is_folder(e) && e.stat.as_ref().is_some_and(|s| s.ino.is_none())) {
            self.out.data().roots[side].unnumbered = true;
        }
        Ok(found)
    }

    /// Compares what is in the open folders `dirs`, whose row is `parent`.
    /// `Err` ends the job; what is wrong with one entry is in its row.
    pub fn folders(&mut self, parent: u32, dirs: Dirs<'_>, depth: u32) -> Result<()> {
        self.job.checkpoint()?;
        let mut lists: [Vec<Entry>; 2] = Default::default();
        for side in [0, 1] {
            let Some(dir) = dirs[side] else { continue };
            let here = self.text_of(side, dir.path().clone());
            self.job.update(|c| c.current = here.clone());
            self.job.seam("folder", &here);
            match self.list(side, dir) {
                Ok(found) => lists[side] = found,
                Err(e) if parent == TOP || e.code == Code::Limit => return Err(e),
                Err(e) => {
                    let why = self.failed(e, &here)?;
                    self.set(parent, State::NotCompared, Some(why));
                    return Ok(());
                }
            }
        }
        let mut pairs = paired(lists);
        self.spelled(dirs, &mut pairs)?;
        // asked now, when the entries are listed and before one is entered
        let at = [0, 1].map(|side| dirs[side].filter(|_| cfg!(unix) && self.schemes[side] == LOCAL).map(At::of));
        let mounted: [Option<HashSet<Text>>; 2] = [0, 1].map(|side| Some(at[side].as_ref()?.mounted(&mut self.mounts)?.into_iter().collect()));
        // what no mask and no filter asks for is no row
        let mut hidden = [0u64; 2];
        let mut nodes: Vec<Node> = Vec::with_capacity(pairs.len());
        let mut whys: Vec<Option<Why>> = Vec::with_capacity(pairs.len());
        let mut keep = Vec::with_capacity(pairs.len());
        for mut found in pairs {
            self.job.checkpoint()?;
            if self.rules.links == Links::Copy {
                // (one to a folder is no folder: no mask for folders is asked,
                // and nothing goes into it)
                for link in found.entries.iter_mut().flatten().filter(|e| is_link(e)) {
                    link.flags &= !(DIR | BROKEN);
                }
            }
            // (nothing is asked about an entry that its name leaves out)
            self.uncovered(&mut found, &mut hidden, Rules::takes_name);
            let named = found.entries.iter().flatten().any(|e| self.rules.takes_name(e));
            let mut why = None;
            if named {
                for side in [0, 1] {
                    if let (Some(e), Some(dir), Some(at)) = (&found.entries[side], dirs[side], &at[side]) {
                        why = self.mount_at(at, mounted[side].as_ref(), side, dir, e)?.or(why);
                    }
                }
                if why.is_none() {
                    why = self.looked_at(dirs, &mut found)?;
                }
                if why.is_none() {
                    self.uncovered(&mut found, &mut hidden, Rules::takes);
                }
            }
            if !named || (why.is_none() && !found.entries.iter().flatten().any(|e| self.rules.takes(e))) {
                for side in [0, 1] {
                    hidden[side] += u64::from(found.entries[side].is_some());
                }
                continue;
            }
            for side in [0, 1] {
                if let (Some(entry), Some(dir)) = (&found.entries[side], dirs[side]) {
                    // (a link that is not followed leads no plan to the file)
                    if !(is_link(entry) && (why.is_some() || found.links[side].is_some())) && self.is_the_archive(side, dir, entry) {
                        self.out.data().overlap = true;
                    }
                }
            }
            keep.push((found, why));
        }
        let mut order: Vec<(bool, Text, usize)> = keep
            .iter()
            .enumerate()
            .filter_map(|(n, (found, _))| {
                let e = found.entries.iter().flatten().next()?;
                Some((!found.entries.iter().flatten().any(is_folder), e.name.lower(), n))
            })
            .collect();
        order.sort();
        let mut keep: Vec<Option<(Found, Option<Why>)>> = keep.into_iter().map(Some).collect();
        let mut kept = Vec::with_capacity(keep.len());
        for (_, _, n) in order {
            let Some((found, why)) = keep[n].take() else { continue };
            let archive = |side: usize| dirs[side].is_some_and(Dir::in_archive);
            let side = |s: usize| found.entries[s].as_ref().map(|e| Side { link: found.links[s].clone(), ..Side::of(e.flags, e.stat.as_ref(), archive(s)) });
            let name = |s: usize| found.entries[s].as_ref().map(|e| e.name.clone());
            nodes.push(Node {
                parent,
                depth: depth as u16,
                names: [name(0), name(1)],
                sides: [side(0), side(1)],
                state: State::Pending,
                why: found.why,
                detail: None,
                kids: (0, 0),
                marks: found.marks,
            });
            whys.push(why);
            kept.push(found);
        }
        // the answers that need nothing more come with the rows
        for (node, why) in nodes.iter_mut().zip(&mut whys) {
            if let Some((why, more)) = why.take() {
                (node.state, node.why) = (State::NotCompared, Some(why));
                node.detail = more.map(String::into_boxed_str);
                continue;
            }
            self.at_once(node);
        }
        // to do: folders, and files whose content or exact facts count
        let summed = |n: &Node| self.rules.verify && n.sides.iter().flatten().any(|s| !s.is_folder() && s.link.is_none());
        let todo: Vec<bool> = nodes.iter().map(|n| n.state == State::Pending || (n.state != State::NotCompared && (n.is_folder(0) || n.is_folder(1) || summed(n)))).collect();
        let first = {
            let mut data = self.out.data();
            if parent != TOP {
                for side in [0, 1] {
                    if hidden[side] > 0 {
                        data.nodes[parent as usize].marks |= HIDDEN[side];
                    }
                }
            }
            data.hidden += hidden[0] + hidden[1];
            data.push(parent, nodes)?
        };
        for (n, found) in kept.into_iter().enumerate() {
            if !todo[n] {
                continue;
            }
            self.job.checkpoint()?;
            let id = first + n as u32;
            let whole = found.entries.iter().flatten().any(is_folder);
            if whole || found.alone().is_some() || found.links.iter().any(Option::is_some) {
                // (a file that has no file on the other side)
                if self.sum_alone(id, dirs, &found, &at)? && whole {
                    self.enter(id, dirs, &found, &at, depth)?;
                }
            } else {
                let (state, why, sides) = self.files(dirs, &found, &at)?;
                self.out.data().change(id, |node| {
                    (node.state, node.why) = (state, why.as_ref().map(|w| w.0));
                    node.detail = why.and_then(|w| w.1).map(String::into_boxed_str);
                    for (to, seen) in node.sides.iter_mut().zip(sides) {
                        if seen.is_some() {
                            *to = seen;
                        }
                    }
                });
            }
        }
        if parent != TOP {
            self.out.data().entered(parent);
        }
        Ok(())
    }

    /// Takes the entry away from a file and a folder of one name that `takes`
    /// leaves out while it takes the other.
    fn uncovered(&self, found: &mut Found, hidden: &mut [u64; 2], takes: fn(&Rules, &Entry) -> bool) {
        let [Some(l), Some(r)] = &found.entries else { return };
        if is_folder(l) == is_folder(r) {
            return;
        }
        let side = match (takes(self.rules, l), takes(self.rules, r)) {
            (false, true) => 0,
            (true, false) => 1,
            _ => return,
        };
        found.entries[side] = None;
        found.why = Some(WHY_HIDDEN);
        found.marks |= COVERED;
        hidden[side] += 1;
    }

    /// The reason for an entry at which something is mounted. `mounted`: the
    /// names that are, where the system has a table.
    fn mount_at(&mut self, at: &At, mounted: Option<&HashSet<Text>>, side: usize, dir: &dyn Dir, e: &Entry) -> Result<Option<Why>> {
        if self.into_mounts || is_link(e) || !mounted.map_or_else(|| at.is_other_device(e), |names| names.contains(&e.name)) {
            return Ok(None);
        }
        match at.apart(&mut self.mounts, e) {
            Some(what) => self.kept_out(what, true, side, dir, &e.name).map(Some),
            None => Ok(Some((WHY_MOUNT, None))),
        }
    }

    /// Asks what the listing did not tell: what a link leads to that is
    /// followed, and the facts of an entry that was listed without. The
    /// reason when the entry cannot be compared.
    fn looked_at(&self, dirs: Dirs<'_>, found: &mut Found) -> Result<Option<Why>> {
        let mut out = None;
        for side in [0, 1] {
            let (Some(entry), Some(dir)) = (found.entries[side].as_mut(), dirs[side]) else { continue };
            if entry.name.is_longer(MAX_PATH) {
                out = Some((Code::Limit.as_str(), Some("the name is too long".to_string())));
                continue;
            }
            if is_link(entry) {
                if self.rules.links == Links::Copy {
                    match self.link_of(side, dir, entry)? {
                        Ok(link) => found.links[side] = Some(link),
                        Err(why) => out = Some(why),
                    }
                    continue;
                }
                if self.rules.links == Links::Leave || dir.untrusted() {
                    out = Some((WHY_LINK, None));
                    continue;
                }
                match dir.stat(&entry.name, true, &self.ctl) {
                    Ok(target) => *entry = Entry { name: entry.name.clone(), flags: target.flags | LINK, stat: target.stat },
                    Err(e) if e.code == Code::NotFound => out = Some((WHY_LINK, Some("leads nowhere".to_string()))),
                    Err(e) => {
                        let path = self.text_of(side, dir.child_path(&entry.name));
                        out = Some(self.failed(e, &path)?);
                    }
                }
            } else if entry.stat.is_none() && !is_folder(entry) {
                match dir.stat(&entry.name, false, &self.ctl) {
                    Ok(now) => *entry = now,
                    Err(e) => {
                        let path = self.text_of(side, dir.child_path(&entry.name));
                        out = Some(self.failed(e, &path)?);
                    }
                }
            }
            if entry.flags & SPECIAL != 0 {
                out = Some((SPECIAL_FILE, None));
            }
        }
        Ok(out)
    }

    /// What the link `entry` holds, with the facts that go with it in `entry`;
    /// or why it is not compared. Nothing is asked of where it leads.
    fn link_of(&self, side: usize, dir: &dyn Dir, entry: &mut Entry) -> Result<std::result::Result<Box<Link>, Why>> {
        // (a server is asked once: a plan's run looks at the link again)
        let read = if dir.untrusted() { dir.read_link(&entry.name, &self.ctl).map(|(text, kind)| (entry.clone(), text, kind)) } else { dir.link_itself(&entry.name, &self.ctl) };
        let (now, text, kind) = match read {
            Ok(read) => read,
            Err(e) if e.code == Code::Unsupported => return Ok(Err((WHY_LINK, e.detail))),
            Err(e) => {
                let path = self.text_of(side, dir.child_path(&entry.name));
                return self.failed(e, &path).map(Err);
            }
        };
        if cfg!(windows) && kind == LinkKind::Symbolic && !dir.untrusted() {
            // (a temp panel: it may be a junction)
            return Ok(Err((WHY_LINK, Some("this place does not tell what kind of link it is".to_string()))));
        }
        let link = Link { text, kind };
        if link.is_volume() {
            return Ok(Err((WHY_MOUNT, None)));
        }
        *entry = Entry { flags: now.flags & !(DIR | BROKEN), ..now };
        Ok(Ok(Box::new(link)))
    }

    /// The state of a row as far as the listing tells it; else it stays
    /// `Pending`.
    fn at_once(&self, node: &mut Node) {
        match (node.has(0), node.has(1)) {
            (true, false) | (false, true) => {
                // (the reason it is alone, if there is one, is there)
                node.state = State::only(usize::from(node.has(1)));
            }
            _ if node.sides.iter().flatten().any(|s| s.link.is_some()) => {
                let links = [0, 1].map(|side| node.sides[side].as_ref().and_then(|s| s.link.as_ref()));
                (node.state, node.why) = match links {
                    [Some(l), Some(r)] if l.is(r) => (State::Equal, None),
                    [Some(_), Some(_)] => (State::Different, Some(WHY_TARGET)),
                    _ => (State::Different, Some(WHY_TYPE)),
                };
            }
            _ if node.both_folders() => {
                if !self.rules.recursive {
                    (node.state, node.why) = (State::NotCompared, Some("not-entered"));
                }
            }
            _ if node.is_folder(0) != node.is_folder(1) => (node.state, node.why) = (State::Different, Some(WHY_TYPE)),
            _ => {
                if let [Some(l), Some(r)] = &node.sides {
                    match content::facts(self.rules, l, r) {
                        Verdict::Is(State::Equal) => node.state = State::Equal,
                        // (what differs may be replaced: its exact facts are
                        // asked, and they decide)
                        Verdict::Is(state) => {
                            if self.is_exact(l) && self.is_exact(r) {
                                node.state = state;
                            }
                        }
                        Verdict::Unknown => (node.state, node.why) = (State::NotCompared, Some(WHY_NO_FACTS)),
                        Verdict::Read => {}
                    }
                }
            }
        }
    }

    /// Has the listing told everything there is about the entry? On Windows
    /// it can have an old size and an old time (module text of `compare.rs`,
    /// "What tells one file from another").
    fn is_exact(&self, side: &Side) -> bool {
        cfg!(unix) && side.dev.is_some() && side.ino.is_some() && side.change_ns.is_some()
    }

    /// Is the entry one that must not be opened, because of what is mounted
    /// there? The reason of the row then.
    fn apart(&mut self, at: Option<&At>, side: usize, dir: &dyn Dir, e: &Entry) -> Result<Option<Why>> {
        let Some(at) = at.filter(|_| !is_link(e)) else { return Ok(None) };
        match at.apart(&mut self.mounts, e) {
            None => Ok(None),
            Some(what) => self.kept_out(what, true, side, dir, &e.name).map(Some),
        }
    }

    /// `mount`: it was come to as an entry of its folder, by no link.
    fn kept_out(&self, what: Apart, mount: bool, side: usize, dir: &dyn Dir, name: &Text) -> Result<Why> {
        match what {
            Apart::Away(why) => {
                let path = self.text_of(side, dir.child_path(name));
                self.failed(not_searched(why), &path)?;
                Ok((if mount { WHY_MOUNT } else { NETWORK_LINK }, Some(why.to_string())))
            }
            Apart::Own | Apart::Kernel => Ok((if mount { WHY_MOUNT } else { WHY_SYSTEM }, None)),
        }
    }

    /// What was opened as the entry of `dir` without a link, is on the device
    /// `dev` and has the mount that `id` tells: the reason when something was
    /// mounted there since the look.
    fn came_up(&mut self, side: usize, dir: &dyn Dir, name: &Text, dev: Option<u64>, id: impl FnOnce() -> Option<u64>) -> Result<Option<Why>> {
        match self.mounts.crossed(dir, dir.identity().map(|id| id.0), dev, id) {
            Into::Same => Ok(None),
            Into::Mount(Some(what)) => self.kept_out(what, true, side, dir, name).map(Some),
            Into::Unknown => self.kept_out(Apart::Away(reason::UNKNOWN), true, side, dir, name).map(Some),
            Into::Device | Into::Mount(None) => Ok((!self.into_mounts).then_some((WHY_MOUNT, None))),
        }
    }

    /// Goes into the folder `id` on the sides where it is one.
    fn enter(&mut self, id: u32, dirs: Dirs<'_>, found: &Found, at: &[Option<At>; 2], depth: u32) -> Result<()> {
        if !self.rules.recursive {
            return Ok(());
        }
        let mut subs: [Option<Box<dyn Dir>>; 2] = [None, None];
        for side in [0, 1] {
            let (Some(entry), Some(dir)) = (found.entries[side].as_ref().filter(|e| is_folder(e)), dirs[side]) else { continue };
            let path = self.text_of(side, dir.child_path(&entry.name));
            match self.open(side, dir, entry, at[side].as_ref(), &path, depth)? {
                Ok(sub) => {
                    // (what the folder is that was opened: a run of a plan goes
                    // into this one and no other)
                    if let Some((dev, ino)) = number_of(&*sub) {
                        let mut data = self.out.data();
                        if let Some(seen) = &mut data.nodes[id as usize].sides[side] {
                            (seen.dev, seen.ino) = (Some(dev), Some(ino));
                        }
                    }
                    subs[side] = Some(sub);
                }
                Err(why) => {
                    self.set(id, State::NotCompared, Some(why));
                    return Ok(());
                }
            }
        }
        let ids = [0, 1].map(|side| subs[side].as_ref().and_then(|sub| sub.identity().filter(|id| is_number(id.1))));
        for side in [0, 1] {
            self.stack[side].extend(ids[side]);
        }
        let done = self.folders(id, [subs[0].as_deref(), subs[1].as_deref()], depth + 1);
        for side in [0, 1] {
            if ids[side].is_some() {
                self.stack[side].pop();
            }
        }
        done
    }

    /// Opens a folder to go into it, or says why not.
    #[allow(clippy::type_complexity)]
    fn open(&mut self, side: usize, dir: &dyn Dir, entry: &Entry, at: Option<&At>, path: &Text, depth: u32) -> Result<std::result::Result<Box<dyn Dir>, Why>> {
        let limit = |why: &str| Error::new(Code::Limit).with_detail(why);
        if depth >= MAX_DEPTH {
            return self.failed(limit("too deep"), path).map(Err);
        }
        if path.is_longer(MAX_PATH) {
            return self.failed(limit("the path is too long"), path).map(Err);
        }
        if let Some(why) = self.apart(at, side, dir, entry)? {
            return Ok(Err(why));
        }
        self.job.seam("enter", path);
        let follow = is_link(entry);
        let sub = match dir.open_dir(&entry.name, follow, &self.ctl) {
            Ok(sub) => sub,
            Err(e) => return self.failed(e, path).map(Err),
        };
        let why = match at {
            None => None,
            Some(at) if follow => match at.followed(&mut self.mounts, &*sub) {
                Some(what) => Some(self.kept_out(what, false, side, dir, &entry.name)?),
                None => None,
            },
            Some(_) => self.came_up(side, dir, &entry.name, sub.identity().map(|id| id.0), || sub.mount_id(None))?,
        };
        if let Some(why) = why {
            return Ok(Err(why));
        }
        // (a number that says nothing is not in the stack)
        if sub.identity().is_some_and(|id| self.stack[side].contains(&id)) {
            return self.failed(Error::new(Code::Loop), path).map(Err);
        }
        Ok(Ok(sub))
    }

    /// Keeps the sums of the files of the row `id` that have no file on the
    /// other side, with the option `verify`. False: one could not be read, and
    /// the row says so.
    fn sum_alone(&mut self, id: u32, dirs: Dirs<'_>, found: &Found, at: &[Option<At>; 2]) -> Result<bool> {
        if !self.rules.verify {
            return Ok(true);
        }
        for side in [0, 1] {
            let (Some(e), Some(dir)) = (found.entries[side].as_ref().filter(|e| !is_folder(e) && found.links[side].is_none()), dirs[side]) else { continue };
            let path = self.text_of(side, dir.child_path(&e.name));
            self.job.update(|c| c.current = path.clone());
            let mut reader = match self.reader(side, dir, e, at[side].as_ref(), &path)? {
                Ok(reader) => reader,
                Err(why) => {
                    self.set(id, State::NotCompared, Some(why));
                    return Ok(false);
                }
            };
            let before = reader.stat();
            let sum = content::digest(self.job, &mut *reader, &path, self.rules.chunk).and_then(|(sum, _)| {
                self.job.seam("read-through", &path);
                if content::is_unchanged(before.as_ref(), reader.stat().as_ref()) { Ok(sum) } else { Err(Error::new(Code::Other(CHANGED)).with_detail("it changed while it was read")) }
            });
            let sum = match sum {
                Ok(sum) => sum,
                Err(e) => {
                    let why = self.failed(e, &path)?;
                    self.set(id, State::NotCompared, Some(why));
                    return Ok(false);
                }
            };
            // (the facts are those of the file that was read)
            let seen = Side { sum: Some(Box::new(sum)), ..Side::of(e.flags, before.or_else(|| e.stat.clone()).as_ref(), dir.in_archive()) };
            self.out.data().change(id, |node| node.sides[side] = Some(seen));
        }
        Ok(true)
    }

    /// Compares two files: by exact facts, and by what is in them when that
    /// is asked for.
    #[allow(clippy::type_complexity)]
    fn files(&mut self, dirs: Dirs<'_>, found: &Found, at: &[Option<At>; 2]) -> Result<(State, Option<Why>, [Option<Side>; 2])> {
        let ([Some(l), Some(r)], [Some(ld), Some(rd)]) = (&found.entries, dirs) else {
            return Ok((State::NotCompared, Some((WHY_NO_FACTS, None)), [None, None]));
        };
        let nothing = |why: Why| Ok((State::NotCompared, Some(why), [None, None]));
        let paths = [self.text_of(0, ld.child_path(&l.name)), self.text_of(1, rd.child_path(&r.name))];
        self.job.update(|c| c.current = paths[0].clone());
        let reads = {
            let side = |e: &Entry| Side::of(e.flags, e.stat.as_ref(), true);
            self.rules.content != Content::None && content::facts(self.rules, &side(l), &side(r)) == Verdict::Read
        };
        if !reads && !self.rules.verify {
            let mut sides = [None, None];
            for (side, (dir, e)) in [(ld, l), (rd, r)].into_iter().enumerate() {
                match dir.stat(&e.name, is_link(e), &self.ctl) {
                    Ok(now) if now.flags & (DIR | SPECIAL) != 0 || (is_link(&now) && !is_link(e)) => return nothing((CHANGED, None)),
                    Ok(now) => sides[side] = Some(Side::of(e.flags, now.stat.as_ref(), dir.in_archive())),
                    Err(e) => return nothing(self.failed(e, &paths[side])?),
                }
            }
            return self.judged(dirs, found, at, &paths, sides);
        }
        self.read(dirs, found, at, &paths)
    }

    /// The state by the facts `sides`; the content is read when they leave
    /// the question to it after all.
    #[allow(clippy::type_complexity)]
    fn judged(&mut self, dirs: Dirs<'_>, found: &Found, at: &[Option<At>; 2], paths: &[Text; 2], sides: [Option<Side>; 2]) -> Result<(State, Option<Why>, [Option<Side>; 2])> {
        let [Some(l), Some(r)] = &sides else { return Ok((State::NotCompared, Some((WHY_NO_FACTS, None)), sides)) };
        match content::facts(self.rules, l, r) {
            Verdict::Is(state) => Ok((state, None, sides)),
            Verdict::Unknown => Ok((State::NotCompared, Some((WHY_NO_FACTS, None)), sides)),
            Verdict::Read => self.read(dirs, found, at, paths),
        }
    }

    #[allow(clippy::type_complexity)]
    fn read(&mut self, dirs: Dirs<'_>, found: &Found, at: &[Option<At>; 2], paths: &[Text; 2]) -> Result<(State, Option<Why>, [Option<Side>; 2])> {
        let mut readers: Vec<Box<dyn Reader>> = Vec::with_capacity(2);
        let mut sides = [None, None];
        for side in [0, 1] {
            let (Some(dir), Some(e)) = (dirs[side], found.entries[side].as_ref()) else { continue };
            match self.reader(side, dir, e, at[side].as_ref(), &paths[side])? {
                Ok(reader) => {
                    sides[side] = Some(Side::of(e.flags, reader.stat().or_else(|| e.stat.clone()).as_ref(), dir.in_archive()));
                    readers.push(reader);
                }
                Err(why) => return Ok((State::NotCompared, Some(why), [None, None])),
            }
        }
        let [left, right] = &mut readers[..] else { return Ok((State::NotCompared, Some((WHY_NO_FACTS, None)), sides)) };
        // the facts of the files that are open decide whether it comes to that
        let mut known = None;
        if let [Some(l), Some(r)] = &sides {
            match content::facts(self.rules, l, r) {
                // (their sums are kept, whatever the facts say)
                Verdict::Is(state) if self.rules.verify => known = Some(state),
                Verdict::Is(state) => return Ok((state, None, sides)),
                Verdict::Unknown => return Ok((State::NotCompared, Some((WHY_NO_FACTS, None)), sides)),
                Verdict::Read => {}
            }
        }
        let before = [left.stat(), right.stat()];
        let files: [&mut dyn Reader; 2] = [&mut **left, &mut **right];
        let read = if self.rules.verify {
            content::same_and_sums(self.job, self.rules, known.is_none(), files, paths).map(|(same, sums)| (same, sums.map(|sum| Some(Box::new(sum)))))
        } else {
            content::same(self.job, self.rules, files, paths).map(|same| (same, [None, None]))
        };
        let (same, sums) = match read {
            Ok(read) => read,
            Err((side, e)) => {
                let why = self.failed(e, &paths[side])?;
                return Ok((State::NotCompared, Some(why), sides));
            }
        };
        self.job.seam("read-through", &paths[0]);
        for side in [0, 1] {
            let now = if side == 0 { left.stat() } else { right.stat() };
            if !content::is_unchanged(before[side].as_ref(), now.as_ref()) {
                let why = self.failed(Error::new(Code::Other(CHANGED)).with_detail("it changed while it was read"), &paths[side])?;
                return Ok((State::NotCompared, Some(why), sides));
            }
        }
        for (side, sum) in sides.iter_mut().zip(sums) {
            if let Some(side) = side {
                side.sum = sum;
            }
        }
        Ok((known.unwrap_or(if same { State::Equal } else { State::Different }), None, sides))
    }

    /// Opens a file to read it, or says why not.
    #[allow(clippy::type_complexity)]
    fn reader(&mut self, side: usize, dir: &dyn Dir, e: &Entry, at: Option<&At>, path: &Text) -> Result<std::result::Result<Box<dyn Reader>, Why>> {
        if let Some(why) = self.apart(at, side, dir, e)? {
            return Ok(Err(why));
        }
        self.job.seam("file", path);
        let reader = match dir.open_read(&e.name, is_link(e), &self.ctl) {
            Ok(reader) => reader,
            Err(e) => return self.failed(e, path).map(Err),
        };
        let dev = reader.stat().and_then(|st| st.dev);
        let why = match at.filter(|_| !is_link(e)) {
            Some(_) => self.came_up(side, dir, &e.name, dev, || reader.mount_id())?,
            None => None,
        };
        Ok(why.map_or(Ok(reader), Err))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_go_in_pairs() {
        let list = |names: &[&str]| names.iter().map(|n| Entry { name: Text::from(*n), flags: 0, stat: None }).collect::<Vec<_>>();
        let mut out: Vec<[Option<String>; 2]> =
            paired([list(&["A", "a", "b"]), list(&["a", "B"])]).iter().map(|f| [0, 1].map(|s| f.entries[s].as_ref().map(|e| e.name.to_string_lossy()))).collect();
        out.sort();
        let name = |n: &str| Some(n.to_string());
        assert_eq!(out, [[None, name("B")], [name("A"), None], [name("a"), name("a")], [name("b"), None]]);
        assert_eq!((flipped(&Text::from("a-\u{e9}Z")), flipped(&Text::from("1.\u{e9}"))), (Some(Text::from("A-\u{e9}z")), None));
        // what one disk or another takes for one name
        for (a, b) in [("K.txt", "\u{212a}.TXT"), ("\u{3c9}", "\u{2126}"), ("\u{df}", "\u{1e9e}"), ("\u{3c3}", "\u{3c2}"), ("s", "\u{17f}"), ("\u{b5}", "\u{39c}")] {
            assert_eq!(wide(&Text::from(a)), wide(&Text::from(b)), "{a} {b}");
        }
        assert_ne!(wide(&Text::from("a")), wide(&Text::from("\u{e4}")));
    }
}

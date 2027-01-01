//! The run of a plan (`compare/plan.rs`): the job of kind `sync`.
//!
//! Its two sources are the two sides, each with its own links that may be
//! passed. The steps are done in the order of the plan, with the calls every
//! other job uses: a file is copied by `file_entry`, a folder or a file goes
//! by `to_trash` (with the option `trash` off by a walk of its own), an error
//! asks the question every error asks, and the log and the counters are the
//! same. One job and not one for each entry: an existing copy takes `replaces`
//! for one source, so ten thousand files would be ten thousand jobs with as
//! many logs, and `cancel` would not stop them all.
//!
//! Options: `errors`, `names`, `no_trash`, `trash`, `mounts`, `keep_times`,
//! `keep_mode`, `keep_owner`, `keep_setid`, `rights`, `sync`, `chunk`, `ratio`
//! and `max_unpacked` of `Options`. `rights` is for the files that are
//! replaced; a new file has the rights every copy has. Not `exists`: nothing is
//! there where a plan copies a new file, and what is there by now is not written
//! over.
//!
//! What is asked before each step, of the folders that are held open:
//!
//! * the folders on the way are those the compare went into (`compare/ways.rs`);
//! * the source of a copy is what was compared. That is asked before the step,
//!   and of the file that was opened, before a byte is written and at every try:
//!   its name can stand for another file by then. A link is read through only
//!   where the compare followed one. For a member of an archive, whose numbers
//!   are new each time the archive is opened, its size and its time stand, with
//!   the facts of the archive's file before and after it was opened. A file of
//!   this machine whose number is not known is not touched (`changed`).
//!   When the last byte is read it is asked once more, and with another answer
//!   the new file does not get its name;
//! * nothing has the name of a new file or folder. For a file it is as with an
//!   empty `replaces`: it gets the name only while that is free, whenever
//!   something came there, and without the question "exists";
//! * a file that is replaced has the facts that were compared, all six of
//!   `replaces`, and the writer asks once more in the moment it replaces;
//! * what goes is what was seen, for a folder with every entry in it, and no
//!   mount of another machine is in it (`mount-inside`). For good, each entry
//!   goes as the one that was looked at (`take`), and what no row has stays,
//!   with the folders it is in; the log names what went before that was met.
//!   The entries of a server have no numbers: there the last look is by the
//!   kind, the size, the time and the text of a link, and another program can
//!   put its entry at the name between that look and the removal. To the
//!   trash, the look is the last thing before the move and is made again at
//!   what arrived (`trash.rs`): something that was there when that look began
//!   is back in its place, or the log says where in the trash it is;
//! * what is replaced or goes is not the file the other side is read from
//!   (`into-itself`).
//!
//! With the option `verify` of the compare a file is held against the SHA-256 the
//! compare kept, too, so one that was written to with the same size and the same
//! times is not taken for what was compared. A file that is copied is summed while
//! it is read, and the new one does not get its name when the sum is another one.
//! A file that is replaced is read when the new one is written, right before that
//! takes its place; on a server that sends one file at a time (FTP, SCP) it is read
//! right before the new one is sent, and its size and time stand for it after that.
//! What goes is read right before it goes; a folder that goes for
//! good is read once more before that as a whole, so that nothing of it goes when
//! one file in it is another.
//!
//! Links that count as themselves (`Links::Copy`). What is made is what the
//! compare kept, the text and the kind, and it is made only while the link it was
//! read from still has both. Nothing is followed and no target is looked at: the
//! text goes from one link to the other. What comes out of an archive or from a
//! server is looked at as the copy does it (`safe_link`): a link that leads out of
//! the folder is not made (`unsafe-link`). A link that takes the place of
//! something is made first, under a name of its own (`NEW_SUFFIX`), so nothing
//! goes for a link that cannot be made. A link that is replaced steps aside, is
//! looked at there, and goes when it is the one that was compared; if not it gets
//! its name back. A link goes as itself (`take` of an entry that is no folder),
//! when its text and its kind are those of the compare. When what a link takes the
//! place of is gone and the link cannot get the name, it stays under its own one,
//! and the log says so (`not-placed`). The row counts as done when the link that is
//! read back at the name is the one that was made. A place that
//! cannot hold the link, and Windows without the right to make it, leave the row
//! out, each with its own word in the log (`no-links`, `no-privilege`), and nobody
//! is asked.
//!
//! A folder that is in the place of a file goes when the file is there, in its
//! part file, and the file takes the name after that. In an archive, and where a
//! new folder takes the place of a file, the source is opened first, and nothing
//! goes when that fails or it is not what was compared; what is copied into the
//! new folder comes after.
//!
//! Where one does not hold the step is the error `changed`, or `exists` for a
//! name that is not free any more, and the next one goes on. A step in a folder
//! that could not be made or come to is left out (`skipped`).
//!
//! Times. Where the compare had an `offset`, the times of the right side count
//! with that many seconds added, so what is copied to the right gets the time of
//! its source less the offset, and what is copied to the left with it: the same
//! compare finds the two the same, and an edit of either side is the newer one.
//! With `keep_times` off a file on the right gets the time of now less the
//! offset, for the same reason. (Such a file is the newer one of the two at the
//! next compare, with an offset and without.)

use std::collections::{HashMap, HashSet};

use super::{as_source, beside, checks_link, safe_link, stat_opt, Decision, Out, Run, Saw, Shift, Trashed, CHANGED, INTO_ITSELF, NEW_SUFFIX, NOT_PLACED, OLD_SUFFIX, SKIPPED, UNSAFE_LINK};
use crate::compare::plan::{void, Act, Step};
use crate::compare::ways::{changed, Step as Folder, Way};
use crate::compare::{self, content, Compared, Plan, Side};
use crate::error::{Code, Error, Result};
use crate::jobs::{Job, LogKind};
use crate::location::LOCAL;
use crate::provider::{number_of, Attrs, Caps, Control, Dir, Entry, LinkKind, Reader, Stat, LINK, NO_LINKS, NO_PRIVILEGE, SPECIAL};
use crate::text::Text;

/// Paths the log names of what went before a step had to stop.
const TOLD: usize = 100;

/// The options a sync takes.
pub const OPTIONS: [&str; 14] = [
    "errors", "names", "no_trash", "trash", "mounts", "keep_times", "keep_mode", "keep_owner", "keep_setid", "rights", "sync", "chunk", "ratio", "max_unpacked",
];

/// What the run of a plan holds.
struct Sides {
    ways: [Way; 2],
    /// Folders the run made, by side and row: the name and what it is, and
    /// the facts of the source, for when everything is in it.
    made: [HashMap<u32, (Text, Side, Option<Stat>)>; 2],
    /// Folders that could not be made or come to.
    lost: [HashSet<u32>; 2],
    /// What becomes of the times that are written to each side.
    shifts: [Shift; 2],
}

/// An entry a step takes away, as the compare saw it.
#[derive(Clone, Copy)]
pub(super) struct Seen<'s> {
    of: &'s Compared,
    was: &'s Side,
    row: u32,
    side: usize,
}

/// How `Seen::is_all` looks.
pub(super) struct Look<'l> {
    pub ctl: &'l Control,
    /// Called for each entry; its error ends the look.
    pub tick: &'l dyn Fn() -> Result<()>,
    /// The entry was renamed since, which changes its change time.
    pub moved: bool,
    /// Read the files, too (`verify`), as this job.
    pub reads: Option<&'l Job>,
}

enum Cleared {
    Gone,
    /// It, or something in it, stays because of an error that was skipped.
    Left,
    /// Something is not what was compared: the step ends.
    Stopped,
}

impl Seen<'_> {
    /// Is `now`, the entry `name` of `dir`, the entry itself, whatever is in
    /// it? The error `changed` when not. `moved`: as in `Look`.
    fn is_it(&self, dir: &dyn Dir, name: &Text, mut now: Side, moved: bool) -> Result<()> {
        if moved {
            now.change_ns = None;
        }
        if is_unknown(self.was, dir) {
            return Err(changed(&dir.child_path(name), "it could not be looked at when the plan was made"));
        }
        if !self.was.is_still(&now) || (self.was.flags ^ now.flags) & SPECIAL != 0 {
            return Err(changed(&dir.child_path(name), "it is not what was compared"));
        }
        is_no_source(self.of, self.side, &now, dir, name)
    }

    /// The rows of what is in it, by the names on this side.
    fn kids(&self) -> HashMap<Text, (u32, Side)> {
        let data = self.of.data();
        let node = &data.nodes[self.row as usize];
        let kids = node.kids.0..node.kids.0 + node.kids.1;
        kids.filter_map(|kid| {
            let node = &data.nodes[kid as usize];
            Some((node.names[self.side].clone()?, (kid, node.sides[self.side].clone()?)))
        })
        .collect()
    }

    /// Is the entry `name` of `dir`, and all that is in it, what the compare
    /// saw?
    pub(super) fn is_all(&self, dir: &dyn Dir, name: &Text, look: &Look<'_>) -> Result<()> {
        let (entry, now) = self.was.as_now(dir, name, look.ctl)?;
        self.is_all_of(dir, &entry, now, look)
    }

    fn is_all_of(&self, dir: &dyn Dir, entry: &Entry, now: Side, look: &Look<'_>) -> Result<()> {
        (look.tick)()?;
        self.is_it(dir, &entry.name, now, look.moved)?;
        if !super::is_real_folder(entry) {
            return look.reads.map_or(Ok(()), |job| holds(self.of, self.was, dir, &entry.name, job));
        }
        let sub = dir.open_dir(&entry.name, false, look.ctl)?;
        let known = number_of(&*sub);
        if known.is_some() && known != self.was.dev.zip(self.was.ino) {
            return Err(changed(&dir.child_path(&entry.name), "another folder has the name"));
        }
        let mut kids = self.kids();
        let look = &Look { moved: false, ..*look };
        for entry in super::list_all(&*sub, look.ctl)? {
            let (row, was) = kids.remove(&entry.name).ok_or_else(|| changed(&sub.child_path(&entry.name), "it was not there"))?;
            let kid = Seen { was: &was, row, ..*self };
            // (a listing of Windows can have an old size and an old time of a
            // file, or not tell which one it is: the file is asked itself; and a
            // listing never has the text of a link)
            let asked = known.is_some() && !super::is_real_folder(&entry) && (cfg!(windows) || entry.stat.as_ref().is_none_or(|s| s.ino.is_none()));
            if asked || was.link.is_some() {
                kid.is_all(&*sub, &entry.name, look)?;
            } else {
                let now = Side::of(entry.flags, entry.stat.as_ref(), sub.in_archive());
                kid.is_all_of(&*sub, &entry, now, look)?;
            }
        }
        match kids.into_keys().next() {
            Some(name) => Err(changed(&sub.child_path(&name), "it is gone")),
            None => Ok(()),
        }
    }
}

/// `into-itself` when `now`, the entry `name` of `dir` on `side`, is the file
/// the other side is read from.
fn is_no_source(of: &Compared, side: usize, now: &Side, dir: &dyn Dir, name: &Text) -> Result<()> {
    let is = !dir.in_archive() && of.data().roots[1 - side].archive.as_ref().is_some_and(|file| file.is(now));
    if is { Err(Error::new(Code::Other(INTO_ITSELF)).with_path(&dir.child_path(name)).with_detail("the other side is read from it")) } else { Ok(()) }
}

/// Does the file `name` of `dir` hold what it held at the compare `of`? Asked
/// with the option `verify` only; `changed` when not.
fn holds(of: &Compared, was: &Side, dir: &dyn Dir, name: &Text, job: &Job) -> Result<()> {
    if !of.rules.verify || was.is_folder() || was.link.is_some() {
        return Ok(());
    }
    let path = dir.child_path(name);
    let Some(sum) = &was.sum else { return Err(changed(&path, "it was not read by the compare")) };
    let mut reader = dir.open_read(name, false, &job.ctl)?;
    let is_other = |reader: &dyn Reader| reader.stat().is_some_and(|now| !was.is_still(&Side::of(was.flags, Some(&now), dir.in_archive())));
    if is_other(&*reader) {
        return Err(changed(&path, "it is not what was compared"));
    }
    let (now, _) = content::digest(job, &mut *reader, &path, of.rules.chunk)?;
    if now != **sum {
        return Err(changed(&path, "it does not hold what was compared"));
    }
    if is_other(&*reader) {
        return Err(changed(&path, "it changed while it was read"));
    }
    Ok(())
}

/// Is `e` the word of a place that cannot hold a link, or of a system that
/// does not let this account make one? The error for the log then.
fn no_link(e: &Error, local: bool) -> Option<Error> {
    // (Linux: EPERM is what a file system without links says, symlink(2);
    // Windows: ERROR_INVALID_FUNCTION and ERROR_NOT_SUPPORTED)
    let none = e.code == Code::Unsupported || (local && (e.errno == 1 || (cfg!(windows) && e.errno == 50)));
    if e.code == Code::Other(NO_PRIVILEGE) {
        Some(e.clone())
    } else {
        none.then(|| Error { code: Code::Other(NO_LINKS), ..e.clone() })
    }
}

/// A folder that a file of `row` takes the place of.
pub(super) struct Clears {
    of: std::sync::Arc<Compared>,
    was: Side,
    step: Step,
    about: Text,
    /// The provider of the side.
    scheme: String,
}

/// Does the system tell which entry of `dir` it is, and nobody knows which it
/// was?
fn is_unknown(was: &Side, dir: &dyn Dir) -> bool {
    number_of(dir).is_some() && (was.dev.is_none() || was.ino.is_none())
}

/// Takes the entry `name` of `dir` away, which is what `was` says; `seen` are its
/// facts at the look the caller had just now. Where entries have numbers the look
/// and the removal go by them (`Dir::remove_seen`), and an entry without one stays.
/// Where a place has none at all (a server, some shares), it is looked at once more,
/// and what it tells has to be what it was: the kind, what a link holds, the size,
/// the time. A share takes a file or a link away as what that look found
/// (`Dir::remove_same`). On a server, which has only the path, the folders on the way
/// are looked at last (`Dir::check_place`, which its calls ask). An empty folder is
/// told by its kind; one that is not empty stays. In an archive nobody else is at
/// work.
pub(super) fn take(dir: &dyn Dir, name: &Text, was: &Side, seen: &Stat, folder: bool, ctl: &Control) -> Result<()> {
    if !dir.in_archive() {
        if number_of(dir).is_some() || was.ino.is_some() || seen.ino.is_some() {
            return dir.remove_seen(name, seen, folder, ctl);
        }
        let (entry, now) = was.as_now(dir, name, ctl)?;
        let told = folder || was.link.is_some() || was.size.is_some() || was.mtime_ns.is_some();
        if !told || !was.is_still(&now) || (was.flags ^ now.flags) & SPECIAL != 0 {
            return Err(changed(&dir.child_path(name), "it is not what was compared"));
        }
        if !folder && !dir.untrusted() {
            return dir.remove_same(name, &entry.stat.unwrap_or_default(), ctl);
        }
    }
    if folder { dir.rmdir(name, ctl) } else { dir.remove(name, ctl) }
}

/// Is what `now` tells the link that was made: `text`, asked for as the kind
/// `asked` after a link of the kind `of`?
fn is_made(now: &Side, text: &Text, asked: LinkKind, of: LinkKind) -> bool {
    let made = compare::Link { text: text.clone(), kind: of };
    now.link.as_ref().is_some_and(|link| made.is(link) && (link.kind == LinkKind::Symbolic || link.kind == asked))
}

/// Is what is open the source `was`?
pub(super) fn is_source(was: &Side, reader: &dyn Reader, dir: &dyn Dir) -> bool {
    reader.stat().is_some_and(|now| was.is_still(&Side::of(was.flags, Some(&now), dir.in_archive())))
}

/// The error for a source that is not what the compare saw.
pub(super) fn other_source(path: &Text) -> Error {
    changed(path, "the source is not what was compared")
}

/// Is `sum`, of what was read of the source, the one the compare kept, where
/// it kept one?
pub(super) fn is_sum(was: &Side, sum: Option<[u8; 32]>) -> bool {
    was.sum.as_ref().is_none_or(|want| sum.is_some_and(|sum| sum == **want))
}

/// A row, as the steps need it.
struct RowFacts {
    parent: u32,
    depth: u32,
    names: [Option<Text>; 2],
    sides: [Option<Side>; 2],
}

impl<'a> Run<'a> {
    pub(super) fn sync(&mut self, plan: &Plan) -> Result<()> {
        let job = self.job;
        let of = plan.of().clone();
        if of.is_stale() {
            return Err(void("a job changed something in the compared places"));
        }
        let writes = [0, 1].map(|side| plan.steps.iter().any(|s| s.to == side));
        if plan.steps.is_empty() {
            return Ok(());
        }
        let mut sides = self.open_sides(&of, writes)?;
        let info = plan.info();
        let trash = self.o().trash;
        let files = if trash { info.deletes } else { info.delete_files };
        // what is read again of what is replaced and of what goes
        let again = if !info.verify {
            0
        } else {
            let data = of.data();
            let read = |step: &Step| {
                let there = data.nodes[step.row as usize].sides[step.to].as_ref();
                match step.act {
                    Act::Replace => there.and_then(|side| side.size).unwrap_or(0),
                    Act::Delete if !trash && there.is_some_and(Side::is_folder) => step.bytes.saturating_mul(2),
                    Act::Delete => step.bytes,
                    _ => 0,
                }
            };
            plan.steps.iter().fold(0u64, |sum, step| sum.saturating_add(read(step)))
        };
        job.update(|c| {
            c.files_total = Some(info.folders + info.copies + info.replaces + info.links + info.relinks + files);
            c.bytes_total = Some(info.copy_bytes.saturating_add(if trash { 0 } else { info.delete_bytes }).saturating_add(again));
        });
        let mut first: Option<&Step> = None;
        for (n, step) in plan.steps.iter().enumerate() {
            job.checkpoint()?;
            job.seam("step", &Text::from(step.act.as_str()));
            // what goes for the entry of the next step goes with that one
            let next = plan.steps.get(n + 1);
            if step.act.deletes() && next.is_some_and(|next| !next.act.deletes() && (next.row, next.to) == (step.row, step.to)) {
                first = Some(step);
                continue;
            }
            let mut gone = false;
            let done = self.step(&of, &mut sides, step, first.take(), &mut gone);
            if gone {
                self.synced.push((n - 1, None));
            }
            if let Some(now) = done? {
                self.synced.push((n, now));
            }
        }
        for side in [0, 1] {
            self.leave_folders(&mut sides, side, 0);
        }
        Ok(())
    }

    /// Opens both sides, those that are written to first: in an archive the
    /// other one is then seen as this job leaves it.
    fn open_sides(&mut self, of: &Compared, writes: [bool; 2]) -> Result<Sides> {
        let job = self.job;
        let roots = of.data().roots.clone();
        let files = || [0, 1].map(|side| compare::archive_file(job.shared(), &job.spec.sources[side], &job.through.sources[side], &job.ctl));
        let same = |now: &[Option<compare::ArchiveFile>; 2]| {
            for side in [0, 1] {
                let same = match (&roots[side].archive, &now[side]) {
                    (Some(was), Some(now)) => was.facts.is_still(&now.facts),
                    (None, None) => true,
                    _ => false,
                };
                if !same {
                    return Err(void("the archive was changed").with_path(&job.spec.sources[side].to_text()));
                }
            }
            Ok(())
        };
        same(&files())?;
        let mut open: [Option<Box<dyn Dir>>; 2] = [None, None];
        for side in if writes[1] { [1, 0] } else { [0, 1] } {
            self.away = job.through.sources[side].clone();
            let dir = self.folder(&job.spec.sources[side], writes[side])?;
            if !roots[side].in_archive && dir.identity() != roots[side].id {
                return Err(void("another folder is there now").with_path(&job.spec.sources[side].to_text()));
            }
            open[side] = Some(dir);
        }
        let [Some(left), Some(right)] = open else { return Err(Error::new(Code::Internal)) };
        // (what is open now was opened between two looks that found the same)
        let now = files();
        same(&now)?;
        if compare::overlaps([&job.spec.sources[0], &job.spec.sources[1]], [&*left, &*right], [now[0].as_ref(), now[1].as_ref()]) {
            return Err(compare::into_itself(&job.spec.sources[0]));
        }
        let offset = i128::from(of.rules.offset) * 1_000_000_000;
        let shifts = [Shift { ns: offset, now: false }, Shift { ns: -offset, now: offset != 0 }];
        Ok(Sides { ways: [Way::new(left), Way::new(right)], made: Default::default(), lost: Default::default(), shifts })
    }

    /// Closes the folders of a side beyond the outermost `keep`. One that the
    /// run made gets the times and the mode of its source now.
    fn leave_folders(&mut self, sides: &mut Sides, side: usize, keep: usize) {
        while let Some((row, dir)) = sides.ways[side].close(keep) {
            let Some((_, _, source)) = sides.made[side].get(&row) else { continue };
            self.shift = sides.shifts[side];
            let mut attrs = self.kept_attrs(source.as_ref(), &*sides.ways[1 - side].root, &*sides.ways[side].root);
            if attrs.mode.is_none() {
                attrs.mode = self.mode_of_new(&*dir, &self.job.spec.sources[side].scheme);
            }
            if !attrs.is_empty() {
                if let Err(e) = dir.set_own_attrs(&attrs, &self.ctl) {
                    let path = super::location_text(&self.job.spec.sources[side].scheme, dir.path());
                    self.job.log(crate::jobs::LogKind::Note, "attrs", &path, e.errno, Some(e.code.as_str()));
                }
            }
        }
    }

    /// Opens the folder of the row `parent` on `side`. False: it is not to be
    /// come to, and the step about `path` is over.
    fn reach_folder(&mut self, of: &Compared, sides: &mut Sides, side: usize, parent: u32, path: &Text) -> Result<bool> {
        if parent == sides.ways[side].at() {
            return Ok(true);
        }
        let steps: Vec<Folder> = {
            let made = &sides.made[side];
            of.data().steps(parent, side, |row| made.get(&row).map(|(name, facts, _)| (name.clone(), facts.clone())))
        };
        let common = sides.ways[side].common(&steps);
        self.leave_folders(sides, side, common);
        if steps.iter().any(|s| sides.lost[side].contains(&s.id)) {
            let why = Error::new(Code::Other(SKIPPED)).with_detail("the folder it is in could not be come to");
            self.leave_for(&why, path);
            return Ok(false);
        }
        loop {
            self.job.checkpoint()?;
            let Err((row, e)) = sides.ways[side].go(&steps, &self.ctl) else { return Ok(true) };
            let about = e.path.clone().map(|p| super::location_text(&self.job.spec.sources[side].scheme, &p)).unwrap_or_else(|| path.clone());
            if let super::Decision::Skip = self.on_error(e, &about)? {
                sides.lost[side].insert(row);
                return Ok(false);
            }
        }
    }

    /// Does one step. What is there now when it was done: the name and the
    /// facts, or nothing after a delete. `first`: the delete that makes room for
    /// it; `gone` says whether that was done.
    #[allow(clippy::type_complexity)]
    fn step(&mut self, of: &std::sync::Arc<Compared>, sides: &mut Sides, step: &Step, first: Option<&Step>, gone: &mut bool) -> Result<Option<Option<(Text, Side)>>> {
        let job = self.job;
        let (to, from) = (step.to, 1 - step.to);
        let (facts, places) = {
            let data = of.data();
            let node = &data.nodes[step.row as usize];
            let text = |side| data.place(step.row, side).map(|loc| loc.to_text()).unwrap_or_else(|| node.name().clone());
            (RowFacts { parent: node.parent, depth: u32::from(node.depth), names: node.names.clone(), sides: node.sides.clone() }, [text(0), text(1)])
        };
        job.update(|c| c.come_to(&places[if step.act.deletes() { to } else { from }]));
        let about = &places[to];
        let schemes = [0, 1].map(|side| job.spec.sources[side].scheme.clone());
        if step.act.deletes() {
            (self.src_scheme, self.dst_scheme) = (schemes[to].clone(), String::new());
            if !self.reach_folder(of, sides, to, facts.parent, about)? {
                return Ok(None);
            }
            // (a run that filled the folder has it open, and it is in the way)
            let (Some(name), Some(was)) = (&facts.names[to], &facts.sides[to]) else { return Ok(None) };
            let done = self.delete_step(of, sides.ways[to].here(), name, was, step, about)?;
            return Ok(done.then_some(None));
        }
        (self.src_scheme, self.dst_scheme) = (schemes[from].clone(), schemes[to].clone());
        let done = self.reach_folder(of, sides, to, facts.parent, about)? && self.reach_folder(of, sides, from, facts.parent, about)?;
        let (Some(name), Some(was)) = (&facts.names[from], &facts.sides[from]) else { return Ok(None) };
        if let (true, Some(first), Some(there), Some(name_there)) = (done, first, &facts.sides[to], &facts.names[to]) {
            let clears = Clears { of: of.clone(), was: there.clone(), step: *first, about: about.clone(), scheme: schemes[to].clone() };
            let (source, here) = (sides.ways[from].here(), sides.ways[to].here());
            // (a link is made before anything goes for it, in an archive too)
            if step.act == Act::Folder || (here.in_archive() && step.act != Act::MakeLink) {
                let opens = self.guarded(&places[from], |run| {
                    run.source_now(source, name, was)?;
                    if step.act == Act::Folder {
                        return source.open_dir(name, was.is_followed(), &run.ctl).map(drop);
                    }
                    let reader = source.open_read(name, was.is_followed(), &run.ctl)?;
                    if is_source(was, &*reader, source) { Ok(()) } else { Err(other_source(&source.child_path(name))) }
                })?;
                if opens.is_none() || !self.clear_for(&clears, here, name_there)? {
                    sides.lost[to].insert(step.row);
                    return Ok(None);
                }
                *gone = std::mem::take(&mut self.cleared);
            } else {
                self.clears = Some(clears);
            }
        }
        let clears = self.clears.is_some();
        let done = if !done {
            None
        } else if step.act == Act::Folder {
            self.folder_step(sides, step, name, was, about)?
        } else {
            let there = facts.names[to].as_ref().zip(facts.sides[to].as_ref());
            let done = match &was.link {
                Some(link) => self.link_step(sides, step, name, was, link, there, facts.depth, &places),
                None => self.copy_step(of, sides, step, name, was, there, &places),
            };
            *gone |= clears && std::mem::take(&mut self.cleared);
            self.clears = None;
            done?
        };
        if done.is_none() && step.act == Act::Folder {
            sides.lost[to].insert(step.row);
        }
        Ok(done.map(Some))
    }

    /// The source `name` of `dir` as it is now, when it is what was compared.
    fn source_now(&self, dir: &dyn Dir, name: &Text, was: &Side) -> Result<Entry> {
        let (entry, mut now) = was.as_now(dir, name, &self.ctl)?;
        if is_unknown(was, dir) {
            return Err(changed(&dir.child_path(name), "it could not be looked at when the plan was made"));
        }
        now.flags |= was.flags & LINK;
        if entry.flags & SPECIAL != 0 || (entry.is_link() && !was.is_link()) || !was.is_still(&now) {
            return Err(other_source(&dir.child_path(name)));
        }
        Ok(entry)
    }

    /// The error for a source that could not be opened (`e`): in a sync
    /// `changed` when it is not what was compared, a link or a folder say.
    pub(super) fn not_the_source(&self, dir: &dyn Dir, name: &Text, e: Error) -> Error {
        let Some(was) = &self.source else { return e };
        match self.source_now(dir, name, was) {
            Err(other) if other.code == Code::Other(CHANGED) => other,
            _ => e,
        }
    }

    /// Nothing is to have the name: the compare saw nothing there.
    fn is_free(&self, dir: &dyn Dir, name: &Text) -> Result<()> {
        match stat_opt(dir, name, &self.ctl)? {
            None => Ok(()),
            Some(_) => Err(Error::new(Code::Exists).with_path(&dir.child_path(name)).with_detail("something has the name that was not there")),
        }
    }

    fn folder_step(&mut self, sides: &mut Sides, step: &Step, name: &Text, was: &Side, about: &Text) -> Result<Option<(Text, Side)>> {
        let (source, here) = (sides.ways[1 - step.to].here(), sides.ways[step.to].here());
        let Some(name_there) = self.good_name(about, here, name.clone())? else { return Ok(None) };
        self.goes_to(&self.dst_text(here, &name_there));
        let made = self.guarded(about, |run| {
            let entry = run.source_now(source, name, was)?;
            run.is_free(here, &name_there)?;
            let open = here.mkdir_private(&name_there, &run.ctl)?;
            run.note_open(open, about);
            let new = here.open_dir(&name_there, false, &run.ctl)?;
            let (dev, ino) = number_of(&*new).unzip();
            Ok((Side { flags: crate::provider::DIR, dev, ino, ..Side::default() }, entry.stat))
        })?;
        let Some((facts, stat)) = made else { return Ok(None) };
        self.job.update(|c| c.files_done += 1);
        sides.made[step.to].insert(step.row, (name_there.clone(), facts.clone(), stat));
        Ok(Some((name_there, facts)))
    }

    #[allow(clippy::too_many_arguments)]
    fn copy_step(&mut self, of: &std::sync::Arc<Compared>, sides: &Sides, step: &Step, name: &Text, was: &Side, there: Option<(&Text, &Side)>, places: &[Text; 2]) -> Result<Option<(Text, Side)>> {
        let (source, here) = (sides.ways[1 - step.to].here(), sides.ways[step.to].here());
        let about = &places[step.to];
        let replaced = there.filter(|_| step.act == Act::Replace);
        let name_there = match replaced {
            Some((name, _)) => name.clone(),
            None => match self.good_name(&places[1 - step.to], here, name.clone())? {
                Some(name) => name,
                None => return Ok(None),
            },
        };
        let looked = self.guarded(about, |run| {
            let entry = run.source_now(source, name, was)?;
            // (whether the name is free is asked where the file is written)
            let Some((_, old)) = replaced else { return Ok((entry, Saw::Nothing)) };
            let now = here.stat(&name_there, false, &run.ctl)?;
            let facts = Side::of(now.flags, now.stat.as_ref(), here.in_archive());
            if now.flags & SPECIAL != 0 || !old.is_still(&facts) {
                return Err(changed(&here.child_path(&name_there), "it is not what was compared"));
            }
            is_no_source(of, step.to, &facts, here, &name_there)?;
            // (the numbers of an entry of an archive are new each time it is
            // opened; those of now stand for the entry that was just looked at)
            let target = if here.in_archive() { Side::of(now.flags, now.stat.as_ref(), false).target() } else { old.target() };
            Ok((entry, Saw::Entry(target)))
        })?;
        let Some((entry, saw)) = looked else { return Ok(None) };
        self.step = Some(saw);
        // (with `verify` it is read again when the new one is written)
        self.old = replaced.filter(|_| of.rules.verify).map(|(_, old)| old.clone());
        self.compared = Some(of.clone());
        // (not every listing tells what a file is, FAT for one: the look just now
        // did)
        let now = Side::of(entry.flags, entry.stat.as_ref(), source.in_archive());
        self.source = Some(Side { dev: was.dev.or(now.dev), ino: was.ino.or(now.ino), change_ns: was.change_ns.or(now.change_ns), ..was.clone() });
        self.shift = sides.shifts[step.to];
        self.written = None;
        let done = self.file_entry(source, name, &entry, here, name_there.clone(), false, false);
        let written = self.written.take();
        (self.step, self.source, self.old, self.compared) = (None, None, None, None);
        if done? == Out::Left {
            return Ok(None);
        }
        // (an answer may have given the file another name: it is not the row's)
        let now = stat_opt(here, &name_there, &self.ctl).ok().flatten();
        let facts = now.map(|now| Side { sum: was.sum.clone(), ..Side::of(now.flags, now.stat.as_ref(), here.in_archive()) });
        // (nor is another program's file that has it by now: by the number the part
        // file had, where a new name leaves a file its number, and else by the size)
        let written = written.filter(|_| here.keeps_numbers());
        let is_ours = |now: &Side| written.is_none() || now.dev.zip(now.ino) == written;
        Ok(facts.filter(|now| (now.size == was.size || was.size.is_none()) && is_ours(now)).map(|facts| (name_there, facts)))
    }

    /// Does the file the step in hand replaces hold what it held at the
    /// compare? Asked before the new one is written (`before`) and when it is; the
    /// place says which of the two is the one that reads it.
    pub(super) fn old_holds(&self, dir: &dyn Dir, name: &Text, before: bool) -> Result<()> {
        // (a server that reads from anywhere in a file has a channel for each: it
        // can read one while another is written)
        let one_at_a_time = dir.untrusted() && !dir.in_archive() && !dir.caps().has(Caps::RANDOM_READ);
        match (&self.old, &self.compared) {
            (Some(was), Some(of)) if before == one_at_a_time => holds(of, was, dir, name, self.job),
            _ => Ok(()),
        }
    }

    /// Makes the link `link`, which the compare found in the source `was`, or
    /// puts it in the place of the link it compared it with (module text).
    #[allow(clippy::too_many_arguments)]
    fn link_step(&mut self, sides: &Sides, step: &Step, name: &Text, was: &Side, link: &compare::Link, there: Option<(&Text, &Side)>, depth: u32, places: &[Text; 2]) -> Result<Option<(Text, Side)>> {
        let clears = self.clears.take();
        let (source, here) = (sides.ways[1 - step.to].here(), sides.ways[step.to].here());
        let about = &places[step.to];
        let local = self.job.spec.sources[step.to].scheme == LOCAL && !here.in_archive();
        let replaced = there.filter(|_| step.act == Act::ReplaceLink);
        let name_there = match replaced {
            Some((name, _)) => name.clone(),
            None => match self.good_name(&places[1 - step.to], here, name.clone())? {
                Some(name) => name,
                None => return Ok(None),
            },
        };
        self.goes_to(&self.dst_text(here, &name_there));
        let text = if checks_link(source, here) { safe_link(&link.text, depth, here) } else { Some(link.text.clone()) };
        let Some(text) = text else {
            self.job.update(|c| c.errors += 1);
            self.job.log(LogKind::Error, UNSAFE_LINK, about, 0, Some("the link leads outside the folder"));
            return Ok(None);
        };
        self.shift = sides.shifts[step.to];
        // nothing is at the name: the link gets it at once
        let at_once = replaced.is_none() && clears.is_none();
        let new = if at_once { name_there.clone() } else { beside(&name_there, NEW_SUFFIX) };
        let made = loop {
            self.job.checkpoint()?;
            let e = match self.new_link(source, name, was, link, here, replaced, &text, &new) {
                Ok(made) => break made,
                Err(e) => e,
            };
            if let Some(why) = no_link(&e, local) {
                self.leave_for(&why, about);
                return Ok(None);
            }
            if let Decision::Skip = self.on_error(e, about)? {
                return Ok(None);
            }
        };
        if !at_once {
            let put = self.put_link(here, &new, &name_there, clears.as_ref().zip(there.map(|(name, _)| name)), replaced.map(|(_, old)| old), about);
            if !matches!(put, Ok(true)) {
                let at = self.dst_text(here, &new);
                if clears.is_some() && self.cleared {
                    // (what had the name is gone: the link is all there is of the step)
                    let empty = matches!(stat_opt(here, &name_there, &Control::new()), Ok(None));
                    let why = if empty { "what had the name is deleted, and nothing has it now" } else { "what had the name is deleted" };
                    self.job.log(LogKind::Note, NOT_PLACED, &at, 0, Some(why));
                    return put.map(|_| None);
                }
                // (as itself: another entry that has the name by now stays)
                let (facts, now) = &made.1;
                if let Err(e) = take(here, &new, now, facts, false, &Control::new()) {
                    self.job.log(LogKind::Note, e.code.as_str(), &at, e.errno, Some("the new link stays under this name"));
                }
                return put.map(|_| None);
            }
        }
        // (another program can have put its own entry there: the row is then not
        // what this step made it)
        self.job.seam("linked", &self.dst_text(here, &name_there));
        let path = here.child_path(&name_there);
        let there = was.as_now(here, &name_there, &Control::new()).and_then(|(_, now)| {
            if is_made(&now, &text, made.0, link.kind) { Ok(now) } else { Err(changed(&path, "it is not the link that was made")) }
        });
        match there {
            Ok(now) => {
                self.job.update(|c| c.files_done += 1);
                Ok(Some((name_there, now)))
            }
            Err(e) => {
                self.job.update(|c| c.errors += 1);
                self.job.log_error(LogKind::Error, &e, about);
                Ok(None)
            }
        }
    }

    /// Makes the link under the name `new` of `here`, when the source and what
    /// it replaces are what was compared. The kind that was asked for, and what
    /// was made then: its facts, and what a look tells of it.
    #[allow(clippy::too_many_arguments)]
    fn new_link(&mut self, source: &dyn Dir, name: &Text, was: &Side, link: &compare::Link, here: &dyn Dir, replaced: Option<(&Text, &Side)>, text: &Text, new: &Text) -> Result<(LinkKind, (Stat, Side))> {
        let entry = self.source_now(source, name, was)?;
        match replaced {
            Some((name, old)) => self.source_now(here, name, old).map(drop).map_err(|e| Error { detail: e.detail.map(|_| "it is not what was compared".to_string()), ..e })?,
            None => {}
        }
        self.job.seam("link", &self.dst_text(here, new));
        let kind = as_source(link.kind, &entry);
        here.link(kind, text, new, &self.ctl)?;
        let times = self.kept_attrs(entry.stat.as_ref(), source, here);
        let times = Attrs { mtime_ns: times.mtime_ns, atime_ns: times.atime_ns, ..Attrs::default() };
        if !times.is_empty() {
            // (a nicety, and not every system sets the times of a link)
            let _ = here.set_attrs(new, &times, false, &self.ctl);
        }
        // (what cannot be looked at, or is another link, is not taken away later:
        // the facts say nothing then)
        let made = was.as_now(here, new, &Control::new()).ok().filter(|(_, now)| is_made(now, text, kind, link.kind));
        let made = made.map(|(entry, now)| (entry.stat.unwrap_or_default(), now));
        Ok((kind, made.unwrap_or_else(|| (Stat::default(), Side { flags: SPECIAL, ..Side::default() }))))
    }

    /// Gives the link `new` of `here` the name `name`. What `clears` says goes
    /// before that, or `old`, the link that has the name, after it. False: an
    /// error was skipped, and what has the name has it still, unless it is what
    /// `clears` says.
    fn put_link(&mut self, here: &dyn Dir, new: &Text, name: &Text, clears: Option<(&Clears, &Text)>, old: Option<&Side>, about: &Text) -> Result<bool> {
        if let Some((clears, there)) = clears {
            if !self.clear_for(clears, here, there)? {
                return Ok(false);
            }
            // (the name is free now: no cancel comes between, and an error is asked
            // about below)
            self.job.seam("put", &here.child_path(name));
            if here.rename_to(new, here, name, false, &Control::new()).is_ok() {
                return Ok(true);
            }
        }
        let put = self.guarded(about, |run| {
            let Some(old) = old else { return here.rename_to(new, here, name, false, &run.ctl) };
            let aside = beside(name, OLD_SUFFIX);
            here.rename_to(name, here, &aside, false, &run.ctl)?;
            // not to be stopped half way: the calls below do not take a cancel
            let ctl = Control::new();
            let path = here.child_path(name);
            run.job.seam("aside", &path);
            let found = old.as_now(here, &aside, &ctl).and_then(|(entry, now)| {
                if old.is_still(&Side { change_ns: None, ..now }) { Ok(entry) } else { Err(changed(&path, "it is not what was compared")) }
            });
            let put = found.and_then(|entry| here.rename_to(new, here, name, false, &ctl).map(|()| entry));
            let entry = match put {
                Ok(entry) => entry,
                Err(e) => {
                    if let Err(back) = here.rename_to(&aside, here, name, false, &ctl) {
                        // it is not lost: it has the other name, and the log says so
                        run.job.log(LogKind::Note, back.code.as_str(), &run.dst_text(here, &aside), back.errno, Some("what had the name is kept under this name"));
                    }
                    return Err(Error { path: Some(path), ..e });
                }
            };
            if let Err(e) = take(here, &aside, &Side { change_ns: None, ..old.clone() }, &entry.stat.unwrap_or_default(), false, &ctl) {
                run.job.update(|c| c.errors += 1);
                run.job.log(LogKind::Error, e.code.as_str(), &run.dst_text(here, &aside), e.errno, Some("what had the name is kept under this name"));
            }
            Ok(())
        })?;
        Ok(put.is_some())
    }

    /// Takes away what is in the place of the entry of a step. False: it stays.
    pub(super) fn clear_for(&mut self, clears: &Clears, dir: &dyn Dir, name: &Text) -> Result<bool> {
        // (the texts and the rules of a delete, not those of the copy)
        let scheme = std::mem::replace(&mut self.src_scheme, clears.scheme.clone());
        let (step, source) = (self.step.take(), self.source.take());
        let done = self.delete_step(&clears.of, dir, name, &clears.was, &clears.step, &clears.about);
        (self.src_scheme, self.step, self.source) = (scheme, step, source);
        self.cleared = matches!(done, Ok(true));
        done
    }

    fn delete_step(&mut self, of: &Compared, dir: &dyn Dir, name: &Text, was: &Side, step: &Step, about: &Text) -> Result<bool> {
        let seen = Seen { of, was, row: step.row, side: step.to };
        // (a folder that goes for good is read as a whole first; what goes to
        // the trash is read right before it goes there, `to_trash`)
        let whole = was.is_folder();
        let look = |run: &mut Run<'a>, reads: bool| {
            let job = run.job;
            seen.is_all(dir, name, &Look { ctl: &run.ctl, tick: &|| job.checkpoint(), moved: false, reads: Some(job).filter(|_| reads) })
        };
        let trash = self.o().trash;
        if self.guarded(about, |run| look(run, whole && !trash))?.is_none() || self.keeps_mounts(dir, name)? {
            return Ok(false);
        }
        if trash {
            match self.to_trash(dir, name, Some(&seen))? {
                Trashed::Done => {
                    self.job.update(|c| c.files_done += 1);
                    return Ok(true);
                }
                Trashed::Skip => return Ok(false),
                Trashed::Delete => {
                    // (the question may have waited for long)
                    if self.keeps_new_mounts(dir, name, false)? || self.guarded(about, |run| look(run, whole))?.is_none() {
                        return Ok(false);
                    }
                    self.job.update(|c| c.files_total = c.files_total.map(|t| t.saturating_sub(1).saturating_add(step.files)));
                }
            }
        }
        let mut gone = Vec::new();
        let out = self.clear(&seen, dir, name, 0, &mut gone);
        if !matches!(out, Ok(Cleared::Gone)) && !gone.is_empty() {
            // (it is not in the trash: the log is what is left of it)
            let mut text = format!("deleted before that: {}", gone.len());
            for path in gone.iter().take(TOLD) {
                text.push('\n');
                text.push_str(&crate::sniff::shown(path, usize::MAX));
            }
            if gone.len() > TOLD {
                text.push_str("\n...");
            }
            self.job.log(LogKind::Note, CHANGED, about, 0, Some(&text));
        }
        Ok(matches!(out?, Cleared::Gone))
    }

    /// Removes for good what `seen` says, by its rows and not by what is there.
    /// Each entry is looked at right before it goes, at every try, and goes only
    /// as what was looked at (`take`). In a folder what no row has is
    /// looked for before anything goes. `gone`: the paths of what went.
    fn clear(&mut self, seen: &Seen<'_>, dir: &dyn Dir, name: &Text, depth: u32, gone: &mut Vec<Text>) -> Result<Cleared> {
        let path = self.src_text(dir, name);
        self.job.update(|c| c.come_to(&path));
        loop {
            self.job.checkpoint()?;
            let e = match self.clear_once(seen, dir, name, depth, gone) {
                Ok(out) => return Ok(out),
                Err(e) => e,
            };
            let stop = matches!(e.code, Code::Other(CHANGED | INTO_ITSELF));
            match self.on_error(e, &path)? {
                Decision::Retry => continue,
                Decision::Skip if stop => return Ok(Cleared::Stopped),
                Decision::Skip => return Ok(Cleared::Left),
            }
        }
    }

    fn clear_once(&mut self, seen: &Seen<'_>, dir: &dyn Dir, name: &Text, depth: u32, gone: &mut Vec<Text>) -> Result<Cleared> {
        let path = self.src_text(dir, name);
        let (entry, now) = seen.was.as_now(dir, name, &self.ctl)?;
        let facts = entry.stat.clone().unwrap_or_default();
        if let Some(e) = self.other_mount(dir, name, facts.dev, None, depth == 0) {
            return self.keep_mount(e, dir, name).map(|()| Cleared::Left);
        }
        seen.is_it(dir, name, now, false)?;
        let ctl = self.ctl.clone();
        let remove = |folder: bool| take(dir, name, seen.was, &facts, folder, &ctl);
        if !super::is_real_folder(&entry) {
            holds(seen.of, seen.was, dir, name, self.job)?;
            self.job.seam("delete", &path);
            remove(false)?;
            self.job.update(|c| {
                c.files_done += 1;
                c.bytes_done = c.bytes_done.saturating_add(facts.size.filter(|_| seen.was.link.is_none()).unwrap_or(0));
            });
            gone.push(path);
            return Ok(Cleared::Gone);
        }
        self.job.seam("enter", &path);
        let sub = dir.open_dir(name, false, &self.ctl)?;
        if !dir.in_archive() && number_of(&*sub) != facts.dev.zip(facts.ino) {
            return Err(changed(&dir.child_path(name), "another folder has the name"));
        }
        if let Some(e) = self.other_mount(dir, name, sub.identity().map(|id| id.0), Some(&*sub), depth == 0) {
            return self.keep_mount(e, dir, name).map(|()| Cleared::Left);
        }
        let mut rows = seen.kids();
        let mut kids = Vec::new();
        for entry in super::list_all(&*sub, &self.ctl)? {
            let row = rows.remove(&entry.name).ok_or_else(|| changed(&sub.child_path(&entry.name), "it was not there"))?;
            kids.push((entry.name, row));
        }
        // (a row that has nothing here any more is no harm: nothing goes for it)
        let mut all = true;
        for (name, (row, was)) in kids {
            match self.clear(&Seen { was: &was, row, ..*seen }, &*sub, &name, depth + 1, gone)? {
                Cleared::Gone => {}
                Cleared::Left => all = false,
                Cleared::Stopped => return Ok(Cleared::Stopped),
            }
        }
        drop(sub);
        if !all {
            return Ok(Cleared::Left);
        }
        self.job.seam("leave", &path);
        match remove(true) {
            Ok(()) => {}
            Err(e) if e.code == Code::NotEmpty => return Err(changed(&dir.child_path(name), "something came into it that was not there")),
            Err(e) => return Err(e),
        }
        gone.push(path);
        Ok(Cleared::Gone)
    }

    /// After the archives were written, or were not: which steps were done.
    pub(super) fn settle(&mut self, plan: &Plan, good: bool) {
        let real = |side: usize| self.job.spec.sources[side].scheme == LOCAL;
        self.synced.retain(|(n, _)| good || plan.steps.get(*n).is_some_and(|s| real(s.to)));
        plan.of().settle(plan, &self.synced);
    }
}

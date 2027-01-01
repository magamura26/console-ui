//! The job of kind `rename`: many entries get new names, each in the folder
//! it is in.
//!
//! `new_names` has one name for each source (`rename::plan` computes them).
//! The sources may be in different folders; each folder is done by itself.
//!
//! Before anything is changed every folder is read and the whole list is
//! checked (`order`): every source is there, every new name can be a name
//! there, no two are the same and none belongs to an entry that keeps it.
//! When one check fails the job fails with that error and no entry has
//! another name than before. A source that has its new name already is done.
//!
//! The order. An entry whose new name is still held by another source waits
//! until that one is gone: in a chain (a to b, b to c) the last goes first.
//! In a ring (a and b exchanged, or longer) one entry steps aside under a
//! name of its own (`<start>~<16 hex digits>.connav-old`, as in a replace),
//! the others follow, and it gets its new name at the end. No rename ever
//! replaces an entry: the system is asked for one that fails when the name
//! is taken, so an entry that came since the check is safe.
//!
//! What a failure leaves. Outside a ring each rename is one step, so every
//! entry has its old name or its new one. When one is skipped, the entries
//! that wait for its name keep theirs, with the log line `exists` (left
//! out). A ring is done as a whole: when a step of it fails, the steps
//! before it are taken back, and only then the job asks what to do; so a
//! ring is as it was, or done. A cancel or a pause waits for the end of a
//! ring. Only when the way back fails too does an entry keep the name it
//! has at that moment: the log has a line (kind `error`) with its location
//! under that name, and the detail `KEPT` with the name it had. The job of
//! kind `parts` finds an entry that stepped aside and was left so, also
//! after the process was killed in the middle of a ring.
//!
//! The folders that are deepest go first, so a folder may be renamed in
//! one job with entries in it.
//!
//! A result is `(old location, new location)`, both as the folder was
//! called when the entry was renamed; the first `RESULT_KEEP` are kept.

use std::collections::HashMap;

use super::{beside, location_text, Decision, Run, OLD_SUFFIX, SKIPPED};
use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::events::Value;
use crate::jobs::{LogKind, RESULT_KEEP};
use crate::location::Location;
use crate::provider::{Caps, Control, Dir};
use crate::rename::Place;
use crate::text::Text;

/// The detail of the line about an entry that a failed ring left under
/// another name than its old or its new one.
const KEPT: &str = "is kept under this name; it was";

/// What the renames of one folder are, in the order they are done.
#[derive(Debug, PartialEq)]
enum Step {
    Move(usize),
    /// Each wants the name of the next, the last one that of the first.
    Ring(Vec<usize>),
}

/// The sources of one folder: old and new names.
struct Group {
    folder: Location,
    /// The links that may be passed on the way to the folder. (Rows of a
    /// temp panel in one folder may differ in this: they are two groups.)
    away: Allowed,
    items: Vec<(Text, Text)>,
}

/// The steps for `items`, given which other item holds the name each one
/// wants. An item is wanted by one other at most, so to go from holder to
/// holder ends at a free name, at an item that is dealt with, or where it
/// began.
fn steps(holder: &[Option<usize>]) -> Vec<Step> {
    let mut out = Vec::new();
    let mut done = vec![false; holder.len()];
    for first in 0..holder.len() {
        if done[first] {
            continue;
        }
        let mut path = vec![first];
        let mut at = first;
        done[first] = true;
        let ring = loop {
            match holder[at] {
                Some(next) if next == first => break path.len() > 1,
                Some(next) if !done[next] => {
                    done[next] = true;
                    path.push(next);
                    at = next;
                }
                _ => break false,
            }
        };
        if ring {
            out.push(Step::Ring(path));
        } else {
            out.extend(path.into_iter().rev().map(Step::Move));
        }
    }
    out
}

impl Run<'_> {
    pub(super) fn rename(&mut self) -> Result<()> {
        let job = self.job;
        let names = &self.o().new_names;
        let mut groups: Vec<Group> = Vec::new();
        let mut known: HashMap<Text, Vec<usize>> = HashMap::new();
        for ((loc, away), new) in self.sources().zip(names) {
            let text = loc.to_text();
            let folder = loc.parent().filter(|_| !loc.is_root()).ok_or_else(|| {
                Error::new(Code::InvalidArgument).with_path(&text).with_detail("a root is no entry of a folder")
            })?;
            let same = known.entry(folder.to_text()).or_default();
            let at = same.iter().copied().find(|&at| groups[at].away == *away).unwrap_or_else(|| {
                groups.push(Group { folder, away: away.clone(), items: Vec::new() });
                same.push(groups.len() - 1);
                groups.len() - 1
            });
            groups[at].items.push((loc.name(), new.clone()));
        }
        drop(known);
        // a folder is dealt with before it gets another name itself
        groups.sort_by_key(|g| std::cmp::Reverse(g.folder.path.len()));
        job.update(|c| c.files_total = Some(names.len() as u64));
        let mut open = Vec::with_capacity(groups.len());
        for group in groups {
            job.checkpoint()?;
            self.at_folder(&group);
            let dir = match self.folder(&group.folder, false) {
                // a link on the way leads away
                Err(e) if e.leads_away() => {
                    self.leave_all(&group, &e)?;
                    continue;
                }
                dir => dir?,
            };
            self.order(&*dir, &group.items)?;
            open.push(group);
        }
        let groups = open;
        for group in &groups {
            job.checkpoint()?;
            self.at_folder(group);
            // once more: the folder as it is now
            let text = group.folder.to_text();
            let ready = self.guarded(&text, |run| {
                let dir = match run.folder(&group.folder, true) {
                    // (a line for each source, not one for the folder)
                    Err(e) if e.leads_away() => return Ok(Err(e)),
                    dir => dir?,
                };
                let steps = run.order(&*dir, &group.items)?;
                Ok(Ok((dir, steps)))
            })?;
            match ready {
                Some(Ok((dir, steps))) => self.rename_in(&*dir, &group.items, steps)?,
                Some(Err(e)) => self.leave_all(group, &e)?,
                None => self.leave_all(group, &Error::new(Code::Other(SKIPPED)))?,
            }
        }
        Ok(())
    }

    fn leave_all(&mut self, group: &Group, why: &Error) -> Result<()> {
        for (old, _) in &group.items {
            let path = location_text(&group.folder.scheme, &group.folder.join(old)?.path);
            self.leave_for(why, &path);
        }
        Ok(())
    }

    fn at_folder(&mut self, group: &Group) {
        self.away = group.away.clone();
        self.src_scheme = group.folder.scheme.clone();
        self.dst_scheme = group.folder.scheme.clone();
        self.job.update(|c| c.current = group.folder.to_text());
    }

    /// Checks the renames `items` of the open folder `dir` and puts them in
    /// order (see the module text).
    fn order(&self, dir: &dyn Dir, items: &[(Text, Text)]) -> Result<Vec<Step>> {
        let place = Place { case_blind: dir.caps().has(Caps::CASE_BLIND), ..Place::default() };
        // what has each name now: a source by its number, None for another
        let mut there: HashMap<Text, Option<usize>> = HashMap::new();
        dir.list(&self.ctl, &mut |e| {
            self.job.checkpoint()?;
            there.insert(place.key(&e.name), None);
            Ok(())
        })?;
        for (i, (old, _)) in items.iter().enumerate() {
            match there.get_mut(&place.key(old)) {
                None => return Err(Error::new(Code::NotFound).with_path(&self.src_text(dir, old))),
                Some(who @ None) => *who = Some(i),
                Some(Some(_)) => {
                    return Err(Error::new(Code::InvalidArgument).with_path(&self.src_text(dir, old)).with_detail("a source that is named twice"))
                }
            }
        }
        let mut wanted: HashMap<Text, usize> = HashMap::new();
        let mut holder = Vec::with_capacity(items.len());
        for (i, (old, new)) in items.iter().enumerate() {
            if old != new {
                dir.check_name(new).map_err(|e| Error { path: Some(self.src_text(dir, old)), ..e })?;
            }
            let key = place.key(new);
            let who = there.get(&key).copied();
            let taken = |words: &str| Err(Error::new(Code::Exists).with_path(&self.src_text(dir, new)).with_detail(words));
            if wanted.insert(key, i).is_some() {
                return taken("two sources get this name");
            }
            holder.push(match who {
                None => None,
                Some(None) => return taken("an entry that keeps it has this name"),
                Some(who) => who,
            });
        }
        Ok(steps(&holder))
    }

    fn rename_in(&mut self, dir: &dyn Dir, items: &[(Text, Text)], steps: Vec<Step>) -> Result<()> {
        // the names of sources that were to go and stay
        let mut stay: Vec<bool> = vec![false; items.len()];
        let blind = Place { case_blind: true, ..Place::default() };
        let by_old: HashMap<&Text, usize> = items.iter().enumerate().map(|(i, (old, _))| (old, i)).collect();
        for step in steps {
            self.job.checkpoint()?;
            match step {
                Step::Move(i) => {
                    let (old, new) = &items[i];
                    let path = self.src_text(dir, old);
                    self.job.update(|c| c.current = path.clone());
                    if old == new {
                        self.job.update(|c| c.files_done += 1);
                        continue;
                    }
                    if by_old.get(new).is_some_and(|&j| j != i && stay[j]) {
                        // the one that has the name was skipped
                        self.leave(Code::Exists.as_str(), &path);
                        stay[i] = true;
                        continue;
                    }
                    self.job.seam("rename", &path);
                    let done = self.guarded(&path, |run| {
                        if blind.key(old) == blind.key(new) {
                            // another spelling, which a folder may take for
                            // the same name
                            return Self::respell_free(dir, old, new, &run.ctl);
                        }
                        dir.rename_to(old, dir, new, false, &run.ctl)
                    })?;
                    match done {
                        Some(()) => self.renamed(dir, old, new),
                        None => stay[i] = true,
                    }
                }
                Step::Ring(ring) => {
                    if self.ring(dir, items, &ring)? {
                        for i in ring {
                            self.renamed(dir, &items[i].0, &items[i].1);
                        }
                    }
                }
            }
        }
        Ok(())
    }

    /// Gives the entry `old` the other spelling `new` of its name. Where
    /// the system says that the name is taken, it is taken by the entry
    /// itself when the folder is blind to case, and only then a rename that
    /// replaces is right: it replaces nothing.
    fn respell_free(dir: &dyn Dir, old: &Text, new: &Text, ctl: &Control) -> Result<()> {
        let taken = match dir.rename_to(old, dir, new, false, ctl) {
            Err(e) if e.code == Code::Exists => e,
            other => return other,
        };
        let id = |name: &Text| dir.stat(name, false, ctl).ok().and_then(|e| super::identity_of(&e));
        let mut both = (false, false);
        dir.list(ctl, &mut |e| {
            both.0 |= e.name == *old;
            both.1 |= e.name == *new;
            Ok(())
        })?;
        if both == (true, false) && id(old).is_some() && id(old) == id(new) {
            return dir.rename_to(old, dir, new, true, ctl);
        }
        Err(taken)
    }

    fn renamed(&mut self, dir: &dyn Dir, old: &Text, new: &Text) {
        let was = self.src_text(dir, old);
        if !self.job.through.panels.is_empty() {
            self.did.renamed.insert(was.clone(), new.clone());
        }
        self.job.found(vec![Value::Text(was), Value::Text(self.src_text(dir, new))], RESULT_KEEP);
        self.job.update(|c| c.files_done += 1);
    }

    /// Does a ring (see the module text). False: it was skipped, and that
    /// is logged.
    fn ring(&mut self, dir: &dyn Dir, items: &[(Text, Text)], ring: &[usize]) -> Result<bool> {
        let path = self.src_text(dir, &items[ring[0]].0);
        self.job.update(|c| c.current = path.clone());
        loop {
            self.job.checkpoint()?;
            let Err((e, about, whole)) = self.ring_once(dir, items, ring) else { return Ok(true) };
            if whole {
                match self.on_error(e, &about)? {
                    Decision::Retry => continue,
                    Decision::Skip => {}
                }
            } else {
                // not to be tried again: the entries have other names now
                self.job.log(LogKind::Error, e.code.as_str(), &about, e.errno, e.detail.as_deref());
                self.job.update(|c| c.errors += 1);
            }
            for &i in ring {
                let path = self.src_text(dir, &items[i].0);
                if path != about {
                    self.leave(Code::Exists.as_str(), &path);
                }
            }
            return Ok(false);
        }
    }

    /// One try. The error comes with the entry it is about, and true when
    /// every entry has its old name again.
    fn ring_once(&mut self, dir: &dyn Dir, items: &[(Text, Text)], ring: &[usize]) -> std::result::Result<(), (Error, Text, bool)> {
        // not to be stopped half way: these calls take no cancel
        let ctl = Control::new();
        let first = &items[ring[0]];
        let aside = beside(&first.0, OLD_SUFFIX);
        // the first steps aside, then the last takes its name, and so on up
        // to the first, which comes back under its new name
        let mut moves: Vec<(&Text, &Text, &Text)> = vec![(&first.0, &aside, &first.0)];
        moves.extend(ring[1..].iter().rev().map(|&i| (&items[i].0, &items[i].1, &items[i].0)));
        moves.push((&aside, &first.1, &first.0));
        for (n, (from, to, who)) in moves.iter().enumerate() {
            self.job.seam("ring", &self.src_text(dir, from));
            let Err(e) = dir.rename_to(from, dir, to, false, &ctl) else { continue };
            let about = self.src_text(dir, who);
            let mut whole = true;
            for (from, to, who) in moves[..n].iter().rev() {
                self.job.seam("back", &self.src_text(dir, to));
                if let Err(back) = dir.rename_to(to, dir, from, false, &ctl) {
                    whole = false;
                    let detail = format!("{KEPT} {}", who.to_string_lossy());
                    self.job.log(LogKind::Error, back.code.as_str(), &self.src_text(dir, to), back.errno, Some(&detail));
                    self.job.update(|c| c.errors += 1);
                }
            }
            return Err((e, about, whole));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::events::lock;
    use crate::provider::{Entry, Stat};

    /// A folder that is blind to case and calls a name taken that differs
    /// from the entry's own in case only (a FAT volume under Linux): names
    /// with the number of what has them.
    struct Blind {
        path: Text,
        names: std::sync::Mutex<Vec<(Text, u64)>>,
    }

    impl Blind {
        fn at(&self, name: &Text) -> Option<usize> {
            lock(&self.names).iter().position(|(n, _)| n.lower() == name.lower())
        }
    }

    impl Dir for Blind {
        fn path(&self) -> &Text {
            &self.path
        }
        fn child_path(&self, name: &Text) -> Text {
            name.clone()
        }
        fn caps(&self) -> Caps {
            Caps(Caps::CASE_BLIND)
        }
        fn identity(&self) -> Option<(u64, u64)> {
            None
        }
        fn check_name(&self, _: &Text) -> Result<()> {
            Ok(())
        }
        fn list(&self, _: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
            let names = lock(&self.names).clone();
            names.into_iter().try_for_each(|(name, _)| sink(Entry { name, flags: 0, stat: None }))
        }
        fn stat(&self, name: &Text, _: bool, _: &Control) -> Result<Entry> {
            let at = self.at(name).ok_or_else(|| Error::new(Code::NotFound))?;
            let (name, id) = lock(&self.names)[at].clone();
            Ok(Entry { name, flags: 0, stat: Some(Stat { dev: Some(1), ino: Some(id), ..Stat::default() }) })
        }
        fn rename_to(&self, name: &Text, _: &dyn Dir, to: &Text, replace: bool, _: &Control) -> Result<()> {
            let from = self.at(name).ok_or_else(|| Error::new(Code::NotFound))?;
            let there = self.at(to);
            if there.is_some() && !replace {
                return Err(Error::new(Code::Exists));
            }
            let mut names = lock(&self.names);
            names[from].0 = to.clone();
            if let Some(there) = there.filter(|&there| there != from) {
                names.remove(there);
            }
            Ok(())
        }
        fn open_dir(&self, _: &Text, _: bool, _: &Control) -> Result<Box<dyn Dir>> {
            unreachable!()
        }
        fn open_read(&self, _: &Text, _: bool, _: &Control) -> Result<Box<dyn crate::provider::Reader>> {
            unreachable!()
        }
        fn open_write(&self, _: &Text, _: &crate::provider::WriteOptions, _: &Control) -> Result<Box<dyn crate::provider::Writer>> {
            unreachable!()
        }
        fn mkdir(&self, _: &Text, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn remove(&self, _: &Text, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn rmdir(&self, _: &Text, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn read_link(&self, _: &Text, _: &Control) -> Result<(Text, crate::provider::LinkKind)> {
            unreachable!()
        }
        fn link(&self, _: crate::provider::LinkKind, _: &Text, _: &Text, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn set_attrs(&self, _: &Text, _: &crate::provider::Attrs, _: bool, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn set_own_attrs(&self, _: &crate::provider::Attrs, _: &Control) -> Result<()> {
            unreachable!()
        }
        fn as_any(&self) -> &dyn std::any::Any {
            self
        }
    }

    #[test]
    fn another_spelling_replaces_only_the_entry_itself() {
        let dir = |names: &[&str]| Blind {
            path: Text::new(),
            names: std::sync::Mutex::new(names.iter().zip(1..).map(|(n, i)| (Text::from(*n), i)).collect()),
        };
        let respell = |d: &Blind, old: &str, new: &str| {
            let done = Run::respell_free(d, &Text::from(old), &Text::from(new), &Control::new());
            let names: Vec<String> = lock(&d.names).iter().map(|(n, i)| format!("{n}{i}")).collect();
            (done.map_err(|e| e.code), names.join(" "))
        };
        assert_eq!(respell(&dir(&["abc", "x"]), "abc", "ABC"), (Ok(()), "ABC1 x2".into()));
        // both spellings are there: the other one is another entry
        assert_eq!(respell(&dir(&["abc", "ABC"]), "abc", "ABC"), (Err(Code::Exists), "abc1 ABC2".into()));
        assert_eq!(respell(&dir(&["x", "abc"]), "abc", "X"), (Err(Code::Exists), "x1 abc2".into()));
    }

    #[test]
    fn chains_go_last_first_and_rings_are_found() {
        use Step::{Move, Ring};
        // nobody holds the names
        assert_eq!(steps(&[None, None]), [Move(0), Move(1)]);
        // 0 wants the name of 1, which wants that of 2
        assert_eq!(steps(&[Some(1), Some(2), None]), [Move(2), Move(1), Move(0)]);
        // the same, met in the middle
        assert_eq!(steps(&[None, Some(0), Some(1)]), [Move(0), Move(1), Move(2)]);
        assert_eq!(steps(&[Some(2), None, Some(1)]), [Move(1), Move(2), Move(0)]);
        // another spelling of its own name
        assert_eq!(steps(&[Some(0)]), [Move(0)]);
        assert_eq!(steps(&[Some(1), Some(0)]), [Ring(vec![0, 1])]);
        assert_eq!(steps(&[None, Some(2), Some(3), Some(1), Some(0)]), [Move(0), Ring(vec![1, 2, 3]), Move(4)]);
    }

    /// Any list of sources and names: each is done once, and a name that is
    /// taken is free by the time it is wanted.
    #[test]
    fn every_order_works_out() {
        let mut seed = 7u64;
        let mut next = |n: usize| {
            seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
            (seed >> 33) as usize % n
        };
        for _ in 0..2000 {
            let n = 1 + next(9);
            // a one-to-one map from the items to 12 names; items have 0..n
            let mut names: Vec<usize> = (0..12).collect();
            for i in (1..names.len()).rev() {
                names.swap(i, next(i + 1));
            }
            let holder: Vec<Option<usize>> = names[..n].iter().map(|&to| (to < n).then_some(to)).collect();
            let mut at: Vec<Option<usize>> = (0..12).map(|i| (i < n).then_some(i)).collect();
            for step in steps(&holder) {
                match step {
                    Move(i) => {
                        let who = at[i].take();
                        assert_eq!((who, at[names[i]]), (Some(i), None));
                        at[names[i]] = who;
                    }
                    Ring(ring) => {
                        assert!(ring.len() > 1);
                        ring.iter().for_each(|&i| assert_eq!(at[i].take(), Some(i)));
                        ring.iter().for_each(|&i| assert_eq!(at[names[i]].replace(i), None));
                    }
                }
            }
            for i in 0..n {
                assert_eq!(at[names[i]], Some(i), "{holder:?}");
            }
        }
        use Step::{Move, Ring};
    }
}

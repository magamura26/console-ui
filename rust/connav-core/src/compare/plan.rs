//! What a sync would do: a list that is made of the result of a compare, is
//! shown, and is run when the user said yes to it (`Engine::sync_run`). To
//! make a plan changes nothing. It asks a file system only for the facts a
//! listing did not tell (`Engine::sync_plan`).
//!
//! Rules (`Rule`):
//!
//! ```text
//! mirror-right   the right side becomes what the left one is: what is new or
//!                differs is copied, what only the right side has goes
//! mirror-left    the same the other way
//! update-right   what is new or newer on the left is copied to the right;
//!                nothing goes, and nothing newer is replaced
//! update-left    the same the other way
//! both           what is new or newer on either side is copied to the other;
//!                nothing goes
//! copy-right     every row that is not equal and that the left side has is
//!                copied to the right, whichever is newer
//! copy-left      the same the other way
//! delete-left    what the left side has of the rows goes
//! delete-right   what the right side has goes
//! delete-both    both
//! ```
//!
//! The deleting ones of the last three need a set of rows. With a set of rows
//! the others do what they do for these rows and what is in them; a folder
//! the way to one of them needs is made, too. Rows that were taken out of the
//! result are never in a plan, with or without a set; the filter of the view
//! does not count.
//!
//! What a plan leaves out is a list of its own, with the reason:
//!
//! ```text
//! not-compared   the row could not be compared (its own reason says why)
//! undecided      it differs, and the rule goes by which side is newer
//! link           what would change is a link that was followed, or behind one
//! no-links       a link would be made where there are none of its kind: a
//!                junction anywhere but on Windows, any link on an FTP server
//! partial        a folder that would go has something in it that the compare
//!                did not see or that was left out: what was seen in it goes,
//!                the folder stays
//! not-entered    a folder that was not looked into (`recursive` off)
//! case           the other side cannot tell the name from another one; or one
//!                of two entries whose paths differ only by case would go and
//!                the other come to the same side: neither is done, whatever the
//!                disk says about the two names
//! hidden         a mask or the filter left out an entry that has the name there
//! ```
//!
//! A row that is a file on one side and a folder on the other is two steps, the
//! delete and the copy or the new folder. The run does the first only when the
//! source of the second is there as it was compared (`ops/syncing.rs`). So it is
//! with a link against a file or a folder.
//!
//! Where links count as themselves (`Links::Copy`) they have steps of their own:
//! one makes the link, one puts it in the place of another link, one takes the
//! link away. None of them does anything to what a link leads to. A link that is
//! in a folder that goes, goes with it.
//!
//! `PlanRow::path` names both spellings where the two sides have two, as
//! `<folders>/<left name> = <right name>`; `places` has each side's own.
//!
//! So nothing is copied into a place and nothing is deleted in one that the
//! compare did not enter. A folder goes as one entry, and only when every
//! entry of it is a row; the run asks once more that it is as it was seen.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use super::{wide, Compared, Data, Node, Side, State, CLASH, COVERED, ENTERED, EXCLUDED, GONE, HIDDEN, PLAN_VOID, TOP, UNFINISHED, WHY_HIDDEN, WHY_INSIDE, WHY_TYPE};
use crate::error::{Code, Error, Result};
use crate::ops::INTO_ITSELF;
use crate::provider::{Caps, LinkKind, NO_LINKS};
use crate::text::Text;

const NOT_COMPARED: &str = "not-compared";
const UNDECIDED: &str = "undecided";
const LINK: &str = "link";
const PARTIAL: &str = "partial";
const NOT_ENTERED: &str = "not-entered";
const CASE: &str = "case";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Rule {
    /// To the side.
    Mirror(usize),
    Update(usize),
    Both,
    Copy(usize),
    /// On which sides.
    Delete([bool; 2]),
}

impl Rule {
    pub const ALL: [(&'static str, Rule); 10] = [
        ("mirror-right", Rule::Mirror(1)),
        ("mirror-left", Rule::Mirror(0)),
        ("update-right", Rule::Update(1)),
        ("update-left", Rule::Update(0)),
        ("both", Rule::Both),
        ("copy-right", Rule::Copy(1)),
        ("copy-left", Rule::Copy(0)),
        ("delete-left", Rule::Delete([true, false])),
        ("delete-right", Rule::Delete([false, true])),
        ("delete-both", Rule::Delete([true, true])),
    ];

    pub fn parse(word: &str) -> Result<Rule> {
        Rule::ALL
            .iter()
            .find(|(w, _)| *w == word)
            .map(|(_, rule)| *rule)
            .ok_or_else(|| Error::new(Code::InvalidArgument).with_detail(format!("no rule {word}")))
    }

    pub fn as_str(self) -> &'static str {
        Rule::ALL.iter().find(|(_, rule)| *rule == self).map_or("", |(word, _)| word)
    }

    fn wish(self, node: &Node) -> Wish {
        use State::*;
        let only = |side: usize| node.state == State::only(side);
        let newer = |side: usize| node.state == [LeftNewer, RightNewer][side];
        match self {
            Rule::Delete(_) => Wish::Delete,
            Rule::Mirror(to) if only(to) => Wish::Delete,
            Rule::Mirror(to) | Rule::Copy(to) if node.state != Equal && node.has(1 - to) => Wish::Copy(to),
            Rule::Update(to) if only(1 - to) || newer(1 - to) => Wish::Copy(to),
            Rule::Both if only(0) || newer(0) => Wish::Copy(1),
            Rule::Both if only(1) || newer(1) => Wish::Copy(0),
            Rule::Update(_) | Rule::Both if node.state == Different => Wish::Undecided,
            _ => Wish::Nothing,
        }
    }

    /// The sides something goes from.
    fn deletes(self) -> [bool; 2] {
        match self {
            Rule::Mirror(to) => [to == 0, to == 1],
            Rule::Delete(sides) => sides,
            _ => [false, false],
        }
    }
}

enum Wish {
    Nothing,
    /// To the side.
    Copy(usize),
    Delete,
    Undecided,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Act {
    /// Make a folder; what goes into it has steps of its own.
    Folder,
    /// Copy a file to where nothing is.
    Copy,
    /// Copy a file over the one that was compared.
    Replace,
    /// To the trash; a folder with everything in it.
    Delete,
    /// Make a link where nothing is.
    MakeLink,
    /// Make a link in the place of the one that was compared.
    ReplaceLink,
    /// The link itself goes.
    DeleteLink,
}

impl Act {
    pub fn as_str(self) -> &'static str {
        match self {
            Act::Folder => "folder",
            Act::Copy => "copy",
            Act::Replace => "replace",
            Act::Delete => "delete",
            Act::MakeLink => "make-link",
            Act::ReplaceLink => "replace-link",
            Act::DeleteLink => "delete-link",
        }
    }

    /// Does something go, and nothing come?
    pub fn deletes(self) -> bool {
        matches!(self, Act::Delete | Act::DeleteLink)
    }

    /// Does an entry come to a name that nothing has?
    fn makes(self) -> bool {
        matches!(self, Act::Folder | Act::Copy | Act::MakeLink)
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Step {
    pub act: Act,
    /// The side that is changed.
    pub to: usize,
    pub row: u32,
    /// Files and links it is about: 1, or those in a folder that goes.
    pub files: u64,
    pub bytes: u64,
}

/// What an entry of a plan is, for a caller.
#[derive(Clone, Debug, PartialEq)]
pub struct PlanRow {
    /// The word of the act, or the reason for one that is left out.
    pub what: &'static str,
    /// The side that is changed (0 left, 1 right); None for what is left out.
    pub to: Option<usize>,
    pub row: u32,
    pub path: Text,
    /// Where the entry is, or would be, on the left and on the right.
    pub places: [Option<Text>; 2],
    pub files: u64,
    pub bytes: u64,
    /// What the link holds that is made or goes.
    pub link: Option<Text>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PlanInfo {
    pub id: u64,
    pub compare: u64,
    pub rule: Rule,
    pub steps: u64,
    pub folders: u64,
    pub copies: u64,
    pub replaces: u64,
    pub copy_bytes: u64,
    /// Links that are made, and those that take the place of a link.
    pub links: u64,
    pub relinks: u64,
    /// Entries that go, links too, a folder counted as one; the files in all
    /// of them.
    pub deletes: u64,
    pub delete_files: u64,
    pub delete_bytes: u64,
    pub left_out: u64,
    /// Can it be run?
    pub good: bool,
    /// The run reads the files again and holds them against the sums of the
    /// compare (`Rules::verify`).
    pub verify: bool,
    /// By side: its file system does not tell one file from another (module
    /// text of `compare.rs`, "What tells one file from another").
    pub unnumbered: [bool; 2],
}

pub struct Plan {
    pub id: u64,
    compare: u64,
    of: Arc<Compared>,
    version: u64,
    rule: Rule,
    pub steps: Vec<Step>,
    left_out: Vec<(u32, &'static str)>,
    used: AtomicBool,
}

pub(crate) fn void(why: &str) -> Error {
    Error::new(Code::Other(PLAN_VOID)).with_detail(why)
}

impl Plan {
    /// The result the plan is made of.
    pub fn of(&self) -> &Arc<Compared> {
        &self.of
    }

    fn check(&self, data: &Data) -> Result<()> {
        if self.used.load(Ordering::Acquire) {
            return Err(void("the plan was run"));
        }
        if self.of.is_busy() {
            return Err(void("a sync of this result has not ended"));
        }
        if self.of.is_stale() {
            return Err(void("a job changed something in the compared places"));
        }
        if self.version != data.version {
            return Err(void("the result of the compare was changed"));
        }
        Ok(())
    }

    pub fn is_good(&self) -> bool {
        self.check(&self.of.data()).is_ok()
    }

    /// The plan is run now: once, and no other plan of the same result any
    /// more.
    pub(crate) fn take(&self) -> Result<()> {
        let mut data = self.of.data();
        self.check(&data)?;
        self.used.store(true, Ordering::Release);
        self.of.busy.store(true, Ordering::Release);
        data.version += 1;
        Ok(())
    }

    pub fn info(&self) -> PlanInfo {
        let sum = |act: Act, of: fn(&Step) -> u64| self.steps.iter().filter(|s| s.act == act).fold(0u64, |sum, s| sum.saturating_add(of(s)));
        let unlinks = sum(Act::DeleteLink, |_| 1);
        let unnumbered = {
            let data = self.of.data();
            [0, 1].map(|side| data.roots[side].unnumbered)
        };
        PlanInfo {
            id: self.id,
            compare: self.compare,
            rule: self.rule,
            steps: self.steps.len() as u64,
            folders: sum(Act::Folder, |_| 1),
            copies: sum(Act::Copy, |_| 1),
            replaces: sum(Act::Replace, |_| 1),
            copy_bytes: sum(Act::Copy, |s| s.bytes).saturating_add(sum(Act::Replace, |s| s.bytes)),
            links: sum(Act::MakeLink, |_| 1),
            relinks: sum(Act::ReplaceLink, |_| 1),
            deletes: sum(Act::Delete, |_| 1).saturating_add(unlinks),
            delete_files: sum(Act::Delete, |s| s.files).saturating_add(unlinks),
            delete_bytes: sum(Act::Delete, |s| s.bytes),
            left_out: self.left_out.len() as u64,
            good: self.is_good(),
            verify: self.of.rules.verify,
            unnumbered,
        }
    }

    /// By side: the rows of the files that are read or go and whose facts do
    /// not tell which file it is.
    pub(crate) fn inexact(&self) -> [Vec<u32>; 2] {
        let data = self.of.data();
        let mut out = [Vec::new(), Vec::new()];
        for step in &self.steps {
            let side = if step.act.deletes() { step.to } else { 1 - step.to };
            if step.act == Act::Folder || data.roots[side].id.is_none() {
                continue;
            }
            let mut todo = vec![step.row as usize];
            while let Some(at) = todo.pop() {
                let node = &data.nodes[at];
                let Some(there) = &node.sides[side] else { continue };
                if there.is_folder() {
                    todo.extend(node.range().filter(|_| step.act.deletes()));
                } else if there.dev.is_none() || there.ino.is_none() {
                    out[side].push(at as u32);
                }
            }
        }
        // (in the order of the walk: a folder is opened once)
        for rows in &mut out {
            rows.sort_by_key(|&row| (data.nodes[row as usize].parent, row));
            rows.dedup();
        }
        out
    }

    /// The steps from `lo` up to `hi` in the order they are done, or with
    /// `left_out` what the plan leaves out.
    pub fn rows(&self, lo: usize, hi: usize, left_out: bool) -> Vec<PlanRow> {
        let data = self.of.data();
        let row = |what, to, row: u32, files, bytes| {
            let place = |side| data.place(row, side).map(|loc| loc.to_text());
            let mut path = data.path(row);
            if let [Some(left), Some(right)] = &data.nodes[row as usize].names {
                if left != right {
                    path.push_str(" = ");
                    path.push(right);
                }
            }
            PlanRow { what, to, row, path, places: [place(0), place(1)], files, bytes, link: None }
        };
        let window = |len: usize| lo.min(len)..hi.clamp(lo.min(len), len);
        if left_out {
            self.left_out[window(self.left_out.len())].iter().map(|&(id, why)| row(why, None, id, 0, 0)).collect()
        } else {
            let link = |s: &Step| {
                let side = if s.act.deletes() { s.to } else { 1 - s.to };
                let held = data.nodes[s.row as usize].sides[side].as_ref().and_then(|side| side.link.as_ref());
                held.map(|link| link.text.clone())
            };
            self.steps[window(self.steps.len())].iter().map(|s| PlanRow { link: link(s), ..row(s.act.as_str(), Some(s.to), s.row, s.files, s.bytes) }).collect()
        }
    }
}

/// What is below each row, on one side.
struct Below {
    /// It may go as a whole: every entry of it is a row that was seen.
    whole: Vec<bool>,
    files: Vec<u64>,
    bytes: Vec<u64>,
    /// It is a link that was followed, or is behind one.
    behind: Vec<bool>,
}

struct Builder<'a> {
    data: &'a Data,
    rule: Rule,
    out: Vec<bool>,
    picked: Option<Vec<bool>>,
    below: [Below; 2],
    /// Folders the plan makes, by side.
    made: [HashSet<u32>; 2],
    /// Rows whose file goes to make room for a folder, by side.
    cleared: [HashSet<u32>; 2],
    steps: Vec<Step>,
    left_out: Vec<(u32, &'static str)>,
}

/// Makes the plan (module text).
pub(crate) fn build(id: u64, compare: u64, of: Arc<Compared>, rule: Rule, rows: Option<&[u32]>) -> Result<Plan> {
    if matches!(rule, Rule::Delete(_)) && rows.is_none() {
        return Err(Error::new(Code::InvalidArgument).with_detail("this rule needs rows"));
    }
    let data = of.data();
    if !data.done {
        return Err(Error::new(Code::Other(UNFINISHED)).with_detail("the compare did not go through"));
    }
    if of.is_busy() {
        return Err(void("a sync of this result has not ended"));
    }
    if of.is_stale() {
        return Err(void("a job changed something in the compared places"));
    }
    if data.overlap {
        return Err(Error::new(Code::Other(INTO_ITSELF)).with_detail("one side is in the other"));
    }
    let picked = match rows {
        None => None,
        Some(rows) => {
            let mut picked = vec![false; data.nodes.len()];
            for &row in rows {
                *picked.get_mut(row as usize).ok_or_else(|| super::no_row(row))? = true;
            }
            for (n, node) in data.nodes.iter().enumerate() {
                picked[n] |= node.parent != TOP && picked[node.parent as usize];
            }
            Some(picked)
        }
    };
    let out = data.outs(EXCLUDED | GONE);
    let below = [0, 1].map(|side| below(&data, &out, side));
    let mut b = Builder { data: &data, rule, out, picked, below, made: Default::default(), cleared: Default::default(), steps: Vec::new(), left_out: Vec::new() };
    b.visit(data.top.0..data.top.0 + data.top.1);
    b.keep_apart();
    let (steps, left_out, version) = (b.steps, b.left_out, data.version);
    drop(data);
    Ok(Plan { id, compare, of, version, rule, steps, left_out, used: AtomicBool::new(false) })
}

/// Could the row itself not be compared? (A folder that only has something
/// in it that could not be is not meant.)
fn is_unknown(node: &Node) -> bool {
    matches!(node.state, State::NotCompared | State::Pending) && node.why != Some(WHY_INSIDE)
}

fn below(data: &Data, out: &[bool], side: usize) -> Below {
    let n = data.nodes.len();
    let mut b = Below { whole: vec![false; n], files: vec![0; n], bytes: vec![0; n], behind: Vec::with_capacity(n) };
    for node in &data.nodes {
        let link = node.sides[side].as_ref().is_some_and(Side::is_followed);
        b.behind.push(link || (node.parent != TOP && b.behind[node.parent as usize]));
    }
    // (what is in a folder comes after it)
    for (at, node) in data.nodes.iter().enumerate().rev() {
        let Some(there) = &node.sides[side] else { continue };
        let own = !out[at] && !is_unknown(node) && !there.is_followed();
        if there.is_folder() {
            let kids = node.range().filter(|&kid| data.nodes[kid].has(side));
            let (mut whole, mut files, mut bytes) = (own && node.is(ENTERED) && !node.is(HIDDEN[side]), 0u64, 0u64);
            for kid in kids {
                whole &= b.whole[kid];
                files += b.files[kid];
                bytes = bytes.saturating_add(b.bytes[kid]);
            }
            (b.whole[at], b.files[at], b.bytes[at]) = (whole, files, bytes);
        } else {
            // (the length of a link's text is no size of a file)
            let size = there.size.filter(|_| there.link.is_none());
            (b.whole[at], b.files[at], b.bytes[at]) = (own, 1, size.unwrap_or(0));
        }
    }
    b
}

impl<'a> Builder<'a> {
    fn node(&self, id: u32) -> &'a Node {
        &self.data.nodes[id as usize]
    }

    fn visit(&mut self, kids: std::ops::Range<u32>) {
        for id in kids {
            self.one(id);
        }
    }

    fn inside(&mut self, id: u32) {
        let (first, len) = self.node(id).kids;
        self.visit(first..first + len);
    }

    fn one(&mut self, id: u32) {
        if self.out[id as usize] {
            return;
        }
        let picked = self.picked.as_ref().is_none_or(|p| p[id as usize]);
        let node = self.node(id);
        if is_unknown(node) {
            if picked {
                self.left_out.push((id, NOT_COMPARED));
            }
            return;
        }
        let wish = match self.rule {
            _ if !picked => Wish::Nothing,
            // a folder of both sides is there for what is in it, unless it
            // is to go
            Rule::Delete(_) => Wish::Delete,
            _ if node.both_folders() => Wish::Nothing,
            rule => rule.wish(node),
        };
        match wish {
            Wish::Nothing => self.inside(id),
            Wish::Undecided => self.left_out.push((id, UNDECIDED)),
            Wish::Copy(to) => self.copy(id, to),
            Wish::Delete => {
                for side in [0, 1] {
                    if self.rule.deletes()[side] {
                        self.delete(id, side);
                    }
                }
            }
        }
    }

    fn step(&mut self, act: Act, to: usize, row: u32) {
        let from = if act.deletes() { to } else { 1 - to };
        let (files, bytes) = if act == Act::Folder { (0, 0) } else { (self.below[from].files[row as usize], self.below[from].bytes[row as usize]) };
        self.steps.push(Step { act, to, row, files, bytes });
    }

    /// The step that takes away what the row has on `side`.
    fn gone(&self, id: u32, side: usize) -> Act {
        if self.node(id).sides[side].as_ref().is_some_and(|there| there.link.is_some()) { Act::DeleteLink } else { Act::Delete }
    }

    fn delete(&mut self, id: u32, side: usize) {
        let node = self.node(id);
        if !node.has(side) || self.out[id as usize] {
            return;
        }
        if self.below[side].behind[id as usize] {
            self.left_out.push((id, LINK));
        } else if is_unknown(node) {
            self.left_out.push((id, NOT_COMPARED));
        } else if self.below[side].whole[id as usize] {
            self.step(self.gone(id, side), side, id);
        } else {
            self.left_out.push((id, if node.is(ENTERED) { PARTIAL } else { NOT_ENTERED }));
            let (first, len) = node.kids;
            for kid in first..first + len {
                self.delete(kid, side);
            }
        }
    }

    fn copy(&mut self, id: u32, to: usize) {
        let from = 1 - to;
        let node = self.node(id);
        let folder = node.is_folder(from);
        let mismatch = node.why == Some(WHY_TYPE);
        let link = node.sides[from].as_ref().and_then(|side| side.link.as_ref());
        let why = if self.below[to].behind[id as usize] {
            Some(LINK)
        } else if self.is_covered(id, to) {
            Some(WHY_HIDDEN)
        } else if self.is_blurred(id, to) {
            Some(CASE)
        } else if folder && !node.is(ENTERED) {
            Some(NOT_ENTERED)
        } else if link.is_some_and(|link| !self.data.roots[to].caps.has(if link.kind == LinkKind::Junction { Caps::JUNCTION } else { Caps::SYMLINK })) {
            Some(NO_LINKS)
        } else if mismatch && !self.below[to].whole[id as usize] {
            Some(PARTIAL)
        } else {
            None
        };
        if let Some(why) = why {
            self.left_out.push((id, why));
            return;
        }
        let parent = node.parent;
        let there = node.has(to);
        if !self.make(parent, to) {
            self.left_out.push((id, PARTIAL));
            return;
        }
        if mismatch {
            self.step(self.gone(id, to), to, id);
            self.cleared[to].insert(id);
        }
        if folder {
            self.make(id, to);
            self.inside(id);
        } else {
            self.step(
                match (link.is_some(), there && !mismatch) {
                    (false, false) => Act::Copy,
                    (false, true) => Act::Replace,
                    (true, false) => Act::MakeLink,
                    (true, true) => Act::ReplaceLink,
                },
                to,
                id,
            );
        }
    }

    /// Would the name be one the side `to` cannot tell from another?
    fn is_blurred(&self, id: u32, to: usize) -> bool {
        let node = self.node(id);
        node.is(CLASH) && !node.has(to)
    }

    /// Does an entry have the name on the side `to` that is no row?
    fn is_covered(&self, id: u32, to: usize) -> bool {
        let node = self.node(id);
        node.is(COVERED) && !node.has(to)
    }

    /// Takes out what would delete an entry and make another one whose path
    /// differs from it only by case (module text, `case`). Where the disk takes
    /// the two for one, the copy finds the name taken and the delete goes
    /// through.
    fn keep_apart(&mut self) {
        let data = self.data;
        // the same number for the rows whose paths differ only by case
        let one_of = |steps: &[Step], act: fn(Act) -> bool| [0, 1].map(|to| steps.iter().any(|s| s.to == to && act(s.act)));
        let (goes, comes) = (one_of(&self.steps, Act::deletes), one_of(&self.steps, Act::makes));
        if ![0, 1].iter().any(|&to| goes[to] && comes[to]) {
            return;
        }
        let mut known: HashMap<(u32, Text), u32> = HashMap::new();
        let mut group: Vec<u32> = Vec::with_capacity(data.nodes.len());
        for (at, node) in data.nodes.iter().enumerate() {
            let above = if node.parent == TOP { TOP } else { group[node.parent as usize] };
            group.push(*known.entry((above, wide(node.name()))).or_insert(at as u32));
        }
        drop(known);
        let mut made: HashMap<(usize, u32), Vec<u32>> = HashMap::new();
        for step in self.steps.iter().filter(|s| s.act.makes()) {
            made.entry((step.to, group[step.row as usize])).or_default().push(step.row);
        }
        // the rows that are left out, by the side they would change
        let mut out: [HashSet<u32>; 2] = Default::default();
        for step in self.steps.iter().filter(|s| s.act.deletes()) {
            let mut at = step.row;
            while at != TOP {
                for &row in made.get(&(step.to, group[at as usize])).into_iter().flatten().filter(|&&row| row != at) {
                    out[step.to].extend([row, step.row]);
                }
                at = data.nodes[at as usize].parent;
            }
        }
        if out.iter().all(HashSet::is_empty) {
            return;
        }
        let is_out = |step: &Step| {
            let mut at = step.row;
            while at != TOP && !out[step.to].contains(&at) {
                at = data.nodes[at as usize].parent;
            }
            at != TOP
        };
        self.steps.retain(|step| !is_out(step));
        let mut rows: Vec<u32> = out.iter().flatten().copied().collect();
        rows.sort_unstable();
        rows.dedup();
        self.left_out.extend(rows.into_iter().map(|row| (row, CASE)));
    }

    /// Plans the folder `id` of the side `to`, with those above it, when it is
    /// not there. False: it cannot be there.
    fn make(&mut self, id: u32, to: usize) -> bool {
        if id == TOP || self.made[to].contains(&id) {
            return true;
        }
        let node = self.node(id);
        if node.is_folder(to) {
            return !self.below[to].behind[id as usize];
        }
        if (node.has(to) && !self.cleared[to].contains(&id)) || self.is_blurred(id, to) || self.is_covered(id, to) {
            return false;
        }
        if !self.make(node.parent, to) {
            return false;
        }
        self.step(Act::Folder, to, id);
        self.made[to].insert(id);
        true
    }
}

impl Compared {
    /// A run of `plan` is over: `done` has the numbers of the steps that were
    /// done, with the name and the facts of what is there now. The rows are
    /// brought up to date with them.
    pub(crate) fn settle(&self, plan: &Plan, done: &[(usize, Option<(Text, Side)>)]) {
        let mut data = self.data();
        for (n, now) in done {
            let Some(step) = plan.steps.get(*n) else { continue };
            match now {
                Some((name, side)) => {
                    let node = &mut data.nodes[step.row as usize];
                    node.names[step.to] = Some(name.clone());
                    node.sides[step.to] = Some(side.clone());
                    (node.state, node.why, node.detail) = (State::Equal, None, None);
                }
                None => drop_side(&mut data, step.row, step.to),
            }
        }
        data.version += 1;
        data.recount();
    }
}

/// The entry of the row is no longer there on `side`, nor what is in it.
fn drop_side(data: &mut Data, row: u32, side: usize) {
    let mut todo = vec![row as usize];
    while let Some(at) = todo.pop() {
        let node = &mut data.nodes[at];
        (node.names[side], node.sides[side]) = (None, None);
        if node.sides[1 - side].is_some() {
            if !is_unknown(node) {
                (node.state, node.why) = (State::only(1 - side), None);
            }
        } else {
            node.marks |= GONE;
        }
        todo.extend(node.range());
    }
}

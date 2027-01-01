//! Compare two places, make them alike, find what is there twice.
//!
//! Three things, all of them jobs of the queue (`jobs.rs`) with its events,
//! its log, its pause and its cancel:
//!
//! * a compare (`compare`): two folders of any providers, with everything
//!   below them. The result is a tree of rows this module keeps
//!   (`Compared`); a caller reads it by window, also while the job runs.
//! * a sync (`sync`): what a plan says that was made of a compare
//!   (`plan.rs`, and `ops/syncing.rs` for the run).
//! * a search for duplicates (`duplicates`, `twins.rs`).
//!
//! None of the three is started with `JobQueue::submit` alone: a compare and
//! a search for duplicates have a result beside the job, and a sync has a
//! plan. `submit` refuses them without it.
//!
//! What a compare looks at
//!
//! Both folders are listed, their entries are put in pairs by name, and the
//! folders among them are entered, depth first. A folder that only one side
//! has is entered as well: its entries are rows, so what a plan copies or
//! deletes was seen.
//!
//! ```text
//! recursive      go into folders (on). Off: a folder is a row and is not
//!                entered
//! size           files of different sizes differ (on)
//! time           files of different times differ, and the newer one is
//!                known (on)
//! tolerance_ns   times that are no further apart than this are the same;
//!                0 to a day, 2 s without the option (what FAT and zip keep)
//! offset         seconds that are added to the times of the right side
//!                before they are compared, up to two days either way. A sync
//!                goes by it, too: what it copies has a time for which the
//!                same compare says "the same" (`ops/syncing.rs`)
//! content        "none" (default), "bytes" (block by block), "hash"
//!                (SHA-256 of each file), "text"
//! white_space    with "text": runs of blanks, tabs and line ends count as
//!                one blank, and as nothing at the two ends of a file (on).
//!                Off: only the kind of the line ends does not count, nor
//!                whether the last line has one
//! include        a mask: files of other names are no rows
//! exclude        a mask: files of these names are no rows
//! ignore         a mask for folders: these are not entered and are no rows
//! links          "leave" (default): a link is a row that is not compared and
//!                is in no plan. "follow": it counts as what it leads to.
//!                "copy": it counts as itself (below, "Links as links")
//! verify         keep the SHA-256 of every file that is listed (off): all of
//!                them are read. The run of a plan reads a file again before it
//!                replaces or deletes it, and while it copies it, and leaves it
//!                when the sum is another one (`ops/syncing.rs`)
//! chunk          bytes read at a time
//! size_min ... flags_clear      for files, see `filter.rs`
//! ```
//!
//! The criteria are all asked: two files are equal when none of those that
//! were chosen tells them apart. The cheap ones come first, and the first
//! that tells ends the question, so the content is read only where size and
//! time agree. With "text" the size does not count. Without any criterion
//! only the names count.
//!
//! An entry is a row when it, or what it is paired with, passes the masks and
//! the filter. A file and a folder of one name are asked each for itself: what
//! is left out is no row, and the other one is a row of its side alone with the
//! reason `hidden`, which no plan copies to where the hidden one is. A folder
//! with something in it that is no row is remembered as such: it is never
//! deleted as a whole.
//!
//! States (`State`). `equal`, `left-newer`, `right-newer` (only with the
//! criterion time), `different`, `left-only`, `right-only`, `not-compared`
//! with a reason, and `pending` while the job has not come to the row. A
//! folder that both sides have gets its state from what is in it:
//! `different` when anything below differs, else `not-compared` (reason
//! `inside`) when something below could not be compared, else `equal`.
//! Reasons, as `Row::why`:
//!
//! ```text
//! link           a link that is not followed (`links` is "leave"; in an
//!                archive always), one that leads nowhere, or with "copy" one
//!                of a kind that is not made here
//! network-link   a link that leads away from this machine and has no pair
//!                in `away`
//! mount          something is mounted there, of this machine or of another
//!                one (`Row::detail` says why it counts as one): it is not
//!                entered, and it is in no plan, whatever the option `mounts` of
//!                the sync says. Windows: a volume that is mounted at a folder,
//!                and a junction to another volume, are links; with "copy" a
//!                volume that is mounted at a folder is a mount, so that no plan
//!                takes it off its folder
//! system         a followed link into tables of the kernel (/proc, /sys)
//! special-file   a pipe, a socket, a device
//! loop           a followed link that leads into a folder above it
//! limit          deeper than `ops::MAX_DEPTH`, or a path that is too long
//! changed        the file changed while it was read
//! no-facts       a size or a time that is asked for is not known
//! type           (with `different`) a file on one side, a folder on the other;
//!                or a link that counts as itself against either
//! target         (with `different`) two links with another target, or of
//!                another kind
//! case           (with `left-only`, `right-only`) the other spelling of the
//!                name is there, too; see below
//! hidden         (with `left-only`, `right-only`) on the other side a mask or
//!                the filter left out an entry of this name; see below
//! inside         see above
//! cancelled      the job ended before it came to the row
//! ```
//!
//! and any code of a failed call (`permission`, `busy`, ...).
//!
//! Links and other machines. The rules of a search (`find.rs`, "Links" and
//! "Mounts") hold, with the same code: every folder is opened from the open
//! folder it is in, a link is followed only with the option, and one that
//! leads away only with its pair, of which there is a set for each side
//! (`temp::Through::sources`). What is not entered is a row with the reason.
//!
//! Links as links (`links` is "copy"). What is kept of a link is its text and its
//! kind (`Link`), read from the link itself. It is never followed and never
//! entered, and where it leads is not looked at, neither to compare it nor to
//! show it: a link to another machine is as good as any other. Two links are
//! equal when the kind (a symbolic link, a junction; on Windows also whether a
//! symbolic link is one to a file or to a folder) and the text are the same, as
//! they are written: `../a` and `/x/a` differ, whatever they lead to. Between
//! Windows and a place that writes paths with `/` (an archive, a server) the two
//! separators are one, since a copy changes them. Times do not count: a link is
//! never the newer one of two, it is `different`.
//!
//! What tells one file from another. A listing gives the numbers (`Side::dev`,
//! `Side::ino`) and the time of the last change of every entry, on Unix and on
//! Windows, and a plan and its run go by them: a file that another program put
//! in the place of one of the same size and time is not taken for it. No file is
//! opened to learn them. Where the file system of a side has no such numbers
//! (FAT, exFAT, some shares) they are asked of the files when a plan is made, so
//! what was exchanged before that is not noticed; `PlanInfo::unnumbered` says so.
//! On Windows a folder can have old facts of a file that is written to at the
//! moment, or that was changed by another of its names: the run then finds
//! something else than the compare, and leaves the file (`changed`). Its look
//! brings the folder up to date, and the next compare has the right ones.
//!
//! Names. A name is paired with the same name. Names that are left over and
//! differ only by case (`wide`) are paired when there is one on each side and
//! one of the two folders takes them for one name. That is asked of the folder,
//! by the other spelling, and never of a table here: which letters are one, and
//! whether any are, is another thing on each disk and in each folder. Else they
//! are two rows with the reason `case`. A plan does not copy one to where the
//! folder could not tell it from another name, and it never deletes the one
//! and copies the other into the same folder (`plan.rs`).
//!
//! One side in the other. Two places of which one is in the other are
//! compared, and no plan can be made of them (`Info::overlap`, and the error
//! `into-itself`). A place in an archive is in a folder, too, when the file of
//! the archive lies there, however deep and through whatever link: a sync would
//! delete or replace the file it reads from. It is told by what the folders and
//! the files are, and by the paths where the system does not say that. The run
//! asks again, and touches no entry that is that file.
//!
//! Bounds. `MAX_ROWS` rows, and as many entries of one folder on each side:
//! the job fails with `limit` when there are more, and what it has can be
//! read. `ops::MAX_DEPTH` levels, with one open folder a side for each, and
//! two open files. Two blocks of `chunk` bytes. `MAX_RESULTS` results and
//! `MAX_PLANS` plans are kept; a new one takes the place of the oldest
//! whose job has ended.
//!
//! Locks. A result is behind one mutex that is held for the time of a look
//! or a change in memory, never while a file system is asked: a caller that
//! reads rows does not wait for the walk.
//!
//! When a result is old. `Store::touched` gets every job of this engine that
//! changes files, when it begins and when it ends: a result with a side that
//! is above, at or below a place the job works on is `stale` from then on,
//! and no plan can be made of it or run (`plan-void`). A sync brings the rows
//! it did up to date itself, so its own result stays good. Taking rows out
//! (`exclude`) and a sync give a result a new number; a plan is good only for
//! the number it was made with, and once. What other programs change is not
//! seen here: the run asks each entry again before it touches it. While a sync
//! of a result is waiting or runs, no plan is made of the result or run
//! (`plan-void`).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use crate::allow::Allowed;
use crate::engine::{Engine, Shared};
use crate::error::{Code, Error, Result};
use crate::events::{lock, Value};
use crate::filter::Filter;
use crate::jobs::{Kind, Spec};
use crate::location::Location;
use crate::mask::Mask;
use crate::ops::{Options, CHUNK, INTO_ITSELF};
use crate::provider::{may_be_one, Caps, Control, Dir, Entry, LinkKind, Stat, Target, BROKEN, DIR, LINK};
use crate::text::Text;

pub(crate) mod content;
pub mod plan;
pub mod twins;
pub(crate) mod walk;
pub(crate) mod ways;

pub use plan::{Plan, PlanInfo, PlanRow, Rule};
pub use twins::{Twin, Twins, TwinsInfo};

/// Rows of one result.
pub const MAX_ROWS: usize = 500_000;
/// Results that are kept, of compares and searches for duplicates together.
pub const MAX_RESULTS: usize = 8;
/// Plans that are kept.
pub const MAX_PLANS: usize = 8;
/// The most of `tolerance_ns`: a day.
pub const MAX_TOLERANCE_NS: i128 = 86_400 * 1_000_000_000;
/// The most seconds of `offset`, either way.
pub const MAX_OFFSET: i64 = 172_800;

/// The code of an error: the plan, or the result it is of, is older than a
/// change.
pub const PLAN_VOID: &str = "plan-void";
/// The code of an error: the compare did not go through to its end.
pub const UNFINISHED: &str = "unfinished";

/// Reasons of a row (module text).
pub const WHY_LINK: &str = "link";
pub const WHY_SYSTEM: &str = "system";
pub const WHY_MOUNT: &str = "mount";
pub const WHY_HIDDEN: &str = "hidden";
pub const WHY_NO_FACTS: &str = "no-facts";
pub const WHY_TYPE: &str = "type";
pub const WHY_TARGET: &str = "target";
pub const WHY_CASE: &str = "case";
pub const WHY_INSIDE: &str = "inside";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum State {
    Equal,
    LeftNewer,
    RightNewer,
    Different,
    LeftOnly,
    RightOnly,
    NotCompared,
    Pending,
}

impl State {
    pub const ALL: [State; 8] =
        [State::Equal, State::LeftNewer, State::RightNewer, State::Different, State::LeftOnly, State::RightOnly, State::NotCompared, State::Pending];

    pub fn as_str(self) -> &'static str {
        match self {
            State::Equal => "equal",
            State::LeftNewer => "left-newer",
            State::RightNewer => "right-newer",
            State::Different => "different",
            State::LeftOnly => "left-only",
            State::RightOnly => "right-only",
            State::NotCompared => "not-compared",
            State::Pending => "pending",
        }
    }

    pub fn parse(word: &str) -> Option<State> {
        State::ALL.into_iter().find(|s| s.as_str() == word)
    }

    /// The state of an entry only side `side` has.
    pub(crate) fn only(side: usize) -> State {
        if side == 0 { State::LeftOnly } else { State::RightOnly }
    }

    fn bit(self) -> u8 {
        1 << self as u8
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Content {
    #[default]
    None,
    Bytes,
    Hash,
    Text,
}

/// What a compare does with a link.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Links {
    #[default]
    Leave,
    Follow,
    Copy,
}

/// The options of a compare and of a search for duplicates (module text and
/// `twins.rs`).
#[derive(Clone, Debug)]
pub struct Rules {
    pub recursive: bool,
    pub size: bool,
    pub time: bool,
    pub tolerance_ns: i128,
    pub offset: i64,
    pub content: Content,
    pub white_space: bool,
    pub include: Option<Mask>,
    pub exclude: Option<Mask>,
    pub ignore: Option<Mask>,
    pub links: Links,
    pub verify: bool,
    pub chunk: usize,
    pub filter: Filter,
    /// Duplicates: files of the same hash are compared byte by byte, too.
    pub proof_bytes: bool,
    /// Duplicates: empty files count.
    pub empty: bool,
    /// Duplicates: go into what is mounted in the folders, too, unless it is of
    /// another machine.
    pub enter_mounts: bool,
    /// `MAX_ROWS`; fewer in a test.
    pub(crate) most: usize,
}

impl Default for Rules {
    fn default() -> Rules {
        Rules {
            recursive: true,
            size: true,
            time: true,
            tolerance_ns: 2_000_000_000,
            offset: 0,
            content: Content::None,
            white_space: true,
            include: None,
            exclude: None,
            ignore: None,
            links: Links::Leave,
            verify: false,
            chunk: CHUNK,
            filter: Filter::default(),
            proof_bytes: true,
            empty: false,
            enter_mounts: false,
            most: MAX_ROWS,
        }
    }
}

impl Rules {
    /// Reads the options of a compare, or with `twins` those of a search for
    /// duplicates. One that is not known, or that is of the other, and a
    /// value of the wrong kind are `invalid-argument`.
    pub fn parse(pairs: &[(String, Value)], twins: bool) -> Result<Rules> {
        let mut r = Rules::default();
        for (key, value) in pairs {
            let bad = || Error::new(Code::InvalidArgument).with_detail(format!("the option {key}"));
            let flag = || match value {
                Value::Bool(b) => Ok(*b),
                _ => Err(bad()),
            };
            let int = || match value {
                Value::Int(i) => Ok(*i),
                _ => Err(bad()),
            };
            let word = || match value {
                Value::Text(t) => t.to_str().ok_or_else(bad),
                _ => Err(bad()),
            };
            let mask = || match value {
                Value::Text(t) => Ok(Some(Mask::parse(t, false)?)),
                _ => Err(bad()),
            };
            let bits = || int().and_then(|i| u32::try_from(i).map_err(|_| bad()));
            match key.as_str() {
                "recursive" => r.recursive = flag()?,
                "include" => r.include = mask()?,
                "exclude" => r.exclude = mask()?,
                "ignore" => r.ignore = mask()?,
                "chunk" => r.chunk = usize::try_from(int()?).ok().filter(|n| (4096..=64 << 20).contains(n)).ok_or_else(bad)?,
                "attrs_set" => r.filter.attrs_set = bits()?,
                "attrs_clear" => r.filter.attrs_clear = bits()?,
                "mode_set" => r.filter.mode_set = bits()?,
                "mode_clear" => r.filter.mode_clear = bits()?,
                "proof" if twins => {
                    r.proof_bytes = match word()? {
                        "bytes" => true,
                        "hash" => false,
                        _ => return Err(bad()),
                    }
                }
                "empty" if twins => r.empty = flag()?,
                "enter_mounts" if twins => r.enter_mounts = flag()?,
                "size" if !twins => r.size = flag()?,
                "time" if !twins => r.time = flag()?,
                "white_space" if !twins => r.white_space = flag()?,
                "links" if !twins => {
                    r.links = match word()? {
                        "leave" => Links::Leave,
                        "follow" => Links::Follow,
                        "copy" => Links::Copy,
                        _ => return Err(bad()),
                    }
                }
                "verify" if !twins => r.verify = flag()?,
                "tolerance_ns" if !twins => r.tolerance_ns = Some(int()?).filter(|n| (0..=MAX_TOLERANCE_NS).contains(n)).ok_or_else(bad)?,
                "offset" if !twins => r.offset = i64::try_from(int()?).ok().filter(|n| (-MAX_OFFSET..=MAX_OFFSET).contains(n)).ok_or_else(bad)?,
                "content" if !twins => {
                    r.content = match word()? {
                        "none" => Content::None,
                        "bytes" => Content::Bytes,
                        "hash" => Content::Hash,
                        "text" => Content::Text,
                        _ => return Err(bad()),
                    }
                }
                other => {
                    if r.filter.set(other, value) != Some(true) {
                        return Err(bad());
                    }
                }
            }
        }
        Ok(r)
    }

    /// Has a file or a link this name as far as the masks go, or a folder?
    fn takes_name(&self, e: &Entry) -> bool {
        if e.is_dir() {
            return !self.ignore.as_ref().is_some_and(|m| m.matches(&e.name));
        }
        self.include.as_ref().is_none_or(|m| m.matches(&e.name)) && !self.exclude.as_ref().is_some_and(|m| m.matches(&e.name))
    }

    /// Is the entry one that counts? The filter is for files.
    pub(crate) fn takes(&self, e: &Entry) -> bool {
        self.takes_name(e) && (e.is_dir() || self.filter.takes(e))
    }
}

/// A link that counts as itself (module text, "Links as links").
#[derive(Clone, Debug, PartialEq)]
pub struct Link {
    /// What it holds, as it is written there.
    pub text: Text,
    /// `Junction`, `SymbolicFile` or `SymbolicFolder` on Windows; elsewhere,
    /// where there is one kind, `Symbolic`.
    pub kind: LinkKind,
}

impl Link {
    /// Are the two equal, wherever each of them is?
    pub(crate) fn is(&self, other: &Link) -> bool {
        let (here, there) = (self.kind != LinkKind::Symbolic, other.kind != LinkKind::Symbolic);
        if here && there {
            return self == other;
        }
        let junction = |link: &Link| link.kind == LinkKind::Junction;
        if junction(self) != junction(other) {
            return false;
        }
        if here == there {
            return self.text == other.text;
        }
        // (one of Windows and one of a place that has "/")
        let plain = |text: &Text| Text::from_code_points(text.chars().map(|c| if c == '/' as u32 { '\\' as u32 } else { c }));
        plain(&self.text) == plain(&other.text)
    }

    /// A volume that is mounted at the folder. (A junction by its make, and
    /// what goes with it is the way to the volume.)
    pub(crate) fn is_volume(&self) -> bool {
        let text = self.text.to_string_lossy();
        let rest = text.strip_prefix("\\\\?\\").filter(|_| self.kind == LinkKind::Junction);
        rest.is_some_and(|rest| rest.get(..7).is_some_and(|word| word.eq_ignore_ascii_case("volume{")) && rest.trim_end_matches('\\').ends_with('}'))
    }
}

/// What an entry of one side was when the compare saw it.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Side {
    pub flags: u32,
    pub size: Option<u64>,
    pub mtime_ns: Option<i128>,
    pub dev: Option<u64>,
    pub ino: Option<u64>,
    pub change_ns: Option<i128>,
    /// It is a link that counts as itself. `flags` has `LINK` then, and never
    /// `DIR`.
    pub link: Option<Box<Link>>,
    /// The SHA-256 of a file (`Rules::verify`).
    pub sum: Option<Box<[u8; 32]>>,
}

impl Side {
    /// `archive`: the numbers of an entry there are new at every opening of
    /// the archive, so they are not kept.
    pub(crate) fn of(flags: u32, stat: Option<&Stat>, archive: bool) -> Side {
        let Some(st) = stat else { return Side { flags, ..Side::default() } };
        let (dev, ino) = if archive { (None, None) } else { (st.dev, st.ino) };
        Side { flags, size: st.size, mtime_ns: st.mtime_ns, dev, ino, change_ns: st.change_ns, link: None, sum: None }
    }

    /// The entry `name` of `dir` as it is now, with its facts, for a caller
    /// that holds it against `self`. The text of a link that counts as itself
    /// is of the entry the facts are of.
    pub(crate) fn as_now(&self, dir: &dyn Dir, name: &Text, ctl: &Control) -> Result<(Entry, Side)> {
        if self.link.is_none() {
            let entry = dir.stat(name, self.is_followed(), ctl)?;
            let now = Side::of(entry.flags, entry.stat.as_ref(), dir.in_archive());
            return Ok((entry, now));
        }
        let (entry, text, kind) = dir.link_itself(name, ctl)?;
        let mut now = Side::of(entry.flags & !(DIR | BROKEN), entry.stat.as_ref(), dir.in_archive());
        now.link = Some(Box::new(Link { text, kind }));
        Ok((entry, now))
    }

    /// A link that was gone through: the facts are those of what it led to.
    pub(crate) fn is_followed(&self) -> bool {
        self.is_link() && self.link.is_none()
    }

    pub(crate) fn is_folder(&self) -> bool {
        self.flags & DIR != 0
    }

    pub(crate) fn is_link(&self) -> bool {
        self.flags & LINK != 0
    }

    /// Is `now` this entry, as far as both tell? A folder is one by what it
    /// is; its times change with what is in it.
    pub(crate) fn is_still(&self, now: &Side) -> bool {
        fn same<T: PartialEq>(a: &Option<T>, b: &Option<T>) -> bool {
            a.is_none() || b.is_none() || a == b
        }
        let same_link = match (&self.link, &now.link) {
            (Some(was), Some(is)) => was.is(is),
            (was, _) => was.is_none(),
        };
        self.is_folder() == now.is_folder()
            && self.is_link() == now.is_link()
            && same_link
            && same(&self.dev, &now.dev)
            && same(&self.ino, &now.ino)
            && (self.is_folder() || (self.size == now.size && self.mtime_ns == now.mtime_ns && same(&self.change_ns, &now.change_ns)))
    }

    /// The facts as the option `replaces` of a copy has them.
    pub fn target(&self) -> Target {
        let link = self.link.as_ref().map(|link| link.text.clone());
        Target { dev: self.dev, ino: self.ino, size: self.size, mtime_ns: self.mtime_ns, link, change_ns: self.change_ns }
    }
}

/// No node: the parent of the first level.
pub(crate) const TOP: u32 = u32::MAX;

/// The folder is unfolded in the view.
const OPEN: u8 = 1;
/// The user took the row out.
const EXCLUDED: u8 = 2;
/// A sync deleted it on every side that had it.
const GONE: u8 = 4;
/// Something in the folder is no row, on the left and on the right.
pub(crate) const HIDDEN: [u8; 2] = [8, 16];
/// The folder was listed, and what is in it are its rows.
pub(crate) const ENTERED: u8 = 32;
/// The side that has nothing here could not tell the name from another one.
pub(crate) const CLASH: u8 = 64;
/// The side that has no row here has an entry of the name that was left out.
pub(crate) const COVERED: u8 = 128;

/// One row of a result. The entries of a folder are nodes one after the
/// other, and they come after the node of the folder.
#[derive(Clone, Debug)]
pub(crate) struct Node {
    pub parent: u32,
    pub depth: u16,
    pub names: [Option<Text>; 2],
    pub sides: [Option<Side>; 2],
    pub state: State,
    pub why: Option<&'static str>,
    pub detail: Option<Box<str>>,
    pub kids: (u32, u32),
    pub marks: u8,
}

impl Node {
    pub fn name(&self) -> &Text {
        static NONE: std::sync::LazyLock<Text> = std::sync::LazyLock::new(Text::new);
        self.names[0].as_ref().or(self.names[1].as_ref()).unwrap_or(&NONE)
    }

    pub fn has(&self, side: usize) -> bool {
        self.sides[side].is_some()
    }

    pub fn is_folder(&self, side: usize) -> bool {
        self.sides[side].as_ref().is_some_and(Side::is_folder)
    }

    pub fn both_folders(&self) -> bool {
        self.is_folder(0) && self.is_folder(1)
    }

    pub fn is(&self, mark: u8) -> bool {
        self.marks & mark != 0
    }

    fn set(&mut self, mark: u8, on: bool) {
        self.marks = if on { self.marks | mark } else { self.marks & !mark };
    }

    /// Has the row its state from what is in it?
    fn is_rolled(&self) -> bool {
        self.both_folders() && self.is(ENTERED) && self.kids.1 > 0
    }

    fn range(&self) -> std::ops::Range<usize> {
        self.kids.0 as usize..(self.kids.0 + self.kids.1) as usize
    }
}

/// What a side was as a whole when the compare began.
#[derive(Clone, Debug, Default)]
pub(crate) struct Root {
    pub id: Option<(u64, u64)>,
    /// The file, for a side in an archive.
    pub archive: Option<ArchiveFile>,
    pub in_archive: bool,
    /// What the place can hold.
    pub caps: Caps,
    /// A listing of this machine had no number of an entry (module text, "What
    /// tells one file from another").
    pub unnumbered: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Sort {
    #[default]
    Name,
    Size,
    Time,
    State,
}

impl Sort {
    pub fn parse(word: &str) -> Option<Sort> {
        Some(match word {
            "name" => Sort::Name,
            "size" => Sort::Size,
            "time" => Sort::Time,
            "state" => Sort::State,
            _ => return None,
        })
    }
}

/// How the rows are shown. The tree has the folders before the files of each
/// folder; `flat` is a list of the entries that have a state of their own (no
/// folder that both sides have), with their paths.
#[derive(Clone, Debug, PartialEq)]
pub struct View {
    /// Bits of the states that are shown; a folder is shown when something in
    /// it is (`with_states`).
    pub states: u8,
    pub sort: Sort,
    pub reverse: bool,
    pub flat: bool,
    /// Show the rows that were taken out, too.
    pub excluded: bool,
}

impl Default for View {
    fn default() -> View {
        View { states: u8::MAX, sort: Sort::Name, reverse: false, flat: false, excluded: false }
    }
}

impl View {
    pub fn with_states(mut self, states: Option<&[State]>) -> View {
        self.states = states.map_or(u8::MAX, |all| all.iter().fold(0, |bits, s| bits | s.bit()));
        self
    }
}

pub(crate) struct Data {
    pub nodes: Vec<Node>,
    top: (u32, u32),
    /// The real places, and the links that may be passed on the way to them.
    pub places: [Location; 2],
    pub away: [Allowed; 2],
    pub roots: [Root; 2],
    /// One side is the other, or is in it.
    pub overlap: bool,
    /// The compare went through.
    pub done: bool,
    /// See the module text, "When a result is old".
    pub version: u64,
    counts: [u64; 8],
    /// Entries that are no rows because of the masks and the filter.
    pub hidden: u64,
    view: View,
    rows: Vec<u32>,
    most: usize,
    /// Counts the changes of the nodes; the one the rows were made at.
    changes: u64,
    shown: u64,
}

/// The result of one compare.
pub struct Compared {
    pub rules: Rules,
    data: Mutex<Data>,
    stale: AtomicBool,
    /// A sync of it was started and has not ended.
    busy: AtomicBool,
}

/// One side of a row, for a caller.
#[derive(Clone, Debug, PartialEq)]
pub struct Cell {
    pub flags: u32,
    pub size: Option<u64>,
    pub mtime_ns: Option<i128>,
    /// What a link holds that counts as itself.
    pub link: Option<Text>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    /// The number of the row in the result; it stays the same.
    pub id: u32,
    /// Folder levels above it; 0 in a flat view.
    pub depth: u16,
    pub name: Text,
    /// The name on the right side, where it is spelled in another way.
    pub right_name: Option<Text>,
    /// The names from the two sides down to this entry, with `/` between.
    pub path: Text,
    pub state: State,
    pub why: Option<&'static str>,
    pub detail: Option<String>,
    pub left: Option<Cell>,
    pub right: Option<Cell>,
    /// Is the folder unfolded? None: nothing is in it, or it is no folder.
    pub open: Option<bool>,
    pub excluded: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Info {
    pub places: [Text; 2],
    pub done: bool,
    pub stale: bool,
    pub rows: u64,
    /// Rows with a state of their own, by `State::ALL`; without those that
    /// were taken out.
    pub counts: [u64; 8],
    /// Rows that are taken out, with what is in them.
    pub excluded: u64,
    pub hidden: u64,
    /// One side is in the other: no plan can be made.
    pub overlap: bool,
    /// Of the view, as of the last `poll`.
    pub shown: u64,
}

/// A row as the pair of places it stands for.
#[derive(Clone, Debug, PartialEq)]
pub struct Pair {
    pub id: u32,
    /// Where the entry is, or would be, on each side; None: it has no name
    /// there.
    pub places: [Option<Text>; 2],
    /// What is there: the facts for `replaces`. None: nothing is.
    pub facts: [Option<Target>; 2],
}

impl Data {
    fn new(places: [Location; 2], most: usize) -> Data {
        Data {
            nodes: Vec::new(),
            top: (0, 0),
            places,
            away: [Allowed::none(), Allowed::none()],
            roots: Default::default(),
            overlap: false,
            done: false,
            version: 0,
            counts: [0; 8],
            hidden: 0,
            view: View::default(),
            rows: Vec::new(),
            most,
            changes: 1,
            shown: 0,
        }
    }

    /// Is the row, or a folder it is in, taken out or gone?
    fn is_out(&self, id: u32) -> bool {
        let mut at = id;
        while at != TOP {
            let node = &self.nodes[at as usize];
            if node.is(EXCLUDED | GONE) {
                return true;
            }
            at = node.parent;
        }
        false
    }

    fn count(&mut self, id: u32, up: bool) {
        let node = &self.nodes[id as usize];
        if node.is_rolled() || self.is_out(id) {
            return;
        }
        let n = &mut self.counts[node.state as usize];
        *n = if up { *n + 1 } else { n.saturating_sub(1) };
    }

    /// Adds the entries of the folder `parent`; the number of the first.
    pub fn push(&mut self, parent: u32, group: Vec<Node>) -> Result<u32> {
        let first = self.nodes.len();
        if first + group.len() > self.most {
            return Err(too_many(self.most));
        }
        let kids = (first as u32, group.len() as u32);
        match self.nodes.get_mut(parent as usize) {
            Some(node) => node.kids = kids,
            None => self.top = kids,
        }
        self.nodes.extend(group);
        for id in first..self.nodes.len() {
            self.count(id as u32, true);
        }
        self.changes += 1;
        Ok(first as u32)
    }

    /// Changes a row and keeps the counts.
    pub fn change(&mut self, id: u32, change: impl FnOnce(&mut Node)) {
        self.count(id, false);
        change(&mut self.nodes[id as usize]);
        self.count(id, true);
        self.changes += 1;
    }

    /// The state of a folder both sides have, from what is in it.
    fn rolled(&self, id: u32) -> (State, Option<&'static str>) {
        let mut unknown = false;
        for kid in &self.nodes[self.nodes[id as usize].range()] {
            match kid.state {
                _ if kid.is(EXCLUDED | GONE) => {}
                State::Equal => {}
                State::NotCompared | State::Pending => unknown = true,
                _ => return (State::Different, None),
            }
        }
        if unknown { (State::NotCompared, Some(WHY_INSIDE)) } else { (State::Equal, None) }
    }

    /// The folder `id` was gone through.
    pub fn entered(&mut self, id: u32) {
        self.count(id, false);
        self.nodes[id as usize].marks |= ENTERED;
        if self.nodes[id as usize].both_folders() {
            let (state, why) = self.rolled(id);
            let node = &mut self.nodes[id as usize];
            (node.state, node.why) = (state, why);
        }
        self.count(id, true);
        self.changes += 1;
    }

    /// Every number and the state of every folder once more, after a change
    /// that is not of one row.
    pub fn recount(&mut self) {
        for id in (0..self.nodes.len()).rev() {
            if self.nodes[id].is_rolled() {
                let (state, why) = self.rolled(id as u32);
                let node = &mut self.nodes[id];
                (node.state, node.why) = (state, why);
            }
        }
        self.counts = [0; 8];
        for (node, out) in self.nodes.iter().zip(self.outs(EXCLUDED | GONE)) {
            if !out && !node.is_rolled() {
                self.counts[node.state as usize] += 1;
            }
        }
        self.changes += 1;
    }

    /// For each row: has it, or a folder it is in, one of `marks`?
    pub fn outs(&self, marks: u8) -> Vec<bool> {
        let mut out: Vec<bool> = Vec::with_capacity(self.nodes.len());
        for node in &self.nodes {
            let above = node.parent != TOP && out[node.parent as usize];
            out.push(above || node.is(marks));
        }
        out
    }

    /// The nodes from the first level down to `id`, itself the last.
    pub fn way(&self, id: u32) -> Vec<u32> {
        let mut way = Vec::new();
        let mut at = id;
        while at != TOP {
            way.push(at);
            at = self.nodes[at as usize].parent;
        }
        way.reverse();
        way
    }

    /// Where the entry is, or would be, on `side`. None: the name is none
    /// there.
    pub fn place(&self, id: u32, side: usize) -> Option<Location> {
        let mut at = self.places[side].clone();
        for step in self.way(id) {
            let node = &self.nodes[step as usize];
            at = at.join(node.names[side].as_ref().unwrap_or_else(|| node.name())).ok()?;
        }
        Some(at)
    }

    pub fn path(&self, id: u32) -> Text {
        let mut out = Text::new();
        for (n, step) in self.way(id).into_iter().enumerate() {
            if n > 0 {
                out.push_str("/");
            }
            out.push(self.nodes[step as usize].name());
        }
        out
    }

    // ---- the view ---------------------------------------------------------------

    /// Is the row itself one that is asked for?
    fn matches(&self, node: &Node) -> bool {
        // (a folder of both sides is there for what is in it)
        !node.is_rolled() && self.view.states & node.state.bit() != 0
    }

    fn by_key(&self, ids: &mut [u32]) {
        let node = |id: &u32| &self.nodes[*id as usize];
        let most = |id: &u32, of: fn(&Side) -> Option<i128>| node(id).sides.iter().flatten().filter_map(of).max();
        match self.view.sort {
            Sort::Name => {}
            Sort::Size => ids.sort_by_key(|id| most(id, |s| s.size.filter(|_| !s.is_folder()).map(i128::from))),
            Sort::Time => ids.sort_by_key(|id| most(id, |s| s.mtime_ns)),
            Sort::State => ids.sort_by_key(|id| node(id).state as u8),
        }
        if self.view.reverse {
            ids.reverse();
        }
        if !self.view.flat {
            // folders first, whatever the order
            ids.sort_by_key(|id| !(node(id).is_folder(0) || node(id).is_folder(1)));
        }
    }

    /// Adds what is shown of the entries `kids`. True when something is.
    fn show(&self, kids: std::ops::Range<usize>, open: bool, out: &mut Vec<u32>) -> bool {
        let mut ids: Vec<u32> = (kids.start as u32..kids.end as u32).collect();
        let view = &self.view;
        if !view.flat && (view.sort != Sort::Name || view.reverse) {
            self.by_key(&mut ids);
        }
        let mut any = false;
        for id in ids {
            let node = &self.nodes[id as usize];
            if node.is(GONE) || (node.is(EXCLUDED) && !view.excluded) {
                continue;
            }
            let at = out.len();
            let own = self.matches(node);
            if open && (own || !view.flat) {
                out.push(id);
            }
            let inside = self.show(node.range(), open && (view.flat || node.is(OPEN)), out);
            if !own && !inside && !view.flat {
                out.truncate(at);
            }
            any |= own || inside;
        }
        any
    }

    fn refresh(&mut self) -> bool {
        if self.shown == self.changes {
            return false;
        }
        let mut rows = std::mem::take(&mut self.rows);
        rows.clear();
        self.show(self.top.0 as usize..(self.top.0 + self.top.1) as usize, true, &mut rows);
        if self.view.flat && (self.view.sort != Sort::Name || self.view.reverse) {
            self.by_key(&mut rows);
        }
        self.rows = rows;
        self.shown = self.changes;
        true
    }

    fn row(&self, id: u32) -> Row {
        let node = &self.nodes[id as usize];
        let cell = |s: &Side| Cell { flags: s.flags, size: s.size.filter(|_| !s.is_folder()), mtime_ns: s.mtime_ns, link: s.link.as_ref().map(|link| link.text.clone()) };
        Row {
            id,
            depth: if self.view.flat { 0 } else { node.depth },
            name: node.name().clone(),
            right_name: node.names[1].clone().filter(|name| name != node.name()),
            path: self.path(id),
            state: node.state,
            why: node.why,
            detail: node.detail.as_deref().map(str::to_string),
            left: node.sides[0].as_ref().map(cell),
            right: node.sides[1].as_ref().map(cell),
            open: (node.kids.1 > 0 && (node.is_folder(0) || node.is_folder(1)) && !self.view.flat).then(|| node.is(OPEN)),
            excluded: self.is_out(id),
        }
    }
}

pub(crate) fn too_many(most: usize) -> Error {
    Error::new(Code::Limit).with_detail(format!("more than {most} entries"))
}

fn no_row(id: u32) -> Error {
    Error::new(Code::NotFound).with_detail(format!("no row {id}"))
}

impl Compared {
    pub(crate) fn new(rules: Rules, places: [Location; 2]) -> Compared {
        Compared { data: Mutex::new(Data::new(places, rules.most)), rules, stale: AtomicBool::new(false), busy: AtomicBool::new(false) }
    }

    pub(crate) fn data(&self) -> MutexGuard<'_, Data> {
        lock(&self.data)
    }

    pub fn is_stale(&self) -> bool {
        self.stale.load(Ordering::Acquire)
    }

    /// Is there a sync of it that has not ended?
    pub(crate) fn is_busy(&self) -> bool {
        self.busy.load(Ordering::Acquire)
    }

    pub fn info(&self) -> Info {
        let data = self.data();
        Info {
            places: [data.places[0].to_text(), data.places[1].to_text()],
            done: data.done,
            stale: self.is_stale(),
            rows: data.nodes.len() as u64,
            counts: data.counts,
            excluded: data.nodes.iter().zip(data.outs(EXCLUDED)).filter(|(node, out)| *out && !node.is(GONE)).count() as u64,
            hidden: data.hidden,
            overlap: data.overlap,
            shown: data.rows.len() as u64,
        }
    }

    /// Shows the rows in another way; `poll` makes them.
    pub fn view(&self, view: View) {
        let mut data = self.data();
        if data.view != view {
            data.view = view;
            data.changes += 1;
        }
    }

    /// Takes in what changed: the number of rows that are shown, and whether
    /// they may be others than before. The rows change in no other call.
    pub fn poll(&self) -> (usize, bool) {
        let mut data = self.data();
        let changed = data.refresh();
        (data.rows.len(), changed)
    }

    /// The shown rows from `lo` up to `hi`.
    pub fn rows(&self, lo: usize, hi: usize) -> Vec<Row> {
        let data = self.data();
        let hi = hi.min(data.rows.len());
        data.rows.get(lo..hi).unwrap_or_default().iter().map(|&id| data.row(id)).collect()
    }

    /// Where the row is among those that are shown.
    pub fn index(&self, id: u32) -> Option<usize> {
        self.data().rows.iter().position(|&row| row == id)
    }

    /// Folds the folder `id` in or out, every folder for None; with `deep`
    /// what is in it, too.
    pub fn fold(&self, id: Option<u32>, open: bool, deep: bool) -> Result<()> {
        let mut data = self.data();
        let mut todo = Vec::new();
        match id {
            None => data.nodes.iter_mut().filter(|n| n.kids.1 > 0).for_each(|n| n.set(OPEN, open)),
            Some(id) => {
                data.nodes.get(id as usize).ok_or_else(|| no_row(id))?;
                todo.push(id as usize);
            }
        }
        while let Some(at) = todo.pop() {
            let node = &mut data.nodes[at];
            if node.kids.1 > 0 {
                node.set(OPEN, open);
                if deep {
                    todo.extend(node.range());
                }
            }
        }
        data.changes += 1;
        Ok(())
    }

    /// Takes rows out of the result, with what is in them, or back in; how
    /// many of `ids` were changed. A row in a folder that is out stays out
    /// until that folder is back.
    pub fn exclude(&self, ids: &[u32], out: bool) -> Result<usize> {
        let mut data = self.data();
        if let Some(&id) = ids.iter().find(|&&id| id as usize >= data.nodes.len()) {
            return Err(no_row(id));
        }
        let mut changed = 0;
        for &id in ids {
            let node = &mut data.nodes[id as usize];
            if node.is(EXCLUDED) != out {
                node.set(EXCLUDED, out);
                changed += 1;
            }
        }
        if changed > 0 {
            data.version += 1;
            data.recount();
        }
        Ok(changed)
    }

    pub fn pairs(&self, ids: &[u32]) -> Result<Vec<Pair>> {
        let data = self.data();
        ids.iter()
            .map(|&id| {
                let node = data.nodes.get(id as usize).ok_or_else(|| no_row(id))?;
                let place = |side| data.place(id, side).map(|loc| loc.to_text());
                Ok(Pair { id, places: [place(0), place(1)], facts: [0, 1].map(|side| node.sides[side].as_ref().map(Side::target)) })
            })
            .collect()
    }

    /// The locations of the shown rows from `lo` up to `hi`, of the sides in
    /// `sides` that have them: what `temp::TempPanels::add` takes.
    pub fn places(&self, sides: [bool; 2], lo: usize, hi: usize) -> Vec<Text> {
        let data = self.data();
        let hi = hi.min(data.rows.len());
        let mut out = Vec::new();
        for &id in data.rows.get(lo..hi).unwrap_or_default() {
            for side in [0, 1] {
                if sides[side] && data.nodes[id as usize].has(side) {
                    out.extend(data.place(id, side).map(|loc| loc.to_text()));
                }
            }
        }
        out
    }

    /// The names of the first level that a panel marks, for the left and for
    /// the right: what only that side has, what is newer there, and what
    /// differs without one being newer. With `older` the older one of two as
    /// well. Rows that could not be compared are not among them.
    pub fn marks(&self, older: bool) -> [Vec<Text>; 2] {
        let data = self.data();
        let mut out = [Vec::new(), Vec::new()];
        for node in &data.nodes[data.top.0 as usize..(data.top.0 + data.top.1) as usize] {
            if node.is(EXCLUDED | GONE) {
                continue;
            }
            let marked = match node.state {
                State::LeftOnly => [true, false],
                State::RightOnly => [false, true],
                State::LeftNewer => [true, older],
                State::RightNewer => [older, true],
                State::Different => [true, true],
                State::Equal | State::NotCompared | State::Pending => [false, false],
            };
            for side in [0, 1] {
                if marked[side] {
                    out[side].extend(node.names[side].clone());
                }
            }
        }
        out
    }

    /// The job is over. What it did not come to is not compared.
    pub(crate) fn close(&self, done: bool) {
        let mut data = self.data();
        for node in &mut data.nodes {
            if node.state == State::Pending {
                node.state = State::NotCompared;
                node.why = Some(Code::Cancelled.as_str());
            }
        }
        data.recount();
        data.done = done;
    }
}

/// What a job of this module works on, beside its places.
#[derive(Clone)]
pub(crate) enum Work {
    Compare(Arc<Compared>),
    Sync(Arc<Plan>),
    Twins(Arc<Twins>),
}

/// The work of a job, until it has ended: the queue remembers ended jobs, and
/// they must not keep the results that were dropped.
#[derive(Clone)]
pub struct Task(Arc<Mutex<Option<Work>>>);

impl Task {
    fn new(work: Work) -> Task {
        Task(Arc::new(Mutex::new(Some(work))))
    }

    pub(crate) fn work(&self) -> Option<Work> {
        lock(&self.0).clone()
    }

    /// The job is over.
    pub(crate) fn let_go(&self) {
        let work = lock(&self.0).take();
        if let Some(Work::Sync(plan)) = &work {
            plan.of().busy.store(false, Ordering::Release);
        }
        drop(work);
    }
}

impl std::fmt::Debug for Task {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Task")
    }
}

enum Held {
    Compare(Arc<Compared>),
    Twins(Arc<Twins>),
}

/// The results and the plans of one engine.
#[derive(Default)]
pub(crate) struct Store {
    /// By the number of the job, oldest first.
    results: Mutex<Vec<(u64, Held)>>,
    plans: Mutex<Vec<(u64, u64, Arc<Plan>)>>,
}

/// The place on the disk a location is at: its own, or the one of the file
/// the outermost archive is; without regard to case.
fn on_disk(loc: &Location) -> (String, Text) {
    let (scheme, path) = outermost(loc);
    (scheme, path.lower())
}

fn outermost(loc: &Location) -> (String, Text) {
    let mut at = loc.clone();
    while let Some((outer, _)) = at.nested_parts() {
        at = outer;
    }
    (at.scheme, at.path)
}

/// Is one of the two paths the other, or in it?
fn one_in_other(a: &Text, b: &Text) -> bool {
    let (short, long) = if a.len() <= b.len() { (a.as_bytes(), b.as_bytes()) } else { (b.as_bytes(), a.as_bytes()) };
    let sep = |c: &u8| *c == b'/' || *c == b'\\';
    long.starts_with(short) && (long.len() == short.len() || short.last().is_some_and(sep) || long.get(short.len()).is_some_and(sep))
}

/// A name for the question whether two differ only by case, in the widest
/// sense: no disk is known to take more names for one.
pub(crate) fn wide(name: &Text) -> Text {
    let mut out = Text::new();
    for c in name.chars() {
        match char::from_u32(c) {
            Some(c) => c.to_lowercase().flat_map(char::to_uppercase).flat_map(char::to_lowercase).for_each(|c| out.push_code_point(u32::from(c))),
            None => out.push_code_point(c),
        }
    }
    out
}

/// The paths in the archives a place is in, the outermost first: of the
/// archive in it, and so on, and last of the place itself; none for a place in
/// no archive.
fn members(loc: &Location) -> Vec<Text> {
    let mut out = Vec::new();
    let mut at = loc.clone();
    while let Some((outer, member)) = at.nested_parts() {
        out.push(member);
        at = outer;
    }
    out.reverse();
    out
}

/// Are the two places one, or is one in the other? For a place in an archive
/// that means as well: the file of the archive lies in the other place, also in
/// another archive. By what the folders and the files are, and by the paths;
/// without regard to case where the system does not say what they are.
pub(crate) fn overlaps(places: [&Location; 2], dirs: [&dyn Dir; 2], files: [Option<&ArchiveFile>; 2]) -> bool {
    let inner = places.map(members);
    let ids = [0, 1].map(|n| if inner[n].is_empty() { dirs[n].identity() } else { files[n].and_then(|f| f.facts.dev.zip(f.facts.ino)) });
    let known = ids.iter().all(Option::is_some);
    let texts = places.map(|place| {
        let (scheme, path) = outermost(place);
        (scheme, if known { path } else { path.lower() })
    });
    let one_scheme = texts[0].0 == texts[1].0;
    if let [Some(_), Some(_)] = [inner[0].last(), inner[1].last()] {
        let one_file = || matches!(files, [Some(a), Some(b)] if a.is(&b.facts));
        if texts[0] != texts[1] && !one_file() {
            return false;
        }
        // in one archive: down to the one that is less deep they are the same
        let least = inner[0].len().min(inner[1].len());
        let (a, b) = (&inner[0][..least], &inner[1][..least]);
        let last = least - 1;
        let is_short = |n: usize| inner[n].len() == least;
        return a[..last] == b[..last]
            && (a[last].is_empty() && is_short(0)
                || b[last].is_empty() && is_short(1)
                || one_in_other(&a[last], &b[last]) && (is_short(0) && a[last].len() <= b[last].len() || is_short(1) && b[last].len() <= a[last].len()));
    }
    if one_scheme && one_in_other(&texts[0].1, &texts[1].1) {
        return true;
    }
    // is the place `n`, or the file it is in, somewhere in the other one?
    let within = |n: usize| {
        let Some(id) = dirs[1 - n].identity() else { return false };
        match files[n] {
            Some(file) => file.above.contains(&id),
            None => !dirs[n].in_archive() && (dirs[n].identity() == Some(id) || dirs[n].above().contains(&id)),
        }
    };
    (inner[1].is_empty() && within(0)) || (inner[0].is_empty() && within(1))
}

pub(crate) fn into_itself(place: &Location) -> Error {
    Error::new(Code::Other(INTO_ITSELF)).with_path(&place.to_text()).with_detail("one side is in the other")
}

/// The places a job changes something at.
fn written(spec: &Spec) -> Vec<Location> {
    match spec.kind {
        Kind::Copy | Kind::Move => {
            let mut out = if spec.kind == Kind::Move { spec.sources.clone() } else { Vec::new() };
            if let Some(dest) = &spec.destination {
                for source in &spec.sources {
                    let name = spec.options.name.clone().unwrap_or_else(|| source.name());
                    out.push(dest.join(&name).unwrap_or_else(|_| dest.clone()));
                }
            }
            out
        }
        Kind::Delete | Kind::Rename | Kind::Attrs | Kind::Mkdir | Kind::Sync => spec.sources.clone(),
        Kind::Link | Kind::Pack | Kind::Checksum => spec.destination.iter().cloned().collect(),
        Kind::Size | Kind::Parts | Kind::Find | Kind::Verify | Kind::Compare | Kind::Duplicates => Vec::new(),
    }
}

impl Store {
    /// A job begins or has ended: results of the places it changes are old
    /// now (module text).
    pub fn touched(&self, spec: &Spec) {
        let live: Vec<Arc<Compared>> = lock(&self.results)
            .iter()
            .filter_map(|(_, held)| match held {
                Held::Compare(c) if !c.is_stale() => Some(c.clone()),
                _ => None,
            })
            .collect();
        if live.is_empty() {
            return;
        }
        // (a sync brings its own result up to date)
        let own = match spec.options.work() {
            Some(Work::Sync(plan)) => Some(plan.of().clone()),
            _ => None,
        };
        let written: Vec<(String, Text)> = written(spec).iter().map(on_disk).collect();
        for result in live {
            if own.as_ref().is_some_and(|own| Arc::ptr_eq(own, &result)) {
                continue;
            }
            let places = result.data().places.clone();
            if places.iter().map(on_disk).any(|(scheme, path)| written.iter().any(|(s, p)| *s == scheme && one_in_other(p, &path))) {
                result.stale.store(true, Ordering::Release);
            }
        }
    }

    fn result(&self, id: u64) -> Result<Arc<Compared>> {
        lock(&self.results)
            .iter()
            .find_map(|(at, held)| match held {
                Held::Compare(c) if *at == id => Some(c.clone()),
                _ => None,
            })
            .ok_or_else(|| Error::new(Code::NotFound).with_detail(format!("no compare {id}")))
    }

    fn twins(&self, id: u64) -> Result<Arc<Twins>> {
        lock(&self.results)
            .iter()
            .find_map(|(at, held)| match held {
                Held::Twins(t) if *at == id => Some(t.clone()),
                _ => None,
            })
            .ok_or_else(|| Error::new(Code::NotFound).with_detail(format!("no search for duplicates {id}")))
    }

    fn plan(&self, id: u64) -> Result<Arc<Plan>> {
        lock(&self.plans)
            .iter()
            .find(|(at, _, _)| *at == id)
            .map(|(_, _, plan)| plan.clone())
            .ok_or_else(|| Error::new(Code::Other(PLAN_VOID)).with_detail(format!("no plan {id}")))
    }
}

impl Engine {
    fn store(&self) -> &Store {
        &self.shared().compared
    }

    /// Room for one more result.
    fn room(&self) -> Result<()> {
        let mut results = lock(&self.store().results);
        if results.len() < MAX_RESULTS {
            return Ok(());
        }
        let Some(at) = results.iter().position(|(id, _)| self.jobs.has_ended(*id)) else {
            return Err(Error::new(Code::Limit).with_detail(format!("{MAX_RESULTS} compares are running")));
        };
        let (id, _) = results.remove(at);
        drop(results);
        lock(&self.store().plans).retain(|(_, of, _)| *of != id);
        Ok(())
    }

    /// Starts to compare the folder `left` with the folder `right`; the
    /// number of the job, which is the number of the result, too. `away`: for
    /// each side the links that lead away and may be passed.
    pub fn compare_start(&self, places: [Location; 2], away: [Allowed; 2], rules: Rules) -> Result<u64> {
        self.compare_with(Spec::new(Kind::Compare, places.to_vec(), None, Options::default()), away, rules)
    }

    pub(crate) fn compare_with(&self, mut spec: Spec, away: [Allowed; 2], rules: Rules) -> Result<u64> {
        self.room()?;
        let [left, right] = &spec.sources[..] else { return Err(Error::new(Code::InvalidArgument).with_detail("two places are compared")) };
        let result = Arc::new(Compared::new(rules, [left.clone(), right.clone()]));
        spec.options.task = Some(Task::new(Work::Compare(result.clone())));
        self.start_with(spec, away.to_vec(), Held::Compare(result))
    }

    /// Keeps the result, and starts the job. (In this order: a job that
    /// changes files and ends just now is to find the result.)
    fn start_with(&self, spec: Spec, away: Vec<Allowed>, held: Held) -> Result<u64> {
        let id = self.shared().next_id();
        lock(&self.store().results).push((id, held));
        self.jobs.submit_sided(spec, Some(away), Some(id)).inspect_err(|_| {
            self.compare_forget(id);
        })
    }

    /// The result of a compare; `not-found` when it is not kept (any more).
    pub fn compared(&self, id: u64) -> Result<Arc<Compared>> {
        self.store().result(id)
    }

    /// Drops a result with its plans. A job that is still at work on it goes
    /// on with what it has. False: there is none.
    pub fn compare_forget(&self, id: u64) -> bool {
        lock(&self.store().plans).retain(|(_, of, _)| *of != id);
        let mut results = lock(&self.store().results);
        let before = results.len();
        results.retain(|(at, _)| *at != id);
        results.len() < before
    }

    /// Starts to look for files that are there twice, in one or two folders
    /// (`twins.rs`).
    pub fn duplicates_start(&self, places: Vec<Location>, away: Vec<Allowed>, rules: Rules) -> Result<u64> {
        self.duplicates_with(Spec::new(Kind::Duplicates, places, None, Options::default()), away, rules)
    }

    pub(crate) fn duplicates_with(&self, mut spec: Spec, away: Vec<Allowed>, rules: Rules) -> Result<u64> {
        if !(1..=2).contains(&spec.sources.len()) || away.len() != spec.sources.len() {
            return Err(Error::new(Code::InvalidArgument).with_detail("duplicates are looked for in one or two places"));
        }
        self.room()?;
        let twins = Arc::new(Twins::new(rules, &spec.sources));
        spec.options.task = Some(Task::new(Work::Twins(twins.clone())));
        self.start_with(spec, away, Held::Twins(twins))
    }

    pub fn duplicates(&self, id: u64) -> Result<Arc<Twins>> {
        self.store().twins(id)
    }

    /// Makes a plan of the compare `id` (`plan.rs`): what a sync by `rule`
    /// would do, for `rows` and what is in them, or for everything. Changes
    /// nothing. Where a listing does not tell which file an entry is (FAT, some
    /// shares), the entries that would go or be copied are looked at.
    pub fn sync_plan(&self, id: u64, rule: Rule, rows: Option<&[u32]>) -> Result<PlanInfo> {
        let result = self.compared(id)?;
        let number = self.shared().next_id();
        let plan = Arc::new(plan::build(number, id, result, rule, rows)?);
        self.look_exactly(&plan);
        let info = plan.info();
        let mut plans = lock(&self.store().plans);
        if plans.len() >= MAX_PLANS {
            plans.remove(0);
        }
        plans.push((number, id, plan));
        Ok(info)
    }

    /// Completes the facts of the entries the plan reads or takes away. One
    /// that is not what was compared, or cannot be looked at, stays as it is,
    /// and the run says so.
    fn look_exactly(&self, plan: &Plan) {
        let ctl = Control::new();
        for (side, rows) in plan.inexact().into_iter().enumerate() {
            if rows.is_empty() {
                continue;
            }
            let of = plan.of();
            let (place, away, id) = {
                let data = of.data();
                (data.places[side].clone(), data.away[side].clone(), data.roots[side].id)
            };
            let root = self.shared().resolve(&place).and_then(|(provider, path)| crate::provider::open_dir_checked(&provider, &path, &away, &ctl));
            let Some(root) = root.ok().filter(|root| id.is_some() && root.identity() == id) else { continue };
            let mut way = ways::Way::new(root);
            for row in rows {
                let (steps, name, was) = {
                    let data = of.data();
                    let node = &data.nodes[row as usize];
                    let (Some(name), Some(was)) = (node.names[side].clone(), node.sides[side].clone()) else { continue };
                    (data.steps(node.parent, side, |_| None), name, was)
                };
                if way.go(&steps, &ctl).is_err() {
                    continue;
                }
                let Ok((_, mut now)) = was.as_now(way.here(), &name, &ctl) else { continue };
                now.flags |= was.flags & LINK;
                if was.is_still(&now) {
                    let mut data = of.data();
                    if let Some(there) = &mut data.nodes[row as usize].sides[side] {
                        (there.dev, there.ino, there.change_ns) = (now.dev, now.ino, now.change_ns);
                    }
                }
            }
        }
    }

    /// A plan that is kept; `plan-void` for one that is not.
    pub fn plan(&self, id: u64) -> Result<Arc<Plan>> {
        self.store().plan(id)
    }

    pub fn sync_forget(&self, plan: u64) -> bool {
        let mut plans = lock(&self.store().plans);
        let before = plans.len();
        plans.retain(|(id, _, _)| *id != plan);
        plans.len() < before
    }

    /// Runs the plan `id` as a job; its number. `plan-void` when it was run,
    /// or its result is older than a change (module text).
    pub fn sync_run(&self, id: u64, options: Options) -> Result<u64> {
        self.sync_with(id, options, |_| {})
    }

    pub(crate) fn sync_with(&self, id: u64, options: Options, last: impl FnOnce(&mut Spec)) -> Result<u64> {
        let plan = self.plan(id)?;
        let (places, away) = {
            let data = plan.of().data();
            (data.places.to_vec(), data.away.to_vec())
        };
        plan.take()?;
        let options = Options { follow_links: plan.of().rules.links == Links::Follow, task: Some(Task::new(Work::Sync(plan))), ..options };
        let mut spec = Spec::new(Kind::Sync, places, None, options);
        last(&mut spec);
        let of = self.plan(id)?.of().clone();
        self.jobs.submit_sided(spec, Some(away), None).inspect_err(|_| of.busy.store(false, Ordering::Release))
    }
}

/// Is the job one of this module with what it needs (`ops::check`)?
pub(crate) fn check(spec: &Spec) -> Result<()> {
    let fits = match (spec.options.work(), spec.kind) {
        (Some(Work::Compare(_)), Kind::Compare) | (Some(Work::Sync(_)), Kind::Sync) => spec.sources.len() == 2,
        (Some(Work::Twins(_)), Kind::Duplicates) => (1..=2).contains(&spec.sources.len()),
        (None, kind) => !matches!(kind, Kind::Compare | Kind::Sync | Kind::Duplicates),
        _ => false,
    };
    if fits {
        return Ok(());
    }
    Err(Error::new(Code::InvalidArgument).with_detail("a job of this kind is started by a call of its own"))
}

/// The file on the disk an archive is in.
#[derive(Clone, Debug)]
pub(crate) struct ArchiveFile {
    pub facts: Side,
    /// What the folder it is in is, and the folders above that.
    pub above: Vec<(u64, u64)>,
}

impl ArchiveFile {
    /// Is it the file with these facts, or can it be? By the number; on a volume
    /// that has none, two files of one size and time are taken for one. (False
    /// when a place does not even tell the volume.)
    pub fn is(&self, side: &Side) -> bool {
        let own = &self.facts;
        let numbered = own.ino.is_some() && side.ino.is_some();
        may_be_one((own.dev, own.ino), (side.dev, side.ino)) && (numbered || (own.size, own.mtime_ns) == (side.size, side.mtime_ns))
    }
}

/// The file the archive of `loc` is in; None for a place in no archive, or
/// when the file cannot be looked at.
pub(crate) fn archive_file(shared: &Shared, loc: &Location, away: &Allowed, ctl: &crate::provider::Control) -> Option<ArchiveFile> {
    loc.nested_parts()?;
    let mut at = loc.clone();
    while let Some((outer, _)) = at.nested_parts() {
        at = outer;
    }
    let (provider, path) = shared.resolve(&at.parent()?).ok()?;
    let dir = crate::provider::open_dir_checked(&provider, &path, away, ctl).ok()?;
    let entry = dir.stat(&at.name(), true, ctl).ok()?;
    let above = dir.identity().into_iter().chain(dir.above()).collect();
    Some(ArchiveFile { facts: Side::of(entry.flags, entry.stat.as_ref(), false), above })
}

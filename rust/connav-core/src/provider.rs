//! `Provider`: what a file system is to the engine.
//!
//! Local files, an archive, a temp panel and a site (SFTP, SCP, FTP) each implement
//! this trait; listings, readers and (from phase 11) jobs talk to nothing
//! else. The shape allows for the slow and the odd ones:
//!
//! * every call takes a [`Control`]. A provider that waits (a remote site)
//!   looks at it while it waits and ends with `cancelled`; a local call is
//!   short and may ignore it;
//! * `list` hands entries to a callback as they arrive, in the order the
//!   provider has them, so a listing shows a slow directory while it loads
//!   and stops it by returning an error from the callback;
//! * every call may block: callers are engine threads, or binding calls that
//!   released the interpreter lock. A provider never calls back into Python
//!   and never keeps a caller's data;
//! * a path is the provider's own path text (`Location::path`), already
//!   normalised by `location.rs`;
//! * what a provider cannot do it says in [`Caps`] and answers with
//!   `unsupported`; the defaults below do that, so a read-only provider
//!   writes only the reading half.
//!
//! Writing goes through [`Writer`]: nothing is visible under the final name
//! before `commit`, and `abort` (or dropping the writer) leaves nothing
//! behind. The local provider writes `<name>.connav-part` and renames it.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::people::People;
use crate::text::Text;

// The bits of an entry's `flags`: the same values as `DIR`, `LINK`, ... of
// `console_ui/widgets_files.py`, because a row's flags are these.
pub const DIR: u32 = 1;
pub const LINK: u32 = 2;
pub const HIDDEN: u32 = 4;
pub const EXEC: u32 = 8;
pub const ARCHIVE: u32 = 16;
pub const BROKEN: u32 = 32;
pub const SPECIAL: u32 = 64;
pub const PARENT: u32 = 128;
/// A row of a temp panel that leads away from this machine and was not
/// looked at (`temp.rs`, "Held rows"). Not one of the widget's flags.
pub const HELD: u32 = 256;

/// What a provider can do: a set of the bits below.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Caps(pub u32);

impl Caps {
    /// `list`, `stat`, `open_read`.
    pub const READ: u32 = 1;
    /// `open_write`.
    pub const WRITE: u32 = 1 << 1;
    /// `mkdir`.
    pub const MKDIR: u32 = 1 << 2;
    /// `remove`, `rmdir`.
    pub const DELETE: u32 = 1 << 3;
    /// `rename` inside the provider.
    pub const RENAME: u32 = 1 << 4;
    /// `link` with `LinkKind::Symbolic`, and `read_link`.
    pub const SYMLINK: u32 = 1 << 5;
    /// `link` with `LinkKind::Hard`.
    pub const HARDLINK: u32 = 1 << 6;
    /// `link` with `LinkKind::Junction`.
    pub const JUNCTION: u32 = 1 << 7;
    /// `set_attrs` takes `mode` (Unix permission bits).
    pub const MODE: u32 = 1 << 8;
    /// `set_attrs` takes `uid` and `gid`.
    pub const OWNER: u32 = 1 << 9;
    /// `set_attrs` takes the times.
    pub const TIMES: u32 = 1 << 10;
    /// `Stat::attrs` holds Windows attribute bits and `set_attrs` takes them.
    pub const WIN_ATTRS: u32 = 1 << 11;
    /// `Stat::ctime_ns` is when the entry was made (else: when it last changed).
    pub const BIRTH_TIME: u32 = 1 << 12;
    /// Reading at any offset costs the same (else: going back is expensive).
    pub const RANDOM_READ: u32 = 1 << 13;
    /// Every call may take long or time out (a remote side).
    pub const SLOW: u32 = 1 << 14;
    /// Names that differ only by case are the same file.
    pub const CASE_BLIND: u32 = 1 << 15;
    /// A folder's `mtime_ns` moves when an entry comes, goes or is renamed,
    /// and asking for it is cheap: a listing may watch it.
    pub const WATCH: u32 = 1 << 16;
    /// `space` answers.
    pub const SPACE: u32 = 1 << 17;
    /// Entries of one folder are in different places: `origin` answers.
    pub const ORIGIN: u32 = 1 << 18;

    pub fn has(self, bit: u32) -> bool {
        self.0 & bit == bit
    }
}

/// Lets a caller stop a call that waits. Clones share the flag. One that is
/// made with a time limit stops its call by itself when the time is over;
/// a system call that blocks is not ended by either.
#[derive(Clone, Debug, Default)]
pub struct Control {
    stop: Arc<AtomicBool>,
    until: Option<std::time::Instant>,
    /// How often `rest` was called.
    #[cfg(test)]
    pub rests: Arc<std::sync::atomic::AtomicUsize>,
}

impl Control {
    pub fn new() -> Control {
        Control::default()
    }

    /// `check` fails with `timed-out` when `limit` is over.
    pub fn with_timeout(limit: std::time::Duration) -> Control {
        // a time beyond what the clock can say is no limit
        Control { until: std::time::Instant::now().checked_add(limit), ..Control::default() }
    }

    /// This one, with `limit` from now on when it has less time than that: a
    /// cancel of either stops both.
    pub fn at_least(&self, limit: std::time::Duration) -> Control {
        let until = self.until.map(|until| until.max(std::time::Instant::now() + limit));
        Control { until, ..self.clone() }
    }

    pub fn cancel(&self) {
        self.stop.store(true, Ordering::Release);
    }

    /// The error of a call that was to stop when this says so: `cancelled`
    /// or `timed-out` when it did, else what `failed` makes.
    pub fn or(&self, failed: impl FnOnce() -> Error) -> Error {
        self.check().err().unwrap_or_else(failed)
    }

    /// A moment between two tries of a call that waits for something.
    pub fn rest(&self, moment: std::time::Duration) {
        #[cfg(test)]
        self.rests.fetch_add(1, Ordering::AcqRel);
        std::thread::sleep(moment);
    }

    fn is_late(&self) -> bool {
        self.until.is_some_and(|until| std::time::Instant::now() >= until)
    }

    /// Must the call stop, because of `cancel` or the time limit?
    pub fn is_cancelled(&self) -> bool {
        self.stop.load(Ordering::Acquire) || self.is_late()
    }

    /// `Err(cancelled)` once `cancel` was called, `Err(timed-out)` when the
    /// time limit is over.
    pub fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err(Error::cancelled())
        } else if self.is_late() {
            Err(Error::new(Code::TimedOut))
        } else {
            Ok(())
        }
    }
}

/// What is known about an entry itself, never about what a link points to
/// (unless a call says it follows). A provider leaves out what it does not
/// have. Times are nanoseconds since 1970-01-01 UTC.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Stat {
    /// Bytes.
    pub size: Option<u64>,
    pub mtime_ns: Option<i128>,
    /// `st_mode`: the type bits and the permission bits. On Windows what
    /// Python's `os.lstat` makes of the attributes.
    pub mode: Option<u32>,
    pub uid: Option<u32>,
    pub gid: Option<u32>,
    /// The owner's and the group's name when the provider has them itself;
    /// else a listing asks `owner_name` with `uid` and `gid`.
    pub owner: Option<Arc<Text>>,
    pub group: Option<Arc<Text>>,
    /// The entry is on a server, and `uid` and `gid` are numbers there:
    /// their names come from here and from nowhere else.
    pub people: Option<Arc<People>>,
    /// Hard links.
    pub nlink: Option<u64>,
    /// See `Caps::BIRTH_TIME`.
    pub ctime_ns: Option<i128>,
    pub atime_ns: Option<i128>,
    /// See `Caps::WIN_ATTRS`; 0 elsewhere.
    pub attrs: u32,
    /// Two entries with the same pair are the same file (hard links, a copy
    /// onto itself). None when the provider cannot tell cheaply. `dev` alone: the
    /// entry is on that volume, and the volume says nothing of which one it is
    /// (`is_number`): it can be any other entry there (`may_be_one`).
    pub dev: Option<u64>,
    pub ino: Option<u64>,
    /// The time of the last change of the entry itself: its bytes, its
    /// attributes or mode, its name, its links. `st_ctime` on Unix (there
    /// the same number as `ctime_ns`), the change time of Windows
    /// (`sys::windows::HandleInfo::changed`; a listing has it too, where the
    /// file system gives files lasting numbers). None where the file system
    /// keeps none (FAT) and where nobody asked.
    pub change_ns: Option<i128>,
}

/// Does a file system say with the number `ino` which entry it is? 0 stands for
/// none, and all bits set for one that does not fit into 64 bits (Windows:
/// FILE_INVALID_FILE_ID; ReFS has numbers of 128). Then every such entry of the
/// volume has the same number. A listing, an open file and a job go by this.
pub fn is_number(ino: u64) -> bool {
    !matches!(ino, 0 | u64::MAX)
}

/// What the folder `dir` is (`Dir::identity`), when its number says it and stays
/// with it: not for a folder in an archive.
pub fn number_of(dir: &dyn Dir) -> Option<(u64, u64)> {
    dir.identity().filter(|(_, ino)| is_number(*ino) && !dir.in_archive())
}

/// Can the two be one entry, given `dev` and `ino` of each? For a guard that keeps
/// a job from working on a thing with itself: a volume that has no number for one
/// of them does not say that they are two. False where a place tells no volume
/// either (a server): there the paths are all there is.
pub fn may_be_one(a: (Option<u64>, Option<u64>), b: (Option<u64>, Option<u64>)) -> bool {
    a.0.is_some() && a.0 == b.0 && (a.1.is_none() || b.1.is_none() || a.1 == b.1)
}

/// Are the two open folders one? None: nothing says it. By their numbers where
/// the volume has them, else only one path says that they are one: two paths can
/// lead to one folder (a share with two names, a link on the server).
pub fn one_folder(a: &dyn Dir, b: &dyn Dir) -> Option<bool> {
    if a.untrusted() != b.untrusted() || a.in_archive() != b.in_archive() {
        return Some(false);
    }
    match (a.identity(), b.identity()) {
        (Some(x), Some(y)) if x.0 != y.0 => Some(false),
        (Some(x), Some(y)) if is_number(x.1) && is_number(y.1) => Some(x.1 == y.1),
        _ => (a.path() == b.path()).then_some(true),
    }
}

/// `unchanged`, for an entry that is taken away after it was read: where neither
/// look has a number for it, the size and the times decide.
pub fn unchanged_by_facts(was: &Stat, now: &Stat) -> bool {
    let told = was.size.is_some() || was.mtime_ns.is_some();
    let one_volume = was.dev.is_none() || now.dev.is_none() || was.dev == now.dev;
    let numbered = |st: &Stat| Stat { dev: Some(0), ino: Some(0), ..st.clone() };
    unchanged(was, now) || (told && one_volume && was.ino.is_none() && now.ino.is_none() && unchanged(&numbered(was), &numbered(now)))
}

/// Is `now` the entry `was` was, with nothing done to it since, as far as
/// the facts tell: the same identity (`dev` and `ino`, which both must
/// have), the same size, the same modification time and the same change
/// time. The change time counts when both have one; where a file system
/// keeps none, or one side comes from a listing, the four other facts
/// decide. A program can set a modification time back after it wrote, and
/// cannot set the change time: with it, bytes written in place, a new mode
/// or attribute, a new name and a new hard link all show. For a move that
/// means the source stays (`changed`) whenever anything was done to it
/// while it was copied, which is the safe side.
pub fn unchanged(was: &Stat, now: &Stat) -> bool {
    was.dev.is_some()
        && was.ino.is_some()
        && (was.dev, was.ino, was.size, was.mtime_ns) == (now.dev, now.ino, now.size, now.mtime_ns)
        && (was.change_ns.is_none() || now.change_ns.is_none() || was.change_ns == now.change_ns)
}

/// One entry of a folder.
#[derive(Clone, Debug, PartialEq)]
pub struct Entry {
    pub name: Text,
    /// `DIR` (a folder, or a link to one), `LINK`, `BROKEN` (a link to
    /// nothing), `SPECIAL` (neither file, folder nor link), `HIDDEN`,
    /// `EXEC`. `ARCHIVE` and `PARENT` are never set by a provider.
    pub flags: u32,
    /// None when the entry is listed but its stat failed.
    pub stat: Option<Stat>,
}

impl Entry {
    pub fn is_dir(&self) -> bool {
        self.flags & DIR != 0
    }

    pub fn is_link(&self) -> bool {
        self.flags & LINK != 0
    }
}

/// What a file on a Windows disk keeps in its stream `Zone.Identifier`: the
/// mark that it came from the internet. The bytes are copied as they are
/// and are never taken for a name or a path. When they cannot be had, or
/// are too many, a short mark stands for them (`sys::windows::read_zone`).
pub type Zone = Arc<[u8]>;

/// See `Reader::origin`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Origin {
    /// The mark of the file on the disk that the bytes come from: the file
    /// itself, or the outermost archive it is in. None: it has none, or
    /// the system or the provider has no such thing; never that it could
    /// not be read.
    pub zone: Option<Zone>,
    /// Bytes of archives inside archives that are held in memory for this
    /// reader, over all levels.
    pub held: u64,
}

/// Reads a file. Dropping it closes it.
pub trait Reader: Send {
    /// The size in bytes when it is known.
    fn size(&self) -> Option<u64>;

    /// Up to `buf.len()` bytes that start at `offset`; fewer near the end,
    /// 0 at or after the end. See `Caps::RANDOM_READ` for the cost of an
    /// offset that goes back.
    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize>;

    /// The facts of the file that is open, whatever its name stands for by
    /// now; for a reader that opens it for each read (`open_view`) of the one
    /// that the last call had open. None when the provider cannot tell.
    fn stat(&self) -> Option<Stat> {
        None
    }

    /// `Dir::mount_id` of the file that is open.
    fn mount_id(&self) -> Option<u64> {
        None
    }

    /// Where the bytes come from. May ask the system.
    fn origin(&self) -> Origin {
        Origin::default()
    }

    /// Asks the provider for the size again (a file that grows).
    fn refresh(&mut self) -> Result<Option<u64>> {
        Ok(self.size())
    }
}

/// How `open_write` treats a file that is there.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum WriteMode {
    /// Fail with `exists`.
    #[default]
    Create,
    /// Replace it at `commit`.
    Replace,
    /// Write after its end (also: go on with a partial copy). `abort` cuts
    /// it back to the length it had.
    Append,
}

#[derive(Clone, Debug, Default)]
pub struct WriteOptions {
    pub mode: WriteMode,
    /// The number of bytes that will come, when the caller knows.
    pub size_hint: Option<u64>,
    /// Permission bits of a new file, where the provider has them.
    pub unix_mode: Option<u32>,
    /// For `Append`: the file the caller looked at before it decided to
    /// append. The writer then opens the name without following a link,
    /// creates nothing, and writes only when what it opened is that file
    /// with that length, and with that time where the file has no number;
    /// anything else is the error `changed` and nothing is written. None: the
    /// name is opened as it is, through a link too.
    pub expect: Option<Expected>,
    /// For `Replace`: the entry the caller looked at. It is replaced only when
    /// it is still that one; anything else, and nothing at the name, is the
    /// error `changed`, nothing is written over and no part file stays. A
    /// provider that keeps no such rule itself is not given this: the job
    /// compares before it writes.
    pub replaces: Option<Target>,
    /// For `Create`: a folder has the name now, and the caller takes it away
    /// before `commit`, which gives the name only while it is free. A provider
    /// that writes no part file does not know this.
    pub in_place_of_folder: bool,
    /// With `replaces`: the new file gets the rights of the one it replaces
    /// (`Writer::keep_rights`), and `Attrs::mode`, `uid` and `gid` do not
    /// count. With `Create` only `OwnerOnly`: it is for its owner alone.
    pub rights: Option<Rights>,
    /// What `commit` will be given, as far as the caller knows it before
    /// the first byte: a packed tar has a member's facts before its bytes.
    pub attrs: Attrs,
    /// The mark of the web the new file gets before it has its name
    /// (`Writer::mark`). Where the file system or the provider has no place
    /// for it the file is written without, and nothing is said.
    pub zone: Option<Zone>,
}

/// See `WriteOptions::rights`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rights {
    /// All of them, or the file is not replaced.
    Keep,
    /// All of them, or the new file is for its owner alone.
    OwnerOnly,
}

/// What an entry was at one look: see `WriteOptions::replaces`. Every part
/// counts, one that is None too, but the last: a change time that is None is
/// one the caller does not know.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct Target {
    pub dev: Option<u64>,
    pub ino: Option<u64>,
    pub size: Option<u64>,
    pub mtime_ns: Option<i128>,
    /// What a link at the name holds; None: it is no link.
    pub link: Option<Text>,
    /// `Stat::change_ns`, which no program can set back: with it bytes that
    /// were written in place and a new file with an old number show too, and
    /// so do new rights, another name and another hard link.
    pub change_ns: Option<i128>,
}

impl Target {
    pub fn of(st: &Stat, link: Option<Text>) -> Target {
        Target { dev: st.dev, ino: st.ino, size: st.size, mtime_ns: st.mtime_ns, link, change_ns: st.change_ns }
    }

    /// Is `now` the entry that was looked at?
    pub fn is_still(&self, now: &Target) -> bool {
        self.change_ns.is_none_or(|_| self.change_ns == now.change_ns) && self.but_for_the_change() == now.but_for_the_change()
    }

    /// The pair that says which entry it is: a volume alone does not, and a
    /// listing may not name it.
    pub(crate) fn id(&self) -> Option<(u64, u64)> {
        self.dev.zip(self.ino)
    }

    fn but_for_the_change(&self) -> impl PartialEq + '_ {
        (self.id(), self.size, self.mtime_ns, &self.link)
    }
}

/// See `WriteOptions::expect`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Expected {
    /// `Stat::dev` and `Stat::ino` of the file; None when the provider
    /// has none (then the length and the time are compared).
    pub identity: Option<(u64, u64)>,
    pub len: u64,
    /// `Stat::mtime_ns`, where `identity` is None; None: it is not compared.
    pub mtime_ns: Option<i128>,
}

impl Expected {
    /// What a look at the file told.
    pub fn of(st: &Stat) -> Expected {
        let identity = st.dev.zip(st.ino);
        Expected { identity, len: st.size.unwrap_or(0), mtime_ns: st.mtime_ns.filter(|_| identity.is_none()) }
    }
}

/// The code of an error that says: the file is not the one that was looked
/// at (`Code::Other`).
pub const CHANGED: &str = "changed";
/// The code of a note: an entry has less of set-user-id and set-group-id than
/// a change of its attributes asked for (`ops.rs`, "The job `attrs`").
pub const SETID_CLEARED: &str = "setid-cleared";

/// The code of an error that says: the new file cannot have the rights of the
/// one it was to replace, so nothing was replaced (`Code::Other`). The detail
/// says what cannot be kept, words with commas between them (`local.rs`,
/// "Rights").
pub const RIGHTS_NOT_KEPT: &str = "rights-not-kept";
/// The code of a note: the new file is for its owner alone, since it cannot
/// have the rights of the one it replaced. The detail as above.
pub const OWNER_ONLY: &str = "owner-only";

/// The code of an error that says: the new file has the bytes and not the
/// mark of the web (`Code::Other`).
pub const NO_MARK: &str = "no-mark";

/// The code for a link that the place it is to be made in cannot hold.
pub const NO_LINKS: &str = "no-links";

/// The code of an error that says: the system wants a privilege for this that
/// the account does not have (`Code::Other`; Windows, 1314). The one that is
/// met here is the one to make symbolic links.
pub const NO_PRIVILEGE: &str = "no-privilege";

/// The code of an error that says: the link leads to a server or a device,
/// and the engine does not go there because a link says so (`Code::Other`).
/// `Error::path` is the link and `Error::link` its text.
pub const NETWORK_LINK: &str = "network-link";

/// Why a place counts as one of another machine (`Error::reason` with
/// `NETWORK_LINK`, `Engine::away_reason`): a code a caller has a sentence for.
pub mod reason {
    /// A share, a drive letter a server serves, a network mount.
    pub const SERVER: &str = "server";
    /// A drive of Windows seen from the Linux subsystem. Nothing there says
    /// whether the letter is a disk of this machine or a server's
    /// (`roots.rs`).
    pub const WINDOWS_DRIVE: &str = "windows-drive";
    /// A place where the system mounts something when it is entered; what,
    /// is not known.
    pub const ON_DEMAND: &str = "on-demand";
    /// A device, or a form of a path of which it is not known where it is.
    pub const UNKNOWN: &str = "unknown";
    /// The link is on another machine and leads back to this one.
    pub const BACK: &str = "back";
    /// The text of the link cannot be read. No pair lets it pass.
    pub const UNREADABLE: &str = "unreadable";
    /// Not with `NETWORK_LINK` but with `Code::Unsupported`: a junction that
    /// is on another machine. Its text names a disk of that machine, which
    /// has no name here, so no pair lets it pass.
    pub const JUNCTION: &str = "junction";

    // of `permission`, when attributes are changed

    /// The entry has the inode flag `i`, which refuses every change.
    pub const IMMUTABLE: &str = "immutable";
    /// The entry has the inode flag `a`: one can only add to it.
    pub const APPEND_ONLY: &str = "append-only";
    /// The flags `i` and `a` are changed only with the right for it
    /// (`inode.rs`).
    pub const NO_RIGHT: &str = "no-right";
}

/// Writes one file. The bytes arrive in order. Dropping a writer without
/// `commit` is `abort`.
pub trait Writer: Send {
    /// All of `data`.
    fn write(&mut self, data: &[u8]) -> Result<()>;

    /// Makes the file appear under its name, complete, with `attrs` applied
    /// as far as the provider can. On an error nothing is left behind.
    fn commit(self: Box<Self>, attrs: &Attrs) -> Result<()>;

    /// `commit`, for a caller that says what became of the rights
    /// (`keep_rights`) when the old file's were changed at the very end.
    /// `Some`: the file is whole and has its name. With the code `owner-only`
    /// it is for its owner alone; with `rights-not-kept` that is not certain,
    /// and the detail says what it has.
    fn commit_and_tell(self: Box<Self>, attrs: &Attrs) -> Result<Option<Error>> {
        self.commit(attrs).map(|()| None)
    }

    /// Removes what was written.
    fn abort(self: Box<Self>);

    /// Gives the new file `WriteOptions::zone` now, for a caller that goes
    /// on without: the error is `no-mark`, and a `commit` after it makes the
    /// file without the mark. A `commit` that comes without this call writes
    /// the mark itself, and fails when it cannot.
    fn mark(&mut self) -> Result<()> {
        Ok(())
    }

    /// Gives the new file the rights of the one it will replace
    /// (`WriteOptions::rights`), after its last byte and after `mark`. `Some`:
    /// what could not be kept, and the file is for its owner alone (a file that
    /// replaces nothing had nothing to keep: None); the error
    /// `rights-not-kept`: it is not to be committed. `commit` looks whether
    /// the old file still has them.
    fn keep_rights(&mut self) -> Result<Option<String>> {
        Err(Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_detail("an archive keeps no rights"))
    }

    /// Does the file take the times of `attrs`? False: the system refuses
    /// one of them, and a commit with it would fail.
    fn takes_times(&mut self, _attrs: &Attrs) -> bool {
        true
    }

    /// Is every byte that was written there? A server can refuse the last ones late.
    /// For a caller that takes something away for the new file before `commit`: the
    /// error is the one `commit` would say, and the writer is to be aborted then. The
    /// default has nothing to wait for.
    fn settled(&mut self) -> Result<()> {
        Ok(())
    }

    /// Asks the system to write what was written so far to the medium, for
    /// a caller that wants a finished file to survive a power cut. The
    /// default does nothing: a provider without such a thing has it done.
    fn sync(&mut self) -> Result<()> {
        Ok(())
    }

    /// Writes `data` over bytes that were written already, from `at` on:
    /// for a format whose head holds what is known at the end. `invalid-
    /// argument` for a place behind the last byte; `unsupported` where a
    /// writer cannot go back.
    fn rewrite(&mut self, _at: u64, _data: &[u8]) -> Result<()> {
        Err(Error::unsupported("this writer does not go back"))
    }

    /// Takes the bytes behind the first `len` away again. As `rewrite`.
    fn cut(&mut self, _len: u64) -> Result<()> {
        Err(Error::unsupported("this writer does not go back"))
    }

    /// What the file is that this writer writes (the pair `Stat::dev` and
    /// `Stat::ino` hold): the file that has the target's name after
    /// `commit`. None when the provider cannot tell.
    fn identity(&self) -> Option<(u64, u64)> {
        None
    }

    /// The name that file has now, in the folder of the target: a part file has
    /// one of its own. Whoever finds it in another folder has the same folder by
    /// another way. None in an archive.
    fn name_now(&self) -> Option<Text> {
        None
    }
}

/// What `set_attrs` and `Writer::commit` set; None leaves a value alone.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Attrs {
    /// Permission bits (with setuid, setgid, sticky as given).
    pub mode: Option<u32>,
    /// Some: set-user-id and set-group-id come from `mode` only when the entry
    /// still has them after its owner and its group were set, and those named
    /// here in any case. So what the system takes away with the old owner is
    /// not put back.
    pub setid_only: Option<u32>,
    pub uid: Option<u32>,
    pub gid: Option<u32>,
    pub mtime_ns: Option<i128>,
    pub atime_ns: Option<i128>,
    /// When the entry was made, where `Caps::BIRTH_TIME` holds.
    pub ctime_ns: Option<i128>,
    /// Windows attribute bits, where `Caps::WIN_ATTRS` holds.
    pub win_attrs: Option<u32>,
    /// Inode flags to set and to clear (`inode.rs`), where `Dir::inode_flags`
    /// gives some; one in both is set. A flag of a folder alone is left out
    /// for a file.
    pub inode: Option<(u32, u32)>,
}

impl Attrs {
    pub fn is_empty(&self) -> bool {
        *self == Attrs { setid_only: self.setid_only, ..Attrs::default() }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum LinkKind {
    /// A symbolic link. Windows has two kinds of them, for a file and for a
    /// folder, and wants to know which one to make: a provider finds out
    /// where it can do so without asking a server the user did not name
    /// (`Dir::link_leads_to_folder`), and else makes the one for a file.
    Symbolic,
    /// A symbolic link that is marked as one to a file, or to a folder: the
    /// kind is known and the target is not looked at. The same as
    /// `Symbolic` where there is one kind only.
    SymbolicFile,
    SymbolicFolder,
    Hard,
    /// A Windows junction (a folder link that needs no privilege).
    Junction,
}

#[derive(Clone, Debug)]
pub struct WalkOptions {
    /// Go into folders behind links too. Off: a link is reported and never
    /// entered, which is what a recursive delete needs.
    pub follow_links: bool,
    /// Folders below the start that are entered at most; None: no limit but
    /// `MAX_WALK_DEPTH`.
    pub max_depth: Option<u32>,
}

impl Default for WalkOptions {
    fn default() -> WalkOptions {
        WalkOptions { follow_links: false, max_depth: None }
    }
}

/// Depth at which `walk` stops going down whatever the options say: links
/// in a circle end here when `follow_links` is on.
pub const MAX_WALK_DEPTH: u32 = 256;

/// What `walk` reports. `path` is the provider path of the entry, for
/// showing. `dir` is the open folder the entry is in, when the provider
/// holds its folders open (the local one does): a visitor that reads,
/// changes or removes the entry does it through `dir` and `entry.name`
/// (`dir.remove(&entry.name, ..)`), never through `path`, which names
/// whatever is there by the time it is used. None: a provider in which no
/// name leads elsewhere; there the path is as good.
pub enum Visit<'a> {
    /// A folder, before its entries. Answer `Flow::Skip` to stay out.
    Enter { path: &'a Text, entry: &'a Entry, dir: Option<&'a dyn Dir> },
    /// Anything that is not entered: a file, a link, a special file.
    Item { path: &'a Text, entry: &'a Entry, dir: Option<&'a dyn Dir> },
    /// The same folder again, after its entries (delete it now).
    Leave { path: &'a Text, entry: &'a Entry, dir: Option<&'a dyn Dir> },
    /// A folder that could not be read; the walk goes on with the next.
    Failed { path: &'a Text, error: &'a Error },
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Flow {
    Continue,
    /// After `Enter`: do not go into this folder (no `Leave` follows).
    Skip,
    /// End the walk now; `walk` returns `Ok`.
    Stop,
}

/// What is known about a place inside an archive (`Provider::archive`).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ArchiveFacts {
    /// `zip`, `tar`, `tar.gz`, `tar.bz2`, `tar.xz`.
    pub format: &'static str,
    /// Below the place that was asked about: files (links and special
    /// entries count), folders, and the bytes the files have unpacked.
    pub files: u64,
    pub folders: u64,
    pub bytes: u64,
    /// The bytes they take in the archive (for a tar their share of the
    /// archive's length). Bytes that several of them share (hard links) are
    /// counted once here and every time in `bytes`. Never more than the
    /// archive's length.
    pub packed: u64,
    /// Members of the whole archive that are not shown and never unpacked,
    /// the first ones by name (as text, not as a path) with the reason as a
    /// code, and how many there are.
    pub left_out: Vec<(Text, &'static str)>,
    pub left_out_count: u64,
    /// Can members be added, replaced and removed? False for a file that is
    /// read-only, as far as that shows without opening it.
    pub changeable: bool,
}

/// How far `Batch::commit` is.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Step {
    /// This many bytes will be moved.
    Total(u64),
    /// This many were moved since the last step.
    Bytes(u64),
    /// The old file had the mark of the web and the new one cannot get it
    /// (`no-mark`). An error from the caller leaves the old file as it is.
    Unmarked(Error),
}

/// Changes to a place that is written anew as a whole: an archive. A job
/// opens the folders of the archive here, changes them like any folder, and
/// ends with one `commit`; until then the old archive is as it was, and
/// dropping the batch leaves nothing behind.
pub trait Batch: Send {
    /// The folder `path` as the changes have left it; None when the path is
    /// not in this place.
    fn open_dir(&self, path: &Text, ctl: &Control) -> Result<Option<Box<dyn Dir>>>;

    /// Was anything changed?
    fn changed(&self) -> bool;

    /// Is the entry `name` of `dir` the file the changes are written to for now,
    /// or the one that file will take the place of? A job must not take them for
    /// one of its sources: the first grows with every byte that is read of it.
    /// `id`: `Stat::dev` and `Stat::ino` of the entry, where they are known. The
    /// folder and the name count as well.
    fn is_output(&self, dir: &dyn Dir, name: &Text, id: Option<(u64, u64)>) -> bool;

    /// Finishes the new file and puts it in the place of the old one.
    /// `step` is called between two chunks; its error ends the commit and
    /// leaves the old one as it was.
    fn commit(self: Box<Self>, step: &mut dyn FnMut(Step) -> Result<()>) -> Result<()>;
}

/// Room on the volume a path is on.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Space {
    pub total: Option<u64>,
    /// What this user may still write.
    pub free: Option<u64>,
}

pub trait Provider: Send + Sync {
    /// The scheme this provider answers to (`Location::scheme`).
    fn scheme(&self) -> &str;

    fn caps(&self) -> Caps;

    /// What the place of `path` can do, when that is not the same everywhere
    /// in the scheme: two FTP servers differ.
    fn caps_at(&self, _path: &Text) -> Caps {
        self.caps()
    }

    /// The entries of the folder `path`, each handed to `sink` as it is
    /// known, without `.` and `..`, in the provider's own order. An error
    /// from `sink` ends the listing and is returned.
    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()>;

    /// `list` for a caller that must not be led out of the tree it walks:
    /// the last name of `path` is not followed. When it is a link (a
    /// symbolic link, a junction, any name that stands for another place)
    /// or no folder, the answer is `not-a-directory` and nothing is listed;
    /// what is listed are the entries of the folder that has the name. The
    /// default is `list`, which is right for a provider in which no name
    /// leads elsewhere.
    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list(path, ctl, sink)
    }

    /// The entry at `path`. `follow`: of what a link points to (the name
    /// stays the link's). The flags are those `list` gives.
    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry>;

    /// Opens a file for a job that reads it once, start to end.
    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>>;

    /// Opens a file for a viewer, which may keep the reader for hours and
    /// reads a block now and then: the reader must not hold the file in a
    /// way that stops others from replacing, renaming or deleting it.
    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_read(path, ctl)
    }

    // The calls that take the links a caller may be led away by (`away`,
    // `allow.rs`): what a listing and its rescans, the calls of `Engine` and
    // the jobs use. In a provider in which a name can lead to another
    // machine (the local one; `local.rs`, "Links") a link on the way, and at
    // the last name of a call that follows it, that leads away from this
    // machine and is not among them with the text it has now is the error
    // `network-link` with that link and its text, and nothing is asked of
    // the place it leads to. A link that stays on this machine is gone
    // through. The plain calls of such a provider are these with no link.
    // The defaults are the plain calls, which is right where no name leads
    // elsewhere.

    /// `list` for the engine's own listing (see above). The rows are never
    /// looked through by a pair: they are for the way to the folder.
    fn list_checked(&self, path: &Text, _away: &Allowed, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list(path, ctl, sink)
    }

    /// `stat` for `Engine::stat` (see above). The names before the last one
    /// count for both values of `follow`.
    fn stat_checked(&self, path: &Text, follow: bool, _away: &Allowed, ctl: &Control) -> Result<Entry> {
        self.stat(path, follow, ctl)
    }

    /// `open_view` for `Engine::reader` (see above). The reader keeps the
    /// rule for every block it reads.
    fn open_view_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_view(path, ctl)
    }

    /// `read_link` for `Engine::link_text` (see above): the text is read
    /// from the link itself, which is never followed.
    fn read_link_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Result<Text> {
        self.read_link(path, ctl)
    }

    /// `open_read` by the same rule.
    fn open_read_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_read(path, ctl)
    }

    /// `watch_time` for a listing that was opened with this `away` (see
    /// above): None where the folder is behind a link that is not passed.
    fn watch_time_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Option<i128> {
        self.watch_time(path, ctl)
    }

    fn open_write(&self, path: &Text, _options: &WriteOptions, _ctl: &Control) -> Result<Box<dyn Writer>> {
        Err(self.unsupported(path))
    }

    /// Makes one folder; its parent must be there.
    fn mkdir(&self, path: &Text, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(path))
    }

    /// `Dir::mkdir_private` of the path-based [`Dir`] of this provider: the
    /// folder `path` for its owner alone.
    fn mkdir_private(&self, path: &Text, ctl: &Control) -> Result<Option<Error>> {
        self.mkdir(path, ctl).map(|()| None)
    }

    /// `Dir::new_folder_mode` of the path-based [`Dir`] that is open at
    /// `path`.
    fn new_folder_mode(&self, _path: &Text) -> (Option<u32>, Option<Error>) {
        (None, None)
    }

    /// `Dir::untrusted` of the path-based [`Dir`] of this provider: is what
    /// it shows made by somebody else, on a machine that is not this one?
    fn untrusted(&self) -> bool {
        false
    }

    /// The first of `paths` that is no folder, or is a link, by its place in them:
    /// each is looked at now, and none is followed. Asked for the folders on the way
    /// to an entry that is about to go ([`Dir::check_place`]). Here one after the
    /// other; a server that can be asked for all of them at once is.
    fn no_folder(&self, paths: &[Text], ctl: &Control) -> Result<Option<usize>> {
        one_by_one(self, paths, ctl)
    }

    /// Does a listing of the folder `path` tell the time of an entry as exactly as a
    /// look at that entry does?
    fn lists_times(&self, _path: &Text) -> bool {
        true
    }

    /// Removes a file, a link (never what it points to) or a special file.
    fn remove(&self, path: &Text, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(path))
    }

    /// Removes an empty folder.
    fn rmdir(&self, path: &Text, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(path))
    }

    /// Renames inside this provider. Without `replace` an entry at `to`
    /// gives `exists`; across two volumes the answer is `cross-device`.
    fn rename(&self, from: &Text, _to: &Text, _replace: bool, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(from))
    }

    /// Makes the link `at`. `target` is, for a symbolic link, the text the
    /// link holds (it may be relative to the link's folder); for a hard link
    /// and a junction a path of this provider.
    fn link(&self, _kind: LinkKind, _target: &Text, at: &Text, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(at))
    }

    /// The text a symbolic link holds.
    fn read_link(&self, path: &Text, _ctl: &Control) -> Result<Text> {
        Err(self.unsupported(path))
    }

    /// Sets what `attrs` names. `follow`: on what a link points to.
    fn set_attrs(&self, path: &Text, _attrs: &Attrs, _follow: bool, _ctl: &Control) -> Result<()> {
        Err(self.unsupported(path))
    }

    /// Room on the volume `path` is on.
    fn space(&self, path: &Text, _ctl: &Control) -> Result<Space> {
        Err(self.unsupported(path))
    }

    /// The name of user `id` (or of group `id`), or None when it has none.
    /// May ask a directory service: only engine threads call it.
    fn owner_name(&self, _id: u32, _group: bool) -> Option<Text> {
        None
    }

    /// The people of the server `path` is on; None for a place whose owners
    /// are those of this machine, or have their names (`Stat::owner`).
    fn people(&self, _path: &Text) -> Option<Arc<People>> {
        None
    }

    /// The location text of the folder the entry `name` of `path` really is
    /// in, where that is not `path` (`Caps::ORIGIN`). Asks no file system.
    fn origin(&self, _path: &Text, _name: &Text) -> Option<Text> {
        None
    }

    /// `dir` plus the name of one of its entries.
    fn join(&self, dir: &Text, name: &Text) -> Text {
        let mut out = dir.clone();
        if !dir.as_bytes().ends_with(b"/") {
            out.push_str("/");
        }
        out.push(name);
        out
    }

    /// Opens the folder `path` as a [`Dir`], for a job that works inside it.
    /// `follow`: through a link at the last name (the folder a user named);
    /// without it a link there is `not-a-directory`. None: this provider
    /// has no such thing of its own, and `open_dir` (the function) makes
    /// one from paths, which is right where no name leads elsewhere.
    fn open_dir(&self, _path: &Text, _follow: bool, _ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        Ok(None)
    }

    /// `open_dir` through links, for a folder nobody may have named: the
    /// rule of the `_checked` calls above. What is opened is what was
    /// arrived at, not what has the name a moment later. The folder keeps
    /// `away` for its own calls that follow a name.
    fn open_dir_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        self.open_dir(path, true, ctl)
    }

    /// Everything below the folder `root`, depth first: `Enter` a folder,
    /// its entries, `Leave` it. `root` itself is not reported. Links are not
    /// entered unless `options.follow_links`. A folder that cannot be read
    /// is reported as `Failed` and the walk goes on. The default is built on
    /// `list` and keeps one folder's entries in memory at a time per level.
    ///
    /// Without `follow_links` every folder, `root` included, is read with
    /// `list_nofollow`: a folder that was listed as a folder and is a link
    /// by the time the walk gets to it (somebody swapped it) is reported as
    /// `Failed` with `not-a-directory`, and nothing behind the link is
    /// reported. A `root` that is a link ends the walk with that error.
    ///
    /// This default goes by paths (`walk_by_list`): right for a provider in
    /// which no name leads elsewhere. In one that has links, only the last
    /// name of each folder would be safe against a swap: when a folder
    /// further up is replaced by a link between two steps, the paths that
    /// follow lead into the link's target. Such a provider (the local one)
    /// walks with `walk_dirs` instead, which holds every entered folder
    /// open, goes down relative to it and hands the open folder to the
    /// visitor (`Visit`). The jobs of `ops.rs` do not use `walk` at all:
    /// they go from [`Dir`] to [`Dir`] themselves.
    fn walk(
        &self,
        root: &Text,
        options: &WalkOptions,
        ctl: &Control,
        visit: &mut dyn FnMut(Visit<'_>) -> Flow,
    ) -> Result<()> {
        walk_by_list(self, root, options, ctl, visit)
    }

    /// For a listing that watches its folder (`Caps::WATCH`): a time that
    /// moves when the folder's entries change.
    fn watch_time(&self, path: &Text, ctl: &Control) -> Option<i128> {
        self.stat(path, true, ctl).ok()?.stat?.mtime_ns
    }

    /// Starts changes to the place `path` is in, where a place is written
    /// anew as a whole (`Batch`). None: every call changes the place at
    /// once.
    fn batch(&self, _path: &Text, _ctl: &Control) -> Result<Option<Box<dyn Batch>>> {
        Ok(None)
    }

    /// `batch` by the rule of the `_checked` calls above.
    fn batch_checked(&self, path: &Text, _away: &Allowed, ctl: &Control) -> Result<Option<Box<dyn Batch>>> {
        self.batch(path, ctl)
    }

    /// The facts of the places `paths`, all in one archive, taken together;
    /// None for a provider that is no archive. `follow`: a link counts as
    /// the file or the folder it leads to in the archive, once for every
    /// path that leads there, which is what a copy that follows links
    /// writes. A link that leads nowhere counts nothing then.
    fn archive(&self, _paths: &[Text], _follow: bool, _ctl: &Control) -> Result<Option<ArchiveFacts>> {
        Ok(None)
    }

    /// `archive` by the rule of the `_checked` calls above.
    fn archive_checked(&self, paths: &[Text], follow: bool, _away: &Allowed, ctl: &Control) -> Result<Option<ArchiveFacts>> {
        self.archive(paths, follow, ctl)
    }

    /// The error of a call this provider does not have.
    fn unsupported(&self, path: &Text) -> Error {
        Error::new(Code::Unsupported).with_path(path).with_detail(self.scheme())
    }
}

/// `Provider::walk` for a provider in which no name leads elsewhere, on top
/// of `list`. By paths (see `Provider::walk`): where a name can be a link
/// it must not carry a delete or a write; use `walk_dirs` there.
pub fn walk_by_list<P: Provider + ?Sized>(
    provider: &P,
    root: &Text,
    options: &WalkOptions,
    ctl: &Control,
    visit: &mut dyn FnMut(Visit<'_>) -> Flow,
) -> Result<()> {
    struct Level {
        path: Text,
        /// The folder's own entry; None for the start.
        entry: Option<Entry>,
        todo: std::vec::IntoIter<Entry>,
    }
    let limit = options.max_depth.unwrap_or(MAX_WALK_DEPTH).min(MAX_WALK_DEPTH) as usize;
    let read = |path: &Text| -> Result<Vec<Entry>> {
        let mut found = Vec::new();
        let mut keep = |e: Entry| {
            ctl.check()?;
            found.push(e);
            Ok(())
        };
        if options.follow_links {
            provider.list(path, ctl, &mut keep)?;
        } else {
            // the listing above said "a folder, no link"; that was then
            provider.list_nofollow(path, ctl, &mut keep)?;
        }
        Ok(found)
    };
    let first = read(root)?;
    let mut stack = vec![Level { path: root.clone(), entry: None, todo: first.into_iter() }];
    while let Some(top) = stack.last_mut() {
        ctl.check()?;
        let Some(entry) = top.todo.next() else {
            if let Some(done) = stack.pop() {
                if let Some(entry) = &done.entry {
                    if visit(Visit::Leave { path: &done.path, entry, dir: None }) == Flow::Stop {
                        return Ok(());
                    }
                }
            }
            continue;
        };
        let path = provider.join(&top.path, &entry.name);
        let enter = entry.is_dir() && (options.follow_links || !entry.is_link()) && stack.len() <= limit;
        if !enter {
            if visit(Visit::Item { path: &path, entry: &entry, dir: None }) == Flow::Stop {
                return Ok(());
            }
            continue;
        }
        match visit(Visit::Enter { path: &path, entry: &entry, dir: None }) {
            Flow::Stop => return Ok(()),
            Flow::Skip => continue,
            Flow::Continue => {}
        }
        match read(&path) {
            Ok(found) => stack.push(Level { path, entry: Some(entry), todo: found.into_iter() }),
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(e) => {
                if visit(Visit::Failed { path: &path, error: &e }) == Flow::Stop {
                    return Ok(());
                }
                // the folder was entered: it is left too, so a delete tries it
                if visit(Visit::Leave { path: &path, entry: &entry, dir: None }) == Flow::Stop {
                    return Ok(());
                }
            }
        }
    }
    Ok(())
}

/// `Provider::walk` through open folders: `root` is the folder to walk,
/// open. Every folder that is entered is opened relative to the open folder
/// it is in (`Dir::open_dir`) and stays open while the walk is below it, so
/// no folder that is replaced by a link during the walk, the one about to
/// be entered or one further up, leads the walk elsewhere: a name that is a
/// link by the time it is opened is reported as `Failed` with
/// `not-a-directory` and nothing behind it is reported. The visitor gets
/// the open folder of each entry (`Visit`). One open folder per level.
pub fn walk_dirs(
    root: Box<dyn Dir>,
    options: &WalkOptions,
    ctl: &Control,
    visit: &mut dyn FnMut(Visit<'_>) -> Flow,
) -> Result<()> {
    struct Level {
        dir: Box<dyn Dir>,
        /// The folder's own entry; None for the start.
        entry: Option<Entry>,
        todo: std::vec::IntoIter<Entry>,
    }
    let limit = options.max_depth.unwrap_or(MAX_WALK_DEPTH).min(MAX_WALK_DEPTH) as usize;
    let follow = options.follow_links;
    let read = |dir: &dyn Dir| -> Result<Vec<Entry>> {
        let mut found = Vec::new();
        dir.list(ctl, &mut |e: Entry| {
            ctl.check()?;
            found.push(e);
            Ok(())
        })?;
        Ok(found)
    };
    let first = read(&*root)?;
    let mut stack = vec![Level { dir: root, entry: None, todo: first.into_iter() }];
    loop {
        ctl.check()?;
        let depth = stack.len();
        let Some(top) = stack.last_mut() else { return Ok(()) };
        let Some(mut entry) = top.todo.next() else {
            let done = stack.pop();
            if let (Some(Level { dir, entry: Some(entry), .. }), Some(parent)) = (done, stack.last()) {
                // closed before the visitor removes it
                drop(dir);
                let path = parent.dir.child_path(&entry.name);
                if visit(Visit::Leave { path: &path, entry: &entry, dir: Some(&*parent.dir) }) == Flow::Stop {
                    return Ok(());
                }
            }
            continue;
        };
        let path = top.dir.child_path(&entry.name);
        if follow && entry.is_link() {
            // a listing of an open folder says what the link itself is;
            // a walk that follows wants to know where it leads
            match top.dir.stat(&entry.name, true, ctl) {
                Ok(target) if target.is_dir() => entry.flags |= DIR,
                Ok(_) => entry.flags &= !DIR,
                Err(_) => entry.flags = (entry.flags & !DIR) | BROKEN,
            }
        }
        let enter = entry.is_dir() && (follow || !entry.is_link()) && depth <= limit;
        if !enter {
            if visit(Visit::Item { path: &path, entry: &entry, dir: Some(&*top.dir) }) == Flow::Stop {
                return Ok(());
            }
            continue;
        }
        match visit(Visit::Enter { path: &path, entry: &entry, dir: Some(&*top.dir) }) {
            Flow::Stop => return Ok(()),
            Flow::Skip => continue,
            Flow::Continue => {}
        }
        // the listing above said "a folder, no link"; that was then
        let opened = top.dir.open_dir(&entry.name, follow, ctl).and_then(|sub| read(&*sub).map(|found| (sub, found)));
        match opened {
            Ok((sub, found)) => stack.push(Level { dir: sub, entry: Some(entry), todo: found.into_iter() }),
            Err(e) if e.code == Code::Cancelled => return Err(e),
            Err(e) => {
                let Some(top) = stack.last() else { return Ok(()) };
                if visit(Visit::Failed { path: &path, error: &e }) == Flow::Stop {
                    return Ok(());
                }
                // the folder was entered: it is left too, so a delete tries it
                if visit(Visit::Leave { path: &path, entry: &entry, dir: Some(&*top.dir) }) == Flow::Stop {
                    return Ok(());
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// a folder that is open
// ---------------------------------------------------------------------------

/// A folder a job holds open and works inside. Every call names one entry
/// of the folder (`check_entry_name` is the least a name must pass) and is
/// answered by the folder that was opened, whatever its path names by now:
/// a job that goes down a tree from `Dir` to `Dir` cannot be led out of
/// the tree by a folder that somebody replaces with a link, neither at the
/// last name nor further up. The local provider keeps a handle of the
/// folder for this (`local.rs`, "Folders"); `PathDir` below does it with
/// paths for a provider in which no name leads elsewhere.
///
/// `path` and `child_path` are for messages and events only.
pub trait Dir: Send {
    /// The path the folder was opened by.
    fn path(&self) -> &Text;

    /// The path of the entry `name`, for a message.
    fn child_path(&self, name: &Text) -> Text;

    fn caps(&self) -> Caps;

    /// What this folder is, whatever it is called: two folders with the
    /// same pair are one. None when the provider cannot tell. The first is the
    /// number of the volume, also where the second one says nothing: `number_of`
    /// is for a caller that asks which folder it is.
    fn identity(&self) -> Option<(u64, u64)>;

    /// Does an entry of this folder have the same number (`Stat::ino`) after it
    /// got another name? Not on FAT and exFAT, where the number is the place of
    /// its row in the folder.
    fn keeps_numbers(&self) -> bool {
        true
    }

    /// Is there still a folder that is no link at each step of the way by which this
    /// one was opened? Asked right before something in it is taken away or replaced,
    /// where every call goes by the path (a server); `changed` when not. The way
    /// begins below the folder the job was given, which may be a link, as may what is
    /// above it; a folder that was come to through a link says nothing with its kind.
    /// `remove`, `rmdir`, `rename_to`, `set_attrs` and `set_own_attrs` of such a folder
    /// ask it themselves; whoever replaces a file with a writer asks before
    /// `Writer::commit`. A folder that is held open stays the one it is.
    fn check_place(&self, _ctl: &Control) -> Result<()> {
        Ok(())
    }

    /// [`Provider::lists_times`] for this folder.
    fn lists_times(&self) -> bool {
        true
    }

    /// Do the entries come from a place where anybody may have made them: a
    /// file (an archive), or another machine (a server)? A job then looks
    /// at the text of a link before it makes the link in a place that is
    /// trusted, takes fewer mode bits there, and counts the entries it
    /// comes to when it follows links (`ops.rs`, "Archives" and "Servers").
    fn untrusted(&self) -> bool {
        false
    }

    /// Is the folder in an archive? Then the numbers of an entry are new at
    /// every opening of the archive, nobody else changes it while a job
    /// writes it, and what is read counts as unpacked (`max_unpacked`).
    /// Every folder in an archive is `untrusted` too.
    fn in_archive(&self) -> bool {
        false
    }

    /// The facts of the folder that is open, whatever its name stands for
    /// by now. None when the provider cannot tell.
    fn own_stat(&self) -> Option<Stat> {
        None
    }

    /// What the folders above this one are (`identity` of each), as the
    /// system has them now, whatever path led here: through a link the
    /// folders above the link's target, not those above the link. Empty
    /// when the provider cannot tell.
    fn above(&self) -> Vec<(u64, u64)> {
        Vec::new()
    }

    /// Can `name` be the name of a new entry here? `invalid-name` when not.
    fn check_name(&self, name: &Text) -> Result<()>;

    /// The name an entry gets here that comes from a place where names are
    /// bytes, such as an archive. Windows keeps any 16-bit units as a name,
    /// but most programs cannot open one that is no text: there each byte
    /// that is no character (a lone surrogate) becomes U+FFFD. Two names
    /// may come out alike. Not for a name of this machine: that one is a
    /// name here as it is, also with half a character in it.
    fn fit_name(&self, name: Text) -> Text {
        name
    }

    /// Fails with `permission` when the file `name` is one the user may not
    /// write to, for a caller that is going to replace it as a change.
    fn may_write(&self, _name: &Text, _ctl: &Control) -> Result<()> {
        Ok(())
    }

    /// The path the system has for the folder that is open, in which no name
    /// is a link: to compare with a table of the system, never to open
    /// something by it. None when the system does not tell it.
    fn true_path(&self) -> Option<Text> {
        None
    }

    /// The number the system has for the mount this folder is in, or the
    /// entry `name` of it, which is not followed (`mounts.rs`). None when the
    /// provider or the system does not tell.
    fn mount_id(&self, _name: Option<&Text>) -> Option<u64> {
        None
    }

    /// The entries, as `Provider::list` gives them. `DIR` of a link says
    /// only what the link itself says; no link is followed to find out.
    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()>;

    /// The entry `name`; with `follow`, what a link points to.
    fn stat(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Entry>;

    /// Opens the folder `name`. Without `follow` a link at the name is
    /// `not-a-directory`.
    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>>;

    /// Opens the file `name` to read it once, start to end. Only a regular
    /// file (`unsupported` for a pipe or a device, `is-a-directory` for a
    /// folder); without `follow` a link at the name is refused too. Never
    /// waits for a pipe.
    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>>;

    /// `Provider::open_write` for the entry `name`.
    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>>;

    fn mkdir(&self, name: &Text, ctl: &Control) -> Result<()>;

    /// Makes the folder `name` for its owner alone (mode 0700 where there
    /// are modes): for a job that fills it and gives it its mode when the
    /// content is in (`set_own_attrs`, with `new_folder_mode` when no mode
    /// is to be kept). A job that is stopped leaves it private.
    ///
    /// An error in `Ok`: the folder is made, but it is open to more than its
    /// owner, and the error says why it could not be closed. The job goes
    /// on and says so (the note `attrs`).
    fn mkdir_private(&self, name: &Text, ctl: &Control) -> Result<Option<Error>> {
        self.mkdir(name, ctl).map(|()| None)
    }

    /// The permission bits a folder made with `mkdir` gets here; None
    /// where there are no modes, or it cannot be found out. An error beside
    /// it: the entry at its path was made to find it out and could not be
    /// removed again. The job goes on and says so.
    fn new_folder_mode(&self) -> (Option<u32>, Option<Error>) {
        (None, None)
    }

    /// The user and the group new entries belong to here, where the
    /// provider has owners: `(uid, gid)`.
    fn new_owner(&self) -> Option<(u32, u32)> {
        None
    }

    /// Removes a file, a link (never what it points to) or a special file;
    /// a folder is `is-a-directory`.
    fn remove(&self, name: &Text, ctl: &Control) -> Result<()>;

    /// `remove`, when the entry `name` is still what `was` says
    /// (`unchanged_by_facts`): for a caller that read an entry and takes it away
    /// afterwards, as a move does that had to copy. Another entry at the name, or
    /// the same one with another size or time, stays, and the error is `changed`.
    ///
    /// Here the look and the removal are two calls, and another program can
    /// put its entry there between them. A provider that can do both in one
    /// step does (`LocalDir` on Windows: one handle).
    fn remove_same(&self, name: &Text, was: &Stat, ctl: &Control) -> Result<()> {
        let now = self.stat(name, false, ctl)?;
        if !now.stat.as_ref().is_some_and(|now| unchanged_by_facts(was, now)) {
            return Err(Error::new(Code::Other(CHANGED)).with_path(&self.child_path(name)).with_detail("the entry is not what it was"));
        }
        self.remove(name, ctl)
    }

    /// `remove_same` for a caller that must not take away an entry nobody
    /// looked at, and that has the facts of the look (`was`). With `folder` the
    /// entry is an empty folder, and what it is counts alone: its times change
    /// with what is in it. One that is not empty is `not-empty` and stays.
    ///
    /// A provider in which other programs work makes the look and the removal
    /// one step, or as good as one (`LocalDir`). An entry without numbers is never
    /// taken away by this call: a caller that has more to hold it against does
    /// that itself (`ops/syncing.rs`, `take`).
    fn remove_seen(&self, name: &Text, was: &Stat, folder: bool, ctl: &Control) -> Result<()> {
        let id = |st: &Stat| st.dev.zip(st.ino);
        if !folder && id(was).is_some() {
            return self.remove_same(name, was, ctl);
        }
        let now = self.stat(name, false, ctl)?;
        if id(was).is_none() || now.stat.as_ref().and_then(id) != id(was) {
            return Err(Error::new(Code::Other(CHANGED)).with_path(&self.child_path(name)).with_detail("the entry is not what it was"));
        }
        self.rmdir(name, ctl)
    }

    /// Removes an empty folder; a link is `not-a-directory`.
    fn rmdir(&self, name: &Text, ctl: &Control) -> Result<()>;

    /// What the link `name` holds, and which kind it is (`Symbolic` or
    /// `Junction`).
    fn read_link(&self, name: &Text, ctl: &Control) -> Result<(Text, LinkKind)>;

    /// The entry `name`, which is a link, with what it holds and its kind, all
    /// three of one entry: for a caller that takes the link away afterwards
    /// because of its text. Where a place has two kinds of symbolic links the
    /// kind is one of those (`SymbolicFile`, `SymbolicFolder`). What the link
    /// leads to is not looked at. `changed` when the name is no link.
    fn link_itself(&self, name: &Text, ctl: &Control) -> Result<(Entry, Text, LinkKind)> {
        let other = |why: &str| Error::new(Code::Other(CHANGED)).with_path(&self.child_path(name)).with_detail(why);
        let facts = |e: &Entry| e.stat.as_ref().map(|s| (s.dev, s.ino, s.size, s.mtime_ns, s.change_ns));
        let before = self.stat(name, false, ctl)?;
        if !before.is_link() {
            return Err(other("it is no link"));
        }
        let (text, kind) = self.read_link(name, ctl)?;
        // (two calls by the name: the text is of the entry that had it before
        // and after)
        let entry = self.stat(name, false, ctl)?;
        if !entry.is_link() || facts(&entry) != facts(&before) {
            return Err(other("it changed while it was looked at"));
        }
        Ok((entry, text, kind))
    }

    /// Makes the link `name` (`Symbolic`: it holds `target`; `Junction`:
    /// to the folder `target`).
    fn link(&self, kind: LinkKind, target: &Text, name: &Text, ctl: &Control) -> Result<()>;

    /// Makes `name` in this folder another name of the file `from_name` of
    /// the open folder `from`; no path is looked up. A link there is not
    /// followed.
    fn hard_link(&self, from: &dyn Dir, from_name: &Text, name: &Text, ctl: &Control) -> Result<()> {
        let _ = (from, from_name, ctl);
        Err(Error::new(Code::Unsupported).with_path(&self.child_path(name)).with_detail("a hard link"))
    }

    /// Would a symbolic link in this folder that holds `target` lead to a
    /// folder? None: that place is not looked at (a server the user did not
    /// name, a device). `Some(false)` where the system makes no difference
    /// between a link to a file and one to a folder.
    fn link_leads_to_folder(&self, _target: &Text, _ctl: &Control) -> Option<bool> {
        Some(false)
    }

    /// Is the entry `name` a link that is passed only with its pair
    /// (`allow.rs`), whether this folder has the pair or not?
    fn leads_away(&self, _name: &Text) -> bool {
        false
    }

    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()>;

    /// The inode flags of the entry `name`. None: it has none, because of
    /// what it is or because of the place.
    fn inode_flags(&self, _name: &Text, _follow: bool, _ctl: &Control) -> Result<Option<crate::inode::Facts>> {
        Ok(None)
    }

    /// The security identifier of the owner of the entry `name` as a text
    /// (`S-1-5-32-544`), from the entry alone: no name is looked up. None
    /// where owners are numbers, or are not known.
    fn owner_sid(&self, _name: &Text, _follow: bool, _ctl: &Control) -> Result<Option<Text>> {
        Ok(None)
    }

    /// Sets what `attrs` names on this folder itself.
    fn set_own_attrs(&self, attrs: &Attrs, ctl: &Control) -> Result<()>;

    /// Gives the entry `name` the name `to_name` in the folder `to`: the
    /// entry itself, a link as a link. `cross-device` when the two folders
    /// are of different providers or volumes; without `replace`, `exists`
    /// when the new name is taken.
    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, ctl: &Control) -> Result<()>;

    fn as_any(&self) -> &dyn std::any::Any;
}

/// The least a name must be to name one entry of a folder under the rules
/// of `flavor`: not empty, not `.` or `..`, no NUL, no separator; under the
/// Windows rules also no colon (it would name a stream of a file), none of
/// the other characters Windows keeps for itself (`<`, `>`, `"`, `|`, `?`,
/// `*` and the characters 1 to 31: Microsoft Learn, "Naming Files, Paths,
/// and Namespaces", the list of reserved characters), none of the device
/// names every Win32 program reads as a device (`NUL`, `CON`, `PRN`, `AUX`,
/// `COM1`..`COM9`, `LPT1`..`LPT9`, with or without an extension: the same
/// page), and no dot or space at the end. This is the check for a name that
/// is about to be made; an entry that has such a name already (made by
/// another system) is still read, copied elsewhere, moved and deleted.
pub fn check_entry_name(name: &Text, flavor: crate::location::Flavor) -> Result<()> {
    use crate::location::Flavor;
    let bad = |why: &str| Err(Error::new(Code::InvalidName).with_path(name).with_detail(why));
    let p: Vec<u32> = name.chars().collect();
    if p.is_empty() || (p.len() <= 2 && p.iter().all(|&c| c == '.' as u32)) {
        return bad("not a name");
    }
    if p.contains(&0) {
        return bad("a NUL character");
    }
    if p.contains(&('/' as u32)) || (flavor == Flavor::Windows && p.contains(&('\\' as u32))) {
        return bad("a separator in a name");
    }
    if flavor == Flavor::Windows {
        if p.contains(&(':' as u32)) {
            return bad("a colon in a name");
        }
        if p.iter().any(|&c| c < 32 || "<>\"|?*".chars().any(|kept| kept as u32 == c)) {
            return bad("a character Windows does not take in a name");
        }
        // the part before the first dot, without the spaces at its end
        let stem: String = p
            .iter()
            .take_while(|&&c| c != '.' as u32)
            .filter_map(|&c| char::from_u32(c))
            .collect::<String>()
            .trim_end_matches(' ')
            .to_uppercase();
        let numbered = |s: &str| {
            let mut rest = s.chars();
            matches!(rest.next(), Some('1'..='9' | '\u{b9}' | '\u{b2}' | '\u{b3}')) && rest.next().is_none()
        };
        let device = matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$")
            || stem.strip_prefix("COM").is_some_and(numbered)
            || stem.strip_prefix("LPT").is_some_and(numbered);
        if device {
            return bad("the name of a device");
        }
        // Win32 drops the dots and spaces at the end of a name ("Do not end
        // a file or directory name with a space or a period", the same
        // page): an entry made with such a name through the `\\?\` form can
        // be opened and deleted by no ordinary Windows program
        if matches!(p.last(), Some(&c) if c == '.' as u32 || c == ' ' as u32) {
            return bad("a dot or a space at the end of a name");
        }
    }
    Ok(())
}

/// [`Provider::no_folder`] with one look after the other.
pub(crate) fn one_by_one<P: Provider + ?Sized>(provider: &P, paths: &[Text], ctl: &Control) -> Result<Option<usize>> {
    for (at, path) in paths.iter().enumerate() {
        match provider.stat(path, false, ctl) {
            Ok(entry) if entry.is_dir() && !entry.is_link() => {}
            Err(e) if e.code != Code::NotFound => return Err(e),
            _ => return Ok(Some(at)),
        }
    }
    Ok(None)
}

/// Opens the folder `path` of `provider` for a job (see [`Dir`]).
pub fn open_dir(provider: &Arc<dyn Provider>, path: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
    open_below(provider, path, follow, &[], ctl)
}

/// `open_dir` from the folder that `way` leads to (`PathDir::way`).
fn open_below(provider: &Arc<dyn Provider>, path: &Text, follow: bool, way: &[Text], ctl: &Control) -> Result<Box<dyn Dir>> {
    if let Some(dir) = provider.open_dir(path, follow, ctl)? {
        return Ok(dir);
    }
    let entry = provider.stat(path, follow, ctl)?;
    if !entry.is_dir() || (!follow && entry.is_link()) {
        return Err(Error::new(Code::NotADirectory).with_path(path));
    }
    let mut way = way.to_vec();
    if !follow && provider.untrusted() {
        way.push(path.clone());
    }
    Ok(Box::new(PathDir { provider: provider.clone(), path: path.clone(), follow, way }))
}

/// `open_dir` through links, by the rule of the `_checked` calls of
/// [`Provider`]: a link that leads away from this machine and is not in
/// `away` is `network-link`.
pub fn open_dir_checked(provider: &Arc<dyn Provider>, path: &Text, away: &Allowed, ctl: &Control) -> Result<Box<dyn Dir>> {
    if let Some(dir) = provider.open_dir_checked(path, away, ctl)? {
        return Ok(dir);
    }
    if !provider.stat_checked(path, true, away, ctl)?.is_dir() {
        return Err(Error::new(Code::NotADirectory).with_path(path));
    }
    Ok(Box::new(PathDir { provider: provider.clone(), path: path.clone(), follow: true, way: Vec::new() }))
}

/// A [`Dir`] made of a provider and a path: every call is the provider's
/// call with the joined path. For a provider in which no name leads
/// elsewhere on this machine (a temp panel; a server, where a link is
/// followed by the server, into what the server has); one that has links
/// of this machine gives its own `Dir` from `Provider::open_dir`.
pub struct PathDir {
    provider: Arc<dyn Provider>,
    path: Text,
    follow: bool,
    /// On a server, the paths of the folders from below the one the job was given
    /// down to this one, without those that were opened through links: each was a
    /// folder and no link when it was opened, and every call goes through them.
    way: Vec<Text>,
}

impl Dir for PathDir {
    fn path(&self) -> &Text {
        &self.path
    }

    fn child_path(&self, name: &Text) -> Text {
        self.provider.join(&self.path, name)
    }

    fn caps(&self) -> Caps {
        self.provider.caps_at(&self.path)
    }

    fn identity(&self) -> Option<(u64, u64)> {
        None
    }

    fn untrusted(&self) -> bool {
        self.provider.untrusted()
    }

    fn check_place(&self, ctl: &Control) -> Result<()> {
        if self.way.is_empty() {
            return Ok(());
        }
        match self.provider.no_folder(&self.way, ctl)?.and_then(|at| self.way.get(at)) {
            None => Ok(()),
            Some(path) => Err(Error::new(Code::Other(CHANGED)).with_path(path).with_detail(format!("{} is not the folder that was opened", path.to_string_lossy()))),
        }
    }

    fn lists_times(&self) -> bool {
        self.provider.lists_times(&self.path)
    }

    fn check_name(&self, name: &Text) -> Result<()> {
        check_entry_name(name, crate::location::Flavor::Unix)
    }

    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        if self.follow {
            self.provider.list(&self.path, ctl, sink)
        } else {
            self.provider.list_nofollow(&self.path, ctl, sink)
        }
    }

    fn stat(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        self.check_name(name)?;
        self.provider.stat(&self.child_path(name), follow, ctl)
    }

    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
        self.check_name(name)?;
        open_below(&self.provider, &self.child_path(name), follow, &self.way, ctl)
    }

    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.check_name(name)?;
        let path = self.child_path(name);
        if !follow && self.provider.stat(&path, false, ctl)?.is_link() {
            return Err(Error::new(Code::Unsupported).with_path(&path).with_detail("a link"));
        }
        self.provider.open_read(&path, ctl)
    }

    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        self.check_name(name)?;
        self.provider.open_write(&self.child_path(name), options, ctl)
    }

    fn mkdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        self.provider.mkdir(&self.child_path(name), ctl)
    }

    fn mkdir_private(&self, name: &Text, ctl: &Control) -> Result<Option<Error>> {
        self.check_name(name)?;
        self.provider.mkdir_private(&self.child_path(name), ctl)
    }

    fn new_folder_mode(&self) -> (Option<u32>, Option<Error>) {
        self.provider.new_folder_mode(&self.path)
    }

    fn remove(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        self.check_place(ctl)?;
        self.provider.remove(&self.child_path(name), ctl)
    }

    fn rmdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        self.check_place(ctl)?;
        self.provider.rmdir(&self.child_path(name), ctl)
    }

    fn read_link(&self, name: &Text, ctl: &Control) -> Result<(Text, LinkKind)> {
        self.check_name(name)?;
        Ok((self.provider.read_link(&self.child_path(name), ctl)?, LinkKind::Symbolic))
    }

    fn link(&self, kind: LinkKind, target: &Text, name: &Text, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        self.provider.link(kind, target, &self.child_path(name), ctl)
    }

    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        self.check_place(ctl)?;
        self.provider.set_attrs(&self.child_path(name), attrs, follow, ctl)
    }

    fn set_own_attrs(&self, attrs: &Attrs, ctl: &Control) -> Result<()> {
        self.check_place(ctl)?;
        self.provider.set_attrs(&self.path, attrs, self.follow, ctl)
    }

    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, ctl: &Control) -> Result<()> {
        self.check_name(name)?;
        let from = self.child_path(name);
        let Some(to) = to.as_any().downcast_ref::<PathDir>() else {
            return Err(Error::new(Code::CrossDevice).with_path(&from));
        };
        if !Arc::ptr_eq(&self.provider, &to.provider) {
            return Err(Error::new(Code::CrossDevice).with_path(&from));
        }
        to.check_name(to_name)?;
        self.check_place(ctl)?;
        if to.way != self.way {
            to.check_place(ctl)?;
        }
        self.provider.rename(&from, &to.child_path(to_name), replace, ctl)
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `unchanged`: every fact counts by itself.
    #[test]
    fn what_makes_an_entry_the_one_that_was_read() {
        let was = Stat { dev: Some(1), ino: Some(2), size: Some(3), mtime_ns: Some(4), change_ns: Some(5), ..Stat::default() };
        assert!(unchanged(&was, &was.clone()));
        assert!(!unchanged(&was, &Stat { dev: Some(9), ..was.clone() }), "another volume");
        assert!(!unchanged(&was, &Stat { ino: Some(9), ..was.clone() }), "another file");
        assert!(!unchanged(&was, &Stat { size: Some(9), ..was.clone() }), "another length");
        assert!(!unchanged(&was, &Stat { mtime_ns: Some(9), ..was.clone() }), "written since");
        assert!(!unchanged(&was, &Stat { change_ns: Some(9), ..was.clone() }), "changed since");
        // what cannot say what it is, is never the same
        for blind in [Stat { dev: None, ..was.clone() }, Stat { ino: None, ..was.clone() }] {
            assert!(!unchanged(&blind, &blind.clone()));
            assert!(!unchanged(&blind, &was));
        }
        // a file system that keeps no time of the last change: the four
        // other facts
        let plain = Stat { change_ns: None, ..was.clone() };
        assert!(unchanged(&plain, &plain.clone()) && unchanged(&was, &plain) && unchanged(&plain, &was));
        assert!(!unchanged(&plain, &Stat { size: Some(9), ..plain.clone() }));
        // and nothing else counts
        assert!(unchanged(&was, &Stat { atime_ns: Some(7), nlink: Some(7), attrs: 7, ..was.clone() }));
        // a place without numbers: by the other facts, when there are some; a
        // number that only one of the looks has is another entry
        let bare = Stat { dev: None, ino: None, ..was.clone() };
        assert!(unchanged_by_facts(&was, &was) && unchanged_by_facts(&bare, &bare));
        for other in [Stat { size: Some(9), ..bare.clone() }, Stat { mtime_ns: Some(9), ..bare.clone() }, Stat { change_ns: Some(9), ..bare.clone() }, was.clone()] {
            assert!(!unchanged_by_facts(&bare, &other) && !unchanged_by_facts(&other, &bare), "{other:?}");
        }
        assert!(!unchanged_by_facts(&Stat::default(), &Stat::default()));
        // (a volume that has no number for the entry: not each look names it)
        let on = |dev: u64| Stat { dev: Some(dev), ..bare.clone() };
        assert!(unchanged_by_facts(&on(1), &on(1)) && unchanged_by_facts(&on(1), &bare) && unchanged_by_facts(&bare, &on(1)));
        assert!(!unchanged_by_facts(&on(1), &on(2)) && !unchanged_by_facts(&on(1), &was));
        assert!(!unchanged_by_facts(&Stat { dev: Some(1), ..Stat::default() }, &Stat { dev: Some(1), ..Stat::default() }));
    }

    /// The guard against a thing with itself: only two numbers, or two volumes,
    /// say that there are two.
    #[test]
    fn what_may_be_one_entry() {
        let (none, some) = ((None, None), |dev: u64, ino: u64| (Some(dev), Some(ino)));
        assert!(may_be_one(some(1, 2), some(1, 2)) && !may_be_one(some(1, 2), some(1, 3)) && !may_be_one(some(1, 2), some(2, 2)));
        let bare = (Some(1), None);
        assert!(may_be_one(bare, bare) && may_be_one(bare, some(1, 2)) && may_be_one(some(1, 2), bare));
        assert!(!may_be_one(bare, some(2, 2)) && !may_be_one(bare, (Some(2), None)));
        // (a place that tells no volume: the caller has the paths)
        assert!(!may_be_one(none, none) && !may_be_one(none, bare) && !may_be_one(some(1, 2), none));
        // what a listing leaves out is not another entry for `replaces`
        let target = |dev, ino| Target { dev, ino, size: Some(3), ..Target::default() };
        assert!(target(None, None).is_still(&target(Some(1), None)) && target(Some(1), None).is_still(&target(None, None)));
        assert!(!target(Some(1), None).is_still(&target(Some(1), Some(2))) && !target(Some(1), Some(2)).is_still(&target(Some(1), Some(3))));
    }

    /// The folder a server call goes by the path to: a link that takes its place is
    /// noticed, and so is a folder that is gone.
    #[test]
    fn a_folder_that_is_gone_or_a_link_is_not_the_one_that_was_opened() {
        let t = crate::testutil::TempTree::new("provider-place");
        let local = crate::local::LocalProvider::new();
        let ctl = Control::new();
        t.dir("d/in");
        t.dir("e/in");
        let kind = if cfg!(windows) { LinkKind::Junction } else { LinkKind::Symbolic };
        let way = |follow: bool| if follow { Vec::new() } else { vec![t.path("d")] };
        let dir = |follow: bool| PathDir { provider: Arc::new(crate::local::LocalProvider::new()), path: t.path("d"), follow, way: way(follow) };
        let code = |follow: bool| dir(follow).check_place(&ctl).map_err(|e| e.code);
        assert_eq!([code(false), code(true)], [Ok(()), Ok(())]);
        std::fs::rename(t.native("d"), t.native("aside")).unwrap();
        assert_eq!(code(false), Err(Code::Other(CHANGED)));
        local.link(kind, &t.path("e"), &t.path("d"), &ctl).unwrap();
        // (one that was come to through a link has nothing to hold it against)
        assert_eq!([code(false), code(true)], [Err(Code::Other(CHANGED)), Ok(())]);
        // further up: the last part of the path is a real folder all the same
        let below = |way: &[&str]| PathDir { provider: Arc::new(crate::local::LocalProvider::new()), path: t.path("d/in"), follow: false, way: way.iter().map(|rel| t.path(rel)).collect() };
        assert_eq!(below(&["d/in"]).check_place(&ctl), Ok(()));
        t.file("e/in/f", b"another");
        let below = below(&["d", "d/in"]);
        let e = below.check_place(&ctl).unwrap_err();
        assert_eq!((e.code, e.path), (Code::Other(CHANGED), Some(t.path("d"))));
        let name = Text::from("f");
        let gone = [below.remove(&name, &ctl), below.rmdir(&name, &ctl), below.rename_to(&name, &below, &Text::from("g"), true, &ctl)];
        assert!(gone.iter().all(|gone| gone.as_ref().is_err_and(|e| e.code == Code::Other(CHANGED))), "{gone:?}");
        assert_eq!(t.read("e/in/f"), b"another");
        // `one_folder`: a path of its own says nothing where there are no numbers
        let other = PathDir { provider: Arc::new(crate::local::LocalProvider::new()), path: t.path("e"), follow: true, way: Vec::new() };
        assert_eq!([one_folder(&dir(true), &other), one_folder(&other, &other)], [None, Some(true)]);
        let open = |rel: &str| open_dir(&(Arc::new(crate::local::LocalProvider::new()) as Arc<dyn Provider>), &t.path(rel), true, &ctl).unwrap();
        assert_eq!([one_folder(&*open("d"), &*open("e")), one_folder(&*open("d"), &*open("aside"))], [Some(true), Some(false)]);
    }

    /// The numbers that say nothing, and the ones next to them.
    #[test]
    fn a_number_that_stands_for_none() {
        assert_eq!([0, 1, u64::MAX - 1, u64::MAX].map(is_number), [false, true, true, false]);
        // (a number of ReFS that fits: the upper half is that of the folder)
        assert!(is_number(0x4000_0000_0000_0001));
    }

    #[test]
    fn names_that_cannot_be_an_entry() {
        use crate::location::Flavor::{Unix, Windows};
        let t = |s: &str| Text::from(s);
        for ok in ["a", "a b.txt", ".x", "x.y.z", " a", "nul0", "com", "com10", "console", "a.nul", "\u{e4}"] {
            assert!(check_entry_name(&t(ok), Windows).is_ok(), "{ok}");
            assert!(check_entry_name(&t(ok), Unix).is_ok(), "{ok}");
        }
        for bad in ["", ".", "..", "a/b", "a\0b"] {
            assert_eq!(check_entry_name(&t(bad), Unix).unwrap_err().code, Code::InvalidName, "{bad:?}");
            assert_eq!(check_entry_name(&t(bad), Windows).unwrap_err().code, Code::InvalidName, "{bad:?}");
        }
        for win in ["a?b", "s*r", "q\"t", "l<t", "g>t", "p|e", "c\u{1}l", "tab\tbed", "a\\b", "a:b", "x:", "NUL", "nul", "Nul.txt", "con", "PRN.tar.gz", "aux ", "COM1", "lpt9.x", "COM\u{b9}", "conin$", "a.", "b ", "c..", "...", "d. .", "e.txt "] {
            assert_eq!(check_entry_name(&t(win), Windows).unwrap_err().code, Code::InvalidName, "{win:?}");
            assert!(check_entry_name(&t(win), Unix).is_ok(), "{win:?}");
        }
    }

    /// `Dir::remove_same` as every provider has it that brings none of its
    /// own: the entry goes only when it is what it was.
    #[test]
    fn remove_same_keeps_an_entry_that_is_not_what_it_was() {
        let t = crate::testutil::TempTree::new("provider-remove-same");
        let provider: Arc<dyn Provider> = Arc::new(crate::local::LocalProvider::new());
        let ctl = Control::new();
        let dir = PathDir { provider, path: t.root.clone(), follow: false, way: Vec::new() };
        let name = Text::from("f");
        let stat = || dir.stat(&name, false, &ctl).unwrap().stat.unwrap();
        t.file("f", b"first");
        let was = stat();
        // another file takes the name
        t.file("new", b"second");
        std::fs::rename(t.native("new"), t.native("f")).unwrap();
        assert_eq!(dir.remove_same(&name, &was, &ctl).unwrap_err().code, Code::Other(CHANGED));
        assert_eq!(t.read("f"), b"second");
        // the same file, written to since
        let was = stat();
        t.file("f", b"second, and more");
        assert_eq!(dir.remove_same(&name, &was, &ctl).unwrap_err().code, Code::Other(CHANGED));
        // facts without an identity say nothing
        let blind = Stat { dev: None, ino: None, ..stat() };
        assert_eq!(dir.remove_same(&name, &blind, &ctl).unwrap_err().code, Code::Other(CHANGED));
        assert_eq!(t.read("f"), b"second, and more");
        // what it was: it goes
        dir.remove_same(&name, &stat(), &ctl).unwrap();
        assert!(!t.native("f").exists());
        assert_eq!(dir.remove_same(&name, &was, &ctl).unwrap_err().code, Code::NotFound);
    }

    #[test]
    fn caps_are_bits() {
        let c = Caps(Caps::READ | Caps::WRITE);
        assert!(c.has(Caps::READ) && c.has(Caps::WRITE) && !c.has(Caps::RENAME));
        assert!(c.has(Caps::READ | Caps::WRITE) && !c.has(Caps::READ | Caps::RENAME));
    }

    #[test]
    fn control_cancels_its_clones() {
        let a = Control::new();
        let b = a.clone();
        assert!(b.check().is_ok());
        a.cancel();
        assert_eq!(b.check().unwrap_err().code, Code::Cancelled);
    }

    #[test]
    fn flags_are_the_row_flags() {
        // console_ui/widgets_files.py: DIR .. PARENT = (1 << k for k in range(8))
        assert_eq!([DIR, LINK, HIDDEN, EXEC, ARCHIVE, BROKEN, SPECIAL, PARENT], [1, 2, 4, 8, 16, 32, 64, 128]);
    }
}

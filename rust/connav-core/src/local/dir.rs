//! `LocalDir`: a folder of this machine that is held open (see "Folders" in
//! the text of `local.rs`, and `provider::Dir`).
//!
//! Every call names one entry of the folder and is answered by the folder
//! that is open: on Unix through the descriptor (`sys::unix::DirFd`,
//! `openat` and its family), on Windows through the handle
//! (`NtCreateFile` with a root handle, in `sys::windows`). No path is put
//! together from names and looked up again, so a folder that is replaced by
//! a link while a job works below it, at any level, leads the job nowhere:
//! the job stays in the folders it has open.
//!
//! A call that follows a name never lets the system do it where a link can
//! lead away: it asks the `follow` file where the link leads, with the links
//! the caller passed when it opened the folder (`allow.rs`), and works through
//! the handle of what was arrived at. A name that was no link at that look is
//! opened as itself: a link that takes it a moment later is an error.
//!
//! A name is checked before it is used: empty, `.`, `..`, a separator and a
//! NUL are refused by the platform functions themselves, on Windows a colon
//! too (it would name a stream).

use std::fs::File;
use std::io;

use super::{entries, fail, not_a_file, real_len, write_in, HeldReader, LocalProvider};
use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::location::Flavor;
use crate::provider::{
    check_entry_name, Attrs, Caps, Control, Dir, Entry, LinkKind, Provider, Reader, Target, WriteOptions, Writer,
};
use crate::sys::rights::FileRights;
use crate::text::Text;

#[cfg(unix)]
use crate::sys::unix::DirFd;
use super::follow::{self, Leads};
#[cfg(windows)]
use crate::sys::windows as win;

/// The folders of tests that stand in for a place this machine does not have,
/// with what is in them: `no-numbers` (a listing tells no numbers, as on FAT),
/// `no-privilege` (Windows lets nobody make a symbolic link), `no-rename` (the
/// system refuses to rename an entry of it), `apart` (it says that every other
/// folder is on another volume). By folder, since tests run beside each other.
/// `sys::windows::MUTE` is for the numbers of what is open.
#[cfg(test)]
pub(crate) static STAND_INS: std::sync::Mutex<Vec<(&'static str, Text)>> = std::sync::Mutex::new(Vec::new());

#[cfg(test)]
fn stands_in(what: &str, folder: &Text) -> bool {
    crate::events::lock(&STAND_INS).iter().any(|(of, root)| *of == what && folder.as_bytes().starts_with(root.as_bytes()))
}

/// What an entry is, as far as the writer needs to know.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Kind {
    /// A regular file.
    File,
    Folder,
    /// A link (only when the name itself was asked about).
    Link,
    /// A pipe, a socket, a device.
    #[cfg_attr(windows, allow(dead_code))]
    Other,
}

/// Takes the open file for one writer (`sys`: `flock`, `LockFileEx`);
/// false when another writer has it.
pub(super) fn lock_exclusive(file: &File) -> io::Result<bool> {
    #[cfg(unix)]
    {
        crate::sys::unix::lock_exclusive(file)
    }
    #[cfg(windows)]
    {
        win::lock_exclusive(file)
    }
}

/// What the open file is: the pair `Stat::dev` and `Stat::ino` hold.
pub(super) fn identity_of_file(file: &File) -> Option<(u64, u64)> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        file.metadata().ok().map(|m| (m.dev(), m.ino()))
    }
    #[cfg(windows)]
    {
        win::file_info(file).ok().map(|i| (u64::from(i.volume), i.index)).filter(|(_, index)| crate::provider::is_number(*index))
    }
}

/// Is this what an open that does not follow says to a link at the name?
pub(super) fn is_link_error(e: &io::Error) -> bool {
    #[cfg(unix)]
    {
        e.raw_os_error() == Some(libc::ELOOP)
    }
    #[cfg(windows)]
    {
        e.raw_os_error() == Some(1920)
    }
}

/// Is the open handle a file on a disk? (On Unix the file's metadata says
/// it all; on Windows a handle can also be a pipe or a console.)
pub(super) fn is_disk_file(file: &File) -> bool {
    #[cfg(windows)]
    {
        win::is_disk_file(file)
    }
    #[cfg(unix)]
    {
        let _ = file;
        true
    }
}

pub struct LocalDir {
    #[cfg(unix)]
    fd: DirFd,
    #[cfg(windows)]
    handle: File,
    path: Text,
    /// The links that a call which follows a name may be led away by.
    away: Allowed,
    /// The last link that was passed on the way to the folder
    /// (`follow::End::behind`).
    #[cfg(unix)]
    behind: Option<follow::Passed>,
    /// The table of mounts, for this folder and those that are opened from it.
    #[cfg(unix)]
    table: crate::mounts::Table,
    /// Where the walk came to the folder: its links are judged and named
    /// from there (`follow::Stand`).
    #[cfg(windows)]
    stand: follow::Stand,
}

/// Where a name leads that a call follows.
enum End {
    /// It is no link: the entry itself.
    Itself,
    /// No mount exists here that a link must not lead into: the kernel
    /// follows.
    #[cfg(unix)]
    Kernel,
    #[cfg(unix)]
    At(follow::End),
    #[cfg(windows)]
    At(follow::Arrived),
}

/// The error for a name that is a link or no folder.
pub(super) fn not_a_folder(e: io::Error, path: &Text) -> Error {
    #[cfg(unix)]
    let not_one = matches!(e.raw_os_error(), Some(libc::ELOOP | libc::ENOTDIR));
    #[cfg(windows)]
    let not_one = e.raw_os_error() == Some(267);
    if not_one {
        Error::new(Code::NotADirectory)
            .with_path(path)
            .with_errno(e.raw_os_error().unwrap_or(0))
            .with_detail("a link, or no folder")
    } else {
        fail(e, path)
    }
}

/// See `Dir::link_leads_to_folder`. A target that is not there is no folder.
#[cfg(windows)]
pub(super) fn leads_to_folder(dir: &File, target: &Text) -> Option<bool> {
    match follow::from_text(dir, target, follow::Said::Own) {
        Ok(Leads::To(end)) => Some(end.info.attrs & win::ATTR_DIRECTORY != 0),
        Ok(Leads::Elsewhere(_) | Leads::Unlooked) => None,
        Err(_) => Some(false),
    }
}

#[cfg(unix)]
fn os(name: &Text) -> io::Result<std::ffi::OsString> {
    name.to_os().map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))
}

#[cfg(unix)]
const S_IFMT: u32 = 0o170000;
#[cfg(unix)]
const S_IFDIR: u32 = 0o040000;
#[cfg(unix)]
const S_IFREG: u32 = 0o100000;
#[cfg(unix)]
const S_IFLNK: u32 = 0o120000;

impl LocalDir {
    /// Opens the folder `path` (normalised). `follow`: through a link at
    /// the last name; without it a link there is `not-a-directory`. No link
    /// that leads away is passed.
    pub fn open(path: &Text, follow: bool) -> Result<LocalDir> {
        LocalDir::arrive(path, follow, &Allowed::none())
    }

    /// `open` with the links that may lead away (`local.rs`, "Links"), on
    /// the way to the folder and for its own calls that follow a name.
    pub fn arrive(path: &Text, follow: bool, away: &Allowed) -> Result<LocalDir> {
        #[cfg(unix)]
        {
            let table = crate::mounts::Table::default();
            let end = super::arrive(path, follow, &mut follow::Way::by(away, &table))?;
            if !end.is_dir() {
                return Err(not_a_folder(io::Error::from_raw_os_error(libc::ENOTDIR), path));
            }
            let fd = end.open_dir().map_err(|e| not_a_folder(e, path))?;
            Ok(LocalDir { fd, path: path.clone(), away: away.clone(), behind: end.behind, table })
        }
        #[cfg(windows)]
        {
            let end = super::arrive(path, win::Want::Names, follow, &mut follow::Way::with(away))?;
            if end.info.attrs & win::ATTR_DIRECTORY == 0 || win::is_name_surrogate(end.info.attrs, end.info.reparse_tag) {
                return Err(not_a_folder(io::Error::from_raw_os_error(267), path)); // ERROR_DIRECTORY
            }
            let stand = end.stand();
            Ok(LocalDir { handle: end.file, path: path.clone(), away: away.clone(), stand })
        }
    }

    /// The path of the entry `name`, for a message.
    pub(super) fn child_text(&self, name: &Text) -> Text {
        LocalProvider.join(&self.path, name)
    }

    // ---- what the writer needs: plain calls, no error text ------------------

    /// Is there an entry `name` (the name itself: a link counts)?
    pub(super) fn exists(&self, name: &Text) -> bool {
        #[cfg(unix)]
        {
            os(name).and_then(|n| self.fd.stat(&n, false)).is_ok()
        }
        #[cfg(windows)]
        {
            win::stat_at(&self.handle, name, false).is_ok()
        }
    }

    /// What the entry `name` is; with `follow`, what it leads to through a
    /// link. None when nothing can be said (no entry, a link to nothing).
    /// The error is a link that leads away.
    pub(super) fn kind_of(&self, name: &Text, follow: bool) -> Result<Option<Kind>> {
        #[cfg(unix)]
        {
            let st = match self.end_of(name, follow) {
                Err(e) if e.leads_away() => return Err(e),
                Err(_) => return Ok(None),
                Ok(End::At(end)) => Ok(end.st),
                Ok(end) => os(name).and_then(|n| self.fd.stat(&n, matches!(end, End::Kernel))),
            };
            let Ok(st) = st else { return Ok(None) };
            Ok(Some(match st.mode & S_IFMT {
                S_IFREG => Kind::File,
                S_IFDIR => Kind::Folder,
                S_IFLNK => Kind::Link,
                _ => Kind::Other,
            }))
        }
        #[cfg(windows)]
        {
            let info = match self.end_of(name, follow, win::Want::Facts) {
                Err(e) if e.leads_away() => return Err(e),
                Err(_) => return Ok(None),
                Ok(End::At(end)) => Ok(end.info),
                Ok(End::Itself) => win::stat_at(&self.handle, name, false),
            };
            let Ok(info) = info else { return Ok(None) };
            Ok(Some(if win::is_name_surrogate(info.attrs, info.reparse_tag) {
                Kind::Link
            } else if info.attrs & win::ATTR_DIRECTORY != 0 {
                Kind::Folder
            } else {
                Kind::File
            }))
        }
    }

    /// What the entry `name` itself is now (`WriteOptions::replaces`).
    pub(super) fn target(&self, name: &Text) -> io::Result<Target> {
        #[cfg(unix)]
        {
            let entry = self.entry_of(name)?;
            let link = if entry.is_link() { Some(Text::from_os(&self.fd.read_link(&os(name)?)?)) } else { None };
            Ok(Target::of(&entry.stat.unwrap_or_default(), link))
        }
        #[cfg(windows)]
        {
            LocalDir::target_of(&win::stat_at(&self.handle, name, false)?, || win::read_link_at(&self.handle, name))
        }
    }

    #[cfg(windows)]
    fn target_of(info: &win::HandleInfo, link: impl FnOnce() -> io::Result<win::LinkText>) -> io::Result<Target> {
        let entry = entries::from_info(Text::new(), info.clone());
        let link = if entry.is_link() { Some(link()?.text) } else { None };
        Ok(Target::of(&entry.stat.unwrap_or_default(), link))
    }

    /// The entry `name`, held so that nobody changes it (`hold_at`), and what
    /// it is.
    #[cfg(windows)]
    pub(super) fn hold(&self, name: &Text, rights: bool) -> io::Result<(File, Target)> {
        let held = win::hold_at(&self.handle, name, rights)?;
        let target = LocalDir::target_of(&win::file_info(&held)?, || win::read_link_handle(&held))?;
        Ok((held, target))
    }

    /// The rights of the entry `name` itself.
    pub(super) fn rights(&self, name: &Text) -> io::Result<FileRights> {
        #[cfg(unix)]
        let held = self.fd.hold(&os(name)?)?;
        #[cfg(windows)]
        let held = win::open_owner_at(&self.handle, name)?;
        FileRights::of(&held)
    }

    /// See `DirFd::exchange`.
    #[cfg(unix)]
    pub(super) fn exchange(&self, a: &Text, b: &Text) -> io::Result<()> {
        self.fd.exchange(&os(a)?, &os(b)?)
    }

    /// Creates the file `name`, private and new (see `create_private_at` of
    /// `sys::windows` and `DirFd::create_private`). `alone` is for Windows: on
    /// Unix it is for its owner alone always.
    pub(super) fn create_private(&self, name: &Text, alone: bool) -> io::Result<File> {
        #[cfg(unix)]
        {
            let _ = alone;
            self.fd.create_private(&os(name)?)
        }
        #[cfg(windows)]
        {
            win::create_private_at(&self.handle, name, alone)
        }
    }

    /// Creates the file `name` with the mode a new file gets, and only
    /// creates it; a link at the name is not followed.
    pub(super) fn create_new(&self, name: &Text, unix_mode: u32) -> io::Result<File> {
        #[cfg(unix)]
        {
            self.fd.open_file(&os(name)?, libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW, unix_mode)
        }
        #[cfg(windows)]
        {
            let _ = unix_mode;
            win::create_private_at(&self.handle, name, false)
        }
    }

    /// Opens what the name `name` stands for to write into it: with
    /// `follow` through a link too, without it a link is an error
    /// (`is_link_error`). Never waits: a pipe without a reader is an error
    /// at once, and a terminal does not become this process's own. The
    /// outer error is a link that leads away.
    pub(super) fn open_to_append(&self, name: &Text, follow: bool) -> Result<io::Result<File>> {
        #[cfg(unix)]
        {
            let flags = libc::O_WRONLY | libc::O_NONBLOCK | libc::O_NOCTTY;
            Ok(match self.end_of(name, follow) {
                Err(e) if e.leads_away() => return Err(e),
                // (the open says what is wrong)
                Ok(End::Kernel) | Err(_) => os(name).and_then(|n| self.fd.open_file(&n, flags | if follow { 0 } else { libc::O_NOFOLLOW }, 0)),
                Ok(End::Itself) => self.open_existing_for_write(name),
                Ok(End::At(end)) => end.open_file(flags),
            })
        }
        #[cfg(windows)]
        {
            Ok(match self.end_of(name, follow, win::Want::Write) {
                Err(e) if e.leads_away() => return Err(e),
                Err(e) if e.errno != 0 => Err(io::Error::from_raw_os_error(e.errno)),
                Err(e) => return Err(e),
                Ok(End::Itself) => win::open_write_at(&self.handle, name),
                Ok(End::At(end)) => Ok(end.file),
            })
        }
    }

    /// Opens the entry `name` itself to write into it; a link is an error.
    #[cfg(unix)]
    fn open_existing_for_write(&self, name: &Text) -> io::Result<File> {
        self.fd.open_file(&os(name)?, libc::O_WRONLY | libc::O_NONBLOCK | libc::O_NOCTTY | libc::O_NOFOLLOW, 0)
    }

    /// The descriptor of the open folder.
    #[cfg(unix)]
    pub(crate) fn fd(&self) -> &DirFd {
        &self.fd
    }

    /// The handle of the open folder.
    #[cfg(windows)]
    pub(crate) fn handle(&self) -> &File {
        &self.handle
    }

    /// Removes the entry `name`: a file, or a link itself.
    pub(super) fn unlink(&self, name: &Text) -> io::Result<()> {
        #[cfg(unix)]
        {
            self.fd.unlink(&os(name)?, false)
        }
        #[cfg(windows)]
        {
            win::remove_at(&self.handle, name, false)
        }
    }

    /// Device and inode of the entry `name` itself.
    #[cfg(unix)]
    pub(super) fn identity_of(&self, name: &Text) -> Option<(u64, u64)> {
        let st = self.fd.stat(&os(name).ok()?, false).ok()?;
        Some((st.dev, st.ino))
    }

    /// Renames the entry `from` to `to`, both names in this folder.
    #[cfg(unix)]
    pub(super) fn rename_within(&self, from: &Text, to: &Text, replace: bool) -> io::Result<()> {
        self.fd.rename(&os(from)?, &self.fd, &os(to)?, replace)
    }

    /// Has the system write this folder's entries to the medium.
    #[cfg(unix)]
    pub(super) fn sync_folder(&self) -> io::Result<()> {
        self.fd.sync()
    }

    /// The attribute bits of the entry `name` itself.
    #[cfg(windows)]
    pub(super) fn attributes_of(&self, name: &Text) -> Option<u32> {
        win::stat_at(&self.handle, name, false).ok().map(|i| i.attrs)
    }

    /// Gives the open file the name `to` in this folder.
    #[cfg(windows)]
    pub(super) fn rename_open(&self, file: &File, to: &Text, replace: bool) -> io::Result<()> {
        win::rename_handle_in(file, &self.handle, to, replace)
    }

    /// The error for a link of this folder that is not passed.
    fn refused(&self, refused: follow::Refused) -> Error {
        super::network_link(super::shown(&refused.link), refused)
    }

    /// For a call that follows: where the entry `name` leads, opened for
    /// `want` when it is a link (or not there: the call says so then).
    /// `network-link` for a link that is not followed (`follow.rs`).
    #[cfg(windows)]
    fn end_of(&self, name: &Text, follow: bool, want: win::Want) -> Result<End> {
        let is_link = |i: &win::HandleInfo| win::is_name_surrogate(i.attrs, i.reparse_tag);
        if !follow || !win::stat_at(&self.handle, name, false).is_ok_and(|i| is_link(&i)) {
            return Ok(End::Itself);
        }
        let mut way = follow::Way::with(&self.away);
        way.held(&self.handle, &self.stand);
        match way.row(&self.handle, name, want).map_err(|e| fail(e, &self.child_text(name)))? {
            Leads::To(end) => Ok(End::At(end)),
            Leads::Elsewhere(refused) => Err(self.refused(refused)),
            // (one question has no bound but that of a link)
            Leads::Unlooked => Err(fail(io::Error::from_raw_os_error(1921), &self.child_text(name))),
        }
    }

    /// Where the entry `name` leads, by the rules of `follow_unix.rs`. With
    /// `follow` for a link: `network-link` for one that leads into a mount it
    /// must not lead into, and where such a mount exists and the folder's own
    /// path is not known: where the link leads is not known then either.
    /// Without it, and for what is no link: the same error for a mount
    /// behind a link that the folder is behind (`passes`).
    #[cfg(unix)]
    fn end_of(&self, name: &Text, follow: bool) -> Result<End> {
        let itself = || self.passes(name).map(|()| End::Itself);
        let Some(link) = os(name).ok().filter(|_| follow) else { return itself() };
        if !self.fd.stat(&link, false).is_ok_and(|st| st.mode & S_IFMT == S_IFLNK) {
            return itself();
        }
        let mut way = follow::Way::by(&self.away, &self.table);
        if !way.any_away() {
            return Ok(End::Kernel);
        }
        let path = self.child_text(name);
        let unknown = || {
            let text = self.fd.read_link(&link).ok().map(|held| Text::from_os(&held));
            super::network_link(path.clone(), follow::Refused { link: std::path::PathBuf::new(), text, why: "where the link leads is not known", reason: crate::provider::reason::UNKNOWN })
        };
        let Some(here) = self.fd.real_path() else { return Err(unknown()) };
        match way.row(&self.fd, &here, &link).map_err(|e| fail(e, &path))? {
            Leads::To(end) => Ok(End::At(end)),
            Leads::Elsewhere(refused) => Err(self.refused(refused)),
            Leads::Unlooked => Err(unknown()),
        }
    }

    /// The link the folder is behind, when it has no pair.
    #[cfg(unix)]
    fn unpaired(&self) -> Option<&follow::Passed> {
        self.behind.as_ref().filter(|(link, text)| !self.away.lets(&Text::from_os(link.as_os_str()), text))
    }

    /// May a call go on to the entry `name` itself, which is no link that is
    /// followed? In a folder that is behind a link not into another mount of
    /// another machine (nor out of one) without the pair of that link: a path
    /// with the same names would be refused there, and the error is the same.
    /// By the table as it is now, before the entry is touched; what is opened
    /// then is judged by `stays`.
    #[cfg(unix)]
    fn passes(&self, name: &Text) -> Result<()> {
        let Some(passed) = self.unpaired() else { return Ok(()) };
        let (any, blind) = self.table.now(|mounts| (mounts.any_away(), mounts.is_blind()));
        if !any {
            return Ok(());
        }
        let (Ok(n), Ok(own)) = (os(name), self.fd.own_stat()) else { return Ok(()) };
        let here = self.fd.real_path().filter(|_| !blind);
        let Some(here) = here else {
            // what is on the folder's own disk is no mount, but for a folder
            // that may be one of the same disk
            let Ok(st) = self.fd.stat(&n, false) else { return Ok(()) };
            let plain = st.dev == own.dev && (blind || st.mode & S_IFMT != S_IFDIR);
            let known = plain || (blind && follow::own_devices(own.dev).contains(&st.dev));
            return if known { Ok(()) } else { Err(self.not_without(passed, crate::provider::reason::UNKNOWN)) };
        };
        let home = follow::held_in(&self.table, &here, own.dev, || self.fd.mount_id(), &[]);
        let there = self.table.now(|mounts| mounts.far(&Text::from_os(here.join(&n).as_os_str())));
        // (in a folder whose own mount is not known the way on is not either)
        if there == home {
            return Ok(());
        }
        Err(self.not_without(passed, there.map_or(crate::provider::reason::BACK, |far| far.why)))
    }

    /// Is the entry `name`, which was opened and is on the device `dev`, still
    /// where `passes` lets a call go? `id`: the number of its mount.
    #[cfg(unix)]
    pub(super) fn stays(&self, name: &Text, dev: Option<u64>, id: impl FnOnce() -> Option<u64>) -> Result<()> {
        let Some(passed) = self.unpaired() else { return Ok(()) };
        let own = self.fd.own_stat().map_err(|e| fail(e, &self.path))?.dev;
        let Some(dev) = dev.filter(|dev| *dev != own) else { return Ok(()) };
        let here = self.fd.real_path().unwrap_or_default();
        let devices = follow::own_devices(own);
        let home = follow::held_in(&self.table, &here, own, || self.fd.mount_id(), &devices);
        let there = follow::held_in(&self.table, &here.join(os(name).unwrap_or_default()), dev, id, &devices);
        if there == home {
            return Ok(());
        }
        Err(self.not_without(passed, there.map_or(crate::provider::reason::BACK, |far| far.why)))
    }

    #[cfg(unix)]
    fn not_without(&self, (link, text): &follow::Passed, reason: &'static str) -> Error {
        self.refused(follow::Refused { link: link.clone(), text: Some(text.clone()), why: follow::LEADS_AWAY, reason })
    }

    /// Was the kernel let to follow a link, and is there a mount by now that
    /// it must not lead into? Then what was opened is not used.
    #[cfg(unix)]
    pub(super) fn too_far(&self, kernel: bool) -> bool {
        kernel && self.table.now(|mounts| mounts.any_away())
    }

    /// The open folder `fd` of the trash, whose path is `path`.
    #[cfg(unix)]
    pub(crate) fn of_fd(fd: DirFd, path: Text) -> LocalDir {
        LocalDir { fd, path, away: Allowed::none(), behind: None, table: Default::default() }
    }

    pub(super) fn try_clone(&self) -> Result<LocalDir> {
        #[cfg(unix)]
        let copy = self.fd.try_clone().map(|fd| {
            let (path, away, behind, table) = (self.path.clone(), self.away.clone(), self.behind.clone(), self.table.clone());
            LocalDir { fd, path, away, behind, table }
        });
        #[cfg(windows)]
        let copy = self.handle.try_clone().map(|handle| LocalDir { handle, path: self.path.clone(), away: self.away.clone(), stand: self.stand.clone() });
        copy.map_err(|e| fail(e, &self.path))
    }

    #[cfg(unix)]
    fn entry_of(&self, name: &Text) -> io::Result<Entry> {
        let st = self.fd.stat(&os(name)?, false)?;
        Ok(entries::build(name.clone(), Some(st), (false, false), false, || Ok(false)))
    }

    #[cfg(windows)]
    fn entry_of(&self, name: &Text) -> io::Result<Entry> {
        let info = win::stat_at(&self.handle, name, false)?;
        Ok(entries::from_info(name.clone(), info))
    }
}

#[cfg(windows)]
impl LocalDir {
    /// Removes the entry `name` if it is a link to a folder, the link
    /// itself. False: it is something else, or cannot be looked at.
    pub(super) fn remove_folder_link(&self, name: &Text) -> Result<bool> {
        let only = |info: &win::HandleInfo| {
            let entry = entries::from_info(Text::new(), info.clone());
            entry.is_dir() && entry.is_link()
        };
        match win::remove_at_if(&self.handle, name, false, Some(&only)) {
            Ok(done) => Ok(done),
            // a folder that is no link, or none at all: `rmdir` says it
            Err(e) if matches!(e.raw_os_error(), Some(2 | 3 | 336)) => Ok(false),
            Err(e) => Err(fail(e, &self.child_text(name))),
        }
    }
}

impl Dir for LocalDir {
    fn path(&self) -> &Text {
        &self.path
    }

    fn child_path(&self, name: &Text) -> Text {
        self.child_text(name)
    }

    fn caps(&self) -> Caps {
        LocalProvider.caps()
    }

    fn identity(&self) -> Option<(u64, u64)> {
        #[cfg(unix)]
        {
            self.fd.own_stat().ok().map(|st| (st.dev, st.ino))
        }
        #[cfg(windows)]
        {
            win::file_info(&self.handle).ok().map(|i| (u64::from(i.volume), i.index))
        }
    }

    fn own_stat(&self) -> Option<crate::provider::Stat> {
        #[cfg(unix)]
        let entry = entries::build(Text::new(), Some(self.fd.own_stat().ok()?), (false, false), true, || Ok(false));
        #[cfg(windows)]
        let entry = entries::from_info(Text::new(), win::file_info(&self.handle).ok()?);
        entry.stat
    }

    #[cfg(windows)]
    fn keeps_numbers(&self) -> bool {
        #[cfg(test)]
        if stands_in("no-numbers", &self.path) {
            return false;
        }
        win::has_file_ids(&self.handle).is_some()
    }

    #[cfg(unix)]
    fn true_path(&self) -> Option<Text> {
        self.fd.real_path().map(|path| Text::from_os(path.as_os_str()))
    }

    #[cfg(unix)]
    fn mount_id(&self, name: Option<&Text>) -> Option<u64> {
        match name {
            Some(name) => self.fd.mount_id_of(&os(name).ok()?),
            None => self.fd.mount_id(),
        }
    }

    fn above(&self) -> Vec<(u64, u64)> {
        let mut found = Vec::new();
        #[cfg(unix)]
        {
            // up through `..` of the open folder until the root, which is
            // its own parent
            let Ok(mut at) = self.fd.try_clone() else { return found };
            let Ok(mut st) = at.own_stat() else { return found };
            for _ in 0..4096 {
                let Ok(up) = at.open_up() else { break };
                let Ok(above) = up.own_stat() else { break };
                if (above.dev, above.ino) == (st.dev, st.ino) {
                    break;
                }
                found.push((above.dev, above.ino));
                at = up;
                st = above;
            }
        }
        #[cfg(windows)]
        {
            // the path the system gives for the open folder has no link in it
            let Ok(real) = win::final_path(&self.handle) else { return found };
            let mut at = real.as_path();
            while let Some(up) = at.parent() {
                if let Ok(info) = follow::facts_of(up) {
                    found.push((u64::from(info.volume), info.index));
                }
                at = up;
            }
        }
        found
    }

    fn check_name(&self, name: &Text) -> Result<()> {
        check_entry_name(name, Flavor::NATIVE)
    }

    #[cfg(windows)]
    fn fit_name(&self, name: Text) -> Text {
        if name.to_str().is_some() {
            return name;
        }
        Text::from_code_points(name.chars().map(|c| if (0xD800..=0xDFFF).contains(&c) { 0xFFFD } else { c }))
    }

    fn may_write(&self, name: &Text, _ctl: &Control) -> Result<()> {
        let no = |e: io::Error| Err(fail(e, &self.child_text(name)));
        #[cfg(unix)]
        {
            let st = match os(name).and_then(|n| self.fd.stat(&n, false)) {
                Ok(st) => st,
                Err(e) => return no(e),
            };
            // root is let through by the system, and is refused here: the
            // file says that it is not to be changed
            if st.mode & 0o222 == 0 {
                return no(io::Error::from_raw_os_error(libc::EACCES));
            }
            match self.open_existing_for_write(name) {
                Err(e) if matches!(e.raw_os_error(), Some(libc::EACCES | libc::EPERM | libc::EROFS)) => no(e),
                _ => Ok(()),
            }
        }
        #[cfg(windows)]
        {
            match self.attributes_of(name) {
                Some(bits) if bits & win::ATTR_READONLY != 0 => no(io::Error::from_raw_os_error(5)),
                _ => Ok(()),
            }
        }
    }

    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        #[cfg(unix)]
        {
            for (name, kind) in self.fd.names_until(&|| ctl.is_cancelled()).map_err(|e| ctl.or(|| fail(e, &self.path)))? {
                ctl.check()?;
                // asked of the folder that is open, by name; no link is followed
                let st = self.fd.stat(&name, false).ok();
                sink(entries::build(Text::from_os(&name), st, kind.unwrap_or((false, false)), false, || Ok(false)))?;
            }
        }
        #[cfg(windows)]
        {
            let volume = win::has_file_ids(&self.handle);
            #[cfg(test)]
            let volume = volume.filter(|_| !stands_in("no-numbers", &self.path));
            for item in win::read_dir_handle_until(&self.handle, &|| ctl.is_cancelled()).map_err(|e| ctl.or(|| fail(e, &self.path)))? {
                ctl.check()?;
                #[cfg(test)]
                let item = win::FindData { index: win::mute(&self.handle, Some(&item.name)).unwrap_or(item.index), ..item };
                sink(entries::from_found_on(item, volume))?;
            }
        }
        Ok(())
    }

    fn stat(&self, name: &Text, follow: bool, _ctl: &Control) -> Result<Entry> {
        #[cfg(windows)]
        if let End::At(end) = self.end_of(name, follow, win::Want::Facts)? {
            return Ok(entries::from_info(name.clone(), end.info));
        }
        #[cfg(unix)]
        {
            let st = match self.end_of(name, follow)? {
                End::At(end) => Some(end.st),
                End::Kernel => Some(os(name).and_then(|n| self.fd.stat(&n, true)).map_err(|e| fail(e, &self.child_text(name)))?),
                End::Itself => None,
            };
            if let Some(st) = st {
                return Ok(entries::build(name.clone(), Some(st), (false, false), true, || Ok(false)));
            }
        }
        self.entry_of(name).map_err(|e| fail(e, &self.child_text(name)))
    }

    #[cfg_attr(windows, allow(unused_variables))]
    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
        let path = self.child_text(name);
        let away = self.away.clone();
        #[cfg(unix)]
        {
            let end = self.end_of(name, follow)?;
            let kernel = matches!(end, End::Kernel);
            let itself = matches!(end, End::Itself);
            let (opened, behind) = match end {
                End::At(end) => (end.open_dir(), end.behind),
                // (the link that was passed, for a mount that comes later)
                End::Kernel => {
                    let link = self.fd.real_path().unwrap_or_default();
                    let held = os(name).and_then(|n| Ok((link.join(&n), Text::from_os(&self.fd.read_link(&n)?))));
                    (os(name).and_then(|n| self.fd.open_child_follow(&n)), held.ok())
                }
                End::Itself => (os(name).and_then(|n| self.fd.open_child(&n)), self.behind.clone()),
            };
            if self.too_far(kernel) {
                drop(opened);
                return Dir::open_dir(self, name, follow, ctl);
            }
            let fd = opened.map_err(|e| not_a_folder(e, &path))?;
            if itself {
                self.stays(name, fd.own_stat().ok().map(|st| st.dev), || fd.mount_id())?;
            }
            Ok(Box::new(LocalDir { fd, path, away, behind, table: self.table.clone() }))
        }
        #[cfg(windows)]
        {
            let (opened, stand) = match self.end_of(name, follow, win::Want::Names)? {
                End::At(end) if end.info.attrs & win::ATTR_DIRECTORY == 0 => (Err(io::Error::from_raw_os_error(267)), end.stand()),
                End::At(end) => {
                    let stand = end.stand();
                    (Ok(end.file), stand)
                }
                End::Itself => (win::open_dir_at(&self.handle, name), self.stand.child(name)),
            };
            Ok(Box::new(LocalDir { handle: opened.map_err(|e| not_a_folder(e, &path))?, path, away, stand }))
        }
    }

    #[cfg_attr(windows, allow(unused_variables))]
    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>> {
        let path = self.child_text(name);
        let a_link = || Error::new(Code::Unsupported).with_path(&path).with_detail("a link");
        #[cfg(unix)]
        let file = {
            // what the name is, before it is opened: opening a device can
            // do something. The look after the open is the one that counts.
            let end = self.end_of(name, follow)?;
            let kernel = matches!(end, End::Kernel);
            let before = match &end {
                End::At(end) => end.st,
                _ => os(name).and_then(|n| self.fd.stat(&n, kernel)).map_err(|e| fail(e, &path))?,
            };
            match before.mode & S_IFMT {
                S_IFREG => {}
                S_IFDIR => return Err(Error::new(Code::IsADirectory).with_path(&path)),
                S_IFLNK => return Err(a_link()),
                _ => return Err(not_a_file(&path)),
            }
            // never waits for a pipe, never takes a terminal
            let flags = libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOCTTY | if kernel { 0 } else { libc::O_NOFOLLOW };
            let opened = match &end {
                End::At(end) => end.open_file(libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOCTTY),
                _ => os(name).and_then(|n| self.fd.open_file(&n, flags, 0)),
            };
            if self.too_far(kernel) {
                drop(opened);
                return Dir::open_read(self, name, follow, ctl);
            }
            match opened {
                Ok(f) => {
                    if matches!(end, End::Itself) {
                        self.stays(name, crate::sys::unix::device_of(&f), || crate::sys::unix::mount_id(&f))?;
                    }
                    f
                }
                // a link took the name since the look
                Err(e) if !kernel && e.raw_os_error() == Some(libc::ELOOP) => return Err(a_link()),
                Err(e) => return Err(fail(e, &path)),
            }
        };
        #[cfg(windows)]
        let file = {
            let opened = match self.end_of(name, follow, win::Want::Bytes)? {
                End::At(end) => Ok(end.file),
                End::Itself => win::open_read_at(&self.handle, name),
            };
            let file = opened.map_err(|e| fail(e, &path))?;
            let info = win::file_info(&file).map_err(|e| fail(e, &path))?;
            if win::is_name_surrogate(info.attrs, info.reparse_tag) {
                return Err(a_link());
            }
            file
        };
        let meta = file.metadata().map_err(|e| fail(e, &path))?;
        if meta.is_dir() {
            return Err(Error::new(Code::IsADirectory).with_path(&path));
        }
        if !meta.is_file() || !is_disk_file(&file) {
            return Err(not_a_file(&path));
        }
        let size = real_len(&file, meta.len());
        Ok(Box::new(HeldReader { file, size, path }))
    }

    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let path = self.child_text(name);
        write_in(self.try_clone()?, name, &path, options, ctl)
    }

    fn mkdir(&self, name: &Text, _ctl: &Control) -> Result<()> {
        #[cfg(unix)]
        let made = os(name).and_then(|n| self.fd.mkdir(&n, 0o777));
        #[cfg(windows)]
        let made = win::mkdir_at(&self.handle, name);
        made.map_err(|e| fail(e, &self.child_text(name)))
    }

    fn mkdir_private(&self, name: &Text, _ctl: &Control) -> Result<Option<Error>> {
        #[cfg(unix)]
        let made = os(name).and_then(|n| self.fd.mkdir(&n, 0o700));
        #[cfg(windows)]
        let made = win::mkdir_at(&self.handle, name);
        made.map(|()| None).map_err(|e| fail(e, &self.child_text(name)))
    }

    fn new_folder_mode(&self) -> (Option<u32>, Option<Error>) {
        #[cfg(unix)]
        {
            (Some(0o777 & !crate::sys::unix::umask()), None)
        }
        #[cfg(windows)]
        {
            (None, None)
        }
    }

    fn new_owner(&self) -> Option<(u32, u32)> {
        #[cfg(unix)]
        {
            Some((crate::sys::unix::euid(), crate::sys::unix::egid()))
        }
        #[cfg(windows)]
        {
            None
        }
    }

    fn remove(&self, name: &Text, _ctl: &Control) -> Result<()> {
        match self.unlink(name) {
            Ok(()) => Ok(()),
            Err(e) => {
                let path = self.child_text(name);
                // a folder is not a file, whatever the system calls the error
                if self.entry_of(name).is_ok_and(|entry| entry.is_dir() && !entry.is_link()) {
                    return Err(Error::new(Code::IsADirectory).with_path(&path).with_errno(e.raw_os_error().unwrap_or(0)));
                }
                Err(fail(e, &path))
            }
        }
    }

    fn remove_same(&self, name: &Text, was: &crate::provider::Stat, ctl: &Control) -> Result<()> {
        let path = self.child_text(name);
        let other = || Error::new(Code::Other(crate::provider::CHANGED)).with_path(&path).with_detail("the entry is not what it was");
        // Unix has no call that removes a name only when it stands for a
        // given file: the look (`fstatat`) and `unlinkat` are two calls
        #[cfg(unix)]
        {
            let now = self.entry_of(name).map_err(|e| fail(e, &path))?;
            if !now.stat.as_ref().is_some_and(|now| crate::provider::unchanged_by_facts(was, now)) {
                return Err(other());
            }
            self.remove(name, ctl)
        }
        // one handle: what is compared is what is removed
        #[cfg(windows)]
        {
            let _ = ctl;
            let only = |info: &win::HandleInfo| {
                entries::from_info(Text::new(), info.clone()).stat.as_ref().is_some_and(|now| crate::provider::unchanged_by_facts(was, now))
            };
            match win::remove_at_if(&self.handle, name, false, Some(&only)) {
                Ok(true) => Ok(()),
                Ok(false) => Err(other()),
                Err(e) => Err(fail(e, &path)),
            }
        }
    }

    /// Windows: one handle, as in `remove_same`. Unix has no such call, and
    /// what has the name is taken aside first, under a name nobody else knows
    /// (`ops::beside`): what is looked at there is what is removed, and another
    /// entry that got the name in between gets it back. The entry is held open
    /// from the first look on (`O_PATH`), so its number is given to no new one.
    /// A file system that does not rename a folder (some layered ones) leaves
    /// two calls for a folder: the look, and `rmdir`, which removes only an
    /// empty one.
    fn remove_seen(&self, name: &Text, was: &crate::provider::Stat, folder: bool, _ctl: &Control) -> Result<()> {
        use crate::provider::{unchanged, Stat, CHANGED};
        let path = self.child_text(name);
        let other = || Error::new(Code::Other(CHANGED)).with_path(&path).with_detail("the entry is not what it was");
        let is_it = |now: Option<&Stat>| {
            now.is_some_and(|now| if folder { was.dev.is_some() && was.ino.is_some() && (was.dev, was.ino) == (now.dev, now.ino) } else { unchanged(was, now) })
        };
        #[cfg(windows)]
        {
            let only = |info: &win::HandleInfo| is_it(entries::from_info(Text::new(), info.clone()).stat.as_ref());
            match win::remove_at_if(&self.handle, name, folder, Some(&only)) {
                Ok(true) => Ok(()),
                Ok(false) => Err(other()),
                Err(e) if folder => Err(not_a_folder(e, &path)),
                Err(e) => Err(fail(e, &path)),
            }
        }
        #[cfg(unix)]
        {
            let io = |e: io::Error| if folder { not_a_folder(e, &path) } else { fail(e, &path) };
            let own = os(name).map_err(io)?;
            let held = self.fd.hold(&own).ok();
            let now = match held.as_ref().and_then(super::stat_of) {
                Some(now) => Some(now),
                None => self.entry_of(name).map_err(io)?.stat,
            };
            if !is_it(now.as_ref()) {
                return Err(other());
            }
            #[cfg(test)]
            super::tests::seam("aside", &path);
            let private = crate::ops::beside(name, crate::ops::OLD_SUFFIX);
            let aside = os(&private).map_err(io)?;
            // (the name is a random one, so nothing is replaced)
            match self.fd.rename(&own, &self.fd, &aside, true) {
                Ok(()) => {}
                Err(e) if folder && matches!(e.raw_os_error(), Some(libc::EXDEV | libc::EINVAL)) => return self.fd.unlink(&own, true).map_err(io),
                Err(e) => return Err(io(e)),
            }
            // (the new name changed the change time, and nothing else)
            let there = self.entry_of(&private).map(|e| e.stat.is_some_and(|st| is_it(Some(&Stat { change_ns: None, ..st }))));
            let gone = match there {
                Ok(true) => self.fd.unlink(&aside, folder).map_err(io),
                Ok(false) => Err(other()),
                Err(e) => Err(io(e)),
            };
            let Err(e) = gone else { return Ok(()) };
            match self.fd.rename(&aside, &self.fd, &own, false) {
                Ok(()) => Err(e),
                Err(_) => Err(e.with_detail(format!("what had the name has the name {} now", private.to_string_lossy()))),
            }
        }
    }

    fn rmdir(&self, name: &Text, _ctl: &Control) -> Result<()> {
        #[cfg(unix)]
        let gone = os(name).and_then(|n| self.fd.unlink(&n, true));
        #[cfg(windows)]
        let gone = win::remove_at(&self.handle, name, true);
        gone.map_err(|e| not_a_folder(e, &self.child_text(name)))
    }

    fn read_link(&self, name: &Text, _ctl: &Control) -> Result<(Text, LinkKind)> {
        let path = self.child_text(name);
        #[cfg(unix)]
        {
            let held = os(name).and_then(|n| self.fd.read_link(&n)).map_err(|e| fail(e, &path))?;
            Ok((Text::from_os(&held), LinkKind::Symbolic))
        }
        #[cfg(windows)]
        {
            let held = win::read_link_at(&self.handle, name).map_err(|e| fail(e, &path))?;
            Ok((held.text, if held.junction { LinkKind::Junction } else { LinkKind::Symbolic }))
        }
    }

    /// One handle for the facts and the text.
    #[cfg(windows)]
    fn link_itself(&self, name: &Text, _ctl: &Control) -> Result<(Entry, Text, LinkKind)> {
        let path = self.child_text(name);
        let Some((info, held)) = win::link_at(&self.handle, name).map_err(|e| fail(e, &path))? else {
            return Err(Error::new(Code::Other(crate::provider::CHANGED)).with_path(&path).with_detail("it is no link"));
        };
        if held.foreign {
            // (its like is not made here)
            return Err(Error::unsupported("a link of the Linux subsystem").with_path(&path));
        }
        let kind = match (held.junction, info.attrs & win::ATTR_DIRECTORY != 0) {
            (true, _) => LinkKind::Junction,
            (_, true) => LinkKind::SymbolicFolder,
            (_, false) => LinkKind::SymbolicFile,
        };
        Ok((entries::from_info(name.clone(), info), held.text, kind))
    }

    fn hard_link(&self, from: &dyn Dir, from_name: &Text, name: &Text, _ctl: &Control) -> Result<()> {
        let path = self.child_text(name);
        let Some(from) = from.as_any().downcast_ref::<LocalDir>() else {
            return Err(Error::new(Code::CrossDevice).with_path(&path));
        };
        #[cfg(unix)]
        let made = os(from_name).and_then(|of| os(name).and_then(|n| self.fd.link_in(&from.fd, &of, &n)));
        #[cfg(windows)]
        let made = win::hard_link_in(&self.handle, name, &from.handle, from_name);
        made.map_err(|e| fail(e, &path))
    }

    fn link(&self, kind: LinkKind, target: &Text, name: &Text, ctl: &Control) -> Result<()> {
        let path = self.child_text(name);
        #[cfg(test)]
        if kind != LinkKind::Junction && stands_in("no-privilege", &self.path) {
            return Err(Error::new(Code::Other(crate::provider::NO_PRIVILEGE)).with_path(&path).with_errno(1314));
        }
        match kind {
            LinkKind::Hard => {
                let Some((folder, of)) = super::split(target) else {
                    return Err(Error::new(Code::IsADirectory).with_path(target));
                };
                self.hard_link(&LocalDir::arrive(&folder, true, &self.away)?, &of, name, ctl)
            }
            LinkKind::Symbolic | LinkKind::SymbolicFile | LinkKind::SymbolicFolder => {
                #[cfg(unix)]
                {
                    let held = target.to_os().map_err(|e| e.with_path(target))?;
                    os(name).and_then(|n| self.fd.symlink(&held, &n)).map_err(|e| fail(e, &path))
                }
                #[cfg(windows)]
                {
                    // Win32 makes a symbolic link by path only. The path is
                    // the one the system gives for the folder that is open,
                    // asked right before the call: no name of it is a link.
                    // Afterwards the link must be found in the open folder,
                    // or the folder was moved in that moment and another has
                    // its path. Then a link was made somewhere else. It is
                    // not removed: only its path is known, and what is there
                    // cannot be proved to be the one that was made. The
                    // error names the place.
                    win::stat_at(&self.handle, name, false).err().ok_or_else(|| Error::new(Code::Exists).with_path(&path))?;
                    let held = target.to_os().map_err(|e| e.with_path(target))?;
                    let to_folder = match kind {
                        LinkKind::SymbolicFolder => true,
                        LinkKind::Symbolic => leads_to_folder(&self.handle, target).unwrap_or(false),
                        _ => false,
                    };
                    let last = name.to_os().map_err(|e| e.with_path(name))?;
                    let at = win::final_path(&self.handle).map_err(|e| fail(e, &path))?.join(last);
                    let made = if to_folder {
                        std::os::windows::fs::symlink_dir(&held, &at)
                    } else {
                        std::os::windows::fs::symlink_file(&held, &at)
                    };
                    made.map_err(|e| fail(e, &path))?;
                    match win::stat_at(&self.handle, name, false) {
                        Ok(info) if info.attrs & win::ATTR_REPARSE != 0 => Ok(()),
                        _ => {
                            let made = super::shown(&at).to_string_lossy();
                            Err(Error::new(Code::Busy).with_path(&path).with_detail(format!("the folder was moved while a link was made in it; the link is at {made}")))
                        }
                    }
                }
            }
            LinkKind::Junction => {
                #[cfg(windows)]
                {
                    win::junction_at(&self.handle, name, target).map_err(|e| fail(e, &path))
                }
                #[cfg(not(windows))]
                {
                    let _ = target;
                    Err(Error::new(Code::Unsupported).with_path(&path).with_detail("a junction"))
                }
            }
        }
    }

    #[cfg(windows)]
    fn link_leads_to_folder(&self, target: &Text, _ctl: &Control) -> Option<bool> {
        leads_to_folder(&self.handle, target)
    }

    fn leads_away(&self, name: &Text) -> bool {
        let bare = self.try_clone().map(|dir| LocalDir { away: Allowed::none(), ..dir });
        bare.and_then(|dir| dir.stat(name, true, &Control::new())).is_err_and(|e| e.code == Code::Other(crate::provider::NETWORK_LINK))
    }

    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, _ctl: &Control) -> Result<()> {
        let path = self.child_text(name);
        #[cfg(unix)]
        {
            match self.end_of(name, follow)? {
                End::At(end) => set_on(&end.dir, end.name.as_deref(), false, attrs, &path),
                end => set_on(&self.fd, Some(&os(name).map_err(|e| fail(e, &path))?), matches!(end, End::Kernel), attrs, &path),
            }
        }
        #[cfg(windows)]
        {
            if attrs.inode.is_some() {
                return Err(no_flags(&path));
            }
            let times = attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() || attrs.ctime_ns.is_some();
            if times || attrs.win_attrs.is_some() {
                let opened = match self.end_of(name, follow, win::Want::Attrs)? {
                    End::At(end) => Ok(end.file),
                    End::Itself => win::open_attrs_at(&self.handle, name),
                };
                let file = opened.map_err(|e| fail(e, &path))?;
                set_through(&file, attrs).map_err(|e| fail(e, &path))?;
            }
            Ok(())
        }
    }

    #[cfg(target_os = "linux")]
    fn inode_flags(&self, name: &Text, follow: bool, _ctl: &Control) -> Result<Option<crate::inode::Facts>> {
        use crate::inode::{Facts, Rights};
        let path = self.child_text(name);
        let found = match self.end_of(name, follow)? {
            End::At(end) => end.dir.flags(end.name.as_deref(), false),
            end => os(name).and_then(|n| self.fd.flags(Some(&n), matches!(end, End::Kernel))),
        };
        let found = found.map_err(|e| fail(e, &path))?;
        Ok(found.map(|raw| Facts::of(raw.flags, raw.system, raw.folder, raw.uid == crate::sys::unix::euid(), Rights::now())))
    }

    // (there are none; and what is behind a link that is not passed has no
    // answer here either)
    #[cfg(not(target_os = "linux"))]
    fn inode_flags(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Option<crate::inode::Facts>> {
        if follow {
            self.stat(name, true, ctl)?;
        }
        Ok(None)
    }

    #[cfg(windows)]
    fn owner_sid(&self, name: &Text, follow: bool, _ctl: &Control) -> Result<Option<Text>> {
        let path = self.child_text(name);
        let opened = match self.end_of(name, follow, win::Want::Owner)? {
            End::At(end) => Ok(end.file),
            End::Itself => win::open_owner_at(&self.handle, name),
        };
        let sid = opened.and_then(|file| win::owner_sid(&file)).map_err(|e| fail(e, &path))?;
        Ok(sid.and_then(|sid| win::sid_text(&sid)).map(|text| Text::from(text.as_str())))
    }

    fn set_own_attrs(&self, attrs: &Attrs, _ctl: &Control) -> Result<()> {
        #[cfg(unix)]
        {
            set_on(&self.fd, None, false, attrs, &self.path)
        }
        #[cfg(windows)]
        {
            let times = attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() || attrs.ctime_ns.is_some();
            if times || attrs.win_attrs.is_some() {
                let file = win::reopen_for_attributes(&self.handle).map_err(|e| fail(e, &self.path))?;
                set_through(&file, attrs).map_err(|e| fail(e, &self.path))?;
            }
            Ok(())
        }
    }

    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let from = self.child_text(name);
        let Some(to) = to.as_any().downcast_ref::<LocalDir>() else {
            return Err(Error::new(Code::CrossDevice).with_path(&from));
        };
        #[cfg(test)]
        if stands_in("no-rename", &self.path) {
            return Err(Error::new(Code::Permission).with_path(&from));
        }
        #[cfg(test)]
        if stands_in("apart", &self.path) && self.path != to.path {
            return Err(Error::new(Code::CrossDevice).with_path(&from));
        }
        #[cfg(unix)]
        let done = {
            let _ = ctl;
            os(name).and_then(|a| self.fd.rename(&a, &to.fd, &os(to_name)?, replace))
        };
        // Windows refuses a rename with "access denied" or "sharing
        // violation" while another program has the entry, or something in
        // it, open for a moment (a virus scanner, an indexer, right after
        // the entry was made or listed). The same patience as the writer
        // has for its rename (`super::RENAME_PATIENCE`), and a cancel ends
        // it. What will not pass with time is said at once: a target that
        // is a folder or is read-only.
        #[cfg(windows)]
        let done = {
            let began = std::time::Instant::now();
            let hopeless = replace
                && to.attributes_of(to_name).is_some_and(|bits| bits & (win::ATTR_DIRECTORY | win::ATTR_READONLY) != 0);
            loop {
                match win::rename_at(&self.handle, name, &to.handle, to_name, replace) {
                    Err(e) if !hopeless && matches!(e.raw_os_error(), Some(5 | 32)) && began.elapsed() < super::RENAME_PATIENCE => {
                        ctl.check()?;
                        ctl.rest(std::time::Duration::from_millis(50));
                    }
                    other => break other,
                }
            }
        };
        done.map_err(|e| {
            let about = if matches!(Error::from_io_bare(&e).code, Code::Exists) { to.child_text(to_name) } else { from.clone() };
            fail(e, &about)
        })
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// Sets what `attrs` names on the entry `name` of `dir`, or on `dir` itself.
/// `follow`: the system follows a link at the name. `path` is for a message.
///
/// The order: an entry with the inode flag `i` or `a` takes no other change,
/// so a flag of the two that goes, goes first, and one that comes, comes
/// last. When a later step fails, the flags are put back; an owner, a mode
/// or a time that was set by then stays.
#[cfg(unix)]
fn set_on(dir: &DirFd, name: Option<&std::ffi::OsStr>, follow: bool, attrs: &Attrs, path: &Text) -> Result<()> {
    let others = || -> io::Result<()> {
        if attrs.uid.is_some() || attrs.gid.is_some() {
            match name {
                Some(n) => dir.chown(n, attrs.uid, attrs.gid, follow)?,
                None => dir.chown_self(attrs.uid, attrs.gid)?,
            }
        }
        if let Some(mut mode) = attrs.mode {
            if let Some(named) = attrs.setid_only.filter(|named| mode & 0o6000 & !named != 0) {
                let now = match name {
                    Some(n) => dir.stat(n, follow)?,
                    None => dir.own_stat()?,
                };
                mode &= 0o1777 | now.mode | named;
            }
            // the entry itself; a link has no mode and stays as it is
            match name {
                Some(n) => dir.chmod(n, mode, follow).map(drop)?,
                None => dir.chmod_self(mode)?,
            }
        }
        if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() {
            match name {
                Some(n) => dir.utimens(n, attrs.atime_ns, attrs.mtime_ns, follow)?,
                None => dir.utimens_self(attrs.atime_ns, attrs.mtime_ns)?,
            }
        }
        Ok(())
    };
    #[cfg(not(target_os = "linux"))]
    {
        if attrs.inode.is_some() {
            return Err(no_flags(path));
        }
        others().map_err(|e| fail(e, path))
    }
    #[cfg(target_os = "linux")]
    {
        use crate::inode::{letters, refused};
        const CASEFOLD: u32 = 0x4000_0000;
        // why the system said "not permitted"
        let why = |e: io::Error, flags: u32| match e.raw_os_error() {
            Some(libc::EPERM) => refused(fail(e, path), dir.locked(name, follow), flags),
            Some(libc::EOPNOTSUPP) if flags & CASEFOLD != 0 => fail(e, path).with_detail("the flag F needs a file system that was made with it"),
            // (no table for this file system said so before: `Facts::sure`)
            _ if flags != 0 => {
                let e = fail(e, path);
                if e.code == Code::Unsupported { e.with_detail(&format!("the file system does not change the flags {}", letters(flags))) } else { e }
            }
            _ => fail(e, path),
        };
        let Some((set, clear)) = attrs.inode else { return others().map_err(|e| why(e, 0)) };
        let change = |to: &dyn Fn(u32, bool) -> u32| {
            dir.change_flags(name, follow, to).map_err(|e| why(e, set | clear))?.ok_or_else(|| no_flags(path))
        };
        let (was, _, now) = change(&|was, folder| crate::inode::first(was, set, clear, folder))?;
        let rest = others()
            .map_err(|e| why(e, 0))
            .and_then(|()| change(&|was, folder| crate::inode::wanted(was, set, clear, folder)));
        let (_, new, now) = rest.inspect_err(|_| {
            if was != now {
                let _ = change(&|_, _| was);
            }
        })?;
        // a file system can leave a flag out and say nothing
        let missing = (new ^ now) & (set | clear);
        if missing != 0 {
            let detail = format!("the file system does not change the flags {}", letters(missing));
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail(detail));
        }
        Ok(())
    }
}

fn no_flags(path: &Text) -> Error {
    Error::new(Code::Unsupported).with_path(path).with_detail("there are no inode flags here")
}

/// Times and attribute bits through an open handle.
#[cfg(windows)]
fn set_through(file: &File, attrs: &Attrs) -> io::Result<()> {
    if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() || attrs.ctime_ns.is_some() {
        file.set_times(super::file_times(attrs)?)?;
    }
    if let Some(bits) = attrs.win_attrs {
        win::set_handle_attributes(file, bits)?;
    }
    Ok(())
}

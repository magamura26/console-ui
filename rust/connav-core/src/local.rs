//! The local provider: the files of this machine.
//!
//! Paths arrive normalised by `location::normalize`. On Windows every call
//! uses the `\\?\` form (`sys::windows::verbatim`): a path may be longer
//! than 260 characters, and a name with a trailing dot or a device name
//! means the entry of that name, which is the only safe reading for a tool
//! that deletes.
//!
//! An entry is what `console_ui.filesource.LocalDirSource` shows for the
//! same file, flag for flag and number for number (the differential test in
//! `apps/connav/tests` compares the two):
//!
//! * the values are those of the entry itself, never of a link's target;
//! * `DIR`: a folder, or a link to one. `LINK`: a symbolic link, on Windows
//!   every reparse point that is a name for another place (a junction and
//!   a mount point too; `sys::windows::is_name_surrogate`). A reparse point
//!   of another kind (a cloud placeholder) is the file or folder itself.
//!   `BROKEN`: a link whose target cannot be found.
//!   `SPECIAL`: neither file, folder nor link. `EXEC`: not a folder or
//!   link, and an x bit; on Windows the extension .bat, .cmd, .com or .exe.
//!   `HIDDEN`: a leading dot on Unix; the hidden attribute on Windows, where
//!   a leading dot means nothing;
//! * `mode` on Windows is what Python makes of the attributes: a folder is
//!   `0o40777`, a file `0o100666`, without the write bits when read-only,
//!   and a symbolic link (not a junction) has the link type;
//! * `ctime_ns` is the creation time on Windows and the time of the last
//!   change of the entry on Unix (`Caps::BIRTH_TIME` says which);
//! * Windows has no owner, group or link count in a listing: they are None.
//!
//! Reading. `open_read` keeps the file open, for a job. `open_view` opens
//! the file for each block and closes it again: a viewer that shows a file
//! for an hour holds nothing, so another program can replace, rename or
//! delete the file, and the folder above it, at any time. On Windows both
//! open with every share flag. Only a regular file is read (through a link
//! too). Anything else is `unsupported`: a pipe, a socket, a character or
//! block device has no length and no end, and opening it can wait for ever
//! or do something (a tape rewinds); on Unix the open never waits
//! (`O_NONBLOCK`) and what was opened is looked at before it is used.
//!
//! Links. `list` reads the folder a path leads to, through a link too: that
//! is what entering a link in a panel means. `list_nofollow` opens the last
//! name without following it and reads the entries through that handle
//! (`sys::unix::DirFd`, `sys::windows::open_dir_at`). That protects
//! the last name of the path and nothing above it: a folder further up
//! that is swapped for a link leads a path elsewhere. So `walk` does not go
//! by paths here: it holds every folder it entered open and goes down
//! relative to the open folder (`provider::walk_dirs` over `LocalDir`), and
//! hands that folder to the visitor to act through. A folder that is
//! swapped for a link while a tree is walked, the one about to be entered
//! or any above it, is then no way out of the tree: the name that became a
//! link is an error (`not-a-directory`), and the walk goes on in the
//! folders it holds. A placeholder folder of a cloud provider is entered as
//! the folder it is; it is opened as itself, which fetches nothing.
//! `set_attrs` without `follow` changes the entry itself
//! and never what a link points to, with no look-then-change window: the
//! entry is opened without following and changed through the handle
//! (Windows), or changed by a call that does not follow (`lchown`,
//! `utimensat`, `sys::unix::DirFd::chmod`; a link has no mode on Linux,
//! so its mode is left alone). With `follow` the target changes.
//!
//! A link that leads away from this machine is not followed, because the
//! attempt alone tells the server who the user is: on Windows a link whose
//! text names a server (`\\server\share\x`), a device or a mapped network
//! drive (`local/follow.rs`), on Unix a link that leads into a network
//! mount (`local/follow_unix.rs`). A listing shows such a link as what the
//! link itself says it is (on Windows a folder or a file, on Unix a link of
//! no kind), and never as `BROKEN`; `stat` with `follow`, `open_read`,
//! `open_view` and the calls of a `LocalDir` that follow a name answer
//! `network-link`. One listing has a bound for the names it looks at for
//! all its links together (65,536 and the first 64 of each link,
//! `follow::BUDGET`); a link that needs more is shown the same way. A
//! junction that is itself on another machine is not followed at all
//! (`unsupported`, `provider::reason::JUNCTION`).
//!
//! No call lets the system resolve the names of a path. Every one goes from
//! the root down by the rules above, lets the system follow nothing, and
//! works through the handle of the entry, or of its folder, that it arrives
//! at. A link on the way that leads away is `network-link` with the path of
//! that link and its text, and nothing behind it is asked; an error on the
//! way (a folder that cannot be read) is that error, never a way round it.
//! What is left open between the look and the use is said in the two
//! `follow` files.
//!
//! The only way through such a link is a pair (`allow.rs`): the caller passes
//! the link with the text it has seen, to a `_checked` call (`list_checked`,
//! `stat_checked` and the others) or, for a folder a job holds open, when it
//! opens the folder (`open_dir_checked`): the folder then keeps the pairs for
//! its own calls that follow a name. The plain calls (`list`, `stat`,
//! `open_read`, `remove` and all the others) are the same calls without any
//! pair. The rows of a listing are never looked through by a pair.
//!
//! Two calls of Windows take a path and nothing else, and are the limit of
//! this: the one that makes a symbolic link (`LocalDir::link`) and the one
//! that moves an entry to the Recycle Bin (`trash.rs`). Both get the path the
//! system itself gives for the folder that is held open, asked for right
//! before the call; no name of it is a link then.
//!
//! Rights. With `WriteOptions::rights` the new file gets what the file it
//! replaces has, before it has its name (`Writer::keep_rights`), so that at no
//! moment anybody can do more with it than with the old one. What was put on is
//! read back, and what the old file has is read again when it is taken away,
//! on Windows also after it lost its name and right before it is deleted:
//! rights that somebody changed in between are the error `changed`. Who opened
//! the old file before the job, with the right to change its list, can do that
//! until it is gone, and nothing shuts him out: so on Windows the old file is
//! looked at once more when it is deleted, through the handle that still holds
//! it, and what was changed until then is put on the new file. When that fails
//! it is for its owner alone, and `Writer::commit_and_tell` says so, or that this
//! is not certain. The new file has the name for this moment with the rights of
//! before. A change that comes later is one of a file that is gone. (On
//! Linux the last look is right before the old file is removed.) One thing that
//! cannot be kept is enough for `rights-not-kept`, and nothing that opens the
//! file is done after it: the detail says what was found until then. Its words:
//!
//! * Linux: `owner`, `group`, `mode` (with set-user-id, set-group-id and the
//!   sticky bit), and by their names the extended attributes
//!   `system.posix_acl_access`, `system.nfs4_acl`, `system.richacl`,
//!   `system.cifs_acl`, `security.selinux`, `security.SMACK64` and
//!   `security.capability`; one the old file does not have is taken off the
//!   new one, such as a list its folder hands down. Not carried: `user.*` and
//!   `trusted.*`, which are data, and `security.ima` and `security.evm`, which
//!   are about the old bytes. `access list`: the file is on a file system that
//!   belongs to another system and does not show that system's rights (a drive
//!   of Windows in its Linux subsystem, a mount of a Windows server without
//!   its lists, FUSE without lists).
//! * Windows: `owner`, `access list` (with the flag that it takes nothing from
//!   the folder), `label` (the integrity label, and the attributes and the
//!   policy a domain gives a file), and `encryption`: the old file is encrypted
//!   by the file system and the new one is not. Not carried: the primary group, which
//!   Windows does not ask, and the list for the audit, which only a program
//!   with the right for it can read.
//! * `link`: what is replaced is a link, which has no rights; `unread`: the
//!   rights cannot be read. On macOS and the BSDs it is always `unread`.
//!
//! `Rights::OwnerOnly` makes the file one for its owner alone then: no list and
//! of the mode what the owner had (0600 when that is not known), on Windows a
//! list with the owner alone that takes nothing from the folder. A new file
//! whose name was free (`WriteMode::Create`) is made so at once, with what the
//! mode asked for gives its owner. Where that is not certain (`access list` on
//! Linux, a file with `system.nfs4_acl` or `system.cifs_acl`, macOS, the BSDs) it
//! is `rights-not-kept` too.
//!
//! Writing. `open_write` writes `<name>.connav-part` beside the target and
//! `commit` renames it, so a half-written file never has the real name.
//! When that name would be longer than a name may be (255 bytes on Unix,
//! 255 UTF-16 units on Windows), the part file is called `<start of the
//! name>~<16 random hex digits>.connav-part` and is as long as the target's
//! name at the most; it ends in `.connav-part` all the same, which is how
//! leftovers are found.
//! The part file's name can be guessed, and the folder may be one that
//! others write to, so the name is never trusted:
//!
//! * the part file is created, never opened: a link or a file somebody
//!   planted at the name is not written through (`create_part`);
//! * the writer never removes and never writes over an entry it did not
//!   create. When `<name>.connav-part` is taken by anything (a file, a
//!   folder, a link, a file another program holds open), the part file gets
//!   the random form of the name, `<start of the name>~<16 random hex
//!   digits>.connav-part`; a few random names are tried, then the error is
//!   `busy`. What has the plain name stays: a file of that name may be the
//!   user's own. What a crash left behind stays too, until the user
//!   removes it (the job `parts` finds both forms of the name);
//! * it is for its owner alone while it is written, and gets its rights when
//!   it is whole. On Unix it is made with the mode 0600. On Windows with
//!   `WriteOptions::rights` it is made with such a list; without it the system
//!   makes it with what the folder hands down, which is taken away before the
//!   first byte is written, and put back by `commit`. (Who opens the empty file
//!   in between can read on; the file will be open to the same ones when it is
//!   whole.) A file system without lists, and a server that does not let the
//!   owner set one, have the file as the folder makes it;
//! * owner, mode, times and attributes are set through the open file, not
//!   through the name;
//! * the mark of the web (`WriteOptions::zone`, Windows) is written to the
//!   part file, through its handle, before the file has its name. Where the
//!   file system has no streams (FAT, exFAT, many servers) the file is
//!   written without it, and nobody is asked or told. Where it has them and
//!   the mark cannot be written, `Writer::mark` says so (`no-mark`);
//! * the rename replaces the entry at the target: a link there goes, what
//!   it points to stays as it is. A folder is never replaced, and on
//!   Windows a read-only file is not either (`permission`);
//! * `abort`, and a `commit` that fails, remove the file this writer
//!   created and nothing that took its name since.
//!
//! With `WriteOptions::replaces` (a caller that showed the user the file) the
//! entry at the target is replaced only when it is still the one that was
//! looked at: volume and file id, size, time, for a link its text, and the
//! change time when the caller knows it. It is compared at `open_write`, before
//! anything is written, and by `commit` once more on what is then taken away:
//!
//! * Linux: the part file and the target change their names in one step
//!   (`renameat2` with `RENAME_EXCHANGE`), and what came out under the part
//!   file's name is looked at. When it is the one, it is removed; when not,
//!   the two change back, and the error is `changed`. So nothing that came to
//!   the target in the last moment is lost, and there is always a file at
//!   the name. A kill between the two steps leaves the old file under the
//!   name of the part file. To change names sets the change time, so that one
//!   is compared right before the step and not after it. Where the system or the file system has no such
//!   call (also macOS, the BSDs), the target is looked at right before the
//!   rename: what is put there between the two calls is replaced.
//! * Windows: the target is opened so that nobody else can write, rename or
//!   delete it, compared through that handle, renamed aside through it
//!   (`ops::OLD_SUFFIX`), and deleted through it when the part file has the
//!   name. When the part file cannot take the name, the old file gets it
//!   back; when another program took the name in between that is tried once
//!   more a moment later, and then the old file keeps the other name, which
//!   the error says. A kill between the two renames leaves the old file under
//!   the other name, where the job `parts` finds it. A target that somebody has open to
//!   write is waited for as below, then the error is `busy`.
//!
//! `Append` writes into the file the name stands for, through a link too
//! (by the rules of "Links").
//! When there is no such file, one is created at the name itself, and only
//! created; a link whose target is missing is refused (`not-found`), so no
//! file ever appears at a place the caller did not name. `abort` cuts the
//! file back to the length it had, and removes a file the append created.
//!
//! `Append` takes a regular file and nothing else: a pipe, a socket or a
//! device at the name is `unsupported`, as it is for a reader, and the open
//! never waits for one (`O_NONBLOCK` on Unix); what was opened is looked at
//! through its handle before the first byte is written. A folder is
//! `is-a-directory` on both systems. With `WriteOptions::expect` (a job
//! that asked the user about the file first) the name is opened without
//! following a link and nothing is created; a link at the name, another
//! file, another length or no file is the error `changed`, and nothing is
//! written.
//!
//! One writer for a target. An append takes a lock on the file it writes
//! to (`flock`, `LockFileEx` on a byte no data has), so a second append to
//! the same file, from this or another engine, is `busy` at `open_write`
//! and no `abort` cuts away what another writer committed. A writer that
//! goes through a part file registers its target and its part file (folder
//! and name) for as long as it lives; a second writer of the same target in
//! this process, and a writer whose target is another writer's part file,
//! is `busy` at `open_write`, whatever the length of the name. Writers of
//! two processes are not kept apart that way: the second finds the first
//! one's part file, takes a random name for its own, and the one that
//! commits last wins.
//!
//! Nothing is synced to the disk unless the caller asks (`Writer::sync`):
//! like a copy made by the system's own tools, a file is safe when the
//! system has written it out. After a `sync` the file's bytes are on the
//! medium before it gets its name, and on Unix the folder is synced too
//! when the file has its name (`commit`), so the name survives a power cut
//! as well. On Windows only the file is synced.
//!
//! A commit that replaces a file which another program has open (Windows:
//! access denied or a sharing violation) tries again for two seconds
//! (`RENAME_PATIENCE`), then says so. The caller's `Control` ends that wait
//! at once: the result is `cancelled`, the part file goes, the file that
//! was there stays.
//!
//! Folders. `open_dir` gives a `LocalDir` (`local/dir.rs`): a folder that is
//! held open (a descriptor on Unix, a handle on Windows), in which every
//! entry is named relative to the open folder (`openat` and its family;
//! `NtCreateFile` with a root handle). The writer itself works this way:
//! `open_write` opens the folder the target is in and creates, checks,
//! renames and removes the part file by its name in that folder, so the
//! folder cannot be swapped for another between two of those steps.

use std::collections::hash_map::RandomState;
use std::fs::{self, File};
use std::hash::{BuildHasher, Hasher};
use std::io::{self, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
#[cfg(any(windows, test))]
use std::time::Duration;
#[cfg(windows)]
use std::time::{SystemTime, UNIX_EPOCH};

use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::provider::{
    Attrs, Caps, Control, Dir as _, Entry, Expected, Flow, LinkKind, Provider, Reader, Rights, Space, Stat, Target, Visit, WalkOptions, WriteMode,
    WriteOptions, Writer, BROKEN, CHANGED, DIR, EXEC, HIDDEN, LINK, RIGHTS_NOT_KEPT,
};
#[cfg(any(unix, test))]
use crate::provider::SPECIAL;
use crate::sys::rights::FileRights;
use crate::text::Text;

mod dir;
#[cfg(windows)]
mod follow;
#[cfg(unix)]
mod follow_unix;
#[cfg(unix)]
use follow_unix as follow;

/// Marks a folder as a place that is not on this machine, for a test
/// (`served_folders` in `local/follow.rs`; on Unix a line of the table of
/// mounts, `roots::lines`).
#[cfg(test)]
pub(crate) use follow::mark_away;
#[cfg(test)]
pub(crate) use dir::STAND_INS;

pub use dir::LocalDir;

/// What a half-written file is called: the target's name plus this.
pub const PART_SUFFIX: &str = ".connav-part";

const S_IFMT: u32 = 0o170000;
const S_IFDIR: u32 = 0o040000;
const S_IFREG: u32 = 0o100000;
const S_IFLNK: u32 = 0o120000;

#[derive(Default)]
pub struct LocalProvider;

impl LocalProvider {
    pub fn new() -> LocalProvider {
        LocalProvider
    }

    /// The folder the entry `path` is in, open, and the entry's name. At a
    /// root, which is in no folder, the error is `code`.
    fn folder_of(&self, path: &Text, code: Code) -> Result<(LocalDir, Text)> {
        native(path)?;
        let (folder, name) = split(path).ok_or_else(|| Error::new(code).with_path(path))?;
        let dir = LocalDir::open(&folder, true).map_err(|e| match e.code {
            // (that error names the link)
            Code::Other(_) => e,
            _ => Error { path: Some(path.clone()), ..e },
        })?;
        Ok((dir, name))
    }
}

/// The path a system call gets (see the module text).
pub fn native(path: &Text) -> Result<PathBuf> {
    #[cfg(windows)]
    {
        crate::sys::windows::verbatim(path)
    }
    #[cfg(not(windows))]
    {
        if !path.as_bytes().starts_with(b"/") || path.as_bytes().contains(&0) {
            return Err(Error::new(Code::InvalidName).with_path(path));
        }
        Ok(PathBuf::from(path.to_os()?))
    }
}

fn fail(e: io::Error, path: &Text) -> Error {
    Error::from_io(&e, path)
}

/// The entry of a folder that a name stands for, among the entries the
/// folder gives one by one: the one that has exactly the name. When there
/// is none, the one whose name differs in case only, if there is one such
/// entry and no more: a folder that tells case apart can hold several, and
/// then nothing says which was meant, and none is taken.
#[cfg(windows)]
struct ByName<T> {
    name: Text,
    /// The name in lower case; None for a name that is no text.
    low: Option<String>,
    exact: Option<T>,
    close: Option<T>,
    several: bool,
}

#[cfg(windows)]
impl<T> ByName<T> {
    fn new(name: &Text) -> ByName<T> {
        let low = Some(name.to_string_lossy().to_lowercase()).filter(|low| !low.contains('\u{fffd}'));
        ByName { name: name.clone(), low, exact: None, close: None, several: false }
    }

    /// Takes the entry `item` with the name `its`. False: the search is
    /// over.
    fn take(&mut self, its: &Text, item: T) -> bool {
        if *its == self.name {
            self.exact = Some(item);
            return false;
        }
        if self.low.as_ref().is_some_and(|low| its.to_string_lossy().to_lowercase() == *low) {
            self.several |= self.close.is_some();
            self.close.get_or_insert(item);
        }
        true
    }

    /// The entry. `whole`: every entry was seen, or the exact one. When not,
    /// what comes close is no answer: another such entry, or the exact one,
    /// may be among those that were not seen.
    fn found(self, whole: bool) -> Option<T> {
        self.exact.or(if self.several || !whole { None } else { self.close })
    }
}

/// The entry that `name` stands for, of a folder whose entries `read` hands
/// over one by one until it is told to stop (`ByName`). A read that failed
/// or was cut short gives the entry with exactly the name or none.
#[cfg(windows)]
fn entry_called(name: &Text, read: impl FnOnce(&mut dyn FnMut(crate::sys::windows::FindData) -> bool) -> io::Result<()>) -> Option<crate::sys::windows::FindData> {
    let mut by = ByName::new(name);
    let read = read(&mut |item| {
        let its = item.name.clone();
        by.take(&its, item)
    });
    by.found(read.is_ok())
}

/// The last name of a normalised local path; empty at a root.
fn last_name(path: &Text) -> Text {
    let b = path.as_bytes();
    let sep = if cfg!(windows) { b'\\' } else { b'/' };
    let root = if cfg!(windows) {
        // X:\ or \\server\share
        if b.starts_with(b"\\\\") {
            let mut seps = 0;
            b.iter().enumerate().skip(2).find(|(_, &c)| c == sep && { seps += 1; seps == 2 }).map_or(b.len(), |(i, _)| i + 1)
        } else {
            3.min(b.len())
        }
    } else {
        1.min(b.len())
    };
    if b.len() <= root {
        return Text::new();
    }
    let at = b.iter().rposition(|&c| c == sep).map_or(0, |i| i + 1);
    Text::from_generalized(&b[at.max(root.min(at))..]).unwrap_or_default()
}

#[cfg(windows)]
fn system_time(ns: i128) -> Option<SystemTime> {
    let secs = u64::try_from(ns.unsigned_abs() / 1_000_000_000).ok()?;
    let nanos = (ns.unsigned_abs() % 1_000_000_000) as u32;
    let d = Duration::new(secs, nanos);
    if ns >= 0 {
        UNIX_EPOCH.checked_add(d)
    } else {
        UNIX_EPOCH.checked_sub(d)
    }
}

// ---------------------------------------------------------------------------
// entries
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod entries {
    use super::follow::{self, Leads};
    use super::*;
    use crate::sys::windows::{self as win, filetime_ns, ATTR_DIRECTORY, ATTR_HIDDEN, ATTR_READONLY, ATTR_REPARSE, TAG_SYMLINK};

    /// Error numbers Python reads as "the target is not there" when it
    /// follows a link (`winerror_to_errno` gives ENOENT or ENOTDIR for
    /// them), 1921, a link that cannot be resolved, and 4392, a link that
    /// holds no text (`follow.rs`).
    fn target_is_missing(e: &io::Error) -> bool {
        matches!(e.raw_os_error(), Some(2 | 3 | 15 | 18 | 53 | 67 | 161 | 206 | 267 | 1921 | 4392))
    }

    pub struct Raw {
        pub name: Text,
        pub attrs: u32,
        pub tag: u32,
        pub created: u64,
        pub accessed: u64,
        pub written: u64,
        /// 0: none (a listing, a file system without one).
        pub changed: u64,
        pub size: u64,
        pub links: Option<u32>,
        pub id: Option<(u32, u64)>,
    }

    /// The entry. `leads` answers where a link goes: it is asked with the
    /// name of an entry that is a link, and of no other. None: no link is
    /// followed; `DIR` and never `BROKEN` is then what the link itself says
    /// (a link to a folder is itself marked as a folder).
    pub fn entry_with(raw: Raw, leads: Option<&mut dyn FnMut(&Text) -> io::Result<Leads>>) -> Entry {
        let attrs = raw.attrs;
        let tag = if attrs & ATTR_REPARSE != 0 { raw.tag } else { 0 };
        let symlink = tag == TAG_SYMLINK;
        let link = win::is_name_surrogate(attrs, tag);
        let mut mode = if attrs & ATTR_DIRECTORY != 0 { S_IFDIR | 0o111 } else { S_IFREG };
        mode |= if attrs & ATTR_READONLY != 0 { 0o444 } else { 0o666 };
        if symlink {
            mode = (mode & !S_IFMT) | S_IFLNK;
        }
        let mut isdir = mode & S_IFMT == S_IFDIR;
        let mut flags = 0;
        if link {
            flags |= LINK;
            if let Some(leads) = leads {
                isdir = false;
                match leads(&raw.name) {
                    Ok(Leads::To(end)) => isdir = end.info.attrs & ATTR_DIRECTORY != 0,
                    // not looked at: what the link itself says
                    Ok(Leads::Elsewhere(_) | Leads::Unlooked) => isdir = attrs & ATTR_DIRECTORY != 0,
                    Err(e) => {
                        if target_is_missing(&e) {
                            flags |= BROKEN;
                        }
                    }
                }
            } else {
                isdir = attrs & ATTR_DIRECTORY != 0;
            }
        }
        if isdir {
            flags |= DIR;
        }
        if attrs & ATTR_HIDDEN != 0 {
            flags |= HIDDEN;
        }
        if !link && !isdir {
            let low = raw.name.lower();
            let b = low.as_bytes();
            if [".bat", ".cmd", ".com", ".exe"].iter().any(|x| b.ends_with(x.as_bytes())) {
                flags |= EXEC;
            }
        }
        let stat = Stat {
            size: Some(raw.size),
            mtime_ns: Some(filetime_ns(raw.written)),
            mode: Some(mode),
            nlink: raw.links.map(u64::from),
            ctime_ns: Some(filetime_ns(raw.created)),
            atime_ns: Some(filetime_ns(raw.accessed)),
            attrs,
            // (the volume also where it has no number for the entry)
            dev: raw.id.map(|(v, _)| u64::from(v)),
            ino: raw.id.map(|(_, i)| i).filter(|&i| crate::provider::is_number(i)),
            change_ns: (raw.changed != 0).then(|| filetime_ns(raw.changed)),
            ..Stat::default()
        };
        Entry { name: raw.name, flags, stat: Some(stat) }
    }

    /// An entry of the open folder `dir`; where a link goes is asked of
    /// `way`, which serves this folder alone.
    pub fn from_found_in(d: win::FindData, dir: &File, way: &mut follow::Way) -> Entry {
        entry_with(found(d), Some(&mut |name| way.row(dir, name, win::Want::Facts)))
    }

    /// The entry as it is itself (see `entry_with`).
    pub fn from_found(d: win::FindData) -> Entry {
        entry_with(found(d), None)
    }

    /// `from_found` for a job: with the number of the entry, and the time of
    /// its last change, where numbers stay with the entries (`volume`:
    /// `win::has_file_ids` of the folder).
    pub fn from_found_on(d: win::FindData, volume: Option<u32>) -> Entry {
        let id = volume.map(|volume| (volume, d.index));
        let changed = if id.is_some_and(|(_, index)| crate::provider::is_number(index)) { d.changed } else { 0 };
        entry_with(Raw { id, changed, ..found(d) }, None)
    }

    fn found(d: win::FindData) -> Raw {
        {
            Raw {
                name: d.name,
                attrs: d.attrs,
                tag: d.reparse_tag,
                created: d.created,
                accessed: d.accessed,
                written: d.written,
                changed: 0,
                size: d.size,
                links: None,
                id: None,
            }
        }
    }

    /// The entry as it is itself (see `entry_with`).
    pub fn from_info(name: Text, h: win::HandleInfo) -> Entry {
        entry_with(info(name, h), None)
    }

    /// The entry of a link that was arrived at; where it goes is asked of
    /// `leads`.
    pub fn from_link(name: Text, h: win::HandleInfo, leads: &mut dyn FnMut(&Text) -> io::Result<Leads>) -> Entry {
        entry_with(info(name, h), Some(leads))
    }

    fn info(name: Text, h: win::HandleInfo) -> Raw {
        {
            Raw {
                name,
                attrs: h.attrs,
                tag: h.reparse_tag,
                created: h.created,
                accessed: h.accessed,
                written: h.written,
                changed: h.changed,
                size: h.size,
                links: Some(h.links),
                id: Some((h.volume, h.index)),
            }
        }
    }
}

#[cfg(unix)]
mod entries {
    use super::*;
    use crate::sys::unix::RawStat;
    use std::os::unix::fs::MetadataExt;

    fn target_is_missing(e: &io::Error) -> bool {
        matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP))
    }

    pub fn raw(m: &fs::Metadata) -> RawStat {
        let ns = |s: i64, n: i64| s as i128 * 1_000_000_000 + n as i128;
        RawStat {
            mode: m.mode(),
            size: m.size(),
            uid: m.uid(),
            gid: m.gid(),
            nlink: m.nlink(),
            mtime_ns: ns(m.mtime(), m.mtime_nsec()),
            ctime_ns: ns(m.ctime(), m.ctime_nsec()),
            atime_ns: ns(m.atime(), m.atime_nsec()),
            dev: m.dev(),
            ino: m.ino(),
        }
    }

    /// `meta` is None when the entry's own stat failed; `kind` is then what
    /// the directory itself told: `(is a link, is a folder)`.
    pub fn entry(name: Text, meta: Option<&fs::Metadata>, kind: (bool, bool), full: &Path, followed: bool) -> Entry {
        build(name, meta.map(raw), kind, followed, || fs::metadata(full).map(|m| m.is_dir()))
    }

    /// The same from plain numbers. `target_is_dir` is asked for a link
    /// only: is what it points to a folder?
    pub fn build(
        name: Text,
        st: Option<RawStat>,
        kind: (bool, bool),
        followed: bool,
        target_is_dir: impl FnOnce() -> io::Result<bool>,
    ) -> Entry {
        let hidden = name.as_bytes().starts_with(b".");
        let (mut link, mut isdir) = kind;
        if let Some(m) = &st {
            link = !followed && m.mode & S_IFMT == S_IFLNK;
            isdir = m.mode & S_IFMT == S_IFDIR;
        }
        let mut flags = 0;
        if link {
            flags |= LINK;
            isdir = false;
            match target_is_dir() {
                Ok(dir) => isdir = dir,
                Err(e) => {
                    if target_is_missing(&e) {
                        flags |= BROKEN;
                    }
                }
            }
        }
        if isdir {
            flags |= DIR;
        }
        if hidden {
            flags |= HIDDEN;
        }
        let Some(m) = st else {
            return Entry { name, flags, stat: None };
        };
        if !link && !isdir {
            if m.mode & S_IFMT != S_IFREG {
                flags |= SPECIAL;
            }
            if m.mode & 0o111 != 0 {
                flags |= EXEC;
            }
        }
        let stat = Stat {
            size: Some(m.size),
            mtime_ns: Some(m.mtime_ns),
            mode: Some(m.mode),
            uid: Some(m.uid),
            gid: Some(m.gid),
            nlink: Some(m.nlink),
            ctime_ns: Some(m.ctime_ns),
            atime_ns: Some(m.atime_ns),
            attrs: 0,
            dev: Some(m.dev),
            ino: Some(m.ino),
            change_ns: Some(m.ctime_ns),
            ..Stat::default()
        };
        Entry { name, flags, stat: Some(stat) }
    }
}

// ---------------------------------------------------------------------------
// readers
// ---------------------------------------------------------------------------

/// The error for a thing that is there and cannot be read as a file.
fn not_a_file(path: &Text) -> Error {
    Error::new(Code::Unsupported).with_path(path).with_detail("not a regular file")
}

/// Reads at `offset` until `buf` is full or the file ends.
fn read_full_at(file: &File, mut offset: u64, buf: &mut [u8]) -> io::Result<usize> {
    let mut done = 0;
    while done < buf.len() {
        #[cfg(unix)]
        let got = std::os::unix::fs::FileExt::read_at(file, &mut buf[done..], offset);
        #[cfg(windows)]
        let got = std::os::windows::fs::FileExt::seek_read(file, &mut buf[done..], offset);
        match got {
            Ok(0) => break,
            Ok(n) => {
                done += n;
                offset += n as u64;
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            // Windows reports a read at or after the end as an error
            Err(e) if e.raw_os_error() == Some(38) && cfg!(windows) => break,
            Err(e) => return Err(e),
        }
    }
    Ok(done)
}

/// The most `real_len` reads to find the end of a file that states no length.
const LEN_PROBE_MAX: u64 = 64 << 20;

/// The length of an open regular file. On Unix a file may state 0 bytes
/// and have bytes all the same (the files of `/proc`): there the end is
/// where a read says so, and the file is read once to learn it (up to
/// `LEN_PROBE_MAX`). A reader built on this number shows such a file; a
/// copy reads to the end of the file whatever the number says.
fn real_len(file: &File, stated: u64) -> u64 {
    if cfg!(unix) && stated == 0 {
        let mut buf = vec![0u8; 16 << 10];
        let mut at = 0u64;
        while at < LEN_PROBE_MAX {
            match read_full_at(file, at, &mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => at += n as u64,
            }
        }
        return at;
    }
    stated
}

/// Keeps the file open: for a job that reads it once.
struct HeldReader {
    file: File,
    size: u64,
    path: Text,
}

/// The facts of the open file, as an entry of a listing has them.
fn stat_of(file: &File) -> Option<Stat> {
    #[cfg(windows)]
    let entry = entries::from_info(Text::new(), crate::sys::windows::file_info(file).ok()?);
    #[cfg(unix)]
    let entry = entries::entry(Text::new(), Some(&file.metadata().ok()?), (false, false), Path::new(""), true);
    // (a test can say that the file is on another device)
    #[cfg(all(test, unix))]
    let entry = Entry { stat: entry.stat.map(|st| Stat { dev: crate::sys::unix::device_of(file), ..st }), ..entry };
    entry.stat
}

/// The error for a link that is not passed because it leads away from this
/// machine: the link and its text. `unsupported` for a junction on another
/// machine, which no pair lets pass.
fn network_link(link: Text, refused: follow::Refused) -> Error {
    let code = if refused.reason == crate::provider::reason::JUNCTION { Code::Unsupported } else { Code::Other(crate::provider::NETWORK_LINK) };
    Error::new(code).with_path(&link).with_link(refused.text).with_detail(refused.why).with_reason(refused.reason)
}

/// The path of a link as an error names it.
fn shown(link: &Path) -> Text {
    #[cfg(windows)]
    {
        follow::plain_text(link)
    }
    #[cfg(unix)]
    {
        Text::from_os(link.as_os_str())
    }
}

/// The folder `path` is in and its last name; None at a root.
fn split(path: &Text) -> Option<(Text, Text)> {
    let name = last_name(path);
    let folder = Text::from_generalized(&path.as_bytes()[..path.len() - name.len()]).unwrap_or_default();
    (!name.is_empty()).then_some((folder, name))
}

/// The entry at the end of `path` for a call of the engine itself (see
/// "Links" in the module text): opened for `want`, with nothing followed by
/// the system on the way. `follow`: through a link at the last name too.
#[cfg(windows)]
fn arrive(path: &Text, want: crate::sys::windows::Want, follow: bool, way: &mut follow::Way) -> Result<follow::Arrived> {
    let full = native(path)?;
    let _quiet = crate::sys::windows::ErrorMode::quiet();
    match way.arrive(&full, want, follow).map_err(|e| fail(e, path))? {
        follow::Arrival::At(end) => Ok(end),
        follow::Arrival::Elsewhere(refused) => Err(network_link(shown(&refused.link), refused)),
    }
}

/// The entry at the end of `path` for a call of the engine itself (see
/// "Links" in the module text). `follow`: through a link at the last name
/// too.
#[cfg(unix)]
fn arrive(path: &Text, follow: bool, way: &mut follow::Way) -> Result<follow::End> {
    let full = native(path)?;
    match way.arrive(&full, follow).map_err(|e| fail(e, path))? {
        follow::Leads::To(end) => Ok(end),
        follow::Leads::Elsewhere(refused) => Err(network_link(shown(&refused.link), refused)),
        follow::Leads::Unlooked => Err(fail(io::Error::from_raw_os_error(libc::ELOOP), path)),
    }
}

/// Which local paths are on another machine, by their texts and the tables
/// of this machine (drive letters, mounts), for a caller that must not look
/// at such a place. Nothing is asked of any of them, so a link on the way is
/// not seen: that is the business of the `_checked` calls.
pub struct Away {
    way: follow::Way,
}

impl Away {
    /// The tables are read when the first path needs them, and once.
    #[allow(clippy::new_without_default)]
    pub fn new() -> Away {
        Away { way: follow::Way::new() }
    }

    /// Is the place `path` (normalised) not on this machine? Also true for
    /// a form of which that is not known (a device).
    pub fn holds(&mut self, path: &Text) -> bool {
        self.why(path).is_some()
    }

    /// Why it counts as one of another machine (`provider::reason`), if it
    /// does.
    pub fn why(&mut self, path: &Text) -> Option<&'static str> {
        native(path).map_or(Some(crate::provider::reason::UNKNOWN), |full| self.way.why_away(&full))
    }
}

/// Why the first link on the way to `path` (one at its end counts) that leads
/// away from this machine does so (`provider::reason`), if there is one. Goes
/// the way as every call does, by the links that stay on this machine, so the
/// disks of this machine are asked and nobody else. For a path of which the
/// tables say that it is on this machine (`Away::why`).
///
/// None: the way ends on this machine. Either something is there, or the walk
/// was in a folder of this machine (or at a file) and nothing of the next name
/// is there (`not-found`, `not-a-directory`). With any other error it is not
/// known where the way leads: `unknown`. The bound of the walk is one of
/// those (`loop`): it is narrower than the system's, which may go on and end
/// on another machine. So is a folder that may not be looked into.
pub(crate) fn why_led_away(path: &Text) -> Option<&'static str> {
    // (a file that nobody may open is found in the listing of its folder)
    match LocalProvider.stat_checked(path, true, &Allowed::none(), &Control::new()) {
        Ok(_) => None,
        Err(e) if e.leads_away() => Some(e.reason.unwrap_or(crate::provider::reason::UNKNOWN)),
        Err(e) if matches!(e.code, Code::NotFound | Code::NotADirectory) => None,
        Err(_) => Some(crate::provider::reason::UNKNOWN),
    }
}

/// Opens the file at the end of `path` to read it: arrived at as `arrive`
/// does, and a regular file.
fn open_arrived(path: &Text, away: &Allowed) -> Result<(File, u64)> {
    #[cfg(windows)]
    {
        use crate::sys::windows as win;
        let end = arrive(path, win::Want::Bytes, true, &mut follow::Way::with(away))?;
        if end.info.attrs & win::ATTR_DIRECTORY != 0 {
            return Err(Error::new(Code::IsADirectory).with_path(path));
        }
        if !win::is_disk_file(&end.file) {
            return Err(not_a_file(path));
        }
        Ok((end.file, end.info.size))
    }
    #[cfg(unix)]
    {
        let end = arrive(path, true, &mut follow::Way::with(away))?;
        // what the name leads to, before it is opened: opening a device can
        // do something. The look after the open is the one that counts.
        match end.st.mode & S_IFMT {
            S_IFREG => {}
            S_IFDIR => return Err(Error::new(Code::IsADirectory).with_path(path)),
            _ => return Err(not_a_file(path)),
        }
        let file = end.open_file(libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOCTTY).map_err(|e| fail(e, path))?;
        let meta = file.metadata().map_err(|e| fail(e, path))?;
        if !meta.is_file() {
            return Err(not_a_file(path));
        }
        let len = real_len(&file, meta.len());
        Ok((file, len))
    }
}

/// Hands the entries of the open folder to `sink` (`Provider::list`). Where
/// the links among them lead is asked by the rules of the `follow` file,
/// within one bound for the whole folder.
#[cfg(windows)]
fn list_open(open: &File, way: &mut follow::Way, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
    use crate::sys::windows as win;
    let mut failed = None;
    let read = win::read_dir_handle_each(open, &|| ctl.is_cancelled(), &mut |item| {
        let done = ctl.check().and_then(|()| sink(entries::from_found_in(item, open, way)));
        failed = done.err();
        failed.is_none()
    });
    match failed {
        Some(e) => Err(e),
        None => read.map_err(|e| ctl.or(|| fail(e, path))),
    }
}

/// Hands the entries of the open folder to `sink` (`Provider::list`). `here`:
/// the true path of the folder; where the links among the entries lead is
/// asked by the rules of `follow_unix.rs`, within one bound for the whole
/// folder.
#[cfg(unix)]
fn list_open(open: &crate::sys::unix::DirFd, here: &Path, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
    let mut way = follow::Way::for_rows();
    for (name, kind) in open.names_until(&|| ctl.is_cancelled()).map_err(|e| ctl.or(|| fail(e, path)))? {
        ctl.check()?;
        // everything is asked of the folder that is open, by name
        let st = open.stat(&name, false).ok();
        let entry = entries::build(Text::from_os(&name), st, kind.unwrap_or((false, false)), false, || {
            // not looked at: a link of no kind, and not a broken one
            way.row_is_dir(open, Some(here), &name)?.ok_or_else(|| io::Error::from_raw_os_error(libc::EXDEV))
        });
        sink(entry)?;
    }
    Ok(())
}

impl Reader for HeldReader {
    fn size(&self) -> Option<u64> {
        Some(self.size)
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        read_full_at(&self.file, offset, buf).map_err(|e| fail(e, &self.path))
    }

    fn stat(&self) -> Option<Stat> {
        stat_of(&self.file)
    }

    #[cfg(unix)]
    fn mount_id(&self) -> Option<u64> {
        crate::sys::unix::mount_id(&self.file)
    }

    #[cfg(windows)]
    fn origin(&self) -> crate::provider::Origin {
        crate::provider::Origin { zone: crate::sys::windows::read_zone(&self.file).map(Into::into), held: 0 }
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        let stated = self.file.metadata().map_err(|e| fail(e, &self.path))?.len();
        self.size = real_len(&self.file, stated);
        Ok(Some(self.size))
    }
}

/// Opens the file for each read: for a viewer (see the module text).
struct ViewReader {
    size: u64,
    path: Text,
    /// The links that may be passed, at every open anew.
    away: Allowed,
    /// The facts of the file that was open last, through its handle.
    facts: Option<Stat>,
}

impl ViewReader {
    fn open(path: &Text, away: &Allowed) -> Result<ViewReader> {
        let (file, size) = open_arrived(path, away)?;
        Ok(ViewReader { size, path: path.clone(), away: away.clone(), facts: stat_of(&file) })
    }
}

impl Reader for ViewReader {
    fn size(&self) -> Option<u64> {
        Some(self.size)
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        self.facts = None;
        // the name may stand for something else by now
        let (file, _) = open_arrived(&self.path, &self.away)?;
        let done = read_full_at(&file, offset, buf).map_err(|e| fail(e, &self.path));
        // (after the read: what was written before it shows)
        self.facts = stat_of(&file);
        done
    }

    fn stat(&self) -> Option<Stat> {
        self.facts.clone()
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        *self = ViewReader::open(&self.path, &self.away)?;
        Ok(Some(self.size))
    }
}

// ---------------------------------------------------------------------------
// the writer
// ---------------------------------------------------------------------------

/// How long a rename that replaces tries again when Windows refuses it
/// because something else has the target open for a moment (a virus scanner
/// on a file that was just written; see the phase 8 note in the plan).
#[cfg(windows)]
const RENAME_PATIENCE: Duration = Duration::from_secs(2);

/// How long an old file whose name was taken waits before it is given the
/// name once more.
#[cfg(windows)]
const BACK_AGAIN: Duration = Duration::from_millis(200);

/// How many random names `create_part` tries after the plain one.
const PART_TRIES: usize = 8;

/// Creates the part file for the target `name` in the open folder `dir`,
/// and only creates it: an entry that is at a name is never opened, never
/// removed and never written over, and a link there is never followed (see
/// `DirFd::create_private` and `sys::windows::create_private_at`). Gives
/// the file and the name it got.
///
/// The first name tried is `part_name(name)`. When that name is taken, by
/// a file, a folder, a link, a file another program holds open, or by
/// another writer of this process, the part file gets a random name
/// (`random_part_name`). What has the plain name stays as it is: it may be
/// what an earlier run left behind, and it may as well be a file of the
/// user's that happens to be called so. After `PART_TRIES` random names
/// that were all taken the error is `busy`, with the last name tried.
fn create_part(dir: &LocalDir, name: &Text, claim: &mut Claim, alone: bool) -> Result<(File, Text)> {
    let mut candidate = part_name(name);
    let mut errno = 0;
    for attempt in 0..=PART_TRIES {
        if claim.also(&candidate) {
            let e = match dir.create_private(&candidate, alone) {
                Ok(file) => return Ok((file, candidate)),
                Err(e) => e,
            };
            claim.give_back(&candidate);
            // Is the name taken, or can nothing be created in this folder?
            // Windows answers "access denied" or "sharing violation" for a
            // name whose file is being deleted while somebody has it open;
            // that reading gets one more name, and no more than one.
            let held_open = cfg!(windows) && attempt == 0 && matches!(e.raw_os_error(), Some(5 | 32));
            if !(e.kind() == io::ErrorKind::AlreadyExists || dir.exists(&candidate) || held_open) {
                return Err(fail(e, &dir.child_text(&candidate)));
            }
            errno = e.raw_os_error().unwrap_or(0);
        }
        candidate = random_part_name(name);
    }
    Err(Error::new(Code::Busy)
        .with_path(&dir.child_text(&candidate))
        .with_errno(errno)
        .with_detail("no free name for the part file"))
}

/// Device and inode: what a file is, whatever it is called.
#[cfg(unix)]
fn identity(meta: &fs::Metadata) -> (u64, u64) {
    use std::os::unix::fs::MetadataExt;
    (meta.dev(), meta.ino())
}

struct LocalWriter {
    file: Option<File>,
    /// The folder the target is in, held open: every name below is a name
    /// in this folder.
    dir: LocalDir,
    /// Where the bytes go: the part file, or the target itself for `Append`.
    writing: Text,
    /// The path of the part file, for an error that is about it.
    #[cfg_attr(windows, allow(dead_code))]
    part: Text,
    /// The name of the target.
    target: Text,
    /// Keeps other writers of this process from the target (see `WRITING`).
    _claim: Option<Claim>,
    path: Text,
    mode: WriteMode,
    /// See `WriteOptions::replaces`.
    replaces: Option<Target>,
    /// See `WriteOptions::rights`.
    rights: Option<Rights>,
    /// What rights the target had when they were read for the new file.
    old_rights: Option<FileRights>,
    /// The new file has all of them.
    #[cfg(windows)]
    has_them: bool,
    /// What `commit_and_tell` says.
    #[cfg(windows)]
    told: Option<Error>,
    /// What the part file had from its folder, and gets back when it is
    /// whole (module text, "Writing").
    #[cfg(windows)]
    from_folder: Option<FileRights>,
    /// The target's length before an `Append`.
    start_len: u64,
    /// An `Append` that found no file and created one.
    created: bool,
    /// What the part file was when this writer created it.
    #[cfg(unix)]
    id: (u64, u64),
    /// The mode of the result when `commit` gets none, before the umask.
    #[cfg(unix)]
    unix_mode: u32,
    /// `sync` was asked for: the folder is synced too when the file has
    /// its name.
    #[cfg(unix)]
    synced: bool,
    /// The caller's stop flag: ends the wait of `commit` for a target that
    /// another program holds.
    #[cfg(windows)]
    ctl: Control,
    #[cfg(windows)]
    zone: Option<crate::provider::Zone>,
    finished: bool,
}

/// The longest name an entry may have, in the units the system counts:
/// bytes on Unix, UTF-16 units on Windows.
const NAME_MAX: usize = 255;

/// The random hex digits in the part name of a long name.
const PART_RANDOM: usize = 16;

/// What one character of a name costs of `NAME_MAX`.
fn name_units(c: u32) -> usize {
    if cfg!(windows) {
        if c > 0xFFFF {
            2
        } else {
            1
        }
    } else if (0xDC80..=0xDCFF).contains(&c) {
        1 // a byte that is no UTF-8, kept as a lone surrogate (`Text::from_os`)
    } else {
        match c {
            0..=0x7F => 1,
            0x80..=0x7FF => 2,
            0x800..=0xFFFF => 3,
            _ => 4,
        }
    }
}

/// The name of the part file of the target called `name` (see "Writing" in
/// the module text).
fn part_name(name: &Text) -> Text {
    let units: usize = name.chars().map(name_units).sum();
    if units + PART_SUFFIX.len() > NAME_MAX {
        return random_part_name(name);
    }
    let mut out = name.clone();
    out.push_str(PART_SUFFIX);
    out
}

/// A part file's name of the random form: `<start of the name>~<16 random
/// hex digits>.connav-part`. For a name that is too long for the plain form
/// it is as long as the target's own name at the most (the file system
/// takes that, whatever its limit is); for any other name it holds as much
/// of the name as `NAME_MAX` leaves room for.
fn random_part_name(name: &Text) -> Text {
    let units: usize = name.chars().map(name_units).sum();
    let tail = PART_SUFFIX.len() + PART_RANDOM + 1;
    let room = if units + PART_SUFFIX.len() > NAME_MAX { units.saturating_sub(tail) } else { units.min(NAME_MAX - tail) };
    // whole characters only
    let mut used = 0;
    let mut out = Text::from_code_points(name.chars().take_while(|&c| {
        used += name_units(c);
        used <= room
    }));
    // the keys of a `RandomState` come from the system's random numbers
    let random = RandomState::new().build_hasher().finish();
    out.push_str(&format!("~{random:016x}"));
    out.push_str(PART_SUFFIX);
    out
}

/// Opens the file an `Append` writes to, the entry `name` of `dir`; true
/// when it was created here (see the module text). What is opened is a
/// regular file: the look that counts is the one at the open handle. The
/// file is locked for this writer.
fn open_for_append(dir: &LocalDir, name: &Text, unix_mode: u32, path: &Text, expect: Option<Expected>) -> Result<(File, bool)> {
    let changed = |why: &str| Error::new(Code::Other(CHANGED)).with_path(path).with_detail(why);
    let locked = |file: File, created: bool| -> Result<(File, bool)> {
        match dir::lock_exclusive(&file) {
            Ok(true) => Ok((file, created)),
            Ok(false) => Err(Error::new(Code::Busy).with_path(path).with_detail("another writer appends to the file")),
            Err(e) => Err(fail(e, path)),
        }
    };
    // with an expectation the name itself is opened, never a link's target
    let follow = expect.is_none();
    let mut last = None;
    for _ in 0..2 {
        // what the name leads to, before it is opened: opening a device can
        // do something, and a pipe has no place to append to
        let before = dir.kind_of(name, follow)?;
        match before {
            Some(dir::Kind::Other) => return Err(not_a_file(path)),
            Some(dir::Kind::Link) => return Err(changed("a link has the name")),
            // the same code on both systems, whatever the open would say
            Some(dir::Kind::Folder) => return Err(Error::new(Code::IsADirectory).with_path(path)),
            _ => {}
        }
        match dir.open_to_append(name, follow)? {
            Ok(file) => {
                let meta = file.metadata().map_err(|e| fail(e, path))?;
                if meta.is_dir() {
                    return Err(Error::new(Code::IsADirectory).with_path(path));
                }
                if !meta.is_file() || !dir::is_disk_file(&file) {
                    return Err(not_a_file(path));
                }
                if let Some(want) = expect {
                    if want.identity.is_some() && dir::identity_of_file(&file) != want.identity {
                        return Err(changed("another file has the name"));
                    }
                    if meta.len() != want.len {
                        return Err(changed("the file has another length"));
                    }
                    if want.mtime_ns.is_some() && stat_of(&file).and_then(|st| st.mtime_ns) != want.mtime_ns {
                        return Err(changed("the file was written to"));
                    }
                }
                return locked(file, false);
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) if dir::is_link_error(&e) => return Err(changed("a link has the name")),
            Err(e) => return Err(fail(e, path)),
        }
        if expect.is_some() {
            return Err(changed("the file is gone"));
        }
        // no such file. Something at the name itself is a link to nothing:
        // creating its target would put a file where nobody asked for one
        if dir.exists(name) {
            return Err(Error::new(Code::NotFound).with_path(path).with_detail("a link to a file that is not there"));
        }
        // a new file at the name itself, created and never opened: a link
        // that appears at this moment is not followed either
        match dir.create_new(name, unix_mode) {
            Ok(file) => return locked(file, true),
            // somebody made it just now: append to that
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => last = Some(e),
            Err(e) => return Err(fail(e, path)),
        }
    }
    Err(match last {
        Some(e) => fail(e, path),
        None => Error::new(Code::Busy).with_path(path),
    })
}

/// The names that writers of this process have for themselves while they
/// write through a part file: the target and the part file. What the folder
/// is, and the name (folded where names are blind to case).
static WRITING: std::sync::Mutex<Vec<((u64, u64), Text)>> = std::sync::Mutex::new(Vec::new());

/// The names one writer has registered in `WRITING` until this goes.
struct Claim {
    /// None: the folder cannot say what it is, and nothing is registered.
    folder: Option<(u64, u64)>,
    names: Vec<Text>,
}

impl Claim {
    fn folded(name: &Text) -> Text {
        if cfg!(windows) {
            name.lower()
        } else {
            name.clone()
        }
    }

    /// None: another writer of this process has the target, as its own
    /// target or as its part file.
    fn take(dir: &LocalDir, name: &Text) -> Option<Claim> {
        use crate::provider::Dir;
        let mut claim = Claim { folder: dir.identity(), names: Vec::new() };
        claim.also(name).then_some(claim)
    }

    /// Takes one more name; false when another writer has it.
    fn also(&mut self, name: &Text) -> bool {
        let Some(folder) = self.folder else { return true };
        let key = (folder, Claim::folded(name));
        let mut held = crate::events::lock(&WRITING);
        if held.contains(&key) {
            return false;
        }
        self.names.push(key.1.clone());
        held.push(key);
        true
    }

    /// Gives a name back that `also` took.
    fn give_back(&mut self, name: &Text) {
        let Some(folder) = self.folder else { return };
        let key = (folder, Claim::folded(name));
        let mut held = crate::events::lock(&WRITING);
        if let Some(at) = held.iter().position(|k| *k == key) {
            held.swap_remove(at);
        }
        self.names.retain(|n| *n != key.1);
    }
}

impl Drop for Claim {
    fn drop(&mut self) {
        let Some(folder) = self.folder else { return };
        let mut held = crate::events::lock(&WRITING);
        for name in self.names.drain(..) {
            if let Some(at) = held.iter().position(|k| k.0 == folder && k.1 == name) {
                held.swap_remove(at);
            }
        }
    }
}

/// Is what is at the target, `now`, the entry `want` that was looked at? The
/// error is `changed`, or the one of the look.
fn still_there(now: io::Result<Target>, want: &Target, path: &Text) -> Result<()> {
    let why = match now {
        Ok(now) if want.is_still(&now) => return Ok(()),
        Ok(now) if now.link != want.link => "the name is another link, or is a link no more, or is one now",
        Ok(now) if now.id() != want.id() => "another file has the name",
        Ok(now) if (now.size, now.mtime_ns) != (want.size, want.mtime_ns) => "the file was written to",
        Ok(_) => "the file was written to, or its rights or its names were changed",
        Err(e) if e.kind() == io::ErrorKind::NotFound => "the file is gone",
        Err(e) => return Err(fail(e, path)),
    };
    Err(Error::new(Code::Other(CHANGED)).with_path(path).with_detail(why))
}

/// The writer for the entry `name` of the open folder `dir`; `path` is the
/// target's path, for messages.
fn write_in(dir: LocalDir, name: &Text, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
    #[cfg(unix)]
    let _ = ctl;
    let unix_mode = options.unix_mode.unwrap_or(0o666) & 0o777;
    let mut claim = None;
    let (file, writing, start_len, created) = match options.mode {
        WriteMode::Append => {
            let (mut file, created) = open_for_append(&dir, name, unix_mode, path, options.expect)?;
            // not the system's append mode: `abort` must be able to cut
            // the file back, which Windows refuses to an append handle
            let len = file.seek(SeekFrom::End(0)).map_err(|e| fail(e, path))?;
            (file, name.clone(), len, created)
        }
        mode => {
            // asked first: a name that is another writer's part file is
            // `busy`, not a file that is there and could be written over
            let Some(mut taken) = Claim::take(&dir, name) else {
                return Err(Error::new(Code::Busy).with_path(path).with_detail("another writer of this process writes the file"));
            };
            if mode == WriteMode::Create && !options.in_place_of_folder && dir.exists(name) {
                return Err(Error::new(Code::Exists).with_path(path));
            }
            if let Some(want) = &options.replaces {
                still_there(dir.target(name), want, path)?;
            }
            let alone = options.rights.is_some();
            let (file, part_name) = match create_part(&dir, name, &mut taken, alone) {
                // is it the file or its rights that cannot be made here?
                #[cfg(windows)]
                Err(e) if alone && matches!(e.code, Code::Permission | Code::Other(crate::provider::NO_PRIVILEGE)) => {
                    let (file, _) = create_part(&dir, name, &mut taken, false)?;
                    crate::sys::windows::delete_handle(&file).map_err(|e| fail(e, path))?;
                    return Err(not_kept(path, "access list"));
                }
                made => made?,
            };
            claim = Some(taken);
            (file, part_name, 0, false)
        }
    };
    let part = dir.child_text(&writing);
    // (before the first byte)
    #[cfg(windows)]
    let from_folder = if options.mode == WriteMode::Append || options.rights.is_some() { None } else { FileRights::put_away(&file) };
    #[cfg(unix)]
    let id = match file.metadata() {
        Ok(meta) => identity(&meta),
        Err(e) => return Err(fail(e, path)),
    };
    Ok(Box::new(LocalWriter {
        file: Some(file),
        dir,
        writing,
        part,
        target: name.clone(),
        path: path.clone(),
        mode: options.mode,
        replaces: options.replaces.clone(),
        rights: options.rights,
        old_rights: None,
        #[cfg(windows)]
        has_them: false,
        #[cfg(windows)]
        told: None,
        #[cfg(windows)]
        from_folder,
        start_len,
        created,
        #[cfg(unix)]
        id,
        #[cfg(unix)]
        unix_mode,
        #[cfg(unix)]
        synced: false,
        #[cfg(windows)]
        ctl: ctl.clone(),
        #[cfg(windows)]
        zone: options.zone.clone(),
        finished: false,
        _claim: claim,
    }))
}

fn not_kept(path: &Text, what: &str) -> Error {
    Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_path(path).with_detail(what)
}

fn rights_changed(path: &Text) -> Error {
    Error::new(Code::Other(CHANGED)).with_path(path).with_detail("its rights were changed")
}

// POSIX has no rename and no unlink through a descriptor. Everything up to
// the rename goes through the descriptor; the rename and the removal go by
// the name in the open folder, after a look whether the name is still the
// file this writer made. Between that look and the call another program
// with write access to the folder can still swap the name: it then loses
// its own file, or gets it renamed to the target, and nothing outside the
// folder is touched.
#[cfg(unix)]
impl LocalWriter {
    /// The part file takes the place of the target when that is still `want`
    /// (module text, "Writing").
    fn replace_only(&mut self, want: &Target) -> Result<()> {
        let path = self.path.clone();
        still_there(self.dir.target(&self.target), want, &path)?;
        #[cfg(test)]
        tests::seam("before", &path);
        match self.dir.exchange(&self.writing, &self.target) {
            Ok(()) => {}
            Err(e) if matches!(e.raw_os_error(), Some(libc::ENOSYS | libc::EINVAL | libc::ENOTSUP)) => {
                still_there(self.dir.target(&self.target), want, &path)?;
                self.rights_are_the_same(&self.target)?;
                return self.dir.rename_within(&self.writing, &self.target, true).map_err(|e| fail(e, &path));
            }
            Err(e) if e.raw_os_error() == Some(libc::ENOENT) => return still_there(Err(e), want, &path),
            Err(e) => return Err(fail(e, &path)),
        }
        #[cfg(test)]
        tests::seam("after", &path);
        // (the step itself set the change time)
        let want = &Target { change_ns: None, ..want.clone() };
        if let Err(e) = still_there(self.dir.target(&self.writing), want, &path).and_then(|()| self.rights_are_the_same(&self.writing)) {
            // (this file is at the name now, and goes back to its own)
            return Err(match self.dir.exchange(&self.writing, &self.target) {
                Ok(()) => e,
                Err(back) => fail(back, &self.part).with_detail("what had the name of the target is kept under this name"),
            });
        }
        // the new file is in its place; the old one goes, or gets its name back
        self.dir.unlink(&self.writing).map_err(|e| {
            let _ = self.dir.exchange(&self.writing, &self.target);
            fail(e, &path)
        })
    }

    /// Has the old file, now called `name`, the rights that were read?
    fn rights_are_the_same(&self, name: &Text) -> Result<()> {
        match &self.old_rights {
            Some(old) if !self.dir.rights(name).is_ok_and(|now| now == *old) => Err(rights_changed(&self.path)),
            _ => Ok(()),
        }
    }

    fn still_ours(&self) -> bool {
        self.dir.identity_of(&self.writing) == Some(self.id)
    }

    fn undo(&mut self) {
        if self.finished {
            return;
        }
        self.finished = true;
        let file = self.file.take();
        if self.mode == WriteMode::Append && !self.created {
            if let Some(f) = file {
                let _ = f.set_len(self.start_len);
            }
            return;
        }
        drop(file);
        if self.still_ours() {
            // removes the entry: were it a link by now, the link would go
            let _ = self.dir.unlink(&self.writing);
        }
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        use crate::sys::unix;
        let path = self.path.clone();
        let io = |e: io::Error| fail(e, &path);
        let part = self.mode != WriteMode::Append;
        {
            let Some(file) = self.file.as_ref() else {
                return Err(Error::new(Code::Closed).with_path(&path));
            };
            let kept = self.rights.is_some();
            // the owner first: a change of owner clears the set-id bits
            if !kept && (attrs.uid.is_some() || attrs.gid.is_some()) {
                unix::fchown(file, attrs.uid, attrs.gid).map_err(io)?;
            }
            match attrs.mode {
                _ if kept => {}
                Some(mode) => unix::fchmod(file, mode).map_err(io)?,
                // private until here; now what a new file would have got
                None if part => unix::fchmod(file, self.unix_mode & !unix::umask()).map_err(io)?,
                None => {}
            }
            if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() {
                unix::futimens(file, attrs.atime_ns, attrs.mtime_ns).map_err(io)?;
            }
        }
        if !part {
            self.file = None;
            return Ok(());
        }
        self.file = None;
        if !self.still_ours() {
            return Err(Error::new(Code::Busy)
                .with_path(&self.part)
                .with_detail("the part file was replaced by another program while it was written"));
        }
        match self.replaces.take() {
            Some(want) => self.replace_only(&want)?,
            None => self.dir.rename_within(&self.writing, &self.target, self.mode == WriteMode::Replace).map_err(io)?,
        }
        if self.synced {
            // the bytes are on the medium; now the name is too (fsync(2):
            // "calling fsync() does not necessarily ensure that the entry
            // in the directory containing the file has also reached disk.
            // For that an explicit fsync() on a file descriptor for the
            // directory is also needed"). A file system that syncs no
            // folder says EINVAL: it has nothing to do.
            match self.dir.sync_folder() {
                Ok(()) => {}
                Err(e) if matches!(e.raw_os_error(), Some(libc::EINVAL | libc::ENOTSUP)) => {}
                Err(e) => return Err(io(e)),
            }
        }
        Ok(())
    }
}

// On Windows the part file is renamed and deleted through its handle, and
// while the handle is open nobody else can write, rename or delete the
// file: what gets the target's name, or is removed, is the file this
// writer created.
#[cfg(windows)]
impl LocalWriter {
    /// The part file `file` takes the place of the target when that is still
    /// `want` (module text, "Writing"). `Some`: it did, but not with the rights
    /// the old file had at the end.
    fn replace_only(&self, file: &File, want: &Target) -> Result<Option<Error>> {
        use crate::sys::windows as win;
        let io = |e: io::Error| fail(e, &self.path);
        let began = std::time::Instant::now();
        let (old, now) = loop {
            match self.dir.hold(&self.target, self.old_rights.is_some()) {
                Err(e) if matches!(e.raw_os_error(), Some(5 | 32)) && began.elapsed() < RENAME_PATIENCE => {
                    self.ctl.check()?;
                    self.ctl.rest(Duration::from_millis(50));
                }
                Err(e) => return still_there(Err(e), want, &self.path).map(|()| None),
                Ok(held) => break held,
            }
        };
        still_there(Ok(now), want, &self.path)?;
        // Nobody else can write to it, rename it or delete it from here on.
        // Its rights anybody can change who may: they are read before each
        // step that cannot be taken back.
        let same_rights = || match &self.old_rights {
            Some(was) if !FileRights::of(&old).is_ok_and(|now| now == *was) => Err(rights_changed(&self.path)),
            _ => Ok(()),
        };
        same_rights()?;
        let aside = crate::ops::beside(&self.target, crate::ops::OLD_SUFFIX);
        self.dir.rename_open(&old, &aside, false).map_err(io)?;
        #[cfg(test)]
        tests::seam("before", &self.path);
        let come = |e: io::Error| {
            if e.kind() == io::ErrorKind::AlreadyExists {
                return Error::new(Code::Other(CHANGED)).with_path(&self.path).with_detail("another file has the name");
            }
            io(e)
        };
        let done = same_rights().and_then(|()| self.dir.rename_open(file, &self.target, false).map_err(come)).and_then(|()| {
            #[cfg(test)]
            tests::seam("after", &self.path);
            let gone = || {
                #[cfg(test)]
                tests::seam("last", &self.path);
                win::delete_handle(&old).map_err(io)
            };
            same_rights().and_then(|()| gone()).inspect_err(|_| {
                // (the name is for the old file; this one is removed)
                let _ = self.dir.rename_open(file, &self.writing, false);
            })
        });
        let Err(e) = done else {
            // changed after the last look, through a handle from before
            let (Some(was), true) = (&self.old_rights, self.has_them) else { return Ok(None) };
            let lost = match FileRights::of(&old) {
                Ok(now) if now == *was => return Ok(None),
                Ok(now) => now.give(file),
                Err(_) => vec!["unread"],
            };
            if lost.is_empty() {
                return Ok(None);
            }
            let lost = lost.join(", ");
            if FileRights::owner_alone(file, None).is_ok() {
                return Ok(Some(Error::new(Code::Other(crate::provider::OWNER_ONLY)).with_path(&self.path).with_detail(lost)));
            }
            let has = match FileRights::of(file) {
                Ok(now) if now == *was => "it has the rights of the old one before they were changed at the end",
                Ok(_) => "it has other rights than the old one",
                Err(_) => "what rights it has cannot be read",
            };
            return Ok(Some(not_kept(&self.path, &format!("the new file has the name; {has} ({lost})"))));
        };
        let back = || self.dir.rename_open(&old, &self.target, false);
        match back().or_else(|_| {
            // (what has the name may be gone in a moment)
            #[cfg(test)]
            tests::seam("back", &self.path);
            self.ctl.rest(BACK_AGAIN);
            back()
        }) {
            Ok(()) => Err(e),
            Err(_) => {
                let kept = format!("the file that was to be replaced is kept as {}", aside.to_string_lossy());
                Err(e.with_detail(&kept))
            }
        }
    }

    fn undo(&mut self) {
        use crate::sys::windows as win;
        if self.finished {
            return;
        }
        self.finished = true;
        let Some(file) = self.file.take() else {
            return;
        };
        if self.mode == WriteMode::Append && !self.created {
            let _ = file.set_len(self.start_len);
            return;
        }
        // a read-only file cannot be deleted
        let _ = win::set_handle_attributes(&file, 0);
        let _ = win::delete_handle(&file);
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        use crate::sys::windows as win;
        // before the times, which it changes; done already when the caller
        // asked for it (`Writer::mark`)
        self.mark()?;
        let path = self.path.clone();
        let io = |e: io::Error| fail(e, &path);
        let Some(file) = self.file.as_ref() else {
            return Err(Error::new(Code::Closed).with_path(&path));
        };
        if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() || attrs.ctime_ns.is_some() {
            file.set_times(file_times(attrs).map_err(io)?).map_err(io)?;
        }
        if self.mode == WriteMode::Append {
            if let Some(bits) = attrs.win_attrs {
                win::set_handle_attributes(file, bits).map_err(io)?;
            }
            self.file = None;
            return Ok(());
        }
        let replace = self.mode == WriteMode::Replace;
        if replace {
            // said here, and at once: the rename itself would answer
            // "access denied" for both, like for a file that is open
            if let Some(bits) = self.dir.attributes_of(&self.target) {
                if bits & win::ATTR_DIRECTORY != 0 {
                    return Err(Error::new(Code::IsADirectory).with_path(&path));
                }
                if bits & win::ATTR_READONLY != 0 {
                    return Err(Error::new(Code::Permission).with_path(&path).with_errno(5).with_detail("the target is read-only"));
                }
            }
        }
        if let Some(bits) = attrs.win_attrs {
            win::set_handle_attributes(file, bits).map_err(io)?;
        }
        if let Some(rights) = self.from_folder.take() {
            rights.set_dacl(file).map_err(io)?;
        }
        if let Some(want) = self.replaces.take() {
            self.told = self.replace_only(file, &want)?;
            self.file = None;
            return Ok(());
        }
        let began = std::time::Instant::now();
        loop {
            match self.dir.rename_open(file, &self.target, replace) {
                Ok(()) => break,
                // ACCESS_DENIED or SHARING_VIOLATION: the target is open
                Err(e) if replace && matches!(e.raw_os_error(), Some(5 | 32)) && began.elapsed() < RENAME_PATIENCE => {
                    // a cancel ends the wait; the part file goes with the writer
                    self.ctl.check()?;
                    self.ctl.rest(Duration::from_millis(50));
                }
                Err(e) => return Err(io(e)),
            }
        }
        self.file = None;
        Ok(())
    }
}

#[cfg(windows)]
fn file_times(attrs: &Attrs) -> io::Result<fs::FileTimes> {
    use std::os::windows::fs::FileTimesExt;
    let bad = || io::Error::from(io::ErrorKind::InvalidInput);
    let mut times = fs::FileTimes::new();
    if let Some(ns) = attrs.mtime_ns {
        times = times.set_modified(system_time(ns).ok_or_else(bad)?);
    }
    if let Some(ns) = attrs.atime_ns {
        times = times.set_accessed(system_time(ns).ok_or_else(bad)?);
    }
    if let Some(ns) = attrs.ctime_ns {
        times = times.set_created(system_time(ns).ok_or_else(bad)?);
    }
    Ok(times)
}

impl Writer for LocalWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        match self.file.as_mut() {
            Some(f) => f.write_all(data).map_err(|e| fail(e, &self.path)),
            None => Err(Error::new(Code::Closed).with_path(&self.path)),
        }
    }

    fn commit(self: Box<Self>, attrs: &Attrs) -> Result<()> {
        self.commit_and_tell(attrs).map(drop)
    }

    fn commit_and_tell(mut self: Box<Self>, attrs: &Attrs) -> Result<Option<Error>> {
        match self.finish(attrs) {
            Ok(()) => {
                self.finished = true;
                #[cfg(windows)]
                return Ok(self.told.take());
                #[cfg(not(windows))]
                Ok(None)
            }
            Err(e) => {
                self.undo();
                Err(e)
            }
        }
    }

    fn abort(mut self: Box<Self>) {
        self.undo();
    }

    #[cfg(windows)]
    fn mark(&mut self) -> Result<()> {
        use crate::sys::windows as win;
        // tried once: what cannot be written now is not written later
        let (Some(file), Some(zone)) = (self.file.as_ref(), self.zone.take()) else { return Ok(()) };
        match win::write_zone(file, &zone) {
            Err(e) if !win::has_no_streams(file) => Err(Error {
                code: Code::Other(crate::provider::NO_MARK),
                ..fail(e, &self.path).with_detail("the mark of the web cannot be written")
            }),
            _ => Ok(()),
        }
    }

    fn keep_rights(&mut self) -> Result<Option<String>> {
        let Some(how) = self.rights else { return Ok(None) };
        let Some(file) = self.file.as_ref() else { return Err(Error::new(Code::Closed).with_path(&self.path)) };
        let Some(want) = self.replaces.as_ref() else {
            if how == Rights::Keep {
                return Err(not_kept(&self.path, "unread"));
            }
            FileRights::owner_alone(file, None).map_err(|_| not_kept(&self.path, "access list"))?;
            #[cfg(unix)]
            crate::sys::unix::fchmod(file, self.unix_mode & 0o700).map_err(|_| not_kept(&self.path, "mode"))?;
            return Ok(None);
        };
        self.old_rights = if want.link.is_some() { None } else { self.dir.rights(&self.target).ok() };
        let lost = match &self.old_rights {
            Some(old) => old.give(file),
            None if want.link.is_some() => vec!["link"],
            None => vec!["unread"],
        };
        if lost.is_empty() {
            #[cfg(windows)]
            {
                self.has_them = true;
            }
            return Ok(None);
        }
        let lost = lost.join(", ");
        if how == Rights::Keep || FileRights::owner_alone(file, self.old_rights.as_ref()).is_err() {
            return Err(not_kept(&self.path, &lost));
        }
        Ok(Some(lost))
    }

    fn takes_times(&mut self, attrs: &Attrs) -> bool {
        // the years every file system has (FAT: 1980 to 2107), less a few
        // days for the time zone: nothing to try there
        const SURE: std::ops::Range<i128> = 315_705_600_000_000_000..4_354_646_400_000_000_000;
        if [attrs.mtime_ns, attrs.atime_ns, attrs.ctime_ns].iter().flatten().all(|t| SURE.contains(t)) {
            return true;
        }
        let Some(file) = self.file.as_ref() else { return true };
        #[cfg(unix)]
        let set = crate::sys::unix::futimens(file, attrs.atime_ns, attrs.mtime_ns);
        #[cfg(windows)]
        let set = file_times(attrs).and_then(|times| file.set_times(times));
        // any other error is the commit's to tell
        !set.is_err_and(|e| e.kind() == io::ErrorKind::InvalidInput)
    }

    fn sync(&mut self) -> Result<()> {
        #[cfg(unix)]
        {
            self.synced = true;
        }
        match self.file.as_ref() {
            Some(f) => f.sync_all().map_err(|e| fail(e, &self.path)),
            None => Err(Error::new(Code::Closed).with_path(&self.path)),
        }
    }

    fn rewrite(&mut self, at: u64, data: &[u8]) -> Result<()> {
        use std::io::{Seek, SeekFrom};
        let len = self.written()?;
        if at.checked_add(data.len() as u64).is_none_or(|end| end > len) {
            return Err(Error::new(Code::InvalidArgument).with_path(&self.path).with_detail("behind the last byte"));
        }
        let Some(f) = self.file.as_mut() else { return Err(Error::new(Code::Closed).with_path(&self.path)) };
        f.seek(SeekFrom::Start(at))
            .and_then(|_| f.write_all(data))
            .and_then(|()| f.seek(SeekFrom::Start(len)))
            .map(drop)
            .map_err(|e| fail(e, &self.path))
    }

    fn cut(&mut self, len: u64) -> Result<()> {
        use std::io::{Seek, SeekFrom};
        if len > self.written()? {
            return Err(Error::new(Code::InvalidArgument).with_path(&self.path).with_detail("behind the last byte"));
        }
        let Some(f) = self.file.as_mut() else { return Err(Error::new(Code::Closed).with_path(&self.path)) };
        f.set_len(len).and_then(|()| f.seek(SeekFrom::Start(len))).map(drop).map_err(|e| fail(e, &self.path))
    }

    fn identity(&self) -> Option<(u64, u64)> {
        self.file.as_ref().and_then(dir::identity_of_file)
    }

    fn name_now(&self) -> Option<Text> {
        Some(self.writing.clone())
    }
}

impl LocalWriter {
    /// Bytes written so far, for `rewrite` and `cut`; `unsupported` for an
    /// append, whose file holds bytes this writer did not write.
    fn written(&mut self) -> Result<u64> {
        use std::io::Seek;
        if self.mode == WriteMode::Append {
            return Err(Error::unsupported("an append does not go back").with_path(&self.path));
        }
        match self.file.as_mut() {
            Some(f) => f.stream_position().map_err(|e| fail(e, &self.path)),
            None => Err(Error::new(Code::Closed).with_path(&self.path)),
        }
    }
}

impl Drop for LocalWriter {
    fn drop(&mut self) {
        self.undo();
    }
}

// ---------------------------------------------------------------------------
// the provider
// ---------------------------------------------------------------------------

impl Provider for LocalProvider {
    fn scheme(&self) -> &str {
        crate::location::LOCAL
    }

    fn caps(&self) -> Caps {
        let common = Caps::READ
            | Caps::WRITE
            | Caps::MKDIR
            | Caps::DELETE
            | Caps::RENAME
            | Caps::SYMLINK
            | Caps::HARDLINK
            | Caps::TIMES
            | Caps::RANDOM_READ
            | Caps::WATCH
            | Caps::SPACE;
        if cfg!(windows) {
            Caps(common | Caps::WIN_ATTRS | Caps::BIRTH_TIME | Caps::CASE_BLIND | Caps::JUNCTION)
        } else {
            Caps(common | Caps::MODE | Caps::OWNER)
        }
    }

    // The plain calls are the calls with no link that may lead away (see
    // "Links" in the module text).

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list_checked(path, &Allowed::none(), ctl, sink)
    }

    fn list_checked(&self, path: &Text, away: &Allowed, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        #[cfg(windows)]
        {
            use crate::sys::windows as win;
            let end = arrive(path, win::Want::Names, true, &mut follow::Way::with(away))?;
            if end.info.attrs & win::ATTR_DIRECTORY == 0 {
                return Err(fail(io::Error::from_raw_os_error(267), path)); // ERROR_DIRECTORY
            }
            let mut rows = follow::Way::for_rows();
            rows.stand(&end);
            list_open(&end.file, &mut rows, path, ctl, sink)
        }
        #[cfg(unix)]
        {
            let end = arrive(path, true, &mut follow::Way::with(away))?;
            if !end.is_dir() {
                return Err(fail(io::Error::from_raw_os_error(libc::ENOTDIR), path));
            }
            let open = end.open_dir().map_err(|e| fail(e, path))?;
            list_open(&open, &end.path, path, ctl, sink)
        }
    }

    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        #[cfg(windows)]
        {
            use crate::sys::windows as win;
            let end = arrive(path, win::Want::Names, false, &mut follow::Way::new())?;
            if end.info.attrs & win::ATTR_DIRECTORY == 0 || win::is_name_surrogate(end.info.attrs, end.info.reparse_tag) {
                return Err(dir::not_a_folder(io::Error::from_raw_os_error(267), path));
            }
            let mut rows = follow::Way::for_rows();
            rows.stand(&end);
            list_open(&end.file, &mut rows, path, ctl, sink)
        }
        #[cfg(unix)]
        {
            let end = arrive(path, false, &mut follow::Way::new())?;
            if !end.is_dir() {
                return Err(dir::not_a_folder(io::Error::from_raw_os_error(libc::ENOTDIR), path));
            }
            let open = end.open_dir().map_err(|e| dir::not_a_folder(e, path))?;
            list_open(&open, &end.path, path, ctl, sink)
        }
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        self.stat_checked(path, follow, &Allowed::none(), ctl)
    }

    fn stat_checked(&self, path: &Text, follow: bool, away: &Allowed, ctl: &Control) -> Result<Entry> {
        let name = last_name(path);
        #[cfg(windows)]
        {
            use crate::sys::windows as win;
            let mut way = follow::Way::with(away);
            let end = match arrive(path, win::Want::Facts, follow, &mut way) {
                Ok(end) => end,
                // A file that nobody may open (the page file) is still
                // listed: by the folder it is in, which is arrived at the
                // same way and read through its handle, so that nothing
                // is asked by a name. Only for the last name: a folder on
                // the way that fails is the error. And not through a link
                // that cannot be opened: where it leads is not known.
                Err(e) if matches!(e.errno, 5 | 32) => {
                    let Some((folder, name)) = split(path) else { return Err(e) };
                    let Ok(up) = arrive(&folder, win::Want::Names, true, &mut way) else { return Err(e) };
                    let entry = entry_called(&name, |each| win::read_dir_handle_each(&up.file, &|| ctl.is_cancelled(), each));
                    ctl.check()?;
                    return match entry {
                        Some(item) if !(follow && win::is_name_surrogate(item.attrs, item.reparse_tag)) => Ok(entries::from_found(item)),
                        _ => Err(e),
                    };
                }
                Err(e) => return Err(e),
            };
            if win::is_name_surrogate(end.info.attrs, end.info.reparse_tag) {
                // the link itself; where it goes is asked from where it is,
                // as for a row of a listing
                let info = end.info.clone();
                return Ok(entries::from_link(name, info, &mut |_| follow::Way::new().leads_of(&end)));
            }
            Ok(entries::from_info(name, end.info))
        }
        #[cfg(unix)]
        {
            let _ = ctl;
            let end = arrive(path, follow, &mut follow::Way::with(away))?;
            let folder = end.path.parent().map(Path::to_path_buf);
            Ok(entries::build(name, Some(end.st), (false, false), follow, || match &end.name {
                // (as for a row of a listing)
                Some(link) => follow::Way::new()
                    .row_is_dir(&end.dir, folder.as_deref(), link)?
                    .ok_or_else(|| io::Error::from_raw_os_error(libc::EXDEV)),
                None => Ok(true),
            }))
        }
    }

    fn watch_time_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Option<i128> {
        self.stat_checked(path, true, away, ctl).ok()?.stat?.mtime_ns
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_read_checked(path, &Allowed::none(), ctl)
    }

    fn open_read_checked(&self, path: &Text, away: &Allowed, _ctl: &Control) -> Result<Box<dyn Reader>> {
        let (file, size) = open_arrived(path, away)?;
        Ok(Box::new(HeldReader { file, size, path: path.clone() }))
    }

    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.open_view_checked(path, &Allowed::none(), ctl)
    }

    fn open_view_checked(&self, path: &Text, away: &Allowed, _ctl: &Control) -> Result<Box<dyn Reader>> {
        // opened once, to fail now for a file that cannot be read
        Ok(Box::new(ViewReader::open(path, away)?))
    }

    fn open_write(&self, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        // a drive, a share, the root: no file
        let (dir, name) = self.folder_of(path, Code::IsADirectory)?;
        write_in(dir, &name, path, options, ctl)
    }

    fn open_dir(&self, path: &Text, follow: bool, _ctl: &Control) -> Result<Option<Box<dyn crate::provider::Dir>>> {
        Ok(Some(Box::new(LocalDir::open(path, follow)?)))
    }

    fn open_dir_checked(&self, path: &Text, away: &Allowed, _ctl: &Control) -> Result<Option<Box<dyn crate::provider::Dir>>> {
        Ok(Some(Box::new(LocalDir::arrive(path, true, away)?)))
    }

    /// Through open folders (see "Links" in the module text).
    fn walk(&self, root: &Text, options: &WalkOptions, ctl: &Control, visit: &mut dyn FnMut(Visit<'_>) -> Flow) -> Result<()> {
        let dir = LocalDir::open(root, options.follow_links)?;
        crate::provider::walk_dirs(Box::new(dir), options, ctl, visit)
    }

    fn mkdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (dir, name) = self.folder_of(path, Code::Exists)?;
        dir.mkdir(&name, ctl)
    }

    fn remove(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (dir, name) = self.folder_of(path, Code::IsADirectory)?;
        dir.remove(&name, ctl)
    }

    fn rmdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (dir, name) = self.folder_of(path, Code::Permission)?;
        // on Windows a link to a folder goes as a folder: the link itself,
        // never what it points to
        #[cfg(windows)]
        if dir.remove_folder_link(&name)? {
            return Ok(());
        }
        dir.rmdir(&name, ctl)
    }

    fn rename(&self, from: &Text, to: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let (dir, name) = self.folder_of(from, Code::Permission)?;
        let (to_dir, to_name) = self.folder_of(to, Code::Exists)?;
        dir.rename_to(&name, &to_dir, &to_name, replace, ctl)
    }

    fn link(&self, kind: LinkKind, target: &Text, at: &Text, ctl: &Control) -> Result<()> {
        let (dir, name) = self.folder_of(at, Code::Exists)?;
        dir.link(kind, target, &name, ctl)
    }

    fn read_link(&self, path: &Text, ctl: &Control) -> Result<Text> {
        self.read_link_checked(path, &Allowed::none(), ctl)
    }

    fn read_link_checked(&self, path: &Text, away: &Allowed, _ctl: &Control) -> Result<Text> {
        // The text of a link of the Linux subsystem is shown. (The jobs: a
        // copy and a move keep such a link as a link with its text, a pack
        // stores it as a link, and where links are to be followed each is
        // one `unsupported` line of the log.)
        let no_link = || Error::new(Code::InvalidArgument).with_path(path).with_detail("not a link");
        #[cfg(windows)]
        {
            use crate::sys::windows as win;
            let end = arrive(path, win::Want::Facts, false, &mut follow::Way::with(away))?;
            if !win::is_name_surrogate(end.info.attrs, end.info.reparse_tag) {
                return Err(no_link());
            }
            Ok(win::read_link_handle(&end.file).map_err(|e| fail(e, path))?.text)
        }
        #[cfg(unix)]
        {
            let end = arrive(path, false, &mut follow::Way::with(away))?;
            let Some(name) = end.name.as_ref().filter(|_| end.st.mode & S_IFMT == S_IFLNK) else { return Err(no_link()) };
            Ok(Text::from_os(&end.dir.read_link(name).map_err(|e| fail(e, path))?))
        }
    }

    fn set_attrs(&self, path: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        // see "Links" in the module text: without `follow` nothing of what
        // a link points to is changed, and there is no moment between a
        // look at the entry and the change in which the entry can be swapped
        let Some((folder, name)) = split(path) else {
            return LocalDir::open(path, true)?.set_own_attrs(attrs, ctl);
        };
        LocalDir::open(&folder, true)?.set_attrs(&name, attrs, follow, ctl)
    }

    /// Asked of the system by the path that was arrived at, which has no
    /// link in it: it has no such call for an open folder on both systems.
    fn space(&self, path: &Text, _ctl: &Control) -> Result<Space> {
        #[cfg(windows)]
        let got = {
            let end = arrive(path, crate::sys::windows::Want::Facts, true, &mut follow::Way::new())?;
            let _quiet = crate::sys::windows::ErrorMode::quiet();
            crate::sys::windows::disk_space(&end.path())
        };
        #[cfg(unix)]
        let got = crate::sys::unix::disk_space(&arrive(path, true, &mut follow::Way::new())?.path);
        let (total, free) = got.map_err(|e| fail(e, path))?;
        Ok(Space { total: Some(total), free: Some(free) })
    }

    fn owner_name(&self, id: u32, group: bool) -> Option<Text> {
        #[cfg(unix)]
        {
            use crate::accounts::{local_name, Kind};
            local_name(if group { Kind::Groups } else { Kind::Users }, id)
        }
        #[cfg(not(unix))]
        {
            let _ = (id, group);
            None
        }
    }

    fn join(&self, dir: &Text, name: &Text) -> Text {
        let sep: &str = if cfg!(windows) { "\\" } else { "/" };
        let mut out = dir.clone();
        if !dir.as_bytes().ends_with(sep.as_bytes()) {
            out.push_str(sep);
        }
        out.push(name);
        out
    }
}

#[cfg(test)]
mod allow_tests;

#[cfg(test)]
mod away_tests;

#[cfg(test)]
mod hardening_tests;

#[cfg(test)]
mod tests {
    use super::*;

    type Seam = Box<dyn FnOnce(&Text)>;

    thread_local! {
        static SEAMS: std::cell::RefCell<Vec<(&'static str, Seam)>> = const { std::cell::RefCell::new(Vec::new()) };
    }

    /// Called by `replace_only`. `before`: between its look at the target and
    /// the step that puts the part file there; `after`: between that step and
    /// the last look at the old file; `back` (Windows): another file has the
    /// name when the old one is to get it back.
    pub(super) fn seam(at: &str, path: &Text) {
        let run = SEAMS.with(|s| {
            let mut all = s.borrow_mut();
            all.iter().position(|(name, _)| *name == at).map(|i| all.remove(i))
        });
        if let Some((_, run)) = run {
            run(path);
        }
    }

    /// Runs `what` once when this thread comes to `at`.
    fn on_seam(at: &'static str, what: impl FnOnce(&Text) + 'static) {
        SEAMS.with(|s| s.borrow_mut().push((at, Box::new(what))));
    }

    /// The seams this thread did not come to; there are none after this.
    fn seams_left() -> Vec<&'static str> {
        SEAMS.with(|s| s.borrow_mut().drain(..).map(|(at, _)| at).collect())
    }
    use crate::provider::{Flow, Visit, WalkOptions};
    use crate::testutil::TempTree;

    fn names(p: &LocalProvider, dir: &Text) -> Vec<String> {
        let mut out = Vec::new();
        p.list(dir, &Control::new(), &mut |e| {
            out.push(e.name.to_string_lossy());
            Ok(())
        })
        .unwrap();
        out.sort();
        out
    }

    fn entry(p: &LocalProvider, dir: &Text, name: &str) -> Entry {
        let mut found = None;
        p.list(dir, &Control::new(), &mut |e| {
            if e.name == Text::from(name) {
                found = Some(e);
            }
            Ok(())
        })
        .unwrap();
        found.unwrap_or_else(|| panic!("{name} is not listed"))
    }

    #[test]
    fn list_and_stat_agree() {
        let t = TempTree::new("local-list");
        t.file("a.txt", b"hello");
        t.dir("sub");
        t.file("sub/inner.bin", &[0u8; 300]);
        t.file(".dot", b"");
        let p = LocalProvider::new();
        assert_eq!(names(&p, &t.root), vec![".dot", "a.txt", "sub"]);

        let a = entry(&p, &t.root, "a.txt");
        assert_eq!(a.flags & (DIR | LINK | SPECIAL | BROKEN), 0);
        let st = a.stat.clone().unwrap();
        assert_eq!(st.size, Some(5));
        assert_eq!(st.mode.unwrap() & S_IFMT, S_IFREG);
        assert!(st.mtime_ns.unwrap() > 1_000_000_000_000_000_000);

        let sub = entry(&p, &t.root, "sub");
        assert_eq!(sub.flags & DIR, DIR);
        assert_eq!(sub.stat.unwrap().mode.unwrap() & S_IFMT, S_IFDIR);

        let dot = entry(&p, &t.root, ".dot");
        assert_eq!(dot.flags & HIDDEN != 0, cfg!(unix));

        // stat gives the flags and the numbers the listing gave
        let s = p.stat(&t.path("a.txt"), false, &Control::new()).unwrap();
        assert_eq!(s.name, Text::from("a.txt"));
        assert_eq!(s.flags, a.flags);
        let (ss, la) = (s.stat.unwrap(), a.stat.unwrap());
        assert_eq!((ss.size, ss.mtime_ns, ss.mode), (la.size, la.mtime_ns, la.mode));
        assert!(ss.dev.is_some() && ss.ino.is_some());
        let r = p.stat(&t.root, false, &Control::new()).unwrap();
        assert!(r.is_dir());

        let e = p.stat(&t.path("nothing"), false, &Control::new()).unwrap_err();
        assert_eq!(e.code, Code::NotFound);
        assert_eq!(e.path, Some(t.path("nothing")));
        assert!(e.errno == 2 || e.errno == 3);
        let e = p.list(&t.path("nothing"), &Control::new(), &mut |_| Ok(())).unwrap_err();
        assert_eq!(e.code, Code::NotFound);
        let e = p.list(&t.path("a.txt"), &Control::new(), &mut |_| Ok(())).unwrap_err();
        assert!(matches!(e.code, Code::NotADirectory | Code::NotFound | Code::InvalidName), "{e}");
    }

    #[test]
    fn exec_and_special_bits() {
        let t = TempTree::new("local-exec");
        t.file("run.EXE", b"MZ");
        t.file("script.sh", b"#!/bin/sh\n");
        let p = LocalProvider::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(native(&t.path("script.sh")).unwrap(), fs::Permissions::from_mode(0o755)).unwrap();
            assert_eq!(entry(&p, &t.root, "script.sh").flags & EXEC, EXEC);
            assert_eq!(entry(&p, &t.root, "run.EXE").flags & EXEC, 0);
        }
        #[cfg(windows)]
        {
            assert_eq!(entry(&p, &t.root, "run.EXE").flags & EXEC, EXEC);
            assert_eq!(entry(&p, &t.root, "script.sh").flags & EXEC, 0);
        }
    }

    #[test]
    fn a_listing_stops_when_asked() {
        let t = TempTree::new("local-stop");
        for i in 0..50 {
            t.file(&format!("f{i:02}"), b"");
        }
        let p = LocalProvider::new();
        let ctl = Control::new();
        let mut seen = 0;
        let e = p
            .list(&t.root, &ctl, &mut |_| {
                seen += 1;
                if seen == 10 {
                    ctl.cancel();
                }
                Ok(())
            })
            .unwrap_err();
        assert_eq!(e.code, Code::Cancelled);
        assert_eq!(seen, 10);
        // an error of the sink ends it too
        let e = p.list(&t.root, &Control::new(), &mut |_| Err(Error::new(Code::Limit))).unwrap_err();
        assert_eq!(e.code, Code::Limit);
    }

    #[test]
    fn links() {
        let t = TempTree::new("local-links");
        t.file("target.txt", b"0123456789");
        t.dir("folder");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let made = p.link(LinkKind::Symbolic, &Text::from("target.txt"), &t.path("to-file"), &ctl);
        if let Err(e) = &made {
            // Windows without the privilege or developer mode
            assert_eq!(e.code, Code::Permission, "{e}");
            eprintln!("links: symbolic links are not permitted here, skipped");
        } else {
            p.link(LinkKind::Symbolic, &Text::from("folder"), &t.path("to-folder"), &ctl).unwrap();
            p.link(LinkKind::Symbolic, &Text::from("gone"), &t.path("to-nothing"), &ctl).unwrap();
            let f = entry(&p, &t.root, "to-file");
            assert_eq!(f.flags & (LINK | DIR | BROKEN), LINK);
            assert_eq!(f.stat.as_ref().unwrap().mode.unwrap() & S_IFMT, S_IFLNK);
            let d = entry(&p, &t.root, "to-folder");
            assert_eq!(d.flags & (LINK | DIR | BROKEN), LINK | DIR);
            let n = entry(&p, &t.root, "to-nothing");
            assert_eq!(n.flags & (LINK | DIR | BROKEN), LINK | BROKEN);
            assert_eq!(p.read_link(&t.path("to-file"), &ctl).unwrap(), Text::from("target.txt"));
            // stat: the link itself, or where it goes
            let own = p.stat(&t.path("to-file"), false, &ctl).unwrap();
            assert_eq!(own.flags & LINK, LINK);
            let there = p.stat(&t.path("to-file"), true, &ctl).unwrap();
            assert_eq!(there.flags & LINK, 0);
            assert_eq!(there.stat.unwrap().size, Some(10));
            // removing a link leaves what it points to
            p.remove(&t.path("to-folder"), &ctl).unwrap();
            p.remove(&t.path("to-file"), &ctl).unwrap();
            assert!(p.stat(&t.path("folder"), false, &ctl).unwrap().is_dir());
            assert_eq!(p.stat(&t.path("target.txt"), false, &ctl).unwrap().stat.unwrap().size, Some(10));
        }
        p.link(LinkKind::Hard, &t.path("target.txt"), &t.path("hard.txt"), &ctl).unwrap();
        let a = p.stat(&t.path("target.txt"), false, &ctl).unwrap().stat.unwrap();
        let b = p.stat(&t.path("hard.txt"), false, &ctl).unwrap().stat.unwrap();
        assert_eq!((a.dev, a.ino), (b.dev, b.ino));
        assert_eq!(b.nlink, Some(2));
    }

    #[test]
    fn readers() {
        let t = TempTree::new("local-read");
        let data: Vec<u8> = (0..100_000u32).map(|i| (i % 251) as u8).collect();
        t.file("data.bin", &data);
        t.dir("d");
        let p = LocalProvider::new();
        let ctl = Control::new();
        for view in [false, true] {
            let path = t.path("data.bin");
            let mut r = if view { p.open_view(&path, &ctl) } else { p.open_read(&path, &ctl) }.unwrap();
            assert_eq!(r.size(), Some(100_000));
            let mut buf = vec![0u8; 4096];
            assert_eq!(r.read_at(0, &mut buf).unwrap(), 4096);
            assert_eq!(&buf[..], &data[..4096]);
            assert_eq!(r.read_at(99_000, &mut buf).unwrap(), 1000);
            assert_eq!(&buf[..1000], &data[99_000..]);
            assert_eq!(r.read_at(100_000, &mut buf).unwrap(), 0);
            assert_eq!(r.read_at(5_000_000, &mut buf).unwrap(), 0);
            let e = if view { p.open_view(&t.path("d"), &ctl) } else { p.open_read(&t.path("d"), &ctl) };
            assert_eq!(e.err().unwrap().code, Code::IsADirectory);
            let e = if view { p.open_view(&t.path("no"), &ctl) } else { p.open_read(&t.path("no"), &ctl) };
            assert_eq!(e.err().unwrap().code, Code::NotFound);
        }
    }

    #[test]
    fn a_viewed_file_can_be_replaced_renamed_and_deleted() {
        let t = TempTree::new("local-view");
        t.dir("dir");
        t.file("dir/shown.txt", b"old content");
        t.file("dir/new.txt", b"new content, longer");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let mut r = p.open_view(&t.path("dir/shown.txt"), &ctl).unwrap();
        let mut buf = [0u8; 64];
        assert_eq!(r.read_at(0, &mut buf).unwrap(), 11);
        // the reader is alive and another program replaces the file
        p.rename(&t.path("dir/new.txt"), &t.path("dir/shown.txt"), true, &ctl).unwrap();
        assert_eq!(r.refresh().unwrap(), Some(19));
        let n = r.read_at(0, &mut buf).unwrap();
        assert_eq!(&buf[..n], b"new content, longer");
        // ... renames the folder it is in, and back
        p.rename(&t.path("dir"), &t.path("moved"), false, &ctl).unwrap();
        assert_eq!(r.read_at(0, &mut buf).unwrap_err().code, Code::NotFound);
        p.rename(&t.path("moved"), &t.path("dir"), false, &ctl).unwrap();
        // ... and deletes it
        p.remove(&t.path("dir/shown.txt"), &ctl).unwrap();
        assert_eq!(r.read_at(0, &mut buf).unwrap_err().code, Code::NotFound);
        p.rmdir(&t.path("dir"), &ctl).unwrap();
    }

    fn target_of(p: &LocalProvider, at: &Text) -> Target {
        let ctl = Control::new();
        let e = p.stat(at, false, &ctl).unwrap();
        let link = e.is_link().then(|| p.read_link(at, &ctl).unwrap());
        Target::of(&e.stat.unwrap(), link)
    }

    /// `WriteOptions::replaces`: what is replaced is the entry that was looked
    /// at. Each part of it counts, before the first byte is written and at the
    /// end.
    #[test]
    fn only_the_file_that_was_looked_at_is_replaced() {
        let t = TempTree::new("local-replaces");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let at = t.path("f");
        let code = |r: Result<()>| r.unwrap_err().code.as_str().to_string();
        t.file("f", b"what the user saw");
        let seen = target_of(&p, &at);
        assert!(seen.dev.is_some() && seen.ino.is_some() && seen.size.is_some() && seen.mtime_ns.is_some());
        let only = |want: &Target| WriteOptions { mode: WriteMode::Replace, replaces: Some(want.clone()), ..WriteOptions::default() };
        // it is another one already: nothing is written
        let others = [
            Target { dev: seen.dev.map(|n| n ^ 1), ..seen.clone() },
            Target { ino: seen.ino.map(|n| n ^ 1), ..seen.clone() },
            Target { size: seen.size.map(|n| n + 1), ..seen.clone() },
            Target { mtime_ns: seen.mtime_ns.map(|n| n + 100), ..seen.clone() },
            Target { mtime_ns: None, ..seen.clone() },
            Target { link: Some(Text::from("f")), ..seen.clone() },
        ];
        for other in &others {
            assert_eq!(code(p.open_write(&at, &only(other), &ctl).map(drop)), CHANGED, "{other:?}");
        }
        assert_eq!(code(p.open_write(&t.path("none"), &only(&seen), &ctl).map(drop)), CHANGED);
        // it changes while the part file is written: written to, replaced by a
        // file of the same length and time, gone
        let same = |rel: &str| {
            fs::write(t.native(rel), b"what another has!").unwrap();
            fs::OpenOptions::new().write(true).open(t.native(rel)).unwrap().set_modified(fs::metadata(t.native("f")).unwrap().modified().unwrap()).unwrap();
        };
        let changes: [&dyn Fn(); 3] = [
            &|| fs::write(t.native("f"), b"what the user saw, and more").unwrap(),
            &|| {
                same("other");
                fs::rename(t.native("other"), t.native("f")).unwrap();
            },
            &|| fs::remove_file(t.native("f")).unwrap(),
        ];
        for (i, change) in changes.iter().enumerate() {
            fs::write(t.native("f"), b"what the user saw").unwrap();
            let mut w = p.open_write(&at, &only(&target_of(&p, &at)), &ctl).unwrap();
            w.write(b"new").unwrap();
            change();
            let after = fs::read(t.native("f")).ok();
            assert_eq!(code(w.commit(&Attrs::default())), CHANGED, "{i}");
            assert_eq!(fs::read(t.native("f")).ok(), after, "{i}");
            assert_eq!(names(&p, &t.root).len(), usize::from(after.is_some()), "{i}: {:?}", names(&p, &t.root));
        }
        // it is the one: it is replaced, once
        fs::write(t.native("f"), b"what the user saw").unwrap();
        let seen = target_of(&p, &at);
        for want in [Ok(()), Err(CHANGED.to_string())] {
            let done = p.open_write(&at, &only(&seen), &ctl).and_then(|mut w| {
                w.write(b"new")?;
                w.commit(&Attrs::default())
            });
            assert_eq!(done.map_err(|e| e.code.as_str().to_string()), want);
        }
        assert_eq!((t.read("f"), names(&p, &t.root)), (b"new".to_vec(), vec!["f".to_string()]));
    }

    /// The change time, when the caller knows it: bytes written in place and a
    /// time that was set back, and new rights, are another file. Without it
    /// they are not seen.
    #[test]
    fn a_file_with_its_old_time_is_another_one() {
        let t = TempTree::new("local-change-time");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let at = t.path("f");
        let write = |want: &Target| {
            let mut w = p.open_write(&at, &WriteOptions { mode: WriteMode::Replace, replaces: Some(want.clone()), ..WriteOptions::default() }, &ctl)?;
            w.write(b"new")?;
            w.commit(&Attrs::default())
        };
        for late in [false, true] {
            t.file("f", b"what the user saw");
            let seen = target_of(&p, &at);
            assert!(seen.change_ns.is_some());
            std::thread::sleep(Duration::from_millis(30));
            let time = fs::metadata(t.native("f")).unwrap().modified().unwrap();
            let native = t.native("f");
            let change = move || {
                let mut f = fs::OpenOptions::new().write(true).open(native).unwrap();
                f.write_all(b"what they forged!").unwrap();
                f.set_modified(time).unwrap();
            };
            let done = if late {
                let mut w = p.open_write(&at, &WriteOptions { mode: WriteMode::Replace, replaces: Some(seen.clone()), ..WriteOptions::default() }, &ctl).unwrap();
                change();
                // (it is seen before the step: were the job killed after it,
                // the new file would be in the place of the forged one)
                on_seam("before", |_| ());
                w.write(b"new").unwrap();
                let done = w.commit(&Attrs::default());
                assert_eq!(seams_left(), ["before"], "the step was made");
                done
            } else {
                change();
                write(&seen)
            };
            let e = done.unwrap_err();
            assert_eq!((e.code.as_str(), t.read("f")), (CHANGED, b"what they forged!".to_vec()));
            assert_eq!(names(&p, &t.root), ["f"]);
            let blind = Target { change_ns: None, ..seen };
            assert_eq!(target_of(&p, &at), Target { change_ns: target_of(&p, &at).change_ns, ..blind.clone() }, "nothing else tells");
            write(&blind).unwrap();
            assert_eq!(t.read("f"), b"new");
        }
        write(&target_of(&p, &at)).unwrap();
    }

    /// Windows: the name another program took between the two steps is free a
    /// moment later, and the old file gets it back.
    #[cfg(windows)]
    #[test]
    fn an_old_file_gets_its_name_back() {
        let t = TempTree::new("local-back");
        let p = LocalProvider::new();
        t.file("f", b"what the user saw");
        let only = WriteOptions { mode: WriteMode::Replace, replaces: Some(target_of(&p, &t.path("f"))), ..WriteOptions::default() };
        let mut w = p.open_write(&t.path("f"), &only, &Control::new()).unwrap();
        w.write(b"new").unwrap();
        let (native, again) = (t.native("f"), t.native("f"));
        on_seam("before", move |_| fs::write(native, b"for a moment").unwrap());
        on_seam("back", move |_| fs::remove_file(again).unwrap());
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!(seams_left(), Vec::<&str>::new());
        assert_eq!((e.code.as_str(), e.detail.as_deref()), (CHANGED, Some("another file has the name")));
        assert_eq!((t.read("f"), names(&p, &t.root)), (b"what the user saw".to_vec(), vec!["f".to_string()]));
    }

    /// The last moment: another file comes to the name between the look and
    /// the step that puts the new file there. It is not lost, and the caller
    /// is told.
    #[test]
    fn a_file_that_comes_in_the_last_moment_stays() {
        let t = TempTree::new("local-last-moment");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let at = t.path("f");
        t.file("f", b"what the user saw");
        let only = WriteOptions { mode: WriteMode::Replace, replaces: Some(target_of(&p, &at)), ..WriteOptions::default() };
        let mut w = p.open_write(&at, &only, &ctl).unwrap();
        w.write(b"new").unwrap();
        let (native, came) = (t.native("f"), t.native("came"));
        on_seam("before", move |_| {
            fs::write(&came, b"of another program").unwrap();
            fs::rename(&came, &native).unwrap();
        });
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!(seams_left(), Vec::<&str>::new());
        assert_eq!(e.code.as_str(), CHANGED);
        assert_eq!(t.read("f"), b"of another program");
        let left: Vec<_> = names(&p, &t.root).into_iter().filter(|n| n != "f").collect();
        if cfg!(unix) {
            assert_eq!(left, Vec::<String>::new());
        } else {
            // (the name went to the other file, so the one the user saw has
            // the name the job `parts` finds, and the error says it)
            assert_eq!(left.len(), 1, "{left:?}");
            assert!(left[0].ends_with(crate::ops::OLD_SUFFIX) && e.detail.unwrap().contains(&left[0]), "{left:?}");
            assert_eq!(t.read(&left[0]), b"what the user saw");
        }
    }

    /// Windows: while the target is compared and replaced nobody writes to it;
    /// one that somebody writes to is waited for and then `busy`, and a
    /// read-only one stays.
    #[cfg(windows)]
    #[test]
    fn a_target_that_is_open_or_read_only_stays() {
        use std::os::windows::fs::OpenOptionsExt;
        let t = TempTree::new("local-replaces-open");
        let p = LocalProvider::new();
        let ctl = Control::new();
        t.file("f", b"what the user saw");
        let write = || {
            let only = WriteOptions { mode: WriteMode::Replace, replaces: Some(target_of(&p, &t.path("f"))), ..WriteOptions::default() };
            let mut w = p.open_write(&t.path("f"), &only, &ctl).unwrap();
            w.write(b"new").unwrap();
            w.commit(&Attrs::default())
        };
        {
            // (all is shared, so a plain replace would go on)
            let _open = fs::OpenOptions::new().write(true).share_mode(7).open(t.native("f")).unwrap();
            assert_eq!(write().unwrap_err().code, Code::Busy);
        }
        let read_only = |yes: bool| {
            let mut rights = fs::metadata(t.native("f")).unwrap().permissions();
            rights.set_readonly(yes);
            fs::set_permissions(t.native("f"), rights).unwrap();
        };
        read_only(true);
        let refused = write();
        read_only(false);
        assert_eq!(refused.unwrap_err().code, Code::Permission);
        assert_eq!((t.read("f"), names(&p, &t.root)), (b"what the user saw".to_vec(), vec!["f".to_string()]));
        // one that is open to read goes, as ever
        let _open = fs::OpenOptions::new().read(true).share_mode(7).open(t.native("f")).unwrap();
        write().unwrap();
        assert_eq!(t.read("f"), b"new");
    }

    fn over(p: &LocalProvider, at: &Text, rights: Rights) -> Result<Box<dyn Writer>> {
        let options = WriteOptions { mode: WriteMode::Replace, replaces: Some(target_of(p, at)), rights: Some(rights), unix_mode: Some(0o777), ..WriteOptions::default() };
        let mut w = p.open_write(at, &options, &Control::new())?;
        w.write(b"new")?;
        Ok(w)
    }

    fn rights_of(t: &TempTree, rel: &str) -> FileRights {
        let (folder, name) = rel.rsplit_once('/').unwrap_or(("", rel));
        let dir = LocalDir::open(&t.path(folder), true).unwrap();
        dir.rights(&Text::from(name)).unwrap()
    }

    /// Is the entry `name` for its owner alone?
    fn is_shut(t: &TempTree, name: &Text) -> bool {
        #[cfg(windows)]
        return crate::sys::rights::tests::is_private(&rights_of(t, &name.to_string_lossy()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            // (a list the folder hands down gives nothing then: these bits are
            // its mask)
            fs::symlink_metadata(t.native(&name.to_string_lossy())).unwrap().permissions().mode() & 0o7777 == 0o600
        }
    }

    /// `rights` of the old file, and the attributes the job would set count
    /// for nothing.
    fn replaced(t: &TempTree, p: &LocalProvider, rights: Rights) -> Result<Option<String>> {
        let mut w = over(p, &t.path("f"), rights)?;
        let part = Text::from("f.connav-part");
        assert!(is_shut(t, &part), "{:?}", rights_of(t, "f.connav-part"));
        let lost = w.keep_rights().inspect_err(|_| {
            // (nothing that opens the file is done when something is missing)
            assert!(is_shut(t, &part), "{:?}", rights_of(t, "f.connav-part"));
        })?;
        w.commit(&Attrs { mode: Some(0o777), ..Attrs::default() })?;
        Ok(lost)
    }

    /// The files a test begins with: each is one kind of rights. Returns the
    /// names of the steps that put them on a new file.
    #[cfg(any(target_os = "linux", target_os = "android"))]
    fn old_files(t: &TempTree) -> Vec<Vec<&'static str>> {
        use crate::sys::rights::tests::put_list;
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        let make = |mode: u32| {
            let _ = fs::remove_file(t.native("f"));
            t.file("f", b"old");
            let file = fs::File::options().write(true).open(t.native("f")).unwrap();
            fs::set_permissions(t.native("f"), fs::Permissions::from_mode(mode)).unwrap();
            file
        };
        // what the folder hands down is not what the old file has
        let folder = fs::File::open(t.native("")).unwrap();
        let more = [(1, 7, !0), (2, 7, 4321), (4, 7, !0), (16, 7, !0), (32, 7, !0)];
        put_list(&folder, true, &more).unwrap();
        make(0o600);
        assert!(crate::sys::rights::tests::has_list(&rights_of(t, "f")), "the folder hands its list down");
        match N.get() {
            0 => {
                let file = make(0o2751);
                // (a list with no other than the owner, the group and the rest
                // is none)
                put_list(&file, false, &[(1, 7, !0), (4, 5, !0), (32, 1, !0)]).unwrap();
                assert!(!crate::sys::rights::tests::has_list(&rights_of(t, "f")));
                vec![vec!["system.posix_acl_access"], vec!["mode"]]
            }
            1 => {
                let file = make(0o640);
                put_list(&file, false, &[(1, 6, !0), (2, 4, 1234), (4, 0, !0), (16, 4, !0), (32, 0, !0)]).unwrap();
                vec![vec!["system.posix_acl_access"], vec!["mode"]]
            }
            _ => {
                let file = make(0o460);
                let own = file.metadata().unwrap().gid();
                let status = fs::read_to_string("/proc/self/status").unwrap();
                let groups = status.lines().find_map(|l| l.strip_prefix("Groups:")).unwrap().to_string();
                let Some(other) = groups.split_whitespace().map(|g| g.parse::<u32>().unwrap()).find(|g| *g != own) else {
                    eprintln!("this user is in one group: another group is not tested");
                    return vec![];
                };
                crate::sys::unix::fchown(&file, None, Some(other)).unwrap();
                vec![vec!["group"], vec!["mode"]]
            }
        }
    }

    #[cfg(windows)]
    fn old_files(t: &TempTree) -> Vec<Vec<&'static str>> {
        use crate::sys::rights::tests::{owner, put, put_low};
        // S-1-5-32-545, and an identifier of nobody
        const USERS: [u8; 16] = [1, 2, 0, 0, 0, 0, 0, 5, 32, 0, 0, 0, 0x21, 2, 0, 0];
        const NOBODY: [u8; 16] = [1, 2, 0, 0, 0, 0, 0, 5, 80, 0, 0, 0, 77, 77, 77, 7];
        let _ = fs::remove_file(t.native("f"));
        let dir = crate::sys::windows::open_dir_follow(&t.native("")).unwrap();
        let file = crate::sys::windows::create_private_at(&dir, &Text::from("f"), true).unwrap();
        (&file).write_all(b"old").unwrap();
        let own = owner(&FileRights::of(&file).unwrap());
        match N.get() {
            0 => {
                put(&file, &[(1, 0, 2, &NOBODY), (0, 0, 0x1f_01ff, &own), (0, 0, 0x12_0089, &USERS)], true).unwrap();
                vec![vec!["access list"]]
            }
            1 => {
                // (0x10: handed down by a folder)
                put(&file, &[(0, 0x10, 0x1f_01ff, &own), (0, 0x10, 0x12_00a9, &NOBODY)], false).unwrap();
                put_low(&file).unwrap();
                vec![vec!["label"], vec!["access list"]]
            }
            // a list that lets the owner delete it, and nobody read it
            _ => {
                put(&file, &[(0, 0, 0x13_0080, &own)], true).unwrap();
                vec![]
            }
        }
    }

    thread_local! {
        static N: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    }

    /// The new file has the rights of the old one, whatever its folder hands
    /// down and the job asks for; one step that fails is enough to leave the
    /// old file where it is, or for a file that is for its owner alone.
    #[cfg(any(target_os = "linux", target_os = "android", windows))]
    #[test]
    fn a_new_file_has_the_rights_of_the_one_it_replaces() {
        use crate::sys::rights::{REFUSE, TRIED};
        let t = TempTree::new("local-rights");
        let p = LocalProvider::new();
        for n in 0..3 {
            N.set(n);
            let steps = old_files(&t);
            let old = rights_of(&t, "f");
            t.file("plain", b"");
            assert_ne!(old, rights_of(&t, "plain"), "{n}: nothing to see");
            assert_eq!(replaced(&t, &p, Rights::Keep).unwrap(), None, "{n}");
            assert_eq!(rights_of(&t, "f"), old, "{n}");
            assert_eq!(fs::metadata(t.native("f")).unwrap().len(), 3);
            // (a step that says it is done, and is not: it is read back; a
            // list brings its mode with it)
            let quiet = ["~mode", "~group", "~system.posix_acl_access", "~label", "~access list"];
            let quiet = quiet.into_iter().filter(|q| steps.iter().any(|s| q[1..] == *s[0]) && !(cfg!(unix) && n > 0 && *q == "~mode")).map(|q| vec![q, &q[1..]]);
            // (and one that failed when it was done)
            let late = ["!mode", "!system.posix_acl_access", "!access list"].into_iter().filter(|q| steps.iter().any(|s| q[1..] == *s[0])).map(|q| vec![q, &q[1..]]);
            let all: Vec<Vec<&str>> = steps.iter().map(|s| vec![s[0], s[0]]).chain(quiet).chain(late).collect();
            for how in all {
                let lost = &how[1..];
                old_files(&t);
                let before = names(&p, &t.root);
                REFUSE.set(how[0]);
                TRIED.take();
                let e = replaced(&t, &p, Rights::Keep).unwrap_err();
                // first what narrows, then the lists, then the mode, and
                // nothing more after a step that failed
                let stage = |step: &str| match step {
                    "mode" => 2,
                    "system.posix_acl_access" | "access list" => 1,
                    _ => 0,
                };
                let tried = TRIED.take();
                assert!(tried.iter().all(|step| stage(step) <= stage(lost[0])), "{n} {how:?}: {tried:?}");
                assert_eq!((e.code.as_str(), e.path, e.detail.as_deref()), (RIGHTS_NOT_KEPT, Some(t.path("f")), Some(lost[0])), "{n}");
                assert_eq!((rights_of(&t, "f"), names(&p, &t.root)), (old.clone(), before), "{n} {lost:?}");
                assert_eq!(replaced(&t, &p, Rights::OwnerOnly).unwrap().as_deref(), Some(lost[0]), "{n}");
                REFUSE.set("");
                let now = rights_of(&t, "f");
                #[cfg(windows)]
                assert!(crate::sys::rights::tests::is_owner_alone(&now), "{n} {lost:?}: {now:?}");
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    let mode = fs::metadata(t.native("f")).unwrap().permissions().mode() & 0o7777;
                    assert_eq!(mode, [0o700, 0o600, 0o400][n], "{n} {lost:?}");
                    assert!(!crate::sys::rights::tests::has_list(&now), "{n} {lost:?}");
                }
            }
        }
    }

    /// While it is written the new file is for its owner alone, and rights
    /// that change until the last moment are not taken for the old ones.
    #[cfg(any(target_os = "linux", target_os = "android", windows))]
    #[test]
    fn rights_that_change_meanwhile() {
        let t = TempTree::new("local-rights-late");
        let p = LocalProvider::new();
        N.set(1);
        old_files(&t);
        let mut w = over(&p, &t.path("f"), Rights::Keep).unwrap();
        let part = rights_of(&t, "f.connav-part");
        #[cfg(windows)]
        assert!(crate::sys::rights::tests::is_private(&part), "{part:?}");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(t.native("f.connav-part")).unwrap().permissions().mode() & 0o777, 0o600, "{part:?}");
        }
        assert_eq!(w.keep_rights().unwrap(), None);
        // (the same file with the same bytes and time)
        N.set(0);
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            let f = fs::OpenOptions::new().access_mode(0x4_0000).open(t.native("f")).unwrap();
            crate::sys::rights::tests::put(&f, &[(0, 0, 0x13_0080, &crate::sys::rights::tests::owner(&part))], true).unwrap();
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(t.native("f"), fs::Permissions::from_mode(0o600)).unwrap();
        }
        let now = rights_of(&t, "f");
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!((e.code.as_str(), e.detail.as_deref()), (CHANGED, Some("the file was written to, or its rights or its names were changed")));
        assert_eq!((rights_of(&t, "f"), names(&p, &t.root)), (now, vec!["f".to_string()]));
    }

    /// The rights of the old file are changed at the last moment, through a
    /// handle or a name that was there before: the new file does not take its
    /// place with the ones it had until then.
    #[cfg(any(target_os = "linux", target_os = "android", windows))]
    #[test]
    fn rights_that_change_at_the_last_moment() {
        let t = TempTree::new("local-rights-last");
        let p = LocalProvider::new();
        N.set(1);
        // (on Linux what has the name after the step is the new file)
        for at in if cfg!(windows) { &["before", "after"][..] } else { &["before"] } {
            old_files(&t);
            let mut w = over(&p, &t.path("f"), Rights::Keep).unwrap();
            assert_eq!(w.keep_rights().unwrap(), None);
            #[cfg(windows)]
            let narrow = {
                use std::os::windows::fs::OpenOptionsExt;
                let f = fs::OpenOptions::new().access_mode(0x4_0000).share_mode(7).open(t.native("f")).unwrap();
                let own = crate::sys::rights::tests::owner(&rights_of(&t, "f"));
                move || crate::sys::rights::tests::put(&f, &[(0, 0, 0x1f_01ff, &own)], true).unwrap()
            };
            #[cfg(unix)]
            let narrow = {
                use std::os::unix::fs::PermissionsExt;
                let f = t.native("f");
                move || fs::set_permissions(&f, fs::Permissions::from_mode(0o600)).unwrap()
            };
            on_seam(at, move |_| narrow());
            if at == &"before" && cfg!(windows) {
                on_seam("after", |_| ());
            }
            let e = w.commit(&Attrs::default()).unwrap_err();
            // (the new file had not come to the name)
            assert_eq!(seams_left().len(), usize::from(at == &"before" && cfg!(windows)), "{at}");
            assert_eq!((e.code.as_str(), e.detail.as_deref()), (CHANGED, Some("its rights were changed")), "{at}");
            assert_eq!((t.read("f"), names(&p, &t.root)), (b"old".to_vec(), vec!["f".to_string()]), "{at}");
            #[cfg(windows)]
            assert!(crate::sys::rights::tests::is_owner_alone(&rights_of(&t, "f")), "{at}");
            #[cfg(unix)]
            assert!(is_shut(&t, &Text::from("f")));
        }
    }

    /// Where every file has a list of NFS version 4 no file is known to be for
    /// its owner alone. (No server in a test: every file of this thread says
    /// it has one, and nothing can be taken from it.)
    #[cfg(any(target_os = "linux", target_os = "android"))]
    #[test]
    fn a_list_that_is_not_read_is_no_yes() {
        use crate::sys::rights::{EVERY, REFUSE};
        use std::os::unix::fs::PermissionsExt;
        let t = TempTree::new("local-rights-nfs");
        let p = LocalProvider::new();
        for name in ["system.nfs4_acl", "system.cifs_acl"] {
            t.file("f", b"old");
            fs::set_permissions(t.native("f"), fs::Permissions::from_mode(0o600)).unwrap();
            EVERY.set((name, b"a list"));
            // (it is the same list, so nothing is missing)
            assert_eq!(replaced(&t, &p, Rights::Keep).unwrap(), None);
            t.file("f", b"old");
            let own = fs::metadata(t.native("f")).unwrap().permissions().mode();
            let mut w = over(&p, &t.path("f"), Rights::OwnerOnly).unwrap();
            fs::set_permissions(t.native("f"), fs::Permissions::from_mode(0o744)).unwrap();
            REFUSE.set("group");
            let e = w.keep_rights().unwrap_err();
            REFUSE.set("");
            EVERY.set(("", b""));
            assert_eq!((e.code.as_str(), e.detail.as_deref()), (RIGHTS_NOT_KEPT, Some("mode")), "{name} {own:o}");
            // (nothing of it was changed: it has not the `x` of the old one)
            assert!(is_shut(&t, &Text::from("f.connav-part")), "{name}");
            w.abort();
            assert_eq!((t.read("f"), names(&p, &t.root)), (b"old".to_vec(), vec!["f".to_string()]), "{name}");
        }
    }

    /// A file whose name was free, for its owner alone: whatever its folder
    /// hands down and the job asks for.
    #[cfg(any(target_os = "linux", target_os = "android", windows))]
    #[test]
    fn a_new_file_for_its_owner_alone() {
        let t = TempTree::new("local-rights-new");
        let p = LocalProvider::new();
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            let dir = fs::OpenOptions::new().access_mode(0x6_0000).custom_flags(0x0200_0000).open(t.native("")).unwrap();
            crate::sys::rights::tests::put(&dir, &[(0, 3, 0x1f_01ff, &[1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])], true).unwrap();
        }
        #[cfg(unix)]
        {
            let dir = File::open(t.native("")).unwrap();
            let all = u32::MAX;
            let list = [(1, 7, all), (2, 7, 4321), (4, 7, all), (16, 7, all), (32, 7, all)];
            if let Err(e) = crate::sys::rights::tests::put_list(&dir, true, &list) {
                eprintln!("no access lists here: {e}");
            }
        }
        let ctl = Control::new();
        let new = |rights, mode| {
            let options = WriteOptions { rights: Some(rights), unix_mode: mode, ..WriteOptions::default() };
            let mut w = p.open_write(&t.path("f"), &options, &ctl).unwrap();
            w.write(b"new").unwrap();
            assert!(is_shut(&t, &Text::from("f.connav-part")));
            w
        };
        for (mode, _own) in [(None, 0o600), (Some(0o777), 0o700), (Some(0o464), 0o400), (Some(0o600), 0o600)] {
            let mut w = new(Rights::OwnerOnly, mode);
            assert_eq!(w.keep_rights().unwrap(), None);
            w.commit(&Attrs { mode: Some(0o666), ..Attrs::default() }).unwrap();
            assert_eq!(t.read("f"), b"new");
            let now = rights_of(&t, "f");
            #[cfg(windows)]
            assert!(crate::sys::rights::tests::is_owner_alone(&now), "{now:?}");
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                assert_eq!(fs::metadata(t.native("f")).unwrap().permissions().mode() & 0o7777, _own);
                assert!(!crate::sys::rights::tests::has_list(&now), "{now:?}");
            }
            fs::remove_file(t.native("f")).unwrap();
        }
        // there is nothing to keep
        let mut w = new(Rights::Keep, None);
        assert_eq!(w.keep_rights().unwrap_err().code.as_str(), RIGHTS_NOT_KEPT);
        w.abort();
        // it is not certain (the list of a server, on Linux)
        #[cfg(unix)]
        {
            let mut w = new(Rights::OwnerOnly, None);
            crate::sys::rights::EVERY.set(("system.nfs4_acl", b"a list"));
            let e = w.keep_rights().unwrap_err();
            crate::sys::rights::EVERY.set(("", b""));
            assert_eq!((e.code.as_str(), e.path, e.detail.as_deref()), (RIGHTS_NOT_KEPT, Some(t.path("f")), Some("access list")));
            w.abort();
        }
        assert_eq!(names(&p, &t.root), Vec::<String>::new());
    }

    /// Who opened the old file before can change its rights until it is gone,
    /// also after the last look: the new file gets that too, but only when it
    /// has the rights of the old one and not less.
    #[cfg(windows)]
    #[test]
    fn rights_that_change_after_the_last_look() {
        use crate::sys::rights::tests::{is_owner_alone, owner, put};
        use std::os::windows::fs::OpenOptionsExt;
        let t = TempTree::new("local-rights-gone");
        let p = LocalProvider::new();
        N.set(1);
        for (how, refuse) in [(Rights::Keep, ""), (Rights::OwnerOnly, ""), (Rights::OwnerOnly, "access list")] {
            old_files(&t);
            let f = fs::OpenOptions::new().access_mode(0x4_0000).share_mode(7).open(t.native("f")).unwrap();
            let own = owner(&rights_of(&t, "f"));
            let mut w = over(&p, &t.path("f"), how).unwrap();
            crate::sys::rights::REFUSE.set(refuse);
            assert_eq!(w.keep_rights().unwrap().as_deref(), Some(refuse).filter(|r| !r.is_empty()));
            crate::sys::rights::REFUSE.set("");
            // (S-1-1-0 may read: wider than the owner alone)
            let list = [(0, 0, 0x1f_01ff, own), (0, 0, 0x12_0089, vec![1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])];
            let with: Vec<(u8, u8, u32, &[u8])> = list.iter().map(|(a, b, c, sid)| (*a, *b, *c, &sid[..])).collect();
            let shown = t.native("shown");
            fs::write(&shown, b"").unwrap();
            put(&fs::OpenOptions::new().access_mode(0x4_0000).open(&shown).unwrap(), &with, true).unwrap();
            // (the old file has this label too; the list lets its owner set it)
            crate::sys::rights::tests::put_low(&fs::OpenOptions::new().access_mode(0x8_0000).open(&shown).unwrap()).unwrap();
            on_seam("last", move |_| {
                let with: Vec<(u8, u8, u32, &[u8])> = list.iter().map(|(a, b, c, sid)| (*a, *b, *c, &sid[..])).collect();
                put(&f, &with, true).unwrap();
            });
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(seams_left(), Vec::<&str>::new());
            assert_eq!(t.read("f"), b"new");
            let now = rights_of(&t, "f");
            if refuse.is_empty() {
                assert_eq!(now, rights_of(&t, "shown"));
            } else {
                assert!(is_owner_alone(&now), "{now:?}");
            }
        }
    }

    /// When what was changed at the end cannot be put on the new file, that is
    /// said: it is for its owner alone, or what else it has.
    #[cfg(windows)]
    #[test]
    fn a_late_change_that_cannot_be_put_on() {
        use crate::sys::rights::tests::{is_owner_alone, is_private, put, put_label};
        use crate::sys::rights::{ALONE_FAILS, REFUSE};
        use std::os::windows::fs::OpenOptionsExt;
        let t = TempTree::new("local-rights-late");
        let p = LocalProvider::new();
        N.set(1);
        const ALL: &[u8] = &[1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0];
        // (what is changed, the step that is refused, "for its owner alone" too)
        for (what, refuse, alone_too, code, detail) in [
            ("list", "", false, "", ""),
            ("list", "access list", false, "owner-only", "access list"),
            ("label", "label", false, "owner-only", "label"),
            ("label", "label", true, RIGHTS_NOT_KEPT, "the new file has the name; it has the rights of the old one before they were changed at the end (label)"),
            ("list", "access list", true, RIGHTS_NOT_KEPT, "the new file has the name; it has other rights than the old one (access list)"),
        ] {
            old_files(&t);
            let f = fs::OpenOptions::new().access_mode(0xC_0000).share_mode(7).open(t.native("f")).unwrap();
            let before = rights_of(&t, "f");
            let mut w = over(&p, &t.path("f"), Rights::Keep).unwrap();
            assert_eq!(w.keep_rights().unwrap(), None);
            on_seam("last", move |_| {
                if what == "list" {
                    put(&f, &[(0, 0, 0x1f_01ff, ALL)], true).unwrap();
                } else {
                    put_label(&f, 0x20).unwrap();
                }
                REFUSE.set(refuse);
                ALONE_FAILS.set(alone_too);
            });
            let told = w.commit_and_tell(&Attrs::default());
            REFUSE.set("");
            ALONE_FAILS.set(false);
            let told = told.unwrap();
            assert_eq!(told.as_ref().map_or("", |e| e.code.as_str()), code, "{what} {refuse}");
            assert_eq!(told.as_ref().and_then(|e| e.detail.as_deref()).unwrap_or(""), detail);
            assert_eq!(told.and_then(|e| e.path), Some(t.path("f")).filter(|_| !code.is_empty()));
            assert_eq!((t.read("f"), seams_left()), (b"new".to_vec(), vec![]));
            let now = rights_of(&t, "f");
            match (code, what) {
                ("owner-only", _) => assert!(is_owner_alone(&now), "{now:?}"),
                // (what a refused list leaves; only that is not made sure)
                (RIGHTS_NOT_KEPT, "list") => assert!(is_private(&now), "{now:?}"),
                (RIGHTS_NOT_KEPT, _) => assert_eq!(now, before),
                _ => assert_ne!(now, before),
            }
        }
    }

    /// Without `rights` too the part file is for its owner alone, and the
    /// whole one has what every new file of its folder has.
    #[test]
    fn a_part_file_is_for_its_owner_alone() {
        let t = TempTree::new("local-part-alone");
        let p = LocalProvider::new();
        #[cfg(windows)]
        let folders = {
            use crate::sys::rights::tests::put;
            // S-1-5-32-545, S-1-3-0 (who makes the file), S-1-1-0
            const USERS: [u8; 16] = [1, 2, 0, 0, 0, 0, 0, 5, 32, 0, 0, 0, 0x21, 2, 0, 0];
            const CREATOR: [u8; 12] = [1, 1, 0, 0, 0, 0, 0, 3, 0, 0, 0, 0];
            const ALL: [u8; 12] = [1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0];
            const EVERYTHING: u32 = 0x1f_01ff;
            // (0x1: to files, 0x2: to folders, 0x8: not to the folder itself)
            let lists: [&[(u8, u8, u32, &[u8])]; 4] = [
                &[(0, 3, EVERYTHING, &ALL)],
                &[(1, 9, 2, &USERS), (0, 0, EVERYTHING, &ALL), (0, 9, 0x1000_0000, &CREATOR), (0, 3, 0x12_0089, &USERS)],
                // nothing for a file: the system gives what it gives then
                &[(0, 0, EVERYTHING, &ALL)],
                &[(0, 2, EVERYTHING, &ALL)],
            ];
            for (i, list) in lists.iter().enumerate() {
                use std::os::windows::fs::OpenOptionsExt;
                t.dir(&format!("d{i}"));
                // (the flag to open a folder)
                let dir = fs::OpenOptions::new().access_mode(0x6_0000).custom_flags(0x0200_0000).open(t.native(&format!("d{i}"))).unwrap();
                put(&dir, list, i != 1).unwrap();
            }
            vec!["", "d0/", "d1/", "d2/", "d3/"]
        };
        #[cfg(unix)]
        let folders = vec![""];
        for dir in folders {
            t.file(&format!("{dir}plain"), b"");
            t.file(&format!("{dir}over"), b"old");
            for (name, mode) in [("new", WriteMode::Create), ("over", WriteMode::Replace)] {
                let at = t.path(&format!("{dir}{name}"));
                let mut w = p.open_write(&at, &WriteOptions { mode, ..WriteOptions::default() }, &Control::new()).unwrap();
                w.write(b"new").unwrap();
                assert!(is_shut(&t, &Text::from(format!("{dir}{name}.connav-part"))), "{dir}{name}");
                w.commit(&Attrs::default()).unwrap();
                assert_eq!(t.read(&format!("{dir}{name}")), b"new");
                assert_eq!(rights_of(&t, &format!("{dir}{name}")), rights_of(&t, &format!("{dir}plain")), "{dir}{name}");
            }
        }
    }

    /// A link has no rights to keep.
    #[test]
    fn a_link_has_no_rights() {
        let t = TempTree::new("local-rights-link");
        let p = LocalProvider::new();
        t.file("a", b"a");
        if p.link(LinkKind::Symbolic, &Text::from("a"), &t.path("f"), &Control::new()).is_err() {
            eprintln!("symbolic links are not permitted here: not tested");
            return;
        }
        let e = replaced(&t, &p, Rights::Keep).unwrap_err();
        assert_eq!((e.code.as_str(), e.detail.as_deref()), (RIGHTS_NOT_KEPT, Some("link")));
        assert!(p.stat(&t.path("f"), false, &Control::new()).unwrap().is_link());
        if cfg!(any(target_os = "linux", target_os = "android", windows)) {
            assert_eq!(replaced(&t, &p, Rights::OwnerOnly).unwrap().as_deref(), Some("link"));
            assert_eq!((t.read("f"), t.read("a")), (b"new".to_vec(), b"a".to_vec()));
            #[cfg(windows)]
            assert!(crate::sys::rights::tests::is_owner_alone(&rights_of(&t, "f")));
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                assert_eq!(fs::metadata(t.native("f")).unwrap().permissions().mode() & 0o7777, 0o600);
            }
        }
    }

    /// Windows: rights that may not be read cannot be kept, and the owner
    /// alone is what is left.
    #[cfg(windows)]
    #[test]
    fn rights_that_cannot_be_read() {
        use crate::sys::rights::tests::{is_owner_alone, put};
        let t = TempTree::new("local-rights-unread");
        let p = LocalProvider::new();
        t.file("f", b"old");
        {
            use std::os::windows::fs::OpenOptionsExt;
            let f = fs::OpenOptions::new().access_mode(0x4_0000).open(t.native("f")).unwrap();
            // the owner: to read the bytes and to delete, and not to ask who
            // may do what
            put(&f, &[(0, 0, 0x11_0089, &[1, 1, 0, 0, 0, 0, 0, 3, 4, 0, 0, 0])], true).unwrap();
        }
        let e = replaced(&t, &p, Rights::Keep).unwrap_err();
        assert_eq!((e.code.as_str(), e.detail.as_deref()), (RIGHTS_NOT_KEPT, Some("unread")));
        assert!(fs::read(t.native("f")).is_err() && names(&p, &t.root) == ["f"]);
        assert_eq!(replaced(&t, &p, Rights::OwnerOnly).unwrap().as_deref(), Some("unread"));
        assert_eq!(t.read("f"), b"new");
        assert!(is_owner_alone(&rights_of(&t, "f")));
    }

    /// A link at the name is known by its text, and it is the link that is
    /// replaced.
    #[test]
    fn a_link_is_replaced_when_it_holds_the_same_text() {
        let t = TempTree::new("local-replaces-link");
        let p = LocalProvider::new();
        let ctl = Control::new();
        t.file("a", b"a");
        t.file("b", b"b");
        let at = t.path("link");
        let make = |to: &str| p.link(LinkKind::Symbolic, &Text::from(to), &at, &ctl);
        if make("a").is_err() {
            eprintln!("symbolic links are not permitted here: not tested");
            return;
        }
        let seen = target_of(&p, &at);
        assert_eq!(seen.link, Some(Text::from("a")));
        let write = |want: &Target| {
            let only = WriteOptions { mode: WriteMode::Replace, replaces: Some(want.clone()), ..WriteOptions::default() };
            p.open_write(&at, &only, &ctl).and_then(|mut w| {
                w.write(b"new")?;
                w.commit(&Attrs::default())
            })
        };
        let other = Target { link: Some(Text::from("b")), ..seen.clone() };
        assert_eq!(write(&other).unwrap_err().code.as_str(), CHANGED);
        assert_eq!(write(&Target { link: None, ..seen.clone() }).unwrap_err().code.as_str(), CHANGED);
        write(&seen).unwrap();
        assert_eq!((t.read("a"), t.read("link")), (b"a".to_vec(), b"new".to_vec()));
        assert!(!p.stat(&at, false, &ctl).unwrap().is_link());
    }

    /// A viewer's reader says what the file was that its last call had open.
    #[test]
    fn a_reader_says_what_it_opened() {
        let t = TempTree::new("local-reader-facts");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let at = t.path("f");
        t.file("f", b"first");
        let is = |st: Option<Stat>| st.map(|st| (st.dev, st.ino, st.size, st.mtime_ns));
        let now = || is(p.stat(&at, false, &ctl).unwrap().stat);
        let mut r = p.open_view(&at, &ctl).unwrap();
        let first = now();
        assert_eq!(is(r.stat()), first);
        // replaced: until the next call it is still what was read last
        t.file("new", b"second one");
        p.rename(&t.path("new"), &at, true, &ctl).unwrap();
        assert_eq!(is(r.stat()), first);
        let mut buf = [0; 32];
        assert_eq!(r.read_at(0, &mut buf).unwrap(), 10);
        assert_eq!(is(r.stat()), now());
        assert_ne!(is(r.stat()), first);
        // written to: the same file with other facts
        let second = r.stat().unwrap();
        fs::write(t.native("f"), b"second one, longer").unwrap();
        r.refresh().unwrap();
        let third = r.stat().unwrap();
        assert_eq!((third.ino, third.size), (second.ino, Some(18)));
        // the name leads elsewhere: a link to another file is that file
        fs::remove_file(t.native("f")).unwrap();
        assert!(r.read_at(0, &mut buf).is_err());
        assert!(r.stat().is_none());
        // a reader that holds its file says the same
        t.file("f", b"held");
        assert_eq!(is(p.open_read(&at, &ctl).unwrap().stat()), now());
    }

    /// Why a way leads away (`why_led_away`): None only when it ends on this
    /// machine, at something or at a name that is missing.
    #[test]
    fn a_way_that_is_not_gone_to_its_end_is_not_known() {
        use crate::provider::reason;
        let t = TempTree::new("local-way");
        t.dir("d/shut");
        t.file("d/f", b"");
        for (rel, want) in [("d", None), ("d/f", None), ("d/none", None), ("none/a/b", None), ("d/f/below", None)] {
            assert_eq!(why_led_away(&t.path(rel)), want, "{rel}");
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::{symlink, PermissionsExt};
            // more names than the walk goes, and less than the system: this
            // way ends, and the walk does not say where
            let many = "./".repeat(1360);
            symlink(format!("{many}d"), t.native("l1")).unwrap();
            symlink(format!("{many}l1"), t.native("l2")).unwrap();
            assert_eq!(why_led_away(&t.path("l2")), None);
            symlink(format!("{many}l2"), t.native("l3")).unwrap();
            symlink(format!("{many}l3"), t.native("l4")).unwrap();
            assert!(fs::metadata(t.native("l4")).unwrap().is_dir());
            assert_eq!(why_led_away(&t.path("l4")), Some(reason::UNKNOWN));
            symlink("circle", t.native("circle")).unwrap();
            assert_eq!(why_led_away(&t.path("circle")), Some(reason::UNKNOWN));
            symlink("nowhere", t.native("dangling")).unwrap();
            assert_eq!(why_led_away(&t.path("dangling")), None);
            if crate::sys::unix::euid() != 0 {
                let give = |mode| fs::set_permissions(t.native("d/shut"), fs::Permissions::from_mode(mode)).unwrap();
                give(0);
                let said = why_led_away(&t.path("d/shut/a"));
                let itself = why_led_away(&t.path("d/shut"));
                give(0o700);
                assert_eq!((said, itself), (Some(reason::UNKNOWN), None));
            }
        }
        #[cfg(windows)]
        {
            let many = ".\\".repeat(1400);
            let root = t.path("").to_string_lossy();
            let root = root.trim_end_matches('\\');
            let ways = [("j1", "d"), ("j2", "j1"), ("j3", "j2"), ("j4", "j3")];
            let _unlink: Vec<_> = ways
                .iter()
                .map(|(at, to)| {
                    crate::sys::windows::create_raw_junction(&format!("\\??\\{root}\\{many}{to}"), &t.native(at)).unwrap();
                    Unlink(t.native(at))
                })
                .collect();
            assert_eq!(why_led_away(&t.path("j1")), None);
            assert_eq!(why_led_away(&t.path("j4")), Some(reason::UNKNOWN));
        }
    }

    /// Takes a link away when it goes.
    #[cfg(windows)]
    struct Unlink(PathBuf);

    #[cfg(windows)]
    impl Drop for Unlink {
        fn drop(&mut self) {
            let _ = fs::remove_dir(&self.0);
        }
    }

    #[test]
    fn writers() {
        let t = TempTree::new("local-write");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let target = t.path("out.bin");
        let part = t.path("out.bin.connav-part");

        // nothing has the real name before commit
        let mut w = p.open_write(&target, &WriteOptions::default(), &ctl).unwrap();
        w.write(b"first ").unwrap();
        w.write(b"version").unwrap();
        assert_eq!(p.stat(&target, false, &ctl).unwrap_err().code, Code::NotFound);
        assert!(p.stat(&part, false, &ctl).is_ok());
        let when = 1_600_000_000_123_456_700i128;
        w.commit(&Attrs { mtime_ns: Some(when), ..Attrs::default() }).unwrap();
        let st = p.stat(&target, false, &ctl).unwrap().stat.unwrap();
        assert_eq!(st.size, Some(13));
        assert_eq!(st.mtime_ns, Some(when));
        assert_eq!(p.stat(&part, false, &ctl).unwrap_err().code, Code::NotFound);

        // Create refuses a target that is there; Replace takes its place
        let e = p.open_write(&target, &WriteOptions::default(), &ctl).err().unwrap();
        assert_eq!(e.code, Code::Exists);
        let replace = WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() };
        let mut w = p.open_write(&target, &replace, &ctl).unwrap();
        w.write(b"second").unwrap();
        // the old content is there until commit
        assert_eq!(p.stat(&target, false, &ctl).unwrap().stat.unwrap().size, Some(13));
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"second");

        // abort and drop leave nothing
        let mut w = p.open_write(&t.path("gone.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"x").unwrap();
        w.abort();
        let mut w = p.open_write(&t.path("gone2.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"x").unwrap();
        drop(w);
        assert_eq!(names(&p, &t.root), vec!["out.bin"]);

        // Append writes after the end; abort cuts back
        let append = WriteOptions { mode: WriteMode::Append, ..WriteOptions::default() };
        let mut w = p.open_write(&target, &append, &ctl).unwrap();
        w.write(b"+more").unwrap();
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"second+more");
        let mut w = p.open_write(&target, &append, &ctl).unwrap();
        w.write(b"+junk").unwrap();
        w.abort();
        assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"second+more");

        // a target whose folder is missing fails at open
        let e = p.open_write(&t.path("no/such/file"), &WriteOptions::default(), &ctl).err().unwrap();
        assert_eq!(e.code, Code::NotFound);
    }

    #[test]
    fn folders_rename_remove() {
        let t = TempTree::new("local-ops");
        let p = LocalProvider::new();
        let ctl = Control::new();
        p.mkdir(&t.path("d"), &ctl).unwrap();
        assert_eq!(p.mkdir(&t.path("d"), &ctl).unwrap_err().code, Code::Exists);
        assert_eq!(p.mkdir(&t.path("x/y"), &ctl).unwrap_err().code, Code::NotFound);
        t.file("d/f", b"1");
        t.file("g", b"22");
        assert_eq!(p.rmdir(&t.path("d"), &ctl).unwrap_err().code, Code::NotEmpty);
        assert_eq!(p.remove(&t.path("d"), &ctl).unwrap_err().code, Code::IsADirectory);

        // without replace an existing target is an error and both stay
        let e = p.rename(&t.path("g"), &t.path("d/f"), false, &ctl).unwrap_err();
        assert_eq!(e.code, Code::Exists);
        assert_eq!(e.path, Some(t.path("d/f")));
        assert_eq!(fs::read(native(&t.path("d/f")).unwrap()).unwrap(), b"1");
        p.rename(&t.path("g"), &t.path("d/f"), true, &ctl).unwrap();
        assert_eq!(fs::read(native(&t.path("d/f")).unwrap()).unwrap(), b"22");
        assert_eq!(p.rename(&t.path("g"), &t.path("h"), false, &ctl).unwrap_err().code, Code::NotFound);

        p.rename(&t.path("d"), &t.path("e"), false, &ctl).unwrap();
        p.remove(&t.path("e/f"), &ctl).unwrap();
        assert_eq!(p.remove(&t.path("e/f"), &ctl).unwrap_err().code, Code::NotFound);
        p.rmdir(&t.path("e"), &ctl).unwrap();
        assert!(names(&p, &t.root).is_empty());
    }

    #[test]
    fn attributes() {
        let t = TempTree::new("local-attrs");
        t.file("f", b"x");
        t.dir("d");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let (m, a) = (1_500_000_000_000_000_000i128, 1_400_000_000_500_000_000i128);
        for name in ["f", "d"] {
            let attrs = Attrs { mtime_ns: Some(m), atime_ns: Some(a), ..Attrs::default() };
            p.set_attrs(&t.path(name), &attrs, true, &ctl).unwrap();
            let st = p.stat(&t.path(name), false, &ctl).unwrap().stat.unwrap();
            assert_eq!(st.mtime_ns, Some(m), "{name}");
            assert_eq!(st.atime_ns, Some(a), "{name}");
        }
        #[cfg(unix)]
        {
            p.set_attrs(&t.path("f"), &Attrs { mode: Some(0o640), ..Attrs::default() }, true, &ctl).unwrap();
            assert_eq!(p.stat(&t.path("f"), false, &ctl).unwrap().stat.unwrap().mode.unwrap() & 0o777, 0o640);
        }
        #[cfg(windows)]
        {
            // read-only and hidden
            p.set_attrs(&t.path("f"), &Attrs { win_attrs: Some(0x1 | 0x2), ..Attrs::default() }, true, &ctl).unwrap();
            let e = p.stat(&t.path("f"), false, &ctl).unwrap();
            assert_eq!(e.flags & HIDDEN, HIDDEN);
            let st = e.stat.unwrap();
            assert_eq!(st.attrs & 0x3, 0x3);
            assert_eq!(st.mode.unwrap(), S_IFREG | 0o444);
            p.set_attrs(&t.path("f"), &Attrs { win_attrs: Some(0x80), ..Attrs::default() }, true, &ctl).unwrap();
        }
        let space = p.space(&t.root, &ctl).unwrap();
        assert!(space.total.unwrap() > 0 && space.free.unwrap() <= space.total.unwrap());
    }

    #[test]
    fn walk_enters_folders_and_not_links() {
        let t = TempTree::new("local-walk");
        t.dir("a");
        t.dir("a/b");
        t.file("a/b/deep.txt", b"");
        t.file("a/one.txt", b"");
        t.file("top.txt", b"");
        t.dir("outside");
        t.file("outside/secret", b"");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let linked = p.link(LinkKind::Symbolic, &t.path("outside"), &t.path("a/link"), &ctl).is_ok();
        let mut log: Vec<String> = Vec::new();
        let rel = |path: &Text| path.to_string_lossy()[t.root.to_string_lossy().len() + 1..].replace('\\', "/");
        p.walk(&t.path("a"), &WalkOptions::default(), &ctl, &mut |v| {
            log.push(match v {
                Visit::Enter { path, .. } => format!("enter {}", rel(path)),
                Visit::Item { path, .. } => format!("item {}", rel(path)),
                Visit::Leave { path, .. } => format!("leave {}", rel(path)),
                Visit::Failed { path, .. } => format!("failed {}", rel(path)),
            });
            Flow::Continue
        })
        .unwrap();
        // the order inside a folder is the system's: compare as a set, and
        // the nesting by position
        let pos = |s: &str| log.iter().position(|l| l == s).unwrap_or_else(|| panic!("{s} missing in {log:?}"));
        assert!(pos("enter a/b") < pos("item a/b/deep.txt"));
        assert!(pos("item a/b/deep.txt") < pos("leave a/b"));
        pos("item a/one.txt");
        if linked {
            pos("item a/link");
            assert!(!log.iter().any(|l| l.contains("secret")), "{log:?}");
        }
        assert_eq!(log.len(), 4 + linked as usize);

        // Skip stays out, Stop ends
        let mut seen = Vec::new();
        p.walk(&t.root, &WalkOptions::default(), &ctl, &mut |v| match v {
            Visit::Enter { .. } => Flow::Skip,
            Visit::Item { path, .. } => {
                seen.push(rel(path));
                Flow::Continue
            }
            _ => Flow::Continue,
        })
        .unwrap();
        assert_eq!(seen, vec!["top.txt"]);
        let mut count = 0;
        p.walk(&t.root, &WalkOptions::default(), &ctl, &mut |_| {
            count += 1;
            Flow::Stop
        })
        .unwrap();
        assert_eq!(count, 1);
    }

    #[test]
    fn names_that_are_not_unicode() {
        let t = TempTree::new("local-odd");
        #[cfg(unix)]
        let name = Text::from_bytes(b"bad\xff\xfe name.txt");
        #[cfg(windows)]
        let name = Text::from_wide(&[0x62, 0xD800, 0x64, 0x2E, 0x74]);
        let p = LocalProvider::new();
        let ctl = Control::new();
        let path = p.join(&t.root, &name);
        let made = fs::write(native(&path).unwrap(), b"payload");
        if let Err(e) = &made {
            eprintln!("names_that_are_not_unicode: this file system refuses the name ({e}), skipped");
            return;
        }
        let mut listed = Vec::new();
        p.list(&t.root, &ctl, &mut |e| {
            listed.push(e.name);
            Ok(())
        })
        .unwrap();
        assert_eq!(listed, vec![name.clone()]);
        assert!(name.to_str().is_none());
        // the listed name, passed back, opens the same file
        let again = p.join(&t.root, &listed[0]);
        let mut r = p.open_read(&again, &ctl).unwrap();
        let mut buf = [0u8; 16];
        let n = r.read_at(0, &mut buf).unwrap();
        assert_eq!(&buf[..n], b"payload");
        assert_eq!(p.stat(&again, false, &ctl).unwrap().name, name);
        p.remove(&again, &ctl).unwrap();
    }

    #[test]
    fn long_paths() {
        let t = TempTree::new("local-long");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let part = Text::from("a-folder-name-of-fifty-characters-0123456789-abcdef");
        let mut dir = t.root.clone();
        for _ in 0..8 {
            dir = p.join(&dir, &part);
            p.mkdir(&dir, &ctl).unwrap();
        }
        assert!(dir.len() > 400, "{}", dir.len());
        let file = p.join(&dir, &Text::from("deep file.txt"));
        let mut w = p.open_write(&file, &WriteOptions::default(), &ctl).unwrap();
        w.write(b"deep").unwrap();
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(names(&p, &dir), vec!["deep file.txt"]);
        assert_eq!(p.stat(&file, false, &ctl).unwrap().stat.unwrap().size, Some(4));
        let mut r = p.open_view(&file, &ctl).unwrap();
        let mut buf = [0u8; 8];
        assert_eq!(r.read_at(0, &mut buf).unwrap(), 4);
        p.rename(&file, &p.join(&dir, &Text::from("renamed")), false, &ctl).unwrap();
        p.remove(&p.join(&dir, &Text::from("renamed")), &ctl).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn a_name_means_itself_on_windows() {
        // a trailing dot and a device name: Win32 would open "odd" and NUL
        let t = TempTree::new("local-verbatim");
        let p = LocalProvider::new();
        let ctl = Control::new();
        for name in ["odd.", "nul", "trail "] {
            let path = p.join(&t.root, &Text::from(name));
            let mut w = p.open_write(&path, &WriteOptions::default(), &ctl).unwrap();
            w.write(name.as_bytes()).unwrap();
            w.commit(&Attrs::default()).unwrap();
        }
        assert_eq!(names(&p, &t.root), vec!["nul", "odd.", "trail "]);
        for name in ["odd.", "nul", "trail "] {
            let path = p.join(&t.root, &Text::from(name));
            let e = p.stat(&path, false, &ctl).unwrap();
            assert_eq!(e.stat.unwrap().size, Some(name.len() as u64), "{name}");
            let mut r = p.open_view(&path, &ctl).unwrap();
            let mut buf = [0u8; 8];
            let n = r.read_at(0, &mut buf).unwrap();
            assert_eq!(&buf[..n], name.as_bytes());
            p.remove(&path, &ctl).unwrap();
        }
        assert!(names(&p, &t.root).is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn an_entry_that_cannot_be_read() {
        // a folder that may be listed but not entered: names without stats
        use std::os::unix::fs::PermissionsExt;
        let t = TempTree::new("local-noperm");
        t.dir("closed");
        t.file("closed/inside.txt", b"x");
        t.dir("closed/sub");
        let closed = native(&t.path("closed")).unwrap();
        fs::set_permissions(&closed, fs::Permissions::from_mode(0o444)).unwrap();
        let p = LocalProvider::new();
        let got = p.list(&t.path("closed"), &Control::new(), &mut |_| Ok(()));
        let root = fs::metadata(closed.join("inside.txt")).is_ok();
        if root {
            eprintln!("an_entry_that_cannot_be_read: running as root, rights do not apply, skipped");
        } else {
            got.unwrap();
            let e = entry(&p, &t.path("closed"), "inside.txt");
            assert!(e.stat.is_none());
            assert_eq!(e.flags & DIR, 0);
            let d = entry(&p, &t.path("closed"), "sub");
            assert!(d.stat.is_none());
            assert_eq!(d.flags & DIR, DIR); // the directory told the kind
            // a folder that may not be listed at all
            fs::set_permissions(&closed, fs::Permissions::from_mode(0o000)).unwrap();
            let e = p.list(&t.path("closed"), &Control::new(), &mut |_| Ok(())).unwrap_err();
            assert_eq!(e.code, Code::Permission);
            assert_eq!(e.errno, libc::EACCES);
        }
        fs::set_permissions(&closed, fs::Permissions::from_mode(0o755)).unwrap();
    }

    // -- only a regular file is read ------------------------------------------

    #[cfg(unix)]
    #[test]
    fn a_pipe_is_refused_and_never_waited_for() {
        let t = TempTree::new("local-fifo");
        let made = std::process::Command::new("mkfifo").arg(t.native("pipe")).status().expect("mkfifo runs");
        assert!(made.success());
        std::os::unix::fs::symlink("pipe", t.native("to-pipe")).unwrap();
        t.file("shown", b"data");
        let (pipe, link, shown) = (t.path("pipe"), t.path("to-pipe"), t.path("shown"));
        let swap = (t.native("shown"), t.native("pipe2"));
        // on a thread: an open that waits for a writer would wait for ever
        let (tell, told) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let p = LocalProvider::new();
            let ctl = Control::new();
            let mut codes = Vec::new();
            for path in [&pipe, &link, &Text::from("/dev/null"), &Text::from("/dev/zero")] {
                codes.push(p.open_read(path, &ctl).err().map(|e| e.code));
                codes.push(p.open_view(path, &ctl).err().map(|e| e.code));
            }
            // a file that becomes a pipe under a viewer
            let mut r = p.open_view(&shown, &ctl).unwrap();
            let mut buf = [0u8; 8];
            assert_eq!(r.read_at(0, &mut buf).unwrap(), 4);
            fs::remove_file(&swap.0).unwrap();
            let made = std::process::Command::new("mkfifo").arg(&swap.0).status().unwrap();
            assert!(made.success());
            let _ = &swap.1;
            codes.push(r.read_at(0, &mut buf).err().map(|e| e.code));
            tell.send(codes).ok();
        });
        let codes = told.recv_timeout(Duration::from_secs(20)).expect("an open waits for the other end of a pipe");
        assert_eq!(codes, vec![Some(Code::Unsupported); 9]);
    }

    // -- a name too long for the suffix ------------------------------------------

    #[test]
    fn a_name_that_leaves_no_room_for_the_part_suffix() {
        let t = TempTree::new("local-longname");
        let p = LocalProvider::new();
        let ctl = Control::new();
        for len in [243usize, 244, 250, 255] {
            let name = "n".repeat(len);
            let target = p.join(&t.root, &Text::from(name.as_str()));
            let mut w = p.open_write(&target, &WriteOptions::default(), &ctl).unwrap_or_else(|e| panic!("{len}: {e}"));
            w.write(b"payload").unwrap();
            // nothing has the real name; the part file is found by its end
            let during = names(&p, &t.root);
            assert_eq!(during.len(), 1, "{len}");
            let part = &during[0];
            assert!(part.ends_with(PART_SUFFIX), "{len}: {part}");
            assert!(part.len() <= NAME_MAX, "{len}: {}", part.len());
            if len + PART_SUFFIX.len() <= NAME_MAX {
                assert_eq!(*part, format!("{name}{PART_SUFFIX}"));
            } else {
                assert!(part.len() <= len, "{len}: {}", part.len());
                let stem = len - PART_SUFFIX.len() - PART_RANDOM - 1;
                assert_eq!(part[..stem], name[..stem]);
                assert_eq!(&part[stem..stem + 1], "~");
                assert!(part[stem + 1..stem + 1 + PART_RANDOM].chars().all(|c| c.is_ascii_hexdigit()), "{part}");
            }
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(names(&p, &t.root), vec![name.clone()], "{len}");
            assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"payload");

            // Create still sees the target; Replace replaces; abort and
            // drop leave nothing
            assert_eq!(p.open_write(&target, &WriteOptions::default(), &ctl).err().unwrap().code, Code::Exists);
            let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
            w.write(b"second").unwrap();
            assert_eq!(names(&p, &t.root).len(), 2);
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"second");
            let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
            w.write(b"third").unwrap();
            w.abort();
            let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
            w.write(b"fourth").unwrap();
            drop(w);
            assert_eq!(names(&p, &t.root), vec![name.clone()], "{len}");
            assert_eq!(fs::read(native(&target).unwrap()).unwrap(), b"second");
            // one writer for a target, whatever the length of its name
            let a = p.open_write(&target, &replace(), &ctl).unwrap();
            let e = p.open_write(&target, &replace(), &ctl).err().expect("a second writer is refused");
            assert_eq!(e.code, Code::Busy, "{len}: {e}");
            assert_eq!(names(&p, &t.root).len(), 2, "{len}");
            a.abort();
            // and the target is free again
            p.open_write(&target, &replace(), &ctl).unwrap().abort();
            p.remove(&target, &ctl).unwrap();
            assert!(names(&p, &t.root).is_empty());
        }

        // a name of characters that count more than one: cut between two
        let name = if cfg!(windows) { "\u{1F600}".repeat(126) } else { "\u{e4}".repeat(127) };
        let units: usize = Text::from(name.as_str()).chars().map(name_units).sum();
        assert!(units + PART_SUFFIX.len() > NAME_MAX && units <= NAME_MAX, "{units}");
        let target = p.join(&t.root, &Text::from(name.as_str()));
        let mut w = p.open_write(&target, &WriteOptions::default(), &ctl).unwrap();
        w.write(b"odd").unwrap();
        let during = names(&p, &t.root);
        assert_eq!(during.len(), 1);
        assert!(during[0].ends_with(PART_SUFFIX) && !during[0].contains('\u{fffd}'), "{}", during[0]);
        let part_units: usize = Text::from(during[0].as_str()).chars().map(name_units).sum();
        assert!(part_units <= units, "{part_units} > {units}");
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(names(&p, &t.root), vec![name]);
    }

    // -- links are not followed where that was not asked for ---------------------

    /// Puts a link to the folder `target` at `at`: a symbolic link on Unix,
    /// a junction on Windows (which needs no privilege).
    fn folder_link(t: &TempTree, target: &str, at: &str) {
        #[cfg(unix)]
        std::os::unix::fs::symlink(t.native(target), t.native(at)).unwrap();
        #[cfg(windows)]
        t.junction(at, target);
    }

    fn listed(p: &LocalProvider, dir: &Text, nofollow: bool) -> Result<Vec<Entry>> {
        let mut out = Vec::new();
        let mut keep = |mut e: Entry| {
            // reading a folder moves the access times in it
            if let Some(st) = e.stat.as_mut() {
                st.atime_ns = None;
            }
            out.push(e);
            Ok(())
        };
        if nofollow {
            p.list_nofollow(dir, &Control::new(), &mut keep)?;
        } else {
            p.list(dir, &Control::new(), &mut keep)?;
        }
        out.sort_by(|a, b| a.name.cmp(&b.name));
        Ok(out)
    }

    #[test]
    fn a_folder_is_listed_without_following_its_name() {
        let t = TempTree::new("local-nofollow");
        t.dir("real");
        t.file("real/a.txt", b"12345");
        t.dir("real/sub");
        t.file("real/.dot", b"");
        t.dir("outside");
        t.file("outside/secret.txt", b"keep");
        folder_link(&t, "outside", "real/out");
        folder_link(&t, "real", "to-real");
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("nowhere", t.native("real/broken")).unwrap();
            std::os::unix::fs::symlink("a.txt", t.native("real/to-a")).unwrap();
        }
        let p = LocalProvider::new();
        // the same entries, value for value, as the listing by path
        let plain = listed(&p, &t.path("real"), false).unwrap();
        let careful = listed(&p, &t.path("real"), true).unwrap();
        assert_eq!(careful, plain);
        assert_eq!(careful.len(), if cfg!(unix) { 6 } else { 4 });
        let out = careful.iter().find(|e| e.name == Text::from("out")).unwrap();
        assert_eq!(out.flags & (LINK | DIR), LINK | DIR);
        // a link to a folder: listed by path, refused without following
        assert_eq!(listed(&p, &t.path("to-real"), false).unwrap(), plain);
        let e = listed(&p, &t.path("to-real"), true).unwrap_err();
        assert_eq!(e.code, Code::NotADirectory, "{e}");
        assert_eq!(e.path, Some(t.path("to-real")));
        let e = listed(&p, &t.path("real/out"), true).unwrap_err();
        assert_eq!(e.code, Code::NotADirectory, "{e}");
        // no folder at all
        assert_eq!(listed(&p, &t.path("real/a.txt"), true).unwrap_err().code, Code::NotADirectory);
        assert_eq!(listed(&p, &t.path("real/nothing"), true).unwrap_err().code, Code::NotFound);
        // an empty folder, and one that stops when asked
        assert!(listed(&p, &t.path("real/sub"), true).unwrap().is_empty());
        let ctl = Control::new();
        ctl.cancel();
        let e = p.list_nofollow(&t.path("real"), &ctl, &mut |_| Ok(())).unwrap_err();
        assert_eq!(e.code, Code::Cancelled);
        // many entries come whole (more than one buffer of the system's)
        t.dir("many");
        for i in 0..1500 {
            t.file(&format!("many/a-file-with-a-rather-long-name-to-fill-the-buffer-{i:05}.txt"), b"");
        }
        let many = listed(&p, &t.path("many"), true).unwrap();
        assert_eq!(many.len(), 1500);
        assert_eq!(many, listed(&p, &t.path("many"), false).unwrap());
    }

    #[test]
    fn a_folder_swapped_for_a_link_is_not_entered() {
        let t = TempTree::new("local-swap");
        t.dir("tree");
        t.dir("tree/sub");
        t.file("tree/sub/inside.txt", b"");
        t.dir("outside");
        t.file("outside/secret.txt", b"keep");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let rel = |path: &Text| path.to_string_lossy()[t.root.to_string_lossy().len() + 1..].replace('\\', "/");
        let mut log: Vec<String> = Vec::new();
        p.walk(&t.path("tree"), &WalkOptions::default(), &ctl, &mut |v| {
            match v {
                Visit::Enter { path, entry, .. } => {
                    assert_eq!(entry.flags & (DIR | LINK), DIR, "the listing said: a folder, no link");
                    // ... and before the walk reads it, somebody swaps it
                    fs::rename(t.native("tree/sub"), t.native("tree/sub.real")).unwrap();
                    folder_link(&t, "outside", "tree/sub");
                    log.push(format!("enter {}", rel(path)));
                }
                Visit::Item { path, .. } => log.push(format!("item {}", rel(path))),
                Visit::Leave { path, .. } => log.push(format!("leave {}", rel(path))),
                Visit::Failed { path, error } => log.push(format!("failed {} {}", rel(path), error.code.as_str())),
            }
            Flow::Continue
        })
        .unwrap();
        assert_eq!(log, vec!["enter tree/sub", "failed tree/sub not-a-directory", "leave tree/sub"]);
        assert_eq!(t.read("outside/secret.txt"), b"keep");

        // a start that is a link ends the walk; told to follow, it is walked
        let e = p.walk(&t.path("tree/sub"), &WalkOptions::default(), &ctl, &mut |_| Flow::Continue).unwrap_err();
        assert_eq!(e.code, Code::NotADirectory, "{e}");
        let mut seen = Vec::new();
        let follow = WalkOptions { follow_links: true, ..WalkOptions::default() };
        p.walk(&t.path("tree"), &follow, &ctl, &mut |v| {
            if let Visit::Item { path, .. } = v {
                seen.push(rel(path));
            }
            Flow::Continue
        })
        .unwrap();
        seen.sort();
        assert_eq!(seen, vec!["tree/sub.real/inside.txt", "tree/sub/secret.txt"]);
        // the link goes without what it points to
        #[cfg(unix)]
        p.remove(&t.path("tree/sub"), &ctl).unwrap();
        #[cfg(windows)]
        p.rmdir(&t.path("tree/sub"), &ctl).unwrap();
        assert_eq!(t.read("outside/secret.txt"), b"keep");
    }

    #[test]
    fn attributes_of_a_link_or_of_what_it_points_to() {
        let t = TempTree::new("local-linkattrs");
        t.file("f", b"x");
        t.dir("d");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let at = |s: i128| Some(s * 1_000_000_000);
        let (m0, m1, m2) = (at(1_500_000_000), at(1_400_000_000), at(1_300_000_000));
        let stat = |rel: &str| p.stat(&t.path(rel), false, &ctl).unwrap().stat.unwrap();
        for name in ["f", "d"] {
            p.set_attrs(&t.path(name), &Attrs { mtime_ns: m0, ..Attrs::default() }, true, &ctl).unwrap();
        }
        #[cfg(unix)]
        {
            for (target, link) in [("f", "to-f"), ("d", "to-d"), ("nowhere", "to-nothing")] {
                std::os::unix::fs::symlink(target, t.native(link)).unwrap();
            }
            p.set_attrs(&t.path("f"), &Attrs { mode: Some(0o644), ..Attrs::default() }, true, &ctl).unwrap();
            p.set_attrs(&t.path("d"), &Attrs { mode: Some(0o755), ..Attrs::default() }, true, &ctl).unwrap();
            for (target, link, was) in [("f", "to-f", 0o644), ("d", "to-d", 0o755)] {
                // not followed: the link's own times move; the target keeps
                // its mode and its times
                let own = Attrs { mode: Some(0o600), mtime_ns: m1, ..Attrs::default() };
                p.set_attrs(&t.path(link), &own, false, &ctl).unwrap();
                assert_eq!(stat(target).mode.unwrap() & 0o7777, was, "{target}");
                assert_eq!(stat(target).mtime_ns, m0, "{target}");
                assert_eq!(stat(link).mtime_ns, m1, "{link}");
                assert_eq!(stat(link).mode.unwrap() & S_IFMT, S_IFLNK);
                // followed: the target changes, the link's own time stays
                let there = Attrs { mode: Some(0o700), mtime_ns: m2, ..Attrs::default() };
                p.set_attrs(&t.path(link), &there, true, &ctl).unwrap();
                assert_eq!(stat(target).mode.unwrap() & 0o7777, 0o700, "{target}");
                assert_eq!(stat(target).mtime_ns, m2, "{target}");
                assert_eq!(stat(link).mtime_ns, m1, "{link}");
            }
            // a link to nothing: itself, or an error; never a new file
            let own = Attrs { mode: Some(0o600), mtime_ns: m1, ..Attrs::default() };
            p.set_attrs(&t.path("to-nothing"), &own, false, &ctl).unwrap();
            assert_eq!(stat("to-nothing").mtime_ns, m1);
            assert_eq!(p.set_attrs(&t.path("to-nothing"), &own, true, &ctl).unwrap_err().code, Code::NotFound);
            assert_eq!(p.stat(&t.path("nowhere"), false, &ctl).unwrap_err().code, Code::NotFound);
            // what is no link takes a mode without `follow` too, also a
            // file this user may not read
            p.set_attrs(&t.path("d"), &Attrs { mode: Some(0o750), ..Attrs::default() }, false, &ctl).unwrap();
            assert_eq!(stat("d").mode.unwrap() & 0o7777, 0o750);
            p.set_attrs(&t.path("f"), &Attrs { mode: Some(0), ..Attrs::default() }, false, &ctl).unwrap();
            assert_eq!(stat("f").mode.unwrap() & 0o7777, 0);
            p.set_attrs(&t.path("f"), &Attrs { mode: Some(0o4640), ..Attrs::default() }, false, &ctl).unwrap();
            assert_eq!(stat("f").mode.unwrap() & 0o7777, 0o4640);
            // the owner of the link itself (to what it is: allowed to anyone)
            let me = stat("to-f");
            let same = Attrs { uid: me.uid, gid: me.gid, ..Attrs::default() };
            p.set_attrs(&t.path("to-f"), &same, false, &ctl).unwrap();
            p.set_attrs(&t.path("to-f"), &same, true, &ctl).unwrap();
            assert_eq!(p.set_attrs(&t.path("gone"), &own, false, &ctl).unwrap_err().code, Code::NotFound);
        }
        #[cfg(windows)]
        {
            let hidden = |rel: &str| stat(rel).attrs & 0x2 != 0;
            let mut links = vec![("d", "to-d")];
            t.junction("to-d", "d");
            if symlink(&p, &Text::from("f"), &t.path("to-f")) {
                links.push(("f", "to-f"));
            }
            for (target, link) in links {
                // not followed: the link is hidden and gets the time; the
                // target keeps what it had
                let own = Attrs { win_attrs: Some(0x2), mtime_ns: m1, ..Attrs::default() };
                p.set_attrs(&t.path(link), &own, false, &ctl).unwrap();
                assert!(hidden(link) && !hidden(target), "{link}");
                assert_eq!(stat(link).mtime_ns, m1, "{link}");
                assert_eq!(stat(target).mtime_ns, m0, "{target}");
                assert_eq!(stat(link).attrs & 0x400, 0x400, "{link} is still a link");
                // followed: the target changes, the link keeps what it had
                let there = Attrs { win_attrs: Some(0x2 | 0x4), mtime_ns: m2, ..Attrs::default() };
                p.set_attrs(&t.path(link), &there, true, &ctl).unwrap();
                assert_eq!(stat(target).attrs & 0x6, 0x6, "{target}");
                assert_eq!(stat(target).mtime_ns, m2, "{target}");
                assert_eq!(stat(link).attrs & 0x6, 0x2, "{link}");
                assert_eq!(stat(link).mtime_ns, m1, "{link}");
                // and back, so that the folder of the test can go
                let plain = Attrs { win_attrs: Some(0x80), ..Attrs::default() };
                p.set_attrs(&t.path(link), &plain, true, &ctl).unwrap();
                p.set_attrs(&t.path(link), &plain, false, &ctl).unwrap();
                assert!(!hidden(link) && !hidden(target));
                assert_eq!(stat(link).attrs & 0x400, 0x400);
                assert_eq!(stat(target).attrs & 0x10, stat(link).attrs & 0x10, "a folder stays a folder");
            }
            assert_eq!(names(&p, &t.path("to-d")), Vec::<String>::new());
            p.rmdir(&t.path("to-d"), &ctl).unwrap();
            assert!(p.stat(&t.path("d"), false, &ctl).unwrap().is_dir());
            let own = Attrs { win_attrs: Some(0x2), ..Attrs::default() };
            assert_eq!(p.set_attrs(&t.path("gone"), &own, false, &ctl).unwrap_err().code, Code::NotFound);
        }
    }

    #[test]
    fn append_makes_no_file_where_nobody_asked_for_one() {
        let t = TempTree::new("local-append");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let append = WriteOptions { mode: WriteMode::Append, ..WriteOptions::default() };
        let log = t.path("new.log");
        // no file yet: one is made at the name, and abort or drop takes it
        // away again
        let mut w = p.open_write(&log, &append, &ctl).unwrap();
        w.write(b"junk").unwrap();
        assert_eq!(names(&p, &t.root), vec!["new.log"]);
        w.abort();
        assert!(names(&p, &t.root).is_empty(), "abort leaves the file the append created");
        let mut w = p.open_write(&log, &append, &ctl).unwrap();
        w.write(b"junk").unwrap();
        drop(w);
        assert!(names(&p, &t.root).is_empty());
        let mut w = p.open_write(&log, &append, &ctl).unwrap();
        w.write(b"line").unwrap();
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(t.read("new.log"), b"line");
        // a file that was there is cut back, not removed
        let mut w = p.open_write(&log, &append, &ctl).unwrap();
        w.write(b"+junk").unwrap();
        w.abort();
        assert_eq!(t.read("new.log"), b"line");

        if symlink(&p, &Text::from("new.log"), &t.path("to-log")) {
            // through a link to a file: that is what "append to this" means
            let mut w = p.open_write(&t.path("to-log"), &append, &ctl).unwrap();
            w.write(b"+more").unwrap();
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(t.read("new.log"), b"line+more");
            assert!(p.stat(&t.path("to-log"), false, &ctl).unwrap().is_link());
            let mut w = p.open_write(&t.path("to-log"), &append, &ctl).unwrap();
            w.write(b"+junk").unwrap();
            w.abort();
            assert_eq!(t.read("new.log"), b"line+more");
            assert!(p.stat(&t.path("to-log"), false, &ctl).unwrap().is_link());

            // a link to nothing: refused, and its target is not created
            assert!(symlink(&p, &t.path("elsewhere.log"), &t.path("dangling")));
            let e = p.open_write(&t.path("dangling"), &append, &ctl).err().expect("the open is refused");
            assert_eq!(e.code, Code::NotFound, "{e}");
            assert_eq!(e.path, Some(t.path("dangling")));
            assert_eq!(p.stat(&t.path("elsewhere.log"), false, &ctl).unwrap_err().code, Code::NotFound);
            assert_eq!(names(&p, &t.root), vec!["dangling", "new.log", "to-log"]);
        }
        // a folder is no file, and a missing folder is an error
        t.dir("dir");
        assert!(p.open_write(&t.path("dir"), &append, &ctl).is_err());
        assert_eq!(p.open_write(&t.path("no/such.log"), &append, &ctl).err().unwrap().code, Code::NotFound);
    }

    // -- the part file's name is never trusted -----------------------------

    fn symlink(p: &LocalProvider, target: &Text, at: &Text) -> bool {
        let made = p.link(LinkKind::Symbolic, target, at, &Control::new()).is_ok();
        if !made {
            eprintln!("symbolic links are not permitted here: that part of the test is skipped");
        }
        made
    }

    fn replace() -> WriteOptions {
        WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() }
    }

    /// Writes `content` to `name` through a writer and gives the names the
    /// folder holds while the writer is open.
    fn written(p: &LocalProvider, t: &TempTree, name: &str, options: &WriteOptions, content: &[u8]) -> Vec<String> {
        let ctl = Control::new();
        let mut w = p.open_write(&t.path(name), options, &ctl).unwrap();
        w.write(content).unwrap();
        let during = names(p, &t.root);
        w.commit(&Attrs::default()).unwrap();
        during
    }

    /// The one name in `during` that is a part file of the random form for
    /// the target `name`.
    fn random_part(during: &[String], name: &str) -> String {
        let found: Vec<&String> = during
            .iter()
            .filter(|n| {
                n.strip_prefix(name).and_then(|rest| rest.strip_suffix(PART_SUFFIX)).is_some_and(|mid| {
                    mid.len() == 17 && mid.starts_with('~') && mid[1..].bytes().all(|b| b.is_ascii_hexdigit())
                })
            })
            .collect();
        assert_eq!(found.len(), 1, "{during:?}");
        found[0].clone()
    }

    #[test]
    fn a_link_planted_at_the_part_name_is_not_written_through() {
        let t = TempTree::new("sec-link");
        t.file("victim.txt", b"precious");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let part = t.path("out.bin.connav-part");
        if !symlink(&p, &t.path("victim.txt"), &part) {
            return;
        }
        for options in [WriteOptions::default(), replace()] {
            // the writer takes a name of its own and leaves the link alone
            let during = written(&p, &t, "out.bin", &options, b"new");
            random_part(&during, "out.bin");
            assert_eq!(t.read("out.bin"), b"new");
            assert_eq!(t.read("victim.txt"), b"precious");
            assert!(p.stat(&part, false, &ctl).unwrap().is_link(), "the link is left as it was");
            assert_eq!(names(&p, &t.root), vec!["out.bin", "out.bin.connav-part", "victim.txt"]);
        }
        p.remove(&t.path("out.bin"), &ctl).unwrap();

        // a link to nothing: what it points to is not created
        p.remove(&part, &ctl).unwrap();
        assert!(symlink(&p, &t.path("nowhere.txt"), &part));
        written(&p, &t, "out.bin", &WriteOptions::default(), b"new");
        assert_eq!(p.stat(&t.path("nowhere.txt"), false, &ctl).unwrap_err().code, Code::NotFound);
        assert!(p.stat(&part, false, &ctl).unwrap().is_link());
        assert_eq!(t.read("out.bin"), b"new");
    }

    #[test]
    fn a_folder_at_the_part_name_stays_and_the_file_is_written() {
        let t = TempTree::new("sec-dir");
        t.dir("out.bin.connav-part");
        t.file("out.bin.connav-part/inside.txt", b"keep");
        let p = LocalProvider::new();
        let during = written(&p, &t, "out.bin", &replace(), b"new");
        random_part(&during, "out.bin");
        assert_eq!(t.read("out.bin.connav-part/inside.txt"), b"keep");
        assert_eq!(t.read("out.bin"), b"new");
        assert_eq!(names(&p, &t.root), vec!["out.bin", "out.bin.connav-part"]);
    }

    #[cfg(windows)]
    #[test]
    fn a_junction_at_the_part_name_stays_and_the_file_is_written() {
        let t = TempTree::new("sec-junction");
        t.dir("victim");
        t.file("victim/inside.txt", b"keep");
        t.junction("out.bin.connav-part", "victim");
        let p = LocalProvider::new();
        let ctl = Control::new();
        written(&p, &t, "out.bin", &replace(), b"new");
        assert_eq!(t.read("out.bin"), b"new");
        assert_eq!(names(&p, &t.path("victim")), vec!["inside.txt"]);
        assert_eq!(t.read("victim/inside.txt"), b"keep");
        let j = p.stat(&t.path("out.bin.connav-part"), false, &ctl).unwrap();
        assert_eq!(j.flags & (LINK | DIR), LINK | DIR, "the junction is left as it was");
        p.rmdir(&t.path("out.bin.connav-part"), &ctl).unwrap();
        assert_eq!(t.read("victim/inside.txt"), b"keep");
    }

    #[test]
    fn a_file_at_the_part_name_is_never_removed() {
        let t = TempTree::new("sec-stale");
        // it may be what an earlier run left, and it may be the user's file
        t.file("out.bin.connav-part", b"what was there, longer than the new content");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let during = written(&p, &t, "out.bin", &WriteOptions::default(), b"new");
        random_part(&during, "out.bin");
        assert_eq!(t.read("out.bin"), b"new");
        assert_eq!(t.read("out.bin.connav-part"), b"what was there, longer than the new content");
        assert_eq!(names(&p, &t.root), vec!["out.bin", "out.bin.connav-part"]);

        // an abort removes the writer's own part file and nothing else
        let mut w = p.open_write(&t.path("out.bin"), &replace(), &ctl).unwrap();
        w.write(b"junk").unwrap();
        w.abort();
        assert_eq!(t.read("out.bin"), b"new");
        assert_eq!(t.read("out.bin.connav-part"), b"what was there, longer than the new content");
        assert_eq!(names(&p, &t.root), vec!["out.bin", "out.bin.connav-part"]);

        // a hard link at the name: the name and the file it shares stay
        t.file("victim.txt", b"precious");
        fs::hard_link(t.native("victim.txt"), t.native("two.bin.connav-part")).unwrap();
        written(&p, &t, "two.bin", &WriteOptions::default(), b"other");
        assert_eq!(t.read("victim.txt"), b"precious");
        assert_eq!(t.read("two.bin.connav-part"), b"precious");
        assert_eq!(t.read("two.bin"), b"other");
        assert_eq!(p.stat(&t.path("victim.txt"), false, &ctl).unwrap().stat.unwrap().nlink, Some(2));

        // a file that is called like a part file is written like any file,
        // and a writer of the name before the suffix stays out of its way
        let mut one = p.open_write(&t.path("x.txt.connav-part"), &WriteOptions::default(), &ctl).unwrap();
        one.write(b"a file of the user's").unwrap();
        let mut two = p.open_write(&t.path("x.txt"), &WriteOptions::default(), &ctl).unwrap();
        two.write(b"x").unwrap();
        two.commit(&Attrs::default()).unwrap();
        one.commit(&Attrs::default()).unwrap();
        assert_eq!(t.read("x.txt.connav-part"), b"a file of the user's");
        assert_eq!(t.read("x.txt"), b"x");
        // a writer whose target is another writer's part file is told so
        let held = p.open_write(&t.path("y.txt"), &WriteOptions::default(), &ctl).unwrap();
        let e = p.open_write(&t.path("y.txt.connav-part"), &WriteOptions::default(), &ctl).err().expect("refused");
        assert_eq!(e.code, Code::Busy, "{e}");
        held.abort();
        assert_eq!(names(&p, &t.root).iter().filter(|n| n.starts_with("y.txt")).count(), 0);
    }

    #[test]
    fn the_random_form_of_a_part_name() {
        for name in ["a", "a.txt", &"n".repeat(226), &"n".repeat(227), &"n".repeat(243), &"n".repeat(244), &"n".repeat(255)] {
            let name = Text::from(name);
            let part = random_part_name(&name);
            let text = part.to_string_lossy();
            assert!(text.ends_with(PART_SUFFIX), "{text}");
            assert!(part.len() <= NAME_MAX, "{}", part.len());
            let start = &text[..text.len() - PART_SUFFIX.len() - PART_RANDOM - 1];
            assert!(name.to_string_lossy().starts_with(start), "{text}");
            assert_ne!(part, random_part_name(&name), "two names are two names");
            if name.len() + PART_SUFFIX.len() > NAME_MAX {
                assert!(part.len() <= name.len(), "as long as the target's name at the most");
            }
        }
    }

    #[test]
    fn a_link_at_the_target_is_replaced_not_followed() {
        let t = TempTree::new("sec-target");
        t.file("victim.txt", b"precious");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let target = t.path("out.bin");
        if symlink(&p, &t.path("victim.txt"), &target) {
            // Create sees that the name is taken
            let e = p.open_write(&target, &WriteOptions::default(), &ctl).err().expect("refused");
            assert_eq!(e.code, Code::Exists);
            let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
            w.write(b"new content").unwrap();
            assert_eq!(t.read("victim.txt"), b"precious");
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(t.read("victim.txt"), b"precious");
            let e = p.stat(&target, false, &ctl).unwrap();
            assert_eq!(e.flags & LINK, 0, "the link was replaced by the file");
            assert_eq!(t.read("out.bin"), b"new content");
            p.remove(&target, &ctl).unwrap();

            // a link to nothing at the target: Create refuses it too
            assert!(symlink(&p, &t.path("nowhere.txt"), &target));
            let e = p.open_write(&target, &WriteOptions::default(), &ctl).err().expect("refused");
            assert_eq!(e.code, Code::Exists);
            let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
            w.write(b"x").unwrap();
            w.commit(&Attrs::default()).unwrap();
            assert_eq!(p.stat(&t.path("nowhere.txt"), false, &ctl).unwrap_err().code, Code::NotFound);
            assert_eq!(t.read("out.bin"), b"x");
            p.remove(&target, &ctl).unwrap();
        }

        // a folder at the target is never replaced, and nothing is left
        t.dir("out.bin");
        t.file("out.bin/inside.txt", b"keep");
        let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
        w.write(b"new").unwrap();
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!(e.code, Code::IsADirectory, "{e}");
        assert_eq!(t.read("out.bin/inside.txt"), b"keep");
        assert_eq!(names(&p, &t.root), vec!["out.bin", "victim.txt"]);
    }

    #[cfg(windows)]
    #[test]
    fn a_junction_at_the_target_is_not_replaced() {
        let t = TempTree::new("sec-target-junction");
        t.dir("victim");
        t.file("victim/inside.txt", b"keep");
        t.junction("out.bin", "victim");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let e = p.open_write(&t.path("out.bin"), &WriteOptions::default(), &ctl).err().expect("refused");
        assert_eq!(e.code, Code::Exists);
        let mut w = p.open_write(&t.path("out.bin"), &replace(), &ctl).unwrap();
        w.write(b"new").unwrap();
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!(e.code, Code::IsADirectory, "{e}");
        assert_eq!(names(&p, &t.path("victim")), vec!["inside.txt"]);
        assert_eq!(names(&p, &t.root), vec!["out.bin", "victim"]);
        p.rmdir(&t.path("out.bin"), &ctl).unwrap();
        assert_eq!(t.read("victim/inside.txt"), b"keep");
    }

    #[cfg(unix)]
    #[test]
    fn a_part_file_somebody_replaced_is_left_alone() {
        let t = TempTree::new("sec-swap");
        let p = LocalProvider::new();
        let ctl = Control::new();
        // abort: what took the name stays
        let mut w = p.open_write(&t.path("out.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"mine").unwrap();
        fs::remove_file(t.native("out.bin.connav-part")).unwrap();
        t.file("out.bin.connav-part", b"somebody else's");
        w.abort();
        assert_eq!(t.read("out.bin.connav-part"), b"somebody else's");
        // drop: the same
        let mut w = p.open_write(&t.path("two.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"mine").unwrap();
        fs::remove_file(t.native("two.bin.connav-part")).unwrap();
        t.file("two.bin.connav-part", b"somebody else's");
        drop(w);
        assert_eq!(t.read("two.bin.connav-part"), b"somebody else's");
        fs::remove_file(t.native("two.bin.connav-part")).unwrap();
        // commit: it does not get the target's name, and stays
        fs::remove_file(t.native("out.bin.connav-part")).unwrap();
        let mut w = p.open_write(&t.path("out.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"mine").unwrap();
        fs::remove_file(t.native("out.bin.connav-part")).unwrap();
        std::os::unix::fs::symlink(t.native("victim"), t.native("out.bin.connav-part")).unwrap();
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert_eq!(e.code, Code::Busy, "{e}");
        assert_eq!(e.path, Some(t.path("out.bin.connav-part")));
        assert_eq!(names(&p, &t.root), vec!["out.bin.connav-part"]);
        assert!(fs::symlink_metadata(t.native("out.bin.connav-part")).unwrap().file_type().is_symlink());
    }

    #[cfg(windows)]
    #[test]
    fn nobody_can_replace_a_part_file_that_is_being_written() {
        let t = TempTree::new("sec-swap");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let mut w = p.open_write(&t.path("out.bin"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"mine").unwrap();
        let part = t.native("out.bin.connav-part");
        // reading is allowed; deleting, renaming and writing are not
        assert_eq!(fs::read(&part).unwrap(), b"mine");
        assert_eq!(fs::remove_file(&part).unwrap_err().raw_os_error(), Some(32));
        assert_eq!(fs::rename(&part, t.native("stolen")).unwrap_err().raw_os_error(), Some(32));
        assert_eq!(fs::write(&part, b"theirs").unwrap_err().raw_os_error(), Some(32));
        assert_eq!(p.remove(&t.path("out.bin.connav-part"), &ctl).unwrap_err().code, Code::Busy);
        // a second writer for the same target cannot take the part file away
        let e = p.open_write(&t.path("out.bin"), &WriteOptions::default(), &ctl).err().expect("refused");
        assert_eq!(e.code, Code::Busy, "{e}");
        // under another spelling of the name too: names are blind to case here
        let e = p.open_write(&t.path("OUT.BIN"), &WriteOptions::default(), &ctl).err().expect("refused");
        assert_eq!(e.code, Code::Busy, "{e}");
        w.abort();
        assert!(names(&p, &t.root).is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn mode_and_owner_of_the_result() {
        use std::os::unix::fs::MetadataExt;
        let t = TempTree::new("sec-mode");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let umask = crate::sys::unix::umask();
        let mode = |rel: &str| fs::symlink_metadata(t.native(rel)).unwrap().mode() & 0o7777;
        let me = fs::metadata(native(&t.root).unwrap()).map(|m| (m.uid(), m.gid())).unwrap();

        // private while it is written, a new file's mode after
        let mut w = p.open_write(&t.path("plain"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"x").unwrap();
        assert_eq!(mode("plain.connav-part"), 0o600);
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(mode("plain"), 0o666 & !umask);

        // the mode the caller asked a new file to have
        let options = WriteOptions { unix_mode: Some(0o755), ..WriteOptions::default() };
        let mut w = p.open_write(&t.path("tool"), &options, &ctl).unwrap();
        w.write(b"x").unwrap();
        assert_eq!(mode("tool.connav-part"), 0o600);
        w.commit(&Attrs::default()).unwrap();
        assert_eq!(mode("tool"), 0o755 & !umask);

        // the mode and the owner a copy brings: exactly those, set-id bit
        // included (the owner is set first, which would clear it)
        let attrs = Attrs { mode: Some(0o4750), uid: Some(me.0), gid: Some(me.1), ..Attrs::default() };
        let mut w = p.open_write(&t.path("copy"), &WriteOptions::default(), &ctl).unwrap();
        w.write(b"x").unwrap();
        w.commit(&attrs).unwrap();
        assert_eq!(mode("copy"), 0o4750);
        let meta = fs::metadata(t.native("copy")).unwrap();
        assert_eq!((meta.uid(), meta.gid()), me);

        // an owner this user may not give: the commit fails, nothing stays
        if me.0 != 0 {
            let attrs = Attrs { uid: Some(0), ..Attrs::default() };
            let mut w = p.open_write(&t.path("stolen"), &WriteOptions::default(), &ctl).unwrap();
            w.write(b"x").unwrap();
            let e = w.commit(&attrs).unwrap_err();
            assert_eq!(e.code, Code::Permission, "{e}");
            assert_eq!(names(&p, &t.root), vec!["copy", "plain", "tool"]);
        }
        assert_eq!(crate::sys::unix::umask(), umask, "reading the mask does not change it");
    }

    #[cfg(windows)]
    #[test]
    fn attributes_of_the_result_and_a_target_that_resists() {
        use std::os::windows::fs::OpenOptionsExt;
        let t = TempTree::new("sec-attrs");
        let p = LocalProvider::new();
        let ctl = Control::new();
        let target = t.path("out.bin");

        // read-only and hidden, set through the handle before the rename
        let mut w = p.open_write(&target, &WriteOptions::default(), &ctl).unwrap();
        w.write(b"first").unwrap();
        w.commit(&Attrs { win_attrs: Some(0x1 | 0x2), ..Attrs::default() }).unwrap();
        let e = p.stat(&target, false, &ctl).unwrap();
        assert_eq!(e.stat.unwrap().attrs & 0x3, 0x3);

        // a read-only target is not replaced; nothing is left behind
        let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
        w.write(b"second").unwrap();
        let e = w.commit(&Attrs { win_attrs: Some(0x1), ..Attrs::default() }).unwrap_err();
        assert_eq!(e.code, Code::Permission, "{e}");
        assert_eq!(t.read("out.bin"), b"first");
        assert_eq!(names(&p, &t.root), vec!["out.bin"]);
        p.set_attrs(&target, &Attrs { win_attrs: Some(0x80), ..Attrs::default() }, true, &ctl).unwrap();

        // a target somebody reads, who lets others delete it: replaced, and
        // the reader keeps the old file
        let held = fs::File::open(t.native("out.bin")).unwrap();
        let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
        w.write(b"third").unwrap();
        let shared = w.commit(&Attrs::default());
        drop(held);
        if shared.is_ok() {
            assert_eq!(t.read("out.bin"), b"third");
        } else {
            assert_eq!(t.read("out.bin"), b"first");
        }
        assert_eq!(names(&p, &t.root), vec!["out.bin"]);

        // a target somebody holds without that leave: refused after the
        // patience is over, the target as it was, nothing left behind
        let before = t.read("out.bin");
        let held = fs::OpenOptions::new().read(true).share_mode(1).open(t.native("out.bin")).unwrap();
        let mut w = p.open_write(&target, &replace(), &ctl).unwrap();
        w.write(b"fourth").unwrap();
        let began = std::time::Instant::now();
        let e = w.commit(&Attrs::default()).unwrap_err();
        assert!(matches!(e.code, Code::Busy | Code::Permission), "{e}");
        assert!(began.elapsed() >= RENAME_PATIENCE);
        drop(held);
        assert_eq!(t.read("out.bin"), before);
        assert_eq!(names(&p, &t.root), vec!["out.bin"]);
    }
}

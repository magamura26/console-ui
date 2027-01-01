//! Delete to the trash (plan, call 11).
//!
//! `put` moves one entry of an open folder to the trash of the machine. It
//! never deletes: when the trash cannot take the entry, the answer is the
//! error `no-trash` (`ops::NO_TRASH`) with the reason in `detail`, or the
//! system's error, and the entry is where it was. The delete job then asks
//! whether to delete for good (`ops.rs`, question `trash`).
//!
//! Linux: the trash of freedesktop.org ("The FreeDesktop.org Trash
//! specification", version 1.0). The home trash is
//! `$XDG_DATA_HOME/Trash`, by default `~/.local/share/Trash`; it takes
//! entries of its own volume. For an entry on another volume the trash of
//! that volume's top folder is used, as the specification orders the
//! checks: `$topdir/.Trash/$uid` when `$topdir/.Trash` is a folder, is no
//! symbolic link and has the sticky bit; else `$topdir/.Trash-$uid`. A
//! trash folder that is a link, or belongs to another user, is not used.
//! The record `info/<name>.trashinfo` is created first and only created
//! (`O_EXCL`, no link followed), so two deletes never share a name; then
//! the entry is renamed into `files/` by a call that replaces nothing
//! (`renameat2` with `RENAME_NOREPLACE`) and moves the entry itself, a link
//! as a link. Every step names its entry relative to an open folder. A
//! rename that fails removes the record again.
//!
//! Windows: the Recycle Bin through `SHFileOperationW` with `FO_DELETE`
//! and `FOF_ALLOWUNDO` (`sys::windows::recycle`), with flags under which
//! no window ever appears. With those flags the shell deletes for good,
//! without a word, whatever it cannot put into the bin. So everything that
//! would end that way is found out before the call and answered with
//! `no-trash`:
//!
//! * a path of 260 characters or more, also of anything inside a folder
//!   (the call takes no longer path);
//! * an entry, or anything inside it, larger than the bin of its volume
//!   holds (the user's setting, or where there is none a twentieth of the
//!   volume, which is below the system's default);
//! * a bin that is switched off for the volume or by policy. The volume is
//!   the one the folder is really on: a volume that is mounted at a folder
//!   has settings of its own, and they are the ones that are read
//!   (`sys::windows::volume_root`); when the volume or its settings cannot
//!   be found out, the answer is `no-trash` as well;
//! * a drive that is not a fixed disk (a removable medium: no bin there);
//! * a name the shell reads as another one (a trailing dot or space, a
//!   device name), in the entry or the folders above it;
//! * a link or any other reparse point (the shell is not trusted to move
//!   the link and not its target).
//!
//! The shell takes a path, not a handle: the path is the one the system
//! gives for the folder that is held open, asked right before the call, so
//! no name of it is a link. What a swap in that moment can do is put another
//! entry of that name into the bin, from where it comes back, or, when a
//! folder on the way is swapped for a link in that moment, have the shell go
//! through the link. A folder whose path is not on this machine (a share, a
//! network drive, a device) never gets that far: the answer is the error
//! `unsupported`, the shell is not called and nothing is deleted.
//!
//! After the call the entry must be gone from its place. An error of the
//! shell, the answer "aborted" (1223) included, and an entry that is still
//! there are both "not deleted": the system's error, never `no-trash`, so
//! the job asks to retry or skip and never offers to delete for good.
//!
//! A caller that knows what is to go (`Look`) is asked twice: right before the
//! move, and about what arrived in the trash. No system moves an entry only
//! when it is a certain one, and a folder goes with what is in it at that
//! moment. When what arrived is not what was to go:
//!
//! * Linux: it gets its name back by a rename that replaces nothing, the record
//!   goes, and the error is `changed`. When the name is taken by then it stays
//!   in the trash with its record (`Put::Other`).
//! * Windows: it stays in the Recycle Bin, from where the user can restore it
//!   (`Put::Other`). A rename out of the bin would leave the bin's own record,
//!   whose form is not documented. The entry is held by a handle over the call,
//!   and the path the system gives for that handle afterwards says where in the
//!   bin it is.
//!
//! That look is the last one. A program that opened the folder before the move,
//! or was in the middle of a call that creates or renames a file in it, still
//! gets its file into the folder after the move, wherever the folder is by then:
//! such a file is in the trash with the folder, and nothing says so. No system
//! lets a caller take a folder away from those who have it open.

use crate::error::{Code, Error, Result};
use crate::local::LocalDir;
use crate::ops::NO_TRASH;
use crate::provider::{Control, Dir};
use crate::text::Text;

/// The questions to a caller that knows what is to go (module text).
pub struct Look<'a> {
    /// The last thing before the move. An error: nothing is moved.
    pub before: &'a dyn Fn() -> Result<()>,
    /// Is the entry of the open folder, which is one in the trash, what was to
    /// go? Its new name may have changed its change time.
    pub after: &'a dyn Fn(&dyn Dir, &Text) -> Result<()>,
}

/// What became of an entry that is in the trash now.
#[derive(Debug)]
pub enum Put {
    Good,
    /// It is not what was to go, or something went with it. `place`: where in
    /// the trash it is, if that is known.
    Other { place: Option<Text>, why: Error },
}

/// The error that says: the trash cannot take this.
pub fn no_trash(why: &str) -> Error {
    Error::new(Code::Other(NO_TRASH)).with_detail(why)
}

/// Moves the entry `name` of the open folder `dir` to the trash. Blocks;
/// call it on an engine thread.
pub fn put(dir: &dyn Dir, name: &Text, ctl: &Control) -> Result<()> {
    put_looked(dir, name, ctl, None).map(drop)
}

/// `put` with the questions of `look` (module text).
pub fn put_looked(dir: &dyn Dir, name: &Text, ctl: &Control, look: Option<&Look<'_>>) -> Result<Put> {
    ctl.check()?;
    let path = dir.child_path(name);
    let Some(local) = dir.as_any().downcast_ref::<LocalDir>() else {
        return Err(no_trash("no trash for this kind of place").with_path(&path));
    };
    platform::put(local, name, ctl, look).map_err(|e| if e.path.is_none() { e.with_path(&path) } else { e })
}

#[cfg(unix)]
pub(crate) mod platform {
    use std::ffi::{OsStr, OsString};
    use std::io::Write;
    use std::os::unix::ffi::{OsStrExt, OsStringExt};
    use std::path::PathBuf;

    use super::{no_trash, Look, Put};
    use crate::error::{Error, Result};
    use crate::local::LocalDir;
    use crate::location::Flavor;
    use crate::provider::{check_entry_name, Control, Dir};
    use crate::sys::unix::{self, DirFd};
    use crate::text::Text;

    const S_IFMT: u32 = 0o170000;
    const S_IFDIR: u32 = 0o040000;
    const S_ISVTX: u32 = 0o1000;

    /// Whose trash, and where the home trash is.
    pub struct Rules {
        pub home: PathBuf,
        pub uid: u32,
    }

    /// The home trashes tests use in place of the user's: for entries
    /// below the first path, the home trash is the second. Each test names
    /// its own folder, so tests that run at the same time share nothing.
    #[cfg(test)]
    pub static TEST_HOMES: std::sync::Mutex<Vec<(PathBuf, PathBuf)>> = std::sync::Mutex::new(Vec::new());

    impl Rules {
        /// The rules for an entry of `folder`.
        pub fn of_user(folder: &std::path::Path) -> Result<Rules> {
            let uid = unix::euid();
            // a test never puts anything into the trash of the user who
            // runs it
            #[cfg(test)]
            return match crate::events::lock(&TEST_HOMES).iter().find(|(below, _)| folder.starts_with(below)) {
                Some((_, home)) => Ok(Rules { home: home.clone(), uid }),
                None => Err(no_trash("no trash for a test that names none")),
            };
            #[cfg(not(test))]
            {
            let _ = folder;
            let absolute = |name: &str| std::env::var_os(name).map(PathBuf::from).filter(|p| p.is_absolute());
            let data = absolute("XDG_DATA_HOME")
                .or_else(|| absolute("HOME").map(|home| home.join(".local/share")))
                .ok_or_else(|| no_trash("no home folder"))?;
            Ok(Rules { home: data.join("Trash"), uid })
            }
        }
    }

    pub fn put(local: &LocalDir, name: &Text, ctl: &Control, look: Option<&Look<'_>>) -> Result<Put> {
        let folder = PathBuf::from(local.path().to_os_lossy());
        put_with(local, name, ctl, &Rules::of_user(&folder)?, look)
    }

    /// The home trash, made when it is not there; None when it cannot be used.
    fn home_trash(rules: &Rules) -> Option<DirFd> {
        use std::os::unix::fs::DirBuilderExt;
        let _ = std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&rules.home);
        let dir = DirFd::open_follow(&rules.home).ok()?;
        dir.own_stat().ok().filter(|st| st.uid == rules.uid)?;
        Some(dir)
    }

    /// The top folder of the volume the open folder is on: the last folder
    /// on the way up that is on the same device.
    fn top_of(dir: &DirFd) -> std::io::Result<DirFd> {
        let mut at = dir.try_clone()?;
        let mut st = at.own_stat()?;
        for _ in 0..4096 {
            let up = at.open_up()?;
            let above = up.own_stat()?;
            if above.dev != st.dev || above.ino == st.ino {
                break;
            }
            at = up;
            st = above;
        }
        Ok(at)
    }

    /// The trash folder for user `uid` in the top folder `top` of a volume,
    /// by the checks of the specification; None when neither can be used.
    pub fn top_trash(top: &DirFd, uid: u32) -> Option<DirFd> {
        let me = OsString::from(uid.to_string());
        // $topdir/.Trash: made by an administrator; a folder, no link, sticky
        if let Ok(st) = top.stat(OsStr::new(".Trash"), false) {
            if st.mode & S_IFMT == S_IFDIR && st.mode & S_ISVTX != 0 {
                if let Ok(shared) = top.open_child(OsStr::new(".Trash")) {
                    let _ = shared.mkdir(&me, 0o700);
                    if let Ok(own) = shared.open_child(&me) {
                        if own.own_stat().is_ok_and(|s| s.uid == uid) {
                            return Some(own);
                        }
                    }
                }
            }
        }
        // $topdir/.Trash-$uid: made here when it is not there
        let name = OsString::from(format!(".Trash-{uid}"));
        let _ = top.mkdir(&name, 0o700);
        // opened without following: a link at the name is refused
        let own = top.open_child(&name).ok()?;
        own.own_stat().ok().filter(|s| s.uid == uid)?;
        Some(own)
    }

    /// The folder `name` of a trash folder, made when it is not there; a
    /// link at the name is refused.
    fn part_of(trash: &DirFd, name: &str) -> Result<DirFd> {
        let name = OsStr::new(name);
        let _ = trash.mkdir(name, 0o700);
        trash.open_child(name).map_err(|e| no_trash("the trash folder cannot be used").with_errno(e.raw_os_error().unwrap_or(0)))
    }

    /// The `Path` value of a record: the bytes of the path, with everything
    /// outside `A-Za-z0-9-_.~/` as `%XX`.
    fn quoted(path: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(path.len());
        for &b in path {
            if b.is_ascii_alphanumeric() || b"-_.~/".contains(&b) {
                out.push(b);
            } else {
                out.extend_from_slice(format!("%{b:02X}").as_bytes());
            }
        }
        out
    }

    pub fn put_with(local: &LocalDir, name: &Text, ctl: &Control, rules: &Rules, look: Option<&Look<'_>>) -> Result<Put> {
        check_entry_name(name, Flavor::Unix)?;
        let fd = local.fd();
        let path = local.child_path(name);
        let os_name = name.to_os()?;
        let st = fd.stat(&os_name, false).map_err(|e| Error::from_io(&e, &path))?;
        // where the folder is now, for the record
        let folder = fd.real_path().unwrap_or_else(|| PathBuf::from(local.path().to_os_lossy()));
        let (trash, recorded) = match home_trash(rules).filter(|home| home.own_stat().is_ok_and(|h| h.dev == st.dev)) {
            Some(home) => (home, folder.join(&os_name)),
            None => {
                let top = top_of(fd).map_err(|e| Error::from_io(&e, &path))?;
                let Some(trash) = top_trash(&top, rules.uid) else {
                    return Err(no_trash("no trash folder can be used on this volume"));
                };
                // in a volume's trash the path counts from the top folder
                let below = top.real_path().and_then(|t| folder.strip_prefix(&t).ok().map(|r| r.join(&os_name)));
                (trash, below.unwrap_or_else(|| folder.join(&os_name)))
            }
        };
        let files = part_of(&trash, "files")?;
        let info = part_of(&trash, "info")?;
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0);
        let (y, mo, d, h, mi, sec) = unix::local_time(now).unwrap_or((1970, 1, 1, 0, 0, 0));
        let mut text = b"[Trash Info]\nPath=".to_vec();
        text.extend_from_slice(&quoted(recorded.as_os_str().as_bytes()));
        text.extend_from_slice(format!("\nDeletionDate={y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{sec:02}\n").as_bytes());
        for n in 1..10_000u32 {
            ctl.check()?;
            let mut candidate = os_name.clone().into_vec();
            if n > 1 {
                candidate.extend_from_slice(format!(".{n}").as_bytes());
            }
            let mut record = candidate.clone();
            record.extend_from_slice(b".trashinfo");
            if record.len() > 255 {
                return Err(no_trash("the name is too long for a record in the trash"));
            }
            let record = OsString::from_vec(record);
            // the record first: created and never opened, so the name is
            // this delete's
            let mut file = match info.create_private(&record) {
                Ok(file) => file,
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(no_trash("the trash folder takes no record").with_errno(e.raw_os_error().unwrap_or(0))),
            };
            if let Err(e) = file.write_all(&text) {
                let _ = info.unlink(&record, false);
                return Err(no_trash("the record cannot be written").with_errno(e.raw_os_error().unwrap_or(0)));
            }
            drop(file);
            if let Some(Err(e)) = look.map(|look| (look.before)()) {
                let _ = info.unlink(&record, false);
                return Err(e);
            }
            // the entry itself, a link as a link, and onto nothing
            let candidate = OsStr::from_bytes(&candidate);
            let Err(e) = fd.rename(&os_name, &files, candidate, false) else {
                let Some(look) = look else { return Ok(Put::Good) };
                let place = files.real_path().map(|p| Text::from_os(p.as_os_str())).unwrap_or_default();
                let arrived = Text::from_os(candidate);
                let place_of = |folder: &Text| crate::provider::Provider::join(&crate::local::LocalProvider, folder, &arrived);
                let looked = files.try_clone().map_err(|e| Error::from_io(&e, &path)).and_then(|own| (look.after)(&LocalDir::of_fd(own, place.clone()), &arrived));
                let Err(why) = looked else { return Ok(Put::Good) };
                // as it was, and onto nothing
                return match files.rename(candidate, fd, &os_name, false) {
                    Ok(()) => {
                        let _ = info.unlink(&record, false);
                        // (what the error is about has its old place again)
                        Err(why.with_path(&path))
                    }
                    Err(_) => Ok(Put::Other { place: Some(place_of(&place)), why }),
                };
            };
            let _ = info.unlink(&record, false);
            match e.raw_os_error() {
                // something has the name in `files` and no record: the next name
                Some(libc::EEXIST) => continue,
                Some(libc::EXDEV) => return Err(no_trash("the trash is on another volume").with_errno(libc::EXDEV)),
                _ => return Err(Error::from_io(&e, &path)),
            }
        }
        Err(no_trash("no free name in the trash"))
    }
}

#[cfg(windows)]
pub(crate) mod platform {
    use std::os::windows::ffi::OsStrExt;

    use super::{no_trash, Look, Put};
    use crate::error::{Code, Error, Result};
    use crate::local::LocalDir;
    use crate::location::Flavor;
    use crate::provider::{check_entry_name, Control, Dir};
    use crate::sys::windows as win;
    use crate::text::Text;

    /// The longest path the shell call takes, with its NUL (MAX_PATH).
    const MAX_PATH: usize = 260;
    /// GetDriveTypeW: a fixed disk.
    const DRIVE_FIXED: u32 = 3;

    /// The room a test gives the bin in place of the volume's (0: none).
    #[cfg(test)]
    pub static TEST_ROOM: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

    /// What `put` goes by for the volume an entry is on.
    #[derive(Clone, Copy, Debug)]
    pub struct Volume {
        /// `GetDriveTypeW` of the volume's mount point.
        pub drive_type: u32,
        /// The user's settings; None when they cannot be found out.
        pub rules: Option<win::BinRules>,
        /// The size of the volume in bytes.
        pub total: Option<u64>,
    }

    impl Volume {
        fn of(root: &str) -> Volume {
            Volume {
                drive_type: win::drive_type(root),
                rules: win::bin_rules(root),
                total: win::disk_space(std::path::Path::new(root)).ok().map(|(total, _)| total),
            }
        }
    }

    /// A test changes what the system says about the volume.
    #[cfg(test)]
    pub static TEST_VOLUME: std::sync::Mutex<Option<fn(Volume) -> Volume>> = std::sync::Mutex::new(None);
    /// A test's stand-in for the shell call, so that a check that fails to
    /// stop an entry puts nothing into the bin of the user who runs the test.
    #[cfg(test)]
    pub static TEST_SHELL: std::sync::Mutex<Option<fn(&Text) -> std::io::Result<()>>> = std::sync::Mutex::new(None);
    /// Held by every test that sets one of the statics above or uses the
    /// real bin.
    #[cfg(test)]
    pub static TEST_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn shell(path: &Text) -> std::io::Result<()> {
        #[cfg(test)]
        if let Some(stand_in) = *crate::events::lock(&TEST_SHELL) {
            return stand_in(path);
        }
        win::recycle(path)
    }

    /// Can the shell be given this name as it is? Not one that Win32 reads
    /// as another name.
    fn plain_name(name: &Text) -> bool {
        let last = name.chars().last();
        check_entry_name(name, Flavor::Windows).is_ok() && last != Some('.' as u32) && last != Some(' ' as u32)
    }

    /// The bytes below the folder `name` of `dir`, and the length of the
    /// longest path inside it, counted from the folder (in UTF-16 units,
    /// with the separators).
    fn measure(dir: &dyn Dir, name: &Text, ctl: &Control, depth: u32) -> Result<(u64, usize)> {
        ctl.check()?;
        if depth > crate::ops::MAX_DEPTH {
            return Err(no_trash("the folder is too deep"));
        }
        let sub = dir.open_dir(name, false, ctl)?;
        let mut entries = Vec::new();
        sub.list(ctl, &mut |e| {
            entries.push(e);
            Ok(())
        })?;
        let (mut bytes, mut longest) = (0u64, 0usize);
        for e in entries {
            let own = 1 + e.name.to_wide().len();
            if e.is_dir() && !e.is_link() {
                let (b, l) = measure(&*sub, &e.name, ctl, depth + 1)?;
                bytes = bytes.saturating_add(b);
                longest = longest.max(own + l);
            } else {
                bytes = bytes.saturating_add(e.stat.as_ref().and_then(|s| s.size).unwrap_or(0));
                longest = longest.max(own);
            }
        }
        Ok((bytes, longest))
    }

    /// Where in a Recycle Bin the open entry is: the folder and the name. None:
    /// it is in none.
    fn in_bin(held: &std::fs::File) -> Option<(Text, Text)> {
        let at = win::final_path(held).ok()?;
        let wide: Vec<u16> = at.parent()?.as_os_str().encode_wide().collect();
        let folder = Text::from_wide(&wide).to_string_lossy();
        folder.split('\\').any(|part| part.eq_ignore_ascii_case("$Recycle.Bin")).then_some(())?;
        let name: Vec<u16> = at.file_name()?.encode_wide().collect();
        let long = [92, 92, 63, 92];
        Some((Text::from_wide(wide.strip_prefix(&long).unwrap_or(&wide)), Text::from_wide(&name)))
    }

    pub fn put(local: &LocalDir, name: &Text, ctl: &Control, look: Option<&Look<'_>>) -> Result<Put> {
        let handle = local.handle();
        let path = local.child_path(name);
        let io = |e: std::io::Error| Error::from_io(&e, &path);
        if !plain_name(name) {
            return Err(no_trash("a name the shell reads as another one"));
        }
        let info = win::stat_at(handle, name, false).map_err(io)?;
        if info.attrs & win::ATTR_REPARSE != 0 {
            return Err(no_trash("a link or another reparse point"));
        }
        // where the open folder is now, as the system says: \\?\C:\dir
        let where_now = || -> Result<Text> {
            let folder: Vec<u16> = win::final_path(handle).map_err(io)?.as_os_str().encode_wide().collect();
            Ok(Text::from_wide(&folder))
        };
        let named = where_now()?;
        let folder = named.to_string_lossy();
        let elsewhere = || Error::unsupported("the Recycle Bin of a place that is not on this machine").with_path(&path);
        let plain = folder.strip_prefix("\\\\?\\").ok_or_else(elsewhere)?;
        let on_drive = plain.len() >= 3 && plain.as_bytes()[1] == b':' && plain.as_bytes()[2] == b'\\';
        if !on_drive || crate::local::Away::new().holds(&Text::from(plain)) {
            return Err(elsewhere());
        }
        if plain[3..].split('\\').filter(|part| !part.is_empty()).any(|part| !plain_name(&Text::from(part))) {
            return Err(no_trash("a folder name the shell reads as another one"));
        }
        // the volume the folder is on, which is not always the drive of
        // its letter: a volume can be mounted at a folder
        let Ok(root) = win::volume_root(plain) else {
            return Err(no_trash("the volume of the folder is not known"));
        };
        let volume = Volume::of(&root);
        #[cfg(test)]
        let volume = match *crate::events::lock(&TEST_VOLUME) {
            Some(change) => change(volume),
            None => volume,
        };
        if volume.drive_type != DRIVE_FIXED {
            return Err(no_trash("no Recycle Bin on this kind of drive"));
        }
        let Some(rules) = volume.rules else {
            return Err(no_trash("the settings of the Recycle Bin are not known"));
        };
        if rules.nuke {
            return Err(no_trash("the Recycle Bin is switched off"));
        }
        let mut full = Text::from(plain.trim_end_matches('\\'));
        full.push_str("\\");
        full.push(name);
        let length = full.to_wide().len();
        let is_folder = info.attrs & win::ATTR_DIRECTORY != 0;
        let (bytes, inside) = if is_folder { measure(local, name, ctl, 0)? } else { (info.size, 0) };
        if length + inside >= MAX_PATH {
            return Err(no_trash("the path is too long for the Recycle Bin"));
        }
        let room = match rules.max_bytes {
            Some(most) => most,
            // no setting yet: the system's default is at least a twentieth
            None => match volume.total {
                Some(total) => total / 20,
                None => return Err(no_trash("the size of the Recycle Bin is not known")),
            },
        };
        #[cfg(test)]
        let room = match TEST_ROOM.load(std::sync::atomic::Ordering::SeqCst) {
            0 => room,
            given => given,
        };
        if bytes > room {
            return Err(no_trash("too big for the Recycle Bin"));
        }
        ctl.check()?;
        // (what is in a folder was counted since: that can take long)
        if where_now()? != named {
            return Err(Error::new(Code::Io).with_path(&path).with_detail("the folder was moved meanwhile"));
        }
        let changed = |why: &str| Error::new(Code::Other(crate::ops::CHANGED)).with_path(&path).with_detail(why);
        let mut held = None;
        if let Some(look) = look {
            let entry = win::watch_at(handle, name).map_err(io)?;
            (look.before)()?;
            // (the handle is to be the one of the entry that was looked at)
            // (a number that says nothing: what else it tells has to agree)
            let id = |info: win::HandleInfo| {
                let bare = (!crate::provider::is_number(info.index)).then_some((info.created, info.written, info.changed, info.size));
                (info.volume, info.index, bare)
            };
            if id(win::file_info(&entry).map_err(io)?) != id(win::stat_at(handle, name, false).map_err(io)?) {
                return Err(changed("another entry has the name"));
            }
            held = Some((entry, look));
        }
        // any error of the shell is "not deleted", whatever became of the
        // entry; and without an error the entry must be gone
        shell(&full).map_err(io)?;
        let gone = matches!(win::stat_at(handle, name, false), Err(e) if e.kind() == std::io::ErrorKind::NotFound);
        if let Some((entry, look)) = held {
            if let Some((folder, arrived)) = in_bin(&entry) {
                let mut place = folder.clone();
                place.push_str("\\");
                place.push(&arrived);
                return Ok(match LocalDir::open(&folder, false).and_then(|bin| (look.after)(&bin, &arrived)) {
                    Ok(()) => Put::Good,
                    Err(why) => Put::Other { place: Some(place), why },
                });
            }
            if gone {
                return Ok(Put::Other { place: None, why: changed("another entry had the name when the shell took it, or it is not in the Recycle Bin") });
            }
        }
        if gone {
            return Ok(Put::Good);
        }
        Err(Error::new(Code::Io).with_path(&path).with_detail("the shell left the entry where it was"))
    }
}

#[cfg(all(test, unix))]
mod tests {
    use std::ffi::OsStr;
    use std::fs;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    use super::platform::{put_with, top_trash, Rules};
    use super::*;
    use crate::ops::NO_TRASH;
    use crate::sys::unix::{self, DirFd};
    use crate::testutil::TempTree;

    fn rules(t: &TempTree) -> Rules {
        Rules { home: t.native("home/Trash"), uid: unix::euid() }
    }

    fn put(t: &TempTree, dir: &str, name: &str) -> Result<()> {
        let local = LocalDir::open(&t.path(dir), true).unwrap();
        put_with(&local, &Text::from(name), &Control::new(), &rules(t), None).map(drop)
    }

    fn names(t: &TempTree, rel: &str) -> Vec<String> {
        let mut out: Vec<String> = fs::read_dir(t.native(rel)).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
        out.sort();
        out
    }

    fn mode(t: &TempTree, rel: &str) -> u32 {
        fs::symlink_metadata(t.native(rel)).unwrap().mode() & 0o7777
    }

    #[test]
    fn the_home_trash_takes_an_entry_with_its_record() {
        let t = TempTree::new("trash-home");
        t.dir("work/folder/sub");
        t.file("work/doc.txt", b"first");
        t.file("work/my file \u{e4}.txt", b"spaces");
        t.file("work/folder/sub/deep", b"deep");
        t.file("work/target", b"target");
        std::os::unix::fs::symlink(t.native("work/target"), t.native("work/link")).unwrap();

        put(&t, "work", "doc.txt").unwrap();
        assert_eq!(names(&t, "home/Trash"), vec!["files", "info"]);
        assert_eq!(t.read("home/Trash/files/doc.txt"), b"first");
        // the record: where it was, as a quoted path, and when it went
        let record = String::from_utf8(t.read("home/Trash/info/doc.txt.trashinfo")).unwrap();
        let lines: Vec<&str> = record.lines().collect();
        assert_eq!(lines.len(), 3, "{record}");
        assert_eq!(lines[0], "[Trash Info]");
        let real = fs::canonicalize(t.native("work")).unwrap();
        assert_eq!(lines[1], format!("Path={}/doc.txt", real.display()));
        let date = lines[2].strip_prefix("DeletionDate=").expect("a date");
        assert_eq!(date.len(), 19, "{date}");
        assert!(date.as_bytes()[10] == b'T' && date.starts_with("20"), "{date}");
        // the trash and what is in it are the user's alone
        assert_eq!((mode(&t, "home/Trash"), mode(&t, "home/Trash/files"), mode(&t, "home/Trash/info")), (0o700, 0o700, 0o700));
        assert_eq!(mode(&t, "home/Trash/info/doc.txt.trashinfo"), 0o600);

        // a name that is taken in the trash: another name, nothing replaced
        t.file("work/doc.txt", b"second");
        put(&t, "work", "doc.txt").unwrap();
        assert_eq!(t.read("home/Trash/files/doc.txt"), b"first");
        assert_eq!(t.read("home/Trash/files/doc.txt.2"), b"second");
        assert!(t.native("home/Trash/info/doc.txt.2.trashinfo").exists());

        // spaces and letters outside ASCII are quoted in the record
        put(&t, "work", "my file \u{e4}.txt").unwrap();
        let record = String::from_utf8(t.read("home/Trash/info/my file \u{e4}.txt.trashinfo")).unwrap();
        assert!(record.contains("/my%20file%20%C3%A4.txt\n"), "{record}");

        // a folder goes whole; a link goes as the link
        put(&t, "work", "folder").unwrap();
        assert_eq!(t.read("home/Trash/files/folder/sub/deep"), b"deep");
        put(&t, "work", "link").unwrap();
        assert!(fs::symlink_metadata(t.native("home/Trash/files/link")).unwrap().file_type().is_symlink());
        assert_eq!(names(&t, "work"), vec!["target"]);
        assert_eq!(t.read("work/target"), b"target");

        // something that is not there, and a name that is none
        assert_eq!(put(&t, "work", "nosuch").unwrap_err().code, Code::NotFound);
        assert_eq!(put(&t, "work", "..").unwrap_err().code, Code::InvalidName);
        assert_eq!(names(&t, "work"), vec!["target"]);
    }

    #[test]
    fn nothing_in_the_trash_is_written_through_a_link() {
        let t = TempTree::new("trash-links");
        t.dir("work");
        t.dir("home/Trash/files");
        t.dir("home/Trash/info");
        t.dir("elsewhere");
        t.file("victim", b"victim");
        t.file("work/doc", b"doc");
        // a link where the record would go: the record gets another name
        std::os::unix::fs::symlink(t.native("victim"), t.native("home/Trash/info/doc.trashinfo")).unwrap();
        put(&t, "work", "doc").unwrap();
        assert_eq!(t.read("victim"), b"victim");
        assert_eq!(t.read("home/Trash/files/doc.2"), b"doc");
        assert!(t.native("home/Trash/info/doc.2.trashinfo").exists());
        // a file of that name in `files` already: not replaced
        t.file("work/doc", b"again");
        t.file("home/Trash/files/doc.3", b"kept");
        // the record `doc.3.trashinfo` is free, the name in `files` is not:
        // the move replaces nothing, that record goes again, the next name is taken
        put(&t, "work", "doc").unwrap();
        assert_eq!(t.read("home/Trash/files/doc.3"), b"kept");
        assert_eq!(t.read("home/Trash/files/doc.4"), b"again");
        assert!(!t.native("home/Trash/info/doc.3.trashinfo").exists());
        assert!(t.native("home/Trash/info/doc.4.trashinfo").exists());
        t.file("work/doc", b"again");

        // `files` is a link to another place: the trash cannot be used
        for name in ["doc.2", "doc.3", "doc.4"] {
            fs::remove_file(t.native(&format!("home/Trash/files/{name}"))).unwrap();
        }
        fs::remove_dir(t.native("home/Trash/files")).unwrap();
        std::os::unix::fs::symlink(t.native("elsewhere"), t.native("home/Trash/files")).unwrap();
        let e = put(&t, "work", "doc").unwrap_err();
        assert_eq!(e.code, Code::Other(NO_TRASH), "{e}");
        assert!(names(&t, "elsewhere").is_empty());
        assert_eq!(t.read("work/doc"), b"again");
        // and so is a home trash that is a link to a folder of another user
        // (here: a trash that is no folder at all)
        fs::remove_file(t.native("home/Trash/files")).unwrap();
        fs::remove_dir_all(t.native("home/Trash")).unwrap();
        t.file("home/Trash", b"a file");
        let e = put(&t, "work", "doc").unwrap_err();
        assert_eq!(e.code, Code::Other(NO_TRASH), "{e}");
        assert_eq!(t.read("work/doc"), b"again");
    }

    #[test]
    fn the_trash_of_a_volume_is_checked_as_the_specification_says() {
        let t = TempTree::new("trash-top");
        let uid = unix::euid();
        let own = format!(".Trash-{uid}");
        let ino = |rel: &str| fs::metadata(t.native(rel)).unwrap().ino();
        let found = |top: &str| top_trash(&DirFd::open(&t.native(top)).unwrap(), uid).map(|dir| dir.own_stat().unwrap().ino);

        // no `.Trash`: `.Trash-$uid` is made, for the user alone
        t.dir("plain");
        assert_eq!(found("plain"), Some(ino(&format!("plain/{own}"))));
        assert_eq!(mode(&t, &format!("plain/{own}")), 0o700);

        // `.Trash` without the sticky bit is not used
        t.dir("loose/.Trash");
        fs::set_permissions(t.native("loose/.Trash"), fs::Permissions::from_mode(0o777)).unwrap();
        assert_eq!(found("loose"), Some(ino(&format!("loose/{own}"))));
        assert!(names(&t, "loose/.Trash").is_empty());

        // `.Trash` with the sticky bit: `$uid` in it
        t.dir("sticky/.Trash");
        fs::set_permissions(t.native("sticky/.Trash"), fs::Permissions::from_mode(0o1777)).unwrap();
        assert_eq!(found("sticky"), Some(ino(&format!("sticky/.Trash/{uid}"))));
        assert_eq!(mode(&t, &format!("sticky/.Trash/{uid}")), 0o700);
        assert_eq!(names(&t, "sticky"), vec![".Trash"]);

        // `.Trash` is a link (to a sticky folder): not used
        t.dir("linked");
        std::os::unix::fs::symlink(t.native("sticky/.Trash"), t.native("linked/.Trash")).unwrap();
        assert_eq!(found("linked"), Some(ino(&format!("linked/{own}"))));

        // `.Trash-$uid` is a link: no trash on this volume
        t.dir("trap");
        t.dir("trap-target");
        std::os::unix::fs::symlink(t.native("trap-target"), t.native(&format!("trap/{own}"))).unwrap();
        assert_eq!(found("trap"), None);
        assert!(names(&t, "trap-target").is_empty());

        // `$uid` inside a sticky `.Trash` is a link: the other folder is tried
        t.dir("trap2/.Trash");
        fs::set_permissions(t.native("trap2/.Trash"), fs::Permissions::from_mode(0o1777)).unwrap();
        std::os::unix::fs::symlink(t.native("trap-target"), t.native(&format!("trap2/.Trash/{uid}"))).unwrap();
        assert_eq!(found("trap2"), Some(ino(&format!("trap2/{own}"))));
        assert!(names(&t, "trap-target").is_empty());
        let _ = OsStr::new("");
    }

    #[test]
    fn a_trash_folder_of_another_user_is_not_used() {
        let t = TempTree::new("trash-owner");
        // every folder here belongs to the user who runs the test; asked
        // for as some other user, none of them is that user's
        let other = unix::euid().wrapping_add(1);
        let found = |top: &str| top_trash(&DirFd::open(&t.native(top)).unwrap(), other).is_some();
        // `.Trash-$uid`: there already, or made by the call itself
        t.dir(&format!("there/.Trash-{other}"));
        assert!(!found("there"));
        t.dir("made");
        assert!(!found("made"));
        // `$uid` inside a sticky `.Trash`
        t.dir(&format!("sticky/.Trash/{other}"));
        fs::set_permissions(t.native("sticky/.Trash"), fs::Permissions::from_mode(0o1777)).unwrap();
        assert!(!found("sticky"));
        // the home trash, and with it the whole call: nothing goes anywhere
        t.dir("work");
        t.dir("home/Trash");
        t.file("work/doc", b"doc");
        let local = LocalDir::open(&t.path("work"), true).unwrap();
        let rules = Rules { home: t.native("home/Trash"), uid: other };
        let e = put_with(&local, &Text::from("doc"), &Control::new(), &rules, None).unwrap_err();
        assert_eq!(e.code, Code::Other(NO_TRASH), "{e}");
        assert_eq!(t.read("work/doc"), b"doc");
        assert!(names(&t, "home/Trash").is_empty());
    }
}

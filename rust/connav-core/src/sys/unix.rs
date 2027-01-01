//! POSIX calls of the engine that the standard library does not have. Each
//! function is safe to call; the `unsafe` inside says why it holds.

use std::ffi::{CStr, CString, OsStr, OsString};
use std::fs::File;
use std::io;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::io::{AsRawFd, FromRawFd, IntoRawFd, OwnedFd};
use std::path::Path;

fn cstr(path: &Path) -> io::Result<CString> {
    CString::new(path.as_os_str().as_bytes()).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))
}

/// `(total bytes, bytes this user may still write)` of the file system
/// `path` is on. Blocks on a network mount that does not answer.
pub fn disk_space(path: &Path) -> io::Result<(u64, u64)> {
    let name = cstr(path)?;
    // SAFETY: `vfs` is plain data that the call fills; zeroed is valid.
    let mut vfs: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: `name` is NUL-terminated and `vfs` is valid for the call.
    if unsafe { libc::statvfs(name.as_ptr(), &mut vfs) } != 0 {
        return Err(io::Error::last_os_error());
    }
    let unit = vfs.f_frsize as u64;
    Ok(((vfs.f_blocks as u64).saturating_mul(unit), (vfs.f_bavail as u64).saturating_mul(unit)))
}

/// `id` as the number of a process or a group that one call can mean: 0 and
/// -1 are all of a group or all there are, and 1 is the first process.
fn one_process(id: u32) -> io::Result<libc::pid_t> {
    libc::pid_t::try_from(id).ok().filter(|id| *id > 1).ok_or_else(|| io::Error::from_raw_os_error(libc::ESRCH))
}

/// Has the child `pid` of this process ended? It is not reaped by this: its
/// number is nobody else's until somebody waits for it. An error for a number
/// that is no child, or one that was waited for.
pub fn has_ended(pid: u32) -> io::Result<bool> {
    let pid = one_process(pid)?;
    // SAFETY: siginfo_t is plain data that the call fills; zeroed is valid.
    let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
    // SAFETY: `info` is valid for the call.
    if unsafe { libc::waitid(libc::P_PID, pid as libc::id_t, &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) } != 0 {
        return Err(io::Error::last_os_error());
    }
    // (left at zero while the child runs)
    Ok(info.si_signo != 0)
}

/// Ends every process of the group that the child `pid` leads, the child too.
/// Only for a child that was not waited for (`has_ended` says so, an error
/// otherwise): after that the number can be another group's.
pub fn end_group(pid: u32) -> io::Result<()> {
    has_ended(pid)?;
    // SAFETY: no memory is touched; the number is more than 1.
    if unsafe { libc::kill(-one_process(pid)?, libc::SIGKILL) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Is there a process in the group `id` that this one may signal? One that has
/// ended counts until its parent has waited for it. Nothing is sent.
pub fn group_is_there(id: u32) -> bool {
    // SAFETY: no memory is touched; signal 0 is none.
    one_process(id).is_ok_and(|id| unsafe { libc::kill(-id, 0) } == 0)
}

/// See `DirFd::rename_fallback`; the descriptors may be `AT_FDCWD`.
fn rename_fallback(from_fd: libc::c_int, a: &std::ffi::CStr, to_fd: libc::c_int, b: &std::ffi::CStr) -> io::Result<()> {
    // SAFETY: both descriptors are open (or AT_FDCWD); both names are
    // NUL-terminated; flags 0 follow no link.
    if unsafe { libc::linkat(from_fd, a.as_ptr(), to_fd, b.as_ptr(), 0) } == 0 {
        // SAFETY: the descriptor is open; the name is NUL-terminated.
        if unsafe { libc::unlinkat(from_fd, a.as_ptr(), 0) } != 0 {
            let e = io::Error::last_os_error();
            // SAFETY: as above; takes the second name away again.
            unsafe { libc::unlinkat(to_fd, b.as_ptr(), 0) };
            return Err(e);
        }
        return Ok(());
    }
    let e = io::Error::last_os_error();
    match e.raw_os_error() {
        // a folder, or a file system without hard links: two steps
        Some(libc::EPERM) | Some(libc::EOPNOTSUPP) | Some(libc::EMLINK) | Some(libc::ENOSYS) => {}
        _ => return Err(e),
    }
    // SAFETY: stat is plain data; zeroed is valid.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: the descriptor is open; the name is NUL-terminated; `st` is a
    // stat the call fills.
    if unsafe { libc::fstatat(to_fd, b.as_ptr(), &mut st, libc::AT_SYMLINK_NOFOLLOW) } == 0 {
        return Err(io::Error::from_raw_os_error(libc::EEXIST));
    }
    // SAFETY: both descriptors are open; both names are NUL-terminated.
    if unsafe { libc::renameat(from_fd, a.as_ptr(), to_fd, b.as_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// A time for `utimensat` and `futimens`; None leaves the time alone. A
/// time whose seconds do not fit into a `time_t` is EINVAL: it is never cut
/// down to another time.
fn timespec(ns: Option<i128>) -> io::Result<libc::timespec> {
    // SAFETY: timespec is plain data; zeroed is valid (some targets have
    // padding fields that cannot be named).
    let mut ts: libc::timespec = unsafe { std::mem::zeroed() };
    match ns {
        None => ts.tv_nsec = libc::UTIME_OMIT as _,
        Some(ns) => {
            let invalid = |_| io::Error::from_raw_os_error(libc::EINVAL);
            ts.tv_sec = libc::time_t::try_from(ns.div_euclid(1_000_000_000)).map_err(invalid)?;
            // 0 ..= 999_999_999: fits every type the field has
            ts.tv_nsec = ns.rem_euclid(1_000_000_000) as _;
        }
    }
    Ok(ts)
}

/// Owner and group of the open file; None leaves one alone. Through the
/// descriptor: the file that was opened, whatever its name points to now.
pub fn fchown(file: &File, uid: Option<u32>, gid: Option<u32>) -> io::Result<()> {
    // -1 is "do not change"
    let uid = uid.map_or(!0 as libc::uid_t, |u| u as libc::uid_t);
    let gid = gid.map_or(!0 as libc::gid_t, |g| g as libc::gid_t);
    // SAFETY: the descriptor is open for as long as `file` is borrowed.
    if unsafe { libc::fchown(file.as_raw_fd(), uid, gid) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// The permission bits of the open file, through the descriptor.
pub fn fchmod(file: &File, mode: u32) -> io::Result<()> {
    // SAFETY: the descriptor is open for as long as `file` is borrowed.
    if unsafe { libc::fchmod(file.as_raw_fd(), (mode & 0o7777) as libc::mode_t) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Access and modification time of the open file (nanoseconds since 1970;
/// None leaves one alone), through the descriptor.
pub fn futimens(file: &File, atime_ns: Option<i128>, mtime_ns: Option<i128>) -> io::Result<()> {
    let times = [timespec(atime_ns)?, timespec(mtime_ns)?];
    // SAFETY: the descriptor is open for as long as `file` is borrowed;
    // `times` is the two-element array futimens(3) reads.
    if unsafe { libc::futimens(file.as_raw_fd(), times.as_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// The process's file creation mask.
pub fn umask() -> u32 {
    // Linux tells it without a change to it
    #[cfg(any(target_os = "linux", target_os = "android"))]
    if let Ok(status) = std::fs::read_to_string("/proc/self/status") {
        for line in status.lines() {
            if let Some(value) = line.strip_prefix("Umask:") {
                if let Ok(mask) = u32::from_str_radix(value.trim(), 8) {
                    return mask & 0o777;
                }
            }
        }
    }
    // elsewhere the only way to read the mask is to set it; another thread
    // that creates a file between the two calls gets a private file, never
    // a wider one
    // SAFETY: umask takes and returns plain numbers and cannot fail.
    let old = unsafe { libc::umask(0o077) };
    // SAFETY: as above; puts the mask back.
    unsafe { libc::umask(old) };
    old as u32 & 0o777
}

/// What `fstatat` tells of an entry, as plain numbers. Times are
/// nanoseconds since 1970.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RawStat {
    pub mode: u32,
    pub size: u64,
    pub uid: u32,
    pub gid: u32,
    pub nlink: u64,
    pub mtime_ns: i128,
    pub ctime_ns: i128,
    pub atime_ns: i128,
    pub dev: u64,
    pub ino: u64,
}

/// The name of one entry of a folder, for a call that is relative to the
/// folder's descriptor: a name with a `/`, `.`, `..` and the empty name
/// would lead out of the folder and are refused.
fn one_name(name: &OsStr) -> io::Result<CString> {
    let b = name.as_bytes();
    if b.is_empty() || b == b"." || b == b".." || b.contains(&b'/') {
        return Err(io::Error::from_raw_os_error(libc::EINVAL));
    }
    CString::new(b).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))
}

const DIR_FLAGS: libc::c_int = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;

/// A folder that is open, reached without following a link at its last
/// name. What is asked through it is asked of this folder, whatever its
/// path names by now: the names in it, an entry's facts, a folder below it,
/// the removal of an entry. For a walk that must not be led out of the tree
/// it walks (a recursive delete).
///
/// The calls are those of the C library without the `64` suffix: right on
/// the 64-bit systems the engine is built for.
pub struct DirFd {
    fd: OwnedFd,
}

impl DirFd {
    /// Opens the folder `path`. A symbolic link at the last name is not
    /// followed: the call fails (ELOOP or ENOTDIR), as it does for anything
    /// that is no folder.
    pub fn open(path: &Path) -> io::Result<DirFd> {
        let name = cstr(path)?;
        // SAFETY: `name` is NUL-terminated and lives across the call; the
        // flags create nothing, so open(2) reads no third argument.
        let fd = unsafe { libc::open(name.as_ptr(), DIR_FLAGS) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// Opens the folder called `name` in this folder, the same way: a link
    /// is not followed, and the name is looked up in the folder that is
    /// open, not along a path.
    pub fn open_child(&self, name: &OsStr) -> io::Result<DirFd> {
        let name = one_name(name)?;
        // SAFETY: the descriptor is open for as long as `self` lives; `name`
        // is NUL-terminated; the flags create nothing.
        let fd = unsafe { libc::openat(self.fd.as_raw_fd(), name.as_ptr(), DIR_FLAGS) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// The facts of the entry `name` of this folder; with `follow`, of what
    /// a link points to.
    pub fn stat(&self, name: &OsStr, follow: bool) -> io::Result<RawStat> {
        let name = one_name(name)?;
        // SAFETY: `st` is plain data that the call fills; zeroed is valid.
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        let flags = if follow { 0 } else { libc::AT_SYMLINK_NOFOLLOW };
        // SAFETY: the descriptor is open; `name` is NUL-terminated; `st` is
        // valid for the call.
        if unsafe { libc::fstatat(self.fd.as_raw_fd(), name.as_ptr(), &mut st, flags) } != 0 {
            return Err(io::Error::last_os_error());
        }
        let st = raw_stat(&st);
        #[cfg(test)]
        let st = match faults::place_in(self.fd.as_raw_fd(), OsStr::from_bytes(name.as_bytes())).filter(|_| !follow) {
            Some(place) => RawStat { dev: place.0, ..st },
            None => st,
        };
        Ok(st)
    }

    /// The names in this folder, without `.` and `..`, in the folder's own
    /// order; with each, what the folder itself tells of its kind where the
    /// system has that: `(is a link, is a folder)`.
    pub fn names(&self) -> io::Result<Vec<(OsString, Option<(bool, bool)>)>> {
        self.names_until(&|| false)
    }

    /// `names` that asks `stop` after every 1024 names and ends with
    /// `Interrupted` when it says yes: a folder of millions of entries on
    /// a slow medium can be given up.
    pub fn names_until(&self, stop: &dyn Fn() -> bool) -> io::Result<Vec<(OsString, Option<(bool, bool)>)>> {
        // the stream gets a descriptor of its own, which it closes
        let copy = self.fd.try_clone()?.into_raw_fd();
        // SAFETY: `copy` is an open descriptor that nobody else owns.
        let stream = unsafe { libc::fdopendir(copy) };
        if stream.is_null() {
            let e = io::Error::last_os_error();
            // SAFETY: the stream was not made, so `copy` is still ours to close.
            unsafe { libc::close(copy) };
            return Err(e);
        }
        struct Stream(*mut libc::DIR);
        impl Drop for Stream {
            fn drop(&mut self) {
                // SAFETY: the stream is open and closed once, here.
                unsafe { libc::closedir(self.0) };
            }
        }
        let stream = Stream(stream);
        // the copy shares its position with the descriptor: start at the top
        // SAFETY: the stream is open.
        unsafe { libc::rewinddir(stream.0) };
        let mut out = Vec::new();
        loop {
            clear_errno();
            // SAFETY: the stream is open; the entry it returns is valid
            // until the next call on the same stream.
            let entry = unsafe { libc::readdir(stream.0) };
            if entry.is_null() {
                let e = io::Error::last_os_error();
                return match e.raw_os_error() {
                    Some(n) if n != 0 && ERRNO_TELLS => Err(e),
                    _ => Ok(out),
                };
            }
            // SAFETY: `d_name` of a valid entry is a NUL-terminated string.
            let name = unsafe { CStr::from_ptr((&raw const (*entry).d_name).cast::<libc::c_char>()) }.to_bytes();
            if name == b"." || name == b".." {
                continue;
            }
            let kind = kind_at(entry);
            out.push((OsString::from_vec(name.to_vec()), kind));
            if out.len() % 1024 == 0 && stop() {
                return Err(io::Error::from(io::ErrorKind::Interrupted));
            }
        }
    }

    /// Removes the entry `name` of this folder: with `folder` an empty
    /// folder, else anything that is no folder (a link itself, never what
    /// it points to).
    pub fn unlink(&self, name: &OsStr, folder: bool) -> io::Result<()> {
        let name = one_name(name)?;
        let flags = if folder { libc::AT_REMOVEDIR } else { 0 };
        // SAFETY: the descriptor is open; `name` is NUL-terminated.
        if unsafe { libc::unlinkat(self.fd.as_raw_fd(), name.as_ptr(), flags) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

fn raw_stat(st: &libc::stat) -> RawStat {
    let ns = |s: libc::time_t, n: libc::c_long| s as i128 * 1_000_000_000 + n as i128;
    RawStat {
        mode: st.st_mode as u32,
        size: st.st_size as u64,
        uid: st.st_uid as u32,
        gid: st.st_gid as u32,
        nlink: st.st_nlink as u64,
        mtime_ns: ns(st.st_mtime, st.st_mtime_nsec as libc::c_long),
        ctime_ns: ns(st.st_ctime, st.st_ctime_nsec as libc::c_long),
        atime_ns: ns(st.st_atime, st.st_atime_nsec as libc::c_long),
        dev: st.st_dev as u64,
        ino: st.st_ino as u64,
    }
}

// What a job does inside a folder it holds open. Every call below names one
// entry of this folder (`one_name` refuses anything else) and is answered
// by the folder that is open, whatever its path names by now: openat(2),
// mkdirat(2), symlinkat(2), readlinkat(2), renameat(2), fchownat(2),
// utimensat(2), fstat(2) (the Linux man-pages of those names).
impl DirFd {
    /// Opens the folder `path` and follows a link at its last name: for a
    /// folder this machine is set up with (the home folder the trash is in),
    /// never for a path out of a listing, a link or a job.
    pub fn open_follow(path: &Path) -> io::Result<DirFd> {
        let name = cstr(path)?;
        // SAFETY: `name` is NUL-terminated and lives across the call; the
        // flags create nothing, so open(2) reads no third argument.
        let fd = unsafe { libc::open(name.as_ptr(), libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// `open_child` that follows a link at `name` (a copy that was told to
    /// copy what links point to).
    pub fn open_child_follow(&self, name: &OsStr) -> io::Result<DirFd> {
        let name = one_name(name)?;
        // SAFETY: the descriptor is open for as long as `self` lives; `name`
        // is NUL-terminated; the flags create nothing.
        let fd = unsafe {
            libc::openat(self.fd.as_raw_fd(), name.as_ptr(), libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC)
        };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// A second descriptor of the same open folder.
    pub fn try_clone(&self) -> io::Result<DirFd> {
        Ok(DirFd { fd: self.fd.try_clone()? })
    }

    /// The facts of this folder itself.
    pub fn own_stat(&self) -> io::Result<RawStat> {
        // SAFETY: `st` is plain data that the call fills; zeroed is valid.
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        // SAFETY: the descriptor is open; `st` is valid for the call.
        if unsafe { libc::fstat(self.fd.as_raw_fd(), &mut st) } != 0 {
            return Err(io::Error::last_os_error());
        }
        let st = raw_stat(&st);
        #[cfg(test)]
        let st = match faults::place(self.fd.as_raw_fd()) {
            Some(place) => RawStat { dev: place.0, ..st },
            None => st,
        };
        Ok(st)
    }

    /// The number of the mount this folder was opened in (`mount_id`).
    pub fn mount_id(&self) -> Option<u64> {
        mount_id(&self.fd)
    }

    /// The entry `name` itself, held and not opened: enough to ask for its
    /// rights (`sys::rights`).
    #[cfg(any(target_os = "linux", target_os = "android"))]
    pub fn hold(&self, name: &OsStr) -> io::Result<File> {
        self.open_file(name, libc::O_PATH | libc::O_NOFOLLOW, 0)
    }

    #[cfg(not(any(target_os = "linux", target_os = "android")))]
    pub fn hold(&self, _name: &OsStr) -> io::Result<File> {
        Err(io::Error::from_raw_os_error(libc::ENOTSUP))
    }

    /// The number of the mount the entry `name` is in: another than this
    /// folder's when something is mounted at the name. The entry is opened
    /// for that and for nothing else (`O_PATH`, open(2): "the file itself is
    /// not opened"), and a link is not followed.
    #[cfg(any(target_os = "linux", target_os = "android"))]
    pub fn mount_id_of(&self, name: &OsStr) -> Option<u64> {
        let held = self.open_file(name, libc::O_PATH | libc::O_NOFOLLOW, 0).ok()?;
        mount_id(&held)
    }

    #[cfg(not(any(target_os = "linux", target_os = "android")))]
    pub fn mount_id_of(&self, _name: &OsStr) -> Option<u64> {
        None
    }

    /// Opens the entry `name` of this folder with the flags of open(2);
    /// `O_CLOEXEC` is always added, `mode` counts when the flags create.
    pub fn open_file(&self, name: &OsStr, flags: libc::c_int, mode: u32) -> io::Result<File> {
        let name = one_name(name)?;
        // SAFETY: the descriptor is open; `name` is NUL-terminated; the mode
        // is passed as the unsigned int a variadic open reads.
        let fd = unsafe {
            libc::openat(self.fd.as_raw_fd(), name.as_ptr(), flags | libc::O_CLOEXEC, mode as libc::c_uint)
        };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(unsafe { File::from_raw_fd(fd) })
    }

    /// Creates the file `name` in this folder for writing, and only creates:
    /// `O_CREAT|O_EXCL` fails with EEXIST when the name is there, whatever
    /// it is; a symbolic link at the name is never followed, also not one
    /// that points nowhere (POSIX says so for `O_EXCL`; `O_NOFOLLOW` says it
    /// a second time). The file is private (mode 0600) until its owner
    /// widens it, and no child process inherits the descriptor.
    pub fn create_private(&self, name: &OsStr) -> io::Result<File> {
        self.open_file(name, libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW, 0o600)
    }

    /// Makes the folder `name` in this folder.
    pub fn mkdir(&self, name: &OsStr, mode: u32) -> io::Result<()> {
        let name = one_name(name)?;
        // SAFETY: the descriptor is open; `name` is NUL-terminated.
        if unsafe { libc::mkdirat(self.fd.as_raw_fd(), name.as_ptr(), mode as libc::mode_t) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Makes the symbolic link `name` in this folder; it holds `target`.
    pub fn symlink(&self, target: &OsStr, name: &OsStr) -> io::Result<()> {
        let name = one_name(name)?;
        let target = CString::new(target.as_bytes()).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
        // SAFETY: the descriptor is open; both strings are NUL-terminated.
        if unsafe { libc::symlinkat(target.as_ptr(), self.fd.as_raw_fd(), name.as_ptr()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// The text the symbolic link `name` of this folder holds.
    pub fn read_link(&self, name: &OsStr) -> io::Result<OsString> {
        #[cfg(test)]
        if self.real_path().is_some_and(|path| faults::has(&faults::UNREADABLE, &path.join(name))) {
            return Err(io::Error::from_raw_os_error(libc::EIO));
        }
        let name = one_name(name)?;
        let mut buf = vec![0u8; 256];
        loop {
            // SAFETY: the descriptor is open; `name` is NUL-terminated; the
            // buffer is passed with its true length.
            let n = unsafe {
                libc::readlinkat(self.fd.as_raw_fd(), name.as_ptr(), buf.as_mut_ptr().cast::<libc::c_char>(), buf.len())
            };
            if n < 0 {
                return Err(io::Error::last_os_error());
            }
            let n = n as usize;
            if n < buf.len() {
                buf.truncate(n);
                return Ok(OsString::from_vec(buf));
            }
            // the text may have been cut: ask again with more room
            if buf.len() >= (1 << 20) {
                return Err(io::Error::from_raw_os_error(libc::ENAMETOOLONG));
            }
            let longer = buf.len() * 4;
            buf.resize(longer, 0);
        }
    }

    /// Gives the entry `name` of this folder the name `to_name` in the
    /// folder `to`. Without `replace` an entry at the new name is EEXIST, in
    /// one step where the kernel can (Linux `renameat2` with
    /// `RENAME_NOREPLACE`); where it cannot, see `rename_fallback`.
    pub fn rename(&self, name: &OsStr, to: &DirFd, to_name: &OsStr, replace: bool) -> io::Result<()> {
        let (a, b) = (one_name(name)?, one_name(to_name)?);
        let (from_fd, to_fd) = (self.fd.as_raw_fd(), to.fd.as_raw_fd());
        if !replace {
            #[cfg(any(target_os = "linux", target_os = "android"))]
            {
                // SAFETY: both descriptors are open; both names are
                // NUL-terminated; the arguments are those of renameat2(2).
                let rc = unsafe {
                    libc::syscall(libc::SYS_renameat2, from_fd, a.as_ptr(), to_fd, b.as_ptr(), libc::RENAME_NOREPLACE)
                };
                if rc == 0 {
                    return Ok(());
                }
                let e = io::Error::last_os_error();
                match e.raw_os_error() {
                    Some(libc::ENOSYS) | Some(libc::EINVAL) | Some(libc::ENOTSUP) => {}
                    _ => return Err(e),
                }
            }
            return self.rename_fallback(name, to, to_name);
        }
        // SAFETY: both descriptors are open; both names are NUL-terminated.
        if unsafe { libc::renameat(from_fd, a.as_ptr(), to_fd, b.as_ptr()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Two entries of this folder change their names in one step (renameat2(2)
    /// with `RENAME_EXCHANGE`): there is no moment in which one of the names is
    /// not there. ENOSYS, EINVAL or ENOTSUP where that is not to be had.
    pub fn exchange(&self, a: &OsStr, b: &OsStr) -> io::Result<()> {
        let (_a, _b) = (one_name(a)?, one_name(b)?);
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            let fd = self.fd.as_raw_fd();
            // SAFETY: the descriptor is open; both names are NUL-terminated;
            // the arguments are those of renameat2(2).
            if unsafe { libc::syscall(libc::SYS_renameat2, fd, _a.as_ptr(), fd, _b.as_ptr(), libc::RENAME_EXCHANGE) } != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(not(any(target_os = "linux", target_os = "android")))]
        Err(io::Error::from_raw_os_error(libc::ENOSYS))
    }

    /// A rename that replaces nothing, for a kernel or a file system
    /// without `RENAME_NOREPLACE`.
    ///
    /// A file, a link or a special file gets its new name as a second name
    /// first (`linkat(2)`, which fails with EEXIST when the name is taken
    /// and follows no link), and then loses the old one: nothing is ever
    /// replaced, and there is no moment in which the entry has no name.
    /// When the old name cannot be removed, the new one is taken away again.
    ///
    /// A folder cannot have two names, and some file systems have no hard
    /// links at all (FAT, some network and FUSE systems: EPERM, EOPNOTSUPP,
    /// EMLINK). There the new name is looked at and then `renameat` is
    /// called: two steps, NOT atomic. A name that appears between the two
    /// is replaced when it is a file (for a folder: when it is an empty
    /// folder).
    pub(crate) fn rename_fallback(&self, name: &OsStr, to: &DirFd, to_name: &OsStr) -> io::Result<()> {
        rename_fallback(self.fd.as_raw_fd(), &one_name(name)?, to.fd.as_raw_fd(), &one_name(to_name)?)
    }

    /// Asks the system to write this folder's entries to the medium
    /// (fsync(2) on the folder): what makes a rename in it last.
    pub fn sync(&self) -> io::Result<()> {
        // SAFETY: the descriptor is open for as long as `self` lives.
        if unsafe { libc::fsync(self.fd.as_raw_fd()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Owner and group of the entry `name`; None leaves one alone. Without
    /// `follow` a link itself changes.
    pub fn chown(&self, name: &OsStr, uid: Option<u32>, gid: Option<u32>, follow: bool) -> io::Result<()> {
        let name = one_name(name)?;
        let uid = uid.map_or(!0 as libc::uid_t, |u| u as libc::uid_t);
        let gid = gid.map_or(!0 as libc::gid_t, |g| g as libc::gid_t);
        let flags = if follow { 0 } else { libc::AT_SYMLINK_NOFOLLOW };
        // SAFETY: the descriptor is open; `name` is NUL-terminated.
        if unsafe { libc::fchownat(self.fd.as_raw_fd(), name.as_ptr(), uid, gid, flags) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// The permission bits of the entry `name`. Without `follow` the entry
    /// itself and never what a link points to; the answer is then false,
    /// and nothing is changed, when the entry is a symbolic link: on Linux a
    /// link has no bits of its own.
    ///
    /// There is no window between "is it a link" and the change: the entry
    /// is opened without following (`O_PATH|O_NOFOLLOW` opens the entry
    /// itself, link or not, and needs no right on it), the question is put
    /// to the descriptor, and the bits are set through the name the kernel
    /// gives that descriptor (`/proc/self/fd/N`), which is the inode that
    /// was opened whatever `name` stands for by now. Without `/proc` the
    /// file is opened for reading without following and changed through that
    /// descriptor, after a look that it is the same inode; this needs the
    /// right to read it. Systems other than Linux have the call for it
    /// (`fchmodat` with `AT_SYMLINK_NOFOLLOW`), and there a link has bits
    /// and they are set.
    pub fn chmod(&self, name: &OsStr, mode: u32, follow: bool) -> io::Result<bool> {
        self.chmod_with(name, mode, follow, "/proc/self/fd")
    }

    /// `chmod` with the folder that names this process's descriptors
    /// (`/proc/self/fd`; a test gives one that cannot be used).
    fn chmod_with(&self, name: &OsStr, mode: u32, follow: bool, descriptors: &str) -> io::Result<bool> {
        #[cfg(not(any(target_os = "linux", target_os = "android")))]
        let _ = descriptors;
        let bits = (mode & 0o7777) as libc::mode_t;
        if follow {
            let name = one_name(name)?;
            // SAFETY: the descriptor is open; `name` is NUL-terminated.
            if unsafe { libc::fchmodat(self.fd.as_raw_fd(), name.as_ptr(), bits, 0) } != 0 {
                return Err(io::Error::last_os_error());
            }
            return Ok(true);
        }
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            use std::os::unix::fs::{MetadataExt, PermissionsExt};
            let entry = self.open_file(name, libc::O_PATH | libc::O_NOFOLLOW, 0)?;
            let meta = entry.metadata()?;
            if meta.file_type().is_symlink() {
                return Ok(false);
            }
            let own = format!("{descriptors}/{}", entry.as_raw_fd());
            match std::fs::set_permissions(&own, std::fs::Permissions::from_mode(mode & 0o7777)) {
                Ok(()) => return Ok(true),
                Err(e) if no_proc(&e) => {}
                Err(e) => return Err(e),
            }
            let file = self.open_file(name, libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY, 0)?;
            let again = file.metadata()?;
            if (again.dev(), again.ino()) != (meta.dev(), meta.ino()) {
                // the name was given to something else in between
                return Err(io::Error::from_raw_os_error(libc::EBUSY));
            }
            fchmod(&file, mode)?;
            Ok(true)
        }
        #[cfg(not(any(target_os = "linux", target_os = "android")))]
        {
            let name = one_name(name)?;
            // SAFETY: the descriptor is open; `name` is NUL-terminated.
            if unsafe { libc::fchmodat(self.fd.as_raw_fd(), name.as_ptr(), bits, libc::AT_SYMLINK_NOFOLLOW) } != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(true)
        }
    }

    /// Access and modification time of the entry `name` (nanoseconds since
    /// 1970; None leaves one alone). Without `follow` a link's own times.
    pub fn utimens(&self, name: &OsStr, atime_ns: Option<i128>, mtime_ns: Option<i128>, follow: bool) -> io::Result<()> {
        let name = one_name(name)?;
        let times = [timespec(atime_ns)?, timespec(mtime_ns)?];
        let flags = if follow { 0 } else { libc::AT_SYMLINK_NOFOLLOW };
        // SAFETY: the descriptor is open; `name` is NUL-terminated; `times`
        // is the two-element array utimensat(2) reads.
        if unsafe { libc::utimensat(self.fd.as_raw_fd(), name.as_ptr(), times.as_ptr(), flags) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// The permission bits of this folder itself.
    pub fn chmod_self(&self, mode: u32) -> io::Result<()> {
        // SAFETY: the descriptor is open for as long as `self` lives.
        if unsafe { libc::fchmod(self.fd.as_raw_fd(), (mode & 0o7777) as libc::mode_t) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Access and modification time of this folder itself.
    pub fn utimens_self(&self, atime_ns: Option<i128>, mtime_ns: Option<i128>) -> io::Result<()> {
        let times = [timespec(atime_ns)?, timespec(mtime_ns)?];
        // SAFETY: the descriptor is open; `times` is the two-element array
        // futimens(3) reads.
        if unsafe { libc::futimens(self.fd.as_raw_fd(), times.as_ptr()) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Owner and group of this folder itself; None leaves one alone.
    pub fn chown_self(&self, uid: Option<u32>, gid: Option<u32>) -> io::Result<()> {
        let uid = uid.map_or(!0 as libc::uid_t, |u| u as libc::uid_t);
        let gid = gid.map_or(!0 as libc::gid_t, |g| g as libc::gid_t);
        // SAFETY: the descriptor is open for as long as `self` lives.
        if unsafe { libc::fchown(self.fd.as_raw_fd(), uid, gid) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

/// Is this the answer of a `/proc/self/fd/N` that cannot be used: not
/// there (ENOENT), not a folder (ENOTDIR) or closed to this process
/// (EACCES)? The entry behind the descriptor exists, so none of the three
/// is about the entry itself; the caller takes the way without `/proc`.
#[cfg(any(target_os = "linux", target_os = "android"))]
fn no_proc(e: &io::Error) -> bool {
    matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::EACCES))
}

impl DirFd {
    /// The folder this folder is in (`..` of the open folder). At the top
    /// of the file system that is the folder itself.
    pub fn open_up(&self) -> io::Result<DirFd> {
        // SAFETY: the descriptor is open; the name is a NUL-terminated
        // literal; the flags create nothing.
        let fd = unsafe { libc::openat(self.fd.as_raw_fd(), c"..".as_ptr(), libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// The path the kernel gives the open folder now (`/proc/self/fd/N`,
    /// proc(5)); None where there is no `/proc`.
    pub fn real_path(&self) -> Option<std::path::PathBuf> {
        let path = std::fs::read_link(format!("/proc/self/fd/{}", self.fd.as_raw_fd())).ok().filter(|p| p.is_absolute());
        #[cfg(test)]
        let path = path.filter(|p| !faults::has(&faults::NAMELESS, p));
        path
    }

    /// Makes `name` in this folder another name of the file `target`
    /// (linkat(2)); a link at `target` is not followed.
    pub fn link_from(&self, target: &Path, name: &OsStr) -> io::Result<()> {
        let (target, name) = (cstr(target)?, one_name(name)?);
        // SAFETY: both names are NUL-terminated and live across the call;
        // the descriptor is open.
        if unsafe { libc::linkat(libc::AT_FDCWD, target.as_ptr(), self.fd.as_raw_fd(), name.as_ptr(), 0) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// `link_from` for the file `of` of the open folder `from`.
    pub fn link_in(&self, from: &DirFd, of: &OsStr, name: &OsStr) -> io::Result<()> {
        let (of, name) = (one_name(of)?, one_name(name)?);
        // SAFETY: both names are NUL-terminated and live across the call;
        // both descriptors are open.
        if unsafe { libc::linkat(from.fd.as_raw_fd(), of.as_ptr(), self.fd.as_raw_fd(), name.as_ptr(), 0) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

/// How a folder on the way of a path is held (`local/follow_unix.rs`): as a
/// place to look names up in, not to read. On Linux that is `O_PATH`
/// (open(2): "Obtain a file descriptor that can be used ... to indicate a
/// location in the filesystem tree"; the folder itself needs no read
/// permission, as for a path the kernel walks). Elsewhere there is no such
/// flag in the C library the engine uses, and the folder is opened to read:
/// a folder on the way that may be passed and not read is then an error.
/// That was not built or tested.
#[cfg(any(target_os = "linux", target_os = "android"))]
const PASS_FLAGS: libc::c_int = libc::O_PATH | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
#[cfg(not(any(target_os = "linux", target_os = "android")))]
const PASS_FLAGS: libc::c_int = DIR_FLAGS;

impl DirFd {
    fn pass(dir: libc::c_int, name: &CStr) -> io::Result<DirFd> {
        // SAFETY: `dir` is AT_FDCWD or an open descriptor; `name` is
        // NUL-terminated; the flags create nothing.
        let fd = unsafe { libc::openat(dir, name.as_ptr(), PASS_FLAGS) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }

    /// The root folder `/`, to look names up in (`PASS_FLAGS`).
    pub fn pass_root() -> io::Result<DirFd> {
        DirFd::pass(libc::AT_FDCWD, c"/")
    }

    /// The folder at the absolute path `path`, to look names up in, by
    /// one open that follows a link at no name of the path: openat2(2)
    /// with RESOLVE_NO_SYMLINKS (Linux 5.6; the manual page: "Disallow
    /// resolution of symbolic links during path resolution", and the error
    /// ELOOP for a path that has one). A link at the last name is refused
    /// like every other (the flags ask for a folder). ENOSYS where the
    /// system has no such call; a caller goes name by name then, and after
    /// every other error, so that the walk says what is wrong.
    #[cfg(target_os = "linux")]
    pub fn pass_whole(path: &Path) -> io::Result<DirFd> {
        use std::sync::atomic::{AtomicBool, Ordering};
        static NO_SUCH_CALL: AtomicBool = AtomicBool::new(false);
        if NO_SUCH_CALL.load(Ordering::Relaxed) {
            return Err(io::Error::from_raw_os_error(libc::ENOSYS));
        }
        let name = CString::new(path.as_os_str().as_bytes()).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
        // SAFETY: the struct is plain numbers, and zero is a value of each.
        let mut how: libc::open_how = unsafe { std::mem::zeroed() };
        how.flags = PASS_FLAGS as u64;
        how.resolve = libc::RESOLVE_NO_SYMLINKS;
        // SAFETY: `name` is NUL-terminated; `how` lives across the call and
        // is passed with its true size; the flags create nothing.
        let fd = unsafe { libc::syscall(libc::SYS_openat2, libc::AT_FDCWD, name.as_ptr(), &how as *const libc::open_how, std::mem::size_of::<libc::open_how>()) };
        if fd < 0 {
            let e = io::Error::last_os_error();
            if e.raw_os_error() == Some(libc::ENOSYS) {
                NO_SUCH_CALL.store(true, Ordering::Relaxed);
            }
            return Err(e);
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd as libc::c_int) } })
    }

    /// `pass_whole` where the system has no such call.
    #[cfg(not(target_os = "linux"))]
    pub fn pass_whole(_path: &Path) -> io::Result<DirFd> {
        Err(io::Error::from_raw_os_error(libc::ENOSYS))
    }

    /// The folder `name` of this folder, to look names up in. A link at
    /// the name is not followed: the call fails (ELOOP or ENOTDIR), as for
    /// anything that is no folder.
    pub fn pass_child(&self, name: &OsStr) -> io::Result<DirFd> {
        DirFd::pass(self.fd.as_raw_fd(), &one_name(name)?)
    }

    /// The folder this folder is in, to look names up in; at the top of
    /// the file system the folder itself.
    pub fn pass_up(&self) -> io::Result<DirFd> {
        DirFd::pass(self.fd.as_raw_fd(), c"..")
    }

    /// This folder again, open to read its names: `.` of a folder is the
    /// folder, whatever its path names by now.
    pub fn open_to_read(&self) -> io::Result<DirFd> {
        // SAFETY: the descriptor is open; the name is a NUL-terminated
        // literal; the flags create nothing.
        let fd = unsafe { libc::openat(self.fd.as_raw_fd(), c".".as_ptr(), libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` was opened just now and belongs to nobody else.
        Ok(DirFd { fd: unsafe { OwnedFd::from_raw_fd(fd) } })
    }
}

/// The number of the mount something was opened in: `mnt_id` of
/// `/proc/self/fdinfo/N` (proc(5), Linux 3.15), field 1 of a line of the
/// table of mounts. The kernel gives a number to another mount only when the
/// one that had it is gone, and one that is held open does not go.
pub fn mount_id(open: &impl AsRawFd) -> Option<u64> {
    #[cfg(test)]
    if let Some(place) = faults::place(open.as_raw_fd()) {
        return place.1;
    }
    let info = std::fs::read_to_string(format!("/proc/self/fdinfo/{}", open.as_raw_fd())).ok()?;
    info.lines().find_map(|line| line.strip_prefix("mnt_id:"))?.trim().parse().ok()
}

/// The device of the open file, as `RawStat::dev`.
pub fn device_of(open: &File) -> Option<u64> {
    #[cfg(test)]
    if let Some(place) = faults::place(open.as_raw_fd()) {
        return Some(place.0);
    }
    std::os::unix::fs::MetadataExt::dev(&open.metadata().ok()?).into()
}

/// Is the table of mounts as it was when `table`, the open
/// `/proc/self/mountinfo`, was opened or last asked? (proc(5): a change of it
/// is an exceptional condition of poll(2).) False too when that cannot be
/// told: for a plain file that stands in the place of the table, which is
/// always ready to be written, as the table never is.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub fn mounts_unchanged(table: &File) -> bool {
    let mut asked = libc::pollfd { fd: table.as_raw_fd(), events: libc::POLLPRI | libc::POLLOUT, revents: 0 };
    // SAFETY: `asked` is one pollfd, valid across the call, and its
    // descriptor is open for as long as `table` is borrowed; the time 0
    // waits for nothing.
    unsafe { libc::poll(&mut asked, 1, 0) == 0 }
}

/// Takes the open file for this writer alone (flock(2), LOCK_EX with
/// LOCK_NB): false when another open file description holds it. The lock
/// goes when the file is closed. It binds only programs that ask for it.
pub fn lock_exclusive(file: &File) -> io::Result<bool> {
    // SAFETY: the descriptor is open for as long as `file` is borrowed.
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        return Ok(true);
    }
    let e = io::Error::last_os_error();
    if e.raw_os_error() == Some(libc::EWOULDBLOCK) {
        return Ok(false);
    }
    Err(e)
}

/// The user of the process at the other end of a connected socket of this
/// machine, where the system tells it: Linux with `SO_PEERCRED` (unix(7)),
/// the BSDs and macOS with getpeereid(3). None: it does not tell.
pub fn peer_uid(stream: &std::os::unix::net::UnixStream) -> Option<u32> {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        let mut cred = libc::ucred { pid: 0, uid: 0, gid: 0 };
        let mut len = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
        // SAFETY: the socket is open for as long as `stream` is borrowed;
        // `cred` has the `len` bytes that are said, and both live until
        // the call returns.
        let done = unsafe { libc::getsockopt(stream.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, (&mut cred as *mut libc::ucred).cast(), &mut len) };
        (done == 0 && len as usize == std::mem::size_of::<libc::ucred>()).then_some(cred.uid)
    }
    #[cfg(any(target_os = "macos", target_os = "ios", target_os = "freebsd", target_os = "openbsd", target_os = "netbsd", target_os = "dragonfly"))]
    {
        let (mut uid, mut gid) = (0, 0);
        // SAFETY: the socket is open for as long as `stream` is borrowed;
        // the two numbers are valid for the call.
        let done = unsafe { libc::getpeereid(stream.as_raw_fd(), &mut uid, &mut gid) };
        (done == 0).then_some(uid as u32)
    }
    #[cfg(not(any(
        target_os = "linux",
        target_os = "android",
        target_os = "macos",
        target_os = "ios",
        target_os = "freebsd",
        target_os = "openbsd",
        target_os = "netbsd",
        target_os = "dragonfly"
    )))]
    {
        let _ = stream;
        None
    }
}

/// The user whose rights this process has (geteuid(2)).
pub fn euid() -> u32 {
    // SAFETY: the call takes nothing and cannot fail.
    unsafe { libc::geteuid() as u32 }
}

/// The group whose rights this process has (getegid(2)).
pub fn egid() -> u32 {
    // SAFETY: the call takes nothing and cannot fail.
    unsafe { libc::getegid() as u32 }
}

/// The user this process runs as.
pub fn uid() -> u32 {
    // SAFETY: getuid(2) takes nothing and cannot fail.
    unsafe { libc::getuid() as u32 }
}

/// `secs` since 1970 as the local date and time
/// `(year, month, day, hour, minute, second)`; None when the C library
/// cannot tell. For the `DeletionDate` of a trash record.
pub fn local_time(secs: i64) -> Option<(i32, u32, u32, u32, u32, u32)> {
    let t = libc::time_t::try_from(secs).ok()?;
    // SAFETY: `tm` is plain data that the call fills; zeroed is valid.
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    // SAFETY: both pointers are valid for the call; the reentrant variant
    // writes only into `tm`.
    if unsafe { libc::localtime_r(&t, &mut tm) }.is_null() {
        return None;
    }
    Some((tm.tm_year + 1900, tm.tm_mon as u32 + 1, tm.tm_mday as u32, tm.tm_hour as u32, tm.tm_min as u32, tm.tm_sec as u32))
}

/// Errors of the system that a test cannot bring about: it names the entry,
/// by its true path, and the call here fails as the system's own would.
#[cfg(test)]
pub mod faults {
    use std::path::{Path, PathBuf};
    use std::sync::Mutex;

    type List = Mutex<Vec<PathBuf>>;

    /// Folders without a path (`DirFd::real_path`), as one is whose path is
    /// longer than any the kernel gives.
    pub(super) static NAMELESS: List = Mutex::new(Vec::new());

    /// Links whose text cannot be read (`DirFd::read_link`): a medium with an
    /// error.
    pub(super) static UNREADABLE: List = Mutex::new(Vec::new());

    /// Folders and files that are in another mount than the disk they are on
    /// says: with everything below them they have this device and, where the
    /// system tells it, this number of their mount.
    static PLACES: Mutex<Vec<(PathBuf, Place)>> = Mutex::new(Vec::new());

    pub(super) type Place = (u64, Option<u64>);

    fn place_at(path: impl FnOnce() -> Option<PathBuf>) -> Option<Place> {
        let all = PLACES.lock().unwrap_or_else(|p| p.into_inner());
        if all.is_empty() {
            return None;
        }
        let path = path()?;
        all.iter().filter(|(at, _)| path.starts_with(at)).max_by_key(|(at, _)| at.as_os_str().len()).map(|(_, place)| *place)
    }

    fn path_of(fd: std::os::unix::io::RawFd) -> Option<PathBuf> {
        std::fs::read_link(format!("/proc/self/fd/{fd}")).ok()
    }

    pub(super) fn place(fd: std::os::unix::io::RawFd) -> Option<Place> {
        place_at(|| path_of(fd))
    }

    pub(super) fn place_in(fd: std::os::unix::io::RawFd, name: &std::ffi::OsStr) -> Option<Place> {
        place_at(|| Some(path_of(fd)?.join(name)))
    }

    #[must_use]
    pub struct Other(PathBuf);

    /// The system says so of `path` until the result goes.
    pub fn other_mount(path: &Path, dev: u64, id: Option<u64>) -> Other {
        let path = std::fs::canonicalize(path).expect("it is there");
        PLACES.lock().unwrap_or_else(|p| p.into_inner()).push((path.clone(), (dev, id)));
        Other(path)
    }

    impl Drop for Other {
        fn drop(&mut self) {
            PLACES.lock().unwrap_or_else(|p| p.into_inner()).retain(|(path, _)| *path != self.0);
        }
    }

    pub(super) fn has(list: &List, path: &Path) -> bool {
        list.lock().unwrap_or_else(|p| p.into_inner()).iter().any(|p| p == path)
    }

    /// The fault is there until this goes.
    #[must_use]
    pub struct Fault(&'static List, PathBuf);

    fn begin(list: &'static List, path: PathBuf) -> Fault {
        list.lock().unwrap_or_else(|p| p.into_inner()).push(path.clone());
        Fault(list, path)
    }

    pub fn nameless(folder: &Path) -> Fault {
        begin(&NAMELESS, std::fs::canonicalize(folder).expect("the folder is there"))
    }

    pub fn unreadable(folder: &Path, link: &str) -> Fault {
        begin(&UNREADABLE, std::fs::canonicalize(folder).expect("the folder is there").join(link))
    }

    impl Drop for Fault {
        fn drop(&mut self) {
            let mut all = self.0.lock().unwrap_or_else(|p| p.into_inner());
            if let Some(at) = all.iter().position(|p| *p == self.1) {
                all.remove(at);
            }
        }
    }
}

/// Makes the named pipe `path` (mkfifo(3)). The tests of what the engine
/// does with a file that is none use it.
pub fn mkfifo(path: &Path, mode: u32) -> io::Result<()> {
    let name = cstr(path)?;
    // SAFETY: `name` is NUL-terminated and lives across the call.
    if unsafe { libc::mkfifo(name.as_ptr(), mode as libc::mode_t) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// `readdir` tells its end and an error the same way; errno says which, when
/// it was 0 before the call. Where this file cannot set errno, the end of
/// the names is taken for the end.
const ERRNO_TELLS: bool =
    cfg!(any(target_os = "linux", target_os = "android", target_os = "macos", target_os = "ios", target_os = "freebsd"));

fn clear_errno() {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    // SAFETY: the pointer is the calling thread's errno, always valid.
    unsafe {
        *libc::__errno_location() = 0;
    }
    #[cfg(any(target_os = "macos", target_os = "ios", target_os = "freebsd"))]
    // SAFETY: as above.
    unsafe {
        *libc::__error() = 0;
    }
}

#[cfg(any(
    target_os = "linux",
    target_os = "android",
    target_os = "macos",
    target_os = "ios",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
))]
fn kind_at(entry: *const libc::dirent) -> Option<(bool, bool)> {
    // SAFETY: `entry` is what `readdir` returned just now, so its `d_type`
    // can be read. Read through the pointer: the entry may be shorter than
    // a whole `dirent` (its name is as long as it is), so no reference to
    // one is made.
    match unsafe { (&raw const (*entry).d_type).read() } {
        libc::DT_UNKNOWN => None,
        libc::DT_LNK => Some((true, false)),
        libc::DT_DIR => Some((false, true)),
        _ => Some((false, false)),
    }
}

#[cfg(not(any(
    target_os = "linux",
    target_os = "android",
    target_os = "macos",
    target_os = "ios",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
)))]
fn kind_at(_entry: *const libc::dirent) -> Option<(bool, bool)> {
    None
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// The process group of this process.
    pub fn own_group() -> u32 {
        // SAFETY: getpgrp(2) takes nothing and cannot fail.
        unsafe { libc::getpgrp() as u32 }
    }

    /// Moves this process to the group `id` of the same session.
    pub fn join_group(id: u32) -> io::Result<()> {
        // SAFETY: no memory is touched; 0 is this process.
        if unsafe { libc::setpgid(0, one_process(id)?) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// Numbers that mean more than one process, or no child.
    #[test]
    fn no_signal_to_a_group_that_is_not_a_childs() {
        for id in [0, 1, std::process::id(), i32::MAX as u32, u32::MAX, u32::MAX - 1] {
            assert!(has_ended(id).is_err() && end_group(id).is_err(), "{id}");
        }
        assert!(!group_is_there(0) && !group_is_there(1) && !group_is_there(u32::MAX));
    }

    #[test]
    fn the_rename_for_a_kernel_without_renameat2_replaces_nothing() {
        use crate::testutil::TempTree;
        let t = TempTree::new("unix-rename");
        t.dir("a");
        t.dir("b");
        t.file("a/f", b"file");
        t.file("b/taken", b"other");
        let a = DirFd::open(&t.native("a")).unwrap();
        let b = DirFd::open(&t.native("b")).unwrap();
        let name = OsStr::new;
        // a file: it gets the new name, then loses the old one
        a.rename_fallback(name("f"), &b, name("g")).unwrap();
        assert!(!t.native("a/f").exists());
        assert_eq!(t.read("b/g"), b"file");
        // a name that is taken stays what it is, and the source stays
        let e = b.rename_fallback(name("g"), &b, name("taken")).unwrap_err();
        assert_eq!(e.raw_os_error(), Some(libc::EEXIST));
        assert_eq!((t.read("b/taken"), t.read("b/g")), (b"other".to_vec(), b"file".to_vec()));
        // taken by a link that leads nowhere, too
        std::os::unix::fs::symlink("nowhere", t.native("b/dangling")).unwrap();
        let e = b.rename_fallback(name("g"), &b, name("dangling")).unwrap_err();
        assert_eq!(e.raw_os_error(), Some(libc::EEXIST));
        // a link moves as the link
        b.rename_fallback(name("dangling"), &a, name("moved")).unwrap();
        assert_eq!(std::fs::read_link(t.native("a/moved")).unwrap(), std::path::PathBuf::from("nowhere"));
        assert!(std::fs::symlink_metadata(t.native("b/dangling")).is_err());
        // a folder cannot have a second name: looked at, then renamed
        t.dir("a/d/inner");
        a.rename_fallback(name("d"), &b, name("d2")).unwrap();
        assert!(t.native("b/d2/inner").is_dir() && !t.native("a/d").exists());
        t.dir("a/e");
        for taken in ["d2", "taken"] {
            let e = a.rename_fallback(name("e"), &b, name(taken)).unwrap_err();
            assert_eq!(e.raw_os_error(), Some(libc::EEXIST), "{taken}");
        }
        assert!(t.native("a/e").is_dir() && t.native("b/d2/inner").is_dir());
        // the rename by path goes the same way
        rename_fallback(libc::AT_FDCWD, &cstr(&t.native("b/g")).unwrap(), libc::AT_FDCWD, &cstr(&t.native("a/back")).unwrap()).unwrap();
        assert_eq!(t.read("a/back"), b"file");
    }

    #[test]
    fn a_time_that_no_file_can_have_is_refused_and_not_cut_down() {
        assert_eq!(timespec(Some(1_600_000_000_123_456_789)).unwrap().tv_sec, 1_600_000_000);
        assert_eq!(timespec(Some(-1)).unwrap().tv_sec, -1);
        assert_eq!(timespec(Some(-1)).unwrap().tv_nsec, 999_999_999);
        let e = timespec(Some(1i128 << 100)).unwrap_err();
        assert_eq!(e.raw_os_error(), Some(libc::EINVAL));
        assert!(timespec(Some(-(1i128 << 100))).is_err());
    }

    #[cfg(any(target_os = "linux", target_os = "android"))]
    #[test]
    fn the_bits_are_set_without_proc_too() {
        use std::os::unix::fs::PermissionsExt;
        // the three answers of a `/proc` that cannot be used, and no other
        for (errno, fallback) in [(libc::ENOENT, true), (libc::ENOTDIR, true), (libc::EACCES, true), (libc::EPERM, false), (libc::EIO, false), (libc::EROFS, false)] {
            assert_eq!(no_proc(&io::Error::from_raw_os_error(errno)), fallback, "{errno}");
        }
        let t = crate::testutil::TempTree::new("sys-chmod");
        t.file("f", b"x");
        t.file("not-a-folder", b"");
        t.dir("closed");
        std::os::unix::fs::symlink(t.native("f"), t.native("link")).unwrap();
        std::fs::set_permissions(t.native("closed"), std::fs::Permissions::from_mode(0)).unwrap();
        let mode = || std::fs::metadata(t.native("f")).unwrap().permissions().mode() & 0o7777;
        let closed = t.native("closed").to_string_lossy().into_owned();
        let roots = [
            ("/proc/self/fd".to_string(), 0o640),
            // not there (ENOENT)
            (t.native("nosuch").to_string_lossy().into_owned(), 0o604),
            // no folder (ENOTDIR)
            (t.native("not-a-folder").to_string_lossy().into_owned(), 0o600),
            // closed to this process (EACCES; root is let in and gets ENOENT)
            (closed, 0o644),
        ];
        let dir = DirFd::open(t.native("f").parent().unwrap()).unwrap();
        for (root, bits) in &roots {
            assert!(dir.chmod_with(OsStr::new("f"), *bits, false, root).unwrap(), "{root}");
            assert_eq!(mode(), *bits, "{root}");
            // a link is left alone on every way, and so is what it points to
            assert!(!dir.chmod_with(OsStr::new("link"), 0o777, false, root).unwrap(), "{root}");
            assert_eq!(mode(), *bits, "{root}");
        }
    }

    #[test]
    fn space_of_root() {
        let (total, free) = disk_space(Path::new("/")).unwrap();
        assert!(total > 0 && free <= total);
    }
}

// ---------------------------------------------------------------------------
// accounts
// ---------------------------------------------------------------------------

/// The calls that look an account up say "there is none" in several ways
/// (getpwnam(3), "ERRORS": 0 or ENOENT, ESRCH, EBADF, EPERM).
fn no_account(rc: libc::c_int) -> bool {
    matches!(rc, 0 | libc::ENOENT | libc::ESRCH | libc::EBADF | libc::EPERM)
}

/// Calls `ask` with a buffer that grows until the answer fits into it.
/// `ask` gives the error number of the call and what it found.
fn with_room<T>(ask: &mut dyn FnMut(&mut [libc::c_char]) -> (libc::c_int, Option<T>)) -> io::Result<Option<T>> {
    let mut buf = vec![0 as libc::c_char; 1024];
    loop {
        match ask(&mut buf) {
            (_, Some(found)) => return Ok(Some(found)),
            // (a group with many members)
            (libc::ERANGE, None) if buf.len() < (16 << 20) => {
                let longer = buf.len() * 4;
                buf.resize(longer, 0);
            }
            (rc, None) if no_account(rc) => return Ok(None),
            (rc, None) => return Err(io::Error::from_raw_os_error(rc)),
        }
    }
}

/// The name of the user, or with `group` of the group, `id`; None: it has
/// none. Can wait for a directory service, and the user has to want that
/// (`accounts.rs`, "Who is asked").
pub fn account_name(group: bool, id: u32) -> io::Result<Option<Vec<u8>>> {
    with_room(&mut |buf| {
        if group {
            // SAFETY: `grp` is plain data that the call fills; zeroed is valid.
            let mut grp: libc::group = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::group = std::ptr::null_mut();
            // SAFETY: all pointers are valid for the call, `buf` with its
            // true length; the call writes only into them.
            let rc = unsafe { libc::getgrgid_r(id as libc::gid_t, &mut grp, buf.as_mut_ptr(), buf.len(), &mut found) };
            // SAFETY: on success the name is a NUL-terminated string in `buf`.
            (rc, (rc == 0 && !found.is_null() && !grp.gr_name.is_null()).then(|| unsafe { CStr::from_ptr(grp.gr_name) }.to_bytes().to_vec()))
        } else {
            // SAFETY: as above, with the user structure.
            let mut pwd: libc::passwd = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::passwd = std::ptr::null_mut();
            // SAFETY: as above.
            let rc = unsafe { libc::getpwuid_r(id as libc::uid_t, &mut pwd, buf.as_mut_ptr(), buf.len(), &mut found) };
            // SAFETY: as above.
            (rc, (rc == 0 && !found.is_null() && !pwd.pw_name.is_null()).then(|| unsafe { CStr::from_ptr(pwd.pw_name) }.to_bytes().to_vec()))
        }
    })
}

/// The number of the user, or with `group` of the group, called `name`;
/// None: there is none.
pub fn account_id(group: bool, name: &[u8]) -> io::Result<Option<u32>> {
    let name = CString::new(name).map_err(|_| io::Error::from_raw_os_error(libc::EINVAL))?;
    with_room(&mut |buf| {
        if group {
            // SAFETY: as in `account_name`.
            let mut grp: libc::group = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::group = std::ptr::null_mut();
            // SAFETY: as in `account_name`; `name` is NUL-terminated.
            let rc = unsafe { libc::getgrnam_r(name.as_ptr(), &mut grp, buf.as_mut_ptr(), buf.len(), &mut found) };
            (rc, (rc == 0 && !found.is_null()).then_some(grp.gr_gid as u32))
        } else {
            // SAFETY: as in `account_name`.
            let mut pwd: libc::passwd = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::passwd = std::ptr::null_mut();
            // SAFETY: as in `account_name`; `name` is NUL-terminated.
            let rc = unsafe { libc::getpwnam_r(name.as_ptr(), &mut pwd, buf.as_mut_ptr(), buf.len(), &mut found) };
            (rc, (rc == 0 && !found.is_null()).then_some(pwd.pw_uid as u32))
        }
    })
}

/// Gives every user, or with `groups` every group, to `each`, until that
/// says stop. True: these were all. The place in the list belongs to the
/// process, and what the calls return to the next one of them: one thread at
/// a time (`accounts.rs` sees to it, and nothing else calls this). Can wait
/// for a directory service.
pub fn each_account(groups: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> io::Result<bool> {
    // SAFETY: these calls take nothing.
    unsafe { if groups { libc::setgrent() } else { libc::setpwent() } };
    let all = loop {
        match next_account(groups) {
            Ok(None) => break Ok(true),
            Err(e) => break Err(e),
            Ok(Some((id, name))) => {
                if !each(id, &name) {
                    break Ok(false);
                }
            }
        }
    };
    // SAFETY: these calls take nothing.
    unsafe { if groups { libc::endgrent() } else { libc::endpwent() } };
    all
}

/// The next row of the list. The reentrant calls where the C library has
/// them: there another part of the process that enumerates at the same
/// moment can take a row away, and never the memory a row is read from.
#[cfg(all(target_os = "linux", target_env = "gnu"))]
fn next_account(groups: bool) -> io::Result<Option<(u32, Vec<u8>)>> {
    // (after ERANGE the library gives the same row again)
    with_room(&mut |buf| {
        if groups {
            // SAFETY: as in `account_name`.
            let mut grp: libc::group = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::group = std::ptr::null_mut();
            // SAFETY: as in `account_name`.
            let rc = unsafe { libc::getgrent_r(&mut grp, buf.as_mut_ptr(), buf.len(), &mut found) };
            // SAFETY: as in `account_name`.
            (rc, (rc == 0 && !found.is_null()).then(|| (grp.gr_gid as u32, unsafe { bytes_of(grp.gr_name) })))
        } else {
            // SAFETY: as in `account_name`.
            let mut pwd: libc::passwd = unsafe { std::mem::zeroed() };
            let mut found: *mut libc::passwd = std::ptr::null_mut();
            // SAFETY: as in `account_name`.
            let rc = unsafe { libc::getpwent_r(&mut pwd, buf.as_mut_ptr(), buf.len(), &mut found) };
            // SAFETY: as in `account_name`.
            (rc, (rc == 0 && !found.is_null()).then(|| (pwd.pw_uid as u32, unsafe { bytes_of(pwd.pw_name) })))
        }
    })
}

#[cfg(not(all(target_os = "linux", target_env = "gnu")))]
fn next_account(groups: bool) -> io::Result<Option<(u32, Vec<u8>)>> {
    // (the end is a null with the error number as it was)
    // SAFETY: the address of the thread's own error number.
    unsafe { *errno() = 0 };
    let row = if groups {
        // SAFETY: the call takes nothing; what it points to stays until the
        // next call, which is made here and after the copy.
        unsafe { libc::getgrent().as_ref().map(|g| (g.gr_gid as u32, bytes_of(g.gr_name))) }
    } else {
        // SAFETY: as above.
        unsafe { libc::getpwent().as_ref().map(|p| (p.pw_uid as u32, bytes_of(p.pw_name))) }
    };
    match io::Error::last_os_error().raw_os_error() {
        Some(rc) if row.is_none() && !no_account(rc) => Err(io::Error::from_raw_os_error(rc)),
        _ => Ok(row),
    }
}

/// # Safety
/// `s` is null or a NUL-terminated string that is alive.
unsafe fn bytes_of(s: *const libc::c_char) -> Vec<u8> {
    // SAFETY: the caller says so.
    if s.is_null() { Vec::new() } else { unsafe { CStr::from_ptr(s) }.to_bytes().to_vec() }
}

/// Where the thread has its error number.
#[cfg(not(all(target_os = "linux", target_env = "gnu")))]
fn errno() -> *mut libc::c_int {
    #[cfg(any(target_os = "linux", target_os = "emscripten", target_os = "redox"))]
    // SAFETY: the call takes nothing and gives a pointer that is valid for
    // the thread.
    return unsafe { libc::__errno_location() };
    #[cfg(any(target_os = "android", target_os = "netbsd", target_os = "openbsd"))]
    // SAFETY: as above.
    return unsafe { libc::__errno() };
    #[cfg(any(target_vendor = "apple", target_os = "freebsd", target_os = "dragonfly"))]
    // SAFETY: as above.
    return unsafe { libc::__error() };
}

/// The groups this process is in besides the effective one (getgroups(2);
/// whether that one is among them is up to the system).
pub fn own_groups() -> io::Result<Vec<u32>> {
    loop {
        // SAFETY: with 0 the call writes nothing and gives the number.
        let n = unsafe { libc::getgroups(0, std::ptr::null_mut()) };
        if n < 0 {
            return Err(io::Error::last_os_error());
        }
        let mut groups = vec![0 as libc::gid_t; n as usize + 1];
        // SAFETY: `groups` has room for as many as the call is told.
        let n = unsafe { libc::getgroups(groups.len() as libc::c_int, groups.as_mut_ptr()) };
        if n >= 0 {
            groups.truncate(n as usize);
            return Ok(groups.into_iter().map(|g| g as u32).collect());
        }
        let e = io::Error::last_os_error();
        // (one more since the first call)
        if e.raw_os_error() != Some(libc::EINVAL) {
            return Err(e);
        }
    }
}

// ---------------------------------------------------------------------------
// inode flags (chattr)
// ---------------------------------------------------------------------------

/// The flags of an entry, and what the file system is it lies on.
#[cfg(target_os = "linux")]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RawFlags {
    pub flags: u32,
    /// The number `statfs` gives the kind of file system.
    pub system: u64,
    pub uid: u32,
    pub folder: bool,
}

#[cfg(target_os = "linux")]
impl DirFd {
    /// Opens the entry `name`, or this folder itself (None), to ask or set
    /// its flags; with `follow` what a link points to. None: it is no regular
    /// file and no folder, or a place where the system would mount something
    /// now. (On a device the question would go to its driver. So no device is
    /// opened: what the entry is, is asked first through a descriptor that
    /// opens nothing, and that same entry is opened then.)
    fn open_for_flags(&self, name: Option<&OsStr>, follow: bool) -> io::Result<Option<(File, u32)>> {
        use std::os::unix::fs::MetadataExt;
        let nofollow = if follow { 0 } else { libc::O_NOFOLLOW };
        let Some(name) = name else {
            let file = File::from(self.open_to_read()?.fd);
            let uid = file.metadata()?.uid();
            return Ok(Some((file, uid)));
        };
        let entry = self.open_file(name, libc::O_PATH | nofollow, 0)?;
        let meta = entry.metadata()?;
        // (0x187: autofs)
        if !(meta.is_file() || meta.is_dir()) || system_of(&entry)? == 0x187 {
            return Ok(None);
        }
        let how = libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOCTTY | libc::O_CLOEXEC;
        let own = CString::new(format!("/proc/self/fd/{}", entry.as_raw_fd())).unwrap_or_default();
        // SAFETY: `own` is NUL-terminated; the flags create nothing.
        let fd = unsafe { libc::open(own.as_ptr(), how) };
        let file = if fd >= 0 {
            // SAFETY: `fd` was opened just now and belongs to nobody else.
            unsafe { File::from_raw_fd(fd) }
        } else {
            let e = io::Error::last_os_error();
            // (EACCES can be the file's own)
            if !matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) {
                return Err(e);
            }
            self.open_file(name, how | nofollow, 0)?
        };
        let now = file.metadata()?;
        if (now.dev(), now.ino()) != (meta.dev(), meta.ino()) {
            return Err(io::Error::from_raw_os_error(libc::EBUSY));
        }
        Ok(Some((file, meta.uid())))
    }

    /// The flags of the entry `name` (as for `open_for_flags`). None: it has
    /// none, because of what it is or because of the file system.
    pub fn flags(&self, name: Option<&OsStr>, follow: bool) -> io::Result<Option<RawFlags>> {
        let Some((file, uid)) = self.open_for_flags(name, follow)? else { return Ok(None) };
        let Some(flags) = flags_of(&file)? else { return Ok(None) };
        let folder = file.metadata()?.is_dir();
        Ok(Some(RawFlags { flags, system: system_of(&file)?, uid, folder }))
    }

    /// Gives the entry `name` (as for `open_for_flags`) the flags `change`
    /// makes of those it has (and of whether it is a folder), and says which
    /// it had, which it was given and which it has now: a file system can
    /// leave some out without an error. None: it has no flags.
    pub fn change_flags(&self, name: Option<&OsStr>, follow: bool, change: &dyn Fn(u32, bool) -> u32) -> io::Result<Option<(u32, u32, u32)>> {
        let Some((file, _)) = self.open_for_flags(name, follow)? else { return Ok(None) };
        let Some(was) = flags_of(&file)? else { return Ok(None) };
        let new = change(was, file.metadata()?.is_dir());
        if new != was {
            // (the header says `long`, and the kernel reads an int)
            let value = new as libc::c_int;
            // SAFETY: the descriptor is open; the kernel reads one int.
            if unsafe { libc::ioctl(file.as_raw_fd(), libc::FS_IOC_SETFLAGS, &value as *const libc::c_int) } != 0 {
                return Err(io::Error::last_os_error());
            }
            return Ok(Some((was, new, flags_of(&file)?.unwrap_or(was))));
        }
        Ok(Some((was, was, was)))
    }

    /// Is the entry `name` (as for `open_for_flags`) immutable, or may one
    /// only add to it, as `statx` tells, which needs no right to read it: the
    /// bits of `FS_IOC_GETFLAGS`. 0 where that is not known.
    pub fn locked(&self, name: Option<&OsStr>, follow: bool) -> u32 {
        let name = match name.map(one_name) {
            Some(Ok(name)) => name,
            Some(Err(_)) => return 0,
            None => CString::default(),
        };
        // SAFETY: plain data that the call fills; zeroed is valid.
        let mut st: libc::statx = unsafe { std::mem::zeroed() };
        let how = if follow { 0 } else { libc::AT_SYMLINK_NOFOLLOW } | libc::AT_EMPTY_PATH;
        // SAFETY: the descriptor is open; `name` is NUL-terminated; `st` is
        // valid for the call.
        let rc = unsafe { libc::syscall(libc::SYS_statx, self.fd.as_raw_fd(), name.as_ptr(), how, 0, &mut st as *mut libc::statx) };
        if rc != 0 {
            return 0;
        }
        let bit = |attr: libc::c_int, flag: u32| if st.stx_attributes & attr as u64 != 0 { flag } else { 0 };
        bit(libc::STATX_ATTR_IMMUTABLE, 0x10) | bit(libc::STATX_ATTR_APPEND, 0x20)
    }
}

/// The number `statfs` gives the kind of file system `file` lies on.
#[cfg(target_os = "linux")]
fn system_of(file: &File) -> io::Result<u64> {
    // SAFETY: plain data that the call fills; zeroed is valid.
    let mut st: libc::statfs = unsafe { std::mem::zeroed() };
    // SAFETY: the descriptor is open; `st` is valid for the call.
    if unsafe { libc::fstatfs(file.as_raw_fd(), &mut st) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(st.f_type as u64 & 0xFFFF_FFFF)
}

/// None: the file system has no flags.
#[cfg(target_os = "linux")]
fn flags_of(file: &File) -> io::Result<Option<u32>> {
    // (room for a `long`, as the header says; the kernel writes an int)
    let mut value = [0 as libc::c_int; 2];
    // SAFETY: the descriptor is open; `value` is longer than what is written.
    if unsafe { libc::ioctl(file.as_raw_fd(), libc::FS_IOC_GETFLAGS, value.as_mut_ptr()) } == 0 {
        return Ok(Some(value[0] as u32));
    }
    let e = io::Error::last_os_error();
    match e.raw_os_error() {
        Some(libc::ENOTTY | libc::EOPNOTSUPP | libc::ENOSYS | libc::EINVAL) => Ok(None),
        _ => Err(e),
    }
}

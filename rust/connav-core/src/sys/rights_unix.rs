//! Who may do what with a file, read from one file and put on another
//! (`local.rs`, "Rights"). Linux only: elsewhere nothing is read, and the
//! caller hears that.

#[cfg(not(any(target_os = "linux", target_os = "android")))]
pub use other::FileRights;
#[cfg(all(test, any(target_os = "linux", target_os = "android")))]
pub use linux::tests;
#[cfg(any(target_os = "linux", target_os = "android"))]
pub use linux::FileRights;

#[cfg(test)]
thread_local! {
    /// A test's step that the system "refuses" on this thread; with a `~`
    /// before it one that it does not do and says nothing of, with a `!` one
    /// that it does and says it did not.
    pub static REFUSE: std::cell::Cell<&'static str> = const { std::cell::Cell::new("") };
    /// The steps that were tried on this thread.
    pub static TRIED: std::cell::RefCell<Vec<&'static str>> = const { std::cell::RefCell::new(Vec::new()) };
    /// An attribute every file has on this thread, for a test of one that no
    /// file system of a test keeps.
    pub static EVERY: std::cell::Cell<(&'static str, &'static [u8])> = const { std::cell::Cell::new(("", b"")) };
}

#[cfg(any(target_os = "linux", target_os = "android"))]
mod linux {
    use std::ffi::{CStr, CString};
    use std::fs::File;
    use std::io;
    use std::os::unix::fs::MetadataExt;
    use std::os::unix::io::AsRawFd;

    use crate::sys::unix::{fchmod, fchown};

    const POSIX_ACL: &CStr = c"system.posix_acl_access";
    const NFS4_ACL: &CStr = c"system.nfs4_acl";
    const CIFS_ACL: &CStr = c"system.cifs_acl";
    /// The attributes that are access lists: those of POSIX, of a server
    /// with NFS version 4, of file systems with rich lists, and of a Windows
    /// server.
    const LISTS: [&CStr; 4] = [POSIX_ACL, NFS4_ACL, c"system.richacl", CIFS_ACL];
    /// The attributes in which the system keeps what else decides: the
    /// labels of SELinux and Smack, and the capabilities of a program.
    const MARKS: [&CStr; 3] = [c"security.selinux", c"security.SMACK64", c"security.capability"];
    /// No attribute is longer (xattr(7), `XATTR_SIZE_MAX`).
    const LONGEST: usize = 65536;

    // statfs(2), and `linux/magic.h` of the kernel
    const V9FS: i64 = 0x0102_1997;
    const CIFS: i64 = 0xff53_4d42;
    const SMB2: i64 = 0xfe53_4d42;
    const FUSE: i64 = 0x6573_5546;
    const NTFS3: i64 = 0x7366_746e;

    #[derive(Clone, PartialEq, Eq, Debug)]
    pub struct FileRights {
        uid: u32,
        gid: u32,
        /// With set-user-id, set-group-id and the sticky bit.
        mode: u32,
        attrs: Vec<(&'static CStr, Vec<u8>)>,
        /// The file system belongs to another system, which has rights of its
        /// own for the file and does not show them here.
        unseen: bool,
    }

    /// Does a file system of the kind `kind` hide rights of the file?
    /// `posix`: it answered for a POSIX access list; `cifs`: it gave the list
    /// of a Windows server.
    fn hides(kind: i64, posix: bool, cifs: bool) -> bool {
        match kind & 0xffff_ffff {
            // (a drive of Windows in its Linux subsystem is one)
            V9FS => true,
            CIFS | SMB2 => !cifs,
            FUSE | NTFS3 => !posix,
            _ => false,
        }
    }

    /// The path of an open file: also one that is only held (`O_PATH`) can
    /// be asked for its attributes by it.
    fn path_of(file: &File) -> CString {
        CString::new(format!("/proc/self/fd/{}", file.as_raw_fd())).unwrap_or_default()
    }

    /// The attribute `name`. `Ok(None)`: the file has none; the error
    /// ENOTSUP: there is no such thing on its file system.
    fn attr(path: &CStr, name: &CStr) -> io::Result<Option<Vec<u8>>> {
        #[cfg(test)]
        if super::EVERY.get().0.as_bytes() == name.to_bytes() {
            return Ok(Some(super::EVERY.get().1.to_vec()));
        }
        let mut buf = vec![0u8; 1024];
        loop {
            // SAFETY: both strings are NUL-terminated; `buf` has the length
            // that is passed.
            let n = unsafe { libc::getxattr(path.as_ptr(), name.as_ptr(), buf.as_mut_ptr().cast(), buf.len()) };
            if n >= 0 {
                buf.truncate(n as usize);
                return Ok(Some(buf));
            }
            let e = io::Error::last_os_error();
            match e.raw_os_error() {
                Some(libc::ENODATA) => return Ok(None),
                Some(libc::ERANGE) if buf.len() < LONGEST => buf.resize(LONGEST, 0),
                _ => return Err(e),
            }
        }
    }

    fn set_attr(file: &File, name: &CStr, value: &[u8]) -> io::Result<()> {
        // SAFETY: the descriptor is open; the name is NUL-terminated; `value`
        // has the length that is passed.
        if unsafe { libc::fsetxattr(file.as_raw_fd(), name.as_ptr(), value.as_ptr().cast(), value.len(), 0) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    /// The file has no attribute `name` after this.
    fn drop_attr(file: &File, name: &CStr) -> io::Result<()> {
        // SAFETY: the descriptor is open; the name is NUL-terminated.
        if unsafe { libc::fremovexattr(file.as_raw_fd(), name.as_ptr()) } != 0 {
            let e = io::Error::last_os_error();
            if !matches!(e.raw_os_error(), Some(libc::ENODATA | libc::ENOTSUP)) {
                return Err(e);
            }
        }
        Ok(())
    }

    fn word(name: &'static CStr) -> &'static str {
        name.to_str().unwrap_or("")
    }

    /// One step of `give`; a step that fails is what could not be kept.
    fn step(lost: &mut Vec<&'static str>, what: &'static str, done: impl FnOnce() -> io::Result<()>) {
        #[cfg(test)]
        super::TRIED.with(|t| t.borrow_mut().push(what));
        #[cfg(test)]
        if let Some(refused) = super::REFUSE.get().strip_suffix(what) {
            if refused == "!" {
                done().unwrap();
            }
            lost.extend((refused != "~").then_some(what));
            return;
        }
        if done().is_err() {
            lost.push(what);
        }
    }

    impl FileRights {
        /// Those of an open file, also of one that is only held.
        pub fn of(file: &File) -> io::Result<FileRights> {
            let meta = file.metadata()?;
            let path = path_of(file);
            let (mut attrs, mut posix) = (Vec::new(), false);
            for name in LISTS.into_iter().chain(MARKS) {
                match attr(&path, name) {
                    Ok(value) => {
                        posix |= name == POSIX_ACL;
                        attrs.extend(value.map(|v| (name, v)));
                    }
                    Err(e) if e.raw_os_error() == Some(libc::ENOTSUP) => {}
                    Err(e) => return Err(e),
                }
            }
            // SAFETY: statfs is plain data; zeroed is valid.
            let mut fs: libc::statfs = unsafe { std::mem::zeroed() };
            // SAFETY: the descriptor is open and `fs` is valid for the call.
            if unsafe { libc::fstatfs(file.as_raw_fd(), &mut fs) } != 0 {
                return Err(io::Error::last_os_error());
            }
            let cifs = attrs.iter().any(|(name, _)| *name == CIFS_ACL);
            let unseen = hides(fs.f_type as i64, posix, cifs);
            Ok(FileRights { uid: meta.uid(), gid: meta.gid(), mode: meta.mode() & 0o7777, attrs, unseen })
        }

        fn attr(&self, name: &CStr) -> Option<&Vec<u8>> {
            self.attrs.iter().find(|(n, _)| *n == name).map(|(_, value)| value)
        }

        /// Puts them on `file`, a new one that is for its owner alone, and
        /// looks whether they are there. What could not be put on; empty:
        /// everything is as it was. No step makes the file wider than these
        /// rights are, and none that opens it is done when something before
        /// it is missing: first the owner, the group, the marks and what the
        /// folder handed down and the old file has not, then the lists, the
        /// mode last. With an answer that is not empty the file is for its
        /// owner alone, as it was made (mode 0600).
        pub fn give(&self, file: &File) -> Vec<&'static str> {
            let mut lost = Vec::new();
            let Ok(now) = FileRights::of(file) else { return vec!["unread"] };
            if self.unseen {
                return vec!["access list"];
            }
            if self.uid != now.uid {
                step(&mut lost, "owner", || fchown(file, Some(self.uid), None));
            }
            if self.gid != now.gid {
                step(&mut lost, "group", || fchown(file, None, Some(self.gid)));
            }
            // (a change of the owner takes the capabilities away)
            for name in MARKS {
                match self.attr(name) {
                    Some(value) if now.attr(name) != Some(value) || name == MARKS[2] => {
                        step(&mut lost, word(name), || set_attr(file, name, value));
                    }
                    None if now.attr(name).is_some() => step(&mut lost, word(name), || drop_attr(file, name)),
                    _ => {}
                }
            }
            for name in LISTS {
                if self.attr(name).is_none() && now.attr(name).is_some() {
                    step(&mut lost, word(name), || drop_attr(file, name));
                }
            }
            self.look(file, Upto::Shut, &mut lost);
            if !lost.is_empty() {
                return lost;
            }
            for name in LISTS {
                if let Some(value) = self.attr(name).filter(|value| now.attr(name) != Some(value)) {
                    step(&mut lost, word(name), || set_attr(file, name, value));
                }
            }
            // (without its list the mode would give the group what the list
            // does not)
            self.look(file, Upto::Lists, &mut lost);
            if lost.is_empty() {
                // A list that is not one of POSIX is the whole truth, and a
                // change of the mode would change it.
                if !LISTS[1..].iter().any(|name| self.attr(name).is_some()) {
                    step(&mut lost, "mode", || fchmod(file, self.mode));
                }
                self.look(file, Upto::Mode, &mut lost);
            }
            if !lost.is_empty() {
                // (what can be done: the bits of the group are the mask of a
                // list, so nobody but the owner has anything by it. Who asked
                // removes the file, or makes it one for its owner alone and
                // looks whether it is)
                let _ = fchmod(file, 0o600);
            }
            lost
        }

        /// Adds to `lost` what `file` has not of what is to be there by now.
        fn look(&self, file: &File, upto: Upto, lost: &mut Vec<&'static str>) {
            let Ok(now) = FileRights::of(file) else { return lost.push("unread") };
            let names = LISTS.into_iter().filter(|name| upto != Upto::Shut || self.attr(name).is_none()).chain(MARKS);
            let wrong = [
                ("owner", now.uid != self.uid),
                ("group", now.gid != self.gid),
                ("mode", upto == Upto::Mode && now.mode != self.mode),
            ];
            let wrong = wrong.into_iter().chain(names.map(|name| (word(name), now.attr(name) != self.attr(name))));
            for (what, _) in wrong.filter(|(_, wrong)| *wrong) {
                if !lost.contains(&what) {
                    lost.push(what);
                }
            }
        }

        /// Makes `file` one for its owner alone, who gets of `old` what the
        /// owner had. An error: that is not known to be so.
        ///
        /// It is never known for a file with a list of NFS version 4 or of a
        /// Windows server: every file there has one, it says more than the
        /// mode does, and what a server makes of a change of the mode is the
        /// server's own rule. To read such lists and write one of our own
        /// would be code nobody here can try, so the answer is no, before
        /// anything is changed.
        pub fn owner_alone(file: &File, old: Option<&FileRights>) -> io::Result<()> {
            let unknown = |now: &FileRights| now.unseen || LISTS.iter().any(|name| now.attr(name).is_some());
            let no = || io::Error::from_raw_os_error(libc::ENOTSUP);
            let now = FileRights::of(file)?;
            if now.unseen || [NFS4_ACL, CIFS_ACL].iter().any(|name| now.attr(name).is_some()) {
                return Err(no());
            }
            for name in [POSIX_ACL, LISTS[2]] {
                drop_attr(file, name)?;
            }
            fchmod(file, old.map_or(0o600, |old| old.mode & 0o700))?;
            let now = FileRights::of(file)?;
            if now.mode & 0o7077 != 0 || unknown(&now) {
                return Err(no());
            }
            Ok(())
        }
    }

    /// How far `give` is.
    #[derive(Clone, Copy, PartialEq, Eq)]
    enum Upto {
        Shut,
        Lists,
        Mode,
    }

    #[cfg(test)]
    pub mod tests {
        use super::*;

        /// Gives an open file or folder the POSIX list `entries` (tag, bits,
        /// number), as acl(5) and `linux/posix_acl_xattr.h` have it.
        pub fn put_list(file: &File, default: bool, entries: &[(u16, u16, u32)]) -> io::Result<()> {
            let mut value = 2u32.to_le_bytes().to_vec();
            for (tag, bits, id) in entries {
                value.extend(tag.to_le_bytes());
                value.extend(bits.to_le_bytes());
                value.extend(id.to_le_bytes());
            }
            set_attr(file, if default { c"system.posix_acl_default" } else { POSIX_ACL }, &value)
        }

        pub fn has_list(rights: &FileRights) -> bool {
            LISTS.iter().any(|name| rights.attr(name).is_some())
        }

        /// What cannot be put on is said, by the system itself: nobody but
        /// the system's own user gives a file away.
        #[test]
        fn a_file_cannot_be_given_away() {
            let t = crate::testutil::TempTree::new("rights-owner");
            t.file("f", b"x");
            let file = File::options().write(true).open(t.native("f")).unwrap();
            let own = FileRights::of(&file).unwrap();
            if own.uid == 0 {
                eprintln!("run by the system's own user: not tested");
                return;
            }
            fchmod(&file, 0o600).unwrap();
            let own = FileRights { mode: 0o666, ..own };
            assert_eq!(FileRights { uid: 0, ..own.clone() }.give(&file), ["owner"]);
            // (the system says yes and does nothing)
            crate::sys::rights::REFUSE.set("~owner");
            assert_eq!(FileRights { uid: 0, ..own.clone() }.give(&file), ["owner"]);
            crate::sys::rights::REFUSE.set("");
            assert_eq!(FileRights::of(&file).unwrap().mode, 0o600, "the mode is not put on when the owner is not the one");
            assert_eq!(own.give(&file), Vec::<&str>::new());
            assert_eq!(FileRights { unseen: true, ..own.clone() }.give(&file), ["access list"]);
        }

        #[test]
        fn a_file_system_of_another_system_hides_its_rights() {
            for (kind, posix, cifs, want) in [
                (0xef53, false, false, false),
                (0x6969, false, false, false),
                (V9FS, true, true, true),
                (SMB2, true, false, true),
                (CIFS, false, false, true),
                (SMB2, false, true, false),
                (FUSE, false, false, true),
                (FUSE, true, false, false),
                (NTFS3, false, false, true),
                // (as a 32-bit system gives the number)
                (SMB2 as u32 as i32 as i64, false, false, true),
            ] {
                assert_eq!(hides(kind, posix, cifs), want, "{kind:x} {posix} {cifs}");
            }
        }
    }
}

#[cfg(not(any(target_os = "linux", target_os = "android")))]
mod other {
    use std::fs::File;
    use std::io;

    /// The access lists of these systems are not read, so nothing is known.
    #[derive(Clone, PartialEq, Eq, Debug)]
    pub enum FileRights {}

    impl FileRights {
        pub fn of(_file: &File) -> io::Result<FileRights> {
            Err(io::Error::from_raw_os_error(libc::ENOTSUP))
        }

        pub fn give(&self, _file: &File) -> Vec<&'static str> {
            match *self {}
        }

        pub fn owner_alone(_file: &File, _old: Option<&FileRights>) -> io::Result<()> {
            Err(io::Error::from_raw_os_error(libc::ENOTSUP))
        }
    }
}

//! Who may do what with a file, read from the handle of one file and put on
//! another through its handle (`local.rs`, "Rights"). A security descriptor
//! is bytes with identifiers in them: no name is looked up, and nobody but
//! the file system is asked.
//!
//! The descriptors are built and read here as bytes, in the self-relative
//! form of Microsoft Learn ("[MS-DTYP]", 2.4.6 "SECURITY_DESCRIPTOR", 2.4.5
//! "ACL", 2.4.4 "ACE").

use std::fs::File;
use std::io;
use std::os::windows::io::AsRawHandle;

use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
use windows_sys::Win32::Security::{
    GetKernelObjectSecurity, GetTokenInformation, SetKernelObjectSecurity, TokenUser, ATTRIBUTE_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION,
    LABEL_SECURITY_INFORMATION, OWNER_SECURITY_INFORMATION, SCOPE_SECURITY_INFORMATION, TOKEN_QUERY, TOKEN_USER,
};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

const DACL_PRESENT: u16 = 0x0004;
const SACL_PRESENT: u16 = 0x0010;
const DACL_AUTO_INHERIT_REQ: u16 = 0x0100;
const DACL_AUTO_INHERITED: u16 = 0x0400;
const DACL_PROTECTED: u16 = 0x1000;
const SELF_RELATIVE: u16 = 0x8000;
const HEAD: usize = 20;
/// The types of an entry in the system's list that says who may do what:
/// the label is 0x11.
const ATTRIBUTE_ACE: u8 = 0x12;
const POLICY_ACE: u8 = 0x13;
/// Everything one can do with a file (FILE_ALL_ACCESS).
const ALL: u32 = 0x001f_01ff;
/// `S-1-3-4`, "OWNER RIGHTS": whoever owns the file.
const OWNER_RIGHTS: [u8; 12] = [1, 1, 0, 0, 0, 0, 0, 3, 4, 0, 0, 0];
const ATTR_ENCRYPTED: u32 = 0x4000;

#[cfg(test)]
thread_local! {
    /// A test's step that the system "refuses" on this thread; with a `~`
    /// before it one that it does not do and says nothing of, with a `!` one
    /// that it does and says it did not.
    pub static REFUSE: std::cell::Cell<&'static str> = const { std::cell::Cell::new("") };
    /// `owner_alone` fails on this thread, and does nothing.
    pub static ALONE_FAILS: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
    /// The steps that were tried on this thread.
    pub static TRIED: std::cell::RefCell<Vec<&'static str>> = const { std::cell::RefCell::new(Vec::new()) };
}

/// An access list as it counts: its version and its entries, without the
/// room behind them.
#[derive(Clone, PartialEq, Eq, Debug, Default)]
struct List {
    revision: u8,
    count: u16,
    entries: Vec<u8>,
}

impl List {
    fn read(bytes: &[u8]) -> Option<List> {
        let count = u16_at(bytes, 4)?;
        let rest = bytes.get(8..u16_at(bytes, 2)? as usize)?;
        let mut used = 0;
        for _ in 0..count {
            let size = u16_at(rest, used + 2)? as usize;
            if size < 8 || rest.len() < used + size {
                return None;
            }
            used += size;
        }
        Some(List { revision: bytes[0], count, entries: rest[..used].to_vec() })
    }

    fn write(&self) -> Vec<u8> {
        let mut out = vec![self.revision.max(2), 0];
        out.extend(((self.entries.len() + 8) as u16).to_le_bytes());
        out.extend(self.count.to_le_bytes());
        out.extend([0, 0]);
        out.extend(&self.entries);
        out
    }

    /// One entry: `sid` may do everything.
    fn only(sid: &[u8]) -> List {
        let mut entries = vec![0, 0];
        entries.extend(((8 + sid.len()) as u16).to_le_bytes());
        entries.extend(ALL.to_le_bytes());
        entries.extend(sid);
        List { revision: 2, count: 1, entries }
    }

    fn has(&self, kind: u8) -> bool {
        let mut at = 0;
        while let (Some(&this), Some(size)) = (self.entries.get(at), u16_at(&self.entries, at + 2)) {
            if this == kind {
                return true;
            }
            at += (size as usize).max(4);
        }
        false
    }
}

fn u16_at(bytes: &[u8], at: usize) -> Option<u16> {
    Some(u16::from_le_bytes(bytes.get(at..at + 2)?.try_into().ok()?))
}

fn u32_at(bytes: &[u8], at: usize) -> Option<usize> {
    Some(u32::from_le_bytes(bytes.get(at..at + 4)?.try_into().ok()?) as usize)
}

/// A descriptor of these parts, in memory that lies as the system wants it.
fn descriptor(control: u16, owner: Option<&[u8]>, sacl: Option<&List>, dacl: Option<&List>) -> Vec<u32> {
    let mut parts: Vec<u8> = Vec::new();
    let mut place = |part: Option<Vec<u8>>| match part {
        None => 0u32,
        Some(mut bytes) => {
            let at = HEAD + parts.len();
            bytes.resize(bytes.len().next_multiple_of(4), 0);
            parts.extend(bytes);
            at as u32
        }
    };
    let offsets = [place(owner.map(<[u8]>::to_vec)), 0, place(sacl.map(List::write)), place(dacl.map(List::write))];
    let mut out = vec![1u8, 0];
    out.extend((control | SELF_RELATIVE).to_le_bytes());
    out.extend(offsets.iter().flat_map(|n| n.to_le_bytes()));
    out.extend(parts);
    out.chunks(4).map(|c| u32::from_ne_bytes([c[0], c[1], c[2], c[3]])).collect()
}

/// The descriptor a new file gets that is for whoever owns it and nobody
/// else, and takes nothing from its folder.
pub fn owner_only() -> Vec<u32> {
    descriptor(DACL_PRESENT | DACL_PROTECTED, None, None, Some(&List::only(&OWNER_RIGHTS)))
}

fn set(file: &File, what: u32, descriptor: &[u32]) -> io::Result<()> {
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // descriptor is whole and self-relative (`descriptor`), and only read.
    if unsafe { SetKernelObjectSecurity(file.as_raw_handle() as HANDLE, what, descriptor.as_ptr().cast_mut().cast()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// The identifier of the user this process runs as, from its own token
/// (Microsoft Learn, "TOKEN_USER": "the user associated with an access
/// token"). Nothing is looked up: no name, no directory. It is not always
/// the owner a new file gets: that one is the token's default owner
/// ("TOKEN_OWNER", "Owner of a New Object"), which may be a group of the
/// token, and is the group of the administrators in a run "as administrator".
pub fn token_user() -> io::Result<Vec<u8>> {
    let mut token: HANDLE = std::ptr::null_mut();
    // SAFETY: the pseudo handle of this process needs no closing; `token` is
    // valid for the call.
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
        return Err(io::Error::last_os_error());
    }
    // a TOKEN_USER and its identifier (68 bytes at the most) fit; `u64`
    // lies as the pointer in it wants
    let mut buf = [0u64; 32];
    let mut size = 0u32;
    // SAFETY: `token` was opened above; `buf` has the bytes that are said,
    // and `size` is valid for the call.
    let got = unsafe { GetTokenInformation(token, TokenUser, buf.as_mut_ptr().cast(), std::mem::size_of_val(&buf) as u32, &mut size) };
    let failed = io::Error::last_os_error();
    // SAFETY: opened above, closed once.
    unsafe { CloseHandle(token) };
    if got == 0 {
        return Err(failed);
    }
    // SAFETY: the call filled `buf` with a TOKEN_USER whose identifier lies
    // in `buf` too, and `buf` lives until the bytes are copied.
    let sid = unsafe { (*buf.as_ptr().cast::<TOKEN_USER>()).User.Sid } as *const u8;
    let (from, to) = (buf.as_ptr() as usize, buf.as_ptr() as usize + std::mem::size_of_val(&buf));
    let inside = |at: usize, len: usize| at >= from && at.checked_add(len).is_some_and(|end| end <= to);
    if !inside(sid as usize, 8) {
        return Err(io::Error::from_raw_os_error(1337)); // ERROR_INVALID_SID
    }
    // SAFETY: the eight bytes of the head are inside `buf` (checked above).
    let count = unsafe { *sid.add(1) } as usize;
    if !inside(sid as usize, 8 + 4 * count) {
        return Err(io::Error::from_raw_os_error(1337));
    }
    // SAFETY: all of the identifier is inside `buf` (checked above).
    Ok(unsafe { std::slice::from_raw_parts(sid, 8 + 4 * count) }.to_vec())
}

/// The descriptor of an object for the user of this process alone: he is its
/// owner, the list names him and nobody else, and nothing is taken from
/// above (`pipe_windows.rs`).
pub fn user_alone() -> io::Result<Vec<u32>> {
    let user = token_user()?;
    Ok(descriptor(DACL_PRESENT | DACL_PROTECTED, Some(&user), None, Some(&List::only(&user))))
}

/// One step of `give`; a step that fails is what could not be kept.
fn step(lost: &mut Vec<&'static str>, what: &'static str, done: impl FnOnce() -> io::Result<()>) {
    #[cfg(test)]
    TRIED.with(|t| t.borrow_mut().push(what));
    #[cfg(test)]
    if let Some(refused) = REFUSE.get().strip_suffix(what) {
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

#[derive(Clone, PartialEq, Eq, Debug)]
pub struct FileRights {
    owner: Option<Vec<u8>>,
    /// None: there is no list, and everybody may do everything.
    dacl: Option<List>,
    /// The list takes nothing from the folder.
    protected: bool,
    /// The list was made by a system that hands rights down.
    inherited: bool,
    /// The label, and the attributes and the policy of the domain that
    /// entries of the list can ask for.
    marks: List,
    encrypted: bool,
}

impl FileRights {
    /// Those of an open file. The handle needs READ_CONTROL.
    pub fn of(file: &File) -> io::Result<FileRights> {
        FileRights::read_of(file, true)
    }

    fn read_of(file: &File, file_too: bool) -> io::Result<FileRights> {
        const WHAT: u32 = OWNER_SECURITY_INFORMATION
            | DACL_SECURITY_INFORMATION
            | LABEL_SECURITY_INFORMATION
            | ATTRIBUTE_SECURITY_INFORMATION
            | SCOPE_SECURITY_INFORMATION;
        let mut buf = vec![0u32; 256];
        let mut size = 0u32;
        loop {
            let room = (buf.len() * 4) as u32;
            // SAFETY: the handle is open; `buf` has `room` bytes, and `size`
            // is valid for the call.
            if unsafe { GetKernelObjectSecurity(file.as_raw_handle() as HANDLE, WHAT, buf.as_mut_ptr().cast(), room, &mut size) } != 0 {
                break;
            }
            let e = io::Error::last_os_error();
            // ERROR_INSUFFICIENT_BUFFER; a list has 64 KiB at the most
            if e.raw_os_error() != Some(122) || size <= room || size > 1 << 20 {
                return Err(e);
            }
            buf.resize(size as usize / 4 + 1, 0);
        }
        let bytes: Vec<u8> = buf.iter().flat_map(|n| n.to_ne_bytes()).collect();
        // (what is no file, a pipe, has no such attribute)
        let encrypted = file_too && super::windows::file_info(file)?.attrs & ATTR_ENCRYPTED != 0;
        // ERROR_INVALID_SECURITY_DESCR
        FileRights::read(&bytes, encrypted).ok_or_else(|| io::Error::from_raw_os_error(1338))
    }

    /// Is the object behind `handle`, a pipe, one for the user of this
    /// process alone (`user_alone`)? The handle needs READ_CONTROL.
    pub fn is_user_alone(handle: &File) -> io::Result<bool> {
        let user = token_user()?;
        let now = FileRights::read_of(handle, false)?;
        Ok(now.owner.as_deref() == Some(&user[..]) && now.dacl == Some(List::only(&user)) && now.protected)
    }

    fn read(bytes: &[u8], encrypted: bool) -> Option<FileRights> {
        let control = u16_at(bytes, 2)?;
        let part = |at: usize| {
            let from = u32_at(bytes, at)?;
            Some(if from == 0 { None } else { Some(bytes.get(from..)?) })
        };
        let owner = match part(4)? {
            None => None,
            Some(sid) => Some(sid.get(..8 + 4 * *sid.get(1)? as usize)?.to_vec()),
        };
        let marks = match part(12)?.filter(|_| control & SACL_PRESENT != 0) {
            None => List::default(),
            Some(list) => List::read(list)?,
        };
        let dacl = match part(16)?.filter(|_| control & DACL_PRESENT != 0) {
            None => None,
            Some(list) => Some(List::read(list)?),
        };
        let has = |bit| control & bit != 0;
        Some(FileRights { owner, dacl, protected: has(DACL_PROTECTED), inherited: has(DACL_AUTO_INHERITED), marks, encrypted })
    }

    /// Makes `file`, a new one without a byte in it, one for whoever owns it
    /// and nobody else, and says what it had from its folder: that goes back
    /// with `set_dacl` when the file is whole. None: it stays as it is (the
    /// file system has no lists, or a server does not let its owner set one).
    pub fn put_away(file: &File) -> Option<FileRights> {
        let was = FileRights::of(file).ok()?;
        set(file, DACL_SECURITY_INFORMATION, &owner_only()).ok()?;
        Some(was)
    }

    /// Gives `file` this access list, whatever the other rights are.
    pub fn set_dacl(&self, file: &File) -> io::Result<()> {
        // (the system takes the second bit over only when the third asks)
        let more = if self.protected { DACL_PROTECTED } else { 0 }
            | if self.inherited { DACL_AUTO_INHERITED | DACL_AUTO_INHERIT_REQ } else { 0 };
        set(file, DACL_SECURITY_INFORMATION, &descriptor(DACL_PRESENT | more, None, None, self.dacl.as_ref()))
    }

    /// Puts them on `file`, a new one that is for its owner alone
    /// (`owner_only`), and looks whether they are there. What could not be
    /// put on; empty: everything is as it was. The list, which opens the
    /// file, is last, and is not put on when something before it is missing.
    /// With an answer that is not empty the file is for its owner alone.
    pub fn give(&self, file: &File) -> Vec<&'static str> {
        let mut lost = Vec::new();
        let Ok(now) = FileRights::of(file) else { return vec!["unread"] };
        if self.marks.entries != now.marks.entries {
            let mut what = LABEL_SECURITY_INFORMATION;
            for (kind, bit) in [(ATTRIBUTE_ACE, ATTRIBUTE_SECURITY_INFORMATION), (POLICY_ACE, SCOPE_SECURITY_INFORMATION)] {
                if self.marks.has(kind) || now.marks.has(kind) {
                    what |= bit;
                }
            }
            step(&mut lost, "label", || set(file, what, &descriptor(SACL_PRESENT, None, Some(&self.marks), None)));
        }
        if self.owner != now.owner {
            step(&mut lost, "owner", || set(file, OWNER_SECURITY_INFORMATION, &descriptor(0, self.owner.as_deref(), None, None)));
        }
        self.look(file, false, &mut lost);
        if !lost.is_empty() {
            return lost;
        }
        step(&mut lost, "access list", || self.set_dacl(file));
        self.look(file, true, &mut lost);
        if !lost.is_empty() {
            // (what can be done; who asked removes the file, or makes it one
            // for its owner alone and looks whether it is)
            let _ = set(file, DACL_SECURITY_INFORMATION, &owner_only());
        }
        lost
    }

    /// Adds to `lost` what `file` has not; `list`: the list counts too.
    fn look(&self, file: &File, list: bool, lost: &mut Vec<&'static str>) {
        let Ok(now) = FileRights::of(file) else { return lost.push("unread") };
        for (what, wrong) in [
            ("label", now.marks.entries != self.marks.entries),
            ("owner", now.owner != self.owner),
            ("access list", list && (now.dacl != self.dacl || now.protected != self.protected)),
            ("encryption", self.encrypted && !now.encrypted),
        ] {
            if wrong && !lost.contains(&what) {
                lost.push(what);
            }
        }
    }

    /// Makes `file` one for its owner alone. An error: that is not known to
    /// be so.
    ///
    /// `old` None: the file is a new one that replaces none, and "its owner"
    /// is to be the user who runs this. The system gives a new file the
    /// default owner of the token, which in a run "as administrator" is the
    /// group of the administrators (`token_user`): a list for that owner
    /// would open the file to every administrator and close it to the same
    /// user's own run without that right. So the user is made the owner
    /// first, where he is not; a file system that does not take that is the
    /// error.
    pub fn owner_alone(file: &File, old: Option<&FileRights>) -> io::Result<()> {
        #[cfg(test)]
        if ALONE_FAILS.get() {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        let mut now = FileRights::of(file)?;
        if old.is_none() {
            #[cfg(not(test))]
            let user = token_user()?;
            #[cfg(test)]
            let user = tests::USER.take().map_or_else(token_user, Ok)?;
            if now.owner.as_deref() != Some(&user[..]) {
                set(file, OWNER_SECURITY_INFORMATION, &descriptor(0, Some(&user), None, None))?;
                now = FileRights::of(file)?;
                if now.owner.as_deref() != Some(&user[..]) {
                    return Err(io::ErrorKind::Unsupported.into());
                }
            }
        }
        let owner = now.owner.as_deref().ok_or(io::ErrorKind::Unsupported)?;
        let want = FileRights { dacl: Some(List::only(owner)), protected: true, inherited: false, ..now.clone() };
        want.set_dacl(file)?;
        let now = FileRights::of(file)?;
        if now.dacl != want.dacl || !now.protected {
            return Err(io::ErrorKind::Unsupported.into());
        }
        Ok(())
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// Puts a list on the open file: entries of (type, flags, mask, sid).
    pub fn put(file: &File, entries: &[(u8, u8, u32, &[u8])], protected: bool) -> io::Result<()> {
        let mut list = List { revision: 2, count: entries.len() as u16, entries: Vec::new() };
        for (kind, flags, mask, sid) in entries {
            list.entries.extend([*kind, *flags]);
            list.entries.extend(((8 + sid.len()) as u16).to_le_bytes());
            list.entries.extend(mask.to_le_bytes());
            list.entries.extend(*sid);
        }
        let more = if protected { DACL_PROTECTED } else { 0 };
        set(file, DACL_SECURITY_INFORMATION, &descriptor(DACL_PRESENT | more, None, None, Some(&list)))
    }

    /// Gives the open file the label "low" (`S-1-16-4096`).
    pub fn put_low(file: &File) -> io::Result<()> {
        put_label(file, 0x10)
    }

    /// Gives it the label `S-1-16-<high * 256>`.
    pub fn put_label(file: &File, high: u8) -> io::Result<()> {
        let mut entries = vec![0x11, 0];
        entries.extend(20u16.to_le_bytes());
        entries.extend(1u32.to_le_bytes());
        entries.extend([1, 1, 0, 0, 0, 0, 0, 16, 0, high, 0, 0]);
        let list = List { revision: 2, count: 1, entries };
        set(file, LABEL_SECURITY_INFORMATION, &descriptor(SACL_PRESENT, None, Some(&list), None))
    }

    /// Is the file for its owner alone?
    pub fn is_owner_alone(rights: &FileRights) -> bool {
        rights.protected && rights.dacl == rights.owner.as_deref().map(List::only)
    }

    /// Is it for whoever owns it, and nobody else?
    pub fn is_private(rights: &FileRights) -> bool {
        rights.protected && rights.dacl == Some(List::only(&OWNER_RIGHTS))
    }

    thread_local! {
        /// Whom the next `owner_alone` of this thread takes for the user.
        pub static USER: std::cell::Cell<Option<Vec<u8>>> = const { std::cell::Cell::new(None) };
    }

    /// A new file for its owner alone is the user's own, whoever the system
    /// made its owner. No test runs "as administrator": the other owner is
    /// played from the other side, by a user that this run is not (the
    /// system, `S-1-5-18`), whom the file cannot be given to.
    #[test]
    fn a_new_file_for_its_owner_alone_is_the_users() {
        let t = crate::testutil::TempTree::new("rights-user");
        let dir = super::super::windows::open_dir_follow(&t.native("")).unwrap();
        let name = |n: &str| crate::text::Text::from(n);
        let user = token_user().unwrap();
        // an identifier of an account, with its head and its parts
        assert!(user.len() >= 12 && user[0] == 1 && user.len() == 8 + 4 * user[1] as usize, "{user:?}");
        assert_eq!(token_user().unwrap(), user);
        let file = super::super::windows::create_private_at(&dir, &name("f"), true).unwrap();
        FileRights::owner_alone(&file, None).unwrap();
        let now = FileRights::of(&file).unwrap();
        assert_eq!(now.owner.as_deref(), Some(&user[..]));
        assert_eq!((now.dacl.clone(), now.protected), (Some(List::only(&user)), true));
        // the user is somebody else than the owner: the file is given to him,
        // or the call fails, and never is the list one for the owner it had
        let other = super::super::windows::create_private_at(&dir, &name("g"), true).unwrap();
        let before = FileRights::of(&other).unwrap();
        USER.set(Some(vec![1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]));
        assert!(FileRights::owner_alone(&other, None).is_err());
        assert_eq!(FileRights::of(&other).unwrap(), before);
        // a file that replaces one keeps the owner it has (`old` is given)
        USER.set(Some(vec![1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]));
        FileRights::owner_alone(&other, Some(&before)).unwrap();
        assert!(is_owner_alone(&FileRights::of(&other).unwrap()));
        USER.set(None);
    }

    pub fn owner(rights: &FileRights) -> Vec<u8> {
        rights.owner.clone().unwrap()
    }

    /// What cannot be put on is said, by the system itself: a file is given to
    /// the system only with a right for it.
    #[test]
    fn a_file_cannot_be_given_away() {
        let t = crate::testutil::TempTree::new("rights-owner");
        let dir = super::super::windows::open_dir_follow(&t.native("")).unwrap();
        let file = super::super::windows::create_private_at(&dir, &crate::text::Text::from("f"), true).unwrap();
        let own = FileRights::of(&file).unwrap();
        // (a list that lets everybody read, S-1-1-0; the owner is S-1-5-18)
        let open = FileRights { dacl: Some(List::only(&[1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])), ..own.clone() };
        let lost = FileRights { owner: Some(vec![1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]), ..open.clone() }.give(&file);
        assert_eq!(lost, ["owner"]);
        // (the system says yes and does nothing)
        crate::sys::rights::REFUSE.set("~owner");
        assert_eq!(FileRights { owner: Some(vec![1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]), ..open.clone() }.give(&file), ["owner"]);
        crate::sys::rights::REFUSE.set("");
        assert_eq!(FileRights::of(&file).unwrap(), own, "the list is not put on when the owner is not the one");
        assert_eq!(FileRights { encrypted: true, ..open.clone() }.give(&file), ["encryption"]);
        assert_eq!(FileRights::of(&file).unwrap(), own);
        assert_eq!(open.give(&file), Vec::<&str>::new());
        assert_eq!(FileRights::of(&file).unwrap(), open);
        assert_eq!(own.give(&file), Vec::<&str>::new());
        assert_eq!(FileRights::of(&file).unwrap(), own);
    }

    #[test]
    fn a_descriptor_that_is_cut_is_none() {
        let list = List::only(&OWNER_RIGHTS);
        let whole: Vec<u8> = descriptor(DACL_PRESENT | DACL_PROTECTED, Some(&OWNER_RIGHTS), None, Some(&list)).iter().flat_map(|n| n.to_ne_bytes()).collect();
        let read = FileRights::read(&whole, false).unwrap();
        assert_eq!((read.owner.as_deref(), read.dacl.as_ref(), read.protected, read.inherited), (Some(&OWNER_RIGHTS[..]), Some(&list), true, false));
        for len in 0..whole.len() {
            assert!(FileRights::read(&whole[..len], false).is_none(), "{len}");
        }
        // an entry that is longer than its list
        let mut long = list.write();
        long[10] += 4;
        assert_eq!(List::read(&long), None);
        // room behind the entries does not count
        let mut roomy = list.write();
        let size = roomy.len() as u16 + 8;
        roomy[2..4].copy_from_slice(&size.to_le_bytes());
        roomy.extend([7; 8]);
        assert_eq!(List::read(&roomy), Some(list));
    }
}

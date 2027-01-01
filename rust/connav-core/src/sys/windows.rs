//! Win32 calls of the engine. Each function is safe to call; the `unsafe`
//! inside says why it holds.
//!
//! Paths. `verbatim` is the one place that makes the path a Win32 call
//! gets: `\\?\C:\dir\name` or `\\?\UNC\server\share\dir`. The engine always
//! uses this form, not only above 260 characters, because it is the only
//! one in which a name means itself: without it Win32 cuts trailing dots and
//! spaces (`name.` opens `name`), opens a device for `nul` or `aux`, and
//! stops at 260 characters. `location::normalize` has already made the path
//! absolute and resolved `.` and `..`, which the `\\?\` form does not do.

use std::ffi::OsString;
use std::fs::{File, OpenOptions};
use std::io;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::path::{Path, PathBuf};

use windows_sys::Wdk::Foundation::OBJECT_ATTRIBUTES;
use windows_sys::Wdk::Storage::FileSystem::{
    FileLinkInformation, FileRenameInformation, FileRenameInformationEx, NtCreateFile, NtSetInformationFile, FILE_CREATE, FILE_DIRECTORY_FILE, FILE_NON_DIRECTORY_FILE, FILE_OPEN, FILE_OPEN_FOR_BACKUP_INTENT, FILE_OVERWRITE_IF,
    FILE_OPEN_REPARSE_POINT as NT_OPEN_REPARSE_POINT, FILE_SEQUENTIAL_ONLY, FILE_SYNCHRONOUS_IO_NONALERT,
};
use windows_sys::Win32::Foundation::{
    GetLastError, RtlNtStatusToDosError, FILETIME, HANDLE, NTSTATUS,
    OBJ_CASE_INSENSITIVE, OBJ_DONT_REPARSE, STATUS_FILE_IS_A_DIRECTORY, STATUS_INVALID_PARAMETER, UNICODE_STRING,
};
use windows_sys::Win32::Security::{
    GetKernelObjectSecurity, GetLengthSid, GetSecurityDescriptorOwner, IsValidSid, LookupAccountSidW,
    OWNER_SECURITY_INFORMATION, PSID,
};
use windows_sys::Win32::Storage::FileSystem::{
    GetDiskFreeSpaceExW, GetDriveTypeW, LockFileEx, LOCKFILE_EXCLUSIVE_LOCK, LOCKFILE_FAIL_IMMEDIATELY, GetFileInformationByHandle, GetFileInformationByHandleEx, GetFileType,
    GetFinalPathNameByHandleW, GetLogicalDrives, GetVolumeInformationByHandleW, GetVolumeInformationW, GetVolumeNameForVolumeMountPointW,
    GetVolumePathNameW,
    SetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, DELETE, FILE_ATTRIBUTE_NORMAL,
    FILE_ATTRIBUTE_REPARSE_POINT, FILE_ATTRIBUTE_TAG_INFO, FILE_BASIC_INFO, FILE_DISPOSITION_FLAG_DELETE,
    FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE, FILE_DISPOSITION_FLAG_POSIX_SEMANTICS, FILE_DISPOSITION_INFO,
    FILE_DISPOSITION_INFO_EX, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_GENERIC_READ,
    FILE_GENERIC_WRITE, FILE_ID_BOTH_DIR_INFO, FILE_LIST_DIRECTORY, FILE_NAME_NORMALIZED, FILE_READ_ATTRIBUTES,
    FILE_RENAME_INFO, FILE_RENAME_INFO_0, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE, FILE_TYPE_DISK,
    FILE_WRITE_ATTRIBUTES, READ_CONTROL, WRITE_DAC, WRITE_OWNER, FileAttributeTagInfo, FileBasicInfo, FileDispositionInfo,
    FileDispositionInfoEx, FileIdBothDirectoryInfo, FileIdBothDirectoryRestartInfo, FileRenameInfo, FileRenameInfoEx,
    QueryDosDeviceW, SYNCHRONIZE, VOLUME_NAME_DOS,
};
use windows_sys::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows_sys::Win32::System::Diagnostics::Debug::{
    SetThreadErrorMode, SEM_FAILCRITICALERRORS, SEM_NOOPENFILEERRORBOX,
};
use windows_sys::Win32::System::Ioctl::{FSCTL_GET_REPARSE_POINT, FSCTL_SET_REPARSE_POINT};
use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_DWORD};
use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;
use windows_sys::Win32::System::IO::{DeviceIoControl, IO_STATUS_BLOCK, OVERLAPPED};
use windows_sys::Win32::UI::Shell::{
    SHFileOperationW, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_NOCONFIRMMKDIR, FOF_NOERRORUI, FOF_NO_CONNECTED_ELEMENTS,
    FOF_SILENT, FO_DELETE, SHFILEOPSTRUCTW,
};

use crate::error::{Code, Error, Result};
use crate::text::Text;

pub const ATTR_READONLY: u32 = 0x1;
pub const ATTR_HIDDEN: u32 = 0x2;
pub const ATTR_DIRECTORY: u32 = 0x10;
pub const ATTR_REPARSE: u32 = 0x400;
pub const TAG_SYMLINK: u32 = 0xA000_000C;
pub const TAG_JUNCTION: u32 = 0xA000_0003;

/// Every share flag: a file the engine has open can still be read, written,
/// renamed and deleted by anybody.
pub const SHARE_ALL: u32 = FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;

/// Seconds between 1601-01-01 and 1970-01-01, in the 100 ns of a FILETIME.
const EPOCH: i128 = 116_444_736_000_000_000;

/// A FILETIME (100 ns since 1601) as nanoseconds since 1970.
pub fn filetime_ns(ft: u64) -> i128 {
    (ft as i128 - EPOCH) * 100
}

/// Nanoseconds since 1970 as a FILETIME; None before 1601.
pub fn ns_filetime(ns: i128) -> Option<u64> {
    u64::try_from(ns.div_euclid(100) + EPOCH).ok()
}

fn ft(t: FILETIME) -> u64 {
    ((t.dwHighDateTime as u64) << 32) | t.dwLowDateTime as u64
}

/// The path as the NUL-terminated UTF-16 a Win32 call takes. An inner NUL
/// would cut the path short, so it is refused.
fn wide(path: &Path) -> io::Result<Vec<u16>> {
    let mut w: Vec<u16> = path.as_os_str().encode_wide().collect();
    if w.contains(&0) {
        return Err(io::Error::from_raw_os_error(123)); // ERROR_INVALID_NAME
    }
    w.push(0);
    Ok(w)
}

/// The `\\?\` form of a normalised absolute path (`C:\..` or
/// `\\server\share\..`; see the module text). `invalid-name` for anything
/// else.
pub fn verbatim(path: &Text) -> Result<PathBuf> {
    let w = path.to_wide();
    let bad = || Error::new(Code::InvalidName).with_path(path);
    if w.contains(&0) {
        return Err(bad());
    }
    let (b, c) = ('\\' as u16, ':' as u16);
    let mut out: Vec<u16> = Vec::with_capacity(w.len() + 8);
    if w.len() >= 3 && w[1] == c && w[2] == b && (w[0] as u8 as char).is_ascii_alphabetic() && w[0] < 128 {
        out.extend("\\\\?\\".encode_utf16());
        out.extend_from_slice(&w);
    } else if w.len() >= 5 && w[0] == b && w[1] == b && w[2] != b && w[2] != '?' as u16 && w[2] != '.' as u16 {
        out.extend("\\\\?\\UNC\\".encode_utf16());
        out.extend_from_slice(&w[2..]);
    } else {
        return Err(bad());
    }
    Ok(PathBuf::from(OsString::from_wide(&out)))
}

fn last_error() -> io::Error {
    // SAFETY: GetLastError only reads the calling thread's last error value.
    io::Error::from_raw_os_error(unsafe { GetLastError() } as i32)
}

/// One entry as its folder tells it: all a listing needs, without a
/// call per file.
#[derive(Clone, Debug)]
pub struct FindData {
    pub name: Text,
    pub attrs: u32,
    /// FILETIMEs.
    pub created: u64,
    pub accessed: u64,
    pub written: u64,
    /// `ChangeTime`, see `HandleInfo::changed`. The folder's own note of it,
    /// as of the size and the times: NTFS brings the notes of a file up to
    /// date when a handle of it is closed, and only under the name it was
    /// opened by. Another name of the file, and a file somebody writes to, can
    /// have older ones here than a handle tells.
    pub changed: u64,
    pub size: u64,
    /// `FileId`: what `HandleInfo::index` says of the entry, when the file
    /// system has such numbers (`has_file_ids`). Not each says something
    /// (`provider::is_number`).
    pub index: u64,
    /// 0 unless the entry is a reparse point.
    pub reparse_tag: u32,
}

/// The flag of a file system in which a file can be opened by its number, so
/// that the number stays with the file (Microsoft Learn,
/// "GetVolumeInformationByHandleW", FILE_SUPPORTS_OPEN_BY_FILE_ID).
const FILE_NUMBERS: u32 = 0x0100_0000;

/// The number of the volume the open folder is on, when the entries of a
/// listing have numbers there that stay with them (`FindData::index`). None
/// for FAT, exFAT and a share that does not say it has them.
pub fn has_file_ids(dir: &File) -> Option<u32> {
    if volume_flags(dir)? & FILE_NUMBERS == 0 {
        return None;
    }
    file_info(dir).ok().map(|info| info.volume)
}

/// What the file system the file is on can do. None: it does not answer.
fn volume_flags(file: &File) -> Option<u32> {
    let mut flags = 0u32;
    // SAFETY: the handle is open for as long as `file` is borrowed; `flags`
    // is a valid output; no name is asked for, and the lengths say so.
    let ok = unsafe {
        GetVolumeInformationByHandleW(
            file.as_raw_handle() as HANDLE,
            std::ptr::null_mut(),
            0,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut flags,
            std::ptr::null_mut(),
            0,
        )
    };
    (ok != 0).then_some(flags)
}

/// Is a reparse point with this tag a name for another place? The system
/// marks those tags with the name-surrogate bit (Microsoft Learn, "Reparse
/// Point Tags": `IsReparseTagNameSurrogate`, bit 0x20000000): a symbolic
/// link, a junction, a mount point. A reparse point without the bit is the
/// file or folder itself, kept in a special way (a cloud placeholder, a
/// projected file, a deduplicated file): no link.
pub fn is_name_surrogate(attrs: u32, tag: u32) -> bool {
    attrs & ATTR_REPARSE != 0 && tag & 0x2000_0000 != 0
}

/// Opens the folder `path` (a `verbatim` path) to read its entries, and
/// only when the name itself is a folder. A reparse point at the name is
/// opened as itself (`FILE_FLAG_OPEN_REPARSE_POINT`) and seen through the
/// handle. A link (`is_name_surrogate`: a symbolic link, a junction, a
/// mount point) is refused with ERROR_DIRECTORY, like anything else that
/// is no folder: what `read_dir_handle` then lists is the folder that has
/// the name, never one a link leads to. A folder that is a reparse point of
/// another kind (a cloud placeholder) is the folder itself and is opened;
/// because it is opened as itself, the system does not fetch what is not
/// on this machine. Nobody is kept from doing anything with the folder
/// while the handle is open.
#[cfg(test)]
pub fn open_dir_nofollow(path: &Path) -> io::Result<File> {
    use std::os::windows::fs::OpenOptionsExt;
    let dir = OpenOptions::new()
        .access_mode(FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    let info = file_info(&dir)?;
    if is_name_surrogate(info.attrs, info.reparse_tag) || info.attrs & ATTR_DIRECTORY == 0 {
        return Err(io::Error::from_raw_os_error(267)); // ERROR_DIRECTORY
    }
    Ok(dir)
}

/// The entries of the open folder `dir` (see `open_dir_nofollow`), `.` and
/// `..` left out, read through the handle: of the folder that was opened,
/// whatever its path names by now. The same facts, in the same order, as
/// `read_dir` gives.
pub fn read_dir_handle(dir: &File) -> io::Result<Vec<FindData>> {
    read_dir_handle_until(dir, &|| false)
}

/// `read_dir_handle` that asks `stop` before every buffer of entries (a
/// few hundred) and ends with `Interrupted` when it says yes.
pub fn read_dir_handle_until(dir: &File, stop: &dyn Fn() -> bool) -> io::Result<Vec<FindData>> {
    let mut out = Vec::new();
    read_dir_handle_each(dir, stop, &mut |found| {
        out.push(found);
        true
    })?;
    Ok(out)
}

/// `read_dir_handle_until` that hands every entry to `each` when the buffer
/// it came in was read, so that the first entries of a large folder are
/// there before the last are read. `each` ends the reading with false.
pub fn read_dir_handle_each(dir: &File, stop: &dyn Fn() -> bool, each: &mut dyn FnMut(FindData) -> bool) -> io::Result<()> {
    let handle = dir.as_raw_handle() as HANDLE;
    let fixed = std::mem::offset_of!(FILE_ID_BOTH_DIR_INFO, FileName);
    // u64 words: the records are aligned to 8 bytes
    let mut buf = vec![0u64; 8192];
    let bytes = buf.len() * 8;
    let broken = || io::Error::from_raw_os_error(13); // ERROR_INVALID_DATA
    let mut class = FileIdBothDirectoryRestartInfo;
    loop {
        if stop() {
            return Err(io::Error::from(io::ErrorKind::Interrupted));
        }
        // SAFETY: the handle is open for as long as `dir` is borrowed; the
        // buffer holds `bytes` bytes and is aligned for the records the
        // class writes (FILE_ID_BOTH_DIR_INFO, no field wider than 8 bytes).
        let ok = unsafe { GetFileInformationByHandleEx(handle, class, buf.as_mut_ptr().cast(), bytes as u32) };
        if ok == 0 {
            let e = last_error();
            // ERROR_NO_MORE_FILES is the end; the root of an empty volume
            // has not even "." and ".." (ERROR_FILE_NOT_FOUND)
            let first = class == FileIdBothDirectoryRestartInfo;
            return match e.raw_os_error() {
                Some(18) => Ok(()),
                Some(2) if first => Ok(()),
                _ => Err(e),
            };
        }
        class = FileIdBothDirectoryInfo;
        let base = buf.as_ptr().cast::<u8>();
        let mut at = 0usize;
        loop {
            if at + std::mem::size_of::<FILE_ID_BOTH_DIR_INFO>() > bytes {
                return Err(broken());
            }
            // SAFETY: the record starts inside the buffer and its fixed part
            // ends inside it (checked above); the read does not rely on the
            // alignment of `at`.
            let rec = unsafe { base.add(at).cast::<FILE_ID_BOTH_DIR_INFO>().read_unaligned() };
            let name_len = rec.FileNameLength as usize;
            if name_len % 2 != 0 || at + fixed + name_len > bytes {
                return Err(broken());
            }
            let mut name = vec![0u16; name_len / 2];
            // SAFETY: the `name_len` bytes of the name lie inside the buffer
            // (checked above) and `name` holds exactly as many; the two do
            // not overlap.
            unsafe { std::ptr::copy_nonoverlapping(base.add(at + fixed), name.as_mut_ptr().cast::<u8>(), name_len) };
            let dots = name.len() <= 2 && !name.is_empty() && name.iter().all(|&c| c == '.' as u16);
            if !dots {
                let attrs = rec.FileAttributes;
                let found = FindData {
                    name: Text::from_wide(&name),
                    attrs,
                    created: rec.CreationTime as u64,
                    accessed: rec.LastAccessTime as u64,
                    written: rec.LastWriteTime as u64,
                    changed: rec.ChangeTime as u64,
                    size: rec.EndOfFile as u64,
                    index: rec.FileId as u64,
                    // for a reparse point this field holds the tag
                    reparse_tag: if attrs & FILE_ATTRIBUTE_REPARSE_POINT != 0 { rec.EaSize } else { 0 },
                };
                if !each(found) {
                    return Ok(());
                }
            }
            if rec.NextEntryOffset == 0 {
                break;
            }
            at += rec.NextEntryOffset as usize;
        }
    }
}

/// Opens the entry `path` to change its attributes and times, with no
/// access to its data; a folder too. Without `follow` a link (any reparse
/// point) is opened as itself, so what is set through the handle is set on
/// the link and never on what it points to; with `follow` the system
/// resolves the link and the handle is the target's. Nobody is kept from
/// doing anything with the file while the handle is open.
#[cfg(test)]
pub fn open_for_attributes(path: &Path, follow: bool) -> io::Result<File> {
    use std::os::windows::fs::OpenOptionsExt;
    let flags = FILE_FLAG_BACKUP_SEMANTICS | if follow { 0 } else { FILE_FLAG_OPEN_REPARSE_POINT };
    OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES)
        .share_mode(SHARE_ALL)
        .custom_flags(flags)
        .open(path)
}

/// What an open handle tells about a file.
#[derive(Clone, Debug)]
pub struct HandleInfo {
    pub attrs: u32,
    pub created: u64,
    pub accessed: u64,
    pub written: u64,
    /// The time of the last change of the entry itself: its bytes, its
    /// attributes, its name, its links (`ChangeTime` of FILE_BASIC_INFO;
    /// Microsoft Learn, "FILE_BASIC_INFO structure (winbase.h)": "The time
    /// the file was changed"). 0 where the file system keeps none (FAT) or
    /// the question was not answered.
    pub changed: u64,
    pub size: u64,
    pub links: u32,
    pub volume: u32,
    pub index: u64,
    pub reparse_tag: u32,
}

/// What the open file `file` is: the facts of the file itself, whatever
/// its name points to by now.
pub fn file_info(file: &File) -> io::Result<HandleInfo> {
    // SAFETY: the handle is open for as long as `file` is borrowed.
    let info = unsafe { info_of(file.as_raw_handle() as HANDLE) }?;
    #[cfg(test)]
    let info = match mute(file, None) {
        Some(index) => HandleInfo { volume: info.volume ^ 1, index, changed: 0, ..info },
        None => info,
    };
    Ok(info)
}

/// The folders of tests that stand in for a volume of its own, whose numbers do not
/// say which entry one is: everything in such a folder, and the folder itself, has
/// the number given here, or (None) one that goes by its path, as on FAT. It keeps
/// no time of the last change either.
#[cfg(test)]
pub(crate) static MUTE: std::sync::Mutex<Vec<(PathBuf, Option<u64>)>> = std::sync::Mutex::new(Vec::new());

/// The number that `MUTE` has for the open file, or for the entry `name` of it.
#[cfg(test)]
pub(crate) fn mute(file: &File, name: Option<&Text>) -> Option<u64> {
    use std::hash::{Hash, Hasher};
    let all = crate::events::lock(&MUTE).clone();
    if all.is_empty() {
        return None;
    }
    let mut path = final_path(file).ok()?;
    if let Some(name) = name {
        path.push(name.to_os_lossy());
    }
    let (_, number) = all.iter().find(|(root, _)| path.starts_with(root))?;
    Some(number.unwrap_or_else(|| {
        let mut hasher = std::collections::hash_map::DefaultHasher::new();
        path.hash(&mut hasher);
        hasher.finish().clamp(1, u64::MAX - 1)
    }))
}

/// # Safety
/// `handle` must be an open file handle.
unsafe fn info_of(handle: HANDLE) -> io::Result<HandleInfo> {
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: the handle is open (the caller says so); `info` is the struct
    // the call fills.
    if unsafe { GetFileInformationByHandle(handle, &mut info) } == 0 {
        return Err(last_error());
    }
    let mut tag = FILE_ATTRIBUTE_TAG_INFO::default();
    let mut reparse_tag = 0;
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        // SAFETY: the handle is open; the buffer is a FILE_ATTRIBUTE_TAG_INFO
        // of the size passed, the type FileAttributeTagInfo fills.
        let ok = unsafe {
            GetFileInformationByHandleEx(
                handle,
                FileAttributeTagInfo,
                (&mut tag as *mut FILE_ATTRIBUTE_TAG_INFO).cast(),
                std::mem::size_of::<FILE_ATTRIBUTE_TAG_INFO>() as u32,
            )
        };
        if ok != 0 {
            reparse_tag = tag.ReparseTag;
        }
    }
    let mut basic = FILE_BASIC_INFO::default();
    // SAFETY: the handle is open; the buffer is a FILE_BASIC_INFO of the
    // size passed, the type FileBasicInfo fills.
    let ok = unsafe {
        GetFileInformationByHandleEx(
            handle,
            FileBasicInfo,
            (&mut basic as *mut FILE_BASIC_INFO).cast(),
            std::mem::size_of::<FILE_BASIC_INFO>() as u32,
        )
    };
    let changed = if ok != 0 { u64::try_from(basic.ChangeTime).unwrap_or(0) } else { 0 };
    Ok(HandleInfo {
        attrs: info.dwFileAttributes,
        created: ft(info.ftCreationTime),
        accessed: ft(info.ftLastAccessTime),
        written: ft(info.ftLastWriteTime),
        changed,
        size: ((info.nFileSizeHigh as u64) << 32) | info.nFileSizeLow as u64,
        links: info.nNumberOfLinks,
        volume: info.dwVolumeSerialNumber,
        index: ((info.nFileIndexHigh as u64) << 32) | info.nFileIndexLow as u64,
        reparse_tag,
    })
}

const RENAME_REPLACE_IF_EXISTS: u32 = 0x1;
const RENAME_POSIX_SEMANTICS: u32 = 0x2;

/// Gives the open file the name `name` in the open folder `dir` on the same
/// volume. It is the file behind the handle that moves, not whatever has
/// its old name by now. The handle needs DELETE access
/// (`create_private_at`).
///
/// Without `replace` the call fails with ERROR_ALREADY_EXISTS when the name
/// is there. With it that entry is replaced: a link goes, what it points to
/// is not touched. A folder is never replaced (ACCESS_DENIED). A file that
/// somebody has open is replaced where the file system can do that (NTFS on
/// Windows 10 and later); elsewhere the call fails with ACCESS_DENIED while
/// it is open.
///
/// The new name is looked up in the folder that is open, not along a path
/// (`RootDirectory` of FILE_RENAME_INFORMATION: "a handle for the root
/// directory under which the file will reside after it is renamed",
/// Microsoft Learn, ntifs.h). The Win32 call refuses a root handle
/// (ERROR_INVALID_PARAMETER, seen on Windows 11), so this one goes to the
/// native call, `NtSetInformationFile`, with the same structure.
pub fn rename_handle_in(file: &File, dir: &File, name: &Text, replace: bool) -> io::Result<()> {
    let mut w = one_name(name)?;
    w.push(0);
    rename_with(file, dir.as_raw_handle() as HANDLE, &w, replace)
}

/// Makes `name` in the open folder `dir` another name of the file `of` of
/// the open folder `from`; a link there is not followed.
/// `FileLinkInformation` of `NtSetInformationFile`, whose structure is the
/// one of a rename (Microsoft Learn, "FILE_LINK_INFORMATION structure
/// (ntifs.h)").
pub fn hard_link_in(dir: &File, name: &Text, from: &File, of: &Text) -> io::Result<()> {
    one_name(name)?;
    let access = FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES;
    let file = nt_open(from, &one_name(of)?, &OpenAt { access, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF })?;
    hard_link_handle(&file, dir, name)
}

fn hard_link_handle(file: &File, dir: &File, name: &Text) -> io::Result<()> {
    let mut w = one_name(name)?;
    w.push(0);
    let offset = std::mem::offset_of!(FILE_RENAME_INFO, FileName);
    // never less than the structure itself (see `rename_with`)
    let size = (offset + w.len() * 2).max(std::mem::size_of::<FILE_RENAME_INFO>() + 2);
    let mut buf = vec![0u64; size.div_ceil(8)];
    let info = buf.as_mut_ptr().cast::<FILE_RENAME_INFO>();
    // SAFETY: as in `rename_with`: the buffer is zeroed, aligned and long
    // enough for the fixed part and the name with its NUL.
    unsafe {
        (&raw mut (*info).RootDirectory).write(dir.as_raw_handle() as HANDLE);
        (&raw mut (*info).FileNameLength).write(((w.len() - 1) * 2) as u32);
        std::ptr::copy_nonoverlapping(w.as_ptr(), (&raw mut (*info).FileName).cast::<u16>(), w.len());
    }
    let mut status = IO_STATUS_BLOCK::default();
    // SAFETY: both handles are open across the call; the buffer is the
    // structure the class reads, without the NUL; `status` is an output.
    let rc = unsafe {
        NtSetInformationFile(file.as_raw_handle() as HANDLE, &mut status, info.cast(), (size - 2) as u32, FileLinkInformation)
    };
    if rc < 0 {
        return Err(nt_error(rc));
    }
    Ok(())
}

/// Takes the open file for this writer alone: false when another handle
/// has it. `LockFileEx` (exclusive, fail at once) on one byte at the far
/// end of the offsets, where no data is: the lock keeps nobody from
/// reading or writing the file and binds only programs that ask for the
/// same byte. It goes when the handle is closed.
pub fn lock_exclusive(file: &File) -> io::Result<bool> {
    let mut at = OVERLAPPED::default();
    at.Anonymous.Anonymous.Offset = 0xFFFF_FFFE;
    at.Anonymous.Anonymous.OffsetHigh = 0xFFFF_FFFF;
    // SAFETY: the handle is open for as long as `file` is borrowed; `at`
    // names the byte and lives across the call, which does not wait.
    let ok = unsafe {
        LockFileEx(file.as_raw_handle() as HANDLE, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &mut at)
    };
    if ok != 0 {
        return Ok(true);
    }
    let e = last_error();
    // ERROR_LOCK_VIOLATION, ERROR_IO_PENDING
    if matches!(e.raw_os_error(), Some(33 | 997)) {
        return Ok(false);
    }
    Err(e)
}

/// `name` ends in a NUL; `root` is null for a full path.
fn rename_with(file: &File, root: HANDLE, name: &[u16], replace: bool) -> io::Result<()> {
    let offset = std::mem::offset_of!(FILE_RENAME_INFO, FileName);
    // never less than the structure itself: with a name of one character
    // the name ends before the structure's padding does, and the system
    // refuses a buffer shorter than the structure (INFO_LENGTH_MISMATCH)
    let size = (offset + name.len() * 2).max(std::mem::size_of::<FILE_RENAME_INFO>() + 2);
    // FILE_RENAME_INFO ends in a name of any length; u64 words give the
    // buffer the alignment the structure needs
    let mut buf = vec![0u64; size.div_ceil(8)];
    let info = buf.as_mut_ptr().cast::<FILE_RENAME_INFO>();
    let handle = file.as_raw_handle() as HANDLE;
    let set = |newer: bool, flags: u32| -> io::Result<()> {
        // SAFETY: `buf` is zeroed, holds at least `size` bytes and is
        // aligned for a FILE_RENAME_INFO (no field is wider than a
        // pointer); the fields are written in place through raw pointers,
        // and the name with its NUL (`name.len()` units) fits between the
        // offset of `FileName` and `size`. `root` is null or an open
        // folder handle that outlives the call.
        unsafe {
            (&raw mut (*info).Anonymous).write(FILE_RENAME_INFO_0 { Flags: flags });
            (&raw mut (*info).RootDirectory).write(root);
            (&raw mut (*info).FileNameLength).write(((name.len() - 1) * 2) as u32);
            std::ptr::copy_nonoverlapping(name.as_ptr(), (&raw mut (*info).FileName).cast::<u16>(), name.len());
        }
        if root.is_null() {
            let class = if newer { FileRenameInfoEx } else { FileRenameInfo };
            // SAFETY: the handle is open for as long as `file` is borrowed;
            // the buffer is the structure both rename classes read, `size`
            // bytes.
            if unsafe { SetFileInformationByHandle(handle, class, info.cast(), size as u32) } == 0 {
                return Err(last_error());
            }
            return Ok(());
        }
        // FILE_RENAME_INFORMATION has the layout of FILE_RENAME_INFO; the
        // name is counted without its NUL
        let class = if newer { FileRenameInformationEx } else { FileRenameInformation };
        let mut status = IO_STATUS_BLOCK::default();
        // SAFETY: as above; `status` is a valid output.
        let rc = unsafe { NtSetInformationFile(handle, &mut status, info.cast(), (size - 2) as u32, class) };
        if rc < 0 {
            return Err(nt_error(rc));
        }
        Ok(())
    };
    if !replace {
        return set(false, 0);
    }
    match set(true, RENAME_REPLACE_IF_EXISTS | RENAME_POSIX_SEMANTICS) {
        // a file system or a Windows that does not know the newer call:
        // INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER, CALL_NOT_IMPLEMENTED
        Err(e) if matches!(e.raw_os_error(), Some(1 | 50 | 87 | 120)) => set(false, RENAME_REPLACE_IF_EXISTS),
        other => other,
    }
}

/// Deletes the open file: the file behind the handle, not whatever has its
/// name by now. It is gone when the handle is closed. The handle needs
/// DELETE access (`create_private_at`).
///
/// Asked for as a POSIX delete first (`FileDispositionInfoEx` with
/// `FILE_DISPOSITION_FLAG_DELETE | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS`;
/// Microsoft Learn, "FILE_DISPOSITION_INFORMATION_EX structure": the name
/// leaves the folder as soon as this handle is closed, also while another
/// program has the file open; Windows 10 version 1709, NTFS). The plain
/// delete keeps the name, and refuses every open of it, until the last
/// handle of anybody is closed: a virus scanner that looks at a part file
/// just then would make the next writer of that target fail, and a folder
/// that held the file could not be removed. A file system or a Windows
/// without the newer call gets the plain delete.
pub fn delete_handle(file: &File) -> io::Result<()> {
    let modern = FILE_DISPOSITION_INFO_EX { Flags: FILE_DISPOSITION_FLAG_DELETE | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS };
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // buffer is a FILE_DISPOSITION_INFO_EX of the size passed.
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle() as HANDLE,
            FileDispositionInfoEx,
            (&modern as *const FILE_DISPOSITION_INFO_EX).cast(),
            std::mem::size_of::<FILE_DISPOSITION_INFO_EX>() as u32,
        )
    };
    if ok != 0 {
        return Ok(());
    }
    let e = last_error();
    // INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER, CALL_NOT_IMPLEMENTED:
    // the call is not known here; anything else is the answer
    if !matches!(e.raw_os_error(), Some(1 | 50 | 87 | 120)) {
        return Err(e);
    }
    let info = FILE_DISPOSITION_INFO { DeleteFile: 1 };
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // buffer is a FILE_DISPOSITION_INFO of the size passed.
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle() as HANDLE,
            FileDispositionInfo,
            (&info as *const FILE_DISPOSITION_INFO).cast(),
            std::mem::size_of::<FILE_DISPOSITION_INFO>() as u32,
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    Ok(())
}

/// The attribute bits a program can set: read-only, hidden, system, archive,
/// temporary, offline, not content indexed. The others say what the file is
/// (a folder, a reparse point, compressed, encrypted) and are not set here.
const SETTABLE: u32 = 0x1 | 0x2 | 0x4 | 0x20 | 0x100 | 0x1000 | 0x2000;

/// Sets the attribute bits of the open file (read-only, hidden, system,
/// archive...), through the handle: of the file that was opened, whatever
/// its name points to by now. Bits that cannot be set are left out. The
/// times stay.
pub fn set_handle_attributes(file: &File, attrs: u32) -> io::Result<()> {
    let attrs = attrs & SETTABLE;
    // a time of 0 means "leave it"; attributes of 0 would mean that too
    let info = FILE_BASIC_INFO {
        CreationTime: 0,
        LastAccessTime: 0,
        LastWriteTime: 0,
        ChangeTime: 0,
        FileAttributes: if attrs == 0 { FILE_ATTRIBUTE_NORMAL } else { attrs },
    };
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // buffer is a FILE_BASIC_INFO of the size passed.
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle() as HANDLE,
            FileBasicInfo,
            (&info as *const FILE_BASIC_INFO).cast(),
            std::mem::size_of::<FILE_BASIC_INFO>() as u32,
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// entries of an open folder
// ---------------------------------------------------------------------------
//
// A job works inside folders it holds open. Win32 has no call that opens a
// name relative to a folder handle; the native call has: `NtCreateFile` with
// `OBJECT_ATTRIBUTES.RootDirectory` (Microsoft Learn, "NtCreateFile function
// (winternl.h)" and "OBJECT_ATTRIBUTES structure (wudfwdm.h)": "If
// RootDirectory is not NULL, ObjectName specifies an object name relative to
// the RootDirectory directory"). The name is looked up in the folder that
// is open, whatever its path names by now, which is what keeps a recursive
// delete or copy inside its tree. The standard library uses the same call
// for `remove_dir_all`.
//
// At this level a name means itself: `NUL` and `aux` are files, a trailing
// dot stays, as in the `\\?\` form.

/// One name for a call that is relative to a folder handle. A separator
/// would lead into another folder, a colon would name a stream of a file,
/// `.` and `..` are no entries; all are refused with ERROR_INVALID_NAME.
fn one_name(name: &Text) -> io::Result<Vec<u16>> {
    let w = name.to_wide();
    let dots = w.len() <= 2 && w.iter().all(|&c| c == '.' as u16);
    let bad = |c: u16| c == 0 || c == '/' as u16 || c == '\\' as u16 || c == ':' as u16;
    if w.is_empty() || dots || w.len() > 32_000 || w.iter().any(|&c| bad(c)) {
        return Err(io::Error::from_raw_os_error(123)); // ERROR_INVALID_NAME
    }
    Ok(w)
}

/// The Win32 error of a native status. "Is a folder" has no Win32 number of
/// its own (the table gives ACCESS_DENIED); it becomes
/// ERROR_DIRECTORY_NOT_SUPPORTED (336), which `error.rs` reads as
/// `is-a-directory`.
fn nt_error(status: NTSTATUS) -> io::Error {
    if status == STATUS_FILE_IS_A_DIRECTORY {
        return io::Error::from_raw_os_error(336);
    }
    // SAFETY: the call converts a number and touches nothing else.
    io::Error::from_raw_os_error(unsafe { RtlNtStatusToDosError(status) } as i32)
}

struct OpenAt {
    access: u32,
    share: u32,
    disposition: u32,
    options: u32,
}

/// `NtCreateFile` of `name` (UTF-16, one name, or empty for the folder
/// itself) relative to the open folder `dir`. The handle is one for
/// synchronous use, like those of `CreateFileW`.
/// `dir` is a file for the name of a stream of it.
fn nt_open(dir: &File, name: &[u16], how: &OpenAt) -> io::Result<File> {
    nt_open_with(dir, name, how, 0).map_err(nt_error)
}

/// `nt_open` with more object attributes (`OBJ_DONT_REPARSE`), and with
/// the native status for an error.
fn nt_open_with(dir: &File, name: &[u16], how: &OpenAt, more: u32) -> std::result::Result<File, NTSTATUS> {
    // SAFETY: the handle is open for as long as `dir` is borrowed.
    unsafe { nt_open_from(dir.as_raw_handle() as HANDLE, name, how, more) }
}

/// `nt_open_with` from a raw handle; a null handle for a name that is
/// whole (a name of the object namespace, `\??\C:\dir`).
///
/// # Safety
/// `root` must be null or an open handle of a folder or a file.
unsafe fn nt_open_from(root: HANDLE, name: &[u16], how: &OpenAt, more: u32) -> std::result::Result<File, NTSTATUS> {
    // SAFETY: as the caller says.
    unsafe { nt_open_as(root, name, how, more, None) }
}

/// `nt_open_from` for a file that may be created: `rights` is the security
/// descriptor it gets then (`rights::owner_only`), None: what its folder
/// hands down.
///
/// # Safety
/// As `nt_open_from`.
unsafe fn nt_open_as(root: HANDLE, name: &[u16], how: &OpenAt, more: u32, rights: Option<&[u32]>) -> std::result::Result<File, NTSTATUS> {
    if name.len() > 32_000 {
        // more than a counted string holds (ERROR_FILENAME_EXCED_RANGE)
        return Err(windows_sys::Win32::Foundation::STATUS_NAME_TOO_LONG);
    }
    let bytes = (name.len() * 2) as u16;
    let text = UNICODE_STRING { Length: bytes, MaximumLength: bytes, Buffer: name.as_ptr().cast_mut() };
    let attrs = OBJECT_ATTRIBUTES {
        Length: std::mem::size_of::<OBJECT_ATTRIBUTES>() as u32,
        RootDirectory: root,
        ObjectName: &text,
        // names compare as they do for every Win32 call
        Attributes: OBJ_CASE_INSENSITIVE | more,
        SecurityDescriptor: rights.map_or(std::ptr::null(), |r| r.as_ptr().cast()),
        SecurityQualityOfService: std::ptr::null(),
    };
    let mut handle: HANDLE = std::ptr::null_mut();
    let mut status = IO_STATUS_BLOCK::default();
    // SAFETY: `attrs` and the string it points to live across the call and
    // describe `name` with its true length (the string is only read), and
    // the descriptor, when there is one, is whole and self-relative; the
    // root handle is null or open (the caller says so); `handle` and
    // `status` are valid outputs; no allocation size and no extended
    // attributes are passed.
    let rc = unsafe {
        NtCreateFile(
            &mut handle,
            how.access | SYNCHRONIZE,
            &attrs,
            &mut status,
            std::ptr::null(),
            FILE_ATTRIBUTE_NORMAL,
            how.share,
            how.disposition,
            how.options | FILE_SYNCHRONOUS_IO_NONALERT,
            std::ptr::null(),
            0,
        )
    };
    if rc < 0 {
        return Err(rc);
    }
    // SAFETY: the call succeeded, so `handle` is an open file handle that
    // belongs to nobody else.
    let file = unsafe { File::from_raw_handle(handle as _) };
    #[cfg(test)]
    OpenWatch::note(&file);
    Ok(file)
}

/// A test's count of the opens in and below one folder, on every thread of
/// the process: those by a name below an open folder and by a whole name
/// (`nt_open_from`), which are all the engine makes on a way it goes.
#[cfg(test)]
pub struct OpenWatch(usize);

/// The folders that are watched, in lower case, with their counts.
#[cfg(test)]
static WATCHED: std::sync::Mutex<Vec<(String, usize)>> = std::sync::Mutex::new(Vec::new());

#[cfg(test)]
impl OpenWatch {
    pub fn new(folder: &Path) -> OpenWatch {
        let path = final_path(&open_dir_follow(folder).expect("the folder is there")).expect("it has a path");
        let mut all = WATCHED.lock().unwrap_or_else(|p| p.into_inner());
        all.push((path.to_string_lossy().to_lowercase(), 0));
        OpenWatch(all.len() - 1)
    }

    pub fn count(&self) -> usize {
        WATCHED.lock().unwrap_or_else(|p| p.into_inner())[self.0].1
    }

    fn note(file: &File) {
        // (asked without the lock, and only while a test watches)
        if WATCHED.lock().unwrap_or_else(|p| p.into_inner()).iter().all(|(folder, _)| folder.is_empty()) {
            return;
        }
        let Ok(path) = final_path(file) else { return };
        let path = path.to_string_lossy().to_lowercase();
        for (folder, count) in WATCHED.lock().unwrap_or_else(|p| p.into_inner()).iter_mut() {
            let below = path.strip_prefix(folder.as_str()).filter(|_| !folder.is_empty());
            *count += usize::from(below.is_some_and(|rest| rest.is_empty() || rest.starts_with('\\')));
        }
    }
}

#[cfg(test)]
impl Drop for OpenWatch {
    fn drop(&mut self) {
        WATCHED.lock().unwrap_or_else(|p| p.into_inner())[self.0].0.clear();
    }
}

const AS_ITSELF: u32 = NT_OPEN_REPARSE_POINT | FILE_OPEN_FOR_BACKUP_INTENT;

/// What `open_below` opens an entry for.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Want {
    /// Its facts, and the text of a link.
    Facts,
    /// The names in a folder.
    Names,
    /// The bytes of a file.
    Bytes,
    /// To write into a file that is there.
    Write,
    /// To change its times and attributes.
    Attrs,
    /// Whose it is (`owner_sid`).
    Owner,
}

/// Opens the entry `names` (names joined by backslashes, none of them `.`
/// or `..`; empty for the folder itself) below the open folder `dir`, as
/// itself, and only when no name on the way is a link: the open is made
/// with `OBJ_DONT_REPARSE` (Microsoft Learn, "OBJECT_ATTRIBUTES structure
/// (wdm.h)": "If this flag is set, no reparse points will be followed when
/// parsing the name of the associated object. If any reparses are
/// encountered the attempt will fail and return an
/// STATUS_REPARSE_POINT_ENCOUNTERED result"; Windows 10 version 1607 and
/// later). A link on the way is then ERROR_REPARSE_POINT_ENCOUNTERED
/// (4395), in one call, with no window between a look and the open. The
/// last name is opened as itself (`FILE_OPEN_REPARSE_POINT`): a link there
/// is the link, seen through the handle. A folder that is a reparse point
/// of another kind (a cloud placeholder) is passed through by the file
/// system itself and is no error.
///
/// The page of `NtCreateFile` itself names only `OBJ_CASE_INSENSITIVE`
/// among the attributes of the name; that the flag is taken for an open
/// below a folder from a program is what the test
/// `an_open_below_a_folder_follows_nothing` shows on the system it runs on.
///
/// The second value is false when the system does not take the flag for
/// this open: the open with it is `STATUS_INVALID_PARAMETER` and the same
/// open without it succeeds (`with_or_without`). The system then followed
/// the links on the way, and the caller's own look at every name before
/// (`local/follow.rs`) is all there is: so this is the open for names of
/// which all but the last were looked at, and `open_below_strict` the one
/// for names that were not. Every open asks anew: nothing is
/// remembered for the process, so one odd answer of one file system
/// changes no other open.
pub fn open_below(dir: &File, names: &[u16], want: Want) -> io::Result<(File, bool)> {
    let how = how_to_open(want);
    with_or_without(&mut |more| {
        #[cfg(test)]
        if let Some(refused) = FlagUnknown::meets(names, more) {
            return Err(refused);
        }
        nt_open_with(dir, names, &how, more)
    })
    .map_err(nt_error)
}

/// `open_below` where the flag holds, and no open at all where it does
/// not (None): for names that nobody looked at one by one. An open
/// without the flag would follow whatever those names are.
pub fn open_below_strict(dir: &File, names: &[u16], want: Want) -> io::Result<Option<File>> {
    #[cfg(test)]
    if FlagUnknown::held().is_some() {
        return Ok(None);
    }
    whole_or_none(nt_open_with(dir, names, &how_to_open(want), OBJ_DONT_REPARSE))
}

/// `open(OBJ_DONT_REPARSE)`, and `open(0)` when the system refuses the
/// flag as a parameter it does not know. The second value says whether the
/// flag was in force. An open that fails without the flag too has failed
/// for what it is, and that is its error.
fn with_or_without(open: &mut dyn FnMut(u32) -> std::result::Result<File, NTSTATUS>) -> std::result::Result<(File, bool), NTSTATUS> {
    match open(OBJ_DONT_REPARSE) {
        Err(STATUS_INVALID_PARAMETER) => open(0).map(|file| (file, false)),
        opened => opened.map(|file| (file, true)),
    }
}

/// Does an open below the open folder `dir` take `OBJ_DONT_REPARSE`? Asked
/// of the folder itself, which is open already. A caller that wants to
/// pass a name it could not look at needs to know: with the flag in force
/// the next open fails when that name was a link.
pub fn follows_nothing_below(dir: &File) -> bool {
    #[cfg(test)]
    if FlagUnknown::held() == Some(true) {
        return false;
    }
    let facts = OpenAt { access: FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF };
    !matches!(nt_open_with(dir, &[], &facts, OBJ_DONT_REPARSE), Err(STATUS_INVALID_PARAMETER))
}

fn how_to_open(want: Want) -> OpenAt {
    OpenAt {
        access: match want {
            Want::Facts => FILE_READ_ATTRIBUTES,
            Want::Names => FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES,
            Want::Bytes => FILE_GENERIC_READ,
            Want::Write => FILE_GENERIC_WRITE | FILE_READ_ATTRIBUTES,
            Want::Attrs => FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES,
            Want::Owner => READ_CONTROL | FILE_READ_ATTRIBUTES,
        },
        share: SHARE_ALL,
        disposition: FILE_OPEN,
        options: AS_ITSELF,
    }
}

/// `open_below` for a whole path (the `\\?\` form, without `.` and `..`),
/// with no folder opened first: one open by the name the path has in the
/// object namespace (`\??\C:\dir\name`), with `OBJ_DONT_REPARSE`. The
/// drive, the volume or the share is found by its name, as an open of that
/// root by name finds it; below it no name on the way is followed, and the
/// last name is opened as itself. A link on the way is error 4395.
///
/// None when the system does not take the flag for this open
/// (`STATUS_INVALID_PARAMETER`), or the path has another form: the caller
/// then opens the root and goes on from it. The same when the call fails
/// with 4395 for another reason than a link in a folder: a drive letter is
/// itself a link in the object namespace, and nothing that is documented
/// says that the flag lets it pass. It does on the system the test
/// `an_open_of_a_whole_path_follows_nothing` runs on (Windows 11); a
/// caller that goes on name by name after 4395, from the root it opens by
/// its name, is right on a system where it does not.
pub fn open_whole(path: &[u16], want: Want) -> io::Result<Option<File>> {
    const FORM: [u16; 4] = [b'\\' as u16, b'\\' as u16, b'?' as u16, b'\\' as u16];
    if path.len() <= FORM.len() || path[..FORM.len()] != FORM {
        return Ok(None);
    }
    #[cfg(test)]
    if FlagUnknown::held().is_some() {
        return Ok(None);
    }
    let mut name = path.to_vec();
    name[1] = b'?' as u16;
    // SAFETY: no root handle is passed.
    whole_or_none(unsafe { nt_open_from(std::ptr::null_mut(), &name, &how_to_open(want), OBJ_DONT_REPARSE) })
}

/// What `open_whole` and `open_below_strict` make of their open: None
/// when the system refused the flag as a parameter it does not know.
fn whole_or_none(opened: std::result::Result<File, NTSTATUS>) -> io::Result<Option<File>> {
    match opened {
        Err(STATUS_INVALID_PARAMETER) => Ok(None),
        opened => opened.map(Some).map_err(nt_error),
    }
}

/// A test's seam: for the thread that holds it the system does not take
/// `OBJ_DONT_REPARSE`, as a system or a file system that does not know the
/// flag would answer. An open below a folder is then made without the flag
/// (the system follows the links on the way) and says so, and its names
/// are written down here. `asked_too`: the question whether the flag holds
/// below a folder (`follows_nothing_below`) is answered "no" as well;
/// without it that question gets the true answer of the system, which is
/// "yes": the case of a root that says one thing while the open that
/// follows does another.
#[cfg(test)]
pub struct FlagUnknown(());

#[cfg(test)]
thread_local! {
    static FLAG_UNKNOWN: std::cell::RefCell<Option<(bool, Vec<String>)>> = const { std::cell::RefCell::new(None) };
}

#[cfg(test)]
impl FlagUnknown {
    pub fn new(asked_too: bool) -> FlagUnknown {
        FLAG_UNKNOWN.with(|seam| *seam.borrow_mut() = Some((asked_too, Vec::new())));
        FlagUnknown(())
    }

    /// The names of the opens that were made without the flag, each as the
    /// open got them (below its root), in lower case.
    pub fn opened(&self) -> Vec<String> {
        FLAG_UNKNOWN.with(|seam| seam.borrow().as_ref().map(|(_, opened)| opened.clone()).unwrap_or_default())
    }

    /// Is the seam held on this thread, and with `asked_too`?
    fn held() -> Option<bool> {
        FLAG_UNKNOWN.with(|seam| seam.borrow().as_ref().map(|(asked_too, _)| *asked_too))
    }

    /// What the seam makes of one open of `names`: the refusal of the
    /// flag, or nothing (the open is made, and written down).
    fn meets(names: &[u16], more: u32) -> Option<NTSTATUS> {
        FLAG_UNKNOWN.with(|seam| {
            let mut seam = seam.borrow_mut();
            let (_, opened) = seam.as_mut()?;
            if more & OBJ_DONT_REPARSE != 0 {
                return Some(STATUS_INVALID_PARAMETER);
            }
            opened.push(String::from_utf16_lossy(names).to_lowercase());
            None
        })
    }
}

#[cfg(test)]
impl Drop for FlagUnknown {
    fn drop(&mut self) {
        FLAG_UNKNOWN.with(|seam| *seam.borrow_mut() = None);
    }
}

/// The root of a path (a drive, a volume, a share) by its name, to open
/// names below it (`open_below`): opened for its attributes only, so that
/// a root the user may pass but not list serves too.
pub fn open_root(path: &Path) -> io::Result<File> {
    use std::os::windows::fs::OpenOptionsExt;
    OpenOptions::new().access_mode(FILE_READ_ATTRIBUTES | SYNCHRONIZE).share_mode(SHARE_ALL).custom_flags(FILE_FLAG_BACKUP_SEMANTICS).open(path)
}

/// What the link behind the open handle holds; the handle is the link
/// itself (`open_below`).
pub fn read_link_handle(file: &File) -> io::Result<LinkText> {
    read_reparse(file)
}

/// What a drive letter stands for (`drive_map`).
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum DriveMap {
    /// A device of this machine, or no drive at all.
    Local,
    /// A place a network provider serves; the server's name in lower case
    /// where the mapping tells it.
    Network(Option<String>),
}

/// Reads what the drive letter is mapped to, from the system's table of
/// device names and from nothing else (`QueryDosDeviceW`; Microsoft Learn,
/// "QueryDosDeviceW function (fileapi.h)": "Retrieves information about
/// MS-DOS device names. The function can obtain the current mapping for a
/// particular MS-DOS device name"; "Defining an MS DOS Device Name": the
/// names are "stored as junctions in the object namespace"). The drive is
/// not opened and no path on it is looked up, which is what makes the
/// answer safe for a drive whose server is away or is not to be asked.
///
/// A letter a network provider serves is mapped to that provider's device
/// with a `;` part: `\Device\LanmanRedirector\;Z:<logon id>\<server>\<share>`
/// (the same form with `\Device\Mup`, the WebDAV redirector and those of
/// other vendors). That form is in no reference page; it is what the
/// system shows (posts on Microsoft Q&A quote it), so the rule here is
/// the other way round: an allow list. A letter is on this machine only
/// when its mapping is one of the forms known to be a device of this
/// machine (`LOCAL_DEVICES`: a disk volume, a CD drive, a floppy, a RAM
/// disk, an ImDisk, VeraCrypt or TrueCrypt volume), or a mapping to
/// another letter (`subst`: `\??\C:\dir`) that is on this machine by the
/// same rule. Every other mapping, and one that cannot be read, is not on
/// this machine: nothing is asked of the drive, it is listed without
/// label and sizes, and a link to it is not followed. The server's name is
/// told where the mapping has one (the `;` form, `\??\UNC\..`).
///
/// What the allow list costs: a local device of a kind that is not in it
/// (a driver of another vendor) has no label and no free space in the
/// list of drives until the user enters it, and a link to it is asked
/// about before it is followed. The other way round, a server's drive
/// taken for a local one would be asked without a word.
///
/// A letter that has no mapping is no drive: nothing is there to ask.
pub fn drive_map(letter: char) -> DriveMap {
    drive_map_with(letter, 0, &read_mapping)
}

/// What the system says of a letter's mapping.
enum Mapping {
    /// The letter is no drive.
    None,
    /// The mapping cannot be read.
    Unreadable,
    Text(String),
}

/// The devices of this machine a drive letter can be mapped to, in lower
/// case, each with what may follow the name: digits, one letter or digit,
/// or anything.
const LOCAL_DEVICES: [(&str, char); 7] = [
    ("\\device\\harddiskvolume", '9'),
    ("\\device\\cdrom", '9'),
    ("\\device\\floppy", '9'),
    ("\\device\\imdisk", '9'),
    ("\\device\\veracryptvolume", 'x'),
    ("\\device\\truecryptvolume", 'x'),
    ("\\device\\ramdisk", '*'),
];

/// `drive_map` with the reading of a mapping given by the caller (a test's
/// seam). `depth`: how many letters led here.
fn drive_map_with(letter: char, depth: u32, read: &dyn Fn(char) -> Mapping) -> DriveMap {
    if !letter.is_ascii_alphabetic() || depth > 4 {
        return DriveMap::Network(None);
    }
    let target = match read(letter.to_ascii_uppercase()) {
        Mapping::None => return DriveMap::Local,
        Mapping::Unreadable => return DriveMap::Network(None),
        Mapping::Text(target) => target,
    };
    let low = target.to_lowercase();
    let server_at = |rest: &str| rest.split('\\').find(|part| !part.is_empty()).map(str::to_string);
    for (device, more) in LOCAL_DEVICES {
        let Some(rest) = low.strip_prefix(device) else { continue };
        let fits = match more {
            '9' => !rest.is_empty() && rest.bytes().all(|c| c.is_ascii_digit()),
            'x' => rest.len() == 1 && rest.bytes().all(|c| c.is_ascii_alphanumeric()),
            _ => !rest.contains('\\') && !rest.contains(';'),
        };
        if fits {
            return DriveMap::Local;
        }
    }
    if let Some(rest) = low.strip_prefix("\\??\\unc\\") {
        return DriveMap::Network(server_at(rest));
    }
    if let Some(rest) = low.strip_prefix("\\??\\") {
        // another letter (`subst`): what that letter is
        let mut chars = rest.chars();
        return match (chars.next(), chars.next(), chars.next()) {
            (Some(other), Some(':'), None | Some('\\')) => drive_map_with(other, depth + 1, read),
            _ => DriveMap::Network(None),
        };
    }
    if let Some(at) = low.find("\\;") {
        // `;Z:<logon id>\server\share`, or `;<provider>\;Z:..` first
        let mut rest = &low[at + 2..];
        while let Some(next) = rest.find("\\;") {
            rest = &rest[next + 2..];
        }
        return DriveMap::Network(rest.find('\\').and_then(|slash| server_at(&rest[slash..])));
    }
    DriveMap::Network(None)
}


/// The mapping of a drive letter, read with `QueryDosDeviceW`.
fn read_mapping(letter: char) -> Mapping {
    let name: Vec<u16> = format!("{letter}:").encode_utf16().chain(Some(0)).collect();
    let mut buf = vec![0u16; 1024];
    let got = loop {
        // SAFETY: `name` is NUL-terminated and lives across the call; the
        // buffer is passed with its true length in characters.
        let n = unsafe { QueryDosDeviceW(name.as_ptr(), buf.as_mut_ptr(), buf.len() as u32) } as usize;
        if n != 0 {
            break n.min(buf.len());
        }
        match last_error().raw_os_error() {
            // ERROR_INSUFFICIENT_BUFFER
            Some(122) if buf.len() < (1 << 16) => buf.resize(buf.len() * 4, 0),
            // no such letter
            Some(2) => return Mapping::None,
            _ => return Mapping::Unreadable,
        }
    };
    // the first of the strings is the mapping in force
    let end = buf[..got].iter().position(|&c| c == 0).unwrap_or(got);
    Mapping::Text(String::from_utf16_lossy(&buf[..end]))
}

/// Opens the folder `path` (a `verbatim` path) to work inside it, through a
/// link at its last name too: for the folder a user named. ERROR_DIRECTORY
/// for what is no folder.
#[cfg(test)]
pub fn open_dir_follow(path: &Path) -> io::Result<File> {
    use std::os::windows::fs::OpenOptionsExt;
    let dir = OpenOptions::new()
        .access_mode(FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS)
        .open(path)?;
    if file_info(&dir)?.attrs & ATTR_DIRECTORY == 0 {
        return Err(io::Error::from_raw_os_error(267)); // ERROR_DIRECTORY
    }
    Ok(dir)
}

/// Opens the folder `name` of the open folder `dir`. A reparse point at the
/// name (a symbolic link, a junction) is opened as itself, seen through the
/// handle and refused with ERROR_DIRECTORY, like anything that is no folder.
pub fn open_dir_at(dir: &File, name: &Text) -> io::Result<File> {
    let w = one_name(name)?;
    let options = FILE_DIRECTORY_FILE | FILE_OPEN_FOR_BACKUP_INTENT | NT_OPEN_REPARSE_POINT;
    let open = nt_open(
        dir,
        &w,
        &OpenAt { access: FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options },
    )?;
    let info = file_info(&open)?;
    if info.attrs & ATTR_DIRECTORY == 0 || is_name_surrogate(info.attrs, info.reparse_tag) {
        return Err(io::Error::from_raw_os_error(267));
    }
    Ok(open)
}

/// The facts of the entry `name` of the open folder `dir`; with `follow`,
/// of what a link points to.
pub fn stat_at(dir: &File, name: &Text, follow: bool) -> io::Result<HandleInfo> {
    let w = one_name(name)?;
    let options = FILE_OPEN_FOR_BACKUP_INTENT | if follow { 0 } else { NT_OPEN_REPARSE_POINT };
    let open =
        nt_open(dir, &w, &OpenAt { access: FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options })?;
    file_info(&open)
}

/// Is the open handle a file on a disk (and no pipe, console or device)?
pub fn is_disk_file(file: &File) -> bool {
    // SAFETY: the handle is open for as long as `file` is borrowed.
    unsafe { GetFileType(file.as_raw_handle() as HANDLE) == FILE_TYPE_DISK }
}

/// Opens the file `name` of the open folder `dir` to read it start to end.
/// A folder is ERROR_DIRECTORY_NOT_SUPPORTED. A link at the name is opened
/// as itself; the caller looks at the handle and refuses it. Nobody is kept
/// from doing anything with the file.
pub fn open_read_at(dir: &File, name: &Text) -> io::Result<File> {
    let w = one_name(name)?;
    let options = FILE_NON_DIRECTORY_FILE | FILE_SEQUENTIAL_ONLY | NT_OPEN_REPARSE_POINT;
    nt_open(dir, &w, &OpenAt { access: FILE_GENERIC_READ, share: SHARE_ALL, disposition: FILE_OPEN, options })
}

/// Opens the existing file `name` of the open folder `dir` to write into
/// it (an append). A link there is opened as itself, seen through the
/// handle and refused with ERROR_CANT_ACCESS_FILE (1920). A folder is
/// ERROR_DIRECTORY_NOT_SUPPORTED.
pub fn open_write_at(dir: &File, name: &Text) -> io::Result<File> {
    let w = one_name(name)?;
    let file = nt_open(
        dir,
        &w,
        &OpenAt {
            access: FILE_GENERIC_WRITE | FILE_READ_ATTRIBUTES,
            share: SHARE_ALL,
            disposition: FILE_OPEN,
            options: FILE_NON_DIRECTORY_FILE | NT_OPEN_REPARSE_POINT,
        },
    )?;
    let info = file_info(&file)?;
    if is_name_surrogate(info.attrs, info.reparse_tag) {
        return Err(io::Error::from_raw_os_error(1920));
    }
    Ok(file)
}

/// Opens the entry `name` of the open folder `dir` itself, a link too, to give
/// it another name or to delete it. While it is open nobody else writes to it,
/// renames it or deletes it (only reading is shared), and it is not opened
/// while somebody can: ERROR_SHARING_VIOLATION. With `rights` the handle can
/// also be asked for the rights of the entry.
pub fn hold_at(dir: &File, name: &Text, rights: bool) -> io::Result<File> {
    let w = one_name(name)?;
    nt_open(
        dir,
        &w,
        &OpenAt {
            access: DELETE | FILE_READ_ATTRIBUTES | if rights { READ_CONTROL } else { 0 },
            share: FILE_SHARE_READ,
            disposition: FILE_OPEN,
            options: AS_ITSELF,
        },
    )
}

/// The stream of a file that says it came from the internet (Microsoft
/// Learn, "[MS-FSCC]", 5.6.1 "Zone.Identifier Stream Name"). The names in
/// the engine's own calls never have a colon (`one_name`); this one is
/// written here and is no text of anybody.
const ZONE: &str = ":Zone.Identifier";
/// It has a few lines. A longer one is not carried as it is.
const ZONE_MAX: usize = 4096;
/// The flag of a file system that has streams (Microsoft Learn,
/// "GetVolumeInformationByHandleW", FILE_NAMED_STREAMS).
const NAMED_STREAMS: u32 = 0x0004_0000;

/// Does the file system the file is on say that it has no streams? False
/// also when it does not answer.
pub fn has_no_streams(file: &File) -> bool {
    volume_flags(file).is_some_and(|flags| flags & NAMED_STREAMS == 0)
}

/// The mark for a stream that is there and cannot be carried as it is: from
/// the internet, or from a place that is not trusted when the first bytes,
/// `head`, say so. The bytes are looked through and not read as lines.
fn short_mark(head: &[u8]) -> Vec<u8> {
    let head = &head[..head.len().min(ZONE_MAX)];
    let zone = if head.windows(8).any(|w| w.eq_ignore_ascii_case(b"ZoneId=4")) { 4 } else { 3 };
    format!("[ZoneTransfer]\r\nZoneId={zone}\r\n").into_bytes()
}

/// What the stream `Zone.Identifier` of the open file holds. None only when
/// the file has none or the file system has no streams. For one that cannot
/// be read (another program holds it, a right is missing) or is longer than
/// `ZONE_MAX` it is `short_mark`: a file that may be marked is not taken for
/// one that is not. The name is looked up relative to the file's handle, so
/// it is the stream of this very file.
pub fn read_zone(file: &File) -> Option<Vec<u8>> {
    use std::io::Read;
    let name: Vec<u16> = ZONE.encode_utf16().collect();
    let how = OpenAt { access: FILE_GENERIC_READ, share: SHARE_ALL, disposition: FILE_OPEN, options: FILE_NON_DIRECTORY_FILE };
    let stream = match nt_open(file, &name, &how) {
        Ok(stream) => stream,
        // ERROR_FILE_NOT_FOUND: the file has no such stream
        Err(e) if e.raw_os_error() == Some(2) || has_no_streams(file) => return None,
        Err(_) => return Some(short_mark(b"")),
    };
    let mut data = Vec::new();
    match stream.take(ZONE_MAX as u64 + 1).read_to_end(&mut data) {
        Ok(_) if data.len() <= ZONE_MAX => Some(data),
        // too long, or an error behind the bytes that are here
        _ => Some(short_mark(&data)),
    }
}

/// Folders in which a test lets nobody write such a stream.
#[cfg(test)]
pub static NO_ZONE: std::sync::Mutex<Vec<PathBuf>> = std::sync::Mutex::new(Vec::new());

/// Gives the open file that stream. The time of the file changes.
pub fn write_zone(file: &File, data: &[u8]) -> io::Result<()> {
    use std::io::Write;
    #[cfg(test)]
    if let Ok(path) = final_path(file) {
        if NO_ZONE.lock().unwrap_or_else(|p| p.into_inner()).iter().any(|folder| path.starts_with(folder)) {
            return Err(io::Error::from_raw_os_error(5));
        }
    }
    let name: Vec<u16> = ZONE.encode_utf16().collect();
    let how = OpenAt { access: FILE_GENERIC_WRITE, share: SHARE_ALL, disposition: FILE_OVERWRITE_IF, options: FILE_NON_DIRECTORY_FILE };
    nt_open(file, &name, &how)?.write_all(data)
}

/// Creates the file `name` in the open folder `dir` for writing, and only
/// creates: `FILE_CREATE` fails when the name is there. A name that is a
/// reparse point (a symbolic link, a junction) is by default resolved
/// first: a link that points nowhere would have its target created. The
/// option to open the reparse point stops that: the name itself is looked
/// at, it exists, and the call fails. (The tests of `local.rs` plant a
/// link, a link to nothing and a junction.)
///
/// The handle can write, set attributes and times, rename and delete the
/// file (`rename_handle_in`, `delete_handle`). Others may read the file
/// while it is open, and nobody else can write, rename or delete it: until
/// the handle is closed the name stays this file. The file gets the access
/// rights its folder hands down, like any new file; with `alone` it is for
/// its owner and nobody else. The handle can read and set these rights
/// (`sys::rights`); without `alone` it is one that cannot where a server
/// gives no such handle.
pub fn create_private_at(dir: &File, name: &Text, alone: bool) -> io::Result<File> {
    let w = one_name(name)?;
    let rights = alone.then(super::rights::owner_only);
    let create = |more: u32| {
        let how = OpenAt {
            access: FILE_GENERIC_WRITE | DELETE | FILE_READ_ATTRIBUTES | more,
            share: FILE_SHARE_READ,
            disposition: FILE_CREATE,
            options: FILE_NON_DIRECTORY_FILE | NT_OPEN_REPARSE_POINT,
        };
        // SAFETY: the handle is open for as long as `dir` is borrowed.
        unsafe { nt_open_as(dir.as_raw_handle() as HANDLE, &w, &how, 0, rights.as_deref()) }.map_err(nt_error)
    };
    if alone {
        return create(READ_CONTROL | WRITE_DAC | WRITE_OWNER);
    }
    match create(READ_CONTROL | WRITE_DAC) {
        // ERROR_ACCESS_DENIED
        Err(e) if e.raw_os_error() == Some(5) => create(0),
        made => made,
    }
}

/// Makes the folder `name` in the open folder `dir`.
pub fn mkdir_at(dir: &File, name: &Text) -> io::Result<()> {
    let w = one_name(name)?;
    nt_open(
        dir,
        &w,
        &OpenAt {
            access: FILE_LIST_DIRECTORY,
            share: SHARE_ALL,
            disposition: FILE_CREATE,
            options: FILE_DIRECTORY_FILE | NT_OPEN_REPARSE_POINT,
        },
    )
    .map(drop)
}

/// Opens the entry `name` of the open folder `dir` itself, a link too, to
/// change its attributes and times (see `open_for_attributes`).
pub fn open_attrs_at(dir: &File, name: &Text) -> io::Result<File> {
    let w = one_name(name)?;
    let options = FILE_OPEN_FOR_BACKUP_INTENT | NT_OPEN_REPARSE_POINT;
    nt_open(
        dir,
        &w,
        &OpenAt { access: FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options },
    )
}

/// Opens the entry `name` of the open folder `dir` itself, a link too, to ask
/// what it is and where it is by now (`file_info`, `final_path`). Nobody is
/// kept from doing anything with it while the handle is open.
pub fn watch_at(dir: &File, name: &Text) -> io::Result<File> {
    let w = one_name(name)?;
    let options = FILE_OPEN_FOR_BACKUP_INTENT | NT_OPEN_REPARSE_POINT;
    nt_open(dir, &w, &OpenAt { access: FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options })
}

/// A second handle of the open folder `dir` itself that can change its
/// attributes and times (an empty name relative to a handle opens the same
/// file again).
pub fn reopen_for_attributes(dir: &File) -> io::Result<File> {
    nt_open(
        dir,
        &[],
        &OpenAt {
            access: FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES,
            share: SHARE_ALL,
            disposition: FILE_OPEN,
            options: FILE_OPEN_FOR_BACKUP_INTENT,
        },
    )
}

/// Deletes the file behind the handle now: the name is gone at once, also
/// while somebody has the file open, and a read-only file goes too
/// (FILE_DISPOSITION_INFO_EX, Windows 10 1709 and later). Elsewhere the
/// older call, after the read-only bit was cleared through `again`.
fn delete_now(file: &File, again: impl FnOnce() -> io::Result<File>) -> io::Result<()> {
    let info = FILE_DISPOSITION_INFO_EX {
        Flags: FILE_DISPOSITION_FLAG_DELETE
            | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS
            | FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE,
    };
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // buffer is a FILE_DISPOSITION_INFO_EX of the size passed.
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle() as HANDLE,
            FileDispositionInfoEx,
            (&info as *const FILE_DISPOSITION_INFO_EX).cast(),
            std::mem::size_of::<FILE_DISPOSITION_INFO_EX>() as u32,
        )
    };
    if ok != 0 {
        return Ok(());
    }
    let e = last_error();
    // INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER, CALL_NOT_IMPLEMENTED
    if !matches!(e.raw_os_error(), Some(1 | 50 | 87 | 120)) {
        return Err(e);
    }
    if let Ok(attrs) = again() {
        let _ = set_handle_attributes(&attrs, 0);
    }
    delete_handle(file)
}

/// Removes the entry `name` of the open folder `dir`. With `folder` an
/// empty folder that is no link (anything else is ERROR_DIRECTORY); without
/// it a file or a link of any kind, the link itself and never what it
/// points to (a real folder is ERROR_DIRECTORY_NOT_SUPPORTED). What is
/// removed is what was opened: the look and the removal use one handle.
pub fn remove_at(dir: &File, name: &Text, folder: bool) -> io::Result<()> {
    remove_at_if(dir, name, folder, None).map(drop)
}

/// `remove_at`, with a condition: the entry is removed only when `only`
/// says yes to its facts. False: it said no, and the entry stays. The facts
/// are read from the handle the entry is removed through, so no other entry
/// can take the name between the look and the removal.
pub fn remove_at_if(dir: &File, name: &Text, folder: bool, only: Option<&dyn Fn(&HandleInfo) -> bool>) -> io::Result<bool> {
    let w = one_name(name)?;
    let file = nt_open(
        dir,
        &w,
        &OpenAt { access: DELETE | FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF },
    )?;
    let info = file_info(&file)?;
    let is_dir = info.attrs & ATTR_DIRECTORY != 0;
    let is_link = is_name_surrogate(info.attrs, info.reparse_tag);
    if folder && (!is_dir || is_link) {
        return Err(io::Error::from_raw_os_error(267));
    }
    if !folder && is_dir && !is_link {
        return Err(io::Error::from_raw_os_error(336));
    }
    if only.is_some_and(|only| !only(&info)) {
        return Ok(false);
    }
    delete_now(&file, || {
        nt_open(
            dir,
            &w,
            &OpenAt { access: FILE_WRITE_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF },
        )
    })?;
    Ok(true)
}

/// Gives the entry `name` of the open folder `dir` the name `to_name` in
/// the open folder `to` (see `rename_handle_in`): the entry itself, a link as
/// a link. Across volumes ERROR_NOT_SAME_DEVICE.
pub fn rename_at(dir: &File, name: &Text, to: &File, to_name: &Text, replace: bool) -> io::Result<()> {
    let w = one_name(name)?;
    let file = nt_open(
        dir,
        &w,
        &OpenAt { access: DELETE | FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF },
    )?;
    rename_handle_in(&file, to, to_name, replace)
}

/// The path of the open file as the system knows it now, in the `\\?\`
/// form (`GetFinalPathNameByHandleW`).
pub fn final_path(file: &File) -> io::Result<PathBuf> {
    let mut buf = vec![0u16; 512];
    loop {
        // SAFETY: the handle is open for as long as `file` is borrowed; the
        // buffer is passed with its true length.
        let n = unsafe {
            GetFinalPathNameByHandleW(
                file.as_raw_handle() as HANDLE,
                buf.as_mut_ptr(),
                buf.len() as u32,
                FILE_NAME_NORMALIZED | VOLUME_NAME_DOS,
            )
        } as usize;
        if n == 0 {
            return Err(last_error());
        }
        if n < buf.len() {
            return Ok(PathBuf::from(OsString::from_wide(&buf[..n])));
        }
        if n > (1 << 16) {
            return Err(io::Error::from_raw_os_error(206));
        }
        buf.resize(n + 1, 0);
    }
}

// ---------------------------------------------------------------------------
// links
// ---------------------------------------------------------------------------

const REPARSE_BUFFER_MAX: usize = 16 * 1024; // MAXIMUM_REPARSE_DATA_BUFFER_SIZE

/// The local time of a moment (seconds since 1970, UTC), by the rules for
/// daylight saving of that year: year, month, day, hour, minute, second.
pub fn local_time(secs: i64) -> Option<(i32, u32, u32, u32, u32, u32)> {
    use windows_sys::Win32::Foundation::{FILETIME, SYSTEMTIME};
    use windows_sys::Win32::System::Time::{FileTimeToSystemTime, SystemTimeToTzSpecificLocalTimeEx};
    let ticks = u64::try_from(secs.checked_add(11_644_473_600)?.checked_mul(10_000_000)?).ok()?;
    let ft = FILETIME { dwLowDateTime: ticks as u32, dwHighDateTime: (ticks >> 32) as u32 };
    // SAFETY: a SYSTEMTIME is eight numbers, for which zero is a value.
    let (mut utc, mut local): (SYSTEMTIME, SYSTEMTIME) = unsafe { (std::mem::zeroed(), std::mem::zeroed()) };
    // SAFETY: the pointers are to locals of this call; no time zone (null)
    // means the one in effect.
    let ok = unsafe { FileTimeToSystemTime(&ft, &mut utc) != 0 && SystemTimeToTzSpecificLocalTimeEx(std::ptr::null(), &utc, &mut local) != 0 };
    ok.then(|| {
        let n = |v: u16| u32::from(v);
        (i32::from(local.wYear), n(local.wMonth), n(local.wDay), n(local.wHour), n(local.wMinute), n(local.wSecond))
    })
}

/// What a link holds.
#[derive(Clone, Debug)]
pub struct LinkText {
    /// The target as it is written in the link: a path (`C:\dir`,
    /// `\\server\share\dir`, `\\?\Volume{guid}\dir`) or, for a relative
    /// symbolic link, the text.
    pub text: Text,
    /// A junction (else a symbolic link).
    pub junction: bool,
    /// A symbolic link whose text starts at the folder the link is in, or
    /// (with a backslash first) at the root of its volume.
    pub relative: bool,
    /// A link of the Linux subsystem (made there, with a target that is a
    /// Linux path): `text` is that path. Windows does not follow such a
    /// link and nothing here goes through it.
    pub foreign: bool,
}

/// The error for a link of a kind whose text is not read here, or that
/// cannot be gone through (`unsupported`).
pub fn link_not_supported() -> io::Error {
    io::Error::new(io::ErrorKind::Unsupported, "a link of a kind that is not followed here")
}

/// The reparse tag of a symbolic link of the Linux subsystem
/// (IO_REPARSE_TAG_LX_SYMLINK; Microsoft Learn, "Reparse Tags", and
/// [MS-FSCC] 2.1.2.1). Its data is four bytes of a version and then the
/// target in UTF-8; that layout is in no reference page and is read here
/// as the subsystem writes it. Data of another shape is `unsupported`.
pub const TAG_LX_SYMLINK: u32 = 0xA000_001D;

/// Reads what the link behind the open handle holds (`FSCTL_GET_REPARSE_POINT`;
/// the layout is REPARSE_DATA_BUFFER, Microsoft Learn, ntifs.h).
fn read_reparse(file: &File) -> io::Result<LinkText> {
    let mut words = vec![0u64; REPARSE_BUFFER_MAX / 8];
    let mut got = 0u32;
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // output buffer is passed with its true length in bytes; there is no
    // input and no overlapped structure.
    let ok = unsafe {
        DeviceIoControl(
            file.as_raw_handle() as HANDLE,
            FSCTL_GET_REPARSE_POINT,
            std::ptr::null(),
            0,
            words.as_mut_ptr().cast(),
            REPARSE_BUFFER_MAX as u32,
            &mut got,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    let bytes: Vec<u8> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
    parse_reparse(&bytes[..(got as usize).min(bytes.len())])
}

/// What the reparse data `bytes` says, as the system gave it
/// (`read_reparse`).
fn parse_reparse(bytes: &[u8]) -> io::Result<LinkText> {
    let broken = || io::Error::from_raw_os_error(13); // ERROR_INVALID_DATA
    let u16_at = |at: usize| bytes.get(at..at + 2).map(|b| u16::from_le_bytes([b[0], b[1]]) as usize).ok_or_else(broken);
    let tag = bytes.get(0..4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]])).ok_or_else(broken)?;
    let (junction, base) = match tag {
        TAG_SYMLINK => (false, 20),
        TAG_JUNCTION => (true, 16),
        TAG_LX_SYMLINK => {
            let len = u16_at(4).map_err(|_| link_not_supported())?;
            let target = bytes.get(12..8 + len).filter(|t| !t.is_empty()).and_then(|t| std::str::from_utf8(t).ok());
            let Some(target) = target else { return Err(link_not_supported()) };
            return Ok(LinkText { text: Text::from(target), junction: false, relative: false, foreign: true });
        }
        // a link of a kind that is not known here (a name surrogate of
        // another driver), or no link at all
        _ if tag & 0x2000_0000 != 0 => return Err(link_not_supported()),
        _ => return Err(io::Error::from_raw_os_error(4390)), // ERROR_NOT_A_REPARSE_POINT
    };
    let (offset, len) = (u16_at(8)?, u16_at(10)?);
    let relative = !junction && bytes.get(16).is_some_and(|b| b & 1 != 0);
    let raw = bytes.get(base + offset..base + offset + len).ok_or_else(broken)?;
    let mut units: Vec<u16> = raw.chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]])).collect();
    if !relative {
        // the native form `\??\C:\dir` or `\??\UNC\server\share`
        let starts = |u: &[u16], s: &str| u.len() >= s.len() && u.iter().zip(s.encode_utf16()).all(|(&a, b)| a == b);
        if starts(&units, "\\??\\UNC\\") {
            units.splice(0..7, std::iter::once('\\' as u16));
        } else if starts(&units, "\\??\\") {
            if units.get(5) == Some(&(b':' as u16)) {
                units.drain(0..4);
            } else {
                // a volume without a letter, a device: without a prefix the
                // text would be that of a relative link
                units[1] = b'\\' as u16;
            }
        }
    }
    Ok(LinkText { text: Text::from_wide(&units), junction, relative, foreign: false })
}

/// What the link `name` of the open folder `dir` holds.
pub fn read_link_at(dir: &File, name: &Text) -> io::Result<LinkText> {
    let w = one_name(name)?;
    let open = nt_open(
        dir,
        &w,
        &OpenAt { access: FILE_READ_ATTRIBUTES, share: SHARE_ALL, disposition: FILE_OPEN, options: AS_ITSELF },
    )?;
    read_reparse(&open)
}

/// What the link `name` of the open folder `dir` holds, and what it is, both
/// through one handle. None: the entry is no link.
pub fn link_at(dir: &File, name: &Text) -> io::Result<Option<(HandleInfo, LinkText)>> {
    let open = watch_at(dir, name)?;
    let info = file_info(&open)?;
    if !is_name_surrogate(info.attrs, info.reparse_tag) {
        return Ok(None);
    }
    read_reparse(&open).map(|text| Some((info, text)))
}

/// What the link at `path` (a `verbatim` path) holds.
pub fn read_link(path: &Path) -> io::Result<LinkText> {
    use std::os::windows::fs::OpenOptionsExt;
    let open = OpenOptions::new()
        .access_mode(FILE_READ_ATTRIBUTES)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    read_reparse(&open)
}

/// Turns the empty folder behind the open handle into a junction to the
/// folder `target`, a normalised path on a local drive (`C:\dir`).
/// `FSCTL_SET_REPARSE_POINT` with a mount point buffer (REPARSE_DATA_BUFFER,
/// Microsoft Learn, ntifs.h): the substitute name is the native form
/// `\??\C:\dir`, the print name the plain path. Needs no privilege.
fn set_junction(folder: &File, target: &Text) -> io::Result<()> {
    let plain = target.to_wide();
    let drive = plain.len() >= 3 && plain[1] == ':' as u16 && plain[2] == '\\' as u16;
    if !drive || plain.contains(&0) {
        // a junction leads to a folder of a local volume, not to a share
        return Err(io::Error::from(io::ErrorKind::Unsupported));
    }
    let mut native: Vec<u16> = "\\??\\".encode_utf16().collect();
    native.extend_from_slice(&plain);
    set_mount_point(folder, &native, &plain)
}

/// The call of `set_junction`, with the two names as they are written into
/// the buffer: the substitute name `native` and the print name `plain`.
fn set_mount_point(folder: &File, native: &[u16], plain: &[u16]) -> io::Result<()> {
    let (native_bytes, plain_bytes) = (native.len() * 2, plain.len() * 2);
    let data = 8 + native_bytes + 2 + plain_bytes + 2;
    if 8 + data > REPARSE_BUFFER_MAX {
        return Err(io::Error::from_raw_os_error(206)); // ERROR_FILENAME_EXCED_RANGE
    }
    // tag (two words), data length, reserved, then the four offsets and lengths
    let mut buf: Vec<u16> = vec![
        (TAG_JUNCTION & 0xFFFF) as u16,
        (TAG_JUNCTION >> 16) as u16,
        data as u16,
        0,
        0,
        native_bytes as u16,
        (native_bytes + 2) as u16,
        plain_bytes as u16,
    ];
    buf.extend_from_slice(native);
    buf.push(0);
    buf.extend_from_slice(plain);
    buf.push(0);
    let mut got = 0u32;
    // SAFETY: the handle is open for as long as `folder` is borrowed; the
    // input buffer is passed with its true length in bytes and is only
    // read; there is no output and no overlapped structure.
    let ok = unsafe {
        DeviceIoControl(
            folder.as_raw_handle() as HANDLE,
            FSCTL_SET_REPARSE_POINT,
            buf.as_ptr().cast(),
            (buf.len() * 2) as u32,
            std::ptr::null_mut(),
            0,
            &mut got,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    Ok(())
}

/// A junction at `at` (a `verbatim` path) that points to the folder
/// `target` (a normalised path on a local drive). The folder `at` is
/// created, and removed again when it cannot be made a junction.
pub fn create_junction(target: &Text, at: &Path) -> io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    std::fs::create_dir(at)?;
    let made = OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES | DELETE)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(at)
        .and_then(|folder| set_junction(&folder, target).inspect_err(|_| drop(delete_handle(&folder))));
    if made.is_err() {
        let _ = std::fs::remove_dir(at);
    }
    made
}

/// Marks the folder `at` (a `verbatim` path) with a reparse point that is
/// no name for another place: `tag` is a tag without the name-surrogate
/// bit, set with the buffer for tags that are not Microsoft's
/// (REPARSE_GUID_DATA_BUFFER, Microsoft Learn: tag, data length, reserved,
/// a GUID, the data). For the tests of what the engine does with a folder
/// that is kept in a special way and is no link.
#[cfg(test)]
pub fn set_plain_reparse(at: &Path, tag: u32) -> io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    let folder = OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(at)?;
    let mut buf: Vec<u8> = Vec::with_capacity(28);
    buf.extend_from_slice(&tag.to_le_bytes());
    buf.extend_from_slice(&4u16.to_le_bytes());
    buf.extend_from_slice(&0u16.to_le_bytes());
    buf.extend_from_slice(&[0x5a; 16]);
    buf.extend_from_slice(b"test");
    let mut got = 0u32;
    // SAFETY: the handle is open for as long as `folder` lives; the input
    // buffer is passed with its true length and is only read; there is no
    // output and no overlapped structure.
    let ok = unsafe {
        DeviceIoControl(
            folder.as_raw_handle() as HANDLE,
            FSCTL_SET_REPARSE_POINT,
            buf.as_ptr().cast(),
            buf.len() as u32,
            std::ptr::null_mut(),
            0,
            &mut got,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    Ok(())
}

/// A junction at `at` whose substitute name is `native`, whatever that is:
/// the system does not look at the text when a junction is made, so a
/// test can make one that holds no text, a text that leads to a device, or
/// one that is too long to be a path. Needs no privilege.
#[cfg(test)]
pub fn create_raw_junction(native: &str, at: &Path) -> io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    std::fs::create_dir(at)?;
    let folder = OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES)
        .share_mode(SHARE_ALL)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(at)?;
    let native: Vec<u16> = native.encode_utf16().collect();
    set_mount_point(&folder, &native, &[])
}

/// A file at `at` that is a symbolic link of the Linux subsystem with the
/// target `target`, or with `data` as its whole reparse data when that is
/// given: what `ln -s` makes there for an absolute target in a Windows
/// folder. Needs no privilege and no such subsystem.
#[cfg(test)]
pub fn create_raw_lx_link(target: &str, data: Option<&[u8]>, at: &Path) -> io::Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    std::fs::write(at, b"")?;
    let file = OpenOptions::new().access_mode(FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES).share_mode(SHARE_ALL).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT).open(at)?;
    let data = data.map_or_else(|| [&2u32.to_le_bytes()[..], target.as_bytes()].concat(), <[u8]>::to_vec);
    let mut buf = TAG_LX_SYMLINK.to_le_bytes().to_vec();
    buf.extend((data.len() as u16).to_le_bytes());
    buf.extend([0, 0]);
    buf.extend(&data);
    let mut got = 0u32;
    // SAFETY: the handle is open for as long as `file` is borrowed; the
    // input buffer is passed with its true length in bytes and is only
    // read; there is no output and no overlapped structure.
    let ok = unsafe { DeviceIoControl(file.as_raw_handle() as HANDLE, FSCTL_SET_REPARSE_POINT, buf.as_ptr().cast(), buf.len() as u32, std::ptr::null_mut(), 0, &mut got, std::ptr::null_mut()) };
    if ok == 0 {
        return Err(last_error());
    }
    Ok(())
}

/// A named pipe of this process that tells whether anybody opened it, for
/// the tests of what follows a link: a link whose text is the pipe's name
/// leads to a place that only a call which follows the link reaches, and
/// every such call shows here. Nothing leaves the machine.
///
/// The pipe has one instance, for reading and writing (so that a client
/// with any access gets in), in the mode that does not wait
/// (`PIPE_NOWAIT`). `ConnectNamedPipe` then returns at once and says what
/// the instance is (Microsoft Learn, "ConnectNamedPipe function
/// (namedpipeapi.h)"): ERROR_PIPE_LISTENING when no client has come,
/// ERROR_PIPE_CONNECTED when one is connected, ERROR_NO_DATA when one came
/// and closed its handle; nonzero when the instance was made ready for the
/// next client. A client that opens the pipe for nothing but its
/// attributes is a client too.
///
/// Another program can come to the pipe as well: one that looks at every
/// new file (a virus scanner, an indexer) follows a new link to it. Such an
/// open says nothing about this process, so the opens are counted by who
/// made them: `GetNamedPipeClientProcessId` gives the process of the client
/// of an instance (Microsoft Learn, "GetNamedPipeClientProcessId function
/// (winbase.h)"). A client whose process cannot be told counts as this one.
#[cfg(test)]
pub struct PipeTrap {
    handle: std::os::windows::io::OwnedHandle,
    name: String,
    tries: std::cell::Cell<usize>,
    others: std::cell::Cell<usize>,
}

#[cfg(test)]
impl PipeTrap {
    pub fn new() -> io::Result<PipeTrap> {
        use std::hash::{BuildHasher, Hasher};
        use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_ACCESS_DUPLEX};
        use windows_sys::Win32::System::Pipes::{CreateNamedPipeW, PIPE_NOWAIT, PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE};
        // the keys of a `RandomState` come from the system's random numbers
        let random = std::collections::hash_map::RandomState::new().build_hasher().finish();
        let name = format!("connav-test-{random:016x}");
        let full: Vec<u16> = format!("\\\\.\\pipe\\{name}").encode_utf16().chain(std::iter::once(0)).collect();
        // SAFETY: the name is a NUL-terminated string that lives through the
        // call; the security attributes are absent (the default: this user).
        let raw = unsafe {
            CreateNamedPipeW(
                full.as_ptr(),
                PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
                PIPE_TYPE_BYTE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
                1,
                0,
                0,
                0,
                std::ptr::null(),
            )
        };
        if raw == windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE {
            return Err(last_error());
        }
        // SAFETY: the pipe was made just now and belongs to nobody else.
        let handle = unsafe { std::os::windows::io::OwnedHandle::from_raw_handle(raw as _) };
        let trap = PipeTrap { handle, name, tries: std::cell::Cell::new(0), others: std::cell::Cell::new(0) };
        trap.tries();
        Ok(trap)
    }

    /// The pipe as the text of a link names it: `\\.\pipe\<name>`.
    pub fn text(&self) -> String {
        format!("\\\\.\\pipe\\{}", self.name)
    }

    /// The same in the native form a reparse point holds: `\??\pipe\<name>`.
    pub fn native(&self) -> String {
        format!("\\??\\pipe\\{}", self.name)
    }

    /// How many times this process opened the pipe since it was made (one
    /// open that came while another was not yet counted is refused by the
    /// system and not counted: the number is right as long as it is 0 or
    /// 1).
    pub fn tries(&self) -> usize {
        use windows_sys::Win32::Foundation::{ERROR_NO_DATA, ERROR_PIPE_CONNECTED};
        use windows_sys::Win32::System::Pipes::{ConnectNamedPipe, DisconnectNamedPipe, GetNamedPipeClientProcessId};
        for _ in 0..64 {
            // SAFETY: the handle is this object's own open pipe; there is no
            // overlapped structure, and the pipe does not wait.
            let ready = unsafe { ConnectNamedPipe(self.handle.as_raw_handle() as HANDLE, std::ptr::null_mut()) };
            if ready != 0 {
                break;
            }
            match last_error().raw_os_error().map(|code| code as u32) {
                Some(ERROR_PIPE_CONNECTED | ERROR_NO_DATA) => {
                    let mut client = 0u32;
                    // SAFETY: the handle is this object's own open pipe;
                    // `client` is a u32 that lives through the call.
                    let told = unsafe { GetNamedPipeClientProcessId(self.handle.as_raw_handle() as HANDLE, &mut client) } != 0;
                    if told && client != std::process::id() {
                        self.others.set(self.others.get() + 1);
                        eprintln!("the pipe was opened by another process ({client}): not counted");
                    } else {
                        self.tries.set(self.tries.get() + 1);
                    }
                    // SAFETY: as above; the client's end is cut off and the
                    // instance can take the next one.
                    unsafe { DisconnectNamedPipe(self.handle.as_raw_handle() as HANDLE) };
                }
                // nobody came (ERROR_PIPE_LISTENING)
                _ => break,
            }
        }
        self.tries.get()
    }

    /// How many times another process opened the pipe, as far as `tries`
    /// has counted.
    pub fn others(&self) -> usize {
        self.others.get()
    }
}

/// `create_junction` for the name `name` in the open folder `dir`.
pub fn junction_at(dir: &File, name: &Text, target: &Text) -> io::Result<()> {
    let w = one_name(name)?;
    let folder = nt_open(
        dir,
        &w,
        &OpenAt {
            access: FILE_WRITE_ATTRIBUTES | FILE_READ_ATTRIBUTES | DELETE,
            share: SHARE_ALL,
            disposition: FILE_CREATE,
            options: FILE_DIRECTORY_FILE | AS_ITSELF,
        },
    )?;
    set_junction(&folder, target).inspect_err(|_| drop(delete_handle(&folder)))
}

// ---------------------------------------------------------------------------
// the Recycle Bin
// ---------------------------------------------------------------------------

/// Moves the entry `path` to the Recycle Bin: `SHFileOperationW` with
/// `FO_DELETE` and `FOF_ALLOWUNDO` (Microsoft Learn, "SHFileOperationW
/// function (shellapi.h)" and "SHFILEOPSTRUCTW structure").
///
/// `path` is a plain full path (`C:\dir\name`, no `\\?\`), shorter than
/// MAX_PATH: the call takes no other. The caller has made sure of that, and
/// of everything else the call would answer by deleting for good (see
/// `trash.rs`): with the flags below it never asks.
///
/// The flags: no confirmation, no progress window, no error box, no
/// question about a new folder (`FOF_NO_UI`), and
/// `FOF_NO_CONNECTED_ELEMENTS`, without which `page.htm` takes the folder
/// `page_files` along. `FOF_WANTNUKEWARNING` is not used: it would show a
/// window. The list of names ends in two NULs, as the call demands.
///
/// The shell wants a single-threaded apartment on the calling thread
/// ("call CoInitializeEx ... COINIT_APARTMENTTHREADED", the same page):
/// it is entered here and left again; an apartment of another kind that
/// the thread already has is left as it is.
pub fn recycle(path: &Text) -> io::Result<()> {
    let mut from = path.to_wide();
    if from.contains(&0) || from.is_empty() {
        return Err(io::Error::from_raw_os_error(123));
    }
    from.extend_from_slice(&[0, 0]);
    struct Apartment(bool);
    impl Drop for Apartment {
        fn drop(&mut self) {
            if self.0 {
                // SAFETY: pairs with the CoInitializeEx that succeeded on
                // this thread.
                unsafe { CoUninitialize() };
            }
        }
    }
    // SAFETY: the reserved pointer is null as the call demands; the result
    // says whether the apartment must be left again (S_OK and S_FALSE).
    let entered = unsafe { CoInitializeEx(std::ptr::null(), COINIT_APARTMENTTHREADED as u32) };
    let _apartment = Apartment(entered >= 0);
    let flags =
        FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_NOCONFIRMMKDIR | FOF_NO_CONNECTED_ELEMENTS;
    let mut op = SHFILEOPSTRUCTW {
        hwnd: std::ptr::null_mut(),
        wFunc: FO_DELETE,
        pFrom: from.as_ptr(),
        pTo: std::ptr::null(),
        fFlags: flags as u16,
        fAnyOperationsAborted: 0,
        hNameMappings: std::ptr::null_mut(),
        lpszProgressTitle: std::ptr::null(),
    };
    // SAFETY: `op` is fully set; `pFrom` points to a list that ends in two
    // NULs and lives across the call; no window and no other buffer is
    // passed.
    let rc = unsafe { SHFileOperationW(&mut op) };
    if rc != 0 {
        // the call has numbers of its own for some failures (the table on
        // its page): the ones a caller can act on become Win32 numbers
        let code = match rc {
            0x78 | 0x7A | 0x86 => 5,  // access denied (source, destination, security)
            0x7C | 0x402 => 3,        // the path is not valid, or not there
            0x79 | 0x81 | 0x82 => 206, // the path or a name is too long
            other => other,
        };
        return Err(io::Error::from_raw_os_error(code));
    }
    if op.fAnyOperationsAborted != 0 {
        return Err(io::Error::from_raw_os_error(1223)); // ERROR_CANCELLED
    }
    Ok(())
}

/// What the user set for the Recycle Bin of one volume.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct BinRules {
    /// "Don't move files to the Recycle Bin": a delete is for good.
    pub nuke: bool,
    /// The most the bin of this volume holds, in bytes; an entry larger
    /// than this is deleted for good. None when the setting is not there.
    pub max_bytes: Option<u64>,
}

fn reg_dword(root: HKEY, key: &str, value: &str) -> Option<u32> {
    let key: Vec<u16> = key.encode_utf16().chain(Some(0)).collect();
    let value: Vec<u16> = value.encode_utf16().chain(Some(0)).collect();
    let mut data = 0u32;
    let mut size = 4u32;
    // SAFETY: both names are NUL-terminated; `data` is a u32 and `size`
    // says so; the type is not wanted.
    let rc = unsafe {
        RegGetValueW(
            root,
            key.as_ptr(),
            value.as_ptr(),
            RRF_RT_REG_DWORD,
            std::ptr::null_mut(),
            (&mut data as *mut u32).cast(),
            &mut size,
        )
    };
    (rc == 0 && size == 4).then_some(data)
}

/// Where the volume is mounted that the folder `path` (a plain full path,
/// `C:\dir\sub`) is on: `C:\`, or for a volume that is mounted at a folder
/// that folder's path, `C:\mnt\data\`. With the `\` at its end, as the
/// volume calls want it. `GetVolumePathNameW` (Microsoft Learn: "Retrieves
/// the volume mount point where the specified path is mounted").
pub fn volume_root(path: &str) -> io::Result<String> {
    let name: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
    if name[..name.len() - 1].contains(&0) {
        return Err(io::Error::from_raw_os_error(123));
    }
    // "the buffer ... should be large enough to hold the path": the mount
    // point is a part of the path that was given
    let mut root = vec![0u16; name.len() + 2];
    // SAFETY: `name` is NUL-terminated; the buffer is passed with its true
    // length.
    if unsafe { GetVolumePathNameW(name.as_ptr(), root.as_mut_ptr(), root.len() as u32) } == 0 {
        return Err(last_error());
    }
    let len = root.iter().position(|&c| c == 0).unwrap_or(0);
    String::from_utf16(&root[..len]).map_err(|_| io::Error::from_raw_os_error(123))
}

/// The name of the volume that is mounted at `root` (`C:\`), which is of the
/// form `\\?\Volume{id}\`.
pub fn volume_name(root: &str) -> Option<String> {
    let name: Vec<u16> = root.encode_utf16().chain(Some(0)).collect();
    let mut volume = [0u16; 64];
    // SAFETY: `name` is NUL-terminated; the buffer is passed with its true
    // length.
    if unsafe { GetVolumeNameForVolumeMountPointW(name.as_ptr(), volume.as_mut_ptr(), volume.len() as u32) } == 0 {
        return None;
    }
    Some(String::from_utf16_lossy(&volume[..volume.iter().position(|&c| c == 0).unwrap_or(0)]))
}

/// The Recycle Bin settings of the volume that is mounted at `root` (what
/// `volume_root` gives: `C:\` or `C:\mnt\data\`). They are the shell's own,
/// in the registry of the user (the values the "Recycle Bin Properties"
/// window writes): `NukeOnDelete` and `MaxCapacity` (in megabytes) under
/// `...\Explorer\BitBucket\Volume\{volume id}`, and the policy
/// `NoRecycleFiles`. The volume id is asked of the mount point
/// (`GetVolumeNameForVolumeMountPointW`), so a volume that is mounted at a
/// folder is read by its own settings and not by those of the drive the
/// folder is on. None: the volume cannot say which one it is, and its
/// settings are not known.
pub fn bin_rules(root: &str) -> Option<BinRules> {
    let policy = "Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer";
    let mut rules = BinRules::default();
    for hive in [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE] {
        if reg_dword(hive, policy, "NoRecycleFiles").is_some_and(|v| v != 0) {
            rules.nuke = true;
        }
    }
    let volume = volume_name(root)?;
    let (a, b) = (volume.find('{')?, volume.find('}')?);
    let key = format!("Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\BitBucket\\Volume\\{}", volume.get(a..=b)?);
    if reg_dword(HKEY_CURRENT_USER, &key, "NukeOnDelete").is_some_and(|v| v != 0) {
        rules.nuke = true;
    }
    rules.max_bytes = reg_dword(HKEY_CURRENT_USER, &key, "MaxCapacity").map(|mb| u64::from(mb) << 20);
    Some(rules)
}

/// The drives that exist, as a bit per letter (bit 0 is `A:`). Touches no
/// drive.
pub fn logical_drives() -> u32 {
    // SAFETY: no arguments; the call reads the process's drive map.
    unsafe { GetLogicalDrives() }
}

/// `GetDriveType` of a root like `C:\` (or of the folder a volume is
/// mounted at, with the `\` at its end): 2 removable, 3 fixed, 4 network,
/// 5 CD, 6 RAM disk, 0 and 1 unknown. Touches no medium.
pub fn drive_type(root: &str) -> u32 {
    let name: Vec<u16> = root.encode_utf16().chain(Some(0)).collect();
    // SAFETY: `name` is NUL-terminated and lives across the call.
    unsafe { GetDriveTypeW(name.as_ptr()) }
}

/// The system folder (`C:\Windows\System32`), as Windows itself has it: no
/// variable of the environment is read, which whoever started this process
/// could have set.
pub fn system_folder() -> io::Result<Text> {
    let mut buf = [0u16; 1024];
    // SAFETY: the buffer is passed with its true length.
    let len = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
    // (0: an error; more than there is room for: the length it needs)
    if len == 0 {
        return Err(io::Error::last_os_error());
    }
    let path = buf.get(..len).ok_or_else(|| io::Error::from(io::ErrorKind::InvalidData))?;
    Ok(Text::from_os(&OsString::from_wide(path)))
}

/// Label and file system name of the volume at a root like `C:\`. Reads the
/// medium: slow or failing for a network drive that is away and for a drive
/// without a disk, so only an engine thread calls it.
pub fn volume_info(root: &str) -> io::Result<(Text, Text)> {
    let name: Vec<u16> = root.encode_utf16().chain(Some(0)).collect();
    let mut label = [0u16; 261];
    let mut fs = [0u16; 261];
    // SAFETY: `name` is NUL-terminated; both buffers are passed with their
    // true lengths; the three optional outputs are null.
    let ok = unsafe {
        GetVolumeInformationW(
            name.as_ptr(),
            label.as_mut_ptr(),
            label.len() as u32,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            fs.as_mut_ptr(),
            fs.len() as u32,
        )
    };
    if ok == 0 {
        return Err(last_error());
    }
    let cut = |b: &[u16]| Text::from_wide(&b[..b.iter().position(|&c| c == 0).unwrap_or(b.len())]);
    Ok((cut(&label), cut(&fs)))
}

/// `(total bytes, bytes this user may still write)` of the volume `path`
/// is on. Reads the medium, like `volume_info`.
pub fn disk_space(path: &Path) -> io::Result<(u64, u64)> {
    // a share needs the separator at its end; a second one would be an error
    let mut dir = path.as_os_str().to_os_string();
    if dir.encode_wide().last() != Some('\\' as u16) {
        dir.push("\\");
    }
    let name = wide(Path::new(&dir))?;
    let (mut free, mut total) = (0u64, 0u64);
    // SAFETY: `name` is NUL-terminated; the outputs are valid u64s, the
    // third one is not wanted and null.
    if unsafe { GetDiskFreeSpaceExW(name.as_ptr(), &mut free, &mut total, std::ptr::null_mut()) } == 0 {
        return Err(last_error());
    }
    Ok((total, free))
}

const QUIET: u32 = SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX;

/// For the rest of the calling thread's life: no system dialog for a
/// missing disk. Engine threads call it once (`sys::spawn`).
pub fn set_quiet_errors() {
    // SAFETY: sets a mode of the calling thread only; the old mode is not wanted.
    unsafe { SetThreadErrorMode(QUIET, std::ptr::null_mut()) };
}

/// While it lives, the calling thread shows no system dialog for a missing
/// disk; the mode it had comes back on drop. For engine calls that run on a
/// thread of the caller.
pub struct ErrorMode {
    old: u32,
    /// The mode belongs to one thread: the guard must be dropped on it.
    _this_thread: std::marker::PhantomData<*const ()>,
}

impl ErrorMode {
    pub fn quiet() -> ErrorMode {
        let mut old = 0u32;
        // SAFETY: sets a mode of the calling thread only; `old` is a valid u32.
        unsafe { SetThreadErrorMode(QUIET, &mut old) };
        ErrorMode { old, _this_thread: std::marker::PhantomData }
    }
}

impl Drop for ErrorMode {
    fn drop(&mut self) {
        // SAFETY: puts back the mode `quiet` replaced; the guard is not Send,
        // so this is the thread that made it.
        unsafe { SetThreadErrorMode(self.old, std::ptr::null_mut()) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v(s: &str) -> String {
        verbatim(&Text::from(s)).unwrap().to_string_lossy().into_owned()
    }

    /// A file system without streams is told by what it says of itself. No
    /// disk of a test machine is one for sure; that of the pipes is.
    #[test]
    fn a_file_system_says_whether_it_has_streams() {
        let t = crate::testutil::TempTree::new("sys-streams");
        t.file("f", b"");
        let file = std::fs::OpenOptions::new().read(true).write(true).open(t.native("f")).unwrap();
        assert!(!has_no_streams(&file));
        assert_eq!(read_zone(&file), None);
        write_zone(&file, b"x").unwrap();
        assert_eq!(read_zone(&file).as_deref(), Some(&b"x"[..]));
        let trap = PipeTrap::new().unwrap();
        let pipe = std::fs::File::open(trap.text()).unwrap();
        assert!(has_no_streams(&pipe));
        assert_eq!(read_zone(&pipe), None);
    }

    /// The pipe that counts its opens does count them, and which links the
    /// system follows to it: a symbolic link to a file. A junction to a
    /// device is not followed at all, so a test with junctions alone would
    /// see nothing.
    #[test]
    fn a_pipe_trap_sees_an_open() {
        let trap = PipeTrap::new().unwrap();
        assert_eq!(trap.tries(), 0);
        // for its attributes only, as a look at a link's target is
        let _ = std::fs::metadata(trap.text());
        assert_eq!(trap.tries(), 1);
        let _ = std::fs::File::open(trap.text());
        assert_eq!(trap.tries(), 2);
        let t = crate::testutil::TempTree::new("sys-pipe-trap");
        create_raw_junction(&trap.native(), &t.native("junction")).unwrap();
        assert_eq!(read_link(&t.native("junction")).unwrap().text, Text::from(format!("\\\\?\\pipe\\{}", trap.name).as_str()));
        assert!(std::fs::metadata(t.native("junction")).is_err());
        assert_eq!(trap.tries(), 2);
        if std::os::windows::fs::symlink_file(trap.text(), t.native("symlink")).is_err() {
            eprintln!("symbolic links are not permitted here: that part of the test is skipped");
            return;
        }
        assert_eq!(trap.tries(), 2);
        let _ = std::fs::metadata(t.native("symlink"));
        assert_eq!(trap.tries(), 3);
    }

    #[test]
    fn verbatim_paths() {
        assert_eq!(v("C:\\"), "\\\\?\\C:\\");
        assert_eq!(v("C:\\dir\\name. "), "\\\\?\\C:\\dir\\name. ");
        assert_eq!(v("\\\\srv\\share"), "\\\\?\\UNC\\srv\\share");
        assert_eq!(v("\\\\srv\\share\\d\\nul"), "\\\\?\\UNC\\srv\\share\\d\\nul");
        for bad in ["", "C:", "C:dir", "\\dir", "dir", "\\\\?\\C:\\x", "\\\\.\\C:", "/unix"] {
            assert_eq!(verbatim(&Text::from(bad)).unwrap_err().code, Code::InvalidName, "{bad}");
        }
    }

    #[test]
    fn filetimes() {
        assert_eq!(filetime_ns(116_444_736_000_000_000), 0);
        assert_eq!(filetime_ns(0), -11_644_473_600_000_000_000);
        assert_eq!(ns_filetime(0), Some(116_444_736_000_000_000));
        assert_eq!(ns_filetime(filetime_ns(133_500_000_000_000_001)), Some(133_500_000_000_000_001));
        assert_eq!(ns_filetime(-12_000_000_000_000_000_000), None);
    }

    #[test]
    fn drives_exist_and_the_system_drive_answers() {
        assert_ne!(logical_drives(), 0);
        let root = std::env::var("SystemDrive").unwrap_or_else(|_| "C:".into()) + "\\";
        assert_eq!(drive_type(&root), 3);
        let (_label, fs) = volume_info(&root).unwrap();
        assert!(!fs.is_empty());
        let (total, free) = disk_space(Path::new(&root)).unwrap();
        assert!(total > 0 && free <= total);
    }

    /// `open_below` opens a name as itself, many names in one call, and
    /// stops at a link on the way instead of going through it.
    #[test]
    fn an_open_below_a_folder_follows_nothing() {
        let t = crate::testutil::TempTree::new("sys-open-below");
        t.dir("real/sub");
        t.file("real/sub/f", b"f");
        t.junction("j", "real");
        let root = open_dir_follow(&crate::local::native(&t.root).unwrap()).unwrap();
        let w = |s: &str| s.encode_utf16().collect::<Vec<u16>>();
        let (file, plain) = open_below(&root, &w("real\\sub\\f"), Want::Bytes).unwrap();
        assert!(plain, "this system knows OBJ_DONT_REPARSE");
        assert_eq!(file_info(&file).unwrap().size, 1);
        // the folder itself, and its names
        let (same, _) = open_below(&root, &[], Want::Names).unwrap();
        assert_eq!(file_info(&same).unwrap().index, file_info(&root).unwrap().index);
        assert_eq!(read_dir_handle(&same).unwrap().len(), 2);
        // a link at the end is the link
        let (link, _) = open_below(&root, &w("j"), Want::Facts).unwrap();
        let info = file_info(&link).unwrap();
        assert!(is_name_surrogate(info.attrs, info.reparse_tag));
        assert_eq!(read_link_handle(&link).unwrap().text, t.path("real"));
        // a link on the way is the error, whatever is behind it
        for below in ["j\\sub", "j\\sub\\f", "j\\nothing"] {
            let e = open_below(&root, &w(below), Want::Facts).err().and_then(|e| e.raw_os_error());
            assert_eq!(e, Some(4395), "{below}");
        }
        // from a handle that was opened for its facts only
        let (real, _) = open_below(&root, &w("real"), Want::Facts).unwrap();
        assert_eq!(file_info(&open_below(&real, &w("sub\\f"), Want::Facts).unwrap().0).unwrap().size, 1);
        // what is not there, and a name below a file
        assert_eq!(open_below(&root, &w("real\\none"), Want::Facts).err().and_then(|e| e.raw_os_error()), Some(2));
        assert_eq!(open_below(&root, &w("real\\none\\x"), Want::Facts).err().and_then(|e| e.raw_os_error()), Some(3));
        assert!(open_below(&root, &w("real\\sub\\f\\x"), Want::Facts).is_err());
    }

    #[test]
    fn an_open_of_a_whole_path_follows_nothing() {
        let t = crate::testutil::TempTree::new("sys-open-whole");
        t.dir("real/sub");
        t.file("real/sub/f", b"f");
        t.junction("j", "real");
        let w = |below: &str| -> Vec<u16> {
            use std::os::windows::ffi::OsStrExt;
            let mut w: Vec<u16> = crate::local::native(&t.root).unwrap().as_os_str().encode_wide().collect();
            assert_eq!(String::from_utf16_lossy(&w[..4]), "\\\\?\\");
            w.extend(below.encode_utf16());
            w
        };
        let root = open_dir_follow(&crate::local::native(&t.root).unwrap()).unwrap();
        assert!(open_below(&root, &[], Want::Facts).unwrap().1, "this system knows OBJ_DONT_REPARSE");
        let file = open_whole(&w("\\real\\sub\\f"), Want::Bytes).unwrap().expect("a path of the form is opened");
        assert_eq!(file_info(&file).unwrap().size, 1);
        let same = open_whole(&w(""), Want::Names).unwrap().unwrap();
        assert_eq!(file_info(&same).unwrap().index, file_info(&root).unwrap().index);
        assert_eq!(read_dir_handle(&same).unwrap().len(), 2);
        // a link at the end is the link
        let link = open_whole(&w("\\j"), Want::Facts).unwrap().unwrap();
        let info = file_info(&link).unwrap();
        assert!(is_name_surrogate(info.attrs, info.reparse_tag));
        assert_eq!(read_link_handle(&link).unwrap().text, t.path("real"));
        // a link on the way is the error, whatever is behind it
        for below in ["\\j\\sub", "\\j\\sub\\f", "\\j\\nothing"] {
            let e = open_whole(&w(below), Want::Facts).err().and_then(|e| e.raw_os_error());
            assert_eq!(e, Some(4395), "{below}");
        }
        // what is not there, and a path of another form
        assert_eq!(open_whole(&w("\\real\\none"), Want::Facts).err().and_then(|e| e.raw_os_error()), Some(2));
        assert_eq!(open_whole(&w("\\real\\none\\x"), Want::Facts).err().and_then(|e| e.raw_os_error()), Some(3));
        let short: Vec<u16> = w("\\real")[4..].to_vec();
        assert!(open_whole(&short, Want::Facts).unwrap().is_none());
    }

    /// The facts of the entry at `path` itself.
    fn facts(path: &Path) -> io::Result<HandleInfo> {
        file_info(&open_for_attributes(path, false)?)
    }

    /// The change time of an entry moves when its attributes change, and
    /// not when it is read.
    #[test]
    fn the_change_time_is_read() {
        let t = crate::testutil::TempTree::new("sys-change-time");
        t.file("f", b"some bytes");
        let before = facts(&t.native("f")).unwrap();
        assert_ne!(before.changed, 0);
        assert_eq!(t.read("f"), b"some bytes");
        assert_eq!(facts(&t.native("f")).unwrap().changed, before.changed);
        std::thread::sleep(std::time::Duration::from_millis(20));
        let file = open_for_attributes(&t.native("f"), false).unwrap();
        set_handle_attributes(&file, ATTR_HIDDEN).unwrap();
        drop(file);
        let after = facts(&t.native("f")).unwrap();
        assert_ne!(after.changed, before.changed);
        assert_eq!((after.written, after.size, after.index), (before.written, before.size, before.index));
    }

    /// What a drive letter is mapped to, read from the mapping's text. The
    /// place a provider serves is written here in the device form (`.`):
    /// no name of a machine.
    #[test]
    fn what_a_drive_letter_is_mapped_to() {
        let system = std::env::var("SystemDrive").unwrap_or_else(|_| "C:".into());
        assert_eq!(drive_map(system.chars().next().unwrap()), DriveMap::Local);
        // a letter that is no drive
        let bits = logical_drives();
        if let Some(free) = (0..26u8).rev().find(|i| bits & (1 << i) == 0) {
            assert_eq!(drive_map((b'A' + free) as char), DriveMap::Local);
        }
        assert_eq!(drive_map('1'), DriveMap::Network(None));
        // the rule, with mappings a test gives: Z is the letter asked about,
        // S a letter of this machine, N one that is not, U one whose
        // mapping cannot be read, and no other letter is a drive
        let map = |target: &str| {
            let target = target.to_string();
            drive_map_with('Z', 0, &move |letter| match letter {
                'Z' => Mapping::Text(target.clone()),
                'S' => Mapping::Text("\\Device\\HarddiskVolume7".into()),
                'N' => Mapping::Text("\\Device\\Mup\\;N:00000000000a1b2c\\.\\pipe".into()),
                'U' => Mapping::Unreadable,
                'L' => Mapping::Text("\\??\\L:\\again".into()),
                _ => Mapping::None,
            })
        };
        let there = DriveMap::Network(Some(".".to_string()));
        let away = DriveMap::Network(None);
        for (text, wanted) in [
            // the devices of this machine
            ("\\Device\\HarddiskVolume3", DriveMap::Local),
            ("\\Device\\HarddiskVolume12", DriveMap::Local),
            ("\\Device\\CdRom0", DriveMap::Local),
            ("\\Device\\Floppy0", DriveMap::Local),
            ("\\Device\\Ramdisk{0f8fad5b-d9cb-469f-a165-70867728950e}", DriveMap::Local),
            ("\\Device\\ImDisk0", DriveMap::Local),
            ("\\Device\\VeraCryptVolumeX", DriveMap::Local),
            ("\\Device\\TrueCryptVolumeT", DriveMap::Local),
            // a letter that stands for another letter
            ("\\??\\S:\\dir", DriveMap::Local),
            ("\\??\\S:", DriveMap::Local),
            ("\\??\\N:\\dir", there.clone()),
            ("\\??\\U:\\dir", away.clone()),
            ("\\??\\Q:\\dir", DriveMap::Local),
            ("\\??\\L:\\round", away.clone()),
            ("\\??\\S:x", away.clone()),
            // a server, with its name where the mapping has it
            ("\\Device\\LanmanRedirector\\;Z:00000000000a1b2c\\.\\pipe", there.clone()),
            ("\\Device\\Mup\\;LanmanRedirector\\;Z:00000000000a1b2c\\.\\pipe", there.clone()),
            ("\\Device\\WebDavRedirector\\;Y:00000000000a1b2c\\.\\pipe\\below", there.clone()),
            ("\\Device\\AnotherVendor\\;X:\\.\\pipe", there.clone()),
            ("\\Device\\LanmanRedirector\\;Z:00000000000a1b2c", away.clone()),
            ("\\??\\UNC\\.\\pipe", there.clone()),
            // everything else is not on this machine
            ("\\Device\\Mup", away.clone()),
            ("\\Device\\LanmanRedirector\\x", away.clone()),
            ("\\DosDevices\\UNC\\.\\pipe", away.clone()),
            ("\\Global??\\UNC\\.\\pipe", away.clone()),
            ("\\Device\\SomeRedirector\\.\\pipe", away.clone()),
            ("\\Device\\HarddiskVolume", away.clone()),
            ("\\Device\\HarddiskVolume3\\dir", away.clone()),
            ("\\Device\\HarddiskVolume3x", away.clone()),
            ("\\Device\\CdRomance", away.clone()),
            ("\\Device\\VeraCryptVolume", away.clone()),
            ("\\Device\\VeraCryptVolumeXY", away.clone()),
            ("\\Device\\Ramdisk\\;x", away.clone()),
            ("\\Device\\Ramdisk;Z:00000000000a1b2c", away.clone()),
            ("\\Device\\Volume{01234567-89ab-cdef-0123-456789abcdef}", away.clone()),
            ("\\??\\Volume{01234567-89ab-cdef-0123-456789abcdef}", away.clone()),
            ("", away.clone()),
        ] {
            assert_eq!(map(text), wanted, "{text}");
        }
        // a mapping that cannot be read, and a letter that is no drive
        assert_eq!(drive_map_with('U', 0, &|_| Mapping::Unreadable), away);
        assert_eq!(drive_map_with('Q', 0, &|_| Mapping::None), DriveMap::Local);
        // a letter that stands for a letter that stands for a letter: four
        // such steps are gone, and no fifth (A to F is five, B to F four)
        let chain = |from: char| {
            drive_map_with(from, 0, &|letter| match letter {
                'A'..='E' => Mapping::Text(format!("\\??\\{}:\\dir", (letter as u8 + 1) as char)),
                'F' => Mapping::Text("\\Device\\HarddiskVolume1".into()),
                _ => Mapping::None,
            })
        };
        assert_eq!(chain('B'), DriveMap::Local);
        assert_eq!(chain('A'), away);
    }

    /// Reparse data of a kind that is not read here: a name surrogate of
    /// another driver is a link of a kind that is not followed
    /// (`unsupported`), and what is no name surrogate is no link.
    #[test]
    fn reparse_data_of_another_kind() {
        let data = |tag: u32| [&tag.to_le_bytes()[..], &[4, 0, 0, 0, 1, 2, 3, 4]].concat();
        // IO_REPARSE_TAG_GLOBAL_REPARSE: the name surrogate bit is set
        assert_eq!(parse_reparse(&data(0xA000_0019)).err().map(|e| e.kind()), Some(io::ErrorKind::Unsupported));
        // IO_REPARSE_TAG_WOF (a file that is kept compressed): no link
        assert_eq!(parse_reparse(&data(0x8000_0017)).err().and_then(|e| e.raw_os_error()), Some(4390));
        // no data at all
        assert_eq!(parse_reparse(&[1, 2]).err().and_then(|e| e.raw_os_error()), Some(13));
    }

    /// One open that the system refuses for the flag is made again without
    /// it, and says so; nothing of that is remembered for the next open.
    #[test]
    fn an_open_the_system_refuses_for_the_flag_is_made_without_it() {
        let t = crate::testutil::TempTree::new("sys-flag");
        t.file("f", b"f");
        let open = || File::open(t.native("f")).map_err(|_| STATUS_INVALID_PARAMETER);
        let mut asked = Vec::new();
        // the flag is not taken, the open without it works
        let got = with_or_without(&mut |more| {
            asked.push(more);
            if more & OBJ_DONT_REPARSE != 0 { Err(STATUS_INVALID_PARAMETER) } else { open() }
        });
        assert!(matches!(got, Ok((_, false))));
        assert_eq!(asked, [OBJ_DONT_REPARSE, 0]);
        // the open is wrong with and without the flag: its own error
        let got = with_or_without(&mut |_| Err(STATUS_INVALID_PARAMETER));
        assert_eq!(got.err(), Some(STATUS_INVALID_PARAMETER));
        // another error is not tried again
        let mut tries = 0;
        let got = with_or_without(&mut |_| {
            tries += 1;
            Err(windows_sys::Win32::Foundation::STATUS_ACCESS_DENIED)
        });
        assert_eq!((got.err(), tries), (Some(windows_sys::Win32::Foundation::STATUS_ACCESS_DENIED), 1));
        // the open of a whole path: without the flag there is none, and
        // the caller goes on from the root
        assert!(matches!(whole_or_none(Err(STATUS_INVALID_PARAMETER)), Ok(None)));
        assert_eq!(whole_or_none(Err(windows_sys::Win32::Foundation::STATUS_ACCESS_DENIED)).err().and_then(|e| e.raw_os_error()), Some(5));
        assert!(matches!(whole_or_none(open()), Ok(Some(_))));
        // and the real opens after that are with the flag, as before
        let root = open_dir_follow(&crate::local::native(&t.root).unwrap()).unwrap();
        assert!(follows_nothing_below(&root));
        assert!(open_below(&root, &"f".encode_utf16().collect::<Vec<u16>>(), Want::Facts).unwrap().1);
        assert!(open_below(&open_root(&crate::local::native(&t.root).unwrap()).unwrap(), &[], Want::Names).unwrap().1);
    }

    /// A symbolic link of the Linux subsystem is read as what it is: a
    /// link with a text that is a Linux path.
    #[test]
    fn a_link_of_the_linux_subsystem_is_read() {
        let t = crate::testutil::TempTree::new("sys-lx");
        create_raw_lx_link("/mnt/c/some where/f", None, &t.native("lx")).unwrap();
        let info = facts(&t.native("lx")).unwrap();
        assert!(is_name_surrogate(info.attrs, info.reparse_tag));
        assert_eq!(info.reparse_tag, TAG_LX_SYMLINK);
        let root = open_dir_follow(&crate::local::native(&t.root).unwrap()).unwrap();
        let held = read_link_at(&root, &Text::from("lx")).unwrap();
        assert_eq!((held.text, held.foreign, held.junction, held.relative), (Text::from("/mnt/c/some where/f"), true, false, false));
        // data of another shape is not guessed at
        for (name, data) in [("short", &b"\x02\x00"[..]), ("empty", &b"\x02\x00\x00\x00"[..]), ("bytes", &b"\x02\x00\x00\x00\xff\xfe"[..])] {
            create_raw_lx_link("", Some(data), &t.native(name)).unwrap();
            let e = read_link_at(&root, &Text::from(name)).unwrap_err();
            assert_eq!(e.kind(), io::ErrorKind::Unsupported, "{name}");
        }
        // a junction and a symbolic link are read as before
        t.junction("j", "lx");
        assert!(!read_link_at(&root, &Text::from("j")).unwrap().foreign);
    }

}

// ---------------------------------------------------------------------------
// owners
// ---------------------------------------------------------------------------

/// Opens the entry `name` of the open folder `dir` itself, a link too, to
/// ask whose it is.
pub fn open_owner_at(dir: &File, name: &Text) -> io::Result<File> {
    nt_open(dir, &one_name(name)?, &how_to_open(Want::Owner))
}

/// The bytes of a security identifier that a call of the system gave.
///
/// # Safety
/// `sid` is null or points to an identifier in memory that is alive.
unsafe fn sid_bytes(sid: PSID) -> Option<Vec<u8>> {
    // SAFETY: the caller says that `sid` is one; `IsValidSid` looks at its
    // head before its length is asked.
    unsafe {
        if sid.is_null() || IsValidSid(sid) == 0 {
            return None;
        }
        Some(std::slice::from_raw_parts(sid.cast::<u8>(), GetLengthSid(sid) as usize).to_vec())
    }
}

/// The identifier of the owner of the open file (opened with
/// `Want::Owner`), as its bytes; None: it has none (FAT). The handle is
/// asked and nobody else: no name is looked up.
pub fn owner_sid(file: &File) -> io::Result<Option<Vec<u8>>> {
    let handle = file.as_raw_handle() as HANDLE;
    // (u32, so that the descriptor lies as the system wants it)
    let mut buf = vec![0u32; 64];
    let mut size = 0u32;
    loop {
        let room = (buf.len() * 4) as u32;
        // SAFETY: the handle is open; `buf` has `room` bytes, and `size` is
        // valid for the call.
        if unsafe { GetKernelObjectSecurity(handle, OWNER_SECURITY_INFORMATION, buf.as_mut_ptr().cast(), room, &mut size) } != 0 {
            break;
        }
        let e = last_error();
        // ERROR_INSUFFICIENT_BUFFER; an owner is a few hundred bytes
        if e.raw_os_error() != Some(122) || size <= room || size > 1 << 20 {
            return Err(e);
        }
        buf.resize(size as usize / 4 + 1, 0);
    }
    let mut sid: PSID = std::ptr::null_mut();
    let mut by_default = 0;
    // SAFETY: `buf` holds the descriptor the call above wrote; both pointers
    // are valid for the call.
    if unsafe { GetSecurityDescriptorOwner(buf.as_mut_ptr().cast(), &mut sid, &mut by_default) } == 0 {
        return Err(last_error());
    }
    // SAFETY: `sid` is null or points into `buf`, which is alive.
    Ok(unsafe { sid_bytes(sid) })
}

/// The text of a security identifier (`S-1-5-32-544`), as Microsoft Learn
/// describes it ("SID Components"); None: the bytes are none.
pub fn sid_text(sid: &[u8]) -> Option<String> {
    let (head, parts) = sid.split_at_checked(8)?;
    if head[0] != 1 || parts.len() != head[1] as usize * 4 {
        return None;
    }
    let authority = head[2..].iter().fold(0u64, |n, b| n << 8 | u64::from(*b));
    let mut text = if authority >> 32 == 0 { format!("S-1-{authority}") } else { format!("S-1-0x{authority:012X}") };
    for part in parts.chunks_exact(4) {
        text.push_str(&format!("-{}", u32::from_le_bytes([part[0], part[1], part[2], part[3]])));
    }
    Some(text)
}

/// The bytes of the identifier with the text `text`; None: it is none.
pub fn sid_from_text(text: &str) -> Option<Vec<u8>> {
    let mut parts = text.split('-');
    if !parts.next()?.eq_ignore_ascii_case("S") || parts.next()? != "1" {
        return None;
    }
    let number = |s: &str| s.bytes().all(|b| b.is_ascii_digit()).then(|| s.parse::<u64>().ok()).flatten();
    let authority = parts.next()?;
    let authority = match authority.strip_prefix("0x").or_else(|| authority.strip_prefix("0X")) {
        Some(hex) if hex.bytes().all(|b| b.is_ascii_hexdigit()) => u64::from_str_radix(hex, 16).ok()?,
        Some(_) => return None,
        None => number(authority)?,
    };
    let below = parts.map(|s| number(s).and_then(|n| u32::try_from(n).ok())).collect::<Option<Vec<u32>>>()?;
    // (SID_MAX_SUB_AUTHORITIES)
    if authority >> 48 != 0 || below.is_empty() || below.len() > 15 {
        return None;
    }
    let mut sid = vec![1, below.len() as u8];
    sid.extend_from_slice(&authority.to_be_bytes()[2..]);
    for part in below {
        sid.extend_from_slice(&part.to_le_bytes());
    }
    Some(sid)
}

/// The name of an account, `DOMAIN\\name` where it has a domain; None: the
/// system knows none. Asks a server when the account is not one of this
/// machine (`accounts.rs`).
pub fn sid_name(sid: &[u8]) -> io::Result<Option<Text>> {
    if sid_text(sid).is_none() {
        return Err(io::Error::from_raw_os_error(1337));
    }
    // (u32, so that the identifier lies as the system wants it)
    let mut held = vec![0u32; sid.len() / 4];
    for (to, from) in held.iter_mut().zip(sid.chunks_exact(4)) {
        *to = u32::from_ne_bytes([from[0], from[1], from[2], from[3]]);
    }
    let (mut name, mut domain) = (vec![0u16; 257], vec![0u16; 257]);
    for _ in 0..3 {
        let (mut n, mut d, mut kind) = (name.len() as u32, domain.len() as u32, 0);
        // SAFETY: `held` is an identifier whose length was checked above;
        // both buffers have the lengths that are given; the three numbers
        // are valid for the call.
        let ok = unsafe {
            LookupAccountSidW(std::ptr::null(), held.as_mut_ptr().cast(), name.as_mut_ptr(), &mut n, domain.as_mut_ptr(), &mut d, &mut kind)
        };
        if ok != 0 {
            let part = |w: &[u16], len: u32| Text::from_wide(&w[..w.iter().position(|c| *c == 0).unwrap_or(w.len()).min(len as usize)]);
            let (own, mut whole) = (part(&name, n), part(&domain, d));
            // (a domain, and an account of the system without one)
            if own.is_empty() || whole.is_empty() {
                whole.push(&own);
            } else {
                whole.push_str("\\");
                whole.push(&own);
            }
            return Ok(Some(whole).filter(|t| !t.is_empty()));
        }
        let e = last_error();
        match e.raw_os_error() {
            // ERROR_NONE_MAPPED
            Some(1332) => return Ok(None),
            // ERROR_INSUFFICIENT_BUFFER
            Some(122) if n.max(d) <= 1 << 16 => {
                name.resize(name.len().max(n as usize), 0);
                domain.resize(domain.len().max(d as usize), 0);
            }
            _ => return Err(e),
        }
    }
    Err(io::Error::from_raw_os_error(122))
}

/// `LSA_OBJECT_ATTRIBUTES`: the system does not look at it, "initialize the
/// members to 0 or NULL" (Microsoft Learn, "LsaOpenPolicy").
#[repr(C)]
struct LsaObjectAttributes {
    length: u32,
    root: HANDLE,
    name: *const std::ffi::c_void,
    attributes: u32,
    descriptor: *const std::ffi::c_void,
    service: *const std::ffi::c_void,
}

/// `POLICY_ACCOUNT_DOMAIN_INFO`: a name, counted in bytes, and an identifier.
#[repr(C)]
struct PolicyAccountDomain {
    name_length: u16,
    name_room: u16,
    name: *const u16,
    sid: PSID,
}

#[link(name = "advapi32")]
unsafe extern "system" {
    fn LsaOpenPolicy(system: *const std::ffi::c_void, attributes: *const LsaObjectAttributes, access: u32, policy: *mut isize) -> i32;
    fn LsaQueryInformationPolicy(policy: isize, class: i32, info: *mut *mut std::ffi::c_void) -> i32;
    fn LsaFreeMemory(info: *const std::ffi::c_void) -> i32;
    fn LsaClose(policy: isize) -> i32;
}

/// The identifier of this machine, which the ones of its accounts begin
/// with. None: it cannot be told.
///
/// It is read from the policy of this machine (the account domain): that is
/// a setting, and no name is looked up for it.
pub fn machine_sid() -> Option<String> {
    static KNOWN: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    if let Some(known) = KNOWN.get() {
        return Some(known.clone());
    }
    const POLICY_VIEW_LOCAL_INFORMATION: u32 = 1;
    const POLICY_ACCOUNT_DOMAIN_INFORMATION: i32 = 5;
    let nothing = LsaObjectAttributes {
        length: 0,
        root: std::ptr::null_mut(),
        name: std::ptr::null(),
        attributes: 0,
        descriptor: std::ptr::null(),
        service: std::ptr::null(),
    };
    let (mut policy, mut info) = (0isize, std::ptr::null_mut());
    // SAFETY: a null name is this machine; `nothing` and `policy` are valid
    // for the call.
    if unsafe { LsaOpenPolicy(std::ptr::null(), &nothing, POLICY_VIEW_LOCAL_INFORMATION, &mut policy) } < 0 {
        return None;
    }
    // SAFETY: `policy` was opened above; `info` is valid for the call.
    let rc = unsafe { LsaQueryInformationPolicy(policy, POLICY_ACCOUNT_DOMAIN_INFORMATION, &mut info) };
    // SAFETY: when the call succeeded, `info` is null or a structure of this
    // class whose identifier stays until it is freed.
    let sid = unsafe {
        if rc < 0 { None } else { info.cast::<PolicyAccountDomain>().as_ref().and_then(|info| sid_bytes(info.sid)) }
    };
    // SAFETY: `info` was made by the call above and nothing points into it
    // any more; `policy` is closed once.
    unsafe {
        if !info.is_null() {
            LsaFreeMemory(info);
        }
        LsaClose(policy);
    }
    let text = sid.and_then(|sid| sid_text(&sid)).filter(|t| t.starts_with("S-1-5-21-"))?;
    Some(KNOWN.get_or_init(|| text).clone())
}

#[cfg(test)]
mod owner_tests {
    use super::*;

    #[test]
    fn identifiers_and_their_texts() {
        for text in ["S-1-0-0", "S-1-5-32-544", "S-1-5-21-1-4294967295-3-500", "S-1-0x0100000000FF-7", "S-1-4294967295-1"] {
            assert_eq!(sid_text(&sid_from_text(text).unwrap()).as_deref(), Some(text));
        }
        assert_eq!(sid_from_text("s-1-5-18").unwrap(), [1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]);
        assert!(sid_from_text(&format!("S-1-5{}", "-7".repeat(15))).is_some());
        for text in ["", "S", "S-1", "S-1-5", "S-1-5-", "S-1--5", "S-1-5-+1", "S-1-5- 1", "S-1-5-4294967296", "S-1-0x-1", "S-1-0x1000000000000-1", "S-1-281474976710656-1"] {
            assert_eq!(sid_from_text(text), None, "{text}");
        }
        for bytes in [&[][..], &[1], &[1, 1, 0, 0, 0, 0, 0, 5], &[1, 0, 0, 0, 0, 0, 0, 5, 1], &[2, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]] {
            assert_eq!(sid_text(bytes), None, "{bytes:?}");
            assert!(sid_name(bytes).is_err());
        }
    }
}

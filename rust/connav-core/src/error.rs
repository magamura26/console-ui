//! The one error type of the engine.
//!
//! An error is a stable machine code, the system's error number when a
//! system call failed, and the path it is about. The engine makes no
//! sentence for the user: `apps/connav` does, from the code (plan, call 15).
//! `detail` is for a log or a bug report, never for the screen as it is.

use std::fmt;
use std::io;

use crate::text::Text;

pub type Result<T> = std::result::Result<T, Error>;

/// What went wrong. The string of each code (`as_str`) is part of
/// `ENGINE_ABI`: Python compares it.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Code {
    /// The file or folder is not there.
    NotFound,
    /// The system refused: rights, a read-only attribute, a missing privilege.
    Permission,
    /// The target is there already.
    Exists,
    /// A folder that should be empty holds something.
    NotEmpty,
    /// A folder was expected, a part of the path is none.
    NotADirectory,
    /// A file was expected, this is a folder.
    IsADirectory,
    /// Another program holds the file (a sharing or lock violation).
    Busy,
    /// No room left on the volume, or the quota is used up.
    NoSpace,
    /// The volume takes no writes.
    ReadOnly,
    /// A rename across two volumes: copy and delete instead.
    CrossDevice,
    /// Links that point in a circle, or too many of them.
    Loop,
    /// The drive has no medium, or the volume is not reachable.
    NotReady,
    /// The call took too long.
    TimedOut,
    /// The connection to a remote side is gone.
    Disconnected,
    /// The name cannot be a name here (an empty part, a NUL, a character the
    /// system forbids, a path that is not absolute).
    InvalidName,
    /// The mask is not a mask (a class that does not close, a reversed range).
    InvalidMask,
    /// A wrong argument that is neither a name nor a mask.
    InvalidArgument,
    /// The provider, or this build, cannot do that.
    Unsupported,
    /// The caller stopped it.
    Cancelled,
    /// The object was closed before the call.
    Closed,
    /// Data that should have a form does not have it (an archive, a packet).
    Corrupt,
    /// A limit of the engine was reached (member count, size, depth).
    Limit,
    /// A bug in the engine: a panic was caught.
    Internal,
    /// Any other failure of a system call; `errno` says which.
    Io,
    /// A code of a later module that this list does not have yet.
    Other(&'static str),
}

impl Code {
    pub fn as_str(self) -> &'static str {
        match self {
            Code::NotFound => "not-found",
            Code::Permission => "permission",
            Code::Exists => "exists",
            Code::NotEmpty => "not-empty",
            Code::NotADirectory => "not-a-directory",
            Code::IsADirectory => "is-a-directory",
            Code::Busy => "busy",
            Code::NoSpace => "no-space",
            Code::ReadOnly => "read-only",
            Code::CrossDevice => "cross-device",
            Code::Loop => "loop",
            Code::NotReady => "not-ready",
            Code::TimedOut => "timed-out",
            Code::Disconnected => "disconnected",
            Code::InvalidName => "invalid-name",
            Code::InvalidMask => "invalid-mask",
            Code::InvalidArgument => "invalid-argument",
            Code::Unsupported => "unsupported",
            Code::Cancelled => "cancelled",
            Code::Closed => "closed",
            Code::Corrupt => "corrupt",
            Code::Limit => "limit",
            Code::Internal => "internal",
            Code::Io => "io",
            Code::Other(s) => s,
        }
    }
}

#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Error {
    pub code: Code,
    /// The system's number: `errno` on Unix, the Win32 error code on Windows
    /// (what Python calls `winerror`). 0 when no system call failed.
    pub errno: i32,
    /// What the call was about, as a provider path or a location text.
    pub path: Option<Text>,
    /// Extra words for a log; not translated, not shown as they are.
    pub detail: Option<String>,
    /// With the code `network-link`: the text of the link that was not
    /// passed, as the link holds it. `path` is that link then, and the two
    /// are a pair that `Allowed` takes. None: no link (a place on another
    /// machine that nobody named), or one whose text cannot be read.
    pub link: Option<Text>,
    /// With the code `network-link`: why the place counts as away. With
    /// `unsupported` it may be `reason::JUNCTION`. With `permission` from a
    /// change of attributes: what refuses it, where that is known. One of
    /// `provider::reason`.
    pub reason: Option<&'static str>,
}

impl Error {
    pub fn new(code: Code) -> Error {
        Error { code, errno: 0, path: None, detail: None, link: None, reason: None }
    }

    pub fn with_path(mut self, path: &Text) -> Error {
        self.path = Some(path.clone());
        self
    }

    pub fn with_detail(mut self, detail: impl Into<String>) -> Error {
        self.detail = Some(detail.into());
        self
    }

    pub fn with_link(mut self, text: Option<Text>) -> Error {
        self.link = text;
        self
    }

    pub fn with_reason(mut self, reason: &'static str) -> Error {
        self.reason = Some(reason);
        self
    }

    pub fn with_errno(mut self, errno: i32) -> Error {
        self.errno = errno;
        self
    }

    /// Does it say that a place on another machine was not gone to? A job
    /// leaves such an entry out and asks no question.
    pub fn leads_away(&self) -> bool {
        self.code == Code::Other(crate::provider::NETWORK_LINK) || self.reason == Some(crate::provider::reason::JUNCTION)
    }

    pub fn unsupported(what: &str) -> Error {
        Error::new(Code::Unsupported).with_detail(what)
    }

    pub fn cancelled() -> Error {
        Error::new(Code::Cancelled)
    }

    /// From a failed system call about `path`.
    pub fn from_io(e: &io::Error, path: &Text) -> Error {
        let errno = e.raw_os_error().unwrap_or(0);
        Error { code: code_of(e), errno, path: Some(path.clone()), detail: None, link: None, reason: None }
    }

    /// From a failed system call that names no path.
    pub fn from_io_bare(e: &io::Error) -> Error {
        Error { code: code_of(e), errno: e.raw_os_error().unwrap_or(0), path: None, detail: None, link: None, reason: None }
    }

    /// From the system's number alone (see `errno`).
    pub fn from_os(errno: i32, path: &Text) -> Error {
        Error::from_io(&io::Error::from_raw_os_error(errno), path)
    }

    pub fn is(&self, code: Code) -> bool {
        self.code == code
    }
}

/// The code of a failed system call: the system's number where it says more
/// than the kind Rust derives from it.
fn code_of(e: &io::Error) -> Code {
    if let Some(n) = e.raw_os_error() {
        if let Some(code) = code_of_os(n) {
            return code;
        }
    }
    use io::ErrorKind as K;
    match e.kind() {
        K::NotFound => Code::NotFound,
        K::PermissionDenied => Code::Permission,
        K::AlreadyExists => Code::Exists,
        K::DirectoryNotEmpty => Code::NotEmpty,
        K::NotADirectory => Code::NotADirectory,
        K::IsADirectory => Code::IsADirectory,
        K::ResourceBusy => Code::Busy,
        K::StorageFull | K::QuotaExceeded => Code::NoSpace,
        K::ReadOnlyFilesystem => Code::ReadOnly,
        K::CrossesDevices => Code::CrossDevice,
        K::TimedOut => Code::TimedOut,
        K::InvalidFilename => Code::InvalidName,
        K::InvalidInput => Code::InvalidArgument,
        K::Unsupported => Code::Unsupported,
        K::Interrupted => Code::Cancelled,
        K::BrokenPipe | K::ConnectionReset | K::ConnectionAborted | K::NotConnected | K::UnexpectedEof => {
            Code::Disconnected
        }
        _ => Code::Io,
    }
}

#[cfg(windows)]
fn code_of_os(n: i32) -> Option<Code> {
    // winerror.h
    Some(match n {
        2 | 3 | 15 | 53 | 67 => Code::NotFound, // FILE_NOT_FOUND, PATH_NOT_FOUND, INVALID_DRIVE, BAD_NETPATH, BAD_NET_NAME
        5 => Code::Permission,                  // ACCESS_DENIED
        1314 => Code::Other(crate::provider::NO_PRIVILEGE), // PRIVILEGE_NOT_HELD
        17 => Code::CrossDevice,                // NOT_SAME_DEVICE
        19 => Code::ReadOnly,                   // WRITE_PROTECT
        21 => Code::NotReady,                   // NOT_READY
        32 | 33 => Code::Busy,                  // SHARING_VIOLATION, LOCK_VIOLATION
        39 | 112 => Code::NoSpace,              // HANDLE_DISK_FULL, DISK_FULL
        80 | 183 => Code::Exists,               // FILE_EXISTS, ALREADY_EXISTS
        123 | 161 | 206 => Code::InvalidName,   // INVALID_NAME, BAD_PATHNAME, FILENAME_EXCED_RANGE
        145 => Code::NotEmpty,                  // DIR_NOT_EMPTY
        267 => Code::NotADirectory,             // DIRECTORY
        336 => Code::IsADirectory,              // DIRECTORY_NOT_SUPPORTED
        1920 => Code::Permission,               // CANT_ACCESS_FILE
        1921 => Code::Loop,                     // CANT_RESOLVE_FILENAME
        _ => return None,
    })
}

#[cfg(unix)]
fn code_of_os(n: i32) -> Option<Code> {
    Some(match n {
        libc::ENOENT => Code::NotFound,
        libc::EACCES | libc::EPERM => Code::Permission,
        libc::EEXIST => Code::Exists,
        libc::ENOTEMPTY => Code::NotEmpty,
        libc::ENOTDIR => Code::NotADirectory,
        libc::EISDIR => Code::IsADirectory,
        libc::EBUSY | libc::ETXTBSY => Code::Busy,
        libc::ENOSPC | libc::EDQUOT => Code::NoSpace,
        libc::EROFS => Code::ReadOnly,
        libc::EXDEV => Code::CrossDevice,
        libc::ELOOP => Code::Loop,
        libc::ETIMEDOUT => Code::TimedOut,
        libc::ENAMETOOLONG | libc::EILSEQ => Code::InvalidName,
        libc::ENOTSUP => Code::Unsupported,
        _ => return None,
    })
}

#[cfg(not(any(unix, windows)))]
fn code_of_os(_n: i32) -> Option<Code> {
    None
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.code.as_str())?;
        if let Some(p) = &self.path {
            write!(f, ": {}", p)?;
        }
        if self.errno != 0 {
            write!(f, " (system error {})", self.errno)?;
        }
        if let Some(d) = &self.detail {
            write!(f, " [{}]", d)?;
        }
        Ok(())
    }
}

impl std::error::Error for Error {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codes_are_stable_strings() {
        assert_eq!(Code::NotFound.as_str(), "not-found");
        assert_eq!(Code::NotADirectory.as_str(), "not-a-directory");
        assert_eq!(Code::Other("sftp-auth").as_str(), "sftp-auth");
    }

    #[test]
    fn a_missing_file_is_not_found_with_its_number() {
        let p = Text::from("no/such/file/anywhere");
        let e = std::fs::metadata("no/such/file/anywhere").unwrap_err();
        let err = Error::from_io(&e, &p);
        assert_eq!(err.code, Code::NotFound);
        assert!(err.errno == 2 || err.errno == 3, "{}", err.errno);
        assert_eq!(err.path.as_ref(), Some(&p));
        assert!(err.to_string().starts_with("not-found: no/such/file/anywhere"));
    }
}

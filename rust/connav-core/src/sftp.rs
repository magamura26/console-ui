//! SFTP panels: version 3 of the protocol (draft-ietf-secsh-filexfer-02)
//! over the pipes of the program `sshproc.rs` starts.
//!
//! A location is `sftp:<site>/<path>`: the provider's path is `<site>` and
//! the absolute path on the server. The site names a session that
//! `Engine::sftp` (`Sites::open`) opened; the list of sites is the caller's.
//! A location whose site has no session is the error `not-connected`, and
//! nothing is started or looked up for it. `sftp:<site>` without a path
//! names no folder here (its entries would have the locations of the
//! server's root): `Sites::open` and `Sites::state` give the location of the
//! start folder.
//!
//! The packet layer. Numbers, layouts and status codes are those of the
//! draft; of the extensions of OpenSSH (its file `PROTOCOL`) only
//! `posix-rename@openssh.com` is used, and only when the server's version
//! answer names it with the version "1". One thread reads the answers and
//! hands each to the call that asked, by its request id; calls of many
//! threads go over one session. Nothing the server sends is trusted:
//!
//! * a packet is `MAX_PACKET` bytes at the most (256 KiB of data and room
//!   for its head); its length is checked before a byte is allocated;
//! * a name is `MAX_NAME` bytes at the most, a handle `MAX_HANDLE` (the
//!   draft's 256), a listing answer says no more names than it has bytes
//!   for, and no field reaches past the end of its packet;
//! * an answer to a request nobody made, a second answer to one, an answer
//!   of a type the request does not have, attribute flags version 3 does not
//!   have, a short packet: each is the error `protocol`, and the session
//!   ends with it. The calls that wait at that moment get that error; every
//!   call after it gets `not-connected`.
//!
//! A session that ended stays ended: the process is gone (`sshproc::Proc::
//! end`), every call is `not-connected` with what ssh said as the detail,
//! and nothing connects again by itself, neither a job nor a listing. A new
//! `Sites::open` is the user's.
//!
//! Questions of ssh. A session that is opened with `OpenOptions::ask` has a
//! channel over which ssh's helper program brings each question of ssh
//! (`askpass.rs`): the password of the account and the passphrase of the key
//! file are answered from the secret store, everything else is a `Question`
//! in `State` that the user answers (`Sites::answer`). While a helper is
//! being answered the time limit of the session stands still. A question
//! gets an answer until the session is open or has failed, and not after;
//! the channel stays, saying "no answer", until the program has ended. When
//! a session is given up before it is open its program ends first, and then a
//! helper that waits hears that there is no answer (`Core::fail`). A
//! session that failed because the password was not taken ends as
//! `sftp-password`, with `reason` `saved` or `typed`.
//!
//! Requests in a row. A read asks for up to `WINDOW` pieces of `CHUNK` bytes
//! before the first answer is there, a write sends as many, a listing asks
//! `READ_AHEAD` times ahead. A read that gives fewer bytes than were asked
//! for is no end: what follows it is asked for again from there.
//!
//! Names are bytes. A name of the server is `Text::from_bytes` of them
//! (UTF-8 as it is, any other byte escaped as on Linux), and the same bytes
//! go back. A listing leaves out `.` and `..`, and a name that is empty or
//! holds a `/` or a NUL: such a name is never part of a path, and the session
//! keeps a note about it (`State::notes`).
//!
//! What the protocol gives of an entry: size, owner and group as numbers,
//! the mode, the times of the last change and the last access in seconds.
//! No identity (device and inode), no change time, no names of owners (the
//! server has a text form with names, which nobody is to read; `people.rs`
//! says where names come from). So:
//!
//! * "the same file" is told by its path, and a move that had to copy
//!   removes its source by the name (`ops.rs`);
//! * `replaces` compares size and modification time (whole seconds), for a
//!   link its text, and that the entry is no folder; the writer looks again
//!   right before the new file takes the name. The look and the rename are
//!   two requests;
//! * the mode of a file that is read for a copy has set-user-id and
//!   set-group-id cleared (`Reader::stat`); a listing shows them;
//! * owner and group are not kept by a copy (`Caps::OWNER` is not set:
//!   numbers of one machine mean nothing on another); the job `attrs` sets
//!   them by number.
//!
//! Folders. Version 3 names every entry by its path and has no request that
//! is relative to an open folder, so a job works with `provider::PathDir`. A
//! folder that somebody replaces by a link on the server between two steps
//! leads the job to where that link points on the same server, never to this
//! machine: a link of the server is text of the server and is followed only
//! there. Before something is taken away or replaced, each folder on the way to
//! it is looked at once more (`Dir::check_place`), with one `SSH_FXP_LSTAT` for
//! each, all sent before the first answer is waited for (`no_folder`). One
//! `SSH_FXP_REALPATH` would not do: version 3 does not say that it looks through
//! links, and a server that only tidies the text would say yes to every place.
//!
//! What a server shows is not trusted (`Provider::untrusted`; `ops.rs`,
//! "Servers"): a link that is copied to this machine is made only with a
//! text that stays in the folder that is copied into, and a file or folder
//! arrives with `0o755` of its mode at the most.
//!
//! Folders a job makes. A job makes a folder for its owner alone, fills it,
//! and gives it its mode then (`Dir::mkdir_private`). Here that is
//! `SSH_FXP_MKDIR` with the mode `0o700`, a look at what the server made of
//! it (it may not take the attribute), and `SSH_FXP_SETSTAT` when the folder
//! is open to others: three requests at the most, before the first entry is
//! written into it. A `SETSTAT` that fails, or a look that does, is the note
//! `attrs` of the job, and the job goes on; a server that answers "done" to
//! the `SETSTAT` and changes nothing is not noticed. A folder whose source
//! has no mode to keep (one of Windows, or `keep_mode` off) gets the mode a
//! folder has that the server makes without one in that place. The protocol
//! does not tell it, and it is not the same everywhere on a server (a
//! default access list is inherited from the folder above), so it is looked
//! up for each such folder, in the folder itself when it is filled: a
//! folder `mode~<16 hex>.connav-new` is made without a mode inside it, where
//! nobody else can enter, looked at and removed. It gets what the entries
//! of that folder get; a default access list is what the folder has from
//! the one it was made in, so that is what the folder would have got too.
//! That is three requests for each folder that has no mode to keep; what
//! was found for one folder is never used for another. When it cannot be
//! done the folder stays `0o700`. A server that does not remove the folder
//! again would keep one in every folder of a copy: after the first that
//! stays, which is a note of the job, the session makes no more of them, and
//! the folders after it stay `0o700` (`Session::no_probe`).
//!
//! Writing. A new file is written as `<start>~<16 hex>.connav-part`, created
//! and never opened, and gets its name by a rename when it is whole. The
//! rename and the removal of a file that is given up go by the path, so it
//! never has the plain name `<name>.connav-part`: when the folder was
//! exchanged meanwhile, that could be a part file of somebody else:
//!
//! * `Create`: `SSH_FXP_RENAME`, which by the draft fails when the name is
//!   taken (`exists`);
//! * `Replace`: `posix-rename@openssh.com` where the server has it, one
//!   step. Else what has the name is renamed aside (`<start>~<16
//!   hex>.connav-old`), the part file is renamed in, and the old entry is
//!   removed; when the second rename fails the old entry gets its name back.
//!   Nothing is lost, and for a moment the name is free;
//! * the mode and the times are put on the open file before the rename. With
//!   a mode to keep, or with `rights`, the part file is made with 0600; else
//!   it is made with what the source's mode asks for and the server's umask
//!   leaves, and nothing changes it;
//! * `rights`: owner, group and mode of the file that is replaced are put on
//!   the open part file and read back before the rename (`keep_rights`);
//!   what cannot be put on is `rights-not-kept`, or with `owner-only` a file
//!   for its owner alone. An access list of the server is not shown by
//!   version 3 and is not carried;
//! * `Append` writes behind the end of the file itself; `abort` cuts it back.
//!
//! What one word of the server stands for. `SSH_FX_FAILURE` is its answer to
//! everything that is not "no such file" or "permission denied". After it
//! the call looks what is there, so that the error has the code the engine
//! goes by: `exists` (make a folder, rename, create), `not-empty` and
//! `not-a-directory` (remove a folder), `is-a-directory` (remove a file). A
//! rename that fails that way where the source is there and the new name is
//! free is taken for one across two volumes of the server (`cross-device`):
//! a move then copies and removes.
//!
//! A site is reached over one kind of session, SFTP or a shell (`scpshell.rs`;
//! `OpenOptions::scheme`). Both kinds are in the one list `Sites` keeps, so a
//! site has one session at the most; how it is opened, asked, ended and
//! described is the same and is here.
//!
//! Names of owners. When a listing first shows an owner, `/etc/passwd` and
//! `/etc/group` are read over the session (`people_of`): a look (what is no
//! regular file is not opened, since a server that opens a pipe waits for its
//! other end), the open, the reads, one after the other, and the close, for
//! each of the two paths. That is eight requests in a session for files that
//! fit into one answer, and two where the files are not there. With
//! `OpenOptions::names` the session starts its program once more when it has
//! opened, for a shell of the host in the way of `scpshell.rs`, has the names
//! told there and ends it, before `Sites::open` answers. What that login asks
//! is a question of the same session (`Sites::question`). A password that
//! was typed is not kept for it. When it fails, for whatever reason, the
//! session is open all the same, and the two files are what is left.
//! `Sites::leave_names` ends it, and it alone: its program goes, and with it
//! every question it would still ask. It also goes with the session, however
//! that ends.
//!
//! There is no trash on a server: `trash::put` says `no-trash`, the job asks
//! (question `trash`), and `no_trash` = `delete` or `trash` = false removes
//! for good.

use std::collections::{HashMap, VecDeque};
use std::io::Read;
use std::process::ChildStdout;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::askpass::{self, Ask, Channel, Desk, Question};
use crate::engine::Shared;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::ftp;
use crate::local::PART_SUFFIX;
use crate::location::{Location, SCP, SFTP, SITES};
use crate::ops::{beside, NEW_SUFFIX, OLD_SUFFIX};
use crate::people::{self, People, Tables};
use crate::provider::{
    Attrs, Caps, Control, Entry, Expected, LinkKind, Provider, Reader, Rights, Stat, Target, WriteMode, WriteOptions, Writer, BROKEN, CHANGED, DIR, EXEC, HIDDEN, LINK,
    RIGHTS_NOT_KEPT, SPECIAL,
};
use crate::scpshell::{self, Shell};
use crate::secrets::{Secret, Store};
use crate::sshproc::{self, clean, Proc};
use crate::sys;
use crate::text::Text;

/// The code of the error: the site has no session, or its session ended.
pub const NOT_CONNECTED: &str = "not-connected";
/// The code of the error: the server sent what the protocol does not allow.
pub const PROTOCOL: &str = "protocol";

/// Bytes of data one packet of the server may carry.
pub const MAX_DATA: usize = 256 * 1024;
/// The longest packet that is read: `MAX_DATA` and its head.
pub const MAX_PACKET: usize = MAX_DATA + 1024;
/// The longest name, in bytes.
pub const MAX_NAME: usize = 32_767;
/// The longest handle (the draft, "File Handles").
pub const MAX_HANDLE: usize = 256;
/// Bytes one read or write request asks for: the draft has servers take
/// packets of 34,000 bytes, "which allows reads and writes of up to 32768".
pub const CHUNK: usize = 32 * 1024;
/// Read or write requests of one file that wait for their answers.
pub const WINDOW: usize = 16;
/// Listing requests that are sent ahead.
pub const READ_AHEAD: usize = 4;
/// How long the server has for its version answer unless the caller says.
pub const START_TIMEOUT: Duration = Duration::from_secs(30);
/// Notes a session keeps: the last ones.
const NOTES_KEPT: usize = 32;
/// How long a call that waits sleeps before it looks whether to stop.
pub(crate) const TICK: Duration = Duration::from_millis(50);
/// How long the removal of a part file may take when a writer is given up.
pub(crate) const PATIENCE: Duration = Duration::from_secs(10);

/// Packet types (the draft, section 3).
mod fxp {
    pub const INIT: u8 = 1;
    pub const VERSION: u8 = 2;
    pub const OPEN: u8 = 3;
    pub const CLOSE: u8 = 4;
    pub const READ: u8 = 5;
    pub const WRITE: u8 = 6;
    pub const LSTAT: u8 = 7;
    pub const FSTAT: u8 = 8;
    pub const SETSTAT: u8 = 9;
    pub const FSETSTAT: u8 = 10;
    pub const OPENDIR: u8 = 11;
    pub const READDIR: u8 = 12;
    pub const REMOVE: u8 = 13;
    pub const MKDIR: u8 = 14;
    pub const RMDIR: u8 = 15;
    pub const REALPATH: u8 = 16;
    pub const STAT: u8 = 17;
    pub const RENAME: u8 = 18;
    pub const READLINK: u8 = 19;
    pub const SYMLINK: u8 = 20;
    pub const STATUS: u8 = 101;
    pub const HANDLE: u8 = 102;
    pub const DATA: u8 = 103;
    pub const NAME: u8 = 104;
    pub const ATTRS: u8 = 105;
    pub const EXTENDED: u8 = 200;
    pub const EXTENDED_REPLY: u8 = 201;
}

/// Status codes (the draft, section 7).
mod fx {
    pub const OK: u32 = 0;
    pub const EOF: u32 = 1;
    pub const NO_SUCH_FILE: u32 = 2;
    pub const PERMISSION_DENIED: u32 = 3;
    pub const FAILURE: u32 = 4;
    pub const BAD_MESSAGE: u32 = 5;
    pub const NO_CONNECTION: u32 = 6;
    pub const CONNECTION_LOST: u32 = 7;
    pub const OP_UNSUPPORTED: u32 = 8;
}

/// Attribute flags (the draft, section 5).
mod attr {
    pub const SIZE: u32 = 0x0000_0001;
    pub const UIDGID: u32 = 0x0000_0002;
    pub const PERMISSIONS: u32 = 0x0000_0004;
    pub const ACMODTIME: u32 = 0x0000_0008;
    pub const EXTENDED: u32 = 0x8000_0000;
}

/// Open flags (the draft, section 6.3).
mod fxf {
    pub const READ: u32 = 0x0000_0001;
    pub const WRITE: u32 = 0x0000_0002;
    pub const CREAT: u32 = 0x0000_0008;
    pub const EXCL: u32 = 0x0000_0020;
}

/// The version this engine speaks.
const VERSION: u32 = 3;
/// Looks that are asked for before the first answer is waited for (`no_folder`).
const TOGETHER: usize = 32;
/// The one extension that is used, and the version of it.
const POSIX_RENAME: &str = "posix-rename@openssh.com";

/// The mode of a folder for its owner alone.
pub(crate) const PRIVATE: u32 = 0o700;

pub(crate) const S_IFMT: u32 = 0o170_000;
pub(crate) const S_IFDIR: u32 = 0o040_000;
pub(crate) const S_IFLNK: u32 = 0o120_000;
pub(crate) const S_IFREG: u32 = 0o100_000;

pub(crate) fn protocol(why: impl Into<String>) -> Error {
    Error::new(Code::Other(PROTOCOL)).with_detail(why)
}

pub(crate) fn not_connected(why: impl Into<String>) -> Error {
    Error::new(Code::Other(NOT_CONNECTED)).with_detail(why)
}

pub(crate) fn changed(why: &str) -> Error {
    Error::new(Code::Other(CHANGED)).with_detail(why)
}

/// Did the server say no more than that it failed (module text)?
fn vague(e: &Error) -> bool {
    e.code == Code::Io
}

/// An error that is about the session and not about the entry.
pub(crate) fn of_session(e: &Error) -> bool {
    matches!(e.code, Code::Cancelled | Code::TimedOut) || e.code == Code::Other(NOT_CONNECTED) || e.code == Code::Other(PROTOCOL)
}

// ---------------------------------------------------------------------------
// packets
// ---------------------------------------------------------------------------

/// What the protocol says of an entry (the draft, section 5), and what a
/// request sets. Times: access, then modification, seconds since 1970.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct Facts {
    size: Option<u64>,
    owner: Option<(u32, u32)>,
    mode: Option<u32>,
    times: Option<(u32, u32)>,
}

impl Facts {
    fn is_dir(&self) -> bool {
        self.mode.is_some_and(|m| m & S_IFMT == S_IFDIR)
    }

    fn is_link(&self) -> bool {
        self.mode.is_some_and(|m| m & S_IFMT == S_IFLNK)
    }

    /// Neither a file, a folder nor a link. A mode without its type bits
    /// (the draft asks for the permission bits only) counts as a file.
    fn is_special(&self) -> bool {
        self.mode.is_some_and(|m| !matches!(m & S_IFMT, S_IFDIR | S_IFLNK | S_IFREG | 0))
    }

    fn stat(&self) -> Stat {
        let ns = |seconds: u32| i128::from(seconds) * 1_000_000_000;
        Stat {
            size: self.size,
            mtime_ns: self.times.map(|t| ns(t.1)),
            atime_ns: self.times.map(|t| ns(t.0)),
            mode: self.mode,
            uid: self.owner.map(|o| o.0),
            gid: self.owner.map(|o| o.1),
            ..Stat::default()
        }
    }
}

/// A packet that is being made: its length, its type, its fields.
struct Out(Vec<u8>);

impl Out {
    fn new(kind: u8) -> Out {
        Out(vec![0, 0, 0, 0, kind])
    }

    fn u32(mut self, v: u32) -> Out {
        self.0.extend_from_slice(&v.to_be_bytes());
        self
    }

    fn u64(mut self, v: u64) -> Out {
        self.0.extend_from_slice(&v.to_be_bytes());
        self
    }

    /// A string: its length, then its bytes.
    fn bytes(mut self, b: &[u8]) -> Out {
        self.0.extend_from_slice(&(b.len() as u32).to_be_bytes());
        self.0.extend_from_slice(b);
        self
    }

    fn facts(self, f: &Facts) -> Out {
        let mut flags = 0;
        for (there, bit) in [(f.size.is_some(), attr::SIZE), (f.owner.is_some(), attr::UIDGID), (f.mode.is_some(), attr::PERMISSIONS), (f.times.is_some(), attr::ACMODTIME)] {
            if there {
                flags |= bit;
            }
        }
        let mut out = self.u32(flags);
        if let Some(size) = f.size {
            out = out.u64(size);
        }
        if let Some((uid, gid)) = f.owner {
            out = out.u32(uid).u32(gid);
        }
        if let Some(mode) = f.mode {
            out = out.u32(mode);
        }
        if let Some((atime, mtime)) = f.times {
            out = out.u32(atime).u32(mtime);
        }
        out
    }

    fn done(mut self) -> Vec<u8> {
        let len = (self.0.len() - 4) as u32;
        self.0[..4].copy_from_slice(&len.to_be_bytes());
        self.0
    }
}

/// The fields of a packet that came. Every length is checked against what
/// is left of the packet before anything is taken.
struct In<'a> {
    rest: &'a [u8],
}

impl<'a> In<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        if self.rest.len() < n {
            return Err(protocol("a short packet"));
        }
        let (head, rest) = self.rest.split_at(n);
        self.rest = rest;
        Ok(head)
    }

    fn u32(&mut self) -> Result<u32> {
        let b = self.take(4)?;
        Ok(u32::from_be_bytes([b[0], b[1], b[2], b[3]]))
    }

    fn u64(&mut self) -> Result<u64> {
        Ok((u64::from(self.u32()?) << 32) | u64::from(self.u32()?))
    }

    fn string(&mut self, most: usize, what: &str) -> Result<&'a [u8]> {
        let n = self.u32()? as usize;
        if n > most {
            return Err(protocol(format!("{what} of {n} bytes; the most is {most}")));
        }
        self.take(n)
    }

    fn facts(&mut self) -> Result<Facts> {
        let flags = self.u32()?;
        if flags & !(attr::SIZE | attr::UIDGID | attr::PERMISSIONS | attr::ACMODTIME | attr::EXTENDED) != 0 {
            return Err(protocol(format!("attribute flags {flags:#x}, which version 3 does not have")));
        }
        let mut f = Facts::default();
        if flags & attr::SIZE != 0 {
            f.size = Some(self.u64()?);
        }
        if flags & attr::UIDGID != 0 {
            f.owner = Some((self.u32()?, self.u32()?));
        }
        if flags & attr::PERMISSIONS != 0 {
            f.mode = Some(self.u32()?);
        }
        if flags & attr::ACMODTIME != 0 {
            f.times = Some((self.u32()?, self.u32()?));
        }
        if flags & attr::EXTENDED != 0 {
            // pairs of a name and a value; none is used
            let count = self.u32()? as usize;
            if count > self.rest.len() / 8 {
                return Err(protocol("more extended attributes than the packet has bytes for"));
            }
            for _ in 0..count {
                self.string(usize::MAX, "an attribute")?;
                self.string(usize::MAX, "an attribute")?;
            }
        }
        Ok(f)
    }
}

/// An answer: its type, and the whole packet (type, request id, fields).
struct Reply {
    kind: u8,
    body: Vec<u8>,
}

impl Reply {
    fn fields(&self) -> In<'_> {
        In { rest: self.body.get(5..).unwrap_or(&[]) }
    }
}

/// The error a status of the server is (the draft, section 7), or None for
/// `SSH_FX_OK`. `SSH_FX_EOF` is `Code::Other("eof")`, which no caller sees.
fn status_error(code: u32, message: &[u8]) -> Option<Error> {
    const EOF: &str = "eof";
    let said: String = clean(message).chars().take(300).collect();
    let (code, what) = match code {
        fx::OK => return None,
        fx::EOF => return Some(Error::new(Code::Other(EOF))),
        fx::NO_SUCH_FILE => (Code::NotFound, String::new()),
        fx::PERMISSION_DENIED => (Code::Permission, String::new()),
        fx::FAILURE => (Code::Io, "the server says that it failed, and not why".to_string()),
        fx::BAD_MESSAGE => (Code::InvalidArgument, "the server does not take the request".to_string()),
        fx::OP_UNSUPPORTED => (Code::Unsupported, "the server does not do that".to_string()),
        fx::NO_CONNECTION | fx::CONNECTION_LOST => (Code::Io, format!("status {code}, which no server sends")),
        other => (Code::Io, format!("status {other}, which version 3 does not have")),
    };
    let detail = [what, said].into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(": ");
    let e = Error::new(code);
    Some(if detail.is_empty() { e } else { e.with_detail(detail) })
}

fn is_eof(e: &Error) -> bool {
    e.code == Code::Other("eof")
}

// ---------------------------------------------------------------------------
// one session
// ---------------------------------------------------------------------------

/// What became of a request.
enum Slot {
    /// Its answer has not come.
    Wait,
    Done(Reply),
    /// Nobody waits any more: the answer is dropped when it comes.
    Dropped,
}

/// What the server said of itself, once the session is open.
#[derive(Clone, Debug)]
pub(crate) struct Server {
    extensions: Vec<(String, String)>,
    posix_rename: bool,
    /// It names an extension of OpenSSH: `SSH_FXP_SYMLINK` takes its two
    /// paths the other way round there (OpenSSH, `PROTOCOL`, section 4.1).
    openssh: bool,
    /// The folder the server starts in, and the one the site entry names:
    /// location texts.
    home: Text,
    start: Text,
}

impl Server {
    fn opened(&self, scheme: &str) -> Opened {
        let version = if scheme == SFTP { VERSION } else { 0 };
        Opened { version, extensions: self.extensions.clone(), home: self.home.clone(), start: self.start.clone() }
    }
}

#[derive(Default)]
struct Inner {
    next: u32,
    slots: HashMap<u32, Slot>,
    /// The version answer, until the opener takes it.
    hello: Option<Vec<u8>>,
    /// Somebody ends the session and will say why.
    ending: bool,
    /// Why no call works any more.
    dead: Option<Error>,
    notes: VecDeque<String>,
    server: Option<Server>,
}

pub(crate) struct Core {
    /// `SFTP` or `SCP`.
    scheme: &'static str,
    pub(crate) site: Text,
    pub(crate) proc: Proc,
    /// The names of the accounts of the server, until the session ends.
    pub(crate) people: Arc<People>,
    inner: Mutex<Inner>,
    wake: Condvar,
    /// The questions of ssh, for a session that may be asked something.
    desk: Option<Arc<Desk>>,
    /// Their channel, until the program has ended (`askpass.rs`, "The
    /// channel"): after `proc` in this struct, so that it also goes after
    /// it when the session is dropped.
    channel: Mutex<Option<Channel>>,
}

impl Core {
    /// No more answers to questions of ssh: one that is open gets none, and
    /// so does every later one. The channel stays: its name is not free
    /// while the program lives (`askpass.rs`, "The channel").
    fn hang_up(&self) {
        if let Some(desk) = &self.desk {
            desk.close();
        }
    }

    /// The program is logged in: what was typed to be saved has worked and is
    /// saved, and there is no answer from now on (the channel stays while the
    /// program lives). What the desk has to say is a note of `told`.
    fn logged_in(&self, told: &Core) {
        let Some(desk) = &self.desk else { return };
        desk.keep(&self.proc.messages());
        self.hang_up();
        for note in desk.notes() {
            told.note(note);
        }
    }

    /// Why no call works any more; None while the session is alive.
    pub(crate) fn dead(&self) -> Option<Error> {
        lock(&self.inner).dead.clone()
    }

    /// `dead`, also of a session that somebody is ending now: waits for why.
    fn ended(&self) -> Option<Error> {
        let mut inner = lock(&self.inner);
        while inner.ending && inner.dead.is_none() {
            inner = self.waiting(inner, TICK);
        }
        inner.dead.clone()
    }

    /// The first word of the server is here (`hello`).
    pub(crate) fn greeted(&self, hello: Vec<u8>) {
        lock(&self.inner).hello = Some(hello);
        self.wake.notify_all();
    }

    fn waiting<'a>(&self, guard: MutexGuard<'a, Inner>, at_most: Duration) -> MutexGuard<'a, Inner> {
        match self.wake.wait_timeout(guard, at_most) {
            Ok((guard, _)) => guard,
            Err(poisoned) => poisoned.into_inner().0,
        }
    }

    /// Ends the session: the process goes, and `code` with `why` and what
    /// the program said is the error of every call that waits. `by_itself`:
    /// the program ended, and how it ended is part of the words. When the
    /// session is ended already, the answer is the error it ended with.
    ///
    /// An ssh that is not signed in yet is gone before its helper hears
    /// anything, and without the moment to go by itself: it takes a helper that
    /// gave no answer for one that gave an empty text (`readpass.c`,
    /// `read_passphrase`) and sends that to the server, where it is a sign-in
    /// that failed and counts for a lockout. This holds for what that ssh
    /// started too: the second ssh that a `ProxyJump` or a `ProxyCommand` of the
    /// user's configuration starts, whose helper asks here as well. On POSIX it
    /// is the group of the ssh that goes, on Windows its job, there with every
    /// helper after every ssh. What has left the group or the job is not
    /// reached (`sshproc.rs` says who that can be). The one more login of the
    /// session goes with it.
    pub(crate) fn fail(&self, code: Code, why: impl Into<String>, by_itself: bool) -> Error {
        {
            let mut inner = lock(&self.inner);
            if inner.ending {
                loop {
                    if let Some(e) = &inner.dead {
                        return e.clone();
                    }
                    inner = self.waiting(inner, TICK);
                }
            }
            inner.ending = true;
        }
        // (until this returns: the last one who has the session ends it, and that
        // waits for `dead`)
        let session = self.people.session();
        if let Some(session) = &session {
            session.leave_names("the session ended");
        }
        self.people.end();
        match self.desk.as_ref().is_some_and(|desk| desk.is_open()) {
            // (it is going, and how it went is part of the words)
            true if by_itself => self.proc.end_all(),
            true => self.proc.kill(),
            false => self.proc.end(),
        }
        self.hang_up();
        // the program has ended: only now the name of its channel goes
        let channel = lock(&self.channel).take();
        drop(channel);
        let said = self.proc.messages_at_end();
        let mut detail = why.into();
        if by_itself {
            if let Some(status) = self.proc.status() {
                detail = format!("{detail} ({status})");
            }
        }
        if !said.is_empty() {
            detail = format!("{detail}\n{said}");
        }
        let e = Error::new(code).with_detail(detail);
        let mut inner = lock(&self.inner);
        inner.dead = Some(e.clone());
        // nobody is told about an answer that will not come
        inner.slots.retain(|_, slot| !matches!(slot, Slot::Dropped));
        drop(inner);
        self.wake.notify_all();
        e
    }

    /// The error of a call that comes after the end.
    pub(crate) fn after(dead: &Error) -> Error {
        if dead.code == Code::Other(NOT_CONNECTED) {
            return dead.clone();
        }
        not_connected(format!("the session ended: {dead}"))
    }

    /// Sends a request and returns its id; `wait` gets the answer.
    fn send(&self, kind: u8, fields: impl FnOnce(Out) -> Out) -> Result<u32> {
        let id = {
            let mut inner = lock(&self.inner);
            if let Some(dead) = &inner.dead {
                return Err(Core::after(dead));
            }
            if inner.ending {
                return Err(not_connected("the session is ending"));
            }
            loop {
                let id = inner.next;
                inner.next = inner.next.wrapping_add(1);
                if !inner.slots.contains_key(&id) {
                    inner.slots.insert(id, Slot::Wait);
                    break id;
                }
            }
        };
        let packet = fields(Out::new(kind).u32(id)).done();
        if let Err(e) = self.proc.write(&packet) {
            lock(&self.inner).slots.remove(&id);
            return Err(self.fail(Code::Other(NOT_CONNECTED), format!("the program takes no more input ({e})"), true));
        }
        Ok(id)
    }

    /// The answer to request `id`. A caller that is stopped gives the
    /// request up: its answer is dropped when it comes.
    fn wait(&self, id: u32, ctl: &Control) -> Result<Reply> {
        let mut inner = lock(&self.inner);
        loop {
            if matches!(inner.slots.get(&id), Some(Slot::Done(_))) {
                if let Some(Slot::Done(reply)) = inner.slots.remove(&id) {
                    return Ok(reply);
                }
            }
            if let Some(dead) = &inner.dead {
                let dead = dead.clone();
                inner.slots.remove(&id);
                return Err(dead);
            }
            if let Err(e) = ctl.check() {
                inner.slots.insert(id, Slot::Dropped);
                return Err(e);
            }
            inner = self.waiting(inner, TICK);
        }
    }

    /// Nobody waits for the answer to request `id`.
    fn forget(&self, id: u32) {
        let mut inner = lock(&self.inner);
        match inner.slots.get(&id) {
            Some(Slot::Wait) if inner.dead.is_none() => {
                inner.slots.insert(id, Slot::Dropped);
            }
            Some(_) => {
                inner.slots.remove(&id);
            }
            None => {}
        }
    }

    pub(crate) fn note(&self, what: String) {
        let mut inner = lock(&self.inner);
        if inner.notes.len() >= NOTES_KEPT {
            inner.notes.pop_front();
        }
        inner.notes.push_back(what);
    }

    /// The version answer (of a shell: its first bytes, which are left where
    /// they are), or the error of a server that gives none in `limit`.
    pub(crate) fn hello(&self, limit: Duration) -> Result<Vec<u8>> {
        let mut until = Instant::now().checked_add(limit);
        let mut inner = lock(&self.inner);
        loop {
            if let Some(hello) = inner.hello.take() {
                return Ok(hello);
            }
            if let Some(dead) = &inner.dead {
                return Err(dead.clone());
            }
            // a question of ssh is being answered, perhaps by the user: the
            // server gets its time again after it
            if self.desk.as_ref().is_some_and(|desk| desk.busy()) {
                // An ssh that ended while its helper still waits: the helper
                // may hold the output of ssh open (the Windows port starts
                // it with every handle handed on), so no end of that output
                // says it. The question is closed with the session.
                if !self.proc.running() {
                    drop(inner);
                    return Err(self.fail(Code::Other(NOT_CONNECTED), "the program ended", true));
                }
                until = Instant::now().checked_add(limit);
            }
            if until.is_some_and(|until| Instant::now() >= until) {
                drop(inner);
                return Err(self.fail(Code::TimedOut, "no answer in time", false));
            }
            inner = self.waiting(inner, TICK);
        }
    }
}

/// Reads until `buf` is full or the pipe ends; how many bytes came.
fn fill(from: &mut impl Read, buf: &mut [u8]) -> usize {
    let mut got = 0;
    while got < buf.len() {
        match from.read(&mut buf[got..]) {
            Ok(0) => break,
            Ok(n) => got += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => break,
        }
    }
    got
}

/// The thread that reads what the program writes: packet by packet, each to
/// the request it answers (module text, "The packet layer").
fn read_answers(core: Arc<Core>, mut output: ChildStdout) {
    let gone = Code::Other(NOT_CONNECTED);
    let wrong = Code::Other(PROTOCOL);
    let mut first = true;
    loop {
        let mut head = [0u8; 4];
        match fill(&mut output, &mut head) {
            4 => {}
            0 => {
                core.fail(gone, "the program ended", true);
                return;
            }
            _ => {
                core.fail(gone, "the program ended in the middle of a packet", true);
                return;
            }
        }
        let len = u32::from_be_bytes(head) as usize;
        if len == 0 || len > MAX_PACKET {
            let mut why = format!("a packet of {len} bytes; the most is {MAX_PACKET}");
            if first {
                // (a shell of the server that greets before the protocol)
                why = format!("{why}. The server began with other words than the protocol: {:?}", clean(&head));
            }
            core.fail(wrong, why, false);
            return;
        }
        let mut body = vec![0u8; len];
        if fill(&mut output, &mut body) != len {
            core.fail(gone, "the program ended in the middle of a packet", true);
            return;
        }
        let kind = body[0];
        if first {
            first = false;
            if kind != fxp::VERSION {
                core.fail(wrong, format!("the first packet has the type {kind}, not that of the version answer"), false);
                return;
            }
            core.greeted(body);
            continue;
        }
        if !matches!(kind, fxp::STATUS..=fxp::ATTRS | fxp::EXTENDED_REPLY) || len < 5 {
            core.fail(wrong, format!("a packet of the type {kind} and {len} bytes, which is no answer"), false);
            return;
        }
        let id = u32::from_be_bytes([body[1], body[2], body[3], body[4]]);
        let mut inner = lock(&core.inner);
        match inner.slots.get(&id) {
            Some(Slot::Wait) => {
                inner.slots.insert(id, Slot::Done(Reply { kind, body }));
            }
            Some(Slot::Dropped) => {
                inner.slots.remove(&id);
            }
            Some(Slot::Done(_)) | None => {
                drop(inner);
                core.fail(wrong, format!("an answer to the request {id}, which nobody waits for"), false);
                return;
            }
        }
        drop(inner);
        core.wake.notify_all();
    }
}

/// One open session: the calls of the protocol, with paths and names as the
/// bytes the server has. Dropping it ends the process.
pub(crate) struct Session {
    pub(crate) core: Arc<Core>,
    /// The other kind of session: a shell of the host (`scpshell.rs`). None
    /// of the calls of the protocol is made there.
    pub(crate) shell: Option<Arc<Shell>>,
    /// The server kept a folder that `plain_folder_mode` made: no more are
    /// made. This says only that nothing is looked up any more. It is no mode
    /// that is remembered, so no folder gets what was found for another one:
    /// one without a mode of its own stays narrower than it could be, never
    /// wider. Held during a look, so that two jobs do not leave two folders.
    pub(crate) no_probe: Mutex<bool>,
    extra: Mutex<Extra>,
}

/// The one more login of a session (module text, "Names of owners").
#[derive(Default)]
struct Extra {
    /// While it goes on.
    login: Option<Arc<Session>>,
    /// None begins from now on.
    over: bool,
}

/// It again, for who has it made: dropping this is its end.
struct ExtraLogin<'a> {
    of: &'a Session,
    login: Arc<Session>,
}

impl Drop for ExtraLogin<'_> {
    fn drop(&mut self) {
        lock(&self.of.extra).login = None;
        self.login.end("the names are told");
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        self.end("the session was closed");
    }
}

/// A file or a folder that is open on the server. Dropping it closes it,
/// without waiting for the answer.
struct Handle {
    session: Arc<Session>,
    id: Vec<u8>,
    open: bool,
}

impl Handle {
    fn close(mut self, ctl: &Control) -> Result<()> {
        self.open = false;
        let reply = self.session.call(fxp::CLOSE, |o| o.bytes(&self.id), ctl)?;
        self.session.ok(reply)
    }
}

impl Drop for Handle {
    fn drop(&mut self) {
        if self.open {
            if let Ok(id) = self.session.core.send(fxp::CLOSE, |o| o.bytes(&self.id)) {
                self.session.core.forget(id);
            }
        }
    }
}

impl Session {
    fn end(&self, why: &str) {
        self.leave_names(why);
        self.core.fail(Code::Other(NOT_CONNECTED), why, false);
    }

    /// Ends the one more login, or sees to it that none begins. False: none
    /// went on. Returns when its program is gone.
    fn leave_names(&self, why: &str) -> bool {
        let login = {
            let mut extra = lock(&self.extra);
            extra.over = true;
            extra.login.take()
        };
        let Some(login) = login else { return false };
        login.end(why);
        true
    }

    /// Would a command wait for the shell now?
    pub(crate) fn is_busy(&self) -> bool {
        scpshell::is_busy(self)
    }

    /// Where the questions of ssh are: of the login that goes on.
    fn desk(&self) -> Option<Arc<Desk>> {
        let extra = lock(&self.extra).login.clone();
        extra.map_or_else(|| self.core.desk.clone(), |extra| extra.core.desk.clone())
    }

    /// The bytes of the file `path` for `people.rs`: whole lines, at the most
    /// `people::FILE_MOST` bytes in `people::READS_MOST` answers.
    fn small_file(self: &Arc<Self>, path: &[u8], ctl: &Control) -> Result<Vec<u8>> {
        let facts = self.stat(path, ctl)?;
        if facts.is_dir() || facts.is_special() {
            return Err(Error::new(Code::Unsupported).with_detail("not a regular file"));
        }
        // (a size of nothing is no answer: some files have more than they say)
        let size = facts.size.filter(|size| *size > 0);
        let handle = self.open(path, fxf::READ, &Facts::default(), ctl)?;
        let mut all: Vec<u8> = Vec::new();
        let mut whole = false;
        for _ in 0..people::READS_MOST {
            whole = size == Some(all.len() as u64);
            let want = CHUNK.min(people::FILE_MOST - all.len());
            if whole || want == 0 {
                break;
            }
            let reply = self.call(fxp::READ, |o| o.bytes(&handle.id).u64(all.len() as u64).u32(want as u32), ctl)?;
            if reply.kind != fxp::DATA {
                let e = Session::refusal(&reply, "data");
                whole = is_eof(&e);
                if whole {
                    break;
                }
                return self.checked(Err(e));
            }
            let data = self.checked(reply.fields().string(MAX_DATA, "data"))?;
            if data.is_empty() || data.len() > want {
                return self.checked(Err(protocol(format!("{} bytes where up to {want} were asked for", data.len()))));
            }
            all.extend_from_slice(data);
        }
        if !whole {
            // (the last line is cut somewhere)
            let end = all.iter().rposition(|b| *b == b'\n').map_or(0, |at| at + 1);
            all.truncate(end);
        }
        Ok(all)
    }

    /// Can it be called? Else why not.
    pub(crate) fn ready(&self) -> Result<Server> {
        let inner = lock(&self.core.inner);
        if let Some(dead) = &inner.dead {
            return Err(Core::after(dead));
        }
        inner.server.clone().ok_or_else(|| not_connected("the session is not open yet"))
    }

    fn server(&self) -> Option<Server> {
        lock(&self.core.inner).server.clone()
    }

    fn call(&self, kind: u8, fields: impl FnOnce(Out) -> Out, ctl: &Control) -> Result<Reply> {
        let id = self.core.send(kind, fields)?;
        self.core.wait(id, ctl)
    }

    /// `result`, and the end of the session when it says that the server
    /// broke the protocol.
    fn checked<T>(&self, result: Result<T>) -> Result<T> {
        result.map_err(|e| {
            if e.code == Code::Other(PROTOCOL) {
                self.core.fail(e.code, e.detail.unwrap_or_default(), false)
            } else if is_eof(&e) {
                // (only a read and a listing have an end)
                Error::new(Code::Io).with_detail("the server says: end of file")
            } else {
                e
            }
        })
    }

    /// The error of an answer that has not the type `wanted`: what its
    /// status says, or that the type is wrong.
    fn refusal(reply: &Reply, wanted: &str) -> Error {
        if reply.kind != fxp::STATUS {
            return protocol(format!("an answer of the type {} where {wanted} was asked for", reply.kind));
        }
        let mut fields = reply.fields();
        let parsed = (|| {
            let code = fields.u32()?;
            // (the draft has a message and a language tag behind the code)
            let message = if fields.rest.is_empty() { &[][..] } else { fields.string(MAX_NAME, "a message")? };
            Ok((code, message))
        })();
        match parsed {
            Ok((code, message)) => status_error(code, message).unwrap_or_else(|| protocol(format!("the status OK where {wanted} was asked for"))),
            Err(e) => e,
        }
    }

    /// The answer must be the status OK.
    fn ok(&self, reply: Reply) -> Result<()> {
        let e = Session::refusal(&reply, "a status");
        // (only for a status is "OK where a status was asked for" no error)
        let fine = reply.kind == fxp::STATUS && e.code == Code::Other(PROTOCOL) && reply.fields().u32().is_ok_and(|code| code == fx::OK);
        if fine { Ok(()) } else { self.checked(Err(e)) }
    }

    fn handle(self: &Arc<Self>, reply: Reply) -> Result<Handle> {
        if reply.kind != fxp::HANDLE {
            return self.checked(Err(Session::refusal(&reply, "a handle")));
        }
        let id = self.checked(reply.fields().string(MAX_HANDLE, "a handle").map(<[u8]>::to_vec))?;
        Ok(Handle { session: self.clone(), id, open: true })
    }

    fn facts(&self, reply: Reply) -> Result<Facts> {
        if reply.kind != fxp::ATTRS {
            return self.checked(Err(Session::refusal(&reply, "attributes")));
        }
        self.checked(reply.fields().facts())
    }

    /// The names of an answer, each with its facts; None at the end of a
    /// listing.
    fn names(&self, reply: Reply) -> Result<Option<Vec<(Vec<u8>, Facts)>>> {
        if reply.kind != fxp::NAME {
            let e = Session::refusal(&reply, "names");
            return if is_eof(&e) { Ok(None) } else { self.checked(Err(e)) };
        }
        let parsed = (|| {
            let mut fields = reply.fields();
            let count = fields.u32()? as usize;
            // a name, a long name and the flags take twelve bytes at least
            if count == 0 || count > fields.rest.len() / 12 {
                return Err(protocol(format!("an answer with {count} names in {} bytes", fields.rest.len())));
            }
            let mut names = Vec::with_capacity(count);
            for _ in 0..count {
                let name = fields.string(MAX_NAME, "a name")?.to_vec();
                // (the draft: its form is not specified, and nobody is to read it)
                fields.string(usize::MAX, "a long name")?;
                names.push((name, fields.facts()?));
            }
            Ok(names)
        })();
        self.checked(parsed).map(Some)
    }

    /// The one name of an answer (`SSH_FXP_REALPATH`, `SSH_FXP_READLINK`).
    fn one_name(&self, reply: Reply) -> Result<Vec<u8>> {
        match self.names(reply)? {
            Some(mut names) if names.len() == 1 => Ok(names.remove(0).0),
            None => self.checked(Err(Error::new(Code::Other("eof")))),
            Some(_) => self.checked(Err(protocol("an answer that should have one name has several"))),
        }
    }

    fn lstat(&self, path: &[u8], ctl: &Control) -> Result<Facts> {
        let reply = self.call(fxp::LSTAT, |o| o.bytes(path), ctl)?;
        self.facts(reply)
    }

    fn stat(&self, path: &[u8], ctl: &Control) -> Result<Facts> {
        let reply = self.call(fxp::STAT, |o| o.bytes(path), ctl)?;
        self.facts(reply)
    }

    /// `lstat`, with None where nothing has the name.
    fn look(&self, path: &[u8], ctl: &Control) -> Result<Option<Facts>> {
        match self.lstat(path, ctl) {
            Ok(facts) => Ok(Some(facts)),
            Err(e) if e.code == Code::NotFound => Ok(None),
            Err(e) => Err(e),
        }
    }

    fn fstat(&self, handle: &Handle, ctl: &Control) -> Result<Facts> {
        let reply = self.call(fxp::FSTAT, |o| o.bytes(&handle.id), ctl)?;
        self.facts(reply)
    }

    fn setstat(&self, path: &[u8], facts: &Facts, ctl: &Control) -> Result<()> {
        let reply = self.call(fxp::SETSTAT, |o| o.bytes(path).facts(facts), ctl)?;
        self.ok(reply)
    }

    fn fsetstat(&self, handle: &Handle, facts: &Facts, ctl: &Control) -> Result<()> {
        let reply = self.call(fxp::FSETSTAT, |o| o.bytes(&handle.id).facts(facts), ctl)?;
        self.ok(reply)
    }

    fn open(self: &Arc<Self>, path: &[u8], flags: u32, facts: &Facts, ctl: &Control) -> Result<Handle> {
        let reply = self.call(fxp::OPEN, |o| o.bytes(path).u32(flags).facts(facts), ctl)?;
        self.handle(reply)
    }

    fn opendir(self: &Arc<Self>, path: &[u8], ctl: &Control) -> Result<Handle> {
        let reply = self.call(fxp::OPENDIR, |o| o.bytes(path), ctl)?;
        self.handle(reply)
    }

    fn simple(&self, kind: u8, path: &[u8], ctl: &Control) -> Result<()> {
        let reply = self.call(kind, |o| o.bytes(path), ctl)?;
        self.ok(reply)
    }

    /// `mode`: the permission bits the folder is asked to get. The server's
    /// umask takes bits away, and a server may not look at them at all.
    fn mkdir(&self, path: &[u8], mode: Option<u32>, ctl: &Control) -> Result<()> {
        let reply = self.call(fxp::MKDIR, |o| o.bytes(path).facts(&Facts { mode, ..Facts::default() }), ctl)?;
        self.ok(reply)
    }

    /// The permission bits a folder gets that is made without a mode in
    /// `folder`, which the caller made for its owner alone (module text,
    /// "Folders a job makes"). Looked up there, for that folder alone:
    /// nothing is kept for another one. None when it cannot be found out.
    /// `name`: of the folder that is made for the look; the error says that
    /// it is still there. From then on nothing is looked up (`no_probe`).
    fn plain_folder_mode(&self, folder: &[u8], name: &Text, ctl: &Control) -> (Option<u32>, Option<Error>) {
        let mut no_probe = lock(&self.no_probe);
        if *no_probe {
            return (None, None);
        }
        let probe = child(folder, name.as_bytes());
        if let Err(e) = self.mkdir(&probe, None, ctl) {
            // (without an answer it may be there)
            *no_probe = of_session(&e);
            return (None, None);
        }
        let looked = self.lstat(&probe, ctl);
        // it goes again whatever the look said, and not to be stopped
        let gone = self.simple(fxp::RMDIR, &probe, &Control::with_timeout(PATIENCE));
        let left = gone.err().filter(|e| e.code != Code::NotFound);
        if let Some(e) = &left {
            *no_probe = true;
            self.core.note(format!("the folder {} is left: {e}", shown(&probe)));
        }
        (looked.ok().filter(Facts::is_dir).and_then(|facts| facts.mode).map(|m| m & 0o777), left)
    }

    /// `SSH_FXP_RENAME`: by the draft an error when the new name is taken.
    fn rename(&self, from: &[u8], to: &[u8], ctl: &Control) -> Result<()> {
        let reply = self.call(fxp::RENAME, |o| o.bytes(from).bytes(to), ctl)?;
        self.ok(reply)
    }

    /// Gives `from` the name `to`, which a file or a link has: in one step
    /// where the server can, else by the way round (module text, "Writing").
    fn rename_over(&self, from: &[u8], to: &[u8], ctl: &Control) -> Result<()> {
        if self.server().is_some_and(|s| s.posix_rename) {
            let reply = self.call(fxp::EXTENDED, |o| o.bytes(POSIX_RENAME.as_bytes()).bytes(from).bytes(to), ctl)?;
            return self.ok(reply);
        }
        let aside = sibling(to, &beside(&Text::from_bytes(last_name(to)), OLD_SUFFIX));
        self.rename(to, &aside, ctl)?;
        // not to be stopped half way
        let quiet = Control::with_timeout(PATIENCE);
        let kept = |why: &Error| self.core.note(format!("what had the name is kept as {}: {why}", shown(&aside)));
        if let Err(e) = self.rename(from, to, &quiet) {
            if let Err(back) = self.rename(&aside, to, &quiet) {
                kept(&back);
            }
            return Err(e);
        }
        if let Err(e) = self.simple(fxp::REMOVE, &aside, &quiet) {
            kept(&e);
        }
        Ok(())
    }

    fn readlink(&self, path: &[u8], ctl: &Control) -> Result<Vec<u8>> {
        let reply = self.call(fxp::READLINK, |o| o.bytes(path), ctl)?;
        self.one_name(reply)
    }

    fn realpath(&self, path: &[u8], ctl: &Control) -> Result<Vec<u8>> {
        let reply = self.call(fxp::REALPATH, |o| o.bytes(path), ctl)?;
        self.one_name(reply)
    }

    /// Has the folder an entry? Its first answers say.
    fn has_entries(self: &Arc<Self>, path: &[u8], ctl: &Control) -> Result<bool> {
        let dir = self.opendir(path, ctl)?;
        loop {
            let reply = self.call(fxp::READDIR, |o| o.bytes(&dir.id), ctl)?;
            match self.names(reply)? {
                None => return Ok(false),
                Some(names) if names.iter().any(|(name, _)| name != b"." && name != b"..") => return Ok(true),
                Some(_) => {}
            }
        }
    }

    /// The version answer, the server's own folder and the start folder.
    fn greet(self: &Arc<Self>, options: &OpenOptions) -> Result<Opened> {
        let core = &self.core;
        if let Err(e) = core.proc.write(&Out::new(fxp::INIT).u32(VERSION).done()) {
            return Err(core.fail(Code::Other(NOT_CONNECTED), format!("the program takes no input ({e})"), true));
        }
        let hello = core.hello(options.timeout)?;
        let parsed = (|| {
            let mut fields = In { rest: &hello[1..] };
            let version = fields.u32()?;
            let mut extensions = Vec::new();
            while !fields.rest.is_empty() {
                let name = fields.string(MAX_NAME, "the name of an extension")?;
                let data = fields.string(MAX_NAME, "the version of an extension")?;
                if extensions.len() < 64 {
                    let short = |b: &[u8]| clean(b).chars().take(128).collect::<String>();
                    extensions.push((short(name), short(data)));
                }
            }
            Ok((version, extensions))
        })();
        let (version, extensions) = self.checked(parsed)?;
        if version != VERSION {
            // (the draft: the server answers with the lower of the two)
            return Err(core.fail(Code::Unsupported, format!("the server speaks version {version} of the protocol, this engine version {VERSION}"), false));
        }
        let ctl = Control::with_timeout(options.timeout);
        let home = self.realpath(b".", &ctl)?;
        let start = options.folder().map(|folder| self.realpath(&folder, &ctl).and_then(|real| Ok(self.stat(&real, &ctl)?.is_dir().then_some(real))));
        let posix_rename = extensions.iter().any(|(name, data)| name == POSIX_RENAME && data == "1");
        let openssh = extensions.iter().any(|(name, _)| name.ends_with("@openssh.com"));
        self.open_at(options, extensions, (posix_rename, openssh), &home, start)
    }

    /// The end of the greeting: `home` is the folder the server starts in,
    /// `start` what became of the one `options` name. From now on the session
    /// is open.
    pub(crate) fn open_at(&self, options: &OpenOptions, extensions: Vec<(String, String)>, (posix_rename, openssh): (bool, bool), home: &[u8], start: Option<Result<Option<Vec<u8>>>>) -> Result<Opened> {
        let core = &self.core;
        let Ok(home) = location_of(core.scheme, &core.site, home) else {
            return Err(core.fail(Code::Unsupported, "the server names its folders in a form that is no path here", false));
        };
        let start = match start {
            Some(Err(e)) if of_session(&e) => return Err(e),
            Some(Ok(Some(real))) => location_of(core.scheme, &core.site, &real).ok(),
            _ => None,
        };
        if let (None, Some(wanted)) = (&start, &options.start) {
            core.note(format!("the start folder {} is none; the server's own is taken", crate::sniff::shown(wanted, 200)));
        }
        let start = start.unwrap_or_else(|| home.clone());
        let server = Server { extensions, posix_rename, openssh, home, start };
        let opened = server.opened(core.scheme);
        let mut inner = lock(&core.inner);
        if let Some(dead) = &inner.dead {
            return Err(dead.clone());
        }
        inner.server = Some(server);
        Ok(opened)
    }
}

/// What the server says of its accounts (`people.rs`). A failure is what is
/// not there. False: `scpshell::people_of`.
pub(crate) fn people_of(s: &Arc<Session>, ctl: &Control) -> (people::Said, bool) {
    if s.shell.is_some() {
        return scpshell::people_of(s, ctl);
    }
    let [users, groups] = people::PLACES.map(|path| s.small_file(path.as_bytes(), ctl).ok());
    (people::Said { users, groups, id: None }, true)
}

/// The location text of the path `remote` of the server.
pub(crate) fn location_of(scheme: &str, site: &Text, remote: &[u8]) -> Result<Text> {
    if remote.first() != Some(&b'/') || remote.contains(&0) {
        return Err(Error::new(Code::InvalidName));
    }
    let mut text = Text::from(scheme);
    text.push_str(":");
    text.push(site);
    text.push(&Text::from_bytes(remote));
    Ok(Location::parse(&text)?.to_text())
}

/// What a symbolic link at `at` holds that leads to `target`, when no
/// caller says: on a server the path there, without the site. None for a
/// place that is on no server. A link on one site to a place of another
/// is none.
pub(crate) fn link_text(target: &Location, at: &Location) -> Result<Option<Text>> {
    if !SITES.contains(&target.scheme.as_str()) {
        return Ok(None);
    }
    match (target.flat_parts(), at.flat_parts()) {
        (Some((site, path)), Some((other, _))) if at.scheme == target.scheme && site == other && !path.is_empty() => Ok(Some(path)),
        _ => Err(Error::new(Code::Unsupported).with_path(&target.to_text()).with_detail("a link to another site")),
    }
}

/// The last name of a path of the server.
pub(crate) fn last_name(path: &[u8]) -> &[u8] {
    let at = path.iter().rposition(|c| *c == b'/').map_or(0, |i| i + 1);
    &path[at..]
}

/// `folder` plus the name of one of its entries.
pub(crate) fn child(folder: &[u8], name: &[u8]) -> Vec<u8> {
    let mut out = folder.to_vec();
    if out.last() != Some(&b'/') {
        out.push(b'/');
    }
    out.extend_from_slice(name);
    out
}

/// The entry `name` of the folder `path` is in.
pub(crate) fn sibling(path: &[u8], name: &Text) -> Vec<u8> {
    let cut = path.len() - last_name(path).len();
    let mut out = path[..cut].to_vec();
    // (a name made here: it has its bytes)
    out.extend_from_slice(&name.to_bytes().unwrap_or_else(|| name.as_bytes().to_vec()));
    out
}

/// Bytes of the server for a message.
pub(crate) fn shown(bytes: &[u8]) -> String {
    crate::sniff::shown(&Text::from_bytes(bytes), 200)
}

/// The entry a listing or a look gives. `own`: the entry itself. `leads`:
/// for a link, what a look through it gave.
fn entry_of(people: &Arc<People>, name: Text, own: &Facts, leads: Option<&Result<Facts>>) -> Entry {
    let mut flags = 0;
    let link = own.is_link();
    let mut is_dir = own.is_dir();
    if link {
        flags |= LINK;
        match leads {
            Some(Ok(target)) => is_dir = target.is_dir(),
            Some(Err(e)) if e.code == Code::NotFound => flags |= BROKEN,
            _ => {}
        }
    }
    if is_dir {
        flags |= DIR;
    }
    if name.as_bytes().starts_with(b".") {
        flags |= HIDDEN;
    }
    if !link && !is_dir {
        if own.is_special() {
            flags |= SPECIAL;
        }
        if own.mode.is_some_and(|m| m & 0o111 != 0) {
            flags |= EXEC;
        }
    }
    Entry { name, flags, stat: Some(Stat { people: Some(people.clone()), ..own.stat() }) }
}

/// Seconds since 1970 for the protocol, which has 32 bits for them.
pub(crate) fn seconds(ns: i128) -> Result<u32> {
    u32::try_from(ns.div_euclid(1_000_000_000)).map_err(|_| Error::new(Code::InvalidArgument).with_detail("a time the protocol has no number for"))
}

// ---------------------------------------------------------------------------
// the sessions of an engine
// ---------------------------------------------------------------------------

/// The open sessions of one engine, by their site.
#[derive(Clone, Default)]
pub struct Sessions(Arc<Mutex<HashMap<Text, Arc<Session>>>>);

/// How a session is opened.
#[derive(Clone, Debug)]
pub struct OpenOptions {
    /// The kind of the session and the scheme of its locations: `SFTP`, or
    /// `SCP` over a shell of the host (`scpshell.rs`).
    pub scheme: &'static str,
    /// The folder of the server the site entry names; a path that is not
    /// absolute is one in the server's own folder. None, or one that is no
    /// folder: the server's own.
    pub start: Option<Text>,
    /// How long the server has for its version answer.
    pub timeout: Duration,
    /// The session may be asked something by ssh (module text, "Questions
    /// of ssh"). None: the program is started as it is given, and whatever
    /// it would ask fails.
    pub ask: Option<Ask>,
    /// The account the entry names: whose rights are said where the host
    /// does not say who is logged in. None: ssh finds one, and nobody here
    /// knows it.
    pub user: Option<Text>,
    /// Has the names of owners told by the commands of the host, over one
    /// more login (module text, "Names of owners"). Of `SFTP` alone.
    pub names: Option<ByCommand>,
}

/// The program of the one more login: a shell of the host, as for `SCP`.
#[derive(Clone, Debug)]
pub struct ByCommand {
    pub program: Text,
    pub args: Vec<Text>,
    /// As `OpenOptions::ask`. Its password is not used, and the saved one
    /// only when the session did not have to ask for another.
    pub ask: Option<Ask>,
}

impl Default for OpenOptions {
    fn default() -> OpenOptions {
        OpenOptions { scheme: SFTP, start: None, timeout: START_TIMEOUT, ask: None, user: None, names: None }
    }
}

impl OpenOptions {
    /// The bytes of the start folder, when it can be one.
    pub(crate) fn folder(&self) -> Option<Vec<u8>> {
        self.start.as_ref()?.to_bytes().filter(|b| !b.is_empty() && !b.contains(&0))
    }
}

/// What `Sites::open` gives.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Opened {
    /// The version of the protocol: 3. A session over a shell has none: 0.
    pub version: u32,
    /// The extensions the server names, each with its version, cleaned. Of a
    /// shell: which of its commands do what (`scpshell.rs`).
    pub extensions: Vec<(String, String)>,
    /// The location of the folder the server starts in.
    pub home: Text,
    /// The location of the start folder: go there.
    pub start: Text,
}

/// What a session is like now.
#[derive(Clone, Debug)]
pub struct State {
    /// `connecting`, `connected` or `closed` (it ended; `error` says why).
    pub phase: &'static str,
    /// None until the session is open.
    pub opened: Option<Opened>,
    /// What the program wrote to its error output, cleaned.
    pub messages: String,
    /// What the session left out or left behind (module text).
    pub notes: Vec<String>,
    /// The number the system has for the program. An FTP session has none: a
    /// number that no program has, another one for each session.
    pub pid: u32,
    pub error: Option<Error>,
    /// A question of ssh that waits for the user (`Sites::answer`).
    pub question: Option<Question>,
}

/// `Engine::sftp`: the sessions of the engine. Dropping it ends them all.
pub struct Sites {
    /// The sessions of `ftp.rs`, which have no program. A site has one session
    /// of any kind: who opens one locks `sessions` first, then these.
    ftp: ftp::Sessions,
    sessions: Sessions,
    /// Where the answers to some questions of ssh are (`askpass.rs`).
    secrets: Store,
    /// What each program said of its version (`ssh_version`).
    versions: Mutex<HashMap<Text, sshproc::Version>>,
}

impl Sites {
    pub fn new(shared: &Arc<Shared>) -> Sites {
        Sites { ftp: shared.ftp.clone(), sessions: shared.sftp.clone(), secrets: shared.secrets.clone(), versions: Mutex::new(HashMap::new()) }
    }

    /// What `program`, a full path, says of its version (`sshproc::version`).
    /// It is asked once: the answer is kept for as long as the engine lives.
    /// A program that gave none is asked again.
    pub fn ssh_version(&self, program: &Text) -> Result<sshproc::Version> {
        if let Some(known) = lock(&self.versions).get(program) {
            return Ok(known.clone());
        }
        let version = sshproc::version(program)?;
        lock(&self.versions).insert(program.clone(), version.clone());
        Ok(version)
    }

    fn over_ftp(&self, site: &Text) -> Option<Arc<ftp::Session>> {
        lock(&self.ftp.0).get(site).cloned()
    }

    /// Opens an FTP session for `site` (`ftp.rs`): connects, asks the user for
    /// what is missing, signs in. Blocks until it is open; `options.timeout` is
    /// the limit of each step, and a question has none. `ftp-certificate`: the
    /// server shows another certificate than `options.pin`. `sftp-password`:
    /// the password was not taken. `cancelled`: a question got no answer.
    /// `exists`: the site has a session, of any kind, that has not ended.
    pub fn open_ftp(&self, site: &Text, options: &ftp::Options) -> Result<Opened> {
        ftp::check(site, options)?;
        let session = {
            let mut others = lock(&self.sessions.0);
            if others.get(site).is_some_and(|old| old.core.dead().is_none()) {
                return Err(Error::new(Code::Exists).with_path(site).with_detail("the site has a session"));
            }
            let session = ftp::begin(&self.ftp, &self.secrets, site, options)?;
            others.remove(site);
            session
        };
        ftp::open(&self.ftp, &session, options)
    }

    /// The question of ssh that waits for the user in the session `site`
    /// and has a higher number than `seen`: at once, or when one comes
    /// within `wait`. None: none came, the site has no session, or its
    /// session is asked nothing.
    pub fn question(&self, site: &Text, seen: u64, wait: Duration) -> Option<Question> {
        let session = lock(&self.sessions.0).get(site).cloned();
        let over_ftp = self.over_ftp(site);
        let own = session.as_ref().map(|session| session.desk());
        let desk = over_ftp.as_ref().map(|session| Some(session.desk()));
        match desk.or_else(|| own.as_ref().map(|desk| desk.as_deref())) {
            Some(Some(desk)) => {
                let started = Instant::now();
                let found = desk.next(seen, wait);
                // (a session that has opened or ended answers at once)
                let pause = wait.min(TICK).saturating_sub(started.elapsed());
                if found.is_none() && !pause.is_zero() {
                    std::thread::sleep(pause);
                }
                found
            }
            // a session that is asked nothing: there is nothing to wait for
            // but the time, so that a caller who asks in a loop does not spin
            Some(None) => {
                std::thread::sleep(wait);
                None
            }
            // a session that is about to start: the caller asks again
            None => {
                std::thread::sleep(wait.min(TICK));
                None
            }
        }
    }

    /// The user's answer to the question `id` of the session `site`; None:
    /// he gives none. `save`: when the session has opened, the answer goes
    /// into the secret store (for a question that has `Question::save`).
    /// False: that question waits no more. `invalid-argument`: the answer
    /// is none this kind of question takes; it waits on.
    pub fn answer(&self, site: &Text, id: u64, answer: Option<Secret>, save: bool) -> Result<bool> {
        if let Some(session) = self.over_ftp(site) {
            return session.desk().answer(id, answer, save);
        }
        let session = lock(&self.sessions.0).get(site).cloned();
        match session.as_ref().and_then(|session| session.desk()) {
            Some(desk) => desk.answer(id, answer, save),
            None => Ok(false),
        }
    }

    /// Starts `program`, a full path, with `args` and opens the session
    /// `site` over it. Blocks until the server answered, at the most
    /// `options.timeout` for each answer: `timed-out` then, with what the
    /// program said as the detail. A program that ends before is
    /// `not-connected` with what it said. A site that has a session which
    /// has not ended is `exists`; one that ended is replaced.
    pub fn open(&self, site: &Text, program: &Text, args: &[Text], options: &OpenOptions) -> Result<Opened> {
        // a site is what a location can name
        let scheme = if options.scheme == SCP { SCP } else { SFTP };
        let mut text = Text::from(scheme);
        text.push_str(":");
        text.push(site);
        text.push_str("/");
        let names_it = Location::parse(&text).ok().and_then(|loc| loc.flat_parts()).is_some_and(|(head, _)| head == *site);
        if !names_it {
            return Err(Error::new(Code::InvalidName).with_path(site).with_detail("not the name of a site"));
        }
        let session = {
            let mut sessions = lock(&self.sessions.0);
            if sessions.get(site).is_some_and(|old| lock(&old.core.inner).dead.is_none()) {
                return Err(Error::new(Code::Exists).with_path(&text).with_detail("the site has a session"));
            }
            {
                let mut others = lock(&self.ftp.0);
                if others.get(site).is_some_and(|old| old.alive()) {
                    return Err(Error::new(Code::Exists).with_path(&text).with_detail("the site has a session"));
                }
                others.remove(site);
            }
            let session = self.begin(site, scheme, program, args, options.ask.as_ref(), options)?;
            sessions.insert(site.clone(), session.clone());
            session
        };
        let mut opened = if scheme == SCP { scpshell::greet(&session, options) } else { session.greet(options) };
        if opened.is_ok() {
            session.core.logged_in(&session.core);
            if let Some(names) = options.names.as_ref().filter(|_| scheme == SFTP) {
                // (what breaks there is not the end of this session)
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| self.names_by_command(&session, names, options)));
                // (it took a while)
                if let Some(dead) = session.core.ended() {
                    opened = Err(dead);
                }
            }
        }
        if let Err(e) = &opened {
            session.end("the session did not open");
            let mut sessions = lock(&self.sessions.0);
            if sessions.get(site).is_some_and(|there| Arc::ptr_eq(there, &session)) {
                sessions.remove(site);
            }
            let mut e = if e.path.is_none() { e.clone().with_path(&text) } else { e.clone() };
            if e.detail.is_none() {
                // an answer that did not come in time: what the program said
                let said = session.core.proc.messages();
                if !said.is_empty() {
                    e = e.with_detail(said);
                }
            }
            // ssh went away after it was given a password
            let reason = session.core.desk.as_ref().filter(|_| e.code == Code::Other(NOT_CONNECTED)).and_then(|desk| desk.password_failed(e.detail.as_deref().unwrap_or("")));
            if let Some(reason) = reason {
                e.code = Code::Other(askpass::WRONG_PASSWORD);
                e.reason = Some(reason);
            }
            return Err(e);
        }
        opened
    }

    /// Starts the program of a session, which says nothing yet.
    fn begin(&self, site: &Text, scheme: &'static str, program: &Text, args: &[Text], ask: Option<&Ask>, options: &OpenOptions) -> Result<Arc<Session>> {
        let (desk, channel, env) = match ask {
            Some(ask) => {
                let (desk, channel) = askpass::begin(ask, &self.secrets)?;
                let env = channel.env(&ask.helper)?;
                (Some(desk), Some(channel), env)
            }
            None => (None, None, Vec::new()),
        };
        let (proc, output) = sshproc::start(program, args, &env)?;
        let people = Arc::new(People::new(options.user.as_ref(), options.timeout));
        let core = Arc::new(Core { scheme, site: site.clone(), proc, people, inner: Mutex::new(Inner::default()), wake: Condvar::new(), desk, channel: Mutex::new(channel) });
        let shell = (scheme == SCP).then(|| Arc::new(Shell::new(options.timeout)));
        let session = Arc::new(Session { core: core.clone(), shell: shell.clone(), no_probe: Mutex::new(false), extra: Mutex::default() });
        session.core.people.belongs_to(&session);
        let read = move || match shell {
            Some(shell) => scpshell::read_output(core, shell, output),
            None => read_answers(core, output),
        };
        // (when the thread cannot start, the session goes and ends the program)
        sys::spawn(scheme, read).map_err(|e| Error::from_io_bare(&e).with_detail("cannot start a thread"))?;
        Ok(session)
    }

    /// One more login for the names of owners, as `names` has it. What does
    /// not work there is nobody's error: the two files are what is left.
    ///
    /// No write here waits for ever: each line goes out when the one before it
    /// was answered, but for the two at the start, and all of them have less
    /// bytes than a pipe holds (`scpshell::tests::the_lines_for_the_names`).
    fn names_by_command(&self, session: &Arc<Session>, names: &ByCommand, options: &OpenOptions) {
        if lock(&session.extra).over {
            return;
        }
        let mut ask = names.ask.clone();
        if let Some(ask) = &mut ask {
            ask.password = None;
            ask.save = false;
            ask.saved &= !session.core.desk.as_ref().is_some_and(|desk| desk.typed_only());
        }
        let Ok(login) = self.begin(&session.core.site, SCP, &names.program, &names.args, ask.as_ref(), options) else { return };
        let extra = ExtraLogin { of: session, login };
        if let (Some(first), Some(desk)) = (&session.core.desk, &extra.login.core.desk) {
            desk.number_after(first);
        }
        {
            let mut now = lock(&session.extra);
            if !now.over {
                now.login = Some(extra.login.clone());
            }
        }
        // (from here on whoever ends it ends the calls below; it may have been before)
        if lock(&session.extra).over || session.core.dead().is_some() {
            return;
        }
        let Ok(ctl) = scpshell::enter(&extra.login, options.timeout) else { return };
        // (a login that nobody needs any more runs nothing on the server)
        if lock(&session.extra).over || session.core.dead().is_some() {
            return;
        }
        extra.login.core.logged_in(&session.core);
        let (said, _) = scpshell::people_of(&extra.login, &ctl);
        if (said.users.is_some() || said.id.is_some()) && !lock(&session.extra).over {
            let people = &session.core.people;
            people.know(Tables::new(&said, people.user.as_deref()));
        }
    }

    /// Gives the one more login for the names of owners up, and nothing else:
    /// the session `site` stays as it is. Its program is gone when this
    /// returns, none of its questions waits any more, and `open` goes on. A
    /// login that did not begin yet does not begin. False: none went on.
    pub fn leave_names(&self, site: &Text) -> bool {
        let session = lock(&self.sessions.0).get(site).cloned();
        session.is_some_and(|session| session.leave_names("the names of the owners were given up"))
    }

    /// Ends the session `site`: its program goes, and every call for the
    /// site is `not-connected`. False: it had none.
    pub fn close(&self, site: &Text) -> bool {
        let over_ftp = lock(&self.ftp.0).remove(site);
        if let Some(session) = over_ftp {
            session.close();
            return true;
        }
        let session = lock(&self.sessions.0).remove(site);
        match session {
            Some(session) => {
                session.end("the session was closed");
                true
            }
            None => false,
        }
    }

    /// The session `site`; None: it has none.
    pub fn state(&self, site: &Text) -> Option<State> {
        if let Some(session) = self.over_ftp(site) {
            return Some(session.state());
        }
        let session = lock(&self.sessions.0).get(site).cloned()?;
        let messages = session.core.proc.messages();
        let inner = lock(&session.core.inner);
        let phase = match (&inner.dead, &inner.server) {
            (Some(_), _) => "closed",
            (None, Some(_)) => "connected",
            (None, None) => "connecting",
        };
        let opened = inner.server.as_ref().map(|s| s.opened(session.core.scheme));
        let mut notes: Vec<String> = inner.notes.iter().cloned().collect();
        let error = inner.dead.clone();
        let mut question = None;
        if let (Some(desk), "connecting") = (&session.core.desk, phase) {
            // (once it is open the session has the notes of its questions itself)
            notes.extend(desk.notes());
            question = desk.open();
        }
        drop(inner);
        let extra = lock(&session.extra).login.clone();
        question = question.or_else(|| extra?.core.desk.as_ref()?.open());
        Some(State { phase, opened, messages, notes, pid: session.core.proc.pid(), error, question })
    }

    /// The sites that have a session, ended ones too.
    pub fn sites(&self) -> Vec<Text> {
        let mut sites: Vec<Text> = lock(&self.sessions.0).keys().cloned().collect();
        sites.extend(lock(&self.ftp.0).keys().cloned());
        sites.sort();
        sites
    }
}

impl Drop for Sites {
    fn drop(&mut self) {
        let over_ftp: Vec<Arc<ftp::Session>> = lock(&self.ftp.0).drain().map(|(_, session)| session).collect();
        for session in over_ftp {
            session.close();
        }
        let sessions: Vec<Arc<Session>> = lock(&self.sessions.0).drain().map(|(_, session)| session).collect();
        for session in sessions {
            session.end("the engine is gone");
        }
    }
}

// ---------------------------------------------------------------------------
// the provider
// ---------------------------------------------------------------------------

pub struct SftpProvider {
    sessions: Sessions,
}

/// Registers the `sftp` provider. `Engine::new` calls it.
pub fn install(shared: &Arc<Shared>) {
    shared.register(Arc::new(SftpProvider { sessions: shared.sftp.clone() }));
}

/// The session of the provider path `path` of the scheme `scheme`, and the
/// path on the server.
pub(crate) fn session_at(sessions: &Sessions, scheme: &str, path: &Text) -> Result<(Arc<Session>, Vec<u8>)> {
    let bytes = path.as_bytes();
    let Some(cut) = bytes.iter().position(|c| *c == b'/') else {
        let why = "the start folder of a site has a location of its own: the open session says it";
        return Err(Error::new(Code::InvalidArgument).with_path(path).with_detail(why));
    };
    let no_name = || Error::new(Code::InvalidName).with_path(path).with_detail("a name that no bytes of a server stand for");
    let site = Text::from_generalized(&bytes[..cut]).ok_or_else(no_name)?;
    let remote = Text::from_generalized(&bytes[cut..]).and_then(|t| t.to_bytes()).filter(|b| !b.contains(&0)).ok_or_else(no_name)?;
    let session = lock(&sessions.0).get(&site).cloned();
    let Some(session) = session.filter(|session| session.core.scheme == scheme) else {
        return Err(not_connected("the site has no session").with_path(path));
    };
    session.ready().map_err(about(path))?;
    Ok((session, remote))
}

/// The error `e`, about `path` when it names nothing itself.
pub(crate) fn about(path: &Text) -> impl Fn(Error) -> Error + '_ {
    move |e| if e.path.is_none() { e.with_path(path) } else { e }
}

impl SftpProvider {
    /// Makes the folder `remote`, with `mode` when there is one.
    fn make_folder(s: &Session, remote: &[u8], mode: Option<u32>, ctl: &Control) -> Result<()> {
        match s.mkdir(remote, mode, ctl) {
            Err(e) if vague(&e) && s.look(remote, ctl)?.is_some() => Err(Error::new(Code::Exists)),
            other => other,
        }
    }

    /// The session of the provider path `path` and the path on the server.
    fn at(&self, path: &Text) -> Result<(Arc<Session>, Vec<u8>)> {
        session_at(&self.sessions, SFTP, path)
    }

    /// The entries of the folder `remote`, each to `sink` (module text,
    /// "Requests in a row"). A link is looked through, on the server, to
    /// say whether it leads to a folder.
    fn list_folder(&self, s: &Arc<Session>, remote: &[u8], ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let dir = s.opendir(remote, ctl)?;
        let mut asked: VecDeque<u32> = VecDeque::new();
        let outcome = loop {
            if let Err(e) = ctl.check() {
                break Err(e);
            }
            let mut sent = Ok(());
            while asked.len() < READ_AHEAD && sent.is_ok() {
                sent = s.core.send(fxp::READDIR, |o| o.bytes(&dir.id)).map(|id| asked.push_back(id));
            }
            let Some(id) = asked.pop_front() else { break sent };
            let names = match s.core.wait(id, ctl).and_then(|reply| s.names(reply)) {
                Ok(Some(names)) => names,
                Ok(None) => break Ok(()),
                Err(e) => break Err(e),
            };
            if let Err(e) = self.hand_on(s, remote, names, ctl, sink) {
                break Err(e);
            }
        };
        for id in asked {
            s.core.forget(id);
        }
        outcome?;
        // what was listed is listed, whatever the close says
        let _ = dir.close(ctl);
        Ok(())
    }

    fn hand_on(&self, s: &Arc<Session>, folder: &[u8], names: Vec<(Vec<u8>, Facts)>, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let mut kept = Vec::with_capacity(names.len());
        for (name, facts) in names {
            if name == b"." || name == b".." {
                continue;
            }
            if name.is_empty() || name.contains(&b'/') || name.contains(&0) {
                s.core.note(format!("a name that can be none was left out of {}: {}", shown(folder), shown(&name)));
                continue;
            }
            kept.push((name, facts));
        }
        // where the links lead
        let links: Vec<usize> = (0..kept.len()).filter(|i| kept[*i].1.is_link()).collect();
        let mut leads: HashMap<usize, Result<Facts>> = HashMap::new();
        for group in links.chunks(WINDOW) {
            let mut ids = Vec::with_capacity(group.len());
            for i in group {
                let path = child(folder, &kept[*i].0);
                ids.push((*i, s.core.send(fxp::STAT, |o| o.bytes(&path))));
            }
            let mut failed = None;
            for (i, id) in ids {
                let found = id.and_then(|id| s.core.wait(id, ctl)).and_then(|reply| s.facts(reply));
                if let Err(e) = &found {
                    if of_session(e) {
                        failed.get_or_insert(e.clone());
                    }
                }
                leads.insert(i, found);
            }
            if let Some(e) = failed {
                return Err(e);
            }
        }
        for (i, (name, facts)) in kept.into_iter().enumerate() {
            sink(entry_of(&s.core.people, Text::from_bytes(&name), &facts, leads.get(&i)))?;
        }
        Ok(())
    }
}

impl Provider for SftpProvider {
    fn scheme(&self) -> &str {
        SFTP
    }

    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::WRITE | Caps::MKDIR | Caps::DELETE | Caps::RENAME | Caps::SYMLINK | Caps::MODE | Caps::TIMES | Caps::RANDOM_READ | Caps::SLOW | Caps::WATCH)
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let (s, remote) = self.at(path)?;
        self.list_folder(&s, &remote, ctl, sink).map_err(about(path))
    }

    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let (s, remote) = self.at(path)?;
        // two requests: the folder can be another one by the second
        if !s.lstat(&remote, ctl).map_err(about(path))?.is_dir() {
            return Err(Error::new(Code::NotADirectory).with_path(path));
        }
        self.list_folder(&s, &remote, ctl, sink).map_err(about(path))
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let (s, remote) = self.at(path)?;
        let name = Text::from_bytes(last_name(&remote));
        if follow {
            return Ok(entry_of(&s.core.people, name, &s.stat(&remote, ctl).map_err(about(path))?, None));
        }
        let own = s.lstat(&remote, ctl).map_err(about(path))?;
        let leads = own.is_link().then(|| s.stat(&remote, ctl));
        if let Some(Err(e)) = &leads {
            if of_session(e) {
                return Err(about(path)(e.clone()));
            }
        }
        Ok(entry_of(&s.core.people, name, &own, leads.as_ref()))
    }

    fn people(&self, path: &Text) -> Option<Arc<People>> {
        Some(self.at(path).ok()?.0.core.people.clone())
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (s, remote) = self.at(path)?;
        // before the open: a server that opens a pipe waits for its other end
        let facts = s.stat(&remote, ctl).map_err(about(path))?;
        if facts.is_dir() {
            return Err(Error::new(Code::IsADirectory).with_path(path));
        }
        if facts.is_special() {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("not a regular file"));
        }
        let handle = s.open(&remote, fxf::READ, &Facts::default(), ctl).map_err(about(path))?;
        let facts = s.fstat(&handle, ctl).map_err(about(path))?;
        Ok(Box::new(SftpReader { s, handle, path: path.clone(), facts, end: None, ctl: ctl.clone() }))
    }

    fn open_write(&self, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let (s, target) = self.at(path)?;
        SftpWriter::open(s, target, path, options, ctl).map_err(about(path)).map(|w| Box::new(w) as Box<dyn Writer>)
    }

    fn mkdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        Self::make_folder(&s, &remote, None, ctl).map_err(about(path))
    }

    fn mkdir_private(&self, path: &Text, ctl: &Control) -> Result<Option<Error>> {
        let (s, remote) = self.at(path)?;
        Self::make_folder(&s, &remote, Some(PRIVATE), ctl).map_err(about(path))?;
        // what the server made of it, before anything is put into it
        let narrowed = s.lstat(&remote, ctl).and_then(|facts| match facts.mode {
            Some(mode) if facts.is_dir() && mode & 0o777 & !PRIVATE != 0 => s.setstat(&remote, &Facts { mode: Some(PRIVATE), ..Facts::default() }, ctl),
            // (a server that tells no mode keeps none)
            _ => Ok(()),
        });
        match narrowed {
            // the job that goes on finds out what became of the session
            Err(e) => Ok(Some(about(path)(e))),
            Ok(()) => Ok(None),
        }
    }

    fn new_folder_mode(&self, path: &Text) -> (Option<u32>, Option<Error>) {
        let Ok((s, remote)) = self.at(path) else { return (None, None) };
        let name = beside(&Text::from("mode"), NEW_SUFFIX);
        // (the call has no control of its job: it waits no longer than this)
        let (mode, left) = s.plain_folder_mode(&remote, &name, &Control::with_timeout(PATIENCE));
        (mode, left.map(|e| e.with_path(&self.join(path, &name))))
    }

    fn untrusted(&self) -> bool {
        true
    }

    /// `TOGETHER` requests at a time: one way there and back.
    fn no_folder(&self, paths: &[Text], ctl: &Control) -> Result<Option<usize>> {
        for (n, some) in paths.chunks(TOGETHER).enumerate() {
            let mut outcome = Ok(None);
            let mut asked = Vec::with_capacity(some.len());
            for path in some {
                let sent = self.at(path).and_then(|(s, remote)| Ok((s.core.send(fxp::LSTAT, |o| o.bytes(&remote)).map_err(about(path))?, s)));
                match sent {
                    Ok(one) => asked.push(one),
                    Err(e) => {
                        outcome = Err(e);
                        break;
                    }
                }
            }
            for (i, (id, s)) in asked.into_iter().enumerate() {
                if !matches!(outcome, Ok(None)) {
                    s.core.forget(id);
                    continue;
                }
                outcome = match s.core.wait(id, ctl).and_then(|reply| s.facts(reply)) {
                    Ok(facts) if facts.is_dir() && !facts.is_link() => Ok(None),
                    Err(e) if e.code != Code::NotFound => Err(about(&some[i])(e)),
                    _ => Ok(Some(n * TOGETHER + i)),
                };
            }
            if !matches!(outcome, Ok(None)) {
                return outcome;
            }
        }
        Ok(None)
    }

    fn remove(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let gone = match s.simple(fxp::REMOVE, &remote, ctl) {
            Err(e) if !of_session(&e) && e.code != Code::NotFound && s.look(&remote, ctl)?.is_some_and(|f| f.is_dir()) => Err(Error::new(Code::IsADirectory)),
            other => other,
        };
        gone.map_err(about(path))
    }

    fn rmdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let Err(e) = s.simple(fxp::RMDIR, &remote, ctl) else { return Ok(()) };
        if of_session(&e) {
            return Err(about(path)(e));
        }
        // why not: a link, no folder, or one that is not empty
        let why = match s.look(&remote, ctl) {
            Ok(Some(facts)) if !facts.is_dir() => Error::new(Code::NotADirectory),
            Ok(Some(_)) if vague(&e) && s.has_entries(&remote, ctl).unwrap_or(false) => Error::new(Code::NotEmpty),
            _ => e,
        };
        Err(about(path)(why))
    }

    fn rename(&self, from: &Text, to: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let (s, old) = self.at(from)?;
        let (other, new) = self.at(to)?;
        if !Arc::ptr_eq(&s, &other) {
            return Err(Error::new(Code::CrossDevice).with_path(from));
        }
        let there = s.look(&new, ctl).map_err(about(to))?;
        if !replace {
            if there.is_some() {
                return Err(Error::new(Code::Exists).with_path(to));
            }
            return match s.rename(&old, &new, ctl) {
                Err(e) if vague(&e) => match (s.look(&old, ctl), s.look(&new, ctl)) {
                    (_, Ok(Some(_))) => Err(Error::new(Code::Exists).with_path(to)),
                    // the server does not say why (module text)
                    (Ok(Some(_)), Ok(None)) => Err(Error::new(Code::CrossDevice).with_path(from).with_detail(e.detail.unwrap_or_default())),
                    _ => Err(about(from)(e)),
                },
                other => other.map_err(about(from)),
            };
        }
        match there {
            None => s.rename(&old, &new, ctl).map_err(about(from)),
            // no folder is renamed aside: the caller goes its own way
            Some(facts) if facts.is_dir() && !s.server().is_some_and(|server| server.posix_rename) => {
                Err(Error::new(Code::Unsupported).with_path(to).with_detail("the server has no rename that replaces a folder"))
            }
            Some(_) => s.rename_over(&old, &new, ctl).map_err(about(from)),
        }
    }

    fn link(&self, kind: LinkKind, target: &Text, at: &Text, ctl: &Control) -> Result<()> {
        let (s, link) = self.at(at)?;
        if !matches!(kind, LinkKind::Symbolic | LinkKind::SymbolicFile | LinkKind::SymbolicFolder) {
            return Err(Error::new(Code::Unsupported).with_path(at).with_detail("a server makes symbolic links only"));
        }
        let Some(text) = target.to_bytes().filter(|b| !b.is_empty() && !b.contains(&0)) else {
            return Err(Error::new(Code::InvalidName).with_path(target).with_detail("a text that no bytes of a server stand for"));
        };
        if s.look(&link, ctl).map_err(about(at))?.is_some() {
            return Err(Error::new(Code::Exists).with_path(at));
        }
        // the draft: the link, then its text. OpenSSH: the text, then the link
        let openssh = s.server().is_some_and(|server| server.openssh);
        let (first, second) = if openssh { (&text, &link) } else { (&link, &text) };
        let reply = s.call(fxp::SYMLINK, |o| o.bytes(first).bytes(second), ctl).map_err(about(at))?;
        s.ok(reply).map_err(about(at))?;
        // a server that reads the two the other way round made another link
        match s.readlink(&link, ctl) {
            Ok(made) if made == text => Ok(()),
            Err(e) if of_session(&e) => Err(about(at)(e)),
            _ => Err(Error::new(Code::Unsupported).with_path(at).with_detail("the server made another link than the one that was asked for")),
        }
    }

    fn read_link(&self, path: &Text, ctl: &Control) -> Result<Text> {
        let (s, remote) = self.at(path)?;
        match s.readlink(&remote, ctl) {
            Ok(text) => Ok(Text::from_bytes(&text)),
            Err(e) if !of_session(&e) && e.code != Code::NotFound && s.look(&remote, ctl)?.is_some_and(|f| !f.is_link()) => {
                Err(Error::new(Code::InvalidArgument).with_path(path).with_detail("not a link"))
            }
            Err(e) => Err(about(path)(e)),
        }
    }

    /// The server sets what a link leads to (`SSH_FXP_SETSTAT`). A link
    /// itself has no mode, and its times and owner cannot be set: without
    /// `follow` a link is `unsupported`.
    fn set_attrs(&self, path: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        if attrs.is_empty() {
            return Ok(());
        }
        if attrs.ctime_ns.is_some() || attrs.win_attrs.is_some() || attrs.inode.is_some() {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("a server has modes, owners and two times"));
        }
        if !follow && s.lstat(&remote, ctl).map_err(about(path))?.is_link() {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("the attributes of a link itself"));
        }
        let set = (|| {
            let one_missing = attrs.uid.is_some() != attrs.gid.is_some() || attrs.mtime_ns.is_some() != attrs.atime_ns.is_some();
            let now = if one_missing || attrs.setid_only.is_some() { Some(s.stat(&remote, ctl)?) } else { None };
            if attrs.uid.is_some() || attrs.gid.is_some() {
                let had = now.and_then(|f| f.owner);
                let owner = attrs.uid.or(had.map(|o| o.0)).zip(attrs.gid.or(had.map(|o| o.1)));
                let Some(owner) = owner else {
                    return Err(Error::new(Code::Unsupported).with_detail("the server does not say who owns the entry"));
                };
                s.setstat(&remote, &Facts { owner: Some(owner), ..Facts::default() }, ctl)?;
            }
            let mut rest = Facts::default();
            if let Some(mode) = attrs.mode {
                let mut bits = mode & 0o7777;
                if let Some(named) = attrs.setid_only {
                    // only what the entry still has after its owner was set
                    let has = s.stat(&remote, ctl)?.mode.unwrap_or(0);
                    bits = (bits & !0o6000) | (bits & has & 0o6000) | (named & 0o6000);
                }
                rest.mode = Some(bits);
            }
            if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() {
                let had = now.and_then(|f| f.times);
                let atime = attrs.atime_ns.map(seconds).transpose()?.or(had.map(|t| t.0));
                let mtime = attrs.mtime_ns.map(seconds).transpose()?.or(had.map(|t| t.1));
                rest.times = Some(atime.zip(mtime).ok_or_else(|| Error::new(Code::Unsupported).with_detail("the server does not say the times of the entry"))?);
            }
            if rest != Facts::default() {
                s.setstat(&remote, &rest, ctl)?;
            }
            Ok(())
        })();
        set.map_err(about(path))
    }
}

// ---------------------------------------------------------------------------
// reading and writing a file
// ---------------------------------------------------------------------------

struct SftpReader {
    s: Arc<Session>,
    handle: Handle,
    path: Text,
    facts: Facts,
    /// Where the server said the file ends.
    end: Option<u64>,
    ctl: Control,
}

impl Reader for SftpReader {
    fn size(&self) -> Option<u64> {
        self.facts.size
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        if self.end.is_some_and(|end| offset >= end) {
            return Ok(0);
        }
        let core = &self.s.core;
        let mut done = 0;
        while done < buf.len() {
            // A window of requests, up to the end the server named (a
            // server that named none is asked a window at a time). Behind
            // that end one request at a time asks whether the file grew.
            let mut asked: VecDeque<(u32, usize)> = VecDeque::new();
            let mut planned = done;
            let mut sent = Ok(());
            while asked.len() < WINDOW && planned < buf.len() {
                let at = offset + planned as u64;
                let left = match self.facts.size {
                    Some(size) => size.checked_sub(at).filter(|left| *left > 0),
                    None => Some(u64::MAX),
                };
                let want = CHUNK.min(buf.len() - planned).min(left.map_or(usize::MAX, |left| usize::try_from(left).unwrap_or(usize::MAX)));
                match core.send(fxp::READ, |o| o.bytes(&self.handle.id).u64(at).u32(want as u32)) {
                    Ok(id) => asked.push_back((id, want)),
                    Err(e) => {
                        sent = Err(e);
                        break;
                    }
                }
                planned += want;
                if left.is_none_or(|left| left <= want as u64) {
                    break;
                }
            }
            let mut outcome = sent;
            let mut ended = false;
            let mut short = false;
            while let Some((id, want)) = asked.pop_front() {
                if outcome.is_err() || ended || short {
                    core.forget(id);
                    continue;
                }
                let reply = match core.wait(id, &self.ctl) {
                    Ok(reply) => reply,
                    Err(e) => {
                        outcome = Err(e);
                        continue;
                    }
                };
                if reply.kind != fxp::DATA {
                    let e = Session::refusal(&reply, "data");
                    if is_eof(&e) {
                        ended = true;
                    } else {
                        outcome = self.s.checked(Err(e));
                    }
                    continue;
                }
                let data = match self.s.checked(reply.fields().string(MAX_DATA, "data")) {
                    Ok(data) if !data.is_empty() && data.len() <= want => data,
                    Ok(data) => {
                        outcome = self.s.checked(Err(protocol(format!("{} bytes where up to {want} were asked for", data.len()))));
                        continue;
                    }
                    Err(e) => {
                        outcome = Err(e);
                        continue;
                    }
                };
                buf[done..done + data.len()].copy_from_slice(data);
                done += data.len();
                // fewer than were asked for: what follows is asked for again
                short = data.len() < want;
            }
            outcome.map_err(about(&self.path))?;
            if ended {
                self.end = Some(offset + done as u64);
                break;
            }
        }
        Ok(done)
    }

    /// The facts of the file that is open, without set-user-id and
    /// set-group-id: a copy from a server does not carry them.
    fn stat(&self) -> Option<Stat> {
        let mut stat = self.facts.stat();
        stat.mode = stat.mode.map(|m| m & !0o6000);
        Some(stat)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.facts = self.s.fstat(&self.handle, &self.ctl).map_err(about(&self.path))?;
        self.end = None;
        Ok(self.facts.size)
    }
}

struct SftpWriter {
    s: Arc<Session>,
    ctl: Control,
    /// The target: its provider path, and its path on the server.
    path: Text,
    target: Vec<u8>,
    /// The part file; None: the bytes go behind the end of the target.
    part: Option<Vec<u8>>,
    handle: Option<Handle>,
    /// Where the next byte goes, and where the first one went.
    at: u64,
    base: u64,
    /// Write requests whose answers have not come.
    asked: VecDeque<u32>,
    mode: WriteMode,
    replaces: Option<Target>,
    rights: Option<Rights>,
    /// What had the name when the writer was opened.
    old: Option<Facts>,
    /// The rights that `keep_rights` took from it.
    kept: Option<Facts>,
    rights_done: bool,
    /// The mode `WriteOptions::attrs` names, and what the source's asks for.
    planned: Option<u32>,
    unix_mode: Option<u32>,
    /// Committed or given up.
    over: bool,
}

impl SftpWriter {
    fn open(s: Arc<Session>, target: Vec<u8>, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<SftpWriter> {
        let old = s.look(&target, ctl)?;
        let mut w = SftpWriter {
            s: s.clone(),
            ctl: ctl.clone(),
            path: path.clone(),
            target,
            part: None,
            handle: None,
            at: 0,
            base: 0,
            asked: VecDeque::new(),
            mode: options.mode,
            replaces: options.replaces.clone(),
            rights: options.rights,
            old,
            kept: None,
            rights_done: false,
            planned: options.attrs.mode,
            unix_mode: options.unix_mode,
            over: false,
        };
        if options.mode == WriteMode::Append {
            w.open_to_append(options, ctl)?;
            return Ok(w);
        }
        match (options.mode, &w.old) {
            (WriteMode::Create, Some(_)) if !options.in_place_of_folder => return Err(Error::new(Code::Exists).with_path(path)),
            (WriteMode::Replace, Some(there)) if there.is_dir() => return Err(Error::new(Code::IsADirectory).with_path(path)),
            _ => {}
        }
        if options.mode == WriteMode::Replace && w.replaces.is_some() {
            w.is_the_target(ctl)?;
        }
        // for its owner alone while it is written, where a mode follows;
        // else what the source's mode asks for and the server's umask leaves
        let private = options.attrs.mode.is_some() || options.rights.is_some();
        let mode = if private { 0o600 } else { options.unix_mode.unwrap_or(0o666) & 0o777 };
        let facts = Facts { mode: Some(mode), ..Facts::default() };
        let name = Text::from_bytes(last_name(&w.target));
        let mut tries = (0..8).map(|_| beside(&name, PART_SUFFIX));
        loop {
            let Some(part) = tries.next() else {
                return Err(Error::new(Code::Busy).with_path(path).with_detail("no free name for the part file"));
            };
            let part = sibling(&w.target, &part);
            match s.open(&part, fxf::WRITE | fxf::CREAT | fxf::EXCL, &facts, ctl) {
                Ok(handle) => {
                    (w.part, w.handle) = (Some(part), Some(handle));
                    return Ok(w);
                }
                // the name is taken, by whatever: it stays, another is tried
                Err(e) if !of_session(&e) && s.look(&part, ctl)?.is_some() => {}
                Err(e) => return Err(e),
            }
        }
    }

    /// `WriteMode::Append`: the file itself, opened for writing, and where
    /// it ends.
    fn open_to_append(&mut self, options: &WriteOptions, ctl: &Control) -> Result<()> {
        let s = self.s.clone();
        let mut flags = fxf::WRITE;
        let mut facts = Facts::default();
        match (&options.expect, &self.old) {
            // the file the caller looked at: no link, as long as it was, and of the time
            (Some(expect), Some(there)) if !there.is_link() && !there.is_dir() && !there.is_special() && there.size == Some(expect.len) && is_of(expect, there) => {}
            (Some(_), _) => return Err(changed("it is not the file that was looked at").with_path(&self.path)),
            (None, Some(_)) => {}
            (None, None) => {
                flags |= fxf::CREAT;
                facts.mode = Some(options.unix_mode.unwrap_or(0o666) & 0o777);
            }
        }
        let handle = s.open(&self.target, flags, &facts, ctl)?;
        let now = s.fstat(&handle, ctl)?;
        let Some(size) = now.size.filter(|size| options.expect.is_none_or(|expect| expect.len == *size && is_of(&expect, &now))) else {
            let _ = handle.close(ctl);
            return Err(changed("it is not as long as the file that was looked at, or not of its time").with_path(&self.path));
        };
        (self.at, self.base, self.handle) = (size, size, Some(handle));
        Ok(())
    }

    /// Is what has the name the entry `replaces` names (module text)?
    fn is_the_target(&self, ctl: &Control) -> Result<Option<Facts>> {
        let now = self.s.look(&self.target, ctl)?;
        let Some(want) = &self.replaces else { return Ok(now) };
        let link = match &now {
            Some(there) if there.is_link() => Some(Text::from_bytes(&self.s.readlink(&self.target, ctl)?)),
            _ => None,
        };
        match &now {
            Some(there) if !there.is_dir() && want.is_still(&Target::of(&there.stat(), link)) => Ok(now),
            Some(_) => Err(changed("it is not what was looked at").with_path(&self.path)),
            None => Err(changed("the file is gone").with_path(&self.path)),
        }
    }

    fn file(&self) -> Result<&Handle> {
        self.handle.as_ref().ok_or_else(|| Error::new(Code::Closed).with_path(&self.path))
    }

    /// The answer to the oldest write request.
    fn answer(&mut self) -> Result<()> {
        let Some(id) = self.asked.pop_front() else { return Ok(()) };
        let reply = self.s.core.wait(id, &self.ctl)?;
        self.s.ok(reply)
    }

    /// Every byte that was sent is written.
    fn settle(&mut self) -> Result<()> {
        while !self.asked.is_empty() {
            self.answer()?;
        }
        Ok(())
    }

    /// Puts `mode` on the open file and reads it back.
    fn put_mode(&self, mode: u32) -> Result<bool> {
        let file = self.file()?;
        self.s.fsetstat(file, &Facts { mode: Some(mode & 0o7777), ..Facts::default() }, &self.ctl)?;
        Ok(self.s.fstat(file, &self.ctl)?.mode.is_some_and(|now| now & 0o7777 == mode & 0o7777))
    }

    /// What of the rights of `old` cannot be put on the new file; empty:
    /// it has them all.
    fn take_rights(&mut self, old: &Facts) -> Result<Vec<&'static str>> {
        if old.is_link() {
            return Ok(vec!["link"]);
        }
        let (Some(owner), Some(mode)) = (old.owner, old.mode) else { return Ok(vec!["unread"]) };
        let file = self.file()?;
        let mut new = self.s.fstat(file, &self.ctl)?;
        if new.owner != Some(owner) {
            // (who may not give a file away is told so by the server)
            match self.s.fsetstat(file, &Facts { owner: Some(owner), ..Facts::default() }, &self.ctl) {
                Err(e) if of_session(&e) => return Err(e),
                _ => new = self.s.fstat(file, &self.ctl)?,
            }
        }
        let mut lost = Vec::new();
        match new.owner {
            Some(now) => {
                if now.0 != owner.0 {
                    lost.push("owner");
                }
                if now.1 != owner.1 {
                    lost.push("group");
                }
            }
            None => lost.push("unread"),
        }
        if lost.is_empty() && !self.put_mode(mode)? {
            lost.push("mode");
        }
        if lost.is_empty() {
            self.kept = Some(*old);
        }
        Ok(lost)
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        self.settle()?;
        let ctl = self.ctl.clone();
        let mut set = Facts::default();
        if self.part.is_some() {
            if self.rights.is_some() {
                if !self.rights_done {
                    return Err(Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_detail("the rights were not put on the new file"));
                }
            } else {
                set.mode = attrs.mode.or(self.planned).map(|mode| mode & 0o7777);
            }
        }
        if attrs.mtime_ns.is_some() || attrs.atime_ns.is_some() {
            let had = match attrs.mtime_ns.and(attrs.atime_ns) {
                Some(_) => None,
                None => self.s.fstat(self.file()?, &ctl)?.times,
            };
            // (a new file that is given one time: the other is the same)
            let mtime = attrs.mtime_ns.map(seconds).transpose()?.or(had.map(|t| t.1));
            let atime = attrs.atime_ns.map(seconds).transpose()?.or(mtime);
            set.times = atime.zip(mtime.or(atime));
        }
        if set != Facts::default() {
            self.s.fsetstat(self.file()?, &set, &ctl)?;
        }
        if let Some(file) = self.handle.take() {
            file.close(&ctl)?;
        }
        let Some(part) = self.part.clone() else { return Ok(()) };
        // the last look at what has the name
        let now = if self.mode == WriteMode::Replace { self.is_the_target(&ctl)? } else { self.s.look(&self.target, &ctl)? };
        if let Some(kept) = &self.kept {
            let rights = |f: &Facts| (f.owner, f.mode.map(|m| m & 0o7777));
            if now.as_ref().map(rights) != Some(rights(kept)) {
                return Err(changed("the rights of the file that is replaced are not what they were").with_path(&self.path));
            }
        }
        match (self.mode, now) {
            (WriteMode::Create, Some(_)) => Err(Error::new(Code::Exists).with_path(&self.path)),
            (WriteMode::Replace, Some(there)) if there.is_dir() => Err(Error::new(Code::IsADirectory).with_path(&self.path)),
            (WriteMode::Replace, Some(_)) => self.s.rename_over(&part, &self.target, &ctl),
            _ => match self.s.rename(&part, &self.target, &ctl) {
                Err(e) if vague(&e) && self.s.look(&self.target, &ctl)?.is_some() => Err(Error::new(Code::Exists).with_path(&self.path)),
                other => other,
            },
        }
    }

    /// Takes away what was written. Not to be stopped, but not for ever:
    /// a part file that cannot go stays, and a search for leftovers finds it.
    fn give_up(&mut self) {
        if std::mem::replace(&mut self.over, true) {
            return;
        }
        for id in self.asked.drain(..) {
            self.s.core.forget(id);
        }
        let quiet = Control::with_timeout(PATIENCE);
        match self.part.take() {
            Some(part) => {
                if let Some(file) = self.handle.take() {
                    let _ = file.close(&quiet);
                }
                let _ = self.s.simple(fxp::REMOVE, &part, &quiet);
            }
            None => {
                if let Some(file) = self.handle.take() {
                    let _ = self.s.fsetstat(&file, &Facts { size: Some(self.base), ..Facts::default() }, &quiet);
                    let _ = file.close(&quiet);
                }
            }
        }
    }
}

/// Has the file the time of the last change that the caller saw?
fn is_of(expect: &Expected, now: &Facts) -> bool {
    expect.mtime_ns.is_none_or(|ns| now.stat().mtime_ns == Some(ns))
}

impl Writer for SftpWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        for piece in data.chunks(CHUNK) {
            while self.asked.len() >= WINDOW {
                self.answer().map_err(about(&self.path))?;
            }
            let Some(next) = self.at.checked_add(piece.len() as u64) else {
                return Err(Error::new(Code::Limit).with_path(&self.path).with_detail("a file longer than 2^64 bytes"));
            };
            let at = self.at;
            let id = {
                let file = self.file()?;
                self.s.core.send(fxp::WRITE, |o| o.bytes(&file.id).u64(at).bytes(piece)).map_err(about(&self.path))?
            };
            self.asked.push_back(id);
            self.at = next;
        }
        Ok(())
    }

    fn commit(mut self: Box<Self>, attrs: &Attrs) -> Result<()> {
        match self.finish(attrs) {
            Ok(()) => {
                self.over = true;
                Ok(())
            }
            Err(e) => {
                self.give_up();
                Err(about(&self.path)(e))
            }
        }
    }

    fn abort(mut self: Box<Self>) {
        self.give_up();
    }

    fn keep_rights(&mut self) -> Result<Option<String>> {
        self.settle().map_err(about(&self.path))?;
        self.rights_done = true;
        let Some(rights) = self.rights else { return Ok(None) };
        let path = self.path.clone();
        let not_kept = |what: &str| Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_path(&path).with_detail(what);
        if self.part.is_none() {
            return Err(not_kept("a file that is added to keeps its own"));
        }
        let Some(old) = self.old else {
            // nothing had the name: for its owner alone, with what the mode
            // asked for gives him
            let mode = self.planned.or(self.unix_mode).map_or(0o600, |m| m & 0o700);
            return match self.put_mode(mode).map_err(about(&self.path))? {
                true => Ok(None),
                false => Err(not_kept("mode")),
            };
        };
        let lost = self.take_rights(&old).map_err(about(&self.path))?;
        if lost.is_empty() {
            return Ok(None);
        }
        let lost = lost.join(", ");
        if rights == Rights::Keep {
            return Err(not_kept(&lost));
        }
        // for its owner alone: of the mode what the owner had
        let mode = old.mode.filter(|_| !old.is_link()).map_or(0o600, |m| m & 0o700);
        match self.put_mode(mode).map_err(about(&self.path))? {
            true => Ok(Some(lost)),
            false => Err(not_kept(&lost)),
        }
    }

    fn takes_times(&mut self, attrs: &Attrs) -> bool {
        [attrs.mtime_ns, attrs.atime_ns].into_iter().flatten().all(|ns| seconds(ns).is_ok())
    }

    /// (What a server says only when the file is closed comes with `commit`, which
    /// needs the open file for the mode and the times.)
    fn settled(&mut self) -> Result<()> {
        self.settle().map_err(about(&self.path))
    }

    fn name_now(&self) -> Option<Text> {
        Some(Text::from_bytes(last_name(self.part.as_deref().unwrap_or(&self.target))))
    }
}

impl Drop for SftpWriter {
    fn drop(&mut self) {
        self.give_up();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn name_packet(names: &[(&[u8], u32)]) -> Reply {
        let mut out = Out::new(fxp::NAME).u32(7).u32(names.len() as u32);
        for (name, mode) in names {
            out = out.bytes(name).bytes(b"long").facts(&Facts { mode: Some(*mode), ..Facts::default() });
        }
        Reply { kind: fxp::NAME, body: out.done()[4..].to_vec() }
    }

    #[test]
    fn a_request_is_laid_out_as_the_draft_has_it() {
        // SSH_FXP_OPEN: id, filename, pflags, attrs (section 6.3)
        let facts = Facts { size: Some(5), owner: Some((1, 2)), mode: Some(0o644), times: Some((3, 4)) };
        let packet = Out::new(fxp::OPEN).u32(9).bytes(b"/a").u32(fxf::WRITE | fxf::CREAT | fxf::EXCL).facts(&facts).done();
        let mut want = vec![0, 0, 0, 47, 3, 0, 0, 0, 9, 0, 0, 0, 2, b'/', b'a', 0, 0, 0, 0x2a, 0, 0, 0, 0x0f];
        want.extend([0, 0, 0, 0, 0, 0, 0, 5, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0x01, 0xa4, 0, 0, 0, 3, 0, 0, 0, 4]);
        assert_eq!(packet, want);
        // and read back the same
        assert_eq!(In { rest: &packet[19..] }.facts().unwrap(), facts);
    }

    #[test]
    fn a_field_never_reaches_past_its_packet() {
        let code = |r: Result<()>| r.unwrap_err().code;
        assert_eq!(code(In { rest: &[0, 0, 0] }.u32().map(drop)), Code::Other(PROTOCOL));
        // a string that says it is longer than what is left
        assert_eq!(code(In { rest: &[0, 0, 0, 9, b'a'] }.string(MAX_NAME, "a name").map(drop)), Code::Other(PROTOCOL));
        // and one that is longer than a name may be, before a byte is taken
        assert_eq!(code(In { rest: &[0, 1, 0, 0] }.string(MAX_NAME, "a name").map(drop)), Code::Other(PROTOCOL));
        // flags version 3 does not have
        assert_eq!(code(In { rest: &[0, 0, 0, 0x10] }.facts().map(drop)), Code::Other(PROTOCOL));
        // more extended attributes than bytes
        assert_eq!(code(In { rest: &[0x80, 0, 0, 0, 0xff, 0xff, 0xff, 0xff] }.facts().map(drop)), Code::Other(PROTOCOL));
    }

    #[test]
    fn what_an_entry_is() {
        let entry = |name: &str, mode: u32, leads: Option<Result<Facts>>| entry_of(&Arc::new(People::new(None, PATIENCE)), name.into(), &Facts { mode: Some(mode), ..Facts::default() }, leads.as_ref()).flags;
        assert_eq!(entry("f", 0o100644, None), 0);
        assert_eq!(entry(".f", 0o100755, None), HIDDEN | EXEC);
        assert_eq!(entry("d", 0o040755, None), DIR);
        assert_eq!(entry("p", 0o010644, None), SPECIAL);
        assert_eq!(entry("l", 0o120777, Some(Ok(Facts { mode: Some(0o040755), ..Facts::default() }))), LINK | DIR);
        assert_eq!(entry("l", 0o120777, Some(Err(Error::new(Code::NotFound)))), LINK | BROKEN);
        assert_eq!(entry("l", 0o120777, Some(Err(Error::new(Code::Permission)))), LINK);
        // the draft asks for the permission bits only: a file then
        assert_eq!(entry("f", 0o644, None), 0);
    }

    #[test]
    fn a_status_is_an_error_with_a_code() {
        assert!(status_error(fx::OK, b"").is_none());
        let code = |status| status_error(status, b"said\x1b[2J so").unwrap();
        assert_eq!(code(fx::NO_SUCH_FILE).code, Code::NotFound);
        assert_eq!(code(fx::PERMISSION_DENIED).code, Code::Permission);
        assert_eq!(code(fx::OP_UNSUPPORTED).code, Code::Unsupported);
        assert!(vague(&code(fx::FAILURE)) && is_eof(&code(fx::EOF)));
        assert_eq!(code(fx::NO_SUCH_FILE).detail.as_deref(), Some("said so"));
    }

    #[test]
    fn the_paths_of_a_server() {
        assert_eq!(last_name(b"/a/b.txt"), b"b.txt");
        assert_eq!(child(b"/", b"x"), b"/x");
        assert_eq!(child(b"/a", b"x"), b"/a/x");
        assert_eq!(sibling(b"/a/b.txt", &"c".into()), b"/a/c");
        assert_eq!(location_of(SFTP, &"box".into(), b"/home/me").unwrap(), Text::from("sftp:box/home/me"));
        assert_eq!(location_of(SFTP, &"box".into(), b"/").unwrap(), Text::from("sftp:box/"));
        assert!(location_of(SFTP, &"box".into(), b"C:\\Users").is_err());
        assert_eq!(seconds(1_999_999_999).unwrap(), 1);
        assert!(seconds(-1).is_err() && seconds(i128::from(u32::MAX) * 1_000_000_000 + 1_000_000_000).is_err());
    }

    #[test]
    fn the_names_of_a_listing_answer_are_counted_against_its_bytes() {
        let reply = name_packet(&[(b"a", 0o100644), (b"b", 0o040755)]);
        let mut fields = reply.fields();
        assert_eq!(fields.u32().unwrap(), 2);
        assert_eq!(fields.string(MAX_NAME, "a name").unwrap(), b"a");
        // a count that the bytes cannot hold
        let mut lie = name_packet(&[(b"a", 0o100644)]).body;
        lie[5..9].copy_from_slice(&1_000_000u32.to_be_bytes());
        let mut fields = In { rest: &lie[5..] };
        let count = fields.u32().unwrap() as usize;
        assert!(count > fields.rest.len() / 12);
    }

    #[test]
    fn a_location_without_a_session_is_not_connected() {
        let engine = crate::Engine::new();
        let at = |s: &str| Location::parse(&s.into()).unwrap();
        let none = crate::Allowed::none();
        assert_eq!(engine.stat(&at("sftp:nowhere/etc"), false, &none).unwrap_err().code, Code::Other(NOT_CONNECTED));
        assert_eq!(engine.stat(&at("sftp:nowhere"), false, &none).unwrap_err().code, Code::InvalidArgument);
        assert!(engine.sftp.state(&"nowhere".into()).is_none() && !engine.sftp.close(&"nowhere".into()));
        // and it is on a server, by its text
        assert_eq!(engine.away_reason(&at("sftp:nowhere/etc"), false).unwrap(), Some(crate::provider::reason::SERVER));
        for site in ["", "-x", "a b", "a/b"] {
            assert_eq!(engine.sftp.open(&site.into(), &"/nothing".into(), &[], &OpenOptions::default()).unwrap_err().code, Code::InvalidName, "{site:?}");
        }
    }
}

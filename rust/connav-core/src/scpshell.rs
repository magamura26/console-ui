//! SCP panels: folders of a host that has a shell and `scp`, and no SFTP.
//!
//! A location is `scp:<site>/<path>`. One `ssh ... <host> sh` runs for a
//! session (`sshproc::ssh_sh_args`; the word `sh` is all the command there
//! is), and everything is a line on the input of that `sh`. Sessions are
//! opened, asked, ended and described as those of `sftp.rs`, which keeps both
//! kinds.
//!
//! Commands. One at a time (`Turn`). A line is a fixed text of this file; the
//! only words in it that are not are numbers made here and paths, each quoted
//! by `remotesh::quote`, which refuses a line end. Every path is a full one,
//! so none begins with `-`; the text of a link can, and stands behind `--`.
//! What a command wrote comes back in a frame:
//!
//! ```text
//! <output>\n<mark> <exit code>\n<what it wrote as errors>\n<mark>\n
//! ```
//!
//! The mark is 32 random letters, new for each command. The line has it in
//! two halves, so a host that echoes its input does not produce one. A
//! command that was given up is not lost: whoever comes next first reads to
//! its mark. The next line is sent only after the frame of the last one has
//! ended, so a shell that reads ahead (`dash` did) finds nothing of ours.
//!
//! The start. Whatever comes before the first mark (a greeting, the output of
//! a start file) is passed over. After that a second command has to give
//! exactly its own output: a host that echoes, prompts or adds words fails
//! here with `protocol` and with what came. `LC_ALL=C` and `TZ=UTC0` are set,
//! aliases and functions with the names of the commands go.
//!
//! A listing is two things in one command: the names, from the shell itself
//! (`for f in .* *`), each ended by a NUL and with a letter that says whether
//! it is a link and where that leads; then `ls -lan`. The names are exact
//! whatever is in them, and a row of `ls` counts only for a name of the first
//! part:
//!
//! * blanks at either end stay: one blank stands between the time and the
//!   name, and all behind it is the name;
//! * ` -> ` in the name of a file is a part of it. In the row of a link the
//!   name is what stands before one of the ` -> ` and is a link by the first
//!   part; when that is true of two, the row is for neither;
//! * a name with a line end makes a row that no name fits, and it can make
//!   one that looks like that of another entry. A name that two rows fit has
//!   no facts. A name with a line end has none, and since `quote` refuses it
//!   no call takes it (`invalid-name`).
//!
//! A listing is `LISTING` bytes at the most and has `NAMES_MOST` names at the
//! most (`limit`). A row that is longer than two names is not read.
//!
//! An entry without facts is listed with no `Stat`, like one whose stat
//! failed. Sizes and modes of a listing are for the screen: a copy looks
//! again and checks what the scp record says and what came. Times are whole
//! or parts of seconds where the `ls` of the host has a form for them
//! (`--full-time`, `-T`), else minutes, or days for what is older than half a
//! year. Owner and group are numbers; their names are told by three commands,
//! once in a session and when a listing first shows an owner (`people_of`,
//! `people.rs`): `USERS`, `GROUPS` and `ACCOUNT`, fixed lines without a word of
//! the host or the user in them. Each is given five seconds by the host
//! itself, since a command that waits for a directory service would keep the
//! shell, and is cut to what `people.rs` takes. Where one of the first two says
//! nothing a line of `FILES` writes the file of the same names. That is five
//! lines at the most, each behind the last answer, and in a login of its own the
//! two of the start before them (`enter`).
//!
//! Whole files go by the scp protocol inside that shell (OpenSSH, `scp.c`,
//! `source` and `sink`). It has no version and no way back:
//!
//! * `scp -f`: it sends `C<mode> <size> <name>`, then `size` bytes, then a
//!   byte 0. The name must be the one that was asked for, and the size the
//!   one of the look before. Another name, a path, `..`, a record for a
//!   folder (`D`, `E`) or for times that nobody asked for (`T`) end the
//!   session with `protocol`: an honest scp sends none of these, and clients
//!   that took them wrote where the host wanted (CVE-2019-6111 and its
//!   kind). The bytes are counted; no mark is looked for in them. The
//!   answers of the client are always the same three zeros, so `printf`
//!   gives them on the host, and the shell can listen meanwhile: `stop` ends
//!   that scp, and the session goes on. The mark of the end is only sent
//!   after the last byte came. When nothing comes for as long as the host has
//!   for an answer, the shell is asked whether its scp still runs (`look`).
//!   It says a mark when it does not. That can cross with the end of the
//!   file, so the shell listens on until `done` or `stop`, and such a mark is
//!   allowed before the last one;
//! * `scp -t`: takes the size first. Bytes that arrive after an scp that died
//!   would be commands for the shell. So the shell passes over every line
//!   after it, up to a word that is sent last. An upload cannot be stopped in
//!   the middle: what is missing is filled up when it is `FILL` bytes or
//!   fewer, else the session ends. WinSCP has the same choice.
//!
//! Either is given up only after the first byte of the host: before it the
//! shell may still take what is sent into its own buffer, and then neither
//! `read` nor `scp` gets it. A host that sends none for `PATIENCE`, or takes
//! nothing of the zeros for as long, loses the session.
//!
//! While a file is on its way every other call for the site waits. A thread
//! that reads a file and then needs the site for something else, as the copy
//! from a site to itself does, would wait for itself: the rest of the file is
//! then fetched into a file without a name in the folder for temporary files
//! (`Down::park`). A viewer reads parts by `tail -c` and `head -c`, each a
//! command of its own; a host without them gives it a private copy. A private
//! copy is made when the folder has room for the size that was announced, and
//! never gets more bytes than that.
//!
//! Writing: the part file is made by the shell for the owner alone (`make`),
//! filled, looked at (a file, and as long as what was sent), given its mode
//! and times, and renamed. Without `replace` the name is given by `ln`, which
//! fails when something has it; where `ln` cannot, by a test and `mv`. For
//! that one, and for `rename`, a file that comes to the name between the test
//! and the `mv` is replaced: a shell has no rename that refuses.
//!
//! `set -C` alone does not make the part file safe: it opens a FIFO or a
//! device that has the name, or a link to one, and whoever made the FIFO
//! would read the file. A test before it leaves a moment between the two. So
//! the name is always `<start of name>~<16 hex>.connav-part`, which nobody
//! can have taken, and never `<name>.connav-part`, for which somebody can
//! wait: `ln` does not help, since it puts the file into a folder that has the
//! name. What this does not close: in a folder that others may write to and
//! that has no sticky bit, they can rename the part file away and put
//! something else there before the `scp`, the `chmod` or the `mv`, as with
//! every program that goes by paths. When the host does not answer for
//! `PATIENCE` after a cancel, or the session ends, the part file stays.
//!
//! What a host has not here: random reads, appending, a watch of the folder,
//! free room. `untrusted` is true (`ops.rs`, "Servers").

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};
use std::process::ChildStdout;
use std::sync::{mpsc, Arc, Condvar, Mutex, OnceLock, Weak};
use std::thread::ThreadId;
use std::time::{Duration, Instant};

use crate::archive::time::days;
use crate::engine::Shared;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::local::PART_SUFFIX;
use crate::location::SCP;
use crate::ops::{beside, NEW_SUFFIX, OLD_SUFFIX};
use crate::people::{self, People};
use crate::provider::{
    Attrs, Caps, Control, Entry, LinkKind, Provider, Reader, Rights, Stat, Target, WriteMode, WriteOptions, Writer, BROKEN, DIR, EXEC, HIDDEN, LINK,
    RIGHTS_NOT_KEPT, SPECIAL,
};
use crate::remotesh::quote;
use crate::sftp::{
    about, changed, last_name, of_session, session_at, shown, sibling, Core, OpenOptions, Opened, Session, Sessions, MAX_NAME, NOT_CONNECTED, PATIENCE, PRIVATE,
    PROTOCOL, S_IFDIR, S_IFLNK, S_IFMT, S_IFREG, TICK,
};
use crate::sshproc::clean;
use crate::text::Text;

/// Bytes of the host that are held before it has to wait.
const HELD: usize = 1 << 20;
/// Bytes of a file in one write to the host.
pub(crate) const PIECE: usize = 64 * 1024;
/// Bytes a viewer asks for in one command.
pub(crate) const PART: usize = 256 * 1024;
/// What one listing may have.
pub(crate) const LISTING: usize = 256 << 20;
/// The names in it: each takes some hundred bytes here.
pub(crate) const NAMES_MOST: usize = 2_000_000;
/// The longest row of `ls`: a link, its text, and what stands before them.
const ROW: usize = 2 * MAX_NAME + 512;
/// What any other command may write.
const OUTPUT: usize = 1 << 20;
/// What of the errors of a command is kept.
const WORDS: usize = 16 * 1024;
/// The zeros that are sent to end an upload that was given up.
const FILL: u64 = 8 << 20;
/// What stays free in the folder for temporary files beside a private copy.
const MARGIN: u64 = 64 << 20;

pub(crate) const SECOND: i128 = 1_000_000_000;

// exit codes of the lines of this file
const NOT_A_FOLDER: i32 = 90;
const EXISTS: i32 = 91;
const NOT_CLOSED: i32 = 92;
const NOT_MADE: i32 = 93;
const NOT_REMOVED: i32 = 94;
const NO_LINK: i32 = 95;
const NO_FILE: i32 = 96;
const NO_RIGHT: i32 = 97;

// ---------------------------------------------------------------------------
// the bytes of the host
// ---------------------------------------------------------------------------

#[derive(Default)]
struct Flow {
    chunks: VecDeque<Vec<u8>>,
    /// Bytes of the first chunk that were taken.
    at: usize,
    len: usize,
    /// The output of the program has ended.
    ended: bool,
}

impl Flow {
    fn push(&mut self, chunk: Vec<u8>) {
        self.len += chunk.len();
        self.chunks.push_back(chunk);
    }

    /// Puts bytes back that were taken last.
    fn unread(&mut self, bytes: Vec<u8>) {
        if bytes.is_empty() {
            return;
        }
        if let Some(first) = self.chunks.front_mut() {
            first.drain(..self.at);
        }
        self.at = 0;
        self.len += bytes.len();
        self.chunks.push_front(bytes);
    }

    fn take(&mut self, buf: &mut [u8]) -> usize {
        let mut n = 0;
        while n < buf.len() {
            let Some(first) = self.chunks.front() else { break };
            let some = (first.len() - self.at).min(buf.len() - n);
            buf[n..n + some].copy_from_slice(&first[self.at..self.at + some]);
            n += some;
            self.at += some;
            if self.at == first.len() {
                self.chunks.pop_front();
                self.at = 0;
            }
        }
        self.len -= n;
        n
    }

    /// The first chunk, or what is left of it.
    fn chunk(&mut self) -> Vec<u8> {
        let mut first = self.chunks.pop_front().unwrap_or_default();
        first.drain(..self.at);
        self.at = 0;
        self.len -= first.len();
        first
    }
}

#[derive(Default)]
struct Turns {
    busy: bool,
    /// The mark of a command that nobody waited for.
    pending: Option<String>,
    /// Who holds the turn for a file that comes, and that file.
    down: Option<(ThreadId, Weak<Mutex<Down>>)>,
    /// Who holds it for a file that goes.
    up: Option<ThreadId>,
}

/// What the start found out.
struct Host {
    times: Times,
    /// The option of `ls` for them, with a blank before it.
    full: &'static str,
    umask: u32,
    /// `tail -c` and `head -c` do what a viewer needs.
    parts: bool,
    /// The clock of the host, seconds since 1970, and when it was read.
    clock: i64,
    read: Instant,
}

/// The shell of one session.
pub(crate) struct Shell {
    flow: Mutex<Flow>,
    moved: Condvar,
    turns: Mutex<Turns>,
    free: Condvar,
    host: OnceLock<Host>,
    /// How long a file may stand still before the shell is asked why.
    stall: Duration,
    /// The first words of the host, for the error of a start that fails.
    first: Mutex<Vec<u8>>,
}

/// The mark of a command, and the word that ends an upload.
struct Mark(String);

impl Mark {
    fn new() -> Result<Mark> {
        let mut bytes = [0u8; 32];
        getrandom::fill(&mut bytes).map_err(|_| Error::new(Code::Io).with_detail("the system gave no random bytes"))?;
        Ok(Mark(bytes.iter().map(|b| char::from(b'a' + b % 26)).collect()))
    }

    /// The two halves with a blank between them.
    fn halves(&self) -> String {
        format!("{} {}", &self.0[..16], &self.0[16..])
    }
}

/// What a command gave.
struct Said {
    out: Vec<u8>,
    /// There was more than the caller takes: it is gone.
    over: bool,
    code: i32,
    words: Vec<u8>,
}

impl Said {
    /// The output of a command that ended well, else its error.
    fn fine(self) -> Result<Vec<u8>> {
        if self.code != 0 {
            return Err(refused(self.code, &self.words));
        }
        if self.over {
            return Err(Error::new(Code::Limit).with_detail("the host answers with more than is taken"));
        }
        Ok(self.out)
    }
}

/// The thread that reads what the program writes.
pub(crate) fn read_output(core: Arc<Core>, shell: Arc<Shell>, mut output: ChildStdout) {
    let mut greeted = false;
    loop {
        let mut chunk = vec![0u8; PIECE];
        let n = match output.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        };
        chunk.truncate(n);
        if shell.host.get().is_none() {
            let mut first = lock(&shell.first);
            let room = 2048usize.saturating_sub(first.len()).min(n);
            first.extend_from_slice(&chunk[..room]);
        }
        let mut flow = lock(&shell.flow);
        flow.push(chunk);
        shell.moved.notify_all();
        if !greeted {
            greeted = true;
            core.greeted(Vec::new());
        }
        while flow.len > HELD && core.dead().is_none() {
            flow = wait(&shell.moved, flow);
        }
    }
    lock(&shell.flow).ended = true;
    shell.moved.notify_all();
    shell.ended(&core);
}

pub(crate) fn wait<'a, T>(on: &Condvar, guard: std::sync::MutexGuard<'a, T>) -> std::sync::MutexGuard<'a, T> {
    match on.wait_timeout(guard, TICK) {
        Ok((guard, _)) => guard,
        Err(poisoned) => poisoned.into_inner().0,
    }
}

impl Shell {
    pub(crate) fn new(stall: Duration) -> Shell {
        Shell {
            flow: Mutex::default(),
            moved: Condvar::new(),
            turns: Mutex::default(),
            free: Condvar::new(),
            host: OnceLock::new(),
            stall,
            first: Mutex::default(),
        }
    }

    /// `why`, and what the host wrote first, when it wrote something.
    fn with_first(&self, why: &str) -> String {
        let said: String = clean(&lock(&self.first)).trim().chars().take(400).collect();
        if said.is_empty() { why.to_string() } else { format!("{why}. The host began with: {said}") }
    }

    /// The program has ended: the error of the session, the same whoever sees
    /// it first.
    fn ended(&self, core: &Core) -> Error {
        let why = "the program ended";
        let why = if self.host.get().is_none() { self.with_first(why) } else { why.to_string() };
        core.fail(Code::Other(NOT_CONNECTED), why, true)
    }

    fn host(&self) -> Result<&Host> {
        self.host.get().ok_or_else(|| Error::new(Code::Other(NOT_CONNECTED)).with_detail("the session is not open yet"))
    }

    /// Waits for a byte. False: none came in `limit`. A host that never stops
    /// to send does not keep a cancel away.
    fn some(&self, core: &Core, ctl: &Control, limit: Option<Duration>) -> Result<bool> {
        let until = limit.and_then(|limit| Instant::now().checked_add(limit));
        let mut flow = lock(&self.flow);
        loop {
            ctl.check()?;
            if flow.len > 0 {
                return Ok(true);
            }
            if flow.ended {
                drop(flow);
                return Err(self.ended(core));
            }
            if until.is_some_and(|until| Instant::now() >= until) {
                return Ok(false);
            }
            flow = wait(&self.moved, flow);
        }
    }

    /// Bytes that are there; 0: none is.
    fn pull(&self, buf: &mut [u8]) -> usize {
        let n = lock(&self.flow).take(buf);
        self.moved.notify_all();
        n
    }

    fn byte(&self, core: &Core, ctl: &Control) -> Result<u8> {
        self.some(core, ctl, None)?;
        let mut one = [0];
        self.pull(&mut one);
        Ok(one[0])
    }

    /// What comes before `sign`, `most` bytes of it at the most and whether
    /// there was more; the sign is taken too. On an error nothing is lost.
    fn upto(&self, core: &Core, sign: &[u8], most: usize, ctl: &Control) -> Result<(Vec<u8>, bool)> {
        let mut out: Vec<u8> = Vec::new();
        let mut kept: Option<Vec<u8>> = None;
        loop {
            if let Err(e) = self.some(core, ctl, None) {
                lock(&self.flow).unread(out);
                return Err(e);
            }
            let from = out.len().saturating_sub(sign.len() - 1);
            out.extend(lock(&self.flow).chunk());
            self.moved.notify_all();
            if let Some(i) = out[from..].windows(sign.len()).position(|w| w == sign) {
                lock(&self.flow).unread(out.split_off(from + i + sign.len()));
                out.truncate(from + i);
                if kept.is_none() && out.len() > most {
                    out.truncate(most);
                    kept = Some(std::mem::take(&mut out));
                }
                return Ok(match kept {
                    Some(kept) => (kept, true),
                    None => (out, false),
                });
            }
            if out.len() > most + sign.len() {
                kept.get_or_insert_with(|| out[..most].to_vec());
                let over = out.len() - sign.len();
                out.drain(..over);
            }
        }
    }

    /// The frame of the command with this mark (module text).
    fn frame(&self, core: &Core, mark: &str, most: usize, ctl: &Control) -> Result<Said> {
        let head = format!("\n{mark} ").into_bytes();
        let (out, over) = self.upto(core, &head, most, ctl)?;
        let (rest, _) = match self.upto(core, format!("\n{mark}\n").as_bytes(), WORDS, ctl) {
            Ok(rest) => rest,
            Err(e) => {
                lock(&self.flow).unread(head);
                return Err(e);
            }
        };
        let cut = rest.iter().position(|b| *b == b'\n').unwrap_or(rest.len());
        let code = std::str::from_utf8(&rest[..cut]).ok().and_then(|code| code.parse().ok());
        let Some(code) = code else {
            return Err(core.fail(Code::Other(PROTOCOL), "a command ended without an exit code", false));
        };
        Ok(Said { out, over, code, words: rest.get(cut + 1..).unwrap_or(&[]).to_vec() })
    }
}

fn shell_of(s: &Session) -> Result<&Arc<Shell>> {
    s.shell.as_ref().ok_or_else(|| Error::new(Code::Internal).with_detail("a session without a shell"))
}

fn write(s: &Session, bytes: &[u8]) -> Result<()> {
    let Err(e) = s.core.proc.write(bytes) else { return Ok(()) };
    // it has most likely ended, and its last words are on their way
    let shell = shell_of(s)?;
    let until = Instant::now() + Duration::from_secs(2);
    let mut flow = lock(&shell.flow);
    while !flow.ended && s.core.dead().is_none() && Instant::now() < until {
        // (a full buffer would hold them up; nobody reads it any more)
        *flow = Flow { ended: flow.ended, ..Flow::default() };
        shell.moved.notify_all();
        flow = wait(&shell.moved, flow);
    }
    let ended = flow.ended;
    drop(flow);
    Err(if ended { shell.ended(&s.core) } else { s.core.fail(Code::Other(NOT_CONNECTED), format!("the program takes no more input ({e})"), true) })
}

/// The right to talk to the shell. Dropping it gives it on.
struct Turn {
    s: Arc<Session>,
    shell: Arc<Shell>,
}

impl Drop for Turn {
    fn drop(&mut self) {
        let mut turns = lock(&self.shell.turns);
        (turns.busy, turns.down, turns.up) = (false, None, None);
        drop(turns);
        self.shell.free.notify_all();
    }
}

impl Turn {
    fn take(s: &Arc<Session>, ctl: &Control) -> Result<Turn> {
        let shell = shell_of(s)?.clone();
        let me = std::thread::current().id();
        let mut turns = lock(&shell.turns);
        while turns.busy {
            if let Some(dead) = s.core.dead() {
                return Err(Core::after(&dead));
            }
            ctl.check()?;
            if turns.up == Some(me) {
                return Err(Error::new(Code::Busy).with_detail("a file is on its way to this site, and it is the same thread that sends it"));
            }
            let mine = turns.down.as_ref().filter(|(who, _)| *who == me).and_then(|(_, down)| down.upgrade());
            if let Some(down) = mine {
                drop(turns);
                if let Ok(mut down) = down.try_lock() {
                    down.park(ctl)?;
                }
                turns = lock(&shell.turns);
                if !turns.busy {
                    break;
                }
            }
            turns = wait(&shell.free, turns);
        }
        turns.busy = true;
        let pending = turns.pending.clone();
        drop(turns);
        let turn = Turn { s: s.clone(), shell };
        if let Some(dead) = s.core.dead() {
            return Err(Core::after(&dead));
        }
        if let Some(mark) = pending {
            turn.shell.frame(&s.core, &mark, 0, ctl)?;
            turn.owes(None);
        }
        Ok(turn)
    }

    /// The mark that is still to come, whoever reads it.
    fn owes(&self, mark: Option<&Mark>) {
        lock(&self.shell.turns).pending = mark.map(|mark| mark.0.clone());
    }

    /// The frame that is owed.
    fn frame(&self, mark: &Mark, most: usize, ctl: &Control) -> Result<Said> {
        let said = self.shell.frame(&self.s.core, &mark.0, most, ctl)?;
        self.owes(None);
        Ok(said)
    }

    /// Sends a line that puts `script` into a frame.
    fn send(&self, script: &[u8]) -> Result<Mark> {
        let mark = Mark::new()?;
        let halves = mark.halves();
        let mut line = b"e=$( { ".to_vec();
        line.extend_from_slice(script);
        line.extend_from_slice(format!("; }} 2>&1 >&3 </dev/null ); printf '\\n%s%s %s\\n%s\\n%s%s\\n' {halves} \"$?\" \"$e\" {halves}\n").as_bytes());
        self.owes(Some(&mark));
        write(&self.s, &line)?;
        Ok(mark)
    }
}

/// Runs one command to its end.
fn run(s: &Arc<Session>, script: &[u8], most: usize, ctl: &Control) -> Result<Said> {
    ctl.check()?;
    let turn = Turn::take(s, ctl)?;
    let mark = turn.send(script)?;
    turn.frame(&mark, most, ctl)
}

/// `text` with the words `paths`, quoted, in the places of `@0`, `@1`, ...
fn script(text: &str, paths: &[&[u8]]) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() + 64);
    let mut parts = text.split('@');
    out.extend_from_slice(parts.next().unwrap_or("").as_bytes());
    for part in parts {
        let which = part.as_bytes().first().map_or(usize::MAX, |c| usize::from(c.wrapping_sub(b'0')));
        let path = paths.get(which).ok_or_else(|| Error::new(Code::Internal).with_detail("a command without its word"))?;
        out.extend(quote(path)?);
        out.extend_from_slice(&part.as_bytes()[1..]);
    }
    Ok(out)
}

/// The error a command says with its exit code and its words. The locale is
/// C, so the words of the system are those of `strerror`; they stand at the
/// end of a line, behind the name.
fn refused(code: i32, words: &[u8]) -> Error {
    let said: String = clean(words).trim().chars().take(300).collect();
    let own = match code {
        NOT_A_FOLDER => Some(Code::NotADirectory),
        EXISTS => Some(Code::Exists),
        NO_LINK => Some(Code::InvalidArgument),
        NO_FILE => Some(Code::Unsupported),
        NO_RIGHT => Some(Code::Permission),
        _ => None,
    };
    let known = || {
        const ENDS: [(&str, Code); 15] = [
            ("no such file or directory", Code::NotFound),
            ("directory nonexistent", Code::NotFound),
            ("permission denied", Code::Permission),
            ("operation not permitted", Code::Permission),
            ("file exists", Code::Exists),
            ("not a directory", Code::NotADirectory),
            ("is a directory", Code::IsADirectory),
            ("directory not empty", Code::NotEmpty),
            ("no space left on device", Code::NoSpace),
            ("disk quota exceeded", Code::NoSpace),
            ("read-only file system", Code::ReadOnly),
            ("too many levels of symbolic links", Code::Loop),
            ("resource busy", Code::Busy),
            ("file name too long", Code::InvalidName),
            ("cross-device link", Code::CrossDevice),
        ];
        said.lines().find_map(|line| {
            let line = line.trim_end_matches(['.', '\'', ' ']).to_ascii_lowercase();
            ENDS.iter().find(|(end, _)| line.ends_with(end)).map(|(_, code)| *code)
        })
    };
    let kind = own.or_else(known).unwrap_or(if code == 127 { Code::Unsupported } else { Code::Io });
    let e = Error::new(kind);
    match (said.is_empty(), kind) {
        (false, _) => e.with_detail(said),
        (true, Code::Io) => e.with_detail(format!("the command of the host ended with {code}")),
        _ => e,
    }
}

// ---------------------------------------------------------------------------
// the start
// ---------------------------------------------------------------------------

const NAMES: &str = "cat cd chmod chown date getent head id jobs kill ln ls mkdir mv printf pwd readlink rm rmdir scp sleep tail touch umask wait wc";

/// The names of the users, of the groups, and the account that is logged in
/// (module text). The second part of each ends a command that does not end;
/// it holds no pipe open that anybody waits for.
const USERS: &str = "{ getent passwd & p=$!; { sleep 5; kill -9 $p; } >/dev/null 3>&- & w=$!; wait $p; kill $w; } 2>/dev/null | head -c 1048577";
const GROUPS: &str = "{ getent group & p=$!; { sleep 5; kill -9 $p; } >/dev/null 3>&- & w=$!; wait $p; kill $w; } 2>/dev/null | head -c 1048577";
const ACCOUNT: &str = "{ id & p=$!; { sleep 5; kill -9 $p; } >/dev/null 3>&- & w=$!; wait $p; kill $w; } 2>/dev/null | head -c 1048577";
/// The files, for a host whose commands say nothing.
const FILES: [&str; 2] = ["[ -f /etc/passwd ] && head -c 1048577 /etc/passwd", "[ -f /etc/group ] && head -c 1048577 /etc/group"];

/// What the host says of its accounts. A failure is what is not there. False:
/// the shell worked for somebody else until the time was over, and what was
/// asked, if anything, is not all of it.
pub(crate) fn people_of(s: &Arc<Session>, ctl: &Control) -> (people::Said, bool) {
    // (each has its own turn, so nobody waits for more than one of them)
    let asked = |line: &str| -> Option<Option<Vec<u8>>> {
        if ctl.check().is_err() {
            return Some(None);
        }
        let turn = match Turn::take(s, ctl) {
            Ok(turn) => turn,
            Err(e) if e.code == Code::TimedOut && s.core.dead().is_none() => return None,
            Err(_) => return Some(None),
        };
        let said = turn.send(line.as_bytes()).and_then(|mark| turn.frame(&mark, people::FILE_MOST + 1, ctl));
        Some(said.ok().map(|said| said.out).filter(|out| !out.is_empty()))
    };
    let told = |line: &str| -> Option<Option<Vec<u8>>> {
        let Some(mut out) = asked(line)? else { return Some(None) };
        // (a command that was ended may have stopped in a line)
        out.truncate(out.iter().rposition(|b| *b == b'\n').map_or(0, |at| at + 1));
        Some(Some(out).filter(|out| !out.is_empty()))
    };
    let names = |line: &str, file: &str| -> Option<Option<Vec<u8>>> {
        match told(line)? {
            None => asked(file),
            some => Some(some),
        }
    };
    let mut said = people::Said::default();
    let mut all = || -> Option<()> {
        said.users = names(USERS, FILES[0])?;
        said.groups = names(GROUPS, FILES[1])?;
        said.id = told(ACCOUNT)?;
        Some(())
    };
    let all = all().is_some();
    (said, all)
}

/// Does the shell of `s` work for somebody?
pub(crate) fn is_busy(s: &Session) -> bool {
    s.shell.as_ref().is_some_and(|shell| shell.turns.try_lock().map_or(true, |turns| turns.busy))
}

/// The first word of the shell and its setup; the answer is what is left of
/// `limit`.
pub(crate) fn enter(s: &Arc<Session>, limit: Duration) -> Result<Control> {
    let shell = shell_of(s)?;
    let core = &s.core;
    let first = Mark::new()?;
    let halves = first.halves();
    write(s, format!("printf '\\n%s%s %s\\n\\n%s%s\\n' {halves} 0 {halves}\n").as_bytes())?;
    core.hello(limit)?;
    let ctl = Control::with_timeout(limit);
    if shell.frame(core, &first.0, OUTPUT, &ctl).map_err(|e| late(s, shell, e))?.over {
        return Err(core.fail(Code::Other(PROTOCOL), shell.with_first("the host does not stop to talk"), false));
    }
    write(s, setup().as_bytes())?;
    Ok(ctl)
}

/// The line that makes the shell ready.
fn setup() -> String {
    format!(
        "LC_ALL=C; LANG=C; TZ=UTC0; export LC_ALL LANG TZ; \
         unset LS_COLORS LS_OPTIONS TIME_STYLE QUOTING_STYLE BLOCK_SIZE LS_BLOCK_SIZE BLOCKSIZE CLICOLOR_FORCE COLUMNS CDPATH GLOBIGNORE BASH_ENV IFS; \
         unalias -a 2>/dev/null; unset -f {NAMES} 2>/dev/null; set +f; connav_home=$(pwd -P 2>/dev/null); cd /; exec 3>&1\n"
    )
}

/// An answer that is late, or a shell that is none: what it wrote says more.
fn late(s: &Session, shell: &Shell, e: Error) -> Error {
    if e.code == Code::TimedOut { s.core.fail(e.code, shell.with_first("no answer of a shell in time"), false) } else { e }
}

/// Opens the session (module text, "The start").
pub(crate) fn greet(s: &Arc<Session>, options: &OpenOptions) -> Result<Opened> {
    let ctl = enter(s, options.timeout)?;
    let shell = shell_of(s)?;
    let core = &s.core;
    let probe = "printf '%s\\0' connav \"$connav_home\" \"$(umask)\" \"$(date '+%Y-%m-%d %H:%M:%S')\" \"$(command -v scp)\" \
                 \"$(printf abcdef | tail -c +3 | head -c 2)\" \"$(head -c 3 /dev/zero | wc -c)\" \
                 \"$(ls -lnd --full-time /)\" \"$(ls -lndT /)\" \"$(ls -lnd /)\"";
    let said = run(s, probe.as_bytes(), OUTPUT, &ctl).map_err(|e| late(s, shell, e))?;
    let fields: Vec<&[u8]> = said.out.split(|b| *b == 0).collect();
    // (behind the last NUL is one more field, which is empty)
    if fields.len() != 11 || fields[0] != b"connav" || !fields[10].is_empty() {
        let came: String = clean(&said.out).trim().chars().take(200).collect();
        let why = format!("the shell of the host puts other words between the answers (an echo, a prompt, a start file), or it is no shell of Unix. What came: {came}");
        return Err(core.fail(Code::Other(PROTOCOL), why, false));
    }
    let word = |i: usize| std::str::from_utf8(fields[i]).unwrap_or("").trim();
    if word(4).is_empty() {
        return Err(core.fail(Code::Unsupported, "the host has no scp program", false));
    }
    let clock = of_clock(word(3)).unwrap_or(0);
    let forms = [(Times::Full, " --full-time", 7), (Times::Bsd, "T", 8), (Times::Plain, "", 9)];
    let form = forms.into_iter().find(|(times, _, i)| {
        let row = fields[*i].split(|b| *b == b'\n').next().unwrap_or(&[]);
        row_of(row, *times, clock).is_some_and(|(facts, name)| facts.is_dir() && name == b"/")
    });
    let Some((times, full, _)) = form else {
        let came: String = clean(fields[9]).trim().chars().take(200).collect();
        return Err(core.fail(Code::Unsupported, format!("the listing of the host has a form that is not known: {came}"), false));
    };
    let parts = word(5) == "cd" && word(6) == "3";
    let umask = u32::from_str_radix(word(2), 8).unwrap_or(0o022) & 0o777;
    let _ = shell.host.set(Host { times, full, umask, parts, clock, read: Instant::now() });
    let home = fields[1].to_vec();
    let start = options.folder().map(|folder| {
        let folder = if folder.starts_with(b"/") { folder } else { [&home[..], b"/", &folder].concat() };
        let mut real = run(s, &script("cd @0 && pwd -P", &[&folder])?, OUTPUT, &ctl)?.fine()?;
        real.pop();
        Ok(Some(real).filter(|real| real.starts_with(b"/")))
    });
    let has = |what: &str, how: &str| (what.to_string(), how.to_string());
    let facts = vec![
        has("times", match times { Times::Full | Times::Bsd => "seconds", Times::Plain => "minutes" }),
        has("parts", if parts { "yes" } else { "no" }),
    ];
    s.open_at(options, facts, (false, false), &home, start)
}

// ---------------------------------------------------------------------------
// rows of `ls -ln`
// ---------------------------------------------------------------------------

/// How the `ls` of the host writes times.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Times {
    /// `2026-12-30 02:20:38.123456789 +0000` (GNU, busybox: `--full-time`).
    Full,
    /// `Dec 30 02:20:38 2026` (BSD: `-T`).
    Bsd,
    /// `Dec 30 02:20`, or `Dec 30  2025` (POSIX, `ls`, "-l").
    Plain,
}

/// What a row says of an entry.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct Facts {
    mode: u32,
    nlink: Option<u64>,
    owner: Option<(u32, u32)>,
    size: Option<u64>,
    mtime_ns: Option<i128>,
    /// `+` behind the mode: it has an access list, which is not shown.
    list: bool,
}

impl Facts {
    fn is(&self, kind: u32) -> bool {
        self.mode & S_IFMT == kind
    }

    fn is_dir(&self) -> bool {
        self.is(S_IFDIR)
    }

    fn is_link(&self) -> bool {
        self.is(S_IFLNK)
    }

    fn is_file(&self) -> bool {
        self.is(S_IFREG)
    }

    fn stat(&self) -> Stat {
        Stat {
            size: self.size,
            mtime_ns: self.mtime_ns,
            mode: Some(self.mode),
            uid: self.owner.map(|o| o.0),
            gid: self.owner.map(|o| o.1),
            nlink: self.nlink,
            ..Stat::default()
        }
    }
}

/// The next word of a row, and what follows its last letter.
fn word<'a>(rest: &mut &'a [u8]) -> Option<&'a str> {
    let from = rest.iter().position(|b| *b != b' ')?;
    let row = &rest[from..];
    let end = row.iter().position(|b| *b == b' ').unwrap_or(row.len());
    *rest = &row[end..];
    std::str::from_utf8(&row[..end]).ok()
}

/// The mode of `drwxr-sr-t`, and whether an access list goes with it.
pub(crate) fn mode_of(said: &str) -> Option<(u32, bool)> {
    let b = said.as_bytes();
    if b.len() < 10 || b.len() > 12 {
        return None;
    }
    let kind = match b[0] {
        b'-' => S_IFREG,
        b'd' => S_IFDIR,
        b'l' => S_IFLNK,
        b'c' => 0o020_000,
        b'b' => 0o060_000,
        b'p' => 0o010_000,
        b's' => 0o140_000,
        _ => return None,
    };
    let mut mode = kind;
    for (i, c) in b[1..10].iter().enumerate() {
        let bit = 1 << (8 - i);
        let extra = [0o4000, 0o2000, 0o1000][i / 3];
        mode |= match (i % 3, c) {
            (_, b'-') => 0,
            (0, b'r') | (1, b'w') | (2, b'x') => bit,
            (2, b's') if i < 8 => bit | extra,
            (2, b'S') if i < 8 => extra,
            (2, b't') if i == 8 => bit | extra,
            (2, b'T') if i == 8 => extra,
            _ => return None,
        };
    }
    Some((mode, b[10..].contains(&b'+')))
}

pub(crate) fn number<T: std::str::FromStr>(said: &str) -> Option<T> {
    said.bytes().all(|c| c.is_ascii_digit()).then(|| said.parse().ok()).flatten()
}

pub(crate) fn moment(y: i64, m: i64, d: i64, clock: &str) -> Option<i64> {
    let mut parts = clock.split(':').map(number::<i64>);
    let (h, mi, s) = (parts.next()??, parts.next()??, parts.next().unwrap_or(Some(0))?);
    let real = (1..=9999).contains(&y) && (1..=12).contains(&m) && (1..=31).contains(&d) && h < 24 && mi < 60 && s <= 60 && parts.next().is_none();
    real.then(|| days(y, m, d) * 86_400 + h * 3600 + mi * 60 + s)
}

/// `2026-12-30 02:20:38`, the clock of the host.
fn of_clock(said: &str) -> Option<i64> {
    let (day, clock) = said.split_once(' ')?;
    let mut day = day.split('-').map(number::<i64>);
    moment(day.next()??, day.next()??, day.next()??, clock)
}

pub(crate) fn month(said: &str) -> Option<i64> {
    const MONTHS: &str = "JanFebMarAprMayJunJulAugSepOctNovDec";
    (said.len() == 3).then(|| MONTHS.find(said)).flatten().filter(|at| at % 3 == 0).map(|at| at as i64 / 3 + 1)
}

/// The facts of a row of `ls -ln` and what stands behind its time: the name,
/// and of a link its text. None: it is no such row. `now`: the clock of the
/// host, for a time without a year.
fn row_of(row: &[u8], times: Times, now: i64) -> Option<(Facts, &[u8])> {
    let rest = &mut &row[..];
    let (mode, list) = mode_of(word(rest)?)?;
    let nlink = number(word(rest)?)?;
    let (uid, gid) = (word(rest)?, word(rest)?);
    if !uid.bytes().chain(gid.bytes()).all(|c| c.is_ascii_digit() || c == b'-') {
        return None;
    }
    // of a device the two numbers of it: "8, 1", or "8,1"
    let mut size = word(rest)?;
    let device = matches!(mode & S_IFMT, 0o020_000 | 0o060_000);
    if device && size.ends_with(',') {
        size = word(rest)?;
    }
    let size = if device { None } else { Some(number::<u64>(size)?) };
    let ns = match times {
        Times::Full => {
            let mut day = word(rest)?.split('-').map(number::<i64>);
            let (y, m, d) = (day.next()??, day.next()??, day.next()??);
            let clock = word(rest)?;
            let (clock, part) = clock.split_once('.').unwrap_or((clock, "0"));
            let zone = word(rest)?;
            let sign = match zone.as_bytes().first()? {
                b'+' => 1,
                b'-' => -1,
                _ => return None,
            };
            let zone = number::<i64>(&zone[1..])?;
            let part = if part.len() > 9 { return None } else { number::<i128>(part)? * 10i128.pow(9 - part.len() as u32) };
            i128::from(moment(y, m, d, clock)? - sign * (zone / 100 * 3600 + zone % 100 * 60)) * SECOND + part
        }
        Times::Bsd => {
            let (m, d, clock, y) = (month(word(rest)?)?, number(word(rest)?)?, word(rest)?, number(word(rest)?)?);
            i128::from(moment(y, m, d, clock)?) * SECOND
        }
        Times::Plain => {
            let (m, d, last) = (month(word(rest)?)?, number(word(rest)?)?, word(rest)?);
            let at = if last.contains(':') {
                let this = year_of(now);
                // (a clock that is a little behind is no reason for last year)
                let at = moment(this, m, d, last)?;
                if at > now + 86_400 { moment(this - 1, m, d, last)? } else { at }
            } else {
                moment(number(last)?, m, d, "0:0")?
            };
            i128::from(at) * SECOND
        }
    };
    let name = rest.strip_prefix(b" ").filter(|name| !name.is_empty())?;
    let owner = number(uid).zip(number(gid));
    Some((Facts { mode, nlink: Some(nlink), owner, size, mtime_ns: Some(ns), list }, name))
}

/// The day of a moment: year, month, day.
pub(crate) fn civil(seconds: i64) -> (i64, i64, i64) {
    // years that begin in March, as in `days`
    let z = seconds.div_euclid(86_400) + 719_468;
    let era = z.div_euclid(146_097);
    let day = z.rem_euclid(146_097);
    let year = (day - day / 1460 + day / 36_524 - day / 146_096) / 365;
    let in_year = day - (365 * year + year / 4 - year / 100);
    let m = (5 * in_year + 2) / 153;
    let d = in_year - (153 * m + 2) / 5 + 1;
    let m = if m < 10 { m + 3 } else { m - 9 };
    (year + era * 400 + i64::from(m <= 2), m, d)
}

fn year_of(seconds: i64) -> i64 {
    civil(seconds).0
}

/// A time for `touch -t`: `CCYYMMDDhhmm.SS`, in UTC like the shell.
fn stamp(ns: i128) -> Result<String> {
    let bad = || Error::new(Code::InvalidArgument).with_detail("a time the commands of the host have no form for");
    let at = i64::try_from(ns.div_euclid(SECOND)).ok().filter(|at| (0..253_402_300_800).contains(at)).ok_or_else(bad)?;
    let (y, m, d) = civil(at);
    let s = at.rem_euclid(86_400);
    Ok(format!("{y:04}{m:02}{d:02}{:02}{:02}.{:02}", s / 3600, s / 60 % 60, s % 60))
}

/// The entry `name`. `leads`: `d`, `f` or `b` for a link to a folder, to
/// anything else, to nothing; `-` for what is no link.
fn entry_of(name: &[u8], leads: u8, facts: Option<&Facts>) -> Entry {
    let mut flags = match leads {
        b'd' => LINK | DIR,
        b'f' => LINK,
        b'b' => LINK | BROKEN,
        _ => 0,
    };
    if name.starts_with(b".") {
        flags |= HIDDEN;
    }
    if let Some(facts) = facts.filter(|_| leads == b'-') {
        if facts.is_dir() {
            flags |= DIR;
        } else {
            flags |= if facts.is_file() { 0 } else { SPECIAL };
            flags |= if facts.mode & 0o111 != 0 { EXEC } else { 0 };
        }
    }
    Entry { name: Text::from_bytes(name), flags, stat: facts.map(Facts::stat) }
}

/// `entry`, whose owner and group are numbers of the host of `s`.
fn with_people(s: &Session, mut entry: Entry) -> Entry {
    if let Some(stat) = &mut entry.stat {
        stat.people = Some(s.core.people.clone());
    }
    entry
}

/// The entries of a listing, names that can be none, and whether `ls` had the
/// folder itself in its rows.
type Listed = (Vec<Entry>, Vec<Vec<u8>>, bool);

/// What a listing says (module text). None: it has another form.
fn entries_of(out: &[u8], times: Times, now: i64, ctl: &Control) -> Result<Option<Listed>> {
    let mut names: Vec<(u8, &[u8])> = Vec::new();
    let mut odd = Vec::new();
    let mut rest = out;
    loop {
        let Some(end) = rest.iter().position(|b| *b == 0) else { return Ok(None) };
        let item = &rest[..end];
        rest = &rest[end + 1..];
        let Some((leads, name)) = item.split_first() else { break };
        if !b"-dfb".contains(leads) || name.len() > MAX_NAME {
            return Ok(None);
        }
        if names.len() + odd.len() == NAMES_MOST {
            return Err(Error::new(Code::Limit).with_detail(format!("the folder has more than {NAMES_MOST} entries")));
        }
        match name {
            b"." | b".." => {}
            name if name.is_empty() || name.contains(&b'/') => odd.push(name.to_vec()),
            name => names.push((*leads, name)),
        }
    }
    let at: HashMap<&[u8], usize> = names.iter().enumerate().map(|(i, (_, name))| (*name, i)).collect();
    let mut facts: Vec<(u32, Option<Facts>)> = vec![(0, None); names.len()];
    // the lengths of the names of links: a row is cut nowhere else, so never
    // behind `MAX_NAME`
    let long: HashSet<usize> = names.iter().filter(|(leads, _)| *leads != b'-').map(|(_, name)| name.len()).collect();
    let mut own = false;
    for row in rest.split(|b| *b == b'\n') {
        ctl.check()?;
        if row.len() > ROW {
            continue;
        }
        let Some((found, name)) = row_of(row, times, now) else { continue };
        own |= name == b"." && found.is_dir();
        let link = found.is_link();
        let which = |name: &[u8]| at.get(name).copied().filter(|i| (names[*i].0 != b'-') == link);
        let hit = if link {
            // every way to cut the row, and the row without a text
            let cuts = name.windows(4).enumerate().filter(|(_, w)| *w == b" -> ").map(|(i, _)| i);
            let mut hits = cuts.chain([name.len()]).filter(|i| long.contains(i)).filter_map(|i| which(&name[..i]));
            hits.next().filter(|_| hits.next().is_none())
        } else {
            which(name)
        };
        if let Some(i) = hit {
            facts[i].0 += 1;
            facts[i].1 = Some(found);
        }
    }
    let mut out = Vec::with_capacity(names.len());
    for (i, (leads, name)) in names.iter().enumerate() {
        // `*` that fits nothing is itself; a name that comes twice is one
        if at[name] != i || *name == b"*" && facts[i].0 == 0 {
            continue;
        }
        let exact = facts[i].0 == 1 && !name.iter().any(|b| matches!(b, b'\n' | b'\r'));
        out.push(entry_of(name, *leads, facts[i].1.as_ref().filter(|_| exact)));
    }
    Ok(Some((out, odd, own)))
}

// ---------------------------------------------------------------------------
// looking
// ---------------------------------------------------------------------------

fn now(host: &Host) -> i64 {
    host.clock.saturating_add(i64::try_from(host.read.elapsed().as_secs()).unwrap_or(0))
}

/// `d`, `f`, `b` or `-` for the path `$1` (`entry_of`), in `k`.
fn kind(of: &str) -> String {
    format!("if [ -L {of} ]; then if [ -d {of} ]; then k=d; elif [ -e {of} ]; then k=f; else k=b; fi; else k=-; fi")
}

/// The one row for `path` in what `ls -d` gave.
fn row_for(out: &[u8], path: &[u8], host: &Host) -> Option<Facts> {
    let out = out.strip_suffix(b"\n").unwrap_or(out);
    let (facts, name) = row_of(out, host.times, now(host))?;
    let rest = name.strip_prefix(path)?;
    (rest.is_empty() || facts.is_link() && rest.starts_with(b" -> ")).then_some(facts)
}

/// The entry itself, and what `kind` says of it.
fn look(s: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<(u8, Facts)> {
    let host = shell_of(s)?.host()?;
    let text = format!("{}; printf '%s' \"$k\"; ls -lnd{} @0", kind("@0"), host.full);
    let out = run(s, &script(&text, &[path])?, OUTPUT, ctl)?.fine()?;
    let found = out.split_first().and_then(|(leads, row)| Some((*leads, row_for(row, path, host)?)));
    match found {
        Some((leads, facts)) if (leads != b'-') == facts.is_link() => Ok((leads, facts)),
        _ => Err(no_row(&out)),
    }
}

/// What the path leads to.
fn look_through(s: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Facts> {
    let host = shell_of(s)?.host()?;
    let out = run(s, &script(&format!("ls -lndL{} @0", host.full), &[path])?, OUTPUT, ctl)?.fine()?;
    // (some show a link that leads nowhere as itself)
    match row_for(&out, path, host) {
        Some(facts) if facts.is_link() => Err(Error::new(Code::NotFound)),
        Some(facts) => Ok(facts),
        None => Err(no_row(&out)),
    }
}

fn no_row(out: &[u8]) -> Error {
    Error::new(Code::Io).with_detail(format!("the host lists the entry in a form that is not read: {}", shown(out)))
}

/// `look`, with None where nothing has the name.
fn look_for(s: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Option<Facts>> {
    match look(s, path, ctl) {
        Ok((_, facts)) => Ok(Some(facts)),
        Err(e) if e.code == Code::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn read_link(s: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Vec<u8>> {
    let text = format!("[ -L @0 ] || {{ ls -lnd @0 >/dev/null || exit 1; exit {NO_LINK}; }}; readlink @0");
    let mut out = run(s, &script(&text, &[path])?, OUTPUT, ctl)?.fine()?;
    // (its line end; one that is a part of the text stays)
    match out.pop() {
        Some(b'\n') if !out.is_empty() => Ok(out),
        _ => Err(Error::new(Code::Io).with_detail("the host does not say what the link holds")),
    }
}

/// Runs a command that says nothing when it did its work.
fn act(s: &Arc<Session>, text: &str, paths: &[&[u8]], ctl: &Control) -> Result<()> {
    run(s, &script(text, paths)?, OUTPUT, ctl)?.fine().map(drop)
}

// ---------------------------------------------------------------------------
// a file that comes
// ---------------------------------------------------------------------------

/// A file without a name in the folder for temporary files, for this process
/// alone. It is gone when it is closed.
pub(crate) fn private_file() -> Result<File> {
    let path = std::env::temp_dir().join(beside(&Text::from("connav"), ".copy").to_os()?);
    let mut options = std::fs::OpenOptions::new();
    options.read(true).write(true).create_new(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // FILE_FLAG_DELETE_ON_CLOSE; nobody else opens it meanwhile
        options.custom_flags(0x0400_0000).share_mode(0);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let file = options.open(&path).map_err(|e| Error::from_io(&e, &Text::from_os(path.as_os_str())))?;
    #[cfg(unix)]
    std::fs::remove_file(&path).map_err(|e| Error::from_io(&e, &Text::from_os(path.as_os_str())))?;
    Ok(file)
}

/// Has the folder for temporary files room for a private copy of `bytes`?
pub(crate) fn room_for(bytes: u64) -> Result<()> {
    #[cfg(windows)]
    use crate::sys::windows::disk_space;
    #[cfg(unix)]
    use crate::sys::unix::disk_space;
    // (where the system does not say, the writes will)
    let Ok((_, free)) = disk_space(&std::env::temp_dir()) else { return Ok(()) };
    if bytes.checked_add(MARGIN).is_some_and(|all| all <= free) {
        return Ok(());
    }
    let why = format!("a private copy of the file needs {bytes} bytes in the folder for temporary files of this computer, and {free} are free there");
    Err(Error::new(Code::NoSpace).with_detail(why))
}

pub(crate) fn copy_error(e: std::io::Error) -> Error {
    Error::from_io_bare(&e).with_detail("the private copy of the file")
}

/// Waits for the first byte that answers the line of an scp that is given up
/// (module text). False: none came, and the session has ended.
fn answered(s: &Session) -> bool {
    let first = shell_of(s).and_then(|shell| shell.some(&s.core, &Control::with_timeout(PATIENCE), None));
    if first.is_err() {
        s.core.fail(Code::Other(NOT_CONNECTED), "a copy was given up before the host had answered it, and no answer came: the session had to end", false);
    }
    first.is_ok()
}

/// `scp -f` of one file (module text).
struct Down {
    s: Arc<Session>,
    /// While the host sends.
    turn: Option<Turn>,
    /// A byte of the host came.
    heard: bool,
    size: u64,
    /// Where the next byte of the host belongs.
    at: u64,
    /// The bytes from the first number on, once they were fetched.
    copy: Option<(u64, File)>,
    /// What would say that its scp is gone, for each time that was asked, and
    /// the last bytes that came since the first of them.
    asked: Vec<Vec<u8>>,
    tail: Vec<u8>,
}

impl Down {
    fn start(s: &Arc<Session>, path: &[u8], size: u64, ctl: &Control) -> Result<Down> {
        // `jobs` makes some shells notice that a child has ended
        let line = script(
            "printf '\\000\\000\\000' | scp -f @0 >&3 2>/dev/null & p=$!; \
             while read -r x a b; do case $x in \
             look) jobs >/dev/null 2>&1; kill -0 $p 2>/dev/null || printf '\\n%s%s\\n' \"$a\" \"$b\"; continue;; \
             stop) kill $p 2>/dev/null;; esac; break; done; \
             wait $p 2>/dev/null; r=$?; printf '\\n%s%s %s\\n\\n%s%s\\n' \"$a\" \"$b\" \"$r\" \"$a\" \"$b\"\n",
            &[path],
        )?;
        ctl.check()?;
        let turn = Turn::take(s, ctl)?;
        let mut down = Down { s: s.clone(), turn: Some(turn), heard: false, size, at: 0, copy: None, asked: Vec::new(), tail: Vec::new() };
        write(s, &line)?;
        let mut first = [0];
        down.receive(&mut first, ctl)?;
        match first[0] {
            b'C' => {}
            1 | 2 => return Err(down.said(ctl)),
            b'D' | b'E' => return Err(down.broken("a folder where a file was asked for")),
            b'T' => return Err(down.broken("times nobody asked for")),
            other => return Err(down.broken(&format!("the byte {other:#x} where a record was due"))),
        }
        let record = down.line(ctl)?;
        let (mode, rest) = record.split_at(record.len().min(4));
        let cut = rest.iter().skip(1).position(|b| *b == b' ').map(|i| i + 1);
        let fine = mode.len() == 4 && mode.iter().all(|c| (b'0'..=b'7').contains(c)) && rest.first() == Some(&b' ');
        let (Some(cut), true) = (cut, fine) else {
            return Err(down.broken(&format!("a record of another form: {}", shown(&record))));
        };
        let said = std::str::from_utf8(&rest[1..cut]).ok().filter(|n| !n.is_empty()).and_then(number::<u64>);
        let Some(said) = said else {
            return Err(down.broken(&format!("a record without a size: {}", shown(&record))));
        };
        let name = &rest[cut + 1..];
        if name != last_name(path) {
            return Err(down.broken(&format!("the host sends the file {} where {} was asked for", shown(name), shown(last_name(path)))));
        }
        if said != size {
            // (dropping it stops the scp there)
            return Err(changed("the file is not as long as it was a moment ago"));
        }
        Ok(down)
    }

    /// The host sent what scp does not send: the session ends.
    fn broken(&mut self, why: &str) -> Error {
        self.turn = None;
        self.s.core.fail(Code::Other(PROTOCOL), why, false)
    }

    /// Bytes of the host, at least one.
    fn receive(&mut self, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        let shell = shell_of(&self.s)?.clone();
        loop {
            if shell.some(&self.s.core, ctl, Some(shell.stall))? {
                let n = shell.pull(buf);
                self.heard = true;
                if !self.asked.is_empty() {
                    self.tail.extend_from_slice(&buf[..n]);
                    let over = self.tail.len().saturating_sub(64);
                    self.tail.drain(..over);
                    if self.asked.iter().any(|end| self.tail.ends_with(end)) {
                        self.stop();
                        return Err(Error::new(Code::Io).with_detail("the scp program of the host ended before the file did"));
                    }
                }
                return Ok(n);
            }
            let mark = Mark::new()?;
            write(&self.s, format!("look {}\n", mark.halves()).as_bytes())?;
            self.asked.push(format!("\n{}\n", mark.0).into_bytes());
        }
    }

    /// The rest of a line, without its end.
    fn line(&mut self, ctl: &Control) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        let mut one = [0];
        loop {
            self.receive(&mut one, ctl)?;
            if one[0] == b'\n' {
                return Ok(out);
            }
            out.push(one[0]);
            if out.len() > MAX_NAME + 64 {
                return Err(self.broken("a line of scp without an end"));
            }
        }
    }

    /// The error scp says after a byte 1 or 2.
    fn said(&mut self, ctl: &Control) -> Error {
        match self.line(ctl).and_then(|words| self.close(ctl).map(|_| words)) {
            Ok(words) => refused(1, &words),
            Err(e) => e,
        }
    }

    /// The end of the command: its exit code.
    fn close(&mut self, ctl: &Control) -> Result<i32> {
        let Some(turn) = self.turn.take() else { return Ok(0) };
        let mark = Mark::new()?;
        turn.owes(Some(&mark));
        write(&self.s, format!("done {}\n", mark.halves()).as_bytes())?;
        let said = turn.frame(&mark, WORDS, ctl)?;
        let mut more = &said.out[..];
        for gone in &self.asked {
            more = more.strip_prefix(&gone[..]).unwrap_or(more);
        }
        if said.over || !more.is_empty() {
            return Err(self.s.core.fail(Code::Other(PROTOCOL), "the host sent more than the file", false));
        }
        Ok(said.code)
    }

    /// After the last byte: the host says whether it could read them all.
    fn end(&mut self, ctl: &Control) -> Result<()> {
        let mut last = [0];
        self.receive(&mut last, ctl)?;
        match last[0] {
            0 => match self.close(ctl)? {
                0 => Ok(()),
                code => Err(refused(code, b"")),
            },
            1 | 2 => Err(self.said(ctl)),
            _ => Err(self.broken("the host sent more than the size it named")),
        }
    }

    /// The next bytes. The last ones are given only when the end is right.
    fn next(&mut self, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        let most = usize::try_from(self.size - self.at).unwrap_or(usize::MAX).min(buf.len());
        let n = self.receive(&mut buf[..most], ctl)?;
        self.at += n as u64;
        if self.at == self.size {
            self.end(ctl)?;
        }
        Ok(n)
    }

    /// Can it give the bytes from `offset` on?
    fn has(&self, offset: u64) -> bool {
        match &self.copy {
            Some((from, _)) => offset >= *from,
            None => self.turn.is_some() && offset >= self.at,
        }
    }

    fn read(&mut self, offset: u64, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        if let Some((from, file)) = &mut self.copy {
            file.seek(SeekFrom::Start(offset - *from)).map_err(copy_error)?;
            let mut n = 0;
            while n < buf.len() {
                match file.read(&mut buf[n..]).map_err(copy_error)? {
                    0 => break,
                    some => n += some,
                }
            }
            return Ok(n);
        }
        let mut over = vec![0u8; PIECE];
        while self.at < offset {
            let most = usize::try_from(offset - self.at).unwrap_or(PIECE).min(PIECE);
            self.next(&mut over[..most], ctl)?;
        }
        let mut n = 0;
        while n < buf.len() && self.at < self.size {
            n += self.next(&mut buf[n..], ctl)?;
        }
        Ok(n)
    }

    /// Fetches what is left into a private file and gives the turn on.
    fn park(&mut self, ctl: &Control) -> Result<()> {
        if self.turn.is_none() {
            return Ok(());
        }
        let done = (|| {
            room_for(self.size - self.at)?;
            let mut file = private_file()?;
            let from = self.at;
            let mut buf = vec![0u8; PIECE];
            while self.at < self.size {
                let n = self.next(&mut buf, ctl)?;
                file.write_all(&buf[..n]).map_err(copy_error)?;
            }
            Ok((from, file))
        })();
        match done {
            Ok(copy) => {
                self.copy = Some(copy);
                Ok(())
            }
            Err(e) => {
                self.stop();
                Err(e)
            }
        }
    }

    /// Ends an scp that still sends. Who has the next turn reads its end.
    fn stop(&mut self) {
        let Some(turn) = self.turn.take() else { return };
        if self.s.core.dead().is_some() || !self.heard && !answered(&self.s) {
            return;
        }
        if let Ok(mark) = Mark::new() {
            turn.owes(Some(&mark));
            let _ = write(&self.s, format!("stop {}\n", mark.halves()).as_bytes());
        }
    }
}

impl Drop for Down {
    fn drop(&mut self) {
        self.stop();
    }
}

struct ScpReader {
    s: Arc<Session>,
    remote: Vec<u8>,
    path: Text,
    facts: Facts,
    down: Option<Arc<Mutex<Down>>>,
    /// For a viewer: all of it is fetched before the first byte is given.
    whole: bool,
    ctl: Control,
}

/// The size of a file; what has none is none.
fn size_of(facts: &Facts) -> u64 {
    facts.size.unwrap_or(0)
}

/// Is it a file that can be read?
fn file_only(facts: Facts) -> Result<Facts> {
    if facts.is_dir() {
        return Err(Error::new(Code::IsADirectory));
    }
    if !facts.is_file() {
        return Err(Error::new(Code::Unsupported).with_detail("not a regular file"));
    }
    Ok(facts)
}

impl ScpReader {
    fn read(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let down = match self.down.take().filter(|down| lock(down).has(offset)) {
            Some(down) => down,
            // (one that is past the place was dropped just now, and stopped)
            None => {
                if self.whole {
                    room_for(size_of(&self.facts))?;
                }
                let mut down = Down::start(&self.s, &self.remote, size_of(&self.facts), &self.ctl)?;
                if self.whole {
                    down.park(&self.ctl)?;
                }
                Arc::new(Mutex::new(down))
            }
        };
        let mut held = lock(&down);
        if let Some(turn) = &held.turn {
            lock(&turn.shell.turns).down = Some((std::thread::current().id(), Arc::downgrade(&down)));
        }
        let n = held.read(offset, buf, &self.ctl)?;
        drop(held);
        self.down = Some(down);
        Ok(n)
    }
}

/// `Reader::stat` of a file of the host: without set-user-id and
/// set-group-id, as in `sftp.rs`.
fn plain_stat(facts: &Facts) -> Option<Stat> {
    let mut stat = facts.stat();
    stat.mode = stat.mode.map(|m| m & !0o6000);
    Some(stat)
}

impl Reader for ScpReader {
    fn size(&self) -> Option<u64> {
        self.facts.size
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        if offset >= size_of(&self.facts) || buf.is_empty() {
            return Ok(0);
        }
        let path = self.path.clone();
        self.read(offset, buf).map_err(about(&path))
    }

    fn stat(&self) -> Option<Stat> {
        plain_stat(&self.facts)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.facts = look_through(&self.s, &self.remote, &self.ctl).and_then(file_only).map_err(about(&self.path))?;
        self.down = None;
        Ok(self.facts.size)
    }
}

/// Reads parts of a file, each with a command of its own.
struct ScpParts {
    s: Arc<Session>,
    remote: Vec<u8>,
    path: Text,
    facts: Facts,
    ctl: Control,
}

impl ScpParts {
    /// Up to `buf.len()` bytes from `offset` on. The host always sends as
    /// many as were asked for, filled up with zeros, so they are counted; how
    /// many of them are of the file is said by its size before and after.
    fn part(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let shell = shell_of(&self.s)?.clone();
        let (host, core) = (shell.host()?, &self.s.core);
        let (full, from, most) = (host.full, offset + 1, buf.len());
        let text = format!(
            "if [ -f @0 ] && [ -r @0 ]; then printf y; ls -lndL{full} @0; printf '\\0'; \
             {{ tail -c +{from} @0 2>/dev/null | head -c {most}; head -c {most} /dev/zero; }} 2>/dev/null | head -c {most}; ls -lndL{full} @0; \
             else printf n; ls -lndL @0 >/dev/null || exit 1; [ -f @0 ] || exit {NO_FILE}; exit {NO_RIGHT}; fi"
        );
        let text = script(&text, &[&self.remote])?;
        self.ctl.check()?;
        let turn = Turn::take(&self.s, &self.ctl)?;
        let mark = turn.send(&text)?;
        let first = shell.byte(core, &self.ctl)?;
        if first != b'y' {
            if first != b'n' {
                return Err(core.fail(Code::Other(PROTOCOL), "an answer nobody asked for", false));
            }
            let said = turn.frame(&mark, OUTPUT, &self.ctl)?;
            return Err(refused(said.code, &said.words));
        }
        let (before, _) = shell.upto(core, b"\0", OUTPUT, &self.ctl)?;
        let mut n = 0;
        while n < most {
            shell.some(core, &self.ctl, None)?;
            n += shell.pull(&mut buf[n..]);
        }
        let after = turn.frame(&mark, OUTPUT, &self.ctl)?.fine()?;
        let (Some(before), Some(after)) = (row_for(&before, &self.remote, host), row_for(&after, &self.remote, host)) else {
            return Err(changed("the file is not the one it was a moment ago"));
        };
        self.facts = after;
        let end = size_of(&before).min(size_of(&after));
        Ok(usize::try_from(end.saturating_sub(offset)).unwrap_or(most).min(most))
    }
}

impl Reader for ScpParts {
    fn size(&self) -> Option<u64> {
        self.facts.size
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let mut n = 0;
        while n < buf.len() {
            let at = offset + n as u64;
            let left = size_of(&self.facts).saturating_sub(at);
            let most = usize::try_from(left).unwrap_or(PART).min(PART).min(buf.len() - n);
            if most == 0 {
                break;
            }
            let path = self.path.clone();
            match self.part(at, &mut buf[n..n + most]).map_err(about(&path))? {
                0 => break,
                some => n += some,
            }
        }
        Ok(n)
    }

    fn stat(&self) -> Option<Stat> {
        plain_stat(&self.facts)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.facts = look_through(&self.s, &self.remote, &self.ctl).and_then(file_only).map_err(about(&self.path))?;
        Ok(self.facts.size)
    }
}

// ---------------------------------------------------------------------------
// a file that goes
// ---------------------------------------------------------------------------

/// What the shell writes when the scp that it ran has ended.
const OVER: u8 = 5;

/// `scp -t` of one file (module text).
struct Up {
    s: Arc<Session>,
    turn: Option<Turn>,
    /// The size was sent, so scp waits for that many bytes.
    begun: bool,
    left: u64,
    /// The mark of the frame, and the line that ends what is passed over.
    mark: Mark,
    last: Mark,
    /// A byte of the host came.
    heard: bool,
    /// `last` was sent: what is sent after it would be a command.
    closed: bool,
    /// What scp said against it.
    words: Option<Vec<u8>>,
}

impl Up {
    fn start(s: &Arc<Session>, part: &[u8], size: u64, ctl: &Control) -> Result<Up> {
        let (mark, last) = (Mark::new()?, Mark::new()?);
        let halves = mark.halves();
        let text = format!(
            "scp -t @0 2>/dev/null; r=$?; printf '\\005'; while read -r x; do [ \"$x\" = {} ] && break; done; \
             printf '\\n%s%s %s\\n\\n%s%s\\n' {halves} \"$r\" {halves}\n",
            last.0
        );
        let line = script(&text, &[part])?;
        ctl.check()?;
        let turn = Turn::take(s, ctl)?;
        lock(&turn.shell.turns).up = Some(std::thread::current().id());
        turn.owes(Some(&mark));
        write(s, &line)?;
        let mut up = Up { s: s.clone(), turn: Some(turn), begun: false, left: 0, mark, last, heard: false, closed: false, words: None };
        // the byte 0 that it listens, then that it takes the record; the name
        // in it is for a folder only and is not used
        if !up.ready(ctl)? {
            return Err(up.finish(b"", ctl));
        }
        (up.begun, up.left) = (true, size);
        write(s, format!("C0600 {size} part\n").as_bytes())?;
        if !up.ready(ctl)? {
            return Err(up.finish(b"", ctl));
        }
        Ok(up)
    }

    /// The next answer of scp. False: it says no (`words`), or it is gone.
    fn ready(&mut self, ctl: &Control) -> Result<bool> {
        let shell = shell_of(&self.s)?.clone();
        let byte = shell.byte(&self.s.core, ctl)?;
        self.heard = true;
        match byte {
            0 => Ok(true),
            1 | 2 => {
                let (words, _) = shell.upto(&self.s.core, b"\n", WORDS, ctl).inspect_err(|_| lock(&shell.flow).unread(vec![byte]))?;
                self.words.get_or_insert(words);
                Ok(false)
            }
            OVER => {
                // (it is looked for once more by `answers`)
                lock(&shell.flow).unread(vec![OVER]);
                Ok(false)
            }
            other => {
                self.turn = None;
                Err(self.s.core.fail(Code::Other(PROTOCOL), format!("the byte {other:#x} where scp has to answer"), false))
            }
        }
    }

    /// Sends `tail`, the end of the file for scp and the end of what is
    /// passed over: once.
    fn close(&mut self, tail: &[u8]) -> Result<()> {
        if self.closed {
            return Ok(());
        }
        let mut line = tail.to_vec();
        line.extend_from_slice(format!("E\n\n{}\n", self.last.0).as_bytes());
        (self.closed, self.left) = (true, 0);
        write(&self.s, &line)
    }

    /// `close`, and reads to the end of the frame: how many times scp said
    /// yes, and its exit code.
    fn answers(&mut self, tail: &[u8], ctl: &Control) -> Result<(u32, i32)> {
        let shell = shell_of(&self.s)?.clone();
        self.close(tail)?;
        let mut yes = 0;
        loop {
            if self.ready(ctl)? {
                yes += 1;
                continue;
            }
            let mut flow = lock(&shell.flow);
            let mut one = [0];
            if flow.take(&mut one) == 1 {
                if one[0] == OVER {
                    break;
                }
                flow.unread(one.to_vec());
            }
        }
        let Some(turn) = self.turn.take() else { return Ok((yes, 1)) };
        let said = turn.frame(&self.mark, 0, ctl)?;
        Ok((yes, said.code))
    }

    /// The end of one that did not go: its error.
    fn finish(&mut self, tail: &[u8], ctl: &Control) -> Error {
        match self.answers(tail, ctl) {
            Err(e) => e,
            Ok((_, code)) => match self.words.take() {
                Some(words) => refused(1, &words),
                None => Error::new(Code::Io).with_detail(format!("the scp program of the host ended with {code} before the file did")),
            },
        }
    }

    fn send(&mut self, data: &[u8], ctl: &Control) -> Result<()> {
        if data.len() as u64 > self.left {
            return Err(changed("there are more bytes than the source said"));
        }
        let shell = shell_of(&self.s)?.clone();
        for piece in data.chunks(PIECE) {
            ctl.check()?;
            // scp has nothing to say before the last byte: it is gone
            if lock(&shell.flow).len > 0 && !self.ready(ctl)? && self.words.is_none() {
                return Err(self.finish(b"", ctl));
            }
            write(&self.s, piece)?;
            self.left -= piece.len() as u64;
        }
        Ok(())
    }

    /// Every byte was sent: scp has written them.
    fn done(&mut self, ctl: &Control) -> Result<()> {
        if self.left > 0 {
            return Err(changed("there are fewer bytes than the source said"));
        }
        match self.answers(b"\0", ctl)? {
            (2, 0) if self.words.is_none() => Ok(()),
            (_, code) => Err(match self.words.take() {
                Some(words) => refused(1, &words),
                None => refused(code, b""),
            }),
        }
    }

    /// Ends one that is given up (module text).
    fn stop(&mut self) {
        if self.turn.is_none() || self.s.core.dead().is_some() {
            return;
        }
        if !self.closed && !self.fill() {
            return;
        }
        // (when it says nothing the frame is owed: who comes next reads it)
        let _ = self.answers(b"", &Control::with_timeout(PATIENCE));
    }

    /// Sends what is missing, as zeros, and the end. False: the session has
    /// ended.
    fn fill(&mut self) -> bool {
        if self.left > FILL {
            let why = "a copy to the site was given up in the middle of a file. The scp protocol cannot stop there: the session had to end";
            self.turn = None;
            self.s.core.fail(Code::Other(NOT_CONNECTED), why, false);
            return false;
        }
        if !self.heard && !answered(&self.s) {
            return false;
        }
        // a host that reads no more holds a write up for ever. The end of the
        // session ends the write
        let (alive, watch) = mpsc::channel::<()>();
        let core = self.s.core.clone();
        let watching = crate::sys::spawn("connav-scp-end", move || {
            let end = loop {
                if let Err(end) = watch.recv_timeout(PATIENCE) {
                    break end;
                }
            };
            if end == mpsc::RecvTimeoutError::Timeout {
                core.fail(Code::Other(NOT_CONNECTED), "a copy to the site was given up, and the host takes no more bytes: the session had to end", false);
            }
        });
        if let Err(e) = watching {
            self.s.core.fail(Code::Other(NOT_CONNECTED), format!("a copy to the site was given up, and nothing can watch its end ({e})"), false);
            return false;
        }
        let zeros = vec![0u8; PIECE];
        while self.left > 0 {
            let n = self.left.min(PIECE as u64);
            if write(&self.s, &zeros[..n as usize]).is_err() {
                return false;
            }
            self.left -= n;
            let _ = alive.send(());
        }
        self.close(if self.begun { b"\0" } else { b"" }).is_ok()
    }
}

impl Drop for Up {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Removes a part file that is given up, when the host does it in time.
fn remove_part(s: &Arc<Session>, part: &[u8]) {
    let _ = act(s, "rm -f @0", &[part], &Control::with_timeout(PATIENCE));
}

struct ScpWriter {
    s: Arc<Session>,
    ctl: Control,
    path: Text,
    target: Vec<u8>,
    /// The part file, until it has its name or is gone.
    part: Option<Vec<u8>>,
    /// The bytes that will come; None: they are collected first, since scp
    /// has to be told how many there are.
    size: Option<u64>,
    up: Option<Up>,
    copy: Option<File>,
    written: u64,
    sent: bool,
    /// Why the upload did not end well, for `commit` (`takes_times`).
    failed: Option<Error>,
    mode: WriteMode,
    replaces: Option<Target>,
    rights: Option<Rights>,
    old: Option<Facts>,
    kept: Option<Facts>,
    rights_done: bool,
    /// The mode of the new file, when no rights are kept.
    planned: u32,
}

impl ScpWriter {
    fn open(s: Arc<Session>, target: Vec<u8>, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<ScpWriter> {
        if options.mode == WriteMode::Append {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("scp writes whole files only: nothing is added to one"));
        }
        let old = look_for(&s, &target, ctl)?;
        match (options.mode, &old) {
            (WriteMode::Create, Some(_)) if !options.in_place_of_folder => return Err(Error::new(Code::Exists).with_path(path)),
            (WriteMode::Replace, Some(there)) if there.is_dir() => return Err(Error::new(Code::IsADirectory).with_path(path)),
            _ => {}
        }
        let planned = options.attrs.mode.unwrap_or(options.unix_mode.unwrap_or(0o666) & 0o777 & !shell_of(&s)?.host()?.umask);
        let mut w = ScpWriter {
            s: s.clone(),
            ctl: ctl.clone(),
            path: path.clone(),
            target,
            part: None,
            size: options.size_hint,
            up: None,
            copy: None,
            written: 0,
            sent: false,
            failed: None,
            mode: options.mode,
            replaces: options.replaces.clone(),
            rights: options.rights,
            old,
            kept: None,
            rights_done: false,
            planned,
        };
        if options.mode == WriteMode::Replace && w.replaces.is_some() {
            w.is_the_target(ctl)?;
        }
        w.part = Some(ScpWriter::make(&s, &w.target, path, ctl)?);
        Ok(w)
    }

    /// Makes the part file, empty and for the owner alone (module text,
    /// "Writing"): its path.
    fn make(s: &Arc<Session>, target: &[u8], path: &Text, ctl: &Control) -> Result<Vec<u8>> {
        let name = Text::from_bytes(last_name(target));
        // -C: created, and never a file that is there. The tests are for what
        // it opens all the same
        let text = format!(
            "umask 077; set -C; if [ -e @0 ] || [ -L @0 ]; then exit {EXISTS}; fi; : > @0 || exit 1; \
             if [ -L @0 ] || [ ! -f @0 ]; then exit {EXISTS}; fi"
        );
        for _ in 0..8 {
            let part = sibling(target, &beside(&name, PART_SUFFIX));
            let line = script(&text, &[&part])?;
            ctl.check()?;
            let turn = Turn::take(s, ctl)?;
            let mark = turn.send(&line)?;
            let said = turn.frame(&mark, OUTPUT, ctl);
            drop(turn);
            match said.and_then(Said::fine) {
                Ok(_) => return Ok(part),
                // the name is taken, by whatever: it stays, another is tried
                Err(e) if e.code == Code::Exists => {}
                Err(e) => {
                    // a caller who did not wait does not know whether it was made
                    if of_session(&e) {
                        remove_part(s, &part);
                    }
                    return Err(e);
                }
            }
        }
        Err(Error::new(Code::Busy).with_path(path).with_detail("no free name for the part file"))
    }

    /// Is what has the name the entry `replaces` names (`sftp.rs`)?
    fn is_the_target(&self, ctl: &Control) -> Result<Option<Facts>> {
        let now = look_for(&self.s, &self.target, ctl)?;
        let Some(want) = &self.replaces else { return Ok(now) };
        let link = match &now {
            Some(there) if there.is_link() => Some(Text::from_bytes(&read_link(&self.s, &self.target, ctl)?)),
            _ => None,
        };
        match &now {
            Some(there) if !there.is_dir() && want.is_still(&Target::of(&there.stat(), link)) => Ok(now),
            Some(_) => Err(changed("it is not what was looked at").with_path(&self.path)),
            None => Err(changed("the file is gone").with_path(&self.path)),
        }
    }

    fn file(&self) -> Result<Vec<u8>> {
        self.part.clone().ok_or_else(|| Error::new(Code::Closed).with_path(&self.path))
    }

    fn put(&mut self, data: &[u8]) -> Result<()> {
        let part = self.file()?;
        self.written += data.len() as u64;
        let Some(size) = self.size else {
            if self.copy.is_none() {
                self.copy = Some(private_file()?);
            }
            return self.copy.as_mut().map_or(Ok(()), |copy| copy.write_all(data).map_err(copy_error));
        };
        if self.up.is_none() && !data.is_empty() {
            self.up = Some(Up::start(&self.s, &part, size, &self.ctl)?);
        }
        self.up.as_mut().map_or(Ok(()), |up| up.send(data, &self.ctl))
    }

    /// Every byte is in the part file, which is as long as they are.
    fn settle(&mut self) -> Result<()> {
        if self.sent {
            return Ok(());
        }
        if let Some(e) = &self.failed {
            return Err(e.clone());
        }
        let part = self.file()?;
        if self.size.is_none() {
            let mut up = Up::start(&self.s, &part, self.written, &self.ctl)?;
            if let Some(mut copy) = self.copy.take() {
                copy.seek(SeekFrom::Start(0)).map_err(copy_error)?;
                let mut buf = vec![0u8; PIECE];
                loop {
                    match copy.read(&mut buf).map_err(copy_error)? {
                        0 => break,
                        n => up.send(&buf[..n], &self.ctl)?,
                    }
                }
            }
            self.up = Some(up);
        } else if self.size != Some(self.written) {
            return Err(changed("there are fewer bytes than the source said"));
        }
        // (an empty file is there already)
        if let Some(mut up) = self.up.take() {
            up.done(&self.ctl)?;
        }
        let (_, there) = look(&self.s, &part, &self.ctl)?;
        if !there.is_file() || there.size != Some(self.written) {
            return Err(Error::new(Code::Io).with_detail(format!("the file on the host has {} bytes, and {} were sent", size_of(&there), self.written)));
        }
        self.sent = true;
        Ok(())
    }

    fn put_mode(&self, mode: u32) -> Result<bool> {
        let part = self.file()?;
        act(&self.s, &format!("chmod {:04o} @0", mode & 0o7777), &[&part], &self.ctl)?;
        Ok(look(&self.s, &part, &self.ctl)?.1.mode & 0o7777 == mode & 0o7777)
    }

    /// What of the rights of `old` the part file cannot have; empty: it has
    /// them all.
    fn take_rights(&mut self, old: &Facts) -> Result<Vec<&'static str>> {
        if old.is_link() {
            return Ok(vec!["link"]);
        }
        if old.list {
            return Ok(vec!["access list"]);
        }
        let Some(owner) = old.owner else { return Ok(vec!["unread"]) };
        let part = self.file()?;
        let mut new = look(&self.s, &part, &self.ctl)?.1;
        if new.owner != Some(owner) {
            match act(&self.s, &format!("chown {}:{} @0", owner.0, owner.1), &[&part], &self.ctl) {
                Err(e) if of_session(&e) => return Err(e),
                _ => new = look(&self.s, &part, &self.ctl)?.1,
            }
        }
        let mut lost = Vec::new();
        match new.owner {
            Some(now) => {
                lost.extend((now.0 != owner.0).then_some("owner"));
                lost.extend((now.1 != owner.1).then_some("group"));
            }
            None => lost.push("unread"),
        }
        if lost.is_empty() && !self.put_mode(old.mode)? {
            lost.push("mode");
        }
        if lost.is_empty() {
            self.kept = Some(*old);
        }
        Ok(lost)
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        self.settle()?;
        let (s, ctl, part) = (self.s.clone(), self.ctl.clone(), self.file()?);
        let mut text = Vec::new();
        if self.rights.is_none() {
            text.push(format!("chmod {:04o} @0", attrs.mode.unwrap_or(self.planned) & 0o7777));
        } else if !self.rights_done {
            return Err(Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_detail("the rights were not put on the new file"));
        }
        text.extend(touches(attrs)?);
        if !text.is_empty() {
            act(&s, &text.join(" && "), &[&part], &ctl)?;
        }
        // the last look at what has the name
        let now = if self.mode == WriteMode::Replace { self.is_the_target(&ctl)? } else { None };
        if let Some(kept) = &self.kept {
            let rights = |f: &Facts| (f.owner, f.mode & 0o7777, f.list);
            if now.as_ref().map(rights) != Some(rights(kept)) {
                return Err(changed("the rights of the file that is replaced are not what they were").with_path(&self.path));
            }
        }
        match now {
            Some(there) if there.is_dir() => Err(Error::new(Code::IsADirectory).with_path(&self.path)),
            Some(_) => rename_over(&s, &part, &self.target, &ctl),
            // `ln` is the one command that gives a name only while it is free
            None => act(
                &s,
                &format!(
                    "if [ -e @1 ] || [ -L @1 ]; then exit {EXISTS}; fi; \
                     if ln @0 @1 2>/dev/null; then [ ! -d @1 ] || exit {EXISTS}; rm -f @0; \
                     else if [ -e @1 ] || [ -L @1 ]; then exit {EXISTS}; fi; mv -f @0 @1; fi"
                ),
                &[&part, &self.target],
                &ctl,
            ),
        }
    }

    /// Takes away what was written. A part file that cannot go stays, and a
    /// search for leftovers finds it.
    fn give_up(&mut self) {
        // (dropping it ends the scp there, or the session)
        self.up = None;
        if let Some(part) = self.part.take() {
            remove_part(&self.s, &part);
        }
    }
}

/// The commands for the times of `attrs`.
fn touches(attrs: &Attrs) -> Result<Vec<String>> {
    let times = [("m", attrs.mtime_ns), ("a", attrs.atime_ns)];
    times.into_iter().filter_map(|(which, ns)| Some((which, ns?))).map(|(which, ns)| Ok(format!("touch -c -{which} -t {} @0", stamp(ns)?))).collect()
}

/// Gives `from` the name `to`, which a file or a link has. A link to a folder
/// goes aside first: `mv` would go through it.
fn rename_over(s: &Arc<Session>, from: &[u8], to: &[u8], ctl: &Control) -> Result<()> {
    let aside = sibling(to, &beside(&Text::from_bytes(last_name(to)), OLD_SUFFIX));
    let text = format!(
        "if [ -d @1 ]; then [ -L @1 ] || exit {NOT_MADE}; mv -f @1 @2 || exit 1; mv -f @0 @1 || {{ mv -f @2 @1; exit 1; }}; rm -f @2; \
         else mv -f @0 @1; fi"
    );
    let said = run(s, &script(&text, &[from, to, &aside])?, OUTPUT, ctl)?;
    if said.code == NOT_MADE {
        return Err(Error::new(Code::IsADirectory));
    }
    said.fine().map(drop)
}

impl Writer for ScpWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        let path = self.path.clone();
        self.put(data).map_err(about(&path))
    }

    fn commit(mut self: Box<Self>, attrs: &Attrs) -> Result<()> {
        match self.finish(attrs) {
            Ok(()) => {
                self.part = None;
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
        let path = self.path.clone();
        self.settle().map_err(about(&path))?;
        self.rights_done = true;
        let Some(rights) = self.rights else { return Ok(None) };
        let not_kept = |what: &str| Error::new(Code::Other(RIGHTS_NOT_KEPT)).with_path(&path).with_detail(what);
        let Some(old) = self.old else {
            return match self.put_mode(self.planned & 0o700).map_err(about(&path))? {
                true => Ok(None),
                false => Err(not_kept("mode")),
            };
        };
        let lost = self.take_rights(&old).map_err(about(&path))?;
        if lost.is_empty() {
            return Ok(None);
        }
        let lost = lost.join(", ");
        if rights == Rights::Keep {
            return Err(not_kept(&lost));
        }
        // for its owner alone: of the mode what the owner had
        let mode = if old.is_link() { 0o600 } else { old.mode & 0o700 };
        match self.put_mode(mode).map_err(about(&path))? {
            true => Ok(Some(lost)),
            false => Err(not_kept(&lost)),
        }
    }

    fn takes_times(&mut self, attrs: &Attrs) -> bool {
        // the upload ends here: until then it has the session, and the job looks at
        // the host once more before the commit
        self.failed = self.settle().err();
        touches(attrs).is_ok()
    }

    fn settled(&mut self) -> Result<()> {
        self.settle().map_err(about(&self.path))
    }

    fn name_now(&self) -> Option<Text> {
        Some(Text::from_bytes(last_name(self.part.as_deref().unwrap_or(&self.target))))
    }
}

impl Drop for ScpWriter {
    fn drop(&mut self) {
        self.give_up();
    }
}

// ---------------------------------------------------------------------------
// the provider
// ---------------------------------------------------------------------------

pub struct ScpProvider {
    sessions: Sessions,
}

/// Registers the `scp` provider. `Engine::new` calls it.
pub fn install(shared: &Arc<Shared>) {
    shared.register(Arc::new(ScpProvider { sessions: shared.sftp.clone() }));
}

impl ScpProvider {
    fn at(&self, path: &Text) -> Result<(Arc<Session>, Vec<u8>)> {
        session_at(&self.sessions, SCP, path)
    }

    fn entries(&self, path: &Text, follow: bool, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let host = shell_of(&s)?.host()?;
        let link = if follow { String::new() } else { format!("[ ! -L @0 ] || exit {NOT_A_FOLDER}; ") };
        // (`cd` of some shells does not say why it cannot)
        let text = format!(
            "{link}cd @0 2>/dev/null || {{ ls -lnd @1 >/dev/null; exit 1; }}; \
             for f in .* *; do {}; printf '%s%s\\0' \"$k\" \"$f\"; done; printf '\\0'; ls -lan{}",
            kind("\"$f\""),
            host.full
        );
        let inside = [&remote[..], if remote.ends_with(b"/") { &b"."[..] } else { &b"/."[..] }].concat();
        let said = run(&s, &script(&text, &[&remote, &inside])?, LISTING, ctl)?;
        if said.out.is_empty() || said.over {
            said.fine()?;
            return Err(Error::new(Code::Io).with_detail("the host lists nothing"));
        }
        let Some((entries, odd, own)) = entries_of(&said.out, host.times, now(host), ctl)? else {
            return Err(s.core.fail(Code::Other(PROTOCOL), "a listing of another form", false));
        };
        // `ls` ends with an error for a single entry too: the folder itself
        // among its rows says that it could read it
        if !own {
            return Err(refused(if said.code == 0 { 1 } else { said.code }, &said.words));
        }
        for name in odd {
            s.core.note(format!("a name that can be none was left out of {}: {}", shown(&remote), shown(&name)));
        }
        entries.into_iter().try_for_each(|entry| {
            ctl.check()?;
            sink(with_people(&s, entry))
        })
    }
}

impl Provider for ScpProvider {
    fn scheme(&self) -> &str {
        SCP
    }

    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::WRITE | Caps::MKDIR | Caps::DELETE | Caps::RENAME | Caps::SYMLINK | Caps::MODE | Caps::TIMES | Caps::SLOW)
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.entries(path, true, ctl, sink).map_err(about(path))
    }

    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.entries(path, false, ctl, sink).map_err(about(path))
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let (s, remote) = self.at(path)?;
        let name = last_name(&remote);
        if follow {
            return Ok(with_people(&s, entry_of(name, b'-', Some(&look_through(&s, &remote, ctl).map_err(about(path))?))));
        }
        let (leads, facts) = look(&s, &remote, ctl).map_err(about(path))?;
        Ok(with_people(&s, entry_of(name, leads, Some(&facts))))
    }

    fn people(&self, path: &Text) -> Option<Arc<People>> {
        Some(self.at(path).ok()?.0.core.people.clone())
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (s, remote) = self.at(path)?;
        let facts = look_through(&s, &remote, ctl).and_then(file_only).map_err(about(path))?;
        Ok(Box::new(ScpReader { s, remote, path: path.clone(), facts, down: None, whole: false, ctl: ctl.clone() }))
    }

    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (s, remote) = self.at(path)?;
        let facts = look_through(&s, &remote, ctl).and_then(file_only).map_err(about(path))?;
        let (path, ctl) = (path.clone(), ctl.clone());
        if shell_of(&s)?.host()?.parts {
            return Ok(Box::new(ScpParts { s, remote, path, facts, ctl }));
        }
        Ok(Box::new(ScpReader { s, remote, path, facts, down: None, whole: true, ctl }))
    }

    fn open_write(&self, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let (s, target) = self.at(path)?;
        ScpWriter::open(s, target, path, options, ctl).map_err(about(path)).map(|w| Box::new(w) as Box<dyn Writer>)
    }

    fn mkdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        act(&s, "mkdir @0", &[&remote], ctl).map_err(about(path))
    }

    /// The mask first, so that it is closed from its first moment; `chmod`
    /// for a folder whose access list gives it more than the mask says.
    fn mkdir_private(&self, path: &Text, ctl: &Control) -> Result<Option<Error>> {
        let (s, remote) = self.at(path)?;
        let text = format!("umask 077; mkdir @0 || exit 1; chmod {PRIVATE:o} @0 || exit {NOT_CLOSED}");
        let said = run(&s, &script(&text, &[&remote]).map_err(about(path))?, OUTPUT, ctl).map_err(about(path))?;
        let left = said.code == NOT_CLOSED;
        match said.fine().map_err(about(path)) {
            Err(e) if left => Ok(Some(e)),
            Err(e) => Err(e),
            Ok(_) => Ok(None),
        }
    }

    /// As in `sftp.rs`, "Folders a job makes", in one command.
    fn new_folder_mode(&self, path: &Text) -> (Option<u32>, Option<Error>) {
        let Ok((s, remote)) = self.at(path) else { return (None, None) };
        let mut no_probe = lock(&s.no_probe);
        if *no_probe {
            return (None, None);
        }
        let Some(host) = s.shell.as_ref().and_then(|shell| shell.host().ok()) else { return (None, None) };
        let name = beside(&Text::from("mode"), NEW_SUFFIX);
        let probe = crate::sftp::child(&remote, name.as_bytes());
        let text = format!("mkdir @0 || exit {NOT_MADE}; ls -lnd{} @0; rmdir @0 || exit {NOT_REMOVED}", host.full);
        let said = script(&text, &[&probe]).and_then(|text| run(&s, &text, OUTPUT, &Control::with_timeout(PATIENCE)));
        let Ok(said) = said else {
            // (without an answer it may be there)
            *no_probe = true;
            return (None, None);
        };
        let mode = row_for(&said.out, &probe, host).filter(Facts::is_dir).map(|facts| facts.mode & 0o777);
        if said.code != NOT_REMOVED {
            return (mode, None);
        }
        *no_probe = true;
        let e = refused(said.code, &said.words);
        s.core.note(format!("the folder {} is left: {e}", shown(&probe)));
        (mode, Some(e.with_path(&self.join(path, &name))))
    }

    fn untrusted(&self) -> bool {
        true
    }

    /// One command for all of them: a letter for each, up to the first that is no
    /// folder or is a link. (`pwd -P` would go into the folder, which its rights need
    /// not allow.)
    fn no_folder(&self, paths: &[Text], ctl: &Control) -> Result<Option<usize>> {
        let Some(last) = paths.last() else { return Ok(None) };
        let (s, _) = self.at(last)?;
        let mut line = b"for p in".to_vec();
        for path in paths {
            line.push(b' ');
            line.extend(quote(&self.at(path)?.1).map_err(about(path))?);
        }
        line.extend_from_slice(b"; do if [ -L \"$p\" ] || [ ! -d \"$p\" ]; then break; fi; printf x; done");
        let good = run(&s, &line, OUTPUT, ctl).and_then(Said::fine).map_err(about(last))?;
        if good.len() > paths.len() || good.iter().any(|letter| *letter != b'x') {
            return Err(Error::new(Code::Io).with_path(last).with_detail(format!("the host says of the folders on the way: {}", shown(&good))));
        }
        Ok(Some(good.len()).filter(|n| *n < paths.len()))
    }

    fn remove(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        // (no terminal: it asks nothing. With -f a missing file is no error)
        act(&s, "rm @0", &[&remote], ctl).map_err(about(path))
    }

    fn rmdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        act(&s, "rmdir @0", &[&remote], ctl).map_err(about(path))
    }

    /// `mv` copies by itself to another volume of the host; there is no
    /// `cross-device` between two places of one site.
    fn rename(&self, from: &Text, to: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let (s, old) = self.at(from)?;
        let (other, new) = self.at(to)?;
        if !Arc::ptr_eq(&s, &other) {
            return Err(Error::new(Code::CrossDevice).with_path(from));
        }
        if replace {
            match look_for(&s, &new, ctl).map_err(about(to))? {
                Some(there) if there.is_dir() => {
                    return Err(Error::new(Code::Unsupported).with_path(to).with_detail("the host has no rename that replaces a folder"));
                }
                Some(_) => return rename_over(&s, &old, &new, ctl).map_err(about(from)),
                None => {}
            }
        }
        let text = format!("if [ -e @1 ] || [ -L @1 ]; then exit {EXISTS}; fi; mv -f @0 @1");
        act(&s, &text, &[&old, &new], ctl).map_err(|e| if e.code == Code::Exists { e.with_path(to) } else { about(from)(e) })
    }

    fn link(&self, kind: LinkKind, target: &Text, at: &Text, ctl: &Control) -> Result<()> {
        let (s, link) = self.at(at)?;
        if !matches!(kind, LinkKind::Symbolic | LinkKind::SymbolicFile | LinkKind::SymbolicFolder) {
            return Err(Error::new(Code::Unsupported).with_path(at).with_detail("a server makes symbolic links only"));
        }
        let Some(text) = target.to_bytes().filter(|b| !b.is_empty() && !b.contains(&0)) else {
            return Err(Error::new(Code::InvalidName).with_path(target).with_detail("a text that no bytes of a server stand for"));
        };
        let line = format!("if [ -e @1 ] || [ -L @1 ]; then exit {EXISTS}; fi; ln -s -- @0 @1");
        act(&s, &line, &[&text, &link], ctl).map_err(about(at))
    }

    fn read_link(&self, path: &Text, ctl: &Control) -> Result<Text> {
        let (s, remote) = self.at(path)?;
        read_link(&s, &remote, ctl).map(|text| Text::from_bytes(&text)).map_err(about(path))
    }

    /// The commands set what a link leads to. Without `follow` a link is
    /// `unsupported`.
    fn set_attrs(&self, path: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        if attrs.is_empty() {
            return Ok(());
        }
        if attrs.ctime_ns.is_some() || attrs.win_attrs.is_some() || attrs.inode.is_some() {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("a server has modes, owners and two times"));
        }
        let set = || {
            let had = if follow { look_through(&s, &remote, ctl)? } else { look(&s, &remote, ctl)?.1 };
            if had.is_link() {
                return Err(Error::new(Code::Unsupported).with_detail("the attributes of a link itself"));
            }
            let times = touches(attrs)?;
            if attrs.uid.is_some() || attrs.gid.is_some() {
                let part = |id: Option<u32>| id.map_or(String::new(), |id| id.to_string());
                let owner = match (attrs.uid, attrs.gid) {
                    (uid, None) => part(uid),
                    (uid, gid) => format!("{}:{}", part(uid), part(gid)),
                };
                act(&s, &format!("chown {owner} @0"), &[&remote], ctl)?;
            }
            let mut text = Vec::new();
            if let Some(mode) = attrs.mode {
                let mut bits = mode & 0o7777;
                if let Some(named) = attrs.setid_only {
                    // only what the entry still has after its owner was set
                    let has = look_through(&s, &remote, ctl)?.mode;
                    bits = (bits & !0o6000) | (bits & has & 0o6000) | (named & 0o6000);
                }
                text.push(format!("chmod {bits:04o} @0"));
            }
            text.extend(times);
            if text.is_empty() { Ok(()) } else { act(&s, &text.join(" && "), &[&remote], ctl) }
        };
        set().map_err(about(path))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: i64 = 1_798_600_000; // 2026-12-30

    fn row(row: &str, times: Times) -> Option<(Facts, String)> {
        row_of(row.as_bytes(), times, NOW).map(|(facts, name)| (facts, String::from_utf8(name.to_vec()).unwrap()))
    }

    /// What is written for the names of owners fits into a pipe that nobody
    /// reads (4096 bytes is the least a system gives one), so no such write
    /// waits: the first line and the setup, and then a line for each answer.
    #[test]
    fn the_lines_for_the_names() {
        let lines = [USERS, GROUPS, ACCOUNT, FILES[0], FILES[1]];
        // (the first line and the frame of a command are printf, two marks and little more)
        let longest = lines.iter().map(|line| line.len()).max().unwrap();
        assert!(400 + setup().len() + 400 + longest < 4096, "{} {longest}", setup().len());
        // fixed words, and the bound of a file in them
        let most = format!("head -c {}", people::FILE_MOST + 1);
        assert!(lines.iter().all(|line| line.contains(&most) && !line.contains(['@', '\n', '`'])));
        assert_eq!(people::PLACES.map(|place| FILES.iter().filter(|line| line.contains(place)).count()), [1, 1]);
    }

    #[test]
    fn a_row_in_each_form() {
        let at = |s: &str| i128::from(of_clock(s).unwrap()) * SECOND;
        let (facts, name) = row("-rwsr-x--T+ 1 1000 20 4096 2026-12-30 02:20:38.120000000 +0100  a b ", Times::Full).unwrap();
        assert_eq!((facts.mode, facts.owner, facts.size, facts.nlink, facts.list), (0o105750, Some((1000, 20)), Some(4096), Some(1), true));
        assert_eq!((facts.mtime_ns, name.as_str()), (Some(at("2026-12-30 01:20:38") + 120_000_000), " a b "));
        // busybox writes no parts of a second and pads the numbers
        let (facts, name) = row("drwxr-xr-t    2 0        0             40 2026-12-30 02:20:38 +0000 x", Times::Full).unwrap();
        assert_eq!((facts.mode, facts.mtime_ns, name.as_str()), (0o041755, Some(at("2026-12-30 02:20:38")), "x"));
        let (facts, _) = row("-rw-r--r--@ 1 501 20 7 Dec  3 02:20:38 2026 x", Times::Bsd).unwrap();
        assert_eq!((facts.mtime_ns, facts.list), (Some(at("2026-12-03 02:20:38")), false));
        // without a year: the last time that date was
        assert_eq!(row("-rw-r--r-- 1 0 0 7 Dec 29 02:20 x", Times::Plain).unwrap().0.mtime_ns, Some(at("2026-12-29 02:20:00")));
        assert_eq!(row("-rw-r--r-- 1 0 0 7 Aug  1  2020 x", Times::Plain).unwrap().0.mtime_ns, Some(at("2020-08-01 00:00:00")));
        let march = of_clock("2026-03-01 00:00:00").unwrap();
        let (facts, _) = row_of(b"-rw-r--r-- 1 0 0 7 Dec 29 02:20 x", Times::Plain, march).unwrap();
        assert_eq!(facts.mtime_ns, Some(at("2025-12-29 02:20:00")));
        // a device has two numbers and no size
        let (facts, name) = row("crw-rw---- 1 0 5 4, 64 2026-12-30 02:20:38 +0000 tty", Times::Full).unwrap();
        assert_eq!((facts.size, name.as_str()), (None, "tty"));
        for bad in ["total 12", "", "-????????? ? ? ? ? ? x", "-rw-r--r-- 1 0 0 7 2026-13-30 02:20:38 +0000 x", "-rw-r--r-- 1 me us 7 2026-12-30 02:20:38 +0000 x",
            "-rw-r--r-- 1 0 0 7 2026-12-30 02:20:38 +0000", "-rw-r--r-- 1 0 0 -7 2026-12-30 02:20:38 +0000 x"] {
            assert!(row(bad, Times::Full).is_none(), "{bad:?}");
        }
    }

    fn read(out: &[u8]) -> Result<Option<Listed>> {
        entries_of(out, Times::Full, NOW, &Control::new())
    }

    /// A listing of these names, each with its letter, and these rows.
    fn listing(names: &[&str], rows: &[&str]) -> Vec<(String, u32, bool)> {
        let mut out = Vec::new();
        for name in names {
            out.extend(name.as_bytes());
            out.push(0);
        }
        out.push(0);
        for (mode, name) in rows.iter().map(|row| row.split_at(1)) {
            out.extend(format!("{mode}rw-r--r-- 1 0 0 7 2026-12-30 02:20:38 +0000 {name}\n").as_bytes());
        }
        let (entries, _, own) = read(&out).unwrap().unwrap();
        assert!(own);
        entries.into_iter().map(|e| (e.name.to_string_lossy(), e.flags, e.stat.is_some())).collect()
    }

    #[test]
    fn a_name_is_the_one_the_shell_gave() {
        let got = listing(
            &["-.", "-..", "- a ", "-a -> b", "dl", "bx -> y", "fp", "fp -> q", "-one\ntwo", "-real", "-gone"],
            &["d.", "d..", "- a ", "-a -> b", "ll -> /srv", "lx -> y -> z", "lp -> q -> r", "-one", "-real", "-real", "-new"],
        );
        let seen = |name: &str| got.iter().find(|e| e.0 == name).map(|e| (e.1, e.2));
        assert_eq!(seen(" a "), Some((0, true)));
        assert_eq!(seen("a -> b"), Some((0, true)));
        assert_eq!(seen("l"), Some((LINK | DIR, true)));
        assert_eq!(seen("x -> y"), Some((LINK | BROKEN, true)));
        // two ways to cut the row: it is for neither
        assert_eq!((seen("p"), seen("p -> q")), (Some((LINK, false)), Some((LINK, false))));
        // a line end in a name; the entry another row speaks of as well
        assert_eq!((seen("one\ntwo"), seen("real")), (Some((0, false)), Some((0, false))));
        assert_eq!((seen("gone"), seen("new"), seen("one"), seen(".")), (Some((0, false)), None, None, None));
        // an empty folder: the two patterns stand for themselves
        assert_eq!(listing(&["-.", "-..", "-*"], &["d.", "d.."]), []);
        // no list of names, a letter that is none
        assert!(read(b"-a").unwrap().is_none() && read(b"za\0\0").unwrap().is_none());
    }

    /// Rows with so many ways to cut them that trying each takes hours.
    #[test]
    fn a_row_made_of_arrows() {
        let began = Instant::now();
        let row = |n: usize| format!("lrwxrwxrwx 1 0 0 7 2026-12-30 02:20:38 +0000 a{}\n", " -> ".repeat(n));
        // the name is all but the last arrow, and as long as a name can be
        let name = format!("a{}", " -> ".repeat(MAX_NAME / 4));
        assert_eq!(name.len(), MAX_NAME - 2);
        let with = |row: &str| [b"b", name.as_bytes(), b"\0\0", row.as_bytes()].concat();
        let facts = |out: &[u8]| read(out).unwrap().unwrap().0[0].stat.is_some();
        assert!(facts(&with(&row(MAX_NAME / 4 + 1))));
        assert!(facts(&with(&row(MAX_NAME / 2))));
        // longer than two names: not read
        assert!(!facts(&with(&row(MAX_NAME))));
        assert!(!facts(&with(&row(4 << 20))));
        assert!(began.elapsed() < Duration::from_secs(120), "{:?}", began.elapsed());
        // a caller that is cancelled does not wait for the rows
        let ctl = Control::new();
        ctl.cancel();
        assert_eq!(entries_of(&with(&row(1)), Times::Full, NOW, &ctl).err().unwrap().code, Code::Cancelled);
    }

    #[test]
    fn a_listing_with_too_many_names() {
        let of = |n: usize| [b"-a\0".repeat(n), b"\0".to_vec()].concat();
        assert_eq!(read(&of(NAMES_MOST)).unwrap().unwrap().0.len(), 1);
        assert_eq!(read(&of(NAMES_MOST + 1)).err().unwrap().code, Code::Limit);
        // names that are none count too
        assert_eq!(read(&[b"-/\0".repeat(NAMES_MOST + 1), b"\0".to_vec()].concat()).err().unwrap().code, Code::Limit);
    }

    #[test]
    fn a_private_copy_needs_room() {
        room_for(1).unwrap();
        for bytes in [1 << 60, u64::MAX] {
            let e = room_for(bytes).unwrap_err();
            assert_eq!(e.code, Code::NoSpace);
            assert!(e.detail.unwrap().contains(&format!("needs {bytes} bytes")));
        }
    }

    #[test]
    fn what_a_command_says_is_an_error() {
        let code = |code, words: &str| refused(code, words.as_bytes()).code;
        assert_eq!(code(2, "ls: cannot access '/x/Permission denied': No such file or directory"), Code::NotFound);
        assert_eq!(code(1, "rm: /x: is a directory"), Code::IsADirectory);
        assert_eq!(code(2, "sh: 1: cannot create /x: Directory nonexistent"), Code::NotFound);
        assert_eq!((code(1, "odd"), code(127, "sh: readlink: not found"), code(EXISTS, "")), (Code::Io, Code::Unsupported, Code::Exists));
        assert_eq!(refused(1, b"a\x1b[2Jb").detail.as_deref(), Some("ab"));
    }

    #[test]
    fn a_word_goes_into_a_script_in_quotes() {
        let made = |text, paths: &[&[u8]]| script(text, paths).map(|s| String::from_utf8(s).unwrap());
        assert_eq!(made("mv -f @0 @1", &[b"/a b", b"/it's"]).unwrap(), r"mv -f '/a b' '/it'\''s'");
        // a word is not read again
        assert_eq!(made("rm @0", &[b"/@0"]).unwrap(), "rm '/@0'");
        assert_eq!(made("rm @0", &[b"/a\nb"]).unwrap_err().code, Code::InvalidName);
        assert_eq!(made("rm @1", &[b"/a"]).unwrap_err().code, Code::Internal);
    }

    #[test]
    fn a_time_for_touch() {
        assert_eq!(stamp(i128::from(of_clock("2024-02-29 23:59:58").unwrap()) * SECOND + 5).unwrap(), "202402292359.58");
        assert_eq!(stamp(0).unwrap(), "197001010000.00");
        assert!(stamp(-1).is_err() && stamp(i128::MAX).is_err());
        for day in (0..60_000).step_by(37) {
            let (y, m, d) = civil(day * 86_400);
            assert_eq!(days(y, m, d), day);
        }
    }

    #[test]
    fn bytes_that_were_taken_go_back() {
        let mut flow = Flow::default();
        flow.push(b"abc".to_vec());
        flow.push(b"def".to_vec());
        let mut two = [0; 2];
        assert_eq!((flow.take(&mut two), two), (2, *b"ab"));
        flow.unread(b"XY".to_vec());
        let mut all = [0; 9];
        assert_eq!((flow.take(&mut all), &all[..6], flow.len), (6, &b"XYcdef"[..], 0));
    }
}

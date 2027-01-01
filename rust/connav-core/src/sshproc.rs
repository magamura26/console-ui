//! The `ssh` process behind the panel of a site.
//!
//! `ssh -o BatchMode=yes [settings] [-l user] [-p port] [-i file] -s <host>
//! sftp` is started with `std::process::Command` from an argument list, never from a
//! shell string. The engine starts what it is given: the full path of the
//! program and its arguments. `ssh_args` makes the arguments of a site entry
//! and is the one place where its fields are checked; `apps/connav/core/
//! remote.py` calls it and finds the program (`core/programs.py`). For a
//! session that may be asked something (`askpass.rs`) the two first
//! arguments are `-o NumberOfPasswordPrompts=1`, and there is no `BatchMode`.
//! For a session over a shell of the host (`scpshell.rs`) they end with
//! `<host> sh` in the place of `-s <host> sftp` (`ssh_sh_args`).
//!
//! What a site entry may hold (`ssh_args`). Everything else is the business
//! of the user's own `~/.ssh/config`, which ssh reads: a host there can have
//! any name and any option.
//!
//! * host: ASCII letters, digits, `.`, `-`, `_` and `:`, 255 at the most, no
//!   `-` at the start. So it is no option, holds no blank, no control
//!   character and no `/`, and nothing a shell reads when the user's own
//!   configuration hands the name to a command (`ProxyCommand ... %h`). ssh
//!   takes no `--` before the host, so the check is what keeps it a host;
//! * user: ASCII letters, digits, `.`, `_`, `-`, `@` and `+`, 64 at the most,
//!   no `-` at the start; given to ssh as the value of `-l`;
//! * port: 1 to 65535, the value of `-p`;
//! * identity file: a full path of this machine (`/...`, on Windows a drive
//!   letter with `:\`), without a control character, a `%` or a `$`: ssh
//!   reads `%` and `${` in the value of `-i` as its own. On Windows a path
//!   that begins with two separators is refused: nobody picked a server.
//!
//! The settings of a site entry (ssh_config(5)), each one an option only when
//! it is not what ssh does without it. Every ssh for the entry gets them, also
//! one for a command or a shell (`remotesh.rs`):
//!
//! * compression, on: `-o Compression=yes`;
//! * keep-alive, 1 to `MAX_KEEP_ALIVE` seconds: `-o ServerAliveInterval=<n>`;
//!   0 is off. What is out of the range is refused;
//! * the agent, off: `-o IdentityAgent=none`, so ssh asks no agent for a key.
//!
//! There is no field for more options of ssh, and no text becomes one: an
//! option such as `ProxyCommand` runs a program.
//!
//! `BatchMode=yes`: ssh asks nothing. A key with a passphrase that no agent
//! holds, a host that wants a password and a host whose key is not known
//! fail, and what ssh says about it is what the user is shown. The variables
//! `SSH_ASKPASS` and `SSH_ASKPASS_REQUIRE` of ConNAV's own environment are
//! not handed to the process: it gets none, or those `askpass.rs` makes for
//! it, which name ConNAV's helper by its full path and nothing else. On
//! Windows it gets no console window, on Unix a process group of its own, so
//! a key of the terminal does not reach it.
//!
//! The arguments for a command or a shell on the host, whose ssh runs in a
//! terminal and is not started here, are made in `remotesh.rs`, with the
//! same checks of the entry.
//!
//! On Windows an ssh that was built for MSYS2 or Cygwin makes other arguments
//! of some. `sshbuild.rs` says which, and `start` refuses those for such a
//! build: ssh would look for another key file than the engine asks about.
//!
//! `version` asks a program for its version (`-V`), which says whether its
//! questions can be answered at all (`askpass::OLDEST`).
//!
//! The process (`Proc`). Its input is written under a lock, a whole packet at
//! a time. Its output is handed to the caller, who reads it on a thread of
//! its own (`sftp.rs`). What it writes to its error output is collected on a
//! thread here, the last `MESSAGES_KEPT` bytes of it, and `messages` gives it
//! cleaned: no control character, no escape sequence, no character that turns
//! the direction of a text. `end` closes the input, waits a moment for the
//! process to go by itself, ends it and waits until the system says it is
//! gone; dropping a `Proc` does the same. While a write is under way, which
//! a program that reads no more holds up for ever, the process is ended
//! without that moment, and the write fails. What the process started itself
//! (a `ProxyCommand` of the user's configuration) is not ended by this: it can
//! be the way of a shared connection that goes on in the background
//! (`ControlPersist`).
//!
//! `kill` and `end_all` are for an ssh that is not signed in. `kill` is the
//! end without that moment, `end_all` that of a process that is going by
//! itself. With both, what the process started goes too, and the two return
//! when all of it is gone, or after `REST_GOES`.
//!
//! * POSIX: `quiet` gives each process a group of its own, and whatever is
//!   still in that group is ended with one signal, while the process has not
//!   been waited for and the number of the group is no other's.
//! * Windows: `start` puts each process into a job of its own before it runs.
//!   No process but the helper of `askpass.rs` and the console is left when a
//!   helper is ended
//!   (`sys/job_windows.rs` has the order and why). `start` fails when there can
//!   be no job. When ConNAV dies, the system ends what is in the job; after
//!   `end` it does not. Nothing can be started outside the job, also not
//!   after `end`.
//!
//! What they do not reach:
//!
//! * on POSIX a process that left the group (`setsid`, as a shared connection
//!   in the background does). The `ProxyCommand` of such a shared connection
//!   is in the group still and goes, so that connection is lost with a connect
//!   that is given up;
//! * on Windows a process that a service of the system started for the ssh
//!   (WMI, the task scheduler): it is in no job of ours;
//! * on POSIX a process of another user (a `ProxyCommand` through `sudo`): no
//!   signal reaches it, and the wait for the group does not count it;
//! * on POSIX what an ssh started that has ended by itself, when this process
//!   was started with SIGCHLD ignored: the system waits for a child at once
//!   then, and nobody knows whose the number of the group is.

use std::collections::VecDeque;
use std::io::{Read, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::sshbuild;
use crate::sys;
use crate::text::Text;

/// Bytes of the error output that are kept: the last ones.
pub const MESSAGES_KEPT: usize = 64 * 1024;
/// How long `end` lets the process go by itself after its input closed.
const GRACE: Duration = Duration::from_millis(200);
/// How long `kill` and `end_all` wait for what a process started. (POSIX: who
/// has ended is there until its parent, or the first process, has waited for
/// it.)
const REST_GOES: Duration = Duration::from_secs(1);
/// How long `messages_at_end` waits for the last words of a process that has
/// ended: something it started may hold the pipe open for ever.
const LAST_WORDS: Duration = Duration::from_secs(1);
/// How long a program has to say its version.
const VERSION_TIME: Duration = Duration::from_secs(10);

/// Seconds between two signs of life at the most (`Site::keep_alive`).
pub const MAX_KEEP_ALIVE: u32 = 3600;

/// The fields of a site entry that become arguments of ssh. The default of
/// each setting is what ssh does by itself.
#[derive(Clone, Debug, Default)]
pub struct Site {
    pub host: Text,
    pub user: Option<Text>,
    pub port: Option<u32>,
    pub identity: Option<Text>,
    /// `Compression=yes`.
    pub compression: bool,
    /// `ServerAliveInterval`, seconds; 0: none is given.
    pub keep_alive: u32,
    /// `IdentityAgent=none`.
    pub no_agent: bool,
}

fn refused(what: &str) -> Error {
    Error::new(Code::InvalidArgument).with_detail(what)
}

fn ascii(text: &Text, also: &str) -> bool {
    text.chars().all(|c| char::from_u32(c).is_some_and(|c| c.is_ascii_alphanumeric() || also.contains(c)))
}

/// May a user of a site entry be this (module text)?
pub(crate) fn is_user(user: &str) -> bool {
    !user.is_empty() && user.len() <= 64 && !user.starts_with('-') && user.chars().all(|c| c.is_ascii_alphanumeric() || "._-@+".contains(c))
}

/// The arguments of ssh for a site entry (module text). Starts nothing.
/// `ask`: for a session that may be asked something (`askpass.rs`): ssh is
/// not told to ask nothing, and asks for a password once (ssh_config(5),
/// `NumberOfPasswordPrompts`).
pub fn ssh_args(site: &Site, ask: bool) -> Result<Vec<Text>> {
    let mut args: Vec<Text> = vec!["-o".into(), if ask { "NumberOfPasswordPrompts=1" } else { "BatchMode=yes" }.into()];
    args.extend(site_args(site)?);
    args.extend(["-s".into(), site.host.clone(), "sftp".into()]);
    Ok(args)
}

/// The same for a session over a shell of the host (`scpshell.rs`): its
/// command is the fixed word `sh`, and nothing of the entry is in it.
pub fn ssh_sh_args(site: &Site, ask: bool) -> Result<Vec<Text>> {
    let mut args = ssh_args(site, ask)?;
    args.truncate(args.len() - 3);
    args.extend([site.host.clone(), "sh".into()]);
    Ok(args)
}

/// The arguments every ssh for a site entry has: its settings, its user, port
/// and key file. The host is checked too, and is the caller's to put behind
/// them.
pub(crate) fn site_args(site: &Site) -> Result<Vec<Text>> {
    let dash = |text: &Text| text.as_bytes().first() == Some(&b'-');
    let host = &site.host;
    if host.is_empty() || host.len() > 255 || dash(host) || !ascii(host, ".-_:") {
        return Err(refused("host: letters, digits, '.', '-', '_' and ':', and no '-' at the start"));
    }
    if site.keep_alive > MAX_KEEP_ALIVE {
        return Err(refused("keep-alive: 0 (off) to 3600 seconds"));
    }
    let mut args: Vec<Text> = Vec::new();
    if site.compression {
        args.extend(["-o".into(), "Compression=yes".into()]);
    }
    if site.keep_alive > 0 {
        args.extend(["-o".into(), Text::from(format!("ServerAliveInterval={}", site.keep_alive))]);
    }
    if site.no_agent {
        args.extend(["-o".into(), "IdentityAgent=none".into()]);
    }
    if let Some(user) = &site.user {
        if !user.to_str().is_some_and(is_user) {
            return Err(refused("user: letters, digits, '.', '_', '-', '@' and '+', and no '-' at the start"));
        }
        args.extend(["-l".into(), user.clone()]);
    }
    if let Some(port) = site.port {
        if !(1..=65535).contains(&port) {
            return Err(refused("port: 1 to 65535"));
        }
        args.extend(["-p".into(), Text::from(port.to_string())]);
    }
    if let Some(file) = &site.identity {
        let odd = file.chars().any(|c| c < 0x20 || (0x7f..0xa0).contains(&c) || c == '%' as u32 || c == '$' as u32);
        if odd || !is_full_path(file) {
            return Err(refused("identity file: a full path of this machine without a control character, '%' or '$'"));
        }
        args.extend(["-i".into(), file.clone()]);
    }
    Ok(args)
}

/// Is it a full path of a disk of this machine, by its form?
fn is_full_path(path: &Text) -> bool {
    let b = path.as_bytes();
    if cfg!(windows) {
        b.len() > 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'\\' || b[2] == b'/')
    } else {
        b.len() > 1 && b[0] == b'/'
    }
}

/// The error output of the process, as far as it is kept.
#[derive(Default)]
struct Said {
    bytes: VecDeque<u8>,
    /// The pipe is closed: nothing more comes.
    ended: bool,
}

/// One process (module text).
pub struct Proc {
    child: Mutex<Option<Child>>,
    input: Mutex<Option<ChildStdin>>,
    said: Arc<(Mutex<Said>, Condvar)>,
    /// How the process ended, once that is known.
    status: Mutex<Option<String>>,
    pid: u32,
    #[cfg(windows)]
    job: sys::job::Job,
    /// The program that brings the questions of the process (`SSH_ASKPASS`).
    #[cfg(windows)]
    helper: Option<sys::job::Program>,
}

/// Is `program` one that is started: a full path, and no batch file?
pub fn check_program(program: &Text) -> Result<()> {
    if !is_full_path(program) {
        return Err(refused("the program is started by its full path").with_path(program));
    }
    if cfg!(windows) {
        let name = program.to_string_lossy().to_ascii_lowercase();
        if name.ends_with(".bat") || name.ends_with(".cmd") {
            return Err(refused("a batch file is not started").with_path(program));
        }
    }
    Ok(())
}

/// What every process of this module is started with (module text).
fn quiet(command: &mut Command) {
    command.env_remove("SSH_ASKPASS").env_remove("SSH_ASKPASS_REQUIRE").env_remove("SSH_ASKPASS_PROMPT");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW (Microsoft Learn, "Process Creation Flags")
        command.creation_flags(0x0800_0000);
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // (its number is that of the process: `end_group`)
        command.process_group(0);
    }
}

/// Has the process ended? On POSIX it is not waited for: until then the number
/// of its group is its own.
fn has_ended(process: &mut Child) -> std::io::Result<bool> {
    #[cfg(unix)]
    return sys::unix::has_ended(process.id());
    #[cfg(not(unix))]
    process.try_wait().map(|status| status.is_some())
}

/// A job with `child` in it, which was started suspended and runs from now on.
#[cfg(windows)]
fn in_a_job(child: &Child) -> Result<sys::job::Job> {
    let failed = |what: &'static str| move |e: std::io::Error| Error::from_io_bare(&e).with_detail(format!("{what}, and it is not run without one ({e})"));
    let job = sys::job::Job::new().map_err(failed("Windows gave no job object for the program"))?;
    job.hold(child).map_err(failed("the program cannot be put into a job object"))?;
    sys::job::resume(child).map_err(failed("the program in its job object does not start to run"))?;
    Ok(job)
}

/// What a program said of its version.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Version {
    /// The first line of it, cleaned, 200 characters at the most.
    pub text: String,
    /// The version of OpenSSH that it names; None: it names none.
    pub number: Option<(u32, u32)>,
}

/// The version of OpenSSH in what `ssh -V` says: `OpenSSH_9.6p1 Ubuntu-3,
/// OpenSSL 3.0.13`, from the Windows port `OpenSSH_for_Windows_9.5p1,
/// LibreSSL 3.8.2` (OpenSSH, `ssh.c`: `fprintf(stderr, "%s, %s\n",
/// SSH_RELEASE, SSH_OPENSSL_VERSION)`; `version.h`: `SSH_VERSION` is
/// `OpenSSH_` and the number).
pub fn parse_version(said: &str) -> Option<(u32, u32)> {
    let rest = &said[said.find("OpenSSH_")? + "OpenSSH_".len()..];
    let rest = rest.strip_prefix("for_Windows_").unwrap_or(rest);
    let number = |text: &str| -> Option<(u32, usize)> {
        let end = text.find(|c: char| !c.is_ascii_digit()).unwrap_or(text.len());
        (1..=4).contains(&end).then(|| text[..end].parse().ok()).flatten().map(|n| (n, end))
    };
    let (major, end) = number(rest)?;
    let (minor, _) = number(rest[end..].strip_prefix('.')?)?;
    Some((major, minor))
}

/// Starts `program -V`, a full path, and gives what it says in
/// `VERSION_TIME`: ssh writes its version to its error output and ends. A
/// program that is still there after that time is ended (`timed-out`).
pub fn version(program: &Text) -> Result<Version> {
    check_program(program)?;
    let mut command = Command::new(program.to_os()?);
    command.arg("-V").stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    quiet(&mut command);
    let mut child = command.spawn().map_err(|e| Error::from_io(&e, program))?;
    let pipes: [Option<Box<dyn Read + Send>>; 2] =
        [child.stdout.take().map(|pipe| Box::new(pipe) as Box<dyn Read + Send>), child.stderr.take().map(|pipe| Box::new(pipe) as Box<dyn Read + Send>)];
    let (send, got) = std::sync::mpsc::channel();
    let mut threads = Ok(());
    for (which, pipe) in pipes.into_iter().enumerate() {
        let (Some(mut pipe), send) = (pipe, send.clone()) else { continue };
        let read = move || {
            let mut buf = vec![0u8; 4096];
            let mut n = 0;
            while n < buf.len() {
                match pipe.read(&mut buf[n..]) {
                    Ok(0) | Err(_) => break,
                    Ok(more) => n += more,
                }
            }
            buf.truncate(n);
            let _ = send.send((which, buf));
        };
        threads = threads.and(sys::spawn("ssh-version", read));
    }
    drop(send);
    let until = Instant::now() + VERSION_TIME;
    let ended = loop {
        match child.try_wait() {
            Ok(Some(_)) => break threads.is_ok(),
            Ok(None) if threads.is_ok() && Instant::now() < until => std::thread::sleep(Duration::from_millis(10)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break false;
            }
        }
    };
    if let Err(e) = threads {
        return Err(Error::from_io_bare(&e).with_detail("cannot start a thread"));
    }
    if !ended {
        return Err(Error::new(Code::TimedOut).with_path(program).with_detail("the program did not say its version in time"));
    }
    let mut said = [Vec::new(), Vec::new()];
    while let Ok((which, bytes)) = got.recv_timeout(LAST_WORDS) {
        said[which] = bytes;
    }
    let text = clean(&[&said[1][..], b"\n", &said[0][..]].concat());
    let first: String = text.lines().find(|line| !line.trim().is_empty()).unwrap_or("").chars().take(200).collect();
    Ok(Version { number: parse_version(&text), text: first })
}

/// Starts `program`, a full path, with `args`, and with the variables `env`
/// besides those of this process. The second value is its output: the
/// caller reads it.
pub fn start(program: &Text, args: &[Text], env: &[(&'static str, std::ffi::OsString)]) -> Result<(Proc, ChildStdout)> {
    check_program(program)?;
    sshbuild::check_args(program, args)?;
    let mut command = Command::new(program.to_os()?);
    for arg in args {
        command.arg(arg.to_os()?);
    }
    command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    quiet(&mut command);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW, as `quiet` has it, and CREATE_SUSPENDED
        command.creation_flags(0x0800_0004);
    }
    for (name, value) in env {
        command.env(name, value);
    }
    // (here, and not when it is to be ended: it looks at a disk)
    #[cfg(windows)]
    let helper = env.iter().find(|(name, _)| *name == "SSH_ASKPASS").map(|(_, path)| sys::job::Program::new(path.as_ref()));
    let mut child = command.spawn().map_err(|e| Error::from_io(&e, program))?;
    #[cfg(windows)]
    let job = in_a_job(&child).map_err(|e| {
        // (it did nothing yet)
        let _ = child.kill();
        let _ = child.wait();
        e.with_path(program)
    })?;
    let pid = child.id();
    let (input, output, errors) = (child.stdin.take(), child.stdout.take(), child.stderr.take());
    let said = Arc::new((Mutex::new(Said::default()), Condvar::new()));
    let proc = Proc {
        child: Mutex::new(Some(child)),
        input: Mutex::new(input),
        said: said.clone(),
        status: Mutex::new(None),
        pid,
        #[cfg(windows)]
        job,
        #[cfg(windows)]
        helper,
    };
    let (Some(output), Some(mut errors)) = (output, errors) else {
        proc.kill();
        return Err(Error::new(Code::Internal).with_detail("a process without its pipes"));
    };
    let collect = move || {
        let mut buf = [0u8; 4096];
        loop {
            let n = match errors.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => n,
            };
            let mut said = lock(&said.0);
            said.bytes.extend(&buf[..n]);
            let over = said.bytes.len().saturating_sub(MESSAGES_KEPT);
            said.bytes.drain(..over);
        }
        lock(&said.0).ended = true;
        said.1.notify_all();
    };
    if let Err(e) = sys::spawn("ssh-messages", collect) {
        // (it runs and is not signed in)
        proc.kill();
        return Err(Error::from_io_bare(&e).with_detail("cannot start a thread"));
    }
    Ok((proc, output))
}

impl Proc {
    /// The number the system has for the process.
    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// All of `bytes` to the input of the process, as one piece.
    pub fn write(&self, bytes: &[u8]) -> std::io::Result<()> {
        let mut input = lock(&self.input);
        let Some(pipe) = input.as_mut() else {
            return Err(std::io::ErrorKind::BrokenPipe.into());
        };
        pipe.write_all(bytes)?;
        pipe.flush()
    }

    /// What the process wrote to its error output, cleaned (`clean`).
    pub fn messages(&self) -> String {
        let said = lock(&self.said.0);
        let (a, b) = said.bytes.as_slices();
        clean(&[a, b].concat())
    }

    /// `messages` of a process that has ended, with its last words.
    pub fn messages_at_end(&self) -> String {
        let until = Instant::now() + LAST_WORDS;
        let mut said = lock(&self.said.0);
        while !said.ended {
            let Some(left) = until.checked_duration_since(Instant::now()).filter(|left| !left.is_zero()) else { break };
            said = self.said.1.wait_timeout(said, left).map(|(guard, _)| guard).unwrap_or_else(|poisoned| poisoned.into_inner().0);
        }
        drop(said);
        self.messages()
    }

    /// Is the process still there? One that is not is still to be ended
    /// (`end`, `end_all`, `kill`).
    pub fn running(&self) -> bool {
        // (an error: it is no child any more, the system has waited for it)
        lock(&self.child).as_mut().is_some_and(|process| matches!(has_ended(process), Ok(false)))
    }

    /// How the process ended, as the system words it; None before `end`,
    /// `end_all` or `kill`.
    pub fn status(&self) -> Option<String> {
        lock(&self.status).clone()
    }

    /// Ends the process and what it started (module text) at once: nothing
    /// they are told or not told any more makes them do anything. Returns when
    /// they are gone.
    pub fn kill(&self) {
        let process = lock(&self.child).take();
        if let Some(process) = process {
            self.finish(process, Duration::ZERO, true);
        }
        self.end();
    }

    /// Ends the process (module text). Returns when it is gone.
    pub fn end(&self) {
        self.close(false);
    }

    /// `end`, and what the process started goes with it (module text).
    pub fn end_all(&self) {
        self.close(true);
    }

    fn close(&self, all: bool) {
        // The end of its input is the way ssh is told to go. A write that
        // is under way holds the input, perhaps for ever (a program that
        // reads no more): then the process is ended at once, and the write
        // fails.
        let closed = match self.input.try_lock() {
            Ok(mut input) => {
                drop(input.take());
                true
            }
            Err(std::sync::TryLockError::Poisoned(poisoned)) => {
                drop(poisoned.into_inner().take());
                true
            }
            Err(std::sync::TryLockError::WouldBlock) => false,
        };
        let process = lock(&self.child).take();
        if let Some(process) = process {
            self.finish(process, if closed { GRACE } else { Duration::ZERO }, all);
        }
    }

    /// The end of the process, which has `grace` to go by itself. `all`: also
    /// of what it started.
    fn finish(&self, mut process: Child, grace: Duration, all: bool) {
        let until = Instant::now() + grace;
        while matches!(has_ended(&mut process), Ok(false)) && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(5));
        }
        let rest_until = Instant::now() + REST_GOES;
        // (before anybody waits for it: the number of the group is free then)
        #[cfg(unix)]
        let group = all && sys::unix::end_group(process.id()).is_ok();
        #[cfg(windows)]
        if all {
            self.job.end_all(self.helper.as_ref(), rest_until);
        }
        let status = match process.try_wait() {
            Ok(Some(status)) => Some(status),
            // (it is no child any more: its number can be another's, and nobody
            // is there to be waited for)
            Err(_) if cfg!(unix) => None,
            _ => {
                // (also after a signal to its group: it can have left that)
                let _ = process.kill();
                process.wait().ok()
            }
        };
        *lock(&self.status) = status.map(|s| s.to_string());
        #[cfg(unix)]
        while group && sys::unix::group_is_there(process.id()) && Instant::now() < rest_until {
            std::thread::sleep(Duration::from_millis(2));
        }
        #[cfg(windows)]
        if !all {
            // (it goes with `self`, and what the process started stays)
            let _ = self.job.let_go();
        }
    }
}

impl Drop for Proc {
    fn drop(&mut self) {
        self.end();
    }
}

/// What a program wrote, as a text that can be shown: bytes that are no
/// UTF-8 become U+FFFD, an escape sequence of a terminal goes as a whole, a
/// tab is a blank, and every other control character but the line feed goes,
/// as do the characters that turn the direction of a text or have no width.
pub fn clean(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\u{1b}' => match chars.peek() {
                // CSI: parameters, then one final byte
                Some('[') => {
                    chars.next();
                    while let Some(c) = chars.next() {
                        if ('\u{40}'..='\u{7e}').contains(&c) {
                            break;
                        }
                    }
                }
                // OSC: up to BEL or ESC \
                Some(']') => {
                    chars.next();
                    while let Some(c) = chars.next() {
                        if c == '\u{7}' || (c == '\u{1b}' && chars.next_if_eq(&'\\').is_some()) {
                            break;
                        }
                    }
                }
                _ => {}
            },
            '\n' => out.push('\n'),
            '\t' => out.push(' '),
            c if c.is_control() => {}
            '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2060}'..='\u{2069}' | '\u{feff}' => {}
            c => out.push(c),
        }
    }
    out.trim_matches('\n').to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn site(host: &str) -> Site {
        Site { host: host.into(), ..Site::default() }
    }

    fn words(args: &[Text]) -> Vec<String> {
        args.iter().map(|a| a.to_string_lossy()).collect()
    }

    /// A shell that starts a `sleep` and then does `then`, and the number of
    /// that `sleep`, which has the output of the shell open.
    #[cfg(unix)]
    fn with_a_child(then: &str) -> (Proc, ChildStdout, u32) {
        let (proc, mut output) = start(&"/bin/sh".into(), &["-c".into(), format!("sleep 5 & echo $!; {then}").as_str().into()], &[]).unwrap();
        let mut line = Vec::new();
        let mut byte = [0u8];
        while output.read(&mut byte).unwrap() == 1 && byte[0] != b'\n' {
            line.push(byte[0]);
        }
        (proc, output, String::from_utf8(line).unwrap().parse().unwrap())
    }

    #[cfg(unix)]
    fn is_there(pid: u32) -> bool {
        std::process::Command::new("/bin/sh").args(["-c", &format!("kill -0 {pid}")]).stderr(Stdio::null()).status().unwrap().success()
    }

    #[cfg(unix)]
    #[test]
    fn what_the_process_started_goes_with_a_kill_and_not_with_an_end() {
        let (proc, mut output, child) = with_a_child("wait");
        assert!(proc.running() && is_there(child) && sys::unix::group_is_there(proc.pid()));
        proc.kill();
        assert!(!proc.running() && !is_there(child) && !sys::unix::group_is_there(proc.pid()));
        assert!(proc.status().unwrap().contains('9'), "{:?}", proc.status());
        assert_eq!(output.read(&mut [0]).unwrap(), 0);
        // one that goes when its input ends: how it went is known
        let (proc, _output, child) = with_a_child("read x; exit 7");
        proc.end_all();
        assert!(!is_there(child) && !sys::unix::group_is_there(proc.pid()));
        assert!(proc.status().unwrap().contains('7'), "{:?}", proc.status());
        // one that has gone by itself, and somebody looked
        let (proc, _output, child) = with_a_child("exit 7");
        while proc.running() {
            std::thread::sleep(Duration::from_millis(2));
        }
        assert!(is_there(child));
        proc.kill();
        assert!(!is_there(child) && proc.status().unwrap().contains('7'));
        // the end of an open session leaves the rest alone, and so does whoever
        // comes after somebody waited for the process
        let (proc, _output, child) = with_a_child("read x");
        proc.end();
        proc.kill();
        proc.end_all();
        assert!(is_there(child) && sys::unix::group_is_there(proc.pid()));
        assert!(sys::unix::end_group(proc.pid()).is_err() && is_there(child));
    }

    /// SIGCHLD ignored, as a parent can hand it on: the system waits for each
    /// child, and its number is free at once. The test is a program of its own,
    /// since the signal is the matter of a whole process.
    #[cfg(unix)]
    #[test]
    fn a_child_that_the_system_waited_for_is_not_signalled() {
        const INSIDE: &str = "CONNAV_TEST_NO_SIGCHLD";
        if std::env::var_os(INSIDE).is_none() {
            let name = "sshproc::tests::a_child_that_the_system_waited_for_is_not_signalled";
            let out = Command::new("/bin/sh").args(["-c", "trap '' CHLD; exec \"$0\" \"$@\""]).arg(std::env::current_exe().unwrap()).args(["--exact", name]).env(INSIDE, "1").output().unwrap();
            assert!(out.status.success() && String::from_utf8_lossy(&out.stdout).contains("1 passed"), "{}", String::from_utf8_lossy(&out.stdout));
            return;
        }
        let there = |pid: u32| std::path::Path::new(&format!("/proc/{pid}")).exists();
        let (proc, _output, child) = with_a_child("exit 7");
        while proc.running() {
            std::thread::sleep(Duration::from_millis(2));
        }
        // how it ended is lost, and what it started cannot be told from others
        proc.kill();
        assert_eq!((proc.status(), sys::unix::has_ended(proc.pid()).is_err()), (None, true));
        assert!(!cfg!(target_os = "linux") || there(child));
        // one that still runs is a child, and all of it goes
        let (proc, _output, child) = with_a_child("wait");
        proc.kill();
        assert!(!proc.running() && !there(child) && !sys::unix::group_is_there(proc.pid()));
    }

    /// A process that went to another group is ended by itself, and nobody waits
    /// for one that no signal has reached.
    #[cfg(unix)]
    #[test]
    fn a_process_that_left_its_group_is_ended_too() {
        const GROUP: &str = "CONNAV_TEST_GROUP";
        let name = "sshproc::tests::a_process_that_left_its_group_is_ended_too";
        if let Ok(group) = std::env::var(GROUP) {
            // (the first process: one it started stays in the group)
            let child = Command::new("/bin/sleep").arg("20").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
            sys::unix::tests::join_group(group.parse().unwrap()).unwrap();
            println!("\nstarted {}", child.id());
            std::thread::sleep(Duration::from_secs(20));
            return;
        }
        let exe = Text::from_os(std::env::current_exe().unwrap().as_os_str());
        let group = sys::unix::tests::own_group();
        let (proc, mut output) = start(&exe, &["--exact", name, "--nocapture"].map(Text::from), &[(GROUP, group.to_string().into())]).unwrap();
        let child = started(&mut output)[0];
        assert!(proc.running() && is_there(child) && sys::unix::group_is_there(proc.pid()));
        let began = Instant::now();
        proc.kill();
        assert!(began.elapsed() < Duration::from_secs(5), "{:?}", began.elapsed());
        assert!(!proc.running() && !is_there(child) && proc.status().unwrap().contains('9'), "{:?}", proc.status());
    }

    /// The numbers in the line "started ..." of a stand-in.
    fn started(output: &mut ChildStdout) -> Vec<u32> {
        let (mut said, mut byte) = (Vec::new(), [0u8]);
        loop {
            assert_eq!(output.read(&mut byte).unwrap(), 1, "{}", String::from_utf8_lossy(&said));
            said.push(byte[0]);
            let line = said.strip_suffix(b"\n").map(|all| String::from_utf8_lossy(all.rsplit(|b| *b == b'\n').next().unwrap()).into_owned());
            if let Some(ids) = line.as_deref().and_then(|line| line.strip_prefix("started ")) {
                return ids.split_whitespace().map(|id| id.parse().unwrap()).collect();
            }
        }
    }

    /// What `STAND_IN` says is done by this program when it is started again.
    #[cfg(windows)]
    const STAND_IN: &str = "CONNAV_TEST_STAND_IN";

    /// The program of the tests of jobs, no test by itself. "waits": is there
    /// for a while. "first": starts the program `CONNAV_TEST_HELPER`, then
    /// itself again, both to wait, says their numbers, and ends with 7 when its
    /// input ends. "dies": the same, at once. "ran": makes the file
    /// `CONNAV_TEST_HELPER`. "cygwin": waits for a byte, then does as a program
    /// of Cygwin: asks its job, and starts itself again ("asks") outside when
    /// that is allowed. "insists": starts it outside without a look, and ends
    /// with the number of the error. "asks": a second ssh. It starts the helper,
    /// says both numbers, and when the helper goes without an answer it writes
    /// that into the file `helper.exe.heard`.
    #[cfg(windows)]
    #[test]
    fn a_stand_in() {
        let Ok(what) = std::env::var(STAND_IN) else { return };
        let other = std::path::PathBuf::from(std::env::var_os("CONNAV_TEST_HELPER").unwrap());
        match what.as_str() {
            "waits" => std::thread::sleep(Duration::from_secs(20)),
            "ran" => std::fs::write(other, b"").unwrap(),
            "cygwin" | "insists" => {
                use std::os::windows::process::CommandExt;
                std::io::stdin().read_exact(&mut [0]).unwrap();
                let outside = what == "insists" || sys::job::tests::a_way_out();
                // CREATE_BREAKAWAY_FROM_JOB, and CREATE_NO_WINDOW: a console of its
                // own, since the one of this process is in the job
                let flags = if outside { 0x0900_0000 } else { 0 };
                let child = Command::new(std::env::current_exe().unwrap()).args(AGAIN).env(STAND_IN, "asks").stdin(Stdio::null()).creation_flags(flags).spawn();
                match child {
                    Ok(mut child) => drop(child.wait()),
                    Err(e) => std::process::exit(e.raw_os_error().unwrap()),
                }
            }
            "asks" => {
                let mut helper = Command::new(&other).args(AGAIN).env(STAND_IN, "waits").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
                println!("\nstarted {} {}", helper.id(), std::process::id());
                helper.wait().unwrap();
                std::fs::write(other.with_extension("exe.heard"), b"an empty answer").unwrap();
            }
            _ => {
                let started = [other, std::env::current_exe().unwrap()].map(|program| {
                    let child = Command::new(program).args(AGAIN).env(STAND_IN, "waits").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
                    // (so that the times at which the two were made differ)
                    std::thread::sleep(Duration::from_millis(40));
                    child.id().to_string()
                });
                println!("\nstarted {}", started.join(" "));
                if what == "first" {
                    let _ = std::io::stdin().read(&mut [0]);
                }
                std::process::exit(7);
            }
        }
    }

    #[cfg(windows)]
    const AGAIN: [&str; 3] = ["--exact", "sshproc::tests::a_stand_in", "--nocapture"];

    #[cfg(windows)]
    fn stand_in(what: &str, other: &std::path::Path) -> Result<(Proc, ChildStdout)> {
        let exe = Text::from_os(std::env::current_exe().unwrap().as_os_str());
        start(&exe, &AGAIN.map(Text::from), &[(STAND_IN, what.into()), ("CONNAV_TEST_HELPER", other.into()), ("SSH_ASKPASS", other.into())])
    }

    /// A stand-in, the helper and the other program it started.
    #[cfg(windows)]
    fn with_two(what: &str, helper: &std::path::Path) -> (Proc, ChildStdout, [sys::job::tests::Watched; 2]) {
        let (proc, mut output) = stand_in(what, helper).unwrap();
        let ids = started(&mut output);
        (proc, output, [sys::job::tests::Watched::new(ids[0]), sys::job::tests::Watched::new(ids[1])])
    }

    #[cfg(windows)]
    #[test]
    fn no_program_runs_when_its_helper_goes() {
        let t = crate::testutil::TempTree::new("job");
        // the same program under another path: the image is what tells a helper
        let helper = t.native("helper.exe");
        std::fs::copy(std::env::current_exe().unwrap(), &helper).unwrap();
        for what in ["first", "dies"] {
            let (proc, _output, [asks, second]) = with_two(what, &helper);
            while what == "dies" && proc.running() {
                std::thread::sleep(Duration::from_millis(2));
            }
            assert!(asks.is_there() && second.is_there());
            let consoles = proc.job.consoles();
            let started = Instant::now();
            proc.kill();
            println!("{what}: ended in {:?}", started.elapsed());
            assert!(!proc.running() && !asks.is_there() && !second.is_there());
            // the helper is the older one, and went after the other all the same
            assert!(asks.times().0 < second.times().0 && second.times().1 < asks.times().1, "{:?} {:?}", asks.times(), second.times());
            // and so did the console, which would have taken the helper with it
            assert_eq!(consoles.len(), 1);
            assert!(!consoles[0].is_there() && consoles[0].times().0 < second.times().0 && second.times().1 < consoles[0].times().1);
            assert_eq!(proc.status().unwrap().contains('7'), what == "dies", "{:?}", proc.status());
        }
        // one that goes when its input ends: how it went is known
        let (proc, _output, [asks, second]) = with_two("first", &helper);
        proc.end_all();
        assert!(!asks.is_there() && !second.is_there() && proc.status().unwrap().contains('7'), "{:?}", proc.status());
        // the end of an open session leaves the rest alone, also when the job goes
        let (proc, _output, [asks, second]) = with_two("first", &helper);
        proc.end();
        drop(proc);
        std::thread::sleep(Duration::from_millis(100));
        assert!(asks.is_there() && second.is_there());
        // (`Watched` ends them, and the file of the helper is free again)
        drop((asks, second));
        let until = Instant::now() + Duration::from_secs(10);
        while std::fs::remove_file(&helper).is_err() && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    /// An ssh of Cygwin starts the second one outside its job when the job
    /// allows that: then the second one is not reached, and hears of an empty
    /// answer. The job of `start` does not allow it.
    #[cfg(windows)]
    #[test]
    fn nothing_is_started_outside_the_job() {
        let t = crate::testutil::TempTree::new("way-out");
        let helper = t.native("helper.exe");
        let heard = t.native("helper.exe.heard");
        std::fs::copy(std::env::current_exe().unwrap(), &helper).unwrap();
        let waits = |what: &dyn Fn() -> bool| {
            let until = Instant::now() + Duration::from_secs(10);
            while !what() && Instant::now() < until {
                std::thread::sleep(Duration::from_millis(5));
            }
            what()
        };
        for way_out in [true, false] {
            let (proc, mut output) = stand_in("cygwin", &helper).unwrap();
            if way_out {
                proc.job.with_a_way_out();
            }
            proc.write(b"\n").unwrap();
            let [asks, second] = <[u32; 2]>::try_from(started(&mut output)).unwrap().map(sys::job::tests::Watched::new);
            assert!(asks.is_there() && second.is_there() && !heard.exists());
            proc.kill();
            assert!(!proc.running());
            assert_eq!((asks.is_there(), second.is_there()), (way_out, way_out));
            // the helper's side is told now: it goes without an answer
            drop(asks);
            if way_out {
                assert!(waits(&|| heard.exists() && !second.is_there()));
                std::fs::remove_file(&heard).unwrap();
            } else {
                std::thread::sleep(Duration::from_millis(300));
                assert!(!heard.exists());
            }
        }
        // one that does not look is refused by the system (ERROR_ACCESS_DENIED), also after `let_go`
        for let_go in [false, true] {
            let (proc, mut output) = stand_in("insists", &helper).unwrap();
            if let_go {
                proc.job.let_go().unwrap();
            }
            proc.write(b"\n").unwrap();
            output.read_to_end(&mut Vec::new()).unwrap();
            proc.end();
            assert!(proc.status().unwrap().ends_with(": 5"), "{:?}", proc.status());
        }
        assert!(waits(&|| std::fs::remove_file(&helper).is_ok() || !helper.exists()));
    }

    #[cfg(windows)]
    #[test]
    fn a_program_runs_in_its_job_or_not_at_all() {
        let t = crate::testutil::TempTree::new("no-job");
        let ran = t.native("ran");
        for step in ["new", "hold", "resume"] {
            sys::job::REFUSE.set(step);
            let e = stand_in("ran", &ran).err().expect(step);
            sys::job::REFUSE.set("");
            assert!(e.detail.as_deref().unwrap().contains("job object") && e.path.is_some(), "{step}: {e}");
        }
        std::thread::sleep(Duration::from_millis(500));
        assert!(!ran.exists());
        let (proc, mut output) = stand_in("ran", &ran).unwrap();
        output.read_to_end(&mut Vec::new()).unwrap();
        proc.end();
        assert!(ran.exists());
    }

    #[test]
    fn the_arguments_of_a_site_entry() {
        assert_eq!(words(&ssh_args(&site("HOST"), false).unwrap()), ["-o", "BatchMode=yes", "-s", "HOST", "sftp"]);
        let file = if cfg!(windows) { "C:\\keys\\id one" } else { "/keys/id one" };
        let full = Site { host: "HOST".into(), user: Some("me".into()), port: Some(2222), identity: Some(file.into()), ..Site::default() };
        assert_eq!(words(&ssh_args(&full, false).unwrap()), ["-o", "BatchMode=yes", "-l", "me", "-p", "2222", "-i", file, "-s", "HOST", "sftp"]);
        // a session that may be asked something: no `BatchMode`, one question for a password
        assert_eq!(words(&ssh_args(&site("HOST"), true).unwrap()), ["-o", "NumberOfPasswordPrompts=1", "-s", "HOST", "sftp"]);
        assert_eq!(words(&ssh_args(&full, true).unwrap()), ["-o", "NumberOfPasswordPrompts=1", "-l", "me", "-p", "2222", "-i", file, "-s", "HOST", "sftp"]);
    }

    #[test]
    fn the_settings_of_a_site_entry() {
        let of = |site: Site| words(&site_args(&site).unwrap());
        let me = || Site { user: Some("me".into()), ..site("HOST") };
        assert_eq!(of(me()), ["-l", "me"]);
        assert_eq!(of(Site { compression: true, ..me() }), ["-o", "Compression=yes", "-l", "me"]);
        assert_eq!(of(Site { keep_alive: 1, ..me() }), ["-o", "ServerAliveInterval=1", "-l", "me"]);
        assert_eq!(of(Site { keep_alive: 3600, ..me() }), ["-o", "ServerAliveInterval=3600", "-l", "me"]);
        assert_eq!(of(Site { no_agent: true, ..me() }), ["-o", "IdentityAgent=none", "-l", "me"]);
        let all = Site { compression: true, keep_alive: 30, no_agent: true, ..me() };
        let settings = ["-o", "Compression=yes", "-o", "ServerAliveInterval=30", "-o", "IdentityAgent=none", "-l", "me"];
        // every kind of child has them: a session of either kind, a shell and a command
        let shell = crate::remotesh::ssh_shell_args(&all, &"/srv".into(), false).unwrap();
        let line = crate::remotesh::ssh_exec_args(&all, &"/srv".into(), &"ls".into(), false).unwrap();
        for (args, before) in [(ssh_args(&all, false), 2), (ssh_sh_args(&all, true), 2), (Ok(shell), 1), (Ok(line), 1)] {
            assert_eq!(words(&args.unwrap())[before..before + settings.len()], settings);
        }
        // the build of ssh that reads its arguments by its own rules takes them as they are
        assert!(crate::sshbuild::check_kept(&ssh_args(&all, true).unwrap()).is_ok());
        // out of the range: refused, and not the nearest one that is in it
        for keep_alive in [3601, u32::MAX] {
            let e = site_args(&Site { keep_alive, ..me() }).unwrap_err();
            assert_eq!((e.code, e.detail.as_deref()), (Code::InvalidArgument, Some("keep-alive: 0 (off) to 3600 seconds")));
        }
    }

    #[test]
    fn the_version_in_the_words_of_ssh() {
        for (said, number) in [
            ("OpenSSH_9.6p1 Ubuntu-3ubuntu13.5, OpenSSL 3.0.13 30 Jan 2024", Some((9, 6))),
            ("OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2", Some((9, 5))),
            ("OpenSSH_for_Windows_8.1p1, LibreSSL 3.0.2", Some((8, 1))),
            ("OpenSSH_8.4", Some((8, 4))),
            ("OpenSSH_8.4p1 Debian-5+deb11u3, OpenSSL 1.1.1w  11 Sep 2023", Some((8, 4))),
            ("OpenSSH_8.5p1, OpenSSL 1.1.1k  25 Mar 2021", Some((8, 5))),
            ("OpenSSH_for_Windows_8.6p1, LibreSSL 3.3.3", Some((8, 6))),
            ("OpenSSH_10.0p2, OpenSSL 3.5.0", Some((10, 0))),
            ("warning: something\nOpenSSH_8.3p1, OpenSSL 1.1.1", Some((8, 3))),
            ("OpenSSH_", None),
            ("OpenSSH_9", None),
            ("OpenSSH_9.x", None),
            ("OpenSSH_99999.1", None),
            ("Python 3.14.0", None),
            ("", None),
        ] {
            assert_eq!(parse_version(said), number, "{said}");
        }
        // 8.4 can hand its questions to a program, but does not mark those of a server
        assert!((8, 4) < crate::askpass::OLDEST && (8, 5) >= crate::askpass::OLDEST && (10, 0) >= crate::askpass::OLDEST);
    }

    #[test]
    fn what_a_site_entry_may_not_hold() {
        let bad = |s: Site| {
            assert_eq!(ssh_args(&s, false).unwrap_err().code, Code::InvalidArgument, "{s:?}");
            assert_eq!(ssh_args(&s, true).unwrap_err().code, Code::InvalidArgument, "{s:?}");
        };
        for host in ["", "-oProxyCommand=x", "a b", "a\tb", "a/b", "a\u{7}", "a;b", "a$(b)", "a`b`", "h\u{f6}st", "a%h", "a\nb"] {
            bad(site(host));
        }
        for user in ["", "-l", "a b", "a;b", "a\u{1b}", "a/b"] {
            bad(Site { user: Some(user.into()), ..site("HOST") });
        }
        for port in [0, 65536, u32::MAX] {
            bad(Site { port: Some(port), ..site("HOST") });
        }
        let files: &[&str] = if cfg!(windows) {
            &["", "id", "-i", "C:id", "C:\\a%b", "C:\\a$b", "C:\\a\u{1}b", "/keys/id"]
        } else {
            &["", "id", "-i", "~/id", "/a%b", "/a${b}", "/a\u{1}b", "C:\\keys\\id"]
        };
        for file in files {
            bad(Site { identity: Some((*file).into()), ..site("HOST") });
        }
    }

    #[test]
    fn messages_are_cleaned() {
        assert_eq!(clean(b"Permission denied (publickey).\r\n"), "Permission denied (publickey).");
        assert_eq!(clean(b"\x1b[31mred\x1b[0m \x1b]0;title\x07and\tmore\x00\x08\nline 2\n\n"), "red and more\nline 2");
        assert_eq!(clean("a\u{202e}b\u{200b}c\u{9b}d".as_bytes()), "abcd");
        assert_eq!(clean(b"no \xff text"), "no \u{fffd} text");
    }

    #[test]
    fn only_a_full_path_is_started() {
        for program in ["ssh", "./ssh", "bin/ssh", ""] {
            assert_eq!(start(&program.into(), &[], &[]).err().map(|e| e.code), Some(Code::InvalidArgument), "{program}");
            assert_eq!(version(&program.into()).err().map(|e| e.code), Some(Code::InvalidArgument), "{program}");
        }
    }
}

//! The program ssh starts when it has a question: `connav-askpass <question>`.
//!
//! ConNAV's engine starts ssh with `SSH_ASKPASS` set to the full path of
//! this program and `SSH_ASKPASS_REQUIRE=force` (`rust/connav-core/src/
//! askpass.rs`). OpenSSH then starts it for every question it has, with the
//! question as the one argument, reads the answer from its output up to the
//! first line end, and takes an exit status other than 0 for "no answer"
//! (OpenSSH, `readpass.c`, `ssh_askpass`: `execlp(askpass, askpass, msg,
//! (char *)NULL)`, the answer is read into `char buf[1024]`, and
//! `buf[strcspn(buf, "\r\n")] = '\0'`; the Windows port,
//! `PowerShell/openssh-portable`, `readpass.c`, starts it with
//! `posix_spawnp` and the same argument list). With the variable
//! `SSH_ASKPASS_PROMPT` ssh says what kind of question it is: `confirm` for
//! one that wants a yes, `none` for words that want no answer
//! (`readpass.c`, `ask_permission` and `notify_start`).
//!
//! This program knows nothing and decides nothing. It takes the question to
//! the engine over the engine's local channel and prints what comes back:
//!
//! * `CONNAV_ASKPASS_CHANNEL` names the channel. On Windows a named pipe of
//!   this machine, `\\.\pipe\connav-askpass-<32 hex digits>`; elsewhere a
//!   socket `<folder>/connav-askpass-<32 hex digits>/s`. A name of another
//!   form is not opened: nothing leads this program to a place somebody
//!   else picked.
//! * `CONNAV_ASKPASS_TOKEN` is the token of this one ssh: 64 hex digits. The
//!   engine answers nobody who does not send it.
//!
//! What is sent: the line `connav-askpass 1`, the token, the value of
//! `SSH_ASKPASS_PROMPT` (an empty line without one), the length of the
//! question in bytes as a number, each with a line feed, then the question.
//! What comes back: `+`, two bytes of length (the higher one first) and
//! the answer; or `-`: there is none. Anything else is no answer.
//!
//! It reads no file and takes no option. Without the two variables, with
//! another number of arguments than one, with a channel that is not there
//! or an engine that gives no answer, it prints nothing and ends with 1. An
//! answer is printed with a line feed after it, and the program ends with 0.
//!
//! On Windows it is a program without a console of its own: ssh has none
//! either (the engine starts it without a window), and a console program
//! that starts there would get a new window for a moment.

#![cfg_attr(windows, windows_subsystem = "windows")]

use std::io::{Read, Write};

/// Bytes of a question at the most; the engine takes no more either.
const MAX_QUESTION: usize = 16 * 1024;
/// Bytes of an answer at the most: what OpenSSH reads (`readpass.c`, 1024
/// with the end mark).
const MAX_ANSWER: usize = 1023;
const CHANNEL: &str = "CONNAV_ASKPASS_CHANNEL";
const TOKEN: &str = "CONNAV_ASKPASS_TOKEN";
const HINT: &str = "SSH_ASKPASS_PROMPT";
/// What the name of a channel has after its folder, before the 32 digits.
const NAME: &str = "connav-askpass-";

fn main() {
    let code = match answer() {
        Some(mut answer) => {
            let mut out = std::io::stdout();
            let done = out.write_all(&answer).and_then(|()| out.write_all(b"\n")).and_then(|()| out.flush());
            wipe(&mut answer);
            i32::from(done.is_err())
        }
        None => 1,
    };
    std::process::exit(code);
}

/// Zeroes, as far as this program can say: the process ends right after.
fn wipe(bytes: &mut [u8]) {
    for b in bytes.iter_mut() {
        *b = 0;
    }
    std::hint::black_box(bytes);
}

fn is_hex(text: &str, len: usize) -> bool {
    text.len() == len && text.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

/// The question, as the bytes ssh gave.
fn question() -> Option<Vec<u8>> {
    let mut args = std::env::args_os().skip(1);
    let (Some(only), None) = (args.next(), args.next()) else { return None };
    #[cfg(unix)]
    let bytes = {
        use std::os::unix::ffi::OsStringExt;
        only.into_vec()
    };
    #[cfg(not(unix))]
    let bytes = only.to_string_lossy().into_owned().into_bytes();
    (bytes.len() <= MAX_QUESTION).then_some(bytes)
}

fn answer() -> Option<Vec<u8>> {
    let question = question()?;
    let channel = std::env::var(CHANNEL).ok()?;
    let token = std::env::var(TOKEN).ok()?;
    if !is_hex(&token, 64) {
        return None;
    }
    // (a hint is a word of ssh: what is none is left out)
    let hint = std::env::var(HINT).ok().filter(|h| h.len() <= 32 && h.bytes().all(|c| c.is_ascii_lowercase())).unwrap_or_default();
    let mut stream = open(&channel)?;
    let mut request = Vec::with_capacity(question.len() + 128);
    request.extend_from_slice(b"connav-askpass 1\n");
    request.extend_from_slice(token.as_bytes());
    request.push(b'\n');
    request.extend_from_slice(hint.as_bytes());
    request.push(b'\n');
    request.extend_from_slice(question.len().to_string().as_bytes());
    request.push(b'\n');
    request.extend_from_slice(&question);
    stream.write_all(&request).ok()?;
    stream.flush().ok()?;
    let mut head = [0u8; 3];
    stream.read_exact(&mut head[..1]).ok()?;
    if head[0] != b'+' {
        return None;
    }
    stream.read_exact(&mut head[1..]).ok()?;
    let len = usize::from(u16::from_be_bytes([head[1], head[2]]));
    if len > MAX_ANSWER {
        return None;
    }
    let mut answer = vec![0u8; len];
    if stream.read_exact(&mut answer).is_err() {
        wipe(&mut answer);
        return None;
    }
    Some(answer)
}

/// The channel `name`, when it has the form of one (module text).
#[cfg(windows)]
fn open(name: &str) -> Option<std::fs::File> {
    use std::os::windows::fs::OpenOptionsExt;
    let digits = name.strip_prefix(r"\\.\pipe\")?.strip_prefix(NAME)?;
    if !is_hex(digits, 32) {
        return None;
    }
    // SECURITY_IDENTIFICATION (Microsoft Learn, "CreateFileW",
    // dwFlagsAndAttributes): whoever made the pipe learns who opened it and
    // cannot act as that user. The standard library adds
    // SECURITY_SQOS_PRESENT.
    let mut tries = 0;
    loop {
        match std::fs::OpenOptions::new().read(true).write(true).security_qos_flags(0x0001_0000).open(name) {
            Ok(pipe) => return Some(pipe),
            // ERROR_PIPE_BUSY: the engine is letting the helper of the
            // question before this one go, and takes the next in a moment
            Err(e) if e.raw_os_error() == Some(231) && tries < 250 => {
                tries += 1;
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            Err(_) => return None,
        }
    }
}

#[cfg(unix)]
fn open(name: &str) -> Option<std::os::unix::net::UnixStream> {
    let folder = name.strip_suffix("/s")?;
    let (above, last) = folder.rsplit_once('/')?;
    if !above.starts_with('/') || !is_hex(last.strip_prefix(NAME)?, 32) {
        return None;
    }
    std::os::unix::net::UnixStream::connect(name).ok()
}

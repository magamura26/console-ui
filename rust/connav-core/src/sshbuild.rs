//! Which build of ssh a program file is: one that gets the arguments it is
//! given, or one that makes others of them.
//!
//! On Windows a process gets one line and no list of arguments, and splits it
//! by itself. `std::process::Command`, and Python's `subprocess`, write the
//! line by Microsoft's rules ("Parsing C Command-Line Arguments"), and a
//! program that was built with Microsoft's C library reads it by the same
//! ones. A program of MSYS2 or of Cygwin does not when its parent is no such
//! program (Cygwin, `winsup/cygwin/dcrt0.cc`, `build_argv`, `quoted` and
//! `globify`): in an argument with a blank, which stands in double quotes,
//! `\\` becomes `\`; in one without a blank `'` is a quote, `{a,b}` is two
//! words, `~` at the start is the home folder, `*`, `?` and `[` are looked up
//! in the folder, and `@name` stands for what the file `name` holds. Git for
//! Windows has such an ssh in its `usr\bin`, which is in `PATH` before
//! Windows' own when ConNAV was started from Git Bash.
//!
//! What that means for ConNAV:
//!
//! * A command or a shell on a host (`remotesh.rs`): the line for the login
//!   shell there holds the name of a folder, which is the host's own text, in
//!   single quotes with backslashes. With one backslash less a name can end
//!   the quotes, and the rest of it is a command. No quoting is safe under
//!   both sets of rules, so none is tried: such a build is never used for
//!   these (`apps/connav/core/remote.py`, `Remote.terminal`).
//! * An SFTP session (`sshproc.rs`): the host, the user and the port are of
//!   letters, digits and signs that both read alike (but for a user that
//!   begins with `@`). The path of the key file is not. ssh would look for
//!   another file than the one the user named, and a saved passphrase would
//!   be held against a path that ssh does not have. `check_args`, which every
//!   start of a session goes through, refuses an argument that such a build
//!   may read as another one (`kept`).
//!
//! How a build is told (`build`). The program file says which libraries it
//! needs (its import directory), and Windows does not start it without them:
//! `msys-2.0.dll` or `cygwin1.dll` is what splits the line, so a program that
//! names it does it that way and one that does not name it has it from
//! elsewhere. The file is read, never a file beside it: a library in the same
//! folder says nothing about the program. A small program that only starts
//! another ssh (package managers for Windows put such ones into `PATH`)
//! imports neither. So the version text counts too: only Microsoft's port
//! calls itself `OpenSSH_for_Windows_...` (its `version.h`), and an OpenSSH
//! that does not is taken for one of the others.
//!
//! The file is not trusted. It is read in small pieces at the places it names,
//! with a limit for each table, and nothing is taken into memory whole.

use std::io::{Read, Seek, SeekFrom};

use crate::error::{Code, Error, Result};
use crate::text::Text;

/// Sections, libraries, and bytes of the name of a library that are read.
const SECTIONS: u16 = 96;
const LIBRARIES: u32 = 512;
const NAME: usize = 64;

/// The libraries that split a line by their own rules, by the start of their
/// names in small letters: `msys-2.0.dll` (every other library with `msys-`
/// before its name needs it) and `cygwin1.dll`.
const OWN_RULES: [(&str, &str); 2] = [("msys-", "msys"), ("cygwin1.dll", "cygwin")];

fn bytes_at<const N: usize>(file: &mut (impl Read + Seek), at: u64) -> std::io::Result<[u8; N]> {
    let mut out = [0u8; N];
    file.seek(SeekFrom::Start(at))?;
    file.read_exact(&mut out)?;
    Ok(out)
}

fn u16_in(bytes: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([bytes[at], bytes[at + 1]])
}

fn u32_in(bytes: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([bytes[at], bytes[at + 1], bytes[at + 2], bytes[at + 3]])
}

/// `msys` or `cygwin` when the program file imports the library of one of
/// them, None when it imports neither (Microsoft Learn, "PE Format": the
/// headers, the section table and the import directory table). An error: the
/// file cannot be read, or is none of that form.
fn own_rules(file: &mut (impl Read + Seek)) -> std::io::Result<Option<&'static str>> {
    let odd = || std::io::Error::from(std::io::ErrorKind::InvalidData);
    let dos: [u8; 64] = bytes_at(file, 0)?;
    let head = u64::from(u32_in(&dos, 0x3c));
    let pe: [u8; 26] = bytes_at(file, head)?;
    if &dos[..2] != b"MZ" || &pe[..4] != b"PE\0\0" {
        return Err(odd());
    }
    let (sections, optional) = (u16_in(&pe, 6), u16_in(&pe, 20));
    // where the data directories are in the optional header
    let directories: u64 = match u16_in(&pe, 24) {
        0x10b => 96,
        0x20b => 112,
        _ => return Err(odd()),
    };
    if sections > SECTIONS || u64::from(optional) < directories + 16 {
        return Err(odd());
    }
    let imports: [u8; 8] = bytes_at(file, head + 24 + directories + 8)?;
    if u32_in(&imports, 0) == 0 {
        return Ok(None);
    }
    let mut table = Vec::new();
    for i in 0..u64::from(sections) {
        let section: [u8; 40] = bytes_at(file, head + 24 + u64::from(optional) + 40 * i)?;
        // (its address, its size there and in the file, its place in the file)
        table.push((u32_in(&section, 12), u32_in(&section, 8).max(u32_in(&section, 16)), u32_in(&section, 20)));
    }
    let place = |address: u32| -> std::io::Result<u64> {
        let found = table.iter().find(|(start, size, _)| address >= *start && address - start < *size);
        found.map(|(start, _, at)| u64::from(address - start) + u64::from(*at)).ok_or_else(odd)
    };
    let first = place(u32_in(&imports, 0))?;
    for i in 0..LIBRARIES {
        let entry: [u8; 20] = bytes_at(file, first + 20 * u64::from(i))?;
        let name = u32_in(&entry, 12);
        if name == 0 {
            return Ok(None);
        }
        file.seek(SeekFrom::Start(place(name)?))?;
        let mut said = Vec::new();
        file.by_ref().take(NAME as u64).read_to_end(&mut said)?;
        let end = said.iter().position(|&c| c == 0);
        if end.is_none() && said.len() < NAME {
            return Err(odd()); // the file ends in the name
        }
        let said = String::from_utf8_lossy(&said[..end.unwrap_or(NAME)]).to_ascii_lowercase();
        if let Some((_, which)) = OWN_RULES.iter().find(|(start, _)| said.starts_with(start)) {
            return Ok(Some(which));
        }
    }
    Err(odd())
}

fn own_rules_of(program: &Text) -> Result<Option<&'static str>> {
    let mut file = std::fs::File::open(program.to_os()?).map_err(|e| Error::from_io(&e, program))?;
    own_rules(&mut file).map_err(|e| Error::from_io(&e, program))
}

/// What is to be said against a build (module text), from its imports and
/// from what it says of its version.
fn sorted(imports: Option<&'static str>, version: &str) -> Option<&'static str> {
    match imports {
        Some(which) => Some(which),
        None if version.contains("OpenSSH_for_Windows_") => None,
        None if version.contains("OpenSSH_") => Some("other"),
        None => Some("unknown"),
    }
}

/// The build of the ssh at the full path `program`. `version`: what it says of
/// itself (`sshproc::version`), asked only when its file does not tell. None: it gets its arguments as they are,
/// which is so for every program elsewhere than on Windows. `msys`, `cygwin`:
/// it does not. `other`: an OpenSSH that is not Microsoft's port. `unknown`:
/// it does not say that it is OpenSSH.
pub fn build(program: &Text, version: impl FnOnce() -> String) -> Option<&'static str> {
    if !cfg!(windows) {
        return None;
    }
    // (a file that cannot be read is judged by what it says)
    let imports = own_rules_of(program).ok().flatten();
    let version = if imports.is_none() { version() } else { String::new() };
    sorted(imports, &version)
}

/// Does a build of MSYS2 or Cygwin get this argument as it is? True only for
/// what is known to be read alike: letters and digits of ASCII and a few
/// signs. (Another letter arrives as the locale of the user has it.)
fn kept(arg: &Text) -> bool {
    let Some(arg) = arg.to_str() else { return false };
    !arg.is_empty()
        && !arg.starts_with('@')
        && !arg.ends_with('\\')
        && !arg.contains("\\\\")
        && arg.chars().all(|c| c.is_ascii_alphanumeric() || " \\/:._-+=,()#&@".contains(c))
}

/// Refuses arguments that a build of MSYS2 or Cygwin may read as others.
pub fn check_kept(args: &[Text]) -> Result<()> {
    if args.iter().all(kept) {
        return Ok(());
    }
    Err(Error::new(Code::InvalidArgument).with_detail(
        "the ssh that was found is not the one of Windows (it is a build for Git for Windows, MSYS2 or Cygwin) and may read this key file or user as another one. \
         Use the OpenSSH of Windows, 8.5 or later, or a path of plain letters, digits, blanks and \\ / : . _ - + = , ( ) # & @",
    ))
}

/// `check_kept` for a program that is about to be started with `args`, when
/// it is such a build or its file cannot be read.
pub(crate) fn check_args(program: &Text, args: &[Text]) -> Result<()> {
    if !cfg!(windows) || args.iter().all(kept) {
        return Ok(());
    }
    match own_rules_of(program) {
        Ok(None) => Ok(()),
        _ => check_kept(args),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    /// A program file that imports `libraries`, and nothing else in it.
    fn program(libraries: &[&str], wide: bool) -> Vec<u8> {
        let (head, optional) = (0x80usize, if wide { 240usize } else { 224 });
        let (start, at) = (0x3000u32, 0x400usize);
        let mut out = vec![0u8; at];
        out[..2].copy_from_slice(b"MZ");
        out[0x3c..0x40].copy_from_slice(&(head as u32).to_le_bytes());
        out[head..head + 4].copy_from_slice(b"PE\0\0");
        out[head + 6..head + 8].copy_from_slice(&1u16.to_le_bytes());
        out[head + 20..head + 22].copy_from_slice(&(optional as u16).to_le_bytes());
        out[head + 24..head + 26].copy_from_slice(&(if wide { 0x20bu16 } else { 0x10b }).to_le_bytes());
        let import = head + 24 + if wide { 112 } else { 96 } + 8;
        out[import..import + 4].copy_from_slice(&start.to_le_bytes());
        let section = head + 24 + optional;
        out[section + 8..section + 12].copy_from_slice(&0x1000u32.to_le_bytes());
        out[section + 12..section + 16].copy_from_slice(&start.to_le_bytes());
        out[section + 16..section + 20].copy_from_slice(&0x1000u32.to_le_bytes());
        out[section + 20..section + 24].copy_from_slice(&(at as u32).to_le_bytes());
        let mut names = Vec::new();
        let first = 20 * (libraries.len() + 1);
        for name in libraries {
            let mut entry = [0u8; 20];
            entry[12..16].copy_from_slice(&(start + (first + names.len()) as u32).to_le_bytes());
            out.extend(entry);
            names.extend(name.as_bytes());
            names.push(0);
        }
        out.extend([0u8; 20]);
        out.extend(names);
        out
    }

    fn read(file: &[u8]) -> Option<Option<&'static str>> {
        own_rules(&mut Cursor::new(file)).ok()
    }

    #[test]
    fn a_program_file_says_what_it_needs() {
        for wide in [true, false] {
            assert_eq!(read(&program(&["KERNEL32.dll", "msys-crypto-4.dll", "msys-2.0.dll"], wide)), Some(Some("msys")));
            assert_eq!(read(&program(&["MSYS-2.0.DLL"], wide)), Some(Some("msys")));
            assert_eq!(read(&program(&["KERNEL32.dll", "cygwin1.dll"], wide)), Some(Some("cygwin")));
            assert_eq!(read(&program(&["libcrypto.dll", "KERNEL32.dll", "notmsys-2.0.dll"], wide)), Some(None));
            assert_eq!(read(&program(&[], wide)), Some(None));
        }
        // no such file, and one that is cut anywhere, is an error and no "None"
        let whole = program(&["KERNEL32.dll", "msys-2.0.dll"], true);
        assert_eq!(read(b"#!/bin/sh\n"), None);
        for end in 0..whole.len() {
            assert_eq!(read(&whole[..end]), None, "{end}");
        }
        // tables that have no end
        let mut many = whole.clone();
        many[0x86..0x88].copy_from_slice(&u16::MAX.to_le_bytes());
        assert_eq!(read(&many), None);
        assert_eq!(read(&program(&["a.dll"; 600], true)), None);
    }

    #[test]
    fn any_bytes_are_read_without_harm() {
        let whole = program(&["KERNEL32.dll", "msys-2.0.dll"], true);
        for at in 0..whole.len() {
            for value in [0, 1, 0x7f, 0xff] {
                let mut other = whole.clone();
                other[at] = value;
                let _ = read(&other);
            }
        }
    }

    #[test]
    fn the_build_by_file_and_by_version() {
        assert_eq!(sorted(Some("msys"), "OpenSSH_9.9p1, OpenSSL 3.2.3"), Some("msys"));
        // what a file imports counts before what it says
        assert_eq!(sorted(Some("cygwin"), "OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2"), Some("cygwin"));
        assert_eq!(sorted(None, "OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2"), None);
        assert_eq!(sorted(None, "OpenSSH_9.9p1, OpenSSL 3.2.3"), Some("other"));
        assert_eq!(sorted(None, "Python 3.9"), Some("unknown"));
    }

    #[test]
    fn what_both_read_alike() {
        for arg in ["-o", "BatchMode=yes", "me", "a@b", "HOST", "::1", "2222", r"C:\keys\id", r"C:\keys\id one", "C:/keys/id", r"C:\k(1)\a,b#c&d"] {
            assert!(kept(&arg.into()), "{arg}");
        }
        for arg in ["", "@me", r"C:\keys\it's", r"C:\a{1,2}", r"C:\\keys\id one", r"C:\keys\", "~", r"C:\X~1\id", "a*", "a?", "a[b]", "a\"b", "C:\\k\u{e9}\\id", "a\tb"] {
            assert!(!kept(&arg.into()), "{arg}");
            assert_eq!(check_kept(&["-l".into(), arg.into()]).unwrap_err().code, Code::InvalidArgument);
        }
        assert!(check_kept(&["-l".into(), "me".into()]).is_ok());
    }

    #[test]
    fn a_session_starts_only_with_what_arrives() {
        let t = crate::testutil::TempTree::new("sshbuild");
        std::fs::write(t.path("msys.exe").to_os().unwrap(), program(&["KERNEL32.dll", "msys-2.0.dll"], true)).unwrap();
        std::fs::write(t.path("own.exe").to_os().unwrap(), program(&["KERNEL32.dll"], true)).unwrap();
        std::fs::write(t.path("odd.exe").to_os().unwrap(), b"nothing").unwrap();
        let of = |name: &str, arg: &str| check_args(&t.path(name), &["-i".into(), arg.into()]).map_err(|e| e.code);
        for name in ["msys.exe", "odd.exe", "none.exe"] {
            assert_eq!(of(name, r"C:\keys\id one"), Ok(()));
            assert_eq!(of(name, r"C:\keys\it's"), if cfg!(windows) { Err(Code::InvalidArgument) } else { Ok(()) }, "{name}");
        }
        assert_eq!(of("own.exe", r"C:\keys\it's"), Ok(()));
        // the build is told by the file, whatever lies beside it
        std::fs::write(t.path("msys-2.0.dll").to_os().unwrap(), b"").unwrap();
        let said = || "OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2".to_string();
        assert_eq!(build(&t.path("own.exe"), said), None);
        assert_eq!(build(&t.path("msys.exe"), said), if cfg!(windows) { Some("msys") } else { None });
        // `start` asks before anything runs
        if cfg!(windows) {
            let got = crate::sshproc::start(&t.path("msys.exe"), &["-i".into(), r"C:\keys\it's".into()], &[]);
            assert_eq!(got.err().map(|e| e.code), Some(Code::InvalidArgument));
        }
    }
}

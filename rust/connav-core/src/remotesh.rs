//! Commands and a shell on the host of a site: the words for them, and how a
//! word gets there unchanged.
//!
//! `ssh -t [...] <host> -- <line>`. What stands after the host is one line
//! for ssh (OpenSSH, `ssh.c`, `main`: `for (i = 0; i < ac; i++)
//! sshbuf_putf(command, "%s%s", i ? " " : "", av[i])`), and on the host the
//! login shell of the user reads that line (`session.c`, `do_child`: `argv[0]
//! = shell0; argv[1] = "-c"; argv[2] = command; execve(shell, argv, env)`).
//! So the line is read by a shell nobody here knows: `sh`, `bash`, `zsh`,
//! `ksh`, `csh`, `tcsh` or `fish`. It is made so that it means the same in
//! all of them:
//!
//! ```text
//! exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -l' sh <folder>
//! exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -c "$2"' sh <folder> <line>
//! ```
//!
//! `exec`, plain words and quoted words are all that the login shell sees.
//! The script is a fixed text, read by the `sh` of the host; the folder and
//! the line of the user are arguments of it and never a part of a script, so
//! nothing in the folder is read by a shell twice. (`${SHELL:-/bin/sh}` in
//! the line itself would be an error in `csh` and in `fish`, which have no
//! such form.) `SHELL` is the login shell (`session.c`, `do_setup_env`:
//! `child_set_env(&env, &envsize, "SHELL", shell)`): the line of the user is
//! read by the shell he has there, to the letter, as after `ssh <host>`. It
//! is one argument, so all of it runs in the folder or none of it does: of
//! `cd <folder> && a; b` the `b` would run in the home folder when the
//! folder is gone.
//!
//! A quoted word (`quote`). Every byte but three stands between single
//! quotes; `'`, `\` and `!` stand outside of them, each with a backslash
//! before it. Why these three:
//!
//! * `'` ends the quotes, in every shell;
//! * `\` is a plain character between single quotes in `sh` (POSIX, "Single-
//!   Quotes"), and none in `fish` ("The only meaningful escape sequences in
//!   single quotes are `\'` ... and `\\`", its documentation, "Quotes"). The
//!   usual form `'...'\''...'` is not safe there: of a folder `a\'; x; '` it
//!   makes `'a\'\''; x; '\'''`, and `fish` ends the first word at the third
//!   quote and runs `x`;
//! * `!` begins a history substitution in `csh` and `tcsh` also between
//!   single quotes ("History substitution is prevented by backslashes but
//!   not by single quotes", tcsh(1), "Lexical structure").
//!
//! Outside of quotes a backslash makes each of the three a plain character
//! in all of these shells. No two quoted pieces touch: `zsh` with the option
//! `RC_QUOTES` reads `''` between quotes as a quote. A line feed, a carriage
//! return and a NUL are refused: `csh` has no line feed between quotes, and
//! no argument has a NUL.
//!
//! What this does not cover: a `csh` whose user has set `histchars` to
//! another character than `!` in his own start file; and a host whose login
//! shell is none of the above. The one that matters is Windows with `cmd` or
//! PowerShell, where single quotes are no quotes for `cmd` and `&` in a name
//! begins a command. A folder of the form such a host shows (`/C:/...`) is
//! refused here (`unsupported`).
//!
//! All of this holds when ssh gets the line as it is made here. On Windows a
//! build of ssh for MSYS2 or Cygwin does not (`sshbuild.rs`): these arguments
//! are never for such a one, which is the caller's to look after
//! (`apps/connav/core/remote.py`, `Remote.terminal`).

use crate::error::{Code, Error, Result};
use crate::sshproc::{site_args, Site};
use crate::text::Text;

/// What the `sh` of the host runs for a shell of the user, in `$1`.
const SHELL: &str = r#"exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -l' sh"#;
/// The same for one line of the user, `$2`.
const LINE: &str = r#"exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -c "$2"' sh"#;

/// `word` as one word of a line that a shell of a host reads (module text).
/// `invalid-name`: it holds a line end or a NUL.
pub fn quote(word: &[u8]) -> Result<Vec<u8>> {
    if word.iter().any(|c| matches!(c, 0 | b'\n' | b'\r')) {
        return Err(Error::new(Code::InvalidName).with_detail("a name with a line end or a NUL goes into no command"));
    }
    if word.is_empty() {
        return Ok(b"''".to_vec());
    }
    let mut out = Vec::with_capacity(word.len() + 2);
    let mut inside = false;
    for &c in word {
        let special = matches!(c, b'\'' | b'\\' | b'!');
        if inside == special {
            out.push(b'\'');
            inside = !inside;
        }
        if special {
            out.push(b'\\');
        }
        out.push(c);
    }
    if inside {
        out.push(b'\'');
    }
    Ok(out)
}

/// The bytes of a text that goes to the host. On Windows an argument is
/// UTF-16, so bytes that are no UTF-8 cannot be given to ssh there.
fn bytes(text: &Text) -> Result<Vec<u8>> {
    let odd = || Error::new(Code::InvalidName).with_path(text).with_detail("a name that cannot be given to ssh as it is");
    let bytes = text.to_bytes().ok_or_else(odd)?;
    if cfg!(windows) && text.to_str().is_none() {
        return Err(odd());
    }
    Ok(bytes)
}

/// The path of a folder of the host, quoted. It is the host's own text.
fn folder_word(folder: &Text) -> Result<Vec<u8>> {
    let path = bytes(folder)?;
    if path.first() != Some(&b'/') {
        return Err(Error::new(Code::InvalidName).with_path(folder).with_detail("a folder of the host is a full path"));
    }
    if path.len() >= 3 && path[1].is_ascii_alphabetic() && path[2] == b':' && matches!(path.get(3), None | Some(b'/')) {
        return Err(Error::new(Code::Unsupported).with_path(folder).with_detail("a folder of a Windows host: its shell reads a line by other rules"));
    }
    quote(&path).map_err(|e| e.with_path(folder))
}

fn args(site: &Site, ask: bool, line: &[u8]) -> Result<Vec<Text>> {
    // -t: a terminal on the host, also for a command (ssh.c, `-t`). ssh goes
    // on reading options after the host, up to the `--` (ssh.c, `goto
    // again`); a line that begins with `exec` is none anyway.
    let mut args: Vec<Text> = vec!["-t".into()];
    if ask {
        args.extend(["-o".into(), "NumberOfPasswordPrompts=1".into()]);
    }
    args.extend(site_args(site)?);
    args.extend([site.host.clone(), "--".into(), Text::from_bytes(line)]);
    Ok(args)
}

/// The arguments of ssh for a shell of the user on the host of `site`, in
/// `folder`, a full path there. `ask`: its questions go through ConNAV's
/// helper (`askpass::Asks`); else ssh asks in its terminal. Starts nothing.
/// `invalid-argument`: a field of the entry may not be what it is
/// (`sshproc::ssh_args`). `invalid-name`, `unsupported`: the folder goes
/// into no command (module text).
pub fn ssh_shell_args(site: &Site, folder: &Text, ask: bool) -> Result<Vec<Text>> {
    let line = [SHELL.as_bytes(), &folder_word(folder)?].join(&b' ');
    args(site, ask, &line)
}

/// The same for one `line` of the user, which his shell there reads as he
/// typed it.
pub fn ssh_exec_args(site: &Site, folder: &Text, line: &Text, ask: bool) -> Result<Vec<Text>> {
    let typed = quote(&bytes(line)?)?;
    let line = [LINE.as_bytes(), &folder_word(folder)?, &typed].join(&b' ');
    args(site, ask, &line)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn site() -> Site {
        let file = if cfg!(windows) { "C:\\keys\\id one" } else { "/keys/id one" };
        Site { host: "HOST".into(), user: Some("me".into()), port: Some(2222), identity: Some(file.into()), ..Site::default() }
    }

    fn quoted(word: &str) -> String {
        String::from_utf8(quote(word.as_bytes()).unwrap()).unwrap()
    }

    /// The words of a line as a shell reads them, as far as `quote` uses its
    /// rules. An operator or an expansion outside of quotes is an error.
    #[derive(Clone, Copy, PartialEq, Debug)]
    enum Reader {
        /// POSIX, 2.2: `sh`, `bash`, `dash`, `ksh`.
        Posix,
        /// `zsh` with `RC_QUOTES`: `''` between quotes is a quote.
        Zsh,
        /// `\!` anywhere is `!`, `!` alone is a substitution.
        Csh,
        /// `\'` and `\\` between quotes stand for the second character.
        Fish,
    }

    const READERS: [Reader; 4] = [Reader::Posix, Reader::Zsh, Reader::Csh, Reader::Fish];

    fn words(reader: Reader, line: &[u8]) -> std::result::Result<Vec<Vec<u8>>, String> {
        let (mut out, mut word, mut quotes): (Vec<Vec<u8>>, Option<Vec<u8>>, bool) = (Vec::new(), None, false);
        let mut at = 0;
        while at < line.len() {
            let (c, next) = (line[at], line.get(at + 1).copied());
            at += 1;
            if quotes {
                let put = word.as_mut().expect("a word that began");
                match c {
                    b'\'' if reader == Reader::Zsh && next == Some(b'\'') => {
                        put.push(b'\'');
                        at += 1;
                    }
                    b'\'' => quotes = false,
                    b'\n' if reader == Reader::Csh => return Err("unmatched '".into()),
                    b'\\' if reader == Reader::Csh && next == Some(b'!') || reader == Reader::Fish && matches!(next, Some(b'\'' | b'\\')) => {
                        put.push(next.unwrap());
                        at += 1;
                    }
                    b'!' if reader == Reader::Csh => return Err("a history substitution".into()),
                    c => put.push(c),
                }
                continue;
            }
            match c {
                b' ' => out.extend(word.take()),
                b'\'' => {
                    quotes = true;
                    word.get_or_insert_default();
                }
                b'\\' => {
                    // (`fish` has letters with a meaning of their own here)
                    let c = next.filter(|c| c.is_ascii_punctuation()).ok_or("a backslash before no sign")?;
                    word.get_or_insert_default().push(c);
                    at += 1;
                }
                c if c.is_ascii_alphanumeric() || b"/.-_".contains(&c) => word.get_or_insert_default().push(c),
                c => return Err(format!("the byte {c:#x} outside of quotes")),
            }
        }
        out.extend(word);
        if quotes { Err("a quote is open".into()) } else { Ok(out) }
    }

    #[test]
    fn a_word_in_quotes() {
        for (word, line) in [
            ("/srv/data", "'/srv/data'"),
            ("/a b", "'/a b'"),
            ("/it's", r"'/it'\''s'"),
            ("/\"x\"", "'/\"x\"'"),
            ("/$HOME", "'/$HOME'"),
            ("/`id`", "'/`id`'"),
            ("/$(id)", "'/$(id)'"),
            ("~", "'~'"),
            ("/a!b", r"'/a'\!'b'"),
            ("/*", "'/*'"),
            ("/a\\", r"'/a'\\"),
            ("-rf", "'-rf'"),
            ("/a; b & c | d > e", "'/a; b & c | d > e'"),
            ("/a\tb\u{7}", "'/a\tb\u{7}'"),
            // the folder that ends the usual form of quotes in fish
            ("/a\\'; x; '", r"'/a'\\\''; x; '\'"),
            ("", "''"),
            ("'", r"\'"),
        ] {
            assert_eq!(quoted(word), line);
            for reader in READERS {
                assert_eq!(words(reader, line.as_bytes()).unwrap(), [word.as_bytes()], "{reader:?} {word:?}");
            }
        }
        for word in ["/a\nb", "/a\rb", "/a\0b", "\n"] {
            assert_eq!(quote(word.as_bytes()).unwrap_err().code, Code::InvalidName, "{word:?}");
        }
        // what the usual form does in fish: more than one word
        assert!(words(Reader::Fish, br"'/a\'\''; x; '\'''").is_err());
    }

    #[test]
    fn any_bytes_come_back() {
        let mut seed = 0x9e37_79b9_7f4a_7c15u64;
        let mut random = move || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        for round in 0..20_000 {
            let len = random() % 24;
            let word: Vec<u8> = (0..len)
                .map(|_| {
                    // half of them the signs a shell knows
                    let r = random();
                    if r & 0x100 == 0 { r as u8 } else { b"'\\!\"$` ~*;&|<>(){}[]#^-="[(r >> 9) as usize % 24] }
                })
                .filter(|c| !matches!(c, 0 | b'\n' | b'\r'))
                .collect();
            let line = [&b"sh "[..], &quote(&word).unwrap(), b" end"].concat();
            for reader in READERS {
                assert_eq!(words(reader, &line).unwrap(), [&b"sh"[..], &word, b"end"], "round {round}, {reader:?}, {word:?}");
            }
        }
    }

    #[test]
    fn the_arguments_for_a_shell_and_for_a_line() {
        let shown = |args: &[Text]| args.iter().map(Text::to_string_lossy).collect::<Vec<_>>();
        let file = site().identity.unwrap().to_string_lossy();
        let got = shown(&ssh_shell_args(&site(), &"/srv/it's".into(), true).unwrap());
        let line = r#"exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -l' sh '/srv/it'\''s'"#;
        assert_eq!(got, ["-t", "-o", "NumberOfPasswordPrompts=1", "-l", "me", "-p", "2222", "-i", file.as_str(), "HOST", "--", line]);
        let plain = Site { host: "HOST".into(), ..Site::default() };
        let got = shown(&ssh_exec_args(&plain, &"/srv".into(), &"ls -l; echo \"$HOME\" 'x' &".into(), false).unwrap());
        let line = r#"exec sh -c 'cd -- "$1" && exec "${SHELL:-/bin/sh}" -c "$2"' sh '/srv' 'ls -l; echo "$HOME" '\''x'\'' &'"#;
        assert_eq!(got, ["-t", "HOST", "--", line]);
        // the login shell sees `exec sh -c`, the fixed script and the arguments
        for reader in [Reader::Posix, Reader::Zsh, Reader::Csh, Reader::Fish] {
            let read = words(reader, line.as_bytes()).unwrap();
            let read: Vec<&str> = read.iter().map(|w| std::str::from_utf8(w).unwrap()).collect();
            assert_eq!(read, ["exec", "sh", "-c", r#"cd -- "$1" && exec "${SHELL:-/bin/sh}" -c "$2""#, "sh", "/srv", "ls -l; echo \"$HOME\" 'x' &"]);
        }
    }

    #[test]
    fn what_goes_into_no_command() {
        let of = |folder: &str| ssh_shell_args(&site(), &folder.into(), true).map(|_| ()).map_err(|e| e.code);
        for folder in ["", "srv", "-rf", "-", "~", "/a\nb", "/a\rb", "/a\0b"] {
            assert_eq!(of(folder), Err(Code::InvalidName), "{folder:?}");
        }
        for folder in ["/C:", "/C:/Users/a&b", "/d:/x"] {
            assert_eq!(of(folder), Err(Code::Unsupported), "{folder:?}");
        }
        for folder in ["/", "/-rf", "/C:x", "/CC:/x", "/x/C:/y"] {
            assert_eq!(of(folder), Ok(()), "{folder:?}");
        }
        assert_eq!(ssh_exec_args(&site(), &"/".into(), &"a\nb".into(), true).unwrap_err().code, Code::InvalidName);
        // the entry is held to the rules of `ssh_args`
        let bad = Site { host: "-oProxyCommand=x".into(), ..Site::default() };
        assert_eq!(ssh_shell_args(&bad, &"/".into(), true).unwrap_err().code, Code::InvalidArgument);
        assert_eq!(ssh_exec_args(&bad, &"/".into(), &"ls".into(), false).unwrap_err().code, Code::InvalidArgument);
        // a name of the host that is no UTF-8
        let odd = Text::from_bytes(b"/caf\xe9");
        let got = ssh_shell_args(&site(), &odd, true);
        if cfg!(windows) {
            assert_eq!(got.unwrap_err().code, Code::InvalidName);
        } else {
            assert!(got.unwrap().last().unwrap().to_bytes().unwrap().ends_with(b"'/caf\xe9'"));
        }
    }
}

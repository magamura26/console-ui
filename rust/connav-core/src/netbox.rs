//! A saved password out of a NetBox session file, into the secret store.
//!
//! The file is read by the caller (`apps/connav/features/_netbox.py`). What it
//! has of a password is a scrambled text that anybody can read back. It comes
//! here as it is, is read back into memory that is wiped, and goes into the
//! store under the name that the account has there. The caller learns how it
//! went (`Answer`) and never the password: not in a result, an error or a
//! `Debug` output.
//!
//! The scheme is that of WinSCP, which NetBox has taken over: `Security.cpp`
//! (`source/core/Security.cpp` of WinSCP, `src/core/WinSCPSecurity.cpp` of
//! Far-NetBox), functions `EncryptPassword`, `DecryptPassword`,
//! `SimpleEncryptChar`, `SimpleDecryptNextChar`:
//!
//! ```text
//! a byte    two digits of "0123456789ABCDEF", the high one first; it stands
//!           for the complement of (byte xor 0xA3), so the byte is
//!           digits xor 0x5C
//! 0xFF      the flag (PWALG_SIMPLE_FLAG)
//! 0x00      PWALG_SIMPLE_INTERNAL: one byte of length follows
//!   or 0x02 PWALG_SIMPLE_INTERNAL2: two bytes of length follow, the high one
//!           first
//!   or 0x01 PWALG_SIMPLE_EXTERNAL: encrypted under a master password of
//!           WinSCP (AES); it cannot be read here
//! length    of what is between the filler and the end of the password
//! shift     so many random bytes follow
//! ...       the random bytes
//! key       user name and host name, in UTF-8, nothing between them
//! password  in UTF-8
//! ...       random bytes up to a least length
//! ```
//!
//! A text without the flag is of the time before it: its first byte is the
//! length, and no key is in it. Nothing says then whose password it is, so it
//! counts as one that does not fit.
//!
//! What is here comes from a file nobody vouches for. A text is refused as
//! `Unreadable` when it is longer than `MAX_TEXT`, has an odd number of digits or
//! a character that is no digit of the alphabet (small letters are none), when a
//! length runs past its end, and when the password is one the store does not
//! take.

use zeroize::Zeroizing;

use crate::askpass;
use crate::error::{Code, Error, Result};
use crate::ftp::{Options, Tls};
use crate::secrets::{self, Secret, Store, MAX_VALUE};
use crate::sshproc::{is_user, site_args, Site};
use crate::text::Text;

/// Digits of a scrambled password at the most: a password of `MAX_VALUE` bytes
/// with the longest user and host has fewer.
pub const MAX_TEXT: usize = 4096;

const MAGIC: u8 = 0xA3;
const FLAG: u8 = 0xFF;
const EXTERNAL: u8 = 0x01;
const INTERNAL2: u8 = 0x02;

/// Whose password it is: the kinds of account the secret store knows.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    /// SFTP and SCP: what `ssh` asks for.
    Ssh,
    Ftp,
}

/// How an import went.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Answer {
    /// The password is in the store.
    Stored,
    /// It belongs to another user or host than the session names.
    NoFit,
    /// It is encrypted under a master password of WinSCP.
    Master,
    /// There is none, or an empty one.
    Empty,
    /// The text is no scrambled password (module text).
    Unreadable,
}

impl Answer {
    pub fn as_str(self) -> &'static str {
        match self {
            Answer::Stored => "stored",
            Answer::NoFit => "no fit",
            Answer::Master => "master password",
            Answer::Empty => "empty",
            Answer::Unreadable => "unreadable",
        }
    }
}

/// The digits of a text, a byte at a time.
struct Bytes<'a>(&'a [u8]);

impl Bytes<'_> {
    /// None: the text is at its end, or this is no digit.
    fn next(&mut self) -> Option<u8> {
        let digit = |c: u8| match c {
            b'0'..=b'9' => Some(c - b'0'),
            b'A'..=b'F' => Some(c - b'A' + 10),
            _ => None,
        };
        let (&[high, low], rest) = self.0.split_first_chunk::<2>()?;
        self.0 = rest;
        Some(!((digit(high)? << 4 | digit(low)?) ^ MAGIC))
    }

    fn left(&self) -> usize {
        self.0.len() / 2
    }
}

/// The password in `text` when it is one of `user` at `host`, else why not.
fn read(text: &Secret, user: &str, host: &str) -> std::result::Result<Secret, Answer> {
    let text = text.bytes();
    if text.is_empty() {
        return Err(Answer::Empty);
    }
    let digits = text.iter().all(|c| matches!(c, b'0'..=b'9' | b'A'..=b'F'));
    if text.len() > MAX_TEXT || text.len() % 2 != 0 || !digits {
        return Err(Answer::Unreadable);
    }
    let mut bytes = Bytes(text);
    let mut next = || bytes.next().ok_or(Answer::Unreadable);
    if next()? != FLAG {
        return Err(Answer::NoFit);
    }
    let length = match next()? {
        EXTERNAL => return Err(Answer::Master),
        INTERNAL2 => usize::from(next()?) << 8 | usize::from(next()?),
        // (DecryptPassword takes every other mark as INTERNAL: the versions
        // before it wrote a byte without a meaning there)
        _ => usize::from(next()?),
    };
    for _ in 0..next()? {
        next()?;
    }
    if length > bytes.left() {
        return Err(Answer::Unreadable);
    }
    // (made at its full size: a buffer that grows leaves a copy behind)
    let mut clear = Zeroizing::new(Vec::with_capacity(length));
    for _ in 0..length {
        clear.push(bytes.next().ok_or(Answer::Unreadable)?);
    }
    let Some(password) = clear.strip_prefix(user.as_bytes()).and_then(|rest| rest.strip_prefix(host.as_bytes())) else {
        return Err(Answer::NoFit);
    };
    if password.is_empty() {
        return Err(Answer::Empty);
    }
    if password.len() > MAX_VALUE || password.iter().any(|&c| matches!(c, 0 | b'\r' | b'\n')) {
        return Err(Answer::Unreadable);
    }
    Ok(Secret::new(password))
}

/// The name the store has for the password of an account. `invalid-argument`
/// for a field that no session may have.
fn item(kind: Kind, user: &str, host: &str, port: Option<u32>) -> Result<String> {
    let name = match kind {
        Kind::Ssh => {
            if !is_user(user) {
                return Err(Error::new(Code::InvalidArgument).with_detail("user: a saved password needs one that ssh can be given"));
            }
            let site = Site { host: Text::from(host), user: Some(Text::from(user)), port, ..Default::default() };
            site_args(&site)?;
            askpass::items(&site).0
        }
        Kind::Ftp => {
            let options = Options::new(host, port, user, Tls::Explicit);
            options.check()?;
            options.item()
        }
    };
    name.ok_or_else(|| Error::new(Code::InvalidArgument).with_detail("the account can have no saved password: its name is too long"))
}

/// Read the scrambled password `text` of a session and put it into `store`,
/// which is open, over what the account had there. `user` and `host`: as the
/// file has them, for they are in the text too.
pub fn import(store: &Store, kind: Kind, text: &Secret, user: &str, host: &str, port: Option<u32>) -> Result<Answer> {
    let name = item(kind, user, host, port)?;
    secrets::check_name(&name)?;
    match read(text, user, host) {
        Ok(password) => store.put(&name, &password).map(|()| Answer::Stored),
        Err(answer) => Ok(answer),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testutil::TempTree;

    /// `SimpleEncryptChar` of the source.
    fn put(out: &mut String, bytes: &[u8]) {
        for b in bytes {
            out.push_str(&format!("{:02X}", !b ^ MAGIC));
        }
    }

    /// `EncryptPassword`, with a filler that is the same every time.
    fn scrambled(key: &str, password: &[u8]) -> String {
        let mut all = key.as_bytes().to_vec();
        all.extend_from_slice(password);
        let shift = 50usize.saturating_sub(all.len()).min(7);
        let mut out = String::new();
        put(&mut out, &[FLAG]);
        if all.len() > 255 {
            put(&mut out, &[INTERNAL2, (all.len() >> 8) as u8, all.len() as u8]);
        } else {
            put(&mut out, &[0, all.len() as u8]);
        }
        put(&mut out, &[shift as u8]);
        put(&mut out, &vec![0x5A; shift]);
        put(&mut out, &all);
        while out.len() < 100 {
            put(&mut out, &[0x33]);
        }
        out
    }

    fn back(text: &str, user: &str, host: &str) -> std::result::Result<Vec<u8>, Answer> {
        read(&Secret::new(text.as_bytes()), user, host).map(|found| found.bytes().to_vec())
    }

    #[test]
    fn a_value_worked_out_by_hand() {
        // The user "me" at "192.0.2.7" with the password "ab". The two digits
        // of a byte are the byte xor 0x5C (module text):
        //   FF -> A3  the flag        00 -> 5C  INTERNAL
        //   0D -> 51  the length: 2 (me) + 9 (192.0.2.7) + 2 (ab) = 13
        //   02 -> 5E  the shift, and two bytes that say nothing: 11, F0
        //   m 6D -> 31   e 65 -> 39
        //   1 31 -> 6D   9 39 -> 65   2 32 -> 6E   . 2E -> 72   0 30 -> 6C
        //   . 2E -> 72   2 32 -> 6E   . 2E -> 72   7 37 -> 6B
        //   a 61 -> 3D   b 62 -> 3E   and one byte behind the end: 77
        let text = "A35C515E11F031396D656E726C726E726B3D3E77";
        assert_eq!(back(text, "me", "192.0.2.7").unwrap(), b"ab");
        assert_eq!(back(text, "you", "192.0.2.7"), Err(Answer::NoFit));
        assert_eq!(back(text, "me", "192.0.2.8"), Err(Answer::NoFit));
    }

    #[test]
    fn what_the_encoder_writes_is_read_back() {
        for password in ["x".to_string(), "kettle and copper".into(), "h\u{fc}tte \u{2713}".into(), "q".repeat(300)] {
            let text = scrambled("me192.0.2.7", password.as_bytes());
            assert_eq!(back(&text, "me", "192.0.2.7").unwrap(), password.as_bytes());
        }
        assert_eq!(back(&scrambled("me192.0.2.7", b""), "me", "192.0.2.7"), Err(Answer::Empty));
        assert_eq!(back("", "me", "192.0.2.7"), Err(Answer::Empty));
        // under a master password: the flag, the mark, then what AES made
        assert_eq!(back("A35D00112233445566778899AABBCCDD", "me", "192.0.2.7"), Err(Answer::Master));
        // of the time before the flag: a length, a shift, the password alone
        assert_eq!(back("5E5C3D3E", "me", "192.0.2.7"), Err(Answer::NoFit));
    }

    #[test]
    fn a_text_that_is_none_is_refused() {
        let good = scrambled("me192.0.2.7", b"kettle");
        let long = "A3".repeat(MAX_TEXT / 2 + 1);
        for bad in [&good[..good.len() - 1], &good.to_lowercase(), &good.replace("A3", "A "), &long, "A3", "A35C", "A35C51", "A35C515E5C", "A35E5C", "A35C515C3139", "\u{e9}"] {
            assert_eq!(back(bad, "me", "192.0.2.7"), Err(Answer::Unreadable), "{bad:?}");
        }
        for password in [&b"a\nb"[..], b"a\0b", &[b'x'; MAX_VALUE + 1]] {
            assert_eq!(back(&scrambled("me192.0.2.7", password), "me", "192.0.2.7"), Err(Answer::Unreadable));
        }
    }

    #[test]
    fn it_goes_under_the_name_of_the_account() {
        let t = TempTree::new("netbox");
        let store = Store::quick(&t.path("secrets.json"));
        store.create(&Secret::new(b"walnut harbour")).unwrap();
        let text = Secret::new(scrambled("me192.0.2.7", b"kettle").as_bytes());
        let take = |kind, user: &str, port| import(&store, kind, &text, user, "192.0.2.7", port);
        assert_eq!(take(Kind::Ssh, "you", None).unwrap(), Answer::NoFit);
        assert!(!store.has("ssh-password:you@192.0.2.7").unwrap());
        assert_eq!(take(Kind::Ssh, "me", Some(22)).unwrap(), Answer::Stored);
        assert_eq!(take(Kind::Ftp, "me", Some(21)).unwrap(), Answer::Stored);
        for name in ["ssh-password:me@192.0.2.7:22", "ftp-password:me@192.0.2.7:21"] {
            assert_eq!(store.get(name).unwrap().unwrap().bytes(), b"kettle");
        }
        // a field that no session may have, and a store that is locked
        for (user, port) in [("", None), ("-me", None), ("me", Some(0))] {
            assert_eq!(take(Kind::Ssh, user, port).unwrap_err().code, Code::InvalidArgument);
        }
        store.lock();
        let e = take(Kind::Ssh, "me", None).unwrap_err();
        assert_eq!(e.code, Code::Other(secrets::LOCKED));
        assert!(!format!("{e:?} {text:?}").contains("kettle"));
    }
}

//! FTP panels, plain (RFC 959, 2428, 3659) and with TLS (RFC 4217).
//!
//! A location is `ftp:<site>/<path>`. A session starts no program: it is one
//! control connection of this process, made with the crate `suppaftp`, and a
//! data connection for each listing and each file. It lives here and not among
//! the sessions of `sftp.rs`, which all have a child process; `sftp::Sites` is
//! the front of both (`state`, `question`, `answer`, `close`), and a site has
//! one session of any kind.
//!
//! Where it connects. To the host and the port of the site, and nowhere else.
//! The answer to `PASV` holds an address: only its port is used, and the data
//! connection goes to the address the control connection has at its other end.
//! `EPSV` comes first, which names no address; a server that does not know it
//! gets `PASV`. With `passive` off the server connects to us: the listener is
//! bound to the address of the control connection on this side, takes one
//! connection, from the address at the other end only, and is closed.
//!
//! One thing at a time. The control connection belongs to who has the turn
//! (`Turn`); a file that is read or written keeps it until its end. When the
//! thread that reads a file wants the session for something else, as a copy
//! from a site to itself does, the rest of the file is fetched into a private
//! file first (`Down::park`).
//!
//! Time. Connecting, and each read and write, has the time limit of the
//! session. A cancel ends a transfer at once; one that comes while an answer of
//! the server is due waits `GRACE` for it, and then the session ends, since
//! nobody could tell the late answer from the next one. (With `passive` off the
//! crate waits for the connection of the server to the end of the time limit,
//! also in a session that ended.) After an upload with TLS the crate reads the
//! data connection to its end; a server that goes on sending there is cut off by
//! a cancel, or after `CLOSING`. A session that ended stays ended, and nothing
//! here connects again.
//!
//! Answers. The crate takes the first line that begins with a number and a
//! blank as the end of an answer. A text of somebody else in it (the message of
//! a folder) can end it too early, and each later answer would then belong to
//! the question before. Where the number of the last line is not that of the
//! first the session ends as `protocol`. (Not seen here, since the crate keeps
//! them: the answer after a transfer that went well, and the good ones to
//! `AUTH`, `PBSZ`, `PROT`, `TYPE`, `EPSV`, `PASV` and `PORT`. The answer that
//! begins a transfer may have two numbers, since glFTPd gives such; if it was
//! too short the next one does not fit.)
//!
//! TLS. The only command before the handshake is `AUTH TLS`; after it come
//! `PBSZ 0`, `PROT P` and the user, and each has to be taken. There is no way
//! back to plain. TLS from the first byte ("implicit") is refused: `suppaftp`
//! has it only among its deprecated calls.
//!
//! The certificate. There is no list of authorities here, as there is none for
//! the key of an SSH host: the first certificate of a host and port is shown
//! to the user, and the one he takes is pinned by the SHA-256 of its bytes.
//! `Trust` replaces the check of the chain and the name by that; the signature
//! of the handshake is checked by rustls. Without a pin the handshake is made
//! to its end, so that the server has shown that it has the key, and the
//! connection is closed before a byte is sent over it. Then the user is asked,
//! and a second connection is made with his answer as the pin. A server that
//! shows another certificate than the pinned one is `ftp-certificate`, and the
//! caller has no way to say yes to it. Data connections have the same rule and
//! the TLS session of the control connection, which some servers ask for.
//!
//! The end of a data connection. With TLS it has to be marked by the server;
//! without the mark somebody on the way may have cut it. A file whose length
//! is known and right is taken all the same, a listing is not.
//!
//! The password comes from the secret store, was typed, or the user is asked,
//! as for ssh (`askpass::Desk`), when the server wants one. It is given once.
//! Its item is `ftp-password:<user>@<host>[:<port>]`: another word than the
//! item of an SSH host has, so neither is sent to the other. `suppaftp` keeps
//! the line it sends in memory that is not wiped. An answer of the server that
//! holds the password is not shown.
//!
//! Names are bytes, as in `sftp.rs`; `Raw` carries them through the crate. A
//! path with a control character goes into no command. A name with one, a name
//! with a `/`, `.` or `..` that is not marked as the folder itself, and a line
//! of a listing in no form that is known are shown as an entry whose name has a
//! control character (`unreadable`), so no operation takes them.
//!
//! Listings. `MLSD` where the server says it has `MLST`: exact names, sizes and
//! times in UTC. Else `CWD` and `LIST`, in the form of `ls -l` or that of
//! Windows. The times of these have no zone and are taken as UTC, and files
//! whose name begins with a dot are there when the server shows them. A size
//! and a time are hints. A link is shown as a link and not followed: its row
//! may say where it leads, never to what.
//!
//! One entry (`look`). With `MLST` one command. Else the folder it is in is
//! listed, with one shortcut: a file that a listing of the last `FRESH` had as a
//! file, or did not have, is asked for with `SIZE`, and a name it did not have
//! and that neither `SIZE` nor `CWD` finds is not there. So a copy of many
//! files does not list the folder for each. Whether an entry is a folder is
//! always said by a listing that was made for the question: `CWD` goes through
//! links.
//!
//! The folders on the way to an entry that is about to go or to be replaced
//! (`no_folder`). With `MLST` one command for each, every time. Else each needs a
//! listing of the folder above it, which can be long, so a yes holds for `HELD`:
//! a folder that becomes a link in that time is not noticed there. A server that
//! shows a link as the folder it leads to gives no sign at all.
//!
//! Writing. `<start>~<16 hex>.connav-part` is written with `STOR`, its size is
//! asked for (`SIZE`) and compared, and `RNFR` and `RNTO` give it its name. FTP
//! has no command that makes a file only when the name is free. So `Create`
//! looks right before the rename. A look can miss a file (a listing without
//! the names that begin with a dot, a file nobody may read), so then `RNFR` with
//! the name of the target asks too (`Turn::vacant`): a server that would rename
//! it has it. Some take any name there and look at it when `RNTO` comes: the
//! first yes of a session is tried with a random name, and when that gets a yes
//! too, the look has to do, and a note says so. An answer that leaves it open
//! (a number from 400 to 499, "busy", "permission denied") ends the write.
//!
//! A file that somebody makes between that and the rename is replaced on most
//! servers, and so is one that the server hides from `RNFR` as well; the name of
//! the part file is not looked for. A rename that changes only the case of a
//! name does not ask, since a server that takes both for one has the entry
//! itself there: where they are two, a file that the look missed is replaced. A
//! server that does not rename onto a file gets the old one renamed aside first.
//! `Append` is unsupported: it could not be undone.
//!
//! Rights. A file that is replaced hands its mode on where the server has
//! `SITE CHMOD`; its owner and group nobody can hand on, and no job can want
//! them kept (`Writer::keep_rights` is the refusal every place has by default).
//! Else a source that its group or others may not read hands its mode on
//! (`WriteOptions::unix_mode`), without the right to write for them: the mask of
//! the server is not known, and 022 is the usual one. Any other new file has
//! the rights the server gives it.
//!
//! The mode of the old file can be missing: `MLSD` without `UNIX.mode`, a
//! listing in the form of Windows, a name with a dot that only `SIZE` finds.
//! Then `LIST -a` is tried (`Session::mode_of`), which shows it on most servers
//! that have such modes. Where that says nothing either, and the source hands
//! no mode on, the new file is for its owner alone (0600), and
//! `commit_and_tell` says `owner-only`.
//!
//! When others may not read the new file, the part file is made empty and closed
//! to them (0600), and a second `STOR` fills it. That holds where the server
//! keeps the rights of a file it writes again. One that writes to a hidden file
//! first, or makes the file anew, gives the content its usual rights during the
//! upload; the finished file is closed all the same, by the last `SITE CHMOD`.
//! One that forbids to overwrite refuses the second `STOR`, and one that stores
//! it under another name leaves the part file empty: so after two `STOR`s the
//! size has to be known, from `SIZE` or from a listing. Without `SITE CHMOD` the
//! part file has the rights the server gives a new file, during the upload and
//! after it.
//!
//! What it can do is found out at the start: rights where `SITE CHMOD` is named
//! by `FEAT` or `SITE HELP`, times with `MFMT`, else with `MDTM` and a time,
//! which is tried on the first file that has one. (`Provider::caps_at`: it is
//! not the same for two sites.) A new folder has the rights the server gives it
//! and is not closed while it is filled, as it is over SFTP.

use std::collections::{HashMap, VecDeque};
use std::fs::File;
use std::io::{self, ErrorKind, Read, Seek, SeekFrom, Write};
use std::net::{Shutdown, SocketAddr, TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex, OnceLock, Weak};
use std::thread::ThreadId;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{ClientConfig, ClientConnection, DigitallySignedStruct, SignatureScheme, StreamOwned};
use sha2::{Digest, Sha256};
use suppaftp::types::FileType;
use suppaftp::{DataStream, Encoding, FtpError, FtpResult, ImplFtpStream, Mode, Status, TlsConnector, TlsStream, TransferStream};

use crate::askpass::{Desk, WRONG_PASSWORD};
use crate::engine::Shared;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::local::PART_SUFFIX;
use crate::location::{Location, FTP};
use crate::ops::{beside, OLD_SUFFIX};
use crate::provider::{
    one_by_one, Attrs, Caps, Control, Entry, Provider, Reader, Stat, Target, WriteMode, WriteOptions, Writer, DIR, EXEC, HIDDEN, LINK, OWNER_ONLY, SPECIAL,
};
use crate::scpshell::{civil, copy_error, mode_of, moment, month, number, private_file, room_for, wait, LISTING, NAMES_MOST, PART, PIECE, SECOND};
use crate::secrets::{self, Secret, Store};
use crate::sftp::{about, changed, last_name, location_of, not_connected, of_session, shown, sibling, Opened, State, MAX_NAME, NOT_CONNECTED, PATIENCE, PROTOCOL, S_IFDIR, S_IFLNK, S_IFMT, S_IFREG, START_TIMEOUT, TICK};
use crate::sshproc::clean;
use crate::sys;
use crate::text::Text;

/// The code of the error: the server shows another certificate than the pinned
/// one. The detail is the SHA-256 of the one it shows, 64 hex digits, and
/// nothing else.
pub const WRONG_CERTIFICATE: &str = "ftp-certificate";
/// The port of a site that names none.
pub const PORT: u16 = 21;
/// How long a cancelled call still waits for the server.
const GRACE: Duration = Duration::from_secs(2);
/// How long the end of an upload with TLS may take on the data connection.
const CLOSING: Duration = Duration::from_secs(5);
/// Bytes, and the time, for what a server still says there before that.
const LEFT_OVER: (usize, Duration) = (64 << 10, Duration::from_millis(50));
/// After so many bytes of a file whose size nobody said, the free space of the
/// disk for private copies is looked at again.
const LOOK_AGAIN: u64 = 8 << 20;
/// How long a listing helps to say what is not in its folder.
const FRESH: Duration = Duration::from_secs(60);
/// The entries of a listing that is kept for that.
const REMEMBERED: usize = 100_000;
/// How long the folders on the way to an entry count as looked at, on a server
/// that says it only with listings (module text).
const HELD: Duration = Duration::from_secs(5);
/// Bytes a reader passes over before it asks for the file from there.
const NEAR: u64 = 1 << 20;
/// Characters of an answer of the server that are shown.
const SHOWN: usize = 300;
const NOTES_KEPT: usize = 32;
/// The sign in the name of an entry that cannot be read: U+001A, "substitute".
const ODD: u32 = 0x1A;

type Line = ImplFtpStream<Secured>;
type Flow = TransferStream<Secured>;

// ---------------------------------------------------------------------------
// what a session is opened with
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tls {
    /// Everything crosses the network as it is, the password too.
    Plain,
    /// `AUTH TLS` before anything else.
    Explicit,
    /// Refused (module text).
    Implicit,
}

/// How a session is opened.
#[derive(Clone, Debug)]
pub struct Options {
    pub host: Text,
    pub port: Option<u32>,
    pub user: Text,
    pub tls: Tls,
    /// We connect for the data, and the server does not.
    pub passive: bool,
    /// As `sftp::OpenOptions::start`.
    pub start: Option<Text>,
    /// The time limit of each step (module text).
    pub timeout: Duration,
    /// The SHA-256 of the certificate the user has taken. None: he is asked.
    pub pin: Option<[u8; 32]>,
    /// A password the user typed, whether it goes into the secret store once it
    /// was taken, and whether what the store has is given.
    pub password: Option<Secret>,
    pub save: bool,
    pub saved: bool,
}

impl Options {
    pub fn new(host: &str, port: Option<u32>, user: &str, tls: Tls) -> Options {
        Options {
            host: host.into(),
            port,
            user: user.into(),
            tls,
            passive: true,
            start: None,
            timeout: START_TIMEOUT,
            pin: None,
            password: None,
            save: false,
            saved: true,
        }
    }

    /// `invalid-argument` for a field that may not be what it is, with the rule
    /// as the detail: a host as `sshproc.rs` has it, a port of 1 to 65535, a
    /// user of 1 to 255 bytes without a control character.
    pub fn check(&self) -> Result<()> {
        crate::sshproc::site_args(&crate::sshproc::Site { host: self.host.clone(), port: self.port, ..Default::default() })?;
        let bytes = self.user.to_bytes().unwrap_or_default();
        if bytes.is_empty() || bytes.len() > 255 || has_control(&self.user) {
            return Err(Error::new(Code::InvalidArgument).with_detail("user: 1 to 255 bytes without a control character (FTP has no sign-in without a user)"));
        }
        if self.tls == Tls::Implicit {
            return Err(Error::new(Code::Unsupported).with_detail("TLS from the first byte (\"implicit\", port 990) is not supported: only TLS after AUTH TLS (\"explicit\")"));
        }
        Ok(())
    }

    /// The name of the password in the secret store; None: it can have none.
    pub fn item(&self) -> Option<String> {
        let (user, host) = (self.user.to_str()?, self.host.to_str()?.to_ascii_lowercase());
        let host = if host.contains(':') { format!("[{host}]") } else { host };
        let port = self.port.map_or(String::new(), |port| format!(":{port}"));
        let name = format!("ftp-password:{user}@{host}{port}");
        secrets::check_name(&name).is_ok().then_some(name)
    }
}

fn is_control(c: u32) -> bool {
    c < 0x20 || (0x7f..0xa0).contains(&c)
}

fn has_control(text: &Text) -> bool {
    text.chars().any(is_control)
}

/// Bytes as a text of the crate and back: a character for each byte.
#[derive(Debug)]
struct Raw;

impl Encoding for Raw {
    fn decode(&self, bytes: &[u8]) -> String {
        bytes.iter().map(|b| char::from(*b)).collect()
    }

    fn encode(&self, text: &str) -> io::Result<Vec<u8>> {
        text.chars().map(|c| u8::try_from(u32::from(c)).map_err(|_| ErrorKind::InvalidInput.into())).collect()
    }
}

/// The word a command has for these bytes.
fn word(bytes: &[u8]) -> Result<String> {
    if has_control(&Text::from_bytes(bytes)) {
        return Err(Error::new(Code::InvalidName).with_detail("a name with a control character goes into no command of FTP"));
    }
    Ok(Raw.decode(bytes))
}

// ---------------------------------------------------------------------------
// TLS
// ---------------------------------------------------------------------------

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// The rule for the certificate (module text).
#[derive(Debug)]
struct Trust {
    provider: Arc<CryptoProvider>,
    pin: Option<[u8; 32]>,
    /// The last certificate a server showed.
    seen: Mutex<Option<Vec<u8>>>,
    /// It was not the pinned one.
    other: AtomicBool,
    /// A handshake was made to its end.
    made: AtomicBool,
}

impl ServerCertVerifier for Trust {
    fn verify_server_cert(&self, own: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: &ServerName<'_>, _: &[u8], _: UnixTime) -> std::result::Result<ServerCertVerified, rustls::Error> {
        *lock(&self.seen) = Some(own.to_vec());
        if self.pin.is_some_and(|pin| Sha256::digest(own)[..] != pin) {
            self.other.store(true, Ordering::Release);
            return Err(rustls::CertificateError::ApplicationVerificationFailure.into());
        }
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(&self, message: &[u8], cert: &CertificateDer<'_>, signed: &DigitallySignedStruct) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(message, cert, signed, &self.provider.signature_verification_algorithms)
    }

    fn verify_tls13_signature(&self, message: &[u8], cert: &CertificateDer<'_>, signed: &DigitallySignedStruct) -> std::result::Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(message, cert, signed, &self.provider.signature_verification_algorithms)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.provider.signature_verification_algorithms.supported_schemes()
    }
}

/// Makes the TLS of a session: its control connection, then each data
/// connection.
struct Handshake {
    config: Arc<ClientConfig>,
    trust: Arc<Trust>,
    name: ServerName<'static>,
    wire: Arc<Wire>,
    /// The control connection has its TLS.
    first: AtomicBool,
}

impl std::fmt::Debug for Handshake {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Handshake")
    }
}

impl Handshake {
    fn new(options: &Options, pin: Option<[u8; 32]>, wire: &Arc<Wire>) -> Result<Handshake> {
        let bad = |e: rustls::Error| Error::new(Code::Internal).with_detail(e.to_string());
        // Deprecated for one reason: ring has no key exchange that holds
        // against a quantum computer. rustls has no other way to its ring
        // provider, and the other library (aws-lc-rs) is none we may have.
        #[allow(deprecated)]
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let trust = Arc::new(Trust { provider: provider.clone(), pin, seen: Mutex::default(), other: AtomicBool::new(false), made: AtomicBool::new(false) });
        let config = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(bad)?
            .dangerous()
            .with_custom_certificate_verifier(trust.clone())
            .with_no_client_auth();
        // (a name TLS has no form for: the address stands for it)
        let named = options.host.to_str().and_then(|host| ServerName::try_from(host.to_string()).ok());
        let name = match (named, wire.peer.get()) {
            (Some(name), _) => name,
            (None, Some(peer)) => ServerName::from(peer.ip()),
            (None, None) => return Err(Error::new(Code::Internal)),
        };
        Ok(Handshake { config: Arc::new(config), trust, name, wire: wire.clone(), first: AtomicBool::new(true) })
    }
}

impl TlsConnector for Handshake {
    type Stream = Secured;

    fn connect(&self, _: &str, mut stream: TcpStream) -> FtpResult<Secured> {
        let control = self.first.swap(false, Ordering::AcqRel);
        if !control {
            self.wire.hold_data(&stream).map_err(FtpError::ConnectionError)?;
        }
        let mut conn = ClientConnection::new(self.config.clone(), self.name.clone()).map_err(|e| FtpError::SecureError(e.to_string()))?;
        while conn.is_handshaking() {
            conn.complete_io(&mut stream).map_err(|e| FtpError::SecureError(e.to_string()))?;
        }
        self.trust.made.store(true, Ordering::Release);
        let made = Secured { stream: StreamOwned::new(conn, stream), wrote: false };
        if self.trust.pin.is_none() {
            // nothing is sent over it (module text)
            return Err(FtpError::SecureError("the certificate is not known yet".into()));
        }
        Ok(made)
    }
}

/// A connection with TLS. Dropping it says goodbye.
struct Secured {
    stream: StreamOwned<ClientConnection, TcpStream>,
    wrote: bool,
}

impl std::fmt::Debug for Secured {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Secured")
    }
}

impl Read for Secured {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.stream.read(buf)
    }
}

impl Write for Secured {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.wrote = true;
        self.stream.write(buf)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}

impl TlsStream for Secured {
    type InnerStream = Secured;

    fn tcp_stream(self) -> FtpResult<TcpStream> {
        self.stream.sock.try_clone().map_err(FtpError::ConnectionError)
    }

    fn get_ref(&self) -> &TcpStream {
        &self.stream.sock
    }

    fn mut_ref(&mut self) -> &mut Secured {
        self
    }
}

impl Drop for Secured {
    fn drop(&mut self) {
        let StreamOwned { conn, sock } = &mut self.stream;
        if self.wrote && sock.set_read_timeout(Some(Duration::from_millis(1))).is_ok() {
            // After an upload the tickets for the next connection are still
            // unread: TLS 1.3 gives one away for each data connection.
            let (began, mut left) = (Instant::now(), LEFT_OVER.0);
            while left > 0 && began.elapsed() < LEFT_OVER.1 {
                match conn.read_tls(sock) {
                    Ok(n) if n > 0 && conn.process_new_packets().is_ok() => left = left.saturating_sub(n),
                    _ => break,
                }
            }
        }
        conn.send_close_notify();
        let _ = conn.write_tls(sock);
    }
}

/// What a certificate says of itself, for the user: subject, issuer, first and
/// last day. A part that cannot be read is empty.
fn facts_of(der: &[u8]) -> [String; 4] {
    /// The next value: its tag, its content, and what follows it.
    fn next(der: &[u8]) -> Option<(u8, &[u8], &[u8])> {
        let (&tag, rest) = der.split_first()?;
        let (&first, rest) = rest.split_first()?;
        let (len, rest) = if first < 0x80 {
            (usize::from(first), rest)
        } else {
            let n = usize::from(first & 0x7f);
            if n == 0 || n > 4 || rest.len() < n {
                return None;
            }
            (rest[..n].iter().fold(0usize, |len, b| len << 8 | usize::from(*b)), &rest[n..])
        };
        (rest.len() >= len).then(|| (tag, &rest[..len], &rest[len..]))
    }
    fn name(mut der: &[u8]) -> String {
        let mut parts = Vec::new();
        while let Some((_, set, rest)) = next(der) {
            der = rest;
            let part = next(set).and_then(|(_, pair, _)| {
                let (_, oid, value) = next(pair)?;
                let (tag, value, _) = next(value)?;
                let what = match oid {
                    [0x55, 0x04, 3] => "CN",
                    [0x55, 0x04, 6] => "C",
                    [0x55, 0x04, 7] => "L",
                    [0x55, 0x04, 8] => "ST",
                    [0x55, 0x04, 10] => "O",
                    [0x55, 0x04, 11] => "OU",
                    _ => return None,
                };
                // a BMPString has two bytes for each character
                let value = if tag == 0x1e {
                    let wide: Vec<u16> = value.chunks_exact(2).map(|c| u16::from_be_bytes([c[0], c[1]])).collect();
                    String::from_utf16_lossy(&wide).into_bytes()
                } else {
                    value.to_vec()
                };
                Some(format!("{what}={}", clean(&value).replace('\n', " ")))
            });
            parts.extend(part);
            if parts.len() == 8 {
                break;
            }
        }
        parts.join(", ").chars().take(200).collect()
    }
    fn day(tag: u8, value: &[u8]) -> String {
        let digits = std::str::from_utf8(value).ok().filter(|said| said.len() >= 10 && said.is_ascii() && said.as_bytes()[..10].iter().all(u8::is_ascii_digit));
        match (tag, digits) {
            // UTCTime: 50 to 99 are of the last century (RFC 5280, 4.1.2.5.1)
            (0x17, Some(said)) => format!("{}{}-{}-{}", if said.as_bytes()[0] >= b'5' { "19" } else { "20" }, &said[..2], &said[2..4], &said[4..6]),
            (0x18, Some(said)) => format!("{}-{}-{}", &said[..4], &said[4..6], &said[6..8]),
            _ => String::new(),
        }
    }
    (|| {
        let (_, whole, _) = next(der)?;
        let (_, mut rest, _) = next(whole)?;
        if rest.first() == Some(&0xa0) {
            rest = next(rest)?.2; // the version
        }
        rest = next(rest)?.2; // the serial number
        rest = next(rest)?.2; // the algorithm
        let (_, issuer, rest) = next(rest)?;
        let (_, dates, rest) = next(rest)?;
        let (_, subject, _) = next(rest)?;
        let (tag, from, dates) = next(dates)?;
        let (till_tag, till, _) = next(dates)?;
        Some([name(subject), name(issuer), day(tag, from), day(till_tag, till)])
    })()
    .unwrap_or_default()
}

// ---------------------------------------------------------------------------
// the connections
// ---------------------------------------------------------------------------

/// The call that is under way, for the thread that watches it.
#[derive(Default)]
struct Doing {
    ctl: Option<Control>,
    /// It moves data: to stop it, the connection for the data is ended, and
    /// the session goes on.
    data: bool,
    /// The connection for the data is being closed, and has until then.
    until: Option<Instant>,
    /// When it was found cancelled.
    since: Option<Instant>,
    over: bool,
}

/// The sockets of a session, for those who have to end them.
struct Wire {
    timeout: Duration,
    /// The other end of the control connection.
    peer: OnceLock<SocketAddr>,
    control: Mutex<Option<TcpStream>>,
    data: Mutex<Option<TcpStream>>,
    ended: AtomicBool,
    /// How the next data connection is made.
    mode: Mutex<Mode>,
    /// Data connections that were tried, and why the last one was not made.
    dials: AtomicUsize,
    trouble: Mutex<Option<Error>>,
    doing: Mutex<Doing>,
    wake: Condvar,
}

/// Runs a call that connects on a thread of its own and waits for it; `stop`
/// says when nobody waits any more. The thread ends with its own time limit.
fn dial(work: impl FnOnce() -> io::Result<TcpStream> + Send + 'static, stop: impl Fn() -> Result<()>) -> Result<TcpStream> {
    let (send, got) = mpsc::channel();
    let run = move || {
        let _ = send.send(work());
    };
    sys::spawn("connav-ftp-dial", run).map_err(|e| Error::from_io_bare(&e).with_detail("cannot start a thread"))?;
    loop {
        stop()?;
        match got.recv_timeout(TICK) {
            Ok(Ok(stream)) => return Ok(stream),
            Ok(Err(e)) => {
                let late = matches!(e.kind(), ErrorKind::TimedOut | ErrorKind::WouldBlock);
                let code = if late { Code::TimedOut } else { Code::Other(NOT_CONNECTED) };
                return Err(Error::new(code).with_detail(format!("cannot connect: {e}")));
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => return Err(Error::new(Code::Internal).with_detail("a connection was not made")),
        }
    }
}

impl Wire {
    fn new(timeout: Duration, passive: bool) -> Wire {
        Wire {
            timeout,
            mode: Mutex::new(if passive { Mode::ExtendedPassive } else { Mode::Active }),
            peer: OnceLock::new(),
            control: Mutex::default(),
            data: Mutex::default(),
            ended: AtomicBool::new(false),
            dials: AtomicUsize::new(0),
            trouble: Mutex::default(),
            doing: Mutex::default(),
            wake: Condvar::new(),
        }
    }

    fn patient(&self, stream: &TcpStream) -> io::Result<()> {
        stream.set_read_timeout(Some(self.timeout))?;
        stream.set_write_timeout(Some(self.timeout))
    }

    /// Must a call that waits stop?
    fn check(&self) -> Result<()> {
        if self.ended.load(Ordering::Acquire) {
            return Err(not_connected("the session was closed"));
        }
        lock(&self.doing).ctl.as_ref().map_or(Ok(()), Control::check)
    }

    fn hold(&self, place: &Mutex<Option<TcpStream>>, stream: &TcpStream) -> io::Result<()> {
        *lock(place) = Some(stream.try_clone()?);
        if self.ended.load(Ordering::Acquire) {
            self.shut();
        }
        Ok(())
    }

    /// A new data connection: with its time limits, and where `shut` finds it.
    fn hold_data(&self, stream: &TcpStream) -> io::Result<()> {
        self.patient(stream)?;
        self.hold(&self.data, stream)
    }

    /// The data connection is about to be closed: no second handle may keep
    /// it open.
    fn release_data(&self) {
        *lock(&self.data) = None;
    }

    /// Closes the control connection, and the session goes on without it.
    fn hang_up(&self) {
        if let Some(stream) = lock(&self.control).take() {
            let _ = stream.shutdown(Shutdown::Both);
        }
    }

    fn shut(&self) {
        self.ended.store(true, Ordering::Release);
        for place in [&self.data, &self.control] {
            if let Some(stream) = lock(place).take() {
                let _ = stream.shutdown(Shutdown::Both);
            }
        }
    }

    /// The control connection to one of the addresses of the host.
    fn reach(&self, host: &str, port: u16) -> Result<TcpStream> {
        // a second connection, after the question for the certificate, goes to
        // the address the first one had: the pin is for what was seen there
        let (host, limit, known) = (host.to_string(), self.timeout, self.peer.get().copied());
        let work = move || {
            let until = Instant::now() + limit;
            let mut last = io::Error::new(ErrorKind::NotFound, "the host has no address");
            let all: Vec<SocketAddr> = match known {
                Some(at) => vec![at],
                None => (host.as_str(), port).to_socket_addrs()?.collect(),
            };
            for at in all {
                let left = until.saturating_duration_since(Instant::now()).max(Duration::from_millis(1));
                match TcpStream::connect_timeout(&at, left) {
                    Ok(stream) => return Ok(stream),
                    Err(e) => last = e,
                }
            }
            Err(last)
        };
        let stream = dial(work, || self.check())?;
        let ready = self.patient(&stream).and_then(|()| stream.set_nodelay(true)).and_then(|()| stream.peer_addr());
        let peer = ready.map_err(|e| not_connected(format!("cannot connect: {e}")))?;
        let _ = self.peer.set(peer);
        self.hold(&self.control, &stream).map_err(|e| not_connected(format!("cannot connect: {e}")))?;
        Ok(stream)
    }

    /// A passive data connection: to the port the server named, at the address
    /// the control connection goes to. The address in its answer is not used.
    fn reach_data(&self, named: SocketAddr) -> FtpResult<TcpStream> {
        self.dials.fetch_add(1, Ordering::AcqRel);
        let made = (|| {
            let mut at = *self.peer.get().ok_or_else(|| Error::new(Code::Internal))?;
            if named.port() == 0 {
                return Err(Error::new(Code::Io).with_detail("the server names no port for the data"));
            }
            at.set_port(named.port());
            let limit = self.timeout;
            let stream = dial(move || TcpStream::connect_timeout(&at, limit), || self.check())?;
            self.hold_data(&stream).map_err(|e| Error::from_io_bare(&e))?;
            Ok(stream)
        })();
        made.map_err(|mut e| {
            if e.code == Code::Other(NOT_CONNECTED) {
                // (the session goes on: only its data did not come through)
                e.code = Code::Io;
                e.detail = e.detail.map(|said| format!("no connection for the data: {said}"));
            }
            *lock(&self.trouble) = Some(e);
            FtpError::DataConnectionAlreadyOpen
        })
    }

    fn begin(&self, ctl: &Control, data: bool, until: Option<Instant>) {
        let mut doing = lock(&self.doing);
        (doing.ctl, doing.data, doing.until, doing.since) = (Some(ctl.clone()), data, until, None);
        drop(doing);
        self.wake.notify_all();
    }

    fn end(&self) {
        lock(&self.doing).ctl = None;
    }
}

/// Ends a session whose call was cancelled and does not come back (module text,
/// "Time").
fn watch(wire: &Wire, session: &Weak<Session>) {
    let mut doing = lock(&wire.doing);
    loop {
        if doing.over {
            return;
        }
        let Some(ctl) = &doing.ctl else {
            doing = wire.wake.wait(doing).unwrap_or_else(|poisoned| poisoned.into_inner());
            continue;
        };
        let stop = ctl.check().is_err();
        if stop && doing.data || doing.until.is_some_and(|until| stop || Instant::now() >= until) {
            // (after the connection for the data was closed the answer is due)
            if doing.data {
                doing.ctl = None;
            }
            doing.until = None;
            if let Some(stream) = &*lock(&wire.data) {
                let _ = stream.shutdown(Shutdown::Both);
            }
            continue;
        }
        if stop && doing.since.get_or_insert_with(Instant::now).elapsed() >= GRACE {
            drop(doing);
            if let Some(s) = session.upgrade() {
                s.fail(Code::Other(NOT_CONNECTED), "a call was given up while the server owed an answer, and none came: the session had to end");
            }
            return;
        }
        doing = wait(&wire.wake, doing);
    }
}

// ---------------------------------------------------------------------------
// the session
// ---------------------------------------------------------------------------

/// The open FTP sessions of one engine, by their site.
#[derive(Clone, Default)]
pub struct Sessions(pub(crate) Arc<Mutex<HashMap<Text, Arc<Session>>>>);

#[derive(Default)]
struct Inner {
    dead: Option<Error>,
    opened: Option<Opened>,
    notes: VecDeque<String>,
    /// What the server said while the session opened.
    said: String,
}

/// Who uses the control connection.
#[derive(Default)]
struct Turns {
    line: Option<Line>,
    busy: bool,
    /// The file that is read, and by which thread.
    down: Option<(ThreadId, Weak<Mutex<Down>>)>,
    /// The thread that writes a file.
    up: Option<ThreadId>,
}

/// How a server takes a time for a file.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Times {
    Mfmt,
    Mdtm,
    /// `MDTM` with a time was not tried yet.
    Untried,
    No,
}

/// What the server can do.
#[derive(Debug)]
struct Server {
    mlst: bool,
    rest: bool,
    chmod: bool,
}

/// What a listing said, for a moment (module text, "One entry").
struct Listed {
    folder: Vec<u8>,
    at: Instant,
    names: HashMap<Vec<u8>, Facts>,
}

pub(crate) struct Session {
    site: Text,
    /// Tells two sessions of a site apart (`State::pid`).
    serial: u32,
    desk: Desk,
    wire: Arc<Wire>,
    inner: Mutex<Inner>,
    turns: Mutex<Turns>,
    free: Condvar,
    server: OnceLock<Server>,
    times: Mutex<Times>,
    /// The first file that could not have its time was said.
    told: AtomicBool,
    /// Does a yes to `RNFR` say that something has the name (`Turn::vacant`)?
    /// Empty: nobody asked yet.
    tells: OnceLock<bool>,
    listed: Mutex<Option<Listed>>,
    /// The folders `no_folder` found to be folders, and when.
    held: Mutex<Option<(Vec<Text>, Instant)>>,
}

impl Drop for Session {
    fn drop(&mut self) {
        self.end();
        lock(&self.wire.doing).over = true;
        self.wire.wake.notify_all();
    }
}

/// The number of an answer: that of its last line.
fn number_of(body: &[u8]) -> u32 {
    let last = body.trim_ascii_end().split(|b| *b == b'\n').next_back().unwrap_or(&[]);
    last.get(..3).and_then(|n| std::str::from_utf8(n).ok()).and_then(number).unwrap_or(0)
}

/// Has the last line of an answer another number than the first (module text,
/// "Answers")?
fn mixed(body: &[u8]) -> bool {
    number_of(body) != body.get(..3).map_or(0, number_of)
}

const MIXED: &str = "an answer with two numbers: what comes next would not belong to its question";

/// An answer of the server, for a message.
fn said(body: &[u8]) -> String {
    clean(body).trim().chars().take(SHOWN).collect()
}

/// The error a server says with a number from 400 on.
fn refused(code: u32, body: &[u8]) -> Error {
    const WORDS: [(&str, Code); 26] = [
        ("no such file", Code::NotFound),
        ("no such directory", Code::NotFound),
        ("not found", Code::NotFound),
        ("cannot find", Code::NotFound),
        ("can't find", Code::NotFound),
        ("does not exist", Code::NotFound),
        ("doesn't exist", Code::NotFound),
        ("permission denied", Code::Permission),
        ("access is denied", Code::Permission),
        ("access denied", Code::Permission),
        ("not permitted", Code::Permission),
        ("file exists", Code::Exists),
        ("directory exists", Code::Exists),
        ("already exists", Code::Exists),
        ("not empty", Code::NotEmpty),
        ("not a directory", Code::NotADirectory),
        ("is a directory", Code::IsADirectory),
        ("no space left", Code::NoSpace),
        ("not enough space", Code::NoSpace),
        ("disk full", Code::NoSpace),
        ("quota", Code::NoSpace),
        ("read-only file system", Code::ReadOnly),
        ("being used", Code::Busy),
        ("resource busy", Code::Busy),
        ("name too long", Code::InvalidName),
        ("cross-device link", Code::CrossDevice),
    ];
    let words = said(body);
    let low = words.to_ascii_lowercase();
    // (the reason stands behind the name, which can have such words too)
    let known = WORDS.iter().filter_map(|(sign, kind)| Some((low.rfind(sign)? + sign.len(), *kind))).max_by_key(|(at, _)| *at);
    let kind = match (code, known) {
        (500 | 502 | 504, _) => Code::Unsupported,
        (_, Some((_, kind))) => kind,
        (501, _) => Code::InvalidArgument,
        (452 | 552, _) => Code::NoSpace,
        (530 | 532 | 553, _) => Code::Permission,
        _ => Code::Io,
    };
    Error::new(kind).with_detail(words)
}

/// The error of a call that comes after the end.
fn after(dead: &Error) -> Error {
    if dead.code == Code::Other(NOT_CONNECTED) {
        return dead.clone();
    }
    not_connected(format!("the session ended: {dead}"))
}

impl Session {
    fn dead(&self) -> Option<Error> {
        lock(&self.inner).dead.clone()
    }

    /// Ends the session with this error; the one it has, when it ended before.
    fn fail(&self, code: Code, why: impl Into<String>) -> Error {
        let e = lock(&self.inner).dead.get_or_insert_with(|| Error::new(code).with_detail(why)).clone();
        self.end();
        e
    }

    fn end(&self) {
        lock(&self.inner).dead.get_or_insert_with(|| not_connected("the session was closed"));
        self.wire.shut();
        self.desk.close();
        self.free.notify_all();
    }

    fn note(&self, what: String) {
        let mut inner = lock(&self.inner);
        if inner.notes.len() >= NOTES_KEPT {
            inner.notes.pop_front();
        }
        inner.notes.push_back(what);
    }

    fn heard(&self, body: &[u8]) {
        let mut inner = lock(&self.inner);
        if inner.said.len() < 8192 {
            let words = said(body);
            inner.said.push_str(&words);
            inner.said.push('\n');
        }
    }

    fn server(&self) -> Result<&Server> {
        self.server.get().ok_or_else(|| not_connected("the session is not open yet"))
    }

    /// The error of a call of the crate, and the number when the server refused
    /// it. Only then, and when a data connection was not made, the session
    /// goes on: after anything else the next answer would be a guess.
    fn sorted(&self, e: FtpError, ctl: &Control) -> (Error, u32) {
        if let Some(e) = lock(&self.wire.trouble).take() {
            return (e, 0);
        }
        if let Some(dead) = self.dead() {
            return (ctl.or(|| after(&dead)), 0);
        }
        let gone = Code::Other(NOT_CONNECTED);
        let e = match e {
            FtpError::UnexpectedResponse(answer) => {
                let code = number_of(&answer.body);
                if mixed(&answer.body) {
                    self.fail(Code::Other(PROTOCOL), MIXED)
                } else if code == 421 {
                    self.fail(gone, format!("the server ended the connection: {}", said(&answer.body)))
                } else if code < 400 {
                    self.fail(Code::Other(PROTOCOL), format!("an answer that does not belong to the question: {}", said(&answer.body)))
                } else {
                    return (refused(code, &answer.body), code);
                }
            }
            FtpError::ConnectionError(e) => match e.kind() {
                ErrorKind::TimedOut | ErrorKind::WouldBlock => self.fail(Code::TimedOut, "no answer in time"),
                ErrorKind::InvalidData => self.fail(Code::Other(PROTOCOL), e.to_string()),
                ErrorKind::InvalidInput => return (Error::new(Code::InvalidName).with_detail("a name that goes into no command of FTP"), 0),
                _ => self.fail(gone, format!("the connection is lost: {e}")),
            },
            FtpError::SecureError(why) => self.fail(gone, format!("no protected connection: {why}")),
            FtpError::BadResponse | FtpError::InvalidAddress(_) => self.fail(Code::Other(PROTOCOL), "an answer that is none of FTP"),
            FtpError::DataConnectionAlreadyOpen => self.fail(Code::Internal, "two transfers at a time"),
        };
        (ctl.or(|| e), 0)
    }

    /// What `Sites::state` says.
    pub(crate) fn state(&self) -> State {
        let inner = lock(&self.inner);
        let phase = match (&inner.dead, &inner.opened) {
            (Some(_), _) => "closed",
            (None, Some(_)) => "connected",
            (None, None) => "connecting",
        };
        let mut notes: Vec<String> = inner.notes.iter().cloned().collect();
        let mut question = None;
        if phase == "connecting" {
            notes.extend(self.desk.notes());
            question = self.desk.open();
        }
        State { phase, opened: inner.opened.clone(), messages: inner.said.clone(), notes, pid: self.serial, error: inner.dead.clone(), question }
    }

    pub(crate) fn desk(&self) -> &Desk {
        &self.desk
    }

    pub(crate) fn alive(&self) -> bool {
        self.dead().is_none()
    }

    /// Ends the session, for the user or the end of the engine.
    pub(crate) fn close(&self) {
        self.end();
    }
}

/// The right to talk to the server. Dropping it gives it on.
struct Turn {
    s: Arc<Session>,
    line: Option<Line>,
    /// The number with which the server refused the last command; 0: it did
    /// not.
    refused: u32,
}

impl Drop for Turn {
    fn drop(&mut self) {
        let mut turns = lock(&self.s.turns);
        *turns = Turns { line: self.line.take(), ..Turns::default() };
        drop(turns);
        self.s.free.notify_all();
    }
}

impl Turn {
    fn take(s: &Arc<Session>, ctl: &Control) -> Result<Turn> {
        let me = std::thread::current().id();
        let mut turns = lock(&s.turns);
        loop {
            if let Some(dead) = s.dead() {
                return Err(after(&dead));
            }
            ctl.check()?;
            if !turns.busy {
                break;
            }
            if turns.up == Some(me) {
                return Err(Error::new(Code::Busy).with_detail("a file is on its way to this site, and it is the same thread that sends it"));
            }
            let mine = turns.down.as_ref().filter(|(who, _)| *who == me).and_then(|(_, down)| down.upgrade());
            if let Some(down) = mine {
                drop(turns);
                if let Ok(mut down) = down.try_lock() {
                    down.park(ctl)?;
                }
                turns = lock(&s.turns);
                if !turns.busy {
                    break;
                }
            }
            turns = wait(&s.free, turns);
        }
        let Some(line) = turns.line.take() else { return Err(not_connected("the session is not open yet")) };
        turns.busy = true;
        Ok(Turn { s: s.clone(), line: Some(line), refused: 0 })
    }

    /// One call of the crate.
    fn call<T>(&mut self, ctl: &Control, what: impl FnOnce(&mut Line) -> FtpResult<T>) -> Result<T> {
        self.refused = 0;
        ctl.check()?;
        self.call_until(ctl, None, what)
    }

    /// `call`, with the time the connection for the data has for its end. It
    /// begins also after a cancel: a transfer that is only dropped is closed by
    /// the crate all the same, and nobody would watch that.
    fn call_until<T>(&mut self, ctl: &Control, until: Option<Instant>, what: impl FnOnce(&mut Line) -> FtpResult<T>) -> Result<T> {
        self.refused = 0;
        if let Some(dead) = self.s.dead() {
            return Err(after(&dead));
        }
        let Some(line) = self.line.as_mut() else { return Err(Error::new(Code::Internal)) };
        self.s.wire.begin(ctl, false, until);
        let got = what(line);
        self.s.wire.end();
        got.map_err(|e| {
            let (e, code) = self.s.sorted(e, ctl);
            self.refused = code;
            e
        })
    }

    /// Sends a command and gives the answer, which has one of these numbers.
    fn ask(&mut self, command: String, expected: &[Status], ctl: &Control) -> Result<Vec<u8>> {
        let body = self.call(ctl, |line| line.custom_command(command, expected))?.body;
        if mixed(&body) {
            return Err(self.s.fail(Code::Other(PROTOCOL), MIXED));
        }
        Ok(body)
    }

    /// Sends a command and gives the number and the text of the answer, also
    /// of a refusal.
    fn hear(&mut self, command: &str, ctl: &Control) -> Result<(u32, Vec<u8>)> {
        // (with 211 among the expected numbers the crate stops at `211-`)
        let answer = match self.call(ctl, |line| Ok(line.custom_command(command, &[Status::CommandOk])))? {
            Ok(answer) | Err(FtpError::UnexpectedResponse(answer)) => answer,
            Err(e) => return Err(self.s.sorted(e, ctl).0),
        };
        let code = number_of(&answer.body);
        if code == 421 || mixed(&answer.body) {
            return Err(self.s.sorted(FtpError::UnexpectedResponse(answer), ctl).0);
        }
        Ok((code, answer.body))
    }

    /// Sends a command that moves data, from the byte `from` on.
    fn open(&mut self, command: String, from: u64, ctl: &Control) -> Result<Flow> {
        let from = usize::try_from(from).map_err(|_| Error::new(Code::Limit))?;
        loop {
            let wire = self.s.wire.clone();
            wire.release_data();
            let (dials, mode) = (wire.dials.load(Ordering::Acquire), *lock(&wire.mode));
            let got = self.call(ctl, |line| {
                line.set_mode(mode);
                line.resume_transfer(from)?;
                line.custom_data_command(&command, &[Status::AboutToSend, Status::AlreadyOpen])
            });
            match got {
                Ok((_, flow)) => {
                    let socket = flow.get_ref().get_ref();
                    wire.hold_data(socket).map_err(|e| Error::from_io_bare(&e))?;
                    return Ok(flow);
                }
                // it does not know EPSV: no connection was tried for it
                Err(_) if self.refused >= 500 && mode == Mode::ExtendedPassive && wire.dials.load(Ordering::Acquire) == dials && wire.peer.get().is_some_and(SocketAddr::is_ipv4) => {
                    *lock(&wire.mode) = Mode::Passive;
                }
                Err(e) => return Err(e),
            }
        }
    }
}

/// What a data connection gave.
enum Got {
    Bytes(usize),
    /// Its end, and whether the end was marked (module text; without TLS there
    /// is no mark).
    End(bool),
}

/// Runs one read or write of a data connection. A cancel ends the connection
/// (`watch`), and so the call; after a time limit nothing more is done with
/// it, since the system does not say what of the call was done.
fn moved(s: &Session, ctl: &Control, mut one: impl FnMut() -> io::Result<usize>) -> Result<io::Result<usize>> {
    loop {
        ctl.check()?;
        s.wire.begin(ctl, true, None);
        let got = one();
        s.wire.end();
        match got {
            Ok(n) if n > 0 => return Ok(Ok(n)),
            Err(e) if e.kind() == ErrorKind::Interrupted => continue,
            got => {
                ctl.check()?;
                if let Some(dead) = s.dead() {
                    return Err(after(&dead));
                }
                return Ok(got);
            }
        }
    }
}

fn is_late(e: &io::Error) -> bool {
    matches!(e.kind(), ErrorKind::TimedOut | ErrorKind::WouldBlock)
}

/// Bytes of a data connection, at least one, or its end.
fn pull(s: &Session, flow: &mut Flow, buf: &mut [u8], ctl: &Control) -> Result<Got> {
    match moved(s, ctl, || flow.read(buf))? {
        Ok(0) => Ok(Got::End(true)),
        Ok(n) => Ok(Got::Bytes(n)),
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => Ok(Got::End(false)),
        Err(e) if is_late(&e) => Err(Error::new(Code::TimedOut).with_detail("the server sends nothing more")),
        Err(e) => Err(broken(&e)),
    }
}

fn broken(e: &io::Error) -> Error {
    Error::new(Code::Io).with_detail(format!("the connection for the data broke: {e}"))
}

/// The data connection was cut (module text, "The end of a data connection").
fn cut() -> Error {
    Error::new(Code::Io).with_detail("the server closed the connection for the data without the end mark of TLS: what came may not be all")
}

impl Turn {
    /// Closes the data connection and reads what the server says of the
    /// transfer.
    fn finish(&mut self, flow: Flow, ctl: &Control) -> Result<()> {
        if let Err(e) = ctl.check() {
            self.give_up(flow);
            return Err(e);
        }
        self.close(flow, ctl)
    }

    /// After an upload with TLS the crate says that no more comes, and reads
    /// until the server closes: `watch` keeps its handle for that. In any other
    /// case only the last handle that goes closes the connection.
    fn close(&mut self, flow: Flow, ctl: &Control) -> Result<()> {
        let reads = matches!(flow.get_ref(), DataStream::Ssl(stream) if stream.wrote);
        if !reads {
            self.s.wire.release_data();
        }
        let closed = self.call_until(ctl, reads.then(|| Instant::now() + CLOSING), |_| flow.finish());
        self.s.wire.release_data();
        closed
    }

    /// Ends a transfer in its middle. Some servers answer that twice, and
    /// after it no answer would belong to its question: the session ends then.
    fn give_up(&mut self, flow: Flow) {
        let ctl = Control::with_timeout(PATIENCE);
        let _ = self.close(flow, &ctl);
        if self.ask("NOOP".into(), &[Status::CommandOk], &ctl).is_err() && (400..500).contains(&self.refused) {
            self.s.fail(Code::Other(PROTOCOL), "the server answered twice when a transfer was given up");
        }
    }

    /// All that a command that lists sends.
    fn collect(&mut self, command: String, ctl: &Control) -> Result<Vec<u8>> {
        let s = self.s.clone();
        let mut flow = self.open(command, 0, ctl)?;
        let (mut out, mut buf) = (Vec::new(), vec![0u8; PIECE]);
        let got = loop {
            match pull(&s, &mut flow, &mut buf, ctl) {
                Ok(Got::Bytes(n)) if out.len() + n <= LISTING => out.extend_from_slice(&buf[..n]),
                Ok(Got::Bytes(_)) => break Err(Error::new(Code::Limit).with_detail("the listing is too long")),
                Ok(Got::End(marked)) => break Ok(marked),
                Err(e) => break Err(e),
            }
        };
        match got {
            Ok(marked) => {
                self.finish(flow, ctl)?;
                if marked { Ok(out) } else { Err(cut()) }
            }
            Err(e) => {
                self.give_up(flow);
                Err(e)
            }
        }
    }

    /// The size the server has for a file; None: it does not say.
    fn size(&mut self, path: &str, ctl: &Control) -> Result<Option<u64>> {
        match self.ask(format!("SIZE {path}"), &[Status::File], ctl) {
            Ok(body) => Ok(said(&body).split_whitespace().nth(1).and_then(number)),
            Err(_) if self.refused != 0 => Ok(None),
            Err(e) => Err(e),
        }
    }

    /// The time the server has for a file; None: it does not say.
    fn time(&mut self, path: &str, ctl: &Control) -> Result<Option<i128>> {
        match self.ask(format!("MDTM {path}"), &[Status::File], ctl) {
            Ok(body) => Ok(said(&body).split_whitespace().nth(1).and_then(stamp_of)),
            Err(_) if self.refused != 0 => Ok(None),
            Err(e) => Err(e),
        }
    }

    /// Goes to a folder. A link leads on.
    fn enter(&mut self, path: &str, ctl: &Control) -> Result<()> {
        self.ask(format!("CWD {path}"), &[Status::RequestedFileActionOk, Status::CommandOk], ctl).map(drop)
    }

    fn rename(&mut self, from: &str, to: &str, ctl: &Control) -> Result<()> {
        self.ask(format!("RNFR {from}"), &[Status::RequestFilePending], ctl)?;
        self.ask(format!("RNTO {to}"), &[Status::RequestedFileActionOk, Status::CommandOk], ctl).map(drop)
    }

    /// Would the server rename what has this name? An error where its answer
    /// leaves that open. RFC 959 has `RNTO` right behind `RNFR`: any other
    /// command drops the rename, and `NOOP` does nothing else.
    fn renames(&mut self, path: &str, ctl: &Control) -> Result<bool> {
        match self.ask(format!("RNFR {path}"), &[Status::RequestFilePending], ctl) {
            Ok(_) => self.ask("NOOP".into(), &[Status::CommandOk], ctl).map(|_| true),
            Err(e) if self.refused < 500 || matches!(e.code, Code::Permission | Code::Busy | Code::Exists | Code::IsADirectory) => Err(e),
            Err(_) => Ok(false),
        }
    }

    /// `exists` when something has this name that a look did not find (module
    /// text, "Writing").
    fn vacant(&mut self, path: &str, ctl: &Control) -> Result<()> {
        if self.s.tells.get() == Some(&false) || !self.renames(path, ctl)? {
            return Ok(());
        }
        if self.s.tells.get().is_none() {
            // the same question about a name that nothing has
            let folder = path.rfind('/').map_or("", |cut| &path[..=cut]);
            let random = beside(&Text::from(""), "").to_string_lossy();
            match self.renames(&format!("{folder}{}", random.trim_start_matches('~')), ctl) {
                Ok(any) => {
                    let _ = self.s.tells.set(!any);
                    if any {
                        self.s.note("the server says yes to RNFR for any name: a file that its listing hides can be replaced".into());
                        return Ok(());
                    }
                }
                Err(e) if self.refused == 0 => return Err(e),
                // (still open: the next one asks again)
                Err(_) => {}
            }
        }
        Err(Error::new(Code::Exists))
    }

    fn delete(&mut self, path: &str, ctl: &Control) -> Result<()> {
        self.ask(format!("DELE {path}"), &[Status::RequestedFileActionOk, Status::CommandOk], ctl).map(drop)
    }

    fn chmod(&mut self, path: &str, mode: u32, ctl: &Control) -> Result<()> {
        self.ask(format!("SITE CHMOD {:03o} {path}", mode & 0o7777), &[Status::CommandOk, Status::RequestedFileActionOk], ctl).map(drop)
    }

    /// Gives a file its time. False: the server has no way for it.
    fn set_time(&mut self, path: &str, ns: i128, ctl: &Control) -> Result<bool> {
        let how = *lock(&self.s.times);
        let Some(stamp) = stamp(ns) else { return Ok(false) };
        let fine = [Status::File, Status::RequestedFileActionOk, Status::CommandOk];
        match how {
            Times::Mfmt => self.ask(format!("MFMT {stamp} {path}"), &fine, ctl).map(|_| true),
            Times::Mdtm => self.ask(format!("MDTM {stamp} {path}"), &fine, ctl).map(|_| true),
            Times::No => Ok(false),
            Times::Untried => {
                // (a server without it looks for a file with the time in its
                // name; one that says yes has to have done it)
                let set = self.ask(format!("MDTM {stamp} {path}"), &fine, ctl);
                if set.is_err() && self.refused == 0 {
                    return set.map(|_| false);
                }
                let works = set.is_ok() && self.time(path, ctl)? == stamp_of(&stamp);
                *lock(&self.s.times) = if works { Times::Mdtm } else { Times::No };
                Ok(works)
            }
        }
    }
}

/// `YYYYMMDDHHMMSS`, in UTC, with parts of a second behind a point.
fn stamp_of(said: &str) -> Option<i128> {
    let (whole, part) = said.split_once('.').unwrap_or((said, "0"));
    if whole.len() != 14 || !whole.is_ascii() || part.is_empty() || part.len() > 9 {
        return None;
    }
    let field = |from: usize, to: usize| number::<i64>(&whole[from..to]);
    let clock = format!("{}:{}:{}", &whole[8..10], &whole[10..12], &whole[12..14]);
    let part = number::<i128>(part)? * 10i128.pow(9 - part.len() as u32);
    Some(i128::from(moment(field(0, 4)?, field(4, 6)?, field(6, 8)?, &clock)?) * SECOND + part)
}

fn stamp(ns: i128) -> Option<String> {
    let at = i64::try_from(ns.div_euclid(SECOND)).ok().filter(|at| (0..253_402_300_800).contains(at))?;
    let ((y, m, d), s) = (civil(at), at.rem_euclid(86_400));
    Some(format!("{y:04}{m:02}{d:02}{:02}{:02}{:02}", s / 3600, s / 60 % 60, s % 60))
}

// ---------------------------------------------------------------------------
// the start
// ---------------------------------------------------------------------------

/// Puts a session for `site` into the table (`Sites::open_ftp`): the caller
/// holds the other table, so that a site has one session of any kind.
pub(crate) fn begin(sessions: &Sessions, store: &Store, site: &Text, options: &Options) -> Result<Arc<Session>> {
    static SERIAL: AtomicU32 = AtomicU32::new(1);
    let mut all = lock(&sessions.0);
    if all.get(site).is_some_and(|old| old.alive()) {
        return Err(Error::new(Code::Exists).with_path(&text_of(site)).with_detail("the site has a session"));
    }
    let session = Arc::new(Session {
        site: site.clone(),
        // (no process has such a number)
        serial: SERIAL.fetch_add(1, Ordering::Relaxed) | 1 << 31,
        desk: Desk::of_item(options.item(), options.password.clone(), options.save, options.saved, store)?,
        wire: Arc::new(Wire::new(options.timeout, options.passive)),
        inner: Mutex::default(),
        turns: Mutex::default(),
        free: Condvar::new(),
        server: OnceLock::new(),
        times: Mutex::new(Times::No),
        told: AtomicBool::new(false),
        tells: OnceLock::new(),
        listed: Mutex::default(),
        held: Mutex::default(),
    });
    let (wire, weak) = (session.wire.clone(), Arc::downgrade(&session));
    sys::spawn("connav-ftp-watch", move || watch(&wire, &weak)).map_err(|e| Error::from_io_bare(&e).with_detail("cannot start a thread"))?;
    all.insert(site.clone(), session.clone());
    Ok(session)
}

fn text_of(site: &Text) -> Text {
    let mut text = Text::from(FTP);
    text.push_str(":");
    text.push(site);
    text.push_str("/");
    text
}

/// Is it the name of a site, and are the fields of the entry what they may be?
pub(crate) fn check(site: &Text, options: &Options) -> Result<()> {
    let text = text_of(site);
    if Location::parse(&text).ok().and_then(|at| at.flat_parts()).is_none_or(|(head, _)| head != *site) {
        return Err(Error::new(Code::InvalidName).with_path(site).with_detail("not the name of a site"));
    }
    options.check().map_err(about(&text))
}

/// Connects, signs in and looks at the server. A session that does not open
/// leaves the table.
pub(crate) fn open(sessions: &Sessions, session: &Arc<Session>, options: &Options) -> Result<Opened> {
    let text = text_of(&session.site);
    let opened = greet(session, options);
    session.desk.close();
    let opened = opened.and_then(|opened| {
        for note in session.desk.notes() {
            session.note(note);
        }
        let mut inner = lock(&session.inner);
        if let Some(dead) = &inner.dead {
            return Err(dead.clone());
        }
        inner.opened = Some(opened.clone());
        Ok(opened)
    });
    opened.map_err(|e| {
        session.end();
        let mut all = lock(&sessions.0);
        if all.get(&session.site).is_some_and(|there| Arc::ptr_eq(there, session)) {
            all.remove(&session.site);
        }
        about(&text)(e)
    })
}

/// Connects, with TLS when the site has it: a session nobody has signed in to.
fn connect(s: &Arc<Session>, options: &Options, pin: Option<[u8; 32]>) -> Result<std::result::Result<Line, Vec<u8>>> {
    let ctl = Control::new();
    let host = options.host.to_string_lossy();
    let port = options.port.and_then(|port| u16::try_from(port).ok()).unwrap_or(PORT);
    let stream = s.wire.reach(&host, port)?;
    let sorted = |e| s.sorted(e, &ctl).0;
    let line = Line::connect_with_stream(stream).map_err(sorted)?;
    let welcome = line.get_welcome_msg().unwrap_or("").as_bytes();
    if mixed(welcome) {
        return Err(s.fail(Code::Other(PROTOCOL), MIXED));
    }
    s.heard(welcome);
    let wire = s.wire.clone();
    let mut line = line.active_mode(options.timeout).passive_stream_builder(move |named| wire.reach_data(named));
    line.set_encoding(Raw);
    // (the address in an answer to PASV is not used in any case: `reach_data`)
    line.set_passive_nat_workaround(true);
    if options.tls == Tls::Plain {
        return Ok(Ok(line));
    }
    let shake = Handshake::new(options, pin, &s.wire)?;
    let trust = shake.trust.clone();
    match line.into_secure(shake, "") {
        Ok(line) => Ok(Ok(line)),
        Err(e) => {
            let seen = lock(&trust.seen).take();
            match (e, seen) {
                (_, Some(seen)) if trust.other.load(Ordering::Acquire) => Err(s.fail(Code::Other(WRONG_CERTIFICATE), hex(&Sha256::digest(seen)))),
                (FtpError::SecureError(_), Some(seen)) if pin.is_none() && trust.made.load(Ordering::Acquire) => {
                    // (nothing waits at the server while the user reads)
                    s.wire.hang_up();
                    Ok(Err(seen))
                }
                (FtpError::UnexpectedResponse(answer), _) if number_of(&answer.body) != 421 => {
                    let what = if trust.made.load(Ordering::Acquire) { "the server does not protect the data (PBSZ 0, PROT P)" } else { "the server has no TLS (AUTH TLS)" };
                    Err(s.fail(Code::Unsupported, format!("{what}, and nothing else was sent to it: {}", said(&answer.body))))
                }
                (e, _) => Err(sorted(e)),
            }
        }
    }
}

/// What the user is told of a certificate: five lines (`Question::text` of the
/// kind `certificate`).
fn told_of(der: &[u8]) -> String {
    let [subject, issuer, from, till] = facts_of(der);
    [hex(&Sha256::digest(der)), subject, issuer, from, till].join("\n")
}

fn greet(s: &Arc<Session>, options: &Options) -> Result<Opened> {
    let ctl = Control::new();
    let line = match connect(s, options, options.pin)? {
        Ok(line) => line,
        Err(seen) => {
            // the user has all the time he wants, and no connection waits
            if !s.desk.certificate(&told_of(&seen)) {
                return Err(s.fail(Code::Cancelled, "the certificate was not taken"));
            }
            match connect(s, options, Some(Sha256::digest(&seen).into()))? {
                Ok(line) => line,
                Err(_) => return Err(Error::new(Code::Internal)),
            }
        }
    };
    {
        let mut turns = lock(&s.turns);
        turns.line = Some(line);
    }
    let mut turn = Turn::take(s, &ctl)?;
    sign_in(&mut turn, options, &ctl)?;
    let mut features = match turn.hear("FEAT", &ctl)? {
        (211, body) => features_of(&body),
        _ => Vec::new(),
    };
    let has = |name: &str| features.iter().any(|(there, _)| there == name);
    if has("UTF8") {
        let _ = turn.ask("OPTS UTF8 ON".into(), &[Status::CommandOk, Status::CommandNotImplemented], &ctl);
    }
    turn.call(&ctl, |line| line.transfer_type(FileType::Binary))?;
    let mut chmod = features.iter().any(|(name, more)| name == "SITE" && more.to_ascii_uppercase().contains("CHMOD"));
    if !chmod {
        let (code, body) = turn.hear("SITE HELP", &ctl)?;
        chmod = matches!(code, 200 | 211 | 214) && clean(&body).to_ascii_uppercase().contains("CHMOD");
    }
    let rest = has("REST") || turn.ask("REST 0".into(), &[Status::RequestFilePending], &ctl).is_ok();
    *lock(&s.times) = if has("MFMT") {
        Times::Mfmt
    } else if has("MDTM") {
        Times::Untried
    } else {
        Times::No
    };
    let _ = s.server.set(Server { mlst: has("MLST"), rest, chmod });
    let folder = |turn: &mut Turn| -> Result<Vec<u8>> {
        let body = turn.ask("PWD".into(), &[Status::PathCreated], &ctl)?;
        folder_in(&body).filter(|path| path.starts_with(b"/")).ok_or_else(|| Error::new(Code::Unsupported).with_detail(format!("the server names its folders in a form that is no path here: {}", said(&body))))
    };
    let home = folder(&mut turn)?;
    let at = |path: &[u8]| location_of(FTP, &s.site, path).map_err(|_| Error::new(Code::Unsupported).with_detail("the server names its folders in a form that is no path here"));
    let mut start = None;
    if let Some(wanted) = &options.start {
        let bytes = wanted.to_bytes().filter(|b| !b.is_empty());
        let went = bytes.ok_or_else(|| Error::new(Code::InvalidName)).and_then(|b| turn.enter(&word(&b)?, &ctl)).and_then(|()| folder(&mut turn)).and_then(|real| at(&real));
        match went {
            Ok(there) => start = Some(there),
            Err(_) if s.dead().is_none() => s.note(format!("the start folder {} is none; the server's own is taken", crate::sniff::shown(wanted, 200))),
            Err(e) => return Err(e),
        }
    }
    if let Some(dead) = s.dead() {
        return Err(dead);
    }
    let home = at(&home)?;
    features.push(("connection".into(), if options.tls == Tls::Plain { "plain" } else { "tls" }.into()));
    Ok(Opened { version: 0, extensions: features, start: start.unwrap_or_else(|| home.clone()), home })
}

/// The names in the answer to `FEAT`, each with what stands behind it: its
/// lines without the first and the last (RFC 2389, 3.2).
fn features_of(body: &[u8]) -> Vec<(String, String)> {
    let lines: Vec<&[u8]> = body.trim_ascii_end().split(|b| *b == b'\n').collect();
    let mut found = Vec::new();
    for line in lines.iter().take(lines.len().saturating_sub(1)).skip(1) {
        // (some put the number before each line)
        let line = line.strip_prefix(b"211-").unwrap_or(line).trim_ascii();
        let cut = line.iter().position(|b| *b == b' ').unwrap_or(line.len());
        if cut > 0 {
            found.push((clean(&line[..cut]).to_ascii_uppercase(), clean(line[cut..].trim_ascii())));
        }
    }
    found.sort();
    found.truncate(64);
    found
}

fn sign_in(turn: &mut Turn, options: &Options, ctl: &Control) -> Result<()> {
    let s = turn.s.clone();
    let user = options.user.to_bytes().unwrap_or_default();
    let taken = [Status::LoggedIn, Status::CommandNotImplemented];
    let first = turn.ask(format!("USER {}", Raw.decode(&user)), &[taken[0], taken[1], Status::NeedPassword], ctl);
    let first = first.map_err(|e| s.fail(e.code, format!("the server does not take the user: {}", e.detail.unwrap_or_default())))?;
    s.heard(&first);
    if number_of(&first) != 331 {
        return Ok(());
    }
    let Some(password) = s.desk.account(&first) else {
        return Err(s.fail(Code::Cancelled, "no password was given"));
    };
    if password.bytes().iter().any(|b| matches!(b, b'\r' | b'\n' | 0)) {
        // what is behind a line break would be a command
        return Err(s.fail(Code::InvalidArgument, "the password has a line break in it, and was not sent"));
    }
    let answer = turn.call(ctl, |line| Ok(line.custom_command(format!("PASS {}", Raw.decode(password.bytes())), &taken)))?;
    // (the words of the server can have the password in them)
    let words = |body: &[u8]| {
        let there = password.len() > 0 && body.windows(password.len()).any(|part| part == password.bytes());
        if there { "(the server repeats the password, so its words are not shown)".to_string() } else { said(body) }
    };
    match answer {
        Ok(answer) | Err(FtpError::UnexpectedResponse(answer)) if mixed(&answer.body) => Err(s.fail(Code::Other(PROTOCOL), MIXED)),
        Ok(answer) => {
            s.heard(words(&answer.body).as_bytes());
            s.desk.keep("");
            Ok(())
        }
        Err(FtpError::UnexpectedResponse(answer)) if number_of(&answer.body) >= 400 && number_of(&answer.body) != 421 => {
            let e = s.fail(Code::Other(WRONG_PASSWORD), words(&answer.body));
            Err(match s.desk.not_right() {
                Some(reason) => e.with_reason(reason),
                None => e,
            })
        }
        Err(FtpError::UnexpectedResponse(answer)) => Err(s.fail(Code::Other(NOT_CONNECTED), format!("the server ended the sign-in: {}", words(&answer.body)))),
        Err(e) => Err(s.sorted(e, ctl).0),
    }
}

/// The folder in the answer to `PWD`: in quotes, and a quote in it is doubled.
fn folder_in(body: &[u8]) -> Option<Vec<u8>> {
    let mut rest = &body[body.iter().position(|b| *b == b'"')? + 1..];
    let mut out = Vec::new();
    loop {
        let (first, more) = rest.split_first()?;
        rest = more;
        match first {
            b'"' if rest.first() == Some(&b'"') => {
                out.push(b'"');
                rest = &rest[1..];
            }
            b'"' => return (!has_control(&Text::from_bytes(&out))).then_some(out),
            // (0xFF is doubled on the control connection: it is of Telnet)
            0xFF if rest.first() == Some(&0xFF) => {
                out.push(0xFF);
                rest = &rest[1..];
            }
            other => out.push(*other),
        }
    }
}

// ---------------------------------------------------------------------------
// listings
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    File,
    Folder,
    Link,
    /// Something else, or nothing that can be read.
    Special,
}

/// What a listing says of an entry. All of it are hints.
#[derive(Clone, Debug, PartialEq)]
struct Facts {
    kind: Kind,
    size: Option<u64>,
    mtime_ns: Option<i128>,
    /// Permission bits.
    mode: Option<u32>,
    owner: Option<Arc<Text>>,
    group: Option<Arc<Text>>,
}

impl Facts {
    fn of(kind: Kind) -> Facts {
        Facts { kind, size: None, mtime_ns: None, mode: None, owner: None, group: None }
    }

    fn stat(&self) -> Stat {
        let kind = match self.kind {
            Kind::File => S_IFREG,
            Kind::Folder => S_IFDIR,
            Kind::Link => S_IFLNK,
            Kind::Special => 0,
        };
        Stat { size: self.size, mtime_ns: self.mtime_ns, mode: self.mode.map(|mode| mode | kind), owner: self.owner.clone(), group: self.group.clone(), ..Stat::default() }
    }

    fn entry(&self, name: &[u8]) -> Entry {
        let mut flags = match self.kind {
            Kind::File => 0,
            Kind::Folder => DIR,
            Kind::Link => LINK,
            Kind::Special => SPECIAL,
        };
        if name.starts_with(b".") {
            flags |= HIDDEN;
        }
        if self.kind == Kind::File && self.mode.is_some_and(|mode| mode & 0o111 != 0) {
            flags |= EXEC;
        }
        Entry { name: Text::from_bytes(name), flags, stat: Some(self.stat()) }
    }
}

/// The entry that stands for a name no operation may have, or for a line in no
/// form that is known (module text).
fn unreadable(raw: &[u8]) -> Entry {
    let short = &raw[..raw.len().min(200)];
    let text = Text::from_bytes(short);
    let mut name = Text::new();
    if short.len() < raw.len() || !has_control(&text) || short.contains(&b'/') || short.contains(&0) {
        name.push_code_point(ODD);
    }
    for c in text.chars() {
        name.push_code_point(match c {
            0 => ODD,
            0x2F => 0x2215, // a slash that divides nothing
            c => c,
        });
    }
    Entry { name, flags: SPECIAL, stat: None }
}

/// Can an entry have this name, and an operation take it?
fn is_name(name: &[u8]) -> bool {
    !name.is_empty() && name != b"." && name != b".." && name.len() <= MAX_NAME && !name.contains(&b'/') && !has_control(&Text::from_bytes(name))
}

enum Row {
    Entry(Vec<u8>, Facts),
    /// The folder itself, the one above it, a sum.
    Nothing,
    Odd,
}

/// `fact=value;fact=value; name` (RFC 3659, 7.2).
fn mlsx(line: &[u8]) -> Row {
    let Some(at) = line.iter().position(|b| *b == b' ') else { return Row::Odd };
    let (Ok(facts), name) = (std::str::from_utf8(&line[..at]), &line[at + 1..]) else { return Row::Odd };
    let mut out = Facts::of(Kind::Special);
    let mut kind = None;
    for fact in facts.split(';').filter(|fact| !fact.is_empty()) {
        let Some((what, value)) = fact.split_once('=') else { return Row::Odd };
        let named = || Some(Arc::new(Text::from(value))).filter(|_| !value.is_empty());
        match what.to_ascii_lowercase().as_str() {
            "type" => {
                let low = value.to_ascii_lowercase();
                kind = Some(match low.as_str() {
                    "file" => Kind::File,
                    "dir" => Kind::Folder,
                    "cdir" | "pdir" => return Row::Nothing,
                    _ if low.starts_with("os.unix=slink") || low.starts_with("os.unix=symlink") => Kind::Link,
                    _ => Kind::Special,
                });
            }
            "size" => out.size = number(value),
            "modify" => out.mtime_ns = stamp_of(value),
            "unix.mode" => out.mode = u32::from_str_radix(value, 8).ok().map(|mode| mode & 0o7777),
            "unix.owner" | "unix.ownername" => out.owner = named(),
            "unix.group" | "unix.groupname" => out.group = named(),
            "unix.uid" if out.owner.is_none() => out.owner = named(),
            "unix.gid" if out.group.is_none() => out.group = named(),
            _ => {}
        }
    }
    let Some(kind) = kind else { return Row::Odd };
    out.kind = kind;
    if name.is_empty() { Row::Odd } else { Row::Entry(name.to_vec(), out) }
}

/// A line of `LIST`. `now`: seconds, for a time without a year.
fn list_row(line: &[u8], now: i64) -> Row {
    // the words, each with the place behind it
    let mut words: Vec<(&str, usize)> = Vec::new();
    let mut at = 0;
    while words.len() < 12 {
        let Some(from) = line[at..].iter().position(|b| *b != b' ').map(|n| at + n) else { break };
        at = line[from..].iter().position(|b| *b == b' ').map_or(line.len(), |n| from + n);
        // (of the words before the name only an owner can be no UTF-8)
        words.push((std::str::from_utf8(&line[from..at]).unwrap_or("?"), at));
    }
    match words.first() {
        None => return Row::Nothing,
        Some(("total", _)) if words.len() == 2 && number::<u64>(words[1].0).is_some() => return Row::Nothing,
        _ => {}
    }
    unix_row(line, &words, now).or_else(|| dos_row(line, &words)).unwrap_or(Row::Odd)
}

fn unix_row(line: &[u8], words: &[(&str, usize)], now: i64) -> Option<Row> {
    let (mode, _) = mode_of(words[0].0)?;
    let kind = match mode & S_IFMT {
        S_IFREG => Kind::File,
        S_IFDIR => Kind::Folder,
        S_IFLNK => Kind::Link,
        _ => Kind::Special,
    };
    number::<u64>(words.get(1)?.0)?;
    let said = |i: usize| words.get(i).map(|word| word.0);
    // `Dec 30 02:20`, `Dec 30 2025`, `30 Dec 02:20`, `2026-12-30 02:20`: the time and
    // how many words it is
    let when = |i: usize| -> Option<(i64, usize)> {
        let first = said(i)?;
        if first.len() == 10 && first.as_bytes()[4] == b'-' {
            let mut day = first.split('-').map(number::<i64>);
            return Some((moment(day.next()??, day.next()??, day.next()??, said(i + 1)?)?, 2));
        }
        let (m, d) = match month(first) {
            Some(m) => (m, number::<i64>(said(i + 1)?)?),
            None => (month(said(i + 1)?)?, number::<i64>(first)?),
        };
        let last = said(i + 2)?;
        if !last.contains(':') {
            // (a year has four digits: `12 Dec 30 2025` is a size and a day)
            if last.len() != 4 {
                return None;
            }
            return Some((moment(number(last)?, m, d, "0:0")?, 3));
        }
        // the last time that date was; a clock or a zone may be ahead of ours
        let year = civil(now).0;
        let at = moment(year, m, d, last)?;
        Some((if at > now + 2 * 86_400 { moment(year - 1, m, d, last)? } else { at }, 3))
    };
    // behind an owner and a group there is the size, and then the time: the
    // first place that fits, since a name can have such words too
    let (i, size, (time, n)) = (4..=8).find_map(|i| Some((i, number::<u64>(said(i - 1)?)?, when(i)?)))?;
    let mut name = line.get(words.get(i + n - 1)?.1..)?.strip_prefix(b" ")?;
    if kind == Kind::Link {
        let mut cuts = name.windows(4).enumerate().filter(|(_, sign)| *sign == b" -> ").map(|(at, _)| at);
        match (cuts.next(), cuts.next()) {
            (Some(at), None) => name = &name[..at],
            (None, _) => {}
            // more than one way to cut it
            _ => return Some(Row::Odd),
        }
    }
    let named = |i: usize| said(i).map(|word| Arc::new(Text::from(word)));
    let (owner, group) = match i {
        4 => (named(2), None),
        5 => (named(2), named(3)),
        _ => (None, None),
    };
    let facts = Facts { kind, size: Some(size).filter(|_| kind != Kind::Special), mtime_ns: Some(i128::from(time) * SECOND), mode: Some(mode & 0o7777), owner, group };
    match name {
        b"." | b".." if kind == Kind::Folder => Some(Row::Nothing),
        b"" => None,
        name => Some(Row::Entry(name.to_vec(), facts)),
    }
}

/// `12-30-26  02:20AM       <DIR>          name`, `12-30-2026  14:20  1234 name`.
fn dos_row(line: &[u8], words: &[(&str, usize)]) -> Option<Row> {
    let (day, clock, size) = (words[0].0, words.get(1)?.0, words.get(2)?);
    let mut parts = day.split('-');
    let (m, d, y) = (parts.next()?, parts.next()?, parts.next()?);
    if parts.next().is_some() || m.len() != 2 || d.len() != 2 {
        return None;
    }
    let year = match (y.len(), number::<i64>(y)?) {
        (2, y) => y + if y < 70 { 2000 } else { 1900 },
        (4, y) => y,
        _ => return None,
    };
    let (clock, later) = match (clock.strip_suffix("AM"), clock.strip_suffix("PM")) {
        (Some(clock), _) => (clock, Some(0)),
        (_, Some(clock)) => (clock, Some(12)),
        _ => (clock, None),
    };
    let time = match later {
        None => moment(year, number(m)?, number(d)?, clock)?,
        Some(half) => {
            let (h, min) = clock.split_once(':')?;
            let h = number::<i64>(h).filter(|h| (1..=12).contains(h))?;
            moment(year, number(m)?, number(d)?, &format!("{}:{min}", h % 12 + half))?
        }
    };
    let rest = line.get(size.1..)?;
    let (kind, bytes, name) = match size.0 {
        // (ten blanks; a name can begin with one)
        "<DIR>" => (Kind::Folder, None, rest.strip_prefix(&[b' '; 10][..]).unwrap_or_else(|| rest.trim_ascii_start())),
        "<JUNCTION>" | "<SYMLINKD>" | "<SYMLINK>" => (Kind::Link, None, rest.trim_ascii_start()),
        size => (Kind::File, Some(number::<u64>(size)?), rest.strip_prefix(b" ")?),
    };
    if name.is_empty() {
        return None;
    }
    Some(Row::Entry(name.to_vec(), Facts { size: bytes, mtime_ns: Some(i128::from(time) * SECOND), ..Facts::of(kind) }))
}

fn now() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).ok().and_then(|now| i64::try_from(now.as_secs()).ok()).unwrap_or(0)
}

/// The entries of a listing: those with a name, and those that stand for the
/// rest.
type Found = (Vec<(Vec<u8>, Facts)>, Vec<Entry>);

fn rows(out: &[u8], one: impl Fn(&[u8]) -> Row, ctl: &Control) -> Result<Found> {
    let (mut named, mut odd) = (Vec::new(), Vec::new());
    for line in out.split(|b| *b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if line.is_empty() {
            continue;
        }
        ctl.check()?;
        if named.len() + odd.len() == NAMES_MOST {
            return Err(Error::new(Code::Limit).with_detail(format!("the folder has more than {NAMES_MOST} entries")));
        }
        match one(line) {
            Row::Nothing => {}
            Row::Entry(name, facts) if is_name(&name) => named.push((name, facts)),
            Row::Entry(name, _) => odd.push(unreadable(&name)),
            Row::Odd => odd.push(unreadable(line)),
        }
    }
    Ok((named, odd))
}

/// The folder a path is in; the root is in itself.
fn folder_of(path: &[u8]) -> &[u8] {
    let cut = path.len() - last_name(path).len();
    &path[..cut.saturating_sub(1).max(1)]
}

impl Session {
    /// What the server lists of a folder. Some servers say only that it did not
    /// work: then the folder itself is looked at, for a better reason.
    fn read_folder(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Found> {
        let e = match self.fetch_folder(path, ctl) {
            Err(e) if e.code == Code::Io && self.alive() && path != b"/" => e,
            found => return found,
        };
        Err(match self.look(path, ctl) {
            Ok(facts) if facts.kind != Kind::Folder => Error::new(Code::NotADirectory),
            Err(why) if why.code == Code::NotFound => why,
            _ => e,
        })
    }

    /// `read_folder` with the reason the server gives. `look` lists with this
    /// one: the two would else call each other up the whole path.
    fn fetch_folder(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Found> {
        let (at, mlst) = (word(path)?, self.server()?.mlst);
        let out = {
            let mut turn = Turn::take(self, ctl)?;
            if mlst {
                turn.collect(format!("MLSD {at}"), ctl)
            } else {
                // `LIST` reads blanks, patterns and options in a path
                turn.enter(&at, ctl).and_then(|()| turn.collect("LIST".into(), ctl))
            }
        }?;
        let now = now();
        let found = rows(&out, |line| if mlst { mlsx(line) } else { list_row(line, now) }, ctl)?;
        if found.0.len() <= REMEMBERED {
            *lock(&self.listed) = Some(Listed { folder: path.to_vec(), at: Instant::now(), names: found.0.iter().cloned().collect() });
        }
        Ok(found)
    }

    /// What a listing of the last moments had for the path; the outer None:
    /// there is none.
    fn remembered(&self, path: &[u8]) -> Option<Option<Facts>> {
        let listed = lock(&self.listed);
        let known = listed.as_ref().filter(|known| known.folder == folder_of(path) && known.at.elapsed() < FRESH)?;
        Some(known.names.get(last_name(path)).cloned())
    }

    /// The entry itself (module text, "One entry").
    fn look(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Facts> {
        if path == b"/" {
            return Ok(Facts::of(Kind::Folder));
        }
        let at = word(path)?;
        let gone = || Error::new(Code::NotFound);
        if self.server()?.mlst {
            let mut turn = Turn::take(self, ctl)?;
            match turn.ask(format!("MLST {at}"), &[Status::RequestedFileActionOk], ctl) {
                Ok(body) => {
                    let line = body.split(|b| *b == b'\n').nth(1).unwrap_or(&[]);
                    let line = line.strip_suffix(b"\r").unwrap_or(line).trim_ascii_start();
                    // (`cdir` is how some call the folder that was asked for)
                    return Ok(match mlsx(line) {
                        Row::Entry(_, facts) => facts,
                        Row::Nothing => Facts::of(Kind::Folder),
                        Row::Odd => return Err(Error::new(Code::Io).with_detail(format!("the server says of the entry: {}", said(&body)))),
                    });
                }
                Err(e) if turn.refused == 0 || e.code != Code::Io => return Err(e),
                Err(_) => {}
            }
            drop(turn);
            if self.remembered(path) == Some(None) {
                return Err(gone());
            }
            return self.listed_now(path, ctl)?.ok_or_else(gone);
        }
        let known = match self.remembered(path) {
            Some(known) => known,
            None => self.listed_now(path, ctl)?,
        };
        if known.as_ref().is_none_or(|facts| facts.kind == Kind::File) {
            let mut turn = Turn::take(self, ctl)?;
            if let Some(size) = turn.size(&at, ctl)? {
                let mtime_ns = turn.time(&at, ctl)?.or(known.as_ref().and_then(|facts| facts.mtime_ns));
                return Ok(Facts { size: Some(size), mtime_ns, ..known.unwrap_or_else(|| Facts::of(Kind::File)) });
            }
            // (a server without `SIZE` says so with 500 or 502)
            let knows = !matches!(turn.refused, 500 | 502 | 504);
            if known.is_none() && knows {
                match turn.enter(&at, ctl) {
                    Err(_) if turn.refused != 0 => return Err(gone()),
                    Err(e) => return Err(e),
                    Ok(()) => {}
                }
            }
        }
        self.listed_now(path, ctl)?.ok_or_else(gone)
    }

    fn listed_now(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Option<Facts>> {
        let found = self.fetch_folder(folder_of(path), ctl)?;
        Ok(found.0.into_iter().find(|(name, _)| name == last_name(path)).map(|(_, facts)| facts))
    }

    /// The mode of a file as `ls -la` of its folder has it, for one whose mode
    /// nothing else says. None: this does not say it either. (A server that
    /// knows no options looks for the name `-a`.)
    fn mode_of(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Option<u32>> {
        let at = word(folder_of(path))?;
        let mut turn = Turn::take(self, ctl)?;
        let out = match turn.enter(&at, ctl).and_then(|()| turn.collect("LIST -a".into(), ctl)) {
            Ok(out) => out,
            Err(_) if turn.refused != 0 => return Ok(None),
            Err(e) => return Err(e),
        };
        let now = now();
        let found = rows(&out, |line| list_row(line, now), ctl)?;
        let there = found.0.into_iter().find(|(name, facts)| name == last_name(path) && facts.kind == Kind::File);
        Ok(there.and_then(|(_, facts)| facts.mode))
    }

    /// `look`, with None where nothing has the name.
    fn look_for(self: &Arc<Session>, path: &[u8], ctl: &Control) -> Result<Option<Facts>> {
        match self.look(path, ctl) {
            Ok(facts) => Ok(Some(facts)),
            Err(e) if e.code == Code::NotFound => Ok(None),
            Err(e) => Err(e),
        }
    }

    fn turn<T>(self: &Arc<Session>, ctl: &Control, what: impl FnOnce(&mut Turn) -> Result<T>) -> Result<T> {
        what(&mut Turn::take(self, ctl)?)
    }
}

// ---------------------------------------------------------------------------
// a file that comes
// ---------------------------------------------------------------------------

/// `RETR` of one file, from some byte on.
struct Down {
    s: Arc<Session>,
    turn: Option<Turn>,
    flow: Option<Flow>,
    path: String,
    size: Option<u64>,
    /// Where the next byte of the server belongs.
    at: u64,
    /// The last byte came, and the server said that it was all.
    over: bool,
    /// The bytes from the first number on, once they were fetched.
    copy: Option<(u64, File)>,
}

impl Down {
    fn start(s: &Arc<Session>, path: &[u8], from: u64, size: Option<u64>, ctl: &Control) -> Result<Down> {
        let path = word(path)?;
        let mut turn = Turn::take(s, ctl)?;
        let flow = turn.open(format!("RETR {path}"), from, ctl)?;
        Ok(Down { s: s.clone(), turn: Some(turn), flow: Some(flow), path, size, at: from, over: false, copy: None })
    }

    /// The next bytes; 0: that was all.
    fn next(&mut self, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        let Some(flow) = self.flow.as_mut() else { return if self.over { Ok(0) } else { Err(Error::new(Code::Closed)) } };
        match pull(&self.s, flow, buf, ctl) {
            Ok(Got::Bytes(n)) => {
                self.at += n as u64;
                Ok(n)
            }
            Ok(Got::End(marked)) => self.end(marked, ctl).map(|()| 0),
            Err(e) => {
                // what the server says of it is the better reason
                let said = match (self.turn.as_mut(), self.flow.take()) {
                    (Some(turn), Some(flow)) if e.code == Code::Io => turn.finish(flow, ctl).err(),
                    (_, flow) => {
                        self.flow = flow;
                        None
                    }
                };
                self.stop();
                Err(said.unwrap_or(e))
            }
        }
    }

    fn end(&mut self, marked: bool, ctl: &Control) -> Result<()> {
        let (Some(flow), Some(mut turn)) = (self.flow.take(), self.turn.take()) else { return Ok(()) };
        turn.finish(flow, ctl)?;
        // fewer bytes than the file had when it was looked at: either it is
        // another one by now, or they are not all
        let mut right = self.size == Some(self.at);
        if !right && !(marked && self.size.is_some_and(|size| self.at >= size)) {
            let now = turn.size(&self.path, ctl)?;
            right = now == Some(self.at);
            if !right && (now.is_some() || self.size.is_some()) {
                return Err(changed("fewer bytes came than the file has"));
            }
        }
        if !marked && !right {
            return Err(cut());
        }
        self.over = true;
        Ok(())
    }

    /// Can it give the bytes from `offset` on?
    fn has(&self, offset: u64) -> bool {
        match &self.copy {
            Some((from, _)) => offset >= *from,
            None => (self.over || self.flow.is_some()) && offset >= self.at,
        }
    }

    fn read(&mut self, offset: u64, buf: &mut [u8], ctl: &Control) -> Result<usize> {
        let mut n = 0;
        if let Some((from, file)) = &mut self.copy {
            file.seek(SeekFrom::Start(offset - *from)).map_err(copy_error)?;
            while n < buf.len() {
                match file.read(&mut buf[n..]).map_err(copy_error)? {
                    0 => break,
                    some => n += some,
                }
            }
            return Ok(n);
        }
        let mut over = vec![0u8; if self.at < offset { PIECE } else { 0 }];
        while self.at < offset {
            let most = usize::try_from(offset - self.at).unwrap_or(PIECE).min(PIECE);
            if self.next(&mut over[..most], ctl)? == 0 {
                return Ok(0);
            }
        }
        while n < buf.len() {
            match self.next(&mut buf[n..], ctl)? {
                0 => break,
                some => n += some,
            }
        }
        Ok(n)
    }

    /// Fetches what is left into a private file and gives the turn on.
    fn park(&mut self, ctl: &Control) -> Result<()> {
        if self.flow.is_none() {
            return Ok(());
        }
        let done = (|| {
            room_for(self.size.unwrap_or(0).saturating_sub(self.at))?;
            let mut file = private_file()?;
            let (from, mut buf, mut looked) = (self.at, vec![0u8; PIECE], self.at);
            if self.size.is_none() {
                room_for(LOOK_AGAIN)?;
            }
            loop {
                let n = self.next(&mut buf, ctl)?;
                if n == 0 {
                    return Ok((from, file));
                }
                match self.size {
                    Some(size) if self.at > size => return Err(changed("more bytes came than the file has")),
                    None if self.at - looked > LOOK_AGAIN - PIECE as u64 => {
                        looked = self.at;
                        room_for(LOOK_AGAIN)?;
                    }
                    _ => {}
                }
                file.write_all(&buf[..n]).map_err(copy_error)?;
            }
        })();
        self.copy = Some(done.inspect_err(|_| self.stop())?);
        Ok(())
    }

    /// Ends a transfer that still goes on.
    fn stop(&mut self) {
        if let (Some(mut turn), Some(flow)) = (self.turn.take(), self.flow.take()) {
            turn.give_up(flow);
        }
    }
}

impl Drop for Down {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Is it a file that can be read?
fn file_only(facts: Facts) -> Result<Facts> {
    match facts.kind {
        Kind::File => Ok(facts),
        Kind::Folder => Err(Error::new(Code::IsADirectory)),
        Kind::Link => Err(link_error()),
        Kind::Special => Err(Error::new(Code::Unsupported).with_detail("not a regular file")),
    }
}

fn link_error() -> Error {
    Error::new(Code::Unsupported).with_detail("a link on an FTP server is shown and not followed")
}

/// `Reader::stat` of a file of the server, as in `sftp.rs`.
fn plain_stat(facts: &Facts) -> Option<Stat> {
    let mut stat = facts.stat();
    stat.mode = stat.mode.map(|mode| mode & !0o6000);
    Some(stat)
}

/// Reads a file from start to end. A place that was passed costs a new
/// transfer.
struct FtpReader {
    s: Arc<Session>,
    remote: Vec<u8>,
    path: Text,
    facts: Facts,
    down: Option<Arc<Mutex<Down>>>,
    /// For a viewer of a server without `REST`: all of it is fetched before the
    /// first byte is given.
    whole: bool,
    ctl: Control,
}

impl FtpReader {
    fn read(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let rest = self.s.server()?.rest;
        let near = |down: &Down| down.has(offset) && (!rest || down.copy.is_some() || down.over || offset - down.at <= NEAR);
        let down = match self.down.take().filter(|down| near(&lock(down))) {
            Some(down) => down,
            None => {
                if self.whole {
                    room_for(self.facts.size.unwrap_or(0))?;
                }
                let from = if rest && !self.whole { offset } else { 0 };
                let mut down = Down::start(&self.s, &self.remote, from, self.facts.size, &self.ctl)?;
                if self.whole {
                    down.park(&self.ctl)?;
                }
                Arc::new(Mutex::new(down))
            }
        };
        let mut held = lock(&down);
        if held.flow.is_some() {
            lock(&self.s.turns).down = Some((std::thread::current().id(), Arc::downgrade(&down)));
        }
        let n = held.read(offset, buf, &self.ctl)?;
        drop(held);
        self.down = Some(down);
        Ok(n)
    }
}

impl Reader for FtpReader {
    fn size(&self) -> Option<u64> {
        self.facts.size
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        let path = self.path.clone();
        self.read(offset, buf).map_err(about(&path))
    }

    fn stat(&self) -> Option<Stat> {
        plain_stat(&self.facts)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.facts = self.s.look(&self.remote, &self.ctl).and_then(file_only).map_err(about(&self.path))?;
        self.down = None;
        Ok(self.facts.size)
    }
}

/// Reads parts of a file for a viewer, each with a transfer of its own that
/// begins at `REST`. The last part is kept.
struct FtpParts {
    s: Arc<Session>,
    remote: Vec<u8>,
    path: Text,
    facts: Facts,
    part: (u64, Vec<u8>),
    ctl: Control,
}

impl FtpParts {
    fn fetch(&mut self, from: u64) -> Result<()> {
        let mut bytes = vec![0u8; PART];
        let mut down = Down::start(&self.s, &self.remote, from, self.facts.size, &self.ctl)?;
        let n = down.read(from, &mut bytes, &self.ctl)?;
        drop(down);
        bytes.truncate(n);
        self.part = (from, bytes);
        Ok(())
    }
}

impl Reader for FtpParts {
    fn size(&self) -> Option<u64> {
        self.facts.size
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        let mut n = 0;
        while n < buf.len() {
            let at = offset + n as u64;
            if self.facts.size.is_some_and(|size| at >= size) {
                break;
            }
            let (from, bytes) = &self.part;
            let have = at.checked_sub(*from).and_then(|skip| usize::try_from(skip).ok()).and_then(|skip| bytes.get(skip..)).unwrap_or(&[]);
            if have.is_empty() {
                let path = self.path.clone();
                self.fetch(at).map_err(about(&path))?;
                if self.part.1.is_empty() {
                    break;
                }
                continue;
            }
            let most = have.len().min(buf.len() - n);
            buf[n..n + most].copy_from_slice(&have[..most]);
            n += most;
        }
        Ok(n)
    }

    fn stat(&self) -> Option<Stat> {
        plain_stat(&self.facts)
    }

    fn refresh(&mut self) -> Result<Option<u64>> {
        self.facts = self.s.look(&self.remote, &self.ctl).and_then(file_only).map_err(about(&self.path))?;
        self.part = (0, Vec::new());
        Ok(self.facts.size)
    }
}

// ---------------------------------------------------------------------------
// a file that goes
// ---------------------------------------------------------------------------

/// `STOR` of one file.
struct Up {
    s: Arc<Session>,
    turn: Turn,
    flow: Option<Flow>,
}

impl Up {
    fn start(s: &Arc<Session>, path: &str, ctl: &Control) -> Result<Up> {
        let mut turn = Turn::take(s, ctl)?;
        let flow = turn.open(format!("STOR {path}"), 0, ctl)?;
        lock(&s.turns).up = Some(std::thread::current().id());
        Ok(Up { s: s.clone(), turn, flow: Some(flow) })
    }

    /// Runs `one`, which writes.
    fn push(&mut self, ctl: &Control, mut one: impl FnMut(&mut Flow) -> io::Result<usize>) -> Result<usize> {
        let Some(flow) = self.flow.as_mut() else { return Err(Error::new(Code::Closed)) };
        match moved(&self.s, ctl, || one(flow))? {
            Ok(n) => Ok(n),
            Err(e) if is_late(&e) => Err(Error::new(Code::TimedOut).with_detail("the server takes no more bytes")),
            Err(e) => {
                // the server closed it, and says why on the other one
                let said = self.flow.take().and_then(|flow| self.turn.finish(flow, ctl).err());
                Err(said.unwrap_or_else(|| broken(&e)))
            }
        }
    }

    fn send(&mut self, mut data: &[u8], ctl: &Control) -> Result<()> {
        while !data.is_empty() {
            let n = self.push(ctl, |flow| match flow.write(data) {
                Ok(0) => Err(ErrorKind::WriteZero.into()),
                got => got,
            })?;
            data = &data[n..];
        }
        Ok(())
    }

    /// Every byte was sent: the server says that it has them.
    fn done(&mut self, ctl: &Control) -> Result<()> {
        self.push(ctl, |flow| flow.flush().map(|()| 0))?;
        self.flow.take().map_or(Ok(()), |flow| self.turn.finish(flow, ctl))
    }
}

impl Drop for Up {
    /// Closing the connection for the data is the end of the file for the
    /// server: what it has is the part file, which the caller removes.
    fn drop(&mut self) {
        if let Some(flow) = self.flow.take() {
            self.turn.give_up(flow);
        }
    }
}

struct FtpWriter {
    s: Arc<Session>,
    ctl: Control,
    path: Text,
    target: Vec<u8>,
    /// The part file, until it has its name or is gone.
    part: Option<Vec<u8>>,
    up: Option<Up>,
    written: u64,
    /// The part file may be there.
    begun: bool,
    /// It was made empty first, and a second `STOR` fills it.
    twice: bool,
    sent: bool,
    /// The error of a step whose caller cannot be told of it.
    failed: Option<Error>,
    mode: WriteMode,
    replaces: Option<Target>,
    timed: bool,
    /// The mode of the new file (module text, "Rights"); None: the one that the
    /// server gives it.
    planned: Option<u32>,
    /// `planned` is for the owner alone, since nobody knows the mode of the
    /// file that is replaced.
    unknown: bool,
}

/// Is it a mode that keeps the group or others from reading?
fn is_closed(mode: u32) -> bool {
    mode & 0o044 != 0o044
}

impl FtpWriter {
    fn open(s: Arc<Session>, target: Vec<u8>, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<FtpWriter> {
        if options.mode == WriteMode::Append {
            return Err(Error::new(Code::Unsupported).with_path(path).with_detail("nothing is added to a file over FTP: it could not be undone"));
        }
        let chmod = s.server()?.chmod;
        let mut old = s.look_for(&target, ctl)?;
        match (options.mode, &old) {
            (WriteMode::Create, Some(_)) if !options.in_place_of_folder => return Err(Error::new(Code::Exists).with_path(path)),
            (WriteMode::Replace, Some(there)) if there.kind == Kind::Folder => return Err(Error::new(Code::IsADirectory).with_path(path)),
            _ => {}
        }
        if chmod && options.mode == WriteMode::Replace && old.as_ref().is_some_and(|there| there.mode.is_none()) {
            // (`SIZE` does not say the rights)
            if let (Some(there), Some(listed)) = (&mut old, s.listed_now(&target, ctl)?) {
                (there.mode, there.owner, there.group) = (listed.mode, listed.owner, listed.group);
            }
        }
        // a file that is replaced hands its mode on
        let replaced = old.as_ref().filter(|there| there.kind == Kind::File);
        let mut handed = replaced.and_then(|there| there.mode).map(|mode| mode & 0o777);
        let source = options.unix_mode.map(|mode| mode & 0o755).filter(|mode| is_closed(*mode));
        let mut unknown = false;
        if chmod && options.mode == WriteMode::Replace && replaced.is_some() && options.attrs.mode.is_none() && handed.is_none() {
            handed = s.mode_of(&target, ctl)?.map(|mode| mode & 0o777);
            unknown = handed.is_none() && source.is_none();
        }
        let planned = options.attrs.mode.or(handed).or(source).or(unknown.then_some(0o600)).filter(|_| chmod);
        let name = Text::from_bytes(last_name(&target));
        let w = FtpWriter {
            part: Some(sibling(&target, &beside(&name, PART_SUFFIX))),
            ctl: ctl.clone(),
            path: path.clone(),
            target,
            up: None,
            written: 0,
            begun: false,
            twice: false,
            sent: false,
            failed: None,
            mode: options.mode,
            replaces: options.replaces.clone(),
            timed: false,
            planned,
            unknown,
            s,
        };
        if options.mode == WriteMode::Replace && w.replaces.is_some() {
            w.is_the_target(old.as_ref())?;
        }
        Ok(w)
    }

    /// Is what has the name the entry `replaces` names (`sftp.rs`)?
    fn is_the_target(&self, now: Option<&Facts>) -> Result<()> {
        let Some(want) = &self.replaces else { return Ok(()) };
        match now {
            None => Err(changed("the file is gone").with_path(&self.path)),
            Some(there) if there.kind != Kind::Folder && want.is_still(&Target::of(&there.stat(), None)) => Ok(()),
            Some(_) => Err(changed("it is not what was looked at").with_path(&self.path)),
        }
    }

    fn file(&self) -> Result<String> {
        word(self.part.as_deref().ok_or_else(|| Error::new(Code::Closed))?)
    }

    /// Begins the part file. One that others may not read is closed to them
    /// while it is empty (module text, "Rights").
    fn start(&mut self) -> Result<Up> {
        let part = self.file()?;
        self.begun = true;
        if self.planned.is_some_and(is_closed) {
            self.twice = true;
            let mut up = Up::start(&self.s, &part, &self.ctl)?;
            up.done(&self.ctl)?;
            up.turn.chmod(&part, 0o600, &self.ctl)?;
        }
        Up::start(&self.s, &part, &self.ctl)
    }

    fn put(&mut self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        if self.up.is_none() {
            self.up = Some(self.start()?);
        }
        self.written += data.len() as u64;
        self.up.as_mut().map_or(Ok(()), |up| up.send(data, &self.ctl))
    }

    /// Every byte is in the part file, which is as long as they are.
    fn settle(&mut self) -> Result<()> {
        if let Some(e) = &self.failed {
            return Err(e.clone());
        }
        if self.sent {
            return Ok(());
        }
        let part = self.file()?;
        let mut up = match self.up.take() {
            Some(up) => up,
            None => self.start()?,
        };
        up.done(&self.ctl)?;
        let mut there = up.turn.size(&part, &self.ctl)?;
        drop(up);
        if there.is_none() && self.twice {
            // the bytes may be under another name (module text, "Rights")
            let bytes = self.part.clone().unwrap_or_default();
            there = self.s.listed_now(&bytes, &self.ctl)?.and_then(|facts| facts.size);
            if there.is_none() {
                return Err(Error::new(Code::Io).with_detail("the server does not say how long the new file is, so nobody knows whether it has the bytes"));
            }
        }
        if there.is_some_and(|size| size != self.written) {
            return Err(Error::new(Code::Io).with_detail(format!("the file on the server has {} bytes, and {} were sent", there.unwrap_or(0), self.written)));
        }
        self.sent = true;
        Ok(())
    }

    /// The new file gets its time. False: the server has no way for it.
    fn put_time(&mut self, attrs: &Attrs) -> Result<bool> {
        let Some(ns) = attrs.mtime_ns.filter(|_| !self.timed) else { return Ok(true) };
        let part = self.file()?;
        self.timed = true;
        self.s.turn(&self.ctl, |turn| turn.set_time(&part, ns, &self.ctl))
    }

    fn finish(&mut self, attrs: &Attrs) -> Result<()> {
        self.settle()?;
        let (s, ctl, part) = (self.s.clone(), self.ctl.clone(), self.file()?);
        if let Some(mode) = attrs.mode.or(self.planned).filter(|_| s.server().is_ok_and(|server| server.chmod)) {
            s.turn(&ctl, |turn| turn.chmod(&part, mode, &ctl))?;
        }
        self.put_time(attrs)?;
        // the last look at what has the name (module text, "Writing")
        let now = s.look_for(&self.target, &ctl)?;
        let target = word(&self.target)?;
        match (self.mode, &now) {
            (WriteMode::Create, Some(_)) => return Err(Error::new(Code::Exists)),
            (_, Some(there)) if there.kind == Kind::Folder => return Err(Error::new(Code::IsADirectory)),
            _ => {}
        }
        if self.mode == WriteMode::Replace {
            self.is_the_target(now.as_ref())?;
        }
        s.turn(&ctl, |turn| match now {
            Some(_) => rename_over(turn, &part, &target, &self.target, &ctl),
            None => {
                if self.mode == WriteMode::Create {
                    turn.vacant(&target, &ctl)?;
                }
                turn.rename(&part, &target, &ctl)
            }
        })
    }

    /// Takes away what was written. A part file that cannot go stays, and a
    /// search for leftovers finds it.
    fn give_up(&mut self) {
        self.up = None;
        let part = self.file();
        self.part = None;
        if let (true, Ok(part)) = (self.begun, part) {
            let ctl = Control::with_timeout(PATIENCE);
            let _ = self.s.turn(&ctl, |turn| turn.delete(&part, &ctl));
        }
    }
}

/// Gives `from` the name `to`, which a file or a link has.
fn rename_over(turn: &mut Turn, from: &str, to: &str, target: &[u8], ctl: &Control) -> Result<()> {
    let first = turn.rename(from, to, ctl);
    if first.is_ok() || turn.refused < 500 {
        return first;
    }
    // it does not rename onto a file: the old one goes aside
    let aside = word(&sibling(target, &beside(&Text::from_bytes(last_name(target)), OLD_SUFFIX)))?;
    if turn.rename(to, &aside, ctl).is_err() {
        return first;
    }
    if let Err(e) = turn.rename(from, to, ctl) {
        // (with a time of its own: the caller may have given up)
        if turn.rename(&aside, to, &Control::with_timeout(PATIENCE)).is_err() {
            turn.s.note(format!("the old file is left under the name {}", shown(&aside.chars().map(|c| c as u8).collect::<Vec<_>>())));
        }
        return Err(e);
    }
    if turn.delete(&aside, ctl).is_err() {
        turn.s.note(format!("the old file could not be removed: {}", shown(&aside.chars().map(|c| c as u8).collect::<Vec<_>>())));
    }
    Ok(())
}

impl Writer for FtpWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        let path = self.path.clone();
        self.put(data).map_err(about(&path))
    }

    fn commit(self: Box<Self>, attrs: &Attrs) -> Result<()> {
        self.commit_and_tell(attrs).map(drop)
    }

    fn commit_and_tell(mut self: Box<Self>, attrs: &Attrs) -> Result<Option<Error>> {
        match self.finish(attrs) {
            Ok(()) => {
                self.part = None;
                let told = self.unknown && attrs.mode.is_none();
                Ok(told.then(|| Error::new(Code::Other(OWNER_ONLY)).with_path(&self.path).with_detail("the server does not say the mode of the old file")))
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

    /// Sets the time here, since only the server can tell. A server that has
    /// no way for it is said once in a session.
    fn takes_times(&mut self, attrs: &Attrs) -> bool {
        let set = self.settle().and_then(|()| self.put_time(attrs));
        match set {
            Ok(true) => true,
            Ok(false) => self.s.told.swap(true, Ordering::AcqRel),
            Err(e) => {
                self.failed = Some(e);
                true
            }
        }
    }

    fn settled(&mut self) -> Result<()> {
        self.settle().map_err(about(&self.path))
    }

    /// (It is there from the first byte on, and in every case after
    /// `takes_times`.)
    fn name_now(&self) -> Option<Text> {
        Some(Text::from_bytes(last_name(self.part.as_deref().unwrap_or(&self.target))))
    }
}

impl Drop for FtpWriter {
    fn drop(&mut self) {
        if self.part.is_some() {
            self.give_up();
        }
    }
}

// ---------------------------------------------------------------------------
// the provider
// ---------------------------------------------------------------------------

pub struct FtpProvider {
    sessions: Sessions,
}

/// Registers the `ftp` provider. `Engine::new` calls it.
pub fn install(shared: &Arc<Shared>) {
    shared.register(Arc::new(FtpProvider { sessions: shared.ftp.clone() }));
}

impl FtpProvider {
    /// The session of a path, and the path on the server.
    fn at(&self, path: &Text) -> Result<(Arc<Session>, Vec<u8>)> {
        let bytes = path.as_bytes();
        let Some(cut) = bytes.iter().position(|c| *c == b'/') else {
            let why = "the start folder of a site has a location of its own: the open session says it";
            return Err(Error::new(Code::InvalidArgument).with_path(path).with_detail(why));
        };
        let no_name = || Error::new(Code::InvalidName).with_path(path).with_detail("a name that no bytes of a server stand for");
        let site = Text::from_generalized(&bytes[..cut]).ok_or_else(no_name)?;
        let remote = Text::from_generalized(&bytes[cut..]).and_then(|t| t.to_bytes()).ok_or_else(no_name)?;
        word(&remote).map_err(about(path))?;
        let session = lock(&self.sessions.0).get(&site).cloned();
        let session = session.ok_or_else(|| not_connected("the site has no session").with_path(path))?;
        if let Some(dead) = session.dead() {
            return Err(about(path)(after(&dead)));
        }
        session.server().map_err(about(path))?;
        Ok((session, remote))
    }

    fn list_it(&self, path: &Text, follow: bool, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let (s, remote) = self.at(path)?;
        if !follow && s.look(&remote, ctl)?.kind != Kind::Folder {
            return Err(Error::new(Code::NotADirectory));
        }
        let (named, odd) = s.read_folder(&remote, ctl)?;
        named.iter().map(|(name, facts)| facts.entry(name)).chain(odd).try_for_each(|entry| {
            ctl.check()?;
            sink(entry)
        })
    }
}

impl Provider for FtpProvider {
    fn scheme(&self) -> &str {
        FTP
    }

    /// What every server can do.
    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::WRITE | Caps::MKDIR | Caps::DELETE | Caps::RENAME | Caps::SLOW)
    }

    fn caps_at(&self, path: &Text) -> Caps {
        let mut caps = self.caps();
        if let Ok((s, _)) = self.at(path) {
            if s.server().is_ok_and(|server| server.chmod) {
                caps.0 |= Caps::MODE;
            }
            if matches!(*lock(&s.times), Times::Mfmt | Times::Mdtm) {
                caps.0 |= Caps::TIMES;
            }
        }
        caps
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list_it(path, true, ctl, sink).map_err(about(path))
    }

    fn list_nofollow(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.list_it(path, false, ctl, sink).map_err(about(path))
    }

    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        let (s, remote) = self.at(path)?;
        let facts = s.look(&remote, ctl).map_err(about(path))?;
        if follow && facts.kind == Kind::Link {
            return Err(link_error().with_path(path));
        }
        Ok(facts.entry(last_name(&remote)))
    }

    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (s, remote) = self.at(path)?;
        let facts = s.look(&remote, ctl).and_then(file_only).map_err(about(path))?;
        Ok(Box::new(FtpReader { s, remote, path: path.clone(), facts, down: None, whole: false, ctl: ctl.clone() }))
    }

    fn open_view(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        let (s, remote) = self.at(path)?;
        let facts = s.look(&remote, ctl).and_then(file_only).map_err(about(path))?;
        let (path, ctl) = (path.clone(), ctl.clone());
        if s.server()?.rest {
            return Ok(Box::new(FtpParts { s, remote, path, facts, part: (0, Vec::new()), ctl }));
        }
        Ok(Box::new(FtpReader { s, remote, path, facts, down: None, whole: true, ctl }))
    }

    fn open_write(&self, path: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        let (s, target) = self.at(path)?;
        FtpWriter::open(s, target, path, options, ctl).map_err(about(path)).map(|w| Box::new(w) as Box<dyn Writer>)
    }

    fn mkdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let at = word(&remote)?;
        let made = s.turn(ctl, |turn| turn.ask(format!("MKD {at}"), &[Status::PathCreated, Status::RequestedFileActionOk, Status::CommandOk], ctl).map(drop));
        made.map_err(|e| {
            // (not every server says why)
            let there = !of_session(&e) && matches!(s.look_for(&remote, ctl), Ok(Some(_)));
            about(path)(if there { Error::new(Code::Exists) } else { e })
        })
    }

    fn untrusted(&self) -> bool {
        true
    }

    fn no_folder(&self, paths: &[Text], ctl: &Control) -> Result<Option<usize>> {
        let Some(last) = paths.last() else { return Ok(None) };
        let (s, _) = self.at(last)?;
        let costly = !s.server().map_err(about(last))?.mlst;
        if costly && lock(&s.held).as_ref().is_some_and(|(held, at)| held.starts_with(paths) && at.elapsed() < HELD) {
            return Ok(None);
        }
        let found = one_by_one(self, paths, ctl)?;
        if costly {
            *lock(&s.held) = found.is_none().then(|| (paths.to_vec(), Instant::now()));
        }
        Ok(found)
    }

    /// `LIST` tells minutes or days, in the zone of the server.
    fn lists_times(&self, path: &Text) -> bool {
        self.at(path).is_ok_and(|(s, _)| s.server().is_ok_and(|server| server.mlst))
    }

    fn remove(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let at = word(&remote)?;
        s.turn(ctl, |turn| turn.delete(&at, ctl)).map_err(|e| {
            let better = if e.code == Code::Io && s.alive() { s.look(&remote, ctl) } else { return about(path)(e) };
            about(path)(match better {
                Ok(facts) if facts.kind == Kind::Folder => Error::new(Code::IsADirectory),
                Err(why) if why.code == Code::NotFound => why,
                _ => e,
            })
        })
    }

    fn rmdir(&self, path: &Text, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        let at = word(&remote)?;
        let gone = s.turn(ctl, |turn| turn.ask(format!("RMD {at}"), &[Status::RequestedFileActionOk, Status::CommandOk], ctl).map(drop));
        gone.map_err(|e| {
            let full = e.code == Code::Io && s.alive() && s.read_folder(&remote, ctl).is_ok_and(|(named, odd)| !named.is_empty() || !odd.is_empty());
            about(path)(if full { Error::new(Code::NotEmpty) } else { e })
        })
    }

    fn rename(&self, from: &Text, to: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let (s, old) = self.at(from)?;
        let (other, new) = self.at(to)?;
        if !Arc::ptr_eq(&s, &other) {
            return Err(Error::new(Code::CrossDevice).with_path(from));
        }
        let there = s.look_for(&new, ctl).map_err(about(to))?;
        match &there {
            Some(_) if !replace => return Err(Error::new(Code::Exists).with_path(to)),
            Some(there) if there.kind == Kind::Folder => {
                return Err(Error::new(Code::Unsupported).with_path(to).with_detail("the server has no rename that replaces a folder"));
            }
            _ => {}
        }
        let (a, b) = (word(&old)?, word(&new)?);
        // (`Name` to `name` on a server that takes them for one: the name is
        // taken, by the entry itself; module text, "Writing")
        if there.is_none() && !replace && !a.eq_ignore_ascii_case(&b) {
            s.turn(ctl, |turn| turn.vacant(&b, ctl)).map_err(about(to))?;
        }
        let done = s.turn(ctl, |turn| if there.is_some() { rename_over(turn, &a, &b, &new, ctl) } else { turn.rename(&a, &b, ctl) });
        done.map_err(about(from))
    }

    fn set_attrs(&self, path: &Text, attrs: &Attrs, _follow: bool, ctl: &Control) -> Result<()> {
        let (s, remote) = self.at(path)?;
        if attrs.is_empty() {
            return Ok(());
        }
        let cannot = |what: &str| Error::new(Code::Unsupported).with_path(path).with_detail(what);
        if attrs.uid.is_some() || attrs.gid.is_some() || attrs.ctime_ns.is_some() || attrs.win_attrs.is_some() || attrs.inode.is_some() {
            return Err(cannot("FTP sets a mode and the time of the last change, and nothing else"));
        }
        if attrs.mode.is_some() && !s.server()?.chmod {
            return Err(cannot("the server has no SITE CHMOD"));
        }
        if attrs.mtime_ns.is_none() && attrs.atime_ns.is_some() {
            return Err(cannot("FTP has no time of the last access"));
        }
        if s.look(&remote, ctl).map_err(about(path))?.kind == Kind::Link {
            // (the commands would set what it leads to)
            return Err(link_error().with_path(path));
        }
        let at = word(&remote)?;
        let set = s.turn(ctl, |turn| {
            if let Some(mode) = attrs.mode {
                turn.chmod(&at, mode, ctl)?;
            }
            attrs.mtime_ns.map_or(Ok(true), |ns| turn.set_time(&at, ns, ctl))
        });
        if set.map_err(about(path))? { Ok(()) } else { Err(cannot("the server has no command that sets a time")) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 2026-12-30 12:00:00
    const NOW: i64 = 1_798_632_000;

    fn row(line: &str) -> Option<(String, Kind, Option<u64>, Option<String>)> {
        match list_row(line.as_bytes(), NOW) {
            Row::Entry(name, facts) => Some((String::from_utf8(name).unwrap(), facts.kind, facts.size, facts.mtime_ns.and_then(stamp))),
            Row::Nothing => Some(("nothing".into(), Kind::Special, None, None)),
            Row::Odd => None,
        }
    }

    fn some(name: &str, kind: Kind, size: Option<u64>, time: &str) -> Option<(String, Kind, Option<u64>, Option<String>)> {
        Some((name.into(), kind, size, Some(time.into())))
    }

    #[test]
    fn lines_of_list() {
        for (line, want) in [
            ("-rw-r--r--   1 owner    group        1234 Jan  2  2025 a name", some("a name", Kind::File, Some(1234), "20250102000000")),
            ("-rw-r--r--   1 1000     100          1234 Dec 30 02:20  begins", some(" begins", Kind::File, Some(1234), "20261230022000")),
            // the last time that date was
            ("-rw-r--r--   1 a b 1 Dec 31 23:59 eve", some("eve", Kind::File, Some(1), "20261231235900")),
            ("-rw-r--r--   1 a b 1 Jun  1 10:00 x", some("x", Kind::File, Some(1), "20260601100000")),
            // a day before the month, no group, an owner of two words, ISO days
            ("-rw-r--r--   1 a b 12 30 Dec 2025 x", some("x", Kind::File, Some(12), "20251230000000")),
            ("-rw-r--r--   1 100 100 12 Dec 30 2025 x", some("x", Kind::File, Some(12), "20251230000000")),
            ("-rw-r--r--   1 owner 7 Dec 30 2025 x", some("x", Kind::File, Some(7), "20251230000000")),
            ("-rw-r--r--   1 the owner grp 7 Dec 30 2025 x", some("x", Kind::File, Some(7), "20251230000000")),
            ("drwxr-xr-x   2 a b 4096 2026-01-02 03:04 d", some("d", Kind::Folder, Some(4096), "20260102030400")),
            ("lrwxrwxrwx   1 a b 4 Jan  2  2026 l -> to", some("l", Kind::Link, Some(4), "20260102000000")),
            // two ways to cut it
            ("lrwxrwxrwx   1 a b 4 Jan  2  2026 l -> to -> x", None),
            ("total 12", Some(("nothing".into(), Kind::Special, None, None))),
            ("drwxr-xr-x   2 a b 4096 Jan  2  2026 ..", Some(("nothing".into(), Kind::Special, None, None))),
            ("01-02-26  03:04PM       <DIR>          a dir", some("a dir", Kind::Folder, None, "20260102150400")),
            ("12-31-2025  12:04AM                 1234 a file", some("a file", Kind::File, Some(1234), "20251231000400")),
            ("13-31-25  12:04AM                 1234 x", None),
            ("-rw-r--r--   1 a b 1 Jan 32 2026 x", None),
            ("-rw-r--r--   1 a b size Jan  2 2026 x", None),
            ("ls: cannot open", None),
            ("-", None),
        ] {
            assert_eq!(row(line), want, "{line:?}");
        }
    }

    #[test]
    fn facts_of_mlsd() {
        let Row::Entry(name, facts) = mlsx(b"Type=file;Size=12;Modify=20260102030405.5;UNIX.mode=0644; a; name") else { panic!() };
        assert_eq!((name, facts.kind, facts.size, facts.mode), (b"a; name".to_vec(), Kind::File, Some(12), Some(0o644)));
        assert_eq!(facts.mtime_ns.unwrap() % SECOND, SECOND / 2);
        assert!(matches!(mlsx(b"type=cdir; ."), Row::Nothing));
        assert!(matches!(mlsx(b"type=OS.unix=slink:/x; l"), Row::Entry(_, Facts { kind: Kind::Link, .. })));
        for odd in [&b"size=1; x"[..], b"type=file;x", b"nonsense x", b"type=file; ", b"\xff=1; x"] {
            assert!(matches!(mlsx(odd), Row::Odd), "{odd:?}");
        }
        for name in [&b"a/b"[..], b"..", b"", b"a\rb", b"a\xc2\x85b"] {
            assert!(!is_name(name) && has_control(&unreadable(name).name), "{name:?}");
        }
        assert!(is_name(b"\xff bytes") && is_name("\u{e9}".as_bytes()));
    }

    #[test]
    fn answers() {
        assert_eq!(folder_in(b"257 \"/a \"\"b\"\"\" is it").unwrap(), b"/a \"b\"");
        assert_eq!(folder_in(b"257 \"/a\nb\" is it"), None);
        assert_eq!(folder_in(b"257 /a"), None);
        assert_eq!(number_of(b"211-first\r\n x\r\n550 last\r\n"), 550);
        assert_eq!(refused(550, b"550 permission denied: No such file or directory").code, Code::NotFound);
        assert_eq!(refused(550, b"550 no").code, Code::Io);
        assert_eq!(refused(552, b"552 no").code, Code::NoSpace);
        assert_eq!(stamp_of("20260230"), None);
        assert_eq!(folder_of(b"/a"), b"/");
        assert_eq!(folder_of(b"/a/b"), b"/a");
        // what is no certificate has no facts, and nothing breaks
        for der in [&b""[..], b"\x30", b"\x30\x84\xff\xff\xff\xff", b"\x30\x03\x30\x01\x02"] {
            assert_eq!(facts_of(der), ["", "", "", ""]);
        }
    }

    #[test]
    fn items_and_fields() {
        let options = |host, user| Options::new(host, None, user, Tls::Explicit);
        assert_eq!(options("HOST", "me").item().unwrap(), "ftp-password:me@host");
        assert_eq!(Options::new("fe80::1", Some(21), "me", Tls::Explicit).item().unwrap(), "ftp-password:me@[fe80::1]:21");
        assert!(options("h", "anonymous").check().is_ok());
        for bad in [options("-h", "me"), options("", "me"), options("h", ""), options("h", "a\r\nDELE x"), options("h/x", "me"), Options::new("h", Some(0), "me", Tls::Plain)] {
            assert_eq!(bad.check().unwrap_err().code, Code::InvalidArgument, "{bad:?}");
        }
    }
}

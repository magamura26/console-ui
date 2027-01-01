//! FTP sessions against a server of this file: a listener on 127.0.0.1, on a
//! port the system picks, with files in memory. It ends with its test. Nothing
//! else is connected to, and nobody is looked up. 192.0.2.0/24 is for examples
//! (RFC 5737): the server names an address of it, and nobody goes there.
//!
//! The certificates and their keys are in `ftp_certs`, made up for this.

use std::collections::BTreeMap;
use std::fs;
use std::io::{ErrorKind, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use connav_core::askpass::Question;
use connav_core::events::Value;
use connav_core::ftp::{Options, Tls};
use connav_core::jobs::{Kind, LogLine, Spec, State, Summary};
use connav_core::provider::{Attrs, Control, Provider, Reader, WriteMode, WriteOptions, DIR, LINK, SPECIAL};
use connav_core::secrets::Secret;
use connav_core::sftp::Opened;
use connav_core::{Allowed, Engine, Error, Location, Text};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use rustls::{ServerConfig, ServerConnection, StreamOwned};
use sha2::{Digest, Sha256};

mod servers;

const PATIENCE: Duration = Duration::from_secs(60);
/// The limit of each step in these tests.
const STEP: Duration = Duration::from_secs(10);
const PASSWORD: &str = "made-up-word";
const ONE: &[u8] = include_bytes!("ftp_certs/one.pem");
const TWO: &[u8] = include_bytes!("ftp_certs/two.pem");

// ---------------------------------------------------------------------------
// the server
// ---------------------------------------------------------------------------

/// What the server does otherwise than a good one.
#[derive(Clone)]
struct Does {
    tls: bool,
    /// The PEM text with its certificate and key.
    pem: &'static [u8],
    auth: bool,
    prot: bool,
    /// The names of `FEAT`.
    feat: Vec<&'static str>,
    epsv: bool,
    size: bool,
    /// `LIST` in the form of Windows.
    dos: bool,
    /// Lines of a listing besides those of the files.
    more: Vec<Vec<u8>>,
    /// A transfer stops after so many bytes, and the control connection too.
    dies_at: Option<usize>,
    /// The data connection ends without the end mark of TLS.
    unmarked: bool,
    /// It renames onto a file.
    over: bool,
    /// It repeats the password in its answer.
    repeats: bool,
    /// It answers nothing to this command.
    silent: &'static str,
    /// Answers that stand in place of its own, by the command.
    answers: Vec<(&'static str, &'static str)>,
    /// `LIST` leaves out the names that begin with a dot.
    hides: bool,
    /// The size it says of every file.
    claims: Option<usize>,
    /// After an upload it sends a byte now and then on the data connection.
    drips: bool,
    /// It takes any name for `RNFR`, and looks at it when `RNTO` comes.
    trusts: bool,
    /// An upload to a name that is taken is stored under another one.
    strays: bool,
    /// `LIST` knows no options: nothing has the name `-a`.
    plain: bool,
    /// It has no room for a file longer than this: it says so after the last byte,
    /// and keeps nothing of it.
    room: Option<usize>,
}

impl Default for Does {
    fn default() -> Does {
        Does {
            tls: false,
            pem: ONE,
            auth: true,
            prot: true,
            feat: vec!["UTF8", "MLST type*;size*;modify*;", "REST STREAM", "SIZE", "MDTM", "MFMT", "EPSV"],
            epsv: true,
            size: true,
            dos: false,
            more: Vec::new(),
            dies_at: None,
            unmarked: false,
            over: true,
            repeats: false,
            silent: "-",
            answers: Vec::new(),
            hides: false,
            claims: None,
            drips: false,
            trusts: false,
            strays: false,
            plain: false,
            room: None,
        }
    }
}

/// One without the commands of RFC 3659.
fn old() -> Does {
    Does { feat: Vec::new(), epsv: false, ..Does::default() }
}

#[derive(Clone)]
struct Node {
    folder: bool,
    data: Vec<u8>,
    time: String,
    mode: u32,
}

#[derive(Default)]
struct Seen {
    /// Every byte that came without TLS on the control connection.
    clear: Vec<u8>,
    commands: Vec<String>,
    connections: usize,
    /// Bytes that were sent after an upload.
    drops: usize,
}

struct Server {
    port: u16,
    does: Arc<Mutex<Does>>,
    files: Arc<Mutex<BTreeMap<String, Node>>>,
    seen: Arc<Mutex<Seen>>,
    over: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

fn node(data: &[u8]) -> Node {
    Node { folder: false, data: data.to_vec(), time: "20260102030405".into(), mode: 0o644 }
}

impl Server {
    fn new(does: Does) -> Server {
        let listener = TcpListener::bind("127.0.0.1:0").expect("a port of this machine");
        let port = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let folder = Node { folder: true, ..node(b"") };
        let mut files = BTreeMap::new();
        files.insert("/".to_string(), folder.clone());
        files.insert("/home".to_string(), folder.clone());
        files.insert("/home/sub".to_string(), folder);
        files.insert("/home/a.txt".to_string(), node(b"from the server\n"));
        files.insert("/home/sub/inner.txt".to_string(), node(b"inside\n"));
        let mut server = Server { port, does: Arc::new(Mutex::new(does)), files: Arc::new(Mutex::new(files)), seen: Arc::default(), over: Arc::default(), thread: None };
        let (does, files, seen, over) = (server.does.clone(), server.files.clone(), server.seen.clone(), server.over.clone());
        server.thread = Some(std::thread::spawn(move || {
            let mut talks = Vec::new();
            while !over.load(Ordering::Acquire) {
                match listener.accept() {
                    Ok((stream, _)) => {
                        stream.set_nonblocking(false).unwrap();
                        seen.lock().unwrap().connections += 1;
                        let talk = Talk { does: does.lock().unwrap().clone(), files: files.clone(), seen: seen.clone(), over: over.clone(), ..Talk::new() };
                        talks.push(std::thread::spawn(move || talk.run(stream)));
                    }
                    Err(e) if e.kind() == ErrorKind::WouldBlock => std::thread::sleep(Duration::from_millis(2)),
                    Err(_) => break,
                }
            }
            for talk in talks {
                let _ = talk.join();
            }
        }));
        server
    }

    fn put(&self, path: &str, data: &[u8]) {
        self.files.lock().unwrap().insert(path.into(), node(data));
    }

    fn data(&self, path: &str) -> Option<Vec<u8>> {
        self.files.lock().unwrap().get(path).map(|node| node.data.clone())
    }

    fn names(&self, folder: &str) -> Vec<String> {
        let files = self.files.lock().unwrap();
        files.keys().filter_map(|path| path.strip_prefix(folder)?.strip_prefix('/')).filter(|name| !name.is_empty() && !name.contains('/')).map(String::from).collect()
    }

    fn commands(&self) -> Vec<String> {
        self.seen.lock().unwrap().commands.clone()
    }

    fn count(&self, word: &str) -> usize {
        self.commands().iter().filter(|said| said.starts_with(word)).count()
    }

    fn clear(&self) -> String {
        String::from_utf8_lossy(&self.seen.lock().unwrap().clear).into_owned()
    }

    fn options(&self) -> Options {
        let tls = if self.does.lock().unwrap().tls { Tls::Explicit } else { Tls::Plain };
        let mut options = Options::new("127.0.0.1", Some(self.port.into()), "me", tls);
        options.timeout = STEP;
        options.password = Some(secret(PASSWORD));
        if tls == Tls::Explicit {
            options.pin = Some(pin_of(ONE));
        }
        options
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.over.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

fn pin_of(pem: &[u8]) -> [u8; 32] {
    Sha256::digest(CertificateDer::from_pem_slice(pem).unwrap()).into()
}

/// A connection, with or without TLS.
enum Wire {
    Plain(TcpStream),
    Tls(Box<StreamOwned<ServerConnection, TcpStream>>),
}

impl Wire {
    fn socket(&self) -> &TcpStream {
        match self {
            Wire::Plain(stream) => stream,
            Wire::Tls(stream) => &stream.sock,
        }
    }

    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        match self {
            Wire::Plain(stream) => stream.read(buf),
            Wire::Tls(stream) => stream.read(buf),
        }
    }

    fn write(&mut self, data: &[u8]) -> std::io::Result<()> {
        match self {
            Wire::Plain(stream) => stream.write_all(data),
            Wire::Tls(stream) => stream.write_all(data).and_then(|()| stream.flush()),
        }
    }

    fn close(mut self, marked: bool) {
        if let (Wire::Tls(stream), true) = (&mut self, marked) {
            stream.conn.send_close_notify();
            let _ = stream.flush();
        }
        let _ = self.socket().shutdown(Shutdown::Write);
        // what the other side still says; without this its last bytes would be
        // answered with a reset
        let mut rest = [0u8; 512];
        let _ = self.socket().set_read_timeout(Some(Duration::from_millis(500)));
        while matches!(self.socket().read(&mut rest), Ok(n) if n > 0) {}
    }
}

/// How the next data connection is made.
enum Data {
    Listens(TcpListener),
    Goes(String),
}

/// One control connection.
struct Talk {
    does: Does,
    files: Arc<Mutex<BTreeMap<String, Node>>>,
    seen: Arc<Mutex<Seen>>,
    over: Arc<AtomicBool>,
    line: Option<Wire>,
    config: Option<Arc<ServerConfig>>,
    cwd: String,
    protects: bool,
    rest: usize,
    renames: Option<String>,
    data: Option<Data>,
}

impl Talk {
    fn new() -> Talk {
        Talk {
            does: Does::default(),
            files: Arc::default(),
            seen: Arc::default(),
            over: Arc::default(),
            line: None,
            config: None,
            cwd: "/home".into(),
            protects: false,
            rest: 0,
            renames: None,
            data: None,
        }
    }

    fn say(&mut self, said: &str) {
        let _ = self.line.as_mut().unwrap().write(format!("{said}\r\n").as_bytes());
    }

    fn hear(&mut self) -> Option<Vec<u8>> {
        let mut out = Vec::new();
        let mut one = [0u8; 1];
        loop {
            let line = self.line.as_mut().unwrap();
            match line.read(&mut one) {
                Ok(0) => return None,
                Ok(_) => {
                    if matches!(line, Wire::Plain(_)) {
                        self.seen.lock().unwrap().clear.push(one[0]);
                    }
                    if one[0] == b'\n' {
                        out.pop();
                        return Some(out);
                    }
                    out.push(one[0]);
                }
                Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) && !self.over.load(Ordering::Acquire) => {}
                Err(_) => return None,
            }
        }
    }

    fn secured(&self, stream: TcpStream) -> std::io::Result<Wire> {
        let conn = ServerConnection::new(self.config.clone().unwrap()).unwrap();
        let mut stream = StreamOwned::new(conn, stream);
        while stream.conn.is_handshaking() {
            match stream.conn.complete_io(&mut stream.sock) {
                Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) && !self.over.load(Ordering::Acquire) => {}
                done => drop(done?),
            }
        }
        Ok(Wire::Tls(Box::new(stream)))
    }

    fn data(&mut self) -> Option<Wire> {
        let stream = match self.data.take()? {
            Data::Goes(at) => TcpStream::connect(at).ok()?,
            Data::Listens(listener) => {
                listener.set_nonblocking(true).unwrap();
                let began = Instant::now();
                loop {
                    match listener.accept() {
                        Ok((stream, _)) => break stream,
                        Err(_) if began.elapsed() < STEP && !self.over.load(Ordering::Acquire) => std::thread::sleep(Duration::from_millis(1)),
                        Err(_) => return None,
                    }
                }
            }
        };
        stream.set_nonblocking(false).unwrap();
        stream.set_read_timeout(Some(STEP)).unwrap();
        if self.protects { self.secured(stream).ok() } else { Some(Wire::Plain(stream)) }
    }

    /// Sends bytes over a data connection. False: the server is gone.
    fn send(&mut self, bytes: &[u8]) -> bool {
        self.say("150 here it comes");
        let Some(mut wire) = self.data() else {
            self.say("425 no connection");
            return true;
        };
        let most = self.does.dies_at.unwrap_or(usize::MAX).min(bytes.len());
        let mut sent = Ok(());
        for piece in bytes[..most].chunks(16 * 1024) {
            sent = sent.and_then(|()| wire.write(piece));
        }
        if most < bytes.len() {
            let _ = wire.socket().shutdown(Shutdown::Both);
            return false;
        }
        wire.close(!self.does.unmarked);
        self.say(if sent.is_ok() { "226 all of it" } else { "426 the connection was closed" });
        true
    }

    fn path(&self, said: &str) -> String {
        let said = if said.starts_with('/') { said.to_string() } else { format!("{}/{said}", self.cwd) };
        let parts: Vec<&str> = said.split('/').filter(|part| !part.is_empty()).collect();
        format!("/{}", parts.join("/"))
    }

    fn listing(&self, folder: &str, exact: bool, all: bool) -> Vec<u8> {
        let mut out = Vec::new();
        let base = if folder == "/" { String::new() } else { folder.to_string() };
        for (path, node) in self.files.lock().unwrap().iter() {
            if !all && self.does.hides && path.contains("/.") {
                continue;
            }
            let Some(name) = path.strip_prefix(&base).and_then(|rest| rest.strip_prefix('/')).filter(|name| !name.is_empty() && !name.contains('/')) else { continue };
            let row = if exact {
                facts(node, name, self.modes())
            } else if self.does.dos {
                let size = if node.folder { "      <DIR>         ".to_string() } else { format!("{:>20}", node.data.len()) };
                format!("01-02-26  03:04PM {size} {name}")
            } else {
                let others = if node.mode & 0o044 == 0 { "------" } else { "r--r--" };
                format!("{}rw-{others}   1 owner    group    {:>10} Jan  2  2026 {name}", if node.folder { 'd' } else { '-' }, node.data.len())
            };
            out.extend_from_slice(row.as_bytes());
            out.extend_from_slice(b"\r\n");
        }
        for line in &self.does.more {
            out.extend_from_slice(line);
            out.extend_from_slice(b"\r\n");
        }
        out
    }

    /// Does it say the mode of an entry?
    fn modes(&self) -> bool {
        self.does.feat.iter().any(|said| said.contains("UNIX.mode"))
    }

    fn run(mut self, stream: TcpStream) {
        // (short, so that the end of the test is seen)
        stream.set_read_timeout(Some(Duration::from_millis(100))).unwrap();
        self.line = Some(Wire::Plain(stream));
        self.say("220 a server of a test");
        while let Some(line) = self.hear() {
            let line = String::from_utf8_lossy(&line).into_owned();
            self.seen.lock().unwrap().commands.push(line.clone());
            let (word, rest) = line.split_once(' ').unwrap_or((&line, ""));
            if word == self.does.silent {
                continue;
            }
            if word != "RNTO" {
                self.renames = None;
            }
            if let Some((_, said)) = self.does.answers.iter().find(|(about, _)| *about == word) {
                self.say(said);
                continue;
            }
            if !self.one(word, rest) {
                break;
            }
        }
        if let Some(line) = self.line.take() {
            line.close(true);
        }
    }

    /// One command. False: the server is gone.
    fn one(&mut self, word: &str, rest: &str) -> bool {
        let path = self.path(rest);
        let there = self.files.lock().unwrap().get(&path).cloned();
        let len = |node: &Node| self.does.claims.unwrap_or(node.data.len());
        let has = |name: &str| self.does.feat.iter().any(|said| said.split(' ').next() == Some(name));
        match word {
            "AUTH" if !self.does.tls || !self.does.auth => self.say("502 no such thing"),
            "AUTH" => {
                self.say("234 go on");
                let key = PrivateKeyDer::from_pem_slice(self.does.pem).unwrap();
                let certs = vec![CertificateDer::from_pem_slice(self.does.pem).unwrap()];
                let config = ServerConfig::builder_with_provider(Arc::new(ring())).with_safe_default_protocol_versions().unwrap();
                self.config = Some(Arc::new(config.with_no_client_auth().with_single_cert(certs, key).unwrap()));
                let Some(Wire::Plain(stream)) = self.line.take() else { return false };
                match self.secured(stream) {
                    Ok(wire) => self.line = Some(wire),
                    Err(_) => return false,
                }
            }
            "PBSZ" => self.say("200 fine"),
            "PROT" if !self.does.prot => self.say("534 not here"),
            "PROT" => {
                self.protects = true;
                self.say("200 fine");
            }
            "USER" => self.say("331 a password is needed"),
            "PASS" if rest == PASSWORD => self.say("230 welcome"),
            "PASS" if self.does.repeats => self.say(&format!("530 {rest} is wrong")),
            "PASS" => self.say("530 that is wrong"),
            "FEAT" if self.does.feat.is_empty() => self.say("500 what?"),
            "FEAT" => {
                let said: String = self.does.feat.iter().map(|name| format!(" {name}\r\n")).collect();
                self.say(&format!("211-this:\r\n{said}211 end"));
            }
            "OPTS" | "TYPE" | "NOOP" => self.say("200 fine"),
            "PWD" => {
                let cwd = self.cwd.replace('"', "\"\"");
                self.say(&format!("257 \"{cwd}\" is where you are"));
            }
            "CWD" if there.as_ref().is_some_and(|node| node.folder) => {
                self.cwd = path;
                self.say("250 there you are");
            }
            "CWD" => self.say("550 no such directory"),
            "SITE" if rest == "HELP" => self.say(if has("CHMOD") { "214 CHMOD" } else { "214 nothing" }),
            "SITE" => {
                let mut words = rest.splitn(3, ' ');
                let (what, mode, name) = (words.next(), words.next().unwrap_or(""), words.next().unwrap_or(""));
                let path = self.path(name);
                let files = self.files.clone();
                match (what, u32::from_str_radix(mode, 8), files.lock().unwrap().get_mut(&path)) {
                    (Some("CHMOD"), Ok(mode), Some(node)) => node.mode = mode,
                    _ => return self.no(),
                }
                self.say("200 fine");
            }
            "EPSV" if !self.does.epsv => self.say("500 what?"),
            "EPSV" | "PASV" => {
                let listener = TcpListener::bind("127.0.0.1:0").unwrap();
                let port = listener.local_addr().unwrap().port();
                self.data = Some(Data::Listens(listener));
                if word == "EPSV" {
                    self.say(&format!("229 here (|||{port}|)"));
                } else {
                    // an address where nobody is
                    self.say(&format!("227 here (192,0,2,9,{},{})", port >> 8, port & 255));
                }
            }
            "PORT" => {
                let n: Vec<u16> = rest.split(',').map(|n| n.parse().unwrap()).collect();
                self.data = Some(Data::Goes(format!("{}.{}.{}.{}:{}", n[0], n[1], n[2], n[3], n[4] << 8 | n[5])));
                self.say("200 fine");
            }
            "MLSD" if !there.as_ref().is_some_and(|node| node.folder) => self.say("550 no such directory"),
            "MLSD" => return self.send(&self.listing(&path, true, true)),
            "LIST" if rest == "-a" && self.does.plain => return self.send(b""),
            "LIST" => return self.send(&self.listing(&self.cwd, false, rest == "-a")),
            "MLST" => match there {
                Some(node) => {
                    let said = facts(&node, &path, self.modes()).replace(&format!("size={};", node.data.len()), &format!("size={};", len(&node)));
                    self.say(&format!("250-this:\r\n {said}\r\n250 end"));
                }
                None => return self.no(),
            },
            "SIZE" if !self.does.size => self.say("500 what?"),
            "SIZE" => match there {
                Some(node) if !node.folder => self.say(&format!("213 {}", len(&node))),
                _ => return self.no(),
            },
            "MDTM" => match there {
                Some(node) => self.say(&format!("213 {}", node.time)),
                None => return self.no(),
            },
            "MFMT" => {
                let (time, name) = rest.split_once(' ').unwrap();
                let path = self.path(name);
                if let Some(node) = self.files.lock().unwrap().get_mut(&path) {
                    node.time = time.into();
                }
                self.say(&format!("213 Modify={time}; {name}"));
            }
            "REST" if !has("REST") => self.say("502 no such thing"),
            "REST" => {
                self.rest = rest.parse().unwrap();
                self.say("350 go on");
            }
            "RETR" => {
                let from = std::mem::take(&mut self.rest);
                match there {
                    Some(node) if !node.folder => return self.send(&node.data[from.min(node.data.len())..]),
                    _ => return self.no(),
                }
            }
            "STOR" => {
                let path = if self.does.strays && there.is_some() { format!("{path}.1") } else { path };
                self.say("150 go on");
                let Some(mut wire) = self.data() else {
                    self.say("425 no connection");
                    return true;
                };
                let mut buf = vec![0u8; 16 * 1024];
                // (a file that is there keeps its rights)
                let mode = there.map_or(0o644, |node| node.mode);
                self.files.lock().unwrap().insert(path.clone(), Node { mode, ..node(b"") });
                let mut got = 0;
                while let Ok(n) = wire.read(&mut buf) {
                    if n == 0 {
                        break;
                    }
                    got += n;
                    self.files.lock().unwrap().get_mut(&path).unwrap().data.extend_from_slice(&buf[..n]);
                    if self.does.dies_at.is_some_and(|most| got >= most) {
                        let _ = wire.socket().shutdown(Shutdown::Both);
                        return false;
                    }
                }
                let began = Instant::now();
                while self.does.drips && began.elapsed() < PATIENCE && !self.over.load(Ordering::Acquire) && wire.socket().write_all(b"x").is_ok() {
                    self.seen.lock().unwrap().drops += 1;
                    std::thread::sleep(Duration::from_millis(200));
                }
                wire.close(true);
                if self.does.room.is_some_and(|most| got > most) {
                    self.files.lock().unwrap().remove(&path);
                    self.say("552 no room for it");
                    return true;
                }
                self.say("226 I have it");
            }
            "RNFR" if there.is_some() || self.does.trusts => {
                self.renames = Some(path);
                self.say("350 go on");
            }
            "RNTO" if there.is_some() && !self.does.over => self.say("553 it is there"),
            "RNTO" => {
                let Some(from) = self.renames.take() else { return self.no() };
                {
                    let mut files = self.files.lock().unwrap();
                    let Some(moved) = files.remove(&from) else {
                        drop(files);
                        return self.no();
                    };
                    files.insert(path, moved);
                }
                self.say("250 fine");
            }
            "DELE" if there.as_ref().is_some_and(|node| !node.folder) => {
                self.files.lock().unwrap().remove(&path);
                self.say("250 gone");
            }
            "MKD" if there.is_none() => {
                self.files.lock().unwrap().insert(path.clone(), Node { folder: true, ..node(b"") });
                self.say(&format!("257 \"{path}\" is there"));
            }
            "RMD" if there.as_ref().is_some_and(|node| node.folder) && !self.files.lock().unwrap().keys().any(|other| other.starts_with(&format!("{path}/"))) => {
                self.files.lock().unwrap().remove(&path);
                self.say("250 gone");
            }
            "QUIT" => {
                self.say("221 bye");
                return false;
            }
            "RNFR" | "DELE" | "MKD" | "RMD" => return self.no(),
            _ => self.say("502 no such thing"),
        }
        true
    }

    fn no(&mut self) -> bool {
        self.say("550 it did not work");
        true
    }
}

#[allow(deprecated)]
fn ring() -> rustls::crypto::CryptoProvider {
    rustls::crypto::ring::default_provider()
}

fn facts(node: &Node, name: &str, modes: bool) -> String {
    let kind = if node.folder { "dir" } else { "file" };
    let mode = if modes { format!("UNIX.mode={:04o};", node.mode) } else { String::new() };
    format!("type={kind};size={};modify={};{mode} {name}", node.data.len(), node.time)
}

// ---------------------------------------------------------------------------
// what the tests share
// ---------------------------------------------------------------------------

fn at(text: &str) -> Location {
    Location::parse(&text.into()).expect("a location")
}

fn loc(path: &str) -> Location {
    at(&format!("ftp:box/home/{path}"))
}

fn secret(word: &str) -> Secret {
    Secret::new(word.as_bytes())
}

fn open(options: &Options) -> (Engine, Result<Opened, Error>) {
    let engine = Engine::new();
    let opened = engine.sftp.open_ftp(&"box".into(), options);
    (engine, opened)
}

fn connected(server: &Server) -> Engine {
    let (engine, opened) = open(&server.options());
    opened.unwrap_or_else(|e| panic!("the session opens: {e}"));
    engine
}

fn on(engine: &Engine, path: &str) -> (Arc<dyn Provider>, Text) {
    engine.shared().resolve(&loc(path)).expect("a provider")
}

fn code(e: &Error) -> &str {
    e.code.as_str()
}

fn listed(engine: &Engine, path: &str) -> Vec<(String, u32, Option<u64>)> {
    let (provider, path) = on(engine, path);
    let mut out = Vec::new();
    let sink = &mut |entry: connav_core::provider::Entry| {
        out.push((entry.name.to_string_lossy(), entry.flags, entry.stat.and_then(|s| s.size)));
        Ok(())
    };
    provider.list(&path, &Control::new(), sink).expect("a listing");
    out.sort();
    out
}

fn all_of(mut reader: Box<dyn Reader>) -> Result<Vec<u8>, Error> {
    let (mut all, mut buf) = (Vec::new(), vec![0u8; 100_000]);
    loop {
        match reader.read_at(all.len() as u64, &mut buf)? {
            0 => return Ok(all),
            n => all.extend_from_slice(&buf[..n]),
        }
    }
}

fn read(engine: &Engine, path: &str) -> Result<Vec<u8>, Error> {
    let (provider, path) = on(engine, path);
    all_of(provider.open_read(&path, &Control::new())?)
}

fn bytes(n: usize) -> Vec<u8> {
    (0..n).map(|i| (i * 7 + i / 251) as u8).collect()
}

fn job(engine: &Engine, kind: Kind, sources: &[Location], destination: Option<&Location>, options: &[(&str, Value)]) -> (Summary, Vec<LogLine>) {
    let pairs: Vec<(String, Value)> = options.iter().map(|(key, value)| (key.to_string(), value.clone())).collect();
    let spec = Spec::new(kind, sources.to_vec(), destination.cloned(), connav_core::ops::Options::parse(&pairs).expect("the options"));
    let id = engine.jobs.submit(spec).expect("the job is taken");
    let began = Instant::now();
    loop {
        let _ = engine.poll();
        let summary = engine.jobs.get(id).expect("the job");
        if let Some(question) = &summary.question {
            panic!("the job asks {} {} about {}", question.kind, question.code, question.path.to_string_lossy());
        }
        if summary.state.ended() {
            return (summary, engine.jobs.log(id, 0, 1000).unwrap_or_default());
        }
        assert!(began.elapsed() < PATIENCE, "the job does not end");
        std::thread::sleep(Duration::from_millis(2));
    }
}

fn lines(done: &(Summary, Vec<LogLine>)) -> Vec<String> {
    done.1.iter().map(|l| format!("{} {} {:?}", l.code, l.path.to_string_lossy(), l.detail)).collect()
}

fn fine(done: &(Summary, Vec<LogLine>)) {
    assert_eq!((done.0.state, done.0.counters.errors, done.0.counters.skipped), (State::Done, 0, 0), "{:?} {:?}", lines(done), done.0.error);
}

/// A folder of this machine for one test.
struct Side(PathBuf);

impl Side {
    fn new() -> Side {
        static N: AtomicUsize = AtomicUsize::new(0);
        let top = std::env::temp_dir().join(format!("connav-ftp-{}-{}", std::process::id(), N.fetch_add(1, Ordering::Relaxed)));
        fs::create_dir_all(&top).unwrap();
        let top = fs::canonicalize(&top).unwrap();
        Side(top.to_str().and_then(|s| s.strip_prefix(r"\\?\")).map(PathBuf::from).unwrap_or(top))
    }

    fn loc(&self, name: &str) -> Location {
        Location::local(&Text::from_os(self.0.join(name).as_os_str())).unwrap()
    }
}

impl Drop for Side {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// Is it `<name>~<16 hex>.connav-part`?
fn is_part(file: &str, name: &str) -> bool {
    let random = file.strip_prefix(name).and_then(|rest| rest.strip_prefix('~')).and_then(|rest| rest.strip_suffix(".connav-part"));
    random.is_some_and(|hex| hex.len() == 16 && hex.bytes().all(|b| b.is_ascii_hexdigit()))
}

// ---------------------------------------------------------------------------
// the tests
// ---------------------------------------------------------------------------

#[test]
fn a_session_lists_and_copies_each_way() {
    for does in [Does::default(), old(), Does { dos: true, ..old() }, Does { tls: true, ..Does::default() }, Does { tls: true, ..old() }] {
        let (exact, dos, tls) = (!does.feat.is_empty(), does.dos, does.tls);
        let server = Server::new(does);
        let engine = connected(&server);
        let state = engine.sftp.state(&"box".into()).unwrap();
        assert_eq!(state.phase, "connected");
        assert_eq!(state.opened.unwrap().home, at("ftp:box/home").to_text());
        assert_eq!(listed(&engine, ""), [("a.txt".into(), 0, Some(16)), ("sub".into(), DIR, if exact || !dos { Some(0) } else { None })]);
        assert_eq!(read(&engine, "a.txt").unwrap(), b"from the server\n");
        // up, down, and a folder with what is in it
        let side = Side::new();
        let big = bytes(700_000);
        fs::write(side.0.join("big.bin"), &big).unwrap();
        fine(&job(&engine, Kind::Copy, &[side.loc("big.bin")], Some(&loc("")), &[]));
        assert_eq!(server.data("/home/big.bin").unwrap(), big);
        fs::create_dir(side.0.join("back")).unwrap();
        fine(&job(&engine, Kind::Copy, &[loc("big.bin"), loc("sub")], Some(&side.loc("back")), &[]));
        assert_eq!(fs::read(side.0.join("back/big.bin")).unwrap(), big);
        assert_eq!(fs::read(side.0.join("back/sub/inner.txt")).unwrap(), b"inside\n");
        // from the site to itself, over one connection
        fine(&job(&engine, Kind::Copy, &[loc("big.bin")], Some(&loc("sub")), &[]));
        assert_eq!(server.data("/home/sub/big.bin").unwrap(), big);
        assert_eq!(server.names("/home"), ["a.txt", "big.bin", "sub"], "no part file stays");
        fine(&job(&engine, Kind::Delete, &[loc("sub")], None, &[("trash", Value::Bool(false))]));
        assert_eq!(server.names("/home"), ["a.txt", "big.bin"]);
        assert_eq!(server.seen.lock().unwrap().connections, 1);
        let clear = server.clear();
        if tls {
            assert_eq!(clear, "AUTH TLS\r\n");
        } else {
            assert!(clear.contains("PASS"));
        }
        assert!(engine.sftp.close(&"box".into()));
        assert_eq!(code(&engine.stat(&loc("a.txt"), false, &Allowed::none()).unwrap_err()), "not-connected");
    }
}

/// A synchronise with the server on the right: what is there only goes, and a
/// file that is another one by the run stays.
#[test]
fn a_mirror_to_a_server() {
    let server = Server::new(Does::default());
    let engine = connected(&server);
    let side = Side::new();
    fs::create_dir(side.0.join("l")).unwrap();
    fs::write(side.0.join("l/a.txt"), b"from this machine").unwrap();
    let mirror = |verify: bool, between: &dyn Fn()| servers::mirror(&engine, [&side.loc("l"), &loc("")], &[("verify", Value::Bool(verify))], between);
    let done = mirror(false, &|| {});
    done.fine();
    assert_eq!(done.steps, ["delete sub", "replace a.txt"]);
    assert_eq!((server.names("/home"), server.data("/home/a.txt")), (vec!["a.txt".to_string()], Some(b"from this machine".to_vec())));
    // with the sums: what goes and what is replaced is read again
    fs::write(side.0.join("l/a.txt"), b"another text of this machine").unwrap();
    server.put("/home/gone", b"gone");
    let done = mirror(true, &|| {});
    done.fine();
    assert_eq!((done.steps, server.names("/home")), (vec!["delete gone".to_string(), "replace a.txt".into()], vec!["a.txt".to_string()]));
    assert_eq!(server.data("/home/a.txt").unwrap(), b"another text of this machine");
    // (the stand-in has one time for every file: the size alone would not tell)
    fs::write(side.0.join("l/a.txt"), b"a third text").unwrap();
    server.put("/home/late", b"late");
    let done = mirror(true, &|| {
        server.put("/home/late", b"LATE");
        let mut files = server.files.lock().unwrap();
        files.get_mut("/home/a.txt").unwrap().data.make_ascii_uppercase();
    });
    assert_eq!(done.codes(), ["changed a.txt", "changed late"], "{:?}", done.lines());
    assert_eq!((server.data("/home/late").unwrap(), server.data("/home/a.txt").unwrap()), (b"LATE".to_vec(), b"ANOTHER TEXT OF THIS MACHINE".to_vec()));
    assert_eq!(server.names("/home"), ["a.txt", "late"]);
    let done = mirror(false, &|| server.put("/home/late", b"it is longer now"));
    assert_eq!((done.steps.clone(), done.codes()), (vec!["delete late".to_string(), "replace a.txt".into()], vec!["changed late".to_string()]), "{:?}", done.lines());
    assert_eq!(server.data("/home/late").unwrap(), b"it is longer now");
}

/// A folder further up is another entry by now: nothing below it goes.
#[test]
fn a_folder_on_the_way_that_is_none_any_more() {
    for does in [Does::default(), old(), Does { dos: true, ..old() }] {
        let server = Server::new(does);
        let engine = connected(&server);
        for folder in ["bag", "bag/a", "bag/a/b"] {
            server.files.lock().unwrap().insert(format!("/home/{folder}"), Node { folder: true, ..node(b"") });
        }
        server.put("/home/bag/a/b/f", b"f");
        server.put("/home/bag/a/b/g", b"g");
        let renamed = |from: &str, to: &str| {
            let mut files = server.files.lock().unwrap();
            let below: Vec<String> = files.keys().filter(|path| *path == from || path.starts_with(&format!("{from}/"))).cloned().collect();
            for path in below {
                let node = files.remove(&path).unwrap();
                files.insert(format!("{to}{}", &path[from.len()..]), node);
            }
        };
        servers::on_the_way(&engine, &loc("bag"), &|out| {
            if out {
                renamed("/home/bag/a", "/home/bag/aside");
                server.put("/home/bag/a", b"a file");
            } else {
                server.files.lock().unwrap().remove("/home/bag/a");
                renamed("/home/bag/aside", "/home/bag/a");
            }
        });
    }
}

/// A file is replaced in a folder below the picked one: the session is free for the
/// look at that folder when the file is there. One of the size of the source and of
/// no exact time stays (it could be the source, by a mount of the server).
#[test]
fn a_move_replaces_a_file_further_down() {
    for does in [Does::default(), old()] {
        let server = Server::new(does);
        let engine = connected(&server);
        for folder in ["bag", "bag/sub"] {
            server.files.lock().unwrap().insert(format!("/home/{folder}"), Node { folder: true, ..node(b"") });
        }
        server.put("/home/bag/sub/f", b"old");
        server.put("/home/bag/sub/g", b"alike");
        let side = Side::new();
        fs::create_dir_all(side.0.join("bag/sub")).unwrap();
        for (name, text) in [("f", "the new one"), ("g", "ALIKE")] {
            let path = side.0.join("bag/sub").join(name);
            fs::write(&path, text).unwrap();
            // (a whole minute says nothing: the size alone decides)
            let time = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_020);
            fs::OpenOptions::new().write(true).open(path).unwrap().set_modified(time).unwrap();
        }
        let done = job(&engine, Kind::Move, &[side.loc("bag")], Some(&loc("")), &[("exists", Value::from("overwrite"))]);
        // (a server that sets no times has a note about that)
        let codes: Vec<&str> = done.1.iter().map(|l| l.code.as_str()).filter(|code| *code != "attrs").collect();
        assert_eq!((codes, done.0.counters.errors), (vec!["same-file"], 0), "{:?}", done.1);
        assert_eq!([server.data("/home/bag/sub/f").unwrap(), server.data("/home/bag/sub/g").unwrap()], [b"the new one".to_vec(), b"alike".to_vec()]);
        assert_eq!(servers::tree(&side.0.join("bag")), ["sub/", "sub/g: ALIKE"]);
    }
}

/// The server refuses the last bytes: what the new file is to replace stays, and the
/// log has the word of the server.
#[test]
fn a_server_without_room_for_the_last_bytes() {
    for does in [Does { room: Some(20), ..Does::default() }, Does { room: Some(20), ..old() }] {
        let server = Server::new(does);
        let engine = connected(&server);
        for folder in ["bag", "bag/x"] {
            server.files.lock().unwrap().insert(format!("/home/{folder}"), Node { folder: true, ..node(b"") });
        }
        server.put("/home/bag/x/in", b"in the folder");
        server.put("/home/f", b"old");
        let side = Side::new();
        fs::write(side.0.join("f"), "longer than the server has room for").unwrap();
        let done = job(&engine, Kind::Move, &[side.loc("f")], Some(&loc("")), &[("exists", Value::from("overwrite")), ("errors", Value::from("skip"))]);
        assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["no-space"], "{:?}", lines(&done));
        assert_eq!((server.data("/home/f").unwrap(), side.0.join("f").exists()), (b"old".to_vec(), true));
        if server.does.lock().unwrap().feat.is_empty() {
            // (a synchronise deletes no file of a server that lists no exact times)
            continue;
        }
        servers::a_folder_stays(&engine, &side.0, &loc("bag"), "no-space", &|| {
            server.files.lock().unwrap().iter().map(|(path, node)| format!("{path}: {}", node.data.len())).collect()
        });
    }
}

/// Two sessions onto one folder, which no server tells: nothing that is moved onto
/// itself goes, in either order of the two.
#[test]
fn two_sessions_of_one_server() {
    for does in [Does::default(), old(), Does { over: false, ..Does::default() }] {
        let server = Server::new(does);
        let engine = connected(&server);
        engine.sftp.open_ftp(&"twin".into(), &server.options()).expect("the other session opens");
        for folder in ["bag", "bag/sub", "bag/sub/deep", "bag/empty"] {
            server.files.lock().unwrap().insert(format!("/home/{folder}"), Node { folder: true, ..node(b"") });
        }
        for (name, text) in [("f", "the only one"), ("g", "another"), ("sub/in", "in"), ("sub/deep/in", "deep")] {
            server.put(&format!("/home/bag/{name}"), text.as_bytes());
        }
        let look = || {
            let files = server.files.lock().unwrap();
            let below = files.iter().filter_map(|(path, node)| Some((path.strip_prefix("/home/bag/")?, node)));
            below.map(|(name, node)| if node.folder { format!("{name}/") } else { format!("{name}: {}", String::from_utf8_lossy(&node.data)) }).collect()
        };
        servers::onto_itself(&engine, [&loc("bag"), &at("ftp:twin/home/bag")], &["overwrite"], &look);
        assert!(engine.sftp.close(&"twin".into()));
    }
}

#[test]
fn a_target_that_is_there() {
    for does in [Does::default(), Does { over: false, ..Does::default() }] {
        let server = Server::new(does);
        let engine = connected(&server);
        let (provider, path) = on(&engine, "a.txt");
        let options = WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() };
        let refused = provider.open_write(&path, &options, &Control::new()).err().expect("it is there");
        assert_eq!(code(&refused), "exists");
        // one that comes while the file is on its way
        let (provider, path) = on(&engine, "new.txt");
        let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
        writer.write(b"mine").unwrap();
        server.put("/home/new.txt", b"of somebody else");
        assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), "exists");
        assert_eq!(server.data("/home/new.txt").unwrap(), b"of somebody else");
        // and one that is replaced
        let (provider, path) = on(&engine, "a.txt");
        let options = WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() };
        let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
        writer.write(b"other").unwrap();
        writer.commit(&Attrs::default()).unwrap();
        assert_eq!(server.data("/home/a.txt").unwrap(), b"other");
        assert_eq!(server.names("/home"), ["a.txt", "new.txt", "sub"]);
        assert_eq!(code(&provider.rename(&on(&engine, "new.txt").1, &path, false, &Control::new()).unwrap_err()), "exists");
    }
}

#[test]
fn a_viewer_reads_parts() {
    let big = bytes(3_000_000);
    for (does, parts) in [(Does::default(), true), (Does { tls: true, ..Does::default() }, true), (old(), false)] {
        let server = Server::new(does);
        server.put("/home/big.bin", &big);
        let engine = connected(&server);
        let (provider, path) = on(&engine, "big.bin");
        let mut view = provider.open_view(&path, &Control::new()).unwrap();
        let mut buf = vec![0u8; 1000];
        for from in [2_000_000usize, 5, 2_999_500] {
            let n = view.read_at(from as u64, &mut buf).unwrap();
            assert_eq!(n, 1000.min(big.len() - from));
            assert_eq!(buf[..n], big[from..from + n]);
        }
        assert_eq!(server.count("REST 2000000"), usize::from(parts));
        // without REST the file came once, as a whole
        assert_eq!(server.count("RETR") == 1, !parts);
        assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "connected");
        assert_eq!(listed(&engine, "").len(), 3);
    }
}

fn create() -> WriteOptions {
    WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() }
}

#[test]
fn a_server_that_goes_on_sending_after_an_upload() {
    let server = Server::new(Does { tls: true, drips: true, ..Does::default() });
    let engine = connected(&server);
    let (provider, path) = on(&engine, "up.bin");
    // the closing has a limit
    let mut writer = provider.open_write(&path, &create(), &Control::new()).unwrap();
    writer.write(b"mine").unwrap();
    let began = Instant::now();
    writer.commit(&Attrs::default()).unwrap();
    assert!(began.elapsed() < PATIENCE / 2, "{:?}", began.elapsed());
    assert_eq!(server.data("/home/up.bin").unwrap(), b"mine");
    // and a cancel does not wait for it
    let (provider, path) = on(&engine, "more.bin");
    let ctl = Control::new();
    let mut writer = provider.open_write(&path, &create(), &ctl).unwrap();
    writer.write(b"mine").unwrap();
    let before = server.seen.lock().unwrap().drops;
    let (seen, stop) = (server.seen.clone(), ctl.clone());
    let later = std::thread::spawn(move || {
        let began = Instant::now();
        while seen.lock().unwrap().drops == before && began.elapsed() < PATIENCE {
            std::thread::sleep(Duration::from_millis(5));
        }
        stop.cancel();
        Instant::now()
    });
    assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), "cancelled");
    let took = later.join().unwrap().elapsed();
    assert!(took < Duration::from_secs(4), "{took:?}");
    assert!(server.data("/home/more.bin").is_none());
}

#[test]
fn more_bytes_than_the_file_has() {
    // a viewer of a server without `REST` fetches all of it first
    let server = Server::new(Does { feat: vec!["MLST type*;size*;modify*;"], claims: Some(1000), ..Does::default() });
    server.put("/home/big.bin", &bytes(2_000_000));
    let engine = connected(&server);
    let (provider, path) = on(&engine, "big.bin");
    let mut view = provider.open_view(&path, &Control::new()).unwrap();
    let e = view.read_at(0, &mut [0u8; 100]).unwrap_err();
    assert_eq!((code(&e), e.detail.as_deref()), ("changed", Some("more bytes came than the file has")));
}

#[test]
fn a_file_that_the_listing_hides() {
    let server = Server::new(Does { size: false, hides: true, ..old() });
    server.put("/home/.profile", b"of the user");
    let engine = connected(&server);
    assert_eq!(listed(&engine, "").len(), 2);
    let (provider, path) = on(&engine, ".profile");
    let mut writer = provider.open_write(&path, &create(), &Control::new()).unwrap();
    writer.write(b"mine").unwrap();
    assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), "exists");
    assert_eq!(code(&provider.rename(&on(&engine, "a.txt").1, &path, false, &Control::new()).unwrap_err()), "exists");
    assert_eq!(server.data("/home/.profile").unwrap(), b"of the user");
    assert_eq!(server.names("/home"), [".profile", "a.txt", "sub"]);
    let said = server.commands();
    // the rename that was asked about is dropped
    let asked: Vec<_> = said.windows(2).filter(|two| two[0] == "RNFR /home/.profile").map(|two| two[1].as_str()).collect();
    assert_eq!((asked, server.count("RNTO")), (vec!["NOOP", "NOOP"], 0));
    // a name that is free is taken
    provider.rename(&on(&engine, "a.txt").1, &on(&engine, ".new").1, false, &Control::new()).unwrap();
    assert!(server.data("/home/.new").is_some());
}

#[test]
fn a_server_that_would_rename_anything() {
    let server = Server::new(Does { trusts: true, ..old() });
    let engine = connected(&server);
    for name in ["one", "two"] {
        let (provider, path) = on(&engine, name);
        let mut writer = provider.open_write(&path, &create(), &Control::new()).unwrap();
        writer.write(b"mine").unwrap();
        writer.commit(&Attrs::default()).unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(server.data(&format!("/home/{name}")).unwrap(), b"mine");
    }
    let (provider, from) = on(&engine, "one");
    provider.rename(&from, &on(&engine, "three").1, false, &Control::new()).unwrap();
    assert_eq!(server.names("/home"), ["a.txt", "sub", "three", "two"]);
    // asked once in the session: the name, and one that nothing has
    let said = server.commands();
    let asked: Vec<_> = said.windows(2).filter(|two| two[0].starts_with("RNFR") && !two[1].starts_with("RNTO")).collect();
    assert_eq!(asked.len(), 2, "{asked:?}");
    assert_eq!(asked[0], ["RNFR /home/one", "NOOP"]);
    let random = asked[1][0].strip_prefix("RNFR /home/").unwrap();
    assert!(random.len() == 16 && random.bytes().all(|b| b.is_ascii_hexdigit()), "{random}");
    assert_eq!(asked[1][1], "NOOP");
    let notes = engine.sftp.state(&"box".into()).unwrap().notes;
    assert_eq!(notes.iter().filter(|note| note.contains("RNFR")).count(), 1, "{notes:?}");
    // what the look finds is still not replaced
    let (provider, path) = on(&engine, "a.txt");
    assert_eq!(code(&provider.rename(&on(&engine, "two").1, &path, false, &Control::new()).unwrap_err()), "exists");
}

#[test]
fn a_name_that_is_not_known_to_be_free() {
    for (said, wanted) in [("450 it did not work", "io"), ("550 the file is being used", "busy"), ("550 this is a directory", "is-a-directory"), ("550 file exists", "exists")] {
        let server = Server::new(Does { answers: vec![("RNFR", said)], ..Does::default() });
        let engine = connected(&server);
        let (provider, path) = on(&engine, "new");
        let mut writer = provider.open_write(&path, &create(), &Control::new()).unwrap();
        writer.write(b"mine").unwrap();
        assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), wanted, "{said}");
        // the part file was not to be renamed, and is gone
        assert_eq!((server.count("RNFR /home/new"), server.count("RNFR")), (1, 1), "{said}");
        assert_eq!(server.names("/home"), ["a.txt", "sub"]);
    }
}

/// The commands that store or set rights, from the number `from` on.
fn steps(server: &Server, from: usize) -> Vec<String> {
    let said = server.commands();
    said[from..].iter().map(|said| said.split(" /").next().unwrap()).filter(|said| said.starts_with("STOR") || said.starts_with("SITE")).map(String::from).collect()
}

#[test]
fn a_new_copy_of_a_file_for_its_owner() {
    for chmod in [true, false] {
        let server = Server::new(Does { feat: if chmod { vec!["CHMOD"] } else { Vec::new() }, ..old() });
        let engine = connected(&server);
        for (name, source, mode) in [("key", 0o600, 0o600), ("shared", 0o660, 0o640), ("open", 0o664, 0o644)] {
            let from = server.commands().len();
            let (provider, path) = on(&engine, name);
            let options = WriteOptions { unix_mode: Some(source), ..create() };
            let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
            writer.write(b"mine").unwrap();
            writer.commit(&Attrs::default()).unwrap();
            assert_eq!(server.data(&format!("/home/{name}")).unwrap(), b"mine");
            let closed = chmod && source != 0o664;
            let last = format!("SITE CHMOD {mode:o}");
            let wanted: &[&str] = if closed { &["STOR", "SITE CHMOD 600", "STOR", &last] } else { &["STOR"] };
            assert_eq!(steps(&server, from), wanted, "{name}");
            assert_eq!(server.files.lock().unwrap()[&format!("/home/{name}")].mode, if closed { mode } else { 0o644 });
        }
    }
}

#[test]
fn a_file_whose_old_rights_nobody_says() {
    let feat = vec!["CHMOD"];
    // (the server, the name, and the mode it says of the old file)
    let cases = [
        (Does { dos: true, feat: feat.clone(), ..old() }, "key", None),
        (Does { hides: true, plain: true, feat: feat.clone(), ..old() }, ".key", None),
        (Does { feat: vec!["MLST type*;size*;modify*;", "CHMOD"], plain: true, ..Does::default() }, "key", None),
        // `LIST -a` says it
        (Does { feat: vec!["MLST type*;size*;modify*;", "CHMOD"], ..Does::default() }, "key", Some(())),
        (Does { hides: true, feat, ..old() }, ".key", Some(())),
    ];
    for (n, (does, name, says)) in cases.into_iter().enumerate() {
        let server = Server::new(does);
        let file = format!("/home/{name}");
        for mode in [0o600, 0o644] {
            server.put(&file, b"old");
            server.files.lock().unwrap().get_mut(&file).unwrap().mode = mode;
            let engine = connected(&server);
            let side = Side::new();
            fs::write(side.0.join(name), b"new").unwrap();
            let from = server.commands().len();
            // (with the mode of the source kept, that one is the answer)
            let options = [("exists", Value::from("overwrite")), ("keep_mode", Value::Bool(false))];
            let done = job(&engine, Kind::Copy, &[side.loc(name)], Some(&loc("")), &options);
            fine(&done);
            assert_eq!(server.data(&file).unwrap(), b"new", "{n}");
            let wanted = if says.is_some() { mode } else { 0o600 };
            assert_eq!(server.files.lock().unwrap()[&file].mode, wanted, "{n}");
            let last = format!("SITE CHMOD {wanted:o}");
            let all: &[&str] = if wanted == 0o600 { &["STOR", "SITE CHMOD 600", "STOR", &last] } else { &["STOR", &last] };
            assert_eq!(steps(&server, from), all, "{n}");
            let told = done.1.iter().filter(|line| line.code == "owner-only").count();
            assert_eq!(told, usize::from(says.is_none()), "{n}: {:?}", lines(&done));
        }
    }
}

#[test]
fn an_upload_that_is_stored_under_another_name() {
    let exact = vec!["MLST type*;size*;modify*;UNIX.mode*;", "CHMOD"];
    let plain = vec!["CHMOD"];
    // (the server, the name, and does the new file come?)
    let cases = [
        (Does { feat: exact.clone(), strays: true, ..Does::default() }, "key", false),
        (Does { feat: plain.clone(), strays: true, ..old() }, "key", false),
        // nobody can say how long the part file is
        (Does { feat: plain.clone(), hides: true, ..old() }, ".key", false),
        // the listing says it
        (Does { feat: exact, ..Does::default() }, "key", true),
        (Does { feat: plain, ..old() }, "key", true),
    ];
    for (n, (does, name, comes)) in cases.into_iter().enumerate() {
        let server = Server::new(Does { size: false, ..does });
        let file = format!("/home/{name}");
        server.put(&file, b"old");
        let engine = connected(&server);
        let (provider, path) = on(&engine, name);
        let options = WriteOptions { mode: WriteMode::Replace, attrs: Attrs { mode: Some(0o600), ..Attrs::default() }, ..WriteOptions::default() };
        let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
        writer.write(b"new").unwrap();
        let done = writer.commit(&Attrs::default());
        assert_eq!(server.data(&file).unwrap(), if comes { b"new" } else { b"old" }, "{n}");
        match done {
            Ok(()) => assert!(comes, "{n}"),
            Err(e) => assert!(!comes && code(&e) == "io", "{n}: {e}"),
        }
        assert!(!server.names("/home").iter().any(|name| name.ends_with(".connav-part")), "{n}");
        assert_eq!(server.count("RNTO"), usize::from(comes), "{n}");
    }
}

#[test]
fn a_file_for_its_owner_is_closed_before_it_is_filled() {
    let server = Server::new(Does { feat: vec!["MLST type*;size*;modify*;UNIX.mode*;", "CHMOD"], ..Does::default() });
    server.put("/home/key", b"old");
    server.files.lock().unwrap().get_mut("/home/key").unwrap().mode = 0o600;
    let engine = connected(&server);
    for (name, stores) in [("key", 2), ("a.txt", 1)] {
        let before = server.commands().len();
        let (provider, path) = on(&engine, name);
        let options = WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() };
        let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
        writer.write(b"new").unwrap();
        writer.commit(&Attrs::default()).unwrap();
        let said = server.commands();
        let steps: Vec<&str> = said[before..].iter().map(|said| said.split(" /").next().unwrap()).filter(|said| said.starts_with("ST") || said.starts_with("SITE")).collect();
        let wanted = ["STOR", "SITE CHMOD 600", "STOR", "SITE CHMOD 600"];
        assert_eq!(steps, if stores == 2 { &wanted[..] } else { &["STOR", "SITE CHMOD 644"][..] });
        assert_eq!(server.data(&format!("/home/{name}")).unwrap(), b"new");
    }
    assert_eq!(server.files.lock().unwrap()["/home/key"].mode, 0o600);
}

#[test]
fn a_server_without_features() {
    for said in ["211 No features", "500 what?", "502 no such thing", "211-Features:\r\n211 end"] {
        let server = Server::new(Does { answers: vec![("FEAT", said)], ..Does::default() });
        let (engine, opened) = open(&server.options());
        let names: Vec<String> = opened.unwrap_or_else(|e| panic!("{said}: {e}")).extensions.into_iter().map(|(name, _)| name).collect();
        assert_eq!(names, ["connection"], "{said}");
        assert_eq!(listed(&engine, "").len(), 2);
        assert_eq!((server.count("MLSD"), server.count("LIST")), (0, 1));
    }
}

#[test]
fn an_answer_with_two_numbers_ends_the_session() {
    // the message of the folder has a line that looks like the end
    let server = Server::new(Does { answers: vec![("CWD", "250-\r\n550 files here\r\n250 done")], ..old() });
    let engine = connected(&server);
    let (provider, path) = on(&engine, "");
    let e = provider.list(&path, &Control::new(), &mut |_| Ok(())).unwrap_err();
    assert!(code(&e).ends_with("protocol"), "{e}");
    assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "closed");
    assert!(!server.commands().iter().any(|said| said.starts_with("LIST")));
    // one that is taken, with another number before it
    let server = Server::new(Does { answers: vec![("PWD", "550-no\r\n257 \"/home\" is it")], ..Does::default() });
    assert!(code(&open(&server.options()).1.unwrap_err()).ends_with("protocol"));
}

#[test]
fn a_server_that_refuses_every_listing() {
    for does in [Does { answers: vec![("CWD", "550 it did not work")], ..old() }, Does { answers: vec![("MLSD", "550 it did not work"), ("MLST", "550 it did not work")], ..Does::default() }] {
        let server = Server::new(does);
        let engine = connected(&server);
        let before = server.commands().len();
        let (provider, path) = on(&engine, "a/b/c/d/e/f/g/h/i/j/k/l/m/n/o/p");
        let e = provider.list(&path, &Control::new(), &mut |_| Ok(())).unwrap_err();
        assert_eq!((code(&e), e.detail.as_deref()), ("io", Some("550 it did not work")));
        let sent = server.commands().split_off(before);
        assert!(sent.len() <= 8, "{sent:?}");
        assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "connected");
    }
}

#[test]
fn a_password_that_is_wrong_is_given_once() {
    for repeats in [false, true] {
        let server = Server::new(Does { repeats, ..Does::default() });
        let engine = Engine::new();
        let side = Side::new();
        engine.secrets.set_file(&Text::from_os(side.0.join("secrets.json").as_os_str())).unwrap();
        engine.secrets.create(&secret("a master word")).unwrap();
        let mut options = server.options();
        options.password = None;
        let item = options.item().unwrap();
        assert_eq!(item, format!("ftp-password:me@127.0.0.1:{}", server.port));
        engine.secrets.put(&item, &secret("an old word")).unwrap();
        let e = engine.sftp.open_ftp(&"box".into(), &options).unwrap_err();
        assert_eq!((code(&e), e.reason), ("sftp-password", Some("saved")));
        assert!(!format!("{e} {e:?} {options:?}").contains("old word"));
        assert_eq!((server.count("PASS"), server.seen.lock().unwrap().connections), (1, 1));
        assert!(engine.sftp.state(&"box".into()).is_none());
        // a typed one that is right takes its place
        (options.password, options.save) = (Some(secret(PASSWORD)), true);
        engine.sftp.open_ftp(&"box".into(), &options).unwrap();
        engine.sftp.close(&"box".into());
        (options.password, options.save) = (None, false);
        engine.sftp.open_ftp(&"box".into(), &options).unwrap();
        assert_eq!(server.count("PASS"), 3);
    }
}

#[test]
fn a_password_of_two_lines_is_not_sent() {
    let server = Server::new(Does::default());
    let mut options = server.options();
    options.password = Some(secret("one\r\nDELE a.txt"));
    let e = open(&options).1.unwrap_err();
    assert_eq!((code(&e), server.count("PASS"), server.count("DELE")), ("invalid-argument", 0, 0));
}

#[test]
fn a_server_that_goes_away() {
    // in a download, and in an upload
    let server = Server::new(Does { dies_at: Some(200_000), ..Does::default() });
    server.put("/home/big.bin", &bytes(2_000_000));
    let engine = connected(&server);
    let side = Side::new();
    let done = job(&engine, Kind::Copy, &[loc("big.bin")], Some(&side.loc("")), &[("errors", Value::Text("skip".into()))]);
    assert!(done.0.counters.errors > 0 || done.0.error.is_some(), "{:?}", lines(&done));
    assert!(!side.0.join("big.bin").exists());
    let state = engine.sftp.state(&"box".into()).unwrap();
    assert_eq!(state.phase, "closed");
    let engine = connected(&server);
    let (provider, path) = on(&engine, "up.bin");
    let options = WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() };
    let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
    let block = bytes(100_000);
    let failed = (0..400).find_map(|_| writer.write(&block).err()).expect("the server is gone");
    assert_ne!(code(&failed), "cancelled");
    writer.abort();
    let names = server.names("/home");
    assert!(names.iter().any(|name| is_part(name, "up.bin")) && !names.contains(&"up.bin".into()), "{names:?}");
    assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "closed");
    // nothing connects again by itself
    assert_eq!(code(&provider.stat(&path, false, &Control::new()).unwrap_err()), "not-connected");
    assert_eq!(server.seen.lock().unwrap().connections, 2);
}

#[test]
fn names_that_no_command_takes() {
    let odd = vec![b"type=file;size=3; two\rlines".to_vec(), b"type=file;size=3; ../up".to_vec(), b"type=dir; ..".to_vec(), b"what is this".to_vec(), b"type=OS.unix=slink:/etc; link".to_vec()];
    let server = Server::new(Does { more: odd, ..Does::default() });
    let engine = connected(&server);
    let rows = listed(&engine, "");
    let special: Vec<_> = rows.iter().filter(|row| row.1 & SPECIAL != 0).collect();
    assert_eq!((rows.len(), special.len()), (7, 4), "{rows:?}");
    assert!(special.iter().all(|row| row.0.chars().any(char::is_control) && !row.0.contains('/')), "{special:?}");
    assert!(rows.iter().any(|row| (row.0.as_str(), row.1) == ("link", LINK)));
    // nothing of them reaches the server, whatever is asked
    let before = server.commands().len();
    let (provider, folder) = on(&engine, "");
    let ctl = Control::new();
    for name in ["a\r\nDELE a.txt", "a\nb", "a\u{0}b", "a\u{7f}"] {
        let mut path = folder.clone();
        path.push_str("/");
        path.push_str(name);
        let options = WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() };
        let new = on(&engine, "fine").1;
        let codes = [
            provider.stat(&path, false, &ctl).err(),
            provider.open_read(&path, &ctl).err(),
            provider.open_write(&path, &options, &ctl).err(),
            provider.mkdir(&path, &ctl).err(),
            provider.remove(&path, &ctl).err(),
            provider.rename(&new, &path, false, &ctl).err(),
        ];
        assert!(codes.iter().all(|e| e.as_ref().is_some_and(|e| code(e) == "invalid-name")), "{name:?} {codes:?}");
    }
    assert_eq!(server.commands().len(), before);
    assert!(server.data("/home/a.txt").is_some());
}

/// Opens a session on a thread and answers its question for the certificate.
fn asked(server: &Server, options: &Options, answer: Option<&str>) -> (Engine, Result<Opened, Error>, Question, String) {
    let engine = Engine::new();
    let (opened, question, clear) = std::thread::scope(|scope| {
        let opening = scope.spawn(|| engine.sftp.open_ftp(&"box".into(), options));
        let began = Instant::now();
        let question = loop {
            if let Some(question) = engine.sftp.question(&"box".into(), 0, Duration::from_millis(100)) {
                break question;
            }
            assert!(began.elapsed() < PATIENCE && !opening.is_finished(), "no question came");
        };
        // what the server has by then
        let clear = format!("{} {:?}", server.clear(), server.commands());
        assert!(engine.sftp.answer(&"box".into(), question.id, answer.map(secret), false).unwrap());
        (opening.join().unwrap(), question, clear)
    });
    (engine, opened, question, clear)
}

#[test]
fn a_certificate_is_asked_about_and_pinned() {
    let server = Server::new(Does { tls: true, ..Does::default() });
    let mut options = server.options();
    options.pin = None;
    let (_engine, opened, question, before) = asked(&server, &options, None);
    assert_eq!(code(&opened.unwrap_err()), "cancelled");
    let told: Vec<&str> = question.text.split('\n').collect();
    let hex: String = pin_of(ONE).iter().map(|b| format!("{b:02x}")).collect();
    assert_eq!((question.kind, told[0], told[1], told[2]), ("certificate", hex.as_str(), "O=made up for a test, CN=certificate one", "O=made up for a test, CN=certificate one"));
    assert!(told.len() == 5 && told[3].len() == 10 && told[4] > told[3], "{told:?}");
    // the server knew no user by then
    assert_eq!(before, "AUTH TLS\r\n [\"AUTH TLS\"]");
    assert_eq!((server.count("USER"), server.count("PASS")), (0, 0));
    let (_engine, opened, _, _) = asked(&server, &options, Some("yes"));
    opened.unwrap();
    // the pinned one asks nothing; another one is refused, without a question
    options.pin = Some(pin_of(ONE));
    open(&options).1.unwrap();
    let passes = server.count("PASS");
    server.does.lock().unwrap().pem = TWO;
    let (engine, opened) = open(&options);
    let e = opened.unwrap_err();
    let other: String = pin_of(TWO).iter().map(|b| format!("{b:02x}")).collect();
    assert_eq!((code(&e), e.detail.as_deref()), ("ftp-certificate", Some(other.as_str())));
    assert!(engine.sftp.state(&"box".into()).is_none());
    assert_eq!(server.count("PASS"), passes);
}

#[test]
fn no_way_back_to_plain() {
    // no TLS at all, and a server that does not protect the data
    for (does, has) in [(Does { tls: true, auth: false, ..Does::default() }, "AUTH TLS"), (Does { tls: true, prot: false, ..Does::default() }, "PROT P")] {
        let server = Server::new(does);
        let e = open(&server.options()).1.unwrap_err();
        assert_eq!(code(&e), "unsupported", "{e}");
        assert!(e.detail.unwrap().contains(has));
        assert_eq!(server.clear(), "AUTH TLS\r\n");
        assert_eq!((server.count("USER"), server.count("PASS"), server.seen.lock().unwrap().connections), (0, 0, 1));
    }
    let server = Server::new(Does { tls: true, ..Does::default() });
    let mut options = server.options();
    options.tls = Tls::Implicit;
    assert_eq!(code(&open(&options).1.unwrap_err()), "unsupported");
    assert_eq!(server.seen.lock().unwrap().connections, 0);
}

#[test]
fn data_without_its_end_mark() {
    let server = Server::new(Does { tls: true, unmarked: true, ..Does::default() });
    let engine = connected(&server);
    // a file whose size is right is all there; a listing says nothing of its end
    assert_eq!(read(&engine, "a.txt").unwrap(), b"from the server\n");
    let (provider, path) = on(&engine, "");
    let e = provider.list(&path, &Control::new(), &mut |_| Ok(())).unwrap_err();
    assert!(e.detail.unwrap().contains("end mark"));
    assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "connected");
}

#[test]
fn the_address_in_an_answer_is_not_used() {
    // PASV names 192.0.2.9: the data come all the same, from the server itself
    let server = Server::new(old());
    let engine = connected(&server);
    assert_eq!(listed(&engine, "").len(), 2);
    assert_eq!(read(&engine, "a.txt").unwrap(), b"from the server\n");
    assert_eq!((server.count("EPSV"), server.count("PASV") > 1), (1, true), "{:?}", server.commands());
}

#[test]
fn the_server_connects_for_the_data() {
    for tls in [false, true] {
        let server = Server::new(Does { tls, ..Does::default() });
        let mut options = server.options();
        options.passive = false;
        let (engine, opened) = open(&options);
        opened.unwrap();
        assert_eq!(listed(&engine, "").len(), 2);
        assert_eq!(read(&engine, "a.txt").unwrap(), b"from the server\n");
        assert_eq!((server.count("PASV"), server.count("EPSV")), (0, 0));
        assert!(server.commands().iter().any(|said| said.starts_with("PORT 127,0,0,1,")));
    }
}

#[test]
fn a_cancel_always_ends() {
    // in a transfer the session goes on; while an answer is due it ends
    let server = Server::new(Does::default());
    server.put("/home/big.bin", &bytes(40_000_000));
    let engine = connected(&server);
    let (provider, path) = on(&engine, "big.bin");
    let ctl = Control::new();
    let mut reader = provider.open_read(&path, &ctl).unwrap();
    let mut buf = vec![0u8; 10_000];
    reader.read_at(0, &mut buf).unwrap();
    ctl.cancel();
    assert_eq!(code(&reader.read_at(10_000, &mut buf).unwrap_err()), "cancelled");
    drop(reader);
    assert_eq!(listed(&engine, "").len(), 3);
    let server = Server::new(Does { silent: "MLST", ..Does::default() });
    let engine = connected(&server);
    let (provider, path) = on(&engine, "a.txt");
    let ctl = Control::new();
    let stop = ctl.clone();
    let later = std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(100));
        stop.cancel();
    });
    let began = Instant::now();
    assert_eq!(code(&provider.stat(&path, false, &ctl).unwrap_err()), "cancelled");
    assert!(began.elapsed() < STEP, "it waited for the limit of the step");
    later.join().unwrap();
    assert_eq!(engine.sftp.state(&"box".into()).unwrap().phase, "closed");
}

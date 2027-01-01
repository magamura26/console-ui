//! The secret store: the passwords a user saved, encrypted under one master
//! password.
//!
//! One file holds them, `secrets.json` in ConNAV's state folder. Its path is
//! given once (`Store::set_file`); the folder is made and checked by
//! `apps/connav/core/state.py`, the file is read and written here.
//!
//! What is in the file (version 1), and nothing else:
//!
//! ```text
//! {
//!  "version": 1,
//!  "kdf": "argon2id",
//!  "memory_kib": 65536,
//!  "passes": 3,
//!  "lanes": 1,
//!  "salt": "<16 random bytes, hex>",
//!  "cipher": "chacha20-poly1305",
//!  "check": "<an item of 16 known bytes>",
//!  "items": {
//!   "<name>": "<nonce, 12 random bytes> <encrypted bytes> <tag, 16 bytes>, hex"
//!  }
//! }
//! ```
//!
//! * The key: 32 bytes that Argon2id (version 1.3) makes of the master
//!   password and the salt, with the parameters the file names. `COST` is what
//!   a new file gets; the file says them so that they can rise later. A file
//!   with less than `COST` is refused (no version wrote one), and so is one
//!   with more than `MOST`: the memory a file asks for has a bound.
//! * An item: ChaCha20-Poly1305 with a nonce of its own, new random bytes at
//!   every write. The associated data is `connav-secrets:1:item:` and the
//!   name, so an item that is moved to another name does not open. The check
//!   item has `connav-secrets:1:check`, which no name can make.
//! * A value is encrypted as two bytes of its length, the value, and zeros up
//!   to a multiple of 64 bytes: the file does not tell how long a password
//!   of up to 62 bytes is.
//! * A name: 1 to 128 printable ASCII characters without `"` and `\`, no blank
//!   at either end. Names are not secret: they stand in the file as they are.
//! * A value: 1 to 1023 bytes without NUL, carriage return and line feed.
//!
//! The file is read by this module's own reader, which takes this form and
//! nothing more of JSON: no escape in a text, no number but a small whole
//! one, no name twice, no name it does not know.
//!
//! States. `none`: there is no file. `locked`: there is one, and the key is
//! not in memory; a file that cannot be read as a store counts as locked too,
//! and `unlock` says what is wrong with it. `open`: the key is in memory.
//! `lock` wins over a call that is making a key at that moment: `unlock`,
//! `create` and `change` open the store only when no `lock` came in since
//! they began (`unlock` answers `secrets-locked` then; the other two have
//! written their file, and leave the store locked).
//!
//! What is kept in memory while the store is open: the key, and the head of
//! the file it belongs to (parameters, salt, check item). The master password
//! is never kept. No clear value is kept: `get` reads the file and decrypts
//! the one item, and the caller's copy wipes itself when it is dropped
//! (`Secret`). The key, the memory Argon2 worked in and every clear value are
//! wiped before their memory is given back (`zeroize`); what the crates put on
//! the stack while they compute is not.
//!
//! The file is the truth: every call reads it again. When another ConNAV has
//! changed the master password, or removed the file, the head no longer
//! matches: the store locks itself, and the call fails with `secrets-locked`.
//!
//! Writing goes through the engine's own writer for local files (`local.rs`,
//! "Writing"): a new file `secrets.json.connav-part` for its owner alone
//! (mode 0600; on Windows a list with the owner alone), written out to the
//! medium, then renamed over the old file in one step. A reader sees the old
//! file or the new one. Right before the rename the old file is read once
//! more: when it is not the one this call began with, nothing is replaced and
//! the error is `changed`. (Another program that writes between that look and
//! the rename loses its change; the two steps are not one.) Where the file
//! cannot be made for its owner alone (a file system without rights), nothing
//! is written: `rights-not-kept`. When the writer reports an error after the
//! rename (the folder could not be written out to the medium), the file is
//! read once more: when it holds what was written, the call has succeeded.
//!
//! What a write that was killed leaves behind is `secrets.json.connav-part`:
//! a whole store or half of one, under the master password of that moment.
//! Every write, `change` and `reset` remove it first when it is a plain file
//! (on Unix: of the user's own); a folder, a link or anything else at that
//! name is refused with an error that names it, and nothing is written. A
//! part file that another ConNAV is writing at that very moment goes too
//! where the system lets it (Unix): that write fails then, and its file is as
//! it was. `apps/connav/core/state.py` removes one that is an hour old, also
//! one with the writer's other form of the name, with its own leftovers: at
//! the first save of a state file in a run.
//!
//! `change` decrypts every item with the old key and encrypts it with a new
//! one (new salt, `COST`), all in memory, and replaces the file as above: an
//! error on the way leaves the old file as it was.
//!
//! No call hands a clear value out of the engine. `put` takes one in, and
//! that is the one direction; `get` is for this crate's own session code
//! (`pub(crate)`), so the binding cannot reach it.
//!
//! Errors (`Code`): `secrets-locked` (the store is not open), `secrets-wrong`
//! (the master password does not open the file), `exists` (`create` where a
//! file is), `not-found` (`unlock`, `change` or `put` where none is),
//! `corrupt` (the file is no store; the detail names the part, never its
//! content), `unsupported` (a store of a later version: the number is judged
//! where it stands, before anything else of the file is), `limit`,
//! `invalid-argument` (an empty master password, a name or a value that may
//! not be one), `changed`, and what the file system says. No error text, no
//! `Debug` output and no log line holds a master password, a key or a value.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::{Arc, Mutex};

use argon2::{Algorithm, Argon2, Block, Params, Version};
use chacha20poly1305::aead::{AeadInOut, KeyInit};
use chacha20poly1305::{ChaCha20Poly1305, Nonce, Tag};
use zeroize::Zeroizing;

use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::local::{LocalProvider, PART_SUFFIX};
use crate::location::Location;
use crate::provider::{open_dir_checked, Attrs, Control, Dir, Provider, Rights, WriteMode, WriteOptions, Writer, CHANGED};
use crate::text::Text;

/// The code of a call that needs the key while the store is not open.
pub const LOCKED: &str = "secrets-locked";
/// The code of a master password that does not open the file.
pub const WRONG: &str = "secrets-wrong";

/// Bytes a master password has at the most.
pub const MAX_MASTER: usize = 1024;
/// Bytes a value has at the most.
pub const MAX_VALUE: usize = 1023;
/// Bytes a name has at the most.
pub const MAX_NAME: usize = 128;
/// Items a store holds at the most.
pub const MAX_ITEMS: usize = 1024;
/// Bytes of a file that is read at the most.
const MAX_FILE: usize = 4 << 20;

const VERSION: u32 = 1;
const KDF: &str = "argon2id";
const CIPHER: &str = "chacha20-poly1305";
const KEY_LEN: usize = 32;
const SALT_LEN: usize = 16;
const NONCE_LEN: usize = 12;
const TAG_LEN: usize = 16;
/// A value is filled up to a multiple of this.
const PAD: usize = 64;
/// What the check item holds. It is not compared: that the item opens is the
/// check.
const CHECK: &[u8; 16] = b"connav-secrets-1";
const CHECK_DATA: &[u8] = b"connav-secrets:1:check";
const ITEM_DATA: &[u8] = b"connav-secrets:1:item:";

/// The parameters of Argon2id.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Cost {
    pub memory_kib: u32,
    pub passes: u32,
    pub lanes: u32,
}

/// What a new file gets, and the least a file may have.
pub const COST: Cost = Cost { memory_kib: 64 * 1024, passes: 3, lanes: 1 };
/// The most a file may ask for.
pub const MOST: Cost = Cost { memory_kib: 1024 * 1024, passes: 64, lanes: 16 };

/// `Store::state`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum State {
    None,
    Locked,
    Open,
}

impl State {
    pub fn as_str(self) -> &'static str {
        match self {
            State::None => "none",
            State::Locked => "locked",
            State::Open => "open",
        }
    }
}

/// Bytes that are secret: a master password, a clear value. They are wiped
/// when this is dropped. Nothing prints them, and outside this crate nothing
/// reads them.
pub struct Secret(Zeroizing<Vec<u8>>);

impl Secret {
    /// A copy of `bytes`. The caller's own copy is the caller's to wipe.
    pub fn new(bytes: &[u8]) -> Secret {
        let mut own = Zeroizing::new(Vec::with_capacity(bytes.len()));
        own.extend_from_slice(bytes);
        Secret(own)
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub(crate) fn bytes(&self) -> &[u8] {
        &self.0
    }
}

impl Clone for Secret {
    /// A copy that is wiped like this one.
    fn clone(&self) -> Secret {
        Secret::new(&self.0)
    }
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret(..)")
    }
}

/// What a token seals: nothing but these words.
const TOKEN_DATA: &[u8] = b"connav-askpass:1:token";

/// 32 random bytes that a program proves it was given (`askpass.rs`). The
/// proof is an empty item sealed with them: a token that is another one
/// fails where the cipher compares its tag, and that comparison takes the
/// same time for every wrong one. Nothing here compares secret bytes itself.
pub(crate) struct Token {
    key: Key,
    proof: Vec<u8>,
}

impl Token {
    pub(crate) fn new() -> Result<Token> {
        let mut key = Key(Zeroizing::new(vec![0u8; KEY_LEN]));
        random(&mut key.0)?;
        let proof = seal(&key, TOKEN_DATA, b"")?;
        Ok(Token { key, proof })
    }

    /// The token as the 64 digits a program is handed.
    pub(crate) fn hex(&self) -> String {
        hex(&self.key.0)
    }

    /// Is `given`, 64 digits, this token?
    pub(crate) fn is(&self, given: &[u8]) -> bool {
        let Some(bytes) = std::str::from_utf8(given).ok().and_then(unhex).filter(|bytes| bytes.len() == KEY_LEN) else { return false };
        unseal(&Key(Zeroizing::new(bytes)), TOKEN_DATA, &self.proof).is_some()
    }
}

/// The key of an open store. On the heap, so that a move copies no byte of it.
struct Key(Zeroizing<Vec<u8>>);

impl fmt::Debug for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Key(..)")
    }
}

/// The part of the file a key belongs to. Nothing of it is secret.
#[derive(Clone, PartialEq, Eq, Debug)]
struct Head {
    cost: Cost,
    salt: Vec<u8>,
    check: Vec<u8>,
}

/// The file. Nothing of it is secret.
#[derive(Clone, PartialEq, Eq, Debug)]
struct Doc {
    head: Head,
    /// By name: nonce, encrypted bytes, tag.
    items: BTreeMap<String, Vec<u8>>,
}

#[derive(Debug)]
struct Open {
    key: Key,
    head: Head,
}

#[derive(Debug, Default)]
struct Kept {
    file: Option<Text>,
    open: Option<Open>,
    /// How often `lock` was called: a call that makes a key opens the store
    /// only when this is what it was when the call began.
    locks: u64,
}

struct Shelf {
    /// One call that reads and writes the file at a time.
    turn: Mutex<()>,
    kept: Mutex<Kept>,
    /// What `create` and `change` write.
    cost: Cost,
    /// The least a file may have.
    floor: Cost,
}

/// The secret store of one engine (module text). A clone is the same store.
#[derive(Clone)]
pub struct Store(Arc<Shelf>);

impl Default for Store {
    fn default() -> Store {
        Store::with(COST, COST)
    }
}

impl fmt::Debug for Store {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let kept = lock(&self.0.kept);
        f.debug_struct("Store").field("file", &kept.file).field("open", &kept.open.is_some()).finish()
    }
}

/// `Engine::secrets`: the store of the engine. Dropping it locks the store,
/// so the key is wiped when the engine ends, whoever still holds a part of
/// the engine.
pub struct Secrets {
    store: Store,
}

impl Secrets {
    pub fn new(store: &Store) -> Secrets {
        Secrets { store: store.clone() }
    }
}

impl fmt::Debug for Secrets {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.store.fmt(f)
    }
}

impl std::ops::Deref for Secrets {
    type Target = Store;

    fn deref(&self) -> &Store {
        &self.store
    }
}

impl Drop for Secrets {
    fn drop(&mut self) {
        self.store.lock();
    }
}

fn invalid(what: &str) -> Error {
    Error::new(Code::InvalidArgument).with_detail(what)
}

fn corrupt(what: &str) -> Error {
    Error::new(Code::Corrupt).with_detail(format!("the secret store: {what}"))
}

fn locked(why: &str) -> Error {
    Error::new(Code::Other(LOCKED)).with_detail(why)
}

/// May `name` be the name of an item (module text)?
pub fn check_name(name: &str) -> Result<()> {
    let b = name.as_bytes();
    let plain = b.iter().all(|&c| (0x20..0x7f).contains(&c) && c != b'"' && c != b'\\');
    if b.is_empty() || b.len() > MAX_NAME || !plain || b[0] == b' ' || b[b.len() - 1] == b' ' {
        return Err(invalid("name: 1 to 128 printable ASCII characters without '\"' and '\\', no blank at either end"));
    }
    Ok(())
}

fn check_master(master: &Secret) -> Result<()> {
    if master.is_empty() {
        return Err(invalid("master password: it may not be empty"));
    }
    if master.len() > MAX_MASTER {
        return Err(invalid("master password: 1024 bytes at the most"));
    }
    Ok(())
}

fn check_value(value: &Secret) -> Result<()> {
    if value.is_empty() || value.len() > MAX_VALUE || value.bytes().iter().any(|&c| matches!(c, 0 | b'\r' | b'\n')) {
        return Err(invalid("value: 1 to 1023 bytes without NUL, carriage return and line feed"));
    }
    Ok(())
}

fn random(buf: &mut [u8]) -> Result<()> {
    getrandom::fill(buf).map_err(|_| Error::new(Code::Io).with_detail("the system gave no random bytes"))
}

/// Are the parameters of a file ones this version works with?
fn admit(cost: Cost, floor: Cost) -> Result<()> {
    if cost.memory_kib < floor.memory_kib || cost.passes < floor.passes || cost.lanes < floor.lanes {
        return Err(corrupt("parameters below what any version wrote"));
    }
    if cost.memory_kib > MOST.memory_kib || cost.passes > MOST.passes || cost.lanes > MOST.lanes {
        return Err(Error::new(Code::Limit).with_detail("the secret store: parameters above what this version works with"));
    }
    Ok(())
}

/// The key Argon2id makes of `master` and `salt`. Takes `cost.memory_kib` of
/// memory and, with `COST`, about a second.
fn derive(master: &Secret, salt: &[u8], cost: Cost) -> Result<Key> {
    let params = Params::new(cost.memory_kib, cost.passes, cost.lanes, Some(KEY_LEN)).map_err(|_| corrupt("the parameters"))?;
    // The crate's own buffer (`hash_password_into`) is given back as it is;
    // this one is wiped. What is left in it would give the key.
    let mut blocks: Zeroizing<Vec<Block>> = Zeroizing::new(Vec::new());
    blocks.try_reserve_exact(params.block_count()).map_err(|_| Error::new(Code::Limit).with_detail("no memory for the key"))?;
    blocks.resize(params.block_count(), Block::new());
    let mut key = Zeroizing::new(vec![0u8; KEY_LEN]);
    Argon2::new(Algorithm::Argon2id, Version::V0x13, params)
        .hash_password_into_with_memory(master.bytes(), salt, &mut key[..], &mut blocks[..])
        .map_err(|_| Error::new(Code::Internal).with_detail("the key could not be made"))?;
    Ok(Key(key))
}

/// `clear`, encrypted under `key` with `data` as the associated data: nonce,
/// encrypted bytes, tag.
fn seal(key: &Key, data: &[u8], clear: &[u8]) -> Result<Vec<u8>> {
    let failed = || Error::new(Code::Internal).with_detail("an item could not be encrypted");
    let mut nonce = [0u8; NONCE_LEN];
    random(&mut nonce)?;
    let mut out = Vec::with_capacity(NONCE_LEN + clear.len() + TAG_LEN);
    out.extend_from_slice(&nonce);
    out.extend_from_slice(clear);
    let cipher = ChaCha20Poly1305::new_from_slice(&key.0).map_err(|_| failed())?;
    let tag = cipher.encrypt_inout_detached(&Nonce::from(nonce), data, (&mut out[NONCE_LEN..]).into());
    match tag {
        Ok(tag) => {
            out.extend_from_slice(&tag);
            Ok(out)
        }
        Err(_) => {
            // (nothing of the clear bytes goes back to the allocator)
            drop(Zeroizing::new(out));
            Err(failed())
        }
    }
}

/// What `seal` encrypted. None: the key, the data or the bytes are not the
/// ones it was made with.
fn unseal(key: &Key, data: &[u8], sealed: &[u8]) -> Option<Zeroizing<Vec<u8>>> {
    if sealed.len() < NONCE_LEN + TAG_LEN {
        return None;
    }
    let (nonce, rest) = sealed.split_at(NONCE_LEN);
    let (body, tag) = rest.split_at(rest.len() - TAG_LEN);
    let nonce = Nonce::try_from(nonce).ok()?;
    let tag = Tag::try_from(tag).ok()?;
    let mut clear = Zeroizing::new(body.to_vec());
    let cipher = ChaCha20Poly1305::new_from_slice(&key.0).ok()?;
    cipher.decrypt_inout_detached(&nonce, data, (&mut clear[..]).into(), &tag).ok()?;
    Some(clear)
}

fn item_data(name: &str) -> Vec<u8> {
    [ITEM_DATA, name.as_bytes()].concat()
}

/// The bytes that are encrypted for a value (module text).
fn pack(value: &Secret) -> Zeroizing<Vec<u8>> {
    let len = 2 + value.len();
    let mut out = Zeroizing::new(Vec::with_capacity(len.div_ceil(PAD) * PAD));
    out.extend_from_slice(&(value.len() as u16).to_be_bytes());
    out.extend_from_slice(value.bytes());
    out.resize(len.div_ceil(PAD) * PAD, 0);
    out
}

fn unpack(packed: &[u8]) -> Result<Secret> {
    let len = match packed {
        [a, b, ..] => u16::from_be_bytes([*a, *b]) as usize,
        _ => return Err(corrupt("an item")),
    };
    packed.get(2..2 + len).map(Secret::new).ok_or_else(|| corrupt("an item"))
}

fn seal_item(key: &Key, name: &str, value: &Secret) -> Result<Vec<u8>> {
    seal(key, &item_data(name), &pack(value))
}

fn open_item(key: &Key, name: &str, sealed: &[u8]) -> Result<Secret> {
    // (the check item opened with this key: so it is the item that is wrong)
    let packed = unseal(key, &item_data(name), sealed).ok_or_else(|| corrupt("an item does not open under its name"))?;
    unpack(&packed)
}

fn wrong() -> Error {
    Error::new(Code::Other(WRONG)).with_detail("the master password does not open the secret store")
}

// ---------------------------------------------------------------------------
// the form of the file
// ---------------------------------------------------------------------------

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(DIGITS[(b >> 4) as usize] as char);
        out.push(DIGITS[(b & 15) as usize] as char);
    }
    out
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    let digit = |c: u8| match c {
        b'0'..=b'9' => Some(c - b'0'),
        b'a'..=b'f' => Some(c - b'a' + 10),
        _ => None,
    };
    let b = text.as_bytes();
    if b.len() % 2 != 0 {
        return None;
    }
    b.chunks(2).map(|pair| Some(digit(pair[0])? << 4 | digit(pair[1])?)).collect()
}

fn format(doc: &Doc) -> Vec<u8> {
    let head = &doc.head;
    let mut out = format!(
        "{{\n \"version\": {VERSION},\n \"kdf\": \"{KDF}\",\n \"memory_kib\": {},\n \"passes\": {},\n \"lanes\": {},\n \"salt\": \"{}\",\n \"cipher\": \"{CIPHER}\",\n \"check\": \"{}\",\n \"items\": {{",
        head.cost.memory_kib,
        head.cost.passes,
        head.cost.lanes,
        hex(&head.salt),
        hex(&head.check)
    );
    for (i, (name, sealed)) in doc.items.iter().enumerate() {
        out.push_str(if i == 0 { "\n" } else { ",\n" });
        out.push_str(&format!("  \"{name}\": \"{}\"", hex(sealed)));
    }
    out.push_str(if doc.items.is_empty() { "}\n}\n" } else { "\n }\n}\n" });
    out.into_bytes()
}

/// The reader of the file's form (module text).
struct Scan<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl<'a> Scan<'a> {
    fn blank(&mut self) {
        while matches!(self.bytes.get(self.at), Some(b' ' | b'\n' | b'\r' | b'\t')) {
            self.at += 1;
        }
    }

    /// The next sign is `sign`, after blanks.
    fn sign(&mut self, sign: u8) -> Result<()> {
        self.blank();
        if self.bytes.get(self.at) != Some(&sign) {
            return Err(corrupt("its form"));
        }
        self.at += 1;
        Ok(())
    }

    fn is_next(&mut self, sign: u8) -> bool {
        self.blank();
        self.bytes.get(self.at) == Some(&sign)
    }

    /// A text in quotes: printable ASCII without `"` and `\`.
    fn text(&mut self) -> Result<&'a str> {
        self.sign(b'"')?;
        let start = self.at;
        loop {
            match self.bytes.get(self.at) {
                Some(b'"') => break,
                Some(&c) if (0x20..0x7f).contains(&c) && c != b'\\' => self.at += 1,
                _ => return Err(corrupt("a text")),
            }
        }
        let text = std::str::from_utf8(&self.bytes[start..self.at]).map_err(|_| corrupt("a text"))?;
        self.at += 1;
        Ok(text)
    }

    /// A whole number without a sign: up to nine digits, no zero in front.
    fn number(&mut self) -> Result<u32> {
        self.blank();
        let start = self.at;
        while self.bytes.get(self.at).is_some_and(u8::is_ascii_digit) {
            self.at += 1;
        }
        let digits = &self.bytes[start..self.at];
        if digits.is_empty() || digits.len() > 9 || (digits.len() > 1 && digits[0] == b'0') {
            return Err(corrupt("a number"));
        }
        Ok(digits.iter().fold(0u32, |n, d| n * 10 + u32::from(d - b'0')))
    }

    /// The members of an object, each given to `member` by its name; no name
    /// twice.
    fn object(&mut self, mut member: impl FnMut(&mut Scan<'a>, &'a str) -> Result<()>) -> Result<()> {
        self.sign(b'{')?;
        let mut seen: Vec<&str> = Vec::new();
        if !self.is_next(b'}') {
            loop {
                let name = self.text()?;
                if seen.contains(&name) {
                    return Err(corrupt("a name twice"));
                }
                if seen.len() > MAX_ITEMS {
                    return Err(Error::new(Code::Limit).with_detail("the secret store: too many items"));
                }
                seen.push(name);
                self.sign(b':')?;
                member(self, name)?;
                if !self.is_next(b',') {
                    break;
                }
                self.at += 1;
            }
        }
        self.sign(b'}')
    }
}

fn once<T>(slot: &mut Option<T>, value: T) -> Result<()> {
    // (the scan refused a name that comes twice)
    *slot = Some(value);
    Ok(())
}

fn parse(bytes: &[u8], floor: Cost) -> Result<Doc> {
    let mut scan = Scan { bytes, at: 0 };
    let (mut version, mut memory_kib, mut passes, mut lanes) = (None, None, None, None);
    let (mut kdf, mut cipher, mut salt, mut check) = (None, None, None, None);
    let mut items: Option<BTreeMap<String, Vec<u8>>> = None;
    scan.object(|scan, name| match name {
        // judged here, before a member this version does not know is called
        // a broken file: `format` writes the version first
        "version" => match scan.number()? {
            VERSION => once(&mut version, VERSION),
            other => Err(Error::new(Code::Unsupported).with_detail(format!("the secret store has the version {other}, this ConNAV reads {VERSION}"))),
        },
        "memory_kib" => once(&mut memory_kib, scan.number()?),
        "passes" => once(&mut passes, scan.number()?),
        "lanes" => once(&mut lanes, scan.number()?),
        "kdf" => once(&mut kdf, scan.text()?),
        "cipher" => once(&mut cipher, scan.text()?),
        "salt" => once(&mut salt, scan.text()?),
        "check" => once(&mut check, scan.text()?),
        "items" => {
            let mut found = BTreeMap::new();
            scan.object(|scan, name| {
                let sealed = unhex(scan.text()?).ok_or_else(|| corrupt("an item"))?;
                let body = sealed.len().checked_sub(NONCE_LEN + TAG_LEN);
                let whole = body.is_some_and(|n| n >= PAD && n % PAD == 0 && n <= (2 + MAX_VALUE).div_ceil(PAD) * PAD);
                if !whole || check_name(name).is_err() {
                    return Err(corrupt("an item"));
                }
                found.insert(name.to_string(), sealed);
                Ok(())
            })?;
            once(&mut items, found)
        }
        _ => Err(corrupt("a name this version does not know")),
    })?;
    scan.blank();
    if scan.at != bytes.len() {
        return Err(corrupt("its form"));
    }
    let missing = || corrupt("a part is missing");
    version.ok_or_else(missing)?;
    if kdf.ok_or_else(missing)? != KDF || cipher.ok_or_else(missing)? != CIPHER {
        return Err(Error::new(Code::Unsupported).with_detail("the secret store: another key derivation or cipher"));
    }
    let cost = Cost { memory_kib: memory_kib.ok_or_else(missing)?, passes: passes.ok_or_else(missing)?, lanes: lanes.ok_or_else(missing)? };
    admit(cost, floor)?;
    let salt = unhex(salt.ok_or_else(missing)?).filter(|salt| (SALT_LEN..=64).contains(&salt.len())).ok_or_else(|| corrupt("the salt"))?;
    let check = unhex(check.ok_or_else(missing)?).filter(|c| c.len() == NONCE_LEN + CHECK.len() + TAG_LEN).ok_or_else(|| corrupt("the check item"))?;
    let items = items.ok_or_else(missing)?;
    if items.len() > MAX_ITEMS {
        return Err(Error::new(Code::Limit).with_detail("the secret store: too many items"));
    }
    Ok(Doc { head: Head { cost, salt, check }, items })
}

// ---------------------------------------------------------------------------
// the file
// ---------------------------------------------------------------------------

/// The folder of the file, held open, and the file's name in it.
struct Place {
    dir: Box<dyn Dir>,
    name: Text,
}

/// None: the folder is not there. No link that leads to another machine is
/// passed on the way (`open_dir_checked` without a pair).
fn place(file: &Text) -> Result<Option<Place>> {
    let at = Location::local(file)?;
    let Some(folder) = at.parent().filter(|_| !at.is_root()) else {
        return Err(invalid("the file of the secret store: a file in a folder"));
    };
    let provider: Arc<dyn Provider> = Arc::new(LocalProvider::new());
    match open_dir_checked(&provider, &folder.path, &Allowed::none(), &Control::new()) {
        Ok(dir) => Ok(Some(Place { dir, name: at.name() })),
        Err(e) if e.code == Code::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// The bytes of the file; None: there is none. Only a plain file of the
/// user's own (a link at the name is refused), `MAX_FILE` bytes at the most.
fn read(place: &Place) -> Result<Option<Vec<u8>>> {
    let ctl = Control::new();
    let mut reader = match place.dir.open_read(&place.name, false, &ctl) {
        Ok(reader) => reader,
        Err(e) if e.code == Code::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    let path = place.dir.child_path(&place.name);
    if let (Some((me, _)), Some(st)) = (place.dir.new_owner(), reader.stat()) {
        if st.uid.is_some_and(|uid| uid != me) {
            return Err(Error::new(Code::Permission).with_path(&path).with_detail("the secret store is another user's file"));
        }
    }
    let too_large = || Error::new(Code::Limit).with_path(&path).with_detail("the secret store: the file is too large");
    if reader.size().is_some_and(|size| size > MAX_FILE as u64) {
        return Err(too_large());
    }
    let mut out = Vec::new();
    let mut buf = vec![0u8; 64 * 1024];
    loop {
        let n = reader.read_at(out.len() as u64, &mut buf)?;
        if n == 0 {
            return Ok(Some(out));
        }
        out.extend_from_slice(&buf[..n.min(buf.len())]);
        if out.len() > MAX_FILE {
            return Err(too_large());
        }
    }
}

/// Makes `data` the file, when the file is still `was` (None: there is none):
/// module text, "Writing".
fn write(place: &Place, data: &[u8], was: Option<&[u8]>) -> Result<()> {
    let ctl = Control::new();
    let options = WriteOptions {
        mode: if was.is_some() { WriteMode::Replace } else { WriteMode::Create },
        size_hint: Some(data.len() as u64),
        unix_mode: Some(0o600),
        rights: Some(Rights::OwnerOnly),
        ..WriteOptions::default()
    };
    sweep(place)?;
    let mut writer = place.dir.open_write(&place.name, &options, &ctl)?;
    if let Err(e) = fill(writer.as_mut(), place, data, was) {
        writer.abort();
        return Err(e);
    }
    let done = writer.commit(&Attrs::default());
    #[cfg(test)]
    let done = done.and_then(|()| tests::seam("renamed"));
    match done {
        Ok(()) => Ok(()),
        // An error after the rename (the folder was not written out): the
        // file is the new one all the same, and "failed" would be a lie that
        // sends the user back to a master password that opens nothing.
        Err(_) if read(place).ok().flatten().as_deref() == Some(data) => Ok(()),
        Err(e) => Err(e),
    }
}

/// The name of the store's own part file (`local.rs`, "Writing").
fn part_of(place: &Place) -> Text {
    let mut part = place.name.clone();
    part.push_str(PART_SUFFIX);
    part
}

/// Removes what a write that was killed left at the name of the store's part
/// file (module text): a plain file, on Unix one of the user's own. Anything
/// else at that name is an error that names it. A part file that a program
/// holds open so that it cannot go (Windows: a write that is under way) stays.
fn sweep(place: &Place) -> Result<()> {
    const S_IFMT: u32 = 0o170_000;
    const S_IFREG: u32 = 0o100_000;
    let ctl = Control::new();
    let part = part_of(place);
    let path = place.dir.child_path(&part);
    let entry = match place.dir.stat(&part, false, &ctl) {
        Ok(entry) => entry,
        Err(e) if e.code == Code::NotFound => return Ok(()),
        // (a name too long to be one has no such file either)
        Err(e) if e.code == Code::InvalidName => return Ok(()),
        Err(e) => return Err(e),
    };
    let stat = entry.stat.as_ref();
    let plain = !entry.is_dir() && !entry.is_link() && stat.and_then(|st| st.mode).is_some_and(|mode| mode & S_IFMT == S_IFREG);
    let mine = match (place.dir.new_owner(), stat.and_then(|st| st.uid)) {
        (Some((me, _)), Some(uid)) => uid == me,
        _ => true,
    };
    if !plain || !mine {
        return Err(Error::new(Code::Exists).with_path(&path).with_detail("the name of the secret store's part file is taken by what is no file of yours: remove it"));
    }
    match place.dir.remove(&part, &ctl) {
        Ok(()) => Ok(()),
        Err(e) if matches!(e.code, Code::NotFound | Code::Busy) => Ok(()),
        Err(e) => Err(e),
    }
}

/// Everything of `write` up to the rename.
fn fill(writer: &mut dyn Writer, place: &Place, data: &[u8], was: Option<&[u8]>) -> Result<()> {
    let (first, rest) = data.split_at(data.len() / 2);
    writer.write(first)?;
    #[cfg(test)]
    tests::seam("half")?;
    writer.write(rest)?;
    // for its owner alone, or not at all
    writer.keep_rights()?;
    writer.sync()?;
    #[cfg(test)]
    tests::seam("whole")?;
    if read(place)?.as_deref() != was {
        let path = place.dir.child_path(&place.name);
        return Err(Error::new(Code::Other(CHANGED)).with_path(&path).with_detail("another program changed the secret store"));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// the store
// ---------------------------------------------------------------------------

/// What a call found: the folder, and the file as it is now.
struct Found {
    place: Place,
    raw: Option<Vec<u8>>,
}

impl Store {
    /// A store that writes `cost` and reads nothing below `floor`.
    fn with(cost: Cost, floor: Cost) -> Store {
        Store(Arc::new(Shelf { turn: Mutex::new(()), kept: Mutex::new(Kept::default()), cost, floor }))
    }

    /// Names the file: a full path of this machine. The store is locked when
    /// it is another one than before.
    pub fn set_file(&self, file: &Text) -> Result<()> {
        let at = Location::local(file)?;
        if at.is_root() || at.name().is_empty() {
            return Err(invalid("the file of the secret store: a file in a folder"));
        }
        let _turn = lock(&self.0.turn);
        let mut kept = lock(&self.0.kept);
        if kept.file.as_ref() != Some(&at.path) {
            kept.open = None;
            kept.file = Some(at.path);
        }
        Ok(())
    }

    fn file(&self) -> Result<Text> {
        lock(&self.0.kept).file.clone().ok_or_else(|| invalid("the secret store has no file yet"))
    }

    /// The folder and the file. `NotFound` when the folder is not there.
    fn find(&self) -> Result<Found> {
        let file = self.file()?;
        let place = place(&file)?.ok_or_else(|| Error::new(Code::NotFound).with_path(&file))?;
        let raw = read(&place)?;
        Ok(Found { place, raw })
    }

    /// `find`, and the file read as a store. `not-found` without a file.
    fn load(&self) -> Result<(Found, Doc)> {
        let found = self.find()?;
        let Some(raw) = &found.raw else {
            self.lock();
            return Err(Error::new(Code::NotFound).with_path(&self.file()?).with_detail("there is no secret store"));
        };
        let doc = parse(raw, self.0.floor)?;
        Ok((found, doc))
    }

    /// Runs `work` with the key, when the store is open and `head` is the
    /// one the key belongs to. A head that is another one locks the store.
    fn with_key<T>(&self, head: &Head, work: impl FnOnce(&Key) -> Result<T>) -> Result<T> {
        let mut kept = lock(&self.0.kept);
        match &kept.open {
            None => Err(locked("the secret store is locked")),
            Some(open) if open.head != *head => {
                kept.open = None;
                Err(locked("another program changed the master password of the secret store"))
            }
            Some(open) => work(&open.key),
        }
    }

    /// How often the store was locked until now.
    fn locks(&self) -> u64 {
        lock(&self.0.kept).locks
    }

    /// Opens the store with `open`, the key of `file`, when no `lock` came
    /// in since `locks` was read; false: the store stays locked, and the key
    /// is wiped.
    fn set_open(&self, file: &Text, open: Open, locks: u64) -> bool {
        // (the test's place between the key and the open store)
        #[cfg(test)]
        let _ = tests::seam("keyed");
        let mut kept = lock(&self.0.kept);
        // (a `set_file` cannot come in between: it waits for the turn)
        if kept.file.as_ref() != Some(file) || kept.locks != locks {
            return false;
        }
        kept.open = Some(open);
        true
    }

    /// `none`, `locked` or `open` (module text). Asks the file system whether
    /// the file is there, and nothing more. A key whose file is gone is
    /// wiped, when no other call has the turn: while one does (it may be
    /// making the file at this moment), this answers from what is known and
    /// changes nothing.
    pub fn state(&self) -> State {
        let turn = match self.0.turn.try_lock() {
            Ok(turn) => Some(turn),
            Err(std::sync::TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => None,
        };
        let Ok(file) = self.file() else { return State::None };
        if turn.is_none() && lock(&self.0.kept).open.is_some() {
            return State::Open;
        }
        let there = match place(&file) {
            Ok(Some(place)) => !place.dir.stat(&place.name, false, &Control::new()).is_err_and(|e| e.code == Code::NotFound),
            Ok(None) => false,
            Err(_) => true,
        };
        // (the test's place between the look and what follows from it)
        #[cfg(test)]
        let _ = tests::seam("looked");
        let mut kept = lock(&self.0.kept);
        if !there {
            if turn.is_some() {
                kept.open = None;
            }
            return State::None;
        }
        if kept.open.is_some() {
            State::Open
        } else {
            State::Locked
        }
    }

    /// Makes the file, with no item, and opens the store (unless `lock` was
    /// called meanwhile: the file is made, the store is locked). `exists`
    /// when a file is there. Takes about a second (Argon2id).
    pub fn create(&self, master: &Secret) -> Result<()> {
        check_master(master)?;
        let _turn = lock(&self.0.turn);
        let locks = self.locks();
        let file = self.file()?;
        let found = self.find()?;
        if found.raw.is_some() {
            return Err(Error::new(Code::Exists).with_path(&file).with_detail("there is a secret store"));
        }
        let (key, head) = self.new_key(master)?;
        let doc = Doc { head: head.clone(), items: BTreeMap::new() };
        write(&found.place, &format(&doc), None)?;
        self.set_open(&file, Open { key, head }, locks);
        Ok(())
    }

    /// A new salt, the key `master` gives with it, and the head of a file
    /// for them.
    fn new_key(&self, master: &Secret) -> Result<(Key, Head)> {
        let mut salt = vec![0u8; SALT_LEN];
        random(&mut salt)?;
        let key = derive(master, &salt, self.0.cost)?;
        let check = seal(&key, CHECK_DATA, CHECK)?;
        Ok((key, Head { cost: self.0.cost, salt, check }))
    }

    /// The key `master` gives for the file `doc`; `secrets-wrong` when it
    /// does not open the check item.
    fn key_of(&self, master: &Secret, doc: &Doc) -> Result<Key> {
        let key = derive(master, &doc.head.salt, doc.head.cost)?;
        match unseal(&key, CHECK_DATA, &doc.head.check) {
            Some(_) => Ok(key),
            None => Err(wrong()),
        }
    }

    /// Opens the store. `secrets-wrong`: `master` is not the master
    /// password; the store is as it was. `secrets-locked`: `lock` was called
    /// while the key was made, and the store is locked. Takes about a second
    /// (Argon2id).
    pub fn unlock(&self, master: &Secret) -> Result<()> {
        check_master(master)?;
        let _turn = lock(&self.0.turn);
        let locks = self.locks();
        let file = self.file()?;
        let (_, doc) = self.load()?;
        let key = self.key_of(master, &doc)?;
        if !self.set_open(&file, Open { key, head: doc.head }, locks) {
            return Err(locked("the secret store was locked while it was opened"));
        }
        Ok(())
    }

    /// Wipes the key. The file stays. A call that is making a key at this
    /// moment does not open the store afterwards (module text).
    pub fn lock(&self) {
        let mut kept = lock(&self.0.kept);
        kept.locks = kept.locks.wrapping_add(1);
        kept.open = None;
    }

    /// Gives the store another master password: every item is encrypted
    /// again under a new key, and the file replaced when all of them are
    /// (module text). The store is open afterwards, whatever it was (unless
    /// `lock` was called meanwhile: the file is changed, the store is
    /// locked). On an error the file and the state are as they were. Takes
    /// about two seconds (Argon2id, twice).
    pub fn change(&self, old: &Secret, new: &Secret) -> Result<()> {
        check_master(old)?;
        check_master(new)?;
        let _turn = lock(&self.0.turn);
        let locks = self.locks();
        let file = self.file()?;
        let (found, doc) = self.load()?;
        let old_key = self.key_of(old, &doc)?;
        let (key, head) = self.new_key(new)?;
        let mut items = BTreeMap::new();
        for (name, sealed) in &doc.items {
            let value = open_item(&old_key, name, sealed)?;
            items.insert(name.clone(), seal_item(&key, name, &value)?);
        }
        let next = Doc { head: head.clone(), items };
        write(&found.place, &format(&next), found.raw.as_deref())?;
        // (after a `lock` in between there is no key, old or new)
        self.set_open(&file, Open { key, head }, locks);
        Ok(())
    }

    /// Saves `value` under `name`, over what was there. The store is open.
    /// This is the one way a clear value crosses into the store from a
    /// caller; none goes back.
    pub fn put(&self, name: &str, value: &Secret) -> Result<()> {
        check_name(name)?;
        check_value(value)?;
        let _turn = lock(&self.0.turn);
        let (found, mut doc) = self.load()?;
        let sealed = self.with_key(&doc.head, |key| seal_item(key, name, value))?;
        if !doc.items.contains_key(name) && doc.items.len() >= MAX_ITEMS {
            return Err(Error::new(Code::Limit).with_detail("the secret store: too many items"));
        }
        doc.items.insert(name.to_string(), sealed);
        write(&found.place, &format(&doc), found.raw.as_deref())
    }

    /// Is there an item `name`? Names are not secret: this needs no key, and
    /// is false where there is no file.
    pub fn has(&self, name: &str) -> Result<bool> {
        check_name(name)?;
        // (no turn: a file is whole whenever it is read, and this must not
        // wait for a key that is being made)
        let Ok(file) = self.file() else { return Ok(false) };
        let Some(place) = place(&file)? else { return Ok(false) };
        match read(&place)? {
            Some(raw) => Ok(parse(&raw, self.0.floor)?.items.contains_key(name)),
            None => Ok(false),
        }
    }

    /// Takes the item `name` out of the file. False: there was none. Needs no
    /// key (as `reset` needs none).
    pub fn drop_item(&self, name: &str) -> Result<bool> {
        check_name(name)?;
        let _turn = lock(&self.0.turn);
        let found = match self.find() {
            Ok(found) => found,
            // (no folder: no file)
            Err(e) if e.code == Code::NotFound => return Ok(false),
            Err(e) => return Err(e),
        };
        let Some(raw) = &found.raw else { return Ok(false) };
        let mut doc = parse(raw, self.0.floor)?;
        if doc.items.remove(name).is_none() {
            return Ok(false);
        }
        write(&found.place, &format(&doc), Some(raw))?;
        Ok(true)
    }

    /// Removes the file, with every item, and locks the store: for a master
    /// password that is forgotten. The file is deleted, not moved to the
    /// trash, and so is a part file that a killed write left (module text).
    /// Whatever else knows a name (a list of sessions) is not this module's
    /// and stays.
    pub fn reset(&self) -> Result<()> {
        let _turn = lock(&self.0.turn);
        self.lock();
        let Some(place) = place(&self.file()?)? else { return Ok(()) };
        match place.dir.remove(&place.name, &Control::new()) {
            Err(e) if e.code != Code::NotFound => return Err(e),
            _ => {}
        }
        // (after the file: what is in the way of this stops no reset)
        sweep(&place)
    }

    /// The value saved under `name`; None: there is none. The store is open.
    /// For the session code of this crate only (`askpass.rs`): nothing hands
    /// the value on to a caller of the engine.
    pub(crate) fn get(&self, name: &str) -> Result<Option<Secret>> {
        check_name(name)?;
        let _turn = lock(&self.0.turn);
        let (_, doc) = self.load()?;
        let Some(sealed) = doc.items.get(name) else {
            // (locked is said first: a caller learns nothing new from it)
            return self.with_key(&doc.head, |_| Ok(None));
        };
        self.with_key(&doc.head, |key| open_item(key, name, sealed).map(Some))
    }
}

#[cfg(test)]
impl Store {
    /// A store for the tests of other modules: its key costs no time.
    pub(crate) fn quick(file: &Text) -> Store {
        let cost = Cost { memory_kib: 8, passes: 1, lanes: 1 };
        let store = Store::with(cost, cost);
        store.set_file(file).expect("a file for the store");
        store
    }
}

#[cfg(test)]
mod tests;

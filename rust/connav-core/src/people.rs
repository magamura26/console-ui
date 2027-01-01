//! The people of a server: the names of its users and groups by number, and
//! what the account that is logged in may do with an entry.
//!
//! SFTP version 3 and `ls -n` give an owner and a group as numbers. Their
//! names come from the server itself, never from this machine:
//!
//! * SFTP: `/etc/passwd` and `/etc/group` (`PLACES`) are read over the
//!   connection that is open (`sftp.rs`, `people_of`). With
//!   `OpenOptions::names` a shell of the host is asked before that, over one
//!   more login, and the files are read over the session only when it gave
//!   nothing;
//! * a shell (that login, and the session of SCP) gets the three commands of
//!   `scpshell.rs` (`getent passwd`, `getent group`, `id`), and for each of the
//!   first two that says nothing one more that writes the file.
//!
//! `People` belongs to one session and lives in its `Core`. It is asked once:
//! by the first listing that shows an owner or says what the account may do,
//! or by `Engine::people`. A job asks nothing. The answer is read on a thread
//! of its own, so a listing shows numbers until the names are there. A read
//! that failed gave what it gave: it is not made again, and it is no error
//! anybody sees. One case is no whole read: a shell that was busy with a file
//! for as long as the server has, from the start or after the first answers. The
//! names that came are shown. Whoever wants a name when the shell is free starts
//! the read once more, and that one is the last. The names of the first read
//! are shown until it has ended, and stay for a table it brings nothing for.
//! What the one more login told stays, also when a read of the files ends after
//! it. When the session ends the tables are dropped, also for the rows that are
//! still shown. They are on no disk and in no other session, also not in one of
//! the same site.
//!
//! What comes is somebody else's. A file or an output counts up to
//! `FILE_MOST` bytes in `READS_MOST` answers at the most, a line of more than
//! `LINE_MOST` bytes is left out, a table has `ENTRIES_MOST` names, the
//! account `GROUPS_MOST` groups, and a name is shown with `NAME_MOST`
//! characters. A name is shown after `name_of` took everything out of it that
//! is no plain character, and all but `MARKS_MOST` of the marks on a letter;
//! one that is empty then is none. No name goes into a command, a path or a
//! file.
//!
//! `Rights` are a reading of the mode bits and of nothing else: the owner has
//! the bits of the owner also where those of the group are more, as the system
//! has it (POSIX.1-2024, 4.7 "File Access Permissions"). Access lists, a file
//! system mounted read-only, a user namespace and the like are not in it.

use std::collections::HashMap;
use std::sync::{Arc, Condvar, Mutex, OnceLock, Weak};
use std::time::Duration;

use regex_automata::meta::Regex;

use crate::engine;
use crate::events::lock;
use crate::provider::Control;
use crate::sftp::{self, Session};
use crate::sshproc::clean;
use crate::text::Text;

/// The two files, users first.
pub const PLACES: [&str; 2] = ["/etc/passwd", "/etc/group"];
/// Bytes that are read of a file, or taken of the output of a command.
pub const FILE_MOST: usize = 1 << 20;
/// Answers of the server that one file is read in: a server that gives a few
/// bytes at a time is not asked for ever.
pub const READS_MOST: usize = 256;
/// Bytes of a line; a longer one is left out.
pub const LINE_MOST: usize = 64 << 10;
/// Names in one table; what follows is left out.
pub const ENTRIES_MOST: usize = 20_000;
/// Groups of the account that count.
pub const GROUPS_MOST: usize = 1024;
/// Characters of a name that are shown.
pub const NAME_MOST: usize = 64;
/// Combining marks one character keeps.
pub const MARKS_MOST: usize = 2;

const S_IFMT: u32 = 0o170_000;
const S_IFDIR: u32 = 0o040_000;
const S_IFLNK: u32 = 0o120_000;

/// Why the account has the rights it has.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    /// Its number is 0: the mode bits do not hold it.
    Root,
    Owner,
    Group,
    Other,
}

impl Class {
    pub fn as_str(self) -> &'static str {
        match self {
            Class::Root => "root",
            Class::Owner => "owner",
            Class::Group => "group",
            Class::Other => "other",
        }
    }
}

/// What the mode bits let the account do: 4 read, 2 write, 1 run (a folder:
/// enter).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rights {
    pub class: Class,
    pub bits: u32,
}

/// The account that is logged in.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct Account {
    uid: u32,
    /// Its groups, the first one too, sorted.
    groups: Vec<u32>,
}

/// The bytes the names are made of; None: nothing came.
#[derive(Default)]
pub(crate) struct Said {
    pub users: Option<Vec<u8>>,
    pub groups: Option<Vec<u8>>,
    /// What `id` wrote.
    pub id: Option<Vec<u8>>,
}

/// The names of one session.
#[derive(Debug, Default)]
pub(crate) struct Tables {
    users: HashMap<u32, Text>,
    groups: HashMap<u32, Text>,
    account: Option<Account>,
}

/// A character that is no part of a name that is shown: a control character,
/// a line end of Unicode, and what changes the direction or the look of the
/// text around it without a sign of its own.
fn hidden(c: char) -> bool {
    c.is_control()
        || matches!(c, '\u{ad}' | '\u{34f}' | '\u{61c}' | '\u{115f}' | '\u{1160}' | '\u{17b4}' | '\u{17b5}' | '\u{180b}'..='\u{180f}'
            | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{206f}' | '\u{2800}' | '\u{3164}' | '\u{fe00}'..='\u{fe0f}' | '\u{feff}'
            | '\u{ffa0}' | '\u{fff0}'..='\u{fffb}' | '\u{13430}'..='\u{1343f}' | '\u{1bca0}'..='\u{1bca3}' | '\u{1d159}' | '\u{1d173}'..='\u{1d17a}' | '\u{e0000}'..='\u{e0fff}')
}

/// A mark that is drawn on the character before it (the category M of
/// Unicode).
fn is_mark(c: char) -> bool {
    static MARKS: OnceLock<Option<Regex>> = OnceLock::new();
    if c.is_ascii() {
        return false;
    }
    // (a pattern that is fixed: it is one)
    MARKS.get_or_init(|| Regex::new(r"\p{M}").ok()).as_ref().is_some_and(|marks| marks.is_match(c.encode_utf8(&mut [0; 4]).as_bytes()))
}

/// A name of the server as it is shown: without escape sequences, control
/// characters, line ends and marks that turn the text around, with
/// `MARKS_MOST` marks on a character, none on nothing or on a blank, and with
/// `NAME_MOST` characters at the most. None: nothing is left of it.
pub(crate) fn name_of(bytes: &[u8]) -> Option<Text> {
    // (a name takes four bytes for a character; what is behind is not looked at)
    let said = clean(&bytes[..bytes.len().min(LINE_MOST)]);
    let mut marks = MARKS_MOST;
    let mut kept = said.chars().filter(|c| !hidden(*c)).filter(|c| {
        if is_mark(*c) {
            marks += 1;
        } else {
            marks = if c.is_whitespace() { MARKS_MOST } else { 0 };
            return true;
        }
        marks <= MARKS_MOST
    });
    let mut name: String = kept.by_ref().take(NAME_MOST).collect();
    if kept.next().is_some() {
        name.pop();
        name.push('\u{2026}');
    }
    let name = name.trim();
    (!name.is_empty()).then(|| Text::from(name))
}

/// A number of a user or a group: digits alone.
fn number(bytes: &[u8]) -> Option<u32> {
    if bytes.is_empty() || !bytes.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(bytes).ok()?.parse().ok()
}

/// The lines that count: within `FILE_MOST` bytes, whole, and none longer
/// than `LINE_MOST`.
fn lines(all: &[u8]) -> impl Iterator<Item = &[u8]> {
    let whole = match all.len() > FILE_MOST {
        // (the last line of what is left is cut somewhere)
        true => all[..FILE_MOST].iter().rposition(|b| *b == b'\n').map_or(&[][..], |end| &all[..end]),
        false => all,
    };
    whole.split(|b| *b == b'\n').filter(|line| line.len() <= LINE_MOST)
}

/// The fields of a line of one of the two files.
fn fields(line: &[u8]) -> impl Iterator<Item = &[u8]> {
    line.split(|b| *b == b':')
}

/// `name:password:number:...`, the start of a line of both files: the raw
/// name and the number.
fn named(line: &[u8]) -> Option<(&[u8], u32)> {
    let mut parts = fields(line);
    let name = parts.next()?;
    Some((name, number(parts.nth(1)?)?))
}

/// The names by number. The first name of a number counts.
fn table(all: &[u8]) -> HashMap<u32, Text> {
    let mut out = HashMap::new();
    for (name, id) in lines(all).filter_map(named) {
        if out.len() == ENTRIES_MOST {
            break;
        }
        if out.contains_key(&id) {
            continue;
        }
        if let Some(name) = name_of(name) {
            out.insert(id, name);
        }
    }
    out
}

/// The account `user` by the two files: its number and its first group of the
/// one, and the groups that name it of the other.
fn account_of(user: &[u8], users: &[u8], groups: &[u8]) -> Option<Account> {
    let line = lines(users).find(|line| named(line).is_some_and(|(name, _)| name == user))?;
    let (_, uid) = named(line)?;
    let mut mine = vec![number(fields(line).nth(3)?)?];
    for line in lines(groups) {
        if mine.len() == GROUPS_MOST {
            break;
        }
        let Some((_, gid)) = named(line) else { continue };
        if fields(line).nth(3).is_some_and(|members| members.split(|b| *b == b',').any(|name| name == user)) {
            mine.push(gid);
        }
    }
    mine.sort_unstable();
    mine.dedup();
    Some(Account { uid, groups: mine })
}

/// The account by the words of `id`: `uid=7(name) gid=8(name) groups=8(name),9`.
/// An account that works as another one has `euid=` and `egid=` too, and these
/// count in the place of the other two, as they do for the system. Only the
/// numbers are read: a name between parentheses can hold anything, also another
/// `uid=`.
fn account_by_id(said: &[u8]) -> Option<Account> {
    let line = lines(said).next()?;
    let (mut uid, mut gid) = (None, None);
    let mut mine: Vec<u32> = Vec::new();
    let (mut other_user, mut other_group) = (false, false);
    for word in without_names(line).split(|b| *b == b' ') {
        let Some(cut) = word.iter().position(|b| *b == b'=') else { continue };
        let (key, value) = (&word[..cut], &word[cut + 1..]);
        match key {
            b"uid" if uid.is_none() => uid = number(value),
            b"euid" if !other_user => {
                other_user = true;
                uid = Some(number(value)?);
            }
            b"gid" if gid.is_none() => gid = number(value),
            b"egid" if !other_group => {
                other_group = true;
                gid = Some(number(value)?);
            }
            // (one place is for the group above)
            b"groups" => mine.extend(value.split(|b| *b == b',').filter_map(number).take(GROUPS_MOST - 1 - mine.len())),
            _ => {}
        }
    }
    mine.extend(gid);
    mine.sort_unstable();
    mine.dedup();
    Some(Account { uid: uid?, groups: mine })
}

/// `line` without what stands in parentheses.
fn without_names(line: &[u8]) -> Vec<u8> {
    let mut deep = 0usize;
    let mut out = Vec::new();
    for b in line {
        match b {
            b'(' => deep += 1,
            b')' => deep = deep.saturating_sub(1),
            b if deep == 0 => out.push(*b),
            _ => {}
        }
    }
    out
}

impl Tables {
    /// `user`: the account the site entry names, for a server that says
    /// nothing with `id`.
    pub(crate) fn new(said: &Said, user: Option<&[u8]>) -> Tables {
        let of = |bytes: &Option<Vec<u8>>| bytes.as_deref().map(table).unwrap_or_default();
        let by_name = || {
            let user = user.filter(|user| !user.is_empty())?;
            account_of(user, said.users.as_deref()?, said.groups.as_deref().unwrap_or_default())
        };
        let account = said.id.as_deref().and_then(account_by_id).or_else(by_name);
        Tables { users: of(&said.users), groups: of(&said.groups), account }
    }

    /// What `old` has for a table that is empty here.
    fn or(self, old: Tables) -> Tables {
        Tables {
            users: if self.users.is_empty() { old.users } else { self.users },
            groups: if self.groups.is_empty() { old.groups } else { self.groups },
            account: self.account.or(old.account),
        }
    }

    fn name(&self, id: u32, group: bool) -> Option<Text> {
        if group { &self.groups } else { &self.users }.get(&id).cloned()
    }

    /// What the account may do with an entry. None: the account is not known,
    /// or the server did not say whose the entry is. A link has no mode that
    /// anybody goes by.
    fn rights(&self, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>) -> Option<Rights> {
        let (me, uid, gid, mode) = (self.account.as_ref()?, uid?, gid?, mode?);
        if mode & S_IFMT == S_IFLNK {
            return None;
        }
        if me.uid == 0 {
            // (root runs a file that anybody may run)
            let run = u32::from(mode & S_IFMT == S_IFDIR || mode & 0o111 != 0);
            return Some(Rights { class: Class::Root, bits: 6 | run });
        }
        let (class, shift) = match () {
            () if me.uid == uid => (Class::Owner, 6),
            () if me.groups.binary_search(&gid).is_ok() => (Class::Group, 3),
            () => (Class::Other, 0),
        };
        Some(Rights { class, bits: mode >> shift & 7 })
    }
}

/// Called once when the tables are there, or will not come.
type Tell = Box<dyn FnOnce() + Send>;

#[derive(Default)]
enum Phase {
    /// Nobody asked yet.
    #[default]
    New,
    /// A thread reads. What the read before it brought is shown meanwhile.
    Reading(Tables),
    /// The shell was busy until the time was over, and part of it may have been
    /// asked: the names that came, and one more read when it is free.
    Later(Tables),
    Known(Tables),
    /// The session has ended.
    Gone,
}

#[derive(Default)]
struct State {
    phase: Phase,
    /// The read that goes on is the second one, and the last.
    last: bool,
    waiting: Vec<Tell>,
}

/// The thread that reads. Dropping it is the end of the read, however it came
/// to that: with nothing from `come`, numbers are what is left.
struct Reading(Arc<People>);

impl Drop for Reading {
    fn drop(&mut self) {
        self.0.come(Tables::default(), true);
    }
}

/// What a session knows of the people of its server (module text).
pub struct People {
    session: OnceLock<Weak<Session>>,
    /// The account the site entry names, as the bytes of the server.
    pub(crate) user: Option<Vec<u8>>,
    /// How long the server has for all of it.
    limit: Duration,
    state: Mutex<State>,
    wake: Condvar,
}

/// Two entries have the same people when their session is the same.
impl PartialEq for People {
    fn eq(&self, other: &People) -> bool {
        std::ptr::eq(self, other)
    }
}

impl std::fmt::Debug for People {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("People")
    }
}

/// What is known of an entry's people.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Known {
    pub owner: Option<Text>,
    pub group: Option<Text>,
    pub rights: Option<Rights>,
}

impl People {
    pub(crate) fn new(user: Option<&Text>, limit: Duration) -> People {
        People { session: OnceLock::new(), user: user.and_then(Text::to_bytes), limit, state: Mutex::default(), wake: Condvar::new() }
    }

    pub(crate) fn belongs_to(&self, session: &Arc<Session>) {
        let _ = self.session.set(Arc::downgrade(session));
    }

    /// The session, while somebody has it.
    pub(crate) fn session(&self) -> Option<Arc<Session>> {
        self.session.get().and_then(Weak::upgrade)
    }

    /// What the thread of `ask` read; `all` False: the shell was busy before
    /// everything was asked. It counts while nobody has told more.
    fn come(&self, mut tables: Tables, all: bool) {
        let mut state = lock(&self.state);
        let Phase::Reading(old) = &mut state.phase else { return };
        if !all {
            // (without all of its groups it would be said to have less rights)
            tables.account = None;
        }
        let tables = tables.or(std::mem::take(old));
        state.phase = if all || state.last { Phase::Known(tables) } else { Phase::Later(tables) };
        self.tell(state);
    }

    /// The tables of the one more login. They stay.
    pub(crate) fn know(&self, tables: Tables) {
        let mut state = lock(&self.state);
        if !matches!(state.phase, Phase::Gone) {
            state.phase = Phase::Known(tables);
        }
        self.tell(state);
    }

    /// The session has ended: the tables go, and nobody waits any more.
    pub(crate) fn end(&self) {
        let mut state = lock(&self.state);
        state.phase = Phase::Gone;
        self.tell(state);
    }

    fn tell(&self, mut state: std::sync::MutexGuard<'_, State>) {
        let waiting = std::mem::take(&mut state.waiting);
        drop(state);
        self.wake.notify_all();
        for tell in waiting {
            tell();
        }
    }

    /// Has the names read when nobody asked before. True: they are not there
    /// yet, and `tell` is called, on another thread, when they are or will
    /// not come. False: there is nothing to wait for.
    pub(crate) fn ask(&self, engine: &Arc<engine::Shared>, tell: impl FnOnce() + Send + 'static) -> bool {
        let mut state = lock(&self.state);
        match state.phase {
            Phase::Known(_) | Phase::Gone => return false,
            Phase::Reading(_) => {}
            Phase::New | Phase::Later(_) => {
                let Some(session) = self.session() else {
                    state.phase = Phase::Gone;
                    return false;
                };
                if matches!(state.phase, Phase::Later(_)) {
                    if session.is_busy() {
                        // (before `session`: the last one who has it ends it, which
                        // takes this lock)
                        drop(state);
                        return false;
                    }
                    state.last = true;
                }
                let people = session.core.people.clone();
                let ctl = Control::with_timeout(self.limit);
                let also = session.clone();
                let read = move || {
                    let reading = Reading(people);
                    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        let people = &reading.0;
                        let (said, all) = sftp::people_of(&session, &ctl);
                        people.come(Tables::new(&said, people.user.as_deref()), all);
                    }));
                };
                let old = match std::mem::take(&mut state.phase) {
                    Phase::Later(tables) => tables,
                    _ => Tables::default(),
                };
                if engine.spawn("people", read).is_err() {
                    state.phase = Phase::Known(old);
                    drop(state);
                    drop(also);
                    return false;
                }
                state.phase = Phase::Reading(old);
            }
        }
        state.waiting.push(Box::new(tell));
        true
    }

    /// Waits until the names are there or will not come: as long as the
    /// server has for them at the most.
    pub(crate) fn settle(&self, engine: &Arc<engine::Shared>) {
        if !self.ask(engine, || {}) {
            return;
        }
        let state = lock(&self.state);
        // (the read ends in time by itself: a little more, for a slow thread)
        let limit = self.limit.saturating_add(sftp::TICK * 4);
        let _ = self.wake.wait_timeout_while(state, limit, |state| matches!(state.phase, Phase::Reading(_)));
    }

    /// Is a thread at it still?
    pub(crate) fn is_read_for(&self) -> bool {
        matches!(lock(&self.state).phase, Phase::Reading(_))
    }

    fn with<T>(&self, get: impl FnOnce(&Tables) -> Option<T>) -> Option<T> {
        match &lock(&self.state).phase {
            Phase::Known(tables) | Phase::Later(tables) | Phase::Reading(tables) => get(tables),
            _ => None,
        }
    }

    /// The name of the user (or the group) `id`; None: it is not known, or not
    /// yet.
    pub(crate) fn name(&self, id: u32, group: bool) -> Option<Text> {
        self.with(|tables| tables.name(id, group))
    }

    /// See `Tables::rights`.
    pub(crate) fn rights(&self, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>) -> Option<Rights> {
        self.with(|tables| tables.rights(uid, gid, mode))
    }

    pub(crate) fn known(&self, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>) -> Known {
        Known {
            owner: uid.and_then(|id| self.name(id, false)),
            group: gid.and_then(|id| self.name(id, true)),
            rights: self.rights(uid, gid, mode),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tables(users: &[u8], groups: &[u8], id: Option<&str>, user: Option<&str>) -> Tables {
        let said = Said { users: Some(users.to_vec()), groups: Some(groups.to_vec()), id: id.map(|id| id.as_bytes().to_vec()) };
        Tables::new(&said, user.map(str::as_bytes))
    }

    fn user(tables: &Tables, id: u32) -> Option<String> {
        tables.name(id, false).map(|name| name.to_string_lossy())
    }

    #[test]
    fn names_by_number() {
        let t = tables(b"root:x:0:0:root:/root:/bin/sh\nmaple:x:1000:1000::/:/bin/sh\nsecond:x:1000:5::/:\nmaple:x:1001:7::/:\n", b"root:x:0:\nwood:x:50:a,maple\n", None, None);
        assert_eq!((user(&t, 0).as_deref(), user(&t, 1000).as_deref()), (Some("root"), Some("maple")));
        // one name for two numbers is what the server says; a number without
        // a name has none
        assert_eq!((user(&t, 1001).as_deref(), user(&t, 1002)), (Some("maple"), None));
        assert_eq!(t.name(50, true).unwrap().to_string_lossy(), "wood");
        assert!(t.name(1000, true).is_none() && t.account.is_none());
    }

    /// Lines that are none, and what is no table at all.
    #[test]
    fn what_is_no_table_gives_numbers() {
        for bytes in [&b""[..], b"\n\n::::\n", b"a:x:\n:x:5:\nb:x:-1:\nc:x:4294967296:\nd:x: 7:\ne:x:0x10:\nf:x\n+::::::\n", &[0xff; 5000], b"\0\0:\0:\0"] {
            let t = tables(bytes, bytes, None, Some("a"));
            assert!(t.users.is_empty() && t.groups.is_empty() && t.account.is_none(), "{t:?}");
        }
    }

    #[test]
    fn a_name_is_plain_text() {
        let named = |bytes: &[u8]| name_of(bytes).map(|name| name.to_string_lossy());
        assert_eq!(named(b"\x1b[31mred\x1b[0m\x07\r").as_deref(), Some("red"));
        assert_eq!(named("a\u{202e}b\u{2066}c\u{61c}d\u{200f}e\u{2028}f\u{2029}g\u{85}h\u{9b}31mi\u{feff}\u{e0041}".as_bytes()).as_deref().map(|name| name.contains(|c: char| !c.is_ascii())), Some(false));
        assert_eq!(named("maple \u{e4}\u{4e00}/oak".as_bytes()).as_deref(), Some("maple \u{e4}\u{4e00}/oak"));
        for none in [&b""[..], b" \t ", b"\x1b[31m", "\u{202e}\u{200b}\u{3164}".as_bytes()] {
            assert_eq!(named(none), None);
        }
        // bytes that are no UTF-8 are no control characters either
        assert!(!named(&[b'a', 0xff, 0x9b, b'b']).unwrap().chars().any(hidden));
        for c in ['\u{1d173}', '\u{1d17a}', '\u{1bca0}', '\u{1bca3}', '\u{2800}', '\u{13430}', '\u{1343f}', '\u{1d159}'] {
            assert_eq!((named(format!("a{c}b").as_bytes()).as_deref(), named(format!(" {c} ").as_bytes())), (Some("ab"), None), "{c:?}");
        }
        // every character that is left out
        for c in (0..=0x10_ffff).filter_map(char::from_u32).filter(|c| hidden(*c)) {
            assert!(!named(format!("a{c}b").as_bytes()).unwrap().contains(c), "{c:?}");
        }
    }

    #[test]
    fn a_character_has_a_count_of_marks() {
        let named = |text: &str| name_of(text.as_bytes()).map(|name| name.to_string_lossy());
        let mark = "\u{301}";
        for n in 0..=MARKS_MOST {
            let name = format!("a{}b{0}", mark.repeat(n));
            assert_eq!(named(&name), Some(name));
        }
        assert_eq!(named(&format!("a{}b{0}", mark.repeat(63))), Some(format!("a{0}b{0}", mark.repeat(MARKS_MOST))));
        // of three kinds: on the character, beside it, around it
        assert_eq!(named("a\u{301}\u{903}\u{20dd}\u{302}").as_deref(), Some("a\u{301}\u{903}"));
        // marks on nothing are nothing, and what is left out holds none
        assert_eq!(named(&mark.repeat(5)), None);
        assert_eq!(named(&format!(" {mark}\u{a0}{mark}\u{200b}{mark}")), None);
        assert_eq!(named(&format!("{mark}a {mark}b")).as_deref(), Some("a b"));
        assert_eq!(named(&format!("a{}", format!("{mark}\u{200b}").repeat(9))), Some(format!("a{}", mark.repeat(MARKS_MOST))));
    }

    #[test]
    fn a_name_has_a_length() {
        let of = |n: usize| name_of("\u{e4}".repeat(n).as_bytes()).unwrap().to_string_lossy();
        assert_eq!(of(NAME_MOST).chars().count(), NAME_MOST);
        let cut = of(NAME_MOST + 1);
        assert_eq!((cut.chars().count(), cut.chars().last()), (NAME_MOST, Some('\u{2026}')));
    }

    #[test]
    fn a_line_has_a_length() {
        let line = |n: usize| [b"maple:x:7:", &vec![b'a'; n - 10][..], b"\noak:x:8:\n"].concat();
        let t = tables(&line(LINE_MOST), b"", None, None);
        assert_eq!((user(&t, 7).as_deref(), user(&t, 8).as_deref()), (Some("maple"), Some("oak")));
        let t = tables(&line(LINE_MOST + 1), b"", None, None);
        assert_eq!((user(&t, 7), user(&t, 8).as_deref()), (None, Some("oak")));
    }

    /// The command lines and what is taken of them say the same number.
    #[test]
    fn the_host_cuts_where_the_table_does() {
        assert_eq!(FILE_MOST + 1, 1_048_577);
    }

    /// 100,000 lines: the first ones count.
    #[test]
    fn a_table_has_a_count() {
        let mut all = String::new();
        for n in 0..100_000 {
            all.push_str(&format!("{n:x}:x:{n}:\n"));
        }
        assert!(all.len() > FILE_MOST);
        let t = tables(all.as_bytes(), all.as_bytes(), None, None);
        assert_eq!((t.users.len(), t.groups.len()), (ENTRIES_MOST, ENTRIES_MOST));
        assert!(user(&t, ENTRIES_MOST as u32 - 1).is_some() && user(&t, ENTRIES_MOST as u32).is_none());
    }

    #[test]
    fn a_file_has_a_size() {
        // (no line is too long, and there are few of them)
        let filler = [vec![b'#'; LINE_MOST - 1], b"\n".to_vec()].concat();
        let mut all = filler.repeat(FILE_MOST / LINE_MOST - 1);
        all.extend(vec![b'#'; FILE_MOST - all.len() - 10]);
        all.extend(b"\noak:x:7:\n");
        assert_eq!(all.len(), FILE_MOST);
        assert_eq!(user(&tables(&all, b"", None, None), 7).as_deref(), Some("oak"));
        // one byte more: the last line may be cut, and 71 could be 7
        all.insert(0, b'\n');
        all.pop();
        all.extend(b"1:\n");
        assert_eq!(user(&tables(&all, b"", None, None), 7), None);
    }

    #[test]
    fn the_account_has_a_count_of_groups() {
        let mut groups = String::new();
        for n in 0..GROUPS_MOST + 500 {
            groups.push_str(&format!("g{n}:x:{}:birch,maple\n", n + 1000));
        }
        let t = tables(b"maple:x:7:8::/:\n", groups.as_bytes(), None, Some("maple"));
        assert_eq!(t.account.as_ref().unwrap().groups.len(), GROUPS_MOST);
        let many: Vec<String> = (0..GROUPS_MOST + 500).map(|n| format!("{n}(g{n})")).collect();
        let t = tables(b"", b"", Some(&format!("uid=7(maple) gid=5000(x) groups={}\n", many.join(","))), None);
        assert_eq!(t.account.unwrap().groups.len(), GROUPS_MOST);
    }

    #[test]
    fn the_account() {
        let users = b"maple:x:7:8::/:\nbirch:x:9:9::/:\n";
        let groups = b"eight:x:8:\nwood:x:50:birch,maple\nmapletree:x:51:mapletree\nlast:x:52:maple\n";
        let by = |id: Option<&str>, user: Option<&str>| tables(users, groups, id, user).account.map(|a| (a.uid, a.groups));
        assert_eq!(by(None, Some("maple")), Some((7, vec![8, 50, 52])));
        assert_eq!((by(None, Some("oak")), by(None, Some("")), by(None, None)), (None, None, None));
        // `id` says more than the files do
        assert_eq!(by(Some("uid=1000(birch) gid=1000(birch) groups=1000(birch),27(sudo)\n"), Some("maple")), Some((1000, vec![27, 1000])));
        assert_eq!(by(Some("uid=5 gid=6 groups=6,7 context=a:b:c\n"), None), Some((5, vec![6, 7])));
        assert_eq!(by(Some("uid=5(a) gid=6(b) euid=0(root) egid=3(c) groups=3(c),6(b)\n"), None), Some((0, vec![3, 6])));
        // names that want to be more
        assert_eq!(by(Some("uid=5(a uid=0 euid=0) gid=6(b) groups=6(b,0),7(euid=0 )\n"), None), Some((5, vec![6, 7])));
        // words that are none: the files
        for id in ["", "id: not found\n", "uid=(root)\n", "uid=-1 gid=0\n", "\nuid=0(root)\n"] {
            assert_eq!(by(Some(id), Some("birch")), Some((9, vec![9, 50])), "{id:?}");
        }
    }

    /// What the one more login told is not taken back by a read of the files
    /// that began before it and ends after it, and a read that was not whole has
    /// one more try.
    #[test]
    fn who_tells_last_does_not_count() {
        let people = |phase| Arc::new(People { state: Mutex::new(State { phase, ..State::default() }), ..People::new(None, Duration::ZERO) });
        let named = |people: &People| people.name(7, false).map(|name| name.to_string_lossy());
        let told = || tables(b"maple:x:7:7::/:\n", b"", None, None);
        let read = || tables(b"birch:x:7:7::/:\n", b"", None, None);
        let one = people(Phase::Reading(Tables::default()));
        one.know(told());
        one.come(read(), true);
        drop(Reading(one.clone()));
        assert_eq!(named(&one).as_deref(), Some("maple"));
        let two = people(Phase::Reading(Tables::default()));
        two.come(read(), true);
        two.know(told());
        assert_eq!(named(&two).as_deref(), Some("maple"));
        let three = people(Phase::Gone);
        three.come(read(), true);
        three.know(told());
        assert_eq!(named(&three), None);
        // a thread that ended with nothing: nobody waits, and it was the read
        let four = people(Phase::Reading(Tables::default()));
        let gone = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _reading = Reading(four.clone());
            std::panic::resume_unwind(Box::new(()));
        }));
        assert!(gone.is_err() && !four.is_read_for() && matches!(lock(&four.state).phase, Phase::Known(_)));
        let five = people(Phase::Reading(Tables::default()));
        five.come(tables(b"birch:x:7:7::/:\n", b"", None, Some("birch")), false);
        assert!(!five.is_read_for() && matches!(lock(&five.state).phase, Phase::Later(_)));
        // the names that came are shown; what the account may do is not known
        let mode = (Some(7), Some(7), Some(0o100_640));
        assert_eq!((named(&five).as_deref(), five.rights(mode.0, mode.1, mode.2)), (Some("birch"), None));
        *lock(&five.state) = State { phase: Phase::Reading(Tables::default()), last: true, ..State::default() };
        five.come(read(), false);
        assert!(matches!(lock(&five.state).phase, Phase::Known(_)));
        assert_eq!(named(&five).as_deref(), Some("birch"));
    }

    /// The second read of a shell that was busy: the names of the first one are
    /// there while it runs, and after it where it brought none.
    #[test]
    fn the_second_read_takes_no_name_away() {
        let named = |people: &People, id| people.name(id, false).map(|name| name.to_string_lossy());
        let first = || tables(b"birch:x:7:7::/:\n", b"wood:x:50:\n", None, None);
        let second = || {
            let people = People::new(None, Duration::ZERO);
            *lock(&people.state) = State { phase: Phase::Reading(first()), last: true, ..State::default() };
            Arc::new(people)
        };
        let one = second();
        assert!(one.is_read_for());
        assert_eq!((named(&one, 7).as_deref(), one.name(50, true).map(|name| name.to_string_lossy()).as_deref()), (Some("birch"), Some("wood")));
        // nothing at all: the thread ended with nothing
        drop(Reading(one.clone()));
        assert_eq!((one.is_read_for(), named(&one, 7).as_deref(), one.name(50, true).is_some()), (false, Some("birch"), true));
        // the users alone, and who the account is: the groups stay
        let two = second();
        two.come(tables(b"maple:x:8:7::/:\n", b"", Some("uid=8(maple) gid=7(oak)"), None), true);
        assert_eq!((named(&two, 7), named(&two, 8).as_deref(), two.name(50, true).is_some()), (None, Some("maple"), true));
        assert_eq!(two.rights(Some(8), Some(7), Some(0o100_640)).map(|r| r.bits), Some(6));
        // the end of the session takes the old ones too, and what comes then is nothing
        let three = second();
        three.end();
        three.come(first(), true);
        assert_eq!((named(&three, 7), three.name(50, true)), (None, None));
    }

    #[test]
    fn the_rights_are_those_of_the_first_class_that_fits() {
        let of = |id: &str| tables(b"", b"", Some(id), None);
        let me = of("uid=7(maple) gid=8(maple) groups=8(maple),50(wood)");
        let rights = |t: &Tables, uid, gid, mode| t.rights(Some(uid), Some(gid), Some(mode)).map(|r| (r.class, r.bits));
        assert_eq!(rights(&me, 7, 1, 0o100_754), Some((Class::Owner, 7)));
        assert_eq!(rights(&me, 1, 50, 0o100_754), Some((Class::Group, 5)));
        assert_eq!(rights(&me, 1, 1, 0o100_754), Some((Class::Other, 4)));
        // the owner has not what the others have, and the group neither
        assert_eq!(rights(&me, 7, 50, 0o100_077), Some((Class::Owner, 0)));
        assert_eq!(rights(&me, 1, 50, 0o040_707), Some((Class::Group, 0)));
        // an account that works as another one: its real numbers do not count
        let other = of("uid=7(maple) gid=8(maple) euid=9(oak) egid=50(wood) groups=60(sea)");
        assert_eq!(rights(&other, 7, 8, 0o100_754), Some((Class::Other, 4)));
        assert_eq!(rights(&other, 9, 1, 0o100_754), Some((Class::Owner, 7)));
        for gid in [50, 60] {
            assert_eq!(rights(&other, 1, gid, 0o100_754), Some((Class::Group, 5)));
        }
        assert_eq!(rights(&of("uid=7 gid=8 egid=x groups=8"), 7, 8, 0o100_754), None);
        // the bits above the nine say nothing of it
        assert_eq!(rights(&me, 1, 1, 0o107_000), Some((Class::Other, 0)));
        let root = of("uid=0(root) gid=0(root)");
        assert_eq!(rights(&root, 5, 5, 0o100_000), Some((Class::Root, 6)));
        assert_eq!(rights(&root, 5, 5, 0o100_001), Some((Class::Root, 7)));
        assert_eq!(rights(&root, 5, 5, 0o040_000), Some((Class::Root, 7)));
        // a link, an entry without a mode or an owner, an account nobody knows
        assert_eq!(rights(&me, 7, 8, 0o120_777), None);
        assert_eq!((me.rights(None, Some(1), Some(0o644)), me.rights(Some(7), Some(8), None)), (None, None));
        assert_eq!(rights(&tables(b"", b"", None, None), 7, 8, 0o100_644), None);
    }
}

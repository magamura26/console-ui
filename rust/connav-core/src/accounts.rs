//! The users and groups of this system, for a dialog that sets an owner.
//!
//! `list` reads all of one kind, `name` and `id` look one up, `own` says who
//! this process is. On Windows an account is no number: there `name` takes
//! the text of a security identifier (`S-1-5-32-544`), and the three others
//! are `unsupported`.
//!
//! # Who is asked
//!
//! An account can be one that only a server knows, and a server is asked
//! only when the caller says so (`ask`), which the user has to want.
//!
//! Unix, without `ask`: this module reads `/etc/passwd` and `/etc/group`
//! itself and calls nothing of the system's own lookup (`files`). What they
//! do not hold is `needs-network` for `name` and `id`; when a file has more
//! rows than are read of it, an account that is not among them is
//! `not-all-read`, and when the time ended the reading, `timed-out`. `list` gives their
//! rows, and says in `elsewhere` whether the system's configuration
//! (`/etc/nsswitch.conf`) names something else for accounts: a directory
//! service, but also a service of this machine that makes accounts as it
//! runs. The configuration is read, and nobody it names is asked.
//!
//! Unix, with `ask`: the system's own calls answer (`getpwent`, `getgrent`
//! and the lookups by id and by name), from whatever its configuration names.
//! What a directory service gives to `list` is its own decision: many switch
//! the enumeration off (the usual setting of sssd), and then the list has the
//! accounts of the files only and is still `complete`, because the system
//! says that it was all. An account that is not in the list can exist: `name`
//! and `id` find it.
//!
//! Windows, without `ask`: names are looked up for a fixed list of
//! identifiers that are the same on every machine (`WELL_KNOWN`) and for the
//! accounts of this machine, whose identifiers begin with that of the
//! machine; both are answered by the machine. Every other identifier is
//! `needs-network`, also one that has the form of a known one: the system
//! would ask a domain controller for a name it does not have itself.
//!
//! # Time
//!
//! A service that does not answer holds a call for as long as it likes. So
//! every question to the system runs on a thread of its own, and a caller
//! waits for its `timeout` and no longer: `name` and `id` are `timed-out`
//! then, `list` gives what it has. Callers with the same question share one
//! thread. There are never more than `MAX_LOOKUPS` threads for `name` and
//! `id`; who comes when all of them wait for an answer waits for its turn. So
//! any number of different questions to a service that hangs costs four
//! threads, not one, and these stay until it answers.
//!
//! The place in the list is one for the whole process (`setpwent`), so there
//! is one enumeration at a time (`ONE`). A caller that comes while one of the
//! same kind runs shares it, with the rows it has so far; one of the other
//! kind waits for its turn, and has the rows of the files when it does not
//! come. The thread ends at the next row when nobody waits any more. (A
//! program part that is not this engine and enumerates at the same moment, as
//! `pwd.getpwall` of Python does, takes rows away from this one: nobody can
//! hinder that.)
//!
//! # Tests
//!
//! No test that runs by itself asks the system for an account it could ask a
//! server for: where one is needed a function of the test stands for the
//! system (`Source`), over the files or over rows it makes up. What only the
//! system can answer is in the tests that begin with `asks_the_system`. They
//! are ignored, and run on purpose, on a machine where its directory service
//! or its domain may be asked:
//!
//! ```text
//! cargo test -p connav-core --lib asks_the_system -- --ignored
//! ```

use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::text::Text;

#[cfg(unix)]
mod files;

/// Rows of one list, at the most.
pub const MAX_ROWS: usize = 100_000;
/// Bytes of the names of one list, at the most.
#[cfg(unix)]
const MAX_NAMES: usize = 16 << 20;
/// Threads that look a single account up, at the most.
pub const MAX_LOOKUPS: usize = 4;
/// The code of an error that says: only a server knows this account, and it
/// was not asked.
pub const NEEDS_NETWORK: &str = "needs-network";
/// The code of an error that says: the files of this machine were not read to
/// their end, and the account is not in what was read.
pub const NOT_ALL_READ: &str = "not-all-read";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Users,
    Groups,
}

impl Kind {
    pub fn parse(s: &str) -> Option<Kind> {
        match s {
            "user" => Some(Kind::Users),
            "group" => Some(Kind::Groups),
            _ => None,
        }
    }
}

/// What `list` found.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Accounts {
    /// `(id, name)`, sorted by name (by its bytes) and then by id, none
    /// twice.
    pub rows: Vec<(u32, Text)>,
    /// These are all: with `ask` all the system gives, without it all the
    /// files hold. False: the limit or the time was over, or the reading
    /// failed on the way.
    pub complete: bool,
    /// The system's configuration names more than the files for accounts of
    /// this kind (module text). Also true when the configuration could not be
    /// read.
    pub elsewhere: bool,
}

/// Who this process is.
#[derive(Clone, Debug, PartialEq)]
pub struct Own {
    /// The user whose rights it has (the effective one).
    pub uid: u32,
    /// It may give an entry to another user. What is looked at is that the
    /// user is 0, and nothing else: a process that has the right in another
    /// way, or a user 0 that has not (in a container), learns it from the
    /// job.
    pub may_give: bool,
    /// The groups it is in, the effective one among them, sorted. The owner
    /// of an entry can give it to each of these.
    pub groups: Vec<u32>,
}

#[cfg(not(unix))]
fn unsupported(what: &str) -> Error {
    Error::new(Code::Unsupported).with_detail(what)
}

fn needs_network(why: &str) -> Error {
    Error::new(Code::Other(NEEDS_NETWORK)).with_detail(why)
}

/// What a lookup is about.
#[derive(Clone, PartialEq, Eq, Debug)]
enum Key {
    #[cfg(unix)]
    Name(Kind, u32),
    #[cfg(unix)]
    Id(Kind, Vec<u8>),
    #[cfg(windows)]
    Sid(Vec<u8>),
    #[cfg(test)]
    Test(u32),
}

#[derive(Clone, PartialEq, Debug)]
enum Answer {
    Name(Text),
    #[cfg(unix)]
    Id(u32),
}

/// One lookup that goes on.
struct Lookup {
    key: Key,
    /// Some: it ended.
    answer: Mutex<Option<Result<Option<Answer>>>>,
    news: Condvar,
}

/// The lookups of the process that go on.
static LOOKUPS: (Mutex<Vec<Arc<Lookup>>>, Condvar) = (Mutex::new(Vec::new()), Condvar::new());

/// What `work` answers to the question `key`, from a thread of its own;
/// `timed-out` when that takes longer than `timeout` (module text, "Time").
fn on_thread<F>(key: Key, timeout: Duration, work: F) -> Result<Option<Answer>>
where
    F: FnOnce() -> Result<Option<Answer>> + Send + 'static,
{
    let began = Instant::now();
    let left = || timeout.saturating_sub(began.elapsed());
    let late = || Error::new(Code::TimedOut).with_detail("the system's lookup of accounts");
    let (all, free) = &LOOKUPS;
    let one = {
        let mut running = lock(all);
        loop {
            if let Some(one) = running.iter().find(|one| one.key == key) {
                break one.clone();
            }
            if running.len() < MAX_LOOKUPS {
                let one = Arc::new(Lookup { key, answer: Mutex::new(None), news: Condvar::new() });
                let held = one.clone();
                crate::sys::spawn("account", move || {
                    let found = std::panic::catch_unwind(std::panic::AssertUnwindSafe(work));
                    // (off the list first: who comes from now on asks anew)
                    lock(all).retain(|other| !Arc::ptr_eq(other, &held));
                    free.notify_all();
                    *lock(&held.answer) = Some(found.unwrap_or_else(|_| Err(Error::new(Code::Internal))));
                    held.news.notify_all();
                })
                .map_err(|e| Error::from_io_bare(&e))?;
                running.push(one.clone());
                break one;
            }
            let wait = left();
            if wait.is_zero() {
                return Err(late());
            }
            running = free.wait_timeout(running, wait).unwrap_or_else(|p| p.into_inner()).0;
        }
    };
    let mut answer = lock(&one.answer);
    loop {
        if let Some(found) = &*answer {
            return found.clone();
        }
        let wait = left();
        if wait.is_zero() {
            return Err(late());
        }
        answer = one.news.wait_timeout(answer, wait).unwrap_or_else(|p| p.into_inner()).0;
    }
}

/// One enumeration that goes on.
#[cfg(unix)]
struct Run {
    kind: Kind,
    state: Mutex<RunState>,
    news: Condvar,
}

#[cfg(unix)]
#[derive(Default)]
struct RunState {
    rows: Vec<(u32, Text)>,
    /// Some: it ended; true: with everything.
    ended: Option<bool>,
    /// Bytes of the names.
    names: usize,
    /// Callers that wait.
    waiting: usize,
    /// The thread saw that nobody waits, and is on its way out.
    leaves: bool,
}

/// The one enumeration of the process.
#[cfg(unix)]
static ONE: (Mutex<Option<Arc<Run>>>, Condvar) = (Mutex::new(None), Condvar::new());

/// Held by every test that comes to what this module keeps for the whole
/// process: the enumeration (`ONE`) and the tables of the files
/// (`files::KEPT`). `files::read` uses the tables, and so do `name`, `id` and
/// `list` without `ask`, `local_name` and the owner names of a listing of this
/// machine.
#[cfg(all(test, unix))]
pub(crate) static TURN: Mutex<()> = Mutex::new(());

/// What gives the rows one after another to a function that says whether to
/// go on; the answer is true when it came to the end.
#[cfg(unix)]
type Source = fn(bool, &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool>;

/// The accounts of `kind`, at most `limit` of them, read in at most
/// `timeout`; `ask`: from the system, else from the files (module text).
/// Blocks so long.
#[cfg(unix)]
pub fn list(kind: Kind, limit: usize, timeout: Duration, ask: bool) -> Result<Accounts> {
    let mut all = if ask {
        list_from(kind, limit, timeout, crate::sys::unix::each_account)?
    } else {
        let table = files::read(kind, timeout)?;
        sorted(table.rows.clone(), limit, table.is_whole())
    };
    all.elsewhere = files::elsewhere(kind);
    Ok(all)
}

/// `rows` as `Accounts::rows` has them, at most `limit`.
#[cfg(unix)]
fn sorted(mut rows: Vec<(u32, Text)>, limit: usize, complete: bool) -> Accounts {
    let limit = limit.min(MAX_ROWS);
    let complete = complete && rows.len() <= limit;
    rows.truncate(limit);
    rows.sort_by(|a, b| a.1.as_bytes().cmp(b.1.as_bytes()).then(a.0.cmp(&b.0)));
    rows.dedup();
    Accounts { rows, complete, elsewhere: false }
}

#[cfg(not(unix))]
pub fn list(_kind: Kind, _limit: usize, _timeout: Duration, _ask: bool) -> Result<Accounts> {
    Err(unsupported("a list of accounts"))
}

#[cfg(unix)]
fn list_from(kind: Kind, limit: usize, timeout: Duration, source: Source) -> Result<Accounts> {
    let began = Instant::now();
    let left = || timeout.saturating_sub(began.elapsed());
    let limit = limit.min(MAX_ROWS);
    let run = {
        let (one, free) = &ONE;
        let mut one = lock(one);
        loop {
            match &*one {
                None => {
                    let run = Arc::new(Run { kind, state: Mutex::new(RunState { waiting: 1, ..RunState::default() }), news: Condvar::new() });
                    *one = Some(run.clone());
                    let held = run.clone();
                    if let Err(e) = crate::sys::spawn("accounts", move || enumerate(&held, source)) {
                        *one = None;
                        return Err(Error::from_io_bare(&e));
                    }
                    break run;
                }
                Some(run) if run.kind == kind => {
                    let mut state = lock(&run.state);
                    if state.ended.is_none() && !state.leaves {
                        state.waiting += 1;
                        drop(state);
                        break run.clone();
                    }
                }
                Some(_) => {}
            }
            let wait = left();
            if wait.is_zero() {
                drop(one);
                // (its turn did not come: what is known without the system)
                let table = files::read(kind, Duration::from_secs(1)).unwrap_or_default();
                return Ok(sorted(table.rows.clone(), limit, false));
            }
            one = free.wait_timeout(one, wait).unwrap_or_else(|p| p.into_inner()).0;
        }
    };
    let mut state = lock(&run.state);
    while state.ended.is_none() && state.rows.len() <= limit {
        let wait = left();
        if wait.is_zero() {
            break;
        }
        state = run.news.wait_timeout(state, wait).unwrap_or_else(|p| p.into_inner()).0;
    }
    state.waiting -= 1;
    // (one more than the limit, so that it is known that there are more)
    let rows = state.rows[..state.rows.len().min(limit + 1)].to_vec();
    let complete = state.ended == Some(true);
    drop(state);
    Ok(sorted(rows, limit, complete))
}

/// The work of the thread.
#[cfg(unix)]
fn enumerate(run: &Arc<Run>, source: Source) {
    let read = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        source(run.kind == Kind::Groups, &mut |id, name| {
            let mut state = lock(&run.state);
            state.names += name.len();
            if state.waiting == 0 || state.rows.len() > MAX_ROWS || state.names > MAX_NAMES {
                state.leaves = true;
                return false;
            }
            state.rows.push((id, Text::from_bytes(name)));
            // (every row a wake would be slow)
            if state.rows.len() % 256 == 0 {
                run.news.notify_all();
            }
            true
        })
    }));
    lock(&run.state).ended = Some(matches!(read, Ok(Ok(true))));
    run.news.notify_all();
    let (one, free) = &ONE;
    *lock(one) = None;
    free.notify_all();
}

/// The name of the user or group `id`; None: it has none. Without `ask` from
/// the files, and `needs-network` for one they do not hold; with it from the
/// system (module text).
#[cfg(unix)]
pub fn name(kind: Kind, id: u32, ask: bool, timeout: Duration) -> Result<Option<Text>> {
    if !ask {
        let table = files::read(kind, timeout)?;
        return table.name(id).cloned().map(Some).ok_or_else(|| not_in_files(kind, table.end));
    }
    let found = on_thread(Key::Name(kind, id), timeout, move || {
        let found = crate::sys::unix::account_name(kind == Kind::Groups, id).map_err(|e| Error::from_io_bare(&e))?;
        Ok(found.map(|name| Answer::Name(Text::from_bytes(&name))))
    })?;
    Ok(found.and_then(|found| if let Answer::Name(name) = found { Some(name) } else { None }))
}

/// The name of a user or group for a listing: from the files, and nobody else
/// is ever asked. None: they do not hold it.
#[cfg(unix)]
pub fn local_name(kind: Kind, id: u32) -> Option<Text> {
    name(kind, id, false, Duration::from_secs(5)).ok().flatten()
}

#[cfg(unix)]
fn not_in_files(kind: Kind, end: files::End) -> Error {
    let file = match kind {
        Kind::Users => "/etc/passwd",
        Kind::Groups => "/etc/group",
    };
    match end {
        files::End::All => needs_network(&format!("{file} does not hold it")),
        files::End::Time => Error::new(Code::TimedOut).with_detail(&format!("{file} was not read to its end")),
        files::End::Bound | files::End::Broken => {
            Error::new(Code::Other(NOT_ALL_READ)).with_detail(&format!("not all of {file} was read, and what was read does not hold it"))
        }
    }
}

/// The number of the user or group called `name`; None: there is none.
/// `ask` as for `name`.
#[cfg(unix)]
pub fn id(kind: Kind, name: &Text, ask: bool, timeout: Duration) -> Result<Option<u32>> {
    // (a text that is no name of this system is the name of nobody)
    let Some(bytes) = name.to_bytes() else { return Ok(None) };
    if bytes.contains(&0) {
        return Err(Error::new(Code::InvalidArgument).with_detail("a name with a NUL character"));
    }
    if !ask {
        let table = files::read(kind, timeout)?;
        return table.id(name).map(Some).ok_or_else(|| not_in_files(kind, table.end));
    }
    let found = on_thread(Key::Id(kind, bytes.clone()), timeout, move || {
        let found = crate::sys::unix::account_id(kind == Kind::Groups, &bytes).map_err(|e| Error::from_io_bare(&e))?;
        Ok(found.map(Answer::Id))
    })?;
    Ok(found.and_then(|found| if let Answer::Id(id) = found { Some(id) } else { None }))
}

#[cfg(not(unix))]
pub fn id(_kind: Kind, _name: &Text, _ask: bool, _timeout: Duration) -> Result<Option<u32>> {
    Err(unsupported("an account by its name"))
}

#[cfg(unix)]
pub fn own() -> Result<Own> {
    use crate::sys::unix;
    let mut groups = unix::own_groups().map_err(|e| Error::from_io_bare(&e))?;
    groups.push(unix::egid());
    groups.sort_unstable();
    groups.dedup();
    let uid = unix::euid();
    Ok(Own { uid, may_give: uid == 0, groups })
}

#[cfg(not(unix))]
pub fn own() -> Result<Own> {
    Err(unsupported("the numbers of the user"))
}

/// The identifiers that are the same on every machine and whose names the
/// system has in itself: Microsoft Learn, "Well-known SIDs", and "Security
/// identifiers". Left out are those only a domain has a name for, those of
/// services, packages and virtual machines, which are made on each machine
/// (but one: the owner of the system's own files), and those Windows 11 has no
/// name for.
#[cfg(any(windows, test))]
const WELL_KNOWN: &[&str] = &[
    // nobody, everyone, local, the console
    "S-1-0-0",
    "S-1-1-0",
    "S-1-2-0",
    "S-1-2-1",
    // the creator, its group, the same of a server, the rights of the owner
    "S-1-3-0",
    "S-1-3-1",
    "S-1-3-2",
    "S-1-3-3",
    "S-1-3-4",
    // how somebody logged on
    "S-1-5-1",
    "S-1-5-2",
    "S-1-5-3",
    "S-1-5-4",
    "S-1-5-6",
    "S-1-5-7",
    "S-1-5-8",
    "S-1-5-9",
    "S-1-5-10",
    "S-1-5-11",
    "S-1-5-12",
    "S-1-5-13",
    "S-1-5-14",
    "S-1-5-15",
    "S-1-5-17",
    // the system, the two accounts for services
    "S-1-5-18",
    "S-1-5-19",
    "S-1-5-20",
    "S-1-5-33",
    "S-1-5-113",
    "S-1-5-114",
    "S-1-5-64-10",
    "S-1-5-64-14",
    "S-1-5-64-21",
    // the groups every machine has
    "S-1-5-32-544",
    "S-1-5-32-545",
    "S-1-5-32-546",
    "S-1-5-32-547",
    "S-1-5-32-551",
    "S-1-5-32-552",
    "S-1-5-32-555",
    "S-1-5-32-556",
    "S-1-5-32-558",
    "S-1-5-32-559",
    "S-1-5-32-562",
    "S-1-5-32-568",
    "S-1-5-32-569",
    "S-1-5-32-573",
    "S-1-5-32-578",
    "S-1-5-32-579",
    "S-1-5-32-580",
    "S-1-5-32-581",
    "S-1-5-32-583",
    // all services, and the one that owns the files of the system
    "S-1-5-80-0",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
    // packages of apps
    "S-1-15-2-1",
    "S-1-15-2-2",
    // integrity levels
    "S-1-16-0",
    "S-1-16-4096",
    "S-1-16-8192",
    "S-1-16-8448",
    "S-1-16-12288",
    "S-1-16-16384",
];

/// Is the identifier `sid` one whose name this machine gives by itself: one
/// of `WELL_KNOWN`, or an account of the machine `machine` (its identifier;
/// the accounts add a number)?
#[cfg(any(windows, test))]
fn windows_here(sid: &str, machine: impl FnOnce() -> Option<String>) -> bool {
    WELL_KNOWN.contains(&sid)
        || (sid.starts_with("S-1-5-21-")
            && machine().is_some_and(|m| sid.strip_prefix(&m).is_some_and(|rest| rest.is_empty() || (rest.starts_with('-') && !rest[1..].contains('-')))))
}

/// The name of the account with the identifier `sid`, `DOMAIN\name` where it
/// has a domain; None: nobody knows it. `ask`: a server may be asked. Without
/// it, `needs-network` for an identifier this machine does not name by itself
/// (module text). Waits for `timeout` at the most.
#[cfg(windows)]
pub fn windows_name(sid: &Text, ask: bool, timeout: Duration) -> Result<Option<Text>> {
    use crate::sys::windows as win;
    let bad = || Error::new(Code::InvalidArgument).with_detail("no security identifier");
    let said = sid.to_str().ok_or_else(bad)?;
    let bytes = win::sid_from_text(said).ok_or_else(bad)?;
    let said = win::sid_text(&bytes).ok_or_else(bad)?;
    if !ask && !windows_here(&said, win::machine_sid) {
        return Err(needs_network("this machine alone does not know the name of this account"));
    }
    let found = on_thread(Key::Sid(bytes.clone()), timeout, move || {
        Ok(win::sid_name(&bytes).map_err(|e| Error::from_io_bare(&e))?.map(Answer::Name))
    })?;
    Ok(found.map(|Answer::Name(name)| name))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn which_identifiers_are_of_this_machine() {
        let machine = || Some("S-1-5-21-1-2-3".to_string());
        for (sid, here) in [
            ("S-1-1-0", true),
            ("S-1-3-0", true),
            ("S-1-3-9", false),
            ("S-1-0-1", false),
            ("S-1-5-18", true),
            ("S-1-5-5-0-1234", false),
            ("S-1-5-99", false),
            ("S-1-5-32-544", true),
            ("S-1-5-32-999", false),
            ("S-1-5-32", false),
            ("S-1-5-80-0", true),
            ("S-1-5-80-1-2-3-4-5", false),
            ("S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464", true),
            ("S-1-5-82-1-2-3-4-5", false),
            ("S-1-5-83-1-1-2-3-4", false),
            ("S-1-5-90-0-1", false),
            ("S-1-5-96-0-1", false),
            ("S-1-16-8192", true),
            ("S-1-16-8193", false),
            ("S-1-15-2-1", true),
            ("S-1-15-2-1-2", false),
            ("S-1-15-3-1", false),
            ("S-1-5-21-1-2-3-500", true),
            ("S-1-5-21-1-2-3", true),
            ("S-1-5-21-1-2-31-500", false),
            ("S-1-5-21-1-2-3-4-500", false),
            ("S-1-5-21-9-9-9-500", false),
            ("S-1-5-21", false),
            ("S-1-12-1-1-2-3-4", false),
            ("S-1-5", false),
            ("", false),
        ] {
            assert_eq!(windows_here(sid, machine), here, "{sid}");
        }
        assert!(!windows_here("S-1-5-21-1-2-3-500", || None));
        // (the machine is asked for its own only when that is the question)
        assert!(windows_here("S-1-5-32-544", || panic!("not needed")));
        assert!(!windows_here("S-1-12-1-1-2-3-4", || panic!("not needed")));
    }

    /// A question that is not answered costs each caller its time, callers
    /// with the same question share a thread, and there are never more
    /// threads than `MAX_LOOKUPS`.
    #[test]
    fn a_lookup_ends_when_its_time_is_over() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        static ON: AtomicUsize = AtomicUsize::new(0);
        let go = Arc::new((Mutex::new(false), Condvar::new()));
        let ask = |key: u32, ms: u64| {
            let go = go.clone();
            let began = Instant::now();
            let found = on_thread(Key::Test(key), Duration::from_millis(ms), move || {
                ON.fetch_add(1, Ordering::SeqCst);
                let mut on = lock(&go.0);
                while !*on {
                    on = go.1.wait(on).unwrap();
                }
                Ok((key != 3).then(|| Answer::Name(Text::from(key.to_string()))))
            });
            assert!(began.elapsed() >= Duration::from_millis(ms) || found.is_ok());
            found
        };
        let late = |found: Result<Option<Answer>>| assert_eq!(found.unwrap_err().code, Code::TimedOut);
        for _ in 0..3 {
            late(ask(0, 20));
        }
        let mine = || lock(&LOOKUPS.0).iter().filter(|one| matches!(one.key, Key::Test(_))).count();
        assert_eq!(mine(), 1, "one question, one thread");
        std::thread::scope(|s| {
            for i in 0..12 {
                s.spawn(move || late(ask(i % 6, 60)));
            }
        });
        // (another test of this module may have one of the threads)
        let on = ON.load(Ordering::SeqCst);
        assert!((1..=MAX_LOOKUPS).contains(&on), "{on} threads");
        assert!(lock(&LOOKUPS.0).len() <= MAX_LOOKUPS);
        // a caller that waits longer has the answer of the thread that hung
        std::thread::scope(|s| {
            let slow = s.spawn(|| ask(0, 60_000));
            std::thread::sleep(Duration::from_millis(20));
            *lock(&go.0) = true;
            go.1.notify_all();
            assert_eq!(slow.join().unwrap(), Ok(Some(Answer::Name(Text::from("0")))));
        });
        assert_eq!(ask(3, 60_000), Ok(None));
        assert_eq!(ask(7, 60_000), Ok(Some(Answer::Name(Text::from("7")))));
        let broken = on_thread(Key::Test(8), Duration::from_secs(60), || panic!("a test"));
        assert_eq!(broken.unwrap_err().code, Code::Internal);
        // (the other threads that hung end now, each in its time)
        let until = Instant::now() + Duration::from_secs(20);
        while mine() != 0 {
            assert!(Instant::now() < until, "a place is not given back");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[cfg(windows)]
    #[test]
    fn names_of_identifiers() {
        const LONG: Duration = Duration::from_secs(30);
        let name = |sid: &str| windows_name(&Text::from(sid), false, LONG);
        // (the words are in the language of the system)
        for sid in WELL_KNOWN.iter().chain(&["s-1-5-32-545"]) {
            let said = name(sid).unwrap().unwrap_or_default();
            // (an older system, or a smaller one, has not every group)
            assert!(!said.is_empty() || sid.starts_with("S-1-5-32-"), "{sid}");
        }
        assert!(name("S-1-5-32-544").unwrap().is_some());
        let machine = crate::sys::windows::machine_sid().unwrap();
        assert!(machine.starts_with("S-1-5-21-"), "{machine}");
        // (the first account of every machine)
        let first = name(&format!("{machine}-500")).unwrap().unwrap();
        assert!(first.to_string_lossy().contains('\\'), "{first:?}");
        // one of another machine: nobody is asked
        for sid in ["S-1-5-21-1-2-3-500", "S-1-12-1-1-2-3-4", "S-1-5-80-1-2-3-4-5", "S-1-5-32-9999", "S-1-15-3-1"] {
            assert_eq!(name(sid).unwrap_err().code.as_str(), NEEDS_NETWORK, "{sid}");
        }
        for sid in ["", "S-1", "S-1-5-", "S-2-5-18", "S-1-5-x", "S-1-5-99999999999", "S-1-5-18 "] {
            assert_eq!(name(sid).unwrap_err().code, Code::InvalidArgument, "{sid:?}");
        }
        assert_eq!(name(&format!("S-1-5{}", "-1".repeat(16))).unwrap_err().code, Code::InvalidArgument);
        for call in [list(Kind::Users, 9, LONG, false).err(), id(Kind::Users, &Text::from("x"), true, LONG).err(), own().err()] {
            assert_eq!(call.map(|e| e.code), Some(Code::Unsupported));
        }
    }

    /// An account of this machine that is not there: it is not known whether
    /// the system asks its domain then (module text, "Tests").
    #[cfg(windows)]
    #[test]
    #[ignore = "asks the system's account service"]
    fn asks_the_system_for_an_account_that_is_gone() {
        let machine = crate::sys::windows::machine_sid().unwrap();
        assert_eq!(windows_name(&Text::from(format!("{machine}-4294967290")), false, Duration::from_secs(30)).unwrap(), None);
    }

    #[cfg(unix)]
    mod unix {
        use super::*;
        use std::sync::atomic::{AtomicUsize, Ordering};

        const LONG: Duration = Duration::from_secs(30);

        /// Not in the file, not in what was read of it, and no time to read it
        /// are three answers.
        #[test]
        fn why_the_files_have_no_name() {
            use files::End;
            let _turn = lock(&TURN);
            let code = |end| not_in_files(Kind::Users, end).code.as_str().to_string();
            assert_eq!([End::All, End::Bound, End::Broken, End::Time].map(code), [NEEDS_NETWORK, NOT_ALL_READ, NOT_ALL_READ, "timed-out"]);
            assert_eq!(name(Kind::Users, 4_294_967_294, false, LONG).unwrap_err().code.as_str(), NEEDS_NETWORK);
        }

        /// Stands for a system that names the files and nothing else.
        fn as_the_files(groups: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool> {
            let table = files::read(if groups { Kind::Groups } else { Kind::Users }, LONG).map_err(|_| std::io::Error::from_raw_os_error(5))?;
            Ok(table.rows.iter().all(|(id, name)| each(*id, name.as_bytes())))
        }

        #[test]
        fn the_accounts_of_the_files_are_in_the_list() {
            let _turn = lock(&TURN);
            for kind in [Kind::Users, Kind::Groups] {
                let expected = files::read(kind, LONG).unwrap().rows.clone();
                assert!(!expected.is_empty());
                let (own, all) = (list(kind, MAX_ROWS, LONG, false).unwrap(), list_from(kind, MAX_ROWS, LONG, as_the_files).unwrap());
                assert!(own.complete && all.complete);
                assert_eq!(own.rows, all.rows);
                for (at, row) in expected.iter().enumerate() {
                    assert!(own.rows.contains(row), "{row:?}");
                    // (the first of a number, or of a name, is the one that is
                    // found)
                    if expected[..at].iter().all(|r| r.0 != row.0) {
                        assert_eq!(name(kind, row.0, false, LONG).unwrap().as_ref(), Some(&row.1));
                    }
                    if expected[..at].iter().all(|r| r.1 != row.1) {
                        assert_eq!(id(kind, &row.1, false, LONG).unwrap(), Some(row.0));
                    }
                }
                assert!(own.rows.windows(2).all(|w| (w[0].1.as_bytes(), w[0].0) < (w[1].1.as_bytes(), w[1].0)));
                assert!(own.rows.len() <= expected.len());
                // a limit
                for limit in [1, 0] {
                    for some in [list(kind, limit, LONG, false), list_from(kind, limit, LONG, as_the_files)] {
                        let some = some.unwrap();
                        assert_eq!((some.rows.len(), some.complete), (limit, false));
                    }
                }
                // (systems keep to the lower half)
                assert_eq!(name(kind, 3_999_999_999, false, LONG).unwrap_err().code.as_str(), NEEDS_NETWORK);
                assert_eq!(local_name(kind, 3_999_999_999), None);
            }
            for none in ["no-such-account-here", "", "a:b", "\u{4e2d}"] {
                assert_eq!(id(Kind::Users, &Text::from(none), false, LONG).unwrap_err().code.as_str(), NEEDS_NETWORK, "{none}");
            }
            // (refused before anybody is asked)
            for ask in [false, true] {
                assert_eq!(id(Kind::Users, &Text::from("a\0b"), ask, LONG).unwrap_err().code, Code::InvalidArgument);
            }
        }

        /// The calls of the system itself (module text, "Tests").
        #[test]
        #[ignore = "asks the system's account service"]
        fn asks_the_system_for_the_accounts_of_the_files() {
            let _turn = lock(&TURN);
            for kind in [Kind::Users, Kind::Groups] {
                let expected = files::read(kind, LONG).unwrap().rows.clone();
                assert!(!expected.is_empty());
                let all = list(kind, MAX_ROWS, LONG, true).unwrap();
                assert!(all.complete);
                assert_eq!(all.elsewhere, list(kind, MAX_ROWS, LONG, false).unwrap().elsewhere);
                for (at, row) in expected.iter().enumerate() {
                    assert!(all.rows.contains(row), "{row:?}");
                    // (the system finds the same one as the files)
                    if expected[..at].iter().all(|r| r.0 != row.0) {
                        assert_eq!(name(kind, row.0, true, LONG).unwrap().as_ref(), Some(&row.1));
                    }
                    if expected[..at].iter().all(|r| r.1 != row.1) {
                        assert_eq!(id(kind, &row.1, true, LONG).unwrap(), Some(row.0));
                    }
                }
                assert!(all.rows.windows(2).all(|w| (w[0].1.as_bytes(), w[0].0) < (w[1].1.as_bytes(), w[1].0)));
                for limit in [1, 0] {
                    let some = list(kind, limit, LONG, true).unwrap();
                    assert_eq!((some.rows.len(), some.complete), (limit, false));
                }
                assert_eq!(name(kind, 3_999_999_999, true, LONG).unwrap(), None);
            }
            for none in ["no-such-account-here", "", "a:b", "\u{4e2d}"] {
                assert_eq!(id(Kind::Users, &Text::from(none), true, LONG).unwrap(), None, "{none}");
            }
            assert_eq!(id(Kind::Users, &Text::from_bytes(b"no\xff"), true, LONG).unwrap(), None);
        }

        #[test]
        fn who_this_is() {
            let own = own().unwrap();
            assert_eq!((own.uid, own.may_give), (crate::sys::unix::euid(), crate::sys::unix::euid() == 0));
            assert!(own.groups.contains(&crate::sys::unix::egid()));
            assert!(own.groups.windows(2).all(|w| w[0] < w[1]));
        }

        #[test]
        fn odd_names_twice_and_a_failure() {
            let _turn = lock(&TURN);
            fn odd(groups: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool> {
                for (id, name) in [(7, &b"b\xff\x01"[..]), (1, b"b"), (7, b"b\xff\x01"), (2, b"a"), (1, b"a"), (4, b"")] {
                    each(id, name);
                }
                if groups { Err(std::io::Error::from_raw_os_error(5)) } else { Ok(true) }
            }
            let all = list_from(Kind::Users, 99, LONG, odd).unwrap();
            let rows: Vec<(u32, &[u8])> = all.rows.iter().map(|r| (r.0, r.1.as_bytes())).collect();
            assert_eq!(rows[..4], [(4, &b""[..]), (1, b"a"), (2, b"a"), (1, b"b")]);
            assert_eq!((rows.len(), rows[4].0, all.complete), (5, 7, true));
            assert_eq!(all.rows[4].1, Text::from_bytes(b"b\xff\x01"));
            // what was read before it failed
            let some = list_from(Kind::Groups, 99, LONG, odd).unwrap();
            assert_eq!((some.rows.len(), some.complete), (5, false));
            // names without end
            fn wide(_: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool> {
                Ok((0..30).all(|id| each(id, &vec![b'n'; MAX_NAMES / 10])))
            }
            let some = list_from(Kind::Users, 99, LONG, wide).unwrap();
            assert_eq!((some.rows.len(), some.complete), (10, false));
        }

        /// A service that does not answer costs each caller its time, and
        /// there is never a second enumeration beside the first.
        #[test]
        fn one_at_a_time_and_no_longer_than_asked() {
            let _turn = lock(&TURN);
            static RUNS: AtomicUsize = AtomicUsize::new(0);
            static MOST: AtomicUsize = AtomicUsize::new(0);
            static STARTED: AtomicUsize = AtomicUsize::new(0);
            fn slow(_: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool> {
                MOST.fetch_max(RUNS.fetch_add(1, Ordering::SeqCst) + 1, Ordering::SeqCst);
                STARTED.fetch_add(1, Ordering::SeqCst);
                let mut on = true;
                for id in 0.. {
                    on = on && each(id, format!("n{id}").as_bytes());
                    if !on {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(if id == 0 { 1 } else { 20 }));
                }
                RUNS.fetch_sub(1, Ordering::SeqCst);
                Ok(false)
            }
            let ask = |kind, ms| list_from(kind, 99_999, Duration::from_millis(ms), slow).unwrap();
            let some = std::thread::scope(|s| {
                let calls: Vec<_> = (0..6).map(|i| s.spawn(move || ask(if i % 2 == 0 { Kind::Users } else { Kind::Groups }, 300))).collect();
                calls.into_iter().map(|c| c.join().unwrap()).collect::<Vec<_>>()
            });
            assert!(some.iter().all(|a| !a.complete));
            // those that shared the one that ran have rows
            assert!(some.iter().filter(|a| !a.rows.is_empty()).count() >= 3);
            assert_eq!(MOST.load(Ordering::SeqCst), 1);
            // no time at all
            assert!(!list_from(Kind::Users, 9, Duration::ZERO, slow).unwrap().complete);
            // and the thread ends when nobody waits
            let began = Instant::now();
            while RUNS.load(Ordering::SeqCst) > 0 || lock(&ONE.0).is_some() {
                assert!(began.elapsed() < LONG, "the enumeration does not end");
                std::thread::sleep(Duration::from_millis(5));
            }
            assert!(STARTED.load(Ordering::SeqCst) >= 1);
            // the next one is a new one
            assert!(list_from(Kind::Users, MAX_ROWS, LONG, as_the_files).unwrap().complete);
        }

        /// A service that stops in the middle: who comes later has the rows
        /// it gave, also when nobody waited in between, and there is one
        /// thread all the time. Who wants the other kind has the files.
        #[test]
        fn rows_of_an_enumeration_that_hangs() {
            let _turn = lock(&TURN);
            static STARTED: AtomicUsize = AtomicUsize::new(0);
            static GO: (Mutex<bool>, Condvar) = (Mutex::new(false), Condvar::new());
            fn stuck(_: bool, each: &mut dyn FnMut(u32, &[u8]) -> bool) -> std::io::Result<bool> {
                STARTED.fetch_add(1, Ordering::SeqCst);
                let on = each(1, b"one") && each(2, b"two");
                let mut go = lock(&GO.0);
                while !*go {
                    go = GO.1.wait(go).unwrap();
                }
                drop(go);
                Ok(on && each(3, b"three"))
            }
            let ask = |kind, ms| list_from(kind, 99, Duration::from_millis(ms), stuck).unwrap();
            for _ in 0..3 {
                let some = ask(Kind::Users, 50);
                assert_eq!((some.rows, some.complete), (vec![(1, Text::from("one")), (2, Text::from("two"))], false));
            }
            let other = ask(Kind::Groups, 50);
            assert_eq!((other.rows, other.complete), (list(Kind::Groups, 99, LONG, false).unwrap().rows, false));
            assert_eq!(STARTED.load(Ordering::SeqCst), 1);
            // it goes on, and who waits then has all of it
            std::thread::scope(|s| {
                let last = s.spawn(|| ask(Kind::Users, 60_000));
                std::thread::sleep(Duration::from_millis(20));
                *lock(&GO.0) = true;
                GO.1.notify_all();
                let last = last.join().unwrap();
                assert_eq!((last.rows.len(), last.complete), (3, true));
            });
            assert_eq!(STARTED.load(Ordering::SeqCst), 1);
        }
    }
}

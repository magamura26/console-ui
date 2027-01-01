//! `Engine`: the providers, the event queue and the engine's threads.
//!
//! One engine serves one application. It is cheap to make and holds no
//! thread while nothing runs: a scan, a sort, a look at a folder's
//! modification time, a name lookup or a question to a drive each start a
//! thread (through `sys::spawn`) that ends with its work. `busy()` tells
//! whether any of that is still going on or an event waits, which is how
//! the caller knows when it may stop polling. A look at a folder's
//! modification time is the exception: it does not count (it may wait for
//! a share that went away as long as the network likes; see `listing.rs`).
//!
//! Threads at the most: one scan, one sort and one look per open listing,
//! one `names` worker, one per drive that is being asked (`roots.rs`), one
//! per session of a server while the names of its accounts are read
//! (`people.rs`), and short ones that free memory.
//!
//! Later phases hang their state here without a change to this file: the
//! job queue is the field `jobs` (`jobs::JobQueue`, phase 11), the temp
//! panels are `temp` (`temp::TempPanels`, phase 20), and a provider module
//! registers its provider in its `install` function, called from `new`.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, RwLock};

use crate::allow::Allowed;
use crate::error::{Code, Error, Result};
use crate::events::{lock, Event, Queue};
use crate::inode::Facts;
use crate::listing::{Listing, ListingOptions, Names};
use crate::local::LocalProvider;
use crate::location::Location;
use crate::people::Known;
use crate::provider::{open_dir_checked, Caps, Control, Dir, Entry, Provider, Reader};
use crate::roots::{Root, RootCache};
use crate::sniff::{self, Info};
use crate::text::Text;
use crate::{archive, askpass, compare, ftp, jobs, scpshell, secrets, sftp, sys, temp};

/// What every part of one engine shares. Modules of later phases get it in
/// `install` and keep an `Arc` of it.
pub struct Shared {
    pub events: Queue,
    active: AtomicUsize,
    providers: RwLock<HashMap<String, Arc<dyn Provider>>>,
    next_id: AtomicU64,
    pub(crate) names: Names,
    pub(crate) lookups: Worker,
    pub(crate) roots: RootCache,
    /// The lists of the temp panels (`temp.rs`).
    pub(crate) temp: temp::Panels,
    /// The results of compares and the plans made of them (`compare.rs`).
    pub(crate) compared: compare::Store,
    /// The open sessions of the sites (`sftp.rs`, `scpshell.rs`).
    pub(crate) sftp: sftp::Sessions,
    /// Those of `ftp.rs`.
    pub(crate) ftp: ftp::Sessions,
    /// The secret store (`secrets.rs`).
    pub(crate) secrets: secrets::Store,
    /// Threads of this engine that are running (`sys::spawn_in`).
    pub(crate) threads: Arc<AtomicUsize>,
}

impl Shared {
    /// A new id for a listing, a job or anything else an event names.
    /// Ids are never reused inside one engine and never 0.
    pub fn next_id(&self) -> u64 {
        self.next_id.fetch_add(1, Ordering::Relaxed)
    }

    /// Marks work as going on until the returned guard is dropped. Post the
    /// event that tells the result before the guard goes, so that `busy()`
    /// never says "nothing" while a result is on its way.
    pub fn working(self: &Arc<Self>) -> Working {
        self.active.fetch_add(1, Ordering::AcqRel);
        Working { shared: self.clone() }
    }

    /// Is any work going on, or does an event wait to be polled?
    pub fn busy(&self) -> bool {
        self.busy_but(0)
    }

    /// `busy`, with `resting` of the things that count as work left out
    /// (jobs that are stuck in one call: `jobs.rs`).
    pub fn busy_but(&self, resting: usize) -> bool {
        self.active.load(Ordering::Acquire) > resting || !self.events.is_empty()
    }

    /// Makes `provider` answer for its scheme. A later one replaces an
    /// earlier one of the same scheme.
    pub fn register(&self, provider: Arc<dyn Provider>) {
        let scheme = provider.scheme().to_string();
        match self.providers.write() {
            Ok(mut map) => map.insert(scheme, provider),
            Err(poisoned) => poisoned.into_inner().insert(scheme, provider),
        };
    }

    /// The provider of a scheme; `unsupported` when there is none.
    pub fn provider(&self, scheme: &str) -> Result<Arc<dyn Provider>> {
        let map = match self.providers.read() {
            Ok(map) => map,
            Err(poisoned) => poisoned.into_inner(),
        };
        map.get(scheme)
            .cloned()
            .ok_or_else(|| Error::new(Code::Unsupported).with_detail(format!("no provider for {scheme}:")))
    }

    /// The provider of a location, and the path to give it.
    pub fn resolve(&self, location: &Location) -> Result<(Arc<dyn Provider>, Text)> {
        match self.provider(&location.scheme) {
            Ok(p) => Ok((p, location.path.clone())),
            Err(e) => Err(e.with_path(&location.to_text())),
        }
    }

    /// Starts an engine thread that counts as work until it ends.
    pub fn spawn<F>(self: &Arc<Self>, name: &str, work: F) -> Result<()>
    where
        F: FnOnce() + Send + 'static,
    {
        let working = self.working();
        sys::spawn_in(name, None, &self.threads, move || {
            work();
            drop(working);
        })
        .map_err(|e| Error::from_io_bare(&e).with_detail("cannot start a thread"))
    }
}

/// See `Shared::working`.
pub struct Working {
    shared: Arc<Shared>,
}

impl Drop for Working {
    fn drop(&mut self) {
        self.shared.active.fetch_sub(1, Ordering::AcqRel);
    }
}

type Task = Box<dyn FnOnce() + Send + 'static>;

/// Small tasks, one after the other, on a thread that exists only while
/// there are tasks. For work that is short but may wait on a disk or a
/// directory service, so that it must not run on the caller's thread.
pub struct Worker {
    name: &'static str,
    state: Arc<Mutex<WorkerState>>,
}

#[derive(Default)]
struct WorkerState {
    tasks: VecDeque<(Task, Working)>,
    running: bool,
}

impl Worker {
    fn new(name: &'static str) -> Worker {
        Worker { name, state: Arc::new(Mutex::new(WorkerState::default())) }
    }

    /// Queues `task`. When no thread can be started the task is dropped
    /// and the error returned.
    pub fn submit<F>(&self, shared: &Arc<Shared>, task: F) -> Result<()>
    where
        F: FnOnce() + Send + 'static,
    {
        let start = {
            let mut st = lock(&self.state);
            st.tasks.push_back((Box::new(task), shared.working()));
            !std::mem::replace(&mut st.running, true)
        };
        if !start {
            return Ok(());
        }
        let state = self.state.clone();
        let run = move || loop {
            let next = {
                let mut st = lock(&state);
                let next = st.tasks.pop_front();
                if next.is_none() {
                    st.running = false;
                }
                next
            };
            let Some((task, working)) = next else { return };
            // a task that panics must not stop the ones behind it
            let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(task));
            drop(working);
        };
        match sys::spawn_in(self.name, None, &shared.threads, run) {
            Ok(()) => Ok(()),
            Err(e) => {
                let mut st = lock(&self.state);
                st.running = false;
                st.tasks.clear();
                Err(Error::from_io_bare(&e).with_detail("cannot start a thread"))
            }
        }
    }
}

pub struct Engine {
    shared: Arc<Shared>,
    /// The job queue (phase 11).
    pub jobs: jobs::JobQueue,
    /// The temp panels (phase 20).
    pub temp: temp::TempPanels,
    /// The sessions of the sites, SFTP, SCP and FTP. Dropping the engine ends them.
    pub sftp: sftp::Sites,
    /// The questions of each ssh that runs in a terminal (phase 31).
    pub asks: askpass::Asks,
    /// The secret store (phase 29). Dropping the engine locks it.
    pub secrets: secrets::Secrets,
}

impl Engine {
    pub fn new() -> Engine {
        let shared = Arc::new(Shared {
            events: Queue::new(),
            active: AtomicUsize::new(0),
            providers: RwLock::new(HashMap::new()),
            next_id: AtomicU64::new(1),
            names: Names::new(),
            lookups: Worker::new("names"),
            roots: RootCache::new(),
            temp: temp::Panels::default(),
            compared: compare::Store::default(),
            sftp: sftp::Sessions::default(),
            ftp: ftp::Sessions::default(),
            secrets: secrets::Store::default(),
            threads: Arc::new(AtomicUsize::new(0)),
        });
        shared.register(Arc::new(LocalProvider::new()));
        archive::install(&shared);
        temp::install(&shared);
        sftp::install(&shared);
        ftp::install(&shared);
        scpshell::install(&shared);
        Engine {
            jobs: jobs::JobQueue::new(&shared),
            temp: temp::TempPanels::new(&shared),
            sftp: sftp::Sites::new(&shared),
            asks: askpass::Asks::new(&shared.secrets),
            secrets: secrets::Secrets::new(&shared.secrets),
            shared,
        }
    }

    pub fn shared(&self) -> &Arc<Shared> {
        &self.shared
    }

    /// Threads of this engine that are running now: jobs, scans, looks
    /// and the like. (`sys::live_threads` counts those of every engine of
    /// the process.)
    pub fn threads(&self) -> usize {
        self.shared.threads.load(Ordering::Acquire)
    }

    /// The events posted since the last call (see `events.rs`).
    pub fn poll(&self) -> Vec<Event> {
        self.shared.events.drain()
    }

    /// See `Shared::busy`. A job that is stuck in one call of the system
    /// does not count (`jobs::STUCK_AFTER`).
    pub fn busy(&self) -> bool {
        self.shared.busy_but(self.jobs.stuck())
    }

    /// The entry at `location`. Blocks while the provider answers.
    /// `away`: the links that lead away from this machine and may be passed
    /// (`allow.rs`). Any other one on the way (and, with `follow`, at the
    /// last name) is the error `network-link` with that link and its text
    /// (`Provider::stat_checked`).
    pub fn stat(&self, location: &Location, follow: bool, away: &Allowed) -> Result<Entry> {
        let (provider, path) = self.shared.resolve(location)?;
        provider.stat_checked(&path, follow, away, &Control::new())
    }

    /// What is known of the owner `uid` and the group `gid` of an entry at
    /// `location`, and of what the account that is logged in may do with an
    /// entry of the mode `mode`: for a place on a server (`people.rs`), and
    /// nothing for any other. Nobody on this machine is asked for a name.
    /// Blocks while the names are read, the first time in a session.
    pub fn people(&self, location: &Location, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>) -> Result<Known> {
        self.people_as(location, uid, gid, mode, true)
    }

    /// `people` with what is known at this moment: asks the server nothing and
    /// waits for nobody.
    pub fn people_now(&self, location: &Location, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>) -> Result<Known> {
        self.people_as(location, uid, gid, mode, false)
    }

    fn people_as(&self, location: &Location, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>, wait: bool) -> Result<Known> {
        let (provider, path) = self.shared.resolve(location)?;
        let Some(people) = provider.people(&path) else { return Ok(Known::default()) };
        if wait {
            people.settle(&self.shared);
        }
        Ok(people.known(uid, gid, mode))
    }

    /// What the place of `location` has and can do (`provider::Caps`), as
    /// its provider says: a caller tells by it which fields of an entry
    /// mean something there (the Windows attribute bits only with
    /// `Caps::WIN_ATTRS`).
    pub fn caps(&self, location: &Location) -> Result<Caps> {
        let (provider, path) = self.shared.resolve(location)?;
        Ok(provider.caps_at(&path))
    }

    /// The names in the folder `location`, and what its place can do: what
    /// `rename::plan` wants to know of the place. Blocks while the provider
    /// lists. `away`: as for `stat`.
    pub fn names(&self, location: &Location, away: &Allowed, ctl: &Control) -> Result<(Vec<Text>, Caps)> {
        // (a folder without entries may ask for the time nowhere else)
        ctl.check()?;
        let (provider, path) = self.shared.resolve(location)?;
        let mut names = Vec::new();
        provider.list_checked(&path, away, ctl, &mut |entry| {
            ctl.check()?;
            names.push(entry.name);
            Ok(())
        })?;
        Ok((names, provider.caps_at(&path)))
    }

    /// A reader for a viewer (`Provider::open_view_checked`). Blocks while
    /// the provider opens the file. `away`: as for `stat`; the reader keeps
    /// to it for every block it reads.
    pub fn reader(&self, location: &Location, away: &Allowed) -> Result<Box<dyn Reader>> {
        let (provider, path) = self.shared.resolve(location)?;
        provider.open_view_checked(&path, away, &Control::new())
    }

    /// The text the link at `location` holds, read from the link itself:
    /// the link is not followed and nothing is asked of the place it names.
    /// The text is data somebody else chose; it is no path to open. `away`:
    /// as for `stat`, for the names before the last one. `invalid-argument`
    /// for an entry that is no link.
    pub fn link_text(&self, location: &Location, away: &Allowed) -> Result<Text> {
        let (provider, path) = self.shared.resolve(location)?;
        provider.read_link_checked(&path, away, &Control::new())
    }

    /// The folder of the entry at `location` and its name in it, by the
    /// checked walk, for a question to the entry itself.
    fn folder_of(&self, location: &Location, away: &Allowed, ctl: &Control) -> Result<(Box<dyn Dir>, Text)> {
        let (place, away) = self.temp.place(location, away)?;
        let parent = place
            .parent()
            .filter(|_| !place.is_root())
            .ok_or_else(|| Error::new(Code::InvalidArgument).with_path(&location.to_text()).with_detail("a root is no entry of a folder"))?;
        let (provider, path) = self.shared.resolve(&parent)?;
        Ok((open_dir_checked(&provider, &path, &away, ctl)?, place.name()))
    }

    /// The inode flags of the entry at `location` (`inode.rs`); None: it has
    /// none, because of what it is, of its file system or of the system.
    /// Blocks. `away`: as for `stat`.
    pub fn inode_flags(&self, location: &Location, follow: bool, away: &Allowed) -> Result<Option<Facts>> {
        let ctl = Control::new();
        let (dir, name) = self.folder_of(location, away, &ctl)?;
        dir.inode_flags(&name, follow, &ctl)
    }

    /// The security identifier of the owner of the entry at `location`, as a
    /// text; None where an owner is a number (`Stat::uid`) or is not known.
    /// Read from the entry: no name is looked up. Blocks. `away`: as for
    /// `stat`.
    pub fn owner(&self, location: &Location, follow: bool, away: &Allowed) -> Result<Option<Text>> {
        let ctl = Control::new();
        let (dir, name) = self.folder_of(location, away, &ctl)?;
        dir.owner_sid(&name, follow, &ctl)
    }

    /// What kind of file the entry at `location` is (`sniff.rs`): from its
    /// facts, for a link from its text, for a file from its first bytes.
    /// Blocks. `away`: as for `stat`. An entry that the system does not let
    /// this user look at, or that another program has for itself, is no error
    /// here: its kind is `unreadable`, and `detail` the code of the error. A
    /// file of a file system the kernel makes up (`/proc`), which has the size
    /// 0 and all the same something to read, is `special`; it is not read,
    /// because some of them wait for news.
    pub fn info(&self, location: &Location, follow: bool, away: &Allowed, ctl: &Control) -> Result<Info> {
        let (provider, path) = self.shared.resolve(location)?;
        let unreadable = |e: &Error| Info { kind: "unreadable", detail: e.code.as_str().to_string() };
        let entry = match provider.stat_checked(&path, follow, away, ctl) {
            Err(e) if !e.leads_away() && matches!(e.code, Code::Permission | Code::Busy) => return Ok(unreadable(&e)),
            other => other?,
        };
        if let Some(mut info) = sniff::of_entry(&entry) {
            #[cfg(target_os = "linux")]
            if info.kind == "empty" && location.scheme == crate::location::LOCAL {
                let dev = entry.stat.as_ref().and_then(|st| st.dev);
                if crate::mounts::Mounts::read().is_kernel(dev) {
                    info = Info { kind: "special", detail: "made when it is read".to_string() };
                }
            }
            if entry.is_link() {
                match provider.read_link_checked(&path, away, ctl) {
                    Ok(text) => info.detail = sniff::line(&text.to_string_lossy()),
                    Err(e) if e.leads_away() => return Err(e),
                    Err(_) => {}
                }
            }
            return Ok(info);
        }
        let read = || -> Result<(Vec<u8>, bool)> {
            let mut reader = provider.open_view_checked(&path, away, ctl)?;
            let mut head = vec![0u8; sniff::HEAD];
            let mut len = 0;
            while len < head.len() {
                ctl.check()?;
                match reader.read_at(len as u64, &mut head[len..])? {
                    0 => break,
                    n => len += n.min(head.len() - len),
                }
            }
            head.truncate(len);
            let whole = len < sniff::HEAD || reader.size() == Some(len as u64);
            Ok((head, whole))
        };
        match read() {
            Ok((head, whole)) => Ok(sniff::of_bytes(&head, whole)),
            Err(e) if e.leads_away() || matches!(e.code, Code::Cancelled | Code::TimedOut) => Err(e),
            Err(e) => Ok(unreadable(&e)),
        }
    }

    /// Why the place `location` counts as one of another machine, one of
    /// `provider::reason`; None: it is on this one. By its text and the
    /// tables of this machine (drive letters, mounts): nothing is asked of
    /// the place, and a link on the way is not seen, so None says only that
    /// the text names a place here. A row of a temp panel is the place it
    /// stands for, an archive the one of its file.
    ///
    /// `links`: the links on the way are gone by as well, and one at the end,
    /// as far as they stay on this machine. The answer is then the reason of
    /// the first that leads away from it. This asks the disks of this machine,
    /// so it may wait for one, and never the place such a link leads to. A
    /// way that ends where nothing is (`not-found`, `not-a-directory`) ends on
    /// this machine, too: None. One that ends in any other error is
    /// `unknown`, the bound below among them: the system may go on where
    /// this walk stops. The work has a bound:
    /// 40 links (63 on Windows) and 4096 names, each a few calls of the
    /// system. The time has none, because a call that waits for a disk cannot
    /// be stopped: who cannot wait asks on a thread and stops waiting for it.
    pub fn away_reason(&self, location: &Location, links: bool) -> Result<Option<&'static str>> {
        self.temp.away_reason(location, links)
    }

    /// Starts to list the folder at `location`; returns at once.
    pub fn listing(&self, location: &Location, options: ListingOptions) -> Result<Listing> {
        let (provider, path) = self.shared.resolve(location)?;
        Listing::start(&self.shared, provider, location.clone(), path, options)
    }

    /// Drives and mount points as far as they are known; returns at once.
    /// With `refresh` the facts that need a look at the medium (label, size,
    /// free room) are asked for again on engine threads, of the drives of
    /// this machine only, and the event `("roots", 0)` says when one of
    /// them changed. A network drive or mount is listed with its place and
    /// kind and is asked only when `also` names its root: for one the user
    /// entered (`roots.rs`).
    pub fn roots(&self, refresh: bool, also: &[Location]) -> Vec<Root> {
        crate::roots::roots(&self.shared, refresh, also)
    }
}

impl Default for Engine {
    fn default() -> Engine {
        Engine::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;
    use std::time::{Duration, Instant};

    pub(crate) fn wait_idle(shared: &Arc<Shared>) {
        let began = Instant::now();
        while shared.active.load(Ordering::Acquire) > 0 {
            assert!(began.elapsed() < Duration::from_secs(20), "the engine does not get idle");
            std::thread::sleep(Duration::from_millis(2));
        }
    }

    /// Too late is too late, also for a folder that has nothing to list.
    #[test]
    fn names_in_no_time() {
        let t = crate::testutil::TempTree::new("engine-names");
        t.dir("empty");
        t.dir("one/entry");
        let engine = Engine::new();
        let stopped = Control::new();
        stopped.cancel();
        for (ctl, code) in [(Control::with_timeout(Duration::ZERO), Code::TimedOut), (stopped, Code::Cancelled)] {
            for (dir, len) in [("empty", 0), ("one", 1)] {
                let place = t.location().join(&Text::from(dir)).unwrap();
                assert_eq!(engine.names(&place, &Allowed::none(), &ctl).unwrap_err().code, code, "{dir}");
                assert_eq!(engine.names(&place, &Allowed::none(), &Control::new()).unwrap().0.len(), len, "{dir}");
            }
        }
    }

    #[test]
    fn a_worker_runs_tasks_in_order_and_survives_a_panic() {
        let engine = Engine::new();
        let shared = engine.shared().clone();
        let (tx, rx) = mpsc::channel();
        for i in 0..5 {
            let tx = tx.clone();
            shared
                .lookups
                .submit(&shared, move || {
                    if i == 2 {
                        panic!("task 2 fails on purpose");
                    }
                    tx.send(i).ok();
                })
                .unwrap();
        }
        let got: Vec<i32> = (0..4).map(|_| rx.recv_timeout(Duration::from_secs(10)).unwrap()).collect();
        assert_eq!(got, vec![0, 1, 3, 4]);
        wait_idle(&shared);
        assert!(!engine.busy());
    }

    #[test]
    fn busy_while_work_or_events_are_there() {
        let engine = Engine::new();
        assert!(!engine.busy());
        let w = engine.shared().working();
        assert!(engine.busy());
        drop(w);
        assert!(!engine.busy());
        engine.shared().events.push(Event::new("x", 1));
        assert!(engine.busy());
        assert_eq!(engine.poll().len(), 1);
        assert!(!engine.busy());
    }

    /// The Windows attribute bits are a thing of a folder of Windows, and
    /// of nothing else: not of a folder of another system, not of an
    /// archive.
    #[test]
    fn where_entries_have_windows_attributes() {
        let t = crate::testutil::TempTree::new("engine-caps");
        t.file("a.zip", &crate::archive::tests::zip_of(&[crate::archive::tests::zm("m", b"m")]));
        let engine = Engine::new();
        let here = Location::local(&t.path("a.zip")).unwrap();
        assert_eq!(engine.caps(&here).unwrap().has(Caps::WIN_ATTRS), cfg!(windows));
        let inside = crate::archive::tests::inside(&t, "a.zip", "m");
        assert!(!engine.caps(&inside).unwrap().has(Caps::WIN_ATTRS));
        assert!(engine.caps(&Location { scheme: "nosuch".into(), path: Text::from("x") }).is_err());
    }

    #[test]
    fn an_unknown_scheme_is_unsupported() {
        let engine = Engine::new();
        let loc = Location { scheme: "nosuch".into(), path: Text::from("x") };
        assert_eq!(engine.stat(&loc, false, &Allowed::none()).unwrap_err().code, Code::Unsupported);
        assert!(engine.shared().provider("file").is_ok());
    }
}

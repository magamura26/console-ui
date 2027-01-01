//! Tests of the jobs and their operations, on trees in a test folder.

use std::fs;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use super::*;
use crate::engine::Engine;
use crate::jobs::{Seam, State, Summary};
use crate::provider::{Provider, DIR, LINK};
use crate::testutil::{pairs, TempTree};

mod allowed;
mod archives;
mod attributes;
mod carried;
mod comparing;
mod duplicates;
mod exact;
mod figures;
mod finds;
mod hardening;
mod meanwhile;
#[cfg(unix)]
mod mounts;
mod renames;
mod renaming;
mod replaces;
mod review;
mod skips;
mod syncing;
mod two_ways;
#[cfg(windows)]
mod unnumbered;
mod verifying;
mod security;

pub(super) fn word(s: &str) -> Value {
    Value::Text(Text::from(s))
}

pub(super) fn opts(pairs: &[(&str, Value)]) -> Options {
    let pairs: Vec<(String, Value)> = pairs.iter().map(|(k, v)| (k.to_string(), v.clone())).collect();
    Options::parse(&pairs).expect("options")
}

pub(super) fn loc(t: &TempTree, rel: &str) -> Location {
    Location::local(&t.path(rel)).expect("a location")
}

pub(super) fn spec(kind: Kind, t: &TempTree, sources: &[&str], dest: Option<&str>, options: Options) -> Spec {
    Spec::new(kind, sources.iter().map(|s| loc(t, s)).collect(), dest.map(|d| loc(t, d)), options)
}

pub(super) fn seamed(mut spec: Spec, seam: impl Fn(&Job, &str, &Text) + Send + Sync + 'static) -> Spec {
    let seam: Seam = Arc::new(seam);
    spec.seam = Some(seam);
    spec
}

/// Waits for the job to end. A question nobody expected fails the test, and
/// so does a job whose numbers stand still for a minute: a busy machine
/// makes a long job slow, and not still.
pub(super) fn end(engine: &Engine, id: u64) -> Summary {
    let began = Instant::now();
    let mut last = (Instant::now(), Default::default());
    loop {
        let s = engine.jobs.get(id).expect("the job is known");
        if s.state.ended() {
            counted(engine, &s);
            return s;
        }
        assert!(s.state != State::Waiting, "a question nobody expected: {:?}", s.question);
        if s.counters != last.1 {
            last = (Instant::now(), s.counters);
        }
        assert!(last.0.elapsed() < Duration::from_secs(60), "the job stands still: {:?}", s.state);
        assert!(began.elapsed() < Duration::from_secs(900), "the job does not end: {:?}", s.state);
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// The counters of a job that ended say what its log says, in every
/// test: each error it counts is a line of the kind `error`, each entry it
/// counts as left out is a line of the kind `left-out`, and a note is in
/// no counter. A log call with another kind than its counter fails here.
pub(super) fn counted(engine: &Engine, s: &Summary) {
    let lines = || engine.jobs.log(s.id, 0, usize::MAX).unwrap_or_default().into_iter().map(|l| (l.kind.as_str(), l.code)).collect::<Vec<_>>();
    assert_eq!((s.counters.errors, s.counters.skipped), (s.log_written[0], s.log_written[1]), "the counters and the log differ: {:?}", lines());
    assert_eq!(s.log_lines, s.log_written.iter().sum::<u64>());
}

/// Waits for the job's next question.
pub(super) fn asked(engine: &Engine, id: u64) -> Question {
    let began = Instant::now();
    loop {
        let s = engine.jobs.get(id).expect("the job is known");
        if let Some(q) = s.question {
            return q;
        }
        assert!(!s.state.ended(), "the job ended ({:?}, {:?}) and asked nothing", s.state, s.error);
        assert!(began.elapsed() < Duration::from_secs(60), "no question");
        std::thread::sleep(Duration::from_millis(1));
    }
}

pub(super) fn state_is(engine: &Engine, id: u64, state: State) {
    let began = Instant::now();
    while engine.jobs.get(id).expect("the job is known").state != state {
        assert!(began.elapsed() < Duration::from_secs(60), "the job does not get {state:?}");
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// Runs a job that must end as `done`.
pub(super) fn done(engine: &Engine, spec: Spec) -> Summary {
    let id = engine.jobs.submit(spec).expect("submit");
    let s = end(engine, id);
    assert_eq!(s.state, State::Done, "{:?} {:?}", s.error, log(engine, id));
    s
}

pub(super) fn log(engine: &Engine, id: u64) -> Vec<String> {
    engine.jobs.log(id, 0, 1000).expect("the job is known").into_iter().map(|l| l.code).collect()
}

/// Every name below the test folder's `rel`, sorted, folders with a `/`.
pub(super) fn tree(t: &TempTree, rel: &str) -> Vec<String> {
    fn walk(dir: &std::path::Path, prefix: &str, out: &mut Vec<String>) {
        let Ok(found) = fs::read_dir(dir) else { return };
        for item in found.flatten() {
            let name = format!("{prefix}{}", item.file_name().to_string_lossy());
            let meta = fs::symlink_metadata(item.path()).expect("an entry");
            if meta.is_dir() {
                out.push(format!("{name}/"));
                walk(&item.path(), &format!("{name}/"), out);
            } else {
                out.push(name);
            }
        }
    }
    let mut out = Vec::new();
    walk(&t.native(rel), "", &mut out);
    out.sort();
    out
}

/// A link `at` to the folder `target`: a symbolic link on Unix, a junction
/// on Windows (which needs no privilege).
pub(super) fn folder_link(t: &TempTree, target: &str, at: &str) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native(target), t.native(at)).expect("a symbolic link");
    #[cfg(windows)]
    t.junction(at, target);
}

fn mtime_ns(t: &TempTree, rel: &str) -> i128 {
    let p = crate::local::LocalProvider::new();
    p.stat(&t.path(rel), false, &Control::new()).unwrap().stat.unwrap().mtime_ns.unwrap()
}

pub(super) fn set_mtime(t: &TempTree, rel: &str, ns: i128) {
    let p = crate::local::LocalProvider::new();
    p.set_attrs(&t.path(rel), &Attrs { mtime_ns: Some(ns), ..Attrs::default() }, false, &Control::new()).unwrap();
}

#[test]
fn options_are_checked() {
    assert!(Options::parse(&[("exists".to_string(), word("overwrite"))]).is_ok());
    for (key, value) in [("exists", word("maybe")), ("nosuch", Value::Bool(true)), ("sync", word("yes")), ("chunk", Value::Int(5))] {
        let e = Options::parse(&[(key.to_string(), value)]).unwrap_err();
        assert_eq!(e.code, Code::InvalidArgument, "{key}");
    }
    let t = TempTree::new("job-check");
    let engine = Engine::new();
    let no_dest = spec(Kind::Copy, &t, &["a"], None, Options::default());
    assert_eq!(engine.jobs.submit(no_dest).unwrap_err().code, Code::InvalidArgument);
    let no_source = spec(Kind::Delete, &t, &[], None, Options::default());
    assert_eq!(engine.jobs.submit(no_source).unwrap_err().code, Code::InvalidArgument);
    let two_names = spec(Kind::Copy, &t, &["a", "b"], Some("d"), opts(&[("name", word("x"))]));
    assert_eq!(engine.jobs.submit(two_names).unwrap_err().code, Code::InvalidArgument);
    assert!(Kind::parse("copy").is_ok() && Kind::parse("shred").is_err());
    assert!(engine.jobs.list().is_empty());
}

#[test]
fn a_tree_is_copied() {
    let t = TempTree::new("job-copy");
    t.dir("src/sub dir/deep");
    t.dir("src/empty");
    t.file("src/a.txt", b"alpha");
    t.file("src/name with spaces.txt", b"spaces");
    t.file("src/sub dir/\u{e4}rger \u{4e2d}\u{6587}.bin", &[7u8; 3000]);
    t.file("src/sub dir/deep/z", b"");
    t.dir("dst");
    set_mtime(&t, "src/a.txt", 1_500_000_000_000_000_000);
    set_mtime(&t, "src/sub dir", 1_400_000_000_000_000_000);
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()));
    assert_eq!(tree(&t, "dst/src"), tree(&t, "src"));
    assert_eq!(t.read("dst/src/a.txt"), b"alpha");
    assert_eq!(t.read("dst/src/sub dir/\u{e4}rger \u{4e2d}\u{6587}.bin"), vec![7u8; 3000]);
    assert_eq!(mtime_ns(&t, "dst/src/a.txt"), 1_500_000_000_000_000_000);
    assert_eq!(mtime_ns(&t, "dst/src/sub dir"), 1_400_000_000_000_000_000);
    let c = s.counters;
    assert_eq!((c.files_done, c.files_total, c.errors, c.skipped), (4, Some(4), 0, 0));
    assert_eq!((c.bytes_done, c.bytes_total), (5 + 6 + 3000, Some(5 + 6 + 3000)));
    // the source is as it was, and no part file is anywhere
    assert_eq!(t.read("src/a.txt"), b"alpha");
    assert!(!tree(&t, "").iter().any(|n| n.ends_with(PART_SUFFIX)));
    // one source under a new name, and several sources
    done(&engine, spec(Kind::Copy, &t, &["src/a.txt"], Some("dst"), opts(&[("name", word("b.txt"))])));
    assert_eq!(t.read("dst/b.txt"), b"alpha");
    t.dir("dst2");
    let s = done(&engine, spec(Kind::Copy, &t, &["src/a.txt", "src/empty", "src/name with spaces.txt"], Some("dst2"), Options::default()));
    assert_eq!(tree(&t, "dst2"), vec!["a.txt", "empty/", "name with spaces.txt"]);
    assert_eq!(s.counters.files_done, 2);
    crate::testutil::idle(&engine);
    assert!(!engine.busy());
}

#[test]
fn events_tell_states_and_stay_few() {
    let t = TempTree::new("job-events");
    t.dir("dst");
    t.file("big", &vec![1u8; 600_000]);
    let engine = Engine::new();
    // 4 KiB chunks: about 150 updates of the counters, and nobody polls
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["big"], Some("dst"), opts(&[("chunk", Value::Int(4096))]))).unwrap();
    let began = Instant::now();
    // looked at without reading the counters, as a caller that does not poll
    while engine.jobs.peek_state(id) != Some(State::Done) {
        assert!(began.elapsed() < Duration::from_secs(30), "the job does not end");
        std::thread::sleep(Duration::from_millis(1));
    }
    let events = engine.poll();
    let of = |what: &str| events.iter().filter(|e| e.kind == "job" && e.id == id && e.values.first() == Some(&word(what))).count();
    let states: Vec<&Value> = events.iter().filter(|e| e.values.first() == Some(&word("state"))).map(|e| &e.values[1]).collect();
    assert_eq!(states, vec![&word("queued"), &word("running"), &word("done")]);
    // one progress event until somebody reads the counters
    assert_eq!(of("progress"), 1, "{events:?}");
    assert_eq!(events.len(), 4);
    assert_eq!(t.read("dst/big").len(), 600_000);
    let s = engine.jobs.get(id).unwrap();
    assert_eq!(s.counters.bytes_done, 600_000);
    assert!(engine.jobs.forget(id) && engine.jobs.get(id).is_none());
}

#[test]
fn a_move_inside_a_volume_is_a_rename() {
    let t = TempTree::new("job-move");
    t.dir("src/sub");
    t.file("src/sub/f", b"data");
    t.file("one", b"1");
    t.dir("dst");
    let engine = Engine::new();
    let p = crate::local::LocalProvider::new();
    let before = p.stat(&t.path("src/sub/f"), false, &Control::new()).unwrap().stat.unwrap();
    let s = done(&engine, spec(Kind::Move, &t, &["src", "one"], Some("dst"), Options::default()));
    assert_eq!(tree(&t, ""), vec!["dst/", "dst/one", "dst/src/", "dst/src/sub/", "dst/src/sub/f"]);
    let after = p.stat(&t.path("dst/src/sub/f"), false, &Control::new()).unwrap().stat.unwrap();
    // the same file as before: nothing was copied
    assert_eq!((before.dev, before.ino), (after.dev, after.ino));
    assert_eq!((s.counters.files_done, s.counters.files_total), (2, Some(2)));
    // a folder onto a folder is merged; what is in the way is a conflict
    t.dir("src/sub");
    t.file("src/sub/g", b"new");
    t.file("src/sub/f", b"other");
    let s = done(&engine, spec(Kind::Move, &t, &["src"], Some("dst"), opts(&[("exists", word("skip"))])));
    assert_eq!(t.read("dst/src/sub/g"), b"new");
    assert_eq!(t.read("dst/src/sub/f"), b"data");
    // the file that was skipped is still there, and so are its folders
    assert_eq!(tree(&t, "src"), vec!["sub/", "sub/f"]);
    assert_eq!(s.counters.skipped, 1);
}

/// The local provider under another scheme, whose folders are of another
/// kind than `LocalDir`: a rename between the two is `cross-device`, as it
/// is between two volumes. Its readers fail when the test says so, and so
/// do the calls a test names in `breaks`:
///
/// ```text
/// read_link    the text of a link cannot be read
/// link         no link can be made
/// mkdir        no folder can be made
/// commit       a writer fails when it should give the file its name
/// exists-part  a writer cannot be opened: `exists`, about the part file
/// exists       a writer cannot be opened: `exists`, about the target,
///              whatever is there
/// no-mtime     no entry has a modification time
/// no-identity  no entry, folder or writer can say what it is
/// other-volume the entries, folders and writers have the number of another
///              volume than the disk they are on
/// no-list      a folder cannot be listed (`permission`), its entries can be
///              looked at
/// no-owner     no entry has an owner, and the provider says so (`Caps::OWNER`)
/// rename-over  no rename that replaces works (`permission`)
/// rename-in    an entry with a name that ends in `NEW_SUFFIX` cannot be
///              renamed (`permission`): the new entry of a replace cannot
///              take the name
/// rename-back  the same for `OLD_SUFFIX`: what stepped aside cannot get
///              its name back
/// no-replace   the provider has no rename that replaces (`unsupported`)
/// taken        a rename that does not replace is told that the name is
///              taken (`exists`), as in a folder that is blind to case
/// intrude-new  another program takes a free name in the moment before an
///              entry whose name ends in `NEW_SUFFIX` is renamed to it: a
///              file with the bytes `intruder`
/// intrude-old  the same for a free name that ends in `OLD_SUFFIX`
/// stuck        an entry whose name ends in `NEW_SUFFIX` or `OLD_SUFFIX`
///              cannot be removed (`permission`)
/// plain-folder a folder takes no attributes of its own (`permission`)
/// vanish       when a link `<name>~..` is made, the entry `<name>` beside
///              it is removed by another program
/// untrusted    the folders say what those of an archive say
/// bad-name     a name with a `%` in it is refused when a file, a folder or
///              a link is to be made under it (`invalid-name`; for a file
///              about its part file, as the local provider says it); the
///              look at such a name finds nothing wrong. For a folder with
///              a `!` in its name too the error names no entry at all
/// ```
///
/// The words `wide mode` come into the list when a writer is asked for with
/// permission bits beyond 0755.
///
/// The provider writes the word `tried` into the list for every writer it
/// is asked for while `exists-part` or `exists` is set, so a test can count
/// them.
pub(super) struct Far {
    local: crate::local::LocalProvider,
    /// Reads that fail before one works.
    pub failing: Arc<AtomicUsize>,
    breaks: Breaks,
    opens: Opens,
}

/// What a test sees and does of the calls to the provider itself: an
/// archive on a `Far` file asks it for the file.
#[derive(Clone, Default)]
pub(super) struct Opens {
    /// Every `stat`, `open_read` and `open_dir`.
    pub calls: Arc<AtomicUsize>,
    /// With `n` in it the n-th `open_read` from now on fails, and no other.
    pub deny: Arc<AtomicUsize>,
}

pub(super) type Breaks = Arc<Mutex<Vec<&'static str>>>;

impl Far {
    pub fn install(engine: &Engine) -> Arc<AtomicUsize> {
        Far::install_seams(engine).0
    }

    pub fn install_seams(engine: &Engine) -> (Arc<AtomicUsize>, Breaks) {
        let (failing, breaks, _) = Far::install_all(engine);
        (failing, breaks)
    }

    pub fn install_opens(engine: &Engine) -> Opens {
        Far::install_all(engine).2
    }

    fn install_all(engine: &Engine) -> (Arc<AtomicUsize>, Breaks, Opens) {
        let (failing, breaks, opens) = (Arc::new(AtomicUsize::new(0)), Breaks::default(), Opens::default());
        engine.shared().register(Arc::new(Far {
            local: crate::local::LocalProvider::new(),
            failing: failing.clone(),
            breaks: breaks.clone(),
            opens: opens.clone(),
        }));
        (failing, breaks, opens)
    }

    /// A location of the scheme `far`. Its path has `/` between the names,
    /// as the paths of every scheme but the local one have.
    pub fn loc(t: &TempTree, rel: &str) -> Location {
        Location { scheme: "far".to_string(), path: Text::from(t.path(rel).to_string_lossy().replace('\\', "/").as_str()) }
    }

    /// A file of the scheme `far` that is an archive: the text of a location
    /// in it has a head before the first `/`, on every system.
    pub fn archive(t: &TempTree, rel: &str) -> Location {
        let at = Far::loc(t, rel);
        Location { path: Text::from(format!("{}{}", if cfg!(windows) { "" } else { "head" }, at.path.to_string_lossy()).as_str()), ..at }
    }

    fn local(path: &Text) -> Text {
        let path = path.to_string_lossy();
        if cfg!(windows) {
            Text::from(path.replace('/', "\\").as_str())
        } else {
            Text::from(path.strip_prefix("head").unwrap_or(&path))
        }
    }
}

struct FarDir {
    inner: Box<dyn Dir>,
    failing: Arc<AtomicUsize>,
    breaks: Breaks,
}

impl FarDir {
    fn broken(&self, what: &str) -> bool {
        self.breaks.lock().unwrap().contains(&what)
    }

    /// Does the folder not show the name? `hides-f`: a mount whose kept list misses
    /// the file `f`, until it is written through the mount. `hides-new`: a server that
    /// shows nothing with a name of ours.
    fn hidden(&self, name: &Text) -> bool {
        let ours = || name.to_string_lossy().contains(".connav-");
        (self.broken("hides-f") && !self.broken("wrote") && *name == Text::from("f")) || (self.broken("hides-new") && ours())
    }

    /// The entry `name` of this folder as a path of the system.
    fn native(&self, name: &Text) -> std::path::PathBuf {
        crate::local::native(&self.inner.child_path(name)).expect("a native path")
    }

    fn on_purpose(&self, code: Code, name: &Text) -> Error {
        Error::new(code).with_path(&self.inner.child_path(name)).with_errno(5).with_detail("on purpose")
    }

    /// The error of the break `bad-name` for a folder: about `name`, or,
    /// for a name with a `!`, about nothing (a provider that does not say
    /// which entry it refused).
    fn bad_name(&self, name: &Text) -> Error {
        if name.as_bytes().contains(&b'!') {
            return Error::new(Code::InvalidName);
        }
        self.on_purpose(Code::InvalidName, name)
    }

    /// The break `bad-name`: is `name` one that cannot be made here?
    fn refused(&self, name: &Text) -> bool {
        self.broken("bad-name") && name.as_bytes().contains(&b'%')
    }

    fn shown(&self, mut entry: Entry) -> Entry {
        if let Some(st) = entry.stat.as_mut() {
            if self.broken("no-mtime") {
                st.mtime_ns = None;
            }
            if self.broken("no-owner") {
                st.uid = None;
                st.gid = None;
            }
            if self.broken("no-identity") {
                st.dev = None;
                st.ino = None;
            }
            if self.broken("other-volume") {
                st.dev = st.dev.map(|dev| dev ^ 1);
            }
        }
        entry
    }

    /// The number of a folder or a writer, as `shown` gives that of an entry.
    fn number(&self, id: Option<(u64, u64)>) -> Option<(u64, u64)> {
        let id = id.filter(|_| !self.broken("no-identity"));
        id.map(|(dev, ino)| (dev ^ u64::from(self.broken("other-volume")), ino))
    }
}

struct FarWriter {
    inner: Box<dyn Writer>,
    /// What `commit_and_tell` says of a file that is whole.
    told: Option<Error>,
    fail_commit: bool,
    identity: Option<(u64, u64)>,
}

impl Writer for FarWriter {
    fn write(&mut self, data: &[u8]) -> Result<()> {
        self.inner.write(data)
    }
    fn commit(self: Box<Self>, attrs: &Attrs) -> Result<()> {
        if self.fail_commit {
            self.inner.abort();
            return Err(Error::new(Code::Io).with_errno(5).with_detail("a commit that fails on purpose"));
        }
        self.inner.commit(attrs)
    }
    fn commit_and_tell(mut self: Box<Self>, attrs: &Attrs) -> Result<Option<Error>> {
        let told = self.told.take();
        self.commit(attrs).map(|()| told)
    }
    fn abort(self: Box<Self>) {
        self.inner.abort()
    }
    fn sync(&mut self) -> Result<()> {
        self.inner.sync()
    }
    fn mark(&mut self) -> Result<()> {
        self.inner.mark()
    }
    fn takes_times(&mut self, attrs: &Attrs) -> bool {
        self.inner.takes_times(attrs)
    }
    fn identity(&self) -> Option<(u64, u64)> {
        self.identity
    }
    fn name_now(&self) -> Option<Text> {
        self.inner.name_now()
    }
}

struct FlakyReader {
    inner: Box<dyn Reader>,
    no_owner: bool,
    failing: Arc<AtomicUsize>,
}

impl Reader for FlakyReader {
    fn size(&self) -> Option<u64> {
        self.inner.size()
    }

    fn stat(&self) -> Option<Stat> {
        let st = self.inner.stat()?;
        Some(if self.no_owner { Stat { uid: None, gid: None, ..st } } else { st })
    }

    fn origin(&self) -> crate::provider::Origin {
        self.inner.origin()
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        if self.failing.load(Ordering::SeqCst) > 0 {
            self.failing.fetch_sub(1, Ordering::SeqCst);
            return Err(Error::new(Code::Io).with_errno(5).with_detail("a read error on purpose"));
        }
        self.inner.read_at(offset, buf)
    }
}

impl Provider for Far {
    fn scheme(&self) -> &str {
        "far"
    }
    fn caps(&self) -> Caps {
        self.local.caps()
    }
    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.local.list(&Far::local(path), ctl, sink)
    }
    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        self.opens.calls.fetch_add(1, Ordering::SeqCst);
        self.local.stat(&Far::local(path), follow, ctl)
    }
    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.opens.calls.fetch_add(1, Ordering::SeqCst);
        let left = self.opens.deny.load(Ordering::SeqCst);
        if left > 0 && self.opens.deny.fetch_sub(1, Ordering::SeqCst) == 1 {
            return Err(Error::new(Code::Busy).with_path(path).with_errno(32).with_detail("on purpose"));
        }
        self.local.open_read(&Far::local(path), ctl)
    }
    fn join(&self, dir: &Text, name: &Text) -> Text {
        self.local.join(dir, name)
    }
    fn open_dir(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Option<Box<dyn Dir>>> {
        self.opens.calls.fetch_add(1, Ordering::SeqCst);
        let inner = self.local.open_dir(&Far::local(path), follow, ctl)?.expect("a local folder");
        Ok(Some(Box::new(FarDir { inner, failing: self.failing.clone(), breaks: self.breaks.clone() })))
    }
}

impl Dir for FarDir {
    fn path(&self) -> &Text {
        self.inner.path()
    }
    fn child_path(&self, name: &Text) -> Text {
        self.inner.child_path(name)
    }
    fn caps(&self) -> Caps {
        let caps = self.inner.caps();
        if self.broken("no-owner") {
            return Caps(caps.0 & !Caps::OWNER);
        }
        caps
    }
    fn untrusted(&self) -> bool {
        self.broken("untrusted")
    }
    fn identity(&self) -> Option<(u64, u64)> {
        self.number(self.inner.identity())
    }
    fn check_name(&self, name: &Text) -> Result<()> {
        self.inner.check_name(name)
    }
    fn fit_name(&self, name: Text) -> Text {
        self.inner.fit_name(name)
    }
    fn list(&self, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        if self.broken("no-list") {
            return Err(Error::new(Code::Permission).with_path(self.inner.path()).with_errno(5).with_detail("on purpose"));
        }
        self.inner.list(ctl, &mut |entry| if self.hidden(&entry.name) { Ok(()) } else { sink(self.shown(entry)) })
    }
    fn stat(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        if self.hidden(name) {
            return Err(self.on_purpose(Code::NotFound, name));
        }
        let entry = self.inner.stat(name, follow, ctl).map(|entry| self.shown(entry));
        if self.broken("saved-after-look") {
            fs::write(self.native(name), b"somebody saved it").expect("the other program writes its file");
        }
        entry
    }
    fn open_dir(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Dir>> {
        Ok(Box::new(FarDir { inner: self.inner.open_dir(name, follow, ctl)?, failing: self.failing.clone(), breaks: self.breaks.clone() }))
    }
    fn open_read(&self, name: &Text, follow: bool, ctl: &Control) -> Result<Box<dyn Reader>> {
        Ok(Box::new(FlakyReader { inner: self.inner.open_read(name, follow, ctl)?, no_owner: self.broken("no-owner"), failing: self.failing.clone() }))
    }
    fn open_write(&self, name: &Text, options: &WriteOptions, ctl: &Control) -> Result<Box<dyn Writer>> {
        if self.broken("exists-part") || self.broken("exists") {
            self.breaks.lock().unwrap().push("tried");
        }
        if options.unix_mode.is_some_and(|m| m & !0o755 != 0) {
            self.breaks.lock().unwrap().push("wide mode");
        }
        if self.broken("exists-part") {
            let mut part = name.clone();
            part.push_str(PART_SUFFIX);
            return Err(self.on_purpose(Code::Exists, &part));
        }
        if self.broken("exists") {
            return Err(self.on_purpose(Code::Exists, name));
        }
        if self.refused(name) {
            let mut part = name.clone();
            part.push_str(PART_SUFFIX);
            return Err(self.on_purpose(Code::InvalidName, &part));
        }
        let mut options = options.clone();
        if self.hidden(name) {
            // (the mount takes the name for free, and the server puts the file over it)
            options.mode = WriteMode::Replace;
            self.breaks.lock().unwrap().push("wrote");
        }
        let inner = self.inner.open_write(name, &options, ctl)?;
        let told = [("owner-only", OWNER_ONLY), ("not-kept", RIGHTS_NOT_KEPT)].into_iter().find(|(what, _)| self.broken(what));
        let told = told.map(|(_, code)| Error::new(Code::Other(code)).with_detail("on purpose"));
        let identity = self.number(inner.identity());
        Ok(Box::new(FarWriter { inner, told, fail_commit: self.broken("commit"), identity }))
    }
    fn mkdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        if self.broken("mkdir") {
            return Err(self.on_purpose(Code::Permission, name));
        }
        if self.refused(name) {
            return Err(self.bad_name(name));
        }
        self.inner.mkdir(name, ctl)
    }
    fn above(&self) -> Vec<(u64, u64)> {
        self.inner.above()
    }
    fn mkdir_private(&self, name: &Text, ctl: &Control) -> Result<Option<Error>> {
        if self.broken("mkdir") {
            return Err(self.on_purpose(Code::Permission, name));
        }
        if self.refused(name) {
            return Err(self.bad_name(name));
        }
        self.inner.mkdir_private(name, ctl)
    }
    fn new_folder_mode(&self) -> (Option<u32>, Option<Error>) {
        self.inner.new_folder_mode()
    }
    fn new_owner(&self) -> Option<(u32, u32)> {
        self.inner.new_owner()
    }
    fn remove(&self, name: &Text, ctl: &Control) -> Result<()> {
        if self.broken("stuck") && [NEW_SUFFIX, OLD_SUFFIX].iter().any(|suffix| name.as_bytes().ends_with(suffix.as_bytes())) {
            return Err(self.on_purpose(Code::Permission, name));
        }
        self.inner.remove(name, ctl)
    }
    fn remove_same(&self, name: &Text, was: &Stat, ctl: &Control) -> Result<()> {
        self.inner.remove_same(name, was, ctl)
    }
    fn rmdir(&self, name: &Text, ctl: &Control) -> Result<()> {
        self.inner.rmdir(name, ctl)
    }
    fn read_link(&self, name: &Text, ctl: &Control) -> Result<(Text, LinkKind)> {
        if self.broken("read_link") {
            return Err(self.on_purpose(Code::Io, name));
        }
        self.inner.read_link(name, ctl)
    }
    fn link(&self, kind: LinkKind, target: &Text, name: &Text, ctl: &Control) -> Result<()> {
        if self.broken("link") {
            return Err(self.on_purpose(Code::Permission, name));
        }
        if self.refused(name) {
            return Err(self.on_purpose(Code::InvalidName, name));
        }
        if self.broken("vanish") {
            let text = name.to_string_lossy();
            if let Some(at) = text.find('~') {
                let _ = fs::remove_file(self.native(&Text::from(&text[..at])));
            }
        }
        self.inner.link(kind, target, name, ctl)
    }
    fn set_attrs(&self, name: &Text, attrs: &Attrs, follow: bool, ctl: &Control) -> Result<()> {
        self.inner.set_attrs(name, attrs, follow, ctl)
    }
    fn set_own_attrs(&self, attrs: &Attrs, ctl: &Control) -> Result<()> {
        if self.broken("plain-folder") {
            return Err(Error::new(Code::Permission).with_path(&self.inner.path()).with_errno(5).with_detail("on purpose"));
        }
        self.inner.set_own_attrs(attrs, ctl)
    }
    fn rename_to(&self, name: &Text, to: &dyn Dir, to_name: &Text, replace: bool, ctl: &Control) -> Result<()> {
        let ends = |suffix: &str| name.as_bytes().ends_with(suffix.as_bytes());
        if (replace && self.broken("rename-over")) || (ends(NEW_SUFFIX) && self.broken("rename-in")) || (ends(OLD_SUFFIX) && self.broken("rename-back")) {
            return Err(self.on_purpose(Code::Permission, name));
        }
        if replace && self.broken("no-replace") {
            return Err(self.on_purpose(Code::Unsupported, name));
        }
        if !replace && self.broken("taken") {
            return Err(self.on_purpose(Code::Exists, to_name));
        }
        let into = (ends(NEW_SUFFIX) && self.broken("intrude-new")) || (to_name.as_bytes().ends_with(OLD_SUFFIX.as_bytes()) && self.broken("intrude-old"));
        if into && fs::symlink_metadata(self.native(to_name)).is_err() {
            fs::write(self.native(to_name), b"intruder").expect("the other program writes its file");
        }
        // inside one folder of this provider a rename is a rename; to any
        // other folder it is as between two volumes
        match to.as_any().downcast_ref::<FarDir>() {
            Some(far) if far.inner.path() == self.inner.path() => self.inner.rename_to(name, &*far.inner, to_name, replace, ctl),
            _ => Err(Error::new(Code::CrossDevice).with_path(&self.child_path(name))),
        }
    }
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

#[test]
fn a_move_across_volumes_copies_then_removes() {
    let t = TempTree::new("job-move-far");
    t.dir("src/sub/empty");
    t.file("src/a", b"alpha");
    t.file("src/sub/b", &[3u8; 70_000]);
    t.file("single", b"one");
    folder_link(&t, "src/sub", "src/link");
    t.dir("dst");
    let engine = Engine::new();
    Far::install(&engine);
    let sources = vec![Far::loc(&t, "src"), Far::loc(&t, "single")];
    // the source of every file is still there in the moment its copy has
    // its name, and is removed after that
    let seen = Arc::new(Mutex::new(Vec::new()));
    let (seen2, root) = (seen.clone(), t.root.clone());
    let s = seamed(Spec::new(Kind::Move, sources, Some(loc(&t, "dst")), Options::default()), move |_, point, path| {
        if point == "moved" {
            let name = path.to_string_lossy();
            let rel = name.trim_start_matches("far:").strip_prefix(&root.to_string_lossy()).unwrap()[1..].replace('\\', "/");
            let src = crate::local::native(&Text::from(name.trim_start_matches("far:"))).unwrap();
            // the entry itself: a link may lead to a folder that went before it
            let there = fs::symlink_metadata(&src).is_ok();
            seen2.lock().unwrap().push((rel, there));
        }
    });
    let s = done(&engine, s);
    assert_eq!(tree(&t, ""), vec!["dst/", "dst/single", "dst/src/", "dst/src/a", "dst/src/link", "dst/src/sub/", "dst/src/sub/b", "dst/src/sub/empty/"]);
    assert_eq!(t.read("dst/src/sub/b"), vec![3u8; 70_000]);
    let mut seen = seen.lock().unwrap().clone();
    seen.sort();
    // (the link too: it is made at the destination before it goes here)
    assert_eq!(
        seen,
        vec![("single".to_string(), true), ("src/a".to_string(), true), ("src/link".to_string(), true), ("src/sub/b".to_string(), true)]
    );
    let c = s.counters;
    assert_eq!((c.files_done, c.files_total, c.errors), (4, Some(4), 0));
    assert_eq!(c.bytes_done, 5 + 70_000 + 3);
    // the link was moved as a link
    let p = crate::local::LocalProvider::new();
    let link = p.stat(&t.path("dst/src/link"), false, &Control::new()).unwrap();
    assert!(link.flags & LINK != 0);
}

#[test]
fn a_move_keeps_the_source_when_the_copy_is_not_complete() {
    let t = TempTree::new("job-move-short");
    t.file("f", &[9u8; 50_000]);
    t.dir("dst");
    let engine = Engine::new();
    Far::install(&engine);
    let wanted = Spec::new(Kind::Move, vec![Far::loc(&t, "f")], Some(loc(&t, "dst")), opts(&[("errors", word("skip")), ("chunk", Value::Int(4096))]));
    let id = engine.jobs.submit(wanted).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert!(!t.native("f").exists() && t.read("dst/f").len() == 50_000);
    // a source that grows while it is copied: more bytes than the size said
    t.file("g", &[1u8; 10_000]);
    let grow = t.native("g");
    let grown = AtomicBool::new(false);
    let wanted = Spec::new(Kind::Move, vec![Far::loc(&t, "g")], Some(loc(&t, "dst")), opts(&[("errors", word("skip")), ("chunk", Value::Int(4096))]));
    let wanted = seamed(wanted, move |_, point, _| {
        if point == "chunk" && !grown.swap(true, Ordering::SeqCst) {
            use std::io::Write;
            let mut f = fs::OpenOptions::new().append(true).open(&grow).unwrap();
            f.write_all(&[2u8; 5000]).unwrap();
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!(s.counters.errors, 1);
    assert_eq!(log(&engine, id), vec![CHANGED]);
    // the source stays; the copy is there too (15000 bytes were read)
    assert_eq!(fs::metadata(t.native("g")).unwrap().len(), 15_000);
    assert_eq!(t.read("dst/g").len(), 15_000);
}

#[test]
fn cancel_in_the_middle_of_a_file_leaves_no_file() {
    let t = TempTree::new("job-cancel");
    t.dir("src/first");
    t.file("src/first/done.bin", &[1u8; 10_000]);
    t.dir("src/second/inner");
    t.file("src/second/inner/big.bin", &vec![2u8; 300_000]);
    t.dir("dst");
    let engine = Engine::new();
    let wanted = spec(Kind::Copy, &t, &["src/first", "src/second"], Some("dst"), opts(&[("chunk", Value::Int(4096))]));
    let wanted = seamed(wanted, |job, point, path| {
        if point == "chunk" && path.to_string_lossy().ends_with("big.bin") {
            job.ctl.cancel();
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Cancelled);
    assert!(s.error.is_none());
    // the finished file stays; the file in flight, its part file and the
    // folders that were made for it and are empty are gone
    assert_eq!(tree(&t, "dst"), vec!["first/", "first/done.bin"]);
    assert_eq!(s.counters.files_done, 1);
    // cancel of a job that waits in the queue, and of one that ended
    engine.jobs.set_limit(1);
    let (tx, rx) = mpsc::channel::<()>();
    let rx = Mutex::new(rx);
    let slow = seamed(spec_copy(&t, "src/first", "dst"), move |_, point, _| {
        if point == "file" {
            let _ = rx.lock().unwrap().recv_timeout(Duration::from_secs(30));
        }
    });
    let running = engine.jobs.submit(slow).unwrap();
    let queued = engine.jobs.submit(spec_copy(&t, "src/second", "dst")).unwrap();
    assert_eq!(engine.jobs.get(queued).unwrap().state, State::Queued);
    assert!(engine.jobs.cancel(queued));
    assert_eq!(engine.jobs.get(queued).unwrap().state, State::Cancelled);
    tx.send(()).unwrap();
    assert_eq!(end(&engine, running).state, State::Done);
    assert!(!engine.jobs.cancel(running) && !engine.jobs.cancel(queued) && !engine.jobs.cancel(999_999));
    assert_eq!(tree(&t, "dst"), vec!["first/", "first/done.bin"]);
    crate::testutil::idle(&engine);
}

fn spec_copy(t: &TempTree, from: &str, to: &str) -> Spec {
    spec(Kind::Copy, t, &[from], Some(to), opts(&[("exists", word("overwrite"))]))
}

#[test]
fn pause_stops_the_writing_and_resume_goes_on() {
    let t = TempTree::new("job-pause");
    t.file("big", &vec![5u8; 400_000]);
    t.dir("dst");
    let engine = Engine::new();
    // the job stops at its first chunk until the test has asked for the pause
    let (at_chunk, seen) = mpsc::channel::<()>();
    let (go, wait) = mpsc::channel::<()>();
    let (at_chunk, wait) = (Mutex::new(at_chunk), Mutex::new(wait));
    let first = AtomicBool::new(true);
    let wanted = seamed(spec(Kind::Copy, &t, &["big"], Some("dst"), opts(&[("chunk", Value::Int(4096))])), move |_, point, _| {
        if point == "chunk" && first.swap(false, Ordering::SeqCst) {
            at_chunk.lock().unwrap().send(()).unwrap();
            let _ = wait.lock().unwrap().recv_timeout(Duration::from_secs(30));
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    seen.recv_timeout(Duration::from_secs(30)).unwrap();
    assert!(engine.jobs.pause(id));
    go.send(()).unwrap();
    state_is(&engine, id, State::Paused);
    let at = engine.jobs.get(id).unwrap().counters.bytes_done;
    // one chunk was written before the pause was seen, and no more comes
    assert_eq!(at, 4096);
    let part = t.native("dst/big.connav-part");
    let len = fs::metadata(&part).unwrap().len();
    std::thread::sleep(Duration::from_millis(150));
    assert_eq!(engine.jobs.get(id).unwrap().counters.bytes_done, at);
    assert_eq!(fs::metadata(&part).unwrap().len(), len);
    // a paused job is not work: a caller that polls while busy may rest
    let _ = engine.poll();
    assert!(!engine.busy());
    assert!(engine.jobs.resume(id));
    assert!(engine.busy());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/big").len(), 400_000);
    assert!(!engine.jobs.pause(id) && !engine.jobs.resume(id));
    // a job that is paused before it has a thread stays in the queue
    engine.jobs.set_limit(1);
    let (go, wait) = mpsc::channel::<()>();
    let wait = Mutex::new(wait);
    let blocker = seamed(spec_copy(&t, "big", "dst"), move |_, point, _| {
        if point == "file" {
            let _ = wait.lock().unwrap().recv_timeout(Duration::from_secs(30));
        }
    });
    let first = engine.jobs.submit(blocker).unwrap();
    let second = engine.jobs.submit(spec_copy(&t, "big", "dst")).unwrap();
    assert!(engine.jobs.pause(second));
    go.send(()).unwrap();
    assert_eq!(end(&engine, first).state, State::Done);
    assert_eq!(engine.jobs.get(second).unwrap().state, State::Paused);
    assert!(engine.jobs.resume(second));
    assert_eq!(end(&engine, second).state, State::Done);
    // a paused job can be cancelled
    let (at_chunk, seen) = mpsc::channel::<()>();
    let at_chunk = Mutex::new(at_chunk);
    let wanted = seamed(spec(Kind::Copy, &t, &["big"], Some("dst"), opts(&[("chunk", Value::Int(4096)), ("exists", word("overwrite"))])), move |job, point, _| {
        if point == "chunk" {
            job.pause_now();
            let _ = at_chunk.lock().unwrap().send(());
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    seen.recv_timeout(Duration::from_secs(30)).unwrap();
    state_is(&engine, id, State::Paused);
    assert!(engine.jobs.cancel(id));
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(tree(&t, "dst"), vec!["big"]);
    assert_eq!(t.read("dst/big").len(), 400_000);
}

#[test]
fn every_answer_to_a_file_that_is_there() {
    let t = TempTree::new("job-exists");
    let engine = Engine::new();
    let fresh = |t: &TempTree| {
        t.dir("dst");
        t.file("src.txt", b"SOURCE-0123456789");
        t.file("dst/src.txt", b"SOURCE-01");
        set_mtime(t, "src.txt", 1_600_000_000_000_000_000);
        set_mtime(t, "dst/src.txt", 1_500_000_000_000_000_000);
    };
    let copy = |policy: &str| spec(Kind::Copy, &t, &["src.txt"], Some("dst"), opts(&[("exists", word(policy))]));
    // the options answer without anybody to ask
    fresh(&t);
    done(&engine, copy("overwrite"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-0123456789");
    assert_eq!(mtime_ns(&t, "dst/src.txt"), 1_600_000_000_000_000_000);
    fresh(&t);
    let s = done(&engine, copy("skip"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-01");
    assert_eq!((s.counters.skipped, s.counters.files_done), (1, 0));
    fresh(&t);
    done(&engine, copy("rename"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-01");
    assert_eq!(t.read("dst/src (2).txt"), b"SOURCE-0123456789");
    done(&engine, copy("rename"));
    assert_eq!(t.read("dst/src (3).txt"), b"SOURCE-0123456789");
    fresh(&t);
    done(&engine, copy("append"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-01SOURCE-0123456789");
    fresh(&t);
    done(&engine, copy("resume"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-0123456789");
    assert_eq!(mtime_ns(&t, "dst/src.txt"), 1_600_000_000_000_000_000);
    fresh(&t);
    done(&engine, copy("newer"));
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-0123456789");
    set_mtime(&t, "src.txt", 1_400_000_000_000_000_000);
    t.file("dst/src.txt", b"kept");
    set_mtime(&t, "dst/src.txt", 1_500_000_000_000_000_000);
    done(&engine, copy("newer"));
    assert_eq!(t.read("dst/src.txt"), b"kept");

    // asked: the question says what meets what
    fresh(&t);
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src.txt"], Some("dst"), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("exists", "exists"));
    assert_eq!(q.path, t.path("dst/src.txt"));
    assert_eq!(q.other, Some(t.path("src.txt")));
    assert_eq!((q.src_size, q.dst_size), (Some(17), Some(9)));
    assert_eq!((q.src_mtime_ns, q.dst_mtime_ns), (Some(1_600_000_000_000_000_000), Some(1_500_000_000_000_000_000)));
    assert_eq!(engine.jobs.get(id).unwrap().state, State::Waiting);
    // a job that waits for an answer is not work
    let events = engine.poll();
    let question = events.iter().find(|e| e.values.first() == Some(&word("question"))).expect("the question is an event");
    assert_eq!(question.values.len(), 10);
    assert_eq!(question.values[1], Value::Int(q.id as i128));
    assert!(!engine.busy());
    // answers that are none
    assert_eq!(engine.jobs.answer(id, q.id, "retry", false, None).unwrap_err().code, Code::InvalidArgument);
    assert!(!engine.jobs.answer(id, q.id + 1, "skip", false, None).unwrap());
    assert!(!engine.jobs.answer(id + 100, q.id, "skip", false, None).unwrap());
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("other name.txt"))).unwrap());
    assert!(engine.busy());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/other name.txt"), b"SOURCE-0123456789");
    assert!(!engine.jobs.answer(id, q.id, "skip", false, None).unwrap());

    // "for all" answers the next ones too; a new name that is taken asks again
    t.dir("many");
    t.dir("dst/many");
    for name in ["a", "b", "c"] {
        t.file(&format!("many/{name}"), b"new");
        t.file(&format!("dst/many/{name}"), b"old");
    }
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["many"], Some("dst"), Options::default())).unwrap();
    let q = asked(&engine, id);
    // whichever file came first goes to the name of another one
    let first = q.path.to_string_lossy().chars().last().unwrap().to_string();
    let other = if first == "b" { "a" } else { "b" };
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from(other))).unwrap());
    // the name that was given is taken: asked again, about that name
    let again = asked(&engine, id);
    assert!(again.id > q.id);
    assert!(engine.jobs.answer(id, again.id, "overwrite", true, None).unwrap());
    // the source of that other name meets what the job itself wrote there:
    // "overwrite for all" does not answer that; it is asked, as a twin
    let twin = asked(&engine, id);
    assert_eq!((twin.kind, twin.code.as_str()), ("exists", "twin"));
    assert!(twin.path.to_string_lossy().ends_with(other), "{:?}", twin.path);
    assert!(engine.jobs.answer(id, twin.id, "overwrite", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    // the first went to the other name, then the two others replaced what was there
    for name in ["a", "b", "c"] {
        let want: &[u8] = if name == first { b"old" } else { b"new" };
        assert_eq!(t.read(&format!("dst/many/{name}")), want, "{name}, first {first}");
    }
    assert_eq!(s.counters.files_done, 3);

    // the answer cancel ends the job
    fresh(&t);
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src.txt"], Some("dst"), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert!(engine.jobs.answer(id, q.id, "cancel", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(t.read("dst/src.txt"), b"SOURCE-01");
    // and so does cancel while it waits
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src.txt"], Some("dst"), Options::default())).unwrap();
    asked(&engine, id);
    assert!(engine.jobs.cancel(id));
    assert_eq!(end(&engine, id).state, State::Cancelled);
    crate::testutil::idle(&engine);
}

#[test]
fn what_is_in_the_way_of_a_folder_or_a_link() {
    let t = TempTree::new("job-kinds");
    let engine = Engine::new();
    t.dir("src/sub");
    t.file("src/sub/f", b"f");
    t.dir("dst/src");
    t.dir("outside");
    // a file has the name of a folder: skip leaves it, overwrite replaces it
    t.file("dst/src/sub", b"a file");
    let s = done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word("skip"))])));
    assert_eq!(t.read("dst/src/sub"), b"a file");
    assert_eq!(s.counters.skipped, 1);
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    assert_eq!(t.read("dst/src/sub/f"), b"f");
    // a link to a folder has the name of a folder: it is never entered
    fs::remove_dir_all(t.native("dst/src/sub")).unwrap();
    folder_link(&t, "outside", "dst/src/sub");
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word("append"))])));
    assert!(tree(&t, "outside").is_empty());
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    assert!(tree(&t, "outside").is_empty(), "the link went, not what it points to");
    assert_eq!(t.read("dst/src/sub/f"), b"f");
    // a file meets a folder of its name: nothing writes over a folder,
    // with something in it or empty; the job says so and copies nothing
    t.file("lone", b"x");
    t.dir("dst/lone/keep");
    t.file("bare", b"y");
    t.dir("dst/bare");
    for policy in ["overwrite", "newer", "append", "resume"] {
        let id = engine.jobs.submit(spec(Kind::Copy, &t, &["lone", "bare"], Some("dst"), opts(&[("exists", word(policy))]))).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, s.counters.skipped, s.counters.files_done), (State::Done, 0, 2, 0), "{policy}");
        assert_eq!(log(&engine, id), vec!["folder-in-the-way", "folder-in-the-way"], "{policy}");
        assert_eq!(tree(&t, "dst/lone"), vec!["keep/"]);
        assert!(t.native("dst/bare").is_dir());
    }
    // asked: the question has its own code, and "overwrite" changes nothing
    let id = engine.jobs.submit(spec(Kind::Move, &t, &["lone"], Some("dst"), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("exists", "folder-in-the-way"));
    assert!(engine.jobs.answer(id, q.id, "overwrite", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.skipped), (State::Done, 1));
    assert_eq!(tree(&t, "dst/lone"), vec!["keep/"]);
    assert_eq!(t.read("lone"), b"x", "a move keeps the source");
    // a new name is still an answer
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["lone"], Some("dst"), opts(&[("exists", word("rename"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.files_done, 1);
    assert_eq!(t.read("dst/lone (2)"), b"x");
}

#[test]
fn a_read_error_is_asked_about_and_tried_again() {
    let t = TempTree::new("job-retry");
    t.file("f", &[4u8; 20_000]);
    t.file("g", b"second");
    t.dir("dst");
    let engine = Engine::new();
    let failing = Far::install(&engine);
    failing.store(2, Ordering::SeqCst);
    let wanted = Spec::new(Kind::Copy, vec![Far::loc(&t, "f"), Far::loc(&t, "g")], Some(loc(&t, "dst")), opts(&[("chunk", Value::Int(4096))]));
    let id = engine.jobs.submit(wanted).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("error", "io"));
    assert_eq!(q.path.to_string_lossy(), format!("far:{}", t.path("f")));
    assert!(engine.jobs.answer(id, q.id, "retry", true, None).unwrap());
    // "for all" does not hold for retry: the second failure asks again
    let q2 = asked(&engine, id);
    assert!(q2.id > q.id);
    assert!(engine.jobs.answer(id, q2.id, "retry", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!(t.read("dst/f"), vec![4u8; 20_000]);
    assert_eq!((s.counters.errors, s.counters.files_done, s.counters.bytes_done), (0, 2, 20_006));
    // skip leaves the file out and nothing of it behind; skip-all asks no more
    failing.store(1, Ordering::SeqCst);
    let again = |sources: Vec<Location>| Spec::new(Kind::Copy, sources, Some(loc(&t, "dst")), opts(&[("exists", word("overwrite"))]));
    fs::remove_file(t.native("dst/f")).unwrap();
    let id = engine.jobs.submit(again(vec![Far::loc(&t, "f"), Far::loc(&t, "g")])).unwrap();
    let q = asked(&engine, id);
    assert!(engine.jobs.answer(id, q.id, "skip-all", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 1));
    assert_eq!(tree(&t, "dst"), vec!["g"]);
    assert_eq!(log(&engine, id), vec!["io"]);
    // the option `errors`: skip, or fail the job with the error
    failing.store(1, Ordering::SeqCst);
    let wanted = Spec::new(Kind::Copy, vec![Far::loc(&t, "f")], Some(loc(&t, "dst")), opts(&[("errors", word("cancel"))]));
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Failed);
    assert_eq!(s.error.as_ref().map(|e| e.code), Some(Code::Io));
    assert_eq!(tree(&t, "dst"), vec!["g"]);
    // a source that is not there is an error of that source; the others go on
    let wanted = spec(Kind::Copy, &t, &["nosuch", "g"], Some("dst"), opts(&[("errors", word("skip")), ("exists", word("overwrite"))]));
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 1));
    assert_eq!(log(&engine, id), vec!["not-found"]);
    // a destination that is not there fails the job
    let id = engine.jobs.submit(self::spec(Kind::Copy, &t, &["g"], Some("no/such/folder"), Options::default())).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Failed);
    assert_eq!(s.error.map(|e| e.code), Some(Code::NotFound));
}

#[test]
fn a_panic_inside_one_job_leaves_the_queue_working() {
    let t = TempTree::new("job-panic");
    t.file("f", &[1u8; 9000]);
    t.dir("dst");
    let engine = Engine::new();
    let bad = seamed(spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[("chunk", Value::Int(4096))])), |_, point, _| {
        if point == "chunk" {
            panic!("a job fails on purpose");
        }
    });
    let id = engine.jobs.submit(bad).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Failed);
    assert_eq!(s.error.map(|e| e.code), Some(Code::Internal));
    // the writer went with the panic: no part file, no file
    assert!(tree(&t, "dst").is_empty());
    // the queue takes and runs the next job, and the engine gets idle
    done(&engine, spec(Kind::Copy, &t, &["f"], Some("dst"), Options::default()));
    assert_eq!(t.read("dst/f").len(), 9000);
    crate::testutil::idle(&engine);
    assert!(!engine.busy());
}

#[test]
fn many_jobs_leave_no_thread_and_the_list_stays_short() {
    let t = TempTree::new("job-many");
    t.file("f", b"small");
    t.dir("dst");
    let engine = Engine::new();
    let mut ids = Vec::new();
    for i in 0..200 {
        ids.push(engine.jobs.submit(spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[("name", word(&format!("f{i}")))]))).unwrap());
    }
    crate::testutil::idle(&engine);
    assert_eq!(tree(&t, "dst").len(), 200);
    let list = engine.jobs.list();
    assert_eq!(list.len(), crate::jobs::ENDED_KEEP);
    assert!(list.iter().all(|s| s.state == State::Done));
    assert_eq!(list.last().map(|s| s.id), ids.last().copied());
    // the threads of this engine are gone, every one (those of the other
    // tests of this process are not counted here)
    let began = Instant::now();
    while engine.threads() > 0 && began.elapsed() < Duration::from_secs(10) {
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(engine.threads(), 0);
    // and the count does count: a job that is held has its thread
    let held = Arc::new(AtomicBool::new(true));
    let gate = held.clone();
    let id = engine.jobs.submit(seamed(spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[("name", word("held"))])), move |_, _, _| {
        while gate.load(Ordering::Acquire) {
            std::thread::sleep(Duration::from_millis(1));
        }
    })).unwrap();
    let began = Instant::now();
    while engine.threads() == 0 && began.elapsed() < Duration::from_secs(10) {
        std::thread::sleep(Duration::from_millis(1));
    }
    assert_eq!(engine.threads(), 1);
    held.store(false, Ordering::Release);
    assert_eq!(end(&engine, id).state, State::Done);
    let began = Instant::now();
    while engine.threads() > 0 && began.elapsed() < Duration::from_secs(10) {
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(engine.threads(), 0);
}

#[test]
fn links_in_a_circle() {
    let t = TempTree::new("job-loop");
    t.dir("src/a");
    t.file("src/a/f", b"f");
    folder_link(&t, "src", "src/a/back");
    t.dir("dst");
    t.dir("dst2");
    let engine = Engine::new();
    // a link is copied as a link: the circle is no circle for the job
    let s = done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()));
    assert_eq!(tree(&t, "dst"), vec!["src/", "src/a/", "src/a/back", "src/a/f"]);
    assert_eq!(s.counters.files_done, 2);
    let p = crate::local::LocalProvider::new();
    let back = p.stat(&t.path("dst/src/a/back"), false, &Control::new()).unwrap();
    assert!(back.flags & LINK != 0 && back.flags & DIR != 0);
    // told to follow, it ends where the circle closes, with a log line
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src"], Some("dst2"), opts(&[("follow_links", Value::Bool(true))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!(tree(&t, "dst2"), vec!["src/", "src/a/", "src/a/f"]);
    assert_eq!(log(&engine, id), vec!["loop"]);
    assert_eq!(s.counters.errors, 1);
    // a size and a delete never follow: the link counts as one entry and goes as one
    let id = engine.jobs.submit(spec(Kind::Size, &t, &["src"], None, Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    let r = engine.jobs.results(id, 0, 10).unwrap();
    assert_eq!(r, vec![vec![Value::Text(t.path("src")), Value::Int(2), Value::Int(2), Value::Int(1)]]);
    done(&engine, spec(Kind::Delete, &t, &["dst/src/a"], None, opts(&[("trash", Value::Bool(false))])));
    assert_eq!(tree(&t, "dst"), vec!["src/"]);
    assert_eq!(t.read("src/a/f"), b"f");
}

#[test]
fn a_folder_does_not_go_into_itself() {
    let t = TempTree::new("job-itself");
    t.dir("a/b/c");
    t.file("a/f", b"f");
    let engine = Engine::new();
    for kind in [Kind::Copy, Kind::Move] {
        for dest in ["a", "a/b", "a/b/c"] {
            let id = engine.jobs.submit(spec(kind, &t, &["a"], Some(dest), Options::default())).unwrap();
            let s = end(&engine, id);
            assert_eq!(s.state, State::Done);
            assert_eq!(log(&engine, id), vec![INTO_ITSELF], "{kind:?} into {dest}");
            assert_eq!(s.counters.errors, 1);
            assert_eq!(tree(&t, ""), vec!["a/", "a/b/", "a/b/c/", "a/f"], "{kind:?} into {dest}");
        }
    }
    // by what the folders are, not by their names: through a link to the folder
    folder_link(&t, "a/b", "alias");
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["a"], Some("alias"), Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![INTO_ITSELF]);
    assert_eq!(tree(&t, "a"), vec!["b/", "b/c/", "f"]);
}

#[test]
fn the_same_file_is_told_by_what_it_is() {
    let t = TempTree::new("job-same");
    t.dir("d/sub");
    t.file("d/f", b"data");
    let engine = Engine::new();
    let p = crate::local::LocalProvider::new();
    // onto itself: a copy and a move leave it, whatever they were told
    for kind in [Kind::Copy, Kind::Move] {
        for policy in ["overwrite", "append", "rename"] {
            let id = engine.jobs.submit(spec(kind, &t, &["d/f", "d/sub"], Some("d"), opts(&[("exists", word(policy))]))).unwrap();
            let s = end(&engine, id);
            assert_eq!(s.state, State::Done);
            assert_eq!(log(&engine, id), vec![SAME_FILE, SAME_FILE], "{kind:?} {policy}");
            assert_eq!(tree(&t, "d"), vec!["f", "sub/"]);
            assert_eq!(t.read("d/f"), b"data");
        }
    }
    // the same folder reached by another path
    folder_link(&t, "d", "alias");
    let id = engine.jobs.submit(spec(Kind::Move, &t, &["d/f"], Some("alias"), opts(&[("exists", word("overwrite"))]))).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![SAME_FILE]);
    assert_eq!(t.read("d/f"), b"data");
    // two names of one file
    p.link(LinkKind::Hard, &t.path("d/f"), &t.path("d/twin"), &Control::new()).unwrap();
    t.dir("e");
    p.link(LinkKind::Hard, &t.path("d/f"), &t.path("e/f"), &Control::new()).unwrap();
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["d/f"], Some("e"), opts(&[("exists", word("append"))]))).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![SAME_FILE]);
    assert_eq!(t.read("e/f"), b"data");
    // a move onto another name of the same file removes the source name
    let s = done(&engine, spec(Kind::Move, &t, &["d/f"], Some("e"), opts(&[("exists", word("skip"))])));
    assert_eq!(s.counters.files_done, 1);
    assert_eq!(tree(&t, "d"), vec!["sub/", "twin"]);
    assert_eq!(t.read("e/f"), b"data");
    let s = done(&engine, spec(Kind::Move, &t, &["d/twin"], Some("d"), opts(&[("name", word("f")), ("exists", word("skip"))])));
    assert_eq!(s.counters.files_done, 1);
    assert_eq!(tree(&t, "d"), vec!["f", "sub/"]);
    // a name that differs by case only
    let s = done(&engine, spec(Kind::Move, &t, &["d/f"], Some("d"), opts(&[("name", word("F")), ("exists", word("skip"))])));
    assert_eq!(tree(&t, "d"), vec!["F", "sub/"]);
    assert_eq!(s.counters.files_done, 1);
    let s = done(&engine, spec(Kind::Move, &t, &["d/sub"], Some("d"), opts(&[("name", word("SUB")), ("exists", word("skip"))])));
    assert_eq!(tree(&t, "d"), vec!["F", "SUB/"]);
    assert_eq!(s.counters.files_done, 1);
    // a copy to that name: one entry where names are blind to case
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["d/F"], Some("d"), opts(&[("name", word("f")), ("exists", word("overwrite"))]))).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    if cfg!(windows) {
        assert_eq!(log(&engine, id), vec![SAME_FILE]);
        assert_eq!(tree(&t, "d"), vec!["F", "SUB/"]);
    } else {
        assert_eq!(tree(&t, "d"), vec!["F", "SUB/", "f"]);
    }
}

#[test]
fn delete_for_good() {
    let t = TempTree::new("job-delete");
    t.dir("tree/a/b");
    t.dir("tree/empty");
    t.file("tree/a/f", &[1u8; 100]);
    t.file("tree/a/b/g", &[1u8; 50]);
    t.file("tree/read only", b"ro");
    t.file("single", b"s");
    t.dir("outside");
    t.file("outside/precious", b"keep");
    folder_link(&t, "outside", "tree/a/out");
    let mut perms = fs::metadata(t.native("tree/read only")).unwrap().permissions();
    perms.set_readonly(true);
    fs::set_permissions(t.native("tree/read only"), perms).unwrap();
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Delete, &t, &["tree", "single"], None, opts(&[("trash", Value::Bool(false))])));
    assert_eq!(tree(&t, ""), vec!["outside/", "outside/precious"]);
    let c = s.counters;
    assert_eq!((c.files_done, c.files_total, c.errors), (5, Some(5), 0));
    assert_eq!(c.bytes_done, 100 + 50 + 2 + 1);
    // something that is not there
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["nosuch"], None, opts(&[("trash", Value::Bool(false)), ("errors", word("skip"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.errors, 1);
}

#[cfg(windows)]
#[test]
fn a_long_path_on_windows() {
    let t = TempTree::new("job-long");
    let part = "a-folder-name-of-fifty-characters-0123456789-abcdef";
    let deep = format!("src/{}", [part; 6].join("/"));
    t.dir(&deep);
    t.file(&format!("{deep}/deep file.txt"), b"deep");
    t.dir("dst");
    assert!(t.path(&deep).len() > 300);
    let engine = Engine::new();
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()));
    assert_eq!(t.read(&format!("dst/{deep}/deep file.txt")), b"deep");
    let s = done(&engine, spec(Kind::Move, &t, &[&format!("dst/{deep}/deep file.txt")], Some(&deep), opts(&[("name", word("moved.txt"))])));
    assert_eq!(s.counters.files_done, 1);
    assert_eq!(t.read(&format!("{deep}/moved.txt")), b"deep");
    done(&engine, spec(Kind::Delete, &t, &["src", "dst"], None, opts(&[("trash", Value::Bool(false))])));
    assert!(tree(&t, "").is_empty());
}

#[test]
fn folders_are_made() {
    let t = TempTree::new("job-mkdir");
    t.file("file", b"x");
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Mkdir, &t, &["one", "two/three/four", "two/three/five and six"], None, Options::default()));
    assert_eq!(tree(&t, ""), vec!["file", "one/", "two/", "two/three/", "two/three/five and six/", "two/three/four/"]);
    assert_eq!((s.counters.files_done, s.counters.files_total), (3, Some(3)));
    // a folder that is there, and a file in the way
    let id = engine.jobs.submit(spec(Kind::Mkdir, &t, &["one", "file/below"], None, opts(&[("errors", word("skip"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 2));
    assert_eq!(log(&engine, id), vec!["exists", "not-a-directory"]);
}

#[test]
fn links_are_made() {
    let t = TempTree::new("job-link");
    t.dir("target dir");
    t.file("target dir/inside", b"in");
    t.file("file", b"content");
    t.dir("links");
    let engine = Engine::new();
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    done(&engine, spec(Kind::Link, &t, &["file"], Some("links"), opts(&[("link", word("hard")), ("name", word("hard"))])));
    assert_eq!(t.read("links/hard"), b"content");
    let (a, b) = (p.stat(&t.path("file"), false, &ctl).unwrap().stat.unwrap(), p.stat(&t.path("links/hard"), false, &ctl).unwrap().stat.unwrap());
    assert_eq!((a.dev, a.ino), (b.dev, b.ino));
    done(&engine, spec(Kind::Link, &t, &["file", "target dir"], Some("links"), Options::default()));
    assert_eq!(t.read("links/file"), b"content");
    assert_eq!(t.read("links/target dir/inside"), b"in");
    assert!(p.stat(&t.path("links/file"), false, &ctl).unwrap().flags & LINK != 0);
    assert_eq!(p.read_link(&t.path("links/file"), &ctl).unwrap(), t.path("file"));
    // a link text of the caller's own
    done(&engine, spec(Kind::Link, &t, &["file"], Some("links"), opts(&[("name", word("relative")), ("text", word("hard"))])));
    assert_eq!(t.read("links/relative"), b"content");
    #[cfg(windows)]
    {
        done(&engine, spec(Kind::Link, &t, &["target dir"], Some("links"), opts(&[("link", word("junction")), ("name", word("junction"))])));
        assert_eq!(t.read("links/junction/inside"), b"in");
        let dir = crate::provider::open_dir(&(Arc::new(crate::local::LocalProvider::new()) as Arc<dyn Provider>), &t.path("links"), true, &ctl).unwrap();
        let (text, kind) = dir.read_link(&Text::from("junction"), &ctl).unwrap();
        assert_eq!((text, kind), (t.path("target dir"), LinkKind::Junction));
        // a copy takes the junction as a junction
        t.dir("copy");
        done(&engine, spec(Kind::Copy, &t, &["links/junction"], Some("copy"), Options::default()));
        let copy = crate::provider::open_dir(&(Arc::new(crate::local::LocalProvider::new()) as Arc<dyn Provider>), &t.path("copy"), true, &ctl).unwrap();
        assert_eq!(copy.read_link(&Text::from("junction"), &ctl).unwrap(), (t.path("target dir"), LinkKind::Junction));
    }
    // the name is taken: an error of that source
    let id = engine.jobs.submit(spec(Kind::Link, &t, &["file"], Some("links"), opts(&[("errors", word("skip"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.errors, 1);
    assert_eq!(log(&engine, id), vec!["exists"]);
}

#[test]
fn attributes_are_set() {
    let t = TempTree::new("job-attrs");
    t.dir("d/sub");
    t.file("d/f", b"f");
    t.file("d/sub/g", b"g");
    let engine = Engine::new();
    let when = 1_234_567_890_000_000_000i128;
    let s = done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("mtime_ns", Value::Int(when)), ("recursive", Value::Bool(true))])));
    assert_eq!(s.counters.files_done, 4);
    for rel in ["d", "d/f", "d/sub", "d/sub/g"] {
        assert_eq!(mtime_ns(&t, rel), when, "{rel}");
    }
    // without `recursive` only the source
    done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("mtime_ns", Value::Int(when + 1_000_000_000))])));
    assert_eq!(mtime_ns(&t, "d"), when + 1_000_000_000);
    assert_eq!(mtime_ns(&t, "d/f"), when);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = |rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
        done(&engine, spec(Kind::Attrs, &t, &["d/f"], None, opts(&[("mode", Value::Int(0o640))])));
        assert_eq!(mode("d/f"), 0o640);
        done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("mode_set", Value::Int(0o100)), ("mode_clear", Value::Int(0o077)), ("recursive", Value::Bool(true))])));
        assert_eq!((mode("d/f"), mode("d/sub/g") & 0o177), (0o700, 0o100));
        // a link below the start is not followed
        t.file("victim", b"v");
        fs::set_permissions(t.native("victim"), fs::Permissions::from_mode(0o600)).unwrap();
        std::os::unix::fs::symlink(t.native("victim"), t.native("d/link")).unwrap();
        done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("mode", Value::Int(0o777)), ("mtime_ns", Value::Int(when)), ("recursive", Value::Bool(true))])));
        assert_eq!(mode("victim"), 0o600);
        assert_ne!(mtime_ns(&t, "victim"), when);
        assert_eq!(mode("d/sub/g"), 0o777);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        let bits = |rel: &str| fs::metadata(t.native(rel)).unwrap().file_attributes() & 0x7;
        done(&engine, spec(Kind::Attrs, &t, &["d/f"], None, opts(&[("attrs_set", Value::Int(0x3))])));
        assert_eq!(bits("d/f"), 0x3);
        done(&engine, spec(Kind::Attrs, &t, &["d/f"], None, opts(&[("attrs_clear", Value::Int(0x1))])));
        assert_eq!(bits("d/f"), 0x2);
    }
}

#[test]
fn checksums() {
    let t = TempTree::new("job-sum");
    t.dir("d/sub");
    t.file("d/abc", b"abc");
    t.file("d/empty", b"");
    t.file("d/sub/big", &vec![b'a'; 1_000_000]);
    let engine = Engine::new();
    let hex = |algo: &str, rel: &str| -> String {
        let id = engine.jobs.submit(spec(Kind::Checksum, &t, &[rel], None, opts(&[("algo", word(algo)), ("chunk", Value::Int(8192))]))).unwrap();
        assert_eq!(end(&engine, id).state, State::Done);
        let r = engine.jobs.results(id, 0, 10).unwrap();
        assert_eq!(r.len(), 1);
        assert_eq!(r[0][0], Value::Text(t.path(rel)));
        match &r[0][1] {
            Value::Text(h) => h.to_string_lossy(),
            other => panic!("{other:?}"),
        }
    };
    // the vectors of FIPS 180-2, RFC 1321 and the zlib documentation
    assert_eq!(hex("sha256", "d/abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    assert_eq!(hex("sha256", "d/empty"), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    assert_eq!(hex("sha256", "d/sub/big"), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
    assert_eq!(hex("md5", "d/abc"), "900150983cd24fb0d6963f7d28e17f72");
    assert_eq!(hex("md5", "d/sub/big"), "7707d6ae4e027c70eea2a935c2296f21");
    assert_eq!(hex("crc32", "d/abc"), "352441c2");
    // a folder: every file below it, and the lines of sha256sum in a file
    let s = done(&engine, Spec::new(Kind::Checksum, vec![loc(&t, "d")], Some(loc(&t, "sums.txt")), Options::default()));
    assert_eq!((s.counters.files_done, s.counters.files_total, s.counters.bytes_done), (3, Some(3), 1_000_003));
    let text = String::from_utf8(t.read("sums.txt")).unwrap();
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!(
        lines,
        vec![
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad *d/abc",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 *d/empty",
            "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0 *d/sub/big",
        ]
    );
}

#[test]
fn leftover_part_files_are_found_and_left() {
    let t = TempTree::new("job-parts");
    t.dir("a/deep/er");
    t.dir("b");
    t.dir("a/folder.connav-part");
    t.file("a/file.txt.connav-part", b"half");
    t.file("a/deep/er/x.connav-part", b"");
    t.file("a/deep/not a part.txt", b"x");
    t.file("a/.connav-part", b"only the ending");
    // the name a writer gives the part file of a target with a long name
    let long = "n".repeat(250);
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let mut w = p.open_write(&t.path(&format!("b/{long}")), &WriteOptions::default(), &ctl).unwrap();
    w.write(b"long").unwrap();
    let long_part: String = tree(&t, "b").pop().unwrap();
    assert!(long_part.len() <= 255 && long_part.contains('~') && long_part.ends_with(PART_SUFFIX), "{long_part}");
    // a link to a folder with part files is not entered
    t.dir("outside");
    t.file("outside/o.connav-part", b"o");
    folder_link(&t, "outside", "a/link");
    let engine = Engine::new();
    let before = tree(&t, "");
    let id = engine.jobs.submit(spec(Kind::Parts, &t, &["a", "b"], None, Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    let mut found: Vec<(String, Value)> = engine.jobs.results(id, 0, 100).unwrap().into_iter().map(|r| match &r[0] {
        Value::Text(path) => (path.to_string_lossy(), r[1].clone()),
        other => panic!("{other:?}"),
    }).collect();
    found.sort_by(|a, b| a.0.cmp(&b.0));
    let want = vec![
        (t.path("a/deep/er/x.connav-part").to_string_lossy(), Value::Int(0)),
        (t.path("a/file.txt.connav-part").to_string_lossy(), Value::Int(4)),
        (t.path(&format!("b/{long_part}")).to_string_lossy(), Value::Int(4)),
    ];
    assert_eq!(found, want);
    // only where it was told to look
    let id = engine.jobs.submit(spec(Kind::Parts, &t, &["a"], None, opts(&[("recursive", Value::Bool(false))]))).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(engine.jobs.results(id, 0, 100).unwrap().len(), 1);
    // it looked and removed nothing
    assert_eq!(tree(&t, ""), before);
    w.abort();
}

/// Answers the job's next question.
pub(super) fn answer(engine: &Engine, id: u64, choice: &str, for_all: bool) -> Question {
    let q = asked(engine, id);
    assert!(engine.jobs.answer(id, q.id, choice, for_all, None).unwrap());
    q
}

#[test]
fn what_cannot_go_to_the_trash_is_asked_about() {
    let t = TempTree::new("job-no-trash");
    for name in ["a", "b", "c", "d", "e"] {
        t.file(name, b"x");
    }
    let engine = Engine::new();
    // a place that has no trash: the files of another provider
    Far::install(&engine);
    let delete = |names: &[&str], options: Options| Spec::new(Kind::Delete, names.iter().map(|n| Far::loc(&t, n)).collect(), None, options);
    let id = engine.jobs.submit(delete(&["a", "b", "c", "d"], Options::default())).unwrap();
    // nothing is deleted before the answer
    let q = answer(&engine, id, "skip", false);
    assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH));
    assert!(q.path.to_string_lossy().starts_with("far:"));
    assert_eq!(tree(&t, ""), vec!["a", "b", "c", "d", "e"]);
    // "delete" removes this one for good; "for all" the others too
    answer(&engine, id, "delete", false);
    answer(&engine, id, "delete", true);
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.skipped, s.counters.files_done, s.counters.files_total), (State::Done, 1, 3, Some(4)));
    assert_eq!(tree(&t, ""), vec!["a", "e"]);
    assert_eq!(log(&engine, id), vec![NO_TRASH]);
    // the answer cancel ends the job with everything in place
    let id = engine.jobs.submit(delete(&["a", "e"], Options::default())).unwrap();
    answer(&engine, id, "cancel", false);
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(tree(&t, ""), vec!["a", "e"]);
    // nobody to ask: the option decides, and its default is to ask
    let s = done(&engine, delete(&["a"], opts(&[("no_trash", word("skip"))])));
    assert_eq!(s.counters.skipped, 1);
    assert_eq!(tree(&t, ""), vec!["a", "e"]);
    done(&engine, delete(&["a"], opts(&[("no_trash", word("delete"))])));
    assert_eq!(tree(&t, ""), vec!["e"]);
}

/// While it lives, what a job of the test deletes below the test folder
/// goes to the home trash `rel` of that folder and not to the trash of the
/// user who runs the test.
#[cfg(unix)]
pub(super) struct HomeTrash {
    below: std::path::PathBuf,
}

#[cfg(unix)]
impl HomeTrash {
    pub fn at(t: &TempTree, rel: &str) -> HomeTrash {
        let below = t.native("");
        crate::events::lock(&crate::trash::platform::TEST_HOMES).push((below.clone(), t.native(rel)));
        HomeTrash { below }
    }
}

#[cfg(unix)]
impl Drop for HomeTrash {
    fn drop(&mut self) {
        crate::events::lock(&crate::trash::platform::TEST_HOMES).retain(|(below, _)| *below != self.below);
    }
}

#[cfg(unix)]
#[test]
fn a_delete_goes_to_the_trash() {
    let t = TempTree::new("job-trash");
    t.dir("work/folder");
    t.file("work/folder/inside", b"inside");
    t.file("work/doc.txt", b"doc");
    t.file("work/kept", b"kept");
    let engine = Engine::new();
    // the trash of this test, in the test's own folder
    let home = HomeTrash::at(&t, "home/Trash");
    let s = done(&engine, spec(Kind::Delete, &t, &["work/doc.txt", "work/folder"], None, Options::default()));
    drop(home);
    assert_eq!((s.counters.files_done, s.counters.files_total, s.counters.errors), (2, Some(2), 0));
    assert_eq!(tree(&t, "work"), vec!["kept"]);
    // found in the trash, with the records
    assert_eq!(
        tree(&t, "home/Trash"),
        vec!["files/", "files/doc.txt", "files/folder/", "files/folder/inside", "info/", "info/doc.txt.trashinfo", "info/folder.trashinfo"]
    );
    assert_eq!(t.read("home/Trash/files/doc.txt"), b"doc");
    let record = String::from_utf8(t.read("home/Trash/info/folder.trashinfo")).unwrap();
    assert!(record.starts_with("[Trash Info]\nPath=/") && record.contains("/work/folder\nDeletionDate="), "{record}");
    // without a trash that can be used: a question, and the file stays
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["work/kept"], None, Options::default())).unwrap();
    let q = answer(&engine, id, "skip", false);
    assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH));
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("work/kept"), b"kept");
}

/// The entries of the Recycle Bins on the drive of `t` whose record names
/// a path that begins with `original`: the `$I` file of each (the record:
/// a header, then the path the entry had, in UTF-16), with its `$R`
/// companion (the entry itself).
#[cfg(windows)]
pub(super) fn in_recycle_bin(t: &TempTree, original: &Text) -> Vec<(std::path::PathBuf, std::path::PathBuf)> {
    let drive: String = t.root.to_string_lossy().chars().take(3).collect();
    let needle: Vec<u8> = original.to_wide().iter().flat_map(|u| u.to_le_bytes()).collect();
    let mut found = Vec::new();
    let Ok(users) = fs::read_dir(format!("{drive}$Recycle.Bin")) else { return found };
    for user in users.flatten() {
        let Ok(items) = fs::read_dir(user.path()) else { continue };
        for item in items.flatten() {
            let name = item.file_name().to_string_lossy().into_owned();
            let Some(rest) = name.strip_prefix("$I") else { continue };
            let Ok(record) = fs::read(item.path()) else { continue };
            if record.windows(needle.len()).any(|w| w == needle.as_slice()) {
                found.push((item.path(), user.path().join(format!("$R{rest}"))));
            }
        }
    }
    found
}

/// Takes out of the Recycle Bin, when it goes, every entry that came from
/// below the test folder of `t`, and only those: an entry is the test's own
/// when its record names a path inside that folder, whose name is random.
/// It goes when the test ends, by a panic too, so a test that fails leaves
/// nothing in the bin of the user who runs it. Holds the lock of the tests
/// that use the bin or stand in for it.
#[cfg(windows)]
pub(super) struct BinGuard<'a> {
    t: &'a TempTree,
    _lock: std::sync::MutexGuard<'static, ()>,
}

#[cfg(windows)]
impl<'a> BinGuard<'a> {
    pub fn new(t: &'a TempTree) -> BinGuard<'a> {
        BinGuard { t, _lock: crate::events::lock(&crate::trash::platform::TEST_LOCK) }
    }

    /// The test's own entries in the bin.
    pub fn own(&self) -> Vec<(std::path::PathBuf, std::path::PathBuf)> {
        let mut below = self.t.root.clone();
        below.push_str("\\");
        in_recycle_bin(self.t, &below)
    }
}

#[cfg(windows)]
impl Drop for BinGuard<'_> {
    fn drop(&mut self) {
        use crate::trash::platform::{TEST_ROOM, TEST_SHELL, TEST_VOLUME};
        TEST_ROOM.store(0, Ordering::SeqCst);
        *crate::events::lock(&TEST_VOLUME) = None;
        *crate::events::lock(&TEST_SHELL) = None;
        for (record, kept) in self.own() {
            if kept.is_dir() {
                let _ = fs::remove_dir_all(&kept);
            } else {
                let _ = fs::remove_file(&kept);
            }
            let _ = fs::remove_file(&record);
        }
    }
}

#[cfg(windows)]
#[test]
fn a_test_that_fails_leaves_nothing_in_the_recycle_bin() {
    let t = TempTree::new("job-recycle-guard");
    t.dir("work/folder");
    t.file("work/folder/inside", b"inside");
    t.file("work/doc", b"doc");
    let engine = Engine::new();
    // a test that puts two entries into the bin and then fails
    let failed = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let bin = BinGuard::new(&t);
        let s = done(&engine, spec(Kind::Delete, &t, &["work/doc", "work/folder"], None, opts(&[("no_trash", word("skip"))])));
        if s.counters.skipped != 0 {
            eprintln!("this drive has no Recycle Bin: the test of the guard is skipped");
            return false;
        }
        assert_eq!(bin.own().len(), 2);
        std::panic::resume_unwind(Box::new("a failure on purpose"));
    }));
    if let Ok(false) = failed {
        return;
    }
    assert!(failed.is_err());
    // the guard went with the panic and took both entries out again
    let mut below = t.root.clone();
    below.push_str("\\");
    assert!(in_recycle_bin(&t, &below).is_empty());
    assert!(tree(&t, "work").is_empty());
}

#[cfg(windows)]
#[test]
fn a_delete_goes_to_the_recycle_bin() {
    use crate::trash::platform::TEST_ROOM;
    let t = TempTree::new("job-recycle");
    // declared after the tree: it goes first, and cleans the bin on a panic too
    let bin = BinGuard::new(&t);
    t.dir("work/folder");
    t.file("work/folder/inside", b"inside");
    t.file("work/doc \u{e4}.txt", b"doc");
    t.file("work/kept", &[1u8; 100]);
    t.dir("outside");
    t.file("outside/precious", b"keep");
    t.junction("work/link", "outside");
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Delete, &t, &["work/doc \u{e4}.txt", "work/folder"], None, opts(&[("no_trash", word("skip"))])));
    if s.counters.skipped != 0 {
        // a machine whose bin is switched off, or a drive without one
        eprintln!("this drive has no Recycle Bin ({:?}): the test of the bin itself is skipped", log(&engine, s.id));
    } else {
        assert_eq!((s.counters.files_done, s.counters.files_total, s.counters.errors), (2, Some(2), 0));
        assert_eq!(tree(&t, "work"), vec!["kept", "link"]);
        // found in the bin: the record names the path, the companion holds the bytes
        assert_eq!(bin.own().len(), 2);
        for (rel, is_dir) in [("work/doc \u{e4}.txt", false), ("work/folder", true)] {
            let found = in_recycle_bin(&t, &t.path(rel));
            assert_eq!(found.len(), 1, "{rel}");
            let kept = &found[0].1;
            if is_dir {
                assert_eq!(fs::read(kept.join("inside")).unwrap(), b"inside");
            } else {
                assert_eq!(fs::read(kept).unwrap(), b"doc");
            }
        }
    }
    // what the shell would delete for good is asked about instead. A
    // link: never handed to the shell
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["work/link"], None, Options::default())).unwrap();
    let q = answer(&engine, id, "skip", false);
    assert_eq!((q.kind, q.code.as_str(), q.path.clone()), ("trash", NO_TRASH, t.path("work/link")));
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("outside/precious"), b"keep");
    // a file too big for the bin
    TEST_ROOM.store(10, Ordering::SeqCst);
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["work/kept"], None, Options::default())).unwrap();
    let q = answer(&engine, id, "skip", false);
    TEST_ROOM.store(0, Ordering::SeqCst);
    assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH));
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![NO_TRASH]);
    assert_eq!(engine.jobs.log(id, 0, 1).unwrap()[0].detail.as_deref(), Some("too big for the Recycle Bin"));
    assert_eq!(t.read("work/kept").len(), 100);
    // a path the shell call cannot take: the entry itself, or one inside a folder
    let long = "a-folder-name-of-fifty-characters-0123456789-abcdef";
    let deep = format!("deep/{}", [long; 5].join("/"));
    t.dir(&deep);
    t.file(&format!("{deep}/file"), b"deep");
    assert!(t.path(&deep).len() > 260);
    for source in ["deep", deep.as_str()] {
        let id = engine.jobs.submit(spec(Kind::Delete, &t, &[source], None, Options::default())).unwrap();
        let q = answer(&engine, id, "skip", false);
        assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH), "{source}");
        assert_eq!(end(&engine, id).state, State::Done);
        assert_eq!(engine.jobs.log(id, 0, 1).unwrap()[0].detail.as_deref(), Some("the path is too long for the Recycle Bin"));
        assert_eq!(t.read(&format!("{deep}/file")), b"deep");
    }
    // told to delete it for good, the job does that itself, entry by entry
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["deep", "work/link"], None, Options::default())).unwrap();
    answer(&engine, id, "delete", true);
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 0));
    assert_eq!(tree(&t, ""), vec!["outside/", "outside/precious", "work/", "work/kept"]);
    // the guard takes the test's two entries out of the bin again
    drop(bin);
    let mut below = t.root.clone();
    below.push_str("\\");
    assert!(in_recycle_bin(&t, &below).is_empty());
}

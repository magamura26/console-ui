//! The SFTP panels against a program that stands in for ssh.
//!
//! No test starts ssh and none names a server. What the engine starts here
//! is this test program itself, with `--stand-in` as its first argument: it
//! then speaks SFTP version 3 on its input and output over one folder of
//! the test (`stand_in`), or breaks the protocol in the way a switch names.
//! On Unix the same tests run a second time over the system's own
//! `sftp-server`, by its full path, where there is one; it is given the
//! test's folder as its start folder and no path outside it is named.
//!
//! The program has no test harness (`harness = false`): the harness writes
//! to the output the stand-in speaks on. An argument that is no option is a
//! part of the names of the tests to run.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use connav_core::events::Value;
use connav_core::jobs::{Kind, LogKind, LogLine, Spec, State, Summary};
use connav_core::listing::ListingOptions;
use connav_core::ops::Options;
use connav_core::people::{ENTRIES_MOST, FILE_MOST, NAME_MOST, READS_MOST};
use connav_core::sftp::{ByCommand, OpenOptions, Opened, CHUNK, MAX_PACKET};
use connav_core::{Allowed, Engine, Error, Location, Text};

mod servers;

/// How long a test waits for something that must come.
const PATIENCE: Duration = Duration::from_secs(120);

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("--stand-in") {
        stand_in::run(&args[1..]);
        return;
    }
    if args.first().map(String::as_str) == Some("--names") {
        servers::names_shell(Path::new(&args[1]));
        return;
    }
    let wanted: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
    let tests: &[(&str, fn())] = &[
        ("a_session_opens_and_closes", a_session_opens_and_closes),
        ("a_folder_of_ten_thousand_entries", a_folder_of_ten_thousand_entries),
        ("a_short_read_is_no_end", a_short_read_is_no_end),
        ("a_status_is_the_error_of_the_call", a_status_is_the_error_of_the_call),
        ("a_length_over_the_limit_ends_the_session", a_length_over_the_limit_ends_the_session),
        ("an_answer_nobody_asked_for_ends_the_session", an_answer_nobody_asked_for_ends_the_session),
        ("a_process_that_dies_in_a_copy", a_process_that_dies_in_a_copy),
        ("a_server_that_never_answers", a_server_that_never_answers),
        ("a_program_that_refuses", a_program_that_refuses),
        ("the_engine_goes_and_the_process_with_it", the_engine_goes_and_the_process_with_it),
        ("a_server_that_reads_no_more", a_server_that_reads_no_more),
        ("a_server_without_room_for_the_last_bytes", a_server_without_room_for_the_last_bytes),
        ("stand_in_files", || files(&Stage::stand_in("files", &[]))),
        ("stand_in_files_with_the_rename_of_openssh", || files(&Stage::stand_in("posix", &["posix"]))),
        ("stand_in_trees", || trees(&Stage::stand_in("trees", &[]))),
        ("stand_in_replaces", || replaces(&Stage::stand_in("replaces", &[]))),
        ("real_files", || real(files)),
        ("real_trees", || real(trees)),
        ("real_replaces", || real(replaces)),
        ("real_rights", || real(rights)),
        ("stand_in_syncs", || syncs(&Stage::stand_in("syncs", &[]))),
        ("stand_in_syncs_with_the_rename_of_openssh", || syncs(&Stage::stand_in("syncs-posix", &["posix"]))),
        ("real_syncs", || real(syncs)),
        ("stand_in_syncs_of_links", || syncs_of_links(&Stage::stand_in("sync-links", &[]))),
        ("real_syncs_of_links", || real(syncs_of_links)),
        ("stand_in_links", || links(&Stage::stand_in("links", &[]))),
        ("stand_in_links_in_the_order_of_openssh", || links(&Stage::stand_in("links-posix", &["posix"]))),
        ("real_links", || real(links)),
        ("stand_in_links_of_a_server", || links_of_a_server(&foreign_stage())),
        ("real_links_of_a_server", || real(links_of_a_server)),
        ("stand_in_modes_of_a_server", || modes_of_a_server(&Stage::stand_in("modes", &[]))),
        ("real_modes_of_a_server", || real(modes_of_a_server)),
        ("stand_in_a_loop_on_a_server", || a_loop_on_a_server(&Stage::stand_in("loop", &[]))),
        ("real_a_loop_on_a_server", || real(a_loop_on_a_server)),
        ("stand_in_names", || names_of_a_job(&odd_stage())),
        ("real_names", || real(names_of_a_job)),
        ("stand_in_private_folders", || private_folders(&Stage::stand_in("private", &[]), How::Asked)),
        ("stand_in_private_folders_on_a_server_that_takes_no_mode", || private_folders(&Stage::stand_in("private-wide", &["wide"]), How::Set)),
        ("stand_in_private_folders_that_cannot_be_closed", || private_folders(&Stage::stand_in("private-fixed", &["wide", "fixed"]), How::Open)),
        ("real_private_folders", || real(|stage| private_folders(stage, How::Asked))),
        ("a_folder_that_a_server_does_not_remove", a_folder_that_a_server_does_not_remove),
        ("a_source_that_is_saved_while_it_moves_stays", a_source_that_is_saved_while_it_moves_stays),
        ("a_folder_that_becomes_a_link_while_it_is_deleted", a_folder_that_becomes_a_link_while_it_is_deleted),
        ("a_folder_that_becomes_a_link_before_a_file_is_replaced", a_folder_that_becomes_a_link_before_a_file_is_replaced),
        ("a_folder_further_up_that_becomes_a_link", a_folder_further_up_that_becomes_a_link),
        ("a_source_that_is_not_what_was_listed", a_source_that_is_not_what_was_listed),
        ("two_sessions_of_one_server", two_sessions_of_one_server),
        ("an_append_goes_into_the_file_that_was_asked_about", an_append_goes_into_the_file_that_was_asked_about),
        ("a_server_that_keeps_the_folder_of_a_look", a_server_that_keeps_the_folder_of_a_look),
        ("stand_in_private_folders_in_two_places", || private_folders_in_two_places(&Stage::stand_in("private-places", &["plain=shared=775", "plain=closed=750"]))),
        ("names_from_the_two_files", names_from_the_two_files),
        ("names_of_a_server_without_the_files", names_of_a_server_without_the_files),
        ("names_from_hostile_files", names_from_hostile_files),
        ("names_from_a_file_without_an_end", names_from_a_file_without_an_end),
        ("names_that_do_not_come", names_that_do_not_come),
        ("names_are_of_one_session", names_are_of_one_session),
        ("names_by_command", names_by_command),
        ("names_by_command_that_are_given_up", names_by_command_that_are_given_up),
    ];
    let (mut passed, mut failed, mut not_run) = (0, 0, 0);
    for (name, test) in tests {
        if !wanted.is_empty() && !wanted.iter().any(|w| name.contains(w.as_str())) {
            continue;
        }
        NOT_RUN.store(false, Ordering::Relaxed);
        match std::panic::catch_unwind(test) {
            Ok(()) if NOT_RUN.load(Ordering::Relaxed) => {
                not_run += 1;
                println!("test {name} ... not run: this system has not what it needs");
            }
            Ok(()) => {
                passed += 1;
                println!("test {name} ... ok");
            }
            Err(_) => {
                failed += 1;
                println!("test {name} ... FAILED");
            }
        }
    }
    println!("\ntest result: {}. {passed} passed; {failed} failed; {not_run} not run", if failed == 0 { "ok" } else { "FAILED" });
    if failed != 0 {
        std::process::exit(101);
    }
}

// ---------------------------------------------------------------------------
// the stage of a test
// ---------------------------------------------------------------------------

static STAGES: AtomicUsize = AtomicUsize::new(0);
/// The test that runs found no server of the system to run over.
static NOT_RUN: AtomicBool = AtomicBool::new(false);

/// A folder of the test below the system's folder for temporary files.
fn folder(tag: &str) -> PathBuf {
    let n = STAGES.fetch_add(1, Ordering::Relaxed);
    let path = std::env::temp_dir().join(format!("connav-sftp-{}-{n}-{tag}", std::process::id()));
    fs::create_dir_all(&path).expect("a folder for the test");
    // the path the system has for it (a link on the way, a short name)
    fs::canonicalize(&path).map(plain).expect("the folder of the test")
}

/// A path without the `\\?\` that Windows puts before a canonical one.
fn plain(path: PathBuf) -> PathBuf {
    match path.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
        Some(rest) => PathBuf::from(rest),
        None => path,
    }
}

fn text(path: &Path) -> Text {
    Text::from_os(path.as_os_str())
}

fn at(text: &str) -> Location {
    Location::parse(&text.into()).expect("a location")
}

fn here(path: &Path) -> Location {
    Location::local(&text(path)).expect("a local location")
}

/// An engine with one open session, and the folder the server shows.
struct Stage {
    engine: Engine,
    site: Text,
    /// The folder of this machine that the server shows.
    root: PathBuf,
    /// The location text of that folder on the server, without a `/` at its
    /// end.
    base: String,
    /// The stand-in holds this file while it runs.
    hold: Option<PathBuf>,
    /// A folder of the test that the server does not show.
    side: PathBuf,
}

/// Starts the stand-in with `switches` for the session `site` of `engine`.
fn open_stand_in(engine: &Engine, site: &str, root: &Path, hold: &Path, switches: &[&str], timeout: Duration) -> Result<Opened, Error> {
    let program = text(&std::env::current_exe().expect("the path of this program"));
    let mut args: Vec<Text> = vec!["--stand-in".into(), format!("root={}", root.display()).into(), format!("hold={}", hold.display()).into()];
    args.extend(switches.iter().map(|s| Text::from(*s)));
    engine.sftp.open(&site.into(), &program, &args, &OpenOptions { start: None, timeout, ..OpenOptions::default() })
}

impl Stage {
    fn stand_in(tag: &str, switches: &[&str]) -> Stage {
        let top = folder(tag);
        let (root, side, hold) = (top.join("served"), top.join("side"), top.join("hold"));
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&side).unwrap();
        let engine = Engine::new();
        let opened = open_stand_in(&engine, "stand", &root, &hold, switches, PATIENCE).expect("the stand-in opens");
        assert_eq!((opened.version, opened.home.to_string_lossy().as_str()), (3, "sftp:stand/"));
        Stage { engine, site: "stand".into(), root, base: "sftp:stand".into(), hold: Some(hold), side }
    }

    /// The system's own server over a folder of the test; None where the
    /// system has none.
    fn real(tag: &str) -> Option<Stage> {
        let program = ["/usr/lib/openssh/sftp-server", "/usr/libexec/openssh/sftp-server"].into_iter().find(|p| cfg!(unix) && Path::new(p).is_file())?;
        let top = folder(tag);
        let (root, side) = (top.join("served"), top.join("side"));
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&side).unwrap();
        let engine = Engine::new();
        // -e: its log goes to its error output, which the session collects
        let args: Vec<Text> = vec!["-e".into(), "-l".into(), "VERBOSE".into(), "-d".into(), text(&root)];
        let opened = engine.sftp.open(&"real".into(), &program.into(), &args, &OpenOptions::default()).expect("the server opens");
        let base = format!("sftp:real{}", root.display());
        assert_eq!((opened.version, opened.home.to_string_lossy()), (3, base.clone()));
        assert!(opened.extensions.iter().any(|(name, version)| name == "posix-rename@openssh.com" && version == "1"), "{:?}", opened.extensions);
        Some(Stage { engine, site: "real".into(), root, base, hold: None, side })
    }

    fn loc(&self, rel: &str) -> Location {
        at(&if rel.is_empty() { format!("{}/", self.base) } else { format!("{}/{rel}", self.base) })
    }

    fn messages(&self) -> String {
        self.engine.sftp.state(&self.site).expect("a session").messages
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        self.engine.sftp.close(&self.site);
        if let Some(top) = self.root.parent() {
            let _ = fs::remove_dir_all(top);
        }
    }
}

/// Runs `test` over the system's own server, where there is one.
fn real(test: fn(&Stage)) {
    let Some(stage) = Stage::real("real") else {
        NOT_RUN.store(true, Ordering::Relaxed);
        return;
    };
    test(&stage);
    // and the server goes with its session
    let process = PathBuf::from(format!("/proc/{}", stage.engine.sftp.state(&stage.site).expect("a session").pid));
    assert!(process.exists());
    assert!(stage.engine.sftp.close(&stage.site));
    assert!(!process.exists(), "the server is still there");
}

/// Does the program that holds `hold` still run? The stand-in keeps the
/// file open so that nobody else can (Windows), and writes the number of
/// its process into it (Linux: `/proc`).
fn runs(hold: &Path) -> bool {
    if cfg!(windows) {
        // ERROR_SHARING_VIOLATION
        return matches!(fs::File::open(hold), Err(e) if e.raw_os_error() == Some(32));
    }
    match fs::read_to_string(hold) {
        Ok(pid) if !pid.trim().is_empty() => Path::new(&format!("/proc/{}", pid.trim())).exists(),
        _ => false,
    }
}

/// The program is gone. The system may take a moment to let go of what a
/// process held after it ended.
fn gone(hold: &Path) -> bool {
    let began = Instant::now();
    while runs(hold) {
        if began.elapsed() > Duration::from_secs(20) {
            return false;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    true
}

fn code(e: &Error) -> String {
    e.code.as_str().to_string()
}

/// Runs a job to its end. A question fails the test: the options say what
/// to do.
fn job(engine: &Engine, kind: Kind, sources: &[Location], destination: Option<&Location>, options: &[(&str, Value)]) -> (Summary, Vec<LogLine>) {
    let pairs: Vec<(String, Value)> = options.iter().map(|(key, value)| (key.to_string(), value.clone())).collect();
    let spec = Spec::new(kind, sources.to_vec(), destination.cloned(), Options::parse(&pairs).expect("the options"));
    let id = engine.jobs.submit(spec).expect("the job is taken");
    let began = Instant::now();
    loop {
        let _ = engine.poll();
        let summary = engine.jobs.get(id).expect("the job");
        if let Some(question) = &summary.question {
            panic!("the job asks {} {} about {}", question.kind, question.code, question.path.to_string_lossy());
        }
        if summary.state.ended() {
            let log = engine.jobs.log(id, 0, 1000).unwrap_or_default();
            return (summary, log);
        }
        assert!(began.elapsed() < PATIENCE, "the job does not end");
        std::thread::sleep(Duration::from_millis(2));
    }
}

fn word(s: &str) -> Value {
    Value::Text(s.into())
}

/// The job ended well and left nothing out.
fn fine(done: &(Summary, Vec<LogLine>)) {
    let lines: Vec<String> = done.1.iter().map(|l| format!("{} {} {:?}", l.code, l.path.to_string_lossy(), l.detail)).collect();
    assert_eq!((done.0.state, done.0.counters.errors, done.0.counters.skipped), (State::Done, 0, 0), "{lines:?} {:?}", done.0.error);
}

/// The names in a folder of the server, in the order of the names.
fn names(stage: &Stage, rel: &str) -> Vec<String> {
    let listing = stage.engine.listing(&stage.loc(rel), ListingOptions::default()).expect("a listing");
    let began = Instant::now();
    loop {
        listing.poll();
        if !listing.busy() && !listing.loading() {
            break;
        }
        assert!(began.elapsed() < PATIENCE, "the listing does not end");
        std::thread::sleep(Duration::from_millis(1));
    }
    assert!(listing.error().is_none(), "{:?}", listing.error());
    let mut names: Vec<String> = listing.rows(0, listing.count()).into_iter().map(|row| row.name.to_string_lossy()).collect();
    names.retain(|name| name != "..");
    names.sort();
    names
}

/// The names in a folder of this machine.
fn on_disk(folder: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(folder).expect("the folder").map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    names
}

/// The bytes of a file on the server.
fn read(stage: &Stage, rel: &str) -> Result<Vec<u8>, Error> {
    let mut reader = stage.engine.reader(&stage.loc(rel), &Allowed::none())?;
    let mut all = Vec::new();
    let mut buf = vec![0u8; 100_000];
    loop {
        let n = reader.read_at(all.len() as u64, &mut buf)?;
        if n == 0 {
            return Ok(all);
        }
        all.extend_from_slice(&buf[..n]);
    }
}

/// Bytes that do not repeat by the size of a request.
fn bytes(n: usize) -> Vec<u8> {
    (0..n).map(|i| (i * 7 + i / 251) as u8).collect()
}

// ---------------------------------------------------------------------------
// what breaks
// ---------------------------------------------------------------------------

fn a_session_opens_and_closes() {
    let stage = Stage::stand_in("open", &["say=a word of the program"]);
    let hold = stage.hold.clone().unwrap();
    let state = stage.engine.sftp.state(&stage.site).unwrap();
    assert_eq!((state.phase, state.error.is_none(), state.pid != 0), ("connected", true, true));
    assert_eq!(state.opened.as_ref().map(|o| o.start.to_string_lossy()).as_deref(), Some("sftp:stand/"));
    assert!(state.messages.contains("a word of the program"), "{:?}", state.messages);
    assert_eq!(stage.engine.sftp.sites(), vec![Text::from("stand")]);
    assert!(runs(&hold));
    // a second session of the same site is refused, and starts nothing
    let again = open_stand_in(&stage.engine, "stand", &stage.root, &stage.side.join("hold2"), &[], PATIENCE).unwrap_err();
    assert_eq!(code(&again), "exists");
    assert!(!stage.side.join("hold2").exists());
    // the folder itself, and one that is not there
    let root = stage.engine.stat(&stage.loc(""), false, &Allowed::none()).unwrap();
    assert!(root.is_dir());
    assert_eq!(code(&stage.engine.stat(&stage.loc("nothing"), false, &Allowed::none()).unwrap_err()), "not-found");
    assert!(stage.engine.sftp.close(&stage.site));
    assert!(gone(&hold), "the program is still there");
    assert!(stage.engine.sftp.state(&stage.site).is_none());
    assert_eq!(code(&stage.engine.stat(&stage.loc(""), false, &Allowed::none()).unwrap_err()), "not-connected");
}

fn a_folder_of_ten_thousand_entries() {
    let stage = Stage::stand_in("many", &["many=10000"]);
    let names = names(&stage, "many");
    assert_eq!(names.len(), 10_000);
    assert_eq!((names[0].as_str(), names[9_999].as_str()), ("f00000", "f09999"));
    // the two names that can be none were left out, each with a note
    let notes = stage.engine.sftp.state(&stage.site).unwrap().notes;
    assert_eq!(notes.len(), 2, "{notes:?}");
    assert!(notes.iter().all(|note| note.contains("left out")), "{notes:?}");
}

fn a_short_read_is_no_end() {
    let stage = Stage::stand_in("short", &["short"]);
    let data = bytes(300_000);
    fs::write(stage.root.join("long.bin"), &data).unwrap();
    assert!(read(&stage, "long.bin").unwrap() == data, "the bytes are not those of the file");
    // and a copy of it
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("long.bin")], Some(&here(&stage.side)), &[]));
    assert!(fs::read(stage.side.join("long.bin")).unwrap() == data);
}

fn a_status_is_the_error_of_the_call() {
    let stage = Stage::stand_in("status", &[]);
    fs::write(stage.root.join("denied.txt"), b"x").unwrap();
    fs::create_dir(stage.root.join("denied")).unwrap();
    assert_eq!(code(&read(&stage, "denied.txt").unwrap_err()), "permission");
    assert_eq!(code(&read(&stage, "nothing.txt").unwrap_err()), "not-found");
    let listing = stage.engine.shared().resolve(&stage.loc("denied")).and_then(|(provider, path)| provider.list(&path, &connav_core::provider::Control::default(), &mut |_| Ok(())));
    let e = listing.unwrap_err();
    assert_eq!((code(&e), e.path.as_ref().map(|p| p.to_string_lossy())), ("permission".to_string(), Some("stand/denied".to_string())));
    // the session lives on
    assert_eq!(stage.engine.sftp.state(&stage.site).unwrap().phase, "connected");
}

/// The session ended with `protocol`: every call after it is
/// `not-connected`, and the program is gone.
fn ended_with_protocol(stage: &Stage, first: &Error, says: &str) {
    assert_eq!(code(first), "protocol", "{first}");
    assert!(first.detail.as_deref().unwrap_or("").contains(says), "{first}");
    let state = stage.engine.sftp.state(&stage.site).unwrap();
    assert_eq!((state.phase, state.error.as_ref().map(code).as_deref()), ("closed", Some("protocol")));
    assert_eq!(code(&stage.engine.stat(&stage.loc("a.txt"), false, &Allowed::none()).unwrap_err()), "not-connected");
    assert!(gone(stage.hold.as_ref().unwrap()), "the program is still there");
}

fn a_length_over_the_limit_ends_the_session() {
    let stage = Stage::stand_in("big", &["big"]);
    fs::write(stage.root.join("a.txt"), b"x").unwrap();
    let e = stage.engine.stat(&stage.loc("a.txt"), false, &Allowed::none()).unwrap_err();
    ended_with_protocol(&stage, &e, &format!("the most is {MAX_PACKET}"));
}

fn an_answer_nobody_asked_for_ends_the_session() {
    let stage = Stage::stand_in("unknown", &["unknown"]);
    fs::write(stage.root.join("a.txt"), b"x").unwrap();
    let e = stage.engine.stat(&stage.loc("a.txt"), false, &Allowed::none()).unwrap_err();
    ended_with_protocol(&stage, &e, "nobody waits for");
}

fn a_process_that_dies_in_a_copy() {
    let stage = Stage::stand_in("dies", &["die=400000", "say=the last words"]);
    fs::write(stage.root.join("long.bin"), bytes(1_000_000)).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[stage.loc("long.bin")], Some(&here(&stage.side)), &[("errors", word("skip"))]);
    let lines: Vec<(String, Option<String>)> = done.1.iter().map(|l| (l.code.clone(), l.detail.clone())).collect();
    assert_eq!(done.0.counters.errors, 1, "{lines:?}");
    assert_eq!(lines.len(), 1, "{lines:?}");
    assert_eq!(lines[0].0, "not-connected", "{lines:?}");
    assert!(lines[0].1.as_deref().unwrap_or("").contains("the last words"), "{lines:?}");
    // nothing of the file stays, also not its part file
    assert_eq!(on_disk(&stage.side), Vec::<String>::new());
    let state = stage.engine.sftp.state(&stage.site).unwrap();
    assert_eq!((state.phase, state.error.as_ref().map(code).as_deref()), ("closed", Some("not-connected")));
    // no call connects again
    assert_eq!(code(&read(&stage, "long.bin").unwrap_err()), "not-connected");
    assert!(gone(stage.hold.as_ref().unwrap()));
    // a new session of the site is the user's, and it works
    open_stand_in(&stage.engine, "stand", &stage.root, stage.hold.as_ref().unwrap(), &[], PATIENCE).expect("the site opens again");
    assert_eq!(read(&stage, "long.bin").unwrap().len(), 1_000_000);
}

fn a_server_that_never_answers() {
    let top = folder("silent");
    let hold = top.join("hold");
    let engine = Engine::new();
    let began = Instant::now();
    let e = open_stand_in(&engine, "stand", &top, &hold, &["silent", "say=nobody home"], Duration::from_millis(1500)).unwrap_err();
    assert_eq!(code(&e), "timed-out", "{e}");
    // the words came, so the program ran, and it held the file
    assert!(e.detail.as_deref().unwrap_or("").contains("nobody home"), "{e}");
    assert!(began.elapsed() < PATIENCE);
    assert!(gone(&hold), "the program is still there");
    assert!(engine.sftp.state(&"stand".into()).is_none());
    let _ = fs::remove_dir_all(top);
}

fn a_program_that_refuses() {
    let top = folder("refuses");
    let engine = Engine::new();
    let e = open_stand_in(&engine, "stand", &top, &top.join("hold"), &["refuse", "say=Permission denied (publickey).\u{1b}[31m"], PATIENCE).unwrap_err();
    assert_eq!(code(&e), "not-connected", "{e}");
    let detail = e.detail.clone().unwrap_or_default();
    assert!(detail.contains("Permission denied (publickey).") && !detail.contains('\u{1b}'), "{detail:?}");
    assert!(engine.sftp.sites().is_empty());
    // a program that is not there
    let none = engine.sftp.open(&"stand".into(), &text(&top.join("no-such-program")), &[], &OpenOptions::default()).unwrap_err();
    assert_eq!(code(&none), "not-found");
    let _ = fs::remove_dir_all(top);
}

fn the_engine_goes_and_the_process_with_it() {
    let top = folder("dropped");
    let hold = top.join("hold");
    let engine = Engine::new();
    open_stand_in(&engine, "stand", &top, &hold, &["deaf"], PATIENCE).unwrap();
    assert!(runs(&hold));
    drop(engine);
    assert!(gone(&hold), "the program is still there");
    let _ = fs::remove_dir_all(top);
}

/// A server that stops reading holds up a write, and the close of the
/// session ends it all the same: the job fails, and nothing waits on.
fn a_server_that_reads_no_more() {
    let stage = Stage::stand_in("stalls", &["stall"]);
    let source = stage.side.join("long.bin");
    fs::write(&source, bytes(4_000_000)).unwrap();
    let options = Options::parse(&[("errors".to_string(), word("skip"))]).unwrap();
    let id = stage.engine.jobs.submit(Spec::new(Kind::Copy, vec![here(&source)], Some(stage.loc("")), options)).unwrap();
    let began = Instant::now();
    // the server has the first write and reads no more
    while !stage.messages().contains("the stand-in stalls") {
        assert!(began.elapsed() < PATIENCE, "the stand-in got no write");
        std::thread::sleep(Duration::from_millis(5));
    }
    // more than the pipe holds is on its way by now, or will be: the close
    // does not wait for it
    std::thread::sleep(Duration::from_millis(200));
    let closing = Instant::now();
    assert!(stage.engine.sftp.close(&stage.site));
    // (the stand-in would go by itself after two minutes)
    assert!(closing.elapsed() < Duration::from_secs(60), "the close waited for the write");
    assert!(gone(stage.hold.as_ref().unwrap()));
    loop {
        let _ = stage.engine.poll();
        let summary = stage.engine.jobs.get(id).unwrap();
        if summary.state.ended() {
            assert_eq!(summary.counters.errors, 1);
            break;
        }
        assert!(began.elapsed() < PATIENCE, "the job does not end");
        std::thread::sleep(Duration::from_millis(2));
    }
    let log = stage.engine.jobs.log(id, 0, 10).unwrap();
    assert_eq!(log.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["not-connected"]);
}

// ---------------------------------------------------------------------------
// what works, over the stand-in and over the system's server
// ---------------------------------------------------------------------------

/// List, stat, read a file, write one through a job, make a folder,
/// rename, remove.
fn files(stage: &Stage) {
    let none = Allowed::none();
    let data = bytes(70_000);
    fs::write(stage.root.join("read me.bin"), &data).unwrap();
    fs::write(stage.root.join(".hidden"), b"h").unwrap();
    fs::create_dir(stage.root.join("sub")).unwrap();
    assert_eq!(names(stage, ""), [".hidden", "read me.bin", "sub"]);
    let entry = stage.engine.stat(&stage.loc("read me.bin"), false, &none).unwrap();
    let stat = entry.stat.clone().unwrap();
    let on_disk_time = fs::metadata(stage.root.join("read me.bin")).unwrap().modified().unwrap().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs();
    assert_eq!((entry.is_dir(), stat.size, stat.mtime_ns), (false, Some(70_000), Some(i128::from(on_disk_time) * 1_000_000_000)));
    assert!(stage.engine.stat(&stage.loc("sub"), false, &none).unwrap().is_dir());
    assert!(read(stage, "read me.bin").unwrap() == data);

    // a file of this machine to the server: over a part file, then its name
    let source = stage.side.join("new.bin");
    let written = bytes(150_000);
    fs::write(&source, &written).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("sub")), &[]));
    assert!(fs::read(stage.root.join("sub").join("new.bin")).unwrap() == written);
    assert_eq!(on_disk(&stage.root.join("sub")), ["new.bin"]);
    let said = stage.messages();
    // (never under the plain name, which can be that of somebody else's part file)
    assert!(said.contains("new.bin~") && !said.contains("new.bin.connav-part"), "{said}");
    let mtime = |path: &Path| fs::metadata(path).unwrap().modified().unwrap().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs();
    assert_eq!(mtime(&stage.root.join("sub").join("new.bin")), mtime(&source));

    // the same once more: the name is taken, and the file is replaced
    let other = bytes(9_000);
    fs::write(&source, &other).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("sub")), &[("exists", word("overwrite"))]));
    assert!(fs::read(stage.root.join("sub").join("new.bin")).unwrap() == other);
    assert_eq!(on_disk(&stage.root.join("sub")), ["new.bin"]);

    // a folder, a new name, and away with both
    fine(&job(&stage.engine, Kind::Mkdir, &[stage.loc("made")], None, &[]));
    assert!(stage.root.join("made").is_dir());
    let again = job(&stage.engine, Kind::Mkdir, &[stage.loc("made")], None, &[("errors", word("skip"))]);
    assert_eq!(again.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["exists"]);
    fine(&job(&stage.engine, Kind::Rename, &[stage.loc("sub/new.bin")], None, &[("new_names", Value::List(vec![word("named.bin")]))]));
    assert_eq!(on_disk(&stage.root.join("sub")), ["named.bin"]);
    // there is no trash on a server: the job says so and removes nothing
    let kept = job(&stage.engine, Kind::Delete, &[stage.loc("sub")], None, &[("no_trash", word("skip"))]);
    assert_eq!((kept.0.state, kept.0.counters.skipped), (State::Done, 1), "{:?}", kept.1);
    assert!(stage.root.join("sub").join("named.bin").is_file());
    fine(&job(&stage.engine, Kind::Delete, &[stage.loc("sub"), stage.loc("made")], None, &[("trash", Value::Bool(false))]));
    assert_eq!(on_disk(&stage.root), [".hidden", "read me.bin"]);
}

/// A small tree to the server, back from it, and from one folder of the
/// server to another.
fn trees(stage: &Stage) {
    let tree = stage.side.join("tree");
    fs::create_dir_all(tree.join("a").join("b")).unwrap();
    fs::create_dir_all(tree.join("empty")).unwrap();
    fs::write(tree.join("top.txt"), b"top").unwrap();
    fs::write(tree.join("a").join("one.bin"), bytes(40_000)).unwrap();
    fs::write(tree.join("a").join("b").join("two.txt"), b"").unwrap();
    let shape = |top: &Path| -> Vec<(String, Option<Vec<u8>>)> {
        let mut found = Vec::new();
        let mut todo = vec![top.to_path_buf()];
        while let Some(dir) = todo.pop() {
            for entry in fs::read_dir(&dir).unwrap() {
                let path = entry.unwrap().path();
                let rel = path.strip_prefix(top).unwrap().to_string_lossy().replace('\\', "/");
                if path.is_dir() {
                    found.push((rel, None));
                    todo.push(path);
                } else {
                    found.push((rel, Some(fs::read(&path).unwrap())));
                }
            }
        }
        found.sort();
        found
    };
    let want = shape(&tree);
    assert_eq!(want.len(), 6);
    fine(&job(&stage.engine, Kind::Copy, &[here(&tree)], Some(&stage.loc("")), &[]));
    assert!(shape(&stage.root.join("tree")) == want);
    assert_eq!(names(stage, "tree/a"), ["b", "one.bin"]);
    // back
    let back = stage.side.join("back");
    fs::create_dir(&back).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("tree")], Some(&here(&back)), &[]));
    assert!(shape(&back.join("tree")) == want);
    // on the server, and then a move there
    fine(&job(&stage.engine, Kind::Mkdir, &[stage.loc("copy")], None, &[]));
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("tree")], Some(&stage.loc("copy")), &[]));
    assert!(shape(&stage.root.join("copy").join("tree")) == want);
    fine(&job(&stage.engine, Kind::Move, &[stage.loc("copy/tree/a")], Some(&stage.loc("")), &[]));
    assert_eq!(on_disk(&stage.root), ["a", "copy", "tree"]);
    assert_eq!(on_disk(&stage.root.join("copy").join("tree")), ["empty", "top.txt"]);
    // no part file is left anywhere
    let all: Vec<String> = shape(&stage.root).into_iter().map(|(rel, _)| rel).collect();
    assert!(all.iter().all(|rel| !rel.contains(".connav-")), "{all:?}");
}

/// What `replaces` names of the entry `rel`, as the option takes it.
fn seen(stage: &Stage, rel: &str) -> Value {
    let stat = stage.engine.stat(&stage.loc(rel), false, &Allowed::none()).unwrap().stat.unwrap();
    let number = |v: Option<u64>| v.map_or(Value::None, |v| Value::Int(i128::from(v)));
    Value::List(vec![number(stat.dev), number(stat.ino), number(stat.size), stat.mtime_ns.map_or(Value::None, Value::Int), Value::None])
}

/// A save over the file that was looked at, and one after it changed.
fn replaces(stage: &Stage) {
    let target = stage.root.join("doc.txt");
    fs::write(&target, b"as it was looked at").unwrap();
    let saw = seen(stage, "doc.txt");
    let source = stage.side.join("doc.txt");
    fs::write(&source, b"the new text").unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("")), &[("exists", word("overwrite")), ("replaces", saw.clone())]));
    assert_eq!(fs::read(&target).unwrap(), b"the new text");
    // somebody else wrote the file meanwhile: another length
    fs::write(&target, b"what somebody else wrote").unwrap();
    fs::write(&source, b"my text").unwrap();
    let late = job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("")), &[("exists", word("overwrite")), ("replaces", saw), ("errors", word("skip"))]);
    let codes: Vec<&str> = late.1.iter().map(|l| l.code.as_str()).collect();
    assert_eq!(codes, ["changed"], "{:?}", late.1);
    assert_eq!(fs::read(&target).unwrap(), b"what somebody else wrote");
    assert_eq!(on_disk(&stage.root), ["doc.txt"]);
    // a name that should be free and is not
    let taken = job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("")), &[("replaces", Value::List(Vec::new())), ("errors", word("skip"))]);
    assert_eq!(taken.0.counters.errors, 1, "{:?}", taken.1);
    assert_eq!(fs::read(&target).unwrap(), b"what somebody else wrote");
    assert_eq!(on_disk(&stage.root), ["doc.txt"]);
}

/// `rights`: the new file has the mode of the one it replaces, and a mode
/// that grants a file to its user or group is not taken from the server.
#[cfg(unix)]
fn rights(stage: &Stage) {
    use std::os::unix::fs::PermissionsExt;
    let mode = |path: &Path| fs::metadata(path).unwrap().permissions().mode() & 0o7777;
    let target = stage.root.join("kept.txt");
    fs::write(&target, b"old").unwrap();
    fs::set_permissions(&target, fs::Permissions::from_mode(0o640)).unwrap();
    let source = stage.side.join("kept.txt");
    fs::write(&source, b"new").unwrap();
    fs::set_permissions(&source, fs::Permissions::from_mode(0o600)).unwrap();
    let options = [("exists", word("overwrite")), ("replaces", seen(stage, "kept.txt")), ("rights", word("keep"))];
    fine(&job(&stage.engine, Kind::Copy, &[here(&source)], Some(&stage.loc("")), &options));
    assert_eq!((fs::read(&target).unwrap(), mode(&target)), (b"new".to_vec(), 0o640));
    // a set-user-id file of the server, copied to this machine
    let tool = stage.root.join("tool");
    fs::write(&tool, b"#!/bin/sh\n").unwrap();
    fs::set_permissions(&tool, fs::Permissions::from_mode(0o6755)).unwrap();
    assert_eq!(mode(&tool), 0o6755);
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("tool")], Some(&here(&stage.side)), &[]));
    assert_eq!(mode(&stage.side.join("tool")), 0o755);
}

#[cfg(not(unix))]
fn rights(_stage: &Stage) {
    NOT_RUN.store(true, Ordering::Relaxed);
}

fn syncs(stage: &Stage) {
    servers::files(&stage.engine, &stage.side, &stage.root, &stage.loc(""));
}

#[cfg(unix)]
fn syncs_of_links(stage: &Stage) {
    servers::links(&stage.engine, &stage.side, &stage.root, &stage.loc(""));
}

#[cfg(not(unix))]
fn syncs_of_links(_stage: &Stage) {
    // (the stand-in makes no links on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// A symbolic link on the server: its text is the path there, or what the
/// caller says, and the server reads the two paths of the request in the
/// order it has.
#[cfg(unix)]
fn links(stage: &Stage) {
    fs::write(stage.root.join("aim.txt"), b"aim").unwrap();
    fs::create_dir(stage.root.join("dir")).unwrap();
    let link = |name: &str| fs::read_link(stage.root.join("dir").join(name)).unwrap().to_string_lossy().into_owned();
    fine(&job(&stage.engine, Kind::Link, &[stage.loc("aim.txt")], Some(&stage.loc("dir")), &[("name", word("whole"))]));
    // the path on the server: no site in it
    let there = stage.loc("aim.txt").flat_parts().unwrap().1.to_string_lossy();
    assert!(there.starts_with('/') && there.ends_with("/aim.txt"), "{there}");
    assert_eq!(link("whole"), there);
    fine(&job(&stage.engine, Kind::Link, &[stage.loc("aim.txt")], Some(&stage.loc("dir")), &[("name", word("short")), ("text", word("../aim.txt"))]));
    assert_eq!(link("short"), "../aim.txt");
    let none = Allowed::none();
    let entry = stage.engine.stat(&stage.loc("dir/short"), false, &none).unwrap();
    assert_eq!(entry.flags & (connav_core::provider::LINK | connav_core::provider::DIR | connav_core::provider::BROKEN), connav_core::provider::LINK);
    assert_eq!(stage.engine.link_text(&stage.loc("dir/short"), &none).unwrap().to_string_lossy(), "../aim.txt");
    assert_eq!(read(stage, "dir/short").unwrap(), b"aim");
    // a name that is taken stays what it is
    let again = job(&stage.engine, Kind::Link, &[stage.loc("aim.txt")], Some(&stage.loc("dir")), &[("name", word("short")), ("text", word("other")), ("errors", word("skip"))]);
    assert_eq!(again.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["exists"]);
    assert_eq!(link("short"), "../aim.txt");
}

#[cfg(not(unix))]
fn links(_stage: &Stage) {
    // (the stand-in makes no links on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

// ---------------------------------------------------------------------------
// what a server shows is not trusted
// ---------------------------------------------------------------------------

/// Links of a server, each with its name and its text: four that lead out
/// of the folder they are copied with, and one that stays in it. No text
/// names a machine, and none is ever looked up.
const FOREIGN: [(&str, &str); 5] = [("abs", "/abs/aim"), ("up", "../../aim"), ("back", "\\\\.\\aim"), ("fwd", "//./aim"), ("fine", "aim.txt")];

/// The switches of a stand-in that has the links of `FOREIGN` in `/bag`.
fn foreign_switches() -> Vec<String> {
    FOREIGN.iter().map(|(name, text)| format!("link=bag/{name}={text}")).collect()
}

fn foreign_stage() -> Stage {
    let switches = foreign_switches();
    Stage::stand_in("foreign", &switches.iter().map(String::as_str).collect::<Vec<_>>())
}

/// May this user make a symbolic link on this machine?
fn can_link(_side: &Path) -> bool {
    #[cfg(windows)]
    {
        let probe = _side.join("can-link");
        let made = std::os::windows::fs::symlink_file("nothing", &probe).is_ok();
        let _ = fs::remove_file(&probe);
        made
    }
    #[cfg(not(windows))]
    true
}

/// The links of `FOREIGN` on the disk the system's server shows.
fn plant(_bag: &Path) {
    #[cfg(unix)]
    for (name, text) in FOREIGN {
        std::os::unix::fs::symlink(text, _bag.join(name)).unwrap();
    }
}

/// A link that comes from a server to this machine is made only when its
/// text stays in the folder that is copied into. On the server every link
/// keeps its text.
fn links_of_a_server(stage: &Stage) {
    let none = Allowed::none();
    let bag = stage.root.join("bag");
    fs::create_dir(&bag).unwrap();
    fs::write(bag.join("aim.txt"), b"aim").unwrap();
    if stage.hold.is_none() {
        // (the stand-in has them from its switches)
        plant(&bag);
    }
    let text_of = |rel: String| stage.engine.link_text(&stage.loc(&rel), &none).unwrap().to_string_lossy();
    for (name, text) in FOREIGN {
        assert_eq!(text_of(format!("bag/{name}")), text);
    }
    assert_eq!(names(stage, "bag"), ["abs", "aim.txt", "back", "fine", "fwd", "up"]);
    // to this machine
    let into = stage.side.join("into");
    fs::create_dir(&into).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[stage.loc("bag")], Some(&here(&into)), &[("errors", word("skip"))]);
    let mut refused: Vec<String> = done.1.iter().filter(|l| l.code == "unsafe-link").map(|l| l.path.to_string_lossy().rsplit('/').next().unwrap_or_default().to_string()).collect();
    refused.sort();
    assert_eq!(refused, ["abs", "back", "fwd", "up"], "{:?}", done.1);
    assert_eq!(done.0.state, State::Done, "{:?}", done.0.error);
    let arrived = into.join("bag");
    if can_link(&stage.side) {
        assert_eq!(done.0.counters.errors, 4, "{:?}", done.1);
        assert_eq!(on_disk(&arrived), ["aim.txt", "fine"]);
        assert_eq!(fs::read_link(arrived.join("fine")).unwrap().to_string_lossy(), "aim.txt");
        assert_eq!(fs::read(arrived.join("fine")).unwrap(), b"aim");
    } else {
        // this user may make no link here: the harmless one is an error of
        // its own, and the four are refused all the same
        assert_eq!(on_disk(&arrived), ["aim.txt"]);
        println!("     (this user may make no link here: the link that stays inside is not shown)");
    }
    // a move leaves them on the server
    let moved = stage.side.join("moved");
    fs::create_dir(&moved).unwrap();
    let sources: Vec<Location> = ["abs", "up", "back", "fwd"].iter().map(|name| stage.loc(&format!("bag/{name}"))).collect();
    let done = job(&stage.engine, Kind::Move, &sources, Some(&here(&moved)), &[("errors", word("skip"))]);
    assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["unsafe-link"; 4], "{:?}", done.1);
    assert!(on_disk(&moved).is_empty());
    assert_eq!(names(stage, "bag"), ["abs", "aim.txt", "back", "fine", "fwd", "up"]);
    // from one folder of the server to another: every text as it is
    fs::create_dir(stage.root.join("copy")).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("bag")], Some(&stage.loc("copy")), &[]));
    for (name, text) in FOREIGN {
        assert_eq!(text_of(format!("copy/bag/{name}")), text);
    }
}

/// Of the mode of what comes from a server to this machine `0o755` is kept
/// at the most; on the server the nine bits stay.
#[cfg(unix)]
fn modes_of_a_server(stage: &Stage) {
    use std::os::unix::fs::PermissionsExt;
    let mode = |path: &Path| fs::metadata(path).unwrap().permissions().mode() & 0o7777;
    let set = |path: &Path, bits: u32| fs::set_permissions(path, fs::Permissions::from_mode(bits)).unwrap();
    let wide = stage.root.join("wide");
    fs::create_dir(&wide).unwrap();
    fs::write(wide.join("tool"), b"#!/bin/sh\n").unwrap();
    fs::write(wide.join("notes"), b"n").unwrap();
    set(&wide.join("tool"), 0o4777);
    set(&wide.join("notes"), 0o666);
    set(&wide, 0o777);
    let modes = |top: &Path| (mode(top), mode(&top.join("tool")), mode(&top.join("notes")));
    assert_eq!(modes(&wide), (0o777, 0o4777, 0o666));
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("wide")], Some(&here(&stage.side)), &[]));
    assert_eq!(modes(&stage.side.join("wide")), (0o755, 0o755, 0o644));
    // the option that keeps set-id bits keeps none of a server
    let again = stage.side.join("again");
    fs::create_dir(&again).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("wide")], Some(&here(&again)), &[("keep_setid", Value::Bool(true))]));
    assert_eq!(modes(&again.join("wide")), (0o755, 0o755, 0o644));
    // on the server
    fs::create_dir(stage.root.join("copy")).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("wide")], Some(&stage.loc("copy")), &[]));
    assert_eq!(modes(&stage.root.join("copy").join("wide")), (0o777, 0o777, 0o666));
}

#[cfg(not(unix))]
fn modes_of_a_server(_stage: &Stage) {
    // (a folder of this machine has no mode on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// With `follow_links` the server follows a link, and what it gives under
/// the name is copied. It shows no loop. The copy ends all the same: every
/// level is one more link in the path the server is asked for, and a system
/// follows only so many in one path (Linux: 40); a server that follows any
/// number is left at the depth a job goes to.
#[cfg(unix)]
fn a_loop_on_a_server(stage: &Stage) {
    let ring = stage.root.join("ring");
    fs::create_dir(&ring).unwrap();
    fs::write(ring.join("f"), b"f").unwrap();
    std::os::unix::fs::symlink(".", ring.join("again")).unwrap();
    let into = stage.side.join("into");
    fs::create_dir(&into).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[stage.loc("ring")], Some(&here(&into)), &[("follow_links", Value::Bool(true)), ("errors", word("skip"))]);
    assert_eq!(done.0.state, State::Done, "{:?}", done.0.error);
    // one line: the folder the server, or the job, went no further into
    assert_eq!(done.1.len(), 1, "{:?}", done.1);
    assert!(done.1[0].path.to_string_lossy().ends_with("/again"), "{:?}", done.1);
    let (mut at, mut depth) = (into.join("ring"), 0);
    while at.join("again").is_dir() {
        at = at.join("again");
        depth += 1;
        assert_eq!(fs::read(at.join("f")).unwrap(), b"f");
    }
    assert!(depth > 0 && depth < connav_core::ops::MAX_DEPTH, "{depth}");
    println!("     (the loop ended {depth} folders deep, with {} {:?})", done.1[0].code, done.1[0].detail);
}

#[cfg(not(unix))]
fn a_loop_on_a_server(_stage: &Stage) {
    // (the stand-in follows no link on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// Names this system cannot have, as files of a server.
const ODD: [&str; 4] = ["NUL", "COM1", "a.", "b "];

/// The switches of a stand-in that shows the names of `ODD` in `/odd`:
/// where the disk can have them they are files of the disk.
fn odd_switches() -> Vec<String> {
    ODD.iter().filter(|_| cfg!(windows)).map(|name| format!("file=odd/{name}")).collect()
}

fn odd_stage() -> Stage {
    let switches = odd_switches();
    Stage::stand_in("names", &switches.iter().map(String::as_str).collect::<Vec<_>>())
}

/// A name that reaches a job from its options is one name, and a name of a
/// server that Windows cannot have is not made there.
fn names_of_a_job(stage: &Stage) {
    fs::write(stage.root.join("plain.txt"), b"p").unwrap();
    let said = |done: &(Summary, Vec<LogLine>)| -> Vec<String> {
        let mut codes: Vec<String> = done.1.iter().map(|l| l.code.to_string()).collect();
        codes.extend(done.0.error.as_ref().map(code));
        codes.dedup();
        codes
    };
    for bad in ["a/b", "..", ".", ""] {
        let done = job(&stage.engine, Kind::Rename, &[stage.loc("plain.txt")], None, &[("new_names", Value::List(vec![word(bad)])), ("errors", word("skip")), ("names", word("skip"))]);
        assert_eq!(said(&done), ["invalid-name"], "{bad:?}");
        let done = job(&stage.engine, Kind::Link, &[stage.loc("plain.txt")], Some(&stage.loc("")), &[("name", word(bad)), ("errors", word("skip")), ("names", word("skip"))]);
        assert_eq!(said(&done), ["invalid-name"], "{bad:?}");
    }
    assert_eq!(on_disk(&stage.root), ["plain.txt"]);
    // from the server to this machine
    let odd = stage.root.join("odd");
    fs::create_dir(&odd).unwrap();
    fs::write(odd.join("ok.txt"), b"ok").unwrap();
    if cfg!(unix) {
        for name in ODD {
            fs::write(odd.join(name), b"odd").unwrap();
        }
    }
    assert_eq!(names(stage, "odd"), ["COM1", "NUL", "a.", "b ", "ok.txt"]);
    let done = job(&stage.engine, Kind::Copy, &[stage.loc("odd")], Some(&here(&stage.side)), &[("errors", word("skip")), ("names", word("skip"))]);
    assert_eq!(done.0.state, State::Done, "{:?}", done.0.error);
    if cfg!(windows) {
        assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["invalid-name"; 4], "{:?}", done.1);
        assert_eq!(on_disk(&stage.side.join("odd")), ["ok.txt"]);
    } else {
        fine(&done);
        assert_eq!(on_disk(&stage.side.join("odd")), ["COM1", "NUL", "a.", "b ", "ok.txt"]);
    }
}

// ---------------------------------------------------------------------------
// a folder a job makes on a server
// ---------------------------------------------------------------------------

/// How a folder of a job gets to be for its owner alone.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum How {
    /// The server makes it with the mode it is asked for.
    Asked,
    /// The server makes it as it makes every folder, and takes the mode
    /// afterwards.
    Set,
    /// It takes no mode at all: the folder stays as the server made it.
    Open,
}

/// The permission bits of a folder that is made without a mode here.
fn plain_folder(stage: &Stage) -> u32 {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let probe = stage.side.join("plain-folder");
        fs::create_dir(&probe).unwrap();
        let mode = fs::metadata(&probe).unwrap().permissions().mode() & 0o777;
        fs::remove_dir(&probe).unwrap();
        mode
    }
    #[cfg(not(unix))]
    {
        // (what the stand-in says of a folder it keeps no mode of)
        let _ = stage;
        0o755
    }
}

/// A tree to the server: each folder is for its owner alone while it is
/// filled, and has the mode of its source, or that of a new folder, when it
/// is.
fn private_folders(stage: &Stage, how: How) {
    let none = Allowed::none();
    let tree = stage.side.join("tree");
    fs::create_dir_all(tree.join("sub")).unwrap();
    fs::write(tree.join("top.txt"), b"top").unwrap();
    fs::write(tree.join("sub").join("in.txt"), b"in").unwrap();
    let plain = plain_folder(stage);
    // what the source has to keep: nothing on Windows
    #[cfg(unix)]
    let kept = {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(tree.join("sub"), fs::Permissions::from_mode(0o705)).unwrap();
        fs::set_permissions(&tree, fs::Permissions::from_mode(0o750)).unwrap();
        (0o750, 0o705)
    };
    #[cfg(not(unix))]
    let kept = (plain, plain);
    let mode = |rel: &str| stage.engine.stat(&stage.loc(rel), false, &none).unwrap().stat.unwrap().mode.unwrap() & 0o7777;
    let done = job(&stage.engine, Kind::Copy, &[here(&tree)], Some(&stage.loc("")), &[]);
    fine(&done);
    let said = stage.messages();
    if stage.hold.is_some() {
        // the stand-in says what the folder was when a file was opened in it
        let opens: Vec<&str> = said.lines().filter(|line| line.starts_with("open /tree/") && line.contains(".connav-part")).collect();
        assert_eq!(opens.len(), 2, "{said}");
        let then = if how == How::Open { plain } else { 0o700 };
        assert!(opens.iter().all(|line| line.ends_with(&format!(" in {then:o}"))), "{said}");
        assert!(said.contains("mkdir /tree mode 700") && said.contains("mkdir /tree/sub mode 700"), "{said}");
    } else {
        // the system's server writes down what it is asked for
        assert!(said.contains("/tree\" mode 0700") && said.contains("/tree/sub\" mode 0700"), "{said}");
    }
    let notes: Vec<(&str, Option<&str>)> = done.1.iter().map(|l| (l.code.as_str(), l.detail.as_deref())).collect();
    if how == How::Open {
        // said for each folder, and the job went on
        assert!(notes.len() >= 2 && notes.iter().all(|note| *note == ("attrs", Some("permission"))), "{notes:?}");
        assert_eq!((mode("tree"), mode("tree/sub")), (plain, plain));
        return;
    }
    assert!(notes.is_empty(), "{notes:?}");
    assert_eq!((mode("tree"), mode("tree/sub")), kept);
    assert_eq!(on_disk(&stage.root.join("tree")), ["sub", "top.txt"]);
    assert_eq!(fs::read(stage.root.join("tree").join("sub").join("in.txt")).unwrap(), b"in");
    // a tree without a mode to keep: what a new folder has there
    fs::create_dir(stage.root.join("plain")).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&tree)], Some(&stage.loc("plain")), &[("keep_mode", Value::Bool(false))]));
    assert_eq!((mode("plain/tree"), mode("plain/tree/sub")), (plain, plain));
    assert_eq!(on_disk(&stage.root.join("plain").join("tree")), ["sub", "top.txt"]);
    if stage.hold.is_some() {
        // looked up in each folder that had no mode to keep (on Windows the
        // two of the first copy too), where nobody else could enter
        let said = stage.messages();
        let looks: Vec<&str> = said.lines().filter(|line| line.starts_with("mkdir ") && line.ends_with(".connav-new mode none")).collect();
        assert_eq!(looks.len(), if cfg!(unix) { 2 } else { 4 }, "{said}");
    }
}

/// Two folders of the server in which a folder that is made without a mode
/// gets another one, as with a default access list on each. A folder that a
/// job makes in either ends with the mode of its own place: what was found
/// in the wider one is not put on a folder in the narrower one.
fn private_folders_in_two_places(stage: &Stage) {
    let none = Allowed::none();
    let tree = stage.side.join("tree");
    fs::create_dir_all(tree.join("sub")).unwrap();
    fs::write(tree.join("sub").join("in.txt"), b"in").unwrap();
    let mode = |rel: &str| stage.engine.stat(&stage.loc(rel), false, &none).unwrap().stat.unwrap().mode.unwrap() & 0o7777;
    // the wider place first, then the narrower one, in one session
    for (place, plain) in [("shared", 0o775), ("closed", 0o750)] {
        fs::create_dir(stage.root.join(place)).unwrap();
        fine(&job(&stage.engine, Kind::Copy, &[here(&tree)], Some(&stage.loc(place)), &[("keep_mode", Value::Bool(false))]));
        assert_eq!((mode(&format!("{place}/tree")), mode(&format!("{place}/tree/sub"))), (plain, plain), "{place}");
        assert_eq!(on_disk(&stage.root.join(place).join("tree")), ["sub"]);
        assert_eq!(on_disk(&stage.root.join(place).join("tree").join("sub")), ["in.txt"]);
    }
    assert_eq!((mode("shared/tree"), mode("shared/tree/sub")), (0o775, 0o775));
    // each folder was asked in itself
    let said = stage.messages();
    for folder in ["/shared/tree", "/shared/tree/sub", "/closed/tree", "/closed/tree/sub"] {
        let looks = said.lines().filter(|line| line.starts_with(&format!("mkdir {folder}/mode~")) && line.ends_with(".connav-new mode none")).count();
        assert_eq!(looks, 1, "{folder}: {said}");
    }
}

/// A server that removes no folder keeps the one that was made to find out
/// the mode of a new folder. That happens once in a session, the job says
/// so, and the folders after it stay for their owner alone.
fn a_server_that_keeps_the_folder_of_a_look() {
    let none = Allowed::none();
    let stage = Stage::stand_in("kept-look", &["rmdir=8"]);
    let plain = plain_folder(&stage);
    let tree = stage.side.join("tree");
    fs::create_dir_all(tree.join("a").join("b")).unwrap();
    fs::write(tree.join("a").join("b").join("in.txt"), b"in").unwrap();
    let mode = |rel: &str| stage.engine.stat(&stage.loc(rel), false, &none).unwrap().stat.unwrap().mode.unwrap() & 0o7777;
    let looks = || stage.messages().lines().filter(|line| line.starts_with("mkdir ") && line.ends_with(".connav-new mode none")).count();
    let copy = |to: &str| {
        fs::create_dir(stage.root.join(to)).unwrap();
        let done = job(&stage.engine, Kind::Copy, &[here(&tree)], Some(&stage.loc(to)), &[("keep_mode", Value::Bool(false))]);
        fine(&done);
        assert_eq!(fs::read(stage.root.join(to).join("tree").join("a").join("b").join("in.txt")).unwrap(), b"in");
        done.1
    };
    // the innermost folder is filled first: the look is in that one
    let log = copy("one");
    let inside = on_disk(&stage.root.join("one").join("tree").join("a").join("b"));
    let [file, kept] = &inside[..] else { panic!("{inside:?}") };
    assert!(file == "in.txt" && kept.starts_with("mode~") && kept.ends_with(".connav-new"), "{inside:?}");
    let lines: Vec<_> = log.iter().map(|l| (l.kind, l.code.as_str(), l.path.to_string_lossy())).collect();
    assert_eq!(lines, [(LogKind::Note, "unsupported", format!("sftp:stand/one/tree/a/b/{kept}"))]);
    assert_eq!(["one/tree/a/b", "one/tree/a", "one/tree"].map(mode), [plain, 0o700, 0o700]);
    assert_eq!((on_disk(&stage.root.join("one").join("tree").join("a")), on_disk(&stage.root.join("one").join("tree"))), (vec!["b".to_string()], vec!["a".to_string()]));
    // another job of the session makes none
    let log = copy("two");
    assert!(log.is_empty(), "{log:?}");
    assert_eq!(on_disk(&stage.root.join("two").join("tree").join("a").join("b")), ["in.txt"]);
    assert_eq!(["two/tree/a/b", "two/tree/a", "two/tree"].map(mode), [0o700; 3]);
    assert_eq!(looks(), 1);
}

/// A folder is moved from one server to another, so it is copied, and the
/// first server does not remove it then. That is an error like every other:
/// a question or a line of the log, with the folder and the code of the
/// answer. The job is done; it is cancelled only when the question is
/// answered so.
fn a_folder_that_a_server_does_not_remove() {
    for (status, says) in [(8, "unsupported"), (3, "permission"), (4, "io")] {
        let switch = format!("rmdir={status}");
        let stage = Stage::stand_in("no-rmdir", &[&switch]);
        let there = stage.side.join("there");
        fs::create_dir(&there).unwrap();
        open_stand_in(&stage.engine, "other", &there, &stage.side.join("hold"), &[&switch], PATIENCE).expect("the other server opens");
        let fresh = |name: &str| {
            fs::create_dir(stage.root.join(name)).unwrap();
            fs::write(stage.root.join(name).join("in.txt"), b"in").unwrap();
        };
        let left = |name: &str| {
            assert_eq!(fs::read(there.join(name).join("in.txt")).unwrap(), b"in", "{says}");
            assert!(on_disk(&stage.root.join(name)).is_empty(), "{says}");
        };
        let line = |name: &str| vec![(LogKind::Error, says.to_string(), format!("sftp:stand/{name}"))];
        let lines = |log: &[LogLine]| -> Vec<_> { log.iter().map(|l| (l.kind, l.code.clone(), l.path.to_string_lossy())).collect() };
        // nobody to ask
        fresh("told");
        let (done, log) = job(&stage.engine, Kind::Move, &[stage.loc("told")], Some(&at("sftp:other/")), &[("errors", word("skip"))]);
        assert_eq!((done.state, done.counters.errors, done.counters.skipped, lines(&log)), (State::Done, 1, 0, line("told")), "{:?}", done.error);
        left("told");
        // the question, and its answers
        for (name, choice, state, errors) in [("asked", "skip", State::Done, 1), ("stopped", "cancel", State::Cancelled, 0)] {
            fresh(name);
            let spec = Spec::new(Kind::Move, vec![stage.loc(name)], Some(at("sftp:other/")), Options::default());
            let id = stage.engine.jobs.submit(spec).expect("the job is taken");
            let until = |ready: fn(&Summary) -> bool| {
                let began = Instant::now();
                loop {
                    let now = stage.engine.jobs.get(id).expect("the job");
                    if ready(&now) {
                        return now;
                    }
                    assert!(began.elapsed() < PATIENCE, "{says}: {:?}", now.state);
                    std::thread::sleep(Duration::from_millis(2));
                }
            };
            let asks = until(|now| now.question.is_some() || now.state.ended()).question.expect("a question");
            assert_eq!((asks.kind, asks.code.as_str(), asks.path.to_string_lossy()), ("error", says, format!("sftp:stand/{name}")));
            assert!(stage.engine.jobs.answer(id, asks.id, choice, false, None).expect("an answer it takes"));
            let done = until(|now| now.state.ended());
            assert_eq!((done.state, done.counters.errors), (state, errors), "{says}");
            assert_eq!(lines(&stage.engine.jobs.log(id, 0, 1000).unwrap()), if errors == 0 { Vec::new() } else { line(name) });
            left(name);
        }
        // a server that says only that it failed is asked what is in the folder
        fresh("full");
        let (provider, path) = stage.engine.shared().resolve(&stage.loc("full")).unwrap();
        let full = provider.rmdir(&path, &connav_core::provider::Control::default()).unwrap_err();
        assert_eq!(code(&full), if says == "io" { "not-empty" } else { says });
        stage.engine.sftp.close(&"other".into());
    }
}

/// A file on the server that somebody saves when its last byte was read: the copy
/// is there, and so is the file, whether its length or only its time says it.
fn a_source_that_is_saved_while_it_moves_stays() {
    let stage = Stage::stand_in("saved", &["save=/bag/long=saved, and longer", "save=/bag/same=SAVED NOW"]);
    let bag = stage.root.join("bag");
    fs::create_dir(&bag).unwrap();
    let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_000);
    for name in ["long", "same", "left"] {
        fs::write(bag.join(name), b"as it was").unwrap();
        fs::OpenOptions::new().write(true).open(bag.join(name)).unwrap().set_modified(old).unwrap();
    }
    let done = job(&stage.engine, Kind::Move, &[stage.loc("bag")], Some(&here(&stage.side)), &[("errors", word("skip"))]);
    let mut lines: Vec<(String, String)> = done.1.iter().map(|l| (l.code.clone(), l.path.to_string_lossy())).collect();
    lines.sort();
    let want = ["long", "same"].map(|name| ("changed".to_string(), stage.loc(&format!("bag/{name}")).to_text().to_string_lossy()));
    assert_eq!((lines, done.0.counters.errors), (want.to_vec(), 2));
    assert_eq!(on_disk(&bag), ["long", "same"]);
    assert_eq!([fs::read(bag.join("long")).unwrap(), fs::read(bag.join("same")).unwrap()], [b"saved, and longer".to_vec(), b"SAVED NOW".to_vec()]);
    assert_eq!(on_disk(&stage.side.join("bag")), ["left", "long", "same"]);
    for name in ["left", "long", "same"] {
        assert_eq!(fs::read(stage.side.join("bag").join(name)).unwrap(), b"as it was", "{name}");
    }
}

/// While a synchronise deletes a folder on the server, a link to another folder
/// takes its place, with files of the same names, sizes and times: they stay.
#[cfg(unix)]
fn a_folder_that_becomes_a_link_while_it_is_deleted() {
    let stage = Stage::stand_in("swapped", &["swap=/right/old=/far"]);
    let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_000);
    for folder in ["right/old", "far"] {
        fs::create_dir_all(stage.root.join(folder)).unwrap();
        for name in ["a", "b", "c"] {
            let path = stage.root.join(folder).join(name);
            fs::write(&path, b"alike").unwrap();
            fs::OpenOptions::new().write(true).open(&path).unwrap().set_modified(old).unwrap();
        }
    }
    let left = stage.side.join("left");
    fs::create_dir(&left).unwrap();
    let done = servers::mirror(&stage.engine, [&here(&left), &stage.loc("right")], &[], || {});
    assert_eq!(done.steps, ["delete old"]);
    let codes: Vec<&str> = done.log.iter().map(|l| l.code.as_str()).collect();
    assert_eq!((codes, done.summary.counters.errors), (vec!["changed", "changed"], 1), "{:?}", done.lines());
    assert_eq!(on_disk(&stage.root.join("far")), ["a", "b", "c"]);
    assert_eq!(on_disk(&stage.root.join("right")), ["old", "old-aside"]);
    assert_eq!(on_disk(&stage.root.join("right/old-aside")).len(), 2);
}

/// Files of one name, one size and one time in a folder of the server and in the
/// folder `far/in`, which a link leads to later; their texts tell them apart.
#[cfg(unix)]
fn near_and_far(stage: &Stage, near: &str, names: &[&str]) {
    let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_000);
    for (folder, text) in [(near, "near"), ("far/in", "FAR ")] {
        fs::create_dir_all(stage.root.join(folder)).unwrap();
        for name in names {
            let path = stage.root.join(folder).join(name);
            fs::write(&path, text).unwrap();
            fs::OpenOptions::new().write(true).open(&path).unwrap().set_modified(old).unwrap();
        }
    }
}

/// The folder two levels above the files becomes a link to one that has the same
/// below it, while they are deleted, moved away or written over: what is behind the
/// link stays, and each step after that ends with `changed`.
#[cfg(unix)]
fn a_folder_further_up_that_becomes_a_link() {
    let far = ["in/", "in/a: FAR ", "in/b: FAR ", "in/c: FAR "];
    let skip = ("errors", word("skip"));
    let stage = || {
        let stage = Stage::stand_in("swapped-up", &["swap=/bag/up=/far"]);
        near_and_far(&stage, "bag/up/in", &["a", "b", "c"]);
        stage
    };
    let codes = |done: &(Summary, Vec<LogLine>)| done.1.iter().map(|l| l.code.clone()).collect::<Vec<_>>();
    // the first file goes, then the link is there
    let at = stage();
    let done = job(&at.engine, Kind::Delete, &[at.loc("bag/up")], None, &[("trash", Value::Bool(false)), skip.clone()]);
    assert_eq!((codes(&done), done.0.counters.files_done), (vec!["changed".to_string(); 2], 1), "{:?}", done.1);
    assert_eq!((servers::tree(&at.root.join("far")), on_disk(&at.root.join("bag/up-aside/in")).len()), (far.map(String::from).to_vec(), 2));
    // the first file is open when it comes: its copy is made, the file itself is
    // not where its path leads, and the others are not read
    let at = stage();
    let done = job(&at.engine, Kind::Move, &[at.loc("bag/up")], Some(&here(&at.side)), &[skip.clone()]);
    assert_eq!((codes(&done), done.0.counters.errors), (vec!["changed".to_string(); 3], 3), "{:?}", done.1);
    assert_eq!((servers::tree(&at.root.join("far")), on_disk(&at.root.join("bag/up-aside/in")).len()), (far.map(String::from).to_vec(), 3));
    let copied = servers::tree(&at.side.join("up"));
    assert!(copied.len() == 2 && copied[1].ends_with(": near"), "{copied:?}");
    // the first new file is about to be made
    let at = stage();
    fs::create_dir_all(at.side.join("up/in")).unwrap();
    fs::write(at.side.join("up/in/a"), "from here").unwrap();
    let done = job(&at.engine, Kind::Move, &[here(&at.side.join("up"))], Some(&at.loc("bag")), &[("exists", word("overwrite")), skip]);
    assert_eq!((codes(&done), servers::tree(&at.root.join("far"))), (vec!["changed".to_string()], far.map(String::from).to_vec()), "{:?}", done.1);
    assert_eq!(servers::tree(&at.side.join("up")), ["in/", "in/a: from here"]);
}

#[cfg(not(unix))]
fn a_folder_further_up_that_becomes_a_link() {
    // (the stand-in makes no links on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// The next question of the job, after the one with the number `after`.
fn asks(stage: &Stage, id: u64, after: u64) -> connav_core::jobs::Question {
    let began = Instant::now();
    loop {
        let now = stage.engine.jobs.get(id).expect("the job");
        assert!(!now.state.ended() && began.elapsed() < PATIENCE, "{:?} {:?}", now.state, now.error);
        if let Some(question) = now.question.filter(|question| question.id > after) {
            return question;
        }
        std::thread::sleep(Duration::from_millis(2));
    }
}

/// A file that is another one by its size or its time than the listing of its folder
/// said is not taken for the one that is to be moved, unless it is tried again.
fn a_source_that_is_not_what_was_listed() {
    let stage = Stage::stand_in("listed", &[]);
    let bag = stage.root.join("bag");
    fs::create_dir(&bag).unwrap();
    fs::create_dir(stage.side.join("bag")).unwrap();
    for name in ["a", "b"] {
        fs::write(bag.join(name), "listed").unwrap();
        fs::write(stage.side.join("bag").join(name), "old").unwrap();
    }
    let id = stage.engine.jobs.submit(Spec::new(Kind::Move, vec![stage.loc("bag")], Some(here(&stage.side)), Options::default())).expect("the job is taken");
    let answer = |question: &connav_core::jobs::Question, choice: &str| assert!(stage.engine.jobs.answer(id, question.id, choice, false, None).expect("an answer it takes"));
    let first = asks(&stage, id, 0);
    // (a server lists in any order)
    let other = if first.path.to_string_lossy().ends_with('a') { "b" } else { "a" };
    fs::write(bag.join(other), "somebody wrote it").unwrap();
    answer(&first, "overwrite");
    let second = asks(&stage, id, first.id);
    assert_eq!((first.kind, second.kind), ("exists", "exists"));
    answer(&second, "overwrite");
    let changed = asks(&stage, id, second.id);
    assert_eq!((changed.kind, changed.code.as_str()), ("error", "changed"));
    assert_eq!(fs::read(stage.side.join("bag").join(other)).unwrap(), b"old");
    // (tried again from the start: what has the name is asked about once more)
    answer(&changed, "retry");
    answer(&asks(&stage, id, changed.id), "overwrite");
    let began = Instant::now();
    while !stage.engine.jobs.get(id).expect("the job").state.ended() {
        assert!(began.elapsed() < PATIENCE);
        std::thread::sleep(Duration::from_millis(2));
    }
    assert_eq!((fs::read(stage.side.join("bag").join(other)).unwrap(), bag.exists()), (b"somebody wrote it".to_vec(), false));
}

/// The same before the new file or link is made that is to replace one: what looks
/// like the one that was compared is in another folder, and stays. The folder that
/// becomes a link is the one above it.
#[cfg(unix)]
fn a_folder_that_becomes_a_link_before_a_file_is_replaced() {
    let stage = Stage::stand_in("swapped-first", &["swap=/right/both=/far"]);
    near_and_far(&stage, "right/both/in", &["a"]);
    let left = stage.side.join("left");
    fs::create_dir_all(left.join("both/in")).unwrap();
    fs::write(left.join("both/in/a"), b"the newer one").unwrap();
    let done = servers::mirror(&stage.engine, [&here(&left), &stage.loc("right")], &[], || {});
    assert_eq!((done.steps.clone(), done.codes()), (vec!["replace both/in/a".to_string()], vec!["changed a".to_string()]), "{:?}", done.lines());
    assert_eq!(servers::tree(&stage.root.join("far")), ["in/", "in/a: FAR "]);
    assert_eq!(servers::tree(&stage.root.join("right/both-aside")), ["in/", "in/a: near"]);
    let stage = Stage::stand_in("swapped-link", &["swap=/right/both=/far"]);
    let left = stage.side.join("left");
    for (folder, text) in [(stage.root.join("right/both"), "old"), (stage.root.join("far"), "old"), (left.join("both"), "the newer one")] {
        fs::create_dir_all(&folder).unwrap();
        std::os::unix::fs::symlink(text, folder.join("l")).unwrap();
    }
    let done = servers::mirror(&stage.engine, [&here(&left), &stage.loc("right")], &[("links", word("copy"))], || {});
    assert_eq!((done.steps.clone(), done.codes()[0].as_str()), (vec!["replace-link both/l".to_string()], "changed l"), "{:?}", done.lines());
    // (the new link was made there, and the log has its name)
    let far = servers::tree(&stage.root.join("far"));
    let new = far.last().and_then(|line| line.strip_suffix(" -> the newer one")).expect("the new link");
    assert_eq!((far.len(), far[0].as_str()), (2, "l -> old"));
    assert!(done.codes()[1..] == [format!("changed {new}")], "{:?}", done.lines());
    assert_eq!(servers::tree(&stage.root.join("right/both-aside")), ["l -> old"]);
}

#[cfg(not(unix))]
fn a_folder_that_becomes_a_link_before_a_file_is_replaced() {
    // (the stand-in makes no links on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// The answer to the last bytes is a refusal: the folder whose place the file was to
/// take stays.
fn a_server_without_room_for_the_last_bytes() {
    let stage = Stage::stand_in("room", &["room=20"]);
    let bag = stage.root.join("bag");
    fs::create_dir_all(bag.join("x")).unwrap();
    fs::write(bag.join("x/in"), "in the folder").unwrap();
    servers::a_folder_stays(&stage.engine, &stage.side, &stage.loc("bag"), "io", &|| servers::tree(&bag));
}

/// Two sessions onto one folder, which no server tells: nothing that is moved onto
/// itself goes, in either order of the two.
fn two_sessions_of_one_server() {
    for switches in [&[][..], &["posix"]] {
        let stage = Stage::stand_in("two-sessions", switches);
        let bag = stage.root.join("bag");
        servers::for_itself(&bag);
        open_stand_in(&stage.engine, "other", &stage.root, &stage.side.join("hold"), switches, PATIENCE).expect("the other session opens");
        servers::onto_itself(&stage.engine, [&stage.loc("bag"), &at("sftp:other/bag")], &["overwrite", "append", "resume"], &|| servers::tree(&bag));
        // a part file that was left in the source folder does not make the two one
        fs::create_dir(stage.root.join("to")).unwrap();
        fs::write(stage.root.join("to/f"), "old").unwrap();
        fs::write(bag.join("f.connav-part"), "left there").unwrap();
        let (done, log) = job(&stage.engine, Kind::Move, &[stage.loc("bag/f")], Some(&at("sftp:other/to")), &[("exists", word("overwrite"))]);
        assert_eq!((done.state, log.len(), servers::tree(&stage.root.join("to"))), (State::Done, 0, vec!["f: the only one".to_string()]), "{log:?}");
        assert_eq!(on_disk(&bag), ["empty", "f.connav-part", "g", "sub"]);
        stage.engine.sftp.close(&"other".into());
    }
}

/// The two files of the server, which shows the folder `root`.
fn accounts(root: &Path, users: &[u8], groups: &[u8]) {
    fs::create_dir_all(root.join("etc")).unwrap();
    fs::write(root.join("etc/passwd"), users).unwrap();
    fs::write(root.join("etc/group"), groups).unwrap();
}

/// The numbers a file of the stand-in has.
fn numbers(stage: &Stage, rel: &str) -> (u32, u32) {
    let stat = stage.engine.stat(&stage.loc(rel), false, &Allowed::none()).unwrap().stat.unwrap();
    (stat.uid.unwrap(), stat.gid.unwrap())
}

/// How often the server was asked for something of `/etc`.
fn looks(stage: &Stage, what: &str) -> usize {
    stage.messages().lines().filter(|line| line.starts_with(what)).count()
}

/// A stage with the session of the account `user` and a file `f`.
fn stage_of(tag: &str, user: Option<&str>, switches: &[&str], names: Option<ByCommand>, timeout: Duration) -> Stage {
    let top = folder(tag);
    let (root, side, hold) = (top.join("served"), top.join("side"), top.join("hold"));
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&side).unwrap();
    fs::write(root.join("f"), "f").unwrap();
    let mut args: Vec<Text> = vec!["--stand-in".into(), format!("root={}", root.display()).into(), format!("hold={}", hold.display()).into()];
    args.extend(switches.iter().map(|s| Text::from(*s)));
    let engine = Engine::new();
    let options = OpenOptions { timeout, user: user.map(Text::from), names, ..OpenOptions::default() };
    engine.sftp.open(&"stand".into(), &text(&std::env::current_exe().unwrap()), &args, &options).expect("the stand-in opens");
    Stage { engine, site: "stand".into(), root, base: "sftp:stand".into(), hold: Some(hold), side }
}

fn names_from_the_two_files() {
    let stage = stage_of("names", Some("maple"), &[], None, PATIENCE);
    let (uid, gid) = numbers(&stage, "f");
    accounts(&stage.root, format!("root:x:0:0::/:\nmaple:x:{uid}:{gid}::/:\nmaple2:x:{uid}:5::/:\n").as_bytes(), format!("wood:x:{gid}:\n").as_bytes());
    // a job and a listing that shows no owner ask for nothing
    names(&stage, "");
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("f")], Some(&here(&stage.side)), &[]));
    assert_eq!(looks(&stage, "look /etc/"), 0);
    let listing = servers::listing(&stage.engine, &stage.loc(""));
    let first = servers::whose_now(&listing, "f");
    assert!(first.0 == uid.to_string() || first.0 == "maple", "{first:?}");
    let before = listing.gen();
    servers::settle(&listing);
    let now = servers::whose_now(&listing, "f");
    assert_eq!((now.0.as_str(), now.1.as_str()), ("maple", "wood"));
    assert!(matches!(now.2, Some(("owner", bits)) if bits & 6 == 6), "{now:?}");
    assert!(listing.gen() > before || first == now);
    // once in a session, whoever asks
    servers::whose(&stage.engine, &stage.loc(""), "etc");
    let known = stage.engine.people(&stage.loc("f"), Some(uid), Some(4_000_000_000), Some(0o100_640)).unwrap();
    assert_eq!((known.owner.map(|n| n.to_string_lossy()).as_deref(), known.group), (Some("maple"), None));
    assert_eq!(known.rights.map(|r| (r.class.as_str(), r.bits)), Some(("owner", 6)));
    assert_eq!((looks(&stage, "look /etc/"), looks(&stage, "open /etc/")), (2, 2));
    assert_eq!((looks(&stage, "read /etc/passwd"), looks(&stage, "read /etc/group")), (1, 1));
    // what is no server has none of it
    assert_eq!(stage.engine.people(&here(&stage.root), Some(uid), Some(gid), Some(0o644)).unwrap(), Default::default());
    // the rows that are still there lose the names with the session
    assert!(stage.engine.sftp.close(&stage.site));
    assert_eq!(servers::whose_now(&listing, "f"), (uid.to_string(), gid.to_string(), None));
}

fn names_of_a_server_without_the_files() {
    let stage = stage_of("no-names", Some("maple"), &[], None, PATIENCE);
    let (uid, gid) = numbers(&stage, "f");
    // (a folder is no file, and nobody opens it)
    fs::create_dir_all(stage.root.join("etc/group")).unwrap();
    for _ in 0..3 {
        assert_eq!(servers::whose(&stage.engine, &stage.loc(""), "f"), (uid.to_string(), gid.to_string(), None));
    }
    assert_eq!((looks(&stage, "look /etc/"), looks(&stage, "open /etc/")), (2, 0));
    assert_eq!(stage.engine.sftp.state(&stage.site).unwrap().notes, Vec::<String>::new());
    // it is not asked again when the files come
    accounts_later(&stage, uid);
    assert_eq!(servers::whose(&stage.engine, &stage.loc(""), "f").0, uid.to_string());
}

fn accounts_later(stage: &Stage, uid: u32) {
    fs::remove_dir(stage.root.join("etc/group")).unwrap();
    accounts(&stage.root, format!("maple:x:{uid}:1::/:\n").as_bytes(), b"");
}

fn names_from_hostile_files() {
    let stage = stage_of("hostile", Some("oak"), &[], None, PATIENCE);
    let (uid, gid) = numbers(&stage, "f");
    let mut users = b"\0\xff\xfe::::\n".to_vec();
    users.extend(vec![b'x'; 300_000]);
    users.extend(format!("\n\u{1b}]0;title\u{7}\u{202e}ma\u{1b}[31mple/..\r\u{2028}\u{85}{}:x:{uid}:0:\n", "e".repeat(5000)).as_bytes());
    for n in 0..100_000 {
        users.extend(format!("u{n}:x:{}:\n", 1_000_000 + n).as_bytes());
    }
    accounts(&stage.root, &users, format!("a\nb:x:{gid}:\n").as_bytes());
    let (owner, group, rights) = servers::whose(&stage.engine, &stage.loc(""), "f");
    assert!(owner.starts_with("maple/..e") && owner.chars().count() == NAME_MOST, "{owner:?}");
    assert!(!owner.chars().any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{202e}')), "{owner:?}");
    assert_eq!((group.as_str(), rights), ("b", None));
    let of = |n: usize| stage.engine.people(&stage.loc("f"), Some(1_000_000 + n as u32), None, None).unwrap().owner;
    assert!(of(0).is_some() && of(ENTRIES_MOST).is_none());
    assert!(looks(&stage, "read /etc/passwd") <= FILE_MOST / CHUNK);
    assert_eq!(stage.engine.sftp.state(&stage.site).unwrap().phase, "connected");
}

fn names_from_a_file_without_an_end() {
    for (switches, most) in [(&["endless=/etc/passwd"][..], FILE_MOST / CHUNK), (&["endless=/etc/passwd", "short"], READS_MOST)] {
        let stage = stage_of("endless", None, switches, None, PATIENCE);
        let (uid, gid) = numbers(&stage, "f");
        accounts(&stage.root, b"", format!("wood:x:{gid}:\n").as_bytes());
        let (owner, group, _) = servers::whose(&stage.engine, &stage.loc(""), "f");
        assert_eq!((owner, group.as_str()), (uid.to_string(), "wood"));
        assert_eq!(looks(&stage, "read /etc/passwd"), most);
        // the names it had before that count
        assert!(stage.engine.people(&stage.loc("f"), Some(77), None, None).unwrap().owner.is_some());
    }
}

/// A server that does not answer for the file: the panel goes on with numbers,
/// and the time of the session is the end of it.
fn names_that_do_not_come() {
    let stage = stage_of("stuck", Some("maple"), &["stuck=/etc/passwd"], None, Duration::from_millis(1500));
    let (uid, gid) = numbers(&stage, "f");
    accounts(&stage.root, format!("maple:x:{uid}:1::/:\n").as_bytes(), format!("wood:x:{gid}:\n").as_bytes());
    // (what is known now asks for nothing)
    assert_eq!(stage.engine.people_now(&stage.loc("f"), Some(uid), Some(gid), Some(0o644)).unwrap(), Default::default());
    assert_eq!(looks(&stage, "look /etc/"), 0);
    let listing = servers::listing(&stage.engine, &stage.loc(""));
    assert_eq!(servers::whose_now(&listing, "f"), (uid.to_string(), gid.to_string(), None));
    // and does not wait for the read that goes on
    assert_eq!(stage.engine.people_now(&stage.loc("f"), Some(uid), Some(gid), Some(0o644)).unwrap(), Default::default());
    assert!(read(&stage, "f").unwrap() == b"f");
    assert_eq!(stage.engine.people(&stage.loc("f"), Some(uid), Some(gid), Some(0o644)).unwrap(), Default::default());
    assert_eq!(servers::whose(&stage.engine, &stage.loc(""), "f").0, uid.to_string());
    assert_eq!((looks(&stage, "look /etc/passwd"), stage.engine.sftp.state(&stage.site).unwrap().phase), (1, "connected"));
    // a close does not wait for it
    let stage = stage_of("stuck-close", Some("maple"), &["stuck=/etc/passwd"], None, PATIENCE);
    accounts(&stage.root, b"maple:x:1:1::/:\n", b"");
    let listing = servers::listing(&stage.engine, &stage.loc(""));
    servers::whose_now(&listing, "f");
    assert!(listing.busy());
    assert!(stage.engine.sftp.close(&stage.site));
    servers::settle(&listing);
}

fn names_are_of_one_session() {
    let stage = stage_of("one-session", Some("maple"), &[], None, PATIENCE);
    let (uid, gid) = numbers(&stage, "f");
    accounts(&stage.root, format!("maple:x:{uid}:{gid}::/:\n").as_bytes(), b"");
    let other = stage.side.join("other");
    fs::create_dir(&other).unwrap();
    fs::write(other.join("f"), "f").unwrap();
    accounts(&other, format!("birch:x:{uid}:{gid}::/:\n").as_bytes(), b"");
    let (hold, there) = (stage.side.join("hold"), at("sftp:other/"));
    open_stand_in(&stage.engine, "other", &other, &hold, &[], PATIENCE).unwrap();
    let mine = servers::whose(&stage.engine, &stage.loc(""), "f");
    assert_eq!((mine.0.as_str(), mine.2.is_some()), ("maple", true));
    // (this one was not told who is logged in)
    assert_eq!(servers::whose(&stage.engine, &there, "f"), ("birch".into(), gid.to_string(), None));
    // the same site once more: what the last session knew is gone
    assert!(stage.engine.sftp.close(&"other".into()));
    accounts(&other, format!("cedar:x:{uid}:{gid}::/:\n").as_bytes(), b"");
    assert!(gone(&hold));
    open_stand_in(&stage.engine, "other", &other, &hold, &[], PATIENCE).unwrap();
    assert_eq!(servers::whose(&stage.engine, &there, "f").0, "cedar");
    // in a temp panel each entry has the names of its server
    let panel = at("tmp:1");
    stage.engine.temp.add(1, &[stage.loc("f"), there.join(&"f".into()).unwrap()], Some(&Allowed::none())).unwrap();
    let listing = servers::listing(&stage.engine, &panel);
    let owners = |listing: &connav_core::listing::Listing| -> Vec<String> {
        let mut all: Vec<String> = (0..listing.count()).filter_map(|i| match listing.cell(i, "owner") {
            connav_core::listing::Cell::Text(text) => Some(text.to_string_lossy()),
            _ => None,
        }).collect();
        all.sort();
        all
    };
    assert_eq!(owners(&listing), ["cedar", "maple"]);
    assert!(stage.engine.sftp.close(&"other".into()));
    assert_eq!(owners(&listing), [uid.to_string(), "maple".into()]);
}

/// One more login, when the entry wants it: what the commands say counts, the
/// two files are not read, and it is over when the session is open.
fn names_by_command() {
    let program = text(&std::env::current_exe().unwrap());
    let host = folder("names-host");
    let by = |args: Vec<Text>| Some(ByCommand { program: program.clone(), args, ask: None });
    let shell = || by(vec!["--names".into(), text(&host)]);
    fs::write(host.join("passwd"), "birch:*:1000:1000::/:\n").unwrap();
    fs::write(host.join("group"), "\u{1b}[7mwood:x:1000:\nsea:x:5:\n").unwrap();
    fs::write(host.join("id"), "uid=1000(birch) gid=1000(wood) groups=1000(wood),5(sea)\n").unwrap();
    let stage = stage_of("by-command", Some("maple"), &[], shell(), PATIENCE);
    assert_eq!(servers::asked(&host), ["passwd", "group", "id"]);
    let known = stage.engine.people(&stage.loc("f"), Some(1000), Some(5), Some(0o100_640)).unwrap();
    assert_eq!((known.owner.unwrap().to_string_lossy(), known.group.unwrap().to_string_lossy()), ("birch".into(), "sea".into()));
    let rights = |uid| stage.engine.people(&stage.loc("f"), Some(uid), Some(5), Some(0o100_640)).unwrap().rights.map(|r| (r.class.as_str(), r.bits));
    assert_eq!((rights(1000), rights(2)), (Some(("owner", 6)), Some(("group", 4))));
    assert_eq!((looks(&stage, "look /etc/"), servers::asked(&host).len()), (0, 3));
    // nobody asked for it
    fs::remove_file(host.join("asked")).unwrap();
    let stage = stage_of("no-command", Some("maple"), &[], None, PATIENCE);
    servers::whose(&stage.engine, &stage.loc(""), "f");
    assert_eq!(servers::asked(&host), Vec::<String>::new());
    // a login that fails, a program that is not there, and a host that says
    // nothing: the session is open, and the files say it
    for names in [by(vec!["--stand-in".into(), "refuse".into()]), by(vec!["--names".into(), text(&host.join("nothing"))]), Some(ByCommand { program: text(&host.join("none")), args: Vec::new(), ask: None })] {
        let stage = stage_of("command-fails", Some("maple"), &[], names, PATIENCE);
        let (uid, gid) = numbers(&stage, "f");
        accounts(&stage.root, format!("maple:x:{uid}:{gid}::/:\n").as_bytes(), b"");
        let (owner, _, rights) = servers::whose(&stage.engine, &stage.loc(""), "f");
        assert_eq!((owner.as_str(), rights.is_some()), ("maple", true));
    }
    let _ = fs::remove_dir_all(host);
}

/// The one more login is given up while the session waits for it: its program goes,
/// the session is open, and the two files say the names.
fn names_by_command_that_are_given_up() {
    let program = text(&std::env::current_exe().unwrap());
    let top = folder("given-up");
    let (root, hold, extra) = (top.join("served"), top.join("hold"), top.join("extra"));
    fs::create_dir_all(&root).unwrap();
    fs::write(root.join("f"), "f").unwrap();
    let line = |hold: &Path, more: &[&str]| -> Vec<Text> {
        let mut args: Vec<Text> = vec!["--stand-in".into(), format!("root={}", root.display()).into(), format!("hold={}", hold.display()).into()];
        args.extend(more.iter().map(|s| Text::from(*s)));
        args
    };
    let site: Text = "stand".into();
    let engine = Engine::new();
    // (no session, and one that has no such login)
    assert!(!engine.sftp.leave_names(&site));
    let names = ByCommand { program: program.clone(), args: line(&extra, &["silent"]), ask: None };
    let options = OpenOptions { timeout: PATIENCE, user: Some("maple".into()), names: Some(names), ..OpenOptions::default() };
    std::thread::scope(|scope| {
        let opening = scope.spawn(|| engine.sftp.open(&site, &program, &line(&hold, &[]), &options));
        let began = Instant::now();
        while !runs(&extra) {
            assert!(began.elapsed() < PATIENCE, "it does not start");
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(engine.sftp.state(&site).unwrap().phase, "connected");
        assert!(!opening.is_finished());
        assert!(engine.sftp.leave_names(&site));
        // (its program is gone when that returns)
        assert!(!runs(&extra));
        opening.join().unwrap().expect("the session is open");
    });
    assert!(!engine.sftp.leave_names(&site));
    assert!(runs(&hold));
    let stage = Stage { engine, site, root, base: "sftp:stand".into(), hold: Some(hold), side: top.join("side") };
    let (uid, gid) = numbers(&stage, "f");
    accounts(&stage.root, format!("maple:x:{uid}:{gid}::/:\n").as_bytes(), b"");
    let (owner, _, rights) = servers::whose(&stage.engine, &stage.loc(""), "f");
    assert_eq!((owner.as_str(), rights.is_some()), ("maple", true));
    assert_eq!((looks(&stage, "look /etc/passwd"), stage.engine.sftp.state(&stage.site).unwrap().phase), (1, "connected"));
}

/// Another file of the same length has the name when the answer comes: it gets no
/// byte, and the question comes again.
fn an_append_goes_into_the_file_that_was_asked_about() {
    let stage = Stage::stand_in("append", &[]);
    fs::write(stage.side.join("f"), b"0123456789").unwrap();
    let there = stage.root.join("f");
    fs::write(&there, b"01234").unwrap();
    let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_000);
    fs::OpenOptions::new().write(true).open(&there).unwrap().set_modified(old).unwrap();
    let id = stage.engine.jobs.submit(Spec::new(Kind::Move, vec![here(&stage.side.join("f"))], Some(stage.loc("")), Options::default())).expect("the job is taken");
    let first = asks(&stage, id, 0).id;
    fs::write(stage.root.join("other"), b"abcde").unwrap();
    fs::rename(stage.root.join("other"), &there).unwrap();
    assert!(stage.engine.jobs.answer(id, first, "resume", false, None).expect("an answer it takes"));
    let again = asks(&stage, id, first).id;
    assert_eq!((fs::read(&there).unwrap(), stage.side.join("f").exists()), (b"abcde".to_vec(), true));
    assert!(stage.engine.jobs.answer(id, again, "cancel", false, None).expect("an answer it takes"));
}

#[cfg(not(unix))]
fn a_folder_that_becomes_a_link_while_it_is_deleted() {
    // (the stand-in makes no links on Windows)
    NOT_RUN.store(true, Ordering::Relaxed);
}

// ---------------------------------------------------------------------------
// the stand-in
// ---------------------------------------------------------------------------

/// A small server for SFTP version 3 over one folder, with switches for
/// what a server must not do. Its arguments:
///
/// * `root=<folder>`: what it shows as `/`;
/// * `hold=<file>`: a file it keeps while it runs (`runs`);
/// * `say=<text>`: written to the error output at the start;
/// * `posix`: it has `posix-rename@openssh.com`, and takes the two paths of
///   a link in the order of OpenSSH;
/// * `many=<n>`: the folder `/many` has n entries and two bad names;
/// * `short`: a read gives 1000 bytes at the most;
/// * `big`: the answer to the first look at an entry says it is 2 GiB long;
/// * `unknown`: that answer has the id of no request;
/// * `die=<n>`: it ends when bytes from n on are read;
/// * `silent`: it never answers, and does not end by itself for a while;
/// * `refuse`: it ends at once with the status 255;
/// * `deaf`: it does not end when its input ends.
/// * `stall`: at the first write it stops reading, and answers no more.
/// * `room=<n>`: a write that ends behind byte n of a file is refused;
/// * `link=<path>=<text>`: a link with that text at the path below `/`. It
///   is on no disk, and with one such switch every link the server is asked
///   to make is kept that way too: so a link can have any text on every
///   system, and nothing ever looks its text up;
/// * `file=<path>`: a file that is listed and looked at and is on no disk
///   (a name this system cannot have). It cannot be opened;
/// * `wide`: a new folder does not get the mode that is asked for;
/// * `fixed`: the mode of a folder cannot be set afterwards;
/// * `rmdir=<n>`: no folder is removed, the answer is the status n;
/// * `save=<path>=<text>`: when a read has come to the end of the file at the
///   path, the file gets this text, once: somebody saves it;
/// * `swap=<path>=<other>`: when the first file below the folder at the path is
///   removed or was opened to be read, or before the first one is made there, the
///   folder gets the name `<name>-aside`, and a link to the other folder its own
///   (Unix);
/// * `plain=<path>=<octal>`: a folder that is made without a mode anywhere
///   below the folder at the path gets these permission bits, as a default
///   access list of that folder would give them.
///
/// A file or folder whose name begins with `denied` cannot be opened. Every
/// request that opens, renames or makes a folder is a line on the error
/// output; the line of an open ends with the mode of the folder the file is
/// in.
mod stand_in {
    use std::collections::{HashMap, VecDeque};
    use std::fs::{self, File, FileTimes, Metadata};
    use std::io::{Read, Seek, SeekFrom, Write};
    use std::path::{Path, PathBuf};
    use std::time::{Duration, UNIX_EPOCH};

    const OK: u32 = 0;
    const EOF: u32 = 1;
    const NO_SUCH_FILE: u32 = 2;
    const PERMISSION_DENIED: u32 = 3;
    const FAILURE: u32 = 4;
    const OP_UNSUPPORTED: u32 = 8;

    #[derive(Default)]
    struct Switches {
        root: PathBuf,
        hold: Option<PathBuf>,
        say: Option<String>,
        posix: bool,
        many: usize,
        short: bool,
        big: bool,
        unknown: bool,
        die: Option<u64>,
        silent: bool,
        refuse: bool,
        deaf: bool,
        stall: bool,
        room: Option<u64>,
        links: Vec<(String, String)>,
        files: Vec<String>,
        wide: bool,
        fixed: bool,
        rmdir: Option<u32>,
        plain: Vec<(String, u32)>,
        saves: Vec<(String, String)>,
        swap: Option<(String, String)>,
        /// A file whose reads give names without an end, and one whose reads
        /// get no answer.
        endless: Option<String>,
        stuck: Option<String>,
    }

    /// The links that are on no disk: the path on this machine that each
    /// would have, and its text.
    type Links = HashMap<PathBuf, String>;

    /// What the server keeps in its memory.
    #[derive(Default)]
    struct Kept {
        modes: Modes,
        links: Links,
        /// Links are kept in `links` and not made on the disk.
        made_up: bool,
        /// Files that are on no disk.
        files: Vec<PathBuf>,
        /// The texts of `save` that are still to come.
        saves: Vec<(PathBuf, String)>,
        /// The two folders of `swap`, until it is done.
        swap: Option<(PathBuf, PathBuf)>,
    }

    enum Open {
        File(File, PathBuf),
        /// The names that are not handed out yet, each with its attributes.
        Dir(VecDeque<(Vec<u8>, Vec<u8>)>),
    }

    enum Answer {
        Status(u32),
        Handle(u32),
        Data(Vec<u8>),
        Names(Vec<(Vec<u8>, Vec<u8>)>),
        Attrs(Vec<u8>),
    }

    /// The fields of a request.
    struct Fields<'a>(&'a [u8]);

    impl<'a> Fields<'a> {
        fn take(&mut self, n: usize) -> &'a [u8] {
            let (head, rest) = self.0.split_at(n.min(self.0.len()));
            self.0 = rest;
            head
        }

        fn u32(&mut self) -> u32 {
            self.take(4).iter().fold(0, |v, b| (v << 8) | u32::from(*b))
        }

        fn u64(&mut self) -> u64 {
            self.take(8).iter().fold(0, |v, b| (v << 8) | u64::from(*b))
        }

        fn string(&mut self) -> &'a [u8] {
            let n = self.u32() as usize;
            self.take(n)
        }

        /// Size, owner, mode, times: what a request sets.
        fn attrs(&mut self) -> (Option<u64>, Option<(u32, u32)>, Option<u32>, Option<(u32, u32)>) {
            let flags = self.u32();
            let size = (flags & 1 != 0).then(|| self.u64());
            let owner = (flags & 2 != 0).then(|| (self.u32(), self.u32()));
            let mode = (flags & 4 != 0).then(|| self.u32());
            let times = (flags & 8 != 0).then(|| (self.u32(), self.u32()));
            (size, owner, mode, times)
        }
    }

    fn put32(out: &mut Vec<u8>, v: u32) {
        out.extend_from_slice(&v.to_be_bytes());
    }

    fn put(out: &mut Vec<u8>, bytes: &[u8]) {
        put32(out, bytes.len() as u32);
        out.extend_from_slice(bytes);
    }

    fn send(output: &mut impl Write, kind: u8, body: &[u8]) {
        let mut packet = Vec::with_capacity(body.len() + 5);
        put32(&mut packet, body.len() as u32 + 1);
        packet.push(kind);
        packet.extend_from_slice(body);
        if output.write_all(&packet).and_then(|()| output.flush()).is_err() {
            std::process::exit(0);
        }
    }

    fn status_of(e: &std::io::Error) -> u32 {
        match e.kind() {
            std::io::ErrorKind::NotFound => NO_SUCH_FILE,
            std::io::ErrorKind::PermissionDenied => PERMISSION_DENIED,
            _ => FAILURE,
        }
    }

    fn done(result: std::io::Result<()>) -> Answer {
        Answer::Status(result.as_ref().map_or_else(status_of, |()| OK))
    }

    /// The modes that were set, where the system keeps none (Windows).
    type Modes = HashMap<PathBuf, u32>;

    #[cfg(unix)]
    fn facts(_path: &Path, meta: &Metadata, _modes: &Modes) -> (u32, u32, u32) {
        use std::os::unix::fs::MetadataExt;
        (meta.uid(), meta.gid(), meta.mode())
    }

    #[cfg(not(unix))]
    fn facts(path: &Path, meta: &Metadata, modes: &Modes) -> (u32, u32, u32) {
        let (kind, usual) = if meta.is_dir() { (0o040_000, 0o755) } else { (0o100_000, 0o644) };
        (1000, 1000, kind | modes.get(path).copied().unwrap_or(usual))
    }

    #[cfg(unix)]
    fn set_mode(path: &Path, mode: u32, _modes: &mut Modes) -> std::io::Result<()> {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(mode & 0o7777))
    }

    #[cfg(not(unix))]
    fn set_mode(path: &Path, mode: u32, modes: &mut Modes) -> std::io::Result<()> {
        modes.insert(path.to_path_buf(), mode & 0o7777);
        Ok(())
    }

    fn attrs(path: &Path, meta: &Metadata, modes: &Modes) -> Vec<u8> {
        let seconds = |time: std::io::Result<std::time::SystemTime>| time.ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map_or(0, |d| d.as_secs() as u32);
        let (uid, gid, mode) = facts(path, meta, modes);
        let mut out = Vec::new();
        put32(&mut out, 0xf);
        out.extend_from_slice(&meta.len().to_be_bytes());
        for v in [uid, gid, mode, seconds(meta.accessed()), seconds(meta.modified())] {
            put32(&mut out, v);
        }
        out
    }

    /// The attributes of a link that is on no disk.
    fn link_attrs(text: &str) -> Vec<u8> {
        let mut out = made_up();
        out[4..12].copy_from_slice(&(text.len() as u64).to_be_bytes());
        out[20..24].copy_from_slice(&0o120_777u32.to_be_bytes());
        out
    }

    /// The permission bits of the folder `path`, for the log.
    fn folder_mode(path: &Path, modes: &Modes) -> String {
        fs::metadata(path).map_or_else(|_| "none".to_string(), |meta| format!("{:o}", facts(path, &meta, modes).2 & 0o7777))
    }

    /// Attributes made up for an entry that is on no disk: a file.
    fn made_up() -> Vec<u8> {
        let mut out = Vec::new();
        put32(&mut out, 0xf);
        out.extend_from_slice(&3u64.to_be_bytes());
        for v in [1000, 1000, 0o100_644, 1_700_000_000, 1_700_000_000] {
            put32(&mut out, v);
        }
        out
    }

    /// Puts on `path` what a request sets.
    fn set(path: &Path, file: Option<&File>, wanted: (Option<u64>, Option<(u32, u32)>, Option<u32>, Option<(u32, u32)>), modes: &mut Modes) -> std::io::Result<()> {
        let (size, owner, mode, times) = wanted;
        let meta = fs::metadata(path)?;
        if let Some(owner) = owner {
            let (uid, gid, _) = facts(path, &meta, modes);
            if owner != (uid, gid) {
                return Err(std::io::ErrorKind::PermissionDenied.into());
            }
        }
        let opened;
        let file = match file {
            Some(file) => Some(file),
            // (a folder cannot be opened this way on Windows: its times stay)
            None if meta.is_dir() && cfg!(windows) => None,
            None if size.is_some() || times.is_some() => {
                opened = if meta.is_dir() { File::open(path)? } else { fs::OpenOptions::new().write(true).open(path)? };
                Some(&opened)
            }
            None => None,
        };
        if let (Some(size), Some(file)) = (size, file) {
            file.set_len(size)?;
        }
        if let Some(mode) = mode {
            set_mode(path, mode, modes)?;
        }
        if let (Some((atime, mtime)), Some(file)) = (times, file) {
            let at = |s: u32| UNIX_EPOCH + Duration::from_secs(u64::from(s));
            file.set_times(FileTimes::new().set_accessed(at(atime)).set_modified(at(mtime)))?;
        }
        Ok(())
    }

    /// Does what `swap` asks for, once, when `path` is below its folder.
    fn swap_for(swap: &mut Option<(PathBuf, PathBuf)>, path: &Path) {
        if let Some((folder, other)) = swap.take_if(|(folder, _)| path != folder && path.starts_with(folder)) {
            let aside = format!("{}-aside", folder.file_name().unwrap_or_default().to_string_lossy());
            let _ = fs::rename(&folder, folder.with_file_name(aside));
            link_at(&folder, &other.to_string_lossy());
        }
    }

    /// The parts of a path of the protocol, without `.` and `..`.
    fn parts(remote: &[u8]) -> Vec<String> {
        let mut parts: Vec<String> = Vec::new();
        for part in String::from_utf8_lossy(remote).split('/') {
            match part {
                "" | "." => {}
                ".." => {
                    parts.pop();
                }
                name => parts.push(name.to_string()),
            }
        }
        parts
    }

    pub fn run(args: &[String]) {
        let mut sw = Switches::default();
        for arg in args {
            let (key, value) = arg.split_once('=').unwrap_or((arg, ""));
            match key {
                "root" => sw.root = PathBuf::from(value),
                "hold" => sw.hold = Some(PathBuf::from(value)),
                "say" => sw.say = Some(value.to_string()),
                "posix" => sw.posix = true,
                "many" => sw.many = value.parse().unwrap_or(0),
                "short" => sw.short = true,
                "big" => sw.big = true,
                "unknown" => sw.unknown = true,
                "die" => sw.die = value.parse().ok(),
                "silent" => sw.silent = true,
                "refuse" => sw.refuse = true,
                "deaf" => sw.deaf = true,
                "stall" => sw.stall = true,
                "room" => sw.room = value.parse().ok(),
                "link" => match value.split_once('=') {
                    Some((path, text)) => sw.links.push((path.to_string(), text.to_string())),
                    None => std::process::exit(2),
                },
                "file" => sw.files.push(value.to_string()),
                "wide" => sw.wide = true,
                "fixed" => sw.fixed = true,
                "endless" => sw.endless = Some(value.to_string()),
                "stuck" => sw.stuck = Some(value.to_string()),
                "rmdir" => sw.rmdir = value.parse().ok(),
                "save" | "swap" => match value.split_once('=').map(|(path, more)| (path.to_string(), more.to_string())) {
                    Some(pair) if key == "save" => sw.saves.push(pair),
                    Some(pair) => sw.swap = Some(pair),
                    None => std::process::exit(2),
                },
                "plain" => match value.split_once('=').and_then(|(path, bits)| Some((path.to_string(), u32::from_str_radix(bits, 8).ok()?))) {
                    Some(place) => sw.plain.push(place),
                    None => std::process::exit(2),
                },
                _ => std::process::exit(2),
            }
        }
        // held for as long as the process is there
        let _held = sw.hold.as_ref().map(|path| {
            let mut options = fs::OpenOptions::new();
            options.write(true).create(true).truncate(true);
            #[cfg(windows)]
            {
                use std::os::windows::fs::OpenOptionsExt;
                options.share_mode(0);
            }
            let mut file = options.open(path).expect("the file to hold");
            let _ = write!(file, "{}", std::process::id());
            let _ = file.flush();
            file
        });
        if let Some(say) = &sw.say {
            eprintln!("{say}");
        }
        if sw.refuse {
            std::process::exit(255);
        }
        if sw.silent {
            // not for ever: a test that fails leaves nothing behind for long
            std::thread::sleep(Duration::from_secs(120));
            return;
        }
        serve(&sw);
        if sw.deaf {
            std::thread::sleep(Duration::from_secs(120));
        }
    }

    fn serve(sw: &Switches) {
        let (stdin, stdout) = (std::io::stdin(), std::io::stdout());
        let (mut input, mut output) = (stdin.lock(), stdout.lock());
        let mut handles: HashMap<u32, Open> = HashMap::new();
        let below = |path: &str| parts(path.as_bytes()).iter().fold(sw.root.clone(), |at, part| at.join(part));
        let mut kept = Kept {
            modes: Modes::new(),
            links: sw.links.iter().map(|(path, text)| (below(path), text.clone())).collect(),
            made_up: !sw.links.is_empty(),
            files: sw.files.iter().map(|path| below(path)).collect(),
            saves: sw.saves.iter().map(|(path, text)| (below(path), text.clone())).collect(),
            swap: sw.swap.as_ref().map(|(path, other)| (below(path), below(other))),
        };
        let mut next = 0u32;
        let mut broke = false;
        loop {
            let mut head = [0u8; 4];
            if input.read_exact(&mut head).is_err() {
                return;
            }
            let mut packet = vec![0u8; u32::from_be_bytes(head) as usize];
            if packet.is_empty() || input.read_exact(&mut packet).is_err() {
                return;
            }
            let kind = packet[0];
            let mut f = Fields(&packet[1..]);
            if kind == 1 {
                let mut body = Vec::new();
                put32(&mut body, 3);
                if sw.posix {
                    put(&mut body, b"posix-rename@openssh.com");
                    put(&mut body, b"1");
                }
                send(&mut output, 2, &body);
                continue;
            }
            let id = f.u32();
            // the two ways to break the protocol, once, at the first look
            if matches!(kind, 7 | 17) && !broke && (sw.big || sw.unknown) {
                broke = true;
                if sw.big {
                    let _ = output.write_all(&[0x7f, 0xff, 0xff, 0xff, 101, 0, 0, 0, 0]).and_then(|()| output.flush());
                } else {
                    let mut body = Vec::new();
                    put32(&mut body, id.wrapping_add(1000));
                    put32(&mut body, OK);
                    put(&mut body, b"");
                    put(&mut body, b"");
                    send(&mut output, 101, &body);
                }
                continue;
            }
            // (the others are answered)
            if let (5, Some(stuck)) = (kind, &sw.stuck) {
                let handle = Fields(&packet[5..]).string().iter().fold(0u32, |v, b| (v << 8) | u32::from(*b));
                if matches!(handles.get(&handle), Some(Open::File(_, path)) if *path == below(stuck)) {
                    continue;
                }
            }
            let answer = answer(sw, kind, &mut f, &mut handles, &mut kept, &mut next);
            let mut body = Vec::new();
            put32(&mut body, id);
            let kind = match answer {
                Answer::Status(code) => {
                    put32(&mut body, code);
                    put(&mut body, if code == OK { b"" } else { b"the stand-in says no" });
                    put(&mut body, b"");
                    101
                }
                Answer::Handle(handle) => {
                    put(&mut body, &handle.to_be_bytes());
                    102
                }
                Answer::Data(data) => {
                    put(&mut body, &data);
                    103
                }
                Answer::Names(names) => {
                    put32(&mut body, names.len() as u32);
                    for (name, attrs) in names {
                        put(&mut body, &name);
                        put(&mut body, b"-rw-r--r-- 1 nobody nobody 0 Jan 1 00:00 x");
                        body.extend_from_slice(&attrs);
                    }
                    104
                }
                Answer::Attrs(attrs) => {
                    body.extend_from_slice(&attrs);
                    105
                }
            };
            send(&mut output, kind, &body);
        }
    }

    fn answer(sw: &Switches, kind: u8, f: &mut Fields<'_>, handles: &mut HashMap<u32, Open>, kept: &mut Kept, next: &mut u32) -> Answer {
        let Kept { modes, links, made_up: links_made_up, files, saves, swap } = kept;
        let local = |remote: &[u8]| parts(remote).iter().fold(sw.root.clone(), |path, part| path.join(part));
        let denied = |remote: &[u8]| parts(remote).last().is_some_and(|name| name.starts_with("denied"));
        let mut open = |handles: &mut HashMap<u32, Open>, what: Open| {
            *next += 1;
            handles.insert(*next, what);
            Answer::Handle(*next)
        };
        let handle_of = |f: &mut Fields<'_>| f.string().iter().fold(0u32, |v, b| (v << 8) | u32::from(*b));
        match kind {
            // SSH_FXP_OPEN
            3 => {
                let remote = f.string();
                let flags = f.u32();
                let wanted = f.attrs();
                let path = local(remote);
                let folder = path.parent().map_or_else(String::new, |folder| folder_mode(folder, modes));
                eprintln!("open {} flags {flags:#x} in {folder}", String::from_utf8_lossy(remote));
                if denied(remote) {
                    return Answer::Status(PERMISSION_DENIED);
                }
                let mut options = fs::OpenOptions::new();
                options.read(flags & 1 != 0).write(flags & 2 != 0).create(flags & 8 != 0).truncate(flags & 0x10 != 0).create_new(flags & 0x20 != 0);
                if flags & 0x20 != 0 {
                    swap_for(swap, &path);
                }
                match options.open(&path) {
                    Ok(file) => {
                        if flags & 2 == 0 {
                            swap_for(swap, &path);
                        }
                        if let (Some(mode), true) = (wanted.2, flags & 8 != 0) {
                            let _ = set_mode(&path, mode, modes);
                        }
                        open(handles, Open::File(file, path))
                    }
                    Err(e) => Answer::Status(status_of(&e)),
                }
            }
            // SSH_FXP_CLOSE
            4 => match handles.remove(&handle_of(f)) {
                Some(_) => Answer::Status(OK),
                None => Answer::Status(FAILURE),
            },
            // SSH_FXP_READ
            5 => {
                let Some(Open::File(file, path)) = handles.get_mut(&handle_of(f)) else { return Answer::Status(FAILURE) };
                let (offset, len) = (f.u64(), f.u32() as usize);
                if sw.die.is_some_and(|die| offset >= die) {
                    eprintln!("the stand-in dies");
                    std::process::exit(3);
                }
                let of_etc = path.parent() == Some(&local(b"/etc"));
                if of_etc {
                    eprintln!("read /etc/{}", path.file_name().unwrap_or_default().to_string_lossy());
                }
                let mut data = vec![0u8; if sw.short { len.min(1000) } else { len }];
                if of_etc && sw.endless.as_ref().is_some_and(|endless| local(endless.as_bytes()) == *path) {
                    let line = b"tree:x:77:1:\n";
                    data.iter_mut().enumerate().for_each(|(i, b)| *b = line[(offset as usize + i) % line.len()]);
                    return Answer::Data(data);
                }
                let mut got = 0;
                if file.seek(SeekFrom::Start(offset)).is_err() {
                    return Answer::Status(FAILURE);
                }
                while got < data.len() {
                    match file.read(&mut data[got..]) {
                        Ok(0) => break,
                        Ok(n) => got += n,
                        Err(e) => return Answer::Status(status_of(&e)),
                    }
                }
                data.truncate(got);
                if data.is_empty() {
                    if let Some(at) = saves.iter().position(|(saved, _)| saved == path) {
                        let _ = fs::write(&*path, saves.remove(at).1);
                    }
                    return Answer::Status(EOF);
                }
                Answer::Data(data)
            }
            // SSH_FXP_WRITE
            6 => {
                if sw.stall {
                    eprintln!("the stand-in stalls");
                    // not for ever: a test that fails leaves nothing behind for long
                    std::thread::sleep(Duration::from_secs(120));
                    std::process::exit(4);
                }
                let Some(Open::File(file, _)) = handles.get_mut(&handle_of(f)) else { return Answer::Status(FAILURE) };
                let offset = f.u64();
                let data = f.string();
                if sw.room.is_some_and(|room| offset + data.len() as u64 > room) {
                    return Answer::Status(FAILURE);
                }
                done(file.seek(SeekFrom::Start(offset)).and_then(|_| file.write_all(data)))
            }
            // SSH_FXP_LSTAT, SSH_FXP_STAT
            7 | 17 => {
                let remote = f.string();
                if remote.starts_with(b"/etc/") {
                    eprintln!("look {}", String::from_utf8_lossy(remote));
                }
                if sw.many > 0 && parts(remote) == ["many"] {
                    let mut out = made_up();
                    out[20..24].copy_from_slice(&0o040_755u32.to_be_bytes());
                    return Answer::Attrs(out);
                }
                let path = local(remote);
                if let Some(text) = links.get(&path) {
                    // (what such a link leads to is not there)
                    return if kind == 7 { Answer::Attrs(link_attrs(text)) } else { Answer::Status(NO_SUCH_FILE) };
                }
                if files.contains(&path) {
                    return Answer::Attrs(made_up());
                }
                match if kind == 7 { fs::symlink_metadata(&path) } else { fs::metadata(&path) } {
                    Ok(meta) => Answer::Attrs(attrs(&path, &meta, modes)),
                    Err(e) => Answer::Status(status_of(&e)),
                }
            }
            // SSH_FXP_FSTAT
            8 => match handles.get(&handle_of(f)) {
                Some(Open::File(file, path)) => match file.metadata() {
                    Ok(meta) => Answer::Attrs(attrs(path, &meta, modes)),
                    Err(e) => Answer::Status(status_of(&e)),
                },
                _ => Answer::Status(FAILURE),
            },
            // SSH_FXP_SETSTAT
            9 => {
                let path = local(f.string());
                let wanted = f.attrs();
                if sw.fixed && wanted.2.is_some() && path.is_dir() {
                    return Answer::Status(PERMISSION_DENIED);
                }
                done(set(&path, None, wanted, modes))
            }
            // SSH_FXP_FSETSTAT
            10 => match handles.get(&handle_of(f)) {
                Some(Open::File(file, path)) => {
                    let path = path.clone();
                    done(set(&path, Some(file), f.attrs(), modes))
                }
                _ => Answer::Status(FAILURE),
            },
            // SSH_FXP_OPENDIR
            11 => {
                let remote = f.string();
                if denied(remote) {
                    return Answer::Status(PERMISSION_DENIED);
                }
                let mut names: VecDeque<(Vec<u8>, Vec<u8>)> = VecDeque::new();
                for dots in [&b"."[..], b".."] {
                    let mut out = made_up();
                    out[20..24].copy_from_slice(&0o040_755u32.to_be_bytes());
                    names.push_back((dots.to_vec(), out));
                }
                if sw.many > 0 && parts(remote) == ["many"] {
                    names.push_back((b"a/b".to_vec(), made_up()));
                    names.extend((0..sw.many).map(|i| (format!("f{i:05}").into_bytes(), made_up())));
                    names.push_back((Vec::new(), made_up()));
                    return open(handles, Open::Dir(names));
                }
                let path = local(remote);
                let entries = match fs::read_dir(&path) {
                    Ok(entries) => entries,
                    Err(e) => return Answer::Status(status_of(&e)),
                };
                for entry in entries.flatten() {
                    if let Ok(meta) = fs::symlink_metadata(entry.path()) {
                        names.push_back((entry.file_name().to_string_lossy().into_owned().into_bytes(), attrs(&entry.path(), &meta, modes)));
                    }
                }
                let name_in = |at: &Path| at.parent().filter(|folder| *folder == path).and_then(|_| at.file_name()).map(|name| name.to_string_lossy().into_owned().into_bytes());
                names.extend(links.iter().filter_map(|(at, text)| Some((name_in(at)?, link_attrs(text)))));
                names.extend(files.iter().filter_map(|at| Some((name_in(at)?, made_up()))));
                open(handles, Open::Dir(names))
            }
            // SSH_FXP_READDIR
            12 => match handles.get_mut(&handle_of(f)) {
                Some(Open::Dir(names)) if names.is_empty() => Answer::Status(EOF),
                Some(Open::Dir(names)) => {
                    let n = names.len().min(100);
                    Answer::Names(names.drain(..n).collect())
                }
                _ => Answer::Status(FAILURE),
            },
            // SSH_FXP_REMOVE
            13 => {
                let path = local(f.string());
                if links.remove(&path).is_some() {
                    return Answer::Status(OK);
                }
                let gone = match fs::symlink_metadata(&path) {
                    Ok(meta) if meta.is_dir() => Answer::Status(FAILURE),
                    _ => done(fs::remove_file(&path)),
                };
                swap_for(swap, &path);
                gone
            }
            // SSH_FXP_MKDIR
            14 => {
                let remote = f.string();
                let path = local(remote);
                let mode = f.attrs().2;
                eprintln!("mkdir {} mode {}", String::from_utf8_lossy(remote), mode.map_or_else(|| "none".to_string(), |mode| format!("{mode:o}")));
                let made = fs::create_dir(&path);
                // without a mode: what the place gives, the nearest one above
                let place = sw.plain.iter().map(|(at, bits)| (local(at.as_bytes()), *bits)).filter(|(at, _)| path != *at && path.starts_with(at)).max_by_key(|(at, _)| at.components().count());
                let mode = match mode {
                    Some(mode) if !sw.wide => Some(mode),
                    Some(_) => None,
                    None => place.map(|(_, bits)| bits),
                };
                if let (Ok(()), Some(mode)) = (&made, mode) {
                    let _ = set_mode(&path, mode, modes);
                }
                done(made)
            }
            // SSH_FXP_RMDIR
            15 => match sw.rmdir {
                Some(status) => Answer::Status(status),
                None => done(fs::remove_dir(local(f.string()))),
            },
            // SSH_FXP_REALPATH
            16 => {
                let path = format!("/{}", parts(f.string()).join("/"));
                Answer::Names(vec![(path.into_bytes(), made_up())])
            }
            // SSH_FXP_RENAME: an error when the new name is taken
            18 => {
                let (old, new) = (f.string(), f.string());
                eprintln!("rename {} {}", String::from_utf8_lossy(old), String::from_utf8_lossy(new));
                let (old, new) = (local(old), local(new));
                if fs::symlink_metadata(&new).is_ok() {
                    return Answer::Status(FAILURE);
                }
                moved(&old, &new, modes)
            }
            // SSH_FXP_READLINK
            19 => {
                let path = local(f.string());
                if let Some(text) = links.get(&path) {
                    return Answer::Names(vec![(text.clone().into_bytes(), made_up())]);
                }
                match fs::read_link(path) {
                    Ok(text) => Answer::Names(vec![(text.to_string_lossy().into_owned().into_bytes(), made_up())]),
                    Err(e) => Answer::Status(status_of(&e)),
                }
            }
            // SSH_FXP_SYMLINK
            20 => {
                let (first, second) = (f.string(), f.string());
                let (link, text) = if sw.posix { (second, first) } else { (first, second) };
                let (link, text) = (local(link), String::from_utf8_lossy(text).into_owned());
                swap_for(swap, &link);
                if !*links_made_up {
                    return link_at(&link, &text);
                }
                if links.contains_key(&link) || fs::symlink_metadata(&link).is_ok() {
                    return Answer::Status(FAILURE);
                }
                links.insert(link, text);
                Answer::Status(OK)
            }
            // SSH_FXP_EXTENDED
            200 => {
                let name = f.string();
                if !(sw.posix && name == b"posix-rename@openssh.com") {
                    return Answer::Status(OP_UNSUPPORTED);
                }
                let (old, new) = (f.string(), f.string());
                eprintln!("posix-rename {} {}", String::from_utf8_lossy(old), String::from_utf8_lossy(new));
                moved(&local(old), &local(new), modes)
            }
            _ => Answer::Status(OP_UNSUPPORTED),
        }
    }

    fn moved(old: &Path, new: &Path, modes: &mut Modes) -> Answer {
        let result = fs::rename(old, new);
        if result.is_ok() {
            if let Some(mode) = modes.remove(old) {
                modes.insert(new.to_path_buf(), mode);
            }
        }
        done(result)
    }

    #[cfg(unix)]
    fn link_at(link: &Path, text: &str) -> Answer {
        done(std::os::unix::fs::symlink(text, link))
    }

    #[cfg(not(unix))]
    fn link_at(_link: &Path, _text: &str) -> Answer {
        Answer::Status(OP_UNSUPPORTED)
    }
}

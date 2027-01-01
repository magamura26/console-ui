//! The SCP panels against programs that stand in for ssh, for the shell of
//! the host and for its scp.
//!
//! No test starts ssh or scp and none names a server. What the engine starts
//! here is this test program itself, with `--stand-in` as its first argument.
//! It then plays the shell of a host over one folder of the test
//! (`stand_in::shell`): it knows the lines of `scpshell.rs` by their shape and
//! does what they say, or misbehaves in the way a switch names. On Unix the
//! same tests run over every shell of `SHELLS` the system has, which reads
//! those lines for real; the `scp` it finds first is a small script of the
//! test that starts this program with `--scp`.
//!
//! The program has no test harness (`harness = false`), as `sftp.rs`.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use connav_core::events::Value;
use connav_core::jobs::{Kind, LogLine, Spec, State, Summary};
use connav_core::location::SCP;
use connav_core::ops::Options;
use connav_core::provider::{Attrs, Control, Provider, Target, WriteMode, WriteOptions};
#[cfg(unix)]
use connav_core::provider::{LinkKind, Rights, BROKEN, DIR, LINK};
use connav_core::sftp::{OpenOptions, Opened};
use connav_core::{Allowed, Engine, Error, Location, Text};

mod servers;

/// How long a test waits for something that must come.
const PATIENCE: Duration = Duration::from_secs(120);

fn main() {
    // (a path for the scp need not be UTF-8)
    let args: Vec<String> = std::env::args_os().skip(1).map(|a| a.to_string_lossy().into_owned()).collect();
    match args.first().map(String::as_str) {
        Some("--stand-in") => return stand_in::shell(&args[1..]),
        Some("--scp") => return stand_in::scp(&args[1..]),
        _ => {}
    }
    let wanted: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
    let tests: &[(&str, fn())] = &[
        ("a_session_opens_and_closes", a_session_opens_and_closes),
        ("a_host_that_says_other_things", a_host_that_says_other_things),
        ("a_record_that_nobody_asked_for", a_record_that_nobody_asked_for),
        ("a_mark_in_the_bytes_of_a_file", a_mark_in_the_bytes_of_a_file),
        ("a_file_that_stands_still", a_file_that_stands_still),
        ("a_child_that_dies_in_a_copy", a_child_that_dies_in_a_copy),
        ("an_upload_that_is_given_up", an_upload_that_is_given_up),
        ("a_cancel_while_the_part_file_is_made", a_cancel_while_the_part_file_is_made),
        ("a_cancel_at_the_end_of_an_upload", a_cancel_at_the_end_of_an_upload),
        ("a_cancel_before_the_first_byte", a_cancel_before_the_first_byte),
        ("a_host_that_reads_no_more", a_host_that_reads_no_more),
        ("a_host_that_never_stops", a_host_that_never_stops),
        ("a_private_copy_without_room", a_private_copy_without_room),
        ("a_host_without_tail_and_head", a_host_without_tail_and_head),
        ("stand_in_no_room_for_the_last_bytes", || no_room_for_the_last_bytes(None)),
        ("real_no_room_for_the_last_bytes", || shells().into_iter().for_each(|shell| no_room_for_the_last_bytes(Some(shell)))),
        ("stand_in_files", || files(&Stage::stand_in("files", &[]))),
        ("real_files", || real(files)),
        ("stand_in_syncs", || syncs(&Stage::stand_in("syncs", &[]))),
        ("real_syncs", || real(syncs)),
        ("real_syncs_of_links", || real(syncs_of_links)),
        ("stand_in_an_scp_that_ends_early", || an_scp_that_ends_early(None)),
        ("real_an_scp_that_ends_early", || shells().into_iter().for_each(|shell| an_scp_that_ends_early(Some(shell)))),
        ("stand_in_a_read_that_is_left", || a_read_that_is_left(&Stage::stand_in("left", &[]))),
        ("real_a_read_that_is_left", || real(a_read_that_is_left)),
        ("real_names", || real(odd_names)),
        ("real_facts", || real(facts)),
        ("real_a_part_name_that_is_taken", || real(a_part_name_that_is_taken)),
        ("names_by_the_commands_of_the_host", names_by_the_commands_of_the_host),
        ("names_from_a_shell_that_is_busy", names_from_a_shell_that_is_busy),
        ("real_names_of_owners", || real(names_of_owners)),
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
/// The test that runs found no shell of the system to run over.
static NOT_RUN: AtomicBool = AtomicBool::new(false);

fn at(text: &str) -> Location {
    Location::parse(&text.into()).expect("a location")
}

fn here(path: &Path) -> Location {
    Location::local(&Text::from_os(path.as_os_str())).expect("a local location")
}

/// An engine with one open session, and the folder the host shows.
struct Stage {
    engine: Engine,
    site: Text,
    root: PathBuf,
    /// The location text of that folder, without a `/` at its end.
    base: String,
    /// The program of the session holds this file while it runs.
    hold: PathBuf,
    /// A folder of the test that the host does not show.
    side: PathBuf,
}

impl Stage {
    fn stand_in(tag: &str, switches: &[&str]) -> Stage {
        Stage::open(tag, None, switches, PATIENCE).1.unwrap_or_else(|e| panic!("the stand-in opens: {e}")).0
    }

    /// `shell`: one of the system, over which the session runs. Also gives
    /// the file that says whether the program runs.
    fn open(tag: &str, shell: Option<&str>, switches: &[&str], timeout: Duration) -> (PathBuf, Result<(Stage, Opened), Error>) {
        let n = STAGES.fetch_add(1, Ordering::Relaxed);
        let top = std::env::temp_dir().join(format!("connav-scp-{}-{n}-{tag}", std::process::id()));
        fs::create_dir_all(&top).expect("a folder for the test");
        let top = fs::canonicalize(&top).expect("the folder of the test");
        let top = top.to_str().and_then(|s| s.strip_prefix(r"\\?\")).map(PathBuf::from).unwrap_or(top);
        let (root, side, hold) = (top.join("served"), top.join("side"), top.join("hold"));
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&side).unwrap();
        let program = std::env::current_exe().expect("the path of this program");
        let mut args: Vec<Text> = vec!["--stand-in".into(), format!("root={}", root.display()).into(), format!("hold={}", hold.display()).into()];
        args.extend(switches.iter().map(|s| Text::from(*s)));
        if let Some(shell) = shell {
            args.push(format!("shell={shell}").into());
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let bin = top.join("bin");
                fs::create_dir(&bin).unwrap();
                fs::write(bin.join("scp"), format!("#!/bin/sh\nexec '{}' --scp {} \"$@\"\n", program.display(), switches.join(" "))).unwrap();
                fs::set_permissions(bin.join("scp"), fs::Permissions::from_mode(0o755)).unwrap();
                args.push(format!("bin={}", bin.display()).into());
            }
        }
        let engine = Engine::new();
        let options = OpenOptions { scheme: SCP, start: None, timeout, ..OpenOptions::default() };
        let opened = engine.sftp.open(&"stand".into(), &Text::from_os(program.as_os_str()), &args, &options);
        let base = if shell.is_some() { format!("scp:stand{}", root.display()) } else { "scp:stand".to_string() };
        let stage = Stage { engine, site: "stand".into(), root, base, hold: hold.clone(), side };
        (hold, opened.map(|opened| (stage, opened)))
    }

    fn loc(&self, rel: &str) -> Location {
        at(&format!("{}/{rel}", self.base))
    }

    /// The provider and its path for `rel`.
    fn on(&self, rel: &str) -> (Arc<dyn Provider>, Text) {
        self.engine.shared().resolve(&self.loc(rel)).expect("a provider")
    }

    fn phase(&self) -> &'static str {
        self.engine.sftp.state(&self.site).expect("a session").phase
    }

    /// The session works: it says what is so.
    fn lives(&self) {
        assert_eq!(self.phase(), "connected");
        assert!(self.engine.stat(&self.loc(""), false, &Allowed::none()).unwrap().is_dir());
    }

    /// The session ended with an error that says this.
    fn ended(&self, with: &str, says: &str) {
        let state = self.engine.sftp.state(&self.site).unwrap();
        let e = state.error.expect("an error");
        assert_eq!((state.phase, code(&e).as_str()), ("closed", with), "{e}");
        assert!(e.detail.as_deref().unwrap_or("").contains(says), "{e}");
        assert_eq!(code(&self.engine.stat(&self.loc(""), false, &Allowed::none()).unwrap_err()), "not-connected");
        assert!(gone(&self.hold), "the program is still there");
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        self.engine.sftp.close(&self.site);
        // (it holds a file in the folder)
        gone(&self.hold);
        if let Some(top) = self.root.parent() {
            let _ = fs::remove_dir_all(top);
        }
    }
}

/// The shells a test runs over. The host is asked for `sh`, which is any of
/// them, and `bash` is another one by that name.
const SHELLS: [&str; 5] = ["/bin/sh", "/bin/dash", "/bin/bash", "/bin/ksh", "/bin/zsh"];

/// Those the system has.
fn shells() -> Vec<&'static str> {
    let found: Vec<&str> = SHELLS.into_iter().filter(|shell| cfg!(unix) && Path::new(shell).is_file()).collect();
    if found.is_empty() {
        NOT_RUN.store(true, Ordering::Relaxed);
    }
    found
}

/// Runs `test` over each shell of the system.
fn real(test: fn(&Stage)) {
    for shell in shells() {
        println!("  over {shell}");
        let (_, opened) = Stage::open("real", Some(shell), &[], PATIENCE);
        let (stage, opened) = opened.unwrap_or_else(|e| panic!("the shell opens: {e}"));
        assert_eq!(opened.home.to_string_lossy(), stage.base);
        test(&stage);
        // and the shell goes with its session
        assert!(runs(&stage.hold));
        assert!(stage.engine.sftp.close(&stage.site));
        assert!(gone(&stage.hold), "the shell is still there");
    }
}

/// Does the program that holds `hold` still run (`sftp.rs`)?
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

fn word(s: &str) -> Value {
    Value::Text(s.into())
}

/// Runs a job to its end. A question fails the test.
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

/// The ends of a job: the codes of its log, with the names.
fn lines(done: &(Summary, Vec<LogLine>)) -> Vec<String> {
    done.1.iter().map(|l| format!("{} {} {:?}", l.code, l.path.to_string_lossy(), l.detail)).collect()
}

fn fine(done: &(Summary, Vec<LogLine>)) {
    assert_eq!((done.0.state, done.0.counters.errors, done.0.counters.skipped), (State::Done, 0, 0), "{:?} {:?}", lines(done), done.0.error);
}

fn on_disk(folder: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(folder).expect("the folder").map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    names
}

/// The entries of a folder of the host, in the order of the names: name,
/// flags, and the size where there are facts.
fn listed(stage: &Stage, rel: &str) -> Vec<(String, u32, Option<u64>)> {
    let (provider, path) = stage.on(rel);
    let mut out = Vec::new();
    let sink = &mut |entry: connav_core::provider::Entry| {
        out.push((entry.name.to_string_lossy(), entry.flags, entry.stat.and_then(|s| s.size)));
        Ok(())
    };
    provider.list(&path, &Control::new(), sink).expect("a listing");
    out.sort();
    out
}

fn all_of(mut reader: Box<dyn connav_core::provider::Reader>, step: usize) -> Result<Vec<u8>, Error> {
    let mut all = Vec::new();
    let mut buf = vec![0u8; step];
    loop {
        match reader.read_at(all.len() as u64, &mut buf)? {
            0 => return Ok(all),
            n => all.extend_from_slice(&buf[..n]),
        }
    }
}

fn read(stage: &Stage, rel: &str) -> Result<Vec<u8>, Error> {
    let (provider, path) = stage.on(rel);
    all_of(provider.open_read(&path, &Control::new())?, 100_000)
}

/// Bytes that do not repeat by the size of a request.
fn bytes(n: usize) -> Vec<u8> {
    (0..n).map(|i| (i * 7 + i / 251) as u8).collect()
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
    // (the stand-in makes no links)
    NOT_RUN.store(true, Ordering::Relaxed);
}

// ---------------------------------------------------------------------------
// the start and what breaks
// ---------------------------------------------------------------------------

fn a_session_opens_and_closes() {
    let (_, opened) = Stage::open("open", None, &["banner"], PATIENCE);
    // (words before the first mark are passed over)
    let (stage, opened) = opened.unwrap_or_else(|e| panic!("it opens: {e}"));
    assert_eq!((opened.version, opened.home.to_string_lossy().as_str()), (0, "scp:stand/"));
    assert!(opened.extensions.contains(&("times".into(), "seconds".into())), "{:?}", opened.extensions);
    stage.lives();
    assert_eq!(code(&stage.engine.stat(&stage.loc("nothing"), false, &Allowed::none()).unwrap_err()), "not-found");
    // the locations of the site are those of this kind of session
    assert_eq!(code(&stage.engine.stat(&at("sftp:stand/"), false, &Allowed::none()).unwrap_err()), "not-connected");
    assert!(runs(&stage.hold));
    assert!(stage.engine.sftp.close(&stage.site));
    assert!(gone(&stage.hold), "the program is still there");
    assert_eq!(code(&stage.engine.stat(&stage.loc(""), false, &Allowed::none()).unwrap_err()), "not-connected");
}

fn a_host_that_says_other_things() {
    let short = Duration::from_secs(2);
    for (switch, with, says, limit) in [
        ("echo", "protocol", "an echo, a prompt", PATIENCE),
        ("prompt", "protocol", "an echo, a prompt", PATIENCE),
        ("noscp", "unsupported", "no scp program", PATIENCE),
        ("mute", "timed-out", "This is no shell", short),
        ("quits", "not-connected", "This is no shell", PATIENCE),
    ] {
        let (hold, opened) = Stage::open("start", None, &[switch], limit);
        let e = opened.err().unwrap_or_else(|| panic!("{switch}: it opens"));
        assert_eq!(code(&e), with, "{switch}: {e}");
        assert!(e.detail.as_deref().unwrap_or("").contains(says), "{switch}: {e}");
        assert!(gone(&hold), "{switch}: the program is still there");
    }
}

/// The forms by which a host made old clients write what and where it liked
/// (CVE-2019-6111 and its kind), and sizes that are none.
fn a_record_that_nobody_asked_for() {
    for (switch, says) in [
        ("name=other.txt", "the host sends the file other.txt"),
        ("name=../a.txt", "the host sends the file ../a.txt"),
        ("name=/a.txt", "the host sends the file /a.txt"),
        ("name=..", "the host sends the file .."),
        ("name=", "the host sends the file"),
        ("record=D0755_0_a.txt", "a folder where a file was asked for"),
        ("record=E", "a folder where a file was asked for"),
        ("record=T1_0_1_0", "times nobody asked for"),
        ("record=C0644_-1_a.txt", "a record without a size"),
        ("record=C644_1_a.txt", "a record of another form"),
        ("record=hello", "where a record was due"),
        ("more", "more than the size"),
    ] {
        let stage = Stage::stand_in("record", &[switch]);
        fs::write(stage.root.join("a.txt"), b"twelve bytes").unwrap();
        let done = job(&stage.engine, Kind::Copy, &[stage.loc("a.txt")], Some(&here(&stage.side)), &[("errors", word("skip"))]);
        assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["protocol"], "{switch}: {:?}", lines(&done));
        assert_eq!(on_disk(&stage.side), Vec::<String>::new(), "{switch}");
        stage.ended("protocol", says);
    }
    // another size than the one of the look, and an error in the end: the
    // file is not taken, the session goes on
    for (switch, with) in [("size=5", "changed"), ("badend", "io")] {
        let stage = Stage::stand_in("size", &[switch]);
        fs::write(stage.root.join("a.txt"), b"twelve bytes").unwrap();
        let done = job(&stage.engine, Kind::Copy, &[stage.loc("a.txt")], Some(&here(&stage.side)), &[("errors", word("skip"))]);
        assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), [with], "{switch}: {:?}", lines(&done));
        assert_eq!(on_disk(&stage.side), Vec::<String>::new(), "{switch}");
        stage.lives();
    }
}

fn a_mark_in_the_bytes_of_a_file() {
    let stage = Stage::stand_in("marks", &["marks"]);
    fs::write(stage.root.join("a.bin"), vec![0u8; 200_000]).unwrap();
    // the stand-in fills the file with the frames of its last command
    let got = read(&stage, "a.bin").unwrap();
    assert_eq!(got.len(), 200_000);
    let frames = got.windows(4).filter(|w| w == b" 0\n\n").count();
    assert!(frames > 1000 && got.starts_with(b"\n") && !got.contains(&0), "{frames}");
    stage.lives();
}

/// Nothing comes for so long that the shell is asked for its scp, and the
/// answer comes after the file did.
fn a_file_that_stands_still() {
    let limit = Duration::from_secs(4);
    let stage = Stage::open("still", None, &["still=10"], limit).1.unwrap_or_else(|e| panic!("it opens: {e}")).0;
    let data = bytes(50_000);
    fs::write(stage.root.join("a.bin"), &data).unwrap();
    assert!(read(&stage, "a.bin").unwrap() == data);
    stage.lives();
}

fn a_child_that_dies_in_a_copy() {
    // the host sends
    let stage = Stage::stand_in("dies", &["exit=300000"]);
    fs::write(stage.root.join("long.bin"), bytes(3_000_000)).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[stage.loc("long.bin")], Some(&here(&stage.side)), &[("errors", word("skip"))]);
    assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["not-connected"], "{:?}", lines(&done));
    assert!(!stage.side.join("long.bin").exists());
    stage.ended("not-connected", "the program ended");
    // the host takes: what it has stays in the part file, and the name is
    // not given
    let stage = Stage::stand_in("dies", &["exit=300000"]);
    fs::write(stage.side.join("long.bin"), bytes(3_000_000)).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[here(&stage.side.join("long.bin"))], Some(&stage.loc("")), &[("errors", word("skip"))]);
    assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["not-connected"], "{:?}", lines(&done));
    stage.ended("not-connected", "the program ended");
    let left = on_disk(&stage.root);
    assert!(left.len() == 1 && is_part(&left[0], "long.bin"), "{left:?}");
    assert_eq!(fs::metadata(stage.root.join(&left[0])).unwrap().len(), 300_000);
    // the next try is not held up by it, and the search for what jobs left
    // finds it on a site as it does here
    let stage = Stage::stand_in("again", &[]);
    fs::write(stage.root.join(&left[0]), b"half").unwrap();
    fs::write(stage.side.join("long.bin"), bytes(3000)).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&stage.side.join("long.bin"))], Some(&stage.loc("")), &[]));
    assert_eq!(on_disk(&stage.root), ["long.bin".to_string(), left[0].clone()]);
    for (folder, base) in [(stage.loc(""), stage.loc(&left[0])), (here(&stage.root), here(&stage.root.join(&left[0])))] {
        let spec = Spec::new(Kind::Parts, vec![folder], None, Options::default());
        let id = stage.engine.jobs.submit(spec).unwrap();
        let began = Instant::now();
        while !stage.engine.jobs.get(id).unwrap().state.ended() {
            let _ = stage.engine.poll();
            assert!(began.elapsed() < PATIENCE, "the search does not end");
            std::thread::sleep(Duration::from_millis(2));
        }
        let found = stage.engine.jobs.results(id, 0, 10).unwrap();
        assert_eq!(found.iter().map(|row| (&row[0], &row[1], &row[3])).collect::<Vec<_>>(), [(&Value::Text(base.to_text()), &Value::Int(4), &word("part"))]);
    }
}

/// Is `file` the name of a part file for `name`: `<name>~<16 hex>.connav-part`?
fn is_part(file: &str, name: &str) -> bool {
    let random = file.strip_prefix(name).and_then(|rest| rest.strip_prefix('~')).and_then(|rest| rest.strip_suffix(".connav-part"));
    random.is_some_and(|hex| hex.len() == 16 && hex.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
}

fn an_upload_that_is_given_up() {
    let stage = Stage::stand_in("given-up", &[]);
    let begin = |name: &str, size: u64| {
        let (provider, path) = stage.on(name);
        let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(size), ..WriteOptions::default() };
        let mut writer = provider.open_write(&path, &options, &Control::new()).expect("a writer");
        writer.write(&bytes(100_000)).expect("the first bytes");
        writer
    };
    // little is missing: it is filled up, and the session goes on
    begin("small.bin", 1_000_000).abort();
    assert_eq!(on_disk(&stage.root), Vec::<String>::new());
    stage.lives();
    // more bytes, and fewer, than were announced
    let mut writer = begin("more.bin", 100_001);
    assert_eq!(code(&writer.write(b"12").unwrap_err()), "changed");
    writer.abort();
    assert_eq!(code(&begin("fewer.bin", 100_001).commit(&Attrs::default()).unwrap_err()), "changed");
    assert_eq!(on_disk(&stage.root), Vec::<String>::new());
    stage.lives();
    // the thread that sends a file cannot ask the site something else
    let writer = begin("busy.bin", 200_000);
    assert_eq!(code(&stage.engine.stat(&stage.loc(""), false, &Allowed::none()).unwrap_err()), "busy");
    writer.abort();
    // two at once for one name, of which neither knows the other (the first
    // is collected here, since its size is not told): one gets the name
    let (provider, path) = stage.on("twice.bin");
    let mut first = provider.open_write(&path, &WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() }, &Control::new()).unwrap();
    first.write(b"first").unwrap();
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(6), ..WriteOptions::default() };
    let mut second = provider.open_write(&path, &options, &Control::new()).unwrap();
    let parts = on_disk(&stage.root);
    assert!(parts.len() == 2 && parts.iter().all(|part| is_part(part, "twice.bin")), "{parts:?}");
    second.write(b"second").unwrap();
    second.commit(&Attrs::default()).unwrap();
    assert_eq!(code(&first.commit(&Attrs::default()).unwrap_err()), "exists");
    assert_eq!(on_disk(&stage.root), ["twice.bin"]);
    assert_eq!(fs::read(stage.root.join("twice.bin")).unwrap(), b"second");
    // much is missing: the session ends
    begin("large.bin", 1 << 30).abort();
    stage.ended("not-connected", "cannot stop there");
}

/// The caller goes while the host makes the part file: it does not stay.
fn a_cancel_while_the_part_file_is_made() {
    let stage = Stage::stand_in("making", &["making=2"]);
    let ctl = Control::new();
    let (provider, path) = stage.on("a.bin");
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(1000), ..WriteOptions::default() };
    let later = cancel_later(&ctl, Duration::from_millis(700));
    assert_eq!(code(&provider.open_write(&path, &options, &ctl).err().unwrap()), "cancelled");
    later.join().unwrap();
    answers(&stage);
    assert_eq!(on_disk(&stage.root), Vec::<String>::new());
}

/// Cancels `ctl` after a while.
fn cancel_later(ctl: &Control, after: Duration) -> std::thread::JoinHandle<()> {
    let ctl = ctl.clone();
    std::thread::spawn(move || {
        std::thread::sleep(after);
        ctl.cancel();
    })
}

/// The site answers in time: no line of it was lost or read as another.
fn answers(stage: &Stage) {
    let (provider, path) = stage.on("");
    assert!(provider.stat(&path, false, &Control::with_timeout(PATIENCE)).unwrap().is_dir());
    assert_eq!(stage.phase(), "connected");
}

/// The end of the file was sent and the scp of the host is slow to say that
/// it has it. What is sent once more would be read as commands, and the
/// stand-in ends at a line it does not know.
fn a_cancel_at_the_end_of_an_upload() {
    let stage = Stage::stand_in("late", &["late=2"]);
    let ctl = Control::new();
    let (provider, path) = stage.on("a.bin");
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(1000), ..WriteOptions::default() };
    let mut writer = provider.open_write(&path, &options, &ctl).unwrap();
    writer.write(&bytes(1000)).unwrap();
    let later = cancel_later(&ctl, Duration::from_millis(700));
    assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), "cancelled");
    later.join().unwrap();
    answers(&stage);
    assert_eq!(on_disk(&stage.root), Vec::<String>::new());
}

/// The shell takes all that is there into its own buffer when it reads a
/// line, and gives none of it to the programs it runs.
fn a_cancel_before_the_first_byte() {
    let stage = Stage::stand_in("ahead", &["ahead=1000"]);
    fs::write(stage.root.join("a.bin"), bytes(50_000)).unwrap();
    let ctl = Control::new();
    let (provider, path) = stage.on("a.bin");
    let mut reader = provider.open_read(&path, &ctl).unwrap();
    let later = cancel_later(&ctl, Duration::from_millis(200));
    assert_eq!(code(&reader.read_at(0, &mut [0; 100]).unwrap_err()), "cancelled");
    later.join().unwrap();
    drop(reader);
    answers(&stage);
    let ctl = Control::new();
    let (_, path) = stage.on("b.bin");
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(1000), ..WriteOptions::default() };
    let mut writer = provider.open_write(&path, &options, &ctl).unwrap();
    let later = cancel_later(&ctl, Duration::from_millis(200));
    assert_eq!(code(&writer.write(&bytes(1000)).unwrap_err()), "cancelled");
    later.join().unwrap();
    writer.abort();
    answers(&stage);
    assert_eq!(on_disk(&stage.root), ["a.bin"]);
    // a host that says nothing at all: the session ends
    let stage = Stage::stand_in("silent", &["silent"]);
    fs::write(stage.root.join("a.bin"), bytes(50_000)).unwrap();
    let ctl = Control::new();
    let (provider, path) = stage.on("a.bin");
    let mut reader = provider.open_read(&path, &ctl).unwrap();
    let later = cancel_later(&ctl, Duration::from_millis(200));
    assert_eq!(code(&reader.read_at(0, &mut [0; 100]).unwrap_err()), "cancelled");
    later.join().unwrap();
    drop(reader);
    stage.ended("not-connected", "before the host had answered it");
}

/// An upload is given up and the zeros that fill it up go nowhere.
fn a_host_that_reads_no_more() {
    let stage = Stage::stand_in("deaf", &["deaf=10000"]);
    let (provider, path) = stage.on("a.bin");
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(5_000_000), ..WriteOptions::default() };
    let mut writer = provider.open_write(&path, &options, &Control::new()).unwrap();
    writer.write(&bytes(10_000)).unwrap();
    writer.abort();
    stage.ended("not-connected", "takes no more bytes");
}

/// A host that sends for ever, where scp has to answer and where a command
/// has to end: the caller gets what its control says.
fn a_host_that_never_stops() {
    let limit = Duration::from_secs(3);
    let stage = Stage::stand_in("zeros", &["zeros"]);
    let (provider, path) = stage.on("a.bin");
    let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(1000), ..WriteOptions::default() };
    let ctl = Control::new();
    let mut writer = provider.open_write(&path, &options, &ctl).unwrap();
    writer.write(&bytes(1000)).unwrap();
    let later = cancel_later(&ctl, limit);
    assert_eq!(code(&writer.commit(&Attrs::default()).unwrap_err()), "cancelled");
    later.join().unwrap();
    assert!(stage.engine.sftp.close(&stage.site));
    assert!(gone(&stage.hold), "the program is still there");
    let stage = Stage::stand_in("flood", &[]);
    let (provider, path) = stage.on("flood");
    assert_eq!(code(&provider.stat(&path, false, &Control::with_timeout(limit)).unwrap_err()), "timed-out");
    assert!(stage.engine.sftp.close(&stage.site));
    assert!(gone(&stage.hold), "the program is still there");
}

/// A file as large as no disk is, on a host where a viewer needs all of it.
fn a_private_copy_without_room() {
    let stage = Stage::stand_in("room", &["noparts", "claims=1152921504606846976", "size=1152921504606846976"]);
    fs::write(stage.root.join("a.bin"), b"twelve bytes").unwrap();
    let (provider, path) = stage.on("a.bin");
    let ctl = Control::new();
    let mut view = provider.open_view(&path, &ctl).unwrap();
    let e = view.read_at(0, &mut [0; 10]).unwrap_err();
    assert_eq!(code(&e), "no-space", "{e}");
    assert!(e.detail.as_deref().unwrap().contains("needs 1152921504606846976 bytes"), "{e}");
    answers(&stage);
    // and one that is on its way when the same thread needs the site
    let mut reader = provider.open_read(&path, &ctl).unwrap();
    assert_eq!(reader.read_at(0, &mut [0; 5]).unwrap(), 5);
    assert_eq!(code(&provider.stat(&path, false, &ctl).unwrap_err()), "no-space");
    drop(reader);
    answers(&stage);
}

/// The scp of the host ends in the middle and its shell lives on.
fn an_scp_that_ends_early(shell: Option<&str>) {
    // (so long nothing comes before the shell is asked)
    let limit = Duration::from_secs(5);
    let stage = Stage::open("early", shell, &["ends=70000"], limit).1.unwrap_or_else(|e| panic!("it opens: {e}")).0;
    let data = bytes(400_000);
    fs::write(stage.root.join("a.bin"), &data).unwrap();
    let e = read(&stage, "a.bin").unwrap_err();
    assert_eq!(code(&e), "io", "{e}");
    assert!(e.detail.as_deref().unwrap_or("").contains("ended before the file did"), "{e}");
    stage.lives();
    // the bytes that come after it are no commands
    let mut data = data;
    let trap = format!("\n: > {}/trap\n", stage.root.display());
    for at in (80_000..390_000).step_by(1000) {
        data[at..at + trap.len()].copy_from_slice(trap.as_bytes());
    }
    fs::write(stage.side.join("b.bin"), &data).unwrap();
    let done = job(&stage.engine, Kind::Copy, &[here(&stage.side.join("b.bin"))], Some(&stage.loc("")), &[("errors", word("skip"))]);
    assert_eq!(done.1.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["io"], "{:?}", lines(&done));
    stage.lives();
    assert_eq!(on_disk(&stage.root), ["a.bin"]);
}

/// The scp of the host cannot write the last bytes: the folder whose place the file
/// was to take stays.
fn no_room_for_the_last_bytes(shell: Option<&str>) {
    let stage = Stage::open("room", shell, &["room=20"], PATIENCE).1.unwrap_or_else(|e| panic!("it opens: {e}")).0;
    let bag = stage.root.join("bag");
    fs::create_dir_all(bag.join("x")).unwrap();
    fs::write(bag.join("x/in"), "in the folder").unwrap();
    servers::a_folder_stays(&stage.engine, &stage.side, &stage.loc("bag"), "no-space", &|| servers::tree(&bag));
    stage.lives();
}

fn a_host_without_tail_and_head() {
    let stage = Stage::stand_in("no-parts", &["noparts"]);
    let data = bytes(700_000);
    fs::write(stage.root.join("a.bin"), &data).unwrap();
    let (provider, path) = stage.on("a.bin");
    let mut view = provider.open_view(&path, &Control::new()).unwrap();
    let mut buf = vec![0u8; 1000];
    // from the end, then from the front: it is a private copy
    assert_eq!((view.read_at(699_500, &mut buf).unwrap(), &buf[..500]), (500, &data[699_500..]));
    stage.lives();
    assert_eq!((view.read_at(3, &mut buf).unwrap(), &buf[..]), (1000, &data[3..1003]));
}

// ---------------------------------------------------------------------------
// what goes well
// ---------------------------------------------------------------------------

fn files(stage: &Stage) {
    let engine = &stage.engine;
    let sizes = [0usize, 1, 65_536, 700_001];
    // to the host and back, each looked at on the disk
    for n in sizes {
        fs::write(stage.side.join(format!("n {n}.bin")), bytes(n)).unwrap();
    }
    let sources: Vec<Location> = sizes.iter().map(|n| here(&stage.side.join(format!("n {n}.bin")))).collect();
    fine(&job(engine, Kind::Copy, &sources, Some(&stage.loc("")), &[]));
    let back = stage.side.join("back");
    fs::create_dir(&back).unwrap();
    let there: Vec<Location> = sizes.iter().map(|n| stage.loc(&format!("n {n}.bin"))).collect();
    fine(&job(engine, Kind::Copy, &there, Some(&here(&back)), &[]));
    for n in sizes {
        assert!(fs::read(stage.root.join(format!("n {n}.bin"))).unwrap() == bytes(n), "{n} there");
        assert!(fs::read(back.join(format!("n {n}.bin"))).unwrap() == bytes(n), "{n} back");
    }
    let mut want: Vec<(String, u32, Option<u64>)> = sizes.iter().map(|n| (format!("n {n}.bin"), 0, Some(*n as u64))).collect();
    want.sort();
    assert_eq!(listed(stage, ""), want);
    // a viewer: parts, one over the end, one after it
    let (provider, path) = stage.on("n 700001.bin");
    let data = bytes(700_001);
    let mut view = provider.open_view(&path, &Control::new()).unwrap();
    let mut buf = vec![0u8; 300_000];
    assert_eq!((view.size(), view.read_at(500_001, &mut buf).unwrap()), (Some(700_001), 200_000));
    assert!(buf[..200_000] == data[500_001..]);
    assert_eq!((view.read_at(7, &mut buf).unwrap(), view.read_at(700_001, &mut [0]).unwrap()), (300_000, 0));
    assert!(buf[..] == data[7..300_007]);
    assert_eq!(code(&provider.open_view(&stage.on("").1, &Control::new()).err().unwrap()), "is-a-directory");
    // from the site to itself, which needs the shell while a file comes; and
    // a tree of it, moved away
    fs::create_dir(stage.root.join("dir")).unwrap();
    fine(&job(engine, Kind::Copy, &there, Some(&stage.loc("dir")), &[]));
    assert!(fs::read(stage.root.join("dir").join("n 700001.bin")).unwrap() == data);
    fine(&job(engine, Kind::Move, &[stage.loc("dir")], Some(&here(&stage.side)), &[]));
    assert!(!stage.root.join("dir").exists() && fs::read(stage.side.join("dir").join("n 700001.bin")).unwrap() == data);
    // a tree to the host
    fine(&job(engine, Kind::Copy, &[here(&stage.side.join("dir"))], Some(&stage.loc("")), &[]));
    assert_eq!(on_disk(&stage.root.join("dir")).len(), sizes.len());
    // a writer that is not told the size
    let (provider, path) = stage.on("told.txt");
    let mut writer = provider.open_write(&path, &WriteOptions { mode: WriteMode::Create, ..WriteOptions::default() }, &Control::new()).unwrap();
    writer.write(b"one ").unwrap();
    writer.write(b"two").unwrap();
    writer.commit(&Attrs::default()).unwrap();
    assert_eq!(fs::read(stage.root.join("told.txt")).unwrap(), b"one two");
    replaces(stage);
    assert!(on_disk(&stage.root).iter().all(|name| !name.contains(".connav-")), "{:?}", on_disk(&stage.root));
}

/// What has a name keeps it, unless the caller says otherwise.
fn replaces(stage: &Stage) {
    let ctl = Control::new();
    fs::write(stage.root.join("old.txt"), b"old").unwrap();
    fs::write(stage.root.join("new.txt"), b"new").unwrap();
    fs::create_dir(stage.root.join("folder")).unwrap();
    let (provider, old) = stage.on("old.txt");
    let (new, folder, free) = (stage.on("new.txt").1, stage.on("folder").1, stage.on("free.txt").1);
    let kept = || fs::read(stage.root.join("old.txt")).unwrap();
    let e = provider.rename(&new, &old, false, &ctl).unwrap_err();
    assert_eq!((code(&e), e.path.as_ref()), ("exists".to_string(), Some(&old)));
    assert_eq!(code(&provider.rename(&new, &folder, false, &ctl).unwrap_err()), "exists");
    assert_eq!(code(&provider.rename(&new, &folder, true, &ctl).unwrap_err()), "unsupported");
    let create = WriteOptions { mode: WriteMode::Create, size_hint: Some(3), ..WriteOptions::default() };
    assert_eq!(code(&provider.open_write(&old, &create, &ctl).err().unwrap()), "exists");
    // the name is taken while the file is on its way
    let mut late = provider.open_write(&free, &create, &ctl).unwrap();
    late.write(b"mee").unwrap();
    fs::write(stage.root.join("free.txt"), b"somebody else").unwrap();
    assert_eq!(code(&late.commit(&Attrs::default()).unwrap_err()), "exists");
    assert_eq!(fs::read(stage.root.join("free.txt")).unwrap(), b"somebody else");
    // it is not what was looked at
    let seen = |rel: &str| Target::of(&provider.stat(&stage.on(rel).1, false, &ctl).unwrap().stat.unwrap(), None);
    let replace = |target| WriteOptions { mode: WriteMode::Replace, size_hint: Some(3), replaces: Some(target), ..WriteOptions::default() };
    assert_eq!(code(&provider.open_write(&old, &replace(seen("free.txt")), &ctl).err().unwrap()), "changed");
    assert_eq!(kept(), b"old");
    let mut writer = provider.open_write(&old, &replace(seen("old.txt")), &ctl).unwrap();
    writer.write(b"NEW").unwrap();
    writer.commit(&Attrs::default()).unwrap();
    assert_eq!(kept(), b"NEW");
    provider.rename(&new, &old, true, &ctl).unwrap();
    assert_eq!(kept(), b"new");
    // there is no adding to a file
    let append = WriteOptions { mode: WriteMode::Append, ..WriteOptions::default() };
    assert_eq!(code(&provider.open_write(&old, &append, &ctl).err().unwrap()), "unsupported");
    // folders
    assert_eq!(code(&provider.mkdir(&folder, &ctl).unwrap_err()), "exists");
    assert_eq!(provider.mkdir_private(&stage.on("closed").1, &ctl).unwrap().map(|e| code(&e)), None);
    provider.rmdir(&stage.on("closed").1, &ctl).unwrap();
    provider.rmdir(&folder, &ctl).unwrap();
    assert_eq!(code(&provider.rmdir(&folder, &ctl).unwrap_err()), "not-found");
    provider.remove(&stage.on("free.txt").1, &ctl).unwrap();
    assert_eq!(code(&provider.remove(&stage.on("free.txt").1, &ctl).unwrap_err()), "not-found");
}

/// A file that comes is left in the middle: its scp is ended, and what it
/// still sent is passed over.
fn a_read_that_is_left(stage: &Stage) {
    let data = bytes(20_000_000);
    fs::write(stage.root.join("long.bin"), &data).unwrap();
    let (provider, path) = stage.on("long.bin");
    let mut buf = vec![0u8; 1000];
    for _ in 0..3 {
        let mut reader = provider.open_read(&path, &Control::new()).unwrap();
        assert_eq!((reader.read_at(0, &mut buf).unwrap(), &buf[..]), (1000, &data[..1000]));
        // forward passes over bytes, back begins again
        assert_eq!((reader.read_at(100_000, &mut buf).unwrap(), &buf[..]), (1000, &data[100_000..101_000]));
        assert_eq!((reader.read_at(5, &mut buf).unwrap(), &buf[..]), (1000, &data[5..1005]));
        drop(reader);
        stage.lives();
    }
    // a caller who is cancelled gets that, and the next one an answer
    let ctl = Control::new();
    let mut reader = provider.open_read(&path, &ctl).unwrap();
    reader.read_at(0, &mut buf).unwrap();
    ctl.cancel();
    let mut large = vec![0u8; 19_000_000];
    assert_eq!(code(&reader.read_at(1000, &mut large).unwrap_err()), "cancelled");
    drop(reader);
    stage.lives();
}

/// Names the system lets a file have, over a shell that reads the lines.
#[cfg(unix)]
fn odd_names(stage: &Stage) {
    use std::os::unix::ffi::OsStrExt;
    let odd: [&[u8]; 14] = [
        b" lead", b"trail ", b"  ", b"-rf", b"--", b"*", b"[a]", b"it's \"$(id)\" `id` \\ !", b"a -> b", b"a;b&c|d#e~", b"\xffraw", b"t\tb", "\u{e1}rv\u{ed}z".as_bytes(), b"...",
    ];
    let bag = stage.root.join("bag");
    fs::create_dir(&bag).unwrap();
    for (i, name) in odd.iter().enumerate() {
        fs::write(bag.join(std::ffi::OsStr::from_bytes(name)), bytes(i + 1)).unwrap();
    }
    std::os::unix::fs::symlink("x -> y", bag.join("l -> m")).unwrap();
    let list = |rel: &str| {
        let (provider, path) = stage.on(rel);
        let mut out: Vec<(Vec<u8>, u32, Option<u64>)> = Vec::new();
        let sink = &mut |e: connav_core::provider::Entry| {
            out.push((e.name.to_bytes().unwrap(), e.flags, e.stat.and_then(|s| s.size)));
            Ok(())
        };
        provider.list(&path, &Control::new(), sink).unwrap();
        out
    };
    let entries = list("bag");
    assert_eq!(entries.len(), odd.len() + 1, "{entries:?}");
    for (i, name) in odd.iter().enumerate() {
        assert_eq!(entries.iter().find(|e| e.0 == *name).map(|e| e.2), Some(Some(i as u64 + 1)), "{:?}", String::from_utf8_lossy(name));
    }
    assert_eq!(entries.iter().find(|e| e.0 == b"l -> m").map(|e| e.1), Some(LINK | BROKEN));
    // all of them come and go, with their bytes
    let back = stage.side.join("back");
    fs::create_dir(&back).unwrap();
    fs::remove_file(bag.join("l -> m")).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("bag")], Some(&here(&back)), &[]));
    fs::create_dir(stage.root.join("again")).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[here(&back.join("bag"))], Some(&stage.loc("again")), &[]));
    for folder in [back.join("bag"), stage.root.join("again").join("bag")] {
        for (i, name) in odd.iter().enumerate() {
            let path = folder.join(std::ffi::OsStr::from_bytes(name));
            assert_eq!(fs::read(&path).ok(), Some(bytes(i + 1)), "{}", path.display());
        }
        assert_eq!(on_disk(&folder).len(), odd.len());
    }
    // a line end: shown, without facts, and no call takes it. Its second
    // line looks like the row of a file that is there
    let lines = stage.root.join("lines");
    fs::create_dir(&lines).unwrap();
    fs::write(lines.join("real"), b"real").unwrap();
    let forged = "x\n-rw-r--r-- 1 0 0 999 2026-12-30 02:20:38.000000000 +0000 real";
    for name in ["one\ntwo", "cr\r", forged] {
        fs::write(lines.join(name), b"?").unwrap();
    }
    let mut entries = list("lines");
    entries.sort();
    let facts: Vec<(String, Option<u64>)> = entries.iter().map(|e| (String::from_utf8_lossy(&e.0).into_owned(), e.2)).collect();
    // (two rows speak of `real`: neither is believed)
    assert_eq!(facts, [("cr\r".into(), None), ("one\ntwo".into(), None), ("real".into(), None), (forged.into(), None)]);
    let (provider, folder) = stage.on("lines");
    let one = provider.join(&folder, &"one\ntwo".into());
    let ctl = Control::new();
    assert_eq!(code(&provider.stat(&one, false, &ctl).unwrap_err()), "invalid-name");
    assert_eq!(code(&provider.remove(&one, &ctl).unwrap_err()), "invalid-name");
    assert_eq!(code(&provider.open_read(&one, &ctl).err().unwrap()), "invalid-name");
    assert_eq!(on_disk(&lines).len(), 4);
    // an empty folder has nothing in it
    fs::create_dir(stage.root.join("empty")).unwrap();
    assert_eq!(list("empty"), []);
}

#[cfg(not(unix))]
fn odd_names(_stage: &Stage) {
    NOT_RUN.store(true, Ordering::Relaxed);
}

/// Links, modes and times.
#[cfg(unix)]
fn facts(stage: &Stage) {
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    let ctl = Control::new();
    let mode = |rel: &str| fs::symlink_metadata(stage.root.join(rel)).unwrap().mode() & 0o7777;
    fs::write(stage.root.join("aim.txt"), b"aim").unwrap();
    fs::create_dir(stage.root.join("dir")).unwrap();
    let (provider, aim) = stage.on("aim.txt");
    for (name, text) in [("fine", "aim.txt"), ("to dir", "dir"), ("-dash", "-n"), ("line", "a\\nb -> c")] {
        provider.link(LinkKind::Symbolic, &text.into(), &stage.on(name).1, &ctl).unwrap();
        assert_eq!(provider.read_link(&stage.on(name).1, &ctl).unwrap().to_string_lossy(), text);
    }
    let flags = |name: &str| listed(stage, "").into_iter().find(|e| e.0 == name).map(|e| e.1);
    assert_eq!((flags("fine"), flags("to dir"), flags("-dash")), (Some(LINK), Some(LINK | DIR), Some(LINK | BROKEN)));
    assert_eq!(code(&provider.link(LinkKind::Symbolic, &"x".into(), &stage.on("fine").1, &ctl).unwrap_err()), "exists");
    assert_eq!(code(&provider.read_link(&aim, &ctl).unwrap_err()), "invalid-argument");
    // a link that leads nowhere has a name too
    assert_eq!(code(&provider.rename(&aim, &stage.on("-dash").1, false, &ctl).unwrap_err()), "exists");
    let bad = provider.stat(&stage.on("-dash").1, true, &ctl).unwrap_err();
    assert_eq!(code(&bad), "not-found");
    // modes and times, of what a link leads to
    let set = Attrs { mode: Some(0o640), mtime_ns: Some(1_700_000_001_000_000_000), ..Attrs::default() };
    provider.set_attrs(&stage.on("fine").1, &set, true, &ctl).unwrap();
    assert_eq!((mode("aim.txt"), fs::metadata(stage.root.join("aim.txt")).unwrap().mtime()), (0o640, 1_700_000_001));
    assert_eq!(code(&provider.set_attrs(&stage.on("fine").1, &set, false, &ctl).unwrap_err()), "unsupported");
    let stat = provider.stat(&aim, false, &ctl).unwrap().stat.unwrap();
    assert_eq!((stat.mode, stat.mtime_ns, stat.size), (Some(0o100640), Some(1_700_000_001_000_000_000), Some(3)));
    // a file that is replaced keeps its rights, and one through a link to a
    // folder leaves the folder alone
    let options = WriteOptions { mode: WriteMode::Replace, size_hint: Some(3), rights: Some(Rights::Keep), ..WriteOptions::default() };
    let mut writer = provider.open_write(&aim, &options, &ctl).unwrap();
    writer.write(b"new").unwrap();
    assert_eq!(writer.keep_rights().unwrap(), None);
    writer.commit(&Attrs::default()).unwrap();
    assert_eq!((fs::read(stage.root.join("aim.txt")).unwrap(), mode("aim.txt")), (b"new".to_vec(), 0o640));
    fs::write(stage.root.join("plain"), b"plain").unwrap();
    provider.rename(&stage.on("plain").1, &stage.on("to dir").1, true, &ctl).unwrap();
    assert_eq!((fs::read(stage.root.join("to dir")).unwrap(), on_disk(&stage.root.join("dir")).len()), (b"plain".to_vec(), 0));
    // a folder for its owner alone, a set-user-id bit that is not taken home
    provider.mkdir_private(&stage.on("closed").1, &ctl).unwrap();
    assert_eq!(mode("closed"), 0o700);
    fs::write(stage.root.join("tool"), b"x").unwrap();
    fs::set_permissions(stage.root.join("tool"), fs::Permissions::from_mode(0o6755)).unwrap();
    fine(&job(&stage.engine, Kind::Copy, &[stage.loc("tool")], Some(&here(&stage.side)), &[]));
    assert_eq!(fs::metadata(stage.side.join("tool")).unwrap().mode() & 0o7777, 0o755);
    // what the user may not do
    fs::set_permissions(stage.root.join("closed"), fs::Permissions::from_mode(0)).unwrap();
    let (_, closed) = stage.on("closed");
    let e = provider.list(&closed, &ctl, &mut |_| Ok(())).unwrap_err();
    fs::set_permissions(stage.root.join("closed"), fs::Permissions::from_mode(0o700)).unwrap();
    assert_eq!(code(&e), "permission", "{e}");
}

/// Something waits at the name a part file could have: a FIFO that somebody
/// reads, a link to one, a link to a device, a folder, a link to one. The part
/// file never has that name, and none of them gets a byte.
#[cfg(unix)]
fn a_part_name_that_is_taken(stage: &Stage) {
    use std::io::Read;
    use std::os::unix::fs::{symlink, FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt};
    let Some(mkfifo) = ["/usr/bin/mkfifo", "/bin/mkfifo"].into_iter().find(|p| Path::new(p).is_file()) else {
        NOT_RUN.store(true, Ordering::Relaxed);
        return;
    };
    let fifo = |name: &str| {
        let path = stage.root.join(name);
        assert!(std::process::Command::new(mkfifo).arg(&path).status().unwrap().success());
        // (both ends, so that nobody waits for the other)
        let end = fs::OpenOptions::new().read(true).write(true).custom_flags(libc::O_NONBLOCK).open(&path).unwrap();
        (path, end)
    };
    let (taken, mut one) = fifo("a.bin.connav-part");
    let (aim, mut two) = fifo("fifo");
    symlink(&aim, stage.root.join("b.bin.connav-part")).unwrap();
    symlink("/dev/null", stage.root.join("c.bin.connav-part")).unwrap();
    fs::create_dir(stage.root.join("folder")).unwrap();
    symlink("folder", stage.root.join("d.bin.connav-part")).unwrap();
    symlink("nowhere", stage.root.join("e.bin.connav-part")).unwrap();
    fs::create_dir(stage.root.join("f.bin.connav-part")).unwrap();
    let mut want = on_disk(&stage.root);
    let ctl = Control::with_timeout(PATIENCE);
    for name in ["a.bin", "b.bin", "c.bin", "d.bin", "e.bin", "f.bin", "free.bin"] {
        let (provider, path) = stage.on(name);
        let options = WriteOptions { mode: WriteMode::Create, size_hint: Some(1000), ..WriteOptions::default() };
        let mut writer = provider.open_write(&path, &options, &ctl).unwrap();
        writer.write(&bytes(1000)).unwrap();
        let parts: Vec<String> = on_disk(&stage.root).into_iter().filter(|file| !want.contains(file)).collect();
        assert!(parts.len() == 1 && is_part(&parts[0], name), "{name}: {parts:?}");
        let part = fs::symlink_metadata(stage.root.join(&parts[0])).unwrap();
        assert_eq!((part.is_file(), part.nlink(), part.permissions().mode() & 0o7777), (true, 1, 0o600));
        writer.commit(&Attrs::default()).unwrap();
        assert!(fs::read(stage.root.join(name)).unwrap() == bytes(1000), "{name}");
        want.push(name.to_string());
    }
    want.sort();
    assert_eq!(on_disk(&stage.root), want);
    assert_eq!(on_disk(&stage.root.join("folder")), Vec::<String>::new());
    assert_eq!(on_disk(&stage.root.join("f.bin.connav-part")), Vec::<String>::new());
    assert!(fs::symlink_metadata(&taken).unwrap().file_type().is_fifo());
    for end in [&mut one, &mut two] {
        assert_eq!(end.read(&mut [0; 10]).map_err(|e| e.kind()), Err(std::io::ErrorKind::WouldBlock), "the pipe got something");
    }
}

/// The commands and the files of the stand-in: no login is made for them.
fn names_by_the_commands_of_the_host() {
    let say = |stage: &Stage, file: &str, bytes: &[u8]| fs::write(stage.side.join(file), bytes).unwrap();
    let stage = || {
        let stage = Stage::stand_in("people", &["people"]);
        fs::write(stage.root.join("f"), "f").unwrap();
        stage
    };
    let whose = |stage: &Stage| servers::whose(&stage.engine, &stage.loc(""), "f");
    let numbers = ("1000".to_string(), "1000".to_string(), None);
    // the commands, once
    let one = stage();
    say(&one, "passwd", b"maple:x:1000:1::/:\n");
    say(&one, "group", b"wood:x:1000:\n");
    say(&one, "id", b"uid=7(oak) gid=1000(wood) groups=1000(wood)\n");
    listed(&one, "");
    assert_eq!(servers::asked(&one.side), Vec::<String>::new());
    for _ in 0..2 {
        assert_eq!(whose(&one), ("maple".into(), "wood".into(), Some(("group", 4))));
    }
    assert_eq!(servers::asked(&one.side), ["passwd", "group", "id"]);
    let listing = servers::listing(&one.engine, &one.loc(""));
    one.engine.sftp.close(&one.site);
    assert_eq!(servers::whose_now(&listing, "f"), numbers);
    // no command says anything: the files, and then numbers
    let two = stage();
    say(&two, "file-passwd", b"maple:x:1000:1::/:");
    assert_eq!(whose(&two), ("maple".into(), "1000".into(), None));
    assert_eq!(servers::asked(&two.side), ["passwd", "file-passwd", "group", "file-group", "id"]);
    // output without an end to speak of, and words that are none
    let three = stage();
    let line = b"\x1b]2;x\x07\xe2\x80\xaemaple\r:x:1000:1::/:\n";
    say(&three, "passwd", &line.repeat(3 * connav_core::people::FILE_MOST / line.len()));
    say(&three, "group", &vec![b'w'; 3 * connav_core::people::FILE_MOST]);
    say(&three, "id", b"\x1b[2Juid=0(root");
    assert_eq!(whose(&three), ("maple".into(), "1000".into(), None));
    three.lives();
    // root
    let four = stage();
    say(&four, "id", b"uid=0(root) gid=0(root) groups=0(root)\n");
    assert_eq!(whose(&four).2, Some(("root", 6)));
}

/// A file holds the shell for longer than the server has for the names: that was
/// no question, and there is one more when the shell is free, and no third.
fn names_from_a_shell_that_is_busy() {
    let one = {
        let (_, opened) = Stage::open("busy", None, &["people"], Duration::from_secs(4));
        let stage = opened.unwrap_or_else(|e| panic!("it opens: {e}")).0;
        fs::write(stage.root.join("f"), "f").unwrap();
        fs::write(stage.root.join("big"), bytes(8 << 20)).unwrap();
        fs::write(stage.side.join("passwd"), b"maple:x:1000:1::/:\n").unwrap();
        stage
    };
    let hold = |stage: &Stage| {
        let (provider, path) = stage.on("big");
        let mut reader = provider.open_read(&path, &Control::new()).unwrap();
        assert!(reader.read_at(0, &mut [0; 10]).unwrap() > 0);
        reader
    };
    let owner = |listing: &connav_core::listing::Listing| {
        let first = servers::whose_now(listing, "f").0;
        servers::settle(listing);
        (first, servers::whose_now(listing, "f").0)
    };
    let number = || "1000".to_string();
    let listing = servers::listing(&one.engine, &one.loc(""));
    let reader = hold(&one);
    assert_eq!(owner(&listing), (number(), number()));
    // still busy: nobody waits for it, however often a name is wanted
    for _ in 0..3 {
        assert_eq!(servers::whose_now(&listing, "f").0, number());
        assert!(!listing.busy());
    }
    assert_eq!(servers::asked(&one.side), Vec::<String>::new());
    drop(reader);
    one.lives();
    assert_eq!(owner(&listing).1, "maple");
    assert_eq!(servers::asked(&one.side)[0], "passwd");
    one.lives();
}

/// The three lines over a real shell. What they start are programs of the test:
/// nobody asks this system for its accounts.
#[cfg(unix)]
fn names_of_owners(stage: &Stage) {
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    let bin = stage.side.parent().unwrap().join("bin");
    let put = |name: &str, text: &str| {
        fs::write(bin.join(name), format!("#!/bin/sh\n{text}\n")).unwrap();
        fs::set_permissions(bin.join(name), fs::Permissions::from_mode(0o755)).unwrap();
    };
    fs::write(stage.root.join("f"), "f").unwrap();
    fs::set_permissions(stage.root.join("f"), fs::Permissions::from_mode(0o640)).unwrap();
    let own = fs::metadata(stage.root.join("f")).unwrap();
    // the names, in full, and a command that does not end: what it had said counts
    put("getent", &format!("if [ \"$1\" = group ]; then echo 'wood:x:{}:'; echo 'half:x:7'; exec sleep 60; fi; echo 'maple:x:{}:1::/:'; exec cat /dev/zero", own.gid(), own.uid()));
    put("id", &format!("echo 'uid={}(maple) gid=1(none)'; echo; exec cat", own.uid()));
    let whose = servers::whose(&stage.engine, &stage.loc(""), "f");
    assert_eq!(whose, ("maple".into(), "wood".into(), Some(("owner", 6))));
    stage.lives();
}

#[cfg(not(unix))]
fn names_of_owners(_stage: &Stage) {
    NOT_RUN.store(true, Ordering::Relaxed);
}

#[cfg(not(unix))]
fn a_part_name_that_is_taken(_stage: &Stage) {
    NOT_RUN.store(true, Ordering::Relaxed);
}

#[cfg(not(unix))]
fn facts(_stage: &Stage) {
    NOT_RUN.store(true, Ordering::Relaxed);
}

// ---------------------------------------------------------------------------
// the programs of the host
// ---------------------------------------------------------------------------

mod stand_in {
    use std::fs;
    use std::io::{BufRead, Read, Write};
    use std::path::{Path, PathBuf};

    fn switch<'a>(switches: &'a [String], name: &str) -> Option<&'a str> {
        switches.iter().find_map(|s| match s.split_once('=') {
            Some((key, value)) if key == name => Some(value),
            None if s == name => Some(""),
            _ => None,
        })
    }

    fn count(switches: &[String], name: &str) -> u64 {
        switch(switches, name).map_or(u64::MAX, |n| n.parse().expect("a number"))
    }

    /// `--scp <switches> -f|-t <path>`: the scp a real shell starts.
    pub fn scp(args: &[String]) {
        let at = args.iter().position(|a| a == "-f" || a == "-t").expect("-f or -t");
        // (the bytes of the path, which need not be UTF-8)
        let path = PathBuf::from(std::env::args_os().next_back().expect("a path"));
        assert_eq!(args.len(), at + 2, "one path");
        // no buffer: what stands behind the file is for the shell
        #[cfg(unix)]
        let mut input = fs::File::from(std::os::fd::AsFd::as_fd(&std::io::stdin()).try_clone_to_owned().unwrap());
        #[cfg(not(unix))]
        let mut input = std::io::stdin().lock();
        let mut out = std::io::stdout().lock();
        let code = if args[at] == "-f" { from(&path, &args[..at], "", &mut input, &mut out) } else { to(&path, &args[..at], &mut input, &mut out) };
        out.flush().unwrap();
        std::process::exit(code);
    }

    /// Until the client ends this program.
    fn asleep() -> ! {
        loop {
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
    }

    fn answer(input: &mut dyn Read) {
        let mut one = [1];
        input.read_exact(&mut one).expect("an answer");
        assert_eq!(one[0], 0, "the client says no");
    }

    /// `scp -f`, as `source` of `scp.c`. `mark`: the last one the shell saw.
    fn from(path: &Path, switches: &[String], mark: &str, input: &mut dyn Read, out: &mut dyn Write) -> i32 {
        answer(input);
        let Ok(mut data) = fs::read(path) else {
            out.write_all(format!("\x01scp: {}: No such file or directory\n", path.display()).as_bytes()).unwrap();
            return 1;
        };
        #[cfg(unix)]
        let name = std::os::unix::ffi::OsStrExt::as_bytes(path.file_name().unwrap()).to_vec();
        #[cfg(not(unix))]
        let name = path.file_name().unwrap().to_string_lossy().into_owned().into_bytes();
        let name = switch(switches, "name").map_or(name, |name| name.as_bytes().to_vec());
        let size = switch(switches, "size").map_or(data.len() as u64, |_| count(switches, "size"));
        let record = match switch(switches, "record") {
            Some(record) => record.replace('_', " ").into_bytes(),
            None => [format!("C0644 {size} ").as_bytes(), &name].concat(),
        };
        out.write_all(&[&record[..], b"\n"].concat()).unwrap();
        out.flush().unwrap();
        answer(input);
        if switch(switches, "marks").is_some() {
            let frame = format!("\n{mark} 0\n\n{mark}\n");
            data = frame.bytes().cycle().take(data.len()).collect();
        }
        for (i, piece) in data.chunks(10_000).enumerate() {
            let sent = (i * 10_000) as u64;
            if sent >= count(switches, "exit") {
                std::process::exit(9);
            }
            if sent >= count(switches, "ends") {
                return 1;
            }
            if i == 2 && switch(switches, "still").is_some() {
                std::thread::sleep(std::time::Duration::from_secs(count(switches, "still")));
            }
            // (the client may have ended this one: no reader is no failure)
            if out.write_all(piece).and_then(|()| out.flush()).is_err() {
                return 1;
            }
        }
        if switch(switches, "more").is_some() {
            out.write_all(b"more").unwrap();
        }
        if switch(switches, "badend").is_some() {
            out.write_all(b"\x01scp: read: Input/output error\n").unwrap();
            return 1;
        }
        out.write_all(b"\0").unwrap();
        answer(input);
        0
    }

    /// `scp -t`, as `sink` of `scp.c`.
    fn to(path: &Path, switches: &[String], input: &mut dyn Read, out: &mut dyn Write) -> i32 {
        let mut say = |bytes: &[u8]| out.write_all(bytes).and_then(|()| out.flush()).unwrap();
        let mut line = || {
            let mut line = Vec::new();
            let mut one = [0];
            while input.read(&mut one).unwrap() == 1 && one[0] != b'\n' {
                line.push(one[0]);
            }
            String::from_utf8(line).expect("a record")
        };
        say(b"\0");
        let record = line();
        if record == "E" {
            say(b"\0");
            return 0;
        }
        let mut parts = record.splitn(3, ' ');
        assert_eq!(parts.next(), Some("C0600"), "{record}");
        let size: u64 = parts.next().unwrap().parse().unwrap();
        // (it is there: the shell made it)
        let mut file = fs::OpenOptions::new().write(true).open(path).expect("the part file");
        say(b"\0");
        let (exit, ends) = (count(switches, "exit"), count(switches, "ends"));
        let some = size.min(exit).min(ends).min(count(switches, "deaf"));
        let mut buf = vec![0u8; 10_000];
        let mut got = 0;
        while got < some {
            let n = buf.len().min((some - got) as usize);
            let n = input.read(&mut buf[..n]).unwrap();
            assert!(n > 0, "the bytes end");
            file.write_all(&buf[..n]).unwrap();
            got += n as u64;
        }
        if some < size {
            if switch(switches, "deaf").is_some() {
                asleep();
            }
            if exit <= ends {
                std::process::exit(9);
            }
            return 1;
        }
        drop(file);
        answer(input);
        if switch(switches, "late").is_some() {
            std::thread::sleep(std::time::Duration::from_secs(count(switches, "late")));
        }
        while switch(switches, "zeros").is_some() {
            say(&[0; 65_536]);
        }
        let fits = size <= count(switches, "room");
        say(if fits { b"\0" } else { b"\x01scp: part: No space left on device\n" });
        let mut last = [0; 2];
        input.read_exact(&mut last).unwrap();
        assert_eq!(&last, b"E\n");
        say(b"\0");
        i32::from(!fits)
    }

    /// The words of a line of `scpshell.rs` that are full paths: what a
    /// shell makes of their quotes.
    fn paths(line: &str) -> Vec<String> {
        let mut out: Vec<String> = Vec::new();
        let mut chars = line.chars();
        let (mut word, mut quoted) = (String::new(), false);
        loop {
            match chars.next() {
                Some('\'') => quoted = !quoted,
                Some('\\') if !quoted => word.extend(chars.next()),
                Some(c) if quoted || !(c.is_whitespace() || c == ';') => word.push(c),
                end => {
                    if word.starts_with('/') && !word.starts_with("/dev/") && !out.contains(&word) {
                        out.push(word.clone());
                    }
                    word.clear();
                    if end.is_none() {
                        return out;
                    }
                }
            }
        }
    }

    /// The shell of the host. With `shell=` it becomes that one.
    pub fn shell(switches: &[String]) {
        let root = PathBuf::from(switch(switches, "root").expect("root"));
        let hold = switch(switches, "hold").expect("hold");
        #[cfg(unix)]
        if let Some(shell) = switch(switches, "shell") {
            use std::os::unix::process::CommandExt;
            fs::write(hold, std::process::id().to_string()).unwrap();
            let path = format!("{}:/usr/bin:/bin", switch(switches, "bin").expect("bin"));
            let mut command = std::process::Command::new(shell);
            command.env_clear().env("PATH", path).env("HOME", &root).env("HISTFILE", "/dev/null").current_dir(&root);
            panic!("{}", command.exec());
        }
        let mut options = fs::OpenOptions::new();
        options.write(true).create(true).truncate(true);
        #[cfg(windows)]
        std::os::windows::fs::OpenOptionsExt::share_mode(&mut options, 0);
        let mut held = options.open(hold).expect("the file to hold");
        held.write_all(std::process::id().to_string().as_bytes()).unwrap();
        let has = |name: &str| switch(switches, name).is_some();
        // (its own buffer, for `ahead`)
        let (mut input, mut out) = (std::io::BufReader::new(std::io::stdin().lock()), std::io::stdout().lock());
        if has("banner") {
            out.write_all(b"Welcome.\nNo mark is here.\n").unwrap();
        }
        if has("mute") || has("quits") {
            out.write_all(b"This is no shell.\n").unwrap();
            out.flush().unwrap();
            if has("mute") {
                let _ = std::io::copy(&mut input, &mut std::io::sink());
            }
            return;
        }
        let mut host = Host { root, switches };
        // the mark of the last command
        let mut last_mark = String::new();
        loop {
            if has("ahead") {
                std::thread::sleep(std::time::Duration::from_millis(count(switches, "ahead")));
            }
            let mut line = Vec::new();
            if input.read_until(b'\n', &mut line).unwrap_or(0) == 0 {
                return;
            }
            let line = String::from_utf8(line).expect("a line of UTF-8");
            if has("ahead") && line.contains("scp -") {
                // what it read behind the line is lost for `read` and `scp`
                let more = input.buffer().len();
                input.consume(more);
            }
            if has("echo") {
                out.write_all(line.as_bytes()).unwrap();
            }
            let mut halves: Vec<&str> = line.split_whitespace().rev().take(2).collect();
            halves.reverse();
            let mark = halves.concat();
            let frame = |code: i32, words: &str, mark: &str| format!("\n{mark} {code}\n{words}\n{mark}\n");
            if line.starts_with("printf '\\n%s%s") {
                out.write_all(frame(0, "", &mark).as_bytes()).unwrap();
            } else if has("silent") && (line.starts_with("printf '\\000") || line.starts_with("scp -t ")) {
                asleep();
            } else if line.starts_with("e=$( { ") && paths(&line).first().is_some_and(|path| path == "/flood") {
                while out.write_all(&[b'x'; 65_536]).is_ok() {}
                return;
            } else if let Some(script) = line.strip_prefix("e=$( { ") {
                let (body, code, words) = host.run(script.split(" ; } 2>&1 >&3").next().unwrap());
                out.write_all(&body).unwrap();
                out.write_all(frame(code, &words, &mark).as_bytes()).unwrap();
                last_mark = mark;
            } else if line.starts_with("printf '\\000") {
                let code = from(&host.path(&paths(&line)[0]), switches, &last_mark, &mut &[0u8; 3][..], &mut out);
                out.flush().unwrap();
                loop {
                    let mut said = String::new();
                    input.read_line(&mut said).unwrap();
                    let words: Vec<&str> = said.split_whitespace().collect();
                    let mark = words[1..].concat();
                    if words[0] == "look" {
                        out.write_all(format!("\n{mark}\n").as_bytes()).unwrap();
                        out.flush().unwrap();
                        continue;
                    }
                    assert!(["done", "stop"].contains(&words[0]), "{said:?}");
                    out.write_all(frame(code, "", &mark).as_bytes()).unwrap();
                    break;
                }
            } else if line.starts_with("scp -t ") {
                let code = to(&host.path(&paths(&line)[0]), switches, &mut input, &mut out);
                out.write_all(&[5]).unwrap();
                out.flush().unwrap();
                let last = line.split("\"$x\" = ").nth(1).unwrap().split(' ').next().unwrap();
                let mut passed = Vec::new();
                while passed != format!("{last}\n").as_bytes() {
                    passed.clear();
                    assert!(input.read_until(b'\n', &mut passed).unwrap() > 0, "the last word is missing");
                }
                out.write_all(frame(code, "", &mark).as_bytes()).unwrap();
            } else {
                assert!(line.starts_with("LC_ALL=C;"), "a line that is not known: {line}");
            }
            if has("prompt") {
                out.write_all(b"$ ").unwrap();
            }
            out.flush().unwrap();
        }
    }

    struct Host<'a> {
        root: PathBuf,
        switches: &'a [String],
    }

    type Ran = (Vec<u8>, i32, String);

    fn failed(e: std::io::Error, path: &str) -> Ran {
        // the words of `strerror` in the locale C
        let words = match e.kind() {
            std::io::ErrorKind::NotFound => "No such file or directory",
            std::io::ErrorKind::AlreadyExists => "File exists",
            std::io::ErrorKind::DirectoryNotEmpty => "Directory not empty",
            _ => "Input/output error",
        };
        (Vec::new(), 1, format!("cmd: '{path}': {words}"))
    }

    fn done(did: std::io::Result<()>, path: &str) -> Ran {
        did.map_or_else(|e| failed(e, path), |()| (Vec::new(), 0, String::new()))
    }

    fn row(facts: &fs::Metadata, name: &str) -> String {
        row_of(facts, name, facts.len())
    }

    fn row_of(facts: &fs::Metadata, name: &str, len: u64) -> String {
        let mode = if facts.is_dir() { "drwxr-xr-x" } else { "-rw-r--r--" };
        let at = facts.modified().unwrap().duration_since(std::time::UNIX_EPOCH).unwrap();
        // the day by counting: this is a stand-in
        let (mut day, mut year) = (at.as_secs() / 86_400, 1970);
        let leap = |y: u64| y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
        while day >= 365 + u64::from(leap(year)) {
            day -= 365 + u64::from(leap(year));
            year += 1;
        }
        let mut month = 0;
        let long = |m: usize| [31, 28 + u64::from(leap(year)), 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m];
        while day >= long(month) {
            day -= long(month);
            month += 1;
        }
        let s = at.as_secs() % 86_400;
        let when = format!("{year:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:09} +0000", month + 1, day + 1, s / 3600, s / 60 % 60, s % 60, at.subsec_nanos());
        format!("{mode}   1 1000     1000     {:>8} {when} {name}\n", if facts.is_dir() { 4096 } else { len })
    }

    impl Host<'_> {
        fn path(&self, remote: &str) -> PathBuf {
            self.root.join(remote.trim_start_matches('/'))
        }

        fn run(&mut self, script: &str) -> Ran {
            let paths = paths(script);
            let real: Vec<PathBuf> = paths.iter().map(|p| self.path(p)).collect();
            let is = |start: &str| script.starts_with(start);
            let good = |body: Vec<u8>| (body, 0, String::new());
            let len = |facts: &fs::Metadata| switch(self.switches, "claims").map_or(facts.len(), |_| count(self.switches, "claims"));
            let look = |i: usize| fs::metadata(&real[i]).map(|facts| row_of(&facts, &paths[i], len(&facts)));
            let taken = |i: usize| real[i].exists();
            if switch(self.switches, "people").is_some() {
                if let Some(told) = super::servers::told(&self.root.with_file_name("side"), script) {
                    return good(told);
                }
            }
            if is("printf '%s\\0' connav") {
                let has = |name: &str| switch(self.switches, name).is_some();
                let parts = if has("noparts") { ["", ""] } else { ["cd", "3"] };
                let root = row(&fs::metadata(&self.root).unwrap(), "/");
                let scp = if has("noscp") { "" } else { "/bin/scp" };
                let fields = ["connav", "/", "0022", "2026-12-30 02:20:38", scp, parts[0], parts[1], &root, "", &root];
                return good(fields.iter().flat_map(|f| [f.trim_end().as_bytes(), b"\0"].concat()).collect());
            }
            if script.contains("for f in .* *") {
                let entries = match fs::read_dir(&real[0]) {
                    Ok(entries) => entries,
                    Err(e) => return failed(e, &paths[0]),
                };
                let own = fs::metadata(&real[0]).unwrap();
                let (mut names, mut rows) = ("-.\0-..\0".to_string(), format!("total 0\n{}{}", row(&own, "."), row(&own, "..")));
                for entry in entries {
                    let entry = entry.unwrap();
                    let name = entry.file_name().into_string().unwrap();
                    rows.push_str(&row(&fs::metadata(entry.path()).unwrap(), &name));
                    names.push_str(&format!("-{name}\0"));
                }
                return good(format!("{names}\0{rows}").into_bytes());
            }
            if is("for p in ") {
                let folder = |path: &&PathBuf| fs::symlink_metadata(path).is_ok_and(|meta| meta.is_dir());
                return good(vec![b'x'; real.iter().take_while(folder).count()]);
            }
            if is("if [ -L ") || is("ls -lndL") {
                let mark = if is("ls") { "" } else { "-" };
                return match look(0) {
                    Ok(row) => good(format!("{mark}{row}").into_bytes()),
                    Err(e) => failed(e, &paths[0]),
                };
            }
            if is("if [ -f ") {
                let number = |after: &str| -> usize { script.split(after).nth(1).unwrap().split([' ', ';']).next().unwrap().parse().unwrap() };
                let (from, most) = (number("tail -c +") - 1, number("head -c "));
                let data = fs::read(&real[0]).unwrap();
                let row = look(0).unwrap();
                let part = data.iter().skip(from).copied().chain(std::iter::repeat(0)).take(most);
                return good(format!("y{row}\0").into_bytes().into_iter().chain(part).chain(row.bytes()).collect());
            }
            if is("umask 077; set -C") {
                let made = fs::OpenOptions::new().write(true).create_new(true).open(&real[0]).map(drop);
                if switch(self.switches, "making").is_some() {
                    std::thread::sleep(std::time::Duration::from_secs(count(self.switches, "making")));
                }
                return done(made, &paths[0]);
            }
            if is("mkdir ") && script.contains("rmdir") {
                return good(row(&fs::metadata(&self.root).unwrap(), &paths[0]).into_bytes());
            }
            if is("mkdir ") || is("umask 077; mkdir") {
                return done(fs::create_dir(&real[0]), &paths[0]);
            }
            if is("chmod ") || is("touch ") {
                return done(fs::metadata(&real[0]).map(drop), &paths[0]);
            }
            if is("if [ -e ") {
                // (the first word of the test is the new name)
                if taken(0) {
                    return (Vec::new(), 91, String::new());
                }
                return done(fs::rename(&real[1], &real[0]), &paths[1]);
            }
            if is("if [ -d ") {
                if real[0].is_dir() {
                    return (Vec::new(), 93, String::new());
                }
                let from = script.rsplit("else mv -f ").next().unwrap();
                let from = self.path(&self::paths(from)[0]);
                return done(fs::rename(from, &real[0]), &paths[0]);
            }
            if is("rm -f ") {
                let _ = fs::remove_file(&real[0]);
                return good(Vec::new());
            }
            if is("rm ") {
                return done(fs::remove_file(&real[0]), &paths[0]);
            }
            if is("rmdir ") {
                return done(fs::remove_dir(&real[0]), &paths[0]);
            }
            panic!("a command that is not known: {script}");
        }
    }
}

//! The helper between a stand-in for ssh and the engine.
//!
//! No test starts ssh and none names a server. What the engine starts here
//! is this test program itself: with `-V` it says a version as ssh does, and
//! with `--stand-in` as its first argument it plays ssh for one session
//! (`stand_in`): it asks its questions the way OpenSSH does (`readpass.c`,
//! `ssh_askpass`: the program named by `SSH_ASKPASS` is started with the
//! question as its one argument, its output up to the line end is the
//! answer, an exit status other than 0 is "no answer"), writes down what it
//! got, and then speaks as much of SFTP as a session needs to open, or ends
//! as ssh ends when it is not let in. The helper it starts is the real one,
//! built from this package. `HOST` is the host of an entry that nothing
//! connects to.
//!
//! The program has no test harness (`harness = false`): the harness writes
//! to the output the stand-in speaks on. An argument that is no option is a
//! part of the names of the tests to run.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use connav_core::askpass::{Ask, Question, WRONG_PASSWORD};
use connav_core::secrets::Secret;
use connav_core::sftp::{OpenOptions, Opened};
use connav_core::sshproc::{ssh_args, Site};
use connav_core::{Engine, Error, Text};

/// The helper, built for this run.
const HELPER: &str = env!("CARGO_BIN_EXE_connav-askpass");
/// How long a test waits for something that must come.
const PATIENCE: Duration = Duration::from_secs(120);
const MASTER: &str = "walnut-harbour-master";
const WORD: &str = "copper kettle 7";
/// What the stand-in says with `-V` (`CONNAV_TEST_SSH` changes it).
const VERSION: &str = "OpenSSH_9.9p1, a stand-in of a test";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("--stand-in") {
        stand_in::run(&args[1..]);
        return;
    }
    if args == ["-V"] {
        eprintln!("{}", std::env::var("CONNAV_TEST_SSH").unwrap_or_else(|_| VERSION.to_string()));
        return;
    }
    let wanted: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
    let tests: &[(&str, fn())] = &[
        ("the_helper_by_hand", the_helper_by_hand),
        ("the_version_is_read_once_and_an_old_ssh_is_refused", the_version_is_read_once_and_an_old_ssh_is_refused),
        ("a_saved_password_is_given_once", a_saved_password_is_given_once),
        ("a_second_password_question_ends_as_wrong_password", a_second_password_question_ends_as_wrong_password),
        ("a_typed_password_is_saved_when_it_worked", a_typed_password_is_saved_when_it_worked),
        ("the_key_of_a_host_reaches_the_user_and_no_ends_it", the_key_of_a_host_reaches_the_user_and_no_ends_it),
        ("a_wrong_token_and_a_seventh_question", a_wrong_token_and_a_seventh_question),
        ("a_question_goes_when_the_session_is_given_up", a_question_goes_when_the_session_is_given_up),
        ("a_question_goes_when_its_ssh_has_ended", a_question_goes_when_its_ssh_has_ended),
        ("an_ssh_that_does_not_mark_the_questions_of_a_server_is_asked_nothing", an_ssh_that_does_not_mark_the_questions_of_a_server_is_asked_nothing),
        ("a_question_of_the_server_in_the_words_of_ssh_gets_nothing_saved", a_question_of_the_server_in_the_words_of_ssh_gets_nothing_saved),
        ("a_question_after_the_session_is_open_gets_no_answer", a_question_after_the_session_is_open_gets_no_answer),
        ("the_name_of_a_channel_is_not_free_while_its_ssh_lives", the_name_of_a_channel_is_not_free_while_its_ssh_lives),
        ("a_password_is_not_saved_when_something_else_was_answered_after_it", a_password_is_not_saved_when_something_else_was_answered_after_it),
        ("a_session_that_is_asked_nothing_starts_as_before", a_session_that_is_asked_nothing_starts_as_before),
    ];
    let (mut passed, mut failed) = (0, 0);
    for (name, test) in tests {
        if !wanted.is_empty() && !wanted.iter().any(|w| name.contains(w.as_str())) {
            continue;
        }
        match std::panic::catch_unwind(test) {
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
    println!("\ntest result: {}. {passed} passed; {failed} failed", if failed == 0 { "ok" } else { "FAILED" });
    if failed != 0 {
        std::process::exit(101);
    }
}

// ---------------------------------------------------------------------------
// the stage of a test
// ---------------------------------------------------------------------------

static STAGES: AtomicUsize = AtomicUsize::new(0);

/// A folder of the test below the system's folder for temporary files.
fn folder(tag: &str) -> PathBuf {
    let n = STAGES.fetch_add(1, Ordering::Relaxed);
    let path = std::env::temp_dir().join(format!("connav-ask-{}-{n}-{tag}", std::process::id()));
    fs::create_dir_all(&path).expect("a folder for the test");
    path
}

fn text(path: &Path) -> Text {
    Text::from_os(path.as_os_str())
}

fn secret(word: &str) -> Secret {
    Secret::new(word.as_bytes())
}

fn site(user: Option<&str>) -> Site {
    Site { host: "HOST".into(), user: user.map(Text::from), ..Site::default() }
}

/// An engine, a folder, and what the stand-in wrote down.
struct Stage {
    engine: std::sync::Arc<Engine>,
    top: PathBuf,
}

impl Stage {
    fn new(tag: &str) -> Stage {
        Stage { engine: std::sync::Arc::new(Engine::new()), top: folder(tag) }
    }

    /// With a secret store that is open. Its key takes a moment to make.
    fn with_store(tag: &str) -> Stage {
        let stage = Stage::new(tag);
        stage.engine.secrets.set_file(&text(&stage.top.join("secrets.json"))).unwrap();
        stage.engine.secrets.create(&secret(MASTER)).unwrap();
        stage
    }

    /// The password the stand-in lets in with.
    fn server_takes(&self, word: &str) {
        fs::write(self.top.join("takes"), word).unwrap();
    }

    fn ask(&self, user: Option<&str>) -> Ask {
        Ask { helper: HELPER.into(), version: Some((9, 9)), site: site(user), password: None, save: false, saved: true }
    }

    /// Opens the session `name` over the stand-in, which asks what `script`
    /// says, in that order.
    fn open(&self, name: &str, script: &[&str], ask: Option<Ask>) -> Result<Opened, Error> {
        let program = text(&std::env::current_exe().expect("the path of this program"));
        let mut args: Vec<Text> = vec!["--stand-in".into(), text(&self.top.join(name)), script.join(",").as_str().into(), text(&self.top.join("takes"))];
        let entry = ask.as_ref().map_or_else(|| site(Some("me")), |ask| ask.site.clone());
        args.extend(ssh_args(&entry, ask.is_some()).unwrap());
        self.engine.sftp.open(&name.into(), &program, &args, &OpenOptions { timeout: PATIENCE, ask, ..OpenOptions::default() })
    }

    /// The same on a thread: the test answers the questions meanwhile.
    fn opening(&self, name: &'static str, script: &'static [&'static str], ask: Ask) -> std::thread::JoinHandle<Result<Opened, Error>> {
        let stage = Stage { engine: self.engine.clone(), top: self.top.clone() };
        std::thread::spawn(move || stage.open(name, script, Some(ask)))
    }

    fn question(&self, name: &str, seen: u64) -> Question {
        let until = std::time::Instant::now() + PATIENCE;
        loop {
            if let Some(question) = self.engine.sftp.question(&name.into(), seen, Duration::from_secs(1)) {
                return question;
            }
            assert!(std::time::Instant::now() < until, "no question came");
        }
    }

    fn answer(&self, name: &str, question: &Question, word: Option<&str>, save: bool) {
        assert!(self.engine.sftp.answer(&name.into(), question.id, word.map(secret), save).unwrap());
    }

    /// What the stand-in of the session `name` wrote down, line by line.
    fn seen(&self, name: &str) -> Vec<String> {
        fs::read_to_string(self.top.join(name)).unwrap_or_default().lines().map(str::to_string).collect()
    }

    /// The same, once a line that begins with `start` is among them.
    fn seen_with(&self, name: &str, start: &str) -> Vec<String> {
        let until = std::time::Instant::now() + PATIENCE;
        loop {
            let seen = self.seen(name);
            if seen.iter().any(|line| line.starts_with(start)) {
                return seen;
            }
            assert!(std::time::Instant::now() < until, "the stand-in did not write {start:?}: {seen:?}");
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    /// The name of the channel the stand-in of the session `name` was given.
    fn channel(&self, name: &str) -> String {
        self.seen_with(name, "token ").iter().find_map(|line| line.strip_prefix("channel ")).expect("the channel").to_string()
    }

    /// Does the stand-in of the session `name` live? It holds a lock on a
    /// file for as long as it does, however it ends.
    fn lives(&self, name: &str) -> bool {
        lives(&self.top.join(format!("{name}.alive")))
    }

    /// The answers the stand-in got, in order: `(question, answer)`, the
    /// answer None for "no answer".
    fn answers(&self, name: &str) -> Vec<(String, Option<String>)> {
        self.seen(name)
            .iter()
            .filter_map(|line| line.strip_prefix("asked "))
            .map(|rest| {
                let (step, got) = rest.split_once(' ').expect("a step and what came");
                (step.to_string(), got.strip_prefix("answer ").map(str::to_string))
            })
            .collect()
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        if std::sync::Arc::strong_count(&self.engine) == 1 {
            for name in self.engine.sftp.sites() {
                self.engine.sftp.close(&name);
            }
            let _ = fs::remove_dir_all(&self.top);
        }
    }
}

fn lives(mark: &Path) -> bool {
    let file = fs::File::open(mark).expect("the mark of the stand-in");
    match file.try_lock() {
        Ok(()) => false,
        Err(std::fs::TryLockError::WouldBlock) => true,
        Err(std::fs::TryLockError::Error(e)) => panic!("the mark of the stand-in: {e}"),
    }
}

/// Could somebody else take the name of this channel now? On Windows by
/// taking it: a pipe of the name can be made. Elsewhere: nothing is at the
/// path of the socket.
fn name_is_free(channel: &str) -> bool {
    #[cfg(windows)]
    let free = connav_core::sys::pipe::create(&Text::from(channel)).is_ok();
    #[cfg(unix)]
    let free = fs::symlink_metadata(channel).is_err();
    free
}

// ---------------------------------------------------------------------------
// the tests
// ---------------------------------------------------------------------------

/// Started by hand, the helper says nothing and ends with 1: it has no
/// channel, or what it is given names none.
fn the_helper_by_hand() {
    let run = |args: &[&str], env: &[(&str, &str)]| {
        let mut command = Command::new(HELPER);
        command.args(args).env_remove("CONNAV_ASKPASS_CHANNEL").env_remove("CONNAV_ASKPASS_TOKEN").env_remove("SSH_ASKPASS_PROMPT");
        command.stdin(std::process::Stdio::null());
        for (name, value) in env {
            command.env(name, value);
        }
        let out = command.output().expect("the helper runs");
        (out.status.code(), out.stdout, out.stderr)
    };
    let nothing = (Some(1), Vec::new(), Vec::new());
    let token = "0".repeat(64);
    let digits = "0123456789abcdef0123456789abcdef";
    let there_is_none = if cfg!(windows) { format!(r"\\.\pipe\connav-askpass-{digits}") } else { format!("/connav-test-no-such/connav-askpass-{digits}/s") };
    assert_eq!(run(&[], &[]), nothing);
    assert_eq!(run(&["me@host's password: "], &[]), nothing);
    assert_eq!(run(&["--help"], &[]), nothing);
    assert_eq!(run(&["--version"], &[]), nothing);
    assert_eq!(run(&["me@host's password: "], &[("CONNAV_ASKPASS_CHANNEL", &there_is_none)]), nothing);
    assert_eq!(run(&["me@host's password: "], &[("CONNAV_ASKPASS_TOKEN", &token)]), nothing);
    // a channel of the right form that is not there
    assert_eq!(run(&["me@host's password: "], &[("CONNAV_ASKPASS_CHANNEL", &there_is_none), ("CONNAV_ASKPASS_TOKEN", &token)]), nothing);
    // two questions are none, and a token that is none
    assert_eq!(run(&["one", "two"], &[("CONNAV_ASKPASS_CHANNEL", &there_is_none), ("CONNAV_ASKPASS_TOKEN", &token)]), nothing);
    assert_eq!(run(&["one"], &[("CONNAV_ASKPASS_CHANNEL", &there_is_none), ("CONNAV_ASKPASS_TOKEN", "abc")]), nothing);
    // names of another form are not opened: a file of the test would be
    // read, or written to, if they were
    let top = folder("by-hand");
    let file = top.join("s");
    fs::write(&file, b"+\x00\x03abc").unwrap();
    let odd: Vec<String> = if cfg!(windows) {
        vec![file.display().to_string(), format!(r"\\.\pipe\other-{digits}"), format!(r"\\.\pipe\connav-askpass-{}", &digits[..31]), format!(r"\\.\pipe\connav-askpass-{digits}\x")]
    } else {
        vec![file.display().to_string(), format!("connav-askpass-{digits}/s"), format!("/tmp/connav-askpass-{}/s", &digits[..31]), format!("/tmp/connav-askpass-{digits}/t")]
    };
    for name in &odd {
        assert_eq!(run(&["one"], &[("CONNAV_ASKPASS_CHANNEL", name), ("CONNAV_ASKPASS_TOKEN", &token)]), nothing, "{name}");
    }
    assert_eq!(fs::read(&file).unwrap(), b"+\x00\x03abc");
    // A channel that is there, under a name of another form (33 digits),
    // with somebody on it who answers whoever comes: the helper does not
    // open it. (The thread waits on when nobody came; it ends with the test
    // program.)
    let came = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let told = came.clone();
    #[cfg(windows)]
    let name = {
        use std::io::{Read, Write};
        let name = format!(r"\\.\pipe\connav-askpass-{digits}0");
        let pipe = connav_core::sys::pipe::create(&Text::from(name.clone())).expect("a pipe of the test");
        std::thread::spawn(move || {
            if connav_core::sys::pipe::connect(&pipe).is_ok() {
                told.store(true, Ordering::Release);
                let _ = (&pipe).write_all(b"+\x00\x03abc");
                // until the one who came has gone
                let mut rest = [0u8; 64];
                while matches!((&pipe).read(&mut rest), Ok(n) if n > 0) {}
            }
        });
        name
    };
    #[cfg(unix)]
    let name = {
        use std::io::{Read, Write};
        let dir = top.join(format!("connav-askpass-{digits}0"));
        fs::create_dir(&dir).unwrap();
        let listener = std::os::unix::net::UnixListener::bind(dir.join("s")).expect("a socket of the test");
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                told.store(true, Ordering::Release);
                let _ = stream.write_all(b"+\x00\x03abc");
                let mut rest = [0u8; 64];
                while matches!(stream.read(&mut rest), Ok(n) if n > 0) {}
            }
        });
        dir.join("s").display().to_string()
    };
    assert_eq!(run(&["one"], &[("CONNAV_ASKPASS_CHANNEL", &name), ("CONNAV_ASKPASS_TOKEN", &token)]), nothing, "{name}");
    assert!(!came.load(Ordering::Acquire), "the helper opened {name}");
    let _ = fs::remove_dir_all(&top);
}

fn the_version_is_read_once_and_an_old_ssh_is_refused() {
    let stage = Stage::new("version");
    let program = text(&std::env::current_exe().unwrap());
    let said = stage.engine.sftp.ssh_version(&program).unwrap();
    assert_eq!((said.text.as_str(), said.number), (VERSION, Some((9, 9))));
    // read once for a path: what the program says later is not asked for
    std::env::set_var("CONNAV_TEST_SSH", "OpenSSH_8.3p1, OpenSSL 1.1.1");
    assert_eq!(stage.engine.sftp.ssh_version(&program).unwrap(), said);
    let other = Stage::new("version-old");
    let old = other.engine.sftp.ssh_version(&program).unwrap();
    std::env::set_var("CONNAV_TEST_SSH", "this program is no ssh");
    let none = Stage::new("version-none").engine.sftp.ssh_version(&program).unwrap();
    std::env::remove_var("CONNAV_TEST_SSH");
    assert_eq!((old.text.as_str(), old.number), ("OpenSSH_8.3p1, OpenSSL 1.1.1", Some((8, 3))));
    assert_eq!((none.text.as_str(), none.number), ("this program is no ssh", None));
    // with such a version a session that may be asked something is refused,
    // with words that say why, and nothing is started
    for number in [old.number, none.number] {
        let e = other.open("old", &["password"], Some(Ask { version: number, ..other.ask(Some("me")) })).unwrap_err();
        assert_eq!(e.code.as_str(), "unsupported", "{e}");
        assert!(e.detail.as_deref().is_some_and(|d| d.contains("8.5")), "{e}");
        assert!(other.seen("old").is_empty() && other.engine.sftp.sites().is_empty());
    }
    // one that is asked nothing starts as before
    other.server_takes(WORD);
    assert_eq!(other.open("old", &[], None).unwrap().version, 3);
}

fn a_saved_password_is_given_once() {
    let stage = Stage::with_store("saved");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    stage.server_takes(WORD);
    let opened = stage.open("box", &["password"], Some(stage.ask(Some("me")))).unwrap();
    assert_eq!((opened.version, opened.start.to_string_lossy().as_str()), (3, "sftp:box/"));
    assert_eq!(stage.answers("box"), [("password".to_string(), Some(WORD.to_string()))]);
    let seen = stage.seen("box");
    // the stand-in looked at its own arguments and variables: the word is in none
    assert!(seen.contains(&"clean".to_string()) && !seen.iter().any(|line| line.starts_with("leak")), "{seen:?}");
    // how it was started
    let args = seen.iter().find_map(|line| line.strip_prefix("args ")).expect("its arguments");
    assert_eq!(args, "-o NumberOfPasswordPrompts=1 -l me -s HOST sftp");
    assert!(seen.contains(&format!("askpass {HELPER}")) && seen.contains(&"require force".to_string()), "{seen:?}");
    let state = stage.engine.sftp.state(&"box".into()).unwrap();
    assert_eq!((state.phase, state.question), ("connected", None));
    // once the session is open a helper gets no answer, also with the token
    let channel = seen.iter().find_map(|line| line.strip_prefix("channel ")).expect("the channel");
    let token = seen.iter().find_map(|line| line.strip_prefix("token ")).expect("the token");
    let late = Command::new(HELPER).arg("me@host's password: ").env("CONNAV_ASKPASS_CHANNEL", channel).env("CONNAV_ASKPASS_TOKEN", token).output().unwrap();
    assert_eq!((late.status.code(), late.stdout.len()), (Some(1), 0));
    assert!(stage.engine.sftp.close(&"box".into()));
}

/// OpenSSH 8.4 can hand its questions to a program, but it shows what a
/// server asks word for word (`sshconnect2.c`, `input_userauth_info_req`,
/// before 8.5). A server can then ask in the very words of ssh, and get what
/// is saved. Such an ssh is not started to be asked: the stand-in plays it,
/// with those questions, and neither it nor the helper is started.
fn an_ssh_that_does_not_mark_the_questions_of_a_server_is_asked_nothing() {
    std::env::set_var("CONNAV_TEST_SSH", "OpenSSH_8.4p1 Debian-5+deb11u3, OpenSSL 1.1.1w  11 Sep 2023");
    let stage = Stage::with_store("unmarked");
    let said = stage.engine.sftp.ssh_version(&text(&std::env::current_exe().unwrap())).unwrap();
    std::env::remove_var("CONNAV_TEST_SSH");
    assert_eq!(said.number, Some((8, 4)));
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    stage.server_takes(WORD);
    // `unmarked`: the words of ssh for the password, as a server sends them
    for ask in [stage.ask(Some("me")), Ask { password: Some(secret(WORD)), ..stage.ask(Some("me")) }] {
        let e = stage.open("box", &["unmarked", "unmarked-key"], Some(Ask { version: said.number, ..ask })).unwrap_err();
        assert_eq!(e.code.as_str(), "unsupported", "{e}");
        assert!(e.detail.as_deref().is_some_and(|d| d.contains("8.4") && d.contains("8.5")), "{e}");
        // nothing was started: no ssh, no helper, no session
        assert!(stage.seen("box").is_empty() && stage.engine.sftp.sites().is_empty());
    }
    // started as before there were questions, it asks nobody, and what is
    // saved stays where it is
    let e = stage.open("box", &["unmarked", "unmarked-key"], None).unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
    let seen = stage.seen("box");
    assert!(seen.contains(&"askpass -".to_string()) && seen.contains(&"asked unmarked none".to_string()) && seen.contains(&"asked unmarked-key none".to_string()), "{seen:?}");
    assert!(!seen.iter().any(|line| line.contains(WORD)), "{seen:?}");
}

/// An ssh that marks them (8.5 and later) puts the account before what a
/// server asks. In the words of ssh or not, it is a question for the user:
/// nothing comes from the store, and nothing that was typed for the connect.
fn a_question_of_the_server_in_the_words_of_ssh_gets_nothing_saved() {
    let stage = Stage::with_store("marked");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    let opening = stage.opening("box", &["marked"], Ask { password: Some(secret("violet-anchor")), ..stage.ask(Some("me")) });
    let question = stage.question("box", 0);
    assert_eq!((question.kind, question.text.as_str(), question.save), ("other", "(me@host) me@host's password: ", false));
    stage.answer("box", &question, Some("amber-thimble"), true);
    // (the stand-in lets nobody in with that)
    let e = opening.join().unwrap().unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
    assert_eq!(stage.answers("box"), [("marked".to_string(), Some("amber-thimble".to_string()))]);
    let seen = stage.seen("box");
    assert!(!seen.iter().any(|line| line.contains(WORD) || line.contains("violet")), "{seen:?}");
    // and what is saved is what it was: it lets in where ssh itself asks
    stage.server_takes(WORD);
    stage.open("again", &["password"], Some(stage.ask(Some("me")))).unwrap();
    assert!(stage.engine.sftp.close(&"again".into()));
}

/// ssh can ask after the session is open (about a new key of the host, for
/// one). ConNAV answers nothing then, and it is ConNAV's channel that says
/// so: the name of the channel is taken for as long as the ssh lives.
fn a_question_after_the_session_is_open_gets_no_answer() {
    let stage = Stage::with_store("late");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    stage.server_takes(WORD);
    stage.open("box", &["password", "late"], Some(stage.ask(Some("me")))).unwrap();
    let channel = stage.channel("box");
    assert!(stage.lives("box") && !name_is_free(&channel), "{channel}");
    // now the stand-in asks: with the helper, and by itself with the token
    fs::write(stage.top.join("box.go"), b"").unwrap();
    let seen = stage.seen_with("box", "asked late");
    assert!(seen.contains(&"late channel -".to_string()) && seen.contains(&"asked late none".to_string()), "{seen:?}");
    assert!(!seen.iter().any(|line| line.starts_with("leak")), "{seen:?}");
    // nobody was asked, and the session is as it was
    assert_eq!(stage.engine.sftp.question(&"box".into(), 0, Duration::from_millis(10)), None);
    assert_eq!(stage.engine.sftp.state(&"box".into()).unwrap().phase, "connected");
    assert!(stage.lives("box") && !name_is_free(&channel), "{channel}");
    // the session ends: the name goes, and the program has gone before it
    assert!(stage.engine.sftp.close(&"box".into()));
    assert!(!stage.lives("box"));
    assert!(name_is_free(&channel), "{channel}");
}

/// A session that has failed while its ssh still lives: the stand-in does
/// not end by itself (`linger`), so the engine has to end it. Somebody waits
/// for the name of the channel to be free, and looks at that moment whether
/// the stand-in lives. It must not: a name that is free can be taken, and
/// the next question of that ssh would go to whoever took it.
fn the_name_of_a_channel_is_not_free_while_its_ssh_lives() {
    let stage = Stage::new("name");
    let opening = stage.opening("box", &["code", "linger"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    assert_eq!(question.kind, "other");
    let channel = stage.channel("box");
    assert!(stage.lives("box") && !name_is_free(&channel), "{channel}");
    let watcher = {
        let (channel, mark) = (channel.clone(), stage.top.join("box.alive"));
        std::thread::spawn(move || {
            let until = std::time::Instant::now() + PATIENCE;
            while std::time::Instant::now() < until {
                if name_is_free(&channel) {
                    return Some(lives(&mark));
                }
                std::thread::sleep(Duration::from_millis(1));
            }
            None
        })
    };
    // the user gives the connect up while the question is on the screen
    assert!(stage.engine.sftp.close(&"box".into()));
    assert!(opening.join().unwrap().is_err());
    assert_eq!(watcher.join().unwrap(), Some(false), "the name of the channel was free while its ssh lived");
    assert!(!stage.lives("box"));
}

/// A server that refuses the password and lets in after a code: the session
/// opens, and the password that was typed with "save" is not saved.
fn a_password_is_not_saved_when_something_else_was_answered_after_it() {
    let stage = Stage::with_store("unsure");
    stage.server_takes("123456");
    let opening = stage.opening("box", &["password-refused", "marked-code"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    assert_eq!((question.kind, question.save), ("password", true));
    stage.answer("box", &question, Some("amber-thimble"), true);
    let code = stage.question("box", question.id);
    assert_eq!((code.kind, code.text.as_str(), code.save), ("other", "(me@host) Verification code: ", false));
    stage.answer("box", &code, Some("123456"), true);
    opening.join().unwrap().unwrap();
    assert_eq!(stage.answers("box"), [("password-refused".to_string(), Some("amber-thimble".to_string())), ("marked-code".to_string(), Some("123456".to_string()))]);
    assert!(!stage.engine.secrets.has("ssh-password:me@host").unwrap());
    let notes = stage.engine.sftp.state(&"box".into()).unwrap().notes;
    assert!(notes.iter().any(|note| note.starts_with("the password was not saved")) && !notes.iter().any(|note| note.contains("amber")), "{notes:?}");
    assert!(stage.engine.sftp.close(&"box".into()));
}

fn a_second_password_question_ends_as_wrong_password() {
    let stage = Stage::with_store("second");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    // the saved one is not the one the server takes, and this ssh asks again
    stage.server_takes("violet-anchor");
    let e = stage.open("box", &["password", "password"], Some(stage.ask(Some("me")))).unwrap_err();
    assert_eq!((e.code.as_str(), e.reason), (WRONG_PASSWORD, Some("saved")), "{e}");
    assert!(e.detail.as_deref().is_some_and(|d| d.contains("Permission denied") && !d.contains("kettle")), "{e}");
    // given once; the second question got no answer, and nobody was asked
    assert_eq!(stage.answers("box"), [("password".to_string(), Some(WORD.to_string())), ("password".to_string(), None)]);
    assert!(stage.engine.sftp.state(&"box".into()).is_none());
    // an ssh that asks once and ends: the same error
    let e = stage.open("box", &["password"], Some(stage.ask(Some("me")))).unwrap_err();
    assert_eq!((e.code.as_str(), e.reason), (WRONG_PASSWORD, Some("saved")), "{e}");
    // what the user types then is given in its place, once, and saved
    // because it worked
    let typed = Ask { password: Some(secret("violet-anchor")), save: true, ..stage.ask(Some("me")) };
    stage.open("box", &["password"], Some(typed)).unwrap();
    assert_eq!(stage.answers("box").last(), Some(&("password".to_string(), Some("violet-anchor".to_string()))));
    assert!(stage.engine.sftp.close(&"box".into()));
    stage.open("box", &["password"], Some(stage.ask(Some("me")))).unwrap();
    // a typed one that is wrong is not saved, and says so
    stage.server_takes("amber-thimble");
    let typed = Ask { password: Some(secret("pebble-lantern")), save: true, ..stage.ask(Some("me")) };
    assert!(stage.engine.sftp.close(&"box".into()));
    let e = stage.open("box", &["password"], Some(typed)).unwrap_err();
    assert_eq!((e.code.as_str(), e.reason), (WRONG_PASSWORD, Some("typed")), "{e}");
    stage.server_takes("violet-anchor");
    stage.open("box", &["password"], Some(stage.ask(Some("me")))).unwrap();
}

fn a_typed_password_is_saved_when_it_worked() {
    let stage = Stage::with_store("typed");
    stage.server_takes("amber-thimble");
    // an entry without a user: the account is the one ssh names
    let opening = stage.opening("box", &["password"], stage.ask(None));
    let question = stage.question("box", 0);
    assert_eq!(question, Question { id: 1, kind: "password", text: "you@host's password: ".to_string(), save: true });
    let state = stage.engine.sftp.state(&"box".into()).unwrap();
    assert_eq!((state.phase, state.question.as_ref()), ("connecting", Some(&question)));
    assert!(!stage.engine.secrets.has("ssh-password:you@host").unwrap());
    stage.answer("box", &question, Some("amber-thimble"), true);
    opening.join().unwrap().unwrap();
    assert_eq!(stage.answers("box"), [("password".to_string(), Some("amber-thimble".to_string()))]);
    assert!(stage.engine.secrets.has("ssh-password:you@host").unwrap());
    assert!(stage.seen("box").contains(&"clean".to_string()));
    // the next session gets it from the store, and nobody is asked
    assert!(stage.engine.sftp.close(&"box".into()));
    stage.open("box", &["password"], Some(stage.ask(None))).unwrap();
    assert_eq!(stage.answers("box").len(), 2);
}

fn the_key_of_a_host_reaches_the_user_and_no_ends_it() {
    let stage = Stage::with_store("host");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    stage.server_takes(WORD);
    let words = "The authenticity of host 'host (192.0.2.7)' can't be established.\nED25519 key fingerprint is SHA256:wJbPnEoWTD1LOc0mRbNIevf0LSSzBXZsO6xD6yfOi8Y.\nThis key is not known by any other names.\nAre you sure you want to continue connecting (yes/no/[fingerprint])? ";
    let opening = stage.opening("box", &["hostkey", "password"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    assert_eq!((question.kind, question.save, question.text.as_str()), ("yesno", false, words));
    stage.answer("box", &question, Some("no"), false);
    let e = opening.join().unwrap().unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
    assert!(e.detail.as_deref().is_some_and(|d| d.contains("Host key verification failed")), "{e}");
    // ssh got the no, and never came to ask for the password
    assert_eq!(stage.answers("box"), [("hostkey".to_string(), Some("no".to_string()))]);
    // with a yes it goes on
    let opening = stage.opening("box", &["hostkey", "password"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    stage.answer("box", &question, Some("yes"), false);
    opening.join().unwrap().unwrap();
    assert_eq!(stage.answers("box")[1..], [("hostkey".to_string(), Some("yes".to_string())), ("password".to_string(), Some(WORD.to_string()))]);
}

fn a_wrong_token_and_a_seventh_question() {
    let stage = Stage::with_store("token");
    stage.engine.secrets.put("ssh-password:me@host", &secret(WORD)).unwrap();
    stage.server_takes(WORD);
    // a helper with another token gets nothing; the session goes on
    stage.open("box", &["forged", "password"], Some(stage.ask(Some("me")))).unwrap();
    assert_eq!(stage.answers("box"), [("forged".to_string(), None), ("password".to_string(), Some(WORD.to_string()))]);
    assert!(stage.engine.sftp.close(&"box".into()));
    // six questions: the seventh gets no answer, also the one for the password
    let opening = stage.opening("more", &["code", "code", "code", "code", "code", "code", "password"], stage.ask(Some("me")));
    let mut seen = 0;
    for n in 0..6 {
        let question = stage.question("more", seen);
        assert_eq!((question.kind, question.text.as_str()), ("other", "Verification code: "));
        stage.answer("more", &question, Some(&format!("{n}{n}{n}")), true);
        seen = question.id;
    }
    let e = opening.join().unwrap().unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
    let answers = stage.answers("more");
    assert_eq!(answers.len(), 7);
    assert_eq!(answers[5], ("code".to_string(), Some("555".to_string())));
    assert_eq!(answers[6], ("password".to_string(), None));
}

fn a_question_goes_when_the_session_is_given_up() {
    let stage = Stage::new("left");
    let opening = stage.opening("box", &["code"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    assert_eq!(question.kind, "other");
    // Escape on the screen
    assert!(stage.engine.sftp.close(&"box".into()));
    assert!(opening.join().unwrap().is_err());
    assert_eq!(stage.engine.sftp.question(&"box".into(), 0, Duration::from_millis(10)), None);
    assert!(!stage.engine.sftp.answer(&"box".into(), question.id, Some(secret("123")), false).unwrap());
    assert!(stage.engine.sftp.state(&"box".into()).is_none());
}

/// The helper holds the output of the stand-in open, as the helper of the
/// Windows port holds that of ssh, so no end of that output tells the engine
/// that ssh has gone: it sees that the process has.
fn a_question_goes_when_its_ssh_has_ended() {
    let stage = Stage::new("ended");
    let opening = stage.opening("box", &["orphan"], stage.ask(Some("me")));
    let question = stage.question("box", 0);
    assert_eq!((question.kind, question.text.as_str()), ("other", "Verification code: "));
    // nobody answers, and nobody gives the session up; ssh ends
    fs::write(stage.top.join("box.go"), b"").unwrap();
    let e = opening.join().unwrap().unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
    assert!(e.detail.as_deref().is_some_and(|d| d.contains("the program ended")), "{e}");
    assert_eq!(stage.engine.sftp.question(&"box".into(), 0, Duration::from_millis(10)), None);
    assert!(!stage.engine.sftp.answer(&"box".into(), question.id, Some(secret("123")), false).unwrap());
    assert!(stage.engine.sftp.state(&"box".into()).is_none());
}

fn a_session_that_is_asked_nothing_starts_as_before() {
    let stage = Stage::new("plain");
    stage.server_takes(WORD);
    stage.open("box", &[], None).unwrap();
    let seen = stage.seen("box");
    assert!(seen.contains(&"args -o BatchMode=yes -l me -s HOST sftp".to_string()), "{seen:?}");
    assert!(seen.contains(&"askpass -".to_string()) && seen.contains(&"require -".to_string()), "{seen:?}");
    // its own variables of that kind are not handed on either
    std::env::set_var("SSH_ASKPASS", "/connav-test-no-such/askpass");
    std::env::set_var("SSH_ASKPASS_REQUIRE", "force");
    assert!(stage.engine.sftp.close(&"box".into()));
    let _ = fs::remove_file(stage.top.join("box"));
    stage.open("box", &[], None).unwrap();
    std::env::remove_var("SSH_ASKPASS");
    std::env::remove_var("SSH_ASKPASS_REQUIRE");
    let seen = stage.seen("box");
    assert!(seen.contains(&"askpass -".to_string()) && seen.contains(&"require -".to_string()), "{seen:?}");
    // a session that asks, and has nobody to ask: the question fails, as today
    let e = stage.open("more", &["password"], None).unwrap_err();
    assert_eq!(e.code.as_str(), "not-connected", "{e}");
}

// ---------------------------------------------------------------------------
// the stand-in for ssh
// ---------------------------------------------------------------------------

mod stand_in {
    use std::io::{Read, Write};
    use std::process::{Command, Stdio};

    fn note_to(notes: &str, line: String) {
        let mut file = std::fs::OpenOptions::new().create(true).append(true).open(notes).expect("the notes of the stand-in");
        writeln!(file, "{line}").unwrap();
    }

    /// What a program started as an askpass program gives: the answer up to
    /// the first line end, None for a status other than 0 (`readpass.c`,
    /// `ssh_askpass`).
    fn asked_of(helper: &std::ffi::OsStr, prompt: &str, token: Option<&str>) -> Option<String> {
        let mut command = Command::new(helper);
        command.arg(prompt).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
        if let Some(token) = token {
            command.env("CONNAV_ASKPASS_TOKEN", token);
        }
        let out = command.output().ok()?;
        let said = String::from_utf8_lossy(&out.stdout).into_owned();
        out.status.success().then(|| said.split(['\r', '\n']).next().unwrap_or("").to_string())
    }

    /// The first byte the channel of this process answers to a request with
    /// its token, made by the stand-in itself: `+`, `-`, or a word for
    /// "nobody is there".
    fn direct(prompt: &str) -> String {
        let (Ok(channel), Ok(token)) = (std::env::var("CONNAV_ASKPASS_CHANNEL"), std::env::var("CONNAV_ASKPASS_TOKEN")) else { return "none".to_string() };
        let request = format!("connav-askpass 1\n{token}\n\n{}\n{prompt}", prompt.len());
        #[cfg(windows)]
        let stream = {
            let mut tries = 0;
            loop {
                match std::fs::OpenOptions::new().read(true).write(true).open(&channel) {
                    Ok(pipe) => break Some(pipe),
                    // ERROR_PIPE_BUSY: the client before this one is let go
                    Err(e) if e.raw_os_error() == Some(231) && tries < 500 => {
                        tries += 1;
                        std::thread::sleep(std::time::Duration::from_millis(10));
                    }
                    Err(_) => break None,
                }
            }
        };
        #[cfg(unix)]
        let stream = std::os::unix::net::UnixStream::connect(&channel).ok();
        let Some(mut stream) = stream else { return "gone".to_string() };
        let mut one = [0u8; 1];
        match stream.write_all(request.as_bytes()).and_then(|()| stream.read_exact(&mut one)) {
            Ok(()) => char::from(one[0]).to_string(),
            Err(_) => "silent".to_string(),
        }
    }

    /// `<notes> <script> <takes> <the arguments of ssh>`. `notes`: the file
    /// it writes down what it saw. `script`: what it asks, with commas:
    /// `orphan` (the stand-in asks for a code and ends without waiting for
    /// the helper, which has its output),
    /// `password`, `hostkey`, `code`, `forged` (the question for the
    /// password, by a helper that has another token);
    /// `password-refused` (the question for the password, and whatever comes
    /// is not taken); `marked` and `marked-code` (what a server asks, as an
    /// ssh from 8.5 on shows it: the words of ssh for the password, and a
    /// code that lets in when it is the word in `takes`); `unmarked` and
    /// `unmarked-key` (the same words of ssh as an ssh before 8.5 shows
    /// them when a server sends them: without a mark); `linger` (it does
    /// not end, whatever happens to its input); `late` (once the session is
    /// open and the test says so, it asks again). `takes`: a file with the
    /// password it lets in with. For as long as it lives it holds a lock on
    /// the file `<notes>.alive`.
    pub fn run(args: &[String]) {
        let (notes, script, takes, ssh) = (&args[0], &args[1], &args[2], &args[3..]);
        let note = |line: String| note_to(notes, line);
        // (opened to write, not to append: Windows locks a file only through
        // a handle that may read or write it)
        let alive = std::fs::OpenOptions::new().create(true).truncate(false).write(true).open(format!("{notes}.alive")).expect("the mark of the stand-in");
        alive.lock().expect("the mark of the stand-in");
        let env = |name: &str| std::env::var(name).unwrap_or_else(|_| "-".to_string());
        note(format!("args {}", ssh.join(" ")));
        note(format!("askpass {}", env("SSH_ASKPASS")));
        note(format!("require {}", env("SSH_ASKPASS_REQUIRE")));
        note(format!("channel {}", env("CONNAV_ASKPASS_CHANNEL")));
        note(format!("token {}", env("CONNAV_ASKPASS_TOKEN")));
        let user = ssh.iter().position(|a| a == "-l").map_or("you", |at| ssh[at + 1].as_str());
        let host = ssh.iter().position(|a| a == "-s").map_or("?", |at| ssh[at + 1].as_str()).to_lowercase();
        let batch = ssh.iter().any(|a| a == "BatchMode=yes");
        let takes = std::fs::read_to_string(takes).unwrap_or_default();
        let mut let_in = script.is_empty();
        for step in script.split(',').filter(|s| !s.is_empty() && *s != "late") {
            if step == "linger" {
                note("lingers".to_string());
                loop {
                    std::thread::sleep(std::time::Duration::from_secs(1));
                }
            }
            let prompt = match step {
                "password" | "forged" | "password-refused" | "unmarked" => format!("{user}@{host}'s password: "),
                "unmarked-key" => "Enter passphrase for key '/keys/id one': ".to_string(),
                "marked" => format!("({user}@{host}) {user}@{host}'s password: "),
                "marked-code" => format!("({user}@{host}) Verification code: "),
                "hostkey" => format!(
                    "The authenticity of host '{host} (192.0.2.7)' can't be established.\nED25519 key fingerprint is SHA256:wJbPnEoWTD1LOc0mRbNIevf0LSSzBXZsO6xD6yfOi8Y.\nThis key is not known by any other names.\nAre you sure you want to continue connecting (yes/no/[fingerprint])? "
                ),
                _ => "Verification code: ".to_string(),
            };
            // (`readpass.c`: with `BatchMode` ssh asks nothing; without a
            // helper it has nobody to ask)
            let helper = std::env::var_os("SSH_ASKPASS").filter(|_| !batch);
            if step == "orphan" {
                let helper = helper.expect("a helper");
                let started = Command::new(helper).arg(&prompt).stdin(Stdio::null()).stdout(Stdio::inherit()).stderr(Stdio::null()).spawn();
                note(format!("orphan {}", started.is_ok()));
                // it ends when the test says so: when the question is there
                while !std::path::Path::new(&format!("{notes}.go")).exists() {
                    std::thread::sleep(std::time::Duration::from_millis(10));
                }
                std::process::exit(255);
            }
            let forged = "f".repeat(64);
            let answer = helper.and_then(|helper| asked_of(&helper, &prompt, (step == "forged").then_some(forged.as_str())));
            match &answer {
                Some(answer) => {
                    // its own arguments and variables never hold the answer
                    let leak = std::env::args().any(|a| a.contains(answer.as_str())) || std::env::vars_os().any(|(_, v)| v.to_string_lossy().contains(answer.as_str()));
                    note(if leak && answer.len() > 3 { format!("leak {step}") } else { "clean".to_string() });
                    note(format!("asked {step} answer {answer}"));
                }
                None => note(format!("asked {step} none")),
            }
            match (step, answer.as_deref()) {
                ("hostkey", Some("yes")) => {}
                ("hostkey", _) => {
                    eprintln!("Host key verification failed.");
                    std::process::exit(255);
                }
                ("password" | "marked-code", Some(word)) if word == takes => {
                    let_in = true;
                    break;
                }
                _ => {}
            }
        }
        if !let_in {
            eprintln!("{user}@{host}: Permission denied (publickey,password,keyboard-interactive).");
            std::process::exit(255);
        }
        if script.split(',').any(|step| step == "late") {
            // The session is open. When the test says so, a question as ssh
            // asks one about a new key of the host: with the helper, and by
            // the stand-in itself, which has the token.
            let (notes, host) = (notes.clone(), host.clone());
            std::thread::spawn(move || {
                while !std::path::Path::new(&format!("{notes}.go")).exists() {
                    std::thread::sleep(std::time::Duration::from_millis(10));
                }
                let prompt = format!("The server has updated its host keys for {host}.\nAccept updated hostkeys? (yes/no): ");
                note_to(&notes, format!("late channel {}", direct(&prompt)));
                let answer = std::env::var_os("SSH_ASKPASS").and_then(|helper| asked_of(&helper, &prompt, None));
                note_to(&notes, match answer {
                    Some(answer) => format!("asked late answer {answer}"),
                    None => "asked late none".to_string(),
                });
            });
        }
        serve();
    }

    /// As much of SFTP as a session needs to open: the version answer, and
    /// `/` as the answer to every question for a path.
    fn serve() {
        let (mut input, mut output) = (std::io::stdin().lock(), std::io::stdout().lock());
        loop {
            let mut head = [0u8; 4];
            if input.read_exact(&mut head).is_err() {
                return;
            }
            let mut body = vec![0u8; u32::from_be_bytes(head) as usize];
            if body.is_empty() || input.read_exact(&mut body).is_err() {
                return;
            }
            let mut answer = Vec::new();
            match body[0] {
                // SSH_FXP_INIT -> SSH_FXP_VERSION 3
                1 => answer.extend([2, 0, 0, 0, 3]),
                // SSH_FXP_REALPATH -> SSH_FXP_NAME: one name, "/", no attributes
                16 => {
                    answer.push(104);
                    answer.extend(&body[1..5]);
                    answer.extend(1u32.to_be_bytes());
                    for _ in 0..2 {
                        answer.extend(1u32.to_be_bytes());
                        answer.push(b'/');
                    }
                    answer.extend(0u32.to_be_bytes());
                }
                // anything else -> SSH_FXP_STATUS, SSH_FX_OP_UNSUPPORTED
                _ => {
                    answer.push(101);
                    answer.extend(&body[1..5]);
                    answer.extend(8u32.to_be_bytes());
                    answer.extend(0u32.to_be_bytes());
                    answer.extend(0u32.to_be_bytes());
                }
            }
            let framed = [&(answer.len() as u32).to_be_bytes()[..], &answer[..]].concat();
            if output.write_all(&framed).and_then(|()| output.flush()).is_err() {
                return;
            }
        }
    }
}

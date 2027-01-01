//! A synchronise whose right side is a server, for the tests of each kind of
//! server. The entries of a server have no numbers: what an entry is there is
//! told by its kind, its size, its time and the text of a link.

// (each of the three test programs uses a part of it)
#![allow(dead_code)]

use std::fs;
use std::path::Path;
use std::time::{Duration, Instant};

use connav_core::compare::{Rule, Rules};
use connav_core::events::Value;
use connav_core::jobs::{Kind, LogLine, Spec, State, Summary};
use connav_core::listing::{Cell, Found, Listing, ListingOptions};
use connav_core::ops::Options;
use connav_core::provider::{open_dir_checked, Attrs, Control};
use connav_core::{Allowed, Engine, Location};

const PATIENCE: Duration = Duration::from_secs(120);

/// What a panel shows of an entry of a server: its owner, its group and the
/// rights of the account.
pub type Whose = (String, String, Option<(&'static str, u32)>);

/// `Whose` as it is at this moment.
pub fn whose_now(listing: &Listing, name: &str) -> Whose {
    let Found::At(row) = listing.index_of(&name.into()) else { panic!("{name} is not there") };
    let cell = |column: &str| match listing.cell(row, column) {
        Cell::Text(text) => text.to_string_lossy(),
        other => panic!("{column}: {other:?}"),
    };
    (cell("owner"), cell("group"), listing.rights(row).map(|r| (r.class.as_str(), r.bits)))
}

pub fn settle(listing: &Listing) {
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
}

pub fn listing(engine: &Engine, folder: &Location) -> Listing {
    let listing = engine.listing(folder, ListingOptions::default()).expect("a listing");
    settle(&listing);
    listing
}

/// `Whose` when all that was asked for is there.
pub fn whose(engine: &Engine, folder: &Location, name: &str) -> Whose {
    let listing = listing(engine, folder);
    whose_now(&listing, name);
    settle(&listing);
    whose_now(&listing, name)
}

/// The commands of a host about its accounts: the files `passwd`, `group` and
/// `id` in `folder` are what they write, `file-passwd` and `file-group` the two
/// files of the host. Each that is asked is a line of the file `asked`. None:
/// it is another command.
pub fn told(folder: &Path, script: &str) -> Option<Vec<u8>> {
    let all = [("{ getent passwd &", "passwd"), ("{ getent group &", "group"), ("{ id &", "id"), ("[ -f /etc/passwd ]", "file-passwd"), ("[ -f /etc/group ]", "file-group")];
    let (_, file) = all.into_iter().find(|(start, _)| script.starts_with(start))?;
    let mut log = fs::OpenOptions::new().append(true).create(true).open(folder.join("asked")).expect("the log");
    std::io::Write::write_all(&mut log, format!("{file}\n").as_bytes()).expect("the log");
    Some(fs::read(folder.join(file)).unwrap_or_default())
}

/// What `told` was asked.
pub fn asked(folder: &Path) -> Vec<String> {
    fs::read_to_string(folder.join("asked")).unwrap_or_default().lines().map(String::from).collect()
}

/// `--names <folder>`: a shell of a host that is asked for nothing else.
pub fn names_shell(folder: &Path) {
    use std::io::{BufRead, Write};
    let (mut input, mut out) = (std::io::stdin().lock(), std::io::stdout().lock());
    let mut line = String::new();
    while input.read_line(&mut line).is_ok_and(|n| n > 0) {
        let mut halves: Vec<&str> = line.split_whitespace().rev().take(2).collect();
        halves.reverse();
        let mark = halves.concat();
        let body = match line.strip_prefix("e=$( { ") {
            Some(script) => Some(told(folder, script).unwrap_or_else(|| panic!("a command that is not known: {script}"))),
            None => line.starts_with("printf ").then(Vec::new),
        };
        if let Some(body) = body {
            out.write_all(&[&body[..], format!("\n{mark} 0\n\n{mark}\n").as_bytes()].concat()).expect("the output");
            out.flush().expect("the output");
        }
        line.clear();
    }
}

/// A job at its end, the steps of its plan ("delete old") in the order of their
/// texts, and what the plan left out.
pub struct Done {
    pub steps: Vec<String>,
    pub left_out: Vec<String>,
    pub summary: Summary,
    pub log: Vec<LogLine>,
}

impl Done {
    pub fn lines(&self) -> Vec<String> {
        self.log.iter().map(|l| format!("{} {} {:?}", l.code, l.path.to_string_lossy(), l.detail)).collect()
    }

    /// Every step was done.
    pub fn fine(&self) {
        let (s, c) = (&self.summary, &self.summary.counters);
        assert_eq!((s.state, c.errors, c.skipped, self.log.len()), (State::Done, 0, 0, 0), "{:?} {:?}", self.lines(), s.error);
    }

    /// The code and the last name of each line of the log, sorted (a server lists
    /// in any order).
    pub fn codes(&self) -> Vec<String> {
        let mut codes: Vec<String> = self.log.iter().map(|l| format!("{} {}", l.code, l.path.to_string_lossy().rsplit(['/', '\\']).next().unwrap_or_default())).collect();
        codes.sort();
        codes
    }
}

fn ended(engine: &Engine, id: u64) -> Summary {
    let began = Instant::now();
    loop {
        let _ = engine.poll();
        let summary = engine.jobs.get(id).expect("the job");
        if let Some(question) = &summary.question {
            panic!("the job asks {} {} about {}", question.kind, question.code, question.path.to_string_lossy());
        }
        if summary.state.ended() {
            return summary;
        }
        assert!(began.elapsed() < PATIENCE, "the job does not end");
        std::thread::sleep(Duration::from_millis(2));
    }
}

/// Compares the two places and makes the right one as the left one. `between` is
/// called when the plan is made and before it is run.
pub fn mirror(engine: &Engine, places: [&Location; 2], rules: &[(&str, Value)], between: impl FnOnce()) -> Done {
    let pairs = |all: &[(&str, Value)]| all.iter().map(|(key, value)| (key.to_string(), value.clone())).collect::<Vec<_>>();
    let rules = Rules::parse(&pairs(rules), false).expect("the rules");
    let id = engine.compare_start(places.map(Location::clone), [Allowed::none(), Allowed::none()], rules).expect("the compare starts");
    let compared = ended(engine, id);
    assert_eq!((compared.state, compared.counters.errors), (State::Done, 0), "{:?}", compared.error);
    let info = engine.sync_plan(id, Rule::Mirror(1), None).expect("a plan");
    let plan = engine.plan(info.id).expect("the plan");
    let [steps, left_out] = [false, true].map(|out| {
        let mut rows: Vec<String> = plan.rows(0, usize::MAX, out).iter().map(|row| format!("{} {}", row.what, row.path.to_string_lossy())).collect();
        rows.sort();
        rows
    });
    between();
    let options = Options::parse(&pairs(&[("trash", Value::Bool(false)), ("errors", Value::Text("skip".into()))])).expect("the options");
    let job = engine.sync_run(info.id, options).expect("the plan runs");
    let summary = ended(engine, job);
    engine.compare_forget(id);
    Done { steps, left_out, summary, log: engine.jobs.log(job, 0, 1000).unwrap_or_default() }
}

/// Every entry below `folder`, with what a file or a link holds.
pub fn tree(folder: &Path) -> Vec<String> {
    let mut out = Vec::new();
    let mut todo = vec![folder.to_path_buf()];
    while let Some(at) = todo.pop() {
        for entry in fs::read_dir(&at).expect("the folder") {
            let path = entry.unwrap().path();
            let name = path.strip_prefix(folder).unwrap().to_string_lossy().replace('\\', "/");
            let kind = fs::symlink_metadata(&path).unwrap().file_type();
            if kind.is_symlink() {
                out.push(format!("{name} -> {}", fs::read_link(&path).unwrap().display()));
            } else if kind.is_dir() {
                out.push(format!("{name}/"));
                todo.push(path);
            } else {
                out.push(format!("{name}: {}", fs::read_to_string(&path).unwrap()));
            }
        }
    }
    out.sort();
    out
}

/// One folder by two ways, given as two locations: a move from one to the other
/// that replaces what is there finds each entry itself and leaves it, and a move
/// to another name does what it says. `look`: what is in the folder, which has the
/// files `f` and `g`, the folder `sub` with files in it, and the empty folder
/// `empty`. `how`: the answers for what is there that the servers know.
pub fn onto_itself(engine: &Engine, ways: [&Location; 2], how: &[&str], look: &dyn Fn() -> Vec<String>) {
    let was = look();
    let moved = |kind: Kind, from: &Location, names: &[&str], to: &Location, options: &[(&str, Value)]| {
        let pairs: Vec<(String, Value)> = options.iter().map(|(key, value)| (key.to_string(), value.clone())).collect();
        let sources = names.iter().map(|name| from.join(&(*name).into()).unwrap()).collect();
        let id = engine.jobs.submit(Spec::new(kind, sources, Some(to.clone()), Options::parse(&pairs).expect("the options"))).expect("the job is taken");
        let summary = ended(engine, id);
        assert_eq!((summary.state, summary.counters.errors), (State::Done, 0), "{:?}", summary.error);
        engine.jobs.log(id, 0, 1000).unwrap_or_default().iter().map(|l| l.code.clone()).collect::<Vec<_>>()
    };
    for [from, to] in [ways, [ways[1], ways[0]]] {
        for exists in how {
            let exists = [("exists", Value::Text((*exists).into()))];
            assert_eq!(moved(Kind::Move, from, &["f", "sub", "empty"], to, &exists), ["same-file"; 3], "{exists:?}");
            assert_eq!(look(), was, "{exists:?}");
        }
    }
    // `g` becomes `f` and back again, each time over what has the name
    let over = |name: &str| [("exists", Value::Text("overwrite".into())), ("name", Value::Text(name.into()))];
    assert!(moved(Kind::Copy, ways[0], &["f"], ways[0], &over("copy")).is_empty());
    assert!(moved(Kind::Move, ways[0], &["copy"], ways[1], &over("g")).is_empty());
    let now = look();
    assert_eq!(now.len(), was.len(), "{now:?}");
    let text = |lines: &[String], name: &str| lines.iter().find_map(|line| line.strip_prefix(&format!("{name}: ")).map(String::from)).expect("the file");
    assert_eq!((text(&now, "g"), text(&now, "f")), (text(&was, "f"), text(&was, "f")));
}

/// The folder at `base` has `a/b` with the files `f` and `g`. `swap(true)` puts
/// something else in the place of `a`, `swap(false)` puts it back: between the two
/// nothing is taken away by a job that has `a/b` open.
pub fn on_the_way(engine: &Engine, base: &Location, swap: &dyn Fn(bool)) {
    let ctl = Control::new();
    let (provider, path) = engine.shared().resolve(base).expect("a provider");
    let root = open_dir_checked(&provider, &path, &Allowed::none(), &ctl).expect("the folder");
    let open = root.open_dir(&"a".into(), false, &ctl).and_then(|a| a.open_dir(&"b".into(), false, &ctl)).expect("the folder below");
    let (f, g, h) = ("f".into(), "g".into(), "h".into());
    let was = open.stat(&f, false, &ctl).unwrap().stat.unwrap();
    swap(true);
    let attrs = Attrs { mtime_ns: Some(1_500_000_000_000_000_000), ..Attrs::default() };
    let attrs = [open.set_attrs(&f, &attrs, false, &ctl), open.set_own_attrs(&attrs, &ctl)];
    let tried = [open.remove(&f, &ctl), open.rmdir(&f, &ctl), open.rename_to(&f, &*open, &h, false, &ctl), open.check_place(&ctl)];
    let tried: Vec<_> = tried.into_iter().chain(attrs).collect();
    for (n, tried) in tried.iter().enumerate() {
        let e = tried.as_ref().expect_err("it is another folder");
        assert_eq!(e.code.as_str(), "changed", "{n} {e}");
        assert!(e.detail.as_ref().is_some_and(|why| why.contains("/a is not the folder")), "{n} {e}");
    }
    swap(false);
    open.remove_same(&f, &was, &ctl).unwrap();
    open.rename_to(&g, &*open, &h, false, &ctl).unwrap();
    let mut names = Vec::new();
    open.list(&ctl, &mut |entry| {
        names.push(entry.name.to_string_lossy());
        Ok(())
    })
    .unwrap();
    assert_eq!(names, ["h"]);
}

/// `on_the_way` in the folder `served` of this machine, which the server shows at
/// `there`. What takes the place of the folder: a link to one that has the same in
/// it, or a file where the stand-in makes no links.
pub fn on_the_way_here(engine: &Engine, served: &Path, there: &Location) {
    let top = served.join("way");
    for folder in ["a/b", "far/b"] {
        fs::create_dir_all(top.join(folder)).unwrap();
        for name in ["f", "g"] {
            fs::write(top.join(folder).join(name), "alike").unwrap();
        }
    }
    let (a, aside) = (top.join("a"), top.join("aside"));
    on_the_way(engine, &there.join(&"way".into()).unwrap(), &|out| {
        if !out {
            fs::remove_file(&a).unwrap();
            return fs::rename(&aside, &a).unwrap();
        }
        fs::rename(&a, &aside).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink("far", &a).unwrap();
        #[cfg(not(unix))]
        fs::write(&a, "a file").unwrap();
    });
    assert_eq!(tree(&top.join("far")), ["b/", "b/f: alike", "b/g: alike"]);
    fs::remove_dir_all(top).unwrap();
}

/// The folder `mine` of this machine could be a mount of the server, which shows
/// `theirs` at `there`: a file on the server with the size and the time of the one
/// that is moved is not replaced, and nothing is added to it.
pub fn may_be_a_mount(engine: &Engine, mine: &Path, theirs: &Path, there: &Location) {
    let from = Location::local(&connav_core::Text::from_os(mine.as_os_str())).unwrap().join(&"f".into()).unwrap();
    let moved = |exists: &str| {
        let options = Options::parse(&[("exists".to_string(), Value::Text(exists.into()))]).expect("the options");
        let id = engine.jobs.submit(Spec::new(Kind::Move, vec![from.clone()], Some(there.clone()), options)).expect("the job is taken");
        let summary = ended(engine, id);
        assert_eq!((summary.state, summary.counters.errors), (State::Done, 0), "{:?}", summary.error);
        engine.jobs.log(id, 0, 1000).unwrap_or_default().iter().map(|l| (l.code.clone(), l.detail.clone().unwrap_or_default())).collect::<Vec<_>>()
    };
    let time = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_600_000_001);
    for (folder, text) in [(mine, "mine"), (theirs, "them")] {
        fs::create_dir(folder).unwrap();
        fs::write(folder.join("f"), text).unwrap();
        fs::OpenOptions::new().write(true).open(folder.join("f")).unwrap().set_modified(time).unwrap();
    }
    for (exists, why) in [("overwrite", "the size and the time of the source"), ("append", "does not say"), ("resume", "does not say")] {
        let lines = moved(exists);
        assert!(lines.len() == 1 && lines[0].0 == "same-file" && lines[0].1.contains(why), "{exists} {lines:?}");
        assert_eq!((tree(mine), tree(theirs)), (vec!["f: mine".to_string()], vec!["f: them".to_string()]), "{exists}");
    }
    // another size is another file
    fs::write(mine.join("f"), "a longer one").unwrap();
    assert_eq!(moved("overwrite"), []);
    assert_eq!((tree(mine), tree(theirs)), (vec![], vec!["f: a longer one".to_string()]));
}

/// A file is to take the place of the folder `x` at `there`, and the server refuses
/// the last bytes of one longer than 20: the folder stays with what is in it, and
/// one that fits takes its place. `look`: what the server has, with its lengths.
pub fn a_folder_stays(engine: &Engine, side: &Path, there: &Location, why: &str, look: &dyn Fn() -> Vec<String>) {
    let left = side.join("no-room");
    fs::create_dir(&left).unwrap();
    let here = Location::local(&connav_core::Text::from_os(left.as_os_str())).unwrap();
    let was = look();
    assert!(was.iter().any(|entry| entry.contains("x/in")), "{was:?}");
    for (text, codes) in [("the last bytes have no room", vec![format!("{why} x")]), ("it fits", Vec::new())] {
        fs::write(left.join("x"), text).unwrap();
        let done = mirror(engine, [&here, there], &[], || {});
        assert_eq!((done.steps.clone(), done.codes()), (vec!["copy x".to_string(), "delete x".into()], codes.clone()), "{:?}", done.lines());
        assert_eq!((done.summary.state, look() == was), (State::Done, !codes.is_empty()), "{:?}", look());
    }
    assert!(!look().iter().any(|entry| entry.contains("x/in") || entry.contains(".connav-")), "{:?}", look());
}

/// Puts into `folder` what `onto_itself` asks for.
pub fn for_itself(folder: &Path) {
    fs::create_dir_all(folder.join("sub/deep")).unwrap();
    fs::create_dir(folder.join("empty")).unwrap();
    for (name, text) in [("f", "the only one"), ("g", "another"), ("sub/in", "in"), ("sub/deep/in", "deep")] {
        fs::write(folder.join(name), text).unwrap();
    }
}

/// Files and folders: `side` is a folder of this machine for the test, `served`
/// the one the server shows, and `there` its location.
pub fn files(engine: &Engine, side: &Path, served: &Path, there: &Location) {
    let (left, right) = (side.join("sync"), served.join("sync"));
    let there = &there.join(&"sync".into()).unwrap();
    let here = Location::local(&connav_core::Text::from_os(left.as_os_str())).unwrap();
    for folder in ["new", "both"] {
        fs::create_dir_all(left.join(folder)).unwrap();
    }
    for folder in ["both", "old/deep"] {
        fs::create_dir_all(right.join(folder)).unwrap();
    }
    fs::write(left.join("new/in"), "a new file").unwrap();
    fs::write(left.join("changed"), "the new text").unwrap();
    fs::write(right.join("changed"), "old").unwrap();
    fs::write(left.join("both/changed"), "the new text").unwrap();
    fs::write(right.join("both/changed"), "old").unwrap();
    fs::write(right.join("gone"), "it goes").unwrap();
    fs::write(right.join("both/gone"), "it goes, too").unwrap();
    fs::write(right.join("old/f"), "f").unwrap();
    fs::write(right.join("old/deep/g"), "g").unwrap();
    let steps = ["copy new/in", "delete both/gone", "delete gone", "delete old", "folder new", "replace both/changed", "replace changed"];
    for verify in [false, true] {
        if verify {
            fs::write(right.join("gone"), "once more").unwrap();
            fs::write(left.join("changed"), "a third text of the file").unwrap();
        }
        let done = mirror(engine, [&here, there], &[("verify", Value::Bool(verify))], || {});
        done.fine();
        assert_eq!(done.steps, if verify { vec!["delete gone", "replace changed"] } else { steps.to_vec() });
        assert_eq!(tree(&right), tree(&left));
    }
    // a file that is another one by the run stays, and the folder it is in
    fs::create_dir(right.join("old")).unwrap();
    fs::write(right.join("old/f"), "f").unwrap();
    fs::write(right.join("gone"), "it stays").unwrap();
    let done = mirror(engine, [&here, there], &[], || {
        fs::write(right.join("gone"), "somebody wrote it").unwrap();
        fs::write(right.join("old/other"), "it came").unwrap();
    });
    assert_eq!((done.steps.clone(), done.codes()), (vec!["delete gone".to_string(), "delete old".into()], vec!["changed gone".to_string(), "changed old".into()]), "{:?}", done.lines());
    assert_eq!(fs::read_to_string(right.join("gone")).unwrap(), "somebody wrote it");
    assert_eq!(tree(&right.join("old")), ["f: f", "other: it came"]);
    // a move back: what was copied leaves the server
    let back = side.join("back");
    fs::create_dir(&back).unwrap();
    let to = Location::local(&connav_core::Text::from_os(back.as_os_str())).unwrap();
    let want = tree(&right);
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![there.clone()], Some(to), Options::default())).expect("the job is taken");
    let moved = ended(engine, id);
    let lines: Vec<String> = engine.jobs.log(id, 0, 1000).unwrap_or_default().iter().map(|l| format!("{} {}", l.code, l.path.to_string_lossy())).collect();
    assert_eq!((moved.state, moved.counters.errors, moved.counters.skipped), (State::Done, 0, 0), "{lines:?} {:?}", moved.error);
    assert_eq!(tree(&back.join("sync")), want);
    assert!(!right.exists());
    on_the_way_here(engine, served, &there.parent().expect("the folder above"));
    // the server beside the folder it shows
    let bag = served.join("bag");
    for_itself(&bag);
    let there = there.parent().expect("the folder above").join(&"bag".into()).unwrap();
    let here = Location::local(&connav_core::Text::from_os(bag.as_os_str())).unwrap();
    onto_itself(engine, [&here, &there], &["overwrite"], &|| tree(&bag));
    let there = there.parent().expect("the folder above");
    may_be_a_mount(engine, &side.join("alike"), &served.join("alike"), &there.join(&"alike".into()).unwrap());
}

/// Links that count as themselves, as `files`.
#[cfg(unix)]
pub fn links(engine: &Engine, side: &Path, served: &Path, there: &Location) {
    use std::os::unix::fs::symlink;
    let (left, right) = (side.join("sync-links"), served.join("sync-links"));
    let there = &there.join(&"sync-links".into()).unwrap();
    let here = Location::local(&connav_core::Text::from_os(left.as_os_str())).unwrap();
    // what the links lead to is beside the two folders, and stays as it is
    let far = served.join("far");
    fs::create_dir(&far).unwrap();
    fs::write(far.join("f"), "far away").unwrap();
    fs::create_dir(&left).unwrap();
    fs::create_dir_all(right.join("old")).unwrap();
    symlink("../far", left.join("new")).unwrap();
    // a link that is moved onto one with its text, which can be itself: it stays
    symlink("../far", left.join("moved")).unwrap();
    symlink("../far", right.join("moved")).unwrap();
    let options = Options::parse(&[("exists".to_string(), Value::Text("overwrite".into()))]).unwrap();
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![here.join(&"moved".into()).unwrap()], Some(there.clone()), options)).expect("the job is taken");
    assert_eq!(ended(engine, id).counters.errors, 0);
    assert_eq!(engine.jobs.log(id, 0, 10).unwrap_or_default().iter().map(|l| l.code.clone()).collect::<Vec<_>>(), ["same-file"]);
    for folder in [&left, &right] {
        fs::remove_file(folder.join("moved")).expect("the link is there");
    }
    symlink("../far", left.join("other")).unwrap();
    symlink("../far/f", right.join("other")).unwrap();
    symlink("../far", right.join("gone")).unwrap();
    symlink("../far", right.join("old/link")).unwrap();
    symlink("../far", left.join("alike")).unwrap();
    symlink("../far", right.join("alike")).unwrap();
    // a link in the place of a file, and of a folder
    symlink("../far", left.join("for-file")).unwrap();
    fs::write(right.join("for-file"), "a file").unwrap();
    let copy = [("links", Value::Text("copy".into()))];
    let done = mirror(engine, [&here, there], &copy, || {});
    done.fine();
    let want = ["delete for-file", "delete old", "delete-link gone", "make-link for-file", "make-link new", "replace-link other"];
    assert_eq!((done.steps.iter().map(String::as_str).collect::<Vec<_>>(), done.left_out.len()), (want.to_vec(), 0));
    // (and nothing has a private name)
    assert_eq!(tree(&right), tree(&left));
    assert_eq!(tree(&right), ["alike -> ../far", "for-file -> ../far", "new -> ../far", "other -> ../far"]);
    assert_eq!(tree(&far), ["f: far away"]);
    // the links get another text between the compare and the run, as long as
    // the one before: they stay
    fs::remove_file(left.join("other")).unwrap();
    symlink("a text of its own", left.join("other")).unwrap();
    symlink("../far", right.join("gone")).unwrap();
    let done = mirror(engine, [&here, there], &copy, || {
        for name in ["other", "gone"] {
            fs::remove_file(right.join(name)).unwrap();
            symlink("../faz", right.join(name)).unwrap();
        }
    });
    assert_eq!((done.steps.clone(), done.codes()), (vec!["delete-link gone".to_string(), "replace-link other".into()], vec!["changed gone".to_string(), "changed other".into()]), "{:?}", done.lines());
    assert_eq!(tree(&right), ["alike -> ../far", "for-file -> ../far", "gone -> ../faz", "new -> ../far", "other -> ../faz"]);
    assert_eq!(tree(&far), ["f: far away"]);
}

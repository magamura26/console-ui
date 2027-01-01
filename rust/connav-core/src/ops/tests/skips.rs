//! Tests of what a job leaves out because of an answer: a name the
//! destination does not take is the `name` question, wherever the refusal
//! comes from, and every entry that an answer leaves out has its line in
//! the log.

use super::archives::job;
use super::*;
use crate::archive::tests::{inside, zip_of, zm};
use crate::jobs::LOG_KEEP;

/// The log as (code, last name of the location).
fn lines(engine: &Engine, id: u64) -> Vec<(String, String)> {
    let last = |path: &Text| path.to_string_lossy().rsplit(['/', '\\']).next().unwrap_or_default().to_string();
    engine.jobs.log(id, 0, 10_000).expect("the job is known").into_iter().map(|l| (l.code, last(&l.path))).collect()
}

/// Members of an archive whose names the folder they are unpacked into does
/// not take: a name that is too long for any system, and on Windows the
/// characters it keeps for itself. Each is the `name` question, which takes
/// another name; no `error` question, which could only try again.
#[test]
fn a_member_name_the_destination_does_not_take_is_asked_about() {
    let t = TempTree::new("skips-member");
    let engine = Engine::new();
    t.dir("out");
    let mut bad = vec!["n".repeat(300)];
    if cfg!(windows) {
        bad.extend(["a?b", "s*r", "q\"t", "l<t", "g>t", "p|e", "c\u{1}l"].map(String::from));
    }
    let mut members: Vec<_> = bad.iter().map(|name| zm(&format!("d/{name}"), b"x")).collect();
    members.push(zm("d/ok", b"ok"));
    t.file("w.zip", &zip_of(&members));
    let unpack = |o: Options| job(Kind::Copy, vec![inside(&t, "w.zip", "d")], Some(loc(&t, "out")), o);
    let id = engine.jobs.submit(unpack(Options::default())).unwrap();
    // the first gets another name; the others are left out by one answer
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str(), q.other.clone()), ("name", "invalid-name", Some(t.path("out/d"))), "{q:?}");
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("given"))).unwrap());
    if bad.len() > 1 {
        let q = answer(&engine, id, "skip", true);
        assert_eq!((q.kind, q.code.as_str()), ("name", "invalid-name"), "{q:?}");
    }
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped as usize), (State::Done, 0, bad.len() - 1), "{:?}", lines(&engine, id));
    assert_eq!(tree(&t, "out"), ["d/", "d/given", "d/ok"]);
    assert_eq!(log(&engine, id), vec!["invalid-name"; bad.len() - 1]);
    // with nobody to ask: left out, each with its line, and no error
    fs::remove_dir_all(t.native("out/d")).unwrap();
    let s = done(&engine, unpack(opts(&[("names", word("skip"))])));
    assert_eq!((s.counters.errors, s.counters.skipped as usize), (0, bad.len()));
    assert_eq!(tree(&t, "out"), ["d/", "d/ok"]);
}

/// The destination refuses a name only when the entry is made (the look at
/// the name found nothing wrong): a file, a folder and a link each ask the
/// `name` question then, and the name that is given is used.
#[test]
fn a_name_that_is_refused_when_the_entry_is_made_is_asked_about() {
    let t = TempTree::new("skips-made");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    breaks.lock().unwrap().push("bad-name");
    t.dir("src");
    t.dir("src/d%r");
    t.file("src/a%b", b"file");
    t.file("src/d%r/in", b"in");
    t.file("src/z%z", b"z");
    t.dir("src/p%!q");
    t.dir("target");
    folder_link(&t, "target", "src/l%k");
    t.dir("dst");
    let sources = ["src/a%b", "src/d%r", "src/l%k"].map(|s| loc(&t, s)).to_vec();
    // (the last name comes after a plain skip: that answer is for one
    // name, and the next one is asked about)
    let mut all = sources.clone();
    all.push(loc(&t, "src/z%z"));
    let id = engine.jobs.submit(Spec::new(Kind::Copy, all, Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    for (from, given) in [("a%b", Some("ab")), ("d%r", Some("dr")), ("l%k", None), ("z%z", Some("zz"))] {
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str()), ("name", "invalid-name"), "{q:?}");
        assert!(q.path.to_string_lossy().ends_with(from), "{q:?}");
        match given {
            Some(name) => assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from(name))).unwrap()),
            None => assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap()),
        }
    }
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped), (State::Done, 0, 1), "{:?}", lines(&engine, id));
    assert_eq!(tree(&t, "dst"), ["ab", "dr/", "dr/in", "zz"]);
    assert_eq!((t.read("dst/ab"), t.read("dst/dr/in")), (b"file".to_vec(), b"in".to_vec()));
    assert_eq!(lines(&engine, id), [("invalid-name".to_string(), "l%k".to_string())]);
    // a name that is given and refused as well is asked about again
    let id = engine.jobs.submit(Spec::new(Kind::Copy, sources[..1].to_vec(), Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("still%bad"))).unwrap());
    let again = asked(&engine, id);
    assert!(again.id > q.id && again.kind == "name");
    assert!(engine.jobs.answer(id, again.id, "skip", true, None).unwrap());
    assert_eq!(end(&engine, id).counters.skipped, 1);
    // a job with nobody to ask leaves the entries out
    let s = done(&engine, Spec::new(Kind::Copy, sources.clone(), Some(Far::loc(&t, "dst")), opts(&[("names", word("skip"))])));
    assert_eq!((s.counters.errors, s.counters.skipped), (0, 3));
    assert_eq!(tree(&t, "dst"), ["ab", "dr/", "dr/in", "zz"]);
    // a refusal that names no entry is one of the name that was to be made
    let id = engine.jobs.submit(Spec::new(Kind::Copy, vec![loc(&t, "src/p%!q")], Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("name", "invalid-name"), "{q:?}");
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("pq"))).unwrap());
    assert_eq!(end(&engine, id).counters.skipped, 0);
    assert_eq!(tree(&t, "dst"), ["ab", "dr/", "dr/in", "pq/", "zz"]);
    // another refusal of the destination is the `error` question as before
    breaks.lock().unwrap().retain(|b| *b != "bad-name");
    breaks.lock().unwrap().push("mkdir");
    let id = engine.jobs.submit(Spec::new(Kind::Copy, sources[1..2].to_vec(), Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    let q = answer(&engine, id, "skip", false);
    assert_eq!((q.kind, q.code.as_str()), ("error", "permission"));
    assert_eq!(end(&engine, id).counters.errors, 1);
    // after "skip-all" to an error a name that is refused is an error like
    // the others: nothing more is asked
    breaks.lock().unwrap().push("bad-name");
    t.dir("src/plain");
    let both = vec![loc(&t, "src/plain"), loc(&t, "src/a%b")];
    let id = engine.jobs.submit(Spec::new(Kind::Copy, both, Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    assert_eq!(answer(&engine, id, "skip-all", false).kind, "error");
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped), (State::Done, 2, 0));
    assert_eq!(log(&engine, id), ["permission", "invalid-name"]);
}

/// Every entry an answer leaves out has one line in the log, with the code
/// `skipped` and the location of the source; it is no error.
#[test]
fn what_an_answer_leaves_out_is_in_the_log() {
    let t = TempTree::new("skips-log");
    let engine = Engine::new();
    for folder in ["src", "dst", "src/sub", "dst/sub"] {
        t.dir(folder);
    }
    for name in ["a", "b", "c", "old", "sub/in"] {
        t.file(&format!("src/{name}"), b"new");
        t.file(&format!("dst/{name}"), b"there");
    }
    t.dir("src/folder");
    t.file("dst/folder", b"a file where a folder comes");
    t.dir("target");
    folder_link(&t, "target", "src/link");
    t.file("dst/link", b"a file where a link comes");
    set_mtime(&t, "src/old", mtime_ns(&t, "dst/old") - 5_000_000_000);
    let sources: Vec<Location> = ["a", "b", "c", "folder", "link", "old", "sub"].iter().map(|s| loc(&t, &format!("src/{s}"))).collect();
    let copy = |o: Options| Spec::new(Kind::Copy, sources.clone(), Some(loc(&t, "dst")), o);
    let before = tree(&t, "dst");
    let all_skipped = |id: u64, s: &Summary| {
        assert_eq!((s.state, s.counters.errors, s.counters.skipped), (State::Done, 0, 7), "{:?}", lines(&engine, id));
        let want: Vec<(String, String)> = ["a", "b", "c", "folder", "link", "old", "in"].iter().map(|n| ("skipped".to_string(), n.to_string())).collect();
        assert_eq!(lines(&engine, id), want);
        assert_eq!(tree(&t, "dst"), before);
        assert_eq!(t.read("dst/a"), b"there");
    };
    // one answer for each, then one for all
    let id = engine.jobs.submit(copy(Options::default())).unwrap();
    for _ in 0..3 {
        assert_eq!(answer(&engine, id, "skip", false).kind, "exists");
    }
    answer(&engine, id, "skip", true);
    all_skipped(id, &end(&engine, id));
    // the option in place of a caller
    let id = engine.jobs.submit(copy(opts(&[("exists", word("skip"))]))).unwrap();
    all_skipped(id, &end(&engine, id));
    // "newer": the one that is older than what is there is left out, with
    // its line; so is a folder and a link, which nothing is appended to
    set_mtime(&t, "dst/a", mtime_ns(&t, "src/a") - 5_000_000_000);
    let id = engine.jobs.submit(Spec::new(Kind::Copy, vec![loc(&t, "src/a"), loc(&t, "src/old")], Some(loc(&t, "dst")), opts(&[("exists", word("newer"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.counters.errors, s.counters.skipped, s.counters.files_done), (0, 1, 1));
    assert_eq!(lines(&engine, id), [("skipped".to_string(), "old".to_string())]);
    assert_eq!(t.read("dst/a"), b"new");
    let id = engine.jobs.submit(Spec::new(Kind::Copy, vec![loc(&t, "src/link")], Some(loc(&t, "dst")), opts(&[("exists", word("append"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.skipped, 1);
    assert_eq!(lines(&engine, id), [("skipped".to_string(), "link".to_string())]);
    // a move keeps what it leaves out
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![loc(&t, "src/b")], Some(loc(&t, "dst")), opts(&[("exists", word("skip"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.skipped, 1);
    assert_eq!(lines(&engine, id), [("skipped".to_string(), "b".to_string())]);
    assert_eq!(t.read("src/b"), b"new");
}

/// The log of a job keeps the last `LOG_KEEP` lines of each kind and counts
/// all of them. Entries left out, however many, push no error out of the
/// log: a copy over 650 names that are there, with one source that fails,
/// still says which one failed.
#[test]
fn what_is_left_out_pushes_no_error_out_of_the_log() {
    use crate::jobs::LogKind;
    let t = TempTree::new("skips-many");
    let engine = Engine::new();
    let many = LOG_KEEP + 150;
    t.dir("src/many");
    t.dir("dst/src/many");
    for i in 0..many {
        t.file(&format!("src/many/f{i:04}"), b"");
        t.file(&format!("dst/src/many/f{i:04}"), b"");
    }
    let skip = || opts(&[("exists", word("skip")), ("errors", word("skip"))]);
    // a source that is not there is the error, and the first line
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["nothing", "src"], Some("dst"), skip())).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped as usize, s.log_lines as usize), (State::Done, 1, many, many + 1));
    assert_eq!((s.log_written, s.log_kept), ([1, many as u64, 0], [1, LOG_KEEP as u64, 0]));
    let kept = engine.jobs.log(id, 0, usize::MAX).unwrap();
    assert_eq!(kept.len(), LOG_KEEP + 1);
    assert_eq!((kept[0].number, kept[0].kind, kept[0].code.as_str()), (0, LogKind::Error, "not-found"));
    assert_eq!(kept[0].path, loc(&t, "nothing").to_text());
    assert!(kept[1..].iter().all(|l| l.kind == LogKind::LeftOut && l.code == "skipped"));
    // in the order written; the numbers show where lines are missing
    assert_eq!(kept[1].number, (many + 1 - LOG_KEEP) as u64);
    assert!(kept.windows(2).all(|pair| pair[0].number < pair[1].number));
    // a caller that reads on from the line it has reached misses none of
    // the lines that are still kept
    let rest = engine.jobs.log(id, (many + 1 - 10) as u64, usize::MAX).unwrap();
    assert_eq!(rest.len(), 10);
    assert_eq!(rest, kept[LOG_KEEP + 1 - 10..]);

    // 600 errors and 650 entries left out: 500 of each are kept
    let none: Vec<String> = (0..600).map(|i| format!("none{i:03}")).collect();
    let mut sources: Vec<&str> = none.iter().map(String::as_str).collect();
    sources.push("src");
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &sources, Some("dst"), skip())).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped as usize), (State::Done, 600, many));
    assert_eq!((s.log_written, s.log_kept), ([600, many as u64, 0], [LOG_KEEP as u64, LOG_KEEP as u64, 0]));
    let kept = engine.jobs.log(id, 0, usize::MAX).unwrap();
    assert_eq!(kept.iter().filter(|l| l.kind == LogKind::Error).count(), LOG_KEEP);
    assert_eq!(kept.iter().filter(|l| l.kind == LogKind::LeftOut).count(), LOG_KEEP);
    assert_eq!((kept[0].number, kept[0].kind), (100, LogKind::Error));
}

/// What a line of the log is: an entry counted as an error, an entry left
/// out, or a note that goes with no counter.
#[test]
fn a_line_of_the_log_says_what_it_is() {
    use crate::jobs::LogKind;
    let t = TempTree::new("skips-kinds");
    let engine = Engine::new();
    t.dir("src");
    t.dir("dst/src");
    t.file("src/a", b"new");
    t.file("dst/src/a", b"old");
    let o = opts(&[("exists", word("skip")), ("errors", word("skip"))]);
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src", "nothing"], Some("dst"), o)).unwrap();
    let s = end(&engine, id);
    let kinds: Vec<(u64, LogKind, String)> = engine.jobs.log(id, 0, 10).unwrap().into_iter().map(|l| (l.number, l.kind, l.code)).collect();
    assert_eq!(kinds, [(0, LogKind::LeftOut, "skipped".to_string()), (1, LogKind::Error, "not-found".to_string())]);
    assert_eq!((s.counters.errors, s.counters.skipped, s.log_written), (1, 1, [1, 1, 0]));
    assert_eq!([LogKind::Error.as_str(), LogKind::LeftOut.as_str(), LogKind::Note.as_str()], ["error", "left-out", "note"]);
}

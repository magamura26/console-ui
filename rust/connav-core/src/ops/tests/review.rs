//! Tests of the rules that keep a job from losing a file: what a part
//! file's name may be taken by, which loops end, what a move follows, in
//! which order a replace works, and what a job does with a file it wrote
//! itself.

use std::fs;
use std::sync::atomic::Ordering;
#[cfg(windows)]
use std::sync::atomic::AtomicUsize;
use std::sync::Mutex;
#[cfg(unix)]
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::*;

/// Waits for the job to end, `seconds` at the most; a job that is still
/// there then is cancelled (so that the test folder can go) and the test
/// fails. A question nobody expected fails the test too.
fn within(engine: &Engine, id: u64, seconds: u64) -> Summary {
    let began = Instant::now();
    loop {
        let s = engine.jobs.get(id).expect("the job is known");
        if s.state.ended() {
            counted(engine, &s);
            return s;
        }
        if s.state == State::Waiting || began.elapsed() > Duration::from_secs(seconds) {
            engine.jobs.cancel(id);
            panic!("the job did not end within {seconds} s: {:?}, question {:?}", s.state, s.question);
        }
        std::thread::sleep(Duration::from_millis(1));
    }
}

fn copy(t: &TempTree, sources: &[&str], dest: &str, pairs: &[(&str, Value)]) -> Spec {
    spec(Kind::Copy, t, sources, Some(dest), opts(pairs))
}

fn lines(engine: &Engine, id: u64) -> Vec<LogLine> {
    engine.jobs.log(id, 0, 1000).expect("the job is known")
}

use crate::jobs::LogLine;

/// A symbolic link `at` to the file `target`; false, with a line, where the
/// system lets this user make none.
pub(super) fn file_link(t: &TempTree, target: &str, at: &str) -> bool {
    #[cfg(unix)]
    let made = std::os::unix::fs::symlink(t.native(target), t.native(at));
    #[cfg(windows)]
    let made = std::os::windows::fs::symlink_file(t.native(target), t.native(at));
    if let Err(e) = &made {
        eprintln!("symbolic links are not permitted here ({e}): that part of the test is skipped");
    }
    made.is_ok()
}

fn is_link(t: &TempTree, rel: &str) -> bool {
    let p = crate::local::LocalProvider::new();
    p.stat(&t.path(rel), false, &Control::new()).is_ok_and(|e| e.is_link())
}

/// No entry anywhere below the test folder has a name a job makes for a
/// moment only.
fn nothing_left_over(t: &TempTree) {
    let odd: Vec<String> = tree(t, "").into_iter().filter(|n| n.contains(NEW_SUFFIX) || n.contains(OLD_SUFFIX) || n.contains('~')).collect();
    assert!(odd.is_empty(), "{odd:?}");
}

// ---- the part file's name is taken ------------------------------------------

#[test]
fn something_at_the_part_name_holds_no_copy_up() {
    let t = TempTree::new("rv-part-taken");
    let engine = Engine::new();
    t.dir("src");
    t.dir("dst");
    // a folder has the name
    t.file("src/a.txt", b"alpha");
    t.dir("dst/a.txt.connav-part/keep");
    let id = engine.jobs.submit(copy(&t, &["src/a.txt"], "dst", &[])).unwrap();
    let s = within(&engine, id, 20);
    assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 1, 0), "{:?}", lines(&engine, id));
    assert_eq!(t.read("dst/a.txt"), b"alpha");
    assert!(t.native("dst/a.txt.connav-part/keep").is_dir());
    // a link has the name
    t.file("victim", b"precious");
    t.file("src/b.txt", b"beta");
    if file_link(&t, "victim", "dst/b.txt.connav-part") {
        let id = engine.jobs.submit(copy(&t, &["src/b.txt"], "dst", &[])).unwrap();
        let s = within(&engine, id, 20);
        assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 1, 0), "{:?}", lines(&engine, id));
        assert_eq!(t.read("dst/b.txt"), b"beta");
        assert_eq!(t.read("victim"), b"precious");
        assert!(is_link(&t, "dst/b.txt.connav-part"));
    }
    // a file another program holds open has the name
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        t.file("src/c.txt", b"gamma");
        t.file("dst/c.txt.connav-part", b"theirs");
        let held = fs::OpenOptions::new().read(true).write(true).share_mode(0).open(t.native("dst/c.txt.connav-part")).unwrap();
        let id = engine.jobs.submit(copy(&t, &["src/c.txt"], "dst", &[])).unwrap();
        let s = within(&engine, id, 20);
        assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 1, 0), "{:?}", lines(&engine, id));
        drop(held);
        assert_eq!(t.read("dst/c.txt"), b"gamma");
        assert_eq!(t.read("dst/c.txt.connav-part"), b"theirs");
    }
    // the source tree itself holds a folder of that name beside the file
    t.dir("tree/a.txt.connav-part/inner");
    t.file("tree/a.txt.connav-part/inner/f", b"f");
    t.file("tree/a.txt", b"a");
    t.dir("dst2");
    let id = engine.jobs.submit(copy(&t, &["tree"], "dst2", &[])).unwrap();
    let s = within(&engine, id, 20);
    assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 2, 0), "{:?}", lines(&engine, id));
    assert_eq!(tree(&t, "dst2/tree"), tree(&t, "tree"));
    assert_eq!(t.read("dst2/tree/a.txt"), b"a");
    nothing_left_over(&t);
}

#[test]
fn a_provider_that_keeps_saying_exists_is_an_error_and_cancel_ends_the_job() {
    let t = TempTree::new("rv-exists-loop");
    t.file("a.txt", b"alpha");
    t.dir("dst");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let wanted = |pairs: &[(&str, Value)]| Spec::new(Kind::Copy, vec![loc(&t, "a.txt")], Some(Far::loc(&t, "dst")), opts(pairs));
    // `exists` about the part file, and `exists` about a target that is not
    // there: neither is "the name was taken just now", for ever
    for seam in ["exists-part", "exists"] {
        *breaks.lock().unwrap() = vec![seam];
        let id = engine.jobs.submit(wanted(&[])).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str()), ("error", "exists"), "{seam}");
        // "retry" tries once more and asks again: it does not spin
        assert!(engine.jobs.answer(id, q.id, "retry", false, None).unwrap());
        let again = asked(&engine, id);
        assert!(again.id > q.id, "{seam}");
        assert!(engine.jobs.cancel(id));
        assert_eq!(within(&engine, id, 20).state, State::Cancelled, "{seam}");
        assert!(tree(&t, "dst").is_empty(), "{seam}");
        // with nobody to ask the job ends, and says what it left out
        let id = engine.jobs.submit(wanted(&[("errors", word("skip"))])).unwrap();
        let s = within(&engine, id, 20);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0), "{seam}");
        assert_eq!(log(&engine, id), vec!["exists"], "{seam}");
    }
    assert_eq!(t.read("a.txt"), b"alpha");
    crate::testutil::idle(&engine);
}

// ---- a file that is called like a part file -----------------------------------

#[test]
fn a_file_that_is_called_like_a_part_file_is_a_file_of_the_users() {
    let t = TempTree::new("rv-part-named");
    let engine = Engine::new();
    Far::install(&engine);
    let fresh = |dir: &str| {
        t.dir(dir);
        t.file(&format!("{dir}/a.txt.connav-part"), &[7u8; 42]);
        t.file(&format!("{dir}/a.txt"), b"alpha");
    };
    let both = |dir: &str| {
        assert_eq!(tree(&t, dir), vec!["a.txt", "a.txt.connav-part"], "{dir}");
        assert_eq!(t.read(&format!("{dir}/a.txt")), b"alpha", "{dir}");
        assert_eq!(t.read(&format!("{dir}/a.txt.connav-part")), vec![7u8; 42], "{dir}");
    };
    // a move across volumes, in both orders of the two sources
    for (n, order) in [["a.txt.connav-part", "a.txt"], ["a.txt", "a.txt.connav-part"]].iter().enumerate() {
        let (src, dst) = (format!("src{n}"), format!("dst{n}"));
        fresh(&src);
        t.dir(&dst);
        let sources = order.iter().map(|name| Far::loc(&t, &format!("{src}/{name}"))).collect();
        let s = done(&engine, Spec::new(Kind::Move, sources, Some(loc(&t, &dst)), Options::default()));
        assert_eq!((s.counters.files_done, s.counters.errors, s.counters.skipped), (2, 0, 0));
        both(&dst);
        assert!(tree(&t, &src).is_empty(), "everything was moved");
    }
    // a copy of the folder that holds the pair, and a move inside a volume
    fresh("pair");
    t.dir("copied");
    let s = done(&engine, copy(&t, &["pair"], "copied", &[]));
    assert_eq!((s.counters.files_done, s.counters.errors), (2, 0));
    both("copied/pair");
    both("pair");
    t.dir("moved");
    done(&engine, spec(Kind::Move, &t, &["pair/a.txt", "pair/a.txt.connav-part"], Some("moved"), Options::default()));
    both("moved");
    // a file of that name in the destination stays when its neighbour is written
    t.dir("there");
    t.file("there/a.txt.connav-part", b"theirs");
    t.file("a.txt", b"alpha");
    done(&engine, copy(&t, &["a.txt"], "there", &[]));
    assert_eq!(tree(&t, "there"), vec!["a.txt", "a.txt.connav-part"]);
    assert_eq!(t.read("there/a.txt.connav-part"), b"theirs");
    assert_eq!(t.read("there/a.txt"), b"alpha");
    // and is replaced, like any file, when the user says so about that file
    t.dir("other");
    t.file("other/a.txt.connav-part", b"mine");
    done(&engine, copy(&t, &["other/a.txt.connav-part"], "there", &[("exists", word("overwrite"))]));
    assert_eq!(t.read("there/a.txt.connav-part"), b"mine");
    nothing_left_over(&t);
}

#[test]
fn the_leftover_search_finds_both_forms_of_the_name() {
    let t = TempTree::new("rv-parts-forms");
    t.dir("d");
    // what a crash leaves: the part file of a writer that never committed,
    // once under the plain name and once, the plain name being taken, under
    // the random one
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    t.file("d/x.txt.connav-part", b"an earlier run");
    let mut w = p.open_write(&t.path("d/x.txt"), &WriteOptions::default(), &ctl).unwrap();
    w.write(b"half").unwrap();
    let names = tree(&t, "d");
    assert_eq!(names.len(), 2, "{names:?}");
    let random = names.iter().find(|n| n.contains('~')).expect("a part file of the random form").clone();
    assert!(random.starts_with("x.txt~") && random.ends_with(PART_SUFFIX) && random.len() == "x.txt~".len() + 16 + PART_SUFFIX.len(), "{random}");
    let engine = Engine::new();
    let id = engine.jobs.submit(spec(Kind::Parts, &t, &["d"], None, Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    let mut found: Vec<String> = engine.jobs.results(id, 0, 100).unwrap().into_iter().map(|r| match &r[0] {
        Value::Text(path) => path.to_string_lossy(),
        other => panic!("{other:?}"),
    }).collect();
    found.sort();
    let mut want = vec![t.path("d/x.txt.connav-part").to_string_lossy(), t.path(&format!("d/{random}")).to_string_lossy()];
    want.sort();
    assert_eq!(found, want);
    // looked at, not removed
    assert_eq!(tree(&t, "d"), names);
    w.abort();
    assert_eq!(tree(&t, "d"), vec!["x.txt.connav-part"]);
    assert_eq!(t.read("d/x.txt.connav-part"), b"an earlier run");
}

// ---- a move never follows a link ------------------------------------------------

#[test]
fn a_move_never_follows_a_link() {
    let t = TempTree::new("rv-move-links");
    let engine = Engine::new();
    Far::install(&engine);
    // the option is for a copy: every other kind refuses it when it is submitted
    for kind in [Kind::Move, Kind::Delete, Kind::Size, Kind::Attrs] {
        let dest = if kind == Kind::Move { Some("dst") } else { None };
        let e = engine.jobs.submit(spec(kind, &t, &["src"], dest, opts(&[("follow_links", Value::Bool(true))]))).unwrap_err();
        assert_eq!(e.code, Code::InvalidArgument, "{kind:?}");
    }
    assert!(engine.jobs.list().is_empty());
    let outside = |t: &TempTree| {
        assert_eq!(tree(t, "outside"), vec!["deep/", "deep/o2", "o1"]);
        assert_eq!(t.read("outside/o1"), b"one");
        assert_eq!(t.read("outside/deep/o2"), b"two");
    };
    t.dir("outside/deep");
    t.file("outside/o1", b"one");
    t.file("outside/deep/o2", b"two");
    let fresh = |src: &str| {
        t.dir(&format!("{src}/sub"));
        t.file(&format!("{src}/sub/f"), b"f");
        folder_link(&t, "outside", &format!("{src}/sub/l"));
    };
    // inside a volume, merged into folders that are there: the link moves
    // as the link it is
    fresh("src");
    t.dir("dst/src/sub");
    let s = done(&engine, spec(Kind::Move, &t, &["src"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    assert_eq!(s.counters.errors, 0);
    outside(&t);
    assert!(is_link(&t, "dst/src/sub/l") && !t.native("src").exists());
    assert_eq!(t.read("dst/src/sub/f"), b"f");
    // a folder of the link's name is there: nothing is merged through the link
    fresh("src");
    t.dir("dst2/src/sub/l");
    let s = done(&engine, spec(Kind::Move, &t, &["src"], Some("dst2"), opts(&[("exists", word("overwrite"))])));
    assert_eq!(s.counters.skipped, 1);
    outside(&t);
    assert!(tree(&t, "dst2/src/sub/l").is_empty());
    assert!(is_link(&t, "src/sub/l"), "the link that could not go stays");
    fs::remove_dir_all(t.native("src/sub")).ok();
    #[cfg(unix)]
    {
        fs::remove_file(t.native("src/sub/l")).ok();
        fs::remove_dir_all(t.native("src")).unwrap();
    }
    #[cfg(windows)]
    fs::remove_dir_all(t.native("src")).ok();
    assert!(!t.native("src").exists());
    outside(&t);
    // across volumes, into a new folder and merged into one that is there
    for dst in ["dst3", "dst4"] {
        fresh("src");
        t.dir(dst);
        if dst == "dst4" {
            t.dir("dst4/src/sub");
        }
        let s = done(&engine, Spec::new(Kind::Move, vec![Far::loc(&t, "src")], Some(loc(&t, dst)), opts(&[("exists", word("overwrite"))])));
        assert_eq!((s.counters.errors, s.counters.skipped), (0, 0), "{dst}");
        outside(&t);
        assert!(is_link(&t, &format!("{dst}/src/sub/l")) && !t.native("src").exists(), "{dst}");
    }
    // a copy with the option still copies what the link points to
    fresh("src");
    t.dir("dst5");
    done(&engine, copy(&t, &["src"], "dst5", &[("follow_links", Value::Bool(true))]));
    assert_eq!(t.read("dst5/src/sub/l/deep/o2"), b"two");
    outside(&t);
}

#[test]
fn attributes_with_follow_reach_the_target_and_enter_nothing_through_a_link() {
    let t = TempTree::new("rv-attrs-links");
    let engine = Engine::new();
    t.dir("outside/deep");
    t.file("outside/f", b"f");
    t.dir("tree/plain");
    t.file("tree/plain/g", b"g");
    folder_link(&t, "outside", "l");
    folder_link(&t, "outside", "tree/inner");
    let old = 1_400_000_000_000_000_000i128;
    for rel in ["outside/f", "outside/deep", "outside", "tree/plain/g"] {
        set_mtime(&t, rel, old);
    }
    let new = 1_600_000_000_000_000_000i128;
    let attrs = |sources: &[&str], follow: bool| spec(Kind::Attrs, &t, sources, None, opts(&[("mtime_ns", Value::Int(new)), ("recursive", Value::Bool(true)), ("follow", Value::Bool(follow))]));
    // the link itself: nothing behind it changes
    done(&engine, attrs(&["l"], false));
    assert_eq!((mtime_ns(&t, "outside"), mtime_ns(&t, "outside/f"), mtime_ns(&t, "outside/deep")), (old, old, old));
    // with `follow` the folder the source link points to, and nothing in it
    done(&engine, attrs(&["l"], true));
    assert_eq!(mtime_ns(&t, "outside"), new);
    assert_eq!((mtime_ns(&t, "outside/f"), mtime_ns(&t, "outside/deep")), (old, old));
    set_mtime(&t, "outside", old);
    // below a source no link is followed, with `follow` or without
    for follow in [false, true] {
        set_mtime(&t, "tree/plain/g", old);
        done(&engine, attrs(&["tree"], follow));
        assert_eq!(mtime_ns(&t, "tree/plain/g"), new, "{follow}");
        assert_eq!((mtime_ns(&t, "outside"), mtime_ns(&t, "outside/f"), mtime_ns(&t, "outside/deep")), (old, old, old), "{follow}");
    }
}

// ---- nothing goes before its replacement is there -------------------------------

#[test]
fn an_overwrite_removes_nothing_before_its_replacement_is_there() {
    let t = TempTree::new("rv-replace");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let far = |kind: Kind, source: &str, dest: &str| {
        Spec::new(kind, vec![Far::loc(&t, source)], Some(Far::loc(&t, dest)), opts(&[("exists", word("overwrite")), ("errors", word("skip"))]))
    };
    t.dir("target");
    t.dir("src");
    folder_link(&t, "target", "src/lx");
    t.dir("dst");
    t.file("dst/lx", b"old file");
    // the text of the link cannot be read; the link cannot be made
    for seam in ["read_link", "link"] {
        *breaks.lock().unwrap() = vec![seam];
        for kind in [Kind::Copy, Kind::Move] {
            let id = engine.jobs.submit(far(kind, "src/lx", "dst")).unwrap();
            let s = end(&engine, id);
            assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0), "{seam} {kind:?}");
            assert_eq!(t.read("dst/lx"), b"old file", "{seam} {kind:?}");
            assert_eq!(tree(&t, "dst"), vec!["lx"], "{seam} {kind:?}");
            assert!(is_link(&t, "src/lx"), "{seam} {kind:?}");
        }
    }
    // a folder cannot be made where a file has its name
    t.dir("src2/d");
    t.file("src2/d/f", b"f");
    t.dir("dst2");
    t.file("dst2/d", b"old file");
    *breaks.lock().unwrap() = vec!["mkdir"];
    for kind in [Kind::Copy, Kind::Move] {
        let id = engine.jobs.submit(far(kind, "src2/d", "dst2")).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0), "{kind:?}");
        assert_eq!(t.read("dst2/d"), b"old file", "{kind:?}");
        assert_eq!(tree(&t, "dst2"), vec!["d"], "{kind:?}");
        assert_eq!(t.read("src2/d/f"), b"f", "{kind:?}");
    }
    // and when nothing fails, the new entry has the name and nothing else is left
    breaks.lock().unwrap().clear();
    let s = done(&engine, far(Kind::Copy, "src/lx", "dst"));
    assert_eq!(s.counters.errors, 0);
    assert!(is_link(&t, "dst/lx") && is_link(&t, "src/lx"));
    let s = done(&engine, far(Kind::Move, "src2/d", "dst2"));
    assert_eq!(s.counters.errors, 0);
    assert_eq!(t.read("dst2/d/f"), b"f");
    assert!(!t.native("src2/d").exists());
    // the same between plain local folders: a copy, and a move that brings
    // the link itself over
    for (n, kind) in [Kind::Copy, Kind::Move].into_iter().enumerate() {
        let dst = format!("local{n}");
        t.dir(&dst);
        t.file(&format!("{dst}/lx"), b"old file");
        t.file(&format!("{dst}/d"), b"old file");
        t.dir("src3/d");
        t.file("src3/d/f", b"f");
        if !t.native("src3/lx").exists() && !is_link(&t, "src3/lx") {
            folder_link(&t, "target", "src3/lx");
        }
        let s = done(&engine, spec(kind, &t, &["src3/lx", "src3/d"], Some(&dst), opts(&[("exists", word("overwrite"))])));
        assert_eq!((s.counters.errors, s.counters.skipped), (0, 0), "{kind:?}");
        assert!(is_link(&t, &format!("{dst}/lx")), "{kind:?}");
        assert_eq!(t.read(&format!("{dst}/d/f")), b"f", "{kind:?}");
        assert_eq!(is_link(&t, "src3/lx"), kind == Kind::Copy, "{kind:?}");
    }
    // a file over a link to a folder: the link goes, what it leads to stays
    t.dir("fl");
    folder_link(&t, "target", "fl/top");
    t.file("top", b"a file");
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["top"], Some("fl"), opts(&[("exists", word("overwrite")), ("errors", word("skip"))]))).unwrap();
    let s = end(&engine, id);
    if cfg!(windows) {
        // there such a link is a folder, and the system renames nothing
        // over a folder: an error, and everything is as it was
        assert_eq!((s.counters.errors, s.counters.files_done), (1, 0), "{:?}", lines(&engine, id));
        assert_eq!(log(&engine, id), vec!["is-a-directory"]);
        assert!(is_link(&t, "fl/top"));
        assert_eq!(tree(&t, "fl"), vec!["top"]);
    } else {
        assert_eq!((s.counters.errors, s.counters.files_done), (0, 1), "{:?}", lines(&engine, id));
        assert_eq!(t.read("fl/top"), b"a file");
        assert!(!is_link(&t, "fl/top"));
    }
    assert!(tree(&t, "target").is_empty());
    // a link over a link, and a file link over a file
    t.dir("target2");
    t.dir("ll");
    folder_link(&t, "target2", "ll/lx");
    done(&engine, spec(Kind::Copy, &t, &["src/lx"], Some("ll"), opts(&[("exists", word("overwrite"))])));
    let p = crate::local::LocalProvider::new();
    assert_eq!(p.read_link(&t.path("ll/lx"), &Control::new()).unwrap(), p.read_link(&t.path("src/lx"), &Control::new()).unwrap());
    assert!(tree(&t, "target").is_empty() && tree(&t, "target2").is_empty());
    nothing_left_over(&t);
}

// ---- twins -------------------------------------------------------------------------

#[test]
fn two_sources_of_one_name_never_write_over_each_other_unasked() {
    let t = TempTree::new("rv-twins");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let fresh = |dst: &str| {
        for (dir, content) in [("one", "first"), ("two", "second"), ("three", "third")] {
            t.dir(dir);
            t.file(&format!("{dir}/a.txt"), content.as_bytes());
        }
        t.dir(dst);
    };
    let sources = ["one/a.txt", "two/a.txt"];
    // every policy that would write: the second is logged and left
    for (n, policy) in ["overwrite", "newer", "append", "resume"].into_iter().enumerate() {
        let dst = format!("dst{n}");
        fresh(&dst);
        set_mtime(&t, "one/a.txt", 1_500_000_000_000_000_000);
        set_mtime(&t, "two/a.txt", 1_600_000_000_000_000_000);
        let id = engine.jobs.submit(copy(&t, &sources, &dst, &[("exists", word(policy))])).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 1, 1), "{policy}");
        assert_eq!(log(&engine, id), vec![TWIN], "{policy}");
        assert_eq!(t.read(&format!("{dst}/a.txt")), b"first", "{policy}");
    }
    // a move keeps the source that was left
    fresh("moved");
    let id = engine.jobs.submit(spec(Kind::Move, &t, &sources, Some("moved"), opts(&[("exists", word("overwrite"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 1, 1));
    assert_eq!(t.read("moved/a.txt"), b"first");
    assert!(!t.native("one/a.txt").exists());
    assert_eq!(t.read("two/a.txt"), b"second");
    // across volumes too
    fresh("moved2");
    let far: Vec<Location> = sources.iter().map(|s| Far::loc(&t, s)).collect();
    let id = engine.jobs.submit(Spec::new(Kind::Move, far, Some(loc(&t, "moved2")), opts(&[("exists", word("overwrite"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 1, 1));
    assert_eq!((t.read("moved2/a.txt"), t.read("two/a.txt")), (b"first".to_vec(), b"second".to_vec()));
    // "rename" and "skip" lose nothing and stay what they are
    fresh("renamed");
    let s = done(&engine, copy(&t, &sources, "renamed", &[("exists", word("rename"))]));
    assert_eq!(s.counters.files_done, 2);
    assert_eq!((t.read("renamed/a.txt"), t.read("renamed/a (2).txt")), (b"first".to_vec(), b"second".to_vec()));
    // asked: the question says it is a twin, and "for all" is not kept for
    // the next twin
    fresh("asked");
    let id = engine.jobs.submit(copy(&t, &["one/a.txt", "two/a.txt", "three/a.txt"], "asked", &[])).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str(), q.path.clone()), ("exists", TWIN, t.path("asked/a.txt")));
    assert_eq!(q.other, Some(t.path("two/a.txt")));
    assert!(engine.jobs.answer(id, q.id, "overwrite", true, None).unwrap());
    let q = asked(&engine, id);
    assert_eq!((q.code.as_str(), q.other.clone()), (TWIN, Some(t.path("three/a.txt"))));
    assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 2, 1));
    assert_eq!(t.read("asked/a.txt"), b"second");
    // a file that was there before the job is no twin: the policy decides
    fresh("before");
    t.file("before/a.txt", b"was there");
    let s = done(&engine, copy(&t, &["one/a.txt"], "before", &[("exists", word("overwrite"))]));
    assert_eq!((s.counters.files_done, s.counters.skipped), (1, 0));
    assert_eq!(t.read("before/a.txt"), b"first");
    // two folders of one name: the second is not merged into the first
    for dir in ["one", "two"] {
        t.dir(&format!("{dir}/d"));
        t.file(&format!("{dir}/d/x"), dir.as_bytes());
    }
    t.dir("folders");
    let id = engine.jobs.submit(copy(&t, &["one/d", "two/d"], "folders", &[("exists", word("overwrite"))])).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.skipped), (State::Done, 1));
    assert_eq!(log(&engine, id), vec![TWIN]);
    assert_eq!(t.read("folders/d/x"), b"one");
    // a destination that cannot say what an entry is: told by the name
    *breaks.lock().unwrap() = vec!["no-identity"];
    fresh("blind");
    let id = engine.jobs.submit(Spec::new(Kind::Copy, sources.iter().map(|s| loc(&t, s)).collect(), Some(Far::loc(&t, "blind")), opts(&[("exists", word("overwrite"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 1, 1));
    assert_eq!(log(&engine, id), vec![TWIN]);
    assert_eq!(t.read("blind/a.txt"), b"first");
}

/// Makes the folder `rel` tell `A` from `a`, as a folder of WSL does; false,
/// with a line, where this user or this volume cannot. The call needs the
/// right to delete entries of the folder, which "modify" does not hold, so
/// the folder's owner is given every right on it first (`icacls`, the SID
/// S-1-3-4 "owner rights"). `fsutil` ends with 0 also when it failed: what
/// tells is whether the folder then holds two names that differ by case.
#[cfg(windows)]
fn case_sensitive(t: &TempTree, rel: &str) -> bool {
    let at = t.path(rel).to_string_lossy();
    let _ = std::process::Command::new("icacls").args([&at, "/grant", "*S-1-3-4:(OI)(CI)(F)"]).output();
    let out = std::process::Command::new("fsutil").args(["file", "setCaseSensitiveInfo", &at, "enable"]).output();
    t.file(&format!("{rel}/Probe"), b"1");
    t.file(&format!("{rel}/probe"), b"2");
    let two = tree(t, rel).len() == 2;
    for name in tree(t, rel) {
        fs::remove_file(t.native(&format!("{rel}/{name}"))).unwrap();
    }
    if !two {
        let said = out.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string());
        eprintln!("this machine makes no folder that tells A from a ({said:?}): the test of such a folder is skipped");
    }
    two
}

#[cfg(windows)]
#[test]
fn names_that_differ_by_case_only_lose_no_file() {
    let t = TempTree::new("rv-case");
    let engine = Engine::new();
    Far::install(&engine);
    let fresh = |src: &str| -> bool {
        t.dir(src);
        if !case_sensitive(&t, src) {
            return false;
        }
        t.file(&format!("{src}/A.txt"), b"upper");
        t.file(&format!("{src}/a.txt"), b"lower");
        assert_eq!(tree(&t, src), vec!["A.txt", "a.txt"]);
        true
    };
    let contents = |dirs: &[&str]| {
        let mut all = Vec::new();
        for dir in dirs {
            for name in tree(&t, dir) {
                all.push(String::from_utf8(t.read(&format!("{dir}/{name}"))).unwrap());
            }
        }
        all.sort();
        all
    };
    if !fresh("cs") {
        return;
    }
    // a copy into a folder that is blind to case: one file, and a log line
    t.dir("dst");
    let id = engine.jobs.submit(copy(&t, &["cs"], "dst", &[("exists", word("overwrite"))])).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.files_done, s.counters.skipped), (State::Done, 1, 1));
    assert_eq!(log(&engine, id), vec![TWIN]);
    assert_eq!(tree(&t, "dst/cs").len(), 1);
    // a move, merged into a folder that is there: the file that found its
    // name taken by its twin stays in the source
    for (n, far) in [false, true].into_iter().enumerate() {
        let (src, dst) = (format!("cs{n}"), format!("moved{n}"));
        assert!(fresh(&src));
        t.dir(&format!("{dst}/{src}"));
        let source = if far { Far::loc(&t, &src) } else { loc(&t, &src) };
        let id = engine.jobs.submit(Spec::new(Kind::Move, vec![source], Some(loc(&t, &dst)), opts(&[("exists", word("overwrite"))]))).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.skipped), (State::Done, 1), "far {far}");
        assert_eq!(log(&engine, id), vec![TWIN], "far {far}");
        assert_eq!((tree(&t, &src).len(), tree(&t, &format!("{dst}/{src}")).len()), (1, 1), "far {far}");
        assert_eq!(contents(&[&src, &format!("{dst}/{src}")]), vec!["lower", "upper"], "far {far}");
    }
}

// ---- when a move takes its source away ----------------------------------------------

#[test]
fn a_move_keeps_the_source_when_the_copy_fails_or_is_skipped() {
    let t = TempTree::new("rv-move-keeps");
    t.file("f", &[5u8; 9000]);
    t.dir("dst");
    let engine = Engine::new();
    let (failing, breaks) = Far::install_seams(&engine);
    let options = || opts(&[("errors", word("skip")), ("chunk", Value::Int(4096))]);
    // the new file does not get its name
    *breaks.lock().unwrap() = vec!["commit"];
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![loc(&t, "f")], Some(Far::loc(&t, "dst")), options())).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0));
    assert_eq!(t.read("f"), vec![5u8; 9000]);
    assert!(tree(&t, "dst").is_empty());
    // the same with a file of that very length in the way, to be written
    // over: the size of what is there says nothing about a commit that failed
    t.file("dst/f", &[6u8; 9000]);
    let mut wanted = options();
    wanted.exists = Exists::Overwrite;
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![loc(&t, "f")], Some(Far::loc(&t, "dst")), wanted)).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0));
    assert_eq!(t.read("f"), vec![5u8; 9000]);
    assert_eq!(t.read("dst/f"), vec![6u8; 9000]);
    fs::remove_file(t.native("dst/f")).unwrap();
    breaks.lock().unwrap().clear();
    // the file is skipped at a read error, after its first bytes were written
    let fail_later = failing.clone();
    let wanted = seamed(Spec::new(Kind::Move, vec![Far::loc(&t, "f")], Some(loc(&t, "dst")), options()), move |_, point, _| {
        if point == "chunk" {
            fail_later.store(1_000_000, Ordering::SeqCst);
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done, s.counters.bytes_done), (State::Done, 1, 0, 0));
    assert_eq!(t.read("f"), vec![5u8; 9000]);
    assert!(tree(&t, "dst").is_empty());
    failing.store(0, Ordering::SeqCst);
    // and without a failure it goes
    done(&engine, Spec::new(Kind::Move, vec![Far::loc(&t, "f")], Some(loc(&t, "dst")), options()));
    assert!(!t.native("f").exists());
    assert_eq!(t.read("dst/f"), vec![5u8; 9000]);
}

#[test]
fn newer_overwrites_only_what_is_known_to_be_older() {
    let t = TempTree::new("rv-newer");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let (early, late) = (1_500_000_000_000_000_000i128, 1_600_000_000_000_000_000i128);
    let fresh = |src: i128, dst: i128| {
        t.dir("dst");
        t.file("f", b"source");
        t.file("dst/f", b"destination");
        set_mtime(&t, "f", src);
        set_mtime(&t, "dst/f", dst);
    };
    let newer = || opts(&[("exists", word("newer"))]);
    // the same time: not newer
    fresh(late, late);
    let s = done(&engine, spec(Kind::Copy, &t, &["f"], Some("dst"), newer()));
    assert_eq!((s.counters.files_done, s.counters.skipped), (0, 1));
    assert_eq!(t.read("dst/f"), b"destination");
    // older
    fresh(early, late);
    done(&engine, spec(Kind::Copy, &t, &["f"], Some("dst"), newer()));
    assert_eq!(t.read("dst/f"), b"destination");
    // a time that is not known, on either side: not newer
    *breaks.lock().unwrap() = vec!["no-mtime"];
    fresh(late, early);
    let s = done(&engine, Spec::new(Kind::Copy, vec![loc(&t, "f")], Some(Far::loc(&t, "dst")), newer()));
    assert_eq!((s.counters.files_done, s.counters.skipped), (0, 1));
    assert_eq!(t.read("dst/f"), b"destination");
    let s = done(&engine, Spec::new(Kind::Copy, vec![Far::loc(&t, "f")], Some(loc(&t, "dst")), newer()));
    assert_eq!((s.counters.files_done, s.counters.skipped), (0, 1));
    assert_eq!(t.read("dst/f"), b"destination");
    breaks.lock().unwrap().clear();
    // newer
    let s = done(&engine, spec(Kind::Copy, &t, &["f"], Some("dst"), newer()));
    assert_eq!((s.counters.files_done, s.counters.skipped), (1, 0));
    assert_eq!(t.read("dst/f"), b"source");
}

#[test]
fn a_folder_does_not_go_into_itself_below_the_start() {
    let t = TempTree::new("rv-into-itself");
    t.dir("src/sub");
    t.file("src/top", b"t");
    t.dir("dst/src");
    // a link in the source that leads to the folder the source is copied into
    folder_link(&t, "dst/src", "src/sub/back");
    let engine = Engine::new();
    let id = engine.jobs.submit(copy(&t, &["src"], "dst", &[("follow_links", Value::Bool(true)), ("exists", word("overwrite"))])).unwrap();
    let s = within(&engine, id, 60);
    assert_eq!(s.state, State::Done);
    assert_eq!(log(&engine, id), vec![INTO_ITSELF]);
    assert_eq!(lines(&engine, id)[0].path, t.path("src/sub/back"));
    assert_eq!(tree(&t, "dst"), vec!["src/", "src/sub/", "src/top"]);
}

#[cfg(unix)]
#[test]
fn a_folder_the_job_makes_is_private_while_it_is_filled() {
    use std::os::unix::fs::PermissionsExt;
    let t = TempTree::new("rv-private");
    t.dir("src/d");
    t.file("src/d/f", b"f");
    fs::set_permissions(t.native("src/d"), fs::Permissions::from_mode(0o755)).unwrap();
    fs::set_permissions(t.native("src"), fs::Permissions::from_mode(0o775)).unwrap();
    t.dir("dst");
    let engine = Engine::new();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let (seen2, made) = (seen.clone(), [t.native("dst/src"), t.native("dst/src/d")]);
    let wanted = seamed(copy(&t, &["src"], "dst", &[]), move |_, point, _| {
        if point == "file" {
            // the file is about to be written: both folders are there
            for folder in &made {
                seen2.lock().unwrap().push(fs::metadata(folder).unwrap().permissions().mode() & 0o7777);
            }
        }
    });
    done(&engine, wanted);
    assert_eq!(*seen.lock().unwrap(), vec![0o700, 0o700]);
    // when the content is in, the folders are as the source's
    let mode = |rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
    assert_eq!((mode("dst/src"), mode("dst/src/d")), (0o775, 0o755));
}

// ---- depth -------------------------------------------------------------------------

/// `src` with 200 folders `d` in a row below it, a file `ok` in the 199th
/// and a file `deep` in the 200th, which is the first folder a job does
/// not enter (`MAX_DEPTH`). Gives the paths of the 199th and the 200th
/// below the test folder.
fn deep_tree(t: &TempTree) -> (String, String) {
    let last = format!("src{}", "/d".repeat(MAX_DEPTH as usize - 1));
    let over = format!("{last}/d");
    t.dir(&over);
    t.file(&format!("{last}/ok"), b"ok");
    t.file(&format!("{over}/deep"), b"deep");
    (last, over)
}

#[test]
fn a_tree_deeper_than_the_limit_is_named_and_stays() {
    let t = TempTree::new("rv-depth");
    let engine = Engine::new();
    Far::install(&engine);
    let (last, over) = deep_tree(&t);
    t.dir("dst");
    // a copy: everything down to the limit, and the folder beyond it is named
    let id = engine.jobs.submit(copy(&t, &["src"], "dst", &[])).unwrap();
    let s = within(&engine, id, 120);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 1));
    let log = lines(&engine, id);
    assert_eq!(log.len(), 1);
    assert_eq!((log[0].code.as_str(), log[0].path.clone()), ("limit", t.path(&over)));
    assert_eq!(t.read(&format!("dst/{last}/ok")), b"ok");
    assert!(!t.native(&format!("dst/{over}")).exists());
    // a move across volumes: what was not handled stays, with every folder above it
    t.dir("moved");
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![Far::loc(&t, "src")], Some(loc(&t, "moved")), Options::default())).unwrap();
    let s = within(&engine, id, 120);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    let log = lines(&engine, id);
    assert_eq!((log.len(), log[0].code.as_str()), (1, "limit"));
    assert!(log[0].path.to_string_lossy().ends_with(&t.path(&over).to_string_lossy().replace('\\', "/")) || log[0].path.to_string_lossy().ends_with(&t.path(&over).to_string_lossy()), "{:?}", log[0].path);
    assert_eq!(t.read(&format!("{over}/deep")), b"deep");
    assert!(!t.native(&format!("{last}/ok")).exists(), "what could be moved was moved");
    assert_eq!(t.read(&format!("moved/{last}/ok")), b"ok");
    // a delete: the same
    t.file(&format!("{last}/ok"), b"ok");
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["src"], None, opts(&[("trash", Value::Bool(false))]))).unwrap();
    let s = within(&engine, id, 120);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    let log = lines(&engine, id);
    assert_eq!((log.len(), log[0].code.as_str(), log[0].path.clone()), (1, "limit", t.path(&over)));
    assert_eq!(t.read(&format!("{over}/deep")), b"deep");
    assert!(!t.native(&format!("{last}/ok")).exists());
}

/// The jobs that go through a tree without copying it say the same of
/// one that is deeper than the limit: the folder they do not enter is one
/// error of the job, with its line.
#[test]
fn every_job_counts_the_folder_it_does_not_enter() {
    let t = TempTree::new("rv-depth-kinds");
    let engine = Engine::new();
    let (_, over) = deep_tree(&t);
    // (the search for part files looks into the folder a source is, and
    // so stops one folder further down)
    let below = format!("{over}/d");
    t.dir(&below);
    let jobs = [
        ("attrs", Kind::Attrs, opts(&[("mtime_ns", Value::Int(1_600_000_000_000_000_000)), ("recursive", Value::Bool(true))]), &over),
        ("checksum", Kind::Checksum, opts(&[("algo", word("crc32"))]), &over),
        ("size", Kind::Size, Options::default(), &over),
        ("parts", Kind::Parts, Options::default(), &below),
    ];
    for (what, kind, options, stop) in jobs {
        let id = engine.jobs.submit(spec(kind, &t, &["src"], None, options)).unwrap();
        let s = within(&engine, id, 120);
        assert_eq!((s.state, s.counters.errors, s.counters.skipped, s.log_written), (State::Done, 1, 0, [1, 0, 0]), "{what}");
        let log = lines(&engine, id);
        assert_eq!(log.len(), 1, "{what}");
        assert_eq!((log[0].kind, log[0].code.as_str(), log[0].path.clone()), (LogKind::Error, "limit", t.path(stop)), "{what}");
    }
}

/// A folder the job made takes none of the attributes it is given: the
/// folder is there with all that is in it, and the log notes it; a note
/// is no error and nothing left out.
#[test]
fn a_folder_that_takes_no_attributes_is_a_note() {
    let t = TempTree::new("rv-folder-attrs");
    t.dir("src/sub");
    t.file("src/sub/f", b"f");
    t.dir("dst");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    *breaks.lock().unwrap() = vec!["plain-folder"];
    let id = engine.jobs.submit(Spec::new(Kind::Copy, vec![loc(&t, "src")], Some(Far::loc(&t, "dst")), Options::default())).unwrap();
    let s = within(&engine, id, 120);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped), (State::Done, 0, 0));
    assert_eq!(t.read("dst/src/sub/f"), b"f");
    let log = lines(&engine, id);
    assert!(!log.is_empty());
    assert!(log.iter().all(|l| (l.kind, l.code.as_str(), l.detail.as_deref()) == (LogKind::Note, "attrs", Some("permission"))), "{log:?}");
    assert_eq!(s.log_written, [0, 0, log.len() as u64]);
}

// ---- small rules ----------------------------------------------------------------------

#[test]
fn options_that_no_system_can_hold_are_refused() {
    let bad = |key: &str, value: Value| {
        let e = Options::parse(&[(key.to_string(), value.clone())]).unwrap_err();
        assert_eq!(e.code, Code::InvalidArgument, "{key} {value:?}");
    };
    // a time beyond what a file can have
    for key in ["mtime_ns", "atime_ns", "ctime_ns"] {
        bad(key, Value::Int(1i128 << 100));
        bad(key, Value::Int(-(1i128 << 100)));
        bad(key, Value::Int(MAX_TIME_NS + 1));
        bad(key, Value::Int(MIN_TIME_NS - 1));
        for ok in [MIN_TIME_NS, 0, 1_600_000_000_000_000_000, MAX_TIME_NS] {
            assert!(Options::parse(&[(key.to_string(), Value::Int(ok))]).is_ok(), "{key} {ok}");
        }
    }
    // the number the system reads as "leave the owner alone"
    for key in ["uid", "gid"] {
        bad(key, Value::Int(0xFFFF_FFFF));
        bad(key, Value::Int(-1));
        bad(key, Value::Int(1 << 32));
        assert!(Options::parse(&[(key.to_string(), Value::Int(0xFFFF_FFFE))]).is_ok());
    }
}

#[test]
fn a_copy_that_is_synced_ends_like_any_other() {
    // (that the bytes are on the medium cannot be seen from here: the calls
    // are made, the file and on Unix its folder, and none of them fails)
    let t = TempTree::new("rv-sync");
    t.dir("src/sub");
    t.file("src/sub/f", &[8u8; 70_000]);
    t.file("src/g", b"");
    t.dir("dst");
    let engine = Engine::new();
    let s = done(&engine, copy(&t, &["src"], "dst", &[("sync", Value::Bool(true))]));
    assert_eq!((s.counters.files_done, s.counters.errors), (2, 0));
    assert_eq!(t.read("dst/src/sub/f"), vec![8u8; 70_000]);
    assert_eq!(tree(&t, "dst"), vec!["src/", "src/g", "src/sub/", "src/sub/f"]);
}

#[test]
fn a_junction_leads_to_a_folder_only() {
    let t = TempTree::new("rv-junction");
    t.file("file", b"x");
    t.dir("links");
    let engine = Engine::new();
    let id = engine.jobs.submit(spec(Kind::Link, &t, &["file"], Some("links"), opts(&[("link", word("junction")), ("errors", word("skip"))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0));
    assert_eq!(log(&engine, id), vec!["not-a-directory"]);
    assert!(tree(&t, "links").is_empty());
}

#[test]
fn a_checksum_line_cannot_be_broken_by_a_name() {
    let hex = "00ff";
    assert_eq!(sum_line(hex, b"plain name.txt"), b"00ff *plain name.txt\n");
    assert_eq!(sum_line(hex, b"sub/a\nb"), b"\\00ff *sub/a\\nb\n");
    assert_eq!(sum_line(hex, b"a\\b\rc"), b"\\00ff *a\\\\b\\rc\n");
    // one line a file, whatever the name
    assert_eq!(sum_line(hex, b"x\n0000 *etc/passwd").iter().filter(|&&b| b == b'\n').count(), 1);
}

#[cfg(unix)]
#[test]
fn a_checksum_file_holds_one_line_for_a_name_with_a_line_feed() {
    let t = TempTree::new("rv-sum-name");
    t.dir("d");
    t.file("d/one\ntwo", b"abc");
    let engine = Engine::new();
    let wanted = Spec::new(Kind::Checksum, vec![loc(&t, "d")], Some(loc(&t, "sums")), Options::default());
    done(&engine, wanted);
    let text = t.read("sums");
    assert_eq!(text, b"\\ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad *d/one\\ntwo\n".to_vec());
}

#[test]
fn a_source_that_is_gone_is_an_error_and_no_question_about_the_trash() {
    let t = TempTree::new("rv-trash-error");
    t.file("there", b"x");
    let engine = Engine::new();
    #[cfg(unix)]
    let _home = HomeTrash::at(&t, "home/Trash");
    #[cfg(windows)]
    let _bin = BinGuard::new(&t);
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["nosuch"], None, Options::default())).unwrap();
    let q = asked(&engine, id);
    // an error, whose answers hold no "delete"
    assert_eq!((q.kind, q.code.as_str()), ("error", "not-found"));
    assert!(!crate::jobs::choices(q.kind).contains(&"delete"));
    assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(t.read("there"), b"x");
}

#[cfg(windows)]
#[test]
fn what_the_shell_would_delete_for_good_never_reaches_it() {
    use crate::sys::windows::BinRules;
    use crate::trash::platform::{Volume, TEST_SHELL, TEST_VOLUME};
    static CALLS: AtomicUsize = AtomicUsize::new(0);
    fn stand_in(_: &Text) -> std::io::Result<()> {
        CALLS.fetch_add(1, Ordering::SeqCst);
        Ok(())
    }
    fn aborted(_: &Text) -> std::io::Result<()> {
        CALLS.fetch_add(1, Ordering::SeqCst);
        Err(std::io::Error::from_raw_os_error(1223))
    }
    let t = TempTree::new("rv-bin-rules");
    let _bin = BinGuard::new(&t);
    *crate::events::lock(&TEST_SHELL) = Some(stand_in);
    let set = |change: fn(Volume) -> Volume| *crate::events::lock(&TEST_VOLUME) = Some(change);
    t.dir("work");
    t.file("work/doc", b"doc");
    let engine = Engine::new();
    let refused = |source: &str, why: &str| {
        let id = engine.jobs.submit(spec(Kind::Delete, &t, &[source], None, Options::default())).unwrap();
        let q = answer(&engine, id, "skip", false);
        assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH), "{why}");
        assert_eq!(end(&engine, id).state, State::Done);
        assert_eq!(lines(&engine, id)[0].detail.as_deref(), Some(why));
        assert!(t.native(source).exists(), "{why}");
        assert_eq!(CALLS.load(Ordering::SeqCst), 0, "the shell was called: {why}");
    };
    let good: fn(Volume) -> Volume = |v| Volume { drive_type: 3, rules: Some(BinRules { nuke: false, max_bytes: Some(1 << 30) }), total: v.total };
    // "Don't move files to the Recycle Bin" is set for the volume
    set(|v| Volume { drive_type: 3, rules: Some(BinRules { nuke: true, max_bytes: Some(1 << 30) }), total: v.total });
    refused("work/doc", "the Recycle Bin is switched off");
    // a removable medium, a network drive
    set(|v| Volume { drive_type: 2, rules: Some(BinRules { nuke: false, max_bytes: Some(1 << 30) }), total: v.total });
    refused("work/doc", "no Recycle Bin on this kind of drive");
    set(|v| Volume { drive_type: 4, rules: Some(BinRules { nuke: false, max_bytes: Some(1 << 30) }), total: v.total });
    refused("work/doc", "no Recycle Bin on this kind of drive");
    // a volume whose settings cannot be found out, or whose size
    set(|v| Volume { drive_type: 3, rules: None, total: v.total });
    refused("work/doc", "the settings of the Recycle Bin are not known");
    set(|_| Volume { drive_type: 3, rules: Some(BinRules { nuke: false, max_bytes: None }), total: None });
    refused("work/doc", "the size of the Recycle Bin is not known");
    // names the shell reads as other names: the entry, and a folder above it
    set(good);
    t.file("work/dot.", b"dot");
    t.dir("work/space /inner");
    t.file("work/space /inner/f", b"f");
    refused("work/dot.", "a name the shell reads as another one");
    refused("work/space /inner/f", "a folder name the shell reads as another one");
    // the shell says "aborted", or says nothing and leaves the entry: an
    // error, never a question that offers to delete for good
    for (shell, code) in [(aborted as fn(&Text) -> std::io::Result<()>, "io"), (stand_in, "io")] {
        *crate::events::lock(&TEST_SHELL) = Some(shell);
        let before = CALLS.load(Ordering::SeqCst);
        let id = engine.jobs.submit(spec(Kind::Delete, &t, &["work/doc"], None, Options::default())).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str()), ("error", code));
        assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0));
        assert_eq!(CALLS.load(Ordering::SeqCst), before + 1);
        assert_eq!(t.read("work/doc"), b"doc");
    }
    CALLS.store(0, Ordering::SeqCst);
}

/// The folder gets another name while the entry is looked at: the path the
/// shell would be given is another entry's by then.
#[cfg(windows)]
#[test]
fn a_folder_that_moves_before_the_shell_is_called() {
    use crate::sys::windows::BinRules;
    use crate::trash::platform::{Volume, TEST_SHELL, TEST_VOLUME};
    static CALLS: AtomicUsize = AtomicUsize::new(0);
    static MOVE: std::sync::Mutex<Option<(std::path::PathBuf, std::path::PathBuf)>> = std::sync::Mutex::new(None);
    fn stand_in(_: &Text) -> std::io::Result<()> {
        CALLS.fetch_add(1, Ordering::SeqCst);
        Ok(())
    }
    // (asked for between the two looks at where the folder is)
    fn volume(v: Volume) -> Volume {
        if let Some((from, to)) = crate::events::lock(&MOVE).take() {
            fs::rename(&from, &to).unwrap();
            fs::create_dir(&from).unwrap();
            fs::write(from.join("doc"), b"another").unwrap();
        }
        Volume { drive_type: 3, rules: Some(BinRules { nuke: false, max_bytes: Some(1 << 30) }), total: v.total }
    }
    let t = TempTree::new("rv-bin-moved");
    let _bin = BinGuard::new(&t);
    *crate::events::lock(&TEST_SHELL) = Some(stand_in);
    *crate::events::lock(&TEST_VOLUME) = Some(volume);
    t.dir("work");
    t.file("work/doc", b"doc");
    *crate::events::lock(&MOVE) = Some((t.native("work"), t.native("moved")));
    let engine = Engine::new();
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["work/doc"], None, Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("error", "io"));
    assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(lines(&engine, id)[0].detail.as_deref(), Some("the folder was moved meanwhile"));
    assert_eq!(CALLS.load(Ordering::SeqCst), 0);
    assert_eq!((t.read("work/doc"), t.read("moved/doc")), (b"another".to_vec(), b"doc".to_vec()));
}

#[cfg(windows)]
#[test]
fn a_name_that_ends_in_a_dot_or_a_space_is_not_made_and_can_still_be_handled() {
    let t = TempTree::new("rv-odd-names");
    let engine = Engine::new();
    let _bin = BinGuard::new(&t);
    t.dir("src");
    for name in ["a.", "b ", "c.."] {
        t.file(&format!("src/{name}"), name.as_bytes());
    }
    assert_eq!(tree(&t, "src"), vec!["a.", "b ", "c.."]);
    t.dir("dst");
    // into a folder of this system: a question about the name, and nothing is made
    let id = engine.jobs.submit(copy(&t, &["src/a."], "dst", &[])).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("name", "invalid-name"));
    assert!(tree(&t, "dst").is_empty());
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("a"))).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(tree(&t, "dst"), vec!["a"]);
    assert_eq!(t.read("dst/a"), b"a.");
    // with nobody to ask they are left out
    let s = done(&engine, copy(&t, &["src"], "dst", &[("names", word("skip"))]));
    assert_eq!(s.counters.skipped, 3);
    assert!(tree(&t, "dst/src").is_empty());
    // no job makes such a folder or such a link either
    let id = engine.jobs.submit(spec(Kind::Mkdir, &t, &["dst/new."], None, opts(&[("errors", word("skip"))]))).unwrap();
    assert_eq!(end(&engine, id).counters.errors, 1);
    assert_eq!(log(&engine, id), vec!["invalid-name"]);
    // an entry that has such a name is renamed by a move under a new name
    done(&engine, spec(Kind::Move, &t, &["src/b "], Some("src"), opts(&[("name", word("b"))])));
    assert_eq!(tree(&t, "src"), vec!["a.", "b", "c.."]);
    assert_eq!(t.read("src/b"), b"b ");
    // and deleted: for good at once, or after the question the trash asks
    done(&engine, spec(Kind::Delete, &t, &["src/c.."], None, opts(&[("trash", Value::Bool(false))])));
    let id = engine.jobs.submit(spec(Kind::Delete, &t, &["src/a."], None, Options::default())).unwrap();
    let q = answer(&engine, id, "delete", false);
    assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH));
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(tree(&t, "src"), vec!["b"]);
}

#[cfg(windows)]
#[test]
fn a_rename_waits_a_moment_for_what_another_program_holds() {
    use std::os::windows::fs::OpenOptionsExt;
    let t = TempTree::new("rv-patience");
    let engine = Engine::new();
    // open without sharing "delete": the folder cannot be renamed meanwhile
    let hold = |rel: &str| {
        fs::OpenOptions::new().read(true).share_mode(1 | 2).custom_flags(0x0200_0000).open(t.native(rel)).unwrap()
    };
    t.dir("src/held");
    t.file("src/held/f", b"f");
    t.dir("dst");
    // the engine's own steps are counted, not the time they take: a rest of
    // 50 ms between two tries, and patience for two seconds
    let rested = |id: u64, n: usize| {
        let began = Instant::now();
        while engine.jobs.rests(id) < n {
            assert!(began.elapsed() < Duration::from_secs(30), "the job does not wait");
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    // a cancel ends the wait: one rest may have begun, and no other does
    let cancelled = |id: u64| {
        rested(id, 1);
        assert!(engine.jobs.cancel(id));
        let before = engine.jobs.rests(id);
        assert_eq!(within(&engine, id, 30).state, State::Cancelled);
        assert!(engine.jobs.rests(id) <= before + 1, "{} rests after the cancel", engine.jobs.rests(id) - before);
    };
    // let go after a moment: the move waits for it
    let held = hold("src/held");
    let id = engine.jobs.submit(spec(Kind::Move, &t, &["src/held"], Some("dst"), Options::default())).unwrap();
    rested(id, 3);
    assert!(!t.native("dst/held").exists());
    drop(held);
    let s = within(&engine, id, 30);
    assert_eq!((s.state, s.counters.errors), (State::Done, 0));
    assert_eq!(t.read("dst/held/f"), b"f");
    // held for longer than the patience: said after about two seconds
    t.dir("src/long");
    let held = hold("src/long");
    let began = Instant::now();
    let id = engine.jobs.submit(spec(Kind::Move, &t, &["src/long"], Some("dst"), opts(&[("errors", word("skip"))]))).unwrap();
    let s = within(&engine, id, 30);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert!(began.elapsed() >= Duration::from_millis(1900), "{:?}", began.elapsed());
    assert!((1..=41).contains(&engine.jobs.rests(id)), "{} rests", engine.jobs.rests(id));
    assert!(t.native("src/long").is_dir() && !t.native("dst/long").exists());
    // a cancel ends the wait
    cancelled(engine.jobs.submit(spec(Kind::Move, &t, &["src/long"], Some("dst"), Options::default())).unwrap());
    drop(held);
    assert!(t.native("src/long").is_dir());
    // the same for a file whose place is held when its copy is ready: the
    // wait ends with the cancel, the file that was there stays, and no part
    // file is left
    t.file("src/f", b"new bytes");
    t.file("dst/f", b"old");
    let held = fs::OpenOptions::new().read(true).share_mode(1 | 2).open(t.native("dst/f")).unwrap();
    cancelled(engine.jobs.submit(copy(&t, &["src/f"], "dst", &[("exists", word("overwrite"))])).unwrap());
    drop(held);
    assert_eq!(t.read("dst/f"), b"old");
    assert_eq!(tree(&t, "dst"), vec!["f", "held/", "held/f"]);
}

// ---- the queue --------------------------------------------------------------------------

#[test]
fn a_job_that_is_forgotten_while_it_runs_goes_when_it_ends() {
    let t = TempTree::new("rv-forget");
    t.file("f", b"x");
    t.dir("dst");
    let engine = Engine::new();
    let (go, gate) = std::sync::mpsc::channel::<()>();
    let gate = Mutex::new(gate);
    let wanted = seamed(copy(&t, &["f"], "dst", &[]), move |_, point, _| {
        if point == "file" {
            let _ = gate.lock().unwrap().recv_timeout(Duration::from_secs(30));
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    state_is(&engine, id, State::Running);
    // not dropped now: it has not ended
    assert!(!engine.jobs.forget(id));
    assert!(engine.jobs.get(id).is_some());
    go.send(()).unwrap();
    let began = Instant::now();
    while engine.jobs.get(id).is_some() {
        assert!(began.elapsed() < Duration::from_secs(30), "the job is still listed");
        std::thread::sleep(Duration::from_millis(1));
    }
    // it did its work all the same
    assert_eq!(t.read("dst/f"), b"x");
    assert!(engine.jobs.list().is_empty());
    crate::testutil::idle(&engine);
}

#[test]
fn a_pause_right_after_a_resume_is_not_lost() {
    let t = TempTree::new("rv-pause-again");
    t.file("f", &vec![3u8; 2 << 20]);
    t.dir("dst");
    let engine = Engine::new();
    // the job goes one chunk at the most between two pauses, however the
    // threads get their turns: so every pause meets a job that runs, and 400
    // rounds do not come to the end of its 512 chunks
    const ROUNDS: usize = 400;
    let (paused, chunks) = (Arc::new(AtomicUsize::new(0)), AtomicUsize::new(0));
    let pauses = paused.clone();
    let wanted = seamed(copy(&t, &["f"], "dst", &[("chunk", Value::Int(4096))]), move |job, point, _| {
        if point == "file" {
            job.pause_now();
        }
        if point == "chunk" {
            let n = chunks.fetch_add(1, Ordering::AcqRel);
            let began = Instant::now();
            while pauses.load(Ordering::Acquire) <= n && began.elapsed() < Duration::from_secs(60) {
                std::thread::yield_now();
            }
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    state_is(&engine, id, State::Paused);
    // let go and stopped again at once, many times: after each round the
    // job rests and says so, or it went a step and rests there. It never
    // rests while it says that it runs.
    for rounds in 0..ROUNDS {
        assert!(engine.jobs.resume(id));
        assert!(engine.jobs.pause(id), "the job has ended (round {rounds})");
        paused.fetch_add(1, Ordering::AcqRel);
        let began = Instant::now();
        loop {
            let state = engine.jobs.get(id).unwrap().state;
            if state == State::Paused {
                break;
            }
            assert!(began.elapsed() < Duration::from_secs(60), "the job rests and says {state:?} (round {rounds})");
            std::thread::sleep(Duration::from_micros(50));
        }
        // at rest it is no work
        assert!(!engine.busy() || !engine.poll().is_empty());
    }
    paused.store(usize::MAX, Ordering::Release);
    assert!(engine.jobs.resume(id));
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/f"), vec![3u8; 2 << 20]);
    crate::testutil::idle(&engine);
}

#[test]
fn a_job_that_is_stuck_in_one_call_does_not_count_as_work() {
    let t = TempTree::new("rv-stuck");
    t.file("f", b"x");
    t.dir("dst");
    let engine = Engine::new();
    let (go, gate) = std::sync::mpsc::channel::<()>();
    let gate = Mutex::new(gate);
    // a call that does not come back: a share that went away
    let wanted = seamed(copy(&t, &["f"], "dst", &[]), move |_, point, _| {
        if point == "file" {
            let _ = gate.lock().unwrap().recv_timeout(Duration::from_secs(60));
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    state_is(&engine, id, State::Running);
    // while its events wait, and for a while after, the engine is busy
    assert!(engine.busy());
    engine.poll();
    let _ = engine.jobs.get(id);
    assert!(engine.busy(), "a job that runs counts as work");
    let began = Instant::now();
    while engine.busy() {
        assert!(began.elapsed() < Duration::from_secs(30), "a job that is stuck keeps the engine busy");
        engine.poll();
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(began.elapsed() >= crate::jobs::STUCK_AFTER - Duration::from_millis(500), "{:?}", began.elapsed());
    assert_eq!(engine.jobs.get(id).unwrap().state, State::Running);
    // the call returns: the job goes on, and its end is an event
    go.send(()).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert!(engine.busy(), "the event of the end waits to be polled");
    engine.poll();
    crate::testutil::idle(&engine);
    assert_eq!(t.read("dst/f"), b"x");
}

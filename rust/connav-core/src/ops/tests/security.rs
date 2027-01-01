//! Tests of what a job must never do: leave the trees it was given, write
//! through a link, widen the rights of something that was there.

use std::fs;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use super::*;

/// The path below the test folder, with `/`.
fn rel(t: &TempTree, path: &Text) -> String {
    let full = path.to_string_lossy();
    full[t.root.to_string_lossy().len() + 1..].replace('\\', "/")
}

/// Somebody swaps the folder `at` for a link to the folder `target`; the
/// folder keeps its content under the name `at`.real. False where the
/// system does not let a folder be renamed in that moment (Windows, when
/// something below it is open).
fn swap_for_link(t: &TempTree, at: &str, target: &str) -> bool {
    match fs::rename(t.native(at), t.native(&format!("{at}.real"))) {
        Ok(()) => {
            folder_link(t, target, at);
            true
        }
        Err(e) => {
            assert!(cfg!(windows), "{e}");
            eprintln!("the system lets nobody rename {at} now ({e}): no swap");
            false
        }
    }
}

fn remove_link(t: &TempTree, at: &str) {
    #[cfg(unix)]
    fs::remove_file(t.native(at)).unwrap();
    #[cfg(windows)]
    fs::remove_dir(t.native(at)).unwrap();
}

/// A tree with one file two folders down, and a folder outside it that no
/// job may touch.
fn planted(tag: &str) -> Arc<TempTree> {
    let t = Arc::new(TempTree::new(tag));
    t.dir("tree/a/b");
    t.file("tree/a/b/inside.txt", b"inside");
    t.file("tree/top.txt", b"top");
    t.dir("outside/b");
    t.file("outside/b/secret.txt", &[b'k'; 1000]);
    t
}

fn outside_is_untouched(t: &TempTree) {
    assert_eq!(tree(t, "outside"), vec!["b/", "b/secret.txt"]);
    assert_eq!(t.read("outside/b/secret.txt"), vec![b'k'; 1000]);
}

/// A seam that swaps `at` for a link to `target` when the job is about to
/// enter `when` (the point `point`), once. The flag says whether it did.
fn swapping(spec: Spec, t: &Arc<TempTree>, point: &'static str, when: &'static str, at: &'static str, target: &'static str) -> (Spec, Arc<AtomicBool>) {
    let (t, once, swapped) = (t.clone(), AtomicBool::new(false), Arc::new(AtomicBool::new(false)));
    let flag = swapped.clone();
    let spec = seamed(spec, move |_, at_point, path| {
        if at_point == point && rel(&t, path) == when && !once.swap(true, Ordering::SeqCst) {
            flag.store(swap_for_link(&t, at, target), Ordering::SeqCst);
        }
    });
    (spec, swapped)
}

fn for_good() -> Options {
    opts(&[("trash", Value::Bool(false)), ("errors", word("skip"))])
}

#[test]
fn a_delete_removes_a_link_and_not_what_is_behind_it() {
    // the folder the job is about to enter becomes a link
    let t = planted("sec-del-last");
    let engine = Engine::new();
    let wanted = spec(Kind::Delete, &t, &["tree"], None, opts(&[("trash", Value::Bool(false))]));
    let (wanted, swapped) = swapping(wanted, &t, "enter", "tree/a/b", "tree/a/b", "outside/b");
    let id = engine.jobs.submit(wanted).unwrap();
    // the name is a link now: it is not entered, and the job says so
    let q = asked(&engine, id);
    assert!(swapped.load(Ordering::SeqCst));
    assert_eq!((q.kind, q.code.as_str(), rel(&t, &q.path).as_str()), ("error", "not-a-directory", "tree/a/b"));
    outside_is_untouched(&t);
    // tried again, it goes as the link it is
    assert!(engine.jobs.answer(id, q.id, "retry", false, None).unwrap());
    // the folder above still holds the real folder under its other name
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str(), rel(&t, &q.path).as_str()), ("error", "not-empty", "tree/a"));
    assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(tree(&t, "tree"), vec!["a/", "a/b.real/", "a/b.real/inside.txt"]);
    outside_is_untouched(&t);
}

#[test]
fn a_delete_stays_in_the_folders_it_holds() {
    // a folder above the one the job is in becomes a link
    let t = planted("sec-del-up");
    let engine = Engine::new();
    let (wanted, swapped) = swapping(spec(Kind::Delete, &t, &["tree"], None, for_good()), &t, "enter", "tree/a/b", "tree/a", "outside");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    outside_is_untouched(&t);
    if swapped.load(Ordering::SeqCst) {
        // it went on in the folder it had open, whatever that is called
        // now; the name `a` is a link and is not removed as a folder
        assert_eq!(tree(&t, "tree"), vec!["a", "a.real/"]);
        assert_eq!(log(&engine, id), vec!["not-a-directory"]);
        remove_link(&t, "tree/a");
    } else {
        assert!(tree(&t, "").iter().all(|name| name.starts_with("outside")));
    }
    outside_is_untouched(&t);
}

#[test]
fn a_delete_enters_no_link_that_was_there() {
    let t = planted("sec-del-link");
    folder_link(&t, "outside", "tree/a/out");
    folder_link(&t, "outside/b", "tree/out-b");
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Delete, &t, &["tree"], None, for_good()));
    assert_eq!(s.counters.errors, 0);
    assert_eq!(tree(&t, ""), vec!["outside/", "outside/b/", "outside/b/secret.txt"]);
    // a source that is a link itself goes as the link
    folder_link(&t, "outside", "alias");
    done(&engine, spec(Kind::Delete, &t, &["alias"], None, for_good()));
    outside_is_untouched(&t);
    assert_eq!(tree(&t, "").len(), 3);
}

#[test]
fn a_copy_reads_nothing_outside_its_source() {
    // a folder above: the copy goes on in the folder it holds
    let t = planted("sec-copy-src-up");
    t.dir("dst");
    let engine = Engine::new();
    let copy = |t: &Arc<TempTree>| spec(Kind::Copy, t, &["tree"], Some("dst"), opts(&[("errors", word("skip"))]));
    let (wanted, swapped) = swapping(copy(&t), &t, "enter", "tree/a/b", "tree/a", "outside");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 0));
    assert_eq!(tree(&t, "dst"), vec!["tree/", "tree/a/", "tree/a/b/", "tree/a/b/inside.txt", "tree/top.txt"]);
    if swapped.load(Ordering::SeqCst) {
        remove_link(&t, "tree/a");
    }
    outside_is_untouched(&t);

    // the folder it is about to enter: not entered, nothing of the other
    // place is copied
    let t = planted("sec-copy-src-last");
    t.dir("dst");
    let (wanted, swapped) = swapping(copy(&t), &t, "enter", "tree/a/b", "tree/a/b", "outside/b");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert!(swapped.load(Ordering::SeqCst));
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(log(&engine, id), vec!["not-a-directory"]);
    assert_eq!(tree(&t, "dst"), vec!["tree/", "tree/a/", "tree/top.txt"]);
    outside_is_untouched(&t);
}

#[test]
fn a_copy_writes_nothing_outside_its_destination() {
    // a destination folder above the one the copy writes in becomes a link
    let t = planted("sec-copy-dst-up");
    t.dir("dst");
    let engine = Engine::new();
    let copy = |t: &Arc<TempTree>, exists: &str| spec(Kind::Copy, t, &["tree"], Some("dst"), opts(&[("errors", word("skip")), ("exists", word(exists))]));
    let (wanted, swapped) = swapping(copy(&t, "skip"), &t, "enter", "tree/a/b", "dst/tree/a", "outside");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    outside_is_untouched(&t);
    if swapped.load(Ordering::SeqCst) {
        // written into the folder the job had made and held
        assert_eq!(t.read("dst/tree/a.real/b/inside.txt"), b"inside");
        remove_link(&t, "dst/tree/a");
    } else {
        assert_eq!(t.read("dst/tree/a/b/inside.txt"), b"inside");
    }

    // a destination folder that was there becomes a link before it is
    // looked at: overwrite removes the link, and only the link
    let t = planted("sec-copy-dst-last");
    t.dir("dst/tree/a/b");
    t.file("dst/tree/a/b/old.txt", b"old");
    let (wanted, swapped) = swapping(copy(&t, "overwrite"), &t, "enter", "tree/a/b", "dst/tree/a/b", "outside/b");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert!(swapped.load(Ordering::SeqCst));
    assert_eq!((s.state, s.counters.errors), (State::Done, 0));
    assert_eq!(tree(&t, "dst/tree/a"), vec!["b.real/", "b.real/old.txt", "b/", "b/inside.txt"]);
    outside_is_untouched(&t);
    // told to skip, the link stays and nothing goes through it
    let t = planted("sec-copy-dst-skip");
    t.dir("dst/tree/a/b");
    let (wanted, _) = swapping(copy(&t, "skip"), &t, "enter", "tree/a/b", "dst/tree/a/b", "outside/b");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.skipped), (State::Done, 1));
    outside_is_untouched(&t);
    remove_link(&t, "dst/tree/a/b");

    // a folder the job made becomes a link before the job opens it
    let t = planted("sec-copy-dst-made");
    t.dir("dst");
    let (t2, once) = (t.clone(), AtomicBool::new(false));
    let wanted = seamed(copy(&t, "overwrite"), move |_, point, path| {
        if point == "open" && rel(&t2, path) == "dst/tree/a/b" && !once.swap(true, Ordering::SeqCst) {
            fs::remove_dir(t2.native("dst/tree/a/b")).unwrap();
            folder_link(&t2, "outside/b", "dst/tree/a/b");
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(log(&engine, id), vec!["not-a-directory"]);
    outside_is_untouched(&t);
    remove_link(&t, "dst/tree/a/b");
}

#[test]
fn a_move_across_volumes_stays_in_its_trees() {
    let t = planted("sec-move-up");
    t.dir("dst");
    let engine = Engine::new();
    Far::install(&engine);
    let wanted = Spec::new(Kind::Move, vec![Far::loc(&t, "tree")], Some(loc(&t, "dst")), opts(&[("errors", word("skip"))]));
    let (t2, once, swapped) = (t.clone(), AtomicBool::new(false), Arc::new(AtomicBool::new(false)));
    let flag = swapped.clone();
    let wanted = seamed(wanted, move |_, point, path| {
        let text = Text::from(path.to_string_lossy().trim_start_matches("far:"));
        if point == "enter" && rel(&t2, &text) == "tree/a/b" && !once.swap(true, Ordering::SeqCst) {
            flag.store(swap_for_link(&t2, "tree/a", "outside"), Ordering::SeqCst);
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    outside_is_untouched(&t);
    assert_eq!(t.read("dst/tree/a/b/inside.txt"), b"inside");
    if swapped.load(Ordering::SeqCst) {
        // the files of the real folder were moved; the link is no folder
        // to remove
        assert_eq!(tree(&t, "tree"), vec!["a", "a.real/"]);
        remove_link(&t, "tree/a");
    }
}

#[test]
fn a_folder_size_counts_nothing_behind_a_link() {
    let t = planted("sec-size");
    folder_link(&t, "outside", "tree/out");
    let engine = Engine::new();
    let size = |t: &Arc<TempTree>| spec(Kind::Size, t, &["tree"], None, opts(&[("errors", word("skip"))]));
    let total = |id: u64| engine.jobs.results(id, 0, 10).unwrap().remove(0)[1..].to_vec();
    // a link that was there: one entry of no bytes
    let id = engine.jobs.submit(size(&t)).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(total(id), vec![Value::Int(3), Value::Int(3), Value::Int(9)]);
    // a folder that becomes a link while the job is about to enter it
    let (wanted, swapped) = swapping(size(&t), &t, "enter", "tree/a/b", "tree/a/b", "outside/b");
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert!(swapped.load(Ordering::SeqCst));
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(total(id), vec![Value::Int(2), Value::Int(3), Value::Int(3)]);
    // a folder above it: the job counts the folder it holds
    let t = planted("sec-size-up");
    let (wanted, swapped) = swapping(size(&t), &t, "enter", "tree/a/b", "tree/a", "outside");
    let id = engine.jobs.submit(wanted).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(total(id), vec![Value::Int(2), Value::Int(3), Value::Int(9)]);
    if swapped.load(Ordering::SeqCst) {
        remove_link(&t, "tree/a");
    }
}

#[test]
fn a_name_that_cannot_be_one_writes_nowhere() {
    let t = Arc::new(TempTree::new("sec-names"));
    t.dir("src");
    t.file("src/f.txt", b"data");
    t.dir("dst/sub");
    let engine = Engine::new();
    let mut bad = vec!["", ".", "..", "../evil", "sub/evil", "x\0y"];
    if cfg!(windows) {
        bad.extend(["..\\evil", "sub\\evil", "f.txt:stream", "CON", "nul.txt", "COM1", "lpt9.log"]);
    }
    let before = tree(&t, "");
    for name in &bad {
        // nobody to ask: left out, with the code
        let named = opts(&[("name", word(name)), ("names", word("skip")), ("exists", word("overwrite"))]);
        for kind in [Kind::Copy, Kind::Move, Kind::Link] {
            let id = engine.jobs.submit(spec(kind, &t, &["src/f.txt"], Some("dst"), named.clone())).unwrap();
            let s = end(&engine, id);
            assert_eq!((s.state, s.counters.skipped, s.counters.files_done), (State::Done, 1, 0), "{name:?}");
            assert_eq!(log(&engine, id), vec!["invalid-name"], "{name:?}");
            assert_eq!(tree(&t, ""), before, "{name:?}");
        }
    }
    // asked: a question with the code; a new name that is none either is
    // asked about again
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src/f.txt"], Some("dst"), opts(&[("name", word("../evil"))]))).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("name", "invalid-name"));
    assert_eq!(q.path, t.path("src/f.txt"));
    assert_eq!(q.other, Some(t.path("dst")));
    assert_eq!(engine.jobs.answer(id, q.id, "rename", false, None).unwrap_err().code, Code::InvalidArgument);
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from(".."))).unwrap());
    let again = asked(&engine, id);
    assert!(again.id > q.id);
    assert!(engine.jobs.answer(id, again.id, "rename", false, Some(Text::from("good name.txt"))).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/good name.txt"), b"data");
    // a new name given for a file that is there is checked too
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src/f.txt"], Some("dst"), opts(&[("name", word("good name.txt")), ("names", word("skip"))]))).unwrap();
    let q = asked(&engine, id);
    assert_eq!(q.kind, "exists");
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("../evil"))).unwrap());
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.skipped), (State::Done, 1));
    assert_eq!(tree(&t, ""), vec!["dst/", "dst/good name.txt", "dst/sub/", "src/", "src/f.txt"]);
    // folders to make: the same rule for every name on the way
    let id = engine.jobs.submit(spec(Kind::Mkdir, &t, &["made"], None, for_good())).unwrap();
    assert_eq!(end(&engine, id).counters.files_done, 1);
    if cfg!(windows) {
        let id = engine.jobs.submit(spec(Kind::Mkdir, &t, &["made/CON/below"], None, for_good())).unwrap();
        assert_eq!(end(&engine, id).counters.errors, 1);
        assert_eq!(log(&engine, id), vec!["invalid-name"]);
        assert!(tree(&t, "made").is_empty());
    }
}

/// A symbolic link to a file; false where this user may not make one.
fn file_link(t: &TempTree, target: &str, at: &str) -> bool {
    #[cfg(unix)]
    let made = std::os::unix::fs::symlink(t.native(target), t.native(at));
    #[cfg(windows)]
    let made = std::os::windows::fs::symlink_file(t.native(target), t.native(at));
    if made.is_err() {
        eprintln!("symbolic links are not permitted here: that part of the test is skipped");
    }
    made.is_ok()
}

#[test]
fn append_and_resume_write_only_into_the_file_that_was_asked_about() {
    let t = Arc::new(TempTree::new("sec-append"));
    let engine = Engine::new();
    let source: Vec<u8> = (0..40u8).map(|i| b'a' + i % 26).collect();
    let fresh = |t: &TempTree| {
        t.dir("dst");
        let _ = fs::remove_file(t.native("dst/f"));
        t.file("f", &source);
        t.file("dst/f", &source[..10]);
        t.file("victim", b"victim");
    };
    let ask = |t: &TempTree| {
        let id = engine.jobs.submit(spec(Kind::Copy, t, &["f"], Some("dst"), Options::default())).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.dst_size), ("exists", Some(10)));
        (id, q)
    };

    // between the question and the answer the name becomes a link to a
    // file the user never named
    fresh(&t);
    let (id, q) = ask(&t);
    fs::remove_file(t.native("dst/f")).unwrap();
    if file_link(&t, "victim", "dst/f") {
        for choice in ["append", "resume"] {
            let q = asked(&engine, id);
            assert!(engine.jobs.answer(id, q.id, choice, false, None).unwrap());
            if choice == "append" {
                // nothing was written; the job looked again and asks about
                // what is there now
                let again = asked(&engine, id);
                assert!(again.id > q.id);
                assert_eq!(again.kind, "exists");
                assert_eq!(t.read("victim"), b"victim");
            }
        }
        // a link is not appended to: the file is left out
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.skipped, s.counters.files_done), (State::Done, 1, 0));
        // (the second line: what the answer left out)
        assert_eq!(log(&engine, id), vec![CHANGED, SKIPPED]);
        assert_eq!(t.read("victim"), b"victim");
        assert!(fs::symlink_metadata(t.native("dst/f")).unwrap().file_type().is_symlink());
    } else {
        assert!(engine.jobs.cancel(id));
        end(&engine, id);
        let _ = q;
    }

    // the file got longer since the question: a resume must not go on
    // where the old length was
    fresh(&t);
    let (id, q) = ask(&t);
    t.file("dst/f", &source[..14]);
    assert!(engine.jobs.answer(id, q.id, "resume", false, None).unwrap());
    let again = asked(&engine, id);
    assert_eq!(again.dst_size, Some(14));
    assert_eq!(t.read("dst/f"), &source[..14]);
    assert!(engine.jobs.answer(id, again.id, "resume", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/f"), source);
    assert_eq!(log(&engine, id), vec![CHANGED]);

    // shorter
    fresh(&t);
    let (id, q) = ask(&t);
    t.file("dst/f", &source[..4]);
    assert!(engine.jobs.answer(id, q.id, "append", false, None).unwrap());
    let again = asked(&engine, id);
    assert_eq!(again.dst_size, Some(4));
    assert_eq!(t.read("dst/f"), &source[..4]);
    assert!(engine.jobs.answer(id, again.id, "append", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/f"), [&source[..4], &source[..]].concat());

    // another file of the same length took the name
    fresh(&t);
    let (id, q) = ask(&t);
    t.file("dst/other", b"0123456789");
    fs::rename(t.native("dst/other"), t.native("dst/f")).unwrap();
    assert!(engine.jobs.answer(id, q.id, "append", false, None).unwrap());
    let again = asked(&engine, id);
    assert_eq!(t.read("dst/f"), b"0123456789");
    assert!(engine.jobs.answer(id, again.id, "skip", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(t.read("dst/f"), b"0123456789");

    // a file that keeps changing is asked about three times more, then it
    // is an error
    fresh(&t);
    let t2 = t.clone();
    let grows = seamed(spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[("exists", word("append")), ("errors", word("skip"))])), move |_, point, _| {
        if point == "file" {
            use std::io::Write;
            fs::OpenOptions::new().append(true).open(t2.native("dst/f")).unwrap().write_all(b"+").unwrap();
        }
    });
    let id = engine.jobs.submit(grows).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 1, 0));
    assert_eq!(log(&engine, id), vec![CHANGED; 4]);
    assert_eq!(t.read("dst/f"), [&source[..10], b"++++"].concat());

    // the destination is a second name of another file: that is the file
    // the user was asked about, and it is appended to
    fresh(&t);
    fs::remove_file(t.native("dst/f")).unwrap();
    fs::hard_link(t.native("victim"), t.native("dst/f")).unwrap();
    done(&engine, spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[("exists", word("append"))])));
    assert_eq!(t.read("victim"), [b"victim", &source[..]].concat());
}

#[cfg(unix)]
#[test]
fn rights_go_only_onto_what_the_job_made() {
    use std::os::unix::fs::PermissionsExt;
    let t = Arc::new(TempTree::new("sec-modes"));
    let engine = Engine::new();
    let mode = |rel: &str| fs::symlink_metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
    let chmod = |rel: &str, bits: u32| fs::set_permissions(t.native(rel), fs::Permissions::from_mode(bits)).unwrap();
    let umask = crate::sys::unix::umask();
    t.dir("src/sub");
    t.dir("dst");
    t.file("src/f", b"0123456789");
    t.file("src/sub/g", b"g");
    chmod("src/f", 0o644);
    chmod("src/sub", 0o755);
    chmod("src", 0o755);
    let copy = |exists: &str| spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word(exists))]));

    // new entries get the source's mode
    done(&engine, copy("skip"));
    assert_eq!((mode("dst/src"), mode("dst/src/sub"), mode("dst/src/f")), (0o755, 0o755, 0o644));

    // a private file that is appended to, or completed, stays private
    for choice in ["append", "resume"] {
        t.file("dst/src/f", b"0123");
        t.file("dst/src/sub/g", b"");
        chmod("dst/src/f", 0o600);
        chmod("dst/src", 0o700);
        chmod("dst/src/sub", 0o700);
        done(&engine, copy(choice));
        assert_eq!(mode("dst/src/f"), 0o600, "{choice}");
        // and the folders that were there keep their own
        assert_eq!((mode("dst/src"), mode("dst/src/sub")), (0o700, 0o700), "{choice}");
    }
    assert_eq!(t.read("dst/src/f"), b"0123456789");
    // a file that is replaced is a new file: the source's mode
    done(&engine, copy("overwrite"));
    assert_eq!((mode("dst/src/f"), mode("dst/src")), (0o644, 0o700));

    // a folder the job makes is private while it is filled
    fs::remove_dir_all(t.native("dst/src")).unwrap();
    chmod("src", 0o750);
    let seen = Arc::new(Mutex::new(Vec::new()));
    let (seen2, t2) = (seen.clone(), t.clone());
    let watched = seamed(copy("skip"), move |_, point, _| {
        if point == "file" {
            let bits = fs::metadata(t2.native("dst/src")).unwrap().permissions().mode() & 0o7777;
            seen2.lock().unwrap().push(bits);
        }
    });
    done(&engine, watched);
    assert_eq!(*seen.lock().unwrap(), vec![0o700, 0o700]);
    assert_eq!((mode("dst/src"), mode("dst/src/sub")), (0o750, 0o755));
    // without `keep_mode`: what a new folder and a new file get
    fs::remove_dir_all(t.native("dst/src")).unwrap();
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("keep_mode", Value::Bool(false))])));
    assert_eq!((mode("dst/src"), mode("dst/src/f")), (0o777 & !umask, 0o666 & !umask));
    // a job that is stopped leaves the folder it made private
    fs::remove_dir_all(t.native("dst/src")).unwrap();
    let files = AtomicUsize::new(0);
    let stopped = seamed(copy("skip"), move |job, point, _| {
        // at the second file: the folder holds a finished file by then
        if point == "file" && files.fetch_add(1, Ordering::SeqCst) == 1 {
            job.ctl.cancel();
        }
    });
    let id = engine.jobs.submit(stopped).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(mode("dst/src"), 0o700);
    assert_eq!(tree(&t, "dst/src").iter().filter(|name| !name.ends_with('/')).count(), 1);

    // set-user-id, set-group-id and sticky: never unless asked for
    t.dir("bits");
    t.dir("out");
    t.file("bits/suid", b"x");
    t.file("bits/sgid", b"x");
    chmod("bits/suid", 0o4755);
    chmod("bits/sgid", 0o2755);
    done(&engine, spec(Kind::Copy, &t, &["bits/suid", "bits/sgid"], Some("out"), Options::default()));
    assert_eq!((mode("out/suid"), mode("out/sgid")), (0o755, 0o755));
    // asked for: the new file is this user's, as the source is, so
    // set-user-id stays; set-group-id needs the owner to be kept
    done(&engine, spec(Kind::Copy, &t, &["bits/suid", "bits/sgid"], Some("out"), opts(&[("keep_setid", Value::Bool(true)), ("exists", word("overwrite"))])));
    assert_eq!((mode("out/suid"), mode("out/sgid")), (0o4755, 0o755));
    // the same across volumes, as a move that has to copy
    Far::install(&engine);
    t.dir("moved");
    let far = Spec::new(Kind::Move, vec![Far::loc(&t, "bits/suid")], Some(loc(&t, "moved")), Options::default());
    done(&engine, far);
    assert_eq!(mode("moved/suid"), 0o755);

    // a set-user-id file of another user, copied by this one: the copy
    // belongs to this user and must not carry the bit, whatever was asked
    let foreign = ["/usr/bin/passwd", "/usr/bin/su", "/bin/su", "/usr/bin/chsh", "/usr/bin/newgrp", "/usr/bin/mount"].into_iter().find(|path| {
        use std::os::unix::fs::MetadataExt;
        fs::metadata(path).is_ok_and(|m| m.mode() & 0o4000 != 0 && m.uid() != crate::sys::unix::euid() && fs::File::open(path).is_ok())
    });
    match foreign {
        Some(path) => {
            let source = Location::local(&Text::from(path)).unwrap();
            let name = source.name().to_string_lossy();
            let wanted = Spec::new(Kind::Copy, vec![source], Some(loc(&t, "out")), opts(&[("keep_setid", Value::Bool(true))]));
            done(&engine, wanted);
            assert_eq!(mode(&format!("out/{name}")) & 0o7000, 0, "{path}");
        }
        None => eprintln!("no set-user-id file of another user is readable here: that part of the test is skipped"),
    }
}

#[cfg(windows)]
#[test]
fn attribute_bits_go_only_onto_what_the_job_made() {
    use std::os::windows::fs::MetadataExt;
    let t = Arc::new(TempTree::new("sec-bits"));
    let engine = Engine::new();
    let bits = |rel: &str| fs::metadata(t.native(rel)).unwrap().file_attributes() & 0x7;
    let set = |rel: &str, mask: i128| {
        done(&engine, spec(Kind::Attrs, &t, &[rel], None, opts(&[("attrs_set", Value::Int(mask)), ("attrs_clear", Value::Int(0x7 & !mask))])));
    };
    t.dir("src/sub");
    t.dir("dst");
    t.file("src/f", b"0123456789");
    // the source: read-only and hidden; its folder: hidden
    set("src/f", 0x3);
    set("src/sub", 0x2);
    let copy = |exists: &str| spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[("exists", word(exists))]));
    // new entries get the source's bits
    done(&engine, copy("skip"));
    assert_eq!((bits("dst/src/f"), bits("dst/src/sub"), bits("dst/src")), (0x3, 0x2, 0));
    // a file that is appended to or completed keeps its own bits, and a
    // folder that was there keeps its own
    for choice in ["append", "resume"] {
        set("dst/src/f", 0);
        t.file("dst/src/f", b"0123");
        set("dst/src/f", 0x4);
        set("dst/src/sub", 0);
        set("dst/src", 0x2);
        done(&engine, copy(choice));
        assert_eq!((bits("dst/src/f"), bits("dst/src/sub"), bits("dst/src")), (0x4, 0, 0x2), "{choice}");
    }
    assert_eq!(t.read("dst/src/f"), b"0123456789");
    // a file that is replaced is a new file: the source's bits
    done(&engine, copy("overwrite"));
    assert_eq!((bits("dst/src/f"), bits("dst/src")), (0x3, 0x2));
    // a read-only file is removed all the same
    done(&engine, spec(Kind::Delete, &t, &["dst", "src"], None, for_good()));
    assert!(tree(&t, "").is_empty());
}

#[cfg(unix)]
#[test]
fn what_is_no_file_is_left_out_and_never_waited_for() {
    let t = Arc::new(TempTree::new("sec-special"));
    t.dir("src");
    t.dir("dst");
    t.file("src/plain", b"plain");
    crate::sys::unix::mkfifo(&t.native("src/pipe"), 0o600).unwrap();
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()));
    assert_eq!((s.counters.files_done, s.counters.skipped), (1, 1));
    assert_eq!(tree(&t, "dst"), vec!["src/", "src/plain"]);
    // a pipe where the file should go: append and resume leave it alone
    crate::sys::unix::mkfifo(&t.native("dst/plain"), 0o600).unwrap();
    fs::remove_file(t.native("dst/src/plain")).unwrap();
    for choice in ["append", "resume", "skip"] {
        let s = done(&engine, spec(Kind::Copy, &t, &["src/plain"], Some("dst"), opts(&[("exists", word(choice))])));
        assert_eq!((s.counters.files_done, s.counters.skipped), (0, 1), "{choice}");
    }
    // a file that turns into a pipe after the job looked at it: an error
    // at once, no wait
    let t2 = t.clone();
    let turned = seamed(spec(Kind::Copy, &t, &["src/plain"], Some("dst/src"), opts(&[("errors", word("skip"))])), move |_, point, _| {
        if point == "file" {
            fs::remove_file(t2.native("src/plain")).unwrap();
            crate::sys::unix::mkfifo(&t2.native("src/plain"), 0o600).unwrap();
        }
    });
    let id = engine.jobs.submit(turned).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(log(&engine, id), vec!["unsupported"]);
    assert_eq!(tree(&t, "dst/src"), Vec::<String>::new());
    // a checksum and a size do not open it either
    let id = engine.jobs.submit(spec(Kind::Checksum, &t, &["src"], None, Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![SPECIAL_FILE, SPECIAL_FILE]);
    // a file that states no size is copied to its end
    if cfg!(target_os = "linux") {
        let source = Location::local(&Text::from("/proc/self/status")).unwrap();
        let s = done(&engine, Spec::new(Kind::Copy, vec![source], Some(loc(&t, "dst/src")), Options::default()));
        let copied = t.read("dst/src/status");
        assert!(copied.len() > 100 && copied.starts_with(b"Name:"));
        assert_eq!(s.counters.bytes_done, copied.len() as u64);
    }
}

/// Another entry takes the source's name between the listing and the open:
/// the copy has the bytes and the attributes of one and the same entry.
#[test]
fn attributes_are_those_of_what_was_opened() {
    const OLD: i128 = 1_300_000_000_000_000_000;
    const NEW: i128 = 1_400_000_000_000_000_000;
    let t = Arc::new(TempTree::new("sec-swap-attrs"));
    t.dir("src/sub");
    t.dir("secret-sub");
    t.dir("dst");
    t.file("src/f", b"public");
    t.file("secret", b"private");
    for (rel, when) in [("src/f", OLD), ("src/sub", OLD), ("secret", NEW), ("secret-sub", NEW)] {
        set_mtime(&t, rel, when);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        for (rel, bits) in [("src/f", 0o644), ("src/sub", 0o755), ("secret", 0o600), ("secret-sub", 0o700)] {
            fs::set_permissions(t.native(rel), fs::Permissions::from_mode(bits)).unwrap();
        }
    }
    let t2 = t.clone();
    let engine = Engine::new();
    let wanted = seamed(spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()), move |_, point, path| {
        match (point, rel(&t2, path).as_str()) {
            ("file", "src/f") => fs::rename(t2.native("secret"), t2.native("src/f")).unwrap(),
            ("enter", "src/sub") => {
                fs::rename(t2.native("src/sub"), t2.native("away")).unwrap();
                fs::rename(t2.native("secret-sub"), t2.native("src/sub")).unwrap();
            }
            _ => {}
        }
    });
    done(&engine, wanted);
    assert_eq!(t.read("dst/src/f"), b"private");
    assert_eq!((mtime_ns(&t, "dst/src/f"), mtime_ns(&t, "dst/src/sub")), (NEW, NEW));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = |rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
        assert_eq!((mode("dst/src/f"), mode("dst/src/sub")), (0o600, 0o700));
    }
}

/// The right to run as the owner does not go over to another owner.
#[cfg(unix)]
#[test]
fn a_change_of_owner_takes_the_set_id_bits_away() {
    use std::os::unix::fs::PermissionsExt;
    let t = TempTree::new("sec-setid");
    let engine = Engine::new();
    let mode = |rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
    // this user's own ids: a change the system lets everybody make
    let (uid, gid) = (Value::Int(crate::sys::unix::euid().into()), Value::Int(crate::sys::unix::egid().into()));
    let run = |bits: u32, pairs: &[(&str, Value)]| {
        t.file("f", b"x");
        fs::set_permissions(t.native("f"), fs::Permissions::from_mode(bits)).unwrap();
        done(&engine, spec(Kind::Attrs, &t, &["f"], None, opts(pairs)));
        mode("f")
    };
    let int = Value::Int;
    assert_eq!(run(0o4755, &[("uid", uid.clone()), ("mode_clear", int(0o001))]), 0o754);
    assert_eq!(run(0o2755, &[("gid", gid.clone()), ("mode_clear", int(0o001))]), 0o754);
    assert_eq!(run(0o6755, &[("gid", gid.clone()), ("mode_set", int(0o020))]), 0o775);
    // named: it is what was asked for
    assert_eq!(run(0o755, &[("uid", uid.clone()), ("mode_set", int(0o4000))]), 0o4755);
    assert_eq!(run(0o644, &[("uid", uid.clone()), ("mode", int(0o4711))]), 0o4711);
    // without a change of owner nothing is taken away unasked
    assert_eq!(run(0o4755, &[("mode_clear", int(0o001))]), 0o4754);
    // the bit of a folder says something else: whose its new entries are
    t.dir("d");
    fs::set_permissions(t.native("d"), fs::Permissions::from_mode(0o2755)).unwrap();
    done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("gid", gid), ("mode_clear", int(0o005))])));
    assert_eq!(mode("d"), 0o2750);

    // a copy that is asked to keep the owner and cannot: no set-id bit
    let (_, breaks) = Far::install_seams(&engine);
    t.dir("out");
    let copy = |name: &str| {
        t.file("s", b"x");
        fs::set_permissions(t.native("s"), fs::Permissions::from_mode(0o6755)).unwrap();
        let asked = opts(&[("keep_owner", Value::Bool(true)), ("keep_setid", Value::Bool(true)), ("name", word(name))]);
        done(&engine, Spec::new(Kind::Copy, vec![Far::loc(&t, "s")], Some(loc(&t, "out")), asked));
        mode(&format!("out/{name}"))
    };
    assert_eq!(copy("kept"), 0o6755);
    breaks.lock().unwrap().push("no-owner");
    assert_eq!(copy("lost"), 0o755);
}

/// The texts of links that name a server are never tried. The server here is
/// this machine itself, so that a try would be seen: `\\localhost\C$\..` is
/// a folder that is there, and a share that is not there makes a link
/// `BROKEN`.
#[cfg(windows)]
#[test]
fn a_link_to_a_server_is_never_tried() {
    use crate::provider::{BROKEN, NETWORK_LINK};
    use std::os::windows::fs::{symlink_dir, symlink_file, FileTypeExt};
    let t = TempTree::new("sec-net-link");
    for dir in ["src", "dst", "real", "links"] {
        t.dir(dir);
    }
    t.file("real/f", b"local");
    let plain = t.path("real").to_string_lossy();
    let there = format!("\\\\localhost\\{}$\\{}", &plain[..1], &plain[3..]);
    let gone = "\\\\localhost\\connav-no-such-share\\x";
    let device = format!("\\\\?\\GLOBALROOT\\Device\\Mup\\localhost\\{}$\\{}", &plain[..1], &plain[3..]);
    if symlink_file(&there, t.native("src/file-to-folder")).is_err() {
        eprintln!("symbolic links are not permitted here: the test is skipped");
        return;
    }
    if !fs::metadata(&there).is_ok_and(|m| m.is_dir()) {
        eprintln!("no administrative share here: a part of the test sees nothing");
    }
    symlink_dir(gone, t.native("src/folder-to-nothing")).unwrap();
    symlink_file(&device, t.native("src/by-device")).unwrap();
    // by way of a link on this machine, and by a folder on the way
    symlink_file("file-to-folder", t.native("src/hop")).unwrap();
    symlink_dir(&there, t.native("links/away")).unwrap();
    symlink_file("..\\links\\away\\f", t.native("src/on-the-way")).unwrap();
    let names = ["by-device", "file-to-folder", "folder-to-nothing", "hop", "on-the-way"];

    // a listing, of each kind there is
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let dir = p.open_dir(&t.path("src"), true, &ctl).unwrap().unwrap();
    let mut seen = Vec::new();
    p.list(&t.path("src"), &ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    p.list_nofollow(&t.path("src"), &ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    dir.list(&ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    seen.extend(names.iter().map(|n| p.stat(&t.path(&format!("src/{n}")), false, &ctl).unwrap()));
    assert_eq!(seen.len(), 20);
    for e in &seen {
        assert!(e.is_link() && e.flags & BROKEN == 0, "{:?}", e);
        assert_eq!(e.is_dir(), e.name == Text::from("folder-to-nothing"), "{:?}", e);
    }
    // whatever follows one says why it does not
    let says = |r: Result<()>| assert_eq!(r.unwrap_err().code, Code::Other(NETWORK_LINK));
    let times = Attrs { mtime_ns: Some(0), ..Attrs::default() };
    for name in names {
        let (path, name) = (t.path(&format!("src/{name}")), Text::from(name));
        says(p.stat(&path, true, &ctl).map(drop));
        says(p.open_read(&path, &ctl).map(drop));
        says(p.open_view(&path, &ctl).map(drop));
        says(p.set_attrs(&path, &times, true, &ctl));
        says(dir.stat(&name, true, &ctl).map(drop));
        says(dir.open_dir(&name, true, &ctl).map(drop));
        says(dir.open_read(&name, true, &ctl).map(drop));
        says(dir.set_attrs(&name, &times, true, &ctl));
    }

    // a copy keeps the kind the link has
    let engine = Engine::new();
    done(&engine, spec(Kind::Copy, &t, &["src"], Some("dst"), Options::default()));
    let to_folder = |rel: &str| fs::symlink_metadata(t.native(rel)).unwrap().file_type().is_symlink_dir();
    for name in names {
        assert_eq!(to_folder(&format!("dst/src/{name}")), name == "folder-to-nothing", "{name}");
        assert_eq!(fs::read_link(t.native(&format!("dst/src/{name}"))).unwrap(), fs::read_link(t.native(&format!("src/{name}"))).unwrap());
    }
    // one that should follow says it does not
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src"], Some("links"), opts(&[("follow_links", Value::Bool(true)), ("errors", word("skip"))]))).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), vec![NETWORK_LINK; 5]);

    // a new link: what the caller says, and else one to a file
    let link = |name: &str, more: &[(&str, Value)]| {
        let mut pairs = vec![("name", word(name)), ("text", word(&there))];
        pairs.extend_from_slice(more);
        let s = done(&engine, spec(Kind::Link, &t, &["real"], Some("links"), opts(&pairs)));
        (to_folder(&format!("links/{name}")), log(&engine, s.id))
    };
    assert_eq!(link("unsaid", &[]), (false, vec![FILE_LINK.to_string()]));
    assert_eq!(link("said", &[("link_folder", Value::Bool(true))]), (true, vec![]));
    dir.link(LinkKind::Symbolic, &Text::from(there.as_str()), &Text::from("by-handle"), &ctl).unwrap();
    p.link(LinkKind::Symbolic, &Text::from(there.as_str()), &t.path("src/by-path"), &ctl).unwrap();
    assert!(!to_folder("src/by-handle") && !to_folder("src/by-path"));
}

/// Links that stay on this machine lead where the system says they lead.
#[cfg(windows)]
#[test]
fn links_on_this_machine_are_followed_as_before() {
    use crate::provider::BROKEN;
    use std::os::windows::fs::{symlink_dir, symlink_file};
    let t = TempTree::new("sec-local-link");
    t.dir("real/sub");
    t.dir("src");
    t.file("real/sub/f", b"local");
    if symlink_dir(t.native("real"), t.native("src/verbatim")).is_err() {
        eprintln!("symbolic links are not permitted here: the test is skipped");
        return;
    }
    t.junction("src/junction", "real/sub");
    let real = t.path("real").to_string_lossy();
    symlink_dir("verbatim\\.\\sub\\..\\sub", t.native("src/through")).unwrap();
    symlink_file("junction\\f", t.native("src/file")).unwrap();
    symlink_dir(&real[2..], t.native("src/rooted")).unwrap();
    symlink_file("nowhere", t.native("src/gone")).unwrap();
    symlink_file("circle", t.native("src/circle")).unwrap();
    symlink_file("file\\x", t.native("src/below-a-file")).unwrap();
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let dir = p.open_dir(&t.path("src"), true, &ctl).unwrap().unwrap();
    let mut seen = 0;
    p.list(&t.path("src"), &ctl, &mut |e| {
        seen += 1;
        let system = fs::metadata(t.native("src").join(e.name.to_os_lossy()));
        assert_eq!(e.is_dir(), system.as_ref().is_ok_and(|m| m.is_dir()), "{:?} {system:?}", e.name);
        assert_eq!(e.flags & BROKEN != 0, system.is_err(), "{:?} {system:?}", e.name);
        assert_eq!(dir.stat(&e.name, true, &ctl).is_ok(), system.is_ok(), "{:?}", e.name);
        Ok(())
    })
    .unwrap();
    assert_eq!(seen, 8);
    let mut buf = [0u8; 8];
    for mut reader in [dir.open_read(&Text::from("file"), true, &ctl).unwrap(), p.open_read(&t.path("src/file"), &ctl).unwrap()] {
        assert_eq!(reader.read_at(0, &mut buf).unwrap(), 5);
        assert_eq!(&buf[..5], b"local");
    }
    let sub = dir.open_dir(&Text::from("through"), true, &ctl).unwrap();
    assert!(sub.stat(&Text::from("f"), false, &ctl).is_ok());
    assert_eq!(dir.stat(&Text::from("circle"), true, &ctl).unwrap_err().code, Code::Loop);
    // a new link gets the kind of what it leads to
    for (text, folder) in [("junction", true), ("file", false), ("nowhere", false), (real.as_str(), true)] {
        assert_eq!(dir.link_leads_to_folder(&Text::from(text), &ctl), Some(folder), "{text}");
    }
}

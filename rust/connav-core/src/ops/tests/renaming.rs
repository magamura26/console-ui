//! Tests of the job `rename` (`ops/renaming.rs`).

use super::*;

/// A job that gives each of the entries `pairs` its new name.
fn renames(t: &TempTree, pairs: &[(&str, &str)]) -> Spec {
    let names = pairs.iter().map(|(_, new)| word(new)).collect();
    let sources: Vec<&str> = pairs.iter().map(|(old, _)| *old).collect();
    spec(Kind::Rename, t, &sources, None, opts(&[("new_names", Value::List(names))]))
}

/// Files that hold their own names.
fn files(t: &TempTree, names: &[&str]) {
    for name in names {
        t.file(name, name.as_bytes());
    }
}

/// `name=what it holds` for every file, a folder as `name/`.
fn state(t: &TempTree) -> Vec<String> {
    tree(t, "").into_iter().map(|n| if n.ends_with('/') { n } else { format!("{n}={}", String::from_utf8_lossy(&t.read(&n))) }).collect()
}

fn holds(t: &TempTree, want: &[&str]) {
    let mut want: Vec<String> = want.iter().map(|s| s.to_string()).collect();
    want.sort();
    assert_eq!(state(t), want);
}

#[test]
fn exchanges_and_chains() {
    let t = TempTree::new("rename-orders");
    t.dir("d");
    files(&t, &["a", "b", "c", "x", "y", "z", "s", "keep"]);
    let engine = Engine::new();
    // a chain in its worst order, a ring of three, one alone, one that stays
    let s = done(&engine, renames(&t, &[("a", "b"), ("b", "c"), ("c", "e"), ("x", "y"), ("y", "z"), ("z", "x"), ("s", "s2"), ("d", "f"), ("keep", "keep")]));
    holds(&t, &["b=a", "c=b", "e=c", "y=x", "z=y", "x=z", "s2=s", "f/", "keep=keep"]);
    assert_eq!((s.counters.files_done, s.counters.files_total, s.found), (9, Some(9), 8));
    let rows = engine.jobs.results(s.id, 0, 99).unwrap();
    assert!(rows.contains(&vec![Value::Text(t.path("a")), Value::Text(t.path("b"))]), "{rows:?}");
    // two are exchanged, folders too
    files(&t, &["f/in"]);
    done(&engine, renames(&t, &[("b", "f"), ("f", "b")]));
    assert_eq!((t.read("f"), t.read("b/in")), (b"a".to_vec(), b"f/in".to_vec()));
    assert!(log(&engine, s.id).is_empty());
}

#[test]
fn another_spelling() {
    let t = TempTree::new("rename-spelling");
    files(&t, &["abc", "x1", "x2"]);
    let engine = Engine::new();
    done(&engine, renames(&t, &[("abc", "ABC"), ("x1", "X2"), ("x2", "X1")]));
    holds(&t, &["ABC=abc", "X2=x1", "X1=x2"]);
}

/// When a check fails nothing is changed, also not in the folder that comes
/// first.
#[test]
fn a_list_that_cannot_be_changes_nothing() {
    let t = TempTree::new("rename-checks");
    t.dir("a-first-folder");
    files(&t, &["a", "b", "c", "a-first-folder/x"]);
    let engine = Engine::new();
    let before = state(&t);
    let first = ("a-first-folder/x", "y");
    for (pairs, code, about) in [
        (vec![first, ("a", "b")], Code::Exists, "b"),
        (vec![first, ("a", "n"), ("b", "n")], Code::Exists, "n"),
        (vec![first, ("a", "b"), ("b", "b")], Code::Exists, "b"),
        (vec![first, ("nosuch", "n")], Code::NotFound, "nosuch"),
        (vec![first, ("a", "x/y")], Code::InvalidName, "a"),
        (vec![first, ("a", "..")], Code::InvalidName, "a"),
        (vec![first, ("a", "n"), ("a", "m")], Code::InvalidArgument, "a"),
    ] {
        let id = engine.jobs.submit(renames(&t, &pairs)).unwrap();
        let s = end(&engine, id);
        let e = s.error.expect("an error");
        assert_eq!((s.state, e.code, e.path), (State::Failed, code, Some(t.path(about))), "{pairs:?}");
        assert_eq!(state(&t), before);
    }
    // two names that are one where case does not count
    if cfg!(windows) {
        let id = engine.jobs.submit(renames(&t, &[("a", "n"), ("b", "N")])).unwrap();
        assert_eq!(end(&engine, id).error.unwrap().code, Code::Exists);
        let id = engine.jobs.submit(renames(&t, &[("a", "C")])).unwrap();
        assert_eq!(end(&engine, id).error.unwrap().code, Code::Exists);
        assert_eq!(state(&t), before);
    }
    let odd = spec(Kind::Rename, &t, &["a", "b"], None, opts(&[("new_names", Value::List(vec![word("x")]))]));
    assert_eq!(engine.jobs.submit(odd).unwrap_err().code, Code::InvalidArgument);
    assert!(Options::parse(&[("new_names".into(), Value::List(vec![Value::Int(1)]))]).is_err());
    assert!(Options::parse(&[("new_names".into(), word("x"))]).is_err());
}

/// An entry that takes a name after the check is not replaced: that rename
/// fails, what waits for the name is left out, the rest goes on.
#[test]
fn a_name_that_is_taken_meanwhile() {
    let t = TempTree::new("rename-taken");
    files(&t, &["a", "b", "c", "k"]);
    let engine = Engine::new();
    let new = t.native("d");
    let mut job = renames(&t, &[("a", "b"), ("b", "c"), ("c", "d"), ("k", "l")]);
    job.options.errors = OnError::Skip;
    let at = t.path("c");
    let s = done(&engine, seamed(job, move |_, point, path| {
        if point == "rename" && *path == at {
            fs::write(&new, b"new").unwrap();
        }
    }));
    holds(&t, &["a=a", "b=b", "c=c", "d=new", "l=k"]);
    assert_eq!(log(&engine, s.id), ["exists", "exists", "exists"]);
    assert_eq!((s.counters.errors, s.counters.skipped, s.counters.files_done), (1, 2, 1));
}

/// A step of a ring fails: the steps before it are taken back, whichever it
/// is, and the ring is as it was. Then it is asked, and "retry" does it.
#[test]
fn a_ring_that_fails_in_the_middle_is_as_it_was() {
    for step in 0..4usize {
        let t = TempTree::new("rename-ring");
        files(&t, &["a", "b", "c", "k"]);
        let engine = Engine::new();
        let before = state(&t);
        // before step `step` the entry that is to be moved is taken away for
        // a moment, by somebody who puts it back before the way back begins
        let n = AtomicUsize::new(0);
        let root = t.native("a").parent().unwrap().to_path_buf();
        let away = Mutex::new(None);
        let job = seamed(renames(&t, &[("a", "b"), ("b", "c"), ("c", "a"), ("k", "l")]), move |_, point, path| {
            let name = path.to_string_lossy().rsplit(['/', '\\']).next().unwrap().to_string();
            if point == "ring" && n.fetch_add(1, Ordering::SeqCst) == step {
                fs::rename(root.join(&name), root.join("gone")).unwrap();
                *away.lock().unwrap() = Some(name);
            } else if point == "back" || point == "rename" {
                if let Some(name) = away.lock().unwrap().take() {
                    // (it is back already when no step was done before it)
                    let _ = fs::rename(root.join("gone"), root.join(name));
                }
            }
        });
        let id = engine.jobs.submit(job).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str()), ("error", "not-found"), "{step}");
        if step == 0 {
            // nothing was done, so nothing is taken back
            fs::rename(t.native("gone"), t.native("a")).unwrap();
        }
        assert_eq!(state(&t), before, "{step}");
        assert!(engine.jobs.answer(id, q.id, "retry", false, None).unwrap());
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 0, 4), "{step} {:?}", log(&engine, id));
        holds(&t, &["b=a", "c=b", "a=c", "l=k"]);
    }
}

/// The same, skipped: the entries of the ring are in the log, and what
/// comes after it is done.
#[test]
fn a_ring_that_is_skipped() {
    let t = TempTree::new("rename-ring-skip");
    files(&t, &["a", "b", "k"]);
    let engine = Engine::new();
    let mut job = renames(&t, &[("a", "b"), ("b", "a"), ("k", "l")]);
    job.options.errors = OnError::Skip;
    let (b, gone) = (t.native("b"), t.native("gone"));
    let at = t.path("b");
    let s = done(&engine, seamed(job, move |_, point, path| {
        if point == "ring" && *path == at {
            fs::rename(&b, &gone).unwrap();
        }
    }));
    holds(&t, &["a=a", "gone=b", "l=k"]);
    // the error is about `b`, and `a` is left out with it
    assert_eq!(log(&engine, s.id), ["not-found", "exists"]);
    let lines = engine.jobs.log(s.id, 0, 9).unwrap();
    assert_eq!((&lines[0].path, &lines[1].path), (&t.path("b"), &t.path("a")));
}

/// The way back fails too: the entry that stepped aside keeps that name,
/// the log says where it is and what it was called, and the search for
/// leftovers finds it.
#[test]
fn what_a_double_failure_leaves() {
    let t = TempTree::new("rename-double");
    files(&t, &["a", "b"]);
    let engine = Engine::new();
    let (a, b, gone) = (t.native("a"), t.native("b"), t.native("gone"));
    let at = t.path("b");
    let job = seamed(renames(&t, &[("a", "b"), ("b", "a")]), move |_, point, path| {
        if point == "ring" && *path == at {
            // `b` is not there, and somebody has made a new `a`
            fs::rename(&b, &gone).unwrap();
            fs::write(&a, b"somebody else's").unwrap();
        }
    });
    let s = done(&engine, job);
    assert_eq!(s.counters.errors, 2);
    let lines = engine.jobs.log(s.id, 0, 9).unwrap();
    assert_eq!(lines.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), ["exists", "not-found", "exists"]);
    // nothing is lost and nothing was replaced
    let aside = lines[0].path.to_string_lossy();
    let name = aside.rsplit(['/', '\\']).next().unwrap();
    assert!(name.starts_with("a~") && name.ends_with(OLD_SUFFIX), "{name}");
    assert_eq!(lines[0].detail.as_deref(), Some("is kept under this name; it was a"));
    holds(&t, &["a=somebody else's", "gone=b", &format!("{name}=a")]);
    let parts = done(&engine, spec(Kind::Parts, &t, &["."], None, Options::default()));
    let row = engine.jobs.results(parts.id, 0, 9).unwrap().remove(0);
    assert_eq!(row[3], word("old"));
}

/// Somebody takes a name of the ring while its entry stands aside: what
/// they made is not replaced, on the way there and on the way back.
#[test]
fn a_name_of_a_ring_that_is_taken_meanwhile() {
    let t = TempTree::new("rename-ring-taken");
    files(&t, &["a", "b"]);
    let engine = Engine::new();
    let (a, at) = (t.native("a"), t.path("b"));
    let job = seamed(renames(&t, &[("a", "b"), ("b", "a")]), move |_, point, path| {
        if point == "ring" && *path == at {
            fs::write(&a, b"somebody else's").unwrap();
        }
    });
    let s = done(&engine, job);
    let lines = engine.jobs.log(s.id, 0, 9).unwrap();
    let aside = lines[0].path.to_string_lossy();
    let name = aside.rsplit(['/', '\\']).next().unwrap();
    holds(&t, &["a=somebody else's", "b=b", &format!("{name}=a")]);
    assert_eq!(log(&engine, s.id), ["exists", "exists", "exists"]);
}

/// A cancel in a ring waits for its end; one in a list stops before the
/// next entry.
#[test]
fn a_cancel_leaves_no_ring_half_done() {
    let t = TempTree::new("rename-cancel");
    files(&t, &["a", "b", "k"]);
    let engine = Engine::new();
    let job = seamed(renames(&t, &[("a", "b"), ("b", "a"), ("k", "l")]), |job, point, _| {
        if point == "ring" {
            job.ctl.cancel();
        }
    });
    let id = engine.jobs.submit(job).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    holds(&t, &["b=a", "a=b", "k=k"]);
}

/// Windows: the cancel comes while a step of the ring waits for a program
/// that has the file open for a moment. The step is not given up.
#[cfg(windows)]
#[test]
fn a_cancel_does_not_end_a_step_that_waits() {
    use std::os::windows::fs::OpenOptionsExt;
    let t = TempTree::new("rename-cancel-wait");
    files(&t, &["a", "b"]);
    let engine = Engine::new();
    let (b, at) = (t.native("b"), t.path("b"));
    let job = seamed(renames(&t, &[("a", "b"), ("b", "a")]), move |job, point, path| {
        if point == "ring" && *path == at {
            // (shared for reading only: it cannot get another name)
            let held = fs::OpenOptions::new().read(true).share_mode(1).open(&b).unwrap();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(100));
                drop(held);
            });
            job.ctl.cancel();
        }
    });
    let id = engine.jobs.submit(job).unwrap();
    end(&engine, id);
    holds(&t, &["b=a", "a=b"]);
    assert!(log(&engine, id).is_empty());
}

/// Entries of several folders, and a folder with entries in it.
#[test]
fn several_folders() {
    let t = TempTree::new("rename-folders");
    t.dir("d/sub");
    files(&t, &["d/a", "d/sub/a", "a"]);
    let engine = Engine::new();
    done(&engine, renames(&t, &[("d", "e"), ("d/a", "b"), ("d/sub/a", "c"), ("d/sub", "bus"), ("a", "d")]));
    holds(&t, &["d=a", "e/", "e/b=d/a", "e/bus/", "e/bus/c=d/sub/a"]);
}

/// A link is renamed as the link it is.
#[test]
fn a_link_gets_a_new_name() {
    let t = TempTree::new("rename-link");
    t.dir("far");
    files(&t, &["far/f"]);
    folder_link(&t, "far", "link");
    let engine = Engine::new();
    done(&engine, renames(&t, &[("link", "other")]));
    assert!(fs::symlink_metadata(t.native("other")).unwrap().file_type().is_symlink() && t.native("far/f").exists());
}

#[test]
fn members_of_a_zip() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("rename-zip");
    t.file("a.zip", &zip_of(&[zm("a", b"was a"), zm("b", b"was b"), zm("d/c", b"was c")]));
    let engine = Engine::new();
    let at = |name: &str| inside(&t, "a.zip", name);
    let names = opts(&[("new_names", Value::List(vec![word("b"), word("a"), word("e")]))]);
    done(&engine, Spec::new(Kind::Rename, vec![at("a"), at("b"), at("d/c")], None, names));
    let read = |name: &str| {
        let mut r = engine.reader(&at(name), &Allowed::none()).unwrap();
        let mut buf = [0u8; 9];
        let n = r.read_at(0, &mut buf).unwrap();
        buf[..n].to_vec()
    };
    assert_eq!((read("a"), read("b"), read("d/e")), (b"was b".to_vec(), b"was a".to_vec(), b"was c".to_vec()));
    assert_eq!(tree(&t, ""), ["a.zip"]);
}

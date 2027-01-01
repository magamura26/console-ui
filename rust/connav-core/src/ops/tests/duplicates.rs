//! Tests of the search for duplicates (`compare/twins.rs`).

use super::comparing::{file, mask};
use super::*;
use crate::compare::{Rules, Twins, TwinsInfo};
use crate::local::mark_away;

fn search(engine: &Engine, job: Spec, rules: Rules) -> (u64, Arc<Twins>) {
    let away = vec![Allowed::none(); job.sources.len()];
    let id = engine.duplicates_with(job, away, rules).unwrap();
    let s = end(engine, id);
    assert_eq!(s.state, State::Done, "{:?}", s.error);
    (id, engine.duplicates(id).unwrap())
}

fn places(t: &TempTree, sources: &[&str]) -> Spec {
    spec(Kind::Duplicates, t, sources, None, Options::default())
}

/// Each row as `<group> <file> <place>:<path below the test folder>`.
fn told(t: &TempTree, twins: &Twins) -> Vec<String> {
    let root = t.path("").to_string_lossy();
    let shown = |location: &Text| location.to_string_lossy().split_at(root.len()).1.trim_start_matches(['/', '\\']).replace('\\', "/");
    twins.rows(0, usize::MAX).iter().map(|r| format!("{} {} {}:{}", r.group, r.file, r.place, shown(&r.location))).collect()
}

#[test]
fn duplicates_in_two_trees() {
    let t = TempTree::new("dup-trees");
    let big = vec![b'b'; 9000];
    let mut other = big.clone();
    other[8999] = b'c';
    file(&t, "a/big", &big, 0);
    file(&t, "a/other", &other, 0);
    file(&t, "b/deep/big", &big, 5);
    file(&t, "b/big", &big, 0);
    file(&t, "a/x", b"one", 0);
    file(&t, "a/y", b"one", 0);
    file(&t, "b/z", b"two", 0);
    file(&t, "b/alone", b"alone", 0);
    file(&t, "a/none", b"", 0);
    file(&t, "b/none", b"", 0);
    // two names of one file take no room twice
    fs::hard_link(t.native("a/x"), t.native("b/x")).unwrap();
    fs::hard_link(t.native("b/alone"), t.native("b/alone-too")).unwrap();
    let engine = Engine::new();
    for proof_bytes in [true, false] {
        for chunk in [4096, 1 << 20] {
            let (id, twins) = search(&engine, places(&t, &["a", "b"]), Rules { proof_bytes, chunk, ..Rules::default() });
            let want = ["0 0 0:a/big", "0 1 1:b/big", "0 2 1:b/deep/big", "1 0 0:a/x", "1 1 0:a/y", "1 0 1:b/x"];
            assert_eq!(told(&t, &twins), want);
            assert_eq!(twins.info(), TwinsInfo { done: true, groups: 2, rows: 6, spare: 2 * 9000 + 3, files: 12 });
            let rows = twins.rows(3, 5);
            assert_eq!((rows.len(), rows[0].size, rows[0].proof), (2, 3, if proof_bytes { "bytes" } else { "hash" }));
            assert!(twins.rows(5, 3).is_empty() && twins.rows(6, 9).is_empty());
            let s = engine.jobs.get(id).unwrap();
            assert_eq!((s.kind.as_str(), s.log_lines, s.counters.files_total), ("duplicates", 0, Some(s.counters.files_done)));
        }
    }
    let (_, twins) = search(&engine, places(&t, &["a", "b"]), Rules { empty: true, ..Rules::default() });
    assert_eq!(told(&t, &twins)[6..], ["2 0 0:a/none", "2 1 1:b/none"]);
    // one place; masks and the filter
    let (_, twins) = search(&engine, places(&t, &["b"]), Rules::default());
    assert_eq!(told(&t, &twins), ["0 0 0:b/big", "0 1 0:b/deep/big"]);
    let (_, twins) = search(&engine, places(&t, &["a", "b"]), Rules { exclude: mask("y"), ignore: mask("deep"), ..Rules::default() });
    assert_eq!(told(&t, &twins), ["0 0 0:a/big", "0 1 1:b/big"]);
    // a place in the other: each entry is there once
    let (_, twins) = search(&engine, places(&t, &["b", "b/deep"]), Rules::default());
    assert_eq!(told(&t, &twins), ["0 0 0:b/big", "0 1 0:b/deep/big"]);
    // the way to a temp panel
    let list: Vec<Location> = twins.rows(0, 9).iter().map(|r| Location::parse(&r.location).unwrap()).collect();
    assert_eq!(engine.temp.add(1, &list, None).unwrap().added, 2);
}

/// A file that changes while it is read, or after it was, is in no group.
#[test]
fn a_file_that_changes_is_no_duplicate() {
    // (the second look at a file is the one that proves it)
    for (count, proof_bytes) in [(1, false), (1, true)] {
        let t = Arc::new(TempTree::new("dup-change"));
        for name in ["a", "b", "c"] {
            file(&t, &format!("d/{name}"), b"same", 0);
        }
        let engine = Engine::new();
        let (tree_of, at, seen) = (t.clone(), t.path("d/c"), AtomicUsize::new(0));
        let job = seamed(places(&t, &["d"]), move |_, point, path| {
            if point == "file" && *path == at && seen.fetch_add(1, Ordering::SeqCst) + 1 == count {
                file(&tree_of, "d/c", b"SAME", 9);
            }
        });
        let (id, twins) = search(&engine, job, Rules { proof_bytes, ..Rules::default() });
        assert_eq!(told(&t, &twins), ["0 0 0:d/a", "0 1 0:d/b"]);
        assert_eq!(log(&engine, id), [CHANGED]);
    }
    // between the sum and the proof
    let t = Arc::new(TempTree::new("dup-change-late"));
    for name in ["a", "b", "c"] {
        file(&t, &format!("d/{name}"), b"same", 0);
    }
    let engine = Engine::new();
    let (tree_of, at) = (t.clone(), t.path("d/c"));
    let job = seamed(places(&t, &["d"]), move |_, point, path| {
        if point == "file" && *path == at {
            file(&tree_of, "d/b", b"SAME", 9);
        }
    });
    let (id, twins) = search(&engine, job, Rules::default());
    assert_eq!((told(&t, &twins), log(&engine, id)), (vec!["0 0 0:d/a".to_string(), "0 1 0:d/c".into()], vec![CHANGED.to_string()]));
}

/// What is mounted in a place stays out, unless `enter_mounts` says so; a mount
/// of another machine and the tables of the kernel stay out in both cases, and
/// nothing of them is opened. A place that is a mount itself is searched.
#[cfg(unix)]
#[test]
fn mounts_are_entered_only_when_the_search_is_told_to() {
    use crate::roots::lines::mounted;
    for enter_mounts in [false, true] {
        let t = TempTree::new("dup-mounts");
        for rel in ["d/a", "d/disk/b", "d/disk/sub/c", "d/away/f", "d/kernel/f", "d/file"] {
            file(&t, rel, b"same", 0);
        }
        let _lines = [("d/disk", "ext4"), ("d/away", "nfs4"), ("d/kernel", "proc"), ("d/file", "tmpfs")].map(|(rel, fs)| mounted(&t.native(rel), fs));
        let seen = Arc::new(Mutex::new(Vec::new()));
        let (note, root) = (seen.clone(), t.path("d").to_string_lossy());
        let job = seamed(places(&t, &["d"]), move |_, point, path| {
            if matches!(point, "enter" | "file" | "read") {
                let path = path.to_string_lossy();
                note.lock().unwrap().push(path.strip_prefix(&root).unwrap_or(&path).to_string());
            }
        });
        let engine = Engine::new();
        let (id, twins) = search(&engine, job, Rules { enter_mounts, ..Rules::default() });
        let want: &[&str] = if enter_mounts { &["0 0 0:d/a", "0 1 0:d/file", "0 2 0:d/disk/b", "0 3 0:d/disk/sub/c"] } else { &[] };
        assert_eq!((told(&t, &twins), twins.info().files), (want.iter().map(|s| s.to_string()).collect(), if enter_mounts { 4 } else { 1 }));
        assert_eq!(log(&engine, id), [NETWORK_LINK], "{enter_mounts}");
        let seen = seen.lock().unwrap();
        assert!(seen.iter().all(|path| !path.starts_with("/away") && !path.starts_with("/kernel")), "{seen:?}");
        assert_eq!(seen.iter().any(|path| path.starts_with("/disk")), enter_mounts, "{seen:?}");
        // the mount as the place of the search
        let (_, twins) = search(&engine, places(&t, &["d/disk"]), Rules { enter_mounts, ..Rules::default() });
        assert_eq!(told(&t, &twins), ["0 0 0:d/disk/b", "0 1 0:d/disk/sub/c"], "{enter_mounts}");
    }
}

/// No link is followed, one that leads away is not opened, and a cancel
/// leaves no groups.
#[test]
fn links_a_cancel_and_places() {
    let t = TempTree::new("dup-links");
    file(&t, "d/a", b"same", 0);
    file(&t, "far/b", b"same", 0);
    file(&t, "near/b", b"same", 0);
    folder_link(&t, "near", "d/near");
    folder_link(&t, "far", "d/far");
    let _mark = mark_away(&t.native("far"));
    let engine = Engine::new();
    let (id, twins) = search(&engine, places(&t, &["d"]), Rules::default());
    assert_eq!((twins.info().files, twins.info().rows, log(&engine, id)), (1, 0, vec![]));
    let through = engine.duplicates_with(places(&t, &["d/far"]), vec![Allowed::none()], Rules::default()).unwrap();
    assert_eq!(end(&engine, through).error.unwrap().code.as_str(), NETWORK_LINK);
    let job = seamed(places(&t, &["near", "d"]), |job, point, _| {
        if point == "file" {
            job.ctl.cancel();
        }
    });
    let id = engine.duplicates_with(job, vec![Allowed::none(); 2], Rules::default()).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(engine.duplicates(id).unwrap().info(), TwinsInfo::default());
    // a number stands for one kind of result
    assert!(engine.compared(id).is_err() && engine.compare_forget(id) && engine.duplicates(id).is_err());
    for wrong in [&[][..], &["d", "near", "far"]] {
        let job = places(&t, wrong);
        let away = vec![Allowed::none(); wrong.len()];
        assert_eq!(engine.duplicates_with(job, away, Rules::default()).unwrap_err().code, Code::InvalidArgument);
    }
    let parse = |key: &str, value: Value| Rules::parse(&[(key.to_string(), value)], true).is_ok();
    assert!(parse("proof", word("hash")) && parse("empty", Value::Bool(true)) && parse("size_min", Value::Int(5)) && parse("enter_mounts", Value::Bool(true)));
    assert!(Rules::parse(&[("enter_mounts".to_string(), Value::Bool(true))], false).is_err() && !Rules::default().enter_mounts);
    assert!(!parse("proof", word("size")) && !parse("content", word("bytes")) && !parse("links", word("follow")) && !parse("verify", Value::Bool(true)));
}

/// The members of an archive are files like others.
#[test]
fn duplicates_with_an_archive() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("dup-zip");
    t.file("a.zip", &zip_of(&[zm("one", b"same"), zm("sub/two", b"same"), zm("three", b"diff")]));
    file(&t, "d/f", b"same", 0);
    let engine = Engine::new();
    let job = Spec::new(Kind::Duplicates, vec![inside(&t, "a.zip", ""), loc(&t, "d")], None, Options::default());
    let (_, twins) = search(&engine, job, Rules::default());
    let rows = twins.rows(0, 9);
    assert_eq!(rows.iter().map(|r| (r.file, r.place)).collect::<Vec<_>>(), [(0, 0), (1, 0), (2, 1)]);
    assert_eq!(rows[1].location, inside(&t, "a.zip", "sub/two").to_text());
}

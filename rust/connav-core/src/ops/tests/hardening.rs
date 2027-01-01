//! Tests of what a job does when the files change under it: a move that
//! copies and the source it removes, a replace that fails half way, and
//! names that differ by their case only.

use std::fs;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use super::*;

/// The name below the test folder that a seam's path stands for.
fn rel(t: &TempTree, path: &Text) -> String {
    let full = path.to_string_lossy().replace('\\', "/");
    let root = t.root.to_string_lossy().replace('\\', "/");
    let at = full.find(&root).expect("a path below the test folder");
    full[at + root.len() + 1..].to_string()
}

/// A move from the provider `far`, which is a move that copies, of the
/// sources into `dst`; `seam` runs at every seam with the point and the
/// name below the test folder.
fn far_move(t: &Arc<TempTree>, sources: &[&str], pairs: &[(&str, Value)], seam: impl Fn(&TempTree, &str, &str) + Send + Sync + 'static) -> Spec {
    let sources = sources.iter().map(|s| Far::loc(t, s)).collect();
    let t2 = t.clone();
    seamed(Spec::new(Kind::Move, sources, Some(loc(t, "dst")), opts(pairs)), move |_, point, path| {
        if !path.is_empty() {
            seam(&t2, point, &rel(&t2, path));
        }
    })
}

/// What a program does that saves a file: the new version is written
/// beside it and renamed over the name.
fn save_by_rename(t: &TempTree, rel: &str, data: &[u8]) {
    let new = format!("{rel}.new");
    t.file(&new, data);
    fs::rename(t.native(&new), t.native(rel)).expect("a rename over the file");
}

/// A program saves the source while a move copies it, or after the copy and
/// before the source goes: its version is not removed.
#[test]
fn a_move_that_copies_removes_only_what_it_read() {
    for at in ["chunk", "moved"] {
        let t = Arc::new(TempTree::new("hard-move-saved"));
        t.dir("src/sub");
        t.dir("dst");
        t.file("src/a", &[1u8; 40_000]);
        t.file("src/sub/b", b"stays as it is");
        let engine = Engine::new();
        Far::install(&engine);
        let once = AtomicBool::new(false);
        let wanted = far_move(&t, &["src"], &[("chunk", Value::Int(4096))], move |t, point, rel| {
            if point == at && rel == "src/a" && !once.swap(true, Ordering::SeqCst) {
                save_by_rename(t, "src/a", b"the new version");
            }
        });
        let id = engine.jobs.submit(wanted).unwrap();
        let s = end(&engine, id);
        assert_eq!(s.state, State::Done, "{at}");
        // the copy that was made is there, and so is the version that was saved
        assert_eq!(t.read("dst/src/a"), vec![1u8; 40_000], "{at}");
        assert_eq!(t.read("src/a"), b"the new version", "{at}");
        // everything else went, and the folder that still holds a file stays
        assert_eq!(tree(&t, "src"), vec!["a"], "{at}");
        assert_eq!(t.read("dst/src/sub/b"), b"stays as it is");
        assert_eq!(log(&engine, id), vec!["changed"], "{at}");
        assert_eq!((s.counters.errors, s.counters.files_done, s.counters.skipped), (1, 2, 0), "{at}");
        let line = &engine.jobs.log(id, 0, 10).unwrap()[0];
        assert_eq!(rel(&t, &line.path), "src/a");
    }
}

/// The same for bytes written into the source itself: the same file with
/// another time is not what was copied.
#[test]
fn a_move_that_copies_keeps_a_source_that_was_written_to() {
    let t = Arc::new(TempTree::new("hard-move-written"));
    t.dir("dst");
    t.file("f", b"as it was read");
    set_mtime(&t, "f", 1_500_000_000_000_000_000);
    let engine = Engine::new();
    Far::install(&engine);
    let wanted = far_move(&t, &["f"], &[], |t, point, rel| {
        if point == "moved" && rel == "f" {
            // as long as before: only the time tells
            t.file("f", b"WRITTEN SINCE!!");
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!((t.read("f"), t.read("dst/f")), (b"WRITTEN SINCE!!".to_vec(), b"as it was read".to_vec()));
    assert_eq!((log(&engine, id), s.counters.errors), (vec!["changed".to_string()], 1));
    // a source nobody touched goes, as ever
    t.file("g", b"quiet");
    let s = done(&engine, far_move(&t, &["g"], &[], |_, _, _| {}));
    assert!(!t.native("g").exists() && t.read("dst/g") == b"quiet");
    assert_eq!(s.counters.errors, 0);
}

/// A link that is moved by making it again: what has its name afterwards is
/// removed only when it is that link.
#[test]
fn a_moved_link_is_removed_only_when_it_is_still_that_link() {
    let t = Arc::new(TempTree::new("hard-move-link"));
    t.dir("src/target");
    t.dir("dst");
    folder_link(&t, "src/target", "src/link");
    let engine = Engine::new();
    Far::install(&engine);
    let wanted = far_move(&t, &["src/link"], &[], |t, point, rel| {
        if point == "moved" && rel == "src/link" {
            // the link goes and a file of the user's takes its name
            #[cfg(unix)]
            fs::remove_file(t.native("src/link")).unwrap();
            #[cfg(windows)]
            fs::remove_dir(t.native("src/link")).unwrap();
            t.file("src/link", b"a file now");
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!(t.read("src/link"), b"a file now");
    let p = crate::local::LocalProvider::new();
    assert!(p.stat(&t.path("dst/link"), false, &Control::new()).unwrap().is_link());
    assert_eq!((log(&engine, id), s.counters.errors, s.counters.files_done), (vec!["changed".to_string()], 1, 1));
}

/// A plain move that copies, of 300 files that nobody touches: the engine
/// itself changes nothing of a source between reading it and removing it
/// (not its time of change either), so none of them is taken for changed.
/// The file system is the one of the temporary directory.
#[test]
fn a_move_of_files_nobody_touches_finds_none_changed() {
    let t = Arc::new(TempTree::new("hard-move-300"));
    t.dir("src/sub");
    t.dir("dst");
    for i in 0..300 {
        let name = if i % 3 == 0 { format!("src/sub/f{i}") } else { format!("src/f{i}") };
        t.file(&name, &vec![i as u8; 1 + i * 37]);
    }
    #[cfg(windows)]
    {
        // a file the system would not let anybody remove as it is
        let mut rights = fs::metadata(t.native("src/f1")).unwrap().permissions();
        rights.set_readonly(true);
        fs::set_permissions(t.native("src/f1"), rights).unwrap();
    }
    let engine = Engine::new();
    Far::install(&engine);
    let id = engine.jobs.submit(far_move(&t, &["src"], &[], |_, _, _| {})).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.files_done, log(&engine, id)), (State::Done, 0, 300, vec![]));
    assert!(!t.native("src").exists());
    assert_eq!(tree(&t, "dst").len(), 302);
}

/// The source of a move that copies gets another link count, another
/// right or another attribute after it was read, and nothing else of it
/// changes: the time of its last change says so, and it stays.
#[test]
fn a_change_of_the_source_that_is_no_write_keeps_it() {
    let t = Arc::new(TempTree::new("hard-move-ctime"));
    t.dir("src");
    t.dir("dst");
    t.dir("links");
    t.file("src/a", b"alpha");
    t.file("src/b", b"beta");
    let engine = Engine::new();
    Far::install(&engine);
    let wanted = far_move(&t, &["src"], &[], |t, point, rel| {
        if point == "moved" && rel == "src/a" {
            // the clock of a file system has steps
            std::thread::sleep(std::time::Duration::from_millis(30));
            fs::hard_link(t.native("src/a"), t.native("links/a")).expect("a second name for the file");
        }
    });
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!((log(&engine, id), s.counters.errors), (vec!["changed".to_string()], 1));
    assert_eq!(tree(&t, "src"), ["a"]);
    assert_eq!((t.read("src/a"), t.read("dst/src/a"), t.read("dst/src/b")), (b"alpha".to_vec(), b"alpha".to_vec(), b"beta".to_vec()));
}

/// A copy that follows links, and a link below its source that leads away
/// from this machine (a folder a test marked as such a place): the link is
/// copied as the link it is, the log says `network-link`, and that is no
/// error. A link that stays on this machine is followed. A move follows
/// nothing and takes its source away, the links with it.
#[test]
fn a_copy_that_follows_takes_a_link_that_leads_away_as_a_link() {
    let t = TempTree::new("hard-away-link");
    for dir in ["src/sub", "away/in", "near", "dst", "dst2"] {
        t.dir(dir);
    }
    t.file("away/in/far", b"far");
    t.file("near/n", b"n");
    t.file("src/f", b"f");
    folder_link(&t, "away", "src/sub/link");
    folder_link(&t, "near", "src/local");
    // a link whose text goes through the link that leads away: nothing is
    // followed on the way to what a text names, by the system either
    folder_link(&t, "src/sub/link/in", "src/hop");
    let _mark = crate::local::mark_away(&t.native("away"));
    let engine = Engine::new();
    Far::install(&engine);
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let link_at = |rel: &str| p.stat(&t.path(rel), false, &ctl).unwrap().is_link().then(|| p.read_link(&t.path(rel), &ctl).unwrap());
    let text = link_at("src/sub/link").expect("a link");
    let follow = || opts(&[("follow_links", Value::Bool(true))]);

    let id = engine.jobs.submit(Spec::new(Kind::Copy, vec![loc(&t, "src")], Some(loc(&t, "dst")), follow())).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 0));
    let lines = engine.jobs.log(id, 0, 10).unwrap();
    assert_eq!(lines.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), [crate::provider::NETWORK_LINK; 2]);
    let mut about: Vec<Text> = lines.iter().map(|l| l.path.clone()).collect();
    about.sort();
    assert_eq!(about, [loc(&t, "src/hop").to_text(), loc(&t, "src/sub/link").to_text()]);
    assert!(link_at("dst/src/hop").is_some());
    assert_eq!(link_at("dst/src/local"), None);
    assert_eq!(t.read("dst/src/local/n"), b"n");
    assert_eq!(link_at("dst/src/sub/link"), Some(text.clone()));
    assert_eq!(t.read("dst/src/f"), b"f");

    // (a move takes no `follow_links`)
    let id = engine.jobs.submit(Spec::new(Kind::Move, vec![Far::loc(&t, "src")], Some(loc(&t, "dst2")), Options::default())).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, log(&engine, id)), (State::Done, 0, vec![]));
    assert_eq!(link_at("dst2/src/sub/link"), Some(text));
    assert!(link_at("dst2/src/local").is_some());
    assert!(!t.native("src").exists());
    assert_eq!((t.read("away/in/far"), t.read("near/n")), (b"far".to_vec(), b"n".to_vec()));
}

// ---- a replace that does not get through ---------------------------------------

/// The names in `dst`, with the random part of a name a replace made taken
/// out: `x~<16 hex>.connav-old` is `x~.connav-old`.
fn names(t: &TempTree, rel: &str) -> Vec<String> {
    let plain = |name: String| match name.find('~') {
        Some(at) if name.ends_with(OLD_SUFFIX) || name.ends_with(NEW_SUFFIX) => {
            format!("{}~{}", &name[..at], &name[name.rfind('.').unwrap()..])
        }
        _ => name,
    };
    tree(t, rel).into_iter().map(plain).collect()
}

/// A folder takes the name of a file the long way round: the file steps
/// aside, the folder comes in, the file goes. When the folder cannot come
/// in, the file has its name again.
#[test]
fn what_had_the_name_gets_it_back_when_the_new_entry_cannot_take_it() {
    let t = TempTree::new("hard-replace-back");
    t.dir("src/x");
    t.dir("dst");
    t.file("dst/x", b"the old file");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let wanted = || Spec::new(Kind::Copy, vec![loc(&t, "src/x")], Some(Far::loc(&t, "dst")), opts(&[("exists", word("overwrite")), ("errors", word("skip"))]));
    *breaks.lock().unwrap() = vec!["rename-in"];
    let id = engine.jobs.submit(wanted()).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(log(&engine, id), vec!["permission"]);
    // as it was: the file under its name, and nothing beside it
    assert_eq!(tree(&t, "dst"), vec!["x"]);
    assert_eq!(t.read("dst/x"), b"the old file");
    // the way back is closed too: the file is kept under the other name,
    // and the log names it
    *breaks.lock().unwrap() = vec!["rename-in", "rename-back"];
    let id = engine.jobs.submit(wanted()).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    assert_eq!(names(&t, "dst"), vec!["x~.connav-old"]);
    let kept = tree(&t, "dst").pop().unwrap();
    assert_eq!(t.read(&format!("dst/{kept}")), b"the old file");
    let lines = engine.jobs.log(id, 0, 10).unwrap();
    assert_eq!(lines.iter().map(|l| l.code.as_str()).collect::<Vec<_>>(), vec!["permission", "permission"]);
    assert!(lines[0].path.to_string_lossy().ends_with(&kept), "{:?}", lines[0].path);
    // the search for what jobs left finds it, and says which one it is
    breaks.lock().unwrap().clear();
    let id = engine.jobs.submit(spec(Kind::Parts, &t, &["dst"], None, Options::default())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    let found = engine.jobs.results(id, 0, 10).unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!((&found[0][0], &found[0][1], &found[0][3]), (&Value::Text(t.path(&format!("dst/{kept}"))), &Value::Int(12), &word("old")));
}

/// An error of the one rename that replaces is an error: the old entry is
/// not taken away by the other way instead.
#[test]
fn a_replace_that_the_system_refuses_is_an_error() {
    let t = TempTree::new("hard-replace-refused");
    t.dir("src");
    t.dir("dst");
    t.file("target", b"t");
    t.file("dst/l", b"the old file");
    if !review::file_link(&t, "target", "src/l") {
        return;
    }
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    *breaks.lock().unwrap() = vec!["rename-over"];
    let wanted = Spec::new(Kind::Copy, vec![loc(&t, "src/l")], Some(Far::loc(&t, "dst")), opts(&[("exists", word("overwrite"))]));
    let id = engine.jobs.submit(wanted).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str()), ("error", "permission"));
    // nothing has changed while the question waits
    assert_eq!(tree(&t, "dst"), vec!["l"]);
    assert_eq!(t.read("dst/l"), b"the old file");
    // "retry", when the system lets it: the link takes the name in one step
    breaks.lock().unwrap().clear();
    assert!(engine.jobs.answer(id, q.id, "retry", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Done);
    let p = crate::local::LocalProvider::new();
    assert!(p.stat(&t.path("dst/l"), false, &Control::new()).unwrap().is_link());
    assert_eq!(tree(&t, "dst"), vec!["l"]);
}

/// Windows: a file with the read-only bit is not written over by a file,
/// and a folder or a link does not take its place either.
#[cfg(windows)]
#[test]
fn a_read_only_file_is_replaced_by_nothing() {
    let t = TempTree::new("hard-read-only");
    t.dir("src/a/x");
    t.dir("src/b");
    t.dir("src/c");
    t.dir("target");
    t.dir("dst");
    t.file("src/c/x", b"a new file");
    t.junction("src/b/x", "target");
    t.file("dst/x", b"read-only");
    let read_only = |on: bool| {
        let mut rights = fs::metadata(t.native("dst/x")).unwrap().permissions();
        rights.set_readonly(on);
        fs::set_permissions(t.native("dst/x"), rights).unwrap();
    };
    read_only(true);
    let engine = Engine::new();
    // a folder, a link to a folder, a file
    for source in ["src/a/x", "src/b/x", "src/c/x"] {
        let id = engine.jobs.submit(spec(Kind::Copy, &t, &[source], Some("dst"), opts(&[("exists", word("overwrite"))]))).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str(), q.path.clone()), ("error", "permission", t.path("dst/x")), "{source}");
        assert!(engine.jobs.answer(id, q.id, "skip", false, None).unwrap());
        assert_eq!(end(&engine, id).state, State::Done);
        assert_eq!(tree(&t, "dst"), vec!["x"], "{source}");
        assert_eq!(t.read("dst/x"), b"read-only", "{source}");
        assert!(fs::metadata(t.native("dst/x")).unwrap().permissions().readonly(), "{source}");
    }
    // without the bit all three replace it
    read_only(false);
    done(&engine, spec(Kind::Copy, &t, &["src/c/x"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    assert_eq!(t.read("dst/x"), b"a new file");
    done(&engine, spec(Kind::Copy, &t, &["src/b/x"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    done(&engine, spec(Kind::Copy, &t, &["src/a/x"], Some("dst"), opts(&[("exists", word("overwrite"))])));
    assert_eq!(tree(&t, "dst"), vec!["x/"]);
}

/// The answer "overwrite" was about a file. What has the name when the job
/// comes back to it is looked at again.
#[test]
fn what_has_the_name_is_looked_at_again_before_it_is_replaced() {
    for source in ["src/folder", "src/link"] {
        let t = TempTree::new("hard-replace-again");
        t.dir("src/folder");
        t.dir("target");
        t.dir("dst");
        folder_link(&t, "target", "src/link");
        let name = source.rsplit('/').next().unwrap();
        let at = format!("dst/{name}");
        let engine = Engine::new();
        let ask = || {
            t.file(&at, b"a file");
            let id = engine.jobs.submit(spec(Kind::Copy, &t, &[source], Some("dst"), Options::default())).unwrap();
            let q = asked(&engine, id);
            assert_eq!((q.kind, q.code.as_str()), ("exists", "exists"), "{source}");
            (id, q.id)
        };
        // a folder of the user's takes the name while the question waits
        let (id, q) = ask();
        fs::remove_file(t.native(&at)).unwrap();
        t.dir(&at);
        t.file(&format!("{at}/theirs"), b"kept");
        assert!(engine.jobs.answer(id, q, "overwrite", false, None).unwrap());
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str(), q.path.clone()), ("error", FOLDER_IN_THE_WAY, t.path(&at)), "{source}");
        // it was neither renamed nor removed, and nothing is beside it
        assert_eq!(tree(&t, "dst"), vec![format!("{name}/"), format!("{name}/theirs")], "{source}");
        assert!(engine.jobs.cancel(id));
        assert_eq!(end(&engine, id).state, State::Cancelled);
        assert_eq!(tree(&t, "dst"), vec![format!("{name}/"), format!("{name}/theirs")], "{source}");
        fs::remove_dir_all(t.native(&at)).unwrap();
        // the name is free by then: the new entry takes it
        let (id, q) = ask();
        fs::remove_file(t.native(&at)).unwrap();
        assert!(engine.jobs.answer(id, q, "overwrite", false, None).unwrap());
        assert_eq!(end(&engine, id).state, State::Done, "{source}");
        let p = crate::local::LocalProvider::new();
        let made = p.stat(&t.path(&at), false, &Control::new()).unwrap();
        assert_eq!((made.is_dir(), made.is_link()), (true, name == "link"), "{source}");
        assert_eq!(tree(&t, "dst").len(), 1, "{source}");
    }
}

/// `exists` about the part file is not "the name was taken just now": the
/// job does not look and try again, it asks or leaves the file out.
#[test]
fn an_exists_about_another_name_is_not_decided_again() {
    let t = TempTree::new("hard-exists-other");
    t.file("a.txt", b"alpha");
    t.dir("dst");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    // about the name itself the job decides again, `DECIDE_AGAIN` times
    for (seam, tries) in [("exists-part", 1), ("exists", 1 + DECIDE_AGAIN as usize)] {
        *breaks.lock().unwrap() = vec![seam];
        let wanted = Spec::new(Kind::Copy, vec![loc(&t, "a.txt")], Some(Far::loc(&t, "dst")), opts(&[("errors", word("skip"))]));
        let id = engine.jobs.submit(wanted).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors), (State::Done, 1), "{seam}");
        let tried = breaks.lock().unwrap().iter().filter(|word| **word == "tried").count();
        assert_eq!(tried, tries, "{seam}");
    }
}

// ---- the leftover search ---------------------------------------------------------

#[test]
fn what_a_replace_left_is_found_with_its_form() {
    let t = TempTree::new("hard-leftover-forms");
    t.dir("d");
    t.file("d/report.txt~0123456789abcdef.connav-old", b"the old one");
    t.dir("d/folder~00000000deadbeef.connav-new/below");
    t.file("d/folder~00000000deadbeef.connav-new/below/f.connav-part", b"half");
    t.file("d/f.connav-part", b"p");
    folder_link(&t, "d", "d/link~1111111111111111.connav-new");
    // not of the form: no hex digits, capitals, too few, the ending alone
    t.file("d/plain.connav-old", b"x");
    t.file("d/x~0123456789ABCDEF.connav-old", b"x");
    t.file("d/x~123.connav-new", b"x");
    t.file("d/.connav-new", b"x");
    // nothing before the `~`, and no `~` before the digits
    t.file("d/~0123456789abcdef.connav-old", b"x");
    t.file("d/~0123456789abcdef.connav-new", b"x");
    t.file("d/xa0123456789abcdef.connav-old", b"x");
    t.file("d/x-0123456789abcdef.connav-new", b"x");
    let engine = Engine::new();
    let before = tree(&t, "");
    let search = |deep: bool| {
        let id = engine.jobs.submit(spec(Kind::Parts, &t, &["d"], None, opts(&[("recursive", Value::Bool(deep))]))).unwrap();
        assert_eq!(end(&engine, id).state, State::Done);
        let mut found: Vec<(String, Value, Value)> = engine.jobs.results(id, 0, 100).unwrap().into_iter().map(|r| match &r[0] {
            Value::Text(path) => {
                assert_eq!(r.len(), 4);
                (rel(&t, path), r[1].clone(), r[3].clone())
            }
            other => panic!("{other:?}"),
        }).collect();
        found.sort_by(|a, b| a.0.cmp(&b.0));
        found
    };
    let flat = search(false);
    let names: Vec<(&str, &Value)> = flat.iter().map(|f| (f.0.as_str(), &f.2)).collect();
    assert_eq!(
        names,
        vec![
            ("d/f.connav-part", &word("part")),
            ("d/folder~00000000deadbeef.connav-new", &word("new")),
            ("d/link~1111111111111111.connav-new", &word("new")),
            ("d/report.txt~0123456789abcdef.connav-old", &word("old")),
        ]
    );
    // sizes: of a file; a folder has none
    assert_eq!((&flat[0].1, &flat[1].1, &flat[3].1), (&Value::Int(1), &Value::None, &Value::Int(11)));
    // with the folders below: what is in a folder that was left, too
    let deep = search(true);
    assert_eq!(deep.len(), 5);
    assert_eq!(deep[2].0, "d/folder~00000000deadbeef.connav-new/below/f.connav-part");
    assert_eq!(tree(&t, ""), before);
}

// ---- a name in another case ------------------------------------------------------

/// Does the folder take two spellings of a name for one name?
fn blind_to_case(t: &TempTree) -> bool {
    t.file("Probe", b"");
    let blind = t.native("pROBE").exists();
    fs::remove_file(t.native("Probe")).unwrap();
    if !blind {
        eprintln!("the test folder tells names apart by case: that part of the test is skipped");
    }
    blind
}

/// A rename that changes only the case of a name, by a move with a new
/// name: a file, a folder, a link, and a file that has a second name in
/// another folder.
#[test]
fn a_move_gives_a_name_another_case() {
    let t = TempTree::new("hard-case");
    if !blind_to_case(&t) {
        return;
    }
    t.dir("d/Folder/inner");
    t.dir("e");
    t.file("d/Case.txt", b"file");
    t.file("d/Twice.txt", b"two names");
    folder_link(&t, "d/Folder", "d/Link");
    let p = crate::local::LocalProvider::new();
    p.link(LinkKind::Hard, &t.path("d/Twice.txt"), &t.path("e/elsewhere"), &Control::new()).unwrap();
    let engine = Engine::new();
    for (old, new) in [("Case.txt", "case.TXT"), ("Folder", "FOLDER"), ("Link", "link"), ("Twice.txt", "TWICE.txt")] {
        let id = engine.jobs.submit(spec(Kind::Move, &t, &[&format!("d/{old}")], Some("d"), opts(&[("name", word(new))]))).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 1, 0), "{old}");
        assert!(log(&engine, id).is_empty(), "{old}: {:?}", log(&engine, id));
    }
    assert_eq!(tree(&t, "d"), vec!["FOLDER/", "FOLDER/inner/", "TWICE.txt", "case.TXT", "link"]);
    assert_eq!((t.read("d/TWICE.txt"), t.read("e/elsewhere")), (b"two names".to_vec(), b"two names".to_vec()));
    assert!(p.stat(&t.path("d/link"), false, &Control::new()).unwrap().is_link());
    // a copy to the other spelling is the file itself
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["d/TWICE.txt"], Some("d"), opts(&[("name", word("twice.TXT")), ("exists", word("overwrite"))]))).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), vec![SAME_FILE]);
    assert_eq!(t.read("d/TWICE.txt"), b"two names");
}

/// Two names of one file in one folder that tells them apart: a move of
/// the one onto the other takes the source name away, as before.
#[test]
fn two_names_of_one_file_in_one_folder() {
    let t = TempTree::new("hard-two-names");
    t.dir("d");
    t.file("d/one", b"data");
    let p = crate::local::LocalProvider::new();
    p.link(LinkKind::Hard, &t.path("d/one"), &t.path("d/two"), &Control::new()).unwrap();
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Move, &t, &["d/one"], Some("d"), opts(&[("name", word("two"))])));
    assert_eq!((tree(&t, "d"), s.counters.files_done), (vec!["two".to_string()], 1));
    assert_eq!(t.read("d/two"), b"data");
}

// ---- links that lead off this machine's drives --------------------------------

/// A link whose text is a pipe of this process: what follows the link opens
/// the pipe, and the pipe counts. Nothing the engine does by itself may:
/// not a listing, not a job below a source, not a new link. Whatever is
/// told to follow says `network-link` and has not looked either.
///
/// The system follows a symbolic link to a file to the pipe, and no
/// junction (`sys::windows`, the test of the pipe): where this user may
/// make no symbolic link, the test still sees what the engine says to a
/// junction with such a text, and the pipe sees nothing.
#[cfg(windows)]
#[test]
fn nothing_opens_what_a_link_to_a_device_names() {
    use crate::provider::{BROKEN, NETWORK_LINK};
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    use std::os::windows::fs::symlink_file;
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("hard-pipe-link");
    for dir in ["src", "dst", "dst2", "links", "control"] {
        t.dir(dir);
    }
    // a junction needs no privilege
    create_raw_junction(&trap.native(), &t.native("src/junction")).unwrap();
    let mut names = vec!["junction"];
    // symbolic links to a file: to the pipe, to that link (a hop on this
    // machine), and to it by a path through a junction of this machine
    let symbolic = symlink_file(trap.text(), t.native("src/symlink")).is_ok();
    if symbolic {
        t.junction("away", "src");
        symlink_file("symlink", t.native("src/symlink-hop")).unwrap();
        symlink_file("..\\away\\symlink", t.native("src/symlink-through")).unwrap();
        names.extend(["symlink", "symlink-hop", "symlink-through"]);
    } else {
        eprintln!("symbolic links are not permitted here: the pipe sees nothing in this test");
    }
    assert_eq!(trap.tries(), 0, "making the links opened the pipe");

    // a listing, of each kind there is: the kind is the link's own
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let dir = p.open_dir(&t.path("src"), true, &ctl).unwrap().unwrap();
    let mut seen = Vec::new();
    p.list(&t.path("src"), &ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    assert_eq!(trap.tries(), 0, "the listing of the path");
    p.list_nofollow(&t.path("src"), &ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    dir.list(&ctl, &mut |e| { seen.push(e); Ok(()) }).unwrap();
    seen.extend(names.iter().map(|n| p.stat(&t.path(&format!("src/{n}")), false, &ctl).unwrap()));
    seen.extend(names.iter().map(|n| dir.stat(&Text::from(*n), false, &ctl).unwrap()));
    assert_eq!(seen.len(), 5 * names.len());
    for e in &seen {
        assert!(e.is_link() && e.flags & BROKEN == 0, "{e:?}");
        assert_eq!(e.is_dir(), !e.name.to_string_lossy().starts_with("symlink"), "{e:?}");
    }
    assert_eq!(trap.tries(), 0, "a listing");

    // whatever follows one says why it does not
    let says = |r: Result<()>, what: &str| assert_eq!(r.unwrap_err().code, Code::Other(NETWORK_LINK), "{what}");
    let times = Attrs { mtime_ns: Some(0), ..Attrs::default() };
    for name in &names {
        let (path, name) = (t.path(&format!("src/{name}")), Text::from(*name));
        says(p.stat(&path, true, &ctl).map(drop), "stat");
        says(p.open_read(&path, &ctl).map(drop), "open_read");
        says(p.open_view(&path, &ctl).map(drop), "open_view");
        says(p.set_attrs(&path, &times, true, &ctl), "set_attrs");
        says(dir.stat(&name, true, &ctl).map(drop), "dir stat");
        says(dir.open_dir(&name, true, &ctl).map(drop), "dir open_dir");
        says(dir.open_read(&name, true, &ctl).map(drop), "dir open_read");
        says(dir.set_attrs(&name, &times, true, &ctl), "dir set_attrs");
        assert_eq!(dir.link_leads_to_folder(&Text::from(trap.text().as_str()), &ctl), None);
    }
    assert_eq!(trap.tries(), 0, "a call that follows");
    drop(dir);

    // jobs: a copy and a move take the links as links, a size and a
    // checksum pass them, and with `follow_links` each is `network-link`
    let engine = Engine::new();
    let skip = || ("errors", word("skip"));
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[skip()]))).unwrap();
    let plain = end(&engine, id);
    assert_eq!(plain.state, State::Done);
    let plain_log = log(&engine, id);
    assert_eq!(trap.tries(), 0, "a copy");
    // a copy that follows links takes each of these as the link it is, as
    // the copy before did, and says `network-link` for it; that is no error
    let id = engine.jobs.submit(spec(Kind::Copy, &t, &["src"], Some("dst2"), opts(&[("follow_links", Value::Bool(true)), skip()]))).unwrap();
    let followed = end(&engine, id);
    assert_eq!(followed.state, State::Done);
    let mut said = log(&engine, id);
    assert_eq!(said.iter().filter(|code| *code == NETWORK_LINK).count(), names.len());
    said.retain(|code| code != NETWORK_LINK);
    assert_eq!(said, plain_log);
    assert_eq!((followed.counters.errors, followed.counters.files_done), (plain.counters.errors, plain.counters.files_done));
    assert_eq!(tree(&t, "dst2"), tree(&t, "dst"));
    if symbolic {
        for name in ["symlink", "symlink-hop", "symlink-through"] {
            let made = fs::symlink_metadata(t.native(&format!("dst2/src/{name}"))).unwrap();
            assert!(made.file_type().is_symlink(), "{name}");
            assert_eq!(fs::read_link(t.native(&format!("dst2/src/{name}"))).unwrap(), fs::read_link(t.native(&format!("src/{name}"))).unwrap(), "{name}");
        }
    }
    assert_eq!(trap.tries(), 0, "a copy that follows");
    for kind in [Kind::Size, Kind::Checksum] {
        let id = engine.jobs.submit(spec(kind, &t, &["src"], None, opts(&[skip()]))).unwrap();
        assert_eq!(end(&engine, id).state, State::Done, "{kind:?}");
    }
    // a checksum and attributes of the link itself, which they would follow
    let id = engine.jobs.submit(spec(Kind::Checksum, &t, &["src/junction"], None, opts(&[skip()]))).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), vec![NETWORK_LINK]);
    let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["src/junction"], None, opts(&[("follow", Value::Bool(true)), ("mtime_ns", Value::Int(0)), skip()]))).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), vec![NETWORK_LINK]);
    assert_eq!(trap.tries(), 0, "a size, a checksum, attributes");
    if symbolic {
        // a new link to the pipe: not looked at, made as a link to a file
        let s = done(&engine, spec(Kind::Link, &t, &["src"], Some("links"), opts(&[("name", word("new")), ("text", word(&trap.text()))])));
        assert_eq!(log(&engine, s.id), vec![FILE_LINK]);
        assert_eq!(trap.tries(), 0, "a new link");
    }
    // a move to another folder and a delete for good
    let s = done(&engine, spec(Kind::Move, &t, &["src"], Some("links"), Options::default()));
    assert_eq!(s.counters.errors, 0);
    let s = done(&engine, spec(Kind::Delete, &t, &["links"], None, opts(&[("trash", Value::Bool(false))])));
    assert_eq!(s.counters.errors, 0);
    assert!(!t.native("links").exists());
    assert_eq!(trap.tries(), 0, "a move and a delete");

    // and the pipe does see a call that follows: the system's own
    if symbolic {
        for (text, name) in [(trap.text(), "control/symlink"), ("symlink".to_string(), "control/hop")] {
            symlink_file(text, t.native(name)).unwrap();
            assert_eq!(trap.tries(), 0);
        }
        let _ = fs::metadata(t.native("control/hop"));
        assert_eq!(trap.tries(), 1, "the pipe did not see the system follow the link");
    }
}

/// A folder that goes to the Recycle Bin with a link in it: the shell takes
/// the folder as it is and does not open what the link names.
#[cfg(windows)]
#[test]
fn the_recycle_bin_opens_nothing_a_link_names() {
    use crate::sys::windows::PipeTrap;
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("hard-pipe-bin");
    // declared after the tree: it goes first, and cleans the bin on a panic too
    let bin = BinGuard::new(&t);
    t.dir("work/folder");
    t.file("work/folder/f", b"f");
    if std::os::windows::fs::symlink_file(trap.text(), t.native("work/folder/link")).is_err() {
        eprintln!("symbolic links are not permitted here: the test is skipped");
        return;
    }
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Delete, &t, &["work/folder"], None, opts(&[("no_trash", word("skip"))])));
    if s.counters.skipped != 0 {
        eprintln!("this drive has no Recycle Bin ({:?}): the test sees nothing", log(&engine, s.id));
    } else {
        assert_eq!((bin.own().len(), s.counters.errors), (1, 0));
        assert!(!t.native("work/folder").exists());
    }
    assert_eq!(trap.tries(), 0);
}

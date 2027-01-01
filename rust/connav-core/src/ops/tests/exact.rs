//! Tests of what a sync knows of the entries it changes: links that count as
//! themselves, which file an entry is, and what is in it (`compare.rs`,
//! `ops/syncing.rs`).

use super::comparing::{compared, compared_with, file, nothing_away, row, told};
use super::syncing::{plan, planned, run, skipping, Bin, LEFT, RIGHT};
use super::*;
use crate::compare::{Compared, Content, Links, PlanInfo, Rule, Rules};
use crate::local::STAND_INS;

fn as_links() -> Rules {
    Rules { links: Links::Copy, ..Rules::default() }
}

fn verified() -> Rules {
    Rules { verify: true, ..Rules::default() }
}

fn for_good() -> Options {
    Options { trash: false, ..skipping() }
}

/// What the link at `rel` holds.
fn held(t: &TempTree, rel: &str) -> String {
    let dir = crate::local::LocalProvider::new();
    dir.read_link(&t.path(rel), &Control::new()).unwrap().to_string_lossy()
}

/// The folder `rel` of a test stands in for a place this machine does not
/// have (`STAND_INS`), until this goes.
pub(super) struct StandIn(&'static str, Text);

impl StandIn {
    pub(super) fn new(what: &'static str, t: &TempTree, rel: &str) -> StandIn {
        crate::events::lock(&STAND_INS).push((what, t.path(rel)));
        StandIn(what, t.path(rel))
    }
}

impl Drop for StandIn {
    fn drop(&mut self) {
        crate::events::lock(&STAND_INS).retain(|(what, root)| (*what, root) != (self.0, &self.1));
    }
}

fn sorted(mut rows: Vec<String>) -> Vec<String> {
    rows.sort();
    rows
}

/// Runs the plan of a mirror to the right with a hook that knows its point.
fn hooked(engine: &Engine, t: &Arc<TempTree>, info: &PlanInfo, options: Options, seam: impl Fn(&TempTree, &str) + Send + Sync + 'static) -> Summary {
    let tree_of = t.clone();
    let job = engine.sync_with(info.id, options, |spec| spec.seam = Some(Arc::new(move |_, point, _| seam(&tree_of, point)))).unwrap();
    end(engine, job)
}

/// Links on both sides, on one, and against files and folders; every target is
/// a folder whose bytes are looked at in the end.
fn furnish(t: &TempTree) {
    for far in ["far-a", "far-b", "far-c"] {
        file(t, &format!("{far}/f"), far.as_bytes(), 0);
    }
    for side in ["l", "r"] {
        file(t, &format!("{side}/same"), b"same", 0);
        folder_link(t, "far-a", &format!("{side}/alike"));
    }
    t.dir("l/new");
    folder_link(t, "far-a", "l/new/link");
    folder_link(t, "far-a", "l/other");
    folder_link(t, "far-b", "r/other");
    folder_link(t, "far-c", "r/gone");
    t.dir("r/old");
    file(t, "r/old/f", b"old", 0);
    folder_link(t, "far-c", "r/old/link");
    folder_link(t, "far-a", "l/link-file");
    file(t, "r/link-file", b"a file", 0);
    folder_link(t, "far-a", "l/link-folder");
    file(t, "r/link-folder/in", b"in a folder", 0);
    file(t, "l/file-link", b"a file", 0);
    folder_link(t, "far-c", "r/file-link");
    file(t, "l/folder-link/in", b"in a folder", 0);
    folder_link(t, "far-c", "r/folder-link");
}

fn untouched(t: &TempTree) {
    for far in ["far-a", "far-b", "far-c"] {
        assert_eq!((tree(t, far), t.read(&format!("{far}/f"))), (vec!["f".to_string()], far.as_bytes().to_vec()), "{far}");
    }
}

/// A mirror makes, replaces and deletes links as links: the other side has the
/// same texts afterwards, and no folder a link leads to was entered or changed.
#[test]
fn a_tree_with_links_is_mirrored_as_links() {
    let t = Arc::new(TempTree::new("exact-mirror"));
    furnish(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, as_links());
    assert_eq!(
        told(&c),
        [
            "alike equal", "file-link different:type", "folder-link different:type", "folder-link/in left-only", "gone right-only", "link-file different:type",
            "link-folder different:type", "link-folder/in right-only", "new left-only", "new/link left-only", "old right-only", "old/f right-only", "old/link right-only",
            "other different:target", "same equal",
        ]
    );
    let info = plan(&engine, id, RIGHT);
    let [steps, left_out] = planned(&engine, info.id);
    let want = [
        "copy right file-link", "copy right folder-link/in", "delete right link-file", "delete right link-folder", "delete right old", "delete-link right file-link",
        "delete-link right folder-link", "delete-link right gone", "folder right folder-link", "folder right new", "make-link right link-file",
        "make-link right link-folder", "make-link right new/link", "replace-link right other",
    ];
    assert_eq!((sorted(steps), left_out), (want.map(String::from).to_vec(), vec![]));
    assert_eq!((info.links, info.relinks, info.copies, info.deletes, info.delete_files), (3, 1, 2, 6, 1 + 1 + 2 + 3));
    assert_eq!(info.delete_bytes, 6 + 11 + 3);
    let rows = engine.plan(info.id).unwrap().rows(0, usize::MAX, false);
    let text = |what: &str, path: &str| rows.iter().find(|r| r.what == what && r.path == Text::from(path)).unwrap().link.clone().map(|l| l.to_string_lossy());
    assert_eq!((text("replace-link", "other"), text("delete-link", "gone"), text("copy", "file-link")), (Some(held(&t, "l/other")), Some(held(&t, "r/gone")), None));
    let entered = Arc::new(Mutex::new(Vec::new()));
    let seen = entered.clone();
    let job = engine
        .sync_with(info.id, Options { trash: false, ..Options::default() }, |spec| {
            spec.seam = Some(Arc::new(move |_, point, path: &Text| {
                if point == "enter" {
                    crate::events::lock(&seen).push(path.to_string_lossy());
                }
            }))
        })
        .unwrap();
    let s = end(&engine, job);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped, log(&engine, job)), (State::Done, 0, 0, vec![]));
    assert_eq!((s.counters.files_done, s.counters.files_total), (2 + 2 + 3 + 1 + 7, Some(2 + 2 + 3 + 1 + 7)));
    // (folders are entered to delete them, and no link is one)
    let entered = crate::events::lock(&entered).clone();
    assert!(entered.len() == 2 && entered.iter().all(|p| p.ends_with("old") || p.ends_with("link-folder")), "{entered:?}");
    untouched(&t);
    assert_eq!(tree(&t, "r"), tree(&t, "l"));
    for link in ["alike", "new/link", "other", "link-file", "link-folder"] {
        let (l, r) = (held(&t, &format!("l/{link}")), held(&t, &format!("r/{link}")));
        assert_eq!(l, r, "{link}");
    }
    assert!(told(&c).iter().all(|row| row.ends_with(" equal")), "{:?}", told(&c));
    let (_, again) = compared(&engine, &t, as_links());
    assert!(told(&again).iter().all(|row| row.ends_with(" equal")), "{:?}", told(&again));
}

/// The link that a step is about holds another text by now, or a file has its
/// name: it is as it was, and so is what the text leads to.
#[test]
fn a_link_that_changed_since_the_compare_stays() {
    fn other(t: &TempTree, at: &str) {
        if fs::remove_file(t.native(at)).is_err() {
            fs::remove_dir(t.native(at)).unwrap();
        }
        folder_link(t, "far-b", at);
    }
    // (when it is exchanged: after the plan, or at a point of the run)
    let cases = [
        ("make", "", "l/x"),
        ("replace", "", "l/x"),
        ("replace", "", "r/x"),
        ("replace", "link", "r/x"),
        ("delete", "", "r/x"),
        ("delete", "delete", "r/x"),
        ("instead", "", "l/x"),
        ("instead", "delete", "r/x"),
        ("in", "", "r/d/x"),
        ("in", "delete", "r/d/x"),
    ];
    for (what, point, at) in cases {
        for trash in [true, false] {
            if trash && (cfg!(windows) || point == "delete") {
                continue;
            }
            let t = Arc::new(TempTree::new("exact-changed"));
            for far in ["far-a", "far-b", "far-c"] {
                file(&t, &format!("{far}/f"), far.as_bytes(), 0);
            }
            t.dir("l");
            t.dir("r");
            if matches!(what, "make" | "replace") {
                folder_link(&t, "far-a", "l/x");
            }
            match what {
                "replace" | "delete" => folder_link(&t, "far-c", "r/x"),
                "instead" => {
                    file(&t, "l/x", b"a file", 0);
                    if at == "l/x" {
                        fs::remove_file(t.native("l/x")).unwrap();
                        folder_link(&t, "far-a", "l/x");
                        file(&t, "r/x", b"a file", 0);
                    } else {
                        folder_link(&t, "far-c", "r/x");
                    }
                }
                "in" => {
                    t.dir("r/d");
                    folder_link(&t, "far-c", "r/d/x");
                }
                _ => {}
            }
            let bin = Bin::new(&t);
            let engine = Engine::new();
            let (id, _) = compared(&engine, &t, as_links());
            let info = plan(&engine, id, RIGHT);
            let was = tree(&t, "r");
            if point.is_empty() {
                other(&t, at);
            }
            let once = AtomicBool::new(false);
            let s = hooked(&engine, &t, &info, Options { trash, ..skipping() }, move |t, here| {
                if here == point && !once.swap(true, Ordering::SeqCst) {
                    other(t, at);
                }
            });
            let about = format!("{what} {point} {at} {trash}: {:?}", log(&engine, s.id));
            assert!(log(&engine, s.id).iter().all(|code| code == CHANGED) && s.counters.errors == 1, "{about}");
            assert_eq!((tree(&t, "r"), bin.has()), (was, vec![]), "{about}");
            assert!(held(&t, at).contains("far-b"), "{about}");
            if at == "l/x" && what == "replace" {
                assert!(held(&t, "r/x").contains("far-c"), "{about}");
            }
            untouched(&t);
        }
    }
}

/// Another program takes the name while the link is made, or while the old link
/// is out of the way: what it put there stays, and nothing is lost.
#[test]
fn a_name_that_is_taken_while_a_link_is_put_there_stays() {
    for (there, point) in [(false, "link"), (true, "aside")] {
        let t = Arc::new(TempTree::new("exact-taken"));
        for far in ["far-a", "far-b"] {
            file(&t, &format!("{far}/f"), far.as_bytes(), 0);
        }
        t.dir("l");
        t.dir("r");
        folder_link(&t, "far-a", "l/x");
        if there {
            folder_link(&t, "far-b", "r/x");
        }
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, as_links());
        let info = plan(&engine, id, RIGHT);
        let s = hooked(&engine, &t, &info, for_good(), move |t, here| {
            if here == point {
                t.file("r/x", b"somebody else's");
            }
        });
        assert_eq!((s.counters.errors, t.read("r/x")), (1, b"somebody else's".to_vec()), "{point}");
        let left = tree(&t, "r");
        assert_eq!(left.len(), 1 + usize::from(there), "{left:?}");
        if there {
            // (the link that was there has another name now, and the log says it)
            let kept = left.iter().find(|name| name.contains(OLD_SUFFIX)).unwrap();
            assert!(held(&t, &format!("r/{kept}")).contains("far-b"));
            let lines = engine.jobs.log(s.id, 0, 10).unwrap();
            assert!(lines.iter().any(|line| line.path.to_string_lossy().ends_with(kept.as_str())), "{lines:?}");
        }
        assert_eq!((tree(&t, "far-a"), t.read("far-b/f")), (vec!["f".to_string()], b"far-b".to_vec()));
    }
}

/// Another program puts its own entry at a name right after a step made one there:
/// the row is not taken for done, and no later plan of the same compare takes that
/// entry for one that was seen.
#[test]
fn a_row_is_done_only_by_what_the_step_made() {
    for (what, there) in [("link", false), ("link", true), ("file", false), ("file", true)] {
        let t = Arc::new(TempTree::new("exact-settled"));
        for far in ["far-a", "far-b", "far-c"] {
            file(&t, &format!("{far}/f"), far.as_bytes(), 0);
        }
        t.dir("l");
        t.dir("r");
        if what == "link" {
            folder_link(&t, "far-a", "l/x");
        } else {
            file(&t, "l/x", b"ours", 0);
        }
        match (what, there) {
            ("link", true) => folder_link(&t, "far-c", "r/x"),
            ("file", true) => file(&t, "r/x", b"an old text", 0),
            _ => {}
        }
        let engine = Engine::new();
        let (id, c) = compared(&engine, &t, as_links());
        let before = told(&c);
        let info = plan(&engine, id, RIGHT);
        let s = hooked(&engine, &t, &info, for_good(), move |t, point| match (what, point) {
            ("link", "linked") => {
                fs::remove_file(t.native("r/x")).or_else(|_| fs::remove_dir(t.native("r/x"))).unwrap();
                folder_link(t, "far-b", "r/x");
            }
            // (of the same length, by a rename, as an editor saves)
            ("file", "written") => {
                t.file("theirs", b"thrs");
                fs::rename(t.native("theirs"), t.native("r/x")).unwrap();
            }
            _ => {}
        });
        let about = format!("{what} {there}: {:?}", log(&engine, s.id));
        let theirs = |t: &TempTree| if what == "link" { held(t, "r/x").contains("far-b") } else { t.read("r/x") == b"thrs" };
        assert!(theirs(&t), "{about}");
        assert_eq!(told(&c), before, "{about}");
        if what == "link" {
            assert_eq!((log(&engine, s.id), s.counters.errors, s.counters.files_done), (vec![CHANGED.to_string()], 1, 0), "{about}");
        }
        // the next plan of the same rows leaves it alone, too
        let next = if there { engine.sync_plan(id, Rule::Delete([false, true]), Some(&[row(&c, "x")])) } else { engine.sync_plan(id, RIGHT, None) };
        let s = run(&engine, next.unwrap().id, for_good());
        assert_eq!(s.counters.errors, 1, "{about} {:?}", log(&engine, s.id));
        assert!(theirs(&t), "{about}");
        untouched(&t);
    }
}

/// A link takes the place of a file or a folder that is gone when the link cannot
/// get the name: it is not taken away, too, and the log says where it is.
#[test]
fn a_link_that_cannot_take_the_name_is_kept() {
    for folder in [false, true] {
        // (something else has the name by then, or the system refuses the rename and
        // nothing has it)
        for taken in [true, false] {
            let t = Arc::new(TempTree::new("exact-kept"));
            file(&t, "far-a/f", b"far-a", 0);
            t.dir("l");
            t.dir("r");
            folder_link(&t, "far-a", "l/x");
            file(&t, if folder { "r/x/in" } else { "r/x" }, b"it goes", 0);
            let engine = Engine::new();
            let (id, c) = compared(&engine, &t, as_links());
            let info = plan(&engine, id, RIGHT);
            let _refused = (!taken).then(|| StandIn::new("no-rename", &t, "r"));
            let s = hooked(&engine, &t, &info, for_good(), move |t, point| {
                if point == "put" && taken {
                    t.file("r/x", b"somebody else's");
                }
            });
            let lines = engine.jobs.log(s.id, 0, 10).unwrap();
            let codes: Vec<&str> = lines.iter().map(|line| line.code.as_str()).collect();
            assert_eq!((s.counters.errors, codes), (1, vec![if taken { "exists" } else { "permission" }, "not-placed"]), "{lines:?}");
            let left = tree(&t, "r");
            let kept = left.iter().find(|name| name.contains(NEW_SUFFIX)).unwrap_or_else(|| panic!("{left:?} {lines:?}"));
            assert!(held(&t, &format!("r/{kept}")).contains("far-a"));
            assert!(lines[1].path.to_string_lossy().ends_with(kept.as_str()), "{lines:?}");
            assert_eq!(lines[1].detail.as_deref().unwrap_or("").contains("nothing has it now"), !taken, "{lines:?}");
            assert_eq!(left.len(), 1 + usize::from(taken), "{left:?}");
            // (the row knows that what was there is gone)
            assert_eq!(told(&c)[0], "x left-only");
            assert_eq!(t.read("far-a/f"), b"far-a");
        }
    }
}

/// A link of the same text goes as itself, to the trash where that takes links
/// (Linux) and else for good, after the question every such entry asks.
#[test]
fn a_link_that_goes_leaves_its_target() {
    let t = TempTree::new("exact-delete");
    file(&t, "far/deep/f", b"far", 0);
    t.dir("l");
    t.dir("r");
    folder_link(&t, "far", "r/x");
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, as_links());
    let info = engine.sync_plan(id, Rule::Delete([false, true]), Some(&[row(&c, "x")])).unwrap();
    assert_eq!(planned(&engine, info.id), [vec!["delete-link right x".to_string()], vec![]]);
    let job = engine.sync_run(info.id, Options::default()).unwrap();
    if cfg!(windows) {
        let q = asked(&engine, job);
        assert_eq!(&*q.code, NO_TRASH);
        assert!(engine.jobs.answer(job, q.id, "delete", false, None).unwrap());
    }
    let s = end(&engine, job);
    assert_eq!((s.state, s.counters.errors, log(&engine, job)), (State::Done, 0, vec![]));
    assert_eq!((tree(&t, "r"), tree(&t, "far"), t.read("far/deep/f")), (vec![], vec!["deep/".to_string(), "deep/f".into()], b"far".to_vec()));
    assert_eq!(bin.has(), if cfg!(windows) { vec![] } else { vec!["x".to_string()] });
}

/// Without the option a link is what it was before: a row that is in no plan.
/// The texts of links are read only when they count.
#[test]
fn links_are_left_out_unless_the_compare_says_so() {
    let t = TempTree::new("exact-leave");
    furnish(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    assert!(told(&c).contains(&"other not-compared:link".into()));
    assert!(c.data().nodes.iter().all(|n| n.sides.iter().flatten().all(|s| s.link.is_none())));
    let [steps, left_out] = planned(&engine, plan(&engine, id, RIGHT).id);
    assert!(steps.iter().chain(&left_out).all(|s| !s.contains("-link ")), "{steps:?}");
    assert!(left_out.contains(&"not-compared other".to_string()) && left_out.contains(&"partial old".to_string()));
}

/// Links of an archive: the rules of the copy hold for them, an archive takes
/// links, and none that is no symbolic one.
#[test]
fn links_come_out_of_an_archive_and_go_into_one() {
    use crate::archive::tests::{inside, zip_of, zm, Zm};
    let link = |name: &str, target: &str| Zm { mode: 0o120_777, ..zm(name, target.as_bytes()) };
    let t = TempTree::new("exact-zip");
    t.file("a.zip", &zip_of(&[zm("sub/f", b"in"), link("sub/good", "f"), link("sub/up", "../sub/f"), link("sub/out", "../../far"), link("sub/root", "/far")]));
    t.dir("far");
    t.dir("r");
    let engine = Engine::new();
    let rules = || Rules { time: false, ..as_links() };
    let both = || Spec::new(Kind::Compare, vec![inside(&t, "a.zip", ""), loc(&t, "r")], None, Options::default());
    {
        // (a system that lets nobody make one: every link is left out with the
        // reason, and nobody is asked)
        let _none = StandIn::new("no-privilege", &t, "r");
        file(&t, "r/sub/good", b"in the way", 0);
        let (id, c) = compared_with(&engine, both(), nothing_away(), rules());
        assert!(told(&c).contains(&"sub/good different:type".into()));
        let s = run(&engine, plan(&engine, id, RIGHT).id, for_good());
        assert_eq!((sorted(log(&engine, s.id)), s.counters.skipped, s.counters.errors), (vec!["no-privilege".to_string(), "no-privilege".into(), UNSAFE_LINK.into(), UNSAFE_LINK.into()], 2, 2));
        let lines = engine.jobs.log(s.id, 0, 10).unwrap();
        assert!(lines.iter().filter(|l| l.code == "no-privilege").all(|l| l.kind == LogKind::LeftOut));
        // and nothing went for one that could not be made
        assert_eq!((tree(&t, "r"), t.read("r/sub/good")), (vec!["sub/".to_string(), "sub/f".into(), "sub/good".into()], b"in the way".to_vec()));
        fs::remove_file(t.native("r/sub/good")).unwrap();
    }
    if !super::review::file_link(&t, "far", "probe") {
        return;
    }
    let (id, _) = compared_with(&engine, both(), nothing_away(), rules());
    let s = run(&engine, plan(&engine, id, RIGHT).id, for_good());
    assert_eq!(log(&engine, s.id), [UNSAFE_LINK, UNSAFE_LINK]);
    assert_eq!(tree(&t, "r"), ["sub/", "sub/f", "sub/good", "sub/up"]);
    assert_eq!((held(&t, "r/sub/good"), held(&t, "r/sub/up").replace('\\', "/")), ("f".to_string(), "../sub/f".to_string()));
    let (id, c) = compared_with(&engine, both(), nothing_away(), rules());
    assert_eq!(told(&c), ["sub different", "sub/f equal", "sub/good equal", "sub/out left-only", "sub/root left-only", "sub/up equal"]);
    // back into it: what the folder does not have goes, and a link is made
    fs::remove_file(t.native("r/sub/good")).unwrap();
    fs::rename(t.native("r/sub/up"), t.native("r/sub/new")).unwrap();
    drop((id, c));
    let (id, _) = compared_with(&engine, both(), nothing_away(), rules());
    run(&engine, plan(&engine, id, LEFT).id, for_good());
    let (_, c) = compared_with(&engine, both(), nothing_away(), rules());
    assert_eq!(told(&c), ["sub equal", "sub/f equal", "sub/new equal"]);
}

/// A junction is of Windows alone: an archive has none, and the plan says it.
/// A volume that is mounted at a folder is a mount, and in no plan.
#[cfg(windows)]
#[test]
fn a_junction_does_not_go_into_an_archive() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("exact-junction");
    file(&t, "far/f", b"far", 0);
    t.file("a.zip", &zip_of(&[zm("f", b"in")]));
    t.dir("r");
    folder_link(&t, "far", "r/link");
    // (a volume that is none: the text is all that counts)
    crate::sys::windows::create_raw_junction("\\??\\Volume{00000000-0000-0000-0000-000000000000}\\", &t.native("r/disk")).unwrap();
    crate::sys::windows::create_raw_lx_link("/etc", None, &t.native("r/linux")).unwrap();
    let engine = Engine::new();
    let both = Spec::new(Kind::Compare, vec![inside(&t, "a.zip", ""), loc(&t, "r")], None, Options::default());
    let (id, c) = compared_with(&engine, both, nothing_away(), as_links());
    assert_eq!(told(&c), ["disk not-compared:mount", "f left-only", "link right-only", "linux not-compared:link"]);
    assert_eq!(sorted(planned(&engine, plan(&engine, id, LEFT).id)[1].clone()), ["no-links link", "not-compared disk", "not-compared linux"]);
}

/// Between the compare and the plan another file takes the name, with the same
/// size and the same time. A listing tells the number of every entry, so the
/// file is not copied, not replaced and not deleted, whether the compare looked
/// at it alone, in a pair that differs, or in a folder.
#[test]
fn a_file_exchanged_before_the_plan_is_not_taken_for_the_one_of_the_compare() {
    for trash in [true, false] {
        let t = Arc::new(TempTree::new("exact-exchanged"));
        for name in ["l/new", "r/only", "r/d/f"] {
            file(&t, name, b"compared", 0);
        }
        file(&t, "l/both", b"newer", 10);
        file(&t, "r/both", b"compared", 0);
        let bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, c) = compared(&engine, &t, Rules::default());
        assert!(c.data().nodes.iter().flat_map(|n| n.sides.iter().flatten()).all(|s| s.dev.is_some() && s.ino.is_some()), "every entry has its number");
        for name in ["l/new", "r/only", "r/d/f", "r/both"] {
            file(&t, "another", b"another!", 0);
            fs::rename(t.native("another"), t.native(name)).unwrap();
        }
        let info = plan(&engine, id, RIGHT);
        assert_eq!((info.steps, info.unnumbered), (4, [false, false]));
        let job = engine.sync_run(info.id, Options { trash, ..skipping() }).unwrap();
        assert_eq!((end(&engine, job).counters.files_done, log(&engine, job)), (0, vec![CHANGED.to_string(); 4]));
        assert_eq!((tree(&t, "r"), bin.has()), (vec!["both".to_string(), "d/".into(), "d/f".into(), "only".into()], vec![]));
        for name in ["r/only", "r/d/f", "r/both"] {
            assert_eq!(t.read(name), b"another!", "{name}");
        }
    }
}

/// A disk whose listing tells no numbers (FAT): the plan says so for that side,
/// and the numbers are those of the plan, as before.
#[cfg(windows)]
#[test]
fn a_side_without_numbers_is_told_and_goes_by_the_plan() {
    let t = Arc::new(TempTree::new("exact-bare"));
    let _bare = StandIn::new("no-numbers", &t, "r");
    file(&t, "l/new", b"compared", 0);
    file(&t, "r/only", b"compared", 0);
    file(&t, "r/d/f", b"compared", 0);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let had = ["new", "only"].map(|path| {
        let id = row(&c, path) as usize;
        c.data().nodes[id].sides.iter().flatten().all(|s| s.ino.is_some())
    });
    assert_eq!(had, [true, false]);
    let info = plan(&engine, id, RIGHT);
    assert_eq!((info.unnumbered, info.steps), ([false, true], 3));
    file(&t, "another", b"another!", 0);
    fs::rename(t.native("another"), t.native("r/only")).unwrap();
    let job = engine.sync_run(info.id, for_good()).unwrap();
    end(&engine, job);
    assert_eq!((log(&engine, job), tree(&t, "r"), t.read("r/only")), (vec![CHANGED.to_string()], vec!["new".to_string(), "only".into()], b"another!".to_vec()));
}

/// Windows brings a folder's note of a file up to date only for the name the
/// file was opened by. A file that was changed by another of its names is left
/// (`changed`), and the next compare has it right.
#[cfg(windows)]
#[test]
fn an_old_note_of_a_file_ends_in_a_file_that_is_left() {
    let t = TempTree::new("exact-note");
    file(&t, "l/f", b"compared", 0);
    t.dir("r");
    fs::hard_link(t.native("l/f"), t.native("name")).unwrap();
    // (what the folder l says of it is brought up to date by this look)
    let _ = fs::metadata(t.native("l/f")).unwrap();
    fs::write(t.native("name"), b"changed by its other name").unwrap();
    let engine = Engine::new();
    let mut tries = Vec::new();
    for _ in 0..2 {
        let (id, _) = compared(&engine, &t, Rules::default());
        let job = engine.sync_run(plan(&engine, id, RIGHT).id, skipping()).unwrap();
        end(&engine, job);
        tries.push(log(&engine, job));
        if tree(&t, "r") == ["f"] {
            break;
        }
        assert_eq!(tries.last().unwrap(), &[CHANGED.to_string()]);
    }
    assert_eq!((t.read("r/f"), tries.last().unwrap().len()), (b"changed by its other name".to_vec(), 0));
}

/// The result as one of a file system that keeps no time of the last change:
/// then a file can be written to and look as before.
fn without_change_times(c: &Compared) {
    for node in &mut c.data().nodes {
        for side in node.sides.iter_mut().flatten() {
            side.change_ns = None;
        }
    }
}

/// A file is rewritten in place, with the same length, and gets its time back.
/// Without `verify` it is taken for what was compared, with it every step
/// leaves it.
#[test]
fn a_file_rewritten_in_place_is_noticed_by_its_content() {
    let rewrite = |t: &TempTree, name: &str| {
        use std::io::Write;
        fs::OpenOptions::new().write(true).open(t.native(name)).unwrap().write_all(b"REWRITE!").unwrap();
        set_mtime(t, name, super::comparing::THEN);
    };
    for (verify, trash) in [(false, false), (true, false), (true, true)] {
        let t = Arc::new(TempTree::new("exact-verify"));
        file(&t, "l/new", b"compared", 0);
        file(&t, "l/source", b"compared", 0);
        file(&t, "r/source", b"old", -10);
        file(&t, "l/target", b"newer", 10);
        file(&t, "r/target", b"compared", 0);
        file(&t, "r/only", b"compared", 0);
        file(&t, "r/d/a", b"compared", 0);
        file(&t, "r/d/z", b"compared", 0);
        file(&t, "r/kind", b"compared", 0);
        file(&t, "l/kind/in", b"x", 0);
        let _bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, c) = compared(&engine, &t, Rules { verify, ..Rules::default() });
        assert!(c.data().nodes.iter().flat_map(|n| n.sides.iter().flatten()).all(|s| s.sum.is_some() == (verify && !s.is_folder())), "a sum for every file");
        without_change_times(&c);
        let info = plan(&engine, id, RIGHT);
        assert_eq!((info.verify, info.steps), (verify, 8));
        let names = ["l/new", "l/source", "r/target", "r/only", "r/d/z", "r/kind"];
        let was = tree(&t, "r");
        for name in names {
            rewrite(&t, name);
        }
        let job = engine.sync_run(info.id, Options { trash, ..skipping() }).unwrap();
        let s = end(&engine, job);
        if !verify {
            assert_eq!((log(&engine, job), t.read("r/new")), (vec![], b"REWRITE!".to_vec()));
            continue;
        }
        // (what would come into a folder that was not made is left out)
        assert_eq!(log(&engine, job).iter().filter(|c| *c == CHANGED).count(), 6, "{:?}", log(&engine, job));
        assert_eq!((s.counters.errors, s.counters.files_done), (6, 0));
        assert_eq!((tree(&t, "r"), t.read("r/source"), t.read("r/d/a")), (was, b"old".to_vec(), b"compared".to_vec()));
        for name in names {
            assert_eq!(t.read(name), b"REWRITE!", "{name}");
        }
    }
}

/// With `verify` a mirror does what it does without, the progress counts what is
/// read again, and a cancel ends the reading of the compare and of the run.
#[test]
fn a_verified_mirror_reads_everything_again() {
    for trash in [true, false] {
        for content in [Content::None, Content::Bytes, Content::Hash, Content::Text] {
            let t = Arc::new(TempTree::new("exact-whole"));
            let long = |c: u8| vec![c; 10_000];
            for side in ["l", "r"] {
                file(&t, &format!("{side}/same"), &long(b's'), 0);
            }
            file(&t, "l/newer", &long(b'n'), 10);
            file(&t, "r/newer", b"old", 0);
            // (alike by its facts, and other bytes at the start)
            file(&t, "l/bytes", &[&b"1"[..], &long(b'b')].concat(), 0);
            file(&t, "r/bytes", &[&b"2"[..], &long(b'b')].concat(), 0);
            file(&t, "l/new", &long(b'x'), 0);
            file(&t, "r/only", b"only", 0);
            file(&t, "r/d/f", b"in d", 0);
            folder_link(&t, "l", "r/d/link");
            let _bin = Bin::new(&t);
            let engine = Engine::new();
            let rules = Rules { content, chunk: 4096, links: Links::Copy, ..verified() };
            let (id, c) = compared(&engine, &t, rules.clone());
            let told = told(&c);
            assert_eq!(told.contains(&"bytes different".into()), content != Content::None, "{told:?}");
            assert!(told.contains(&"same equal".into()));
            // (a folder with a link in it does not go to the trash of Windows)
            let trash = trash && !cfg!(windows);
            let info = plan(&engine, id, RIGHT);
            let s = run(&engine, info.id, Options { trash, ..Options::default() });
            assert_eq!((s.counters.errors, s.counters.bytes_total), (0, Some(s.counters.bytes_done)), "{content:?} {trash}");
            assert_eq!(t.read("r/newer"), long(b'n'));
            let (_, again) = compared(&engine, &t, Rules { content: Content::Bytes, ..rules });
            let equal = super::comparing::told(&again);
            assert_eq!(equal.iter().filter(|r| !r.ends_with(" equal")).count(), usize::from(content == Content::None), "{equal:?}");
        }
    }
    let t = Arc::new(TempTree::new("exact-cancel"));
    file(&t, "l/f", &vec![b'f'; 40_000], 0);
    file(&t, "r/only", &vec![b'o'; 40_000], 0);
    let engine = Engine::new();
    let stop = || -> crate::jobs::Seam {
        let reads = AtomicUsize::new(0);
        Arc::new(move |job: &Job, point: &str, _: &Text| {
            if point == "read" && reads.fetch_add(1, Ordering::SeqCst) == 3 {
                job.ctl.cancel();
            }
        })
    };
    let rules = Rules { chunk: 4096, ..verified() };
    let mut spec = super::comparing::sides(&t);
    spec.seam = Some(stop());
    let id = engine.compare_with(spec, nothing_away(), rules.clone()).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    let (id, _) = compared(&engine, &t, rules);
    let info = engine.sync_plan(id, Rule::Delete([false, true]), Some(&[row(&engine.compared(id).unwrap(), "only")])).unwrap();
    let job = engine.sync_with(info.id, for_good(), |spec| spec.seam = Some(stop())).unwrap();
    assert_eq!((end(&engine, job).state, tree(&t, "r")), (State::Cancelled, vec!["only".to_string()]));
}

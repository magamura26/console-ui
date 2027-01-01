//! Tests of the plans (`compare/plan.rs`) and of their run (`ops/syncing.rs`).

use super::comparing::{compared, compared_with, file, mask, nothing_away, row, sides, told};
use super::*;
use crate::compare::{Compared, Content, Links, PlanInfo, Rule, Rules, State as Is, PLAN_VOID};
use crate::error::Result;

pub const RIGHT: Rule = Rule::Mirror(1);
pub const LEFT: Rule = Rule::Mirror(0);

/// The trash of a test, in its own folder: `Bin::PLACE` has what was put
/// there. Nothing of a test comes to the trash of the user who runs it.
pub struct Bin<'a> {
    t: &'a TempTree,
    #[cfg(unix)]
    _home: HomeTrash,
    #[cfg(windows)]
    _guard: BinGuard<'a>,
}

#[cfg(windows)]
static BIN: Mutex<Option<std::path::PathBuf>> = Mutex::new(None);

#[cfg(windows)]
fn shell(path: &Text) -> std::io::Result<()> {
    let to = crate::events::lock(&BIN).clone().expect("a bin");
    let from = std::path::PathBuf::from(path.to_os().unwrap());
    fs::rename(&from, to.join(from.file_name().unwrap()))
}

impl<'a> Bin<'a> {
    /// (on Windows the engine knows a bin by its name)
    pub const PLACE: &'static str = if cfg!(windows) { "home/$Recycle.Bin" } else { "home/Trash/files" };

    #[cfg(unix)]
    pub fn new(t: &'a TempTree) -> Bin<'a> {
        Bin { t, _home: HomeTrash::at(t, "home/Trash") }
    }

    #[cfg(windows)]
    pub fn new(t: &'a TempTree) -> Bin<'a> {
        use crate::sys::windows::BinRules;
        use crate::trash::platform::{Volume, TEST_SHELL, TEST_VOLUME};
        let guard = BinGuard::new(t);
        t.dir(Bin::PLACE);
        *crate::events::lock(&BIN) = Some(t.native(Bin::PLACE));
        *crate::events::lock(&TEST_SHELL) = Some(shell);
        *crate::events::lock(&TEST_VOLUME) = Some(|v| Volume { drive_type: 3, rules: Some(BinRules { nuke: false, max_bytes: Some(1 << 30) }), total: v.total });
        Bin { t, _guard: guard }
    }

    pub fn has(&self) -> Vec<String> {
        tree(self.t, Bin::PLACE)
    }
}

/// What the plan does and what it leaves out, each as `<word>[ <side>] <path>`.
pub fn planned(engine: &Engine, plan: u64) -> [Vec<String>; 2] {
    let plan = engine.plan(plan).unwrap();
    [false, true].map(|out| {
        let rows = plan.rows(0, usize::MAX, out);
        rows.iter().map(|r| format!("{}{} {}", r.what, r.to.map(|s| [" left", " right"][s]).unwrap_or(""), r.path.to_string_lossy())).collect()
    })
}

pub fn plan(engine: &Engine, id: u64, rule: Rule) -> PlanInfo {
    engine.sync_plan(id, rule, None).unwrap()
}

/// Runs a plan that must end as `done`.
pub fn run(engine: &Engine, plan: u64, options: Options) -> Summary {
    let s = end(engine, engine.sync_run(plan, options).unwrap());
    assert_eq!(s.state, State::Done, "{:?} {:?}", s.error, log(engine, s.id));
    s
}

pub fn skipping() -> Options {
    Options { errors: OnError::Skip, ..Options::default() }
}

fn void_of<T>(result: Result<T>) -> bool {
    matches!(result, Err(e) if e.code == Code::Other(PLAN_VOID))
}

fn is_equal(c: &Compared) -> bool {
    let info = c.info();
    info.counts[Is::Equal as usize] == info.counts.iter().sum::<u64>()
}

/// Two trees with something of every kind.
fn furnish(t: &TempTree) {
    for side in ["l", "r"] {
        file(t, &format!("{side}/same"), b"same", 0);
        file(t, &format!("{side}/both/same"), b"same", 0);
    }
    file(t, "l/both/new-l", b"new-l", 10);
    file(t, "r/both/new-l", b"old", 0);
    file(t, "l/both/new-r", b"old", 0);
    file(t, "r/both/new-r", b"new-r", 10);
    file(t, "l/both/differs", b"12", 0);
    file(t, "r/both/differs", b"1234", 0);
    file(t, "l/own-l/deep/f", b"f-l", 5);
    t.dir("l/own-l/empty");
    file(t, "r/own-r/deep/f", b"f-r", 5);
    file(t, "r/own-r/g", b"g-r", 5);
    file(t, "r/only", b"only", 0);
    file(t, "l/kind", b"a file", 0);
    file(t, "r/kind/in/f", b"in a folder", 0);
}

/// A mirror either way, and then a second compare that finds no difference.
#[test]
fn a_mirror_makes_the_sides_alike() {
    for (rule, from, to) in [(RIGHT, "l", "r"), (LEFT, "r", "l")] {
        for content in [Content::None, Content::Bytes] {
            let t = TempTree::new("sync-mirror");
            furnish(&t);
            let bin = Bin::new(&t);
            let engine = Engine::new();
            let rules = Rules { content, ..Rules::default() };
            let (id, c) = compared(&engine, &t, rules.clone());
            let was = tree(&t, from);
            let info = plan(&engine, id, rule);
            let [steps, left_out] = planned(&engine, info.id);
            assert_eq!(left_out, Vec::<String>::new());
            let want: &[&str] = if to == "r" {
                &["replace right both/differs", "replace right both/new-l", "replace right both/new-r", "delete right kind", "copy right kind", "folder right own-l", "folder right own-l/deep", "copy right own-l/deep/f", "folder right own-l/empty", "delete right own-r", "delete right only"]
            } else {
                &["replace left both/differs", "replace left both/new-l", "replace left both/new-r", "delete left kind", "folder left kind", "folder left kind/in", "copy left kind/in/f", "delete left own-l", "folder left own-r", "folder left own-r/deep", "copy left own-r/deep/f", "copy left own-r/g", "copy left only"]
            };
            let mut sorted = steps.clone();
            sorted.sort_by_key(|s| want.iter().position(|w| w == s));
            assert_eq!(sorted, want);
            assert_eq!((info.good, info.compare, info.rule, info.steps), (true, id, rule, want.len() as u64));
            let count = |word: &str| want.iter().filter(|w| w.starts_with(word)).count() as u64;
            assert_eq!([info.folders, info.copies, info.replaces, info.deletes], [count("folder"), count("copy"), count("replace"), count("delete")]);
            if to == "r" {
                assert_eq!((info.copy_bytes, info.delete_files, info.delete_bytes), (2 + 5 + 3 + 6 + 3, 4, 11 + 6 + 4));
            }
            // nothing is done before the plan is run
            assert_eq!((tree(&t, from), bin.has()), (was.clone(), vec![]));
            let s = run(&engine, info.id, Options::default());
            assert_eq!((s.kind.as_str(), s.counters.errors, s.counters.skipped, s.log_lines), ("sync", 0, 0, 0));
            assert_eq!((s.counters.files_done, s.counters.files_total), (info.steps, Some(info.steps)));
            assert_eq!((s.counters.bytes_done, s.counters.bytes_total), (info.copy_bytes, Some(info.copy_bytes)));
            assert_eq!((tree(&t, from), tree(&t, to)), (was.clone(), was));
            assert_eq!(t.read(&format!("{to}/both/new-l")), t.read(&format!("{from}/both/new-l")));
            let gone: &[&str] = if to == "r" {
                &["kind/", "kind/in/", "kind/in/f", "only", "own-r/", "own-r/deep/", "own-r/deep/f", "own-r/g"]
            } else {
                &["kind", "own-l/", "own-l/deep/", "own-l/deep/f", "own-l/empty/"]
            };
            assert_eq!(bin.has(), gone);
            // the result knows it, and so does a new compare
            assert!(is_equal(&c) && !c.is_stale(), "{:?}", told(&c));
            assert_eq!(plan(&engine, id, rule).steps, 0);
            let (_, again) = compared(&engine, &t, rules);
            assert!(is_equal(&again), "{:?}", told(&again));
            assert_eq!(told(&c), told(&again));
        }
    }
}

#[test]
fn an_update_deletes_nothing_and_replaces_nothing_newer() {
    let sorted = |engine: &Engine, id| {
        planned(engine, id).map(|mut rows| {
            rows.sort();
            rows
        })
    };
    let run_with = |rule: Rule, steps: &[&str], left_out: &[&str]| {
        let t = TempTree::new("sync-update");
        furnish(&t);
        let _bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, rule);
        assert_eq!(sorted(&engine, info.id), [steps.to_vec(), left_out.to_vec()], "{rule:?}");
        assert_eq!(info.deletes, 0);
        let before = [tree(&t, "l"), tree(&t, "r")];
        run(&engine, info.id, Options::default());
        for (side, was) in ["l", "r"].iter().zip(before) {
            let now = tree(&t, side);
            assert!(was.iter().all(|name| now.contains(name)));
        }
        let (_, again) = compared(&engine, &t, Rules::default());
        let open: Vec<String> = told(&again).into_iter().filter(|r| !r.ends_with(" equal")).collect();
        (open, t.read("l/both/new-r"), t.read("r/both/new-l"))
    };
    let to_right = ["copy right own-l/deep/f", "folder right own-l", "folder right own-l/deep", "folder right own-l/empty", "replace right both/new-l"];
    let to_left = ["copy left only", "copy left own-r/deep/f", "copy left own-r/g", "folder left own-r", "folder left own-r/deep", "replace left both/new-r"];
    // (`kind/in` stands under a row that is not decided)
    let undecided = ["undecided both/differs", "undecided kind"];
    let mut both: Vec<&str> = to_right.iter().chain(&to_left).copied().collect();
    both.sort();
    let (open, _, new_l) = run_with(Rule::Update(1), &to_right, &undecided);
    assert_eq!(new_l, b"new-l");
    assert!(open.contains(&"only right-only".to_string()) && open.contains(&"both/new-r right-newer".to_string()));
    let (open, new_r, _) = run_with(Rule::Update(0), &to_left, &undecided);
    assert_eq!(new_r, b"new-r");
    assert!(open.contains(&"own-l left-only".to_string()) && open.contains(&"both/new-l left-newer".to_string()));
    let (open, ..) = run_with(Rule::Both, &both, &undecided);
    assert_eq!(open, ["both different", "both/differs different", "kind different:type", "kind/in right-only", "kind/in/f right-only"]);
}

/// What the panels offer for a row or for some: the rules with a set.
#[test]
fn a_plan_for_some_rows() {
    let t = TempTree::new("sync-rows");
    furnish(&t);
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let rows = |paths: &[&str]| paths.iter().map(|p| row(&c, p)).collect::<Vec<u32>>();
    let of = |rule: Rule, paths: &[&str]| {
        let info = engine.sync_plan(id, rule, Some(&rows(paths))).unwrap();
        (info.id, planned(&engine, info.id))
    };
    // the older file over the newer one, as the user says; a row that is
    // the same is no step, one the source does not have is none either
    assert_eq!(of(Rule::Copy(1), &["both/new-r", "same", "only"]).1, [vec!["replace right both/new-r".to_string()], vec![]]);
    // the folders on the way to a row
    assert_eq!(of(Rule::Copy(1), &["own-l/deep/f"]).1[0], ["folder right own-l", "folder right own-l/deep", "copy right own-l/deep/f"]);
    // a folder of both sides stands for what is in it, but goes as a whole
    assert_eq!(of(Rule::Copy(0), &["both"]).1[0], ["replace left both/differs", "replace left both/new-l", "replace left both/new-r"]);
    assert_eq!(of(Rule::Delete([true, true]), &["both", "both/same"]).1[0], ["delete left both", "delete right both"]);
    assert_eq!(of(Rule::Delete([true, false]), &["only", "same"]).1[0], ["delete left same"]);
    assert_eq!(engine.sync_plan(id, Rule::Delete([true, false]), None).unwrap_err().code, Code::InvalidArgument);
    assert_eq!(engine.sync_plan(id, RIGHT, Some(&[9999])).unwrap_err().code, Code::NotFound);
    for (word, rule) in Rule::ALL {
        assert_eq!((Rule::parse(word).unwrap(), rule.as_str()), (rule, word));
    }
    assert!(Rule::parse("copy").is_err());
    let (id, _) = of(Rule::Delete([false, true]), &["both/differs", "own-r/deep"]);
    run(&engine, id, Options::default());
    assert_eq!(bin.has(), ["deep/", "deep/f", "differs"]);
    let all = told(&c);
    assert!(all.contains(&"both/differs left-only".into()) && all.contains(&"own-r right-only".into()) && !all.iter().any(|r| r.contains("own-r/deep")), "{all:?}");
}

/// A row that was taken out is in no plan, and the folder it is in stays.
#[test]
fn what_was_taken_out_is_in_no_plan() {
    let t = TempTree::new("sync-exclude");
    furnish(&t);
    let _bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let old = plan(&engine, id, RIGHT);
    c.exclude(&["own-r/g", "both", "kind", "own-l"].map(|p| row(&c, p)), true).unwrap();
    // the plan was made of another result
    assert!(!engine.plan(old.id).unwrap().is_good() && !engine.plan(old.id).unwrap().info().good);
    assert!(void_of(engine.sync_run(old.id, Options::default())));
    let info = plan(&engine, id, RIGHT);
    let [mut steps, left_out] = planned(&engine, info.id);
    steps.sort();
    assert_eq!((steps, left_out), (vec!["delete right only".into(), "delete right own-r/deep".into()], vec!["partial own-r".to_string()]));
    run(&engine, info.id, Options::default());
    assert_eq!(tree(&t, "r/own-r"), ["g"]);
    assert_eq!(t.read("r/both/new-l"), b"old");
    // asked for by its number, it is not in it either
    let info = engine.sync_plan(id, Rule::Copy(1), Some(&[row(&c, "own-l")])).unwrap();
    assert_eq!(info.steps, 0);
}

/// Something in a folder that the masks or the filter left out: the folder is
/// not deleted with it.
#[test]
fn what_is_no_row_is_not_deleted() {
    let t = TempTree::new("sync-hidden");
    t.dir("l");
    file(&t, "r/a/keep.bak", b"b", 0);
    file(&t, "r/a/go.txt", b"t", 0);
    file(&t, "r/a/sub/go.txt", b"t", 0);
    file(&t, "r/b/skip/x.txt", b"t", 0);
    file(&t, "r/top.bak", b"t", 0);
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, _) = compared(&engine, &t, Rules { exclude: mask("*.bak"), ignore: mask("skip"), ..Rules::default() });
    let info = plan(&engine, id, RIGHT);
    assert_eq!(planned(&engine, info.id), [vec!["delete right a/sub".to_string(), "delete right a/go.txt".into()], vec!["partial a".to_string(), "partial b".into()]]);
    run(&engine, info.id, Options::default());
    assert_eq!(tree(&t, "r"), ["a/", "a/keep.bak", "b/", "b/skip/", "b/skip/x.txt", "top.bak"]);
    assert_eq!(bin.has(), ["go.txt", "sub/", "sub/go.txt"]);
    // folders that were not entered
    let (id, _) = compared(&engine, &t, Rules { recursive: false, ..Rules::default() });
    let info = plan(&engine, id, RIGHT);
    assert_eq!(planned(&engine, info.id), [vec!["delete right top.bak".to_string()], vec!["not-entered a".to_string(), "not-entered b".into()]]);
    let info = plan(&engine, id, LEFT);
    assert_eq!(planned(&engine, info.id), [vec!["copy left top.bak".to_string()], vec!["not-entered a".to_string(), "not-entered b".into()]]);
}

/// Another program changes a file after the compare: before the run, and in
/// the middle of it. What the compare did not see is not written over and
/// does not go.
#[test]
fn what_changed_since_the_compare_stays() {
    for late in [false, true] {
        let t = Arc::new(TempTree::new("sync-changed"));
        file(&t, "l/a/replaced", b"new", 10);
        file(&t, "r/a/replaced", b"old", 0);
        file(&t, "l/a/source", b"new", 0);
        file(&t, "l/a/taken", b"new", 0);
        file(&t, "r/a/goes", b"old", 0);
        file(&t, "r/dir/f", b"old", 0);
        file(&t, "r/gone/f", b"old", 0);
        file(&t, "r/part/f", b"old", 0);
        file(&t, "l/z", b"new", 0);
        let bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, c) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        assert_eq!(info.steps, 8);
        let (tree_of, did) = (t.clone(), AtomicBool::new(false));
        let change = move || {
            if did.swap(true, Ordering::SeqCst) {
                return;
            }
            // (of the same size, with the same time: the change time tells)
            file(&tree_of, "r/a/replaced", b"OLD", 0);
            file(&tree_of, "l/a/source", b"newer", 0);
            file(&tree_of, "r/a/taken", b"theirs", 0);
            file(&tree_of, "r/a/goes", b"changed", 0);
            file(&tree_of, "r/dir/new", b"theirs", 0);
            fs::remove_file(tree_of.native("r/gone/f")).unwrap();
            file(&tree_of, "r/part/f", b"changed", 0);
        };
        if !late {
            change();
        }
        let job = engine
            .sync_with(info.id, skipping(), |spec| {
                spec.seam = Some(Arc::new(move |_, point, _| {
                    if point == "step" {
                        change();
                    }
                }))
            })
            .unwrap();
        let s = end(&engine, job);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 7, 1), "{:?}", engine.jobs.log(job, 0, 99));
        let mut codes = log(&engine, job);
        codes.sort();
        assert_eq!(codes, [vec![CHANGED; 6], vec!["exists"]].concat());
        assert_eq!(bin.has(), Vec::<String>::new());
        assert_eq!([t.read("r/a/replaced"), t.read("r/a/taken"), t.read("r/a/goes"), t.read("r/z")], [&b"OLD"[..], b"theirs", b"changed", b"new"]);
        assert_eq!(tree(&t, "r"), ["a/", "a/goes", "a/replaced", "a/taken", "dir/", "dir/f", "dir/new", "gone/", "part/", "part/f", "z"]);
        // the rows are as they were, but for what was done
        assert!(told(&c).contains(&"z equal".into()) && told(&c).contains(&"a/goes right-only".into()));
    }
}

/// The file changes between the last look of the job and the moment the new
/// one takes the name: the writer asks once more (`replaces`).
#[test]
fn a_name_that_is_taken_while_the_copy_runs_stays() {
    for point in ["file", "commit"] {
        for errors in [OnError::Skip, OnError::Ask] {
            let t = Arc::new(TempTree::new("sync-taken"));
            file(&t, "l/f", b"new", 10);
            t.dir("r");
            let engine = Engine::new();
            let (id, c) = compared(&engine, &t, Rules::default());
            let info = plan(&engine, id, RIGHT);
            let tree_of = t.clone();
            // (the options of a caller do not get here with `exists`; one that
            // did would not count)
            let job = engine
                .sync_with(info.id, Options { errors, exists: Exists::Overwrite, ..Options::default() }, |spec| {
                    spec.seam = Some(Arc::new(move |_, what, _| {
                        if what == point {
                            file(&tree_of, "r/f", b"their", 5);
                        }
                    }))
                })
                .unwrap();
            if errors == OnError::Ask {
                let asked = asked(&engine, job);
                assert_eq!((asked.kind, &*asked.code), ("error", "exists"));
                assert!(engine.jobs.answer(job, asked.id, "skip", false, None).unwrap());
            }
            let s = end(&engine, job);
            assert_eq!((log(&engine, job), s.counters.files_done), (vec!["exists".to_string()], 0), "{point}");
            assert_eq!((t.read("r/f"), tree(&t, "r")), (b"their".to_vec(), vec!["f".to_string()]), "{point}");
            assert!(told(&c).contains(&"f left-only".into()));
        }
    }
}

#[test]
fn a_file_that_changes_while_its_copy_runs_stays() {
    for point in ["file", "commit"] {
        let t = Arc::new(TempTree::new("sync-late"));
        file(&t, "l/f", b"new", 10);
        file(&t, "r/f", b"old", 0);
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        let tree_of = t.clone();
        let job = engine
            .sync_with(info.id, skipping(), |spec| {
                spec.seam = Some(Arc::new(move |_, what, _| {
                    if what == point {
                        file(&tree_of, "r/f", b"their", 5);
                    }
                }))
            })
            .unwrap();
        end(&engine, job);
        assert_eq!((log(&engine, job), t.read("r/f"), tree(&t, "r")), (vec![CHANGED.to_string()], b"their".to_vec(), vec!["f".to_string()]), "{point}");
    }
}

/// A folder that was compared is another one by now, or a link: nothing is
/// done in it, with one line in the log for it and one for each step.
#[test]
fn a_folder_that_was_exchanged_is_not_entered() {
    let t = TempTree::new("sync-exchanged");
    file(&t, "l/a/f", b"new", 0);
    file(&t, "l/a/g", b"new", 0);
    file(&t, "l/b/f", b"new", 0);
    file(&t, "r/a/old", b"old", 0);
    file(&t, "r/b/old", b"old", 0);
    file(&t, "far/old", b"old", 0);
    folder_link(&t, "far", "link");
    let _bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, _) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, RIGHT);
    assert_eq!(info.steps, 5);
    fs::rename(t.native("r/a"), t.native("aside-a")).unwrap();
    fs::rename(t.native("link"), t.native("r/a")).unwrap();
    fs::rename(t.native("r/b"), t.native("aside-b")).unwrap();
    file(&t, "r/b/old", b"old", 0);
    let s = end(&engine, engine.sync_run(info.id, skipping()).unwrap());
    assert_eq!((s.counters.files_done, s.counters.errors, s.counters.skipped), (0, 2, 3), "{:?}", log(&engine, s.id));
    assert_eq!((tree(&t, "far"), tree(&t, "r/b"), tree(&t, "aside-a")), (vec!["old".to_string()], vec!["old".to_string()], vec!["old".to_string()]));
    // the whole side
    let (id, _) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, RIGHT);
    fs::rename(t.native("r"), t.native("aside")).unwrap();
    t.dir("r");
    let s = end(&engine, engine.sync_run(info.id, skipping()).unwrap());
    assert_eq!((s.state, s.error.unwrap().code), (State::Failed, Code::Other(PLAN_VOID)));
    assert!(tree(&t, "r").is_empty());
}

/// When a plan is no longer good: it was run, another one of its result was,
/// a job of this engine changed something in one of the places.
#[test]
fn a_plan_is_void_after_a_change() {
    let t = TempTree::new("sync-void");
    furnish(&t);
    file(&t, "by/f", b"f", 0);
    file(&t, "lr/f", b"f", 0);
    t.dir("home");
    let _bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    // (`lr` begins like `l`, and is another place)
    for quiet in ["by/f", "lr/f"] {
        done(&engine, spec(Kind::Copy, &t, &[quiet], Some("home"), opts(&[("exists", word("overwrite"))])));
        done(&engine, spec(Kind::Delete, &t, &[quiet], None, opts(&[("trash", Value::Bool(false))])));
    }
    done(&engine, spec(Kind::Copy, &t, &["l/same"], Some("home"), Options::default()));
    assert!(!c.is_stale());
    let [first, second] = [RIGHT, LEFT].map(|rule| plan(&engine, id, rule));
    run(&engine, first.id, Options::default());
    for used in [first.id, second.id] {
        assert!(void_of(engine.sync_run(used, Options::default())));
    }
    assert!(void_of(engine.sync_run(12345, Options::default())));
    let third = plan(&engine, id, LEFT);
    assert!(third.good && engine.sync_forget(third.id) && !engine.sync_forget(third.id));
    assert!(void_of(engine.sync_run(third.id, Options::default())));
    // a job in a side, above it, and a new folder in it
    let jobs: [&dyn Fn() -> Spec; 4] = [
        &|| spec(Kind::Copy, &t, &["home/f"], Some("r/both"), opts(&[("name", word("x"))])),
        &|| spec(Kind::Mkdir, &t, &["l/made"], None, Options::default()),
        &|| spec(Kind::Move, &t, &["l/made"], Some("home"), Options::default()),
        &|| spec(Kind::Delete, &t, &["r"], None, opts(&[("trash", Value::Bool(false))])),
    ];
    for job in jobs {
        let (id, c) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        done(&engine, job());
        assert!(c.is_stale() && c.info().stale && !engine.plan(info.id).unwrap().is_good());
        assert!(void_of(engine.sync_run(info.id, Options::default())) && void_of(engine.sync_plan(id, RIGHT, None)));
    }
}

/// Links are in no plan, and nothing is changed behind one that was
/// followed; what is read behind it is copied.
#[test]
fn a_plan_does_nothing_with_a_link() {
    let t = TempTree::new("sync-links");
    file(&t, "far-l/f", b"far-l", 0);
    file(&t, "far-r/g", b"far-r", 0);
    file(&t, "far-r/sub/h", b"far-r", 0);
    file(&t, "l/a/near", b"x", 0);
    file(&t, "r/own/f", b"x", 0);
    folder_link(&t, "far-l", "l/a/link");
    folder_link(&t, "far-r", "r/own/link");
    folder_link(&t, "far-l", "l/both");
    folder_link(&t, "far-r", "r/both");
    t.dir("r/a");
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, _) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, RIGHT);
    let [steps, mut left_out] = planned(&engine, info.id);
    // (Windows lists such a link as a folder, before the files)
    left_out.sort();
    assert_eq!(steps, ["copy right a/near", "delete right own/f"]);
    assert_eq!(left_out, ["link own/link", "not-compared a/link", "not-compared both", "partial own"]);
    run(&engine, info.id, Options::default());
    assert_eq!((tree(&t, "far-r"), bin.has()), (vec!["g".to_string(), "sub/".into(), "sub/h".into()], vec!["f".to_string()]));
    // followed
    file(&t, "r/own/f", b"x", 0);
    let (id, _) = compared(&engine, &t, Rules { links: Links::Follow, ..Rules::default() });
    let info = plan(&engine, id, RIGHT);
    let [steps, mut left_out] = planned(&engine, info.id);
    assert_eq!(steps, ["folder right a/link", "copy right a/link/f", "delete right own/f"]);
    left_out.sort();
    left_out.dedup();
    assert_eq!(left_out, ["link both/f", "link both/g", "link both/sub", "link own/link", "partial own"]);
    run(&engine, info.id, Options::default());
    assert_eq!(tree(&t, "far-r"), ["g", "sub/", "sub/h"]);
    assert_eq!(t.read("r/a/link/f"), b"far-l");
    assert!(!fs::symlink_metadata(t.native("r/a/link")).unwrap().file_type().is_symlink());
}

/// A cancel in the middle: what was done is known, and a new plan does the
/// rest.
#[test]
fn a_cancelled_sync_can_be_gone_on_with() {
    let t = TempTree::new("sync-cancel");
    furnish(&t);
    let _bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, RIGHT);
    let steps = AtomicUsize::new(0);
    let job = engine
        .sync_with(info.id, Options::default(), |spec| {
            spec.seam = Some(Arc::new(move |job, point, _| {
                if point == "step" && steps.fetch_add(1, Ordering::SeqCst) == 5 {
                    job.ctl.cancel();
                }
            }))
        })
        .unwrap();
    let s = end(&engine, job);
    assert_eq!(s.state, State::Cancelled);
    assert!(s.counters.files_done >= 4 && s.counters.files_done < info.steps);
    let rest = plan(&engine, id, RIGHT);
    assert_eq!(rest.steps, info.steps - s.counters.files_done);
    run(&engine, rest.id, Options::default());
    assert!(is_equal(&c));
    let (_, again) = compared(&engine, &t, Rules::default());
    assert!(is_equal(&again));
}

/// Without the trash, and where no trash can take the entries: the question
/// is the one of every delete.
#[test]
fn a_delete_without_a_trash() {
    let t = TempTree::new("sync-no-trash");
    t.dir("l");
    file(&t, "r/dir/a", b"a", 0);
    file(&t, "r/dir/b", b"b", 0);
    file(&t, "r/f", b"f", 0);
    let engine = Engine::new();
    #[cfg(windows)]
    let _guard = {
        use crate::trash::platform::{Volume, TEST_VOLUME};
        let guard = BinGuard::new(&t);
        *crate::events::lock(&TEST_VOLUME) = Some(|v| Volume { drive_type: 2, rules: None, total: v.total });
        guard
    };
    let (id, c) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, RIGHT);
    let job = engine.sync_run(info.id, Options::default()).unwrap();
    let q = asked(&engine, job);
    assert_eq!((q.kind, q.code.as_str()), ("trash", NO_TRASH));
    assert!(engine.jobs.answer(job, q.id, "skip", true, None).unwrap());
    let s = end(&engine, job);
    assert_eq!((s.counters.skipped, s.counters.files_done), (2, 0));
    assert_eq!(tree(&t, "r"), ["dir/", "dir/a", "dir/b", "f"]);
    let info = plan(&engine, id, RIGHT);
    run(&engine, info.id, Options { trash: false, ..Options::default() });
    assert!(tree(&t, "r").is_empty() && is_equal(&c));
}

/// `rights` is for the files that are replaced; a new file is a copy like any
/// other.
#[cfg(unix)]
#[test]
fn a_replaced_file_can_keep_its_rights() {
    use std::os::unix::fs::PermissionsExt;
    let mode = |t: &TempTree, rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o777;
    use crate::provider::Rights;
    for (rights, want) in [(Some(Rights::Keep), 0o640), (Some(Rights::OwnerOnly), 0o640), (None, 0o604)] {
        let t = TempTree::new("sync-rights");
        file(&t, "l/f", b"new", 10);
        file(&t, "l/own", b"new", 10);
        file(&t, "r/f", b"old", 0);
        for (rel, bits) in [("l/f", 0o604), ("l/own", 0o604), ("r/f", 0o640)] {
            fs::set_permissions(t.native(rel), fs::Permissions::from_mode(bits)).unwrap();
        }
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        run(&engine, info.id, Options { rights, ..Options::default() });
        // (a new file is a copy like any other, whatever the option says)
        assert_eq!((t.read("r/f"), mode(&t, "r/f"), mode(&t, "r/own")), (b"new".to_vec(), want, 0o604));
    }
}

/// An archive as a side: read, written to, and changed since the compare.
#[test]
fn an_archive_is_a_side() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("sync-zip");
    let zip = || zip_of(&[zm("top.txt", b"top"), zm("sub/in.txt", b"in"), zm("sub/more.txt", b"more")]);
    t.file("a.zip", &zip());
    file(&t, "r/top.txt", b"TOP!", 0);
    file(&t, "r/own/f", b"x", 0);
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let rules = Rules { time: false, content: Content::Bytes, ..Rules::default() };
    let both = || Spec::new(Kind::Compare, vec![inside(&t, "a.zip", ""), loc(&t, "r")], None, Options::default());
    // out of it
    let (id, c) = compared_with(&engine, both(), nothing_away(), rules.clone());
    run(&engine, plan(&engine, id, RIGHT).id, Options::default());
    assert_eq!((tree(&t, "r"), t.read("r/top.txt")), (vec!["sub/".to_string(), "sub/in.txt".into(), "sub/more.txt".into(), "top.txt".into()], b"top".to_vec()));
    assert_eq!(bin.has(), ["own/", "own/f"]);
    assert!(is_equal(&c));
    // into it: new, replaced and deleted members
    file(&t, "r/top.txt", b"changed", 0);
    file(&t, "r/new/f", b"new", 0);
    fs::remove_file(t.native("r/sub/more.txt")).unwrap();
    let (id, c) = compared_with(&engine, both(), nothing_away(), rules.clone());
    let info = plan(&engine, id, LEFT);
    assert_eq!((info.replaces, info.folders, info.copies, info.deletes, info.left_out), (1, 1, 1, 1, 0));
    run(&engine, info.id, Options { trash: false, ..Options::default() });
    assert!(is_equal(&c), "{:?}", told(&c));
    let (id, again) = compared_with(&engine, both(), nothing_away(), rules.clone());
    assert!(is_equal(&again), "{:?}", told(&again));
    // the file of the archive is another one since the compare
    file(&t, "r/top.txt", b"once more", 0);
    let (id2, _) = compared_with(&engine, both(), nothing_away(), rules);
    let info = plan(&engine, id2, LEFT);
    t.file("a.zip", &zip());
    let s = end(&engine, engine.sync_run(info.id, skipping()).unwrap());
    assert_eq!((s.state, s.error.unwrap().code), (State::Failed, Code::Other(PLAN_VOID)));
    assert_eq!(t.read("a.zip"), zip());
    // a sync marks the other results of its places
    assert!(engine.compared(id).unwrap().is_stale());
}

/// Two names of a side that a folder of the other could not tell apart are
/// not copied there.
#[test]
fn two_names_that_would_be_one_are_not_copied() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("sync-case");
    t.file("a.zip", &zip_of(&[zm("Up.txt", b"1"), zm("up.txt", b"2"), zm("Dir/a", b"3"), zm("dir/b", b"4"), zm("one", b"5")]));
    t.dir("r");
    let engine = Engine::new();
    let job = Spec::new(Kind::Compare, vec![inside(&t, "a.zip", ""), loc(&t, "r")], None, Options::default());
    let (id, _) = compared_with(&engine, job, nothing_away(), Rules::default());
    let info = plan(&engine, id, RIGHT);
    let left_out = planned(&engine, info.id)[1].clone();
    if cfg!(windows) {
        assert_eq!(left_out, ["case Dir", "case dir", "case Up.txt", "case up.txt"]);
        // one entry in it does not make the folder either
        let c = engine.compared(id).unwrap();
        let info = engine.sync_plan(id, Rule::Copy(1), Some(&[row(&c, "Dir/a")])).unwrap();
        assert_eq!(planned(&engine, info.id), [vec![], vec!["partial Dir/a".to_string()]]);
        run(&engine, engine.sync_plan(id, RIGHT, None).unwrap().id, Options::default());
        assert_eq!(tree(&t, "r"), ["one"]);
    } else if cfg!(target_os = "linux") {
        assert_eq!(left_out, Vec::<String>::new());
        run(&engine, info.id, Options::default());
        assert_eq!(tree(&t, "r").len(), 7);
    }
}

/// One side in the other: a compare, and no plan.
#[test]
fn a_side_in_the_other_has_no_plan() {
    let t = TempTree::new("sync-overlap");
    file(&t, "l/in/f", b"f", 0);
    folder_link(&t, "l", "to-l");
    let engine = Engine::new();
    for right in ["l/in", "l", "to-l/in", "to-l"] {
        let job = spec(Kind::Compare, &t, &["l", right], None, Options::default());
        let (id, c) = compared_with(&engine, job, nothing_away(), Rules::default());
        assert!(c.info().overlap, "{right}");
        assert_eq!(engine.sync_plan(id, RIGHT, None).unwrap_err().code.as_str(), INTO_ITSELF);
    }
    let (_, c) = compared_with(&engine, spec(Kind::Compare, &t, &["l", "to-l/in"], None, Options::default()), nothing_away(), Rules::default());
    assert!(c.info().overlap);
    let _ = sides(&t);
}

/// A mount that came into a folder since the compare keeps it where it is,
/// with a trash and without one.
#[cfg(unix)]
#[test]
fn a_folder_with_a_mount_in_it_does_not_go() {
    use crate::roots::lines::mounted;
    for trash in [true, false] {
        let t = TempTree::new("sync-mount");
        t.dir("l");
        file(&t, "r/d/m/f", b"f", 0);
        file(&t, "r/z", b"z", 0);
        let bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        assert_eq!(info.steps, 2);
        let _line = mounted(&t.native("r/d/m"), "nfs4");
        let s = run(&engine, info.id, Options { trash, ..skipping() });
        assert_eq!((log(&engine, s.id), tree(&t, "r")), (vec![MOUNT_INSIDE.to_string()], vec!["d/".to_string(), "d/m/".into(), "d/m/f".into()]), "{trash}");
        assert_eq!(bin.has(), if trash { vec!["z".to_string()] } else { vec![] });
    }
}

//! What a sync must not lose: what another program does while it runs (between
//! a look and what comes after it, by the job's hook and by a second thread),
//! names a disk takes for one or keeps apart, and places that read from each
//! other.

use super::comparing::{compared, compared_with, file, mask, nothing_away, row, told};
use super::syncing::{plan, planned, run, skipping, Bin, LEFT, RIGHT};
use super::*;
use crate::compare::{Compared, Links, Rule, Rules, PLAN_VOID};

/// Rounds of the loops with a second thread.
const ROUNDS: usize = 300;

fn details(engine: &Engine, id: u64) -> Vec<String> {
    engine.jobs.log(id, 0, 1000).unwrap().into_iter().map(|l| l.detail.unwrap_or_default()).collect()
}

/// Runs the plan with a hook that gets the point, and how often it was there.
fn hooked(engine: &Engine, t: &Arc<TempTree>, plan: u64, options: Options, seam: impl Fn(&TempTree, &str, usize) + Send + Sync + 'static) -> u64 {
    let (tree_of, seen) = (t.clone(), Mutex::new(HashMap::<String, usize>::new()));
    let hook = move |_: &Job, point: &str, _: &Text| {
        let n = {
            let mut seen = crate::events::lock(&seen);
            let n = seen.entry(point.to_string()).or_default();
            *n += 1;
            *n
        };
        seam(&tree_of, point, n)
    };
    engine.sync_with(plan, options, |spec| spec.seam = Some(Arc::new(hook))).unwrap()
}

/// Compares, and runs the mirror to the right with a hook.
fn mirrored(engine: &Engine, t: &Arc<TempTree>, rules: Rules, options: Options, seam: impl Fn(&TempTree, &str, usize) + Send + Sync + 'static) -> (u64, Arc<Compared>) {
    let (id, c) = compared(engine, t, rules);
    (hooked(engine, t, plan(engine, id, RIGHT).id, options, seam), c)
}

/// The next question of the job after the one with the number `last`.
fn next_question(engine: &Engine, job: u64, last: u64) -> Question {
    let began = Instant::now();
    loop {
        let s = engine.jobs.get(job).unwrap();
        if let Some(q) = s.question.filter(|q| q.id != last) {
            return q;
        }
        assert!(!s.state.ended() && began.elapsed() < Duration::from_secs(60), "no second question");
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// The entry `from` gets the name `to`, whatever had it.
fn exchange(t: &TempTree, from: &str, to: &str) {
    let _ = fs::rename(t.native(to), t.native(&format!("{to}-was")));
    fs::rename(t.native(from), t.native(to)).unwrap();
}

/// The source of a copy is another entry between the last look and the open: a
/// file of the same size and time, a link to a file, a link to a folder.
/// Nothing is written, and no link is read through that the compare did not
/// follow, whatever its option says.
#[test]
fn a_source_that_is_exchanged_before_it_is_opened_is_not_copied() {
    for (kind, follow_links) in [("file", false), ("file", true), ("file link", false), ("file link", true), ("folder link", false), ("folder link", true)] {
        let t = Arc::new(TempTree::new("while-source"));
        file(&t, "l/f", b"compared", 0);
        file(&t, "far/f", b"secret!!", 0);
        t.dir("r");
        match kind {
            "file" => file(&t, "other", b"secret!!", 0),
            "file link" if super::review::file_link(&t, "far/f", "other") => {}
            "file link" => continue,
            _ => folder_link(&t, "far", "other"),
        }
        let engine = Engine::new();
        let links = if follow_links { Links::Follow } else { Links::Leave };
        let (job, c) = mirrored(&engine, &t, Rules { links, ..Rules::default() }, skipping(), |t, point, n| {
            if (point, n) == ("file", 1) {
                exchange(t, "other", "l/f");
            }
        });
        let s = end(&engine, job);
        assert_eq!((log(&engine, job), s.counters.errors, s.counters.files_done), (vec![CHANGED.to_string()], 1, 0), "{kind} {follow_links}");
        assert_eq!(tree(&t, "r"), Vec::<String>::new());
        assert!(told(&c).contains(&"f left-only".into()));
    }
    // and one that is written to while it is read
    let t = Arc::new(TempTree::new("while-read"));
    file(&t, "l/f", b"compared", 0);
    t.dir("r");
    let engine = Engine::new();
    let (job, _) = mirrored(&engine, &t, Rules::default(), skipping(), |t, point, n| {
        if (point, n) == ("chunk", 1) {
            file(t, "l/f", b"COMPARED", 7);
        }
    });
    end(&engine, job);
    assert_eq!((log(&engine, job), tree(&t, "r")), (vec![CHANGED.to_string()], vec![]));
}

/// After the plan was made and before it is run, a file that only one side has
/// becomes another one of the same size and time.
#[test]
fn a_file_of_one_side_is_the_one_of_the_plan() {
    for trash in [true, false] {
        let t = Arc::new(TempTree::new("while-exact"));
        for name in ["l/f", "r/d/f", "r/g"] {
            file(&t, name, b"compared", 0);
        }
        let _bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, _) = compared(&engine, &t, Rules::default());
        let info = plan(&engine, id, RIGHT);
        for name in ["l/f", "r/d/f", "r/g"] {
            file(&t, "new", b"another!", 0);
            fs::rename(t.native("new"), t.native(name)).unwrap();
        }
        let job = engine.sync_run(info.id, Options { trash, ..skipping() }).unwrap();
        assert_eq!((end(&engine, job).counters.files_done, log(&engine, job)), (0, vec![CHANGED.to_string(); 3]));
        assert_eq!((tree(&t, "r"), t.read("r/g")), (vec!["d/".to_string(), "d/f".into(), "g".into()], b"another!".to_vec()));
    }
}

/// After "retry" the source is asked again: it was good at the first try, which
/// failed for another reason, and is another file at the second.
#[test]
fn every_try_of_a_copy_looks_at_its_source() {
    let t = Arc::new(TempTree::new("while-retry"));
    file(&t, "l/f", b"compared", 0);
    file(&t, "other", b"secret!!", 0);
    t.dir("r");
    let engine = Engine::new();
    let (job, _) = mirrored(&engine, &t, Rules::default(), Options::default(), |t, point, n| match (point, n) {
        ("commit", 1) => file(t, "r/f", b"in the way", 0),
        ("file", 2) => exchange(t, "other", "l/f"),
        _ => {}
    });
    let first = asked(&engine, job);
    assert_eq!((first.kind, &*first.code), ("error", "exists"));
    fs::remove_file(t.native("r/f")).unwrap();
    assert!(engine.jobs.answer(job, first.id, "retry", false, None).unwrap());
    let second = next_question(&engine, job, first.id);
    assert_eq!((second.kind, &*second.code), ("error", CHANGED));
    assert!(engine.jobs.answer(job, second.id, "skip", false, None).unwrap());
    end(&engine, job);
    assert_eq!(tree(&t, "r"), Vec::<String>::new());
}

/// Something comes into a folder that goes, or takes the name of what goes,
/// after the last look. For good, only what was seen goes, and the log has what
/// did. To the trash, what came in is back, or the log says where it is.
#[test]
fn a_delete_takes_nothing_that_was_not_seen() {
    let furnish = |t: &TempTree| {
        t.dir("l");
        file(t, "r/d/a", b"seen", 0);
        file(t, "r/d/sub/b", b"seen", 0);
    };
    let for_good = || Options { trash: false, ..skipping() };
    let engine = Engine::new();
    // a file into the folder, when everything in it is gone
    let t = Arc::new(TempTree::new("while-delete"));
    furnish(&t);
    let (job, _) = mirrored(&engine, &t, Rules::default(), for_good(), |t, point, n| {
        if (point, n) == ("leave", 2) {
            file(t, "r/d/new", b"new!", 0);
        }
    });
    end(&engine, job);
    assert_eq!((log(&engine, job), tree(&t, "r")), (vec![CHANGED.to_string(); 2], vec!["d/".to_string(), "d/new".into()]));
    let gone = &details(&engine, job)[1];
    assert!(gone.starts_with("deleted before that: 3\n") && ["a", "b", "sub"].iter().all(|n| gone.lines().any(|l| l.ends_with(n))), "{gone}");
    // a file into a folder before it is entered: nothing in there goes
    let t = Arc::new(TempTree::new("while-enter"));
    furnish(&t);
    let (job, _) = mirrored(&engine, &t, Rules::default(), for_good(), |t, point, n| {
        if (point, n) == ("enter", 1) {
            file(t, "r/d/new", b"new!", 0);
        }
    });
    end(&engine, job);
    assert_eq!((log(&engine, job), tree(&t, "r").len()), (vec![CHANGED.to_string()], 5));
    // another file of the same size and time takes the name
    let t = Arc::new(TempTree::new("while-exchange"));
    furnish(&t);
    let (job, _) = mirrored(&engine, &t, Rules::default(), for_good(), |t, point, n| {
        if (point, n) == ("delete", 1) {
            for name in ["r/d/a", "r/d/sub/b"] {
                file(t, "new", b"new!", 0);
                fs::rename(t.native("new"), t.native(name)).unwrap();
            }
        }
    });
    end(&engine, job);
    assert_eq!((log(&engine, job), t.read("r/d/a"), t.read("r/d/sub/b")), (vec![CHANGED.to_string()], b"new!".to_vec(), b"new!".to_vec()));
    // to the trash, right before the move
    let t = Arc::new(TempTree::new("while-trash"));
    furnish(&t);
    let bin = Bin::new(&t);
    let (job, c) = mirrored(&engine, &t, Rules::default(), skipping(), |t, point, n| {
        if (point, n) == ("seen", 1) {
            file(t, "r/d/sub/new", b"new!", 0);
        }
    });
    let s = end(&engine, job);
    assert_eq!((log(&engine, job), s.counters.errors), (vec![CHANGED.to_string()], 1));
    if cfg!(windows) {
        assert_eq!((bin.has().len(), tree(&t, "r")), (5, vec![]));
        assert!(details(&engine, job)[0].contains("$Recycle.Bin\\d"), "{:?}", details(&engine, job));
    } else {
        assert_eq!((bin.has(), tree(&t, "r").len()), (vec![], 5));
        assert_eq!(tree(&t, "home/Trash/info"), Vec::<String>::new());
        assert!(told(&c).contains(&"d right-only".into()));
    }
}

/// No race: a file cannot be deleted, its program writes to it, and the user
/// says "retry". The new content stays.
#[test]
fn a_retry_looks_again_before_it_deletes() {
    let t = Arc::new(TempTree::new("while-busy"));
    t.dir("l");
    file(&t, "r/d/f", b"seen", 0);
    let engine = Engine::new();
    #[cfg(windows)]
    let busy = {
        use std::os::windows::fs::OpenOptionsExt;
        // (others may read and write, and not delete)
        Mutex::new(Some(fs::OpenOptions::new().read(true).share_mode(3).open(t.native("r/d/f")).unwrap()))
    };
    #[cfg(unix)]
    let rights = |mode| {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(t.native("r/d"), fs::Permissions::from_mode(mode)).unwrap();
    };
    #[cfg(unix)]
    rights(0o500);
    let (job, _) = mirrored(&engine, &t, Rules::default(), Options { trash: false, ..Options::default() }, |_, _, _| {});
    let first = asked(&engine, job);
    assert_eq!((first.kind, &*first.code), ("error", if cfg!(windows) { "busy" } else { "permission" }));
    file(&t, "r/d/f", b"SAVED", 0);
    #[cfg(windows)]
    drop(crate::events::lock(&busy).take());
    #[cfg(unix)]
    rights(0o700);
    assert!(engine.jobs.answer(job, first.id, "retry", false, None).unwrap());
    let second = next_question(&engine, job, first.id);
    assert_eq!(&*second.code, CHANGED);
    assert!(engine.jobs.answer(job, second.id, "skip", false, None).unwrap());
    end(&engine, job);
    assert_eq!(t.read("r/d/f"), b"SAVED");
}

/// A second thread that waits for `go`, then for `spins`, and does `act`. What
/// comes back is whether that worked.
fn beside_it(go: Arc<AtomicBool>, spins: usize, act: impl FnOnce() -> bool + Send + 'static) -> std::thread::JoinHandle<bool> {
    std::thread::spawn(move || {
        while !go.load(Ordering::Acquire) {
            std::thread::yield_now();
        }
        for _ in 0..spins {
            std::hint::spin_loop();
        }
        act()
    })
}

/// The loop of the copies: in each round the source gets another content, or
/// becomes a link, somewhere in the step. What is copied is what was compared.
#[test]
fn a_loop_of_exchanged_sources() {
    let (mut copied, mut refused, mut done) = (0, 0, 0);
    let t = Arc::new(TempTree::new("while-loop-copy"));
    file(&t, "far/f", b"secret!!", 0);
    t.dir("r");
    let engine = Engine::new();
    for n in 0..ROUNDS {
        for side in ["l", "r"] {
            for name in tree(&t, side) {
                fs::remove_file(t.native(&format!("{side}/{name}"))).unwrap();
            }
        }
        file(&t, "l/f", b"compared", 0);
        if n % 2 == 0 || !super::review::file_link(&t, "far/f", "new") {
            file(&t, "new", b"secret!!", 0);
        }
        let go = Arc::new(AtomicBool::new(false));
        let tree_of = t.clone();
        let other = beside_it(go.clone(), (n * 997) % 40_000, move || fs::rename(tree_of.native("new"), tree_of.native("l/f")).is_ok());
        let links = if n % 4 < 2 { Links::Follow } else { Links::Leave };
        let (job, _) = mirrored(&engine, &t, Rules { links, ..Rules::default() }, skipping(), move |_, point, _| {
            if point == "step" {
                go.store(true, Ordering::Release);
            }
            // (each side waits in its turn, for the one to meet the other)
            if point == "step" || point == "file" {
                for _ in 0..(n * 613) % 30_000 {
                    std::hint::spin_loop();
                }
            }
        });
        end(&engine, job);
        done += usize::from(other.join().unwrap());
        let _ = fs::remove_file(t.native("new"));
        match &tree(&t, "r")[..] {
            [] => {
                refused += 1;
                assert_eq!(log(&engine, job).len(), 1, "round {n}");
            }
            [name] if name == "f" => {
                copied += 1;
                assert_eq!(t.read("r/f"), b"compared", "round {n}");
            }
            other => panic!("round {n}: {other:?}"),
        }
    }
    eprintln!("loop, copies: {ROUNDS} rounds, {done} exchanges, {copied} copied as compared, {refused} refused, 0 wrong");
}

/// The loop of the deletes: a file comes into the folder that goes, or another
/// one takes the name of a file that goes. It is still there, or in the trash.
/// When it was there before the look at what arrived in the trash began, the log
/// has a line. A rename that found the folder before the move and ends after that
/// look puts its file into the trash itself (`trash.rs`): the thread was stopped
/// inside the call, which a busy machine does now and then, and no line can tell
/// of it. Which of the two it was is told by the order of the two threads, not
/// by a clock: `is_done` is set when the rename is over, and read before the look.
#[test]
fn a_loop_of_deletes_and_new_files() {
    for (trash, into) in [(false, true), (false, false), (true, true), (true, false)] {
        let t = Arc::new(TempTree::new("while-loop-delete"));
        t.dir("l");
        let _bin = Bin::new(&t);
        let engine = Engine::new();
        let (mut done, mut there, mut went, mut late) = (0, 0, 0, 0);
        for n in 0..ROUNDS {
            for rel in ["r", Bin::PLACE] {
                let _ = fs::remove_dir_all(t.native(rel));
                t.dir(rel);
            }
            file(&t, "r/d/a", b"seen", 0);
            file(&t, "r/d/b", b"seen", 0);
            file(&t, "new", b"new!", 0);
            let go = Arc::new(AtomicBool::new(false));
            let (is_done, in_time) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
            let (sets, before) = (is_done.clone(), in_time.clone());
            let tree_of = t.clone();
            let name = if into { "r/d/new" } else { "r/d/b" };
            let other = beside_it(go.clone(), (n * 997) % 60_000, move || {
                let good = fs::rename(tree_of.native("new"), tree_of.native(name)).is_ok();
                sets.store(good, Ordering::Release);
                good
            });
            let (job, _) = mirrored(&engine, &t, Rules::default(), Options { trash, ..skipping() }, move |_, point, _| {
                if point == "step" {
                    go.store(true, Ordering::Release);
                }
                if point == "arrived" {
                    before.store(is_done.load(Ordering::Acquire), Ordering::Release);
                }
                // (each side waits in its turn, for the one to meet the other)
                if matches!(point, "step" | "seen" | "enter" | "delete" | "leave") {
                    for _ in 0..(n * 613) % 15_000 {
                        std::hint::spin_loop();
                    }
                }
            });
            end(&engine, job);
            if !other.join().unwrap() {
                continue;
            }
            done += 1;
            let is_new = |at: &str| tree(&t, at).iter().any(|name| !name.ends_with('/') && t.read(&format!("{at}/{name}")) == b"new!");
            if is_new("r") {
                there += 1;
            } else {
                assert!(trash && is_new(Bin::PLACE), "round {n}: a file nobody saw is gone; {:?}", details(&engine, job));
                let said = log(&engine, job);
                if said.is_empty() && !in_time.load(Ordering::Acquire) {
                    late += 1;
                } else {
                    went += 1;
                    assert_eq!(said, [CHANGED], "round {n}");
                }
            }
        }
        let what = if into { "a new file in the folder" } else { "a file exchanged" };
        eprintln!("loop, {what}, trash {trash}: {ROUNDS} rounds, {done} changes, {there} still in place, {went} in the trash with a line, {late} came there after the last look, 0 lost");
    }
}

/// An archive and the folder its file lies in, by its path, through a link to
/// the folder, and through a link to the file; and two places in one archive.
/// They are compared, and there is no plan.
#[test]
fn an_archive_in_the_other_side_has_no_plan() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("while-zip-in");
    let zip = zip_of(&[zm("one/f", b"f"), zm("two/f", b"f"), zm("in/b.zip", &zip_of(&[zm("f", b"f")]))]);
    t.dir("r/deep");
    t.file("r/deep/a.zip", &zip);
    t.file("out.zip", &zip);
    t.file("r/f", b"f");
    folder_link(&t, "r", "to-r");
    let nested = || Location::nested("zip", &inside(&t, "out.zip", "in/b.zip"), &Text::new());
    let mut wrong = vec![
        [inside(&t, "r/deep/a.zip", ""), loc(&t, "r")],
        [inside(&t, "r/deep/a.zip", "one"), loc(&t, "r/deep")],
        [inside(&t, "to-r/deep/a.zip", ""), loc(&t, "r")],
        [inside(&t, "r/deep/a.zip", ""), loc(&t, "to-r")],
        [inside(&t, "out.zip", ""), inside(&t, "out.zip", "one")],
        [inside(&t, "out.zip", "one"), inside(&t, "out.zip", "one")],
        [inside(&t, "r/deep/a.zip", "one"), inside(&t, "to-r/deep/a.zip", "")],
        [nested(), inside(&t, "out.zip", "")],
        [nested(), inside(&t, "out.zip", "in")],
    ];
    if super::review::file_link(&t, "r/deep/a.zip", "by-link.zip") {
        wrong.push([inside(&t, "by-link.zip", ""), loc(&t, "r")]);
    }
    fs::hard_link(t.native("out.zip"), t.native("r/deep/hard")).unwrap();
    wrong.push([inside(&t, "out.zip", ""), loc(&t, "r")]);
    let engine = Engine::new();
    let made = |places: &[Location]| compared_with(&engine, Spec::new(Kind::Compare, places.to_vec(), None, Options::default()), nothing_away(), Rules::default());
    for [a, b] in wrong {
        for places in [[a.clone(), b.clone()], [b, a]] {
            let (id, c) = made(&places);
            assert!(c.info().overlap && c.info().done, "{places:?}");
            for rule in [RIGHT, LEFT, Rule::Both] {
                assert_eq!(engine.sync_plan(id, rule, None).unwrap_err().code.as_str(), INTO_ITSELF, "{places:?}");
            }
        }
    }
    // places beside each other are none of these
    fs::remove_file(t.native("r/deep/hard")).unwrap();
    let fine = [
        [inside(&t, "out.zip", ""), loc(&t, "r")],
        [inside(&t, "out.zip", "one"), inside(&t, "out.zip", "two")],
        [inside(&t, "out.zip", ""), inside(&t, "r/deep/a.zip", "")],
        [nested(), inside(&t, "out.zip", "one")],
    ];
    for places in fine {
        let (id, c) = made(&places);
        assert!(!c.info().overlap && engine.sync_plan(id, RIGHT, None).is_ok(), "{places:?}");
    }
}

/// The archive comes into the other side after the plan was made, under the
/// path it had: the run does nothing.
#[test]
fn an_archive_that_came_into_the_other_side_stays() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("while-zip-late");
    t.dir("z");
    t.file("z/a.zip", &zip_of(&[zm("one", b"1")]));
    file(&t, "r/old", b"old", 0);
    folder_link(&t, "z", "to");
    let engine = Engine::new();
    let spec = Spec::new(Kind::Compare, vec![inside(&t, "to/a.zip", ""), loc(&t, "r")], None, Options::default());
    let (id, _) = compared_with(&engine, spec, nothing_away(), Rules::default());
    let info = plan(&engine, id, RIGHT);
    assert_eq!(info.steps, 2);
    #[cfg(unix)]
    fs::remove_file(t.native("to")).unwrap();
    #[cfg(windows)]
    fs::remove_dir(t.native("to")).unwrap();
    fs::rename(t.native("z"), t.native("r/z")).unwrap();
    folder_link(&t, "r/z", "to");
    let s = end(&engine, engine.sync_run(info.id, Options { trash: false, ..skipping() }).unwrap());
    assert_eq!((s.state, s.error.unwrap().code.as_str()), (State::Failed, INTO_ITSELF));
    assert_eq!(tree(&t, "r"), ["old", "z/", "z/a.zip"]);
}

/// Two places that have entries in common, folders or in an archive: each entry
/// is there once.
#[test]
fn an_entry_of_two_places_is_no_duplicate_of_itself() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("while-twins");
    file(&t, "d/f", b"only", 0);
    file(&t, "d/deep/g", b"twice", 0);
    file(&t, "d/deep/h", b"twice", 0);
    folder_link(&t, "d", "to-d");
    t.file("a.zip", &zip_of(&[zm("top", b"only"), zm("in/g", b"twice"), zm("in/h", b"twice")]));
    folder_link(&t, ".", "here");
    let engine = Engine::new();
    let (d, zip) = (|rel: &str| loc(&t, rel), |member: &str| inside(&t, "a.zip", member));
    let through = inside(&t, "here/a.zip", "in");
    for (places, files) in [
        ([d("d"), d("d")], 3),
        ([d("d"), d("d/deep")], 3),
        ([d("d/deep"), d("d")], 3),
        ([d("to-d/deep"), d("d")], 3),
        ([zip(""), zip("")], 3),
        ([zip(""), zip("in")], 3),
        ([zip("in"), zip("")], 3),
        ([zip(""), through], 3),
    ] {
        for proof_bytes in [true, false] {
            let spec = Spec::new(Kind::Duplicates, places.to_vec(), None, Options::default());
            let id = engine.duplicates_with(spec, vec![Allowed::none(); 2], Rules { proof_bytes, ..Rules::default() }).unwrap();
            assert_eq!(end(&engine, id).state, State::Done);
            let twins = engine.duplicates(id).unwrap();
            let rows = twins.rows(0, 99);
            assert_eq!((twins.info().files, rows.len(), rows[0].file, rows[1].file), (files, 2, 0, 1), "{places:?}: {rows:?}");
            assert!(rows.iter().all(|r| r.size == 5) && rows[0].location != rows[1].location);
        }
    }
}

/// A compare with an offset, and a sync of it: the same compare finds no
/// difference, and an edit of either side is the newer one.
#[test]
fn a_sync_goes_by_the_offset_of_its_compare() {
    for offset in [3600i64, -3600] {
        for keep_times in [true, false] {
            let t = TempTree::new("while-offset");
            let engine = Engine::new();
            let rules = || Rules { offset, ..Rules::default() };
            let shift = i128::from(offset);
            file(&t, "l/new-l", b"new-l", 0);
            file(&t, "l/sub/f", b"new-l", 0);
            file(&t, "r/new-r", b"new-r", 0);
            // (the left one is the newer one, by the offset alone)
            file(&t, "l/both", b"left", 100);
            file(&t, "r/both", b"righ", -shift);
            let (id, _) = compared(&engine, &t, rules());
            let info = plan(&engine, id, Rule::Both);
            run(&engine, info.id, Options { keep_times, ..Options::default() });
            assert_eq!(t.read("r/both"), b"left");
            if keep_times {
                let (_, c) = compared(&engine, &t, rules());
                assert!(told(&c).iter().all(|r| r.ends_with(" equal")), "{:?}", told(&c));
                assert_eq!(mtime_ns(&t, "l/new-r") - mtime_ns(&t, "r/new-r"), shift * 1_000_000_000);
            }
            // an edit on the left, ten minutes after what was written on the
            // right by the clock of the left
            let ns = mtime_ns(&t, "r/new-l") + (shift + 600) * 1_000_000_000;
            t.file("l/new-l", b"EDITED");
            set_mtime(&t, "l/new-l", ns);
            let (id, c) = compared(&engine, &t, rules());
            assert!(told(&c).contains(&"new-l left-newer".into()), "{offset} {keep_times}: {:?}", told(&c));
            let info = engine.sync_plan(id, Rule::Both, Some(&[row(&c, "new-l")])).unwrap();
            assert_eq!(planned(&engine, info.id)[0], ["replace right new-l"]);
            run(&engine, info.id, Options { keep_times, ..Options::default() });
            assert_eq!((t.read("l/new-l"), t.read("r/new-l")), (b"EDITED".to_vec(), b"EDITED".to_vec()));
        }
    }
}

/// Which names are one is the disk's to say, for each folder: the same test for
/// a disk that tells upper from lower case and for one that does not. (Run it
/// with the temporary folder on either.)
#[test]
fn the_disk_says_which_names_are_one() {
    let furnish = || {
        let t = TempTree::new("while-case");
        file(&t, "l/Readme.txt", b"new", 10);
        file(&t, "r/README.TXT", b"old", 0);
        file(&t, "l/Docs/f", b"left", 0);
        file(&t, "r/docs/g", b"right", 0);
        // (the Kelvin sign: no disk takes it for a k, and `str.lower` does)
        file(&t, "l/\u{212a}.txt", b"kelvin", 10);
        file(&t, "r/k.txt", b"ANOTHER FILE", 0);
        t
    };
    let t = furnish();
    let blind = fs::metadata(t.native("R/readme.txt")).is_ok();
    eprintln!("a disk that takes upper and lower case for one: {blind}");
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let all = told(&c);
    assert!(all.contains(&"k.txt right-only:case".into()) && all.contains(&"\u{212a}.txt left-only:case".into()), "{all:?}");
    let info = plan(&engine, id, RIGHT);
    let [mut steps, mut left_out] = planned(&engine, info.id);
    (steps.sort(), left_out.sort());
    if blind {
        assert!(all.contains(&"Readme.txt left-newer".into()) || all.contains(&"Readme.txt different".into()), "{all:?}");
        assert_eq!(steps, ["copy right Docs/f", "delete right Docs/g", "replace right Readme.txt = README.TXT"]);
        assert_eq!(left_out, ["case k.txt", "case \u{212a}.txt"]);
    } else {
        assert!(all.contains(&"README.TXT right-only:case".into()) && all.contains(&"Docs left-only:case".into()), "{all:?}");
        assert_eq!(steps, Vec::<String>::new());
        assert_eq!(left_out, ["case Docs", "case README.TXT", "case Readme.txt", "case docs", "case k.txt", "case \u{212a}.txt"]);
    }
    run(&engine, info.id, Options::default());
    assert_eq!(t.read("r/k.txt"), b"ANOTHER FILE");
    assert_eq!(t.read("r/README.TXT"), if blind { &b"new"[..] } else { b"old" });
    assert_eq!((tree(&t, "r"), bin.has()), if blind { (vec!["README.TXT".to_string(), "docs/".into(), "docs/f".into(), "k.txt".into()], vec!["g".to_string()]) } else { (vec!["README.TXT".to_string(), "docs/".into(), "docs/g".into(), "k.txt".into()], vec![]) });
    drop(bin);
    // without a delete the names that the disk keeps apart stand side by side
    let t = furnish();
    let (id, _) = compared(&engine, &t, Rules::default());
    let info = plan(&engine, id, Rule::Update(1));
    run(&engine, info.id, Options::default());
    assert_eq!((t.read("r/k.txt"), t.read("r/\u{212a}.txt")), (b"ANOTHER FILE".to_vec(), b"kelvin".to_vec()));
    assert_eq!(tree(&t, "r").len(), if blind { 6 } else { 8 });
}

/// A file against a folder, both ways: nothing goes when the other one cannot
/// come, and when what goes stays the new one does not come.
#[test]
fn nothing_goes_for_a_source_that_is_gone() {
    for trash in [true, false] {
        for change in ["gone", "exchanged", "none", "target"] {
            let t = Arc::new(TempTree::new("while-kind"));
            file(&t, "l/a", b"file", 0);
            file(&t, "r/a/in", b"in the folder", 0);
            file(&t, "l/b/in", b"in the folder", 0);
            file(&t, "r/b", b"file", 0);
            let bin = Bin::new(&t);
            let engine = Engine::new();
            let (job, c) = mirrored(&engine, &t, Rules::default(), Options { trash, ..skipping() }, move |t, point, n| match (change, point, n) {
                ("gone" | "exchanged", "step", 1) => {
                    fs::remove_file(t.native("l/a")).unwrap();
                    fs::rename(t.native("l/b"), t.native("aside")).unwrap();
                    if change == "exchanged" {
                        file(t, "l/a", b"FILE", 0);
                        file(t, "l/b/in", b"in the folder", 0);
                    }
                }
                ("target", "step", 1) => {
                    file(t, "r/a/new", b"new", 0);
                    file(t, "r/b", b"FILE", 1);
                }
                _ => {}
            });
            let s = end(&engine, job);
            let what = format!("{change} {trash}: {:?}", engine.jobs.log(job, 0, 99));
            if change == "none" {
                assert_eq!((tree(&t, "r"), t.read("r/a"), s.counters.errors), (vec!["a".to_string(), "b/".into(), "b/in".into()], b"file".to_vec(), 0), "{what}");
                assert_eq!(bin.has().len(), if trash { 3 } else { 0 });
                assert!(told(&c).iter().all(|r| r.ends_with(" equal")), "{:?}", told(&c));
                assert_eq!(s.counters.files_done, s.counters.files_total.unwrap(), "{what}");
            } else {
                let more: &[&str] = if change == "target" { &["a/", "a/in", "a/new", "b"] } else { &["a/", "a/in", "b"] };
                assert_eq!((tree(&t, "r"), bin.has(), s.counters.errors), (more.iter().map(|n| n.to_string()).collect::<Vec<_>>(), vec![], 2), "{what}");
                assert!(told(&c).contains(&"a different:type".into()), "{:?}", told(&c));
            }
        }
    }
}

/// A file against a folder with an archive as the side that is changed.
#[test]
fn a_file_for_a_folder_in_an_archive() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("while-kind-zip");
    t.file("a.zip", &zip_of(&[zm("x/in", b"1"), zm("y", b"2")]));
    file(&t, "l/x", b"file", 0);
    file(&t, "l/y/in", b"in", 0);
    let engine = Engine::new();
    let both = || Spec::new(Kind::Compare, vec![loc(&t, "l"), inside(&t, "a.zip", "")], None, Options::default());
    let (id, _) = compared_with(&engine, both(), nothing_away(), Rules::default());
    run(&engine, plan(&engine, id, RIGHT).id, Options { trash: false, ..Options::default() });
    let (_, c) = compared_with(&engine, both(), nothing_away(), Rules::default());
    assert_eq!(told(&c), ["x equal", "y equal", "y/in equal"]);
}

/// While a sync of a result is at work, no plan is made of it or run.
#[test]
fn no_plan_while_a_sync_runs() {
    let t = Arc::new(TempTree::new("while-plan"));
    for n in 0..3 {
        file(&t, &format!("l/{n}"), b"new", 0);
    }
    t.dir("r");
    let engine = Arc::new(Engine::new());
    let (id, _) = compared(&engine, &t, Rules::default());
    let (first, before) = (plan(&engine, id, RIGHT), plan(&engine, id, RIGHT));
    assert!(before.good);
    let (engine_of, seen) = (Arc::downgrade(&engine), Arc::new(Mutex::new(Vec::new())));
    let note = seen.clone();
    let job = hooked(&engine, &t, first.id, Options::default(), move |_, point, n| {
        if (point, n) == ("step", 2) {
            let engine = engine_of.upgrade().unwrap();
            let codes = [engine.sync_plan(id, RIGHT, None).map(|_| ()), engine.sync_run(before.id, Options::default()).map(|_| ())].map(|r| r.unwrap_err().code.as_str().to_string());
            crate::events::lock(&note).push((codes, engine.plan(before.id).unwrap().is_good()));
        }
    });
    assert_eq!(end(&engine, job).counters.files_done, 3);
    assert_eq!(*crate::events::lock(&seen), [([PLAN_VOID.to_string(), PLAN_VOID.into()], false)]);
    assert_eq!(plan(&engine, id, RIGHT).steps, 0);
}

/// What a mask or the filter leaves out is no row, also when the other side has
/// a folder of the name; and that folder is not copied to it.
#[test]
fn what_is_left_out_is_no_row_beside_a_folder() {
    let t = TempTree::new("while-hidden");
    file(&t, "l/x.tmp/in", b"left", 0);
    file(&t, "r/x.tmp", b"right", 0);
    file(&t, "l/big/in", b"left, and long enough", 0);
    file(&t, "r/big", b"r", 0);
    let bin = Bin::new(&t);
    let engine = Engine::new();
    let mut rules = Rules { exclude: mask("*.tmp"), ..Rules::default() };
    rules.filter.size_min = Some(10);
    let (id, c) = compared(&engine, &t, rules);
    assert_eq!(told(&c), ["big left-only:hidden", "big/in left-only", "x.tmp left-only:hidden"]);
    let info = plan(&engine, id, RIGHT);
    assert_eq!(planned(&engine, info.id), [vec![], vec!["hidden big".to_string(), "hidden x.tmp".into()]]);
    // a row in there does not make the folder either
    let one = engine.sync_plan(id, Rule::Copy(1), Some(&[row(&c, "big/in")])).unwrap();
    assert_eq!(one.steps, 0);
    run(&engine, info.id, Options::default());
    assert_eq!((tree(&t, "r"), bin.has()), (vec!["big".to_string(), "x.tmp".into()], vec![]));
}

/// A mount of this machine below a side, a folder or a file: one row, and in no
/// plan, with the folder it is in.
#[cfg(unix)]
#[test]
fn what_is_mounted_below_a_side_is_in_no_plan() {
    use crate::roots::lines::mounted;
    for mounts in [false, true] {
        let t = TempTree::new("while-mount");
        t.dir("l");
        for name in ["d/m/deep/f", "d/bound", "d/own"] {
            file(&t, &format!("r/{name}"), b"x", 0);
        }
        let _lines = ["r/d/m", "r/d/bound"].map(|rel| mounted(&t.native(rel), "ext4"));
        let _bin = Bin::new(&t);
        let engine = Engine::new();
        let (id, c) = compared(&engine, &t, Rules::default());
        assert_eq!(told(&c), ["d right-only", "d/bound not-compared:mount", "d/m not-compared:mount", "d/own right-only"]);
        for rule in [RIGHT, Rule::Delete([false, true])] {
            let info = engine.sync_plan(id, rule, Some(&[row(&c, "d")])).unwrap();
            let [steps, mut left_out] = planned(&engine, info.id);
            left_out.sort();
            assert_eq!((steps, left_out), (vec!["delete right d/own".to_string()], vec!["not-compared d/bound".to_string(), "not-compared d/m".into(), "partial d".into()]));
        }
        run(&engine, plan(&engine, id, RIGHT).id, Options { trash: false, mounts, ..Options::default() });
        assert_eq!(tree(&t, "r"), ["d/", "d/bound", "d/m/", "d/m/deep/", "d/m/deep/f"]);
    }
}

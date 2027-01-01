//! Tests of the compare (`compare.rs`, `compare/walk.rs`): trees in pairs, and
//! what becomes of each entry.

use super::*;
use crate::compare::{Compared, Content, Info, Links, Rules, Sort, State as Is, View, MAX_RESULTS};
use crate::local::mark_away;
use crate::mask::Mask;

/// A moment all files of these tests have, unless they say another.
pub const THEN: i128 = 1_600_000_000_000_000_000;
pub const SECOND: i128 = 1_000_000_000;

pub fn file(t: &TempTree, rel: &str, data: &[u8], seconds: i128) {
    if let Some((dir, _)) = rel.rsplit_once('/') {
        t.dir(dir);
    }
    t.file(rel, data);
    set_mtime(t, rel, THEN + seconds * SECOND);
}

pub fn mask(text: &str) -> Option<Mask> {
    Some(Mask::parse(&Text::from(text), false).unwrap())
}

pub fn sides(t: &TempTree) -> Spec {
    spec(Kind::Compare, t, &["l", "r"], None, Options::default())
}

pub fn nothing_away() -> [Allowed; 2] {
    [Allowed::none(), Allowed::none()]
}

/// Compares, and wants the job to be done.
pub fn compared_with(engine: &Engine, job: Spec, away: [Allowed; 2], rules: Rules) -> (u64, Arc<Compared>) {
    let id = engine.compare_with(job, away, rules).unwrap();
    let s = end(engine, id);
    assert_eq!(s.state, State::Done, "{:?}", s.error);
    (id, engine.compared(id).unwrap())
}

pub fn compared(engine: &Engine, t: &TempTree, rules: Rules) -> (u64, Arc<Compared>) {
    compared_with(engine, sides(t), nothing_away(), rules)
}

/// Every row: `<path> <state>`, and the reason after a colon.
pub fn told(c: &Compared) -> Vec<String> {
    c.view(View::default());
    c.fold(None, true, true).unwrap();
    c.poll();
    let mut out: Vec<String> = c
        .rows(0, usize::MAX)
        .iter()
        .map(|r| format!("{} {}{}", r.path.to_string_lossy(), r.state.as_str(), r.why.map(|w| format!(":{w}")).unwrap_or_default()))
        .collect();
    out.sort();
    out
}

/// The number of the row with this path.
pub fn row(c: &Compared, path: &str) -> u32 {
    c.view(View { flat: false, excluded: true, ..View::default() });
    c.fold(None, true, true).unwrap();
    c.poll();
    let rows = c.rows(0, usize::MAX);
    rows.iter().find(|r| r.path == Text::from(path)).unwrap_or_else(|| panic!("no row {path}: {rows:?}")).id
}

fn names(c: &Compared, view: View) -> Vec<String> {
    c.view(view);
    let (n, _) = c.poll();
    let rows = c.rows(0, usize::MAX);
    assert_eq!(rows.len(), n);
    rows.iter().map(|r| r.path.to_string_lossy()).collect()
}

fn count(info: &Info, state: Is) -> u64 {
    info.counts[state as usize]
}

#[test]
fn each_state_by_size_and_time() {
    let t = TempTree::new("cmp-states");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/same"), b"same", 0);
        file(&t, &format!("{side}/alike/deep/same"), b"same", 0);
        file(&t, &format!("{side}/sub/same"), b"same", 0);
        t.dir(&format!("{side}/empty"));
    }
    file(&t, "l/newer-l", b"x", 10);
    file(&t, "r/newer-l", b"x", 0);
    file(&t, "l/newer-r", b"x", 0);
    file(&t, "r/newer-r", b"x", 10);
    file(&t, "l/near", b"x", 0);
    file(&t, "r/near", b"x", 2);
    file(&t, "l/size", b"x", 0);
    file(&t, "r/size", b"xx", 1);
    file(&t, "l/sub/only-l", b"x", 0);
    file(&t, "r/only-r/in/f", b"x", 0);
    file(&t, "l/kind", b"x", 0);
    file(&t, "r/kind/in", b"x", 0);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    assert_eq!(
        told(&c),
        [
            "alike equal", "alike/deep equal", "alike/deep/same equal", "empty equal", "kind different:type", "kind/in right-only", "near equal", "newer-l left-newer",
            "newer-r right-newer", "only-r right-only", "only-r/in right-only", "only-r/in/f right-only", "same equal", "size different", "sub different",
            "sub/only-l left-only", "sub/same equal",
        ]
    );
    let info = c.info();
    // (folders of both sides with something in them are not counted)
    let counts = [Is::Equal, Is::LeftNewer, Is::RightNewer, Is::Different, Is::LeftOnly, Is::RightOnly, Is::NotCompared, Is::Pending].map(|s| count(&info, s));
    assert_eq!(counts, [5, 1, 1, 2, 1, 4, 0, 0]);
    assert_eq!((info.done, info.stale, info.overlap, info.rows, info.hidden), (true, false, false, 17, 0));
    assert_eq!(info.places, [loc(&t, "l").to_text(), loc(&t, "r").to_text()]);
    let s = engine.jobs.get(id).unwrap();
    assert_eq!((s.kind.as_str(), s.counters.errors, s.counters.skipped, s.log_lines), ("compare", 0, 0, 0));
    // without the time: only the size
    let (_, c) = compared(&engine, &t, Rules { time: false, ..Rules::default() });
    let all = told(&c);
    assert!(all.contains(&"newer-l equal".into()) && all.contains(&"newer-r equal".into()) && all.contains(&"size different".into()), "{all:?}");
    // without the size, exactly by time
    let (_, c) = compared(&engine, &t, Rules { size: false, tolerance_ns: 0, ..Rules::default() });
    let all = told(&c);
    assert!(all.contains(&"near right-newer".into()) && all.contains(&"size right-newer".into()) && all.contains(&"same equal".into()), "{all:?}");
    // the right clock is ten seconds behind
    let (_, c) = compared(&engine, &t, Rules { offset: -10, ..Rules::default() });
    let all = told(&c);
    assert!(all.contains(&"newer-r equal".into()) && all.contains(&"same left-newer".into()), "{all:?}");
    // only the names
    let (_, c) = compared(&engine, &t, Rules { size: false, time: false, ..Rules::default() });
    assert_eq!((count(&c.info(), Is::Equal), count(&c.info(), Is::Different)), (8, 1));
}

#[test]
fn the_content_block_by_block_by_hash_and_as_text() {
    let t = TempTree::new("cmp-content");
    // a difference in the last byte, some blocks from the start
    let mut long = vec![b'a'; 3 * 4096 + 7];
    file(&t, "l/last", &long, 0);
    file(&t, "l/long", &long, 0);
    file(&t, "r/long", &long, 0);
    *long.last_mut().unwrap() = b'b';
    file(&t, "r/last", &long, 0);
    // texts: the line ends, blanks, a word
    file(&t, "l/ends", b"one\r\ntwo\r\n", 0);
    file(&t, "r/ends", b"one\ntwo", 0);
    file(&t, "l/blanks", b"one  two\n", 0);
    file(&t, "r/blanks", b" one\ttwo\n\n", 0);
    file(&t, "l/word", b"one two", 0);
    file(&t, "r/word", b"onetwo ", 0);
    // no text: a blank more in UTF-16 is not taken for nothing
    file(&t, "l/wide", b"\xff\xfea\0 \0b\0", 0);
    file(&t, "r/wide", b"\xff\xfea\0 \0 \0b\0", 0);
    file(&t, "l/zero", b"a \0", 0);
    file(&t, "r/zero", b"a\0 ", 0);
    let engine = Engine::new();
    let by = |content, white_space, chunk| {
        let (id, c) = compared(&engine, &t, Rules { content, white_space, chunk, ..Rules::default() });
        let same: Vec<String> = told(&c).into_iter().filter_map(|r| r.strip_suffix(" equal").map(str::to_string)).collect();
        assert_eq!(count(&c.info(), Is::NotCompared), 0);
        (same, engine.jobs.get(id).unwrap().counters.bytes_done)
    };
    for content in [Content::Bytes, Content::Hash] {
        for chunk in [4096, 1 << 20] {
            let (same, bytes) = by(content, true, chunk);
            assert_eq!(same, ["long"], "{content:?}");
            assert!(bytes >= 4 * long.len() as u64, "{bytes}");
        }
    }
    for chunk in [4096, 1 << 20] {
        assert_eq!(by(Content::Text, true, chunk).0, ["blanks", "ends", "long"]);
        assert_eq!(by(Content::Text, false, chunk).0, ["ends", "long"]);
    }
    // what size and time tell is not read
    set_mtime(&t, "r/long", THEN + 60 * SECOND);
    set_mtime(&t, "r/last", THEN + 60 * SECOND);
    let (_, c) = compared(&engine, &t, Rules { content: Content::Bytes, ..Rules::default() });
    let all = told(&c);
    assert!(all.contains(&"long right-newer".into()) && all.contains(&"last right-newer".into()));
}

#[test]
fn masks_a_filter_and_folders_that_are_ignored() {
    let t = TempTree::new("cmp-masks");
    for side in ["l", "r"] {
        for rel in ["a.txt", "a.bak", "b.rs", "sub/a.TXT", "sub/x.o", "Target/deep/a.txt"] {
            file(&t, &format!("{side}/{rel}"), side.as_bytes(), 0);
        }
    }
    file(&t, "l/target/only.txt", b"1234", 0);
    file(&t, "l/big.txt", &[1; 100], 0);
    file(&t, "r/big.txt", b"1", 0);
    // a file the masks leave out, and a folder of its name: that is alone
    file(&t, "l/kind.o", b"x", 0);
    file(&t, "r/kind.o/f.txt", b"x", 0);
    let engine = Engine::new();
    let rules = Rules { include: mask("*.txt|big*"), ignore: mask("target"), ..Rules::default() };
    let (_, c) = compared(&engine, &t, rules);
    assert_eq!(told(&c), ["a.txt equal", "kind.o right-only:hidden", "kind.o/f.txt right-only", "sub equal", "sub/a.TXT equal"]);
    assert!(c.info().hidden >= 8, "{}", c.info().hidden);
    let (_, c) = compared(&engine, &t, Rules { exclude: mask("*.txt,*.o"), ignore: mask("t*,k*"), ..Rules::default() });
    assert_eq!(told(&c), ["a.bak equal", "b.rs equal", "sub equal"]);
    // the filter: a pair counts when one of the two does
    let mut rules = Rules::default();
    rules.filter.size_min = Some(100);
    let (_, c) = compared(&engine, &t, rules);
    let all = told(&c);
    assert!(all.contains(&"big.txt different".into()) && !all.iter().any(|r| r.starts_with("a.") || r.contains("x.o")), "{all:?}");
    // not into folders
    let (_, c) = compared(&engine, &t, Rules { recursive: false, ignore: mask("[lt]*"), ..Rules::default() });
    let all = told(&c);
    assert!(all.contains(&"sub not-compared:not-entered".into()) && !all.iter().any(|r| r.contains('/')), "{all:?}");
}

/// A link of either side is a row and is not followed, unless that is asked
/// for; one that leads away needs its pair then, the one of its own side.
#[test]
fn links_on_each_side() {
    let t = TempTree::new("cmp-links");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/near/f"), b"f", 0);
        file(&t, &format!("{side}/link-there/f"), b"f", 0);
    }
    file(&t, "away/far", b"far", 0);
    file(&t, "here/f", b"f", 0);
    folder_link(&t, "here", "l/link-here");
    folder_link(&t, "here", "r/link-here");
    folder_link(&t, "away", "l/link-away");
    folder_link(&t, "away", "r/link-away");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let plain = ["link-away not-compared:link", "link-here not-compared:link", "link-there equal", "link-there/f equal", "near equal", "near/f equal"];
    assert_eq!(told(&c), plain);
    assert_eq!(log(&engine, id), Vec::<String>::new());
    let follow = Rules { links: Links::Follow, ..Rules::default() };
    let left = pairs(&t, &["l/link-away"]);
    let right = pairs(&t, &["r/link-away"]);
    // (a pair of the other side is none)
    for away in [nothing_away(), [left.clone(), Allowed::none()], [Allowed::none(), right.clone()], [right.clone(), left.clone()], [left, right]] {
        let both = away[0] == pairs(&t, &["l/link-away"]) && away[1] == pairs(&t, &["r/link-away"]);
        let (id, c) = compared_with(&engine, sides(&t), away.clone(), follow.clone());
        let mut want = vec!["link-here equal", "link-here/f equal", "link-there equal", "link-there/f equal", "near equal", "near/f equal"];
        if both {
            want.extend(["link-away equal", "link-away/far equal"]);
        } else {
            want.push("link-away not-compared:network-link");
        }
        want.sort();
        assert_eq!(told(&c), want, "{away:?}");
        assert_eq!(log(&engine, id).is_empty(), both);
    }
    // a side that is behind such a link: only with the pair of that side
    let through = || spec(Kind::Compare, &t, &["l/link-away", "away"], None, Options::default());
    let id = engine.compare_with(through(), [Allowed::none(), pairs(&t, &["l/link-away"])], Rules::default()).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.unwrap().code.as_str()), (State::Failed, NETWORK_LINK));
    let (_, c) = compared_with(&engine, through(), [pairs(&t, &["l/link-away"]), Allowed::none()], Rules::default());
    assert_eq!((told(&c), c.info().overlap), (vec!["far equal".to_string()], true));
}

/// A folder of one side is swapped for a link before it is entered.
#[test]
fn a_folder_swapped_for_a_link_is_not_entered() {
    let t = TempTree::new("cmp-swap");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/sub/f"), b"f", 0);
    }
    file(&t, "far/secret", b"x", 0);
    folder_link(&t, "far", "link");
    let engine = Engine::new();
    let (at, sub, link, aside) = (t.path("r/sub"), t.native("r/sub"), t.native("link"), t.native("aside"));
    let job = seamed(sides(&t), move |_, point, path| {
        if point == "enter" && *path == at {
            fs::rename(&sub, &aside).unwrap();
            fs::rename(&link, &sub).unwrap();
        }
    });
    let (id, c) = compared_with(&engine, job, nothing_away(), Rules::default());
    assert_eq!(told(&c), ["sub not-compared:not-a-directory"]);
    assert_eq!(log(&engine, id), ["not-a-directory"]);
}

/// A file is swapped for a link before it is read: what the link names is not.
#[cfg(unix)]
#[test]
fn a_file_swapped_for_a_link_is_not_read() {
    let t = TempTree::new("cmp-swap-file");
    file(&t, "l/f", b"f", 0);
    file(&t, "r/f", b"f", 0);
    file(&t, "secret", b"f", 0);
    let engine = Engine::new();
    let (at, native, far) = (t.path("r/f"), t.native("r/f"), t.native("secret"));
    let job = seamed(sides(&t), move |_, point, path| {
        if point == "file" && *path == at {
            fs::remove_file(&native).unwrap();
            std::os::unix::fs::symlink(&far, &native).unwrap();
        }
    });
    let (_, c) = compared_with(&engine, job, nothing_away(), Rules { content: Content::Bytes, ..Rules::default() });
    let rows = told(&c);
    assert!(rows.len() == 1 && rows[0].starts_with("f not-compared:"), "{rows:?}");
}

#[test]
fn links_in_a_circle_end() {
    let t = TempTree::new("cmp-loop");
    file(&t, "l/a/f", b"f", 0);
    file(&t, "r/a/f", b"f", 0);
    folder_link(&t, "l/a", "l/a/up");
    folder_link(&t, "l", "l/a/top");
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules { links: Links::Follow, ..Rules::default() });
    let all = told(&c);
    // (the root is no folder that was entered from above: one round)
    assert!(all.contains(&"a/up not-compared:loop".into()) && all.contains(&"a/f equal".into()), "{all:?}");
    assert!(all.len() < 12, "{all:?}");
    assert!(log(&engine, id).iter().all(|code| code == "loop"));
}

#[test]
fn a_tree_deeper_than_the_bound() {
    let t = TempTree::new("cmp-deep");
    for side in ["l", "r"] {
        let mut dir = t.native(side);
        fs::create_dir(&dir).unwrap();
        for _ in 0..MAX_DEPTH + 3 {
            dir.push("x");
            fs::create_dir(&dir).unwrap();
        }
    }
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let info = c.info();
    assert_eq!((info.rows, count(&info, Is::NotCompared), log(&engine, id)), (MAX_DEPTH as u64 + 1, 1, vec!["limit".to_string()]));
    // the folders above it are not said to be equal
    assert_eq!(told(&c)[0], "x not-compared:inside");
    // one side alone
    t.dir("e");
    let (_, c) = compared_with(&engine, spec(Kind::Compare, &t, &["e", "r"], None, Options::default()), nothing_away(), Rules::default());
    assert_eq!((c.info().rows, count(&c.info(), Is::NotCompared)), (MAX_DEPTH as u64 + 1, 1));
}

/// Unix: folders whose path is longer than a path of the engine can be, and
/// who are not too deep. (Windows makes none.)
#[cfg(unix)]
#[test]
fn a_path_longer_than_the_bound() {
    let t = TempTree::new("cmp-long");
    t.dir("l");
    t.dir("r");
    let ctl = Control::new();
    let name = Text::from("n".repeat(250).as_str());
    let mut dir: Box<dyn crate::provider::Dir> = Box::new(crate::local::LocalDir::open(&t.path("r"), false).unwrap());
    let levels = crate::location::MAX_PATH / 251 + 3;
    for _ in 0..levels {
        dir.mkdir_private(&name, &ctl).unwrap();
        dir = dir.open_dir(&name, false, &ctl).unwrap();
    }
    drop(dir);
    let engine = Engine::new();
    // (the system does not tell where such a folder is, and with a mount of
    // another machine somewhere that alone would end the walk: a table without)
    let job = seamed(sides(&t), |_, _, _| std::mem::forget(crate::roots::lines::only("30 1 0:30 / / rw - ext4 none rw\n")));
    let (id, c) = compared_with(&engine, job, nothing_away(), Rules::default());
    assert_eq!((count(&c.info(), Is::NotCompared), log(&engine, id)), (1, vec!["limit".to_string()]));
    assert!(c.info().rows < levels as u64);
}

/// A file is written to while it is compared, on either side: not equal and
/// not different, but not compared.
#[test]
fn a_file_that_changes_during_the_compare() {
    for side in ["l", "r"] {
        for content in [Content::Bytes, Content::Hash, Content::Text] {
            let t = TempTree::new("cmp-change");
            for side in ["l", "r"] {
                file(&t, &format!("{side}/f"), &[b'x'; 10_000], 0);
                file(&t, &format!("{side}/g"), b"g", 0);
            }
            let engine = Engine::new();
            let native = t.native(&format!("{side}/f"));
            let at = t.path("l/f");
            let job = seamed(sides(&t), move |_, point, path| {
                if point == "read-through" && *path == at {
                    use std::io::Write;
                    fs::OpenOptions::new().append(true).open(&native).unwrap().write_all(b"more").unwrap();
                }
            });
            let (id, c) = compared_with(&engine, job, nothing_away(), Rules { content, ..Rules::default() });
            assert_eq!(told(&c), ["f not-compared:changed", "g equal"], "{side} {content:?}");
            assert_eq!(log(&engine, id), [CHANGED]);
        }
    }
}

#[test]
fn a_cancel_in_the_middle_leaves_what_was_found() {
    let t = TempTree::new("cmp-cancel");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/a/f"), b"f", 0);
        file(&t, &format!("{side}/b/f"), b"f", 0);
        file(&t, &format!("{side}/top"), b"f", 0);
    }
    let engine = Engine::new();
    let at = t.path("l/b");
    let job = seamed(sides(&t), move |job, point, path| {
        if point == "enter" && *path == at {
            job.ctl.cancel();
        }
    });
    let id = engine.compare_with(job, nothing_away(), Rules::default()).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    let c = engine.compared(id).unwrap();
    assert_eq!(told(&c), ["a equal", "a/f equal", "b not-compared:cancelled", "top equal"]);
    assert!(!c.info().done);
    let e = engine.sync_plan(id, crate::compare::Rule::Mirror(1), None).unwrap_err();
    assert_eq!(e.code.as_str(), "unfinished");
}

/// The rows can be read while the walk stands still in a folder.
#[test]
fn rows_are_read_while_the_job_runs() {
    let t = TempTree::new("cmp-live");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/a/f"), b"f", 0);
        file(&t, &format!("{side}/z"), b"f", 0);
    }
    let engine = Engine::new();
    let (came, go) = (mpsc::channel(), mpsc::channel::<()>());
    let (say, wait, at) = (Mutex::new(came.0), Mutex::new(go.1), t.path("l/a"));
    let job = seamed(sides(&t), move |_, point, path| {
        if point == "folder" && *path == at {
            say.lock().unwrap().send(()).unwrap();
            wait.lock().unwrap().recv().unwrap();
        }
    });
    let id = engine.compare_with(job, nothing_away(), Rules::default()).unwrap();
    came.1.recv().unwrap();
    let c = engine.compared(id).unwrap();
    assert_eq!(c.poll(), (2, true));
    assert_eq!(c.poll(), (2, false));
    let states: Vec<Is> = c.rows(0, 9).iter().map(|r| r.state).collect();
    assert_eq!((states, c.info().done), (vec![Is::Pending, Is::Equal], false));
    go.0.send(()).unwrap();
    end(&engine, id);
    // nothing changes before the caller asks
    assert_eq!(c.rows(0, 9)[0].state, Is::Equal);
    assert_eq!(c.poll(), (2, true));
    assert_eq!(told(&c), ["a equal", "a/f equal", "z equal"]);
}

#[test]
fn the_view_folds_sorts_filters_and_leaves_out() {
    let t = TempTree::new("cmp-view");
    file(&t, "l/b/one", b"1", 5);
    file(&t, "l/b/two", b"22", 1);
    file(&t, "l/c", b"4444", 3);
    file(&t, "r/c", b"4444", 3);
    file(&t, "l/d", b"333", 9);
    file(&t, "r/D2/x", b"55555", 2);
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    let v = View::default;
    // folded at first, folders before files
    assert_eq!(names(&c, v()), ["b", "D2", "c", "d"]);
    let b = row(&c, "b");
    c.fold(None, false, true).unwrap();
    assert_eq!(names(&c, v()), ["b", "D2", "c", "d"]);
    c.fold(Some(b), true, false).unwrap();
    assert_eq!(names(&c, v()), ["b", "b/one", "b/two", "D2", "c", "d"]);
    let rows = c.rows(0, 2);
    assert_eq!((rows[0].open, rows[0].depth, rows[1].open, rows[1].depth), (Some(true), 0, None, 1));
    assert_eq!((c.index(rows[1].id), c.index(row(&c, "D2/x"))), (Some(1), Some(4)));
    c.fold(None, true, true).unwrap();
    assert_eq!(names(&c, View { sort: Sort::Size, ..v() }), ["b", "b/one", "b/two", "D2", "D2/x", "d", "c"]);
    assert_eq!(names(&c, View { sort: Sort::Time, reverse: true, ..v() })[5..], ["d", "c"]);
    // flat: what has a state of its own, with its path
    assert_eq!(names(&c, View { flat: true, ..v() }), ["b", "b/one", "b/two", "D2", "D2/x", "c", "d"]);
    assert_eq!(names(&c, View { flat: true, sort: Sort::Size, reverse: true, ..v() })[..3], ["D2/x", "c", "d"]);
    assert!(c.rows(0, 9).iter().all(|r| r.depth == 0 && r.open.is_none()));
    // by state; a folder is there for what is in it
    assert_eq!(names(&c, v().with_states(Some(&[Is::RightOnly]))), ["D2", "D2/x"]);
    assert_eq!(names(&c, v().with_states(Some(&[Is::Equal]))), ["c"]);
    assert_eq!(names(&c, v().with_states(Some(&[]))), Vec::<String>::new());
    // windows that are none
    assert!(c.rows(5, 2).is_empty() && c.rows(99, 100).is_empty() && c.places([true, true], 7, 3).is_empty());
    // out, and in again
    let one = row(&c, "b/one");
    assert_eq!(c.exclude(&[b, b], true).unwrap(), 1);
    assert_eq!(c.exclude(&[one], true).unwrap(), 1);
    assert_eq!(names(&c, v()), ["D2", "D2/x", "c", "d"]);
    assert_eq!((c.info().excluded, count(&c.info(), Is::LeftOnly)), (3, 1));
    let all = names(&c, View { excluded: true, ..v() });
    assert_eq!((all.len(), c.rows(0, 9).iter().filter(|r| r.excluded).count()), (7, 3));
    assert_eq!(c.exclude(&[b], false).unwrap(), 1);
    assert_eq!(names(&c, v()), ["b", "b/two", "D2", "D2/x", "c", "d"]);
    assert_eq!(c.exclude(&[one], false).unwrap(), 1);
    assert_eq!(c.exclude(&[9999], true).unwrap_err().code, Code::NotFound);
    // the queue remembers the job, and does not keep the result with it
    assert_eq!(Arc::strong_count(&c), 2);
    assert!(engine.compare_forget(id) && !engine.compare_forget(id));
    assert!(engine.jobs.get(id).is_some() && Arc::strong_count(&c) == 1);
    assert_eq!(engine.compared(id).err().unwrap().code, Code::NotFound);
}

/// The names two panels mark ("Compare folders"), and the way of rows to a
/// temp panel.
#[test]
fn names_for_the_panels_and_places_for_a_list() {
    let t = TempTree::new("cmp-marks");
    file(&t, "l/new", b"x", 10);
    file(&t, "r/new", b"x", 0);
    file(&t, "l/size", b"x", 0);
    file(&t, "r/size", b"xx", 0);
    file(&t, "l/same", b"x", 0);
    file(&t, "r/same", b"x", 0);
    file(&t, "l/sub/f", b"x", 0);
    file(&t, "r/sub/g", b"x", 0);
    file(&t, "r/own", b"x", 0);
    file(&t, "r/dir/f", b"x", 0);
    let engine = Engine::new();
    let (_, c) = compared(&engine, &t, Rules { recursive: false, ..Rules::default() });
    let marks = |older| c.marks(older).map(|names| names.iter().map(Text::to_string_lossy).collect::<Vec<_>>());
    assert_eq!(marks(false), [vec!["new", "size"], vec!["dir", "own", "size"]]);
    assert_eq!(marks(true), [vec!["new", "size"], vec!["dir", "new", "own", "size"]]);
    let (_, c) = compared(&engine, &t, Rules::default());
    c.view(View { flat: true, ..View::default() }.with_states(Some(&[Is::RightOnly, Is::LeftNewer])));
    let (n, _) = c.poll();
    let places = c.places([true, true], 0, n);
    let want: Vec<Text> = ["r/dir", "r/dir/f", "r/sub/g", "l/new", "r/new", "r/own"].iter().map(|rel| loc(&t, rel).to_text()).collect();
    assert_eq!(places, want);
    assert_eq!(c.places([false, true], n - 2, n), [loc(&t, "r/new").to_text(), loc(&t, "r/own").to_text()]);
    let list: Vec<Location> = places.iter().map(|p| Location::parse(p).unwrap()).collect();
    assert_eq!(engine.temp.add(3, &list, None).unwrap().added, 6);
    // a row of the panel is a side as the entry it stands for
    let rows = engine.temp.rows(3).unwrap();
    let dir = rows.iter().find(|r| r.location == loc(&t, "r/dir")).unwrap();
    let side = Location::parse(&Text::from("tmp:3")).unwrap().join(&dir.name).unwrap();
    let job = Spec::new(Kind::Compare, vec![side, loc(&t, "l/sub")], None, Options::default());
    let (_, c) = compared_with(&engine, job, nothing_away(), Rules::default());
    assert_eq!((told(&c), c.info().places[0].clone()), (vec!["f equal".to_string()], loc(&t, "r/dir").to_text()));
}

#[test]
fn no_more_rows_results_and_plans_than_the_bounds() {
    let t = TempTree::new("cmp-bounds");
    for n in 0..5 {
        file(&t, &format!("l/{n}"), b"x", 0);
        file(&t, &format!("r/sub/{n}"), b"x", 0);
    }
    let engine = Engine::new();
    let run = |most| {
        let id = engine.compare_with(sides(&t), nothing_away(), Rules { most, ..Rules::default() }).unwrap();
        let s = end(&engine, id);
        (id, s.state, s.error.map(|e| e.code), engine.compared(id).unwrap().info())
    };
    let (_, state, _, info) = run(11);
    assert_eq!((state, info.rows), (State::Done, 11));
    let (id, state, code, info) = run(10);
    assert_eq!((state, code, info.rows, info.done), (State::Failed, Some(Code::Limit), 6, false));
    assert!(engine.sync_plan(id, crate::compare::Rule::Both, None).is_err());
    // one folder alone has too many
    let (_, state, code, info) = run(4);
    assert_eq!((state, code, info.rows), (State::Failed, Some(Code::Limit), 0));
    // also when the masks would leave all of them out
    let id = engine.compare_with(sides(&t), nothing_away(), Rules { most: 4, include: mask("none"), ..Rules::default() }).unwrap();
    assert_eq!(end(&engine, id).error.unwrap().code, Code::Limit);
    // the oldest result goes for a new one, with its plans
    let (first, ..) = run(11);
    let plan = engine.sync_plan(first, crate::compare::Rule::Both, None).unwrap().id;
    let mut last = first;
    for _ in 0..MAX_RESULTS {
        assert!(engine.compared(last).is_ok());
        last = run(11).0;
    }
    assert!(engine.compared(first).is_err() && engine.plan(plan).is_err());
    let plans: Vec<u64> = (0..=crate::compare::MAX_PLANS).map(|_| engine.sync_plan(last, crate::compare::Rule::Both, None).unwrap().id).collect();
    assert!(engine.plan(plans[0]).is_err() && engine.plan(plans[1]).is_ok());
    // a result whose job runs stays
    let (go, wait) = mpsc::channel::<()>();
    let wait = Arc::new(Mutex::new(wait));
    engine.jobs.set_limit(MAX_RESULTS + 1);
    let held: Vec<u64> = (0..MAX_RESULTS)
        .map(|_| {
            let wait = wait.clone();
            let job = seamed(sides(&t), move |_, point, _| {
                if point == "enter" {
                    let _ = wait.lock().unwrap().recv();
                }
            });
            engine.compare_with(job, nothing_away(), Rules::default()).unwrap()
        })
        .collect();
    let e = engine.compare_with(sides(&t), nothing_away(), Rules::default()).unwrap_err();
    assert_eq!(e.code, Code::Limit);
    drop(go);
    for id in held {
        end(&engine, id);
    }
}

#[test]
fn an_archive_with_a_folder() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("cmp-zip");
    t.file("a.zip", &zip_of(&[zm("top.txt", b"top"), zm("sub/in.txt", b"in"), zm("sub/more.txt", b"more"), zm("Up.txt", b"1"), zm("up.txt", b"2")]));
    file(&t, "r/top.txt", b"top", 0);
    file(&t, "r/sub/in.txt", b"IN", 0);
    file(&t, "r/own", b"x", 0);
    let engine = Engine::new();
    for content in [Content::Bytes, Content::Hash] {
        let job = Spec::new(Kind::Compare, vec![inside(&t, "a.zip", ""), loc(&t, "r")], None, Options::default());
        let (_, c) = compared_with(&engine, job, nothing_away(), Rules { time: false, content, ..Rules::default() });
        let want = ["Up.txt left-only:case", "own right-only", "sub different", "sub/in.txt different", "sub/more.txt left-only", "top.txt equal", "up.txt left-only:case"];
        assert_eq!(told(&c), want);
        let more = row(&c, "sub/more.txt");
        let pair = &c.pairs(&[more]).unwrap()[0];
        assert_eq!(pair.places, [Some(inside(&t, "a.zip", "sub/more.txt").to_text()), Some(loc(&t, "r/sub/more.txt").to_text())]);
        assert!(pair.facts[0].is_some() && pair.facts[1].is_none());
    }
}

#[test]
fn a_job_of_this_kind_is_not_started_without_its_result() {
    let t = TempTree::new("cmp-start");
    t.dir("l");
    file(&t, "r/f", b"x", 0);
    let engine = Engine::new();
    for kind in ["compare", "sync", "duplicates"] {
        let e = engine.jobs.submit(spec(Kind::parse(kind).unwrap(), &t, &["l", "r"], None, Options::default())).unwrap_err();
        assert_eq!(e.code, Code::InvalidArgument, "{kind}");
    }
    // a side that is no folder, or is not there: the job fails with that
    for (left, code) in [("r/f", Code::NotADirectory), ("no", Code::NotFound)] {
        let id = engine.compare_with(spec(Kind::Compare, &t, &[left, "r"], None, Options::default()), nothing_away(), Rules::default()).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.error.unwrap().code), (State::Failed, code), "{left}");
    }
    let parse = |key: &str, value: Value| Rules::parse(&[(key.to_string(), value)], false).err().map(|e| e.code.as_str().to_string());
    assert_eq!(parse("include", word("*.txt")), None);
    assert_eq!(parse("tolerance_ns", Value::Int(0)), None);
    for (key, value) in [
        ("tolerance_ns", Value::Int(-1)),
        ("tolerance_ns", Value::Int(crate::compare::MAX_TOLERANCE_NS + 1)),
        ("offset", Value::Int(i128::from(crate::compare::MAX_OFFSET) + 1)),
        ("content", word("some")),
        ("recursive", Value::Int(1)),
        ("proof", word("hash")),
        ("chunk", Value::Int(1)),
        ("nosuch", Value::Bool(true)),
    ] {
        assert_eq!(parse(key, value).as_deref(), Some("invalid-argument"), "{key}");
    }
    let long = "x".repeat(100_000);
    assert_eq!(parse("exclude", word(&long)), Mask::parse(&Text::from(long.as_str()), false).err().map(|e| e.code.as_str().to_string()));
}

/// Unix: a pipe is a row and is never opened, whatever it is compared with.
#[cfg(unix)]
#[test]
fn a_pipe_is_not_compared() {
    let t = TempTree::new("cmp-pipe");
    file(&t, "l/p", b"", 0);
    t.dir("r");
    crate::sys::unix::mkfifo(&t.native("r/p"), 0o600).unwrap();
    crate::sys::unix::mkfifo(&t.native("r/q"), 0o600).unwrap();
    let engine = Engine::new();
    let (_, c) = compared(&engine, &t, Rules { content: Content::Bytes, time: false, ..Rules::default() });
    assert_eq!(told(&c), ["p not-compared:special-file", "q not-compared:special-file"]);
}

/// Mounts on either side, of this machine, of another one and of the kernel:
/// none is entered, each is a row with the reason, and a file that is one is
/// not read.
#[cfg(unix)]
#[test]
fn a_mount_below_a_side_is_not_entered() {
    use crate::roots::lines::mounted;
    for side in ["l", "r"] {
        let t = TempTree::new("cmp-mounts");
        for s in ["l", "r"] {
            for name in ["away", "kernel", "disk", "plain"] {
                file(&t, &format!("{s}/{name}/f"), b"f", 0);
            }
        }
        let _lines = [("away", "nfs4"), ("kernel", "proc"), ("disk", "ext4"), ("plain/f", "nfs4")].map(|(rel, fs)| mounted(&t.native(&format!("{side}/{rel}")), fs));
        let seen = Arc::new(Mutex::new(Vec::new()));
        let (note, away, plain) = (seen.clone(), t.path(&format!("{side}/away")), t.path(&format!("{side}/plain/f")));
        let job = seamed(sides(&t), move |_, point, path| {
            if (matches!(point, "enter" | "folder") && *path == away) || (matches!(point, "file" | "read") && *path == plain) {
                note.lock().unwrap().push(point.to_string());
            }
        });
        let engine = Engine::new();
        let (id, c) = compared_with(&engine, job, nothing_away(), Rules { content: Content::Bytes, ..Rules::default() });
        assert_eq!(
            told(&c),
            ["away not-compared:mount", "disk not-compared:mount", "kernel not-compared:mount", "plain not-compared:inside", "plain/f not-compared:mount"],
            "{side}"
        );
        assert_eq!(*seen.lock().unwrap(), Vec::<String>::new(), "{side}");
        assert_eq!(log(&engine, id), [NETWORK_LINK, NETWORK_LINK], "{side}");
        // what was not entered is in no plan
        for rule in [crate::compare::Rule::Mirror(0), crate::compare::Rule::Mirror(1)] {
            assert_eq!(engine.sync_plan(id, rule, None).unwrap().steps, 0, "{side}");
        }
    }
}

/// A mount that comes after the look at the table is let go when it is open.
#[cfg(unix)]
#[test]
fn a_mount_that_comes_before_the_folder_is_opened() {
    use crate::sys::unix::faults::other_mount;
    let t = Arc::new(TempTree::new("cmp-mount-late"));
    for side in ["l", "r"] {
        file(&t, &format!("{side}/m/f"), b"f", 0);
        file(&t, &format!("{side}/z"), b"f", 0);
    }
    for (point, rel, row) in [("enter", "r/m", "m not-compared:mount"), ("file", "r/z", "z not-compared:mount")] {
        let made = Arc::new(Mutex::new(Vec::new()));
        let (held, tree_of, at) = (made.clone(), t.clone(), t.path(rel));
        let job = seamed(sides(&t), move |_, what, path| {
            if what == point && *path == at {
                held.lock().unwrap().push(other_mount(&tree_of.native(rel), 1 << 50, None));
            }
        });
        let engine = Engine::new();
        let (id, c) = compared_with(&engine, job, nothing_away(), Rules { content: Content::Bytes, ..Rules::default() });
        assert!(told(&c).contains(&row.to_string()), "{:?}", told(&c));
        assert_eq!(engine.jobs.log(id, 0, 9).unwrap()[0].reason, Some("unknown"));
    }
}

/// Windows, with the system's own count: a compare opens nothing a link
/// names, in either mode and on either side.
#[cfg(windows)]
#[test]
fn nothing_a_compare_does_opens_what_a_link_names() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("cmp-pipe");
    for side in ["l", "r"] {
        file(&t, &format!("{side}/sub/near"), b"x", 0);
        create_raw_junction(&trap.native(), &t.native(&format!("{side}/sub/{side}-junction"))).unwrap();
        create_raw_junction(&trap.native(), &t.native(&format!("{side}/sub/both"))).unwrap();
    }
    let engine = Engine::new();
    for follow_links in [false, true] {
        let links = if follow_links { Links::Follow } else { Links::Leave };
        let (id, c) = compared(&engine, &t, Rules { links, content: Content::Bytes, ..Rules::default() });
        let why = if follow_links { "network-link" } else { "link" };
        let rows = ["both", "l-junction", "r-junction"].map(|n| format!("sub/{n} not-compared:{why}"));
        assert_eq!(told(&c)[1..], [rows[0].clone(), rows[1].clone(), "sub/near equal".into(), rows[2].clone()]);
        assert_eq!(log(&engine, id).len(), if follow_links { 4 } else { 0 });
        for rule in [crate::compare::Rule::Mirror(0), crate::compare::Rule::Mirror(1)] {
            assert_eq!(engine.sync_plan(id, rule, None).unwrap().steps, 0);
        }
        assert_eq!(trap.tries(), 0, "{follow_links}: the compare opened the pipe");
    }
}

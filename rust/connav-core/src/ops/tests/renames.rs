//! Tests of the renames a replace is made of (`Run::put_in_place`) and of
//! the one that gives an entry another spelling (`Run::respell`): each of
//! them leaves alone what somebody else gave the name in the moment before.
//!
//! The provider `far` plays the other program (`intrude-new`, `intrude-old`,
//! `vanish`, `taken`, `no-replace` in its list of breaks).

use super::*;
use crate::jobs::LogLine;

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

/// A copy of the link `src/x` onto the file `dst/x`, which the user gave
/// up, while the provider does what `breaks` says. The codes of the log.
fn replaced_by_a_link(t: &TempTree, breaks: &[&'static str]) -> Vec<String> {
    replaced(t, breaks).1.into_iter().map(|line| line.code).collect()
}

/// The same, with the job as it ended and the lines of its log.
fn replaced(t: &TempTree, breaks: &[&'static str]) -> (Summary, Vec<LogLine>) {
    t.dir("src");
    t.dir("target");
    t.dir("dst");
    t.file("dst/x", b"the old file");
    folder_link(t, "target", "src/x");
    let engine = Engine::new();
    let (_, list) = Far::install_seams(&engine);
    *list.lock().unwrap() = breaks.to_vec();
    let wanted = Spec::new(Kind::Copy, vec![loc(t, "src/x")], Some(Far::loc(t, "dst")), opts(&[("exists", word("overwrite")), ("errors", word("skip"))]));
    let id = engine.jobs.submit(wanted).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.state, State::Done);
    let lines = engine.jobs.log(id, 0, 100).unwrap();
    (s, lines)
}

/// What stepped aside cannot be removed when the new entry has the name:
/// it is kept under its other name, and that is an error of the job, with
/// its line.
#[test]
fn what_stepped_aside_and_cannot_go_is_an_error() {
    let t = TempTree::new("rename-stuck-old");
    let (s, lines) = replaced(&t, &["no-replace", "stuck"]);
    assert_eq!((s.counters.errors, s.counters.skipped, s.log_written), (1, 0, [1, 0, 0]));
    let shown: Vec<_> = lines.iter().map(|l| (l.kind, l.code.as_str(), l.detail.as_deref())).collect();
    assert_eq!(shown, [(LogKind::Error, "permission", Some("what had the name is kept under this name"))]);
    assert!(lines[0].path.to_string_lossy().ends_with(OLD_SUFFIX), "{:?}", lines[0].path);
    assert_eq!(names(&t, "dst"), ["x", "x~.connav-old"]);
}

/// The new link cannot take the name and cannot be taken away again: it
/// stays under its own name. The log notes where (no counter goes with
/// that line), and the entry is the one error of the job.
#[test]
fn a_new_link_that_stays_beside_the_name_is_a_note() {
    let t = TempTree::new("rename-stuck-new");
    let (s, lines) = replaced(&t, &["rename-in", "stuck"]);
    let shown: Vec<_> = lines.iter().map(|l| (l.kind, l.code.as_str(), l.detail.as_deref())).collect();
    assert_eq!(shown[0], (LogKind::Note, "permission", Some("the link stays under this name")), "{lines:?}");
    assert_eq!((s.counters.errors, s.counters.skipped, s.log_written), (1, 0, [1, 0, 1]));
    assert_eq!((shown.len(), shown[1].0), (2, LogKind::Error));
    assert!(lines[0].path.to_string_lossy().ends_with(NEW_SUFFIX), "{:?}", lines[0].path);
    assert_eq!(names(&t, "dst"), ["x", "x~.connav-new"]);
    assert_eq!(t.read("dst/x"), b"the old file");
}

/// The name was free when the job looked again (what had it is gone), and
/// is taken in the moment before the new entry gets it: the new entry does
/// not take the place of what came.
#[test]
fn a_name_that_became_free_is_not_taken_from_who_came_first() {
    let t = TempTree::new("rename-free");
    assert_eq!(replaced_by_a_link(&t, &["vanish", "intrude-new"]), ["exists"]);
    assert_eq!(names(&t, "dst"), ["x"]);
    assert_eq!(fs::read(t.native("dst/x")).ok().as_deref(), Some(&b"intruder"[..]));
}

/// What has the name steps aside under a name nobody has. Somebody takes
/// that name in the moment before: their file is not written over, and
/// what had the name keeps it.
#[test]
fn what_steps_aside_takes_the_place_of_nothing() {
    let t = TempTree::new("rename-aside");
    assert_eq!(replaced_by_a_link(&t, &["no-replace", "intrude-old"]), ["exists"]);
    assert_eq!(names(&t, "dst"), ["x", "x~.connav-old"]);
    assert_eq!(t.read("dst/x"), b"the old file");
    let aside = tree(&t, "dst").pop().unwrap();
    assert_eq!(t.read(&format!("dst/{aside}")), b"intruder");
}

/// What had the name stepped aside, and somebody takes the name before
/// the new entry does: their file stays, the new entry is given up, and
/// what stepped aside is kept under its other name (the log names it).
#[test]
fn the_new_entry_takes_the_place_of_nothing_that_came_in_between() {
    let t = TempTree::new("rename-in");
    assert_eq!(replaced_by_a_link(&t, &["no-replace", "intrude-new"]), ["exists", "exists"]);
    assert_eq!(names(&t, "dst"), ["x", "x~.connav-old"]);
    assert_eq!(fs::read(t.native("dst/x")).ok().as_deref(), Some(&b"intruder"[..]));
    let aside = tree(&t, "dst").pop().unwrap();
    assert_eq!(t.read(&format!("dst/{aside}")), b"the old file");
}

/// A folder of the provider `far` with the breaks `breaks`.
fn far_dir(t: &TempTree, rel: &str, breaks: &[&'static str]) -> FarDir {
    let inner = crate::local::LocalProvider::new().open_dir(&t.path(rel), true, &Control::new()).unwrap().unwrap();
    FarDir { inner, failing: Arc::default(), breaks: Arc::new(Mutex::new(breaks.to_vec())) }
}

/// A system that says the other spelling of a name is taken (a folder
/// that is blind to case, on Linux) is asked again with a rename that
/// replaces; any other error is the error.
#[test]
fn a_spelling_that_is_said_to_be_taken_is_given_by_a_second_rename() {
    let t = TempTree::new("rename-respell");
    t.dir("d");
    t.file("d/name", b"x");
    let ctl = Control::new();
    let (name, other, third) = (Text::from("name"), Text::from("Name"), Text::from("NAME"));
    // the system has no objection: one rename
    let plain = far_dir(&t, "d", &[]);
    Run::respell(&plain, &name, &plain, &other, true, &ctl).unwrap();
    assert_eq!(tree(&t, "d"), ["Name"]);
    // it says `exists` to a rename that does not replace
    let blind = far_dir(&t, "d", &["taken"]);
    // (not when nothing says that what has the name is this entry)
    let e = Run::respell(&blind, &other, &blind, &third, false, &ctl).unwrap_err();
    assert_eq!((e.code, tree(&t, "d")), (Code::Exists, vec!["Name".to_string()]));
    Run::respell(&blind, &other, &blind, &third, true, &ctl).unwrap();
    assert_eq!(tree(&t, "d"), ["NAME"]);
    assert_eq!(t.read("d/NAME"), b"x");
    // another error is not tried again
    let closed = far_dir(&t, "d", &["rename-in", "taken"]);
    t.file(&format!("d/n{NEW_SUFFIX}"), b"y");
    let e = Run::respell(&closed, &Text::from(format!("n{NEW_SUFFIX}").as_str()), &closed, &Text::from("N"), true, &ctl).unwrap_err();
    assert_eq!(e.code, Code::Permission);
    assert_eq!(tree(&t, "d"), ["NAME".to_string(), format!("n{NEW_SUFFIX}")]);
}

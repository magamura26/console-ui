//! Tests of the walks that have a rule about mounts, by what the system says
//! of the folder that was opened: a mount that came after the first look, and
//! a system whose table cannot be read. The mounts are lines of the table and
//! numbers a seam gives; real ones are made by
//! `apps/connav/tests/test_mounts.py`.

use super::finds::{asks, masked, rows, text_is};
use super::*;
use crate::ops::MOUNT_INSIDE;
use crate::provider::NETWORK_LINK;
use crate::roots::lines::{mounted, only, Line};
use crate::sys::unix::faults::{other_mount, Other};

/// Another device than any the test tree is on.
const ELSEWHERE: u64 = 1 << 50;

/// What a seam did, until the test is over.
#[derive(Default)]
struct Made {
    lines: Vec<Line>,
    others: Vec<Other>,
}

/// From now on something of the kind `fs` is mounted at `rel`; `None`: what it
/// is has no line in the table.
fn mount(t: &TempTree, made: &Mutex<Made>, rel: &str, fs: Option<&str>) {
    let mut made = made.lock().unwrap();
    let line = fs.map(|fs| mounted(&t.native(rel), fs));
    made.others.push(other_mount(&t.native(rel), ELSEWHERE, line.as_ref().map(Line::id)));
    made.lines.extend(line);
}

fn furnish() -> Arc<TempTree> {
    let t = Arc::new(TempTree::new("job-mounts"));
    for rel in ["d/s/a/f", "d/s/m/f", "d/s/m/sub/g", "d/s/z/f", "d/s/single"] {
        t.dir(rel.rsplit_once('/').unwrap().0);
        t.file(rel, b"needle");
    }
    t.dir("out");
    t
}

type Said = Vec<(String, String, Text, Option<&'static str>)>;

fn said(engine: &Engine, id: u64) -> Said {
    // (a search notes how far it came)
    let lines = engine.jobs.log(id, 0, 99).unwrap().into_iter().filter(|l| l.kind != LogKind::Note);
    let mut said: Said = lines.map(|l| (l.kind.as_str().to_string(), l.code, l.path, l.reason)).collect();
    said.sort_by_key(|l| l.2.clone());
    said
}

/// The ways a delete removes a folder entry by entry: for good, and for good
/// after there was no trash that could take it.
#[derive(Clone, Copy, PartialEq, Debug)]
enum How {
    Good,
    NoTrash,
}

fn delete(t: &TempTree, how: How, mounts: bool) -> Spec {
    let o = Options { trash: how == How::NoTrash, no_trash: NoTrash::Delete, errors: OnError::Skip, mounts, ..Options::default() };
    Spec::new(Kind::Delete, vec![loc(t, "d/s")], None, o)
}

/// A mount that comes while the job is in the folder above it, and also right
/// before the folder is opened: one of another machine, and one that nobody
/// knows, are left as they are. One of this machine is emptied, as ever.
#[test]
fn a_mount_that_comes_after_the_look_is_not_emptied() {
    for how in [How::Good, How::NoTrash] {
        for at in ["d/s", "d/s/m"] {
            for (fs, mounts, stays) in [(Some("nfs4"), false, true), (None, false, true), (Some("ext4"), false, false), (Some("nfs4"), true, false)] {
                let t = furnish();
                let made = Arc::new(Mutex::new(Made::default()));
                let (tree_of, held, point) = (t.clone(), made.clone(), t.path(at));
                let engine = Engine::new();
                let job = seamed(delete(&t, how, mounts), move |_, what, path| {
                    if what == "enter" && *path == point && held.lock().unwrap().others.is_empty() {
                        mount(&tree_of, &held, "d/s/m", fs);
                    }
                });
                let s = done(&engine, job);
                let what = format!("{how:?} {at} {fs:?} {mounts}");
                assert_eq!(made.lock().unwrap().others.len(), 1, "{what}: no mount was made");
                if stays {
                    let reason = fs.is_none().then_some("unknown");
                    assert_eq!(said(&engine, s.id), [("error".to_string(), MOUNT_INSIDE.to_string(), t.path("d/s/m"), reason)], "{what}");
                    assert_eq!(tree(&t, "d"), ["s/", "s/m/", "s/m/f", "s/m/sub/", "s/m/sub/g"], "{what}");
                } else {
                    assert_eq!((said(&engine, s.id), tree(&t, "d")), (vec![], vec![]), "{what}");
                }
            }
        }
    }
}

/// The folder goes as a whole, into the trash or by a rename: a mount that
/// came since the look keeps it where it is.
#[test]
fn a_mount_that_comes_before_a_rename_keeps_the_folder() {
    for (kind, point) in [(Kind::Delete, "trash"), (Kind::Move, "rename")] {
        for (fs, stays) in [("nfs4", true), ("ext4", false)] {
            let t = furnish();
            let _home = HomeTrash::at(&t, "home/Trash");
            let made = Arc::new(Mutex::new(Made::default()));
            let (tree_of, held) = (t.clone(), made.clone());
            let engine = Engine::new();
            let to = (kind == Kind::Move).then(|| loc(&t, "out"));
            let job = Spec::new(kind, vec![loc(&t, "d/s")], to, Options { errors: OnError::Skip, ..Options::default() });
            let job = seamed(job, move |_, what, _| {
                if what == point && held.lock().unwrap().others.is_empty() {
                    mount(&tree_of, &held, "d/s/m", Some(fs));
                }
            });
            let s = done(&engine, job);
            let what = format!("{kind:?} {fs}");
            assert_eq!(made.lock().unwrap().others.len(), 1, "{what}: no mount was made");
            let left = [("error".to_string(), MOUNT_INSIDE.to_string(), t.path("d/s"), None)];
            assert_eq!(said(&engine, s.id), if stays { left.to_vec() } else { vec![] }, "{what}");
            assert_eq!(t.native("d/s/m/sub/g").exists(), stays, "{what}");
        }
    }
}

/// The table cannot be read, or is empty: a removing job stays on the device
/// it is on, for a folder and for a file. On that device all goes as ever.
#[test]
fn without_a_table_a_removing_job_stays_on_its_device() {
    for how in [How::Good, How::NoTrash] {
        for mounts in [false, true] {
            for elsewhere in [&["d/s/m", "d/s/single"][..], &[]] {
                let t = furnish();
                let _others: Vec<_> = elsewhere.iter().map(|rel| other_mount(&t.native(rel), ELSEWHERE, Some(7))).collect();
                let engine = Engine::new();
                // (the table of the job's own thread, for as long as that is)
                let job = seamed(delete(&t, how, mounts), |_, _, _| std::mem::forget(only("")));
                let s = done(&engine, job);
                let what = format!("{how:?} {mounts} {elsewhere:?}");
                if mounts || elsewhere.is_empty() {
                    assert_eq!((said(&engine, s.id), tree(&t, "d")), (vec![], vec![]), "{what}");
                    continue;
                }
                // (what may go into the trash goes as a whole: see the next test)
                let left: &[&str] = if how == How::NoTrash { &["d/s"] } else { elsewhere };
                let left: Said = left.iter().map(|rel| ("error".to_string(), MOUNT_INSIDE.to_string(), t.path(rel), Some("unknown"))).collect();
                assert_eq!(said(&engine, s.id), left, "{what}");
                if how == How::Good {
                    assert_eq!(tree(&t, "d"), ["s/", "s/m/", "s/m/f", "s/m/sub/", "s/m/sub/g", "s/single"], "{what}");
                } else {
                    assert!(t.native("d/s/a/f").exists() && t.native("d/s/z/f").exists(), "{what}");
                }
            }
        }
    }
}

/// Without a table a folder goes as a whole, by a rename or into the trash,
/// only when everything in it was seen to be on its own device.
#[test]
fn without_a_table_a_whole_folder_is_looked_through() {
    use std::os::unix::fs::PermissionsExt;
    for kind in [Kind::Delete, Kind::Move] {
        for (elsewhere, shut, mounts) in [(Some("d/s/a"), false, false), (Some("d/s/z/f"), false, false), (None, true, false), (None, false, false), (Some("d/s/a"), false, true)] {
            let t = furnish();
            let _home = HomeTrash::at(&t, "home/Trash");
            let _other = elsewhere.map(|rel| other_mount(&t.native(rel), ELSEWHERE, Some(7)));
            let mode = |mode: u32| std::fs::set_permissions(t.native("d/s/m/sub"), std::fs::Permissions::from_mode(mode)).unwrap();
            if shut {
                mode(0o300);
                if std::fs::read_dir(t.native("d/s/m/sub")).is_ok() {
                    eprintln!("this user reads every folder: one that cannot be read is not tested");
                    mode(0o755);
                    continue;
                }
            }
            let engine = Engine::new();
            let to = (kind == Kind::Move).then(|| loc(&t, "out"));
            let job = Spec::new(kind, vec![loc(&t, "d/s"), loc(&t, "d/one")], to, Options { errors: OnError::Skip, mounts, ..Options::default() });
            t.file("d/one", b"a file has nothing in it");
            let s = done(&engine, seamed(job, |_, _, _| std::mem::forget(only(""))));
            let what = format!("{kind:?} {elsewhere:?} {shut} {mounts}");
            let log = engine.jobs.log(s.id, 0, 9).unwrap();
            if shut {
                mode(0o755);
            }
            assert!(!t.native("d/one").exists(), "{what}");
            if mounts || (elsewhere.is_none() && !shut) {
                assert_eq!((log.len(), t.native("d/s").exists()), (0, false), "{what}: {log:?}");
                continue;
            }
            assert_eq!(said(&engine, s.id), [("error".to_string(), MOUNT_INSIDE.to_string(), t.path("d/s"), Some("unknown"))], "{what}");
            let detail = log[0].detail.clone().unwrap();
            assert_eq!(detail.lines().nth(1), Some(&*t.path(elsewhere.unwrap_or("d/s/m/sub")).to_string_lossy()), "{what}: {detail}");
            assert!(t.native("d/s/m/sub/g").exists() && t.native("d/s/z/f").exists(), "{what}");
        }
    }
}

/// One that can be read and is too deep is told apart from one that cannot be
/// read.
#[test]
fn without_a_table_a_deep_folder_says_so() {
    let t = furnish();
    let _home = HomeTrash::at(&t, "home/Trash");
    for (levels, stays) in [(MAX_DEPTH, false), (MAX_DEPTH + 5, true)] {
        t.dir(&format!("d/deep{}", "/x".repeat(levels as usize - 1)));
        let engine = Engine::new();
        let job = Spec::new(Kind::Move, vec![loc(&t, "d/deep")], Some(loc(&t, "out")), Options { errors: OnError::Skip, ..Options::default() });
        let s = done(&engine, seamed(job, |_, _, _| std::mem::forget(only(""))));
        let log = engine.jobs.log(s.id, 0, 9).unwrap();
        assert_eq!((log.len(), t.native("d/deep").exists()), (usize::from(stays), stays), "{levels}: {log:?}");
        if stays {
            assert_eq!((&*log[0].code, log[0].reason), (MOUNT_INSIDE, Some("unknown")));
            let detail = log[0].detail.clone().unwrap();
            assert!(detail.starts_with("it has more than 200 folders in each other, and the system does not tell its mounts\n"), "{detail}");
        } else {
            std::fs::rename(t.native("out/deep"), t.native("out/before")).unwrap();
        }
    }
}

/// A search: a mount that comes after the folder above it was listed, also on
/// top of one of this machine the table knew, is not gone into; without a
/// table no other device is.
#[test]
fn a_search_judges_the_folder_it_opened() {
    for contains in [false, true] {
        let options = || if contains { asks(text_is("needle")) } else { masked("f") };
        let line = if contains { ":1" } else { "" };
        let all = |names: &[&str]| -> Vec<String> { names.iter().map(|n| format!("d/s/{n}{line}")).collect() };
        let folders = |engine: &Engine, t: &TempTree, id: u64| -> Vec<String> { rows(engine, t, id).into_iter().filter(|r| !r.contains("single")).collect() };
        for (known, fs, reason) in [(false, Some("nfs4"), "server"), (true, Some("nfs4"), "server"), (true, None, "unknown")] {
            let t = furnish();
            let _known = known.then(|| mounted(&t.native("d/s/m"), "tmpfs"));
            let made = Arc::new(Mutex::new(Made::default()));
            let (tree_of, held, point) = (t.clone(), made.clone(), t.path("d/s/m"));
            let engine = Engine::new();
            let job = seamed(spec(Kind::Find, &t, &["d"], None, options()), move |_, what, path| {
                if what == "enter" && *path == point {
                    mount(&tree_of, &held, "d/s/m", fs);
                }
            });
            let s = done(&engine, job);
            let what = format!("{contains} {known} {fs:?}");
            assert_eq!(folders(&engine, &t, s.id), all(&["a/f", "z/f"]), "{what}");
            assert_eq!(said(&engine, s.id), [("left-out".to_string(), NETWORK_LINK.to_string(), t.path("d/s/m"), Some(reason))], "{what}");
        }
        let t = furnish();
        let _other = other_mount(&t.native("d/s/m"), ELSEWHERE, Some(7));
        let engine = Engine::new();
        let s = done(&engine, seamed(spec(Kind::Find, &t, &["d"], None, options()), |_, _, _| std::mem::forget(only(""))));
        assert_eq!(folders(&engine, &t, s.id), all(&["a/f", "z/f"]));
        assert_eq!(said(&engine, s.id), [("left-out".to_string(), NETWORK_LINK.to_string(), t.path("d/s/m"), Some("unknown"))]);
    }
}

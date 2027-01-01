//! Tests of the figures of the file in hand, of its target, and of the total
//! of a move. What a job says is read by its own thread, at the seams.

use std::sync::{Arc, Mutex};

use super::*;
use crate::jobs::Counters;

type Told = Arc<Mutex<Vec<(String, Counters)>>>;

/// `wanted` with a list of what the job says at each seam.
fn telling(wanted: Spec) -> (Spec, Told) {
    let told = Told::default();
    let list = told.clone();
    let wanted = seamed(wanted, move |job, point, _| list.lock().unwrap().push((point.to_string(), job.counters())));
    (wanted, told)
}

/// What was told at `point`: the entry, the figures of the file, the target.
fn at(told: &Told, point: &str) -> Vec<(Text, Option<u64>, Option<u64>, Text)> {
    let told = told.lock().unwrap();
    told.iter().filter(|(p, _)| p == point).map(|(_, c)| (c.current.clone(), c.file_done, c.file_total, c.target.clone())).collect()
}

/// The totals at the first seam the job came to: before it touched anything.
fn first(told: &Told) -> (Option<u64>, Option<u64>, u64, bool) {
    let c = told.lock().unwrap()[0].1.clone();
    (c.files_total, c.bytes_total, c.files_done, c.counting)
}

fn chunks() -> (&'static str, Value) {
    ("chunk", Value::Int(4096))
}

#[test]
fn a_file_in_a_copied_folder_tells_its_bytes_and_its_target() {
    let t = TempTree::new("figures-copy");
    t.dir("src/sub");
    t.dir("dst");
    t.file("src/sub/a", &[1u8; 10_000]);
    t.file("src/sub/b", &[2u8; 5_000]);
    let engine = Engine::new();
    let (wanted, told) = telling(spec(Kind::Copy, &t, &["src"], Some("dst"), opts(&[chunks()])));
    let s = done(&engine, wanted);
    let row = |name: &str, done| {
        let total = if name == "a" { 10_000 } else { 5_000 };
        (t.path(&format!("src/sub/{name}")), Some(done), Some(total), t.path(&format!("dst/src/sub/{name}")))
    };
    let mut chunks = at(&told, "chunk");
    chunks.sort_by_key(|(at, done, ..)| (at.to_string_lossy().to_string(), *done));
    assert_eq!(chunks, vec![row("a", 4096), row("a", 8192), row("a", 10_000), row("b", 4096), row("b", 5_000)]);
    // the new name is known then, and nothing of the file before is told of it
    let begun = at(&told, "file");
    assert_eq!(begun.len(), 2);
    for (from, done, total, to) in begun {
        assert_eq!((done, total), (None, None), "{from:?}");
        assert_eq!(to.to_string_lossy(), from.to_string_lossy().replacen("src", &format!("dst{}src", std::path::MAIN_SEPARATOR), 1));
    }
    // a folder that is entered has no file in hand, and no name yet
    assert!(at(&told, "enter").iter().all(|(_, done, total, to)| (done, total, to.is_empty()) == (&None, &None, true)));
    assert_eq!((s.counters.file_done, s.counters.file_total, s.counters.counting), (None, None, false));
}

#[test]
fn a_file_that_is_summed_tells_its_bytes() {
    let t = TempTree::new("figures-sum");
    t.dir("d");
    t.file("d/f", &[1u8; 5_000]);
    let engine = Engine::new();
    let (wanted, told) = telling(spec(Kind::Checksum, &t, &["d"], None, opts(&[chunks()])));
    let s = done(&engine, wanted);
    let row = |done| (t.path("d/f"), Some(done), Some(5_000), Text::new());
    assert_eq!(at(&told, "summed"), vec![row(4096), row(5_000)]);
    assert_eq!((s.counters.file_done, s.counters.file_total), (None, None));
}

#[test]
fn a_resumed_file_is_counted_from_its_start() {
    let t = TempTree::new("figures-resume");
    t.dir("dst");
    t.file("f", &[1u8; 12_000]);
    let engine = Engine::new();
    for (how, want) in [("resume", vec![9_096, 12_000]), ("append", vec![4_096, 8_192, 12_000])] {
        t.file("dst/f", &[1u8; 5_000]);
        let (wanted, told) = telling(spec(Kind::Copy, &t, &["f"], Some("dst"), opts(&[chunks(), ("exists", word(how))])));
        done(&engine, wanted);
        let figures: Vec<_> = at(&told, "chunk").into_iter().map(|(_, done, total, _)| (done.unwrap(), total)).collect();
        assert_eq!(figures, want.into_iter().map(|n| (n, Some(12_000))).collect::<Vec<_>>(), "{how}");
    }
}

#[test]
fn the_target_is_the_name_the_file_gets() {
    let t = TempTree::new("figures-name");
    t.dir("dst");
    t.file("f.txt", b"new");
    t.file("dst/f.txt", b"old");
    let engine = Engine::new();
    let targets = |told: &Told| at(told, "chunk").into_iter().map(|(.., to)| to).collect::<Vec<_>>();
    let (wanted, told) = telling(spec(Kind::Copy, &t, &["f.txt"], Some("dst"), opts(&[("exists", word("rename"))])));
    done(&engine, wanted);
    assert_eq!(targets(&told), vec![t.path("dst/f (2).txt")]);
    // a name from an answer; while the question stands none is settled
    let (wanted, told) = telling(spec(Kind::Copy, &t, &["f.txt"], Some("dst"), Options::default()));
    let id = engine.jobs.submit(wanted).unwrap();
    let q = asked(&engine, id);
    assert!(engine.jobs.get(id).unwrap().counters.target.is_empty());
    assert!(engine.jobs.answer(id, q.id, "rename", false, Some(Text::from("other"))).unwrap());
    end(&engine, id);
    assert_eq!(targets(&told), vec![t.path("dst/other")]);
}

#[test]
fn a_move_knows_its_total_before_the_first_file_moves() {
    let t = TempTree::new("figures-move");
    let fill = || {
        t.dir("one/sub");
        t.dir("two");
        t.file("one/sub/a", &[1u8; 3_000]);
        t.file("one/b", &[1u8; 200]);
        t.file("two/c", &[1u8; 40]);
        t.file("single", &[1u8; 5]);
    };
    fill();
    for dst in ["dst", "whole", "merged/two"] {
        t.dir(dst);
    }
    let engine = Engine::new();
    Far::install(&engine);
    // to another volume or provider: every file
    let far = ["one", "single", "two"].map(|rel| Far::loc(&t, rel)).to_vec();
    let (wanted, told) = telling(Spec::new(Kind::Move, far, Some(loc(&t, "dst")), Options::default()));
    let c = done(&engine, wanted).counters;
    assert_eq!(first(&told), (Some(4), Some(3_245), 0, false));
    assert_eq!((c.files_done, c.files_total, c.bytes_done, c.bytes_total), (4, Some(4), 3_245, Some(3_245)));
    // on one volume a folder is renamed: one entry, and nothing in it is counted
    fill();
    let (wanted, told) = telling(spec(Kind::Move, &t, &["one", "single", "two"], Some("whole"), Options::default()));
    let c = done(&engine, wanted).counters;
    assert_eq!(first(&told), (Some(3), Some(5), 0, false));
    assert_eq!((c.files_done, c.files_total, c.bytes_done, c.bytes_total), (3, Some(3), 5, Some(5)));
    // but not one that is merged with a folder that is there
    fill();
    let (wanted, told) = telling(spec(Kind::Move, &t, &["one", "two"], Some("merged"), Options::default()));
    let c = done(&engine, wanted).counters;
    assert_eq!(first(&told), (Some(2), Some(40), 0, false));
    assert_eq!((c.files_done, c.files_total, c.bytes_done, c.bytes_total), (2, Some(2), 40, Some(40)));
}

/// A source of which nothing can be said before its turn: the total is told to be
/// open until the last of them is reached.
#[test]
fn a_move_says_that_its_total_is_open() {
    let t = TempTree::new("figures-open");
    for name in ["one", "two"] {
        t.dir(name);
        t.dir(&format!("dst/{name}"));
        t.file(&format!("{name}/f"), &[1u8; 300]);
    }
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    breaks.lock().unwrap().push("no-identity");
    let far = ["one", "two"].map(|rel| Far::loc(&t, rel)).to_vec();
    let (wanted, told) = telling(Spec::new(Kind::Move, far, Some(Far::loc(&t, "dst")), Options::default()));
    let c = done(&engine, wanted).counters;
    assert_eq!(first(&told), (Some(2), Some(0), 0, true));
    let files: Vec<_> = told.lock().unwrap().iter().filter(|(p, _)| p == "rename" || p == "enter").map(|(_, c)| (c.bytes_total, c.counting)).collect();
    assert_eq!(files, vec![(Some(0), true), (Some(300), true)]);
    assert_eq!((c.files_total, c.bytes_total, c.counting), (Some(2), Some(600), false));

    // which places are not asked anything before their turn: by their texts
    let table = &mut Away::new();
    let none = Allowed::none();
    let mut far = |loc: &Location, away: &Allowed| is_elsewhere(loc, away, table);
    for text in ["sftp:box/d/f", "scp:box/f", "ftp:box/f", "zip:sftp:box/a.zip!/f"] {
        assert!(far(&Location::parse(&Text::from(text)).unwrap(), &none), "{text}");
    }
    assert!(!far(&loc(&t, "dst/one"), &none));
    // a place behind a link that was passed
    let passed = Allowed::new([(t.path("dst"), Text::from("somewhere"))]);
    assert!(far(&loc(&t, "dst/one"), &passed));
    assert!(!far(&loc(&t, "two"), &passed));
}

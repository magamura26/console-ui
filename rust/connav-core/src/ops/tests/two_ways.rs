//! Tests of one folder that a job comes to by two ways which nothing tells apart:
//! two sessions of one server, a session of this machine beside its own folder, a
//! share with two names. The stand-in is the provider `far` over a local folder
//! that says no number, or that of another volume.

use std::sync::atomic::{AtomicUsize, Ordering};

use super::comparing::file;
use super::*;

/// What the other way says of the volume.
const WAYS: [&str; 2] = ["no-identity", "other-volume"];

struct Two {
    t: Arc<TempTree>,
    engine: Engine,
    breaks: Breaks,
}

impl Two {
    fn new(tag: &str, way: &'static str) -> Two {
        let (t, engine) = (Arc::new(TempTree::new(tag)), Engine::new());
        t.dir("d");
        let (_, breaks) = Far::install_seams(&engine);
        breaks.lock().unwrap().push(way);
        Two { t, engine, breaks }
    }

    fn breaks(&self, what: &'static str) {
        self.breaks.lock().unwrap().push(what);
    }

    /// The location of `rel` by the other way (`far`) or by its path.
    fn at(&self, far: bool, rel: &str) -> Location {
        if far {
            Far::loc(&self.t, rel)
        } else {
            loc(&self.t, rel)
        }
    }

    fn run(&self, kind: Kind, sources: Vec<Location>, to: Location, options: &[(&str, Value)]) -> (Summary, Vec<String>) {
        let options = [options, &[("errors", word("skip"))]].concat();
        // (not for ever: a file that is added to itself grows as it is read)
        let chunks = AtomicUsize::new(0);
        let job = seamed(Spec::new(kind, sources, Some(to), opts(&options)), move |job, at, _| {
            if at == "chunk" && chunks.fetch_add(1, Ordering::SeqCst) == 200 {
                job.ctl.cancel();
            }
        });
        let id = self.engine.jobs.submit(job).unwrap();
        let s = end(&self.engine, id);
        assert_eq!(s.state, State::Done, "{:?}", s.error);
        (s, log(&self.engine, id))
    }
}

/// Every entry stays, with what it holds: files, links, folders, empty ones too.
#[test]
fn a_move_of_an_entry_onto_itself_takes_nothing_away() {
    for way in WAYS {
        let two = Two::new("two-ways", way);
        let t = &two.t;
        t.file("d/f", b"the only one");
        t.dir("d/sub/empty");
        file(t, "d/sub/in", b"in", 0);
        file(t, "d/sub/deep/in", b"deep", 0);
        t.dir("d/empty");
        t.dir("away");
        folder_link(t, "away", "d/link");
        folder_link(t, "away", "d/sub/link");
        let was = tree(t, "d");
        for far in [true, false] {
            for policy in ["overwrite", "append", "resume"] {
                let what = format!("{way} {far} {policy}");
                let sources = ["d/f", "d/sub", "d/empty"].map(|rel| two.at(far, rel)).to_vec();
                let (s, lines) = two.run(Kind::Move, sources, two.at(!far, "d"), &[("exists", word(policy))]);
                assert_eq!((lines, s.counters.errors, s.counters.files_done), (vec![SAME_FILE.to_string(); 3], 0, 0), "{what}");
                let (s, lines) = two.run(Kind::Move, vec![two.at(far, "d/link")], two.at(!far, "d"), &[("exists", word(policy))]);
                assert_eq!((lines, s.counters.errors), (vec![if policy == "overwrite" { SAME_FILE } else { SKIPPED }.to_string()], 0), "{what}");
                assert_eq!(tree(t, "d"), was, "{what}");
                assert_eq!([t.read("d/f"), t.read("d/sub/in"), t.read("d/sub/deep/in")], [&b"the only one"[..], b"in", b"deep"], "{what}");
            }
            // a copy adds nothing to the file it reads
            let (_, lines) = two.run(Kind::Copy, vec![two.at(far, "d/f")], two.at(!far, "d"), &[("exists", word("append"))]);
            assert_eq!((lines, t.read("d/f")), (vec![SAME_FILE.to_string()], b"the only one".to_vec()));
        }
    }
}

/// Another name in that folder and the same name in another folder are other
/// entries: they are replaced, and the source goes.
#[test]
fn a_move_onto_another_entry_replaces_it() {
    for way in WAYS {
        for far in [true, false] {
            let two = Two::new("two-names", way);
            let t = &two.t;
            let over = |name: &str| [("exists", word("overwrite")), ("name", word(name))];
            t.file("d/f", b"new");
            t.file("d/g", b"old");
            let (s, lines) = two.run(Kind::Move, vec![two.at(far, "d/f")], two.at(!far, "d"), &over("g"));
            assert_eq!((lines, s.counters.files_done, tree(t, "d"), t.read("d/g")), (vec![], 1, vec!["g".to_string()], b"new".to_vec()), "{way} {far}");
            // (an old part file in the source folder is no sign that the two are one)
            file(t, "e/g", b"old", 0);
            file(t, "e/sub/in", b"old", 0);
            file(t, "d/sub/in", b"new", 0);
            t.file(&format!("d/g{PART_SUFFIX}"), b"left there");
            let (s, lines) = two.run(Kind::Move, ["d/g", "d/sub"].map(|rel| two.at(far, rel)).to_vec(), two.at(!far, "e"), &over("")[..1]);
            assert_eq!((lines, s.counters.files_done), (vec![], 2), "{way} {far}");
            assert_eq!((tree(t, "d"), tree(t, "e")), (vec![format!("g{PART_SUFFIX}")], vec!["g".to_string(), "sub/".into(), "sub/in".into()]), "{way} {far}");
            assert_eq!([t.read("e/g"), t.read("e/sub/in")], [b"new", b"new"], "{way} {far}");
        }
    }
}

/// The destination takes the name for free, since it does not show what has it (a
/// mount that kept an old list): the file is not moved over itself.
#[test]
fn a_move_onto_itself_that_the_destination_does_not_show() {
    for way in WAYS {
        let two = Two::new("two-hidden", way);
        let t = &two.t;
        t.file("d/f", b"the only one");
        two.breaks("hides-f");
        let (s, lines) = two.run(Kind::Move, vec![two.at(false, "d/f")], two.at(true, "d"), &[]);
        assert_eq!((lines, s.counters.errors, s.counters.files_done), (vec![SAME_FILE.to_string()], 0, 0), "{way}");
        assert_eq!((tree(t, "d"), t.read("d/f")), (vec!["f".to_string()], b"the only one".to_vec()), "{way}");
        // a name that is free for both is another one
        let (s, lines) = two.run(Kind::Move, vec![two.at(false, "d/f")], two.at(true, "d"), &[("name", word("g"))]);
        assert_eq!((lines, s.counters.files_done), (vec![], 1), "{way}");
        assert_eq!((tree(t, "d"), t.read("d/g")), (vec!["g".to_string()], b"the only one".to_vec()), "{way}");
    }
}

/// A destination that does not show what the job made there says nothing by the
/// source folder not showing it either: nothing is replaced. A free name is taken.
#[test]
fn a_destination_that_hides_the_new_file() {
    let two = Two::new("two-hides", "no-identity");
    let t = &two.t;
    t.dir("away");
    t.dir("other");
    for (folder, aim) in [("d", "away"), ("e", "other")] {
        file(t, &format!("{folder}/f"), folder.as_bytes(), 0);
        folder_link(t, aim, &format!("{folder}/link"));
    }
    t.file("e/g", b"free");
    two.breaks("hides-new");
    let sources = ["e/f", "e/link", "e/g"].map(|rel| two.at(false, rel)).to_vec();
    let (s, lines) = two.run(Kind::Move, sources, two.at(true, "d"), &[("exists", word("overwrite"))]);
    assert_eq!((lines, s.counters.errors, s.counters.files_done), (vec![SAME_FILE.to_string(); 2], 0, 1));
    assert_eq!((tree(t, "d"), tree(t, "e")), (["f", "g", "link"].map(String::from).to_vec(), ["f", "link"].map(String::from).to_vec()));
    assert_eq!([t.read("d/f"), t.read("e/f"), t.read("d/g")], [&b"d"[..], b"e", b"free"]);
}

/// What counts as the size and the time of the source.
#[test]
fn a_target_that_may_be_the_source() {
    const S: i128 = 1_000_000_000;
    let entry = |size: u64, mtime_ns: Option<i128>| Entry { name: "f".into(), flags: 0, stat: Some(Stat { size: Some(size), mtime_ns, ..Stat::default() }) };
    let at = 1_600_000_001 * S;
    let source = entry(5, Some(at + 7));
    for (there, want) in [
        (entry(5, Some(at + 7)), true),
        // a place that tells whole seconds, or every other one
        (entry(5, Some(at)), true),
        (entry(5, Some(at - S)), true),
        (entry(5, Some(at - 2 * S)), false),
        (entry(5, Some(at + 600 * S)), false),
        // the time of another zone, up to a day away
        (entry(5, Some(at + 3600 * S)), true),
        (entry(5, Some(at - 20_700 * S + S)), true),
        (entry(5, Some(at - 20_700 * S - S)), true),
        (entry(5, Some(at + 3600 * S + 2 * S + 7)), false),
        (entry(5, Some(at + 3600 * S - 2 * S)), false),
        (entry(5, Some(at + 86_400 * S)), true),
        (entry(5, Some(at + 87_300 * S)), false),
        (entry(4, Some(at + 7)), false),
        // no time, or one that was cut, perhaps in another zone
        (entry(5, None), true),
        (entry(5, Some((at / (60 * S)) * 60 * S)), true),
        (entry(5, Some((at / (60 * S)) * 60 * S + 7200 * S)), true),
        (entry(4, None), false),
    ] {
        assert_eq!([alike(&source, &there), alike(&there, &source)], [want; 2], "{:?}", there.stat);
    }
}

/// A name in another spelling, where the folder is blind to case, is the same
/// entry; elsewhere it is a free name.
#[test]
fn a_move_onto_another_spelling_keeps_the_entry() {
    for way in WAYS {
        for far in [true, false] {
            let two = Two::new("two-spellings", way);
            two.t.file("d/f", b"the only one");
            two.run(Kind::Move, vec![two.at(far, "d/f")], two.at(!far, "d"), &[("exists", word("overwrite")), ("name", word("F"))]);
            let left = tree(&two.t, "d");
            assert_eq!((left.len(), two.t.read(&format!("d/{}", left[0]))), (1, b"the only one".to_vec()), "{way} {far} {left:?}");
        }
    }
}

/// Where no file can be made in the destination folder nothing says that the two
/// are two: a merged folder stays, and nothing is added to a file as long as the
/// source.
#[test]
fn a_folder_that_takes_no_file_is_not_told_apart() {
    let two = Two::new("two-closed", "no-identity");
    let t = &two.t;
    t.dir("d/empty");
    t.file("d/f", b"0123");
    t.file("d/g", b"01");
    two.breaks("exists");
    let (_, lines) = two.run(Kind::Move, ["d/empty", "d/f"].map(|rel| two.at(false, rel)).to_vec(), two.at(true, "d"), &[("exists", word("resume"))]);
    assert_eq!((lines, tree(t, "d")), (vec![SAME_FILE.to_string(); 2], vec!["empty/".to_string(), "f".into(), "g".into()]));
    // another length is another file, and the error is that of the write
    file(t, "e/f", b"01", 0);
    let (s, _) = two.run(Kind::Move, vec![two.at(false, "d/f")], two.at(true, "e"), &[("exists", word("resume"))]);
    assert_eq!((s.counters.errors, t.read("d/f"), t.read("e/f")), (1, b"0123".to_vec(), b"01".to_vec()));
}

/// A target that has no number is known again by its length and its time: another
/// file of that length, which took its name while the question was open, gets no
/// byte, and the source of a move stays.
#[test]
fn bytes_are_added_only_to_the_file_that_was_asked_about() {
    for (choice, kind) in [("append", Kind::Copy), ("resume", Kind::Move)] {
        let two = Two::new("two-append", "no-identity");
        let t = &two.t;
        t.file("d/f", b"0123456789");
        file(t, "e/f", b"01234", 0);
        set_mtime(t, "e/f", 1_600_000_000_000_000_000);
        let id = two.engine.jobs.submit(Spec::new(kind, vec![two.at(false, "d/f")], Some(two.at(true, "e")), Options::default())).unwrap();
        let q = asked(&two.engine, id);
        t.file("e/other", b"abcde");
        fs::rename(t.native("e/other"), t.native("e/f")).unwrap();
        assert!(two.engine.jobs.answer(id, q.id, choice, false, None).unwrap());
        let again = asked(&two.engine, id);
        assert_eq!((again.kind, t.read("e/f"), t.read("d/f")), ("exists", b"abcde".to_vec(), b"0123456789".to_vec()), "{choice}");
        assert!(two.engine.jobs.answer(id, again.id, choice, false, None).unwrap());
        assert_eq!((end(&two.engine, id).state, log(&two.engine, id)), (State::Done, vec![CHANGED.to_string()]), "{choice}");
        let want: &[u8] = if choice == "append" { b"abcde0123456789" } else { b"abcde56789" };
        assert_eq!((t.read("e/f"), t.native("d/f").exists()), (want.to_vec(), kind == Kind::Copy), "{choice}");
    }
}

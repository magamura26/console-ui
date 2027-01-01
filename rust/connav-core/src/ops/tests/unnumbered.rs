//! Tests of a volume of Windows that has no numbers for its entries, or numbers
//! that do not stay with them (`sys::windows::MUTE`): there nothing says that two
//! paths lead to two entries, and no job may take that for a yes.

use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

use super::archives::{job, members, noise, quiet};
use super::comparing::{compared, compared_with, file, nothing_away, told as rows_of};
use super::exact::StandIn;
use super::syncing::{plan, run, skipping, RIGHT};
use super::*;
use crate::archive::tests::{inside, zip_of, zm};
use crate::compare::{Rules, Side};
use crate::sys::windows::MUTE;

/// The two values that stand for no number.
const NONE: [u64; 2] = [0, u64::MAX];

/// The folder `rel` of a test is such a volume until this goes.
struct Mute(PathBuf);

impl Mute {
    fn new(t: &TempTree, rel: &str, number: Option<u64>) -> Mute {
        let root = PathBuf::from(format!(r"\\?\{}", t.path(rel).to_string_lossy()));
        crate::events::lock(&MUTE).push((root.clone(), number));
        Mute(root)
    }
}

impl Drop for Mute {
    fn drop(&mut self) {
        crate::events::lock(&MUTE).retain(|(root, _)| *root != self.0);
    }
}

fn facts(t: &TempTree, rel: &str) -> Stat {
    crate::local::LocalProvider::new().stat(&t.path(rel), false, &Control::new()).unwrap().stat.unwrap()
}

/// The seam itself: a listing and a look have the volume and no number, and two
/// entries of it may be one.
#[test]
fn an_entry_without_a_number_has_its_volume() {
    let t = TempTree::new("mute-seam");
    file(&t, "d/f", b"f", 0);
    file(&t, "d/g", b"g", 0);
    let real = facts(&t, "d/f");
    for number in NONE {
        let _mute = Mute::new(&t, "d", Some(number));
        let (f, g) = (facts(&t, "d/f"), facts(&t, "d/g"));
        assert_eq!((f.dev, f.ino, g.dev, g.ino), (real.dev.map(|dev| dev ^ 1), None, f.dev, None));
        crate::local::LocalProvider::new()
            .open_dir(&t.path("d"), false, &Control::new())
            .unwrap()
            .unwrap()
            .list(&Control::new(), &mut |e| {
                let st = e.stat.unwrap();
                assert_eq!((st.dev, st.ino), (f.dev, None));
                Ok(())
            })
            .unwrap();
        assert_eq!((facts(&t, "d").dev, facts(&t, "d").ino), (f.dev, None));
    }
    assert_eq!((facts(&t, "d/f").dev, facts(&t, "d/f").ino), (real.dev, real.ino));
}

/// One folder of such a volume by two paths, and a system that takes the two for
/// two volumes: what would be copied over itself and then removed stays.
#[test]
fn an_entry_that_may_be_the_one_at_the_name_is_left() {
    for number in NONE {
        let t = TempTree::new("mute-same");
        file(&t, "d/f", b"the only one", 0);
        file(&t, "d/sub/in", b"in", 0);
        t.dir("far");
        folder_link(&t, "far", "d/link");
        folder_link(&t, "d", "alias");
        let _mute = Mute::new(&t, "d", Some(number));
        let _apart = StandIn::new("apart", &t, "d");
        let engine = Engine::new();
        for kind in [Kind::Move, Kind::Copy] {
            for policy in ["overwrite", "append", "resume", "rename", "newer"] {
                let id = engine.jobs.submit(spec(kind, &t, &["d/f", "d/link", "d/sub"], Some("alias"), opts(&[("exists", word(policy)), ("errors", word("skip"))]))).unwrap();
                assert_eq!(end(&engine, id).state, State::Done);
                assert_eq!(log(&engine, id), [SAME_FILE, SAME_FILE, INTO_ITSELF], "{kind:?} {policy}");
                assert_eq!(tree(&t, "d"), ["f", "link", "sub/", "sub/in"], "{kind:?} {policy}");
                assert_eq!((t.read("d/f"), t.read("d/sub/in")), (b"the only one".to_vec(), b"in".to_vec()), "{kind:?} {policy}");
            }
        }
        let id = engine.jobs.submit(spec(Kind::Move, &t, &["d/f"], Some("alias"), opts(&[("exists", word("overwrite"))]))).unwrap();
        end(&engine, id);
        let line = engine.jobs.log(id, 0, 1).unwrap().remove(0);
        assert_eq!(line.detail.as_deref(), Some("the volume does not say whether the two are one"));
        // a name that is free is another entry: the copy is made, and the source goes
        // as what was read
        t.dir("d/other");
        done(&engine, spec(Kind::Move, &t, &["d/f"], Some("d/other"), Options::default()));
        assert_eq!((tree(&t, "d/other"), t.read("d/other/f"), t.native("d/f").exists()), (vec!["f".to_string()], b"the only one".to_vec(), false));
        // and another volume is another volume
        file(&t, "out/f", b"outside", 0);
        done(&engine, spec(Kind::Move, &t, &["d/other/f"], Some("out"), opts(&[("exists", word("overwrite"))])));
        assert_eq!((t.read("out/f"), t.native("d/other/f").exists()), (b"the only one".to_vec(), false));
    }
}

/// A name in another spelling is one entry in a folder that is blind to case.
#[test]
fn an_entry_without_a_number_gets_its_name_in_another_spelling() {
    let t = TempTree::new("mute-case");
    file(&t, "d/f", b"f", 0);
    file(&t, "d/g", b"g", 0);
    let _mute = Mute::new(&t, "d", Some(0));
    let engine = Engine::new();
    done(&engine, spec(Kind::Move, &t, &["d/f"], Some("d"), opts(&[("name", word("F")), ("exists", word("skip"))])));
    assert_eq!(tree(&t, "d"), ["F", "g"]);
    // (another name that is taken is left)
    let id = engine.jobs.submit(spec(Kind::Move, &t, &["d/F"], Some("d"), opts(&[("name", word("G")), ("exists", word("overwrite"))]))).unwrap();
    end(&engine, id);
    assert_eq!((log(&engine, id), t.read("d/F"), t.read("d/g")), (vec![SAME_FILE.to_string()], b"f".to_vec(), b"g".to_vec()));
}

/// A folder that cannot be listed does not say that the two spellings are one
/// entry, and nothing is renamed.
#[test]
fn a_folder_that_cannot_be_listed_gives_no_other_spelling() {
    let t = TempTree::new("mute-closed");
    file(&t, "d/f", b"f", 0);
    let _mute = Mute::new(&t, "d", Some(0));
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    for (closed, left) in [(true, "f"), (false, "F")] {
        breaks.lock().unwrap().retain(|_| false);
        if closed {
            breaks.lock().unwrap().push("no-list");
        }
        let o = opts(&[("name", word("F")), ("exists", word("overwrite"))]);
        let id = engine.jobs.submit(Spec::new(Kind::Move, vec![Far::loc(&t, "d/f")], Some(Far::loc(&t, "d")), o)).unwrap();
        assert_eq!(end(&engine, id).state, State::Done);
        assert_eq!((log(&engine, id), tree(&t, "d")), (if closed { vec![SAME_FILE.to_string()] } else { vec![] }, vec![left.to_string()]));
    }
}

/// What a job made in the folder it fills is known again by its name.
#[test]
fn two_sources_of_one_name_do_not_meet() {
    let t = TempTree::new("mute-twin");
    file(&t, "one/x/a", b"a", 0);
    file(&t, "two/X/b", b"b", 0);
    file(&t, "one/y/a", b"a", 0);
    file(&t, "two/Y", b"a file", 0);
    let engine = Engine::new();
    let mut lines = Vec::new();
    for (to, number) in [("plain", None), ("zero", Some(0)), ("ones", Some(u64::MAX))] {
        t.dir(to);
        let _mute = number.map(|number| Mute::new(&t, to, Some(number)));
        let o = opts(&[("exists", word("overwrite")), ("errors", word("skip"))]);
        let id = engine.jobs.submit(spec(Kind::Copy, &t, &["one/x", "two/X", "one/y", "two/Y"], Some(to), o)).unwrap();
        assert_eq!(end(&engine, id).state, State::Done);
        lines.push((log(&engine, id), tree(&t, to)));
    }
    assert!(lines[0].0.contains(&TWIN.to_string()), "{lines:?}");
    assert!(lines[1] == lines[0] && lines[2] == lines[0], "{lines:?}");
}

/// One folder by two paths: no file of it is the spare of itself, and no member of
/// an archive in it. A file of another volume is one all the same.
#[test]
fn a_file_without_a_number_is_no_duplicate_of_itself() {
    let t = TempTree::new("mute-twins");
    file(&t, "d/deep/f", b"the only one", 0);
    file(&t, "d/f", b"the only one", 0);
    t.file("d/a.zip", &zip_of(&[zm("top", b"only"), zm("in/g", b"twice"), zm("in/h", b"twice")]));
    file(&t, "e/copy", b"the only one", 0);
    folder_link(&t, "d", "alias");
    let engine = Engine::new();
    for number in NONE {
        let _mute = Mute::new(&t, "d", Some(number));
        for proof_bytes in [true, false] {
            let found = |places: [Location; 2]| {
                let spec = Spec::new(Kind::Duplicates, places.to_vec(), None, Options::default());
                let id = engine.duplicates_with(spec, vec![Allowed::none(); 2], Rules { proof_bytes, ..Rules::default() }).unwrap();
                assert_eq!(end(&engine, id).state, State::Done);
                engine.duplicates(id).unwrap().rows(0, 99)
            };
            let rows = found([loc(&t, "d"), loc(&t, "alias")]);
            assert!(rows.is_empty(), "{rows:?}");
            let rows = found([loc(&t, "d"), loc(&t, "e")]);
            assert_eq!(rows.iter().map(|r| (r.file, r.place)).collect::<Vec<_>>(), [(0, 0), (0, 0), (1, 1)], "{rows:?}");
            let rows = found([inside(&t, "d/a.zip", ""), inside(&t, "alias/a.zip", "")]);
            assert_eq!(rows.iter().map(|r| (r.file, r.size)).collect::<Vec<_>>(), [(0, 5), (1, 5)], "{rows:?}");
        }
    }
}

/// An archive that is written into the folder that is packed: it does not come into
/// itself, neither the one that is there nor the part file that grows.
#[test]
fn an_archive_that_is_written_is_not_packed() {
    for number in NONE {
        for format in ["zip", "tar.gz"] {
            let t = TempTree::new("mute-pack");
            // (the part file is there, and has bytes, when the folder is listed)
            file(&t, "src/a", &noise(700_000), 0);
            file(&t, "src/sub/z", b"z", 0);
            let _mute = Mute::new(&t, "src", Some(number));
            let engine = Engine::new();
            let archive = format!("src/sub/n.{format}");
            for left in [1, 2] {
                // (not for ever: a file that grows with every byte is read without end)
                let chunks = AtomicUsize::new(0);
                let o = Options { chunk: 4096, ..quiet() };
                let pack = seamed(spec(Kind::Pack, &t, &["src/a", "src/sub"], Some(&archive), o), move |job: &Job, at: &str, _: &Text| {
                    if at == "chunk" && chunks.fetch_add(1, Ordering::SeqCst) == 1500 {
                        job.ctl.cancel();
                    }
                });
                let id = engine.jobs.submit(pack).unwrap();
                assert_eq!(end(&engine, id).state, State::Done, "{format}");
                assert_eq!(log(&engine, id), vec![INTO_ITSELF; left], "{format}");
                assert_eq!(members(&engine, &t, &archive), ["a", "sub/", "sub/z"], "{format}");
            }
        }
    }
}

/// An archive and the folder its file is in, or the archive once more, by another
/// path: one is in the other.
#[test]
fn an_archive_without_a_number_is_known_by_its_size_and_time() {
    let t = TempTree::new("mute-overlap");
    t.dir("d");
    let zip = zip_of(&[zm("one/f", b"f"), zm("two/f", b"f")]);
    t.file("d/a.zip", &zip);
    file(&t, "d/b.zip", &zip_of(&[zm("one/longer", b"longer")]), 0);
    folder_link(&t, "d", "alias");
    let engine = Engine::new();
    for number in NONE {
        let _mute = Mute::new(&t, "d", Some(number));
        for (places, one) in [
            ([inside(&t, "d/a.zip", ""), inside(&t, "alias/a.zip", "one")], true),
            ([inside(&t, "d/a.zip", ""), loc(&t, "alias")], true),
            ([inside(&t, "d/a.zip", "one"), inside(&t, "alias/a.zip", "two")], false),
            ([inside(&t, "d/a.zip", ""), inside(&t, "alias/b.zip", "")], false),
        ] {
            let (_, c) = compared_with(&engine, Spec::new(Kind::Compare, places.to_vec(), None, Options::default()), nothing_away(), Rules::default());
            assert_eq!(c.info().overlap, one, "{places:?}");
        }
    }
    let facts = |dev, ino, size| Side { dev, ino, size: Some(size), mtime_ns: Some(7), ..Side::default() };
    let own = |dev, ino| crate::compare::ArchiveFile { facts: facts(dev, ino, 3), above: Vec::new() };
    let (named, bare) = (own(Some(1), Some(2)), own(Some(1), None));
    // (by the number whatever the size is, and without one by the size and the time)
    assert!(named.is(&facts(Some(1), Some(2), 9)) && !named.is(&facts(Some(1), Some(3), 3)) && !named.is(&facts(Some(2), Some(2), 3)));
    assert!(bare.is(&facts(Some(1), None, 3)) && bare.is(&facts(Some(1), Some(2), 3)) && !bare.is(&facts(Some(1), None, 9)) && !bare.is(&facts(Some(2), None, 3)));
    assert!(!own(None, None).is(&facts(None, None, 3)));
}

/// The last call of a delete on a disk of this machine takes away what the last
/// look found, and nothing that came after it.
#[test]
fn what_is_saved_after_the_last_look_stays() {
    let t = TempTree::new("mute-take");
    let _mute = Mute::new(&t, "d", Some(0));
    let name = Text::from("f");
    let ctl = Control::new();
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    for (saved, server) in [(true, false), (false, false), (false, true)] {
        file(&t, "d/f", b"compared", 0);
        let (provider, path) = engine.shared().resolve(&Far::loc(&t, "d")).unwrap();
        let dir = provider.open_dir(&path, false, &ctl).unwrap().unwrap();
        let entry = dir.stat(&name, false, &ctl).unwrap();
        let (was, seen) = (Side::of(entry.flags, entry.stat.as_ref(), false), entry.stat.unwrap());
        assert_eq!((was.dev.is_some(), was.ino), (true, None));
        if saved {
            breaks.lock().unwrap().push("saved-after-look");
        }
        if server {
            breaks.lock().unwrap().push("untrusted");
        }
        let gone = crate::ops::syncing::take(&*dir, &name, &was, &seen, false, &ctl);
        breaks.lock().unwrap().clear();
        if saved {
            assert_eq!((gone.unwrap_err().code, t.read("d/f")), (Code::Other(CHANGED), b"somebody saved it".to_vec()));
        } else {
            gone.unwrap();
            assert!(!t.native("d/f").exists());
        }
    }
}

/// FAT: the number of a file goes by its row in the folder, and the finished file
/// has another one than its part file had. It is the copy all the same.
#[test]
fn a_file_whose_number_changes_with_its_name_is_the_copy() {
    let t = Arc::new(TempTree::new("mute-moves"));
    for name in ["new", "sub/new"] {
        file(&t, &format!("l/{name}"), b"a new file", 0);
    }
    file(&t, "l/changed", b"the newer text", 10);
    file(&t, "r/changed", b"old", 0);
    file(&t, "r/gone", b"gone", 0);
    let _mute = Mute::new(&t, "r", None);
    let _bare = StandIn::new("no-numbers", &t, "r");
    let engine = Engine::new();
    let (id, c) = compared(&engine, &t, Rules::default());
    run(&engine, plan(&engine, id, RIGHT).id, Options { trash: false, ..skipping() });
    assert_eq!(rows_of(&c), ["changed equal", "new equal", "sub equal", "sub/new equal"]);
    assert_eq!(tree(&t, "r"), tree(&t, "l"));
}

/// The members of an archive are packed from a volume without numbers as from any
/// other, also one that has the name of the archive.
#[test]
fn a_file_with_the_name_of_the_archive_is_packed_from_elsewhere() {
    let t = TempTree::new("mute-name");
    file(&t, "src/n.zip", b"not this one", 0);
    file(&t, "src/f", b"f", 0);
    t.dir("out");
    let _mute = Mute::new(&t, "src", Some(0));
    let engine = Engine::new();
    done(&engine, job(Kind::Pack, vec![loc(&t, "src")], Some(loc(&t, "out/n.zip")), quiet()));
    assert_eq!(members(&engine, &t, "out/n.zip"), ["src/", "src/f", "src/n.zip"]);
}

/// The same with all of it on one such volume: only what is in the folder of the
/// archive is the archive, by any path to that folder.
#[test]
fn a_file_with_the_name_of_the_archive_is_packed_from_the_same_volume() {
    for number in NONE {
        let t = TempTree::new("mute-old");
        // (a name of its own: the tests that run now have one such volume)
        file(&t, "d/src/back.zip", b"an older one", 0);
        file(&t, "d/src/f", b"f", 0);
        file(&t, "d/old/back.zip", b"the oldest", 0);
        file(&t, "d/out/a", b"a", 0);
        folder_link(&t, "d/out", "alias");
        let _mute = Mute::new(&t, "d", Some(number));
        let engine = Engine::new();
        for _ in 0..2 {
            let id = engine.jobs.submit(spec(Kind::Pack, &t, &["d/old", "d/src"], Some("d/out/back.zip"), quiet())).unwrap();
            assert_eq!((end(&engine, id).state, log(&engine, id)), (State::Done, vec![]));
            assert_eq!(members(&engine, &t, "d/out/back.zip"), ["old/", "old/back.zip", "src/", "src/back.zip", "src/f"]);
        }
        let id = engine.jobs.submit(spec(Kind::Pack, &t, &["alias/back.zip", "alias/a"], Some("d/out/back.zip"), quiet())).unwrap();
        assert_eq!((end(&engine, id).state, log(&engine, id)), (State::Done, vec![INTO_ITSELF.to_string()]));
        assert_eq!(members(&engine, &t, "d/out/back.zip"), ["a"]);
        assert_eq!(tree(&t, "d/out"), ["a", "back.zip"]);
    }
}

//! Tests of what a new entry gets from its source and what it does not: the
//! mark of the web, times, modes and names, and of what a job asks before it
//! unpacks.

use std::fs;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use super::archives::{job, no_parts, noise, quiet};
use super::*;
use crate::archive::bounds::{unhex, CUT};
use crate::archive::tests::{facts, inside, provider, read, tar_of, tm, zip_of, zm, Zm};
use crate::archive::{by_format, enter};

fn copied(engine: &Engine, from: Location, to: Location) -> (Summary, Vec<String>) {
    let id = engine.jobs.submit(job(Kind::Copy, vec![from], Some(to), quiet())).unwrap();
    let s = end(engine, id);
    (s, log(engine, id))
}

// ---------------------------------------------------------------------------
// the mark of the web
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod marks {
    use super::super::archives::members;
    use super::*;
    use crate::archive::tests::gzip;

    const MARK: &[u8] = b"[ZoneTransfer]\r\nZoneId=3\r\n";

    fn stream(t: &TempTree, rel: &str, name: &str) -> std::path::PathBuf {
        let mut path = t.native(rel).into_os_string();
        path.push(":");
        path.push(name);
        path.into()
    }

    fn mark(t: &TempTree, rel: &str, data: &[u8]) {
        fs::write(stream(t, rel, "Zone.Identifier"), data).unwrap();
    }

    fn marked(t: &TempTree, rel: &str) -> Option<Vec<u8>> {
        assert!(t.native(rel).exists(), "{rel}");
        fs::read(stream(t, rel, "Zone.Identifier")).ok()
    }

    #[test]
    fn what_comes_out_of_a_marked_archive_is_marked() {
        let t = TempTree::new("mark-out");
        let engine = Engine::new();
        let inner = zip_of(&[zm("deep/f", b"deep"), zm("deep/zero", b"")]);
        let outer = zip_of(&[Zm { deflate: true, ..zm("in.zip", &inner) }, zm("a", b"a")]);
        t.file("m.zip", &outer);
        t.file("m.tar.gz", &gzip(&tar_of(&[tm(b"d/x", b'0', b"", b"x", None), tm(b"d/hard", b'1', b"d/x", b"", None)])));
        t.file("plain.zip", &outer);
        mark(&t, "m.zip", MARK);
        mark(&t, "m.tar.gz", b"[ZoneTransfer]\r\nZoneId=4\r\n");
        t.dir("out");
        t.dir("clean");
        let nested = |file: &str| enter(&inside(&t, file, "in.zip"), by_format("zip").unwrap());
        for from in [inside(&t, "m.zip", ""), inside(&t, "m.tar.gz", ""), nested("m.zip")] {
            assert_eq!(copied(&engine, from, loc(&t, "out")).0.counters.errors, 0);
        }
        // the inner archive as a file too, so that what is unpacked of it
        // later is marked in its turn
        for name in ["out/a", "out/in.zip", "out/deep/f", "out/deep/zero"] {
            assert_eq!(marked(&t, name).as_deref(), Some(MARK), "{name}");
        }
        for name in ["out/d/x", "out/d/hard"] {
            assert_eq!(marked(&t, name).as_deref(), Some(&b"[ZoneTransfer]\r\nZoneId=4\r\n"[..]), "{name}");
        }
        assert_eq!((t.read("out/deep/f"), t.read("out/in.zip")), (b"deep".to_vec(), inner));
        // the time is the member's, not that of the mark
        assert_eq!(mtime_ns(&t, "out/d/x"), 0o1750 * 1_000_000_000);
        for from in [inside(&t, "plain.zip", ""), nested("plain.zip")] {
            copied(&engine, from, loc(&t, "clean"));
        }
        for name in ["clean/a", "clean/in.zip", "clean/deep/f"] {
            assert_eq!(marked(&t, name), None, "{name}");
        }
        no_parts(&t);
    }

    #[test]
    fn a_zip_that_is_changed_keeps_its_mark() {
        let t = TempTree::new("mark-zip");
        let engine = Engine::new();
        t.file("m.zip", &zip_of(&[zm("a", b"a")]));
        t.file("p.zip", &zip_of(&[zm("a", b"a")]));
        t.file("new", b"new");
        mark(&t, "m.zip", MARK);
        for file in ["m.zip", "p.zip"] {
            assert_eq!(copied(&engine, loc(&t, "new"), inside(&t, file, "")).0.counters.errors, 0);
            assert_eq!(members(&engine, &t, file), ["a", "new"]);
        }
        assert_eq!((marked(&t, "m.zip").as_deref(), marked(&t, "p.zip")), (Some(MARK), None));
        // a marked file does not mark the archive it goes into
        mark(&t, "new", MARK);
        copied(&engine, loc(&t, "new"), inside(&t, "p.zip", ""));
        assert_eq!(marked(&t, "p.zip"), None);
    }

    #[test]
    fn a_marked_file_is_copied_and_moved() {
        let t = TempTree::new("mark-copy");
        let engine = Engine::new();
        Far::install(&engine);
        t.dir("out");
        for name in ["c", "far", "near", "ro"] {
            t.file(name, b"data");
            mark(&t, name, MARK);
            fs::write(stream(&t, name, "other"), b"not carried").unwrap();
            set_mtime(&t, name, 1_500_000_001_000_000_000);
        }
        let mut perms = fs::metadata(t.native("ro")).unwrap().permissions();
        perms.set_readonly(true);
        fs::set_permissions(t.native("ro"), perms).unwrap();
        done(&engine, spec(Kind::Copy, &t, &["c", "ro"], Some("out"), Options::default()));
        // as between two volumes, and inside one
        done(&engine, job(Kind::Move, vec![Far::loc(&t, "far")], Some(loc(&t, "out")), Options::default()));
        done(&engine, spec(Kind::Move, &t, &["near"], Some("out"), Options::default()));
        for name in ["out/c", "out/far", "out/near", "out/ro"] {
            assert_eq!(marked(&t, name).as_deref(), Some(MARK), "{name}");
            assert_eq!(mtime_ns(&t, name), 1_500_000_001_000_000_000, "{name}");
        }
        assert!(!t.native("far").exists() && !t.native("near").exists());
        // only this one stream; a rename leaves a file as it is
        for (name, there) in [("out/c", false), ("out/far", false), ("out/near", true)] {
            assert_eq!(stream(&t, name, "other").exists(), there, "{name}");
        }
        // a file without a mark in the place of a marked one has none
        t.dir("clean");
        t.file("clean/c", b"new");
        done(&engine, spec(Kind::Copy, &t, &["clean/c"], Some("out"), quiet()));
        assert_eq!((t.read("out/c"), marked(&t, "out/c")), (b"new".to_vec(), None));
    }

    /// Opens the stream so that nobody else can.
    fn hold(t: &TempTree, rel: &str) -> fs::File {
        use std::os::windows::fs::OpenOptionsExt;
        fs::OpenOptions::new().read(true).share_mode(0).open(stream(t, rel, "Zone.Identifier")).unwrap()
    }

    /// A stream of `len` bytes with `line` at `at`.
    fn long(len: usize, at: usize, line: &[u8]) -> Vec<u8> {
        let mut data = vec![b'z'; len];
        data[at..at + line.len()].copy_from_slice(line);
        data
    }

    #[test]
    fn a_mark_that_cannot_be_carried_becomes_a_short_one() {
        let t = TempTree::new("mark-long");
        let engine = Engine::new();
        t.dir("out");
        let short = |zone: u8| Some(format!("[ZoneTransfer]\r\nZoneId={zone}\r\n").into_bytes());
        let cases = [
            // carried byte for byte, whatever they are
            ("empty", vec![], Some(vec![])),
            ("fits", vec![b'z'; 4096], Some(vec![b'z'; 4096])),
            ("zone0", b"ZoneId=0".to_vec(), Some(b"ZoneId=0".to_vec())),
            ("zone4", b"[ZoneTransfer]\r\nZoneId=4\r\nx=y".to_vec(), Some(b"[ZoneTransfer]\r\nZoneId=4\r\nx=y".to_vec())),
            // too long
            ("long", vec![b'z'; 4097], short(3)),
            ("much", vec![b'z'; 100_000], short(3)),
            ("long0", long(4097, 0, b"ZoneId=0"), short(3)),
            ("long4", long(5000, 4088, b"ZoneId=4"), short(4)),
            ("case4", long(5000, 0, b"zoneid=4"), short(4)),
            ("late4", long(5000, 4089, b"ZoneId=4"), short(3)),
        ];
        for (name, data, _) in &cases {
            t.file(name, b"data");
            mark(&t, name, data);
        }
        t.file("held", b"data");
        mark(&t, "held", b"[ZoneTransfer]\r\nZoneId=4\r\n");
        t.file("clean", b"data");
        t.file("held.zip", &zip_of(&[zm("member", b"data")]));
        mark(&t, "held.zip", MARK);
        t.file("held.tar", &tar_of(&[tm(b"in-tar", b'0', b"", b"data", None)]));
        mark(&t, "held.tar", MARK);
        let held = [hold(&t, "held"), hold(&t, "held.zip"), hold(&t, "held.tar")];
        let mut sources: Vec<Location> = cases.iter().map(|(name, ..)| loc(&t, name)).collect();
        sources.extend([loc(&t, "held"), loc(&t, "clean"), inside(&t, "held.zip", "member"), inside(&t, "held.tar", "in-tar")]);
        let s = done(&engine, job(Kind::Copy, sources, Some(loc(&t, "out")), Options::default()));
        drop(held);
        assert_eq!((s.counters.files_done, s.counters.errors), (cases.len() as u64 + 4, 0));
        for (name, _, wanted) in &cases {
            assert!(marked(&t, &format!("out/{name}")) == *wanted, "{name}");
        }
        for (name, wanted) in [("held", short(3)), ("member", short(3)), ("in-tar", short(3)), ("clean", None)] {
            assert_eq!(marked(&t, &format!("out/{name}")), wanted, "{name}");
            assert_eq!(t.read(&format!("out/{name}")), b"data");
        }
    }

    /// The archive file is opened more than once by a job, and any of these
    /// opens can fail: the member is then missing, with an error, or it is
    /// there with the mark.
    #[test]
    fn no_open_that_fails_loses_the_mark() {
        let t = TempTree::new("mark-opens");
        let tar = tar_of(&[tm(b"f", b'0', b"", b"data", None)]);
        let zip = zip_of(&[zm("f", b"data")]);
        t.file("a.tar", &tar);
        t.file("a.tar.gz", &gzip(&tar));
        t.file("a.zip", &zip);
        t.file("zip-in.tar", &tar_of(&[tm(b"in", b'0', b"", &zip, None)]));
        t.file("tar-in.zip", &zip_of(&[zm("in", &tar)]));
        let place = |file: &str, formats: &[&str]| {
            mark(&t, file, MARK);
            let mut at = enter(&Far::archive(&t, file), by_format(formats[0]).unwrap());
            for format in &formats[1..] {
                at = enter(&at.join(&Text::from("in")).unwrap(), by_format(format).unwrap());
            }
            at.join(&Text::from("f")).unwrap()
        };
        let cases = [
            place("a.tar", &["tar"]),
            place("a.tar.gz", &["tar.gz"]),
            place("a.zip", &["zip"]),
            place("zip-in.tar", &["tar", "zip"]),
            place("tar-in.zip", &["zip", "tar"]),
        ];
        for (i, from) in cases.iter().enumerate() {
            let mut lost = 0;
            for n in 1.. {
                assert!(n < 100, "{i}: the opens do not end");
                let engine = Engine::new();
                let opens = Far::install_opens(&engine);
                let out = format!("out{i}-{n}");
                t.dir(&out);
                opens.deny.store(n, Ordering::SeqCst);
                let (s, lines) = copied(&engine, from.clone(), loc(&t, &out));
                let never = opens.deny.load(Ordering::SeqCst) > 0;
                if t.native(&format!("{out}/f")).exists() {
                    assert_eq!(marked(&t, &format!("{out}/f")).as_deref(), Some(MARK), "{i} {n}");
                    assert_eq!(t.read(&format!("{out}/f")), b"data");
                } else {
                    lost += 1;
                    assert!(!never && s.counters.errors == 1 && lines == ["busy"], "{i} {n} {s:?} {lines:?}");
                }
                if never {
                    break;
                }
            }
            assert!(lost > 0, "{i}: no open counted");
        }
    }

    /// The tree of an archive is kept as long as the file has the same size
    /// and time; the mark is not part of what is kept.
    #[test]
    fn a_mark_that_came_after_the_tree_was_read_counts() {
        let t = TempTree::new("mark-late");
        let engine = Engine::new();
        t.dir("out");
        t.file("m.zip", &zip_of(&[zm("z", b"z")]));
        t.file("m.tar", &tar_of(&[tm(b"t", b'0', b"", b"t", None)]));
        for file in ["m.zip", "m.tar"] {
            let time = 1_500_000_000_000_000_000;
            set_mtime(&t, file, time);
            assert_eq!(members(&engine, &t, file).len(), 1);
            mark(&t, file, MARK);
            set_mtime(&t, file, time);
            assert_eq!(copied(&engine, inside(&t, file, ""), loc(&t, "out")).0.counters.errors, 0);
        }
        assert_eq!((marked(&t, "out/z").as_deref(), marked(&t, "out/t").as_deref()), (Some(MARK), Some(MARK)));
    }

    /// The system refuses every mark in the folder `rel` from now on. (What
    /// the folder hands down cannot do that: a part file is for its owner
    /// alone when it gets its mark, `a_mark_the_folder_would_not_allow`.)
    fn no_streams_for(t: &TempTree, rel: &str) {
        use crate::sys::windows::{final_path, open_dir_follow, NO_ZONE};
        let folder = final_path(&open_dir_follow(&t.native(rel)).unwrap()).unwrap();
        NO_ZONE.lock().unwrap_or_else(|p| p.into_inner()).push(folder);
    }

    /// New files of the folder get no right to write data for anybody
    /// (S-1-1-0): the one who makes a file writes through the handle it was
    /// made with, and a stream has to be opened. The mark is written before
    /// the file has these rights.
    #[test]
    fn a_mark_the_folder_would_not_allow() {
        let t = TempTree::new("mark-allowed");
        let engine = Engine::new();
        t.dir("out");
        t.file("f", b"data");
        mark(&t, "f", MARK);
        let at = t.path("out").to_string_lossy();
        let out = std::process::Command::new("icacls").args([&at, "/deny", "*S-1-1-0:(OI)(IO)(WD)"]).output().unwrap();
        assert!(out.status.success(), "{out:?}");
        assert_eq!(copied(&engine, loc(&t, "f"), loc(&t, "out")).0.counters.errors, 0);
        assert_eq!((t.read("out/f"), marked(&t, "out/f").as_deref()), (b"data".to_vec(), Some(MARK)));
        assert!(std::fs::OpenOptions::new().write(true).open(t.native("out/f")).is_err(), "the file has the rights of its folder");
    }

    #[test]
    fn a_mark_that_cannot_be_written_is_said() {
        let t = TempTree::new("mark-refused");
        let engine = Engine::new();
        t.dir("out");
        t.file("f", b"data");
        t.file("plain", b"data");
        t.file("moved", b"data");
        t.file("m.tar", &tar_of(&[tm(b"t", b'0', b"", b"t", None)]));
        for file in ["f", "moved", "m.tar"] {
            mark(&t, file, MARK);
        }
        t.file("out/c.zip", &zip_of(&[zm("a", b"a"), zm("b", b"b")]));
        mark(&t, "out/c.zip", MARK);
        set_mtime(&t, "f", 1_500_000_000_000_000_000);
        no_streams_for(&t, "out");
        Far::install(&engine);
        // the file is there, whole and with its time; the log says what it
        // has not, by the name of the new file
        for (from, name) in [(loc(&t, "f"), "f"), (Far::loc(&t, "moved"), "moved"), (inside(&t, "m.tar", "t"), "t")] {
            let kind = if name == "moved" { Kind::Move } else { Kind::Copy };
            let id = engine.jobs.submit(job(kind, vec![from], Some(loc(&t, "out")), Options::default())).unwrap();
            let s = end(&engine, id);
            assert_eq!((s.state, s.counters.files_done, s.counters.errors), (State::Done, 1, 1), "{name}");
            let lines = engine.jobs.log(id, 0, 10).unwrap();
            assert_eq!(lines.len(), 1, "{name} {lines:?}");
            assert_eq!((lines[0].code.as_str(), lines[0].path.clone(), lines[0].errno), (NO_MARK, loc(&t, &format!("out/{name}")).to_text(), 5));
            assert_eq!(marked(&t, &format!("out/{name}")), None);
        }
        assert_eq!((t.read("out/f"), mtime_ns(&t, "out/f")), (b"data".to_vec(), 1_500_000_000_000_000_000));
        // the source of the move stays, with its mark: the copy has none
        assert_eq!((t.read("moved"), marked(&t, "moved").as_deref()), (b"data".to_vec(), Some(MARK)));
        assert_eq!(t.read("out/moved"), b"data");
        // in a folder that is moved, the file that lost its mark stays, the
        // others go, and so the folder stays
        t.dir("tree");
        t.file("tree/kept", b"kept");
        t.file("tree/gone", b"gone");
        mark(&t, "tree/kept", MARK);
        let id = engine.jobs.submit(job(Kind::Move, vec![Far::loc(&t, "tree")], Some(loc(&t, "out")), Options::default())).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.files_done, s.counters.errors, log(&engine, id)), (State::Done, 2, 1, vec![NO_MARK.to_string()]));
        assert_eq!(tree(&t, "tree"), ["kept"]);
        assert_eq!((marked(&t, "tree/kept").as_deref(), t.read("out/tree/kept"), t.read("out/tree/gone")), (Some(MARK), b"kept".to_vec(), b"gone".to_vec()));
        // nothing to write, nothing to say
        let (s, lines) = copied(&engine, loc(&t, "plain"), loc(&t, "out"));
        assert_eq!((s.counters.errors, lines), (0, vec![]));
        // a zip that is changed by a call and not by a job stays as it is:
        // the call has no log
        let before = t.read("out/c.zip");
        let (p, path) = provider(&engine, &inside(&t, "out/c.zip", "a"));
        assert_eq!(p.remove(&path, &Control::new()).unwrap_err().code, Code::Other(NO_MARK));
        assert_eq!(p.rename(&path, &provider(&engine, &inside(&t, "out/c.zip", "z")).1, false, &Control::new()).unwrap_err().code, Code::Other(NO_MARK));
        let replace = WriteOptions { mode: WriteMode::Replace, ..WriteOptions::default() };
        let mut w = p.open_write(&path, &replace, &Control::new()).unwrap();
        w.write(b"new").unwrap();
        assert_eq!(w.commit(&Attrs::default()).unwrap_err().code, Code::Other(NO_MARK));
        assert!(t.read("out/c.zip") == before && marked(&t, "out/c.zip").as_deref() == Some(MARK));
        // a job changes it and says so
        let id = engine.jobs.submit(job(Kind::Delete, vec![inside(&t, "out/c.zip", "a")], None, quiet())).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, log(&engine, id)), (State::Done, 1, vec![NO_MARK.to_string()]));
        assert_eq!((members(&engine, &t, "out/c.zip"), marked(&t, "out/c.zip")), (vec!["b".to_string()], None));
        no_parts(&t);
    }

    #[test]
    fn a_member_name_does_not_reach_a_stream() {
        let t = TempTree::new("mark-name");
        let engine = Engine::new();
        t.dir("out");
        t.file("s.zip", &zip_of(&[zm("d/f", b"f"), zm("d/f:Zone.Identifier", b"x")]));
        let o = opts(&[("names", word("skip"))]);
        let s = done(&engine, job(Kind::Copy, vec![inside(&t, "s.zip", "d")], Some(loc(&t, "out")), o));
        assert_eq!(s.counters.skipped, 1);
        assert_eq!(marked(&t, "out/d/f"), None);
    }
}

// ---------------------------------------------------------------------------
// times, modes, names
// ---------------------------------------------------------------------------

/// `mtime` as a pax head.
fn at_time(seconds: &str) -> Vec<u8> {
    let body = format!(" mtime={seconds}\n");
    let len = body.len() + 2;
    tm(b"pax", b'x', b"", format!("{len}{body}").as_bytes(), None)
}

#[test]
fn a_time_no_system_takes_is_left_out() {
    let t = TempTree::new("carry-time");
    let engine = Engine::new();
    let mut wide = tm(b"f", b'0', b"", b"data", None);
    wide[136..148].copy_from_slice(b"\x80\0\0\0\x7f\xff\xff\xff\xff\xff\xff\xff");
    crate::archive::tests::sign(&mut wide[..512]);
    let member = || tm(b"f", b'0', b"", b"data", None);
    let cases = [
        // (head, does Windows take it)
        (vec![at_time("-99999999999"), member()], false),
        (vec![at_time("-11644473601"), member()], false),
        (vec![at_time("910692730086"), member()], false),
        (vec![wide], false),
        (vec![at_time("-11644473000"), member()], true),
        (vec![at_time("4354646500"), member()], true),
    ];
    for (i, (list, taken)) in cases.into_iter().enumerate() {
        let out = format!("out{i}");
        t.dir(&out);
        t.file("t.tar", &tar_of(&list));
        let (s, lines) = copied(&engine, inside(&t, "t.tar", ""), loc(&t, &out));
        assert_eq!((s.state, t.read(&format!("{out}/f"))), (State::Done, b"data".to_vec()), "{i}");
        assert_eq!(s.counters.files_done, 1, "{i}");
        // the file systems of Linux take the nearest time they have
        if cfg!(windows) {
            assert_eq!(lines, if taken { vec![] } else { vec!["attrs".to_string()] }, "{i}");
        } else {
            assert!(lines.is_empty() || lines == ["attrs"], "{i} {lines:?}");
        }
    }
    no_parts(&t);
}

#[test]
fn modes_of_an_archive_are_cut_from_the_first_byte_on() {
    let t = TempTree::new("carry-mode");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    t.dir("out");
    t.file("m.zip", &zip_of(&[Zm { mode: 0o106_777, ..zm("d/f", b"f") }, Zm { mode: 0o040_577, ..zm("d/", b"") }]));
    // the part file already has no more than 0755
    done(&engine, job(Kind::Copy, vec![inside(&t, "m.zip", "")], Some(Far::loc(&t, "out")), Options::default()));
    assert_eq!(t.read("out/d/f"), b"f");
    assert!(breaks.lock().unwrap().is_empty());
    // and what it has at the end: a zip has modes on every system
    t.file("to.zip", &zip_of(&[zm("x", b"")]));
    done(&engine, job(Kind::Copy, vec![inside(&t, "m.zip", "d")], Some(inside(&t, "to.zip", "")), Options::default()));
    let mode = |member: &str| {
        let (p, path) = provider(&engine, &inside(&t, "to.zip", member));
        p.stat(&path, false, &Control::new()).unwrap().stat.unwrap().mode.unwrap()
    };
    assert_eq!((mode("d/f"), mode("d")), (0o100_755, 0o040_755));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = |rel: &str| fs::metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777;
        assert_eq!((mode("out/d/f"), mode("out/d")), (0o755, 0o755));
    }
}

/// The tree of an archive has no set-id bits, so the cut in the job is a
/// second one. It is there for a provider that is not trusted and has them.
#[cfg(unix)]
#[test]
fn a_place_that_is_not_trusted_gives_no_set_id_bit() {
    use std::os::unix::fs::PermissionsExt;
    let t = TempTree::new("carry-setid");
    let engine = Engine::new();
    let (_, breaks) = Far::install_seams(&engine);
    let all = opts(&[("keep_setid", Value::Bool(true)), ("keep_owner", Value::Bool(true)), ("keep_mode", Value::Bool(true))]);
    t.dir("src/d");
    t.file("src/d/f", b"#!");
    for rel in ["src/d/f", "src/d", "src"] {
        fs::set_permissions(t.native(rel), fs::Permissions::from_mode(0o7777)).unwrap();
    }
    let modes = |out: &str| ["src", "src/d", "src/d/f"].map(|rel| fs::metadata(t.native(&format!("{out}/{rel}"))).unwrap().permissions().mode() & 0o7777);
    t.dir("kept");
    done(&engine, job(Kind::Copy, vec![Far::loc(&t, "src")], Some(loc(&t, "kept")), all.clone()));
    // the options do keep them from a place that is trusted
    assert_eq!(modes("kept"), [0o7777; 3]);
    breaks.lock().unwrap().push("untrusted");
    t.dir("cut");
    done(&engine, job(Kind::Copy, vec![Far::loc(&t, "src")], Some(loc(&t, "cut")), all));
    assert_eq!(modes("cut"), [0o755; 3]);
}

#[test]
fn a_read_only_zip_is_not_changed() {
    let t = TempTree::new("carry-ro");
    let engine = Engine::new();
    t.file("r.zip", &zip_of(&[zm("a", b"a")]));
    t.file("new", b"new");
    let before = t.read("r.zip");
    assert!(facts(&engine, &inside(&t, "r.zip", "")).changeable);
    let mut perms = fs::metadata(t.native("r.zip")).unwrap().permissions();
    perms.set_readonly(true);
    fs::set_permissions(t.native("r.zip"), perms).unwrap();
    // it is said before anybody tries, also of a tree that is kept
    assert!(!facts(&engine, &inside(&t, "r.zip", "")).changeable);
    let work = [
        job(Kind::Copy, vec![loc(&t, "new")], Some(inside(&t, "r.zip", "")), quiet()),
        job(Kind::Delete, vec![inside(&t, "r.zip", "a")], None, quiet()),
    ];
    for s in work {
        let steps = Arc::new(AtomicUsize::new(0));
        let n = steps.clone();
        let id = engine
            .jobs
            .submit(seamed(s, move |_, at, _| {
                n.fetch_add(usize::from(at == "chunk" || at == "archive"), Ordering::SeqCst);
            }))
            .unwrap();
        let s = end(&engine, id);
        let mut codes = log(&engine, id);
        codes.extend(s.error.map(|e| e.code.as_str().to_string()));
        codes.dedup();
        assert_eq!(codes, ["permission"]);
        // before anything is written
        assert_eq!(steps.load(Ordering::SeqCst), 0);
        assert!(t.read("r.zip") == before);
    }
    no_parts(&t);
}

#[test]
fn names_that_are_no_text() {
    let t = TempTree::new("carry-names");
    let engine = Engine::new();
    t.dir("out");
    let list = [tm(b"d/a\xff", b'0', b"", b"1", None), tm(b"d/a\xfe", b'0', b"", b"2", None), tm(b"d/b", b'0', b"", b"3", None)];
    t.file("n.tar", &tar_of(&list));
    let (s, lines) = copied(&engine, inside(&t, "n.tar", ""), loc(&t, "out"));
    assert_eq!(s.state, State::Done);
    if cfg!(windows) {
        // two names that fall together: the second one is a twin
        assert_eq!(lines, [TWIN]);
        assert_eq!(tree(&t, "out"), ["d/", "d/a\u{fffd}", "d/b"]);
        assert_eq!(t.read("out/d/a\u{fffd}"), b"1");
        // a name of this machine may have half a character, and stays
        let half = crate::archive::tests::list(&engine, &inside(&t, "n.tar", "d")).unwrap().remove(0).name;
        let p = crate::local::LocalProvider::new();
        let dir = p.open_dir(&t.path("out"), true, &Control::new()).unwrap().unwrap();
        assert!(dir.check_name(&half).is_ok());
        assert_eq!(dir.fit_name(half.clone()), Text::from("a\u{fffd}"));
        // a link to it leads to the name it has here
        let mut link = Text::from("../");
        link.push(&half);
        assert_eq!(safe_link(&link, 1, &*dir), Some(Text::from("..\\a\u{fffd}")));
    } else {
        assert!(lines.is_empty(), "{lines:?}");
        assert_eq!(tree(&t, "out").len(), 4);
    }
}

/// Windows takes any 16-bit units for a name. Such a file is copied and
/// moved as it is, and two of them stay two.
#[cfg(windows)]
#[test]
fn a_local_name_with_half_a_character_is_kept() {
    let t = TempTree::new("carry-half");
    let engine = Engine::new();
    let name = |unit: u32| Text::from_code_points([u32::from(b'x'), unit, u32::from(b'.'), u32::from(b't')]);
    let at = |rel: &str, name: &Text| {
        let mut path = t.path(rel);
        path.push_str("\\");
        path.push(name);
        path
    };
    let list = |rel: &str| {
        let p = crate::local::LocalProvider::new();
        let mut out = Vec::new();
        p.list(&t.path(rel), &Control::new(), &mut |e| {
            out.push(e.name.clone());
            Ok(())
        })
        .unwrap();
        out.sort();
        out
    };
    let mut both = vec![name(0xDC80), name(0xDC81)];
    both.sort();
    t.dir("src/sub");
    for (i, n) in both.iter().enumerate() {
        for rel in ["src", "src/sub"] {
            fs::write(crate::local::native(&at(rel, n)).unwrap(), [i as u8]).unwrap();
        }
    }
    let content = |rel: &str| both.iter().map(|n| fs::read(crate::local::native(&at(rel, n)).unwrap()).unwrap()).collect::<Vec<_>>();
    let files = || both.iter().map(|n| Location::local(&at("src", n)).unwrap()).collect::<Vec<_>>();
    let clean = |s: Summary| assert_eq!((s.counters.errors, s.counters.skipped), (0, 0));
    // as sources, and below one
    t.dir("copy");
    clean(done(&engine, job(Kind::Copy, files(), Some(loc(&t, "copy")), Options::default())));
    clean(done(&engine, spec(Kind::Copy, &t, &["src/sub"], Some("copy"), Options::default())));
    assert_eq!((list("copy/sub"), content("copy"), content("copy/sub")), (both.clone(), vec![vec![0], vec![1]], vec![vec![0], vec![1]]));
    // a new name the user gives
    t.dir("named");
    let o = opts(&[("name", Value::Text(name(0xD83D)))]);
    clean(done(&engine, job(Kind::Copy, vec![files().remove(0)], Some(loc(&t, "named")), o)));
    assert_eq!(list("named"), [name(0xD83D)]);
    // moved on the volume, and as between two calls of a rename
    t.dir("moved");
    clean(done(&engine, job(Kind::Move, files(), Some(loc(&t, "moved")), Options::default())));
    assert_eq!((list("moved"), content("moved")), (both.clone(), vec![vec![0], vec![1]]));
    assert_eq!(list("src"), [Text::from("sub")]);
    // but out of an archive they are bytes that are no text
    t.dir("out");
    t.file("h.zip", &zip_of(&[zm("d/ok", b"")]));
    clean(done(&engine, job(Kind::Copy, vec![Location::local(&at("moved", &both[0])).unwrap()], Some(inside(&t, "h.zip", "d")), Options::default())));
    clean(done(&engine, job(Kind::Copy, vec![inside(&t, "h.zip", "d")], Some(loc(&t, "out")), Options::default())));
    assert_eq!(tree(&t, "out"), ["d/", "d/ok", "d/x\u{fffd}.t"]);
}

/// The text of a link has names of this system only: on Windows a device
/// or a stream is none, and no link is tried.
#[cfg(windows)]
#[test]
fn a_link_does_not_lead_to_a_device() {
    let t = TempTree::new("carry-device");
    let engine = Engine::new();
    t.dir("out");
    let link = |name: &str, to: &str| Zm { mode: 0o120_777, ..zm(name, to.as_bytes()) };
    t.file("l.zip", &zip_of(&[link("d/1", "NUL"), link("d/2", "x/con.txt"), link("d/3", "f:stream"), link("d/4", "../d/end."), zm("d/ok", b"")]));
    let (s, lines) = copied(&engine, inside(&t, "l.zip", ""), loc(&t, "out"));
    assert_eq!((s.state, lines), (State::Done, vec![UNSAFE_LINK.to_string(); 4]));
    assert_eq!(tree(&t, "out"), ["d/", "d/ok"]);
}

// ---------------------------------------------------------------------------
// before and while a job unpacks
// ---------------------------------------------------------------------------

#[test]
fn hard_links_to_a_large_member_are_asked_about() {
    let t = TempTree::new("carry-hard");
    let engine = Engine::new();
    t.dir("out");
    let size = 1u64 << 20;
    let with = |links: u64| {
        let mut list = vec![tm(b"d/data", b'0', b"", &noise(size as usize), None)];
        list.extend((0..links).map(|i| tm(format!("l/{i}").as_bytes(), b'1', b"d/data", b"", None)));
        tar_of(&list)
    };
    t.file("h.tar", &with(300));
    assert!(t.read("h.tar").len() < 5 << 18);
    let some: Vec<Location> = (0..150).map(|i| inside(&t, "h.tar", &format!("l/{i}"))).collect();
    let all = |file: &str| vec![inside(&t, file, "")];
    for (sources, files) in [(all("h.tar"), 301), (vec![inside(&t, "h.tar", "l")], 300), (some, 150)] {
        let id = engine.jobs.submit(job(Kind::Copy, sources, Some(loc(&t, "out")), Options::default())).unwrap();
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str(), q.dst_size), ("unpack", RATIO, Some(files * size)));
        assert!((size..size + (1 << 18)).contains(&q.src_size.unwrap()), "{:?}", q.src_size);
        assert!(engine.jobs.answer(id, q.id, "cancel", false, None).unwrap());
        assert_eq!(end(&engine, id).state, State::Cancelled);
        assert!(tree(&t, "out").is_empty());
    }
    // a few are no reason to ask, and are whole copies
    t.file("few.tar", &with(3));
    done(&engine, job(Kind::Copy, all("few.tar"), Some(loc(&t, "out")), Options::default()));
    assert!(t.read("out/l/2") == noise(size as usize));
}

/// Folders `d0` to `d<levels - 1>` of `each` links to the next one, and the
/// member `f` in the last.
fn levels(levels: usize, each: usize, f: &[u8]) -> Vec<Vec<u8>> {
    let mut list = vec![tm(format!("d{levels}/f").as_bytes(), b'0', b"", f, None)];
    for level in 0..levels {
        list.extend((0..each).map(|i| tm(format!("d{level}/l{i}").as_bytes(), b'2', format!("../d{}", level + 1).as_bytes(), b"", None)));
    }
    list
}

fn following(more: &[(&str, Value)]) -> Options {
    let mut all = vec![("follow_links", Value::Bool(true)), ("errors", word("skip"))];
    all.extend(more.iter().cloned());
    opts(&all)
}

#[test]
fn links_to_a_folder_are_asked_about_every_time() {
    let t = TempTree::new("carry-follow");
    let engine = Engine::new();
    t.dir("out");
    let size = 2u64 << 20;
    let mut list = vec![tm(b"d/data", b'0', b"", &noise(size as usize), None)];
    list.extend((0..200).map(|i| tm(format!("links/{i}").as_bytes(), b'2', b"../d", b"", None)));
    t.file("g.tar", &tar_of(&list));
    for (member, times) in [("", 201), ("links", 200)] {
        let run = |more: &[(&str, Value)]| engine.jobs.submit(job(Kind::Copy, vec![inside(&t, "g.tar", member)], Some(loc(&t, "out")), following(more))).unwrap();
        let id = run(&[]);
        let q = asked(&engine, id);
        assert_eq!((q.kind, q.code.as_str(), q.dst_size), ("unpack", RATIO, Some(times * size)));
        assert!((size..size + (1 << 18)).contains(&q.src_size.unwrap()), "{:?}", q.src_size);
        assert!(engine.jobs.answer(id, q.id, "cancel", false, None).unwrap());
        assert_eq!(end(&engine, id).state, State::Cancelled);
        let s = end(&engine, run(&[("ratio", word("cancel"))]));
        assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Other(RATIO))));
        assert!(tree(&t, "out").is_empty());
    }
    // three levels of ten: a thousand files of one
    t.file("pow.tar", &tar_of(&levels(3, 10, &noise(1 << 20))));
    let o = following(&[("max_unpacked", Value::Int(300 << 20)), ("ratio", word("continue"))]);
    let id = engine.jobs.submit(job(Kind::Copy, vec![inside(&t, "pow.tar", "d0")], Some(loc(&t, "out")), o)).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Limit)));
    assert_eq!((s.counters.files_done, s.counters.bytes_done), (0, 0));
    assert!(tree(&t, "out").is_empty());
}

/// What the facts say with `follow` is what a copy with `follow_links`
/// writes, also where links lead in a circle, up, or nowhere.
#[test]
fn the_facts_are_what_the_copy_writes() {
    let t = TempTree::new("carry-exact");
    let engine = Engine::new();
    let link = |name: &str, to: &str| tm(name.as_bytes(), b'2', to.as_bytes(), b"", None);
    let file = |name: &str, len: usize| tm(name.as_bytes(), b'0', b"", &noise(len), None);
    let shapes = vec![
        file("d/data", 1000),
        tm(b"d/hard", b'1', b"d/data", b"", None),
        file("d/sub/x", 7),
        link("a/1", "../d/data"),
        link("a/2", "../d"),
        link("a/3", "../d"),
        link("a/up", ".."),
        link("b/self", "."),
        link("b/x", "../a/up/d"),
        link("c/nowhere", "gone"),
        link("c/out", "../../d"),
        link("c/chain", "../a/2"),
        link("c/ring1", "ring2"),
        link("c/ring2", "ring1"),
        link("top", "a/3/sub"),
        link("one", "d/sub/x"),
        file("two", 30),
    ];
    t.file("shapes.tar", &tar_of(&shapes));
    t.file("plain.tar", &tar_of(&levels(3, 4, b"12345")));
    // one level more than a job goes down, and then some
    let mut deep: Vec<Vec<u8>> = (0..205).map(|i| file(&format!("d{i}/f"), 3)).collect();
    deep.extend((0..204).map(|i| link(&format!("d{i}/n"), &format!("../d{}", i + 1))));
    t.file("deep.tar", &tar_of(&deep));
    let cases = [
        ("shapes.tar", vec![""]),
        ("shapes.tar", vec!["a"]),
        ("shapes.tar", vec!["b", "c"]),
        ("shapes.tar", vec!["a/2", "d", "a/up", "one", "two", "one"]),
        ("plain.tar", vec!["d0"]),
        ("plain.tar", vec![""]),
        ("deep.tar", vec!["d0"]),
        ("deep.tar", vec!["d3"]),
    ];
    for (i, (name, places)) in cases.iter().enumerate() {
        let from: Vec<Location> = places.iter().map(|m| inside(&t, name, m)).collect();
        let paths: Vec<Text> = from.iter().map(|at| provider(&engine, at).1).collect();
        let f = provider(&engine, &from[0]).0.archive(&paths, true, &Control::new()).unwrap().unwrap();
        let out = format!("out{i}");
        t.dir(&out);
        let o = following(&[("ratio", word("continue")), ("exists", word("rename"))]);
        let s = done(&engine, job(Kind::Copy, from, Some(loc(&t, &out)), o));
        assert_eq!((f.files, f.bytes), (s.counters.files_done, s.counters.bytes_done), "{name} {places:?}");
        assert!(f.bytes > 0);
        let folders = tree(&t, &out).iter().filter(|n| n.ends_with('/')).count() as u64;
        // a place that was asked about is not counted itself
        let own = places.iter().filter(|m| ["a", "b", "c", "d", "a/2", "a/up", "d0", "d3"].contains(m)).count() as u64;
        assert_eq!(f.folders + own, folders, "{name} {places:?}");
    }
}

/// The look at the sources before the first question does not go to the
/// archive file for each of them.
#[test]
fn many_sources_are_looked_at_with_few_opens() {
    let t = TempTree::new("carry-looks");
    let engine = Engine::new();
    let opens = Far::install_opens(&engine);
    t.dir("out");
    t.file("m.zip", &zip_of(&(0..200).map(|i| zm(&format!("d{}/f{i:03}", i % 2), b"data")).collect::<Vec<_>>()));
    let folder = enter(&Far::archive(&t, "m.zip"), by_format("zip").unwrap());
    let mut names: Vec<(usize, String)> = (0..200).map(|i| (i % 2, format!("f{i:03}"))).collect();
    names.sort();
    let from: Vec<Location> = names.iter().map(|(d, n)| folder.join(&Text::from(format!("d{d}").as_str())).unwrap().join(&Text::from(n.as_str())).unwrap()).collect();
    // it ends when the look is over
    let id = engine.jobs.submit(job(Kind::Copy, from, Some(loc(&t, "out")), opts(&[("max_unpacked", Value::Int(799))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!(s.error.map(|e| e.code), Some(Code::Limit));
    assert!(tree(&t, "out").is_empty());
    let calls = opens.calls.load(Ordering::SeqCst);
    assert!(calls <= 12, "{calls}");
}

#[test]
fn a_cut_archive_ends_its_job() {
    let t = TempTree::new("carry-cut");
    let engine = Engine::new();
    t.dir("out");
    t.file("cut.tar.xz", &unhex(CUT));
    let (s, lines) = copied(&engine, inside(&t, "cut.tar.xz", ""), loc(&t, "out"));
    assert_eq!(s.state, State::Done);
    assert!(!lines.is_empty() && lines.iter().all(|c| c == "corrupt"), "{lines:?}");
    assert!(tree(&t, "out").is_empty());
}

/// Links to folders that are followed: a small archive with any number of
/// paths. The count that comes first ends, and so does the copy.
#[test]
fn paths_through_links_are_counted() {
    let t = TempTree::new("carry-paths");
    let engine = Engine::new();
    t.dir("out");
    let link = |name: String, to: String| Zm { mode: 0o120_777, ..zm(&name, to.as_bytes()) };
    let mut list = vec![zm("d9/f", b"")];
    for level in 0..9 {
        list.extend((0..10).map(|i| link(format!("d{level}/l{i}"), format!("../d{}", level + 1))));
    }
    t.file("p.zip", &zip_of(&list));
    // the longest count, whatever the copy does
    let run = |most: u64, seam: bool| {
        let o = opts(&[("follow_links", Value::Bool(true)), ("errors", word("skip")), ("ratio", word("continue"))]);
        let mut s = job(Kind::Copy, vec![inside(&t, "p.zip", "d0")], Some(loc(&t, "out")), o);
        s.most_taken = Some(most);
        let s = if seam { seamed(s, |job, at, _| if at == "enter" { job.ctl.cancel() }) } else { s };
        let id = engine.jobs.submit(s).unwrap();
        end(&engine, id)
    };
    // cancelled at the first folder that is copied: the count was over
    assert_eq!(run(1000, true).state, State::Cancelled);
    let s = run(100, false);
    assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Limit)));
    assert!(tree(&t, "out").len() <= 101);
}

// ---------------------------------------------------------------------------
// changes to a zip
// ---------------------------------------------------------------------------

/// The bytes of a member that was given up are not in the new file.
#[test]
fn a_member_that_is_given_up_takes_no_room() {
    let t = TempTree::new("carry-room");
    let engine = Engine::new();
    let (failing, _) = Far::install_seams(&engine);
    t.file("one", &noise(100_000));
    t.file("long", &noise(4 << 20));
    t.file("two", b"two");
    for (file, format) in [("a.zip", "zip"), ("a.tar", "tar")] {
        let o = || opts(&[("errors", word("skip")), ("format", word(format))]);
        let from = |names: &[&str]| names.iter().map(|n| Far::loc(&t, n)).collect::<Vec<_>>();
        done(&engine, job(Kind::Pack, from(&["one", "two"]), Some(loc(&t, "want")), o()));
        let (counter, chunks) = (failing.clone(), Arc::new(AtomicUsize::new(0)));
        let s = seamed(job(Kind::Pack, from(&["one", "long", "two"]), Some(loc(&t, file)), o()), move |_, at, path| {
            // some megabytes of the long one are written
            if at == "chunk" && path.to_string_lossy().ends_with("long") && chunks.fetch_add(1, Ordering::SeqCst) == 2 {
                counter.store(1, Ordering::SeqCst);
            }
        });
        let id = engine.jobs.submit(s).unwrap();
        assert_eq!(end(&engine, id).counters.errors, 1);
        assert_eq!(t.read(file).len(), t.read("want").len(), "{file}");
        assert_eq!(read(&engine, &inside(&t, file, "two")).unwrap(), b"two");
        fs::remove_file(t.native("want")).unwrap();
    }
}

/// The zip becomes a link to itself while it is changed: the link stays.
#[cfg(unix)]
#[test]
fn a_zip_that_became_a_link_is_not_replaced() {
    let t = TempTree::new("carry-swap");
    let engine = Engine::new();
    t.file("z.zip", &zip_of(&[zm("a", b"a")]));
    t.file("new", b"new");
    let before = t.read("z.zip");
    let (file, real) = (t.native("z.zip"), t.native("real.zip"));
    let s = seamed(job(Kind::Copy, vec![loc(&t, "new")], Some(inside(&t, "z.zip", "")), quiet()), move |_, at, _| {
        if at == "archive" {
            fs::rename(&file, &real).unwrap();
            std::os::unix::fs::symlink("real.zip", &file).unwrap();
        }
    });
    let id = engine.jobs.submit(s).unwrap();
    assert_eq!(end(&engine, id).error.unwrap().code.as_str(), CHANGED);
    assert!(fs::symlink_metadata(t.native("z.zip")).unwrap().file_type().is_symlink());
    assert!(t.read("real.zip") == before);
    no_parts(&t);
}

//! Tests of jobs that read, change and make archives.

use std::fs;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;

use super::*;
use crate::archive::tests::{gzip, inside, read, tar_of, tm, zip_of, zip_with, zm, Zm};
use crate::archive::{self, by_format};

const FORMATS: [(&str, &str); 3] = [("a.zip", "zip"), ("a.tar", "tar"), ("a.tar.gz", "tar.gz")];

pub(super) fn job(kind: Kind, sources: Vec<Location>, dest: Option<Location>, options: Options) -> Spec {
    Spec::new(kind, sources, dest, options)
}

pub(super) fn quiet() -> Options {
    opts(&[("exists", word("overwrite")), ("errors", word("skip")), ("no_trash", word("delete"))])
}

/// Every member of the archive, sorted, folders with a `/`.
pub(super) fn members(engine: &Engine, t: &TempTree, file: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut todo = vec![(inside(t, file, ""), String::new())];
    while let Some((at, prefix)) = todo.pop() {
        let (p, path) = engine.shared().resolve(&at).unwrap();
        p.list(&path, &Control::new(), &mut |e| {
            let name = format!("{prefix}{}", e.name.to_string_lossy());
            if is_real_folder(&e) {
                out.push(format!("{name}/"));
                todo.push((at.join(&e.name).unwrap(), format!("{name}/")));
            } else {
                out.push(name);
            }
            Ok(())
        })
        .unwrap();
    }
    out.sort();
    out
}

pub(super) fn no_parts(t: &TempTree) {
    let left: Vec<String> = tree(t, "").into_iter().filter(|n| n.contains(".connav-")).collect();
    assert!(left.is_empty(), "{left:?}");
}

pub(super) fn noise(n: usize) -> Vec<u8> {
    let mut x = 77u32;
    (0..n)
        .map(|_| {
            x = x.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            (x >> 16) as u8
        })
        .collect()
}

fn sample(t: &TempTree) {
    t.dir("src/empty");
    t.dir("src/sub/deep");
    t.file("src/a.txt", b"alpha alpha alpha alpha alpha");
    t.file("src/zero", b"");
    t.file("src/noise.bin", &noise(40_000));
    t.file("src/big.bin", &noise(700_000).iter().map(|b| b & 7).cycle().take(3_500_000).collect::<Vec<u8>>());
    t.file("src/sub/\u{e4}rger \u{4e2d}!.txt", b"names");
    t.file(&format!("src/sub/deep/{}", "n".repeat(180)), b"long");
    set_mtime(t, "src/a.txt", 1_500_000_001_000_000_000);
    set_mtime(t, "src/sub", 1_400_000_000_000_000_000);
}

#[test]
fn what_is_packed_comes_out_again() {
    let t = TempTree::new("arc-round");
    sample(&t);
    let engine = Engine::new();
    for (file, format) in FORMATS {
        let s = done(&engine, spec(Kind::Pack, &t, &["src"], Some(file), Options::default()));
        assert_eq!((s.counters.files_done, s.counters.files_total, s.counters.errors), (6, Some(6), 0));
        assert_eq!(s.counters.bytes_done, s.counters.bytes_total.unwrap());
        no_parts(&t);
        let out = format!("out-{format}");
        t.dir(&out);
        // the archive's own folder stands for what is in it
        let s = done(&engine, job(Kind::Copy, vec![inside(&t, file, "")], Some(loc(&t, &out)), Options::default()));
        assert_eq!((s.counters.files_done, s.counters.errors), (6, 0));
        let copy = format!("{out}/src");
        assert_eq!(tree(&t, &copy), tree(&t, "src"));
        for name in tree(&t, "src").iter().filter(|n| !n.ends_with('/')) {
            assert!(t.read(&format!("src/{name}")) == t.read(&format!("{copy}/{name}")), "{format} {name}");
        }
        assert_eq!(mtime_ns(&t, &format!("{copy}/a.txt")), 1_500_000_001_000_000_000);
        assert_eq!(mtime_ns(&t, &format!("{copy}/sub")), 1_400_000_000_000_000_000);
    }
    // stored, and with the format named instead of the file name
    let o = opts(&[("format", word("zip")), ("level", Value::Int(0))]);
    done(&engine, spec(Kind::Pack, &t, &["src/a.txt", "src/big.bin"], Some("plain.dat"), o));
    assert!(t.read("plain.dat").len() > 3_500_000);
    let file = Location::local(&t.path("plain.dat")).unwrap();
    let at = archive::enter(&file, by_format("zip").unwrap());
    assert!(read(&engine, &at.join(&Text::from("big.bin")).unwrap()).unwrap() == t.read("src/big.bin"));
}

#[cfg(unix)]
#[test]
fn links_and_modes_of_unix() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    let t = TempTree::new("arc-modes");
    t.dir("src/d");
    t.file("src/run", b"#!");
    fs::set_permissions(t.native("src/run"), fs::Permissions::from_mode(0o4750)).unwrap();
    fs::set_permissions(t.native("src/d"), fs::Permissions::from_mode(0o700)).unwrap();
    symlink("../run", t.native("src/d/up")).unwrap();
    symlink("/etc/passwd", t.native("src/abs")).unwrap();
    let engine = Engine::new();
    for (file, _) in FORMATS {
        done(&engine, spec(Kind::Pack, &t, &["src"], Some(file), Options::default()));
        let out = format!("{file}.out");
        t.dir(&out);
        let id = engine.jobs.submit(job(Kind::Copy, vec![inside(&t, file, "src")], Some(loc(&t, &out)), quiet())).unwrap();
        assert_eq!(end(&engine, id).counters.errors, 1);
        assert_eq!(log(&engine, id), [UNSAFE_LINK]);
        let mode = |rel: &str| fs::symlink_metadata(t.native(&format!("{out}/src/{rel}"))).unwrap().permissions().mode() & 0o7777;
        assert_eq!((mode("run"), mode("d")), (0o750, 0o700));
        assert_eq!(fs::read_link(t.native(&format!("{out}/src/d/up"))).unwrap().to_str(), Some("../run"));
        assert!(fs::symlink_metadata(t.native(&format!("{out}/src/abs"))).is_err());
    }
}

/// Whatever the options say, what comes out of an archive runs as nobody
/// else, belongs to who unpacks it, and is not for others to write.
#[cfg(unix)]
#[test]
fn no_set_id_bit_comes_out_of_an_archive() {
    use std::os::unix::fs::MetadataExt;
    let t = TempTree::new("arc-setid");
    let engine = Engine::new();
    let me = fs::metadata(t.native("")).unwrap().uid();
    let owner = format!("{me:07o}");
    let mut head = tm(b"run", b'0', b"", b"#!", None);
    head[100..107].copy_from_slice(b"0007777");
    head[108..115].copy_from_slice(owner.as_bytes());
    let mut folder = tm(b"dir", b'5', b"", b"", None);
    folder[100..107].copy_from_slice(b"0007777");
    folder[108..115].copy_from_slice(owner.as_bytes());
    for h in [&mut head, &mut folder] {
        h[148..156].fill(b' ');
        let sum: u32 = h[..512].iter().map(|&b| u32::from(b)).sum();
        h[148..155].copy_from_slice(format!("{sum:06o}\0").as_bytes());
    }
    t.file("s.tar", &tar_of(&[head, folder]));
    t.file("s.zip", &zip_of(&[Zm { mode: 0o107_777, ..zm("run", b"#!") }, Zm { mode: 0o047_777, ..zm("dir/", b"") }]));
    for file in ["s.tar", "s.zip"] {
        // every set of the options that keep something
        let keep = ["keep_setid", "keep_owner", "keep_mode", "keep_times"];
        for set in 0..1 << keep.len() {
            let out = format!("{file}.{set}");
            t.dir(&out);
            let o: Vec<(&str, Value)> = keep.iter().enumerate().map(|(i, k)| (*k, Value::Bool(set >> i & 1 != 0))).collect();
            done(&engine, job(Kind::Copy, vec![inside(&t, file, "")], Some(loc(&t, &out)), opts(&o)));
            for name in ["run", "dir"] {
                let meta = fs::metadata(t.native(&format!("{out}/{name}"))).unwrap();
                assert_eq!((meta.mode() & 0o7022, meta.uid()), (0, me), "{file} {name} {set}");
                if set & 4 != 0 {
                    assert_eq!(meta.mode() & 0o7777, 0o755, "{file} {name} {set}");
                }
            }
        }
    }
}

#[test]
fn a_zip_is_changed() {
    let t = TempTree::new("arc-change");
    t.file("new.txt", b"brand new");
    t.dir("more/x");
    t.file("more/x/y", b"y");
    let crypt = Zm { flags: 1 | 8, ..zm("dir/crypt", b"ciphertext of it") };
    // what is put after the data when the sizes are behind
    let mut file = b"front program ".to_vec();
    file.extend(zip_with(&[zm("dir/a", b"old a"), Zm { deflate: true, ..zm("dir/b", &[7; 5000]) }, zm("../odd", b"kept"), crypt, zm("only/one", b"1")], b"a comment", |_| {}));
    t.file("c.zip", &file);
    let engine = Engine::new();
    // replace one, add one and a folder
    let o = opts(&[("exists", word("overwrite")), ("name", word("a"))]);
    done(&engine, job(Kind::Copy, vec![loc(&t, "new.txt")], Some(inside(&t, "c.zip", "dir")), o));
    done(&engine, job(Kind::Copy, vec![loc(&t, "new.txt"), loc(&t, "more")], Some(inside(&t, "c.zip", "")), Options::default()));
    assert_eq!(members(&engine, &t, "c.zip"), ["dir/", "dir/a", "dir/b", "dir/crypt", "more/", "more/x/", "more/x/y", "new.txt", "only/", "only/one"]);
    assert_eq!(read(&engine, &inside(&t, "c.zip", "dir/a")).unwrap(), b"brand new");
    assert_eq!(read(&engine, &inside(&t, "c.zip", "dir/b")).unwrap(), [7; 5000]);
    // remove: the folder that only names told of stays, empty
    let s = done(&engine, job(Kind::Delete, vec![inside(&t, "c.zip", "only/one"), inside(&t, "c.zip", "more")], None, quiet()));
    assert_eq!(s.counters.errors, 0);
    // make folders, move inside, change a mode and a time
    done(&engine, job(Kind::Mkdir, vec![inside(&t, "c.zip", "m/n/o"), inside(&t, "c.zip", "m/p")], None, Options::default()));
    done(&engine, job(Kind::Move, vec![inside(&t, "c.zip", "dir")], Some(inside(&t, "c.zip", "m")), Options::default()));
    let o = opts(&[("mode", Value::Int(0o600)), ("mtime_ns", Value::Int(1_600_000_000_000_000_000))]);
    done(&engine, job(Kind::Attrs, vec![inside(&t, "c.zip", "m/dir/b")], None, o));
    assert_eq!(members(&engine, &t, "c.zip"), ["m/", "m/dir/", "m/dir/a", "m/dir/b", "m/dir/crypt", "m/n/", "m/n/o/", "m/p/", "new.txt", "only/"]);
    assert_eq!(read(&engine, &inside(&t, "c.zip", "m/dir/b")).unwrap(), [7; 5000]);
    let (p, path) = engine.shared().resolve(&inside(&t, "c.zip", "m/dir/b")).unwrap();
    let st = p.stat(&path, false, &Control::new()).unwrap().stat.unwrap();
    assert_eq!((st.mode, st.mtime_ns), (Some(0o100_600), Some(1_600_000_000_000_000_000)));
    // what the job did not touch is there: in front, at the end, the
    // member that is not shown and the encrypted bytes
    let now = t.read("c.zip");
    assert!(now.starts_with(b"front program PK") && now.ends_with(b"a comment"));
    let has = |what: &[u8]| now.windows(what.len()).any(|w| w == what);
    assert!(has(b"../odd") && has(b"kept") && has(b"ciphertext of it") && !has(b"old a"));
    let (p, path) = engine.shared().resolve(&inside(&t, "c.zip", "")).unwrap();
    assert_eq!(p.archive(&[path], false, &Control::new()).unwrap().unwrap().left_out_count, 1);
    no_parts(&t);
    // the calls of the provider each write the archive once
    let (p, path) = engine.shared().resolve(&inside(&t, "c.zip", "new.txt")).unwrap();
    let ctl = Control::new();
    p.remove(&path, &ctl).unwrap();
    let mut w = p.open_write(&path, &WriteOptions::default(), &ctl).unwrap();
    w.write(b"again").unwrap();
    w.commit(&Attrs::default()).unwrap();
    assert_eq!(p.open_write(&path, &WriteOptions::default(), &ctl).err().unwrap().code, Code::Exists);
    assert_eq!(read(&engine, &inside(&t, "c.zip", "new.txt")).unwrap(), b"again");
}

#[test]
fn a_change_that_fails_leaves_the_old_archive() {
    let t = TempTree::new("arc-fail");
    let engine = Engine::new();
    t.file("new", &noise(3_000_000));
    let good = zip_of(&[zm("a", &noise(3 << 20)), zm("b", b"bb")]);
    t.file("f.zip", &good);
    let into = || job(Kind::Copy, vec![loc(&t, "new")], Some(inside(&t, "f.zip", "")), quiet());
    // cancelled while the new member is written, while the old ones are
    // copied, and right before
    for (point, nth) in [("chunk", 1), ("archived", 1), ("archive", 0)] {
        let hits = Arc::new(AtomicUsize::new(0));
        let seen = hits.clone();
        let id = engine
            .jobs
            .submit(seamed(into(), move |job, at, _| {
                if at == point && seen.fetch_add(1, Ordering::SeqCst) == nth {
                    job.ctl.cancel();
                }
            }))
            .unwrap();
        assert_eq!(end(&engine, id).state, State::Cancelled, "{point}");
        assert!(hits.load(Ordering::SeqCst) > nth, "{point}");
        assert!(t.read("f.zip") == good, "{point}");
        no_parts(&t);
    }
    // a member that cannot be copied over
    let mut broken = good.clone();
    let at = good.windows(5).rposition(|w| w == b"PK\x03\x04\x14").unwrap();
    broken[at] = b'X';
    t.file("f.zip", &broken);
    let id = engine.jobs.submit(into()).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Corrupt)));
    assert!(t.read("f.zip") == broken);
    no_parts(&t);
    // without that member the rest can be written
    done(&engine, job(Kind::Delete, vec![inside(&t, "f.zip", "b")], None, quiet()));
    assert_eq!(members(&engine, &t, "f.zip"), ["a"]);
    // somebody else wrote the archive meanwhile: theirs stays
    t.file("f.zip", &good);
    let theirs = zip_of(&[zm("theirs", b"theirs")]);
    let (path, bytes) = (t.native("f.zip"), theirs.clone());
    let s = seamed(into(), move |_, at, _| {
        if at == "archive" {
            fs::write(&path, &bytes).unwrap();
        }
    });
    let id = engine.jobs.submit(s).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.map(|e| e.code.as_str().to_string())), (State::Failed, Some(CHANGED.to_string())));
    assert!(t.read("f.zip") == theirs);
    no_parts(&t);
    // the same with a new file under the name, while the old one is whole
    // and still open here
    t.file("f.zip", &good);
    t.file("other", &theirs);
    let (from, to) = (t.native("other"), t.native("f.zip"));
    let s = seamed(into(), move |_, at, _| {
        if at == "archive" {
            fs::rename(&from, &to).unwrap();
        }
    });
    let id = engine.jobs.submit(s).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.map(|e| e.code.as_str().to_string())), (State::Failed, Some(CHANGED.to_string())));
    assert!(t.read("f.zip") == theirs);
    no_parts(&t);
}

#[test]
fn cancel_while_packing_and_unpacking() {
    let t = TempTree::new("arc-cancel");
    let engine = Engine::new();
    t.dir("src");
    t.dir("out");
    for i in 0..6 {
        t.file(&format!("src/f{i}"), &noise(900_000));
    }
    t.file("src/long", &noise(5 << 20));
    let stop = |point: &'static str, nth: usize| {
        let hits = AtomicUsize::new(0);
        move |job: &Job, at: &str, _: &Text| {
            if at == point && hits.fetch_add(1, Ordering::SeqCst) == nth {
                job.ctl.cancel();
            }
        }
    };
    for (file, _) in FORMATS {
        t.file(file, b"what was there");
        let id = engine.jobs.submit(seamed(spec(Kind::Pack, &t, &["src"], Some(file), quiet()), stop("chunk", 8))).unwrap();
        assert_eq!(end(&engine, id).state, State::Cancelled);
        assert_eq!(t.read(file), b"what was there");
        no_parts(&t);
        done(&engine, spec(Kind::Pack, &t, &["src"], Some(file), quiet()));
        let unpack = job(Kind::Copy, vec![inside(&t, file, "src/long")], Some(loc(&t, "out")), quiet());
        let id = engine.jobs.submit(seamed(unpack, stop("chunk", 2))).unwrap();
        assert_eq!(end(&engine, id).state, State::Cancelled);
        assert!(tree(&t, "out").is_empty(), "{:?}", tree(&t, "out"));
    }
}

#[test]
fn a_member_that_is_given_up_leaves_no_trace() {
    let t = TempTree::new("arc-skip");
    let engine = Engine::new();
    let (failing, _) = Far::install_seams(&engine);
    t.file("one", &noise(100_000));
    t.file("long", &noise(4 << 20));
    t.file("two", b"two");
    for (file, format) in FORMATS {
        let sources = ["one", "long", "two"].map(|n| Far::loc(&t, n)).to_vec();
        let o = opts(&[("errors", word("skip")), ("format", word(format))]);
        let counter = failing.clone();
        // the reads of the long one fail once its first bytes are written
        let s = seamed(job(Kind::Pack, sources, Some(loc(&t, file)), o), move |_, at, path| {
            if at == "chunk" && path.to_string_lossy().ends_with("long") {
                counter.store(1, Ordering::SeqCst);
            }
        });
        let id = engine.jobs.submit(s).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors), (State::Done, 1), "{file}");
        assert_eq!(members(&engine, &t, file), ["one", "two"], "{file}");
        assert_eq!(read(&engine, &inside(&t, file, "one")).unwrap(), t.read("one"), "{file}");
        assert_eq!(read(&engine, &inside(&t, file, "two")).unwrap(), b"two", "{file}");
    }
}

/// An archive keeps the first 200 names it left out and the number of
/// all: a job that takes it apart counts each as an error, and the log
/// says of each that it was written, with a line for those that have a
/// name.
#[test]
fn every_name_an_archive_left_out_is_counted_in_the_log() {
    let t = TempTree::new("arc-many-out");
    let engine = Engine::new();
    t.dir("out");
    let mut members = vec![zm("good/one.txt", b"one")];
    members.extend((0..300).map(|i| zm(&format!("../escape{i:04}.txt"), b"bad")));
    t.file("m.zip", &zip_of(&members));
    let o = opts(&[("exists", word("skip")), ("errors", word("skip"))]);
    let id = engine.jobs.submit(job(Kind::Copy, vec![inside(&t, "m.zip", "")], Some(loc(&t, "out")), o)).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors, s.counters.skipped), (State::Done, 300, 0));
    assert_eq!((s.log_lines, s.log_written, s.log_kept), (300, [300, 0, 0], [200, 0, 0]));
    let lines = engine.jobs.log(id, 0, usize::MAX).unwrap();
    assert_eq!(lines.len(), 200);
    assert!(lines.iter().all(|l| l.kind == LogKind::Error && l.code == archive::UNSAFE_NAME));
    assert_eq!(lines.iter().map(|l| l.number).collect::<Vec<_>>(), (0..200).collect::<Vec<_>>());
    assert_eq!(tree(&t, "out"), ["good/", "good/one.txt"]);
}

#[test]
fn a_hostile_archive_writes_nothing_outside() {
    let t = TempTree::new("arc-escape");
    let engine = Engine::new();
    t.dir("in/out");
    t.file("secret", b"secret");
    let abs = t.path("secret").to_string_lossy();
    let tar = tar_of(&[
        tm(b"../../escaped", b'0', b"", b"bad", None),
        tm(b"/escaped", b'0', b"", b"bad", None),
        tm(b"up", b'2', b"../..", b"", None),
        tm(b"up/escaped", b'0', b"", b"bad", None),
        tm(b"d/abs", b'2', abs.as_bytes(), b"", None),
        tm(b"d/out", b'2', b"../../secret", b"", None),
        tm(b"d/twist", b'2', b"x/../../../secret", b"", None),
        tm(b"d/dos", b'2', b"..\\..\\secret", b"", None),
        tm(b"d/unc", b'2', b"\\\\.\\x", b"", None),
        tm(b"dev", b'4', b"", b"", None),
        tm(b"fine", b'0', b"", b"ok", None),
    ]);
    t.file("h.tar", &tar);
    t.file("h.tar.gz", &gzip(&tar));
    for file in ["h.tar", "h.tar.gz"] {
        let before: Vec<String> = tree(&t, "").into_iter().filter(|n| !n.starts_with("in/out/")).collect();
        let id = engine.jobs.submit(job(Kind::Copy, vec![inside(&t, file, "")], Some(loc(&t, "in/out")), quiet())).unwrap();
        let s = end(&engine, id);
        assert_eq!(s.state, State::Done);
        let lines = log(&engine, id);
        let of = |c: &str| lines.iter().filter(|l| *l == c).count();
        assert_eq!((of(archive::UNSAFE_NAME), of(archive::NAME_CLASH), of(UNSAFE_LINK), of(SPECIAL_FILE)), (2, 1, 6, 1), "{lines:?}");
        assert_eq!(s.counters.errors, 9);
        assert_eq!(tree(&t, "in/out"), ["d/", "fine"]);
        let after: Vec<String> = tree(&t, "").into_iter().filter(|n| !n.starts_with("in/out/")).collect();
        assert_eq!(before, after);
        #[cfg(unix)]
        {
            // the head says 04755 for user 1000: nothing of that but 0755
            use std::os::unix::fs::MetadataExt;
            let meta = fs::metadata(t.native("in/out/fine")).unwrap();
            assert_eq!((meta.mode() & 0o7777, meta.uid()), (0o755, fs::metadata(t.native("secret")).unwrap().uid()));
        }
    }
    assert_eq!(t.read("secret"), b"secret");
}

#[cfg(windows)]
#[test]
fn names_windows_does_not_take() {
    let t = TempTree::new("arc-winnames");
    let engine = Engine::new();
    t.dir("out");
    t.file("w.zip", &zip_of(&[zm("d/NUL", b"x"), zm("d/a:stream", b"x"), zm("d/b\\c", b"x"), zm("d/end.", b"x"), zm("d/ok", b"ok")]));
    let o = opts(&[("names", word("skip"))]);
    let s = done(&engine, job(Kind::Copy, vec![inside(&t, "w.zip", "d")], Some(loc(&t, "out")), o));
    assert_eq!(s.counters.skipped, 4);
    assert_eq!(tree(&t, "out"), ["d/", "d/ok"]);
}

#[test]
fn an_archive_that_grows_is_asked_about() {
    let t = TempTree::new("arc-ratio");
    let engine = Engine::new();
    t.dir("out");
    let size = 80u64 << 20;
    t.file("r.zip", &zip_of(&[Zm { deflate: true, ..zm("zeros", &vec![0; size as usize]) }]));
    let unpack = |o: Options| job(Kind::Copy, vec![inside(&t, "r.zip", "")], Some(loc(&t, "out")), o);
    let id = engine.jobs.submit(unpack(Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str(), q.dst_size), ("unpack", RATIO, Some(size)));
    assert!(q.src_size.unwrap() < 1 << 20);
    assert!(engine.jobs.answer(id, q.id, "skip", false, None).is_err());
    assert!(engine.jobs.answer(id, q.id, "cancel", false, None).unwrap());
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert!(tree(&t, "out").is_empty());
    let failed = |o: Options| {
        let id = engine.jobs.submit(unpack(o)).unwrap();
        let s = end(&engine, id);
        assert_eq!(s.state, State::Failed);
        assert!(tree(&t, "out").is_empty());
        s.error.unwrap().code.as_str().to_string()
    };
    assert_eq!(failed(opts(&[("ratio", word("cancel"))])), RATIO);
    // more than the limit: no question
    assert_eq!(failed(opts(&[("max_unpacked", Value::Int(i128::from(size) - 1))])), "limit");
    done(&engine, unpack(opts(&[("ratio", word("continue"))])));
    assert_eq!(fs::metadata(t.native("out/zeros")).unwrap().len(), size);
    // links that are followed give the same bytes again and again, which is
    // known before the first byte, for links to a file and to a folder
    fs::remove_file(t.native("out/zeros")).unwrap();
    for (member, target) in [("s/data", "data"), ("f/data", "../f")] {
        let mut list = vec![zm(member, &[1; 1000]), zm("s/", b"")];
        list.extend((0..20).map(|i| Zm { mode: 0o120_777, ..zm(&format!("s/l{i}"), target.as_bytes()) }));
        t.file("r.zip", &zip_of(&list));
        let o = opts(&[("follow_links", Value::Bool(true)), ("max_unpacked", Value::Int(5000)), ("errors", word("skip"))]);
        let id = engine.jobs.submit(unpack(o)).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Limit)), "{member}");
        assert!(tree(&t, "out").is_empty(), "{member}");
    }
}

/// The bytes that come are counted too, for an archive that is not the one
/// that was looked at any more. No option skips over the limit.
#[test]
fn what_comes_is_counted_against_the_limit() {
    let t = TempTree::new("arc-comes");
    let engine = Engine::new();
    t.dir("out");
    t.file("r.zip", &zip_of(&[zm("a", b"a"), zm("b", b"b"), zm("c", b"c")]));
    let path = t.native("r.zip");
    let more = zip_of(&[zm("a", b"a"), zm("b", &[1; 3000]), zm("c", &[1; 3000])]);
    let from = ["a", "b", "c"].map(|m| inside(&t, "r.zip", m)).to_vec();
    let o = opts(&[("max_unpacked", Value::Int(5000)), ("errors", word("skip")), ("ratio", word("continue"))]);
    let s = seamed(job(Kind::Copy, from, Some(loc(&t, "out")), o), move |_, at, name| {
        if at == "file" && name.as_bytes().ends_with(b"/a") {
            fs::write(&path, &more).unwrap();
        }
    });
    let id = engine.jobs.submit(s).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Limit)));
    // `a` is of the file that was, and missing; `c` is one too many
    assert_eq!(tree(&t, "out"), ["b"]);
    no_parts(&t);
}

#[test]
fn a_move_into_an_archive_takes_the_sources_at_the_end() {
    let t = TempTree::new("arc-move");
    let engine = Engine::new();
    t.dir("src/sub");
    t.file("src/a", b"a");
    t.file("src/sub/b", b"b");
    t.file("m.zip", &zip_of(&[zm("old", b"old")]));
    let all = tree(&t, "src");
    let moved = || job(Kind::Move, vec![loc(&t, "src")], Some(inside(&t, "m.zip", "")), quiet());
    let id = engine.jobs.submit(seamed(moved(), |job, at, _| if at == "archive" { job.ctl.cancel() })).unwrap();
    assert_eq!(end(&engine, id).state, State::Cancelled);
    assert_eq!(tree(&t, "src"), all);
    assert_eq!(members(&engine, &t, "m.zip"), ["old"]);
    // one source is written anew after it was packed: it stays
    let path = t.native("src/sub/b");
    let s = seamed(moved(), move |_, at, _| {
        if at == "archive" {
            fs::write(&path, b"b, changed").unwrap();
        }
    });
    let id = engine.jobs.submit(s).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    assert_eq!(log(&engine, id), [CHANGED]);
    assert_eq!(tree(&t, "src"), ["sub/", "sub/b"]);
    assert_eq!(members(&engine, &t, "m.zip"), ["old", "src/", "src/a", "src/sub/", "src/sub/b"]);
    done(&engine, moved());
    assert!(!t.native("src").exists());
    assert_eq!(read(&engine, &inside(&t, "m.zip", "src/sub/b")).unwrap(), b"b, changed");
    // and out again
    t.dir("out");
    done(&engine, job(Kind::Move, vec![inside(&t, "m.zip", "src")], Some(loc(&t, "out")), Options::default()));
    assert_eq!(tree(&t, "out"), ["src/", "src/a", "src/sub/", "src/sub/b"]);
    assert_eq!(members(&engine, &t, "m.zip"), ["old"]);
    // from one archive into another
    t.file("n.zip", &zip_of(&[]));
    done(&engine, job(Kind::Move, vec![inside(&t, "m.zip", "old")], Some(inside(&t, "n.zip", "")), Options::default()));
    assert_eq!((members(&engine, &t, "m.zip").len(), members(&engine, &t, "n.zip")), (0, vec!["old".to_string()]));
}

#[test]
fn an_archive_is_not_packed_into_itself() {
    let t = TempTree::new("arc-self");
    let engine = Engine::new();
    t.dir("d/later");
    t.file("d/a", b"a");
    t.file("d/z.zip", &zip_of(&[zm("old", b"old")]));
    let id = engine.jobs.submit(job(Kind::Copy, vec![loc(&t, "d")], Some(inside(&t, "d/z.zip", "")), quiet())).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(log(&engine, id), [INTO_ITSELF]);
    assert_eq!(members(&engine, &t, "d/z.zip"), ["d/", "d/a", "d/later/", "old"]);
    // a new one, whose part file is in the folder that is packed
    for file in ["d/later/n.zip", "d/later/n.tar.gz"] {
        done(&engine, spec(Kind::Pack, &t, &["d/a", "d/later"], Some(file), quiet()));
        assert!(!members(&engine, &t, file).iter().any(|n| n.contains(".connav-")), "{file}");
    }
    // a folder of the archive into itself
    let id = engine.jobs.submit(job(Kind::Copy, vec![inside(&t, "d/z.zip", "d")], Some(inside(&t, "d/z.zip", "d/later")), quiet())).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), [INTO_ITSELF]);
}

#[test]
fn a_name_that_is_taken_and_what_cannot_be_changed() {
    let t = TempTree::new("arc-taken");
    let engine = Engine::new();
    t.file("a", b"a");
    t.file("p.zip", b"there");
    t.dir("q.zip");
    let id = engine.jobs.submit(spec(Kind::Pack, &t, &["a"], Some("p.zip"), Options::default())).unwrap();
    let q = asked(&engine, id);
    assert_eq!((q.kind, q.code.as_str(), q.dst_size), ("exists", "exists", Some(5)));
    engine.jobs.answer(id, q.id, "rename", false, None).unwrap();
    assert_eq!(end(&engine, id).state, State::Done);
    assert_eq!(members(&engine, &t, "p (2).zip"), ["a"]);
    assert_eq!(t.read("p.zip"), b"there");
    done(&engine, spec(Kind::Pack, &t, &["a"], Some("p.zip"), opts(&[("exists", word("skip"))])));
    assert_eq!(t.read("p.zip"), b"there");
    let id = engine.jobs.submit(spec(Kind::Pack, &t, &["a"], Some("q.zip"), quiet())).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), [FOLDER_IN_THE_WAY]);
    // no format for the name, a format that is not made, no local file
    let refused = |dest: Location| engine.jobs.submit(job(Kind::Pack, vec![loc(&t, "a")], Some(dest), Options::default())).unwrap_err().code;
    assert_eq!(refused(loc(&t, "x.rar")), Code::InvalidArgument);
    assert_eq!(refused(loc(&t, "x.tar.xz")), Code::Unsupported);
    assert_eq!(refused(inside(&t, "p.zip", "x.zip")), Code::InvalidArgument);
    // a tar takes no change
    t.file("t.tar", &tar_of(&[tm(b"m", b'0', b"", b"m", None)]));
    let before = t.read("t.tar");
    let id = engine.jobs.submit(job(Kind::Copy, vec![loc(&t, "a")], Some(inside(&t, "t.tar", "")), quiet())).unwrap();
    assert_eq!(end(&engine, id).error.unwrap().code.as_str(), archive::ARCHIVE_FIXED);
    let id = engine.jobs.submit(job(Kind::Delete, vec![inside(&t, "t.tar", "m")], None, quiet())).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), [archive::ARCHIVE_FIXED]);
    assert_eq!(t.read("t.tar"), before);
    // nor does a zip behind a link: the link would become a file
    #[cfg(unix)]
    {
        done(&engine, spec(Kind::Pack, &t, &["a"], Some("real.zip"), Options::default()));
        std::os::unix::fs::symlink("real.zip", t.native("ln.zip")).unwrap();
        assert_eq!(members(&engine, &t, "ln.zip"), ["a"]);
        let id = engine.jobs.submit(job(Kind::Delete, vec![inside(&t, "ln.zip", "a")], None, quiet())).unwrap();
        end(&engine, id);
        assert_eq!(log(&engine, id), [archive::ARCHIVE_FIXED]);
    }
}

#[test]
fn ten_thousand_members() {
    let t = TempTree::new("arc-many");
    let engine = Engine::new();
    let list: Vec<Zm> = (0..10_000).map(|i| zm(&format!("d{:02}/f{i:05}", i % 50), format!("{i}").as_bytes())).collect();
    t.file("m.zip", &zip_of(&list));
    assert_eq!(members(&engine, &t, "m.zip").len(), 10_050);
    t.dir("out");
    let s = done(&engine, job(Kind::Copy, vec![inside(&t, "m.zip", "")], Some(loc(&t, "out")), Options::default()));
    assert_eq!((s.counters.files_done, s.counters.files_total), (10_000, Some(10_000)));
    assert_eq!(t.read("out/d49/f09999"), b"9999");
    done(&engine, job(Kind::Delete, vec![inside(&t, "m.zip", "d07")], None, quiet()));
    assert_eq!(members(&engine, &t, "m.zip").len(), 10_050 - 201);
    done(&engine, spec(Kind::Pack, &t, &["out"], Some("m.tar.gz"), Options::default()));
    assert_eq!(members(&engine, &t, "m.tar.gz").len(), 10_051);
}

#[test]
fn a_listing_sees_the_archive_change() {
    let t = TempTree::new("arc-watch");
    let engine = Engine::new();
    t.file("w.zip", &zip_of(&[zm("a", b"a")]));
    let listing = engine.listing(&inside(&t, "w.zip", ""), crate::listing::ListingOptions::default()).unwrap();
    crate::testutil::settle(&listing);
    let before = listing.count();
    t.file("b", b"b");
    let flag = Arc::new(AtomicBool::new(false));
    let seen = flag.clone();
    done(&engine, seamed(job(Kind::Copy, vec![loc(&t, "b")], Some(inside(&t, "w.zip", "")), quiet()), move |_, at, _| {
        seen.fetch_or(at == "archive", Ordering::SeqCst);
    }));
    assert!(flag.load(Ordering::SeqCst));
    listing.refresh();
    crate::testutil::settle(&listing);
    assert_eq!(listing.count(), before + 1);
}

//! What the dialog for attributes asks of the job `attrs`, and the questions
//! to one entry that go with it (`Engine::inode_flags`, `owner`, `info`).

use super::*;
use crate::allow::Allowed;
use crate::provider::Control;

fn int(n: i128) -> Value {
    Value::Int(n)
}

fn yes(name: &str) -> (&str, Value) {
    (name, Value::Bool(true))
}

const SKIP: &str = "skip";

/// `now` is one moment for all entries of the job.
#[test]
fn a_time_can_be_now() {
    let t = TempTree::new("at-now");
    t.dir("d/sub");
    for rel in ["d/a", "d/sub/b"] {
        t.file(rel, b"x");
    }
    for rel in ["d/a", "d/sub/b", "d/sub", "d"] {
        set_mtime(&t, rel, 1_000_000_000_000_000_000);
    }
    let clock = || std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos() as i128;
    let engine = Engine::new();
    let before = clock();
    done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("mtime_ns", word("now")), ("atime_ns", int(1_234_567_890_123_000_000)), yes("recursive")])));
    let after = clock();
    let first = mtime_ns(&t, "d");
    // (Windows keeps steps of 100 ns)
    assert!(before - 100 <= first && first <= after, "{before} {first} {after}");
    for rel in ["d/a", "d/sub", "d/sub/b"] {
        assert_eq!(mtime_ns(&t, rel), first, "{rel}");
    }
    let read = engine.stat(&loc(&t, "d/a"), false, &Allowed::none()).unwrap().stat.unwrap();
    assert_eq!(read.atime_ns, Some(1_234_567_890_123_000_000));
    // the change of the status is after all of that, and nobody sets it
    assert!(read.change_ns.is_some_and(|c| c >= before - 1_000_000_000), "{:?}", read.change_ns);
    for bad in [word("Now"), word(""), Value::Bool(true)] {
        assert!(Options::parse(&[("mtime_ns".to_string(), bad.clone())]).is_err(), "{bad:?}");
    }
    assert!(Options::parse(&[("mode".to_string(), word("now"))]).is_err());
}

/// The times of a folder are set after its content was read, so the job does
/// not change the time of the last access again.
#[test]
fn a_folder_keeps_the_times_it_was_given() {
    let t = TempTree::new("at-order");
    for rel in ["d/a/x/f", "d/b/f", "d/c/f", "d/f"] {
        t.dir(rel.rsplit_once('/').unwrap().0);
        t.file(rel, b"x");
    }
    let engine = Engine::new();
    let atime = |rel: &str| engine.stat(&loc(&t, rel), false, &Allowed::none()).unwrap().stat.unwrap().atime_ns.unwrap();
    let all = ["d", "d/a", "d/a/x", "d/a/x/f", "d/b", "d/b/f", "d/f"];
    let when = 1_234_567_890_123_000_000;
    let run = |atime: Value, mtime: Value| {
        let s = done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("atime_ns", atime), ("mtime_ns", mtime), yes("recursive")])));
        assert_eq!((s.counters.files_done, s.counters.errors), (9, 0));
    };
    run(int(when), int(when + 1_000_000));
    for rel in all {
        assert_eq!((atime(rel), mtime_ns(&t, rel)), (when, when + 1_000_000), "{rel}");
    }
    run(word("now"), int(when));
    let first = atime("d");
    assert!(first > when);
    for rel in all {
        assert_eq!((atime(rel), mtime_ns(&t, rel)), (first, when), "{rel}");
    }
}

/// Windows can set when an entry was made.
#[cfg(windows)]
#[test]
fn the_time_an_entry_was_made() {
    let t = TempTree::new("at-made");
    t.file("f", b"x");
    let engine = Engine::new();
    let when = 1_300_000_000_123_000_000;
    done(&engine, spec(Kind::Attrs, &t, &["f"], None, opts(&[("ctime_ns", int(when))])));
    let read = engine.stat(&loc(&t, "f"), false, &Allowed::none()).unwrap().stat.unwrap();
    assert_eq!(read.ctime_ns, Some(when));
    assert_ne!(read.change_ns, Some(when));
}

#[test]
fn wrong_bits_are_refused() {
    let parse = |key: &str, value: Value| Options::parse(&[(key.to_string(), value)]);
    assert!(parse("mode_x", int(0o111)).is_ok() && parse("mode_x", int(0)).is_ok());
    assert_eq!(parse("mode", int(0o7777)).unwrap().mode, Some(0o7777));
    for (key, value) in [("mode_x", int(0o200)), ("mode_x", int(-1)), ("inode_set", int(-1)), ("inode_clear", int(1 << 32)), ("inode_set", word("i")),
        ("mode", int(0o10000)), ("mode", int(0o100644)), ("mode", int(-1)), ("mode_set", int(0o10000)), ("mode_clear", int(1 << 31))] {
        assert_eq!(parse(key, value.clone()).unwrap_err().code, Code::InvalidArgument, "{key} {value:?}");
    }
}

#[cfg(unix)]
mod unix {
    use super::*;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    fn mode(t: &TempTree, rel: &str) -> u32 {
        fs::symlink_metadata(t.native(rel)).unwrap().permissions().mode() & 0o7777
    }

    fn give(t: &TempTree, rel: &str, bits: u32) {
        fs::set_permissions(t.native(rel), fs::Permissions::from_mode(bits)).unwrap();
    }

    /// Masks over entries whose modes differ, and the `X` of chmod.
    #[test]
    fn masks_and_the_x_form() {
        let t = TempTree::new("at-masks");
        let engine = Engine::new();
        t.dir("d/sub");
        t.dir("d/shut");
        for (rel, bits) in [("d/plain", 0o640), ("d/runs", 0o744), ("d/others", 0o601), ("d/sub/deep", 0o600)] {
            t.file(rel, b"x");
            give(&t, rel, bits);
        }
        give(&t, "d/shut", 0o600);
        let run = |pairs: &[(&str, Value)]| done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(pairs)));
        run(&[("mode_set", int(0o020)), ("mode_clear", int(0o004)), yes("recursive")]);
        assert_eq!(["d/plain", "d/runs", "d/others", "d/sub/deep"].map(|rel| mode(&t, rel)), [0o660, 0o760, 0o621, 0o620]);
        // folders get it, files that have one get all of it, others none
        run(&[("mode_x", int(0o111)), yes("recursive")]);
        assert_eq!(["d/plain", "d/runs", "d/others", "d/sub/deep"].map(|rel| mode(&t, rel)), [0o660, 0o771, 0o731, 0o620]);
        assert_eq!(mode(&t, "d/shut"), 0o731);
        // what a file had counts, not what `mode_clear` leaves
        run(&[("mode_clear", int(0o111)), ("mode_x", int(0o100)), yes("recursive")]);
        assert_eq!(["d/plain", "d/runs", "d/others"].map(|rel| mode(&t, rel)), [0o660, 0o760, 0o720]);
        // beside a whole value
        run(&[("mode", int(0o640)), ("mode_x", int(0o110)), yes("recursive")]);
        assert_eq!(["d", "d/sub", "d/plain", "d/runs"].map(|rel| mode(&t, rel)), [0o750, 0o750, 0o640, 0o750]);
    }

    /// What the system takes away with an owner or a group stays away, and
    /// nothing else goes; the log says what is gone.
    #[test]
    fn set_user_id_and_a_new_owner() {
        let t = TempTree::new("at-setid");
        let engine = Engine::new();
        let gid = int(crate::sys::unix::egid().into());
        let of = |bits: u32, pairs: &[(&str, Value)]| {
            t.file("f", b"x");
            give(&t, "f", bits);
            let mut all = vec![("gid", gid.clone())];
            all.extend_from_slice(pairs);
            let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["f"], None, opts(&all))).unwrap();
            assert_eq!(end(&engine, id).counters.files_done, 1);
            let lines = engine.jobs.log(id, 0, 9).unwrap();
            let said = lines.into_iter().map(|l| (l.kind, l.code.to_string(), l.detail.unwrap_or_default().to_string()));
            (mode(&t, "f"), said.map(|(kind, code, detail)| {
                assert_eq!((kind, code.as_str()), (LogKind::Note, "setid-cleared"));
                detail
            }).collect::<Vec<_>>().join("|"))
        };
        let said = |s: &str| s.to_string();
        // the system leaves it where the group may not run the file
        assert_eq!(of(0o2644, &[]), (0o2644, said("")));
        assert_eq!(of(0o2644, &[("mode_set", int(0o100))]), (0o2744, said("")));
        // it takes these, and they stay away
        assert_eq!(of(0o6755, &[]), (0o755, said("6000 (set-user-id, set-group-id)")));
        assert_eq!(of(0o6755, &[("mode_set", int(0o020))]), (0o775, said("6000 (set-user-id, set-group-id)")));
        assert_eq!(of(0o4711, &[("mode_x", int(0o100))]), (0o711, said("4000 (set-user-id)")));
        // but for the one the job names, or a whole mode
        assert_eq!(of(0o6755, &[("mode_set", int(0o4000))]), (0o4755, said("2000 (set-group-id)")));
        assert_eq!(of(0o6755, &[("mode", int(0o6750))]), (0o6750, said("")));
        assert_eq!(of(0o755, &[("mode", int(0o4755))]), (0o4755, said("")));
        // one that was to go is not missed
        assert_eq!(of(0o6755, &[("mode_clear", int(0o6000))]), (0o755, said("")));
        assert_eq!(of(0o4755, &[("mode", int(0o711))]), (0o711, said("")));
        // no new owner: nothing is taken away
        t.file("g", b"x");
        give(&t, "g", 0o4755);
        let s = done(&engine, spec(Kind::Attrs, &t, &["g"], None, opts(&[("mode_set", int(0o020))])));
        assert_eq!((mode(&t, "g"), s.log_lines), (0o4775, 0));
        // a folder keeps it
        t.dir("d");
        give(&t, "d", 0o2755);
        let s = done(&engine, spec(Kind::Attrs, &t, &["d"], None, opts(&[("gid", gid.clone()), ("mode_set", int(0o020))])));
        assert_eq!((mode(&t, "d"), s.log_lines), (0o2775, 0));
    }

    /// The link itself: its owner and its times; its mode is none, and what
    /// it points to stays as it was.
    #[test]
    fn a_link_itself() {
        let t = TempTree::new("at-link");
        let engine = Engine::new();
        t.file("target", b"x");
        give(&t, "target", 0o600);
        set_mtime(&t, "target", 1_111_111_111_000_000_000);
        std::os::unix::fs::symlink("target", t.native("link")).unwrap();
        let when = 1_222_222_222_333_000_000;
        let own = (int(crate::sys::unix::euid().into()), int(crate::sys::unix::egid().into()));
        let all = [("uid", own.0), ("gid", own.1), ("mode", int(0o777)), ("mtime_ns", int(when)), ("inode_set", int(0x40))];
        let s = done(&engine, spec(Kind::Attrs, &t, &["link"], None, opts(&all)));
        assert_eq!((s.counters.files_done, s.counters.errors), (1, 0));
        assert_eq!((mtime_ns(&t, "target"), mode(&t, "target")), (1_111_111_111_000_000_000, 0o600));
        let link = fs::symlink_metadata(t.native("link")).unwrap();
        assert_eq!(link.mtime() as i128 * 1_000_000_000 + link.mtime_nsec() as i128, when);
        // a mode alone: nothing to do, and no error
        let s = done(&engine, spec(Kind::Attrs, &t, &["link"], None, opts(&[("mode", int(0o777))])));
        assert_eq!((s.counters.files_done, s.counters.errors, s.log_lines), (0, 0, 0));
        // with `follow` it is the target
        done(&engine, spec(Kind::Attrs, &t, &["link"], None, opts(&[("mode", int(0o640)), yes("follow")])));
        assert_eq!(mode(&t, "target"), 0o640);
    }

    /// Without the right to give an entry away every entry has its line, and
    /// the job goes on.
    #[test]
    fn an_owner_that_may_not_be_set() {
        if crate::sys::unix::euid() == 0 {
            return;
        }
        let t = TempTree::new("at-owner");
        let engine = Engine::new();
        t.dir("d");
        for rel in ["d/a", "d/b"] {
            t.file(rel, b"x");
        }
        let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["d"], None, opts(&[("uid", int(0)), yes("recursive"), ("errors", word(SKIP))]))).unwrap();
        let s = end(&engine, id);
        assert_eq!((s.state, s.counters.errors, s.counters.files_done), (State::Done, 3, 0));
        for line in engine.jobs.log(id, 0, 10).unwrap() {
            assert_eq!((line.code.as_str(), line.errno, line.reason), ("permission", libc::EPERM, None));
        }
    }
}

/// Flags that every user may change on his own entries.
#[cfg(target_os = "linux")]
#[test]
fn inode_flags_are_read_and_set() {
    use crate::inode::{APPEND, IMMUTABLE};
    let t = TempTree::new("at-flags");
    let engine = Engine::new();
    t.dir("d/sub");
    t.file("d/a", b"x");
    t.file("d/b", b"x");
    std::os::unix::fs::symlink("a", t.native("d/link")).unwrap();
    crate::sys::unix::mkfifo(&t.native("d/pipe"), 0o600).unwrap();
    let none = Allowed::none();
    let of = |rel: &str| engine.inode_flags(&loc(&t, rel), false, &none).unwrap();
    let run = |pairs: &[(&str, Value)]| {
        let mut pairs = pairs.to_vec();
        pairs.extend([yes("recursive"), ("errors", word(SKIP))]);
        let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["d"], None, opts(&pairs))).unwrap();
        (end(&engine, id), engine.jobs.log(id, 0, 100).unwrap())
    };
    // a plain file of a file system that has no flags at all
    assert_eq!(engine.inode_flags(&Location::local(&Text::from("/proc/version")).unwrap(), false, &none).unwrap(), None);
    // neither is asked: a pipe would wait for its other end
    assert_eq!((of("d/link"), of("d/pipe")), (None, None));
    let Some(first) = of("d/a") else {
        // a file system without them: no error to ask, one to set
        let (s, log) = run(&[("inode_set", int(0x40))]);
        assert_eq!((s.counters.errors, s.counters.files_done), (4, 0));
        assert!(log.iter().all(|l| l.code == "unsupported"));
        eprintln!("no inode flags at {:?}", t.native("d"));
        return;
    };
    let detail = |log: &[crate::jobs::LogLine]| log.iter().map(|l| (l.kind, l.code.to_string(), l.detail.clone().unwrap_or_default().to_string())).collect::<Vec<_>>();
    // what is the file system's own is not asked for (`e` is what most have),
    // and the rest of the change is made
    const EXTENTS: u32 = 0x8_0000;
    let had = of("d/a").unwrap().flags;
    let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["d/a"], None, opts(&[("inode_clear", int(EXTENTS.into())), ("inode_set", int(0x40)), ("mode", int(0o600)), ("errors", word(SKIP))]))).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.counters.errors, s.counters.files_done), (1, 1));
    let said = detail(&engine.jobs.log(id, 0, 9).unwrap());
    assert_eq!((said[0].0, said[0].1.as_str(), said.len()), (LogKind::Error, "unsupported", 1));
    assert!(said[0].2.ends_with(": e"), "{said:?}");
    assert_eq!(of("d/a").unwrap().flags, had | 0x40);
    assert_eq!(fs::metadata(t.native("d/a")).map(|m| std::os::unix::fs::MetadataExt::mode(&m) & 0o777).unwrap(), 0o600);
    done(&engine, spec(Kind::Attrs, &t, &["d/a"], None, opts(&[("inode_clear", int(0x40))])));
    assert_eq!(engine.inode_flags(&loc(&t, "d/link"), true, &none).unwrap(), Some(first));
    assert_ne!(first.known & 0xC0, 0);
    // a bit that is no flag of any system, past the look at what there is:
    // the refusal of the system names what was asked for
    let odd = Attrs { inode: Some((0x8000_0000, 0)), ..Attrs::default() };
    match crate::local::LocalProvider::new().set_attrs(&t.path("d/a"), &odd, false, &Control::new()) {
        Err(e) if e.code == Code::Unsupported => assert_eq!(e.detail.as_deref(), Some("the file system does not change the flags (0x80000000)")),
        other => panic!("{other:?}"),
    }
    // `d` on all, on one of them before; `A` goes, `D` only on folders
    done(&engine, spec(Kind::Attrs, &t, &["d/a"], None, opts(&[("inode_set", int(0x40 | 0x80))])));
    let (s, log) = run(&[("inode_set", int(0x1_0040)), ("inode_clear", int(0x80)), ("mode", int(0o700))]);
    assert_eq!(s.counters.errors, 0, "{:?}", detail(&log));
    // (a file has no `D`: a note for each)
    let said = detail(&log);
    assert_eq!(said.len(), 2, "{said:?}");
    assert!(said.iter().all(|l| (l.0, l.1.as_str()) == (LogKind::Note, "unsupported") && l.2.ends_with(": D")), "{said:?}");
    for (rel, set) in [("d", 0x1_0040), ("d/sub", 0x1_0040), ("d/a", 0x40), ("d/b", 0x40)] {
        assert_eq!(of(rel).unwrap().flags & 0x1_00C0, set, "{rel}");
    }
    assert_eq!(fs::metadata(t.native("d/pipe")).map(|m| std::os::unix::fs::MetadataExt::mode(&m) & 0o777).unwrap(), 0o700);
    if crate::inode::Rights::now().immutable {
        return;
    }
    if of("d/a").unwrap().sure && of("d/a").unwrap().changeable & 0x4000 != 0 {
        // so does `j`
        let (s, log) = run(&[("inode_set", int(0x4000))]);
        assert_eq!((s.counters.errors, log.len()), (4, 4));
        assert!(log.iter().all(|l| (l.code.as_str(), l.reason) == ("permission", Some("no-right"))), "{:?}", detail(&log));
    }
    // `i` and `a` need a right: said for the entry, and the change that went
    // before is taken back
    for flag in [IMMUTABLE, APPEND] {
        assert_eq!(of("d/a").unwrap().mine & flag, 0);
        let (s, log) = run(&[("inode_set", int(i128::from(flag) | 0x80))]);
        assert_eq!((s.counters.errors, log.len()), (4, 4));
        for line in &log {
            assert_eq!((line.code.as_str(), line.errno, line.reason), ("permission", libc::EPERM, Some("no-right")));
        }
        assert_eq!(of("d/a").unwrap().flags & (0xC0 | flag), 0x40);
    }
}

/// Whose an entry of Windows is, without a name.
#[cfg(windows)]
#[test]
fn the_owner_is_an_identifier() {
    let t = TempTree::new("at-sid");
    let engine = Engine::new();
    t.dir("d");
    t.file("f", b"x");
    folder_link(&t, "d", "l");
    let none = Allowed::none();
    let file = engine.owner(&loc(&t, "f"), false, &none).unwrap().unwrap();
    assert!(file.to_string_lossy().starts_with("S-1-5-"), "{file:?}");
    for (rel, follow) in [("d", false), ("l", false), ("l", true)] {
        assert_eq!(engine.owner(&loc(&t, rel), follow, &none).unwrap().as_ref(), Some(&file), "{rel}");
    }
    assert_eq!(engine.owner(&loc(&t, "none"), false, &none).unwrap_err().code, Code::NotFound);
    assert_eq!(engine.inode_flags(&loc(&t, "f"), false, &none).unwrap(), None);
    // and none of its flags can be set
    let id = engine.jobs.submit(spec(Kind::Attrs, &t, &["f"], None, opts(&[("inode_set", int(0x40)), ("errors", word(SKIP))]))).unwrap();
    end(&engine, id);
    assert_eq!(log(&engine, id), ["unsupported"]);
}

/// What kind of file an entry is, and the questions to a row of a temp
/// panel, an archive and a root.
#[test]
fn what_an_entry_is() {
    let t = TempTree::new("at-info");
    let engine = Engine::new();
    t.dir("d");
    t.file("d/script", b"#!/bin/sh -e\necho\n");
    t.file("d/none", b"");
    t.file("d/long", &b"words and words\n".repeat(4000));
    folder_link(&t, "d", "l");
    t.file("a.zip", &crate::archive::tests::zip_of(&[crate::archive::tests::zm("m", b"%PDF-1.4\n")]));
    let none = Allowed::none();
    let of = |loc: &Location, follow: bool| engine.info(loc, follow, &none, &Control::new()).map(|i| (i.kind, i.detail));
    let here = |rel: &str| of(&loc(&t, rel), false).unwrap();
    let is = |kind: &'static str, detail: &str| (kind, detail.to_string());
    assert_eq!(here("d"), is("folder", ""));
    assert_eq!(here("d/script"), is("script", "/bin/sh -e"));
    assert_eq!(here("d/none"), is("empty", ""));
    assert_eq!(here("d/long"), is("text", "ASCII"));
    assert_eq!(here("a.zip").0, "zip");
    let link = here("l");
    assert!(link.0 == "link" && link.1.ends_with('d'), "{link:?}");
    assert_eq!(of(&loc(&t, "l"), true).unwrap(), is("folder", ""));
    assert_eq!(of(&crate::archive::tests::inside(&t, "a.zip", "m"), false).unwrap(), is("pdf", "v1.4"));
    assert_eq!(of(&loc(&t, "nothing"), false).unwrap_err().code, Code::NotFound);
    // a member of an archive has neither flags nor an identifier
    let member = crate::archive::tests::inside(&t, "a.zip", "m");
    assert_eq!((engine.inode_flags(&member, false, &none).unwrap(), engine.owner(&member, false, &none).unwrap()), (None, None));
    // and it is an error to set some; a mode it has, and that is set
    let job = Spec::new(Kind::Attrs, vec![member.clone()], None, opts(&[("inode_set", int(0x40)), ("mode", int(0o600)), ("errors", word(SKIP))]));
    let id = engine.jobs.submit(job).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.counters.errors, s.counters.files_done, log(&engine, id)), (1, 1, vec!["unsupported".to_string()]));
    assert_eq!(engine.stat(&member, false, &none).unwrap().stat.unwrap().mode.unwrap() & 0o7777, 0o600);
    // a root is no entry
    let mut root = loc(&t, "d");
    while let Some(up) = root.parent().filter(|_| !root.is_root()) {
        root = up;
    }
    assert_eq!(engine.owner(&root, false, &none).unwrap_err().code, Code::InvalidArgument);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        crate::sys::unix::mkfifo(&t.native("pipe"), 0o600).unwrap();
        assert_eq!(here("pipe"), is("pipe", ""));
        assert_eq!(of(&Location::local(&Text::from("/dev/null")).unwrap(), false).unwrap(), is("device", "character device"));
        if crate::sys::unix::euid() != 0 {
            fs::set_permissions(t.native("d/script"), fs::Permissions::from_mode(0)).unwrap();
            assert_eq!(here("d/script"), is("unreadable", "permission"));
            // the same when not even the facts are given
            fs::set_permissions(t.native("d"), fs::Permissions::from_mode(0)).unwrap();
            let shut = here("d/script");
            fs::set_permissions(t.native("d"), fs::Permissions::from_mode(0o700)).unwrap();
            assert_eq!(shut, is("unreadable", "permission"));
        }
        // a file that is made as it is read has no size
        #[cfg(target_os = "linux")]
        for made in ["/proc/version", "/proc/self/status"] {
            assert_eq!(of(&Location::local(&Text::from(made)).unwrap(), false).unwrap().0, "special", "{made}");
        }
    }
    // the time is over before it began
    let late = Control::with_timeout(Duration::ZERO);
    assert_eq!(engine.info(&loc(&t, "d/long"), false, &none, &late).unwrap_err().code, Code::TimedOut);
}

/// A folder is locked after its content was changed, and unlocked before. (To
/// set these flags needs a right the tests do not have.)
#[test]
fn a_folder_is_locked_last() {
    const NODUMP: u32 = 0x40;
    let parts = |set: u32, clear: u32| {
        let mut first = Attrs { mode: Some(0o700), mtime_ns: Some(1), inode: Some((set, clear)), ..Attrs::default() };
        let last = after_content(&mut first);
        assert_eq!((first.mode, first.mtime_ns, last.mode, last.mtime_ns), (Some(0o700), None, None, Some(1)));
        (first.inode, last.inode)
    };
    for lock in [0x10, 0x20, 0x30] {
        assert_eq!(parts(lock | NODUMP, 0), (Some((NODUMP, 0)), Some((lock, 0))));
        assert_eq!(parts(lock, 0), (None, Some((lock, 0))));
        assert_eq!(parts(0, lock), (Some((0, lock)), None));
    }
    assert_eq!(parts(NODUMP, 0), (Some((NODUMP, 0)), None));
}

/// A link that leads away stops each of the questions, and nothing behind it
/// is asked.
#[test]
fn no_question_goes_through_a_link_that_leads_away() {
    let t = TempTree::new("at-away");
    let engine = Engine::new();
    t.dir("d");
    t.file("d/f", b"x");
    folder_link(&t, "d", "l");
    let _away = crate::local::mark_away(&t.native("d"));
    let none = Allowed::none();
    let there = loc(&t, "l").join(&Text::from("f")).unwrap();
    let refused = |e: Option<Error>| {
        let e = e.expect("an error");
        assert_eq!(e.code.as_str(), "network-link");
        (e.path.unwrap(), e.link.unwrap())
    };
    let pair = refused(engine.inode_flags(&there, false, &none).err());
    assert_eq!(refused(engine.owner(&there, false, &none).err()), pair);
    assert_eq!(refused(engine.info(&there, false, &none, &Control::new()).err()), pair);
    assert_eq!(refused(engine.info(&loc(&t, "l"), true, &none, &Control::new()).err()), pair);
    // the link itself is here
    assert_eq!(engine.info(&loc(&t, "l"), false, &none, &Control::new()).unwrap().kind, "link");
    // with its pair they go on
    let yes = Allowed::new(vec![pair]);
    assert!(engine.inode_flags(&there, false, &yes).is_ok() && engine.owner(&there, false, &yes).is_ok());
    assert_eq!(engine.info(&there, false, &yes, &Control::new()).unwrap().kind, "text");
}

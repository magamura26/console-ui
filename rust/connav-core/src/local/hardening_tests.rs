//! Tests of the local provider where somebody else is at work in the same
//! folders: files that are no files, two writers on one target, a folder
//! that is swapped for a link while a walk is below it.

use std::fs;
use std::sync::Arc;
#[cfg(unix)]
use std::time::Duration;

use super::*;
use crate::provider::{open_dir, Dir, Expected, Flow, Visit, WalkOptions, CHANGED, DIR, LINK};
use crate::testutil::TempTree;

fn append() -> WriteOptions {
    WriteOptions { mode: WriteMode::Append, ..WriteOptions::default() }
}

fn names(t: &TempTree, rel: &str) -> Vec<String> {
    let mut out: Vec<String> = fs::read_dir(t.native(rel)).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    out.sort();
    out
}

fn held(t: &TempTree, rel: &str) -> Box<dyn Dir> {
    let p: Arc<dyn Provider> = Arc::new(LocalProvider::new());
    open_dir(&p, &t.path(rel), true, &Control::new()).unwrap()
}

/// A link `at` to the folder `target`: a symbolic link on Unix, a junction
/// on Windows.
fn folder_link(t: &TempTree, target: &str, at: &str) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native(target), t.native(at)).unwrap();
    #[cfg(windows)]
    t.junction(at, target);
}

/// A symbolic link to a file; false where this user may not make one.
fn file_link(t: &TempTree, target: &str, at: &str) -> bool {
    #[cfg(unix)]
    let made = std::os::unix::fs::symlink(t.native(target), t.native(at));
    #[cfg(windows)]
    let made = std::os::windows::fs::symlink_file(t.native(target), t.native(at));
    if made.is_err() {
        eprintln!("symbolic links are not permitted here: that part of the test is skipped");
    }
    made.is_ok()
}

#[test]
fn append_onto_a_folder_has_one_code() {
    let t = TempTree::new("hard-append-dir");
    t.dir("folder");
    let p = LocalProvider::new();
    let ctl = Control::new();
    let e = p.open_write(&t.path("folder"), &append(), &ctl).err().expect("refused");
    assert_eq!(e.code, Code::IsADirectory, "{e}");
    let e = held(&t, "").open_write(&Text::from("folder"), &append(), &ctl).err().expect("refused");
    assert_eq!(e.code, Code::IsADirectory, "{e}");
    assert_eq!(names(&t, ""), vec!["folder"]);
    assert!(names(&t, "folder").is_empty());
}

#[cfg(unix)]
#[test]
fn append_never_waits_for_a_pipe_and_writes_to_no_device() {
    let t = TempTree::new("hard-append-fifo");
    crate::sys::unix::mkfifo(&t.native("pipe"), 0o600).unwrap();
    std::os::unix::fs::symlink("pipe", t.native("to-pipe")).unwrap();
    let root = t.root.clone();
    let paths = [t.path("pipe"), t.path("to-pipe"), Text::from("/dev/null"), Text::from("/dev/zero")];
    // on a thread: an open that waits for the other end of a pipe would
    // wait for ever
    let (tell, told) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let p = LocalProvider::new();
        let ctl = Control::new();
        let mut codes = Vec::new();
        for path in &paths {
            codes.push(p.open_write(path, &append(), &ctl).err().map(|e| e.code));
        }
        // the same through a folder that is held open, as a job goes
        let provider: Arc<dyn Provider> = Arc::new(LocalProvider::new());
        let dir = open_dir(&provider, &root, true, &ctl).unwrap();
        for name in ["pipe", "to-pipe"] {
            codes.push(dir.open_write(&Text::from(name), &append(), &ctl).err().map(|e| e.code));
            // with an expectation the name itself is opened
            let expect = WriteOptions { expect: Some(Expected { identity: None, len: 0, mtime_ns: None }), ..append() };
            codes.push(dir.open_write(&Text::from(name), &expect, &ctl).err().map(|e| e.code));
        }
        tell.send(codes).ok();
    });
    let codes = told.recv_timeout(Duration::from_secs(20)).expect("an append waits for the other end of a pipe");
    let changed = Some(Code::Other(CHANGED));
    let not_a_file = Some(Code::Unsupported);
    assert_eq!(
        codes,
        vec![not_a_file, not_a_file, not_a_file, not_a_file, not_a_file, not_a_file, not_a_file, changed]
    );
    assert_eq!(names(&t, ""), vec!["pipe", "to-pipe"]);
}

#[test]
fn one_writer_appends_to_a_file() {
    let t = TempTree::new("hard-append-two");
    t.file("log", b"start");
    let p = LocalProvider::new();
    let ctl = Control::new();
    let log = t.path("log");
    let mut a = p.open_write(&log, &append(), &ctl).unwrap();
    // a second writer would write into the first one's bytes, and the undo
    // of either would cut the other's away
    let e = p.open_write(&log, &append(), &ctl).err().expect("the second appender is refused");
    assert_eq!(e.code, Code::Busy, "{e}");
    let e = held(&t, "").open_write(&Text::from("log"), &append(), &ctl).err().expect("refused");
    assert_eq!(e.code, Code::Busy, "{e}");
    a.write(b"+a").unwrap();
    a.commit(&Attrs::default()).unwrap();
    let mut b = p.open_write(&log, &append(), &ctl).unwrap();
    b.write(b"+b").unwrap();
    b.commit(&Attrs::default()).unwrap();
    assert_eq!(t.read("log"), b"start+a+b");
    // an undo cuts back to where this writer began
    let mut c = p.open_write(&log, &append(), &ctl).unwrap();
    c.write(b"junk").unwrap();
    c.abort();
    assert_eq!(t.read("log"), b"start+a+b");
    // a writer that was dropped gives the file free too
    drop(p.open_write(&log, &append(), &ctl).unwrap());
    p.open_write(&log, &append(), &ctl).unwrap().abort();

    // a file the append made is removed by its undo only while it is the
    // file this writer made
    let new = t.path("new");
    let mut d = p.open_write(&new, &append(), &ctl).unwrap();
    d.write(b"mine").unwrap();
    #[cfg(unix)]
    {
        fs::remove_file(t.native("new")).unwrap();
        t.file("new", b"theirs");
        d.abort();
        assert_eq!(t.read("new"), b"theirs");
    }
    #[cfg(windows)]
    {
        // nobody takes the name while the writer holds the file
        assert!(fs::remove_file(t.native("new")).is_err());
        d.abort();
        assert!(!t.native("new").exists());
    }
}

#[test]
fn an_append_that_expects_a_file_writes_into_no_other() {
    let t = TempTree::new("hard-append-expect");
    t.file("dst", b"0123456789");
    t.file("victim", b"victim");
    let ctl = Control::new();
    let dir = held(&t, "");
    let name = Text::from("dst");
    let seen = |name: &str| {
        let st = dir.stat(&Text::from(name), false, &ctl).unwrap().stat.unwrap();
        (Some((st.dev.unwrap(), st.ino.unwrap())), st.size.unwrap())
    };
    let expecting = |identity, len| WriteOptions { expect: Some(Expected { identity, len, mtime_ns: None }), ..append() };
    let changed = |options: &WriteOptions| {
        let e = dir.open_write(&name, options, &ctl).err().expect("refused");
        assert_eq!(e.code, Code::Other(CHANGED), "{e}");
        e.detail.unwrap_or_default()
    };
    let (id, len) = seen("dst");
    assert_eq!(len, 10);
    // the file that was seen, as long as it was: written
    let mut w = dir.open_write(&name, &expecting(id, 10), &ctl).unwrap();
    w.write(b"ab").unwrap();
    w.commit(&Attrs::default()).unwrap();
    assert_eq!(t.read("dst"), b"0123456789ab");
    // longer or shorter than it was seen
    assert_eq!(changed(&expecting(id, 10)), "the file has another length");
    assert_eq!(changed(&expecting(id, 20)), "the file has another length");
    // another file at the name, of the same length
    t.file("other", b"0123456789ab");
    fs::rename(t.native("other"), t.native("dst")).unwrap();
    assert_eq!(changed(&expecting(id, 12)), "another file has the name");
    assert_eq!(t.read("dst"), b"0123456789ab");
    // where the file has no number its time tells it
    let of = |mtime_ns| WriteOptions { expect: Some(Expected { identity: None, len: 12, mtime_ns: Some(mtime_ns) }), ..append() };
    let time = dir.stat(&name, false, &ctl).unwrap().stat.unwrap().mtime_ns.unwrap();
    assert_eq!(changed(&of(time - 1_000_000_000)), "the file was written to");
    dir.open_write(&name, &of(time), &ctl).unwrap().abort();
    assert_eq!(t.read("dst"), b"0123456789ab");
    // a link at the name, to a file that is what the caller expects
    let (victim, victim_len) = seen("victim");
    fs::remove_file(t.native("dst")).unwrap();
    if file_link(&t, "victim", "dst") {
        assert_eq!(changed(&expecting(victim, victim_len)), "a link has the name");
        assert_eq!(t.read("victim"), b"victim");
        fs::remove_file(t.native("dst")).unwrap();
    }
    // nothing at the name: no file is made
    assert_eq!(changed(&expecting(id, 12)), "the file is gone");
    assert_eq!(names(&t, ""), vec!["victim"]);
    // two names of one file: the file that was seen, so it is written
    fs::hard_link(t.native("victim"), t.native("dst")).unwrap();
    let (id, len) = seen("dst");
    let mut w = dir.open_write(&name, &expecting(id, len), &ctl).unwrap();
    w.write(b"+more").unwrap();
    w.commit(&Attrs::default()).unwrap();
    assert_eq!(t.read("victim"), b"victim+more");
}

#[test]
fn a_walk_stays_in_the_folders_it_entered() {
    let t = TempTree::new("hard-walk-ancestor");
    t.dir("tree/a/b");
    t.file("tree/a/b/inside.txt", b"");
    t.dir("outside/b");
    t.file("outside/b/secret.txt", b"keep");
    let p = LocalProvider::new();
    let ctl = Control::new();
    let rel = |path: &Text| path.to_string_lossy()[t.root.to_string_lossy().len() + 1..].replace('\\', "/");
    let mut log: Vec<String> = Vec::new();
    let mut swapped = false;
    p.walk(&t.path("tree"), &WalkOptions::default(), &ctl, &mut |v| {
        match v {
            Visit::Enter { path, entry, .. } => {
                assert_eq!(entry.flags & (DIR | LINK), DIR);
                if rel(path) == "tree/a/b" {
                    // the walk is in tree/a and about to read tree/a/b:
                    // somebody swaps tree/a, a folder the walk has entered
                    match fs::rename(t.native("tree/a"), t.native("tree/a.real")) {
                        Ok(()) => {
                            folder_link(&t, "outside", "tree/a");
                            swapped = true;
                        }
                        // Windows renames no folder that is held open like this
                        Err(e) => assert!(cfg!(windows), "{e}"),
                    }
                }
                log.push(format!("enter {}", rel(path)));
            }
            Visit::Item { path, entry, dir } => {
                log.push(format!("item {}", rel(path)));
                // what a recursive delete does with an item: through the
                // folder that is open
                dir.expect("the local walk hands out its folders").remove(&entry.name, &ctl).unwrap();
            }
            Visit::Leave { path, .. } => log.push(format!("leave {}", rel(path))),
            Visit::Failed { path, error } => log.push(format!("failed {} {}", rel(path), error.code.as_str())),
        }
        Flow::Continue
    })
    .unwrap();
    // the walk went on in the folder it had entered, whatever its name is now
    assert_eq!(log, vec!["enter tree/a", "enter tree/a/b", "item tree/a/b/inside.txt", "leave tree/a/b", "leave tree/a"]);
    assert_eq!(t.read("outside/b/secret.txt"), b"keep");
    if swapped {
        assert!(names(&t, "tree/a.real/b").is_empty(), "the file in the real folder went");
        #[cfg(unix)]
        fs::remove_file(t.native("tree/a")).unwrap();
        #[cfg(windows)]
        fs::remove_dir(t.native("tree/a")).unwrap();
    } else {
        assert!(names(&t, "tree/a/b").is_empty());
    }
    assert_eq!(names(&t, "outside/b"), vec!["secret.txt"]);
}

#[test]
fn reading_a_folder_stops_when_asked() {
    let t = TempTree::new("hard-list-stop");
    for i in 0..2600 {
        t.file(&format!("file-with-a-name-of-some-length-{i:05}"), b"");
    }
    let dir = LocalDir::open(&t.root, true).unwrap();
    let asked = std::cell::Cell::new(0u32);
    let stop = || {
        asked.set(asked.get() + 1);
        asked.get() >= 2
    };
    #[cfg(unix)]
    let read = dir.fd().names_until(&stop).map(|names| names.len());
    #[cfg(windows)]
    let read = crate::sys::windows::read_dir_handle_until(dir.handle(), &stop).map(|found| found.len());
    // asked more than once in a folder of 2600 names, and stopped there
    assert_eq!(read.unwrap_err().kind(), io::ErrorKind::Interrupted);
    assert_eq!(asked.get(), 2);
    // through the provider: cancelled, as a listing that was given up
    let ctl = Control::new();
    ctl.cancel();
    let e = dir.list(&ctl, &mut |_| panic!("no entry after the cancel")).unwrap_err();
    assert_eq!(e.code, Code::Cancelled);
    let e = LocalProvider::new().list_nofollow(&t.root, &ctl, &mut |_| panic!("no entry after the cancel")).unwrap_err();
    assert_eq!(e.code, Code::Cancelled);
    // and whole when nobody stops it
    let mut n = 0;
    dir.list(&Control::new(), &mut |_| {
        n += 1;
        Ok(())
    })
    .unwrap();
    assert_eq!(n, 2600);
}

#[cfg(target_os = "linux")]
#[test]
fn a_file_that_states_no_size_is_read_to_its_end() {
    let p = LocalProvider::new();
    let ctl = Control::new();
    let path = Text::from("/proc/self/status");
    let stated = p.stat(&path, true, &ctl).unwrap().stat.unwrap().size;
    assert_eq!(stated, Some(0), "the system states no size for this file");
    for mut reader in [p.open_read(&path, &ctl).unwrap(), p.open_view(&path, &ctl).unwrap()] {
        let size = reader.size().unwrap();
        assert!(size > 100, "{size}");
        let mut buf = vec![0u8; 1 << 16];
        let n = reader.read_at(0, &mut buf).unwrap();
        assert!(n > 100 && buf.starts_with(b"Name:"), "{n}");
    }
    // an empty file is empty
    let t = TempTree::new("hard-empty");
    t.file("empty", b"");
    assert_eq!(p.open_read(&t.path("empty"), &ctl).unwrap().size(), Some(0));
}

#[cfg(windows)]
#[test]
fn a_reparse_point_that_is_no_link_is_the_folder_itself() {
    use crate::sys::windows as win;
    // the bit that tells a name for another place (symbolic link, junction)
    assert!(win::is_name_surrogate(win::ATTR_REPARSE, 0xA000_000C));
    assert!(win::is_name_surrogate(win::ATTR_REPARSE, 0xA000_0003));
    // a cloud placeholder, a projected folder, a deduplicated file: none
    for tag in [0x9000_001Au32, 0x9000_701A, 0x9000_001C, 0x8000_0013] {
        assert!(!win::is_name_surrogate(win::ATTR_REPARSE, tag), "{tag:#x}");
    }
    assert!(!win::is_name_surrogate(0, 0xA000_000C));

    let t = TempTree::new("hard-reparse");
    t.dir("tree/kept");
    t.file("tree/file", b"x");
    // a tag of no program, without the name-surrogate bit
    if let Err(e) = win::set_plain_reparse(&t.native("tree/kept"), 0x0000_7c11) {
        eprintln!("this file system takes no reparse point of a test ({e}): skipped");
        return;
    }
    let p = LocalProvider::new();
    let ctl = Control::new();
    let dir = held(&t, "tree");
    let entry = dir.stat(&Text::from("kept"), false, &ctl).unwrap();
    assert_eq!(entry.flags & (DIR | LINK), DIR, "a folder and no link");
    let mut listed = Vec::new();
    dir.list(&ctl, &mut |e| {
        listed.push((e.name.to_string_lossy(), e.flags & (DIR | LINK)));
        Ok(())
    })
    .unwrap();
    listed.sort();
    assert_eq!(listed, vec![("file".to_string(), 0), ("kept".to_string(), DIR)]);
    // it is opened as itself, by handle and by path, and read
    let sub = dir.open_dir(&Text::from("kept"), false, &ctl).unwrap();
    let mut inside = 0;
    sub.list(&ctl, &mut |_| {
        inside += 1;
        Ok(())
    })
    .unwrap();
    assert_eq!(inside, 0);
    drop(sub);
    p.list_nofollow(&t.path("tree/kept"), &ctl, &mut |_| Ok(())).unwrap();
    // a walk enters it, and it is removed as the folder it is
    let mut entered = Vec::new();
    p.walk(&t.path("tree"), &WalkOptions::default(), &ctl, &mut |v| {
        if let Visit::Enter { entry, .. } = v {
            entered.push(entry.name.to_string_lossy());
        }
        Flow::Continue
    })
    .unwrap();
    assert_eq!(entered, vec!["kept"]);
    dir.rmdir(&Text::from("kept"), &ctl).unwrap();
    assert_eq!(names(&t, "tree"), vec!["file"]);
}

/// A writer that gives up while another program looks at its part file (a
/// virus scanner opens a file that was just written): the name is free at
/// once, and the next writer of the same target is not refused.
#[cfg(windows)]
#[test]
fn a_part_file_somebody_has_open_is_gone_when_the_writer_gives_up() {
    use std::os::windows::fs::OpenOptionsExt;
    let t = TempTree::new("hard-part-open");
    let p = LocalProvider::new();
    let ctl = Control::new();
    let part = t.native(&format!("f{PART_SUFFIX}"));
    let mut w = p.open_write(&t.path("f"), &WriteOptions::default(), &ctl).unwrap();
    w.write(b"half").unwrap();
    // the other program: reads, and shares everything (FILE_SHARE_READ | WRITE | DELETE)
    let looking = fs::OpenOptions::new().read(true).share_mode(7).open(&part).unwrap();
    w.abort();
    assert!(!part.exists(), "the part file is still there while somebody has it open");
    assert_eq!(names(&t, ""), Vec::<String>::new());
    let mut again = p.open_write(&t.path("f"), &WriteOptions::default(), &ctl).unwrap();
    again.write(b"whole").unwrap();
    again.commit(&Attrs::default()).unwrap();
    drop(looking);
    assert_eq!(fs::read(t.native("f")).unwrap(), b"whole");
    assert_eq!(names(&t, ""), vec!["f"]);
}

/// A folder that is read when the time is over, or after a cancel, says
/// which of the two it was, by every way to read one.
#[test]
fn a_folder_read_too_late_is_timed_out() {
    let t = TempTree::new("late-list");
    t.dir("d");
    t.file("d/f", b"");
    let p = LocalProvider::new();
    let stopped = Control::new();
    stopped.cancel();
    for (ctl, code) in [(Control::with_timeout(std::time::Duration::ZERO), Code::TimedOut), (stopped, Code::Cancelled)] {
        let list = p.list(&t.path("d"), &ctl, &mut |_| Ok(())).unwrap_err();
        let held = p.open_dir(&t.path("d"), false, &Control::new()).unwrap().unwrap().list(&ctl, &mut |_| Ok(())).unwrap_err();
        assert_eq!((list.code, held.code), (code.clone(), code));
    }
}

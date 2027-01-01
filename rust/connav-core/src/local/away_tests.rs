//! Tests of the rule for a link that leads away from this machine (see
//! "Links" in `local.rs`): what the engine does by itself (a listing and
//! its rescans, `stat`, a viewer's reader, the text of a link) stops at
//! such a link wherever it is among the names, and enters only what the
//! caller passed with its text (`allow.rs`).
//!
//! No test names a server. The place "away" is a folder of the test that
//! is marked as such a place (`mark_away`: it then counts as a network
//! drive on Windows and as a network mount on Unix), or, on Windows, a
//! named pipe of the test process, which counts who opens it.

use std::fs;
use std::thread::sleep;
use std::time::{Duration, Instant};

use super::*;
use crate::engine::Engine;
use crate::listing::{Listing, ListingOptions};
use crate::location::Location;
use crate::provider::{BROKEN, DIR, LINK, NETWORK_LINK};
#[cfg(windows)]
use crate::testutil::Rights;
use crate::testutil::{pairs, settle, TempTree};

fn at(t: &TempTree, rel: &str) -> Location {
    Location::local(&t.path(rel)).expect("a location")
}

/// A link `at` to the folder `target`: a symbolic link on Unix, a junction
/// on Windows.
fn folder_link(t: &TempTree, target: &str, at: &str) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native(target), t.native(at)).unwrap();
    #[cfg(windows)]
    t.junction(at, target);
}

/// A listing of `rel` that is complete, or has ended with its error.
fn listed(engine: &Engine, t: &TempTree, rel: &str, away: &Allowed) -> Listing {
    let l = engine.listing(&at(t, rel), ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
    settle(&l);
    l
}

/// The names of the rows, sorted, without the row `..`.
fn names(l: &Listing) -> Vec<String> {
    let mut out: Vec<String> = (0..l.count()).map(|i| l.row(i).unwrap().name.to_string_lossy()).filter(|n| n != "..").collect();
    out.sort();
    out
}

fn flags(l: &Listing, name: &str) -> u32 {
    (0..l.count()).map(|i| l.row(i).unwrap()).find(|r| r.name.to_string_lossy() == name).expect("the row").flags
}

/// The error is `network-link`, about the link `link`, with the text the
/// link has: what the caller passes back opens the way.
#[track_caller]
fn refused(e: &Error, t: &TempTree, link: &str) {
    assert_eq!((e.code.clone(), e.path.clone()), (Code::Other(NETWORK_LINK), Some(t.path(link))), "{e}");
    assert_eq!(e.link, Some(Text::from_os(fs::read_link(t.native(link)).unwrap().as_os_str())).map(|text| plain(&text)), "{e}");
}

/// The text of a link as the engine gives it: the standard library gives
/// that of a junction with a prefix.
fn plain(text: &Text) -> Text {
    let s = text.to_string_lossy();
    match s.strip_prefix("\\\\?\\") {
        Some(rest) if rest.as_bytes().get(1) == Some(&b':') => Text::from(rest),
        _ => text.clone(),
    }
}

fn wait_for(what: &str, mut done: impl FnMut() -> bool) {
    let began = Instant::now();
    while !done() {
        assert!(began.elapsed() < Duration::from_secs(30), "{what}");
        sleep(Duration::from_millis(2));
    }
}

/// Puts the folder `rel` aside and a link to `target` in its place, as
/// another program would.
fn swap_for_a_link(t: &TempTree, rel: &str, target: &str) {
    let aside = format!("{rel}-was");
    wait_for("the folder cannot be renamed", || fs::rename(t.native(rel), t.native(&aside)).is_ok());
    folder_link(t, target, rel);
}

/// The tree of most tests here: `away` is the place that is not on this
/// machine, `here/link` leads into it, `here/local` to a folder that is
/// on this machine, and `away/in/inner` from the place into itself. None:
/// this machine does not permit that one, and the test is skipped.
fn tree(tag: &str) -> Option<TempTree> {
    let t = TempTree::new(tag);
    for dir in ["away/in/deep", "away/in/sub", "here/plain/sub", "near/sub"] {
        t.dir(dir);
    }
    t.file("away/in/deep/f", b"far");
    t.file("away/in/sub/h", b"far!");
    t.file("here/plain/sub/h", b"here");
    t.file("near/sub/g", b"near");
    folder_link(&t, "away", "here/link");
    folder_link(&t, "near", "here/local");
    t.far_link("away/in/inner", "away/in/deep").then_some(t)
}

#[test]
fn a_listing_stops_at_a_link_that_leads_away() {
    let Some(t) = tree("away-listing") else { return };
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    // the link at the end of the path, and among its names
    for rel in ["here/link", "here/link/in", "here/link/in/deep"] {
        let l = listed(&engine, &t, rel, &Allowed::none());
        refused(&l.error().expect(rel), &t, "here/link");
        assert!(names(&l).is_empty(), "{rel}");
    }
    // a link the user said yes to is gone through
    let yes = pairs(&t, &["here/link"]);
    let l = listed(&engine, &t, "here/link/in", &yes);
    assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["deep".to_string(), "inner".to_string(), "sub".to_string()]));
    // a link that stays on this machine is gone through
    let l = listed(&engine, &t, "here/local/sub", &Allowed::none());
    assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["g".to_string()]));
    // the place by its own path is no link, and a link in it that stays in
    // it is none that leads away
    let l = listed(&engine, &t, "away/in", &Allowed::none());
    assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["deep".to_string(), "inner".to_string(), "sub".to_string()]));
    assert_eq!(flags(&l, "inner") & (LINK | DIR | BROKEN), LINK | DIR);
    let l = listed(&engine, &t, "away/in/inner", &Allowed::none());
    assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["f".to_string()]));
    // the look on the timer: a folder behind such a link has no time
    let (p, ctl) = (LocalProvider::new(), Control::new());
    assert_eq!(p.watch_time_checked(&t.path("here/link/in"), &Allowed::none(), &ctl), None);
    assert_eq!(p.watch_time_checked(&t.path("here/link"), &Allowed::none(), &ctl), None);
    assert!(p.watch_time_checked(&t.path("here/link/in"), &yes, &ctl).is_some());
    assert!(p.watch_time_checked(&t.path("here/link"), &yes, &ctl).is_some());
    assert!(p.watch_time_checked(&t.path("here/local/sub"), &Allowed::none(), &ctl).is_some());
    // the rows of the folder the links are in: the one that leads away is
    // a link, not a broken one, and nothing says what is behind it (on
    // Windows the link itself says that it is one to a folder), also when
    // the user said yes to it: the pairs are for the way to the folder
    for away in [&Allowed::none(), &yes] {
        let l = listed(&engine, &t, "here", away);
        assert_eq!(names(&l), ["link", "local", "plain"]);
        assert_eq!(flags(&l, "local") & (LINK | DIR | BROKEN), LINK | DIR);
        assert_eq!(flags(&l, "link") & (LINK | DIR | BROKEN), if cfg!(windows) { LINK | DIR } else { LINK });
    }
}

#[test]
fn stat_a_reader_and_the_text_of_a_link_stop_at_a_link_that_leads_away() {
    let Some(t) = tree("away-calls") else { return };
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    let stat = |rel: &str, follow: bool, away: &Allowed| engine.stat(&at(&t, rel), follow, away);
    // among the names, with and without `follow`; at the end with it
    refused(&stat("here/link/in/deep", false, &Allowed::none()).unwrap_err(), &t, "here/link");
    refused(&stat("here/link/in/deep/f", true, &Allowed::none()).unwrap_err(), &t, "here/link");
    refused(&stat("here/link", true, &Allowed::none()).unwrap_err(), &t, "here/link");
    // the link itself is an entry like any other
    let own = stat("here/link", false, &Allowed::none()).unwrap();
    assert_eq!(own.flags & (LINK | BROKEN), LINK);
    // with the pair, on the way and at the end
    assert_eq!(stat("here/link/in/deep/f", true, &yes).unwrap().stat.unwrap().size, Some(3));
    assert_eq!(stat("here/link", true, &yes).unwrap().flags & (LINK | DIR), DIR);
    // on this machine
    assert_eq!(stat("here/local/sub/g", true, &Allowed::none()).unwrap().stat.unwrap().size, Some(4));
    assert_eq!(stat("here/local", true, &Allowed::none()).unwrap().flags & (LINK | DIR), DIR);
    assert_eq!(stat("here/local", false, &Allowed::none()).unwrap().flags & (LINK | DIR | BROKEN), LINK | DIR);
    assert_eq!(stat("away/in/inner/f", false, &Allowed::none()).unwrap().stat.unwrap().size, Some(3));
    assert_eq!(stat("here/plain/none", false, &Allowed::none()).unwrap_err().code, Code::NotFound);
    assert_eq!(stat("here/link/none", false, &yes).unwrap_err().code, Code::NotFound);

    // the bytes of a file
    let read = |rel: &str, away: &Allowed| -> Result<Vec<u8>> {
        let mut r = engine.reader(&at(&t, rel), away)?;
        let mut buf = [0u8; 16];
        let n = r.read_at(0, &mut buf)?;
        Ok(buf[..n].to_vec())
    };
    refused(&read("here/link/in/deep/f", &Allowed::none()).unwrap_err(), &t, "here/link");
    assert_eq!(read("here/link/in/deep/f", &yes).unwrap(), b"far");
    assert_eq!(read("here/local/sub/g", &Allowed::none()).unwrap(), b"near");
    assert_eq!(read("here/plain/sub", &Allowed::none()).unwrap_err().code, Code::IsADirectory);

    // the text of a link, read from the link
    let text = |rel: &str, away: &Allowed| engine.link_text(&at(&t, rel), away);
    let held = text("here/link", &Allowed::none()).unwrap();
    assert!(held.to_string_lossy().ends_with("away"), "{held}");
    assert_eq!(held, LocalProvider::new().read_link(&t.path("here/link"), &Control::new()).unwrap());
    assert_eq!(text("here/link", &yes).unwrap(), held);
    refused(&text("here/link/in/inner", &Allowed::none()).unwrap_err(), &t, "here/link");
    assert!(text("here/link/in/inner", &yes).unwrap().to_string_lossy().ends_with("deep"));
    assert!(text("here/local", &Allowed::none()).unwrap().to_string_lossy().ends_with("near"));
    assert_eq!(text("here/plain", &Allowed::none()).unwrap_err().code, Code::InvalidArgument);
    assert_eq!(text("here/none", &Allowed::none()).unwrap_err().code, Code::NotFound);

    // a file that is open in a viewer, and a folder on its way becomes
    // such a link: the next read does not go there without its pair
    folder_link(&t, "away/in", "to-come");
    let coming = Allowed::new([(t.path("here/plain"), text("to-come", &Allowed::none()).unwrap())]);
    let mut shown = engine.reader(&at(&t, "here/plain/sub/h"), &Allowed::none()).unwrap();
    let mut named = engine.reader(&at(&t, "here/plain/sub/h"), &coming).unwrap();
    let mut buf = [0u8; 16];
    assert_eq!(shown.read_at(0, &mut buf).unwrap(), 4);
    assert_eq!(&buf[..4], b"here");
    swap_for_a_link(&t, "here/plain", "away/in");
    refused(&shown.read_at(0, &mut buf).unwrap_err(), &t, "here/plain");
    refused(&shown.refresh().unwrap_err(), &t, "here/plain");
    let n = named.read_at(0, &mut buf).unwrap();
    assert_eq!(&buf[..n], b"far!");
}

/// An archive is a file: the way to it is looked at as the way to any
/// file is, before the archive is opened.
#[test]
fn an_archive_behind_a_link_that_leads_away_is_not_opened() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("away-archive");
    t.dir("away");
    t.dir("here");
    t.file("away/m.zip", &zip_of(&[zm("z", b"zed")]));
    folder_link(&t, "away", "here/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    let listing = |file: &str, away: &Allowed| {
        let l = engine.listing(&inside(&t, file, ""), ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
        settle(&l);
        l
    };
    let l = listing("here/link/m.zip", &Allowed::none());
    refused(&l.error().expect("an error"), &t, "here/link");
    assert!(names(&l).is_empty());
    refused(&engine.stat(&inside(&t, "here/link/m.zip", "z"), false, &Allowed::none()).unwrap_err(), &t, "here/link");
    refused(&engine.reader(&inside(&t, "here/link/m.zip", "z"), &Allowed::none()).map(drop).unwrap_err(), &t, "here/link");
    // with the pair, and by its own path
    for (file, away) in [("here/link/m.zip", &yes), ("away/m.zip", &Allowed::none())] {
        let l = listing(file, away);
        assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["z".to_string()]), "{file}");
        assert_eq!(engine.stat(&inside(&t, file, "z"), false, away).unwrap().stat.unwrap().size, Some(3));
    }
    // the look on the timer goes the same way to the file
    let (p, path) = engine.shared().resolve(&inside(&t, "here/link/m.zip", "")).unwrap();
    let ctl = Control::new();
    assert_eq!(p.watch_time_checked(&path, &Allowed::none(), &ctl), None);
    assert!(p.watch_time_checked(&path, &yes, &ctl).is_some());
}

/// The folder a panel shows is replaced by a link that leads away, by
/// another program, and no key is pressed: the look on the timer does not
/// enter it. The listing ends with `network-link` and keeps the rows it
/// had. A listing that has the pair of the link does enter (and shows that
/// the look would have seen the other folder).
#[test]
fn a_shown_folder_that_becomes_a_link_away_is_not_entered() {
    let t = TempTree::new("away-swap");
    t.dir("shown");
    t.dir("away");
    t.file("shown/a", b"");
    t.file("away/secret", b"");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    folder_link(&t, "away", "to-come");
    let coming = Allowed::new([(t.path("shown"), engine.link_text(&at(&t, "to-come"), &Allowed::none()).unwrap())]);
    let every = |away: &Allowed| ListingOptions { check_every: Some(Duration::from_millis(20)), away: away.clone(), ..ListingOptions::default() };
    let guarded = engine.listing(&at(&t, "shown"), every(&Allowed::none())).unwrap();
    let named = engine.listing(&at(&t, "shown"), every(&coming)).unwrap();
    settle(&guarded);
    settle(&named);
    assert_eq!((names(&guarded), names(&named)), (vec!["a".to_string()], vec!["a".to_string()]));

    swap_for_a_link(&t, "shown", "away");
    wait_for("the look on the timer never sees the other folder", || {
        named.poll();
        guarded.poll();
        names(&named) == ["secret"]
    });
    wait_for("the listing does not end", || {
        guarded.poll();
        guarded.error().is_some()
    });
    refused(&guarded.error().unwrap(), &t, "shown");
    assert_eq!(names(&guarded), ["a"]);
    // and so it stays, look after look, and when the user asks again
    for _ in 0..10 {
        sleep(Duration::from_millis(10));
        guarded.poll();
        assert_eq!(names(&guarded), ["a"]);
    }
    guarded.refresh();
    settle(&guarded);
    refused(&guarded.error().unwrap(), &t, "shown");
    assert!(!names(&guarded).contains(&"secret".to_string()));
}

/// A folder on the way that cannot be read: the answer is the error (or
/// `network-link`, where the link can still be seen), never a listing
/// that went round it.
#[cfg(unix)]
#[test]
fn a_folder_on_the_way_that_cannot_be_read_is_the_error() {
    use std::os::unix::fs::PermissionsExt;
    if crate::sys::unix::euid() == 0 {
        eprintln!("the superuser reads every folder: the test is skipped");
        return;
    }
    let t = TempTree::new("away-locked");
    t.dir("locked/plain");
    t.dir("away/in");
    t.file("away/in/secret", b"");
    folder_link(&t, "away", "locked/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let yes = pairs(&t, &["locked/link"]);
    let mode = |bits: u32| fs::set_permissions(t.native("locked"), fs::Permissions::from_mode(bits)).unwrap();
    // its names can be passed, and it cannot be listed
    mode(0o100);
    assert_eq!(listed(&engine, &t, "locked", &Allowed::none()).error().unwrap().code, Code::Permission);
    refused(&listed(&engine, &t, "locked/link/in", &Allowed::none()).error().unwrap(), &t, "locked/link");
    assert!(listed(&engine, &t, "locked/plain", &Allowed::none()).error().is_none());
    // nothing of it can be passed: with either way of listing
    mode(0o000);
    for rel in ["locked/link/in", "locked/link", "locked/plain", "locked"] {
        for away in [&Allowed::none(), &yes] {
            let l = listed(&engine, &t, rel, away);
            assert_eq!((l.error().map(|e| e.code), names(&l).len()), (Some(Code::Permission), 0), "{rel} {away:?}");
        }
        assert_eq!(engine.stat(&at(&t, rel), true, &Allowed::none()).map(drop).map_err(|e| e.code), if rel == "locked" { Ok(()) } else { Err(Code::Permission) }, "{rel}");
    }
    mode(0o700);
}

/// The same on Windows: a folder nobody may list. The names below it can
/// be passed (the system checks no folder on the way for that), so the
/// link in it is seen for what it is.
#[cfg(windows)]
#[test]
fn a_folder_on_the_way_that_cannot_be_read_is_the_error() {
    let t = TempTree::new("away-locked");
    t.dir("locked/plain");
    t.dir("away/in");
    t.file("away/in/secret", b"");
    folder_link(&t, "away", "locked/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    // nobody (S-1-1-0) may read the names of the folder, until the test
    // ends one way or the other
    let denied = Rights::change(&t, "locked", &["/deny", "*S-1-1-0:(RD)"]);
    let l = listed(&engine, &t, "locked", &Allowed::none());
    assert_eq!((l.error().map(|e| e.code), names(&l).len()), (Some(Code::Permission), 0));
    for rel in ["locked/link/in", "locked/link"] {
        let l = listed(&engine, &t, rel, &Allowed::none());
        refused(&l.error().expect(rel), &t, "locked/link");
        assert!(names(&l).is_empty());
    }
    assert!(listed(&engine, &t, "locked/plain", &Allowed::none()).error().is_none());
    drop(denied);
    assert!(listed(&engine, &t, "locked", &Allowed::none()).error().is_none());
}

/// Windows: a folder that the user may pass but not open, not even for
/// its attributes (the system asks no folder on the way for leave). A
/// link below it that stays on this machine is gone through, one that
/// leads away is that, and a file nobody may open is still an entry of
/// its folder.
#[cfg(windows)]
#[test]
fn a_folder_that_can_only_be_passed_hides_no_link() {
    let t = TempTree::new("away-passed");
    t.dir("locked/in/plain");
    t.file("locked/in/plain/g.txt", b"g");
    t.file("locked/in/closed.txt", b"12345");
    t.dir("away/in");
    t.file("away/in/far", b"far");
    folder_link(&t, "locked/in/plain", "locked/in/local");
    folder_link(&t, "locked/in/plain", "locked/in/shut");
    folder_link(&t, "away", "locked/in/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let _shut = Rights::change(&t, "locked/in/shut", &["/inheritance:r"]);
    assert!(crate::sys::windows::open_for_attributes(&t.native("locked/in/shut"), false).is_err(), "the link can be opened: the test proves nothing");
    assert!(fs::read_dir(t.native("locked/in/plain")).is_ok(), "the rights of the folder were changed, not those of the link");
    // everybody may do everything below `in`; `locked` and the one file
    // have no entry for anybody
    let _in = Rights::change(&t, "locked/in", &["/grant", "*S-1-1-0:(OI)(CI)F"]);
    let _closed = Rights::change(&t, "locked/in/closed.txt", &["/inheritance:r"]);
    let _locked = Rights::change(&t, "locked", &["/inheritance:r"]);
    assert!(fs::read_dir(t.native("locked")).is_err(), "the folder can be read: the test proves nothing");
    assert!(fs::metadata(t.native("locked/in/local/g.txt")).is_ok(), "the system does not pass the folder");
    assert_eq!(listed(&engine, &t, "locked", &Allowed::none()).error().map(|e| e.code), Some(Code::Permission));

    for rel in ["locked/in/local", "locked/in/plain"] {
        let l = listed(&engine, &t, rel, &Allowed::none());
        assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["g.txt".to_string()]), "{rel}");
    }
    assert!(engine.reader(&at(&t, "locked/in/local/g.txt"), &Allowed::none()).is_ok());
    assert_eq!(engine.stat(&at(&t, "locked/in/local"), true, &Allowed::none()).unwrap().flags & (LINK | DIR), DIR);
    assert_eq!(engine.stat(&at(&t, "locked/in/local"), false, &Allowed::none()).unwrap().flags & (LINK | DIR), LINK | DIR);
    // a link that leads away is that, there too, and nothing behind it is
    // asked
    refused(&engine.stat(&at(&t, "locked/in/link"), true, &Allowed::none()).unwrap_err(), &t, "locked/in/link");
    refused(&listed(&engine, &t, "locked/in/link/in", &Allowed::none()).error().expect("an error"), &t, "locked/in/link");
    refused(&engine.reader(&at(&t, "locked/in/link/in/far"), &Allowed::none()).map(drop).unwrap_err(), &t, "locked/in/link");
    // a file that cannot be opened is the entry its folder has, with and
    // without `follow`; it cannot be read
    for follow in [false, true] {
        let entry = engine.stat(&at(&t, "locked/in/closed.txt"), follow, &Allowed::none()).expect("the entry of the folder");
        assert_eq!((entry.flags & (LINK | DIR), entry.stat.as_ref().and_then(|s| s.size)), (0, Some(5)), "{follow}");
    }
    assert_eq!(engine.reader(&at(&t, "locked/in/closed.txt"), &Allowed::none()).map(drop).unwrap_err().code, Code::Permission);
    assert_eq!(engine.stat(&at(&t, "locked/in/none.txt"), false, &Allowed::none()).unwrap_err().code, Code::NotFound);
    // a link that cannot be opened: it is the entry its folder has, a
    // link; where it leads is not known, so nothing goes through it, at
    // the end of a path and on the way
    assert_eq!(engine.stat(&at(&t, "locked/in/shut"), false, &Allowed::none()).unwrap().flags & LINK, LINK);
    assert_eq!(engine.stat(&at(&t, "locked/in/shut"), true, &Allowed::none()).unwrap_err().code, Code::Permission);
    assert_eq!(engine.stat(&at(&t, "locked/in/shut/g.txt"), false, &Allowed::none()).unwrap_err().code, Code::Permission);
    assert_eq!(listed(&engine, &t, "locked/in/shut", &Allowed::none()).error().map(|e| e.code), Some(Code::Permission));
    assert_eq!(engine.reader(&at(&t, "locked/in/shut/g.txt"), &Allowed::none()).map(drop).unwrap_err().code, Code::Permission);
}

/// Windows: a symbolic link of the Linux subsystem (made there with an
/// absolute target) is a link with its text, and nothing goes through it.
#[cfg(windows)]
#[test]
fn a_link_of_the_linux_subsystem_is_a_link_that_is_not_followed() {
    use crate::sys::windows::create_raw_lx_link;
    let t = TempTree::new("away-lx");
    t.dir("d");
    t.file("d/real", b"x");
    create_raw_lx_link("/mnt/c/some where/real", None, &t.native("d/lx")).unwrap();
    create_raw_lx_link("", Some(b"\x02\x00"), &t.native("d/odd")).unwrap();
    let engine = Engine::new();
    // without a pair and with one, where there is a text for it: the same
    // codes
    let yes = pairs(&t, &["d/lx"]);
    for away in [&Allowed::none(), &yes] {
        assert_eq!(engine.link_text(&at(&t, "d/lx"), away).unwrap().to_string_lossy(), "/mnt/c/some where/real", "{away:?}");
        assert_eq!(engine.link_text(&at(&t, "d/odd"), away).unwrap_err().code, Code::Unsupported, "{away:?}");
        assert_eq!(engine.stat(&at(&t, "d/lx"), false, away).unwrap().flags & (LINK | DIR), LINK, "{away:?}");
        // (one without a text: `network-link`, and there is nothing a
        // caller could pass back)
        for (link, code) in [("d/lx", Code::Unsupported), ("d/odd", Code::Other(NETWORK_LINK))] {
            let is = |e: Error, what: &str| assert_eq!((e.code, e.link), (code.clone(), None), "{link} {what} {away:?}");
            for name in [link.to_string(), format!("{link}/below")] {
                is(engine.stat(&at(&t, &name), true, away).unwrap_err(), "stat");
                is(engine.reader(&at(&t, &name), away).map(drop).unwrap_err(), "reader");
                is(listed(&engine, &t, &name, away).error().expect("an error"), "listing");
            }
            is(engine.stat(&at(&t, &format!("{link}/below")), false, away).unwrap_err(), "stat below");
            is(engine.link_text(&at(&t, &format!("{link}/below")), away).unwrap_err(), "link text below");
        }
        // what the system refuses for another reason stays what it is
        assert_eq!(engine.stat(&at(&t, "d/real/below"), true, away).unwrap_err().code, Code::NotFound, "{away:?}");
    }
    // the rows of the folder: links, and the folder is listed
    let l = listed(&engine, &t, "d", &Allowed::none());
    assert_eq!((l.error().map(|e| e.code), names(&l)), (None, vec!["lx".to_string(), "odd".to_string(), "real".to_string()]));
    assert_eq!(flags(&l, "lx") & (LINK | DIR), LINK);
    assert_eq!(flags(&l, "odd") & (LINK | DIR), LINK);
}

/// The text of what is no link is asked for: one error, by itself and
/// where the user named the place.
#[test]
fn what_is_no_link_has_no_text_either_way() {
    let t = TempTree::new("away-nolink");
    t.dir("d");
    t.file("f", b"f");
    let engine = Engine::new();
    for name in ["f", "d"] {
        let some = Allowed::new([(t.path(name), Text::from("text"))]);
        for away in [&Allowed::none(), &some] {
            assert_eq!(engine.link_text(&at(&t, name), away).unwrap_err().code, Code::InvalidArgument, "{name}");
        }
    }
}

/// Windows: the entry of a folder that a name stands for, when the entry
/// cannot be opened and its folder is read instead.
#[cfg(windows)]
#[test]
fn the_entry_a_name_stands_for() {
    let pick = |name: &str, entries: &[&str]| {
        let mut by = ByName::new(&Text::from(name));
        for (i, entry) in entries.iter().enumerate() {
            if !by.take(&Text::from(*entry), i) {
                break;
            }
        }
        by.found(true)
    };
    // the name itself, whatever comes close before it
    assert_eq!(pick("File.txt", &["a", "file.TXT", "FILE.txt", "File.txt", "file.txt"]), Some(3));
    // ... also when one entry alone does, before it and after it
    assert_eq!(pick("File.txt", &["FILE.TXT", "File.txt"]), Some(1));
    assert_eq!(pick("File.txt", &["File.txt", "FILE.TXT"]), Some(0));
    // one entry that differs in case only
    assert_eq!(pick("File.txt", &["a", "FILE.TXT", "b"]), Some(1));
    // two of them (a folder that tells case apart): none is guessed
    assert_eq!(pick("File.txt", &["file.txt", "a", "FILE.TXT"]), None);
    assert_eq!(pick("File.txt", &["a", "b"]), None);
    assert_eq!(pick("File.txt", &[]), None);
}

/// Windows: the folder is not read to its end, because the read fails or
/// the caller gives up. What was seen until then may lack the entry with
/// exactly the name, so one that only comes close is not taken for it.
#[cfg(windows)]
#[test]
fn a_folder_that_was_not_read_to_its_end_gives_no_close_match() {
    use crate::sys::windows as win;
    let t = TempTree::new("away-cut");
    t.dir("d");
    for i in 0..2000 {
        t.file(&format!("d/later than the twin, and long, so that a buffer holds few {i:04}"), b"");
    }
    t.file("d/an entry.txt", b"twin");
    let dir = win::open_dir_nofollow(&t.native("d")).unwrap();
    let name = |n: &str| Text::from(n);
    let own = name("an entry.txt");
    let other = name("AN ENTRY.txt");
    let picked = |name: &Text, stop: &dyn Fn() -> bool| entry_called(name, |each| win::read_dir_handle_each(&dir, stop, each)).map(|e| e.name);
    // read to its end: the exact one, and the close one as the only one
    assert_eq!(picked(&own, &|| false), Some(own.clone()));
    assert_eq!(picked(&other, &|| false), Some(own.clone()));
    // given up after the buffer that holds the twin and before the last one
    let looks = std::cell::Cell::new(0);
    let second = || looks.replace(looks.get() + 1) == 1;
    assert_eq!(picked(&other, &second), None);
    assert_eq!(looks.get(), 2, "the folder was read in one go");
    looks.set(0);
    assert_eq!(picked(&own, &second), Some(own.clone()));
    // the read fails between the twin and the exact name
    let entry = |n: &str| {
        let mut e = None;
        win::read_dir_handle_each(&dir, &|| false, &mut |item| {
            e = Some(item);
            false
        })
        .unwrap();
        win::FindData { name: name(n), ..e.unwrap() }
    };
    let cut = |seen: &[&str], fails: bool| {
        entry_called(&own, |each| {
            for n in seen {
                if !each(entry(n)) {
                    return Ok(());
                }
            }
            if fails { Err(io::Error::from_raw_os_error(59)) } else { Ok(()) }
        })
        .map(|e| e.name)
    };
    assert_eq!(cut(&["AN ENTRY.TXT"], true), None);
    assert_eq!(cut(&["AN ENTRY.TXT"], false), Some(name("AN ENTRY.TXT")));
    assert_eq!(cut(&["AN ENTRY.TXT", "an entry.txt"], true), Some(own.clone()));
}

/// Windows, where the system does not take the flag that keeps an open
/// from following links (a seam says so for this thread). A name that
/// cannot be looked at is then not passed: the open that would come next
/// follows what that name is. And where the root says that the flag holds
/// and the open is made without it all the same, what that open found is
/// not taken.
#[cfg(windows)]
#[test]
fn a_name_that_cannot_be_looked_at_is_not_passed_without_the_flag() {
    use crate::sys::windows::{create_raw_junction, FlagUnknown};
    let t = TempTree::new("away-noflag");
    t.dir("d");
    t.dir("far");
    t.file("far/below", b"far");
    folder_link(&t, "far", "d/shut");
    // a link whose text ends above the name that cannot be looked at
    create_raw_junction(&format!("\\??\\{}\\d\\shut\\..", t.root.to_string_lossy()), &t.native("d/via")).unwrap();
    let _shut = Rights::change(&t, "d/shut", &["/inheritance:r"]);
    assert!(crate::sys::windows::open_for_attributes(&t.native("d/shut"), false).is_err(), "the link can be opened: the test proves nothing");
    let engine = Engine::new();
    let stat = |rel: &str, follow: bool| engine.stat(&at(&t, rel), follow, &Allowed::none()).map(|e| e.flags & (LINK | DIR)).map_err(|e| e.code);
    // with the flag: the name is passed, and the next open says that it
    // was a link; a text that ends above it is the folder there
    assert_eq!(stat("d/shut/below", false), Err(Code::Permission));
    assert_eq!(stat("d/via", true), Ok(DIR));
    {
        // no flag, and the root says so: no open goes beyond the name
        let seam = FlagUnknown::new(true);
        assert_eq!(stat("far/below", false), Ok(0));
        assert!(!seam.opened().is_empty(), "the seam is not in the way: the test proves nothing");
        assert_eq!(stat("d/shut/below", false), Err(Code::Permission));
        assert_eq!(stat("d/via", true), Err(Code::Permission));
        let opened = seam.opened();
        assert!(!opened.iter().any(|names| names.contains("\\shut\\")), "{opened:?}");
    }
    {
        // the root says that the flag holds, the open is made without it
        let seam = FlagUnknown::new(false);
        assert_eq!(stat("d/shut/below", false), Err(Code::Permission));
        assert!(seam.opened().iter().any(|names| names.ends_with("\\shut\\below")), "the open was not made: the test proves nothing");
        assert_eq!(stat("d/via", true), Err(Code::Permission));
    }
    assert_eq!(stat("d/via", true), Ok(DIR));
}

/// One listing has one bound for the names it looks at for all its links
/// together: a folder of links whose texts walk in place (`a/../a/../..`)
/// is listed in the time of 65,536 looks, and the links it did not get
/// through are shown without what they lead to. Ordinary links beside
/// them are all looked at.
#[test]
fn a_listing_has_one_bound_for_all_its_links() {
    const TURNS: usize = 500;
    const WALKERS: usize = 240;
    const PLAIN: usize = 100;
    let t = TempTree::new("away-bound");
    t.dir("in/a");
    t.file("in/f", b"f");
    t.dir("marked");
    // where no network mount exists the kernel follows a link itself, and
    // has its own bounds: this folder makes the engine walk
    let _mark = mark_away(&t.native("marked"));
    // On Unix the links lead to the folder `a`, and a link that was not
    // looked at is no folder. On Windows they are junctions (which say
    // "folder" themselves) that lead to the file `f`, and a link that was
    // looked at is no folder.
    let link = |name: String, turns: usize| {
        #[cfg(unix)]
        std::os::unix::fs::symlink(format!("{}a", "a/../".repeat(turns)), t.native(&name)).unwrap();
        #[cfg(windows)]
        {
            let to = format!("\\??\\{}\\{}f", t.path("in").to_string_lossy(), "a\\..\\".repeat(turns));
            crate::sys::windows::create_raw_junction(&to, &t.native(&name)).unwrap();
        }
    };
    for i in 0..WALKERS {
        link(format!("in/walk{i:03}"), TURNS);
    }
    // (their names come after those of the walkers, where a folder is read
    // in the order of its names; on Windows their texts have a `.` in
    // them, so that they are gone through name by name too)
    for i in 0..PLAIN {
        #[cfg(unix)]
        link(format!("in/zplain{i:03}"), 0);
        #[cfg(windows)]
        {
            let to = format!("\\??\\{}\\.\\f", t.path("in").to_string_lossy());
            crate::sys::windows::create_raw_junction(&to, &t.native(&format!("in/zplain{i:03}"))).unwrap();
        }
    }
    let engine = Engine::new();
    let began = Instant::now();
    {
        let l = listed(&engine, &t, "in", &Allowed::none());
        assert!(l.error().is_none());
        assert_eq!(names(&l).len(), WALKERS + PLAIN + 2);
        let looked_at = |name: &str| {
            let f = flags(&l, name);
            assert_eq!(f & (LINK | BROKEN), LINK, "{name}");
            (f & DIR != 0) == cfg!(unix)
        };
        assert!((0..PLAIN).all(|i| looked_at(&format!("zplain{i:03}"))), "an ordinary link was not looked at");
        let through = (0..WALKERS).filter(|i| looked_at(&format!("walk{i:03}"))).count();
        // each walker has about 1000 names, of which the first 64 are free
        assert!((60..=75).contains(&through), "{through} of {WALKERS} links were gone through");
    }
    assert!(began.elapsed() < Duration::from_secs(120), "{:?}", began.elapsed());
}

/// Windows, with the system's own count: links whose texts name a pipe of
/// this process. Whatever the engine does by itself with a path through
/// such a link, or with a folder that became one, the pipe is not opened.
#[cfg(windows)]
#[test]
fn nothing_on_the_way_opens_what_a_link_names() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("away-pipe");
    t.dir("src");
    t.dir("shown");
    t.file("shown/a", b"");
    create_raw_junction(&trap.native(), &t.native("src/junction")).unwrap();
    let mut links = vec!["junction"];
    // symbolic links, where this user may make them: the system follows
    // the one to a file to the pipe
    let symbolic = std::os::windows::fs::symlink_dir(trap.text(), t.native("src/symlink")).is_ok();
    if symbolic {
        std::os::windows::fs::symlink_file(trap.text(), t.native("src/filelink")).unwrap();
        links.extend(["symlink", "filelink"]);
    } else {
        eprintln!("symbolic links are not permitted here: the test has no proof that the pipe counts");
    }
    assert_eq!(trap.tries(), 0, "making the links opened the pipe");
    let engine = Engine::new();
    for link in &links {
        let own = format!("src/{link}");
        for rel in [own.clone(), format!("{own}/below"), format!("{own}/below/deeper")] {
            refused(&listed(&engine, &t, &rel, &Allowed::none()).error().expect("an error"), &t, &own);
            refused(&engine.stat(&at(&t, &rel), true, &Allowed::none()).unwrap_err(), &t, &own);
            refused(&engine.reader(&at(&t, &rel), &Allowed::none()).map(drop).unwrap_err(), &t, &own);
            if rel != own {
                refused(&engine.stat(&at(&t, &rel), false, &Allowed::none()).unwrap_err(), &t, &own);
                refused(&engine.link_text(&at(&t, &rel), &Allowed::none()).unwrap_err(), &t, &own);
            }
        }
        let held = engine.link_text(&at(&t, &own), &Allowed::none()).unwrap().to_string_lossy();
        assert!(held.contains("pipe"), "{held}");
        assert_eq!(engine.stat(&at(&t, &own), false, &Allowed::none()).unwrap().flags & (LINK | BROKEN), LINK);
    }
    // the rows of the folder the links are in
    let l = listed(&engine, &t, "src", &Allowed::none());
    assert_eq!(names(&l).len(), links.len());
    assert_eq!(trap.tries(), 0, "a call of the engine opened the pipe");

    // the folder a listing shows becomes such a link
    let shown = engine.listing(&at(&t, "shown"), ListingOptions { check_every: Some(Duration::from_millis(20)), ..ListingOptions::default() }).unwrap();
    settle(&shown);
    assert_eq!(names(&shown), ["a"]);
    wait_for("the folder cannot be renamed", || fs::rename(t.native("shown"), t.native("shown-was")).is_ok());
    if symbolic {
        std::os::windows::fs::symlink_file(trap.text(), t.native("shown")).unwrap();
    } else {
        create_raw_junction(&trap.native(), &t.native("shown")).unwrap();
    }
    wait_for("the listing does not end", || {
        shown.poll();
        shown.error().is_some()
    });
    refused(&shown.error().unwrap(), &t, "shown");
    assert_eq!(names(&shown), ["a"]);
    shown.refresh();
    settle(&shown);
    refused(&shown.error().unwrap(), &t, "shown");
    assert_eq!(trap.tries(), 0, "the look on the timer opened the pipe");
    drop(shown);

    // and the pipe does count a call that follows: the system's own, through
    // the link to a file. (The system does not follow a link to a folder,
    // of either kind, to a pipe, and an open that asks for a folder counts
    // nobody: for a listing the count alone proves nothing; the tests with
    // a marked folder do.)
    if symbolic {
        let _ = fs::metadata(t.native("src/symlink"));
        assert_eq!(trap.tries(), 0);
        let _ = fs::metadata(t.native("src/filelink"));
        assert_eq!(trap.tries(), 1, "the pipe did not see the system follow the link");
    }
}

/// A reader of a member that is open looks at the archive before each
/// read. A folder on the way that became a link that leads away since is
/// not gone through: not for the look, and not to open the archive again.
/// The same for an archive in an archive. A reader that has the pair of the
/// link does go there (and shows that there was something to go to).
#[test]
fn an_open_reader_of_a_member_goes_by_no_link_that_came_later() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("away-reader");
    let near = zip_of(&[zm("z", b"near")]);
    let far = zip_of(&[zm("z", b"far away")]);
    t.dir("shown");
    t.dir("away");
    t.file("shown/m.zip", &near);
    t.file("away/m.zip", &far);
    t.file("shown/o.zip", &zip_of(&[zm("m.zip", &near)]));
    t.file("away/o.zip", &zip_of(&[zm("m.zip", &far)]));
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    folder_link(&t, "away", "to-come");
    let coming = Allowed::new([(t.path("shown"), engine.link_text(&at(&t, "to-come"), &Allowed::none()).unwrap())]);
    let deep = Location::nested("zip", &inside(&t, "shown/o.zip", "m.zip"), &Text::from("z"));
    for place in [inside(&t, "shown/m.zip", "z"), deep] {
        let mut guarded = engine.reader(&place, &Allowed::none()).unwrap();
        let mut idle = engine.reader(&place, &Allowed::none()).unwrap();
        let mut named = engine.reader(&place, &coming).unwrap();
        let read = |r: &mut Box<dyn crate::provider::Reader>| {
            let mut buf = [0u8; 16];
            r.read_at(0, &mut buf).map(|n| buf[..n].to_vec())
        };
        assert_eq!((read(&mut guarded).unwrap(), read(&mut named).unwrap()), (b"near".to_vec(), b"near".to_vec()));
        swap_for_a_link(&t, "shown", "away");
        assert_eq!(read(&mut named).unwrap(), b"far away");
        for _ in 0..3 {
            refused(&read(&mut guarded).unwrap_err(), &t, "shown");
            refused(&guarded.refresh().unwrap_err(), &t, "shown");
        }
        refused(&read(&mut idle).unwrap_err(), &t, "shown");
        // the folder is back, and so is the member
        #[cfg(unix)]
        fs::remove_file(t.native("shown")).unwrap();
        #[cfg(windows)]
        fs::remove_dir(t.native("shown")).unwrap();
        wait_for("the folder cannot be renamed", || fs::rename(t.native("shown-was"), t.native("shown")).is_ok());
        assert_eq!(read(&mut guarded).unwrap(), b"near");
    }
}

/// The same with the system's own count, for an archive that has the name
/// of a pipe, behind a link to the folder of the pipes: nothing opens it.
#[cfg(windows)]
#[test]
fn an_open_reader_of_a_member_opens_no_pipe() {
    use crate::archive::tests::{zip_of, zm};
    use crate::sys::windows::PipeTrap;
    let t = TempTree::new("away-reader-pipe");
    // (the name of the pipe has no ending that says what it is)
    let inside = |file: &str, member: &str| Location::nested("zip", &at(&t, file), &Text::from(member));
    let trap = PipeTrap::new().unwrap();
    let name = trap.text()["\\\\.\\pipe\\".len()..].to_string();
    t.dir("d");
    if std::os::windows::fs::symlink_dir("\\\\.\\pipe\\", t.native("probe")).is_err() {
        return eprintln!("symbolic links are not permitted here: the test proves nothing");
    }
    t.file(&format!("d/{name}"), &zip_of(&[zm("z", b"near")]));
    let engine = Engine::new();
    let place = inside(&format!("d/{name}"), "z");
    let mut guarded = engine.reader(&place, &Allowed::none()).unwrap();
    let text = engine.link_text(&at(&t, "probe"), &Allowed::none()).unwrap();
    let mut named = engine.reader(&place, &Allowed::new([(t.path("d"), text)])).unwrap();
    fs::rename(t.native("d"), t.native("was")).unwrap();
    std::os::windows::fs::symlink_dir("\\\\.\\pipe\\", t.native("d")).unwrap();
    let mut buf = [0u8; 8];
    let read = guarded.read_at(0, &mut buf).map_err(|e| e.code);
    let again = guarded.refresh().map_err(|e| e.code);
    let l = engine.listing(&inside(&format!("d/{name}"), ""), ListingOptions { check_every: None, ..ListingOptions::default() }).unwrap();
    settle(&l);
    assert_eq!(trap.tries(), 0, "the pipe was opened: {read:?} {again:?} {:?}", l.error());
    assert_eq!((read, again), (Err(Code::Other(NETWORK_LINK)), Err(Code::Other(NETWORK_LINK))));
    // the count works: with the pair the pipe is opened
    let _ = named.read_at(0, &mut buf);
    assert!(trap.tries() > 0, "the pipe does not count: the test proves nothing");
}

/// A plain call for a link in a folder that can be passed and not read: the
/// way of the link is looked at all the same, and one that leads away is
/// refused. It is not handed to the system because the look did not work.
#[cfg(unix)]
#[test]
fn a_link_in_a_folder_that_cannot_be_read_is_looked_at() {
    use std::os::unix::fs::PermissionsExt;
    if crate::sys::unix::euid() == 0 {
        return eprintln!("the superuser reads every folder: the test is skipped");
    }
    let t = TempTree::new("away-unread");
    for dir in ["away", "near", "locked"] {
        t.dir(dir);
    }
    t.file("away/f", b"far away");
    t.file("near/f", b"near");
    for (target, at) in [("away", "far-dir"), ("away/f", "far-file"), ("near", "near-dir"), ("near/f", "near-file")] {
        folder_link(&t, target, &format!("locked/{at}"));
    }
    let _mark = mark_away(&t.native("away"));
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    struct Back(std::path::PathBuf);
    impl Drop for Back {
        fn drop(&mut self) {
            let _ = fs::set_permissions(&self.0, fs::Permissions::from_mode(0o700));
        }
    }
    let _back = Back(t.native("locked"));
    fs::set_permissions(t.native("locked"), fs::Permissions::from_mode(0o100)).unwrap();
    let read = |rel: &str| {
        let mut buf = [0u8; 16];
        let mut r = p.open_read(&t.path(rel), &ctl)?;
        r.read_at(0, &mut buf).map(|n| buf[..n].to_vec())
    };
    refused(&read("locked/far-file").unwrap_err(), &t, "locked/far-file");
    refused(&p.open_view(&t.path("locked/far-file"), &ctl).map(drop).unwrap_err(), &t, "locked/far-file");
    assert!(p.stat(&t.path("locked/far-file"), true, &ctl).is_err());
    // and what stays here is read
    assert_eq!(read("locked/near-file").unwrap(), b"near");
    assert_eq!(p.stat(&t.path("locked/near-file"), true, &ctl).unwrap().stat.unwrap().size, Some(4));
}

/// The same where the system cannot say where the folder is, because its
/// path is longer than any it gives: no link in it is followed then, since
/// nobody knows where one would lead. The file next to the links is read.
#[cfg(target_os = "linux")]
#[test]
fn a_link_in_a_folder_nobody_can_name_is_not_followed() {
    let t = TempTree::new("away-long");
    t.dir("away");
    t.file("away/f", b"far away");
    // two ways of 3000 characters each, behind a short link each
    let long = vec!["d".repeat(200); 15].join("/");
    t.dir(&format!("one/{long}"));
    std::os::unix::fs::symlink(t.native(&format!("one/{long}")), t.native("s1")).unwrap();
    t.dir(&format!("s1/{long}"));
    std::os::unix::fs::symlink(format!("s1/{long}"), t.native("s2")).unwrap();
    std::os::unix::fs::symlink(t.native("away/f"), t.native("s2/link")).unwrap();
    t.file("s2/plain", b"here");
    let _mark = mark_away(&t.native("away"));
    assert!(fs::read_link("/proc/self/fd/0").is_ok(), "no /proc: the test proves nothing");
    let p = crate::local::LocalProvider::new();
    let ctl = Control::new();
    let e = p.open_read(&t.path("s2/link"), &ctl).map(drop).unwrap_err();
    assert_eq!(e.code, Code::Other(NETWORK_LINK), "{e}");
    assert!(p.open_read(&t.path("s2/plain"), &ctl).is_ok());
}

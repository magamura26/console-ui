//! Tests of the links a caller passes (`allow.rs`): a link that leads away
//! is gone through only with the pair of its location and the text it has
//! at that moment, and every such link on a way needs its own.
//!
//! No test names a server: the places away are folders of the test that are
//! marked (`mark_away`), two marked folders being two servers, or, on
//! Windows, a named pipe of the test process that counts who opens it. (So
//! no test here has two spellings of one server; what makes two of them the
//! same is the comparison of the names in `follow.rs`.)

use std::fs;
use std::time::{Duration, Instant};

use super::*;
use crate::engine::Engine;
use crate::listing::{Listing, ListingOptions};
use crate::location::Location;
use crate::provider::{reason, Dir, NETWORK_LINK};
#[cfg(windows)]
use crate::testutil::Rights;
use crate::testutil::{pairs, settle, TempTree};

fn at(t: &TempTree, rel: &str) -> Location {
    Location::local(&t.path(rel)).expect("a location")
}

fn folder_link(t: &TempTree, target: &str, at: &str) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native(target), t.native(at)).unwrap();
    #[cfg(windows)]
    t.junction(at, target);
}

fn unlink(t: &TempTree, at: &str) {
    #[cfg(unix)]
    fs::remove_file(t.native(at)).unwrap();
    #[cfg(windows)]
    fs::remove_dir(t.native(at)).unwrap();
}

fn names(l: &Listing) -> Vec<String> {
    let mut out: Vec<String> = (0..l.count()).map(|i| l.row(i).unwrap().name.to_string_lossy()).filter(|n| n != "..").collect();
    out.sort();
    out
}

fn wait_for(what: &str, mut done: impl FnMut() -> bool) {
    let began = Instant::now();
    while !done() {
        assert!(began.elapsed() < Duration::from_secs(30), "{what}");
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// The link an error says is not passed, below the test folder with `/`,
/// and whether it has a text. Any other error is its code.
fn stopped(t: &TempTree, e: &Error) -> String {
    if e.code != Code::Other(NETWORK_LINK) {
        return format!("{}", e.code.as_str());
    }
    let path = e.path.as_ref().expect("the link").to_string_lossy();
    let below = &path[t.root.to_string_lossy().len() + 1..];
    format!("{}{}", below.replace('\\', "/"), if e.link.is_some() { "" } else { " ?" })
}

/// What every call that looks at a place says of the folder `folder` (which
/// has a file `f` and, for the text, a link `l`): `None` when it got there,
/// else where it stopped. They must all say the same.
fn looks(engine: &Engine, t: &TempTree, folder: &str, away: &Allowed) -> Option<String> {
    let file = format!("{folder}/f");
    let ctl = Control::new();
    let listing = engine.listing(&at(t, folder), ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
    settle(&listing);
    let answers = [
        ("stat of the folder", engine.stat(&at(t, folder), true, away).map(drop)),
        ("stat", engine.stat(&at(t, &file), false, away).map(drop)),
        ("stat, followed", engine.stat(&at(t, &file), true, away).map(drop)),
        ("listing", listing.error().map_or(Ok(()), Err)),
        ("names", engine.names(&at(t, folder), away, &ctl).map(drop)),
        ("reader", engine.reader(&at(t, &file), away).map(drop)),
        ("link text", engine.link_text(&at(t, &format!("{folder}/l")), away).map(drop)),
        // (it is no archive: that it was read is what counts)
        ("probe", crate::archive::probe(engine.shared(), &at(t, &file), away, &ctl).map(drop)),
        ("watch", match engine.shared().resolve(&at(t, folder)).unwrap().0.watch_time_checked(&t.path(folder), away, &ctl) {
            Some(_) => Ok(()),
            // (it has no error to give)
            None => Err(engine.stat(&at(t, folder), true, away).unwrap_err()),
        }),
    ];
    let first = answers[0].1.as_ref().err().map(|e| stopped(t, e));
    for (what, answer) in &answers {
        assert_eq!(answer.as_ref().err().map(|e| stopped(t, e)), first, "{folder}: {what}");
    }
    first
}

/// `folder` with what `looks` asks for in it.
fn furnish(t: &TempTree, folder: &str) {
    t.dir(&format!("{folder}/sub"));
    t.file(&format!("{folder}/f"), folder.as_bytes());
    folder_link(t, &format!("{folder}/sub"), &format!("{folder}/l"));
}

/// Links that lead away one behind the other. What leads away is judged
/// from the folder each link is in: on the server a passed link led to, a
/// link that stays there needs no pair; one to another server, or back to
/// this machine, does. A chain that begins with a link that stays on this
/// machine is no other.
#[test]
fn every_link_that_leads_away_needs_its_own_pair() {
    let t = TempTree::new("allow-chain");
    t.dir("here");
    for folder in ["one", "one/inner", "two", "near"] {
        furnish(&t, folder);
    }
    folder_link(&t, "one", "here/l1");
    if !t.far_link("one/same", "one/inner") {
        return;
    }
    if !t.far_link("one/other", "two") {
        return;
    }
    if !t.far_link("one/home", "near") {
        return;
    }
    folder_link(&t, "near", "here/local");
    folder_link(&t, "one", "near/l2");
    if !t.far_link("two/self", "two") {
        return;
    }
    for (link, place) in [("same", "one"), ("other", "two"), ("home", "near")] {
        // (one that was looked through is shown as leading nowhere)
        let gone = format!("{place}/gone");
        t.dir(&gone);
        if !t.far_link(&format!("one/{link}-gone"), &gone) {
            return;
        }
        fs::remove_dir(t.native(&gone)).unwrap();
    }
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let none = Allowed::none();
    let see = |folder: &str, away: &Allowed| looks(&engine, &t, folder, away);
    let stops = |link: &str| Some(link.to_string());
    let first = pairs(&t, &["here/l1"]);

    assert_eq!(see("here/l1", &none), stops("here/l1"));
    assert_eq!(see("here/l1", &first), None);
    // the same server: no pair, by itself and behind the link
    assert_eq!(see("here/l1/same", &none), stops("here/l1"));
    assert_eq!(see("here/l1/same", &first), None);
    assert_eq!(see("one/same", &none), None);
    // another server; the pair is that of the link where the walk is
    assert_eq!(see("here/l1/other", &first), stops("one/other"));
    let both = pairs(&t, &["here/l1", "one/other"]);
    assert_eq!(see("here/l1/other", &both), None);
    // (either pair alone is not enough)
    assert_eq!(see("here/l1/other", &pairs(&t, &["one/other"])), stops("here/l1"));
    // and there again the links that stay need none
    assert_eq!(see("here/l1/other/self", &both), None);
    // back to this machine
    assert_eq!(see("here/l1/home", &first), stops("one/home"));
    assert_eq!(see("here/l1/home", &pairs(&t, &["here/l1", "one/home"])), None);
    // from a folder the user named himself it is the same
    assert_eq!(see("one/home", &none), stops("one/home"));
    assert_eq!(see("one/home", &first), stops("one/home"));
    assert_eq!(see("one/home", &pairs(&t, &["one/home"])), None);
    // a chain through a link that stays: the second link is named by where
    // it is, not by the way that led there
    assert_eq!(see("here/local", &none), None);
    assert_eq!(see("here/local/l2", &none), stops("near/l2"));
    assert_eq!(see("here/local/l2", &first), stops("near/l2"));
    let second = pairs(&t, &["near/l2"]);
    assert_eq!(see("here/local/l2", &second), None);
    // and what is behind that is asked about as anywhere
    assert_eq!(see("here/local/l2/other", &second), stops("one/other"));
    // a row that leads away is not looked through, whatever pairs there are
    let row = |away: &Allowed| {
        let l = engine.listing(&at(&t, "here"), ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
        settle(&l);
        let row = (0..l.count()).map(|i| l.row(i).unwrap()).find(|r| r.name == Text::from("l1")).unwrap();
        assert_eq!(row.flags & (crate::provider::LINK | crate::provider::BROKEN), crate::provider::LINK);
        (row.flags, row.size, row.mtime)
    };
    assert_eq!(row(&none), row(&first));
    // the rows of a folder behind an allowed link: one that stays on that
    // server is looked through, one that leads to another or back to this
    // machine is not, in a listing and by itself
    let away = pairs(&t, &["here/l1", "one/other-gone", "one/home-gone"]);
    let l = engine.listing(&at(&t, "here/l1"), ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
    settle(&l);
    let broken = |flags: u32| {
        assert!(flags & crate::provider::LINK != 0);
        flags & crate::provider::BROKEN != 0
    };
    for (name, looked) in [("same-gone", true), ("other-gone", false), ("home-gone", false)] {
        let row = (0..l.count()).map(|i| l.row(i).unwrap()).find(|r| r.name == Text::from(name)).unwrap();
        assert_eq!(broken(row.flags), looked, "{name}");
        let entry = engine.stat(&at(&t, &format!("here/l1/{name}")), false, &away).unwrap();
        assert_eq!(broken(entry.flags), looked, "{name}, by itself");
    }
}

/// A mount in a mount is another one: a link from the outer into the inner
/// needs its pair. One that stays in the inner needs none when its text does
/// not lead through the outer one again.
#[cfg(unix)]
#[test]
fn a_mount_in_a_mount_is_another_server() {
    let t = TempTree::new("allow-nested");
    t.dir("here");
    furnish(&t, "one/inner");
    folder_link(&t, "one", "here/link");
    folder_link(&t, "one/inner", "one/deep");
    folder_link(&t, "one/inner", "one/inner/around");
    std::os::unix::fs::symlink(".", t.native("one/inner/self")).unwrap();
    let _one = mark_away(&t.native("one"));
    let _inner = mark_away(&t.native("one/inner"));
    let engine = Engine::new();
    let first = pairs(&t, &["here/link"]);
    assert_eq!(looks(&engine, &t, "here/link/deep", &first), Some("one/deep".into()));
    let both = pairs(&t, &["here/link", "one/deep"]);
    assert_eq!(looks(&engine, &t, "here/link/deep", &both), None);
    assert_eq!(looks(&engine, &t, "here/link/deep/self", &both), None);
    assert_eq!(looks(&engine, &t, "here/link/deep/around", &both), Some("one/inner/around".into()));
    let all = pairs(&t, &["here/link", "one/deep", "one/inner/around"]);
    assert_eq!(looks(&engine, &t, "here/link/deep/around", &all), None);
}

/// The user said yes to a link with one text; it is made anew with another:
/// no call goes through it, with the old pair or with the text of the old
/// place at another link.
/// The second handle of a folder has the pairs of the first, and stands
/// where that one stands.
#[test]
fn a_clone_of_a_folder_has_its_pairs() {
    let t = TempTree::new("allow-clone");
    for rel in ["one/sub", "two"] {
        t.dir(rel);
    }
    t.dir("here");
    t.file("two/f", b"f");
    t.file("home", b"home");
    folder_link(&t, "one", "here/link");
    if !t.far_link("one/on", "two") {
        return;
    }
    if !t.far_link("one/back", "here") {
        return;
    }
    let engine = Engine::new();
    let _marks = [mark_away(&t.native("one")), mark_away(&t.native("two"))];
    let (provider, path) = engine.shared().resolve(&at(&t, "here/link")).unwrap();
    let ctl = Control::new();
    let away = pairs(&t, &["here/link"]).and(&pairs(&t, &["one/on"]));
    let dir = provider.open_dir_checked(&path, &away, &ctl).unwrap().unwrap();
    let clone = dir.as_any().downcast_ref::<LocalDir>().unwrap().try_clone().unwrap();
    for dir in [&*dir, &clone as &dyn Dir] {
        // the one that has its pair, and the one that has none
        assert!(dir.stat(&Text::from("on"), true, &ctl).unwrap().is_dir());
        let e = dir.stat(&Text::from("back"), true, &ctl).unwrap_err();
        assert_eq!((stopped(&t, &e), e.reason), ("one/back".to_string(), Some(reason::BACK)));
    }
}

/// Every refusal says why the place counts as away.
#[test]
fn a_refusal_says_why() {
    let t = TempTree::new("allow-why");
    for rel in ["one", "here", "pipes"] {
        t.dir(rel);
    }
    t.file("one/f", b"f");
    folder_link(&t, "one", "here/to");
    if !t.far_link("one/back", "here") {
        return;
    }
    let engine = Engine::new();
    engine.temp.add(0, &[at(&t, "one/f"), at(&t, "here")], None).unwrap();
    let _one = mark_away(&t.native("one"));
    let none = Allowed::none();
    let why = |rel: &str, away: &Allowed| {
        let e = engine.stat(&at(&t, rel), true, away).unwrap_err();
        assert_eq!(e.code, Code::Other(NETWORK_LINK), "{rel}");
        e.reason
    };
    assert_eq!(why("here/to", &none), Some(reason::SERVER));
    assert_eq!(why("here/to/back", &pairs(&t, &["here/to"])), Some(reason::BACK));
    assert_eq!(why("one/back", &none), Some(reason::BACK));
    // the same of a listing and of a row that is held
    let l = engine.listing(&at(&t, "here/to"), ListingOptions::default()).unwrap();
    settle(&l);
    assert_eq!(l.error().and_then(|e| e.reason), Some(reason::SERVER));
    let row = |rel: &str| Location::parse(&Text::from(format!("tmp:{rel}"))).unwrap();
    assert_eq!(engine.stat(&row("0/f"), false, &none).unwrap_err().reason, Some(reason::SERVER));
    // and before anything is asked: of a place, a row, an archive
    let of = |at: &Location| engine.away_reason(at, false).unwrap();
    assert_eq!((of(&at(&t, "one/f")), of(&at(&t, "here")), of(&at(&t, "here/to"))), (Some(reason::SERVER), None, None));
    assert_eq!((of(&row("0/f")), of(&row("0/here")), of(&row("0"))), (Some(reason::SERVER), None, None));
    let member = |rel: &str| Location::nested("zip", &at(&t, rel), &Text::from("m"));
    assert_eq!((of(&member("one/a.zip")), of(&member("here/a.zip"))), (Some(reason::SERVER), None));
    assert_eq!(engine.away_reason(&row("0/none"), false).unwrap_err().code, Code::NotFound);
    // the links on the way, when they are asked for: one at the end counts,
    // and what is not there leads nowhere
    let led = |at: &Location| engine.away_reason(at, true).unwrap();
    let server = Some(reason::SERVER);
    assert_eq!(["here/to", "here/to/f", "here/to/none", "one/f", "one/back"].map(|rel| led(&at(&t, rel))), [server; 5]);
    assert_eq!(["here", "here/none", "none/to"].map(|rel| led(&at(&t, rel))), [None; 3]);
    engine.temp.add(1, &[at(&t, "here/to/f"), at(&t, "pipes")], None).unwrap();
    assert_eq!((led(&row("1/f")), led(&row("1/pipes")), led(&row("1"))), (server, None, None));
    assert_eq!((led(&member("here/to/a.zip")), led(&member("here/a.zip"))), (server, None));
    assert_eq!(engine.away_reason(&row("1/none"), true).unwrap_err().code, Code::NotFound);
    #[cfg(windows)]
    {
        // a device, and a link whose text cannot be read
        crate::sys::windows::create_raw_junction("\\??\\pipe\\connav-none", &t.native("here/device")).unwrap();
        let _unlink = Unlink(t.native("here/device"));
        assert_eq!(why("here/device", &none), Some(reason::UNKNOWN));
        assert_eq!((of(&at(&t, "here/device")), led(&at(&t, "here/device"))), (None, Some(reason::UNKNOWN)));
    }
}

/// Takes a link away when it goes.
#[cfg(windows)]
struct Unlink(std::path::PathBuf);

#[cfg(windows)]
impl Drop for Unlink {
    fn drop(&mut self) {
        let _ = fs::remove_dir(&self.0);
    }
}

#[test]
fn a_link_made_anew_is_another_link() {
    let t = TempTree::new("allow-anew");
    t.dir("here");
    furnish(&t, "one");
    furnish(&t, "two");
    folder_link(&t, "one", "here/link");
    folder_link(&t, "two", "here/two");
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    assert_eq!(looks(&engine, &t, "here/link", &yes), None);
    // the pair is for this link only
    assert_eq!(looks(&engine, &t, "here/two", &yes), Some("here/two".into()));
    let mut open = engine.reader(&at(&t, "here/link/f"), &yes).unwrap();
    let mut buf = [0u8; 9];
    assert_eq!(open.read_at(0, &mut buf).map(|n| buf[..n].to_vec()).unwrap(), b"one");
    unlink(&t, "here/link");
    folder_link(&t, "two", "here/link");
    assert_eq!(looks(&engine, &t, "here/link", &yes), Some("here/link".into()));
    // a reader that is open keeps its pairs, and goes no other way
    assert_eq!(open.read_at(0, &mut buf).map_err(|e| stopped(&t, &e)).unwrap_err(), "here/link");
    // the error names what is there now: with that it is passed
    let e = engine.stat(&at(&t, "here/link"), true, &yes).unwrap_err();
    let new = Allowed::new([(e.path.unwrap(), e.link.unwrap())]);
    assert_eq!(looks(&engine, &t, "here/link", &new), None);
    assert_eq!(engine.reader(&at(&t, "here/link/f"), &new).unwrap().read_at(0, &mut buf).map(|n| buf[..n].to_vec()).unwrap(), b"two");
}

/// Windows, with the system's own count: the link that was allowed leads to
/// a pipe now, and nothing opens it. A link to a device on the way behind an
/// allowed link needs its own pair, too.
#[cfg(windows)]
#[test]
fn an_allowed_link_that_was_made_anew_opens_no_pipe() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("allow-pipe");
    t.dir("here");
    furnish(&t, "one");
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    let l = engine.listing(&at(&t, "here/link"), ListingOptions { check_every: Some(Duration::from_millis(5)), away: yes.clone(), ..ListingOptions::default() }).unwrap();
    settle(&l);
    assert_eq!(names(&l), ["f", "l", "sub"]);
    // (a junction there is not gone by, with a pair or without)
    create_raw_junction(&trap.native(), &t.native("one/junction")).unwrap();
    assert_eq!(looks(&engine, &t, "here/link/junction", &yes), Some("unsupported".into()));
    if std::os::windows::fs::symlink_dir(trap.text(), t.native("one/device")).is_ok() {
        assert_eq!(looks(&engine, &t, "here/link/device", &yes), Some("one/device".into()));
    }
    assert_eq!(trap.tries(), 0, "a device behind the link was opened");
    unlink(&t, "here/link");
    create_raw_junction(&trap.native(), &t.native("here/link")).unwrap();
    assert_eq!(looks(&engine, &t, "here/link", &yes), Some("here/link".into()));
    wait_for("the listing does not say it", || {
        l.poll();
        l.error().is_some()
    });
    assert_eq!(l.error().map(|e| stopped(&t, &e)), Some("here/link".into()));
    assert_eq!(trap.tries(), 0, "the pipe was opened");
    // the count works: with the pair of what is there now
    let _ = engine.reader(&at(&t, "here/link"), &pairs(&t, &["here/link"]));
    assert!(trap.tries() > 0, "the pipe does not count: the test proves nothing");
}

/// An error behind an allowed link is an error, and no leave for the rest
/// of the way: a folder with deny rights, and in it a link that leads
/// further away.
#[test]
fn an_error_behind_an_allowed_link_opens_nothing_else() {
    let t = TempTree::new("allow-shut");
    t.dir("here");
    furnish(&t, "one/shut");
    furnish(&t, "two");
    folder_link(&t, "one", "here/link");
    if !t.far_link("one/shut/next", "two") {
        return;
    }
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    #[cfg(unix)]
    let shut = |closed: bool| {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(t.native("one/shut"), fs::Permissions::from_mode(if closed { 0 } else { 0o700 })).unwrap();
    };
    #[cfg(unix)]
    shut(true);
    // (the link in it keeps the rights it has)
    #[cfg(windows)]
    let closed = (Rights::change(&t, "one/shut/next", &["/inheritance:d"]), Rights::change(&t, "one/shut", &["/inheritance:r"]));
    let open_all_the_same = cfg!(unix) && fs::read_dir(t.native("one/shut")).is_ok();
    let listing = |rel: &str| {
        let l = engine.listing(&at(&t, rel), ListingOptions { check_every: None, away: yes.clone(), ..ListingOptions::default() }).unwrap();
        settle(&l);
        (l.error().map(|e| stopped(&t, &e)), names(&l))
    };
    let shown = [listing("here/link/shut"), listing("here/link/shut/next"), listing("here/link/shut/next/sub")];
    let mut buf = [0u8; 9];
    let read = engine.reader(&at(&t, "here/link/shut/next/f"), &yes).and_then(|mut r| r.read_at(0, &mut buf)).map_err(|e| stopped(&t, &e));
    #[cfg(unix)]
    shut(false);
    #[cfg(windows)]
    drop(closed);
    if open_all_the_same {
        return eprintln!("this user may do everything: the test proves nothing");
    }
    assert_eq!(shown[0], (Some("permission".into()), vec![]));
    // (on Windows a folder on the way is asked for no leave, so the walk
    // comes to the next link and says which it is)
    let next = if cfg!(windows) { "one/shut/next" } else { "permission" };
    for one in &shown[1..] {
        assert_eq!(*one, (Some(next.into()), vec![]));
    }
    assert_eq!(read, Err(next.to_string()));
}

/// A listing keeps its pairs: a panel that stands exactly in an allowed
/// link sees a new file. When the link is made anew with another text, the
/// panel ends with the error and keeps the rows it had; with the old text
/// again it goes on, and with the new pair it shows the new place.
#[test]
fn a_listing_in_an_allowed_link() {
    let t = TempTree::new("allow-listing");
    t.dir("here");
    t.dir("one");
    t.dir("two");
    t.file("one/first", b"");
    t.file("two/other", b"");
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let yes = pairs(&t, &["here/link"]);
    let every = ListingOptions { check_every: Some(Duration::from_millis(5)), away: yes.clone(), ..ListingOptions::default() };
    let l = engine.listing(&at(&t, "here/link"), every).unwrap();
    settle(&l);
    assert_eq!((l.error(), names(&l)), (None, vec!["first".to_string()]));
    let shows = |want: &[&str]| {
        let want: Vec<String> = want.iter().map(|n| n.to_string()).collect();
        wait_for("the listing does not show it", || {
            l.poll();
            names(&l) == want
        });
    };
    let says = |want: Option<&str>| {
        wait_for("the listing does not say it", || {
            l.poll();
            l.error().map(|e| stopped(&t, &e)).as_deref() == want
        });
    };
    t.file("one/second", b"");
    shows(&["first", "second"]);

    unlink(&t, "here/link");
    folder_link(&t, "two", "here/link");
    says(Some("here/link"));
    assert_eq!(names(&l), ["first", "second"], "the rows stay");
    // a refresh is no way in
    l.refresh();
    settle(&l);
    assert_eq!((l.error().map(|e| stopped(&t, &e)), names(&l)), (Some("here/link".into()), vec!["first".to_string(), "second".to_string()]));

    // the text the user said yes to is there again
    unlink(&t, "here/link");
    folder_link(&t, "one", "here/link");
    t.file("one/third", b"");
    shows(&["first", "second", "third"]);
    says(None);

    // another yes, for the same listing
    unlink(&t, "here/link");
    folder_link(&t, "two", "here/link");
    says(Some("here/link"));
    l.set_away(pairs(&t, &["here/link"]));
    l.refresh();
    settle(&l);
    assert_eq!((l.error(), names(&l)), (None, vec!["other".to_string()]));
    t.file("two/sixth", b"");
    shows(&["other", "sixth"]);
    // ... and none
    l.set_away(Allowed::none());
    l.refresh();
    settle(&l);
    assert_eq!(l.error().map(|e| stopped(&t, &e)), Some("here/link".into()));
}

/// The same with an archive: its outer file is behind the link.
#[test]
fn an_archive_behind_an_allowed_link() {
    use crate::jobs::{Kind, Spec};
    let t = TempTree::new("allow-archive");
    for dir in ["here", "one", "two"] {
        t.dir(dir);
    }
    t.file("one/f", b"one");
    t.file("two/f", b"two!");
    let engine = Engine::new();
    for place in ["one", "two"] {
        let id = engine.jobs.submit(Spec::new(Kind::Pack, vec![at(&t, &format!("{place}/f"))], Some(at(&t, &format!("{place}/a.zip"))), crate::ops::Options::default())).unwrap();
        wait_for("the pack does not end", || engine.jobs.get(id).unwrap().state.ended());
    }
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let yes = pairs(&t, &["here/link"]);
    let member = Location::nested("zip", &at(&t, "here/link/a.zip"), &Text::from("f"));
    let top = Location::nested("zip", &at(&t, "here/link/a.zip"), &Text::new());
    let look = |away: &Allowed| -> Vec<std::result::Result<u64, String>> {
        let say = |e: Error| stopped(&t, &e);
        let l = engine.listing(&top, ListingOptions { check_every: None, away: away.clone(), ..ListingOptions::default() }).unwrap();
        settle(&l);
        let mut buf = [0u8; 9];
        vec![
            engine.stat(&member, true, away).map(|e| e.stat.unwrap().size.unwrap()).map_err(say),
            l.error().map_or_else(|| Ok(l.row(l.count() - 1).unwrap().size.unwrap()), |e| Err(say(e))),
            engine.reader(&member, away).and_then(|mut r| r.read_at(0, &mut buf)).map(|n| n as u64).map_err(say),
            crate::archive::probe(engine.shared(), &at(&t, "here/link/a.zip"), away, &Control::new()).map(|f| u64::from(f.is_some())).map_err(say),
        ]
    };
    assert_eq!(look(&Allowed::none()), vec![Err("here/link".to_string()); 4]);
    assert_eq!(look(&yes), [Ok(3), Ok(3), Ok(3), Ok(1)]);
    unlink(&t, "here/link");
    folder_link(&t, "two", "here/link");
    assert_eq!(look(&yes), vec![Err("here/link".to_string()); 4]);
    assert_eq!(look(&pairs(&t, &["here/link"])), [Ok(4), Ok(4), Ok(4), Ok(1)]);
}

/// Windows: the text of a junction on another machine names a disk of that
/// machine. Nothing goes by it here, whatever the user said yes to: every call
/// says what it is, a row shows a link, and nothing of this machine is opened.
#[cfg(windows)]
#[test]
fn a_junction_on_another_machine_is_not_followed() {
    let t = TempTree::new("allow-junction");
    t.dir("here");
    for folder in ["one", "one/inner", "near"] {
        furnish(&t, folder);
    }
    folder_link(&t, "one", "here/link");
    folder_link(&t, "near", "one/back");
    folder_link(&t, "one/inner", "one/stays");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let opens = crate::sys::windows::OpenWatch::new(&t.native("near"));
    let first = pairs(&t, &["here/link"]);
    let all = first.and(&pairs(&t, &["one/back", "one/stays"]));
    for (link, way) in [("one/back", "one/back"), ("one/stays", "one/stays"), ("one/back", "here/link/back")] {
        for away in [&first, &all] {
            assert_eq!(looks(&engine, &t, way, away), Some("unsupported".into()), "{way}");
            let e = engine.stat(&at(&t, &format!("{way}/f")), false, away).unwrap_err();
            assert_eq!((e.code.clone(), e.reason, e.path.clone()), (Code::Unsupported, Some(reason::JUNCTION), Some(t.path(link))), "{way}");
            let l = engine.listing(&at(&t, way), ListingOptions { away: away.clone(), ..ListingOptions::default() }).unwrap();
            settle(&l);
            let e = l.error().unwrap();
            assert_eq!((e.code, e.reason), (Code::Unsupported, Some(reason::JUNCTION)), "{way}");
            assert_eq!(engine.away_reason(&at(&t, "here/link/back"), true).unwrap(), Some(reason::SERVER));
        }
    }
    let l = engine.listing(&at(&t, "one"), ListingOptions { away: all.clone(), ..ListingOptions::default() }).unwrap();
    settle(&l);
    for name in ["back", "stays"] {
        let row = (0..l.count()).map(|i| l.row(i).unwrap()).find(|r| r.name == Text::from(name)).unwrap();
        assert_eq!(row.flags & (crate::provider::LINK | crate::provider::BROKEN), crate::provider::LINK, "{name}");
    }
    // the link itself is an entry like any other, with its text
    assert!(engine.stat(&at(&t, "one/back"), false, &first).unwrap().is_link());
    assert!(engine.link_text(&at(&t, "one/back"), &first).unwrap().to_string_lossy().ends_with("near"));
    assert_eq!(opens.count(), 0);
    // the count works
    engine.stat(&at(&t, "near/f"), false, &first).unwrap();
    assert!(opens.count() > 0);
}

/// Windows: a folder that is opened by its name in a held one, through a link
/// to a device, stays behind that device: the system names it by a letter of
/// this machine, and a link in it leads back all the same.
#[cfg(windows)]
#[test]
fn a_folder_opened_through_a_link_keeps_where_it_is() {
    let t = TempTree::new("allow-stand");
    for rel in ["dev/s", "here", "own"] {
        t.dir(rel);
    }
    t.file("own/f", b"own");
    if !t.far_link("dev/s/home", "own") {
        return;
    }
    let by_device = format!("\\??\\GLOBALROOT\\??\\{}", t.path("dev").to_string_lossy());
    crate::sys::windows::create_raw_junction(&by_device, &t.native("here/d1")).unwrap();
    let ctl = Control::new();
    let here = LocalDir::arrive(&t.path("here"), true, &pairs(&t, &["here/d1"])).unwrap();
    let opens = crate::sys::windows::OpenWatch::new(&t.native("own"));
    let dev = here.open_dir(&Text::from("d1"), true, &ctl).unwrap();
    let s = dev.open_dir(&Text::from("s"), false, &ctl).unwrap();
    let copy = s.as_any().downcast_ref::<LocalDir>().unwrap().try_clone().unwrap();
    for dir in [&*s, &copy as &dyn Dir] {
        let e = dir.stat(&Text::from("home"), true, &ctl).unwrap_err();
        assert_eq!((e.code, e.reason, opens.count()), (Code::Other(NETWORK_LINK), Some(reason::BACK), 0));
    }
}

/// Unix: what cannot be read is no way. A folder whose path the system does
/// not tell has links that lead nobody knows where, and a link whose text
/// cannot be read leads nowhere at all; no pair is one for that.
#[cfg(unix)]
#[test]
fn a_link_that_nothing_is_known_of() {
    use crate::sys::unix::faults;
    let t = TempTree::new("allow-faults");
    for rel in ["here/sub", "near", "far"] {
        t.dir(rel);
    }
    t.file("near/f", b"near");
    folder_link(&t, "near", "here/link");
    let _far = mark_away(&t.native("far"));
    let engine = Engine::new();
    let ctl = Control::new();
    let yes = pairs(&t, &["here/link"]);
    let link = Text::from("link");
    let held = engine.link_text(&at(&t, "here/link"), &yes).unwrap();
    let dir = LocalDir::arrive(&t.path("here"), true, &yes).unwrap();
    assert!(dir.stat(&link, true, &ctl).unwrap().is_dir());
    let is_dir = |engine: &Engine| {
        let l = engine.listing(&at(&t, "here"), ListingOptions::default()).unwrap();
        settle(&l);
        let row = (0..l.count()).map(|i| l.row(i).unwrap()).find(|r| r.name == link).unwrap();
        row.flags & (crate::provider::DIR | crate::provider::BROKEN)
    };
    assert_eq!(is_dir(&engine), crate::provider::DIR);
    {
        let _fault = faults::nameless(&t.native("here"));
        for e in [dir.stat(&link, true, &ctl).unwrap_err(), dir.open_dir(&link, true, &ctl).map(drop).unwrap_err()] {
            assert_eq!((e.code, e.path, e.link, e.reason), (Code::Other(NETWORK_LINK), Some(t.path("here/link")), Some(held.clone()), Some(reason::UNKNOWN)));
        }
        // (a listing walked to the folder and knows its path from that)
        assert_eq!(is_dir(&engine), crate::provider::DIR);
        // what is no link is an entry of the folder the user named
        assert!(dir.stat(&Text::from("sub"), true, &ctl).unwrap().is_dir());
    }
    let _fault = faults::unreadable(&t.native("here"), "link");
    for e in [dir.stat(&link, true, &ctl).unwrap_err(), engine.stat(&at(&t, "here/link/f"), false, &yes).unwrap_err()] {
        assert_eq!((e.code, e.path, e.link, e.reason), (Code::Other(NETWORK_LINK), Some(t.path("here/link")), None, Some(reason::UNREADABLE)));
    }
    assert_eq!(engine.away_reason(&at(&t, "here/link/f"), true).unwrap(), Some(reason::UNREADABLE));
}

/// Unix: what is mounted in a folder that is held open. Behind a link the
/// folder was opened through, a mount of another machine is entered with the
/// pair of that link, and so is a mount of this machine in one of another; a
/// folder that no link led to is what the user named. The folder is where the
/// system says it is, and when that is not known, nothing in it is entered that
/// may be a mount.
#[cfg(unix)]
#[test]
fn what_is_mounted_in_a_held_folder() {
    use crate::roots::lines::{mounted, only};
    use crate::sys::unix::faults;
    let t = TempTree::new("allow-below");
    for rel in ["d/s/away", "d/s/plain", "here", "one/x/local", "one/x/plain"] {
        t.dir(rel);
    }
    t.file("d/s/single", b"far");
    t.file("d/s/file", b"near");
    folder_link(&t, "d", "here/link");
    folder_link(&t, "one/x", "one/same");
    let ctl = Control::new();
    let none = Allowed::none();
    let link = |rel: &str| {
        let text = pairs(&t, &[rel]).pairs().remove(0).1;
        (t.path(rel), text)
    };
    let (to_d, same) = (link("here/link"), link("one/same"));
    let yes = pairs(&t, &["here/link"]);
    // opened by the system, while there was no mount of another machine
    let early = {
        let _table = only("30 1 0:30 / / rw - ext4 none rw\n");
        let here = LocalDir::arrive(&t.path("here"), true, &none).unwrap();
        here.open_dir(&Text::from("link"), true, &ctl).unwrap().open_dir(&Text::from("s"), false, &ctl).unwrap()
    };
    let _lines = [mark_away(&t.native("d/s/away")), mark_away(&t.native("d/s/single")), mark_away(&t.native("one")), mounted(&t.native("one/x/local"), "tmpfs")];
    let open = |rel: &str, away: &Allowed| LocalDir::arrive(&t.path(rel), true, away).unwrap();
    let named = open("d/s", &none);
    let (by_path, by_pair) = (open("here/link/s", &none), open("here/link/s", &yes));
    let by_name = open("here/link", &none).open_dir(&Text::from("s"), false, &ctl).unwrap();
    let followed = open("here", &none).open_dir(&Text::from("link"), true, &ctl).unwrap().open_dir(&Text::from("s"), false, &ctl).unwrap();
    let copy = by_path.try_clone().unwrap();
    let enter = |dir: &dyn Dir, name: &str| {
        let name = Text::from(name);
        let folder = dir.open_dir(&name, false, &ctl).map(drop);
        let what = dir.stat(&name, true, &ctl).map(drop);
        let read = dir.open_read(&name, false, &ctl).map(drop);
        let said = |r: Result<()>| match r {
            Err(e) if e.code == Code::Other(NETWORK_LINK) => Some((e.path.unwrap(), e.link.unwrap(), e.reason.unwrap())),
            _ => None,
        };
        let said = [said(folder), said(what), said(read)];
        assert!(said.iter().all(|s| *s == said[0]), "{name:?}: {said:?}");
        said[0].clone()
    };
    let refused = |link: &(Text, Text), why: &'static str| Some((link.0.clone(), link.1.clone(), why));
    for dir in [&named as &dyn Dir, &by_pair] {
        assert_eq!(["away", "single", "plain", "file"].map(|name| enter(dir, name)), [None, None, None, None]);
    }
    for dir in [&by_path as &dyn Dir, &*by_name, &*followed, &copy, &*early] {
        for name in ["away", "single"] {
            assert_eq!(enter(dir, name), refused(&to_d, reason::SERVER), "{name}");
        }
        assert_eq!((enter(dir, "plain"), enter(dir, "file")), (None, None));
    }
    // in a mount of another machine, behind a link that stays there
    let there = open("one/same", &none);
    assert_eq!((enter(&there, "local"), enter(&there, "plain")), (refused(&same, reason::BACK), None));
    assert_eq!(enter(&open("one/x", &none), "local"), None);
    // the folder without a path
    let _fault = faults::nameless(&t.native("d/s"));
    let lost = open("here/link", &none).open_dir(&Text::from("s"), false, &ctl).unwrap();
    for name in ["away", "plain"] {
        assert_eq!(enter(&*lost, name), refused(&to_d, reason::UNKNOWN), "{name}");
    }
    // (a file of the folder's own disk is no mount; this one is by the table only)
    assert_eq!(enter(&*lost, "file"), None);
    let _table = only("30 1 0:30 / / rw - ext4 none rw\n");
    let lost = open("here/link", &none).open_dir(&Text::from("s"), false, &ctl).unwrap();
    assert_eq!(enter(&*lost, "away"), None);
}

/// The table of mounts cannot be read, or is empty: a link leads without its
/// pair only to the disk it is on (and the one of the root), a place is
/// `unknown`, and nothing on that disk is refused.
#[cfg(any(target_os = "linux", target_os = "android"))]
#[test]
fn without_a_table_a_link_stays_on_its_disk() {
    use crate::roots::lines::only;
    use crate::sys::unix::faults::other_mount;
    let t = TempTree::new("allow-blind");
    for rel in ["near", "disk", "here"] {
        t.dir(rel);
        t.file(&format!("{rel}/f"), b"x");
    }
    folder_link(&t, "near", "here/near");
    folder_link(&t, "disk", "here/disk");
    let engine = Engine::new();
    let why = |rel: &str, away: &Allowed| engine.stat(&at(&t, rel), false, away).err().map(|e| (e.code.as_str().to_string(), e.reason));
    let away = |rel: &str| [false, true].map(|links| engine.away_reason(&at(&t, rel), links).unwrap());
    let _other = other_mount(&t.native("disk"), 1 << 50, Some(7));
    let _table = only("");
    assert_eq!((why("here/near/f", &Allowed::none()), why("near/f", &Allowed::none())), (None, None));
    assert_eq!(why("here/disk/f", &Allowed::none()), Some((NETWORK_LINK.to_string(), Some(reason::UNKNOWN))));
    assert_eq!(why("here/disk/f", &pairs(&t, &["here/disk"])), None);
    assert_eq!((away("near"), away("here/disk")), ([Some(reason::UNKNOWN); 2], [Some(reason::UNKNOWN); 2]));
}

/// Something is mounted at a name between the look at it and its opening: what
/// was opened is another device then, and is judged by the table once more. And
/// a link the system followed is not used when there is a mount of another
/// machine by then.
#[cfg(any(target_os = "linux", target_os = "android"))]
#[test]
fn what_was_opened_is_judged_too() {
    use crate::roots::lines::only;
    use std::os::unix::fs::MetadataExt;
    let t = TempTree::new("allow-opened");
    t.dir("d/s/away");
    t.dir("here");
    folder_link(&t, "d", "here/link");
    let none = Allowed::none();
    let open = |rel: &str, away: &Allowed| LocalDir::arrive(&t.path(rel), true, away).unwrap();
    let own = fs::metadata(t.native("d/s")).unwrap().dev();
    let away = Text::from("away");
    let _line = mark_away(&t.native("d/s/away"));
    let held = open("here/link/s", &none);
    let refused = held.stays(&away, Some(own ^ 1), || None).unwrap_err();
    // (no line of the table has this device)
    assert_eq!((refused.code.as_str(), refused.path, refused.reason), (NETWORK_LINK, Some(t.path("here/link")), Some(reason::UNKNOWN)));
    assert!(held.stays(&away, Some(own), || None).is_ok());
    for (rel, yes) in [("here/link/s", &pairs(&t, &["here/link"])), ("d/s", &none)] {
        assert!(open(rel, yes).stays(&away, Some(own ^ 1), || None).is_ok(), "{rel}");
    }
    assert_eq!((held.too_far(true), held.too_far(false)), (true, false));
    let _table = only("30 1 0:30 / / rw - ext4 none rw\n");
    assert!(!open("d/s", &none).too_far(true));
}

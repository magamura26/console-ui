use std::fs;
use std::time::{Duration, Instant};

use super::*;
use crate::engine::Engine;
use crate::filter::Filter;
use crate::jobs::{Kind, Spec, State};
use crate::listing::{Cell, Listing, ListingOptions};
use crate::local::mark_away;
use crate::ops::Options;
use crate::provider::LINK;
#[cfg(windows)]
use crate::testutil::Rights;
use crate::testutil::{pairs, settle, TempTree};

fn at(t: &TempTree, rel: &str) -> Location {
    Location::local(&t.path(rel)).unwrap()
}

fn tmp(rel: &str) -> Location {
    Location::parse(&Text::from(format!("tmp:{rel}"))).unwrap()
}

fn all(t: &TempTree, rels: &[&str]) -> Vec<Location> {
    rels.iter().map(|r| at(t, r)).collect()
}

fn listed(engine: &Engine, at: &Location) -> Listing {
    let l = engine.listing(at, ListingOptions { check_every: None, ..ListingOptions::default() }).unwrap();
    settle(&l);
    l
}

/// `name flags` of the rows.
fn rows(l: &Listing) -> Vec<(String, u32)> {
    (0..l.count()).map(|i| l.row(i).unwrap()).map(|r| (r.name.to_string_lossy(), r.flags & (DIR | LINK | BROKEN | HELD))).filter(|r| r.0 != "..").collect()
}

fn names(engine: &Engine, n: usize) -> Vec<String> {
    engine.temp.rows(n).unwrap().iter().map(|r| r.name.to_string_lossy()).collect()
}

fn folder_link(t: &TempTree, target: &str, at: &str) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native(target), t.native(at)).unwrap();
    #[cfg(windows)]
    t.junction(at, target);
}

fn run(engine: &Engine, kind: Kind, sources: Vec<Location>, destination: Option<Location>, options: Options) -> (State, Option<Code>) {
    let id = match engine.jobs.submit(Spec::new(kind, sources, destination, options)) {
        Ok(id) => id,
        Err(e) => return (State::Queued, Some(e.code)),
    };
    let began = std::time::Instant::now();
    loop {
        let s = engine.jobs.get(id).unwrap();
        if s.state.ended() {
            return (s.state, s.error.map(|e| e.code));
        }
        assert!(began.elapsed().as_secs() < 60 && s.question.is_none(), "{:?}", s.question);
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
}

fn for_good() -> Options {
    Options { trash: false, ..Options::default() }
}

#[test]
fn a_panel_shows_what_is_somewhere_else() {
    let t = TempTree::new("temp-list");
    for dir in ["a", "b", "c/deep"] {
        t.dir(dir);
    }
    t.file("a/same.txt", b"from a");
    t.file("b/same.txt", b"from b, longer");
    t.file("c/deep/g", b"g");
    let engine = Engine::new();
    assert!(rows(&listed(&engine, &tmp("3"))).is_empty());
    let did = engine.temp.add(3, &all(&t, &["b/same.txt", "a/same.txt", "c", "b/same.txt"]), None).unwrap();
    assert_eq!(did, Added { added: 3, known: 1, ..Added::default() });
    let l = listed(&engine, &tmp("3"));
    assert!(l.error().is_none());
    assert_eq!(rows(&l), [("c".to_string(), DIR), ("same <2>.txt".to_string(), 0), ("same.txt".to_string(), 0)]);
    // the row has the facts of the entry, and the folder it is in
    let row = l.row(2).unwrap();
    assert_eq!(row.size, Some(14));
    assert_eq!((l.columns()[0].key, l.cell(2, "origin"), l.cell(1, "origin")), ("origin", Cell::Text(t.path("b")), Cell::Text(t.path("a"))));
    // a column of a panel only
    let plain = listed(&engine, &at(&t, "a"));
    assert!(plain.columns().iter().all(|c| c.key != "origin") && plain.cell(1, "origin") == Cell::Empty);
    // the other panels are others
    assert!(rows(&listed(&engine, &tmp("4"))).is_empty() && names(&engine, 3).len() == 3);
    // both rows of one name are what they are
    let read = |loc: &Location| {
        let mut buf = [0u8; 20];
        let n = engine.reader(loc, &Allowed::none()).unwrap().read_at(0, &mut buf).unwrap();
        String::from_utf8_lossy(&buf[..n]).into_owned()
    };
    assert_eq!((read(&tmp("3/same.txt")), read(&tmp("3/same <2>.txt")), read(&tmp("3/c/deep/g"))), ("from b, longer".into(), "from a".into(), "g".into()));
    assert_eq!(engine.temp.real(&tmp("3/c/deep")).unwrap(), (at(&t, "c/deep"), false));
    // a folder in the panel is gone into, and has the panel above it
    let inner = listed(&engine, &tmp("3/c"));
    assert_eq!((rows(&inner), inner.location().parent()), (vec![("deep".to_string(), DIR)], Some(tmp("3/"))));
    assert_eq!(inner.cell(1, "origin"), Cell::Text(t.path("c")));
    let entry = engine.stat(&tmp("3/same <2>.txt"), false, &Allowed::none()).unwrap();
    assert_eq!((entry.name.to_string_lossy().as_str(), entry.stat.unwrap().size), ("same <2>.txt", Some(6)));
    // a filter works there as everywhere
    l.set_filter(true, Some(Text::from("*.txt")), Filter { size_min: Some(10), ..Filter::default() }).unwrap();
    l.refresh();
    settle(&l);
    assert_eq!(rows(&l), [("c".to_string(), DIR), ("same.txt".to_string(), 0)]);
    // what is no panel and no row
    for (loc, code) in [("10", Code::InvalidName), ("x", Code::InvalidName), ("3/nosuch", Code::NotFound), ("3/c/nosuch", Code::NotFound)] {
        assert_eq!(engine.stat(&tmp(loc), false, &Allowed::none()).unwrap_err().code, code, "{loc}");
    }
    assert_eq!(engine.temp.rows(10).unwrap_err().code, Code::InvalidArgument);
    assert!(engine.stat(&tmp("3"), true, &Allowed::none()).unwrap().is_dir());
}

/// To take a row out touches no file, and the names of the others stay.
#[test]
fn rows_go_and_files_stay() {
    let t = TempTree::new("temp-remove");
    for dir in ["a", "b", "c"] {
        t.dir(dir);
        t.file(&format!("{dir}/f"), dir.as_bytes());
    }
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["a/f", "b/f", "c/f"]), None).unwrap();
    assert_eq!(names(&engine, 0), ["f", "f <2>", "f <3>"]);
    let l = engine.listing(&tmp("0"), ListingOptions { check_every: Some(std::time::Duration::from_millis(5)), ..ListingOptions::default() }).unwrap();
    settle(&l);
    assert_eq!(engine.temp.remove(0, &[Text::from("f"), Text::from("nosuch")]).unwrap(), 1);
    assert_eq!(names(&engine, 0), ["f <2>", "f <3>"]);
    assert!(t.native("a/f").exists());
    // a listing that is open sees it by itself
    let began = std::time::Instant::now();
    while rows(&l).len() != 2 {
        assert!(began.elapsed().as_secs() < 30);
        l.poll();
        std::thread::sleep(std::time::Duration::from_millis(2));
    }
    // a name that is free is used again, and the row is what it says
    engine.temp.add(0, &all(&t, &["a/f"]), None).unwrap();
    assert_eq!(engine.temp.real(&tmp("0/f")).unwrap().0, at(&t, "a/f"));
    // a row of a panel in another panel is the entry itself
    engine.temp.add(1, &[tmp("0/f <2>"), tmp("0/nosuch"), tmp("0")], None).map(|did| assert_eq!(did, Added { added: 1, refused: 2, ..Added::default() })).unwrap();
    assert_eq!(engine.temp.rows(1).unwrap(), [Row { name: Text::from("f"), location: at(&t, "b/f"), confirmed: false }]);
    // a whole list, as it was kept
    let kept: Vec<Location> = engine.temp.rows(0).unwrap().into_iter().map(|r| r.location).collect();
    assert_eq!(kept, all(&t, &["b/f", "c/f", "a/f"]));
    engine.temp.set(2, &kept).unwrap();
    assert_eq!(names(&engine, 2), ["f", "f <2>", "f <3>"]);
    engine.temp.set(2, &[at(&t, "a").root()]).map(|did| assert_eq!(did.refused, 1)).unwrap();
    assert!(names(&engine, 2).is_empty());
}

#[test]
fn what_is_gone_is_shown_and_then_dropped() {
    let t = TempTree::new("temp-gone");
    t.dir("d");
    t.file("d/f", b"f");
    t.file("d/g", b"g");
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["d", "d/f", "d/g", "d/never"]), None).unwrap();
    fs::remove_file(t.native("d/f")).unwrap();
    let l = listed(&engine, &tmp("0"));
    assert_eq!(rows(&l), [("d".to_string(), DIR), ("f".to_string(), BROKEN), ("g".to_string(), 0), ("never".to_string(), BROKEN)]);
    let did = engine.temp.refresh(0, false, &Control::new()).unwrap();
    assert_eq!(did, Refreshed { left: 2, dropped: 2, held: 0, absent: 0, rest: 0 });
    assert_eq!(names(&engine, 0), ["d", "g"]);
    // stopped: nothing is dropped
    fs::remove_file(t.native("d/g")).unwrap();
    let ctl = Control::new();
    ctl.cancel();
    assert_eq!(engine.temp.refresh(0, false, &ctl).unwrap(), Refreshed { left: 2, dropped: 0, held: 0, absent: 0, rest: 2 });
    assert_eq!(names(&engine, 0).len(), 2);
}

/// Windows: a letter that is no drive now. Its rows are kept by a refresh.
#[cfg(windows)]
#[test]
fn a_drive_that_is_not_there() {
    let used = crate::sys::windows::logical_drives();
    let Some(letter) = (0..26u8).rev().find(|i| used & (1 << i) == 0).map(|i| (b'A' + i) as char) else { return };
    let engine = Engine::new();
    engine.temp.add(0, &[Location::local(&Text::from(format!("{letter}:\\d\\f"))).unwrap()], Some(&Allowed::none())).unwrap();
    let did = engine.temp.refresh(0, false, &Control::new()).unwrap();
    assert_eq!(did, Refreshed { left: 1, dropped: 0, held: 0, absent: 1, rest: 0 });
}

/// Every operation goes to the real entry.
#[test]
fn jobs_work_on_the_real_entries() {
    let t = TempTree::new("temp-jobs");
    for dir in ["a", "b", "out", "gone"] {
        t.dir(dir);
    }
    t.file("a/same", b"from a");
    t.file("b/same", b"from b");
    t.file("gone/in", b"x");
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["a/same", "b/same", "gone", "out"]), None).unwrap();
    // nobody has looked at the rows: the job looks at the way itself
    let copy = || run(&engine, Kind::Copy, vec![tmp("0/same <2>")], Some(tmp("0/out")), Options::default());
    assert_eq!(copy(), (State::Done, None));
    listed(&engine, &tmp("0"));
    assert_eq!(t.read("out/same"), b"from b");
    // renamed where it is, under its own name
    let to = Options { new_names: vec![Text::from("new")], ..Options::default() };
    assert_eq!(run(&engine, Kind::Rename, vec![tmp("0/same <2>")], None, to), (State::Done, None));
    assert_eq!(t.read("b/new"), b"from b");
    // the rows go with the entries
    assert_eq!(names(&engine, 0), ["same", "new", "gone", "out"]);
    assert_eq!(run(&engine, Kind::Delete, vec![tmp("0/same"), tmp("0/gone")], None, for_good()), (State::Done, None));
    assert!(!t.native("a/same").exists() && !t.native("gone").exists());
    assert_eq!(names(&engine, 0), ["new", "out"]);
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), Refreshed { left: 2, dropped: 0, held: 0, absent: 0, rest: 0 });
    // a panel is no folder: nothing is put into it, and it is not deleted
    for (kind, from, to) in [(Kind::Copy, at(&t, "out"), Some(tmp("0"))), (Kind::Mkdir, tmp("0/newer"), None), (Kind::Delete, tmp("0"), None)] {
        let (state, code) = run(&engine, kind, vec![from], to, for_good());
        assert_eq!(state, State::Queued);
        assert!(matches!(code, Some(Code::Unsupported | Code::NotFound)), "{code:?}");
    }
    let caps = engine.caps(&tmp("0")).unwrap();
    assert!(caps.has(Caps::READ | Caps::DELETE | Caps::ORIGIN) && !caps.has(Caps::WRITE) && !caps.has(Caps::MKDIR));
}

/// A search in a panel goes through its entries.
#[test]
fn a_search_in_a_panel() {
    let t = TempTree::new("temp-find");
    t.dir("a/sub");
    t.dir("away");
    t.file("a/sub/f", b"needle");
    t.file("g", b"needle");
    t.file("away/h", b"needle");
    folder_link(&t, "away", "a/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["a", "g", "away"]), None).unwrap();
    let search = |source: Location| {
        let mut o = Options::default();
        o.find.contains = Some(Text::from("needle"));
        let id = engine.jobs.submit(Spec::new(Kind::Find, vec![source], None, o)).unwrap();
        while !engine.jobs.get(id).unwrap().state.ended() {
            std::thread::sleep(std::time::Duration::from_millis(1));
        }
        let mut found: Vec<crate::events::Value> = engine.jobs.results(id, 0, 9).unwrap().into_iter().map(|mut r| r.remove(0)).collect();
        found.sort_by_key(|v| format!("{v:?}"));
        (found, engine.jobs.log(id, 0, 9).unwrap().iter().map(|l| l.code.clone()).collect::<Vec<_>>())
    };
    let path = |rel: &str| crate::events::Value::Text(t.path(rel));
    assert_eq!(search(tmp("0")), (vec![path("a/sub/f"), path("g")], vec![NETWORK_LINK.to_string()]));
    assert_eq!(search(tmp("0/a/sub")), (vec![path("a/sub/f")], vec![]));
    engine.temp.confirm(0, &[Text::from("away")], &Allowed::none()).unwrap();
    assert_eq!(search(tmp("0")), (vec![path("a/sub/f"), path("away/h"), path("g")], vec![]));
    // a row with a link on the way: with the pairs it was confirmed with,
    // and the search passes none
    engine.temp.set(1, &all(&t, &["a/link/h", "g"])).unwrap();
    assert_eq!(search(tmp("1")), (vec![path("g")], vec![NETWORK_LINK.to_string()]));
    engine.temp.confirm(1, &[Text::from("h")], &pairs(&t, &["a/link"])).unwrap();
    assert_eq!(search(tmp("1")), (vec![path("a/link/h"), path("g")], vec![]));
    assert_eq!(search(tmp("1/h")), (vec![path("a/link/h")], vec![]));
}

/// The place away is a marked folder: a location in it, and one behind a
/// link that leads into it. Neither is looked up until the user says yes.
#[test]
fn a_row_that_leads_away_is_held() {
    let t = TempTree::new("temp-held");
    t.dir("away/in");
    t.dir("near");
    t.file("away/in/f", b"far");
    folder_link(&t, "away", "near/link");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let zipped = Location::nested("zip", &at(&t, "away/in/a.zip"), &Text::from("m"));
    let site = Location { scheme: "sftp".into(), path: Text::from("site/f") };
    let mut places = all(&t, &["away/in", "near/link/in/f", "near/link"]);
    places.extend([zipped, site]);
    engine.temp.set(0, &places).unwrap();
    let l = listed(&engine, &tmp("0"));
    let mut got = rows(&l);
    got.sort();
    // a link that leads away is itself on this machine: it is shown, and
    // not followed
    let link = got.iter().position(|r| r.0 == "link").unwrap();
    assert_eq!(got.remove(link).1 & (LINK | HELD), LINK);
    assert_eq!(got, ["f", "f <2>", "in", "m"].map(|n| (n.to_string(), HELD)));
    let i = (0..l.count()).find(|i| l.row(*i).unwrap().name == Text::from("in")).unwrap();
    assert_eq!((l.row(i).unwrap().size, l.row(i).unwrap().mtime, l.cell(i, "origin")), (None, None, Cell::Text(t.path("away"))));
    // nothing opens it, and no job takes it
    let held = Some(Code::Other(NETWORK_LINK));
    for rel in ["0/in", "0/in/f", "0/f"] {
        assert_eq!(engine.stat(&tmp(rel), true, &Allowed::none()).err().map(|e| e.code), held, "{rel}");
        assert_eq!(engine.reader(&tmp(rel), &Allowed::none()).err().map(|e| e.code), held, "{rel}");
        assert_eq!(listed(&engine, &tmp(rel)).error().map(|e| e.code), held, "{rel}");
    }
    // picked out of this panel, into another one: they wait there too, and the
    // listing and a refresh say so
    let kept: Vec<Location> = rows(&l).iter().map(|r| tmp(&format!("0/{}", r.0))).collect();
    let did = engine.temp.add(2, &kept, Some(&Allowed::none())).unwrap();
    assert_eq!((did.added, did.waiting.len()), (5, 5));
    assert_eq!(rows(&listed(&engine, &tmp("2"))).into_iter().filter(|r| r.1 & HELD != 0).count(), 4);
    assert_eq!(engine.temp.refresh(2, false, &Control::new()).unwrap(), Refreshed { left: 5, dropped: 0, held: 4, absent: 0, rest: 0 });
    assert_eq!(engine.stat(&tmp("2/in"), true, &Allowed::none()).err().map(|e| e.code), held);
    // the pair of the link with the call: it opens the way for that call and
    // not for a row whose own location is away
    let yes = pairs(&t, &["near/link"]);
    assert_eq!(engine.stat(&tmp("0/f"), true, &yes).unwrap().stat.unwrap().size, Some(3));
    assert!(engine.reader(&tmp("0/f"), &yes).is_ok());
    assert_eq!(engine.stat(&tmp("0/in"), true, &yes).err().map(|e| e.code), held);
    let seen = engine.listing(&tmp("0"), ListingOptions { check_every: None, away: yes.clone(), ..ListingOptions::default() }).unwrap();
    settle(&seen);
    assert_eq!(rows(&seen).into_iter().filter(|r| r.1 & HELD != 0).map(|r| r.0).collect::<Vec<_>>(), ["f <2>", "in", "m"]);
    assert_eq!(engine.stat(&tmp("0/f"), true, &Allowed::none()).err().map(|e| e.code), held);
    let sum = Options { away: yes, ..Options::default() };
    assert_eq!(outcome(&engine, Spec::new(Kind::Checksum, vec![tmp("0/f")], None, sum)), Ok((State::Done, vec![], 1)));
    for rel in ["0/in", "0/in/f"] {
        assert_eq!(run(&engine, Kind::Delete, vec![tmp(rel)], None, for_good()), (State::Queued, held.clone()), "{rel}");
    }
    // (a row that is on this machine by its location: the job comes to the
    // link, and leaves the row out)
    assert_eq!(outcome(&engine, Spec::new(Kind::Delete, vec![tmp("0/f")], None, for_good())), Ok((State::Done, vec![NETWORK_LINK.to_string()], 0)));
    assert!(t.native("away/in/f").exists());
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), Refreshed { left: 5, dropped: 0, held: 4, absent: 0, rest: 0 });
    // the user says yes to two of them; for the one with a link on the way
    // the link belongs to it
    assert_eq!(engine.temp.confirm(0, &[Text::from("in"), Text::from("f"), Text::from("nosuch")], &Allowed::none()).unwrap(), 2);
    assert!(rows(&listed(&engine, &tmp("0"))).contains(&("f".to_string(), HELD)));
    assert_eq!(engine.temp.confirm(0, &[Text::from("f")], &pairs(&t, &["near/link"])).unwrap(), 1);
    let l = listed(&engine, &tmp("0"));
    assert_eq!(rows(&l).into_iter().filter(|r| r.1 & HELD != 0).map(|r| r.0).collect::<Vec<_>>(), ["f <2>", "m"]);
    assert_eq!(rows(&listed(&engine, &tmp("0/in"))), [("f".to_string(), 0)]);
    assert!(engine.reader(&tmp("0/f"), &Allowed::none()).is_ok());
    // (the job passes no pairs: they are those of the row)
    let sum = || Spec::new(Kind::Checksum, vec![tmp("0/f")], None, Options::default());
    assert_eq!(outcome(&engine, sum()), Ok((State::Done, vec![], 1)));
    assert_eq!(run(&engine, Kind::Delete, vec![tmp("0/in/f")], None, for_good()), (State::Done, None));
    assert!(!t.native("away/in/f").exists());
    // what is kept does not hold the yes
    let kept: Vec<Location> = engine.temp.rows(0).unwrap().into_iter().map(|r| r.location).collect();
    engine.temp.set(0, &kept).unwrap();
    assert!(engine.temp.rows(0).unwrap().iter().all(|r| !r.confirmed));
    // what the user picked just now needs none
    engine.temp.add(1, &all(&t, &["away/in"]), Some(&Allowed::none())).unwrap();
    assert_eq!(rows(&listed(&engine, &tmp("1"))), [("in".to_string(), DIR)]);
}

/// Windows, with the system's own count: rows that name a pipe of this
/// process, by their own text and by a link on the way.
#[cfg(windows)]
#[test]
fn nothing_a_panel_does_opens_what_a_row_names() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("temp-pipe");
    t.dir("d");
    create_raw_junction(&trap.native(), &t.native("d/junction")).unwrap();
    let mut places = all(&t, &["d/junction", "d/junction/below"]);
    if std::os::windows::fs::symlink_file(trap.text(), t.native("d/filelink")).is_ok() {
        places.extend(all(&t, &["d/filelink", "d/filelink/below"]));
    }
    // (the device form is no local path a location takes: made by hand)
    places.push(Location { scheme: crate::location::LOCAL.into(), path: Text::from(trap.text()) });
    let engine = Engine::new();
    let did = engine.temp.set(0, &places).unwrap();
    assert_eq!(did.added, places.len());
    let l = listed(&engine, &tmp("0"));
    assert_eq!(rows(&l).len(), places.len());
    engine.temp.refresh(0, false, &Control::new()).unwrap();
    // picked in this panel, for another one
    let picked: Vec<Location> = engine.temp.rows(0).unwrap().iter().map(|r| tmp("0").join(&r.name).unwrap()).collect();
    assert_eq!(engine.temp.add(1, &picked, Some(&Allowed::none())).unwrap().waiting.len(), places.len());
    let own = listed(&engine, &tmp("1"));
    // (the last that was added: the pipe is its own text)
    let last = engine.temp.rows(1).unwrap().pop().unwrap().name.to_string_lossy();
    assert!(rows(&own).contains(&(last, HELD)));
    assert_eq!(engine.temp.refresh(1, false, &Control::new()).unwrap().left, places.len());
    assert_eq!(trap.tries(), 0, "a refresh opened the pipe");
    for (name, _) in rows(&l) {
        let _ = engine.stat(&tmp(&format!("0/{name}")), true, &Allowed::none()).unwrap_err();
        let _ = engine.reader(&tmp(&format!("0/{name}")), &Allowed::none()).map(drop).unwrap_err();
        let _ = listed(&engine, &tmp(&format!("0/{name}")));
    }
    let mut o = Options::default();
    o.find.contains = Some(Text::from("x"));
    o.follow_links = true;
    assert_eq!(run(&engine, Kind::Find, vec![tmp("0")], None, o), (State::Done, None));
    assert_eq!(trap.tries(), 0, "the pipe was opened");
}

/// A text that is longer than a path can be is no place, and is not kept.
#[test]
fn a_text_that_is_too_long_is_no_row() {
    let engine = Engine::new();
    let most = crate::location::MAX_PATH;
    let head = if cfg!(windows) { "C:\\d\\" } else { "/d/" };
    // `n` units, of characters that have one unit and three bytes, or two
    // units and four bytes
    let of = |n: usize, c: &str| {
        let units = c.encode_utf16().count();
        let text = format!("{head}{}{}", "x".repeat((n - head.len()) % units), c.repeat((n - head.len()) / units));
        assert_eq!(text.encode_utf16().count(), n);
        Location::local(&Text::from(text)).unwrap()
    };
    for c in ["x", "\u{20ac}", "\u{1f600}"] {
        let long = Location::nested("zip", &of(most + 1, c), &Text::from("m"));
        let member = Location::nested("zip", &of(9, "x"), &Text::from("m".repeat(most + 1)));
        // (each part is a path)
        let whole = Location::nested("zip", &of(most, c), &Text::from("m".repeat(most)));
        let did = engine.temp.set(0, &[of(most, c), of(most + 1, c), long, member, whole, of(8_000_000, c)]).unwrap();
        assert_eq!(did, Added { added: 2, refused: 4, ..Added::default() }, "{c}");
        assert_eq!(engine.temp.rows(0).unwrap().len(), 2);
    }
}

/// As many rows as there can be, and quickly so.
#[test]
fn a_panel_has_a_bound() {
    let engine = Engine::new();
    let base = Location::local(&Text::from(if cfg!(windows) { "C:\\nowhere" } else { "/nowhere" })).unwrap();
    let places: Vec<Location> = (0..MAX_ROWS + 5).map(|i| base.join(&Text::from(format!("f{i}"))).unwrap()).collect();
    let began = std::time::Instant::now();
    assert_eq!(engine.temp.add(0, &places, None).unwrap(), Added { added: MAX_ROWS, refused: 5, ..Added::default() });
    // rows that all want one name
    let places: Vec<Location> = (0..50_000).map(|i| base.join(&Text::from(format!("d{i}"))).unwrap().join(&Text::from("same.txt")).unwrap()).collect();
    engine.temp.add(1, &places, None).unwrap();
    assert_eq!(names(&engine, 1).last().unwrap(), "same <50000>.txt");
    // (one lookup a row; with one more for every row before it this is a
    // matter of hours)
    assert!(began.elapsed().as_secs() < 30, "{:?}", began.elapsed());
    // a row that has such a name of its own (Unix)
    let odd: Vec<Location> = ["x/a", "x/a <2>", "y/a"].iter().filter_map(|p| Location::parse(&Text::from(format!("tar:{}!/{p}", if cfg!(windows) { "C:\\t.tar" } else { "/t.tar" }))).ok()).collect();
    if odd.len() == 3 {
        engine.temp.set(2, &odd).unwrap();
        assert_eq!(names(&engine, 2), ["a", "a <2>", "a <3>"]);
    }
}

/// Runs a job to its end and gives its state, its log codes and the number
/// of its results. A job that is not taken: its error.
fn outcome(engine: &Engine, spec: Spec) -> std::result::Result<(State, Vec<String>, u64), Code> {
    let id = engine.jobs.submit(spec).map_err(|e| e.code)?;
    let began = std::time::Instant::now();
    loop {
        let s = engine.jobs.get(id).unwrap();
        assert!(s.question.is_none(), "{:?}", s.question);
        if s.state.ended() {
            return Ok((s.state, engine.jobs.log(id, 0, 99).unwrap().into_iter().map(|l| l.code).collect(), s.results));
        }
        assert!(began.elapsed().as_secs() < 60);
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
}

/// Every kind of job that takes a row, with that row (or what is below it)
/// as its source.
fn every_job(row: &str, out: &Location) -> Vec<(&'static str, Spec)> {
    let one = || vec![tmp(row)];
    let to = |name: &str| Some(out.join(&Text::from(name)).unwrap());
    let with = |change: fn(&mut Options)| {
        let mut o = Options { trash: false, ..Options::default() };
        change(&mut o);
        o
    };
    let mut all = vec![
        ("size", Spec::new(Kind::Size, one(), None, with(|_| ()))),
        ("checksum", Spec::new(Kind::Checksum, one(), None, with(|_| ()))),
        ("copy", Spec::new(Kind::Copy, one(), Some(out.clone()), with(|_| ()))),
        ("copy through links", Spec::new(Kind::Copy, one(), Some(out.clone()), with(|o| o.follow_links = true))),
        ("move", Spec::new(Kind::Move, one(), Some(out.clone()), with(|_| ()))),
        ("delete", Spec::new(Kind::Delete, one(), None, with(|_| ()))),
        ("trash", Spec::new(Kind::Delete, one(), None, with(|o| o.trash = true))),
        ("rename", Spec::new(Kind::Rename, one(), None, with(|o| o.new_names = vec![Text::from("new")]))),
        ("verify", Spec::new(Kind::Verify, one(), None, with(|_| ()))),
        ("attrs", Spec::new(Kind::Attrs, one(), None, with(|o| o.mtime_ns = Some(1_000_000_000)))),
        ("parts", Spec::new(Kind::Parts, one(), None, with(|_| ()))),
        ("hard link", Spec::new(Kind::Link, one(), Some(out.clone()), with(|o| o.link = crate::provider::LinkKind::Hard))),
        ("pack", Spec::new(Kind::Pack, one(), to("new.zip"), with(|_| ()))),
        ("find", Spec::new(Kind::Find, one(), None, with(|o| o.find.contains = Some(Text::from("a"))))),
        ("mkdir", Spec::new(Kind::Mkdir, vec![tmp(&format!("{row}/made"))], None, with(|_| ()))),
    ];
    if cfg!(windows) {
        all.push(("junction", Spec::new(Kind::Link, one(), Some(out.clone()), with(|o| o.link = crate::provider::LinkKind::Junction))));
    }
    all
}

/// The entries below the test folder's `rel`, with what the files hold.
fn content(t: &TempTree, rel: &str) -> Vec<(String, Vec<u8>, std::time::SystemTime)> {
    let mut found: Vec<_> = fs::read_dir(t.native(rel))
        .unwrap()
        .map(|e| {
            let e = e.unwrap();
            (e.file_name().to_string_lossy().into_owned(), fs::read(e.path()).unwrap_or_default(), e.metadata().unwrap().modified().unwrap())
        })
        .collect();
    found.sort();
    found
}

fn state_of(engine: &Engine, n: usize, name: &str) -> u8 {
    lock(engine.shared().temp.panel(n).unwrap()).by_name[&Text::from(name)].seen.load(Ordering::Acquire)
}

/// Windows: a link on the way that nobody may open. The engine cannot say
/// where it leads, and the system goes through it all the same when it is
/// given the path. The row is held, and no job goes there.
#[cfg(windows)]
#[test]
fn a_row_that_cannot_be_looked_at_is_held() {
    let t = TempTree::new("temp-shut");
    t.dir("d");
    t.dir("away/in");
    t.dir("out");
    t.file("away/in/f", b"far away");
    folder_link(&t, "away", "d/shut");
    let _shut = Rights::change(&t, "d/shut", &["/inheritance:r"]);
    assert_eq!(fs::read(t.native("d/shut/in/f")).unwrap(), b"far away", "the system does not go through: the test proves nothing");
    held_for_good(&t, "d/shut/in/f");
}

/// Unix: a folder on the way that nobody may pass.
#[cfg(unix)]
#[test]
fn a_row_that_cannot_be_looked_at_is_held() {
    use std::os::unix::fs::PermissionsExt;
    let t = TempTree::new("temp-shut");
    t.dir("d/shut/in");
    t.dir("away/in");
    t.dir("out");
    t.file("d/shut/in/f", b"far away");
    fs::set_permissions(t.native("d/shut"), fs::Permissions::from_mode(0)).unwrap();
    if fs::metadata(t.native("d/shut/in/f")).is_ok() {
        return eprintln!("this user may do everything: the test proves nothing");
    }
    held_for_good(&t, "d/shut/in/f");
}

fn held_for_good(t: &TempTree, rel: &str) {
    let engine = Engine::new();
    engine.temp.set(0, &all(t, &[rel])).unwrap();
    let before = content(t, "away/in");
    let look = |what: &str| {
        assert_eq!((rows(&listed(&engine, &tmp("0"))), state_of(&engine, 0, "f")), (vec![("f".to_string(), HELD)], HOLD), "{what}");
    };
    look("the listing");
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), Refreshed { left: 1, dropped: 0, held: 1, absent: 0, rest: 0 });
    look("after a refresh");
    for (what, spec) in every_job("0/f", &at(t, "out")) {
        // the job is taken, and does not come to the entry: an error (of the
        // whole job for a rename, which looks at everything first)
        let (state, log, results) = outcome(&engine, Spec { options: Options { errors: crate::ops::OnError::Skip, ..spec.options.clone() }, ..spec }).unwrap();
        let want = if what == "rename" { (State::Failed, vec![]) } else { (State::Done, vec!["permission".to_string()]) };
        assert_eq!(((state, log), results), (want, 0), "{what}");
        // (a pack writes an archive without members)
        let _ = fs::remove_file(t.native("out/new.zip"));
    }
    assert_eq!((content(t, "away/in"), content(t, "out")), (before, Vec::new()));
    // the user says yes: the row is held no more, and there is still nothing
    // that says where the way leads, so nothing goes there
    engine.temp.confirm(0, &[Text::from("f")], &Allowed::none()).unwrap();
    assert_eq!(rows(&listed(&engine, &tmp("0"))), [("f".to_string(), 0)]);
    let size = Options { errors: crate::ops::OnError::Skip, ..Options::default() };
    assert_eq!(outcome(&engine, Spec::new(Kind::Size, vec![tmp("0/f")], None, size)), Ok((State::Done, vec!["permission".to_string()], 0)));
    assert_eq!(engine.reader(&tmp("0/f"), &Allowed::none()).err().map(|e| e.code), Some(Code::Permission));
}

/// How a job of the kind `what` ends whose only source was left out because
/// of a link: a pack has nothing to pack then.
fn left_out(what: &str) -> State {
    if what == "pack" {
        State::Failed
    } else {
        State::Done
    }
}

/// A folder on the way becomes a link that leads away after the listing has
/// shown the row: whatever the job, it does not go through, and the log has
/// one line.
#[test]
fn a_look_is_no_permit_for_later() {
    let pack = |engine: &Engine, from: Location, to: Location| {
        assert_eq!(outcome(engine, Spec::new(Kind::Pack, vec![from], Some(to), Options::default())), Ok((State::Done, vec![], 0)));
    };
    let kinds = every_job("0/f", &tmp("0")).len();
    let mut done = 0;
    for inside in [false, true] {
        for kind in 0..kinds {
            let t = TempTree::new("temp-swap");
            for dir in ["d/dl", "away", "out", "x"] {
                t.dir(dir);
            }
            let engine = Engine::new();
            let row = if inside {
                t.file("x/f", b"far away");
                pack(&engine, at(&t, "x/f"), at(&t, "d/dl/a.zip"));
                pack(&engine, at(&t, "x/f"), at(&t, "away/a.zip"));
                Location::nested("zip", &at(&t, "d/dl/a.zip"), &Text::from("f"))
            } else {
                t.file("d/dl/f", b"near");
                t.file("away/f", b"far away");
                at(&t, "d/dl/f")
            };
            let _mark = mark_away(&t.native("away"));
            engine.temp.set(0, &[row]).unwrap();
            assert_eq!(rows(&listed(&engine, &tmp("0"))), [("f".to_string(), 0)]);
            let (what, mut spec) = every_job("0/f", &at(&t, "out")).swap_remove(kind);
            done += 1;
            if inside && matches!(what, "hard link" | "junction") {
                // (no link leads into an archive)
                continue;
            }
            if inside && what == "attrs" {
                spec.options.mode = Some(0o600);
            }
            let before = (content(&t, "away"), content(&t, "d/dl"));
            fs::rename(t.native("d/dl"), t.native("d/was")).unwrap();
            folder_link(&t, "away", "d/dl");
            let (state, log, results) = outcome(&engine, spec).unwrap();
            assert_eq!((state, log, results), (left_out(what), vec![NETWORK_LINK.to_string()], 0), "{what} {inside}");
            assert_eq!((content(&t, "away"), content(&t, "d/was")), before, "{what} {inside}");
            assert_eq!(content(&t, "out"), [], "{what} {inside}");
            assert_eq!(names(&engine, 0), ["f"], "{what} {inside}: the row stays");
        }
    }
    assert_eq!(done, 2 * kinds);
}

/// The same for a destination, for a file of checksums, and for the
/// archive as a whole: nothing is written behind the link.
#[test]
fn a_destination_in_a_panel_is_looked_at_again() {
    let t = TempTree::new("temp-swap-to");
    for dir in ["d/dl/sub", "away/sub", "x"] {
        t.dir(dir);
    }
    t.file("x/f", b"mine");
    let engine = Engine::new();
    let pack = Spec::new(Kind::Pack, vec![at(&t, "x/f")], Some(at(&t, "d/dl/a.zip")), Options::default());
    assert_eq!(outcome(&engine, pack), Ok((State::Done, vec![], 0)));
    fs::copy(t.native("d/dl/a.zip"), t.native("away/a.zip")).unwrap();
    let whole = Location::nested("zip", &at(&t, "d/dl/a.zip"), &Text::new());
    let _mark = mark_away(&t.native("away"));
    engine.temp.set(0, &all(&t, &["d/dl/sub", "x/f", "x"])).unwrap();
    listed(&engine, &tmp("0"));
    fs::rename(t.native("d/dl"), t.native("d/was")).unwrap();
    folder_link(&t, "away", "d/dl");
    let before = content(&t, "away");
    let refused = |spec: Spec| {
        let id = engine.jobs.submit(spec).unwrap();
        while !engine.jobs.get(id).unwrap().state.ended() {
            std::thread::sleep(std::time::Duration::from_millis(1));
        }
        let s = engine.jobs.get(id).unwrap();
        (s.state, s.error.map(|e| e.code))
    };
    let no = (State::Failed, Some(Code::Other(NETWORK_LINK)));
    for (kind, to) in [(Kind::Copy, "0/sub"), (Kind::Move, "0/sub"), (Kind::Link, "0/sub"), (Kind::Checksum, "0/sub/sums")] {
        let o = Options { link: crate::provider::LinkKind::Hard, ..Options::default() };
        assert_eq!(refused(Spec::new(kind, vec![at(&t, "x/f")], Some(tmp(to)), o)), no, "{kind:?}");
    }
    assert_eq!((content(&t, "away"), content(&t, "away/sub")), (before, Vec::new()));
    // a destination that is where it was is written to
    assert_eq!(refused(Spec::new(Kind::Copy, vec![at(&t, "d/was/a.zip")], Some(tmp("0/x")), Options::default())), (State::Done, None));
    assert!(t.native("x/a.zip").exists());
    assert_eq!(whole.name(), Text::new());
}

/// Every kind of job does its work on a row nobody confirmed, by the
/// checked walk.
#[test]
fn an_unconfirmed_row_is_worked_on() {
    for inside in [false, true] {
        for kind in 0..every_job("0/f", &tmp("0")).len() {
            let t = TempTree::new("temp-near");
            t.dir("d/dl");
            t.dir("out");
            let engine = Engine::new();
            t.file("d/dl/f", b"a file");
            let row = if inside {
                let pack = Spec::new(Kind::Pack, vec![at(&t, "d/dl/f")], Some(at(&t, "d/dl/a.zip")), Options::default());
                assert_eq!(outcome(&engine, pack), Ok((State::Done, vec![], 0)));
                Location::nested("zip", &at(&t, "d/dl/a.zip"), &Text::from("f"))
            } else {
                at(&t, "d/dl/f")
            };
            engine.temp.set(0, std::slice::from_ref(&row)).unwrap();
            listed(&engine, &tmp("0"));
            let (what, spec) = every_job("0/f", &at(&t, "out")).swap_remove(kind);
            // (what a file takes, and what is for a folder; the trash of the
            // user is left alone)
            if matches!(what, "trash" | "parts" | "mkdir" | "junction" | "verify") || inside && matches!(what, "attrs" | "hard link") {
                continue;
            }
            let (state, log, results) = outcome(&engine, spec).unwrap();
            assert_eq!((state, log), (State::Done, vec![]), "{what} {inside}");
            assert_eq!(results, u64::from(matches!(what, "size" | "checksum" | "rename" | "find")), "{what} {inside}");
            let there = engine.stat(&row, false, &Allowed::none()).is_ok();
            assert_eq!(there, !matches!(what, "move" | "delete" | "rename"), "{what} {inside}");
            let made = content(&t, "out");
            assert_eq!(made.len(), usize::from(matches!(what, "copy" | "copy through links" | "move" | "hard link" | "pack")), "{what} {inside}");
            assert!(what == "pack" || made.iter().all(|f| f.1 == b"a file"), "{what} {inside}");
            assert_eq!(names(&engine, 0), if there { vec!["f"] } else if what == "rename" { vec!["new"] } else { vec![] }, "{what} {inside}");
        }
    }
}

/// Windows, with the system's own count: a link to the folder of the pipes
/// that nobody may open, and one that takes the place of a folder after the
/// listing. No job opens the pipe the row names.
#[cfg(windows)]
#[test]
fn no_job_opens_the_pipe_a_row_names() {
    use crate::sys::windows::PipeTrap;
    let t = TempTree::new("temp-pipes");
    t.dir("d/dl");
    t.dir("d/in");
    t.dir("out");
    let engine = Engine::new();
    let trap = PipeTrap::new().unwrap();
    let name = trap.text()["\\\\.\\pipe\\".len()..].to_string();
    if std::os::windows::fs::symlink_dir("\\\\.\\pipe\\", t.native("d/in/dl")).is_err() {
        return eprintln!("symbolic links are not permitted here: the test proves nothing");
    }
    // the link itself is shut, not the folder it is in: what a killed test
    // leaves can be seen
    let _shut = Rights::change(&t, "d/in/dl", &["/inheritance:r"]);
    assert!(crate::sys::windows::open_for_attributes(&t.native("d/in/dl"), false).is_err(), "the link can be opened: the test proves nothing");
    let row = format!("0/{name}");
    engine.temp.set(0, &all(&t, &[&format!("d/in/dl/{name}")])).unwrap();
    assert_eq!(rows(&listed(&engine, &tmp("0"))), [(name.clone(), HELD)]);
    engine.temp.refresh(0, false, &Control::new()).unwrap();
    for (what, spec) in every_job(&row, &at(&t, "out")) {
        let _ = outcome(&engine, Spec { options: Options { errors: crate::ops::OnError::Skip, ..spec.options.clone() }, ..spec });
        assert_eq!(trap.tries(), 0, "{what}: the pipe was opened");
        // (not a matter of a pair: the archive is there, without members)
        let _ = fs::remove_file(t.native("out/new.zip"));
    }
    // a plain file is shown, and then a folder on the way is swapped
    t.file(&format!("d/dl/{name}"), b"near");
    engine.temp.set(0, &all(&t, &[&format!("d/dl/{name}")])).unwrap();
    assert_eq!(rows(&listed(&engine, &tmp("0"))), [(name.clone(), 0)]);
    fs::rename(t.native("d/dl"), t.native("d/was")).unwrap();
    std::os::windows::fs::symlink_dir("\\\\.\\pipe\\", t.native("d/dl")).unwrap();
    for (what, spec) in every_job(&row, &at(&t, "out")) {
        assert_eq!(outcome(&engine, spec), Ok((left_out(what), vec![NETWORK_LINK.to_string()], 0)), "{what}");
        assert_eq!(trap.tries(), 0, "{what}: the pipe was opened");
    }
    // the same for a member of an archive that has the name of the pipe
    fs::remove_dir(t.native("d/dl")).unwrap();
    t.dir("d/dl");
    t.file("d/f", b"packed");
    let pack = Spec::new(Kind::Pack, vec![at(&t, "d/f")], Some(at(&t, &format!("d/dl/{name}.zip"))), Options::default());
    assert_eq!(outcome(&engine, pack), Ok((State::Done, vec![], 0)));
    fs::rename(t.native(&format!("d/dl/{name}.zip")), t.native(&format!("d/dl/{name}"))).unwrap();
    engine.temp.set(1, &[Location::nested("zip", &at(&t, &format!("d/dl/{name}")), &Text::from("f"))]).unwrap();
    assert_eq!(rows(&listed(&engine, &tmp("1"))), [("f".to_string(), 0)]);
    fs::rename(t.native("d/dl"), t.native("d/was too")).unwrap();
    std::os::windows::fs::symlink_dir("\\\\.\\pipe\\", t.native("d/dl")).unwrap();
    for (what, spec) in every_job("1/f", &at(&t, "out")) {
        let _ = outcome(&engine, Spec { options: Options { errors: crate::ops::OnError::Skip, ..spec.options.clone() }, ..spec });
        assert_eq!(trap.tries(), 0, "{what} in an archive: the pipe was opened");
        let _ = fs::remove_file(t.native("out/new.zip"));
    }
    // the count works: with the pair of the link the pipe is opened
    engine.temp.confirm(0, &[Text::from(name.as_str())], &pairs(&t, &["d/dl"])).unwrap();
    let sum = Spec::new(Kind::Checksum, vec![tmp(&row)], None, Options { errors: crate::ops::OnError::Skip, ..Options::default() });
    let _ = outcome(&engine, sum);
    assert!(trap.tries() > 0, "the pipe does not count: the test proves nothing");
}

/// The rows of a panel after jobs that got their sources from it.
#[test]
fn rows_follow_what_a_job_did() {
    let t = TempTree::new("temp-follow");
    for dir in ["t1", "t2", "t3/sub", "out"] {
        t.dir(dir);
    }
    for file in ["t1/a", "t2/a", "t3/a", "t3/sub/deep", "t1/keep", "t2/other"] {
        t.file(file, file.as_bytes());
    }
    let engine = Engine::new();
    let places = ["t1/a", "t2/a", "t3/a", "t3", "t3/sub/deep", "t1/keep"];
    engine.temp.add(0, &all(&t, &places), None).unwrap();
    engine.temp.add(1, &all(&t, &["t1/a"]), None).unwrap();
    engine.temp.confirm(0, &[Text::from("a <2>")], &Allowed::none()).unwrap();
    listed(&engine, &tmp("0"));
    let shown = || -> Vec<(String, String, bool)> {
        let below = t.root.to_string_lossy().len() + 1;
        engine.temp.rows(0).unwrap().iter().map(|r| (r.name.to_string_lossy(), r.location.to_text().to_string_lossy()[below..].replace('\\', "/"), r.confirmed)).collect()
    };
    let row = |name: &str, at: &str, yes: bool| (name.to_string(), at.to_string(), yes);
    assert_eq!(shown()[..3], [row("a", "t1/a", false), row("a <2>", "t2/a", true), row("a <3>", "t3/a", false)]);
    let renames = |from: &[&str], to: &[&str]| {
        let o = Options { new_names: to.iter().map(|n| Text::from(*n)).collect(), errors: crate::ops::OnError::Skip, ..Options::default() };
        Spec::new(Kind::Rename, from.iter().map(|n| tmp(&format!("0/{n}"))).collect(), None, o)
    };
    // two rows get the same name, one another; the third keeps its own
    assert_eq!(outcome(&engine, renames(&["a", "a <2>"], &["x", "x"])), Ok((State::Done, vec![], 2)));
    assert_eq!(shown()[..3], [row("x", "t1/x", false), row("x <2>", "t2/x", true), row("a <3>", "t3/a", false)]);
    // each is what its name says, with no look in between
    assert_eq!((t.read("t1/x"), t.read("t2/x")), (b"t1/a".to_vec(), b"t2/a".to_vec()));
    assert_eq!(engine.temp.real(&tmp("0/x <2>")).unwrap(), (at(&t, "t2/x"), true));
    assert_eq!(outcome(&engine, renames(&["x"], &["a"])), Ok((State::Done, vec![], 1)));
    assert_eq!(shown()[0], row("a", "t1/a", false));
    // another panel is not touched by a job of this one
    assert_eq!(names(&engine, 1), ["a"]);
    // a folder and an entry in it: the rows below go along
    assert_eq!(outcome(&engine, renames(&["t3", "a <3>"], &["T", "b"])), Ok((State::Done, vec![], 2)));
    assert_eq!(shown()[2..5], [row("b", "T/b", false), row("T", "T", false), row("deep", "T/sub/deep", false)]);
    // two that change their names with each other
    assert_eq!(outcome(&engine, renames(&["a", "keep"], &["keep", "a"])), Ok((State::Done, vec![], 2)));
    assert_eq!((shown()[0].clone(), shown()[5].clone()), (row("keep", "t1/keep", false), row("a", "t1/a", false)));
    assert_eq!((t.read("t1/keep"), t.read("t1/a")), (b"t1/a".to_vec(), b"t1/keep".to_vec()));
    // a job that is refused changes no row
    let was = shown();
    assert!(matches!(outcome(&engine, renames(&["x <2>"], &["other"])), Ok((State::Failed, _, 0))));
    assert_eq!(shown(), was);
    // a move, and a delete of a folder with a row below it
    let to = Some(at(&t, "out"));
    assert_eq!(outcome(&engine, Spec::new(Kind::Copy, vec![tmp("0/x <2>")], to.clone(), Options::default())), Ok((State::Done, vec![], 0)));
    assert_eq!(shown(), was);
    let skip = || Options { exists: crate::ops::Exists::Skip, trash: false, ..Options::default() };
    let (state, _, _) = outcome(&engine, Spec::new(Kind::Move, vec![tmp("0/x <2>"), tmp("0/a")], to, skip())).unwrap();
    assert_eq!(state, State::Done);
    // (`x` is there: left out, and its row stays)
    assert_eq!(shown().iter().map(|r| r.0.as_str()).collect::<Vec<_>>(), ["keep", "x <2>", "b", "T", "deep"]);
    assert_eq!(outcome(&engine, Spec::new(Kind::Delete, vec![tmp("0/T")], None, skip())), Ok((State::Done, vec![], 0)));
    assert_eq!(shown(), [row("keep", "t1/keep", false), row("x <2>", "t2/x", true)]);
}

/// A job that is stopped, and one that ends in an error, have done what
/// they have done.
#[test]
fn rows_follow_a_job_that_does_not_end_well() {
    let t = TempTree::new("temp-stopped");
    t.dir("d");
    for i in 0..5 {
        t.file(&format!("d/f{i}"), b"x");
    }
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["d/f0", "d/f1", "d/f2", "d/f3", "d/f4"]), None).unwrap();
    listed(&engine, &tmp("0"));
    for cancel in [false, true] {
        let mut spec = Spec::new(Kind::Delete, names(&engine, 0).iter().map(|name| tmp(&format!("0/{name}"))).collect(), None, for_good());
        spec.options.errors = crate::ops::OnError::Cancel;
        let nth = std::sync::atomic::AtomicUsize::new(0);
        let gone = t.native("d/f1");
        spec.seam = Some(Arc::new(move |job, point, _| {
            if point == "delete" && nth.fetch_add(1, Ordering::SeqCst) == 1 {
                if cancel {
                    // the one in hand is still done
                    job.ctl.cancel();
                } else {
                    // it goes before the job gets to it: an error
                    fs::remove_file(&gone).unwrap();
                }
            }
        }));
        let (state, _, _) = outcome(&engine, spec).unwrap();
        if cancel {
            assert_eq!((state, names(&engine, 0)), (State::Cancelled, vec!["f4".to_string()]));
        } else {
            assert_eq!((state, names(&engine, 0)), (State::Failed, ["f1", "f2", "f3", "f4"].map(String::from).to_vec()));
            engine.temp.refresh(0, false, &Control::new()).unwrap();
        }
    }
}

/// A folder that was moved without one of its files is still there, and so
/// is its row.
#[test]
fn a_row_of_what_is_left_stays() {
    let t = TempTree::new("temp-left");
    for dir in ["m", "out/m"] {
        t.dir(dir);
    }
    t.file("m/x", b"new");
    t.file("m/y", b"y");
    t.file("out/m/x", b"old");
    let engine = Engine::new();
    engine.temp.set(0, &all(&t, &["m"])).unwrap();
    listed(&engine, &tmp("0"));
    let mut spec = Spec::new(Kind::Move, vec![tmp("0/m")], Some(at(&t, "out")), Options::default());
    spec.options.exists = crate::ops::Exists::Skip;
    assert_eq!(outcome(&engine, spec).unwrap().0, State::Done);
    assert!(t.native("m/x").exists() && !t.native("m/y").exists());
    assert_eq!(names(&engine, 0), ["m"]);
}

/// Members of an archive: their rows follow when it is written, also when
/// it is the archive that gets another name.
#[test]
fn rows_of_members_follow() {
    let t = TempTree::new("temp-members");
    t.dir("d/in");
    t.file("d/in/f", b"f");
    t.file("d/in/g", b"g");
    let engine = Engine::new();
    let pack = Spec::new(Kind::Pack, vec![at(&t, "d/in")], Some(at(&t, "d/a.zip")), Options::default());
    assert_eq!(outcome(&engine, pack), Ok((State::Done, vec![], 0)));
    let member = |zip: &str, rel: &str| Location::nested("zip", &at(&t, zip), &Text::from(rel));
    engine.temp.set(0, &[at(&t, "d/a.zip"), member("d/a.zip", "in/f"), member("d/a.zip", "in/g")]).unwrap();
    listed(&engine, &tmp("0"));
    let rename = |from: &str, to: &str, fails: bool| {
        let mut spec = Spec::new(Kind::Rename, vec![tmp(from)], None, Options { new_names: vec![Text::from(to)], ..Options::default() });
        spec.seam = Some(Arc::new(move |job, point, _| {
            if fails && point == "archive" {
                job.ctl.cancel();
            }
        }));
        outcome(&engine, spec).unwrap().0
    };
    let places = || engine.temp.rows(0).unwrap().into_iter().map(|r| r.location).collect::<Vec<_>>();
    assert_eq!(rename("0/f", "h", false), State::Done);
    assert_eq!(places(), [at(&t, "d/a.zip"), member("d/a.zip", "in/h"), member("d/a.zip", "in/g")]);
    // the archive was not written: nothing has another name
    assert_eq!(rename("0/g", "i", true), State::Cancelled);
    assert_eq!(places(), [at(&t, "d/a.zip"), member("d/a.zip", "in/h"), member("d/a.zip", "in/g")]);
    // ... and nothing is gone
    let mut spec = Spec::new(Kind::Delete, vec![tmp("0/g")], None, for_good());
    spec.seam = Some(Arc::new(|job, point, _| {
        if point == "archive" {
            job.ctl.cancel();
        }
    }));
    assert_eq!(outcome(&engine, spec).unwrap().0, State::Cancelled);
    assert_eq!(places(), [at(&t, "d/a.zip"), member("d/a.zip", "in/h"), member("d/a.zip", "in/g")]);
    assert_eq!(rename("0/a.zip", "b.zip", false), State::Done);
    assert_eq!(places(), [at(&t, "d/b.zip"), member("d/b.zip", "in/h"), member("d/b.zip", "in/g")]);
    assert_eq!(outcome(&engine, Spec::new(Kind::Delete, vec![tmp("0/b.zip")], None, for_good())), Ok((State::Done, vec![], 0)));
    assert!(places().is_empty());
}

/// Refreshes with short times end after about as many looks as one long
/// refresh, and drop what is gone, also when that is at the end.
/// What a row passes on: to a row of the same panel the yes and the pairs,
/// to one of another panel nothing.
#[test]
fn a_row_made_from_a_row() {
    let t = TempTree::new("temp-row-row");
    t.dir("one/d");
    t.dir("here");
    t.file("one/d/g", b"gg");
    folder_link(&t, "one", "here/link");
    let pairs = crate::testutil::pairs(&t, &["here/link"]);
    let none = Allowed::none();
    let engine = Engine::new();
    engine.temp.add(0, &all(&t, &["here/link/d"]), None).unwrap();
    engine.temp.confirm(0, &[Text::from("d")], &pairs).unwrap();
    let _one = mark_away(&t.native("one"));
    for (panel, call, yes) in [(0, None, true), (1, None, false), (2, Some(&pairs), true), (3, Some(&none), false)] {
        engine.temp.add(panel, &[tmp("0/d/g")], call).unwrap();
        let row = engine.temp.rows(panel).unwrap().into_iter().find(|r| r.name == Text::from("g")).unwrap();
        assert_eq!((row.location, row.confirmed), (at(&t, "here/link/d/g"), panel == 0 || call.is_some()), "{panel}");
        let seen = engine.stat(&tmp(&format!("{panel}/g")), false, &none).map(|_| ()).map_err(|e| e.code);
        assert_eq!(seen, if yes { Ok(()) } else { Err(Code::Other(NETWORK_LINK)) }, "{panel}");
    }
}

/// The pairs of a call count besides those of the row, and for that call.
#[test]
fn the_pairs_of_a_call_and_those_of_a_row() {
    let t = TempTree::new("temp-two-pairs");
    for rel in ["one", "two", "here"] {
        t.dir(rel);
    }
    t.file("two/f", b"ff");
    folder_link(&t, "one", "here/link");
    if !t.far_link("one/on", "two") {
        return;
    }
    let engine = Engine::new();
    let _marks = [mark_away(&t.native("one")), mark_away(&t.native("two"))];
    engine.temp.add(0, &all(&t, &["here/link/on/f"]), None).unwrap();
    let (first, second) = (crate::testutil::pairs(&t, &["here/link"]), crate::testutil::pairs(&t, &["one/on"]));
    let row = tmp("0/f");
    let size = |away: &Allowed| engine.stat(&row, false, away).map(|e| e.stat.unwrap().size).map_err(|e| e.path);
    let names = [Text::from("f")];
    for (stored, call) in [(&first, &second), (&second, &first)] {
        engine.temp.confirm(0, &names, stored).unwrap();
        for _ in 0..2 {
            assert!(size(&Allowed::none()).is_err());
            assert!(size(stored).is_err());
            assert_eq!(size(call), Ok(Some(2)));
        }
    }
    engine.temp.confirm(0, &names, &Allowed::none()).unwrap();
    assert_eq!(size(&first.and(&second)), Ok(Some(2)));
}

#[test]
fn a_refresh_goes_on_where_it_stopped() {
    let t = TempTree::new("temp-rounds");
    t.dir("d");
    let mut places: Vec<Location> = (0..6000)
        .map(|i| {
            let rel = format!("d/f{i}");
            t.file(&rel, b"");
            at(&t, &rel)
        })
        .collect();
    places.extend((0..10).map(|i| at(&t, &format!("d/gone{i}"))));
    let engine = Engine::new();
    engine.temp.set(0, &places).unwrap();
    let looks = || -> u32 { lock(engine.shared().temp.panel(0).unwrap()).rows.iter().map(|(_, item)| item.looks.load(Ordering::Relaxed)).sum() };
    let whole = Refreshed { left: 6000, dropped: 10, held: 0, absent: 0, rest: 0 };
    for millis in [20, 50] {
        let (mut calls, before, began) = (0, looks(), Instant::now());
        loop {
            let did = engine.temp.refresh(0, false, &Control::with_timeout(Duration::from_millis(millis))).unwrap();
            calls += 1;
            if did.rest == 0 {
                assert_eq!(did, whole, "{millis} ms, {calls} calls");
                break;
            }
            assert!(began.elapsed() < Duration::from_secs(120), "{millis} ms: {did:?} after {calls} calls");
        }
        assert_eq!(names(&engine, 0).len(), 6000);
        // (the look a call was ended in is made again)
        let made = looks() - before;
        assert!((6000..=6000 + calls).contains(&made), "{millis} ms: {made} looks in {calls} calls");
        engine.temp.add(0, &places[6000..], None).unwrap();
    }
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), whole);
}

/// Calls without any time get on by a row each, so a loop of them ends; and
/// a call has the numbers of the round it was in, also when another ended it.
#[test]
fn a_refresh_without_time_gets_on() {
    let t = TempTree::new("temp-no-time");
    for name in ["a", "b", "c"] {
        t.file(name, b"");
    }
    let engine = Engine::new();
    engine.temp.set(0, &all(&t, &["a", "gone1", "b", "gone2", "c"])).unwrap();
    // (on a machine under load a look may take longer than its time, and then
    // than all the time a row has: the row stays, and the next round has it)
    let mut gone = 0;
    let round = || {
        for calls in 1.. {
            let did = engine.temp.refresh(0, false, &Control::with_timeout(Duration::ZERO)).unwrap();
            // (only the first row of a call has time of its own)
            assert!(did.rest + calls >= did.left + did.dropped, "{did:?} after {calls} calls");
            if did.rest == 0 {
                return did;
            }
            assert!(calls < 5 * MOST_CALLS, "{did:?} after {calls} calls");
        }
        unreachable!()
    };
    for _ in 0..20 {
        let did = round();
        gone += did.dropped;
        assert_eq!(did.left, 5 - gone, "{did:?}");
        if gone == 2 {
            break;
        }
    }
    assert_eq!((names(&engine, 0), round().dropped), (["a", "b", "c"].map(str::to_string).to_vec(), 0));
    let mut panel = lock(engine.shared().temp.panel(0).unwrap());
    let round = panel.round;
    panel.dropped = 2;
    assert_eq!(panel.dropped_in(round), 2);
    panel.next_round();
    assert_eq!((panel.dropped_in(round), panel.dropped_in(round + 1)), (2, 0));
}

/// A row that answers in no call: a loop of calls without time ends all the
/// same, and the row counts as one whose drive is not there.
#[test]
fn a_row_that_never_answers_in_time() {
    let t = TempTree::new("temp-hangs");
    for name in ["a", "b", "c"] {
        t.file(name, b"");
    }
    let engine = Engine::new();
    engine.temp.set(0, &all(&t, &["a", "b", "c"])).unwrap();
    let row = |i: usize| lock(engine.shared().temp.panel(0).unwrap()).rows[i].1.clone();
    row(1).hangs.store(true, Ordering::Relaxed);
    let began = Instant::now();
    let mut calls = 0;
    let did = loop {
        calls += 1;
        let did = engine.temp.refresh(0, false, &Control::with_timeout(Duration::ZERO)).unwrap();
        if did.rest == 0 {
            break did;
        }
        assert!(calls < 3 * MOST_CALLS, "{did:?} after {calls} calls");
    };
    assert_eq!((did.left, did.dropped, did.absent), (3, 0, 1));
    assert!(began.elapsed() >= PATIENCE, "{:?}", began.elapsed());
    // every look had its time, so there were no more of them than fit
    let looks = row(1).looks.load(Ordering::Relaxed) as usize;
    assert!((1..=MOST_CALLS).contains(&looks), "{looks} looks at a row that does not answer");
    assert_eq!(MOST_CALLS, 40);
}

/// A row nobody said yes to gets no yes by being picked: not in another
/// panel, not in its own, not for what is below it, and the caller is told.
#[test]
fn a_row_that_waits_goes_on_waiting() {
    let t = TempTree::new("temp-waits");
    t.dir("d");
    for name in ["a", "b", "d/in"] {
        t.file(name, b"");
    }
    let engine = Engine::new();
    let yes = Allowed::none();
    let texts = |names: &[&str]| names.iter().map(|n| Text::from(*n)).collect::<Vec<_>>();
    let state = |n: usize| engine.temp.rows(n).unwrap().iter().map(|r| (r.name.to_string_lossy(), r.confirmed)).collect::<Vec<_>>();
    let is = |rows: &[(&str, bool)]| rows.iter().map(|(n, yes)| (n.to_string(), *yes)).collect::<Vec<_>>();
    // from a file: no yes; one of them gets it
    engine.temp.set(0, &all(&t, &["a", "b", "d"])).unwrap();
    engine.temp.confirm(0, &texts(&["a"]), &yes).unwrap();
    // to another panel, as picked, with a real location beside them
    let mut from = vec![tmp("0/a"), tmp("0/b"), tmp("0/d/in"), tmp("0/b")];
    from.extend(all(&t, &["d"]));
    let did = engine.temp.add(1, &from, Some(&yes)).unwrap();
    assert_eq!(did, Added { added: 4, known: 1, refused: 0, waiting: texts(&["b", "in"]) });
    assert_eq!(state(1), is(&[("a", true), ("b", false), ("in", false), ("d", true)]));
    // a second hop, and back into its own panel
    let did = engine.temp.add(2, &[tmp("1/b"), tmp("1/a")], Some(&yes)).unwrap();
    assert_eq!((did.waiting, state(2)), (texts(&["b"]), is(&[("b", false), ("a", true)])));
    let did = engine.temp.add(0, &[tmp("0/b"), tmp("1/b"), tmp("0/d/in")], Some(&yes)).unwrap();
    assert_eq!((did.added, did.known, did.waiting), (1, 2, texts(&["b", "in"])));
    assert_eq!(state(0), is(&[("a", true), ("b", false), ("d", false), ("in", false)]));
    // a row that waits takes no yes away from one that has it
    engine.temp.confirm(1, &texts(&["b"]), &yes).unwrap();
    let did = engine.temp.add(1, &[tmp("0/b")], Some(&yes)).unwrap();
    assert_eq!((did.known, did.waiting.len(), state(1)[1].1), (1, 0, true));
    // without a yes nothing is said to wait, and a row of another panel has none
    let did = engine.temp.add(3, &[tmp("0/a"), tmp("0/b")], None).unwrap();
    assert_eq!((did.waiting.len(), state(3)), (0, is(&[("a", false), ("b", false)])));
    // the yes is `confirm`, or the real location
    engine.temp.confirm(3, &texts(&["a"]), &yes).unwrap();
    engine.temp.add(3, &all(&t, &["b"]), Some(&yes)).unwrap();
    assert_eq!(state(3), is(&[("a", true), ("b", true)]));
}

/// What a round is when the rows change between two calls (module text,
/// "Rounds").
#[test]
fn a_round_and_rows_that_change() {
    let t = TempTree::new("temp-round");
    for name in ["a", "b", "c", "d"] {
        t.file(name, b"");
    }
    let engine = Engine::new();
    let none = Control::new();
    none.cancel();
    let did = |left: usize, dropped: usize, rest: usize| Refreshed { left, dropped, held: 0, absent: 0, rest };
    let looked_at = |n: usize, k: usize| {
        let panel = lock(engine.shared().temp.panel(n).unwrap());
        for (_, item) in panel.rows.iter().take(k) {
            item.seen.store(HERE, Ordering::Release);
            item.round.store(panel.round, Ordering::Release);
        }
    };
    engine.temp.set(0, &all(&t, &["a", "gone1", "b", "gone2"])).unwrap();
    // no time at all: nothing is looked at, and nothing is dropped
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 4));
    // half of it was looked at in calls before; a row comes and one goes
    looked_at(0, 2);
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 2));
    engine.temp.add(0, &all(&t, &["gone3"]), None).unwrap();
    engine.temp.remove(0, &[Text::from("b")]).unwrap();
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 2));
    // (`gone1` has the look of this round: the next one finds it gone)
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), did(2, 2, 0));
    assert_eq!(names(&engine, 0), ["a", "gone1"]);
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), did(1, 1, 0));
    // a new yes and a new place are looked at again, `restart` looks at all
    engine.temp.set(0, &all(&t, &["a", "b", "c", "d"])).unwrap();
    looked_at(0, 3);
    engine.temp.confirm(0, &[Text::from("b")], &Allowed::none()).unwrap();
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 2));
    let to = Options { new_names: vec![Text::from("e")], ..Options::default() };
    assert_eq!(run(&engine, Kind::Rename, vec![tmp("0/a")], None, to), (State::Done, None));
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 3));
    looked_at(0, 4);
    lock(engine.shared().temp.panel(0).unwrap()).rows[3].1.round.store(0, Ordering::Release);
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), did(4, 0, 1));
    assert_eq!(engine.temp.refresh(0, true, &none).unwrap(), did(4, 0, 4));
    // another list, and an empty one
    engine.temp.set(0, &all(&t, &["b", "gone"])).unwrap();
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), did(1, 1, 0));
    engine.temp.set(0, &[]).unwrap();
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), did(0, 0, 0));
}

/// A row whose look does not end in the time of the calls is looked at for
/// a while, by one call after the other, and then the round goes on.
#[test]
fn a_row_that_does_not_answer_does_not_hold_up_a_round() {
    let t = TempTree::new("temp-slow");
    t.file("a", b"");
    t.file("b", b"");
    let engine = Engine::new();
    engine.temp.set(0, &all(&t, &["a", "b"])).unwrap();
    // what a call leaves that was ended in the look at `a`
    let was_slow = |time: Duration| {
        let mut panel = lock(engine.shared().temp.panel(0).unwrap());
        let item = panel.rows[0].1.clone();
        panel.note_slow(item, time);
    };
    was_slow(PATIENCE / 2);
    let none = Control::new();
    none.cancel();
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap().rest, 2);
    // the time of two calls together
    was_slow(PATIENCE / 2);
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap(), Refreshed { left: 2, dropped: 0, held: 0, absent: 1, rest: 1 });
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), Refreshed { left: 2, dropped: 0, held: 0, absent: 1, rest: 0 });
    // it was in time for once: nothing is kept of it
    was_slow(PATIENCE / 2);
    assert_eq!(engine.temp.refresh(0, false, &Control::new()).unwrap(), Refreshed { left: 2, dropped: 0, held: 0, absent: 0, rest: 0 });
    was_slow(PATIENCE / 2);
    assert_eq!(engine.temp.refresh(0, false, &none).unwrap().rest, 2);
}

/// An entry gets the name of one that is gone and still has a row: the place
/// has one row, and the names stay names of one row each.
#[test]
fn one_place_has_one_row() {
    let t = TempTree::new("temp-one-place");
    t.file("a", b"a");
    t.file("b", b"b");
    let engine = Engine::new();
    engine.temp.set(0, &all(&t, &["a", "b"])).unwrap();
    listed(&engine, &tmp("0"));
    fs::remove_file(t.native("b")).unwrap();
    let to_b = Options { new_names: vec![Text::from("b")], ..Options::default() };
    let done = outcome(&engine, Spec::new(Kind::Rename, vec![tmp("0/a")], None, to_b)).unwrap();
    assert_eq!((done.0, done.1), (State::Done, vec![]));
    assert_eq!(names(&engine, 0), ["b"]);
    assert_eq!(engine.temp.real(&tmp("0/b")).unwrap().0, at(&t, "b"));
    // the place is known: it cannot be added again, and can be when it went
    let added = engine.temp.add(0, &all(&t, &["b"]), None).unwrap();
    assert_eq!((added.added, added.known), (0, 1));
    assert_eq!(engine.temp.remove(0, &[Text::from("b")]).unwrap(), 1);
    assert_eq!(engine.temp.add(0, &all(&t, &["b"]), None).unwrap().added, 1);
}

//! Tests of the option `away` (module text of `ops.rs`, "Links that lead
//! away"): every kind of job comes to its sources, its destination, an
//! archive's file and a file of checksums through a link that leads away
//! only with the pair of that link, and with nothing else.

use super::*;
use crate::allow::Allowed;
use crate::error::Code;
use crate::local::mark_away;
use crate::provider::{LinkKind, NETWORK_LINK};

/// What `where` a job goes through the link: to its source, or to its
/// destination.
#[derive(Clone, Copy, PartialEq, Debug)]
enum End {
    Source,
    Destination,
}
use End::{Destination, Source};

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

/// Two places away with the same names in them, and a folder here.
fn furnish(t: &TempTree) {
    let engine = Engine::new();
    for place in ["one", "two", "near", "own"] {
        t.dir(&format!("{place}/d"));
        t.file(&format!("{place}/f"), b"a file");
        t.file(&format!("{place}/d/g"), b"in it");
        done(&engine, spec(Kind::Checksum, t, &[&format!("{place}/f")], Some(&format!("{place}/sums")), Options::default()));
        done(&engine, spec(Kind::Pack, t, &[&format!("{place}/f"), &format!("{place}/d")], Some(&format!("{place}/a.zip")), Options::default()));
    }
    t.dir("here");
    t.dir("out");
}

/// Every kind of job, with something behind `here/link` in its hand.
fn every_job(t: &TempTree) -> Vec<(&'static str, End, Spec)> {
    every_job_behind(t, "here/link")
}

fn every_job_behind(t: &TempTree, link: &str) -> Vec<(&'static str, End, Spec)> {
    let there = |rel: &str| loc(t, &format!("{link}/{rel}"));
    let member = |zip: Location, rel: &str| Location::nested("zip", &zip, &Text::from(rel));
    let o = |change: fn(&mut Options)| {
        let mut o = Options { trash: false, errors: OnError::Skip, ..Options::default() };
        change(&mut o);
        o
    };
    let plain = || o(|_| ());
    let out = || Some(loc(t, "out"));
    let near = || vec![loc(t, "near/f")];
    let hard = || o(|o| o.link = LinkKind::Hard);
    let named = || o(|o| o.new_names = vec![Text::from("new")]);
    let search = || o(|o| o.find.contains = Some(Text::from("i")));
    let zip = || there("a.zip");
    #[allow(unused_mut)]
    let mut all = vec![
        ("size", Source, Spec::new(Kind::Size, vec![there("d")], None, plain())),
        ("checksum", Source, Spec::new(Kind::Checksum, vec![there("f")], None, plain())),
        ("copy", Source, Spec::new(Kind::Copy, vec![there("d")], out(), plain())),
        ("copy, followed", Source, Spec::new(Kind::Copy, vec![there("d")], out(), o(|o| o.follow_links = true))),
        ("move", Source, Spec::new(Kind::Move, vec![there("d")], out(), plain())),
        ("delete", Source, Spec::new(Kind::Delete, vec![there("d")], None, plain())),
        ("rename", Source, Spec::new(Kind::Rename, vec![there("f")], None, named())),
        ("verify", Source, Spec::new(Kind::Verify, vec![there("sums")], None, plain())),
        ("attrs", Source, Spec::new(Kind::Attrs, vec![there("f")], None, o(|o| o.mtime_ns = Some(1_000_000_000)))),
        ("parts", Source, Spec::new(Kind::Parts, vec![there("d")], None, plain())),
        ("find", Source, Spec::new(Kind::Find, vec![there("d")], None, search())),
        ("find, the link", Source, Spec::new(Kind::Find, vec![loc(t, link)], None, search())),
        ("mkdir", Source, Spec::new(Kind::Mkdir, vec![there("made")], None, plain())),
        ("hard link", Source, Spec::new(Kind::Link, vec![there("f")], out(), hard())),
        ("pack", Source, Spec::new(Kind::Pack, vec![there("f")], Some(loc(t, "out/new.zip")), plain())),
        ("unpack", Source, Spec::new(Kind::Copy, vec![member(zip(), "f")], out(), plain())),
        ("unpack the whole", Source, Spec::new(Kind::Copy, vec![member(zip(), "")], out(), plain())),
        ("checksum of a member", Source, Spec::new(Kind::Checksum, vec![member(zip(), "f")], None, plain())),
        ("delete a member", Source, Spec::new(Kind::Delete, vec![member(zip(), "f")], None, plain())),
        ("rename a member", Source, Spec::new(Kind::Rename, vec![member(zip(), "f")], None, named())),
        ("copy to", Destination, Spec::new(Kind::Copy, near(), Some(there("d")), plain())),
        ("move to", Destination, Spec::new(Kind::Move, near(), Some(there("d")), plain())),
        ("link in", Destination, Spec::new(Kind::Link, near(), Some(there("d")), hard())),
        ("checksum to", Destination, Spec::new(Kind::Checksum, near(), Some(there("d/sums")), plain())),
        ("pack to", Destination, Spec::new(Kind::Pack, near(), Some(there("d/new.zip")), plain())),
        ("copy into an archive", Destination, Spec::new(Kind::Copy, near(), Some(member(zip(), "d")), plain())),
    ];
    #[cfg(windows)]
    all.push(("junction", Source, Spec::new(Kind::Link, vec![there("d")], out(), o(|o| o.link = LinkKind::Junction))));
    all
}

/// Everything below `rel`: names, what the files hold, times.
fn all_of(t: &TempTree, rel: &str) -> Vec<(String, Vec<u8>, std::time::SystemTime)> {
    tree(t, rel)
        .into_iter()
        .map(|name| {
            let at = t.native(&format!("{rel}/{}", name.trim_end_matches('/')));
            let modified = fs::symlink_metadata(&at).unwrap().modified().unwrap();
            (name, fs::read(&at).unwrap_or_default(), modified)
        })
        .collect()
}

/// What a link of the tree holds now, by its own path.
fn held_by(t: &TempTree, link: &str) -> Text {
    crate::local::LocalProvider::new().read_link(&t.path(link), &crate::provider::Control::new()).unwrap()
}

/// The job did not go through the link `here/link`, and says which link it
/// was and what it holds now.
fn refused(engine: &Engine, t: &TempTree, what: &str, end: End, s: &Summary) {
    refused_at(engine, t, "here/link", what, end, s);
}

fn refused_at(engine: &Engine, t: &TempTree, link: &str, what: &str, end: End, s: &Summary) {
    let is = Some((t.path(link), Some(held_by(t, link))));
    let lines = engine.jobs.log(s.id, 0, 99).unwrap();
    if end == Source {
        if what.starts_with("pack, ") || what == "pack" {
            // there is nothing to pack: no archive, and the error
            let e = s.error.clone().expect(what);
            assert_eq!((s.state, e.code, e.path.map(|p| (p, e.link))), (State::Failed, Code::Other(NETWORK_LINK), is.clone()), "{what}");
        } else {
            assert_eq!(s.state, State::Done, "{what}: {:?}", s.error);
        }
        let said: Vec<_> = lines.iter().map(|l| (l.kind.as_str(), l.code.as_str(), l.link.clone())).collect();
        assert_eq!(said, [("left-out", NETWORK_LINK, is)], "{what}");
        assert_eq!((s.results, s.counters.skipped, s.counters.errors), (0, 1, 0), "{what}");
    } else {
        let e = s.error.clone().expect(what);
        assert_eq!((s.state, e.code, e.path.map(|p| (p, e.link))), (State::Failed, Code::Other(NETWORK_LINK), is), "{what}");
        assert!(lines.is_empty(), "{what}: {lines:?}");
    }
}

/// Without a pair, with the pair, and with the pair of a link that was made
/// anew with another text since: each kind of job.
#[test]
fn a_job_passes_a_link_only_with_its_pair() {
    let kinds = {
        let t = TempTree::new("allowed-kinds");
        every_job(&t).len()
    };
    for kind in 0..kinds {
        for case in ["no pair", "the pair", "another text", "the pair of another link"] {
            let t = TempTree::new("allowed");
            furnish(&t);
            folder_link(&t, "one", "here/link");
            folder_link(&t, "one", "here/twin");
            let away = match case {
                "no pair" => Allowed::none(),
                "the pair of another link" => pairs(&t, &["here/twin"]),
                _ => pairs(&t, &["here/link"]),
            };
            if case == "another text" {
                unlink(&t, "here/link");
                folder_link(&t, "two", "here/link");
            }
            let _one = mark_away(&t.native("one"));
            let _two = mark_away(&t.native("two"));
            let engine = Engine::new();
            let (what, end, spec) = every_job(&t).swap_remove(kind);
            let what = format!("{what}, {case}");
            let before = [all_of(&t, "one"), all_of(&t, "two"), all_of(&t, "near")];
            let s = end_of(&engine, Spec { options: Options { away, ..spec.options.clone() }, ..spec });
            let after = [all_of(&t, "one"), all_of(&t, "two"), all_of(&t, "near")];
            if case == "the pair" {
                assert_eq!((s.state, s.error, log(&engine, s.id)), (State::Done, None, vec![]), "{what}");
                let changes = ["move", "delete", "rename", "attrs", "mkdir", "copy to", "link in", "checksum to", "pack to", "copy into"];
                assert_eq!(after[0] != before[0], changes.iter().any(|c| what.starts_with(c)), "{what}");
                let writes = ["copy, ", "move, ", "hard link", "pack, ", "unpack", "junction"];
                assert_eq!(!tree(&t, "out").is_empty(), writes.iter().any(|c| what.starts_with(c)), "{what}");
                assert_eq!(after[1], before[1], "{what}");
                continue;
            }
            refused(&engine, &t, &what, end, &s);
            assert_eq!(after, before, "{what}");
            assert_eq!(tree(&t, "out"), Vec::<String>::new(), "{what}");
        }
    }
}

/// A link back to this machine in a folder on a server: each kind of job
/// goes through it only with its pair, in a folder the user named himself
/// (`one`), and in one a link with its pair led to. The jobs open nothing
/// behind it, and the pair of the first link is no leave for the second.
#[test]
fn the_way_back_needs_its_pair() {
    let kinds = {
        let t = TempTree::new("back-kinds");
        every_job(&t).len()
    };
    for kind in 0..kinds {
        for (way, first) in [("one/home", &[][..]), ("here/link/home", &["here/link"][..])] {
            for allowed in [false, true] {
                let t = TempTree::new("back");
                furnish(&t);
                folder_link(&t, "one", "here/link");
                if !t.far_link("one/home", "own") {
                    return;
                }
                let mut away = pairs(&t, first);
                if allowed {
                    away = away.and(&Allowed::new([(t.path("one/home"), held_by(&t, "one/home"))]));
                }
                let _one = mark_away(&t.native("one"));
                let engine = Engine::new();
                let (what, end, spec) = every_job_behind(&t, way).swap_remove(kind);
                let what = format!("{what}, {way}");
                let before = [all_of(&t, "own"), all_of(&t, "near")];
                #[cfg(windows)]
                let opens = crate::sys::windows::OpenWatch::new(&t.native("own"));
                let s = end_of(&engine, Spec { options: Options { away, ..spec.options.clone() }, ..spec });
                #[cfg(windows)]
                assert_eq!(opens.count() > 0, allowed, "{what}: {} opens", opens.count());
                if allowed {
                    assert_eq!((s.state, s.error, log(&engine, s.id)), (State::Done, None, vec![]), "{what}");
                    continue;
                }
                refused_at(&engine, &t, "one/home", &what, end, &s);
                assert_eq!([all_of(&t, "own"), all_of(&t, "near")], before, "{what}");
                assert_eq!(tree(&t, "out"), Vec::<String>::new(), "{what}");
            }
        }
    }
}

/// The same for the links a job meets below its source and follows by
/// itself: right in the source, and in a folder of it. Every one is judged
/// from the folder it is in, however the job came there, and also for a
/// source that is such a link itself.
#[test]
fn a_followed_link_that_leads_back_needs_its_pair() {
    for (way, first) in [("one", &[][..]), ("here/link", &["here/link"][..])] {
        for allowed in [false, true] {
            let t = TempTree::new("back-below");
            furnish(&t);
            t.dir("one/s/sub");
            t.file("one/s/sub/plain", b"i");
            folder_link(&t, "one", "here/link");
            if !t.far_link("one/s/back", "own/d") {
                return;
            }
            if !t.far_link("one/s/sub/back", "own/d") {
                return;
            }
            // (one that stays on the server is free)
            if !t.far_link("one/s/sub/stays", "one/d") {
                return;
            }
            let links = ["one/s/back", "one/s/sub/back"];
            let mut away = pairs(&t, first);
            if allowed {
                away = away.and(&Allowed::new(links.map(|l| (t.path(l), held_by(&t, l)))));
            }
            let _one = mark_away(&t.native("one"));
            let engine = Engine::new();
            let before = all_of(&t, "own");
            #[cfg(windows)]
            let opens = crate::sys::windows::OpenWatch::new(&t.native("own"));
            let source = |rel: &str| vec![loc(&t, &format!("{way}/{rel}"))];
            let o = |change: fn(&mut Options)| {
                let mut o = Options { errors: OnError::Skip, away: away.clone(), ..Options::default() };
                change(&mut o);
                o
            };
            let follow = |o: &mut Options| o.follow_links = true;
            let search = |o: &mut Options| {
                o.follow_links = true;
                o.find.contains = Some(Text::from("i"));
            };
            let touch = |o: &mut Options| {
                o.follow = true;
                o.mtime_ns = Some(1_000_000_000);
            };
            let jobs = [
                ("copy", 2, Spec::new(Kind::Copy, source("s"), Some(loc(&t, "out")), o(follow))),
                ("find", 2, Spec::new(Kind::Find, source("s"), None, o(follow))),
                ("find text", 2, Spec::new(Kind::Find, source("s"), None, o(search))),
                ("checksum", 1, Spec::new(Kind::Checksum, source("s/back"), None, o(|_| ()))),
                ("attrs", 1, Spec::new(Kind::Attrs, source("s/sub/back"), None, o(touch))),
            ];
            for (what, count, spec) in jobs {
                let what = format!("{what}, {way}, {allowed}");
                let s = end_of(&engine, spec);
                assert_eq!((s.state, s.counters.errors), (State::Done, 0), "{what}: {:?}", s.error);
                // (a search notes how far it came)
                let lines = engine.jobs.log(s.id, 0, 9).unwrap().into_iter().filter(|l| l.kind != LogKind::Note);
                let mut said: Vec<_> = lines.map(|l| (l.kind.as_str(), l.code, l.link)).collect();
                said.sort_by_key(|l| l.2.as_ref().map(|l| l.0.as_bytes().len()));
                let own = if what.starts_with("attrs") { &links[1..] } else { &links[..count] };
                let want: Vec<_> = own.iter().map(|l| ("left-out", NETWORK_LINK.to_string(), Some((t.path(l), Some(held_by(&t, l)))))).collect();
                assert_eq!(said, if allowed { vec![] } else { want }, "{what}");
                assert_eq!(s.counters.skipped, if allowed { 0 } else { count as u64 }, "{what}");
            }
            #[cfg(windows)]
            assert_eq!(opens.count() > 0, allowed, "{way}: {} opens", opens.count());
            let copied = tree(&t, "out");
            assert_eq!(copied.iter().any(|n| n == "s/back/g"), allowed, "{way} {copied:?}");
            assert_eq!(copied.iter().any(|n| n == "s/sub/back/g"), allowed, "{way} {copied:?}");
            assert!(copied.iter().any(|n| n == "s/sub/stays/g"), "{way} {copied:?}");
            assert_eq!(all_of(&t, "own") != before, allowed, "{way}: the times");
        }
    }
}

/// Windows: a link that names a place of this machine by its device, and
/// behind it a link that names one by its letter. The second leads back, so
/// it needs its own pair, for a call that is given the path and for a job
/// that holds the folder (whose path is, for the system, one with a letter),
/// and both name the same link.
#[cfg(windows)]
#[test]
fn behind_a_device_a_call_and_a_job_judge_alike() {
    use crate::sys::windows::{create_raw_junction, OpenWatch};
    let t = TempTree::new("allowed-device");
    furnish(&t);
    t.dir("dev/s");
    if !t.far_link("dev/s/home", "own/d") {
        return;
    }
    let by_device = format!("\\??\\GLOBALROOT\\??\\{}", t.path("dev").to_string_lossy());
    create_raw_junction(&by_device, &t.native("here/d1")).unwrap();
    let engine = Engine::new();
    let yes = pairs(&t, &["here/d1"]);
    let opens = OpenWatch::new(&t.native("own"));
    let e = engine.stat(&loc(&t, "here/d1/s/home/g"), false, &yes).unwrap_err();
    assert_eq!((e.code, e.link.is_some()), (Code::Other(NETWORK_LINK), true));
    let link = (e.path.clone().unwrap(), e.link.clone());
    let run = |kind: Kind, source: &str, follow: bool, away: &Allowed| {
        let to = (kind == Kind::Copy).then(|| loc(&t, "out"));
        let o = Options { follow_links: follow, away: away.clone(), exists: Exists::Overwrite, ..Options::default() };
        let s = done(&engine, Spec::new(kind, vec![loc(&t, source)], to, o));
        (s.id, engine.jobs.log(s.id, 0, 9).unwrap().into_iter().map(|l| (l.code, l.link)).collect::<Vec<_>>())
    };
    for (kind, source, follow) in [(Kind::Copy, "here/d1/s", true), (Kind::Find, "here/d1/s", true), (Kind::Find, "here/d1", true), (Kind::Copy, "here/d1/s/home/g", false)] {
        assert_eq!(run(kind, source, follow, &yes).1, [(NETWORK_LINK.to_string(), Some(link.clone()))], "{kind:?} {source}");
    }
    assert_eq!((opens.count(), tree(&t, "out")), (0, vec!["s/".to_string(), "s/home".into()]));
    // with the pair the error gave, both go there
    let both = yes.and(&Allowed::new([(link.0.clone(), link.1.clone().unwrap())]));
    assert!(engine.stat(&loc(&t, "here/d1/s/home/g"), false, &both).is_ok());
    let (id, lines) = run(Kind::Find, "here/d1/s", true, &both);
    assert_eq!((lines, engine.jobs.get(id).unwrap().found), (vec![], 2));
    assert!(opens.count() > 0);
}

/// What the user said yes to with one row of a panel counts on the way to
/// that source, and not for the others: neither for a source nor for the
/// destination nor for another row, whatever the kind of the job.
#[test]
fn the_pairs_of_a_row_are_for_that_row() {
    let tmp = |rel: &str| Location::parse(&Text::from(format!("tmp:{rel}"))).unwrap();
    for (kind, inside) in [(Kind::Size, false), (Kind::Checksum, false), (Kind::Copy, false), (Kind::Move, false), (Kind::Delete, false), (Kind::Attrs, false)]
        .into_iter()
        .chain([(Kind::Rename, false), (Kind::Link, false), (Kind::Pack, false), (Kind::Copy, true), (Kind::Delete, true), (Kind::Rename, true)])
    {
        let t = TempTree::new("allowed-row");
        furnish(&t);
        folder_link(&t, "one", "here/link");
        t.file("one/f2", b"another");
        let member = |rel: &str| Location::nested("zip", &loc(&t, "here/link/a.zip"), &Text::from(rel));
        let (a, b) = if inside { (member("f"), member("d/g")) } else { (loc(&t, "here/link/f"), loc(&t, "here/link/f2")) };
        let engine = Engine::new();
        engine.temp.add(0, &[a], None).unwrap();
        engine.temp.confirm(0, &[Text::from("f")], &pairs(&t, &["here/link"])).unwrap();
        // the same way, without a yes: as a source by its path, and as a row
        engine.temp.add(1, std::slice::from_ref(&b), None).unwrap();
        let _one = mark_away(&t.native("one"));
        for (round, other) in [b.clone(), tmp(&format!("1/{}", b.name().to_string_lossy()))].into_iter().enumerate() {
            let names = (0..2).map(|i| Text::from(format!("new{round}{i}"))).collect();
            let o = Options {
                trash: false,
                link: LinkKind::Hard,
                mtime_ns: (kind == Kind::Attrs).then_some(1_000_000_000),
                new_names: if kind == Kind::Rename { names } else { Vec::new() },
                exists: Exists::Overwrite,
                errors: OnError::Skip,
                ..Options::default()
            };
            let to = match kind {
                Kind::Copy | Kind::Move | Kind::Link => Some(loc(&t, &format!("out/{round}"))),
                Kind::Pack => Some(loc(&t, &format!("out/{round}/new.zip"))),
                _ => None,
            };
            t.dir(&format!("out/{round}"));
            let what = format!("{kind:?} {inside} {round}");
            // the row first, so that everything of its way is open already;
            // and once behind the other
            let row = engine.temp.rows(0).unwrap().first().map(|r| r.name.clone());
            let Some(row) = row else { break };
            let mut both = vec![tmp(&format!("0/{}", row.to_string_lossy())), other];
            if kind == Kind::Size {
                both.reverse();
            }
            let s = end_of(&engine, Spec::new(kind, both, to, o));
            assert_eq!((s.state, log(&engine, s.id)), (State::Done, vec![NETWORK_LINK.to_string()]), "{what}: {:?}", s.error);
            assert_eq!((s.counters.skipped, s.counters.errors), (1, 0), "{what}");
            let line = engine.jobs.log(s.id, 0, 9).unwrap().remove(0);
            assert_eq!((line.path, line.link.map(|l| l.0), line.reason), (b.to_text(), Some(t.path("here/link")), Some("server")), "{what}");
        }
    }
    // a destination, and the source of a job whose destination has the yes
    let t = TempTree::new("allowed-row-to");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    let yes = pairs(&t, &["here/link"]);
    let engine = Engine::new();
    engine.temp.add(0, &[loc(&t, "here/link/f"), loc(&t, "here/link/d")], None).unwrap();
    let _one = mark_away(&t.native("one"));
    // (a pack takes no place of a panel to write to)
    for kind in [Kind::Copy, Kind::Move, Kind::Link, Kind::Checksum] {
        let o = Options { link: LinkKind::Hard, errors: OnError::Skip, ..Options::default() };
        let to = |at: Location| if kind == Kind::Checksum { at.join(&Text::from("sums")).unwrap() } else { at };
        engine.temp.confirm(0, &[Text::from("f"), Text::from("d")], &Allowed::none()).unwrap();
        engine.temp.confirm(0, &[Text::from("f")], &yes).unwrap();
        let s = end_of(&engine, Spec::new(kind, vec![tmp("0/f")], Some(to(loc(&t, "here/link/d"))), o.clone()));
        assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Other(NETWORK_LINK))), "{kind:?}");
        engine.temp.confirm(0, &[Text::from("f")], &Allowed::none()).unwrap();
        engine.temp.confirm(0, &[Text::from("d")], &yes).unwrap();
        let s = end_of(&engine, Spec::new(kind, vec![tmp("0/f")], Some(to(tmp("0/d"))), o));
        // (nothing was summed, so no file of sums is there)
        let said = if kind == Kind::Checksum { vec![NETWORK_LINK, NOTHING_SUMMED] } else { vec![NETWORK_LINK] };
        assert_eq!(log(&engine, s.id), said, "{kind:?}");
        assert_eq!(all_of(&t, "one/d").len(), 1, "{kind:?}");
    }
    // the option of the job is for every way
    let o = Options { away: yes, exists: Exists::Overwrite, ..Options::default() };
    engine.temp.confirm(0, &[Text::from("f")], &Allowed::none()).unwrap();
    let s = done(&engine, Spec::new(Kind::Copy, vec![tmp("0/f"), loc(&t, "here/link/d")], Some(loc(&t, "out")), o));
    assert_eq!(log(&engine, s.id), Vec::<String>::new());
}

/// A pack that got something, and one with a name that is taken.
#[test]
fn an_archive_with_nothing_in_it_is_not_written() {
    let t = TempTree::new("allowed-pack");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let pack = |sources: &[&str]| {
        let o = Options { exists: Exists::Overwrite, ..Options::default() };
        let s = end_of(&engine, spec(Kind::Pack, &t, sources, Some("out/new.zip"), o));
        (s.state, s.error.map(|e| (e.path, e.link)), s.counters.skipped, log(&engine, s.id))
    };
    let link = Some((Some(t.path("here/link")), Some(held_by(&t, "here/link"))));
    let left = |n: usize| vec![NETWORK_LINK.to_string(); n];
    assert_eq!(pack(&["here/link/f", "here/link/d"]), (State::Failed, link.clone(), 2, left(2)));
    assert_eq!(tree(&t, "out"), Vec::<String>::new());
    // one of three is here
    assert_eq!(pack(&["here/link/f", "near/f", "here/link/d"]), (State::Done, None, 2, left(2)));
    let first = t.read("out/new.zip");
    assert_eq!(tree(&t, "out"), ["new.zip"]);
    // the archive that has the name stays
    assert_eq!(pack(&["here/link/f"]), (State::Failed, link, 1, left(1)));
    assert_eq!((t.read("out/new.zip") == first, tree(&t, "out")), (true, vec!["new.zip".to_string()]));
}

/// A name in a file of checksums that goes through a link: one that leads
/// away is said with its text, and with its pair the file behind it is read;
/// one that stays is an error, as before.
#[test]
fn a_checksum_file_names_what_is_behind_a_link() {
    let t = TempTree::new("allowed-sums");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    folder_link(&t, "near", "here/local");
    if !t.far_link("one/home", "own") {
        return;
    }
    let mut sums = String::new();
    for name in ["link/f", "link/d/g", "link/home/f", "local/f"] {
        let file = t.read(&format!("here/{name}"));
        sums += &format!("{}  {name}\n", crc(&file));
    }
    t.file("here/sums", sums.as_bytes());
    let home = (t.path("one/home"), held_by(&t, "one/home"));
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let local = ("not-a-directory".to_string(), None);
    let verify = |away: Allowed| {
        let s = end_of(&engine, spec(Kind::Verify, &t, &["here/sums"], None, Options { away, ..Options::default() }));
        assert_eq!(s.state, State::Done);
        let said: Vec<_> = engine.jobs.log(s.id, 0, 9).unwrap().into_iter().map(|l| (l.code, l.link)).collect();
        assert_eq!((s.counters.files_done + s.counters.errors, s.counters.errors), (4, said.len() as u64));
        said
    };
    let first = (NETWORK_LINK.to_string(), Some((t.path("here/link"), Some(held_by(&t, "here/link")))));
    let second = (NETWORK_LINK.to_string(), Some((home.0.clone(), Some(home.1.clone()))));
    assert_eq!(verify(Allowed::none()), [first.clone(), first.clone(), first, local.clone()]);
    let one = pairs(&t, &["here/link"]);
    assert_eq!(verify(one.clone()), [second, local.clone()]);
    assert_eq!(verify(one.and(&Allowed::new([home]))), [local]);
}

/// The CRC-32 of `data` as a file of checksums has it.
fn crc(data: &[u8]) -> String {
    let mut all = u32::MAX;
    for byte in data {
        all ^= u32::from(*byte);
        for _ in 0..8 {
            all = (all >> 1) ^ (0xEDB8_8320 & (all & 1).wrapping_neg());
        }
    }
    format!("{:08x}", !all)
}

/// A folder is to be made that has the name of a link: the link is there,
/// and where it leads is asked only with its pair.
#[cfg(unix)]
#[test]
fn a_folder_with_the_name_of_a_link() {
    let t = TempTree::new("allowed-mkdir");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let make = |away: Allowed| {
        let o = Options { away, errors: OnError::Skip, ..Options::default() };
        log(&engine, end_of(&engine, spec(Kind::Mkdir, &t, &["here/link"], None, o)).id)
    };
    assert_eq!(make(Allowed::none()), [NETWORK_LINK]);
    assert_eq!(make(pairs(&t, &["here/link"])), ["exists"]);
}

/// What a delete, one to the trash and a move do with a source that a mount
/// of another machine is in: nothing at all, unless the option `mounts` is
/// there. By the true path of the source, however it is spelled.
#[cfg(unix)]
#[test]
fn a_mount_in_what_goes_away() {
    use crate::ops::MOUNT_INSIDE;
    use crate::roots::lines::mounted;
    use crate::sys::unix::faults;
    let furnish = || {
        let t = TempTree::new("mount-inside");
        for rel in ["d/s/deep/away", "d/s2", "d/s2-far", "d/plain", "d/local/disk", "here", "out", "home"] {
            t.dir(rel);
        }
        for rel in ["d/s/f", "d/s/deep/away/f", "d/s2/f", "d/plain/f", "d/local/disk/f", "d/file"] {
            t.file(rel, b"x");
        }
        folder_link(&t, "d", "here/link");
        folder_link(&t, "d/s", "d/to-s");
        t
    };
    for (kind, trash) in [(Kind::Delete, false), (Kind::Delete, true), (Kind::Move, false)] {
        let run = |t: &TempTree, sources: &[&str], change: &dyn Fn(&mut Options)| {
            let _home = HomeTrash::at(t, "home/Trash");
            let mut o = Options { trash, errors: OnError::Skip, ..Options::default() };
            change(&mut o);
            let to = (kind == Kind::Move).then(|| loc(t, "out"));
            let engine = Engine::new();
            let entered = Arc::new(AtomicUsize::new(0));
            let (seen, mark) = (entered.clone(), t.native("d/s"));
            let job = Spec::new(kind, sources.iter().map(|rel| loc(t, rel)).collect(), to, o);
            let job = seamed(job, move |_, _, path| {
                if path.to_os().is_ok_and(|p| !std::path::Path::new(&p).is_symlink() && fs::canonicalize(p).is_ok_and(|p| p.starts_with(&mark))) {
                    seen.fetch_add(1, Ordering::SeqCst);
                }
            });
            let s = end_of(&engine, job);
            let log = engine.jobs.log(s.id, 0, 99).unwrap();
            (s, log, entered.load(Ordering::SeqCst))
        };
        let what = format!("{kind:?} {trash}");
        // refused, and the sources beside it are done
        for source in ["d/s", "here/link/s"] {
            let t = furnish();
            // (one is beside `d/s2`, with a name that begins alike)
            let _away = (mark_away(&t.native("d/s/deep/away")), mark_away(&t.native("d/s2-far")));
            let _disk = mounted(&t.native("d/local/disk"), "ext4");
            let before = all_of(&t, "d/s");
            let (s, log, entered) = run(&t, &[source, "d/s2", "d/local", "d/file", "d/to-s"], &|_| {});
            assert_eq!((s.state, s.counters.errors, s.counters.skipped, entered), (State::Done, 1, 0, 0), "{what} {source}");
            assert_eq!((all_of(&t, "d/s"), tree(&t, "d")), (before, tree(&t, "d").into_iter().filter(|n| n.starts_with("s/") || n.starts_with("s2-far/") || n.starts_with("plain/")).collect()), "{what} {source}");
            let line = &log[0];
            assert_eq!((log.len(), line.kind.as_str(), line.code.as_str(), &line.path, line.reason), (1, "error", MOUNT_INSIDE, &t.path(source), None), "{what}");
            let named = t.native("d/s/deep/away");
            assert_eq!(line.detail.as_deref(), Some(&*format!("1 mounts of another machine in the folder\n{}", named.display())));
            // (nothing of it is in the totals)
            if kind == Kind::Delete && !trash {
                assert_eq!(s.counters.files_total, Some(4), "{what}");
            }
        }
        // the option; and a source that is the mount, or in it
        for (source, mounts) in [("d/s", true), ("d/s/deep/away", false), ("d/s/deep/away/f", false)] {
            let t = furnish();
            let _away = mark_away(&t.native("d/s/deep/away"));
            let (s, log, entered) = run(&t, &[source], &|o| o.mounts = mounts);
            assert_eq!((s.state, s.counters.errors, log.len()), (State::Done, 0, 0), "{what} {source}");
            assert!(!t.native(source).exists(), "{what} {source}");
            assert!(trash || kind == Kind::Move || entered > 0, "{what}: the count does not count");
        }
        // the job that is to end at an error
        let t = furnish();
        let _away = mark_away(&t.native("d/s/deep/away"));
        let (s, _, _) = run(&t, &["d/s", "d/s2"], &|o| o.errors = OnError::Cancel);
        let e = s.error.expect("an error");
        assert_eq!((s.state, e.code.as_str(), e.path), (State::Failed, MOUNT_INSIDE, Some(t.path("d/s"))), "{what}");
        assert!(t.native("d/s2/f").exists() && t.native("d/s/f").exists(), "{what}");
        // a folder that cannot be opened (a rename would take it all the same)
        if crate::sys::unix::euid() != 0 {
            use std::os::unix::fs::PermissionsExt;
            let give = |mode| fs::set_permissions(t.native("d/s"), fs::Permissions::from_mode(mode)).unwrap();
            give(0);
            let (_, log, _) = run(&t, &["here/link/s"], &|_| {});
            give(0o700);
            assert_eq!(log.iter().map(|l| (l.code.as_str(), l.reason)).collect::<Vec<_>>(), [(MOUNT_INSIDE, None)], "{what}");
            assert!(t.native("d/s/f").exists(), "{what}");
        }
        // a path the system does not tell
        let _fault = faults::nameless(&t.native("d/plain"));
        let (_, log, _) = run(&t, &["d/plain"], &|_| {});
        assert_eq!(log.iter().map(|l| (l.code.as_str(), l.reason)).collect::<Vec<_>>(), [(MOUNT_INSIDE, Some("unknown"))], "{what}");
        assert!(t.native("d/plain/f").exists(), "{what}");
        run(&t, &["d/plain"], &|o| o.mounts = true);
        assert!(!t.native("d/plain").exists(), "{what}");
    }
}

/// The paths of the mounts in the log line: so many and no more, in order,
/// each on a line of its own.
#[cfg(unix)]
#[test]
fn the_mounts_in_a_folder_are_named() {
    use crate::ops::{MOUNTS_NAMED, MOUNT_INSIDE};
    let t = TempTree::new("mounts-named");
    let names = ["b", "a\nb", "c c", "d", "e", "f", "g", "h", "i", "j"];
    let _lines: Vec<_> = names
        .iter()
        .map(|name| {
            fs::create_dir_all(t.native("d").join(name)).unwrap();
            mark_away(&t.native("d").join(name))
        })
        .collect();
    let engine = Engine::new();
    let s = end_of(&engine, Spec::new(Kind::Delete, vec![loc(&t, "d")], None, Options { trash: false, ..Options::default() }));
    assert_eq!((s.state, s.counters.errors), (State::Done, 1));
    let line = engine.jobs.log(s.id, 0, 9).unwrap().remove(0);
    let detail = line.detail.unwrap();
    let mut lines = detail.lines();
    assert_eq!((line.code.as_str(), lines.next()), (MOUNT_INSIDE, Some("10 mounts of another machine in the folder")));
    let here = t.native("d").display().to_string();
    let named: Vec<&str> = lines.map(|l| l.strip_prefix(&here).unwrap()).collect();
    assert_eq!((named.len(), &named[..3]), (MOUNTS_NAMED, &["/a?b", "/b", "/c c"][..]));
}

/// Windows: a volume that is mounted at a folder is a link there (its text
/// has the name of the volume), and no question comes up: a delete takes the
/// link away, a move takes it along, and the volume stays as it was.
#[cfg(windows)]
#[test]
fn a_volume_that_is_mounted_in_what_goes_away() {
    use crate::sys::windows::{create_raw_junction, volume_name};
    for kind in [Kind::Delete, Kind::Move] {
        let t = TempTree::new("volume-inside");
        for rel in ["d/s", "volume", "out"] {
            t.dir(rel);
        }
        t.file("volume/f", b"there");
        t.file("d/s/g", b"here");
        let whole = t.path("volume").to_string_lossy().to_string();
        let volume = volume_name(&whole[..3]).expect("a volume");
        // (`\\?\` is `\??\` in the text of a link)
        create_raw_junction(&format!("\\??\\{}{}", &volume[4..], &whole[3..]), &t.native("d/s/mounted")).unwrap();
        assert_eq!(fs::read(t.native("d/s/mounted/f")).unwrap(), b"there");
        let to = (kind == Kind::Move).then(|| loc(&t, "out"));
        let engine = Engine::new();
        let s = end_of(&engine, Spec::new(kind, vec![loc(&t, "d/s")], to, Options { trash: false, ..Options::default() }));
        assert_eq!((s.state, s.counters.errors, s.log_lines), (State::Done, 0, 0), "{kind:?}");
        assert!(!t.native("d/s").exists(), "{kind:?}");
        assert_eq!(tree(&t, "volume"), ["f"], "{kind:?}");
        if kind == Kind::Move {
            assert!(fs::symlink_metadata(t.native("out/s/mounted")).unwrap().file_type().is_symlink());
            assert_eq!(fs::read(t.native("out/s/mounted/f")).unwrap(), b"there");
            fs::remove_dir(t.native("out/s/mounted")).unwrap();
        }
    }
}

/// Runs a job that asks nothing to its end.
fn end_of(engine: &Engine, spec: Spec) -> Summary {
    let id = engine.jobs.submit(spec).expect("submit");
    end(engine, id)
}

/// Windows, with the system's own count: the link leads to a pipe now. No
/// job opens it.
#[cfg(windows)]
#[test]
fn no_job_opens_what_a_link_was_made_to_lead_to() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("allowed-pipe");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    let yes = pairs(&t, &["here/link"]);
    unlink(&t, "here/link");
    create_raw_junction(&trap.native(), &t.native("here/link")).unwrap();
    let engine = Engine::new();
    for away in [Allowed::none(), yes] {
        for (what, at, spec) in every_job(&t) {
            let s = end_of(&engine, Spec { options: Options { away: away.clone(), ..spec.options.clone() }, ..spec });
            refused(&engine, &t, what, at, &s);
            assert_eq!(trap.tries(), 0, "{what}: the pipe was opened");
        }
    }
    // the count works: with the pair of what is there now
    let away = pairs(&t, &["here/link"]);
    let sum = Options { away, errors: OnError::Skip, ..Options::default() };
    end_of(&engine, spec(Kind::Checksum, &t, &["here/link"], None, sum));
    assert!(trap.tries() > 0, "the pipe does not count: the test proves nothing");
}

/// Two sources behind links and one here: one line for each that is left
/// out, and the job does the rest.
#[test]
fn one_line_for_each_source() {
    let t = TempTree::new("allowed-lines");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    folder_link(&t, "two", "here/other");
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let sources = ["here/link/f", "here/link/d/g", "near/d", "here/other/a.zip", "here/link/d"];
    let mut o = Options { away: pairs(&t, &["here/other"]), exists: Exists::Rename, ..Options::default() };
    let s = done(&engine, spec(Kind::Copy, &t, &sources, Some("out"), o.clone()));
    let lines = engine.jobs.log(s.id, 0, 99).unwrap();
    let paths: Vec<_> = lines.iter().map(|l| (l.path.clone(), l.link.clone().map(|l| l.0))).collect();
    let link = Some(t.path("here/link"));
    assert_eq!(paths, ["here/link/f", "here/link/d/g", "here/link/d"].map(|p| (t.path(p), link.clone())));
    assert_eq!(tree(&t, "out"), ["a.zip", "d/", "d/g"]);
    // a rename: the same, the others get their names
    o.new_names = ["1", "2", "3", "4", "5"].map(Text::from).to_vec();
    let s = done(&engine, spec(Kind::Rename, &t, &sources, None, o));
    assert_eq!((log(&engine, s.id), s.results), (vec![NETWORK_LINK.to_string(); 3], 2));
    assert!(t.native("near/3").exists() && t.native("two/4").exists() && t.native("one/f").exists());
}

/// Below the place a job arrived at a link is not followed; with
/// `follow_links` one that leads away is only with its pair, and is copied
/// as a link without it. The allowed link the job came through is no leave
/// for that.
#[test]
fn a_link_below_an_allowed_link() {
    let t = TempTree::new("allowed-below");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    if !t.far_link("one/d/further", "two/d") {
        return;
    }
    let _one = mark_away(&t.native("one"));
    let _two = mark_away(&t.native("two"));
    let engine = Engine::new();
    let run = |links: &[&str], follow: bool| {
        let o = Options { away: pairs(&t, links), follow_links: follow, ..Options::default() };
        let s = done(&engine, spec(Kind::Copy, &t, &["here/link/d"], Some("out"), o));
        assert_eq!(s.counters.skipped, s.log_lines, "every line is counted");
        let made = (tree(&t, "out"), engine.jobs.log(s.id, 0, 9).unwrap().into_iter().map(|l| (l.kind.as_str(), l.link.map(|l| l.0))).collect::<Vec<_>>());
        fs::remove_dir_all(t.native("out")).unwrap();
        t.dir("out");
        made
    };
    let (names, lines) = run(&["here/link"], false);
    assert_eq!((names.len(), lines), (3, vec![]));
    let (names, lines) = run(&["here/link"], true);
    assert_eq!((names.len(), lines), (3, vec![("left-out", Some(t.path("one/d/further")))]));
    let (names, lines) = run(&["here/link", "one/d/further"], true);
    assert_eq!((names, lines), (vec!["d/".to_string(), "d/further/".into(), "d/further/g".into(), "d/g".into()], vec![]));
}

/// What an archive behind an allowed link unpacks to is looked at before
/// anything is written, as for any archive.
#[test]
fn the_bound_of_an_archive_behind_an_allowed_link() {
    let t = TempTree::new("allowed-bound");
    furnish(&t);
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let member = Location::nested("zip", &loc(&t, "here/link/a.zip"), &Text::from("f"));
    let o = Options { away: pairs(&t, &["here/link"]), max_unpacked: 3, exists: Exists::Skip, ..Options::default() };
    // the name is there: a job that had not looked would leave the member
    // out and never come to the bound
    t.file("out/f", b"here");
    let s = end_of(&engine, Spec::new(Kind::Copy, vec![member], Some(loc(&t, "out")), o));
    assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::Limit)));
}

/// The trash of a place on another machine is not asked: the entry is left
/// where it is, and the job says `unsupported`.
#[cfg(windows)]
#[test]
fn nothing_away_goes_to_the_trash() {
    let t = TempTree::new("allowed-trash");
    furnish(&t);
    let _bin = BinGuard::new(&t);
    folder_link(&t, "one", "here/link");
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let o = Options { away: pairs(&t, &["here/link"]), errors: OnError::Skip, no_trash: NoTrash::Delete, ..Options::default() };
    let s = done(&engine, spec(Kind::Delete, &t, &["here/link/f"], None, o));
    assert_eq!((log(&engine, s.id), s.counters.errors), (vec!["unsupported".to_string()], 1));
    assert!(t.native("one/f").exists());
}

/// The option as a caller gives it: None, or a list of pairs of texts.
#[test]
fn the_option_away() {
    let pair = |a: &str, b: &str| Value::List(vec![word(a), word(b)]);
    let parse = |v: Value| Options::parse(&[("away".to_string(), v)]).map(|o| o.away).map_err(|e| e.code);
    let link = if cfg!(windows) { "C:\\d\\l" } else { "/d/l" };
    let yes = parse(Value::List(vec![pair(link, "T1"), pair("other", "T2")])).unwrap();
    assert!(yes.lets(&Text::from(link), &Text::from("T1")) && !yes.lets(&Text::from(link), &Text::from("T2")));
    assert_eq!((parse(Value::None), parse(Value::List(vec![]))), (Ok(Allowed::none()), Ok(Allowed::none())));
    for bad in [
        Value::Bool(true),
        Value::Bool(false),
        Value::Int(1),
        word("text"),
        Value::List(vec![word("a"), word("b")]),
        Value::List(vec![Value::List(vec![word("a")])]),
        Value::List(vec![Value::List(vec![word("a"), word("b"), word("c")])]),
        Value::List(vec![Value::List(vec![word("a"), Value::None])]),
    ] {
        assert_eq!(parse(bad.clone()), Err(Code::InvalidArgument), "{bad:?}");
    }
}

/// Windows: a junction in a folder of another machine, which a job meets when
/// it follows links: it is left out of a search, and copied as what it is, each
/// with a line that says why, with its pair as without. A job whose source is
/// behind one leaves the source out.
#[cfg(windows)]
#[test]
fn a_job_does_not_follow_a_junction_of_another_machine() {
    let t = TempTree::new("allowed-junction");
    furnish(&t);
    t.junction("one/d/home", "own/d");
    let yes = pairs(&t, &["one/d/home"]);
    let _one = mark_away(&t.native("one"));
    let engine = Engine::new();
    let opens = crate::sys::windows::OpenWatch::new(&t.native("own"));
    for away in [Allowed::none(), yes] {
        let run = |kind: Kind, source: &str, follow: bool| {
            let to = (kind == Kind::Copy).then(|| loc(&t, "out"));
            let o = Options { follow_links: follow, away: away.clone(), exists: Exists::Overwrite, errors: OnError::Skip, ..Options::default() };
            let s = done(&engine, Spec::new(kind, vec![loc(&t, source)], to, o));
            let lines = engine.jobs.log(s.id, 0, 9).unwrap();
            (lines.into_iter().map(|l| (l.kind.as_str(), l.code, l.reason)).collect::<Vec<_>>(), s.counters.errors)
        };
        let left = (vec![("left-out", "unsupported".to_string(), Some("junction"))], 0);
        assert_eq!(run(Kind::Find, "one/d", true), left);
        assert_eq!(run(Kind::Copy, "one/d", true), left);
        assert_eq!(tree(&t, "out"), ["d/", "d/g", "d/home"]);
        for kind in [Kind::Copy, Kind::Checksum, Kind::Find, Kind::Size] {
            assert_eq!(run(kind, "one/d/home/g", false), left, "{kind:?}");
        }
    }
    assert_eq!(opens.count(), 0);
}

/// Unix: a mount of another machine below the source of a job. The user named
/// the tree, so the job goes into it, unless a link led to the tree: then the
/// mount is behind that link, and is left out without its pair, with a line
/// that names the link, as a path through the link is refused. (A move on one
/// disk is one rename of the tree: the mount goes with it, and nothing in it
/// is asked for.)
#[cfg(unix)]
#[test]
fn a_mount_below_the_source_of_a_job() {
    let kinds = [Kind::Copy, Kind::Move, Kind::Delete, Kind::Size, Kind::Checksum, Kind::Attrs, Kind::Pack, Kind::Parts];
    for kind in kinds {
        for (source, allowed) in [("d/s", false), ("here/link/s", false), ("here/link/s", true)] {
            let t = TempTree::new("allowed-mount");
            for rel in ["d/s/away", "d/s/plain", "here", "out"] {
                t.dir(rel);
            }
            t.file("d/s/away/f", b"far");
            t.file("d/s/plain/f", b"near");
            folder_link(&t, "d", "here/link");
            let _away = mark_away(&t.native("d/s/away"));
            let before = all_of(&t, "d/s/away");
            let what = format!("{kind:?} {source} {allowed}");
            let mut o = Options { trash: false, errors: OnError::Skip, mounts: true, ..Options::default() };
            if allowed {
                o.away = pairs(&t, &["here/link"]);
            }
            if kind == Kind::Attrs {
                (o.recursive, o.mtime_ns) = (Some(true),Some(1_000_000_000));
            }
            let to = match kind {
                Kind::Copy | Kind::Move => Some(loc(&t, "out")),
                Kind::Pack => Some(loc(&t, "out/new.zip")),
                _ => None,
            };
            let engine = Engine::new();
            let entered = Arc::new(AtomicUsize::new(0));
            let (seen, mark) = (entered.clone(), t.native("d/s/away"));
            let job = seamed(Spec::new(kind, vec![loc(&t, source)], to, o), move |_, point, path| {
                let real = path.to_os().map(fs::canonicalize);
                if matches!(point, "file" | "chunk" | "open" | "delete") && matches!(real, Ok(Ok(p)) if p.starts_with(&mark) && p != mark) {
                    seen.fetch_add(1, Ordering::SeqCst);
                }
            });
            let s = end_of(&engine, job);
            assert_eq!(s.state, State::Done, "{what}: {:?}", s.error);
            let lines: Vec<_> = engine.jobs.log(s.id, 0, 9).unwrap().into_iter().map(|l| (l.kind.as_str(), l.code, l.link.map(|l| l.0), l.reason)).collect();
            let entered = entered.load(Ordering::SeqCst);
            if source == "d/s" || allowed || kind == Kind::Move {
                assert_eq!(lines, [], "{what}");
                assert!(kind != Kind::Copy || entered > 0, "{what}: the count does not count");
                assert!(kind != Kind::Move || (entered, t.read("out/s/away/f")) == (0, b"far".to_vec()), "{what}");
                continue;
            }
            assert_eq!(lines, [("left-out", NETWORK_LINK.to_string(), Some(t.path("here/link")), Some("server"))], "{what}");
            assert_eq!((all_of(&t, "d/s/away"), entered), (before, 0), "{what}");
            assert!(!tree(&t, "out").iter().any(|n| n.contains("away/f")), "{what}");
        }
    }
}

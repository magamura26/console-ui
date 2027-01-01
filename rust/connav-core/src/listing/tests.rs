//! Tests of the listing: on folders of the local provider, and on a made-up
//! provider that hands out its entries when the test says so.

use std::sync::atomic::{AtomicBool, AtomicUsize};
use std::thread::sleep;

use super::*;
use crate::engine::Engine;
use crate::local::LocalProvider;
use crate::provider::{Attrs, Reader, Stat, LINK};
use crate::testutil::{idle, settle, TempTree};

fn options() -> ListingOptions {
    ListingOptions { check_every: None, ..ListingOptions::default() }
}

fn open(engine: &Engine, t: &TempTree) -> Listing {
    let l = engine.listing(&t.location(), options()).unwrap();
    settle(&l);
    l
}

fn names(l: &Listing) -> Vec<String> {
    (0..l.count()).map(|i| l.row(i).unwrap().name.to_string_lossy()).collect()
}

fn order(key: SortKey, descending: bool, dirs_first: bool) -> Order {
    Order { key, descending, dirs_first }
}

const KEYS: [SortKey; 7] =
    [SortKey::Name, SortKey::Ext, SortKey::Mtime, SortKey::Size, SortKey::Unsorted, SortKey::Ctime, SortKey::Atime];

/// The order the module text describes, written the plain way.
fn reference(entries: &[Entry], order: Order) -> Vec<String> {
    struct R {
        name: Text,
        low: Text,
        ext: Vec<u8>,
        dir: bool,
        size: Option<u64>,
        m: Option<f64>,
        c: Option<f64>,
        a: Option<f64>,
    }
    let rows: Vec<R> = entries
        .iter()
        .map(|e| {
            let low = e.name.lower();
            // `name[dot + 1:].lower()`: cut out of the name, lowered then
            let nb = e.name.as_bytes();
            let ext = match nb.iter().rposition(|&c| c == b'.') {
                Some(dot) if dot > 0 => Text::from_bytes(&nb[dot + 1..]).lower().as_bytes().to_vec(),
                _ => Vec::new(),
            };
            let s = e.stat.clone().unwrap_or_default();
            let dir = e.flags & DIR != 0;
            let secs = |ns: Option<i128>| ns.map(|n| n as f64 / 1e9);
            R {
                name: e.name.clone(),
                low,
                ext,
                dir,
                size: if dir { None } else { s.size },
                m: secs(s.mtime_ns),
                c: secs(s.ctime_ns),
                a: secs(s.atime_ns),
            }
        })
        .collect();
    let cmp = |x: &R, y: &R| {
        let by_name = || x.low.cmp(&y.low).then_with(|| x.name.cmp(&y.name));
        match order.key {
            SortKey::Name => by_name(),
            SortKey::Ext => x.ext.cmp(&y.ext).then_with(by_name),
            SortKey::Size => x.size.cmp(&y.size).then_with(by_name),
            SortKey::Mtime => x.m.partial_cmp(&y.m).unwrap().then_with(by_name),
            SortKey::Ctime => x.c.partial_cmp(&y.c).unwrap().then_with(by_name),
            SortKey::Atime => x.a.partial_cmp(&y.a).unwrap().then_with(by_name),
            SortKey::Unsorted => std::cmp::Ordering::Equal,
        }
    };
    let mut groups: Vec<Vec<R>> = if order.dirs_first {
        let (dirs, rest): (Vec<R>, Vec<R>) = rows.into_iter().partition(|r| r.dir);
        vec![dirs, rest]
    } else {
        vec![rows]
    };
    let mut out = Vec::new();
    for group in &mut groups {
        if order.key != SortKey::Unsorted {
            group.sort_by(cmp);
        }
        if order.descending {
            group.reverse();
        }
        out.extend(group.iter().map(|r| r.name.to_string_lossy()));
    }
    out
}

fn provider_entries(path: &Text) -> Vec<Entry> {
    let mut out = Vec::new();
    LocalProvider::new()
        .list(path, &Control::new(), &mut |e| {
            out.push(e);
            Ok(())
        })
        .unwrap();
    out
}

/// A folder with what makes an order interesting.
fn interesting_tree(tag: &str) -> TempTree {
    let t = TempTree::new(tag);
    let p = LocalProvider::new();
    let files: &[(&str, usize, i64)] = &[
        ("b.TXT", 30, 1_600_000_300),
        ("a.txt", 10, 1_600_000_100),
        ("B2.txt", 10, 1_600_000_100),
        ("noext", 0, 1_600_000_200),
        ("x.tar.gz", 500, 1_500_000_000),
        ("X.TAR.GZ2", 500, 1_500_000_000),
        (".profile", 7, 1_700_000_000),
        ("\u{dc}ber.dat", 3, 1_600_000_100),
        ("stra\u{df}e.txt", 3, 1_600_000_101),
        ("STRASSE.txt", 4, 1_600_000_102),
        ("\u{130}stanbul.md", 5, 1_600_000_103),
        ("\u{39f}\u{394}\u{39f}\u{3a3}.md", 6, 1_600_000_104),
        ("with space.txt", 8, 1_600_000_105),
        ("trailing.", 1, 1_600_000_106),
        ("z", 9, 1_600_000_107),
        // a capital sigma is another letter at the end of a word than at
        // the end of an extension that is lowered by itself
        ("z.\u{3a3}", 11, 1_600_000_108),
        ("a.\u{3c3}", 12, 1_600_000_109),
        ("\u{3b1}.\u{3c3}", 13, 1_600_000_110),
        ("\u{391}\u{3a3}.\u{3a3}", 14, 1_600_000_111),
        ("b.\u{3c2}", 15, 1_600_000_112),
    ];
    for (name, size, mtime) in files {
        t.file(name, &vec![b'x'; *size]);
        let attrs = Attrs {
            mtime_ns: Some(*mtime as i128 * 1_000_000_000),
            atime_ns: Some((*mtime as i128 + 5) * 1_000_000_000),
            ..Attrs::default()
        };
        p.set_attrs(&t.path(name), &attrs, true, &Control::new()).unwrap();
    }
    for name in ["dir b", "Dir A", ".dotdir", "dir.ext"] {
        t.dir(name);
    }
    t
}

#[test]
fn every_sort_order() {
    let t = interesting_tree("list-orders");
    let entries = provider_entries(&t.root);
    assert_eq!(entries.len(), 24);
    let engine = Engine::new();
    let l = open(&engine, &t);
    assert_eq!(l.count(), 25);
    let mut seen = 0;
    for key in KEYS {
        for descending in [false, true] {
            for dirs_first in [true, false] {
                let o = order(key, descending, dirs_first);
                l.sort(o);
                settle(&l);
                let got = names(&l);
                assert_eq!(got[0], "..", "{o:?}");
                assert_eq!(got[1..], reference(&entries, o)[..], "{o:?}");
                seen += 1;
            }
        }
    }
    assert_eq!(seen, 28);
    // spot checks that do not lean on the reference
    l.sort(order(SortKey::Name, false, true));
    settle(&l);
    let got = names(&l);
    assert_eq!(&got[..5], &["..", ".dotdir", "Dir A", "dir b", "dir.ext"]);
    assert_eq!(&got[5..9], &[".profile", "a.txt", "a.\u{3c3}", "b.TXT"]);
    l.sort(order(SortKey::Size, true, true));
    settle(&l);
    let got = names(&l);
    assert_eq!(got[0], "..");
    // the folders stay in front, reversed among themselves
    assert_eq!(&got[1..5], &["dir.ext", "dir b", "Dir A", ".dotdir"]);
    // the same size: by name, and that reversed too
    assert_eq!(&got[5..7], &["X.TAR.GZ2", "x.tar.gz"]);
    assert_eq!(got[24], "noext");
    l.sort(order(SortKey::Ext, false, false));
    settle(&l);
    let got = names(&l);
    // no extension: no dot, a dot in front only, a dot at the end
    assert_eq!(&got[1..7], &[".dotdir", ".profile", "Dir A", "dir b", "noext", "trailing."]);
    assert_eq!(got[7], "z");
}

#[test]
fn the_extension_is_lowered_by_itself() {
    // the order `console_ui.filesource.LocalDirSource` gives for these
    // five; cut out of the lower name, `\u{391}\u{3a3}.\u{3a3}` would have
    // the extension of `b.\u{3c2}`
    let t = TempTree::new("list-sigma");
    for name in ["z.\u{3a3}", "a.\u{3c3}", "\u{3b1}.\u{3c3}", "\u{391}\u{3a3}.\u{3a3}", "b.\u{3c2}"] {
        t.file(name, b"");
    }
    let engine = Engine::new();
    let l = open(&engine, &t);
    assert!(l.sort(order(SortKey::Ext, false, true)));
    let want = ["..", "b.\u{3c2}", "a.\u{3c3}", "z.\u{3a3}", "\u{3b1}.\u{3c3}", "\u{391}\u{3a3}.\u{3a3}"];
    assert_eq!(names(&l), want);
    assert!(l.sort(order(SortKey::Ext, true, true)));
    let mut back: Vec<&str> = want[1..].to_vec();
    back.reverse();
    assert_eq!(names(&l)[1..], back[..]);
    // the lower name itself is the whole name's: it ends in the final sigma
    assert_eq!(Text::from("\u{391}\u{3a3}.\u{3a3}").lower(), Text::from("\u{3b1}\u{3c3}.\u{3c2}"));
    idle(&engine);
}

// -- the order in effect is the order asked for ----------------------------

/// Polls until nothing is on its way; at every step, when `epoch` has moved
/// since `sort(asked)`, the rows are in that order, and once they are, they
/// stay. Returns how often `epoch` moved.
fn poll_in_order(l: &Listing, asked: Order) -> u64 {
    let began = Instant::now();
    let start = l.epoch();
    let mut last = start;
    let mut in_effect = l.orders().1 == asked;
    loop {
        l.poll();
        let now = l.epoch();
        if now != last {
            assert_eq!(l.orders().1, asked, "epoch {last} -> {now} shows an order nobody asked for");
            last = now;
        }
        if in_effect {
            assert_eq!(l.orders().1, asked, "the order went back");
        }
        in_effect = l.orders().1 == asked;
        if !l.busy() {
            l.poll();
            if !l.busy() {
                assert_eq!(l.orders().1, asked);
                return l.epoch() - start;
            }
        }
        assert!(began.elapsed() < Duration::from_secs(60), "the listing does not settle");
        sleep(Duration::from_millis(1));
    }
}

#[test]
fn a_sort_before_the_first_poll() {
    let t = TempTree::new("list-early-sort");
    for i in 0..40 {
        t.file(&format!("f{i:02}"), &vec![0u8; i]);
    }
    let asked = order(SortKey::Size, true, false);
    // below the limit, above it, and with no listing small enough
    for sync_limit in [4096, 10, 0] {
        let engine = Engine::new();
        let l = engine.listing(&t.location(), ListingOptions { sync_limit, ..options() }).unwrap();
        idle(&engine); // the scan is over: its rows wait, in the order of the start
        assert_eq!((l.epoch(), l.count()), (0, 1));
        // nothing but `..` is shown: in effect at once, whatever the limit
        assert!(l.sort(asked), "limit {sync_limit}");
        assert_eq!((l.epoch(), l.orders().1), (1, asked));
        let moved = poll_in_order(&l, asked);
        assert_eq!(moved, 1, "limit {sync_limit}: the rows come once, sorted");
        assert_eq!(l.count(), 41);
        assert_eq!(names(&l)[1], "f39", "limit {sync_limit}");
        assert_eq!(names(&l)[40], "f00");
        assert!(!l.loading());

        // asked again before the rows of a re-read are shown, and then for
        // the order in effect: nothing but the last one counts
        t.file("zz", &[0u8; 99]);
        l.refresh();
        idle(&engine);
        let other = order(SortKey::Name, true, true);
        l.sort(other);
        l.sort(asked);
        let epoch = l.epoch();
        poll_in_order(&l, asked);
        assert_eq!(l.epoch(), epoch + 1, "limit {sync_limit}: one move for the new rows");
        assert_eq!(names(&l)[1], "zz");
        std::fs::remove_file(t.native("zz")).unwrap();

        // and the other way round: the rows wait in the order asked last
        l.refresh();
        idle(&engine);
        let in_call = l.sort(other);
        assert_eq!(in_call, sync_limit >= 41, "in effect on return exactly when the rows shown are few enough");
        assert_eq!(l.orders().1 == other, in_call);
        poll_in_order(&l, other);
        assert_eq!(names(&l)[1], "f39");
        assert_eq!(l.count(), 41);
        idle(&engine);
    }
}

fn counted(sizes: &[(&str, u64)]) -> HashMap<Text, u64> {
    sizes.iter().map(|&(name, n)| (Text::from(name), n)).collect()
}

#[test]
fn counted_sizes_go_into_the_order_by_size() {
    let t = TempTree::new("list-counted");
    for name in ["d1", "d2", "d3", "d4"] {
        t.dir(name);
    }
    for (name, n) in [("f10", 10), ("f30", 30), ("f50", 50)] {
        t.file(name, &vec![0u8; n]);
    }
    // in the call, and on an engine thread
    for sync_limit in [4096, 2] {
        let engine = Engine::new();
        let l = engine.listing(&t.location(), ListingOptions { sync_limit, ..options() }).unwrap();
        settle(&l);
        let sort = |key, descending, dirs_first| {
            l.sort(order(key, descending, dirs_first));
            settle(&l);
            names(&l)[1..].join(" ")
        };
        let give = |sizes: &[(&str, u64)]| {
            let epoch = l.epoch();
            let now = l.set_sizes(counted(sizes));
            assert_eq!(now, l.epoch() == epoch + 1);
            settle(&l);
            (l.epoch() - epoch, names(&l)[1..].join(" "))
        };
        let plain = "d1 d2 d3 d4 f10 f30 f50".to_string();
        assert_eq!(sort(SortKey::Size, false, true), plain);
        let some = [("d1", 40), ("d3", 20), ("no such row", 7), ("f10", 99)];
        // a folder nobody counted stays where a folder without a size is
        assert_eq!(give(&some), (1, "d2 d4 d3 d1 f10 f30 f50".to_string()));
        assert_eq!(give(&some).0, 0, "the same numbers change nothing");
        assert_eq!(sort(SortKey::Size, true, true), "d1 d3 d4 d2 f50 f30 f10");
        assert_eq!(sort(SortKey::Size, false, false), "d2 d4 f10 d3 f30 d1 f50");
        assert_eq!(sort(SortKey::Size, true, false), "f50 d1 f30 d3 f10 d4 d2");
        // the rows and the totals know nothing of it
        let Found::At(i) = l.index_of(&Text::from("d1")) else { panic!("no d1") };
        assert_eq!(l.row(i).unwrap().size, None);
        assert_eq!(l.totals(), (3, 4, 90));
        // over a scan
        t.file("f25", &[0u8; 25]);
        l.refresh();
        settle(&l);
        assert_eq!(names(&l)[1..].join(" "), "f50 d1 f30 f25 d3 f10 d4 d2");
        std::fs::remove_file(t.native("f25")).unwrap();
        l.refresh();
        settle(&l);
        // another order does not move by the numbers, and has them later
        assert_eq!(sort(SortKey::Name, false, true), plain);
        assert_eq!(give(&[("d4", 1)]).0, 0);
        assert_eq!(sort(SortKey::Size, true, true), "d4 d3 d2 d1 f50 f30 f10");
        assert_eq!(give(&[]), (1, "d4 d3 d2 d1 f50 f30 f10".to_string()));
        idle(&engine);
    }
}

#[test]
fn a_sort_while_pages_come() {
    // 512 rows are shown, in the order of the start, and more are held back
    let (engine, gate, location) = gated(1000, 600);
    let l = engine.listing(&location, ListingOptions { sync_limit: 100, ..options() }).unwrap();
    gate.wait_given(600);
    assert!(l.poll());
    assert_eq!(l.count(), 512);
    let asked = order(SortKey::Size, false, true);
    let epoch = l.epoch();
    assert!(!l.sort(asked), "more rows than the limit: not in the call");
    assert_eq!((l.epoch(), l.orders().1), (epoch, Order::default()));
    gate.go.store(true, Ordering::Release);
    let moved = poll_in_order(&l, asked);
    assert!(moved >= 1);
    assert_eq!(l.count(), 1000);
    assert_eq!(l.row(0).unwrap().name, Text::from("e0999"));
    assert_eq!(l.row(999).unwrap().name, Text::from("e0000"));

    // a page that was built in an order nobody wants any more
    let (engine, gate, location) = gated(1000, 600);
    let l = engine.listing(&location, ListingOptions { sync_limit: 100, ..options() }).unwrap();
    gate.wait_given(600);
    // the page of 512 waits, in the order of the start; nothing is shown
    assert_eq!(l.count(), 0);
    assert!(l.sort(asked), "nothing is shown: in effect at once");
    assert_eq!(l.orders().1, asked);
    let began = Instant::now();
    while l.count() == 0 {
        l.poll();
        assert_eq!(l.orders().1, asked, "the page must not bring its own order");
        assert!(began.elapsed() < Duration::from_secs(30), "the page never shows");
        sleep(Duration::from_millis(1));
    }
    assert_eq!(l.count(), 512);
    // by size: the entry that came first is the smallest
    assert_eq!(l.row(0).unwrap().name, Text::from("e0999"));
    assert!(l.loading());
    gate.go.store(true, Ordering::Release);
    poll_in_order(&l, asked);
    assert_eq!(l.count(), 1000);
    idle(&engine);
}

#[test]
fn names_are_pending_until_a_scan_has_succeeded() {
    let t = TempTree::new("list-late");
    let engine = Engine::new();
    let there = t.location().join(&Text::from("later")).unwrap();
    let l = engine.listing(&there, options()).unwrap();
    let all = Mask::parse(&Text::from("*"), false).unwrap();
    assert_eq!(l.names_matching(&all), None, "the first scan runs");
    settle(&l);
    assert_eq!(l.error().unwrap().code, Code::NotFound);
    // the scan is over and found no folder: there are no names
    assert_eq!(l.names_matching(&all), Some(Vec::new()));
    assert_eq!(l.index_of(&Text::from("f1")), Found::Nowhere);

    // the folder appears and is read: until that scan is published the
    // answer is "not known yet", as it is for one name
    t.dir("later");
    for i in 0..3 {
        t.file(&format!("later/f{i}"), b"");
    }
    l.refresh();
    assert!(l.loading());
    assert_eq!(l.index_of(&Text::from("f1")), Found::Pending);
    assert_eq!(l.names_matching(&all), None, "a failed scan left the listing incomplete");
    idle(&engine);
    assert_eq!(l.names_matching(&all), None, "nothing changes outside a poll");
    settle(&l);
    assert_eq!(l.error(), None);
    assert_eq!(l.names_matching(&all).unwrap().len(), 3);

    // from now on a re-read answers from the rows that are shown, and a
    // scan that fails does not take that away
    std::fs::remove_dir_all(t.native("later")).unwrap();
    l.refresh();
    assert_eq!(l.names_matching(&all).unwrap().len(), 3);
    settle(&l);
    assert_eq!(l.error().unwrap().code, Code::NotFound);
    assert_eq!(l.names_matching(&all).unwrap().len(), 3);
    l.refresh();
    assert_eq!(l.names_matching(&all).unwrap().len(), 3);
    settle(&l);
    idle(&engine);
}

// -- a provider with moods: it waits, it panics ------------------------------

#[derive(Default)]
struct Moods {
    /// Seconds: the modification time of every folder.
    stamp: AtomicUsize,
    /// The entries of every folder.
    files: AtomicUsize,
    /// A stat of `slow/` waits while this is set.
    hold_slow: AtomicBool,
    /// Stats of `slow/` that wait now, and all of them so far.
    waiting: AtomicUsize,
    slow_stats: AtomicUsize,
    panic_stat: AtomicBool,
    panic_list: AtomicBool,
    panic_names: AtomicBool,
}

struct Moody(Arc<Moods>);

impl Provider for Moody {
    fn scheme(&self) -> &str {
        "moody"
    }

    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::WATCH)
    }

    fn list(&self, _path: &Text, _ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        if self.0.panic_list.load(Ordering::Acquire) {
            panic!("the listing fails on purpose");
        }
        for i in 0..self.0.files.load(Ordering::Acquire) {
            let stat = Stat { size: Some(i as u64), uid: Some(7), ..Stat::default() };
            sink(Entry { name: Text::from(format!("m{i:03}")), flags: 0, stat: Some(stat) })?;
        }
        Ok(())
    }

    fn stat(&self, path: &Text, _follow: bool, _ctl: &Control) -> Result<Entry> {
        let m = &self.0;
        if m.panic_stat.load(Ordering::Acquire) {
            panic!("the stat fails on purpose");
        }
        if path.as_bytes().starts_with(b"slow") {
            m.slow_stats.fetch_add(1, Ordering::AcqRel);
            m.waiting.fetch_add(1, Ordering::AcqRel);
            while m.hold_slow.load(Ordering::Acquire) {
                sleep(Duration::from_millis(1));
            }
            m.waiting.fetch_sub(1, Ordering::AcqRel);
        }
        let stamp = m.stamp.load(Ordering::Acquire) as i128 * 1_000_000_000;
        Ok(Entry { name: Text::new(), flags: DIR, stat: Some(Stat { mtime_ns: Some(stamp), ..Stat::default() }) })
    }

    fn open_read(&self, path: &Text, _ctl: &Control) -> Result<Box<dyn Reader>> {
        Err(self.unsupported(path))
    }

    fn owner_name(&self, _id: u32, _group: bool) -> Option<Text> {
        if self.0.panic_names.load(Ordering::Acquire) {
            panic!("the lookup fails on purpose");
        }
        Some(Text::from("somebody"))
    }
}

fn moody(files: usize) -> (Engine, Arc<Moods>) {
    let engine = Engine::new();
    let moods = Arc::new(Moods::default());
    moods.files.store(files, Ordering::Release);
    moods.stamp.store(1_000_000, Ordering::Release); // long ago: not "young"
    engine.shared().register(Arc::new(Moody(moods.clone())));
    (engine, moods)
}

fn moody_at(dir: &str) -> Location {
    Location { scheme: "moody".into(), path: Text::from(dir) }
}

fn wait_for(what: &str, mut done: impl FnMut() -> bool) {
    let began = Instant::now();
    while !done() {
        assert!(began.elapsed() < Duration::from_secs(30), "{what}");
        sleep(Duration::from_millis(2));
    }
}

#[test]
fn a_check_that_waits_holds_up_nobody() {
    let (engine, moods) = moody(3);
    let every = ListingOptions { check_every: Some(Duration::from_millis(20)), ..ListingOptions::default() };
    let slow = engine.listing(&moody_at("slow/"), every.clone()).unwrap();
    let quick = engine.listing(&moody_at("quick/"), every).unwrap();
    settle(&slow);
    settle(&quick);
    assert_eq!((slow.count(), quick.count()), (3, 3));

    // the share behind `slow/` stops answering: its look waits
    moods.hold_slow.store(true, Ordering::Release);
    wait_for("the look at the slow folder never starts", || {
        slow.poll();
        moods.waiting.load(Ordering::Acquire) == 1
    });
    let looks = moods.slow_stats.load(Ordering::Acquire);
    let held = Instant::now();

    // the other listing still sees its folder change
    moods.files.store(5, Ordering::Release);
    moods.stamp.store(1_000_001, Ordering::Release);
    wait_for("the quick folder's change is not seen while the slow one waits", || {
        slow.poll();
        quick.poll();
        quick.count() == 5
    });
    assert_eq!(moods.waiting.load(Ordering::Acquire), 1, "the slow look still waits");
    assert_eq!(slow.count(), 3);

    // a look that waits is no work: nothing to poll often for
    wait_for("the engine stays busy while only a look waits", || {
        slow.poll();
        quick.poll();
        let _ = engine.poll();
        !engine.busy() && !quick.busy()
    });
    wait_for("the listing whose look waits stays busy", || !slow.busy());
    assert_eq!(moods.waiting.load(Ordering::Acquire), 1);
    assert!(!engine.busy() && !slow.busy());
    // and one look per listing: polling starts no second one
    for _ in 0..20 {
        slow.poll();
        sleep(Duration::from_millis(5));
    }
    assert_eq!(moods.slow_stats.load(Ordering::Acquire), looks);

    // it answers at last: the change is seen, and a look that took this
    // long is not repeated before four times as long has passed
    while held.elapsed() < Duration::from_millis(250) {
        sleep(Duration::from_millis(5));
    }
    let took = held.elapsed();
    moods.hold_slow.store(false, Ordering::Release);
    wait_for("the slow folder's change is never seen", || {
        slow.poll();
        slow.count() == 5
    });
    settle(&slow);
    let after = moods.slow_stats.load(Ordering::Acquire);
    let quiet = Instant::now();
    // (a scan looks at the time once itself; a look would be another stat)
    while quiet.elapsed() < took {
        slow.poll();
        quick.poll();
        sleep(Duration::from_millis(5));
    }
    assert_eq!(moods.slow_stats.load(Ordering::Acquire), after, "looked again after {:?}, the look took {took:?}", quiet.elapsed());
    drop(slow);
    drop(quick);
    idle(&engine);
}

#[test]
fn a_panic_on_an_engine_thread_ends_as_an_error() {
    // in the listing itself
    let (engine, moods) = moody(3);
    moods.panic_list.store(true, Ordering::Release);
    let l = engine.listing(&moody_at("quick/"), options()).unwrap();
    settle(&l);
    assert!(!l.loading());
    assert_eq!(l.error().unwrap().code, Code::Internal);
    assert_eq!(l.count(), 0);

    // before it (the look at the folder's time), on a first scan
    moods.panic_list.store(false, Ordering::Release);
    moods.panic_stat.store(true, Ordering::Release);
    let l = engine.listing(&moody_at("quick/"), options()).unwrap();
    settle(&l);
    assert!(!l.loading(), "a scan that panics must not load for ever");
    assert_eq!(l.error().unwrap().code, Code::Internal);
    assert_eq!(l.count(), 0);
    // the listing lives on: the next scan is a good one
    moods.panic_stat.store(false, Ordering::Release);
    l.refresh();
    settle(&l);
    assert_eq!(l.error(), None);
    assert_eq!(l.count(), 3);
    // a later scan that panics keeps the rows
    moods.panic_stat.store(true, Ordering::Release);
    l.refresh();
    settle(&l);
    assert_eq!(l.error().unwrap().code, Code::Internal);
    assert_eq!(l.count(), 3);
    assert!(!l.loading() && !l.busy());
    moods.panic_stat.store(false, Ordering::Release);
    l.refresh();
    settle(&l);
    assert_eq!(l.error(), None);

    // in a look: it counts as "changed", the folder is read again, and
    // the listing does not stay busy
    let every = ListingOptions { check_every: Some(Duration::from_millis(20)), ..ListingOptions::default() };
    let watched = engine.listing(&moody_at("quick/"), every).unwrap();
    settle(&watched);
    moods.panic_stat.store(true, Ordering::Release);
    wait_for("the look that panics is never followed by a scan", || {
        watched.poll();
        watched.error().is_some()
    });
    assert_eq!(watched.error().unwrap().code, Code::Internal);
    assert_eq!(watched.count(), 3);
    moods.panic_stat.store(false, Ordering::Release);
    wait_for("the listing does not recover", || {
        watched.poll();
        watched.error().is_none()
    });
    watched.close();

    // in a name lookup: the number stands for the name
    moods.panic_names.store(true, Ordering::Release);
    let first = l.cell(0, "owner");
    let name = if first == Cell::Unknown {
        settle(&l);
        l.cell(0, "owner")
    } else {
        first
    };
    assert_eq!(name, Cell::Text(Text::from("7")));
    assert!(!l.busy());
    idle(&engine);
}

#[test]
fn rows_and_the_parent_row() {
    let t = TempTree::new("list-rows");
    t.file("file.txt", b"12345");
    t.dir("folder");
    let engine = Engine::new();
    let l = open(&engine, &t);
    assert_eq!(names(&l), vec!["..", "folder", "file.txt"]);
    let up = l.row(0).unwrap();
    assert_eq!((up.size, up.mtime, up.mode, up.flags), (None, None, None, PARENT | DIR));
    let d = l.row(1).unwrap();
    assert_eq!(d.size, None, "a folder has no size");
    assert_eq!(d.flags & DIR, DIR);
    assert!(d.mtime.unwrap() > 1.0e9 && d.mode.is_some());
    let f = l.row(2).unwrap();
    assert_eq!(f.size, Some(5));
    assert_eq!(f.flags & (DIR | LINK | PARENT), 0);
    assert_eq!(l.row(3), None);
    assert_eq!(l.rows(1, 99), vec![d, f.clone()]);
    assert_eq!(l.rows(2, 3), vec![f]);
    assert!(l.rows(5, 9).is_empty() && l.rows(2, 1).is_empty());
    assert_eq!(l.totals(), (1, 1, 5));
    assert!(!l.loading());
    assert_eq!(l.error(), None);
    l.want(0, 40);
    assert_eq!(l.wanted(), (0, 40));
    assert_eq!(l.location(), &t.location());

    // a root has no row for the folder above
    let root = engine.listing(&t.location().root(), options()).unwrap();
    settle(&root);
    assert!(root.count() > 0);
    assert_ne!(root.row(0).unwrap().name, Text::from(".."));
    assert_eq!(root.row(0).unwrap().flags & PARENT, 0);
}

#[test]
fn hidden_and_masks() {
    let t = TempTree::new("list-filter");
    for name in ["a.txt", "b.TXT", "c.rs", "notes", ".secret.txt"] {
        t.file(name, b"");
    }
    t.dir("sub.txt");
    t.dir("other");
    t.dir(".hid");
    let p = LocalProvider::new();
    if cfg!(windows) {
        // a leading dot means nothing on Windows: the attribute does
        for name in [".secret.txt", ".hid"] {
            let hide = Attrs { win_attrs: Some(0x2), ..Attrs::default() };
            p.set_attrs(&t.path(name), &hide, true, &Control::new()).unwrap();
        }
    }
    let engine = Engine::new();
    let list = |hidden: bool, mask: Option<&str>| {
        let o = ListingOptions { hidden, mask: mask.map(Text::from), ..options() };
        let l = engine.listing(&t.location(), o).unwrap();
        settle(&l);
        names(&l)
    };
    assert_eq!(list(true, None), vec!["..", ".hid", "other", "sub.txt", ".secret.txt", "a.txt", "b.TXT", "c.rs", "notes"]);
    assert_eq!(list(false, None), vec!["..", "other", "sub.txt", "a.txt", "b.TXT", "c.rs", "notes"]);
    // a mask selects files; folders always stay
    assert_eq!(list(true, Some("*.txt")), vec!["..", ".hid", "other", "sub.txt", ".secret.txt", "a.txt", "b.TXT"]);
    assert_eq!(list(false, Some("*.txt;*.rs")), vec!["..", "other", "sub.txt", "a.txt", "b.TXT", "c.rs"]);
    assert_eq!(list(false, Some("*|*.txt")), vec!["..", "other", "sub.txt", "c.rs", "notes"]);
    assert_eq!(list(false, Some("[a-b].*")), vec!["..", "other", "sub.txt", "a.txt", "b.TXT"]);
    assert_eq!(list(false, Some("nothing-matches")), vec!["..", "other", "sub.txt"]);
    let bad = ListingOptions { mask: Some(Text::from("[z-a]")), ..options() };
    assert_eq!(engine.listing(&t.location(), bad).err().unwrap().code, Code::InvalidMask);

    // facts select files too, together with the mask
    t.file("large.txt", &[b'x'; 100]);
    let facts = |hidden: bool, mask: Option<&str>, filter: Filter| {
        let l = engine.listing(&t.location(), ListingOptions { hidden, mask: mask.map(Text::from), filter, ..options() }).unwrap();
        settle(&l);
        names(&l)
    };
    let sized = Filter { size_min: Some(1), ..Filter::default() };
    assert_eq!(facts(false, None, sized.clone()), vec!["..", "other", "sub.txt", "large.txt"]);
    assert_eq!(facts(false, Some("*.rs"), sized), vec!["..", "other", "sub.txt"]);
    assert_eq!(facts(true, None, Filter { flags_set: HIDDEN, ..Filter::default() }), vec!["..", ".hid", "other", "sub.txt", ".secret.txt"]);
    std::fs::remove_file(t.native("large.txt")).unwrap();

    // the filter of a listing that is open changes with the next refresh
    let l = open(&engine, &t);
    let epoch = l.epoch();
    l.set_filter(false, Some(Text::from("*.rs")), Filter::default()).unwrap();
    assert_eq!(l.count(), 9, "nothing changes before the refresh");
    l.refresh();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "other", "sub.txt", "c.rs"]);
    assert!(l.epoch() > epoch);
    assert_eq!(l.filter(), (false, Some(Text::from("*.rs")), Filter::default()));
    assert_eq!(l.set_filter(true, Some(Text::from("[z-a]")), Filter::default()).unwrap_err().code, Code::InvalidMask);
    // ... with its facts, and they are gone when the next filter has none
    let large = Filter { size_min: Some(1), ..Filter::default() };
    t.file("large.rs", b"xx");
    l.set_filter(false, Some(Text::from("*.rs")), large.clone()).unwrap();
    assert_eq!(l.filter(), (false, Some(Text::from("*.rs")), large));
    l.refresh();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "other", "sub.txt", "large.rs"]);
    l.set_filter(false, Some(Text::from("*.rs")), Filter::default()).unwrap();
    l.refresh();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "other", "sub.txt", "c.rs", "large.rs"]);
    idle(&engine);
}

/// A refresh lets a scan that runs go on when it is the scan that is wanted,
/// and drops it when any one part of the filter is another by now.
#[test]
fn a_refresh_drops_a_scan_with_another_filter_only() {
    let mask = || Some(Text::from("e0*"));
    let sized = || Filter { size_min: Some(990), ..Filter::default() };
    for (what, hidden, mask, filter, drops, rows) in [
        ("the same", true, mask(), sized(), false, 10),
        ("the facts", true, mask(), Filter::default(), true, 1000),
        ("other facts", true, mask(), Filter { size_min: Some(995), ..Filter::default() }, true, 5),
        ("the mask", true, Some(Text::from("e000*")), sized(), true, 10),
        ("no mask", true, None, sized(), true, 10),
        ("hidden", false, mask(), sized(), true, 10),
    ] {
        let (engine, gate, location) = gated(1000, 600);
        let l = engine.listing(&location, ListingOptions { hidden: true, mask: Some(Text::from("e0*")), filter: sized(), ..options() }).unwrap();
        gate.wait_given(600);
        l.set_filter(hidden, mask, filter).unwrap();
        l.refresh();
        if drops {
            // (nothing else ends it: the gate is shut)
            gate.wait_ended(1);
        }
        gate.go.store(true, Ordering::Release);
        settle(&l);
        assert_eq!(l.count(), rows, "{what}");
        // the scan that ran was finished, and followed by another
        gate.wait_ended(2);
        assert_eq!(gate.dropped.load(Ordering::Acquire), drops as usize, "{what}");
        idle(&engine);
    }
}

#[test]
fn gen_and_epoch() {
    let t = TempTree::new("list-gen");
    t.file("b", b"");
    t.file("a", b"");
    let engine = Engine::new();
    let l = engine.listing(&t.location(), options()).unwrap();
    assert!(l.loading(), "loading until a poll has published the end");
    assert_eq!((l.gen(), l.epoch(), l.count()), (0, 0, 1));
    settle(&l);
    assert!(!l.loading());
    let (gen, epoch) = (l.gen(), l.epoch());
    assert!(gen > 0 && epoch > 0);
    assert_eq!(names(&l), vec!["..", "a", "b"]);
    assert!(!l.poll(), "nothing new: nothing changed");
    assert_eq!((l.gen(), l.epoch()), (gen, epoch));

    // the order that is in effect: nothing happens
    assert!(!l.sort(Order::default()));
    assert_eq!((l.gen(), l.epoch()), (gen, epoch));
    // another order: in effect at once for a small listing
    assert!(l.sort(order(SortKey::Name, true, true)));
    assert_eq!(names(&l), vec!["..", "b", "a"]);
    assert_eq!((l.gen(), l.epoch()), (gen + 1, epoch + 1));
    assert_eq!(l.orders().0, l.orders().1);

    // a refresh that finds the folder as it was: the rows stay, only
    // "loading" was true for a while
    let (gen, epoch) = (l.gen(), l.epoch());
    l.refresh();
    assert!(l.loading());
    assert_eq!(l.index_of(&Text::from("new")), Found::Pending);
    assert_eq!(l.index_of(&Text::from("a")), Found::At(2));
    // the names of the rows that are shown, while the folder is read again
    assert_eq!(l.names_matching(&Mask::parse(&Text::from("*"), false).unwrap()).unwrap().len(), 2);
    assert_eq!((l.gen(), l.epoch()), (gen, epoch), "nothing moves outside a poll");
    settle(&l);
    assert_eq!(l.epoch(), epoch);
    assert!(l.gen() > gen, "a pending answer is followed by a new gen");
    assert_eq!(l.index_of(&Text::from("new")), Found::Nowhere);

    // a refresh that finds something new
    let gen = l.gen();
    t.file("new", b"");
    l.refresh();
    settle(&l);
    assert!(l.epoch() > epoch && l.gen() > gen);
    assert_eq!(names(&l), vec!["..", "new", "b", "a"]);
    assert_eq!(l.index_of(&Text::from("new")), Found::At(1));
    assert_eq!(l.index_of(&Text::from("..")), Found::At(0));
    assert!(l.seconds() >= 0.0);
    idle(&engine);
}

#[test]
fn a_large_listing_is_sorted_on_an_engine_thread() {
    let t = TempTree::new("list-async");
    for i in 0..40 {
        t.file(&format!("f{i:02}"), &vec![0u8; i]);
    }
    let engine = Engine::new();
    let l = engine.listing(&t.location(), ListingOptions { sync_limit: 10, ..options() }).unwrap();
    settle(&l);
    let (gen, epoch) = (l.gen(), l.epoch());
    let first = names(&l);
    assert!(!l.sort(order(SortKey::Size, true, true)), "not in effect on return");
    assert_eq!(names(&l), first, "and nothing moves before a poll");
    assert_eq!((l.gen(), l.epoch()), (gen, epoch));
    assert!(l.busy());
    settle(&l);
    assert_eq!(l.epoch(), epoch + 1);
    assert_eq!(names(&l)[1], "f39");
    assert_eq!(l.orders().1, order(SortKey::Size, true, true));

    // asked twice before a poll: the last order wins, and asking for the
    // order in effect drops a sort that is under way
    l.sort(order(SortKey::Name, true, false));
    l.sort(order(SortKey::Size, false, true));
    settle(&l);
    assert_eq!(names(&l)[1], "f00");
    let epoch = l.epoch();
    l.sort(order(SortKey::Name, true, false));
    l.sort(order(SortKey::Size, false, true));
    settle(&l);
    assert_eq!(l.epoch(), epoch);
    assert_eq!(names(&l)[1], "f00");
    idle(&engine);
}

#[test]
fn a_scan_that_fails() {
    let t = TempTree::new("list-fail");
    t.dir("gone");
    t.file("gone/a", b"");
    t.file("gone/b", b"");
    let engine = Engine::new();
    let there = t.location().join(&Text::from("gone")).unwrap();
    let l = engine.listing(&there, options()).unwrap();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "a", "b"]);
    let epoch = l.epoch();

    // the folder goes away: the rows stay, the error tells
    std::fs::remove_dir_all(t.native("gone")).unwrap();
    l.refresh();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "a", "b"]);
    assert_eq!(l.epoch(), epoch);
    let e = l.error().expect("the failed scan left its error");
    assert_eq!(e.code, Code::NotFound);
    assert_eq!(e.path, Some(there.path.clone()));
    assert!(!l.loading());

    // it comes back: the error goes with the next good scan
    t.dir("gone");
    t.file("gone/c", b"");
    l.refresh();
    settle(&l);
    assert_eq!(l.error(), None);
    assert_eq!(names(&l), vec!["..", "c"]);

    // a first scan that fails: no entries, and the error
    let never = engine.listing(&t.location().join(&Text::from("never")).unwrap(), options()).unwrap();
    settle(&never);
    assert_eq!(names(&never), vec![".."]);
    assert_eq!(never.error().unwrap().code, Code::NotFound);
    assert_eq!(never.index_of(&Text::from("x")), Found::Nowhere);
    assert_eq!(never.totals(), (0, 0, 0));
    // a file is not a folder
    t.file("plain", b"");
    let plain = engine.listing(&t.location().join(&Text::from("plain")).unwrap(), options()).unwrap();
    settle(&plain);
    assert!(plain.error().is_some());
    idle(&engine);
}

#[test]
fn a_folder_removed_while_it_is_read() {
    let t = TempTree::new("list-vanish");
    t.dir("d");
    for i in 0..2000 {
        t.file(&format!("d/f{i:04}"), b"");
    }
    let engine = Engine::new();
    let there = t.location().join(&Text::from("d")).unwrap();
    for _ in 0..3 {
        let l = engine.listing(&there, options()).unwrap();
        let _ = std::fs::remove_dir_all(t.native("d"));
        settle(&l);
        // whatever the scan saw: it ended, and every row it shows is whole
        assert!(!l.loading());
        for i in 0..l.count() {
            assert!(l.row(i).is_some());
        }
        assert!(l.count() <= 2001);
        if std::fs::metadata(t.native("d")).is_err() {
            t.dir("d");
            for i in 0..300 {
                t.file(&format!("d/f{i:04}"), b"");
            }
        }
    }
    idle(&engine);
}

#[test]
fn find_names_totals_cells() {
    // (it asks for the name of an owner)
    #[cfg(unix)]
    let _turn = lock(&crate::accounts::TURN);
    let t = TempTree::new("list-find");
    for (name, size) in [("Alpha.txt", 1), ("alps.rs", 2), ("beta.txt", 3), ("Beta2.TXT", 4), ("gamma", 5)] {
        t.file(name, &vec![0u8; size]);
    }
    t.dir("albums");
    t.dir("Zoo.txt");
    let engine = Engine::new();
    let l = open(&engine, &t);
    assert_eq!(names(&l), vec!["..", "albums", "Zoo.txt", "Alpha.txt", "alps.rs", "beta.txt", "Beta2.TXT", "gamma"]);
    let find = |prefix: &str, start: i64, forward: bool| l.find_prefix(&Text::from(prefix), start, forward);
    assert_eq!(find("al", 0, true), Found::At(1));
    assert_eq!(find("AL", 2, true), Found::At(3));
    assert_eq!(find("al", 4, true), Found::At(4), "the start row itself can be the answer");
    assert_eq!(find("al", 5, true), Found::At(1), "past the end it goes on from the top");
    assert_eq!(find("al", 3, false), Found::At(3));
    assert_eq!(find("al", 2, false), Found::At(1));
    assert_eq!(find("al", 0, false), Found::At(4), "before the top it goes on from the end");
    assert_eq!(find("b", -5, true), Found::At(5), "a start outside the rows is brought inside");
    assert_eq!(find("b", 500, false), Found::At(6));
    assert_eq!(find("b", 500, true), Found::At(5));
    assert_eq!(find("nothing", 0, true), Found::Nowhere);
    assert_eq!(find("..", 0, true), Found::Nowhere, "the parent row is never found");
    assert_eq!(find(".", 0, true), Found::Nowhere);
    assert_eq!(find("", 0, true), Found::At(1), "every name starts with nothing; the parent row does not count");

    let matching = |mask: &str| -> Vec<String> {
        let m = Mask::parse(&Text::from(mask), false).unwrap();
        l.names_matching(&m).unwrap().iter().map(|n| n.to_string_lossy()).collect()
    };
    assert_eq!(matching("*.txt"), vec!["Zoo.txt", "Alpha.txt", "beta.txt", "Beta2.TXT"]);
    assert_eq!(matching("*"), vec!["albums", "Zoo.txt", "Alpha.txt", "alps.rs", "beta.txt", "Beta2.TXT", "gamma"]);
    assert_eq!(matching("al*|*.rs"), vec!["albums", "Alpha.txt"]);
    assert!(matching("..").is_empty());

    assert_eq!(l.totals(), (5, 2, 15));

    assert_eq!(l.columns().iter().map(|c| c.key).collect::<Vec<_>>(), ["owner", "group", "perms", "links", "ctime", "atime"]);
    for column in ["owner", "group", "perms", "links", "ctime", "atime", "nonsense"] {
        assert_eq!(l.cell(0, column), Cell::Empty, "the parent row has no cells ({column})");
    }
    assert_eq!(l.cell(3, "nonsense"), Cell::Empty);
    assert_eq!(l.cell(99, "perms"), Cell::Unknown);
    assert!(matches!(l.cell(3, "ctime"), Cell::Float(v) if v > 1.0e9));
    assert!(matches!(l.cell(3, "atime"), Cell::Float(v) if v > 1.0e9));
    if cfg!(windows) {
        assert_eq!(l.cell(3, "perms"), Cell::Text(Text::from("A")));
        assert_eq!(l.cell(1, "perms"), Cell::Text(Text::from("")));
        assert_eq!(l.cell(3, "owner"), Cell::Empty);
        assert_eq!(l.cell(3, "links"), Cell::Unknown, "a Windows listing does not tell the links");
        assert!(l.ctime_is_birth());
    } else {
        let Cell::Text(perms) = l.cell(3, "perms") else { panic!("no perms") };
        let perms = perms.to_string_lossy();
        assert!(perms.starts_with("-rw") && perms.len() == 10, "{perms}");
        let Cell::Text(perms) = l.cell(1, "perms") else { panic!("no perms") };
        assert!(perms.to_string_lossy().starts_with("drwx"));
        assert_eq!(l.cell(3, "links"), Cell::Int(1));
        // a name is looked up on an engine thread and shows after a poll
        let gen = l.gen();
        let first = l.cell(3, "owner");
        let name = if first == Cell::Unknown {
            assert_eq!(l.cell(3, "owner"), Cell::Unknown, "unknown until a poll");
            settle(&l);
            assert!(l.gen() > gen, "a cell that becomes known moves gen");
            l.cell(3, "owner")
        } else {
            first
        };
        let Cell::Text(name) = name else { panic!("no owner name: {name:?}") };
        assert!(!name.is_empty());
        // the same name for the next row, without a second question
        assert_eq!(l.cell(4, "owner"), Cell::Text(name));
        assert!(!l.ctime_is_birth());
    }
    idle(&engine);
}

#[test]
fn letters_of_modes_and_attributes() {
    assert_eq!(filemode(0o100644), "-rw-r--r--");
    assert_eq!(filemode(0o040755), "drwxr-xr-x");
    assert_eq!(filemode(0o120777), "lrwxrwxrwx");
    assert_eq!(filemode(0o104755), "-rwsr-xr-x");
    assert_eq!(filemode(0o102644), "-rw-r-Sr--");
    assert_eq!(filemode(0o041777), "drwxrwxrwt");
    assert_eq!(filemode(0o041776), "drwxrwxrwT");
    assert_eq!(filemode(0o020620), "crw--w----");
    assert_eq!(filemode(0o060660), "brw-rw----");
    assert_eq!(filemode(0o010600), "prw-------");
    assert_eq!(filemode(0o140755), "srwxr-xr-x");
    assert_eq!(filemode(0), "?---------");
    assert_eq!(attribute_letters(0), "");
    assert_eq!(attribute_letters(0x1 | 0x2 | 0x4 | 0x20), "RHSA");
    assert_eq!(attribute_letters(0x10 | 0x400), "L");
    assert_eq!(attribute_letters(0x100 | 0x800 | 0x1000 | 0x4000), "TCOE");
    assert_eq!(SORT_KEYS.len(), KEYS.len());
    for (text, key) in SORT_KEYS.iter().zip(KEYS) {
        assert_eq!(SortKey::parse(text), Some(key));
        assert_eq!(key.as_str(), *text);
    }
    assert_eq!(SortKey::parse("nonsense"), None);
}

#[test]
fn names_that_are_not_unicode_and_long_paths() {
    let t = TempTree::new("list-odd");
    let p = LocalProvider::new();
    #[cfg(unix)]
    let odd = Text::from_bytes(b"odd\xff\xfename");
    #[cfg(windows)]
    let odd = Text::from_wide(&[0x6f, 0x64, 0xDC80, 0x64]);
    let made = std::fs::write(crate::local::native(&p.join(&t.root, &odd)).unwrap(), b"x").is_ok();
    t.file("plain", b"");
    let engine = Engine::new();
    let l = open(&engine, &t);
    if made {
        assert_eq!(l.count(), 3);
        let Found::At(i) = l.index_of(&odd) else { panic!("the odd name is not found") };
        assert_eq!(l.row(i).unwrap().name, odd);
        assert_eq!(l.find_prefix(&Text::from("OD"), 0, true), Found::At(i));
    } else {
        eprintln!("this file system refuses a name that is not Unicode: skipped");
    }

    // a folder far below 260 characters' reach
    let part = Text::from("a-folder-name-of-fifty-characters-0123456789-abcdef");
    let mut dir = t.root.clone();
    let mut location = t.location();
    for _ in 0..8 {
        dir = p.join(&dir, &part);
        location = location.join(&part).unwrap();
        p.mkdir(&dir, &Control::new()).unwrap();
    }
    assert!(dir.len() > 400);
    std::fs::write(crate::local::native(&p.join(&dir, &Text::from("deep.txt"))).unwrap(), b"deep").unwrap();
    let deep = engine.listing(&location, options()).unwrap();
    settle(&deep);
    assert_eq!(deep.error(), None);
    assert_eq!(names(&deep), vec!["..", "deep.txt"]);
    assert_eq!(deep.row(1).unwrap().size, Some(4));
    idle(&engine);
}

#[cfg(unix)]
#[test]
fn entries_that_cannot_be_read() {
    use std::os::unix::fs::PermissionsExt;
    let t = TempTree::new("list-noperm");
    t.dir("closed");
    t.file("closed/inside.txt", b"x");
    t.dir("closed/sub");
    let closed = t.native("closed");
    std::fs::set_permissions(&closed, std::fs::Permissions::from_mode(0o444)).unwrap();
    if std::fs::metadata(closed.join("inside.txt")).is_ok() {
        eprintln!("entries_that_cannot_be_read: running as root, rights do not apply: skipped");
    } else {
        let engine = Engine::new();
        let l = engine.listing(&t.location().join(&Text::from("closed")).unwrap(), options()).unwrap();
        settle(&l);
        assert_eq!(l.error(), None);
        // names and kinds, nothing else
        assert_eq!(names(&l), vec!["..", "sub", "inside.txt"]);
        let f = l.row(2).unwrap();
        assert_eq!((f.size, f.mtime, f.mode), (None, None, None));
        assert_eq!(l.cell(2, "perms"), Cell::Unknown);
        assert_eq!(l.cell(2, "owner"), Cell::Unknown);
        assert_eq!(l.totals(), (1, 1, 0));
        // every order takes rows without values
        for key in KEYS {
            l.sort(order(key, true, false));
            settle(&l);
            assert_eq!(l.count(), 3);
        }
        // a folder that may not be listed at all
        std::fs::set_permissions(&closed, std::fs::Permissions::from_mode(0o000)).unwrap();
        l.refresh();
        settle(&l);
        assert_eq!(l.error().unwrap().code, Code::Permission);
        assert_eq!(l.count(), 3, "the rows of the last good scan stay");
        idle(&engine);
    }
    std::fs::set_permissions(&closed, std::fs::Permissions::from_mode(0o755)).unwrap();
}

#[test]
fn a_change_in_the_folder_is_seen() {
    let t = TempTree::new("list-watch");
    t.file("first", b"");
    let engine = Engine::new();
    let o = ListingOptions { check_every: Some(Duration::from_millis(30)), ..ListingOptions::default() };
    let l = engine.listing(&t.location(), o).unwrap();
    settle(&l);
    assert_eq!(names(&l), vec!["..", "first"]);
    // right after the scan, in the same tick of the folder's clock if the
    // machine is quick enough: it must be seen all the same
    t.file("second", b"");
    let began = Instant::now();
    while l.index_of(&Text::from("second")) != Found::At(2) {
        assert!(began.elapsed() < Duration::from_secs(30), "the new file is not seen");
        // the scan a check starts is quiet: never "loading", never "pending"
        assert!(!l.loading());
        assert_eq!(l.index_of(&Text::from("no such name")), Found::Nowhere);
        l.poll();
        sleep(Duration::from_millis(10));
    }
    // a quiet scan that finds the folder as it was is no news at all
    let (gen, epoch) = (l.gen(), l.epoch());
    let began = Instant::now();
    while began.elapsed() < Duration::from_millis(2600) {
        assert!(!l.poll(), "a look that found nothing new must not look like news");
        sleep(Duration::from_millis(10));
    }
    assert_eq!((l.gen(), l.epoch()), (gen, epoch));
    // no check without a poll, and none after close
    l.close();
    t.file("third", b"");
    sleep(Duration::from_millis(100));
    assert!(!l.poll());
    assert_eq!(l.count(), 3);
    idle(&engine);

    // a listing that is told not to look does not
    let quiet = open(&engine, &t);
    quiet.set_check_every(None);
    t.file("fourth", b"");
    sleep(Duration::from_millis(100));
    assert!(!quiet.poll());
    assert_eq!(quiet.index_of(&Text::from("fourth")), Found::Nowhere);
    idle(&engine);
}

// -- a provider that hands out entries when the test says so --------------

struct Gated {
    total: usize,
    /// The scan waits before the entry with this number until `go`.
    hold_at: usize,
    go: AtomicBool,
    given: AtomicUsize,
    ended: AtomicUsize,
    /// How often a scan that waits asked whether it is to go on.
    turns: AtomicUsize,
    /// How many scans were told to stop.
    dropped: AtomicUsize,
    fail: AtomicBool,
}

impl Gated {
    fn new(total: usize, hold_at: usize) -> Arc<Gated> {
        Arc::new(Gated {
            total,
            hold_at,
            go: AtomicBool::new(false),
            given: AtomicUsize::new(0),
            ended: AtomicUsize::new(0),
            turns: AtomicUsize::new(0),
            dropped: AtomicUsize::new(0),
            fail: AtomicBool::new(false),
        })
    }

    fn wait_given(&self, n: usize) {
        let began = Instant::now();
        while self.given.load(Ordering::Acquire) < n {
            assert!(began.elapsed() < Duration::from_secs(30), "the scan does not get to {n}");
            sleep(Duration::from_millis(1));
        }
    }

    /// Waits until the `n`-th scan has ended.
    fn wait_ended(&self, n: usize) {
        let began = Instant::now();
        while self.ended.load(Ordering::Acquire) < n {
            assert!(began.elapsed() < Duration::from_secs(30), "the scan does not end");
            sleep(Duration::from_millis(1));
        }
    }
}

struct GatedProvider(Arc<Gated>);

impl Provider for GatedProvider {
    fn scheme(&self) -> &str {
        "gated"
    }

    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::SLOW)
    }

    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let g = &self.0;
        let listed = (|| {
            for i in 0..g.total {
                if i == g.hold_at {
                    while !g.go.load(Ordering::Acquire) {
                        ctl.check()?;
                        g.turns.fetch_add(1, Ordering::AcqRel);
                        sleep(Duration::from_millis(1));
                    }
                    if g.fail.load(Ordering::Acquire) {
                        return Err(Error::new(Code::Disconnected).with_path(path));
                    }
                }
                ctl.check()?;
                let stat = Stat { size: Some(i as u64), mode: Some(0o100644), ..Stat::default() };
                // not in name order: e0999 comes first
                sink(Entry { name: Text::from(format!("e{:04}", g.total - 1 - i)), flags: 0, stat: Some(stat) })?;
                g.given.store(i + 1, Ordering::Release);
            }
            Ok(())
        })();
        g.dropped.fetch_add(listed.is_err() as usize, Ordering::AcqRel);
        g.ended.fetch_add(1, Ordering::AcqRel);
        listed
    }

    fn stat(&self, path: &Text, _follow: bool, _ctl: &Control) -> Result<Entry> {
        Err(self.unsupported(path))
    }

    fn open_read(&self, path: &Text, _ctl: &Control) -> Result<Box<dyn Reader>> {
        Err(self.unsupported(path))
    }
}

fn gated(total: usize, hold_at: usize) -> (Engine, Arc<Gated>, Location) {
    let engine = Engine::new();
    let gate = Gated::new(total, hold_at);
    engine.shared().register(Arc::new(GatedProvider(gate.clone())));
    (engine, gate, Location { scheme: "gated".into(), path: Text::from("site/") })
}

#[test]
fn a_first_scan_shows_pages() {
    let (engine, gate, location) = gated(1000, 600);
    let l = engine.listing(&location, options()).unwrap();
    assert_eq!(l.count(), 0, "a root: no parent row, and nothing yet");
    gate.wait_given(600);
    // pages were made at 256 and 512 entries; a poll shows the last one
    assert!(l.poll());
    assert_eq!(l.count(), 512);
    assert!(l.loading());
    let (gen, epoch) = (l.gen(), l.epoch());
    assert!(epoch >= 1 && gen >= 1);
    // a page is whole and sorted: the 512 entries that came first
    assert_eq!(l.row(0).unwrap().name, Text::from("e0488"));
    assert_eq!(l.row(511).unwrap().name, Text::from("e0999"));
    assert_eq!(l.row(512), None);
    assert_eq!(l.totals().0, 512);
    // what is not known yet is pending, not "no"
    assert_eq!(l.index_of(&Text::from("e0999")), Found::At(511));
    assert_eq!(l.index_of(&Text::from("e0001")), Found::Pending);
    assert_eq!(l.find_prefix(&Text::from("e00"), 0, true), Found::Pending);
    assert_eq!(l.find_prefix(&Text::from("e09"), 0, true), Found::At(412));
    assert_eq!(l.names_matching(&Mask::parse(&Text::from("*"), false).unwrap()), None);
    // nothing moves between polls
    assert!(!l.poll());
    assert_eq!((l.gen(), l.epoch(), l.count()), (gen, epoch, 512));
    // a sort while loading: at once for what is shown, and kept by the
    // pages that follow
    assert!(l.sort(order(SortKey::Size, false, true)));
    assert_eq!(l.row(0).unwrap().name, Text::from("e0999"));
    gate.go.store(true, Ordering::Release);
    settle(&l);
    assert!(!l.loading());
    assert_eq!(l.count(), 1000);
    assert!(l.epoch() > epoch + 1);
    assert_eq!(l.row(0).unwrap().name, Text::from("e0999"));
    assert_eq!(l.row(999).unwrap().name, Text::from("e0000"));
    assert_eq!(l.index_of(&Text::from("e0001")), Found::At(998));
    assert_eq!(l.index_of(&Text::from("nope")), Found::Nowhere);
    assert_eq!(l.totals(), (1000, 0, 499_500));
    idle(&engine);
}

#[test]
fn a_first_scan_that_breaks_shows_nothing() {
    let (engine, gate, location) = gated(1000, 600);
    let l = engine.listing(&location, options()).unwrap();
    gate.wait_given(600);
    assert!(l.poll());
    assert_eq!(l.count(), 512);
    gate.fail.store(true, Ordering::Release);
    gate.go.store(true, Ordering::Release);
    settle(&l);
    assert_eq!(l.count(), 0, "half a listing is not shown as if it were whole");
    assert_eq!(l.error().unwrap().code, Code::Disconnected);
    assert!(!l.loading());
    idle(&engine);
}

#[test]
fn dropping_a_listing_stops_its_scan() {
    let (engine, gate, location) = gated(1000, 600);
    let l = engine.listing(&location, options()).unwrap();
    gate.wait_given(600);
    drop(l);
    // it is told at once: the next time it asks, it ends (one question may
    // have been answered and not counted yet)
    let turns = gate.turns.load(Ordering::Acquire);
    gate.wait_ended(1);
    assert!(gate.turns.load(Ordering::Acquire) <= turns + 1, "the scan went on");
    assert_eq!(gate.given.load(Ordering::Acquire), 600);
    idle(&engine);
    assert!(!engine.busy());
    assert!(engine.poll().is_empty());

    // close does the same and keeps the rows
    gate.given.store(0, Ordering::Release);
    let l = engine.listing(&location, options()).unwrap();
    gate.wait_given(600);
    l.poll();
    l.close();
    gate.wait_ended(2);
    assert!(!l.loading());
    assert_eq!(l.count(), 512);
    l.refresh();
    assert!(!l.loading(), "a closed listing reads no more");
    idle(&engine);

    // a refresh with another filter drops the scan that runs
    gate.given.store(0, Ordering::Release);
    let l = engine.listing(&location, options()).unwrap();
    gate.wait_given(600);
    l.set_filter(true, Some(Text::from("e00*")), Filter::default()).unwrap();
    gate.go.store(true, Ordering::Release);
    l.refresh();
    settle(&l);
    assert_eq!(l.count(), 100);
    idle(&engine);

    // ... also when only the facts are others
    gate.go.store(false, Ordering::Release);
    gate.given.store(0, Ordering::Release);
    let l = engine.listing(&location, options()).unwrap();
    gate.wait_given(600);
    l.set_filter(true, None, Filter { flags_set: HIDDEN, ..Filter::default() }).unwrap();
    let ended = gate.ended.load(Ordering::Acquire);
    l.refresh();
    // (nothing else ends it: the gate is shut)
    gate.wait_ended(ended + 1);
    gate.go.store(true, Ordering::Release);
    settle(&l);
    assert_eq!(l.count(), 0);
    idle(&engine);
}

#[test]
fn two_hundred_listings_leave_nothing() {
    let t = TempTree::new("list-many");
    for i in 0..50 {
        t.file(&format!("f{i:02}"), b"");
    }
    let engine = Engine::new();
    for i in 0..200 {
        let l = engine.listing(&t.location(), ListingOptions { sync_limit: 10, ..options() }).unwrap();
        match i % 4 {
            0 => {}
            1 => settle(&l),
            2 => {
                settle(&l);
                l.sort(order(SortKey::Size, true, false));
            }
            _ => {
                l.poll();
                l.refresh();
            }
        }
        drop(l);
    }
    idle(&engine);
    assert!(!engine.busy());
    // every thread of this engine has ended: the engine can go, and the
    // state it shared goes with it
    let shared = Arc::downgrade(engine.shared());
    drop(engine);
    let began = Instant::now();
    while shared.upgrade().is_some() {
        assert!(began.elapsed() < Duration::from_secs(20), "something still holds the engine");
        sleep(Duration::from_millis(2));
    }
}

// -- times that cannot be counted, looks that are slow, sorts in a row ----------

#[test]
fn a_wait_that_no_clock_counts_means_never() {
    let (engine, moods) = moody(3);
    let never = ListingOptions { check_every: Some(Duration::MAX), ..ListingOptions::default() };
    let l = engine.listing(&moody_at("quick/"), never).unwrap();
    settle(&l);
    assert_eq!(l.count(), 3);
    l.set_check_every(Some(Duration::MAX));
    l.set_check_every(Some(Duration::from_secs(u64::MAX)));
    // the folder changes; nobody looks, and nothing panics
    moods.files.store(5, Ordering::Release);
    moods.stamp.store(1_000_001, Ordering::Release);
    for _ in 0..20 {
        l.poll();
        sleep(Duration::from_millis(2));
    }
    assert_eq!(l.count(), 3);
    assert!(l.error().is_none());
    // a time that can be counted is looked at again
    l.set_check_every(Some(Duration::from_millis(5)));
    wait_for("the change is never seen", || {
        l.poll();
        l.count() == 5
    });
    drop(l);
    idle(&engine);
}

#[test]
fn a_slow_look_that_finds_nothing_is_not_repeated_soon() {
    let (engine, moods) = moody(3);
    let every = ListingOptions { check_every: Some(Duration::from_millis(20)), ..ListingOptions::default() };
    let slow = engine.listing(&moody_at("slow/"), every).unwrap();
    settle(&slow);
    // the folder answers slowly, and has not changed
    moods.hold_slow.store(true, Ordering::Release);
    wait_for("the look at the slow folder never starts", || {
        slow.poll();
        moods.waiting.load(Ordering::Acquire) == 1
    });
    let held = Instant::now();
    sleep(Duration::from_millis(250));
    let took = held.elapsed();
    moods.hold_slow.store(false, Ordering::Release);
    wait_for("the look never ends", || moods.waiting.load(Ordering::Acquire) == 0);
    let after = moods.slow_stats.load(Ordering::Acquire);
    // not again before four times the look's time has passed; half of that
    // is watched here
    let quiet = Instant::now();
    while quiet.elapsed() < 2 * took {
        slow.poll();
        sleep(Duration::from_millis(5));
    }
    assert_eq!(moods.slow_stats.load(Ordering::Acquire), after, "looked again after {:?}, the look took {took:?}", quiet.elapsed());
    // and later it is looked at again
    wait_for("the slow folder is never looked at again", || {
        slow.poll();
        moods.slow_stats.load(Ordering::Acquire) > after
    });
    drop(slow);
    idle(&engine);
}

/// A provider whose one folder hands out as many entries as the test
/// allows, in an order that is no sort order.
struct Step {
    total: usize,
    /// Entries a scan may hand out.
    allow: AtomicUsize,
}

struct StepProvider(Arc<Step>);

fn step_name(i: usize, total: usize) -> String {
    format!("e{:06}", (i * 7919 + 13) % total)
}

fn step_size(i: usize, total: usize) -> u64 {
    ((i * 104_729 + 7) % total) as u64
}

fn step_hidden(i: usize) -> bool {
    i % 5 == 0
}

impl Provider for StepProvider {
    fn scheme(&self) -> &str {
        "step"
    }

    fn caps(&self) -> Caps {
        Caps(Caps::READ | Caps::SLOW)
    }

    fn list(&self, _path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        let g = &self.0;
        for i in 0..g.total {
            while i >= g.allow.load(Ordering::Acquire) {
                ctl.check()?;
                sleep(Duration::from_micros(200));
            }
            ctl.check()?;
            let stat = Stat { size: Some(step_size(i, g.total)), mode: Some(0o100644), ..Stat::default() };
            let flags = if step_hidden(i) { HIDDEN } else { 0 };
            sink(Entry { name: Text::from(step_name(i, g.total)), flags, stat: Some(stat) })?;
        }
        Ok(())
    }

    fn stat(&self, path: &Text, _follow: bool, _ctl: &Control) -> Result<Entry> {
        Err(self.unsupported(path))
    }

    fn open_read(&self, path: &Text, _ctl: &Control) -> Result<Box<dyn Reader>> {
        Err(self.unsupported(path))
    }
}

fn step(total: usize, allow: usize) -> (Engine, Arc<Step>, Location) {
    let engine = Engine::new();
    let gate = Arc::new(Step { total, allow: AtomicUsize::new(allow) });
    engine.shared().register(Arc::new(StepProvider(gate.clone())));
    (engine, gate, Location { scheme: "step".into(), path: Text::from("site/") })
}

#[test]
fn sorts_asked_for_in_a_row_start_one_thread() {
    // enough rows that a sort takes far longer than the calls below
    let total = 150_000;
    let (engine, _gate, location) = step(total, total);
    let l = engine.listing(&location, ListingOptions { check_every: None, sync_limit: 10, ..ListingOptions::default() }).unwrap();
    settle(&l);
    assert_eq!(l.count(), total);
    let before = l.sort_threads();
    let orders = [
        order(SortKey::Size, false, true),
        order(SortKey::Name, true, true),
        order(SortKey::Size, true, false),
        order(SortKey::Unsorted, false, true),
    ];
    // a key held down: forty orders, none of them the one in effect
    for i in 0..40 {
        assert!(!l.sort(orders[(i + 2) % orders.len()]));
    }
    let last = orders[1];
    // one thread has all of it: the sort it runs, and the last order after that
    assert!(l.sort_threads() - before <= 2, "{} sort threads for forty calls", l.sort_threads() - before);
    settle(&l);
    assert_eq!(l.orders(), (last, last));
    assert!(l.sort_threads() - before <= 2, "{} sort threads for forty calls", l.sort_threads() - before);
    // the rows are in that order: by name, the largest first
    let first = l.row(1).unwrap().name.to_string_lossy();
    let second = l.row(2).unwrap().name.to_string_lossy();
    assert!(first > second, "{first} {second}");
    // a sort that is dropped leaves the thread free for the next
    l.sort(orders[0]);
    l.sort(last);
    settle(&l);
    l.sort(orders[0]);
    settle(&l);
    assert_eq!(l.orders(), (orders[0], orders[0]));
    drop(l);
    idle(&engine);
}

// -- sorts, refreshes and filter changes at every stage of a paged scan --------

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

/// What a caller can see of a listing at one moment.
#[derive(Clone, PartialEq, Debug)]
struct Shot {
    gen: u64,
    epoch: u64,
    asked: Order,
    shown: Order,
    rows: Vec<(String, Option<u64>)>,
    totals: (u64, u64, u128),
}

fn shot(l: &Listing) -> Shot {
    let (asked, shown) = l.orders();
    let rows = (0..l.count()).map(|i| l.row(i).unwrap()).map(|r| (r.name.to_string_lossy(), r.size)).collect();
    Shot { gen: l.gen(), epoch: l.epoch(), asked, shown, rows, totals: l.totals() }
}

/// The rows are in the order the listing says is in effect, each once.
fn in_order(s: &Shot, what: &str) {
    let mut want = s.rows.clone();
    match s.shown.key {
        SortKey::Name => want.sort_by(|a, b| a.0.cmp(&b.0)),
        SortKey::Size => want.sort_by(|a, b| a.1.cmp(&b.1)),
        _ => return,
    }
    if s.shown.descending {
        want.reverse();
    }
    assert!(want == s.rows, "{what}: the rows are not in the order in effect {:?}", s.shown);
    let mut names: Vec<&String> = s.rows.iter().map(|r| &r.0).collect();
    names.sort();
    names.dedup();
    assert_eq!(names.len(), s.rows.len(), "{what}: a row twice");
}

/// One run of calls in an order a seed decides, against a scan that hands
/// out its entries when the run says so. After every call: nothing moved
/// outside `poll()` and `sort()`, rows and the order in effect change only
/// with `epoch`, and the rows are in the order in effect.
fn one_run(seed: u64, total: usize, sync_limit: usize, ops: usize) {
    let (engine, gate, location) = step(total, 0);
    let options = ListingOptions { check_every: None, sync_limit, ..ListingOptions::default() };
    let l = engine.listing(&location, options).unwrap();
    let mut rng = Rng(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1);
    let keys = [SortKey::Name, SortKey::Size, SortKey::Unsorted];
    let mut hidden = true;
    let mut mask: Option<Text> = None;
    let mut trail: Vec<String> = Vec::new();
    for n in 0..ops {
        let before = shot(&l);
        let op = rng.below(100);
        let what;
        let mut polled = None;
        let mut sorted = None;
        if op < 40 {
            polled = Some(l.poll());
            what = format!("poll={}", polled.unwrap());
        } else if op < 58 {
            let order = Order { key: keys[rng.below(3)], descending: rng.below(2) == 1, dirs_first: rng.below(4) != 0 };
            sorted = Some(l.sort(order));
            what = format!("sort({:?},{},{})={}", order.key, order.descending, order.dirs_first, sorted.unwrap());
        } else if op < 61 {
            // no row has this name: the order is asked for anew, the rows stay
            sorted = Some(l.set_sizes(counted(&[("no such row", rng.below(3) as u64)])));
            what = format!("set_sizes={}", sorted.unwrap());
        } else if op < 66 {
            l.refresh();
            what = "refresh".to_string();
        } else if op < 72 {
            hidden = !hidden;
            if rng.below(2) == 0 {
                mask = if mask.is_some() { None } else { Some(Text::from("e*1")) };
            }
            l.set_filter(hidden, mask.clone(), Filter::default()).unwrap();
            what = format!("filter({hidden},{})", mask.is_some());
        } else if op < 90 {
            let to = match rng.below(4) {
                0 => total,
                1 => 0,
                _ => rng.below(total + 1),
            };
            gate.allow.store(to, Ordering::Release);
            what = format!("allow={to}");
        } else {
            let us = rng.below(3000) as u64;
            sleep(Duration::from_micros(us));
            what = format!("sleep {us}us");
        }
        let after = shot(&l);
        trail.push(format!("{n}:{what} e{}g{} rows{}", after.epoch, after.gen, after.rows.len()));
        let at = || format!("seed {seed} total {total} sync_limit {sync_limit}; last calls: {:?}", &trail[trail.len().saturating_sub(12)..]);
        if polled.is_none() && sorted.is_none() {
            assert!(before == after, "an answer changed outside poll() and sort(): {}", at());
        }
        if after.epoch == before.epoch {
            assert!(after.rows == before.rows && after.shown == before.shown, "rows or order changed, epoch did not: {}", at());
        } else {
            assert!(after.shown == after.asked, "epoch moved and the order in effect is not the one asked for: {}", at());
        }
        if after.gen == before.gen {
            assert!(after.epoch == before.epoch && after.totals == before.totals, "epoch or totals changed, gen did not: {}", at());
        }
        if polled == Some(false) {
            assert!(after.gen == before.gen, "poll() said no and gen moved: {}", at());
        }
        if polled == Some(true) {
            assert!(after.gen != before.gen, "poll() said yes and gen stayed: {}", at());
        }
        if let Some(done) = sorted {
            assert_eq!(done, after.epoch == before.epoch + 1, "sort()'s answer and epoch: {}", at());
            if !done {
                assert!(after.epoch == before.epoch, "{}", at());
            }
        }
        in_order(&after, &at());
    }
    // the end: everything may come, the last filter is read
    gate.allow.store(total, Ordering::Release);
    l.refresh();
    let began = Instant::now();
    let (asked, _) = l.orders();
    let mut last = shot(&l);
    let tail = |trail: &Vec<String>| format!("{:?}", &trail[trail.len().saturating_sub(12)..]);
    loop {
        l.poll();
        let now = shot(&l);
        if now.epoch != last.epoch {
            assert!(now.shown == asked, "seed {seed}: at the end epoch moved to an order nobody asked for");
        } else {
            assert!(now.rows == last.rows, "seed {seed}: rows moved, epoch did not");
        }
        in_order(&now, "at the end");
        last = now;
        if !l.busy() {
            l.poll();
            if !l.busy() {
                break;
            }
        }
        assert!(began.elapsed() < Duration::from_secs(30), "seed {seed} total {total} sync_limit {sync_limit}: does not settle; last calls {}", tail(&trail));
        sleep(Duration::from_micros(300));
    }
    let end = shot(&l);
    assert!(!l.loading(), "seed {seed}: still loading");
    assert!(end.shown == end.asked, "seed {seed} sync_limit {sync_limit}: settled in an order that was not asked for: {}", tail(&trail));
    let mut want: Vec<String> = (0..total)
        .filter(|&i| hidden || !step_hidden(i))
        .map(|i| step_name(i, total))
        .filter(|name| mask.is_none() || name.ends_with('1'))
        .collect();
    want.sort();
    let mut got: Vec<String> = end.rows.iter().map(|r| r.0.clone()).collect();
    got.sort();
    assert!(got == want, "seed {seed} sync_limit {sync_limit}: {} rows, {} expected: {}", got.len(), want.len(), tail(&trail));
    assert!(l.error().is_none());
    drop(l);
    idle(&engine);
}

#[test]
fn calls_in_any_order_keep_rows_and_order_together() {
    let limits = [0usize, 100, 300, 599, 600, 601, 4096];
    for seed in 1..=70u64 {
        let sync_limit = limits[(seed % limits.len() as u64) as usize];
        one_run(seed, 600, sync_limit, 80);
    }
}

/// The local provider under the scheme `spy`: it writes down which of its
/// calls a listing made, and with which `away`.
#[derive(Default)]
struct Spy {
    local: LocalProvider,
    calls: Mutex<Vec<String>>,
}

impl Spy {
    fn note(&self, call: String) {
        self.calls.lock().unwrap().push(call);
    }

    /// The calls so far, each kind once.
    fn kinds(&self) -> Vec<String> {
        let mut calls = self.calls.lock().unwrap().clone();
        calls.sort();
        calls.dedup();
        calls
    }

    fn local(path: &Text) -> Text {
        if cfg!(windows) {
            Text::from(path.to_string_lossy().replace('/', "\\").as_str())
        } else {
            path.clone()
        }
    }

    fn loc(t: &TempTree) -> Location {
        Location { scheme: "spy".to_string(), path: Text::from(t.root.to_string_lossy().replace('\\', "/").as_str()) }
    }
}

impl Provider for Spy {
    fn scheme(&self) -> &str {
        "spy"
    }
    fn caps(&self) -> Caps {
        self.local.caps()
    }
    fn list(&self, path: &Text, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.note("list".to_string());
        self.local.list(&Spy::local(path), ctl, sink)
    }
    fn list_checked(&self, path: &Text, away: &Allowed, ctl: &Control, sink: &mut dyn FnMut(Entry) -> Result<()>) -> Result<()> {
        self.note(format!("list_checked {}", away.pairs().len()));
        self.local.list_checked(&Spy::local(path), away, ctl, sink)
    }
    fn stat(&self, path: &Text, follow: bool, ctl: &Control) -> Result<Entry> {
        self.note("stat".to_string());
        self.local.stat(&Spy::local(path), follow, ctl)
    }
    fn stat_checked(&self, path: &Text, follow: bool, away: &Allowed, ctl: &Control) -> Result<Entry> {
        self.note(format!("stat_checked {}", away.pairs().len()));
        self.local.stat_checked(&Spy::local(path), follow, away, ctl)
    }
    fn open_read(&self, path: &Text, ctl: &Control) -> Result<Box<dyn Reader>> {
        self.note("open_read".to_string());
        self.local.open_read(&Spy::local(path), ctl)
    }
    fn watch_time(&self, path: &Text, ctl: &Control) -> Option<i128> {
        self.note("watch_time".to_string());
        self.local.watch_time(&Spy::local(path), ctl)
    }
    fn watch_time_checked(&self, path: &Text, away: &Allowed, ctl: &Control) -> Option<i128> {
        self.note(format!("watch_time_checked {}", away.pairs().len()));
        self.local.watch_time_checked(&Spy::local(path), away, ctl)
    }
}

/// Whatever a listing asks of its provider (the first scan, the look on
/// the timer, the scan after a change, a refresh), it asks with the links it
/// was opened with, and never by a call that has none to give.
#[test]
fn a_listing_asks_its_provider_with_the_links_it_was_opened_with() {
    for pairs in [0, 1] {
        let away = Allowed::new((0..pairs).map(|_| (Text::from("link"), Text::from("text"))));
        let t = TempTree::new("listing-spy");
        t.file("a", b"");
        let engine = Engine::new();
        let spy = Arc::new(Spy::default());
        engine.shared().register(spy.clone());
        let every = ListingOptions { check_every: Some(Duration::from_millis(10)), away, ..ListingOptions::default() };
        let l = engine.listing(&Spy::loc(&t), every).unwrap();
        settle(&l);
        let looks = || spy.calls.lock().unwrap().iter().filter(|c| c.starts_with("watch_time")).count();
        // (one look is the proof; a folder that is new is looked at
        // seldom, and a busy machine makes every look late)
        wait_for("no look on the timer", || {
            l.poll();
            looks() >= 1
        });
        t.file("b", b"");
        wait_for("the change is not seen", || {
            l.poll();
            names(&l).contains(&"b".to_string())
        });
        l.refresh();
        settle(&l);
        l.close();
        idle(&engine);
        assert_eq!(spy.kinds(), [format!("list_checked {pairs}"), format!("watch_time_checked {pairs}")]);
    }
}

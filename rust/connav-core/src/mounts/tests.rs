use super::*;

const AWAY: Option<Apart> = Some(Apart::Away(reason::SERVER));

/// A table out of `(number, the one it lies on, path, what it is)`; the device
/// is the number.
fn table(lines: &[(u64, u64, &str, Option<Apart>)]) -> Mounts {
    Mounts::of(lines.iter().map(|&(id, parent, point, what)| Line { id, parent, dev: id, point: Text::from(point), what }).collect())
}

fn far(mounts: &Mounts, path: &str) -> Option<String> {
    mounts.far(&Text::from(path)).map(|far| far.point.to_string_lossy())
}

/// The innermost mount a path goes through counts, whatever the order of the
/// lines, and a name that only begins alike does not.
#[test]
fn the_mount_a_path_leads_into() {
    let lines = [(1, 0, "/", None), (2, 1, "/net", AWAY), (3, 2, "/net/local", None), (4, 1, "/netx", None), (5, 1, "/proc", Some(Apart::Kernel))];
    let mut turned = lines;
    turned.reverse();
    for lines in [lines, turned] {
        let mounts = table(&lines);
        for (path, want) in [("/", None), ("/net", Some("/net")), ("/net/a/b", Some("/net")), ("/net/local", None), ("/net/local/a", None), ("/netx/a", None), ("/ne", None)] {
            assert_eq!(far(&mounts, path).as_deref(), want, "{path}");
        }
        assert!(mounts.any_away() && !mounts.is_blind());
        // for a question the way there counts
        let why = |path: &str| mounts.why(&Text::from(path));
        assert_eq!(["/net/a", "/net/local", "/net/local/a", "/netx", "/"].map(why), [Some(reason::SERVER), Some(reason::SERVER), Some(reason::SERVER), None, None]);
        assert_eq!(["/proc", "/proc/1", "/procs", "/net"].map(|p| mounts.in_kernel(&Text::from(p))), [true, true, false, false]);
        assert_eq!(["/net", "/net/a", "/netx", "/x"].map(|p| mounts.knows(&Text::from(p))), [true, false, true, false]);
        assert_eq!((mounts.at(&Text::from("/net")), mounts.at(&Text::from("/net/a"))), (AWAY, None));
    }
    // the whole machine is such a mount: every path lies in it
    assert_eq!(far(&table(&[(1, 0, "/", AWAY)]), "/a").as_deref(), Some("/"));
    assert!(!table(&[(1, 0, "/", None), (2, 1, "/home", None)]).any_away());
}

/// Of the mounts at one point the one on top counts: the one that lies on the
/// other, and not the one with the later line.
#[test]
fn the_mount_on_top_counts() {
    // an older mount that was moved on top of a newer one (MS_MOVE)
    let moved = table(&[(1, 0, "/", None), (20, 30, "/b", AWAY), (30, 1, "/b", None)]);
    let below = table(&[(1, 0, "/", None), (20, 1, "/b", AWAY), (30, 20, "/b", None)]);
    assert_eq!((far(&moved, "/b").as_deref(), far(&moved, "/b/x").as_deref()), (Some("/b"), Some("/b")));
    assert_eq!((far(&below, "/b"), far(&below, "/b/x")), (None, None));
    assert_eq!((moved.at(&Text::from("/b")), below.at(&Text::from("/b"))), (AWAY, None));
    assert_eq!((moved.why(&Text::from("/b/x")), below.why(&Text::from("/b/x"))), (Some(reason::SERVER), None));
    // three of them, and two that lie on one: then the one of another machine
    let three = table(&[(3, 2, "/b", AWAY), (1, 0, "/", None), (4, 3, "/b", None), (2, 1, "/b", AWAY)]);
    assert_eq!(far(&three, "/b"), None);
    for lines in [[(1, 0, "/", None), (2, 1, "/b", AWAY), (3, 1, "/b", None)], [(1, 0, "/", None), (3, 1, "/b", None), (2, 1, "/b", AWAY)]] {
        assert_eq!(far(&table(&lines), "/b").as_deref(), Some("/b"));
    }
}

/// A mount below another one that came later over a folder above it is not
/// what its path leads into any more; a rename still takes it along.
#[test]
fn a_covered_mount_does_not_count() {
    let mounts = table(&[(1, 0, "/", None), (2, 1, "/h/x", None), (3, 1, "/h", AWAY)]);
    assert_eq!(far(&mounts, "/h/x/f").as_deref(), Some("/h"));
    assert!(!mounts.knows(&Text::from("/h/x")));
    let turned = table(&[(1, 0, "/", None), (2, 1, "/h/x", AWAY), (3, 1, "/h", None)]);
    assert_eq!((far(&turned, "/h/x/f"), turned.why(&Text::from("/h/x"))), (None, None));
    assert_eq!(turned.away_below(&Text::from("/")), [Text::from("/h/x")]);
}

/// A root that has no line (chroot(2)): the mounts below it still count.
#[test]
fn a_table_without_the_root() {
    let mounts = table(&[(7, 3, "/a", AWAY), (8, 7, "/a/b", None), (9, 3, "/c", None)]);
    assert_eq!((far(&mounts, "/a/x").as_deref(), far(&mounts, "/a/b"), far(&mounts, "/c"), far(&mounts, "/d")), (Some("/a"), None, None, None));
}

/// What is held says itself which mount it is in, when its device is not the
/// one the path leads to by the table.
#[test]
fn what_is_held_is_judged_by_its_number() {
    let mounts = table(&[(1, 0, "/", None), (2, 1, "/a", None), (3, 1, "/b", AWAY)]);
    let held = |path: &str, dev: u64, id: Option<u64>| mounts.held(&Text::from(path), Some(dev), || id).map(|far| far.map(|far| far.point.to_string_lossy()));
    let b = || Ok(Some("/b".to_string()));
    // the table is right: the number is not asked
    assert_eq!(mounts.held(&Text::from("/a"), Some(2), || panic!("asked")), Ok(None));
    assert_eq!((held("/a", 3, Some(3)), held("/a", 99, Some(3))), (b(), b()));
    // a part of the file system with a device of its own
    assert_eq!(held("/b/sub", 99, Some(3)), b());
    assert_eq!(held("/a/sub", 99, Some(2)), Ok(None));
    // no line has the number; no number, and the device of a mount, and none
    assert_eq!((held("/a", 99, Some(50)), held("/a", 3, None), held("/a", 99, None)), (Err(()), b(), Err(())));
}

/// The table that is read again has the drives a search goes into by
/// themselves, as before.
#[test]
fn mounts_that_are_read_again() {
    let own = Text::from("/connav-own");
    let mut mounts = Mounts::read().with(vec![own.clone()]);
    for _ in 0..2 {
        assert_eq!(mounts.at(&own), Some(Apart::Own));
        #[cfg(any(target_os = "linux", target_os = "android"))]
        {
            // (it cannot be told that nothing changed)
            mounts.file = None;
        }
        mounts.refresh();
    }
    assert_eq!(mounts.stamp(), if cfg!(any(target_os = "linux", target_os = "android")) { 2 } else { 0 });
}

/// A line that came is there at the next question, without a word of the one
/// who asks; and the table is not read again when nothing changed.
#[cfg(unix)]
#[test]
fn the_table_is_as_it_is_now() {
    use crate::roots::lines::mounted;
    let t = crate::testutil::TempTree::new("mounts-now");
    t.dir("d/sub");
    let real = |rel: &str| Text::from_os(std::fs::canonicalize(t.native(rel)).unwrap().as_os_str());
    let table = Table::default();
    let ask = |rel: &str| table.now(|mounts| (mounts.why(&real(rel)), mounts.own.clone()));
    table.now(|mounts| mounts.own = vec![real("d")]);
    assert_eq!(ask("d/sub").0, None);
    let line = mounted(&t.native("d"), "nfs4");
    assert_eq!(ask("d/sub"), (Some(reason::SERVER), vec![real("d")]));
    // one in it, whose way goes through it, and one on top of it
    let inner = mounted(&t.native("d/sub"), "tmpfs");
    assert_eq!((ask("d/sub").0, table.now(|mounts| mounts.far(&real("d/sub")))), (Some(reason::SERVER), None));
    drop(inner);
    let top = mounted(&t.native("d"), "tmpfs");
    assert_eq!((ask("d/sub").0, table.now(|mounts| mounts.far(&real("d/sub")))), (None, None));
    drop((top, line));
    assert_eq!(ask("d/sub").0, None);
}

/// Every Linux has a table, and an empty one is none: there may be a mount of
/// another machine anywhere then.
#[cfg(any(target_os = "linux", target_os = "android"))]
#[test]
fn an_empty_table_is_no_table() {
    use crate::roots::lines::only;
    let mut mounts = Mounts::read();
    assert!(!mounts.is_blind());
    let place = Text::from("/usr");
    let empty = only("");
    mounts.refresh();
    assert_eq!((mounts.is_blind(), mounts.any_away(), mounts.why(&place)), (true, true, Some(reason::UNKNOWN)));
    assert_eq!((mounts.far(&place), mounts.held(&place, Some(1), || Some(1))), (None, Err(())));
    drop(empty);
    mounts.refresh();
    assert!(!mounts.is_blind());
}

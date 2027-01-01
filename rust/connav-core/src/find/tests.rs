use super::*;

/// What an entry is as a mount point, by the table as it is at the question,
/// and what is open, by what it says itself when its device is another.
#[cfg(unix)]
#[test]
fn an_entry_that_became_a_mount() {
    use crate::roots::lines::{mounted, only};
    use crate::sys::unix::faults::other_mount;
    let t = crate::testutil::TempTree::new("find-apart");
    t.dir("d/mount");
    t.dir("d/plain");
    t.file("d/file", b"");
    let ctl = Control::new();
    let dir = crate::local::LocalDir::open(&t.path("d"), false).unwrap();
    let entry = |name: &str| dir.stat(&Text::from(name), false, &ctl).unwrap();
    let at = At::of(&dir);
    let away = Some(Apart::Away(reason::SERVER));
    let unknown = Some(Apart::Away(reason::UNKNOWN));
    let mut mounts = Mounts::read();
    assert_eq!(at.apart(&mut mounts, &entry("mount")), None);
    let line = mounted(&t.native("d/mount"), "nfs4");
    assert_eq!((at.apart(&mut mounts, &entry("mount")), at.apart(&mut mounts, &entry("plain"))), (away, None));
    let opened = |mounts: &mut Mounts, name: &str| {
        let sub = dir.open_dir(&Text::from(name), false, &ctl).unwrap();
        at.opened(mounts, &dir, sub.identity().map(|id| id.0), || sub.mount_id(None))
    };
    // on the device of its folder nothing was crossed; on another one the
    // number of its mount says what it is, and one without a line is not known
    assert_eq!(opened(&mut mounts, "plain"), None);
    for (id, want) in [(Some(line.id()), away), (dir.mount_id(None), None), (Some(1 << 40), unknown), (None, unknown)] {
        let _other = other_mount(&t.native("d/plain"), 1 << 50, id);
        assert_eq!(opened(&mut mounts, "plain"), want, "{id:?}");
    }
    drop(line);
    // the path is not known: what may be a mount is left out, while there is
    // one of another machine
    let lost = At { path: None, dev: at.dev };
    let other = |name: &str| {
        let _other = other_mount(&t.native("d").join(name), 1 << 50, None);
        entry(name)
    };
    {
        let _table = only("30 1 0:30 / / rw - ext4 none rw\n31 30 0:31 / /far rw - nfs4 none rw\n");
        assert_eq!(lost.apart(&mut mounts, &entry("mount")), unknown);
        assert_eq!(lost.apart(&mut mounts, &other("file")), unknown);
        assert_eq!(lost.apart(&mut mounts, &entry("file")), None);
    }
    let _table = only("30 1 0:30 / / rw - ext4 none rw\n");
    assert_eq!(lost.apart(&mut mounts, &other("mount")), None);
}

#[test]
fn hex_bytes_as_a_user_types_them() {
    for text in ["deadBEEF", "de ad be ef", "0xde, 0xAD,0xbe 0XEF", "de:ad:be:ef", " d e a d b e e f "] {
        assert_eq!(hex_bytes(text).unwrap(), [0xDE, 0xAD, 0xBE, 0xEF], "{text}");
    }
    assert_eq!(hex_bytes("00 0x00").unwrap(), [0, 0]);
    for (text, detail) in [("ab c", "position 3: half a byte"), ("ab gx", "position 3: no hex digit"), ("", "no bytes"), (" , ", "no bytes"), ("0x", "no bytes")] {
        let e = hex_bytes(text).unwrap_err();
        assert_eq!((e.code.as_str(), e.detail.as_deref()), (pattern::INVALID_PATTERN, Some(detail)), "{text}");
    }
    assert_eq!(hex_bytes(&"ab".repeat(MAX_HEX)).unwrap().len(), MAX_HEX);
    assert_eq!(hex_bytes(&"ab".repeat(MAX_HEX + 1)).unwrap_err().code.as_str(), pattern::PATTERN_TOO_LARGE);
}

#[test]
fn options_of_a_search() {
    let text = |s: &str| Value::Text(Text::from(s));
    let mut q = Query::default();
    for (key, value) in [
        ("mask", text("*.txt")),
        ("contains", text("x")),
        ("search", text("regex")),
        ("case", Value::Bool(true)),
        ("words", Value::Bool(true)),
        ("encoding", text("cp1250")),
        ("skip_binary", Value::Bool(true)),
        ("every_line", Value::Bool(true)),
        ("size_min", Value::Int(1)),
        ("size_max", Value::Int(2)),
        ("mtime_min_ns", Value::Int(-3)),
        ("mtime_max_ns", Value::Int(4)),
        ("flags_set", Value::Int(4)),
        ("flags_clear", Value::Int(8)),
        ("folders", Value::Bool(false)),
        ("depth", Value::Int(0)),
        ("roots", Value::Bool(true)),
        ("max_results", Value::Int(7)),
    ] {
        assert_eq!(q.set(key, &value), Some(true), "{key}");
        assert_eq!(q.set(key, &Value::Float(1.0)), Some(false), "{key}");
        assert_eq!(q.set(key, &Value::None), Some(false), "{key}");
    }
    assert_eq!((q.mask.clone(), q.contains.clone(), q.search), (Some("*.txt".into()), Some("x".into()), Search::Regex));
    assert!(q.case && q.words && q.skip_binary && q.every_line && !q.folders && q.roots);
    assert_eq!((q.encoding, q.depth, q.max_results), (Encoding::Cp1250, Some(0), 7));
    let want = Filter { size_min: Some(1), size_max: Some(2), mtime_min_ns: Some(-3), mtime_max_ns: Some(4), flags_set: 4, flags_clear: 8, ..Filter::default() };
    assert_eq!(q.filter, want);
    assert_eq!(q.set("nosuch", &Value::None), None);
    for (key, value) in [
        ("search", text("glob")),
        ("encoding", text("utf-7")),
        ("size_min", Value::Int(-1)),
        ("depth", Value::Int(-1)),
        ("max_results", Value::Int(0)),
        ("max_results", Value::Int(MAX_KEPT as i128 + 1)),
        ("mtime_min_ns", Value::Int(i128::MAX)),
        ("flags_set", Value::Int(1 << 40)),
    ] {
        assert_eq!(q.set(key, &value), Some(false), "{key}");
    }
}

#[test]
fn a_search_that_cannot_be_is_known_before_it_starts() {
    let query = |contains: &str, search: Search| Query { contains: Some(Text::from(contains)), search, ..Query::default() };
    let code = |q: Query| check(&q).map_err(|e| (e.code.as_str().to_string(), e.detail.unwrap_or_default()));
    assert_eq!(code(query("a(b", Search::Regex)), Err(("invalid-pattern".into(), "position 1: unclosed group".into())));
    assert_eq!(code(query("a(b", Search::Plain)), Ok(()));
    assert_eq!(code(query("a\nb", Search::Plain)).unwrap_err().1.split(':').next(), Some("position 1"));
    assert_eq!(code(query("abc", Search::Hex)).unwrap_err().1, "position 2: half a byte");
    assert_eq!(code(query(r"(\w{1000}){1000}", Search::Regex)).unwrap_err().0, "pattern-too-large");
    assert_eq!(check(&Query { contains: Some(Text::from_code_points([0xD800])), ..Query::default() }).unwrap_err().code.as_str(), "invalid-pattern");
    assert_eq!(check(&Query { mask: Some(Text::from("[z-a]")), ..Query::default() }).unwrap_err().code, Code::InvalidMask);
    // nothing to look for in the files: only the names count
    assert!(query("", Search::Hex).needle().unwrap().is_none());
}

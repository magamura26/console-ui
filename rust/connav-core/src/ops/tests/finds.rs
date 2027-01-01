//! Tests of the job `find` (`find.rs`).

use super::*;
use crate::filter::Filter;
use crate::find::scan::{Encoding, BINARY_LOOK};
use crate::find::{Search, SEARCHED};
use crate::local::mark_away;
use crate::provider::HIDDEN;

/// The options of a search that is made here: `Query` with some fields set.
pub(super) fn asks(change: impl FnOnce(&mut Query)) -> Options {
    let mut o = Options::default();
    change(&mut o.find);
    o
}

pub(super) fn text_is(needle: &str) -> impl Fn(&mut Query) + '_ {
    move |q| q.contains = Some(Text::from(needle))
}

pub(super) fn masked(mask: &str) -> Options {
    asks(|q| q.mask = Some(Text::from(mask)))
}

/// The results of a search in `sources`, which must end as `done`: paths
/// below the test folder with `/`, for content matches with `:line`, sorted.
fn found(engine: &Engine, t: &TempTree, sources: &[&str], options: Options) -> Vec<String> {
    let id = engine.jobs.submit(spec(Kind::Find, t, sources, None, options)).expect("submit");
    let s = end(engine, id);
    assert_eq!((s.state, s.error), (State::Done, None));
    rows(engine, t, id)
}

pub(super) fn rows(engine: &Engine, t: &TempTree, id: u64) -> Vec<String> {
    let mut out: Vec<String> = engine.jobs.results(id, 0, usize::MAX).unwrap().iter().map(|row| shown(t, row)).collect();
    out.sort();
    out
}

fn shown(t: &TempTree, row: &[Value]) -> String {
    assert_eq!(row.len(), 9);
    let Value::Text(path) = &row[0] else { panic!("{row:?}") };
    let path = path.to_string_lossy().replace(&t.root.to_string_lossy(), "").replace('\\', "/");
    let path = path.trim_start_matches('/').to_string();
    match &row[4] {
        Value::Int(line) => format!("{path}:{line}"),
        _ => path,
    }
}

/// Files and folders of every kind the criteria ask for.
fn sample(tag: &str) -> TempTree {
    let t = TempTree::new(tag);
    t.dir("top/sub/deep/deeper");
    t.dir("top/empty.txt");
    t.file("top/a.txt", b"alpha\nBeta gamma\n");
    t.file("top/B.TXT", b"nothing");
    t.file("top/c.rs", b"fn beta() {}\nbeta\n");
    t.file("top/sub/a.bak", b"alphabet");
    t.file("top/sub/d.txt", &[b'x'; 5000]);
    t.file("top/sub/deep/e.txt", b"");
    t.file("top/sub/deep/deeper/f.txt", b"the alpha\r\nand the beta");
    t
}

#[test]
fn by_names() {
    let t = sample("find-names");
    let engine = Engine::new();
    assert_eq!(
        found(&engine, &t, &["top"], Options::default()),
        ["top/B.TXT", "top/a.txt", "top/c.rs", "top/empty.txt", "top/sub", "top/sub/a.bak", "top/sub/d.txt", "top/sub/deep", "top/sub/deep/deeper", "top/sub/deep/deeper/f.txt", "top/sub/deep/e.txt"]
    );
    let txt = ["top/B.TXT", "top/a.txt", "top/empty.txt", "top/sub/d.txt", "top/sub/deep/deeper/f.txt", "top/sub/deep/e.txt"];
    assert_eq!(found(&engine, &t, &["top"], masked("*.txt")), txt);
    assert_eq!(found(&engine, &t, &["top"], masked("*.txt|[a-e].*,empty*")), ["top/sub/deep/deeper/f.txt"]);
    let no_folders = asks(|q| (q.mask, q.folders) = (Some("*.txt".into()), false));
    assert_eq!(found(&engine, &t, &["top"], no_folders), txt.iter().copied().filter(|n| *n != "top/empty.txt").collect::<Vec<_>>());
    // how deep: 0 is the folder's own entries
    for (depth, want) in [(0, &txt[..3]), (1, &txt[..4]), (2, &["top/B.TXT", "top/a.txt", "top/empty.txt", "top/sub/d.txt", "top/sub/deep/e.txt"]), (3, &txt[..])] {
        assert_eq!(found(&engine, &t, &["top"], asks(|q| (q.mask, q.depth) = (Some("*.txt".into()), Some(depth)))), want, "{depth}");
    }
}

#[test]
fn by_size_time_and_attributes() {
    let t = sample("find-facts");
    t.file("top/.hidden", b"h");
    #[cfg(windows)]
    {
        let p = crate::local::LocalProvider::new();
        p.set_attrs(&t.path("top/.hidden"), &Attrs { win_attrs: Some(2), ..Attrs::default() }, false, &Control::new()).unwrap();
    }
    for (rel, day) in [("top/a.txt", 10), ("top/B.TXT", 20), ("top/c.rs", 30), ("top/sub/a.bak", 40)] {
        set_mtime(&t, rel, day * 86_400_000_000_000);
    }
    let engine = Engine::new();
    let by = |filter: Filter| found(&engine, &t, &["top"], asks(|q| q.filter = filter.clone()));
    // a folder has no size
    assert_eq!(by(Filter { size_min: Some(5000), ..Filter::default() }), ["top/sub/d.txt"]);
    assert_eq!(by(Filter { size_max: Some(1), ..Filter::default() }), ["top/.hidden", "top/sub/deep/e.txt"]);
    let day = |n: i128| Some(n * 86_400_000_000_000);
    assert_eq!(by(Filter { mtime_min_ns: day(20), mtime_max_ns: day(30), ..Filter::default() }), ["top/B.TXT", "top/c.rs"]);
    assert_eq!(by(Filter { mtime_max_ns: day(19), ..Filter::default() }), ["top/a.txt"]);
    assert_eq!(by(Filter { flags_set: HIDDEN, ..Filter::default() }), ["top/.hidden"]);
    let links = by(Filter { flags_clear: HIDDEN | DIR, size_max: Some(0), ..Filter::default() });
    assert_eq!(links, ["top/sub/deep/e.txt"]);
    // attributes come with the options every job has
    let options = if cfg!(windows) { opts(&[("attrs_set", Value::Int(2))]) } else { opts(&[("mode_set", Value::Int(0o400)), ("mask", word("a.*"))]) };
    let want = if cfg!(windows) { vec!["top/.hidden"] } else { vec!["top/a.txt", "top/sub/a.bak"] };
    assert_eq!(found(&engine, &t, &["top"], options), want);
}

#[test]
fn by_content() {
    let t = sample("find-content");
    let engine = Engine::new();
    let look = |change: &dyn Fn(&mut Query)| found(&engine, &t, &["top"], asks(|q| change(q)));
    assert_eq!(look(&text_is("beta")), ["top/a.txt:2", "top/c.rs:1", "top/sub/deep/deeper/f.txt:2"]);
    assert_eq!(look(&|q| (q.contains, q.case) = (Some("beta".into()), true)), ["top/c.rs:1", "top/sub/deep/deeper/f.txt:2"]);
    assert_eq!(look(&|q| (q.contains, q.every_line) = (Some("beta".into()), true)), ["top/a.txt:2", "top/c.rs:1", "top/c.rs:2", "top/sub/deep/deeper/f.txt:2"]);
    assert_eq!(look(&text_is("alpha")), ["top/a.txt:1", "top/sub/a.bak:1", "top/sub/deep/deeper/f.txt:1"]);
    assert_eq!(look(&|q| (q.contains, q.words) = (Some("alpha".into()), true)), ["top/a.txt:1", "top/sub/deep/deeper/f.txt:1"]);
    assert_eq!(look(&|q| (q.contains, q.search) = (Some(r"^b\w+ g|a$".into()), Search::Regex)), ["top/a.txt:1", "top/c.rs:2", "top/sub/deep/deeper/f.txt:1"]);
    assert_eq!(look(&|q| (q.contains, q.search) = (Some("61 0d0a 61".into()), Search::Hex)), ["top/sub/deep/deeper/f.txt"]);
    // with the other criteria
    assert_eq!(look(&|q| (q.contains, q.mask) = (Some("beta".into()), Some("*.rs".into()))), ["top/c.rs:1"]);
    assert_eq!(look(&|q| (q.contains, q.filter.size_max) = (Some("beta".into()), Some(18))), ["top/a.txt:2", "top/c.rs:1"]);
    // text that is empty: names only, folders too
    assert_eq!(look(&|q| (q.contains, q.mask) = (Some("".into()), Some("sub".into()))), ["top/sub"]);
}

/// The whole of one row: the entry as a listing has it, and the place.
#[test]
fn the_fields_of_a_result() {
    let t = TempTree::new("find-row");
    t.dir("d/sub");
    t.file("d/f", b"one\r\ntwo needles\r\n");
    set_mtime(&t, "d/f", 1_500_000_000_000_000_000);
    let engine = Engine::new();
    let row = |options: Options| {
        let s = done(&engine, spec(Kind::Find, &t, &["d"], None, options));
        let mut rows = engine.jobs.results(s.id, 0, 9).unwrap();
        assert_eq!((rows.len(), s.results, s.found), (1, 1, 1));
        rows.remove(0)
    };
    let int = Value::Int;
    let entry = [Value::Text(t.path("d/f")), int(0), int(18), int(1_500_000_000_000_000_000)];
    let got = row(asks(text_is("NEEDLE")));
    assert_eq!(got[..4], entry);
    assert_eq!(got[4..], [int(2), int(9), word("two needles"), int(4), int(6)]);
    let got = row(asks(|q| (q.contains, q.search) = (Some("6e 65".into()), Search::Hex)));
    // `ne` of "one", and nothing of a line
    assert_eq!(got[4..], [Value::None, int(1), Value::None, Value::None, Value::None]);
    let got = row(masked("f"));
    assert_eq!((&got[..4], &got[4..]), (&entry[..], &vec![Value::None; 5][..]));
    let got = row(masked("sub"));
    assert_eq!((&got[1], &got[2]), (&Value::from(DIR), &Value::None));
}

/// The match lies over the end of a block of the smallest size, in every
/// way there is.
#[test]
fn a_match_that_spans_two_blocks() {
    let t = TempTree::new("find-blocks");
    t.dir("d");
    let chunk = 4096;
    for before in chunk - 7..=chunk + 1 {
        let mut data = vec![b'.'; before];
        data.extend_from_slice(b"needle");
        data.resize(3 * chunk, b'.');
        t.file(&format!("d/{before}"), &data);
    }
    let engine = Engine::new();
    for (contains, search) in [("needle", Search::Plain), (r"n\w+e", Search::Regex), ("6e6565646c65", Search::Hex)] {
        let mut o = asks(|q| (q.contains, q.search) = (Some(contains.into()), search));
        o.chunk = chunk;
        let s = done(&engine, spec(Kind::Find, &t, &["d"], None, o));
        let mut got: Vec<(String, Value)> = engine.jobs.results(s.id, 0, 99).unwrap().iter().map(|r| (shown(&t, r)[2..6].to_string(), r[5].clone())).collect();
        got.sort_by(|a, b| a.0.cmp(&b.0));
        let want: Vec<(String, Value)> = (chunk - 7..=chunk + 1).map(|n| (n.to_string(), Value::from(n))).collect();
        assert_eq!(got, want, "{contains}");
    }
}

#[test]
fn encodings_and_binary_files() {
    let t = TempTree::new("find-encodings");
    t.dir("d");
    let wide = |mark: bool| -> Vec<u8> { mark.then_some(0xFEFF).into_iter().chain("Stra\u{df}e \u{159}\n".encode_utf16()).flat_map(u16::to_le_bytes).collect() };
    t.file("d/marked", &wide(true));
    t.file("d/bare", &wide(false));
    t.file("d/utf8", "Stra\u{df}e \u{159}".as_bytes());
    t.file("d/cp1250", b"Stra\xDFe \xF8");
    t.file("d/bin", b"\0\0Stra\xC3\x9Fe \xC5\x99");
    let mut late = vec![b'a'; BINARY_LOOK];
    late.extend_from_slice("\0Stra\u{df}e \u{159}".as_bytes());
    t.file("d/late", &late);
    let engine = Engine::new();
    let look = |encoding: Encoding, skip: bool| found(&engine, &t, &["d"], asks(|q| (q.contains, q.encoding, q.skip_binary) = (Some("STRA\u{df}E \u{158}".into()), encoding, skip)));
    assert_eq!(look(Encoding::Auto, false), ["d/bin:1", "d/late:1", "d/marked:1", "d/utf8:1"]);
    assert_eq!(look(Encoding::Auto, true), ["d/late:1", "d/marked:1", "d/utf8:1"]);
    assert_eq!(look(Encoding::Utf16Le, true), ["d/bare:1", "d/marked:1"]);
    assert_eq!(look(Encoding::Cp1250, true), ["d/cp1250:1"]);
}

/// A file and a folder that go away between the listing and the look at
/// them are lines of the log, and the search goes on.
#[test]
fn what_goes_away_during_the_search() {
    let t = TempTree::new("find-gone");
    for dir in ["d/a", "d/b", "d/c"] {
        t.dir(dir);
        t.file(&format!("{dir}/f"), b"needle");
        t.file(&format!("{dir}/g"), b"needle");
    }
    let engine = Engine::new();
    let (gone_file, gone_dir) = (t.path("d/a/f"), t.path("d/b"));
    let (file, dir) = (t.native("d/a/f"), t.native("d/b"));
    let job = seamed(spec(Kind::Find, &t, &["d"], None, asks(text_is("needle"))), move |_, point, path| {
        if point == "file" && *path == gone_file {
            fs::remove_file(&file).unwrap();
        } else if point == "enter" && *path == gone_dir {
            fs::remove_dir_all(&dir).unwrap();
        }
    });
    let s = done(&engine, job);
    assert_eq!(rows(&engine, &t, s.id), ["d/a/g:1", "d/c/f:1", "d/c/g:1"]);
    assert_eq!(log(&engine, s.id), ["not-found", "not-found"]);
    assert_eq!((s.counters.errors, s.counters.skipped), (0, 2));
    // a source that is not there at all
    let s = done(&engine, spec(Kind::Find, &t, &["nosuch", "d/c"], None, Options::default()));
    assert_eq!((rows(&engine, &t, s.id).len(), log(&engine, s.id)), (2, vec!["not-found".to_string()]));
}

/// A file that cannot be read is an error of the log; with `errors` =
/// `cancel` it ends the job. Nobody is asked.
#[test]
fn a_file_that_cannot_be_read() {
    let t = TempTree::new("find-closed");
    t.dir("d");
    t.file("d/f", b"needle");
    t.file("d/shut", b"needle");
    #[cfg(windows)]
    let _held = {
        use std::os::windows::fs::OpenOptionsExt;
        fs::OpenOptions::new().read(true).share_mode(0).open(t.native("d/shut")).unwrap()
    };
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if crate::sys::unix::euid() == 0 {
            return;
        }
        fs::set_permissions(t.native("d/shut"), fs::Permissions::from_mode(0)).unwrap();
    }
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, asks(text_is("needle"))));
    assert_eq!((rows(&engine, &t, s.id), s.counters.errors), (vec!["d/f:1".to_string()], 1));
    let mut o = asks(text_is("needle"));
    o.errors = OnError::Cancel;
    let id = engine.jobs.submit(spec(Kind::Find, &t, &["d"], None, o)).unwrap();
    let s = end(&engine, id);
    assert_eq!((s.state, s.error.and_then(|e| e.path)), (State::Failed, Some(t.path("d/shut"))));
}

#[test]
fn a_list_of_places() {
    let t = sample("find-places");
    let engine = Engine::new();
    // files and folders, as marked items are, one of them twice
    let sources = ["top/a.txt", "top/sub/deep", "top/a.txt", "top/c.rs"];
    assert_eq!(found(&engine, &t, &sources, masked("*.txt")), ["top/a.txt", "top/sub/deep/deeper/f.txt", "top/sub/deep/e.txt"]);
    assert_eq!(found(&engine, &t, &sources, asks(text_is("beta"))), ["top/a.txt:2", "top/c.rs:1", "top/sub/deep/deeper/f.txt:2"]);
    // a place in another place is searched once
    let s = done(&engine, spec(Kind::Find, &t, &["top/sub", "top"], None, masked("f.txt")));
    assert_eq!((rows(&engine, &t, s.id), log(&engine, s.id)), (vec!["top/sub/deep/deeper/f.txt".to_string()], vec![SEARCHED.to_string()]));
    // ... but further down when it was not searched as deep before
    let shallow = asks(|q| (q.mask, q.depth) = (Some("f.txt".into()), Some(1)));
    assert_eq!(found(&engine, &t, &["top", "top/sub/deep"], shallow), ["top/sub/deep/deeper/f.txt"]);
    // each folder once for the levels it was searched, and again when more
    // of them are asked for: `sub` first with no level below it, then with one
    let one = || asks(|q| (q.mask, q.depth) = (Some("*".into()), Some(1)));
    for (places, notes, want) in [
        (["top", "top/sub"], 0, vec!["top/sub/deep/deeper", "top/sub/deep/e.txt"]),
        (["top/sub", "top"], 1, vec!["top/sub/deep/deeper", "top/sub/deep/e.txt"]),
        (["top/sub/deep", "top/sub"], 1, vec!["top/sub/deep/deeper", "top/sub/deep/deeper/f.txt", "top/sub/deep/e.txt"]),
    ] {
        let s = done(&engine, spec(Kind::Find, &t, &places, None, one()));
        let deep: Vec<String> = rows(&engine, &t, s.id).into_iter().filter(|p| p.starts_with("top/sub/deep/")).collect();
        let mut once = deep.clone();
        once.dedup();
        assert_eq!((once, log(&engine, s.id)), (want.iter().map(|p| p.to_string()).collect(), vec![SEARCHED.to_string(); notes]), "{places:?}");
    }
    // the same folder at the same depth, by another way
    t.dir("other");
    t.file("other/far", b"");
    folder_link(&t, "other", "link");
    let s = done(&engine, spec(Kind::Find, &t, &["other", "link"], None, Options::default()));
    assert_eq!((rows(&engine, &t, s.id), log(&engine, s.id)), (vec!["other/far".to_string()], vec![SEARCHED.to_string()]));
    // no source, and a source with `roots`
    let none = spec(Kind::Find, &t, &[], None, Options::default());
    assert_eq!(engine.jobs.submit(none).unwrap_err().code, Code::InvalidArgument);
    let both = spec(Kind::Find, &t, &["top"], None, asks(|q| q.roots = true));
    assert_eq!(engine.jobs.submit(both).unwrap_err().code, Code::InvalidArgument);
    let e = engine.jobs.submit(spec(Kind::Find, &t, &["top"], None, asks(|q| (q.contains, q.search) = (Some("a(".into()), Search::Regex)))).unwrap_err();
    assert_eq!((e.code.as_str(), e.detail.as_deref()), ("invalid-pattern", Some("position 1: unclosed group")));
}

/// Over all roots: the drives of this machine, one level deep here.
#[test]
fn all_roots() {
    let t = TempTree::new("find-roots");
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Find, &t, &[], None, asks(|q| (q.roots, q.depth, q.max_results) = (true, Some(0), 100_000))));
    assert!(s.found > 0);
    let mut from: Vec<Text> = engine.jobs.results(s.id, 0, usize::MAX).unwrap().iter().map(|r| match &r[0] {
        Value::Text(path) => Location::local(path).unwrap().parent().unwrap().path,
        other => panic!("{other:?}"),
    }).collect();
    from.sort();
    from.dedup();
    let roots = engine.roots(false, &[]);
    for path in from {
        let root = roots.iter().find(|r| r.location.path == path).expect("a root");
        assert_ne!(root.kind, "network");
    }
}

/// More than is kept: the first are kept and all are counted.
#[test]
fn results_are_bounded() {
    let t = TempTree::new("find-many");
    t.dir("d");
    let lines = "needle\n".repeat(3000);
    for i in 0..4 {
        t.file(&format!("d/{i}"), lines.as_bytes());
    }
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, asks(|q| (q.contains, q.every_line, q.max_results) = (Some("needle".into()), true, 50))));
    assert_eq!((s.results, s.found), (50, 12_000));
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, asks(|q| (q.contains, q.every_line) = (Some("needle".into()), true))));
    assert_eq!((s.results, s.found), (crate::jobs::RESULT_KEEP as u64, 12_000));
    let c = s.counters;
    assert_eq!((c.files_done, c.bytes_done), (4, 4 * lines.len() as u64));
    // entries that are results by their names, and other jobs, count too
    for most in [1, 3, 4, 5, 6] {
        let s = done(&engine, spec(Kind::Find, &t, &["d"], None, asks(|q| q.max_results = most)));
        assert_eq!((s.results, s.found), (most.min(4) as u64, 4), "{most}");
    }
    let s = done(&engine, spec(Kind::Checksum, &t, &["d/0", "d/1"], None, Options::default()));
    assert_eq!((s.results, s.found), (2, 2));
}

/// A file of sums is written only when there is a sum in it; one that is
/// there stays else.
#[test]
fn no_file_of_sums_without_a_sum() {
    let t = TempTree::new("sums-none");
    t.dir("empty/sub");
    t.dir("d");
    t.file("d/f", b"x");
    let engine = Engine::new();
    let notes = |sources: &[&str], to: &str, exists: bool| {
        if exists {
            t.file(to, b"old");
        }
        let options = Options { errors: OnError::Skip, ..Options::default() };
        let id = engine.jobs.submit(spec(Kind::Checksum, &t, sources, Some(to), options)).unwrap();
        assert_eq!(end(&engine, id).state, State::Done);
        let lines = engine.jobs.log(id, 0, 9).unwrap();
        (lines.iter().filter(|l| l.kind == LogKind::Note).map(|l| (l.code.to_string(), l.path.clone())).collect::<Vec<_>>(), lines.len())
    };
    // (the text of a path as the log has it)
    let said = |to: &str| vec![("nothing-summed".to_string(), loc(&t, to).to_text())];
    for (sources, lines) in [(&["empty"][..], 1), (&["gone"], 2), (&["empty", "gone"], 2)] {
        assert_eq!(notes(sources, "new", false), (said("new"), lines), "{sources:?}");
        assert!(!t.native("new").exists());
        assert_eq!(notes(sources, "sums", true), (said("sums"), lines), "{sources:?}");
        assert_eq!(t.read("sums"), b"old");
    }
    assert_eq!(notes(&["gone", "d"], "sums", true), (vec![], 1));
    assert!(t.read("sums").ends_with(b" *d/f\n"));
    // and nothing is left beside it
    let mut names: Vec<_> = fs::read_dir(t.native("")).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
    names.sort();
    assert_eq!(names, ["d", "empty", "sums"]);
}

/// The results are there while the search goes on, and it can be stopped
/// and paused in the middle of a file.
#[test]
fn results_come_as_they_are_found() {
    let t = TempTree::new("find-stream");
    t.dir("d");
    let mut data = b"needle\n".to_vec();
    data.resize(100_000, b'x');
    t.file("d/big", &data);
    let engine = Engine::new();
    let mut o = asks(|q| (q.contains, q.every_line) = (Some("needle".into()), true));
    o.chunk = 4096;
    let reads = Arc::new(AtomicUsize::new(0));
    let count = reads.clone();
    let job = seamed(spec(Kind::Find, &t, &["d"], None, o), move |job, point, path| {
        if point == "read" && path.to_string_lossy().ends_with("big") && count.fetch_add(1, Ordering::SeqCst) == 2 {
            job.pause_now();
        }
    });
    let id = engine.jobs.submit(job).unwrap();
    state_is(&engine, id, State::Paused);
    assert_eq!(rows(&engine, &t, id), ["d/big:1"]);
    assert!(engine.jobs.cancel(id));
    let s = end(&engine, id);
    assert_eq!((s.state, s.results), (State::Cancelled, 1));
    assert!(reads.load(Ordering::SeqCst) < 25);
}

#[test]
fn links_are_followed_only_when_asked() {
    let t = sample("find-links");
    t.dir("other/in");
    t.file("other/in/far.txt", b"beta");
    folder_link(&t, "other", "top/link.txt");
    folder_link(&t, "top", "top/sub/up");
    let engine = Engine::new();
    // the link is an entry with a name, and nothing behind it is seen
    let names = found(&engine, &t, &["top"], masked("*.txt"));
    assert!(names.contains(&"top/link.txt".to_string()) && !names.iter().any(|n| n.contains("far")), "{names:?}");
    assert_eq!(found(&engine, &t, &["top"], masked("f*.txt")), ["top/sub/deep/deeper/f.txt"]);
    // followed: what is behind it, and the circle ends
    let mut o = masked("f*.txt");
    o.follow_links = true;
    let s = done(&engine, spec(Kind::Find, &t, &["top"], None, o));
    assert_eq!(rows(&engine, &t, s.id), ["top/link.txt/in/far.txt", "top/sub/deep/deeper/f.txt"]);
    assert_eq!(log(&engine, s.id), [SEARCHED]);
    let mut o = asks(text_is("beta"));
    o.follow_links = true;
    assert_eq!(found(&engine, &t, &["top"], o), ["top/a.txt:2", "top/c.rs:1", "top/link.txt/in/far.txt:1", "top/sub/deep/deeper/f.txt:2"]);
    // a source that is a link is one the user named
    assert_eq!(found(&engine, &t, &["top/link.txt"], masked("far*")), ["top/link.txt/in/far.txt"]);
}

/// Links to files (on Windows only where this user may make them).
#[test]
fn a_link_to_a_file() {
    let t = TempTree::new("find-filelink");
    t.dir("d");
    t.file("far", b"needle");
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native("far"), t.native("d/link")).unwrap();
    #[cfg(windows)]
    if std::os::windows::fs::symlink_file(t.native("far"), t.native("d/link")).is_err() {
        eprintln!("symbolic links are not permitted here: not tested");
        return;
    }
    let engine = Engine::new();
    assert!(found(&engine, &t, &["d"], asks(text_is("needle"))).is_empty());
    let mut o = asks(text_is("needle"));
    o.follow_links = true;
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, o));
    assert_eq!(rows(&engine, &t, s.id), ["d/link:1"]);
    let row = engine.jobs.results(s.id, 0, 1).unwrap().remove(0);
    assert_eq!((&row[1], &row[2]), (&Value::from(LINK), &Value::Int(6)));
    // the file itself, named through the link
    assert_eq!(found(&engine, &t, &["d/link"], asks(text_is("needle"))), ["d/link:1"]);
}

/// A file that becomes a link between the look at it and the reading is not
/// read through, also not when links are followed: it was none when it was
/// asked where it leads.
#[test]
fn a_file_swapped_for_a_link() {
    let t = TempTree::new("find-swapfile");
    t.dir("d");
    t.file("d/f", b"plain");
    t.file("far", b"needle");
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native("far"), t.native("link")).unwrap();
    #[cfg(windows)]
    if std::os::windows::fs::symlink_file(t.native("far"), t.native("link")).is_err() {
        eprintln!("symbolic links are not permitted here: not tested");
        return;
    }
    let engine = Engine::new();
    for follow in [false, true] {
        let (file, link, aside) = (t.native("d/f"), t.native("link"), t.native("aside"));
        let mut o = asks(text_is("needle"));
        o.follow_links = follow;
        let s = done(&engine, seamed(spec(Kind::Find, &t, &["d"], None, o), move |_, point, _| {
            if point == "file" {
                fs::rename(&file, &aside).unwrap();
                fs::rename(&link, &file).unwrap();
            }
        }));
        assert!(rows(&engine, &t, s.id).is_empty(), "{follow}");
        assert_eq!(s.counters.errors, 1, "{follow}: {:?}", log(&engine, s.id));
        fs::rename(t.native("d/f"), t.native("link")).unwrap();
        fs::rename(t.native("aside"), t.native("d/f")).unwrap();
    }
}

/// The place away is a marked folder. A link below the scope that leads
/// into it is entered with its pair when links are followed, and never
/// else; so is a source.
#[test]
fn a_link_that_leads_away_is_not_entered() {
    let t = TempTree::new("find-away");
    t.dir("away/in");
    t.file("away/in/far", b"needle");
    t.dir("here/sub");
    t.file("here/near", b"needle");
    folder_link(&t, "away", "here/sub/link");
    folder_link(&t, "away/in", "here/deep");
    let _mark = mark_away(&t.native("away"));
    let engine = Engine::new();
    let deep = pairs(&t, &["here/deep"]);
    for follow in [false, true] {
        for contains in [false, true] {
            for away in [false, true] {
                let mut o = Options { away: if away { deep.clone() } else { Allowed::none() }, ..Options::default() };
                if contains {
                    o.find.contains = Some("needle".into());
                }
                o.follow_links = follow;
                let s = done(&engine, spec(Kind::Find, &t, &["here"], None, o));
                let rows = rows(&engine, &t, s.id);
                let through = follow && away;
                assert_eq!(rows.iter().any(|r| r.contains("far")), through, "{follow} {contains} {away}: {rows:?}");
                let mut want: Vec<&str> = if contains { vec!["here/near:1"] } else { vec!["here/deep", "here/near", "here/sub", "here/sub/link"] };
                want.extend(through.then_some(if contains { "here/deep/far:1" } else { "here/deep/far" }));
                want.sort();
                assert_eq!(rows, want);
                assert_eq!(log(&engine, s.id), vec![NETWORK_LINK; if !follow { 0 } else if away { 1 } else { 2 }], "{follow} {contains} {away}");
            }
        }
    }
    // as a source: only with its pair
    for (source, far) in [("here/deep", "here/deep/far"), ("here/sub/link", "here/sub/link/in/far")] {
        let s = done(&engine, spec(Kind::Find, &t, &[source], None, masked("far")));
        assert_eq!((s.found, log(&engine, s.id)), (0, vec![NETWORK_LINK.to_string()]), "{source}");
        assert_eq!(found(&engine, &t, &[source], Options { away: pairs(&t, &[source]), ..masked("far") }), [far]);
    }
    let s = done(&engine, spec(Kind::Find, &t, &["here/deep/far"], None, Options::default()));
    assert_eq!((s.found, log(&engine, s.id)), (0, vec![NETWORK_LINK.to_string()]));
    assert_eq!(found(&engine, &t, &["here/deep/far"], Options { away: deep, ..Options::default() }), ["here/deep/far"]);
}

/// The job with a count of what it does in the folder `mark` or below it, by
/// the true path of what it has in hand: a folder it goes into or lists, a
/// file it opens or reads.
#[cfg(unix)]
fn watched(job: Spec, mark: std::path::PathBuf) -> (Spec, Arc<AtomicUsize>) {
    let count = Arc::new(AtomicUsize::new(0));
    let seen = count.clone();
    let mark = fs::canonicalize(mark).unwrap();
    let before = job.seam.clone();
    let job = seamed(job, move |job, point, path| {
        if let Some(before) = &before {
            before(job, point, path);
        }
        let real = path.to_os().map(fs::canonicalize);
        if matches!(point, "enter" | "folder" | "file" | "read") && matches!(real, Ok(Ok(p)) if p.starts_with(&mark)) {
            seen.fetch_add(1, Ordering::SeqCst);
        }
    });
    (job, count)
}

/// The mounts of the tests below: in `d/in` one of another machine, one of the
/// kernel, one of this machine, and a file that is a mount of another one.
#[cfg(unix)]
fn mounted_below(t: &TempTree) -> Vec<crate::roots::lines::Line> {
    use crate::roots::lines::mounted;
    for name in ["away", "kernel", "tmp", "plain"] {
        t.dir(&format!("d/in/{name}/sub"));
        t.file(&format!("d/in/{name}/sub/f"), b"needle");
    }
    t.file("d/in/plain/far", b"needle");
    // links to the folder two levels above the mounts, and to the one above them
    folder_link(t, "d", "to-d");
    folder_link(t, "d/in", "to-in");
    t.dir("by");
    folder_link(t, "d", "by/link");
    [("d/in/away", "nfs4"), ("d/in/kernel", "proc"), ("d/in/tmp", "tmpfs"), ("d/in/plain/far", "cifs")].map(|(rel, fs)| mounted(&t.native(rel), fs)).into()
}

/// A mount below a source is not entered when it is one of another machine
/// (with a line in the log) or a table of the kernel, whatever way the source
/// is spelled: right, by a link to the folder above the mount, by one two
/// levels up, and by a link that is followed below the source. A source that
/// is a mount is entered.
#[cfg(unix)]
#[test]
fn mounts_below_a_source() {
    let t = TempTree::new("find-mounts");
    let _lines = mounted_below(&t);
    let engine = Engine::new();
    for (source, base, follow) in [
        ("d", "d/in", false),
        ("d/in", "d/in", false),
        ("to-d", "to-d/in", false),
        ("to-d/in", "to-d/in", false),
        ("to-in", "to-in", false),
        ("by", "by/link/in", true),
        ("d", "d/in", true),
        ("to-d", "to-d/in", true),
    ] {
        for contains in [false, true] {
            let what = format!("{source} {follow} {contains}");
            let o = asks(|q| if contains { text_is("needle")(q) } else { q.mask = Some(Text::from("f;far")) });
            let o = Options { follow_links: follow, ..o };
            let (job, count) = watched(spec(Kind::Find, &t, &[source], None, o), t.native("d/in/away"));
            let (job, kernel) = watched(job, t.native("d/in/kernel"));
            let (job, file) = watched(job, t.native("d/in/plain/far"));
            let s = done(&engine, job);
            let line = if contains { ":1" } else { "" };
            // (the file that is a mount is a result by its name and is not read)
            let mut want: Vec<String> = ["plain/sub/f", "tmp/sub/f"].map(|r| format!("{base}/{r}{line}")).into();
            if !contains {
                want.insert(0, format!("{base}/plain/far"));
            }
            assert_eq!(rows(&engine, &t, s.id), want, "{what}");
            let lines = engine.jobs.log(s.id, 0, 9).unwrap();
            let mut said: Vec<_> = lines.iter().map(|l| (l.kind.as_str(), l.code.as_str(), l.path.clone(), l.reason)).collect();
            said.sort_by_key(|l| l.2.clone());
            let mut left = vec![("left-out", NETWORK_LINK, t.path(&format!("{base}/away")), Some("server"))];
            if contains {
                left.push(("left-out", NETWORK_LINK, t.path(&format!("{base}/plain/far")), Some("server")));
            }
            assert_eq!(said, left, "{what}");
            assert_eq!([count, kernel, file].map(|n| n.load(Ordering::SeqCst)), [0; 3], "{what}");
        }
    }
    // the user named the mount, or a folder in it
    for source in ["d/in/away", "d/in/away/sub", "d/in/kernel"] {
        let (job, count) = watched(spec(Kind::Find, &t, &[source], None, masked("f")), t.native(source));
        assert_eq!(done(&engine, job).found, 1, "{source}");
        assert!(count.load(Ordering::SeqCst) > 0, "{source}: the count does not count");
    }
}

/// A link that is followed below a source and ends in a mount: one of another
/// machine is left out without the pair of the link, and gone into with it; a
/// table of the kernel is passed without a word.
#[cfg(unix)]
#[test]
fn a_followed_link_to_a_mount() {
    let t = TempTree::new("find-mount-link");
    let _lines = mounted_below(&t);
    t.dir("s");
    folder_link(&t, "d/in/away", "s/away");
    folder_link(&t, "to-in/away/sub", "s/below");
    folder_link(&t, "d/in/kernel", "s/kernel");
    folder_link(&t, "to-in/kernel/sub", "s/process");
    folder_link(&t, "d/in/tmp", "s/tmp");
    let engine = Engine::new();
    let search = |away: Allowed| {
        let o = Options { follow_links: true, away, ..masked("f") };
        let (job, count) = watched(spec(Kind::Find, &t, &["s"], None, o), t.native("d/in/away"));
        let s = done(&engine, job);
        let mut links: Vec<_> = engine.jobs.log(s.id, 0, 9).unwrap().into_iter().map(|l| (l.code, l.link.map(|l| l.0))).collect();
        links.sort();
        (rows(&engine, &t, s.id), links, count.load(Ordering::SeqCst))
    };
    let left = |rel: &str| (NETWORK_LINK.to_string(), Some(t.path(rel)));
    assert_eq!(search(Allowed::none()), (vec!["s/tmp/sub/f".to_string()], vec![left("s/away"), left("s/below")], 0));
    // from a folder that is in such a table itself it is a link like any other
    t.dir("d/in/kernel/a");
    folder_link(&t, "d/in/kernel/sub", "d/in/kernel/a/l");
    let o = Options { follow_links: true, ..masked("f") };
    assert_eq!(found(&engine, &t, &["d/in/kernel/a"], o), ["d/in/kernel/a/l/f"]);
    let (rows, links, count) = search(pairs(&t, &["s/away"]));
    assert_eq!((rows, links), (vec!["s/away/sub/f".to_string(), "s/tmp/sub/f".to_string()], vec![left("s/below")]));
    assert!(count > 0);
}

/// The system does not tell where a folder is: no folder below it is entered
/// while there is a mount of another machine, which one of them may be.
#[cfg(unix)]
#[test]
fn a_folder_whose_path_is_not_known() {
    let t = TempTree::new("find-nameless");
    let _lines = mounted_below(&t);
    t.file("d/in/f", b"needle");
    let _fault = crate::sys::unix::faults::nameless(&t.native("d/in"));
    let engine = Engine::new();
    for contains in [false, true] {
        let o = asks(|q| if contains { text_is("needle")(q) } else { q.mask = Some(Text::from("f")) });
        let (job, count) = watched(spec(Kind::Find, &t, &["d"], None, o), t.native("d/in/away"));
        let s = done(&engine, job);
        // (the file is one of the folder's own device)
        assert_eq!(rows(&engine, &t, s.id), [if contains { "d/in/f:1" } else { "d/in/f" }]);
        let lines = engine.jobs.log(s.id, 0, 9).unwrap();
        let mut said: Vec<_> = lines.iter().map(|l| (l.kind.as_str(), l.code.as_str(), l.path.clone(), l.reason)).collect();
        said.sort_by_key(|l| l.2.clone());
        let left = ["away", "kernel", "plain", "tmp"].map(|name| ("left-out", NETWORK_LINK, t.path(&format!("d/in/{name}")), Some("unknown")));
        assert_eq!((said, count.load(Ordering::SeqCst)), (left.into(), 0));
    }
}

/// A search over all roots goes into a drive that is mounted below another
/// one as itself, and not from above, by its folder or by a link to it.
#[cfg(unix)]
#[test]
fn a_drive_below_a_drive_is_searched_once() {
    let t = TempTree::new("find-roots");
    t.dir("own");
    let name = format!("connav-own-{}", std::process::id());
    t.file(&format!("own/{name}"), b"");
    folder_link(&t, "own", "a-link");
    folder_link(&t, "own", "z-link");
    let _line = crate::roots::lines::mounted(&t.native("own"), "ext4");
    let engine = Engine::new();
    // (as deep as the folder of the test, and no deeper)
    let depth = t.root.to_string_lossy().matches('/').count() as u32 + 1;
    for follow in [false, true] {
        let mut o = asks(|q| q.mask = Some(Text::from(name.as_str())));
        (o.find.roots, o.find.depth) = (true, Some(depth));
        (o.follow_links, o.errors) = (follow, OnError::Skip);
        let s = done(&engine, spec(Kind::Find, &t, &[], None, o));
        assert_eq!(rows(&engine, &t, s.id), [format!("own/{name}")], "{follow}");
    }
}

/// A folder that becomes a link between the listing and the moment it is
/// entered is not entered.
#[test]
fn a_folder_swapped_for_a_link() {
    let t = TempTree::new("find-swap");
    t.dir("d/sub");
    t.dir("far");
    t.file("far/secret", b"needle");
    folder_link(&t, "far", "link");
    let engine = Engine::new();
    for follow in [false, true] {
        let (at, sub, link, aside) = (t.path("d/sub"), t.native("d/sub"), t.native("link"), t.native("aside"));
        let mut o = Options::default();
        o.follow_links = follow;
        let job = seamed(spec(Kind::Find, &t, &["d"], None, o), move |_, point, path| {
            if point == "enter" && *path == at {
                fs::rename(&sub, &aside).unwrap();
                fs::rename(&link, &sub).unwrap();
            }
        });
        let s = done(&engine, job);
        assert_eq!((rows(&engine, &t, s.id), log(&engine, s.id)), (vec!["d/sub".to_string()], vec!["not-a-directory".to_string()]), "{follow}");
        fs::rename(t.native("d/sub"), t.native("link")).unwrap();
        fs::rename(t.native("aside"), t.native("d/sub")).unwrap();
    }
}

/// Windows, with the system's own count: a link that names a pipe of this
/// process is met in both modes, and named as a source, and the pipe is not
/// opened.
#[cfg(windows)]
#[test]
fn nothing_a_search_does_opens_what_a_link_names() {
    use crate::sys::windows::{create_raw_junction, PipeTrap};
    let trap = PipeTrap::new().unwrap();
    let t = TempTree::new("find-pipe");
    t.dir("d/sub");
    t.file("d/near", b"needle");
    create_raw_junction(&trap.native(), &t.native("d/sub/junction")).unwrap();
    let mut links = vec!["junction"];
    let symbolic = std::os::windows::fs::symlink_dir(trap.text(), t.native("d/sub/symlink")).is_ok();
    if symbolic {
        std::os::windows::fs::symlink_file(trap.text(), t.native("d/sub/filelink")).unwrap();
        links.extend(["symlink", "filelink"]);
    } else {
        eprintln!("symbolic links are not permitted here: the test has no proof that the pipe counts");
    }
    assert_eq!(trap.tries(), 0, "making the links opened the pipe");
    let engine = Engine::new();
    for follow in [false, true] {
        for contains in [false, true] {
            let mut o = Options::default();
            if contains {
                o.find.contains = Some("needle".into());
            }
            o.follow_links = follow;
            let s = done(&engine, spec(Kind::Find, &t, &["d"], None, o));
            assert_eq!(s.found, if contains { 1 } else { 2 + links.len() as u64 }, "{follow} {contains}");
            assert_eq!(log(&engine, s.id), vec![NETWORK_LINK; if follow { links.len() } else { 0 }], "{follow} {contains}");
            assert_eq!(trap.tries(), 0, "{follow} {contains}: the search opened the pipe");
        }
    }
    for link in &links {
        for rel in [format!("d/sub/{link}"), format!("d/sub/{link}/below")] {
            let s = done(&engine, spec(Kind::Find, &t, &[&rel], None, asks(text_is("x"))));
            assert_eq!(log(&engine, s.id), [NETWORK_LINK], "{rel}");
        }
    }
    assert_eq!(trap.tries(), 0, "a source opened the pipe");
    if symbolic {
        // the pipe does count a call that follows
        let _ = fs::metadata(t.native("d/sub/filelink"));
        assert_eq!(trap.tries(), 1, "the pipe did not see the system follow the link");
    }
}

#[test]
fn a_tree_that_is_too_deep() {
    let t = TempTree::new("find-deep");
    let mut dir = t.native("d");
    fs::create_dir(&dir).unwrap();
    for _ in 0..MAX_DEPTH + 3 {
        dir.push("x");
        fs::create_dir(&dir).unwrap();
    }
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, Options::default()));
    assert_eq!((s.found, log(&engine, s.id)), (MAX_DEPTH as u64 + 1, vec!["limit".to_string()]));
    // a depth that was asked for is no error
    let s = done(&engine, spec(Kind::Find, &t, &["d"], None, asks(|q| q.depth = Some(5))));
    assert_eq!((s.found, log(&engine, s.id).len()), (6, 0));
}

#[test]
fn inside_an_archive() {
    use crate::archive::tests::{inside, zip_of, zm};
    let t = TempTree::new("find-zip");
    t.file("a.zip", &zip_of(&[zm("top.txt", b"needle"), zm("sub/in.txt", b"x\nneedle"), zm("sub/no.txt", b"x")]));
    let engine = Engine::new();
    let find = |at: Location, options: Options| {
        let s = done(&engine, Spec::new(Kind::Find, vec![at], None, options));
        let mut got: Vec<Text> = engine.jobs.results(s.id, 0, 99).unwrap().into_iter().map(|r| match &r[0] {
            Value::Text(t) => t.clone(),
            other => panic!("{other:?}"),
        }).collect();
        got.sort();
        got
    };
    let member = |name: &str| inside(&t, "a.zip", name).to_text();
    assert_eq!(find(inside(&t, "a.zip", ""), asks(text_is("needle"))), [member("sub/in.txt"), member("top.txt")]);
    assert_eq!(find(inside(&t, "a.zip", "sub"), masked("*.txt")), [member("sub/in.txt"), member("sub/no.txt")]);
    assert_eq!(find(inside(&t, "a.zip", "sub/in.txt"), asks(text_is("needle"))), [member("sub/in.txt")]);
}

/// Unix: a pipe is a name and is never opened.
#[cfg(unix)]
#[test]
fn a_pipe_is_not_read() {
    let t = TempTree::new("find-fifo");
    t.dir("d");
    assert!(std::process::Command::new("mkfifo").arg(t.native("d/pipe")).status().unwrap().success());
    let engine = Engine::new();
    assert_eq!(found(&engine, &t, &["d"], Options::default()), ["d/pipe"]);
    let s = done(&engine, spec(Kind::Find, &t, &["d", "d/pipe"], None, asks(text_is("x"))));
    assert_eq!((rows(&engine, &t, s.id), log(&engine, s.id)), (vec![], vec![]));
}

/// Bytes have a place in the file; the line and the places in it are no
/// numbers there.
#[test]
fn a_hit_of_bytes_has_no_line() {
    let t = TempTree::new("find-hexrow");
    t.file("f", b"one\ntwo needle");
    let engine = Engine::new();
    let of = |search: Search, needle: &str| {
        let s = done(&engine, spec(Kind::Find, &t, &["f"], None, asks(|q| (q.contains, q.search) = (Some(needle.into()), search))));
        engine.jobs.results(s.id, 0, 9).unwrap().remove(0)[4..].to_vec()
    };
    assert_eq!(of(Search::Hex, "6e 65 65"), [Value::None, Value::Int(8), Value::None, Value::None, Value::None]);
    assert_eq!(of(Search::Plain, "nee"), [Value::Int(2), Value::Int(8), Value::Text("two needle".into()), Value::Int(4), Value::Int(3)]);
}

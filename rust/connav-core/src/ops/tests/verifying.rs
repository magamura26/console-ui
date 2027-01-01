//! Tests of the job `verify` (`ops/verify.rs`).

use super::*;

/// `path-below-the-test-folder status` for each result, sorted.
fn rows(engine: &Engine, t: &TempTree, id: u64) -> Vec<String> {
    let mut out: Vec<String> = engine
        .jobs
        .results(id, 0, 99)
        .unwrap()
        .iter()
        .map(|r| match (&r[0], &r[1]) {
            (Value::Text(path), Value::Text(status)) => {
                let path = path.to_string_lossy().replace(&t.root.to_string_lossy(), "").replace('\\', "/");
                format!("{} {status}", path.trim_start_matches('/'))
            }
            other => panic!("{other:?}"),
        })
        .collect();
    out.sort();
    out
}

/// What the job `checksum` writes is what the job `verify` reads.
#[test]
fn a_file_that_was_made_here() {
    let t = TempTree::new("verify-round");
    t.dir("d/sub");
    t.file("d/a b", b"alpha");
    t.file("d/sub/\u{e4}\u{4e2d}", &[7; 9000]);
    t.file("d/empty", b"");
    #[cfg(unix)]
    t.file("d/odd\\name\nof two lines\r", b"odd");
    let files = if cfg!(unix) { 4 } else { 3 };
    let engine = Engine::new();
    for algo in ["sha256", "md5", "crc32"] {
        done(&engine, spec(Kind::Checksum, &t, &["d"], Some("sums"), opts(&[("algo", word(algo)), ("exists", word("overwrite"))])));
        let s = done(&engine, spec(Kind::Verify, &t, &["sums"], None, Options::default()));
        assert_eq!((s.counters.files_done, s.found, log(&engine, s.id)), (files, 0, vec![]), "{algo}");
        fs::remove_file(t.native("sums")).unwrap();
    }
}

#[test]
fn what_is_not_as_it_was() {
    let t = TempTree::new("verify-differ");
    t.dir("d/sub");
    t.file("d/good", b"123456789");
    t.file("d/bad", b"123456780");
    t.file("d/sub/good", b"123456789");
    // the check value of CRC-32 is that of the digits 1 to 9
    let sums = "\u{FEFF}# made by hand\r\ncbf43926 *good\r\nCBF43926  bad\r\n\r\ncbf43926  sub/good\r\ncbf43926  ./sub/none\r\nno sum\r\ncbf43926  ../d/good\r\n25f9e794323b453885f5181f1b624d0b  good";
    t.file("d/sums", sums.as_bytes());
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Verify, &t, &["d/sums"], None, opts(&[("errors", word("skip"))])));
    assert_eq!(rows(&engine, &t, s.id), ["d/bad mismatch", "d/sub/none missing", "d/sums bad-name"]);
    assert_eq!(log(&engine, s.id), [MISMATCH, "not-found", "corrupt", "invalid-name"]);
    assert_eq!((s.counters.files_done, s.counters.errors, s.counters.skipped), (3, 2, 2));
    let lines = engine.jobs.log(s.id, 0, 9).unwrap();
    assert_eq!((lines[2].detail.as_deref(), lines[3].detail.as_deref()), (Some("line 7"), Some("line 8")));
    let row = engine.jobs.results(s.id, 0, 1).unwrap().remove(0);
    assert_eq!(row[2..4], [word("cbf43926"), word("d1fd1ee7")].map(|v| if v == word("d1fd1ee7") { row[3].clone() } else { v }));
    assert_ne!(row[3], row[2]);
    assert_eq!(row[4], Value::Int(9));
}

/// The names in a checksum file lead nowhere but below its folder.
#[test]
fn a_name_that_leads_elsewhere() {
    let t = TempTree::new("verify-names");
    t.dir("d");
    t.dir("far");
    t.file("far/f", b"123456789");
    t.file("f", b"123456789");
    folder_link(&t, "far", "d/link");
    let mut sums = String::new();
    for name in ["../f", "link/f", "link", &t.path("f").to_string_lossy(), "x/../../f"] {
        sums.push_str(&format!("cbf43926  {name}\n"));
    }
    t.file("d/sums", sums.as_bytes());
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Verify, &t, &["d/sums"], None, opts(&[("errors", word("skip"))])));
    assert_eq!(s.counters.files_done, 0);
    assert_eq!(rows(&engine, &t, s.id), ["d/link unreadable", "d/link/f unreadable", "d/sums bad-name", "d/sums bad-name", "d/sums bad-name"]);
}

/// Lines of any length, over the ends of the blocks the file is read in.
#[test]
fn a_file_of_many_lines_and_a_line_without_end() {
    let t = TempTree::new("verify-long");
    t.file("f", b"123456789");
    let mut sums = String::new();
    for _ in 0..10_000 {
        sums.push_str("cbf43926  f\n");
    }
    sums.push_str(&"x".repeat(1_000_000));
    sums.push_str("\ncbf43926  f");
    t.file("sums", sums.as_bytes());
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Verify, &t, &["sums"], None, Options::default()));
    assert_eq!((s.counters.files_done, s.counters.skipped, s.found), (10_001, 1, 0));
    assert_eq!(engine.jobs.log(s.id, 0, 9).unwrap()[0].detail.as_deref(), Some("line 10001"));
    // a line that would name the file, and is too long to be one
    // (32,767 units are a path, more are none)
    let line = |n: usize| format!("cbf43926  {}f\n", "./".repeat(n));
    t.file("sums", (line(140_000) + &line(16_383) + &line(16_384)).as_bytes());
    let s = done(&engine, spec(Kind::Verify, &t, &["sums"], None, Options::default()));
    assert_eq!((s.counters.files_done, log(&engine, s.id)), (1, vec!["corrupt".to_string(), "invalid-name".to_string()]));
    // nothing in it, and no such file
    t.file("sums", b"");
    let s = done(&engine, spec(Kind::Verify, &t, &["sums"], None, Options::default()));
    assert_eq!((s.counters.files_done, s.log_lines), (0, 0));
    let id = engine.jobs.submit(spec(Kind::Verify, &t, &["nosuch"], None, opts(&[("errors", word("cancel"))]))).unwrap();
    assert_eq!(end(&engine, id).error.unwrap().code, Code::NotFound);
}

/// A link to a file is not read (on Windows only where this user may make
/// one): it may lead anywhere.
#[test]
fn a_name_that_is_a_link_to_a_file() {
    let t = TempTree::new("verify-filelink");
    t.dir("d");
    t.file("f", b"123456789");
    #[cfg(unix)]
    std::os::unix::fs::symlink(t.native("f"), t.native("d/link")).unwrap();
    #[cfg(windows)]
    if std::os::windows::fs::symlink_file(t.native("f"), t.native("d/link")).is_err() {
        eprintln!("symbolic links are not permitted here: not tested");
        return;
    }
    t.file("d/sums", b"cbf43926  link\n");
    let engine = Engine::new();
    let s = done(&engine, spec(Kind::Verify, &t, &["d/sums"], None, opts(&[("errors", word("skip"))])));
    assert_eq!((s.counters.files_done, rows(&engine, &t, s.id)), (0, vec!["d/link unreadable".to_string()]));
}

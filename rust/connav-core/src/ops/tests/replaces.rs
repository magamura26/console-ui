//! Tests of the option `replaces` (module text of `ops.rs`, "Over the file
//! that was looked at").

use super::*;
use crate::allow::Allowed;
use crate::error::Code;
use crate::provider::LinkKind;

/// What the caller of the engine saw at `at`, as the option takes it.
fn seen(engine: &Engine, at: &Location) -> Value {
    let e = engine.stat(at, false, &Allowed::none()).unwrap();
    let link = if e.is_link() { Value::Text(engine.link_text(at, &Allowed::none()).unwrap()) } else { Value::None };
    let st = e.stat.unwrap();
    let number = |n: Option<u64>| n.map_or(Value::None, |n| Value::Int(n.into()));
    let time = |n: Option<i128>| n.map_or(Value::None, Value::Int);
    Value::List(vec![number(st.dev), number(st.ino), number(st.size), time(st.mtime_ns), link, time(st.change_ns)])
}

fn over(from: Location, folder: Location, name: &str, seen: Value, more: &[(&str, Value)]) -> Spec {
    let mut all = vec![("replaces", seen), ("name", word(name))];
    all.extend_from_slice(more);
    Spec::new(Kind::Copy, vec![from], Some(folder), opts(&all))
}

#[test]
fn a_copy_replaces_the_file_that_was_looked_at_and_no_other() {
    let t = TempTree::new("job-replaces");
    t.dir("d");
    t.file("new", b"the new text");
    t.file("d/f", b"what the user saw");
    let engine = Engine::new();
    let at = loc(&t, "d/f");
    let run = |seen: Value, more: &[(&str, Value)]| engine.jobs.submit(over(loc(&t, "new"), loc(&t, "d"), "f", seen, more)).unwrap();
    let saw = seen(&engine, &at);
    // no question, whatever `exists` says
    for exists in ["ask", "skip", "rename"] {
        t.file("d/f", b"what the user saw");
        let s = end(&engine, run(seen(&engine, &at), &[("exists", word(exists))]));
        assert_eq!((s.state, s.counters.files_done, s.log_lines), (State::Done, 1, 0), "{exists}");
        assert_eq!((t.read("d/f"), tree(&t, "d")), (b"the new text".to_vec(), vec!["f".to_string()]), "{exists}");
    }
    // it is another one now
    t.file("d/f", b"of another program");
    for (more, state) in [(&[("errors", word("cancel"))][..], State::Failed), (&[("errors", word("skip"))], State::Done)] {
        let s = end(&engine, run(saw.clone(), more));
        assert_eq!(s.state, state);
        if state == State::Failed {
            let e = s.error.unwrap();
            assert_eq!((e.code.as_str(), e.path), (CHANGED, Some(t.path("d/f"))));
        } else {
            assert_eq!((s.counters.errors, log(&engine, s.id)), (1, vec![CHANGED.to_string()]));
        }
        assert_eq!((t.read("d/f"), tree(&t, "d")), (b"of another program".to_vec(), vec!["f".to_string()]));
    }
    // it is gone, and a folder has the name
    fs::remove_file(t.native("d/f")).unwrap();
    let s = end(&engine, run(saw.clone(), &[("errors", word("skip"))]));
    assert_eq!((log(&engine, s.id), tree(&t, "d")), (vec![CHANGED.to_string()], vec![]));
    t.dir("d/f");
    let s = end(&engine, run(saw, &[("errors", word("skip"))]));
    assert_eq!((log(&engine, s.id), tree(&t, "d")), (vec![CHANGED.to_string()], vec!["f/".to_string()]));
}

/// What a writer tells of a file that is whole is a line of the log: a note, or
/// an error of a file that is done.
#[test]
fn rights_that_changed_at_the_end_are_told() {
    for (what, kind, code, errors) in [("owner-only", LogKind::Note, OWNER_ONLY, 0), ("not-kept", LogKind::Error, RIGHTS_NOT_KEPT, 1)] {
        let t = TempTree::new("job-rights-told");
        t.dir("d");
        t.file("new", b"the new text");
        let engine = Engine::new();
        let (_, breaks) = Far::install_seams(&engine);
        breaks.lock().unwrap().push(what);
        let s = done(&engine, Spec::new(Kind::Copy, vec![loc(&t, "new")], Some(Far::loc(&t, "d")), Options::default()));
        assert_eq!((s.counters.files_done, s.counters.errors), (1, errors));
        let lines = engine.jobs.log(s.id, 0, 9).unwrap();
        assert_eq!(lines.iter().map(|l| (l.kind, l.code.as_str(), l.detail.as_deref())).collect::<Vec<_>>(), [(kind, code, Some("on purpose"))]);
        assert_eq!(t.read("d/new"), b"the new text");
    }
}

/// An empty list: nothing had the name. The file gets it only while it is
/// free, and nobody is asked.
#[test]
fn a_copy_to_a_name_that_was_free() {
    for (late, rights) in [("", None), ("", Some("owner-only")), ("file", None), ("commit", Some("owner-only"))] {
        let t = Arc::new(TempTree::new("job-replaces-free"));
        t.dir("d");
        t.file("new", b"the new text");
        let engine = Engine::new();
        let run = |more: &[(&str, Value)]| {
            let mut more = more.to_vec();
            more.extend(rights.map(|r| ("rights", word(r))));
            over(loc(&t, "new"), loc(&t, "d"), "f", Value::List(vec![]), &more)
        };
        for exists in ["ask", "overwrite", "rename", "append"] {
            let mut job = run(&[("exists", word(exists)), ("errors", word("skip"))]);
            if !late.is_empty() {
                let tree_of = t.clone();
                job = seamed(job, move |_, at, _| {
                    if at == late {
                        tree_of.file("d/f", b"of another program");
                    }
                });
            }
            let s = end(&engine, engine.jobs.submit(job).unwrap());
            if late.is_empty() {
                assert_eq!((s.state, s.counters.files_done, s.log_lines), (State::Done, 1, 0), "{exists} {rights:?}");
                assert_eq!(t.read("d/f"), b"the new text");
                t.file("d/f", b"of another program");
                let s = end(&engine, engine.jobs.submit(run(&[("exists", word(exists)), ("errors", word("skip"))])).unwrap());
                assert_eq!((s.counters.errors, log(&engine, s.id)), (1, vec!["exists".to_string()]), "{exists} {rights:?}");
            } else {
                assert_eq!((s.counters.errors, log(&engine, s.id)), (1, vec!["exists".to_string()]), "{late} {exists}");
            }
            assert_eq!((t.read("d/f"), tree(&t, "d")), (b"of another program".to_vec(), vec!["f".to_string()]), "{late} {exists}");
            fs::remove_file(t.native("d/f")).unwrap();
        }
        // it ends the job when the user wants that
        t.file("d/f", b"of another program");
        let s = end(&engine, engine.jobs.submit(run(&[("errors", word("cancel"))])).unwrap());
        assert_eq!((s.state, s.error.unwrap().code), (State::Failed, Code::Exists));
    }
}

/// The file changes after the job looked at it: before the new one is begun,
/// and right before that is to get the name.
#[test]
fn a_file_that_changes_while_the_copy_runs_stays() {
    for point in ["file", "commit"] {
        let t = Arc::new(TempTree::new("job-replaces-late"));
        t.dir("d");
        t.file("new", b"the new text");
        t.file("d/f", b"what the user saw");
        let engine = Engine::new();
        let job = over(loc(&t, "new"), loc(&t, "d"), "f", seen(&engine, &loc(&t, "d/f")), &[]);
        let tree_of = t.clone();
        let job = seamed(job, move |_, what, _| {
            if what == point {
                tree_of.file("d/f", b"of another program");
            }
        });
        let id = engine.jobs.submit(job).unwrap();
        let q = answer(&engine, id, "skip", false);
        assert_eq!((q.kind, q.code.as_str()), ("error", CHANGED), "{point}");
        assert_eq!(end(&engine, id).counters.errors, 1);
        assert_eq!((t.read("d/f"), tree(&t, "d")), (b"of another program".to_vec(), vec!["f".to_string()]), "{point}");
    }
}

/// A link is the entry that is replaced, and it is known by its text.
#[test]
fn a_link_that_was_looked_at() {
    let t = TempTree::new("job-replaces-link");
    t.dir("d");
    t.file("new", b"the new text");
    t.file("d/a", b"a");
    let p = crate::local::LocalProvider::new();
    if p.link(LinkKind::Symbolic, &Text::from("a"), &t.path("d/f"), &Control::new()).is_err() {
        eprintln!("symbolic links are not permitted here: not tested");
        return;
    }
    let engine = Engine::new();
    let saw = seen(&engine, &loc(&t, "d/f"));
    let Value::List(mut other) = saw.clone() else { panic!() };
    other[4] = word("b");
    let run = |seen: Value| end(&engine, engine.jobs.submit(over(loc(&t, "new"), loc(&t, "d"), "f", seen, &[("errors", word("skip"))])).unwrap());
    assert_eq!(log(&engine, run(Value::List(other)).id), [CHANGED]);
    assert_eq!(run(saw).log_lines, 0);
    assert_eq!((t.read("d/a"), t.read("d/f")), (b"a".to_vec(), b"the new text".to_vec()));
}

#[test]
fn a_member_that_was_looked_at() {
    let t = TempTree::new("job-replaces-member");
    t.file("new", b"the new text");
    t.dir("s");
    t.file("s/f", b"what the user saw");
    t.file("s/g", b"another");
    let engine = Engine::new();
    done(&engine, spec(Kind::Pack, &t, &["s/f", "s/g"], Some("a.zip"), Options::default()));
    let member = |name: &str| Location::nested("zip", &loc(&t, "a.zip"), &Text::from(name));
    let run = |seen: Value| end(&engine, engine.jobs.submit(over(loc(&t, "new"), member(""), "f", seen, &[("errors", word("skip"))])).unwrap());
    let saw = seen(&engine, &member("f"));
    let before = t.read("a.zip");
    assert_eq!(log(&engine, run(seen(&engine, &member("g"))).id), [CHANGED]);
    assert_eq!(t.read("a.zip"), before);
    assert_eq!(run(saw.clone()).log_lines, 0);
    let mut text = [0; 32];
    let n = engine.reader(&member("f"), &Allowed::none()).unwrap().read_at(0, &mut text).unwrap();
    assert_eq!(&text[..n], b"the new text");
    assert_eq!(log(&engine, run(saw).id), [CHANGED]);
}

/// The option `rights` of a job: the new file has the rights of the old one
/// and not those of its source; what cannot be kept is an error or a note.
#[cfg(any(target_os = "linux", target_os = "android", windows))]
#[test]
fn a_job_that_keeps_the_rights() {
    let t = TempTree::new("job-rights");
    t.dir("d");
    t.file("new", b"the new text");
    t.file("d/f", b"what the user saw");
    let engine = Engine::new();
    let at = loc(&t, "d/f");
    let rights = || {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::metadata(t.native("d/f")).unwrap().permissions().mode() & 0o7777
        }
        #[cfg(windows)]
        {
            let dir = crate::sys::windows::open_dir_follow(&t.native("d")).unwrap();
            crate::sys::rights::FileRights::of(&crate::sys::windows::open_owner_at(&dir, &Text::from("f")).unwrap()).unwrap()
        }
    };
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(t.native("d/f"), fs::Permissions::from_mode(0o604)).unwrap();
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        let f = fs::OpenOptions::new().access_mode(0x4_0000).open(t.native("d/f")).unwrap();
        crate::sys::rights::tests::put(&f, &[(0, 0, 0x1f_01ff, &[1, 1, 0, 0, 0, 0, 0, 3, 4, 0, 0, 0])], true).unwrap();
    }
    let old = rights();
    let run = |more: &[(&str, Value)]| end(&engine, engine.jobs.submit(over(loc(&t, "new"), loc(&t, "d"), "f", seen(&engine, &at), more)).unwrap());
    let s = run(&[("rights", word("keep")), ("keep_mode", Value::Bool(true)), ("sync", Value::Bool(true))]);
    assert_eq!((s.state, s.log_lines, s.counters.files_done), (State::Done, 0, 1));
    assert_eq!((t.read("d/f"), rights()), (b"the new text".to_vec(), old.clone()));
    // without the option they are those of any new file
    let s = run(&[("rights", Value::None), ("keep_mode", Value::Bool(true))]);
    assert_eq!((s.state, s.log_lines), (State::Done, 0));
    assert_ne!(rights(), old);
    assert_eq!(tree(&t, "d"), ["f"]);
    // an archive keeps none
    done(&engine, spec(Kind::Pack, &t, &["new"], Some("a.zip"), Options::default()));
    let member = |name: &str| Location::nested("zip", &loc(&t, "a.zip"), &Text::from(name));
    let before = t.read("a.zip");
    for how in ["keep", "owner-only"] {
        let more = [("rights", word(how)), ("errors", word("skip"))];
        let s = end(&engine, engine.jobs.submit(over(at.clone(), member(""), "new", seen(&engine, &member("new")), &more)).unwrap());
        assert_eq!((log(&engine, s.id), s.counters.errors), (vec![RIGHTS_NOT_KEPT.to_string()], 1), "{how}");
        assert_eq!(t.read("a.zip"), before);
    }
    // a link has none
    let make = engine.jobs.submit(spec(Kind::Link, &t, &["new"], Some("d"), opts(&[("name", word("link"))]))).unwrap();
    if end(&engine, make).state != State::Done {
        eprintln!("symbolic links are not permitted here: not tested");
        return;
    }
    let link = |how: &str| end(&engine, engine.jobs.submit(over(at.clone(), loc(&t, "d"), "link", seen(&engine, &loc(&t, "d/link")), &[("rights", word(how)), ("errors", word("skip"))])).unwrap());
    let s = link("keep");
    assert_eq!((log(&engine, s.id), s.counters.errors, s.counters.files_done), (vec![RIGHTS_NOT_KEPT.to_string()], 1, 0));
    let s = link("owner-only");
    let lines = engine.jobs.log(s.id, 0, 9).unwrap();
    assert_eq!(lines.iter().map(|l| (l.kind, l.code.as_str(), l.detail.as_deref())).collect::<Vec<_>>(), [(LogKind::Note, OWNER_ONLY, Some("link"))]);
    assert_eq!((s.counters.errors, s.counters.files_done), (0, 1));
}

#[test]
fn what_the_option_is_for() {
    let t = TempTree::new("job-replaces-options");
    t.dir("d/s");
    t.file("a", b"a");
    t.file("b", b"b");
    t.file("d/s/f", b"f");
    let engine = Engine::new();
    let saw = seen(&engine, &loc(&t, "a"));
    let Value::List(parts) = saw.clone() else { panic!() };
    let with = |at: usize, value: Value| {
        let mut parts = parts.clone();
        parts[at] = value;
        Value::List(parts)
    };
    let bad = [Value::None, word("a"), Value::Bool(true), Value::List(parts[..4].to_vec()), with(0, Value::Int(-1)), with(1, word("1")), with(2, Value::Int(1 << 70)), with(3, word("now")), with(4, Value::Int(1)), with(5, word("now")), Value::List([&parts[..], &[Value::None]].concat())];
    for value in bad {
        assert_eq!(Options::parse(&[("replaces".to_string(), value.clone())]).unwrap_err().code, Code::InvalidArgument, "{value:?}");
    }
    // the change time may be missing, and does not count then
    let read = |value: Value| Options::parse(&[("replaces".to_string(), value)]).unwrap().replaces.unwrap();
    let all = read(saw.clone());
    assert!(all.change_ns.is_some());
    for value in [with(5, Value::None), Value::List(parts[..5].to_vec())] {
        assert_eq!(read(value), crate::provider::Target { change_ns: None, ..all.clone() });
    }
    let free = Value::List(vec![]);
    let o = |value: &Value| opts(&[("replaces", value.clone())]);
    for value in [&saw, &free] {
        for (kind, sources, to) in [(Kind::Copy, &["a", "b"][..], Some("d")), (Kind::Move, &["a"], Some("d")), (Kind::Delete, &["a"], None)] {
            assert_eq!(engine.jobs.submit(spec(kind, &t, sources, to, o(value))).unwrap_err().code, Code::InvalidArgument, "{kind:?}");
        }
    }
    let nothing_there = spec(Kind::Copy, &t, &["a"], Some("d"), opts(&[("replaces", free.clone()), ("rights", word("keep"))]));
    assert_eq!(engine.jobs.submit(nothing_there).unwrap_err().code, Code::InvalidArgument);
    for value in [word("all"), Value::Bool(true), Value::Int(1)] {
        assert_eq!(Options::parse(&[("rights".to_string(), value)]).unwrap_err().code, Code::InvalidArgument);
    }
    let alone = spec(Kind::Copy, &t, &["a"], Some("d"), opts(&[("rights", word("keep"))]));
    assert_eq!(engine.jobs.submit(alone).unwrap_err().code, Code::InvalidArgument);
    // a folder: found out when the job looks at it, and nothing is made
    for value in [&saw, &free] {
        let s = end(&engine, engine.jobs.submit(spec(Kind::Copy, &t, &["d/s"], Some("d"), Options { name: Some("new".into()), ..o(value) })).unwrap());
        assert_eq!((s.state, s.error.map(|e| e.code)), (State::Failed, Some(Code::InvalidArgument)));
    }
    assert_eq!(tree(&t, ""), ["a", "b", "d/", "d/s/", "d/s/f"]);
}

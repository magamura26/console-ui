//! Reading archives: what they show, and what a hostile one does. The
//! hostile files are put together here byte by byte.

use std::sync::Arc;

use super::*;
use crate::engine::Engine;
use crate::error::Code;
use crate::provider::{ArchiveFacts, Entry, Provider, BROKEN, DIR, EXEC, LINK, SPECIAL};
use crate::testutil::TempTree;

// ---------------------------------------------------------------------------
// archives by hand
// ---------------------------------------------------------------------------

/// A zip member as its heads tell it; `..Default::default()` tells the truth.
#[derive(Clone, Default)]
pub struct Zm {
    pub name: Vec<u8>,
    pub data: Vec<u8>,
    /// Packed with deflate (else stored).
    pub deflate: bool,
    /// What the heads say instead of the truth.
    pub size: Option<u64>,
    pub packed: Option<u64>,
    pub crc: Option<u32>,
    pub offset: Option<u64>,
    pub method: Option<u16>,
    pub flags: u16,
    pub made_by: Option<u16>,
    /// `st_mode`, for a member made on Unix.
    pub mode: u32,
    pub extra: Vec<u8>,
    /// All numbers of the directory in a zip64 field.
    pub wide: bool,
}

pub fn zm(name: &str, data: &[u8]) -> Zm {
    Zm { name: name.as_bytes().to_vec(), data: data.to_vec(), mode: 0o100_644, ..Zm::default() }
}

pub fn le(out: &mut Vec<u8>, bytes: usize, n: u64) {
    out.extend_from_slice(&n.to_le_bytes()[..bytes]);
}

/// The zip, with what its end says about the number of members and the size
/// and the place of the directory changed by `lie`.
pub fn zip_with(members: &[Zm], comment: &[u8], lie: impl Fn(&mut [u64; 3])) -> Vec<u8> {
    let mut out = Vec::new();
    let mut dir = Vec::new();
    for m in members {
        let at = out.len() as u64;
        let packed = if m.deflate { miniz_oxide::deflate::compress_to_vec(&m.data, 6) } else { m.data.clone() };
        let size = m.size.unwrap_or(m.data.len() as u64);
        let psize = m.packed.unwrap_or(packed.len() as u64);
        let crc = m.crc.unwrap_or_else(|| crc32fast::hash(&m.data));
        let method = m.method.unwrap_or(if m.deflate { 8 } else { 0 });
        let head = |out: &mut Vec<u8>, central: bool| {
            let offset = m.offset.unwrap_or(at);
            let mut extra = m.extra.clone();
            if m.wide {
                let mut long = Vec::new();
                for n in [size, psize].into_iter().chain(central.then_some(offset)) {
                    le(&mut long, 8, n);
                }
                le(&mut extra, 2, 1);
                le(&mut extra, 2, long.len() as u64);
                extra.extend(long);
            }
            let short = |n: u64| if m.wide { 0xffff_ffff } else { n };
            le(out, 4, if central { 0x0201_4b50 } else { 0x0403_4b50 });
            if central {
                le(out, 2, m.made_by.unwrap_or(3 << 8 | 63).into());
            }
            le(out, 2, 20);
            le(out, 2, m.flags.into());
            le(out, 2, method.into());
            le(out, 2, 0x6000);
            le(out, 2, 0x5021);
            le(out, 4, crc.into());
            le(out, 4, short(psize));
            le(out, 4, short(size));
            le(out, 2, m.name.len() as u64);
            le(out, 2, extra.len() as u64);
            if central {
                le(out, 2, 0);
                le(out, 2, 0);
                le(out, 2, 0);
                le(out, 4, u64::from(m.mode) << 16);
                le(out, 4, short(offset));
            }
            out.extend(&m.name);
            out.extend(&extra);
        };
        head(&mut out, false);
        head(&mut dir, true);
        out.extend(packed);
    }
    let mut end = [members.len() as u64, dir.len() as u64, out.len() as u64];
    lie(&mut end);
    out.extend(dir);
    if end.iter().any(|&n| n > 0xffff_ffff) || end[0] > 0xffff {
        let at = out.len() as u64;
        le(&mut out, 4, 0x0606_4b50);
        le(&mut out, 8, 44);
        le(&mut out, 4, 45 << 16 | 45);
        le(&mut out, 8, 0);
        for n in [end[0], end[0], end[1], end[2]] {
            le(&mut out, 8, n);
        }
        le(&mut out, 4, 0x0706_4b50);
        le(&mut out, 4, 0);
        le(&mut out, 8, at);
        le(&mut out, 4, 1);
    }
    le(&mut out, 4, 0x0605_4b50);
    le(&mut out, 4, 0);
    le(&mut out, 2, end[0].min(0xffff));
    le(&mut out, 2, end[0].min(0xffff));
    le(&mut out, 4, end[1].min(0xffff_ffff));
    le(&mut out, 4, end[2].min(0xffff_ffff));
    le(&mut out, 2, comment.len() as u64);
    out.extend(comment);
    out
}

pub fn zip_of(members: &[Zm]) -> Vec<u8> {
    zip_with(members, b"", |_| {})
}

/// One tar member in ustar form: head, data, padding. The size field is
/// `size` when that is given.
pub fn tm(name: &[u8], kind: u8, link: &[u8], data: &[u8], size: Option<&[u8]>) -> Vec<u8> {
    let mut h = vec![0u8; 512];
    h[..name.len()].copy_from_slice(name);
    h[100..107].copy_from_slice(b"0004755");
    h[108..115].copy_from_slice(b"0001750");
    h[116..123].copy_from_slice(b"0001750");
    let given = format!("{:011o}", data.len());
    let size = size.unwrap_or(given.as_bytes());
    h[124..124 + size.len()].copy_from_slice(size);
    h[136..147].copy_from_slice(b"00000001750");
    h[156] = kind;
    h[157..157 + link.len()].copy_from_slice(link);
    h[257..265].copy_from_slice(b"ustar\x0000");
    sign(&mut h);
    h.extend(data);
    h.resize(h.len().next_multiple_of(512), 0);
    h
}

pub fn sign(h: &mut [u8]) {
    h[148..156].fill(b' ');
    let sum: u32 = h[..512].iter().map(|&b| u32::from(b)).sum();
    h[148..155].copy_from_slice(format!("{sum:06o}\0").as_bytes());
}

pub fn tar_of(members: &[Vec<u8>]) -> Vec<u8> {
    let mut out = members.concat();
    out.extend([0; 1024]);
    out
}

pub fn gzip(data: &[u8]) -> Vec<u8> {
    let mut out = vec![0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 3];
    out.extend(miniz_oxide::deflate::compress_to_vec(data, 6));
    out.extend(crc32fast::hash(data).to_le_bytes());
    out.extend((data.len() as u32).to_le_bytes());
    out
}

// ---------------------------------------------------------------------------
// looking into them
// ---------------------------------------------------------------------------

pub fn inside(t: &TempTree, file: &str, member: &str) -> Location {
    let outer = Location::local(&t.path(file)).unwrap();
    let format = by_name(&Text::from(file)).expect("an archive name");
    Location::nested(format.scheme, &outer, &Text::from(member))
}

pub fn provider(engine: &Engine, at: &Location) -> (Arc<dyn Provider>, Text) {
    engine.shared().resolve(at).unwrap()
}

pub fn list(engine: &Engine, at: &Location) -> crate::error::Result<Vec<Entry>> {
    let (p, path) = provider(engine, at);
    let mut out = Vec::new();
    p.list(&path, &Control::new(), &mut |e| {
        out.push(e);
        Ok(())
    })?;
    Ok(out)
}

pub fn names(engine: &Engine, at: &Location) -> Vec<String> {
    let mut out: Vec<String> = list(engine, at)
        .unwrap()
        .iter()
        .map(|e| format!("{}{}", e.name.to_string_lossy(), if e.is_dir() { "/" } else { "" }))
        .collect();
    out.sort();
    out
}

pub fn facts(engine: &Engine, at: &Location) -> ArchiveFacts {
    let (p, path) = provider(engine, at);
    p.archive(&[path], false, &Control::new()).unwrap().unwrap()
}

pub fn read(engine: &Engine, at: &Location) -> crate::error::Result<Vec<u8>> {
    let (p, path) = provider(engine, at);
    let mut r = p.open_read(&path, &Control::new())?;
    let mut out = Vec::new();
    let mut buf = vec![0; 70_000];
    loop {
        match r.read_at(out.len() as u64, &mut buf)? {
            0 => return Ok(out),
            n => out.extend(&buf[..n]),
        }
    }
}

pub fn code<T: std::fmt::Debug>(r: crate::error::Result<T>) -> String {
    r.expect_err("an error").code.as_str().to_string()
}

pub fn flags(engine: &Engine, at: &Location) -> u32 {
    let (p, path) = provider(engine, at);
    p.stat(&path, false, &Control::new()).unwrap().flags
}

#[test]
fn an_archive_is_a_folder() {
    let t = TempTree::new("arc-folder");
    let mut run = zm("dir/sub/run", b"#!");
    run.mode = 0o104_755;
    run.deflate = true;
    t.file("a.zip", &zip_of(&[zm("dir/sub/x!y.txt", b"hello"), run, zm("top", b""), zm("other/", b"")]));
    let engine = Engine::new();
    let root = inside(&t, "a.zip", "");
    let text = root.to_text().to_string_lossy();
    assert!(text.starts_with("zip:") && text.ends_with("a.zip!/"), "{text}");
    assert_eq!(names(&engine, &root), ["dir/", "other/", "top"]);
    let sub = root.join(&Text::from("dir")).unwrap().join(&Text::from("sub")).unwrap();
    assert_eq!(names(&engine, &sub), ["run", "x!y.txt"]);
    // the text of a member leads to it again, and a "!" is doubled in it
    let member = sub.join(&Text::from("x!y.txt")).unwrap();
    assert!(member.to_text().to_string_lossy().ends_with("x!!y.txt"));
    assert_eq!(Location::parse(&member.to_text()).unwrap(), member);
    assert_eq!(read(&engine, &member).unwrap(), b"hello");
    let (p, path) = provider(&engine, &sub);
    assert_eq!(p.join(&path, &Text::from("x!y.txt")), member.path);
    // out again: to the folder the file is in
    assert_eq!(sub.parent().unwrap().parent().unwrap(), root);
    assert_eq!(root.parent().unwrap().to_text(), t.location().to_text());
    // of a mode the nine bits; a folder that only names tell of has none
    let st = p.stat(&p.join(&path, &Text::from("run")), false, &Control::new()).unwrap();
    assert_eq!((st.flags & (EXEC | DIR), st.stat.unwrap().mode), (EXEC, Some(0o100_755)));
    assert_eq!(p.stat(&path, false, &Control::new()).unwrap().stat.unwrap().mode, None);
    let f = facts(&engine, &root);
    assert_eq!((f.format, f.files, f.folders, f.bytes, f.changeable), ("zip", 3, 3, 7, true));
    assert_eq!(facts(&engine, &sub).files, 2);
    assert_eq!(code(list(&engine, &root.join(&Text::from("top")).unwrap())), "not-a-directory");
    assert_eq!(code(list(&engine, &root.join(&Text::from("none")).unwrap())), "not-found");
    // a file that is no archive, and one that is not there
    t.file("no.zip", b"this is text");
    assert_eq!(code(list(&engine, &inside(&t, "no.zip", ""))), "not-an-archive");
    t.file("no.tar", &[b'x'; 2000]);
    assert_eq!(code(list(&engine, &inside(&t, "no.tar", ""))), "not-an-archive");
    assert_eq!(code(list(&engine, &inside(&t, "none.zip", ""))), "not-found");
    // a new file under the name is read anew
    t.file("a.zip", &zip_of(&[zm("fresh", b"1")]));
    assert_eq!(names(&engine, &root), ["fresh"]);
}

#[test]
fn members_that_lead_outside_are_not_there() {
    let t = TempTree::new("arc-hostile");
    let bad = ["../up", "a/../../up", "/abs", "//./x", "\\\\.\\x", "C:/win", "c:rel", "a\0b", "..", "d/.."];
    let mut members: Vec<Zm> = bad.iter().map(|n| zm(n, b"bad")).collect();
    members.push(zm("good", b"ok"));
    // below a file, and a file where a folder is
    members.extend([zm("good/below", b"bad"), zm("dir/x", b"ok"), zm("dir", b"bad")]);
    // on a system with "\" as the separator
    members.push(Zm { made_by: Some(20), ..zm("w\\..\\..\\up", b"bad") });
    members.push(Zm { made_by: Some(20), ..zm("w\\ok", b"ok") });
    t.file("h.zip", &zip_of(&members));
    let mut heads: Vec<Vec<u8>> = bad.iter().filter(|n| !n.contains('\0')).map(|n| tm(n.as_bytes(), b'0', b"", b"bad", None)).collect();
    heads.push(tm(b"good", b'0', b"", b"ok", None));
    t.file("h.tar", &tar_of(&heads));
    let engine = Engine::new();
    let root = inside(&t, "h.zip", "");
    assert_eq!(names(&engine, &root), ["dir/", "good", "w/"]);
    assert_eq!(names(&engine, &inside(&t, "h.zip", "w")), ["ok"]);
    let f = facts(&engine, &root);
    assert_eq!(f.left_out_count, bad.len() as u64 + 3);
    let of = |c: &str| f.left_out.iter().filter(|(_, code)| *code == c).count();
    assert_eq!((of(UNSAFE_NAME), of(NAME_CLASH)), (bad.len() + 1, 2));
    let tar = inside(&t, "h.tar", "");
    assert_eq!(names(&engine, &tar), ["good"]);
    assert_eq!(facts(&engine, &tar).left_out_count, bad.len() as u64 - 1);
    // and no path of the scheme leads there either
    for member in ["../up", "good/../../up", ".."] {
        let (p, _) = provider(&engine, &root);
        let mut path = root.path.clone();
        path.push_str(member);
        assert!(p.stat(&path, false, &Control::new()).is_err(), "{member}");
    }
}

#[test]
fn names_that_are_not_utf8() {
    let t = TempTree::new("arc-names");
    let raw = |name: &[u8], made_by, flags| Zm { name: name.to_vec(), made_by: Some(made_by), flags, ..zm("", b"x") };
    let good = "\u{4e2d}\u{6587}";
    let mut better = raw(b"??", 20, 0);
    let mut field = vec![1];
    field.extend(crc32fast::hash(b"??").to_le_bytes());
    field.extend(good.as_bytes());
    le(&mut better.extra, 2, 0x7075);
    le(&mut better.extra, 2, field.len() as u64);
    better.extra.extend(field);
    t.file(
        "n.zip",
        &zip_of(&[raw(b"\x81ber", 20, 0), raw(b"\xe9t\xe9", 3 << 8, 0), raw("\u{e4}".as_bytes(), 3 << 8, 0x800), better]),
    );
    t.file("n.tar", &tar_of(&[tm(b"\xe9t\xe9", b'0', b"", b"x", None)]));
    let engine = Engine::new();
    let root = inside(&t, "n.zip", "");
    let found: Vec<Text> = list(&engine, &root).unwrap().into_iter().map(|e| e.name).collect();
    let odd = Text::from_bytes(b"\xe9t\xe9");
    assert_eq!(found, [Text::from("\u{fc}ber"), odd.clone(), Text::from("\u{e4}"), Text::from(good)]);
    for name in &found {
        assert_eq!(read(&engine, &root.join(name).unwrap()).unwrap(), b"x");
    }
    let tar = inside(&t, "n.tar", "");
    assert_eq!(list(&engine, &tar).unwrap()[0].name, odd);
    assert_eq!(read(&engine, &tar.join(&odd).unwrap()).unwrap(), b"x");
}

#[test]
fn a_file_that_is_cut_short() {
    let t = TempTree::new("arc-cut");
    let engine = Engine::new();
    let data: Vec<u8> = (0..20_000u32).map(|i| (i * i >> 5) as u8).collect();
    let mut packed = zm("dir/b", &data);
    packed.deflate = true;
    let zip = zip_of(&[zm("dir/a", b"aaaa"), packed]);
    let tar = tar_of(&[tm(b"dir/a", b'0', b"", b"aaaa", None), tm(b"dir/b", b'0', b"", &data, None)]);
    for n in (0..zip.len()).step_by(zip.len() / 60 + 1).chain([zip.len() - 1]) {
        t.file("c.zip", &zip[..n]);
        let c = code(list(&engine, &inside(&t, "c.zip", "")));
        assert!(["corrupt", "not-an-archive"].contains(&c.as_str()), "{n}: {c}");
    }
    // a tar shows what is there; the member that was cut says so
    t.file("c.tar", &tar[..512 + 512 + 512 + 9_000]);
    let root = inside(&t, "c.tar", "");
    assert_eq!(names(&engine, &inside(&t, "c.tar", "dir")), ["a", "b"]);
    assert_eq!(read(&engine, &inside(&t, "c.tar", "dir/a")).unwrap(), b"aaaa");
    assert_eq!(code(read(&engine, &inside(&t, "c.tar", "dir/b"))), "corrupt");
    assert_eq!(facts(&engine, &root).left_out, [(Text::new(), "corrupt")]);
    let gz = gzip(&tar);
    t.file("c.tar.gz", &gz[..gz.len() - 4000]);
    assert_eq!(read(&engine, &inside(&t, "c.tar.gz", "dir/a")).unwrap(), b"aaaa");
    assert_eq!(code(read(&engine, &inside(&t, "c.tar.gz", "dir/b"))), "corrupt");
    // a tar without the two empty blocks at its end is whole
    t.file("c.tar", &tar[..tar.len() - 1024]);
    assert_eq!(facts(&engine, &root).left_out_count, 0);
    assert_eq!(read(&engine, &inside(&t, "c.tar", "dir/b")).unwrap(), data);
}

#[test]
fn heads_that_lie_about_sizes_and_places() {
    let t = TempTree::new("arc-lies");
    let engine = Engine::new();
    let data = vec![b'z'; 50_000];
    let packed = Zm { deflate: true, ..zm("m", &data) };
    let reads = |members: &[Zm]| {
        t.file("l.zip", &zip_of(members));
        code(read(&engine, &inside(&t, "l.zip", "m")))
    };
    // longer and shorter than the data, and another check sum
    assert_eq!(reads(&[Zm { size: Some(50_001), ..packed.clone() }]), "corrupt");
    assert_eq!(reads(&[Zm { size: Some(49_999), ..packed.clone() }]), "corrupt");
    assert_eq!(reads(&[Zm { size: Some(0), ..packed.clone() }]), "corrupt");
    assert_eq!(reads(&[Zm { crc: Some(1), ..packed.clone() }]), "corrupt");
    assert_eq!(reads(&[Zm { crc: Some(1), ..zm("m", b"") }]), "corrupt");
    // the check sum fits the bytes that were announced, and there are more
    let fits = Some(crc32fast::hash(&data[..49_999]));
    assert_eq!(reads(&[Zm { size: Some(49_999), crc: fits, ..packed.clone() }]), "corrupt");
    let fits = Some(crc32fast::hash(b"1234"));
    assert_eq!(reads(&[Zm { size: Some(4), crc: fits, ..zm("m", b"12345") }]), "corrupt");
    // stored: the two sizes are one
    assert_eq!(reads(&[Zm { size: Some(4), ..zm("m", b"12345") }]), "corrupt");
    // more packed bytes than the file has, by a little and by a lot
    for n in [60_000, u64::from(u32::MAX) - 1, u64::MAX - 5] {
        let m = Zm { size: Some(n), packed: Some(n), wide: true, ..zm("m", b"12345") };
        assert_eq!(reads(&[m]), "corrupt", "{n}");
    }
    // a place outside the file, and one inside another member
    for at in [1 << 20, u64::MAX, 3] {
        assert_eq!(reads(&[Zm { offset: Some(at), wide: true, ..zm("m", b"12345") }]), "corrupt", "{at}");
    }
    let twice = [zm("a", b"12345"), Zm { offset: Some(0), ..zm("m", b"12345") }];
    assert_eq!(reads(&twice), "corrupt");
    assert_eq!(code(read(&engine, &inside(&t, "l.zip", "a"))), "corrupt");
    // a whole member, head and all, in the data of another one
    let hidden = zip_of(&[zm("m", b"12345")])[..31 + 5].to_vec();
    assert_eq!(reads(&[zm("a", &hidden), Zm { offset: Some(31), ..zm("m", b"12345") }]), "corrupt");
    assert_eq!(code(read(&engine, &inside(&t, "l.zip", "a"))), "corrupt");
    // the directory itself
    let end = |lie: &dyn Fn(&mut [u64; 3])| {
        t.file("e.zip", &zip_with(&[zm("m", b"1")], b"", lie));
        code(list(&engine, &inside(&t, "e.zip", "")))
    };
    assert_eq!(end(&|e| e[1] = 40), "corrupt");
    assert_eq!(end(&|e| e[1] = 1 << 27), "corrupt");
    assert_eq!(end(&|e| e[2] = u64::MAX), "corrupt");
    assert_eq!(end(&|e| e[0] = MAX_MEMBERS + 1), "limit");
    assert_eq!(end(&|e| e[1] = MAX_DIRECTORY + 1), "limit");
    // a tar whose size leads behind the end, over the end, or below zero
    for size in [&b"77777777777"[..], b"\x80\0\0\0\x7f\xff\xff\xff\xff\xff\xff\xff", b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff", b"notanumber"] {
        t.file("l.tar", &tar_of(&[tm(b"a", b'0', b"", b"1", None), tm(b"m", b'0', b"", b"12345", Some(size))]));
        assert_eq!(read(&engine, &inside(&t, "l.tar", "a")).unwrap(), b"1");
        assert_ne!(code(read(&engine, &inside(&t, "l.tar", "m"))), "internal", "{size:?}");
        assert_eq!(facts(&engine, &inside(&t, "l.tar", "")).left_out_count, 1, "{size:?}");
    }
}

#[test]
fn a_member_never_gives_more_than_it_says() {
    let t = TempTree::new("arc-bomb");
    let engine = Engine::new();
    // 20 MiB of zeros in a member that says it has a thousand bytes
    let bomb = Zm { deflate: true, size: Some(1000), ..zm("m", &vec![0; 20 << 20]) };
    t.file("b.zip", &zip_of(&[bomb]));
    let (p, path) = provider(&engine, &inside(&t, "b.zip", "m"));
    let mut r = p.open_read(&path, &Control::new()).unwrap();
    assert_eq!(r.size(), Some(1000));
    let mut buf = vec![1; 4096];
    let e = r.read_at(0, &mut buf).unwrap_err();
    assert_eq!(e.code, Code::Corrupt);
    // nothing was written behind the thousandth byte
    assert!(buf[1000..].iter().all(|&b| b == 1));
    assert_eq!(r.read_at(1000, &mut buf).unwrap(), 0);
    assert_eq!(r.read_at(500, &mut buf[..100]).unwrap(), 100);
}

#[test]
fn long_sizes_of_zip64() {
    let t = TempTree::new("arc-zip64");
    let engine = Engine::new();
    let member = Zm { wide: true, deflate: true, ..zm("m", b"wide wide wide wide wide") };
    t.file("w.zip", &zip_of(&[member.clone(), zm("n", b"narrow")]));
    assert_eq!(read(&engine, &inside(&t, "w.zip", "m")).unwrap(), member.data);
    // 70,000 members need the long end; with something in front of it all
    let many: Vec<Zm> = (0..70_000).map(|i| zm(&format!("d{}/f{i}", i % 100), b"")).collect();
    let mut file = b"#!/bin/sh a program in front\n".to_vec();
    file.extend(zip_of(&many));
    t.file("many.zip", &file);
    let f = facts(&engine, &inside(&t, "many.zip", ""));
    assert_eq!((f.files, f.folders, f.left_out_count), (70_000, 100, 0));
    assert_eq!(read(&engine, &inside(&t, "many.zip", "d99/f69999")).unwrap(), b"");
    // a field that is cut off
    let mut bad = member;
    bad.wide = false;
    bad.size = Some(0xffff_ffff);
    bad.extra = vec![1, 0, 4, 0, 1, 2, 3, 4];
    t.file("w.zip", &zip_of(&[bad]));
    assert_eq!(code(list(&engine, &inside(&t, "w.zip", ""))), "corrupt");
}

#[test]
fn long_names_and_other_heads_of_tar() {
    let t = TempTree::new("arc-tar");
    let engine = Engine::new();
    let long = format!("{}/{}", "d".repeat(120), "f".repeat(150));
    let record = |key: &str, value: &str| {
        let body = format!(" {key}={value}\n");
        let mut n = body.len() + 2;
        if n.to_string().len() + body.len() != n {
            n = body.len() + 3;
        }
        format!("{n}{body}")
    };
    let pax = record("path", &long) + &record("mtime", "12.5") + &record("size", "3");
    let gnu_name = format!("gnu/{}", "n".repeat(200));
    let mut with_nul = gnu_name.clone().into_bytes();
    with_nul.push(0);
    let mut prefix = tm(b"name", b'0', b"", b"p", None);
    prefix[345..351].copy_from_slice(b"pre/fi");
    sign(&mut prefix);
    let mut sparse = tm(b"sparse", b'S', b"", b"s", None);
    sparse[482] = 1;
    sign(&mut sparse);
    // the head of a sparse file goes on in a block of its own
    sparse.splice(512..512, [0; 512]);
    let mut wide = tm(b"wide", b'0', b"", b"w", None);
    wide[124..136].copy_from_slice(b"\x80\0\0\0\0\0\0\0\0\0\0\x01");
    sign(&mut wide);
    let file = tar_of(&[
        tm(b"pax", b'g', b"", record("comment", "all").as_bytes(), None),
        tm(b"pax", b'x', b"", pax.as_bytes(), None),
        tm(b"short", b'0', b"", b"pax", Some(b"00000000000")),
        tm(b"././@LongLink", b'L', b"", &with_nul, None),
        tm(b"cut", b'0', b"", b"gnu", None),
        prefix,
        sparse,
        wide,
        tm(b"hard", b'1', b"wide", b"", None),
        tm(b"lost", b'1', b"nowhere", b"", None),
        tm(b"dev", b'3', b"", b"", None),
        tm(b"pipe", b'6', b"", b"", None),
        tm(b"olddir/", b'0', b"", b"", None),
    ]);
    t.file("x.tar", &file);
    t.file("x.tar.gz", &gzip(&file));
    for name in ["x.tar", "x.tar.gz"] {
        let root = inside(&t, name, "");
        assert_eq!(read(&engine, &inside(&t, name, &long)).unwrap(), b"pax");
        let (p, path) = provider(&engine, &inside(&t, name, &long));
        assert_eq!(p.stat(&path, false, &Control::new()).unwrap().stat.unwrap().mtime_ns, Some(12_500_000_000));
        assert_eq!(read(&engine, &inside(&t, name, &gnu_name)).unwrap(), b"gnu");
        assert_eq!(read(&engine, &inside(&t, name, "pre/fi/name")).unwrap(), b"p");
        assert_eq!(read(&engine, &inside(&t, name, "wide")).unwrap(), b"w");
        assert_eq!(read(&engine, &inside(&t, name, "hard")).unwrap(), b"w");
        assert_eq!(code(read(&engine, &inside(&t, name, "lost"))), "corrupt");
        assert_eq!(code(read(&engine, &inside(&t, name, "sparse"))), PACKING_METHOD);
        for special in ["dev", "pipe"] {
            assert_eq!(flags(&engine, &inside(&t, name, special)) & SPECIAL, SPECIAL);
            assert_eq!(code(read(&engine, &inside(&t, name, special))), "unsupported");
        }
        assert_eq!(flags(&engine, &inside(&t, name, "olddir")), DIR);
        assert_eq!(facts(&engine, &root).left_out_count, 0);
        // a member's set-user-id is not even shown
        let (p, path) = provider(&engine, &inside(&t, name, "wide"));
        assert_eq!(p.stat(&path, false, &Control::new()).unwrap().stat.unwrap().mode, Some(0o100_755));
    }
    // a head that says it is longer than any of them is
    let huge = tm(b"pax", b'x', b"", b"", Some(b"00010000000"));
    t.file("y.tar", &tar_of(&[huge]));
    assert_eq!(code(list(&engine, &inside(&t, "y.tar", ""))), "limit");
}

#[test]
fn the_other_packings_of_a_tar() {
    use std::io::Write;
    let t = TempTree::new("arc-pack");
    let engine = Engine::new();
    let mut bz = bzip2::write::BzEncoder::new(Vec::new(), bzip2::Compression::best());
    bz.write_all(&tar_of(&[tm(b"d/a.txt", b'0', b"", b"hello\n", None)])).unwrap();
    let bz = bz.finish().unwrap();
    let xz: Vec<u8> = (0..XZ.len() / 2).map(|i| u8::from_str_radix(&XZ[2 * i..2 * i + 2], 16).unwrap()).collect();
    for (name, data) in [("a.tar.bz2", &bz), ("a.tar.xz", &xz)] {
        t.file(name, data);
        assert_eq!(names(&engine, &inside(&t, name, "")), ["d/"]);
        assert_eq!(read(&engine, &inside(&t, name, "d/a.txt")).unwrap(), b"hello\n");
        assert_eq!(facts(&engine, &inside(&t, name, "")).format, by_name(&Text::from(name)).unwrap().name);
        assert!(!facts(&engine, &inside(&t, name, "")).changeable);
        t.file(name, &data[..data.len() / 2]);
        assert!(list(&engine, &inside(&t, name, "")).map(|l| l.len()).unwrap_or(0) == 0);
    }
    // a packing that is not read here has its own answer
    t.file("a.tar", b"\x28\xb5\x2f\xfd and more of it");
    assert_eq!(code(list(&engine, &inside(&t, "a.tar", ""))), PACKING_METHOD);
    // the content says what a file is, whatever it is called
    let probed = |name: &str| probe(engine.shared(), &Location::local(&t.path(name)).unwrap(), &Allowed::none(), &Control::new()).unwrap().map(|f| f.name);
    t.file("doc.odt", &zip_of(&[zm("content", b"")]));
    let mut sfx = b"MZ program".to_vec();
    sfx.extend(zip_of(&[zm("content", b"")]));
    t.file("setup.exe", &sfx);
    t.file("x.bin", &xz);
    t.file("one.gz", &gzip(b"no tar in here"));
    assert_eq!((probed("doc.odt"), probed("setup.exe"), probed("x.bin")), (Some("zip"), Some("zip"), Some("tar.xz")));
    assert_eq!((probed("one.gz"), probed("a.tar")), (None, None));
    assert_eq!(by_name(&Text::from("A.TAR.GZ")).map(|f| f.name), Some("tar.gz"));
    assert_eq!(by_name(&Text::from(".zip")).map(|f| f.name), None);
}

/// A tar with the file `d/a.txt` ("hello\n"), packed by the lzma module of
/// Python.
const XZ: &str = "fd377a585a000004e6d6b4460200210116000000742fe5a3e007ff00485d00320bc8230df163f76937eecb377f197215a98e7e582af5f6e11554e25893f04dc27059ec87983420b459d0ac2861f6f616d52fe61d4cf3d0311164cbe6d9c3c2e04c42caae56f8000006a486441ae28aa700016480100000009c7ecfb1b1c467fb020000000004595a";

#[test]
fn encrypted_and_unknown_members() {
    let t = TempTree::new("arc-crypt");
    let engine = Engine::new();
    t.file(
        "c.zip",
        &zip_of(&[Zm { flags: 1, ..zm("secret", b"0123456789abc") }, Zm { method: Some(14), ..zm("lzma", b"xx") }, zm("plain", b"ok")]),
    );
    assert_eq!(names(&engine, &inside(&t, "c.zip", "")), ["lzma", "plain", "secret"]);
    assert_eq!(code(read(&engine, &inside(&t, "c.zip", "secret"))), ENCRYPTED);
    assert_eq!(code(read(&engine, &inside(&t, "c.zip", "lzma"))), PACKING_METHOD);
    assert_eq!(read(&engine, &inside(&t, "c.zip", "plain")).unwrap(), b"ok");
}

#[test]
fn an_archive_with_too_much_in_it() {
    let t = TempTree::new("arc-limits");
    let engine = Engine::new();
    // names 200 folders deep make a million entries of 5,200 members
    let deep: Vec<Zm> = (0..5_200).map(|i| zm(&format!("{i}{}", "/d".repeat(199)), b"")).collect();
    t.file("n.zip", &zip_of(&deep));
    assert_eq!(code(list(&engine, &inside(&t, "n.zip", ""))), "limit");
    drop(deep);
    // more members than the end of the zip says
    let one = zip_of(&[zm("m", b"")]);
    let (head, record) = (&one[..31], &one[31..31 + 47]);
    let many = MAX_MEMBERS as usize + 1;
    let mut file = head.to_vec();
    file.extend(record.repeat(many));
    le(&mut file, 4, 0x0605_4b50);
    le(&mut file, 4, 0);
    le(&mut file, 4, 1 << 16 | 1);
    le(&mut file, 4, 47 * many as u64);
    le(&mut file, 4, 31);
    le(&mut file, 2, 0);
    t.file("m.zip", &file);
    assert_eq!(code(list(&engine, &inside(&t, "m.zip", ""))), "limit");
    t.file("m.tar", &tm(b"m", b'0', b"", b"", None).repeat(many));
    assert_eq!(code(list(&engine, &inside(&t, "m.tar", ""))), "limit");
    // a link whose text is longer than one may be
    let long = "x".repeat(MAX_LINK as usize + 1);
    t.file("l.zip", &zip_of(&[Zm { mode: 0o120_777, ..zm("l", long.as_bytes()) }]));
    let (p, path) = provider(&engine, &inside(&t, "l.zip", "l"));
    assert_eq!(code(p.read_link(&path, &Control::new())), "corrupt");
    // and more links in a row than are followed
    let row = |n: u32| -> Vec<Zm> {
        let mut out = vec![zm("l0", b"end")];
        out.extend((1..=n).map(|i| Zm { mode: 0o120_777, ..zm(&format!("l{i}"), format!("l{}", i - 1).as_bytes()) }));
        out
    };
    t.file("r.zip", &zip_of(&row(MAX_LINKS + 1)));
    assert_eq!(read(&engine, &inside(&t, "r.zip", &format!("l{MAX_LINKS}"))).unwrap(), b"end");
    assert_eq!(code(read(&engine, &inside(&t, "r.zip", &format!("l{}", MAX_LINKS + 1)))), "loop");
}

#[test]
fn links_are_followed_in_the_archive_only() {
    let t = TempTree::new("arc-links");
    let engine = Engine::new();
    let link = |name: &str, to: &str| Zm { mode: 0o120_777, ..zm(name, to.as_bytes()) };
    t.file("outside.txt", b"outside");
    let abs = t.path("outside.txt").to_string_lossy();
    t.file(
        "l.zip",
        &zip_of(&[
            zm("dir/f", b"found"),
            link("to-dir", "dir"),
            link("dir/up", "../dir/f"),
            link("chain", "to-dir/up"),
            link("out", "../outside.txt"),
            link("abs", &abs),
            link("unc", "\\\\.\\x"),
            link("round", "round2"),
            link("round2", "round"),
        ]),
    );
    assert_eq!(flags(&engine, &inside(&t, "l.zip", "to-dir")), LINK | DIR);
    assert_eq!(flags(&engine, &inside(&t, "l.zip", "chain")), LINK);
    assert_eq!(read(&engine, &inside(&t, "l.zip", "chain")).unwrap(), b"found");
    assert_eq!(read(&engine, &inside(&t, "l.zip", "to-dir/f")).unwrap(), b"found");
    for name in ["out", "abs", "unc", "round", "round2"] {
        assert_eq!(flags(&engine, &inside(&t, "l.zip", name)), LINK | BROKEN, "{name}");
        assert!(["not-found", "loop"].contains(&code(read(&engine, &inside(&t, "l.zip", name))).as_str()), "{name}");
    }
    let (p, path) = provider(&engine, &inside(&t, "l.zip", "out"));
    assert_eq!(p.read_link(&path, &Control::new()).unwrap(), Text::from("../outside.txt"));
}

#[test]
fn an_archive_in_an_archive() {
    let t = TempTree::new("arc-nested");
    let engine = Engine::new();
    let mut data = zip_of(&[zm("deep/f", b"innermost")]);
    for i in 0..5 {
        data = zip_of(&[Zm { deflate: i % 2 == 0, ..zm("in.zip", &data) }]);
    }
    t.file("o.zip", &data);
    let mut at = inside(&t, "o.zip", "");
    let zip = by_name(&Text::from("x.zip")).unwrap();
    for level in 1..=4 {
        assert_eq!(names(&engine, &at), ["in.zip"], "{level}");
        let up = at.clone();
        at = enter(&at.join(&Text::from("in.zip")).unwrap(), zip);
        assert_eq!(at.parent().unwrap(), up);
    }
    assert_eq!(code(list(&engine, &at)), "limit");
    t.file("o.zip", &zip_of(&[zm("in.zip", &zip_of(&[zm("deep/f", b"innermost")]))]));
    let inner = enter(&inside(&t, "o.zip", "in.zip"), zip);
    let f = inner.join(&Text::from("deep")).unwrap().join(&Text::from("f")).unwrap();
    assert_eq!(read(&engine, &f).unwrap(), b"innermost");
    assert!(!facts(&engine, &inner).changeable);
    let (p, path) = provider(&engine, &f);
    assert_eq!(code(p.remove(&path, &Control::new())), ARCHIVE_FIXED);
    // one that says it is longer than may be read into memory
    let n = MAX_NESTED + 1;
    t.file("o.zip", &zip_of(&[Zm { size: Some(n), deflate: true, ..zm("in.zip", b"x") }]));
    assert_eq!(code(list(&engine, &inner)), "limit");
}

#[test]
fn a_viewer_goes_anywhere_and_sees_a_new_file() {
    let t = TempTree::new("arc-view");
    let engine = Engine::new();
    let data: Vec<u8> = (0..11_000_000u32).map(|i| (i >> 9) as u8 ^ (i * 7) as u8).collect();
    let member = Zm { deflate: true, ..zm("m", &data) };
    t.file("v.zip", &zip_of(&[member]));
    t.file("v.tar.gz", &gzip(&tar_of(&[tm(b"m", b'0', b"", &data, None)])));
    for name in ["v.zip", "v.tar.gz"] {
        let mut r = engine.reader(&inside(&t, name, "m"), &Allowed::none()).unwrap();
        let mut buf = vec![0; 1000];
        for at in [10_999_500usize, 0, 9_000_000, 5, 4_500_000] {
            let n = r.read_at(at as u64, &mut buf).unwrap();
            assert_eq!(buf[..n], data[at..(at + 1000).min(data.len())], "{name} {at}");
        }
        // the reader does not hold the file: another one takes its place
        std::fs::remove_file(t.native(name)).unwrap();
        let new = if name == "v.zip" { zip_of(&[zm("m", b"new")]) } else { gzip(&tar_of(&[tm(b"m", b'0', b"", b"new", None)])) };
        t.file(name, &new);
        assert_eq!(r.refresh().unwrap(), Some(3));
        assert_eq!((r.read_at(0, &mut buf).unwrap(), &buf[..3]), (3, &b"new"[..]));
    }
}

#[test]
fn damaged_bytes_anywhere_do_no_harm() {
    let t = TempTree::new("arc-noise");
    let engine = Engine::new();
    let link = Zm { mode: 0o120_777, ..zm("l", b"d/a") };
    let zip = zip_of(&[zm("d/a", b"alpha"), Zm { deflate: true, ..zm("d/b", &[5; 3000]) }, link, Zm { wide: true, ..zm("w", b"wide") }]);
    let pax = tm(b"pax", b'x', b"", b"13 path=long\n", None);
    let tar = tar_of(&[tm(b"d/a", b'0', b"", b"alpha", None), pax, tm(b"x", b'0', b"", &[5; 700], None), tm(b"l", b'2', b"d/a", b"", None)]);
    let gz = gzip(&tar);
    let mut x = 99u32;
    let mut next = |n: usize| {
        x = x.wrapping_mul(1_103_515_245).wrapping_add(12_345);
        (x >> 8) as usize % n
    };
    for round in 0..1500 {
        let (name, good) = [("n.zip", &zip), ("n.tar", &tar), ("n.tar.gz", &gz)][round % 3];
        let mut bad = good.clone();
        for _ in 0..1 + next(4) {
            let at = next(bad.len());
            bad[at] = [0, 0xff, 0x7f, next(256) as u8][next(4)];
        }
        t.file(name, &bad);
        let root = inside(&t, name, "");
        // whatever comes, it is an answer, and every member can be asked for
        let mut todo = vec![root];
        while let Some(at) = todo.pop() {
            for e in list(&engine, &at).unwrap_or_default() {
                let to = at.join(&e.name).unwrap();
                if e.flags & (DIR | LINK) == DIR {
                    todo.push(to);
                } else if let Ok(data) = read(&engine, &to) {
                    assert!(data.len() < 100_000);
                }
            }
        }
    }
}

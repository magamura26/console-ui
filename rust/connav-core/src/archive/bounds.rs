//! Tests of what an archive may cost: decoders that fail, the time and the
//! memory a file can take, and heads that say one thing and mean another.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc;
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::index::{Index, Node, What};
use super::source::{Blob, Decoded, Deflated, Memory, Packing, Stream};
use super::tests::{code, facts, flags, gzip, inside, le, list, names, provider, read, tar_of, tm, zip_of, zm, Zm};
use super::*;
use crate::engine::Engine;
use crate::error::{Code, Error};
use crate::ops::CHANGED;
use crate::provider::{Origin, Reader, BROKEN, LINK, SPECIAL};
use crate::testutil::TempTree;

/// A tar with one member `big` of 1 MiB of zeros, in two xz streams (the
/// first 1512 bytes, the rest); the second is cut after 26 bytes. Made by
/// the lzma module of Python.
pub const CUT: &str = "fd377a585a000004e6d6b4460200210116000000742fe5a3e005e700345d00311a491272fa1adbc2394edd512a7e1c53b9677ec63f29a4ff12fc8e905d91fd333f9ae467e5072c2d41fb43e0ae8dc6c3e9a80000b4fe5925d691be08000150e80b00000035d77e00b1c467fb020000000004595afd377a585a000004e6d6b4460200210116000000742fe5a3f012";
/// The same form, whole, with a member of 200,000 bytes.
const SEED: &str = "fd377a585a000004e6d6b4460200210116000000742fe5a3e005e7003c5d00311a491272fa1adbc2394edd512a7fec3b0a90acaaf5a1b0d2012f92b2d8f84c61c9708f13896abfa06aa338926f02c9808d725d39c499b61ba99e6000826e2598277e419d000158e80b00000058552decb1c467fb020000000004595afd377a585a000004e6d6b4460200210116000000742fe5a3e31a17006e5d001afffd2a0c045559f1a11ed70a93dd8e215e09a84a2d538194ebb4d1c9119f8a56479a6fdd63f337aa7b1313855da6ae4df2d523ab032567af51a21c72c8fa990f36a58f255ec0de1a78eb90a0c1c514900ec0d23734bfcc94ea06f32bc2b670346c034515e52178eaf444941100000000a4d0efe9257df84e00018a0198b40c00581a0857b1c467fb020000000004595a";
/// A tar with `big` ("abc"), packed with a dictionary of 64 MiB, and the
/// same with one of 96 MiB.
const DICT_64: &str = "fd377a585a0000016922de36020021011c00000010cf58cce027ff00595d00311a491272fa1adbc2394edd512a7a1f526525634439028a630f7555a444cddba7a8c429fadc03bd591e174ad26f643ddb4d55e34a2b8d7f4b0d048df191c168ce4af3800f9986ab3ee453974624c33d7eed6c7f8934de9000000000005ff3ea71000171805000000089b5c0793e300d8b020000000001595a";
const DICT_96: &str = "fd377a585a0000016922de36020021011d00000075a8e474e027ff00595d00311a491272fa1adbc2394edd512a7a1f526525634439028a630f7555a444cddba7a8c429fadc03bd591e174ad26f643ddb4d55e34a2b8d7f4b0d048df191c168ce4af3800f9986ab3ee453974624c33d7eed6c7f8934de9000000000005ff3ea71000171805000000089b5c0793e300d8b020000000001595a";

pub fn unhex(s: &str) -> Vec<u8> {
    (0..s.len() / 2).map(|i| u8::from_str_radix(&s[2 * i..2 * i + 2], 16).unwrap()).collect()
}

/// Runs `f` on a thread of its own: a call that never comes back fails the
/// test and does not hold it.
fn boxed<T: Send + 'static>(what: &str, f: impl FnOnce() -> T + Send + 'static) -> T {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || tx.send(f()));
    rx.recv_timeout(Duration::from_secs(60)).unwrap_or_else(|_| panic!("{what} does not come back"))
}

fn bz(data: &[u8]) -> Vec<u8> {
    use std::io::Write;
    let mut out = bzip2::write::BzEncoder::new(Vec::new(), bzip2::Compression::best());
    out.write_all(data).unwrap();
    out.finish().unwrap()
}

fn blob(data: &[u8]) -> Blob {
    Blob::new(Memory::of(data)).unwrap()
}

fn probed(t: &TempTree, engine: &Engine, name: &str) -> Result<Option<&'static str>> {
    probe(engine.shared(), &Location::local(&t.path(name)).unwrap(), &Allowed::none(), &Control::new()).map(|f| f.map(|f| f.name))
}

// ---------------------------------------------------------------------------
// decoders
// ---------------------------------------------------------------------------

#[test]
fn an_xz_that_is_cut_in_its_second_stream() {
    let t = TempTree::new("arc-xz-cut");
    t.file("cut.tar.xz", &unhex(CUT));
    let at = inside(&t, "cut.tar.xz", "");
    let member = inside(&t, "cut.tar.xz", "big");
    boxed("the cut xz", move || {
        let engine = Engine::new();
        assert_eq!(names(&engine, &at), ["big"]);
        assert_eq!(facts(&engine, &at).left_out, [(Text::new(), "corrupt")]);
        assert_eq!(code(read(&engine, &member)), "corrupt");
        assert_eq!(code(read(&engine, &member)), "corrupt");
    });
    // what is before the damage can be read, in any order, and what is
    // behind it is the same error each time
    boxed("a read of the cut xz", || {
        let ctl = Control::new();
        let mut d = Decoded::new(&blob(&unhex(CUT)), Packing::Xz).unwrap();
        let mut buf = vec![1; 100_000];
        for _ in 0..3 {
            assert_eq!(d.read_at(1000, &mut buf[..512], &ctl).unwrap(), 512);
            assert_eq!(d.read_at(1000, &mut buf, &ctl).unwrap_err().code, Code::Corrupt);
            assert_eq!(d.read_at(1511, &mut buf[..1], &ctl).unwrap(), 1);
            assert_eq!(d.read_at(500_000, &mut buf[..1], &ctl).unwrap_err().code, Code::Corrupt);
        }
    });
}

/// Damage anywhere in a packed tar: every read comes back, and a read that
/// failed fails again.
#[test]
fn damaged_packed_tars_come_back() {
    let data: Vec<u8> = (0..200_000u32).map(|i| (i % 7 * 9) as u8).collect();
    let tar = tar_of(&[tm(b"big", b'0', b"", &data, None)]);
    let mut gz = gzip(&tar[..1512]);
    gz.extend(gzip(&tar[1512..]));
    let mut bz2 = bz(&tar[..1512]);
    bz2.extend(bz(&tar[1512..]));
    let seeds = [(Packing::Xz, unhex(SEED)), (Packing::Gzip, gz), (Packing::Bzip2, bz2)];
    boxed("a damaged tar", move || {
        let ctl = Control::new();
        let mut x = 0x9e37_79b9u32;
        let mut next = |n: usize| {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            x as usize % n
        };
        let mut failed = 0;
        for round in 0..1200 {
            let (packing, good) = &seeds[round % 3];
            let mut bad = good.clone();
            match round / 3 {
                // cut after every byte of the second stream, then noise
                n if n < good.len() / 2 && n < 150 => bad.truncate(good.len() - 1 - n),
                _ => {
                    for _ in 0..1 + next(3) {
                        let at = next(bad.len());
                        bad[at] = [0, 0xff, bad[at] ^ 1 << next(8), next(256) as u8][next(4)];
                    }
                    if next(4) == 0 {
                        bad.truncate(next(bad.len()));
                    }
                }
            }
            let blob = blob(&bad);
            let Ok(mut d) = Decoded::new(&blob, *packing) else { continue };
            let mut buf = vec![0; 50_000];
            for at in [0, 512, 150_000, 1000, 201_000] {
                let first = d.read_at(at, &mut buf, &ctl);
                let again = d.read_at(at, &mut buf, &ctl);
                assert_eq!(first, again, "{packing:?} {round} {at}");
                failed += usize::from(first.is_err());
            }
            let mut stream = Stream::Packed(Box::new(Decoded::new(&blob, *packing).unwrap()));
            let _ = super::tar::read(&mut stream, &ctl);
        }
        assert!(failed > 1000, "{failed}");
    });
}

/// Counts the reads of a file and cancels at one of them.
struct Cancels {
    inner: Box<Memory>,
    ctl: Control,
    at: usize,
    reads: Arc<AtomicUsize>,
}

impl Reader for Cancels {
    fn size(&self) -> Option<u64> {
        self.inner.size()
    }

    fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
        if self.reads.fetch_add(1, Ordering::SeqCst) == self.at {
            self.ctl.cancel();
        }
        self.inner.read_at(offset, buf)
    }
}

/// The error is kept: nothing is unpacked again to find it.
#[test]
fn a_read_that_failed_is_not_done_again() {
    let reads = Arc::new(AtomicUsize::new(0));
    let reader = Cancels { inner: Memory::of(&unhex(CUT)), ctl: Control::new(), at: usize::MAX, reads: reads.clone() };
    let mut d = Decoded::new(&Blob::new(Box::new(reader)).unwrap(), Packing::Xz).unwrap();
    let mut far = || d.read_at(500_000, &mut [0; 10], &Control::new()).unwrap_err().code;
    assert_eq!(far(), Code::Corrupt);
    let before = reads.load(Ordering::SeqCst);
    assert!(before > 0);
    assert_eq!((far(), reads.load(Ordering::SeqCst)), (Code::Corrupt, before));
}

/// Files that give nothing for all they hold: a decoder goes through them
/// in one call, and a cancel ends that call.
#[test]
fn a_cancel_ends_a_long_decode() {
    let xz = unhex(DICT_64);
    // a stream without a block: head, index, foot
    let mut empty_xz = xz[..12].to_vec();
    empty_xz.extend([0, 0, 0, 0]);
    empty_xz.extend(crc32fast::hash(&[0, 0, 0, 0]).to_le_bytes());
    let foot = [0u8, 0, 0, 0, 0, 1];
    empty_xz.extend(crc32fast::hash(&foot).to_le_bytes());
    empty_xz.extend(foot);
    empty_xz.extend(b"YZ");
    let cases = [(Packing::Gzip, gzip(b"")), (Packing::Bzip2, bz(b"")), (Packing::Xz, empty_xz)];
    for (packing, part) in cases {
        // (each part of a gzip is read for itself)
        let size = if packing == Packing::Gzip { 100 << 10 } else { 3 << 20 };
        let file = part.repeat(size / part.len());
        let blob = |ctl: &Control, at: usize| {
            let reads = Arc::new(AtomicUsize::new(0));
            let reader = Cancels { inner: Memory::of(&file), ctl: ctl.clone(), at, reads: reads.clone() };
            (Blob::new(Box::new(reader)).unwrap(), reads)
        };
        let ctl = Control::new();
        let (b, reads) = blob(&ctl, 20);
        let mut d = Decoded::new(&b, packing).unwrap();
        assert_eq!(d.read_at(0, &mut [0; 10], &ctl).unwrap_err().code, Code::Cancelled, "{packing:?}");
        let n = reads.load(Ordering::SeqCst);
        assert!((21..=26).contains(&n), "{packing:?} {n}");
        // a cancel says nothing about the file: the next one may read it
        if packing == Packing::Gzip {
            assert_eq!(d.read_at(0, &mut [0; 10], &Control::new()).unwrap(), 0);
        }
        let few = part.repeat(3);
        let mut d = Decoded::new(&super::bounds::blob(&few), packing).unwrap();
        assert_eq!(d.read_at(0, &mut [0; 10], &ctl).unwrap_err().code, Code::Cancelled);
        assert_eq!(d.read_at(0, &mut [0; 10], &Control::new()).unwrap(), 0, "{packing:?}");
        // the same for a time limit
        let late = Control::with_timeout(Duration::ZERO);
        assert_eq!(d.read_at(5, &mut [0; 10], &late).unwrap_err().code, Code::TimedOut);
    }
    // a member of a zip: blocks without a byte
    let ctl = Control::new();
    let reads = Arc::new(AtomicUsize::new(0));
    let blocks = [0, 0, 0, 0xff, 0xff].repeat((3 << 20) / 5);
    let blob = Blob::new(Box::new(Cancels { inner: Memory::of(&blocks), ctl: ctl.clone(), at: 4, reads: reads.clone() })).unwrap();
    let mut d = Deflated::new(&blob, 0, blob.len, false);
    assert_eq!(d.read(&mut [0; 10], &ctl).unwrap_err().code, Code::Cancelled);
    assert!(reads.load(Ordering::SeqCst) <= 6);
}

#[test]
fn a_time_limit_ends_a_call() {
    let t = TempTree::new("arc-late");
    let engine = Engine::new();
    // 1 GiB of zeros in a gzip of a megabyte: some seconds of work
    let part = gzip(&vec![0; 16 << 20]);
    let mut file = gzip(&tm(b"m", b'0', b"", b"", Some(b"07777777777")));
    file.extend(part.repeat(64));
    t.file("z.tar.gz", &file);
    let (p, path) = provider(&engine, &inside(&t, "z.tar.gz", ""));
    let began = Instant::now();
    let e = p.archive(&[path], false, &Control::with_timeout(Duration::from_millis(100))).unwrap_err();
    assert_eq!((e.code, e.code.as_str()), (Code::TimedOut, "timed-out"));
    assert!(began.elapsed() < Duration::from_secs(10), "{:?}", began.elapsed());
    // `probe` too, also where it looks for a zip behind something else
    t.file("x.bin", &[&[7; 600], &zip_of(&[zm("a", b"a")])[..]].concat());
    assert_eq!(probed(&t, &engine, "x.bin").unwrap(), Some("zip"));
    for name in ["z.tar.gz", "x.bin"] {
        let e = probe(engine.shared(), &Location::local(&t.path(name)).unwrap(), &Allowed::none(), &Control::with_timeout(Duration::ZERO));
        assert_eq!(code(e.map(|_| ())), "timed-out", "{name}");
    }
}

/// `data` with the four bytes from `to` on set to the check sum of the
/// bytes `from..to`.
fn summed(mut data: Vec<u8>, from: usize, to: usize) -> Vec<u8> {
    let sum = crc32fast::hash(&data[from..to]).to_le_bytes();
    data[to..to + 4].copy_from_slice(&sum);
    data
}

#[test]
fn what_the_xz_decoder_does_not_take() {
    let t = TempTree::new("arc-xz-odd");
    let engine = Engine::new();
    let good = unhex(DICT_64);
    let answer = |data: &[u8]| {
        t.file("a.tar.xz", data);
        list(&engine, &inside(&t, "a.tar.xz", "")).map(|l| l.len()).map_err(|e| e.code.as_str())
    };
    // the largest dictionary, and the next one
    assert_eq!(answer(&good), Ok(1));
    assert_eq!(read(&engine, &inside(&t, "a.tar.xz", "big")).unwrap(), b"abc");
    assert_eq!(answer(&unhex(DICT_96)), Err("limit"));
    assert_eq!(code(probed(&t, &engine, "a.tar.xz")), "limit");
    // a check sum of another kind, and a filter nobody knows
    let mut check = good.clone();
    check[7] = 2;
    assert_eq!(answer(&check), Err(NOT_AN_ARCHIVE_OR_CORRUPT), "a head whose own check sum is wrong is damage");
    assert_eq!(answer(&summed(check, 6, 8)), Err(PACKING_METHOD));
    let mut filter = good.clone();
    filter[14] = 0x0c;
    assert_eq!(answer(&summed(filter, 12, 20)), Err(PACKING_METHOD));
    assert_eq!(code(probed(&t, &engine, "a.tar.xz")), PACKING_METHOD);
    // reserved bits of a block
    let mut bits = good.clone();
    bits[13] = 0x04;
    assert_eq!(answer(&summed(bits, 12, 20)), Err(PACKING_METHOD));
    // damage stays damage
    let mut bad = good;
    bad[40] ^= 0x10;
    assert_eq!(answer(&bad), Err(NOT_AN_ARCHIVE_OR_CORRUPT));
}

/// A location in a file that is damaged at its start.
const NOT_AN_ARCHIVE_OR_CORRUPT: &str = "corrupt";

// ---------------------------------------------------------------------------
// memory
// ---------------------------------------------------------------------------

/// `key=value` as a pax record.
fn record(key: &str, value: &str) -> Vec<u8> {
    let body = format!(" {key}={value}\n");
    let mut n = body.len() + 1;
    while n.to_string().len() + body.len() != n {
        n += 1;
    }
    format!("{n}{body}").into_bytes()
}

fn pax(records: &[(&str, &str)]) -> Vec<u8> {
    tm(b"pax", b'x', b"", &records.iter().flat_map(|(k, v)| record(k, v)).collect::<Vec<u8>>(), None)
}

#[test]
fn names_of_owners_have_a_length() {
    let t = TempTree::new("arc-owner");
    let engine = Engine::new();
    let (long, longer) = ("o".repeat(MAX_OWNER), "p".repeat(MAX_OWNER + 1));
    let far_too_long = "n/".repeat(MAX_NAME);
    t.file(
        "o.tar",
        &tar_of(&[
            pax(&[("uname", &long), ("gname", &longer)]),
            tm(b"a", b'0', b"", b"a", None),
            pax(&[("uname", &longer), ("gname", &long)]),
            tm(b"b", b'0', b"", b"b", None),
            pax(&[("path", &far_too_long)]),
            tm(b"c", b'0', b"", b"c", None),
        ]),
    );
    let root = inside(&t, "o.tar", "");
    let found: Vec<_> = list(&engine, &root).unwrap().into_iter().map(|e| e.stat.unwrap()).map(|s| (s.owner, s.group)).collect();
    let long = Some(Arc::new(Text::from(long.as_str())));
    assert_eq!(found, [(long.clone(), None), (None, long)]);
    // the name of a member that is left out is kept, but not all of it
    let left = facts(&engine, &root).left_out;
    assert_eq!((left.len(), left[0].1), (1, "limit"));
    assert!(left[0].0.len() <= MAX_NAME && far_too_long.starts_with(&left[0].0.to_string_lossy()));
}

#[test]
fn the_texts_of_an_archive_have_a_bound() {
    // counted: the names (twice, in the tree and in its table), the texts
    // of links, the owners once each
    let weight = |members: &[Vec<u8>]| {
        let mut stream = Stream::Plain(blob(&tar_of(members)));
        super::tar::read(&mut stream, &Control::new()).unwrap().index.weight()
    };
    let owned = |name: &[u8], owner: &str| [pax(&[("uname", owner)]), tm(name, b'0', b"", b"", None)].concat();
    let one = weight(&[tm(b"a", b'0', b"", b"", None)]);
    assert_eq!(weight(&[tm(b"abcd", b'0', b"", b"", None)]), one + 6);
    assert_eq!(weight(&[tm(b"a", b'2', b"1234567", b"", None)]), one + 7);
    assert_eq!(weight(&[owned(b"a", "somebody")]), one + 8);
    let two = weight(&[owned(b"a", "somebody"), owned(b"b", "somebody")]);
    assert_eq!(weight(&[owned(b"a", "somebody"), owned(b"b", "nobody")]), two + 6);
    // a member that is there twice has one text
    let again = [tm(b"a", b'2', b"1234567", b"", None), tm(b"a", b'2', b"123", b"", None)];
    assert_eq!(weight(&again), one + 3);
    let mut index = Index::default();
    index.hold(MAX_TEXT as usize).unwrap();
    assert_eq!(index.insert(0, &Text::from("a"), Node::new(What::File)).unwrap_err().code, Code::Limit);

    let most = MAX_TEXT as usize / 60_005;
    for (entries, fits) in [(most, true), (most + 1, false)] {
        let r = super::zip::read(&blob(&heavy_zip(entries)), &Control::new()).map(|(zip, _)| zip.records.len()).map_err(|e| e.code);
        assert_eq!(r, if fits { Ok(entries) } else { Err(Code::Limit) });
    }
}

/// A zip whose directory has the member `m` many times, each with an extra
/// field of 60,000 bytes.
fn heavy_zip(entries: usize) -> Vec<u8> {
    let one = zip_of(&[Zm { extra: [vec![9, 9, 0x60, 0xea], vec![0; 60_000]].concat(), ..zm("m", b"") }]);
    let head = 30 + 1 + 60_004;
    let record = &one[head..head + 46 + 1 + 60_004];
    let mut file = record.repeat(entries);
    let size = file.len() as u64;
    le(&mut file, 4, 0x0605_4b50);
    le(&mut file, 4, 0);
    le(&mut file, 4, (entries as u64) << 16 | entries as u64);
    le(&mut file, 4, size);
    le(&mut file, 4, 0);
    le(&mut file, 2, 0);
    file
}

/// Trees of 100 MiB each: two of them stay for the next use, not three.
#[test]
fn the_trees_that_are_kept_have_a_bound() {
    let t = TempTree::new("arc-kept");
    let engine = Engine::new();
    t.file("1.zip", &heavy_zip((100 << 20) / 60_005));
    for name in ["2.zip", "3.zip"] {
        std::fs::hard_link(t.native("1.zip"), t.native(name)).unwrap();
    }
    t.file("small.zip", &zip_of(&[zm("m", b"")]));
    // each reading of a file has a number of its own
    let serial = |name: &str| {
        let (p, path) = provider(&engine, &inside(&t, name, ""));
        p.stat(&path, false, &Control::new()).unwrap().stat.unwrap().dev.unwrap()
    };
    let (one, small, two) = (serial("1.zip"), serial("small.zip"), serial("2.zip"));
    assert_eq!((serial("1.zip"), serial("small.zip"), serial("2.zip")), (one, small, two));
    let three = serial("3.zip");
    // the one that was used last of all goes; a small one is no reason
    assert_eq!((serial("3.zip"), serial("2.zip"), serial("small.zip")), (three, two, small));
    assert_ne!(serial("1.zip"), one);
}

#[test]
fn archives_in_archives_have_one_bound() {
    let t = TempTree::new("arc-held");
    let engine = Engine::new();
    let zip = by_name(&Text::from("x.zip")).unwrap();
    let third = zip_of(&[zm("f", b"innermost")]);
    let second = zip_of(&[zm("c.zip", &third), zm("other", &[1; 5000])]);
    t.file("a.zip", &zip_of(&[zm("b.zip", &second)]));
    let held = |at: &Location| {
        let (p, path) = provider(&engine, at);
        p.open_read(&path, &Control::new()).unwrap().origin().held
    };
    let b = inside(&t, "a.zip", "b.zip");
    let c = enter(&b, zip).join(&Text::from("c.zip")).unwrap();
    let f = enter(&c, zip).join(&Text::from("f")).unwrap();
    assert_eq!((held(&b), held(&c)), (0, second.len() as u64));
    assert_eq!(held(&f), (second.len() + third.len()) as u64);

    // a file that says how much is held for it already
    struct Heavy(Memory, u64);
    impl Reader for Heavy {
        fn size(&self) -> Option<u64> {
            self.0.size()
        }
        fn origin(&self) -> Origin {
            Origin { held: self.1, zone: None }
        }
        fn read_at(&mut self, offset: u64, buf: &mut [u8]) -> Result<usize> {
            self.0.read_at(offset, buf)
        }
    }
    let nested = provider(&engine, &b).0;
    let load = |held: u64| {
        let reader = Box::new(Heavy(*Memory::of(&[5; 1000]), held));
        super::live::blob_of(&nested, reader, &Control::new()).map(|b| (b.len, b.origin.held)).map_err(|e| e.code)
    };
    assert_eq!(load(MAX_NESTED - 1000), Ok((1000, MAX_NESTED)));
    assert_eq!(load(MAX_NESTED - 999), Err(Code::Limit));
    // pieces: more than one, read over their edges
    let data: Vec<u8> = (0..(5 << 19) + 3).map(|i: u32| (i >> 7) as u8 ^ i as u8).collect();
    let mut m = Memory::new(Origin::default());
    data.chunks(300_000).for_each(|d| m.push(d));
    let blob = Blob::new(Box::new(m)).unwrap();
    let mut buf = vec![0; 2 << 20];
    assert_eq!((blob.len, blob.read_at(1_000_000, &mut buf).unwrap()), (data.len() as u64, data.len() - 1_000_000));
    assert!(buf[..data.len() - 1_000_000] == data[1_000_000..]);
}

// ---------------------------------------------------------------------------
// hard links, zeros
// ---------------------------------------------------------------------------

#[test]
fn bytes_that_hard_links_share_are_there_once() {
    let t = TempTree::new("arc-hard");
    let engine = Engine::new();
    let mut members = vec![tm(b"d/data", b'0', b"", &[3; 100_000], None), tm(b"other", b'0', b"", &[4; 50_000], None)];
    members.extend((0..300).map(|i| tm(format!("l/{i}").as_bytes(), b'1', b"d/data", b"", None)));
    t.file("h.tar", &tar_of(&members));
    let file = t.read("h.tar").len() as u64;
    let of = |member: &str| facts(&engine, &inside(&t, "h.tar", member));
    let all = of("");
    assert_eq!((all.files, all.bytes), (302, 301 * 100_000 + 50_000));
    // 150,000 bytes of it, and what the heads and the rounding take
    assert!(all.packed >= 150_000 && all.packed <= file, "{} of {file}", all.packed);
    let links = of("l");
    assert_eq!((links.files, links.bytes), (300, 300 * 100_000));
    assert!((99_000..=101_000).contains(&links.packed), "{}", links.packed);
    // several places together, one of them twice
    let (p, _) = provider(&engine, &inside(&t, "h.tar", ""));
    let paths: Vec<Text> = ["l/1", "l/2", "d", "l/1"].iter().map(|m| provider(&engine, &inside(&t, "h.tar", m)).1).collect();
    let f = p.archive(&paths, false, &Control::new()).unwrap().unwrap();
    assert_eq!((f.files, f.bytes, f.packed), (4, 400_000, links.packed));
    // a place in another archive is no place here
    t.file("x.tar", &t.read("h.tar"));
    let far = provider(&engine, &inside(&t, "x.tar", "d")).1;
    assert_eq!(code(p.archive(&[paths[0].clone(), far], false, &Control::new())), "invalid-argument");
}

#[test]
fn links_count_as_what_they_lead_to_when_they_are_followed() {
    let t = TempTree::new("arc-follow");
    let engine = Engine::new();
    let link = |name: &str, to: &str| Zm { mode: 0o120_777, ..zm(name, to.as_bytes()) };
    t.file("f.zip", &zip_of(&[zm("d/data", &[3; 1000]), link("a/1", "../d/data"), link("a/2", "../d"), link("a/3", "../d"), link("a/up", "..")]));
    let (p, path) = provider(&engine, &inside(&t, "f.zip", "a"));
    let of = |follow| p.archive(std::slice::from_ref(&path), follow, &Control::new()).unwrap().unwrap();
    let plain = of(false);
    assert_eq!((plain.files, plain.bytes), (4, 9 + 4 + 4 + 2));
    // `1` is the file; `d` for `2`, and again for `3`; the root for `up`,
    // with `d` once more and without `a`, which is entered already
    let f = of(true);
    assert_eq!((f.files, f.folders, f.bytes, f.packed), (4, 4, 4000, 1000));
    // every link to the folder is one more
    let mut list = vec![zm("d/data", &[3; 1000])];
    list.extend((0..50).map(|i| link(&format!("a/{i}"), "../d")));
    t.file("g.zip", &zip_of(&list));
    let (p, path) = provider(&engine, &inside(&t, "g.zip", "a"));
    let f = p.archive(&[path], true, &Control::new()).unwrap().unwrap();
    assert_eq!((f.files, f.folders, f.bytes, f.packed), (50, 50, 50_000, 1000));
}

#[test]
fn what_the_facts_of_a_file_say_about_changing_it() {
    use crate::provider::Stat;
    let of = |attrs: u32, mode: Option<u32>, uid: Option<u32>| super::live::is_read_only(&Stat { attrs, mode, uid, ..Stat::default() });
    // Windows: the bit, and none of the others
    assert!(of(0x1, None, None) && of(0x21, None, None) && !of(0x20, None, None) && !of(0, None, None));
    #[cfg(unix)]
    {
        let me = crate::sys::unix::euid();
        assert!(of(0, Some(0o100_444), Some(me)) && !of(0, Some(0o100_644), Some(me)));
        // of another user: only what others or a group may write can be
        // written, but root may
        assert_eq!(of(0, Some(0o100_644), Some(me + 1)), me != 0);
        assert!(!of(0, Some(0o100_664), Some(me + 1)) && !of(0, Some(0o100_646), Some(me + 1)));
    }
}

/// A file that gets shorter while a member of it is read: the end of the
/// file is not the end of the member.
#[test]
fn a_tar_that_is_cut_while_it_is_read() {
    let t = TempTree::new("arc-shrinks");
    let engine = Engine::new();
    t.file("s.tar", &tar_of(&[tm(b"f", b'0', b"", &[7; 100_000], None)]));
    let (p, path) = provider(&engine, &inside(&t, "s.tar", "f"));
    let mut reader = p.open_read(&path, &Control::new()).unwrap();
    let mut buf = vec![0; 50_000];
    assert_eq!(reader.read_at(0, &mut buf).unwrap(), 50_000);
    std::fs::OpenOptions::new().write(true).open(t.native("s.tar")).unwrap().set_len(80_000).unwrap();
    assert_eq!(code(reader.read_at(50_000, &mut buf)), "corrupt");
    assert_eq!(code(reader.read_at(90_000, &mut buf)), "corrupt");
}

/// A file is written, read as an archive, and written again with as many
/// bytes, all at once: the clock goes in steps, and the time of the file may
/// be the same.
#[test]
fn an_archive_that_is_written_twice_within_a_step_of_the_clock() {
    let t = TempTree::new("arc-same-time");
    let engine = Engine::new();
    for i in 0..200 {
        let name = format!("n{i:03}");
        t.file("b.tar", &tar_of(&[tm(name.as_bytes(), b'0', b"", b"x", None)]));
        assert_eq!(names(&engine, &inside(&t, "b.tar", "")), [name]);
    }
}

#[test]
fn zeros_are_a_tar_only_when_they_are_few() {
    let t = TempTree::new("arc-zeros");
    let engine = Engine::new();
    for (n, tar) in [(512, false), (1023, false), (1024, true), (10_240, true), (10_241, false), (100_000, false)] {
        let zeros = vec![0; n];
        t.file("z.tar", &zeros);
        t.file("z.tar.gz", &gzip(&zeros));
        assert_eq!(probed(&t, &engine, "z.tar").unwrap(), tar.then_some("tar"), "{n}");
        assert_eq!(probed(&t, &engine, "z.tar.gz").unwrap(), tar.then_some("tar.gz"), "{n}");
        for name in ["z.tar", "z.tar.gz"] {
            let found = list(&engine, &inside(&t, name, "")).map(|l| l.len()).map_err(|e| e.code.as_str());
            assert_eq!(found, if tar { Ok(0) } else { Err(NOT_AN_ARCHIVE) }, "{name} {n}");
        }
    }
    let mut odd = vec![0; 4096];
    odd[4000] = 1;
    t.file("z.tar", &odd);
    assert_eq!(probed(&t, &engine, "z.tar").unwrap(), None);
}

// ---------------------------------------------------------------------------
// heads
// ---------------------------------------------------------------------------

#[test]
fn heads_of_a_tar_that_do_not_fit() {
    let t = TempTree::new("arc-heads");
    let engine = Engine::new();
    // a hard link to a folder or to a link has no bytes to share
    let long = "x".repeat(MAX_LINK as usize + 1);
    t.file(
        "h.tar",
        &tar_of(&[
            tm(b"d/", b'5', b"", b"", None),
            tm(b"to-d", b'2', b"d", b"", None),
            tm(b"hard-d", b'1', b"d", b"", None),
            tm(b"hard-l", b'1', b"to-d", b"", None),
            pax(&[("linkpath", &long)]),
            tm(b"long", b'2', b"short", b"", None),
            pax(&[("linkpath", &long[1..])]),
            tm(b"fits", b'2', b"short", b"", None),
        ]),
    );
    let root = inside(&t, "h.tar", "");
    for name in ["hard-d", "hard-l"] {
        assert_eq!(code(read(&engine, &inside(&t, "h.tar", name))), "corrupt", "{name}");
    }
    assert_eq!(names(&engine, &root), ["d/", "fits", "hard-d", "hard-l", "to-d/"]);
    assert_eq!(facts(&engine, &root).left_out, [(Text::from("long"), "limit")]);

    // links, folders and devices have no data, whatever their size says:
    // the next head is right behind them
    for kind in b'1'..=b'6' {
        t.file("k.tar", &tar_of(&[tm(b"odd", kind, b"x", b"", Some(b"00000002000")), tm(b"after", b'0', b"", b"ok", None)]));
        assert_eq!(read(&engine, &inside(&t, "k.tar", "after")).unwrap(), b"ok", "{}", kind as char);
        assert_eq!(facts(&engine, &inside(&t, "k.tar", "")).left_out_count, 0, "{}", kind as char);
    }

    // a size that is no size: the member is not there, and what is before
    // it is
    for size in ["9223372036854775808", "18446744073709551615", "-1", "x"] {
        t.file("p.tar", &tar_of(&[tm(b"a", b'0', b"", b"a", None), pax(&[("size", size)]), tm(b"b", b'0', b"", b"b", None)]));
        assert_eq!(names(&engine, &inside(&t, "p.tar", "")), ["a"], "{size}");
        assert_eq!(facts(&engine, &inside(&t, "p.tar", "")).left_out, [(Text::new(), "corrupt")], "{size}");
    }
}

#[test]
fn a_link_does_not_lead_out_of_the_root() {
    let t = TempTree::new("arc-up");
    let engine = Engine::new();
    let link = |name: &str, to: &str| Zm { mode: 0o120_777, ..zm(name, to.as_bytes()) };
    // the member it would find, were the folder above the root the root
    t.file("u.zip", &zip_of(&[zm("a", b"a"), link("out", "../a"), link("d/out", "../../a"), link("d/in", "../a")]));
    for (name, there) in [("out", false), ("d/out", false), ("d/in", true)] {
        let at = inside(&t, "u.zip", name);
        assert_eq!(flags(&engine, &at) & (LINK | BROKEN) == LINK, there, "{name}");
        assert_eq!(read(&engine, &at).is_ok(), there, "{name}");
    }
}

#[test]
fn heads_of_a_zip_that_do_not_agree() {
    let t = TempTree::new("arc-zip-heads");
    let engine = Engine::new();
    // a better name that belongs to other bytes is not one
    let mut other = zm("plain", b"x");
    let mut field = vec![1];
    field.extend(crc32fast::hash(b"other").to_le_bytes());
    field.extend(b"better");
    le(&mut other.extra, 2, 0x7075);
    le(&mut other.extra, 2, field.len() as u64);
    other.extra.extend(field);
    t.file("n.zip", &zip_of(&[other]));
    assert_eq!(names(&engine, &inside(&t, "n.zip", "")), ["plain"]);

    // pipes and devices are shown and not read
    let odd: Vec<Zm> = [0o010_644, 0o020_644, 0o060_644, 0o140_644].iter().map(|&mode| Zm { mode, ..zm(&format!("{mode:o}"), b"") }).collect();
    t.file("s.zip", &zip_of(&odd));
    let found = list(&engine, &inside(&t, "s.zip", "")).unwrap();
    assert_eq!(found.iter().filter(|e| e.flags & SPECIAL != 0).count(), 4);
    assert_eq!(code(read(&engine, &inside(&t, "s.zip", "10644"))), "unsupported");

    // the local head: another name, and an extra field that pushes the
    // bytes into the next member. The data of `a` is as it should be, so
    // only the head tells.
    let good = zip_of(&[zm("a", b"aaaa"), zm("b", b"bbbb")]);
    let head = |data: &[u8]| {
        let blob = blob(data);
        let (zip, _) = super::zip::read(&blob, &Control::new()).unwrap();
        super::zip::local_head(&blob, &zip.records[0]).map(|(_, _, data)| data).map_err(|e| e.code)
    };
    assert_eq!(head(&good), Ok(31));
    let mut named = good.clone();
    named[30] = b'c';
    assert_eq!(head(&named), Err(Code::Corrupt));
    for extra in [1, 200] {
        let mut pushed = good.clone();
        pushed[28] = extra;
        assert_eq!(head(&pushed), Err(Code::Corrupt), "{extra}");
    }
}

#[test]
fn a_folder_is_no_archive() {
    let t = TempTree::new("arc-is-folder");
    t.dir("d.zip");
    let engine = Engine::new();
    assert_eq!(code(list(&engine, &inside(&t, "d.zip", ""))), "is-a-directory");
}

/// The mode and the checks of new members, through the provider.
#[test]
fn what_a_new_member_may_be() {
    let t = TempTree::new("arc-new");
    let engine = Engine::new();
    t.file("w.zip", &zip_of(&[zm("d/a", b"a")]));
    let ctl = Control::new();
    let at = |member: &str| provider(&engine, &inside(&t, "w.zip", member));
    // names this module would not show again
    for name in ["C:x", "a\\..\\b", "..\\b"] {
        let (p, path) = at(name);
        assert_eq!(code(p.mkdir(&path, &ctl)), "invalid-name", "{name}");
    }
    // below the root a letter with a colon is a name
    let (p, path) = at("d/C:x");
    p.mkdir(&path, &ctl).unwrap();
    // too long, and too deep
    let (p, root) = at("");
    let batch = p.batch(&root, &ctl).unwrap().unwrap();
    // folders in each other until one is refused; each takes its slash too
    for (name, fit) in [("e".to_string(), MAX_DEPTH as usize), ("n".repeat(200), MAX_NAME / 201)] {
        let name = Text::from(name.as_str());
        let mut dir = batch.open_dir(&root, &ctl).unwrap().unwrap();
        for level in 1..=fit {
            dir.mkdir(&name, &ctl).unwrap_or_else(|e| panic!("{level}: {e}"));
            dir = dir.open_dir(&name, false, &ctl).unwrap();
        }
        assert_eq!(code(dir.mkdir(&name, &ctl)), "limit");
    }
    drop(batch);
    // the text of a link
    let link = |text: &str| {
        let (p, path) = at("l");
        p.link(crate::provider::LinkKind::Symbolic, &Text::from(text), &path, &ctl)
    };
    assert_eq!(code(link("")), "invalid-name");
    assert_eq!(code(link(&"x".repeat(MAX_LINK as usize + 1))), "invalid-name");
    link(&"x".repeat(MAX_LINK as usize)).unwrap();
    // one member at a time
    let (p, root) = at("");
    let batch = p.batch(&root, &ctl).unwrap().unwrap();
    let dir = batch.open_dir(&root, &ctl).unwrap().unwrap();
    let options = crate::provider::WriteOptions::default();
    let first = dir.open_write(&Text::from("one"), &options, &ctl).unwrap();
    let e: Option<Error> = dir.open_write(&Text::from("two"), &options, &ctl).err();
    assert_eq!(e.map(|e| e.code), Some(Code::Busy));
    first.commit(&crate::provider::Attrs::default()).unwrap();
    dir.open_write(&Text::from("two"), &options, &ctl).unwrap().abort();
}

/// A tar that ends in a member, and a packed one whose packing is whole.
#[test]
fn a_member_that_is_cut_short() {
    let t = TempTree::new("arc-short");
    let engine = Engine::new();
    let whole = tar_of(&[tm(b"a", b'0', b"", b"a", None), tm(b"big", b'0', b"", &[7; 5000], None)]);
    let cut = &whole[..1024 + 512 + 3000];
    t.file("c.tar", cut);
    t.file("c.tar.gz", &gzip(cut));
    t.file("c.tar.bz2", &bz(cut));
    for file in ["c.tar", "c.tar.gz", "c.tar.bz2"] {
        let root = inside(&t, file, "");
        assert_eq!(names(&engine, &root), ["a", "big"], "{file}");
        assert_eq!(facts(&engine, &root).left_out, [(Text::new(), "corrupt")], "{file}");
        // known before its first byte is given
        let (p, path) = provider(&engine, &inside(&t, file, "big"));
        assert_eq!(p.open_read(&path, &Control::new()).err().map(|e| e.code), Some(Code::Corrupt), "{file}");
        assert_eq!(read(&engine, &inside(&t, file, "a")).unwrap(), b"a", "{file}");
    }
}

#[test]
fn a_gzip_head_that_is_cut_short() {
    let head = |flags: u8, more: &[u8]| {
        let data = [&[0x1f, 0x8b, 8, flags, 0, 0, 0, 0, 0, 0xff], more].concat();
        super::source::gzip_head(&blob(&data), 0).map_err(|e| e.code)
    };
    assert_eq!(head(0, b""), Ok(10));
    assert_eq!(head(2, b"ab"), Ok(12));
    assert_eq!(head(4, &[1, 0, 9]), Ok(13));
    assert_eq!(head(8 | 16 | 2, b"n\0c\0ab"), Ok(16));
    for (flags, more) in [(2, &b"a"[..]), (4, &[1]), (4, &[1, 0]), (8, b"name"), (16, b"n"), (0x20, b""), (4, &[0xff, 0xff, 1])] {
        assert_eq!(head(flags, more), Err(Code::Corrupt), "{flags} {more:?}");
    }
}

/// A folder that is open while the file becomes another one.
#[test]
fn a_file_that_changed_is_not_read_with_the_old_tree() {
    let t = TempTree::new("arc-swapped");
    let engine = Engine::new();
    t.file("s.zip", &zip_of(&[zm("a", b"old bytes"), zm("b", b"b")]));
    let root = inside(&t, "s.zip", "");
    // the tree is kept, the file is not
    list(&engine, &root).unwrap();
    let (p, path) = provider(&engine, &root);
    let ctl = Control::new();
    let dir = p.open_dir(&path, true, &ctl).unwrap().unwrap();
    t.file("s.zip", &zip_of(&[zm("b", b"other bytes, more"), zm("a", b"new")]));
    assert_eq!(dir.open_read(&Text::from("a"), false, &ctl).err().map(|e| e.code.as_str()), Some(CHANGED));
    assert_eq!(read(&engine, &inside(&t, "s.zip", "a")).unwrap(), b"new");
}

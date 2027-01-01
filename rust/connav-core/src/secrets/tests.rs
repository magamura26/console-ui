//! Tests of the secret store. All but one use a store with small parameters
//! of Argon2id (`Store::with`, which nothing outside this crate's tests can
//! call); `the_parameters_a_new_file_gets` runs the real ones, twice.
//!
//! Every password here is a word made up for the test.

use std::cell::RefCell;
use std::fs;

use super::*;
use crate::testutil::TempTree;

/// The least Argon2 takes: a key in no time.
const WEAK: Cost = Cost { memory_kib: 8, passes: 1, lanes: 1 };
const MASTER: &str = "walnut-harbour-master";
const OTHER: &str = "pebble-lantern-master";
const FILE: &str = "secrets.json";

type Act = Box<dyn FnMut() -> Result<()>>;

thread_local! {
    /// What `write` runs at one of its seams, on this thread.
    static SEAM: RefCell<Option<(&'static str, Act)>> = const { RefCell::new(None) };
}

/// Called by `write`: after half of the bytes (`half`), and when the new file
/// is whole and written out, before the look at the old one (`whole`).
pub(super) fn seam(at: &str) -> Result<()> {
    let taken = SEAM.with(|seam| seam.borrow_mut().take());
    let Some((stage, mut act)) = taken else { return Ok(()) };
    if stage != at {
        SEAM.with(|seam| *seam.borrow_mut() = Some((stage, act)));
        return Ok(());
    }
    // (taken out: what it does may write a store itself)
    act()
}

/// Runs `act` once at the seam `stage` of the next `write` of this thread.
fn at_seam(stage: &'static str, act: impl FnMut() -> Result<()> + 'static) {
    SEAM.with(|seam| *seam.borrow_mut() = Some((stage, Box::new(act))));
}

fn seam_is_used() -> bool {
    SEAM.with(|seam| seam.borrow().is_none())
}

fn secret(text: &str) -> Secret {
    Secret::new(text.as_bytes())
}

fn store(t: &TempTree) -> Store {
    let store = Store::with(WEAK, WEAK);
    store.set_file(&t.path(FILE)).unwrap();
    store
}

/// A store with its file made, open.
fn made(t: &TempTree) -> Store {
    let store = store(t);
    store.create(&secret(MASTER)).unwrap();
    store
}

fn value(store: &Store, name: &str) -> Option<Vec<u8>> {
    store.get(name).unwrap().map(|v| v.bytes().to_vec())
}

fn code<T: fmt::Debug>(result: Result<T>) -> &'static str {
    result.unwrap_err().code.as_str()
}

fn text(t: &TempTree) -> String {
    String::from_utf8(t.read(FILE)).unwrap()
}

/// The hex text of the item `name` in the file.
fn sealed(t: &TempTree, name: &str) -> String {
    let text = text(t);
    let start = text.find(&format!("\"{name}\": \"")).unwrap_or_else(|| panic!("no {name} in the file")) + name.len() + 5;
    text[start..start + text[start..].find('"').unwrap()].to_string()
}

fn names(t: &TempTree) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(t.native("")).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    names
}

/// The hex text with the byte `at` changed.
fn flipped(hex_text: &str, at: usize) -> String {
    let mut bytes = unhex(hex_text).unwrap();
    bytes[at] ^= 1;
    hex(&bytes)
}

#[test]
fn a_round_trip() {
    let t = TempTree::new("secrets-round");
    let store = store(&t);
    assert_eq!(store.state(), State::None);
    assert!(!store.has("site:one").unwrap());
    assert_eq!(code(store.unlock(&secret(MASTER))), "not-found");
    assert_eq!(code(store.put("site:one", &secret("x"))), "not-found");
    store.create(&secret(MASTER)).unwrap();
    assert_eq!(store.state(), State::Open);
    assert_eq!(code(store.create(&secret(MASTER))), "exists");
    assert_eq!(value(&store, "site:one"), None);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    store.put("key:/home/me/.ssh/id_ed25519", &secret("violet-anchor")).unwrap();
    assert!(store.has("site:one").unwrap());
    assert!(!store.has("site:two").unwrap());
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    // over what was there
    store.put("site:one", &secret("amber-thimble")).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"amber-thimble"[..]));
    // locked: the names are still there, the values are not
    store.lock();
    assert_eq!(store.state(), State::Locked);
    assert_eq!(code(store.get("site:one")), LOCKED);
    assert_eq!(code(store.get("no:such")), LOCKED);
    assert_eq!(code(store.put("site:one", &secret("x"))), LOCKED);
    assert!(store.has("site:one").unwrap());
    // another engine, later
    let again = Store::with(WEAK, WEAK);
    again.set_file(&t.path(FILE)).unwrap();
    assert_eq!(again.state(), State::Locked);
    again.unlock(&secret(MASTER)).unwrap();
    assert_eq!(again.state(), State::Open);
    assert_eq!(value(&again, "site:one").as_deref(), Some(&b"amber-thimble"[..]));
    assert_eq!(value(&again, "key:/home/me/.ssh/id_ed25519").as_deref(), Some(&b"violet-anchor"[..]));
    // an item goes, with or without the key
    assert!(again.drop_item("site:one").unwrap());
    assert!(!again.drop_item("site:one").unwrap());
    assert!(store.drop_item("key:/home/me/.ssh/id_ed25519").unwrap());
    assert_eq!(value(&again, "site:one"), None);
    assert!(!again.has("key:/home/me/.ssh/id_ed25519").unwrap());
    // reset: the file goes, and with it the key
    again.reset().unwrap();
    assert_eq!((again.state(), store.state()), (State::None, State::None));
    assert_eq!(names(&t), Vec::<String>::new());
    again.reset().unwrap();
    assert_eq!(code(again.get("site:one")), "not-found");
}

#[test]
fn a_wrong_master_password() {
    let t = TempTree::new("secrets-wrong");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    store.lock();
    let before = t.read(FILE);
    for wrong in [OTHER, "walnut-harbour-maste", "walnut-harbour-master ", "Walnut-harbour-master"] {
        assert_eq!(code(store.unlock(&secret(wrong))), WRONG, "{wrong}");
        assert_eq!(store.state(), State::Locked);
    }
    // an open store stays open with its key when somebody tries a wrong one
    store.unlock(&secret(MASTER)).unwrap();
    assert_eq!(code(store.unlock(&secret(OTHER))), WRONG);
    assert_eq!(code(store.change(&secret(OTHER), &secret("x"))), WRONG);
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    assert_eq!(t.read(FILE), before);
    // an empty one is no master password, and neither is one without an end
    let long = "m".repeat(MAX_MASTER + 1);
    for bad in ["", long.as_str()] {
        assert_eq!(code(store.unlock(&secret(bad))), "invalid-argument");
        assert_eq!(code(store.change(&secret(MASTER), &secret(bad))), "invalid-argument");
        assert_eq!(code(store.change(&secret(bad), &secret(MASTER))), "invalid-argument");
    }
    let fresh = TempTree::new("secrets-empty");
    assert_eq!(code(self::store(&fresh).create(&secret(""))), "invalid-argument");
    assert_eq!(names(&fresh), Vec::<String>::new());
    assert_eq!(t.read(FILE), before);
}

#[test]
fn a_changed_byte_in_an_item_in_the_salt_and_in_the_name() {
    let t = TempTree::new("secrets-byte");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    store.put("site:two", &secret("violet-anchor")).unwrap();
    let good = text(&t);
    let put_back = || t.file(FILE, good.as_bytes());
    // an item: its nonce, its bytes, its tag
    let one = sealed(&t, "site:one");
    for at in [0, NONCE_LEN - 1, NONCE_LEN, NONCE_LEN + 20, NONCE_LEN + PAD - 1, NONCE_LEN + PAD, NONCE_LEN + PAD + TAG_LEN - 1] {
        t.file(FILE, good.replace(&one, &flipped(&one, at)).as_bytes());
        let e = store.get("site:one").unwrap_err();
        assert_eq!((e.code, e.detail.as_deref()), (Code::Corrupt, Some("the secret store: an item does not open under its name")), "{at}");
        assert_eq!(value(&store, "site:two").as_deref(), Some(&b"violet-anchor"[..]), "{at}");
    }
    // the name: the item is there under the new one, and does not open
    t.file(FILE, good.replace("\"site:one\"", "\"site:ONE\"").as_bytes());
    assert_eq!(value(&store, "site:one"), None);
    assert!(store.has("site:ONE").unwrap());
    assert_eq!(code(store.get("site:ONE")), "corrupt");
    // an item under another name: the two change places
    let two = sealed(&t, "site:two");
    t.file(FILE, good.replace(&one, "X").replace(&two, &one).replace('X', &two).as_bytes());
    assert_eq!((code(store.get("site:one")), code(store.get("site:two"))), ("corrupt", "corrupt"));
    // the salt, the check item and a parameter: another head than the one the
    // key belongs to, so the store locks; and the master password opens none
    let head = |name: &str| {
        let start = good.find(&format!("\"{name}\": \"")).unwrap() + name.len() + 5;
        good[start..start + good[start..].find('"').unwrap()].to_string()
    };
    let (salt, check) = (head("salt"), head("check"));
    let changed = [
        good.replace(&salt, &flipped(&salt, 0)),
        good.replace(&salt, &flipped(&salt, SALT_LEN - 1)),
        good.replace(&check, &flipped(&check, 0)),
        good.replace(&check, &flipped(&check, NONCE_LEN + 3)),
        good.replace(&check, &flipped(&check, NONCE_LEN + CHECK.len() + TAG_LEN - 1)),
        good.replace("\"passes\": 1", "\"passes\": 2"),
        good.replace("\"memory_kib\": 8", "\"memory_kib\": 16"),
    ];
    for (n, bad) in changed.iter().enumerate() {
        assert_ne!(*bad, good, "{n}");
        put_back();
        store.unlock(&secret(MASTER)).unwrap();
        t.file(FILE, bad.as_bytes());
        assert_eq!(code(store.get("site:one")), LOCKED, "{n}");
        assert_eq!(store.state(), State::Locked, "{n}");
        assert_eq!(code(store.unlock(&secret(MASTER))), WRONG, "{n}");
    }
    put_back();
    store.unlock(&secret(MASTER)).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
}

#[test]
fn another_master_password() {
    let t = TempTree::new("secrets-change");
    let store = made(&t);
    let values = [("site:one", "copper kettle 7"), ("site:two", "violet-anchor"), ("key:C:/keys/id one", "p")];
    for (name, value) in values {
        store.put(name, &secret(value)).unwrap();
    }
    let before = text(&t);
    let old: Vec<String> = ["salt", "check", "site:one", "site:two", "key:C:/keys/id one"].iter().map(|name| sealed(&t, name)).collect();
    store.lock();
    // (locked before: `change` asks for the old one itself, and opens)
    store.change(&secret(MASTER), &secret(OTHER)).unwrap();
    assert_eq!(store.state(), State::Open);
    for (name, value) in values {
        assert_eq!(self::value(&store, name).as_deref(), Some(value.as_bytes()), "{name}");
    }
    // everything in the file is new: salt, check item, every item
    let after = text(&t);
    for part in &old {
        assert!(!after.contains(part.as_str()));
    }
    assert_eq!(before.len(), after.len());
    assert_eq!(names(&t), [FILE]);
    let again = self::store(&t);
    assert_eq!(code(again.unlock(&secret(MASTER))), WRONG);
    again.unlock(&secret(OTHER)).unwrap();
    assert_eq!(value(&again, "site:two").as_deref(), Some(&b"violet-anchor"[..]));
}

/// The plan's "`change` stopped half way leaves the old file whole", and the
/// same of `put` and of `drop_item`: an error while the new file is written,
/// and one when it is whole and not yet renamed.
#[test]
fn a_change_that_is_stopped_leaves_the_old_file_whole() {
    let t = TempTree::new("secrets-stopped");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    store.put("site:two", &secret("violet-anchor")).unwrap();
    let before = t.read(FILE);
    let stop = || Err(Error::new(Code::NoSpace).with_detail("the test stops the write"));
    for stage in ["half", "whole"] {
        for what in ["change", "put", "drop"] {
            at_seam(stage, stop);
            let e = match what {
                "change" => store.change(&secret(MASTER), &secret(OTHER)).unwrap_err(),
                "put" => store.put("site:one", &secret("amber-thimble")).unwrap_err(),
                _ => store.drop_item("site:one").unwrap_err(),
            };
            assert!(seam_is_used(), "{stage} {what}");
            assert_eq!(e.code, Code::NoSpace, "{stage} {what}");
            // the old file, byte for byte, and nothing beside it
            assert_eq!(t.read(FILE), before, "{stage} {what}");
            assert_eq!(names(&t), [FILE], "{stage} {what}");
            // the store that was open is open, with the key of the old file
            assert_eq!(store.state(), State::Open, "{stage} {what}");
            assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]), "{stage} {what}");
            let again = self::store(&t);
            assert_eq!(code(again.unlock(&secret(OTHER))), WRONG, "{stage} {what}");
            again.unlock(&secret(MASTER)).unwrap();
            assert_eq!(value(&again, "site:two").as_deref(), Some(&b"violet-anchor"[..]), "{stage} {what}");
        }
    }
    // and without the stop it goes through
    store.change(&secret(MASTER), &secret(OTHER)).unwrap();
    assert_ne!(t.read(FILE), before);
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
}

#[test]
fn a_file_that_another_program_changed() {
    let t = TempTree::new("secrets-other");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    // while this store writes: nothing is replaced
    let theirs = [t.read(FILE), b"\n".to_vec()].concat();
    let (path, bytes) = (t.native(FILE), theirs.clone());
    at_seam("whole", move || {
        fs::write(&path, &bytes).unwrap();
        Ok(())
    });
    let e = store.put("site:two", &secret("violet-anchor")).unwrap_err();
    assert!(seam_is_used());
    assert_eq!(e.code.as_str(), CHANGED);
    assert_eq!(t.read(FILE), theirs);
    assert_eq!(names(&t), [FILE]);
    assert!(!store.has("site:two").unwrap());
    // the file comes while `create` writes: it stays
    let fresh = TempTree::new("secrets-other-new");
    let late = self::store(&fresh);
    let path = fresh.native(FILE);
    at_seam("whole", move || {
        fs::write(&path, b"somebody else's").unwrap();
        Ok(())
    });
    assert_eq!(code(late.create(&secret(MASTER))), CHANGED);
    assert_eq!((fresh.read(FILE), names(&fresh)), (b"somebody else's".to_vec(), vec![FILE.to_string()]));
    assert_eq!(late.state(), State::Locked);
    assert_eq!(code(late.unlock(&secret(MASTER))), "corrupt");
    // between two calls: another ConNAV adds an item, and it is kept
    let other = self::store(&t);
    other.unlock(&secret(MASTER)).unwrap();
    other.put("site:theirs", &secret("amber-thimble")).unwrap();
    store.put("site:two", &secret("violet-anchor")).unwrap();
    assert_eq!(value(&store, "site:theirs").as_deref(), Some(&b"amber-thimble"[..]));
    assert_eq!(value(&other, "site:two").as_deref(), Some(&b"violet-anchor"[..]));
    // another ConNAV gives the store another master password: this one's key
    // is of a file that is gone, and the store locks itself
    other.change(&secret(MASTER), &secret(OTHER)).unwrap();
    assert_eq!(store.state(), State::Open);
    let e = store.put("site:one", &secret("x")).unwrap_err();
    assert_eq!((e.code.as_str(), store.state()), (LOCKED, State::Locked));
    assert_eq!(code(store.unlock(&secret(MASTER))), WRONG);
    store.unlock(&secret(OTHER)).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    // another ConNAV resets
    other.reset().unwrap();
    assert_eq!(store.state(), State::None);
    assert_eq!(code(store.get("site:one")), "not-found");
}

#[test]
fn no_clear_value_in_the_file() {
    let t = TempTree::new("secrets-clear");
    let store = made(&t);
    let longest = format!("amber-thimble-{}", "x".repeat(48));
    let words = ["copper kettle 7", "violet-anchor", longest.as_str()];
    assert_eq!(words[2].len(), 62);
    for (n, word) in words.iter().enumerate() {
        store.put(&format!("site:{n}"), &secret(word)).unwrap();
    }
    let key = lock(&store.0.kept).open.as_ref().unwrap().key.0.to_vec();
    assert_eq!(key.len(), KEY_LEN);
    let raw = t.read(FILE);
    let holds = |needle: &[u8]| raw.windows(needle.len()).any(|w| w == needle);
    for word in words.iter().copied().chain([MASTER]) {
        assert!(!holds(word.as_bytes()) && !holds(hex(word.as_bytes()).as_bytes()), "{word}");
    }
    assert!(!holds(&key) && !holds(hex(&key).as_bytes()));
    assert!(holds(b"\"site:0\"") && holds(b"\"memory_kib\": 8,"));
    // the length of a value does not show up to 62 bytes
    let lens: Vec<usize> = (0..3).map(|n| sealed(&t, &format!("site:{n}")).len()).collect();
    assert_eq!(lens, [2 * (NONCE_LEN + PAD + TAG_LEN); 3]);
    store.put("site:long", &secret(&"v".repeat(63))).unwrap();
    assert_eq!(sealed(&t, "site:long").len(), 2 * (NONCE_LEN + 2 * PAD + TAG_LEN));
    assert_eq!(value(&store, "site:long").unwrap().len(), 63);
    // the same value twice is not the same bytes twice
    let first = sealed(&t, "site:0");
    store.put("site:0", &secret(words[0])).unwrap();
    store.put("site:same", &secret(words[0])).unwrap();
    assert_ne!(sealed(&t, "site:0"), first);
    assert_ne!(sealed(&t, "site:0"), sealed(&t, "site:same"));
    assert_ne!(sealed(&t, "site:0")[..2 * NONCE_LEN], first[..2 * NONCE_LEN]);
}

#[test]
fn no_secret_in_a_debug_text_or_an_error() {
    let t = TempTree::new("secrets-debug");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let engine_part = Secrets::new(&store);
    let kept = lock(&store.0.kept);
    let open = kept.open.as_ref().unwrap();
    let key = open.key.0.to_vec();
    let doc = parse(&t.read(FILE), WEAK).unwrap();
    let mut texts = vec![
        format!("{:?}", secret(MASTER)),
        format!("{:?}", open.key),
        format!("{open:?}"),
        format!("{:?}", *kept),
        format!("{:?}", open.head),
        format!("{doc:?}"),
        format!("{:?} {:?} {:?}", State::Open, COST, MOST),
        format!("{:?}", pack(&secret("copper kettle 7")).len()),
    ];
    drop(kept);
    texts.push(format!("{store:?}"));
    texts.push(format!("{engine_part:?}"));
    texts.push(format!("{:?}", store.get("site:one")));
    texts.push(format!("{:?}", store.get("site:one").unwrap().unwrap()));
    // every error a call with a secret can end in
    let long = "copper kettle 7 ".repeat(80);
    let errors = [
        store.unlock(&secret(OTHER)).unwrap_err(),
        store.change(&secret(OTHER), &secret("violet-anchor")).unwrap_err(),
        store.change(&secret(MASTER), &secret("")).unwrap_err(),
        store.create(&secret(MASTER)).unwrap_err(),
        store.put("bad\"name", &secret("copper kettle 7")).unwrap_err(),
        store.put("site:one", &secret("copper kettle 7\n")).unwrap_err(),
        store.put("site:one", &secret(&long)).unwrap_err(),
        {
            at_seam("half", || Err(Error::new(Code::NoSpace)));
            store.put("site:one", &secret("copper kettle 7")).unwrap_err()
        },
        {
            store.lock();
            store.put("site:one", &secret("copper kettle 7")).unwrap_err()
        },
        store.get("site:one").unwrap_err(),
    ];
    for e in &errors {
        texts.push(format!("{e:?}"));
        texts.push(e.to_string());
    }
    let secrets = [MASTER.to_string(), OTHER.to_string(), "copper kettle".to_string(), "violet-anchor".to_string(), hex(&key), format!("{key:?}")];
    for text in &texts {
        for secret in &secrets {
            assert!(!text.contains(secret.as_str()), "{text}");
        }
        // (no list of bytes either, of whatever)
        assert!(!text.contains(&format!("{}, {}, {}", key[0], key[1], key[2])), "{text}");
    }
    assert_eq!(texts[0], "Secret(..)");
    assert_eq!(texts[1], "Key(..)");
    assert!(texts[2].contains("Key(..)") && texts[3].contains("Key(..)"), "{texts:?}");
}

#[test]
fn the_form_of_the_file() {
    let salt = "00112233445566778899aabbccddeeff";
    let check = hex(&[7u8; NONCE_LEN + 16 + TAG_LEN]);
    let item = hex(&[9u8; NONCE_LEN + PAD + TAG_LEN]);
    let file = |items: &str| {
        format!(
            "{{\n \"version\": 1,\n \"kdf\": \"argon2id\",\n \"memory_kib\": 65536,\n \"passes\": 3,\n \"lanes\": 1,\n \"salt\": \"{salt}\",\n \"cipher\": \"chacha20-poly1305\",\n \"check\": \"{check}\",\n \"items\": {{{items}}}\n}}\n"
        )
    };
    let good = file(&format!("\n  \"a\": \"{item}\",\n  \"b c\": \"{item}\"\n "));
    let doc = parse(good.as_bytes(), COST).unwrap();
    assert_eq!(doc.head.cost, COST);
    assert_eq!(doc.head.salt, unhex(salt).unwrap());
    assert_eq!(doc.items.keys().collect::<Vec<_>>(), ["a", "b c"]);
    // what is written is what is read, to the byte
    assert_eq!(String::from_utf8(format(&doc)).unwrap(), good);
    let empty = parse(file("").as_bytes(), COST).unwrap();
    assert_eq!(String::from_utf8(format(&empty)).unwrap(), file(""));
    // blanks are free, and so is the order
    let packed: String = good.chars().filter(|c| *c != '\n').collect();
    assert_eq!(parse(packed.replace(": ", ":").replace(", ", ",").as_bytes(), COST).unwrap(), doc);
    assert_eq!(parse(good.replace(" \"version\": 1,\n", "").replace("\"items\"", "\"version\":1,\r\n\t\"items\"").as_bytes(), COST).unwrap(), doc);
    assert_eq!(parse(format!("  {good}  \n").as_bytes(), COST).unwrap(), doc);
    let refused = |text: String, code: Code, detail: &str| {
        let e = parse(text.as_bytes(), COST).unwrap_err();
        assert_eq!((e.code, e.detail.as_deref()), (code, Some(detail)), "{text}");
    };
    let form = "the secret store: its form";
    for (from, to, code, detail) in [
        // no store at all
        ("{", "[", Code::Corrupt, form),
        ("}\n}\n", "}\n", Code::Corrupt, form),
        ("}\n}\n", "}\n}\n}", Code::Corrupt, form),
        ("}\n}\n", "}\n},", Code::Corrupt, form),
        ("\"version\": 1,", "\"version\": 1,,", Code::Corrupt, form),
        ("\"version\": 1,", "\"version\": 1", Code::Corrupt, form),
        ("\"version\": 1,", "\"version\" 1,", Code::Corrupt, form),
        ("\"version\": 1,", "version: 1,", Code::Corrupt, form),
        // more of JSON than the form has
        ("\"version\": 1,", "\"version\": 1.0,", Code::Corrupt, form),
        ("\"version\": 1,", "\"version\": -1,", Code::Corrupt, "the secret store: a number"),
        ("\"version\": 1,", "\"version\": 01,", Code::Corrupt, "the secret store: a number"),
        ("\"version\": 1,", "\"version\": \"1\",", Code::Corrupt, "the secret store: a number"),
        ("\"version\": 1,", "\"version\": null,", Code::Corrupt, "the secret store: a number"),
        ("\"passes\": 3,", "\"passes\": 3000000000,", Code::Corrupt, "the secret store: a number"),
        ("\"kdf\": \"argon2id\"", "\"kdf\": \"argon2\\u0069d\"", Code::Corrupt, "the secret store: a text"),
        ("\"kdf\": \"argon2id\"", "\"kdf\": \"argon2id\u{e9}\"", Code::Corrupt, "the secret store: a text"),
        ("\"kdf\": \"argon2id\"", "\"kdf\": \"argon2id\n\"", Code::Corrupt, "the secret store: a text"),
        ("\"kdf\": \"argon2id\"", "\"kdf\": [\"argon2id\"]", Code::Corrupt, form),
        // names
        ("\"version\": 1,", "\"version\": 1, \"version\": 1,", Code::Corrupt, "the secret store: a name twice"),
        ("\"version\": 1,", "\"version\": 1, \"note\": 1,", Code::Corrupt, "the secret store: a name this version does not know"),
        ("\"b c\"", "\"a\"", Code::Corrupt, "the secret store: a name twice"),
        ("\"b c\"", "\"b c \"", Code::Corrupt, "the secret store: an item"),
        ("\"b c\"", "\"\"", Code::Corrupt, "the secret store: an item"),
        (" \"version\": 1,\n", "", Code::Corrupt, "the secret store: a part is missing"),
        (" \"lanes\": 1,\n", "", Code::Corrupt, "the secret store: a part is missing"),
        // what this version does not read
        ("\"version\": 1,", "\"version\": 2,", Code::Unsupported, "the secret store has the version 2, this ConNAV reads 1"),
        ("\"version\": 1,", "\"version\": 0,", Code::Unsupported, "the secret store has the version 0, this ConNAV reads 1"),
        ("argon2id", "argon2i", Code::Unsupported, "the secret store: another key derivation or cipher"),
        ("chacha20-poly1305", "aes-256-gcm", Code::Unsupported, "the secret store: another key derivation or cipher"),
        // parameters: none below what is written, none without a bound
        ("65536", "65535", Code::Corrupt, "the secret store: parameters below what any version wrote"),
        ("65536", "8", Code::Corrupt, "the secret store: parameters below what any version wrote"),
        ("\"passes\": 3", "\"passes\": 2", Code::Corrupt, "the secret store: parameters below what any version wrote"),
        ("\"lanes\": 1", "\"lanes\": 0", Code::Corrupt, "the secret store: parameters below what any version wrote"),
        ("65536", "1048577", Code::Limit, "the secret store: parameters above what this version works with"),
        ("\"passes\": 3", "\"passes\": 65", Code::Limit, "the secret store: parameters above what this version works with"),
        ("\"lanes\": 1", "\"lanes\": 17", Code::Limit, "the secret store: parameters above what this version works with"),
        // bytes
        (salt, "00112233445566778899aabbccddee", Code::Corrupt, "the secret store: the salt"),
        (salt, "00112233445566778899AABBCCDDEEFF", Code::Corrupt, "the secret store: the salt"),
        (salt, "00112233445566778899aabbccddeef", Code::Corrupt, "the secret store: the salt"),
        (check.as_str(), &check[2..], Code::Corrupt, "the secret store: the check item"),
        (item.as_str(), &item[2..], Code::Corrupt, "the secret store: an item"),
        (item.as_str(), "zz", Code::Corrupt, "the secret store: an item"),
        (item.as_str(), "", Code::Corrupt, "the secret store: an item"),
    ] {
        assert!(good.contains(from), "{from}");
        refused(good.replacen(from, to, 1), code, detail);
    }
    refused(String::new(), Code::Corrupt, form);
    refused("{}".to_string(), Code::Corrupt, "the secret store: a part is missing");
    // an item may be as long as the longest value makes it, and no longer
    let longest = hex(&vec![9u8; NONCE_LEN + (2 + MAX_VALUE).div_ceil(PAD) * PAD + TAG_LEN]);
    parse(good.replacen(&item, &longest, 1).as_bytes(), COST).unwrap();
    let longer = hex(&vec![9u8; NONCE_LEN + (2 + MAX_VALUE).div_ceil(PAD) * PAD + PAD + TAG_LEN]);
    refused(good.replacen(&item, &longer, 1), Code::Corrupt, "the secret store: an item");
    // as many items as a store holds, and no more
    let many = |n: usize| file(&(0..n).map(|i| format!("\"n{i}\": \"{item}\"")).collect::<Vec<_>>().join(","));
    assert_eq!(parse(many(MAX_ITEMS).as_bytes(), COST).unwrap().items.len(), MAX_ITEMS);
    refused(many(MAX_ITEMS + 1), Code::Limit, "the secret store: too many items");
}

#[test]
fn what_a_file_may_be() {
    let t = TempTree::new("secrets-file");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let good = t.read(FILE);
    store.lock();
    // a file that is no store counts as locked, and `unlock` says what it is
    for (bytes, code) in [(&b""[..], "corrupt"), (b"{}", "corrupt"), (b"\xff\xfe", "corrupt"), (b"{\"version\": 3}", "unsupported")] {
        t.file(FILE, bytes);
        assert_eq!(store.state(), State::Locked);
        assert_eq!(self::code(store.unlock(&secret(MASTER))), code);
        assert_eq!(self::code(store.has("site:one")), code);
        assert_eq!(self::code(store.drop_item("site:one")), code);
        assert_eq!(t.read(FILE), bytes);
    }
    // too large to be one: not read to its end
    t.file(FILE, &vec![b' '; MAX_FILE + 1]);
    assert_eq!(code(store.unlock(&secret(MASTER))), "limit");
    // a folder at the name
    fs::remove_file(t.native(FILE)).unwrap();
    t.dir(FILE);
    assert_eq!(store.state(), State::Locked);
    assert_eq!(code(store.unlock(&secret(MASTER))), "is-a-directory");
    assert_eq!(code(store.create(&secret(MASTER))), "is-a-directory");
    assert!(store.reset().is_err());
    fs::remove_dir(t.native(FILE)).unwrap();
    // a link at the name is not followed
    #[cfg(unix)]
    {
        t.file("elsewhere.json", &good);
        std::os::unix::fs::symlink(t.native("elsewhere.json"), t.native(FILE)).unwrap();
        assert_eq!(store.state(), State::Locked);
        assert_eq!(code(store.unlock(&secret(MASTER))), "unsupported");
        assert_eq!(code(store.has("site:one")), "unsupported");
        // reset removes the link, never what it points to
        store.reset().unwrap();
        assert_eq!((names(&t), t.read("elsewhere.json")), (vec!["elsewhere.json".to_string()], good.clone()));
        fs::remove_file(t.native("elsewhere.json")).unwrap();
    }
    // the folder is not there: no store, and none can be made
    let nowhere = Store::with(WEAK, WEAK);
    nowhere.set_file(&t.path("no/such/secrets.json")).unwrap();
    assert_eq!(nowhere.state(), State::None);
    assert!(!nowhere.has("site:one").unwrap());
    assert!(!nowhere.drop_item("site:one").unwrap());
    assert_eq!(code(nowhere.create(&secret(MASTER))), "not-found");
    nowhere.reset().unwrap();
    // no file named yet, and what cannot be one
    let unnamed = Store::with(WEAK, WEAK);
    assert_eq!(unnamed.state(), State::None);
    assert!(!unnamed.has("site:one").unwrap());
    assert_eq!(code(unnamed.create(&secret(MASTER))), "invalid-argument");
    assert_eq!(code(unnamed.reset()), "invalid-argument");
    for bad in ["secrets.json", "./secrets.json", ""] {
        assert!(unnamed.set_file(&Text::from(bad)).is_err(), "{bad}");
    }
    assert!(unnamed.set_file(&t.root.clone()).is_ok() || cfg!(windows));
    // another file: the key of the first is not the key of the second
    t.file(FILE, &good);
    store.unlock(&secret(MASTER)).unwrap();
    store.set_file(&t.path(FILE)).unwrap();
    assert_eq!(store.state(), State::Open);
    t.file("two.json", &good);
    store.set_file(&t.path("two.json")).unwrap();
    assert_eq!(store.state(), State::Locked);
}

#[test]
fn the_file_is_for_its_owner_alone() {
    let t = TempTree::new("secrets-rights");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        // a folder that hands more down than a new file should have
        fs::set_permissions(t.native(""), fs::Permissions::from_mode(0o777)).unwrap();
    }
    let alone = |when: &str| {
        let file = fs::File::open(t.native(FILE)).unwrap();
        let rights = crate::sys::rights::FileRights::of(&file).unwrap();
        #[cfg(windows)]
        assert!(crate::sys::rights::tests::is_owner_alone(&rights), "{when}: {rights:?}");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(file.metadata().unwrap().permissions().mode() & 0o7777, 0o600, "{when}");
            assert!(!crate::sys::rights::tests::has_list(&rights), "{when}: {rights:?}");
        }
    };
    let store = made(&t);
    alone("create");
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    alone("put");
    // a file somebody opened up is shut again by the next write
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(t.native(FILE), fs::Permissions::from_mode(0o644)).unwrap();
    }
    #[cfg(windows)]
    {
        let file = fs::OpenOptions::new().read(true).write(true).access_mode(0x000E_0000 | 0x0012_0089).open(t.native(FILE)).unwrap();
        let own = crate::sys::rights::tests::owner(&crate::sys::rights::FileRights::of(&file).unwrap());
        // the owner, and every user (S-1-1-0) to read
        crate::sys::rights::tests::put(&file, &[(0, 0, 0x1f_01ff, &own), (0, 0, 0x12_0089, &[1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])], true).unwrap();
        let now = crate::sys::rights::FileRights::of(&file).unwrap();
        assert!(!crate::sys::rights::tests::is_owner_alone(&now), "{now:?}");
    }
    store.put("site:two", &secret("violet-anchor")).unwrap();
    alone("put over a file that was opened up");
    store.change(&secret(MASTER), &secret(OTHER)).unwrap();
    alone("change");
    assert!(store.drop_item("site:one").unwrap());
    alone("drop");
    assert_eq!(names(&t), [FILE]);
}

#[cfg(windows)]
use std::os::windows::fs::OpenOptionsExt;

#[test]
fn names_and_values() {
    for good in ["a", "site:one", "key:C:/keys/id one", "~!#$%&'()*+,-./:;<=>?@[]^_`{|}", &"n".repeat(MAX_NAME)] {
        check_name(good).unwrap_or_else(|e| panic!("{good}: {e}"));
    }
    let long = "n".repeat(MAX_NAME + 1);
    for bad in ["", " a", "a ", "a\"b", "a\\b", "a\nb", "a\tb", "a\u{7f}", "h\u{f6}st", "a\u{0}", long.as_str()] {
        assert_eq!(code(check_name(bad)), "invalid-argument", "{bad:?}");
    }
    let t = TempTree::new("secrets-names");
    let store = made(&t);
    let before = t.read(FILE);
    assert_eq!(code(store.put("a\"b", &secret("x"))), "invalid-argument");
    assert_eq!(code(store.has("a\\b")), "invalid-argument");
    assert_eq!(code(store.get(" a")), "invalid-argument");
    assert_eq!(code(store.drop_item("")), "invalid-argument");
    let longest = "v".repeat(MAX_VALUE);
    for bad in ["", "a\nb", "a\rb", "a\u{0}b", &format!("{longest}v")] {
        assert_eq!(code(store.put("site:one", &secret(bad))), "invalid-argument", "{}", bad.len());
    }
    assert_eq!(t.read(FILE), before);
    for good in [" ", "a\tb", "p\u{e4}ss \u{1f511}", longest.as_str(), "\"quoted\\\""] {
        store.put("site:one", &secret(good)).unwrap();
        assert_eq!(value(&store, "site:one").as_deref(), Some(good.as_bytes()), "{}", good.len());
    }
    // bytes that are no text are a value too
    store.put("site:one", &Secret::new(&[0xff, 0xfe, 1, 0x80])).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&[0xff, 0xfe, 1, 0x80][..]));
    // a store holds so many items, and one more is refused
    let item = hex(&[9u8; NONCE_LEN + PAD + TAG_LEN]);
    let full = text(&t).replace(&sealed(&t, "site:one"), &item).replace(
        "\"site:one\"",
        &(1..MAX_ITEMS).map(|i| format!("\"n{i}\": \"{item}\",")).chain(["\"site:one\"".to_string()]).collect::<String>(),
    );
    t.file(FILE, full.as_bytes());
    assert_eq!(code(store.put("site:new", &secret("x"))), "limit");
    store.put("site:one", &secret("x")).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"x"[..]));
}

#[test]
fn the_key_goes_with_the_engine() {
    let t = TempTree::new("secrets-engine");
    let store = made(&t);
    let part = Secrets::new(&store);
    assert_eq!(part.state(), State::Open);
    drop(part);
    assert_eq!(store.state(), State::Locked);
    assert!(lock(&store.0.kept).open.is_none());
    // the engine has one, with the parameters a new file gets
    let engine = crate::engine::Engine::new();
    assert_eq!((engine.secrets.0.cost, engine.secrets.0.floor), (COST, COST));
    assert_eq!(engine.secrets.state(), State::None);
    engine.secrets.set_file(&t.path(FILE)).unwrap();
    assert_eq!(engine.secrets.state(), State::Locked);
    // (a file with less than that is none of this version)
    assert_eq!(code(engine.secrets.unlock(&secret(MASTER))), "corrupt");
}

/// The one test with the parameters of a real file: 64 MiB and three passes,
/// twice (`create`, `unlock`). Whatever it costs, it is not timed.
#[test]
fn the_parameters_a_new_file_gets() {
    let t = TempTree::new("secrets-real");
    let store = Store::default();
    store.set_file(&t.path(FILE)).unwrap();
    store.create(&secret(MASTER)).unwrap();
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let text = text(&t);
    assert!(text.starts_with("{\n \"version\": 1,\n \"kdf\": \"argon2id\",\n \"memory_kib\": 65536,\n \"passes\": 3,\n \"lanes\": 1,\n \"salt\": \""), "{text}");
    assert_eq!(sealed(&t, "salt").len(), 2 * SALT_LEN);
    let again = Store::default();
    again.set_file(&t.path(FILE)).unwrap();
    again.unlock(&secret(MASTER)).unwrap();
    assert_eq!(value(&again, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
}

/// `derive` and `unseal` compute what the standards say, so a file of this
/// store can be read by anything that keeps to them. Argon2id: a vector of
/// the reference implementation (phc-winner-argon2, `src/test.c`: version
/// 0x13, 2 passes, 256 KiB, 1 lane, "password", "somesalt"). ChaCha20-
/// Poly1305: RFC 8439, section 2.8.2.
#[test]
fn the_algorithms_are_the_ones_of_the_standards() {
    let key = derive(&secret("password"), b"somesalt", Cost { memory_kib: 256, passes: 2, lanes: 1 }).unwrap();
    assert_eq!(hex(&key.0), "9dfeb910e80bad0311fee20f9c0e2b12c17987b4cac90c2ef54d5b3021c68bfe");
    let key = Key(Zeroizing::new((0x80..=0x9f).collect()));
    let data = unhex("50515253c0c1c2c3c4c5c6c7").unwrap();
    let clear = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.";
    let sealed = unhex(concat!(
        "070000004041424344454647",
        "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d6",
        "3dbea45e8ca9671282fafb69da92728b1a71de0a9e060b2905d6a5b67ecd3b36",
        "92ddbd7f2d778b8c9803aee328091b58fab324e4fad675945585808b4831d7bc",
        "3ff4def08e4b7a9de576d26586cec64b6116",
        "1ae10b594f09e26a7e902ecbd0600691",
    ))
    .unwrap();
    assert_eq!(unseal(&key, &data, &sealed).as_deref().map(|v| &v[..]), Some(&clear[..]));
    // and `seal` is its other half, with a nonce of its own
    let again = seal(&key, &data, clear).unwrap();
    assert_eq!(again.len(), sealed.len());
    assert_ne!(again[..NONCE_LEN], sealed[..NONCE_LEN]);
    assert_eq!(unseal(&key, &data, &again).as_deref().map(|v| &v[..]), Some(&clear[..]));
    assert!(unseal(&key, b"other data", &again).is_none());
    assert!(unseal(&key, &data, &again[..again.len() - 1]).is_none());
    assert!(unseal(&key, &data, &[]).is_none());
}

/// The store keeps to its own words: a file made by hand from the module
/// text opens.
#[test]
fn a_file_made_by_the_words_of_the_module_text() {
    let t = TempTree::new("secrets-hand");
    let salt = [5u8; SALT_LEN];
    let key = derive(&secret(MASTER), &salt, WEAK).unwrap();
    assert_eq!(key.0.len(), KEY_LEN);
    // the same inputs, the same key; another salt or password, another key
    assert_eq!(derive(&secret(MASTER), &salt, WEAK).unwrap().0, key.0);
    assert_ne!(derive(&secret(OTHER), &salt, WEAK).unwrap().0, key.0);
    assert_ne!(derive(&secret(MASTER), &[6u8; SALT_LEN], WEAK).unwrap().0, key.0);
    assert_ne!(derive(&secret(MASTER), &salt, Cost { passes: 2, ..WEAK }).unwrap().0, key.0);
    let check = seal(&key, b"connav-secrets:1:check", b"connav-secrets-1").unwrap();
    let mut packed = vec![0u8; 64];
    packed[..2].copy_from_slice(&[0, 3]);
    packed[2..5].copy_from_slice(b"abc");
    let item = seal(&key, b"connav-secrets:1:item:site:one", &packed).unwrap();
    assert_eq!((check.len(), item.len()), (12 + 16 + 16, 12 + 64 + 16));
    let file = format!(
        "{{\"version\":1,\"kdf\":\"argon2id\",\"memory_kib\":8,\"passes\":1,\"lanes\":1,\"salt\":\"{}\",\"cipher\":\"chacha20-poly1305\",\"check\":\"{}\",\"items\":{{\"site:one\":\"{}\"}}}}",
        hex(&salt),
        hex(&check),
        hex(&item)
    );
    t.file(FILE, file.as_bytes());
    let store = store(&t);
    store.unlock(&secret(MASTER)).unwrap();
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"abc"[..]));
    // a length that points behind the bytes is no item
    let mut packed = vec![0u8; 64];
    packed[..2].copy_from_slice(&[0, 63]);
    let item = seal(&key, b"connav-secrets:1:item:site:two", &packed).unwrap();
    t.file(FILE, file.replace("}}", &format!(",\"site:two\":\"{}\"}}}}", hex(&item))).as_bytes());
    assert_eq!(code(store.get("site:two")), "corrupt");
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"abc"[..]));
}

const PART: &str = "secrets.json.connav-part";

/// A write that was killed between its first byte and the rename leaves the
/// part file: half a store, or a whole one under the master password of that
/// moment. It blocks no later write, and the next write, `change` and
/// `reset` take it away.
#[test]
fn a_part_file_that_a_killed_write_left() {
    let t = TempTree::new("secrets-part");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let whole = t.read(FILE);
    for what in ["put", "drop", "change", "reset", "create"] {
        // (a whole store of before, as a write leaves it that was killed
        // right before its rename)
        t.file(PART, if what == "drop" { &whole[..100] } else { &whole });
        match what {
            "put" => store.put("site:two", &secret("violet-anchor")).unwrap(),
            "drop" => assert!(store.drop_item("site:two").unwrap()),
            "change" => store.change(&secret(MASTER), &secret(OTHER)).unwrap(),
            "reset" => store.reset().unwrap(),
            _ => store.create(&secret(MASTER)).unwrap(),
        }
        let left: &[&str] = if what == "reset" { &[] } else { &[FILE] };
        assert_eq!(names(&t), left, "{what}");
        if what == "change" {
            assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
        }
    }
    // `reset` where only the part file is left
    store.reset().unwrap();
    t.file(PART, &whole);
    store.reset().unwrap();
    assert_eq!(names(&t), [""; 0]);
    assert_eq!(store.state(), State::None);
}

/// What has the name of the part file and is no plain file is not removed
/// and not written through: the error names it.
#[test]
fn what_is_no_part_file_is_refused() {
    let t = TempTree::new("secrets-part-other");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let before = t.read(FILE);
    let refused = |what: &str, there: &[&str]| {
        let e = match what {
            "put" => store.put("site:two", &secret("violet-anchor")).unwrap_err(),
            "drop" => store.drop_item("site:one").unwrap_err(),
            _ => store.change(&secret(MASTER), &secret(OTHER)).unwrap_err(),
        };
        assert_eq!((e.code, e.path.clone()), (Code::Exists, Some(t.path(PART))), "{what}: {e}");
        assert_eq!(t.read(FILE), before, "{what}");
        assert_eq!(names(&t), there, "{what}");
    };
    // a folder
    t.dir(PART);
    t.file("secrets.json.connav-part/inside.txt", b"keep");
    for what in ["put", "drop", "change"] {
        refused(what, &[FILE, PART]);
    }
    assert_eq!(t.read("secrets.json.connav-part/inside.txt"), b"keep");
    fs::remove_file(t.native("secrets.json.connav-part/inside.txt")).unwrap();
    fs::remove_dir(t.native(PART)).unwrap();
    // a link: what it leads to stays, and so does the link
    #[cfg(unix)]
    {
        t.file("elsewhere.txt", b"precious");
        std::os::unix::fs::symlink(t.native("elsewhere.txt"), t.native(PART)).unwrap();
        for what in ["put", "drop", "change"] {
            refused(what, &["elsewhere.txt", FILE, PART]);
        }
        assert_eq!(t.read("elsewhere.txt"), b"precious");
        fs::remove_file(t.native(PART)).unwrap();
        fs::remove_file(t.native("elsewhere.txt")).unwrap();
    }
    // `reset` removes the store, and says what it could not remove
    t.dir(PART);
    let e = store.reset().unwrap_err();
    assert_eq!((e.code, e.path), (Code::Exists, Some(t.path(PART))));
    assert_eq!(names(&t), [PART]);
    assert_eq!(store.state(), State::None);
    fs::remove_dir(t.native(PART)).unwrap();
    // and with the name free again everything works
    store.create(&secret(MASTER)).unwrap();
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    assert_eq!(names(&t), [FILE]);
}

/// `lock` while another thread makes a key (`unlock`, `change`, `create`):
/// the store is locked afterwards, whoever ends last.
#[test]
fn a_lock_that_comes_while_a_key_is_made_wins() {
    let t = TempTree::new("secrets-lock-wins");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let lock_now = |store: &Store| {
        let other = store.clone();
        at_seam("keyed", move || {
            let other = other.clone();
            std::thread::spawn(move || other.lock()).join().unwrap();
            Ok(())
        });
    };
    let locked = |what: &str| {
        assert!(seam_is_used(), "{what}");
        assert_eq!(store.state(), State::Locked, "{what}");
        assert_eq!(code(store.get("site:one")), LOCKED, "{what}");
        assert_eq!(code(store.put("site:two", &secret("x"))), LOCKED, "{what}");
    };
    // `unlock` of a locked store
    store.lock();
    lock_now(&store);
    let e = store.unlock(&secret(MASTER)).unwrap_err();
    assert_eq!(e.code.as_str(), LOCKED);
    locked("unlock");
    // `unlock` of an open one (another thread opened it before)
    store.unlock(&secret(MASTER)).unwrap();
    lock_now(&store);
    assert_eq!(code(store.unlock(&secret(MASTER))), LOCKED);
    locked("unlock, open");
    // `change`, open before: the file has the new master password, no key is kept
    store.unlock(&secret(MASTER)).unwrap();
    lock_now(&store);
    store.change(&secret(MASTER), &secret(OTHER)).unwrap();
    locked("change");
    assert_eq!(code(store.unlock(&secret(MASTER))), WRONG);
    // `create`
    store.reset().unwrap();
    lock_now(&store);
    store.create(&secret(MASTER)).unwrap();
    assert_eq!(names(&t), [FILE]);
    assert!(seam_is_used());
    assert_eq!(store.state(), State::Locked);
    // a lock before the call, and none during it: it opens
    store.lock();
    store.unlock(&secret(MASTER)).unwrap();
    assert_eq!(store.state(), State::Open);
    // the end of the engine is such a lock
    let part = Secrets::new(&store);
    store.lock();
    let mut part = Some(part);
    let other = store.clone();
    at_seam("keyed", move || {
        drop(part.take());
        Ok(())
    });
    assert_eq!(code(other.unlock(&secret(MASTER))), LOCKED);
    assert_eq!(store.state(), State::Locked);
}

/// The writer says "failed" after the rename (on Unix: the folder could not
/// be written out). The file is the new one, and so the call succeeded.
#[test]
fn an_error_after_the_rename_is_no_failure() {
    let t = TempTree::new("secrets-renamed");
    let store = made(&t);
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    let late = || Err(Error::new(Code::Io).with_detail("the test: the folder was not written out"));
    at_seam("renamed", late);
    store.change(&secret(MASTER), &secret(OTHER)).unwrap();
    assert!(seam_is_used());
    assert_eq!(store.state(), State::Open);
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    let again = self::store(&t);
    assert_eq!(code(again.unlock(&secret(MASTER))), WRONG);
    again.unlock(&secret(OTHER)).unwrap();
    at_seam("renamed", late);
    store.put("site:two", &secret("violet-anchor")).unwrap();
    at_seam("renamed", late);
    assert!(store.drop_item("site:one").unwrap());
    assert!(seam_is_used());
    assert_eq!((value(&again, "site:one"), value(&again, "site:two")), (None, Some(b"violet-anchor".to_vec())));
    let fresh = TempTree::new("secrets-renamed-new");
    let new = self::store(&fresh);
    at_seam("renamed", late);
    new.create(&secret(MASTER)).unwrap();
    assert!(seam_is_used());
    assert_eq!(new.state(), State::Open);
    // where the file is not what was written, the error stays one
    let path = t.native(FILE);
    at_seam("renamed", move || {
        fs::write(&path, b"somebody else's").unwrap();
        late()
    });
    assert_eq!(store.put("site:three", &secret("amber-thimble")).unwrap_err().code, Code::Io);
    assert_eq!(t.read(FILE), b"somebody else's");
}

/// `state` wipes a key whose file is gone, and never the key of a store
/// that another call is making or writing at that moment.
#[test]
fn state_takes_no_key_while_another_call_has_the_turn() {
    let t = TempTree::new("secrets-state-turn");
    let store = made(&t);
    // the look and what follows from it are one step: no call comes between
    let other = store.clone();
    at_seam("looked", move || {
        assert!(other.0.turn.try_lock().is_err(), "`state` looks without the turn");
        Ok(())
    });
    assert_eq!(store.state(), State::Open);
    assert!(seam_is_used());
    // another call has the turn, and the file is away for a moment: `state`
    // does not wait, answers what is known, and the key stays
    let (other, path, saved) = (store.clone(), t.native(FILE), t.read(FILE));
    at_seam("whole", move || {
        fs::remove_file(&path).unwrap();
        let other = other.clone();
        assert_eq!(std::thread::spawn(move || other.state()).join().unwrap(), State::Open);
        fs::write(&path, &saved).unwrap();
        Ok(())
    });
    store.put("site:one", &secret("copper kettle 7")).unwrap();
    assert!(seam_is_used());
    assert_eq!(store.state(), State::Open);
    assert_eq!(value(&store, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    // a store that is being made: there is no file yet, and afterwards it is open
    let fresh = TempTree::new("secrets-state-new");
    let new = self::store(&fresh);
    let other = new.clone();
    at_seam("whole", move || {
        let other = other.clone();
        assert_eq!(std::thread::spawn(move || other.state()).join().unwrap(), State::None);
        Ok(())
    });
    new.create(&secret(MASTER)).unwrap();
    assert!(seam_is_used());
    assert_eq!(new.state(), State::Open);
    // the other call opens the store right after the look that found no
    // file: the key that came meanwhile stays
    let (other, path, saved) = (new.clone(), fresh.native(FILE), fresh.read(FILE));
    at_seam("whole", move || {
        fs::remove_file(&path).unwrap();
        let other = other.clone();
        let seen = std::thread::spawn(move || {
            let key = lock(&other.0.kept).open.take();
            let mut key = Some(key.expect("the store was open"));
            let late = other.clone();
            at_seam("looked", move || {
                lock(&late.0.kept).open = key.take();
                Ok(())
            });
            let seen = other.state();
            assert!(seam_is_used());
            seen
        });
        assert_eq!(seen.join().unwrap(), State::None);
        fs::write(&path, &saved).unwrap();
        Ok(())
    });
    new.put("site:one", &secret("copper kettle 7")).unwrap();
    assert!(seam_is_used());
    assert_eq!(new.state(), State::Open);
    assert_eq!(value(&new, "site:one").as_deref(), Some(&b"copper kettle 7"[..]));
    // with nobody at work, a key whose file is gone is wiped
    let kept = fresh.read(FILE);
    fs::remove_file(fresh.native(FILE)).unwrap();
    assert_eq!(new.state(), State::None);
    fresh.file(FILE, &kept);
    assert_eq!(new.state(), State::Locked);
}

/// A store of a later version is `unsupported`, whatever else it holds:
/// `corrupt` would send its user to `reset`.
#[test]
fn a_file_of_a_later_version() {
    let later = [
        "{\"version\": 2}",
        "{\"version\": 2, \"note\": 1}",
        "{\n \"version\": 2,\n \"kdf\": \"argon2id\",\n \"wrapped\": {\"keys\": [1, 2]},\n \"items\": 7\n}\n",
        "{\"version\": 12, \"salt\": \"not hex\"",
    ];
    for file in later {
        let e = parse(file.as_bytes(), WEAK).unwrap_err();
        assert_eq!(e.code, Code::Unsupported, "{file}: {e}");
        assert!(e.detail.as_deref().is_some_and(|d| d.contains("version")), "{file}: {e}");
    }
    let t = TempTree::new("secrets-later");
    let store = made(&t);
    let good = t.read(FILE);
    t.file(FILE, later[2].as_bytes());
    assert_eq!(store.state(), State::Open);
    for result in [store.unlock(&secret(MASTER)), store.put("site:one", &secret("x")), store.has("site:one").map(|_| ()), store.drop_item("site:one").map(|_| ())] {
        assert_eq!(code(result), "unsupported");
    }
    assert_eq!(t.read(FILE), later[2].as_bytes());
    // a version that is no number, or version 1 with a member it does not
    // have, is a broken file
    for file in ["{\"version\": \"2\"}", "{\"version\": 1, \"note\": 1}", "{\"note\": 1, \"version\": 2}"] {
        assert_eq!(parse(file.as_bytes(), WEAK).unwrap_err().code, Code::Corrupt, "{file}");
    }
    t.file(FILE, &good);
    store.unlock(&secret(MASTER)).unwrap();
}

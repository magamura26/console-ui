//! The questions of ssh, without ssh and without the helper: the sorting of
//! a question, who answers it, and the channel with a client of the test.
//! The helper itself and a stand-in for ssh are in `rust/connav-askpass/
//! tests/ask.rs`. No test names a server: `HOST` is the host of an entry
//! that nothing is started with.

use super::*;
use crate::testutil::TempTree;

const MASTER: &str = "walnut-harbour-master";
const WORD: &str = "copper kettle 7";
const KEY: &str = if cfg!(windows) { "C:\\keys\\id one" } else { "/keys/id one" };
const PASSWORD: &str = "me@host's password: ";
const HOST_KEY: &str = "The authenticity of host 'host (192.0.2.7)' can't be established.\nED25519 key fingerprint is SHA256:wJbPnEoWTD1LOc0mRbNIevf0LSSzBXZsO6xD6yfOi8Y.\nThis key is not known by any other names.\nAre you sure you want to continue connecting (yes/no/[fingerprint])? ";
const LONG: Duration = Duration::from_secs(60);

fn secret(text: &str) -> Secret {
    Secret::new(text.as_bytes())
}

fn site() -> Site {
    Site { host: "HOST".into(), user: Some("me".into()), identity: Some(KEY.into()), ..Site::default() }
}

fn helper() -> Text {
    Text::from_os(std::env::current_exe().expect("this program").as_os_str())
}

fn ask() -> Ask {
    Ask { helper: helper(), version: Some((9, 9)), site: site(), password: None, save: false, saved: true }
}

fn desk(t: &TempTree, ask: &Ask) -> (Arc<Desk>, Store) {
    let store = Store::quick(&t.path("secrets.json"));
    (Arc::new(Desk::new(ask, &store, None).unwrap()), store)
}

/// A store that is open and has the password of the session.
fn saved(t: &TempTree, ask: &Ask) -> (Arc<Desk>, Store) {
    let (desk, store) = desk(t, ask);
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    (desk, store)
}

/// A request with the right token, as the thread of a channel makes it.
fn request(desk: &Arc<Desk>, hint: &str, prompt: &str) -> Option<Vec<u8>> {
    desk.request(desk.token.hex().as_bytes(), hint, prompt.as_bytes()).map(|answer| answer.bytes().to_vec())
}

/// The same on a thread of its own: it waits for the user.
fn asking(desk: &Arc<Desk>, hint: &'static str, prompt: &'static str) -> std::thread::JoinHandle<Option<Vec<u8>>> {
    let desk = desk.clone();
    std::thread::spawn(move || request(&desk, hint, prompt))
}

fn word(text: &str) -> Option<Vec<u8>> {
    Some(text.as_bytes().to_vec())
}

#[test]
fn what_a_question_is() {
    let facts = Facts::of(&site());
    assert_eq!(facts.sort(PASSWORD.as_bytes()), Prompt::Password("me".into()));
    assert_eq!(facts.sort(b"me@HOST's password: "), Prompt::Password("me".into()));
    let others = [
        "you@host's password: ",
        "Me@host's password: ",
        "me@other's password: ",
        "me@host.other's password: ",
        "me@me@host's password: ",
        "me@host's password:",
        "me@host's password: yes",
        " me@host's password: ",
        "x me@host's password: ",
        "me@host 's password: ",
        "(me@host) Password: ",
        "(me@host) me@host's password:  ",
        // the same words as ssh's own, sent by a server: ssh (8.5 and later)
        // puts the account in front, and so they are no question of ssh
        "(me@host) me@host's password: ",
        "(me@host) Enter passphrase for key '/keys/id one': ",
        "(me@host) Enter passphrase for key 'C:\\keys\\id one': ",
        "(me@host) Are you sure you want to continue connecting (yes/no)? x",
        "Enter me@host's old password: ",
        "Enter me@host's new password: ",
        "Retype me@host's new password: ",
        "host's password: ",
        "Password: ",
        "Verification code: ",
        "Enter PIN for ED25519-SK key /keys/id: ",
        "",
    ];
    for other in others {
        assert_eq!(facts.sort(other.as_bytes()), Prompt::Other, "{other:?}");
    }
    // a session without a user takes the one ssh names, when it can be one
    let any = Facts::of(&Site { user: None, ..site() });
    assert_eq!(any.sort(b"you@host's password: "), Prompt::Password("you".into()));
    assert_eq!(any.sort(b"a@b@host's password: "), Prompt::Password("a@b".into()));
    // (what a server asks has the account and a blank in front, and no user
    // has a blank)
    for other in ["-x@host's password: ", "a b@host's password: ", "@host's password: ", "you@other's password: ", "(you@host) you@host's password: ", "(me@host) me@host's password: "] {
        assert_eq!(any.sort(other.as_bytes()), Prompt::Other, "{other:?}");
    }
    // the passphrase of the key file of the session
    assert_eq!(facts.sort(format!("Enter passphrase for key '{KEY}': ").as_bytes()), Prompt::Passphrase);
    if cfg!(windows) {
        assert_eq!(facts.sort(b"Enter passphrase for key 'C:/keys/id one': "), Prompt::Passphrase);
    }
    for other in ["Enter passphrase for key '/home/me/.ssh/id_ed25519': ", "Enter passphrase for key '': ", "Enter passphrase for key '/keys/id one2': "] {
        assert_eq!(facts.sort(other.as_bytes()), Prompt::OtherPassphrase, "{other:?}");
    }
    assert_eq!(any.sort(format!("Enter passphrase for key '{KEY}': ").as_bytes()), Prompt::Passphrase);
    assert_eq!(Facts::of(&Site { identity: None, ..site() }).sort(format!("Enter passphrase for key '{KEY}': ").as_bytes()), Prompt::OtherPassphrase);
    // ssh shows 100 bytes of a name. A path of 100 bytes or more is never
    // taken for the one of the question: another can begin with the same
    let long = format!("{KEY}{}", "x".repeat(150));
    let cut = Facts::of(&Site { identity: Some(long.as_str().into()), ..site() });
    assert_eq!(cut.sort(format!("Enter passphrase for key '{}': ", &long[..100]).as_bytes()), Prompt::OtherPassphrase);
    assert_eq!(cut.sort(format!("Enter passphrase for key '{}': ", &long[..99]).as_bytes()), Prompt::OtherPassphrase);
    assert_eq!(cut.sort(format!("Enter passphrase for key '{long}': ").as_bytes()), Prompt::OtherPassphrase);
    let (hundred, short) = (&long[..100], &long[..99]);
    let exact = Facts::of(&Site { identity: Some(hundred.into()), ..site() });
    assert_eq!(exact.sort(format!("Enter passphrase for key '{hundred}': ").as_bytes()), Prompt::OtherPassphrase);
    let fits = Facts::of(&Site { identity: Some(short.into()), ..site() });
    assert_eq!(fits.sort(format!("Enter passphrase for key '{short}': ").as_bytes()), Prompt::Passphrase);
    // the key of a host, and the lines ssh repeats the question with
    for yes_no in [
        HOST_KEY,
        "Warning: the ED25519 host key for 'host' differs from the key for the IP address '192.0.2.7'\nAre you sure you want to continue connecting (yes/no)? ",
        "Please type 'yes' or 'no': ",
        "Please type 'yes', 'no' or the fingerprint: ",
    ] {
        assert_eq!(facts.sort(yes_no.as_bytes()), Prompt::YesNo, "{yes_no:?}");
    }
}

#[test]
fn the_items_of_a_session() {
    let key = format!("ssh-key:{}", KEY.replace('\\', "/"));
    assert_eq!(items(&site()), (Some("ssh-password:me@host".into()), Some(key.clone())));
    assert_eq!(items(&Site { port: Some(2222), ..site() }).0.as_deref(), Some("ssh-password:me@host:2222"));
    // a host with colons stands in brackets: with a port it is no other name
    let with_port = items(&Site { host: "fe80::1".into(), port: Some(22), ..site() }).0;
    let without = items(&Site { host: "fe80::1:22".into(), ..site() }).0;
    assert_eq!(with_port.as_deref(), Some("ssh-password:me@[fe80::1]:22"));
    assert_eq!(without.as_deref(), Some("ssh-password:me@[fe80::1:22]"));
    assert_ne!(with_port, without);
    assert_eq!(items(&Site { host: "FE80::1".into(), ..site() }).0.as_deref(), Some("ssh-password:me@[fe80::1]"));
    assert_eq!(items(&Site { user: None, identity: None, ..site() }), (None, None));
    // what can be no name of an item has none: it is asked for each time
    let odd = format!("{KEY}-\u{e4}");
    assert_eq!(items(&Site { identity: Some(odd.as_str().into()), ..site() }).1, None);
    let long = Site { host: "h".repeat(200).as_str().into(), ..site() };
    assert_eq!(items(&long).0, None);
}

#[test]
fn a_saved_password_is_given_once() {
    let t = TempTree::new("askpass-saved");
    let (desk, _store) = saved(&t, &ask());
    assert_eq!(request(&desk, "", PASSWORD), word(WORD));
    assert_eq!(desk.open(), None);
    // ssh went on: no failure of the password
    assert_eq!(desk.password_failed(""), None);
    assert_eq!(desk.password_failed("me@host: Permission denied (publickey,password)."), Some("saved"));
    // a second question for it gets no answer, and nobody is asked
    assert_eq!(request(&desk, "", PASSWORD), None);
    assert_eq!(desk.open(), None);
    assert_eq!(desk.password_failed(""), Some("saved"));
    // `saved` off: the store is not asked
    let t = TempTree::new("askpass-unsaved");
    let (desk, _store) = saved(&t, &Ask { saved: false, ..ask() });
    let waits = asking(&desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.save), ("password", true));
    assert!(desk.answer(question.id, None, false).unwrap());
    assert_eq!(waits.join().unwrap(), None);
    assert_eq!(desk.password_failed("Permission denied"), None);
}

#[test]
fn a_question_for_another_account_never_gets_the_saved_password() {
    let t = TempTree::new("askpass-other");
    let (desk, store) = saved(&t, &ask());
    let mut seen = 0;
    for prompt in ["you@host's password: ", "me@other's password: ", "(me@host) Password: ", "(me@host) me@host's password: ", "Password: "] {
        let waits = asking(&desk, "", prompt);
        let question = desk.next(seen, LONG).expect("a question");
        assert_eq!((question.kind, question.save, question.text.as_str()), ("other", false, prompt), "{prompt}");
        // (with `save` given too: it is not for the store)
        assert!(desk.answer(question.id, Some(secret("amber-thimble")), true).unwrap());
        assert_eq!(waits.join().unwrap(), word("amber-thimble"));
        assert_eq!(desk.open(), None);
        seen = question.id;
    }
    // the password of the account is still to be given, once
    assert_eq!(request(&desk, "", PASSWORD), word(WORD));
    desk.keep("");
    assert_eq!(desk.notes(), Vec::<String>::new());
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word(WORD));
}

#[test]
fn a_typed_password_comes_first_and_is_saved_when_it_worked() {
    let t = TempTree::new("askpass-typed");
    let typed = Ask { password: Some(secret("violet-anchor")), save: true, ..ask() };
    let (desk, store) = saved(&t, &typed);
    assert_eq!(request(&desk, "", PASSWORD), word("violet-anchor"));
    assert_eq!(desk.password_failed("Permission denied"), Some("typed"));
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word(WORD));
    desk.keep("");
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word("violet-anchor"));
    assert_eq!(desk.notes(), Vec::<String>::new());
    // an answer that ssh could not read is refused before anything starts
    for bad in ["two\nlines", "a\rb", "nul\0", &"x".repeat(1024)] {
        let store = Store::quick(&t.path("secrets.json"));
        let e = Desk::new(&Ask { password: Some(secret(bad)), ..ask() }, &store, None).unwrap_err();
        assert_eq!(e.code, Code::InvalidArgument);
        assert!(!format!("{e} {e:?}").contains("two"), "{e:?}");
    }
}

#[test]
fn the_user_is_asked_when_nothing_is_saved() {
    let t = TempTree::new("askpass-asked");
    let (desk, store) = desk(&t, &ask());
    let waits = asking(&desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!(question, Question { id: 1, kind: "password", text: PASSWORD.to_string(), save: true });
    assert_eq!(desk.open(), Some(question.clone()));
    assert_eq!(desk.next(1, Duration::from_millis(1)), None);
    assert!(desk.busy() || desk.open().is_some());
    // another number than the question's is no answer to it
    assert!(!desk.answer(7, Some(secret("x")), false).unwrap());
    assert!(desk.answer(1, Some(secret("amber-thimble")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    assert_eq!(desk.open(), None);
    assert!(!desk.answer(1, Some(secret("x")), false).unwrap());
    // there is no store to save into: a note, without the word
    desk.keep("");
    let notes = desk.notes();
    assert_eq!(notes.len(), 1, "{notes:?}");
    assert!(notes[0].starts_with("not saved in the secret store") && !notes[0].contains("amber"), "{notes:?}");
    assert_eq!(store.state(), secrets::State::None);
    // with a store the word is in it when the session has opened, not before
    let t = TempTree::new("askpass-asked-saved");
    let (desk, store) = desk_made(&t);
    let waits = asking(&desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert!(desk.answer(question.id, Some(secret("amber-thimble")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    assert!(!store.has("ssh-password:me@host").unwrap());
    desk.keep("");
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word("amber-thimble"));
}

fn desk_made(t: &TempTree) -> (Arc<Desk>, Store) {
    let (desk, store) = desk(t, &ask());
    store.create(&secret(MASTER)).unwrap();
    (desk, store)
}

#[test]
fn a_passphrase_from_the_store_or_from_the_user() {
    let t = TempTree::new("askpass-key");
    let (desk, store) = desk_made(&t);
    let item = format!("ssh-key:{}", KEY.replace('\\', "/"));
    let prompt: &'static str = Box::leak(format!("Enter passphrase for key '{KEY}': ").into_boxed_str());
    store.put(&item, &secret(WORD)).unwrap();
    assert_eq!(request(&desk, "", prompt), word(WORD));
    // asked again, ssh did not take it: now the user, and what he types is
    // saved only when ssh says nothing against it
    let waits = asking(&desk, "", prompt);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.save), ("passphrase", true));
    assert!(desk.answer(question.id, Some(secret("violet-anchor")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("violet-anchor"));
    desk.keep("Load key \"/keys/id one\": incorrect passphrase supplied to decrypt private key");
    assert_eq!(store.get(&item).unwrap().map(|v| v.bytes().to_vec()), word(WORD));
    assert_eq!(desk.notes().len(), 1);
    // the passphrase of another key file: typed, never saved
    let waits = asking(&desk, "", "Enter passphrase for key '/home/me/.ssh/id_ed25519': ");
    let question = desk.next(question.id, LONG).expect("a question");
    assert_eq!((question.kind, question.save), ("passphrase", false));
    assert!(desk.answer(question.id, Some(secret("amber-thimble")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    desk.keep("");
    assert_eq!(store.get(&item).unwrap().map(|v| v.bytes().to_vec()), word(WORD));
    // a passphrase is no password: the failure of a session is not laid on it
    assert_eq!(desk.password_failed("Permission denied"), None);
    // a key file whose path has 100 bytes: the user is asked, nothing comes
    // from the store and nothing goes into it
    let long = format!("{KEY}{}", "x".repeat(100 - KEY.len()));
    let t = TempTree::new("askpass-key-long");
    let store = Store::quick(&t.path("secrets.json"));
    let desk = Arc::new(Desk::new(&Ask { site: Site { identity: Some(long.as_str().into()), ..site() }, ..ask() }, &store, None).unwrap());
    store.create(&secret(MASTER)).unwrap();
    let item = format!("ssh-key:{}", long.replace('\\', "/"));
    store.put(&item, &secret(WORD)).unwrap();
    let prompt: &'static str = Box::leak(format!("Enter passphrase for key '{long}': ").into_boxed_str());
    let waits = asking(&desk, "", prompt);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.save), ("passphrase", false));
    assert!(desk.answer(question.id, Some(secret("amber-thimble")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    desk.keep("");
    assert_eq!(store.get(&item).unwrap().map(|v| v.bytes().to_vec()), word(WORD));
}

/// The user types `word` for the password, with "save".
fn typed_to_save(desk: &Arc<Desk>, word_: &'static str) -> u64 {
    let waits = asking(desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.save), ("password", true));
    assert!(desk.answer(question.id, Some(secret(word_)), true).unwrap());
    assert_eq!(waits.join().unwrap(), word(word_));
    question.id
}

#[test]
fn what_is_typed_to_be_saved_is_saved_only_when_it_was_the_last_answer() {
    // a code was answered after the password: which of them let in is not
    // known, and nothing is saved
    let t = TempTree::new("askpass-save-code");
    let (desk, store) = desk_made(&t);
    let seen = typed_to_save(&desk, "amber-thimble");
    let waits = asking(&desk, "", "(me@host) Verification code: ");
    let code = desk.next(seen, LONG).expect("a question");
    assert!(desk.answer(code.id, Some(secret("123456")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("123456"));
    desk.keep("");
    assert!(!store.has("ssh-password:me@host").unwrap());
    let notes = desk.notes();
    assert!(notes.len() == 1 && notes[0].starts_with("the password was not saved") && !notes[0].contains("amber"), "{notes:?}");
    // words of ssh that want no answer, and a question that got none, are
    // no answers: the password was the last one, and is saved
    let t = TempTree::new("askpass-save-last");
    let (desk, store) = desk_made(&t);
    let seen = typed_to_save(&desk, "amber-thimble");
    assert_eq!(request(&desk, "none", "words"), None);
    let waits = asking(&desk, "", "(me@host) Verification code: ");
    let code = desk.next(seen, LONG).expect("a question");
    assert!(desk.answer(code.id, None, false).unwrap());
    assert_eq!(waits.join().unwrap(), None);
    desk.keep("");
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word("amber-thimble"));
    assert_eq!(desk.notes(), ["ssh says: words"]);
    // ssh asked for the password again: it was refused, whatever let in then
    let t = TempTree::new("askpass-save-refused");
    let (desk, store) = desk_made(&t);
    typed_to_save(&desk, "amber-thimble");
    assert_eq!(request(&desk, "", PASSWORD), None);
    desk.keep("");
    assert!(!store.has("ssh-password:me@host").unwrap());
    assert_eq!(desk.notes(), ["the password was not saved: ssh asked for it again"]);
    // one that came with the connect (`Ask::password`), and the key of a host after it
    let t = TempTree::new("askpass-save-given");
    let (desk, store) = saved(&t, &Ask { password: Some(secret("violet-anchor")), save: true, ..ask() });
    assert_eq!(request(&desk, "", PASSWORD), word("violet-anchor"));
    let waits = asking(&desk, "", HOST_KEY);
    let question = desk.next(0, LONG).expect("a question");
    assert!(desk.answer(question.id, Some(secret("yes")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("yes"));
    desk.keep("");
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word(WORD));
    assert_eq!(desk.notes().len(), 1);
    // a passphrase that ssh asked for again, and the user gave none then
    let t = TempTree::new("askpass-save-key");
    let (desk, store) = desk_made(&t);
    let item = format!("ssh-key:{}", KEY.replace('\\', "/"));
    let prompt: &'static str = Box::leak(format!("Enter passphrase for key '{KEY}': ").into_boxed_str());
    let waits = asking(&desk, "", prompt);
    let first = desk.next(0, LONG).expect("a question");
    assert!(desk.answer(first.id, Some(secret("amber-thimble")), true).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    let waits = asking(&desk, "", prompt);
    let second = desk.next(first.id, LONG).expect("a question");
    assert!(desk.answer(second.id, None, false).unwrap());
    assert_eq!(waits.join().unwrap(), None);
    desk.keep("");
    assert!(!store.has(&item).unwrap());
    assert_eq!(desk.notes(), ["the passphrase was not saved: ssh asked for it again"]);
}

#[test]
fn a_locked_store_is_the_users_to_open() {
    let t = TempTree::new("askpass-locked");
    let (desk, store) = saved(&t, &ask());
    store.lock();
    let waits = asking(&desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.save, question.text.as_str()), ("unlock", false, PASSWORD));
    store.unlock(&secret(MASTER)).unwrap();
    assert!(desk.answer(question.id, Some(secret("")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word(WORD));
    // the user does not open it: he is asked for the password itself
    let t = TempTree::new("askpass-locked-on");
    let (desk, store) = saved(&t, &ask());
    store.lock();
    let waits = asking(&desk, "", PASSWORD);
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!(question.kind, "unlock");
    assert!(desk.answer(question.id, None, false).unwrap());
    let question = desk.next(question.id, LONG).expect("a second question");
    assert_eq!((question.kind, question.save), ("password", true));
    assert!(desk.answer(question.id, Some(secret("amber-thimble")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("amber-thimble"));
    assert_eq!(store.state(), secrets::State::Locked);
    // "look again" without having opened it: asked three times, then typed
    let t = TempTree::new("askpass-locked-still");
    let (desk, store) = saved(&t, &ask());
    store.lock();
    let waits = asking(&desk, "", PASSWORD);
    let mut seen = 0;
    for _ in 0..3 {
        let question = desk.next(seen, LONG).expect("a question");
        assert_eq!(question.kind, "unlock");
        assert!(desk.answer(question.id, Some(secret("")), false).unwrap());
        seen = question.id;
    }
    let question = desk.next(seen, LONG).expect("a question");
    assert_eq!(question.kind, "password");
    assert!(desk.answer(question.id, None, false).unwrap());
    assert_eq!(waits.join().unwrap(), None);
}

#[test]
fn the_key_of_a_host_is_the_users_answer() {
    let t = TempTree::new("askpass-host");
    let (desk, _store) = saved(&t, &ask());
    let waits = asking(&desk, "", HOST_KEY);
    let question = desk.next(0, LONG).expect("a question");
    // word for word
    assert_eq!((question.kind, question.save, question.text.as_str()), ("yesno", false, HOST_KEY));
    for other in ["maybe", "y", "Yes", "", "SHA256:wJbPnEoWTD1LOc0mRbNIevf0LSSzBXZsO6xD6yfOi8Y"] {
        assert_eq!(desk.answer(question.id, Some(secret(other)), false).unwrap_err().code, Code::InvalidArgument, "{other}");
        assert_eq!(desk.open(), Some(question.clone()));
    }
    assert!(desk.answer(question.id, Some(secret("no")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("no"));
    let waits = asking(&desk, "", "Please type 'yes', 'no' or the fingerprint: ");
    let question = desk.next(question.id, LONG).expect("a question");
    assert!(desk.answer(question.id, Some(secret("yes")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("yes"));
    // a question that wants a yes: the yes, or no answer
    for (said, got) in [(Some("yes"), word("yes")), (None, None)] {
        let waits = asking(&desk, "confirm", "Add key SHA256:abc (ED25519) to agent?");
        let question = desk.next(question.id, LONG).expect("a question");
        assert_eq!(question.kind, "confirm");
        assert_eq!(desk.answer(question.id, Some(secret("no")), false).unwrap_err().code, Code::InvalidArgument);
        assert!(desk.answer(question.id, said.map(secret), false).unwrap());
        assert_eq!(waits.join().unwrap(), got);
    }
    // words that want no answer are a note, also when they look like a question
    assert_eq!(request(&desk, "none", PASSWORD), None);
    assert_eq!(desk.notes(), ["ssh says: me@host's password: "]);
    assert_eq!(desk.open(), None);
}

#[test]
fn a_wrong_token_and_a_seventh_question() {
    let t = TempTree::new("askpass-token");
    let (desk, _store) = saved(&t, &ask());
    let token = desk.token.hex();
    assert_eq!(token.len(), 64);
    let mut other = token.clone().into_bytes();
    other[63] = if other[63] == b'0' { b'1' } else { b'0' };
    for wrong in [&other[..], &b"0".repeat(64)[..], &token.as_bytes()[..63], b"", &[token.as_bytes(), b"00"].concat()[..], &[b"zz", &token.as_bytes()[2..]].concat()[..]] {
        assert!(!desk.token.is(wrong));
    }
    assert!(desk.token.is(token.as_bytes()));
    assert_ne!(Token::new().unwrap().hex(), token);
    // a wrong token: no answer, nobody is asked, and it counts
    assert!(desk.request(&other, "", PASSWORD.as_bytes()).is_none());
    assert_eq!((desk.open(), desk.password_failed("Permission denied")), (None, None));
    for _ in 0..4 {
        assert_eq!(request(&desk, "none", "Confirm user presence for key ED25519-SK SHA256:abc"), None);
    }
    // the sixth is answered, the seventh is not
    assert_eq!(request(&desk, "", PASSWORD), word(WORD));
    let t = TempTree::new("askpass-seventh");
    let (again, _store) = saved(&t, &ask());
    assert!(again.request(&other, "", b"x").is_none());
    again.spoiled();
    for _ in 0..4 {
        assert_eq!(request(&again, "none", "words"), None);
    }
    assert_eq!(request(&again, "", PASSWORD), None);
    assert_eq!((again.open(), again.password_failed("Permission denied")), (None, None));
}

#[test]
fn a_question_that_outlives_its_session_is_closed() {
    let t = TempTree::new("askpass-closed");
    // (the store has the password of the session: a desk that is closed
    // must not give it either)
    let (desk, _store) = saved(&t, &ask());
    let waits = asking(&desk, "", "Verification code: ");
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!(question.kind, "other");
    desk.close();
    assert_eq!(waits.join().unwrap(), None);
    assert_eq!(desk.open(), None);
    assert_eq!(desk.next(0, LONG), None);
    assert!(!desk.answer(question.id, Some(secret("x")), false).unwrap());
    assert_eq!(request(&desk, "", PASSWORD), None);
}

/// The channel `name`, opened as the helper opens it; None: it is not there.
#[cfg(windows)]
fn opened(name: &Text) -> Option<std::fs::File> {
    let mut tries = 0;
    loop {
        match std::fs::OpenOptions::new().read(true).write(true).open(name.to_os().unwrap()) {
            Ok(pipe) => return Some(pipe),
            // ERROR_PIPE_BUSY: the client before this one is let go
            Err(e) if e.raw_os_error() == Some(231) && tries < 500 => {
                tries += 1;
                std::thread::sleep(Duration::from_millis(10));
            }
            Err(_) => return None,
        }
    }
}

#[cfg(unix)]
fn opened(name: &Text) -> Option<std::os::unix::net::UnixStream> {
    std::os::unix::net::UnixStream::connect(name.to_os().unwrap()).ok()
}

/// The first byte that comes back for `request`: `+` before an answer, `-`
/// for "no answer". None: nobody is there.
fn first_byte(name: &Text, request: &[u8]) -> Option<u8> {
    let mut stream = opened(name)?;
    stream.write_all(request).ok()?;
    let mut head = [0u8; 1];
    stream.read_exact(&mut head).ok()?;
    Some(head[0])
}

/// What the helper does, by a client of the test: the request, and the
/// answer or None.
fn client(name: &Text, request: &[u8]) -> Option<Vec<u8>> {
    let mut stream = opened(name)?;
    stream.write_all(request).ok()?;
    let mut head = [0u8; 3];
    stream.read_exact(&mut head[..1]).ok()?;
    if head[0] != b'+' {
        assert_eq!(head[0], b'-');
        return None;
    }
    stream.read_exact(&mut head[1..]).ok()?;
    let mut answer = vec![0u8; usize::from(u16::from_be_bytes([head[1], head[2]]))];
    stream.read_exact(&mut answer).ok()?;
    Some(answer)
}

fn framed(token: &str, hint: &str, prompt: &str) -> Vec<u8> {
    format!("connav-askpass 1\n{token}\n{hint}\n{}\n{prompt}", prompt.len()).into_bytes()
}

#[test]
fn the_channel_is_the_users_alone_and_answers_who_has_the_token() {
    let t = TempTree::new("askpass-channel");
    let store = Store::quick(&t.path("secrets.json"));
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    let (desk, channel) = begin(&ask(), &store).unwrap();
    let name = channel.name().clone();
    let token = desk.token.hex();
    // the name is one of this machine, random, and nobody else gets in
    let shown = name.to_string_lossy();
    #[cfg(windows)]
    {
        let digits = shown.strip_prefix(r"\\.\pipe\connav-askpass-").expect("a pipe of this machine");
        assert!(digits.len() == 32 && digits.bytes().all(|c| c.is_ascii_hexdigit()), "{shown}");
        assert!(crate::sys::rights::FileRights::is_user_alone(lock(&channel.pipe).as_ref().unwrap()).unwrap());
        // and no second pipe of the name can be made beside it
        assert!(crate::sys::pipe::create(&name).is_err());
        for odd in [r"\\.\pipe\", r"\\.\pipe\a\b", r"\\.\pipe\a b", r"C:\pipe\x", "x"] {
            assert_eq!(crate::sys::pipe::create(&odd.into()).unwrap_err().kind(), std::io::ErrorKind::InvalidInput, "{odd}");
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::{FileTypeExt, MetadataExt};
        let folder = std::fs::symlink_metadata(&channel.folder).unwrap();
        assert!(folder.is_dir() && folder.mode() & 0o777 == 0o700 && folder.uid() == crate::sys::unix::euid(), "{:o}", folder.mode());
        let socket = std::fs::symlink_metadata(channel.folder.join("s")).unwrap();
        assert!(socket.file_type().is_socket() && socket.mode() & 0o777 == 0o600 && socket.uid() == crate::sys::unix::euid(), "{:o}", socket.mode());
        let last = channel.folder.file_name().unwrap().to_string_lossy().into_owned();
        let digits = last.strip_prefix("connav-askpass-").expect("a folder of a channel");
        assert!(digits.len() == 32 && digits.bytes().all(|c| c.is_ascii_hexdigit()) && shown.ends_with("/s"), "{shown}");
    }
    // what the ssh process gets holds no word of the store
    let env = channel.env(&helper()).unwrap();
    assert_eq!(env.iter().map(|(name, _)| *name).collect::<Vec<_>>(), ["SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "CONNAV_ASKPASS_CHANNEL", "CONNAV_ASKPASS_TOKEN"]);
    assert_eq!((env[0].1.clone(), env[1].1.to_str(), env[2].1.clone(), env[3].1.to_str()), (helper().to_os().unwrap(), Some("force"), name.to_os().unwrap(), Some(token.as_str())));
    assert!(env.iter().all(|(_, value)| !value.to_string_lossy().contains("kettle")));
    // 1: a wrong token. 2: no request at all. 3: the right token
    assert_eq!(client(&name, &framed(&"0".repeat(64), "", PASSWORD)), None);
    assert_eq!(client(&name, b"hello\n"), None);
    assert_eq!(client(&name, &framed(&token, "", PASSWORD)), word(WORD));
    // 4: a question that is too long. 5, 6: answered with "no answer". 7: nothing more
    assert_eq!(client(&name, format!("connav-askpass 1\n{token}\n\n{}\n", MAX_PROMPT + 1).as_bytes()), None);
    assert_eq!(client(&name, &framed(&token, "none", "words")), None);
    assert_eq!(client(&name, &framed(&token, "none", "words")), None);
    assert_eq!(lock(&desk.inner).asked, 6);
    assert_eq!(client(&name, &framed(&token, "", HOST_KEY)), None);
    assert_eq!(desk.open(), None);
    channel.close();
    assert_eq!(client(&name, &framed(&token, "", PASSWORD)), None);
    #[cfg(unix)]
    assert!(!channel.folder.exists());
    // a question for the user over the channel, and the end of the session
    let (desk, channel) = begin(&ask(), &store).unwrap();
    let (other, token) = (channel.name().clone(), desk.token.hex());
    assert_ne!(other, name);
    let asks = {
        let (other, token) = (other.clone(), token.clone());
        std::thread::spawn(move || client(&other, &framed(&token, "", HOST_KEY)))
    };
    let question = desk.next(0, LONG).expect("a question");
    assert_eq!((question.kind, question.text.as_str()), ("yesno", HOST_KEY));
    assert!(desk.busy());
    channel.close();
    assert_eq!(asks.join().unwrap(), None);
    // the name is free again, and nothing is left of it
    assert_eq!(client(&other, &framed(&token, "", PASSWORD)), None);
    #[cfg(unix)]
    assert!(!channel.folder.exists());
}

#[test]
fn the_name_of_a_channel_stays_taken_after_the_last_answer() {
    let t = TempTree::new("askpass-name");
    let store = Store::quick(&t.path("secrets.json"));
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    let (desk, channel) = begin(&ask(), &store).unwrap();
    let (name, token) = (channel.name().clone(), desk.token.hex());
    // the session is open, or has failed: this is what `sftp.rs` does then,
    // while the ssh process lives
    desk.close();
    // every question gets "no answer" now, and it is this channel that says so
    for _ in 0..8 {
        assert_eq!(first_byte(&name, &framed(&token, "", PASSWORD)), Some(b'-'));
        assert_eq!(first_byte(&name, &framed(&token, "", HOST_KEY)), Some(b'-'));
    }
    assert_eq!(desk.open(), None);
    // nobody else can take the name meanwhile
    #[cfg(windows)]
    assert!(crate::sys::pipe::create(&name).is_err());
    #[cfg(unix)]
    {
        assert!(std::os::unix::net::UnixListener::bind(name.to_os().unwrap()).is_err());
        assert!(std::fs::symlink_metadata(&channel.folder).is_ok_and(|m| m.is_dir()));
    }
    // the process has ended: the channel goes, and with it the name
    drop(channel);
    assert_eq!(first_byte(&name, &framed(&token, "", PASSWORD)), None);
    #[cfg(windows)]
    drop(crate::sys::pipe::create(&name).expect("the name is free"));
}

/// A client that opens the pipe and closes it before the engine waits for
/// one must not be the end of the channel (`ConnectNamedPipe` fails then,
/// every time, until `DisconnectNamedPipe`).
#[cfg(windows)]
#[test]
fn a_client_that_came_and_went_is_let_go() {
    use crate::sys::pipe;
    let name: Text = format!(r"\\.\pipe\connav-test-{}-gone", std::process::id()).as_str().into();
    let open = || std::fs::OpenOptions::new().read(true).write(true).open(name.to_os().unwrap());
    let server = pipe::create(&name).unwrap();
    drop(open().unwrap());
    assert!(pipe::connect(&server).is_err());
    // and it stays so: nobody gets in
    assert!(pipe::connect(&server).is_err());
    assert!(open().is_err());
    pipe::disconnect(&server).unwrap();
    // now the pipe waits for a client again, and the next one gets in
    let serves = std::thread::spawn(move || {
        pipe::connect(&server).unwrap();
        let mut one = [0u8; 1];
        (&server).read_exact(&mut one).unwrap();
        one
    });
    let mut next = opened(&name).expect("the next client gets in");
    next.write_all(b"x").unwrap();
    assert_eq!(&serves.join().unwrap(), b"x");
    // The round of the thread of a channel does the same: after a client
    // that came and went before it waited, it could wait for nobody, and
    // the next round has the next helper and answers it.
    let t = TempTree::new("askpass-gone");
    let (desk, _store) = saved(&t, &ask());
    let name: Text = format!(r"\\.\pipe\connav-test-{}-round", std::process::id()).as_str().into();
    let server = pipe::create(&name).unwrap();
    drop(std::fs::OpenOptions::new().read(true).write(true).open(name.to_os().unwrap()).unwrap());
    let stop = Arc::new(Stop::default());
    assert!(!Channel::serve_one(&server, &desk, &stop));
    let serves = {
        let (desk, stop) = (desk.clone(), stop.clone());
        std::thread::spawn(move || Channel::serve_one(&server, &desk, &stop))
    };
    assert_eq!(client(&name, &framed(&desk.token.hex(), "", PASSWORD)), word(WORD));
    assert!(serves.join().unwrap());
}

#[test]
fn what_cannot_work_is_refused_before_anything_starts() {
    let t = TempTree::new("askpass-refused");
    let store = Store::quick(&t.path("secrets.json"));
    // (8.4 hands its questions to a program, but does not mark those of a
    // server: nothing is answered for it either)
    for version in [None, Some((8, 4)), Some((8, 3)), Some((7, 9)), Some((0, 0))] {
        let e = begin(&Ask { version, ..ask() }, &store).err().expect("refused");
        assert_eq!(e.code, Code::Unsupported, "{version:?}");
        assert!(e.detail.as_deref().is_some_and(|d| d.contains("8.5") && d.contains("questions")), "{e}");
    }
    for version in [(8, 5), (9, 0), (10, 1)] {
        let (_desk, channel) = begin(&Ask { version: Some(version), ..ask() }, &store).unwrap();
        channel.close();
    }
    let none = if cfg!(windows) { "C:\\connav-test-no-such\\_askpass.exe" } else { "/connav-test-no-such/_askpass" };
    assert_eq!(begin(&Ask { helper: none.into(), ..ask() }, &store).err().map(|e| e.code), Some(Code::NotFound));
    assert_eq!(begin(&Ask { helper: "_askpass".into(), ..ask() }, &store).err().map(|e| e.code), Some(Code::InvalidArgument));
    // a folder is no program
    assert_eq!(begin(&Ask { helper: t.path(""), ..ask() }, &store).err().map(|e| e.code), Some(Code::NotFound));
}

/// The channel and the token out of the variables of `Asks::begin`.
fn way_in(env: &[(&'static str, std::ffi::OsString)]) -> (Text, String) {
    let of = |name: &str| env.iter().find(|(is, _)| *is == name).expect("a variable").1.clone();
    (Text::from_os(&of(CHANNEL)), of(TOKEN).into_string().unwrap())
}

#[test]
fn an_ssh_in_a_terminal_has_a_channel_until_it_ended() {
    let t = TempTree::new("askpass-terminal");
    let store = Store::quick(&t.path("secrets.json"));
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    let asks = Asks::new(&store);
    let (one, env) = asks.begin(&ask()).unwrap();
    let (other, env_other) = asks.begin(&ask()).unwrap();
    assert_ne!(one, other);
    assert_eq!(env.iter().map(|(name, _)| *name).collect::<Vec<_>>(), ["SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", CHANNEL, TOKEN]);
    assert!(env.iter().all(|(_, value)| !value.to_string_lossy().contains("kettle")));
    let ((name, token), (name_other, token_other)) = (way_in(&env), way_in(&env_other));
    assert!(name != name_other && token != token_other);
    // the token of one is none for the other
    assert_eq!(client(&name, &framed(&token_other, "", PASSWORD)), None);
    // the saved password, once
    assert_eq!(asks.password(one), None);
    assert_eq!(client(&name, &framed(&token, "", PASSWORD)), word(WORD));
    assert_eq!(asks.password(one), Some(("saved", false)));
    assert_eq!(client(&name, &framed(&token, "", PASSWORD)), None);
    assert_eq!((asks.password(one), asks.password(other)), (Some(("saved", true)), None));
    // a question of the server in the words of ssh is the user's, and what
    // he types is saved nowhere, whatever it is for
    let typed = |prompt: String, seen: u64| {
        let waits = {
            let (name, token) = (name_other.clone(), token_other.clone());
            std::thread::spawn(move || client(&name, &framed(&token, "", &prompt)))
        };
        let (listens, question) = asks.question(other, seen, LONG);
        let question = question.expect("a question");
        assert!(listens && !question.save);
        assert!(asks.answer(other, question.id, Some(secret("amber-thimble"))).unwrap());
        assert_eq!(waits.join().unwrap(), word("amber-thimble"));
        question
    };
    let first = typed("(me@host) me@host's password: ".to_string(), 0);
    assert_eq!(first.kind, "other");
    let second = typed(format!("Enter passphrase for key '{KEY}': "), first.id);
    assert_eq!(second.kind, "passphrase");
    assert!(!store.has(&format!("ssh-key:{}", KEY.replace('\\', "/"))).unwrap());
    // it is being ended: no answer more, and the name is still taken
    asks.hang_up(other);
    assert_eq!(asks.question(other, 0, LONG), (false, None));
    // (also no word that there is none: ssh would send an empty one)
    let waits = {
        let (name, request) = (name_other.clone(), framed(&token_other, "", PASSWORD));
        std::thread::spawn(move || first_byte(&name, &request))
    };
    std::thread::sleep(Duration::from_millis(300));
    assert!(!waits.is_finished());
    #[cfg(windows)]
    assert!(crate::sys::pipe::create(&name_other).is_err());
    #[cfg(unix)]
    assert!(std::os::unix::net::UnixListener::bind(name_other.to_os().unwrap()).is_err());
    // it has ended: the name goes, and the other one is not touched
    assert!(asks.end(other));
    assert_ne!(waits.join().unwrap(), Some(b'+'));
    assert_eq!(first_byte(&name_other, &framed(&token_other, "", PASSWORD)), None);
    assert!(!asks.end(other) && !asks.answer(other, 1, None).unwrap());
    assert_eq!(asks.question(other, 0, LONG), (false, None));
    assert_eq!(first_byte(&name, &framed(&token, "", PASSWORD)), Some(b'-'));
    // the end of the engine
    drop(asks);
    assert_eq!(first_byte(&name, &framed(&token, "", PASSWORD)), None);
    // what `Sites::open` refuses is refused here
    let asks = Asks::new(&store);
    assert_eq!(asks.begin(&Ask { version: Some((8, 4)), ..ask() }).unwrap_err().code, Code::Unsupported);
    assert_eq!(asks.begin(&Ask { version: None, ..ask() }).unwrap_err().code, Code::Unsupported);
}

#[test]
fn a_saved_password_that_is_not_to_be_given_is_asked_for() {
    let t = TempTree::new("askpass-stale");
    let store = Store::quick(&t.path("secrets.json"));
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    let asks = Asks::new(&store);
    for (types, given) in [("amber-thimble", "typed"), (WORD, "same")] {
        let (id, env) = asks.begin(&Ask { saved: false, ..ask() }).unwrap();
        let (name, token) = way_in(&env);
        let waits = std::thread::spawn(move || client(&name, &framed(&token, "", PASSWORD)));
        let question = asks.question(id, 0, LONG).1.expect("a question");
        assert_eq!((question.kind, asks.password(id)), ("password", None));
        assert!(asks.answer(id, question.id, Some(secret(types))).unwrap());
        assert_eq!(waits.join().unwrap(), word(types));
        assert_eq!(asks.password(id), Some((given, false)));
        assert!(asks.end(id));
        assert_eq!(asks.password(id), None);
    }
}

#[test]
fn an_ssh_in_a_terminal_is_answered_for_a_time() {
    let t = TempTree::new("askpass-time");
    let store = Store::quick(&t.path("secrets.json"));
    store.create(&secret(MASTER)).unwrap();
    store.put("ssh-password:me@host", &secret(WORD)).unwrap();
    // the time is over from the start: also the saved password is not given
    let desk = Arc::new(Desk::new(&ask(), &store, Some(Duration::ZERO)).unwrap());
    assert!(!Desk::listens(&lock(&desk.inner)));
    assert_eq!(request(&desk, "", PASSWORD), None);
    assert_eq!(desk.open(), None);
    // each answer gives it the time again
    let desk = Arc::new(Desk::new(&ask(), &store, Some(LONG)).unwrap());
    let before = lock(&desk.inner).until.unwrap();
    assert_eq!(request(&desk, "", PASSWORD), word(WORD));
    assert!(Desk::listens(&lock(&desk.inner)));
    assert!(lock(&desk.inner).until.unwrap() >= before);
    // a question that waits for the user is answered however long he takes
    let waits = asking(&desk, "", HOST_KEY);
    let question = desk.next(0, LONG).expect("a question");
    lock(&desk.inner).until = Some(Instant::now());
    assert!(Desk::listens(&lock(&desk.inner)));
    assert!(desk.answer(question.id, Some(secret("yes")), false).unwrap());
    assert_eq!(waits.join().unwrap(), word("yes"));
    // a password that came with `save` is not saved either
    let typed = Ask { password: Some(secret("violet-anchor")), save: true, ..ask() };
    let desk = Arc::new(Desk::new(&typed, &store, Some(LONG)).unwrap());
    assert_eq!(request(&desk, "", PASSWORD), word("violet-anchor"));
    desk.keep("");
    assert_eq!(store.get("ssh-password:me@host").unwrap().map(|v| v.bytes().to_vec()), word(WORD));
}

//! The questions of ssh: a channel for each ssh process, and who answers.
//!
//! A session that may be asked something is started without `BatchMode`,
//! with `SSH_ASKPASS` set to the full path of ConNAV's helper program
//! (`rust/connav-askpass`) and `SSH_ASKPASS_REQUIRE=force`. ssh then starts
//! the helper for every question, with the question as its one argument,
//! and takes what it prints for the answer (OpenSSH, `readpass.c`,
//! `read_passphrase` and `ssh_askpass`; the Windows port, `PowerShell/
//! openssh-portable`, has the same in its `readpass.c`). Two things of ssh
//! are needed for this, and the later one decides:
//!
//! * `force` is of OpenSSH 8.4 ("allow some additional control over the use
//!   of ssh-askpass via a new $SSH_ASKPASS_REQUIRE environment variable",
//!   its release notes, bz#69): an older ssh would go to the terminal,
//!   which is ConNAV's screen.
//! * From OpenSSH 8.5 on ssh writes `(<user>@<host>) ` before every question
//!   that a server sends (keyboard-interactive; release notes of 8.5,
//!   "ssh(1): Prefix keyboard interactive prompts with "(user@host)"",
//!   bz#3224; `sshconnect2.c`, `input_userauth_info_req`: revision 1.326,
//!   of release 8.4, hands the text of the server to `read_passphrase` as
//!   it is, and revision 1.346, of release 8.5, builds it with
//!   `"(%s@%s) %s"`). Before that a server, or a host on the way to it, can
//!   send a question that reads word for word like the one ssh itself asks
//!   for a password or a passphrase, and nothing in the text tells the two
//!   apart. The sorting below gives a saved or typed secret to the
//!   questions of ssh itself and to no other, so it is sound only with an
//!   ssh that marks the questions of a server.
//!
//! So `begin` refuses a program whose version is not known to be 8.5 or
//! later (`OLDEST`), with words that say so, and starts nothing: such an
//! ssh is started as it was before there were questions, and asks none.
//! The Windows port counts its versions as OpenSSH does
//! (`OpenSSH_for_Windows_8.6p1`, read by `sshproc::parse_version`); its
//! `sshconnect2.c` has the prefix in its release 8.6 (revision 1.347) and
//! not in its release 8.1 (revision 1.308).
//!
//! The channel. Each ssh process gets its own, with a name of 16 random
//! bytes, and a token of 32 random bytes; both are in its environment
//! (`CONNAV_ASKPASS_CHANNEL`, `CONNAV_ASKPASS_TOKEN`) and the helper finds
//! them there. Neither is a password: the token opens nothing but this one
//! channel, and it gets an answer only until the session is open or has
//! failed. After that every request gets "no answer". The channel itself,
//! and with it its name, stays for as long as the ssh process lives. A name
//! that is free can be taken by anybody on the machine who lists the pipes
//! or the folder for temporary files, and a question that ssh asks later
//! (about a new key of the host, after the session is open) would go to
//! him, and he would say yes. So "no answer" comes from this channel, and
//! the name goes when the process has ended (`sftp.rs`, `Core::fail`).
//!
//! * Windows: a named pipe `\\.\pipe\connav-askpass-<32 hex>` with one
//!   instance, made as the first of its name, that takes no client of
//!   another machine and whose access list names the user of this process
//!   and nobody else (`sys::pipe`).
//! * Elsewhere: a socket `s` in a folder `connav-askpass-<32 hex>` that
//!   this module makes with the mode 0700, in `XDG_RUNTIME_DIR` when that is
//!   a folder of the user's own for him alone, else in the folder for
//!   temporary files. Who connects is asked of the system where it tells
//!   (`sys::unix::peer_uid`), and another user is not heard.
//!
//! The helper proves nothing by being the helper. What counts is that the
//! channel can be opened by this user only, and the token. A request with
//! another token gets no answer, and so does the seventh request of one
//! process, counted with those that were refused or were no request at all
//! (`MAX_QUESTIONS`). The token is compared by opening a sealed word with
//! it (`secrets::Token`), which takes the same time for every wrong one.
//!
//! Who answers is decided by the text of the question, in the exact forms
//! OpenSSH writes, and by nothing else:
//!
//! * `<user>@<host>'s password: ` (`sshconnect2.c`, `userauth_passwd`) with
//!   the host of this session, letters compared without their case (ssh
//!   writes a name in small letters), and its user; a session without a
//!   user takes the one the question names. This is the password of the
//!   account: a typed one that came with `Ask::password`, else the one the
//!   secret store has under `ssh-password:<user>@<host>[:<port>]` (a host
//!   that holds a colon stands in brackets, `me@[fe80::1]:22`: without
//!   them it would be the name of the host `fe80::1:22` with no port), else
//!   the user is asked. It is given once. A second such question in one session
//!   gets no answer and the session ends as `sftp-password`: a saved
//!   password that is wrong is never tried twice, so it cannot lock an
//!   account. ssh is started with `NumberOfPasswordPrompts=1` and does not
//!   ask twice by itself. The question names a user and a host and no
//!   port. A host on the way to the session's (`ProxyJump` in the user's
//!   own configuration of ssh) that has the same user and the same name on
//!   another port asks in the same words: the text does not tell the two
//!   apart, and the first of them gets the password of the session.
//! * `Enter passphrase for key '<file>': ` (`sshconnect2.c`,
//!   `load_identity_file`; the name is cut at 100 bytes there) with the key
//!   file of this session: from the store (`ssh-key:<path>`, with `/` for
//!   `\`; a path that can be no name of an item is never saved), once,
//!   else the user is asked. For another key file the user is asked, and
//!   nothing is saved. A key file whose path has 100 bytes or more is never
//!   taken for the one of the question: ssh shows 100 bytes of it, and
//!   another path can begin with the same 100. It is "another key file".
//! * A question that ends in `(yes/no)? ` or `(yes/no/[fingerprint])? `, and
//!   the two lines ssh repeats it with (`sshconnect.c`, `confirm` and
//!   `check_host_key`): the question about the key of a host. It goes to the
//!   user word for word, and only `yes` or `no` goes back, as the user said.
//!   Nothing in this module answers it.
//! * With `SSH_ASKPASS_PROMPT=confirm` (`readpass.c`, `ask_permission`): a
//!   question that wants a yes. The user's yes goes back, his no is "no
//!   answer". With `none` (`notify_start`) the words want no answer: they
//!   become a note of the session.
//! * Everything else, a one-time code or a question of the server
//!   (`sshconnect2.c`, `input_userauth_info_req` writes `(<user>@<host>)`
//!   before those), a question that names another user or another host:
//!   the user is asked, what he types goes back and is kept nowhere.
//!
//! A question for the user is `Question`: `Sites::state` shows it,
//! `Sites::question` waits for one, `Sites::answer` answers it. While one
//! is open the session waits, without a limit of time; it is closed when
//! the session ends, with no answer. The texts are cleaned before they are
//! shown (`sshproc::clean`).
//!
//! The secret store is asked only for an item of this session. When it has
//! one and is locked, the user is asked to open it (kind `unlock`: an answer
//! means "look again", none means "go on without"). A typed password or
//! passphrase that came with `save` is put into the store when the session
//! has opened, and not before, and only when it was the last answer this
//! module gave to ssh and ssh did not ask for it again. When another
//! question was answered after it (a code, the key of a host, another
//! secret), it is not known which of the answers let the user in: a server
//! can refuse a password and take something else. Then nothing is saved,
//! and a note of the session says so. One case is left: a server that
//! refused the password and then let the user in by a method that asks
//! nothing (a key an agent holds). No question tells it, so that password is
//! saved, and the next connect that needs one gives it and fails.
//!
//! An ssh in a terminal (`Asks`; `remotesh.rs`: a command or a shell on the
//! host of a site). It is started by the program that has the terminal, not
//! by the engine, with the variables `Asks::begin` gives. With `force` ssh
//! asks its helper also when it has a terminal (`readpass.c`,
//! `read_passphrase`: `use_askpass` is set before `/dev/tty` is looked at,
//! and the terminal is not opened then), so its questions come here and not
//! into the middle of a screen. All of the above holds for it: a channel and
//! a token of its own, the saved password and passphrase of this entry only,
//! once each, six questions, `OLDEST`. Two things differ:
//!
//! * Nothing here sees when its session is open. So an answer is given for
//!   `ASKING` after the start and after each answer, and none later. (What
//!   ssh can ask in an open session is whether to keep new keys of the
//!   host, `clientloop.c`, `update_known_hosts`, and a line after `~C`,
//!   `process_cmdline`; both take "no answer" for no.)
//! * Nothing that is typed for it is saved, for the same reason: it is not
//!   known that it worked.
//!
//! The caller says when the process has ended (`Asks::end`); until then the
//! name of its channel is not free. When he is about to end it he says so
//! (`Asks::hang_up`): a helper that asks hears nothing from then on, also not
//! that there is no answer. ssh takes a helper that gave none for one that gave
//! an empty text (`readpass.c`, `read_passphrase`) and sends that to the server,
//! where it is a sign-in that failed. (An ssh of the engine is gone before its
//! helper hears anything: `sftp.rs`, `Core::fail`.) `Asks::password` says what
//! was given for the password of the account, and the caller, who sees how ssh
//! ended, knows a saved one that was not taken. He does not have it given
//! again then (`Ask::saved`): each terminal is a sign-in of its own, and five
//! lines with a wrong password can lock an account.
//!
//! An FTP session (`ftp.rs`) has a desk without a channel, a helper and a
//! token: its questions come from this process (`Desk::account`,
//! `Desk::certificate`). The rules for a password are the same.
//!
//! What this does not cover:
//!
//! * `OLDEST` is about the ssh that ConNAV starts. An ssh that this one
//!   starts because the user's configuration says so (`ProxyCommand ssh -W
//!   ...`, found by its name; also `ProxyJump`, which starts the same
//!   program) inherits the variables. When that one is another program and
//!   older than 8.5, a question of the host on the way comes unmarked, and
//!   can have the words of ssh's own.
//! * A process that ssh started can live on for a moment after ssh has ended
//!   and the name of the channel is free. What it asks then goes to whoever
//!   has taken the name. (Not when a session is given up before it is open:
//!   what the ssh started goes with it then, but for what `sshproc.rs` names.)
//! * The end of ConNAV in the first moments of a connect. An ssh that has just
//!   been started is not waited for then. A helper that finds nobody gives no
//!   answer, and ssh sends an empty text. (On Windows the system ends what is
//!   in the job of the ssh then, in no order that it names.)
//! * Connection sharing. With `ControlMaster auto` (or `yes`) and
//!   `ControlPersist` in the user's own configuration the first ssh for a
//!   host leaves a master in the background (`ssh.c`, `control_persist_detach`)
//!   that outlives the terminal, the session and ConNAV. It has inherited
//!   the variables, and the name of its channel is free after the ssh that
//!   was started has ended. What a master asks later (`ControlMaster ask`,
//!   new keys of the host) can go to whoever has taken the name.
//!   `ControlMaster=no` and `ControlPath=none` as fixed options would close
//!   this, and they are not given: a master is how a user signs in once for
//!   many connections. Without it each session, each line and each shell
//!   would want his one-time code or a touch of his key again, and he set
//!   it up so that they do not. (Microsoft's port has no masters.)
//!
//! No secret is in an argument list or in the environment, and none is in
//! an error, a note or a `Debug` text.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use zeroize::Zeroizing;

use crate::error::{Code, Error, Result};
use crate::events::lock;
use crate::secrets::{self, Secret, Store, Token};
use crate::sshproc::{self, clean, Site};
use crate::text::Text;

/// Requests one ssh process may make, counted with those that get no answer.
pub const MAX_QUESTIONS: u32 = 6;
/// The code of the error: the password was not taken. `Error::reason` is
/// `saved` (it came from the secret store) or `typed`.
pub const WRONG_PASSWORD: &str = "sftp-password";
/// Bytes of a question at the most.
pub const MAX_PROMPT: usize = 16 * 1024;
/// The first version of OpenSSH whose questions are answered: it has
/// `SSH_ASKPASS_REQUIRE` (8.4) and marks the questions of a server (8.5);
/// module text.
pub const OLDEST: (u32, u32) = (8, 5);
/// How long after its start, or after the last answer, a question of an ssh
/// in a terminal is answered (module text, "An ssh in a terminal").
pub const ASKING: Duration = Duration::from_secs(300);
/// Characters of a question that are shown.
const SHOWN: usize = 4096;
/// How long a helper has for its request once it is connected (Windows: the
/// end of the session ends a read that waits).
#[cfg(unix)]
const REQUEST_TIME: Duration = Duration::from_secs(10);
/// The variables of the helper (`rust/connav-askpass/src/main.rs`).
const CHANNEL: &str = "CONNAV_ASKPASS_CHANNEL";
const TOKEN: &str = "CONNAV_ASKPASS_TOKEN";

/// How a session that may be asked something is opened (`sftp::OpenOptions`).
#[derive(Clone, Debug)]
pub struct Ask {
    /// The full path of the helper program.
    pub helper: Text,
    /// The version of the ssh that is started, as `sshproc::version` read
    /// it. None, or one before `OLDEST`: nothing is started.
    pub version: Option<(u32, u32)>,
    /// What the session is opened with: its questions name this host, this
    /// user and this key file.
    pub site: Site,
    /// A password the user typed for this session: the answer to the
    /// question for the password of the account, in the place of a saved one.
    pub password: Option<Secret>,
    /// Put `password` into the secret store when the session has opened.
    pub save: bool,
    /// Take the password and the passphrase the secret store has.
    pub saved: bool,
}

/// A question for the user.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Question {
    /// Its number in this session, from 1.
    pub id: u64,
    /// `password`, `passphrase`, `other` (typed, not shown while typed),
    /// `yesno` (the answer is `yes` or `no`), `confirm` (`yes`, or none),
    /// `unlock` (module text) or `certificate` (`yes`, or none).
    pub kind: &'static str,
    /// The words of ssh, or of an FTP server, cleaned. Of a `certificate`
    /// five lines: its SHA-256, subject, issuer, first and last day.
    pub text: String,
    /// The answer can go into the secret store (`Sites::answer`, `save`).
    pub save: bool,
}

/// What a question is, by its text (module text).
#[derive(Debug, PartialEq, Eq)]
enum Prompt {
    /// The password of the account of this session; the user it names.
    Password(String),
    /// The passphrase of the key file of this session.
    Passphrase,
    /// A passphrase of another key file.
    OtherPassphrase,
    YesNo,
    Other,
}

/// The host, user and key file a question is held against.
#[derive(Debug)]
struct Facts {
    host: String,
    user: Option<String>,
    port: Option<u32>,
    /// The bytes of the path, as ssh was given them.
    identity: Option<Vec<u8>>,
}

const PASSWORD_END: &[u8] = b"'s password: ";
const PASSPHRASE_START: &[u8] = b"Enter passphrase for key '";
const PASSPHRASE_END: &[u8] = b"': ";
const YES_NO: [&[u8]; 4] =
    [b"(yes/no)? ", b"(yes/no/[fingerprint])? ", b"Please type 'yes' or 'no': ", b"Please type 'yes', 'no' or the fingerprint: "];

impl Facts {
    fn of(site: &Site) -> Facts {
        Facts {
            host: site.host.to_string_lossy().to_ascii_lowercase(),
            user: site.user.as_ref().map(Text::to_string_lossy),
            port: site.port,
            identity: site.identity.as_ref().and_then(Text::to_bytes),
        }
    }

    fn sort(&self, prompt: &[u8]) -> Prompt {
        if let Some(account) = prompt.strip_suffix(PASSWORD_END) {
            // (a user may hold an `@`, a host never does)
            let at = account.iter().rposition(|&c| c == b'@');
            let parts = at.and_then(|at| Some((std::str::from_utf8(&account[..at]).ok()?, std::str::from_utf8(&account[at + 1..]).ok()?)));
            return match parts {
                Some((user, host)) if host.eq_ignore_ascii_case(&self.host) && sshproc::is_user(user) && self.user.as_deref().is_none_or(|own| own == user) => {
                    Prompt::Password(user.to_string())
                }
                _ => Prompt::Other,
            };
        }
        if let Some(file) = prompt.strip_prefix(PASSPHRASE_START).and_then(|rest| rest.strip_suffix(PASSPHRASE_END)) {
            // `%.100s`: ssh shows at the most 100 bytes of the name. A path
            // of 100 bytes or more is never taken for it: another one can
            // begin with the same 100.
            let same = self.identity.as_ref().is_some_and(|own| {
                own.len() < 100 && own.len() == file.len() && own.iter().zip(file).all(|(a, b)| a == b || (cfg!(windows) && is_separator(*a) && is_separator(*b)))
            });
            return if same { Prompt::Passphrase } else { Prompt::OtherPassphrase };
        }
        if YES_NO.iter().any(|end| prompt.ends_with(end)) {
            return Prompt::YesNo;
        }
        Prompt::Other
    }

    /// The name of the password of `user` in the secret store; None: the
    /// account can have no item (a name that is too long).
    fn password_item(&self, user: &str) -> Option<String> {
        // (a host with a colon in brackets: `fe80::1` with the port 22
        // would have the name of `fe80::1:22` without a port)
        let host = if self.host.contains(':') { format!("[{}]", self.host) } else { self.host.clone() };
        let mut name = format!("ssh-password:{user}@{host}");
        if let Some(port) = self.port {
            name.push_str(&format!(":{port}"));
        }
        secrets::check_name(&name).is_ok().then_some(name)
    }

    /// The name of the passphrase of the session's key file in the store.
    fn key_item(&self) -> Option<String> {
        let path = String::from_utf8(self.identity.clone()?).ok()?;
        let name = format!("ssh-key:{}", path.replace('\\', "/"));
        secrets::check_name(&name).is_ok().then_some(name)
    }
}

fn is_separator(c: u8) -> bool {
    c == b'/' || c == b'\\'
}

/// The names of the two items a session can have in the secret store:
/// its password (None without a user: ssh names it then) and the
/// passphrase of its key file.
pub fn items(site: &Site) -> (Option<String>, Option<String>) {
    let facts = Facts::of(site);
    (facts.user.as_deref().and_then(|user| facts.password_item(user)), facts.key_item())
}

/// Where a given password came from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Given {
    Saved,
    Typed,
}

impl Given {
    /// `Error::reason` of `WRONG_PASSWORD`.
    fn word(self) -> &'static str {
        match self {
            Given::Saved => "saved",
            Given::Typed => "typed",
        }
    }
}

#[derive(Default)]
struct Inner {
    /// Requests so far.
    asked: u32,
    /// A helper is being answered.
    serving: bool,
    typed: Option<(Secret, bool)>,
    password: Option<Given>,
    /// A second question for the password got no answer.
    refused: bool,
    /// The user typed what the store has, which was not to be given.
    same: bool,
    /// The typed password is in the store now.
    kept: bool,
    passphrase_given: bool,
    question: Option<Question>,
    next: u64,
    /// The answer to the question with this id.
    answer: Option<(u64, Option<Secret>, bool)>,
    closed: bool,
    /// No question gets an answer, and none is told so before `closed`.
    held: bool,
    /// Answers given to ssh so far.
    answers: u32,
    /// What goes into the store when the session has opened: the item, the
    /// word, whether it is a passphrase, and which answer it was (`answers`
    /// after it).
    to_save: Vec<(String, Secret, bool, u32)>,
    notes: Vec<String>,
    /// Questions get no answer from then on (`Desk::patience`).
    until: Option<Instant>,
}

/// The questions of one ssh process (module text).
pub(crate) struct Desk {
    facts: Facts,
    /// The item of the password of an FTP session.
    item: Option<String>,
    token: Token,
    store: Store,
    saved: bool,
    /// For an ssh in a terminal: how long it is answered (`ASKING`), and
    /// that nothing typed for it is saved.
    patience: Option<Duration>,
    inner: Mutex<Inner>,
    wake: Condvar,
}

impl std::fmt::Debug for Desk {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Desk").field("facts", &self.facts).finish_non_exhaustive()
    }
}

fn shown(prompt: &[u8]) -> String {
    clean(prompt).chars().take(SHOWN).collect()
}

/// May a typed answer be this? What ssh would read of it (`readpass.c`: 1023
/// bytes, up to the first line end).
fn check_typed(answer: &Secret) -> Result<()> {
    if answer.len() > secrets::MAX_VALUE || answer.bytes().iter().any(|&c| matches!(c, 0 | b'\r' | b'\n')) {
        return Err(Error::new(Code::InvalidArgument).with_detail("an answer: 1023 bytes at the most, without NUL, carriage return and line feed"));
    }
    Ok(())
}

impl Desk {
    fn new(ask: &Ask, store: &Store, patience: Option<Duration>) -> Result<Desk> {
        if let Some(password) = &ask.password {
            check_typed(password)?;
        }
        let typed = ask.password.clone().map(|password| (password, ask.save && patience.is_none()));
        let inner = Inner { typed, until: patience.map(|patience| Instant::now() + patience), ..Inner::default() };
        Ok(Desk { facts: Facts::of(&ask.site), item: None, token: Token::new()?, store: store.clone(), saved: ask.saved, patience, inner: Mutex::new(inner), wake: Condvar::new() })
    }

    /// The desk of an FTP session, whose password has the name `item`.
    pub(crate) fn of_item(item: Option<String>, password: Option<Secret>, save: bool, saved: bool, store: &Store) -> Result<Desk> {
        let ask = Ask { helper: Text::new(), version: None, site: Site::default(), password, save, saved };
        Ok(Desk { item, ..Desk::new(&ask, store, None)? })
    }

    /// The password of an FTP session, once. `prompt`: what the server said.
    pub(crate) fn account(&self, prompt: &[u8]) -> Option<Secret> {
        let answer = self.password(self.item.clone(), prompt)?;
        self.answered();
        Some(answer)
    }

    /// Does the user take the certificate these lines tell of?
    pub(crate) fn certificate(&self, lines: &str) -> bool {
        let taken = self.ask_user("certificate", lines.as_bytes(), false).is_some();
        if taken {
            self.answered();
        }
        taken
    }

    /// Where the password came from that was not right.
    pub(crate) fn not_right(&self) -> Option<&'static str> {
        lock(&self.inner).password.map(Given::word)
    }

    fn answered(&self) {
        let mut inner = lock(&self.inner);
        inner.answers = inner.answers.saturating_add(1);
        inner.until = self.patience.map(|patience| Instant::now() + patience);
    }

    /// Can a question still get an answer?
    fn listens(inner: &Inner) -> bool {
        !inner.closed && !inner.held && (inner.serving || inner.question.is_some() || inner.until.is_none_or(|until| Instant::now() < until))
    }

    fn waiting<'a>(&self, guard: MutexGuard<'a, Inner>) -> MutexGuard<'a, Inner> {
        match self.wake.wait_timeout(guard, Duration::from_secs(1)) {
            Ok((guard, _)) => guard,
            Err(poisoned) => poisoned.into_inner().0,
        }
    }

    /// A request that was none: it counts.
    fn spoiled(&self) {
        let mut inner = lock(&self.inner);
        inner.asked = inner.asked.saturating_add(1);
    }

    /// One request of a helper: the answer, or None for "no answer".
    fn request(&self, token: &[u8], hint: &str, prompt: &[u8]) -> Option<Secret> {
        {
            let mut inner = lock(&self.inner);
            inner.asked = inner.asked.saturating_add(1);
            if inner.closed || inner.held || inner.asked > MAX_QUESTIONS || inner.until.is_some_and(|until| Instant::now() >= until) {
                return None;
            }
        }
        if !self.token.is(token) {
            return None;
        }
        let answer = match hint {
            "none" => {
                self.note(format!("ssh says: {}", shown(prompt)));
                None
            }
            "confirm" => self.ask_user("confirm", prompt, false).map(|(answer, _)| answer),
            _ => match self.facts.sort(prompt) {
                Prompt::Password(user) => self.password(self.facts.password_item(&user), prompt),
                Prompt::Passphrase => self.passphrase(prompt),
                Prompt::OtherPassphrase => self.ask_user("passphrase", prompt, false).map(|(answer, _)| answer),
                Prompt::YesNo => self.ask_user("yesno", prompt, false).map(|(answer, _)| answer),
                Prompt::Other => self.ask_user("other", prompt, false).map(|(answer, _)| answer),
            },
        };
        let answer = answer.filter(|_| !lock(&self.inner).held);
        if answer.is_some() {
            self.answered();
        }
        answer
    }

    /// ssh asks again for what it was given: what was to be saved of that
    /// kind did not work, and is not saved.
    fn not_taken(inner: &mut Inner, passphrase: bool) {
        let before = inner.to_save.len();
        inner.to_save.retain(|(_, _, is_passphrase, _)| *is_passphrase != passphrase);
        if inner.to_save.len() != before && inner.notes.len() < 16 {
            inner.notes.push(format!("the {} was not saved: ssh asked for it again", if passphrase { "passphrase" } else { "password" }));
        }
    }

    fn password(&self, item: Option<String>, prompt: &[u8]) -> Option<Secret> {
        {
            let mut inner = lock(&self.inner);
            if inner.password.is_some() {
                // never a second one (module text)
                inner.refused = true;
                Desk::not_taken(&mut inner, false);
                return None;
            }
            if let Some((typed, save)) = inner.typed.take() {
                inner.password = Some(Given::Typed);
                if let (true, Some(item)) = (save, &item) {
                    let at = inner.answers.saturating_add(1);
                    inner.to_save.push((item.clone(), typed.clone(), false, at));
                }
                return Some(typed);
            }
        }
        if let Some(saved) = item.as_ref().and_then(|item| self.from_store(item, prompt)) {
            lock(&self.inner).password = Some(Given::Saved);
            return Some(saved);
        }
        let (typed, save) = self.ask_user("password", prompt, item.is_some())?;
        let has = item.as_ref().filter(|_| !self.saved).and_then(|item| self.store.get(item).ok().flatten());
        let mut inner = lock(&self.inner);
        inner.password = Some(Given::Typed);
        inner.same = has.is_some_and(|has| has.bytes() == typed.bytes());
        if let (true, Some(item)) = (save, item) {
            let at = inner.answers.saturating_add(1);
            inner.to_save.push((item, typed.clone(), false, at));
        }
        Some(typed)
    }

    fn passphrase(&self, prompt: &[u8]) -> Option<Secret> {
        let item = self.facts.key_item();
        let first = {
            let mut inner = lock(&self.inner);
            Desk::not_taken(&mut inner, true);
            !std::mem::replace(&mut inner.passphrase_given, true)
        };
        if first {
            if let Some(saved) = item.as_ref().and_then(|item| self.from_store(item, prompt)) {
                return Some(saved);
            }
        }
        let (typed, save) = self.ask_user("passphrase", prompt, item.is_some())?;
        if let (true, Some(item)) = (save, item) {
            let mut inner = lock(&self.inner);
            let at = inner.answers.saturating_add(1);
            inner.to_save.push((item, typed.clone(), true, at));
        }
        Some(typed)
    }

    /// The item of this session that the store has. A store that is locked
    /// is the user's to open (kind `unlock`), three times at the most.
    fn from_store(&self, item: &str, prompt: &[u8]) -> Option<Secret> {
        if !self.saved {
            return None;
        }
        for _ in 0..3 {
            if !self.store.has(item).unwrap_or(false) {
                return None;
            }
            match self.store.get(item) {
                Ok(found) => return found,
                Err(e) if e.code == Code::Other(secrets::LOCKED) => {
                    self.ask_user("unlock", prompt, false)?;
                }
                Err(e) => {
                    self.note(format!("the secret store gave nothing: {e}"));
                    return None;
                }
            }
        }
        None
    }

    fn note(&self, what: String) {
        let mut inner = lock(&self.inner);
        if inner.notes.len() < 16 {
            inner.notes.push(what);
        }
    }

    /// Shows the user a question and waits for the answer; None: there is
    /// none, or the session ended.
    fn ask_user(&self, kind: &'static str, prompt: &[u8], save: bool) -> Option<(Secret, bool)> {
        let mut inner = lock(&self.inner);
        inner.next += 1;
        let id = inner.next;
        inner.question = Some(Question { id, kind, text: shown(prompt), save: save && self.patience.is_none() });
        inner.answer = None;
        self.wake.notify_all();
        let got = loop {
            if inner.closed || inner.held {
                break None;
            }
            match inner.answer.take() {
                Some((of, answer, save)) if of == id => break answer.map(|answer| (answer, save)),
                _ => inner = self.waiting(inner),
            }
        };
        inner.question = None;
        self.wake.notify_all();
        got
    }

    /// The question that is open.
    pub(crate) fn open(&self) -> Option<Question> {
        lock(&self.inner).question.clone()
    }

    /// A question that is open and has a higher id than `seen`: at once, or
    /// when one comes within `wait`. None: none came, or the session ended.
    pub(crate) fn next(&self, seen: u64, wait: Duration) -> Option<Question> {
        let until = Instant::now().checked_add(wait);
        let mut inner = lock(&self.inner);
        loop {
            if let Some(question) = inner.question.as_ref().filter(|q| q.id > seen) {
                return Some(question.clone());
            }
            let left = until.and_then(|until| until.checked_duration_since(Instant::now())).filter(|left| !left.is_zero());
            let (true, Some(left)) = (!inner.closed && !inner.held, left) else { return None };
            inner = match self.wake.wait_timeout(inner, left.min(Duration::from_secs(1))) {
                Ok((guard, _)) => guard,
                Err(poisoned) => poisoned.into_inner().0,
            };
        }
    }

    /// The user's answer to the question `id` (None: he gives none). False:
    /// that question is not open. `invalid-argument`: the answer is none the
    /// kind of the question takes; the question stays open.
    pub(crate) fn answer(&self, id: u64, answer: Option<Secret>, save: bool) -> Result<bool> {
        let mut inner = lock(&self.inner);
        let Some(question) = inner.question.as_ref().filter(|q| q.id == id) else { return Ok(false) };
        if let Some(answer) = &answer {
            let fits = match question.kind {
                "yesno" => matches!(answer.bytes(), b"yes" | b"no"),
                "confirm" | "certificate" => answer.bytes() == b"yes",
                _ => true,
            };
            if !fits {
                return Err(Error::new(Code::InvalidArgument).with_detail("the answer to this question is yes or no"));
            }
            check_typed(answer)?;
        }
        let save = save && question.save && answer.is_some();
        inner.answer = Some((id, answer, save));
        self.wake.notify_all();
        Ok(true)
    }

    /// The session ended or opened: no more questions, and the one that is
    /// open gets no answer.
    pub(crate) fn close(&self) {
        let mut inner = lock(&self.inner);
        inner.closed = true;
        inner.typed = None;
        self.wake.notify_all();
    }

    /// ssh is about to be ended: no more questions, and no word to a helper
    /// before `close` (module text, "An ssh in a terminal").
    fn hold(&self) {
        let mut inner = lock(&self.inner);
        inner.held = true;
        inner.typed = None;
        self.wake.notify_all();
    }

    /// Waits until a helper may hear that there is no answer.
    fn held_back(&self) {
        let mut inner = lock(&self.inner);
        while inner.held && !inner.closed {
            inner = self.waiting(inner);
        }
    }

    /// Is there an answer to questions yet? The session is neither open nor
    /// ended then.
    pub(crate) fn is_open(&self) -> bool {
        !lock(&self.inner).closed
    }

    /// One more login of the session of `first` asks here: the numbers of
    /// its questions go on from there, for whoever says which one he has
    /// seen.
    pub(crate) fn number_after(&self, first: &Desk) {
        let last = lock(&first.inner).next;
        lock(&self.inner).next = last;
    }

    /// The password the server took is one the user typed and nobody saved:
    /// what the store has may be one it did not take.
    pub(crate) fn typed_only(&self) -> bool {
        let inner = lock(&self.inner);
        inner.password == Some(Given::Typed) && !inner.kept
    }

    /// Is a helper being answered? The clock of the session stands then.
    pub(crate) fn busy(&self) -> bool {
        lock(&self.inner).serving
    }

    pub(crate) fn notes(&self) -> Vec<String> {
        lock(&self.inner).notes.clone()
    }

    /// With a session that did not open: was it the password? `said`: what
    /// ssh wrote. The reason of the error `WRONG_PASSWORD`, or None.
    pub(crate) fn password_failed(&self, said: &str) -> Option<&'static str> {
        let inner = lock(&self.inner);
        let given = inner.password?;
        // `sshconnect2.c`, `userauth`: "%s@%s: Permission denied (%s)."
        (inner.refused || said.contains("Permission denied")).then_some(given.word())
    }

    /// The session has opened: what was typed with `save` goes into the
    /// store, when it was the last answer ssh got (module text). `said`:
    /// what ssh wrote; a passphrase it called wrong is not saved
    /// (`sshconnect2.c`, `load_identity_file`: "bad passphrase given", and
    /// `sshkey.c`'s "incorrect passphrase supplied to decrypt private
    /// key"). What was not saved is a note.
    pub(crate) fn keep(&self, said: &str) {
        let (to_save, answers) = {
            let mut inner = lock(&self.inner);
            (std::mem::take(&mut inner.to_save), inner.answers)
        };
        let bad_passphrase = said.contains("passphrase");
        for (item, secret, passphrase, at) in to_save {
            if at != answers {
                self.note(format!(
                    "the {} was not saved: another question was answered after it, so it is not known that the server took it",
                    if passphrase { "passphrase" } else { "password" }
                ));
                continue;
            }
            if passphrase && bad_passphrase {
                self.note("the passphrase was not saved: ssh did not take it".to_string());
                continue;
            }
            match self.store.put(&item, &secret) {
                Ok(_) => lock(&self.inner).kept |= !passphrase,
                Err(e) => self.note(format!("not saved in the secret store: {e}")),
            }
        }
    }
}

// ---------------------------------------------------------------------------
// the channel
// ---------------------------------------------------------------------------

/// A reader that stops at the end of a line.
fn line(from: &mut impl Read, most: usize) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let mut one = [0u8; 1];
    loop {
        match from.read(&mut one) {
            Ok(1) if one[0] == b'\n' => return Some(out),
            Ok(1) if out.len() < most => out.push(one[0]),
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            _ => return None,
        }
    }
}

/// The request of a helper (`rust/connav-askpass/src/main.rs`): its token,
/// the hint of ssh, the question.
fn read_request(from: &mut impl Read) -> Option<(Vec<u8>, String, Vec<u8>)> {
    if line(from, 32)? != b"connav-askpass 1" {
        return None;
    }
    let token = line(from, 64)?;
    let hint = String::from_utf8(line(from, 32)?).ok()?;
    let len: usize = std::str::from_utf8(&line(from, 8)?).ok()?.parse().ok()?;
    if len > MAX_PROMPT {
        return None;
    }
    let mut prompt = vec![0u8; len];
    from.read_exact(&mut prompt).ok()?;
    Some((token, hint, prompt))
}

/// One helper that is connected: its request, and the answer.
fn talk(stream: &mut (impl Read + Write), desk: &Desk) {
    let answer = match read_request(stream) {
        Some((token, hint, prompt)) => {
            // (not before: a program that connects and says nothing does
            // not stop the clock of the session)
            lock(&desk.inner).serving = true;
            desk.request(&token, &hint, &prompt)
        }
        None => {
            desk.spoiled();
            None
        }
    };
    let sent = match &answer {
        Some(secret) => {
            let mut out = Zeroizing::new(Vec::with_capacity(3 + secret.len()));
            out.push(b'+');
            out.extend_from_slice(&(secret.len() as u16).to_be_bytes());
            out.extend_from_slice(secret.bytes());
            stream.write_all(&out)
        }
        None => {
            desk.held_back();
            stream.write_all(b"-")
        }
    };
    let _ = sent.and_then(|()| stream.flush());
    lock(&desk.inner).serving = false;
}

/// The thread of a channel is told to go, and says when it has gone.
#[derive(Default)]
struct Stop {
    asked: AtomicBool,
    gone: Mutex<bool>,
    wake: Condvar,
}

impl Stop {
    fn is_asked(&self) -> bool {
        self.asked.load(Ordering::Acquire)
    }

    fn gone(&self) {
        *lock(&self.gone) = true;
        self.wake.notify_all();
    }

    /// Waits a moment; true when the thread has gone.
    fn wait(&self) -> bool {
        let gone = lock(&self.gone);
        if *gone {
            return true;
        }
        match self.wake.wait_timeout(gone, Duration::from_millis(20)) {
            Ok((gone, _)) => *gone,
            Err(poisoned) => *poisoned.into_inner().0,
        }
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn random_name() -> Result<String> {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).map_err(|_| Error::new(Code::Io).with_detail("the system gave no random bytes"))?;
    Ok(format!("connav-askpass-{}", hex(&bytes)))
}

/// The channel of one ssh process and the thread that serves it. Dropping
/// it closes it.
pub(crate) struct Channel {
    /// What the helper opens.
    name: Text,
    desk: Arc<Desk>,
    stop: Arc<Stop>,
    /// The server end of the pipe, until the channel is closed: the name is
    /// there for as long as one handle of it is.
    #[cfg(windows)]
    pipe: Mutex<Option<Arc<std::fs::File>>>,
    #[cfg(unix)]
    folder: std::path::PathBuf,
}

impl Channel {
    /// The variables the ssh process gets: the helper, that it is used for
    /// every question, the channel and its token.
    pub(crate) fn env(&self, helper: &Text) -> Result<Vec<(&'static str, std::ffi::OsString)>> {
        Ok(vec![
            ("SSH_ASKPASS", helper.to_os()?),
            ("SSH_ASKPASS_REQUIRE", "force".into()),
            (CHANNEL, self.name.to_os()?),
            (TOKEN, self.desk.token.hex().into()),
        ])
    }

    #[cfg(test)]
    pub(crate) fn name(&self) -> &Text {
        &self.name
    }

    /// Ends the channel: the thread goes, the name is free, and a helper
    /// that waits gets no answer. Returns when that is so, or after four
    /// seconds.
    pub(crate) fn close(&self) {
        self.desk.close();
        if self.stop.asked.swap(true, Ordering::AcqRel) {
            return;
        }
        for _ in 0..200 {
            if self.stop.wait() {
                break;
            }
            self.poke();
        }
        #[cfg(windows)]
        drop(lock(&self.pipe).take());
        #[cfg(unix)]
        {
            let _ = std::fs::remove_file(self.folder.join("s"));
            let _ = std::fs::remove_dir(&self.folder);
        }
    }
}

impl Drop for Channel {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(windows)]
impl Channel {
    fn open(desk: Arc<Desk>) -> Result<Channel> {
        let name = Text::from(format!(r"\\.\pipe\{}", random_name()?));
        let io = |e: std::io::Error| Error::from_io_bare(&e).with_detail("the channel for the questions of ssh could not be made");
        let pipe = Arc::new(crate::sys::pipe::create(&name).map_err(io)?);
        let stop = Arc::new(Stop::default());
        let (served, theirs, told) = (pipe.clone(), desk.clone(), stop.clone());
        let serve = move || {
            let mut failed = 0;
            while !told.is_asked() && failed < 100 {
                failed = if Channel::serve_one(&served, &theirs, &told) { 0 } else { failed + 1 };
            }
            told.gone();
        };
        crate::sys::spawn("askpass", serve).map_err(|e| Error::from_io_bare(&e).with_detail("cannot start a thread"))?;
        Ok(Channel { name, desk, stop, pipe: Mutex::new(Some(pipe)) })
    }

    /// One round of the thread of a channel: waits for a helper at `pipe`,
    /// answers it and lets it go. False: no helper could be waited for.
    fn serve_one(pipe: &std::fs::File, desk: &Desk, stop: &Stop) -> bool {
        let came = crate::sys::pipe::connect(pipe).is_ok();
        if came && !stop.is_asked() {
            talk(&mut &*pipe, desk);
            // until the helper has read the answer and gone; what else it
            // writes is nothing
            let mut rest = [0u8; 64];
            for _ in 0..64 {
                if !matches!((&*pipe).read(&mut rest), Ok(n) if n > 0) {
                    break;
                }
            }
        }
        // Also when nobody could be waited for. That is so after a client
        // that opened the pipe and closed it before the wait began: the
        // pipe takes the next client only when it was told that this one
        // has gone (Microsoft Learn, "ConnectNamedPipe": the call fails
        // with ERROR_NO_DATA until `DisconnectNamedPipe`). Without it the
        // wait fails at once every time, the thread uses up its tries and
        // ends, and no later question gets an answer.
        let _ = crate::sys::pipe::disconnect(pipe);
        came
    }

    /// Wakes the thread out of the call it waits in.
    fn poke(&self) {
        if let Some(pipe) = lock(&self.pipe).as_ref() {
            crate::sys::pipe::cancel(pipe);
        }
        if let Ok(name) = self.name.to_os() {
            let _ = std::fs::OpenOptions::new().read(true).write(true).open(name);
        }
    }
}

#[cfg(unix)]
impl Channel {
    /// The folder the channels are made in (module text).
    fn above() -> std::path::PathBuf {
        use std::os::unix::fs::MetadataExt;
        let own = |path: &std::path::PathBuf| {
            path.is_absolute()
                && std::fs::symlink_metadata(path).is_ok_and(|m| m.is_dir() && m.uid() == crate::sys::unix::euid() && m.mode() & 0o077 == 0)
        };
        match std::env::var_os("XDG_RUNTIME_DIR").map(std::path::PathBuf::from) {
            Some(path) if own(&path) => path,
            _ => std::env::temp_dir(),
        }
    }

    fn open(desk: Arc<Desk>) -> Result<Channel> {
        use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
        let folder = Channel::above().join(random_name()?);
        let io = |e: std::io::Error| Error::from_io_bare(&e).with_detail("the channel for the questions of ssh could not be made");
        std::fs::DirBuilder::new().mode(0o700).create(&folder).map_err(io)?;
        let made = (|| {
            // (a folder for temporary files may have odd rules of its own)
            let meta = std::fs::symlink_metadata(&folder)?;
            if !meta.is_dir() || meta.uid() != crate::sys::unix::euid() || meta.mode() & 0o077 != 0 {
                return Err(std::io::Error::from(std::io::ErrorKind::PermissionDenied));
            }
            let path = folder.join("s");
            let listener = std::os::unix::net::UnixListener::bind(&path)?;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
            Ok(listener)
        })();
        let listener = match made {
            Ok(listener) => listener,
            Err(e) => {
                let _ = std::fs::remove_file(folder.join("s"));
                let _ = std::fs::remove_dir(&folder);
                return Err(io(e));
            }
        };
        let name = Text::from_os(folder.join("s").as_os_str());
        let stop = Arc::new(Stop::default());
        let (theirs, told) = (desk.clone(), stop.clone());
        let serve = move || {
            let mut failed = 0;
            while !told.is_asked() && failed < 100 {
                let Ok((mut stream, _)) = listener.accept() else {
                    failed += 1;
                    continue;
                };
                failed = 0;
                if told.is_asked() {
                    break;
                }
                if crate::sys::unix::peer_uid(&stream).is_some_and(|uid| uid != crate::sys::unix::euid()) {
                    theirs.spoiled();
                    continue;
                }
                let _ = stream.set_read_timeout(Some(REQUEST_TIME));
                talk(&mut stream, &theirs);
            }
            told.gone();
        };
        if let Err(e) = crate::sys::spawn("askpass", serve) {
            let _ = std::fs::remove_file(folder.join("s"));
            let _ = std::fs::remove_dir(&folder);
            return Err(Error::from_io_bare(&e).with_detail("cannot start a thread"));
        }
        Ok(Channel { name, desk, stop, folder })
    }

    /// Wakes the thread out of the call it waits in.
    fn poke(&self) {
        let _ = std::os::unix::net::UnixStream::connect(self.folder.join("s"));
    }
}

/// The desk and the channel of a session that is about to start. Refuses
/// what cannot work (module text) and starts nothing.
pub(crate) fn begin(ask: &Ask, store: &Store) -> Result<(Arc<Desk>, Channel)> {
    begin_for(ask, store, None)
}

fn begin_for(ask: &Ask, store: &Store, patience: Option<Duration>) -> Result<(Arc<Desk>, Channel)> {
    let refused = |what: String| Error::new(Code::Unsupported).with_detail(what);
    match ask.version {
        Some(version) if version >= OLDEST => {}
        Some((major, minor)) => {
            return Err(refused(format!(
                "this ssh is OpenSSH {major}.{minor}. ConNAV answers the questions of ssh (a password, a passphrase, the key of a host) from version {}.{} on: an older one does not mark the questions of a server, or cannot hand its questions to a program",
                OLDEST.0, OLDEST.1
            )))
        }
        None => {
            return Err(refused(format!(
                "this ssh did not say that it is OpenSSH {}.{} or later, so ConNAV cannot answer its questions (a password, a passphrase, the key of a host)",
                OLDEST.0, OLDEST.1
            )))
        }
    }
    sshproc::check_program(&ask.helper)?;
    let is_file = ask.helper.to_os().ok().is_some_and(|path| std::fs::metadata(path).is_ok_and(|m| m.is_file()));
    if !is_file {
        return Err(Error::new(Code::NotFound).with_path(&ask.helper).with_detail("the helper program for the questions of ssh is not there"));
    }
    let desk = Arc::new(Desk::new(ask, store, patience)?);
    let channel = Channel::open(desk.clone())?;
    Ok((desk, channel))
}

// ---------------------------------------------------------------------------
// an ssh in a terminal
// ---------------------------------------------------------------------------

/// `Engine::asks`: the questions of each ssh that runs in a terminal of the
/// caller (module text). Dropping it closes every channel.
pub struct Asks {
    store: Store,
    /// The last number, and what is open. The channel is after the desk: it
    /// is dropped by the last call that has it.
    open: Mutex<(u64, HashMap<u64, Arc<(Arc<Desk>, Channel)>>)>,
}

impl Asks {
    pub(crate) fn new(store: &Store) -> Asks {
        Asks { store: store.clone(), open: Mutex::new((0, HashMap::new())) }
    }

    /// A channel for one ssh that the caller is about to start in a
    /// terminal: its number, and the variables this ssh gets. `ask.save`
    /// counts for nothing. Refuses what `Sites::open` refuses (`unsupported`
    /// for an ssh before `OLDEST`, a helper that is not there).
    pub fn begin(&self, ask: &Ask) -> Result<(u64, Vec<(&'static str, std::ffi::OsString)>)> {
        let (desk, channel) = begin_for(ask, &self.store, Some(ASKING))?;
        let env = channel.env(&ask.helper)?;
        let mut open = lock(&self.open);
        open.0 += 1;
        let id = open.0;
        open.1.insert(id, Arc::new((desk, channel)));
        Ok((id, env))
    }

    fn of(&self, id: u64) -> Option<Arc<(Arc<Desk>, Channel)>> {
        lock(&self.open).1.get(&id).cloned()
    }

    /// `(listens, question)`: the question of the ssh `id` that waits for
    /// the user and has a higher number than `seen`, at once or when one
    /// comes within `wait`. `listens` False: no question of it gets an
    /// answer any more, so there is nothing to wait for.
    pub fn question(&self, id: u64, seen: u64, wait: Duration) -> (bool, Option<Question>) {
        let Some(open) = self.of(id) else { return (false, None) };
        let found = open.0.next(seen, wait);
        let listens = Desk::listens(&lock(&open.0.inner));
        (listens, found)
    }

    /// The user's answer to a question, as `Sites::answer`; nothing is saved.
    pub fn answer(&self, id: u64, question: u64, answer: Option<Secret>) -> Result<bool> {
        match self.of(id) {
            Some(open) => open.0.answer(question, answer, false),
            None => Ok(false),
        }
    }

    /// The ssh `id` is being ended, now, by the caller: no question of it gets
    /// an answer any more, and a helper that waits hears nothing before `end`
    /// (module text). Its channel stays.
    pub fn hang_up(&self, id: u64) {
        if let Some(open) = self.of(id) {
            open.0.hold();
        }
    }

    /// What the ssh `id` was given for the password of the account, and
    /// whether it asked for it again, which means that the server did not
    /// take it: `saved`, `typed`, or `same`, typed when the saved one was not
    /// to be given (`Ask::saved`), and the same word. None: nothing was given.
    pub fn password(&self, id: u64) -> Option<(&'static str, bool)> {
        let open = self.of(id)?;
        let inner = lock(&open.0.inner);
        let given = match inner.password? {
            Given::Saved => "saved",
            Given::Typed if inner.same => "same",
            Given::Typed => "typed",
        };
        Some((given, inner.refused))
    }

    /// The ssh `id` has ended: its channel goes, and the name of it. False:
    /// there is none with this number.
    pub fn end(&self, id: u64) -> bool {
        let gone = lock(&self.open).1.remove(&id);
        if let Some(open) = &gone {
            open.1.close();
        }
        gone.is_some()
    }
}

#[cfg(test)]
mod tests;

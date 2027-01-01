//! The binding of the sessions of sites (`connav_core::sftp`, `engine.sftp`),
//! which are SFTP or a shell of the host (`connav_core::scpshell`). A file of
//! a server is reached through its location, `sftp:<site>/<path>` or
//! `scp:<site>/<path>`, by every call that takes a location; these calls open
//! and end the session a site needs. An FTP session is opened by `ftp_open`
//! (`ftp.rs`), and the other calls here are for it too. The rules of the boundary are at the top of `lib.rs`.
//!
//! ```text
//! sftp_open(engine, site, program, args, *, start=None, timeout=30.0,
//!           helper=None, version=None, host=None, user=None, port=None,
//!           identity=None, password=None, save=False, saved=True, kind="sftp",
//!           names=None)
//!         -> (version, extensions, home, start)
//!     starts `program` (a full path) with the list `args` and opens the
//!     session `site` over its input and output. `site` is the name the
//!     locations have: letters, digits, `.`, `_`, `@` and `-`. Blocks until
//!     the server answered. version: 3. extensions: [(name, version), ...]
//!     as the server names them. home: the location of the folder the server
//!     starts in. start: the location to go to: that of the folder `start`
//!     (a path of the server) when it is one, else home, with a note in
//!     `sftp_state`.
//!     kind: "sftp", or "scp": the program is a shell of a host with an scp
//!     beside it, `args` are those of `sftp_args(..., kind="scp")`, and the
//!     locations have the scheme `scp`. version is 0 then, and extensions
//!     says what the host has: ("times", "seconds" or "minutes"), ("parts",
//!     "yes" or "no": a viewer reads parts of a file, or all of it first).
//!     A site has one session, of either kind.
//!     helper: None, the program is started as it is given, and whatever it
//!     would ask fails. A full path of ConNAV's helper program
//!     (`rust/connav-askpass`): the session may be asked something by ssh,
//!     and `args` are those of `sftp_args(..., ask=True)`. Then
//!       version   (major, minor) of the ssh that `program` is, as
//!                 `ssh_version` read it; None or one before 8.5 is refused
//!       host, user, port, identity   the entry the arguments were made of:
//!                 the questions of ssh name them (host is needed)
//!       password  a str the user typed for this session: the answer to the
//!                 question for the password of the account, once
//!       save      put `password` into the secret store when the session
//!                 has opened
//!       saved     take the password and the passphrase the secret store has
//!     user: also without helper, the account whose rights a listing says
//!     (`Listing.rights`) where the host does not say who is logged in.
//!     names: None, or (program, args, version) for one more login of the
//!     kind "sftp": `program` is started with `args`, those of
//!     `sftp_args(..., kind="scp")`, when the session has opened, is asked
//!     for the names of the accounts and ended, before the call returns.
//!     version: that of this program, when it may ask through helper, else
//!     None. Its questions come as those of the session, whose state is
//!     "connected" by then; `password` is not given to it. When it fails
//!     nothing says so.
//!     While the call blocks, a question for the user is in `sftp_state` and
//!     comes from `sftp_question`; `sftp_answer` takes his answer. Errors:
//!       timed-out      no answer in `timeout` seconds (for each answer; the
//!                      time a question waits for the user does not count)
//!       not-connected  the program ended first; `detail` is what it said
//!       sftp-password  the same, after the password of the account was
//!                      given and not taken; `reason` is "saved" (from the
//!                      secret store) or "typed" (`password`)
//!       protocol       what came is no SFTP, or not the answers of a shell
//!                      alone; `detail` says what
//!       unsupported    the server speaks another version than 3; the host
//!                      has no scp, or lists in a form that is not known; or
//!                      `helper` with an ssh before 8.5, which can ask
//!                      nothing through a helper (`detail` says so)
//!       exists         the site has a session that has not ended
//!       invalid-name   `site` cannot be part of a location
//!       invalid-argument  `password` is none ssh could read (a line end,
//!                      1024 bytes or more); `helper` is no full path
//!       not-found, permission, ...   the program or the helper could not
//!                      be started
//!     After an error the program is gone and the site has no session.
//! sftp_close(engine, site) -> bool
//!     ends the session and its program; False: there was none. A job that
//!     works on the site fails at its next step with `not-connected`. A
//!     question that waits is closed, and the `sftp_open` that blocks ends.
//! sftp_leave_names(engine, site) -> bool
//!     ends the one more login of `names`, and that alone: its program goes,
//!     no question of it waits any more, and the `sftp_open` that blocks
//!     returns the open session. One that did not begin yet does not begin.
//!     False: none went on. Waits until the program is gone.
//! sftp_state(engine, site) -> None | (state, version, extensions, messages,
//!         notes, home, start, pid, code, detail, question)
//!     None: the site has no session. state: "connecting", "connected" or
//!     "closed" (it ended by itself; code and detail say why, and every
//!     call for the site is `not-connected` until a new sftp_open). version,
//!     home and start are None while connecting. messages: what the program
//!     wrote to its error output, the last 64 KiB, without control
//!     characters. notes: [str, ...], what the session left out or left
//!     behind (a name of a listing that can be none, an old file that could
//!     not be removed after a replace, words of ssh that wanted no answer,
//!     a password that could not be saved). pid: the number of the process;
//!     an FTP session has a number that no process has.
//!     question: None, or the question that waits, as `sftp_question`
//!     gives it.
//! sftp_question(engine, site, seen=0, wait=0.0) -> None | (id, kind, text, save)
//!     the question of ssh that waits for the user in the session `site`
//!     and has a higher id than `seen`: at once, or when one comes within
//!     `wait` seconds (60 at the most). None: none came, or the site has no
//!     session that is asked something. kind:
//!       "password"    the password of the account of the session
//!       "passphrase"  the passphrase of a key file
//!       "other"       anything else that is typed, such as a one-time code
//!       "yesno"       the answer is "yes" or "no" (the key of a host)
//!       "confirm"     the answer is "yes", or none
//!       "unlock"      the secret store has what ssh asks for and is locked:
//!                     any answer means "look again", none "go on without"
//!       "certificate" the certificate of an FTP server (`ftp.rs`): "yes", or
//!                     none
//!     text: the words of ssh, without control characters. save: the answer
//!     can go into the secret store.
//! sftp_answer(engine, site, id, answer=None, save=False) -> bool
//!     the user's answer to the question `id`: a str, or None for "no
//!     answer". save: put it into the secret store when the session has
//!     opened (only for a question that has `save`). False: that question
//!     waits no more. `invalid-argument`: the answer is none this kind of
//!     question takes; it waits on.
//! sftp_sites(engine) -> [site, ...]     the sites that have a session
//! ssh_version(engine, program) -> (text, None | (major, minor))
//!     starts `program` (a full path) with `-V` and gives the first line of
//!     what it says, and the version of OpenSSH in it. Asked once for a
//!     path; the answer is kept while the engine lives. `timed-out`: it
//!     said nothing in ten seconds.
//! ```
//!
//! No answer and no password is in an error, a state or a note. Nothing here
//! connects again by itself. Every call releases the interpreter lock while
//! it waits.

use std::ffi::OsString;
use std::time::Duration;

use pyo3::prelude::*;
use pyo3::types::PyTuple;

use connav_core::askpass::{Ask, Question};
use connav_core::sftp::{ByCommand, OpenOptions};
use connav_core::sshproc::Site;
use connav_core::text::Text;

use crate::secrets::secret_in;
use crate::sshproc::kind_in;
use crate::{invalid, names_in, number, raise, text_in, text_out};

type OpenedOut<'py> = (u32, Vec<(String, String)>, Bound<'py, PyAny>, Bound<'py, PyAny>);

/// `(major, minor)` as an argument.
pub(crate) fn version_in(given: &Bound<'_, PyAny>) -> PyResult<(u32, u32)> {
    let bad = || invalid("version: None or (major, minor)");
    let pair = given.cast::<PyTuple>().map_err(|_| bad())?;
    if pair.len() != 2 {
        return Err(bad());
    }
    Ok((number::<u32>(&pair.get_item(0)?).map_err(|_| bad())?, number::<u32>(&pair.get_item(1)?).map_err(|_| bad())?))
}

#[pyfunction]
#[pyo3(signature = (engine, site, program, args, *, start=None, timeout=30.0, helper=None, version=None, host=None, user=None, port=None, identity=None, password=None, save=false, saved=true, kind="sftp", names=None))]
#[allow(clippy::too_many_arguments)]
fn sftp_open<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    site: OsString,
    program: OsString,
    args: Bound<'py, PyAny>,
    start: Option<OsString>,
    timeout: f64,
    helper: Option<OsString>,
    version: Option<Bound<'py, PyAny>>,
    host: Option<OsString>,
    user: Option<OsString>,
    port: Option<Bound<'py, PyAny>>,
    identity: Option<OsString>,
    password: Option<Bound<'py, PyAny>>,
    save: bool,
    saved: bool,
    kind: &str,
    names: Option<(OsString, Bound<'py, PyAny>, Option<Bound<'py, PyAny>>)>,
) -> PyResult<OpenedOut<'py>> {
    if !(timeout.is_finite() && timeout > 0.0 && timeout <= 86_400.0) {
        return Err(invalid("timeout: seconds, more than 0 and a day at the most"));
    }
    let args: Vec<Text> = names_in(&args)?.into_iter().map(text_in).collect();
    let user = user.map(text_in);
    let ask = match helper {
        Some(helper) => {
            let host = host.ok_or_else(|| invalid("host: the host of the entry is needed with helper"))?;
            let port = port.as_ref().map(number::<u32>).transpose()?;
            Some(Ask {
                helper: text_in(helper),
                version: version.as_ref().map(version_in).transpose()?,
                // (the settings of the entry are in `args` and ask nothing)
                site: Site { host: text_in(host), user: user.clone(), port, identity: identity.map(text_in), ..Site::default() },
                password: password.as_ref().map(|given| secret_in(given, "password")).transpose()?,
                save,
                saved,
            })
        }
        None => {
            if password.is_some() || save {
                return Err(invalid("password and save need helper: a password is given to ssh through it only"));
            }
            None
        }
    };
    let names = match names {
        Some((program, args, version)) => Some(ByCommand {
            program: text_in(program),
            args: names_in(&args)?.into_iter().map(text_in).collect(),
            ask: match (&ask, version) {
                (Some(ask), Some(version)) => Some(Ask { version: Some(version_in(&version)?), ..ask.clone() }),
                _ => None,
            },
        }),
        None => None,
    };
    let options = OpenOptions { scheme: kind_in(kind)?, start: start.map(text_in), timeout: Duration::from_secs_f64(timeout), ask, user, names };
    let (site, program) = (text_in(site), text_in(program));
    let engine = &engine.get().inner;
    let opened = py.detach(|| engine.sftp.open(&site, &program, &args, &options)).map_err(raise)?;
    Ok((opened.version, opened.extensions, text_out(py, &opened.home)?, text_out(py, &opened.start)?))
}

#[pyfunction]
fn sftp_close(py: Python<'_>, engine: &Bound<'_, crate::Engine>, site: OsString) -> bool {
    let site = text_in(site);
    let engine = &engine.get().inner;
    py.detach(|| engine.sftp.close(&site))
}

#[pyfunction]
fn sftp_leave_names(py: Python<'_>, engine: &Bound<'_, crate::Engine>, site: OsString) -> bool {
    let site = text_in(site);
    let engine = &engine.get().inner;
    py.detach(|| engine.sftp.leave_names(&site))
}

pub(crate) type QuestionOut = (u64, &'static str, String, bool);

pub(crate) fn question_out(question: Question) -> QuestionOut {
    (question.id, question.kind, question.text, question.save)
}

type StateOut<'py> = (
    &'static str,
    Option<u32>,
    Vec<(String, String)>,
    String,
    Vec<String>,
    Option<Bound<'py, PyAny>>,
    Option<Bound<'py, PyAny>>,
    u32,
    Option<String>,
    Option<String>,
    Option<QuestionOut>,
);

#[pyfunction]
fn sftp_state<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, site: OsString) -> PyResult<Option<StateOut<'py>>> {
    let site = text_in(site);
    let engine = &engine.get().inner;
    let Some(state) = py.detach(|| engine.sftp.state(&site)) else { return Ok(None) };
    let (version, extensions, home, start) = match &state.opened {
        Some(opened) => (Some(opened.version), opened.extensions.clone(), Some(text_out(py, &opened.home)?), Some(text_out(py, &opened.start)?)),
        None => (None, Vec::new(), None, None),
    };
    let (code, detail) = match state.error {
        Some(e) => (Some(e.code.as_str().to_string()), e.detail),
        None => (None, None),
    };
    Ok(Some((state.phase, version, extensions, state.messages, state.notes, home, start, state.pid, code, detail, state.question.map(question_out))))
}

#[pyfunction]
#[pyo3(signature = (engine, site, seen=0, wait=0.0))]
fn sftp_question(py: Python<'_>, engine: &Bound<'_, crate::Engine>, site: OsString, seen: u64, wait: f64) -> PyResult<Option<QuestionOut>> {
    if !(wait.is_finite() && (0.0..=60.0).contains(&wait)) {
        return Err(invalid("wait: seconds, 0 to 60"));
    }
    let (site, wait) = (text_in(site), Duration::from_secs_f64(wait));
    let engine = &engine.get().inner;
    Ok(py.detach(|| engine.sftp.question(&site, seen, wait)).map(question_out))
}

#[pyfunction]
#[pyo3(signature = (engine, site, id, answer=None, save=false))]
fn sftp_answer(py: Python<'_>, engine: &Bound<'_, crate::Engine>, site: OsString, id: u64, answer: Option<Bound<'_, PyAny>>, save: bool) -> PyResult<bool> {
    let answer = answer.as_ref().map(|given| secret_in(given, "answer")).transpose()?;
    let site = text_in(site);
    let engine = &engine.get().inner;
    py.detach(|| engine.sftp.answer(&site, id, answer, save)).map_err(raise)
}

#[pyfunction]
fn sftp_sites<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let engine = &engine.get().inner;
    let sites = py.detach(|| engine.sftp.sites());
    sites.iter().map(|site| text_out(py, site)).collect()
}

#[pyfunction]
fn ssh_version(py: Python<'_>, engine: &Bound<'_, crate::Engine>, program: OsString) -> PyResult<(String, Option<(u32, u32)>)> {
    let program = text_in(program);
    let engine = &engine.get().inner;
    let version = py.detach(|| engine.sftp.ssh_version(&program)).map_err(raise)?;
    Ok((version.text, version.number))
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SFTP_TIMEOUT", connav_core::sftp::START_TIMEOUT.as_secs_f64())?;
    m.add("SFTP_WRONG_PASSWORD", connav_core::askpass::WRONG_PASSWORD)?;
    m.add("SSH_OLDEST", connav_core::askpass::OLDEST)?;
    m.add_function(wrap_pyfunction!(sftp_open, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_close, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_leave_names, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_state, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_question, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_answer, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_sites, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_version, m)?)?;
    Ok(())
}

//! The binding of commands and a shell on the host of a site
//! (`connav_core::remotesh`) and of the questions of an ssh that runs in a
//! terminal (`connav_core::askpass::Asks`, `engine.asks`). The caller starts
//! that ssh itself, from these arguments and with these variables. The rules
//! of the boundary are at the top of `lib.rs`.
//!
//! ```text
//! ssh_shell_args(host, folder, user=None, port=None, identity=None, ask=False,
//!                *, compression=False, keep_alive=0, agent=True) -> [str, ...]
//!     the arguments of ssh for a shell of the user in `folder`, a full path
//!     of the host:
//!     -t [-o NumberOfPasswordPrompts=1] [settings] [-l user] [-p port]
//!     [-i identity] host -- <one line for the login shell there>
//!     compression, keep_alive, agent: the settings, as for `sftp_args`.
//!     The line has the folder in it as one quoted word, whatever its name
//!     holds (`connav_core::remotesh`, module text). ask: the questions of
//!     ssh go to ConNAV (`ssh_ask_begin`); else ssh asks in its terminal.
//!     Starts nothing and looks nothing up. `invalid-argument`: a field of
//!     the entry, as with `sftp_args`. `invalid-name`: the folder is no full
//!     path, or has a line end or a NUL in it, or (on Windows) cannot be
//!     given to ssh as it is. `unsupported`: a folder of a Windows host.
//! ssh_exec_args(host, folder, line, user=None, port=None, identity=None,
//!               ask=False, *, compression=False, keep_alive=0, agent=True)
//!         -> [str, ...]
//!     the same for one line of the user. His shell on the host reads it as
//!     he typed it, and only when the shell got into the folder.
//! ssh_ask_begin(engine, helper, version, host, user=None, port=None,
//!               identity=None, saved=True) -> (id, [(name, value), ...])
//!     a channel for the questions of one ssh that the caller is about to
//!     start in a terminal, with `args` made with ask=True: its number, and
//!     the variables that ssh gets. helper, version, host, user, port,
//!     identity, saved: as for `sftp_open`, with its errors. No password is
//!     in the variables.
//! ssh_ask_question(engine, id, seen=0, wait=0.0)
//!         -> (listens, None | (question, kind, text, save))
//!     the question that waits for the user and has a higher number than
//!     `seen`: at once, or when one comes within `wait` seconds (60 at the
//!     most). The question is that of `sftp_question`; `save` is False.
//!     listens False: this ssh gets no answers any more (it was hung up or
//!     has ended, or five minutes went by since its start or the last
//!     answer), and nobody has to ask again.
//! ssh_ask_answer(engine, id, question, answer=None) -> bool
//!     as `sftp_answer`. What is typed for these is never saved.
//! ssh_ask_hang_up(engine, id)
//!     the caller ends the ssh now: its helper hears nothing more before
//!     `ssh_ask_end`, a question that waits gets no answer, and no
//!     later one gets any. The channel stays, so its name is not free.
//! ssh_ask_password(engine, id) -> None | (given, again)
//!     what this ssh was given for the password of the account: "saved",
//!     "typed", or "same", typed with saved=False, and the same as the
//!     saved one. again: it asked for it once more, so the server did not
//!     take it. None: nothing was given, or there is none with this number.
//! ssh_ask_end(engine, id) -> bool
//!     the ssh has ended, and the caller knows it: the channel goes. False:
//!     there is none with this number. Waits a moment.
//! ```

use std::ffi::OsString;
use std::time::Duration;

use pyo3::prelude::*;

use connav_core::askpass::Ask;
use connav_core::remotesh;
use connav_core::text::Text;

use crate::secrets::secret_in;
use crate::sftp::{question_out, version_in, QuestionOut};
use crate::sshproc::{site_in, with_settings, Setting};

use crate::{invalid, raise, text_in, text_out};

fn args_out<'py>(py: Python<'py>, args: &[Text]) -> PyResult<Vec<Bound<'py, PyAny>>> {
    args.iter().map(|arg| text_out(py, arg)).collect()
}

#[pyfunction]
#[pyo3(signature = (host, folder, user=None, port=None, identity=None, ask=false, *, compression=None, keep_alive=None, agent=None))]
#[allow(clippy::too_many_arguments)]
fn ssh_shell_args<'py>(
    py: Python<'py>,
    host: OsString,
    folder: OsString,
    user: Option<OsString>,
    port: Option<Bound<'py, PyAny>>,
    identity: Option<OsString>,
    ask: bool,
    compression: Setting<'py>,
    keep_alive: Setting<'py>,
    agent: Setting<'py>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let site = with_settings(site_in(host, user, port, identity)?, compression, keep_alive, agent)?;
    args_out(py, &remotesh::ssh_shell_args(&site, &text_in(folder), ask).map_err(raise)?)
}

#[pyfunction]
#[pyo3(signature = (host, folder, line, user=None, port=None, identity=None, ask=false, *, compression=None, keep_alive=None, agent=None))]
#[allow(clippy::too_many_arguments)]
fn ssh_exec_args<'py>(
    py: Python<'py>,
    host: OsString,
    folder: OsString,
    line: OsString,
    user: Option<OsString>,
    port: Option<Bound<'py, PyAny>>,
    identity: Option<OsString>,
    ask: bool,
    compression: Setting<'py>,
    keep_alive: Setting<'py>,
    agent: Setting<'py>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let site = with_settings(site_in(host, user, port, identity)?, compression, keep_alive, agent)?;
    args_out(py, &remotesh::ssh_exec_args(&site, &text_in(folder), &text_in(line), ask).map_err(raise)?)
}

type BegunOut<'py> = (u64, Vec<(&'static str, Bound<'py, PyAny>)>);

#[pyfunction]
#[pyo3(signature = (engine, helper, version, host, user=None, port=None, identity=None, saved=true))]
#[allow(clippy::too_many_arguments)]
fn ssh_ask_begin<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    helper: OsString,
    version: Option<Bound<'py, PyAny>>,
    host: OsString,
    user: Option<OsString>,
    port: Option<Bound<'py, PyAny>>,
    identity: Option<OsString>,
    saved: bool,
) -> PyResult<BegunOut<'py>> {
    let version = version.as_ref().map(version_in).transpose()?;
    let ask = Ask { helper: text_in(helper), version, site: site_in(host, user, port, identity)?, password: None, save: false, saved };
    let engine = &engine.get().inner;
    let (id, env) = py.detach(|| engine.asks.begin(&ask)).map_err(raise)?;
    let env = env.iter().map(|(name, value)| Ok((*name, text_out(py, &Text::from_os(value))?))).collect::<PyResult<_>>()?;
    Ok((id, env))
}

#[pyfunction]
#[pyo3(signature = (engine, id, seen=0, wait=0.0))]
fn ssh_ask_question(py: Python<'_>, engine: &Bound<'_, crate::Engine>, id: u64, seen: u64, wait: f64) -> PyResult<(bool, Option<QuestionOut>)> {
    if !(wait.is_finite() && (0.0..=60.0).contains(&wait)) {
        return Err(invalid("wait: seconds, 0 to 60"));
    }
    let engine = &engine.get().inner;
    let (listens, question) = py.detach(|| engine.asks.question(id, seen, Duration::from_secs_f64(wait)));
    Ok((listens, question.map(question_out)))
}

#[pyfunction]
#[pyo3(signature = (engine, id, question, answer=None))]
fn ssh_ask_answer(py: Python<'_>, engine: &Bound<'_, crate::Engine>, id: u64, question: u64, answer: Option<Bound<'_, PyAny>>) -> PyResult<bool> {
    let answer = answer.as_ref().map(|given| secret_in(given, "answer")).transpose()?;
    let engine = &engine.get().inner;
    py.detach(|| engine.asks.answer(id, question, answer)).map_err(raise)
}

#[pyfunction]
fn ssh_ask_hang_up(py: Python<'_>, engine: &Bound<'_, crate::Engine>, id: u64) {
    let engine = &engine.get().inner;
    py.detach(|| engine.asks.hang_up(id));
}

#[pyfunction]
fn ssh_ask_password(py: Python<'_>, engine: &Bound<'_, crate::Engine>, id: u64) -> Option<(&'static str, bool)> {
    let engine = &engine.get().inner;
    py.detach(|| engine.asks.password(id))
}

#[pyfunction]
fn ssh_ask_end(py: Python<'_>, engine: &Bound<'_, crate::Engine>, id: u64) -> bool {
    let engine = &engine.get().inner;
    py.detach(|| engine.asks.end(id))
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ssh_shell_args, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_exec_args, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_begin, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_question, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_answer, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_hang_up, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_password, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_ask_end, m)?)?;
    Ok(())
}

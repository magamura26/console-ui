//! The binding of the `ssh` process (`connav_core::sshproc`): the arguments
//! of a site entry. The process itself is started by `sftp_open`
//! (`sftp.rs`), and what it says is part of `sftp_state` and of the errors
//! of `sftp_open`. The rules of the boundary are at the top of `lib.rs`.
//!
//! ```text
//! sftp_args(host, user=None, port=None, identity=None, ask=False,
//!           kind="sftp", *, compression=False, keep_alive=0, agent=True)
//!         -> [str, ...]
//!     the arguments of ssh for a site entry:
//!     -o BatchMode=yes [settings] [-l user] [-p port] [-i identity] -s host sftp
//!     compression: `-o Compression=yes`. keep_alive: seconds, 1 to
//!     SSH_MAX_KEEP_ALIVE, `-o ServerAliveInterval=<n>`; 0 is off. agent
//!     False: `-o IdentityAgent=none`. With the defaults none of the three is
//!     given. A setting that is none is `invalid-argument`.
//!     kind: "scp" is for a session over a shell of the host, and they end
//!     with `host sh` in the place of `-s host sftp`.
//!     ask: the session may be asked something through ConNAV's helper
//!     (`sftp_open` with `helper`); in the place of `-o BatchMode=yes` they
//!     begin with `-o NumberOfPasswordPrompts=1`.
//!     Starts nothing and looks nothing up. A field that is not what a site
//!     entry may hold is `invalid-argument`, with the rule as the detail
//!     (`connav_core::sshproc`, module text): a host or user that begins
//!     with `-` or holds anything but letters, digits and a few signs, a
//!     port outside 1..65535, an identity file that is no full path of this
//!     machine or holds a control character, `%` or `$`.
//! sftp_items(host, user=None, port=None, identity=None) -> (None | str, None | str)
//!     the names the secret store has for the password of the account of an
//!     entry and for the passphrase of its key file (`secrets_has`,
//!     `secrets_drop`). None: the entry names no user, or no key file, or
//!     one that can be no name of an item.
//! ssh_build(engine, program) -> None | "msys" | "cygwin" | "other" | "unknown"
//!     does the ssh at this full path get its arguments as they are
//!     (`connav_core::sshbuild`, module text)? None: yes, which is so for
//!     every program elsewhere than on Windows. "msys", "cygwin": no, its
//!     file imports the library of one of them. "other": an OpenSSH that is
//!     not Microsoft's port, such as a small program that starts another
//!     ssh. "unknown": it does not say that it is OpenSSH. Asks the program
//!     for its version, as `ssh_version` does, when its file does not tell.
//! ssh_args_kept(args)
//!     `invalid-argument` when one of the arguments may arrive as another one
//!     at a build of "msys" or "cygwin". `sftp_open` does this by itself for
//!     a program whose file says that it is one.
//! system_folder() -> None | str
//!     Windows: the system folder, as the system has it and not a variable of
//!     the environment. Elsewhere None.
//! ```

use std::ffi::OsString;

use pyo3::prelude::*;
use pyo3::types::PyBool;

use connav_core::sshbuild;
use connav_core::sshproc::{ssh_args, ssh_sh_args, Site, MAX_KEEP_ALIVE};
use connav_core::location::{SCP, SFTP};

use crate::{invalid, names_in, number, raise, text_in, text_out};

/// The kind of a site: the scheme of its locations.
pub(crate) fn kind_in(kind: &str) -> PyResult<&'static str> {
    [SFTP, SCP].iter().find(|known| **known == kind).copied().ok_or_else(|| invalid("kind: \"sftp\" or \"scp\""))
}

/// The settings of a site entry, as arguments of a call; None: the default.
pub(crate) type Setting<'py> = Option<Bound<'py, PyAny>>;

/// `site` with its settings.
pub(crate) fn with_settings(site: Site, compression: Setting<'_>, keep_alive: Setting<'_>, agent: Setting<'_>) -> PyResult<Site> {
    // (what comes from a state file can be anything, and the error names the field)
    let yes = |given: Setting<'_>, default: bool, what: &str| match given {
        None => Ok(default),
        Some(given) => given.cast::<PyBool>().map(|b| b.is_true()).map_err(|_| invalid(format!("{what}: true or false"))),
    };
    let seconds = |given: Bound<'_, PyAny>| number::<u32>(&given).map_err(|_| invalid(format!("keep-alive: 0 (off) to {MAX_KEEP_ALIVE} seconds")));
    Ok(Site {
        compression: yes(compression, false, "compression")?,
        keep_alive: keep_alive.map_or(Ok(0), seconds)?,
        no_agent: !yes(agent, true, "agent")?,
        ..site
    })
}

pub(crate) fn site_in(host: OsString, user: Option<OsString>, port: Option<Bound<'_, PyAny>>, identity: Option<OsString>) -> PyResult<Site> {
    let port = port.as_ref().map(number::<u32>).transpose()?;
    Ok(Site { host: text_in(host), user: user.map(text_in), port, identity: identity.map(text_in), ..Site::default() })
}

#[pyfunction]
#[pyo3(signature = (host, user=None, port=None, identity=None, ask=false, kind="sftp", *, compression=None, keep_alive=None, agent=None))]
#[allow(clippy::too_many_arguments)]
fn sftp_args<'py>(
    py: Python<'py>,
    host: OsString,
    user: Option<OsString>,
    port: Option<Bound<'py, PyAny>>,
    identity: Option<OsString>,
    ask: bool,
    kind: &str,
    compression: Setting<'py>,
    keep_alive: Setting<'py>,
    agent: Setting<'py>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let site = with_settings(site_in(host, user, port, identity)?, compression, keep_alive, agent)?;
    let args = if kind_in(kind)? == SCP { ssh_sh_args(&site, ask) } else { ssh_args(&site, ask) }.map_err(raise)?;
    args.iter().map(|arg| text_out(py, arg)).collect()
}

#[pyfunction]
#[pyo3(signature = (host, user=None, port=None, identity=None))]
fn sftp_items(host: OsString, user: Option<OsString>, port: Option<Bound<'_, PyAny>>, identity: Option<OsString>) -> PyResult<(Option<String>, Option<String>)> {
    let site = site_in(host, user, port, identity)?;
    // (what the entry may hold is the rule of the arguments)
    ssh_args(&site, true).map_err(raise)?;
    Ok(connav_core::askpass::items(&site))
}

#[pyfunction]
fn ssh_build(py: Python<'_>, engine: &Bound<'_, crate::Engine>, program: OsString) -> Option<&'static str> {
    let program = text_in(program);
    let engine = &engine.get().inner;
    py.detach(|| {
        // (one that says nothing says nothing of OpenSSH)
        sshbuild::build(&program, || engine.sftp.ssh_version(&program).map(|version| version.text).unwrap_or_default())
    })
}

#[pyfunction]
fn ssh_args_kept(args: Bound<'_, PyAny>) -> PyResult<()> {
    let args: Vec<_> = names_in(&args)?.into_iter().map(text_in).collect();
    sshbuild::check_kept(&args).map_err(raise)
}

#[pyfunction]
fn system_folder(py: Python<'_>) -> PyResult<Option<Bound<'_, PyAny>>> {
    #[cfg(windows)]
    {
        let path = connav_core::sys::windows::system_folder().map_err(|e| raise(connav_core::Error::from_io_bare(&e)))?;
        Ok(Some(text_out(py, &path)?))
    }
    #[cfg(not(windows))]
    {
        let _ = py;
        Ok(None)
    }
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SSH_MAX_KEEP_ALIVE", MAX_KEEP_ALIVE)?;
    m.add_function(wrap_pyfunction!(sftp_args, m)?)?;
    m.add_function(wrap_pyfunction!(sftp_items, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_build, m)?)?;
    m.add_function(wrap_pyfunction!(ssh_args_kept, m)?)?;
    m.add_function(wrap_pyfunction!(system_folder, m)?)?;
    Ok(())
}

//! What a dialog for the attributes of an entry asks besides `Engine.stat`.
//! The change itself is the job `attrs` (`ops.rs`).
//!
//! ```text
//! accounts(kind, *, limit=20000, timeout=5.0, ask=False)
//!     -> (rows, complete, elsewhere)
//!     kind is "user" or "group"; rows is a list of (id, name), sorted by
//!     name. Without ask they are those of /etc/passwd or /etc/group, and
//!     nobody else is asked; with it those the system's own lookup gives,
//!     which can go to a server. complete False: the limit or the time was
//!     over, or the reading failed on the way; the rows until then are there.
//!     elsewhere: the system's configuration names more than the files, so
//!     there can be accounts that only ask=True finds. "unsupported" on
//!     Windows.
//! account_name(kind, id, *, ask=False, timeout=5.0) -> str or None
//!     Unix: id is a number. Windows: id is the text of a security identifier
//!     ("S-1-5-18"), kind is not looked at, and the name is "DOMAIN\name"
//!     where it has a domain. None: it has no name. Without ask an account
//!     that this machine does not name by itself is the error "needs-network"
//!     (Unix: one that is not in the files), and nobody was asked.
//!     "timed-out" when there is no answer in time.
//! account_id(kind, name, *, ask=False, timeout=5.0) -> int or None
//!     None: there is none. The errors are as for account_name.
//!     "unsupported" on Windows.
//! own_accounts() -> (uid, may_give, groups)
//!     the effective user, whether that is the user 0, and the numbers of
//!     the groups the process is in, the effective one among them, sorted.
//!     "unsupported" on Windows.
//! INODE_FLAGS     ((bit, letter, name), ...), in the order of the bits;
//!     letter is that of chattr, "" where it has none.
//! inode_flags(engine, location, *, follow=False, away=None)
//!     -> (flags, known, changeable, mine, sure) or None
//!     flags: those that are set; known: those of this file system;
//!     changeable: those a user can change at all; mine: those this process
//!     may change on this entry; sure: False when known and changeable are a
//!     guess, because the engine has no table for the file system. None: the
//!     entry has no flags (a link, a device, a file system without them,
//!     another system than Linux).
//! owner(engine, location, *, follow=False, away=None) -> str or None
//!     the security identifier of the owner, read from the entry, without a
//!     lookup of a name. None where the owner is a number (`Engine.stat`).
//! FILE_KINDS      every value of `kind` of the next call
//! file_info(engine, location, *, follow=False, away=None, timeout=5.0)
//!     -> (kind, detail)
//!     what kind of file it is, from its facts and its first 4096 bytes;
//!     detail is one line that the maker of the file wrote.
//! ```
//!
//! Every call but the constants can wait and releases the interpreter lock.
//! `away` is as for `Engine.stat`; so is the error `network-link`.

use std::ffi::OsString;
use std::time::Duration;

use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::IntoPyObjectExt;

use connav_core::accounts::{self, Kind};
use connav_core::inode;
use connav_core::provider::Control;
use connav_core::sniff;

use crate::{away_in, invalid, jobs, location_in, number, raise, text_out, Engine};

fn kind_in(kind: &str) -> PyResult<Kind> {
    Kind::parse(kind).ok_or_else(|| invalid("a kind of account is \"user\" or \"group\""))
}

fn time_in(seconds: f64) -> PyResult<Duration> {
    if seconds.is_finite() && (0.0..1.0e9).contains(&seconds) {
        return Ok(Duration::from_secs_f64(seconds));
    }
    Err(invalid("timeout must be a number of seconds"))
}

#[pyfunction]
#[pyo3(name = "accounts", signature = (kind, *, limit=20000, timeout=5.0, ask=false))]
fn all_accounts<'py>(
    py: Python<'py>,
    kind: &str,
    #[pyo3(from_py_with = number)] limit: usize,
    #[pyo3(from_py_with = number)] timeout: f64,
    ask: bool,
) -> PyResult<(Vec<(u32, Bound<'py, PyAny>)>, bool, bool)> {
    let (kind, timeout) = (kind_in(kind)?, time_in(timeout)?);
    let all = py.detach(|| accounts::list(kind, limit, timeout, ask)).map_err(raise)?;
    let rows = all.rows.iter().map(|(id, name)| Ok((*id, text_out(py, name)?))).collect::<PyResult<_>>()?;
    Ok((rows, all.complete, all.elsewhere))
}

#[pyfunction]
#[pyo3(signature = (kind, id, *, ask=false, timeout=5.0))]
fn account_name<'py>(
    py: Python<'py>,
    kind: &str,
    id: Bound<'py, PyAny>,
    ask: bool,
    #[pyo3(from_py_with = number)] timeout: f64,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let (kind, timeout) = (kind_in(kind)?, time_in(timeout)?);
    #[cfg(windows)]
    let found = {
        let _ = kind;
        let id = jobs::text_arg(&id)?;
        py.detach(|| accounts::windows_name(&id, ask, timeout))
    };
    #[cfg(not(windows))]
    let found = {
        let id: u32 = number(&id)?;
        py.detach(|| accounts::name(kind, id, ask, timeout))
    };
    found.map_err(raise)?.map(|name| text_out(py, &name)).transpose()
}

#[pyfunction]
#[pyo3(signature = (kind, name, *, ask=false, timeout=5.0))]
fn account_id(
    py: Python<'_>,
    kind: &str,
    name: Bound<'_, PyAny>,
    ask: bool,
    #[pyo3(from_py_with = number)] timeout: f64,
) -> PyResult<Option<u32>> {
    let (kind, name, timeout) = (kind_in(kind)?, jobs::text_arg(&name)?, time_in(timeout)?);
    py.detach(|| accounts::id(kind, &name, ask, timeout)).map_err(raise)
}

#[pyfunction]
fn own_accounts(py: Python<'_>) -> PyResult<(u32, bool, Vec<u32>)> {
    let own = py.detach(accounts::own).map_err(raise)?;
    Ok((own.uid, own.may_give, own.groups))
}

#[pyfunction]
#[pyo3(signature = (engine, location, *, follow=false, away=None))]
fn inode_flags(
    py: Python<'_>,
    engine: &Engine,
    location: OsString,
    follow: bool,
    away: Option<Bound<'_, PyAny>>,
) -> PyResult<Option<(u32, u32, u32, u32, bool)>> {
    let (location, away) = (location_in(location)?, away_in(away)?);
    let found = py.detach(|| engine.inner.inode_flags(&location, follow, &away)).map_err(raise)?;
    Ok(found.map(|f| (f.flags, f.known, f.changeable, f.mine, f.sure)))
}

#[pyfunction]
#[pyo3(signature = (engine, location, *, follow=false, away=None))]
fn owner<'py>(
    py: Python<'py>,
    engine: &Engine,
    location: OsString,
    follow: bool,
    away: Option<Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let (location, away) = (location_in(location)?, away_in(away)?);
    let sid = py.detach(|| engine.inner.owner(&location, follow, &away)).map_err(raise)?;
    sid.map(|sid| text_out(py, &sid)).transpose()
}

#[pyfunction]
#[pyo3(signature = (engine, location, *, follow=false, away=None, timeout=5.0))]
fn file_info<'py>(
    py: Python<'py>,
    engine: &Engine,
    location: OsString,
    follow: bool,
    away: Option<Bound<'py, PyAny>>,
    #[pyo3(from_py_with = number)] timeout: f64,
) -> PyResult<(&'static str, String)> {
    let (location, away, ctl) = (location_in(location)?, away_in(away)?, Control::with_timeout(time_in(timeout)?));
    let info = py.detach(|| engine.inner.info(&location, follow, &away, &ctl)).map_err(raise)?;
    Ok((info.kind, info.detail))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    let rows = inode::FLAGS.iter().map(|flag| flag.into_bound_py_any(py)).collect::<PyResult<Vec<_>>>()?;
    m.add("INODE_FLAGS", PyTuple::new(py, rows)?)?;
    m.add("FILE_KINDS", PyTuple::new(py, sniff::KINDS)?)?;
    m.add_function(wrap_pyfunction!(all_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(account_name, m)?)?;
    m.add_function(wrap_pyfunction!(account_id, m)?)?;
    m.add_function(wrap_pyfunction!(own_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(inode_flags, m)?)?;
    m.add_function(wrap_pyfunction!(owner, m)?)?;
    m.add_function(wrap_pyfunction!(file_info, m)?)?;
    Ok(())
}

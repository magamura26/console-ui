//! The binding of the archive provider (`connav_core::archive`): what
//! Python needs beside the calls that take any location. A listing, a
//! reader and a job reach into an archive through its location
//! (`zip:<file>!/<member>`, `tar:<file>!/<member>`), as they reach a folder.
//!
//! ```text
//! archive_kind(name) -> str or None
//!     the format a file name stands for, by the name only: "zip",
//!     "tar.gz", "tar.bz2", "tar.xz", "tar". Looks at no file.
//! loc_archive(location, format) -> location
//!     the root inside the archive file at `location`. `loc_join`,
//!     `loc_parent`, `loc_name` go on from there; the parent of the root
//!     is the folder the file is in.
//! loc_archive_parts(location) -> (file, member) or None
//!     the location of the archive file and the path in it ("" at the
//!     root, "/" between the names); None for a place in no archive.
//! archive_probe(engine, location, timeout=None, *, away=None) -> str or None
//!     what the file is by its content. Waits for the file. `away`, for
//!     both: as for `Engine.stat`.
//! archive_info(engine, location, timeout=None, *, away=None)
//!         -> (format, files, folders, bytes, packed, changeable,
//!             left_out, [(name, code), ...]) or None
//!     for a place in an archive: what is below it, the bytes unpacked and
//!     in the archive, whether members can be added and removed, how many
//!     members of the whole archive are not shown, and the first of them.
//!     `name` is the text the archive has: never a path. None for a place
//!     in no archive. Waits for the file. `packed` is never more than the
//!     file is long; bytes that hard links share are in it once.
//!     `timeout`, for both: seconds after which the call ends with the
//!     error `timed-out`; None is no limit. It ends the unpacking and the
//!     reading of heads, whatever is in the file, and not one read of the
//!     system that blocks (a server that does not answer).
//! archive_formats() -> [(name, scheme, [end, ...], reads, makes, changes), ...]
//! archive_limits() -> [(name, value), ...]
//!     the constants of `connav_core::archive`: `text` is the bytes of all
//!     names and other texts of one archive, `nested` the bytes of archives
//!     in archives over all levels, `dictionary` the one of an xz file.
//! ```
//!
//! The two calls that wait release the interpreter lock.

use std::ffi::OsString;

use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::IntoPyObjectExt;

use connav_core::archive as core;
use connav_core::error::{Code, Error};
use connav_core::provider::Control;

use crate::{away_in, location_in, raise, text_in, text_out};

/// The control of a call that ends after `timeout` seconds.
pub(crate) fn control(timeout: Option<f64>) -> PyResult<Control> {
    let Some(seconds) = timeout else { return Ok(Control::new()) };
    let limit = std::time::Duration::try_from_secs_f64(seconds)
        .map_err(|_| raise(Error::new(Code::InvalidArgument).with_detail("timeout is seconds, from 0 on")))?;
    Ok(Control::with_timeout(limit))
}

type FormatRow = (&'static str, &'static str, Vec<&'static str>, bool, bool, bool);

#[pyfunction]
fn archive_kind(name: OsString) -> Option<&'static str> {
    core::by_name(&text_in(name)).map(|f| f.name)
}

#[pyfunction]
fn loc_archive<'py>(py: Python<'py>, location: OsString, format: &str) -> PyResult<Bound<'py, PyAny>> {
    let file = location_in(location)?;
    let format = core::by_format(format)
        .ok_or_else(|| raise(Error::new(Code::InvalidArgument).with_detail("no format of that name")))?;
    text_out(py, &core::enter(&file, format).to_text())
}

#[pyfunction]
fn loc_archive_parts<'py>(py: Python<'py>, location: OsString) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match location_in(location)?.nested_parts() {
        Some((file, member)) => Ok(Some(PyTuple::new(py, [text_out(py, &file.to_text())?, text_out(py, &member)?])?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(signature = (engine, location, timeout=None, *, away=None))]
fn archive_probe(
    py: Python<'_>,
    engine: &Bound<'_, crate::Engine>,
    location: OsString,
    timeout: Option<f64>,
    away: Option<Bound<'_, PyAny>>,
) -> PyResult<Option<&'static str>> {
    let file = location_in(location)?;
    let away = away_in(away)?;
    let ctl = control(timeout)?;
    let shared = engine.get().inner.shared();
    let found = py.detach(|| core::probe(shared, &file, &away, &ctl)).map_err(raise)?;
    Ok(found.map(|f| f.name))
}

#[pyfunction]
#[pyo3(signature = (engine, location, timeout=None, *, away=None))]
fn archive_info<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    location: OsString,
    timeout: Option<f64>,
    away: Option<Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let at = location_in(location)?;
    let away = away_in(away)?;
    let ctl = control(timeout)?;
    let shared = engine.get().inner.shared();
    let found = py.detach(|| {
        let (provider, path) = shared.resolve(&at)?;
        provider.archive_checked(&[path], false, &away, &ctl)
    });
    let Some(f) = found.map_err(raise)? else { return Ok(None) };
    let mut left_out = Vec::with_capacity(f.left_out.len());
    for (name, code) in &f.left_out {
        left_out.push(PyTuple::new(py, [text_out(py, name)?, code.into_bound_py_any(py)?])?);
    }
    let row = [
        f.format.into_bound_py_any(py)?,
        f.files.into_bound_py_any(py)?,
        f.folders.into_bound_py_any(py)?,
        f.bytes.into_bound_py_any(py)?,
        f.packed.into_bound_py_any(py)?,
        f.changeable.into_bound_py_any(py)?,
        f.left_out_count.into_bound_py_any(py)?,
        left_out.into_bound_py_any(py)?,
    ];
    Ok(Some(PyTuple::new(py, row)?))
}

#[pyfunction]
fn archive_formats() -> Vec<FormatRow> {
    core::FORMATS.iter().map(|f| (f.name, f.scheme, f.ends.to_vec(), f.reads, f.makes, f.changes)).collect()
}

#[pyfunction]
fn archive_limits() -> Vec<(&'static str, u64)> {
    vec![
        ("members", core::MAX_MEMBERS),
        ("nodes", core::MAX_NODES as u64),
        ("directory", core::MAX_DIRECTORY),
        ("name", core::MAX_NAME as u64),
        ("depth", core::MAX_DEPTH.into()),
        ("meta", core::MAX_META),
        ("link", core::MAX_LINK),
        ("owner", core::MAX_OWNER as u64),
        ("text", core::MAX_TEXT),
        ("dictionary", core::MAX_DICTIONARY),
        ("links", core::MAX_LINKS.into()),
        ("nested", core::MAX_NESTED),
        ("levels", core::MAX_LEVELS as u64),
        ("unpacked", core::MAX_UNPACKED),
        ("ratio", core::RATIO),
        ("ratio_from", core::RATIO_FROM),
    ]
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(archive_kind, m)?)?;
    m.add_function(wrap_pyfunction!(loc_archive, m)?)?;
    m.add_function(wrap_pyfunction!(loc_archive_parts, m)?)?;
    m.add_function(wrap_pyfunction!(archive_probe, m)?)?;
    m.add_function(wrap_pyfunction!(archive_info, m)?)?;
    m.add_function(wrap_pyfunction!(archive_formats, m)?)?;
    m.add_function(wrap_pyfunction!(archive_limits, m)?)
}

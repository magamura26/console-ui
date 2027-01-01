//! The binding of the search (`connav_core::find`). A search is a job:
//! `engine.submit("find", sources, None, options)` starts it,
//! `job_results(engine, id, start, limit)` reads what it has found so far,
//! by window and while it runs. The options, the row of a result and the log
//! lines are in the text of `connav_core::find`. What Python needs beside
//! that:
//!
//! ```text
//! find_check(options) -> None
//!     raises the error `submit` would raise for these options of a search:
//!     `invalid-mask`; `invalid-pattern` with the detail "position N:
//!     words" (N counts the characters of `contains` from 0) or only the
//!     words when it is about the whole; `pattern-too-large`, with a number
//!     that would do where one count is the reason (the two forms are in
//!     the text of `connav_core::pattern`);
//!     `invalid-argument` for an option that is none. Asks no file system
//!     and releases the interpreter lock. The answer comes at once for a
//!     usual pattern; one with large counts can take a second or two,
//!     because the number is tried out. A form that asks at every key asks
//!     on a thread of its own.
//! find_encodings() -> [str]     the values of the option `encoding`
//! ```

use pyo3::prelude::*;

use connav_core::find::{self as core, scan::Encoding};

use crate::{jobs, raise};

#[pyfunction]
fn find_check(py: Python<'_>, options: Bound<'_, PyAny>) -> PyResult<()> {
    let options = jobs::options_arg(Some(options))?;
    py.detach(|| core::check(&options.find)).map_err(raise)
}

#[pyfunction]
fn find_encodings() -> Vec<&'static str> {
    Encoding::ALL.iter().map(|e| e.as_str()).collect()
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(find_check, m)?)?;
    m.add_function(wrap_pyfunction!(find_encodings, m)?)?;
    Ok(())
}

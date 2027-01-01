//! The binding of the file operations (`connav_core::ops`). Phase 11 of
//! the plan adds here what Python needs of them outside a job, if
//! anything: the operations themselves run as jobs (`jobs.rs`). The
//! rules of the boundary are at the top of `lib.rs`.

use pyo3::prelude::*;

/// Adds this file's functions and classes to the module.
pub(crate) fn register(_m: &Bound<'_, PyModule>) -> PyResult<()> {
    Ok(())
}

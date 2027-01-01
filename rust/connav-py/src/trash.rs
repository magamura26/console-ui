//! The binding of the trash (`connav_core::trash`). Phase 11 of the
//! plan adds here what Python asks about it (can this location delete
//! to a trash?); deleting itself runs as a job (`jobs.rs`). The rules
//! of the boundary are at the top of `lib.rs`.

use pyo3::prelude::*;

/// Adds this file's functions and classes to the module.
pub(crate) fn register(_m: &Bound<'_, PyModule>) -> PyResult<()> {
    Ok(())
}

//! The binding of multi-rename (`connav_core::rename`).
//!
//! ```text
//! rename_plan(names, folder, existing, rules, *, case_blind=None,
//!             budget=None, stop=None) -> [(old, new, status, why), ...]
//!     the new name for each of `names`. folder: the name of the folder
//!     they are in ([P]). existing: the names in that folder; those that are
//!     in `names` may be among them. rules: a dict with any of name, ext,
//!     search, replace, case, ext_case (str), regex, ignore_case (bool),
//!     start, step, width (int); the text of `connav_core::rename` has the
//!     pattern language. case_blind: names that differ by case are one name
//!     there (None: as this system usually has it).
//!     status: "ok", "same" (the name stays), "dup" (another new name is
//!     the same), "exists" (an entry that is not in `names` has it),
//!     "invalid"; why: None, or for "invalid" "invalid-name",
//!     "name-too-long" or "not-text" (the pattern took a character apart;
//!     `new` is the old name then). Raises `invalid-pattern` (detail as for
//!     `find_check`), `pattern-too-large`, `invalid-replacement` (detail
//!     "position N: words"), `invalid-argument`. Asks no file system;
//!     releases the interpreter lock.
//!     budget: the seconds a plan with a pattern may take, 10 when it is
//!     None. After them it ends with `pattern-too-large`, at the latest when
//!     the match it is at is done. stop: a `Stop`; the plan ends with
//!     `cancelled` when another thread has called its `cancel()`.
//! Stop()
//!     .cancel()   ends what it was given to, now and later; from any thread.
//!     .cancelled  was that called?
//! rename_place(engine, location, timeout=None, *, away=None)
//!         -> ([name, ...], case_blind)
//!     what `rename_plan` wants to know of a folder. Waits for the file
//!     system, without the interpreter lock; `timeout`: seconds after which
//!     it ends with `timed-out`. `away`: as for `Engine.stat`.
//! ```
//!
//! The names are then given to the job:
//! `engine.submit("rename", sources, None, {"new_names": [...]})`.

use std::ffi::OsString;

use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::IntoPyObjectExt;

use connav_core::error::{Code, Error};
use connav_core::provider::{Caps, Control};
use connav_core::rename::{self as core, Limits, Place, Rules};
use connav_core::text::Text;

use crate::{archive, away_in, jobs, list_out, location_in, names_in, raise, text_in, text_out};

/// Ends a call from another thread (the text above).
#[pyclass(frozen, module = "connav._core")]
pub struct Stop {
    ctl: Control,
}

#[pymethods]
impl Stop {
    #[new]
    fn new() -> Stop {
        Stop { ctl: Control::new() }
    }

    fn cancel(&self) {
        self.ctl.cancel();
    }

    #[getter]
    fn cancelled(&self) -> bool {
        self.ctl.is_cancelled()
    }
}

#[pyfunction]
#[pyo3(signature = (names, folder, existing, rules, *, case_blind=None, budget=None, stop=None))]
#[allow(clippy::too_many_arguments)]
fn rename_plan<'py>(
    py: Python<'py>,
    names: Bound<'py, PyAny>,
    folder: OsString,
    existing: Bound<'py, PyAny>,
    rules: Bound<'py, PyAny>,
    case_blind: Option<bool>,
    budget: Option<f64>,
    stop: Option<Bound<'py, Stop>>,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let mut limits = Limits::default();
    if let Some(seconds) = budget {
        let bad = |_| raise(Error::new(Code::InvalidArgument).with_detail("budget is seconds, from 0 on"));
        limits.budget = std::time::Duration::try_from_secs_f64(seconds).map_err(bad)?;
    }
    if let Some(stop) = stop {
        limits.stop = stop.get().ctl.clone();
    }
    let rules = Rules::parse(&jobs::pairs_arg(Some(rules))?).map_err(raise)?;
    let (names, existing) = (names_in(&names)?, names_in(&existing)?);
    let mut place = Place::default();
    place.case_blind = case_blind.unwrap_or(place.case_blind);
    let rows = py
        .detach(|| {
            let texts = |names: Vec<OsString>| names.into_iter().map(text_in).collect::<Vec<Text>>();
            core::plan(&texts(names), &text_in(folder), &texts(existing), place, &rules, &limits)
        })
        .map_err(raise)?;
    let out = list_out(py, &rows, |r| {
        PyTuple::new(
            py,
            [text_out(py, &r.old)?, text_out(py, &r.new)?, r.status.as_str().into_bound_py_any(py)?, r.why.into_bound_py_any(py)?],
        )
    });
    py.detach(|| drop(rows));
    out
}

#[pyfunction]
#[pyo3(signature = (engine, location, timeout=None, *, away=None))]
fn rename_place<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    location: OsString,
    timeout: Option<f64>,
    away: Option<Bound<'py, PyAny>>,
) -> PyResult<(Vec<Bound<'py, PyAny>>, bool)> {
    let location = location_in(location)?;
    let away = away_in(away)?;
    let ctl = archive::control(timeout)?;
    let engine = &engine.get().inner;
    let (names, caps) = py.detach(|| engine.names(&location, &away, &ctl)).map_err(raise)?;
    let names = list_out(py, &names, |n| text_out(py, n))?;
    Ok((names, caps.has(Caps::CASE_BLIND)))
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Stop>()?;
    m.add_function(wrap_pyfunction!(rename_plan, m)?)?;
    m.add_function(wrap_pyfunction!(rename_place, m)?)?;
    Ok(())
}

//! The binding of the temp panels (`connav_core::temp`, `engine.temp`).
//! `panel` is 0 to 9; the location of a panel is `tmp:<panel>`, that of a
//! row `tmp:<panel>/<name of the row>`. Every call that takes a location
//! takes these.
//!
//! ```text
//! temp_add(engine, panel, locations, *, confirmed=False, away=None)
//!         -> (added, known, refused, waiting)
//!     adds rows. known: were there already. refused: cannot be a row (a
//!     drive, a text that is no location, more than 100,000 rows).
//!     confirmed: the user picked them just now, so also one that is on
//!     another machine itself may be looked up, and `away` has the links on
//!     the way to them that he said yes to (pairs, as for `Engine.stat`;
//!     only with confirmed). The text of a row of a temp panel adds what it
//!     stands for, and within the same panel what the user said yes to for
//!     that row; in another panel it is confirmed when this call and the row
//!     are. A row nobody said yes to is never confirmed by this call, in no
//!     panel, and neither is what is below it: only temp_confirm does that.
//!     waiting: the names of the rows of `panel` (added or known) that were
//!     to be confirmed and are not for this reason; [] without confirmed.
//!     Which of them need a yes at all (those that lead away) says their flag
//!     HELD in a listing, or the error "network-link" of a call for one.
//! temp_set(engine, panel, locations) -> (added, known, refused, waiting)
//!     waiting is []. These rows and no others, none of them confirmed: for a list that
//!     was kept in a file.
//! temp_remove(engine, panel, names) -> int     rows that went; no file does
//! temp_rows(engine, panel) -> [(name, location, confirmed), ...]
//!     in the order they came; `location` is the real one.
//! temp_real(engine, location) -> (location, confirmed)
//!     what a row, or something below a row that is a folder, stands for.
//! temp_confirm(engine, panel, names, *, away=None) -> int
//!     the user said yes to these rows. Each stores two things, in the place
//!     of what it had: that its own location may be asked although it is on
//!     another machine, and the pairs `away` for the links on the way to it.
//!     A row is held again when a link on its way has another text than its
//!     pair, or has none. What to ask the user: `Engine.stat` of the row
//!     raises `network-link`; `link` is None when `path` is the row's own
//!     location (confirm without a pair), else `(path, link)` is the pair.
//!     Every other call takes `away` as well, for that call only and besides
//!     what the row stores.
//! temp_refresh(engine, panel, timeout=None, *, restart=False)
//!         -> (left, dropped, held, absent, rest)
//!     looks at the rows and drops those whose entry is gone. The panel
//!     keeps how far it came: after `timeout` seconds the call returns, and
//!     the next one goes on there. `rest` is the number of rows that are
//!     still to be looked at; 0: the round is done, and the next call begins
//!     a new one. The other numbers are those of the round until now, not of
//!     the call. held: rows that are away, or that could not be looked at,
//!     and wait for `temp_confirm`; absent: rows whose whole drive is not
//!     there, or that did not answer in two seconds, kept. A row that came
//!     since the round began is looked at in it. `restart` begins a new
//!     round now. The end of the time is no error (it was `timed-out`).
//! ```
//!
//! The rows follow what a job does with them: a renamed entry has its row
//! under the new name, a deleted or moved one has none any more. An entry
//! that was left out or failed keeps its row.
//!
//! Only `temp_refresh` waits for a file system. Every call that takes or
//! gives a list works without the interpreter lock.

use std::ffi::OsString;

use pyo3::prelude::*;

use connav_core::location::Location;
use connav_core::temp::Added;
use connav_core::text::Text;

use crate::{archive, away_in, number, invalid, list_out, location_in, names_in, raise, text_in, text_out};

/// The locations among `texts`, and how many of them are none.
fn places_in(texts: Vec<OsString>) -> (Vec<Location>, usize) {
    let all = texts.len();
    let places: Vec<Location> = texts.into_iter().filter_map(|t| Location::parse(&text_in(t)).ok()).collect();
    let none = all - places.len();
    (places, none)
}

type AddedOut<'py> = (usize, usize, usize, Vec<Bound<'py, PyAny>>);

fn added_out<'py>(py: Python<'py>, did: &Added, none: usize) -> PyResult<AddedOut<'py>> {
    let waiting = did.waiting.iter().map(|name| text_out(py, name)).collect::<PyResult<_>>()?;
    Ok((did.added, did.known, did.refused + none, waiting))
}

fn texts(names: Vec<OsString>) -> Vec<Text> {
    names.into_iter().map(text_in).collect()
}

#[pyfunction]
#[pyo3(signature = (engine, panel, locations, *, confirmed=false, away=None))]
fn temp_add<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] panel: usize,
    locations: Bound<'py, PyAny>,
    confirmed: bool,
    away: Option<Bound<'py, PyAny>>,
) -> PyResult<AddedOut<'py>> {
    let away = away_in(away)?;
    if !confirmed && !away.is_empty() {
        return Err(invalid("away is for confirmed rows"));
    }
    let locations = names_in(&locations)?;
    let engine = &engine.get().inner;
    let (did, none) = py
        .detach(|| {
            let (places, none) = places_in(locations);
            engine.temp.add(panel, &places, confirmed.then_some(&away)).map(|did| (did, none))
        })
        .map_err(raise)?;
    added_out(py, &did, none)
}

#[pyfunction]
fn temp_set<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] panel: usize, locations: Bound<'py, PyAny>) -> PyResult<AddedOut<'py>> {
    let locations = names_in(&locations)?;
    let engine = &engine.get().inner;
    let (did, none) = py
        .detach(|| {
            let (places, none) = places_in(locations);
            engine.temp.set(panel, &places).map(|did| (did, none))
        })
        .map_err(raise)?;
    added_out(py, &did, none)
}

#[pyfunction]
fn temp_remove(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] panel: usize, names: Bound<'_, PyAny>) -> PyResult<usize> {
    let names = names_in(&names)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.temp.remove(panel, &texts(names))).map_err(raise)
}

#[pyfunction]
#[allow(clippy::type_complexity)]
fn temp_rows<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] panel: usize) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyAny>, bool)>> {
    let engine = &engine.get().inner;
    let rows: Vec<(Text, Text, bool)> = py
        .detach(|| engine.temp.rows(panel).map(|rows| rows.into_iter().map(|r| (r.name, r.location.to_text(), r.confirmed)).collect()))
        .map_err(raise)?;
    let out = list_out(py, &rows, |(name, location, confirmed)| Ok((text_out(py, name)?, text_out(py, location)?, *confirmed)));
    py.detach(|| drop(rows));
    out
}

#[pyfunction]
fn temp_real<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, location: OsString) -> PyResult<(Bound<'py, PyAny>, bool)> {
    let (real, confirmed) = engine.get().inner.temp.real(&location_in(location)?).map_err(raise)?;
    Ok((text_out(py, &real.to_text())?, confirmed))
}

#[pyfunction]
#[pyo3(signature = (engine, panel, names, *, away=None))]
fn temp_confirm(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] panel: usize, names: Bound<'_, PyAny>, away: Option<Bound<'_, PyAny>>) -> PyResult<usize> {
    let away = away_in(away)?;
    let names = names_in(&names)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.temp.confirm(panel, &texts(names), &away)).map_err(raise)
}

#[pyfunction]
#[pyo3(signature = (engine, panel, timeout=None, *, restart=false))]
fn temp_refresh(
    py: Python<'_>,
    engine: &Bound<'_, crate::Engine>,
    #[pyo3(from_py_with = number)] panel: usize,
    timeout: Option<f64>,
    restart: bool,
) -> PyResult<(usize, usize, usize, usize, usize)> {
    let ctl = archive::control(timeout)?;
    let engine = &engine.get().inner;
    let did = py.detach(|| engine.temp.refresh(panel, restart, &ctl)).map_err(raise)?;
    Ok((did.left, did.dropped, did.held, did.absent, did.rest))
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TEMP_PANELS", connav_core::temp::PANELS)?;
    m.add_function(wrap_pyfunction!(temp_add, m)?)?;
    m.add_function(wrap_pyfunction!(temp_set, m)?)?;
    m.add_function(wrap_pyfunction!(temp_remove, m)?)?;
    m.add_function(wrap_pyfunction!(temp_rows, m)?)?;
    m.add_function(wrap_pyfunction!(temp_real, m)?)?;
    m.add_function(wrap_pyfunction!(temp_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(temp_refresh, m)?)?;
    Ok(())
}

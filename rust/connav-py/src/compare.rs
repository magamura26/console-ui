//! The binding of compare and synchronise (`connav_core::compare`, whose
//! module text has the options, the states and the reasons in full).
//!
//! ```text
//! compare_start(engine, left, right, options=None, *, away_left=None,
//!               away_right=None) -> id
//!     starts a job of the kind "compare" over two folders (location texts).
//!     The id is that of the job and that of the result. `options`: a dict or
//!     pairs. `away_left`, `away_right`: the links that lead away and may be
//!     passed, a set for each side (pairs, as for `Engine.stat`).
//! compare_check(options, *, duplicates=False)
//!     raises what compare_start (or duplicates_start) would raise for these
//!     options, and asks no file system.
//! compare_info(engine, id) -> (left, right, done, stale, rows, counts,
//!         excluded, hidden, overlap, shown)
//!     left, right: the real locations of the sides. done: the compare went
//!     through (False while it runs, and after a cancel or a failure). stale:
//!     a job of this engine changed something in a side since. rows: all rows.
//!     counts: 8 numbers, the rows that have a state of their own, in the
//!     order of COMPARE_STATES, without those that were taken out. excluded:
//!     rows that are out. hidden: entries the masks and the filter left out.
//!     overlap: one side is in the other, also with the file of the archive it
//!     is in; no plan can be made. shown: rows of the view as of the last
//!     compare_poll.
//! compare_view(engine, id, *, states=None, sort="name", reverse=False,
//!              flat=False, excluded=False)
//!     how the rows are shown. states: words of COMPARE_STATES, None: all.
//!     sort: "name", "size", "time", "state".
//! compare_poll(engine, id) -> (count, changed)
//!     takes in what came since. The shown rows change in this call alone.
//! compare_rows(engine, id, lo, hi) -> [row, ...]      lo up to, without, hi
//!     row: (id, depth, name, right_name, path, state, why, detail, left,
//!     right, open, excluded). left and right: None, or (flags, size,
//!     mtime_ns, link) with the flags of a listing's row; link: the text of a
//!     link that counts as itself (the option "links" is "copy"), else None.
//!     right_name: None, or the
//!     name on the right when that is spelled in another way. open: None, or
//!     whether the folder is unfolded.
//! compare_index(engine, id, row) -> int or None       where a row is shown
//! compare_fold(engine, id, row, open, *, deep=False)  row None: every folder
//! compare_exclude(engine, id, rows, out=True) -> int  takes rows out, or in
//! compare_pairs(engine, id, rows) -> [(row, left, right, left_facts,
//!         right_facts), ...]
//!     left, right: where the entry is or would be, None where its name can
//!     be none. The facts: None when nothing is there, else the six of the
//!     option `replaces` of a copy. (`facts or ()` is right for both: an empty
//!     `replaces` says that nothing had the name.)
//! compare_places(engine, id, lo, hi, *, left=True, right=True) -> [location]
//!     of the shown rows, what `temp_add` takes; a row both sides have gives
//!     two.
//! compare_marks(engine, id, *, older=False) -> (names, names)
//!     the names of the first level to mark in the left and the right panel.
//! compare_forget(engine, id) -> bool
//!     drops a result, also one of duplicates_start, with its plans.
//! sync_plan(engine, id, rule, rows=None) -> plan      a word of SYNC_RULES
//!     makes a plan, and changes nothing. `rows`: ids of rows; with what is in
//!     them; needed by the rules that begin with "delete". "plan-void" also
//!     while a sync of this result has not ended. This one call may ask a file
//!     system (which file each entry is that would go or be copied, where a
//!     listing does not tell: FAT, some shares).
//! sync_info(engine, plan) -> (plan, compare, rule, steps, folders, copies,
//!         replaces, copy_bytes, deletes, delete_files, delete_bytes, left_out,
//!         good, links, relinks, verify, (left, right))
//!     deletes and delete_files count links, too. links, relinks: links that
//!     are made, and that take the place of a link. verify: the option of the
//!     compare; the run reads the files again. left, right: does the file
//!     system of the side not tell one file from another?
//! sync_rows(engine, plan, lo, hi, *, left_out=False) -> [(what, side, row,
//!         path, left, right, files, bytes, link), ...]
//!     what: "folder", "copy", "replace", "delete", "make-link",
//!     "replace-link", "delete-link", with left_out the reason. link: the text
//!     of the link that is made, or that goes.
//!     side: the one that is changed, 0 left, 1 right; None with left_out.
//!     path: "<folders>/<left name> = <right name>" where the two sides spell
//!     the name in two ways; left and right are the locations, each with the
//!     name of its side.
//! sync_run(engine, plan, options=None) -> id
//!     runs the plan, once, as a job of the kind "sync". `options`: only the
//!     names in SYNC_OPTIONS. The error "plan-void" when the plan was run, is
//!     not kept any more, or its result is older than a change, and while
//!     another sync of the result has not ended.
//! sync_forget(engine, plan) -> bool
//! duplicates_start(engine, places, options=None, *, away=None) -> id
//!     a job of the kind "duplicates" over one or two folders. `away`: a list
//!     with one set of pairs (or None) for each place. An entry that is in both
//!     places is one row.
//! duplicates_info(engine, id) -> (done, groups, rows, spare, files)
//! duplicates_rows(engine, id, lo, hi) -> [(group, file, place, location,
//!         size, mtime_ns, proof), ...]
//! ```
//!
//! An id that is not known is the error "not-found" (a plan: "plan-void").
//! No call but sync_plan waits for a file system, and none for a job: the locks
//! are held for looks and changes in memory only. All of them work without the interpreter lock.

use std::ffi::OsString;
use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::IntoPyObjectExt;

use connav_core::allow::Allowed;
use connav_core::compare::{self, Cell, Compared, Row, Rule, Rules, Sort, State, View};
use connav_core::ops::syncing::OPTIONS;
use connav_core::ops::Options;
use connav_core::provider::Target;
use connav_core::text::Text;

use crate::jobs::pairs_arg;
use crate::{away_in, invalid, link_out, list_in, list_out, location_in, names_in, number, raise, text_out};

type Any<'py> = Bound<'py, PyAny>;

fn result(engine: &Bound<'_, crate::Engine>, id: u64) -> PyResult<Arc<Compared>> {
    engine.get().inner.compared(id).map_err(raise)
}

fn ids_in(given: &Any<'_>) -> PyResult<Vec<u32>> {
    list_in(given, |id| number(&id))
}

/// An index of a window: what is out of range is past the rows.
fn index_in(given: &Any<'_>) -> PyResult<usize> {
    let at: i64 = number(given)?;
    Ok(usize::try_from(at.max(0)).unwrap_or(usize::MAX))
}

#[pyfunction]
#[pyo3(signature = (engine, left, right, options=None, *, away_left=None, away_right=None))]
fn compare_start(
    py: Python<'_>,
    engine: &Bound<'_, crate::Engine>,
    left: OsString,
    right: OsString,
    options: Option<Any<'_>>,
    away_left: Option<Any<'_>>,
    away_right: Option<Any<'_>>,
) -> PyResult<u64> {
    let places = [location_in(left)?, location_in(right)?];
    let away = [away_in(away_left)?, away_in(away_right)?];
    let pairs = pairs_arg(options)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.compare_start(places, away, Rules::parse(&pairs, false)?)).map_err(raise)
}

#[pyfunction]
#[pyo3(signature = (options, *, duplicates=false))]
fn compare_check(py: Python<'_>, options: Any<'_>, duplicates: bool) -> PyResult<()> {
    let pairs = pairs_arg(Some(options))?;
    py.detach(|| Rules::parse(&pairs, duplicates).map(drop)).map_err(raise)
}

#[pyfunction]
fn compare_info<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] id: u64) -> PyResult<Bound<'py, PyTuple>> {
    let result = result(engine, id)?;
    let i = py.detach(|| result.info());
    PyTuple::new(
        py,
        [
            text_out(py, &i.places[0])?,
            text_out(py, &i.places[1])?,
            i.done.into_bound_py_any(py)?,
            i.stale.into_bound_py_any(py)?,
            i.rows.into_bound_py_any(py)?,
            PyTuple::new(py, i.counts)?.into_any(),
            i.excluded.into_bound_py_any(py)?,
            i.hidden.into_bound_py_any(py)?,
            i.overlap.into_bound_py_any(py)?,
            i.shown.into_bound_py_any(py)?,
        ],
    )
}

#[pyfunction]
#[pyo3(signature = (engine, id, *, states=None, sort="name", reverse=false, flat=false, excluded=false))]
#[allow(clippy::too_many_arguments)]
fn compare_view(
    py: Python<'_>,
    engine: &Bound<'_, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    states: Option<Any<'_>>,
    sort: &str,
    reverse: bool,
    flat: bool,
    excluded: bool,
) -> PyResult<()> {
    let states: Option<Vec<State>> = match states {
        None => None,
        Some(words) => Some(list_in(&words, |word| {
            let word: String = word.extract()?;
            State::parse(&word).ok_or_else(|| invalid(format!("no state {word}")))
        })?),
    };
    let sort = Sort::parse(sort).ok_or_else(|| invalid(format!("no order {sort}")))?;
    let view = View { sort, reverse, flat, excluded, ..View::default() }.with_states(states.as_deref());
    let result = result(engine, id)?;
    py.detach(|| result.view(view));
    Ok(())
}

#[pyfunction]
fn compare_poll(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64) -> PyResult<(usize, bool)> {
    let result = result(engine, id)?;
    Ok(py.detach(|| result.poll()))
}

fn cell_out<'py>(py: Python<'py>, cell: Option<&Cell>) -> PyResult<Any<'py>> {
    match cell {
        None => Ok(py.None().into_bound(py)),
        Some(c) => (c.flags, c.size, c.mtime_ns, link_out(py, c.link.as_ref())?).into_bound_py_any(py),
    }
}

fn row_out<'py>(py: Python<'py>, r: &Row) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(
        py,
        [
            r.id.into_bound_py_any(py)?,
            r.depth.into_bound_py_any(py)?,
            text_out(py, &r.name)?,
            link_out(py, r.right_name.as_ref())?,
            text_out(py, &r.path)?,
            r.state.as_str().into_bound_py_any(py)?,
            r.why.into_bound_py_any(py)?,
            r.detail.as_deref().into_bound_py_any(py)?,
            cell_out(py, r.left.as_ref())?,
            cell_out(py, r.right.as_ref())?,
            r.open.into_bound_py_any(py)?,
            r.excluded.into_bound_py_any(py)?,
        ],
    )
}

#[pyfunction]
fn compare_rows<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    #[pyo3(from_py_with = index_in)] lo: usize,
    #[pyo3(from_py_with = index_in)] hi: usize,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let result = result(engine, id)?;
    let rows = py.detach(|| result.rows(lo, hi));
    list_out(py, &rows, |r| row_out(py, r))
}

#[pyfunction]
fn compare_index(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, #[pyo3(from_py_with = number)] row: u32) -> PyResult<Option<usize>> {
    let result = result(engine, id)?;
    Ok(py.detach(|| result.index(row)))
}

#[pyfunction]
#[pyo3(signature = (engine, id, row, open, *, deep=false))]
fn compare_fold(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, row: Option<Any<'_>>, open: bool, deep: bool) -> PyResult<()> {
    let row = row.map(|row| number(&row)).transpose()?;
    let result = result(engine, id)?;
    py.detach(|| result.fold(row, open, deep)).map_err(raise)
}

#[pyfunction]
#[pyo3(signature = (engine, id, rows, out=true))]
fn compare_exclude(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, rows: Any<'_>, out: bool) -> PyResult<usize> {
    let rows = ids_in(&rows)?;
    let result = result(engine, id)?;
    py.detach(|| result.exclude(&rows, out)).map_err(raise)
}

fn facts_out<'py>(py: Python<'py>, facts: Option<&Target>) -> PyResult<Any<'py>> {
    match facts {
        None => Ok(py.None().into_bound(py)),
        Some(t) => PyTuple::new(
            py,
            [
                t.dev.into_bound_py_any(py)?,
                t.ino.into_bound_py_any(py)?,
                t.size.into_bound_py_any(py)?,
                t.mtime_ns.into_bound_py_any(py)?,
                link_out(py, t.link.as_ref())?,
                t.change_ns.into_bound_py_any(py)?,
            ],
        )
        .map(Bound::into_any),
    }
}

#[pyfunction]
fn compare_pairs<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, rows: Any<'py>) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let rows = ids_in(&rows)?;
    let result = result(engine, id)?;
    let pairs = py.detach(|| result.pairs(&rows)).map_err(raise)?;
    list_out(py, &pairs, |p| {
        PyTuple::new(
            py,
            [
                p.id.into_bound_py_any(py)?,
                link_out(py, p.places[0].as_ref())?,
                link_out(py, p.places[1].as_ref())?,
                facts_out(py, p.facts[0].as_ref())?,
                facts_out(py, p.facts[1].as_ref())?,
            ],
        )
    })
}

#[pyfunction]
#[pyo3(signature = (engine, id, lo, hi, *, left=true, right=true))]
fn compare_places<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    #[pyo3(from_py_with = index_in)] lo: usize,
    #[pyo3(from_py_with = index_in)] hi: usize,
    left: bool,
    right: bool,
) -> PyResult<Vec<Any<'py>>> {
    let result = result(engine, id)?;
    let places = py.detach(|| result.places([left, right], lo, hi));
    list_out(py, &places, |place| text_out(py, place))
}

#[pyfunction]
#[pyo3(signature = (engine, id, *, older=false))]
#[allow(clippy::type_complexity)]
fn compare_marks<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, older: bool) -> PyResult<(Vec<Any<'py>>, Vec<Any<'py>>)> {
    let result = result(engine, id)?;
    let [left, right] = py.detach(|| result.marks(older));
    let out = |names: &[Text]| list_out(py, names, |name| text_out(py, name));
    Ok((out(&left)?, out(&right)?))
}

#[pyfunction]
fn compare_forget(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64) -> bool {
    let engine = &engine.get().inner;
    py.detach(|| engine.compare_forget(id))
}

#[pyfunction]
#[pyo3(signature = (engine, id, rule, rows=None))]
fn sync_plan(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64, rule: &str, rows: Option<Any<'_>>) -> PyResult<u64> {
    let rule = Rule::parse(rule).map_err(raise)?;
    let rows = rows.map(|rows| ids_in(&rows)).transpose()?;
    let engine = &engine.get().inner;
    py.detach(|| engine.sync_plan(id, rule, rows.as_deref())).map(|info| info.id).map_err(raise)
}

#[pyfunction]
fn sync_info<'py>(py: Python<'py>, engine: &Bound<'py, crate::Engine>, #[pyo3(from_py_with = number)] plan: u64) -> PyResult<Bound<'py, PyTuple>> {
    let engine = &engine.get().inner;
    let i = py.detach(|| engine.plan(plan).map(|plan| plan.info())).map_err(raise)?;
    PyTuple::new(
        py,
        [
            i.id.into_bound_py_any(py)?,
            i.compare.into_bound_py_any(py)?,
            i.rule.as_str().into_bound_py_any(py)?,
            i.steps.into_bound_py_any(py)?,
            i.folders.into_bound_py_any(py)?,
            i.copies.into_bound_py_any(py)?,
            i.replaces.into_bound_py_any(py)?,
            i.copy_bytes.into_bound_py_any(py)?,
            i.deletes.into_bound_py_any(py)?,
            i.delete_files.into_bound_py_any(py)?,
            i.delete_bytes.into_bound_py_any(py)?,
            i.left_out.into_bound_py_any(py)?,
            i.good.into_bound_py_any(py)?,
            i.links.into_bound_py_any(py)?,
            i.relinks.into_bound_py_any(py)?,
            i.verify.into_bound_py_any(py)?,
            (i.unnumbered[0], i.unnumbered[1]).into_bound_py_any(py)?,
        ],
    )
}

#[pyfunction]
#[pyo3(signature = (engine, plan, lo, hi, *, left_out=false))]
fn sync_rows<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] plan: u64,
    #[pyo3(from_py_with = index_in)] lo: usize,
    #[pyo3(from_py_with = index_in)] hi: usize,
    left_out: bool,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let engine = &engine.get().inner;
    let rows = py.detach(|| engine.plan(plan).map(|plan| plan.rows(lo, hi, left_out))).map_err(raise)?;
    list_out(py, &rows, |r| {
        PyTuple::new(
            py,
            [
                r.what.into_bound_py_any(py)?,
                r.to.into_bound_py_any(py)?,
                r.row.into_bound_py_any(py)?,
                text_out(py, &r.path)?,
                link_out(py, r.places[0].as_ref())?,
                link_out(py, r.places[1].as_ref())?,
                r.files.into_bound_py_any(py)?,
                r.bytes.into_bound_py_any(py)?,
                link_out(py, r.link.as_ref())?,
            ],
        )
    })
}

#[pyfunction]
#[pyo3(signature = (engine, plan, options=None))]
fn sync_run(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] plan: u64, options: Option<Any<'_>>) -> PyResult<u64> {
    let pairs = pairs_arg(options)?;
    // (what a sync decides itself, `exists` say, is not the caller's)
    if let Some((key, _)) = pairs.iter().find(|(key, _)| !OPTIONS.contains(&key.as_str())) {
        return Err(invalid(format!("the option {key} is not for a sync")));
    }
    let options = Options::parse(&pairs).map_err(raise)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.sync_run(plan, options)).map_err(raise)
}

#[pyfunction]
fn sync_forget(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] plan: u64) -> bool {
    let engine = &engine.get().inner;
    py.detach(|| engine.sync_forget(plan))
}

#[pyfunction]
#[pyo3(signature = (engine, places, options=None, *, away=None))]
fn duplicates_start(py: Python<'_>, engine: &Bound<'_, crate::Engine>, places: Any<'_>, options: Option<Any<'_>>, away: Option<Any<'_>>) -> PyResult<u64> {
    let places = names_in(&places)?.into_iter().map(location_in).collect::<PyResult<Vec<_>>>()?;
    let away: Vec<Allowed> = match away {
        None => vec![Allowed::none(); places.len()],
        Some(sets) => list_in(&sets, |set| away_in(Some(set).filter(|set| !set.is_none())))?,
    };
    if away.len() != places.len() {
        return Err(invalid("away has one set of pairs for each place"));
    }
    let pairs = pairs_arg(options)?;
    let engine = &engine.get().inner;
    py.detach(|| engine.duplicates_start(places, away, Rules::parse(&pairs, true)?)).map_err(raise)
}

#[pyfunction]
fn duplicates_info(py: Python<'_>, engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64) -> PyResult<(bool, u64, u64, u64, u64)> {
    let engine = &engine.get().inner;
    let i = py.detach(|| engine.duplicates(id).map(|twins| twins.info())).map_err(raise)?;
    Ok((i.done, i.groups, i.rows, i.spare, i.files))
}

#[pyfunction]
fn duplicates_rows<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    #[pyo3(from_py_with = index_in)] lo: usize,
    #[pyo3(from_py_with = index_in)] hi: usize,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let engine = &engine.get().inner;
    let rows = py.detach(|| engine.duplicates(id).map(|twins| twins.rows(lo, hi))).map_err(raise)?;
    list_out(py, &rows, |r| {
        PyTuple::new(
            py,
            [
                r.group.into_bound_py_any(py)?,
                r.file.into_bound_py_any(py)?,
                r.place.into_bound_py_any(py)?,
                text_out(py, &r.location)?,
                r.size.into_bound_py_any(py)?,
                r.mtime_ns.into_bound_py_any(py)?,
                r.proof.into_bound_py_any(py)?,
            ],
        )
    })
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("COMPARE_STATES", PyTuple::new(py, State::ALL.map(State::as_str))?)?;
    m.add("COMPARE_MAX_ROWS", compare::MAX_ROWS)?;
    m.add("COMPARE_MAX_RESULTS", compare::MAX_RESULTS)?;
    m.add("SYNC_RULES", PyTuple::new(py, Rule::ALL.map(|(word, _)| word))?)?;
    m.add("SYNC_OPTIONS", PyTuple::new(py, OPTIONS)?)?;
    m.add("SYNC_MAX_PLANS", compare::MAX_PLANS)?;
    m.add_function(wrap_pyfunction!(compare_start, m)?)?;
    m.add_function(wrap_pyfunction!(compare_check, m)?)?;
    m.add_function(wrap_pyfunction!(compare_info, m)?)?;
    m.add_function(wrap_pyfunction!(compare_view, m)?)?;
    m.add_function(wrap_pyfunction!(compare_poll, m)?)?;
    m.add_function(wrap_pyfunction!(compare_rows, m)?)?;
    m.add_function(wrap_pyfunction!(compare_index, m)?)?;
    m.add_function(wrap_pyfunction!(compare_fold, m)?)?;
    m.add_function(wrap_pyfunction!(compare_exclude, m)?)?;
    m.add_function(wrap_pyfunction!(compare_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(compare_places, m)?)?;
    m.add_function(wrap_pyfunction!(compare_marks, m)?)?;
    m.add_function(wrap_pyfunction!(compare_forget, m)?)?;
    m.add_function(wrap_pyfunction!(sync_plan, m)?)?;
    m.add_function(wrap_pyfunction!(sync_info, m)?)?;
    m.add_function(wrap_pyfunction!(sync_rows, m)?)?;
    m.add_function(wrap_pyfunction!(sync_run, m)?)?;
    m.add_function(wrap_pyfunction!(sync_forget, m)?)?;
    m.add_function(wrap_pyfunction!(duplicates_start, m)?)?;
    m.add_function(wrap_pyfunction!(duplicates_info, m)?)?;
    m.add_function(wrap_pyfunction!(duplicates_rows, m)?)?;
    Ok(())
}

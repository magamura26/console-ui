//! The job calls of the engine, over `connav_core::jobs::JobQueue`
//! (`engine.jobs`). The six methods of `Engine` (`lib.rs`) hand their
//! arguments to the functions below as they came; four more calls are
//! functions of the module and take the engine first.
//!
//! ```text
//! engine.submit(kind, sources, destination=None, options=None) -> id
//!     kind: "copy", "move", "delete", "mkdir", "link", "attrs",
//!     "checksum", "size", "parts", "pack", "find", "rename", "verify".
//!     sources: a list of location texts.
//!     destination: a location text or None. options: None, a dict, or a
//!     list of (key, value) with values that are str, int or bool, a
//!     list of str for `new_names`, or pairs for `away` (the keys are those
//!     of `connav_core::ops::Options`). Returns at once.
//!     Every kind takes `away`, as `Engine.stat` does (`lib.rs`, "Links that
//!     lead away"). Without its pair a link on the way to a source leaves
//!     that source out, with one line `network-link`; one on the way to the
//!     destination ends the job with the error `network-link` before
//!     anything is written.
//! engine.jobs(id=None) -> [job, ...]
//!     every job that is known, oldest first, or the one with that id (an
//!     empty list when it is not known). A job is the tuple
//!     (id, kind, state, files_done, files_total, bytes_done, bytes_total,
//!      current, speed, errors, skipped, question, error, log_lines, results,
//!      log_written, log_kept, found, file_done, file_total, target, counting)
//!     file_done, file_total: the bytes of the file in hand that are copied
//!     or summed, from its start (also those a resumed copy found there), and its size.
//!     file_done None: no file is in hand now; file_total None: that, or the
//!     source does not tell the size.
//!     target: where `current` goes, a location text, once its name there is
//!     settled, else "". counting: the totals are not final yet.
//!     log_lines: the lines the job's log ever got; log_written and
//!     log_kept: how many of them are of each kind and how many of each
//!     kind are still kept, as (errors, left out, notes). errors is
//!     log_written[0] and skipped is log_written[1] in every job; where
//!     a kept count is below the written one, lines of that kind are
//!     not there to read (more than 500, or errors that are known by
//!     their number only: names an archive left out beyond its first 200).
//!     found: the results there were; more than `results` when the job
//!     found more than it was asked to keep.
//!     question: None or (qid, kind, code, path, other, src_size,
//!     src_mtime_ns, dst_size, dst_mtime_ns); error: None or
//!     (code, errno, path, detail, link, reason), the last two as in
//!     `EngineError`;
//!     totals are None until they are known.
//!     The engine keeps the last 64 jobs that ended; an older one goes
//!     with its log and results.
//! engine.pause(id) -> bool      False: no such job, or it has ended
//! engine.resume(id) -> bool     False: no such job, or it is not paused
//! engine.cancel(id) -> bool     False: no such job, or it has ended
//! engine.answer(id, question, choice, for_all=False, name=None) -> bool
//!     False: the job does not wait on that question (any more).
//! job_results(engine, id, start=0, limit=1000) -> [tuple, ...] or None
//! job_log(engine, id, start=0, limit=1000)
//!         -> [(code, path, errno, detail, kind, number, link, reason), ...]
//!         or None
//!     kind: "error", "left-out" or "note"; number: the line's place
//!     among all lines the job wrote, from 0. link: None, or for the code
//!     "network-link" (link, text): the pair for `away`, text None where no
//!     pair opens the way. reason: as in `EngineError`.
//! job_forget(engine, id) -> bool
//!     True: the job had ended and is dropped, with its log and results.
//!     False: it is not known, or it has not ended; then it is marked and
//!     the engine drops it when it ends.
//! job_limit(engine, n)          how many jobs run at the same time
//! job_choices(kind) -> [str]    the answers a question of that kind takes
//! ```
//!
//! No call here waits for a disk or for a job: each takes a lock that the
//! engine holds for a few statements, copies and returns. Only `submit`
//! releases the interpreter lock, for a long list of sources or names.
//! A number that is too large for the engine is `invalid-argument`, for
//! every option, and so is a value of a kind no option has (a float, None).
//! The option `away` takes what `Engine.stat` takes: pairs, None, or False
//! for "none"; True is `invalid-argument`.
//! The option `replaces` of a copy of one file takes `(dev, ino, size,
//! mtime_ns, link, change_ns)`: what the caller saw at the place the file goes
//! to. All but `link` are None or an int, from the row `Engine.stat` gives
//! without `follow`, or from `Reader.facts()` when the reader read the file
//! itself; `link` is None, or for a link its text (`Engine.link_text`).
//! `change_ns` is the element of that name (on Linux the same number as
//! `ctime_ns`): with it a file that was written in place and got its old time
//! back is another one, and so is one with new rights, another name or another
//! hard link since. None, and a list of the first five, mean that the caller
//! does not know it, and it does not count. The file is
//! written only over that; else the job has the error `changed`. (`Reader.facts()`
//! is no such list: it has as many elements, and its fifth is `ctime_ns`, so it is
//! refused with `invalid-argument`. `replaces_facts` in `core/jobs.py` makes one
//! from it, `replaces_row` from a row.) An empty list says that nothing had the
//! name: the file is written only while that is so; else the job has the error
//! `exists`. Without such a value it is as before.
//!
//! A text that the file system encoding cannot hold (typed under
//! `LC_ALL=C`) never raises the interpreter's `UnicodeEncodeError` here.
//! A location or the text of a link fails with `EngineError` and the code
//! `invalid-name`: nothing of that name can be there. A new name for an
//! entry (the options `name` and `new_names`, the `name` of an answer) is
//! handed on as the
//! empty name, which a job refuses as it refuses every name that cannot be
//! one: the job asks about that entry (question `name`, code
//! `invalid-name`) or leaves it out, as its options say.

use std::ffi::OsString;

use pyo3::exceptions::{PyOverflowError, PyTypeError, PyUnicodeError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString, PyTuple};
use pyo3::IntoPyObjectExt;

use connav_core::error::{Code, Error};
use connav_core::events::Value;
use connav_core::jobs::{Kind, Question, Spec, Summary};
use connav_core::location::Location;
use connav_core::ops::Options;
use connav_core::text::Text;

use crate::{away_in, number, invalid, link_out, list_in, raise, text_in, text_out, value_out};

/// The most results or log lines one call gives.
const MAX_ROWS: usize = 10_000;

/// The arguments of one call, by place and then by name: one value for
/// each of `names`, None for one that was not given or is `None`.
fn arguments<'py>(
    call: &str,
    names: &[&str],
    args: &Bound<'py, PyTuple>,
    kwargs: Option<&Bound<'py, PyDict>>,
) -> PyResult<Vec<Option<Bound<'py, PyAny>>>> {
    if args.len() > names.len() {
        return Err(PyTypeError::new_err(format!("{call}() takes at most {} arguments", names.len())));
    }
    let mut found: Vec<Option<Bound<'py, PyAny>>> = Vec::with_capacity(names.len());
    for value in args.iter() {
        found.push(Some(value));
    }
    found.resize_with(names.len(), || None);
    if let Some(kwargs) = kwargs {
        for (key, value) in kwargs.iter() {
            let key: String = key.extract()?;
            match names.iter().position(|n| *n == key) {
                None => return Err(PyTypeError::new_err(format!("{call}() has no argument {key}"))),
                Some(at) if at < args.len() => return Err(PyTypeError::new_err(format!("{call}() got {key} twice"))),
                Some(at) => found[at] = Some(value),
            }
        }
    }
    Ok(found.into_iter().map(|v| v.filter(|v| !v.is_none())).collect())
}

/// The argument at `at`, which the call cannot do without.
fn need<'py>(call: &str, names: &[&str], given: &[Option<Bound<'py, PyAny>>], at: usize) -> PyResult<Bound<'py, PyAny>> {
    given[at].clone().ok_or_else(|| PyTypeError::new_err(format!("{call}() needs {}", names[at])))
}

/// A text argument. One that the file system encoding cannot hold is the
/// error `invalid-name` (see the module text).
pub(crate) fn text_arg(value: &Bound<'_, PyAny>) -> PyResult<Text> {
    if !value.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err("a str is needed"));
    }
    match value.extract::<OsString>() {
        Ok(os) => Ok(text_in(os)),
        Err(e) if e.is_instance_of::<PyUnicodeError>(value.py()) => {
            Err(raise(Error::new(Code::InvalidName).with_detail("the file system encoding cannot hold this text")))
        }
        Err(e) => Err(e),
    }
}

/// A new name for an entry (see the module text).
fn name_arg(value: &Bound<'_, PyAny>) -> PyResult<Text> {
    match text_arg(value) {
        Err(e) if e.is_instance_of::<crate::EngineError>(value.py()) => Ok(Text::default()),
        other => other,
    }
}

fn location_arg(value: &Bound<'_, PyAny>) -> PyResult<Location> {
    Location::parse(&text_arg(value)?).map_err(raise)
}

/// A text to look for: characters, not a name of the file system, so it is
/// taken as it is under every file system encoding.
fn words_arg(value: &Bound<'_, PyAny>) -> PyResult<Text> {
    match value.cast::<PyString>().map(|s| s.to_str().map(Text::from)) {
        Ok(Ok(text)) => Ok(text),
        Ok(Err(_)) => Err(raise(connav_core::pattern::invalid(None, "half a character"))),
        Err(_) => text_arg(value),
    }
}

/// A value of the option `key`: bool, int or str, or a list of new names.
pub(crate) fn option_value(key: &str, value: &Bound<'_, PyAny>) -> PyResult<Value> {
    if key == "name" && value.is_instance_of::<PyString>() {
        Ok(Value::Text(name_arg(value)?))
    } else if key == "new_names" && (value.is_instance_of::<PyList>() || value.is_instance_of::<PyTuple>()) {
        Ok(Value::List(list_in(value, |name| Ok(Value::Text(name_arg(&name)?)))?))
    } else if key == "contains" && value.is_instance_of::<PyString>() {
        Ok(Value::Text(words_arg(value)?))
    } else if key == "away" {
        let pairs = away_in(Some(value.clone()).filter(|v| !v.is_none()))?.pairs();
        Ok(Value::List(pairs.into_iter().map(|(link, text)| Value::List(vec![Value::Text(link), Value::Text(text)])).collect()))
    } else if key == "replaces" && (value.is_instance_of::<PyList>() || value.is_instance_of::<PyTuple>()) {
        // (what the list must hold says `Options::parse`)
        Ok(Value::List(list_in(value, |part| if part.is_none() { Ok(Value::None) } else { option_value("replaces", &part) })?))
    } else if key == "rights" && value.is_none() {
        Ok(Value::None)
    } else if value.is_instance_of::<PyBool>() {
        Ok(Value::Bool(value.extract()?))
    } else if value.is_instance_of::<PyInt>() {
        match value.extract() {
            Ok(n) => Ok(Value::Int(n)),
            Err(e) if e.is_instance_of::<PyOverflowError>(value.py()) => Err(invalid(format!("{key} is out of range"))),
            Err(e) => Err(e),
        }
    } else if value.is_instance_of::<PyString>() {
        Ok(Value::Text(text_arg(value)?))
    } else {
        Err(invalid(format!("{key} takes no such value")))
    }
}

/// The pairs of a dict, or of an iterable of pairs.
pub(crate) fn pairs_arg(given: Option<Bound<'_, PyAny>>) -> PyResult<Vec<(String, Value)>> {
    let mut pairs: Vec<(String, Value)> = Vec::new();
    if let Some(given) = given {
        if let Ok(dict) = given.cast::<PyDict>() {
            for (key, value) in dict.iter() {
                let key: String = key.extract()?;
                let value = option_value(&key, &value)?;
                pairs.push((key, value));
            }
        } else {
            for item in given.try_iter()? {
                let (key, value): (String, Bound<'_, PyAny>) = item?.extract()?;
                let value = option_value(&key, &value)?;
                pairs.push((key, value));
            }
        }
    }
    Ok(pairs)
}

pub(crate) fn options_arg(given: Option<Bound<'_, PyAny>>) -> PyResult<Options> {
    Options::parse(&pairs_arg(given)?).map_err(raise)
}

fn question_out<'py>(py: Python<'py>, q: &Question) -> PyResult<Bound<'py, PyAny>> {
    let other = match &q.other {
        Some(other) => text_out(py, other)?,
        None => py.None().into_bound(py),
    };
    let items = [
        q.id.into_bound_py_any(py)?,
        q.kind.into_bound_py_any(py)?,
        q.code.as_str().into_bound_py_any(py)?,
        text_out(py, &q.path)?,
        other,
        q.src_size.into_bound_py_any(py)?,
        q.src_mtime_ns.into_bound_py_any(py)?,
        q.dst_size.into_bound_py_any(py)?,
        q.dst_mtime_ns.into_bound_py_any(py)?,
    ];
    Ok(PyTuple::new(py, items)?.into_any())
}

fn error_out<'py>(py: Python<'py>, e: &Error) -> PyResult<Bound<'py, PyAny>> {
    let path = match &e.path {
        Some(path) => text_out(py, path)?,
        None => py.None().into_bound(py),
    };
    let items = [
        e.code.as_str().into_bound_py_any(py)?,
        e.errno.into_bound_py_any(py)?,
        path,
        e.detail.clone().into_bound_py_any(py)?,
        link_out(py, e.link.as_ref())?,
        e.reason.into_bound_py_any(py)?,
    ];
    Ok(PyTuple::new(py, items)?.into_any())
}

fn job_out<'py>(py: Python<'py>, s: &Summary) -> PyResult<Bound<'py, PyTuple>> {
    let c = &s.counters;
    let question = match &s.question {
        Some(q) => question_out(py, q)?,
        None => py.None().into_bound(py),
    };
    let error = match &s.error {
        Some(e) => error_out(py, e)?,
        None => py.None().into_bound(py),
    };
    let items = [
        s.id.into_bound_py_any(py)?,
        s.kind.as_str().into_bound_py_any(py)?,
        s.state.as_str().into_bound_py_any(py)?,
        c.files_done.into_bound_py_any(py)?,
        c.files_total.into_bound_py_any(py)?,
        c.bytes_done.into_bound_py_any(py)?,
        c.bytes_total.into_bound_py_any(py)?,
        text_out(py, &c.current)?,
        c.speed.into_bound_py_any(py)?,
        c.errors.into_bound_py_any(py)?,
        c.skipped.into_bound_py_any(py)?,
        question,
        error,
        s.log_lines.into_bound_py_any(py)?,
        s.results.into_bound_py_any(py)?,
        (s.log_written[0], s.log_written[1], s.log_written[2]).into_bound_py_any(py)?,
        (s.log_kept[0], s.log_kept[1], s.log_kept[2]).into_bound_py_any(py)?,
        s.found.into_bound_py_any(py)?,
        c.file_done.into_bound_py_any(py)?,
        c.file_total.into_bound_py_any(py)?,
        text_out(py, &c.target)?,
        c.counting.into_bound_py_any(py)?,
    ];
    PyTuple::new(py, items)
}

pub(crate) fn submit(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    const NAMES: &[&str] = &["kind", "sources", "destination", "options"];
    let a = arguments("submit", NAMES, args, kwargs)?;
    let kind: String = need("submit", NAMES, &a, 0)?.extract()?;
    let kind = Kind::parse(&kind).map_err(raise)?;
    let given = need("submit", NAMES, &a, 1)?;
    if given.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err("submit() needs a list of sources, not one str"));
    }
    let sources = list_in(&given, |item| text_arg(&item))?;
    let destination = match &a[2] {
        Some(value) => Some(location_arg(value)?),
        None => None,
    };
    let options = pairs_arg(a[3].clone())?;
    let id = py
        .detach(move || {
            let sources = sources.iter().map(Location::parse).collect::<Result<Vec<_>, _>>()?;
            engine.jobs.submit(Spec::new(kind, sources, destination, Options::parse(&options)?))
        })
        .map_err(raise)?;
    id.into_py_any(py)
}

pub(crate) fn jobs(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    let a = arguments("jobs", &["id"], args, kwargs)?;
    let found: Vec<Summary> = match &a[0] {
        Some(id) => engine.jobs.get(number(id)?).into_iter().collect(),
        None => engine.jobs.list(),
    };
    let mut out = Vec::with_capacity(found.len());
    for summary in &found {
        out.push(job_out(py, summary)?);
    }
    out.into_py_any(py)
}

fn id_arg(call: &'static str, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<u64> {
    let a = arguments(call, &["id"], args, kwargs)?;
    number(&need(call, &["id"], &a, 0)?)
}

pub(crate) fn pause(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    engine.jobs.pause(id_arg("pause", args, kwargs)?).into_py_any(py)
}

pub(crate) fn resume(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    engine.jobs.resume(id_arg("resume", args, kwargs)?).into_py_any(py)
}

pub(crate) fn cancel(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    engine.jobs.cancel(id_arg("cancel", args, kwargs)?).into_py_any(py)
}

pub(crate) fn answer(
    py: Python<'_>,
    engine: &connav_core::Engine,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<Py<PyAny>> {
    const NAMES: &[&str] = &["id", "question", "choice", "for_all", "name"];
    let a = arguments("answer", NAMES, args, kwargs)?;
    let id: u64 = number(&need("answer", NAMES, &a, 0)?)?;
    let question: u64 = number(&need("answer", NAMES, &a, 1)?)?;
    let choice: String = need("answer", NAMES, &a, 2)?.extract()?;
    let for_all: bool = match &a[3] {
        Some(value) => value.extract()?,
        None => false,
    };
    let name = match &a[4] {
        Some(value) => Some(name_arg(value)?),
        None => None,
    };
    engine.jobs.answer(id, question, &choice, for_all, name).map_err(raise)?.into_py_any(py)
}

/// The results of job `id` from the `start`-th on, `limit` at the most;
/// None when the job is not known. What a result is depends on the job's
/// kind (`connav_core::ops`).
#[pyfunction]
#[pyo3(signature = (engine, id, start=0, limit=1000))]
fn job_results<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    #[pyo3(from_py_with = number)] start: usize,
    #[pyo3(from_py_with = number)] limit: usize,
) -> PyResult<Option<Vec<Bound<'py, PyTuple>>>> {
    let Some(rows) = engine.get().inner.jobs.results(id, start, limit.min(MAX_ROWS)) else {
        return Ok(None);
    };
    let mut out = Vec::with_capacity(rows.len());
    for row in &rows {
        let items: Vec<Bound<'py, PyAny>> = row.iter().map(|v| value_out(py, v)).collect::<PyResult<_>>()?;
        out.push(PyTuple::new(py, items)?);
    }
    Ok(Some(out))
}

/// The log lines of job `id` from the `start`-th line it wrote, `limit` at
/// the most, in the order written: `(code, path, errno, detail, kind,
/// number, link, reason)`. `link`: see the module text. `kind` is "error"
/// (an entry counted in `errors`), "left-out" (one counted in `skipped`) or
/// "note"; `number` is the line's place
/// among all lines the job wrote, from 0. Of each kind the last 500 lines
/// are kept; lines that are no longer kept are left out, and the numbers
/// show where. None when the job is not known.
#[pyfunction]
#[pyo3(signature = (engine, id, start=0, limit=1000))]
fn job_log<'py>(
    py: Python<'py>,
    engine: &Bound<'py, crate::Engine>,
    #[pyo3(from_py_with = number)] id: u64,
    #[pyo3(from_py_with = number)] start: u64,
    #[pyo3(from_py_with = number)] limit: usize,
) -> PyResult<Option<Vec<Bound<'py, PyTuple>>>> {
    let Some(lines) = engine.get().inner.jobs.log(id, start, limit.min(MAX_ROWS)) else {
        return Ok(None);
    };
    let mut out = Vec::with_capacity(lines.len());
    for line in &lines {
        let items = [
            line.code.as_str().into_bound_py_any(py)?,
            text_out(py, &line.path)?,
            line.errno.into_bound_py_any(py)?,
            line.detail.clone().into_bound_py_any(py)?,
            line.kind.as_str().into_bound_py_any(py)?,
            line.number.into_bound_py_any(py)?,
            match &line.link {
                Some((link, text)) => PyTuple::new(py, [text_out(py, link)?, link_out(py, text.as_ref())?])?.into_any(),
                None => py.None().into_bound(py),
            },
            line.reason.into_bound_py_any(py)?,
        ];
        out.push(PyTuple::new(py, items)?);
    }
    Ok(Some(out))
}

/// Drops the ended job `id` from the list: True. A job that has not ended
/// is marked to be dropped when it ends, and the answer is False; False
/// also for a job that is not known.
#[pyfunction]
fn job_forget(engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] id: u64) -> bool {
    engine.get().inner.jobs.forget(id)
}

/// How many jobs run at the same time (at least one).
#[pyfunction]
fn job_limit(engine: &Bound<'_, crate::Engine>, #[pyo3(from_py_with = number)] n: usize) {
    engine.get().inner.jobs.set_limit(n);
}

/// The answers a question of `kind` takes (`exists`, `error`, `name`,
/// `trash`); an empty list for a kind that is none.
#[pyfunction]
fn job_choices(kind: &str) -> Vec<&'static str> {
    connav_core::jobs::choices(kind).to_vec()
}

/// Adds this file's functions and classes to the module.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(job_results, m)?)?;
    m.add_function(wrap_pyfunction!(job_log, m)?)?;
    m.add_function(wrap_pyfunction!(job_forget, m)?)?;
    m.add_function(wrap_pyfunction!(job_limit, m)?)?;
    m.add_function(wrap_pyfunction!(job_choices, m)?)?;
    Ok(())
}

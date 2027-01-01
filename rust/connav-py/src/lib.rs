//! `connav._core`: the Python side of the connav file engine.
//!
//! Every function here converts its arguments, calls `connav-core` and
//! converts the answer. The rules of the boundary (plan, call 5):
//!
//! * The engine owns its data and its threads. A call takes and returns
//!   only `str`, `bytes`, `int`, `float`, `bool`, `None`, tuples and lists
//!   of those, and what it returns is a copy.
//! * No struct of this crate has a Python object in a field (no `Py<..>`,
//!   no `Bound<..>`): the engine never keeps anything of the interpreter,
//!   so nothing of it is ever touched from an engine thread.
//! * The engine never calls Python. Python learns what happened by asking:
//!   `Engine.poll()` for events, `Listing.poll()` for a listing's news.
//! * A call that can wait for a disk or a network releases the interpreter
//!   lock (`py.detach`): `Engine.stat`, `Engine.reader`, `Reader.read`,
//!   `Reader.refresh`, `Reader.close`. So does a call that computes:
//!   `Listing.sort`, `Listing.poll`, `Listing.names_matching`. The files
//!   of the later phases name theirs. All other calls only copy out of
//!   memory.
//! * A panic in the engine fails the one call with `PanicException`
//!   (PyO3 catches it at every entry; the workspace builds with
//!   `panic = "unwind"`). A panic on an engine thread ends that scan with
//!   the error `internal`.
//! * There is no `unsafe` in this crate.
//!
//! Names. A file name crosses as the `str` the interpreter itself makes of
//! it: on Unix the file system encoding with `surrogateescape`, on Windows
//! UTF-16 with lone surrogates kept. So a name that `os.listdir` can show
//! is the same `str` here, and it can be passed back. Every text goes this
//! way, in both directions and whatever the encoding is (`text_in`,
//! `text_out`, `os_to_py`); a text that the file system encoding cannot
//! hold fails on the way in with the interpreter's `UnicodeEncodeError`,
//! as `os.stat` of it would.
//!
//! The way in is PyO3's conversion to `OsString` (pyo3 0.30.1,
//! `src/conversions/std/osstr.rs`, lines 100-156: `PyUnicode_EncodeFSDefault`
//! on Unix). The way out is PyO3's only where that is the interpreter's:
//! its conversion hands every name that is valid UTF-8 over as that text
//! (the same file, lines 34-38) and decodes with the file system encoding
//! only what is left (lines 47-60). With a file system encoding that is not
//! UTF-8 (`LC_ALL=C`) that is another `str` than `os.listdir` gives, and it
//! does not find the file again. There `os_to_py` asks `os.fsdecode`.
//!
//! Errors. A failed call raises `EngineError`, with `code` (one of the
//! stable strings of `connav_core::error::Code`), `errno` (the system's
//! number: `errno` on Unix, the Win32 error code on Windows, 0 when there
//! is none), `path` and `detail` (each a `str` or `None`), and for the code
//! `network-link` `link`: the text of the link `path`, or `None`.
//!
//! Links that lead away (`away`). Every call that goes to a location takes
//! `away`: `None`, or any iterable of pairs `(link, text)` of `str`, the
//! links that may be passed although they lead away from this machine
//! (`connav_core::allow`). A pair is what the error `network-link` names:
//! `(e.path, e.link)`. The engine compares both with the link as it is at
//! the moment it is passed. `True` is `invalid-argument`: there is no
//! "whatever is there"; `False` is taken for `None`. When `link` is `None`,
//! no pair opens the way: the text cannot be read, or `path` is no link but
//! the place itself (a row of a temp panel, see `temp.rs`).
//!
//! `EngineError.reason` of a `network-link` says why the place counts as
//! away, and `Engine.away_reason(location)` says it of a place (`None`: its
//! text names a place of this machine), from its text and the tables of this
//! machine; with `links=True` of the first link on the way that leads away,
//! too:
//!
//! ```text
//! server         a share, a drive letter a server serves, a network mount
//! windows-drive  a drive of Windows reached through the Linux subsystem:
//!                nothing there says whether the letter is a disk of this
//!                machine or a server's
//! on-demand      a place where the system mounts something when it is entered
//! unknown        a device, or a form of a path that is not known
//! back           the link is on another machine and leads back to this one
//! unreadable     the text of the link cannot be read (`link` is None)
//! ```
//!
//! An `unsupported` may have a reason, too: `junction`, a junction that is on
//! another machine. Its text names a disk of that machine, so no pair lets it
//! pass, and a job leaves it out like a link without its pair.
//!
//! A line of the log of a job `attrs` with the code `permission` has a
//! reason too, where the engine knows it:
//!
//! ```text
//! immutable      the entry has the inode flag i, which refuses every change
//! append-only    the entry has the inode flag a
//! no-right       the flags i and a are changed only by who has the right
//! ```
//!
//! Numbers. One that is none, or that the engine has no room for, is
//! `invalid-argument` in every call (`number`).
//!
//! Later phases add their functions in their own file of this crate
//! (`jobs.rs`, `archive.rs`, ...); each has a `register` that `_core`'s
//! initialiser calls, so this file is not edited again.

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
#[cfg(unix)]
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyList, PyString, PyTuple};
use pyo3::conversion::FromPyObjectOwned;
use pyo3::IntoPyObjectExt;

use connav_core::allow::Allowed;
use connav_core::error::{Code, Error};
use connav_core::events::Value;
use connav_core::filter::Filter;
use connav_core::listing::{self, Cell, Found, ListingOptions, Order, SortKey, SORT_KEYS};
use connav_core::location::Location;
use connav_core::mask::Mask;
use connav_core::provider::{Caps, Entry, Reader as CoreReader, DIR};
use connav_core::text::Text;

mod archive;
mod attrs;
mod compare;
mod find;
mod ftp;
mod jobs;
mod ops;
mod remotesh;
mod rename;
mod secrets;
mod sftp;
mod sshproc;
mod temp;
mod trash;

/// The most one `Reader.read` gives: a viewer reads blocks, not files.
const MAX_READ: usize = 64 << 20;

// ---------------------------------------------------------------------------
// conversions
// ---------------------------------------------------------------------------

pub(crate) fn text_in(s: OsString) -> Text {
    Text::from_os(&s)
}

/// After this many objects of a long list another thread of the interpreter
/// gets its turn.
const TURN: usize = 2048;

/// What `each` makes of the items of a Python list (or of another iterable).
/// Values can only be taken from Python objects under the interpreter lock,
/// so the lock is handed on now and then: a long list holds up no screen.
pub(crate) fn list_in<'py, T>(given: &Bound<'py, PyAny>, mut each: impl FnMut(Bound<'py, PyAny>) -> PyResult<T>) -> PyResult<Vec<T>> {
    if given.is_instance_of::<PyString>() {
        return Err(pyo3::exceptions::PyTypeError::new_err("a list is needed, not one str"));
    }
    let mut out = Vec::with_capacity(given.len().unwrap_or(0));
    for item in given.try_iter()? {
        out.push(each(item?)?);
        if out.len() % TURN == 0 {
            given.py().detach(|| ());
        }
    }
    Ok(out)
}

/// The other way: a Python object for each of `rows`, with the same turns.
pub(crate) fn list_out<'py, R, T>(py: Python<'py>, rows: &[R], mut each: impl FnMut(&R) -> PyResult<T>) -> PyResult<Vec<T>> {
    let mut out = Vec::with_capacity(rows.len());
    for row in rows {
        out.push(each(row)?);
        if out.len() % TURN == 0 {
            py.detach(|| ());
        }
    }
    Ok(out)
}

/// The names or locations of a list, as they came.
pub(crate) fn names_in(given: &Bound<'_, PyAny>) -> PyResult<Vec<OsString>> {
    list_in(given, |item| item.extract())
}

/// The argument `away` (see the module text).
pub(crate) fn away_in(given: Option<Bound<'_, PyAny>>) -> PyResult<Allowed> {
    let Some(given) = given else { return Ok(Allowed::none()) };
    let bad = || invalid("away is None or pairs (link, text) of the links that may be passed");
    if given.is_instance_of::<PyBool>() {
        return if given.extract::<bool>()? { Err(bad()) } else { Ok(Allowed::none()) };
    }
    if given.is_instance_of::<PyString>() {
        return Err(bad());
    }
    let mut pairs = Vec::new();
    for pair in given.try_iter().map_err(|_| bad())? {
        let pair = pair?;
        if !(pair.is_instance_of::<PyTuple>() || pair.is_instance_of::<PyList>()) || pair.len()? != 2 {
            return Err(bad());
        }
        let (link, text) = (pair.get_item(0)?, pair.get_item(1)?);
        if !link.is_instance_of::<PyString>() || !text.is_instance_of::<PyString>() {
            return Err(bad());
        }
        pairs.push((jobs::text_arg(&link)?, jobs::text_arg(&text)?));
    }
    Ok(Allowed::new(pairs))
}

/// Always by way of the system's form of the text, never as the UTF-8 the
/// engine holds (see "Names" in the module text).
pub(crate) fn text_out<'py>(py: Python<'py>, t: &Text) -> PyResult<Bound<'py, PyAny>> {
    os_to_py(py, &t.to_os_lossy())
}

/// Is the file system encoding of this interpreter UTF-8 with
/// `surrogateescape`? Asked once; it is fixed when the interpreter starts.
/// (No lock around the question: it calls Python, which may let another
/// thread in, and two threads that ask get the same answer.)
#[cfg(unix)]
fn fs_is_utf8(py: Python<'_>) -> bool {
    static KNOWN: AtomicU8 = AtomicU8::new(0);
    match KNOWN.load(Ordering::Relaxed) {
        1 => return true,
        2 => return false,
        _ => {}
    }
    let ask = || -> PyResult<bool> {
        let sys = py.import("sys")?;
        let encoding: String = sys.call_method0("getfilesystemencoding")?.extract()?;
        let errors: String = sys.call_method0("getfilesystemencodeerrors")?.extract()?;
        let encoding = encoding.to_ascii_lowercase().replace('_', "-");
        Ok((encoding == "utf-8" || encoding == "utf8") && errors == "surrogateescape")
    };
    // not known: the way that is right for every encoding
    let utf8 = ask().unwrap_or(false);
    KNOWN.store(if utf8 { 1 } else { 2 }, Ordering::Relaxed);
    utf8
}

/// The `str` the interpreter makes of a name of the system (see "Names" in
/// the module text).
pub(crate) fn os_to_py<'py>(py: Python<'py>, os: &OsStr) -> PyResult<Bound<'py, PyAny>> {
    #[cfg(unix)]
    if !fs_is_utf8(py) {
        use std::os::unix::ffi::OsStrExt;
        return py.import("os")?.call_method1("fsdecode", (PyBytes::new(py, os.as_bytes()),));
    }
    os.into_bound_py_any(py)
}

fn os_out(t: &Text) -> OsString {
    t.to_os_lossy()
}

/// What `EngineError` is made of. Its own type, so that the path goes out
/// through `os_to_py` and not through PyO3's conversion of an `OsString`.
struct ErrorParts {
    code: String,
    errno: i32,
    path: Option<OsString>,
    detail: Option<String>,
    message: String,
    link: Option<OsString>,
    reason: Option<&'static str>,
}

impl pyo3::PyErrArguments for ErrorParts {
    fn arguments(self, py: Python<'_>) -> Py<PyAny> {
        let build = || -> PyResult<Py<PyAny>> {
            let text = |t: &Option<OsString>| match t {
                Some(t) => os_to_py(py, t),
                None => Ok(py.None().into_bound(py)),
            };
            let items = [
                self.code.as_str().into_bound_py_any(py)?,
                self.errno.into_bound_py_any(py)?,
                text(&self.path)?,
                self.detail.clone().into_bound_py_any(py)?,
                self.message.as_str().into_bound_py_any(py)?,
                text(&self.link)?,
                self.reason.into_bound_py_any(py)?,
            ];
            Ok(PyTuple::new(py, items)?.into_any().unbind())
        };
        // an error about an error: the code at least
        build().unwrap_or_else(|_| match (self.code.as_str(),).into_bound_py_any(py) {
            Ok(args) => args.unbind(),
            Err(_) => py.None(),
        })
    }
}

pub(crate) fn location_in(s: OsString) -> PyResult<Location> {
    Location::parse(&text_in(s)).map_err(raise)
}

/// The error of a failed engine call (see the module text).
#[pyclass(extends = PyException, module = "connav._core", frozen)]
pub struct EngineError {
    #[pyo3(get)]
    code: String,
    #[pyo3(get)]
    errno: i32,
    path: Option<OsString>,
    #[pyo3(get)]
    detail: Option<String>,
    message: String,
    link: Option<OsString>,
    /// For `network-link`: why the place counts as away (see "Links that
    /// lead away" in the module text); `junction` for an `unsupported` that
    /// is about one; else None.
    #[pyo3(get)]
    reason: Option<String>,
}

#[pymethods]
impl EngineError {
    #[new]
    #[pyo3(signature = (code, errno=0, path=None, detail=None, message=None, link=None, reason=None))]
    fn new(
        code: String,
        errno: i32,
        path: Option<OsString>,
        detail: Option<String>,
        message: Option<String>,
        link: Option<OsString>,
        reason: Option<String>,
    ) -> Self {
        let message = message.unwrap_or_else(|| code.clone());
        EngineError { code, errno, path, detail, message, link, reason }
    }

    /// What the error is about, as a `str` that names it (see "Names" in
    /// the module text), or None.
    #[getter]
    fn path<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.path.as_deref().map(|p| os_to_py(py, p)).transpose()
    }

    /// For `network-link`: the text the link `path` holds, as it is (not
    /// made safe to draw), or None (see "Links that lead away" in the module
    /// text).
    #[getter]
    fn link<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.link.as_deref().map(|p| os_to_py(py, p)).transpose()
    }

    fn __str__(&self) -> String {
        self.message.clone()
    }

    fn __repr__(&self) -> String {
        format!("EngineError({:?}, errno={})", self.message, self.errno)
    }
}

/// An engine error as the Python exception.
pub(crate) fn raise(e: Error) -> PyErr {
    let message = e.to_string();
    let (path, link) = (e.path.as_ref().map(os_out), e.link.as_ref().map(os_out));
    PyErr::new::<EngineError, _>(ErrorParts { code: e.code.as_str().to_string(), errno: e.errno, path, detail: e.detail, message, link, reason: e.reason })
}

/// The text of a link, or None.
pub(crate) fn link_out<'py>(py: Python<'py>, link: Option<&Text>) -> PyResult<Bound<'py, PyAny>> {
    match link {
        Some(link) => text_out(py, link),
        None => Ok(py.None().into_bound(py)),
    }
}

pub(crate) fn invalid(what: impl Into<String>) -> PyErr {
    raise(Error::new(Code::InvalidArgument).with_detail(what))
}

/// A number as an argument: what is none, or is out of the range of `T`, is
/// `invalid-argument`.
pub(crate) fn number<'py, T: FromPyObjectOwned<'py>>(given: &Bound<'py, PyAny>) -> PyResult<T> {
    // (True is a number for the interpreter)
    let number = if given.is_instance_of::<PyBool>() { None } else { given.extract::<T>().ok() };
    number.ok_or_else(|| invalid("a number is needed that is not out of range"))
}

pub(crate) fn value_out<'py>(py: Python<'py>, v: &Value) -> PyResult<Bound<'py, PyAny>> {
    match v {
        Value::None => Ok(py.None().into_bound(py)),
        Value::Bool(b) => b.into_bound_py_any(py),
        Value::Int(i) => i.into_bound_py_any(py),
        Value::Float(f) => f.into_bound_py_any(py),
        Value::Text(t) => text_out(py, t),
        Value::Bytes(b) => Ok(PyBytes::new(py, b).into_any()),
        Value::List(items) => {
            let out: Vec<Bound<'py, PyAny>> = items.iter().map(|i| value_out(py, i)).collect::<PyResult<_>>()?;
            out.into_bound_py_any(py)
        }
    }
}

fn row_out<'py>(py: Python<'py>, r: &listing::Row) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(
        py,
        [
            text_out(py, &r.name)?,
            r.size.into_bound_py_any(py)?,
            r.mtime.into_bound_py_any(py)?,
            r.mode.into_bound_py_any(py)?,
            r.flags.into_bound_py_any(py)?,
        ],
    )
}

fn found_out(f: Found) -> Option<i64> {
    match f {
        Found::At(i) => Some(i as i64),
        Found::Nowhere => None,
        Found::Pending => Some(-1),
    }
}

fn order_out(o: Order) -> (&'static str, bool, bool) {
    (o.key.as_str(), o.descending, o.dirs_first)
}

// ---------------------------------------------------------------------------
// the engine
// ---------------------------------------------------------------------------

/// One file engine: providers, listings, readers and the event queue.
#[pyclass(frozen, module = "connav._core")]
pub struct Engine {
    pub(crate) inner: connav_core::Engine,
}

#[pymethods]
impl Engine {
    #[new]
    fn new() -> Self {
        Engine { inner: connav_core::Engine::new() }
    }

    /// The events since the last call, oldest first: tuples
    /// `(kind, id, *values)`. `("listing", id)`: the listing with that id
    /// has news, call its `poll()`. `("roots", 0)`: `roots(False)` gives
    /// something new. Never waits.
    fn poll<'py>(&self, py: Python<'py>) -> PyResult<Vec<Bound<'py, PyTuple>>> {
        let events = self.inner.poll();
        let mut out = Vec::with_capacity(events.len());
        for e in &events {
            let mut items = vec![e.kind.into_bound_py_any(py)?, e.id.into_bound_py_any(py)?];
            for v in &e.values {
                items.push(value_out(py, v)?);
            }
            out.push(PyTuple::new(py, items)?);
        }
        Ok(out)
    }

    /// True while an engine thread works or an event waits. A job that has
    /// been inside one system call for more than two seconds (a share that
    /// does not answer) is left out: what it says when the call returns is
    /// an event, and a caller that polls now and then sees it. Otherwise
    /// False means that nothing comes until the next call that starts
    /// something.
    fn busy(&self) -> bool {
        self.inner.busy()
    }

    /// Engine threads that are alive, in every engine of this process.
    #[staticmethod]
    fn threads() -> usize {
        connav_core::sys::live_threads()
    }

    /// Drives and mount points: a list of
    /// `(location, label, kind, fstype, total, free)`; `kind` is "fixed",
    /// "removable", "network", "cdrom", "ram" or "unknown"; `label` and
    /// `fstype` are "" and the sizes None until an engine thread has looked.
    /// Never waits for a drive. `refresh=True` starts that look, and the
    /// event `("roots", 0)` tells when it found something new; answer that
    /// event with `roots(False)`.
    ///
    /// The look asks the drives and mounts of this machine only. A network
    /// drive or mount is in the list with its location and the kind
    /// "network", from what the system itself knows of it, and is not
    /// asked: its label, file system and sizes stay empty. In the Linux
    /// subsystem of Windows a drive letter may be a server's and nothing
    /// says so: every one but the drive Windows runs from is "network"
    /// there. `also`: root
    /// locations (as this list gives them) that are asked although they are
    /// network roots, with or without `refresh`: the ones the user entered.
    // (`also` is given by name only)
    #[pyo3(signature = (refresh=true, *, also=None))]
    fn roots<'py>(&self, py: Python<'py>, refresh: bool, also: Option<Vec<OsString>>) -> PyResult<Vec<Bound<'py, PyTuple>>> {
        let also = also.unwrap_or_default().into_iter().map(location_in).collect::<PyResult<Vec<_>>>()?;
        let mut out = Vec::new();
        for r in self.inner.roots(refresh, &also) {
            out.push(PyTuple::new(
                py,
                [
                    text_out(py, &r.location.to_text())?,
                    text_out(py, &r.label)?,
                    r.kind.into_bound_py_any(py)?,
                    text_out(py, &r.fstype)?,
                    r.total.into_bound_py_any(py)?,
                    r.free.into_bound_py_any(py)?,
                ],
            )?);
        }
        Ok(out)
    }

    /// The entry at `location`:
    /// `(name, size, mtime, mode, flags, mtime_ns, ctime_ns, atime_ns, uid,
    /// gid, nlink, attrs, dev, ino, change_ns)`. The first five are a listing's row
    /// (`size` is None for a folder); the others are None where the provider
    /// has no such thing. `attrs`, the attribute bits of Windows, is a
    /// number only for an entry of a place that has such bits (a folder of
    /// Windows); in a folder of another system and in an archive it is
    /// None. `ctime_ns` is when the entry was made on Windows, and on
    /// every other system the same as `change_ns`: when its status changed
    /// last, which no call can set.
    /// `follow`: of what a link points to. Waits for the provider,
    /// without the interpreter lock.
    ///
    /// A link among the names of `location` (and with `follow` the last
    /// name too) that leads away from this machine, to a server, a device,
    /// a network drive or a network mount, and is not among the pairs of
    /// `away` ends the call with `network-link`, the location of that link
    /// and its text; nothing behind it is asked (see "Links that lead away"
    /// in the module text).
    // (`away` is given by name only, here and in every call that has it)
    #[pyo3(signature = (location, follow=false, *, away=None))]
    fn stat<'py>(&self, py: Python<'py>, location: OsString, follow: bool, away: Option<Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyTuple>> {
        let location = location_in(location)?;
        let away = away_in(away)?;
        let (entry, caps): (Entry, Caps) =
            py.detach(|| self.inner.stat(&location, follow, &away).and_then(|entry| Ok((entry, self.inner.caps(&location)?)))).map_err(raise)?;
        let s = entry.stat.clone().unwrap_or_default();
        let attrs = (entry.stat.is_some() && caps.has(Caps::WIN_ATTRS)).then_some(s.attrs);
        let size = if entry.flags & DIR != 0 { None } else { s.size };
        PyTuple::new(
            py,
            [
                text_out(py, &entry.name)?,
                size.into_bound_py_any(py)?,
                s.mtime_ns.map(|ns| ns as f64 / 1e9).into_bound_py_any(py)?,
                s.mode.into_bound_py_any(py)?,
                entry.flags.into_bound_py_any(py)?,
                s.mtime_ns.into_bound_py_any(py)?,
                s.ctime_ns.into_bound_py_any(py)?,
                s.atime_ns.into_bound_py_any(py)?,
                s.uid.into_bound_py_any(py)?,
                s.gid.into_bound_py_any(py)?,
                s.nlink.into_bound_py_any(py)?,
                attrs.into_bound_py_any(py)?,
                s.dev.into_bound_py_any(py)?,
                s.ino.into_bound_py_any(py)?,
                s.change_ns.into_bound_py_any(py)?,
            ],
        )
    }

    /// What is known of the owner `uid` and the group `gid` of an entry at
    /// `location` that has the mode `mode` (each may be None):
    /// `(owner, group, rights)`, each None when it is not known. owner,
    /// group: the names on the server the entry is on, a `str` that is for
    /// the screen alone. rights: `(who, bits)`, what the mode bits let the
    /// account do that is logged in: 4 read, 2 write, 1 run or enter; who:
    /// "owner", "group", "other", or "root" (its number is 0, and the mode
    /// does not hold it). For a place on no SFTP or SCP server all three are
    /// None: no name is looked up on this machine. The first call in a
    /// session waits until the names are read, as long as the session waits
    /// for an answer at the most, without the interpreter lock. `wait` False:
    /// what is known now, asks nothing and waits for nobody.
    #[pyo3(signature = (location, uid, gid, mode, *, wait=true))]
    fn people<'py>(&self, py: Python<'py>, location: OsString, uid: Option<u32>, gid: Option<u32>, mode: Option<u32>, wait: bool) -> PyResult<PeopleOut<'py>> {
        let location = location_in(location)?;
        let known = py.detach(|| if wait { self.inner.people(&location, uid, gid, mode) } else { self.inner.people_now(&location, uid, gid, mode) }).map_err(raise)?;
        let name = |name: Option<Text>| name.map(|name| text_out(py, &name)).transpose();
        Ok((name(known.owner)?, name(known.group)?, known.rights.map(|r| (r.class.as_str(), r.bits))))
    }

    /// Starts to list the folder at `location` and returns at once: the
    /// rows come with `Listing.poll()`. `hidden`: show hidden entries.
    /// `mask`: a Far mask for the files (folders always stay). `check_every`:
    /// seconds between two looks whether the folder changed, None for never.
    /// `sync_limit`: up to this many entries `sort()` re-orders at once.
    /// `facts`: more that a file must be to be shown, a dict with any of
    /// `size_min`, `size_max` (bytes), `mtime_min_ns`, `mtime_max_ns`,
    /// `attrs_set`, `attrs_clear` (attribute bits of Windows), `mode_set`,
    /// `mode_clear` (mode bits of Unix), `flags_set`, `flags_clear` (the
    /// flags of a row); both ends of a range count, and every bit of `_set`
    /// must be there and none of `_clear`. Folders always stay.
    ///
    /// The listing goes to its folder name by name and follows no link that
    /// leads away from this machine and is not among the pairs of `away`
    /// (see `stat`): it then ends with the error `network-link` that names
    /// the link and its text, and has asked nothing of the target. The
    /// listing keeps the pairs (`set_away` changes them), and they hold for
    /// the first scan, for `refresh()` and for the look on the timer: a
    /// folder that is swapped for such a link while it is shown, and a
    /// passed link that is made anew with another text, is not entered. The
    /// rows stay as they were then, and `error` says why. A row that is
    /// itself a link which leads away is never looked through, whatever
    /// `away` has.
    #[pyo3(signature = (location, hidden=true, mask=None, check_every=Some(1.0), sync_limit=4096, *, away=None, facts=None))]
    #[allow(clippy::too_many_arguments)]
    fn listing(
        &self,
        location: OsString,
        hidden: bool,
        mask: Option<OsString>,
        check_every: Option<f64>,
        #[pyo3(from_py_with = number)] sync_limit: usize,
        away: Option<Bound<'_, PyAny>>,
        facts: Option<Bound<'_, PyDict>>,
    ) -> PyResult<Listing> {
        let location = location_in(location)?;
        let away = away_in(away)?;
        let filter = facts_in(facts)?;
        let options = ListingOptions { hidden, mask: mask.map(text_in), check_every: seconds_in(check_every)?, sync_limit, away, filter };
        let inner = self.inner.listing(&location, options).map_err(raise)?;
        Ok(Listing { inner })
    }

    /// Opens the file at `location` for a viewer: the reader holds nothing
    /// between two reads, so the file can be replaced, renamed or deleted
    /// while it is shown. Waits for the provider, without the interpreter
    /// lock. `away`: as for `stat`; the reader keeps the pairs. Every read
    /// goes to the file name by name again, and a link that leads away from
    /// this machine and is not among them, also one that came after the file
    /// was opened, is `network-link`.
    #[pyo3(signature = (location, *, away=None))]
    fn reader(&self, py: Python<'_>, location: OsString, away: Option<Bound<'_, PyAny>>) -> PyResult<Reader> {
        let location = location_in(location)?;
        let away = away_in(away)?;
        let inner = py.detach(|| self.inner.reader(&location, &away)).map_err(raise)?;
        let size = inner.size();
        Ok(Reader { inner: Mutex::new(Some(inner)), size: Mutex::new(size) })
    }

    /// The text of the link at `location`: what the link itself holds, read
    /// from the link and not resolved, so nothing it names is asked. The
    /// text is whatever the maker of the link wrote: show it, and decide
    /// nothing by it. On Windows it is the text the system follows (a link
    /// holds a second one for display, which may say something else): a
    /// path as it is typed (`C:\dir`, `\\server\share\dir`), the text of a
    /// relative link, or the `\\?\` form of anything else (a device:
    /// `\\?\pipe\x`). `invalid-argument` for an entry that is no link.
    /// `away`: as for `stat`, for the names before the last one. Waits for
    /// the provider, without the interpreter lock.
    #[pyo3(signature = (location, *, away=None))]
    fn link_text<'py>(&self, py: Python<'py>, location: OsString, away: Option<Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyAny>> {
        let location = location_in(location)?;
        let away = away_in(away)?;
        let text = py.detach(|| self.inner.link_text(&location, &away)).map_err(raise)?;
        text_out(py, &text)
    }

    /// Why the place `location` counts as one of another machine (the
    /// reasons are in the module text), or None: it is on this one. By its
    /// text and the tables of this machine; nothing is asked of the place,
    /// and a link on the way is not seen. A row of a temp panel is the place
    /// it stands for, an archive the one of its file. `links`: a link on the
    /// way that leads away counts, and one at the end. This asks the disks of
    /// this machine (and nothing behind such a link), so it may wait: for at
    /// most 40 links (63 on Windows) and 4096 names, but for as long as a
    /// disk takes to answer. None then means that the way ends on this
    /// machine: something is there, or a name is missing in a folder of this
    /// machine. A way that could not be gone to its end (more links or names
    /// than that, a folder that may not be entered, an error of a disk) is
    /// `unknown`, since nobody knows where it leads. So it belongs on a worker, whose caller may
    /// stop waiting.
    #[pyo3(signature = (location, *, links=false))]
    fn away_reason(&self, py: Python<'_>, location: OsString, links: bool) -> PyResult<Option<&'static str>> {
        let location = location_in(location)?;
        py.detach(|| self.inner.away_reason(&location, links)).map_err(raise)
    }

    // The job calls of phase 11. Their arguments and answers are decided
    // in `jobs.rs`; they are methods here because one `impl` block holds
    // all methods of a class.

    #[pyo3(signature = (*args, **kwargs))]
    fn submit(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::submit(py, &self.inner, args, kwargs)
    }

    #[pyo3(signature = (*args, **kwargs))]
    fn jobs(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::jobs(py, &self.inner, args, kwargs)
    }

    #[pyo3(signature = (*args, **kwargs))]
    fn pause(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::pause(py, &self.inner, args, kwargs)
    }

    #[pyo3(signature = (*args, **kwargs))]
    fn resume(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::resume(py, &self.inner, args, kwargs)
    }

    #[pyo3(signature = (*args, **kwargs))]
    fn cancel(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::cancel(py, &self.inner, args, kwargs)
    }

    #[pyo3(signature = (*args, **kwargs))]
    fn answer(&self, py: Python<'_>, args: &Bound<'_, PyTuple>, kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Py<PyAny>> {
        jobs::answer(py, &self.inner, args, kwargs)
    }
}

/// The `facts` of a listing.
fn facts_in(facts: Option<Bound<'_, PyDict>>) -> PyResult<Filter> {
    let mut filter = Filter::default();
    for (key, value) in facts.iter().flat_map(|d| d.iter()) {
        let key: String = key.extract()?;
        // (a number too large for the engine is refused like one that is
        // none: `invalid-argument`)
        let value = if value.is_instance_of::<PyBool>() { Value::None } else { value.extract().map(Value::Int).unwrap_or(Value::None) };
        match filter.set(&key, &value) {
            None => return Err(invalid(format!("there is no fact {key}"))),
            Some(false) => return Err(invalid(format!("the fact {key}"))),
            Some(true) => {}
        }
    }
    Ok(filter)
}

fn seconds_in(seconds: Option<f64>) -> PyResult<Option<Duration>> {
    match seconds {
        None => Ok(None),
        Some(s) if s.is_finite() && s > 0.0 && s < 1.0e9 => Ok(Some(Duration::from_secs_f64(s))),
        Some(_) => Err(invalid("check_every must be a positive number of seconds, or None")),
    }
}

// ---------------------------------------------------------------------------
// a listing
// ---------------------------------------------------------------------------

/// A folder as rows. What it shows changes only inside `poll()` and
/// `sort()`: between two calls the same index is the same row.
#[pyclass(frozen, module = "connav._core")]
pub struct Listing {
    pub(crate) inner: listing::Listing,
}

#[pymethods]
impl Listing {
    /// The id the event `("listing", id)` carries.
    #[getter]
    fn id(&self) -> u64 {
        self.inner.id()
    }

    #[getter]
    fn location<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        text_out(py, &self.inner.location().to_text())
    }

    /// Grows with every change a caller can see.
    #[getter]
    fn gen(&self) -> u64 {
        self.inner.gen()
    }

    /// Grows whenever an index may mean another file than before.
    #[getter]
    fn epoch(&self) -> u64 {
        self.inner.epoch()
    }

    /// True from the start of a scan until a `poll()` has shown its end.
    #[getter]
    fn loading(&self) -> bool {
        self.inner.loading()
    }

    /// True while anything is on its way to this listing.
    #[getter]
    fn busy(&self) -> bool {
        self.inner.busy()
    }

    /// Gives the listing other links it may pass, in the place of those it
    /// had (`away` of `Engine.listing`). They hold from the next scan and
    /// the next look on; `refresh()` reads the folder now. Asks nobody.
    #[pyo3(signature = (away))]
    fn set_away(&self, away: Option<Bound<'_, PyAny>>) -> PyResult<()> {
        self.inner.set_away(away_in(away)?);
        Ok(())
    }

    /// The error of the last scan as `(code, errno, path, detail, message,
    /// link, reason)`, or None. `link`, `reason`: as in `EngineError`.
    #[getter]
    fn error<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyTuple>>> {
        let Some(e) = self.inner.error() else {
            return Ok(None);
        };
        let path = match &e.path {
            Some(p) => text_out(py, p)?,
            None => py.None().into_bound(py),
        };
        Ok(Some(PyTuple::new(
            py,
            [
                e.code.as_str().into_bound_py_any(py)?,
                e.errno.into_bound_py_any(py)?,
                path,
                e.detail.clone().into_bound_py_any(py)?,
                e.to_string().into_bound_py_any(py)?,
                link_out(py, e.link.as_ref())?,
                e.reason.into_bound_py_any(py)?,
            ],
        )?))
    }

    /// Seconds the last complete scan took.
    #[getter]
    fn seconds(&self) -> f64 {
        self.inner.seconds()
    }

    /// True when the column "ctime" is the creation time (Windows), False
    /// when it is the time of the last change of the entry.
    #[getter]
    fn ctime_is_birth(&self) -> bool {
        self.inner.ctime_is_birth()
    }

    /// Shows what the engine has ready. True when something changed.
    /// Without the interpreter lock: a small listing that arrives in another
    /// order than the one asked for is put in order here.
    fn poll(&self, py: Python<'_>) -> bool {
        py.detach(|| self.inner.poll())
    }

    /// The number of rows, ".." included.
    fn count(&self) -> usize {
        self.inner.count()
    }

    /// `(name, size, mtime, mode, flags)`, or None outside the rows.
    fn row<'py>(&self, py: Python<'py>, i: isize) -> PyResult<Option<Bound<'py, PyTuple>>> {
        if i < 0 {
            return Ok(None);
        }
        match self.inner.row(i as usize) {
            Some(r) => Ok(Some(row_out(py, &r)?)),
            None => Ok(None),
        }
    }

    /// The rows `lo .. hi-1` that exist.
    fn rows<'py>(&self, py: Python<'py>, lo: isize, hi: isize) -> PyResult<Vec<Bound<'py, PyTuple>>> {
        let rows = self.inner.rows(lo.max(0) as usize, hi.max(0) as usize);
        rows.iter().map(|r| row_out(py, r)).collect()
    }

    /// Notes the window the caller shows (every row is in memory here; a
    /// provider that loads by windows would load it).
    fn want(&self, first: isize, n: isize) {
        self.inner.want(first.max(0) as u64, n.max(0) as u64);
    }

    fn sort_keys(&self) -> Vec<&'static str> {
        SORT_KEYS.to_vec()
    }

    /// Asks for an order. True when it is in effect on return; False when
    /// it was in effect already, or when an engine thread sorts and a
    /// later `poll()` shows the result (`epoch` tells).
    #[pyo3(signature = (key, descending=false, dirs_first=true))]
    fn sort(&self, py: Python<'_>, key: &str, descending: bool, dirs_first: bool) -> PyResult<bool> {
        let Some(key) = SortKey::parse(key) else {
            return Err(invalid(format!("no sort key {key:?}")));
        };
        // a small listing is sorted in this call, a large one on an engine
        // thread: neither holds the interpreter lock
        Ok(py.detach(|| self.inner.sort(Order { key, descending, dirs_first })))
    }

    /// The sizes the caller counted for rows that have none (folders), a
    /// dict of the name and the bytes, in the place of those given before.
    /// The order "size" goes by them; the rows, the totals and every other
    /// order do not change. A name no row has does nothing, and nothing is
    /// looked up. The answer is that of `sort`.
    #[pyo3(signature = (sizes))]
    fn set_sizes(&self, py: Python<'_>, sizes: HashMap<OsString, u64>) -> bool {
        py.detach(|| self.inner.set_sizes(sizes.into_iter().map(|(name, n)| (text_in(name), n)).collect()))
    }

    /// `((key, descending, dirs_first) asked for, (...) in effect)`.
    #[allow(clippy::type_complexity)]
    fn order(&self) -> ((&'static str, bool, bool), (&'static str, bool, bool)) {
        let (asked, shown) = self.inner.orders();
        (order_out(asked), order_out(shown))
    }

    /// Reads the folder again; the result comes with `poll()`.
    fn refresh(&self) {
        self.inner.refresh();
    }

    /// The whole filter the next `refresh()` uses; `facts` as for
    /// `Engine.listing`.
    #[pyo3(signature = (hidden, mask=None, *, facts=None))]
    fn set_filter(&self, hidden: bool, mask: Option<OsString>, facts: Option<Bound<'_, PyDict>>) -> PyResult<()> {
        self.inner.set_filter(hidden, mask.map(text_in), facts_in(facts)?).map_err(raise)
    }

    /// The `facts` of the filter: only those that are asked for.
    fn facts<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for (key, value) in self.inner.filter().2.facts() {
            out.set_item(key, value)?;
        }
        Ok(out)
    }

    /// `(hidden, mask)` of the filter.
    fn filter<'py>(&self, py: Python<'py>) -> PyResult<(bool, Option<Bound<'py, PyAny>>)> {
        let (hidden, mask, _) = self.inner.filter();
        let mask = match &mask {
            Some(m) => Some(text_out(py, m)?),
            None => None,
        };
        Ok((hidden, mask))
    }

    #[pyo3(signature = (seconds))]
    fn set_check_every(&self, seconds: Option<f64>) -> PyResult<()> {
        self.inner.set_check_every(seconds_in(seconds)?);
        Ok(())
    }

    /// Stops the scan and every later look at the folder. The rows stay.
    fn close(&self) {
        self.inner.close();
    }

    /// The index of the row called `name`; None when the listing is
    /// complete and has no such row; -1 while that is not known yet.
    fn index_of(&self, name: OsString) -> Option<i64> {
        found_out(self.inner.index_of(&text_in(name)))
    }

    /// The first row from `start` on (backwards when `forward` is False),
    /// wrapping, whose name starts with `prefix` in any case; None and -1
    /// as for `index_of`. Never the ".." row.
    #[pyo3(signature = (prefix, start=0, forward=true))]
    fn find_prefix(&self, prefix: OsString, start: i64, forward: bool) -> Option<i64> {
        found_out(self.inner.find_prefix(&text_in(prefix), start, forward))
    }

    /// The names the Far mask selects, folders included, without "..", in
    /// row order; None while the folder is being read.
    #[pyo3(signature = (mask, case=false))]
    fn names_matching<'py>(&self, py: Python<'py>, mask: OsString, case: bool) -> PyResult<Option<Vec<Bound<'py, PyAny>>>> {
        let mask = Mask::parse(&text_in(mask), case).map_err(raise)?;
        let Some(names) = py.detach(|| self.inner.names_matching(&mask)) else {
            return Ok(None);
        };
        Ok(Some(names.iter().map(|n| text_out(py, n)).collect::<PyResult<_>>()?))
    }

    /// `(files, folders, bytes)` of the rows without "..".
    fn totals(&self) -> (u64, u64, u128) {
        self.inner.totals()
    }

    /// The extra columns: `(key, kind, sort key or None, width or None)`.
    #[allow(clippy::type_complexity)]
    fn columns(&self) -> Vec<(&'static str, &'static str, Option<&'static str>, Option<u32>)> {
        self.inner.columns().iter().map(|c| (c.key, c.kind, c.sort, c.width)).collect()
    }

    /// The value of an extra column: a `str`, an `int`, a `float` (a time
    /// in seconds), "" for a cell that stays empty, None for one that is
    /// not known (yet).
    fn cell<'py>(&self, py: Python<'py>, i: isize, column: &str) -> PyResult<Bound<'py, PyAny>> {
        if i < 0 {
            return Ok(py.None().into_bound(py));
        }
        match self.inner.cell(i as usize, column) {
            Cell::Unknown => Ok(py.None().into_bound(py)),
            Cell::Empty => "".into_bound_py_any(py),
            Cell::Text(t) => text_out(py, &t),
            Cell::Int(v) => v.into_bound_py_any(py),
            Cell::Float(v) => v.into_bound_py_any(py),
        }
    }

    /// The rights of the account that is logged in for row `i`, as
    /// `Engine.people` has them. None: the entry is on no server, or they are
    /// not known, or not yet (`gen` moves when they come).
    fn rights(&self, i: isize) -> Option<(&'static str, u32)> {
        self.inner.rights(usize::try_from(i).ok()?).map(|r| (r.class.as_str(), r.bits))
    }
}

// ---------------------------------------------------------------------------
// a reader
// ---------------------------------------------------------------------------

/// A file open for a viewer. `read` may be called from any thread; two
/// reads at the same time take turns.
#[pyclass(frozen, module = "connav._core")]
pub struct Reader {
    inner: Mutex<Option<Box<dyn CoreReader>>>,
    size: Mutex<Option<u64>>,
}

/// See `Reader::facts`.
type PeopleOut<'py> = (Option<Bound<'py, PyAny>>, Option<Bound<'py, PyAny>>, Option<(&'static str, u32)>);
type Facts = (Option<u64>, Option<u64>, Option<u64>, Option<i128>, Option<i128>, Option<i128>);

fn held<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    connav_core::events::lock(m)
}

#[pymethods]
impl Reader {
    /// The length in bytes as it was at the open or the last `refresh()`;
    /// None when the provider cannot tell.
    #[getter]
    fn size(&self) -> Option<u64> {
        *held(&self.size)
    }

    #[getter]
    fn closed(&self) -> bool {
        held(&self.inner).is_none()
    }

    /// Up to `n` bytes from `offset`: fewer at the end of the file, none
    /// behind it. Waits for the provider, without the interpreter lock.
    fn read<'py>(&self, py: Python<'py>, #[pyo3(from_py_with = number)] offset: u64, #[pyo3(from_py_with = number)] n: usize) -> PyResult<Bound<'py, PyBytes>> {
        if n > MAX_READ {
            return Err(invalid(format!("one read is at most {MAX_READ} bytes")));
        }
        let data = py.detach(|| -> Result<Vec<u8>, Error> {
            let mut guard = held(&self.inner);
            let Some(reader) = guard.as_mut() else {
                return Err(Error::new(Code::Closed));
            };
            let mut buf = vec![0u8; n];
            let got = reader.read_at(offset, &mut buf)?;
            buf.truncate(got);
            Ok(buf)
        });
        Ok(PyBytes::new(py, &data.map_err(raise)?))
    }

    /// Asks the provider for the length again and returns it.
    fn refresh(&self, py: Python<'_>) -> PyResult<Option<u64>> {
        let size = py.detach(|| -> Result<Option<u64>, Error> {
            let mut guard = held(&self.inner);
            match guard.as_mut() {
                Some(reader) => reader.refresh(),
                None => Err(Error::new(Code::Closed)),
            }
        });
        let size = size.map_err(raise)?;
        *held(&self.size) = size;
        Ok(size)
    }

    /// What the file was that the last `read` or `refresh` (or the open) had
    /// open, asked through its open handle, so it is the file the bytes came
    /// from, whatever has the name now: `(dev, ino, size, mtime_ns, ctime_ns,
    /// change_ns)`, each as in the row of `Engine.stat`, or None where it is
    /// not kept. None: the last call opened no file, the provider cannot
    /// tell, or the reader is closed. The size and the times are those after
    /// the read. For a member of an archive they are the member's. The first
    /// four are what the option `replaces` of a copy takes. Asks nothing;
    /// waits for a read that is under way.
    ///
    /// The tuple as it is, is refused there: in the place of `ctime_ns` that
    /// option has the text of a link. `replaces_facts` in `core/jobs.py` makes
    /// the one of the other.
    fn facts(&self, py: Python<'_>) -> Option<Facts> {
        let st = py.detach(|| held(&self.inner).as_ref().and_then(|reader| reader.stat()))?;
        Some((st.dev, st.ino, st.size, st.mtime_ns, st.ctime_ns, st.change_ns))
    }

    /// Gives up the reader. Every later `read` fails with `closed`. Waits
    /// for a read that is under way.
    fn close(&self, py: Python<'_>) {
        py.detach(|| drop(held(&self.inner).take()));
    }
}

// ---------------------------------------------------------------------------
// locations and masks
// ---------------------------------------------------------------------------

/// The normal form of a location text (see `connav_core::location`): what
/// every other call takes and gives.
#[pyfunction]
fn loc_parse<'py>(py: Python<'py>, text: OsString) -> PyResult<Bound<'py, PyAny>> {
    text_out(py, &location_in(text)?.to_text())
}

/// The location of a local path (`C:\dir`, `/dir`).
#[pyfunction]
fn loc_local<'py>(py: Python<'py>, path: OsString) -> PyResult<Bound<'py, PyAny>> {
    text_out(py, &Location::local(&text_in(path)).map_err(raise)?.to_text())
}

/// What the user typed, read against the folder `base`: a full location, an
/// absolute path, or a path relative to `base`.
#[pyfunction]
fn loc_resolve<'py>(py: Python<'py>, base: OsString, text: OsString) -> PyResult<Bound<'py, PyAny>> {
    let base = location_in(base)?;
    text_out(py, &base.resolve(&text_in(text)).map_err(raise)?.to_text())
}

/// The folder a location is in, or None at a root.
#[pyfunction]
fn loc_parent<'py>(py: Python<'py>, location: OsString) -> PyResult<Option<Bound<'py, PyAny>>> {
    match location_in(location)?.parent() {
        Some(p) => Ok(Some(text_out(py, &p.to_text())?)),
        None => Ok(None),
    }
}

/// The entry `name` of the folder `location`.
#[pyfunction]
fn loc_join<'py>(py: Python<'py>, location: OsString, name: OsString) -> PyResult<Bound<'py, PyAny>> {
    let joined = location_in(location)?.join(&text_in(name)).map_err(raise)?;
    text_out(py, &joined.to_text())
}

/// The last name of a location; "" at a root.
#[pyfunction]
fn loc_name<'py>(py: Python<'py>, location: OsString) -> PyResult<Bound<'py, PyAny>> {
    text_out(py, &location_in(location)?.name())
}

/// The root a location is under.
#[pyfunction]
fn loc_root<'py>(py: Python<'py>, location: OsString) -> PyResult<Bound<'py, PyAny>> {
    text_out(py, &location_in(location)?.root().to_text())
}

#[pyfunction]
fn loc_is_root(location: OsString) -> PyResult<bool> {
    Ok(location_in(location)?.is_root())
}

/// The provider's scheme: "file" for this machine's files.
#[pyfunction]
fn loc_scheme(location: OsString) -> PyResult<String> {
    Ok(location_in(location)?.scheme)
}

/// The path of a local location, for a call of the operating system; None
/// for a location of another provider.
#[pyfunction]
fn loc_path<'py>(py: Python<'py>, location: OsString) -> PyResult<Option<Bound<'py, PyAny>>> {
    let location = location_in(location)?;
    if location.is_local() {
        Ok(Some(text_out(py, &location.path)?))
    } else {
        Ok(None)
    }
}

/// Does the Far mask select the name? `EngineError` (`invalid-mask`) for a
/// mask that cannot be read, (`limit`) for one that is too long. The last 16
/// masks are kept, so that one call for each name does not read the mask each
/// time.
#[pyfunction]
#[pyo3(signature = (mask, name, case=false))]
fn mask_match(mask: OsString, name: OsString, case: bool) -> PyResult<bool> {
    let mask = Mask::read(&text_in(mask), case).map_err(raise)?;
    Ok(mask.matches(&text_in(name)))
}

/// Those of `names` that the Far mask selects, in their order: `mask_match`
/// for many names in one call. Releases the interpreter lock.
#[pyfunction]
#[pyo3(signature = (mask, names, case=false))]
fn mask_match_many<'py>(py: Python<'py>, mask: OsString, names: Bound<'py, PyAny>, case: bool) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let mask = Mask::read(&text_in(mask), case).map_err(raise)?;
    let names = names_in(&names)?;
    let found = py.detach(|| names.into_iter().map(text_in).filter(|name| mask.matches(name)).collect::<Vec<Text>>());
    list_out(py, &found, |name| text_out(py, name))
}

/// The lower-case form the engine sorts by; equal to `str.lower()`.
#[pyfunction]
fn lower<'py>(py: Python<'py>, text: OsString) -> PyResult<Bound<'py, PyAny>> {
    text_out(py, &text_in(text).lower())
}

/// A text that somebody else wrote (the name of an entry or of a member of an
/// archive, the text of a link, a path in an error or a log line, the name of
/// an account), to be drawn: one line, `cells` cells wide at the most, with
/// `?` for every character that nobody can see, that turns the direction of
/// the text or that is no character, and an ellipsis at the end when there was
/// more. Not to be given back to the engine. The same cleaning as that of the
/// `detail` of `file_info`.
#[pyfunction]
#[pyo3(signature = (text, cells=200))]
fn shown(text: &Bound<'_, PyString>, #[pyo3(from_py_with = number)] cells: usize) -> PyResult<String> {
    let text = match text.to_str() {
        Ok(text) => Text::from(text),
        // (a name with a surrogate; no file system encoding has a say here)
        Err(_) => {
            let bytes: Vec<u8> = text.call_method1("encode", ("utf-32-le", "surrogatepass"))?.extract()?;
            Text::from_code_points(bytes.chunks_exact(4).map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]])))
        }
    };
    Ok(connav_core::sniff::shown(&text, cells))
}

#[pymodule(name = "_core", gil_used = true)]
fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ENGINE_ABI", connav_core::ENGINE_ABI)?;
    // Cargo writes a pre-release as 1.2.0-beta.1, the Python package as 1.2.0b1.
    let version = env!("CARGO_PKG_VERSION").replace("-alpha.", "a").replace("-beta.", "b").replace("-rc.", "rc");
    m.add("__version__", version)?;
    // what a call raises when the engine panics
    m.add("PanicException", m.py().get_type::<pyo3::panic::PanicException>())?;
    m.add_class::<EngineError>()?;
    m.add_class::<Engine>()?;
    m.add_class::<Listing>()?;
    m.add_class::<Reader>()?;
    m.add_function(wrap_pyfunction!(loc_parse, m)?)?;
    m.add_function(wrap_pyfunction!(loc_local, m)?)?;
    m.add_function(wrap_pyfunction!(loc_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(loc_parent, m)?)?;
    m.add_function(wrap_pyfunction!(loc_join, m)?)?;
    m.add_function(wrap_pyfunction!(loc_name, m)?)?;
    m.add_function(wrap_pyfunction!(loc_root, m)?)?;
    m.add_function(wrap_pyfunction!(loc_is_root, m)?)?;
    m.add_function(wrap_pyfunction!(loc_scheme, m)?)?;
    m.add_function(wrap_pyfunction!(loc_path, m)?)?;
    m.add_function(wrap_pyfunction!(mask_match, m)?)?;
    m.add_function(wrap_pyfunction!(mask_match_many, m)?)?;
    m.add_function(wrap_pyfunction!(lower, m)?)?;
    m.add_function(wrap_pyfunction!(shown, m)?)?;
    jobs::register(m)?;
    ops::register(m)?;
    trash::register(m)?;
    archive::register(m)?;
    find::register(m)?;
    rename::register(m)?;
    temp::register(m)?;
    compare::register(m)?;
    attrs::register(m)?;
    secrets::register(m)?;
    sftp::register(m)?;
    ftp::register(m)?;
    sshproc::register(m)?;
    remotesh::register(m)?;
    Ok(())
}

//! `VtCore`: the Rust emulator (`conui_core::vt`) as a Python class with
//! the surface of `console_ui.vt.Vt` (conmux plan, U5.2).
//!
//! `console_ui/vt_core.py` subclasses it and adds what is easier said in
//! Python: the `Modes` object and the snapshot format (written and read by
//! the Python emulator's own code, so a snapshot is the same thing whoever
//! made it). Rows leave as the data contract has them: `[glyphs, styles,
//! gen]` with a list of `str` and an `array('I')`; they are copies, made
//! when asked for.
//!
//! `feed` parses with the GIL released. What the emulator needs from
//! Python meanwhile (a character's Unicode properties the first time it is
//! seen, zlib for a history block, the spill hook) takes the GIL for that
//! call only.
//!
//! A panic in a call (a bug of the emulator) leaves the process alive: the
//! release profile unwinds, and PyO3 catches the panic where the call
//! entered Rust and raises `PanicException` (pyo3 0.30.1,
//! `src/impl_/trampoline.rs`: `trampoline` runs every `#[pymethods]` body
//! in `std::panic::catch_unwind`; `Python::detach` takes the GIL back when
//! its closure unwinds, `src/marker.rs`). The emulator may be half
//! changed then. So every method starts with `watch`: its guard marks the
//! pane as failed when it is dropped by a panic, and a failed pane raises
//! `RuntimeError` from every later call. Nothing here catches a panic.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use conui_core::vt::{self as cv, Glyph, Host, Last, Pend, Row, Vt, Warm, CONT};
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyList, PySlice, PyString, PyTuple};

use crate::oracle;

type Obj<'py> = Bound<'py, PyAny>;

/// A `str` of code points (a lone surrogate included).
fn pystr<'py>(py: Python<'py>, s: &[u32]) -> Obj<'py> {
    unsafe {
        Bound::from_owned_ptr(
            py,
            ffi::PyUnicode_FromKindAndData(4, s.as_ptr() as *const _, s.len() as ffi::Py_ssize_t),
        )
    }
}

/// The code points of a `str`.
fn cps_of(o: &Obj<'_>) -> PyResult<Vec<u32>> {
    let s = o.cast::<PyString>()?;
    unsafe {
        let p = s.as_ptr();
        let n = ffi::PyUnicode_GET_LENGTH(p) as usize;
        let data = ffi::PyUnicode_DATA(p) as *const u8;
        Ok(match ffi::PyUnicode_KIND(p) {
            1 => std::slice::from_raw_parts(data, n).iter().map(|&c| c as u32).collect(),
            2 => std::slice::from_raw_parts(data as *const u16, n).iter().map(|&c| c as u32).collect(),
            _ => std::slice::from_raw_parts(data as *const u32, n).to_vec(),
        })
    }
}

/// A whole number argument as the Python class takes it: `int(x)`, and a
/// number past what a pane can count (2**62) is that bound, where Python
/// would go on with the big number to the same end (a size is clamped, a
/// line past the last one is past the last one).
fn num(o: &Obj<'_>) -> PyResult<i64> {
    const BIG: i64 = 1 << 62;
    if let Ok(v) = o.extract::<i64>() {
        return Ok(v.clamp(-BIG, BIG));
    }
    let n = o.py().get_type::<pyo3::types::PyInt>().call1((o,))?;
    match n.extract::<i64>() {
        Ok(v) => Ok(v.clamp(-BIG, BIG)),
        Err(_) => Ok(if n.lt(0)? { -BIG } else { BIG }),
    }
}

fn arg(o: &Option<Obj<'_>>, default: i64) -> PyResult<i64> {
    match o {
        Some(o) => num(o),
        None => Ok(default),
    }
}

fn opt(o: &Option<Obj<'_>>) -> PyResult<Option<i64>> {
    match o {
        Some(o) if !o.is_none() => Ok(Some(num(o)?)),
        _ => Ok(None),
    }
}

fn ne_bytes(v: &[u32]) -> &[u8] {
    unsafe { std::slice::from_raw_parts(v.as_ptr() as *const u8, v.len() * 4) }
}

fn from_ne(b: &[u8]) -> Vec<u32> {
    b.chunks_exact(4).map(|c| u32::from_ne_bytes([c[0], c[1], c[2], c[3]])).collect()
}

struct Mods {
    array: Py<PyAny>,
    tc: &'static str,
    zlib: Py<PyAny>,
    /// `console_ui.vt_history.LEVEL`: the zlib level of a history block.
    level: i32,
    base64: Py<PyAny>,
    ascii: Vec<Py<PyAny>>,
}

static MODS: PyOnceLock<Mods> = PyOnceLock::new();

fn mods(py: Python<'_>) -> PyResult<&Mods> {
    MODS.get_or_try_init(py, || {
        let array = py.import("array")?.getattr("array")?;
        let tc = if array.call1(("I",))?.getattr("itemsize")?.extract::<usize>()? == 4 { "I" } else { "L" };
        let ascii = (0u32..128).map(|c| pystr(py, &[c]).unbind()).collect();
        // The level the Python emulator uses (it depends on the zlib of the
        // interpreter); 1 when the module is not there.
        let level = py
            .import("console_ui.vt_history")
            .and_then(|m| m.getattr("LEVEL"))
            .and_then(|v| v.extract::<i32>())
            .unwrap_or(1);
        Ok(Mods {
            array: array.unbind(),
            tc,
            zlib: py.import("zlib")?.into_any().unbind(),
            level,
            base64: py.import("base64")?.into_any().unbind(),
            ascii,
        })
    })
}

/// The Python side of what the emulator asks for. Every call takes the
/// GIL itself, so it works inside `detach` and outside.
struct PyHost {
    spill: Option<Py<PyAny>>,
    compress: Option<Py<PyAny>>,
    answers: Vec<(u64, Option<Vec<u8>>)>,
}

/// An `on_compress` callback that is running on this thread: the tokens it
/// may answer and the answers it gave. The pane is borrowed while its
/// callback runs, so `compressed` called from inside leaves the answer
/// here and the emulator takes it when the callback returns.
struct Frame {
    pending: Vec<u64>,
    answers: Vec<(u64, Option<Vec<u8>>)>,
}

thread_local! {
    static FRAMES: std::cell::RefCell<Vec<Frame>> = const { std::cell::RefCell::new(Vec::new()) };
}

impl Host for PyHost {
    fn props(&mut self, cp: u32) -> u8 {
        match char::from_u32(cp) {
            Some(c) => oracle::props_bits(c),
            None => 0,
        }
    }
    fn deflate(&mut self, raw: &[u8]) -> Vec<u8> {
        Python::attach(|py| -> PyResult<Vec<u8>> {
            let m = mods(py)?;
            let z = m.zlib.bind(py).call_method1("compress", (PyBytes::new(py, raw), m.level))?;
            Ok(z.cast::<PyBytes>()?.as_bytes().to_vec())
        })
        .unwrap_or_default()
    }
    fn inflate(&mut self, z: &[u8], max: usize) -> Result<(Vec<u8>, bool), String> {
        Python::attach(|py| -> PyResult<(Vec<u8>, bool)> {
            let d = mods(py)?.zlib.bind(py).call_method0("decompressobj")?;
            let out = d.call_method1("decompress", (PyBytes::new(py, z), max))?;
            let whole = d.getattr("eof")?.is_truthy()? && !d.getattr("unconsumed_tail")?.is_truthy()?;
            Ok((out.cast::<PyBytes>()?.as_bytes().to_vec(), whole))
        })
        .map_err(|e| e.to_string())
    }
    fn b64decode(&mut self, text: &[u32]) -> Option<Vec<u8>> {
        Python::attach(|py| -> PyResult<Vec<u8>> {
            let data = pystr(py, text).call_method1("encode", ("ascii", "replace"))?;
            let kw = PyDict::new(py);
            kw.set_item("validate", true)?;
            let raw = mods(py)?.base64.bind(py).call_method("b64decode", (data,), Some(&kw))?;
            Ok(raw.cast::<PyBytes>()?.as_bytes().to_vec())
        })
        .ok()
    }
    fn digits(&mut self, text: &[u32]) -> Option<u64> {
        Python::attach(|py| -> PyResult<Option<u64>> {
            let s = pystr(py, text);
            if !s.call_method0("isdigit")?.is_truthy()? {
                return Ok(None);
            }
            Ok(Some(py.get_type::<pyo3::types::PyInt>().call1((s,))?.extract::<u64>()?))
        })
        .ok()
        .flatten()
    }
    fn spill(&mut self, first: i64, rows: u32, block: &[u8]) -> bool {
        let Some(cb) = &self.spill else { return true };
        Python::attach(|py| cb.call1(py, (first, rows, PyBytes::new(py, block))).is_ok())
    }
    fn compress_out(&mut self, token: u64, block: &[u8], pending: &[u64]) -> bool {
        let Some(cb) = &self.compress else { return false };
        FRAMES.with(|f| f.borrow_mut().push(Frame { pending: pending.to_vec(), answers: Vec::new() }));
        let ok = Python::attach(|py| cb.call1(py, (token, PyBytes::new(py, block))).is_ok());
        if let Some(frame) = FRAMES.with(|f| f.borrow_mut().pop()) {
            self.answers = frame.answers;
        }
        ok
    }
    fn answers(&mut self) -> Vec<(u64, Option<Vec<u8>>)> {
        std::mem::take(&mut self.answers)
    }
}

/// Glyphs as `str` objects: one object per glyph and call.
struct Glyphs<'py> {
    py: Python<'py>,
    ascii: &'py [Py<PyAny>],
    blank: Obj<'py>,
    empty: Obj<'py>,
    seen: HashMap<Glyph, Obj<'py>>,
}

impl<'py> Glyphs<'py> {
    fn new(py: Python<'py>) -> PyResult<Self> {
        let m = mods(py)?;
        Ok(Glyphs {
            py,
            ascii: &m.ascii,
            blank: m.ascii[0x20].bind(py).clone(),
            empty: PyString::new(py, "").into_any(),
            seen: HashMap::new(),
        })
    }
    fn get(&mut self, vt: &Vt, g: Glyph) -> Obj<'py> {
        if g == CONT {
            return self.empty.clone();
        }
        if g < 128 {
            return self.ascii[g as usize].bind(self.py).clone();
        }
        let py = self.py;
        self.seen.entry(g).or_insert_with(|| pystr(py, &vt.clusters.text(g))).clone()
    }
    fn list(&mut self, vt: &Vt, g: &[Glyph]) -> PyResult<Bound<'py, PyList>> {
        PyList::new(self.py, g.iter().map(|&c| self.get(vt, c)))
    }
    /// `[glyphs, styles, gen]`
    fn row(&mut self, vt: &Vt, r: &Row) -> PyResult<Obj<'py>> {
        let py = self.py;
        let m = mods(py)?;
        let st = m.array.bind(py).call1((m.tc, PyBytes::new(py, ne_bytes(&r.s))))?;
        Ok(PyList::new(py, [self.list(vt, &r.g)?.into_any(), st, r.gen.into_pyobject(py)?.into_any()])?.into_any())
    }
}

fn style_tuple<'py>(py: Python<'py>, st: &cv::Style) -> PyResult<Obj<'py>> {
    Ok(PyTuple::new(py, st.iter())?.into_any())
}

fn verr(e: String) -> PyErr {
    PyValueError::new_err(e)
}

/// What a failed pane raises (`VtCore::watch`).
const FAILED: &str = "this pane's emulator failed in an earlier call (a panic in the native core); the pane cannot be used any more";

/// Alive for the length of one call into a pane. A panic that unwinds
/// through the call drops it while the thread is panicking: the pane is
/// marked as failed then (as `std::sync::Mutex` poisons itself).
struct Watch(Arc<AtomicBool>);

impl Drop for Watch {
    fn drop(&mut self) {
        if std::thread::panicking() {
            self.0.store(true, Ordering::Relaxed);
        }
    }
}

#[pyclass(subclass)]
pub struct VtCore {
    vt: Vt,
    /// a call into this pane ended in a panic: `vt` may be half changed
    failed: Arc<AtomicBool>,
    #[pyo3(get, set)]
    on_reply: Option<Py<PyAny>>,
    #[pyo3(get, set)]
    on_clipboard: Option<Py<PyAny>>,
    #[pyo3(get, set)]
    on_spill: Option<Py<PyAny>>,
    #[pyo3(get, set)]
    on_compress: Option<Py<PyAny>>,
    styles: Option<(i64, Py<PyList>)>,
    links: Option<(i64, Py<PyList>)>,
    /// the list `marks` gave out and the number of its first mark
    marks: Option<(u64, Py<PyList>)>,
    /// the same for `unknown_log`
    ulog: Option<(u64, Py<PyList>)>,
    /// what `blit` made of the styles it wrote
    blit: Option<BlitStyles>,
}

/// The colour and attribute objects of the styles `blit` has written, by
/// style id. They hold for one epoch (style ids are stable within it), one
/// palette object and one pair of default colours, all compared by
/// identity, as the `row` cache of the Python class keys on `id(palette)`.
struct BlitStyles {
    epoch: i64,
    palette: Option<Py<PyAny>>,
    fg: Py<PyAny>,
    bg: Py<PyAny>,
    styles: Vec<Option<[Py<PyAny>; 3]>>,
}

impl BlitStyles {
    fn fits(&self, epoch: i64, palette: Option<&Obj<'_>>, fg: &Obj<'_>, bg: &Obj<'_>) -> bool {
        self.epoch == epoch
            && self.palette.as_ref().map(|p| p.as_ptr()) == palette.map(|p| p.as_ptr())
            && self.fg.as_ptr() == fg.as_ptr()
            && self.bg.as_ptr() == bg.as_ptr()
    }
}

/// Bring a list the pane gave out up to date, in place: `items` are the
/// entries the emulator holds now, the last of `total` ever added. Those
/// that left go from the front of the list, the new ones are added, and
/// an entry that stays is the same object.
fn sync_list<'py, T>(
    py: Python<'py>,
    cache: &mut (u64, Py<PyList>),
    total: u64,
    items: &[T],
    make: impl Fn(&T) -> PyResult<Obj<'py>>,
) -> PyResult<()> {
    let l = cache.1.bind(py);
    let first = total - items.len() as u64;
    if first > cache.0 {
        let d = ((first - cache.0) as usize).min(l.len());
        l.as_sequence().del_slice(0, d)?;
        cache.0 = first;
    }
    let have = (cache.0 - first) as usize + l.len();
    for item in items.iter().skip(have) {
        l.append(make(item)?)?;
    }
    Ok(())
}

impl VtCore {
    /// The first line of every method: `RuntimeError` when an earlier call
    /// into this pane panicked, and otherwise the guard that marks the pane
    /// as failed if this call does.
    fn watch(&self) -> PyResult<Watch> {
        if self.failed.load(Ordering::Relaxed) {
            return Err(PyRuntimeError::new_err(FAILED));
        }
        Ok(Watch(self.failed.clone()))
    }

    /// The list `marks` gave out, up to date. (Users of the Python class
    /// find the marks they have not seen by `marks[i] is last_seen`.)
    fn sync_marks(&mut self, py: Python<'_>) -> PyResult<()> {
        if let Some(cache) = self.marks.as_mut() {
            sync_list(py, cache, self.vt.marks_total, &self.vt.marks, |(line, kind, arg)| {
                Ok((*line, pystr(py, &[*kind]), pystr(py, arg)).into_pyobject(py)?.into_any())
            })?;
        }
        if let Some(cache) = self.ulog.as_mut() {
            sync_list(py, cache, self.vt.unknown_total, &self.vt.unknown_log, |w| Ok(pystr(py, w)))?;
        }
        Ok(())
    }

    /// The lists somebody may hold are live, as the Python ones: marks,
    /// the log of unknown sequences, and the style and link tables until
    /// the next compaction.
    fn sync_held(&mut self, py: Python<'_>) -> PyResult<()> {
        self.sync_marks(py)?;
        if self.styles.is_some() {
            self.styles(py)?;
        }
        if self.links.is_some() {
            self.links(py)?;
        }
        Ok(())
    }

    fn host(&mut self, py: Python<'_>) -> PyHost {
        self.vt.reply_on = self.on_reply.is_some();
        self.vt.clip_on = self.on_clipboard.is_some();
        self.vt.spill_on = self.on_spill.is_some();
        self.vt.compress_on = self.on_compress.is_some();
        PyHost {
            spill: self.on_spill.as_ref().map(|f| f.clone_ref(py)),
            compress: self.on_compress.as_ref().map(|f| f.clone_ref(py)),
            answers: Vec::new(),
        }
    }

    fn rows_list<'py>(&self, py: Python<'py>, rows: &mut dyn Iterator<Item = &Row>) -> PyResult<Bound<'py, PyList>> {
        let mut gl = Glyphs::new(py)?;
        let out = PyList::empty(py);
        for r in rows {
            out.append(gl.row(&self.vt, r)?)?;
        }
        Ok(out)
    }

    fn wraps<'py>(py: Python<'py>, m: &std::collections::BTreeMap<i64, u32>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (k, w) in m {
            d.set_item(k, w)?;
        }
        Ok(d)
    }

    /// The row with Python's index `y` of the screen shown.
    fn row_at(&self, y: isize) -> PyResult<&Row> {
        let rows = self.vt.screen();
        let n = rows.len() as isize;
        let i = if y < 0 { y + n } else { y };
        if i < 0 || i >= n {
            return Err(PyIndexError::new_err("list index out of range"));
        }
        Ok(&rows[i as usize])
    }

    /// `(ch, fg, bg, at)` of a row in `Screen` vocabulary (`Vt.row`).
    #[allow(clippy::too_many_arguments)]
    fn view<'py>(
        &self,
        py: Python<'py>,
        gl: &mut Glyphs<'py>,
        cache: &mut HashMap<u32, (Obj<'py>, Obj<'py>, u32, bool)>,
        r: &Row,
        palette: Option<&Obj<'py>>,
        default_fg: Option<&Obj<'py>>,
        default_bg: Option<&Obj<'py>>,
        fill: bool,
    ) -> PyResult<[Bound<'py, PyList>; 4]> {
        let cols = self.vt.cols;
        let none = py.None().into_bound(py);
        let hex = |c: u32| -> PyResult<Obj<'py>> {
            if c == 0 {
                Ok(none.clone())
            } else if c & cv::COLOR_RGB != 0 {
                Ok(PyString::new(py, &format!("#{:06x}", c & 0xffffff)).into_any())
            } else {
                match palette {
                    Some(p) if p.is_truthy()? => p.get_item(c & 0xff),
                    _ => xterm_hex(py)?.get_item(c & 0xff),
                }
            }
        };
        let ch = gl.list(&self.vt, &r.g[..cols])?;
        if r.g.len() > cols && r.g[cols] == CONT {
            ch.set_item(cols - 1, gl.blank.clone())?;
        }
        let (fg, bg, at) = (PyList::empty(py), PyList::empty(py), PyList::empty(py));
        for (x, &sid) in r.s[..cols].iter().enumerate() {
            if !cache.contains_key(&sid) {
                let st = self.vt.styles[sid as usize];
                let mut f = hex(st[0])?;
                let b = hex(st[1])?;
                let mut hid = false;
                if st[2] & cv::HIDDEN != 0 {
                    if !b.is_none() {
                        f = b.clone();
                    } else if let Some(d) = default_bg.filter(|d| !d.is_none()) {
                        f = d.clone();
                    } else {
                        hid = true;
                    }
                }
                let mut b = b;
                if fill {
                    // a Screen wants a colour in every cell
                    if let (true, Some(d)) = (f.is_none(), default_fg) {
                        f = d.clone();
                    }
                    if let (true, Some(d)) = (b.is_none(), default_bg) {
                        b = d.clone();
                    }
                }
                cache.insert(sid, (f, b, st[2] & 0x7f, hid));
            }
            let e = &cache[&sid];
            fg.append(&e.0)?;
            bg.append(&e.1)?;
            at.append(e.2)?;
            if e.3 {
                ch.set_item(x, gl.blank.clone())?;
            }
        }
        Ok([ch, fg, bg, at])
    }
}

fn xterm_hex(py: Python<'_>) -> PyResult<Obj<'_>> {
    static HEX: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
    Ok(HEX.get_or_try_init(py, || Ok::<_, PyErr>(py.import("console_ui.vt")?.getattr("_XTERM_HEX")?.unbind()))?.bind(py).clone())
}

#[pymethods]
impl VtCore {
    #[new]
    #[pyo3(signature = (cols=None, rows=None, history_limit=None, history_bytes=None, warm_rows=None, on_spill=None, on_reply=None, on_clipboard=None, on_compress=None),
           text_signature = "(cols=80, rows=24, history_limit=10000, history_bytes=4194304, warm_rows=2000, on_spill=None, on_reply=None, on_clipboard=None, on_compress=None)")]
    #[allow(clippy::too_many_arguments)]
    fn new(
        cols: Option<Obj<'_>>,
        rows: Option<Obj<'_>>,
        history_limit: Option<Obj<'_>>,
        history_bytes: Option<Obj<'_>>,
        warm_rows: Option<Obj<'_>>,
        on_spill: Option<Py<PyAny>>,
        on_reply: Option<Py<PyAny>>,
        on_clipboard: Option<Py<PyAny>>,
        on_compress: Option<Py<PyAny>>,
    ) -> PyResult<Self> {
        Ok(VtCore {
            // (the defaults of the Python class; an explicit None is an
            // error there and here)
            vt: Vt::new(
                arg(&cols, 80)?,
                arg(&rows, 24)?,
                arg(&history_limit, 10000)?,
                arg(&history_bytes, 4 << 20)?,
                arg(&warm_rows, 2000)?,
            ),
            failed: Arc::new(AtomicBool::new(false)),
            on_reply,
            on_clipboard,
            on_spill,
            on_compress,
            styles: None,
            links: None,
            marks: None,
            ulog: None,
            blit: None,
        })
    }

    /// Take what the program wrote: `bytes` (UTF-8, cut anywhere) or `str`.
    /// The callbacks run at the end, when the pane is whole again and no
    /// longer borrowed: they may read it.
    fn feed(slf: &Bound<'_, Self>, data: &Obj<'_>) -> PyResult<()> {
        let py = slf.py();
        let (pend, on_reply, on_clipboard) = {
            let mut guard = slf.try_borrow_mut()?;
            let this = &mut *guard;
            let _w = this.watch()?;
            let mut host = this.host(py);
            let vt = &mut this.vt;
            if data.is_exact_instance_of::<PyString>() {
                let s = cps_of(data)?;
                py.detach(|| vt.feed_cps(&mut host, &s));
            } else {
                let owned;
                let b = if data.is_exact_instance_of::<PyBytes>() {
                    data.cast::<PyBytes>()?
                } else {
                    owned = py.get_type::<PyBytes>().call1((data,))?;
                    owned.cast::<PyBytes>()?
                };
                let bytes: &[u8] = b.as_bytes();
                py.detach(|| vt.feed(&mut host, bytes));
            }
            this.sync_held(py)?;
            if this.vt.pend.is_empty() {
                return Ok(());
            }
            (
                std::mem::take(&mut this.vt.pend),
                this.on_reply.as_ref().map(|f| f.clone_ref(py)),
                this.on_clipboard.as_ref().map(|f| f.clone_ref(py)),
            )
        };
        // in order; one that raises costs the rest of the list and nothing else
        for item in pend {
            match item {
                Pend::Reply(b) => {
                    if let Some(cb) = &on_reply {
                        cb.call1(py, (PyBytes::new(py, &b),))?;
                    }
                }
                Pend::Clip(sel, data) => {
                    if let Some(cb) = &on_clipboard {
                        cb.call1(py, (pystr(py, &sel), PyBytes::new(py, &data)))?;
                    }
                }
            }
        }
        Ok(())
    }

    /// True after a call into this pane ended in a panic of the native
    /// core. Every other method and property of the emulator raises
    /// `RuntimeError` then; this one never raises.
    #[getter]
    fn failed(&self) -> bool {
        self.failed.load(Ordering::Relaxed)
    }

    /// For the tests of the panic policy (tests/test_core_panic.py): a
    /// panic on demand inside a call into this pane, as a bug of the
    /// emulator would be one. `how` is "panic" (a plain `panic!`),
    /// "detached" (with the GIL released, as `feed` parses), "index" (an
    /// index past the end of a vector) or "overflow" (an addition that
    /// overflows: it panics in a build with overflow checks; without them
    /// it wraps and the call returns False).
    fn _panic(&mut self, py: Python<'_>, how: &str) -> PyResult<bool> {
        let _w = self.watch()?;
        let n = std::hint::black_box(self.vt.cols);
        match how {
            "panic" => panic!("a panic asked for by VtCore._panic"),
            "detached" => Ok(py.detach(|| -> bool { panic!("a panic asked for by VtCore._panic, detached") })),
            "index" => {
                let v: Vec<usize> = vec![0; n];
                Ok(v[std::hint::black_box(n)] == 1)
            }
            "overflow" => {
                let big = std::hint::black_box(usize::MAX - 1) + std::hint::black_box(n + 1);
                Ok(std::hint::black_box(big) == usize::MAX)
            }
            _ => Err(PyValueError::new_err("_panic: how is panic, detached, index or overflow")),
        }
    }

    fn resize(&mut self, cols: &Obj<'_>, rows: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.resize(num(cols)?, num(rows)?);
        Ok(())
    }

    #[getter]
    fn cols(&self) -> PyResult<usize> {
        let _w = self.watch()?;
        Ok(self.vt.cols)
    }
    #[getter]
    fn rows(&self) -> PyResult<usize> {
        let _w = self.watch()?;
        Ok(self.vt.rows)
    }
    #[getter]
    fn gen(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.gen)
    }
    #[getter]
    fn top(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.top)
    }
    #[getter]
    fn epoch(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.epoch)
    }
    #[getter]
    fn cx(&self) -> PyResult<usize> {
        let _w = self.watch()?;
        Ok(self.vt.cx)
    }
    #[getter]
    fn cy(&self) -> PyResult<usize> {
        let _w = self.watch()?;
        Ok(self.vt.cy)
    }
    #[getter]
    fn get_bells(&self) -> PyResult<u64> {
        let _w = self.watch()?;
        Ok(self.vt.bells)
    }
    #[getter]
    fn get_unknown(&self) -> PyResult<u64> {
        let _w = self.watch()?;
        Ok(self.vt.unknown)
    }
    // (title, cwd, bells and unknown are plain attributes of the Python
    // class and are assigned by its users: conmux names the pane of a
    // file manager through `vt.title`. As there, the generation stays.)
    #[setter]
    fn set_bells(&mut self, v: u64) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.bells = v;
        Ok(())
    }
    #[setter]
    fn set_unknown(&mut self, v: u64) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.unknown = v;
        Ok(())
    }
    #[setter]
    fn set_title(&mut self, v: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.title = cps_of(v)?;
        Ok(())
    }
    #[setter]
    fn set_cwd(&mut self, v: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.cwd = cps_of(v)?;
        Ok(())
    }
    #[getter]
    fn spill_errors(&self) -> PyResult<u64> {
        let _w = self.watch()?;
        Ok(self.vt.spill_errors)
    }
    #[getter]
    fn compress_errors(&self) -> PyResult<u64> {
        let _w = self.watch()?;
        Ok(self.vt.compress_errors)
    }

    /// The answer to `on_compress(token, raw)`: `block` is
    /// `vt_history.compress_block(raw)`, or None (the caller gave up: the
    /// emulator compresses the block itself). Call it on the thread that
    /// feeds the pane. True when the block took its compressed form; False
    /// when it had left the history in the meantime, or the token is not
    /// one of this pane's: the answer is dropped.
    fn compressed(slf: &Bound<'_, Self>, token: &Obj<'_>, block: Option<&Obj<'_>>) -> PyResult<bool> {
        let py = slf.py();
        let Ok(token) = token.extract::<u64>() else { return Ok(false) };
        let data: Option<Vec<u8>> = match block {
            Some(b) if !b.is_none() => Some(py.get_type::<PyBytes>().call1((b,))?.cast::<PyBytes>()?.as_bytes().to_vec()),
            _ => None,
        };
        match slf.try_borrow_mut() {
            Ok(mut this) => {
                let _w = this.watch()?;
                let mut host = this.host(py);
                Ok(this.vt.compressed(&mut host, token, data.as_deref()))
            }
            Err(e) => {
                // called from inside this pane's on_compress: the answer
                // waits until the callback returns
                FRAMES.with(|f| {
                    let mut f = f.borrow_mut();
                    let Some(frame) = f.last_mut() else { return Err(e.into()) };
                    match frame.pending.iter().position(|&t| t == token) {
                        Some(k) => {
                            frame.pending.remove(k);
                            frame.answers.push((token, data));
                            Ok(true)
                        }
                        None => Ok(false),
                    }
                })
            }
        }
    }
    #[getter]
    fn get_history_limit(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.history_limit)
    }
    #[getter]
    fn get_history_bytes(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.history_bytes)
    }
    #[getter]
    fn get_warm_rows(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.warm_rows)
    }
    // (plain attributes in the Python class: setting one changes the number
    // and nothing else until `set_history`, `housekeep` or a feed reads it)
    #[setter]
    fn set_history_limit(&mut self, v: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.history_limit = num(v)?;
        Ok(())
    }
    #[setter]
    fn set_history_bytes(&mut self, v: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.history_bytes = num(v)?;
        Ok(())
    }
    #[setter]
    fn set_warm_rows(&mut self, v: &Obj<'_>) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.warm_rows = num(v)?;
        Ok(())
    }
    #[getter]
    fn history_first(&self) -> PyResult<i64> {
        let _w = self.watch()?;
        Ok(self.vt.history_first())
    }
    #[getter]
    fn get_bulk(&self) -> PyResult<bool> {
        let _w = self.watch()?;
        Ok(self.vt.bulk)
    }
    #[setter]
    fn set_bulk(&mut self, v: bool) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.bulk = v;
        Ok(())
    }
    #[getter]
    fn get_narrow(&self) -> PyResult<bool> {
        let _w = self.watch()?;
        Ok(self.vt.narrow)
    }
    #[setter]
    fn set_narrow(&mut self, v: bool) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.narrow = v;
        Ok(())
    }
    #[getter]
    fn get_title<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        Ok(pystr(py, &self.vt.title))
    }
    #[getter]
    fn get_cwd<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        Ok(pystr(py, &self.vt.cwd))
    }
    /// OSC 133 marks: `(absolute line, kind, argument)`. One list for the
    /// life of the pane (until `restore`), changed in place, and a mark is
    /// one tuple object for as long as it is in it.
    #[getter]
    fn marks<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        if self.marks.is_none() {
            let first = self.vt.marks_total - self.vt.marks.len() as u64;
            self.marks = Some((first, PyList::empty(py).unbind()));
        }
        self.sync_marks(py)?;
        Ok(self.marks.as_ref().unwrap().1.bind(py).clone())
    }
    /// The last sequences the emulator did not know: one list, changed
    /// in place.
    #[getter]
    fn unknown_log<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        if self.ulog.is_none() {
            let first = self.vt.unknown_total - self.vt.unknown_log.len() as u64;
            self.ulog = Some((first, PyList::empty(py).unbind()));
        }
        self.sync_marks(py)?;
        Ok(self.ulog.as_ref().unwrap().1.bind(py).clone())
    }
    #[getter]
    fn get_default_fg(&self) -> PyResult<(u8, u8, u8)> {
        let _w = self.watch()?;
        Ok(self.vt.default_fg.into())
    }
    #[setter]
    fn set_default_fg(&mut self, v: (i64, i64, i64)) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.default_fg = [v.0 as u8, v.1 as u8, v.2 as u8];
        Ok(())
    }
    #[getter]
    fn get_default_bg(&self) -> PyResult<(u8, u8, u8)> {
        let _w = self.watch()?;
        Ok(self.vt.default_bg.into())
    }
    #[setter]
    fn set_default_bg(&mut self, v: (i64, i64, i64)) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.default_bg = [v.0 as u8, v.1 as u8, v.2 as u8];
        Ok(())
    }
    #[getter]
    fn get_cursor_color(&self) -> PyResult<(u8, u8, u8)> {
        let _w = self.watch()?;
        Ok(self.vt.cursor_color.into())
    }
    #[setter]
    fn set_cursor_color(&mut self, v: (i64, i64, i64)) -> PyResult<()> {
        let _w = self.watch()?;
        self.vt.cursor_color = [v.0 as u8, v.1 as u8, v.2 as u8];
        Ok(())
    }

    /// The style table: a list of `(fg, bg, attrs, ul, link)`. The same
    /// list object between two compactions, longer when styles were added.
    #[getter]
    fn styles<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let vt = &self.vt;
        if let Some((epoch, l)) = &self.styles {
            let l = l.bind(py);
            if *epoch == vt.epoch && l.len() <= vt.styles.len() {
                for st in &vt.styles[l.len()..] {
                    l.append(style_tuple(py, st)?)?;
                }
                return Ok(l.clone());
            }
        }
        let l = PyList::empty(py);
        for st in &vt.styles {
            l.append(style_tuple(py, st)?)?;
        }
        self.styles = Some((vt.epoch, l.clone().unbind()));
        Ok(l)
    }

    /// The link table: URLs, index = link id, entry 0 is "".
    #[getter]
    fn links<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let vt = &self.vt;
        if let Some((epoch, l)) = &self.links {
            let l = l.bind(py);
            if *epoch == vt.epoch && l.len() <= vt.links.len() {
                for u in &vt.links[l.len()..] {
                    l.append(pystr(py, u))?;
                }
                return Ok(l.clone());
            }
        }
        let l = PyList::new(py, vt.links.iter().map(|u| pystr(py, u)))?;
        self.links = Some((vt.epoch, l.clone().unbind()));
        Ok(l)
    }

    fn styles_since<'py>(&mut self, py: Python<'py>, n: isize) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        self.styles(py)?.as_any().get_item(PySlice::new(py, n, isize::MAX, 1))
    }

    fn links_since<'py>(&mut self, py: Python<'py>, n: isize) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        self.links(py)?.as_any().get_item(PySlice::new(py, n, isize::MAX, 1))
    }

    /// `[(y, row)]` for the visible rows written after generation `gen`.
    fn rows_since<'py>(&self, py: Python<'py>, gen: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let gen = num(gen)?;
        let mut gl = Glyphs::new(py)?;
        let out = PyList::empty(py);
        for (y, r) in self.vt.screen().iter().enumerate() {
            if r.gen > gen {
                out.append((y, gl.row(&self.vt, r)?))?;
            }
        }
        Ok(out)
    }

    /// Visible row `y` in `Screen` vocabulary: `(ch, fg, bg, at)`.
    #[pyo3(signature = (y, palette=None, default_bg=None))]
    fn row<'py>(&self, py: Python<'py>, y: isize, palette: Option<Obj<'py>>, default_bg: Option<Obj<'py>>) -> PyResult<Bound<'py, PyTuple>> {
        let _w = self.watch()?;
        let r = self.row_at(y)?;
        let mut gl = Glyphs::new(py)?;
        let v = self.view(py, &mut gl, &mut HashMap::new(), r, palette.as_ref(), None, default_bg.as_ref(), false)?;
        PyTuple::new(py, v)
    }

    /// `(line, generation)` of visible row `y`: the key and the stamp of
    /// the `row` cache (the line is negative on the alternate screen).
    fn _row_key(&self, y: isize) -> PyResult<(i64, i64)> {
        let _w = self.watch()?;
        let r = self.row_at(y)?;
        let n = self.vt.rows as isize;
        let y = (if y < 0 { y + n } else { y }) as i64;
        Ok((if self.vt.on_alt { -1 - y } else { self.vt.top + y }, r.gen))
    }

    /// Draw the pane into a `Screen` at `(x, y)` in one call: every row
    /// through `screen.cells`. `top` None: the screen shown; a number: the
    /// rows from that absolute line on (history and main screen; a line
    /// that is not in memory is drawn blank). `default_fg` / `default_bg`
    /// stand for the default colours (a `Screen` wants a colour per cell).
    #[pyo3(signature = (screen, x, y, top=None, palette=None, default_fg=None, default_bg=None))]
    #[allow(clippy::too_many_arguments)]
    fn blit_into<'py>(
        &mut self,
        py: Python<'py>,
        screen: &Obj<'py>,
        x: i64,
        y: i64,
        top: Option<i64>,
        palette: Option<Obj<'py>>,
        default_fg: Option<Obj<'py>>,
        default_bg: Option<Obj<'py>>,
    ) -> PyResult<()> {
        let _w = self.watch()?;
        let n = self.vt.rows;
        let (first, rows): (i64, Vec<Row>) = match top {
            None => (0, self.vt.screen().iter().cloned().collect()),
            Some(t) => {
                let mut host = self.host(py);
                let (a, rows) = self.vt.lines(&mut host, t, n as i64).map_err(verr)?;
                self.sync_held(py)?;
                (a - t, rows)
            }
        };
        let mut gl = Glyphs::new(py)?;
        let mut cache = HashMap::new();
        let cells = screen.getattr("cells")?;
        let blank = Row { g: vec![cv::BLANK; self.vt.cols], s: vec![0; self.vt.cols], gen: 0 };
        for k in 0..n as i64 {
            let r = if k >= first { rows.get((k - first) as usize).unwrap_or(&blank) } else { &blank };
            let [ch, fg, bg, at] = self.view(py, &mut gl, &mut cache, r, palette.as_ref(), default_fg.as_ref(), default_bg.as_ref(), true)?;
            cells.call1((x, y + k, ch, fg, bg, at))?;
        }
        Ok(())
    }

    /// Write rows of the screen shown straight into the four cell lists of
    /// a `Screen` in frame mode: what `row` gives (the default colours
    /// `default_fg` / `default_bg` filled in), cut to the columns `col0 ..
    /// col0 + width`, written as `Screen.cells` writes a row of cells.
    ///
    /// Row `y` of `src_y0 .. src_y0 + nrows` goes to the cells `base +
    /// (y - src_y0) * stride` onwards; `only` (a list of `y`) limits the
    /// rows to those in it. As in `Screen.cells`: a wide glyph cut by
    /// either edge of the columns is a blank, a control character is
    /// cleaned, and the half of a wide glyph of the lists that a row cuts
    /// off is a blank. Nothing is compared, marked dirty or clipped: the
    /// caller is in frame mode and the cells are inside its clip.
    ///
    /// False: not done here (lists that are not four `list`s of one size,
    /// cells outside them or outside the pane, default colours that are
    /// not `str`, a glyph that is not text). The caller then writes every
    /// row itself; some may have been written already, to the same cells.
    #[pyo3(signature = (ch, fg, bg, at, base, stride, src_y0, nrows, col0, width, only=None, palette=None, default_fg=None, default_bg=None))]
    #[allow(clippy::too_many_arguments)]
    fn blit<'py>(
        &mut self,
        py: Python<'py>,
        ch: &Obj<'py>,
        fg: &Obj<'py>,
        bg: &Obj<'py>,
        at: &Obj<'py>,
        base: i64,
        stride: i64,
        src_y0: i64,
        nrows: i64,
        col0: i64,
        width: i64,
        only: Option<Obj<'py>>,
        palette: Option<Obj<'py>>,
        default_fg: Option<Obj<'py>>,
        default_bg: Option<Obj<'py>>,
    ) -> PyResult<bool> {
        let _w = self.watch()?;
        let (Some(dfg), Some(dbg)) = (default_fg, default_bg) else { return Ok(false) };
        if unsafe { ffi::PyUnicode_CheckExact(dfg.as_ptr()) == 0 || ffi::PyUnicode_CheckExact(dbg.as_ptr()) == 0 } {
            return Ok(false);
        }
        let palette = palette.filter(|p| !p.is_none());
        let cols = self.vt.cols as i64;
        let shown = self.vt.screen();
        let fits = |a: i64, n: i64, max: i64| a >= 0 && n >= 0 && a.checked_add(n).is_some_and(|e| e <= max);
        if !fits(src_y0, nrows, shown.len() as i64) || !fits(col0, width, cols) {
            return Ok(false);
        }
        if base < 0 || stride < width {
            return Ok(false);
        }
        let mut ys: Vec<i64> = match &only {
            Some(o) if !o.is_none() => o.extract::<Vec<i64>>()?.into_iter().filter(|y| (src_y0..src_y0 + nrows).contains(y)).collect(),
            _ => (src_y0..src_y0 + nrows).collect(),
        };
        ys.sort_unstable();
        ys.dedup();
        if ys.is_empty() || width == 0 {
            return Ok(true);
        }
        let Some(buf) = crate::write::Buf::new(py, [ch, fg, bg, at], ch, true) else { return Ok(false) };
        let (base, stride, width) = (base as usize, stride as usize, width as usize);
        let (col0, cols) = (col0 as usize, cols as usize);
        // (checked: a stride near the top of the range must not wrap round
        // to a row inside the lists)
        let end = ((ys[ys.len() - 1] - src_y0) as usize)
            .checked_mul(stride)
            .and_then(|o| o.checked_add(base))
            .and_then(|o| o.checked_add(width));
        if end.is_none_or(|e| e > buf.size) {
            return Ok(false);
        }

        let mut styles = match self.blit.take() {
            Some(c) if c.fits(self.vt.epoch, palette.as_ref(), &dfg, &dbg) => c,
            _ => BlitStyles {
                epoch: self.vt.epoch,
                palette: palette.as_ref().map(|p| p.clone().unbind()),
                fg: dfg.clone().unbind(),
                bg: dbg.clone().unbind(),
                styles: Vec::new(),
            },
        };
        let table: Obj<'py> = match &palette {
            Some(p) if p.is_truthy()? => p.clone(),
            _ => xterm_hex(py)?,
        };
        let hex = |c: u32| -> PyResult<Option<Py<PyAny>>> {
            Ok(if c == 0 {
                None
            } else if c & cv::COLOR_RGB != 0 {
                Some(PyString::new(py, &format!("#{:06x}", c & 0xffffff)).into_any().unbind())
            } else {
                // (an entry of None is the default colour, as in `row`)
                Some(table.get_item(c & 0xff)?).filter(|v| !v.is_none()).map(|v| v.unbind())
            })
        };

        // what goes into the lists, row after row; nothing is written yet
        let m = mods(py)?;
        let blank = m.ascii[0x20].as_ptr();
        let empty = PyString::new(py, "");
        let mut seen: HashMap<Glyph, (Obj<'py>, i64)> = HashMap::new();
        let mut props = oracle::PyProps::new(py);
        let total = ys.len() * width;
        let mut out: [Vec<*mut ffi::PyObject>; 4] = std::array::from_fn(|_| Vec::with_capacity(total));
        let mut line: Vec<(*mut ffi::PyObject, i64)> = Vec::with_capacity(width);
        for &y in &ys {
            let r = &shown[y as usize];
            if r.g.len() < col0 + width || r.s.len() < col0 + width {
                self.blit = Some(styles);
                return Ok(false);
            }
            // the cells and their widths (-1: the second cell of a wide glyph)
            line.clear();
            for x in col0..col0 + width {
                let mut g = r.g[x];
                if x + 1 == cols && r.g.len() > cols && r.g[cols] == CONT {
                    g = cv::BLANK; // (the pane was made narrower through a wide glyph)
                }
                if (0x20..0x7f).contains(&g) {
                    line.push((m.ascii[g as usize].as_ptr(), 1));
                } else if g == CONT {
                    line.push((empty.as_ptr(), -1));
                } else {
                    if !seen.contains_key(&g) {
                        let cps = self.vt.clusters.text(g);
                        let Some(text) = cps.iter().map(|&c| char::from_u32(c)).collect::<Option<String>>() else {
                            self.blit = Some(styles);
                            return Ok(false);
                        };
                        let obj = if text.chars().any(|c| crate::write::clean_char(c) != c) {
                            let clean: String = text.chars().map(crate::write::clean_char).collect();
                            let w = conui_core::width::str_width(&mut props, &clean) as i64;
                            (crate::write::py_str(py, &clean).into_bound(py), w)
                        } else {
                            (pystr(py, &cps), conui_core::width::str_width(&mut props, &text) as i64)
                        };
                        seen.insert(g, obj);
                    }
                    let e = &seen[&g];
                    line.push((e.0.as_ptr(), e.1));
                }
            }
            // one glyph of width 1, or of width 2 with its second cell;
            // anything else is a blank (`_norm_cells`)
            let mut k = 0;
            while k < width {
                let (c, w) = line[k];
                if w == 1 {
                    out[0].push(c);
                } else if w == 2 && k + 1 < width && line[k + 1].1 == -1 {
                    out[0].push(c);
                    out[0].push(line[k + 1].0);
                    k += 1;
                } else {
                    out[0].push(blank);
                }
                k += 1;
            }
            for &sid in &r.s[col0..col0 + width] {
                let sid = sid as usize;
                if styles.styles.len() <= sid {
                    styles.styles.resize_with(sid + 1, || None);
                }
                if styles.styles[sid].is_none() {
                    let st = self.vt.styles[sid];
                    let mut f = hex(st[0])?;
                    let b = hex(st[1])?;
                    if st[2] & cv::HIDDEN != 0 {
                        f = Some(match &b {
                            Some(b) => b.clone_ref(py),
                            None => dbg.clone().unbind(),
                        });
                    }
                    styles.styles[sid] = Some([
                        f.unwrap_or_else(|| dfg.clone().unbind()),
                        b.unwrap_or_else(|| dbg.clone().unbind()),
                        (st[2] & 0x7f).into_pyobject(py)?.into_any().unbind(),
                    ]);
                }
                let e = styles.styles[sid].as_ref().unwrap();
                out[1].push(e[0].as_ptr());
                out[2].push(e[1].as_ptr());
                out[3].push(e[2].as_ptr());
            }
        }
        props.check()?;

        // (the objects of `out` are held by `m`, `empty`, `seen` and
        // `styles`, which all live to the end of the call)
        let lists = [ch.as_ptr(), fg.as_ptr(), bg.as_ptr(), at.as_ptr()];
        let mut done = true;
        'rows: for (n, &y) in ys.iter().enumerate() {
            let b = base + (y - src_y0) as usize * stride;
            if !buf.mend(&mut props, b, b + width)? {
                done = false;
                break 'rows;
            }
            for (l, cells) in lists.iter().zip(out.iter()) {
                for (k, &c) in cells[n * width..(n + 1) * width].iter().enumerate() {
                    buf.set(*l, b + k, c)?;
                }
            }
        }
        drop(seen);
        self.blit = Some(styles);
        Ok(done)
    }

    /// `(x, y, visible, shape)`; shape is the DECSCUSR number 0-6.
    fn cursor(&self) -> PyResult<(usize, usize, bool, u32)> {
        let _w = self.watch()?;
        Ok((self.vt.cx, self.vt.cy, self.vt.modes.cursor_visible, self.vt.modes.cursor_shape))
    }

    /// The visible rows as strings, cut at the pane width.
    fn text<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        PyList::new(py, self.vt.screen_text().iter().map(|r| pystr(py, r)))
    }

    #[pyo3(signature = (first=None, count=None))]
    fn history_text<'py>(&mut self, py: Python<'py>, first: Option<Obj<'py>>, count: Option<Obj<'py>>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let (first, count) = (opt(&first)?, opt(&count)?);
        let mut host = self.host(py);
        let rows = self.vt.history_text(&mut host, first, count).map_err(verr)?;
        PyList::new(py, rows.iter().map(|r| pystr(py, r)))
    }

    #[pyo3(signature = (first=None, count=None))]
    fn history_rows<'py>(&mut self, py: Python<'py>, first: Option<Obj<'py>>, count: Option<Obj<'py>>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let (first, count) = (opt(&first)?, opt(&count)?);
        let mut host = self.host(py);
        let rows = self.vt.history_rows(&mut host, first, count).map_err(verr)?;
        self.sync_held(py)?; // (the styles of a cold block were added to the table)
        self.rows_list(py, &mut rows.iter())
    }

    /// Rows by absolute line number across the history and the main screen.
    fn lines<'py>(&mut self, py: Python<'py>, first: &Obj<'py>, count: &Obj<'py>) -> PyResult<(i64, Bound<'py, PyList>)> {
        let _w = self.watch()?;
        let (first, count) = (num(first)?, num(count)?);
        let mut host = self.host(py);
        let (a, rows) = self.vt.lines(&mut host, first, count).map_err(verr)?;
        self.sync_held(py)?;
        Ok((a, self.rows_list(py, &mut rows.iter())?))
    }

    #[pyo3(signature = (line, screen=false))]
    fn row_wrapped(&mut self, py: Python<'_>, line: &Obj<'_>, screen: bool) -> PyResult<bool> {
        let _w = self.watch()?;
        let line = num(line)?;
        let mut host = self.host(py);
        self.vt.row_wrapped(&mut host, line, screen).map_err(verr)
    }

    #[pyo3(signature = (line0, col0, line1, col1, screen=false))]
    #[allow(clippy::too_many_arguments)]
    fn text_range<'py>(&mut self, py: Python<'py>, line0: &Obj<'py>, col0: &Obj<'py>, line1: &Obj<'py>, col1: &Obj<'py>, screen: bool) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        let (line0, col0, line1, col1) = (num(line0)?, num(col0)?, num(line1)?, num(col1)?);
        let mut host = self.host(py);
        Ok(pystr(py, &self.vt.text_range(&mut host, line0, col0, line1, col1, screen).map_err(verr)?))
    }

    #[pyo3(signature = (first=None, count=None))]
    fn logical_lines<'py>(&mut self, py: Python<'py>, first: Option<Obj<'py>>, count: Option<Obj<'py>>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let (first, count) = (opt(&first)?, opt(&count)?);
        let mut host = self.host(py);
        let got = self.vt.logical_lines(&mut host, first, count).map_err(verr)?;
        PyList::new(py, got.iter().map(|(l, n, t)| (*l, *n, pystr(py, t))))
    }

    /// Piece `i` of the history as `(first line, [text])`, None past the
    /// last one (`history_chunks` of the Python class walks them).
    fn _history_chunk<'py>(&mut self, py: Python<'py>, i: usize) -> PyResult<Option<(i64, Bound<'py, PyList>)>> {
        let _w = self.watch()?;
        let mut host = self.host(py);
        match self.vt.history_chunk(&mut host, i).map_err(verr)? {
            None => Ok(None),
            Some((first, rows)) => Ok(Some((first, PyList::new(py, rows.iter().map(|r| pystr(py, r)))?))),
        }
    }

    fn history_stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let _w = self.watch()?;
        let s = self.vt.history_stats();
        let d = PyDict::new(py);
        d.set_item("first", s.first)?;
        d.set_item("top", s.top)?;
        d.set_item("warm_rows", s.warm_rows)?;
        d.set_item("warm_bytes", s.warm_bytes)?;
        d.set_item("cold_rows", s.cold_rows)?;
        d.set_item("cold_bytes", s.cold_bytes)?;
        d.set_item("blocks", s.blocks)?;
        d.set_item("raw_blocks", s.raw_blocks)?;
        d.set_item("pending_blocks", s.pending_blocks)?;
        Ok(d)
    }

    /// One step of work for an idle moment; True while there is more.
    fn housekeep(&mut self, py: Python<'_>) -> PyResult<bool> {
        let _w = self.watch()?;
        let mut host = self.host(py);
        Ok(self.vt.housekeep(&mut host))
    }

    #[pyo3(signature = (history_limit=None, history_bytes=None, warm_rows=None))]
    fn set_history(&mut self, py: Python<'_>, history_limit: Option<Obj<'_>>, history_bytes: Option<Obj<'_>>, warm_rows: Option<Obj<'_>>) -> PyResult<()> {
        let _w = self.watch()?;
        let (limit, bytes, warm) = (opt(&history_limit)?, opt(&history_bytes)?, opt(&warm_rows)?);
        let mut host = self.host(py);
        self.vt.set_history(&mut host, limit, bytes, warm);
        Ok(())
    }

    /// The values of `Modes.__slots__`, in that order.
    fn _modes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let _w = self.watch()?;
        let m = &self.vt.modes;
        let b = |v: bool| pyo3::types::PyBool::new(py, v).to_owned().into_any();
        let n = |v: u32| v.into_pyobject(py).unwrap().into_any();
        PyTuple::new(
            py,
            [
                b(m.decckm),
                b(m.keypad),
                b(m.bracketed_paste),
                n(m.mouse_mode),
                b(m.mouse_sgr),
                b(m.focus_events),
                n(m.kitty_flags),
                b(m.mouse_utf8),
                b(m.mouse_urxvt),
                b(m.alt_scroll),
                b(m.sync),
                b(m.reverse_screen),
                b(m.autowrap),
                b(m.insert),
                b(m.origin),
                b(m.newline),
                b(m.alt_screen),
                b(m.cursor_visible),
                n(m.cursor_shape),
                b(m.cursor_blink),
            ],
        )
    }

    fn _wrap_dump<'py>(&mut self, py: Python<'py>) -> PyResult<(Bound<'py, PyDict>, Option<Bound<'py, PyDict>>)> {
        let _w = self.watch()?;
        let mut host = self.host(py);
        let (m, a) = self.vt.wrap_dump(&mut host).map_err(verr)?;
        Ok((Self::wraps(py, &m)?, a.map(|a| Self::wraps(py, &a)).transpose()?))
    }

    fn _hist_dump<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let _w = self.watch()?;
        let mut host = self.host(py);
        let out = PyList::empty(py);
        for (cells, st) in self.vt.hist_dump(&mut host).map_err(verr)? {
            let g = PyList::new(py, cells.iter().map(|c| pystr(py, c)))?;
            let s = PyList::new(py, st.iter().map(|(a, u)| (a[0], a[1], a[2], a[3], pystr(py, u))))?;
            out.append((g, s))?;
        }
        Ok(out)
    }

    fn _intern_style(&mut self, py: Python<'_>, st: [u32; 5]) -> PyResult<u32> {
        let _w = self.watch()?;
        let sid = self.vt.intern_style(st);
        self.sync_held(py)?;
        Ok(sid)
    }

    fn _set_pen(&mut self, sid: u32) -> PyResult<()> {
        let _w = self.watch()?;
        if (sid as usize) < self.vt.styles.len() {
            self.vt.sid = sid;
        }
        Ok(())
    }

    fn _link_id(&mut self, py: Python<'_>, url: &Obj<'_>) -> PyResult<u32> {
        let _w = self.watch()?;
        let lid = self.vt.link_id(&cps_of(url)?);
        self.sync_held(py)?;
        Ok(lid)
    }

    /// One of the emulator's own values under the name the Python class
    /// has for it (tests and the snapshot code read them).
    fn _get<'py>(&mut self, py: Python<'py>, name: &str) -> PyResult<Obj<'py>> {
        let _w = self.watch()?;
        let vt = &self.vt;
        macro_rules! py {
            ($e:expr) => {
                $e.into_pyobject(py)?.to_owned().into_any()
            };
        }
        Ok(match name {
            "_rows" => self.rows_list(py, &mut vt.screen().iter())?.into_any(),
            "_main" => self.rows_list(py, &mut vt.main.iter())?.into_any(),
            "_alt" => match &vt.alt {
                Some(a) => self.rows_list(py, &mut a.iter())?.into_any(),
                None => py.None().into_bound(py),
            },
            "_wm" => Self::wraps(py, &vt.wm)?.into_any(),
            "_wa" => {
                if vt.on_alt {
                    Self::wraps(py, &vt.wa)?.into_any()
                } else {
                    py.None().into_bound(py)
                }
            }
            "_wr" => Self::wraps(py, if vt.on_alt { &vt.wa } else { &vt.wm })?.into_any(),
            "_ht" => PyList::new(py, vt.warm.iter().map(|w| pystr(py, &cv::utf8_cps(&w.t).unwrap_or_default())))?.into_any(),
            "_hr" => PyList::new(py, vt.warm.iter().map(|w| PyBytes::new(py, ne_bytes(&w.r))))?.into_any(),
            "_cold" => PyList::new(py, vt.cold.iter().map(|b| (b.first, b.n, PyBytes::new(py, &b.data))))?.into_any(),
            "_cold_bytes" => py!(vt.cold_bytes),
            "_nraw" => py!(vt.nraw),
            "_hpend_at" => py!(vt.pending_blocks().into_iter().map(|(_, i)| i).collect::<Vec<_>>()),
            "_hpend" => {
                let d = PyDict::new(py);
                for (tok, i) in vt.pending_blocks() {
                    let b = &vt.cold[i];
                    d.set_item(tok, PyList::new(py, [py!(b.first), py!(b.n), PyBytes::new(py, &b.data).into_any()])?)?;
                }
                d.into_any()
            }
            "_hpb" => py!(vt.pending_bytes()),
            "_htok" => py!(vt.htok),
            "_hfirst" => py!(vt.hfirst),
            "_hslack" => py!(vt.hslack),
            "_sid" => py!(vt.sid),
            "_top" => py!(vt.rtop),
            "_bot" => py!(vt.rbot),
            "_wrap" => py!(vt.wrap),
            "_tabs" => py!(vt.tabs.clone()),
            "_lnm" => py!(vt.lnm),
            "_irm" => py!(vt.irm),
            "_awm" => py!(vt.awm),
            "_origin" => py!(vt.origin),
            "_tmode" => py!(vt.tmode),
            "_hfull" => py!(vt.hfull),
            "_gl" => py!(vt.gl),
            "_gset_flags" => py!((vt.gset[0], vt.gset[1])),
            "_saved_raw" => PyList::new(
                py,
                vt.saved.iter().map(|sv| sv.map(|s| (s.cx, s.cy, s.wrap, s.sid, s.origin, s.g0, s.g1, s.gl))),
            )?
            .into_any(),
            "_last" => match vt.last_cells() {
                None => py.None().into_bound(py),
                Some(Ok(c)) => pystr(py, &[c]),
                Some(Err(cells)) => PyList::new(py, cells.iter().map(|c| pystr(py, c)))?.into_any(),
            },
            "_kitty" => py!((vt.kitty[0].clone(), vt.kitty[1].clone())),
            "_xtsave" => {
                let d = PyDict::new(py);
                for (k, v) in &vt.xtsave {
                    d.set_item(k, v)?;
                }
                d.into_any()
            }
            "_st" => py!(vt.parser_state().0),
            "_pbuf" => PyString::new(py, &String::from_utf8_lossy(vt.parser_state().1)).into_any(),
            "_ibuf" => PyString::new(py, &String::from_utf8_lossy(vt.parser_state().2)).into_any(),
            "_slen" => py!(vt.parser_state().3),
            "_bulk_calls" => py!(vt.bulk_calls),
            "_clusters" => py!(vt.clusters.len()),
            "_link_bytes" => py!(vt.link_bytes),
            _ => return Err(pyo3::exceptions::PyAttributeError::new_err(name.to_string())),
        })
    }

    /// Become the pane a Python `Vt` is (the one `restore` made of a
    /// snapshot). The callbacks stay.
    #[pyo3(signature = (v, squeeze=false))]
    fn _import(&mut self, py: Python<'_>, v: &Obj<'_>, squeeze: bool) -> PyResult<()> {
        let _w = self.watch()?;
        let get = |n: &str| v.getattr(n);
        let int = |n: &str| -> PyResult<i64> { get(n)?.extract::<i64>() };
        let flag = |n: &str| -> PyResult<bool> { get(n)?.is_truthy() };
        let mut vt = Vt::new(int("cols")?, int("rows")?, int("history_limit")?, int("history_bytes")?, int("warm_rows")?);
        vt.styles = get("styles")?.extract::<Vec<[u32; 5]>>()?;
        let mut links = Vec::new();
        for u in get("links")?.try_iter()? {
            links.push(cps_of(&u?)?);
        }
        vt.set_tables(links);
        let warm_of = |vt: &mut Vt, r: &Obj<'_>| -> PyResult<(Warm, i64)> {
            let mut g: Vec<Glyph> = Vec::new();
            for c in r.get_item(0)?.try_iter()? {
                g.push(vt.glyph_of(&cps_of(&c?)?));
            }
            let s = from_ne(r.get_item(1)?.call_method0("tobytes")?.cast::<PyBytes>()?.as_bytes());
            let row = Row { g, s, gen: r.get_item(2)?.extract()? };
            Ok((vt.warm_row(&row), row.gen))
        };
        let grid = |vt: &mut Vt, n: &str| -> PyResult<Option<Vec<(Warm, i64)>>> {
            let g = get(n)?;
            if g.is_none() {
                return Ok(None);
            }
            let mut out = Vec::new();
            for r in g.try_iter()? {
                out.push(warm_of(vt, &r?)?);
            }
            Ok(Some(out))
        };
        let main = grid(&mut vt, "_main")?.unwrap_or_default();
        let alt = grid(&mut vt, "_alt")?;
        let mut warm = Vec::new();
        for (t, r) in get("_ht")?.try_iter()?.zip(get("_hr")?.try_iter()?) {
            warm.push(Warm { t: cv::utf8_of(&cps_of(&t?)?).into(), r: from_ne(r?.cast::<PyBytes>()?.as_bytes()).into() });
        }
        let mut cold = Vec::new();
        for b in get("_cold")?.try_iter()? {
            let b = b?;
            cold.push((b.get_item(0)?.extract::<i64>()?, b.get_item(1)?.extract::<usize>()?, b.get_item(2)?.extract::<Vec<u8>>()?));
        }
        vt.load_rows(&main, alt.as_deref(), warm, cold);
        vt.hfirst = int("_hfirst")?;
        vt.nraw = get("_nraw")?.extract()?;
        vt.gen = int("gen")?;
        vt.top = int("top")?;
        vt.epoch = int("epoch")?;
        vt.wm = get("_wm")?.extract()?;
        let wa = get("_wa")?;
        if !wa.is_none() {
            vt.wa = wa.extract()?;
        }
        vt.cx = get("cx")?.extract()?;
        vt.cy = get("cy")?.extract()?;
        vt.wrap = flag("_wrap")?;
        vt.rtop = get("_top")?.extract()?;
        vt.rbot = get("_bot")?.extract()?;
        let m = get("modes")?;
        let mb = |n: &str| -> PyResult<bool> { m.getattr(n)?.is_truthy() };
        let mi = |n: &str| -> PyResult<u32> { Ok(m.getattr(n)?.extract::<i64>().unwrap_or(0).clamp(0, 65535) as u32) };
        vt.modes = cv::Modes {
            decckm: mb("decckm")?,
            keypad: mb("keypad")?,
            bracketed_paste: mb("bracketed_paste")?,
            mouse_mode: mi("mouse_mode")?,
            mouse_sgr: mb("mouse_sgr")?,
            focus_events: mb("focus_events")?,
            kitty_flags: mi("kitty_flags")?,
            mouse_utf8: mb("mouse_utf8")?,
            mouse_urxvt: mb("mouse_urxvt")?,
            alt_scroll: mb("alt_scroll")?,
            sync: mb("sync")?,
            reverse_screen: mb("reverse_screen")?,
            autowrap: mb("autowrap")?,
            insert: mb("insert")?,
            origin: mb("origin")?,
            newline: mb("newline")?,
            alt_screen: mb("alt_screen")?,
            cursor_visible: mb("cursor_visible")?,
            cursor_shape: mi("cursor_shape")?,
            cursor_blink: mb("cursor_blink")?,
        };
        vt.awm = flag("_awm")?;
        vt.irm = flag("_irm")?;
        vt.origin = flag("_origin")?;
        vt.lnm = flag("_lnm")?;
        let gset = get("_gset")?;
        vt.gset = [!gset.get_item(0)?.is_none(), !gset.get_item(1)?.is_none()];
        vt.gl = get("_gl")?.extract()?;
        for (k, sv) in get("_saved")?.try_iter()?.enumerate().take(2) {
            let sv = sv?;
            if !sv.is_none() {
                vt.saved[k] = Some(cv::Saved {
                    cx: sv.get_item(0)?.extract()?,
                    cy: sv.get_item(1)?.extract()?,
                    wrap: sv.get_item(2)?.is_truthy()?,
                    sid: sv.get_item(3)?.extract()?,
                    origin: sv.get_item(4)?.is_truthy()?,
                    g0: !sv.get_item(5)?.is_none(),
                    g1: !sv.get_item(6)?.is_none(),
                    gl: sv.get_item(7)?.extract()?,
                });
            }
        }
        vt.tabs = get("_tabs")?.extract()?;
        vt.sid = get("_sid")?.extract()?;
        let kitty = get("_kitty")?.extract::<Vec<Vec<u32>>>()?;
        for (k, st) in kitty.into_iter().enumerate().take(2) {
            vt.kitty[k] = st;
        }
        vt.xtsave = get("_xtsave")?.extract()?;
        vt.title = cps_of(&get("title")?)?;
        vt.cwd = cps_of(&get("cwd")?)?;
        for mk in get("marks")?.try_iter()? {
            let mk = mk?;
            let kind = cps_of(&mk.get_item(1)?)?;
            vt.marks.push((mk.get_item(0)?.extract()?, kind.first().copied().unwrap_or(0x41), cps_of(&mk.get_item(2)?)?));
        }
        vt.bells = get("bells")?.extract()?;
        vt.unknown = get("unknown")?.extract()?;
        vt.default_fg = get("default_fg")?.extract::<[u8; 3]>()?;
        vt.default_bg = get("default_bg")?.extract::<[u8; 3]>()?;
        vt.cursor_color = get("cursor_color")?.extract::<[u8; 3]>()?;
        let last = get("_last")?;
        vt.last = if last.is_none() {
            Last::None
        } else if last.is_instance_of::<PyString>() {
            match cps_of(&last)?.last() {
                Some(&c) => Last::Chr(c),
                None => Last::None,
            }
        } else {
            let mut cells = Vec::new();
            for c in last.try_iter()? {
                cells.push(cps_of(&c?)?);
            }
            match cells.len() {
                0 => Last::None,
                n if !cells[n - 1].is_empty() => Last::Cell(vt.glyph_of(&cells[n - 1])),
                1 => Last::None,
                n => Last::Wide(vt.glyph_of(&cells[n - 2])),
            }
        };
        vt.finish_load();
        vt.bulk = self.vt.bulk;
        vt.narrow = self.vt.narrow;
        vt.htok = self.vt.htok; // tokens are not used again
        self.vt = vt;
        self.styles = None;
        self.links = None;
        self.marks = None;
        self.ulog = None;
        self.blit = None; // (the epoch of a snapshot may be the one the pane had)
        if squeeze && (self.vt.cold_bytes as i64) > self.vt.history_bytes && !self.vt.cold.is_empty() {
            // the blocks count against the byte budget from here on
            let mut host = self.host(py);
            self.vt.hsqueeze(&mut host);
        }
        Ok(())
    }
}

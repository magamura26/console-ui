//! Unicode properties for the Rust kernels, answered by Python.
//!
//! `screen.py` registers `_char_props` (bit 1: a non-zero combining class,
//! bit 2: East Asian width W or F, from Python's `unicodedata`). Each code
//! point is asked once per process and kept in a table, so Rust agrees with
//! Python on every Python version.

use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Mutex, OnceLock};

use conui_core::width::Props;
use pyo3::prelude::*;

const KNOWN: u8 = 0x80;
const COMBINING: u8 = 1;
const WIDE: u8 = 2;

static TABLE: OnceLock<Box<[AtomicU8]>> = OnceLock::new();
static ORACLE: Mutex<Option<Py<PyAny>>> = Mutex::new(None);

fn table() -> &'static [AtomicU8] {
    TABLE.get_or_init(|| {
        let t: Box<[AtomicU8]> = (0..0x110000u32).map(|_| AtomicU8::new(0)).collect();
        for c in 0..0x80 {
            t[c].store(KNOWN, Ordering::Relaxed); // ASCII: narrow, no marks
        }
        t
    })
}

/// Register the Python function that answers for a code point.
#[pyfunction]
pub fn set_char_props(f: Py<PyAny>) {
    *ORACLE.lock().unwrap() = Some(f);
    for (i, slot) in table().iter().enumerate() {
        if i >= 0x80 {
            slot.store(0, Ordering::Relaxed);
        }
    }
}

/// `Props` backed by the table, asking Python on a miss. The first error
/// from Python is kept in `err` and reported by the caller.
pub struct PyProps<'py> {
    pub py: Python<'py>,
    pub err: Option<PyErr>,
}

impl<'py> PyProps<'py> {
    pub fn new(py: Python<'py>) -> Self {
        PyProps { py, err: None }
    }

    fn bits(&mut self, c: char) -> u8 {
        let t = table();
        let v = t[c as usize].load(Ordering::Relaxed);
        if v != 0 {
            return v;
        }
        let f = ORACLE.lock().unwrap().as_ref().map(|f| f.clone_ref(self.py));
        let v = match f {
            Some(f) => match f.call1(self.py, (c,)).and_then(|r| r.extract::<u8>(self.py)) {
                Ok(b) => KNOWN | (b & (COMBINING | WIDE)),
                Err(e) => {
                    if self.err.is_none() {
                        self.err = Some(e);
                    }
                    return KNOWN;
                }
            },
            None => {
                if self.err.is_none() {
                    self.err = Some(pyo3::exceptions::PyRuntimeError::new_err(
                        "console_ui_core: no character oracle registered (set_char_props)",
                    ));
                }
                return KNOWN;
            }
        };
        t[c as usize].store(v, Ordering::Relaxed);
        v
    }

    pub fn check(&mut self) -> PyResult<()> {
        match self.err.take() {
            Some(e) => Err(e),
            None => Ok(()),
        }
    }
}

impl Props for PyProps<'_> {
    fn combining(&mut self, c: char) -> bool {
        self.bits(c) & COMBINING != 0
    }
    fn wide(&mut self, c: char) -> bool {
        self.bits(c) & WIDE != 0
    }
}

/// The properties of a code point for code that runs without the GIL: from
/// the table, or from Python (the GIL is taken for the question).
pub fn props_bits(c: char) -> u8 {
    let v = table()[c as usize].load(Ordering::Relaxed);
    let v = if v != 0 { v } else { Python::attach(|py| PyProps::new(py).bits(c)) };
    v & (COMBINING | WIDE)
}

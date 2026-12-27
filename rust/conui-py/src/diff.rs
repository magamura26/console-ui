//! Binding of `conui_core::diff` for `console_ui/widgets_diff.py`.
//!
//! `line_opcodes` is found by name (`getattr(core, "line_opcodes", None)`),
//! so a wheel without it still loads with the same `CORE_ABI`.

use std::collections::HashMap;

use conui_core::diff::{self, Tag};
use pyo3::ffi;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyList;

/// The storage of a `str`: bytes for each character, and the bytes. Python
/// keeps a string in the narrowest form that holds it, so equal strings have
/// equal storage (its own `==` compares the same two things).
type Text<'a> = (u32, &'a [u8]);

/// Gives every line of `list` its number: the one an equal line got before,
/// else the next free one. None when an item is not exactly a `str`, or when
/// memory runs out.
///
/// `seen` borrows the text of the items. No Python code runs while it is in
/// use (the items are only read), so the lists keep them alive.
unsafe fn number<'a>(list: &'a Bound<'_, PyList>, seen: &mut HashMap<Text<'a>, u32>) -> Option<Vec<u32>> {
    let n = list.len();
    let mut ids = Vec::new();
    ids.try_reserve_exact(n).ok()?;
    for i in 0..n {
        let o = ffi::PyList_GET_ITEM(list.as_ptr(), i as ffi::Py_ssize_t);
        if ffi::PyUnicode_CheckExact(o) == 0 {
            return None;
        }
        let kind = ffi::PyUnicode_KIND(o);
        if !matches!(kind, 1 | 2 | 4) {
            return None;
        }
        let size = (ffi::PyUnicode_GET_LENGTH(o) as usize).checked_mul(kind as usize)?;
        let bytes: &'a [u8] = std::slice::from_raw_parts(ffi::PyUnicode_DATA(o) as *const u8, size);
        let free = u32::try_from(seen.len()).ok()?;
        seen.try_reserve(1).ok()?;
        ids.push(*seen.entry((kind, bytes)).or_insert(free));
    }
    Some(ids)
}

/// `line_opcodes(a, b)`: the opcodes that turn `a` into `b`, as the tuples
/// `(tag, i1, i2, j1, j2)` of `difflib`, or None when the Python code should
/// do the work (anything but two `list`s of `str`, too many lines, or no
/// memory for the tables).
#[pyfunction]
pub fn line_opcodes<'py>(py: Python<'py>, a: &Bound<'py, PyAny>, b: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyList>>> {
    let (Ok(a), Ok(b)) = (a.cast_exact::<PyList>(), b.cast_exact::<PyList>()) else { return Ok(None) };
    // before anything is made for the lines
    if a.len().checked_add(b.len()).is_none_or(|n| n > diff::MAX_LINES) {
        return Ok(None);
    }
    let ids = {
        let mut seen = HashMap::new();
        unsafe { number(a, &mut seen).and_then(|x| Some((x, number(b, &mut seen)?))) }
    };
    let Some((ia, ib)) = ids else { return Ok(None) };
    // only the numbers from here on: the lists may change meanwhile
    let Some(ops) = py.detach(|| diff::line_opcodes(&ia, &ib)) else { return Ok(None) };
    let out = PyList::empty(py);
    for o in ops {
        let tag = match o.tag {
            Tag::Equal => intern!(py, "equal"),
            Tag::Replace => intern!(py, "replace"),
            Tag::Delete => intern!(py, "delete"),
            Tag::Insert => intern!(py, "insert"),
        };
        out.append((tag, o.i1, o.i2, o.j1, o.j2))?;
    }
    Ok(Some(out))
}

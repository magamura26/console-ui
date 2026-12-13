//! Access to the cell lists of a `Screen` (four Python `list`s) without a
//! function call per item.

use pyo3::exceptions::PyRuntimeError;
use pyo3::ffi;
use pyo3::prelude::*;

/// `obj` is exactly a `list` (not a subclass) of length `n`.
pub fn exact_list(obj: &Bound<'_, PyAny>, n: usize) -> bool {
    unsafe { ffi::PyList_CheckExact(obj.as_ptr()) != 0 && ffi::PyList_GET_SIZE(obj.as_ptr()) as usize == n }
}

/// `obj` is exactly a `bytearray` of at least `n` bytes.
pub fn exact_bytearray(obj: &Bound<'_, PyAny>, n: usize) -> bool {
    unsafe { ffi::PyByteArray_CheckExact(obj.as_ptr()) != 0 && ffi::PyByteArray_Size(obj.as_ptr()) as usize >= n }
}

/// Borrowed item `i` of list `l`, read from the list's current item array,
/// or an error when the list has shrunk (Python code ran and resized it).
#[inline]
unsafe fn item(l: *mut ffi::PyObject, i: usize) -> PyResult<*mut ffi::PyObject> {
    if i >= ffi::PyList_GET_SIZE(l) as usize {
        return Err(PyRuntimeError::new_err("screen buffer changed size during a kernel call"));
    }
    Ok(ffi::PyList_GET_ITEM(l, i as ffi::Py_ssize_t))
}

/// Whether item `i` of `new` differs from item `i` of `old`, with the
/// semantics of Python's `new[i] != old[i]` for cell values. Identity is
/// tested first (glyphs and role names are mostly the same objects); exact
/// `str` and `int` compare without running Python code; anything else goes
/// through `==` with both items held, as Python would.
#[inline]
pub fn cell_differs(py: Python<'_>, new: &Bound<'_, PyAny>, old: &Bound<'_, PyAny>, i: usize) -> PyResult<bool> {
    unsafe {
        let a = item(new.as_ptr(), i)?;
        let b = item(old.as_ptr(), i)?;
        if a == b {
            return Ok(false);
        }
        let ta = ffi::Py_TYPE(a);
        if ta == ffi::Py_TYPE(b) && (ta == std::ptr::addr_of_mut!(ffi::PyUnicode_Type) || ta == std::ptr::addr_of_mut!(ffi::PyLong_Type)) {
            let r = ffi::PyObject_RichCompareBool(a, b, ffi::Py_NE);
            return if r < 0 { Err(PyErr::fetch(py)) } else { Ok(r == 1) };
        }
        ffi::Py_INCREF(a);
        ffi::Py_INCREF(b);
        let r = ffi::PyObject_RichCompareBool(a, b, ffi::Py_NE);
        ffi::Py_DECREF(a);
        ffi::Py_DECREF(b);
        if r < 0 { Err(PyErr::fetch(py)) } else { Ok(r == 1) }
    }
}

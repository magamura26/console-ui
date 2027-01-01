//! `console_ui_core`: the compiled accelerator `console_ui/_accel.py` loads.
//!
//! Every kernel here is a thin conversion layer over `conui-core`. The
//! pure-Python code in `console_ui` stays the reference implementation; the
//! test suite runs against both (`CONUI_CORE=py` / `CONUI_CORE=rust`).
//!
//! The kernels read Python lists through the CPython object layout
//! (`PyListObject.ob_item`), so the module is built per CPython version, not
//! for the stable ABI. They run with
//! the GIL held and never keep a borrowed item across a call that can run
//! Python code.

use pyo3::exceptions::PyRuntimeError;
use pyo3::ffi;
use pyo3::prelude::*;

mod write;
mod diff;
mod gfx;
mod image;
mod lists;
mod oracle;
#[cfg(unix)]
mod pty;
mod render;
mod syntax;
mod ustr;
mod vt;
use lists::{cell_differs, exact_bytearray, exact_list};

/// `App._settle_dirty` for the case where something changed (see
/// `conui_core::settle`). `dirty` must already hold a copy of `dirty0`.
///
/// Returns the list of changed row starts, or `None` when the arguments are
/// not exactly four pairs of `list`s and two `bytearray`s of the screen's
/// size: the caller then runs the Python implementation.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn settle_rows(
    py: Python<'_>,
    ch: &Bound<'_, PyAny>,
    fg: &Bound<'_, PyAny>,
    bg: &Bound<'_, PyAny>,
    at: &Bound<'_, PyAny>,
    ch0: &Bound<'_, PyAny>,
    fg0: &Bound<'_, PyAny>,
    bg0: &Bound<'_, PyAny>,
    at0: &Bound<'_, PyAny>,
    dirty: &Bound<'_, PyAny>,
    dirty0: &Bound<'_, PyAny>,
    cols: usize,
    rows: usize,
) -> PyResult<Option<Vec<usize>>> {
    let n = rows * cols;
    let new = [ch, fg, bg, at];
    let old = [ch0, fg0, bg0, at0];
    if !new.iter().chain(old.iter()).all(|l| exact_list(l, n)) {
        return Ok(None);
    }
    if !exact_bytearray(dirty, n) || !exact_bytearray(dirty0, n) || dirty.is(dirty0) {
        return Ok(None);
    }
    // The masks are copied out and back: `cell_differs` may run Python code
    // (a non-str, non-int cell value), which could resize a bytearray.
    let d0: Vec<u8> = unsafe { mask(dirty0) }.to_vec();
    let mut d: Vec<u8> = unsafe { mask(dirty) }.to_vec();
    let rows_out = conui_core::settle::settle::<PyErr>(rows, cols, &mut d, &d0, |i| {
        for k in 0..4 {
            if cell_differs(py, new[k], old[k], i)? {
                return Ok(true);
            }
        }
        Ok(false)
    })?;
    if !exact_bytearray(dirty, n) {
        return Err(PyRuntimeError::new_err("dirty mask changed size during settle"));
    }
    let out = unsafe { mask_mut(dirty) };
    out[..n].copy_from_slice(&d[..n]);
    Ok(Some(rows_out))
}

/// The bytes of a `bytearray` (checked by `exact_bytearray`). Valid until
/// Python code next runs.
unsafe fn mask<'a>(b: &'a Bound<'_, PyAny>) -> &'a [u8] {
    let p = b.as_ptr();
    std::slice::from_raw_parts(ffi::PyByteArray_AsString(p) as *const u8, ffi::PyByteArray_Size(p) as usize)
}

#[allow(clippy::mut_from_ref)] // the bytearray is the mutable thing, not the Bound
unsafe fn mask_mut<'a>(b: &'a Bound<'_, PyAny>) -> &'a mut [u8] {
    let p = b.as_ptr();
    std::slice::from_raw_parts_mut(ffi::PyByteArray_AsString(p) as *mut u8, ffi::PyByteArray_Size(p) as usize)
}

/// `_str_info(s)`: `(width, narrow)`.
#[pyfunction]
fn str_info(py: Python<'_>, s: &str) -> PyResult<(usize, bool)> {
    let mut p = oracle::PyProps::new(py);
    let r = conui_core::width::str_info(&mut p, s);
    p.check()?;
    Ok(r)
}

/// `segments(s)`: list of `(cluster, width)`.
#[pyfunction]
fn segments(py: Python<'_>, s: &str) -> PyResult<Vec<(String, u8)>> {
    let mut p = oracle::PyProps::new(py);
    let r = conui_core::width::segments(&mut p, s)
        .into_iter()
        .map(|c| (s[c.start..c.end].to_string(), c.width))
        .collect();
    p.check()?;
    Ok(r)
}

/// `cells(s)`.
#[pyfunction]
fn cells(py: Python<'_>, s: &str) -> PyResult<Vec<String>> {
    let mut p = oracle::PyProps::new(py);
    let r = conui_core::width::cells(&mut p, s);
    p.check()?;
    Ok(r)
}

/// Sparse decorations from the final cells, after overlapping windows
/// and cached blits. The common ANSI path never needs a second scan.
#[pyfunction]
fn edge_cells(at: &Bound<'_, pyo3::types::PyList>, mask: i64) -> PyResult<Vec<(usize, i64)>> {
    let mut result = Vec::new();
    for (i, attr) in at.iter().enumerate() {
        let flags = attr.extract::<i64>()? & mask;
        if flags != 0 {
            result.push((i, flags));
        }
    }
    Ok(result)
}

// gil_used: the kernels read borrowed list items, so an interpreter without
// the GIL turns it on when it imports this (PyO3's default is false).
#[pymodule(gil_used = true)]
fn console_ui_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // Cargo writes a pre-release as 1.2.0-beta.1, the Python package as 1.2.0b1.
    let version = env!("CARGO_PKG_VERSION").replace("-alpha.", "a").replace("-beta.", "b").replace("-rc.", "rc");
    m.add("__version__", version)?;
    m.add("CORE_ABI", conui_core::CORE_ABI)?;
    // what a panic in a kernel is raised as (a BaseException: PyO3 catches
    // the panic where the call entered Rust; the release profile unwinds)
    m.add("PanicException", m.py().get_type::<pyo3::panic::PanicException>())?;
    m.add_function(wrap_pyfunction!(settle_rows, m)?)?;
    m.add_function(wrap_pyfunction!(oracle::set_char_props, m)?)?;
    m.add_function(wrap_pyfunction!(str_info, m)?)?;
    m.add_function(wrap_pyfunction!(segments, m)?)?;
    m.add_function(wrap_pyfunction!(cells, m)?)?;
    m.add_function(wrap_pyfunction!(render::render_lean_py, m)?)?;
    m.add_function(wrap_pyfunction!(edge_cells, m)?)?;
    m.add_class::<render::Colours>()?;
    m.add_class::<vt::VtCore>()?;
    m.add_function(wrap_pyfunction!(write::write_cells, m)?)?;
    m.add_function(wrap_pyfunction!(write::text_row, m)?)?;
    m.add_function(wrap_pyfunction!(write::fill_rows, m)?)?;
    m.add_function(wrap_pyfunction!(write::cells_row, m)?)?;
    m.add_function(wrap_pyfunction!(image::png_unfilter, m)?)?;
    m.add_function(wrap_pyfunction!(image::gif_lzw, m)?)?;
    m.add_function(wrap_pyfunction!(image::jpeg_scan, m)?)?;
    m.add_function(wrap_pyfunction!(image::scale_rgba, m)?)?;
    m.add_function(wrap_pyfunction!(image::jpeg_rgba, m)?)?;
    m.add_function(wrap_pyfunction!(gfx::image_cells, m)?)?;
    m.add_function(wrap_pyfunction!(gfx::sixel_palette, m)?)?;
    m.add_function(wrap_pyfunction!(diff::line_opcodes, m)?)?;
    m.add_class::<syntax::SyntaxEngine>()?;
    m.add_function(wrap_pyfunction!(syntax::syntax_new, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_unicode, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_size, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_intern, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_frames, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_keywords, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_embed, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_compile, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_tokenize, m)?)?;
    m.add_function(wrap_pyfunction!(syntax::syntax_tokenize_lines, m)?)?;
    #[cfg(unix)]
    pty::register(m)?;
    Ok(())
}

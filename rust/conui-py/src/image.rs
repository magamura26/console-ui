//! Bindings of `conui_core::image` for `console_ui/imagefmt.py`.
//!
//! Each returns its result, a `str` (the message of the `ImageError` the
//! Python code would raise) or `None` / `False` when the Python code should
//! do the work (inputs of an unexpected kind, or a damaged file whose
//! numbers leave the ranges handled here).

use std::collections::HashMap;

use conui_core::image::{self, Comp, Fail, Unit};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes, PyList, PyString};

fn fail<'py>(py: Python<'py>, f: Fail) -> PyResult<Option<Bound<'py, PyAny>>> {
    match f {
        Fail::Msg(m) => Ok(Some(PyString::new(py, &m).into_any())),
        Fail::Python => Ok(None),
    }
}

/// `_unfilter`: a `bytearray`, a message, or None.
#[pyfunction]
pub fn png_unfilter<'py>(py: Python<'py>, raw: &Bound<'py, PyAny>, h: usize, rowbytes: usize, bpp: usize) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Ok(b) = raw.cast::<PyBytes>() else { return Ok(None) };
    let data = b.as_bytes();
    let r = py.detach(|| image::unfilter(data, h, rowbytes, bpp));
    match r {
        Ok(v) => Ok(Some(PyByteArray::new(py, &v).into_any())),
        Err(f) => fail(py, f),
    }
}

/// `_gif_lzw`: `bytes`, a message, or None.
#[pyfunction]
pub fn gif_lzw<'py>(py: Python<'py>, data: &Bound<'py, PyAny>, min_code: i64, count: usize) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Ok(b) = data.cast::<PyBytes>() else { return Ok(None) };
    if !(0..=63).contains(&min_code) {
        return Ok(Some(PyString::new(py, &format!("bad GIF code size {}", min_code)).into_any()));
    }
    let d = b.as_bytes();
    let r = py.detach(|| image::gif_lzw(d, min_code as u32, count));
    match r {
        Ok(v) => Ok(Some(PyBytes::new(py, &v).into_any())),
        Err(f) => fail(py, f),
    }
}

fn lookup(l: &Bound<'_, PyAny>) -> Option<Vec<u16>> {
    let l = l.cast::<PyList>().ok()?;
    if l.len() != 65536 {
        return None;
    }
    let mut v = Vec::with_capacity(65536);
    for i in 0..65536 {
        let o = unsafe { ffi::PyList_GET_ITEM(l.as_ptr(), i) };
        let x = unsafe {
            if ffi::PyLong_CheckExact(o) == 0 {
                return None;
            }
            ffi::PyLong_AsLong(o)
        };
        if !(0..=0xFFFF).contains(&x) {
            unsafe { ffi::PyErr_Clear() };
            return None;
        }
        v.push(x as u16);
    }
    Some(v)
}

/// `_jpeg_scan`: True when done, a message, or False (Python decodes).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn jpeg_scan<'py>(
    py: Python<'py>,
    pieces: Vec<Bound<'py, PyBytes>>,
    shape: Vec<Unit>,
    across: usize,
    total: usize,
    restart: usize,
    comps: &Bound<'py, PyList>,
) -> PyResult<Bound<'py, PyAny>> {
    let no = || Ok(pyo3::types::PyBool::new(py, false).to_owned().into_any());
    let mut tables: HashMap<usize, Vec<u16>> = HashMap::new();
    struct Raw {
        dc: usize,
        ac: usize,
        q: [i64; 64],
        plane: *mut u8,
        len: usize,
        stride: usize,
    }
    let mut raws: Vec<Raw> = Vec::new();
    for c in comps.iter() {
        let Ok(c) = c.cast::<PyList>() else { return no() };
        if c.len() != 5 {
            return no();
        }
        let (dc, ac, q, plane, stride) = (c.get_item(0)?, c.get_item(1)?, c.get_item(2)?, c.get_item(3)?, c.get_item(4)?);
        for t in [&dc, &ac] {
            let k = t.as_ptr() as usize;
            if let std::collections::hash_map::Entry::Vacant(e) = tables.entry(k) {
                let Some(v) = lookup(t) else { return no() };
                e.insert(v);
            }
        }
        let Ok(qv) = q.extract::<Vec<i64>>() else { return no() };
        if qv.len() != 64 || qv.iter().any(|v| v.abs() > 1 << 20) {
            return no();
        }
        let Ok(pl) = plane.cast::<PyByteArray>() else { return no() };
        let Ok(stride) = stride.extract::<usize>() else { return no() };
        let mut qa = [0i64; 64];
        qa.copy_from_slice(&qv);
        raws.push(Raw {
            dc: dc.as_ptr() as usize,
            ac: ac.as_ptr() as usize,
            q: qa,
            plane: unsafe { ffi::PyByteArray_AsString(pl.as_ptr()) as *mut u8 },
            len: pl.len(),
            stride,
        });
    }
    // two components on one plane would alias: leave that to Python
    for i in 0..raws.len() {
        for j in 0..i {
            if raws[i].plane == raws[j].plane && raws[i].len > 0 {
                return no();
            }
        }
    }
    let data: Vec<&[u8]> = pieces.iter().map(|p| p.as_bytes()).collect();
    // No Python code runs from here to the end: the planes stay put.
    let mut cs: Vec<Comp> = raws
        .iter()
        .map(|r| Comp {
            dc: &tables[&r.dc],
            ac: &tables[&r.ac],
            q: r.q,
            plane: unsafe { std::slice::from_raw_parts_mut(r.plane, r.len) },
            stride: r.stride,
        })
        .collect();
    match image::jpeg_scan(&data, &shape, across, total, restart, &mut cs) {
        Ok(()) => Ok(pyo3::types::PyBool::new(py, true).to_owned().into_any()),
        Err(Fail::Msg(m)) => Ok(PyString::new(py, &m).into_any()),
        Err(Fail::Python) => no(),
    }
}

/// `Bitmap.scaled` past its early returns: the RGBA bytes of the result.
#[pyfunction]
pub fn scale_rgba<'py>(py: Python<'py>, data: &Bound<'py, PyBytes>, sw: usize, sh: usize, tw: usize, th: usize, solid: bool) -> PyResult<Bound<'py, PyBytes>> {
    let d = data.as_bytes();
    // (checked: `sw * sh * 4` that wraps to the length of the data would
    // pass, and the release build does not check arithmetic)
    let need = sw.checked_mul(sh).and_then(|n| n.checked_mul(4));
    if need != Some(d.len()) || sw == 0 || sh == 0 || tw == 0 || th == 0 || tw.checked_mul(th).and_then(|n| n.checked_mul(4)).is_none() {
        return Err(pyo3::exceptions::PyValueError::new_err("scale_rgba: bad sizes"));
    }
    let out = py.detach(|| {
        if solid {
            image::scaled(d, sw, sh, tw, th, true)
        } else {
            image::scaled(&image::premultiplied(d), sw, sh, tw, th, false)
        }
    });
    Ok(PyBytes::new(py, &out))
}

/// The end of `decode_jpeg`: RGBA `bytes`, or None (Python does it).
/// `planes` holds `(plane, stride, hf, vf)` per component.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn jpeg_rgba<'py>(
    py: Python<'py>,
    planes: Vec<(Bound<'py, PyByteArray>, usize, usize, usize)>,
    w: usize,
    h: usize,
    plain_rgb: bool,
    tables: Vec<Vec<i64>>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    if tables.len() != 4 || tables.iter().any(|t| t.len() != 256) {
        return Ok(None);
    }
    let mut t = [[0i64; 256]; 4];
    for (k, v) in tables.iter().enumerate() {
        t[k].copy_from_slice(v);
    }
    let copies: Vec<Vec<u8>> = planes.iter().map(|p| p.0.to_vec()).collect();
    let ps: Vec<image::Plane> = planes
        .iter()
        .zip(copies.iter())
        .map(|(p, d)| image::Plane { data: d, stride: p.1, hf: p.2, vf: p.3 })
        .collect();
    let out = py.detach(|| image::jpeg_rgba(&ps, w, h, plain_rgb, &t));
    Ok(out.map(|v| PyBytes::new(py, &v)))
}

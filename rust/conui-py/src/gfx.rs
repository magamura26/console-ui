//! Bindings of `conui_core::gfx` for `console_ui/widgets_image.py` and
//! `console_ui/termgfx.py`.
//!
//! Each returns its result, or `None` when the Python code should do the
//! work (arguments of an unexpected kind, or sizes that do not fit).

use std::collections::HashMap;

use conui_core::gfx::{self, Mode};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt, PyList, PyString, PyTuple};

const HEX: &[u8; 16] = b"0123456789abcdef";

/// `"#rrggbb"`, or None for the background role.
fn colour<'py>(py: Python<'py>, c: Option<[u8; 3]>) -> Bound<'py, PyAny> {
    let Some(c) = c else { return py.None().into_bound(py) };
    let mut s = [b'#'; 7];
    for (k, v) in c.iter().enumerate() {
        s[1 + 2 * k] = HEX[(v >> 4) as usize];
        s[2 + 2 * k] = HEX[(v & 15) as usize];
    }
    // (ASCII by construction)
    PyString::new(py, std::str::from_utf8(&s).unwrap_or("#000000")).into_any()
}

/// `Image._cell_rows` past its cache: `ch` lists of `cw` tuples
/// `(glyph, fg, bg)`, or None.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn image_cells<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyAny>,
    iw: usize,
    ih: usize,
    ox: isize,
    oy: isize,
    cw: usize,
    ch: usize,
    mode: &str,
    plain: bool,
    back: &Bound<'py, PyAny>,
    threshold: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let Ok(data) = data.cast::<PyBytes>() else { return Ok(None) };
    let mode = match mode {
        "half" => Mode::Half,
        "quad" => Mode::Quad,
        "braille" => Mode::Braille,
        _ => return Ok(None),
    };
    let Ok((r, g, b)) = back.extract::<(u8, u8, u8)>() else { return Ok(None) };
    // an int only: a float threshold compares otherwise
    let Ok(threshold) = threshold.cast::<PyInt>() else { return Ok(None) };
    let Ok(threshold) = threshold.extract::<i64>() else { return Ok(None) };
    let d = data.as_bytes();
    let cells = py.detach(|| gfx::image_cells(d, iw, ih, ox, oy, cw, ch, mode, plain, [r, g, b], threshold));
    let Some(cells) = cells else { return Ok(None) };
    // one str object per glyph
    let mut glyphs: HashMap<char, Bound<'py, PyString>> = HashMap::new();
    let rows = PyList::empty(py);
    let mut at = cells.iter();
    for _ in 0..ch {
        let row = PyList::empty(py);
        for cell in at.by_ref().take(cw) {
            let glyph = glyphs
                .entry(cell.glyph)
                .or_insert_with(|| {
                    let mut buf = [0u8; 4];
                    PyString::new(py, cell.glyph.encode_utf8(&mut buf))
                })
                .clone()
                .into_any();
            row.append(PyTuple::new(py, [glyph, colour(py, cell.fg), colour(py, cell.bg)])?)?;
        }
        rows.append(row)?;
    }
    Ok(Some(rows))
}

/// `termgfx.sixel` for a picture that has pixels: the string, or None.
#[pyfunction]
pub fn sixel_palette<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyAny>,
    w: usize,
    h: usize,
    colours: usize,
    grain: usize,
) -> PyResult<Option<Bound<'py, PyString>>> {
    let Ok(data) = data.cast::<PyBytes>() else { return Ok(None) };
    let d = data.as_bytes();
    let out = py.detach(|| gfx::sixel(d, w, h, colours, grain));
    Ok(out.map(|s| PyString::new(py, &s)))
}

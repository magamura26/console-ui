//! The Python module `console_ui_svg`: SVG pictures for `console_ui/imagefmt.py`,
//! which alone calls it.

#![forbid(unsafe_code)]

use std::sync::atomic::Ordering;
use std::time::Duration;

use conui_svg::{draw as draw_svg, Wanted};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

type Drawn<'py> = (u32, u32, Bound<'py, PyBytes>, f32, f32, bool, bool);

#[derive(IntoPyObject)]
enum Answer<'py> {
    Drawn(Drawn<'py>),
    Refused(String),
}

/// `draw(data, size=None, part=None, seconds=None)`: the SVG file `data` holds.
///
/// `size` is a box in pixels the picture is fitted into, None its own size.
/// With `part` (x, y, width, height, in the units of its own size) that part
/// alone is drawn, on exactly `size` pixels. Answers (width, height, RGBA
/// pixels, own width, own height, some text is not drawn, pictures inside it
/// are not drawn), or a `str` that says why the file is refused.
#[pyfunction]
#[pyo3(signature = (data, size=None, part=None, seconds=None))]
fn draw<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyBytes>,
    size: Option<(u32, u32)>,
    part: Option<[f64; 4]>,
    seconds: Option<f64>,
) -> PyResult<Answer<'py>> {
    let wanted = match (size, part) {
        (None, None) => Wanted::Own,
        (Some((w, h)), None) => Wanted::Fit(w, h),
        (Some((w, h)), Some(part)) => Wanted::Part(part, w, h),
        (None, Some(_)) => return Err(PyValueError::new_err("part needs a size")),
    };
    // a time that is past, or none at all, is no time
    let time = seconds.map(|s| Duration::try_from_secs_f64(s).unwrap_or(if s > 0.0 { Duration::MAX } else { Duration::ZERO }));
    let bytes = data.as_bytes();
    Ok(match py.detach(|| draw_svg(bytes, wanted, time)) {
        Ok(d) => Answer::Drawn((
            d.width,
            d.height,
            PyBytes::new(py, &d.pixels),
            d.own.0,
            d.own.1,
            d.without_text,
            d.without_pictures,
        )),
        Err(reason) => Answer::Refused(reason),
    })
}

/// How often this process read the font folders of the system: 0 or 1.
#[pyfunction]
fn font_reads() -> usize {
    conui_svg::FONT_READS.load(Ordering::Relaxed)
}

#[pymodule(gil_used = false)]
fn console_ui_svg(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let version = env!("CARGO_PKG_VERSION").replace("-alpha.", "a").replace("-beta.", "b").replace("-rc.", "rc");
    m.add("__version__", version)?;
    m.add("SVG_ABI", conui_svg::SVG_ABI)?;
    m.add("MAX_BYTES", conui_svg::MAX_BYTES)?;
    m.add_function(wrap_pyfunction!(draw, m)?)?;
    m.add_function(wrap_pyfunction!(font_reads, m)?)?;
    Ok(())
}

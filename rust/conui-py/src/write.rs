//! Writing cells into the four buffer lists: `Screen._run`, `_run_seq`,
//! `_mend`, and the whole of `Screen.text` and `Screen.fill` for the cases
//! they handle (see `console_ui/screen.py` for the rules).
//!
//! Compared with `!=` cell by cell; a cell that differs in any list is
//! written there and marked dirty. (The Python code assigns a whole slice
//! when any of its cells differs; the cells that compare equal then get
//! equal objects, so the buffer reads the same.) In frame mode (`blind`)
//! everything is written and nothing is compared or marked.

use pyo3::exceptions::PyRuntimeError;
use pyo3::ffi;
use pyo3::prelude::*;

use crate::oracle::PyProps;
use crate::ustr::{self, Gl};
use conui_core::width;

type Obj = *mut ffi::PyObject;

enum Src {
    Keep,
    One(Obj),
    Seq(Obj),
    Owned(Vec<Py<PyAny>>),
    /// items `off ..` of a list or tuple
    SeqAt(Obj, usize),
    /// glyphs as ranges of a Rust string (compared by code point, made into
    /// `str` objects only where written) or the caller's own objects
    Glyphs(String, Vec<Gc>),
}

/// One glyph of `Src::Glyphs`.
#[derive(Clone, Copy)]
enum Gc {
    Obj(Obj),
    Span(usize, usize),
}

impl Src {
    fn get(&self, k: usize) -> Obj {
        match self {
            Src::Keep => std::ptr::null_mut(),
            Src::One(o) => *o,
            Src::Seq(l) => unsafe { ffi::PyList_GET_ITEM(*l, k as ffi::Py_ssize_t) },
            Src::Owned(v) => v[k].as_ptr(),
            Src::SeqAt(o, off) => unsafe {
                if ffi::PyList_CheckExact(*o) != 0 {
                    ffi::PyList_GET_ITEM(*o, (off + k) as ffi::Py_ssize_t)
                } else {
                    ffi::PyTuple_GET_ITEM(*o, (off + k) as ffi::Py_ssize_t)
                }
            },
            Src::Glyphs(..) => std::ptr::null_mut(),
        }
    }
}

fn is_list(o: Obj, n: usize) -> bool {
    unsafe { ffi::PyList_CheckExact(o) != 0 && ffi::PyList_GET_SIZE(o) as usize == n }
}

pub(crate) fn py_str(py: Python<'_>, t: &str) -> Py<PyAny> {
    unsafe {
        Bound::from_owned_ptr(py, ffi::PyUnicode_FromStringAndSize(t.as_ptr() as *const _, t.len() as ffi::Py_ssize_t)).unbind()
    }
}

/// The UTF-8 of an exact `str`, or None.
fn utf8<'a>(o: Obj) -> Option<&'a str> {
    unsafe {
        if ffi::PyUnicode_CheckExact(o) == 0 {
            return None;
        }
        let mut n: ffi::Py_ssize_t = 0;
        let p = ffi::PyUnicode_AsUTF8AndSize(o, &mut n);
        if p.is_null() {
            ffi::PyErr_Clear();
            return None;
        }
        Some(std::str::from_utf8_unchecked(std::slice::from_raw_parts(p as *const u8, n as usize)))
    }
}

/// The buffer: four lists of `size` cells and the dirty mask.
pub(crate) struct Buf<'a, 'py> {
    py: Python<'py>,
    lists: [&'a Bound<'py, PyAny>; 4],
    dirty: &'a Bound<'py, PyAny>,
    pub(crate) size: usize,
    blind: bool,
    empty: Py<PyAny>,
}

impl<'a, 'py> Buf<'a, 'py> {
    pub(crate) fn new(py: Python<'py>, lists: [&'a Bound<'py, PyAny>; 4], dirty: &'a Bound<'py, PyAny>, blind: bool) -> Option<Self> {
        let size = unsafe { ffi::PyList_GET_SIZE(lists[0].as_ptr()) as usize };
        if !lists.iter().all(|l| is_list(l.as_ptr(), size)) {
            return None;
        }
        if !blind && !crate::lists::exact_bytearray(dirty, size) {
            return None;
        }
        Some(Buf { py, lists, dirty, size, blind, empty: py_str(py, "") })
    }

    fn check(&self, l: Obj, i: usize) -> PyResult<()> {
        if unsafe { ffi::PyList_GET_SIZE(l) as usize } <= i {
            return Err(PyRuntimeError::new_err("screen buffer changed size during a write"));
        }
        Ok(())
    }

    fn mark(&self, i: usize) -> PyResult<()> {
        if self.blind {
            return Ok(());
        }
        unsafe {
            let p = self.dirty.as_ptr();
            if ffi::PyByteArray_CheckExact(p) == 0 || ffi::PyByteArray_Size(p) as usize <= i {
                return Err(PyRuntimeError::new_err("dirty mask changed size during a write"));
            }
            *(ffi::PyByteArray_AsString(p) as *mut u8).add(i) = 1;
        }
        Ok(())
    }

    pub(crate) fn set(&self, l: Obj, i: usize, new: Obj) -> PyResult<()> {
        self.check(l, i)?;
        unsafe {
            ffi::Py_INCREF(new);
            if ffi::PyList_SetItem(l, i as ffi::Py_ssize_t, new) < 0 {
                return Err(PyErr::fetch(self.py));
            }
        }
        Ok(())
    }

    /// `cur != new` for list `l` cell `i`.
    fn differs(&self, l: Obj, i: usize, new: Obj) -> PyResult<bool> {
        self.check(l, i)?;
        unsafe {
            let cur = ffi::PyList_GET_ITEM(l, i as ffi::Py_ssize_t);
            if cur == new {
                return Ok(false);
            }
            if ffi::PyUnicode_CheckExact(cur) != 0 && ffi::PyUnicode_CheckExact(new) != 0 {
                return Ok(ffi::PyUnicode_Compare(cur, new) != 0);
            }
            if ffi::PyLong_CheckExact(cur) != 0 && ffi::PyLong_CheckExact(new) != 0 {
                return Ok(ffi::PyObject_RichCompareBool(cur, new, ffi::Py_NE) == 1);
            }
            ffi::Py_INCREF(cur);
            ffi::Py_INCREF(new);
            let r = ffi::PyObject_RichCompareBool(cur, new, ffi::Py_NE);
            ffi::Py_DECREF(cur);
            ffi::Py_DECREF(new);
            if r < 0 {
                return Err(PyErr::fetch(self.py));
            }
            Ok(r == 1)
        }
    }

    /// Glyph `i` (an exact `str`), or None.
    fn glyph<'s>(&self, i: usize) -> Option<Gl<'s>> {
        if i >= unsafe { ffi::PyList_GET_SIZE(self.lists[0].as_ptr()) as usize } {
            return None;
        }
        ustr::glyph(unsafe { ffi::PyList_GET_ITEM(self.lists[0].as_ptr(), i as ffi::Py_ssize_t) })
    }

    /// `_run`'s repair check for a write of `b .. e`: a placeholder after
    /// it, or a glyph before it that is not ASCII.
    fn needs_mend(&self, b: usize, e: usize) -> bool {
        (e < self.size && self.glyph(e).is_some_and(|g| g.is_empty()))
            || (b > 0 && self.glyph(b - 1).is_none_or(|g| !g.is_ascii()))
    }

    fn blank(&self, i: usize) -> PyResult<()> {
        let sp = py_str(self.py, " ");
        self.set(self.lists[0].as_ptr(), i, sp.as_ptr())?;
        self.mark(i)
    }

    /// `_run`'s check, then `_mend(b, e)`: blank the half of a wide glyph
    /// the write of `b .. e` cuts off. False: a glyph is not a `str`.
    pub(crate) fn mend(&self, props: &mut PyProps, b: usize, e: usize) -> PyResult<bool> {
        let ge_empty = if e < self.size {
            match self.glyph(e) {
                Some(g) => g.is_empty(),
                None => return Ok(false),
            }
        } else {
            false
        };
        let before = if b > 0 { self.glyph(b - 1) } else { ustr::glyph(self.empty.as_ptr()) };
        let Some(gb) = before else { return Ok(false) };
        if ge_empty {
            self.blank(e)?;
        }
        if b > 0 && !gb.is_empty() && !gb.is_ascii() && width::str_width(props, &gb) == 2 {
            self.blank(b - 1)?;
        }
        props.check()?;
        Ok(true)
    }

    /// Write cells `start + k * step` for `k < n` from the four sources.
    fn write(&self, start: usize, step: usize, n: usize, srcs: &[Src; 4]) -> PyResult<()> {
        let mut changed = vec![false; if self.blind { 0 } else { n }];
        for (li, src) in srcs.iter().enumerate() {
            if matches!(src, Src::Keep) {
                continue;
            }
            let l = self.lists[li].as_ptr();
            if let Src::Glyphs(text, gs) = src {
                for k in 0..n {
                    let i = start + k * step;
                    self.check(l, i)?;
                    let cur = unsafe { ffi::PyList_GET_ITEM(l, i as ffi::Py_ssize_t) };
                    match gs[k] {
                        Gc::Obj(o) => {
                            if self.blind {
                                self.set(l, i, o)?;
                            } else if self.differs(l, i, o)? {
                                self.set(l, i, o)?;
                                changed[k] = true;
                            }
                        }
                        Gc::Span(a, e) => {
                            let t = &text[a..e];
                            if !self.blind && ustr::eq(cur, t) {
                                continue;
                            }
                            let o = py_str(self.py, t);
                            self.set(l, i, o.as_ptr())?;
                            if !self.blind {
                                changed[k] = true;
                            }
                        }
                    }
                }
                continue;
            }
            if let (Src::One(o), false, 1) = (src, self.blind, step) {
                // one value for the whole run: scan the item array for the
                // cells that do not hold it, compare and write only those
                let o = *o;
                let mut k = 0;
                while k < n {
                    let size = unsafe { ffi::PyList_GET_SIZE(l) as usize };
                    if start + n > size {
                        return Err(PyRuntimeError::new_err("screen buffer changed size during a write"));
                    }
                    let items = unsafe { std::slice::from_raw_parts((*(l as *mut ffi::PyListObject)).ob_item.add(start), n) };
                    match items[k..].iter().position(|&p| p != o) {
                        None => break,
                        Some(d) => k += d,
                    }
                    if self.differs(l, start + k, o)? {
                        self.set(l, start + k, o)?;
                        changed[k] = true;
                    }
                    k += 1;
                }
                continue;
            }
            for (k, ch) in (0..n).zip(changed.iter_mut().map(Some).chain(std::iter::repeat_with(|| None))) {
                let i = start + k * step;
                let new = src.get(k);
                // the usual case first: the cell already holds this object
                // (read straight from the list's item array; the size is
                // checked first and nothing between here and the read runs
                // Python code)
                if !self.blind && unsafe { ffi::PyList_GET_SIZE(l) as usize } > i {
                    let cur = unsafe { *(*(l as *mut ffi::PyListObject)).ob_item.add(i) };
                    if cur == new {
                        continue;
                    }
                }
                if self.blind {
                    self.set(l, i, new)?;
                } else if self.differs(l, i, new)? {
                    self.set(l, i, new)?;
                    if let Some(c) = ch {
                        *c = true;
                    }
                }
            }
        }
        for (k, c) in changed.iter().enumerate() {
            if *c {
                self.mark(start + k * step)?;
            }
        }
        Ok(())
    }
}

/// A colour or attribute source. `seq`: the `_run_seq` rules (one value
/// must be an exact `str`, or `int` for the attributes; a sequence must be
/// a list of `n`); else `_run`'s (any one value).
fn value(v: &Bound<'_, PyAny>, n: usize, seq: bool, attr: bool) -> Option<Src> {
    let o = v.as_ptr();
    if !attr && v.is_none() {
        return Some(Src::Keep);
    }
    if !seq {
        return Some(Src::One(o));
    }
    if is_list(o, n) {
        return Some(Src::Seq(o));
    }
    let one = unsafe {
        if attr { ffi::PyLong_CheckExact(o) != 0 } else { ffi::PyUnicode_CheckExact(o) != 0 }
    };
    if one { Some(Src::One(o)) } else { None }
}

/// The glyph source of `_run`: a list of `n` cells, or a `str` of `n` code
/// points (one cell each).
fn glyph_src(py: Python<'_>, want: &Bound<'_, PyAny>, n: usize) -> Option<Src> {
    let o = want.as_ptr();
    if is_list(o, n) {
        return Some(Src::Seq(o));
    }
    let s = utf8(o)?;
    let v: Vec<Py<PyAny>> = s.chars().map(|c| py_str(py, c.encode_utf8(&mut [0u8; 4]))).collect();
    if v.len() != n {
        return None;
    }
    Some(Src::Owned(v))
}

/// `_run` (`seq` False, after its wide-glyph repair) or `_run_seq` (`seq`
/// True, after `_mend`). False, having changed nothing: not handled here.
#[pyfunction]
#[pyo3(signature = (ch, fg, bg, at, dirty, start, step, n, want, fgv, bgv, atv, blind, seq))]
#[allow(clippy::too_many_arguments)]
pub fn write_cells(
    py: Python<'_>,
    ch: &Bound<'_, PyAny>,
    fg: &Bound<'_, PyAny>,
    bg: &Bound<'_, PyAny>,
    at: &Bound<'_, PyAny>,
    dirty: &Bound<'_, PyAny>,
    start: usize,
    step: usize,
    n: usize,
    want: &Bound<'_, PyAny>,
    fgv: &Bound<'_, PyAny>,
    bgv: &Bound<'_, PyAny>,
    atv: &Bound<'_, PyAny>,
    blind: bool,
    seq: bool,
) -> PyResult<bool> {
    if n == 0 {
        return Ok(true);
    }
    let Some(buf) = Buf::new(py, [ch, fg, bg, at], dirty, blind) else { return Ok(false) };
    if step == 0 || start + (n - 1) * step >= buf.size {
        return Ok(false);
    }
    let Some(g) = glyph_src(py, want, n) else { return Ok(false) };
    let (Some(f), Some(b), Some(a)) = (value(fgv, n, seq, false), value(bgv, n, seq, false), value(atv, n, seq, true)) else {
        return Ok(false);
    };
    buf.write(start, step, n, &[g, f, b, a])?;
    Ok(true)
}

/// `clean()` of one character.
pub(crate) fn clean_char(c: char) -> char {
    match c as u32 {
        0x09..=0x0D => ' ',
        0..=0x1F | 0x7F..=0x9F => '\u{FFFD}',
        _ => c,
    }
}

/// The cells of a `str` for drawing: the cleaned text and its cell spans.
fn str_cells(props: &mut PyProps, o: Obj) -> Option<(String, Vec<Gc>)> {
    let t = ustr::text(o)?;
    let cleaned: String = if t.chars().any(|c| clean_char(c) != c) {
        t.chars().map(clean_char).collect()
    } else {
        t.into_owned()
    };
    let spans: Vec<Gc> = if cleaned.is_ascii() {
        (0..cleaned.len()).map(|i| Gc::Span(i, i + 1)).collect()
    } else {
        width::cell_spans(props, &cleaned).into_iter().map(|(a, e)| Gc::Span(a, e)).collect()
    };
    Some((cleaned, spans))
}

fn gc_empty(g: &Gc) -> bool {
    match *g {
        Gc::Span(a, e) => a == e,
        Gc::Obj(o) => ustr::eq(o, ""),
    }
}

/// `_clip_row` for cells `cs`: the part inside `x0 .. x1` (columns of the
/// row starting at `x`), a cut placeholder at the left or a glyph whose
/// placeholder is cut at the right made a blank. Returns the offset of the
/// first cell kept and the cells.
fn clip_cells(text: &mut String, cs: &[Gc], x: i64, x0: i64, x1: i64) -> (usize, Vec<Gc>) {
    let lo = (x0 - x) as usize;
    let hi = (x1 - x) as usize;
    let mut want: Vec<Gc> = cs[lo..hi].to_vec();
    let blank = |text: &mut String| {
        let p = text.len();
        text.push(' ');
        Gc::Span(p, p + 1)
    };
    if gc_empty(&want[0]) {
        want[0] = blank(text);
    }
    if hi < cs.len() && gc_empty(&cs[hi]) {
        let last = want.len() - 1;
        want[last] = blank(text);
    }
    (lo, want)
}

/// `Screen.text` without `clip` (the caller fits the text first when it
/// has one). `clip_rect` is `(_cx0, _cy0, _cx1, _cy1)`. False, having
/// changed nothing: not handled here.
#[pyfunction]
#[pyo3(signature = (ch, fg, bg, at, dirty, x, y, s, fgv, bgv, atv, clip_rect, cols, blind))]
#[allow(clippy::too_many_arguments)]
pub fn text_row(
    py: Python<'_>,
    ch: &Bound<'_, PyAny>,
    fg: &Bound<'_, PyAny>,
    bg: &Bound<'_, PyAny>,
    at: &Bound<'_, PyAny>,
    dirty: &Bound<'_, PyAny>,
    x: i64,
    y: i64,
    s: &Bound<'_, PyAny>,
    fgv: &Bound<'_, PyAny>,
    bgv: &Bound<'_, PyAny>,
    atv: &Bound<'_, PyAny>,
    clip_rect: (i64, i64, i64, i64),
    cols: i64,
    blind: bool,
) -> PyResult<bool> {
    let (cx0, cy0, cx1, cy1) = clip_rect;
    if unsafe { ffi::PyUnicode_CheckExact(s.as_ptr()) } == 0 {
        return Ok(false);
    }
    if !(cy0 <= y && y < cy1) {
        return Ok(true);
    }
    let Some(buf) = Buf::new(py, [ch, fg, bg, at], dirty, blind) else { return Ok(false) };
    let mut props = PyProps::new(py);
    let Some((mut text, cs)) = str_cells(&mut props, s.as_ptr()) else { return Ok(false) };
    props.check()?;
    let n = cs.len() as i64;
    let x0 = cx0.max(x);
    let x1 = cx1.min(x + n);
    if x1 <= x0 {
        return Ok(true);
    }
    let (_, want) = clip_cells(&mut text, &cs, x, x0, x1);
    let m = want.len();
    let b = (y * cols + x0) as usize;
    if b + m > buf.size {
        return Ok(false);
    }
    let (Some(f), Some(bk), Some(a)) = (value(fgv, m, false, false), value(bgv, m, false, false), value(atv, m, false, true)) else {
        return Ok(false);
    };
    if buf.needs_mend(b, b + m) && !buf.mend(&mut props, b, b + m)? {
        return Ok(false);
    }
    buf.write(b, 1, m, &[Src::Glyphs(text, want), f, bk, a])?;
    Ok(true)
}

/// The row loop of `Screen.fill`: `row` (a list of `n` cells) written from
/// column `x0` of each row `y0 .. y1`, each row as `_run` writes it.
#[pyfunction]
#[pyo3(signature = (ch, fg, bg, at, dirty, x0, y0, y1, row, fgv, bgv, atv, cols, blind))]
#[allow(clippy::too_many_arguments)]
pub fn fill_rows(
    py: Python<'_>,
    ch: &Bound<'_, PyAny>,
    fg: &Bound<'_, PyAny>,
    bg: &Bound<'_, PyAny>,
    at: &Bound<'_, PyAny>,
    dirty: &Bound<'_, PyAny>,
    x0: i64,
    y0: i64,
    y1: i64,
    row: &Bound<'_, PyAny>,
    fgv: &Bound<'_, PyAny>,
    bgv: &Bound<'_, PyAny>,
    atv: &Bound<'_, PyAny>,
    cols: usize,
    blind: bool,
) -> PyResult<bool> {
    if y1 <= y0 {
        return Ok(true);
    }
    if x0 < 0 || y0 < 0 {
        return Ok(false);
    }
    let (x0, y0, y1) = (x0 as usize, y0 as usize, y1 as usize);
    let Some(buf) = Buf::new(py, [ch, fg, bg, at], dirty, blind) else { return Ok(false) };
    let n = unsafe {
        if ffi::PyList_CheckExact(row.as_ptr()) == 0 {
            return Ok(false);
        }
        ffi::PyList_GET_SIZE(row.as_ptr()) as usize
    };
    if n == 0 {
        return Ok(true);
    }
    if (y1 - 1) * cols + x0 + n > buf.size {
        return Ok(false);
    }
    let cells: Vec<Py<PyAny>> = (0..n)
        .map(|k| unsafe { Bound::from_borrowed_ptr(py, ffi::PyList_GET_ITEM(row.as_ptr(), k as ffi::Py_ssize_t)).unbind() })
        .collect();
    let (Some(f), Some(bk), Some(a)) = (value(fgv, n, false, false), value(bgv, n, false, false), value(atv, n, false, true)) else {
        return Ok(false);
    };
    let srcs = [Src::Owned(cells), f, bk, a];
    let mut props = PyProps::new(py);
    for yy in y0..y1 {
        let b = yy * cols + x0;
        let e = b + n;
        if buf.needs_mend(b, e) && !buf.mend(&mut props, b, e)? {
            return Err(PyRuntimeError::new_err("screen buffer holds a glyph that is not a str"));
        }
        buf.write(b, 1, n, &srcs)?;
    }
    Ok(true)
}

/// A value of `Screen.cells`: None keeps the colour, one value (an exact
/// `str` colour or `int` attribute), or a list or tuple of one per column.
enum Val {
    One(Src),
    Seq(Obj, usize),
}

fn cells_val(v: &Bound<'_, PyAny>, attr: bool) -> Option<Val> {
    let o = v.as_ptr();
    unsafe {
        if !attr && v.is_none() {
            return Some(Val::One(Src::Keep));
        }
        if (attr && ffi::PyLong_CheckExact(o) != 0) || (!attr && ffi::PyUnicode_CheckExact(o) != 0) {
            return Some(Val::One(Src::One(o)));
        }
        if ffi::PyList_CheckExact(o) != 0 {
            return Some(Val::Seq(o, ffi::PyList_GET_SIZE(o) as usize));
        }
        if ffi::PyTuple_CheckExact(o) != 0 {
            return Some(Val::Seq(o, ffi::PyTuple_GET_SIZE(o) as usize));
        }
    }
    None
}

/// `_norm_cells` for a list or tuple of exact `str` cells: the caller's
/// own objects where a cell stays as it is. None: a cell is not an exact
/// `str` (Python turns it into one).
fn norm_cells(props: &mut PyProps, seq: Obj, text: &mut String) -> Option<Vec<Gc>> {
    let (n, list) = unsafe {
        if ffi::PyList_CheckExact(seq) != 0 {
            (ffi::PyList_GET_SIZE(seq) as usize, true)
        } else if ffi::PyTuple_CheckExact(seq) != 0 {
            (ffi::PyTuple_GET_SIZE(seq) as usize, false)
        } else {
            return None;
        }
    };
    // (cell, its width; -1 for the empty placeholder)
    let mut cells: Vec<(Gc, i64)> = Vec::with_capacity(n);
    let mut prev: Option<(Obj, (Gc, i64))> = None;
    for k in 0..n {
        let o = unsafe {
            if list { ffi::PyList_GET_ITEM(seq, k as ffi::Py_ssize_t) } else { ffi::PyTuple_GET_ITEM(seq, k as ffi::Py_ssize_t) }
        };
        if let Some((po, cell)) = prev {
            if po == o {
                cells.push(cell); // the same object as the cell before
                continue;
            }
        }
        let g = ustr::glyph(o)?;
        if g.is_empty() {
            cells.push((Gc::Obj(o), -1));
        } else if g.chars().any(|c| clean_char(c) != c) {
            let p = text.len();
            text.extend(g.chars().map(clean_char));
            let w = width::str_width(props, &text[p..]) as i64;
            cells.push((Gc::Span(p, text.len()), w));
        } else {
            cells.push((Gc::Obj(o), width::str_width(props, &g) as i64));
        }
        prev = Some((o, *cells.last().unwrap()));
    }
    let mut res = Vec::with_capacity(n);
    let mut blank: Option<Gc> = None;
    let mut k = 0;
    while k < n {
        let (c, w) = cells[k];
        if w == 1 {
            res.push(c);
        } else if w == 2 && k + 1 < n && cells[k + 1].1 == -1 {
            res.push(c);
            res.push(cells[k + 1].0);
            k += 1;
        } else {
            let b = *blank.get_or_insert_with(|| {
                let p = text.len();
                text.push(' ');
                Gc::Span(p, p + 1)
            });
            res.push(b);
        }
        k += 1;
    }
    Some(res)
}

/// `Screen.cells` with `bulk` on. False, having changed nothing: not
/// handled here (including a value sequence of the wrong length, which
/// Python reports).
#[pyfunction]
#[pyo3(signature = (ch, fg, bg, at, dirty, x, y, chars, fgv, bgv, atv, clip_rect, cols, blind))]
#[allow(clippy::too_many_arguments)]
pub fn cells_row(
    py: Python<'_>,
    ch: &Bound<'_, PyAny>,
    fg: &Bound<'_, PyAny>,
    bg: &Bound<'_, PyAny>,
    at: &Bound<'_, PyAny>,
    dirty: &Bound<'_, PyAny>,
    x: i64,
    y: i64,
    chars: &Bound<'_, PyAny>,
    fgv: &Bound<'_, PyAny>,
    bgv: &Bound<'_, PyAny>,
    atv: &Bound<'_, PyAny>,
    clip_rect: (i64, i64, i64, i64),
    cols: i64,
    blind: bool,
) -> PyResult<bool> {
    let (cx0, cy0, cx1, cy1) = clip_rect;
    let (Some(fv), Some(bv), Some(av)) = (cells_val(fgv, false), cells_val(bgv, false), cells_val(atv, true)) else {
        return Ok(false);
    };
    let mut props = PyProps::new(py);
    let o = chars.as_ptr();
    let (mut text, cs) = if unsafe { ffi::PyUnicode_CheckExact(o) } != 0 {
        match str_cells(&mut props, o) {
            Some(v) => v,
            None => return Ok(false),
        }
    } else {
        let mut text = String::new();
        match norm_cells(&mut props, o, &mut text) {
            Some(v) => (text, v),
            None => return Ok(false),
        }
    };
    props.check()?;
    let n = cs.len();
    for v in [&fv, &bv, &av] {
        if let Val::Seq(_, len) = v {
            if *len != n {
                return Ok(false);
            }
        }
    }
    if !(cy0 <= y && y < cy1) {
        return Ok(true);
    }
    let Some(buf) = Buf::new(py, [ch, fg, bg, at], dirty, blind) else { return Ok(false) };
    let x0 = cx0.max(x);
    let x1 = cx1.min(x + n as i64);
    if x1 <= x0 {
        return Ok(true);
    }
    let (lo, want) = clip_cells(&mut text, &cs, x, x0, x1);
    let b = (y * cols + x0) as usize;
    let m = want.len();
    if b + m > buf.size {
        return Ok(false);
    }
    let src = |v: Val| match v {
        Val::One(s) => s,
        Val::Seq(o, _) => Src::SeqAt(o, lo),
    };
    if !buf.mend(&mut props, b, b + m)? {
        return Ok(false);
    }
    buf.write(b, 1, m, &[Src::Glyphs(text, want), src(fv), src(bv), src(av)])?;
    Ok(true)
}

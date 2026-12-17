//! `Screen._render_lean` (the current lean wire) in Rust.
//!
//! The Python method stays the reference; this is a line-by-line port of
//! its loop. Colour parameters come from render()'s own caches (`fgp_cache`,
//! `bgp_cache`, plain dicts) and, on a miss, from its `fgp` / `bgp`
//! functions, so palette, shading and colour-mode rules stay in Python. The
//! SGR strings are composed here exactly as `sgr_new`, `sgr_fg`, `sgr_bg`,
//! `sgr_fgbg` and `_sgr_to` compose them.
//!
//! Anything the kernel does not handle (a glyph that is not a `str`, an
//! attribute that is not an `int`) makes it return `None` before it has
//! changed anything but those caches; the caller then runs the Python code.

use std::collections::HashMap;
use std::rc::Rc;

use conui_core::colour::{self, Mode};
use conui_core::wire::{self, VISIBLE_ON_BLANK as V};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::oracle::PyProps;
use crate::ustr::Gl;

pub enum Stop {
    Py(PyErr),
    Unsupported,
}

impl From<PyErr> for Stop {
    fn from(e: PyErr) -> Self {
        Stop::Py(e)
    }
}

type R<T> = Result<T, Stop>;
type Obj = *mut ffi::PyObject;

const SP8: &str = "        ";

/// Hasher for pointer keys (FxHash's multiply): the default SipHash costs
/// more than the lookups it serves.
#[derive(Default, Clone, Copy)]
struct PtrHash(u64);

impl std::hash::Hasher for PtrHash {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.0 = (self.0.rotate_left(5) ^ b as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
        }
    }
    fn write_usize(&mut self, n: usize) {
        self.0 = (self.0.rotate_left(5) ^ n as u64).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
}

type PtrMap<V> = HashMap<usize, V, std::hash::BuildHasherDefault<PtrHash>>;

/// Colour parameters by role name, kept on the `Screen` from frame to frame
/// (`Screen._core_cc`) and dropped with render()'s own caches when the
/// palette or the colour mode changes.
#[pyclass]
pub struct Colours {
    mode: Mode,
    keep: f64,
    cap: usize,
    f: HashMap<String, Box<str>>,
    b: HashMap<String, Box<str>>,
}

#[pymethods]
impl Colours {
    #[new]
    fn new(mode: &str, keep: f64, cap: usize) -> Self {
        let mode = match mode {
            "256" => Mode::X256,
            "16" => Mode::X16,
            _ => Mode::True,
        };
        Colours { mode, keep, cap, f: HashMap::new(), b: HashMap::new() }
    }

    fn __len__(&self) -> usize {
        self.f.len() + self.b.len()
    }
}

struct Ctx<'py> {
    py: Python<'py>,
    ch: Obj,
    fg: Obj,
    bg: Obj,
    at: Obj,
    fgp_cache: Bound<'py, PyDict>,
    bgp_cache: Bound<'py, PyDict>,
    fgp: Bound<'py, PyAny>,
    bgp: Bound<'py, PyAny>,
    memo_f: PtrMap<Rc<str>>,
    memo_b: PtrMap<Rc<str>>,
    seq_f: PtrMap<Rc<str>>,
    seq_b: PtrMap<Rc<str>>,
    props: PyProps<'py>,
    cc: PyRefMut<'py, Colours>,
    palette: Bound<'py, PyAny>,
}

fn item(l: Obj, i: usize) -> R<Obj> {
    unsafe {
        if i >= ffi::PyList_GET_SIZE(l) as usize {
            return Err(Stop::Py(pyo3::exceptions::PyRuntimeError::new_err(
                "screen buffer changed size during render",
            )));
        }
        Ok(ffi::PyList_GET_ITEM(l, i as ffi::Py_ssize_t))
    }
}

/// UTF-8 of a `str` object. The object is held by a buffer list for the
/// whole call and nothing called from here changes the lists.
fn utf8<'a>(o: Obj) -> R<&'a str> {
    unsafe {
        if ffi::PyUnicode_CheckExact(o) == 0 {
            return Err(Stop::Unsupported);
        }
        let mut n: ffi::Py_ssize_t = 0;
        let p = ffi::PyUnicode_AsUTF8AndSize(o, &mut n);
        if p.is_null() {
            ffi::PyErr_Clear();
            return Err(Stop::Unsupported);
        }
        Ok(std::str::from_utf8_unchecked(std::slice::from_raw_parts(p as *const u8, n as usize)))
    }
}

/// `a == b` for two colour values (identity first, `str` without Python
/// code, anything else through `==`).
fn obj_eq(py: Python<'_>, a: Obj, b: Option<Obj>) -> R<bool> {
    let Some(b) = b else { return Ok(false) };
    if a == b {
        return Ok(true);
    }
    unsafe {
        if ffi::PyUnicode_CheckExact(a) != 0 && ffi::PyUnicode_CheckExact(b) != 0 {
            return Ok(ffi::PyUnicode_Compare(a, b) == 0);
        }
        let r = ffi::PyObject_RichCompareBool(a, b, ffi::Py_EQ);
        if r < 0 {
            return Err(Stop::Py(PyErr::fetch(py)));
        }
        Ok(r == 1)
    }
}

impl<'py> Ctx<'py> {
    fn glyph<'a>(&self, i: usize) -> R<Gl<'a>> {
        crate::ustr::glyph(item(self.ch, i)?).ok_or(Stop::Unsupported)
    }

    fn fgo(&self, i: usize) -> R<Obj> {
        item(self.fg, i)
    }

    fn bgo(&self, i: usize) -> R<Obj> {
        item(self.bg, i)
    }

    fn attr(&self, i: usize) -> R<i64> {
        let o = item(self.at, i)?;
        unsafe {
            if ffi::PyLong_CheckExact(o) == 0 {
                return Err(Stop::Unsupported);
            }
            let v = ffi::PyLong_AsLongLong(o);
            if v == -1 && !ffi::PyErr_Occurred().is_null() {
                ffi::PyErr_Clear();
                return Err(Stop::Unsupported);
            }
            Ok(v)
        }
    }

    /// RGB of an exact-`str` role, as `resolve_color` gives it, or `None`
    /// when the case is not one handled here (Python then answers).
    fn resolve(&self, o: Obj, s: &str) -> R<Option<(i64, i64, i64)>> {
        let (name, keep) = match s.strip_prefix('~') {
            Some(rest) => (Some(rest), self.cc.keep),
            None => (None, 1.0),
        };
        let key: Bound<'py, PyAny> = match name {
            Some(rest) => PyString::new(self.py, rest).into_any(),
            None => unsafe { Bound::from_borrowed_ptr(self.py, o) },
        };
        let val = if let Ok(d) = self.palette.cast::<PyDict>() {
            if self.palette.get_type().is(self.py.get_type::<PyDict>()) {
                d.get_item(&key)?.unwrap_or_else(|| key.clone())
            } else {
                self.palette.call_method1("get", (&key, &key))?
            }
        } else {
            self.palette.call_method1("get", (&key, &key))?
        };
        let Ok(v) = val.cast::<PyString>() else { return Ok(None) };
        if !val.get_type().is(self.py.get_type::<PyString>()) {
            return Ok(None);
        }
        let Some(rgb) = colour::hex_to_rgb(v.to_str()?) else { return Ok(None) };
        Ok(Some(if keep == 1.0 { rgb } else { colour::shade(rgb, keep) }))
    }

    /// The parameter from render()'s Python cache or function.
    fn py_param(&self, o: Obj, back: bool) -> R<Rc<str>> {
        let obj = unsafe { Bound::from_borrowed_ptr(self.py, o) };
        let cache = if back { &self.bgp_cache } else { &self.fgp_cache };
        let hit = match cache.get_item(&obj) {
            Ok(v) => v.filter(|v| v.is_truthy().unwrap_or(false)),
            Err(_) => None,
        };
        let v = match hit {
            Some(v) => v,
            None => (if back { &self.bgp } else { &self.fgp }).call1((obj,))?,
        };
        Ok(Rc::from(v.extract::<&str>().map_err(|_| Stop::Unsupported)?))
    }

    fn param(&mut self, o: Obj, back: bool) -> R<Rc<str>> {
        let key = o as usize;
        let memo = if back { &self.memo_b } else { &self.memo_f };
        if let Some(p) = memo.get(&key) {
            return Ok(p.clone());
        }
        let p = if unsafe { ffi::PyUnicode_CheckExact(o) } != 0 {
            let s = utf8(o)?;
            let got = (if back { &self.cc.b } else { &self.cc.f }).get(s).map(|p| Rc::<str>::from(&**p));
            match got {
                Some(p) => p,
                None => {
                    let p: Rc<str> = match self.resolve(o, s)? {
                        Some(rgb) => Rc::from(colour::param(self.cc.mode, back, rgb)),
                        None => self.py_param(o, back)?,
                    };
                    let cap = self.cc.cap;
                    let m = if back { &mut self.cc.b } else { &mut self.cc.f };
                    if m.len() < cap {
                        m.insert(s.to_string(), Box::from(&*p));
                    }
                    p
                }
            }
        } else {
            self.py_param(o, back)?
        };
        let memo = if back { &mut self.memo_b } else { &mut self.memo_f };
        memo.insert(key, p.clone());
        Ok(p)
    }

    fn sgr(&mut self, fg: Obj, bg: Obj, at: i64) -> R<String> {
        let pf = self.param(fg, false)?;
        let pb = self.param(bg, true)?;
        let mut s = String::with_capacity(pf.len() + pb.len() + 8);
        s.push_str("\x1b[0;");
        s.push_str(&pf);
        s.push(';');
        s.push_str(&pb);
        s.push('m');
        wire::push_attr_sgr(&mut s, at);
        Ok(s)
    }

    fn sgr_fg(&mut self, fg: Obj) -> R<Rc<str>> {
        if let Some(s) = self.seq_f.get(&(fg as usize)) {
            return Ok(s.clone());
        }
        let s: Rc<str> = Rc::from(format!("\x1b[{}m", self.param(fg, false)?));
        self.seq_f.insert(fg as usize, s.clone());
        Ok(s)
    }

    fn sgr_bg(&mut self, bg: Obj) -> R<Rc<str>> {
        if let Some(s) = self.seq_b.get(&(bg as usize)) {
            return Ok(s.clone());
        }
        let s: Rc<str> = Rc::from(format!("\x1b[{}m", self.param(bg, true)?));
        self.seq_b.insert(bg as usize, s.clone());
        Ok(s)
    }

    fn sgr_fgbg(&mut self, fg: Obj, bg: Obj) -> R<String> {
        Ok(format!("\x1b[{};{}m", self.param(fg, false)?, self.param(bg, true)?))
    }

    /// `_sgr_to`.
    #[allow(clippy::too_many_arguments)]
    fn sgr_to(&mut self, cfg: Option<Obj>, cbg: Option<Obj>, cat: i64, fg: Obj, bg: Obj, at: i64) -> R<String> {
        let mut parts: Vec<String> = Vec::new();
        if at != cat {
            let delta = wire::attr_params(cat, at);
            if !delta.is_empty() {
                parts.push(delta);
            }
        }
        if !obj_eq(self.py, fg, cfg)? {
            let f = self.param(fg, false)?;
            let same = match cfg {
                Some(c) => *self.param(c, false)? == *f,
                None => false,
            };
            if !same {
                parts.push(f.to_string());
            }
        }
        if !obj_eq(self.py, bg, cbg)? {
            let b = self.param(bg, true)?;
            let same = match cbg {
                Some(c) => *self.param(c, true)? == *b,
                None => false,
            };
            if !same {
                parts.push(b.to_string());
            }
        }
        if parts.is_empty() {
            return Ok(String::new());
        }
        let new = format!("\x1b[{}m", parts.join(";"));
        let full = self.sgr(fg, bg, at)?;
        Ok(if full.len() < new.len() { full } else { new })
    }

    fn join(&self, s: usize, e: usize) -> R<String> {
        let mut t = String::new();
        for i in s..e {
            t.push_str(&self.glyph(i)?);
        }
        Ok(t)
    }

    fn run_end_x(&self, cols: usize, le: usize, ly: usize, plain: bool) -> R<Option<i64>> {
        if !plain || le >= (ly + 1) * cols || self.glyph(le)?.is_empty() {
            return Ok(None);
        }
        Ok(Some((le - ly * cols) as i64))
    }
}

fn find(b: &[u8], v: u8, s: usize, e: usize) -> Option<usize> {
    if s >= e {
        return None;
    }
    b[s..e].iter().position(|&x| x == v).map(|p| p + s)
}

/// Is `t` ASCII with one character for each of its `n` cells?
fn plain_text(t: &str, n: usize) -> bool {
    t.is_ascii() && t.len() == n
}

pub struct Args<'py> {
    pub ch: Bound<'py, PyAny>,
    pub fg: Bound<'py, PyAny>,
    pub bg: Bound<'py, PyAny>,
    pub at: Bound<'py, PyAny>,
    pub dirty: Vec<u8>,
    pub pics: Option<Vec<u8>>,
    pub cols: usize,
    pub rows: usize,
    pub every: bool,
    pub through: bool,
    pub rep: bool,
    pub carry: bool,
    pub short: bool,
    pub erase: bool,
    pub fgp_cache: Bound<'py, PyDict>,
    pub bgp_cache: Bound<'py, PyDict>,
    pub fgp: Bound<'py, PyAny>,
    pub bgp: Bound<'py, PyAny>,
    pub cc: PyRefMut<'py, Colours>,
    pub palette: Bound<'py, PyAny>,
}

/// The loop of `_render_lean`. Returns the text to append (with its closing
/// `ESC[0m`, empty when nothing was sent) and where the cursor is left.
pub fn render_lean(py: Python<'_>, a: Args<'_>) -> R<(String, Option<(i64, i64)>)> {
    let cols = a.cols;
    let n = cols * a.rows;
    for l in [&a.ch, &a.fg, &a.bg, &a.at] {
        if !crate::lists::exact_list(l, n) {
            return Err(Stop::Unsupported);
        }
    }
    if a.dirty.len() < n || a.pics.as_ref().is_some_and(|p| p.len() < n) {
        return Err(Stop::Unsupported);
    }
    let mut c = Ctx {
        py,
        ch: a.ch.as_ptr(),
        fg: a.fg.as_ptr(),
        bg: a.bg.as_ptr(),
        at: a.at.as_ptr(),
        fgp_cache: a.fgp_cache,
        bgp_cache: a.bgp_cache,
        fgp: a.fgp,
        bgp: a.bgp,
        memo_f: PtrMap::default(),
        memo_b: PtrMap::default(),
        seq_f: PtrMap::default(),
        seq_b: PtrMap::default(),
        props: PyProps::new(py),
        cc: a.cc,
        palette: a.palette,
    };
    {
        let cap = c.cc.cap;
        if c.cc.f.len() >= cap {
            c.cc.f.clear();
        }
        if c.cc.b.len() >= cap {
            c.cc.b.clear();
        }
    }
    let dirty = &a.dirty[..];
    let pics = a.pics.as_deref();
    let (rep, carry, short, erase) = (a.rep, a.carry, a.short, a.erase);
    let through = a.through && short;
    let emid = erase && !rep;
    let mut o = String::new();
    let mut emitted = false;
    let mut cfg: Option<Obj> = None;
    let mut cbg: Option<Obj> = None;
    let mut cat: i64 = -1;
    let mut le: usize = 0;
    let mut ly: i64 = -1;
    let mut lplain = false;

    let rows = if a.every {
        0..a.rows
    } else {
        let Some(x) = find(dirty, 1, 0, n) else { return Ok((String::new(), None)) };
        let last = dirty[..n].iter().rposition(|&v| v == 1).unwrap();
        (x / cols)..a.rows.min(last / cols + 1)
    };
    let cw = |ch: char, p: &mut PyProps| conui_core::width::char_width(p, ch);

    for y in rows {
        let base = y * cols;
        let end = base + cols;
        let mut xo = if a.every { Some(base) } else { find(dirty, 1, base, end) };
        while let Some(mut x) = xo {
            let mut run_end = if a.every { end } else { find(dirty, 0, x, end).unwrap_or(end) };
            if c.glyph(x)?.is_empty() {
                x += 1;
                if x >= run_end {
                    xo = if run_end >= end { None } else { find(dirty, 1, run_end, end) };
                    continue;
                }
            }
            emitted = true;
            let yi = y as i64;
            // move to the run
            if ly == yi {
                if lplain && le < n && !c.glyph(le)?.is_empty() {
                    wire::push_cuf(&mut o, (x - le) as i64);
                } else {
                    wire::push_cup(&mut o, (x - base) as i64, yi);
                }
            } else if ly < 0 {
                if short {
                    wire::push_move(&mut o, None, (x - base) as i64, yi);
                } else {
                    wire::push_cup(&mut o, (x - base) as i64, yi);
                }
            } else {
                let col = (x - base) as i64;
                let d = col - (le as i64 - ly * cols as i64);
                if col != 0 && -2 < d && d < 2 {
                    let fx = c.run_end_x(cols, le, ly as usize, lplain)?;
                    wire::push_move(&mut o, fx.map(|fx| (fx, ly)), col, yi);
                } else {
                    wire::push_move(&mut o, None, col, yi);
                }
            }
            // the first cell opens the run
            let mut fg = c.fgo(x)?;
            let bg = c.bgo(x)?;
            let at = c.attr(x)?;
            let gx = c.glyph(x)?;
            if cat < 0 || !carry {
                o.push_str(&c.sgr(fg, bg, at)?);
                cfg = Some(fg);
                cbg = Some(bg);
                cat = at;
            } else if at == cat {
                if obj_eq(py, bg, cbg)? {
                    if !obj_eq(py, fg, cfg)? && (gx != " " || at & V != 0) {
                        o.push_str(&c.sgr_fg(fg)?);
                        cfg = Some(fg);
                    }
                } else if obj_eq(py, fg, cfg)? || (gx == " " && at & V == 0) {
                    o.push_str(&c.sgr_bg(bg)?);
                    cbg = Some(bg);
                } else {
                    o.push_str(&c.sgr_fgbg(fg, bg)?);
                    cfg = Some(fg);
                    cbg = Some(bg);
                }
            } else if gx != " " || (at | cat) & V != 0 {
                o.push_str(&c.sgr_to(cfg, cbg, cat, fg, bg, at)?);
                cfg = Some(fg);
                cbg = Some(bg);
                cat = at;
            } else if !obj_eq(py, bg, cbg)? {
                if x + 1 < run_end && c.attr(x + 1)? == at && c.glyph(x + 1)? != " " {
                    fg = c.fgo(x + 1)?;
                    o.push_str(&c.sgr_to(cfg, cbg, cat, fg, bg, at)?);
                    cfg = Some(fg);
                    cbg = Some(bg);
                    cat = at;
                } else {
                    let new = c.sgr_bg(bg)?;
                    if new != c.sgr_bg(cbg.unwrap())? {
                        o.push_str(&new);
                    }
                    cbg = Some(bg);
                }
            }
            let mut s = x;
            let mut scat = cat;
            let mut i0 = x + 1;
            let mut plain = true;
            let nx;
            let mut back = 0usize;
            loop {
                for i in i0..run_end {
                    let bg = c.bgo(i)?;
                    let at = c.attr(i)?;
                    let mut fg = c.fgo(i)?;
                    let g = c.glyph(i)?;
                    let new: Rc<str>;
                    if obj_eq(py, bg, cbg)? {
                        if at == cat {
                            if obj_eq(py, fg, cfg)? || (g == " " && at & V == 0) {
                                continue;
                            }
                            new = c.sgr_fg(fg)?;
                            cfg = Some(fg);
                        } else if g == " " && (at | cat) & V == 0 {
                            continue;
                        } else if carry {
                            new = c.sgr_to(cfg, cbg, cat, fg, bg, at)?.into();
                            cfg = Some(fg);
                            cat = at;
                        } else {
                            new = c.sgr(fg, bg, at)?.into();
                            cfg = Some(fg);
                            cat = at;
                        }
                    } else if at == cat {
                        if obj_eq(py, fg, cfg)? || (g == " " && at & V == 0) {
                            new = c.sgr_bg(bg)?;
                        } else {
                            new = c.sgr_fgbg(fg, bg)?.into();
                            cfg = Some(fg);
                        }
                        cbg = Some(bg);
                    } else if !carry {
                        new = c.sgr(fg, bg, at)?.into();
                        cfg = Some(fg);
                        cbg = Some(bg);
                        cat = at;
                    } else if g != " " || (at | cat) & V != 0 {
                        new = c.sgr_to(cfg, cbg, cat, fg, bg, at)?.into();
                        cfg = Some(fg);
                        cbg = Some(bg);
                        cat = at;
                    } else if i + 1 < run_end && c.attr(i + 1)? == at && c.glyph(i + 1)? != " " {
                        fg = c.fgo(i + 1)?;
                        new = c.sgr_to(cfg, cbg, cat, fg, bg, at)?.into();
                        cfg = Some(fg);
                        cbg = Some(bg);
                        cat = at;
                    } else {
                        let nb = c.sgr_bg(bg)?;
                        if nb == c.sgr_bg(cbg.unwrap())? {
                            cbg = Some(bg);
                            continue;
                        }
                        cbg = Some(bg);
                        new = nb;
                    }
                    if i > s {
                        // written straight into the output, rewritten in
                        // place when an erase or REP form applies
                        let st = o.len();
                        for k in s..i {
                            o.push_str(&c.glyph(k)?);
                        }
                        if plain && !plain_text(&o[st..], i - s) {
                            plain = false;
                        }
                        if i - s >= 5 {
                            let er = emid && scat & V == 0 && o[st..].contains(SP8);
                            if er || rep {
                                let mut t = o[st..].to_string();
                                o.truncate(st);
                                if er {
                                    t = wire::erase_mid(&t, &mut |ch| cw(ch, &mut c.props));
                                }
                                if rep {
                                    t = wire::rep_cells(&t, &mut |ch| cw(ch, &mut c.props));
                                }
                                o.push_str(&t);
                            }
                        }
                    }
                    o.push_str(&new);
                    s = i;
                    scat = cat;
                }
                let mut t = c.join(s, run_end)?;
                if plain && !plain_text(&t, run_end - s) {
                    plain = false;
                }
                let nxv = if run_end >= end { None } else { find(dirty, 1, run_end + 1, end) };
                if let Some(nxi) = nxv {
                    if nxi - run_end <= 4 && through && plain && pics.is_none_or(|p| find(p, 1, run_end, nxi).is_none()) {
                        let mut ok = true;
                        for i in run_end..nxi {
                            let g = c.glyph(i)?;
                            let mut it = g.chars();
                            let one = match (it.next(), it.next()) {
                                (Some(ch), None) => ch <= '\x7f',
                                _ => false,
                            };
                            if !one || !obj_eq(py, c.bgo(i)?, cbg)? {
                                ok = false;
                                break;
                            }
                            let at = c.attr(i)?;
                            if at == cat {
                                if !obj_eq(py, c.fgo(i)?, cfg)? && (g != " " || at & V != 0) {
                                    ok = false;
                                    break;
                                }
                            } else if g != " " || (at | cat) & V != 0 {
                                ok = false;
                                break;
                            }
                        }
                        if ok {
                            if run_end - s >= 5 {
                                if emid && scat & V == 0 && t.contains(SP8) {
                                    t = wire::erase_mid(&t, &mut |ch| cw(ch, &mut c.props));
                                }
                                if rep {
                                    t = wire::rep_cells(&t, &mut |ch| cw(ch, &mut c.props));
                                }
                            }
                            o.push_str(&t);
                            s = run_end;
                            i0 = run_end;
                            run_end = find(dirty, 0, nxi, end).unwrap_or(end);
                            continue;
                        }
                    }
                }
                if run_end - s >= 5 {
                    if erase && scat & V == 0 && t.contains(SP8) {
                        let (tt, b) = wire::erase_end(&t, run_end >= end, emid, &mut |ch| cw(ch, &mut c.props));
                        t = tt;
                        back = b;
                    }
                    if rep {
                        t = wire::rep_cells(&t, &mut |ch| cw(ch, &mut c.props));
                    }
                }
                o.push_str(&t);
                nx = nxv;
                break;
            }
            if short {
                le = run_end - back;
                ly = yi;
                lplain = plain;
            }
            xo = nx;
        }
    }
    c.props.check()?;
    if emitted {
        o.push_str("\x1b[0m");
    }
    if ly < 0 {
        return Ok((o, None));
    }
    let fx = c.run_end_x(cols, le, ly as usize, lplain)?;
    Ok((o, fx.map(|fx| (fx, ly))))
}

/// Python entry point; see `Screen._render_lean`. Returns
/// `(text, last)` or `None` when the kernel declines.
#[pyfunction]
#[pyo3(signature = (ch, fg, bg, at, dirty, cols, rows, every, through, pics, rep, carry, short, erase, fgp_cache, bgp_cache, fgp, bgp, cc, palette))]
#[allow(clippy::too_many_arguments)]
pub fn render_lean_py<'py>(
    py: Python<'py>,
    ch: Bound<'py, PyAny>,
    fg: Bound<'py, PyAny>,
    bg: Bound<'py, PyAny>,
    at: Bound<'py, PyAny>,
    dirty: Bound<'py, PyAny>,
    cols: usize,
    rows: usize,
    every: bool,
    through: bool,
    pics: Option<Bound<'py, PyAny>>,
    rep: bool,
    carry: bool,
    short: bool,
    erase: bool,
    fgp_cache: Bound<'py, PyDict>,
    bgp_cache: Bound<'py, PyDict>,
    fgp: Bound<'py, PyAny>,
    bgp: Bound<'py, PyAny>,
    cc: PyRefMut<'py, Colours>,
    palette: Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let bytes = |b: &Bound<'py, PyAny>| -> Option<Vec<u8>> {
        unsafe {
            let p = b.as_ptr();
            if ffi::PyByteArray_CheckExact(p) == 0 {
                return None;
            }
            Some(std::slice::from_raw_parts(ffi::PyByteArray_AsString(p) as *const u8, ffi::PyByteArray_Size(p) as usize).to_vec())
        }
    };
    let Some(dirty) = bytes(&dirty) else { return Ok(None) };
    let pics = match pics {
        None => None,
        Some(p) if p.is_none() => None,
        Some(p) => match bytes(&p) {
            Some(v) => Some(v),
            None => return Ok(None),
        },
    };
    let args = Args { ch, fg, bg, at, dirty, pics, cols, rows, every, through, rep, carry, short, erase, fgp_cache, bgp_cache, fgp, bgp, cc, palette };
    match render_lean(py, args) {
        Ok((text, last)) => {
            let last: Bound<'py, PyAny> = match last {
                Some((x, y)) => PyTuple::new(py, [x, y])?.into_any(),
                None => py.None().into_bound(py),
            };
            Ok(Some(PyTuple::new(py, [text.into_pyobject(py)?.into_any(), last])?))
        }
        Err(Stop::Py(e)) => Err(e),
        Err(Stop::Unsupported) => Ok(None),
    }
}

//! Bindings of `conui_core::syntax` for `console_ui/syntax/_rust.py`.
//!
//! `syntax_tokenize` is how `console_ui.syntax.engine` finds the kernel
//! (`getattr(core, "syntax_tokenize", None)`), so a wheel without it still
//! loads with the same `CORE_ABI`. The other functions set up a
//! `SyntaxEngine`: interned frames and stacks, programs, keyword tables and
//! embedded languages, all as numbers the Python glue assigns.
//!
//! A tokenize call answers `(spans, end_stack, overflow)` or, when the
//! kernel needs something first, `(None, code, arg)`: code 1 = compile the
//! program of stack `arg`, 2 = resolve the embedded language named `arg`,
//! 3 = the Python engine must tokenize this line, 4 = start a new engine.

use std::collections::HashMap;

use conui_core::syntax::{Alt, Engine, Frame, Kind, Limits, Need, Op, Spec, NONE};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString, PyTuple};

/// One tokenizer engine (a base language's compiled programs and interned
/// line states). Opaque to Python.
#[pyclass(module = "console_ui_core")]
pub struct SyntaxEngine {
    e: Engine,
}

type PyFrame = (u32, Option<String>, i64, u32);

/// `syntax_new(code_state, word, max_frames, max_line, max_empty)`.
#[pyfunction]
pub fn syntax_new(code_state: u32, word: Option<&str>, max_frames: usize, max_line: usize, max_empty: usize) -> SyntaxEngine {
    SyntaxEngine { e: Engine::new(Limits { max_frames, max_line, max_empty }, code_state, word) }
}

/// Whether non-ASCII lines can be tokenized by this engine.
#[pyfunction]
pub fn syntax_unicode(eng: PyRef<'_, SyntaxEngine>) -> bool {
    eng.e.unicode()
}

/// Entries in the engine's interned tables.
#[pyfunction]
pub fn syntax_size(eng: PyRef<'_, SyntaxEngine>) -> usize {
    eng.e.size()
}

/// Intern a stack given as `[(state, param or None, guard language or -1,
/// guard index), ...]` (bottom first); returns its id.
#[pyfunction]
pub fn syntax_intern(mut eng: PyRefMut<'_, SyntaxEngine>, frames: Vec<PyFrame>) -> PyResult<u32> {
    if frames.is_empty() {
        return Err(PyValueError::new_err("a stack has at least one frame"));
    }
    let mut ids = Vec::with_capacity(frames.len());
    for (state, param, glang, gidx) in frames {
        let param = match param {
            Some(p) => eng.e.intern_param(&p),
            None => NONE,
        };
        let glang = if glang < 0 { NONE } else { glang as u32 };
        let gidx = if glang == NONE { 0 } else { gidx };
        ids.push(eng.e.intern_frame(Frame { state, param, glang, gidx }));
    }
    Ok(eng.e.intern_stack(&ids))
}

/// The frames of stack `sid`, as `syntax_intern` takes them.
#[pyfunction]
pub fn syntax_frames(eng: PyRef<'_, SyntaxEngine>, sid: u32) -> PyResult<Vec<PyFrame>> {
    let stack = eng.e.stack(sid).ok_or_else(|| PyValueError::new_err("unknown stack"))?;
    Ok(stack
        .iter()
        .map(|&f| {
            let f = eng.e.frame(f).expect("interned frame");
            let param = if f.param == NONE { None } else { eng.e.param(f.param).map(str::to_string) };
            let glang = if f.glang == NONE { -1 } else { f.glang as i64 };
            (f.state, param, glang, f.gidx)
        })
        .collect())
}

/// Keyword table (word -> token id) of a language id.
#[pyfunction]
pub fn syntax_keywords(mut eng: PyRefMut<'_, SyntaxEngine>, lang: u32, words: HashMap<String, i32>, case_insensitive: bool) {
    eng.e.set_keywords(lang, words, case_insensitive);
}

/// The embedded language named `key` starts in `state`.
#[pyfunction]
pub fn syntax_embed(mut eng: PyRefMut<'_, SyntaxEngine>, key: &str, state: u32) {
    eng.e.set_embed(key, state);
}

fn alt(a: &Bound<'_, PyAny>) -> PyResult<Alt> {
    let t = a.cast::<PyTuple>()?;
    if t.len() != 9 {
        return Err(PyValueError::new_err("an alternative is a 9-tuple"));
    }
    let pattern: String = t.get_item(0)?.extract()?;
    let la: Vec<usize> = t.get_item(1)?.extract()?;
    let kind = match t.get_item(2)?.extract::<u8>()? {
        0 => Kind::Tok,
        1 => Kind::Kw(t.get_item(3)?.extract()?),
        2 => Kind::Grp(t.get_item(3)?.extract()?),
        k => return Err(PyValueError::new_err(format!("bad kind {}", k))),
    };
    let tok: i32 = t.get_item(4)?.extract()?;
    let op = match t.get_item(5)?.extract::<u8>()? {
        0 => Op::None,
        1 => Op::Push(t.get_item(6)?.extract()?, t.get_item(7)?.extract()?),
        2 => Op::Pop(t.get_item(6)?.extract()?),
        3 => Op::Next(t.get_item(6)?.extract()?, t.get_item(7)?.extract()?),
        4 => {
            let (idx, name): (u32, Option<String>) = t.get_item(8)?.extract()?;
            Op::Embed { host: t.get_item(6)?.extract()?, idx, group: t.get_item(7)?.extract()?, name }
        }
        5 => Op::End(t.get_item(6)?.extract()?),
        o => return Err(PyValueError::new_err(format!("bad op {}", o))),
    };
    Ok(Alt { pattern, la, kind, tok, op })
}

/// Install the program of stack `sid`: the alternatives as 9-tuples
/// `(pattern, lookahead groups, kind, kind arg, token, op, arg1, arg2,
/// arg3)` (patterns translated, groups numbered within each pattern), the
/// default token, eol_pop and the flags. Returns None, or the reason the
/// program's lines go to Python.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn syntax_compile(
    mut eng: PyRefMut<'_, SyntaxEngine>,
    sid: u32,
    alts: &Bound<'_, PyList>,
    dflt: i32,
    eol_pop: bool,
    uses_b: bool,
    uses_i: bool,
    ok: bool,
) -> PyResult<Option<String>> {
    let alts = alts.iter().map(|a| alt(&a)).collect::<PyResult<Vec<Alt>>>()?;
    let spec = Spec { alts, dflt, eol_pop, uses_b, uses_i, ok };
    Ok(eng.e.add_program(sid, spec).err())
}

fn need<'py>(py: Python<'py>, n: Need) -> PyResult<(u8, Bound<'py, PyAny>)> {
    Ok(match n {
        Need::Program(s) => (1, s.into_pyobject(py)?.into_any()),
        Need::Embed(k) => (2, PyString::new(py, &k).into_any()),
        Need::Python => (3, py.None().into_bound(py)),
        Need::Reset => (4, py.None().into_bound(py)),
    })
}

fn spans<'py>(py: Python<'py>, v: &[(usize, usize, i32)]) -> PyResult<Bound<'py, PyList>> {
    PyList::new(py, v.iter().copied())
}

/// `syntax_tokenize(engine, text, stack)` -> `(spans, end_stack, overflow)`
/// or `(None, code, arg)`; spans are `(start, end, token)` in `str` indices.
#[pyfunction]
pub fn syntax_tokenize<'py>(py: Python<'py>, mut eng: PyRefMut<'py, SyntaxEngine>, text: &Bound<'py, PyAny>, sid: u32) -> PyResult<Bound<'py, PyTuple>> {
    let s = match text.cast::<PyString>().ok().and_then(|s| s.to_str().ok()) {
        Some(s) => s,
        None => {
            // not a str, or lone surrogates: the Python engine decides
            let (c, a) = need(py, Need::Python)?;
            return PyTuple::new(py, [py.None().into_bound(py), c.into_pyobject(py)?.into_any(), a]);
        }
    };
    match eng.e.tokenize(s, sid) {
        Ok(l) => PyTuple::new(py, [spans(py, &l.spans)?.into_any(), l.end.into_pyobject(py)?.into_any(), l.overflow.into_pyobject(py)?.into_any()]),
        Err(n) => {
            let (c, a) = need(py, n)?;
            PyTuple::new(py, [py.None().into_bound(py), c.into_pyobject(py)?.into_any(), a])
        }
    }
}

/// `syntax_tokenize_lines(engine, lines, start, stack)`: tokenize
/// `lines[start:]` from stack `stack`, stopping at the first line the kernel
/// cannot do. Returns `(done, spans_per_line, end_stacks, code, arg,
/// overflow)`: lines `start .. done` are tokenized; `code` is 0 when all
/// were, else the need of line `done` (as for `syntax_tokenize`).
#[pyfunction]
pub fn syntax_tokenize_lines<'py>(
    py: Python<'py>,
    mut eng: PyRefMut<'py, SyntaxEngine>,
    lines: &Bound<'py, PyList>,
    start: usize,
    sid: u32,
) -> PyResult<Bound<'py, PyTuple>> {
    let n = lines.len();
    let items: Vec<Bound<'py, PyAny>> = (start.min(n)..n).map(|i| lines.get_item(i)).collect::<PyResult<_>>()?;
    let texts: Vec<Option<&str>> = items.iter().map(|o| o.cast::<PyString>().ok().and_then(|s| s.to_str().ok())).collect();
    // The GIL stays held: with it released, another thread using the same
    // engine would find it borrowed. Nothing here runs Python code.
    let e = &mut eng.e;
    let (out, stop) = (move || {
        let mut out = Vec::with_capacity(texts.len());
        let mut sid = sid;
        for t in texts {
            let Some(t) = t else { return (out, Some(Need::Python)) };
            match e.tokenize(t, sid) {
                Ok(l) => {
                    sid = l.end;
                    out.push(l);
                }
                Err(n) => return (out, Some(n)),
            }
        }
        (out, None)
    })();
    let done = start.min(n) + out.len();
    let all = PyList::empty(py);
    let ends = PyList::empty(py);
    let mut overflow = 0u32;
    for l in &out {
        all.append(spans(py, &l.spans)?)?;
        ends.append(l.end)?;
        overflow += l.overflow;
    }
    let (code, arg) = match stop {
        Some(nd) => need(py, nd)?,
        None => (0, py.None().into_bound(py)),
    };
    PyTuple::new(
        py,
        [
            done.into_pyobject(py)?.into_any(),
            all.into_any(),
            ends.into_any(),
            code.into_pyobject(py)?.into_any(),
            arg,
            overflow.into_pyobject(py)?.into_any(),
        ],
    )
}

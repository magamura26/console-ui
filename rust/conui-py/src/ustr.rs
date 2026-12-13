//! Reading `str` objects by code point.
//!
//! `PyUnicode_AsUTF8AndSize` stores a UTF-8 copy inside every non-ASCII
//! string it is asked about, an allocation per object; the buffer lists
//! get new glyph objects every frame, so the kernels read the code points
//! from the object's own storage (`PyUnicode_KIND` / `PyUnicode_DATA`,
//! 1, 2 or 4 bytes each) and use an ASCII string's data as its UTF-8.

use pyo3::ffi;

pub type Obj = *mut ffi::PyObject;

/// A glyph read from a `str` object: inline up to 16 bytes.
#[derive(Clone, Copy)]
pub struct Gl<'a> {
    buf: [u8; 16],
    len: u8,
    big: Option<&'a str>,
}

impl<'a> Gl<'a> {
    pub fn as_str(&self) -> &str {
        match self.big {
            Some(s) => s,
            None => unsafe { std::str::from_utf8_unchecked(&self.buf[..self.len as usize]) },
        }
    }
}

impl std::ops::Deref for Gl<'_> {
    type Target = str;
    fn deref(&self) -> &str {
        self.as_str()
    }
}

impl PartialEq<&str> for Gl<'_> {
    fn eq(&self, o: &&str) -> bool {
        self.as_str() == *o
    }
}

/// The storage of an exact `str`: (kind, data, length), or None.
unsafe fn raw(o: Obj) -> Option<(u32, *const u8, usize)> {
    if ffi::PyUnicode_CheckExact(o) == 0 {
        return None;
    }
    let n = ffi::PyUnicode_GET_LENGTH(o) as usize;
    Some((ffi::PyUnicode_KIND(o), ffi::PyUnicode_DATA(o) as *const u8, n))
}

#[inline]
unsafe fn at(kind: u32, data: *const u8, i: usize) -> u32 {
    match kind {
        1 => *data.add(i) as u32,
        2 => *(data as *const u16).add(i) as u32,
        _ => *(data as *const u32).add(i),
    }
}

/// An ASCII `str`'s data as `&str` (a one-byte-per-character string whose
/// bytes are all below 0x80; `PyUnicode_IS_ASCII` is not offered by the
/// bindings for every Python version).
unsafe fn ascii<'a>(o: Obj, data: *const u8, n: usize) -> Option<&'a str> {
    if ffi::PyUnicode_KIND(o) != 1 {
        return None;
    }
    let b = std::slice::from_raw_parts(data, n);
    if b.is_ascii() { Some(std::str::from_utf8_unchecked(b)) } else { None }
}

/// The glyph of an exact `str`, or None for anything else (a lone
/// surrogate included).
pub fn glyph<'a>(o: Obj) -> Option<Gl<'a>> {
    unsafe {
        let (kind, data, n) = raw(o)?;
        let mut g = Gl { buf: [0; 16], len: 0, big: None };
        if let Some(s) = ascii(o, data, n) {
            g.big = Some(s);
            return Some(g);
        }
        let mut used = 0usize;
        for i in 0..n {
            let ch = char::from_u32(at(kind, data, i))?;
            let w = ch.len_utf8();
            if used + w > 16 {
                let mut m: ffi::Py_ssize_t = 0;
                let p = ffi::PyUnicode_AsUTF8AndSize(o, &mut m);
                if p.is_null() {
                    ffi::PyErr_Clear();
                    return None;
                }
                g.big = Some(std::str::from_utf8_unchecked(std::slice::from_raw_parts(p as *const u8, m as usize)));
                return Some(g);
            }
            ch.encode_utf8(&mut g.buf[used..]);
            used += w;
        }
        g.len = used as u8;
        Some(g)
    }
}

/// Exact `str` `o` equals `s`.
pub fn eq(o: Obj, s: &str) -> bool {
    unsafe {
        let Some((kind, data, n)) = raw(o) else { return false };
        if let Some(a) = ascii(o, data, n) {
            return a == s;
        }
        let mut it = s.chars();
        for i in 0..n {
            match it.next() {
                Some(ch) if at(kind, data, i) == ch as u32 => {}
                _ => return false,
            }
        }
        it.next().is_none()
    }
}

/// The text of an exact `str`, borrowed when it is ASCII.
pub fn text<'a>(o: Obj) -> Option<std::borrow::Cow<'a, str>> {
    unsafe {
        let (kind, data, n) = raw(o)?;
        if let Some(a) = ascii(o, data, n) {
            return Some(std::borrow::Cow::Borrowed(a));
        }
        let mut s = String::with_capacity(n + 8);
        for i in 0..n {
            s.push(char::from_u32(at(kind, data, i))?);
        }
        Some(std::borrow::Cow::Owned(s))
    }
}

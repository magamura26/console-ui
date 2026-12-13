//! Image codec and scaling kernels of `console_ui/imagefmt.py`: the PNG row
//! filters, GIF LZW, the baseline JPEG entropy decoder and IDCT, and
//! `Bitmap.scaled`. Same arithmetic as the Python code, byte for byte.
//!
//! Index loops are kept where the Python code has them, to read side by side.
#![allow(clippy::needless_range_loop)]

/// Why a kernel stopped: a message for `ImageError`, or a case left to the
/// Python code (it then runs from the start).
#[derive(Debug, PartialEq, Eq)]
pub enum Fail {
    Msg(String),
    Python,
}

fn msg(s: impl Into<String>) -> Fail {
    Fail::Msg(s.into())
}

/// `_unfilter(raw, h, rowbytes, bpp)`. `Fail::Python` when `raw` is
/// shorter than `h` rows (Python's own errors then say what is wrong).
pub fn unfilter(raw: &[u8], h: usize, rowbytes: usize, bpp: usize) -> Result<Vec<u8>, Fail> {
    if raw.len() < h * (rowbytes + 1) || bpp == 0 {
        return Err(Fail::Python);
    }
    let mut out = vec![0u8; h * rowbytes];
    for y in 0..h {
        let pos = y * (rowbytes + 1);
        let ft = raw[pos];
        let src = &raw[pos + 1..pos + 1 + rowbytes];
        let (done, rest) = out.split_at_mut(y * rowbytes);
        let prev: &[u8] = if y == 0 { &[] } else { &done[(y - 1) * rowbytes..] };
        let line = &mut rest[..rowbytes];
        line.copy_from_slice(src);
        let up = |i: usize| if y == 0 { 0u8 } else { prev[i] };
        match ft {
            0 => {}
            1 => {
                for i in bpp..rowbytes {
                    line[i] = line[i].wrapping_add(line[i - bpp]);
                }
            }
            2 => {
                for i in 0..rowbytes {
                    line[i] = line[i].wrapping_add(up(i));
                }
            }
            3 => {
                for i in 0..bpp.min(rowbytes) {
                    line[i] = line[i].wrapping_add(up(i) >> 1);
                }
                for i in bpp..rowbytes {
                    line[i] = line[i].wrapping_add(((line[i - bpp] as u16 + up(i) as u16) >> 1) as u8);
                }
            }
            4 => {
                for i in 0..bpp.min(rowbytes) {
                    line[i] = line[i].wrapping_add(up(i));
                }
                for i in bpp..rowbytes {
                    let (a, b, c) = (line[i - bpp] as i32, up(i) as i32, up(i - bpp) as i32);
                    let p = a + b - c;
                    let (pa, pb, pc) = ((p - a).abs(), (p - b).abs(), (p - c).abs());
                    let pred = if pa <= pb && pa <= pc { a } else if pb <= pc { b } else { c };
                    line[i] = line[i].wrapping_add(pred as u8);
                }
            }
            _ => return Err(msg(format!("PNG row {} has filter type {}", y, ft))),
        }
    }
    Ok(out)
}

/// `_gif_lzw(data, min_code, count)`.
pub fn gif_lzw(data: &[u8], min_code: u32, count: usize) -> Result<Vec<u8>, Fail> {
    if !(2..=11).contains(&min_code) {
        return Err(msg(format!("bad GIF code size {}", min_code)));
    }
    let clear = 1usize << min_code;
    let eoi = clear + 1;
    // An entry: (start, len) in `out`, or a base entry (len 1, byte = start)
    // marked by `base`. Codes clear and eoi are empty.
    #[derive(Clone, Copy)]
    struct E {
        start: usize,
        len: usize,
        base: bool,
    }
    let mut table: Vec<E> = (0..clear).map(|i| E { start: i, len: 1, base: true }).collect();
    table.push(E { start: 0, len: 0, base: true });
    table.push(E { start: 0, len: 0, base: true });
    let mut size = min_code + 1;
    let mut mask: u64 = (1 << size) - 1;
    let mut out: Vec<u8> = Vec::with_capacity(count + 4096);
    let mut acc: u64 = 0;
    let mut bits: i64 = 0;
    // prev: where the previous entry was written in `out`
    let mut prev: Option<(usize, usize)> = None;
    'bytes: for &byte in data {
        acc |= (byte as u64) << bits;
        bits += 8;
        while bits >= size as i64 {
            let code = (acc & mask) as usize;
            acc >>= size;
            bits -= size as i64;
            if code == clear {
                table.truncate(clear + 2);
                size = min_code + 1;
                mask = (1 << size) - 1;
                prev = None;
                continue;
            }
            if code == eoi {
                break 'bytes;
            }
            let n = table.len();
            let at = out.len();
            match prev {
                None => {
                    if code >= clear {
                        return Err(msg("corrupt GIF image data"));
                    }
                    out.push(code as u8);
                }
                Some((ps, pl)) => {
                    if code < n {
                        let e = table[code];
                        if e.base {
                            if e.len == 1 {
                                out.push(e.start as u8);
                            }
                        } else {
                            out.extend_from_within(e.start..e.start + e.len);
                        }
                        if n < 4096 {
                            // prev + the first byte of this entry: prev was
                            // written right before it, so that is out[ps..=ps+pl]
                            debug_assert_eq!(ps + pl, at);
                            table.push(E { start: ps, len: pl + 1, base: false });
                        }
                    } else if code == n && n < 4096 {
                        out.extend_from_within(ps..ps + pl);
                        out.push(out[ps]);
                        table.push(E { start: at, len: pl + 1, base: false });
                    } else {
                        return Err(msg("corrupt GIF image data"));
                    }
                }
            }
            let len = out.len() - at;
            prev = Some((at, len));
            if table.len() as u64 == mask + 1 && size < 12 {
                size += 1;
                mask = (1 << size) - 1;
            }
            if out.len() >= count {
                break 'bytes;
            }
        }
    }
    if out.len() < count {
        return Err(msg("GIF image data is truncated"));
    }
    out.truncate(count);
    Ok(out)
}

/// The IJG slow-path integer IDCT of `_idct`: 64 dequantised coefficients
/// to 64 samples 0..255.
pub fn idct(c: &[i64; 64], out: &mut [u8; 64]) {
    let mut ws = [0i64; 64];
    for i in 0..8 {
        let (d0, d1, d2, d3) = (c[i], c[8 + i], c[16 + i], c[24 + i]);
        let (d4, d5, d6, d7) = (c[32 + i], c[40 + i], c[48 + i], c[56 + i]);
        if d1 == 0 && d2 == 0 && d3 == 0 && d4 == 0 && d5 == 0 && d6 == 0 && d7 == 0 {
            let v = d0 << 2;
            for r in 0..8 {
                ws[r * 8 + i] = v;
            }
            continue;
        }
        let z1 = (d2 + d6) * 4433;
        let t2 = z1 - d6 * 15137;
        let t3 = z1 + d2 * 6270;
        let t0 = (d0 + d4) << 13;
        let t1 = (d0 - d4) << 13;
        let (a0, a3, a1, a2) = (t0 + t3, t0 - t3, t1 + t2, t1 - t2);
        let (mut z1, mut z2, mut z3, mut z4) = (d7 + d1, d5 + d3, d7 + d3, d5 + d1);
        let z5 = (z3 + z4) * 9633;
        z3 = z3 * -16069 + z5;
        z4 = z4 * -3196 + z5;
        z1 *= -7373;
        z2 *= -20995;
        let b0 = d7 * 2446 + z1 + z3;
        let b1 = d5 * 16819 + z2 + z4;
        let b2 = d3 * 25172 + z2 + z3;
        let b3 = d1 * 12299 + z1 + z4;
        ws[i] = (a0 + b3 + 1024) >> 11;
        ws[56 + i] = (a0 - b3 + 1024) >> 11;
        ws[8 + i] = (a1 + b2 + 1024) >> 11;
        ws[48 + i] = (a1 - b2 + 1024) >> 11;
        ws[16 + i] = (a2 + b1 + 1024) >> 11;
        ws[40 + i] = (a2 - b1 + 1024) >> 11;
        ws[24 + i] = (a3 + b0 + 1024) >> 11;
        ws[32 + i] = (a3 - b0 + 1024) >> 11;
    }
    let clamp = |v: i64| if v < 0 { 0 } else if v > 255 { 255 } else { v as u8 };
    for r in (0..64).step_by(8) {
        let d = &ws[r..r + 8];
        let (d0, d1, d2, d3, d4, d5, d6, d7) = (d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]);
        if d1 == 0 && d2 == 0 && d3 == 0 && d4 == 0 && d5 == 0 && d6 == 0 && d7 == 0 {
            let v = clamp(((d0 + 16) >> 5) + 128);
            out[r..r + 8].fill(v);
            continue;
        }
        let z1 = (d2 + d6) * 4433;
        let t2 = z1 - d6 * 15137;
        let t3 = z1 + d2 * 6270;
        let t0 = (d0 + d4) << 13;
        let t1 = (d0 - d4) << 13;
        let (a0, a3, a1, a2) = (t0 + t3, t0 - t3, t1 + t2, t1 - t2);
        let (mut z1, mut z2, mut z3, mut z4) = (d7 + d1, d5 + d3, d7 + d3, d5 + d1);
        let z5 = (z3 + z4) * 9633;
        z3 = z3 * -16069 + z5;
        z4 = z4 * -3196 + z5;
        z1 *= -7373;
        z2 *= -20995;
        let b0 = d7 * 2446 + z1 + z3;
        let b1 = d5 * 16819 + z2 + z4;
        let b2 = d3 * 25172 + z2 + z3;
        let b3 = d1 * 12299 + z1 + z4;
        let row = [a0 + b3, a1 + b2, a2 + b1, a3 + b0, a3 - b0, a2 - b1, a1 - b2, a0 - b3];
        for k in 0..8 {
            out[r + k] = clamp(((row[k] + 131072) >> 18) + 128);
        }
    }
}

/// Per-component state of a JPEG scan (`comps` of `_jpeg_scan`).
pub struct Comp<'a> {
    pub dc: &'a [u16],
    pub ac: &'a [u16],
    pub q: [i64; 64],
    pub plane: &'a mut [u8],
    pub stride: usize,
}

/// One data unit of an MCU: (component, h, v, hx, vy).
pub type Unit = (usize, usize, usize, usize, usize);

pub const ZIGZAG: [usize; 64] = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47,
    55, 62, 63,
];

/// Coefficients past this size could overflow the IDCT's 64-bit sums on a
/// damaged file; the Python code (unbounded integers) then decodes it.
const BIG: i64 = 1 << 40;

/// `_jpeg_scan`.
pub fn jpeg_scan(pieces: &[&[u8]], shape: &[Unit], across: usize, total: usize, restart: usize, comps: &mut [Comp]) -> Result<(), Fail> {
    if across == 0 {
        return Err(Fail::Python);
    }
    let per_piece = if restart != 0 { restart } else { total };
    let mut done = 0usize;
    let damaged = || msg("JPEG image data is damaged or truncated");
    for data in pieces {
        if done >= total {
            break;
        }
        let end = data.len();
        let mut pos = 0usize;
        let mut acc: u64 = 0;
        let mut nbits: u32 = 0;
        let mut starved = 0u32;
        let mut pred = vec![0i64; comps.len()];
        macro_rules! fill {
            ($need:expr) => {
                while nbits < $need {
                    if pos < end {
                        acc = (acc << 8) | data[pos] as u64;
                        pos += 1;
                    } else {
                        acc <<= 8;
                        starved += 1;
                    }
                    nbits += 8;
                }
            };
        }
        for m in done..total.min(done + per_piece) {
            let (my, mx) = (m / across, m % across);
            for &(ci, uh, uv, hx, vy) in shape {
                let (bx, by) = (mx * uh + hx, my * uv + vy);
                let comp = comps.get_mut(ci).ok_or(Fail::Python)?;
                fill!(16);
                let v = comp.dc[((acc >> (nbits - 16)) & 0xFFFF) as usize];
                if v == 0 || starved > 4 {
                    return Err(damaged());
                }
                nbits -= (v >> 8) as u32;
                let s = (v & 255) as u32;
                if s != 0 {
                    if s > 15 {
                        return Err(msg("JPEG image data is damaged"));
                    }
                    fill!(s);
                    nbits -= s;
                    let bits = ((acc >> nbits) & ((1 << s) - 1)) as i64;
                    pred[ci] += if bits >> (s - 1) != 0 { bits } else { bits - (1 << s) + 1 };
                    if pred[ci].abs() > BIG {
                        return Err(Fail::Python);
                    }
                }
                acc &= (1u64 << nbits) - 1;
                let mut coef = [0i64; 64];
                coef[0] = pred[ci] * comp.q[0];
                let mut k = 1usize;
                let mut flat = true;
                while k < 64 {
                    fill!(16);
                    let v = comp.ac[((acc >> (nbits - 16)) & 0xFFFF) as usize];
                    if v == 0 || starved > 4 {
                        return Err(damaged());
                    }
                    nbits -= (v >> 8) as u32;
                    let rs = (v & 255) as usize;
                    let s = (rs & 15) as u32;
                    if s == 0 {
                        acc &= (1u64 << nbits) - 1;
                        if rs == 0xF0 {
                            k += 16;
                            continue;
                        }
                        break;
                    }
                    k += rs >> 4;
                    if k > 63 {
                        return Err(msg("JPEG image data is damaged"));
                    }
                    fill!(s);
                    nbits -= s;
                    let bits = ((acc >> nbits) & ((1 << s) - 1)) as i64;
                    acc &= (1u64 << nbits) - 1;
                    coef[ZIGZAG[k]] = (if bits >> (s - 1) != 0 { bits } else { bits - (1 << s) + 1 }) * comp.q[k];
                    flat = false;
                    k += 1;
                }
                let stride = comp.stride;
                let at = by * 8 * stride + bx * 8;
                if at + 7 * stride + 8 > comp.plane.len() {
                    return Err(Fail::Python);
                }
                if flat {
                    let v = ((coef[0] + 4) >> 3) + 128;
                    let v = if v < 0 { 0 } else if v > 255 { 255 } else { v as u8 };
                    for r in 0..8 {
                        comp.plane[at + r * stride..at + r * stride + 8].fill(v);
                    }
                } else {
                    let mut block = [0u8; 64];
                    idct(&coef, &mut block);
                    for r in 0..8 {
                        comp.plane[at + r * stride..at + r * stride + 8].copy_from_slice(&block[r * 8..r * 8 + 8]);
                    }
                }
            }
        }
        done += per_piece;
    }
    if done < total {
        return Err(msg("JPEG image data is truncated"));
    }
    Ok(())
}

fn spans(src: usize, dst: usize) -> Vec<(usize, usize)> {
    (0..dst)
        .map(|i| {
            let lo = i * src / dst;
            (lo, (lo + 1).max((i + 1) * src / dst))
        })
        .collect()
}

fn squeeze_x(buf: &[u64], w: usize, h: usize, tw: usize) -> (Vec<u64>, Vec<u64>) {
    let sp = spans(w, tw);
    let mut out = Vec::with_capacity(tw * h * 4);
    for y in 0..h {
        let base = y * w * 4;
        for &(lo, hi) in &sp {
            let mut s = [0u64; 4];
            for p in lo..hi {
                for c in 0..4 {
                    s[c] += buf[base + p * 4 + c];
                }
            }
            out.extend_from_slice(&s);
        }
    }
    (out, sp.iter().map(|&(lo, hi)| (hi - lo) as u64).collect())
}

fn squeeze_y(buf: &[u64], w: usize, h: usize, th: usize) -> (Vec<u64>, Vec<u64>) {
    let _ = h;
    let sp = spans(h, th);
    let row = w * 4;
    let mut out = vec![0u64; th * row];
    for (t, &(lo, hi)) in sp.iter().enumerate() {
        let o = &mut out[t * row..(t + 1) * row];
        for y in lo..hi {
            for (k, v) in buf[y * row..(y + 1) * row].iter().enumerate() {
                o[k] += v;
            }
        }
    }
    (out, sp.iter().map(|&(lo, hi)| (hi - lo) as u64).collect())
}

/// `Bitmap._premultiplied` of RGBA `d`.
pub fn premultiplied(d: &[u8]) -> Vec<u8> {
    let mut pm = d.to_vec();
    for px in pm.as_chunks_mut::<4>().0 {
        let a = px[3] as u32;
        for c in 0..3 {
            px[c] = ((px[c] as u32 * a + 127) / 255) as u8;
        }
    }
    pm
}

/// `Bitmap.scaled` for `sw x sh` -> `tw x th`, all four non-zero and the
/// sizes different. `src` is the data, premultiplied unless `solid`.
pub fn scaled(src: &[u8], sw: usize, sh: usize, tw: usize, th: usize, solid: bool) -> Vec<u8> {
    let buf: Vec<u64> = src.iter().map(|&b| b as u64).collect();
    let (sums, nx, ny) = if tw * sh <= sw * th {
        let (mid, nx) = squeeze_x(&buf, sw, sh, tw);
        let (sums, ny) = squeeze_y(&mid, tw, sh, th);
        (sums, nx, ny)
    } else {
        let (mid, ny) = squeeze_y(&buf, sw, sh, th);
        let (sums, nx) = squeeze_x(&mid, sw, th, tw);
        (sums, nx, ny)
    };
    let mut out = vec![0u8; tw * th * 4];
    let mut i = 0;
    for y in 0..th {
        let rows = ny[y];
        for x in 0..tw {
            let n = nx[x] * rows;
            let (r, g, b, a) = (sums[i], sums[i + 1], sums[i + 2], sums[i + 3]);
            if solid {
                let half = n >> 1;
                out[i] = ((r + half) / n) as u8;
                out[i + 1] = ((g + half) / n) as u8;
                out[i + 2] = ((b + half) / n) as u8;
                out[i + 3] = 255;
            } else if a != 0 {
                let half = a >> 1;
                out[i] = ((r * 255 + half) / a).min(255) as u8;
                out[i + 1] = ((g * 255 + half) / a).min(255) as u8;
                out[i + 2] = ((b * 255 + half) / a).min(255) as u8;
                out[i + 3] = ((a + (n >> 1)) / n) as u8;
            }
            i += 4;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filters() {
        // one row per filter type, rowbytes 4, bpp 1
        let raw = [1u8, 1, 1, 1, 1, 2, 1, 1, 1, 1, 0, 9, 9, 9, 9];
        let out = unfilter(&raw, 3, 4, 1).unwrap();
        assert_eq!(&out[..4], &[1, 2, 3, 4]);
        assert_eq!(&out[4..8], &[2, 3, 4, 5]);
        assert_eq!(unfilter(&[7, 0], 1, 1, 1), Err(Fail::Msg("PNG row 0 has filter type 7".into())));
        assert_eq!(unfilter(&[0], 1, 1, 1), Err(Fail::Python));
    }

    #[test]
    fn flat_idct() {
        let mut c = [0i64; 64];
        c[0] = 80;
        let mut out = [0u8; 64];
        idct(&c, &mut out);
        assert!(out.iter().all(|&v| v == 138));
    }

    #[test]
    fn scale_down_solid() {
        let src = [10u8, 20, 30, 255, 30, 40, 50, 255];
        assert_eq!(scaled(&src, 2, 1, 1, 1, true), vec![20, 30, 40, 255]);
    }
}

/// One component plane for `jpeg_rgba`: samples, row stride, and the
/// horizontal / vertical repeat to full resolution.
pub struct Plane<'a> {
    pub data: &'a [u8],
    pub stride: usize,
    pub hf: usize,
    pub vf: usize,
}

/// The end of `decode_jpeg`: planes upsampled by repetition and turned
/// into RGBA (grey, plain RGB under an Adobe marker, else YCbCr through
/// the lookup tables `t` = (cr_r, cb_g, cr_g, cb_b), as `_CR_R`, ...).
/// None when a plane is too short (Python then reports it).
pub fn jpeg_rgba(planes: &[Plane], w: usize, h: usize, plain_rgb: bool, t: &[[i64; 256]; 4]) -> Option<Vec<u8>> {
    let mut full: Vec<Vec<u8>> = Vec::with_capacity(planes.len());
    for p in planes {
        if p.hf == 0 || p.vf == 0 {
            return None;
        }
        let need = w.div_ceil(p.hf);
        let mut f = Vec::with_capacity(w * h);
        for y in 0..h {
            let sy = y / p.vf;
            let src = p.data.get(sy * p.stride..sy * p.stride + need)?;
            if p.hf == 1 {
                f.extend_from_slice(src);
            } else {
                let mut row = Vec::with_capacity(need * p.hf);
                for &v in src {
                    for _ in 0..p.hf {
                        row.push(v);
                    }
                }
                row.truncate(w);
                if row.len() != w {
                    return None;
                }
                f.extend_from_slice(&row);
            }
        }
        full.push(f);
    }
    let n = w * h;
    let mut out = vec![255u8; n * 4];
    let clamp = |i: i64| -> Option<u8> {
        let v = i - 256;
        if !(0..1024).contains(&i) {
            return None;
        }
        Some(if v < 0 { 0 } else if v > 255 { 255 } else { v as u8 })
    };
    match full.len() {
        1 => {
            for i in 0..n {
                let v = full[0][i];
                out[i * 4..i * 4 + 3].fill(v);
            }
        }
        3 if plain_rgb => {
            for i in 0..n {
                for c in 0..3 {
                    out[i * 4 + c] = full[c][i];
                }
            }
        }
        3 => {
            let (cr_r, cb_g, cr_g, cb_b) = (&t[0], &t[1], &t[2], &t[3]);
            for i in 0..n {
                let (y, cb, cr) = (full[0][i] as i64, full[1][i] as usize, full[2][i] as usize);
                out[i * 4] = clamp(y + cr_r[cr])?;
                out[i * 4 + 1] = clamp(y + cb_g[cb] + cr_g[cr])?;
                out[i * 4 + 2] = clamp(y + cb_b[cb])?;
            }
        }
        _ => return None,
    }
    Some(out)
}

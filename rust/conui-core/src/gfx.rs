//! Pictures on the screen: pixels to character cells (the `Image` widget of
//! `console_ui/widgets_image.py`) and the sixel encoder
//! (`console_ui/termgfx.py`).
//!
//! Both give exactly what the Python code gives. A `None` result means the
//! arguments are outside what is handled here and the Python code should
//! do the work.

/// How many pixels a cell shows and how.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    /// 1 x 2 pixels, `▀` with two exact colours.
    Half,
    /// 2 x 2 pixels, a quadrant block with two averaged colours.
    Quad,
    /// 2 x 4 pixels, a braille pattern in one colour.
    Braille,
}

impl Mode {
    /// Pixels per cell, across and down.
    pub fn grain(self) -> (usize, usize) {
        match self {
            Mode::Half => (1, 2),
            Mode::Quad => (2, 2),
            Mode::Braille => (2, 4),
        }
    }
}

type Rgb = [u8; 3];

/// One cell. A colour of `None` is the background role of the widget.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Cell {
    pub glyph: char,
    pub fg: Option<Rgb>,
    pub bg: Option<Rgb>,
}

const BLANK: Cell = Cell { glyph: ' ', fg: None, bg: None };
const RAMP: [char; 10] = [' ', '.', ':', '-', '=', '+', '*', '#', '%', '@'];
/// Quadrant glyph by mask: 1 upper left, 2 upper right, 4 lower left, 8 lower right.
const QUAD: [char; 16] = [' ', '▘', '▝', '▀', '▖', '▌', '▞', '▛', '▗', '▚', '▐', '▜', '▄', '▙', '▟', '█'];
/// Braille dot bit by (row, column) inside a cell.
const DOT: [[u32; 2]; 4] = [[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]];

fn luma(p: Rgb) -> u32 {
    (p[0] as u32 * 299 + p[1] as u32 * 587 + p[2] as u32 * 114) / 1000
}

fn far(a: Rgb, b: Rgb) -> i32 {
    (0..3).map(|k| (a[k] as i32 - b[k] as i32).pow(2)).sum()
}

/// The mean of `n` colours given as their channel sums.
fn mean(sum: [u32; 3], n: u32) -> Rgb {
    [(sum[0] / n) as u8, (sum[1] / n) as u8, (sum[2] / n) as u8]
}

fn add(sum: &mut [u32; 3], p: Rgb) {
    for k in 0..3 {
        sum[k] += p[k] as u32;
    }
}

fn half_cell(top: Option<Rgb>, low: Option<Rgb>) -> Cell {
    if top == low {
        Cell { glyph: ' ', fg: None, bg: top }
    } else {
        Cell { glyph: '▀', fg: top, bg: low }
    }
}

fn quad_cell(px: [Option<Rgb>; 4], back: Rgb) -> Cell {
    if px[0] == px[1] && px[1] == px[2] && px[2] == px[3] {
        return Cell { glyph: ' ', fg: None, bg: px[0] };
    }
    // where each one is, as a colour
    let at = px.map(|p| p.unwrap_or(back));
    // the two most different pixels lead the two groups; of equal pairs
    // the first one counts
    let (mut best, mut i, mut j) = (-1, 0, 1);
    for a in 0..4 {
        for b in a + 1..4 {
            let d = far(at[a], at[b]);
            if d > best {
                (best, i, j) = (d, a, b);
            }
        }
    }
    let mut group = [0u8; 4];
    for k in 0..4 {
        group[k] = if far(at[k], at[i]) <= far(at[k], at[j]) { 0 } else { 1 };
    }
    if group[0] != 0 {
        // the upper left pixel is in the glyph
        for g in group.iter_mut() {
            *g = 1 - *g;
        }
    }
    let mut mask = 0;
    let mut sides = [None, None];
    for (g, side) in sides.iter_mut().enumerate() {
        let (mut members, mut real) = (0u32, 0u32);
        let (mut sum_real, mut sum_all) = ([0u32; 3], [0u32; 3]);
        for k in 0..4 {
            if group[k] as usize != g {
                continue;
            }
            if g == 0 {
                mask |= 1 << k;
            }
            members += 1;
            add(&mut sum_all, at[k]);
            if let Some(p) = px[k] {
                real += 1;
                add(&mut sum_real, p);
            }
        }
        // a group of only transparent pixels is the role itself
        *side = if real == 0 {
            None
        } else if real == members {
            Some(mean(sum_real, real))
        } else {
            Some(mean(sum_all, members))
        };
    }
    Cell { glyph: QUAD[mask], fg: sides[0], bg: sides[1] }
}

/// The `cw` x `ch` cells of a picture, row by row.
///
/// `data` is RGBA, `iw` x `ih` pixels, and sits at `(ox, oy)` in the pixel
/// area of the cells (`Mode::grain` pixels a cell). Pixels outside the
/// picture and transparent ones are the background role; partly transparent
/// ones are blended over `back`. With `plain` a cell is a character of an
/// ASCII brightness ramp. `threshold` is the brightness from which a braille
/// dot is set.
///
/// `None` when the sizes do not fit the data or the picture does not lie
/// inside the area.
#[allow(clippy::too_many_arguments)]
pub fn image_cells(
    data: &[u8],
    iw: usize,
    ih: usize,
    ox: isize,
    oy: isize,
    cw: usize,
    ch: usize,
    mode: Mode,
    plain: bool,
    back: Rgb,
    threshold: i64,
) -> Option<Vec<Cell>> {
    let (sx, sy) = mode.grain();
    let aw = cw.checked_mul(sx)?;
    let ah = ch.checked_mul(sy)?;
    let area = aw.checked_mul(ah)?;
    let count = cw.checked_mul(ch)?;
    if iw.checked_mul(ih)?.checked_mul(4)? != data.len() || ox < 0 || oy < 0 {
        return None;
    }
    let (ox, oy) = (ox as usize, oy as usize);
    if ox.checked_add(iw)? > aw || oy.checked_add(ih)? > ah {
        return None;
    }
    // the pixel area: a colour, or None where the background role shows
    let mut px: Vec<Option<Rgb>> = vec![None; area];
    let (br, bg, bb) = (back[0] as u32, back[1] as u32, back[2] as u32);
    for y in 0..ih {
        let src = &data[y * iw * 4..(y + 1) * iw * 4];
        let dst = &mut px[(oy + y) * aw + ox..(oy + y) * aw + ox + iw];
        for (p, d) in src.chunks_exact(4).zip(dst.iter_mut()) {
            let a = p[3] as u32;
            if a == 255 {
                *d = Some([p[0], p[1], p[2]]);
            } else if a != 0 {
                let k = 255 - a;
                *d = Some([
                    ((p[0] as u32 * a + br * k + 127) / 255) as u8,
                    ((p[1] as u32 * a + bg * k + 127) / 255) as u8,
                    ((p[2] as u32 * a + bb * k + 127) / 255) as u8,
                ]);
            }
        }
    }
    let mut out = Vec::with_capacity(count);
    for r in 0..ch {
        for c in 0..cw {
            // the cell's pixel at (row, column) of its block
            let at = |row: usize, col: usize| px[(r * sy + row) * aw + c * sx + col];
            let cell = if plain {
                let (mut sum, mut n) = (0u32, 0u32);
                for row in 0..sy {
                    for col in 0..sx {
                        if let Some(p) = at(row, col) {
                            sum += luma(p);
                            n += 1;
                        }
                    }
                }
                if n == 0 {
                    BLANK
                } else {
                    Cell { glyph: RAMP[((sum / n) * (RAMP.len() as u32 - 1) / 255) as usize], fg: None, bg: None }
                }
            } else {
                match mode {
                    Mode::Half => half_cell(at(0, 0), at(1, 0)),
                    Mode::Quad => quad_cell([at(0, 0), at(0, 1), at(1, 0), at(1, 1)], back),
                    Mode::Braille => {
                        let (mut bits, mut n, mut sum) = (0u32, 0u32, [0u32; 3]);
                        for (row, dots) in DOT.iter().enumerate() {
                            for (col, dot) in dots.iter().enumerate() {
                                if let Some(p) = at(row, col) {
                                    if luma(p) as i64 >= threshold {
                                        bits |= dot;
                                        n += 1;
                                        add(&mut sum, p);
                                    }
                                }
                            }
                        }
                        match char::from_u32(0x2800 + bits) {
                            Some(glyph) if bits != 0 => Cell { glyph, fg: Some(mean(sum, n)), bg: None },
                            _ => BLANK,
                        }
                    }
                }
            };
            out.push(cell);
        }
    }
    Some(out)
}

/// `value * steps / 255`, rounded, as Python's `int(round(v * steps / 255.0))`
/// (no value of a byte lands on a half, so the rounding rule does not matter).
fn level(v: usize, steps: usize) -> u8 {
    ((v * steps) as f64 / 255.0).round() as u8
}

fn push_number(out: &mut String, n: usize) {
    use std::fmt::Write;
    let _ = write!(out, "{}", n);
}

/// RGBA pixels as a sixel string, pixel for pixel.
///
/// Colours are rounded to a 6 x 7 x 6 cube; pixels less than half opaque
/// are not drawn. `None` when `w` x `h` is nothing or does not fit `data`.
pub fn sixel(data: &[u8], w: usize, h: usize) -> Option<String> {
    sixel_within(data, w, h, DOTS_BUDGET)
}

/// Bytes `sixel` may use for the dots of one band (colours x width). A
/// picture past it is left to the Python code.
const DOTS_BUDGET: usize = 1 << 26;

fn sixel_within(data: &[u8], w: usize, h: usize, budget: usize) -> Option<String> {
    let n = w.checked_mul(h)?;
    if n == 0 || n.checked_mul(4)? != data.len() {
        return None;
    }
    const NONE: u8 = 255; // "no pixel"; the largest palette index is 251
    let mut red = [0u8; 256];
    let mut green = [0u8; 256];
    let mut blue = [0u8; 256];
    for v in 0..256 {
        red[v] = level(v, 5) * 42;
        green[v] = level(v, 6) * 6;
        blue[v] = level(v, 5);
    }
    let mut used = [false; 256];
    let index: Vec<u8> = data
        .chunks_exact(4)
        .map(|p| {
            if p[3] < 128 {
                NONE
            } else {
                let c = red[p[0] as usize] + green[p[1] as usize] + blue[p[2] as usize];
                used[c as usize] = true;
                c
            }
        })
        .collect();
    // a row of dots for each colour of the picture
    let mut slot = [0usize; 256];
    let mut colours = 0;
    for c in 0..NONE as usize {
        if used[c] {
            slot[c] = colours;
            colours += 1;
        }
    }
    if colours.checked_mul(w)? > budget {
        return None;
    }
    let mut out = String::with_capacity(n / 2 + 64);
    out.push_str("\x1bP0;1;0q\"1;1;");
    push_number(&mut out, w);
    out.push(';');
    push_number(&mut out, h);
    for c in 0..NONE as usize {
        if !used[c] {
            continue;
        }
        let (r, rest) = (c / 42, c % 42);
        let (g, b) = (rest / 6, rest % 6);
        out.push('#');
        push_number(&mut out, c);
        out.push_str(";2;");
        push_number(&mut out, r * 20);
        out.push(';');
        push_number(&mut out, (g as f64 * 100.0 / 6.0).round() as usize);
        out.push(';');
        push_number(&mut out, b * 20);
    }
    // per colour, the dots of the band in each column (bit k is row k)
    let mut dots = vec![0u8; colours * w];
    for y0 in (0..h).step_by(6) {
        let mut seen = [false; 256];
        for k in 0..6.min(h - y0) {
            let row = &index[(y0 + k) * w..(y0 + k + 1) * w];
            for (x, &c) in row.iter().enumerate() {
                if c == NONE {
                    continue;
                }
                let c = c as usize;
                if !seen[c] {
                    seen[c] = true;
                    dots[slot[c] * w..(slot[c] + 1) * w].fill(0);
                }
                dots[slot[c] * w + x] |= 1 << k;
            }
        }
        let mut first = true;
        for c in 0..NONE as usize {
            if !seen[c] {
                continue;
            }
            if !first {
                out.push('$');
            }
            first = false;
            out.push('#');
            push_number(&mut out, c);
            let line = &dots[slot[c] * w..(slot[c] + 1) * w];
            let mut x = 0;
            while x < w {
                let d = line[x];
                let mut end = x + 1;
                while end < w && line[end] == d {
                    end += 1;
                }
                let glyph = (63 + d) as char;
                // four and more of one character are written as a repeat
                if end - x >= 4 {
                    out.push('!');
                    push_number(&mut out, end - x);
                    out.push(glyph);
                } else {
                    for _ in x..end {
                        out.push(glyph);
                    }
                }
                x = end;
            }
        }
        out.push('-');
    }
    out.push_str("\x1b\\");
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    const RED: [u8; 4] = [255, 0, 0, 255];
    const BLUE: [u8; 4] = [0, 0, 255, 255];
    const CLEAR: [u8; 4] = [9, 9, 9, 0];

    fn rgba(px: &[[u8; 4]]) -> Vec<u8> {
        px.iter().flatten().copied().collect()
    }

    #[test]
    fn half_cells() {
        // one column, two cells: red over blue, then red over red
        let data = rgba(&[RED, BLUE, RED, RED]);
        let cells = image_cells(&data, 1, 4, 0, 0, 1, 2, Mode::Half, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0], Cell { glyph: '▀', fg: Some([255, 0, 0]), bg: Some([0, 0, 255]) });
        assert_eq!(cells[1], Cell { glyph: ' ', fg: None, bg: Some([255, 0, 0]) });
    }

    #[test]
    fn the_area_around_the_picture_is_the_role() {
        let data = rgba(&[RED, RED]);
        let cells = image_cells(&data, 1, 2, 1, 0, 3, 1, Mode::Half, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0], BLANK);
        assert_eq!(cells[1].bg, Some([255, 0, 0]));
        assert_eq!(cells[2], BLANK);
    }

    #[test]
    fn a_partly_transparent_pixel_is_blended_over_the_back() {
        let data = rgba(&[[255, 255, 255, 128], [255, 255, 255, 128]]);
        let cells = image_cells(&data, 1, 2, 0, 0, 1, 1, Mode::Half, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0].bg, Some([128, 128, 128]));
    }

    #[test]
    fn quad_splits_into_two_groups() {
        // left column red, right column blue: the left half block
        let data = rgba(&[RED, BLUE, RED, BLUE]);
        let cells = image_cells(&data, 2, 2, 0, 0, 1, 1, Mode::Quad, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0], Cell { glyph: '▌', fg: Some([255, 0, 0]), bg: Some([0, 0, 255]) });
    }

    #[test]
    fn quad_group_of_transparent_pixels_is_the_role() {
        let data = rgba(&[RED, CLEAR, RED, CLEAR]);
        let cells = image_cells(&data, 2, 2, 0, 0, 1, 1, Mode::Quad, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0], Cell { glyph: '▌', fg: Some([255, 0, 0]), bg: None });
    }

    #[test]
    fn braille_sets_the_bright_dots() {
        let white = [255, 255, 255, 255];
        let black = [0, 0, 0, 255];
        let data = rgba(&[white, black, black, black, black, black, black, white]);
        let cells = image_cells(&data, 2, 4, 0, 0, 1, 1, Mode::Braille, false, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0], Cell { glyph: '\u{2881}', fg: Some([255, 255, 255]), bg: None });
    }

    #[test]
    fn plain_is_a_brightness_ramp() {
        // left column white, right column transparent
        let data = rgba(&[[255, 255, 255, 255], CLEAR, [255, 255, 255, 255], CLEAR]);
        let cells = image_cells(&data, 2, 2, 0, 0, 2, 1, Mode::Half, true, [0, 0, 0], 128).unwrap();
        assert_eq!(cells[0].glyph, '@');
        assert_eq!(cells[1], BLANK);
    }

    #[test]
    fn sizes_that_do_not_fit_are_refused() {
        let data = rgba(&[RED, RED]);
        assert!(image_cells(&data, 1, 2, -1, 0, 1, 1, Mode::Half, false, [0, 0, 0], 128).is_none());
        assert!(image_cells(&data, 1, 2, 1, 0, 1, 1, Mode::Half, false, [0, 0, 0], 128).is_none());
        assert!(image_cells(&data, 1, 3, 0, 0, 1, 2, Mode::Half, false, [0, 0, 0], 128).is_none());
        assert!(image_cells(&data, 1, 2, 0, 0, usize::MAX, 2, Mode::Half, false, [0, 0, 0], 128).is_none());
    }

    #[test]
    fn sixel_of_one_red_pixel() {
        assert_eq!(sixel(&RED, 1, 1).unwrap(), "\x1bP0;1;0q\"1;1;1;1#210;2;100;0;0#210@-\x1b\\");
    }

    #[test]
    fn sixel_repeats_runs_of_four() {
        // three columns stay literal, four become a repeat
        let three = sixel(&rgba(&[RED; 3]), 3, 1).unwrap();
        assert!(three.ends_with("#210@@@-\x1b\\"), "{:?}", three);
        let four = sixel(&rgba(&[RED; 4]), 4, 1).unwrap();
        assert!(four.ends_with("#210!4@-\x1b\\"), "{:?}", four);
    }

    #[test]
    fn sixel_leaves_transparent_pixels_out() {
        let s = sixel(&rgba(&[CLEAR, RED]), 2, 1).unwrap();
        assert!(s.ends_with("#210?@-\x1b\\"), "{:?}", s);
        assert_eq!(sixel(&CLEAR, 1, 1).unwrap(), "\x1bP0;1;0q\"1;1;1;1-\x1b\\");
    }

    #[test]
    fn sixel_refuses_sizes_that_do_not_fit() {
        assert!(sixel(&RED, 0, 1).is_none());
        assert!(sixel(&RED, 2, 1).is_none());
        assert!(sixel(&RED, usize::MAX, 2).is_none());
        // two colours on three columns need six bytes of dots
        let data = rgba(&[RED, BLUE, RED]);
        assert!(sixel_within(&data, 3, 1, 6).is_some());
        assert!(sixel_within(&data, 3, 1, 5).is_none());
    }
}

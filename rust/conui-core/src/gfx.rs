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

fn push_number(out: &mut String, n: usize) {
    use std::fmt::Write;
    let _ = write!(out, "{}", n);
}

/// Sixel counts colours in percent: the percent of a byte, and the byte a
/// terminal makes of a percent.
fn percent(v: u8) -> u8 {
    ((v as u32 * 200 + 255) / 510) as u8
}

fn shown(p: u8) -> i32 {
    (p as i32 * 255 + 50) / 100
}

/// Colours of a picture that has more of them than this are counted in larger
/// and larger cubes until it has not.
const BUCKETS: usize = 32768;
/// How much a distance in red, green and blue counts when a box is cut.
const WEIGHT: [u64; 3] = [3, 4, 2];

/// Pixels of one colour, or of the colours in one cube.
#[derive(Clone, Copy)]
struct Bucket {
    at: [u8; 3],
    count: u64,
    sum: [u64; 3],
}

/// Where the cut of a box leads: on with `low` for a channel up to `limit`,
/// else with `high`; or to a colour.
#[derive(Clone, Copy)]
enum Node {
    Cut { axis: usize, limit: i32, low: usize, high: usize },
    Colour(u16),
}

/// The side a box is cut on and what that is worth: its length times the
/// pixels in the box. Nothing for a box of one colour.
fn measure(part: &[Bucket]) -> (u64, usize) {
    let (mut best, mut axis) = (0, 0);
    for k in 0..3 {
        let (mut low, mut high) = (255, 0);
        for b in part {
            low = low.min(b.at[k]);
            high = high.max(b.at[k]);
        }
        let side = high.saturating_sub(low) as u64 * WEIGHT[k];
        if side > best {
            (best, axis) = (side, k);
        }
    }
    (best * part.iter().map(|b| b.count).sum::<u64>(), axis)
}

/// The buckets of the opaque pixels, and how many bits each channel lost.
fn buckets(data: &[u8]) -> (Vec<Bucket>, u32) {
    let mut keys: Vec<u32> = data
        .chunks_exact(4)
        .filter(|p| p[3] >= 128)
        .map(|p| (p[0] as u32) << 16 | (p[1] as u32) << 8 | p[2] as u32)
        .collect();
    keys.sort_unstable();
    let mut out: Vec<Bucket> = Vec::new();
    for run in keys.chunk_by(|a, b| a == b) {
        let at = [(run[0] >> 16) as u8, (run[0] >> 8) as u8, run[0] as u8];
        let count = run.len() as u64;
        out.push(Bucket { at, count, sum: at.map(|v| v as u64 * count) });
    }
    let mut shift = 0;
    while out.len() > BUCKETS {
        shift += 1;
        for b in out.iter_mut() {
            b.at = b.at.map(|v| v >> 1);
        }
        out.sort_unstable_by_key(|b| b.at);
        out.dedup_by(|b, kept| {
            let same = b.at == kept.at;
            if same {
                kept.count += b.count;
                for k in 0..3 {
                    kept.sum[k] += b.sum[k];
                }
            }
            same
        });
    }
    (out, shift)
}

/// Median cut: a palette of at most `colours` colours in percent, and the
/// tree that leads from a colour to its number.
///
/// The box worth most is cut, of equal ones the first, at the median of its
/// longest side. A colour of the palette is the mean of the pixels in a box.
fn palette_of(data: &[u8], colours: usize) -> (Vec<[u8; 3]>, Vec<Node>) {
    use std::cmp::Reverse;
    let (mut all, shift) = buckets(data);
    let mut nodes = vec![Node::Colour(0)];
    let mut boxes = vec![0..all.len()];
    let mut heap = std::collections::BinaryHeap::new();
    let mut leaves = 1;
    let (worth, axis) = measure(&all);
    if worth > 0 {
        heap.push((worth, Reverse(0usize), axis));
    }
    while leaves < colours {
        let Some((_, Reverse(at), axis)) = heap.pop() else { break };
        let part = boxes[at].clone();
        let mut counts = [0u64; 256];
        for b in &all[part.clone()] {
            counts[b.at[axis] as usize] += b.count;
        }
        let total: u64 = counts.iter().sum();
        let last = counts.iter().rposition(|&n| n > 0).unwrap_or(0);
        let (mut cut, mut seen) = (0, 0);
        for v in (0..last).filter(|&v| counts[v] > 0) {
            cut = v;
            seen += counts[v];
            if 2 * seen >= total {
                break;
            }
        }
        // the buckets up to the cut to the front
        let mut middle = part.start;
        for i in part.clone() {
            if all[i].at[axis] as usize <= cut {
                all.swap(i, middle);
                middle += 1;
            }
        }
        let low = nodes.len();
        nodes[at] = Node::Cut { axis, limit: ((cut as i32 + 1) << shift) - 1, low, high: low + 1 };
        for half in [part.start..middle, middle..part.end] {
            let (worth, axis) = measure(&all[half.clone()]);
            if worth > 0 {
                heap.push((worth, Reverse(nodes.len()), axis));
            }
            nodes.push(Node::Colour(0));
            boxes.push(half);
        }
        leaves += 1;
    }
    let mut palette: Vec<[u8; 3]> = Vec::with_capacity(leaves);
    let mut number = std::collections::HashMap::new();
    for (node, part) in nodes.iter_mut().zip(boxes) {
        if matches!(node, Node::Cut { .. }) {
            continue;
        }
        let (mut count, mut sum) = (0, [0u64; 3]);
        for b in &all[part] {
            count += b.count;
            for k in 0..3 {
                sum[k] += b.sum[k];
            }
        }
        let colour = sum.map(|s| percent(((2 * s + count) / (2 * count.max(1))) as u8));
        let next = palette.len() as u16;
        let c = *number.entry(colour).or_insert(next);
        if c == next {
            palette.push(colour);
        }
        *node = Node::Colour(c);
    }
    (palette, nodes)
}

/// "No pixel" among the numbers of colours.
const NONE: u16 = u16::MAX;

/// The number of a colour for each pixel, with the error of each spread over
/// its neighbours as Floyd and Steinberg do: 7/16 to the right, 3/16, 5/16 and
/// 1/16 to the three below, row by row from the left.
fn dither(data: &[u8], w: usize, palette: &[[u8; 3]], nodes: &[Node]) -> Vec<u16> {
    let shown: Vec<[i32; 3]> = palette.iter().map(|c| c.map(shown)).collect();
    let mut out = Vec::with_capacity(data.len() / 4);
    // sixteenths, for the pixels of this row and the next
    let mut here = vec![[0i32; 3]; w + 2];
    let mut below = vec![[0i32; 3]; w + 2];
    for row in data.chunks_exact(w * 4) {
        std::mem::swap(&mut here, &mut below);
        below.fill([0; 3]);
        let mut right = [0i32; 3];
        for (x, p) in row.chunks_exact(4).enumerate() {
            if p[3] < 128 {
                right = [0; 3];
                out.push(NONE);
                continue;
            }
            let mut v = [0i32; 3];
            for k in 0..3 {
                v[k] = (p[k] as i32 + ((here[x + 1][k] + right[k] + 8) >> 4)).clamp(0, 255);
            }
            let mut at = 0;
            let c = loop {
                match nodes[at] {
                    Node::Cut { axis, limit, low, high } => at = if v[axis] <= limit { low } else { high },
                    Node::Colour(c) => break c,
                }
            };
            out.push(c);
            for k in 0..3 {
                let e = v[k] - shown[c as usize][k];
                right[k] = 7 * e;
                below[x][k] += 3 * e;
                below[x + 1][k] += 5 * e;
                below[x + 2][k] += e;
            }
        }
    }
    out
}

/// The palette and the numbers of a picture that has at most `colours`
/// colours as sixel counts them; they stay as they are.
fn exact(data: &[u8], colours: usize) -> Option<(Vec<[u8; 3]>, Vec<u16>)> {
    let key = |p: &[u8]| {
        let c = [p[0], p[1], p[2]].map(|v| percent(v) as usize);
        (c[0] * 101 + c[1]) * 101 + c[2]
    };
    let mut number = vec![NONE; 101 * 101 * 101];
    let mut count = 0;
    for p in data.chunks_exact(4).filter(|p| p[3] >= 128) {
        let n = &mut number[key(p)];
        if *n == NONE {
            count += 1;
            if count > colours {
                return None;
            }
            *n = 0;
        }
    }
    let mut palette = Vec::with_capacity(count);
    for (k, n) in number.iter_mut().enumerate().filter(|(_, n)| **n == 0) {
        *n = palette.len() as u16;
        palette.push([(k / 10201) as u8, (k / 101 % 101) as u8, (k % 101) as u8]);
    }
    let index = data.chunks_exact(4).map(|p| if p[3] < 128 { NONE } else { number[key(p)] }).collect();
    Some((palette, index))
}

/// RGBA pixels as a sixel string, each pixel as a square of `grain` x `grain`.
///
/// A picture of at most `colours` colours keeps them, as far as sixel can say
/// them: in percent. Another one gets a palette of its own (`palette_of`) and
/// is dithered (`dither`). Pixels less than half opaque are not drawn. `None`
/// when `w` x `h` is nothing or does not fit `data`, or for a number of colours
/// or a grain that is out of range.
pub fn sixel(data: &[u8], w: usize, h: usize, colours: usize, grain: usize) -> Option<String> {
    sixel_within(data, w, h, colours, grain, DOTS_BUDGET)
}

/// Bytes `sixel` may use for the dots of one band (colours x width). A
/// picture past it is left to the Python code.
const DOTS_BUDGET: usize = 1 << 26;

fn sixel_within(data: &[u8], w: usize, h: usize, colours: usize, grain: usize, budget: usize) -> Option<String> {
    let n = w.checked_mul(h)?;
    if n == 0 || n.checked_mul(4)? != data.len() || !(1..NONE as usize).contains(&colours) || grain == 0 {
        return None;
    }
    let (full_w, full_h) = (w.checked_mul(grain)?, h.checked_mul(grain)?);
    let (palette, index) = exact(data, colours).unwrap_or_else(|| {
        let (palette, nodes) = palette_of(data, colours);
        let index = dither(data, w, &palette, &nodes);
        (palette, index)
    });
    if palette.len().checked_mul(w)? > budget {
        return None;
    }
    let mut out = String::with_capacity(n + 64);
    out.push_str("\x1bP0;1;0q\"1;1;");
    push_number(&mut out, full_w);
    out.push(';');
    push_number(&mut out, full_h);
    for (i, c) in palette.iter().enumerate() {
        out.push('#');
        push_number(&mut out, i);
        out.push_str(";2");
        for &p in c {
            out.push(';');
            push_number(&mut out, p as usize);
        }
    }
    // per colour, the dots of the band in each column (bit k is row k)
    let mut dots = vec![0u8; palette.len() * w];
    let mut seen = vec![false; palette.len()];
    for y0 in (0..full_h).step_by(6) {
        seen.fill(false);
        let end = full_h.min(y0 + 6);
        for y in y0 / grain..(end - 1) / grain + 1 {
            // the rows of the band that show this row of the picture
            let bits = (y0..end).filter(|row| row / grain == y).fold(0u8, |bits, row| bits | 1 << (row - y0));
            for (x, &c) in index[y * w..(y + 1) * w].iter().enumerate() {
                if c == NONE {
                    continue;
                }
                let c = c as usize;
                if !seen[c] {
                    seen[c] = true;
                    dots[c * w..(c + 1) * w].fill(0);
                }
                dots[c * w + x] |= bits;
            }
        }
        let mut first = true;
        for c in (0..palette.len()).filter(|&c| seen[c]) {
            if !first {
                out.push('$');
            }
            first = false;
            out.push('#');
            push_number(&mut out, c);
            for run in dots[c * w..(c + 1) * w].chunk_by(|a, b| a == b) {
                let (glyph, long) = ((63 + run[0]) as char, run.len() * grain);
                // four and more of one character are written as a repeat
                if long >= 4 {
                    out.push('!');
                    push_number(&mut out, long);
                    out.push(glyph);
                } else {
                    for _ in 0..long {
                        out.push(glyph);
                    }
                }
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
        assert_eq!(sixel(&RED, 1, 1, 16, 1).unwrap(), "\x1bP0;1;0q\"1;1;1;1#0;2;100;0;0#0@-\x1b\\");
        // as a square of eight, over two bands
        assert_eq!(
            sixel(&RED, 1, 1, 16, 8).unwrap(),
            "\x1bP0;1;0q\"1;1;8;8#0;2;100;0;0#0!8~-#0!8B-\x1b\\"
        );
    }

    #[test]
    fn sixel_repeats_runs_of_four() {
        // three columns stay literal, four become a repeat
        let three = sixel(&rgba(&[RED; 3]), 3, 1, 16, 1).unwrap();
        assert!(three.ends_with("#0@@@-\x1b\\"), "{:?}", three);
        let four = sixel(&rgba(&[RED; 4]), 4, 1, 16, 1).unwrap();
        assert!(four.ends_with("#0!4@-\x1b\\"), "{:?}", four);
    }

    #[test]
    fn sixel_leaves_transparent_pixels_out() {
        let s = sixel(&rgba(&[CLEAR, RED]), 2, 1, 16, 1).unwrap();
        assert!(s.ends_with("#0?@-\x1b\\"), "{:?}", s);
        assert_eq!(sixel(&CLEAR, 1, 1, 16, 1).unwrap(), "\x1bP0;1;0q\"1;1;1;1-\x1b\\");
    }

    #[test]
    fn sixel_refuses_what_does_not_fit() {
        assert!(sixel(&RED, 0, 1, 16, 1).is_none());
        assert!(sixel(&RED, 2, 1, 16, 1).is_none());
        assert!(sixel(&RED, usize::MAX, 2, 16, 1).is_none());
        assert!(sixel(&RED, 1, 1, 0, 1).is_none());
        assert!(sixel(&RED, 1, 1, 65535, 1).is_none());
        assert!(sixel(&RED, 1, 1, 16, 0).is_none());
        assert!(sixel(&rgba(&[RED, RED]), 2, 1, 16, usize::MAX).is_none());
        // two colours on three columns need six bytes of dots
        let data = rgba(&[RED, BLUE, RED]);
        assert!(sixel_within(&data, 3, 1, 16, 1, 6).is_some());
        assert!(sixel_within(&data, 3, 1, 16, 1, 5).is_none());
    }

    #[test]
    fn a_palette_is_cut_where_the_pixels_are() {
        // 64 greys, and half of the pixels in the four darkest: 4 colours
        let mut px: Vec<[u8; 4]> = (0..64u8).map(|v| [v * 4, v * 4, v * 4, 255]).collect();
        px.extend((0..60).map(|v| [v % 4 * 4; 4]).map(|c| [c[0], c[1], c[2], 255]));
        let data = rgba(&px);
        let (palette, nodes) = palette_of(&data, 4);
        assert_eq!(palette.len(), 4);
        assert_eq!(nodes.len(), 7);
        let index = dither(&data, px.len(), &palette, &nodes);
        assert!(index.iter().all(|&c| c < 4));
        // one colour is one colour, however many are allowed
        assert_eq!(palette_of(&RED, 9).0, [[100, 0, 0]]);
    }

    #[test]
    fn many_colours_are_counted_in_cubes() {
        let px: Vec<[u8; 4]> = (0..40000u32).map(|v| [v as u8, (v >> 8) as u8, (v * 7) as u8, 255]).collect();
        let (all, shift) = buckets(&rgba(&px));
        assert!(all.len() <= BUCKETS && shift > 0);
        assert_eq!(all.iter().map(|b| b.count).sum::<u64>(), 40000);
        let red: u64 = px.iter().map(|p| p[0] as u64).sum();
        assert_eq!(all.iter().map(|b| b.sum[0]).sum::<u64>(), red);
    }
}

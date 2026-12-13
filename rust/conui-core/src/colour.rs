//! Colour parameters of the SGR sequences: `hex_to_rgb`, `nearest_256`,
//! `nearest_16` and render()'s `fg_param` / `bg_param` in
//! `console_ui/screen.py`.

/// Colour modes of `Screen.color_mode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    True,
    X256,
    X16,
}

const CUBE: [i64; 6] = [0, 95, 135, 175, 215, 255];

/// xterm's default 16 colours.
pub const ANSI16: [(i64, i64, i64); 16] = [
    (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
    (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
];

/// `_xterm_256_rgb(n)`.
pub fn xterm_256_rgb(n: usize) -> (i64, i64, i64) {
    if n < 16 {
        return ANSI16[n];
    }
    if n < 232 {
        let n = n - 16;
        return (CUBE[n / 36], CUBE[(n / 6) % 6], CUBE[n % 6]);
    }
    let g = 8 + 10 * (n as i64 - 232);
    (g, g, g)
}

fn dist(a: (i64, i64, i64), b: (i64, i64, i64)) -> i64 {
    (a.0 - b.0).pow(2) + (a.1 - b.1).pow(2) + (a.2 - b.2).pow(2)
}

/// `nearest_256(rgb)`: 16-255, the first of equal distances.
pub fn nearest_256(rgb: (i64, i64, i64)) -> usize {
    let mut best = i64::MAX;
    let mut n = 16;
    for k in 16..256 {
        let d = dist(xterm_256_rgb(k), rgb);
        if d < best {
            best = d;
            n = k;
        }
    }
    n
}

/// `nearest_16(rgb)`.
pub fn nearest_16(rgb: (i64, i64, i64)) -> usize {
    let mut best = i64::MAX;
    let mut n = 0;
    for (k, c) in ANSI16.iter().enumerate() {
        let d = dist(*c, rgb);
        if d < best {
            best = d;
            n = k;
        }
    }
    n
}

fn hex2(b: &[u8]) -> Option<i64> {
    let v = |c: u8| (c as char).to_digit(16).map(|d| d as i64);
    Some(v(b[0])? * 16 + v(b[1])?)
}

/// `hex_to_rgb` for the strings it is given in practice: `#rrggbb`,
/// `rrggbb`, `#rgb` (more `#` in front and characters after the six are
/// allowed, as in Python). `None` for anything else, including strings
/// Python's `int()` would still read (signs, blanks, non-ASCII digits):
/// the caller then asks Python.
pub fn hex_to_rgb(h: &str) -> Option<(i64, i64, i64)> {
    let h = h.trim_start_matches('#').as_bytes();
    let six: [u8; 6] = if h.len() == 3 {
        [h[0], h[0], h[1], h[1], h[2], h[2]]
    } else if h.len() >= 6 {
        // Python slices code points; only all-ASCII prefixes are taken here
        if !h[..6].is_ascii() {
            return None;
        }
        [h[0], h[1], h[2], h[3], h[4], h[5]]
    } else {
        return None;
    };
    Some((hex2(&six[0..2])?, hex2(&six[2..4])?, hex2(&six[4..6])?))
}

/// `int(v * keep)` for the shaded colours.
pub fn shade(rgb: (i64, i64, i64), keep: f64) -> (i64, i64, i64) {
    let f = |v: i64| ((v as f64) * keep).trunc() as i64;
    (f(rgb.0), f(rgb.1), f(rgb.2))
}

/// render()'s `fg_param` (`back` false) / `bg_param` (`back` true).
pub fn param(mode: Mode, back: bool, rgb: (i64, i64, i64)) -> String {
    match mode {
        Mode::True => format!("{};2;{};{};{}", if back { 48 } else { 38 }, rgb.0, rgb.1, rgb.2),
        Mode::X256 => format!("{};5;{}", if back { 48 } else { 38 }, nearest_256(rgb)),
        Mode::X16 => {
            let n = nearest_16(rgb) as i64;
            let v = if back {
                if n < 8 { 40 + n } else { 92 + n }
            } else if n < 8 {
                30 + n
            } else {
                82 + n
            };
            v.to_string()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hex() {
        assert_eq!(hex_to_rgb("#ff8800"), Some((255, 136, 0)));
        assert_eq!(hex_to_rgb("abc"), Some((170, 187, 204)));
        assert_eq!(hex_to_rgb("##123456zz"), Some((18, 52, 86)));
        assert_eq!(hex_to_rgb("#12"), None);
        assert_eq!(hex_to_rgb("winBg"), None);
    }

    #[test]
    fn modes() {
        assert_eq!(param(Mode::True, false, (1, 2, 3)), "38;2;1;2;3");
        assert_eq!(param(Mode::X256, true, (255, 255, 255)), "48;5;231");
        assert_eq!(param(Mode::X16, false, (255, 0, 0)), "91");
        assert_eq!(param(Mode::X16, true, (0, 0, 0)), "40");
        assert_eq!(shade((200, 100, 1), 0.45), (90, 45, 0));
    }
}

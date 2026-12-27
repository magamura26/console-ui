//! Line diff: the opcodes of `line_opcodes` in `console_ui/widgets_diff.py`.
//!
//! The lines come as numbers: equal lines have the same number, different
//! lines have different ones. The numbers are identities, not hashes, so
//! nothing here can take two different lines for equal.
//!
//! Lines that the other side does not have are changed in every diff, so
//! they are set aside first. The rest is cut in two at a point on a shortest
//! edit script, again and again, until a side of the box is empty:
//!
//! 1. Myers' middle snake (O(ND) time, linear space), up to a number of
//!    rounds that depends on the size of the box;
//! 2. past that, the two sides have little in common. A box of at most
//!    `Limits::area` line pairs is cut by Hirschberg's method, its rows
//!    computed 64 columns at a time (bit-parallel longest common
//!    subsequence);
//! 3. a larger box is cut where the search of step 1 got furthest.
//!
//! At last, changes that can be moved together become one.
//!
//! Steps 1 and 2 are exact: without step 3 the script is a shortest one.
//! Time: step 2 costs a box `n * m / 64` word operations with `n * m`
//! bounded, and step 3 a bounded number of rounds for at least as many lines
//! done, so the whole grows with the number of lines, not with its square.
//! Memory: a fixed number of bytes for each line, and every table is asked
//! for with `try_reserve`: when there is no room the answer is `None`.
//!
//! Bounded is not short. Two long texts with little in common and no unique
//! line are the slow case: 400 000 lines a side of 20 distinct ones take
//! about 5 s, and at that rate [`MAX_LINES`] lines some minutes. A diff
//! cannot be cancelled.

/// What an [`Op`] does, in the words of `difflib`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tag {
    Equal,
    Replace,
    Delete,
    Insert,
}

/// `a[i1..i2]` becomes `b[j1..j2]`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Op {
    pub tag: Tag,
    pub i1: usize,
    pub i2: usize,
    pub j1: usize,
    pub j2: usize,
}

#[derive(Clone, Copy)]
struct Limits {
    /// Lines of both sides together.
    lines: usize,
    /// Line pairs (`n * m`) of the largest box cut by step 2.
    area: u64,
    /// Rounds of step 1 in a box larger than that.
    rounds: usize,
}

/// The most lines, both sides together, that [`line_opcodes`] takes.
pub const MAX_LINES: usize = 1 << 26;

const LIMITS: Limits = Limits { lines: MAX_LINES, area: 1 << 30, rounds: 1024 };

/// Rounds that step 1 always gets.
const MIN_ROUNDS: usize = 32;

/// The opcodes that turn `a` into `b`: they cover both sides in order, no two
/// neighbours are both `Equal` or both a change. `None` when there are more
/// than [`MAX_LINES`] lines, when a line's number is not below the number of
/// lines of both sides together (the tables here are sized by the highest
/// one), or when memory runs out.
pub fn line_opcodes(a: &[u32], b: &[u32]) -> Option<Vec<Op>> {
    opcodes_within(a, b, LIMITS)
}

fn opcodes_within(a: &[u32], b: &[u32], limits: Limits) -> Option<Vec<Op>> {
    let total = a.len().checked_add(b.len()).filter(|&t| t <= limits.lines)?;
    // the numbers have no gaps when they are given out in order: this is
    // how many distinct lines there are
    let kinds = a.iter().chain(b).max().map_or(0, |&c| c as usize + 1);
    if kinds > total {
        return None;
    }
    let mut a_changed = filled(false, a.len())?;
    let mut b_changed = filled(false, b.len())?;
    let (ka, ia) = shared(a, b, kinds, &mut a_changed)?;
    let (kb, ib) = shared(b, a, kinds, &mut b_changed)?;
    Differ::new(&ka, &kb, kinds, limits).run(|x| a_changed[ia[x] as usize] = true, |y| b_changed[ib[y] as usize] = true)?;
    opcodes(joined(changes(&a_changed, &b_changed)?, a, b)?, a.len(), b.len())
}

/// Makes `v` at least `n` long; `None` when there is no memory for it.
fn grow<T: Copy>(v: &mut Vec<T>, n: usize, with: T) -> Option<()> {
    if n > v.len() {
        v.try_reserve_exact(n - v.len()).ok()?;
        v.resize(n, with);
    }
    Some(())
}

/// `vec![with; n]`, or `None` when there is no memory for it.
fn filled<T: Copy>(with: T, n: usize) -> Option<Vec<T>> {
    let mut v = Vec::new();
    grow(&mut v, n, with)?;
    Some(v)
}

/// An empty vector with room for `n`, or `None`.
fn room<T>(n: usize) -> Option<Vec<T>> {
    let mut v = Vec::new();
    v.try_reserve_exact(n).ok()?;
    Some(v)
}

/// `v.push(x)`, or `None` when there is no memory for it.
#[inline]
fn push<T>(v: &mut Vec<T>, x: T) -> Option<()> {
    v.try_reserve(1).ok()?;
    v.push(x);
    Some(())
}

/// The lines of `a` that `b` has too, and where they are in `a`. The others
/// are marked in `changed`.
fn shared(a: &[u32], b: &[u32], kinds: usize, changed: &mut [bool]) -> Option<(Vec<u32>, Vec<u32>)> {
    let mut known = filled(false, kinds)?;
    for &c in b {
        known[c as usize] = true;
    }
    let kept = a.iter().filter(|&&c| known[c as usize]).count();
    let mut lines = room(kept)?;
    let mut at = room(kept)?;
    for (i, &c) in a.iter().enumerate() {
        if known[c as usize] {
            lines.push(c);
            at.push(i as u32);
        } else {
            changed[i] = true;
        }
    }
    Some((lines, at))
}

/// `a[a0..a1]` against `b[b0..b1]`.
#[derive(Clone, Copy)]
struct Area {
    a0: usize,
    a1: usize,
    b0: usize,
    b1: usize,
}

/// The runs of changed lines. The unchanged ones between them pair up one to
/// one.
fn changes(a_changed: &[bool], b_changed: &[bool]) -> Option<Vec<Area>> {
    let run = |s: &[bool], from: usize| s[from..].iter().take_while(|&&c| c).count();
    let mut out = Vec::new();
    let (mut a0, mut b0) = (0, 0);
    loop {
        let (a1, b1) = (a0 + run(a_changed, a0), b0 + run(b_changed, b0));
        if a1 > a0 || b1 > b0 {
            push(&mut out, Area { a0, a1, b0, b1 })?;
        }
        // Both sides at once, up to the next change on either: a scan of
        // one side alone may read far past it, again for each change.
        let same = a_changed[a1..].iter().zip(&b_changed[b1..]).take_while(|&(&x, &y)| !x && !y).count();
        if same == 0 {
            return Some(out);
        }
        (a0, b0) = (a1 + same, b1 + same);
    }
}

/// Most unchanged lines between two changes that [`joined`] looks at.
const MAX_SLIDE: usize = 256;

/// An insertion between repeated lines can stand in more than one place
/// (with `x y` inserted before `x`, or `y x` after it, the text is the same),
/// and so can a deletion. Moves one next to its neighbour where that makes
/// one change of the two. The number of changed lines stays.
fn joined(changes: Vec<Area>, a: &[u32], b: &[u32]) -> Option<Vec<Area>> {
    // whether lines [from, to) can move by `by` lines down, or up
    let down = |s: &[u32], from: usize, to: usize, by: usize| s[from..from + by] == s[to..to + by];
    let up = |s: &[u32], from: usize, to: usize, by: usize| s[from - by..from] == s[to - by..to];
    let mut out: Vec<Area> = room(changes.len())?;
    for mut h in changes {
        while let Some(&g) = out.last() {
            let gap = h.a0 - g.a1;
            if gap > MAX_SLIDE {
                break;
            }
            h = if g.a0 == g.a1 && down(b, g.b0, g.b1, gap) {
                Area { b0: g.b0 + gap, ..h }
            } else if g.b0 == g.b1 && down(a, g.a0, g.a1, gap) {
                Area { a0: g.a0 + gap, ..h }
            } else if h.a0 == h.a1 && up(b, h.b0, h.b1, gap) {
                Area { b1: h.b1 - gap, ..g }
            } else if h.b0 == h.b1 && up(a, h.a0, h.a1, gap) {
                Area { a1: h.a1 - gap, ..g }
            } else {
                break;
            };
            out.pop();
        }
        out.push(h);
    }
    Some(out)
}

fn opcodes(changes: Vec<Area>, n: usize, m: usize) -> Option<Vec<Op>> {
    let mut ops = room(2 * changes.len() + 1)?;
    let (mut i, mut j) = (0, 0);
    // an empty change at the end closes the last run of unchanged lines
    for Area { a0, a1, b0, b1 } in changes.into_iter().chain([Area { a0: n, a1: n, b0: m, b1: m }]) {
        if a0 > i {
            ops.push(Op { tag: Tag::Equal, i1: i, i2: a0, j1: j, j2: b0 });
        }
        let tag = match (a1 > a0, b1 > b0) {
            (true, true) => Tag::Replace,
            (true, false) => Tag::Delete,
            (false, true) => Tag::Insert,
            (false, false) => break,
        };
        ops.push(Op { tag, i1: a0, i2: a1, j1: b0, j2: b1 });
        (i, j) = (a1, b1);
    }
    Some(ops)
}

enum Cut {
    /// On a shortest script.
    Exact(usize, usize),
    /// Out of rounds; the point the search got furthest at.
    Furthest(usize, usize),
}

/// No point of the box is reached on this diagonal. Far enough below zero
/// that adding a length keeps it negative.
const NONE: i32 = i32::MIN / 2;

const END: u32 = u32::MAX;

/// Where a line occurs in the columns of the box at hand.
#[derive(Clone, Copy)]
struct Sym {
    /// Its last column; `Differ::next` has the others.
    head: u32,
    count: u32,
    /// Its row in the table of ready masks.
    slot: u32,
}

const NO_SYM: Sym = Sym { head: END, count: 0, slot: END };

struct Differ<'a> {
    a: &'a [u32],
    b: &'a [u32],
    /// The numbers of the lines are below this.
    kinds: usize,
    limits: Limits,
    /// Furthest reaching points by diagonal, from the start and from the end.
    vf: Vec<i32>,
    vb: Vec<i32>,
    /// By line number, made when step 2 first runs; every entry is `NO_SYM`
    /// between two uses.
    syms: Vec<Sym>,
    next: Vec<u32>,
}

impl<'a> Differ<'a> {
    fn new(a: &'a [u32], b: &'a [u32], kinds: usize, limits: Limits) -> Self {
        Differ { a, b, kinds, limits, vf: Vec::new(), vb: Vec::new(), syms: Vec::new(), next: Vec::new() }
    }

    /// Calls `del` and `ins` with the changed lines of `a` and `b`. `None`
    /// when memory runs out.
    fn run(&mut self, mut del: impl FnMut(usize), mut ins: impl FnMut(usize)) -> Option<()> {
        let (a, b) = (self.a, self.b);
        // a list of boxes and not recursion: cuts of step 3 may be lopsided
        let mut todo = Vec::new();
        push(&mut todo, Area { a0: 0, a1: a.len(), b0: 0, b1: b.len() })?;
        while let Some(Area { mut a0, mut a1, mut b0, mut b1 }) = todo.pop() {
            while a0 < a1 && b0 < b1 && a[a0] == b[b0] {
                a0 += 1;
                b0 += 1;
            }
            while a0 < a1 && b0 < b1 && a[a1 - 1] == b[b1 - 1] {
                a1 -= 1;
                b1 -= 1;
            }
            let (n, m) = (a1 - a0, b1 - b0);
            if n == 0 || m == 0 {
                (a0..a1).for_each(&mut del);
                (b0..b1).for_each(&mut ins);
                continue;
            }
            if n == 1 || m == 1 {
                // at most one line is kept
                let hit = if n == 1 {
                    b[b0..b1].iter().position(|&c| c == a[a0]).map(|y| (a0, b0 + y))
                } else {
                    a[a0..a1].iter().position(|&c| c == b[b0]).map(|x| (a0 + x, b0))
                };
                (a0..a1).filter(|&x| hit.is_none_or(|h| h.0 != x)).for_each(&mut del);
                (b0..b1).filter(|&y| hit.is_none_or(|h| h.1 != y)).for_each(&mut ins);
                continue;
            }
            let (x, y) = self.cut(&a[a0..a1], &b[b0..b1])?;
            // both parts are smaller than the box, or this would not end
            debug_assert!(x + y > 0 && x + y < n + m);
            push(&mut todo, Area { a0: a0 + x, a1, b0: b0 + y, b1 })?;
            push(&mut todo, Area { a0, a1: a0 + x, b0, b1: b0 + y })?;
        }
        Some(())
    }

    /// Where to cut a box with two lines or more on each side, whose first
    /// lines differ and whose last lines differ.
    fn cut(&mut self, a: &[u32], b: &[u32]) -> Option<(usize, usize)> {
        let area = a.len() as u64 * b.len() as u64; // (each below 2^26)
        let small = area <= self.limits.area;
        // less work than step 2 would be
        let rounds = if small { ((area as f64).sqrt() / 16.0) as usize } else { self.limits.rounds };
        match self.middle_snake(a, b, rounds.max(MIN_ROUNDS))? {
            Cut::Furthest(..) if small => self.hirschberg(a, b),
            Cut::Exact(x, y) | Cut::Furthest(x, y) => Some((x, y)),
        }
    }

    /// Myers' search from both ends: round `d` finds the furthest point that
    /// `d` changed lines reach on each diagonal `x - y`, and ends when a
    /// point from the start and one from the end meet. Diagonals and steps
    /// outside the box are left out, so every point is a real one.
    fn middle_snake(&mut self, a: &[u32], b: &[u32], rounds: usize) -> Option<Cut> {
        let (n, m) = (a.len() as i32, b.len() as i32);
        let rounds = rounds.min((a.len() + b.len()).div_ceil(2)) as i32;
        let delta = n - m;
        let odd = delta & 1 != 0;
        // diagonal k is at k + mid
        let mid = rounds + 1;
        let size = 2 * mid as usize + 1;
        grow(&mut self.vf, size, NONE)?;
        grow(&mut self.vb, size, NONE)?;
        let (vf, vb) = (&mut self.vf[..size], &mut self.vb[..size]);
        let at = |k: i32| (k + mid) as usize;
        for d in 0..=rounds {
            // the diagonals beside the ones of the last round
            for v in [&mut *vf, &mut *vb] {
                v[at(-d - 1)] = NONE;
                v[at(d + 1)] = if d == 0 { 0 } else { NONE };
            }
            // -d ..= d in steps of two, inside -m ..= n
            let lo = if d <= m { -d } else { -m + ((d - m) & 1) };
            let hi = if d <= n { d } else { n - ((d - n) & 1) };
            let mut k = lo;
            while k <= hi {
                let mut x = furthest(vf, at(k), k, n, m);
                if x >= 0 {
                    while x < n && x - k < m && a[x as usize] == b[(x - k) as usize] {
                        x += 1;
                    }
                }
                vf[at(k)] = x;
                let kb = delta - k;
                if odd && kb.abs() < d && x + vb[at(kb)] >= n {
                    return Some(Cut::Exact(x as usize, (x - k) as usize));
                }
                k += 2;
            }
            // the same from the end: x and y count backwards
            let mut k = lo;
            while k <= hi {
                let mut x = furthest(vb, at(k), k, n, m);
                if x >= 0 {
                    while x < n && x - k < m && a[(n - 1 - x) as usize] == b[(m - 1 - x + k) as usize] {
                        x += 1;
                    }
                }
                vb[at(k)] = x;
                let kf = delta - k;
                if !odd && kf.abs() <= d && x + vf[at(kf)] >= n {
                    return Some(Cut::Exact((n - x) as usize, (m - x + k) as usize));
                }
                k += 2;
            }
        }
        // the diagonals of the last round; the point with the most lines
        // done. There is one: a search that has not met the other goes on.
        let best = |v: &[i32]| {
            (-rounds..=rounds).step_by(2).filter(|&k| v[at(k)] >= 0 && (-m..=n).contains(&k)).map(|k| (2 * v[at(k)] - k, k)).max().unwrap_or((0, 0))
        };
        let (fs, fk) = best(vf);
        let (bs, bk) = best(vb);
        Some(if fs >= bs {
            let x = (fs + fk) / 2;
            Cut::Furthest(x as usize, (x - fk) as usize)
        } else {
            let x = (bs + bk) / 2;
            Cut::Furthest((n - x) as usize, (m - x + bk) as usize)
        })
    }

    /// Hirschberg's cut: the middle of `a` and the column of `b` where the
    /// common subsequences of the two halves are longest together.
    fn hirschberg(&mut self, a: &[u32], b: &[u32]) -> Option<(usize, usize)> {
        let x = a.len() / 2;
        let m = b.len();
        let head = self.lcs_row(a[..x].iter(), b.iter(), m)?;
        let tail = self.lcs_row(a[x..].iter().rev(), b.iter().rev(), m)?;
        // a zero bit j: one line more in common with b[..=j] than with b[..j]
        let grows = |v: &[u64], j: usize| v[j / 64] >> (j % 64) & 1 == 0;
        let mut both = (0..m).filter(|&j| grows(&tail, j)).count();
        let (mut best, mut y) = (both, 0);
        for j in 0..m {
            both += grows(&head, j) as usize;
            both -= grows(&tail, m - 1 - j) as usize;
            if both > best {
                (best, y) = (both, j + 1);
            }
        }
        Some((x, y))
    }

    /// The last row of the table of longest common subsequences of `a` and
    /// the prefixes of `b`, as bits (Hyyrö's form: a zero is a step up).
    fn lcs_row<'s>(&mut self, a: impl Iterator<Item = &'s u32>, b: impl Iterator<Item = &'s u32> + Clone, m: usize) -> Option<Vec<u64>> {
        let words = m.div_ceil(64);
        grow(&mut self.next, m, END)?;
        grow(&mut self.syms, self.kinds, NO_SYM)?;
        let (syms, next) = (&mut self.syms, &mut self.next);
        for (j, &c) in b.clone().enumerate() {
            let s = &mut syms[c as usize];
            next[j] = s.head;
            s.head = j as u32;
            s.count += 1;
        }
        // A line with more columns than a mask has words gets its mask once
        // (fewer than 64 lines can: at most 8 bytes for each column). For the
        // others the bits are set for each row, at most one a word.
        let mut ready: Vec<u64> = Vec::new();
        for &c in b.clone() {
            let s = &mut syms[c as usize];
            if s.count as usize > words && s.slot == END {
                s.slot = (ready.len() / words) as u32;
                let size = ready.len() + words;
                grow(&mut ready, size, 0)?;
                let mask = &mut ready[s.slot as usize * words..];
                columns(s.head, next, |j| mask[j / 64] |= 1 << (j % 64));
            }
        }
        let mut v = filled(u64::MAX, words)?;
        let mut mask = filled(0u64, words)?;
        for &c in a {
            let s = syms[c as usize];
            if s.slot != END {
                let from = s.slot as usize * words;
                add_line(&mut v, &ready[from..from + words]);
            } else if s.head != END {
                columns(s.head, next, |j| mask[j / 64] |= 1 << (j % 64));
                add_line(&mut v, &mask);
                columns(s.head, next, |j| mask[j / 64] = 0);
            }
        }
        for &c in b {
            syms[c as usize] = NO_SYM;
        }
        Some(v)
    }
}

/// The furthest `x` on diagonal `k` (entry `i` of `v`) one changed line after
/// the points beside it, or `NONE`.
#[inline(always)]
fn furthest(v: &[i32], i: usize, k: i32, n: i32, m: i32) -> i32 {
    let down = if v[i + 1] - k <= m { v[i + 1] } else { NONE };
    let right = if v[i - 1] < n { v[i - 1] + 1 } else { NONE };
    let x = down.max(right);
    if x < 0 { NONE } else { x }
}

/// Calls `f` with the columns of a line, last to first.
#[inline]
fn columns(head: u32, next: &[u32], mut f: impl FnMut(usize)) {
    let mut j = head;
    while j != END {
        f(j as usize);
        j = next[j as usize];
    }
}

/// One more line of `a`, which is in the columns `mask`.
#[inline]
fn add_line(v: &mut [u64], mask: &[u64]) {
    let mut carry = false;
    for (v, &k) in v.iter_mut().zip(mask) {
        let u = *v & k;
        let (s, c1) = v.overflowing_add(u);
        let (s, c2) = s.overflowing_add(carry as u64);
        carry = c1 | c2;
        *v = s | (*v & !k);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    use std::alloc::{GlobalAlloc, Layout, System};
    use std::cell::Cell;
    use std::sync::mpsc;
    use std::time::Duration;

    thread_local! {
        /// Allocations this thread still gets; below zero: no limit.
        static LEFT: Cell<i64> = const { Cell::new(-1) };
    }

    /// The system's allocator, out of memory on demand. A plain `vec!` or
    /// `push` ends the test process then, `try_reserve` gives an error.
    struct Scarce;

    fn granted() -> bool {
        LEFT.with(|l| {
            let n = l.get();
            if n > 0 {
                l.set(n - 1);
            }
            n != 0
        })
    }

    unsafe impl GlobalAlloc for Scarce {
        unsafe fn alloc(&self, l: Layout) -> *mut u8 {
            if granted() { System.alloc(l) } else { std::ptr::null_mut() }
        }
        unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
            System.dealloc(p, l)
        }
        unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
            if granted() { System.realloc(p, l, n) } else { std::ptr::null_mut() }
        }
    }

    #[global_allocator]
    static ALLOC: Scarce = Scarce;

    /// xorshift: the tests need no crate for random numbers.
    struct Rng(u64);

    impl Rng {
        fn below(&mut self, n: usize) -> usize {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            (self.0 >> 33) as usize % n
        }

        fn lines(&mut self, n: usize, kinds: usize) -> Vec<u32> {
            (0..n).map(|_| self.below(kinds) as u32).collect()
        }
    }

    /// Lines of a shortest edit script, by the plain quadratic table.
    fn distance(a: &[u32], b: &[u32]) -> usize {
        let mut row = vec![0usize; b.len() + 1];
        for x in a {
            let mut diag = 0;
            for (j, y) in b.iter().enumerate() {
                let up = row[j + 1];
                row[j + 1] = if x == y { diag + 1 } else { up.max(row[j]) };
                diag = up;
            }
        }
        a.len() + b.len() - 2 * row[b.len()]
    }

    /// Checks that `ops` turn `a` into `b` and have the shape of
    /// `get_opcodes`; returns the number of changed lines.
    fn check(a: &[u32], b: &[u32], ops: &[Op]) -> usize {
        let (mut i, mut j, mut changed) = (0, 0, 0);
        let mut last = None;
        for o in ops {
            assert_eq!((o.i1, o.j1), (i, j));
            let (di, dj) = (o.i2 - o.i1, o.j2 - o.j1);
            match o.tag {
                Tag::Equal => assert!(di > 0 && a[o.i1..o.i2] == b[o.j1..o.j2]),
                Tag::Replace => assert!(di > 0 && dj > 0),
                Tag::Delete => assert!(di > 0 && dj == 0),
                Tag::Insert => assert!(di == 0 && dj > 0),
            }
            let equal = o.tag == Tag::Equal;
            assert_ne!(last, Some(equal), "neighbours not merged");
            last = Some(equal);
            if !equal {
                changed += di + dj;
            }
            (i, j) = (o.i2, o.j2);
        }
        assert_eq!((i, j), (a.len(), b.len()));
        changed
    }

    /// Line numbers must be below the number of lines: pad with lines both
    /// sides share.
    fn within(a: &[u32], b: &[u32], limits: Limits) -> usize {
        let top = a.iter().chain(b).max().map_or(0, |&c| c as usize + 1);
        let pad: Vec<u32> = (0..top as u32).collect();
        let (a, b) = ([&pad, a].concat(), [&pad, b].concat());
        check(&a, &b, &opcodes_within(&a, &b, limits).unwrap())
    }

    fn op(tag: Tag, i1: usize, i2: usize, j1: usize, j2: usize) -> Op {
        Op { tag, i1, i2, j1, j2 }
    }

    #[test]
    fn small_cases() {
        assert_eq!(line_opcodes(&[], &[]).unwrap(), []);
        assert_eq!(line_opcodes(&[0, 1], &[]).unwrap(), [op(Tag::Delete, 0, 2, 0, 0)]);
        assert_eq!(line_opcodes(&[], &[0]).unwrap(), [op(Tag::Insert, 0, 0, 0, 1)]);
        assert_eq!(line_opcodes(&[0, 1], &[0, 1]).unwrap(), [op(Tag::Equal, 0, 2, 0, 2)]);
        assert_eq!(line_opcodes(&[0], &[1]).unwrap(), [op(Tag::Replace, 0, 1, 0, 1)]);
        assert_eq!(
            line_opcodes(&[0, 1, 2, 3], &[0, 4, 2, 3, 5]).unwrap(),
            [op(Tag::Equal, 0, 1, 0, 1), op(Tag::Replace, 1, 2, 1, 2), op(Tag::Equal, 2, 4, 2, 4), op(Tag::Insert, 4, 4, 4, 5)]
        );
    }

    #[test]
    fn refuses_what_the_tables_cannot_hold() {
        assert!(line_opcodes(&[0, 2], &[]).is_none());
        assert!(line_opcodes(&[u32::MAX], &[u32::MAX]).is_none());
        let few = Limits { lines: 3, ..LIMITS };
        assert!(opcodes_within(&[0, 1], &[0], few).is_some());
        assert!(opcodes_within(&[0, 1], &[0, 1], few).is_none());
    }

    #[test]
    fn neighbouring_changes_become_one() {
        let area = |a0, a1, b0, b1| Area { a0, a1, b0, b1 };
        let shape = |v: Option<Vec<Area>>| v.unwrap().iter().map(|c| (c.a0, c.a1, c.b0, c.b1)).collect::<Vec<_>>();
        // an insertion moves down to the next change, or up to the one before
        let (a, b) = ([0, 1, 4], [0, 1, 1, 5]);
        assert_eq!(shape(joined(vec![area(1, 1, 1, 2), area(2, 3, 3, 4)], &a, &b)), [(2, 3, 2, 4)]);
        let (a, b) = ([4, 1, 0], [5, 1, 1, 0]);
        assert_eq!(shape(joined(vec![area(0, 1, 0, 1), area(2, 2, 2, 3)], &a, &b)), [(0, 1, 0, 2)]);
        // and so does a deletion
        assert_eq!(shape(joined(vec![area(1, 2, 1, 1), area(3, 4, 2, 3)], &[0, 1, 1, 5], &[0, 1, 4])), [(2, 4, 2, 3)]);
        assert_eq!(shape(joined(vec![area(0, 1, 0, 1), area(2, 3, 2, 2)], &[5, 1, 1, 0], &[4, 1, 0])), [(0, 2, 0, 1)]);
        // other lines between them: nothing moves
        let (a, b) = ([0, 1, 4], [0, 2, 1, 5]);
        assert_eq!(shape(joined(vec![area(1, 1, 1, 2), area(2, 3, 3, 4)], &a, &b)), [(1, 1, 1, 2), (2, 3, 3, 4)]);
    }

    #[test]
    fn every_pair_of_short_sequences_is_shortest() {
        // all sequences of up to 5 lines of 3 kinds, against each other
        let mut all: Vec<Vec<u32>> = vec![vec![]];
        let mut from = 0;
        for _ in 0..5 {
            let to = all.len();
            for i in from..to {
                for c in 0..3 {
                    let mut s = all[i].clone();
                    s.push(c);
                    all.push(s);
                }
            }
            from = to;
        }
        for a in &all {
            for b in &all {
                assert_eq!(within(a, b, LIMITS), distance(a, b), "{:?} {:?}", a, b);
            }
        }
    }

    #[test]
    fn random_sequences_are_shortest() {
        let mut r = Rng(0x9E37_79B9_7F4A_7C15);
        for round in 0..1500 {
            let kinds = [1, 2, 3, 5, 20, 100][r.below(6)];
            let (n, m) = (r.below(200), r.below(200));
            let a = r.lines(n, kinds);
            let mut b = if round % 2 == 0 { r.lines(m, kinds) } else { a.clone() };
            for _ in 0..r.below(30) {
                let at = r.below(b.len() + 1);
                if at < b.len() && r.below(2) == 0 {
                    b.remove(at);
                } else {
                    b.insert(at, r.below(kinds) as u32);
                }
            }
            assert_eq!(within(&a, &b, LIMITS), distance(&a, &b), "{:?} {:?}", a, b);
        }
    }

    #[test]
    fn each_way_to_cut_agrees_with_the_table() {
        let mut r = Rng(42);
        for _ in 0..400 {
            let kinds = [2, 3, 8, 70][r.below(4)];
            let (n, m) = (2 + r.below(300), 2 + r.below(300));
            let (a, b) = (r.lines(n, kinds), r.lines(m, kinds));
            let want = distance(&a, &b);
            let mut d = Differ::new(&a, &b, kinds, LIMITS);
            let on_a_shortest = |(x, y): (usize, usize)| distance(&a[..x], &b[..y]) + distance(&a[x..], &b[y..]) == want;
            assert!(on_a_shortest(d.hirschberg(&a, &b).unwrap()));
            match d.middle_snake(&a, &b, usize::MAX).unwrap() {
                Cut::Exact(x, y) => assert!(on_a_shortest((x, y))),
                Cut::Furthest(..) => panic!("the search always meets"),
            }
            assert!(d.syms.iter().all(|s| s.head == END && s.count == 0 && s.slot == END));
        }
    }

    #[test]
    fn the_inexact_cut_still_gives_a_diff() {
        // no box is small enough for step 2
        let rough = Limits { area: 0, rounds: 1, ..LIMITS };
        let mut r = Rng(7);
        for _ in 0..200 {
            let kinds = 2 + r.below(30);
            let (n, m) = (r.below(900), r.below(900));
            let (a, b) = (r.lines(n, kinds), r.lines(m, kinds));
            assert!(within(&a, &b, rough) >= distance(&a, &b));
        }
    }

    #[test]
    fn lopsided_and_periodic_boxes() {
        let two = |n: usize| (0..n).map(|i| (i % 2) as u32).collect::<Vec<_>>();
        let mut other = two(3000);
        other.reverse();
        for (a, b) in [
            (two(3000), other),
            (vec![0; 3000], two(3000)),
            (vec![0, 1, 0], two(5000)),
            (two(5000), vec![1, 1]),
            ((0..2000).collect(), (0..2000).rev().collect()),
        ] {
            assert_eq!(within(&a, &b, LIMITS), distance(&a, &b));
        }
    }

    #[test]
    fn long_input_without_unique_lines_ends_soon() {
        // 2 * 60 000 lines: 3.6e9 line pairs, past the exact cuts
        let mut r = Rng(3);
        let (a, b) = (r.lines(60_000, 20), r.lines(60_000, 20));
        let changed = check(&a, &b, &line_opcodes(&a, &b).unwrap());
        assert!(changed < 2 * 60_000 * 7 / 10, "{}", changed);
    }

    #[test]
    fn step_two_allocates_only_when_it_runs() {
        let (a, b): (Vec<u32>, Vec<u32>) = ((0..1000).collect(), (1..1000).collect());
        let mut d = Differ::new(&a, &b, 1000, LIMITS);
        d.run(|_| (), |_| ()).unwrap();
        assert_eq!((d.syms.capacity(), d.next.capacity()), (0, 0));
    }

    #[test]
    fn no_memory_gives_no_answer() {
        // Every allocation fails once. One that cannot fail would end the
        // process here.
        let mut r = Rng(11);
        // few kinds: ready masks; many: masks bit by bit; small area: step 3
        for (kinds, limits) in [(2, LIMITS), (300, LIMITS), (20, Limits { area: 0, rounds: 1, ..LIMITS })] {
            let (a, b) = (r.lines(700, kinds), r.lines(700, kinds));
            let want = opcodes_within(&a, &b, limits);
            assert!(want.is_some());
            let mut n = 0;
            loop {
                LEFT.with(|l| l.set(n));
                let got = opcodes_within(&a, &b, limits);
                LEFT.with(|l| l.set(-1));
                if got.is_some() {
                    assert_eq!(got, want);
                    break;
                }
                n += 1;
            }
            assert!(n > 10, "{}", n);
        }
        assert!(filled(0u64, usize::MAX).is_none() && room::<Op>(usize::MAX).is_none());
    }

    /// Lines `0..n`, and the same with a new line after each `every`-th.
    fn spaced(n: u32, every: u32) -> (Vec<u32>, Vec<u32>) {
        let mut b = Vec::new();
        for i in 0..n {
            b.push(i);
            if i % every == every - 1 {
                b.push(n + i / every);
            }
        }
        ((0..n).collect(), b)
    }

    /// Diffs `a` and `b` in a thread of its own and fails when that takes
    /// longer than `SOON`; a quadratic scan of these sizes takes hours.
    /// Returns the changed lines and the opcodes.
    fn soon(a: Vec<u32>, b: Vec<u32>) -> (usize, usize) {
        const SOON: Duration = Duration::from_secs(20);
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            let ops = line_opcodes(&a, &b).unwrap();
            tx.send((ops, a, b)).ok();
        });
        let (ops, a, b) = rx.recv_timeout(SOON).expect("the diff takes too long");
        (check(&a, &b, &ops), ops.len())
    }

    #[test]
    fn a_line_inserted_after_each_of_a_million() {
        let (a, b) = spaced(1_000_000, 1);
        assert_eq!(soon(a, b), (1_000_000, 2_000_000));
    }

    #[test]
    fn a_line_deleted_after_each_of_a_million() {
        let (a, b) = spaced(1_000_000, 1);
        assert_eq!(soon(b, a), (1_000_000, 2_000_000));
    }

    #[test]
    fn a_line_inserted_after_every_tenth_of_a_million() {
        let (a, b) = spaced(1_000_000, 10);
        assert_eq!(soon(a, b), (100_000, 200_000));
    }
}

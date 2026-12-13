//! Dirty-mask settle: the kernel behind `App._settle_dirty` (`console_ui/app.py`).
//!
//! After a frame is composed, a cell must be painted iff it was already owed
//! when the frame began (`dirty0[i] != 0`) or its value now differs from the
//! frame-start snapshot. The caller has already copied `dirty0` into `dirty`
//! and handled the "nothing changed at all" and "resized mid-frame" cases.
//!
//! Result, per row of `cols` cells:
//! - a row where no cell differs keeps `dirty0` as it was (values not
//!   normalised, exactly as the Python `dirty[:] = dirty0` left them);
//! - a row where some cell differs gets `1` for every differing cell and
//!   `dirty0[i] != 0` (normalised to 0/1) elsewhere, and its first buffer
//!   index is reported.
//!
//! Normalising a changed row is skipped when `dirty0` is all zero, as in the
//! Python code; the result is the same either way.

/// Settle `dirty` in place. `differs(i)` says whether cell `i` differs from
/// the snapshot in any of its four lists; it is called at most once per cell
/// and only in row order. Returns the first buffer index of every row that
/// changed, or the first error `differs` returned.
#[allow(clippy::needless_range_loop)] // k is also the cell index given to `differs`
pub fn settle<E>(
    rows: usize,
    cols: usize,
    dirty: &mut [u8],
    dirty0: &[u8],
    mut differs: impl FnMut(usize) -> Result<bool, E>,
) -> Result<Vec<usize>, E> {
    let n = rows * cols;
    assert!(dirty.len() >= n && dirty0.len() >= n, "dirty masks shorter than the buffer");
    let plain = dirty0[..n].iter().all(|&d| d == 0);
    let mut changed = Vec::new();
    for b in (0..n).step_by(cols.max(1)) {
        let e = b + cols;
        let mut first = None;
        for i in b..e {
            if differs(i)? {
                first = Some(i);
                break;
            }
        }
        let Some(lo) = first else { continue };
        changed.push(b);
        if !plain {
            for k in b..e {
                dirty[k] = (dirty0[k] != 0) as u8;
            }
        }
        dirty[lo] = 1;
        for k in lo + 1..e {
            if differs(k)? {
                dirty[k] = 1;
            }
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::convert::Infallible;

    fn run(rows: usize, cols: usize, diff: &[usize], dirty0: &[u8]) -> (Vec<u8>, Vec<usize>) {
        let mut dirty = dirty0.to_vec();
        let got = settle::<Infallible>(rows, cols, &mut dirty, dirty0, |i| Ok(diff.contains(&i))).unwrap();
        (dirty, got)
    }

    /// The definition, cell by cell, for rows that changed.
    fn reference(rows: usize, cols: usize, diff: &[usize], dirty0: &[u8]) -> (Vec<u8>, Vec<usize>) {
        let mut dirty = dirty0.to_vec();
        let mut changed = vec![];
        for y in 0..rows {
            let b = y * cols;
            if (b..b + cols).any(|i| diff.contains(&i)) {
                changed.push(b);
                for i in b..b + cols {
                    dirty[i] = (dirty0[i] != 0 || diff.contains(&i)) as u8;
                }
            }
        }
        (dirty, changed)
    }

    #[test]
    fn nothing_differs_keeps_dirty0_raw() {
        let d0 = [0, 3, 0, 9, 0, 0];
        assert_eq!(run(2, 3, &[], &d0), (d0.to_vec(), vec![]));
    }

    #[test]
    fn one_cell_marks_one_cell() {
        let d0 = vec![0u8; 12];
        let (d, rows) = run(3, 4, &[6], &d0);
        assert_eq!(rows, vec![4]);
        assert_eq!(d.iter().filter(|&&x| x == 1).count(), 1);
        assert_eq!(d[6], 1);
    }

    #[test]
    fn changed_row_normalises_owed_cells_unchanged_row_does_not() {
        let d0 = [0, 2, 0, 7, 0, 5];
        let (d, rows) = run(2, 3, &[2], &d0);
        assert_eq!(rows, vec![0]);
        assert_eq!(d, vec![0, 1, 1, 7, 0, 5]);
    }

    #[test]
    fn every_pair_in_a_row_matches_the_definition() {
        let cols = 7;
        for d0 in [vec![0u8; cols], vec![0, 2, 0, 1, 0, 0, 9]] {
            for a in 0..cols {
                for b in a..cols {
                    let diff = [a, b];
                    assert_eq!(run(1, cols, &diff, &d0), reference(1, cols, &diff, &d0), "{a} {b} {d0:?}");
                }
            }
        }
    }

    #[test]
    fn errors_propagate() {
        let mut dirty = vec![0u8; 4];
        let r = settle(1, 4, &mut dirty, &[0; 4], |i| if i == 2 { Err("boom") } else { Ok(false) });
        assert_eq!(r, Err("boom"));
    }
}

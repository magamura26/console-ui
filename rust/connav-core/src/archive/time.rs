//! The times of a zip member. The format's own time is that of a DOS clock:
//! local time, two seconds a step, from 1980 to 2107 (APPNOTE.TXT 4.4.6).
//! Two extra fields hold a moment instead: the "extended timestamp" of
//! Info-ZIP (0x5455, seconds since 1970) and the NTFS field (0x000a, steps
//! of 100 ns since 1601). They count before the DOS time; what connav
//! writes has the first of them.

use super::zip::{extras, u16_at, u32_at, u64_at, Record};

#[cfg(unix)]
use crate::sys::unix::local_time;
#[cfg(windows)]
use crate::sys::windows::local_time;

const SECOND: i128 = 1_000_000_000;

/// Days from 1970-01-01 to a day of the Gregorian calendar.
pub(crate) fn days(y: i64, m: i64, d: i64) -> i64 {
    // years that begin in March, so that a leap day is a year's last
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let in_era = y.rem_euclid(400);
    let in_year = (153 * ((m + 9) % 12) + 2) / 5 + d - 1;
    era * 146_097 + in_era * 365 + in_era / 4 - in_era / 100 + in_year - 719_468
}

type Clock = (i32, u32, u32, u32, u32, u32);

fn seconds((y, mo, d, h, mi, s): Clock) -> i64 {
    days(y.into(), mo.into(), d.into()) * 86_400 + i64::from(h * 3600 + mi * 60 + s)
}

/// The moment the local clock showed `clock`.
fn from_local(clock: Clock) -> Option<i64> {
    let want = seconds(clock);
    let mut t = want;
    // the second round is for a day on which the clock was changed
    for _ in 0..2 {
        t = want - (seconds(local_time(t)?) - t);
    }
    Some(t)
}

pub fn of_zip(r: &Record) -> Option<i128> {
    for (id, d) in extras(&r.extra) {
        if id == 0x5455 && d.len() >= 5 && d[0] & 1 != 0 {
            return Some(i128::from(u32_at(d, 1) as i32) * SECOND);
        }
        // the attribute 1, 24 bytes long, after four bytes of nothing
        if id == 0x000a && d.len() >= 32 && u16_at(d, 4) == 1 && u16_at(d, 6) == 24 {
            return Some((i128::from(u64_at(d, 8)) - 116_444_736_000_000_000) * 100);
        }
    }
    let (date, time) = (u32::from(r.date), u32::from(r.time));
    let clock = (1980 + (date >> 9) as i32, date >> 5 & 15, date & 31, time >> 11, time >> 5 & 63, (time & 31) * 2);
    let real = (1..=12).contains(&clock.1) && clock.2 >= 1 && clock.3 < 24 && clock.4 < 60 && clock.5 < 60;
    real.then(|| from_local(clock)).flatten().map(|s| i128::from(s) * SECOND)
}

/// The date and the time of the DOS clock at that moment, the nearest one
/// it can show.
pub fn dos(mtime_ns: i128) -> (u16, u16) {
    let clock = i64::try_from(mtime_ns.div_euclid(SECOND)).ok().and_then(local_time);
    match clock {
        Some((y, mo, d, h, mi, s)) if (1980..=2107).contains(&y) => {
            (((y - 1980) as u16) << 9 | (mo << 5 | d) as u16, (h << 11 | mi << 5 | s.min(59) / 2) as u16)
        }
        Some((y, ..)) if y > 2107 => (127 << 9 | 12 << 5 | 31, 23 << 11 | 59 << 5 | 29),
        _ => (1 << 5 | 1, 0),
    }
}

/// The extra field with the moment; empty when 32 bits do not hold it.
pub fn extra(mtime_ns: i128) -> Vec<u8> {
    let Ok(secs) = i32::try_from(mtime_ns.div_euclid(SECOND)) else { return Vec::new() };
    let mut out = vec![0x55, 0x54, 5, 0, 1];
    out.extend(secs.to_le_bytes());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_local_clock_and_back() {
        assert_eq!(seconds((1970, 1, 1, 0, 0, 0)), 0);
        assert_eq!(seconds((2000, 2, 29, 12, 0, 1)), 951_825_601);
        for secs in [951_825_600i64, 1_719_835_200, 1_704_110_400, 315_619_200 + 86_400 * 3, 4_000_000_000] {
            assert_eq!(from_local(local_time(secs).unwrap()), Some(secs));
        }
    }

    #[test]
    fn dos_times() {
        // two seconds a step; the days of 1980 and 2107 are the borders
        let (date, time) = dos(1_719_835_201 * SECOND);
        let (y, mo, d, h, mi, s) = local_time(1_719_835_200).unwrap();
        assert_eq!((i32::from(date >> 9) + 1980, u32::from(date >> 5 & 15), u32::from(date & 31)), (y, mo, d));
        assert_eq!((u32::from(time >> 11), u32::from(time >> 5 & 63), u32::from(time & 31) * 2), (h, mi, s));
        assert_eq!(dos(0), (33, 0));
        assert_eq!(dos(9_000_000_000 * SECOND).0 >> 9, 127);
        assert_eq!(dos(i128::MAX), (33, 0));
        assert!(extra(5_000_000_000 * SECOND).is_empty());
    }
}

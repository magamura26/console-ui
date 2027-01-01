//! What an entry must be, apart from its name: a size, a time, attributes.
//! The panel filter (`listing.rs`) and the search (`find.rs`) use the same
//! rules, so that a filter and a search with the same numbers show the same
//! files.
//!
//! Every bound that is set must hold. Bounds include their ends. A value
//! that is not known (the entry was listed and its stat failed, or the
//! provider has no such value) holds no bound. A size is that of a file: a
//! folder, a link and a special file have none, and a size bound leaves
//! them out. Whether the filter is asked about folders at all is the
//! caller's rule: the listing keeps them, the search asks.
//!
//! Attributes come in three kinds, each as the bits that must be set and
//! the bits that must be clear: the Windows attributes (`Stat::attrs`, 0
//! where there are none, so a bit that must be set is never set there), the
//! permission bits (`Stat::mode`), and the row flags (`provider::HIDDEN`,
//! `EXEC`, `LINK` and so on), which exist everywhere.

use crate::events::Value;
use crate::ops::{MAX_TIME_NS, MIN_TIME_NS};
use crate::provider::{Entry, DIR, LINK, SPECIAL};

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Filter {
    /// Bytes, at least and at most.
    pub size_min: Option<u64>,
    pub size_max: Option<u64>,
    /// The modification time in nanoseconds since 1970.
    pub mtime_min_ns: Option<i128>,
    pub mtime_max_ns: Option<i128>,
    /// Windows attribute bits.
    pub attrs_set: u32,
    pub attrs_clear: u32,
    /// Permission bits (`0o7777`).
    pub mode_set: u32,
    pub mode_clear: u32,
    /// Row flags.
    pub flags_set: u32,
    pub flags_clear: u32,
}

impl Filter {
    /// Reads one fact by its name (the names of the fields). None: there is
    /// no such fact. `Some(false)`: the value is none for it.
    pub fn set(&mut self, key: &str, value: &Value) -> Option<bool> {
        fn put<T>(to: &mut T, value: Option<T>) -> bool {
            value.map(|v| *to = v).is_some()
        }
        let int = match value {
            Value::Int(i) => Some(*i),
            _ => None,
        };
        let size = || int.and_then(|i| u64::try_from(i).ok()).map(Some);
        let time = || int.filter(|ns| (MIN_TIME_NS..=MAX_TIME_NS).contains(ns)).map(Some);
        let bits = || int.and_then(|i| u32::try_from(i).ok());
        Some(match key {
            "size_min" => put(&mut self.size_min, size()),
            "size_max" => put(&mut self.size_max, size()),
            "mtime_min_ns" => put(&mut self.mtime_min_ns, time()),
            "mtime_max_ns" => put(&mut self.mtime_max_ns, time()),
            "attrs_set" => put(&mut self.attrs_set, bits()),
            "attrs_clear" => put(&mut self.attrs_clear, bits()),
            "mode_set" => put(&mut self.mode_set, bits()),
            "mode_clear" => put(&mut self.mode_clear, bits()),
            "flags_set" => put(&mut self.flags_set, bits()),
            "flags_clear" => put(&mut self.flags_clear, bits()),
            _ => return None,
        })
    }

    /// The facts that are asked for, as `set` takes them.
    pub fn facts(&self) -> Vec<(&'static str, i128)> {
        let bits = |v: u32| (v != 0).then_some(v as i128);
        [
            ("size_min", self.size_min.map(i128::from)),
            ("size_max", self.size_max.map(i128::from)),
            ("mtime_min_ns", self.mtime_min_ns),
            ("mtime_max_ns", self.mtime_max_ns),
            ("attrs_set", bits(self.attrs_set)),
            ("attrs_clear", bits(self.attrs_clear)),
            ("mode_set", bits(self.mode_set)),
            ("mode_clear", bits(self.mode_clear)),
            ("flags_set", bits(self.flags_set)),
            ("flags_clear", bits(self.flags_clear)),
        ]
        .into_iter()
        .filter_map(|(key, value)| Some((key, value?)))
        .collect()
    }

    /// Does it let everything through?
    pub fn is_empty(&self) -> bool {
        *self == Filter::default()
    }

    /// Does it ask for more than the flags an entry always has?
    pub fn needs_stat(&self) -> bool {
        let Filter { flags_set: _, flags_clear: _, size_min, size_max, mtime_min_ns, mtime_max_ns, attrs_set, attrs_clear, mode_set, mode_clear } = self;
        size_min.is_some() || size_max.is_some() || mtime_min_ns.is_some() || mtime_max_ns.is_some() || (attrs_set | attrs_clear | mode_set | mode_clear) != 0
    }

    /// Does it ask for a size?
    pub fn has_size(&self) -> bool {
        self.size_min.is_some() || self.size_max.is_some()
    }

    /// Is `entry` what is asked for?
    pub fn takes(&self, entry: &Entry) -> bool {
        if entry.flags & self.flags_set != self.flags_set || entry.flags & self.flags_clear != 0 {
            return false;
        }
        if !self.needs_stat() {
            return true;
        }
        let Some(st) = &entry.stat else { return false };
        if self.has_size() {
            let Some(size) = st.size.filter(|_| entry.flags & (DIR | LINK | SPECIAL) == 0) else { return false };
            if self.size_min.is_some_and(|min| size < min) || self.size_max.is_some_and(|max| size > max) {
                return false;
            }
        }
        if self.mtime_min_ns.is_some() || self.mtime_max_ns.is_some() {
            let Some(time) = st.mtime_ns else { return false };
            if self.mtime_min_ns.is_some_and(|min| time < min) || self.mtime_max_ns.is_some_and(|max| time > max) {
                return false;
            }
        }
        if st.attrs & self.attrs_set != self.attrs_set || st.attrs & self.attrs_clear != 0 {
            return false;
        }
        if self.mode_set | self.mode_clear != 0 {
            let Some(mode) = st.mode else { return false };
            if mode & self.mode_set != self.mode_set || mode & self.mode_clear != 0 {
                return false;
            }
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::provider::{Stat, EXEC, HIDDEN};
    use crate::text::Text;

    fn entry(flags: u32, stat: Option<Stat>) -> Entry {
        Entry { name: Text::from("e"), flags, stat }
    }

    fn file(size: u64, mtime_ns: i128) -> Entry {
        entry(0, Some(Stat { size: Some(size), mtime_ns: Some(mtime_ns), mode: Some(0o100_644), ..Stat::default() }))
    }

    #[test]
    fn bounds_include_their_ends() {
        let f = Filter { size_min: Some(10), size_max: Some(20), ..Filter::default() };
        let taken: Vec<u64> = [9, 10, 15, 20, 21].into_iter().filter(|&n| f.takes(&file(n, 0))).collect();
        assert_eq!(taken, [10, 15, 20]);
        let f = Filter { mtime_min_ns: Some(-5), mtime_max_ns: Some(5), ..Filter::default() };
        let taken: Vec<i128> = [-6, -5, 0, 5, 6].into_iter().filter(|&t| f.takes(&file(1, t))).collect();
        assert_eq!(taken, [-5, 0, 5]);
    }

    #[test]
    fn a_size_is_that_of_a_file() {
        let sized = Some(Stat { size: Some(4096), mtime_ns: Some(1), ..Stat::default() });
        for bound in [Filter { size_min: Some(0), ..Filter::default() }, Filter { size_max: Some(1 << 40), ..Filter::default() }] {
            assert!(bound.takes(&entry(0, sized.clone())));
            for flags in [DIR, LINK, SPECIAL, DIR | LINK] {
                assert!(!bound.takes(&entry(flags, sized.clone())), "{flags}");
            }
        }
        // a time is a time of any entry
        let time = Filter { mtime_min_ns: Some(1), ..Filter::default() };
        assert!(time.takes(&entry(DIR, sized)));
    }

    #[test]
    fn what_is_not_known_holds_no_bound() {
        let none = entry(HIDDEN, None);
        assert!(Filter::default().takes(&none));
        assert!(Filter { flags_set: HIDDEN, flags_clear: EXEC, ..Filter::default() }.takes(&none));
        let empty = entry(0, Some(Stat::default()));
        for f in [
            Filter { size_min: Some(0), ..Filter::default() },
            Filter { size_max: Some(9), ..Filter::default() },
            Filter { mtime_min_ns: Some(0), ..Filter::default() },
            Filter { mtime_max_ns: Some(0), ..Filter::default() },
            Filter { mode_set: 0o100, ..Filter::default() },
            Filter { mode_clear: 0o100, ..Filter::default() },
            Filter { attrs_set: 1, ..Filter::default() },
        ] {
            assert!(f.needs_stat() && !f.takes(&none) && !f.takes(&empty), "{f:?}");
        }
        // no attribute bits is "none of them is set"
        let clear = Filter { attrs_clear: 1, ..Filter::default() };
        assert!(!clear.takes(&none) && clear.takes(&empty));
    }

    #[test]
    fn bits_that_are_set_and_bits_that_are_clear() {
        let of = |attrs: u32, mode: u32, flags: u32| entry(flags, Some(Stat { attrs, mode: Some(mode), ..Stat::default() }));
        let f = Filter { attrs_set: 0b11, attrs_clear: 0b100, ..Filter::default() };
        assert!(f.takes(&of(0b1011, 0, 0)));
        assert!(!f.takes(&of(0b0001, 0, 0)) && !f.takes(&of(0b0111, 0, 0)));
        let f = Filter { mode_set: 0o500, mode_clear: 0o002, ..Filter::default() };
        assert!(f.takes(&of(0, 0o755, 0)));
        assert!(!f.takes(&of(0, 0o455, 0)) && !f.takes(&of(0, 0o757, 0)));
        let f = Filter { flags_set: EXEC, flags_clear: HIDDEN, ..Filter::default() };
        assert!(!f.needs_stat() && f.takes(&of(0, 0, EXEC | LINK)));
        assert!(!f.takes(&of(0, 0, LINK)) && !f.takes(&of(0, 0, EXEC | HIDDEN)));
    }
}

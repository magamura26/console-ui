//! The inode flags of Linux (`chattr`, `FS_IOC_GETFLAGS`): their names, which
//! of them a file system knows, and which of them this user may change.
//!
//! The system says which flags an entry has. It does not say which ones a
//! file system knows: that is a table here (`system`), checked against the
//! masks in the sources of Linux 6.12 (named at each line of it); another
//! version can know more or fewer. What a table does not have
//! and an entry has is known all the same. For a file system without a table
//! the answer is the five that nearly every one takes, and `Facts::sure` is
//! false: then the attempt tells. The table of ext4 also stands for ext2 and
//! ext3, which have the same number and take fewer.
//!
//! A flag is "changeable" when a user can change it at all; the others are
//! set by the file system. `mine` are those this process may change on this
//! entry: it must own the entry or have the right `CAP_FOWNER`; for `i` and
//! `a` it needs `CAP_LINUX_IMMUTABLE` and for `j` `CAP_SYS_RESOURCE`. These
//! rights are read from `/proc/self/status` (`CapEff`), and the last two
//! count only outside a user namespace (`/proc/self/uid_map`), because the
//! kernel asks for them there. The number of the user is not looked at.
//! Without `/proc` no right is assumed. A security module can still refuse.
//!
//! The job `attrs` asks the file system for a flag only where it is
//! changeable (`Facts::plan`): some calls take a flag that is the file
//! system's own matter, and do something else with the file then (without `e`
//! ext4 rewrites the map of its blocks). Where there is no table, the flags
//! that no file system leaves to the user (`OWN`) are not asked for either.
//! `F` is changeable on a folder that is empty, and only where the file
//! system was made with it: nothing says that beforehand, and the attempt
//! gives `not-empty` or `unsupported`.
//!
//! What an entry with `i` refuses: every change of it, also of its other
//! flags. One with `a` refuses new owners, modes and times. The job `attrs`
//! names the flag then (`provider::reason::IMMUTABLE`, `APPEND_ONLY`).

/// `(bit, letter of chattr, name)`; a flag chattr has no letter for has "".
pub const FLAGS: [(u32, &str, &str); 28] = [
    (0x0000_0001, "s", "secure-deletion"),
    (0x0000_0002, "u", "undelete"),
    (0x0000_0004, "c", "compress"),
    (0x0000_0008, "S", "sync"),
    (IMMUTABLE, "i", "immutable"),
    (APPEND, "a", "append-only"),
    (0x0000_0040, "d", "no-dump"),
    (0x0000_0080, "A", "no-atime"),
    (0x0000_0100, "Z", "compressed-dirty"),
    (0x0000_0200, "B", "compressed-clusters"),
    (0x0000_0400, "X", "no-compress"),
    (0x0000_0800, "E", "encrypted"),
    (0x0000_1000, "I", "indexed"),
    (0x0000_2000, "", "afs"),
    (JOURNAL, "j", "journal-data"),
    (0x0000_8000, "t", "no-tail"),
    (0x0001_0000, "D", "dir-sync"),
    (0x0002_0000, "T", "top-dir"),
    (0x0004_0000, "h", "huge-file"),
    (0x0008_0000, "e", "extents"),
    (0x0010_0000, "V", "verity"),
    (0x0020_0000, "", "ea-inode"),
    (0x0040_0000, "", "eof-blocks"),
    (0x0080_0000, "C", "no-cow"),
    (0x0200_0000, "x", "dax"),
    (0x1000_0000, "N", "inline-data"),
    (0x2000_0000, "P", "project"),
    (0x4000_0000, "F", "casefold"),
];

use crate::error::Error;
use crate::provider::reason;

pub const IMMUTABLE: u32 = 0x10;
pub const APPEND: u32 = 0x20;
const JOURNAL: u32 = 0x4000;
/// Flags of a folder alone: `D`, `T`, `P`, `F` (`EXT4_REG_FLMASK`,
/// `F2FS_REG_FLMASK`, `xfs_flags2diflags`).
pub const FOLDER_ONLY: u32 = 0x6003_0000;
/// `i` and `a`: an entry that has one takes no other change.
pub const LOCKS: u32 = IMMUTABLE | APPEND;
/// Flags that every file system sets by itself and no user: `E`, `I`, `h`,
/// `e`, `N`, `Z`, `B`, `V`, `afs`, `ea-inode`, `eof-blocks`.
const OWN: u32 = 0x107C_3B00 & !0x3_0000;

/// The flags of one entry.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Facts {
    /// Those that are set.
    pub flags: u32,
    /// Those the file system knows.
    pub known: u32,
    /// Those of them that a user can change at all, on an entry of this kind.
    pub changeable: u32,
    /// Those of them that this process may change on this entry.
    pub mine: u32,
    /// `known` and `changeable` come from a table for this file system.
    pub sure: bool,
}

/// What of a change of flags is asked of the file system (`Facts::plan`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Plan {
    pub set: u32,
    pub clear: u32,
    /// Flags of the change that nobody can change on this file system.
    pub not_here: u32,
    /// Flags that were to be set and that only a folder can have; the entry
    /// is none.
    pub folders: u32,
}

/// What this process may do beyond its own entries.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Rights {
    pub others: bool,
    pub immutable: bool,
    pub resource: bool,
}

/// `(known, changeable, sure)` for the number `statfs` gives a file system.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
fn system(number: u64) -> (u32, u32, bool) {
    match number {
        // ext4 (and ext2, ext3): EXT4_FL_USER_VISIBLE, EXT4_FL_USER_MODIFIABLE
        // in fs/ext4/ext4.h, the second without `e` and `eof-blocks`, which
        // the call takes and which are the file system's own matter
        0xEF53 => (0x725B_DFFF, 0x6203_C0FF, true),
        // btrfs: btrfs_inode_flags_to_fsflags, check_fsflags in
        // fs/btrfs/ioctl.c (it shows `V` and does not set it)
        0x9123_683E => (0x0091_04FC, 0x0081_04FC, true),
        // xfs: xfs_fileattr_set in fs/xfs/xfs_ioctl.c, FS_COMMON_FL in
        // include/linux/fileattr.h
        0x5846_5342 => (0x2200_00F8, 0x2200_00F8, true),
        // f2fs: F2FS_GETTABLE_FS_FL, F2FS_SETTABLE_FS_FL in fs/f2fs/file.c
        0xF2F5_2010 => (0x7091_1CFC, 0x6001_04FC, true),
        // tmpfs: SHMEM_FL_USER_VISIBLE, SHMEM_FL_USER_MODIFIABLE in
        // include/linux/shmem_fs.h (`F` where the kernel has names without
        // case there)
        0x0102_1994 => (0x4000_00F0, 0x4000_00F0, true),
        _ => (0x0000_00F8, 0x0000_00F8, false),
    }
}

impl Facts {
    /// The facts of an entry with the flags `flags` on the file system with
    /// the number `number`. `own`: the entry belongs to this user.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    pub fn of(flags: u32, number: u64, folder: bool, own: bool, rights: Rights) -> Facts {
        let (known, mut changeable, sure) = system(number);
        if !folder {
            changeable &= !FOLDER_ONLY;
        }
        let mut mine = if own || rights.others { changeable } else { 0 };
        if !rights.immutable {
            mine &= !(IMMUTABLE | APPEND);
            if flags & IMMUTABLE != 0 {
                mine = 0;
            }
        }
        if !rights.resource {
            mine &= !JOURNAL;
        }
        Facts { flags, known: known | flags, changeable, mine, sure }
    }

    /// The change `set`, `clear` for this entry; `folder`: it is one. One
    /// that is in both is set.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    pub fn plan(&self, set: u32, clear: u32, folder: bool) -> Plan {
        let clear = clear & !set;
        let can = if self.sure { self.changeable | (self.known & !OWN & FOLDER_ONLY) } else { !OWN };
        let folders = if folder { 0 } else { FOLDER_ONLY };
        Plan {
            set: set & can & !folders,
            clear: clear & can & !folders,
            not_here: (set | clear) & !can,
            folders: set & can & folders,
        }
    }
}

/// What the flags `was` of an entry become with `set` and `clear`.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn wanted(was: u32, set: u32, clear: u32, folder: bool) -> u32 {
    let set = if folder { set } else { set & !FOLDER_ONLY };
    (was & !clear) | set
}

/// The same without an `i` or an `a` that the entry does not have yet: these
/// come when everything else is done.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn first(was: u32, set: u32, clear: u32, folder: bool) -> u32 {
    wanted(was, set, clear, folder) & !((IMMUTABLE | APPEND) & !was)
}

/// The error of a change the system did not permit, with the flag that is the
/// reason where one is. `locked`: which of `i` and `a` the entry has.
/// `asked`: the flags that were to be changed, 0 for another change.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn refused(error: Error, locked: u32, asked: u32) -> Error {
    if asked & LOCKS != 0 {
        error.with_detail("only a user with the right for it changes the flags i and a").with_reason(reason::NO_RIGHT)
    } else if locked & IMMUTABLE != 0 {
        error.with_detail("the flag i (immutable) is set and refuses every change").with_reason(reason::IMMUTABLE)
    } else if locked & APPEND != 0 {
        error.with_detail("the flag a (append only) is set and refuses the change").with_reason(reason::APPEND_ONLY)
    } else if asked & JOURNAL != 0 {
        error.with_detail("only a user with the right for it changes the flag j").with_reason(reason::NO_RIGHT)
    } else {
        error
    }
}

impl Rights {
    /// From the texts of `/proc/self/status` and `/proc/self/uid_map`.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    fn read(status: &str, uid_map: &str) -> Rights {
        let caps = status.lines().find_map(|l| l.strip_prefix("CapEff:")).and_then(|c| u64::from_str_radix(c.trim(), 16).ok()).unwrap_or(0);
        // (the first user namespace maps every number to itself)
        let first = uid_map.split_whitespace().eq(["0", "0", "4294967295"]);
        let has = |n: u32| caps >> n & 1 == 1;
        Rights { others: has(3), immutable: first && has(9), resource: first && has(24) }
    }

    /// The rights of this process now.
    #[cfg(target_os = "linux")]
    pub fn now() -> Rights {
        let read = |path| std::fs::read_to_string(path).unwrap_or_default();
        Rights::read(&read("/proc/self/status"), &read("/proc/self/uid_map"))
    }
}

/// The letters of `flags`, and the names of those that have none; bits that
/// are no flag at all as a number.
pub fn letters(flags: u32) -> String {
    let mut out = String::new();
    for (bit, letter, name) in FLAGS {
        if flags & bit != 0 {
            if letter.is_empty() {
                out.push_str(&format!("({name})"));
            } else {
                out.push_str(letter);
            }
        }
    }
    let rest = FLAGS.iter().fold(flags, |rest, f| rest & !f.0);
    if rest != 0 {
        out.push_str(&format!("(0x{rest:x})"));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_table_of_the_flags() {
        let mut all = 0u32;
        for (bit, letter, name) in FLAGS {
            assert!(bit.is_power_of_two() && all & bit == 0, "{name}");
            assert!(letter.len() <= 1 && FLAGS.iter().filter(|f| !letter.is_empty() && f.1 == letter).count() <= 1, "{name}");
            all |= bit;
        }
        for number in [0xEF53, 0x9123_683E, 0x5846_5342, 0xF2F5_2010, 0x0102_1994, 1] {
            let (known, changeable, _) = system(number);
            assert_eq!((known & !all, changeable & !known), (0, 0), "{number:x}");
            // what only a file system sets: E I h e N Z B V, afs, ea-inode
            assert_eq!(changeable & 0x103C_3B00 & !0x3_0000, 0, "{number:x}");
        }
        // the tables, by the letters
        let has = |number, letters: &str| {
            let (known, changeable, _) = system(number);
            letters.split(' ').zip([known, changeable]).all(|(want, has)| FLAGS.iter().all(|f| f.1.is_empty() || want.contains(f.1) == (has & f.0 != 0)))
        };
        assert!(has(0xEF53, "sucSiadAZBXEIjtDTeVxNPFsucSiadAjtDTxPF"));
        assert!(has(0x9123_683E, "cSiadAXDCV cSiadAXDC"));
        assert!(has(0x5846_5342, "SiadAxP SiadAxP"));
        assert!(has(0xF2F5_2010, "cSiadAXIDPENCVF cSiadAXDPF"));
        assert!(has(0x0102_1994, "iadAF iadAF"));
        assert_eq!(FLAGS.iter().filter(|f| f.0 & FOLDER_ONLY != 0).map(|f| f.1).collect::<String>(), "DTPF");
        assert_eq!(letters(0x10 | 0x8_0000 | 0x2000), "i(afs)e");
        assert_eq!(letters(0), "");
        assert_eq!((letters(0x8000_0000), letters(0x8000_0010)), ("(0x80000000)".into(), "i(0x80000000)".into()));
    }

    #[test]
    fn who_may_change_what() {
        let none = Rights::default();
        let all = Rights { others: true, immutable: true, resource: true };
        let of = |flags, folder, own, rights| Facts::of(flags, 0xEF53, folder, own, rights);
        let f = of(0x8_0000, false, true, none);
        assert_eq!((f.flags, f.sure), (0x8_0000, true));
        assert_eq!(f.changeable & (0x8_0000 | FOLDER_ONLY), 0);
        assert_eq!(f.changeable & !f.mine, IMMUTABLE | APPEND | JOURNAL);
        assert_eq!(of(0, true, true, none).changeable & FOLDER_ONLY, FOLDER_ONLY);
        assert_eq!(of(0, false, false, none).mine, 0);
        assert_eq!(of(0, false, false, Rights { others: true, ..none }).mine, f.mine);
        let f = of(IMMUTABLE, false, false, all);
        assert_eq!(f.mine, f.changeable);
        assert_eq!(of(IMMUTABLE, false, true, none).mine, 0);
        assert_ne!(of(APPEND, false, true, none).mine, 0);
        // a flag that no table has is known where it is
        let f = Facts::of(0x4000_0000, 1, true, true, none);
        assert_eq!((f.known, f.changeable, f.sure), (0x4000_00F8, 0xF8, false));
    }

    #[test]
    fn what_becomes_of_the_flags() {
        // (`d` is 0x40, `D` 0x1_0000)
        assert_eq!(wanted(0x40, 0x80, 0, false), 0xC0);
        assert_eq!(wanted(0xC0, 0, 0x40, false), 0x80);
        assert_eq!(wanted(0, 0x40, 0x40, false), 0x40);
        assert_eq!((wanted(0, 0x1_0040, 0, false), wanted(0, 0x1_0040, 0, true)), (0x40, 0x1_0040));
        // one that comes waits, one that stays or goes does not
        assert_eq!(first(0, IMMUTABLE | APPEND | 0x40, 0, false), 0x40);
        assert_eq!(first(IMMUTABLE, APPEND, 0, false), IMMUTABLE);
        assert_eq!(first(IMMUTABLE | APPEND, 0x40, IMMUTABLE, false), APPEND | 0x40);
    }

    #[test]
    fn the_flag_that_refuses_is_named() {
        let of = |locked, asked| refused(Error::new(crate::error::Code::Permission), locked, asked).reason;
        assert_eq!((of(LOCKS, 0), of(APPEND, 0), of(0, 0), of(0, 0x40)), (Some("immutable"), Some("append-only"), None, None));
        assert_eq!((of(0, APPEND), of(IMMUTABLE, IMMUTABLE)), (Some("no-right"), Some("no-right")));
        assert_eq!((of(0, JOURNAL), of(IMMUTABLE, JOURNAL)), (Some("no-right"), Some("immutable")));
    }

    #[test]
    fn what_is_asked_of_a_file_system() {
        let of = |number, folder: bool, set, clear| {
            let plan = Facts::of(0, number, folder, true, Rights::default()).plan(set, clear, folder);
            (plan.set, plan.clear, plan.not_here, plan.folders)
        };
        const EXTENTS: u32 = 0x8_0000;
        const DIRSYNC: u32 = 0x1_0000;
        assert_eq!(of(0xEF53, false, 0x40, 0x80), (0x40, 0x80, 0, 0));
        assert_eq!(of(0xEF53, false, 0x40, 0x40), (0x40, 0, 0, 0));
        // what is the file system's own, to set and to clear
        assert_eq!(of(0xEF53, false, 0x40, EXTENTS), (0x40, 0, EXTENTS, 0));
        assert_eq!(of(0xEF53, true, 0x40_0000 | EXTENTS, 0), (0, 0, 0x40_0000 | EXTENTS, 0));
        // `C` is one of btrfs, `j` none
        assert_eq!(of(0x9123_683E, true, 0x80_0000, JOURNAL), (0x80_0000, 0, JOURNAL, 0));
        assert_eq!(of(0xEF53, true, 0x80_0000, 0), (0, 0, 0x80_0000, 0));
        // flags of a folder: for a file said when they come, not when they go
        assert_eq!(of(0xEF53, true, DIRSYNC, 0), (DIRSYNC, 0, 0, 0));
        assert_eq!(of(0xEF53, false, DIRSYNC | 0x40, 0), (0x40, 0, 0, DIRSYNC));
        assert_eq!(of(0xEF53, false, 0, DIRSYNC), (0, 0, 0, 0));
        // and where no folder can have one either, that is said
        assert_eq!(of(0x5846_5342, false, DIRSYNC, 0), (0, 0, DIRSYNC, 0));
        // no table: all but what is nobody's
        assert_eq!(of(1, true, DIRSYNC | 0x80_0000 | EXTENTS, 0x10_0000), (DIRSYNC | 0x80_0000, 0, 0x18_0000, 0));
        // `OWN` is what no table lets a user change
        for number in [0xEF53, 0x9123_683E, 0x5846_5342, 0xF2F5_2010, 0x0102_1994, 1] {
            assert_eq!(system(number).1 & OWN, 0, "{number:x}");
        }
        assert_eq!(letters(OWN), "ZBEI(afs)heV(ea-inode)(eof-blocks)N");
    }

    #[test]
    fn the_rights_of_a_process() {
        let status = |caps: &str| format!("Name:\tx\nCapPrm:\t0000000000000000\nCapEff:\t{caps}\nCapBnd:\tffffffffffffffff\n");
        let whole = "         0          0 4294967295\n";
        assert_eq!(Rights::read(&status("0000000000000000"), whole), Rights::default());
        assert_eq!(Rights::read(&status("000001ffffffffff"), whole), Rights { others: true, immutable: true, resource: true });
        assert_eq!(Rights::read(&status("0000000000000200"), whole), Rights { immutable: true, ..Rights::default() });
        // a container that has all rights in its own namespace
        assert_eq!(Rights::read(&status("000001ffffffffff"), "0 1000 1\n"), Rights { others: true, ..Rights::default() });
        assert_eq!(Rights::read(&status("000001ffffffffff"), ""), Rights { others: true, ..Rights::default() });
        assert_eq!(Rights::read("", whole), Rights::default());
        assert_eq!(Rights::read(&status("zz"), whole), Rights::default());
    }
}

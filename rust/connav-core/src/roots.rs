//! Drives and mount points: where a panel can start.
//!
//! `roots()` never waits for a medium. What costs nothing is asked on the
//! spot: on Windows the drive letters (`GetLogicalDrives`) and what each
//! stands for (`sys::windows::drive_map`, the system's table of device
//! names), on Linux the table of mounts (`/proc/self/mountinfo`). What
//! needs the medium (the label, the file system, the size and the free
//! room) comes from a cache that engine threads fill: `roots(refresh =
//! true)` starts them, and the event `("roots", 0)` says that a fact
//! changed and `roots(false)` is worth a call. A drive without a disk keeps
//! its thread waiting, and nothing else; while it waits no second question
//! goes to that drive.
//!
//! Another machine is asked nothing unless the user went there. A network
//! drive (a letter a network provider serves) and a network mount (NFS,
//! SMB, 9p, a FUSE file system) are listed with their place and their kind,
//! which the tables above give without a word to the server, and with no
//! label, size or free room: `refresh` asks the drives of this machine
//! only. The roots named in `also` are asked as well, whatever they are;
//! that is for a network drive the user entered. What was learned stays in
//! the cache.
//!
//! The kind of a drive letter. `GetDriveTypeW` would answer it, and its
//! page (Microsoft Learn, "GetDriveTypeW function (fileapi.h)") does not
//! say whether the call asks the drive: it names the root directory as its
//! input and DRIVE_REMOTE as "a remote (network) drive", and no more. The
//! page of `GetVolumePathNameW` says of a share that a path "for which
//! GetDriveType returns DRIVE_REMOTE" is "validated as a remote drive that
//! exists". So the call is not relied on for a letter that may be a
//! server's: the mapping of the letter is read first (`QueryDosDeviceW`,
//! which reads the object namespace of this machine), and only a letter
//! that is mapped to a device of this machine is given to `GetDriveTypeW`.
//!
//! A Windows drive inside WSL is a mount (9p, or drvfs in the first version
//! of WSL) of what stands in the options of the mount: `aname=drvfs;path=`
//! and a drive letter, a folder or a share. The source of the mount is any
//! text (`drvfs` for one) and is not relied on. What is no plain drive
//! letter counts as another machine's. A letter can be one a network
//! provider serves, and nothing inside the subsystem says so: the table of
//! mounts has the same line for both, and the mount itself, asked, would
//! ask the server. One letter is known: that of the drive Windows runs
//! from, whose `Windows\\System32` the subsystem adds to the search path of
//! this process (`PATH`); it is a drive of this machine. Every other letter
//! has the kind "network", like a drive nothing is known of: it is listed,
//! asked nothing before the user goes there, and a link does not lead into
//! it unasked.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use crate::engine::Shared;
use crate::events::{lock, Event};
use crate::location::Location;
use crate::mounts::Mounts;
#[cfg(any(unix, test))]
use crate::mounts::{Apart, Line};
#[cfg(any(unix, test))]
use crate::provider::reason;
use crate::text::Text;

/// One place to start from.
#[derive(Clone, Debug, PartialEq)]
pub struct Root {
    /// `C:\`, `/`, `/mnt/data`.
    pub location: Location,
    /// The volume label on Windows; the mounted device or export elsewhere.
    /// Empty until it is known, and when there is none.
    pub label: Text,
    /// "fixed", "removable", "network", "cdrom", "ram" or "unknown".
    pub kind: &'static str,
    /// The file system's name ("NTFS", "ext4"); empty until it is known.
    pub fstype: Text,
    /// Bytes; None until known.
    pub total: Option<u64>,
    /// Bytes this user may still write; None until known.
    pub free: Option<u64>,
}

#[derive(Clone, Debug, Default, PartialEq)]
struct Facts {
    label: Text,
    fstype: Text,
    total: Option<u64>,
    free: Option<u64>,
}

/// What the engine threads found out, by the root's path.
pub(crate) struct RootCache {
    inner: Mutex<CacheInner>,
}

#[derive(Default)]
struct CacheInner {
    facts: HashMap<Text, Facts>,
    /// Roots a thread is asking right now.
    asking: HashSet<Text>,
}

impl RootCache {
    pub(crate) fn new() -> RootCache {
        RootCache { inner: Mutex::new(CacheInner::default()) }
    }
}

/// A root as the table of the system has it, before any look at the medium.
struct Found {
    path: Text,
    kind: &'static str,
    label: Text,
    fstype: Text,
    /// Asked on a thread of its own: it may not answer for a long time.
    slow: bool,
    /// On another machine: asked only when the caller names it.
    away: bool,
}

/// See the module text.
pub(crate) fn roots(shared: &Arc<Shared>, refresh: bool, also: &[Location]) -> Vec<Root> {
    let found = table();
    let wanted = wanted(&found, refresh, also);
    if !wanted.is_empty() {
        ask(shared, &wanted);
    }
    let inner = lock(&shared.roots.inner);
    found
        .into_iter()
        .filter_map(|f| {
            let location = Location::local(&f.path).ok()?;
            let facts = inner.facts.get(&f.path).cloned().unwrap_or_default();
            Some(Root {
                location,
                label: if facts.label.is_empty() { f.label } else { facts.label },
                kind: f.kind,
                fstype: if facts.fstype.is_empty() { f.fstype } else { facts.fstype },
                total: facts.total,
                free: facts.free,
            })
        })
        .collect()
}

/// What a search over all roots goes through (`find.rs`).
pub(crate) struct Searched {
    /// The drives of this machine; a network drive is not among them.
    pub places: Vec<Location>,
    /// Mount points that are not entered below one of them: each drive is a
    /// place of its own, and the others are none.
    pub mounts: Mounts,
}

pub(crate) fn searched() -> Searched {
    let places: Vec<Location> = table().into_iter().filter(|f| !f.away).filter_map(|f| Location::local(&f.path).ok()).collect();
    let mounts = Mounts::read().with(places.iter().map(|loc| loc.path.clone()).collect());
    Searched { places, mounts }
}

/// The table of mounts of this process (`/proc/self/mountinfo`, proc(5)); None
/// where there is none. Everything here and in `mounts.rs` that asks what is
/// mounted reads it by this call. With it the open file, which tells whether
/// the table changed since.
#[cfg(unix)]
fn mount_table() -> Option<(Vec<u8>, std::fs::File)> {
    use std::io::Read;
    let mut file = std::fs::File::open("/proc/self/mountinfo").ok()?;
    let mut table = Vec::new();
    file.read_to_end(&mut table).ok()?;
    #[cfg(test)]
    let table = lines::with(table);
    Some((table, file))
}

/// No test of the crate mounts anything: it adds a line to the table instead,
/// which is read as every other line is. The line is one of a mount that was
/// made last: it lies on what its path leads into by the lines before it, and
/// has the device its folder has. (Real mounts are made by
/// `apps/connav/tests/test_mounts.py`.)
#[cfg(all(test, unix))]
pub(crate) mod lines {
    use std::cell::RefCell;
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::fs::MetadataExt;
    use std::path::Path;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::Mutex;

    use crate::events::lock;
    use crate::mounts::Mounts;
    use crate::text::Text;

    /// The path, and the line from its third field on.
    type More = (u64, Text, Vec<u8>);

    static MORE: Mutex<Vec<More>> = Mutex::new(Vec::new());
    static CHANGES: AtomicU64 = AtomicU64::new(0);
    /// The number of the first mount that is added.
    const FIRST: u64 = 900_000_000;

    thread_local! {
        static ONLY: RefCell<Option<Vec<u8>>> = const { RefCell::new(None) };
    }

    /// Another number after each change of the added lines.
    pub(crate) fn count() -> u64 {
        CHANGES.load(Ordering::SeqCst)
    }

    /// Takes its line out when it is dropped.
    pub(crate) struct Line(u64);

    impl Line {
        /// The number of the mount.
        pub(crate) fn id(&self) -> u64 {
            self.0
        }
    }

    /// A line for a mount of the kind `fs` at the folder or file `path`.
    pub(crate) fn mounted(path: &Path, fs: &str) -> Line {
        let real = std::fs::canonicalize(path).expect("the mount point is there");
        let dev = std::fs::symlink_metadata(&real).expect("it has a device").dev();
        let mut line = format!("{}:{} / ", libc::major(dev as _), libc::minor(dev as _)).into_bytes();
        for &c in real.as_os_str().as_bytes() {
            match c {
                b' ' | b'\t' | b'\n' | b'\\' => line.extend(format!("\\{c:03o}").bytes()),
                _ => line.push(c),
            }
        }
        // (what is no other machine's and is on a device is a drive)
        let source = if fs == "ext4" { "/dev/connav-none" } else { "none" };
        line.extend(format!(" rw - {fs} {source} rw\n").bytes());
        static NEXT: AtomicU64 = AtomicU64::new(FIRST);
        let id = NEXT.fetch_add(1, Ordering::SeqCst);
        lock(&MORE).push((id, Text::from_os(real.as_os_str()), line));
        CHANGES.fetch_add(1, Ordering::SeqCst);
        Line(id)
    }

    impl Drop for Line {
        fn drop(&mut self) {
            lock(&MORE).retain(|line| line.0 != self.0);
            CHANGES.fetch_add(1, Ordering::SeqCst);
        }
    }

    /// For the calling thread the table is `table` until the result goes.
    pub(crate) fn only(table: &str) -> Only {
        ONLY.with(|only| *only.borrow_mut() = Some(table.as_bytes().to_vec()));
        CHANGES.fetch_add(1, Ordering::SeqCst);
        Only
    }

    pub(crate) struct Only;

    impl Drop for Only {
        fn drop(&mut self) {
            ONLY.with(|only| *only.borrow_mut() = None);
            CHANGES.fetch_add(1, Ordering::SeqCst);
        }
    }

    pub(super) fn with(mut table: Vec<u8>) -> Vec<u8> {
        if let Some(only) = ONLY.with(|only| only.borrow().clone()) {
            return only;
        }
        for (id, point, rest) in lock(&MORE).iter() {
            let parent = Mounts::of(super::lines_of(&table, &[])).under(point).unwrap_or(1);
            table.extend(format!("{id} {parent} ").bytes());
            table.extend(rest);
        }
        table
    }
}

/// File systems that hold no files but what the kernel says.
#[cfg(any(unix, test))]
const KERNEL: &[&str] = &[
    "proc", "sysfs", "cgroup", "cgroup2", "devpts", "devtmpfs", "debugfs", "tracefs", "securityfs", "pstore", "bpf", "configfs", "fusectl", "mqueue",
    "binfmt_misc", "efivarfs", "nsfs", "selinuxfs", "rpc_pipefs", "autofs",
];

/// The lines of the table for `mounts.rs`. `path`: see `windows_drive`.
#[cfg(any(unix, test))]
fn lines_of(bytes: &[u8], path: &[u8]) -> Vec<Line> {
    mount_lines(bytes)
        .into_iter()
        .map(|m| {
            let kernel = KERNEL.contains(&m.fs.as_str()).then_some(Apart::Kernel);
            let what = why_away(&m, path).map(Apart::Away).or(kernel);
            Line { id: m.id, parent: m.parent, dev: m.dev, point: Text::from_bytes(&m.point), what }
        })
        .collect()
}

/// `lines_of` this process, and the open table; None where it cannot be read.
#[cfg(unix)]
pub(crate) fn read_mounts() -> Option<(Vec<Line>, std::fs::File)> {
    mount_table().map(|(bytes, file)| (lines_of(&bytes, &search_path()), file))
}

/// The roots whose media are asked now: with `refresh` those of this
/// machine, and with or without it the ones named in `also`. A root on
/// another machine that nobody named is never among them.
fn wanted<'a>(found: &'a [Found], refresh: bool, also: &[Location]) -> Vec<&'a Found> {
    let named = |f: &Found| also.iter().any(|loc| loc.is_local() && loc.path == f.path);
    found.iter().filter(|f| named(f) || (refresh && !f.away)).collect()
}

/// Starts the threads that look at the media: one for all quick roots, one
/// for each slow one. A root that is still being asked is left alone.
fn ask(shared: &Arc<Shared>, found: &[&Found]) {
    let (mut quick, mut slow) = (Vec::new(), Vec::new());
    {
        let mut inner = lock(&shared.roots.inner);
        for f in found {
            if inner.asking.insert(f.path.clone()) {
                if f.slow {
                    slow.push(f.path.clone());
                } else {
                    quick.push(f.path.clone());
                }
            }
        }
    }
    let mut batches: Vec<Vec<Text>> = slow.into_iter().map(|p| vec![p]).collect();
    if !quick.is_empty() {
        batches.push(quick);
    }
    for batch in batches {
        let me = shared.clone();
        let paths = batch.clone();
        let started = shared.spawn("roots", move || {
            for path in &paths {
                let facts = std::panic::catch_unwind(|| look(path)).unwrap_or_default();
                let changed = {
                    let mut inner = lock(&me.roots.inner);
                    inner.asking.remove(path);
                    let changed = inner.facts.get(path) != Some(&facts);
                    if changed {
                        inner.facts.insert(path.clone(), facts);
                    }
                    changed
                };
                // one by one: a drive that is slow to answer does not hold
                // back the news of the others
                if changed {
                    me.events.push(Event::new("roots", 0));
                }
            }
        });
        if started.is_err() {
            let mut inner = lock(&shared.roots.inner);
            for path in &batch {
                inner.asking.remove(path);
            }
        }
    }
}

/// Asks the medium. Runs on an engine thread; may take as long as the
/// drive takes to answer.
fn look(path: &Text) -> Facts {
    let mut facts = Facts::default();
    #[cfg(windows)]
    {
        use crate::sys::windows as win;
        let root = path.to_string_lossy();
        if let Ok((label, fstype)) = win::volume_info(&root) {
            facts.label = label;
            facts.fstype = fstype;
        }
        if let Ok((total, free)) = win::disk_space(std::path::Path::new(&root)) {
            facts.total = Some(total);
            facts.free = Some(free);
        }
    }
    #[cfg(unix)]
    {
        if let Ok(native) = path.to_os() {
            if let Ok((total, free)) = crate::sys::unix::disk_space(std::path::Path::new(&native)) {
                facts.total = Some(total);
                facts.free = Some(free);
            }
        }
    }
    facts
}

#[cfg(windows)]
fn table() -> Vec<Found> {
    use crate::sys::windows as win;
    table_of(win::logical_drives(), &win::drive_map, &|root| win::drive_type(root))
}

/// `table` from its three sources: the bits of the drive letters, what a
/// letter is mapped to, and the kind of a drive by its root.
#[cfg(windows)]
fn table_of(bits: u32, map: &dyn Fn(char) -> crate::sys::windows::DriveMap, drive_type: &dyn Fn(&str) -> u32) -> Vec<Found> {
    use crate::sys::windows as win;
    (0..26u8)
        .filter(|i| bits & (1 << i) != 0)
        .map(|i| {
            let letter = (b'A' + i) as char;
            let root = format!("{letter}:\\");
            // a letter that may be a server's is not given to GetDriveTypeW
            // (module text)
            let kind = match map(letter) {
                win::DriveMap::Network(_) => 4,
                win::DriveMap::Local => drive_type(&root),
            };
            let (kind, slow) = match kind {
                2 => ("removable", true),
                3 => ("fixed", false),
                4 => ("network", true),
                5 => ("cdrom", true),
                6 => ("ram", false),
                _ => ("unknown", true),
            };
            Found { path: Text::from(root), kind, label: Text::new(), fstype: Text::new(), slow, away: kind == "network" }
        })
        .collect()
}

#[cfg(unix)]
fn table() -> Vec<Found> {
    let mut found = mount_table().map(|(bytes, _)| parse_mountinfo(&bytes, &search_path())).unwrap_or_default();
    if !found.iter().any(|f| f.path.as_bytes() == b"/") {
        // no table (not Linux), or a table without the root: "/" is always
        // a place to start
        found.insert(0, Found { path: Text::from("/"), kind: "fixed", label: Text::new(), fstype: Text::new(), slow: false, away: false });
    }
    found
}

/// File systems that are another machine: servers, the host of a virtual machine
/// (`virtiofs`, `vboxsf`, `vmhgfs`, `prl_fs`), and disks that several machines write to at once
/// (`gfs2`, `ocfs2`, `gpfs`), which can wait for one of them. A type that is not
/// here is one of this machine: the kernel has no word for it, and a rule by the
/// source would take ordinary places out (tmpfs, overlay, zfs, the root of WSL 1),
/// whose source is any text.
#[cfg(any(unix, test))]
const NETWORK: &[&str] = &[
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "ncpfs", "afs", "coda", "ceph", "glusterfs", "lustre", "beegfs", "orangefs", "pvfs2", "panfs", "gpfs", "gfs2", "ocfs2", "davfs",
    "virtiofs", "vboxsf", "vmhgfs", "prl_fs",
];

/// One line of the mount table.
#[cfg(any(unix, test))]
struct Mount {
    id: u64,
    /// The number of the mount it lies on.
    parent: u64,
    /// As `Stat::dev`.
    dev: u64,
    point: Vec<u8>,
    /// The root in the file system.
    root: Vec<u8>,
    fs: String,
    source: Vec<u8>,
    /// The options of the file system (the "super options").
    options: Vec<u8>,
}

/// Is a mount one WSL makes of something of Windows, and if so, why does it
/// count as another machine's (module text)? `None`: it is no such mount;
/// `Some(None)`: it is a drive of this machine. `path`: the search path of
/// this process.
#[cfg(any(unix, test))]
fn windows_drive(m: &Mount, path: &[u8]) -> Option<Option<&'static str>> {
    let parts = || m.options.split(|&c| c == b',').filter_map(|o| o.strip_prefix(b"aname=")).flat_map(|o| o.split(|&c| c == b';'));
    if m.fs != "drvfs" && !(m.fs == "9p" && parts().next() == Some(b"drvfs")) {
        return None;
    }
    let is_letter = |place: &[u8]| matches!(place, [c, b':'] | [c, b':', b'\\' | b'/'] if c.is_ascii_alphabetic());
    let mut places = parts().filter_map(|o| o.strip_prefix(b"path=")).peekable();
    // the first version of WSL has the place as the source, and no options
    let letter = if places.peek().is_some() { places.all(is_letter) } else { m.fs == "drvfs" && is_letter(&m.source) };
    let system = [&m.point[..], b"/Windows/System32"].concat();
    let known = letter && path.split(|&c| c == b':').any(|dir| dir.strip_suffix(b"/").unwrap_or(dir).eq_ignore_ascii_case(&system));
    Some((!known).then_some(if letter { reason::WINDOWS_DRIVE } else { reason::UNKNOWN }))
}

/// Is a mount of the file system `fs` from `source` a place on another
/// machine that is listed as a drive, and why does it count as one? The file systems of `NETWORK`, a FUSE
/// file system (sshfs, rclone and their kind; not the three that are
/// services of this machine), and 9p, which is how a host or another
/// machine hands its files to this one. Two kinds of 9p are this machine
/// itself: the Windows drive in WSL that is known to be one
/// (`windows_drive`), and what WSL mounts for its own use below
/// `/usr/lib/wsl/` (the drivers of the Windows it runs on).
///
/// A FUSE file system that does not say which one it is (the type is
/// `fuse` alone) is one of this machine when its source is a device
/// (`/dev/` and a name, and not `/dev/fuse`, which is the library's own
/// word for "no source"), and another machine's with every other source. (A
/// type `fuseblk` always has a device.)
#[cfg(any(unix, test))]
fn network(m: &Mount, path: &[u8]) -> Option<&'static str> {
    let fs = m.fs.as_str();
    if let Some(why) = windows_drive(m, path) {
        return why;
    }
    let is_one = NETWORK.contains(&fs)
        || (fs.starts_with("fuse.") && !matches!(fs, "fuse.gvfsd-fuse" | "fuse.portal" | "fuse.lxcfs"))
        || (fs == "fuse" && !(m.source.starts_with(b"/dev/") && m.source != b"/dev/fuse"))
        || (fs == "9p" && !m.point.starts_with(b"/usr/lib/wsl/"));
    is_one.then_some(reason::SERVER)
}

/// The search path of this process, for `windows_drive`.
#[cfg(unix)]
fn search_path() -> Vec<u8> {
    use std::os::unix::ffi::OsStringExt;
    std::env::var_os("PATH").map(OsStringExt::into_vec).unwrap_or_default()
}

/// The lines of the mount table, in its order.
#[cfg(any(unix, test))]
fn mount_lines(bytes: &[u8]) -> Vec<Mount> {
    let mut lines = Vec::new();
    for line in bytes.split(|&c| c == b'\n') {
        // id parent major:minor root mountpoint options [tags] - type source superoptions
        let fields: Vec<&[u8]> = line.split(|&c| c == b' ').collect();
        let Some(dash) = fields.iter().position(|f| *f == b"-") else {
            continue;
        };
        if dash < 6 || fields.len() < dash + 3 {
            continue;
        }
        let number = |field: &[u8]| std::str::from_utf8(field).ok()?.parse::<u64>().ok();
        let mut device = fields[2].split(|&c| c == b':').map(number);
        let (Some(id), Some(parent), Some(Some(major)), Some(Some(minor))) = (number(fields[0]), number(fields[1]), device.next(), device.next()) else {
            continue;
        };
        lines.push(Mount {
            id,
            parent,
            dev: device_number(major, minor),
            point: unescape(fields[4]),
            root: fields[3].to_vec(),
            fs: String::from_utf8_lossy(fields[dash + 1]).into_owned(),
            source: unescape(fields[dash + 2]),
            // (a blank in them may stand as it is)
            options: unescape(&fields[dash + 3..].join(&b' ')),
        });
    }
    lines
}

/// The number `stat` gives for the device `major:minor` (makedev(3)).
#[cfg(any(unix, test))]
fn device_number(major: u64, minor: u64) -> u64 {
    #[cfg(unix)]
    {
        libc::makedev(major as _, minor as _) as u64
    }
    #[cfg(not(unix))]
    {
        major << 32 | minor
    }
}

/// The reason why a link must not lead into the mount `m`, and why nothing
/// goes into it by itself, if there is one (`provider::reason`): a mount that
/// is `network`, the folder where GVFS shows the servers a desktop is
/// connected to (`fuse.gvfsd-fuse`), and a place where the system mounts
/// something when it is entered (autofs; not those inside `/proc` and `/sys`,
/// which are tables of the kernel). Such a place has its line from the moment
/// it is set up, before anything entered it. `path`: see `windows_drive`.
#[cfg(any(unix, test))]
fn why_away(m: &Mount, path: &[u8]) -> Option<&'static str> {
    let kernel = m.point.starts_with(b"/proc/") || m.point.starts_with(b"/sys/");
    let gvfs = (m.fs == "fuse.gvfsd-fuse").then_some(reason::SERVER);
    let on_demand = (m.fs == "autofs" && !kernel).then_some(reason::ON_DEMAND);
    network(m, path).or(gvfs).or(on_demand)
}

/// `\040` and its kind in a field of the mount table.
#[cfg(any(unix, test))]
fn unescape(field: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(field.len());
    let mut i = 0;
    while i < field.len() {
        let c = field[i];
        if c == b'\\' && i + 3 < field.len() && field[i + 1..i + 4].iter().all(|d| (b'0'..=b'7').contains(d)) {
            let v = (field[i + 1] - b'0') as u32 * 64 + (field[i + 2] - b'0') as u32 * 8 + (field[i + 3] - b'0') as u32;
            out.push(v as u8);
            i += 4;
        } else {
            out.push(c);
            i += 1;
        }
    }
    out
}

/// The mounts of `/proc/self/mountinfo` a person would call a drive: the
/// root, whole file systems on a device, network mounts (`network`), and
/// the Windows drives inside WSL. Kernel tables (proc, sysfs, cgroup...), memory file
/// systems, single files and sub-folders mounted somewhere, and a device
/// that is mounted a second time are left out. `/` first, then by path.
/// `path`: see `windows_drive`.
#[cfg(any(unix, test))]
fn parse_mountinfo(bytes: &[u8], path: &[u8]) -> Vec<Found> {
    let mut found: Vec<Found> = Vec::new();
    let mut sources: HashSet<Vec<u8>> = HashSet::new();
    let mut lines = mount_lines(bytes);
    // the root first, then short paths first: of two mounts of one device
    // the one nearer to the root stays
    lines.sort_by(|a, b| (a.point.len(), &a.point).cmp(&(b.point.len(), &b.point)));
    for m in lines {
        let network = network(&m, path).is_some();
        let windows_drive = windows_drive(&m, path).is_some();
        let Mount { point, root, fs, source, .. } = m;
        let is_root = point == b"/";
        let whole = root == b"/" || fs == "btrfs";
        let on_device = source.starts_with(b"/dev/") && fs != "squashfs";
        let kind = if network {
            "network"
        } else if matches!(fs.as_str(), "iso9660" | "udf") {
            "cdrom"
        } else if is_root || on_device || windows_drive {
            "fixed"
        } else {
            continue;
        };
        if !is_root && !whole {
            continue;
        }
        if on_device && !sources.insert(source.clone()) && !is_root {
            continue;
        }
        if found.iter().any(|f| f.path.as_bytes() == point.as_slice()) {
            continue;
        }
        found.push(Found {
            path: Text::from_bytes(&point),
            kind,
            label: if source == b"none" { Text::new() } else { Text::from_bytes(&source) },
            fstype: Text::from(fs),
            slow: network,
            away: network,
        });
    }
    found.sort_by(|a, b| (a.path.as_bytes() != b"/", &a.path).cmp(&(b.path.as_bytes() != b"/", &b.path)));
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    use crate::engine::Engine;
    use std::time::{Duration, Instant};

    #[test]
    fn roots_are_not_empty_and_get_their_sizes() {
        let engine = Engine::new();
        let first = engine.roots(true, &[]);
        assert!(!first.is_empty());
        for r in &first {
            assert!(r.location.is_local(), "{:?}", r.location);
            // a drive is the top of its paths; a mount point is a folder
            assert_eq!(r.location.is_root(), cfg!(windows) || r.location.path == Text::from("/"), "{:?}", r.location);
            assert!(["fixed", "removable", "network", "cdrom", "ram", "unknown"].contains(&r.kind));
        }
        // the system's own root is fixed and answers
        let home = if cfg!(windows) {
            Text::from(std::env::var("SystemDrive").unwrap_or_else(|_| "C:".into()) + "\\")
        } else {
            Text::from("/")
        };
        let began = Instant::now();
        let mut announced = false;
        loop {
            // the event comes after the fact is in place
            announced |= engine.poll().iter().any(|e| e.kind == "roots" && e.id == 0);
            let now = engine.roots(false, &[]);
            let root = now.iter().find(|r| r.location.path == home).expect("the system root is listed");
            if announced && root.total.is_some() {
                assert!(root.total.unwrap() > 0);
                assert!(root.free.unwrap() <= root.total.unwrap());
                if cfg!(windows) {
                    assert!(!root.fstype.is_empty());
                }
                break;
            }
            assert!(began.elapsed() < Duration::from_secs(20), "no size for {home}");
            std::thread::sleep(Duration::from_millis(5));
        }
        // a second question that finds the same announces nothing new
        let _ = engine.roots(true, &[]);
        let began = Instant::now();
        while lock(&engine.shared().roots.inner).asking.iter().any(|p| *p == home) {
            assert!(began.elapsed() < Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// A drive letter that a server serves is listed as a network drive
    /// from the table of device names alone: the call that asks the kind
    /// of a drive is not made for it, and a refresh does not ask it.
    #[cfg(windows)]
    #[test]
    fn a_network_drive_is_listed_and_not_asked() {
        use crate::sys::windows::DriveMap;
        let asked = std::cell::RefCell::new(Vec::new());
        let kind_of = |root: &str| {
            asked.borrow_mut().push(root.to_string());
            if root == "D:\\" { 5 } else { 3 }
        };
        // the letters A, C, D and Z; C and Z are mapped to a network provider
        let bits = 1 | 1 << 2 | 1 << 3 | 1 << 25;
        let map = |letter: char| match letter {
            'C' => DriveMap::Network(None),
            'Z' => DriveMap::Network(Some(".".to_string())),
            _ => DriveMap::Local,
        };
        let found = table_of(bits, &map, &kind_of);
        let got: Vec<(String, &str, bool, bool)> = found.iter().map(|f| (f.path.to_string_lossy(), f.kind, f.slow, f.away)).collect();
        assert_eq!(
            got,
            [
                ("A:\\".to_string(), "fixed", false, false),
                ("C:\\".to_string(), "network", true, true),
                ("D:\\".to_string(), "cdrom", true, false),
                ("Z:\\".to_string(), "network", true, true),
            ]
        );
        assert_eq!(*asked.borrow(), ["A:\\", "D:\\"]);
        let paths = |all: Vec<&Found>| all.into_iter().map(|f| f.path.to_string_lossy()).collect::<Vec<_>>();
        let at = |path: &str| Location::local(&Text::from(path)).unwrap();
        assert_eq!(paths(wanted(&found, true, &[])), ["A:\\", "D:\\"]);
        assert_eq!(paths(wanted(&found, false, &[at("Z:\\"), at("Z:\\dir")])), ["Z:\\"]);
        assert_eq!(paths(wanted(&found, true, &[at("C:\\")])), ["A:\\", "C:\\", "D:\\"]);
    }

    #[test]
    fn mount_table() {
        let table = b"\
79 85 0:31 / /usr/lib/modules/6.18 rw,nosuid - overlay none rw,lowerdir=/modules
80 85 8:16 /6.18/linux-headers /usr/src/linux-headers ro,relatime - ext4 /dev/sdc ro
81 85 0:34 / /mnt/wsl rw,relatime shared:1 - tmpfs none rw
82 85 0:36 / /usr/lib/wsl/drivers ro,nosuid - 9p drivers ro,aname=drivers
85 69 8:48 / / rw,relatime - ext4 /dev/sdd rw,discard
87 86 8:48 / /mnt/wslg/distro ro,relatime shared:3 - ext4 /dev/sdd rw,discard
114 85 0:2 /init /init ro - rootfs rootfs rw
116 85 0:24 / /sys rw,nosuid shared:15 - sysfs sysfs rw
117 85 0:61 / /proc rw,nosuid shared:16 - proc proc rw
138 85 0:73 / /mnt/c rw,noatime - 9p C:\\134 rw,aname=drvfs;path=C:\\
200 85 8:1 / /mnt/my\\040disk rw - ext4 /dev/sda1 rw
201 85 0:80 / /net/share rw shared:9 master:3 - nfs4 server:/export rw
202 85 0:81 / /home/u/remote rw - fuse.sshfs u@host:/ rw
203 85 7:0 / /snap/core/1 ro - squashfs /dev/loop0 ro
204 85 11:0 / /media/cd ro - iso9660 /dev/sr0 ro
205 85 8:2 /@home /home rw - btrfs /dev/sda2 rw,subvol=/@home
206 85 0:82 / /mnt/host rw - 9p shared rw,trans=virtio
garbage line
";
        // the search path as the subsystem makes it
        let path = b"/usr/bin:/mnt/c/Tools:/mnt/c/WINDOWS/system32:/mnt/c/WINDOWS";
        let got: Vec<(String, &str, String, String, bool)> = parse_mountinfo(table, path)
            .into_iter()
            .map(|f| (f.path.to_string_lossy(), f.kind, f.label.to_string_lossy(), f.fstype.to_string_lossy(), f.slow))
            .collect();
        let want: Vec<(String, &str, String, String, bool)> = [
            ("/", "fixed", "/dev/sdd", "ext4", false),
            ("/home", "fixed", "/dev/sda2", "btrfs", false),
            ("/home/u/remote", "network", "u@host:/", "fuse.sshfs", true),
            ("/media/cd", "cdrom", "/dev/sr0", "iso9660", false),
            ("/mnt/c", "fixed", "C:\\", "9p", false),
            // 9p that is no Windows drive and not WSL's own: another
            // machine's files
            ("/mnt/host", "network", "shared", "9p", true),
            ("/mnt/my disk", "fixed", "/dev/sda1", "ext4", false),
            ("/net/share", "network", "server:/export", "nfs4", true),
        ]
        .iter()
        .map(|&(a, b, c, d, e)| (a.to_string(), b, c.to_string(), d.to_string(), e))
        .collect();
        assert_eq!(got, want);
        assert!(parse_mountinfo(b"", path).is_empty());
        // the mounts a link must not lead into, in the table's order
        let away: Vec<String> = lines_of(table, path).into_iter().filter(|l| l.what == Some(Apart::Away(reason::SERVER))).map(|l| l.point.to_string_lossy()).collect();
        assert_eq!(away, ["/net/share", "/home/u/remote", "/mnt/host"]);
        assert_eq!(lines_of(table, path).len(), 17);
        let share = &lines_of(table, path)[11];
        assert_eq!((share.id, share.parent, share.dev), (201, 85, device_number(0, 80)));
        // a network root is asked only when it is named
        let found = parse_mountinfo(table, path);
        let paths = |all: Vec<&Found>| all.into_iter().map(|f| f.path.to_string_lossy()).collect::<Vec<_>>();
        let local = ["/", "/home", "/media/cd", "/mnt/c", "/mnt/my disk"];
        // (made by hand: `Location::local` takes the paths of the system
        // the test runs on, and the table is one of Linux)
        let at = |path: &str| Location { scheme: "file".to_string(), path: Text::from(path) };
        assert_eq!(paths(wanted(&found, true, &[])), local);
        assert!(wanted(&found, false, &[]).is_empty());
        assert_eq!(paths(wanted(&found, false, &[at("/net/share"), at("/net/share/sub"), at("/nowhere")])), ["/net/share"]);
        assert_eq!(paths(wanted(&found, true, &[at("/mnt/host"), at("/home")])), ["/", "/home", "/media/cd", "/mnt/c", "/mnt/host", "/mnt/my disk"]);
        assert_eq!(found.iter().filter(|f| f.away).map(|f| f.kind).collect::<Vec<_>>(), ["network"; 3]);
        let more = b"\
300 85 0:90 / /proc/sys/fs/binfmt_misc rw - autofs systemd-1 rw
301 85 0:91 / /mnt/on-demand rw - autofs systemd-1 rw
302 85 0:92 / /run/user/1000/gvfs rw - fuse.gvfsd-fuse gvfsd-fuse rw
303 85 0:93 / /run/user/1000/doc rw - fuse.portal portal rw
";
        // what a search does not go into
        let mut apart: Vec<(String, Apart)> = [&table[..], &more[..]].iter().flat_map(|t| lines_of(t, path)).filter_map(|l| Some((l.point.to_string_lossy(), l.what?))).collect();
        apart.sort_by(|a, b| a.0.cmp(&b.0));
        let want = [
            ("/home/u/remote", Apart::Away(reason::SERVER)),
            ("/mnt/host", Apart::Away(reason::SERVER)),
            ("/mnt/on-demand", Apart::Away(reason::ON_DEMAND)),
            ("/net/share", Apart::Away(reason::SERVER)),
            ("/proc", Apart::Kernel),
            ("/proc/sys/fs/binfmt_misc", Apart::Kernel),
            ("/run/user/1000/gvfs", Apart::Away(reason::SERVER)),
            ("/sys", Apart::Kernel),
        ];
        assert_eq!(apart, want.map(|(p, a)| (p.to_string(), a)));
        assert_eq!(unescape(b"a\\040b\\134c\\04"), b"a b\\c\\04");
    }

    /// What the subsystem mounts of Windows: by the options, not by the
    /// source, and a letter is a drive of this machine only when it is known
    /// to be. Every other one is listed, and neither asked nor led into.
    #[test]
    fn a_drive_of_windows_in_the_subsystem() {
        let path = b"/usr/bin:/mnt/c/WINDOWS/system32/:/mnt/s/windows/system32/wbem:/mnt/old/Windows/System32:/mnt/t/Windows/System32:/mnt/v/Windows/System32";
        let away = |line: &str| {
            let table = format!("300 85 0:90 / {line}\n");
            let lines = lines_of(table.as_bytes(), path);
            assert_eq!(lines.len(), 1, "{line}");
            let why = lines[0].what.map(|what| match what {
                Apart::Away(why) => why,
                other => panic!("{line}: {other:?}"),
            });
            let listed = parse_mountinfo(table.as_bytes(), path);
            assert_eq!(listed.len(), 1, "{line}");
            assert_eq!((listed[0].kind, listed[0].away, listed[0].slow), if why.is_some() { ("network", true, true) } else { ("fixed", false, false) }, "{line}");
            assert_eq!(wanted(&listed, true, &[]).len(), usize::from(why.is_none()), "{line}");
            why
        };
        let tail = "uid=1000;gid=1000;symlinkroot=/mnt/,cache=0x5,access=client,trans=fd";
        let (here, drive, server, unknown) = (None, Some(reason::WINDOWS_DRIVE), Some(reason::SERVER), Some(reason::UNKNOWN));
        for (line, want) in [
            // the drive Windows runs from
            (format!("/mnt/c rw - 9p C:\\134 rw,aname=drvfs;path=C:\\;{tail}"), here),
            (format!("/mnt/c rw - 9p drvfs rw,aname=drvfs;path=C:;{tail}"), here),
            (format!("/mnt/c rw - 9p drvfs rw,aname=drvfs;path=c:/;{tail}"), here),
            ("/mnt/old rw - drvfs C: rw,uid=1000,case=off".to_string(), here),
            // a letter that may be a server's
            (format!("/mnt/d rw - 9p D:\\134 rw,aname=drvfs;path=D:\\;{tail}"), drive),
            (format!("/mnt/s rw - 9p S:\\134 rw,aname=drvfs;path=S:\\;{tail}"), drive),
            ("/mnt/d rw - drvfs D: rw".to_string(), drive),
            // no letter, whatever the source and the search path say
            (format!("/mnt/t rw - 9p C:\\134 rw,aname=drvfs;path=\\\\.\\pipe\\;{tail}"), unknown),
            (format!("/mnt/t rw - 9p drvfs rw,aname=drvfs;path=\\\\.\\pipe\\a b;{tail}"), unknown),
            (format!("/mnt/t rw - 9p drvfs rw,aname=drvfs;path=C:\\folder;{tail}"), unknown),
            (format!("/mnt/t rw - 9p C:\\134 rw,aname=drvfs;path=C:\\;path=\\\\.\\pipe\\;{tail}"), unknown),
            (format!("/mnt/t rw - 9p C:\\134 rw,aname=drvfs;{tail}"), unknown),
            ("/mnt/t rw - drvfs drvfs rw".to_string(), unknown),
            ("/mnt/v rw - 9p C:\\134 rw,trans=virtio".to_string(), server),
            ("/mnt/v rw - 9p C:\\134 rw".to_string(), server),
            // a FUSE file system without a name
            ("/mnt/f rw - fuse /dev/sdb1 rw".to_string(), here),
            ("/mnt/f rw - fuse /dev/fuse rw".to_string(), server),
            ("/mnt/f rw - fuse some#thing rw".to_string(), server),
            ("/mnt/f rw - fuseblk /dev/sdb1 rw".to_string(), here),
            // the host of a virtual machine, and disks of several machines, whatever
            // the source is
            ("/mnt/h rw - virtiofs share rw".to_string(), server),
            ("/mnt/h rw - vboxsf share rw".to_string(), server),
            ("/mnt/h rw - prl_fs share rw".to_string(), server),
            ("/mnt/h rw - vmhgfs share rw".to_string(), server),
            ("/mnt/h rw - beegfs beegfs_nodev rw".to_string(), server),
            ("/mnt/h rw - gpfs /dev/gpfs0 rw".to_string(), server),
            ("/mnt/h rw - panfs share rw".to_string(), server),
            ("/mnt/h rw - orangefs share rw".to_string(), server),
            ("/mnt/h rw - ocfs2 /dev/sdc1 rw".to_string(), server),
            ("/mnt/h rw - gfs2 /dev/mapper/a-b rw".to_string(), server),
            ("/mnt/h rw - coda coda rw".to_string(), server),
        ] {
            assert_eq!(away(&line), want, "{line}");
        }
    }
}

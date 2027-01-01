//! Following a link on Unix without entering a network mount nobody named.
//!
//! The text of a link is data: whoever made the link chose it. When it
//! leads into a mount of another machine (NFS, SMB, 9p, a FUSE file system
//! such as sshfs) or to a place where the system mounts one on demand
//! (autofs), a call that follows the link makes this machine talk to that
//! server. So the engine does not let the kernel follow a link it met by
//! itself where such a mount exists. It goes from name to name here: every
//! name is looked at as itself (`fstatat` without following), a folder is
//! entered through its descriptor (`openat` with `O_NOFOLLOW`), a link is
//! read and its text walked the same way. The folders of the path a
//! caller named are tried first in one open that follows no link
//! (`DirFd::pass_whole`, openat2(2) with `RESOLVE_NO_SYMLINKS`, Linux
//! 5.6): a path without a link, which is nearly every path, is not gone
//! through name by name. Before a name is looked at, its
//! path is compared with the table of mounts (`mounts.rs`): a name behind a
//! link that lies in a mount of that kind is [`Leads::Elsewhere`], with the
//! link and its text, and nothing is asked about it. After a step that led to
//! another device the folder that is held says itself which mount it is in,
//! by its number; when that is not what the table said, it is judged by that.
//!
//! A link that leads away is passed when the caller of this walk passed that
//! link with that text ([`Way::with`], `allow.rs`). The text is read once, it
//! is compared, and the walk goes on by that same text, so that what was
//! compared is what is opened. A link whose text cannot be read is never
//! passed. What leads away is judged from the folder each link is in, so
//! every link on the way that leads away needs its own pair.
//!
//! * The first comparison is one of texts: the path is the true one, because
//!   the walk passes no link and takes `..` by the folder's own parent, and
//!   the table names every mount point by its true path. Nothing is asked of
//!   the mount to learn what it is.
//! * A link that is itself in such a mount may lead to a place in the same
//!   mount: the user went there already. Any other mount of that kind is
//!   elsewhere, also one of the same server, and so is this machine, also
//!   when the user named the folder in the mount himself: whoever serves the
//!   folder chose the text, and the entries it names are the user's own. A
//!   way that leaves the mount and comes back to it counts as one that leads
//!   back, unless its text begins with the mount point itself.
//! * What is not behind a link is as the caller named it: a path that
//!   leads into a network mount by plain folders is entered.
//! * A name is blamed on the link whose text it is in; a name of the path
//!   the caller named on the last link that was passed before it.
//! * A folder that is held open keeps that last link ([`End::behind`]), so
//!   that a name below it is judged as the same name in a path
//!   ([`below`]): behind a link, also one that stays on this machine, a
//!   mount of another machine is entered with the pair of that link only.
//!   Where the system does not tell the path of the folder that is held and
//!   there is a mount of that kind, no folder in it is entered.
//!
//! Two kinds of callers, as on Windows (`follow.rs`). A caller that met a
//! link in a folder it has open asks where the link leads ([`Way::row`]):
//! the rows of a listing without any pair, a folder a job works in with
//! those of the job. A caller that is given a path asks for the entry at
//! the end ([`Way::arrive`]): every call of the local provider that takes a
//! path (see "Links" in `local.rs`).
//!
//! The table is as it is now at every step. Where it has no mount of that
//! kind, no link can lead to one, and a caller that asks about a row lets
//! the kernel follow (`Way::any_away`): that costs one call. A folder or a
//! file that was opened that way is let go when there is such a mount by
//! then, and is come to once more by the walk.
//!
//! Where a system that should have a table does not give it, a link may lead
//! to such a mount anywhere. It is then followed as long as the walk stays on
//! the disk the link is on, or is on the one of the root `/`; any other
//! device needs the pair (the reason `unknown`). To learn the device of a
//! place its facts are asked, so a server that is mounted there may be asked
//! for those of the mount point. Where the system has no such table (not
//! Linux) no mount is known, and a link is followed as ever.
//!
//! What is left open. A mount that is made between the look at an entry and
//! its open is found after the open, before anything is read: the error is
//! `cross-device`, and the next try has the right answer. A question for the
//! facts of an entry is one call after the comparison, and a mount that is
//! made in that moment is asked for them.
//!
//! The way is bounded: `MAX_LINKS` links and `MAX_STEPS` names for one
//! link, then the answer is the error the system has for links in a
//! circle (ELOOP). A listing has a bound for all its links together
//! ([`Way::for_rows`]): the first `FREE` names of every link cost nothing,
//! the names after them come out of `BUDGET`, and when that is used up, a
//! link that needs more is [`Leads::Unlooked`] and shown without a kind.

use std::collections::VecDeque;
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};

use crate::allow::Allowed;
use crate::mounts::{Far, Table};
use crate::provider::reason;
use crate::sys::unix::{device_of, DirFd, RawStat};
use crate::text::Text;

/// Links on the way before the answer is "too many" (path_resolution(7):
/// the kernel follows 40 at the most).
const MAX_LINKS: usize = 40;

/// Names looked at on the way of one link before the answer is "too many".
const MAX_STEPS: usize = 4096;

/// Names one listing looks at for all its links together, not counting
/// the first `FREE` names of each link (see `follow.rs`).
pub(super) const BUDGET: usize = 65_536;

/// Names of one link that do not count against `BUDGET`: more than a real
/// path has.
pub(super) const FREE: usize = 64;

const S_IFMT: u32 = 0o170000;
const S_IFDIR: u32 = 0o040000;
const S_IFLNK: u32 = 0o120000;

/// The entry at the end of a walk.
pub(super) struct End {
    /// The folder the entry is in; without a name, the folder that is the
    /// end itself (the root, or one reached by `..`).
    pub dir: DirFd,
    pub name: Option<OsString>,
    /// The facts of the entry itself.
    pub st: RawStat,
    /// Its path; no name of it is a link.
    pub path: PathBuf,
    /// The last link that was passed on the way to it.
    pub behind: Option<Passed>,
    /// It is behind a link that has no pair: what is opened has to be on the
    /// device that was looked at.
    fixed: bool,
}

/// A link that was passed, and its text.
pub(super) type Passed = (PathBuf, Text);

impl End {
    pub fn is_dir(&self) -> bool {
        self.st.mode & S_IFMT == S_IFDIR
    }

    /// Opens the end, a folder, to read its names: by its name in the
    /// folder that is held, without following (a link that took the name
    /// since the look is an error).
    pub fn open_dir(&self) -> io::Result<DirFd> {
        let open = match &self.name {
            Some(name) => self.dir.open_child(name),
            None => self.dir.open_to_read(),
        }?;
        self.is_there(open.own_stat()?.dev)?;
        Ok(open)
    }

    /// Nothing was mounted at the name since the look, as far as that counts.
    fn is_there(&self, dev: u64) -> io::Result<()> {
        if self.fixed && dev != self.st.dev {
            return Err(io::Error::from_raw_os_error(libc::EXDEV));
        }
        Ok(())
    }

    /// Opens the end, a file, with the flags of open(2); never through a
    /// link that took the name since the look.
    pub fn open_file(&self, flags: libc::c_int) -> io::Result<File> {
        let Some(name) = &self.name else { return Err(io::Error::from_raw_os_error(libc::EISDIR)) };
        let open = self.dir.open_file(name, flags | libc::O_NOFOLLOW, 0)?;
        self.is_there(device_of(&open).unwrap_or(self.st.dev))?;
        Ok(open)
    }
}

/// A link that is not passed (see the module text).
#[derive(Debug)]
pub(super) struct Refused {
    /// The link: its folder as the walk arrived at it, and its name.
    pub link: PathBuf,
    /// What it holds; None when that cannot be read.
    pub text: Option<Text>,
    pub why: &'static str,
    /// Why the place counts as away (`provider::reason`).
    pub reason: &'static str,
}

pub(super) const LEADS_AWAY: &str = "a link to a server or a device is not followed";
pub(super) const NO_WORDS: &str = "the text of the link cannot be read";

/// Where a path or a link ends.
pub(super) enum Leads {
    To(End),
    /// At a place that is not looked at (see the module text).
    Elsewhere(Refused),
    /// Nowhere that is known: the bound of the listing is used up.
    Unlooked,
}

/// The table of mounts has a line for the folder `path` for as long as the
/// result lives: a mount of another machine.
#[cfg(test)]
pub(crate) fn mark_away(path: &Path) -> crate::roots::lines::Line {
    crate::roots::lines::mounted(path, "nfs4")
}

/// The devices a link in a folder on the device `here` may lead to without a
/// pair where the table of mounts cannot be read (module text).
pub(super) fn own_devices(here: u64) -> Vec<u64> {
    let root = DirFd::pass_root().and_then(|root| root.own_stat()).map(|st| st.dev);
    std::iter::once(here).chain(root).collect()
}

/// The mount of another machine that something is in that is held: it was come
/// to by `path`, is on the device `dev`, and `id` tells the number of its
/// mount. `own`: `own_devices`. What is not known counts as one, too, but
/// where the table has none (then no link can lead to one).
pub(super) fn held_in(table: &Table, path: &Path, dev: u64, id: impl FnOnce() -> Option<u64>, own: &[u64]) -> Option<Far> {
    let path = Text::from_os(path.as_os_str());
    let known = table.now(|mounts| match mounts.is_blind() {
        true if own.contains(&dev) => Ok(None),
        true => Err(()),
        false if !mounts.any_away() => Ok(None),
        false => mounts.held(&path, Some(dev), id),
    });
    known.unwrap_or(Some(Far { point: path, why: reason::UNKNOWN }))
}

/// One caller's walks: the table of mounts, and how many names it may still
/// look at.
pub(super) struct Way {
    left: usize,
    /// The links that may lead away.
    allowed: Allowed,
    table: Table,
}

impl Way {
    /// For one question, or a few: no bound but that of each link.
    pub(super) fn new() -> Way {
        Way::with(&Allowed::none())
    }

    /// `new` for a caller that passed these links.
    pub(super) fn with(allowed: &Allowed) -> Way {
        Way::by(allowed, &Table::default())
    }

    /// `with` for a caller that has the table.
    pub(super) fn by(allowed: &Allowed, table: &Table) -> Way {
        Way { left: usize::MAX, allowed: allowed.clone(), table: table.clone() }
    }

    /// For the rows of one listing: `BUDGET` names in all, and no pair: a
    /// row that leads away is never looked through.
    pub(super) fn for_rows() -> Way {
        Way { left: BUDGET, ..Way::new() }
    }

    /// May there be a mount a link must not lead into? When there is none, the
    /// kernel may follow any link.
    pub(super) fn any_away(&self) -> bool {
        self.table.now(|mounts| mounts.any_away())
    }

    /// Why the absolute path `path` counts as one of another machine
    /// (`Mounts::why`). By its text and the table of mounts.
    pub(super) fn why_away(&self, path: &Path) -> Option<&'static str> {
        self.table.now(|mounts| mounts.why(&Text::from_os(path.as_os_str())))
    }

    /// The mount of another machine that `path` leads into, by the table.
    fn away_mount(&self, path: &Path) -> Option<Far> {
        self.table.now(|mounts| mounts.far(&Text::from_os(path.as_os_str())))
    }

    /// Goes through `todo` from the folder `cur`, whose true path is
    /// `path`. `follow`: through a link at the last name too.
    fn go(&mut self, mut cur: DirFd, mut path: PathBuf, todo: VecDeque<OsString>, follow: bool) -> io::Result<Leads> {
        // each name with the link whose text it is in, by its number
        let mut todo: VecDeque<(OsString, Option<usize>)> = todo.into_iter().map(|name| (name, None)).collect();
        // the links that were met, each with its text
        let mut met: Vec<Passed> = Vec::new();
        // the mount of another machine the walk is in
        let mut home: Option<Far> = None;
        // behind a link: the device of `cur`, and those that need no pair
        let mut dev = 0;
        let mut own: Vec<u64> = Vec::new();
        // names to go before the walk is at the mount point again that the
        // text of a link began with
        let mut to_home = 0;
        let mut steps = 0;
        while let Some((name, of)) = todo.pop_front() {
            steps += 1;
            if steps > MAX_STEPS {
                return Err(io::Error::from_raw_os_error(libc::ELOOP));
            }
            if steps > FREE {
                if self.left == 0 {
                    return Ok(Leads::Unlooked);
                }
                self.left -= 1;
            }
            if name.as_bytes() == b"." {
                continue;
            }
            let up = name.as_bytes() == b"..";
            let next = if up { path.parent().map_or_else(|| path.clone(), Path::to_path_buf) } else { path.join(&name) };
            // the link that is blamed for the name
            let blamed = of.or(met.len().checked_sub(1));
            let mut mount = None;
            if let Some(passed) = blamed.and_then(|n| met.get(n)) {
                // before anything is asked of the name
                mount = self.away_mount(&next);
                let on_the_way = to_home > 0 && mount.is_none();
                to_home = if on_the_way { to_home - 1 } else { 0 };
                if !on_the_way && mount != home {
                    if let Some(refused) = self.refuses(passed, &mount) {
                        return Ok(Leads::Elsewhere(refused));
                    }
                    home = mount.clone();
                }
            }
            // where the name led, when that is another device: by what is held
            let mut led = |way: &Way, now: u64, id: &dyn Fn() -> Option<u64>| {
                let passed = blamed.and_then(|n| met.get(n)).filter(|_| dev != now)?;
                dev = now;
                let there = held_in(&way.table, &next, now, id, &own);
                if there == mount || there == home {
                    return None;
                }
                let refused = way.refuses(passed, &there);
                home = there;
                refused
            };
            if up {
                if next != path {
                    cur = cur.pass_up()?;
                    if let Some(refused) = led(self, cur.own_stat()?.dev, &|| cur.mount_id()) {
                        return Ok(Leads::Elsewhere(refused));
                    }
                    path = next;
                }
                continue;
            }
            let st = cur.stat(&name, false)?;
            let last = todo.is_empty();
            match st.mode & S_IFMT {
                S_IFLNK if follow || !last => {
                    if met.len() >= MAX_LINKS {
                        return Err(io::Error::from_raw_os_error(libc::ELOOP));
                    }
                    let held = match cur.read_link(&name) {
                        Ok(held) => held,
                        // the name is gone, or no link any more
                        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::EINVAL)) => return Err(e),
                        Err(_) => return Ok(Leads::Elsewhere(Refused { link: next, text: None, why: NO_WORDS, reason: reason::UNREADABLE })),
                    };
                    let text = held.as_bytes();
                    if text.is_empty() {
                        return Err(io::Error::from_raw_os_error(libc::ENOENT));
                    }
                    // judged from the folder the link is in
                    dev = cur.own_stat()?.dev;
                    own = own_devices(dev);
                    home = held_in(&self.table, &path, dev, || cur.mount_id(), &own);
                    to_home = 0;
                    if text[0] == b'/' {
                        if let Some(point) = home.as_ref().map(|home| home.point.as_bytes()) {
                            let inside = text == point || (text.starts_with(point) && text.get(point.len()) == Some(&b'/'));
                            to_home = if inside { point.split(|&c| c == b'/').filter(|part| !part.is_empty()).count() } else { 0 };
                        }
                        cur = DirFd::pass_root()?;
                        path = PathBuf::from("/");
                        dev = cur.own_stat()?.dev;
                    }
                    for part in text.split(|&c| c == b'/').rev().filter(|part| !part.is_empty()) {
                        todo.push_front((OsString::from_vec(part.to_vec()), Some(met.len())));
                    }
                    met.push((next, Text::from_os(&held)));
                }
                S_IFDIR if !last => {
                    // a link that took the name since the look is an error
                    cur = cur.pass_child(&name)?;
                    if let Some(refused) = led(self, cur.own_stat()?.dev, &|| cur.mount_id()) {
                        return Ok(Leads::Elsewhere(refused));
                    }
                    path = next;
                }
                _ if !last => return Err(io::Error::from_raw_os_error(libc::ENOTDIR)),
                _ => {
                    if let Some(refused) = led(self, st.dev, &|| cur.mount_id_of(&name)) {
                        return Ok(Leads::Elsewhere(refused));
                    }
                    return Ok(self.end(cur, Some(name), st, next, met.pop()));
                }
            }
        }
        // the text ended at a folder that was passed already (`..`, `.`, `/`)
        let st = cur.own_stat()?;
        if let Some(passed) = met.last() {
            // (the text `/` has no name that would have been judged)
            let there = held_in(&self.table, &path, st.dev, || cur.mount_id(), &own);
            if let Some(refused) = self.refuses(passed, &there).filter(|_| there != home) {
                return Ok(Leads::Elsewhere(refused));
            }
        }
        Ok(self.end(cur, None, st, path, met.pop()))
    }

    fn end(&self, dir: DirFd, name: Option<OsString>, st: RawStat, path: PathBuf, behind: Option<Passed>) -> Leads {
        let fixed = behind.as_ref().is_some_and(|passed| !self.lets(passed));
        Leads::To(End { dir, name, st, path, behind, fixed })
    }

    fn lets(&self, (link, text): &Passed) -> bool {
        self.allowed.lets(&Text::from_os(link.as_os_str()), text)
    }

    /// The link `passed` leads into another mount, `there` (None: back to
    /// this machine): not without its pair.
    fn refuses(&self, passed: &Passed, there: &Option<Far>) -> Option<Refused> {
        let reason = there.as_ref().map_or(reason::BACK, |far| far.why);
        (!self.lets(passed)).then(|| Refused { link: passed.0.clone(), text: Some(passed.1.clone()), why: LEADS_AWAY, reason })
    }

    /// The entry at the end of the absolute path `path`. No name of it is
    /// followed by the kernel. A link on the way that stays on this
    /// machine is gone through by its text, and so is one the caller passed;
    /// any other is `Elsewhere`, and nothing behind it is asked.
    /// `follow`: the same for a link at the last name; without it the link
    /// there is the entry.
    pub(super) fn arrive(&mut self, path: &Path, follow: bool) -> io::Result<Leads> {
        let bytes = path.as_os_str().as_bytes();
        if bytes.first() != Some(&b'/') {
            return Err(io::Error::from_raw_os_error(libc::EINVAL));
        }
        let mut todo: VecDeque<OsString> =
            bytes.split(|&c| c == b'/').filter(|part| !part.is_empty()).map(|part| OsString::from_vec(part.to_vec())).collect();
        // The folders before the last name in one open, which is right when
        // none of them is a link (`DirFd::pass_whole`). When that open
        // fails, for a link or for anything else, the names are gone
        // through one by one from the root.
        if todo.len() > 1 && !todo.iter().any(|name| matches!(name.as_bytes(), b"." | b"..")) {
            let mut folder = PathBuf::from("/");
            folder.extend(todo.iter().take(todo.len() - 1));
            if let Ok(cur) = DirFd::pass_whole(&folder) {
                let last = todo.pop_back().into_iter().collect();
                return self.go(cur, folder, last, follow);
            }
        }
        self.go(DirFd::pass_root()?, PathBuf::from("/"), todo, follow)
    }

    /// Where the entry `name` of the open folder `dir` leads when it is a
    /// link (an entry that is none is the end itself). `here` is the true
    /// path of the folder.
    pub(super) fn row(&mut self, dir: &DirFd, here: &Path, name: &OsStr) -> io::Result<Leads> {
        self.go(dir.try_clone()?, here.to_path_buf(), VecDeque::from([name.to_os_string()]), true)
    }

    /// Is what the link `name` of the open folder `dir` leads to a folder?
    /// None: it was not looked at (elsewhere, or the bound is used up).
    /// `here`: the true path of the folder; None where the system does not
    /// tell it, and then nothing is said either. Where no mount exists that
    /// a link must not lead into, the kernel follows the link.
    pub(super) fn row_is_dir(&mut self, dir: &DirFd, here: Option<&Path>, name: &OsStr) -> io::Result<Option<bool>> {
        if !self.any_away() {
            return dir.stat(name, true).map(|st| Some(st.mode & S_IFMT == S_IFDIR));
        }
        let Some(here) = here else { return Ok(None) };
        Ok(match self.row(dir, here, name)? {
            Leads::To(end) => Some(end.is_dir()),
            Leads::Elsewhere(_) | Leads::Unlooked => None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A walk goes through `MAX_LINKS` links and no more.
    #[test]
    fn a_walk_goes_through_so_many_links_and_no_more() {
        let t = crate::testutil::TempTree::new("follow-chain");
        t.file("real", b"r");
        std::os::unix::fs::symlink("real", t.native("l000")).unwrap();
        for i in 1..=MAX_LINKS {
            std::os::unix::fs::symlink(format!("l{:03}", i - 1), t.native(&format!("l{i:03}"))).unwrap();
        }
        let arrive = |name: &str| Way::new().arrive(&t.native(name), true);
        // `l039` is the fortieth link of its chain, `l040` the forty-first
        assert!(matches!(arrive(&format!("l{:03}", MAX_LINKS - 1)), Ok(Leads::To(end)) if end.path.ends_with("real")));
        assert_eq!(arrive(&format!("l{MAX_LINKS:03}")).err().and_then(|e| e.raw_os_error()), Some(libc::ELOOP));
    }

    /// The folders before the last name are passed in one open where the
    /// system has it, and only when none of them is a link.
    #[test]
    fn a_path_without_links_is_passed_in_one_open() {
        let t = crate::testutil::TempTree::new("follow-whole");
        t.dir("real/sub");
        t.file("real/sub/f", b"f");
        std::os::unix::fs::symlink("real", t.native("link")).unwrap();
        let root = std::fs::canonicalize(crate::local::native(&t.root).unwrap()).unwrap();
        let errno = |below: &str| DirFd::pass_whole(&root.join(below)).err().and_then(|e| e.raw_os_error());
        match DirFd::pass_whole(&root.join("real/sub")) {
            Err(e) if e.raw_os_error() == Some(libc::ENOSYS) => {
                eprintln!("this system has no openat2: every walk goes name by name");
                return;
            }
            Err(e) => panic!("a path of plain folders is not opened: {e}"),
            Ok(dir) => assert!(dir.stat(OsStr::new("f"), false).is_ok()),
        }
        // a link on the way and a link at the end are refused, and a file
        assert_eq!(errno("link/sub"), Some(libc::ELOOP));
        assert!(errno("link").is_some());
        assert_eq!(errno("real/sub/f"), Some(libc::ENOTDIR));
        assert_eq!(errno("real/none"), Some(libc::ENOENT));
        // the walk arrives all the same: through the link by its text
        let end = |below: &str| match Way::new().arrive(&root.join(below), true) {
            Ok(Leads::To(end)) => end,
            _ => panic!("{below} is not arrived at"),
        };
        assert!(end("link/sub/f").path.ends_with("real/sub/f"));
        assert!(end("real/sub/f").path.ends_with("real/sub/f"));
        assert!(end("real/./sub/../sub/f").path.ends_with("real/sub/f"));
    }

    /// A step into a folder and the open of the entry at the end follow
    /// nothing: a link that has the name (one that took it after the look)
    /// is an error, and no way through it.
    #[test]
    fn a_step_follows_nothing() {
        let t = crate::testutil::TempTree::new("follow-step");
        t.dir("real");
        t.file("real/f", b"f");
        std::os::unix::fs::symlink("real", t.native("link")).unwrap();
        std::os::unix::fs::symlink("real/f", t.native("flink")).unwrap();
        let dir = DirFd::open(&crate::local::native(&t.root).unwrap()).unwrap();
        assert!(dir.pass_child(OsStr::new("real")).is_ok());
        assert!(dir.pass_child(OsStr::new("link")).is_err());
        let end = |name: &str, follow: bool| match Way::new().arrive(&t.native(name), follow) {
            Ok(Leads::To(end)) => end,
            _ => panic!("{name} is not arrived at"),
        };
        // the entry at the end as the walk found it: the link itself
        let own = end("flink", false);
        assert_eq!(own.st.mode & S_IFMT, S_IFLNK);
        assert_eq!(own.open_file(libc::O_RDONLY).unwrap_err().raw_os_error(), Some(libc::ELOOP));
        assert!(end("link", false).open_dir().is_err());
        // and when the walk went through the link: the file and the folder
        assert!(end("flink", true).open_file(libc::O_RDONLY).is_ok());
        let folder = end("link", true);
        assert!(folder.is_dir() && folder.open_dir().is_ok());
        assert!(folder.path.ends_with("real"));
    }
}

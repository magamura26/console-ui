//! Following a link on Windows without asking a server nobody named.
//!
//! The text of a link is data: whoever made the link chose it. When it is
//! `\\server\share\x`, a call that follows the link makes this machine
//! contact that server, and Windows can offer it the user's login. So the
//! engine does not let the system follow a link it met by itself (in a
//! listing, below the source of a job, at the target of a new link, on the
//! way to a folder it lists). It goes from link to link here, by their
//! texts, opens every name on the way as itself, and stops before a name
//! that is not on this machine:
//!
//! * a target on a local volume (`\\?\Volume{guid}\..`) is looked at when
//!   the link is on this machine too;
//! * a target on a drive letter (`X:\..`) is looked at when the letter
//!   stands for a device of this machine and the link is on it too. What a
//!   letter stands for is read from the system's table of device names
//!   (`sys::windows::drive_map`, `QueryDosDeviceW`), which does not open the
//!   drive. Only a mapping of a form that is known to be a device of this
//!   machine counts as one (an allow list); a letter that a network provider
//!   serves (a mapped network drive) is a server, and a letter with a mapping
//!   that is not known is not looked at either;
//! * a target on a server is looked at only when the folder the link is in
//!   is on that server: the user went there already. The same server is the
//!   same name, without regard to case: another spelling (the address, the
//!   name with its domain) is another server;
//! * a target on this machine, from a folder that is not on it, leads away
//!   as well, also when the user named that folder himself: whoever serves
//!   the folder chose the text, and the entries it names are the user's own
//!   (the system itself does not follow such links by default);
//! * every other target (another server, a device, a form that is not
//!   known) leads away: [`Leads::Elsewhere`], with the link and its text,
//!   and nothing is asked about it.
//!
//! A junction that is not on this machine is never followed, with a pair
//! or without one ([`JUNCTION`]). Its text is a full path, and it names a
//! disk of the machine the junction is on: `C:\x` in it is not this
//! machine's `C:\x`. A symbolic link there is another thing: the system
//! reads its text on the machine that follows it.
//!
//! A link that leads away is passed when the caller of this walk passed that
//! link with that text ([`Way::with`], `allow.rs`). The text is read from the
//! handle of the link the walk arrived at, it is compared, and the walk goes
//! on by that same text, so that what was compared is what is opened. A link
//! whose text cannot be read is never passed. What leads away is judged from
//! the folder each link is in, so every link that leaves the place it is in
//! needs its own pair: from this machine to a server or a device, from a
//! server to another one, and from a server or a device back to this machine.
//! A link that stays on the server it is on needs none. Who has a place is
//! read from its path and the table of drive letters each time a link is met
//! ([`Way::host`]); nothing about it is carried along. A text that is in no
//! link yet (the target of a link that is about to be made) was chosen by the
//! caller, so it may name a place of this machine from anywhere; a link the
//! way by that text comes to is one like any other.
//!
//! The place of a link is where the walk came to its folder, by the names it
//! went by ([`Stand`]), for a folder that is held open as for one that a
//! path names. The system may have another path for the same folder (a
//! device form of a local disk, a mapped drive): with that one a held folder
//! would be judged, and its links would be named, in another way than the
//! same folder by its path.
//!
//! Two kinds of callers. A caller that met a link in a folder it has open
//! asks where the link leads ([`Way::row`], [`from_text`]): the rows of a
//! listing without any pair, a folder a job works in with those of the job.
//! A caller that is given a path asks for the entry at the end
//! ([`Way::arrive`]): every call of the local provider that takes a path
//! (see "Links" in `local.rs`).
//!
//! How a name is opened. Every look is one open relative to the root of
//! the volume, with all names so far in it, made so that the system itself
//! follows nothing (`sys::windows::open_below`, `OBJ_DONT_REPARSE`): a
//! folder that another program swaps for a link between two looks is an
//! error of the next look and never a way through the link. What comes
//! back is the handle of the entry at the end, and the caller reads and
//! lists through that handle. The path a caller named is tried first as
//! one open of the whole path, with the same flag and no root opened for
//! it (`sys::windows::open_whole`): a path without a link, which is nearly
//! every path, then costs one open. Two things are left open. The root of
//! a path (the drive, the share) is found by its name. And a system older
//! than Windows 10 1607 does not have the flag: there each name is still
//! looked at before it is passed, but the system follows a link that
//! appears between that look and the next.
//!
//! A text is read as what it is and nothing is guessed: a text that is
//! empty is an error, a relative text with a colon or two backslashes at
//! its start is elsewhere, and so is a path from the current folder of a
//! drive (`C:dir`); that one is not gone by even with a pair, because
//! nothing says where it leads. The way is bounded: `MAX_LINKS` links and `MAX_STEPS`
//! names for one link, then the answer is the error the system has for
//! links in a circle. A listing has a bound for all its links together
//! ([`Way::for_rows`]): the first `FREE` names of every link cost nothing,
//! the names after them come out of `BUDGET`, and when that is used up, a
//! link that needs more is [`Leads::Unlooked`] and shown as what it says
//! itself. A link whose text has no link in it and no `..` is one open
//! (the whole text at once) and never comes near the bound.

use std::collections::VecDeque;
use std::ffi::OsString;
use std::fs::File;
use std::io;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::rc::Rc;

use crate::allow::Allowed;
use crate::provider::reason;
use crate::sys::windows::{self as win, DriveMap, HandleInfo, Want};
use crate::text::Text;

/// Links on the way before the answer is "too many" (as the system's own
/// limit of 63 reparse points on a path).
const MAX_LINKS: usize = 63;

/// Names looked at on the way of one link before the answer is "too many".
/// A text is data: one that goes down and up again a thousand times
/// (`a\..\a\..`) would have every link in a listing open thousands of
/// entries. A real path has some dozen names.
const MAX_STEPS: usize = 4096;

/// Names one listing looks at for all its links together, not counting
/// the first `FREE` names of each link. A folder of 240 links that each
/// walk in place for `MAX_STEPS` names would take minutes; with this bound
/// the listing is there after 65,536 looks and 64 more for each link, and
/// the links that needed more are shown unresolved.
pub(super) const BUDGET: usize = 65_536;

/// Names of one link that do not count against `BUDGET`: more than a real
/// path has, so that a folder of ordinary links, however many, has every
/// link looked at.
pub(super) const FREE: usize = 64;

/// ERROR_CANT_RESOLVE_FILENAME: what the system says to links in a circle.
const TOO_MANY: i32 = 1921;

/// ERROR_INVALID_REPARSE_DATA.
const NO_TEXT: i32 = 4392;

/// ERROR_REPARSE_POINT_ENCOUNTERED: `open_below` met a link on the way.
const A_LINK: i32 = 4395;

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
const NO_FORM: &str = "the text of the link is no path that can be gone by";
/// Said of a junction that is not on this machine (module text).
const JUNCTION: &str = "a junction on another machine names a disk of that machine";

/// Where a link ends.
pub(super) enum Leads {
    /// At this entry, which is no link; the path has no link in it.
    To(Arrived),
    /// At a place that is not looked at (see the module text).
    Elsewhere(Refused),
    /// Nowhere that is known: the bound of the listing is used up, and the
    /// link was not looked at.
    Unlooked,
}

/// The entry at the end of a path the engine walked itself.
pub(super) struct Arrived {
    /// The entry, opened as itself for what was wanted.
    pub file: File,
    pub info: HandleInfo,
    /// Its root and the names below it; none of the names is a link.
    root: Vec<u16>,
    names: Vec<Vec<u16>>,
}

/// Where a folder is, as the walk came to it: its root and the names below
/// it, none of which is a link.
#[derive(Clone, Debug)]
pub(super) struct Stand {
    root: Vec<u16>,
    names: Vec<Vec<u16>>,
}

/// Who has a place that is not on this machine.
#[derive(Clone, Debug, PartialEq)]
struct Host {
    /// The name of the server, in lower case, where it is known.
    server: Option<String>,
    /// The root of the place, in lower case.
    root: String,
    /// Why it counts as away (`provider::reason`).
    why: &'static str,
}

impl Host {
    /// Is that place where this one is? A letter of which no server is known
    /// is a place of its own.
    fn same(&self, other: &Host) -> bool {
        self.root == other.root || (self.server.is_some() && self.server == other.server)
    }
}

/// What a text that is gone by is.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum Said {
    /// The target of a link that is not made yet: the caller chose it.
    Own,
    /// The text of a symbolic link; does the link say that it is relative?
    Symbolic { relative: bool },
    /// That of a junction, a full path.
    Junction,
}

impl Said {
    fn by(held: &win::LinkText) -> Said {
        if held.junction { Said::Junction } else { Said::Symbolic { relative: held.relative } }
    }
}

impl Stand {
    /// The folder `name` in it, which is no link.
    pub(super) fn child(&self, name: &Text) -> Stand {
        let mut stand = self.clone();
        stand.names.push(name.to_wide());
        stand
    }
}

/// What [`Way::arrive`] found.
pub(super) enum Arrival {
    At(Arrived),
    /// A link on the way leads to a place that is not looked at.
    Elsewhere(Refused),
}

const BACK: u16 = b'\\' as u16;

/// A path as a root and the names below it. The root ends in a backslash.
struct Place {
    root: Vec<u16>,
    /// The server, in lower case, when the root is a share.
    server: Option<String>,
    names: VecDeque<Vec<u16>>,
}

fn units(s: &str) -> Vec<u16> {
    s.encode_utf16().collect()
}

fn after<'a>(w: &'a [u16], prefix: &str) -> Option<&'a [u16]> {
    let p = units(prefix);
    let same = w.len() >= p.len() && String::from_utf16_lossy(&w[..p.len()]).eq_ignore_ascii_case(prefix);
    same.then(|| &w[p.len()..])
}

fn names_of(w: &[u16]) -> VecDeque<Vec<u16>> {
    w.split(|&c| c == BACK).filter(|part| !part.is_empty()).map(<[u16]>::to_vec).collect()
}

/// Reads an absolute path; None for a form that is none of the three the
/// module text names.
fn absolute(w: &[u16]) -> Option<Place> {
    let share = after(w, "\\\\?\\UNC\\").or_else(|| after(w, "\\\\").filter(|r| !matches!(r.first(), Some(&c) if c == b'?' as u16 || c == b'.' as u16)));
    if let Some(rest) = share {
        let mut names = names_of(rest);
        let (server, share) = (names.pop_front()?, names.pop_front()?);
        let mut root = units("\\\\?\\UNC\\");
        root.extend(&server);
        root.push(BACK);
        root.extend(&share);
        root.push(BACK);
        return Some(Place { root, server: Some(String::from_utf16_lossy(&server).to_lowercase()), names });
    }
    let rest = after(w, "\\\\?\\").unwrap_or(w);
    if let Some(inner) = after(rest, "Volume{") {
        let end = inner.iter().position(|&c| c == b'}' as u16)?;
        let guid = end == 36 && inner[..end].iter().all(|&c| char::from_u32(c.into()).is_some_and(|c| c.is_ascii_hexdigit() || c == '-'));
        let below = &inner[end + 1..];
        if !guid || below.first().is_some_and(|&c| c != BACK) {
            return None;
        }
        let mut root = units("\\\\?\\Volume{");
        root.extend(&inner[..=end]);
        root.push(BACK);
        return Some(Place { root, server: None, names: names_of(below) });
    }
    let letter = rest.first().and_then(|&c| char::from_u32(c.into())).filter(char::is_ascii_alphabetic)?;
    if rest.get(1) != Some(&(b':' as u16)) || rest.get(2).is_some_and(|&c| c != BACK) {
        return None;
    }
    Some(Place { root: units(&format!("\\\\?\\{letter}:\\")), server: None, names: names_of(&rest[2..]) })
}

/// Reads the text of a link that leads to a device (`\\.\name\below`,
/// `\\?\GLOBALROOT\Device\name\below`: a shadow copy, a pipe): its root is
/// the device. For a link that was passed; nothing else is looked for there.
fn device(w: &[u16]) -> Option<Place> {
    let rest = after(w, "\\\\?\\").or_else(|| after(w, "\\\\.\\"))?;
    let mut names = names_of(rest);
    let first = names.pop_front()?;
    let mut root = units("\\\\?\\");
    root.extend(&first);
    if lower(&first) == "globalroot" {
        for _ in 0..2 {
            root.push(BACK);
            root.extend(names.pop_front()?);
        }
    }
    root.push(BACK);
    Some(Place { root, server: None, names })
}

fn path_of(root: &[u16], names: &[Vec<u16>]) -> PathBuf {
    let mut w = root.to_vec();
    w.extend(names.join(&BACK));
    PathBuf::from(OsString::from_wide(&w))
}

/// The drive letter of a root of the form `\\?\X:\`.
fn letter_of(root: &[u16]) -> Option<char> {
    let rest = after(root, "\\\\?\\")?;
    let letter = rest.first().and_then(|&c| char::from_u32(c.into())).filter(char::is_ascii_alphabetic)?;
    (rest.get(1) == Some(&(b':' as u16))).then(|| letter.to_ascii_uppercase())
}

fn lower(w: &[u16]) -> String {
    String::from_utf16_lossy(w).to_lowercase()
}

/// A path of the `\\?\` form as a normalised path (`C:\dir`,
/// `\\server\share\dir`): how an error names it.
pub(super) fn plain_text(path: &Path) -> Text {
    let w: Vec<u16> = path.as_os_str().encode_wide().collect();
    if let Some(rest) = after(&w, "\\\\?\\UNC\\") {
        let mut out = units("\\\\");
        out.extend(rest);
        return Text::from_wide(&out);
    }
    match after(&w, "\\\\?\\") {
        Some(rest) if letter_of(&w).is_some() => Text::from_wide(rest),
        _ => Text::from_wide(&w),
    }
}

/// Folders of this machine that count as folders of a server, each of one of
/// its own: `Way::host` looks here before it looks at a root. The system has
/// no such thing (there a whole root is a server's), so the list is empty but
/// in a test, which has no server and marks folders of its own. The paths are
/// in lower case, in the `\\?\` form, without a link in them.
fn served_folders() -> Vec<String> {
    #[cfg(test)]
    let served = MARKED.lock().unwrap_or_else(|p| p.into_inner()).clone();
    #[cfg(not(test))]
    let served = Vec::new();
    served
}

#[cfg(test)]
static MARKED: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());

/// Takes its mark away when it is dropped.
#[cfg(test)]
pub(crate) struct Marked(String);

/// Marks the folder `path` (`served_folders`) for as long as the result lives.
#[cfg(test)]
pub(crate) fn mark_away(path: &Path) -> Marked {
    let real = win::final_path(&win::open_dir_follow(path).expect("the folder is there")).expect("it has a path");
    let text = real.to_string_lossy().to_lowercase();
    MARKED.lock().unwrap_or_else(|p| p.into_inner()).push(text.clone());
    Marked(text)
}

#[cfg(test)]
impl Drop for Marked {
    fn drop(&mut self) {
        let mut all = MARKED.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(at) = all.iter().position(|m| *m == self.0) {
            all.remove(at);
        }
    }
}

/// Where a walk stands and what is left of it.
struct At {
    root: Vec<u16>,
    /// The names below the root that were passed; none of them is a link.
    names: Vec<Vec<u16>>,
    todo: VecDeque<Vec<u16>>,
    /// Links followed so far.
    links: usize,
}

impl At {
    fn new(from: Stand) -> At {
        At { root: from.root, names: from.names, todo: VecDeque::new(), links: 0 }
    }
}

enum Went {
    At(File, HandleInfo),
    Elsewhere(Refused),
    Unlooked,
}

/// One caller's walks: the roots it opened, what it learned of the drive
/// letters, and how many names it may still look at.
pub(super) struct Way {
    left: usize,
    /// The links that may lead away.
    allowed: Allowed,
    roots: Vec<(String, Rc<File>)>,
    drives: Vec<(char, DriveMap)>,
    /// See `served_folders`; read once.
    served: Option<Vec<String>>,
    /// The folder whose rows are asked about (`row`), once it is known.
    here: Option<Option<Stand>>,
}

impl Way {
    /// For one question, or a few: no bound but that of each link.
    pub(super) fn new() -> Way {
        Way::with(&Allowed::none())
    }

    /// `new` for a caller that passed these links.
    pub(super) fn with(allowed: &Allowed) -> Way {
        Way { left: usize::MAX, allowed: allowed.clone(), roots: Vec::new(), drives: Vec::new(), served: None, here: None }
    }

    /// For the rows of one listing: `BUDGET` names in all, and no pair: a
    /// row that leads away is never looked through.
    pub(super) fn for_rows() -> Way {
        Way { left: BUDGET, ..Way::new() }
    }

    fn drive(&mut self, letter: char) -> DriveMap {
        if let Some((_, known)) = self.drives.iter().find(|(l, _)| *l == letter) {
            return known.clone();
        }
        let map = win::drive_map(letter);
        self.drives.push((letter, map.clone()));
        map
    }

    /// Why the absolute path `path` counts as one of another machine, if it
    /// does: it is on one, or of a form that is not known here. By its text
    /// and the table of drive letters.
    pub(super) fn why_away(&mut self, path: &Path) -> Option<&'static str> {
        let w: Vec<u16> = path.as_os_str().encode_wide().collect();
        let Some(place) = absolute(&w) else { return Some(reason::UNKNOWN) };
        self.host(&place.root, &place.names.into_iter().collect::<Vec<_>>()).map(|host| host.why)
    }

    /// Who has the place `names` below `root`, when that is not this machine:
    /// a share, a letter that a server serves, and a root of any other form
    /// (a device to which a passed link led). By the text and the table of
    /// drive letters.
    fn host(&mut self, root: &[u16], names: &[Vec<u16>]) -> Option<Host> {
        if let Some(folder) = self.served_folder(root, names) {
            return Some(Host { server: Some(folder.clone()), root: folder, why: reason::SERVER });
        }
        let (server, why) = match absolute(root) {
            Some(Place { server: Some(server), .. }) => (Some(server), reason::SERVER),
            Some(_) => match letter_of(root).map(|letter| self.drive(letter)) {
                Some(DriveMap::Network(server)) => {
                    let why = if server.is_some() { reason::SERVER } else { reason::UNKNOWN };
                    (server, why)
                }
                Some(DriveMap::Local) | None => return None,
            },
            None => (None, reason::UNKNOWN),
        };
        Some(Host { server, root: lower(root), why })
    }

    /// The innermost of the `served_folders` the place is in.
    fn served_folder(&mut self, root: &[u16], names: &[Vec<u16>]) -> Option<String> {
        let served = self.served.get_or_insert_with(served_folders);
        if served.is_empty() {
            return None;
        }
        let path = path_of(root, names).to_string_lossy().to_lowercase();
        let holds = |folder: &String| path.strip_prefix(folder.as_str()).is_some_and(|below| below.is_empty() || below.starts_with('\\'));
        served.iter().filter(|folder| holds(folder)).max_by_key(|folder| folder.len()).cloned()
    }

    /// The open root `root` (the drive, the volume, the share), which is
    /// opened by its name once.
    fn root(&mut self, root: &[u16]) -> io::Result<Rc<File>> {
        let key = lower(root);
        if let Some((_, open)) = self.roots.iter().find(|(k, _)| *k == key) {
            return Ok(open.clone());
        }
        let open = Rc::new(win::open_root(&path_of(root, &[]))?);
        self.roots.push((key, open.clone()));
        Ok(open)
    }

    /// `open` for the path a caller named, which is opened once: by one
    /// open of the whole path where the system has it (`open_whole`), so
    /// the root need not be opened for it.
    /// None where the system has no open that follows nothing: nothing
    /// was opened, and the names are to be gone through one by one.
    fn open_named(&mut self, root: &[u16], names: &[Vec<u16>], want: Want) -> io::Result<Option<(File, HandleInfo)>> {
        let mut whole = root.to_vec();
        whole.extend(names.join(&BACK));
        match win::open_whole(&whole, want)? {
            Some(file) => {
                let info = win::file_info(&file)?;
                Ok(Some((file, info)))
            }
            None => self.open_unseen(root, names, want),
        }
    }

    /// Opens `names` below `root`, none of which was looked at, in one
    /// open in which the system follows nothing; None, and no open, where
    /// it has no such open (an open without the flag would go through any
    /// link among the names before anything looked at it).
    fn open_unseen(&mut self, root: &[u16], names: &[Vec<u16>], want: Want) -> io::Result<Option<(File, HandleInfo)>> {
        let dir = self.root(root)?;
        let Some(file) = win::open_below_strict(&dir, &names.join(&BACK), want)? else { return Ok(None) };
        let info = win::file_info(&file)?;
        Ok(Some((file, info)))
    }

    /// Is an open below `root` one in which the system follows nothing?
    fn strict(&mut self, root: &[u16]) -> bool {
        self.root(root).is_ok_and(|dir| win::follows_nothing_below(&dir))
    }

    /// Opens `names` below `root` as itself; the system follows nothing
    /// (the third value), or it does not know how, and then every name
    /// before the last must have been looked at by the caller.
    fn open(&mut self, root: &[u16], names: &[Vec<u16>], want: Want) -> io::Result<(File, HandleInfo, bool)> {
        let dir = self.root(root)?;
        let (file, plain) = win::open_below(&dir, &names.join(&BACK), want)?;
        let info = win::file_info(&file)?;
        Ok((file, info, plain))
    }

    /// Puts the text of the link `link` before what is left to do. The walk
    /// stands in the folder the link is in. The answer is the reason when
    /// the link is not passed: it leads away, and the caller has no pair for
    /// it, or it is a junction that is not on this machine (see the module
    /// text).
    fn enter(&mut self, link: &Path, text: &Text, said: Said, at: &mut At) -> io::Result<Option<Refused>> {
        let w = text.to_wide();
        if w.is_empty() {
            // a link that names nothing leads nowhere, not to its own folder
            return Err(io::Error::from_raw_os_error(NO_TEXT));
        }
        let refused = |why, reason| Ok(Some(Refused { link: link.to_path_buf(), text: Some(text.clone()), why, reason }));
        let from = self.host(&at.root, &at.names);
        if said == Said::Junction && from.is_some() {
            return refused(JUNCTION, reason::JUNCTION);
        }
        let relative = match said {
            Said::Own => None,
            Said::Symbolic { relative } => Some(relative),
            Said::Junction => Some(false),
        };
        let odd = w.contains(&(b':' as u16)) || after(&w, "\\\\").is_some();
        let full = odd || !relative.unwrap_or(true);
        // (no link says of such a text that it is relative and means it)
        let strange = odd && relative == Some(true);
        let place = if full { absolute(&w) } else { None };
        let known = !strange && (place.is_some() || !full);
        let (root, names) = lands(at, &w, place.as_ref());
        let to = self.host(&root, &names);
        let stays = known
            && match (&from, &to) {
                (None, None) => true,
                (Some(_), None) => said == Said::Own,
                (from, Some(to)) => from.as_ref().is_some_and(|from| from.same(to)),
            };
        if !stays && !self.allowed.lets(&plain_text(link), text) {
            let reason = if known { to.map_or(reason::BACK, |to| to.why) } else { reason::UNKNOWN };
            return refused(LEADS_AWAY, reason);
        }
        let below = if full {
            let Some(place) = place.or_else(|| device(&w)) else { return refused(NO_FORM, reason::UNKNOWN) };
            at.root = place.root;
            at.names.clear();
            place.names
        } else {
            if w.first() == Some(&BACK) {
                at.names.clear();
            }
            names_of(&w)
        };
        for name in below.into_iter().rev() {
            at.todo.push_front(name);
        }
        at.links += 1;
        if at.links > MAX_LINKS {
            return Err(io::Error::from_raw_os_error(TOO_MANY));
        }
        Ok(None)
    }

    /// Goes through what is left to do. `follow`: through a link at the
    /// last name too.
    fn go(&mut self, at: &mut At, want: Want, follow: bool) -> io::Result<Went> {
        let mut steps = 0;
        // the error of a name that was passed without a look at it
        let mut unseen: Option<io::Error> = None;
        while let Some(name) = at.todo.pop_front() {
            steps += 1;
            if steps > MAX_STEPS {
                return Err(io::Error::from_raw_os_error(TOO_MANY));
            }
            if steps > FREE {
                if self.left == 0 {
                    return Ok(Went::Unlooked);
                }
                self.left -= 1;
            }
            if name == [b'.' as u16] {
                continue;
            }
            if name == [b'.' as u16; 2] {
                at.names.pop();
                continue;
            }
            at.names.push(name);
            let last = at.todo.is_empty();
            let (file, info, plain) = match self.open(&at.root, &at.names, if last { want } else { Want::Facts }) {
                Ok(opened) => opened,
                // A folder on the way that the user may pass but not look
                // at (the system asks no folder on the way for leave). It
                // is passed unseen, where the opens follow nothing: was
                // the name a link, the next open fails for that, and the
                // error is this one. Nothing is followed either way.
                Err(e) if !last && e.raw_os_error() == Some(5) && self.strict(&at.root) => {
                    unseen = Some(e);
                    continue;
                }
                Err(e) if e.raw_os_error() == Some(A_LINK) && unseen.is_some() => return Err(unseen.take().unwrap_or(e)),
                Err(e) => return Err(e),
            };
            // An open that followed nothing got here: no name before is
            // a link. One that was made without the flag says nothing of
            // the name that was passed unseen (the root said that the flag
            // holds, at another moment and of another open): what it
            // found is not taken, and the error is that name's.
            if let Some(first) = unseen.take() {
                if !plain {
                    return Err(first);
                }
            }
            if !win::is_name_surrogate(info.attrs, info.reparse_tag) || (last && !follow) {
                if last {
                    return Ok(Went::At(file, info));
                }
                continue;
            }
            let link = path_of(&at.root, &at.names);
            at.names.pop();
            let held = match win::read_link_handle(&file) {
                Ok(held) => walkable(held)?,
                Err(_) => return Ok(Went::Elsewhere(Refused { link, text: None, why: NO_WORDS, reason: reason::UNREADABLE })),
            };
            if let Some(refused) = self.enter(&link, &held.text, Said::by(&held), at)? {
                return Ok(Went::Elsewhere(refused));
            }
        }
        // the text ended at a folder that was passed already (`..`, `.`)
        let (file, info, plain) = match self.open(&at.root, &at.names, want) {
            Ok(opened) => opened,
            Err(e) => {
                return Err(match unseen.take() {
                    Some(first) if e.raw_os_error() == Some(A_LINK) => first,
                    _ => e,
                })
            }
        };
        // (as above: an open without the flag is no word about that name)
        if let Some(first) = unseen.take() {
            if !plain {
                return Err(first);
            }
        }
        Ok(Went::At(file, info))
    }

    /// Where `text` leads from the open folder `dir`.
    pub(super) fn from_text(&mut self, dir: &File, text: &Text, said: Said) -> io::Result<Leads> {
        let Some(stand) = Way::place_of(dir) else { return Ok(Leads::Elsewhere(nowhere(text))) };
        let link = path_of(&stand.root, &stand.names);
        self.leads(At::new(stand), &link, text, said, Want::Facts)
    }

    /// The path the system has for the open folder; None for a volume that
    /// has no path of a form known here. The folder is open: no name of its
    /// path is a link.
    fn place_of(dir: &File) -> Option<Stand> {
        let here = win::final_path(dir).ok()?;
        let here: Vec<u16> = here.as_os_str().encode_wide().collect();
        let at = absolute(&here).or_else(|| device(&here))?;
        Some(Stand { root: at.root, names: at.names.into() })
    }

    /// Where `text` of the link `link` leads from the folder `at`, and the
    /// entry there, opened for `want`.
    fn leads(&mut self, mut at: At, link: &Path, text: &Text, said: Said, want: Want) -> io::Result<Leads> {
        if let Some(refused) = self.enter(link, text, said, &mut at)? {
            return Ok(Leads::Elsewhere(refused));
        }
        if let Some((names, file, info)) = self.at_once(&at, want)? {
            at.names = names;
            return Ok(Leads::To(arrived(at, file, info)));
        }
        Ok(match self.go(&mut at, want, true)? {
            Went::At(file, info) => Leads::To(arrived(at, file, info)),
            Went::Elsewhere(refused) => Leads::Elsewhere(refused),
            Went::Unlooked => Leads::Unlooked,
        })
    }

    /// The end of a link's text when one open finds it: all names that are
    /// left, at once, with nothing followed. None when a name of the text
    /// is a link or `..` or `.`, or the system has no such open; the names
    /// are then gone through one by one.
    fn at_once(&mut self, at: &At, want: Want) -> io::Result<Option<(Vec<Vec<u16>>, File, HandleInfo)>> {
        if at.todo.iter().any(|n| n.iter().all(|&c| c == b'.' as u16)) {
            return Ok(None);
        }
        let names: Vec<Vec<u16>> = at.names.iter().chain(at.todo.iter()).cloned().collect();
        match self.open_unseen(&at.root, &names, want) {
            Ok(Some((file, info))) if !win::is_name_surrogate(info.attrs, info.reparse_tag) => Ok(Some((names, file, info))),
            Ok(_) => Ok(None),
            Err(e) if matches!(e.raw_os_error(), Some(A_LINK | NOT_HANDLED)) => Ok(None),
            Err(e) => Err(e),
        }
    }

    /// Where the link `name` of the open folder `dir` leads, opened for
    /// `want`. Every call on one `Way` is about the same folder: its path is
    /// asked for once.
    pub(super) fn row(&mut self, dir: &File, name: &Text, want: Want) -> io::Result<Leads> {
        let held = win::read_link_at(dir, name);
        if let Err(e) = &held {
            // the name is gone, or no link any more
            if matches!(e.raw_os_error(), Some(2 | 3 | 4390)) {
                return held.map(|_| Leads::Unlooked);
            }
        }
        let Some(stand) = self.here.get_or_insert_with(|| Way::place_of(dir)).clone() else {
            return Ok(Leads::Elsewhere(nowhere(name)));
        };
        let whole = stand.child(name);
        let link = path_of(&whole.root, &whole.names);
        let Ok(held) = held else { return Ok(Leads::Elsewhere(Refused { link, text: None, why: NO_WORDS, reason: reason::UNREADABLE })) };
        let held = walkable(held)?;
        self.leads(At::new(stand), &link, &held.text, Said::by(&held), want)
    }

    /// The folder `dir` whose rows are asked about (`row`) is held open since
    /// a walk came to `stand`. When it is not there any more (it was moved,
    /// or a folder above it was), it is where the system says it is now: a
    /// relative text is one from the folder that is held, never from another
    /// one that has its old name. When a folder that was not on this machine
    /// has a path of this machine now (the system names a folder behind a
    /// device of a local disk by its letter), nothing says any more where it
    /// is, and none of its links is followed.
    pub(super) fn held(&mut self, dir: &File, stand: &Stand) {
        let id = |info: &HandleInfo| (info.volume, info.index);
        let there = self.open(&stand.root, &stand.names, Want::Facts).ok();
        let same = win::file_info(dir).is_ok_and(|own| crate::provider::is_number(own.index) && there.is_some_and(|(_, info, _)| id(&info) == id(&own)));
        self.here = Some(if same {
            Some(stand.clone())
        } else {
            let was_away = self.host(&stand.root, &stand.names).is_some();
            Way::place_of(dir).filter(|now| !was_away || self.host(&now.root, &now.names).is_some())
        });
    }

    /// The entry at the end of `path` (the `\\?\` form), opened for `want`.
    /// The root is opened by its name; no name below it is followed by the
    /// system. A link on the way that stays on this machine is gone
    /// through by its text, and so is one the caller passed; any other is
    /// `Elsewhere`, and nothing behind it is asked. `follow`: the same for a
    /// link at the last name; without it the link there is the entry.
    pub(super) fn arrive(&mut self, path: &Path, want: Want, follow: bool) -> io::Result<Arrival> {
        let w: Vec<u16> = path.as_os_str().encode_wide().collect();
        let Some(place) = absolute(&w) else {
            return Err(io::Error::from_raw_os_error(123)); // ERROR_INVALID_NAME
        };
        let names: Vec<Vec<u16>> = place.names.into();
        let mut at = At::new(Stand { root: place.root, names: Vec::new() });
        let done = |at: At, file, info| Arrival::At(arrived(at, file, info));
        // all names in one open: right when none of them is a link
        if !names.iter().any(|n| n.iter().all(|&c| c == b'.' as u16)) {
            match self.open_named(&at.root, &names, want) {
                Ok(Some((file, info))) if !(follow && win::is_name_surrogate(info.attrs, info.reparse_tag)) => {
                    at.names = names;
                    return Ok(done(at, file, info));
                }
                Ok(_) => {}
                Err(e) if matches!(e.raw_os_error(), Some(A_LINK | NOT_HANDLED)) => {}
                Err(e) => return Err(e),
            }
        }
        at.todo = names.into();
        if at.todo.is_empty() {
            let (file, info, _) = self.open(&at.root, &[], want)?;
            return Ok(done(at, file, info));
        }
        match self.go(&mut at, want, follow)? {
            Went::At(file, info) => Ok(done(at, file, info)),
            Went::Elsewhere(refused) => Ok(Arrival::Elsewhere(refused)),
            Went::Unlooked => Err(io::Error::from_raw_os_error(TOO_MANY)),
        }
    }

    /// The folder whose rows are asked about (`row`) is the one `arrive`
    /// ended at: its path is known already.
    pub(super) fn stand(&mut self, end: &Arrived) {
        self.here = Some(Some(end.stand()));
    }

    /// Where the link that `arrive` ended at leads.
    pub(super) fn leads_of(&mut self, link: &Arrived) -> io::Result<Leads> {
        let path = link.path();
        let held = match win::read_link_handle(&link.file) {
            Ok(held) => walkable(held)?,
            Err(_) => return Ok(Leads::Elsewhere(Refused { link: path, text: None, why: NO_WORDS, reason: reason::UNREADABLE })),
        };
        let mut folder = link.stand();
        folder.names.pop();
        self.leads(At::new(folder), &path, &held.text, Said::by(&held), Want::Facts)
    }
}

impl Arrived {
    /// Its path (the `\\?\` form); no name of it is a link.
    pub(super) fn path(&self) -> PathBuf {
        path_of(&self.root, &self.names)
    }

    /// The same as a place to stand in.
    pub(super) fn stand(&self) -> Stand {
        Stand { root: self.root.clone(), names: self.names.clone() }
    }
}

fn arrived(at: At, file: File, info: HandleInfo) -> Arrived {
    Arrived { file, info, root: at.root, names: at.names }
}

/// For a folder whose path has no form that is known here.
fn nowhere(name: &Text) -> Refused {
    Refused { link: PathBuf::from(name.to_os_lossy()), text: None, why: LEADS_AWAY, reason: reason::UNKNOWN }
}

/// Where the text `w` leads from the folder `at`, as its names say: a root
/// and the names below it. `place`: what a full text names.
fn lands(at: &At, w: &[u16], place: Option<&Place>) -> (Vec<u16>, Vec<Vec<u16>>) {
    let (root, mut names, below) = match place {
        Some(place) => (place.root.clone(), Vec::new(), place.names.clone()),
        None if w.first() == Some(&BACK) => (at.root.clone(), Vec::new(), names_of(w)),
        None => (at.root.clone(), at.names.clone(), names_of(w)),
    };
    for name in below {
        match String::from_utf16_lossy(&name).as_str() {
            "." => {}
            ".." => drop(names.pop()),
            _ => names.push(name),
        }
    }
    (root, names)
}

/// ERROR_CANT_ACCESS_FILE: what the system says of a path through a
/// reparse point that nothing on it handles (a link of the Linux
/// subsystem on the way). The names are then gone through one by one, and
/// the walk says what the entry is.
const NOT_HANDLED: i32 = 1920;

/// A link's text for a walk. A link of the Linux subsystem holds a Linux
/// path: no rule here says where that leads, so the walk ends with
/// `unsupported`, and nothing is opened.
fn walkable(held: win::LinkText) -> io::Result<win::LinkText> {
    if held.foreign {
        return Err(win::link_not_supported());
    }
    Ok(held)
}

/// Where `text` leads from the open folder `dir` (`Way::from_text`).
pub(super) fn from_text(dir: &File, text: &Text, said: Said) -> io::Result<Leads> {
    Way::new().from_text(dir, text, said)
}

/// Where the link `name` of the open folder `dir` leads.
#[cfg(test)]
pub(super) fn at(dir: &File, name: &Text) -> io::Result<Leads> {
    Way::new().row(dir, name, Want::Facts)
}

/// The facts of the entry at `path`, a true path that the system gave;
/// nothing is followed.
pub(super) fn facts_of(path: &Path) -> io::Result<HandleInfo> {
    match Way::new().arrive(path, Want::Facts, false)? {
        Arrival::At(end) => Ok(end.info),
        Arrival::Elsewhere(_) => Err(io::Error::from_raw_os_error(A_LINK)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_forms_of_a_target() {
        let read = |s: &str| absolute(&units(s)).map(|p| (String::from_utf16_lossy(&p.root), p.server, p.names.len()));
        assert_eq!(read("c:\\a\\b"), Some(("\\\\?\\c:\\".into(), None, 2)));
        assert_eq!(read("\\\\?\\C:\\"), Some(("\\\\?\\C:\\".into(), None, 0)));
        assert_eq!(read("\\\\Srv\\s\\x"), Some(("\\\\?\\UNC\\Srv\\s\\".into(), Some("srv".into()), 1)));
        assert_eq!(read("\\\\?\\unc\\srv\\s"), Some(("\\\\?\\UNC\\srv\\s\\".into(), Some("srv".into()), 0)));
        let volume = "Volume{01234567-89ab-cdef-0123-456789abcdef}";
        assert_eq!(read(&format!("{volume}\\d")), Some((format!("\\\\?\\{volume}\\"), None, 1)));
        for other in [
            "GLOBALROOT\\Device\\Mup\\srv\\s",
            "\\\\?\\GLOBALROOT\\Device\\Mup\\srv\\s",
            "\\\\.\\C:\\a",
            "\\\\.\\pipe\\x",
            "\\\\srv",
            "\\dir",
            "dir",
            "C:dir",
            "Volume{x}\\d",
            "",
        ] {
            assert_eq!(read(other), None, "{other}");
        }
    }

    /// Where a text leads from the folder `d` of the test: `to <name>` for
    /// an entry below the test folder, `elsewhere`, or the error's number.
    fn leads(t: &crate::testutil::TempTree, text: &str, said: Said) -> String {
        let dir = win::open_dir_follow(&t.native("d")).unwrap();
        match from_text(&dir, &Text::from(text), said) {
            Ok(Leads::To(end)) => {
                let path = end.path();
                let root = win::final_path(&win::open_dir_follow(&t.native("d")).unwrap()).unwrap();
                let root = root.parent().unwrap().to_string_lossy().into_owned();
                format!("to {}", path.to_string_lossy()[root.len() + 1..].replace('\\', "/"))
            }
            Ok(Leads::Elsewhere(_)) => "elsewhere".to_string(),
            Ok(Leads::Unlooked) => "unlooked".to_string(),
            Err(e) if e.kind() == io::ErrorKind::Unsupported => "unsupported".to_string(),
            Err(e) => format!("error {}", e.raw_os_error().unwrap_or(0)),
        }
    }

    /// Every form a text can have, read from a folder of this machine: what
    /// is on a drive is looked at, by the hops it takes; nothing else is.
    #[test]
    fn where_a_text_leads() {
        let t = crate::testutil::TempTree::new("follow-texts");
        t.dir("d");
        t.dir("real/sub");
        t.file("real/sub/f", b"f");
        t.junction("d/junction", "real/sub");
        t.junction("d/first", "d/junction");
        win::create_raw_lx_link("/mnt/c/real", None, &t.native("d/lx")).unwrap();
        let root = t.root.to_string_lossy();
        // the path of the test folder from the root of its drive
        let rooted = &root[2..];
        let trap = win::PipeTrap::new().unwrap();
        let yes = Said::Symbolic { relative: true };
        let no = Said::Symbolic { relative: false };
        let own = Said::Own;
        let cases: Vec<(String, Said, &str)> = vec![
            // relative texts: from the folder, up and down, from the root of the volume
            ("..\\real\\sub\\f".into(), yes, "to real/sub/f"),
            (".\\..\\real\\.\\sub\\..\\sub".into(), yes, "to real/sub"),
            (format!("{rooted}\\real\\sub\\f"), yes, "to real/sub/f"),
            // by a junction, and by a junction to a junction
            ("junction\\f".into(), yes, "to real/sub/f"),
            ("first\\f".into(), yes, "to real/sub/f"),
            ("first".into(), yes, "to real/sub"),
            // (a folder on the way that is not there: the one open of the
            // whole text says ERROR_PATH_NOT_FOUND; a row shows either
            // number as a link that leads nowhere)
            ("nothing\\f".into(), yes, "error 3"),
            ("nothing".into(), yes, "error 2"),
            ("junction\\f\\below-a-file".into(), yes, "error 3"),
            // through a link of the Linux subsystem: the one open of the
            // whole text says that nothing handles it, and the walk says
            // what the name is
            ("lx\\below".into(), yes, "unsupported"),
            (format!("{root}\\d\\lx\\below"), no, "unsupported"),
            // a relative text that names a drive, a server or a device
            ("C:real".into(), yes, "elsewhere"),
            (format!("{root}\\real"), yes, "elsewhere"),
            (trap.text(), yes, "elsewhere"),
            ("x:stream".into(), yes, "elsewhere"),
            // absolute texts, as a link holds them and as `read_reparse` gives them
            (format!("{root}\\real\\sub\\f"), no, "to real/sub/f"),
            (format!("\\\\?\\{root}\\d\\first\\f"), no, "to real/sub/f"),
            (format!("{root}\\d\\..\\real"), no, "to real"),
            (format!("{}real", &root[..2]), no, "elsewhere"),
            ("real\\sub".into(), no, "elsewhere"),
            (rooted.to_string(), no, "elsewhere"),
            (trap.text(), no, "elsewhere"),
            (format!("\\\\?\\pipe\\{}", &trap.text()[9..]), no, "elsewhere"),
            (format!("\\\\?\\GLOBALROOT\\Device\\NamedPipe\\{}", &trap.text()[9..]), no, "elsewhere"),
            (format!("\\Device\\NamedPipe\\{}", &trap.text()[9..]), no, "elsewhere"),
            (format!("\\??\\pipe\\{}", &trap.text()[9..]), no, "elsewhere"),
            // a text that is in no link yet: the form says which it is
            ("junction\\f".into(), own, "to real/sub/f"),
            (format!("{root}\\real"), own, "to real"),
            (format!("{}real", &root[..2]), own, "elsewhere"),
            (trap.text(), own, "elsewhere"),
            // that of a junction is always a full one
            (format!("{root}\\real"), Said::Junction, "to real"),
            ("junction\\f".into(), Said::Junction, "elsewhere"),
            (trap.text(), Said::Junction, "elsewhere"),
            // no text at all
            (String::new(), yes, "error 4392"),
            (String::new(), no, "error 4392"),
            (String::new(), own, "error 4392"),
            (String::new(), Said::Junction, "error 4392"),
        ];
        for (text, said, wanted) in cases {
            assert_eq!(leads(&t, &text, said), wanted, "{text:?} {said:?}");
        }
        assert_eq!(trap.tries(), 0);
    }

    /// The way is bounded: links in a circle, a text that walks in place,
    /// a name too long to be one. None of them is looked at for long.
    #[test]
    fn a_text_without_an_end() {
        let t = crate::testutil::TempTree::new("follow-bounds");
        t.dir("d/a");
        let root = t.root.to_string_lossy();
        win::create_raw_junction(&format!("\\??\\{root}\\d\\two"), &t.native("d/one")).unwrap();
        win::create_raw_junction(&format!("\\??\\{root}\\d\\one"), &t.native("d/two")).unwrap();
        let began = std::time::Instant::now();
        assert_eq!(leads(&t, "one\\x", Said::Symbolic { relative: true }), "error 1921");
        // as many names as a text of the greatest length can hold
        let in_place = "a\\..\\".repeat(MAX_STEPS);
        assert_eq!(leads(&t, &in_place, Said::Symbolic { relative: true }), "error 1921");
        // just below the bound it is a path like any other
        let near = "a\\..\\".repeat(MAX_STEPS / 2 - 1);
        assert_eq!(leads(&t, &format!("{near}a"), Said::Symbolic { relative: true }), "to d/a");
        // one name of 40,000 letters, and a path of names that is as long
        assert!(leads(&t, &"n".repeat(40_000), Said::Symbolic { relative: true }).starts_with("error "));
        assert!(leads(&t, &"a\\".repeat(20_000), Said::Symbolic { relative: true }).starts_with("error "));
        assert!(began.elapsed() < std::time::Duration::from_secs(20));
        // a row of links, each to the next: as many as the system follows
        // itself (63), and one more
        for n in 0..64 {
            let next = if n == 0 { "a".to_string() } else { format!("row{}", n - 1) };
            win::create_raw_junction(&format!("\\??\\{root}\\d\\{next}"), &t.native(&format!("d/row{n}"))).unwrap();
        }
        let dir = win::open_dir_follow(&t.native("d")).unwrap();
        assert!(matches!(at(&dir, &Text::from("row62")), Ok(Leads::To(..))));
        assert!(std::fs::metadata(t.native("d/row62")).is_ok() && std::fs::metadata(t.native("d/row63")).is_err());
        assert_eq!(at(&dir, &Text::from("row63")).err().and_then(|e| e.raw_os_error()), Some(TOO_MANY));
        drop(dir);
        // a junction that holds no text, and one whose text is longer than a path
        win::create_raw_junction("", &t.native("d/empty")).unwrap();
        win::create_raw_junction(&format!("\\??\\{root}\\{}", "n".repeat(7000)), &t.native("d/long")).unwrap();
        let dir = win::open_dir_follow(&t.native("d")).unwrap();
        assert_eq!(at(&dir, &Text::from("empty")).err().and_then(|e| e.raw_os_error()), Some(NO_TEXT));
        // (the system's own answer to a name that is too long)
        assert_eq!(at(&dir, &Text::from("long")).err().and_then(|e| e.raw_os_error()), Some(123));
        // a listing shows both as links, no folders; the one without a text
        // as one that leads nowhere
        let p = crate::local::LocalProvider::new();
        let mut seen = 0;
        crate::provider::Provider::list(&p, &t.path("d"), &crate::provider::Control::new(), &mut |e| {
            if e.name == Text::from("empty") || e.name == Text::from("long") {
                seen += 1;
                assert!(e.is_link() && !e.is_dir(), "{e:?}");
                assert_eq!(e.flags & crate::provider::BROKEN != 0, e.name == Text::from("empty"), "{e:?}");
            }
            Ok(())
        })
        .unwrap();
        assert_eq!(seen, 2);
    }

    /// A drive letter that a network provider serves is a server: a text
    /// that names it leads elsewhere, and the drive is not opened. What the
    /// system's table says of a letter is given to the walk here (the
    /// machine of the test has no such drive); the names that stand for
    /// servers are `.` and `?`, which are none.
    #[test]
    fn a_letter_that_a_server_serves() {
        let t = crate::testutil::TempTree::new("follow-letters");
        t.dir("d");
        let dir = win::open_dir_follow(&t.native("d")).unwrap();
        let served = |by: Option<&str>| DriveMap::Network(by.map(String::from));
        // a letter that stands for nothing on this machine
        let bits = win::logical_drives();
        let Some(letter) = (b'A'..=b'Z').rev().find(|l| bits & (1 << (l - b'A')) == 0).map(char::from) else {
            eprintln!("every drive letter is in use: the test is skipped");
            return;
        };
        let ask = |map: DriveMap| {
            let mut way = Way::new();
            way.drives = vec![(letter, map)];
            match way.from_text(&dir, &Text::from(format!("{letter}:\\dir").as_str()), Said::Symbolic { relative: false }) {
                Ok(Leads::Elsewhere(_)) => "elsewhere".to_string(),
                Ok(_) => "looked at".to_string(),
                Err(e) => format!("error {}", e.raw_os_error().unwrap_or(0)),
            }
        };
        assert_eq!(ask(served(None)), "elsewhere");
        assert_eq!(ask(served(Some("."))), "elsewhere");
        // a letter of this machine is looked at: there is no such drive
        assert_eq!(ask(DriveMap::Local), "error 3");

        // who has a place, by its root: the same drive, and a drive of the
        // same server, are one place; every other is another
        let mut way = Way::new();
        way.served = Some(Vec::new());
        way.drives = vec![
            ('Y', served(Some("."))),
            ('X', served(None)),
            ('W', DriveMap::Local),
            ('C', DriveMap::Local),
            ('V', served(Some("."))),
            ('U', served(Some("?"))),
        ];
        let mut host = |root: &str| way.host(&units(root), &[]);
        let drive = |letter: char| format!("\\\\?\\{letter}:\\");
        for here in [drive('W'), drive('c'), "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\".to_string()] {
            assert_eq!(host(&here), None, "{here}");
        }
        let (y, x, v, u) = (host(&drive('Y')).unwrap(), host(&drive('X')).unwrap(), host(&drive('V')).unwrap(), host(&drive('U')).unwrap());
        let share = host("\\\\?\\UNC\\.\\s\\").unwrap();
        let device = host("\\\\?\\connav-none\\").unwrap();
        assert_eq!([&y, &x, &v, &u, &share, &device].map(|h| h.why), [reason::SERVER, reason::UNKNOWN, reason::SERVER, reason::SERVER, reason::SERVER, reason::UNKNOWN]);
        // (a letter of which no server is known is only like itself)
        assert!(x.same(&host(&drive('x')).unwrap()) && y.same(&v) && y.same(&share) && device.same(&device));
        for (one, other) in [(&y, &x), (&y, &u), (&x, &u), (&x, &device), (&share, &u), (&share, &device)] {
            assert!(!one.same(other) && !other.same(one), "{one:?} {other:?}");
        }
    }

    /// The text of a link in a folder of a server needs its pair to lead back
    /// to this machine, and one the caller chose himself does not; but a link
    /// on the way that text goes is a link like any other. The drive of the
    /// test folder counts as one a server serves here (`.` is none), as the
    /// table of the system would have it, and the links name the way back by
    /// the volume, which is one of this machine.
    #[test]
    fn a_link_back_on_the_way_of_a_text() {
        let t = crate::testutil::TempTree::new("way-text");
        t.dir("d");
        t.dir("home/sub");
        t.file("home/f", b"home");
        let dir = win::open_dir_follow(&t.native("d")).unwrap();
        let place = Way::place_of(&dir).unwrap();
        let letter = letter_of(&place.root).expect("a drive letter");
        let volume = win::volume_name(&format!("{letter}:\\")).expect("the volume has a name");
        let home = format!("{volume}{}", &t.path("home").to_string_lossy()[3..]);
        assert!(std::fs::metadata(format!("{home}\\f")).is_ok(), "{home}");
        let mut links = vec!["junction"];
        win::create_raw_junction(&home.replace("\\\\?\\", "\\??\\"), &t.native("d/junction")).unwrap();
        if std::os::windows::fs::symlink_dir(&home, t.native("d/symbolic")).is_ok() {
            links.push("symbolic");
        } else {
            eprintln!("symbolic links are not permitted here: only the junction is tested");
        }
        let far = |allowed: &Allowed| {
            let mut way = Way::with(allowed);
            way.drives = vec![(letter, DriveMap::Network(Some(".".to_string())))];
            way
        };
        let end = |leads: io::Result<Leads>| match leads.unwrap() {
            Leads::To(end) => Ok(end.path().file_name().unwrap().to_string_lossy().into_owned()),
            Leads::Elsewhere(refused) => Err((refused.link.file_name().unwrap().to_string_lossy().into_owned(), refused.reason)),
            Leads::Unlooked => panic!("it was not looked at"),
        };
        let opens = win::OpenWatch::new(&t.native("home"));
        let from_link = Said::Symbolic { relative: true };
        for link in links {
            let text = win::read_link_at(&dir, &Text::from(link)).unwrap().text;
            let pair = Allowed::new([(plain_text(&t.native("d").join(link)), text)]);
            let why = if link == "junction" { reason::JUNCTION } else { reason::BACK };
            let refused = Err((link.to_string(), why));
            for allowed in [Allowed::none(), pair] {
                // a symbolic link is passed with its pair, a junction never
                let passed = link == "symbolic" && !allowed.is_empty();
                let expect = |name: &str| if passed { Ok(name.to_string()) } else { refused.clone() };
                // the row, the text of another link through it, and the text
                // of a link that is still to be made, to the link and below it
                assert_eq!(end(far(&allowed).row(&dir, &Text::from(link), Want::Facts)), expect("home"), "{link}");
                for said in [from_link, Said::Own] {
                    for (below, name) in [("", "home"), ("\\f", "f"), ("\\sub", "sub"), ("\\sub\\..\\f", "f")] {
                        let text = Text::from(format!("{link}{below}"));
                        assert_eq!(end(far(&allowed).from_text(&dir, &text, said)), expect(name), "{link}{below} {said:?}");
                    }
                }
                let path = PathBuf::from(format!("{}\\{link}\\f", path_of(&place.root, &place.names).display()));
                let seen = match far(&allowed).arrive(&path, Want::Facts, false).unwrap() {
                    Arrival::At(end) => Ok(end.path().file_name().unwrap().to_string_lossy().into_owned()),
                    Arrival::Elsewhere(refused) => Err((refused.link.file_name().unwrap().to_string_lossy().into_owned(), refused.reason)),
                };
                assert_eq!(seen, expect("f"), "{link}");
                assert!(passed || opens.count() == 0, "{link}: {} opens", opens.count());
            }
        }
        // the caller's own text may name this machine itself
        let own = Text::from(format!("{home}\\f"));
        assert_eq!(end(far(&Allowed::none()).from_text(&dir, &own, Said::Own)), Ok("f".to_string()));
        let said = Said::Symbolic { relative: false };
        assert_eq!(end(far(&Allowed::none()).from_text(&dir, &own, said)), Err(("d".to_string(), reason::BACK)));
    }

    /// A folder that is held and was moved is where it is now, not where
    /// another one has its old name. One that was on another machine and has
    /// a path of this one now is nowhere.
    #[test]
    fn a_folder_that_is_held_and_moved() {
        let t = crate::testutil::TempTree::new("way-held");
        t.dir("a");
        let dir = win::open_dir_follow(&t.native("a")).unwrap();
        let none = Allowed::none();
        let here = |stand: &Stand| {
            let mut way = Way::with(&none);
            way.held(&dir, stand);
            way.here.take().flatten().map(|here| path_of(&here.root, &here.names))
        };
        let stand = Way::place_of(&dir).unwrap();
        let was = path_of(&stand.root, &stand.names);
        assert_eq!(here(&stand), Some(was.clone()));
        // came to behind a device that does not have it any more
        let device = Stand { root: units("\\\\?\\connav-none\\"), names: stand.names.clone() };
        assert_eq!(here(&device), None);
        std::fs::rename(t.native("a"), t.native("b")).unwrap();
        t.dir("a");
        assert_eq!(here(&stand), Some(was.with_file_name("b")));
    }

    /// Which text needs a pair, by the folder the link is in, and where the
    /// walk is after it was passed. Only texts are read here: nothing is
    /// opened. The names that stand for servers are `.` and `?`, which are
    /// none.
    #[test]
    fn a_text_that_needs_a_pair() {
        const HERE: &str = "\\\\?\\C:\\";
        const SHARE: &str = "\\\\?\\UNC\\.\\s\\";
        const DEVICE: &str = "\\\\?\\connav-none\\";
        let symbolic = Said::Symbolic { relative: false };
        // Ok: the walk went on, and whether it is on another machine then
        let away = |text: &str, from: &str, said: Said, yes: bool| {
            let link = PathBuf::from("\\\\?\\C:\\d\\link");
            let text = Text::from(text);
            let pairs = if yes { Allowed::new([(plain_text(&link), text.clone())]) } else { Allowed::none() };
            let mut way = Way::with(&pairs);
            way.served = Some(Vec::new());
            way.drives = vec![
                ('C', DriveMap::Local),
                ('Y', DriveMap::Network(Some(".".to_string()))),
                ('X', DriveMap::Network(Some("?".to_string()))),
            ];
            let mut at = At::new(Stand { root: units(from), names: Vec::new() });
            match way.enter(&link, &text, said, &mut at).unwrap() {
                None => Ok(way.host(&at.root, &at.names).is_some()),
                Some(refused) => {
                    assert_eq!((refused.link, refused.text), (link, Some(text)));
                    Err(refused.reason)
                }
            }
        };
        let (server, other) = ("\\\\?\\UNC\\.\\t\\x", "\\\\?\\UNC\\?\\s\\x");
        let device = "\\\\.\\connav-none\\x";
        let volume = "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\x";
        let (back, far, odd) = (Err(reason::BACK), Err(reason::SERVER), Err(reason::UNKNOWN));
        // each text: from a folder here, from a share and from a drive of the
        // same server, and from a device behind a passed link. Err: it needs
        // a pair, and why
        for (text, here, there, behind) in [
            ("C:\\x", Ok(false), back, back),
            (volume, Ok(false), back, back),
            (server, far, Ok(true), far),
            ("Y:\\x", far, Ok(true), far),
            (other, far, far, far),
            ("X:\\x", far, far, far),
            (device, odd, odd, odd),
        ] {
            assert_eq!(away(text, HERE, symbolic, false), here, "{text}");
            for from in [SHARE, "\\\\?\\Y:\\"] {
                assert_eq!(away(text, from, symbolic, false), there, "{text} from {from}");
            }
            assert_eq!(away(text, DEVICE, symbolic, false), behind, "{text}");
            // a text of the caller's own may name this machine from anywhere
            let own = |found: std::result::Result<bool, &'static str>| if found == back { Ok(false) } else { found };
            for (from, found) in [(HERE, here), (SHARE, there), (DEVICE, behind)] {
                assert_eq!(away(text, from, Said::Own, false), own(found), "{text} from {from}");
            }
            // a junction that is not on this machine is not gone by, with a
            // pair or without
            assert_eq!(away(text, HERE, Said::Junction, false), here, "{text}");
            for from in [SHARE, "\\\\?\\Y:\\", DEVICE] {
                for yes in [false, true] {
                    assert_eq!(away(text, from, Said::Junction, yes), Err(reason::JUNCTION), "{text} from {from}");
                }
            }
        }
        // with its pair each is passed, and behind it the walk is on that
        // server or device, or on this machine again
        for (text, beyond) in [("C:\\x", false), (volume, false), (server, true), ("Y:\\x", true), (other, true), ("X:\\x", true), (device, true)] {
            for from in [SHARE, DEVICE, HERE] {
                assert_eq!(away(text, from, symbolic, true), Ok(beyond), "{text} from {from}");
            }
        }
        // a text of no form that is known is not gone by with a pair either
        assert_eq!(away("C:x", HERE, symbolic, true), odd);
    }
}

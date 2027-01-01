//! The tree of an archive: folders, and in them the members, under names
//! that passed `names::parts`. The parsers fill it, everything else reads
//! it; the changes to a zip and a new archive work on one of their own.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Arc;

use super::names::{self, NAME_CLASH};
use super::{MAX_LINKS, MAX_NAME, MAX_NODES, MAX_TEXT};
use crate::error::{Code, Error, Result};
use crate::provider::{Entry, Stat, BROKEN, DIR, EXEC, HIDDEN, LINK, SPECIAL};
use crate::text::Text;

/// The archive's own folder.
pub const ROOT: u32 = 0;
/// Members left out that are kept by name.
const LEFT_OUT_KEPT: usize = 200;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum What {
    Folder,
    File,
    Link,
    /// A pipe or a device: shown, never made.
    Special,
}

/// Why the bytes of a member cannot be had.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Fault {
    /// They are not where the archive says, or not all there.
    Damaged,
    Encrypted,
    /// Packed in another way than stored or deflated (the zip number).
    Method(u16),
    /// A sparse file of tar.
    Sparse,
    /// A hard link to a member that is not there.
    NoTarget,
}

impl Fault {
    pub fn error(self) -> Error {
        match self {
            Fault::Damaged => super::source::corrupt("the member is not all in the archive"),
            Fault::Encrypted => Error::new(Code::Other(super::ENCRYPTED)),
            Fault::Method(n) => Error::new(Code::Other(super::PACKING_METHOD)).with_detail(format!("zip method {n}")),
            Fault::Sparse => Error::new(Code::Other(super::PACKING_METHOD)).with_detail("a sparse file"),
            Fault::NoTarget => super::source::corrupt("a hard link to a member that is not in the archive"),
        }
    }
}

/// Where the bytes of a member are.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum At {
    /// In no old archive: a folder without a member of its own, or a member
    /// that is new.
    Nowhere,
    /// The number of the member in a zip's directory.
    Zip(u32),
    /// The place in the unpacked tar.
    Tar(u64),
}

#[derive(Clone, Debug)]
pub struct Node {
    pub name: Text,
    pub parent: u32,
    pub what: What,
    pub size: u64,
    pub packed: u64,
    pub mtime_ns: Option<i128>,
    /// The nine permission bits; nothing else is ever taken from an archive.
    pub mode: Option<u32>,
    pub uid: Option<u32>,
    pub gid: Option<u32>,
    pub owner: Option<Arc<Text>>,
    pub group: Option<Arc<Text>>,
    /// The text of a link, where it is known without reading a member.
    pub link: Option<Text>,
    pub at: At,
    pub fault: Option<Fault>,
    /// A folder the archive names itself (else: only names below it do).
    pub own: bool,
    /// Its mode or time was changed.
    pub touched: bool,
    /// Removed.
    pub gone: bool,
    /// The entries of a folder, with some that went (`Index::kids`).
    kids: Vec<u32>,
    /// How many are there.
    alive: u32,
    /// It was moved once (`Index::relink`), and for a folder: its list may
    /// have an entry twice.
    moved: bool,
    twice: bool,
}

impl Node {
    pub fn new(what: What) -> Node {
        Node {
            name: Text::new(),
            parent: ROOT,
            what,
            size: 0,
            packed: 0,
            mtime_ns: None,
            mode: None,
            uid: None,
            gid: None,
            owner: None,
            group: None,
            link: None,
            at: At::Nowhere,
            fault: None,
            own: false,
            touched: false,
            gone: false,
            kids: Vec::new(),
            alive: 0,
            moved: false,
            twice: false,
        }
    }
}

#[derive(Clone, Debug)]
pub struct Index {
    pub nodes: Vec<Node>,
    by_name: HashMap<(u32, Text), u32>,
    pub left_out: Vec<(Text, &'static str)>,
    pub left_out_count: u64,
    /// Bytes of the texts that are kept (`MAX_TEXT`).
    text: u64,
}

impl Default for Index {
    fn default() -> Index {
        Index { nodes: vec![Node::new(What::Folder)], by_name: HashMap::new(), left_out: Vec::new(), left_out_count: 0, text: 0 }
    }
}

/// The text of the link `id`.
pub type LinkText<'a> = &'a dyn Fn(u32) -> Result<Text>;

impl Index {
    pub fn node(&self, id: u32) -> &Node {
        &self.nodes[id as usize]
    }

    pub fn node_mut(&mut self, id: u32) -> &mut Node {
        &mut self.nodes[id as usize]
    }

    pub fn find(&self, parent: u32, name: &Text) -> Option<u32> {
        self.by_name.get(&(parent, name.clone())).copied()
    }

    /// The entries of a folder, in the order they came.
    pub fn kids(&self, id: u32) -> Vec<u32> {
        let node = self.node(id);
        let mut seen = HashSet::new();
        let there = |k: &u32| !self.node(*k).gone && self.node(*k).parent == id;
        node.kids.iter().copied().filter(there).filter(|&k| !node.twice || seen.insert(k)).collect()
    }

    pub fn is_empty(&self, id: u32) -> bool {
        self.node(id).alive == 0
    }

    pub fn leave_out(&mut self, name: Text, code: &'static str) {
        self.left_out_count += 1;
        if self.left_out.len() < LEFT_OUT_KEPT {
            // a head may have a name of a megabyte: the start of it says enough
            let long = name.len() > MAX_NAME;
            let name = if long { Text::from_code_points(name.chars().take(MAX_NAME / 4)) } else { name };
            self.left_out.push((name, code));
        }
    }

    /// Counts `bytes` of text that is kept for this archive.
    pub fn hold(&mut self, bytes: usize) -> Result<()> {
        self.text += bytes as u64;
        if self.text > MAX_TEXT {
            return Err(Error::new(Code::Limit).with_detail(format!("names and other texts of more than {MAX_TEXT} bytes")));
        }
        Ok(())
    }

    /// Bytes of memory this takes, not counted to the last one.
    pub fn weight(&self) -> u64 {
        // a node, its place in the list of its folder and in the table of
        // names, which is half empty at the worst
        let each = std::mem::size_of::<Node>() + 4 + 2 * std::mem::size_of::<((u32, Text), u32)>();
        (self.nodes.len() * each) as u64 + self.text
    }

    /// Is there no room for another entry?
    pub fn is_full(&self) -> bool {
        self.nodes.len() >= MAX_NODES
    }

    /// Puts `node` into the folder `parent` under a name that is free there.
    pub fn insert(&mut self, parent: u32, name: &Text, mut node: Node) -> Result<u32> {
        if self.is_full() {
            return Err(Error::new(Code::Limit).with_detail(format!("more than {MAX_NODES} entries")));
        }
        // the name is kept in the node and in the table
        self.hold(2 * name.len() + node.link.as_ref().map_or(0, Text::len))?;
        let id = self.nodes.len() as u32;
        node.name = name.clone();
        node.parent = parent;
        self.nodes.push(node);
        self.by_name.insert((parent, name.clone()), id);
        let up = self.node_mut(parent);
        up.kids.push(id);
        up.alive += 1;
        Ok(id)
    }

    /// Takes the entry out of its folder. It stays in `nodes`.
    pub fn unlink(&mut self, id: u32) {
        let (parent, name) = (self.node(id).parent, self.node(id).name.clone());
        self.by_name.remove(&(parent, name));
        self.node_mut(id).gone = true;
        self.node_mut(parent).alive -= 1;
    }

    /// Gives the entry another place; the name must be free there.
    pub fn relink(&mut self, id: u32, parent: u32, name: &Text) {
        self.unlink(id);
        // the old folder may be the new one, or one it was in before
        if self.node(id).parent != parent {
            let again = self.node(id).moved;
            let up = self.node_mut(parent);
            up.kids.push(id);
            up.twice |= again;
        }
        self.node_mut(parent).alive += 1;
        self.by_name.insert((parent, name.clone()), id);
        let node = self.node_mut(id);
        node.gone = false;
        node.moved = true;
        node.parent = parent;
        node.name = name.clone();
    }

    /// Adds a member the archive names, with the folders above it. Two
    /// members of one name: the later one counts, as in every program that
    /// unpacks one after the other. A member that wants a file to be a
    /// folder, or the other way round, is left out (None): nothing is ever
    /// below a file or a link.
    pub fn add(&mut self, parts: &[Text], node: Node, name: &Text) -> Result<Option<u32>> {
        let mut at = ROOT;
        let Some((last, above)) = parts.split_last() else {
            // the archive's root itself
            if node.what == What::Folder {
                self.node_mut(ROOT).mtime_ns = node.mtime_ns;
            }
            return Ok(None);
        };
        for part in above {
            at = match self.find(at, part) {
                Some(id) if self.node(id).what == What::Folder => id,
                Some(_) => {
                    self.leave_out(name.clone(), NAME_CLASH);
                    return Ok(None);
                }
                None => self.insert(at, part, Node::new(What::Folder))?,
            };
        }
        match self.find(at, last) {
            None => self.insert(at, last, node).map(Some),
            Some(id) => {
                if (self.node(id).what == What::Folder) != (node.what == What::Folder) {
                    self.leave_out(name.clone(), NAME_CLASH);
                    return Ok(None);
                }
                self.text -= self.node(id).link.as_ref().map_or(0, Text::len) as u64;
                self.hold(node.link.as_ref().map_or(0, Text::len))?;
                let old = self.node_mut(id);
                let (name, parent, kids, alive) = (old.name.clone(), old.parent, std::mem::take(&mut old.kids), old.alive);
                *old = Node { name, parent, kids, alive, ..node };
                Ok(Some(id))
            }
        }
    }

    /// The names from the root down to `id`.
    pub fn path(&self, id: u32) -> Vec<&Text> {
        let mut out = Vec::new();
        let mut at = id;
        while at != ROOT {
            out.push(&self.node(at).name);
            at = self.node(at).parent;
        }
        out.reverse();
        out
    }

    /// Is `id` the folder `top`, or somewhere below it?
    pub fn is_below(&self, id: u32, top: u32) -> bool {
        let mut at = id;
        loop {
            if at == top {
                return true;
            }
            if at == ROOT {
                return false;
            }
            at = self.node(at).parent;
        }
    }

    /// The entry at a member path. Links on the way are followed inside the
    /// archive; the last name is not.
    pub fn walk(&self, member: &Text, text: LinkText) -> Result<u32> {
        let gone = || Error::new(Code::NotFound).with_path(member);
        let mut at = ROOT;
        for part in member.as_bytes().split(|&b| b == b'/').filter(|p| !p.is_empty()) {
            if self.node(at).what == What::Link {
                at = self.end_of(at, text)?.ok_or_else(gone)?;
            }
            if self.node(at).what != What::Folder {
                return Err(Error::new(Code::NotADirectory).with_path(member));
            }
            at = Text::from_generalized(part).and_then(|name| self.find(at, &name)).ok_or_else(gone)?;
        }
        Ok(at)
    }

    /// The member the link `id` leads to; None when that is outside the
    /// archive or not in it. The texts are read, nothing is ever asked of
    /// the system about them.
    pub fn end_of(&self, id: u32, text: LinkText) -> Result<Option<u32>> {
        let Some(first) = names::steps(&text(id)?) else { return Ok(None) };
        let mut todo: VecDeque<Text> = first.into();
        let mut at = self.node(id).parent;
        let mut hops = 1;
        while let Some(step) = todo.pop_front() {
            if self.node(at).what != What::Folder {
                return Ok(None);
            }
            if step.as_bytes() == b".." {
                if at == ROOT {
                    return Ok(None);
                }
                at = self.node(at).parent;
                continue;
            }
            let Some(next) = self.find(at, &step) else { return Ok(None) };
            if self.node(next).what != What::Link {
                at = next;
                continue;
            }
            hops += 1;
            if hops > MAX_LINKS {
                return Err(Error::new(Code::Loop));
            }
            let Some(more) = names::steps(&text(next)?) else { return Ok(None) };
            for step in more.into_iter().rev() {
                todo.push_front(step);
            }
        }
        Ok(Some(at))
    }

    /// The facts of the entry. `serial` tells archives apart: with the
    /// number of the node it says what an entry is.
    pub fn stat(&self, id: u32, serial: u64) -> Stat {
        let node = self.node(id);
        let kind = match node.what {
            What::Folder => 0o040_000,
            What::File => 0o100_000,
            What::Link => 0o120_000,
            What::Special => 0,
        };
        Stat {
            size: Some(node.size),
            mtime_ns: node.mtime_ns,
            mode: node.mode.map(|m| kind | (m & 0o777)),
            uid: node.uid,
            gid: node.gid,
            owner: node.owner.clone(),
            group: node.group.clone(),
            nlink: Some(1),
            dev: Some(serial),
            ino: Some(u64::from(id)),
            ..Stat::default()
        }
    }

    pub fn entry(&self, id: u32, serial: u64, text: LinkText) -> Entry {
        let node = self.node(id);
        let mut flags = match node.what {
            What::Folder => DIR,
            What::File if node.mode.is_some_and(|m| m & 0o111 != 0) => EXEC,
            What::File => 0,
            What::Special => SPECIAL,
            What::Link => match self.end_of(id, text) {
                Ok(Some(end)) if self.node(end).what == What::Folder => LINK | DIR,
                Ok(Some(_)) => LINK,
                _ => LINK | BROKEN,
            },
        };
        if node.name.as_bytes().first() == Some(&b'.') {
            flags |= HIDDEN;
        }
        Entry { name: node.name.clone(), flags, stat: Some(self.stat(id, serial)) }
    }

    /// Everything below `id` and `id` itself: what is in a folder is behind
    /// the folder.
    pub fn below(&self, id: u32) -> Vec<u32> {
        let mut out = vec![id];
        let mut i = 0;
        while i < out.len() {
            out.extend(self.kids(out[i]));
            i += 1;
        }
        out
    }
}
